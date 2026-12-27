"""Reproducible scaling benchmarks for wend.effects.EffectGraph.

Measures wall time (without tracemalloc overhead), peak Python heap memory
(in a separate pass), candidate pair comparisons, Analysis cache entries, and
link counts across:
  - taxi: concrete multi-run TLC-shaped backfill (shared=False, existing=[root])
  - disjoint_chain: N-step chain across disjoint stage dirs (shared=True)
  - wikidata: concrete multi-stage chunk/partition/audit/compact pipeline
    (existing=[root])
  - wikidata_deep: same as wikidata, with existing=[root, root/partitioned]
  - symbolic_shared / symbolic_indep: mixed HeadParam, SubPath, deferred ops,
    PathUnion, and Creatable/Writable parent checks
  - adversarial_wildcard: all-wildcard graph (honest worst case)

Run with:
    uv run --python 3.14 python bench/scale_effects.py
    uv run --python 3.14 python bench/scale_effects.py --json out.json
"""

from __future__ import annotations

import argparse
import json
import statistics
import time
import tracemalloc
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import wend.effects as effects_mod
from wend import (
    Absent,
    Creatable,
    Dir,
    Exists,
    File,
    Listable,
    P,
    Param,
    Readable,
    Segment,
    Step,
    SubPath,
    T,
    Writable,
)
from wend._union import union
from wend.effects import EffectGraph


@dataclass(frozen=True)
class _UnionEffect:
    name: str
    expr: Any
    verbs: frozenset[str]


class _UnionStep:
    """Minimal step wrapper so PathUnion ports can be exercised in EffectGraph."""

    def __init__(self, effects: list[_UnionEffect]) -> None:
        self._effects = effects

    def effects(self) -> list[_UnionEffect]:
        return self._effects


# ---------------------------------------------------------------------------
# Workload builders
# ---------------------------------------------------------------------------


def build_taxi(n_runs: int) -> tuple[dict[str, Step], dict[str, Any]]:
    """Build a taxi-demo-shaped EffectGraph with ``n_runs`` runs.

    Matches origin/claude/taxi-demo:examples/taxi/lake.py:
    each (service, year, month) triple adds 3 steps: partition, compact, purge.
    """
    service = Segment("service", choices={"green", "yellow"})
    month_spec = {"type": int, "choices": range(1, 13)}
    file_year = Param("file_year", type=int)
    file_month = Param("file_month", **month_spec)
    year = Param("year", type=int)
    month = Param("month", **month_spec)
    root = P("/lake")

    raw = (
        root
        / "raw"
        / service
        / T(t"{service}_tripdata_{file_year:04d}-{file_month:02d}.parquet")
    )
    month_dir = (
        root
        / "trips"
        / T(t"service={service}")
        / T(t"year={year:04d}")
        / T(t"month={month:02d}")
    )
    trips = month_dir / T(t"from-{file_year:04d}-{file_month:02d}.parquet")
    monthly = root / "monthly" / service / T(t"{year:04d}-{month:02d}.parquet")

    partition = Step(
        src=raw.requires(File, Exists, Readable),
        out=trips.ensures(File, Exists),
    )
    compact = Step(
        src=month_dir.requires(Listable),
        out=monthly.ensures(File, Exists),
    )
    purge = Step(old=raw.ensures(Absent))

    services = ["green", "yellow"]
    steps: dict[str, Step] = {}
    i = 0
    while len(steps) < n_runs:
        s = services[i % len(services)]
        month_idx = i // len(services)
        y = 2020 + month_idx // 12
        m = (month_idx % 12) + 1
        at = f"{s} {y}-{m:02d}"
        src = {"service": s, "file_year": y, "file_month": m}
        steps[f"partition {at}"] = partition.bind(**src)
        if len(steps) < n_runs:
            steps[f"compact {at}"] = compact.bind(service=s, year=y, month=m)
        if len(steps) < n_runs:
            steps[f"purge {at}"] = purge.bind(**src)
        i += 1
    return steps, {"shared": False, "existing": [root]}


def build_disjoint_chain(n_runs: int) -> tuple[dict[str, Step], dict[str, Any]]:
    """N-step pipeline chain under one symbolic {root} (matches bench/effects.py)."""
    root, day = Param("root"), Param("day", type=str)
    R = P(root)

    def stage(i: int) -> Any:
        return R / f"stage{i}" / T(t"{day}.parquet")

    steps: dict[str, Step] = {"s0": Step(out=stage(0).ensures(Exists))}
    for i in range(1, n_runs - 1):
        paths: dict[str, Any] = {
            "src": stage(i - 1).requires(Readable),
            "dst": stage(i).ensures(Exists),
        }
        if i % 5 == 0:
            paths["seen"] = (R / f"stage{i - 5}").requires(Listable)
        steps[f"s{i}"] = Step(paths)
    if n_runs > 1:
        steps["purge"] = Step(old=stage(0).ensures(Absent))
    return steps, {"shared": True, "existing": [R]}


def build_wikidata(
    n_runs: int, *, deep_existing: bool = False
) -> tuple[dict[str, Step], dict[str, Any]]:
    """Build a concrete multi-stage wikidata-pq-shaped EffectGraph."""
    root = P("/wd")
    tables = ("labels", "descriptions", "aliases", "links", "claims", "entities")
    langs = ("en", "de", "fr", "es", "ja", "zh", "ru", "pt")
    steps: dict[str, Step] = {}
    chunk = 0
    while len(steps) < n_runs:
        tbl = tables[chunk % len(tables)]
        lang = langs[chunk % len(langs)]
        routed = root / "routed" / tbl / f"chunk_{chunk:05d}.parquet"
        part_dir = root / "partitioned" / tbl / lang
        part = part_dir / f"chunk_{chunk:05d}.parquet"
        audit = root / "audit" / tbl / f"chunk_{chunk:05d}.parquet"
        quar = root / "quarantine" / f"chunk_{chunk:05d}.parquet"
        state = root / "state" / f"chunk_{chunk:05d}.jsonl"
        group_lo = (chunk // 4) * 4
        group_hi = group_lo + 3
        comp = (
            root
            / "compact"
            / tbl
            / lang
            / f"chunks-{group_lo:05d}-{group_hi:05d}.parquet"
        )

        steps[f"route {chunk}"] = Step(
            out=routed.ensures(File, Exists),
            state=state.ensures(File, Exists),
        )
        if len(steps) < n_runs:
            steps[f"partition {chunk}"] = Step(
                src=routed.requires(File, Exists, Readable),
                out=part.requires(Creatable).ensures(File, Exists),
                audit=audit.ensures(File, Exists),
                quarantine=quar.ensures(File, Exists),
            )
        if len(steps) < n_runs:
            steps[f"compact {chunk}"] = Step(
                src=part_dir.requires(Listable),
                out=comp.ensures(File, Exists),
            )
        chunk += 1
    existing = [root, root / "partitioned"] if deep_existing else [root]
    return steps, {"shared": True, "existing": existing}


def build_symbolic_mixed(
    n_runs: int, *, shared: bool
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Mixed symbolic pipeline with HeadParam, SubPath, deferred ops, PathUnion, Creatable."""
    root = Param("root")
    day = Param("day", type=str)
    rel = SubPath("rel")
    R = P(root)
    steps: dict[str, Any] = {}
    for i in range(n_runs):
        kind = i % 6
        if kind == 0:
            src = R / f"s{i}" / T(t"{day}.csv")
            dst = R / f"s{i}" / T(t"{day}.parquet")
            steps[f"sym_{i}"] = Step(
                src=src.requires(Readable),
                dst=dst.requires(Creatable).ensures(Exists),
            )
        elif kind == 1:
            base = R / f"s{i - 1}" / T(t"{day}.csv")
            steps[f"sym_{i}"] = Step(
                src=base.requires(Readable),
                dst=base.with_suffix(".done").ensures(Exists),
            )
        elif kind == 2:
            steps[f"sym_{i}"] = Step(
                src=(R / f"d{i % 4}" / rel).requires(Readable),
                dst=(R / f"out{i % 4}" / rel).requires(Writable).ensures(Exists),
            )
        elif kind == 3:
            u = union([R / f"s{i}" / "a.csv", R / f"u{i % 3}" / "b.csv"])
            dst = (R / f"out{i}" / "merged.csv").ensures(Exists)
            steps[f"sym_{i}"] = _UnionStep(
                [
                    _UnionEffect("src", u, frozenset({"read"})),
                    _UnionEffect("dst", dst, frozenset({"create"})),
                ]
            )
        elif kind == 4:
            base = R / f"s{i - 1}" / rel
            steps[f"sym_{i}"] = Step(
                parent=base.parent.requires(Dir, Exists),
                out=(R / f"s{i}" / "summary.json").ensures(Exists),
            )
        else:
            bucket = i // 12
            steps[f"sym_{i}"] = Step(
                out=(R / f"b{bucket}" / f"leaf{i}" / "data.parquet")
                .requires(Creatable)
                .ensures(Exists),
                purge=(R / f"tmp{i}" / "scratch.tmp").ensures(Absent),
            )
    return steps, {"shared": shared, "existing": [R] if shared else []}


def build_adversarial_wildcard(n_runs: int) -> tuple[dict[str, Step], dict[str, Any]]:
    """Worst-case graph: every port starts with a HeadParam + SubPath/dynamic segment."""
    root = Param("root")
    R = P(root)
    steps: dict[str, Step] = {}
    for i in range(n_runs):
        s = SubPath(f"p{i}")
        d = Param(f"d{i}", type=str)
        steps[f"wild_{i}"] = Step(
            src=(R / s / T(t"{d}.in")).requires(Readable),
            dst=(R / s / T(t"{d}.out")).requires(Creatable).ensures(Exists),
        )
    return steps, {"shared": True, "existing": []}


WORKLOADS: dict[
    str, tuple[Callable[[int], tuple[dict[str, Any], dict[str, Any]]], list[int]]
] = {
    "taxi": (build_taxi, [12, 72, 144, 500, 1000]),
    "disjoint_chain": (build_disjoint_chain, [12, 72, 144, 500, 1000]),
    "wikidata": (build_wikidata, [12, 72, 144, 500, 1000]),
    "wikidata_deep": (
        lambda n: build_wikidata(n, deep_existing=True),
        [12, 72, 144, 500, 1000],
    ),
    "symbolic_shared": (
        lambda n: build_symbolic_mixed(n, shared=True),
        [12, 72, 144, 500],
    ),
    "symbolic_indep": (
        lambda n: build_symbolic_mixed(n, shared=False),
        [12, 72, 144],
    ),
    "adversarial_wildcard": (build_adversarial_wildcard, [12, 72, 144]),
}


# ---------------------------------------------------------------------------
# Instrumentation & measurement
# ---------------------------------------------------------------------------


def _instrument_counts(steps: dict[str, Any], kwargs: dict[str, Any]) -> dict[str, int]:
    """Count _analysis, _apart, and overlap calls during EffectGraph construction."""
    orig_analysis = EffectGraph._analysis
    orig_apart = EffectGraph._apart
    orig_overlaps = effects_mod.overlaps
    counts = {
        "analysis_calls": 0,
        "apart_calls": 0,
        "new_analyses": 0,
        "parent_overlaps": 0,
    }

    def wrapped_analysis(self: EffectGraph, a: Any, b: Any) -> Any:
        counts["analysis_calls"] += 1
        before = len(self._analyses)
        res = orig_analysis(self, a, b)
        if len(self._analyses) > before:
            counts["new_analyses"] += 1
        return res

    def wrapped_apart(self: EffectGraph, a: Any, b: Any) -> bool:
        counts["apart_calls"] += 1
        return orig_apart(self, a, b)

    def wrapped_overlaps(*args: Any, **kw: Any) -> Any:
        counts["parent_overlaps"] += 1
        return orig_overlaps(*args, **kw)

    EffectGraph._analysis = wrapped_analysis  # type: ignore[method-assign]
    EffectGraph._apart = wrapped_apart  # type: ignore[method-assign]
    effects_mod.overlaps = wrapped_overlaps  # type: ignore[assignment]
    try:
        g = EffectGraph(steps, **kwargs)
    finally:
        EffectGraph._analysis = orig_analysis  # type: ignore[method-assign]
        EffectGraph._apart = orig_apart  # type: ignore[method-assign]
        effects_mod.overlaps = orig_overlaps  # type: ignore[assignment]

    counts["ports"] = len(g.ports)
    counts["edges"] = len(g.edges)
    counts["hazards"] = len(g.hazards)
    counts["conflicts"] = len(g.conflicts)
    counts["parent_conflicts"] = sum(1 for c in g.conflicts if c.via == "parent")
    counts["links"] = len(g.edges) + len(g.hazards) + len(g.conflicts)
    counts["analyses_cached"] = len(g._analyses)
    stats = getattr(g, "_prune_stats", None)
    if isinstance(stats, dict):
        for k, v in stats.items():
            counts[f"stat_{k}"] = v
    return counts


def measure_case(
    name: str,
    steps: dict[str, Any],
    kwargs: dict[str, Any],
    *,
    max_seconds: float,
    repeats: int,
) -> dict[str, Any]:
    # 1. Clean timing pass (NO tracemalloc).
    t0 = time.perf_counter()
    g = EffectGraph(steps, **kwargs)
    first_s = time.perf_counter() - t0
    times_ms = [first_s * 1e3]
    if first_s * repeats <= max_seconds:
        for _ in range(repeats - 1):
            t0 = time.perf_counter()
            EffectGraph(steps, **kwargs)
            times_ms.append((time.perf_counter() - t0) * 1e3)

    # 2. Peak memory pass (only if reasonably fast).
    peak_bytes = -1
    if first_s <= max_seconds:
        tracemalloc.start()
        _ = EffectGraph(steps, **kwargs)
        _, peak_bytes = tracemalloc.get_traced_memory()
        tracemalloc.stop()

    # 3. Call-count instrumentation pass.
    if first_s <= max_seconds:
        counts = _instrument_counts(steps, kwargs)
    else:
        counts = {
            "ports": len(g.ports),
            "edges": len(g.edges),
            "hazards": len(g.hazards),
            "conflicts": len(g.conflicts),
            "parent_conflicts": sum(1 for c in g.conflicts if c.via == "parent"),
            "links": len(g.edges) + len(g.hazards) + len(g.conflicts),
            "analyses_cached": len(g._analyses),
        }

    return {
        "workload": name,
        "n_runs": len(steps),
        "wall_ms_median": round(statistics.median(times_ms), 3),
        "wall_ms_runs": [round(t, 3) for t in times_ms],
        "peak_mb": round(peak_bytes / 1e6, 3) if peak_bytes >= 0 else None,
        "has_order": g.order() is not None,
        **counts,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--workloads", nargs="*", choices=list(WORKLOADS), default=list(WORKLOADS)
    )
    parser.add_argument("--sizes", nargs="*", type=int, default=None)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--max-seconds", type=float, default=10.0)
    parser.add_argument("--skip-over", type=float, default=10.0)
    parser.add_argument("--json", type=str, default=None)
    args = parser.parse_args()

    results: list[dict[str, Any]] = []
    print(
        f"{'workload':22} {'N':>5} {'ports':>6} {'ms':>10} {'MB':>7} "
        f"{'links':>7} {'pconf':>6} {'new_ana':>8} {'ana_call':>9} {'apart':>9}"
    )
    print("-" * 102)
    for name in args.workloads:
        builder, default_sizes = WORKLOADS[name]
        sizes = args.sizes if args.sizes is not None else default_sizes
        too_slow = False
        for n in sizes:
            if too_slow:
                row = {
                    "workload": name,
                    "n_runs": n,
                    "skipped": True,
                    "reason": f"previous N exceeded {args.skip_over}s",
                }
                results.append(row)
                print(f"{name:22} {n:5} (skipped - previous N exceeded limit)")
                continue
            steps, kwargs = builder(n)
            row = measure_case(
                name, steps, kwargs, max_seconds=args.max_seconds, repeats=args.repeats
            )
            results.append(row)
            mb = f"{row['peak_mb']:7.2f}" if row["peak_mb"] is not None else "    n/a"
            print(
                f"{row['workload']:22} {row['n_runs']:5} {row['ports']:6} "
                f"{row['wall_ms_median']:10.2f} {mb} "
                f"{row['links']:7} {row['parent_conflicts']:6} "
                f"{row.get('new_analyses', -1):8} {row.get('analysis_calls', -1):9} "
                f"{row.get('apart_calls', -1):9}"
            )
            if row["wall_ms_median"] / 1e3 > args.skip_over:
                too_slow = True

    if args.json:
        with open(args.json, "w") as f:
            json.dump(results, f, indent=2)
        print(f"\nWrote {args.json}")


if __name__ == "__main__":
    main()

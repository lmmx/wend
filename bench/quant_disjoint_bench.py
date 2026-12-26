"""Empirical + asymptotic complexity benchmark: quant_disjoint vs EffectGraph.

Measures:
1. NYC Taxi pipeline (`partition` / `compact` / `purge`) at N = 36, 72, 144
   runs (actual `EffectGraph` vs O(1) `quant_disjoint`) and N = 1000 runs
   (`quant_disjoint` measured directly; `EffectGraph` O(N^2) extrapolated from
   measured 36/72/144 fit).
2. Wikidata pipeline (`WRITE` / `COLLECT` / `KEEP`) symbolic analysis:
   open temps, `replace` ownership & refusal, unconditional vs conditional
   self-crossings under `Assume("chunk_implies_first", ...)`, `COLLECT`
   manifests, and `WRITE -> COLLECT` fan-in.
3. PR #165 value-vs-text refutation suite (verdict breakdown & timings).
"""

from __future__ import annotations

import sys
import time
from collections import Counter
from pathlib import Path

from wend import (
    Absent,
    Differ,
    Exists,
    File,
    Listable,
    P,
    Param,
    Readable,
    Segment,
    Step,
    T,
)
from wend._experimental.quant_disjoint import (
    Assume,
    Functional,
    Implies,
    StepFamily,
    analyze_family_self,
    check_open_temps,
    check_replace_ownership,
    cross_stage_fanin,
    quantify_relation,
)
from wend.effects import EffectGraph


sys.path.insert(0, str(Path(__file__).resolve().parent))
import wikidata_pq_steps as wq  # noqa: E402


def _make_taxi():
    lake = Param("lake")
    service = Segment("service", choices={"green", "yellow"})
    month_spec = {"type": int, "choices": range(1, 13)}
    fy, fm = Param("file_year", type=int), Param("file_month", **month_spec)
    y, m = Param("year", type=int), Param("month", **month_spec)

    raw = (
        P(lake)
        / "raw"
        / service
        / T(t"{service}_tripdata_{fy:04d}-{fm:02d}.parquet")
    )
    month_dir = (
        P(lake)
        / "trips"
        / T(t"service={service}")
        / T(t"year={y:04d}")
        / T(t"month={m:02d}")
    )
    trips = month_dir / T(t"from-{fy:04d}-{fm:02d}.parquet")
    monthly = P(lake) / "monthly" / service / T(t"{y:04d}-{m:02d}.parquet")

    step_part = Step(
        src=raw.requires(File, Exists, Readable), out=trips.ensures(File, Exists)
    )
    step_comp = Step(
        src=month_dir.requires(Listable), out=monthly.ensures(File, Exists)
    )
    step_purge = Step(old=raw.ensures(Absent))

    fam_part = StepFamily(
        "partition",
        step_part,
        key=["service", "file_year", "file_month"],
        open=["year", "month"],
        shared=["lake"],
    )
    fam_comp = StepFamily(
        "compact",
        step_comp,
        key=["service", "year", "month"],
        shared=["lake"],
    )
    fam_purge = StepFamily(
        "purge",
        step_purge,
        key=["service", "file_year", "file_month"],
        shared=["lake"],
    )
    return (step_part, step_comp, step_purge), (fam_part, fam_comp, fam_purge)


def _taxi_months(total_runs: int) -> list[tuple[str, int, int]]:
    """Return (service, year, month) tuples totaling ``total_runs`` step runs
    (3 steps per month-service: partition, compact, purge)."""
    n_pairs = total_runs // 3
    out: list[tuple[str, int, int]] = []
    idx = 0
    while len(out) < n_pairs:
        svc = "green" if idx % 2 == 0 else "yellow"
        offset = idx // 2
        year = 2020 + (offset // 12)
        month = (offset % 12) + 1
        out.append((svc, year, month))
        idx += 1
    return out


def _bench_taxi_effect_graph(total_runs: int) -> tuple[float, int]:
    (step_part, step_comp, step_purge), _ = _make_taxi()
    items = _taxi_months(total_runs)
    root = "/lake"
    runs: dict[str, Step] = {}
    for s, y, m in items:
        at = f"{s} {y}-{m:02d}"
        src = {"lake": root, "service": s, "file_year": y, "file_month": m}
        runs[f"partition {at}"] = step_part.bind(**src)
        runs[f"compact {at}"] = step_comp.bind(lake=root, service=s, year=y, month=m)
        runs[f"purge {at}"] = step_purge.bind(**src)
    t0 = time.perf_counter()
    graph = EffectGraph(runs, shared=False, existing=[root])
    _ = graph.conflicts
    _ = graph.dependencies()
    dt = time.perf_counter() - t0
    return dt, len(runs)


def _bench_taxi_quant_disjoint() -> tuple[float, int]:
    _, (fam_part, fam_comp, fam_purge) = _make_taxi()
    t0 = time.perf_counter()
    s1 = analyze_family_self(fam_part)
    s2 = analyze_family_self(fam_comp)
    s3 = analyze_family_self(fam_purge)
    f1 = cross_stage_fanin(fam_part, fam_comp)
    f2 = cross_stage_fanin(fam_purge, fam_comp)
    f3 = cross_stage_fanin(fam_purge, fam_part)
    dt = time.perf_counter() - t0
    q = (
        s1.symbolic_queries
        + s2.symbolic_queries
        + s3.symbolic_queries
        + f1.symbolic_queries
        + f2.symbolic_queries
        + f3.symbolic_queries
    )
    return dt, q


def _bench_wikidata() -> None:
    assume_first = Assume(
        "chunk_implies_first", Implies(Differ("chunk"), Differ("first"))
    )
    write = StepFamily(
        "WRITE",
        wq.WRITE.step,
        key=["chunk"],
        open=wq.WRITE.open,
        optional=wq.WRITE.optional,
        replace=wq.WRITE.replace,
        assumes=[assume_first],
    )
    collect = StepFamily(
        "COLLECT",
        wq.COLLECT.step,
        key=["chunk"],
        open=wq.COLLECT.open,
    )
    keep = StepFamily(
        "KEEP",
        wq.KEEP.step,
        key=["key"],
        open=wq.KEEP.open,
        replace=wq.KEEP.replace,
    )

    print("\n=== Wikidata (WRITE / COLLECT / KEEP) ===")
    t0 = time.perf_counter()
    temps = check_open_temps(write)
    t_temps = time.perf_counter() - t0
    print(f"open temps ({len(temps)} ports): {t_temps * 1000:.1f} ms")

    t0 = time.perf_counter()
    rep_ok = [check_replace_ownership(write, p) for p in sorted(write.replace)]
    rep_refs = [
        check_replace_ownership(write, p, include_assumes=False)
        for p in ("main_refs", "scholar_refs")
    ]
    rep_keep = check_replace_ownership(keep, "out")
    t_rep = time.perf_counter() - t0
    print(
        f"replace ownership ({len(rep_ok)} safe, {sum(r.status == 'refused' for r in rep_refs)} refused, keep={rep_keep.status}): "
        f"{t_rep * 1000:.1f} ms"
    )

    t0 = time.perf_counter()
    u = analyze_family_self(write, include_assumes=False)
    c = analyze_family_self(write, include_assumes=True)
    col = analyze_family_self(collect)
    col_n = analyze_family_self(
        collect, extra_constraints=[Differ("main_number"), Differ("scholar_number")]
    )
    wc = cross_stage_fanin(write, collect, candidate_coupling_keys=["chunk"])
    t_all = time.perf_counter() - t0
    print(
        f"WRITE self (uncond): {len(u.colliding_pairs)} collisions, {u.symbolic_queries} queries\n"
        f"WRITE self (Assume): {len(c.colliding_pairs)} collisions, {c.symbolic_queries} queries\n"
        f"COLLECT self (no num): {len(col.colliding_pairs)} collisions, {col.symbolic_queries} queries\n"
        f"COLLECT self (diff num): {len(col_n.colliding_pairs)} collisions, {col_n.symbolic_queries} queries\n"
        f"WRITE->COLLECT fanin: decouples={wc.decoupling_keys}, {wc.symbolic_queries} queries\n"
        f"total symbolic time: {t_all * 1000:.1f} ms"
    )


def _bench_pr165_suite() -> None:
    r, d, p, n, k = Param("root"), Param("day"), Param("p"), Param("n"), Param("k")
    n_int = Param("n", type=int)
    n_bool = Param("n", type=bool)
    f_x = Param("x", type=float)
    c_x = Param("x", type=complex)
    cases = [
        ("untyped_n_empty", P(r) / T(t"{d:d}") / T(t"{n}{k}"), [Differ("k"), Functional("day", "n")]),
        ("int_n_d", P(r) / T(t"{d:d}") / T(t"{n_int:d}{k}"), [Differ("k"), Functional("day", "n")]),
        ("int_n_empty_1s", P(r) / T(t"{d:d}") / T(t"{n_int}{k}"), [Differ("k"), Functional("day", "n")]),
        ("int_n_empty_2s", P(r) / T(t"{d:d}") / T(t"{p}{n_int}{k}"), [Differ("k"), Functional("day", "n")]),
        ("bool_n_empty", P(r) / T(t"{d:d}") / T(t"{n_bool}{k}"), [Differ("k"), Functional("day", "n")]),
        ("float_x_left", P(r) / T(t"{d:d}") / T(t"{p}{f_x}"), [Differ("p"), Functional("day", "x")]),
        ("complex_x_2s", P(r) / T(t"{d:d}") / T(t"{p}{c_x}{k}"), [Differ("k"), Functional("day", "x")]),
        ("struct_literal", P(r) / "alpha" / T(t"{k}"), []),
    ]
    print("\n=== PR #165 Value-vs-Text Suite ===")
    counts: Counter[str] = Counter()
    t0 = time.perf_counter()
    for label, expr, cs in cases:
        if label == "struct_literal":
            res = quantify_relation(expr, P(r) / "beta" / T(t"{k}"), shared=["root"])
        else:
            res = quantify_relation(expr, expr, shared=["root"], constraints=cs)
        counts[res.same.kind] += 1
        print(f"  {label:<18} same={res.same.kind:<12} ({res.same.reason})")
    dt = time.perf_counter() - t0
    print(f"  counts={dict(counts)}, total={dt * 1000:.1f} ms")


def main() -> None:
    print("=== NYC Taxi: EffectGraph O(N^2) vs quant_disjoint O(1) ===")
    qd_dt, qd_q = _bench_taxi_quant_disjoint()
    print(f"quant_disjoint (unbounded N): {qd_dt * 1000:.2f} ms, {qd_q} symbolic queries")
    measured_eg: list[tuple[int, float]] = []
    for n in (36, 72, 144):
        eg_dt, actual_n = _bench_taxi_effect_graph(n)
        measured_eg.append((actual_n, eg_dt))
        speedup = eg_dt / qd_dt if qd_dt > 0 else float("inf")
        print(
            f"  N={actual_n:>4}: EffectGraph={eg_dt * 1000:>8.1f} ms  "
            f"quant_disjoint={qd_dt * 1000:>6.2f} ms  speedup={speedup:>7.1f}x  "
            f"queries={qd_q}"
        )
    # Quadratic extrapolation for N = 1000 (explicitly labeled as extrapolated).
    n_ref, dt_ref = measured_eg[-1]
    extrap_1000 = dt_ref * (1000 / n_ref) ** 2
    print(
        f"  N=1000: EffectGraph~{extrap_1000:>8.1f} s (O(N^2) extrapolated from N={n_ref})  "
        f"quant_disjoint={qd_dt * 1000:>6.2f} ms (measured O(1))  "
        f"proj_speedup~{extrap_1000 / qd_dt:>7.0f}x  queries={qd_q}"
    )

    _bench_wikidata()
    _bench_pr165_suite()


if __name__ == "__main__":
    main()

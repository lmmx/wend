"""Benchmark comparing ``wend._runs.relate_runs`` vs
``wend._experimental.run_relations.relate_runs``.

Reproduces the hard-expression suite style from ``docs/journal/2026-12-24-runs.md``
(700 deterministic expressions) plus dedicated deferred-op/cross-format/SubPath,
``bench/wikidata_pq_steps.py``, and NYC taxi suites. Reports exact
``unknown -> never`` / ``unknown -> sometimes`` reductions, witness
verification, contradictions, and wall-clock time.
"""

from __future__ import annotations

import functools
import operator
import random
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

from wend import P, Param, Segment, SubPath, T
from wend._experimental.run_relations import (
    Differ,
    DifferCanonical,
    Functional,
    Implies,
    Same,
    _constraint_holds,
)
from wend._experimental.run_relations import (
    relate_runs as ext_relate_runs,
)
from wend._relate import lexically
from wend._runs import relate_runs as base_relate_runs


sys.path.insert(0, str(Path(__file__).parent))
import wikidata_pq_steps as wq  # noqa: E402


root = Param("root")
a, b = Param("a"), Param("b")
n = Param("n", type=int)
s = Param("s", type=str)
x = Param("x", type=float)
R = P(root)
choice = Segment("c", choices=["p", "p-q", "q"])
rel, rel1, rel2 = SubPath("rel"), SubPath("rel1"), SubPath("rel2")

BASE_FIELDS = [
    t"{a}",
    t"{b}",
    t"{n}",
    t"{n:d}",
    t"{n:03d}",
    t"{n:04d}",
    t"{n:0<3d}",
    t"{n:x}",
    t"{n:04x}",
    t"{n:o}",
    t"{n:>6d}",
    t"{n:,d}",
    t"{n:_d}",
    t"{s:.2}",
    t"{s:<5}",
    t"{s:>5}",
    t"{a:.2}",
    t"{a!r}",
    t"{choice}",
    t"{choice:_<3}",
    t"-",
    t"x",
    t".",
    t"_",
    t"1",
]


def _make_hard_suite(count: int = 700, seed: int = 0) -> list[tuple[Any, Any, tuple[Any, ...]]]:
    """Generate ``count`` deterministic hard expression pairs in the style of
    ``docs/journal/2026-12-24-runs.md`` (repeated names, lossy formats,
    cross-format specs, SubPaths, deferred ops)."""
    rng = random.Random(seed)
    items: list[tuple[Any, Any, tuple[Any, ...]]] = []
    seen: set[tuple[str, str, tuple[str, ...]]] = set()
    while len(items) < count:
        def build_one() -> Any:
            e = R
            length = rng.randint(1, 3)
            for _ in range(length):
                kind = rng.choice("tttps")
                if kind == "s":
                    e = e / SubPath(rng.choice(["rel", "rel2"]))
                elif kind == "p":
                    e = e / rng.choice([a, b, choice])
                else:
                    fs = rng.choices(BASE_FIELDS, k=rng.randint(1, 3))
                    e = e / T(functools.reduce(operator.add, fs, t"k"))
            op = rng.randint(0, 7)
            if op == 0:
                e = e.with_suffix(".z")
            elif op == 1:
                e = e.parent
            return e

        ea = build_one()
        # Half self-pairs (same expr), half cross-pairs (e.g. cross-format / SubPath)
        eb = ea if rng.random() < 0.5 else build_one()
        key_names = sorted((ea.param_names | eb.param_names) - {"root"})
        if not key_names:
            key_names = ["a"]
        cons: tuple[Any, ...] = (Same("root"), Differ(*key_names))
        sig = (ea.pattern, eb.pattern, tuple(key_names))
        if sig in seen:
            continue
        seen.add(sig)
        items.append((ea, eb, cons))
    return items


def _make_targeted_suite() -> list[tuple[str, Any, Any, tuple[Any, ...], bool]]:
    """(label, ea, eb, constraints, base_supported)."""
    day_s = Param("day", type=str)
    day_i = Param("day", type=int)
    day_u = Param("day")
    return [
        ("xform 04d vs d", R / T(t"{n:04d}"), R / T(t"{n:d}"), (Same("root"), Differ("n")), True),
        ("xform x vs 04x", R / T(t"{n:x}"), R / T(t"{n:04x}"), (Same("root"), Differ("n")), True),
        ("xform x vs 04X", R / T(t"{n:x}"), R / T(t"{n:04X}"), (Same("root"), Differ("n")), True),
        ("xform o vs 04o", R / T(t"{n:o}"), R / T(t"{n:04o}"), (Same("root"), Differ("n")), True),
        ("xform b vs 08b", R / T(t"{n:b}"), R / T(t"{n:08b}"), (Same("root"), Differ("n")), True),
        ("xform 04d vs >6d", R / T(t"{n:04d}"), R / T(t"{n:>6d}"), (Same("root"), Differ("n")), True),
        ("xform ,d vs _d", R / T(t"{n:,d}"), R / T(t"{n:_d}"), (Same("root"), Differ("n")), True),
        ("xform +d vs  d", R / T(t"{n:+d}"), R / T(t"{n: d}"), (Same("root"), Differ("n")), True),
        ("xform d vs x (collide)", R / T(t"{n:d}"), R / T(t"{n:x}"), (Same("root"), Differ("n")), True),
        ("prefix SubPath vs seg", R / T(t"{n:04d}") / rel / "out.parquet", R / T(t"{n:04d}"), (Same("root"), Differ("n")), True),
        ("prefix two SubPaths", R / T(t"{n:04d}") / rel1, R / T(t"{n:04d}") / rel2, (Same("root"), Differ("n")), True),
        ("deferred with_suffix int", (R / T(t"{day_i:04d}.csv")).with_suffix(".parquet"), (R / T(t"{day_i:04d}.csv")).with_suffix(".parquet"), (Same("root"), Differ("day")), True),
        ("deferred with_suffix str (dot-stem)", (R / T(t"{day_s}.csv")).with_suffix(".parquet"), (R / T(t"{day_s}.csv")).with_suffix(".parquet"), (Same("root"), Differ("day")), True),
        ("deferred with_stem str", (R / T(t"{a}.csv")).with_stem(day_s), (R / T(t"{a}.csv")).with_stem(day_s), (Same("root"), Differ("day")), True),
        ("deferred parent SubPath vs sibling", (R / T(t"{n:04d}") / rel).parent, R / T(t"{n:04d}") / "x", (Same("root"), Differ("n")), True),
        ("witness inside (a:.3)", R / T(t"{a:.3}") / "child", R / T(t"{a:.3}"), (Same("root"), Differ("a")), True),
        ("witness contains (a:.3)", R / T(t"{a:.3}"), R / T(t"{a:.3}") / "child", (Same("root"), Differ("a")), True),
        ("witness inside (a-b)", R / T(t"{a}-{b}") / rel1, R / T(t"{a}") / rel2, (Same("root"), Differ("a", "b")), True),
        ("witness noninj s:<5", R / T(t"{s:<5}"), R / T(t"{s:<5}"), (Same("root"), Differ("s")), True),
        ("witness noninj s:>5", R / T(t"{s:>5}"), R / T(t"{s:>5}"), (Same("root"), Differ("s")), True),
        ("witness noninj x:.1f", R / T(t"{x:.1f}"), R / T(t"{x:.1f}"), (Same("root"), Differ("x")), True),
        ("SubPath DifferCanonical", R / rel / "out.parquet", R / rel / "out.parquet", (Same("root"), DifferCanonical("rel")), False),
        ("HeadParam DifferCanonical", P(Param("h")) / T(t"{a}.csv"), P(Param("h")) / T(t"{a}.csv"), (DifferCanonical("h"),), False),
        ("Functional(day, today) typed", R / T(t"{day_i}.csv"), R / T(t"{day_i}.csv"), (Same("root"), Differ("today"), Functional("day", "today")), False),
        ("Functional(day, today) untyped", R / T(t"{day_u}.csv"), R / T(t"{day_u}.csv"), (Same("root"), Differ("today"), Functional("day", "today")), False),
    ]


def _make_pipeline_suite() -> list[tuple[str, Any, Any, tuple[Any, ...], bool]]:
    # wikidata-pq
    ref = wq.REFS["main"]
    part_pad = wq.SETS["main"] / "routed" / T(t"chunk_{Param('chunk', type=int):04d}.parquet")
    part_plain = wq.SETS["main"] / "routed" / T(t"chunk_{Param('chunk', type=int)}.parquet")
    part_col = wq.SETS["main"] / T(t"chunk_{Param('main_number', type=int)}.parquet")
    keep_out = P(root) / Segment("key") / T(t"{Segment('name')}.parquet")
    # NYC taxi
    lake = Param("lake")
    of_y = Param("of_year", type=int)
    of_m = Param("of", type=int, choices=range(1, 13))
    yr = Param("year", type=int)
    mo = Param("month", type=int, choices=range(1, 13))
    taxi_out = P(lake) / "trips" / T(t"year={yr:04d}") / T(t"month={mo:02d}") / T(t"from-{of_y:04d}-{of_m:02d}.csv")
    taxi_out_d = P(lake) / "trips" / T(t"year={yr:d}") / T(t"month={mo:d}") / T(t"from-{of_y:d}-{of_m:d}.csv")
    taxi_dir = P(lake) / "trips" / T(t"year={yr:04d}") / T(t"month={mo:02d}")
    taxi_raw = P(lake) / "raw" / T(t"{of_y:04d}-{of_m:02d}.csv")
    taxi_sub = P(lake) / "trips" / T(t"year={yr:04d}") / T(t"month={mo:02d}") / rel
    return [
        ("wq REFS raw", ref, ref, (Same("root", "release"), Differ("chunk")), True),
        ("wq REFS Implies(chunk->first)", ref, ref, (Same("root", "release"), Differ("chunk"), Implies(Differ("chunk"), Differ("first"))), False),
        ("wq WRITE pad vs plain", part_pad, part_plain, (Same("root", "release"), Differ("chunk")), True),
        ("wq COLLECT numbered", part_col, part_col, (Same("root", "release"), Differ("main_number")), True),
        ("wq KEEP", keep_out, keep_out, (Same("root"), Differ("key")), True),
        ("taxi split vs split", taxi_out, taxi_out, (Same("lake"), Differ("of_year", "of")), True),
        ("taxi split pad vs d", taxi_out, taxi_out_d, (Same("lake"), Differ("of_year", "of")), True),
        ("taxi split vs merge dir", taxi_out, taxi_dir, (Same("lake"), Differ("year", "month")), True),
        ("taxi subpath vs merge dir", taxi_sub, taxi_dir, (Same("lake"), Differ("year", "month")), True),
        ("taxi raw vs purge", taxi_raw, taxi_raw, (Same("lake"), Differ("of_year", "of")), True),
    ]


def _verify_witness(ea: Any, eb: Any, rel: Any, cons: tuple[Any, ...]) -> None:
    for ex in rel.examples:
        pa = ea.render(ex.a_bindings)
        pb = eb.render(ex.b_bindings)
        assert pa == ex.a_path and pb == ex.b_path, f"render mismatch: {ex}"
        assert lexically(pa, pb) == ex.how, f"lexically mismatch: {ex}"
        for con in cons:
            assert _constraint_holds(con, ex.a_bindings, ex.b_bindings), (
                f"constraint violated {con}: {ex}"
            )


def run_hard_bench() -> None:
    items = _make_hard_suite(count=700, seed=0)
    t0 = time.perf_counter()
    base_res = [base_relate_runs(ea, eb, *cons) for ea, eb, cons in items]
    t_base = time.perf_counter() - t0

    t1 = time.perf_counter()
    ext_res = [ext_relate_runs(ea, eb, *cons) for ea, eb, cons in items]
    t_ext = time.perf_counter() - t1

    print(f"=== Hard Expression Suite (n={len(items)}) ===")
    print(f"Wall-clock: master={t_base:.3f}s  run_relations={t_ext:.3f}s  ratio={t_ext/t_base:.2f}x")
    unverified = 0
    for (ea, eb, cons), er in zip(items, ext_res, strict=True):
        try:
            _verify_witness(ea, eb, er, cons)
        except AssertionError as exc:
            unverified += 1
            print(f"  UNVERIFIED: {exc}")

    for how in ("same", "inside", "contains"):
        cb = Counter(r[how] for r in base_res)
        ce = Counter(r[how] for r in ext_res)
        trans = Counter((b[how], e[how]) for b, e in zip(base_res, ext_res, strict=True))
        print(f"  [{how}]")
        print(f"    master:        never={cb['never']:3d}  sometimes={cb['sometimes']:3d}  unknown={cb['unknown']:3d}  always={cb['always']:3d}")
        print(f"    run_relations: never={ce['never']:3d}  sometimes={ce['sometimes']:3d}  unknown={ce['unknown']:3d}  always={ce['always']:3d}")
        print(
            f"    unknown->never={trans['unknown', 'never']}  "
            f"unknown->sometimes={trans['unknown', 'sometimes']}  "
            f"sometimes->never={trans['sometimes', 'never']}  "
            f"never->nonnever={sum(v for (x, y), v in trans.items() if x == 'never' and y != 'never')}"
        )
    print(f"  unverified witnesses: {unverified}")


def run_named_suite(title: str, suite: list[tuple[str, Any, Any, tuple[Any, ...], bool]]) -> None:
    print(f"\n=== {title} (n={len(suite)}) ===")
    for label, ea, eb, cons, base_ok in suite:
        b_str = "N/A (new constraint)"
        if base_ok:
            br = base_relate_runs(ea, eb, *cons)
            b_str = f"s={br.same:9s} i={br.inside:9s} c={br.contains:9s}"
        er = ext_relate_runs(ea, eb, *cons)
        _verify_witness(ea, eb, er, cons)
        e_str = f"s={er.same:9s} i={er.inside:9s} c={er.contains:9s}"
        print(f"  {label:38s} | base: {b_str:36s} | ext: {e_str}")


def main() -> None:
    run_hard_bench()
    run_named_suite("Targeted Deferred / Cross-Format / SubPath Suite", _make_targeted_suite())
    run_named_suite("Pipeline Suite (wikidata-pq + NYC taxi)", _make_pipeline_suite())


if __name__ == "__main__":
    main()

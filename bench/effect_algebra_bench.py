"""Quantitative benchmark for ``wend._experimental.effect_algebra``.

Run with: ``uv run --no-sync python bench/effect_algebra_bench.py``

Measures:
1. All 8 pipelines from ``bench/effects_corpus.py``:
   - dual-outcome must facts (norm vs abort), obligations by status, clashes
   - rerun/idempotency safety under ``atomic_commit=False`` vs ``atomic_commit=True``
2. ``bench/wikidata_pq_steps.py`` (``WRITE``, ``COLLECT``, ``KEEP``):
   - explicit ``Temp`` descriptors, ``Alt`` optional main/scholar parts, ``Replace``
     delete-verb visibility, cross-key ``Each`` clashes, rerun safety, and
     ``fuse(Seq(Each(WRITE), Each(COLLECT)))``
3. Synthetic multi-stage ``Each`` pipelines comparing barriered vs fused execution.
"""

from __future__ import annotations

import collections
import contextlib
import io
import pathlib
import sys
import time
from typing import Any

from wend import (
    Absent,
    Creatable,
    Exists,
    File,
    Listable,
    P,
    Param,
    Readable,
    Step,
    T,
    Writable,
)
from wend._experimental.effect_algebra import (
    Alt,
    Atomic,
    Each,
    Seq,
    Temp,
    fuse,
    rerun_analysis,
    summarize,
)
from wend.effects import EffectGraph


ROOT_DIR = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR / "bench"))
sys.path.insert(0, str(ROOT_DIR / "examples"))

with contextlib.redirect_stdout(io.StringIO()):
    import effects_corpus as ec  # noqa: E402
import wikidata_pq_steps as wpq  # noqa: E402


def _reads(e: Any) -> Any:
    return e.requires(File, Exists, Readable)


def _makes(e: Any) -> Any:
    return e.requires(Absent, Creatable).ensures(File, Exists)


def _writes(e: Any) -> Any:
    return e.requires(Writable).ensures(File, Exists)


def _chain(steps: dict[str, Step], existing: list[Any], *, atomic_commit: bool) -> Any:
    term = None
    for name, step in steps.items():
        at = Atomic.from_step(
            name, step, atomic_commit=atomic_commit, existing=existing
        )
        term = at if term is None else Seq(term, at)
    assert term is not None
    return term


def bench_effects_corpus() -> None:
    print("=== 1. effects_corpus (8 pipelines) ===")
    t0 = time.perf_counter()
    step_rerun_na = collections.Counter()
    step_rerun_ac = collections.Counter()
    pipe_rerun_na = collections.Counter()
    pipe_rerun_ac = collections.Counter()

    for name, steps in ec.PIPES.items():
        existing = [ec.R] if name not in ("build", "checkpoints") else []
        g = EffectGraph(steps, existing=existing, builtin_values=True)
        g_obs = collections.Counter(o.status for o in g.obligations()) if g.stages() else {}

        order = g.order() or list(steps)
        ordered_steps = {s: steps[s] for s in order}
        term_na = _chain(ordered_steps, existing, atomic_commit=False)
        term_ac = _chain(ordered_steps, existing, atomic_commit=True)

        s_na = summarize(term_na, existing=existing)
        rep_na = rerun_analysis(term_na, existing=existing)
        rep_ac = rerun_analysis(term_ac, existing=existing)
        pipe_rerun_na[rep_na.status] += 1
        pipe_rerun_ac[rep_ac.status] += 1

        # Per-step rerun classification.
        for sname, step in steps.items():
            r_na = rerun_analysis(
                Atomic.from_step(sname, step, atomic_commit=False, existing=existing),
                existing=existing,
            )
            r_ac = rerun_analysis(
                Atomic.from_step(sname, step, atomic_commit=True, existing=existing),
                existing=existing,
            )
            step_rerun_na[r_na.status] += 1
            step_rerun_ac[r_ac.status] += 1

        ea_obs = collections.Counter(o.status for o in s_na.req)
        print(
            f"  {name:12} | norm_must={len(s_na.norm.must_facts):2} "
            f"abort_must={len(s_na.abort.must_facts):2} | "
            f"EG_obs={dict(g_obs)} | EA_obs={dict(ea_obs)} | "
            f"rerun(ac=F)={rep_na.status:7} rerun(ac=T)={rep_ac.status:7}"
        )

    dt = (time.perf_counter() - t0) * 1000
    print(f"  per-step rerun (atomic_commit=False): {dict(step_rerun_na)}")
    print(f"  per-step rerun (atomic_commit=True):  {dict(step_rerun_ac)}")
    print(f"  pipeline rerun (atomic_commit=False): {dict(pipe_rerun_na)}")
    print(f"  pipeline rerun (atomic_commit=True):  {dict(pipe_rerun_ac)}")
    print(f"  elapsed: {dt:.1f} ms\n")


def bench_wikidata_pq() -> None:
    print("=== 2. wikidata_pq_steps (WRITE / COLLECT / KEEP) ===")
    t0 = time.perf_counter()
    existing = [P(wpq.root)]

    write_temps = (
        Temp("main_part_tmp", wpq.SETS["main"] / "routed" / T(t"chunk_{wpq.chunk}.tmp")),
        Temp("scholar_part_tmp", wpq.SETS["scholar"] / "routed" / T(t"chunk_{wpq.chunk}.tmp")),
    )
    t_write = Atomic.from_runs("write", wpq.WRITE, temps=write_temps, existing=existing)
    t_collect = Atomic.from_runs("collect", wpq.COLLECT, existing=existing)
    t_keep = Atomic.from_runs("keep", wpq.KEEP, existing=existing)

    for label, term, key, shared in (
        ("WRITE", t_write, ("chunk",), ("root", "release")),
        ("COLLECT", t_collect, ("chunk",), ("root", "release")),
        ("KEEP", t_keep, ("key",), ("root",)),
    ):
        s = summarize(term, existing=existing)
        rep = rerun_analysis(term, existing=existing)
        n_rep_del = sum(1 for m in s.norm.may_mutations if m.kind == "replace" and "delete" in m.verbs)
        n_temps = sum(1 for m in s.norm.may_mutations if m.kind == "temp")
        each_s = summarize(Each(key, term, shared=shared), existing=existing)
        non_parent_clashes = [c for c in each_s.clashes if c.via != "parent"]
        print(
            f"  {label:8} | norm_must={len(s.norm.must_facts):2} "
            f"abort_must={len(s.abort.must_facts):2} | "
            f"replace_del_muts={n_rep_del:2} temp_muts={n_temps:2} | "
            f"rerun={rep.status:7} (findings={len(rep.findings)}) | "
            f"each_clashes={len(non_parent_clashes)} (total w/ parent={len(each_s.clashes)})"
        )

    # Optional main/scholar parts via Alt.
    main_part = wpq.SETS["main"] / "routed" / T(t"chunk_{wpq.chunk}.parquet")
    scholar_part = wpq.SETS["scholar"] / "routed" / T(t"chunk_{wpq.chunk}.parquet")
    opt_parts = Seq(
        Alt(
            Atomic.from_step("m_yes", Step(p=main_part.ensures(File, Exists)), existing=existing),
            Atomic.from_step("m_no", Step(p=main_part.ensures(Absent)), existing=existing),
        ),
        Alt(
            Atomic.from_step("s_yes", Step(p=scholar_part.ensures(File, Exists)), existing=existing),
            Atomic.from_step("s_no", Step(p=scholar_part.ensures(Absent)), existing=existing),
        ),
    )
    so = summarize(opt_parts, existing=existing)
    print(
        f"  Alt(main?, scholar?) | norm_must={len(so.norm.must_facts)} "
        f"norm_muts={len(so.norm.may_mutations)} (neither exists nor absent guaranteed)"
    )

    # Fuse WRITE ; COLLECT.
    dec_wc = fuse(
        Seq(
            Each("chunk", t_write, shared=("root", "release")),
            Each("chunk", t_collect, shared=("root", "release")),
        ),
        existing=existing,
    )
    print(f"  fuse(Each(WRITE); Each(COLLECT)): fusible={dec_wc.fusible} reasons={len(dec_wc.reasons)}")
    for r in dec_wc.reasons[:3]:
        print(f"    - {r}")
    print(f"  elapsed: {(time.perf_counter() - t0) * 1000:.1f} ms\n")


def bench_fusion_suite() -> None:
    print("=== 3. Synthetic multi-stage Each fusion suite ===")
    t0 = time.perf_counter()
    root, k = Param("root"), Param("k", type=str)
    r = P(root)

    out_d, done_d, sub_d = r / "out", r / "done", r / "sub"
    base = (r, out_d, done_d)
    cases: list[tuple[str, Any, list[Any], bool]] = [
        (
            "disjoint_map_map",
            Seq(
                Each("k", Atomic.from_step("a", Step(o=_writes(out_d / T(t"{k}.csv"))), existing=base), shared=("root",)),
                Each("k", Atomic.from_step("b", Step(i=_reads(out_d / T(t"{k}.csv")), o=_writes(done_d / T(t"{k}.ok"))), existing=base), shared=("root",)),
            ),
            list(base),
            True,
        ),
        (
            "disjoint_map_map_serial",
            Seq(
                Each("k", Atomic.from_step("a", Step(o=_writes(out_d / T(t"{k}.csv"))), existing=(r,)), shared=("root",), parallel=False),
                Each("k", Atomic.from_step("b", Step(i=_reads(out_d / T(t"{k}.csv")), o=_writes(done_d / T(t"{k}.ok"))), existing=(r,)), shared=("root",), parallel=False),
            ),
            [r],
            True,
        ),
        (
            "shared_readonly_cfg",
            Seq(
                Each("k", Atomic.from_step("a", Step(c=_reads(r / "cfg.json"), o=_writes(out_d / T(t"{k}.csv"))), existing=base), shared=("root",)),
                Each("k", Atomic.from_step("b", Step(c=_reads(r / "cfg.json"), i=_reads(out_d / T(t"{k}.csv")), o=_writes(done_d / T(t"{k}.ok"))), existing=base), shared=("root",)),
            ),
            list(base),
            True,
        ),
        (
            "map_reduce_barrier",
            Seq(
                Each("k", Atomic.from_step("a", Step(o=_writes(r / "feat" / T(t"{k}.npz"))), existing=(r, r / "feat", r / "eval")), shared=("root",)),
                Each("k", Atomic.from_step("b", Step(i=(r / "feat").requires(Listable), o=_writes(r / "eval" / T(t"{k}.json"))), existing=(r, r / "feat", r / "eval")), shared=("root",)),
            ),
            [r, r / "feat", r / "eval"],
            False,
        ),
        (
            "reverse_state_update",
            Seq(
                Each("k", Atomic.from_step("a", Step(s=_reads(r / "state.json"), o=_writes(out_d / T(t"{k}.csv"))), existing=base), shared=("root",)),
                Each("k", Atomic.from_step("b", Step(i=_reads(out_d / T(t"{k}.csv")), s=_writes(r / "state.json")), existing=base), shared=("root",)),
            ),
            list(base),
            False,
        ),
        (
            "abort_only_crash_log",
            Seq(
                Each("k", Atomic.from_step("a", Step(o=_writes(out_d / T(t"{k}.csv"))), abort_temps=(Temp("crash", r / "staging" / "crash.log"),), existing=base), shared=("root",)),
                Each("k", Atomic.from_step("b", Step(i=(r / "staging").requires(Listable), o=_writes(done_d / T(t"{k}.ok"))), existing=base), shared=("root",)),
            ),
            list(base),
            False,
        ),
        (
            "missing_parent_no_existing",
            Seq(
                Each("k", Atomic.from_step("a", Step(o=_makes(sub_d / T(t"{k}.a"))), existing=(r,)), shared=("root",)),
                Each("k", Atomic.from_step("b", Step(o=_makes(sub_d / T(t"{k}.b"))), existing=(r,)), shared=("root",)),
            ),
            [r],
            False,
        ),
        (
            "existing_parent_ok",
            Seq(
                Each("k", Atomic.from_step("a", Step(o=_makes(sub_d / T(t"{k}.a"))), existing=(r, sub_d)), shared=("root",)),
                Each("k", Atomic.from_step("b", Step(o=_makes(sub_d / T(t"{k}.b"))), existing=(r, sub_d)), shared=("root",)),
            ),
            [r, sub_d],
            True,
        ),
    ]

    fusible_n = 0
    for name, term, existing, expected in cases:
        dec = fuse(term, existing=existing)
        assert dec.fusible == expected, f"{name}: got {dec.fusible}, expected {expected}"
        if dec.fusible:
            fusible_n += 1
        barriers_before = 1
        barriers_after = 0 if dec.fusible else 1
        why = dec.reasons[0] if dec.reasons else "non-interfering across all 4 checks"
        print(
            f"  {name:27} | fusible={str(dec.fusible):5} | "
            f"barriers {barriers_before}->{barriers_after} | {why}"
        )
    print(f"  summary: {fusible_n}/{len(cases)} pipelines fused")
    print(f"  elapsed: {(time.perf_counter() - t0) * 1000:.1f} ms")


def main() -> None:
    bench_effects_corpus()
    bench_wikidata_pq()
    bench_fusion_suite()


if __name__ == "__main__":
    main()

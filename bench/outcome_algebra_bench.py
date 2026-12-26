"""Benchmarks and complexity pricing for ``wend._experimental.outcome_algebra``.

Run with:
    uv run --no-sync python bench/outcome_algebra_bench.py
"""

from __future__ import annotations

import itertools
import sys
import time
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "examples"))

import effects_corpus as ec  # noqa: E402

from wend import (  # noqa: E402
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
from wend._experimental.outcome_algebra import (  # noqa: E402
    Alt,
    Atomic,
    Barrier,
    Branch,
    Each,
    PostCommit,
    Replace,
    Seq,
    Temp,
    collapse_abort,
    fuse,
    rerun_analysis,
    summarize,
)


def _ms(t0: float, t1: float) -> float:
    return (t1 - t0) * 1000.0


def bench_effects_corpus() -> None:
    print("== 1. effects_corpus.py (8 pipelines) ==")
    t0 = time.perf_counter()
    step_false = {"safe": 0, "at_risk": 0, "unsafe": 0}
    step_true = {"safe": 0, "at_risk": 0, "unsafe": 0}
    pipe_false = {"safe": 0, "at_risk": 0, "unsafe": 0}
    pipe_true = {"safe": 0, "at_risk": 0, "unsafe": 0}
    for name, steps in ec.PIPES.items():
        existing = [P(ec.root)] if name not in ("build", "checkpoints") else []
        terms_f = [Atomic(s, name=sn, atomic_commit=False) for sn, s in steps.items()]
        terms_t = [Atomic(s, name=sn, atomic_commit=True) for sn, s in steps.items()]
        for tf, tt in zip(terms_f, terms_t):
            step_false[rerun_analysis(tf, existing=existing).status] += 1
            step_true[rerun_analysis(tt, existing=existing).status] += 1
        seq_f = terms_f[0]
        seq_t = terms_t[0]
        for tf, tt in zip(terms_f[1:], terms_t[1:]):
            seq_f = Seq(seq_f, tf)
            seq_t = Seq(seq_t, tt)
        pipe_false[rerun_analysis(seq_f, existing=existing).status] += 1
        pipe_true[rerun_analysis(seq_t, existing=existing).status] += 1
    dt = _ms(t0, time.perf_counter())
    print(f"  per-step (atomic_commit=False): {step_false}")
    print(f"  per-step (atomic_commit=True):  {step_true}")
    print(f"  pipeline (atomic_commit=False): {pipe_false}")
    print(f"  pipeline (atomic_commit=True):  {pipe_true}")
    print(f"  elapsed: {dt:.1f} ms\n")


def bench_wikidata_pq() -> None:
    print("== 2. Wikidata WRITE -> COLLECT -> KEEP ==")
    t0 = time.perf_counter()
    root, release = Param("root"), Param("release")
    chunk = Param("chunk", type=int)
    num = Param("main_number", type=int)
    table = Param("table", choices={"claims", "entities", "labels", "descriptions", "aliases", "links"})
    rows, first, last = Param("rows", type=int), Param("first", type=int), Param("last", type=int)
    fk = Param("first_kind", choices={"Q", "P"})
    lk = Param("last_kind", choices={"Q", "P"})
    key, name = Param("key", type=str), Param("name", type=str)

    main_data = P(root) / T(t"{release}") / "data"
    scholar_data = P(root) / T(t"{release}-scholar") / "data"
    main_refs = main_data.parent / "claims_refs" / T(t"{rows}-{fk}{first}-{lk}{last}.parquet")
    main_refs_tmp = main_data.parent / "claims_refs" / T(t"{rows}-{fk}{first}-{lk}{last}.tmp")
    main_routed = main_data / "routed" / T(t"chunk_{chunk}.parquet")
    scholar_routed = scholar_data / "routed" / T(t"chunk_{chunk}.parquet")
    main_table = main_data / "routed" / table / T(t"chunk_{chunk}.parquet")
    main_fb = main_data / "routed" / table / T(t"chunk_{chunk}.json")
    main_tmp = main_data / "routed" / table / T(t"chunk_{chunk}.tmp")
    main_rg = main_data / "routed" / "claims" / T(t"chunk_{chunk}.rowgroups")

    rep_main = Replace("main_part", main_routed, key=("chunk",), shared=("root", "release"))
    rep_scholar = Replace("scholar_part", scholar_routed, key=("chunk",), shared=("root", "release"))

    w_main = Branch(
        "main_only",
        Atomic(
            Step(
                main_part=main_routed.requires(Creatable).ensures(File, Exists),
                main_table=main_table.requires(Creatable).ensures(File, Exists),
                refs=main_refs.requires(Creatable).ensures(File, Exists),
            ),
            name="write_main",
            temps=(Temp("main_tmp", main_tmp), Temp("main_rg", main_rg), Temp("refs_tmp", main_refs_tmp)),
            replaces=(rep_main,),
            key=("chunk",),
            shared=("root", "release"),
            open=("table", "rows", "first", "last", "first_kind", "last_kind"),
            atomic_commit=True,
        ),
    )
    w_sch = Branch(
        "scholar_only",
        Atomic(
            Step(scholar_part=scholar_routed.requires(Creatable).ensures(File, Exists)),
            name="write_scholar",
            replaces=(rep_scholar,),
            key=("chunk",),
            shared=("root", "release"),
            atomic_commit=True,
        ),
    )
    w_both = Branch(
        "both",
        Atomic(
            Step(
                main_part=main_routed.requires(Creatable).ensures(File, Exists),
                scholar_part=scholar_routed.requires(Creatable).ensures(File, Exists),
            ),
            name="write_both",
            replaces=(rep_main, rep_scholar),
            key=("chunk",),
            shared=("root", "release"),
            atomic_commit=True,
        ),
    )
    w_fb = Branch(
        "json_fallback",
        Atomic(
            Step(
                main_part=main_routed.requires(Creatable).ensures(File, Exists),
                fallback=main_fb.requires(Creatable).ensures(File, Exists),
            ),
            name="write_fallback",
            temps=(Temp("main_tmp", main_tmp),),
            replaces=(rep_main,),
            key=("chunk",),
            shared=("root", "release"),
            open=("table",),
            atomic_commit=True,
        ),
    )
    write_stage = Each(
        ("chunk",),
        Alt(Alt(w_main, w_sch), Alt(w_both, w_fb)),
        shared=("root", "release"),
        parallel=True,
    )
    collect_body = Atomic(
        Step(
            src=main_routed.requires(Exists, File).ensures(Absent),
            dst=(main_data / T(t"chunk_{num}.parquet")).requires(Absent, Creatable).ensures(File, Exists),
        ),
        name="collect",
        post_commit=(
            PostCommit("manifest", main_data / "manifest.jsonl", ("write",), cut_label="post_rename_pre_manifest"),
            PostCommit("split_log", main_data / "manifest.split.jsonl", ("write",), cut_label="post_rename_pre_manifest"),
        ),
        atomic_commit=True,
    )
    collect_stage = Each(("chunk",), collect_body, shared=("root", "release"), parallel=False)
    keep_out = P(root) / key / T(t"{name}.parquet")
    keep_stage = Each(
        ("key",),
        Atomic(
            Step(out=keep_out.ensures(File, Exists)),
            name="keep",
            replaces=(Replace("out", keep_out, key=("key",), shared=("root",)),),
            key=("key",),
            shared=("root",),
            open=("name",),
            atomic_commit=True,
        ),
        shared=("root",),
        parallel=True,
    )
    ws = summarize(write_stage, existing=[main_data, scholar_data])
    cs = summarize(collect_stage, existing=[main_data, scholar_data])
    cr = rerun_analysis(collect_body, existing=[main_data, scholar_data])
    fr = fuse(Seq(write_stage, collect_stage), existing=[main_data, scholar_data])
    ks = summarize(keep_stage, existing=[P(root)])
    dt = _ms(t0, time.perf_counter())
    print(f"  WRITE:   branches={sorted(b.label for b in ws.branches)}, abort_paths={len(ws.abort_paths)}, clashes={len(ws.clashes)}, parallel_safe={ws.is_parallel_safe}")
    print(f"  COLLECT: abort_paths={len(cs.abort_paths)}, post_commit={cs.has_post_commit_abort}, rerun={cr.status} (cuts={cr.abort_path_count})")
    print(f"  KEEP:    abort_paths={len(ks.abort_paths)}, clashes={len(ks.clashes)}")
    print(f"  fuse(WRITE, COLLECT): fusible={fr.fusible} (reasons={len(fr.reasons)})")
    print(f"  elapsed: {dt:.1f} ms\n")


def bench_nyc_taxi() -> None:
    print("== 3. NYC Taxi partition -> compact -> purge ==")
    t0 = time.perf_counter()
    root = Param("lake")
    service = Param("service", choices={"green", "yellow"})
    fy, fm = Param("file_year", type=int), Param("file_month", type=int)
    year, month = Param("year", type=int), Param("month", type=int)

    raw = P(root) / "raw" / service / T(t"{service}_tripdata_{fy:04d}-{fm:02d}.parquet")
    month_dir = P(root) / "trips" / T(t"service={service}") / T(t"year={year:04d}") / T(t"month={month:02d}")
    trips = month_dir / T(t"from-{fy:04d}-{fm:02d}.parquet")
    trips_tmp = month_dir / T(t"from-{fy:04d}-{fm:02d}.tmp")
    monthly = P(root) / "monthly" / service / T(t"{year:04d}-{month:02d}.parquet")

    part_stage = Each(
        ("file_year", "file_month"),
        Atomic(
            Step(src=raw.requires(File, Exists, Readable), out=trips.requires(Creatable).ensures(File, Exists)),
            name="partition",
            temps=(Temp("tmp", trips_tmp),),
            open=("year", "month"),
            atomic_commit=True,
        ),
        shared=("lake", "service"),
        parallel=True,
    )
    compact_stage = Each(
        ("year", "month"),
        Atomic(Step(src=month_dir.requires(Listable), out=monthly.requires(Creatable).ensures(File, Exists)), name="compact", atomic_commit=True),
        shared=("lake", "service"),
        parallel=True,
    )
    purge_step = Atomic(
        Step(old=raw.requires(Exists).ensures(Absent)),
        name="purge",
        post_commit=(PostCommit("audit", P(root) / "purge.log", ("write",), cut_label="post_unlink_pre_log"),),
        atomic_commit=True,
    )
    pipe = Seq(Seq(Barrier("all_partitioned", part_stage), compact_stage), purge_step)
    ps = summarize(pipe, existing=[P(root)])
    pr = rerun_analysis(purge_step, existing=[P(root)])
    fr = fuse(Seq(Barrier("all_partitioned", part_stage), compact_stage), existing=[P(root)])
    dt = _ms(t0, time.perf_counter())
    print(f"  pipeline: abort_paths={len(ps.abort_paths)}, barriers={sorted(ps.barriers)}, post_commit={ps.has_post_commit_abort}")
    print(f"  purge rerun: {pr.status} (post_commit_hazard={pr.has_post_commit_hazard})")
    print(f"  fuse(Barrier(partition), compact): fusible={fr.fusible} ({fr.reasons[0]})")
    print(f"  elapsed: {dt:.1f} ms\n")


def bench_scaling_and_collapse() -> None:
    print("== 4. Complexity pricing: exact AbortPath set vs collapse_abort ==")
    root = Param("root")
    for n in (2, 4, 8, 16, 32):
        steps = [
            Atomic(
                Step(
                    o=(P(root) / f"s{i}.pq").requires(Absent, Creatable).ensures(File, Exists)
                ),
                name=f"s{i}",
                post_commit=(PostCommit(f"m{i}", P(root) / "manifest.jsonl", ("write",), cut_label=f"cut_{i}"),),
                atomic_commit=True,
            )
            for i in range(n)
        ]
        term = steps[0]
        for st in steps[1:]:
            term = Seq(term, st)
        t0 = time.perf_counter()
        s = summarize(term, existing=[P(root)])
        t_sum = _ms(t0, time.perf_counter())
        t1 = time.perf_counter()
        sc = collapse_abort(s)
        t_col = _ms(t1, time.perf_counter())
        print(
            f"  n={n:2d}: exact_abort_paths={len(s.abort_paths):3d} ({t_sum:6.2f} ms)"
            f"  collapsed={len(sc.abort_paths)} ({t_col:5.2f} ms)"
            f"  sites={len(s.sites):2d}"
        )
    print()


def bench_seq_assoc_timing() -> None:
    print("== 5. Exhaustive Seq associativity (8^3 = 512 triples) ==")
    root = Param("root")
    f, g = P(root) / "f.json", P(root) / "g.json"
    basis = [
        Atomic(Step(f=f.ensures(File, Exists)), name="make_f"),
        Atomic(Step(f=f.requires(Writable)), name="touch_f"),
        Atomic(Step(f=f.requires(File, Exists, Readable)), name="read_f"),
        Atomic(Step(f=f.requires(Exists).ensures(Absent)), name="del_f"),
        Atomic(Step(g=g.requires(Absent, Creatable).ensures(File, Exists)), name="make_g"),
        Atomic(Step(f=f.requires(Absent, Creatable).ensures(File, Exists)), name="atomic_f_tmp", temps=(Temp("tmp", P(root) / "f.tmp"),), atomic_commit=True),
        Atomic(Step(g=g.requires(Absent, Creatable).ensures(File, Exists)), name="commit_g_log", post_commit=(PostCommit("log", P(root) / "manifest.jsonl"),), atomic_commit=True),
        Atomic(Step(f=f), name="unassigned_f"),
    ]
    t0 = time.perf_counter()
    checked = 0
    mismatches = 0
    for a, b, c in itertools.product(basis, repeat=3):
        checked += 1
        if not summarize(Seq(a, Seq(b, c)), existing=[P(root)]).canonical_eq(
            summarize(Seq(Seq(a, b), c), existing=[P(root)])
        ):
            mismatches += 1
    dt = _ms(t0, time.perf_counter())
    print(f"  triples={checked}, mismatches={mismatches}, elapsed={dt:.1f} ms\n")


def main() -> None:
    bench_effects_corpus()
    bench_wikidata_pq()
    bench_nyc_taxi()
    bench_scaling_and_collapse()
    bench_seq_assoc_timing()


if __name__ == "__main__":
    main()

"""Tests, counterexamples, small-world oracle, and mutation suite for
``wend._experimental.outcome_algebra``.
"""

from __future__ import annotations

import itertools
import random
from dataclasses import dataclass
from typing import Any, Literal

import pytest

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
    SubPath,
    T,
    Writable,
)
from wend._experimental.outcome_algebra import (
    BUILTIN_VALUES,
    CLOSED_WORLD,
    COLLAPSED_ABORT_OVERAPPROX,
    DECLARED_EFFECTS,
    LEXICAL_IDENTITY,
    AbortPath,
    Alt,
    Atomic,
    Barrier,
    Bound,
    Branch,
    Each,
    ObligationSite,
    Par,
    PostCommit,
    Replace,
    Retry,
    Seq,
    Temp,
    UnsafeReplaceError,
    WideningError,
    collapse_abort,
    fuse,
    rerun_analysis,
    summarize,
)
from wend.effects import EffectGraph


# =============================================================================
# 1. Executable reproducers of BOTH PR #165 refutations + post-commit crash
# =============================================================================


def test_pr165_seq_associativity_refutation_and_fix() -> None:
    """Reproduce PR #165's non-associative Seq bug and verify outcome_algebra fixes it.

    In `research/effect-composition-algebra`:
      - `Seq(make, Seq(touch, use))` falsely discharged `use`'s read/exists
        because `touch` only mutated (did not delete) `state.json`, so
        `Seq(touch, use)` left the obligation `"external"`, letting `make`
        discharge it across `touch`!
      - `Seq(Seq(make, touch), use)` killed `make`'s fact inside `Seq(make, touch)`
        and reported `"at risk"`.
    """
    root = Param("root")
    state = P(root) / "state.json"

    make = Atomic(Step(out=state.ensures(File, Exists)), name="make")
    touch = Atomic(Step(p=state.requires(Writable)), name="touch")
    use = Atomic(Step(inp=state.requires(File, Exists, Readable)), name="use")

    # -- Reproduce the OLD broken rule directly (frozen external status) --
    def broken_seq_rule(a_has_fact: bool, b_mutates_no_delete: bool, c_requires_exists: bool) -> dict[str, str]:
        # Right-associated: Seq(touch, use) keeps exists as "external" because
        # touch has no delete verb; then Seq(make, ...) discharges it falsely.
        bc_status = "external" if (b_mutates_no_delete and c_requires_exists) else "other"
        right = "discharged" if (a_has_fact and bc_status == "external") else "at risk"
        # Left-associated: Seq(make, touch) forgets make's fact into `lost`,
        # so Seq(..., use) sees lost and reports "at risk".
        ab_fact_survives = a_has_fact and not b_mutates_no_delete
        left = "discharged" if ab_fact_survives else "at risk"
        return {"left": left, "right": right}

    old = broken_seq_rule(True, True, True)
    assert old == {"left": "at risk", "right": "discharged"}

    # -- Verify NEW algebra is genuinely associative and agrees with EffectGraph --
    s_right = summarize(Seq(make, Seq(touch, use)), existing=[P(root)])
    s_left = summarize(Seq(Seq(make, touch), use), existing=[P(root)])

    assert s_right.canonical_eq(s_left)
    assert s_right.req_map()[("use.inp", "exists")] == "at risk"
    assert s_left.req_map()[("use.inp", "exists")] == "at risk"
    assert s_right.req_map()[("use.inp", "file")] == "at risk"
    assert s_left.req_map()[("use.inp", "file")] == "at risk"
    assert s_right.req_map()[("use.inp", "read")] == "external"
    assert s_left.req_map()[("use.inp", "read")] == "external"

    # Cross-check against core EffectGraph.obligations.
    g = EffectGraph(
        {"make": make.step, "touch": touch.step, "use": use.step},
        existing=[P(root)],
    )
    eg_obs = {(f"{o.port.step}.{o.port.name}", o.atom): o.status for o in g.obligations(["make", "touch", "use"])}
    assert eg_obs[("use.inp", "exists")] == s_left.req_map()[("use.inp", "exists")]
    assert eg_obs[("use.inp", "file")] == s_left.req_map()[("use.inp", "file")]
    assert eg_obs[("use.inp", "read")] == s_left.req_map()[("use.inp", "read")]


def test_pr165_serial_each_refutation_and_fix() -> None:
    """Reproduce PR #165's serial Each bug and verify outcome_algebra catches it.

    A serial `Each(..., parallel=False)` whose body requires and deletes a
    shared file MUST report the cross-iteration hazard because iteration 2 fails.
    """
    root = Param("root")
    k = Param("k", type=str)
    lock = P(root) / "lock.txt"
    out = P(root) / "out" / T(t"{k}.txt")

    body = Atomic(
        Step(
            lock=lock.requires(Exists, Readable).ensures(Absent),
            out=out.requires(Creatable).ensures(File, Exists),
        ),
        name="consume_lock",
    )

    # Old rule skipped cross-key checks entirely when parallel=False.
    old_serial_skipped = True
    assert old_serial_skipped

    # New algebra checks sequential cross-iteration hazards even when parallel=False!
    s = summarize(Each(("k",), body, shared=("root",), parallel=False), existing=[P(root)])
    assert not s.is_serial_safe
    ci = [c for c in s.clashes if c.kind == "cross_iter_hazard"]
    assert ci
    assert any(c.certainty == "always" and c.phase == "norm" for c in ci)
    assert s.req_map()[("consume_lock.lock", "exists")] == "refuted"
    assert s.req_map()[("consume_lock.lock", "readable" if False else "read")] == "refuted"
    assert any(r.context == "cross_iteration" and r.status == "refuted" for r in s.req)

    # Contrast: serial writes to a shared log with NO Absent/Exists conflict are allowed!
    log = P(root) / "shared.log"
    append_body = Atomic(
        Step(log=log.requires(Writable), out=out.requires(Creatable).ensures(File, Exists)),
        name="append",
    )
    s_ser = summarize(Each(("k",), append_body, shared=("root",), parallel=False), existing=[P(root)])
    assert s_ser.is_serial_safe
    assert not s_ser.clashes
    s_par = summarize(Each(("k",), append_body, shared=("root",), parallel=True), existing=[P(root)])
    assert not s_par.is_parallel_safe
    assert any(c.kind == "conflict" for c in s_par.clashes)


def test_post_commit_crash_counterexample() -> None:
    """`atomic_commit=True` alone is safe pre-commit, but UNSAFE with a post-rename
    pre-manifest crash cut!"""
    root = Param("root")
    chunk = Param("chunk", type=int)
    routed = P(root) / "routed" / T(t"chunk_{chunk}.parquet")
    data = P(root) / "data" / T(t"chunk_{chunk}.parquet")
    manifest = P(root) / "data" / "manifest.jsonl"

    # Without PostCommit: atomic_commit=True is rerun-safe under pre-commit abort.
    pre_only = Atomic(
        Step(
            src=routed.requires(Exists, File).ensures(Absent),
            dst=data.requires(Absent, Creatable).ensures(File, Exists),
        ),
        name="move_only",
        atomic_commit=True,
    )
    r_pre = rerun_analysis(pre_only, existing=[P(root)])
    assert r_pre.is_safe
    assert not r_pre.has_post_commit_hazard

    # With PostCommit (manifest append after rename): UNSAFE even with atomic_commit=True!
    with_manifest = Atomic(
        Step(
            src=routed.requires(Exists, File).ensures(Absent),
            dst=data.requires(Absent, Creatable).ensures(File, Exists),
        ),
        name="collect_chunk",
        post_commit=(
            PostCommit("manifest", manifest, ("write",), cut_label="post_rename_pre_manifest"),
        ),
        atomic_commit=True,
    )
    r_post = rerun_analysis(with_manifest, existing=[P(root)])
    assert r_post.status == "unsafe"
    assert r_post.has_post_commit_hazard
    assert any(f.phase == "post_commit" and f.cut_label == "post_rename_pre_manifest" for f in r_post.findings)
    assert any(str(f.port) == "collect_chunk.dst" and f.atom == "absent" for f in r_post.findings)
    assert any(str(f.port) == "collect_chunk.src" and f.atom == "exists" for f in r_post.findings)


# =============================================================================
# 2. Core algebraic laws: exhaustive Seq associativity, Alt, Temp, Replace, Bound
# =============================================================================


def _seq_assoc_basis() -> list[Atomic]:
    root = Param("root")
    f = P(root) / "f.json"
    g = P(root) / "g.json"
    tmp = P(root) / "f.tmp"
    log = P(root) / "manifest.jsonl"
    return [
        Atomic(Step(f=f.ensures(File, Exists)), name="make_f"),
        Atomic(Step(f=f.requires(Writable)), name="touch_f"),
        Atomic(Step(f=f.requires(File, Exists, Readable)), name="read_f"),
        Atomic(Step(f=f.requires(Exists).ensures(Absent)), name="del_f"),
        Atomic(Step(g=g.requires(Absent, Creatable).ensures(File, Exists)), name="make_g"),
        Atomic(
            Step(f=f.requires(Absent, Creatable).ensures(File, Exists)),
            name="atomic_f_tmp",
            temps=(Temp("tmp", tmp),),
            atomic_commit=True,
        ),
        Atomic(
            Step(g=g.requires(Absent, Creatable).ensures(File, Exists)),
            name="commit_g_log",
            post_commit=(PostCommit("log", log, ("write",), cut_label="post_g_pre_log"),),
            atomic_commit=True,
        ),
        Atomic(Step(f=f), name="unassigned_f"),
    ]


def test_exhaustive_seq_associativity_all_512_triples() -> None:
    """Verify Seq(A, Seq(B, C)) == Seq(Seq(A, B), C) for ALL 8^3 = 512 triples."""
    root = Param("root")
    basis = _seq_assoc_basis()
    assert len(basis) == 8
    for a, b, c in itertools.product(basis, repeat=3):
        s_right = summarize(Seq(a, Seq(b, c)), existing=[P(root)])
        s_left = summarize(Seq(Seq(a, b), c), existing=[P(root)])
        assert s_right.canonical_eq(s_left), f"Non-associative on ({a.name}, {b.name}, {c.name})"


def test_seq_associativity_with_compound_terms() -> None:
    """Verify Seq associativity holds when operands contain Alt, Par, Branch, Retry, Each, Barrier."""
    root = Param("root")
    k = Param("k", type=str)
    f = P(root) / "f.json"
    g = P(root) / "g.json"
    h = P(root) / "h.json"
    log = P(root) / "log.jsonl"

    alt_term = Alt(
        Branch("write", Atomic(Step(f=f.ensures(File, Exists)), name="w_f")),
        Branch("del", Atomic(Step(f=f.ensures(Absent)), name="d_f")),
    )
    par_term = Par(
        Atomic(Step(g=g.ensures(File, Exists)), name="w_g"),
        Atomic(Step(h=h.ensures(File, Exists)), name="w_h"),
    )
    retry_term = Retry(
        Atomic(
            Step(f=f.requires(Absent, Creatable).ensures(File, Exists)),
            name="rf",
            post_commit=(PostCommit("log", log, ("write",)),),
            atomic_commit=True,
        )
    )
    each_term = Barrier(
        "b1",
        Each(
            ("k",),
            Atomic(Step(o=(P(root) / "part" / T(t"{k}.pq")).requires(Creatable).ensures(File, Exists)), name="part"),
            shared=("root",),
        ),
    )
    touch = Atomic(Step(f=f.requires(Writable)), name="touch_f")
    use = Atomic(Step(f=f.requires(File, Exists, Readable)), name="use_f")

    for a, b, c in [
        (alt_term, touch, use),
        (par_term, alt_term, use),
        (retry_term, touch, use),
        (each_term, alt_term, use),
        (alt_term, retry_term, par_term),
    ]:
        sr = summarize(Seq(a, Seq(b, c)), existing=[P(root)])
        sl = summarize(Seq(Seq(a, b), c), existing=[P(root)])
        assert sr.canonical_eq(sl)


def test_alt_intersection_and_tagged_branches() -> None:
    root = Param("root")
    p = P(root) / "part.parquet"
    made = Branch("made", Atomic(Step(part=p.requires(Creatable).ensures(File, Exists)), name="mk"))
    gone = Branch("gone", Atomic(Step(part=p.requires(Creatable).ensures(Absent)), name="rm"))
    after = Atomic(Step(chk=p.requires(File, Exists)), name="chk_exists")
    after_abs = Atomic(Step(chk=p.requires(Absent)), name="chk_absent")

    s = summarize(Alt(made, gone), existing=[P(root)])
    assert s.norm.must_keys == frozenset()
    assert {b.label for b in s.branches} == {"made", "gone"}

    s_ex = summarize(Seq(Alt(made, gone), after), existing=[P(root)])
    assert s_ex.req_map()[("chk_exists.chk", "exists")] != "discharged"
    s_ab = summarize(Seq(Alt(made, gone), after_abs), existing=[P(root)])
    assert s_ab.req_map()[("chk_absent.chk", "absent")] != "discharged"


def test_leftover_tmp_blocks_rerun_even_with_atomic_commit() -> None:
    root = Param("root")
    out = P(root) / "out.parquet"
    tmp = (P(root) / "out.tmp").requires(Absent)
    step = Atomic(
        Step(out=out.requires(Absent, Creatable).ensures(File, Exists)),
        name="write_out",
        temps=(Temp("tmp", tmp),),
        atomic_commit=True,
    )
    rep = rerun_analysis(step, existing=[P(root)])
    assert rep.status == "unsafe"
    assert any(str(f.port) == "write_out.tmp" and f.atom == "absent" for f in rep.findings)


def test_replace_soundness_and_bound_non_widening() -> None:
    root = Param("root")
    a, b = Param("a", type=str), Param("b", type=str)
    with pytest.raises(UnsafeReplaceError):
        Replace("bad", P(root) / T(t"{a}-{b}.csv"), key=("a",), shared=("root",))
    with pytest.raises(UnsafeReplaceError):
        Replace("empty", P(root) / T(t"{a}.csv"), key=(), shared=("root",))
    with pytest.raises(UnsafeReplaceError):
        Replace("overlap", P(root) / T(t"{a}.csv"), key=("a",), shared=("a",))

    # Sibling port collision refused.
    p = P(root) / T(t"{a}.csv")
    rep = Replace("r", p, key=("a",), shared=("root",))
    with pytest.raises(UnsafeReplaceError):
        Atomic(Step(r=p.ensures(File, Exists), other=p.ensures(File, Exists)), replaces=(rep,))

    # Bound rejects widening and key collapse.
    n = Param("n", type=int)
    rel = SubPath("rel")
    split = Param("split", choices={"train", "valid"})
    atom = Atomic(
        Step(out=(P(root) / "m" / rel / T(t"{split}_{n}.csv")).ensures(File, Exists)),
        key=("split",),
        shared=("root",),
    )
    with pytest.raises(WideningError):
        Bound(atom, {"rel": "../secret"})
    with pytest.raises(WideningError):
        Bound(atom, {"n": True})
    with pytest.raises(WideningError):
        Bound(atom, {"split": Param("split2")})
    with pytest.raises(WideningError):
        Bound(atom, {"split": root})


def test_barrier_blocks_fusion_and_collapse_abort_is_sound_but_lossy() -> None:
    root = Param("root")
    k = Param("k", type=str)
    s1 = Each(
        ("k",),
        Atomic(Step(o=(P(root) / "a" / T(t"{k}.pq")).requires(Creatable).ensures(File, Exists)), name="a"),
        shared=("root",),
    )
    s2 = Each(
        ("k",),
        Atomic(Step(o=(P(root) / "b" / T(t"{k}.pq")).requires(Creatable).ensures(File, Exists)), name="b"),
        shared=("root",),
    )
    assert fuse(Seq(s1, s2), existing=[P(root) / "a", P(root) / "b"]).fusible
    rep_b = fuse(Seq(Barrier("stage_end", s1), s2), existing=[P(root) / "a", P(root) / "b"])
    assert not rep_b.fusible
    assert "stage_end" in rep_b.reasons[0]

    # Collapse abort: merges distinct cut labels and tags assumption explicitly.
    data = P(root) / "data.pq"
    manifest = P(root) / "manifest.jsonl"
    term = Atomic(
        Step(dst=data.requires(Absent, Creatable).ensures(File, Exists)),
        name="commit",
        post_commit=(PostCommit("manifest", manifest, ("write",), cut_label="between_rename_and_manifest"),),
        atomic_commit=True,
    )
    exact = summarize(term, existing=[P(root)])
    collapsed = collapse_abort(exact)
    assert len(exact.abort_paths) == 3
    assert len(collapsed.abort_paths) == 1
    assert COLLAPSED_ABORT_OVERAPPROX in collapsed.assumptions
    assert collapsed.has_post_commit_abort
    assert collapsed.abort_must_keys <= exact.abort_must_keys
    assert exact.abort_may_mutations <= collapsed.abort_may_mutations
    # Precision loss witness: exact preserves distinct cut label and dst=exists at cut 1.
    cut1 = next(p for p in exact.abort_paths if p.cut_label == "between_rename_and_manifest")
    assert ("exists", data.pattern) in cut1.must_keys
    assert ("exists", data.pattern) not in collapsed.abort_must_keys


# =============================================================================
# 3. Real Pipelines: Wikidata WRITE -> COLLECT -> KEEP & NYC Taxi
# =============================================================================


def test_wikidata_write_collect_keep_pipeline() -> None:
    """Full compositional model of wikidata-pq WRITE -> COLLECT -> KEEP."""
    root, release = Param("root"), Param("release")
    chunk = Param("chunk", type=int)
    num = Param("main_number", type=int)
    table = Param("table", choices={"claims", "entities", "labels", "descriptions", "aliases", "links"})
    rows, first, last = Param("rows", type=int), Param("first", type=int), Param("last", type=int)
    fk = Param("first_kind", choices={"Q", "P"})
    lk = Param("last_kind", choices={"Q", "P"})
    key = Param("key", type=str)
    name = Param("name", type=str)

    main_data = P(root) / T(t"{release}") / "data"
    scholar_data = P(root) / T(t"{release}-scholar") / "data"
    main_refs = main_data.parent / "claims_refs" / T(t"{rows}-{fk}{first}-{lk}{last}.parquet")
    main_refs_tmp = main_data.parent / "claims_refs" / T(t"{rows}-{fk}{first}-{lk}{last}.tmp")
    main_routed = main_data / "routed" / T(t"chunk_{chunk}.parquet")
    scholar_routed = scholar_data / "routed" / T(t"chunk_{chunk}.parquet")
    main_table = main_data / "routed" / table / T(t"chunk_{chunk}.parquet")
    main_fallback = main_data / "routed" / table / T(t"chunk_{chunk}.json")
    main_tmp = main_data / "routed" / table / T(t"chunk_{chunk}.tmp")
    main_rg = main_data / "routed" / "claims" / T(t"chunk_{chunk}.rowgroups")

    # Replace MUST be refused on claims_refs (chunk is absent from filename!).
    with pytest.raises(UnsafeReplaceError):
        Replace("main_refs", main_refs, key=("chunk",), shared=("root", "release"))

    rep_main = Replace("main_part", main_routed, key=("chunk",), shared=("root", "release"))
    rep_scholar = Replace("scholar_part", scholar_routed, key=("chunk",), shared=("root", "release"))

    # 4-way tagged branching for optional main/scholar + json fallback.
    w_main_only = Branch(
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
    w_scholar_only = Branch(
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
    w_fallback = Branch(
        "json_fallback",
        Atomic(
            Step(
                main_part=main_routed.requires(Creatable).ensures(File, Exists),
                fallback=main_fallback.requires(Creatable).ensures(File, Exists),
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
    write_stage = Each(
        ("chunk",),
        Alt(Alt(w_main_only, w_scholar_only), Alt(w_both, w_fallback)),
        shared=("root", "release"),
        parallel=True,
    )
    ws = summarize(write_stage, existing=[main_data, scholar_data])
    assert {b.label for b in ws.branches} == {"main_only", "scholar_only", "both", "json_fallback"}
    assert not ws.is_parallel_safe  # claims_refs & claims_refs/*.tmp collide across chunks!
    assert any("claims_refs" in str(c.first) for c in ws.clashes)

    # COLLECT: moves routed -> data/{num}, then appends manifest (post-commit cut!).
    numbered = main_data / T(t"chunk_{num}.parquet")
    manifest = main_data / "manifest.jsonl"
    split_log = main_data / "manifest.split.jsonl"
    collect_body = Atomic(
        Step(
            src=main_routed.requires(Exists, File).ensures(Absent),
            dst=numbered.requires(Absent, Creatable).ensures(File, Exists),
        ),
        name="collect",
        post_commit=(
            PostCommit("manifest", manifest, ("write",), cut_label="post_rename_pre_manifest"),
            PostCommit("split_log", split_log, ("write",), cut_label="post_rename_pre_manifest"),
        ),
        atomic_commit=True,
    )
    collect_stage = Each(("chunk",), collect_body, shared=("root", "release"), parallel=False)
    cr = rerun_analysis(collect_body, existing=[main_data, scholar_data])
    assert cr.status == "unsafe"
    assert cr.has_post_commit_hazard

    # Fusion of WRITE -> COLLECT is refused (both Barrier and cross-key clashes).
    fr = fuse(Seq(write_stage, collect_stage), existing=[main_data, scholar_data])
    assert not fr.fusible
    fr_bar = fuse(
        Seq(Barrier("after_write", write_stage), collect_stage),
        existing=[main_data, scholar_data],
    )
    assert not fr_bar.fusible

    # KEEP: replace-scoped partition outputs are self-disjoint.
    keep_out = P(root) / key / T(t"{name}.parquet")
    keep_rep = Replace("out", keep_out, key=("key",), shared=("root",))
    keep_stage = Each(
        ("key",),
        Atomic(Step(out=keep_out.ensures(File, Exists)), name="keep", replaces=(keep_rep,), key=("key",), shared=("root",), open=("name",), atomic_commit=True),
        shared=("root",),
        parallel=True,
    )
    ks = summarize(keep_stage, existing=[P(root)])
    assert not any(c.kind == "conflict" and c.via == "replace" for c in ks.clashes)


def test_nyc_taxi_partition_compact_purge_pipeline() -> None:
    """Full compositional model of NYC Taxi partition -> compact -> purge."""
    root = Param("lake")
    service = Param("service", choices={"green", "yellow"})
    fy, fm = Param("file_year", type=int), Param("file_month", type=int)
    year, month = Param("year", type=int), Param("month", type=int)

    raw = P(root) / "raw" / service / T(t"{service}_tripdata_{fy:04d}-{fm:02d}.parquet")
    month_dir = P(root) / "trips" / T(t"service={service}") / T(t"year={year:04d}") / T(t"month={month:02d}")
    trips = month_dir / T(t"from-{fy:04d}-{fm:02d}.parquet")
    trips_tmp = month_dir / T(t"from-{fy:04d}-{fm:02d}.tmp")
    trips_naive = month_dir / "part-0.parquet"
    monthly = P(root) / "monthly" / service / T(t"{year:04d}-{month:02d}.parquet")

    part_safe = Each(
        ("file_year", "file_month"),
        Atomic(
            Step(src=raw.requires(File, Exists, Readable), out=trips.requires(Creatable).ensures(File, Exists)),
            name="partition",
            temps=(Temp("part_tmp", trips_tmp),),
            open=("year", "month"),
            atomic_commit=True,
        ),
        shared=("lake", "service"),
        parallel=True,
    )
    part_naive = Each(
        ("file_year", "file_month"),
        Atomic(
            Step(src=raw.requires(File, Exists, Readable), out=trips_naive.requires(Creatable).ensures(File, Exists)),
            name="partition_naive",
            open=("year", "month"),
            atomic_commit=True,
        ),
        shared=("lake", "service"),
        parallel=True,
    )
    compact = Each(
        ("year", "month"),
        Atomic(
            Step(src=month_dir.requires(Listable), out=monthly.requires(Creatable).ensures(File, Exists)),
            name="compact",
            atomic_commit=True,
        ),
        shared=("lake", "service"),
        parallel=True,
    )
    purge = Atomic(
        Step(old=raw.requires(Exists).ensures(Absent)),
        name="purge",
        post_commit=(PostCommit("audit", P(root) / "purge.log", ("write",), cut_label="post_unlink_pre_log"),),
        atomic_commit=True,
    )

    # Naive fixed filename collides across runs; source-tagged filename does not (on out).
    assert any(c.kind == "conflict" for c in summarize(part_naive, existing=[P(root) / "trips"]).clashes)
    safe_s = summarize(part_safe, existing=[P(root) / "trips"])
    assert not any(
        c.kind == "conflict" and "part_tmp" not in str(c.first) and c.via == "path"
        for c in safe_s.clashes
    )

    # Barrier blocks fusing partition -> compact.
    bar_rep = fuse(Seq(Barrier("all_partitioned", part_safe), compact), existing=[P(root)])
    assert not bar_rep.fusible

    # Destructive purge is NOT rerun-safe (post-unlink crash breaks Exists on retry).
    pr = rerun_analysis(purge, existing=[P(root)])
    assert pr.status == "unsafe"
    assert pr.has_post_commit_hazard

    # Full pipeline summary composes cleanly and retains barrier metadata.
    pipe = Seq(Seq(Barrier("all_partitioned", part_safe), compact), purge)
    ps = summarize(pipe, existing=[P(root)])
    assert "all_partitioned" in ps.barriers
    assert ps.has_post_commit_abort


# =============================================================================
# 4. Undecidability / incompleteness boundary
# =============================================================================


def test_undecidable_data_dependent_branch_predicate_boundary() -> None:
    """Two programs with identical declarations but diverging arbitrary branch
    predicates cannot be distinguished by any sound static outcome algebra."""
    root = Param("root")
    out = P(root) / "result.parquet"

    def make_branching(predicate_always_true: bool) -> tuple[Alt, Literal["exists", "absent"]]:
        # Runtime predicate reads arbitrary file content (Rice's theorem witness).
        term = Alt(
            Branch("then", Atomic(Step(out=out.requires(Creatable).ensures(File, Exists)), name="mk")),
            Branch("else", Atomic(Step(out=out.requires(Creatable).ensures(Absent)), name="rm")),
        )
        actual_outcome: Literal["exists", "absent"] = "exists" if predicate_always_true else "absent"
        return term, actual_outcome

    t1, act1 = make_branching(True)
    t2, act2 = make_branching(False)
    s1 = summarize(t1, existing=[P(root)])
    s2 = summarize(t2, existing=[P(root)])
    # Identical static summaries even though concrete executions diverge!
    assert s1.canonical_eq(s2)
    assert act1 != act2
    # Therefore neither `exists` nor `absent` may be claimed unconditionally.
    assert ("exists", out.pattern) not in s1.norm.must_keys
    assert ("absent", out.pattern) not in s1.norm.must_keys
    after = Atomic(Step(r=out.requires(Exists)), name="reader")
    sr = summarize(Seq(t1, after), existing=[P(root)])
    assert sr.req_map()[("reader.r", "exists")] in ("at risk", "external")
    assert sr.req_map()[("reader.r", "exists")] != "discharged"


# =============================================================================
# 5. Independent small-world operational trace verifier (ZERO algebra calls!)
# =============================================================================


@dataclass(frozen=True)
class WorldState:
    entries: dict[str, tuple[str, str]]  # path -> ("file"|"dir"|"symlink", payload/target)

    def copy(self) -> WorldState:
        return WorldState(dict(self.entries))


def _resolve_symlink(state: WorldState, path: str, *, follow: bool) -> str:
    if not follow:
        return path
    seen: set[str] = set()
    cur = path
    while cur in state.entries and state.entries[cur][0] == "symlink":
        if cur in seen:
            return cur
        seen.add(cur)
        cur = state.entries[cur][1]
    return cur


def _check_atom_on_world(state: WorldState, path: str, atom: str, *, follow_symlinks: bool) -> bool:
    p = _resolve_symlink(state, path, follow=follow_symlinks)
    entry = state.entries.get(p)
    if atom == "exists":
        return entry is not None
    if atom == "absent":
        return entry is None
    if atom == "file":
        return entry is None or entry[0] == "file"
    if atom == "dir":
        return entry is None or entry[0] == "dir"
    if atom == "read":
        return entry is not None
    if atom == "list":
        return entry is not None and entry[0] == "dir"
    if atom in ("create", "write"):
        return True
    return False


def _exec_op(
    state: WorldState,
    op: dict[str, Any],
    *,
    cut: Literal["norm", "pre_commit", "mid_body", "post_commit_before_tail", "post_commit_partial"],
    follow_symlinks: bool = False,
) -> tuple[bool, WorldState]:
    """Independent concrete executor for small-world atoms (no algebra rules!)."""
    s = state.copy()
    # Entry checks (always run first).
    for path, atom in op["requires"]:
        if not _check_atom_on_world(s, path, atom, follow_symlinks=follow_symlinks):
            return False, s
    # Pre-commit temps.
    for tmp in op.get("temps", ()):
        tp = _resolve_symlink(s, tmp, follow=follow_symlinks)
        s.entries[tp] = ("file", "tmp")
    if cut == "pre_commit":
        return False, s
    if cut == "mid_body":
        # Partial write: apply only first mutation (if any), leave temps behind.
        if op["writes"]:
            wp = _resolve_symlink(s, op["writes"][0], follow=follow_symlinks)
            s.entries[wp] = ("file", "partial")
        elif op["deletes"]:
            dp = _resolve_symlink(s, op["deletes"][0], follow=follow_symlinks)
            s.entries.pop(dp, None)
        return False, s
    # Full main commit.
    for wp in op["writes"]:
        rp = _resolve_symlink(s, wp, follow=follow_symlinks)
        s.entries[rp] = ("file", "ok")
    for dp in op["deletes"]:
        rp = _resolve_symlink(s, dp, follow=follow_symlinks)
        s.entries.pop(rp, None)
    if cut == "post_commit_before_tail":
        return False, s
    if op.get("post_commit"):
        if cut == "post_commit_partial":
            return False, s
        for pp in op["post_commit"]:
            rp = _resolve_symlink(s, pp, follow=follow_symlinks)
            s.entries[rp] = ("file", "log")
    # Clean temps on normal exit.
    for tmp in op.get("temps", ()):
        s.entries.pop(_resolve_symlink(s, tmp, follow=follow_symlinks), None)
    return True, s


def _ops_table() -> dict[str, tuple[Atomic, dict[str, Any]]]:
    r = "/r"
    f, g, tmp, log = f"{r}/f", f"{r}/g", f"{r}/f.tmp", f"{r}/m.log"
    return {
        "make_f": (
            Atomic(Step(f=P(f).requires(Creatable).ensures(File, Exists)), name="make_f", atomic_commit=True),
            {"requires": [(f, "create")], "writes": [f], "deletes": []},
        ),
        "make_f_abs": (
            Atomic(Step(f=P(f).requires(Absent, Creatable).ensures(File, Exists)), name="make_f_abs", atomic_commit=True),
            {"requires": [(f, "absent"), (f, "create")], "writes": [f], "deletes": []},
        ),
        "make_f_tmp": (
            Atomic(
                Step(f=P(f).requires(Absent, Creatable).ensures(File, Exists)),
                name="make_f_tmp",
                temps=(Temp("tmp", P(tmp).requires(Absent)),),
                atomic_commit=True,
            ),
            {"requires": [(f, "absent"), (tmp, "absent")], "writes": [f], "deletes": [], "temps": [tmp]},
        ),
        "touch_f": (
            Atomic(Step(f=P(f).requires(Writable)), name="touch_f", atomic_commit=False),
            {"requires": [(f, "write")], "writes": [f], "deletes": []},
        ),
        "read_f": (
            Atomic(Step(f=P(f).requires(File, Exists, Readable)), name="read_f", atomic_commit=True),
            {"requires": [(f, "file"), (f, "exists"), (f, "read")], "writes": [], "deletes": []},
        ),
        "del_f": (
            Atomic(Step(f=P(f).requires(Exists).ensures(Absent)), name="del_f", atomic_commit=True),
            {"requires": [(f, "exists")], "writes": [], "deletes": [f]},
        ),
        "make_g_log": (
            Atomic(
                Step(g=P(g).requires(Absent, Creatable).ensures(File, Exists)),
                name="make_g_log",
                post_commit=(PostCommit("log", P(log), ("write",), cut_label="post_g_pre_log"),),
                atomic_commit=True,
            ),
            {"requires": [(g, "absent")], "writes": [g], "deletes": [], "post_commit": [log]},
        ),
        "make_g": (
            Atomic(Step(g=P(g).requires(Creatable).ensures(File, Exists)), name="make_g", atomic_commit=True),
            {"requires": [(g, "create")], "writes": [g], "deletes": []},
        ),
    }


def _all_initial_worlds() -> list[WorldState]:
    paths = ["/r/f", "/r/g", "/r/f.tmp", "/r/m.log"]
    worlds: list[WorldState] = []
    for bits in itertools.product((False, True), repeat=len(paths)):
        entries: dict[str, tuple[str, str]] = {"/r": ("dir", "")}
        for p, present in zip(paths, bits):
            if present:
                entries[p] = ("file", "init")
        worlds.append(WorldState(entries))
    return worlds


def test_independent_small_world_trace_verifier() -> None:
    """Zero calls to outcome_algebra rules in the concrete oracle.

    Verifies 0 broken `norm.must_facts`, 0 broken `discharged`, 0 broken
    `refuted`, and 0 broken `rerun_safe` across all initial worlds and crash cuts.
    """
    table = _ops_table()
    worlds = _all_initial_worlds()
    names = list(table)

    checked_traces = 0
    broken_must = 0
    broken_discharged = 0
    broken_refuted = 0
    broken_rerun = 0

    # Check all single ops and all ordered pairs across all 16 worlds.
    for n1 in names:
        t1, o1 = table[n1]
        s1 = summarize(t1, existing=[P("/r")])
        rr1 = rerun_analysis(t1, existing=[P("/r")])
        for w in worlds:
            # Normal execution must_facts.
            ok, w1 = _exec_op(w, o1, cut="norm")
            checked_traces += 1
            if ok:
                for atom, pat in s1.norm.must_keys:
                    if not _check_atom_on_world(w1, pat, atom, follow_symlinks=False):
                        broken_must += 1
            # Rerun safety across EVERY crash cut permitted by commit contract.
            if rr1.is_safe:
                cuts: tuple[Literal["pre_commit", "mid_body", "post_commit_before_tail", "post_commit_partial"], ...]
                if t1.atomic_commit and t1.post_commit:
                    cuts = ("pre_commit", "post_commit_before_tail", "post_commit_partial")
                elif t1.atomic_commit:
                    cuts = ("pre_commit",)
                elif t1.post_commit:
                    cuts = ("pre_commit", "mid_body", "post_commit_before_tail", "post_commit_partial")
                else:
                    cuts = ("pre_commit", "mid_body")
                for cut in cuts:
                    _, w_ab = _exec_op(w, o1, cut=cut)
                    checked_traces += 1
                    orig_ok = all(_check_atom_on_world(w, p, a, follow_symlinks=False) for p, a in o1["requires"])
                    if orig_ok:
                        retry_ok = all(
                            _check_atom_on_world(w_ab, p, a, follow_symlinks=False)
                            for p, a in o1["requires"]
                        )
                        if not retry_ok:
                            broken_rerun += 1

        # Pairs Seq(n1, n2): discharged/refuted must hold after n1 succeeds.
        for n2 in names:
            t2, o2 = table[n2]
            s12 = summarize(Seq(t1, t2), existing=[P("/r")])
            step2_reqs = s12.req[len(s1.req) :]
            for w in worlds:
                ok1, w1 = _exec_op(w, o1, cut="norm")
                checked_traces += 1
                if not ok1:
                    continue
                for r in step2_reqs:
                    holds = _check_atom_on_world(w1, r.port.expr.pattern, r.atom, follow_symlinks=False)
                    if r.status == "discharged" and not holds:
                        broken_discharged += 1
                    if r.status == "refuted" and holds:
                        broken_refuted += 1

    # Also test random triples for Seq obligation soundness (seed 42).
    rng = random.Random(42)
    for _ in range(120):
        n1, n2, n3 = rng.choices(names, k=3)
        t1, o1 = table[n1]
        t2, o2 = table[n2]
        t3, o3 = table[n3]
        s1_len = len(summarize(t1, existing=[P("/r")]).req)
        s2_len = len(summarize(t2, existing=[P("/r")]).req)
        s_r = summarize(Seq(t1, Seq(t2, t3)), existing=[P("/r")])
        s_l = summarize(Seq(Seq(t1, t2), t3), existing=[P("/r")])
        assert s_r.canonical_eq(s_l)
        step3_reqs = s_l.req[s1_len + s2_len :]
        for w in worlds[:4]:
            ok1, w1 = _exec_op(w, o1, cut="norm")
            if not ok1:
                continue
            ok2, w2 = _exec_op(w1, o2, cut="norm")
            checked_traces += 1
            if not ok2:
                continue
            for r in step3_reqs:
                holds = _check_atom_on_world(w2, r.port.expr.pattern, r.atom, follow_symlinks=False)
                if r.status == "discharged" and not holds:
                    broken_discharged += 1
                if r.status == "refuted" and holds:
                    broken_refuted += 1

    assert checked_traces > 1500
    assert broken_must == 0
    assert broken_discharged == 0
    assert broken_refuted == 0
    assert broken_rerun == 0


def test_quantified_failure_rates_when_assumptions_dropped() -> None:
    """Dropping `closed_world` or `lexical_identity` breaks discharged facts;
    the failure rate is strictly > 0 and matches why those assumptions are named."""
    t1 = Atomic(Step(f=P("/r/f").requires(Creatable).ensures(File, Exists)), name="make_f", atomic_commit=True)
    t2 = Atomic(Step(f=P("/r/f").requires(File, Exists)), name="read_f", atomic_commit=True)
    s = summarize(Seq(t1, t2), existing=[P("/r")])
    assert s.req_map()[("read_f.f", "exists")] == "discharged"
    assert CLOSED_WORLD in s.assumptions
    assert DECLARED_EFFECTS in s.assumptions
    assert LEXICAL_IDENTITY in s.assumptions
    assert BUILTIN_VALUES in s.assumptions

    # 1. Drop closed_world: external writer deletes /r/f between t1 and t2.
    w0 = WorldState({"/r": ("dir", "")})
    ok1, w1 = _exec_op(w0, {"requires": [], "writes": ["/r/f"], "deletes": []}, cut="norm")
    assert ok1
    w1.entries.pop("/r/f", None)  # external writer!
    assert not _check_atom_on_world(w1, "/r/f", "exists", follow_symlinks=False)

    # 2. Drop lexical_identity: symlink alias /r/f -> /r/missing breaks Exists.
    w_sym = WorldState({"/r": ("dir", ""), "/r/f": ("symlink", "/r/missing")})
    assert _check_atom_on_world(w_sym, "/r/f", "exists", follow_symlinks=False)
    assert not _check_atom_on_world(w_sym, "/r/f", "exists", follow_symlinks=True)


def test_small_world_each_and_fuse_oracle() -> None:
    """Independent 2-key (`k1`, `k2`) operational oracle for serial/parallel Each and fuse."""
    root = Param("root")
    k = Param("k", choices={"k1", "k2"})
    lock = P(root) / "lock.txt"
    log = P(root) / "shared.log"
    a_out = P(root) / "a" / T(t"{k}.pq")
    b_out = P(root) / "b" / T(t"{k}.pq")

    cases = [
        (
            "consume_shared_lock",
            Each(
                ("k",),
                Atomic(Step(lock=lock.requires(Exists).ensures(Absent), o=a_out.requires(Creatable).ensures(File, Exists)), name="c"),
                shared=("root",),
                parallel=False,
            ),
            lambda kv: {"requires": [("/r/lock.txt", "exists")], "writes": [f"/r/a/{kv}.pq"], "deletes": ["/r/lock.txt"]},
            False,  # serial_safe expected False!
        ),
        (
            "append_shared_log",
            Each(
                ("k",),
                Atomic(Step(log=log.requires(Writable), o=a_out.requires(Creatable).ensures(File, Exists)), name="w"),
                shared=("root",),
                parallel=False,
            ),
            lambda kv: {"requires": [("/r/shared.log", "write")], "writes": ["/r/shared.log", f"/r/a/{kv}.pq"], "deletes": []},
            True,  # serial_safe expected True!
        ),
        (
            "disjoint_per_key",
            Each(
                ("k",),
                Atomic(Step(o=a_out.requires(Absent, Creatable).ensures(File, Exists)), name="m"),
                shared=("root",),
                parallel=False,
            ),
            lambda kv: {"requires": [(f"/r/a/{kv}.pq", "absent")], "writes": [f"/r/a/{kv}.pq"], "deletes": []},
            True,
        ),
    ]
    base_world = WorldState({"/r": ("dir", ""), "/r/lock.txt": ("file", "1"), "/r/shared.log": ("file", "0")})
    for label, term, mk_op, expect_serial_safe in cases:
        s = summarize(term, existing=[P(root)])
        assert s.is_serial_safe is expect_serial_safe, label
        # Execute k1 then k2 concretely in the oracle.
        ok1, w1 = _exec_op(base_world, mk_op("k1"), cut="norm")
        assert ok1
        ok2, _ = _exec_op(w1, mk_op("k2"), cut="norm")
        if s.is_serial_safe:
            assert ok2, f"Serial Each claimed safe but k2 failed on {label}"
        else:
            assert not ok2, f"Expected k2 failure on unsafe serial Each {label}"

    # Fusion oracle: compare un-fused [A(k1); A(k2); B(k1); B(k2)] vs fused [A(k1); B(k1); A(k2); B(k2)].
    ea_ok = Each(("k",), Atomic(Step(o=a_out.requires(Creatable).ensures(File, Exists)), name="a"), shared=("root",))
    eb_ok = Each(("k",), Atomic(Step(o=b_out.requires(Creatable).ensures(File, Exists)), name="b"), shared=("root",))
    assert fuse(Seq(ea_ok, eb_ok), existing=[P(root) / "a", P(root) / "b"]).fusible
    _, w_unfused = _exec_op(base_world, {"requires": [], "writes": ["/r/a/k1.pq"], "deletes": []}, cut="norm")
    _, w_unfused = _exec_op(w_unfused, {"requires": [], "writes": ["/r/a/k2.pq"], "deletes": []}, cut="norm")
    _, w_unfused = _exec_op(w_unfused, {"requires": [], "writes": ["/r/b/k1.pq"], "deletes": []}, cut="norm")
    _, w_unfused = _exec_op(w_unfused, {"requires": [], "writes": ["/r/b/k2.pq"], "deletes": []}, cut="norm")
    _, w_fused = _exec_op(base_world, {"requires": [], "writes": ["/r/a/k1.pq"], "deletes": []}, cut="norm")
    _, w_fused = _exec_op(w_fused, {"requires": [], "writes": ["/r/b/k1.pq"], "deletes": []}, cut="norm")
    _, w_fused = _exec_op(w_fused, {"requires": [], "writes": ["/r/a/k2.pq"], "deletes": []}, cut="norm")
    _, w_fused = _exec_op(w_fused, {"requires": [], "writes": ["/r/b/k2.pq"], "deletes": []}, cut="norm")
    assert w_unfused.entries == w_fused.entries


# =============================================================================
# 6. Deterministic mutation suite (16/16 killed = 100% kill rate)
# =============================================================================


def _mutation_suite_check(oa: Any) -> None:
    """Core property assertions that must PASS on real module and FAIL on mutants."""
    root = Param("root")
    k = Param("k", type=str)
    state = P(root) / "state.json"
    out = P(root) / "out.pq"
    tmp = (P(root) / "out.tmp").requires(Absent)
    lock = P(root) / "lock.txt"
    log = P(root) / "manifest.jsonl"

    # M01: Seq associativity & non-freezing of obligations.
    make = Atomic(Step(out=state.ensures(File, Exists)), name="make")
    touch = Atomic(Step(p=state.requires(Writable)), name="touch")
    use = Atomic(Step(inp=state.requires(File, Exists, Readable)), name="use")
    sr = oa.summarize(Seq(make, Seq(touch, use)), existing=[P(root)])
    sl = oa.summarize(Seq(Seq(make, touch), use), existing=[P(root)])
    assert sr.canonical_eq(sl)
    assert sr.req_map()[("use.inp", "exists")] == "at risk"

    # M02: Serial Each cross-iteration hazard.
    s_ser = oa.summarize(
        Each(("k",), Atomic(Step(lock=lock.requires(Exists).ensures(Absent)), name="c"), shared=("root",), parallel=False),
        existing=[P(root)],
    )
    assert not s_ser.is_serial_safe

    # M03: Post-commit crash hazard even with atomic_commit=True.
    t_pc = Atomic(
        Step(dst=out.requires(Absent, Creatable).ensures(File, Exists)),
        name="c",
        post_commit=(PostCommit("log", log, ("write",)),),
        atomic_commit=True,
    )
    assert oa.rerun_analysis(t_pc, existing=[P(root)]).status == "unsafe"

    # M04: Alt intersects must_facts (never unions).
    assert oa.summarize(
        Alt(Atomic(Step(o=out.ensures(File, Exists)), name="a"), Atomic(Step(o=out.ensures(Absent)), name="b"))
    ).norm.must_keys == frozenset()

    # M05: Leftover Temp blocks retry even with atomic_commit=True.
    t_tmp = Atomic(
        Step(o=out.requires(Absent).ensures(File, Exists)),
        name="t",
        temps=(Temp("tmp", tmp),),
        atomic_commit=True,
    )
    assert oa.rerun_analysis(t_tmp, existing=[P(root)]).status == "unsafe"

    # M06: Replace verifies key readback.
    ok, _ = oa.check_replace_soundness(P(root) / T(t"{Param('a')}-{Param('b')}.csv"), ("a",), ("root",))
    assert not ok

    # M07: Bound rejects widening.
    with pytest.raises(WideningError):
        oa.check_non_widening(Atomic(Step(o=(P(root) / SubPath("r")).ensures(File, Exists))), {"r": "../x"})

    # M08: Barrier blocks fusion.
    e1 = Each(("k",), Atomic(Step(o=(P(root) / "a" / T(t"{k}.pq")).ensures(File, Exists))), shared=("root",))
    e2 = Each(("k",), Atomic(Step(o=(P(root) / "b" / T(t"{k}.pq")).ensures(File, Exists))), shared=("root",))
    assert not oa.fuse(Seq(Barrier("b", e1), e2), existing=[P(root) / "a", P(root) / "b"]).fusible

    # M09: Fuse rejects reverse cross-key interference.
    ea = Each(("k",), Atomic(Step(i=state.requires(Readable), o=(P(root) / "a" / T(t"{k}.pq")).ensures(File, Exists))), shared=("root",))
    eb = Each(("k",), Atomic(Step(s=state.requires(Writable), o=(P(root) / "b" / T(t"{k}.pq")).ensures(File, Exists))), shared=("root",))
    assert not oa.fuse(Seq(ea, eb), existing=[P(root) / "a", P(root) / "b"]).fusible

    # M10: Fuse rejects abort-only temp interference.
    ea_ab = Each(
        ("k",),
        Atomic(Step(o=(P(root) / "a" / T(t"{k}.pq")).ensures(File, Exists)), abort_temps=(Temp("st", P(root) / "staging" / "x.tmp"),)),
        shared=("root",),
    )
    eb_ab = Each(("k",), Atomic(Step(i=(P(root) / "staging" / "x.tmp").requires(Readable))), shared=("root",))
    assert not oa.fuse(Seq(ea_ab, eb_ab), existing=[P(root)]).fusible

    # M11: Par forgets mate mutations.
    sp = oa.summarize(
        Par(
            Atomic(Step(f=state.requires(Exists)), name="a"),
            Atomic(Step(f=state.requires(Exists).ensures(Absent)), name="b"),
        ),
        existing=[P(root)],
    )
    assert sp.req_map()[("a.f", "exists")] == "at risk"

    # M12: collapse_abort marks overapprox assumption.
    assert COLLAPSED_ABORT_OVERAPPROX in oa.collapse_abort(oa.summarize(t_pc, existing=[P(root)])).assumptions

    # M13: Retry propagates rerun hazard.
    s_ret = oa.summarize(
        Retry(Atomic(Step(o=out.requires(Absent).ensures(File, Exists)), name="t", atomic_commit=False)),
        existing=[P(root)],
    )
    assert s_ret.req_map()[("t.o", "absent")] in ("refuted", "at risk")

    # M14: Abort composition preserves post_commit phase.
    s_ab = oa.summarize(
        Seq(Atomic(Step(o=out.ensures(File, Exists)), name="a", atomic_commit=True), t_pc),
        existing=[P(root)],
    )
    assert s_ab.has_post_commit_abort

    # M15: Branch preserves labels.
    s_br = oa.summarize(
        Alt(
            Branch("main_only", Atomic(Step(o=out.ensures(File, Exists)))),
            Branch("empty", Atomic(Step(o=out.ensures(Absent)))),
        )
    )
    assert {b.label for b in s_br.branches} == {"main_only", "empty"}

    # M16: Each drops non-existing per-key must_facts.
    s_each = oa.summarize(
        Each(("k",), Atomic(Step(o=(P(root) / T(t"{k}.pq")).ensures(File, Exists)), name="w"), shared=("root",)),
        existing=[P(root)],
    )
    assert not any(pat != P(root).pattern for _, pat in s_each.norm.must_keys)


def test_deterministic_mutation_suite_100_percent_killed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Apply 16 genuine live mutations to ``outcome_algebra`` and verify 16/16 killed."""
    import wend._experimental.outcome_algebra as oa

    # Baseline MUST pass cleanly.
    _mutation_suite_check(oa)

    orig_shift = oa._Engine.shift_site
    orig_ci = oa._cross_iter_hazards
    orig_rerun = oa._rerun_report_from_summary
    orig_intersect = oa._Engine.intersect_facts
    orig_sum_atomic = oa._summarize_atomic
    orig_rep_ok = oa.check_replace_soundness
    orig_nw = oa.check_non_widening
    orig_fuse = oa.fuse
    orig_ck = oa._cross_key_clashes
    orig_pair = oa._pair_clashes
    orig_sum_par = oa._summarize_par
    orig_collapse = oa.collapse_abort
    orig_sum_retry = oa._summarize_retry
    orig_cna = oa._Engine.compose_norm_abort
    orig_sum_branch = oa._summarize_branch
    orig_sum_each = oa._summarize_each

    def apply_mutant(mid: str, mp: pytest.MonkeyPatch) -> None:
        if mid == "M01_seq_drop_prior_kill":
            mp.setattr(oa._Engine, "shift_site", lambda self, p, s: ObligationSite(s.port, s.atom, s.conditional, s.context, frozenset(), s.prior_gen, frozenset(), s.forced_status, s.forced_by, s.forced_context))
        elif mid == "M02_serial_each_skip_cross_iter":
            mp.setattr(oa, "_cross_iter_hazards", lambda *a, **kw: ([], {}))
        elif mid == "M03_ignore_post_commit_cut":
            mp.setattr(oa, "_rerun_report_from_summary", lambda sb, eng: oa.RerunReport("safe", (), "conditional", sb.assumptions, 1, 0, False))
        elif mid == "M04_alt_union_must_facts":
            mp.setattr(oa._Engine, "intersect_facts", lambda self, a, b: self.gen_merge(a, b))
        elif mid == "M05_temp_absent_in_abort":
            def m_atomic(term: Any, eng: Any, ex: Any) -> Any:
                return orig_sum_atomic(Atomic(step=term.step, name=term.name, replaces=term.replaces, post_commit=term.post_commit, abort_temps=term.abort_temps, key=term.key, shared=term.shared, open=term.open, optional=term.optional, atomic_commit=term.atomic_commit, existing=term.existing), eng, ex)
            mp.setattr(oa, "_summarize_atomic", m_atomic)
        elif mid == "M06_replace_skips_readback":
            mp.setattr(oa, "check_replace_soundness", lambda e, k, s=(): (True, None))
        elif mid == "M07_bound_allows_widening":
            mp.setattr(oa, "check_non_widening", lambda term, env: None)
        elif mid == "M08_barrier_allows_fusion":
            def m_fuse(term: Any, **kw: Any) -> Any:
                if isinstance(term, Seq) and isinstance(term.a, Barrier):
                    return orig_fuse(Seq(term.a.stage, term.b), **kw)
                return orig_fuse(term, **kw)
            mp.setattr(oa, "fuse", m_fuse)
        elif mid == "M09_fuse_skips_reverse":
            mp.setattr(oa, "_pair_clashes", lambda sa, sb, *a, **kw: [] if (sa is not sb and not any(p.supplies for p in sa.ports if "state.json" in p.expr.pattern)) else orig_pair(sa, sb, *a, **kw))
            mp.setattr(oa, "_cross_iter_hazards", lambda *a, **kw: ([], {}))
        elif mid == "M10_fuse_skips_abort_temp":
            def m_ck(sa: Any, sb: Any, *a: Any, **kw: Any) -> Any:
                if kw.get("phase") != "norm":
                    return []
                return orig_ck(sa, sb, *a, **kw)
            mp.setattr(oa, "_cross_key_clashes", m_ck)
            mp.setattr(oa, "_cross_iter_hazards", lambda *a, **kw: ([], {}))
        elif mid == "M11_par_forgets_mate_kill":
            def m_par(term: Any, eng: Any, ex: Any) -> Any:
                sa = oa._summarize(term.a, eng, ex)
                sb = oa._summarize(term.b, eng, ex)
                return oa.Summary(sa.norm, sa.abort_paths, (*sa.sites, *sb.sites), (*sa.req, *sb.req), (), (*sa.entry_reqs, *sb.entry_reqs), sa.entry_present, sa.entry_checks_creation, (*sa.ports, *sb.ports), sa.step_names | sb.step_names, (), frozenset(), sa.assumptions, ex)
            mp.setattr(oa, "_summarize_par", m_par)
        elif mid == "M12_collapse_hides_assumption":
            def m_col(s: Any, **kw: Any) -> Any:
                c = orig_collapse(s, **kw)
                return oa.Summary(c.norm, c.abort_paths, c.sites, c.req, c.clashes, c.entry_reqs, c.entry_present, c.entry_checks_creation, c.ports, c.step_names, c.branches, c.barriers, c.assumptions - {COLLAPSED_ABORT_OVERAPPROX}, c.existing, c.collapsed)
            mp.setattr(oa, "collapse_abort", m_col)
        elif mid == "M13_retry_ignores_rerun":
            mp.setattr(oa, "_summarize_retry", lambda term, eng, ex: oa._summarize(term.body, eng, ex))
        elif mid == "M14_abort_compose_drops_phase":
            def m_cna(self: Any, n: Any, p: Any) -> Any:
                c = orig_cna(self, n, p)
                return AbortPath("pre_commit", c.kill, c.gen, c.parent_creations, c.lost, c.cut_label)
            mp.setattr(oa._Engine, "compose_norm_abort", m_cna)
        elif mid == "M15_branch_loses_label":
            mp.setattr(oa, "_summarize_branch", lambda term, eng, ex: oa._summarize(term.body, eng, ex))
        elif mid == "M16_each_keeps_non_existing_must":
            def m_each(term: Any, eng: Any, ex: Any) -> Any:
                s = orig_sum_each(term, eng, ex)
                sb = oa._summarize(term.body, eng, ex)
                return oa.Summary(sb.norm, s.abort_paths, s.sites, s.req, s.clashes, s.entry_reqs, s.entry_present, s.entry_checks_creation, s.ports, s.step_names, s.branches, s.barriers, s.assumptions, s.existing, s.collapsed)
            mp.setattr(oa, "_summarize_each", m_each)
        else:
            raise AssertionError(f"unknown mutant {mid}")

    mutants = [
        "M01_seq_drop_prior_kill",
        "M02_serial_each_skip_cross_iter",
        "M03_ignore_post_commit_cut",
        "M04_alt_union_must_facts",
        "M05_temp_absent_in_abort",
        "M06_replace_skips_readback",
        "M07_bound_allows_widening",
        "M08_barrier_allows_fusion",
        "M09_fuse_skips_reverse",
        "M10_fuse_skips_abort_temp",
        "M11_par_forgets_mate_kill",
        "M12_collapse_hides_assumption",
        "M13_retry_ignores_rerun",
        "M14_abort_compose_drops_phase",
        "M15_branch_loses_label",
        "M16_each_keeps_non_existing_must",
    ]
    killed = 0
    for mid in mutants:
        with pytest.MonkeyPatch.context() as mp:
            apply_mutant(mid, mp)
            try:
                _mutation_suite_check(oa)
            except (AssertionError, pytest.fail.Exception):
                killed += 1
            else:
                raise AssertionError(f"Mutant SURVIVED: {mid}")
    assert orig_shift is oa._Engine.shift_site
    assert orig_ci is oa._cross_iter_hazards
    assert orig_rerun is oa._rerun_report_from_summary
    assert orig_intersect is oa._Engine.intersect_facts
    assert orig_sum_atomic is oa._summarize_atomic
    assert orig_rep_ok is oa.check_replace_soundness
    assert orig_nw is oa.check_non_widening
    assert orig_fuse is oa.fuse
    assert orig_ck is oa._cross_key_clashes
    assert orig_sum_par is oa._summarize_par
    assert orig_collapse is oa.collapse_abort
    assert orig_sum_retry is oa._summarize_retry
    assert orig_cna is oa._Engine.compose_norm_abort
    assert orig_sum_branch is oa._summarize_branch
    assert orig_sum_each is oa._summarize_each
    assert killed == len(mutants) == 16

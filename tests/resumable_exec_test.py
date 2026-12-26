"""Tests for wend._experimental.resumable_exec.

Covers:
1. Strict epistemic separation (StaticCertificate / CheckEvent / RuntimeReceipt /
   TraceAuditReport) and PR #165 4-answer discipline.
2. Parallel interleavings & bisimulation (WRITE || WRITE, WRITE || COLLECT,
   and forced serialization of COLLECT on manifest.jsonl).
3. Exhaustive cut-point crash injection + changed-input resume on Wikidata-pq
   (including all 9 m/s/b rerun transitions + x JSON-fallback, torn manifest
   tails, post-rename pre-manifest crash, and ResidualSet equivalence on
   claims_refs/).
4. NYC Taxi parallel-partition -> dynamic-compact -> purge (safe vs naive lost
   update, exhaustive cut-point crashes with changed spilled months, and
   post-purge irreversibility).
5. Impossibility results (claims_refs, external writers, destructive purge) and
   adversarial alias/partial-write tests (symlink, hardlink, torn write).
6. Deterministic mutation suite (14/14 killed = 100% kill rate).
"""

from __future__ import annotations

import itertools
import sys
from pathlib import Path

import pytest

from wend import Differ
from wend._experimental.resumable_exec import (
    AliasLink,
    AppendManifest,
    AtomicRename,
    CheckEvent,
    Crash,
    DirectWrite,
    ExternalMutate,
    Mkdir,
    ReadFile,
    RuntimeReceipt,
    StaticCertificate,
    TaxiLayout,
    TaxiMonthSpec,
    WikidataLayout,
    WorldState,
    WriteTmp,
    apply_event,
    audit_trace,
    certify_runs_between,
    check_clean_equivalence,
    check_interleaving_bisimulation,
    check_residual_equivalence,
    interleave_streams,
    make_chunk_spec,
    plan_write_chunk,
    run_exhaustive_taxi_crashes,
    run_exhaustive_wikidata_crashes,
    run_taxi_pipeline,
    run_wikidata_pipeline,
)


sys.path.insert(0, str(Path(__file__).parents[1] / "bench"))

from wikidata_pq_steps import COLLECT, KEEP, SETS, WRITE  # noqa: E402


# ---------------------------------------------------------------------------
# 1. Static vs runtime separation & 4-answer discipline
# ---------------------------------------------------------------------------


def test_static_certificates_separate_from_runtime_receipts() -> None:
    existing = list(SETS.values())
    c_ww = certify_runs_between("write_write", WRITE, WRITE, Differ("chunk"), existing=existing)
    c_wc = certify_runs_between("write_collect", WRITE, COLLECT, Differ("chunk"), existing=existing)
    c_cc = certify_runs_between(
        "collect_collect",
        COLLECT,
        COLLECT,
        Differ("chunk"),
        Differ("main_number"),
        Differ("scholar_number"),
        existing=existing,
    )
    c_kk = certify_runs_between("keep_keep", KEEP, KEEP, Differ("key"))

    assert isinstance(c_ww, StaticCertificate)
    assert c_ww.answer_kind == "witnessed"  # claims_refs "sometimes"
    assert "builtin_values" in c_ww.assumptions
    assert "closed_world" in c_ww.assumptions
    assert c_wc.answer_kind == "conditional"  # never bare "proved"
    assert c_wc.crossings == ()
    assert c_kk.answer_kind == "conditional"
    assert any(c[3] == "always" and "manifest" in c[1] for c in c_cc.crossings)

    # Runtime execution emits RuntimeReceipt with verdict="witnessed" and CheckEvent
    layout = WikidataLayout()
    state = run_wikidata_pipeline(layout, [make_chunk_spec(0, "b")], protocol="wal_idempotent")
    assert state.receipts
    assert all(isinstance(r, RuntimeReceipt) and r.verdict == "witnessed" for r in state.receipts)
    obs = state.check_event("after_run", layout.split_log_path())
    assert isinstance(obs, CheckEvent)
    assert obs.exists and not obs.manifest_tail_torn

    # Independent operational trace checker never claims "proved"
    report = audit_trace(state, manifest_paths=layout.all_manifests(), data_prefixes=layout.data_dirs())
    assert report.ok
    assert report.answer_kind == "witnessed"


# ---------------------------------------------------------------------------
# 2. Parallel interleavings & bisimulation
# ---------------------------------------------------------------------------


def test_write_parallel_write_is_trace_safe_and_bisimilar() -> None:
    layout = WikidataLayout()
    c0, c1 = make_chunk_spec(0, "b"), make_chunk_spec(1, "x")
    streams = {
        "w0": plan_write_chunk(layout, c0, protocol="wal_idempotent"),
        "w1": plan_write_chunk(layout, c1, protocol="wal_idempotent"),
    }
    states = {}
    for sched in ("sequential", "round_robin", "reverse", "interleave_pairs"):
        st = interleave_streams(streams, schedule=sched, group="write_par")
        report = audit_trace(st)
        assert report.ok, f"schedule {sched} failed: {report.violations}"
        states[sched] = st

    ref = states["sequential"]
    for sched, st in states.items():
        eq = check_interleaving_bisimulation(st, ref, order_sensitive=True)
        assert eq.holds, f"{sched} not bisimilar to sequential: {eq.reason}"


def test_write_parallel_collect_different_chunks_is_trace_safe() -> None:
    layout = WikidataLayout()
    c0, c1 = make_chunk_spec(0, "m"), make_chunk_spec(1, "b")
    # Prepare chunk 0 in routed/ before racing WRITE(c1) || COLLECT(c0)
    base = WorldState()
    for ev in plan_write_chunk(layout, c0, protocol="wal_idempotent"):
        apply_event(base, ev)

    collect_c0 = [
        AtomicRename(
            "collect_c0",
            f"{layout.routed_dir('main')}/chunk_0.parquet",
            f"{layout.set_dir('main')}/chunk_0.parquet",
        ),
        AppendManifest("collect_c0", layout.manifest_path("main"), {"chunk": 0, "number": 0}),
        AppendManifest("collect_c0", layout.split_log_path(), {"chunk": 0, "numbers": {"main": 0}}),
    ]
    streams = {
        "w1": plan_write_chunk(layout, c1, protocol="wal_idempotent"),
        "c0": collect_c0,
    }
    states = {}
    for sched in ("sequential", "round_robin", "reverse"):
        st = interleave_streams(streams, schedule=sched, group="wc_par", initial_state=base.clone())
        report = audit_trace(st, manifest_paths=layout.all_manifests())
        assert report.ok, f"WRITE(1) || COLLECT(0) failed on {sched}: {report.violations}"
        states[sched] = st

    ref = states["sequential"]
    for sched, st in states.items():
        eq = check_interleaving_bisimulation(
            st, ref, manifest_paths=layout.all_manifests(), order_sensitive=True
        )
        assert eq.holds, f"{sched} diverged: {eq.reason}"


def test_concurrent_collect_is_refuted_and_requires_serialization() -> None:
    layout = WikidataLayout()
    streams = {
        "c0": [
            AppendManifest("collect_0", layout.manifest_path("main"), {"chunk": 0, "number": 0}),
            AppendManifest("collect_0", layout.split_log_path(), {"chunk": 0, "numbers": {"main": 0}}),
        ],
        "c1": [
            AppendManifest("collect_1", layout.manifest_path("main"), {"chunk": 1, "number": 1}),
            AppendManifest("collect_1", layout.split_log_path(), {"chunk": 1, "numbers": {"main": 1}}),
        ],
    }
    st = interleave_streams(streams, schedule="round_robin", group="collect_par")
    report = audit_trace(st, manifest_paths=layout.all_manifests())
    assert not report.ok
    assert any(v.kind == "write_write_conflict" for v in report.violations)


# ---------------------------------------------------------------------------
# 3. Exhaustive cut-point crash injection (Wikidata-pq)
# ---------------------------------------------------------------------------


def test_exhaustive_wikidata_crashes_wal_idempotent_changed_input_same_refs() -> None:
    layout = WikidataLayout()
    initial = [make_chunk_spec(0, "b"), make_chunk_spec(1, "m"), make_chunk_spec(2, "x")]
    # Changed input: chunk 1 switches m -> s (loses main, gains scholar),
    # chunk 2 switches x -> b (gains claims + parquet labels)
    resumed = [
        make_chunk_spec(0, "b", payload_tag="r0"),
        make_chunk_spec(1, "s", payload_tag="r1"),
        make_chunk_spec(2, "b", payload_tag="r2"),
    ]
    outcomes = run_exhaustive_wikidata_crashes(
        layout, initial, resumed, protocol="wal_idempotent", inject_torn_on_manifest=False
    )
    assert len(outcomes) > 100
    assert all(o.holds_residual for o in outcomes), [o for o in outcomes if not o.holds_residual][:5]
    assert all(o.audit_ok for o in outcomes), [o for o in outcomes if not o.audit_ok][:5]


def test_exhaustive_wikidata_crashes_with_torn_manifest_tail() -> None:
    layout = WikidataLayout()
    initial = [make_chunk_spec(0, "b"), make_chunk_spec(1, "m")]
    resumed = [make_chunk_spec(0, "b"), make_chunk_spec(1, "s")]
    outcomes_wal = run_exhaustive_wikidata_crashes(
        layout, initial, resumed, protocol="wal_idempotent", inject_torn_on_manifest=True
    )
    assert all(o.holds_residual for o in outcomes_wal), [
        o for o in outcomes_wal if not o.holds_residual
    ][:5]
    assert all(o.audit_ok for o in outcomes_wal), [o for o in outcomes_wal if not o.audit_ok][:5]

    # Contrast with naive protocol: fails on torn manifest cuts!
    outcomes_naive = run_exhaustive_wikidata_crashes(
        layout, initial, resumed, protocol="naive", inject_torn_on_manifest=True
    )
    assert any(not o.holds_residual or not o.audit_ok for o in outcomes_naive)


def test_move_then_log_fails_post_rename_pre_manifest_crash_vs_wal() -> None:
    layout = WikidataLayout()
    chunks = [make_chunk_spec(0, "b"), make_chunk_spec(1, "m")]

    # Run move_then_log and locate the exact cut right after AtomicRename before AppendManifest
    base_mtl = run_wikidata_pipeline(layout, chunks, protocol="move_then_log")
    cut = next(
        i + 1
        for i, te in enumerate(base_mtl.trace)
        if te.event.actor == "collect_c0"
        and isinstance(te.event, AtomicRename)
        and i + 1 < len(base_mtl.trace)
        and isinstance(base_mtl.trace[i + 1].event, AppendManifest)
    )
    st_mtl = WorldState()
    for te in base_mtl.trace[:cut]:
        apply_event(st_mtl, te.event)
    apply_event(st_mtl, Crash("post_rename_pre_manifest"))
    resumed_mtl = run_wikidata_pipeline(
        layout, chunks, protocol="move_then_log", initial_state=st_mtl, resume_mode=True
    )
    clean_ref = run_wikidata_pipeline(layout, chunks, protocol="wal_idempotent")
    eq_mtl = check_clean_equivalence(resumed_mtl, clean_ref, manifest_paths=layout.all_manifests())
    audit_mtl = audit_trace(
        resumed_mtl, manifest_paths=layout.all_manifests(), data_prefixes=layout.data_dirs()
    )
    assert not eq_mtl.holds
    assert not audit_mtl.ok
    assert any(v.kind == "orphan_moved_file" for v in audit_mtl.violations)

    # Now same crash cut under wal_idempotent: clean equivalence holds!
    base_wal = run_wikidata_pipeline(layout, chunks, protocol="wal_idempotent")
    cut_wal = next(
        i + 1
        for i, te in enumerate(base_wal.trace)
        if te.event.actor == "collect_c0"
        and isinstance(te.event, AtomicRename)
        and i + 1 < len(base_wal.trace)
        and isinstance(base_wal.trace[i + 1].event, AppendManifest)
    )
    st_wal = WorldState()
    for te in base_wal.trace[:cut_wal]:
        apply_event(st_wal, te.event)
    apply_event(st_wal, Crash("post_rename_pre_manifest"))
    resumed_wal = run_wikidata_pipeline(
        layout, chunks, protocol="wal_idempotent", initial_state=st_wal, resume_mode=True
    )
    eq_wal = check_clean_equivalence(resumed_wal, clean_ref, manifest_paths=layout.all_manifests())
    audit_wal = audit_trace(
        resumed_wal, manifest_paths=layout.all_manifests(), data_prefixes=layout.data_dirs()
    )
    assert eq_wal.holds, eq_wal.reason
    assert audit_wal.ok, audit_wal.violations


@pytest.mark.parametrize(
    ("first_kind", "second_kind"),
    list(itertools.product(("m", "s", "b", "x"), ("m", "s", "b", "x"))),
)
def test_all_wikidata_rerun_transitions_including_json_fallback(
    first_kind: str, second_kind: str
) -> None:
    layout = WikidataLayout()
    st = WorldState()
    for ev in plan_write_chunk(layout, make_chunk_spec(3, first_kind), protocol="wal_idempotent"):
        apply_event(st, ev)
    apply_event(st, Crash("between_attempts"))
    for ev in plan_write_chunk(layout, make_chunk_spec(3, second_kind), protocol="wal_idempotent"):
        apply_event(st, ev)

    clean = WorldState()
    for ev in plan_write_chunk(layout, make_chunk_spec(3, second_kind), protocol="wal_idempotent"):
        apply_event(clean, ev)

    # Same ref_version -> claims_refs match if both have claims; if first had claims
    # and second lost them (e.g. m->s, b->x), residual captures the stale claims_refs file!
    eq_res = check_residual_equivalence(st, clean, residual_predicate=layout.is_residual_path)
    assert eq_res.holds, eq_res.reason
    eq_clean = check_clean_equivalence(st, clean)
    if first_kind in ("b", "m") and second_kind in ("s", "x"):
        assert not eq_clean.holds
        assert all("/claims_refs/" in p for p in eq_res.residual_stale)


def test_impossibility_1_claims_refs_cannot_be_clean_equivalent() -> None:
    """Changed entity range alters claims_refs key; no replace owns it."""
    layout = WikidataLayout()
    c_v1 = [make_chunk_spec(0, "b", ref_version="v1")]
    c_v2 = [make_chunk_spec(0, "b", ref_version="v2")]
    st = WorldState()
    for ev in plan_write_chunk(layout, c_v1[0], protocol="wal_idempotent"):
        apply_event(st, ev)
    apply_event(st, Crash("after_write_refs_changed"))
    resumed = run_wikidata_pipeline(
        layout, c_v2, protocol="wal_idempotent", initial_state=st, resume_mode=True
    )
    clean_v2 = run_wikidata_pipeline(layout, c_v2, protocol="wal_idempotent")
    eq_clean = check_clean_equivalence(resumed, clean_v2, manifest_paths=layout.all_manifests())
    eq_res = check_residual_equivalence(
        resumed,
        clean_v2,
        residual_predicate=layout.is_residual_path,
        manifest_paths=layout.all_manifests(),
    )
    assert not eq_clean.holds
    assert eq_res.holds
    assert len(eq_res.residual_stale) == 2
    assert all("/claims_refs/" in p for p in eq_res.residual_stale)


# ---------------------------------------------------------------------------
# 4. NYC Taxi pipeline (parallel partition -> dynamic compact -> purge)
# ---------------------------------------------------------------------------


def _taxi_specs(*, changed: bool = False) -> list[TaxiMonthSpec]:
    if not changed:
        return [
            TaxiMonthSpec("green", 2024, 1, {(2024, 1): b"j1"}),
            TaxiMonthSpec("green", 2024, 2, {(2024, 1): b"f1", (2024, 2): b"f2"}),
            TaxiMonthSpec("green", 2024, 3, {(2024, 2): b"m2", (2024, 3): b"m3"}),
        ]
    # Changed input: Feb stops spilling into Jan, Mar gains a spill into Apr!
    return [
        TaxiMonthSpec("green", 2024, 1, {(2024, 1): b"j1_new"}),
        TaxiMonthSpec("green", 2024, 2, {(2024, 2): b"f2_new"}),
        TaxiMonthSpec("green", 2024, 3, {(2024, 3): b"m3_new", (2024, 4): b"m4_new"}),
    ]


def test_taxi_safe_parallel_partition_vs_naive_lost_update() -> None:
    layout = TaxiLayout()
    specs = _taxi_specs()

    # Safe source-named partitioning is trace-safe and bisimilar across schedules
    states = {
        sched: run_taxi_pipeline(layout, specs, naive=False, purge=False, schedule=sched)
        for sched in ("sequential", "round_robin", "reverse")
    }
    for sched, st in states.items():
        assert audit_trace(st).ok, f"{sched} failed audit"
        assert check_interleaving_bisimulation(st, states["sequential"]).holds
    jan, _ = states["sequential"].read_bytes(layout.monthly_path("green", 2024, 1))
    assert b"from-2024-01.parquet=j1" in jan and b"from-2024-02.parquet=f1" in jan

    # Naive fixed part-0.parquet loses Jan trips and fails trace audit
    naive_st = run_taxi_pipeline(layout, specs, naive=True, purge=False, schedule="round_robin")
    naive_report = audit_trace(naive_st)
    assert not naive_report.ok
    assert any(v.kind == "write_write_conflict" for v in naive_report.violations)
    jan_naive, _ = naive_st.read_bytes(layout.monthly_path("green", 2024, 1))
    assert not (b"j1" in jan_naive and b"f1" in jan_naive)


def test_exhaustive_taxi_crashes_with_changed_spilled_months() -> None:
    layout = TaxiLayout()
    initial = _taxi_specs(changed=False)
    resumed = _taxi_specs(changed=True)
    outcomes = run_exhaustive_taxi_crashes(
        layout, initial, resumed, protocol="wal_idempotent", purge=False
    )
    assert len(outcomes) > 15
    assert all(o.holds_clean for o in outcomes), [o for o in outcomes if not o.holds_clean][:5]
    assert all(o.audit_ok for o in outcomes), [o for o in outcomes if not o.audit_ok][:5]


def test_impossibility_3_purge_before_compact_breaks_resumability() -> None:
    layout = TaxiLayout()
    specs = _taxi_specs()
    # Clean run with purge_before_compact succeeds only if nothing crashes before compact;
    # crashing immediately after purge unlinks raw makes resumption impossible.
    base = run_taxi_pipeline(layout, specs, purge=True, purge_before_compact=True)
    cut = next(
        i + 1
        for i, te in enumerate(base.trace)
        if te.event.actor.startswith("purge_")
    )
    st = WorldState()
    for te in base.trace[:cut]:
        apply_event(st, te.event)
    apply_event(st, Crash("after_early_purge", reset_volatile_alloc=True))
    with pytest.raises(FileNotFoundError, match="already purged"):
        run_taxi_pipeline(layout, specs, purge=True, initial_state=st, resume_mode=True)

    # Also normal purge followed by crash-resume after purge removes raw source
    outcomes = run_exhaustive_taxi_crashes(
        layout, specs, specs, protocol="wal_idempotent", purge=True
    )
    assert any(not o.holds_clean and "already purged" in o.reason for o in outcomes)


# ---------------------------------------------------------------------------
# 5. Impossibility 2 (external writers), aliases, and partial writes
# ---------------------------------------------------------------------------


def test_impossibility_2_external_writer_defeats_clean_equivalence() -> None:
    layout = WikidataLayout()
    specs = [make_chunk_spec(0, "m")]
    st = run_wikidata_pipeline(layout, specs, protocol="wal_idempotent")
    target = f"{layout.set_dir('main')}/chunk_0.parquet"
    apply_event(st, ExternalMutate("rogue", target, "corrupt", b"clean_bytes"))
    apply_event(st, ReadFile("downstream", target))
    clean = run_wikidata_pipeline(layout, specs, protocol="wal_idempotent")
    eq = check_clean_equivalence(st, clean, manifest_paths=layout.all_manifests())
    report = audit_trace(st, manifest_paths=layout.all_manifests())
    assert not eq.holds
    assert not report.ok
    kinds = {v.kind for v in report.violations}
    assert "external_interference" in kinds
    assert "external_read_race" in kinds
    assert "partial_read" in kinds


def test_symlink_and_hardlink_aliasing_caught_by_inode_aware_checker() -> None:
    # Symlink directory alias
    st_sym = WorldState()
    apply_event(st_sym, Mkdir("setup", "/real/dir"))
    apply_event(st_sym, AliasLink("setup", "/alias/dir", "/real/dir", "symlink"))
    apply_event(st_sym, WriteTmp("a", "/real/dir/out.parquet", b"from_a"), concurrent_group="g")
    apply_event(st_sym, WriteTmp("b", "/alias/dir/out.parquet", b"from_b"), concurrent_group="g")
    sym_report = audit_trace(st_sym)
    assert not sym_report.ok
    assert any(v.kind == "alias_collision" for v in sym_report.violations)
    # Lexical-only (symlink-blind) misses it!
    assert audit_trace(st_sym, track_symlinks=False, track_inodes=False).ok

    # Hardlink file alias
    st_hl = WorldState()
    apply_event(st_hl, DirectWrite("setup", "/d1/a.parquet", b"init"))
    apply_event(st_hl, AliasLink("setup", "/d2/b.parquet", "/d1/a.parquet", "hardlink"))
    apply_event(st_hl, DirectWrite("w1", "/d1/a.parquet", b"from_1"), concurrent_group="g")
    apply_event(st_hl, DirectWrite("w2", "/d2/b.parquet", b"from_2"), concurrent_group="g")
    hl_report = audit_trace(st_hl)
    assert not hl_report.ok
    assert any(v.kind == "alias_collision" for v in hl_report.violations)
    # Inode-blind misses hardlink collision!
    assert audit_trace(st_hl, track_inodes=False).ok


def test_partial_write_cleaned_on_wal_resume_vs_visible_on_direct_write() -> None:
    layout = WikidataLayout()
    spec = make_chunk_spec(0, "m")
    st = WorldState()
    tmp = f"{layout.routed_dir('main')}/chunk_0.parquet.tmp"
    apply_event(st, WriteTmp("write_c0", tmp, b"payload", partial=True))
    apply_event(st, Crash("mid_tmp"))
    resumed = run_wikidata_pipeline(
        layout, [spec], protocol="wal_idempotent", initial_state=st, resume_mode=True
    )
    clean = run_wikidata_pipeline(layout, [spec], protocol="wal_idempotent")
    assert check_clean_equivalence(resumed, clean, manifest_paths=layout.all_manifests()).holds
    assert audit_trace(resumed, manifest_paths=layout.all_manifests()).ok

    # DirectWrite partial is immediately visible to readers
    st_bad = WorldState()
    target = f"{layout.routed_dir('main')}/chunk_0.parquet"
    apply_event(st_bad, DirectWrite("write_c0", target, b"payload", partial=True))
    apply_event(st_bad, ReadFile("reader", target))
    rep = audit_trace(st_bad, allow_temp_leftovers=True)
    assert not rep.ok
    assert any(v.kind == "partial_read" for v in rep.violations)


# ---------------------------------------------------------------------------
# 6. Deterministic mutation suite (14/14 = 100% kill rate)
# ---------------------------------------------------------------------------


def test_mutation_suite_all_14_killed() -> None:
    layout = WikidataLayout()
    taxi = TaxiLayout()
    results: dict[str, bool] = {}

    # M01: skip torn tail repair
    m01 = run_exhaustive_wikidata_crashes(
        layout,
        [make_chunk_spec(0, "m")],
        [make_chunk_spec(0, "m")],
        protocol="wal_idempotent",
        inject_torn_on_manifest=True,
        skip_torn_tail_repair=True,
    )
    results["M01_skip_torn_tail_repair"] = any(not o.holds_residual or not o.audit_ok for o in m01)

    # M02: skip WAL intent replay
    m02 = run_exhaustive_wikidata_crashes(
        layout,
        [make_chunk_spec(0, "b")],
        [make_chunk_spec(0, "b")],
        protocol="wal_idempotent",
        skip_wal_intent=True,
    )
    results["M02_skip_wal_intent"] = any(not o.holds_clean or not o.audit_ok for o in m02)

    # M03: skip manifest dedup
    m03 = run_exhaustive_wikidata_crashes(
        layout,
        [make_chunk_spec(0, "m")],
        [make_chunk_spec(0, "m")],
        protocol="wal_idempotent",
        skip_manifest_dedup=True,
    )
    results["M03_skip_manifest_dedup"] = any(not o.holds_clean for o in m03)

    # M04: non-atomic direct write under torn/partial write
    st_m04 = WorldState()
    apply_event(st_m04, DirectWrite("w", "/a/x.parquet", b"abcdef", partial=True))
    apply_event(st_m04, ReadFile("r", "/a/x.parquet"))
    results["M04_non_atomic_direct_write"] = not audit_trace(st_m04).ok

    # M05: skip replace cleanup on rerun (b -> m leaves stale scholar routed files)
    st_m05 = WorldState()
    for ev in plan_write_chunk(layout, make_chunk_spec(0, "b"), protocol="wal_idempotent"):
        apply_event(st_m05, ev)
    for ev in plan_write_chunk(
        layout, make_chunk_spec(0, "m"), protocol="wal_idempotent", skip_replace_cleanup=True
    ):
        apply_event(st_m05, ev)
    clean_m = WorldState()
    for ev in plan_write_chunk(layout, make_chunk_spec(0, "m"), protocol="wal_idempotent"):
        apply_event(clean_m, ev)
    results["M05_skip_replace_cleanup"] = not check_residual_equivalence(
        st_m05, clean_m, residual_predicate=layout.is_residual_path
    ).holds

    # M06: non-injective allocator reuses number 0 across chunks
    st_m06 = run_wikidata_pipeline(
        layout,
        [make_chunk_spec(0, "m"), make_chunk_spec(1, "m")],
        protocol="wal_idempotent",
        non_injective_alloc=True,
    )
    clean_2 = run_wikidata_pipeline(
        layout, [make_chunk_spec(0, "m"), make_chunk_spec(1, "m")], protocol="wal_idempotent"
    )
    results["M06_non_injective_alloc"] = not check_clean_equivalence(
        st_m06, clean_2, manifest_paths=layout.all_manifests()
    ).holds

    # M07: concurrent collect on manifest.jsonl
    st_m07 = interleave_streams(
        {
            "c0": [AppendManifest("c0", layout.split_log_path(), {"chunk": 0})],
            "c1": [AppendManifest("c1", layout.split_log_path(), {"chunk": 1})],
        },
        schedule="round_robin",
        group="collect_par",
    )
    results["M07_concurrent_collect"] = not audit_trace(st_m07).ok

    # M08: naive taxi partition (fixed part-0.parquet)
    st_m08 = run_taxi_pipeline(taxi, _taxi_specs(), naive=True, purge=False, schedule="round_robin")
    results["M08_naive_taxi_partition"] = not audit_trace(st_m08).ok

    # M09: purge before compact breaks crash-resumption
    base_m09 = run_taxi_pipeline(taxi, _taxi_specs(), purge=True, purge_before_compact=True)
    cut_m09 = next(
        i + 1 for i, te in enumerate(base_m09.trace) if te.event.actor.startswith("purge_")
    )
    st_m09 = WorldState()
    for te in base_m09.trace[:cut_m09]:
        apply_event(st_m09, te.event)
    apply_event(st_m09, Crash("m09", reset_volatile_alloc=True))
    try:
        run_taxi_pipeline(taxi, _taxi_specs(), purge=True, initial_state=st_m09, resume_mode=True)
        results["M09_purge_before_compact"] = False
    except FileNotFoundError:
        results["M09_purge_before_compact"] = True

    # M10: checker ignores hardlink inode tracking
    st_hl = WorldState()
    apply_event(st_hl, DirectWrite("s", "/a", b"0"))
    apply_event(st_hl, AliasLink("s", "/b", "/a", "hardlink"))
    apply_event(st_hl, DirectWrite("w1", "/a", b"1"), concurrent_group="g")
    apply_event(st_hl, DirectWrite("w2", "/b", b"2"), concurrent_group="g")
    results["M10_checker_ignores_hardlink"] = (
        (not audit_trace(st_hl, track_inodes=True).ok)
        and audit_trace(st_hl, track_inodes=False).ok
    )

    # M11: checker ignores symlink resolution
    st_sy = WorldState()
    apply_event(st_sy, Mkdir("s", "/real"))
    apply_event(st_sy, AliasLink("s", "/sym", "/real", "symlink"))
    apply_event(st_sy, WriteTmp("w1", "/real/f", b"1"), concurrent_group="g")
    apply_event(st_sy, WriteTmp("w2", "/sym/f", b"2"), concurrent_group="g")
    results["M11_checker_ignores_symlink"] = (
        (not audit_trace(st_sy, track_symlinks=True).ok)
        and audit_trace(st_sy, track_symlinks=False, track_inodes=False).ok
    )

    # M12: checker ignores partial reads
    st_pr = WorldState()
    apply_event(st_pr, DirectWrite("w", "/f", b"data", partial=True))
    apply_event(st_pr, ReadFile("r", "/f"))
    results["M12_checker_ignores_partial"] = (
        (not audit_trace(st_pr, check_partial_reads=True).ok)
        and audit_trace(st_pr, check_partial_reads=False).ok
    )

    # M13: checker ignores external writers
    st_ex = WorldState()
    apply_event(st_ex, ExternalMutate("ext", "/f", "write", b"x"))
    results["M13_checker_ignores_external"] = (
        (not audit_trace(st_ex, check_external_interference=True).ok)
        and audit_trace(st_ex, check_external_interference=False).ok
    )

    # M14: clean-equivalence ignores claims_refs residual
    st_r1 = run_wikidata_pipeline(
        layout, [make_chunk_spec(0, "b", ref_version="v1", payload_tag="same")]
    )
    st_r2 = run_wikidata_pipeline(
        layout, [make_chunk_spec(0, "b", ref_version="v2", payload_tag="same")]
    )
    eq_strict = check_clean_equivalence(st_r1, st_r2, manifest_paths=layout.all_manifests())
    eq_blind = check_clean_equivalence(
        st_r1,
        st_r2,
        manifest_paths=layout.all_manifests(),
        ignore_residual_for_mutant=layout.is_residual_path,
    )
    results["M14_equiv_ignores_residual"] = (not eq_strict.holds) and eq_blind.holds

    assert len(results) == 14
    unkilled = [k for k, v in results.items() if not v]
    assert not unkilled, f"unkilled mutants: {unkilled}"

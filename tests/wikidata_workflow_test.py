"""Tests for the realistic multi-stage Wikidata-PQ workflow comparison.

Covers:
1. Exact 3-way output parity (file trees, manifests, row counts, logical SHA-256)
   across ``baseline``, ``published_wend`` (0.6.1), and ``successor_wend``
   (``data-steps-model@7cbd42d8``).
2. Honest AST count of path-declaration sites across the three versions.
3. Concrete hazards: overlapping/inverted/mixed-width chunk ranges, stale
   routed/partition/quarantine/tmp files, cross-set ``claims_labels`` gating
   (plus the real ``{release}-scholar`` suffix collision), malformed names and
   table/key domain mismatches, and partial-rerun gaps / interrupted moves.
4. Verified API gaps on wend 0.6.1 and ``data-steps-model@7cbd42d8``.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import polars as pl
import pytest

from wend import Exists, File, P, Param, Segment, Step, T, U, WendWarning, Writable
from wend._experimental.successor import (
    History,
    Retained,
    Runs,
    UnsettledError,
)


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from experiments.wikidata_workflow import (  # noqa: E402
    baseline,
    benchmark,
    fixtures,
    published_wend,
    successor_wend,
)


REL = fixtures.RELEASE_DEFAULT


# ---------------------------------------------------------------------------
# 1. Exact 3-way output parity
# ---------------------------------------------------------------------------


def test_three_way_exact_output_parity(tmp_path: Path) -> None:
    kinds = fixtures.DEFAULT_CHUNK_KINDS  # "bmxqsb"
    base_res = baseline.run_workflow(tmp_path / "base", release=REL, chunk_kinds=kinds)
    pub_res = published_wend.run_workflow(tmp_path / "pub", release=REL, chunk_kinds=kinds)
    succ_res = successor_wend.run_workflow(tmp_path / "succ", release=REL, chunk_kinds=kinds)

    sb = fixtures.snapshot_tree(tmp_path / "base")
    sp = fixtures.snapshot_tree(tmp_path / "pub")
    ss = fixtures.snapshot_tree(tmp_path / "succ")

    assert sb.files == sp.files == ss.files
    assert len(sb.files) > 400
    assert sb.row_counts == sp.row_counts == ss.row_counts
    assert sb.digests == sp.digests == ss.digests
    assert sb.manifests == sp.manifests == ss.manifests

    assert base_res["numbered_counts"] == pub_res["numbered_counts"] == succ_res["numbered_counts"]
    assert base_res["numbered_counts"] == {"main": 5, "scholar": 5}

    # Verify quarantine sidecar exists for the "q" chunk (chunk 3 in "bmxqsb" -> main chunk 3)
    assert any(p.endswith("quarantine/chunk_3.parquet") for p in sb.files)

    # Verify JSON fallback occurred for the "x" chunk (chunk 2 in "bmxqsb" -> main chunk 2)
    assert not (base_res["main_root"] / "data" / "claims" / "chunk_2.parquet").exists()

    # Verify cross-set claims_labels genuinely incorporates labels from BOTH sets.
    cl_files = sorted((base_res["main_root"] / "hub" / "claims_labels").glob("*/*.parquet"))
    assert cl_files
    sources = set()
    for p in cl_files:
        sources.update(pl.read_parquet(p).get_column("source").unique().to_list())
    assert sources == {"main", "scholar"}

    # Clean trees pass both validators with zero issues.
    for root in (base_res["main_root"], base_res["scholar_root"]):
        v = baseline.validate_set(root)
        assert v == {"stray": [], "overlaps": [], "width_mismatch": [], "missing_audits": []}
    for root in (pub_res["main_root"], pub_res["scholar_root"]):
        v = published_wend.validate_set(root)
        assert v == {
            "stray": [],
            "bad_domain": [],
            "inverted": [],
            "overlaps": [],
            "width_mismatch": [],
            "missing_audits": [],
        }


def test_terms_json_fallback_parity(tmp_path: Path) -> None:
    """Exercise ``kind='t'`` where all 4 term tables stay JSON instead of Parquet."""
    kinds = "bt"
    baseline.run_workflow(tmp_path / "base", release=REL, chunk_kinds=kinds)
    published_wend.run_workflow(tmp_path / "pub", release=REL, chunk_kinds=kinds)
    successor_wend.run_workflow(tmp_path / "succ", release=REL, chunk_kinds=kinds)

    sb = fixtures.snapshot_tree(tmp_path / "base")
    sp = fixtures.snapshot_tree(tmp_path / "pub")
    ss = fixtures.snapshot_tree(tmp_path / "succ")
    assert sb.files == sp.files == ss.files
    assert sb.digests == sp.digests == ss.digests
    assert any(p.endswith("data/labels/chunk_1.json") for p in sb.files)


# ---------------------------------------------------------------------------
# 2. Honest AST declaration audit
# ---------------------------------------------------------------------------


def test_ast_path_declaration_audit() -> None:
    audit = benchmark._count_layout_spellings()
    assert audit["baseline"]["regex_compiles"] == 14
    assert audit["baseline"]["glob_literals"] >= 11
    assert audit["published_wend"]["regex_compiles"] == 0
    assert audit["published_wend"]["glob_literals"] == 0
    assert audit["successor_wend"]["regex_compiles"] == 0
    assert audit["successor_wend"]["glob_literals"] == 2  # require_gather=False fallback
    # Fewer total pattern sites in published_wend than baseline
    assert audit["published_wend"]["total_pattern_sites"] < audit["baseline"]["total_pattern_sites"]


# ---------------------------------------------------------------------------
# 3. Hazards: chunk ranges, stale files, cross-set gate, malformed names, gaps
# ---------------------------------------------------------------------------


def test_hazard_overlapping_and_mixed_width_chunk_ranges(tmp_path: Path) -> None:
    res = published_wend.run_workflow(tmp_path / "pub", release=REL, chunk_kinds="bmb", group_size=2)
    main_root = res["main_root"]
    target = main_root / "compact" / "out" / "labels" / "en"
    # Inject overlapping 5-digit range, legacy 4-digit range, and inverted range.
    (target / "chunks-00001-00002.parquet").touch()
    (target / "chunks-0000-0001.parquet").touch()
    (target / "chunks-00005-00002.parquet").touch()

    vb = baseline.validate_set(main_root)
    vp = published_wend.validate_set(main_root)
    assert vb["overlaps"]
    assert vb["width_mismatch"]
    assert any("chunks-00005-00002.parquet" in s for s in vb["stray"])

    assert vp["overlaps"]
    assert vp["width_mismatch"]
    assert any("chunks-00005-00002.parquet" in s for s in vp["inverted"])

    # Honest negative result: relate_runs reports disjoint for distinct range filenames
    # and unknown between 5-digit and 4-digit templates.
    static = published_wend.check_static_disjointness()
    assert static["compact_different_first"] == "never"
    assert static["compact_5digit_vs_4digit"] == "unknown"


def test_hazard_stale_routed_and_tmp_files_caught_by_successor(tmp_path: Path) -> None:
    # Simulate an interrupted prior attempt leaving a stale routed claims file
    # when a rerun of chunk 0 produces kind='x' (claims JSON fallback, no claims.parquet).
    history = History()
    main_root = tmp_path / "releases" / REL
    stale_claims = main_root / "data" / "routed" / "claims" / "chunk_0.parquet"
    stale_claims.parent.mkdir(parents=True, exist_ok=True)
    stale_claims.write_bytes(b"stale")
    stale_tmp = main_root / "data" / "routed" / "chunk_0.tmp"
    stale_tmp.write_bytes(b"partial")

    # Body intentionally does NOT unlink stale_tmp -> exit check refuses to seal.
    with pytest.raises(Exception):
        with successor_wend.write_runs.enter(work=tmp_path, release=REL, chunk=0, history=history) as run:
            fixtures.execute_write_chunk(
                0,
                fixtures.make_chunk_entities(0, "x"),
                main_root,
                tmp_path / "releases" / f"{REL}-scholar",
            )
            run.at(successor_wend.LAYOUT["main"].part)
            # Re-create leftover .tmp as an interrupted worker would
            stale_tmp.write_bytes(b"partial")


def test_hazard_unlisted_stale_partition_on_rerun(tmp_path: Path) -> None:
    history = History()
    work = tmp_path
    main_root = work / "releases" / REL
    scholar_root = work / "releases" / f"{REL}-scholar"
    # Pre-seed an unexpected stale file in routed/labels/chunk_0.json
    ents = fixtures.make_chunk_entities(0, "b")
    stale_json = main_root / "data" / "routed" / "labels" / "chunk_0.json"
    with pytest.raises(Exception):
        with successor_wend.write_runs.enter(work=work, release=REL, chunk=0, history=history) as run:
            meta = fixtures.execute_write_chunk(0, ents, main_root, scholar_root)
            for s in ("main", "scholar"):
                run.at(successor_wend.LAYOUT[s].part)
                for tbl, e in meta[s]["tables"]:
                    run.at(successor_wend.LAYOUT[s].tables, table=tbl, ext=e)
            # Simulate a stale leftover from an earlier JSON fallback attempt
            stale_json.write_text("[]", encoding="utf-8")


def test_hazard_cross_set_claims_labels_gate(tmp_path: Path) -> None:
    # 1. Baseline gate blocks when scholar labels are not marked done.
    res = baseline.run_workflow(tmp_path / "base", release=REL, chunk_kinds="b", build_claims_labels=False)
    scholar_ledger = res["scholar_root"] / "state" / "sort.jsonl"
    scholar_ledger.unlink()
    assert baseline.check_claims_labels_gate(res["main_root"], res["scholar_root"]) is False
    assert baseline.check_claims_labels_gate(res["main_root"], res["main_root"]) is True

    # 2. Published wend EffectGraph orders claims_labels strictly after BOTH label sorts.
    graph = published_wend.plan_cross_set(tmp_path / "pub", REL)
    order = graph.order()
    assert order.index("claims_labels") > order.index("sort_labels_main")
    assert order.index("claims_labels") > order.index("sort_labels_scholar")
    deps = graph.dependencies()
    assert deps["claims_labels"] == {"sort_labels_main", "sort_labels_scholar"}

    # 3. Successor History.gather refuses claims_labels before scholar sort_labels finishes.
    succ_root = tmp_path / "succ"
    history = History()
    wr = successor_wend._run_write(history, succ_root, REL, 0, fixtures.make_chunk_entities(0, "b"))
    successor_wend._run_move(history, succ_root, REL, 0, wr[0], wr[1], {"main": 0, "scholar": 0})
    for s in ("main", "scholar"):
        successor_wend._run_partition(history, succ_root, REL, s, 0, wr[1][s])
        # Produce compact labels directly for main only so sort_labels_main can run
        fixtures.execute_compact_group(succ_root / "releases" / fixtures.set_dir_name(REL, s), "labels", 0, 0, 0)
    successor_wend._run_sort_labels(history, succ_root, REL, "main")
    # scholar sort_labels has NOT been entered yet -> gather refuses!
    with pytest.raises(UnsettledError, match="not entered"):
        successor_wend._run_claims_labels(history, succ_root, REL, require_gather=True)


def test_hazard_release_scholar_suffix_collision() -> None:
    """Static analysis catches that release='20260928-scholar' (main) collides
    with release='20260928' (scholar) when release is an unconstrained str."""
    static = successor_wend.plan_static()
    assert "main_part, scholar_part" in static["write_crossings_bare"]["links"]
    assert "main_tables, scholar_tables" in static["write_crossings_bare"]["links"]


def test_hazard_malformed_names_and_domain_mismatches(tmp_path: Path) -> None:
    res = published_wend.run_workflow(tmp_path / "pub", release=REL, chunk_kinds="b")
    main_root = res["main_root"]

    bad_paths = [
        main_root / "data" / "chunk_01.parquet",               # wrong padding
        main_root / "data" / "chunk_abc.parquet",              # non-numeric chunk
        main_root / "partitions" / "labels" / "enwiki" / "chunk_0.parquet",  # site in language table
        main_root / "partitions" / "claims" / "en" / "chunk_0.parquet",      # language in unsplit table
        main_root / "partitions" / "labels" / "ZZ" / "chunk_0.parquet",      # unknown language code
        main_root / "quarantine" / "chunk_00.parquet",         # wrong padding
    ]
    for p in bad_paths:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.touch()

    vb = baseline.validate_set(main_root)
    vp = published_wend.validate_set(main_root)

    # Baseline catches all 6 as stray files.
    assert len(vb["stray"]) == 6
    # Published wend catches the 2 bad data/ filenames plus collapses stray dirs
    # (partitions/labels/ZZ and quarantine, reproducing EVIDENCE.md gap #5;
    # data/routed is also empty after _move_part).
    assert "data/chunk_01.parquet" in vp["stray"]
    assert "data/chunk_abc.parquet" in vp["stray"]
    assert "partitions/labels/ZZ" in vp["stray"]
    assert "quarantine" in vp["stray"]
    # The 2 cross-domain files are caught via our explicit VALID_KEYS helper.
    assert len(vp["bad_domain"]) == 2


def test_hazard_partial_rerun_missing_audit_and_interrupted_move(tmp_path: Path) -> None:
    res = published_wend.run_workflow(tmp_path / "pub", release=REL, chunk_kinds="bmb")
    main_root = res["main_root"]
    (main_root / "audit" / "labels" / "chunk_1.parquet").unlink()

    assert "labels/chunk_1" in baseline.validate_set(main_root)["missing_audits"]
    assert "labels/chunk_1" in published_wend.validate_set(main_root)["missing_audits"]

    # Interrupted move retry in successor_wend: move files first, fail before sealing,
    # then retry keeping already-moved files -> receipt records Retained!
    work = tmp_path / "retry"
    history = History()
    entities = fixtures.make_chunk_entities(0, "m")
    written, meta = successor_wend._run_write(history, work, REL, 0, entities)
    set_root = work / "releases" / REL
    with pytest.raises(RuntimeError, match="crash after move"):
        with successor_wend.move_runs.enter(work=work, release=REL, chunk=0, history=history) as run:
            for o in written.all(successor_wend.LAYOUT["main"].tables):
                b = {"table": o.bindings["table"], "ext": o.bindings["ext"]}
                run.at(successor_wend.LAYOUT["main"].taken_tables, **b)
                run.at(successor_wend.LAYOUT["main"].placed_tables, **b, main_number=0)
            run.at(successor_wend.LAYOUT["main"].taken)
            run.at(successor_wend.LAYOUT["main"].placed, main_number=0)
            fixtures.execute_move_part(set_root, 0, 0, meta["main"])
            raise RuntimeError("crash after move")

    # Wait past sub-second 20 ms tick so retention sees an older ctime deterministically.
    time.sleep(0.05)
    # Retry detects prior aborted move, calls run.keep() on already-moved files, seals!
    mr = successor_wend._run_move(history, work, REL, 0, written, meta, {"main": 0, "scholar": 0})
    placed = mr.named(successor_wend.LAYOUT["main"].placed)
    assert len(placed) == 1
    assert isinstance(placed[0], Retained)


def test_false_alarm_claims_refs_doubt_and_partial_compact_friction(tmp_path: Path) -> None:
    # 1. Disjoint sealed sibling write creates false-alarm doubts on claims_refs ports.
    h = History()
    w0, _ = successor_wend._run_write(h, tmp_path / "r", REL, 0, fixtures.make_chunk_entities(0, "b"))
    successor_wend._run_write(h, tmp_path / "r", REL, 1, fixtures.make_chunk_entities(1, "b"))
    standing = h.since(w0)
    assert not standing.stands
    assert {d.port for d in standing.doubts} == {"main_refs", "scholar_refs"}
    # Confirm the actual files written on disk are distinct.
    refs_files = sorted((tmp_path / "r" / "releases" / REL / "claims_refs").glob("*.parquet"))
    assert len(refs_files) == 2

    # 2. Partial input port on compaction causes gather() to refuse outputs.
    msg = successor_wend.probe_gather_after_partial_compact(tmp_path / "c", REL)
    assert "UnsettledError" in msg
    assert "src" in msg


# ---------------------------------------------------------------------------
# 4. Published wend 0.6.1 & data-steps-model API gaps
# ---------------------------------------------------------------------------


def test_verified_api_gaps(tmp_path: Path) -> None:
    # Gap 1 (0.6.1): Step.check() fails on open outputs.
    assert "MissingBindingError" in published_wend.open_output_gap_probe(tmp_path)

    # Gap 2 (0.6.1): PathUnion rejected inside Tree entries (File/Dir).
    first, last = Param("first", type=int), Param("last", type=int)
    p = P("compact") / T(t"chunks-{first:05d}-{last:05d}.parquet")
    p4 = P("compact") / T(t"chunks-{first:04d}-{last:04d}.parquet")
    with pytest.raises(TypeError, match="PathUnion"):
        File(U(p, p4), many=True)
    # Outside Tree, U(p, p4) works for matching both widths.
    both = U(p, p4)
    assert both.match("compact/chunks-00000-00002.parquet") is not None
    assert both.match("compact/chunks-0000-0002.parquet") is not None

    # Gap 3 (successor): HeadParam inside Runs(key=[...]) warns AND disables owns().
    work = Param("work")
    chunk = Param("chunk", type=int)
    tbl = Segment("table", choices=("claims", "labels"))
    expr = (P(work) / tbl / T(t"chunk_{chunk:d}.parquet")).ensures(File, Exists)
    with pytest.warns(WendWarning, match="HeadParam|owns"):
        r_bad = Runs(Step(t=expr), key=["work", "chunk"], open=["table"])
    r_ok = Runs(Step(t=expr), key=["chunk"], open=["table"])
    assert r_bad.owns("t") is False
    assert r_ok.owns("t") is True

    # Confirm manifest.jsonl parsed identically across snapshots
    baseline.run_workflow(tmp_path / "m", release=REL, chunk_kinds="bm")
    snap = fixtures.snapshot_tree(tmp_path / "m")
    data_manifest_key = f"releases/{REL}/data/manifest.jsonl"
    entries = snap.manifests[data_manifest_key]
    assert [e["chunk"] for e in entries] == [0, 1]
    assert json.loads(json.dumps(entries)) == entries


def test_m2_tree_lenses_and_inspect_stray(tmp_path: Path) -> None:
    res = published_wend.run_workflow(tmp_path / "pub", release=REL, chunk_kinds="b")
    main_root = res["main_root"]
    new_root = tmp_path / "archived" / REL
    lenses = published_wend.rebase_lenses(main_root, new_root)
    assert "partition" in lenses and "compact_file" in lenses
    sample = next(published_wend.WikidataSet(main_root).partition.glob())
    moved = lenses["partition"].forward(sample.path)
    assert str(moved).startswith(str(new_root))
    assert str(lenses["partition"].backward(moved)) == str(sample.path)

    # Inject nested invalid files inside stray directories.
    bad_lang = main_root / "partitions" / "labels" / "ZZ" / "chunk_0.parquet"
    bad_q = main_root / "quarantine" / "chunk_00.parquet"
    bad_lang.parent.mkdir(parents=True, exist_ok=True)
    bad_lang.touch()
    bad_q.parent.mkdir(parents=True, exist_ok=True)
    bad_q.touch()

    v_default = published_wend.validate_set(main_root)
    assert "partitions/labels/ZZ" in v_default["stray"]
    assert "quarantine" in v_default["stray"]

    v_deep = published_wend.validate_set(main_root, inspect_stray=True)
    # Valid basename inside stray dir is surfaced as `misfiled` with expr/bindings;
    # malformed basename (`chunk_00.parquet`, wrong padding) stays under stray dir `quarantine`.
    assert "partitions/labels/ZZ/chunk_0.parquet" in v_deep["misfiled"]
    assert "quarantine" in v_deep["stray"]


def test_m2_since_ports_by_port_and_scoped_manifest_r7(tmp_path: Path) -> None:
    # 1. History.since(ports=...) scopes out unrelated claims_refs doubts; Doubt.by_port exists.
    h = History()
    w0, _ = successor_wend._run_write(h, tmp_path / "r", REL, 0, fixtures.make_chunk_entities(0, "b"))
    successor_wend._run_write(h, tmp_path / "r", REL, 1, fixtures.make_chunk_entities(1, "b"))
    unscoped = h.since(w0)
    assert not unscoped.stands
    assert {d.by_port for d in unscoped.doubts} == {"main_refs", "scholar_refs"}
    scoped = h.since(w0, ports={"main_part", "main_tables", "scholar_part", "scholar_tables"})
    assert scoped.stands
    assert scoped.doubts == ()

    # 2. Scoped R7: disjoint per-key `placed` passes while shared `manifest` is refused.
    mroot = tmp_path / "manifest"
    chunk = Param("chunk", type=int)
    placed = (P(mroot) / "data" / T(t"chunk_{chunk:d}.parquet")).ensures(File, Exists)
    manifest = (P(mroot) / "data" / "manifest.jsonl").requires(Writable)
    move = Runs(Step(placed=placed, manifest=manifest), key=["chunk"])
    hm = History()
    for c in (0, 1):
        with move.enter(chunk=c, history=hm) as run:
            p = run[placed].path
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(f"c{c}".encode())
            with run[manifest].path.open("a", encoding="utf-8") as f:
                f.write(f"{c}\n")
    of = [{"chunk": 0}, {"chunk": 1}]
    whole_placed = hm.gather(move, placed, of=of)
    assert [o.path.name for o in whole_placed] == ["chunk_0.parquet", "chunk_1.parquet"]
    with pytest.raises(UnsettledError, match="manifest"):
        hm.gather(move, manifest, of=of)


def test_m2_wikidata_traces_jsonl_present_and_valid() -> None:
    path = Path(__file__).resolve().parents[1] / "experiments" / "wikidata_workflow" / "wikidata_traces.jsonl"
    assert path.exists()
    lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(lines) == 6
    ids = set()
    for ln in lines:
        obj = json.loads(ln)
        ids.add(obj["id"])
        assert obj["events"]
        for ev in obj["events"]:
            assert ev["do"] in {"enter", "exit", "since", "gather"}
    assert "wd_shared_manifest_scoped_gather" in ids
    assert "wd_cross_set_claims_labels_gate" in ids
    assert "wd_move_retry_retained" in ids

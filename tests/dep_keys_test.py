"""Tests, counterexamples, real pipelines, independent small-world operational
model, and deterministic mutation suite for ``wend._experimental.dep_keys``.
"""

from __future__ import annotations

import itertools
import json
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

import wend._experimental.dep_keys as dk
from wend import (
    Creatable,
    Exists,
    File,
    Listable,
    MissingBindingError,
    MissingPathError,
    P,
    Param,
    Readable,
    Step,
    T,
)
from wend._experimental.dep_keys import (
    Barrier,
    DepKeyError,
    DuplicateKeyError,
    EmptyFamilyError,
    FamilyAnswer,
    FamilyDecl,
    ForeignKeyError,
    KeySet,
    KeyToken,
    Pack,
    ReconciledBarrier,
    ReconciledPack,
    ReconciliationReport,
    UnreconciledFamilyError,
    all_in_keyset,
    covers,
    disjoint_keys,
    fan_in,
    open_fan_out,
    promote_reconciled,
    purge_safe,
    scan_family,
    stage2_for_each,
)


# ---------------------------------------------------------------------------
# Shared declarations: NYC Taxi & Wikidata shapes
# ---------------------------------------------------------------------------

YM = tuple[int, int]
TE = tuple[str, str]

lake_p = Param("lake")
service_p = Param("service", choices={"green", "yellow"})
file_year_p = Param("file_year", type=int)
file_month_p = Param("file_month", type=int, choices=set(range(1, 13)))
year_p = Param("year", type=int)
month_p = Param("month", type=int, choices=set(range(1, 13)))

RAW_EXPR = (
    P(lake_p)
    / "raw"
    / service_p
    / T(t"{service_p}_tripdata_{file_year_p:04d}-{file_month_p:02d}.parquet")
).requires(File, Exists, Readable)

MONTH_DIR_EXPR = (
    P(lake_p)
    / "trips"
    / T(t"service={service_p}")
    / T(t"year={year_p:04d}")
    / T(t"month={month_p:02d}")
).requires(Listable)

TRIPS_EXPR = (
    P(lake_p)
    / "trips"
    / T(t"service={service_p}")
    / T(t"year={year_p:04d}")
    / T(t"month={month_p:02d}")
    / T(t"from-{file_year_p:04d}-{file_month_p:02d}.parquet")
).requires(Creatable).ensures(File, Exists)

MONTHLY_EXPR = (
    P(lake_p)
    / "monthly"
    / service_p
    / T(t"{year_p:04d}-{month_p:02d}.parquet")
).requires(Creatable).ensures(File, Exists)

SERVICE_TRIPS_ROOT = P(lake_p) / "trips" / T(t"service={service_p}")
SERVICE_MONTHLY_ROOT = P(lake_p) / "monthly" / service_p


def enc_ym(k: YM) -> Mapping[str, Any]:
    return {"year": k[0], "month": k[1]}


def dec_ym(b: Mapping[str, Any]) -> YM:
    return (int(b["year"]), int(b["month"]))


def make_trips_decl() -> FamilyDecl[YM, Any, Any, Any]:
    return FamilyDecl(
        expr=TRIPS_EXPR,
        open_params=("year", "month"),
        encode=enc_ym,
        decode=dec_ym,
        scan_root=SERVICE_TRIPS_ROOT,
        # Other raw files (different file_year/file_month) share month dirs.
        sibling_expr=TRIPS_EXPR,
        allow_empty=True,
        name="taxi.trips",
    )


def make_month_dir_decl() -> FamilyDecl[YM, Any, Any, Any]:
    return FamilyDecl(
        expr=MONTH_DIR_EXPR,
        open_params=("year", "month"),
        encode=enc_ym,
        decode=dec_ym,
        scan_root=SERVICE_TRIPS_ROOT,
        # Files inside month dirs are legitimate children, not strays of the dir family.
        sibling_expr=TRIPS_EXPR,
        allow_empty=True,
        name="taxi.month_dir",
    )


def make_monthly_decl() -> FamilyDecl[YM, Any, Any, Any]:
    return FamilyDecl(
        expr=MONTHLY_EXPR,
        open_params=("year", "month"),
        encode=enc_ym,
        decode=dec_ym,
        scan_root=SERVICE_MONTHLY_ROOT,
        allow_empty=True,
        name="taxi.monthly",
    )


# Wikidata dynamic (table, ext) discovery shape
wd_root = Param("root")
wd_chunk = Param("chunk", type=int)
WD_BUILT = ("claims", "entities")
WD_TERMS = ("labels", "descriptions", "aliases", "links")
WD_TABLES = (*WD_BUILT, *WD_TERMS)
wd_table = Param("table", choices=set(WD_TABLES))
wd_ext = Param("ext", choices={"parquet", "json"})
wd_set = Param("set_name", choices={"main", "scholar"})

WD_ROUTED_EXPR = (
    P(wd_root)
    / wd_set
    / "routed"
    / wd_table
    / T(t"chunk_{wd_chunk}.{wd_ext}")
).requires(Creatable).ensures(File, Exists)

WD_DATA_EXPR = (
    P(wd_root)
    / wd_set
    / "data"
    / wd_table
    / T(t"chunk_{wd_chunk}.{wd_ext}")
).requires(Creatable).ensures(File, Exists)


def enc_te(k: TE) -> Mapping[str, Any]:
    return {"table": k[0], "ext": k[1]}


def dec_te(b: Mapping[str, Any]) -> TE:
    return (str(b["table"]), str(b["ext"]))


def make_wd_routed_decl() -> FamilyDecl[TE, Any, Any, Any]:
    return FamilyDecl(
        expr=WD_ROUTED_EXPR,
        open_params=("table", "ext"),
        encode=enc_te,
        decode=dec_te,
        scan_root=P(wd_root) / wd_set / "routed",
        allow_empty=True,
        name="wikidata.routed",
    )


def make_wd_data_decl() -> FamilyDecl[TE, Any, Any, Any]:
    return FamilyDecl(
        expr=WD_DATA_EXPR,
        open_params=("table", "ext"),
        encode=enc_te,
        decode=dec_te,
        scan_root=P(wd_root) / wd_set / "data",
        allow_empty=True,
        name="wikidata.data",
    )


def write_rows(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rows), encoding="utf-8")


def read_rows(path: Path) -> list[dict[str, Any]]:
    return json.loads(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# 1. Core API, validation, invariants, and token isolation
# ---------------------------------------------------------------------------


def test_family_decl_validation() -> None:
    with pytest.raises(ValueError, match="non-empty"):
        FamilyDecl(TRIPS_EXPR, (), enc_ym, dec_ym)
    with pytest.raises(ValueError, match="duplicate"):
        FamilyDecl(TRIPS_EXPR, ("year", "year"), enc_ym, dec_ym)
    with pytest.raises(ValueError, match="not parameters"):
        FamilyDecl(TRIPS_EXPR, ("bogus",), enc_ym, dec_ym)

    decl = make_trips_decl()
    with pytest.raises(ValueError, match="cannot be bound"):
        decl.validate_fixed_env(
            {"lake": "/l", "service": "green", "file_year": 2024, "file_month": 1, "year": 2024}
        )
    with pytest.raises(MissingBindingError):
        decl.validate_fixed_env({"lake": "/l", "service": "green"})

    bad_decl = FamilyDecl(TRIPS_EXPR, ("year", "month"), lambda _: {"year": 2024}, dec_ym)
    with pytest.raises(ValueError, match="expected"):
        bad_decl.encode_key((2024, 1))


def test_family_answer_invariants() -> None:
    assert FamilyAnswer("proved", True).status == "proved"
    with pytest.raises(ValueError, match="assumptions"):
        FamilyAnswer("proved", True, assumptions=("closed_world",))
    with pytest.raises(ValueError, match="boolean"):
        FamilyAnswer("proved", None)
    with pytest.raises(ValueError, match="must name"):
        FamilyAnswer("conditional", True)
    with pytest.raises(ValueError, match="witness"):
        FamilyAnswer("witnessed", False)
    with pytest.raises(ValueError, match="value=None"):
        FamilyAnswer("unknown", False)


def test_fan_out_lifecycle_and_token_isolation(tmp_path: Path) -> None:
    decl = make_trips_decl()
    env = {"lake": str(tmp_path), "service": "green", "file_year": 2024, "file_month": 1}
    fan = open_fan_out(decl, env)

    # FanOut exposes no member()/members()/tokens before seal().
    assert not hasattr(fan, "member")
    assert not hasattr(fan, "members")
    assert not hasattr(fan, "tokens")

    chk = fan.emit((2024, 1))
    with pytest.raises(DuplicateKeyError):
        fan.emit((2024, 1))
    write_rows(chk.path, [{"trip": 1}])
    pack_a = fan.seal(reconcile=True)
    assert isinstance(pack_a, ReconciledPack)
    assert fan.is_sealed
    with pytest.raises(DepKeyError, match="already sealed"):
        fan.emit((2024, 2))
    with pytest.raises(DepKeyError, match="already sealed"):
        fan.seal()

    # Second pack from the same FamilyDecl.
    env_b = {"lake": str(tmp_path), "service": "green", "file_year": 2024, "file_month": 2}
    fan_b = open_fan_out(decl, env_b)
    chk_b = fan_b.emit((2024, 2))
    write_rows(chk_b.path, [{"trip": 2}])
    pack_b = fan_b.seal(reconcile=True)

    tok_a = pack_a.tokens[0]
    tok_b = pack_b.tokens[0]
    assert pack_a.member(tok_a).path == chk.path
    # Cross-instance token swap rejected at runtime (static limit documented in .pyi).
    with pytest.raises(ForeignKeyError):
        pack_a.member(tok_b)
    with pytest.raises(ForeignKeyError):
        pack_b.member(tok_a)
    # Raw key rejected at runtime as well.
    with pytest.raises(ForeignKeyError):
        pack_a.member((2024, 1))  # type: ignore[arg-type]
    # KeyToken is immutable.
    with pytest.raises(AttributeError):
        tok_a.key = (2099, 1)  # type: ignore[misc]

    # Barrier mints its own token scope.
    barrier = fan_in([pack_a, pack_b])
    assert isinstance(barrier, ReconciledBarrier)
    btok = barrier.tokens[0]
    with pytest.raises(ForeignKeyError):
        pack_a.member(btok)
    with pytest.raises(ForeignKeyError):
        barrier.sources_of(tok_a)
    assert barrier.sources_of(btok) == (pack_a.keyset.pack_id,)


def test_allow_empty_false_and_promote_reconciled(tmp_path: Path) -> None:
    non_empty = FamilyDecl(
        expr=TRIPS_EXPR,
        open_params=("year", "month"),
        encode=enc_ym,
        decode=dec_ym,
        scan_root=SERVICE_TRIPS_ROOT,
        allow_empty=False,
    )
    env = {"lake": str(tmp_path), "service": "green", "file_year": 2024, "file_month": 1}
    fan = open_fan_out(non_empty, env)
    with pytest.raises(EmptyFamilyError):
        fan.seal()

    # Reported pack promoted cleanly, and rejected when dirty.
    decl = make_trips_decl()
    fan2 = open_fan_out(decl, env)
    c = fan2.emit((2024, 1))
    write_rows(c.path, [{"trip": 1}])
    reported = fan2.seal(reconcile=False)
    assert reported.keyset.coverage == "reported"
    with pytest.raises(UnreconciledFamilyError):
        reported.require_reconciled()
    promoted = promote_reconciled(reported)
    assert isinstance(promoted, ReconciledPack)
    assert promoted.keyset.coverage == "reconciled"

    # Add unlisted file -> promote_reconciled rejects.
    extra = decl.render_key(env, (2024, 2))
    write_rows(extra, [{"trip": 99}])
    with pytest.raises(UnreconciledFamilyError) as exc_info:
        promote_reconciled(reported)
    assert [(k, p) for k, p in exc_info.value.report.unlisted] == [((2024, 2), extra)]


def test_four_answer_queries_and_scan_family(tmp_path: Path) -> None:
    decl = make_trips_decl()
    env = {"lake": str(tmp_path), "service": "green", "file_year": 2024, "file_month": 1}
    fan_rep = open_fan_out(decl, env)
    c = fan_rep.emit((2024, 1))
    write_rows(c.path, [{"id": 1}])
    p_rep = fan_rep.seal(reconcile=False)
    p_rec = promote_reconciled(p_rep)

    # covers
    assert covers(p_rep, (2024, 1)).status == "witnessed"
    assert covers(p_rep, (2024, 1)).value is True
    assert covers(p_rep, (2024, 9)).status == "unknown"
    assert covers(p_rep, (2024, 9)).value is None
    cov_rec = covers(p_rec, (2024, 9))
    assert cov_rec.status == "conditional"
    assert cov_rec.value is False
    assert "closed_world" in cov_rec.assumptions

    # scan_family is explicitly "scanned", never "reconciled".
    ks_scan = scan_family(decl, env)
    assert ks_scan.coverage == "scanned"
    assert covers(ks_scan, (2024, 9)).status == "conditional"
    assert "point_in_time_snapshot" in covers(ks_scan, (2024, 9)).assumptions

    # disjoint_keys
    env2 = {"lake": str(tmp_path), "service": "green", "file_year": 2024, "file_month": 2}
    fan2 = open_fan_out(decl, env2)
    c2 = fan2.emit((2024, 2))
    write_rows(c2.path, [{"id": 2}])
    p_rec2 = fan2.seal(reconcile=True)

    d_clean = disjoint_keys(p_rec, p_rec2)
    assert d_clean.status == "conditional" and d_clean.value is True
    assert disjoint_keys(p_rep, p_rec2).status == "unknown"
    d_hit = disjoint_keys(p_rec, p_rec)
    assert d_hit.status == "witnessed" and d_hit.value is False
    assert d_hit.witness == {"shared_key": (2024, 1)}

    # all_in_keyset (pure finite witness inclusion)
    assert all_in_keyset(p_rec, [(2024, 1)]).status == "proved"
    assert all_in_keyset(p_rec, [(2024, 1), (2024, 2)]).status == "witnessed"
    assert all_in_keyset(p_rec, [(2024, 1), (2024, 2)]).value is False

    # fan_in require_reconciled
    with pytest.raises(UnreconciledFamilyError):
        fan_in([p_rep, p_rec2], require_reconciled=True)
    mixed = fan_in([p_rep, p_rec2])
    assert mixed.keyset.coverage == "reported"
    assert not isinstance(mixed, ReconciledBarrier)

    # purge_safe
    b1 = fan_in([p_rec])
    assert purge_safe(b1, p_rec).status == "conditional"
    assert purge_safe(b1, p_rec).value is True
    assert purge_safe(b1, p_rep).status == "unknown"
    assert purge_safe(b1, p_rec2).status == "witnessed"
    assert purge_safe(b1, p_rec2).value is False


# ---------------------------------------------------------------------------
# 2. Real Pipeline 1: NYC Taxi dynamic partition -> compact -> purge
# ---------------------------------------------------------------------------


def _run_taxi_pipeline(root: Path) -> tuple[Barrier[YM], Pack[YM, Any, Any], dict[YM, int]]:
    trips_decl = make_trips_decl()
    monthly_decl = make_monthly_decl()
    service = "green"

    # Raw files including cross-month spills and an empty raw file (2024-04).
    raw_inputs: dict[YM, list[dict[str, Any]]] = {
        (2024, 1): [
            {"pickup_ym": [2023, 12], "id": 1},  # spill to month with NO raw file!
            {"pickup_ym": [2024, 1], "id": 2},
            {"pickup_ym": [2024, 1], "id": 3},
        ],
        (2024, 2): [
            {"pickup_ym": [2024, 1], "id": 4},  # spill to 2024-01
            {"pickup_ym": [2024, 2], "id": 5},
        ],
        (2024, 3): [
            {"pickup_ym": [2024, 2], "id": 6},  # spill to 2024-02
            {"pickup_ym": [2024, 3], "id": 7},
        ],
        (2024, 4): [],  # empty raw file -> empty pack!
    }
    raw_paths: dict[YM, Path] = {}
    for (fy, fm), rows in raw_inputs.items():
        p = RAW_EXPR.resolve(lake=root, service=service, file_year=fy, file_month=fm)
        write_rows(p, rows)
        raw_paths[(fy, fm)] = p

    # Stage 1: partition (dynamic fan-out)
    stage1_packs: list[ReconciledPack[YM, Any, Any]] = []
    for (fy, fm), rows in raw_inputs.items():
        env = {"lake": root, "service": service, "file_year": fy, "file_month": fm}
        fan = open_fan_out(trips_decl, env, context=Step(src=RAW_EXPR))
        grouped: dict[YM, list[dict[str, Any]]] = {}
        for r in rows:
            ym = (r["pickup_ym"][0], r["pickup_ym"][1])
            grouped.setdefault(ym, []).append(r)
        for ym, part_rows in sorted(grouped.items()):
            chk = fan.emit(ym)
            write_rows(chk.path, part_rows)
        stage1_packs.append(fan.seal(reconcile=True))

    # Dynamic fan-in barrier across all Stage-1 packs.
    barrier = fan_in(stage1_packs, require_reconciled=True, name="taxi.green")
    assert isinstance(barrier, ReconciledBarrier)
    assert len(barrier.empty_packs) == 1  # 2024-04 contributed nothing cleanly
    assert barrier.keyset.keys == {(2023, 12), (2024, 1), (2024, 2), (2024, 3)}
    # Month 2024-01 received rows from TWO raw files (2024-01 and 2024-02).
    tok_jan = next(tok for tok in barrier if tok.key == (2024, 1))
    assert len(barrier.sources_of(tok_jan)) == 2

    # Stage 2: compact strictly over discovered tokens (never touches empty 2024-04 or 2024-05).
    compacted_counts: dict[YM, int] = {}

    def compact_body(tok: KeyToken[YM], chk: Any) -> None:
        y, m = tok.key
        mdir = MONTH_DIR_EXPR.check(lake=root, service=service, year=y, month=m)
        parts = sorted(mdir.glob("from-*.parquet"))
        all_rows: list[dict[str, Any]] = []
        for part in parts:
            all_rows.extend(read_rows(part))
        write_rows(chk.path, all_rows)
        compacted_counts[tok.key] = len(all_rows)

    monthly_pack = stage2_for_each(
        barrier,
        monthly_decl,
        {"lake": root, "service": service},
        compact_body,
        reconcile=True,
        verify_decl=make_month_dir_decl(),
        verify_env={"lake": root, "service": service},
    )

    # Stage 3: purge only when purge_safe returns conditional True.
    safe = purge_safe(barrier, monthly_pack)
    assert safe.status == "conditional" and safe.value is True
    assert "no_inter_stage_writer" in safe.assumptions
    for p in raw_paths.values():
        p.unlink()
    assert not any(p.exists() for p in raw_paths.values())

    return barrier, monthly_pack, compacted_counts


def test_nyc_taxi_full_dynamic_pipeline(tmp_path: Path) -> None:
    barrier, monthly_pack, counts = _run_taxi_pipeline(tmp_path)
    assert counts == {
        (2023, 12): 1,  # spilled month with no raw file preserved!
        (2024, 1): 3,   # 2 from Jan + 1 spilled from Feb
        (2024, 2): 2,   # 1 from Feb + 1 spilled from Mar
        (2024, 3): 1,   # 1 from Mar
    }
    assert sum(counts.values()) == 7
    assert monthly_pack.keyset.keys == barrier.keyset.keys
    assert monthly_pack.keyset.coverage == "reconciled"


# ---------------------------------------------------------------------------
# 3. Real Pipeline 2: Wikidata dynamic (table, ext) discovery + JSON fallback
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "case,expected_sets",
    [
        ("main_only", {"main": {("claims", "parquet"), ("labels", "json"), ("labels", "parquet")}}),
        ("scholar_only", {"scholar": {("entities", "parquet"), ("aliases", "json"), ("aliases", "parquet")}}),
        (
            "both_with_json_fallback",
            {
                "main": {("claims", "parquet"), ("descriptions", "json")},  # terms_bytes == 0 -> json only!
                "scholar": {("entities", "parquet"), ("links", "json"), ("links", "parquet")},
            },
        ),
    ],
)
def test_wikidata_dynamic_table_ext_discovery(
    tmp_path: Path, case: str, expected_sets: dict[str, set[TE]]
) -> None:
    routed_decl = make_wd_routed_decl()
    data_decl = make_wd_data_decl()
    chunk = 7

    for set_name in ("main", "scholar"):
        env = {"root": str(tmp_path), "set_name": set_name, "chunk": chunk}
        fan = open_fan_out(routed_decl, env)
        for te in sorted(expected_sets.get(set_name, set())):
            chk = fan.emit(te)
            write_rows(chk.path, [{"case": case, "set": set_name, "te": list(te)}])
        rpack = fan.seal(reconcile=True)
        barrier = fan_in([rpack], require_reconciled=True)

        def move_to_data(
            tok: KeyToken[TE], chk: Any, _rpack: ReconciledPack[TE, Any, Any] = rpack
        ) -> None:
            # Find source path from the routed snapshot matching tok.key.
            src = _rpack.keyset.snapshot_paths[tok.key]
            chk.path.parent.mkdir(parents=True, exist_ok=True)
            src.rename(chk.path)

        dpack = stage2_for_each(barrier, data_decl, env, move_to_data, reconcile=True)
        assert dpack.keyset.keys == expected_sets.get(set_name, set())
        assert dpack.keyset.coverage == "reconciled"


# ---------------------------------------------------------------------------
# 4. Executable Counterexamples (5 required + 1 extra)
# ---------------------------------------------------------------------------


def test_ce1_spilled_month_missed(tmp_path: Path) -> None:
    decl = make_trips_decl()
    env = {"lake": str(tmp_path), "service": "green", "file_year": 2024, "file_month": 1}

    # Write BOTH 2024-01 and spilled 2023-12, but emit only 2024-01.
    spilled_path = decl.render_key(env, (2023, 12))
    write_rows(spilled_path, [{"trip": "spilled"}])

    # Failed route: reported-only seal silently misses spilled month.
    fan_weak = open_fan_out(decl, env)
    c = fan_weak.emit((2024, 1))
    write_rows(c.path, [{"trip": "jan"}])
    weak_pack = fan_weak.seal(reconcile=False)
    assert (2023, 12) not in weak_pack.keyset
    # Honest epistemic tag: covers() refuses to claim False unconditionally.
    assert covers(weak_pack, (2023, 12)).status == "unknown"

    # Fixed: reconcile=True catches the missed spilled month.
    fan_strict = open_fan_out(decl, env)
    c2 = fan_strict.emit((2024, 1))
    write_rows(c2.path, [{"trip": "jan"}])
    with pytest.raises(UnreconciledFamilyError) as exc_info:
        fan_strict.seal(reconcile=True)
    assert exc_info.value.report.unlisted == (((2023, 12), spilled_path),)


def test_ce2_empty_month_fails_static_listable(tmp_path: Path) -> None:
    decl = make_trips_decl()
    env = {"lake": str(tmp_path), "service": "green", "file_year": 2024, "file_month": 1}
    fan = open_fan_out(decl, env)
    c = fan.emit((2024, 1))
    write_rows(c.path, [{"trip": 1}])
    pack = fan.seal(reconcile=True)
    barrier = fan_in([pack], require_reconciled=True)

    # Static enumeration hits empty month 2024-05 -> MissingPathError on Listable.
    with pytest.raises(MissingPathError):
        MONTH_DIR_EXPR.check(lake=tmp_path, service="green", year=2024, month=5)

    # Dynamic barrier skips empty month 2024-05 cleanly.
    seen: list[YM] = []
    stage2_for_each(
        barrier,
        make_monthly_decl(),
        {"lake": tmp_path, "service": "green"},
        lambda tok, chk: (seen.append(tok.key), write_rows(chk.path, [])),
        reconcile=True,
    )
    assert seen == [(2024, 1)]


def test_ce3_external_writer_between_stages(tmp_path: Path) -> None:
    decl = make_trips_decl()
    env = {"lake": str(tmp_path), "service": "green", "file_year": 2024, "file_month": 1}
    fan = open_fan_out(decl, env)
    c = fan.emit((2024, 1))
    write_rows(c.path, [{"trip": 1}])
    pack = fan.seal(reconcile=True)
    barrier = fan_in([pack], require_reconciled=True)

    # External writer adds a new partition directory AFTER Stage-1 seal.
    ext_file = (
        tmp_path
        / "trips"
        / "service=green"
        / "year=2024"
        / "month=09"
        / "from-external.parquet"
    )
    write_rows(ext_file, [{"trip": "external"}])

    # Barrier recheck catches the external writer drift.
    with pytest.raises(UnreconciledFamilyError) as exc_info:
        stage2_for_each(
            barrier,
            make_monthly_decl(),
            {"lake": tmp_path, "service": "green"},
            lambda tok, chk: write_rows(chk.path, []),
            verify_decl=make_month_dir_decl(),
            verify_env={"lake": tmp_path, "service": "green"},
        )
    assert any(k == (2024, 9) for k, _ in exc_info.value.report.unlisted)


def test_ce4_symlink_aliased_partition_dir(tmp_path: Path) -> None:
    lake_dir = tmp_path / "lake"
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir(parents=True)
    decl = make_trips_decl()
    env = {"lake": str(lake_dir), "service": "green", "file_year": 2024, "file_month": 1}

    # Create real month=01 and internal symlink month=02 -> month=01.
    real_m1 = lake_dir / "trips" / "service=green" / "year=2024" / "month=01"
    real_m1.mkdir(parents=True)
    write_rows(real_m1 / "from-2024-01.parquet", [{"trip": 1}])
    alias_m2 = lake_dir / "trips" / "service=green" / "year=2024" / "month=02"
    os.symlink(real_m1, alias_m2)

    fan = open_fan_out(decl, env)
    fan.emit((2024, 1))
    with pytest.raises(UnreconciledFamilyError) as exc_info:
        fan.seal(reconcile=True)
    assert any(lex == alias_m2 for lex, _ in exc_info.value.report.aliased)

    # Replace symlink with escape symlink month=03 -> outside_dir.
    alias_m2.unlink()
    escape_m3 = lake_dir / "trips" / "service=green" / "year=2024" / "month=03"
    os.symlink(outside_dir, escape_m3)
    fan2 = open_fan_out(decl, env)
    fan2.emit((2024, 1))
    with pytest.raises(UnreconciledFamilyError) as exc_info2:
        fan2.seal(reconcile=True)
    assert any(lex == escape_m3 for lex, _ in exc_info2.value.report.aliased)


def test_ce5_partial_write_fan_out_crash_and_stray_tmp(tmp_path: Path) -> None:
    decl = make_trips_decl()
    env = {"lake": str(tmp_path), "service": "green", "file_year": 2024, "file_month": 1}

    # Partial crash: emit two keys, write only k1, crash before writing k2.
    fan = open_fan_out(decl, env)
    c1 = fan.emit((2024, 1))
    fan.emit((2024, 2))
    write_rows(c1.path, [{"trip": 1}])
    with pytest.raises(MissingPathError):
        fan.seal(reconcile=True)
    # FanOut is permanently spent: cannot re-seal or leak partial Pack.
    assert fan.is_sealed
    with pytest.raises(DepKeyError, match="already sealed"):
        fan.seal()

    # Stray .tmp left behind in month dir.
    tmp_file = c1.path.with_name(c1.path.name + ".tmp")
    tmp_file.write_text("partial", encoding="utf-8")
    fan2 = open_fan_out(decl, env)
    fan2.emit((2024, 1))
    with pytest.raises(UnreconciledFamilyError) as exc_info:
        fan2.seal(reconcile=True)
    assert tmp_file in exc_info.value.report.strays


# ---------------------------------------------------------------------------
# 5. Impossibility / Undecidability demonstrations
# ---------------------------------------------------------------------------


def test_undecidability_identical_declaration_diverging_bodies(tmp_path: Path) -> None:
    """Two bodies sharing the exact same static FamilyDecl produce completely
    different key sets (including empty) depending on input file contents —
    illustrating Rice/Halting undecidability of static emptiness/coverage."""
    decl = make_trips_decl()

    def run_body(body: Callable[[], list[YM]], sub: str) -> frozenset[YM]:
        root = tmp_path / sub
        env = {"lake": str(root), "service": "green", "file_year": 2024, "file_month": 1}
        fan = open_fan_out(decl, env)
        for ym in body():
            chk = fan.emit(ym)
            write_rows(chk.path, [{"ym": list(ym)}])
        return fan.seal(reconcile=True).keyset.keys

    assert run_body(lambda: [], "empty") == frozenset()
    assert run_body(lambda: [(2024, 1)], "jan") == frozenset({(2024, 1)})
    assert run_body(lambda: [(2023, 12)], "dec") == frozenset({(2023, 12)})


# ---------------------------------------------------------------------------
# 6. Independent Small-World Operational Model (zero dep_keys rule calls)
# ---------------------------------------------------------------------------


@dataclass
class WorldModel:
    """Independent ground-truth POSIX-like world tracking real directories,
    files, symlinks, and strays without calling any dep_keys rule."""

    root: Path
    service: str = "green"

    def write_partition(self, fy: int, fm: int, ym: YM) -> Path:
        p = (
            self.root
            / "trips"
            / f"service={self.service}"
            / f"year={ym[0]:04d}"
            / f"month={ym[1]:02d}"
            / f"from-{fy:04d}-{fm:02d}.parquet"
        )
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("ok", encoding="utf-8")
        return p

    def ground_truth_keys(self, fy: int, fm: int) -> set[YM]:
        base = self.root / "trips" / f"service={self.service}"
        if not base.exists():
            return set()
        out: set[YM] = set()
        target_name = f"from-{fy:04d}-{fm:02d}.parquet"
        for dp, _, fns in os.walk(base, followlinks=False):
            if target_name in fns:
                parts = Path(dp).relative_to(base).parts
                if len(parts) == 2 and parts[0].startswith("year=") and parts[1].startswith("month="):
                    out.add((int(parts[0][5:]), int(parts[1][6:])))
        return out

    def inject_stray(self, ym: YM) -> Path:
        p = (
            self.root
            / "trips"
            / f"service={self.service}"
            / f"year={ym[0]:04d}"
            / f"month={ym[1]:02d}"
            / "partial.tmp"
        )
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("tmp", encoding="utf-8")
        return p

    def inject_external(self, ym: YM) -> Path:
        p = (
            self.root
            / "trips"
            / f"service={self.service}"
            / f"year={ym[0]:04d}"
            / f"month={ym[1]:02d}"
            / "from-9999-01.parquet"
        )
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("ext", encoding="utf-8")
        return p

    def inject_symlink(self, src_ym: YM, target_ym: YM) -> Path:
        base = self.root / "trips" / f"service={self.service}"
        tgt = base / f"year={target_ym[0]:04d}" / f"month={target_ym[1]:02d}"
        tgt.mkdir(parents=True, exist_ok=True)
        link = base / f"year={src_ym[0]:04d}" / f"month={src_ym[1]:02d}"
        link.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(tgt, link)
        return link


def test_independent_small_world_model(tmp_path: Path) -> None:
    decl = make_trips_decl()
    dir_decl = make_month_dir_decl()
    all_keys: tuple[YM, ...] = ((2023, 12), (2024, 1), (2024, 2))
    subsets = [
        combo
        for r in range(len(all_keys) + 1)
        for combo in itertools.combinations(all_keys, r)
    ]

    # A. All assumptions hold: 0% missed keys, 0% false claims across all subsets.
    clean_false_claims = 0
    for idx, combo in enumerate(subsets):
        w = WorldModel(tmp_path / f"clean_{idx}")
        env = {"lake": str(w.root), "service": "green", "file_year": 2024, "file_month": 1}
        fan = open_fan_out(decl, env)
        for ym in combo:
            fan.emit(ym)
            w.write_partition(2024, 1, ym)
        pack = fan.seal(reconcile=True)
        if pack.keyset.keys != w.ground_truth_keys(2024, 1):
            clean_false_claims += 1
        for probe in all_keys:
            ans = covers(pack, probe)
            actual = probe in w.ground_truth_keys(2024, 1)
            if ans.value != actual:
                clean_false_claims += 1
            if actual and ans.status != "witnessed":
                clean_false_claims += 1
            if not actual and ans.status != "conditional":
                clean_false_claims += 1
    assert clean_false_claims == 0

    # B. Drop each assumption individually and verify detection rate = 100%
    #    with reconcile=True / verify_decl (vs missed under weak reported-only).
    faults = ("missed_emit", "stray_tmp", "external_writer", "symlink_alias", "partial_crash")
    stats: dict[str, tuple[int, int]] = {}
    for fault in faults:
        caught_strict = 0
        missed_weak = 0
        n_trials = 4
        for t in range(n_trials):
            w = WorldModel(tmp_path / f"{fault}_{t}")
            env = {"lake": str(w.root), "service": "green", "file_year": 2024, "file_month": 1}
            fan = open_fan_out(decl, env)
            emitted: list[YM] = [(2024, 1)]
            for ym in emitted:
                fan.emit(ym)
                if fault != "partial_crash":
                    w.write_partition(2024, 1, ym)

            if fault == "missed_emit":
                w.write_partition(2024, 1, (2023, 12))
                try:
                    fan.seal(reconcile=True)
                except UnreconciledFamilyError:
                    caught_strict += 1
                # Compare weak reported-only mode on a fresh dir
                w2 = WorldModel(tmp_path / f"{fault}_w_{t}")
                env2 = {"lake": str(w2.root), "service": "green", "file_year": 2024, "file_month": 1}
                fan2 = open_fan_out(decl, env2)
                fan2.emit((2024, 1))
                w2.write_partition(2024, 1, (2024, 1))
                w2.write_partition(2024, 1, (2023, 12))
                weak = fan2.seal(reconcile=False)
                if weak.keyset.keys != w2.ground_truth_keys(2024, 1):
                    missed_weak += 1

            elif fault == "stray_tmp":
                w.inject_stray((2024, 1))
                try:
                    fan.seal(reconcile=True)
                except UnreconciledFamilyError:
                    caught_strict += 1

            elif fault == "external_writer":
                pack = fan.seal(reconcile=True)
                barrier = fan_in([pack], require_reconciled=True)
                w.inject_external((2024, 2))
                try:
                    barrier.assert_fresh(dir_decl, {"lake": str(w.root), "service": "green"})
                except UnreconciledFamilyError:
                    caught_strict += 1

            elif fault == "symlink_alias":
                w.inject_symlink((2024, 2), (2024, 1))
                try:
                    fan.seal(reconcile=True)
                except UnreconciledFamilyError:
                    caught_strict += 1

            elif fault == "partial_crash":
                try:
                    fan.seal(reconcile=True)
                except MissingPathError:
                    caught_strict += 1

        stats[fault] = (caught_strict, n_trials)
        assert caught_strict == n_trials, f"fault {fault} not 100% caught: {caught_strict}/{n_trials}"
        if fault == "missed_emit":
            assert missed_weak == n_trials


# ---------------------------------------------------------------------------
# 7. Deterministic Mutation Suite (14 mutants, 100% kill rate)
# ---------------------------------------------------------------------------


def _make_mutants() -> list[tuple[str, Callable[[], Callable[[], None]]]]:
    """Return (name, apply_fn) pairs where apply_fn patches dep_keys and returns
    a restore callable."""
    mutants: list[tuple[str, Callable[[], Callable[[], None]]]] = []

    def patch_attr(obj: Any, attr: str, fake: Any) -> Callable[[], Callable[[], None]]:
        def apply() -> Callable[[], None]:
            orig = getattr(obj, attr)
            setattr(obj, attr, fake)
            return lambda: setattr(obj, attr, orig)

        return apply

    orig_reconcile = dk._reconcile_against_disk
    orig_check_aliases = dk._check_local_aliases_and_strays
    orig_seal = dk.FanOut.seal
    orig_emit = dk.FanOut.emit
    orig_covers = dk.covers
    orig_purge = dk.purge_safe
    orig_fan_in = dk.fan_in
    orig_s2 = dk.stage2_for_each

    # M01: skip unlisted detection
    def m01_reconcile(decl: Any, env: Any, rep: Any, *, fs: Any = None) -> Any:
        r = orig_reconcile(decl, env, rep, fs=fs)
        return ReconciliationReport(r.reported, r.scanned, (), r.missing_on_disk, r.strays, r.aliased)

    mutants.append(("M01_skip_unlisted", patch_attr(dk, "_reconcile_against_disk", m01_reconcile)))

    # M02: skip missing_on_disk detection
    def m02_reconcile(decl: Any, env: Any, rep: Any, *, fs: Any = None) -> Any:
        r = orig_reconcile(decl, env, rep, fs=fs)
        return ReconciliationReport(r.reported, r.scanned, r.unlisted, (), r.strays, r.aliased)

    mutants.append(("M02_skip_missing", patch_attr(dk, "_reconcile_against_disk", m02_reconcile)))

    # M03: skip strays detection
    def m03_aliases(b: Any, sr: Any, se: Any, mp: Any) -> Any:
        _, aliased = orig_check_aliases(b, sr, se, mp)
        return (), aliased

    mutants.append(("M03_skip_strays", patch_attr(dk, "_check_local_aliases_and_strays", m03_aliases)))

    # M04: skip symlink alias detection
    def m04_aliases(b: Any, sr: Any, se: Any, mp: Any) -> Any:
        strays, _ = orig_check_aliases(b, sr, se, mp)
        return strays, ()

    mutants.append(("M04_skip_symlinks", patch_attr(dk, "_check_local_aliases_and_strays", m04_aliases)))

    # M05: allow FanOut to remain unsealed after failure
    def m05_seal(self: Any, *, reconcile: bool = False) -> Any:
        try:
            return orig_seal(self, reconcile=reconcile)
        except BaseException:
            self._sealed = False
            raise

    mutants.append(("M05_leak_partial_seal", patch_attr(dk.FanOut, "seal", m05_seal)))

    # M06: skip confirmed() check on seal
    def m06_seal(self: Any, *, reconcile: bool = False) -> Any:
        self._sealed = True
        ks = KeySet(
            frozenset(self._ordered),
            tuple(self._ordered),
            "reconciled" if reconcile else "reported",
            ("closed_world",) if reconcile else ("reported_only",),
            "fake",
            self.decl.name,
            dict(self._emitted),
        )
        return Pack(ks, self.decl, self.fixed_env, {}, self.context_evidence)

    mutants.append(("M06_skip_confirm_on_seal", patch_attr(dk.FanOut, "seal", m06_seal)))

    # M07: allow foreign KeyToken in Pack.member
    def m07_member(self: Any, token: Any) -> Any:
        return self._evidence[token._key]

    mutants.append(("M07_allow_foreign_token", patch_attr(dk.Pack, "member", m07_member)))

    # M08: allow duplicate emit
    def m08_emit(self: Any, key: Any) -> Any:
        prev = self._allow_duplicate
        self._allow_duplicate = True
        try:
            return orig_emit(self, key)
        finally:
            self._allow_duplicate = prev

    mutants.append(("M08_allow_duplicate_emit", patch_attr(dk.FanOut, "emit", m08_emit)))

    # M09: allow empty when allow_empty=False
    def m09_seal(self: Any, *, reconcile: bool = False) -> Any:
        orig_decl = self.decl
        self.decl = FamilyDecl(
            orig_decl.expr,
            orig_decl.open_params,
            orig_decl.encode,
            orig_decl.decode,
            orig_decl.scan_root,
            orig_decl.sibling_expr,
            True,
            orig_decl.name,
        )
        try:
            return orig_seal(self, reconcile=reconcile)
        finally:
            self.decl = orig_decl

    mutants.append(("M09_allow_empty_forbidden", patch_attr(dk.FanOut, "seal", m09_seal)))

    # M10: covers() claims conditional False instead of unknown on reported-only
    def m10_covers(target: Any, key: Any) -> FamilyAnswer:
        a = orig_covers(target, key)
        if a.status == "unknown":
            return FamilyAnswer("conditional", False, ("reported_only",))
        return a

    mutants.append(("M10_reported_claims_false", patch_attr(dk, "covers", m10_covers)))

    # M11: covers() claims proved False instead of conditional on reconciled
    def m11_covers(target: Any, key: Any) -> FamilyAnswer:
        a = orig_covers(target, key)
        if a.status == "conditional":
            return FamilyAnswer("proved", a.value, ())
        return a

    mutants.append(("M11_reconciled_claims_proved", patch_attr(dk, "covers", m11_covers)))

    # M12: purge_safe() claims proved instead of conditional
    def m12_purge(b: Any, p: Any) -> FamilyAnswer:
        a = orig_purge(b, p)
        if a.status == "conditional":
            return FamilyAnswer("proved", a.value, ())
        return a

    mutants.append(("M12_purge_claims_proved", patch_attr(dk, "purge_safe", m12_purge)))

    # M13: fan_in promotes reported pack to ReconciledBarrier
    def m13_fan_in(packs: Any, **kw: Any) -> Any:
        b = orig_fan_in(packs, **{**kw, "require_reconciled": False})
        ks = KeySet(
            b.keyset.keys,
            b.keyset.ordered,
            "reconciled",
            ("closed_world",),
            b.keyset.pack_id,
            b.keyset.family_name,
            b.keyset.snapshot_paths,
        )
        return ReconciledBarrier(ks, b.sources, b.pack_count, b.empty_packs)

    mutants.append(("M13_fan_in_promotes_reported", patch_attr(dk, "fan_in", m13_fan_in)))

    # M14: stage2_for_each skips verify_decl check
    def m14_s2(barrier: Any, decl: Any, env: Any, body: Any, **kw: Any) -> Any:
        kw["verify_decl"] = None
        return orig_s2(barrier, decl, env, body, **kw)

    mutants.append(("M14_stage2_skips_verify", patch_attr(dk, "stage2_for_each", m14_s2)))

    return mutants


def _mutant_probe(root: Path) -> None:
    """Compact deterministic probe covering all 14 safety invariants."""
    decl = make_trips_decl()
    env = {"lake": str(root), "service": "green", "file_year": 2024, "file_month": 1}

    # Unlisted check (M01)
    u = root / "m01"
    eu = {**env, "lake": str(u)}
    write_rows(decl.render_key(eu, (2023, 12)), [{"s": 1}])
    f1 = dk.open_fan_out(decl, eu)
    write_rows(f1.emit((2024, 1)).path, [{"ok": 1}])
    with pytest.raises(UnreconciledFamilyError):
        f1.seal(reconcile=True)

    # Missing on disk check via direct _reconcile_against_disk (M02)
    rep_m02 = dk._reconcile_against_disk(
        decl, eu, {(2024, 9): decl.render_key(eu, (2024, 9))}
    )
    assert rep_m02.missing_on_disk == ((2024, 9),)

    # Stray check (M03)
    s = root / "m03"
    es = {**env, "lake": str(s)}
    f3 = dk.open_fan_out(decl, es)
    c3 = f3.emit((2024, 1))
    write_rows(c3.path, [{"ok": 1}])
    c3.path.with_name("bad.tmp").write_text("x", encoding="utf-8")
    with pytest.raises(UnreconciledFamilyError):
        f3.seal(reconcile=True)

    # Symlink check (M04)
    sy = root / "m04"
    esy = {**env, "lake": str(sy)}
    f4 = dk.open_fan_out(decl, esy)
    c4 = f4.emit((2024, 1))
    write_rows(c4.path, [{"ok": 1}])
    os.symlink(c4.path.parent, c4.path.parent.with_name("month=02"))
    with pytest.raises(UnreconciledFamilyError):
        f4.seal(reconcile=True)

    # Partial seal non-leak & confirmed check (M05, M06)
    pc = root / "m05"
    epc = {**env, "lake": str(pc)}
    f5 = dk.open_fan_out(decl, epc)
    f5.emit((2024, 1))
    with pytest.raises(MissingPathError):
        f5.seal(reconcile=True)
    assert f5.is_sealed

    # Foreign token check (M07)
    ft = root / "m07"
    eft = {**env, "lake": str(ft)}
    f7a = dk.open_fan_out(decl, eft)
    write_rows(f7a.emit((2024, 1)).path, [{"a": 1}])
    p7a = f7a.seal(reconcile=False)
    eft2 = {**eft, "file_month": 2}
    f7b = dk.open_fan_out(decl, eft2)
    write_rows(f7b.emit((2024, 1)).path, [{"b": 1}])
    p7b = f7b.seal(reconcile=False)
    with pytest.raises(ForeignKeyError):
        p7a.member(p7b.tokens[0])

    # Duplicate emit (M08)
    fd = dk.open_fan_out(decl, eft)
    fd.emit((2024, 1))
    with pytest.raises(DuplicateKeyError):
        fd.emit((2024, 1))

    # Empty forbidden (M09)
    ne = FamilyDecl(decl.expr, decl.open_params, decl.encode, decl.decode, decl.scan_root, None, False)
    fe = dk.open_fan_out(ne, eft)
    with pytest.raises(EmptyFamilyError):
        fe.seal()

    # Epistemic answer statuses (M10, M11, M12, M13)
    assert dk.covers(p7a, (2024, 9)).status == "unknown"
    p7a_rec = dk.promote_reconciled(p7a)
    assert dk.covers(p7a_rec, (2024, 9)).status == "conditional"
    b7_rec = dk.fan_in([p7a_rec], require_reconciled=True)
    assert dk.purge_safe(b7_rec, p7a_rec).status == "conditional"
    b7_rep = dk.fan_in([p7a])
    assert b7_rep.keyset.coverage == "reported"

    # stage2_for_each verify_decl (M14)
    ext = ft / "trips" / "service=green" / "year=2024" / "month=09" / "from-ext.parquet"
    write_rows(ext, [{"ext": 1}])
    with pytest.raises(UnreconciledFamilyError):
        dk.stage2_for_each(
            b7_rec,
            make_monthly_decl(),
            {"lake": str(ft), "service": "green"},
            lambda tok, chk: write_rows(chk.path, []),
            verify_decl=make_month_dir_decl(),
            verify_env={"lake": str(ft), "service": "green"},
        )


def test_deterministic_mutation_suite_100_percent_kill_rate(tmp_path: Path) -> None:
    # Baseline must pass cleanly first.
    _mutant_probe(tmp_path / "baseline")

    mutants = _make_mutants()
    killed: list[str] = []
    survived: list[str] = []
    for name, apply in mutants:
        restore = apply()
        try:
            _mutant_probe(tmp_path / name)
        except (AssertionError, DepKeyError, MissingPathError, pytest.fail.Exception):
            killed.append(name)
        else:
            survived.append(name)
        finally:
            restore()
    assert not survived, f"surviving mutants: {survived}"
    assert len(killed) == len(mutants) == 14

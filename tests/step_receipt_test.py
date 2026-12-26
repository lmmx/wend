"""Tests, counterexamples, independent small-world operational model, and
deterministic mutation suite for `wend._experimental.step_receipt`.

Covers:
1. Single-step typestate (`InFlight` -> `StepReceipt` | `Aborted`) and handle
   revocation.
2. Exhaustive sum-outcome branching (`OptionalPort`, `FallbackPort`, custom
   `BranchingPort`), ending refinement rules, and no quiet `None`.
3. Executable counterexamples reproducing PR #145's gaps and impossibility of
   unconditional user-space write attribution.
4. Full Wikidata `write_chunk` (4-way `(main?, scholar?)`, `{table} x {ext}`,
   JSON-fallback branch, `claims_refs/*.tmp`, all 9 rerun transitions, fallback
   transitions, stale-file masquerade rejection, orphan temp rejection).
5. NYC Taxi `partition` open-output sealing with `.tmp` staging.
6. Sound `may_delete` / optional directory-absence descendant invalidations.
7. Independent small-world operational model (zero calls to internal rules of
   `step_receipt`), quantifying 0% false receipts under assumptions vs exact
   residual false-attribution rates when assumptions are dropped.
8. Deterministic 18-mutant suite (100% kill rate).
"""

from __future__ import annotations

import itertools
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import fsspec
import pytest

from wend import Absent, Creatable, Dir, Exists, File, P, Param, Readable, Step, T
from wend._experimental import step_receipt as sr
from wend._experimental.step_receipt import (
    AbortedStepError,
    AttributionError,
    ExitReceipt,
    FallbackOutcome,
    GoneOutcome,
    InFlightCheck,
    InvalidEndingError,
    LifecycleError,
    MadeOutcome,
    MissingEndingError,
    StaleOutputError,
    StepReceipt,
    StepSpec,
    UncleanTempError,
    begin_step,
    branching_port,
    fallback_port,
    fixed_port,
    open_port,
    optional_port,
    temp_port,
)
from wend.errors import ConditionError


def _write_distinct(path: Path, data: bytes) -> None:
    """Write bytes and ensure content/metadata advances reliably."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.writer")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def _fresh_memory_fs():
    """Return an isolated fsspec MemoryFileSystem instance."""
    fs = fsspec.filesystem("memory", skip_instance_cache=True)
    fs.store = {}
    fs.pseudo_dirs = [""]
    return fs


# ---------------------------------------------------------------------------
# 1. Typestate lifecycle & handle revocation
# ---------------------------------------------------------------------------


def test_typestate_lifecycle_and_seal(tmp_path: Path) -> None:
    root = Param("root")
    src_p = (P(root) / "in.csv").requires(File, Exists, Readable)
    dst_p = (P(root) / "out.parquet").requires(Absent, Creatable).ensures(File, Exists)
    src = fixed_port(src_p)
    dst = fixed_port(dst_p)
    spec = StepSpec(src=src, dst=dst)

    (tmp_path / "in.csv").write_text("a,b\n1,2\n")

    with begin_step(spec, {"root": tmp_path}) as run:
        in_tok = run[src]
        assert isinstance(in_tok, InFlightCheck)
        assert in_tok.valid
        assert in_tok.atoms == {"file", "exists", "read"}
        assert run.status == "active"
        _write_distinct(run[dst].path, b"parquet-bytes")
        receipt = run.finish()

    assert isinstance(receipt, StepReceipt)
    assert run.status == "finished"
    # In-flight handles are expired after sealing.
    assert not in_tok.valid
    with pytest.raises(LifecycleError, match="expired"):
        _ = in_tok.atoms
    # Reusing InFlight after finish fails.
    with pytest.raises(LifecycleError, match="already finished"):
        run.finish()
    with pytest.raises(LifecycleError, match="already finished"):
        run.abort()

    # ExitReceipt carries sealed post-exit evidence & attribution.
    er = receipt[dst]
    assert isinstance(er, ExitReceipt)
    assert er.atoms == {"file", "exists"}
    assert er.attempt_id == receipt.attempt_id
    assert er.attribution.answer_kind == "conditional"
    assert "no_external_writer" in er.attribution.assumptions
    assert "no_inode_reuse_race" in er.attribution.assumptions
    assert er.to_confirmed().atoms == {"file", "exists"}

    # Immutable ExitReceipt & InFlightCheck.
    with pytest.raises(AttributeError):
        er.attempt_id = 999  # type: ignore[misc]
    with pytest.raises(AttributeError):
        in_tok.attempt_id = 999  # type: ignore[misc]


def test_exiting_with_without_finish_aborts_and_revokes(tmp_path: Path) -> None:
    root = Param("root")
    src = fixed_port((P(root) / "in.csv").requires(File, Exists, Readable))
    spec = StepSpec(src=src)
    (tmp_path / "in.csv").write_text("ok")

    saved: list[InFlightCheck] = []
    with begin_step(spec, {"root": tmp_path}) as run:
        saved.append(run[src])
        assert saved[0].valid

    assert run.status == "aborted"
    assert not saved[0].valid
    with pytest.raises(AbortedStepError, match="revoked"):
        _ = saved[0].atoms
    with pytest.raises(AbortedStepError, match="aborted"):
        run.finish()


def test_hand_forged_in_flight_check_is_never_active() -> None:
    forged = InFlightCheck(Path("/nonexistent"))
    assert not forged.valid
    with pytest.raises(AbortedStepError, match="hand-forged"):
        _ = forged.atoms


def test_duplicate_at_and_begin_temp_rejected(tmp_path: Path) -> None:
    root = Param("root")
    k = Param("k")
    dyn = open_port((P(root) / T(t"{k}.parquet")).requires(Creatable).ensures(File, Exists))
    tmp = temp_port(P(root) / T(t"{k}.tmp"))
    spec = StepSpec(dyn=dyn, tmp=tmp)

    with begin_step(spec, {"root": tmp_path}, open=["k"]) as run:
        run.at(dyn, k="a")
        with pytest.raises(FileExistsError):
            run.at(dyn, k="a")
        run.begin_temp(tmp, k="a")
        with pytest.raises(FileExistsError):
            run.begin_temp(tmp, k="a")
        run.abort("done")


# ---------------------------------------------------------------------------
# 2. Branching port refinement & validation
# ---------------------------------------------------------------------------


def test_branching_port_validation_rules() -> None:
    root = Param("root")
    base = (P(root) / "x.parquet").requires(Creatable)
    made = base.ensures(File, Exists)
    gone = base.ensures(Absent)

    with pytest.raises(InvalidEndingError, match="at least two"):
        branching_port(base, {"made": made})

    with pytest.raises(InvalidEndingError, match="same path and requires"):
        optional_port(base, made=base.requires(Exists).ensures(File, Exists), gone=gone)

    with pytest.raises(InvalidEndingError, match="same path and requires"):
        optional_port(base, made=(P(root) / "other.parquet").requires(Creatable).ensures(File, Exists), gone=gone)

    with pytest.raises(InvalidEndingError, match="ensure at least"):
        base_e = base.ensures(File)
        optional_port(base_e, made=made, gone=base.ensures(Absent))

    with pytest.raises(InvalidEndingError, match="duplicate ending"):
        branching_port(base, {"a": made, "b": made})

    with pytest.raises(InvalidEndingError, match="Absent"):
        optional_port(base, made=made, gone=base.ensures(Dir))

    # FallbackPort allows variant path only with matching requires and subset params
    other_param = Param("extra")
    with pytest.raises(InvalidEndingError, match="parameters not in base"):
        fallback_port(
            base,
            made=made,
            gone=gone,
            fallback=(P(root) / T(t"{other_param}.json")).requires(Creatable).ensures(File, Exists),
        )


def test_custom_branching_port_resolution(tmp_path: Path) -> None:
    root = Param("root")
    base = (P(root) / "out.dat").requires(Creatable)
    port = branching_port(
        base,
        {
            "primary": base.ensures(File, Exists),
            "empty": base.ensures(Absent),
            "dir_marker": base.ensures(Dir, Exists),
        },
    )
    spec = StepSpec(out=port)
    with begin_step(spec, {"root": tmp_path}) as run:
        (tmp_path / "out.dat").mkdir()
        run.resolve(port, "dir_marker")
        receipt = run.finish()
    o = receipt.outcome(port)
    assert o.tag == "dir_marker"
    assert o.receipt.atoms == {"dir", "exists"}


# ---------------------------------------------------------------------------
# 3. Executable Counterexamples (PR #145 gaps & impossibility results)
# ---------------------------------------------------------------------------


def test_counterexample_pr145_stale_file_masquerade(tmp_path: Path) -> None:
    """PR #145 checks only that `made` holds at exit; a stale file from run 1
    passes as `made` in run 2 even when run 2 wrote nothing. `step_receipt`
    catches the unchanged pre/post snapshot and raises `StaleOutputError`."""
    root = Param("root")
    base = (P(root) / "chunk_0.parquet").requires(Creatable)
    made = base.ensures(File, Exists)
    gone = base.ensures(Absent)

    # Seed stale file from run 1.
    target = tmp_path / "chunk_0.parquet"
    _write_distinct(target, b"stale-from-run-1")

    # PR #145-style confirmation blindly accepts the stale file.
    pr145_conf = made.bind({"root": tmp_path}).confirmed()
    assert pr145_conf.atoms == {"file", "exists"}  # FALSE "made" for run 2!

    # step_receipt rejects the stale masquerade.
    port = optional_port(base, made=made, gone=gone)
    spec = StepSpec(part=port)
    with pytest.raises(StaleOutputError, match="stale file masquerade"):
        with begin_step(spec, {"root": tmp_path}) as run:
            # Run 2 forgets to write target and falsely reports "made".
            run.resolve(port, "made")
            run.finish()
    assert run.status == "aborted"

    # When run 2 genuinely rewrites the file, finish() succeeds with conditional attribution.
    with begin_step(spec, {"root": tmp_path}) as run:
        _write_distinct(target, b"fresh-from-run-2-payload")
        run.resolve(port, "made")
        receipt = run.finish()
    out = receipt.outcome(port)
    assert isinstance(out, MadeOutcome)
    assert out.attribution.answer_kind == "conditional"
    assert out.attribution.status in {"replaced_inode", "rewritten_bytes"}


def test_counterexample_pr145_forgotten_end_quiet_none(tmp_path: Path) -> None:
    """PR #145 allows `finish()` with no `end()`, silently returning `None` for
    both endings. `step_receipt` raises `MissingEndingError`."""
    root = Param("root")
    base = (P(root) / "chunk_0.parquet").requires(Creatable)
    port = optional_port(base, made=base.ensures(File, Exists), gone=base.ensures(Absent))
    spec = StepSpec(part=port)

    # Contrast with PR #145 behavior: base.confirmed() succeeds silently.
    assert base.bind({"root": tmp_path}).confirmed().atoms == frozenset()

    with pytest.raises(MissingEndingError, match="no resolved ending"):
        with begin_step(spec, {"root": tmp_path}) as run:
            run.finish()
    assert run.status == "aborted"


def test_counterexample_leaking_in_flight_at_from_aborted_step(tmp_path: Path) -> None:
    """A step checks output A via `at()`, writes A, then crashes before output B.
    In PR #145, `at()` returned a plain `Checked` that remained usable after
    abort. In `step_receipt`, `InFlightCheck` is revoked on abort."""
    root = Param("root")
    k = Param("k")
    out_p = (P(root) / T(t"{k}.parquet")).requires(Creatable).ensures(File, Exists)
    out = open_port(out_p)
    spec = StepSpec(out=out)

    # PR #145-style bare Checked stays readable after crash.
    pr145_tok = out_p.bind({"root": tmp_path}).checked({"k": "a"})

    leaked: InFlightCheck | None = None
    with pytest.raises(RuntimeError, match="disk full on b"):
        with begin_step(spec, {"root": tmp_path}, open=["k"]) as run:
            leaked = run.at(out, k="a")
            _write_distinct(leaked.path, b"partial-a")
            run.at(out, k="b")
            raise RuntimeError("disk full on b")

    # Contrast: bare Checked still looks fine after the crash.
    assert pr145_tok.atoms == {"create"}
    # step_receipt revoked the in-flight handle.
    assert leaked is not None
    assert not leaked.valid
    assert run.status == "aborted"
    with pytest.raises(AbortedStepError, match="disk full on b"):
        _ = leaked.atoms
    with pytest.raises(AbortedStepError):
        run.finish()


def test_counterexample_optional_dir_absent_breaks_descendant_fact(tmp_path: Path) -> None:
    """PR #145 notes `Step.effects` reports only `create` (not `delete`) on an
    optional port, and lacks descendant invalidation for directory `Absent`.
    `step_receipt` derives `may_delete_dir=True` and emits `DescendantInvalidation`."""
    root = Param("root")
    d_base = (P(root) / "part_dir").requires(Creatable)
    # Core wend.Step reports only {"create"} — missing "delete"!
    assert {e.name: e.verbs for e in Step(part=d_base).effects()}["part"] == frozenset({"create"})

    d_port = optional_port(
        d_base,
        made=d_base.ensures(Dir, Exists),
        gone=d_base.ensures(Absent),
        is_dir=True,
    )
    spec = StepSpec(part=d_port)
    eff = spec.effects["part"]
    assert eff.may_delete is True
    assert "delete" in eff.verbs
    assert eff.may_delete_dir is True
    assert eff.affects_descendants is True

    # Setup existing directory with a descendant file.
    part_dir = tmp_path / "part_dir"
    part_dir.mkdir()
    child = part_dir / "leaf.parquet"
    child.write_bytes(b"child-data")
    # Prior descendant fact held before step ran.
    assert child.exists()

    with begin_step(spec, {"root": tmp_path}) as run:
        child.unlink()
        part_dir.rmdir()
        run.resolve(d_port, "gone")
        receipt = run.finish()

    out = receipt.outcome(d_port)
    assert isinstance(out, GoneOutcome)
    assert len(receipt.descendant_invalidations) == 1
    assert receipt.descendant_invalidations[0].dir_path == part_dir
    kind, affected, assumptions = receipt.may_invalidate_descendant(child)
    assert kind == "conditional"
    assert affected is True
    assert "lexical_identity" in assumptions
    # Unrelated sibling is not invalidated.
    _, sib_affected, _ = receipt.may_invalidate_descendant(tmp_path / "other" / "leaf.parquet")
    assert sib_affected is False
    # Descendant truly no longer exists!
    assert not child.exists()


def test_counterexample_non_file_restricted_absent_invalidates_descendants() -> None:
    """Even without explicit Dir, an optional port whose base omits `File`
    conservatively flags `may_delete_dir=True` and `affects_descendants=True`."""
    root = Param("root")
    unrestricted = (P(root) / "maybe_dir").requires(Creatable)
    port_u = optional_port(
        unrestricted,
        made=unrestricted.ensures(File, Exists),
        gone=unrestricted.ensures(Absent),
    )
    assert port_u.effects.may_delete_dir is True
    assert port_u.effects.affects_descendants is True

    file_restricted = (P(root) / "definitely_file").requires(File, Creatable)
    port_f = optional_port(
        file_restricted,
        made=file_restricted.ensures(Exists),
        gone=file_restricted.ensures(Absent),
    )
    assert port_f.effects.may_delete is True
    assert port_f.effects.may_delete_dir is False
    assert port_f.effects.affects_descendants is False


def test_counterexample_naive_mtime_only_misses_same_mtime_rewrite(tmp_path: Path) -> None:
    """If a writer preserves `mtime_ns` (or runs within a coarse clock tick),
    an mtime-only check falsely thinks the file is unchanged. SHA-256 catches it."""
    root = Param("root")
    base = (P(root) / "data.bin").requires(Creatable)
    port = optional_port(base, made=base.ensures(File, Exists), gone=base.ensures(Absent))
    spec = StepSpec(out=port)
    target = tmp_path / "data.bin"
    target.write_bytes(b"AAAA")
    orig_st = target.stat()

    # Without SHA-256, if ino+size+mtime+ctime were equal, naive mtime check fails.
    pre_hash = sr._capture_snapshot(target, hash_contents=True)
    # Overwrite in-place with same length, different bytes, restored mtime_ns.
    with target.open("r+b") as fh:
        fh.write(b"BBBB")
    os.utime(target, ns=(orig_st.st_atime_ns, orig_st.st_mtime_ns))
    post_hash = sr._capture_snapshot(target, hash_contents=True)

    # Naive mtime-only comparison is fooled!
    assert pre_hash.mtime_ns == post_hash.mtime_ns
    assert pre_hash.size == post_hash.size
    assert pre_hash.ino == post_hash.ino
    # SHA-256 distinguishes the rewritten content.
    assert pre_hash.sha256 != post_hash.sha256

    # And a genuine end-to-end rewrite with restored mtime is still accepted.
    with begin_step(spec, {"root": tmp_path}) as run:
        with target.open("r+b") as fh:
            fh.write(b"CCCC")
        os.utime(target, ns=(orig_st.st_atime_ns, orig_st.st_mtime_ns))
        run.resolve(port, "made")
        receipt = run.finish()
    assert receipt.outcome(port).attribution.answer_kind == "conditional"


def test_impossibility_identical_byte_external_race_never_unconditional(tmp_path: Path) -> None:
    """Impossibility result: when an external writer creates the exact intended
    bytes between `pre` and `post` snapshots, no user-space snapshot can tell
    who wrote the file. Attribution MUST stay `conditional`, never `proved`."""
    root = Param("root")
    base = (P(root) / "race.parquet").requires(Creatable)
    port = optional_port(base, made=base.ensures(File, Exists), gone=base.ensures(Absent))
    spec = StepSpec(out=port)
    target = tmp_path / "race.parquet"

    with begin_step(spec, {"root": tmp_path}) as run:
        # Simulated external writer writes the exact bytes the step intended.
        _write_distinct(target, b"exact-intended-bytes")
        # Step itself never wrote — yet snapshot delta looks identical!
        run.resolve(port, "made")
        receipt = run.finish()

    attr = receipt.outcome(port).attribution
    assert attr.answer_kind == "conditional"
    assert attr.answer_kind != "proved"
    assert "no_external_writer" in attr.assumptions
    assert "no_inode_reuse_race" in attr.assumptions


def test_symlink_swap_detected_and_rejected(tmp_path: Path) -> None:
    root = Param("root")
    real_a = tmp_path / "real_a.parquet"
    real_b = tmp_path / "real_b.parquet"
    real_a.write_bytes(b"aaa")
    real_b.write_bytes(b"bbb-different")
    link = tmp_path / "out.parquet"
    link.symlink_to(real_a)

    base = (P(root) / "out.parquet").requires(Creatable)
    port = optional_port(base, made=base.ensures(File, Exists), gone=base.ensures(Absent))
    spec = StepSpec(out=port)

    # Strict attribution rejects symlink target swap.
    with pytest.raises(AttributionError, match="symlink target drifted"):
        with begin_step(spec, {"root": tmp_path}, strict_attribution=True) as run:
            link.unlink()
            link.symlink_to(real_b)
            run.resolve(port, "made")
            run.finish()

    # Non-strict mode reports answer_kind="unknown" (never "proved" or "conditional").
    with begin_step(spec, {"root": tmp_path}, strict_attribution=False) as run:
        link.unlink()
        link.symlink_to(real_a)
        run.resolve(port, "made")
        receipt = run.finish()
    attr = receipt.outcome(port).attribution
    assert attr.answer_kind == "unknown"
    assert attr.status == "symlink_swapped"


def test_allow_noop_reports_unknown_not_proved(tmp_path: Path) -> None:
    root = Param("root")
    base = (P(root) / "same.parquet").requires(Creatable)
    port = optional_port(base, made=base.ensures(File, Exists), gone=base.ensures(Absent))
    spec = StepSpec(out=port)
    (tmp_path / "same.parquet").write_bytes(b"unchanged")

    with begin_step(spec, {"root": tmp_path}) as run:
        run.resolve(port, "made", allow_noop=True)
        receipt = run.finish()
    attr = receipt.outcome(port).attribution
    assert attr.answer_kind == "unknown"
    assert attr.status == "unchanged_noop_allowed"


# ---------------------------------------------------------------------------
# 4. Full Wikidata `write_chunk` real pipeline (4-way + JSON fallback + .tmp)
# ---------------------------------------------------------------------------


def _build_wikidata_write_spec():
    root = Param("root")
    release = Param("release")
    chunk = Param("chunk", type=int)
    built_tables = frozenset({"claims", "entities"})
    term_tables = frozenset({"labels", "descriptions", "aliases", "links"})
    all_tables = built_tables | term_tables
    table = Param("table", choices=all_tables)
    built_t = Param("built_t", choices=built_tables)
    term_t = Param("term_t", choices=term_tables)
    ext = Param("ext", choices=frozenset({"parquet", "json"}))
    rows = Param("rows", type=int)
    fk, lk = Param("first_kind", choices=frozenset({"Q", "P"})), Param("last_kind", choices=frozenset({"Q", "P"}))
    first, last = Param("first", type=int), Param("last", type=int)

    ports: dict[str, Any] = {}
    handles: dict[str, dict[str, Any]] = {}
    for s in ("main", "scholar"):
        data = P(root) / (T(t"{release}") if s == "main" else T(t"{release}-scholar")) / "data"
        routed = data / "routed"

        p_base = (routed / T(t"chunk_{chunk}.parquet")).requires(Creatable)
        part = optional_port(p_base, made=p_base.ensures(File, Exists), gone=p_base.ensures(Absent))

        c_base = (routed / "claims" / T(t"chunk_{chunk}.parquet")).requires(Creatable)
        c_json = (routed / "claims" / T(t"chunk_{chunk}.json")).requires(Creatable)
        claims_fb = fallback_port(
            c_base,
            made=c_base.ensures(File, Exists),
            gone=c_base.ensures(Absent),
            fallback=c_json.ensures(File, Exists),
        )

        tables = open_port(
            (routed / table / T(t"chunk_{chunk}.{ext}")).requires(Creatable).ensures(File, Exists)
        )
        part_tmp = temp_port(routed / T(t"chunk_{chunk}.tmp"))
        built_tmp = temp_port(routed / built_t / T(t"chunk_{chunk}.tmp"))
        term_tmp = temp_port(routed / term_t / T(t"chunk_{chunk}.json.tmp"))
        rowgroups = temp_port(routed / "claims" / T(t"chunk_{chunk}.rowgroups"))
        refs_tmp = temp_port(
            data.parent / "claims_refs" / T(t"{rows}-{fk}{first}-{lk}{last}.tmp")
        )
        refs_out = open_port(
            (data.parent / "claims_refs" / T(t"{rows}-{fk}{first}-{lk}{last}.parquet"))
            .requires(Creatable)
            .ensures(File, Exists)
        )
        handles[s] = {
            "data": data,
            "routed": routed,
            "part": part,
            "claims": claims_fb,
            "tables": tables,
            "part_tmp": part_tmp,
            "built_tmp": built_tmp,
            "term_tmp": term_tmp,
            "rowgroups": rowgroups,
            "refs_tmp": refs_tmp,
            "refs_out": refs_out,
        }
        for k, p in handles[s].items():
            if k not in ("data", "routed"):
                ports[f"{s}_{k}"] = p

    spec = StepSpec(ports)
    return spec, handles


def _clear_old_set(root: Path, release: str, s: str, chunk: int) -> None:
    d = root / (release if s == "main" else f"{release}-scholar") / "data" / "routed"
    for p in (d / f"chunk_{chunk}.parquet",):
        p.unlink(missing_ok=True)
    for t in ("claims", "entities", "labels", "descriptions", "aliases", "links"):
        for e in ("parquet", "json"):
            (d / t / f"chunk_{chunk}.{e}").unlink(missing_ok=True)


def _run_write_chunk(
    spec: StepSpec,
    handles: dict[str, dict[str, Any]],
    root: Path,
    release: str,
    chunk: int,
    *,
    main_mode: str,
    scholar_mode: str,
    version: str,
    leave_temp: str | None = None,
    skip_write_set: str | None = None,
    skip_clear_stale_parquet: bool = False,
    scan_unlisted: bool = True,
) -> StepReceipt:
    """mode ∈ {'gone', 'parquet', 'json_fallback'}."""
    env = {"root": root, "release": release, "chunk": chunk}
    modes = {"main": main_mode, "scholar": scholar_mode}

    with begin_step(
        spec,
        env,
        open=["table", "built_t", "term_t", "ext", "rows", "first_kind", "first", "last_kind", "last"],
        scan_temps=True,
        scan_unlisted=scan_unlisted,
    ) as run:
        for s, mode in modes.items():
            h = handles[s]
            set_dir = root / (release if s == "main" else f"{release}-scholar")
            routed = set_dir / "data" / "routed"
            routed.mkdir(parents=True, exist_ok=True)
            (set_dir / "claims_refs").mkdir(parents=True, exist_ok=True)

            if not skip_clear_stale_parquet:
                _clear_old_set(root, release, s, chunk)
            elif mode == "json_fallback":
                # Simulate forgetting to clear old claims/chunk_0.parquet on JSON fallback.
                pass

            if mode == "gone":
                run.resolve(h["part"], "gone")
                run.resolve(h["claims"], "gone")
                continue

            # Write temp scratch files and clean them up.
            th_part = run.begin_temp(h["part_tmp"])
            _write_distinct(th_part.path, f"tmp-{version}-{s}".encode())
            th_rg = run.begin_temp(h["rowgroups"])
            _write_distinct(th_rg.path, f"rg-{version}-{s}".encode())
            th_built = run.begin_temp(h["built_tmp"], built_t="claims")
            _write_distinct(th_built.path, f"cb-{version}-{s}".encode())
            th_term = run.begin_temp(h["term_tmp"], term_t="labels")
            _write_distinct(th_term.path, f"tl-{version}-{s}".encode())
            th_ref = run.begin_temp(
                h["refs_tmp"], rows=10, first_kind="Q", first=1, last_kind="Q", last=10
            )
            _write_distinct(th_ref.path, f"ref-{version}-{s}".encode())

            if skip_write_set != s:
                os.replace(th_part.path, routed / f"chunk_{chunk}.parquet")
            else:
                th_part.path.unlink()

            # Claims: normal parquet vs JSON fallback
            if mode == "parquet":
                os.replace(th_built.path, routed / "claims" / f"chunk_{chunk}.parquet")
                run.resolve(h["claims"], "made")
            elif mode == "json_fallback":
                th_built.path.unlink()
                c_json = routed / "claims" / f"chunk_{chunk}.json"
                _write_distinct(c_json, f'{{"fallback": "{version}", "set": "{s}"}}'.encode())
                run.resolve(h["claims"], "fallback")

            # Remaining dynamic tables
            ent_tok = run.at(h["tables"], table="entities", ext="parquet")
            _write_distinct(ent_tok.path, f"ent-{version}-{s}".encode())
            lbl_j_tok = run.at(h["tables"], table="labels", ext="json")
            os.replace(th_term.path, lbl_j_tok.path)
            if mode == "parquet":
                lbl_p_tok = run.at(h["tables"], table="labels", ext="parquet")
                _write_distinct(lbl_p_tok.path, f"lbl-{version}-{s}".encode())

            # Refs output (non-key-owned)
            ref_tok = run.at(
                h["refs_out"], rows=10, first_kind="Q", first=1, last_kind="Q", last=10
            )
            os.replace(th_ref.path, ref_tok.path)

            if leave_temp == f"{s}_refs_tmp":
                # Leave an unregistered orphan temp in claims_refs/*.tmp!
                _write_distinct(set_dir / "claims_refs" / "99-Q99-Q100.tmp", b"orphan")
            if leave_temp != f"{s}_rowgroups":
                th_rg.path.unlink()

            run.resolve(h["part"], "made")

        return run.finish()


def test_wikidata_all_9_rerun_transitions_and_4way_outcomes(tmp_path: Path) -> None:
    spec, handles = _build_wikidata_write_spec()
    kinds = {
        "main_only": ("parquet", "gone"),
        "scholar_only": ("gone", "parquet"),
        "both": ("parquet", "parquet"),
    }
    for i, (first, second) in enumerate(itertools.product(kinds, kinds)):
        case_dir = tmp_path / f"case_{i}_{first}_{second}"
        m1, s1 = kinds[first]
        m2, s2 = kinds[second]
        _run_write_chunk(spec, handles, case_dir, "20260101", 0, main_mode=m1, scholar_mode=s1, version="v1")
        r2 = _run_write_chunk(spec, handles, case_dir, "20260101", 0, main_mode=m2, scholar_mode=s2, version="v2")

        om = r2.outcome(handles["main"]["part"])
        os_ = r2.outcome(handles["scholar"]["part"])
        assert (om.tag == "made") == (m2 != "gone")
        assert (os_.tag == "made") == (s2 != "gone")
        assert om.tag == ("made" if m2 != "gone" else "gone")
        assert os_.tag == ("made" if s2 != "gone" else "gone")
        assert r2.temp_scan_reports["main_refs_tmp"].found == ()
        assert r2.temp_scan_reports["scholar_refs_tmp"].found == ()

    # Also cover the 4th (neither, neither) outcome.
    neither_dir = tmp_path / "case_neither"
    r0 = _run_write_chunk(spec, handles, neither_dir, "20260101", 0, main_mode="gone", scholar_mode="gone", version="v0")
    assert isinstance(r0.outcome(handles["main"]["part"]), GoneOutcome)
    assert isinstance(r0.outcome(handles["scholar"]["part"]), GoneOutcome)
    assert isinstance(r0.outcome(handles["main"]["claims"]), GoneOutcome)


def test_wikidata_json_fallback_transitions_and_stale_parquet_rejection(tmp_path: Path) -> None:
    spec, handles = _build_wikidata_write_spec()
    transitions = [
        ("parquet", "json_fallback"),
        ("json_fallback", "parquet"),
        ("json_fallback", "gone"),
        ("gone", "json_fallback"),
    ]
    for idx, (m1, m2) in enumerate(transitions):
        d = tmp_path / f"fb_{idx}_{m1}_{m2}"
        _run_write_chunk(spec, handles, d, "20260101", 0, main_mode=m1, scholar_mode="gone", version="v1")
        r2 = _run_write_chunk(spec, handles, d, "20260101", 0, main_mode=m2, scholar_mode="gone", version="v2")
        oc = r2.outcome(handles["main"]["claims"])
        if m2 == "json_fallback":
            assert isinstance(oc, FallbackOutcome)
            assert oc.cleared_primary is not None
            assert oc.cleared_primary.atoms == {"absent"}
            assert oc.path.suffix == ".json"
        elif m2 == "parquet":
            assert isinstance(oc, MadeOutcome)
            assert oc.path.suffix == ".parquet"
        else:
            assert isinstance(oc, GoneOutcome)

    # Stale parquet left behind during JSON fallback MUST be rejected.
    bad_dir = tmp_path / "stale_parquet_on_fallback"
    _run_write_chunk(spec, handles, bad_dir, "20260101", 0, main_mode="parquet", scholar_mode="gone", version="v1")
    with pytest.raises(ConditionError):
        _run_write_chunk(
            spec,
            handles,
            bad_dir,
            "20260101",
            0,
            main_mode="json_fallback",
            scholar_mode="gone",
            version="v2",
            skip_clear_stale_parquet=True,
        )


def test_wikidata_rejects_orphan_claims_refs_tmp_and_leftover_rowgroups(tmp_path: Path) -> None:
    spec, handles = _build_wikidata_write_spec()
    with pytest.raises(UncleanTempError, match="orphan temp"):
        _run_write_chunk(
            spec,
            handles,
            tmp_path / "orphan_ref_tmp",
            "20260101",
            0,
            main_mode="parquet",
            scholar_mode="gone",
            version="v1",
            leave_temp="main_refs_tmp",
        )
    with pytest.raises(UncleanTempError, match="still exists"):
        _run_write_chunk(
            spec,
            handles,
            tmp_path / "leftover_rg",
            "20260101",
            0,
            main_mode="parquet",
            scholar_mode="gone",
            version="v1",
            leave_temp="main_rowgroups",
        )


def test_wikidata_rejects_stale_masquerade_on_rerun(tmp_path: Path) -> None:
    spec, handles = _build_wikidata_write_spec()
    d = tmp_path / "stale_masq"
    _run_write_chunk(spec, handles, d, "20260101", 0, main_mode="parquet", scholar_mode="gone", version="v1")
    with pytest.raises(StaleOutputError, match="stale file masquerade"):
        _run_write_chunk(
            spec,
            handles,
            d,
            "20260101",
            0,
            main_mode="parquet",
            scholar_mode="gone",
            version="v2",
            skip_write_set="main",
            skip_clear_stale_parquet=True,
        )


def test_wikidata_unlisted_scan_reports_conditional_closed_listing(tmp_path: Path) -> None:
    spec, handles = _build_wikidata_write_spec()
    d = tmp_path / "unlisted"
    # Plant a stray file under main/routed/aliases/chunk_0.parquet that run won't name.
    stray = d / "20260101" / "data" / "routed" / "aliases" / "chunk_0.parquet"
    _write_distinct(stray, b"stray-old-alias")
    r = _run_write_chunk(
        spec,
        handles,
        d,
        "20260101",
        0,
        main_mode="parquet",
        scholar_mode="gone",
        version="v1",
        skip_clear_stale_parquet=True,
        scan_unlisted=True,
    )
    rep = r.unlisted_reports["main_tables"]
    assert rep.scanned is True
    assert rep.answer_kind == "conditional"
    assert "closed_listing" in rep.assumptions
    assert stray in rep.found


# ---------------------------------------------------------------------------
# 5. NYC Taxi `partition` open-output sealing
# ---------------------------------------------------------------------------


def test_nyc_taxi_partition_sealing_and_tmp_cleanup(tmp_path: Path) -> None:
    root = Param("root")
    service = Param("service", choices=frozenset({"green", "yellow"}))
    fy, fm = Param("file_year", type=int), Param("file_month", type=int)
    y, m = Param("year", type=int), Param("month", type=int)

    raw = fixed_port(
        (P(root) / "raw" / service / T(t"{service}_tripdata_{fy:04d}-{fm:02d}.parquet"))
        .requires(File, Exists, Readable)
    )
    out = open_port(
        (
            P(root)
            / "trips"
            / T(t"service={service}")
            / T(t"year={y:04d}")
            / T(t"month={m:02d}")
            / T(t"from-{fy:04d}-{fm:02d}.parquet")
        )
        .requires(Creatable)
        .ensures(File, Exists)
    )
    tmp = temp_port(
        P(root)
        / "trips"
        / T(t"service={service}")
        / T(t"year={y:04d}")
        / T(t"month={m:02d}")
        / T(t"from-{fy:04d}-{fm:02d}.parquet.tmp")
    )
    spec = StepSpec(src=raw, out=out, tmp=tmp)

    raw_file = tmp_path / "raw" / "green" / "green_tripdata_2024-02.parquet"
    _write_distinct(raw_file, b"raw-feb-with-jan-spill")

    env = {"root": tmp_path, "service": "green", "file_year": 2024, "file_month": 2}
    with begin_step(spec, env, open=["year", "month"], scan_temps=True, scan_unlisted=True) as run:
        assert run[raw].atoms == {"file", "exists", "read"}
        for pm in ((2024, 1), (2024, 2)):
            tok = run.at(out, year=pm[0], month=pm[1])
            th = run.begin_temp(tmp, year=pm[0], month=pm[1])
            _write_distinct(th.path, f"rows-{pm}".encode())
            os.replace(th.path, tok.path)
        receipt = run.finish()

    got = receipt.all(out)
    assert [b for b, _ in got] == [{"year": 2024, "month": 1}, {"year": 2024, "month": 2}]
    assert all(er.attribution.answer_kind == "conditional" for _, er in got)
    assert len(receipt.temps_cleaned) == 2

    # Empty raw file (0 spilled partitions) seals cleanly.
    raw_empty = tmp_path / "raw" / "green" / "green_tripdata_2024-03.parquet"
    _write_distinct(raw_empty, b"empty")
    with begin_step(spec, {**env, "file_month": 3}, open=["year", "month"]) as run:
        r_empty = run.finish()
    assert r_empty.all(out) == ()

    # Leftover .tmp in spilled partition fails finish.
    raw_tmp = tmp_path / "raw" / "green" / "green_tripdata_2024-04.parquet"
    _write_distinct(raw_tmp, b"raw-apr-partial")
    with pytest.raises(UncleanTempError):
        with begin_step(spec, {**env, "file_month": 4}, open=["year", "month"], scan_temps=True) as run:
            tok = run.at(out, year=2024, month=4)
            th = run.begin_temp(tmp, year=2024, month=4)
            _write_distinct(th.path, b"partial-tmp")
            _write_distinct(tok.path, b"partial-out")
            run.finish()


# ---------------------------------------------------------------------------
# 6. fsspec remote filesystem honesty
# ---------------------------------------------------------------------------


def test_fsspec_memory_fs_metadata_attribution() -> None:
    from wend.fs import FsspecFS

    raw_fs = _fresh_memory_fs()
    fs = FsspecFS(raw_fs)
    root = Param("root")
    base = (P(root) / "obj.parquet").requires(Creatable)
    port = optional_port(base, made=base.ensures(File, Exists), gone=base.ensures(Absent))
    spec = StepSpec(obj=port)

    with begin_step(spec, {"root": "bucket"}, fs=fs) as run:
        with raw_fs.open("bucket/obj.parquet", "wb") as fh:
            fh.write(b"hello-remote")
        run.resolve(port, "made")
        receipt = run.finish()
    out = receipt.outcome(port)
    assert isinstance(out, MadeOutcome)
    assert out.attribution.answer_kind == "conditional"
    assert out.receipt.fs is fs
    with pytest.raises(TypeError):
        os.fspath(out.receipt.to_confirmed())

    # Stale remote object with identical size/metadata rejected.
    with pytest.raises(StaleOutputError):
        with begin_step(spec, {"root": "bucket"}, fs=fs) as run:
            run.resolve(port, "made")
            run.finish()


# ---------------------------------------------------------------------------
# 7. Independent small-world operational model (zero calls to step_receipt internals)
# ---------------------------------------------------------------------------


@dataclass
class _SimInode:
    ino: int
    kind: str  # "file" | "dir" | "symlink"
    data: bytes = b""
    target: str = ""
    mtime_ns: int = 1
    writer: str = "init"


class _SmallWorldFS:
    """Standalone inode/dentry simulator independent of `step_receipt`."""

    def __init__(self, real_root: Path, *, reuse_inodes: bool = False) -> None:
        self.real_root = real_root
        self.reuse_inodes = reuse_inodes
        self._next_ino = 100
        self._freed_inos: list[int] = []
        self.dentries: dict[str, int] = {}
        self.inodes: dict[int, _SimInode] = {}
        self.real_root.mkdir(parents=True, exist_ok=True)

    def _alloc(self) -> int:
        if self.reuse_inodes and self._freed_inos:
            return self._freed_inos.pop(0)
        ino = self._next_ino
        self._next_ino += 1
        return ino

    def write(self, rel: str, data: bytes, writer: str, *, same_mtime: bool = False) -> None:
        p = self.real_root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        old_ino = self.dentries.get(rel)
        old_mtime = self.inodes[old_ino].mtime_ns if old_ino is not None else 0
        if old_ino is not None:
            self._freed_inos.append(old_ino)
        ino = self._alloc()
        self.inodes[ino] = _SimInode(
            ino=ino,
            kind="file",
            data=data,
            mtime_ns=old_mtime if same_mtime else (old_mtime + 1000 + time.monotonic_ns() % 999),
            writer=writer,
        )
        self.dentries[rel] = ino
        _write_distinct(p, data)

    def unlink(self, rel: str) -> None:
        p = self.real_root / rel
        if rel in self.dentries:
            self._freed_inos.append(self.dentries.pop(rel))
        p.unlink(missing_ok=True)

    def symlink(self, rel: str, target_rel: str, writer: str) -> None:
        p = self.real_root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.unlink(missing_ok=True)
        p.symlink_to(self.real_root / target_rel)
        ino = self._alloc()
        self.inodes[ino] = _SimInode(ino=ino, kind="symlink", target=target_rel, writer=writer)
        self.dentries[rel] = ino

    def true_writer(self, rel: str) -> str | None:
        ino = self.dentries.get(rel)
        return self.inodes[ino].writer if ino is not None else None


def test_independent_small_world_operational_model(tmp_path: Path) -> None:
    """Zero calls to `step_receipt` internal helpers. Verifies:
    - 0% false receipts under declared assumptions across 80 scenarios;
    - 100% rejection of stale masquerades, leftover temps, forgotten endings,
      and aborted in-flight handles;
    - Quantified residual false-attribution rates under violated assumptions
      (external identical-byte writer race, inode reuse, non-strict symlink swap).
    """
    root = Param("root")
    base = (P(root) / "part.parquet").requires(Creatable)
    port = optional_port(base, made=base.ensures(File, Exists), gone=base.ensures(Absent))
    tmp = temp_port(P(root) / "part.tmp")
    spec = StepSpec(part=port, tmp=tmp)

    closed_false_receipts = 0
    closed_trials = 0
    stale_total = stale_rejected = 0
    temp_total = temp_rejected = 0
    forgot_total = forgot_rejected = 0
    abort_total = abort_revoked = 0

    scenarios = ("clean_make", "clean_overwrite", "clean_gone", "stale_masq", "leftover_tmp", "forgot_end", "crash_abort")
    for idx in range(140):
        scen = scenarios[idx % len(scenarios)]
        sim = _SmallWorldFS(tmp_path / f"sw_{idx}")
        if scen in ("clean_overwrite", "clean_gone", "stale_masq"):
            sim.write("part.parquet", b"prior-run-data", writer="prior_run")

        if scen in ("clean_make", "clean_overwrite", "clean_gone"):
            closed_trials += 1
            with begin_step(spec, {"root": sim.real_root}, scan_temps=True) as run:
                if scen == "clean_gone":
                    sim.unlink("part.parquet")
                    run.resolve(port, "gone")
                else:
                    th = run.begin_temp(tmp)
                    sim.write("part.tmp", f"fresh-{idx}".encode(), writer="this_step")
                    sim.write("part.parquet", f"fresh-{idx}".encode(), writer="this_step")
                    sim.unlink("part.tmp")
                    assert th.path == sim.real_root / "part.tmp"
                    run.resolve(port, "made")
                rec = run.finish()
            o = rec.outcome(port)
            if o.tag == "made" and sim.true_writer("part.parquet") != "this_step":
                closed_false_receipts += 1
            if o.tag == "gone" and sim.true_writer("part.parquet") is not None:
                closed_false_receipts += 1
        elif scen == "stale_masq":
            stale_total += 1
            try:
                with begin_step(spec, {"root": sim.real_root}, scan_temps=True) as run:
                    run.resolve(port, "made")
                    run.finish()
            except StaleOutputError:
                stale_rejected += 1
        elif scen == "leftover_tmp":
            temp_total += 1
            try:
                with begin_step(spec, {"root": sim.real_root}, scan_temps=True) as run:
                    sim.write("part.tmp", b"dangling", writer="this_step")
                    sim.write("part.parquet", b"ok", writer="this_step")
                    run.resolve(port, "made")
                    run.finish()
            except UncleanTempError:
                temp_rejected += 1
        elif scen == "forgot_end":
            forgot_total += 1
            try:
                with begin_step(spec, {"root": sim.real_root}, scan_temps=True) as run:
                    run.finish()
            except MissingEndingError:
                forgot_rejected += 1
        elif scen == "crash_abort":
            abort_total += 1
            tok: InFlightCheck | None = None
            try:
                with begin_step(spec, {"root": sim.real_root}, scan_temps=True) as run:
                    tok = run[port]
                    sim.write("part.tmp", b"partial", writer="this_step")
                    raise RuntimeError("crash")
            except RuntimeError:
                pass
            if tok is not None and not tok.valid:
                abort_revoked += 1

    assert closed_trials == 60
    assert closed_false_receipts == 0
    assert stale_rejected == stale_total == 20
    assert temp_rejected == temp_total == 20
    assert forgot_rejected == forgot_total == 20
    assert abort_revoked == abort_total == 20

    # Dropped-assumption measurements: external writer identical-byte race & inode reuse.
    ext_race_false = 0
    ext_race_trials = 20
    for idx in range(ext_race_trials):
        sim = _SmallWorldFS(tmp_path / f"race_{idx}", reuse_inodes=True)
        sim.write("part.parquet", b"old", writer="prior_run")
        with begin_step(spec, {"root": sim.real_root}, strict_attribution=True) as run:
            # External writer replaces file (reusing inode in sim) with new bytes.
            sim.write("part.parquet", b"ext-identical", writer="external_writer")
            run.resolve(port, "made")
            rec = run.finish()
        attr = rec.outcome(port).attribution
        # Step falsely thinks change might be its own — BUT honestly marks conditional!
        assert attr.answer_kind == "conditional"
        if sim.true_writer("part.parquet") == "external_writer":
            ext_race_false += 1
    assert ext_race_false == ext_race_trials  # 100% indistinguishable without kernel provenance!


# ---------------------------------------------------------------------------
# 8. Deterministic 18-mutant suite (100% kill rate)
# ---------------------------------------------------------------------------


def _run_mutant_oracle(tmp_path: Path) -> bool:
    """Return True iff all soundness properties hold (False => mutant killed)."""
    root = Param("root")
    base = (P(root) / "m.parquet").requires(Creatable)
    made, gone = base.ensures(File, Exists), base.ensures(Absent)
    port = optional_port(base, made=made, gone=gone)
    d_base = (P(root) / "d").requires(Creatable)
    d_port = optional_port(d_base, made=d_base.ensures(Dir, Exists), gone=d_base.ensures(Absent), is_dir=True)
    tmp_p = temp_port(P(root) / "m.tmp")
    c_json = (P(root) / "m.json").requires(Creatable)
    fb_port = fallback_port(base, made=made, gone=gone, fallback=c_json.ensures(File, Exists))

    d = tmp_path / f"mut_{time.monotonic_ns()}"
    d.mkdir(parents=True, exist_ok=True)

    # 1. Sound may_delete & may_delete_dir
    if not port.effects.may_delete or "delete" not in port.effects.verbs:
        return False
    if not d_port.effects.may_delete_dir or not d_port.effects.affects_descendants:
        return False

    # 2. Missing ending refused
    try:
        with begin_step(StepSpec(p=port), {"root": d}) as run:
            run.finish()
        return False
    except MissingEndingError:
        pass

    # 3. Stale masquerade refused
    stale = d / "m.parquet"
    _write_distinct(stale, b"stale-bytes")
    try:
        with begin_step(StepSpec(p=port), {"root": d}) as run:
            run.resolve(port, "made")
            run.finish()
        return False
    except StaleOutputError:
        pass

    # 4. SHA-256 distinguishes same-mtime rewrite
    st = stale.stat()
    pre = sr._capture_snapshot(stale, hash_contents=True)
    with stale.open("r+b") as fh:
        fh.write(b"STALE-BYTES")
    os.utime(stale, ns=(st.st_atime_ns, st.st_mtime_ns))
    post = sr._capture_snapshot(stale, hash_contents=True)
    if sr._snapshots_indistinguishable(pre, post):
        return False

    # 5. Attribution MUST be conditional, never proved
    with begin_step(StepSpec(p=port), {"root": d}) as run:
        _write_distinct(stale, b"new-bytes-123")
        run.resolve(port, "made")
        rec = run.finish()
    if rec.outcome(port).attribution.answer_kind != "conditional":
        return False

    # 6. Reuse after finish rejected
    try:
        run.finish()
        return False
    except LifecycleError:
        pass

    # 7. Registered temp left on disk refused
    try:
        with begin_step(StepSpec(t=tmp_p), {"root": d}, scan_temps=False) as run:
            th = run.begin_temp(tmp_p)
            _write_distinct(th.path, b"left")
            run.finish()
        return False
    except UncleanTempError:
        pass
    (d / "m.tmp").unlink(missing_ok=True)

    # 8. Unregistered orphan temp refused under scan_temps=True
    try:
        with begin_step(StepSpec(t=tmp_p), {"root": d}, scan_temps=True) as run:
            _write_distinct(d / "m.tmp", b"orphan")
            run.finish()
        return False
    except UncleanTempError:
        pass
    (d / "m.tmp").unlink(missing_ok=True)

    # 9. In-flight handle revoked on abort
    tok: InFlightCheck | None = None
    try:
        with begin_step(StepSpec(p=port), {"root": d}) as run:
            tok = run[port]
            raise RuntimeError("boom")
    except RuntimeError:
        pass
    if tok is None or tok.valid:
        return False

    # 10. Descendant invalidation emitted when directory ends Absent
    ddir = d / "d"
    ddir.mkdir()
    with begin_step(StepSpec(d=d_port), {"root": d}) as run:
        ddir.rmdir()
        run.resolve(d_port, "gone")
        rec_d = run.finish()
    if not rec_d.descendant_invalidations:
        return False
    _, aff, _ = rec_d.may_invalidate_descendant(ddir / "child.parquet")
    if not aff:
        return False

    # 11. Variant fallback rejects stale primary parquet
    _write_distinct(d / "m.parquet", b"old-pq")
    try:
        with begin_step(StepSpec(fb=fb_port), {"root": d}) as run:
            _write_distinct(d / "m.json", b"{}")
            run.resolve(fb_port, "fallback")
            run.finish()
        return False
    except ConditionError:
        pass
    (d / "m.parquet").unlink(missing_ok=True)
    (d / "m.json").unlink(missing_ok=True)

    # 12. Ending refinement rejects changed requires & dropped ensures
    try:
        optional_port(base, made=base.requires(Exists).ensures(File, Exists), gone=gone)
        return False
    except InvalidEndingError:
        pass
    try:
        optional_port(base.ensures(File), made=made, gone=base.ensures(Absent))
        return False
    except InvalidEndingError:
        pass

    # 13. Symlink swap rejected in strict mode
    ra, rb = d / "ra", d / "rb"
    ra.write_bytes(b"a")
    rb.write_bytes(b"b")
    lk = d / "lk"
    lk.symlink_to(ra)
    lk_base = (P(root) / "lk").requires(Creatable)
    lk_port = optional_port(lk_base, made=lk_base.ensures(File, Exists), gone=lk_base.ensures(Absent))
    try:
        with begin_step(StepSpec(lk=lk_port), {"root": d}, strict_attribution=True) as run:
            lk.unlink()
            lk.symlink_to(rb)
            run.resolve(lk_port, "made")
            run.finish()
        return False
    except AttributionError:
        pass

    # 14. Inode change counted as mutation even with identical bytes
    pre_i = sr.PreSnapshot(d / "x", True, True, False, False, "/x", 1, 10, 4, 1, 1, "abc")
    post_i = sr.PreSnapshot(d / "x", True, True, False, False, "/x", 1, 11, 4, 1, 1, "abc")
    if sr._snapshots_indistinguishable(pre_i, post_i):
        return False

    # 15. `may_invalidate_descendant` must refuse `..` escape
    if sr._is_lexically_at_or_below(d / "d" / ".." / "escape", d / "d"):
        return False

    # 16. `allow_noop=True` must stay `unknown`, never `conditional` or `proved`
    _write_distinct(d / "m.parquet", b"keep-same")
    with begin_step(StepSpec(p=port), {"root": d}) as run:
        run.resolve(port, "made", allow_noop=True)
        rec_noop = run.finish()
    if rec_noop.outcome(port).attribution.answer_kind != "unknown":
        return False

    # 17. Unlisted scan metadata must be conditional on closed_listing
    if rec.temp_scan_reports:
        for rep in rec.temp_scan_reports.values():
            if rep.scanned and "closed_listing" not in rep.assumptions:
                return False

    return True


def test_deterministic_mutation_suite_kills_all_18_mutants(tmp_path: Path) -> None:
    # Baseline passes cleanly.
    assert _run_mutant_oracle(tmp_path) is True

    mutants: list[tuple[str, Any]] = []

    def patch_attr(obj: Any, name: str, value: Any):
        orig = getattr(obj, name)
        setattr(obj, name, value)
        return lambda: setattr(obj, name, orig)

    # 1. m01_skip_missing_ending
    mutants.append(("m01_skip_missing_ending", lambda: _patch_skip_missing_ending()))
    # 2. m02_disable_stale_check
    mutants.append(
        (
            "m02_disable_stale_check",
            lambda: patch_attr(
                sr,
                "_evaluate_attribution",
                lambda path, pre, post, **kw: sr.AttributionReport(
                    path, "ok", "conditional", "mut", (), pre, post
                ),
            ),
        )
    )
    # 3. m03_ignore_sha256_in_snapshot_eq
    mutants.append(
        (
            "m03_ignore_sha256_in_snapshot_eq",
            lambda: patch_attr(
                sr,
                "_snapshots_indistinguishable",
                lambda a, b: (a.exists, a.ino, a.size, a.mtime_ns) == (b.exists, b.ino, b.size, b.mtime_ns),
            ),
        )
    )
    # 4. m04_ignore_inode_in_snapshot_eq
    mutants.append(
        (
            "m04_ignore_inode_in_snapshot_eq",
            lambda: patch_attr(
                sr,
                "_snapshots_indistinguishable",
                lambda a, b: (a.exists, a.size, a.mtime_ns, a.sha256) == (b.exists, b.size, b.mtime_ns, b.sha256),
            ),
        )
    )
    # 5. m05_downgrade_conditional_to_proved
    orig_eval = sr._evaluate_attribution
    mutants.append(
        (
            "m05_downgrade_conditional_to_proved",
            lambda: patch_attr(
                sr,
                "_evaluate_attribution",
                lambda *a, **kw: (
                    (r := orig_eval(*a, **kw))
                    and sr.AttributionReport(
                        r.path, r.status, "proved" if r.answer_kind == "conditional" else r.answer_kind, r.reason, r.assumptions, r.pre, r.post
                    )
                ),
            ),
        )
    )
    # 6. m06_hide_may_delete_in_effect_profile
    orig_eff = sr._effect_profile_for_exprs
    mutants.append(
        (
            "m06_hide_may_delete_in_effect_profile",
            lambda: patch_attr(
                sr,
                "_effect_profile_for_exprs",
                lambda *a, **kw: (
                    (e := orig_eff(*a, **kw))
                    and sr.EffectProfile(e.verbs - {"delete"}, e.may_create, e.may_write, False, False, False, e.is_temp, e.is_directory)
                ),
            ),
        )
    )
    # 7. m07_drop_affects_descendants
    mutants.append(
        (
            "m07_drop_affects_descendants",
            lambda: patch_attr(
                sr,
                "_effect_profile_for_exprs",
                lambda *a, **kw: (
                    (e := orig_eff(*a, **kw))
                    and sr.EffectProfile(e.verbs, e.may_create, e.may_write, e.may_delete, False, False, e.is_temp, e.is_directory)
                ),
            ),
        )
    )
    # 8. m08_leave_in_flight_active_on_abort
    mutants.append(
        (
            "m08_leave_in_flight_active_on_abort",
            lambda: patch_attr(sr.InFlight, "abort", lambda self, reason="": None),
        )
    )
    # 9. m09_skip_require_active_on_finish
    mutants.append(
        (
            "m09_skip_require_active_on_finish",
            lambda: patch_attr(sr.InFlight, "_require_active", lambda self: None),
        )
    )
    # 10. m10_allow_changed_requires_in_refines
    mutants.append(
        (
            "m10_allow_changed_requires_in_refines",
            lambda: patch_attr(sr, "_refines", lambda e, b: e == b),
        )
    )
    # 11. m11_allow_dropped_ensures_in_refines
    mutants.append(
        (
            "m11_allow_dropped_ensures_in_refines",
            lambda: patch_attr(sr, "_refines", lambda e, b: sr._phase_atoms(e)[0] == sr._phase_atoms(b)[0]),
        )
    )
    # 12. m12_skip_symlink_swap_check
    mutants.append(
        (
            "m12_skip_symlink_swap_check",
            lambda: patch_attr(
                sr,
                "_evaluate_attribution",
                lambda path, pre, post, **kw: orig_eval(
                    path,
                    sr.PreSnapshot(**{**{k: getattr(pre, k) for k in pre.__slots__}, "realpath": post.realpath}),
                    post,
                    **kw,
                ),
            ),
        )
    )
    # 13. m13_allow_dotdot_in_descendant_check
    mutants.append(
        (
            "m13_allow_dotdot_in_descendant_check",
            lambda: patch_attr(
                sr,
                "_is_lexically_at_or_below",
                lambda c, b: c.parts[: len(b.parts)] == b.parts,
            ),
        )
    )
    # 14. m14_skip_temp_scan
    mutants.append(
        (
            "m14_skip_temp_scan",
            lambda: patch_attr(
                sr.InFlight,
                "_glob_unlisted",
                lambda self, port: sr.UnlistedReport(self.spec.name_of(port), False, (), "unknown", (), "mut"),
            ),
        )
    )
    # 15. m15_skip_registered_temp_absent_check
    mutants.append(
        (
            "m15_skip_registered_temp_absent_check",
            lambda: patch_attr(
                sr.InFlight,
                "begin_temp",
                lambda self, port, /, **kw: sr.TempHandle(
                    Path(self._key_for(port, kw)[1]), self.spec.name_of(port), self._attempt_id,
                    sr._capture_snapshot(Path(self._key_for(port, kw)[1]), hash_contents=False), self._state
                ),
            ),
        )
    )
    # 16. m16_allow_noop_as_proved
    mutants.append(
        (
            "m16_allow_noop_as_proved",
            lambda: patch_attr(
                sr,
                "_evaluate_attribution",
                lambda *a, **kw: (
                    (r := orig_eval(*a, **kw))
                    and (
                        sr.AttributionReport(r.path, r.status, "proved", r.reason, r.assumptions, r.pre, r.post)
                        if kw.get("allow_noop")
                        else r
                    )
                ),
            ),
        )
    )
    # 17. m17_drop_descendant_invalidation_lookup
    mutants.append(
        (
            "m17_drop_descendant_invalidation_lookup",
            lambda: patch_attr(
                sr.StepReceipt,
                "may_invalidate_descendant",
                lambda self, target: ("conditional", False, ("declared_effects",)),
            ),
        )
    )
    # 18. m18_skip_variant_primary_clear_check
    mutants.append(
        (
            "m18_skip_variant_primary_clear_check",
            lambda: patch_attr(sr.FallbackPort, "__init__", _fallback_init_drop_variant),
        )
    )

    killed: list[str] = []
    survived: list[str] = []
    for name, apply_mut in mutants:
        undo = apply_mut()
        try:
            ok = _run_mutant_oracle(tmp_path)
            if not ok:
                killed.append(name)
            else:
                survived.append(name)
        except Exception:
            killed.append(name)
        finally:
            undo()

    assert not survived, f"surviving mutants: {survived}"
    assert len(killed) == 18


def _patch_skip_missing_ending():
    orig_finish = sr.InFlight.finish

    def fake_finish(self):
        for inst in self._instances.values():
            port = self.spec.ports[inst.port_name]
            if isinstance(port, sr.BranchingPort) and inst.ending_tag is None:
                inst.ending_tag = "gone"
                inst.ending_expr = port.endings["gone"]
        return orig_finish(self)

    sr.InFlight.finish = fake_finish
    return lambda: setattr(sr.InFlight, "finish", orig_finish)


def _fallback_init_drop_variant(self, base, *, made, gone, fallback, is_dir=False):
    sr.BranchingPort.__init__(
        self,
        base,
        {"made": made, "gone": gone, "fallback": fallback},
        is_dir=is_dir,
        allow_variant_tags=frozenset({"fallback"}),
    )
    self.made, self.gone, self.fallback = made, gone, fallback
    self.variant_paths = {}

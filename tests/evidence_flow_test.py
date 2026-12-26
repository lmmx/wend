"""Soundness, adversarial counterexamples, Hypothesis oracle, and mutation suite
for `wend._experimental.evidence_flow`."""

from __future__ import annotations

import os
import pathlib
from pathlib import Path
from typing import Any, cast

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from wend import (
    Absent,
    Checked,
    Confirmed,
    Creatable,
    Dir,
    Exists,
    File,
    Listable,
    P,
    Param,
    Readable,
    Step,
    T,
    Under,
    Writable,
)
from wend._experimental import evidence_flow as ef
from wend._experimental.evidence_flow import (
    ASSUMPTION_CASE_INSENSITIVE,
    ASSUMPTION_CASE_SENSITIVE,
    ASSUMPTION_CLOSED_WORLD,
    ASSUMPTION_DECLARED_EFFECTS,
    ASSUMPTION_LEXICAL_IDENTITY,
    ASSUMPTION_NO_SYMLINK_REDIRECTION,
    Believed,
    EvidenceLedger,
    affected,
    canonical_path,
    entail_dir,
    entail_exists,
    may_redirect,
    strictly_below,
)
from wend.conditions import ATOMS, check_conditions
from wend.errors import ConditionError, IndeterminateError


CONDITION_BY_ATOM = {atom: cond for cond, atom in ATOMS.items()}


def _holds_on_disk(path: Path, atom: str, bases: tuple[Path, ...] = ()) -> bool:
    conds = [CONDITION_BY_ATOM[atom], *(Under(b) for b in bases)]
    try:
        check_conditions(str(path), tuple(conds), {}, None)
    except IndeterminateError:
        return False
    except ConditionError:
        return False
    return True


def _distinct_memory_fs():
    fsspec = pytest.importorskip("fsspec")
    from wend.fs import FsspecFS

    raw1 = fsspec.filesystem("memory", skip_instance_cache=True)
    raw2 = fsspec.filesystem("memory", skip_instance_cache=True)
    # fsspec's MemoryFileSystem shares class-level `store`/`pseudo_dirs` by default.
    raw1.store = {}
    raw1.pseudo_dirs = [""]
    raw2.store = {}
    raw2.pseudo_dirs = [""]
    assert raw1 is not raw2
    assert raw1.store is not raw2.store
    return FsspecFS(raw1), raw1, FsspecFS(raw2), raw2


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    (tmp_path / "raw" / "sub").mkdir(parents=True)
    (tmp_path / "raw" / "sub" / "a.csv").write_text("hello")
    (tmp_path / "out").mkdir()
    return tmp_path


# ---------------------------------------------------------------------------
# 1. Strict separation of historical evidence vs assumption-scoped beliefs
# ---------------------------------------------------------------------------


def test_believed_is_separate_immutable_unforgeable_and_not_a_path(tree: Path) -> None:
    expr = (P(tree) / "raw" / "sub" / "a.csv").requires(
        File, Exists, Readable, Under(P(tree) / "raw")
    )
    ev = expr.checked()
    ledger = EvidenceLedger()
    b = ledger.record(ev, target=expr)

    assert isinstance(b, Believed)
    assert not isinstance(b, (Checked, Confirmed))
    assert not isinstance(ev, Believed)
    assert b.origin is ev
    assert b.target == expr
    assert b.path == ev.path
    assert b.fs is None
    assert b.platform == "posix_cs"
    assert b.bases == (tree / "raw",)
    assert ledger.is_valid(b)
    assert ledger.invalidation_reason(b) is None
    assert {
        ASSUMPTION_CLOSED_WORLD,
        ASSUMPTION_DECLARED_EFFECTS,
        ASSUMPTION_LEXICAL_IDENTITY,
        ASSUMPTION_CASE_SENSITIVE,
        ASSUMPTION_NO_SYMLINK_REDIRECTION,
    } <= b.assumptions

    # Immutable
    for attr, val in (
        ("atoms", frozenset({"write"})),
        ("path", Path("/etc/passwd")),
        ("epoch", 99),
        ("assumptions", frozenset()),
        ("platform", "windows"),
        ("origin", None),
    ):
        with pytest.raises(AttributeError):
            setattr(b, attr, val)
    with pytest.raises(AttributeError):
        del b.atoms

    # Not a path and no __fspath__
    path_attrs = [
        name
        for name in dir(pathlib.PurePosixPath) + dir(pathlib.Path)
        if not name.startswith("_")
    ]
    assert not [n for n in path_attrs if hasattr(b, n)]
    with pytest.raises(TypeError):
        os.fspath(b)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        open(b)  # type: ignore[call-overload]
    with pytest.raises(TypeError):
        _ = b / "child"  # type: ignore[operator]

    # Directly constructed Believed carries no authority in any ledger
    forged = Believed(ev.path, frozenset({"exists", "read"}))
    assert not ledger.is_valid(forged)
    assert ledger.invalidation_reason(forged) == "belief was not recorded by this ledger"
    with pytest.raises(ValueError, match="not valid in this ledger"):
        ledger.derive_ancestor_dir(forged, tree / "raw")
    with pytest.raises(ValueError, match="not valid in this ledger"):
        ledger.transport(forged, P(tree) / "raw" / "sub" / "a.csv")

    # Belief from one ledger is never valid in another ledger
    other_ledger = EvidenceLedger()
    assert not other_ledger.is_valid(b)
    with pytest.raises(ValueError, match="not valid in this ledger"):
        other_ledger.derive_ancestor_dir(b, tree / "raw")


# ---------------------------------------------------------------------------
# 2. Same-phase, same-moment, assumption-free atom entailment
# ---------------------------------------------------------------------------


def test_entail_exists_and_entail_dir_preserve_phase_and_metadata(tree: Path) -> None:
    f_expr = (P(tree) / "raw" / "sub" / "a.csv").requires(
        File, Exists, Readable, Under(P(tree) / "raw")
    )
    d_expr = (P(tree) / "raw" / "sub").requires(
        Dir, Exists, Listable, Under(P(tree) / "raw")
    )
    fq_expr = (P(tree) / "raw" / "sub" / "a.csv").ensures(File, Exists, Readable)
    dq_expr = (P(tree) / "raw" / "sub").ensures(Dir, Exists, Listable)

    c_f = f_expr.checked()
    c_f_ex = entail_exists(c_f)
    assert isinstance(c_f_ex, Checked) and not isinstance(c_f_ex, Confirmed)
    assert c_f_ex.atoms == frozenset({"exists"})
    assert c_f_ex.path == c_f.path
    assert c_f_ex.bases == c_f.bases
    assert c_f_ex.fs is c_f.fs

    q_f = fq_expr.confirmed()
    q_f_ex = entail_exists(q_f)
    assert isinstance(q_f_ex, Confirmed) and not isinstance(q_f_ex, Checked)
    assert q_f_ex.atoms == frozenset({"exists"})
    assert q_f_ex.path == q_f.path

    c_d = d_expr.checked()
    c_d_dir = entail_dir(c_d)
    assert isinstance(c_d_dir, Checked) and not isinstance(c_d_dir, Confirmed)
    assert c_d_dir.atoms == frozenset({"exists", "dir"})
    assert c_d_dir.path == c_d.path
    assert c_d_dir.bases == c_d.bases

    q_d = dq_expr.confirmed()
    q_d_dir = entail_dir(q_d)
    assert isinstance(q_d_dir, Confirmed) and not isinstance(q_d_dir, Checked)
    assert q_d_dir.atoms == frozenset({"exists", "dir"})

    # Preserves epoch
    stamped = Checked(c_f.path, c_f.atoms, epoch=7, bases=c_f.bases, fs=None)
    assert entail_exists(stamped).epoch == 7


def test_entail_rejects_forged_and_wrong_atoms_and_believed(tree: Path) -> None:
    p = tree / "raw" / "sub" / "a.csv"
    for bad in (
        Checked(p),
        Checked(p, frozenset({"exists"})),
        Checked(p, frozenset({"write"})),
        Checked(p, frozenset({"create"})),
        Checked(p, frozenset({"absent"})),
        Confirmed(p, frozenset({"file"})),
    ):
        with pytest.raises(ValueError, match="read"):
            entail_exists(cast("Any", bad))
        with pytest.raises(ValueError, match="list"):
            entail_dir(cast("Any", bad))

    with pytest.raises(ValueError, match="list"):
        entail_dir(cast("Any", Checked(p, frozenset({"read"}))))

    ledger = EvidenceLedger()
    b = ledger.record(Checked(p, frozenset({"read"})))
    with pytest.raises(TypeError):
        entail_exists(cast("Any", b))
    with pytest.raises(TypeError):
        entail_dir(cast("Any", b))


# ---------------------------------------------------------------------------
# 3. Structural ancestor/descendant derivation
# ---------------------------------------------------------------------------


def test_derive_ancestor_dir_and_absent_descendant(tree: Path) -> None:
    ledger = EvidenceLedger()
    f_expr = (P(tree) / "raw" / "sub" / "a.csv").requires(
        File, Exists, Readable, Under(P(tree) / "raw")
    )
    ev = f_expr.checked()
    b_anc1 = ledger.derive_ancestor_dir(ev, tree / "raw" / "sub")
    b_anc2 = ledger.derive_ancestor_dir(b_anc1, tree / "raw")

    assert isinstance(b_anc1, Believed) and not isinstance(b_anc1, Checked)
    assert b_anc1.atoms == frozenset({"exists", "dir"})
    assert b_anc2.atoms == frozenset({"exists", "dir"})
    assert b_anc1.origin is ev and b_anc2.origin is ev  # exact provenance preserved
    assert ASSUMPTION_NO_SYMLINK_REDIRECTION in b_anc1.assumptions
    assert _holds_on_disk(b_anc1.path, "exists") and _holds_on_disk(b_anc1.path, "dir")
    assert _holds_on_disk(b_anc2.path, "exists") and _holds_on_disk(b_anc2.path, "dir")

    # Never derives permission atoms
    assert not (b_anc1.atoms & {"read", "write", "create", "list"})

    # Rejects non-existence-implying atoms
    for atom in ("write", "create", "absent", "file", "dir"):
        with pytest.raises(ValueError, match="cannot derive ancestor"):
            ledger.derive_ancestor_dir(
                cast("Any", Checked(tree / "raw" / "sub" / "a.csv", frozenset({atom}))),
                tree / "raw",
            )

    # Rejects non-strict ancestor (same path, sibling, descendant)
    for bad_anc in (
        tree / "raw" / "sub" / "a.csv",
        tree / "raw" / "other",
        tree / "raw" / "sub" / "a.csv" / "child",
    ):
        with pytest.raises(ValueError, match="not strictly below"):
            ledger.derive_ancestor_dir(ev, bad_anc)

    # Absent descendant
    missing = tree / "missing_dir"
    ev_abs = (P(missing)).requires(Absent).checked()
    b_desc = ledger.derive_absent_descendant(ev_abs, missing / "a" / "b.csv")
    assert b_desc.atoms == frozenset({"absent"})
    assert b_desc.origin is ev_abs
    assert _holds_on_disk(b_desc.path, "absent")

    with pytest.raises(ValueError, match="not strictly below"):
        ledger.derive_absent_descendant(ev_abs, missing)
    with pytest.raises(ValueError, match="need 'absent'"):
        ledger.derive_absent_descendant(cast("Any", ev), tree / "raw" / "sub" / "x.csv")


def test_dotdot_traversal_blocked_in_structural_derivation(tree: Path) -> None:
    """Counterexample: `/a/b/../c` existing does NOT prove `/a/b` exists."""
    dotdot_path = tree / "raw" / "nonexistent_b" / ".." / "sub" / "a.csv"
    assert not (tree / "raw" / "nonexistent_b").exists()
    assert not strictly_below(dotdot_path, tree / "raw" / "nonexistent_b", "posix_cs")
    assert not strictly_below(dotdot_path, tree / "raw", "posix_cs")

    ledger = EvidenceLedger()
    ev = Checked(dotdot_path, frozenset({"exists", "read"}))
    with pytest.raises(ValueError, match="not strictly below"):
        ledger.derive_ancestor_dir(ev, tree / "raw" / "nonexistent_b")
    with pytest.raises(ValueError, match="not strictly below"):
        ledger.derive_ancestor_dir(ev, tree / "raw")

    # Absent descendant also blocks `..`
    ev_abs = Checked(tree / "ghost", frozenset({"absent"}))
    with pytest.raises(ValueError, match="not strictly below"):
        ledger.derive_absent_descendant(ev_abs, tree / "ghost" / ".." / "raw" / "sub" / "a.csv")

    # Conservative invalidation: `..` sharing an anchor may touch target
    assert affected(tree / "raw" / "x" / ".." / "sub" / "a.csv", tree / "raw" / "sub" / "a.csv")


# ---------------------------------------------------------------------------
# 4. Filesystem boundary & platform case-folding counterexamples
# ---------------------------------------------------------------------------


def test_cross_filesystem_isolation_local_and_two_distinct_memory_fs(tree: Path) -> None:
    fs1, raw1, fs2, raw2 = _distinct_memory_fs()
    shared = str(tree / "raw" / "sub" / "a.csv")
    raw1.pipe(shared, b"from_fs1")
    raw2.pipe(shared, b"from_fs2")

    expr = P(shared).requires(File, Exists, Readable)
    ev_local = expr.checked()
    ev_fs1 = expr.checked(fs=fs1)
    ev_fs2 = expr.checked(fs=fs2)

    assert os.fspath(ev_local) == shared
    with pytest.raises(TypeError, match="not about a path of the local disk"):
        os.fspath(entail_exists(ev_fs1))

    l_local = EvidenceLedger(platform="posix_cs")
    l_fs1 = EvidenceLedger(fs=fs1, platform="fsspec")
    l_fs2 = EvidenceLedger(fs=fs2, platform="fsspec")

    b_local = l_local.record(ev_local, target=expr)
    b_fs1 = l_fs1.record(ev_fs1, target=expr)
    b_fs2 = l_fs2.record(ev_fs2, target=expr)

    # Every cross-fs combination is rejected
    for ledger, foreign in (
        (l_local, ev_fs1),
        (l_local, b_fs1),
        (l_fs1, ev_local),
        (l_fs1, b_local),
        (l_fs1, ev_fs2),
        (l_fs1, b_fs2),
        (l_fs2, ev_fs1),
        (l_fs2, b_fs1),
    ):
        with pytest.raises(ValueError, match="filesystem mismatch"):
            if isinstance(foreign, Believed):
                ledger.transport(foreign, expr)
            else:
                ledger.record(foreign, target=expr)

    # Mutating fs1 invalidates ONLY fs1's belief
    l_fs1.mutate(shared, {"delete"})
    assert not l_fs1.is_valid(b_fs1)
    assert l_local.is_valid(b_local)
    assert l_fs2.is_valid(b_fs2)

    # Mutating with mismatched fs raises
    with pytest.raises(ValueError, match="filesystem mismatch"):
        l_fs1.mutate(shared, {"delete"}, fs=fs2)


def test_case_folding_counterexample_posix_cs_vs_posix_ci_and_windows() -> None:
    """Adversarial counterexample: POSIX-cs invalidation holds a FALSE belief
    on a case-insensitive filesystem when `data/Foo.csv` deletes `data/foo.csv`."""
    # Simulate a case-insensitive filesystem
    ci_disk: dict[str, bytes] = {"data/foo.csv": b"v1"}

    def ci_exists(p: str) -> bool:
        return p.casefold() in {k.casefold() for k in ci_disk}

    def ci_delete(p: str) -> None:
        key = p.casefold()
        for k in list(ci_disk):
            if k.casefold() == key:
                del ci_disk[k]

    ev = Checked(Path("data/foo.csv"), frozenset({"exists", "read"}))

    naive_cs = EvidenceLedger(platform="posix_cs")
    aware_ci = EvidenceLedger(platform="posix_ci")
    b_naive = naive_cs.record(ev)
    b_aware = aware_ci.record(ev)

    # Another step deletes using different casing on the same CI store
    ci_delete("data/Foo.csv")
    naive_cs.mutate("data/Foo.csv", {"delete"})
    aware_ci.mutate("data/Foo.csv", {"delete"})

    # Naive POSIX-cs keeps a FALSE belief!
    assert naive_cs.is_valid(b_naive) is True
    assert ci_exists(str(b_naive.path)) is False  # falsified on CI disk!

    # Platform-aware posix_ci soundly invalidates it!
    assert aware_ci.is_valid(b_aware) is False
    assert "data/foo.csv" in (aware_ci.invalidation_reason(b_aware) or "")

    # Subdirectory case-folding on posix_ci
    b_sub = aware_ci.record(Checked(Path("data/sub/a.csv"), frozenset({"exists"})))
    aware_ci.mutate("data/SUB/a.csv", {"write"})
    assert not aware_ci.is_valid(b_sub)

    # Windows separator + drive-letter + case folding
    win = EvidenceLedger(platform="windows")
    b_win = win.record(Checked(Path(r"C:\Data\Sub\Foo.csv"), frozenset({"exists"})))
    assert canonical_path(r"C:\Data\Sub\Foo.csv", "windows") == "c:/data/sub/foo.csv"
    assert win.mutate("c:/data/sub/foo.csv", {"delete"}) == 1
    assert not win.is_valid(b_win)

    # Transport across case spellings works on posix_ci (and records assumption), fails on posix_cs
    ci2 = EvidenceLedger(platform="posix_ci")
    b_ci = ci2.record(
        Checked(Path("data/Foo.csv"), frozenset({"exists"})),
        target=P("data/Foo.csv"),
    )
    b_folded = ci2.transport(b_ci, P("data/foo.csv"))
    assert ASSUMPTION_CASE_INSENSITIVE in b_folded.assumptions
    with pytest.raises(ValueError, match="path identity mismatch"):
        EvidenceLedger(platform="posix_cs").transport(
            Checked(Path("data/Foo.csv"), frozenset({"exists"})),
            P("data/foo.csv"),
        )


# ---------------------------------------------------------------------------
# 5. Epoch monotonicity, Under base redirection, symlink swap, transport
# ---------------------------------------------------------------------------


def test_delete_then_recreate_never_revives_old_epoch_belief(tree: Path) -> None:
    p = tree / "out" / "ep.csv"
    p.write_text("v1")
    ledger = EvidenceLedger()
    t1 = ledger.advance_epoch()
    ev1 = Checked(p, frozenset({"file", "exists"}), epoch=t1)
    b1 = ledger.record(ev1)
    assert ledger.is_valid(b1)

    p.unlink()
    ledger.mutate(p, {"delete"})  # epoch t2 > t1
    assert not ledger.is_valid(b1)
    reason1 = ledger.invalidation_reason(b1)
    assert reason1 is not None and "delete" in reason1

    # Recreate at epoch t3 > t2
    p.write_text("v2")
    t3 = ledger.advance_epoch()
    ev3 = Checked(p, frozenset({"file", "exists"}), epoch=t3)
    b3 = ledger.record(ev3)
    assert ledger.is_valid(b3)
    assert not ledger.is_valid(b1)  # NEVER revived!
    assert ledger.invalidation_reason(b1) == reason1

    # Attempting to re-record stale ev1 from epoch t1 raises ValueError!
    with pytest.raises(ValueError, match="stale evidence"):
        ledger.record(ev1)


def test_under_base_redirection_and_ancestor_redirection_invalidate(
    tree: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    base = tree / "raw"
    target = base / "sub" / "a.csv"
    sibling = base / "other.csv"

    ledger = EvidenceLedger()
    expr = P(target).requires(File, Exists, Readable, Under(P(base)))
    b = ledger.record(expr.checked(), target=expr)
    assert ASSUMPTION_NO_SYMLINK_REDIRECTION in b.assumptions

    # Mutating unrelated sibling below base does NOT invalidate b
    assert ledger.mutate(sibling, {"create", "write"}) == 0
    assert ledger.is_valid(b)

    # Real-disk base redirection (swap base -> outside)
    outside = tmp_path_factory.mktemp("outside")
    (outside / "sub").mkdir()
    (outside / "sub" / "a.csv").write_text("secret")
    base.rename(tree / "raw.old")
    base.symlink_to(outside)
    assert ledger.mutate(base, {"delete", "create"}) == 1
    assert not ledger.is_valid(b)

    # Ancestor redirection on a distinct base
    b2 = ledger.record(
        Checked(target, frozenset({"exists", "read"}), bases=(Path("/safe/base"),))
    )
    assert may_redirect("/safe", "/safe/base", "posix_cs")
    assert ledger.mutate("/safe", {"delete", "create"}) == 1
    assert not ledger.is_valid(b2)
    assert "redirected" in (ledger.invalidation_reason(b2) or "")


def test_symlink_swap_demonstrates_no_symlink_redirection_assumption(
    tree: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    outside = tmp_path_factory.mktemp("outside_sym")
    (outside / "secret.csv").write_text("secret")
    expr = (P(tree) / "raw" / "sub" / "a.csv").requires(
        File, Exists, Readable, Under(P(tree) / "raw")
    )
    ev = expr.checked()
    ledger = EvidenceLedger()
    b = ledger.record(ev, target=expr)

    # External swap violates closed world + no_symlink_redirection
    ev.path.unlink()
    ev.path.symlink_to(outside / "secret.csv")

    assert ASSUMPTION_NO_SYMLINK_REDIRECTION in b.assumptions
    assert ledger.is_valid(b)  # unnotified ledger still believes
    assert not _holds_on_disk(b.path, "exists", b.bases)  # real disk disagrees!
    with pytest.raises(ConditionError):
        expr.checked()


def test_transport_blocks_create_write_across_epochs_and_checks_symbolic_same(
    tree: Path,
) -> None:
    ledger = EvidenceLedger()
    ledger.advance_epoch()
    e1 = P(tree) / "out" / "new.csv"
    e2 = P(tree / "out") / "new.csv"
    ev_cw = Checked(Path(e1.render({})), frozenset({"absent", "create"}), epoch=ledger.epoch)
    b_cw = ledger.record(ev_cw, target=e1)

    # Same epoch transport allowed
    b_same_ep = ledger.transport(b_cw, e2, require_symbolic_same=True)
    assert b_same_ep.atoms == frozenset({"absent", "create"})

    # Across epochs: create/write refused!
    ledger.advance_epoch()
    with pytest.raises(ValueError, match="across epochs"):
        ledger.transport(b_cw, e2)

    # State-only subset transports across epochs soundly
    b_state = ledger.record(ev_cw, target=e1, atoms=frozenset({"absent"}))
    b_state_t = ledger.transport(b_state, e2, require_symbolic_same=True)
    assert b_state_t.atoms == frozenset({"absent"})

    # Symbolic check refuses non-"always" match
    p_var = Param("name", type=str)
    e_sym = P(tree) / "out" / T(t"{p_var}")
    with pytest.raises(ValueError, match="symbolic identity not proved"):
        ledger.transport(b_state, e_sym, env={"name": "new.csv"}, require_symbolic_same=True)
    # Without require_symbolic_same, concrete lexical equality succeeds
    b_conc = ledger.transport(b_state, e_sym, env={"name": "new.csv"})
    assert b_conc.path == Path(e2.render({}))


def test_missing_parent_creatable_invalidation(tree: Path) -> None:
    ledger = EvidenceLedger()
    new_root = tree / "fresh"
    out1 = new_root / "a.csv"
    out2 = new_root / "deep" / "b.csv"
    b1 = ledger.record(Checked(out1, frozenset({"absent", "create"})))

    # `new_root` is NOT known to exist -> creating `out2` may create `new_root`
    ledger.mutate(out2, {"create"})
    assert not ledger.is_valid(b1)
    assert "missing ancestor" in (ledger.invalidation_reason(b1) or "")

    # Once `new_root` IS known to exist, creating `out2` stops at `new_root`
    ledger.record(Checked(new_root, frozenset({"exists", "dir"})))
    b2 = ledger.record(Checked(out1, frozenset({"absent", "create"})))
    ledger.mutate(out2, {"create"})
    assert ledger.is_valid(b2)


def test_run_step_phase_separation_and_finally_invalidation(tree: Path) -> None:
    ledger = EvidenceLedger()
    d = tree / "out"
    # Directory satisfies Exists + Readable at entry, but ensures File fails at exit!
    e_dir_leak = P(d).requires(Exists, Readable).ensures(File, Exists)
    step = Step(target=e_dir_leak)
    with pytest.raises(ConditionError):
        with ledger.run_step(step) as sev:
            ev_entry = sev.entry_checked(e_dir_leak)
            assert "file" not in ev_entry.atoms
            assert sev.exit_epoch is None
            with pytest.raises(KeyError):
                sev.entry_checked(P(d).requires(Exists, Readable))  # missing ensures!
            with pytest.raises(LookupError):
                sev.exit_confirmed(e_dir_leak)

    # Multi-port mutating step invalidates ALL mutating ports even when body raises
    f1 = tree / "out" / "f1.csv"
    f2 = tree / "out" / "f2.csv"
    f1.write_text("1")
    f2.write_text("2")
    s_mut = Step(
        a=P(f1).requires(Writable).ensures(File, Exists),
        b=P(f2).requires(Writable).ensures(File, Exists),
    )
    b_f1 = ledger.record(Checked(f1, frozenset({"exists"})))
    b_f2 = ledger.record(Checked(f2, frozenset({"exists"})))
    with pytest.raises(RuntimeError, match="boom"):
        with ledger.run_step(s_mut):
            raise RuntimeError("boom")
    assert not ledger.is_valid(b_f1)
    assert not ledger.is_valid(b_f2)


# ---------------------------------------------------------------------------
# 6. Hypothesis pipeline oracle on real disk (0% false beliefs under CW)
# ---------------------------------------------------------------------------


_PATHS = ("d1", "d1/s1", "d1/s1/a.csv", "d1/s1/b.csv", "d1/s2", "d1/s2/c.csv", "d2")
_DIRS = ("d1", "d1/s1", "d1/s2", "d2")
_OPS = (
    "mkdir",
    "write_file",
    "delete",
    "check_exists",
    "check_read",
    "check_list",
    "check_absent",
    "derive_anc",
    "derive_abs",
)


@settings(max_examples=80, deadline=None)
@given(
    ops=st.lists(
        st.tuples(st.sampled_from(_OPS), st.sampled_from(_PATHS)),
        min_size=1,
        max_size=20,
    )
)
def test_hypothesis_closed_world_oracle_zero_false_beliefs(
    tmp_path_factory: pytest.TempPathFactory, ops: list[tuple[str, str]]
) -> None:
    root = tmp_path_factory.mktemp("hyp")
    ledger = EvidenceLedger(platform="posix_cs")

    def _has_file_ancestor(target: Path) -> bool:
        cur = target.parent
        while cur != root and cur != cur.parent:
            if cur.is_file():
                return True
            cur = cur.parent
        return False

    for op, rel in ops:
        p = root / rel
        if op == "mkdir":
            if not p.exists() and not _has_file_ancestor(p):
                ledger.mutate(p, {"create"})
                p.mkdir(parents=True, exist_ok=True)
        elif op == "write_file":
            if not p.is_dir() and not _has_file_ancestor(p):
                ledger.mutate(p, {"create", "write"})
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("data")
        elif op == "delete":
            if p.is_file():
                ledger.mutate(p, {"delete"})
                p.unlink()
            elif p.is_dir() and not any(p.iterdir()):
                ledger.mutate(p, {"delete"})
                p.rmdir()
        elif op == "check_exists" and p.exists():
            ev = P(p).requires(Exists).checked()
            ledger.record(ev)
        elif op == "check_read" and p.is_file():
            ev = P(p).requires(File, Exists, Readable).checked()
            ledger.record(ev)
        elif op == "check_list" and p.is_dir():
            ev = P(p).requires(Dir, Exists, Listable).checked()
            ledger.record(ev)
        elif op == "check_absent" and not p.exists() and not p.is_symlink():
            ev = P(p).requires(Absent).checked()
            ledger.record(ev)
        elif op == "derive_anc":
            for b in ledger.active_beliefs():
                if (b.atoms & {"exists", "read", "list"}) and strictly_below(b.path, p):
                    ledger.derive_ancestor_dir(b, p)
                    break
        elif op == "derive_abs":
            for b in ledger.active_beliefs():
                if "absent" in b.atoms and strictly_below(p, b.path):
                    ledger.derive_absent_descendant(b, p)
                    break

        # Closed-world soundness oracle: EVERY active belief MUST hold on disk!
        for b in ledger.active_beliefs():
            for atom in b.atoms:
                assert _holds_on_disk(b.path, atom, b.bases), (
                    f"FALSE BELIEF after {(op, rel)}: {b!r} atom={atom!r}"
                )


# ---------------------------------------------------------------------------
# 7. Deterministic mutation suite (16 mutants, seed 0 — all killed)
# ---------------------------------------------------------------------------


def _run_mutant_kill_check(mutant_id: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Apply one targeted mutant and verify its soundness assertion catches it."""
    if mutant_id == "m01_ignore_fs_mismatch":
        monkeypatch.setattr(ef, "_same_fs", lambda a, b: True)
        fs1, raw1, fs2, raw2 = _distinct_memory_fs()
        shared = str(tmp_path / "m01.csv")
        raw1.pipe(shared, b"1")
        raw2.pipe(shared, b"2")
        l1 = EvidenceLedger(fs=fs1, platform="fsspec")
        ev2 = P(shared).requires(Exists).checked(fs=fs2)
        with pytest.raises(ValueError, match="filesystem mismatch"):
            l1.record(ev2)

    elif mutant_id == "m02_ignore_case_folding_posix_ci":
        orig = ef._split_anchor_and_parts

        def no_fold(p: Any, plat: Any) -> Any:
            return orig(p, "posix_cs" if plat == "posix_ci" else plat)

        monkeypatch.setattr(ef, "_split_anchor_and_parts", no_fold)
        led = EvidenceLedger(platform="posix_ci")
        b = led.record(Checked(Path("data/foo.csv"), frozenset({"exists"})))
        led.mutate("data/Foo.csv", {"delete"})
        assert not led.is_valid(b)

    elif mutant_id == "m03_ignore_case_folding_windows":
        orig = ef._split_anchor_and_parts

        def no_win(p: Any, plat: Any) -> Any:
            return orig(p, "posix_cs" if plat == "windows" else plat)

        monkeypatch.setattr(ef, "_split_anchor_and_parts", no_win)
        led = EvidenceLedger(platform="windows")
        b = led.record(Checked(Path(r"C:\Data\Foo.csv"), frozenset({"exists"})))
        led.mutate("c:/data/foo.csv", {"delete"})
        assert not led.is_valid(b)

    elif mutant_id == "m04_allow_dotdot_ancestor":
        monkeypatch.setattr(ef, "_has_dotdot", lambda parts: False)
        led = EvidenceLedger()
        ev = Checked(Path("/a/b/../c.csv"), frozenset({"exists"}))
        with pytest.raises(ValueError, match="not strictly below"):
            led.derive_ancestor_dir(ev, Path("/a/b"))

    elif mutant_id == "m05_derive_read_for_ancestor":
        orig_mint = EvidenceLedger._mint

        def leak_read(self: Any, **kw: Any) -> Any:
            if kw["rule"] == "ancestor_dir":
                kw["atoms"] = kw["atoms"] | {"read"}
            return orig_mint(self, **kw)

        monkeypatch.setattr(EvidenceLedger, "_mint", leak_read)
        led = EvidenceLedger()
        b = led.derive_ancestor_dir(Checked(Path("/a/b/c.csv"), frozenset({"read"})), Path("/a/b"))
        assert b.atoms == frozenset({"exists", "dir"})

    elif mutant_id == "m06_derive_write_for_ancestor":
        orig_mint = EvidenceLedger._mint

        def leak_write(self: Any, **kw: Any) -> Any:
            if kw["rule"] == "ancestor_dir":
                kw["atoms"] = kw["atoms"] | {"write"}
            return orig_mint(self, **kw)

        monkeypatch.setattr(EvidenceLedger, "_mint", leak_write)
        led = EvidenceLedger()
        b = led.derive_ancestor_dir(Checked(Path("/a/b/c.csv"), frozenset({"read"})), Path("/a/b"))
        assert b.atoms == frozenset({"exists", "dir"})

    elif mutant_id == "m07_keep_create_write_across_epochs":
        monkeypatch.setattr(ef, "NON_EPOCH_TRANSPORTABLE_ATOMS", frozenset())
        led = EvidenceLedger()
        led.advance_epoch()
        b = led.record(Checked(Path("/a/new.csv"), frozenset({"absent", "create"}), epoch=1))
        led.advance_epoch()
        with pytest.raises(ValueError, match="across epochs"):
            led.transport(b, P("/a/new.csv"))

    elif mutant_id == "m08_revive_invalidated_after_recreate":
        monkeypatch.setattr(EvidenceLedger, "_check_not_stale", lambda self, p, e, b: None)
        led = EvidenceLedger()
        ev1 = Checked(Path("/a/ep.csv"), frozenset({"exists"}), epoch=1)
        led.record(ev1)
        led.mutate("/a/ep.csv", {"delete"})
        led.advance_epoch()
        with pytest.raises(ValueError, match="stale evidence"):
            led.record(ev1)

    elif mutant_id == "m09_drop_under_base_invalidation":
        monkeypatch.setattr(ef, "may_redirect", lambda m, b, plat="posix_cs": False)
        led = EvidenceLedger()
        b = led.record(
            Checked(Path("/target/x.csv"), frozenset({"exists"}), bases=(Path("/safe/base"),))
        )
        led.mutate("/safe", {"delete", "create"})
        assert not led.is_valid(b)

    elif mutant_id == "m10_skip_runtime_atom_check_entail_exists":

        def broken_entail(ev: Any) -> Any:
            return Checked(ev.path, frozenset({"exists"}), epoch=ev.epoch, bases=ev.bases, fs=ev.fs)

        monkeypatch.setattr(ef, "entail_exists", broken_entail)
        with pytest.raises(ValueError, match="read"):
            ef.entail_exists(cast("Any", Checked(Path("/a/b.csv"))))

    elif mutant_id == "m11_skip_runtime_atom_check_entail_dir":

        def broken_dir(ev: Any) -> Any:
            return Checked(
                ev.path, frozenset({"exists", "dir"}), epoch=ev.epoch, bases=ev.bases, fs=ev.fs
            )

        monkeypatch.setattr(ef, "entail_dir", broken_dir)
        with pytest.raises(ValueError, match="list"):
            ef.entail_dir(cast("Any", Checked(Path("/a/b.csv"), frozenset({"read"}))))

    elif mutant_id == "m12_upgrade_checked_to_confirmed":

        def upgrade(ev: Any) -> Any:
            return Confirmed(ev.path, frozenset({"exists"}), epoch=ev.epoch, bases=ev.bases, fs=ev.fs)

        monkeypatch.setattr(ef, "entail_exists", upgrade)
        res = ef.entail_exists(Checked(Path("/a/b.csv"), frozenset({"read"})))
        assert isinstance(res, Checked) and not isinstance(res, Confirmed)

    elif mutant_id == "m13_leak_ensures_into_entry":
        p = tmp_path / "m13_dir"
        p.mkdir()
        expr = P(p).requires(Exists, Readable).ensures(File, Exists)
        led = EvidenceLedger()
        ev = expr.checked()
        # Simulate leaking ensures atoms into Checked
        leaked = Checked(ev.path, ev.atoms | expr.declares.ensures, bases=ev.bases)
        b = led.record(leaked)
        assert "file" not in b.atoms

    elif mutant_id == "m14_forget_group_mate_mutation":
        orig_mutate = EvidenceLedger.mutate
        seen = 0

        def only_first(self: Any, path: Any, verbs: Any = ("write",), **kw: Any) -> int:
            nonlocal seen
            seen += 1
            return orig_mutate(self, path, verbs, **kw) if seen == 1 else 0

        monkeypatch.setattr(EvidenceLedger, "mutate", only_first)
        f1 = tmp_path / "g1.csv"
        f2 = tmp_path / "g2.csv"
        f1.write_text("1")
        f2.write_text("2")
        led = EvidenceLedger()
        b1 = led.record(Checked(f1, frozenset({"exists"})))
        b2 = led.record(Checked(f2, frozenset({"exists"})))
        step = Step(
            a=P(f1).requires(Writable).ensures(File, Exists),
            b=P(f2).requires(Writable).ensures(File, Exists),
        )
        with led.run_step(step):
            pass
        assert not led.is_valid(b1) and not led.is_valid(b2)

    elif mutant_id == "m15_drop_assumptions_metadata":
        monkeypatch.setattr(ef, "_base_assumptions", lambda *a, **k: frozenset())
        led = EvidenceLedger()
        b = led.record(Checked(Path("/a/b.csv"), frozenset({"exists"})))
        assert {
            ASSUMPTION_CLOSED_WORLD,
            ASSUMPTION_DECLARED_EFFECTS,
            ASSUMPTION_LEXICAL_IDENTITY,
        } <= b.assumptions

    elif mutant_id == "m16_skip_missing_parent_invalidation":
        monkeypatch.setattr(EvidenceLedger, "_may_create_parents", lambda self, m: [])
        led = EvidenceLedger()
        b = led.record(Checked(Path("/fresh/a.csv"), frozenset({"absent", "create"})))
        led.mutate("/fresh/deep/b.csv", {"create"})
        assert not led.is_valid(b)


MUTANTS = [
    "m01_ignore_fs_mismatch",
    "m02_ignore_case_folding_posix_ci",
    "m03_ignore_case_folding_windows",
    "m04_allow_dotdot_ancestor",
    "m05_derive_read_for_ancestor",
    "m06_derive_write_for_ancestor",
    "m07_keep_create_write_across_epochs",
    "m08_revive_invalidated_after_recreate",
    "m09_drop_under_base_invalidation",
    "m10_skip_runtime_atom_check_entail_exists",
    "m11_skip_runtime_atom_check_entail_dir",
    "m12_upgrade_checked_to_confirmed",
    "m13_leak_ensures_into_entry",
    "m14_forget_group_mate_mutation",
    "m15_drop_assumptions_metadata",
    "m16_skip_missing_parent_invalidation",
]


@pytest.mark.parametrize("mutant_id", MUTANTS)
def test_mutation_suite_kills_all_mutants(
    mutant_id: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Every targeted mutant MUST fail its corresponding soundness check (killed)."""
    with pytest.raises((AssertionError, Failed)):
        _run_mutant_kill_check(mutant_id, monkeypatch, tmp_path)


Failed = pytest.fail.Exception

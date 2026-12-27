"""Deterministic pytest regression suite for the adversarial harness against
``data_steps.py@7cbd42d8`` and ``ref_model.py@7cbd42d8``.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pytest

from wend import Exists, File, P, Param, Step, T

from ._loader import HERE, default_ds, load_patched_data_steps, load_ref_model
from .attacks import (
    build_adversarial_traces,
    run_all_attacks,
    run_front1_fan_out,
    run_front2_retries,
    run_front3_provenance,
    run_front4_stealth,
    run_front5_clock_and_env,
)
from .eval_store_and_history import evaluate_durable_history, evaluate_etag_retention
from .mutants import run_mutation_suite


def test_all_five_fronts_execute_and_classify() -> None:
    results = run_all_attacks()
    assert len(results) == 39
    by_id = {r.attack_id: r for r in results}
    assert by_id["F1-identity-int-vs-str-silent"].classification == "soundness_bug"
    assert by_id["F1-identity-float-vs-str-overwrites-latest"].classification == "soundness_bug"
    assert by_id["F4-leading-double-slash-bypass"].classification == "soundness_bug"
    assert by_id["F1-shared-manifest-per-key"].classification == "limitation"
    assert by_id["F2-retry-apart-vs-exit-leftover"].classification == "limitation"
    assert by_id["F3-retained-launders-partial"].classification == "assumption_violation"
    assert by_id["F3-retained-launders-aborted"].classification == "assumption_violation"
    assert by_id["F3-concurrent-unverified-gather-refused"].classification == "defended"


def test_minimized_bug_identity_int_vs_str_silent() -> None:
    """Minimized counterexample: gather(ks=1) silently returns receipt for ks='1'."""
    ds = default_ds()
    root, ks = Param("root"), Param("ks")
    out = (P(root) / T(t"{ks}.csv")).ensures(File, Exists)
    R = ds.Runs(Step(out=out), key=["ks"])
    h = ds.History()
    with tempfile.TemporaryDirectory() as td:
        with R.enter(root=td, ks=1, history=h) as r_int:
            r_int[out].path.write_text("int")
        with R.enter(root=td, ks="1", history=h) as r_str:
            r_str[out].path.write_text("str")
        w = h.gather(R, out, [{"root": td, "ks": 1}])
        assert w.receipts[0] is r_str.receipt
        assert w.outcomes[0].bindings["ks"] == "1"


def test_minimized_bug_identity_float_vs_str_overwrites_latest() -> None:
    """Minimized counterexample: ks='1' erases ks=1.0 despite distinct files."""
    ds = default_ds()
    root, ks = Param("root"), Param("ks")
    out = (P(root) / T(t"{ks}.csv")).ensures(File, Exists)
    R = ds.Runs(Step(out=out), key=["ks"])
    h = ds.History()
    with tempfile.TemporaryDirectory() as td:
        with R.enter(root=td, ks=1.0, history=h) as r_flt:
            r_flt[out].path.write_text("float")
        with R.enter(root=td, ks="1", history=h) as r_str:
            r_str[out].path.write_text("str")
        assert (Path(td) / "1.0.csv").exists() and (Path(td) / "1.csv").exists()
        with pytest.raises(ds.UnsettledError, match="not entered"):
            h.gather(R, out, [{"root": td, "ks": 1.0}])


def test_minimized_bug_leading_double_slash_bypass() -> None:
    """Minimized counterexample: //root overwrites /root while since() reports stands=True."""
    ds = default_ds()
    root = Param("root")
    out = (P(root) / "x.csv").ensures(File, Exists)
    R = ds.Runs(Step(out=out), key=["root"])
    h = ds.History()
    with tempfile.TemporaryDirectory() as td:
        with R.enter(root=td, history=h) as ra:
            ra[out].path.write_text("v1")
        with R.enter(root="/" + td, history=h) as rb:
            rb[out].path.write_text("v2")
        assert (Path(td) / "x.csv").read_text() == "v2"
        assert h.since(ra.receipt).stands is True


def test_minimal_proposed_patches_fix_all_three_bugs_without_regression() -> None:
    """Verify minimal patches to _identity, gather check, and Linux leading '//'."""
    patched = load_patched_data_steps(
        [
            # Fix 1 & 2: preserve exact (type, repr) identity in History._latest
            # and compare with _alike in History.gather instead of str().
            (
                '            if any(str(run.bindings[k]) != str(v) for k, v in env.items()):',
                '            if any(not _alike(run.bindings[k], v) for k, v in env.items()):',
            ),
            (
                """def _identity(runs: Runs, env: Mapping[str, Any]) -> Any:
    \"\"\"What names a run: 1, 1.0, True and "1" are one key, as for `Differ`.\"\"\"

    def text(v: Any) -> str:
        whole = isinstance(v, (int, float)) and v == v // 1
        return str(int(v)) if whole else str(v)

    return runs, tuple(text(env[n]) for n in sorted(env))""",
                """def _identity(runs: Runs, env: Mapping[str, Any]) -> Any:
    \"\"\"What names a run: preserve exact value type and repr.\"\"\"
    return runs, tuple((type(env[n]), repr(env[n])) for n in sorted(env))""",
            ),
            # Fix 3: normalize Linux leading '//' inside _reaches and _may_touch
            # (non-core workaround; proper fix belongs in wend._expr / platform policy).
            (
                """def _reaches(y: Run, q: str, path: Path) -> bool:
    \"\"\"Whether path ``q`` of ``y`` may be, hold or lie in ``path``.\"\"\"
    b = y._bound.paths[q]
    return not _never(relate(P(str(path)), b, shared=False, builtin_values=True))""",
                """def _norm_double_slash(s: str) -> str:
    return s[1:] if s.startswith("//") and not s.startswith("///") else s


def _reaches(y: Run, q: str, path: Path) -> bool:
    \"\"\"Whether path ``q`` of ``y`` may be, hold or lie in ``path``.\"\"\"
    b = P(_norm_double_slash(y._bound.paths[q].render())) if not y._bound.paths[q].param_names else y._bound.paths[q]
    return not _never(relate(P(_norm_double_slash(str(path))), b, shared=False, builtin_values=True))""",
            ),
            (
                """    a, b = x._bound.paths[p], y._bound.paths[q]
    return not _never(relate(a, b, shared=False, builtin_values=True))""",
                """    a = P(_norm_double_slash(x._bound.paths[p].render())) if not x._bound.paths[p].param_names else x._bound.paths[p]
    b = P(_norm_double_slash(y._bound.paths[q].render())) if not y._bound.paths[q].param_names else y._bound.paths[q]
    return not _never(relate(a, b, shared=False, builtin_values=True))""",
            ),
            (
                """        known[at] = _never(relate_runs(a, b, Same(*same), *(Differ(n) for n in apart)))
    if known[at]:
        return False""",
                """        known[at] = _never(relate_runs(a, b, Same(*same), *(Differ(n) for n in apart)))
    if known[at] and not any(
        isinstance(x.bindings[n], str) and isinstance(y.bindings[n], str)
        and _norm_double_slash(x.bindings[n]) == _norm_double_slash(y.bindings[n])
        for n in apart
    ):
        return False""",
            ),
        ],
        module_name="_wend_ds_verified_patch",
    )

    root, ks = Param("root"), Param("ks")
    out = (P(root) / T(t"{ks}.csv")).ensures(File, Exists)
    R = patched.Runs(Step(out=out), key=["ks"])
    h = patched.History()
    with tempfile.TemporaryDirectory() as td:
        with R.enter(root=td, ks=1, history=h) as r_int:
            r_int[out].path.write_text("int")
        with R.enter(root=td, ks="1", history=h) as r_str:
            r_str[out].path.write_text("str")
        with R.enter(root=td, ks=1.0, history=h) as r_flt:
            r_flt[out].path.write_text("float")
        # ks='1' overwrote 1.csv (same file as ks=1), so gather(ks=1) MUST refuse with doubt!
        with pytest.raises(patched.UnsettledError, match="ks='1'"):
            h.gather(R, out, [{"root": td, "ks": 1}])
        assert h.gather(R, out, [{"root": td, "ks": "1"}]).receipts[0] is r_str.receipt
        assert h.gather(R, out, [{"root": td, "ks": 1.0}]).receipts[0] is r_flt.receipt

        p_root = (P(root) / "x.csv").ensures(File, Exists)
        Rr = patched.Runs(Step(out=p_root), key=["root"])
        hr = patched.History()
        with Rr.enter(root=td, history=hr) as ra:
            ra[p_root].path.write_text("v1")
        with Rr.enter(root="/" + td, history=hr) as rb:
            rb[p_root].path.write_text("v2")
        assert hr.since(ra.receipt).stands is False

    # Confirm fronts 2, 3, and 5 still pass identically on the patched module.
    run_front2_retries(patched)
    run_front3_provenance(patched)
    run_front5_clock_and_env(patched)
    # Front 1 now raises UnsettledError on F1-identity-int-vs-str-silent (instead of returning ks='1');
    # Front 4 now fails the old bug assertion (since().stands is False instead of True).
    with pytest.raises(patched.UnsettledError):
        run_front1_fan_out(patched)
    with pytest.raises(AssertionError):
        run_front4_stealth(patched)


def test_adversarial_traces_replay_matches_ref_model() -> None:
    traces_path = HERE / "adversarial_traces.jsonl"
    assert traces_path.exists()
    on_disk = [json.loads(line) for line in traces_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    generated = build_adversarial_traces()
    assert on_disk == generated
    ref = load_ref_model(module_name="_wend_ref_model_test")
    for trace in on_disk:
        ref.replay(trace)


def test_etag_and_persistence_evaluations() -> None:
    etag = {r.mode: r for r in evaluate_etag_retention()}
    assert etag["strong_etag"].patched_keep == "Retained"
    assert etag["strong_etag"].patched_same_size_rewrite == "Produced"
    assert etag["weak_etag"].patched_keep == "Unverified"
    assert etag["missing_etag"].patched_keep == "Unverified"
    assert "ConditionError" in etag["overwrite_same_md5"].patched_same_size_rewrite

    persist = {r.scenario: r for r in evaluate_durable_history()}
    assert persist["clean_restart_unchanged"].disk_matches_seal is True
    assert persist["offline_external_mutation"].log_says_stands is True
    assert persist["offline_external_mutation"].disk_matches_seal is False
    assert persist["torn_tail_on_crash"].torn_lines == 1
    assert persist["second_process_unlogged"].disk_matches_seal is False


def test_mutation_suite_kills_all_mutants() -> None:
    outcomes = run_mutation_suite()
    survivors = [m.mutant_id for m in outcomes if not m.killed]
    assert not survivors, f"Surviving mutants: {survivors}"


def test_m2_attacks_against_converged_successor() -> None:
    from ._loader import load_successor_m2
    from .attacks_m2 import run_m2_attacks

    succ_m2 = load_successor_m2()
    results = run_m2_attacks(succ_m2)
    by_id = {r.attack_id: r for r in results}
    assert by_id["M2-A-leading-double-slash-fixed"].classification == "defended"
    assert by_id["M2-B-identity-distinct-types"].classification == "defended"
    assert by_id["M2-C1-scoped-manifest-writable-only"].classification == "defended"
    assert by_id["M2-C2-scoped-manifest-readable-still-refused"].classification == "defended"
    assert by_id["M2-C3-scoped-manifest-aborted-writer"].classification == "defended"
    assert by_id["M2-C4-scoped-manifest-exists-writable"].classification == "defended"
    assert by_id["M2-D-doubt-by-port-and-since-ports"].classification == "defended"
    assert by_id["M2-E-head-param-key-warning"].classification == "defended"
    assert by_id["M2-F-resting-on-atomicity"].classification == "defended"
    assert by_id["M2-F7-resting-on-whole-manifest-scope"].classification == "limitation"


def test_m2_traces_file_matches_builder() -> None:
    from .attacks_m2 import build_adversarial_traces_m2

    path = HERE / "adversarial_traces_m2.jsonl"
    assert path.exists()
    on_disk = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert on_disk == build_adversarial_traces_m2()
    assert len(on_disk) == 4


def test_m2_mutation_suite() -> None:
    from .mutants_m2 import run_m2_mutation_suite

    outcomes = run_m2_mutation_suite()
    survivors = [m.mutant_id for m in outcomes if not m.killed]
    # M-M2-revert-gather-str-cmp is equivalent defense-in-depth now that _identity
    # keys on (name, type, repr).
    assert survivors == ["M-M2-revert-gather-str-cmp"], survivors


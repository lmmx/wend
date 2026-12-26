"""Soundness, precision, oracle, and mutation tests for pipeline precision fixes
and experimental analyses (`_numeric_twins`, `_shared_parent`, unassigned-port
parent conflicts, `refine_parent_conflicts`, and `platform_audit`)."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from wend import (
    Absent,
    Creatable,
    Dir,
    Exists,
    File,
    P,
    Param,
    Readable,
    Segment,
    Step,
    T,
    _overlap,
    relate,
)
from wend._experimental import pipeline_precision as pp
from wend._experimental.pipeline_precision import (
    normalize_path,
    platform_audit,
    refine_parent_conflicts,
    win_reserved_device,
)
from wend._relate import lexically
from wend.effects import EffectGraph


sys.path.insert(0, str(Path(__file__).parent.parent / "bench"))
import pipeline_fixtures as pf


# -- 1. _numeric_twins soundness & adversarial tests ---------------------------


NUMERIC_POOL: list[Any] = [
    0,
    1,
    -1,
    2,
    -2,
    False,
    True,
    0.0,
    -0.0,
    1.0,
    -1.0,
    0.5,
    -0.5,
    2.0,
    2**53,
    2**53 + 1,
    2**53 + 2,
    10**25 + 1,
    10**400,
    float("inf"),
    float("-inf"),
    float("nan"),
    complex(0.0, 0.0),
    complex(0.0, -0.0),
    complex(-0.0, 0.0),
    complex(-0.0, -0.0),
    complex(1.0, 0.0),
    complex(1.0, -0.0),
    complex(-1.0, 0.0),
    complex(-1.0, -0.0),
    complex(0.5, 0.0),
    complex(0.5, -0.0),
    complex(0.0, 2.0),
    complex(-0.0, 2.0),
    complex(0.0, -2.0),
    complex(-0.0, -2.0),
    complex(1.0, 2.0),
    complex(float("inf"), 0.0),
    complex(float("inf"), -0.0),
    complex(float("-inf"), 0.0),
    complex(float("-inf"), -0.0),
    complex(float("nan"), 0.0),
    complex(0.0, float("nan")),
]


def _key(v: Any) -> tuple[type, str]:
    return (type(v), repr(v))


def test_pr153_complex_negative_zero_imag_is_sometimes():
    c = Param("c", choices={1, "a"})
    r = relate(P(t"d/{c}.x"), P("d/(1-0j).x"), builtin_values=True)
    assert r.same == "sometimes"
    assert r.examples
    ex = r.examples[0]
    assert ex.a_path == "d/(1-0j).x" == ex.b_path
    assert ex.a_bindings == {"c": complex(1.0, -0.0)}
    assert ex.a_bindings["c"] in c.choices


def test_numeric_twins_exhaustive_pool_sound_and_complete():
    for a in NUMERIC_POOL:
        twins = _overlap._numeric_twins(a)
        # Every emitted twin must genuinely equal a (and pass set membership).
        for tw in twins:
            assert tw == a, (a, tw)
            assert tw in {a}, (a, tw)
            assert type(tw) in (int, bool, float, complex), (a, tw)
        got = {_key(a), *(_key(tw) for tw in twins)}
        for b in NUMERIC_POOL:
            if b is a or a == b:
                if a == b:
                    assert _key(b) in got, (
                        f"missing twin {b!r} ({type(b).__name__}) for {a!r}"
                    )
            else:
                assert _key(b) not in got, (
                    f"unsound twin {b!r} ({type(b).__name__}) for {a!r}"
                )


def test_numeric_twins_zero_and_imaginary_and_huge_ints():
    # All 8 representations equal to 0.
    zero_twins = {_key(v) for v in _overlap._numeric_twins(0)}
    assert zero_twins == {
        _key(0),
        _key(False),
        _key(0.0),
        _key(-0.0),
        _key(complex(0.0, 0.0)),
        _key(complex(0.0, -0.0)),
        _key(complex(-0.0, 0.0)),
        _key(complex(-0.0, -0.0)),
    }
    # Pure imaginary signed-zero real part.
    c_im = Param("c", choices={2j})
    r_im = relate(P(t"d/{c_im}.x"), P("d/(-0+2j).x"), builtin_values=True)
    assert r_im.same == "sometimes"
    assert r_im.examples[0].a_bindings["c"] == complex(-0.0, 2.0)
    # Huge int precision loss: 10**25 + 1 != float(10**25 + 1).
    big = 10**25 + 1
    assert _overlap._numeric_twins(big) == [big]
    assert relate(
        P(t"d/{Param('c', choices={big})}.x"),
        P(f"d/{float(big)}.x"),
        builtin_values=True,
    ).disjoint
    # Huge int overflowing float(): must not raise OverflowError.
    huge = 10**400
    assert _overlap._numeric_twins(huge) == [huge]
    assert relate(
        P(t"d/{Param('c', choices={huge})}.x"),
        P("d/1.x"),
        builtin_values=True,
    ).disjoint
    # inf / -inf complex negative zero imag.
    for val, target in [
        (float("inf"), "(inf-0j)"),
        (float("-inf"), "(-inf-0j)"),
        (0, "(-0-0j)"),
        (-0.0, "(-0-0j)"),
        (0, "-0.0"),
        (1, "(1-0j)"),
    ]:
        p = Param("c", choices={val})
        r = relate(P(t"d/{p}.x"), P(f"d/{target}.x"), builtin_values=True)
        assert r.same == "sometimes", (val, target, r)
    # NaN produces no twins (does not add non-member complex(nan)).
    assert _overlap._numeric_twins(float("nan")) == []
    assert _overlap._numeric_twins(complex(float("nan"), 0.0)) == []


@settings(max_examples=100, deadline=None, database=None)
@given(
    choice=st.sampled_from(NUMERIC_POOL),
    pick_idx=st.integers(min_value=0, max_value=len(NUMERIC_POOL) - 1),
)
def test_numeric_twins_relate_never_contradicted(choice, pick_idx):
    # Pick a value equal to choice (if pick_idx isn't equal, skip via choice itself).
    cand = NUMERIC_POOL[pick_idx]
    if not (cand == choice):
        return
    p = Param("c", choices={choice})
    target = P(f"d/{cand}.x")
    r = relate(P(t"d/{p}.x"), target, builtin_values=True)
    assert r.same != "never", (choice, cand, r)


# -- 2. _shared_parent domain divergence & custom __format__ guard -------------


def _wikidata_pair():
    data = P("data")
    table = Segment(
        "table",
        choices=("claims", "entities", "labels", "descriptions", "aliases", "links"),
    )
    n = Param("n", type=int)
    steps = {
        "w1": Step(
            o=(data / table / T(t"chunk_{n}.parquet"))
            .requires(Creatable)
            .ensures(File, Exists)
        ),
        "w2": Step(
            o=(data / "manifest.jsonl").requires(Creatable).ensures(File, Exists)
        ),
    }
    return data, table, n, steps


def test_wikidata_pq_shared_parent_settled_only_with_builtin_values():
    data, _, _, steps = _wikidata_pair()
    g_builtin = EffectGraph(steps, existing=[data], builtin_values=True)
    assert g_builtin.conflicts == []
    assert g_builtin.stages() == [["w1", "w2"]]

    g_plain = EffectGraph(steps, existing=[data], builtin_values=False)
    assert [c.via for c in g_plain.conflicts] == ["path"]
    assert g_plain.stages() == [["w1"], ["w2"]]

    # Direct _shared_parent guard check: two paths that are path-disjoint even
    # when builtin_values=False (because flag is bool), yet _apart_segments does
    # not separate them, so _shared_parent only uses domain divergence when
    # builtin_values=True.
    flag = Param("flag", type=bool)
    p_steps = {
        "a": Step(o=(data / T(t"{flag}.x") / "a").requires(Creatable).ensures(File)),
        "b": Step(o=(data / "other.x").requires(Creatable).ensures(File)),
    }
    assert EffectGraph(p_steps, existing=[data], builtin_values=True).conflicts == []
    g_p_plain = EffectGraph(p_steps, existing=[data], builtin_values=False)
    assert [c.via for c in g_p_plain.conflicts] == ["parent"]


def test_custom_format_object_proves_builtin_false_must_stay_unknown():
    class Sly(str):
        def __format__(self, spec: str) -> str:
            return "manifest"

        __hash__ = str.__hash__

    data = P("data")
    table = Param("table", choices=("claims", "entities"))
    n = Param("n", type=int)
    expr_a = data / T(t"{table}.jsonl") / T(t"chunk_{n}.parquet")
    expr_b = data / "manifest.jsonl"
    # Adversarial witness: Sly("claims") is in choices, yet formats as "manifest"!
    sly = Sly("claims")
    assert sly in table.choices
    rendered_a = expr_a.render(table=sly, n=0)
    rendered_b = expr_b.render()
    assert rendered_a == "data/manifest.jsonl/chunk_0.parquet"
    assert rendered_b == "data/manifest.jsonl"
    assert lexically(rendered_a, rendered_b) == "inside"

    # Therefore with builtin_values=False, the relation & EffectGraph MUST NOT prove apart.
    assert relate(expr_a, expr_b, builtin_values=False).inside != "never"
    g_plain = EffectGraph(
        {
            "w1": Step(o=expr_a.requires(Creatable).ensures(File, Exists)),
            "w2": Step(o=expr_b.requires(Creatable).ensures(File, Exists)),
        },
        existing=[data],
        builtin_values=False,
    )
    assert g_plain.conflicts
    assert all(c.certainty == "unknown" for c in g_plain.conflicts)
    # With builtin_values=True, Sly is excluded and the pair IS settled cleanly.
    g_builtin = EffectGraph(
        {
            "w1": Step(o=expr_a.requires(Creatable).ensures(File, Exists)),
            "w2": Step(o=expr_b.requires(Creatable).ensures(File, Exists)),
        },
        existing=[data],
        builtin_values=True,
    )
    assert g_builtin.conflicts == []
    # Also when existing=[] and w2 reads data/meta.json, _shared_parent names `data`
    # under builtin_values=True so the `present` exemption settles it.
    g_present = EffectGraph(
        {
            "w1": Step(o=expr_a.requires(Creatable).ensures(File, Exists)),
            "w2": Step(
                r=(data / "meta.json").requires(Readable),
                o=expr_b.requires(Creatable).ensures(File, Exists),
            ),
        },
        builtin_values=True,
    )
    assert g_present.conflicts == []


# -- 3. Unassigned-port missing-parent conflicts -------------------------------


def test_unassigned_port_parent_conflict_races():
    out = P("out")
    # Unassigned port with no verbs and no Exists may create out/ and race with a's Creatable.
    g = EffectGraph(
        {
            "a": Step(f=(out / "a.csv").requires(Creatable).ensures(File)),
            "u": Step(x=out / "b.csv"),
        }
    )
    assert [(c.via, c.parent.pattern) for c in g.conflicts] == [("parent", "out")]
    assert g.stages() == [["a"], ["u"]]

    # With out given as existing, no parent is made.
    g_ex = EffectGraph(
        {
            "a": Step(f=(out / "a.csv").requires(Creatable).ensures(File)),
            "u": Step(x=out / "b.csv"),
        },
        existing=[out],
    )
    assert g_ex.conflicts == []
    assert g_ex.stages() == [["a", "u"]]

    # Unassigned port with requires(Exists) fails while out/ is missing -> no parent conflict.
    g_obs = EffectGraph(
        {
            "a": Step(f=(out / "a.csv").requires(Creatable).ensures(File)),
            "u": Step(x=(out / "b.csv").requires(Exists)),
        }
    )
    assert [c for c in g_obs.conflicts if c.via == "parent"] == []

    # Unassigned port with requires(File) alone (no verbs, no Exists) STILL conflicts.
    g_file = EffectGraph(
        {
            "a": Step(f=(out / "a.csv").requires(Creatable).ensures(File)),
            "u": Step(x=(out / "b.csv").requires(File)),
        }
    )
    assert [c.via for c in g_file.conflicts] == ["parent"]

    # If either step requires a path strictly inside `out` to exist, neither makes `out`.
    g_pres_a = EffectGraph(
        {
            "a": Step(
                r=(out / "meta.json").requires(Readable),
                f=(out / "a.csv").requires(Creatable).ensures(File),
            ),
            "u": Step(x=out / "b.csv"),
        }
    )
    assert g_pres_a.conflicts == []
    g_pres_u = EffectGraph(
        {
            "a": Step(f=(out / "a.csv").requires(Creatable).ensures(File)),
            "u": Step(r=(out / "meta.json").requires(Readable), x=out / "b.csv"),
        }
    )
    assert g_pres_u.conflicts == []


def test_simulated_creatable_parent_race_oracle():
    """Simulated non-root Creatable oracle: making `out/` with restrictive
    mode changes step `a`'s Creatable precondition outcome depending on order."""
    # Virtual filesystem state: maps dir path -> writable bool.
    def run_order(order: list[str]) -> dict[str, bool]:
        dirs: dict[str, bool] = {}  # empty: "out" missing; root "." writable
        outcomes: dict[str, bool] = {}
        for step in order:
            if step == "a":
                # Creatable check on out/a.csv checks nearest existing ancestor.
                can_create = dirs.get("out", True)
                outcomes["a"] = can_create
                if can_create:
                    dirs.setdefault("out", True)
            elif step == "u":
                # Unassigned step creates out/ with read-only permissions (0o555).
                dirs["out"] = False
                outcomes["u"] = True
        return outcomes

    assert run_order(["a", "u"])["a"] is True
    assert run_order(["u", "a"])["a"] is False  # race changes Creatable answer!


# -- 4. Dominator-based schedule-aware parent-conflict refiner -----------------


def test_dominator_refiner_on_realistic_fixtures():
    by_name = {f.name: f for f in pf.FIXTURES}
    expected = {
        "nyc_taxi": (1, 0, 5, 4),
        "ml_training": (3, 0, 6, 4),
        "etl_staging": (3, 0, 6, 4),
        "ci_build_clean": (3, 0, 6, 4),
        "symlink_staging": (1, 0, 5, 4),
        "ci_build_reset": (1, 1, 4, 4),
        "example": (1, 1, 6, 6),
    }
    for name, (pb, pa, sb, sa) in expected.items():
        f = by_name[name]
        g = EffectGraph(f.steps, existing=f.existing, builtin_values=f.default_builtin)
        assert sum(1 for c in g.conflicts if c.via == "parent") == pb, name
        assert len(g.stages()) == sb, name
        ref = refine_parent_conflicts(g)
        assert len(ref.remaining_parent_conflicts) == pa, name
        assert len(ref.stages) == sa, name
        assert len(ref.eliminated) == pb - pa, name


def test_dominator_refiner_adversarial_counterexamples():
    d = P("work")
    tok = P("state") / "ok"

    # 1. Intervening deleter between m and X/Y -> MUST keep parent conflict.
    g_del = EffectGraph(
        {
            "m": Step(d=d.ensures(Dir, Exists), t=tok.requires(Absent, Creatable).ensures(File, Exists)),
            "wipe": Step(
                t=tok.requires(Readable),
                gone=d.ensures(Absent),
                t2=(P("state") / "after").requires(Absent, Creatable).ensures(File, Exists),
            ),
            "x": Step(t=(P("state") / "after").requires(Readable), o=(d / "a").requires(Creatable).ensures(File)),
            "y": Step(t=(P("state") / "after").requires(Readable), o=(d / "b").requires(Creatable).ensures(File)),
        }
    )
    assert refine_parent_conflicts(g_del).eliminated == ()

    # 2. Non-dominating maker (m only precedes x, not y) -> MUST keep conflict.
    g_nondom = EffectGraph(
        {
            "m": Step(d=d.ensures(Dir, Exists), t=tok.ensures(File, Exists)),
            "x": Step(t=tok.requires(Readable), o=(d / "a").requires(Creatable).ensures(File)),
            "y": Step(o=(d / "b").requires(Creatable).ensures(File)),
        }
    )
    assert refine_parent_conflicts(g_nondom).eliminated == ()

    # 3. ensures(File) without Exists does NOT establish D -> MUST keep conflict.
    g_file_only = EffectGraph(
        {
            "m": Step(d=d.ensures(File), t=tok.ensures(File, Exists)),
            "x": Step(t=tok.requires(Readable), o=(d / "a").requires(Creatable).ensures(File)),
            "y": Step(t=tok.requires(Readable), o=(d / "b").requires(Creatable).ensures(File)),
        }
    )
    assert refine_parent_conflicts(g_file_only).eliminated == ()

    # 4. Path with literal ".." does NOT cleanly establish D -> MUST keep conflict.
    g_dotdot = EffectGraph(
        {
            "m": Step(d=(d / "sub" / ".." / "x").ensures(File, Exists), t=tok.ensures(File, Exists)),
            "x": Step(t=tok.requires(Readable), o=(d / "a").requires(Creatable).ensures(File)),
            "y": Step(t=tok.requires(Readable), o=(d / "b").requires(Creatable).ensures(File)),
        }
    )
    assert refine_parent_conflicts(g_dotdot).eliminated == ()

    # 5. Maker m also deletes D -> MUST keep conflict.
    g_self_del = EffectGraph(
        {
            "m": Step(
                d=d.ensures(Dir, Exists),
                gone=d.ensures(Absent),
                t=tok.ensures(File, Exists),
            ),
            "x": Step(t=tok.requires(Readable), o=(d / "a").requires(Creatable).ensures(File)),
            "y": Step(t=tok.requires(Readable), o=(d / "b").requires(Creatable).ensures(File)),
        }
    )
    assert refine_parent_conflicts(g_self_del).eliminated == ()

    # 6. Concurrent unassigned port touching D -> MUST keep conflict.
    g_conc_unk = EffectGraph(
        {
            "m": Step(d=d.ensures(Dir, Exists), t=tok.ensures(File, Exists)),
            "rogue": Step(u=d),
            "x": Step(t=tok.requires(Readable), o=(d / "a").requires(Creatable).ensures(File)),
            "y": Step(t=tok.requires(Readable), o=(d / "b").requires(Creatable).ensures(File)),
        }
    )
    assert refine_parent_conflicts(g_conc_unk).eliminated == ()

    # 7. Dominance via a "sometimes" edge: eliminated for all-order, kept for certain_only=True.
    name = Param("name", type=str)
    g_some = EffectGraph(
        {
            "m": Step(d=d.ensures(Dir, Exists), t=(P("state") / T(t"{name}")).ensures(File, Exists)),
            "x": Step(t=(P("state") / "go").requires(Readable), o=(d / "a").requires(Creatable).ensures(File)),
            "y": Step(t=(P("state") / "go").requires(Readable), o=(d / "b").requires(Creatable).ensures(File)),
        }
    )
    assert len(refine_parent_conflicts(g_some, certain_only=False).eliminated) == 1
    assert len(refine_parent_conflicts(g_some, certain_only=True).eliminated) == 0


def test_dominator_refiner_explicit_schedule():
    d = P("work")
    g = EffectGraph(
        {
            "m": Step(d=d.ensures(Dir, Exists)),
            "x": Step(o=(d / "a").requires(Creatable).ensures(File)),
            "y": Step(o=(d / "b").requires(Creatable).ensures(File)),
        }
    )
    assert refine_parent_conflicts(g).eliminated == ()
    assert len(refine_parent_conflicts(g, schedule=[["m"], ["x", "y"]]).eliminated) == 1
    assert refine_parent_conflicts(g, schedule=[["x", "y"], ["m"]]).eliminated == ()


# -- 5. Platform-aware lexical relation diagnostics ----------------------------


def test_platform_audit_case_insensitive_and_windows():
    split = Param("split", choices={"train", "valid"})
    steps = {
        "a": Step(o=P("data/README.md").ensures(File, Exists)),
        "b": Step(o=P("data/readme.md").ensures(File, Exists)),
        "c": Step(o=(P("data") / T(t"{split}") / "p").ensures(File, Exists)),
        "d": Step(o=P("data/TRAIN/p").ensures(File, Exists)),
        "e": Step(o=P("dir/README").ensures(File, Exists)),
        "f": Step(o=P("dir/readme/sub.txt").ensures(File, Exists)),
        "g": Step(o=P("notes/foo.").ensures(File, Exists)),
        "h": Step(o=P("notes/foo").ensures(File, Exists)),
        "i": Step(o=P("notes/bar ").ensures(File, Exists)),
        "j": Step(o=P("notes/bar").ensures(File, Exists)),
        "k": Step(o=P("out\\x.csv").ensures(File, Exists)),
        "l": Step(o=P("out/x.csv").ensures(File, Exists)),
        "m": Step(o=P("logs/CON.log").ensures(File, Exists)),
        "n": Step(o=P("other/con.txt").ensures(File, Exists)),
        "ok1": Step(o=P("safe/one.txt").ensures(File, Exists)),
        "ok2": Step(o=P("safe/two.txt").ensures(File, Exists)),
    }
    g = EffectGraph(steps, builtin_values=True)
    # Default POSIX semantics untouched!
    assert g.conflicts == []
    assert relate(P("data/README.md"), P("data/readme.md")).disjoint

    ci = platform_audit(g, platform="case_insensitive")
    ci_pairs = {(x.first.step, x.second.step, x.how) for x in ci if x.second}
    assert ("a", "b", "same") in ci_pairs
    assert ("c", "d", "same") in ci_pairs
    assert ("e", "f", "contains") in ci_pairs
    # POSIX/macOS does NOT collapse trailing dot/space, backslash, or Windows CON.
    assert not any(x.kind in ("trailing_dot_space", "separator", "reserved_name") for x in ci)
    assert not any({x.first.step, x.second.step} == {"ok1", "ok2"} for x in ci if x.second)

    win = platform_audit(g, platform="windows")
    win_kinds = {(x.first.step, x.second.step if x.second else None, x.kind) for x in win}
    assert ("a", "b", "case_fold") in win_kinds
    assert ("c", "d", "case_fold") in win_kinds
    assert ("g", "h", "trailing_dot_space") in win_kinds
    assert ("i", "j", "trailing_dot_space") in win_kinds
    assert ("k", "l", "separator") in win_kinds
    assert ("m", None, "reserved_name") in win_kinds
    assert ("n", None, "reserved_name") in win_kinds
    assert ("m", "n", "reserved_name") in win_kinds

    # Verify every collision witness against original expressions.
    for finding in [*ci, *win]:
        ap = finding.first.expr.render(finding.a_bindings)
        assert ap == finding.a_path
        if finding.second is not None:
            bp = finding.second.expr.render(finding.b_bindings)
            assert bp == finding.b_path
            assert lexically(ap, bp) is None
            if finding.kind != "reserved_name":
                assert lexically(
                    normalize_path(ap, finding.platform),
                    normalize_path(bp, finding.platform),
                ) == finding.how


def test_platform_audit_reserved_names_and_invalid_platform():
    for name in ("CON", "PRN", "AUX", "NUL", "COM1", "COM9", "LPT1", "LPT9", "con.txt", "NUL .log"):
        assert win_reserved_device(name) is not None, name
    for name in ("COM0", "LPT0", "CONSOLE", "AUXILIARY", "readme.md"):
        assert win_reserved_device(name) is None, name
    # Reserved name inside choices param
    c = Param("c", choices={"aux", "ok"})
    g = EffectGraph({"s": Step(o=P("dir") / T(t"{c}.txt"))}, builtin_values=True)
    findings = platform_audit(g, platform="windows")
    assert any(f.kind == "reserved_name" and f.a_path == "dir/aux.txt" for f in findings)
    with pytest.raises(ValueError, match="unknown platform"):
        platform_audit(g, platform="dos")  # type: ignore[arg-type]


def test_platform_audit_unicode_casefold_and_already_overlapping_ignored():
    g = EffectGraph(
        {
            "a": Step(o=P("docs/straße.txt").ensures(File, Exists)),
            "b": Step(o=P("docs/STRASSE.txt").ensures(File, Exists)),
            "same1": Step(o=P("docs/dup.txt").ensures(File, Exists)),
            "same2": Step(o=P("docs/dup.txt").ensures(File, Exists)),
        }
    )
    ci = platform_audit(g, platform="case_insensitive")
    pairs = {(f.first.step, f.second.step) for f in ci if f.second}
    assert pairs == {("a", "b")}


# -- 6. Deterministic mutation suite (13 targeted mutants, all killed) ---------


def _killed(fn) -> bool:
    try:
        fn()
    except AssertionError:
        return True
    return False


def test_mutation_suite_kills_all_targeted_mutants():
    orig_twins = _overlap._numeric_twins

    def m1_omit_complex_neg_zero_imag(c):
        return [
            tw
            for tw in orig_twins(c)
            if not (isinstance(tw, complex) and str(tw).endswith("-0j)"))
        ]

    def m2_omit_neg_zero(c):
        return [
            tw
            for tw in orig_twins(c)
            if not (isinstance(tw, float) and repr(tw) == "-0.0")
        ]

    def m3_omit_complex_neg_zero_real_imag(c):
        return [
            tw
            for tw in orig_twins(c)
            if not (isinstance(tw, complex) and tw.imag and str(tw).startswith("(-0"))
        ]

    def m4_emit_imprecise_float(c):
        out = orig_twins(c)
        if isinstance(c, int) and c > 2**53:
            out.append(float(c))
        return out

    # Mutant 1: omitting complex(r, -0.0)
    with mock.patch.object(_overlap, "_numeric_twins", m1_omit_complex_neg_zero_imag):
        _overlap._cached_shapes.cache_clear()
        assert _killed(test_pr153_complex_negative_zero_imag_is_sometimes), "M1 survived"
    _overlap._cached_shapes.cache_clear()

    # Mutant 2: omitting -0.0
    with mock.patch.object(_overlap, "_numeric_twins", m2_omit_neg_zero):
        _overlap._cached_shapes.cache_clear()
        assert _killed(test_numeric_twins_zero_and_imaginary_and_huge_ints), "M2 survived"
    _overlap._cached_shapes.cache_clear()

    # Mutant 3: omitting complex(-0.0, c.imag)
    with mock.patch.object(_overlap, "_numeric_twins", m3_omit_complex_neg_zero_real_imag):
        _overlap._cached_shapes.cache_clear()
        assert _killed(test_numeric_twins_zero_and_imaginary_and_huge_ints), "M3 survived"
    _overlap._cached_shapes.cache_clear()

    # Mutant 4: emitting imprecise float for huge int
    with mock.patch.object(_overlap, "_numeric_twins", m4_emit_imprecise_float):
        _overlap._cached_shapes.cache_clear()
        assert _killed(test_numeric_twins_exhaustive_pool_sound_and_complete), "M4 survived"
    _overlap._cached_shapes.cache_clear()

    # Mutant 5: _shared_parent running domain divergence when builtin_values=False
    orig_shared_parent = EffectGraph._shared_parent

    def m5_shared_parent_always_builtin(self, a, b):
        saved = self.builtin_values
        self.builtin_values = True
        try:
            return orig_shared_parent(self, a, b)
        finally:
            self.builtin_values = saved

    with mock.patch.object(EffectGraph, "_shared_parent", m5_shared_parent_always_builtin):
        assert _killed(test_wikidata_pq_shared_parent_settled_only_with_builtin_values), "M5 survived"

    # Mutant 6: dropping unassigned-port parent conflicts
    orig_init = EffectGraph.__init__

    def m6_drop_unassigned_parent_conflicts(self, *args, **kwargs):
        orig_init(self, *args, **kwargs)
        self.conflicts = [
            c
            for c in self.conflicts
            if not (
                c.via == "parent"
                and (not c.first.verbs or not c.second.verbs)
            )
        ]

    with mock.patch.object(EffectGraph, "__init__", m6_drop_unassigned_parent_conflicts):
        assert _killed(test_unassigned_port_parent_conflict_races), "M6 survived"

    # Mutant 7: dominator ignoring intervening deleter
    with mock.patch.object(pp, "_may_destroy", lambda g, s, d: False):
        assert _killed(test_dominator_refiner_adversarial_counterexamples), "M7 survived"

    # Mutant 8: dominator accepting non-dominating maker (only needs one branch)
    def m8_reach_only_one(edges, start):
        # Pretend every step is reachable from any step -> breaks dominance check.
        return set(edges.keys()) - {start}

    with mock.patch.object(pp, "_reachable", m8_reach_only_one):
        assert _killed(test_dominator_refiner_adversarial_counterexamples), "M8 survived"

    # Mutant 9: dominator ignoring certain_only=True
    orig_refine = pp.refine_parent_conflicts

    def m9_ignore_certain_only(g, *, schedule=None, certain_only=False):
        return orig_refine(g, schedule=schedule, certain_only=False)

    with mock.patch.dict(
        globals(), {"refine_parent_conflicts": m9_ignore_certain_only}
    ):
        assert _killed(test_dominator_refiner_adversarial_counterexamples), "M9 survived"

    # Mutant 10: platform_audit missing case-folding
    orig_split = pp._split_platform_path

    def m10_no_casefold(path, platform):
        raw = path.replace("\\", "/") if platform == "windows" else path
        anchor = "//" if raw.startswith("//") and not raw.startswith("///") else ("/" if raw.startswith("/") else "")
        rest = raw[len(anchor):]
        parts = tuple(
            s.rstrip(". ") if platform == "windows" and s != ".." else s
            for s in rest.split("/")
            if s and s != "."
        )
        return anchor, parts

    with mock.patch.object(pp, "_split_platform_path", m10_no_casefold):
        assert _killed(test_platform_audit_case_insensitive_and_windows), "M10 survived"

    # Mutant 11: platform_audit missing Windows reserved device names
    with mock.patch.object(pp, "_find_reserved", lambda path: None):
        assert _killed(test_platform_audit_case_insensitive_and_windows), "M11 survived"

    # Mutant 12: platform_audit missing trailing dot/space stripping
    def m12_no_rstrip(path, platform):
        anchor, parts = orig_split(path, "case_insensitive")
        if platform == "windows":
            anchor, parts = orig_split(path.replace("\\", "/"), "case_insensitive")
        return anchor, parts

    with mock.patch.object(pp, "_split_platform_path", m12_no_rstrip):
        assert _killed(test_platform_audit_case_insensitive_and_windows), "M12 survived"

    # Mutant 13: platform_audit missing backslash separator normalization
    def m13_no_backslash(path, platform):
        return orig_split(path, "case_insensitive")

    with mock.patch.object(pp, "_split_platform_path", m13_no_backslash):
        assert _killed(test_platform_audit_case_insensitive_and_windows), "M13 survived"

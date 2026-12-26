"""Tests for ``wend._experimental.word_eq``:

1. Unit tests for exact Z-lattice Hermite Normal Form (HNF) and modular/parity
   obstructions (mod 2, mod 3, multi-dimension affine m >= 5, directed cones).
2. Unit tests for symbolic word equations: cancellation, elimination,
   Lyndon-Schutzenberger conjugacy (character & segment, both "never" and
   verified "sometimes" witnesses), bounded Levi/Nielsen quadratic equations,
   role separation, conflicting defaults, and ``..`` handling.
3. Independent exhaustive small-domain control (including ``""``, ``"."``,
   ``".."``, delimiters, custom ``__format__``/``__fspath__`` objects, ints,
   bools, conflicting defaults).
4. Derandomized Hypothesis property tests (``database=None``, ``derandomize=True``).
5. Deterministic kill tests for 11 targeted mutants via ``SolverConfig``.
"""

from __future__ import annotations

import itertools
import sys
from typing import Any

import pytest
from hypothesis import HealthCheck, Phase, given, settings
from hypothesis import strategies as st
from overlap_test import POOL
from relate_test import pairs, renamed, rendered, under_one_head

from wend import P, Param, SubPath, T
from wend._experimental.word_eq import (
    SolverConfig,
    _egcd,
    _hnf_obstructs,
    _IncrementalHNF,
    lattice_never,
    solve_relation,
)
from wend._languages import NFA, Side, _lang, product
from wend._relate import lexically


HOWS = ("same", "inside", "contains")


class _SplitFormat:
    """Custom object whose ``__fspath__`` and ``__format__`` disagree."""

    def __init__(self, fspath: str, fmt: str) -> None:
        self._fspath = fspath
        self._fmt = fmt

    def __fspath__(self) -> str:
        return self._fspath

    def __format__(self, spec: str) -> str:
        return self._fmt

    def __str__(self) -> str:
        return self._fmt

    def __repr__(self) -> str:
        return f"_SplitFormat({self._fspath!r}, {self._fmt!r})"


def _verify_all_examples(a: Any, b: Any, r: Any) -> None:
    for ex in r.examples:
        assert r[ex.how] in ("always", "sometimes"), (a.pattern, b.pattern, ex)
        pa = a.render({k: v for k, v in ex.a_bindings.items() if k in a.param_names})
        pb = b.render({k: v for k, v in ex.b_bindings.items() if k in b.param_names})
        assert pa == ex.a_path, (pa, ex.a_path)
        assert pb == ex.b_path, (pb, ex.b_path)
        assert lexically(pa, pb) == ex.how, (pa, pb, ex.how)
        if r.shared:
            common = ex.a_bindings.keys() & ex.b_bindings.keys()
            assert all(ex.a_bindings[k] == ex.b_bindings[k] for k in common)


# -- 1. Exact Z-lattice (HNF) unit tests ---------------------------------------


def test_incremental_hnf_exactness():
    assert _egcd(12, 18) == (6, -1, 1)
    assert _egcd(-15, 25) == (5, -2, -1)

    hnf = _IncrementalHNF(2)
    assert hnf.add([1, -1])
    assert hnf.add([1, 1])
    assert hnf.contains([0, 0]) is True
    assert hnf.contains([1, -1]) is True
    assert hnf.contains([2, 0]) is True
    assert hnf.contains([0, 1]) is False
    assert hnf.contains([1, 0]) is False
    assert not hnf.is_full_lattice()

    # Adding [0, 1] generates all of Z^2.
    assert hnf.add([0, 1])
    assert hnf.is_full_lattice()
    assert hnf.contains([123, -456]) is True


def test_hnf_bit_limit_aborts_safely_to_unknown():
    hnf = _IncrementalHNF(2, max_bits=4)
    assert hnf.add([100, 0]) is False


def test_hnf_mod3_directed_and_infeasible_nfa():
    # States: 0 -> 1 (v=[+1]), 1 -> 0 (v=[+2]); start=0, finals={1}.
    # Every accepting walk has weight 1 + 3k != 0.
    n = NFA(edges=[[(None, 1, ())], [(None, 0, ())]], start=0, finals={1})
    vec = {(0, 0): [1], (1, 0): [2]}
    assert _hnf_obstructs(n, vec, 1) is True


def test_lattice_hnf_decides_parity_mod2_and_mod3():
    s = SubPath("s")
    # mod 2 (#153 §7)
    a2, b2 = P("b") / s / s / "x.txt", P("b") / s / s
    sa, sb = Side("a"), Side("b")
    both2 = product(_lang(a2, sa), _lang(b2, sb))
    assert lattice_never(both2, {"a": (a2, sa), "b": (b2, sb)}, frozenset()) == "lattice_hnf"
    r2 = solve_relation(a2, b2, shared=False)
    assert r2.same == "never"
    assert r2.inside == "sometimes"
    assert r2.contains == "sometimes"
    _verify_all_examples(a2, b2, r2)

    # mod 3
    a3, b3 = P("b") / s / s / s / "x.txt", P("b") / s / s / s
    sa, sb = Side("a"), Side("b")
    both3 = product(_lang(a3, sa), _lang(b3, sb))
    assert lattice_never(both3, {"a": (a3, sa), "b": (b3, sb)}, frozenset()) == "lattice_hnf"
    assert solve_relation(a3, b3, shared=False).same == "never"

    # mod 3 +2
    a3b, b3b = P("b") / s / s / s / "x" / "y", P("b") / s / s / s
    sa, sb = Side("a"), Side("b")
    both3b = product(_lang(a3b, sa), _lang(b3b, sb))
    assert lattice_never(both3b, {"a": (a3b, sa), "b": (b3b, sb)}, frozenset()) == "lattice_hnf"


def test_lattice_hnf_high_dim_affine_m5():
    p, q, r, u, v = (Param(k) for k in ("p", "q", "r", "u", "v"))
    a = P("d") / T(t"{p}{q}{r}{u}{v}")
    b = P("d") / T(t"{p}{q}{r}{u}{v}-x")
    sa, sb = Side("a"), Side("b")
    both = product(_lang(a, sa), _lang(b, sb))
    tied = frozenset({"p", "q", "r", "u", "v"})
    assert lattice_never(both, {"a": (a, sa), "b": (b, sb)}, tied) == "lattice_hnf"
    res = solve_relation(a, b, shared=True)
    assert (res.same, res.inside, res.contains) == ("never", "never", "never")


def test_lattice_directed_cone_catches_what_hnf_cannot():
    # Single-dim NFA: 0 -> 1 (v=+1), 1 -> 1 (v=+1), final={1}.
    # Cycle lattice is Z (so HNF cannot rule it out), but every walk has weight >= 1.
    n = NFA(edges=[[(None, 1, ())], [(None, 1, ())]], start=0, finals={1})
    vec = {(0, 0): [1], (1, 0): [1]}
    assert _hnf_obstructs(n, vec, 1) is False
    from wend._experimental.word_eq import _directed_count_obstructs

    assert _directed_count_obstructs(n, vec, [("chars", "u0", "u1")]) is True


# -- 2. Symbolic word-equation & conjugacy tests -------------------------------


def test_conjugacy_character_and_segment_cases():
    p, q = Param("p"), Param("q")
    s = SubPath("s")
    f = Param("f", type=bool)

    # #153 §7: x{p}/{q}.txt vs x{p}/{p}-{q} -> q.txt = p-q (impossible)
    a = P(T(t"x{p}")) / T(t"{q}.txt")
    b = P(T(t"x{p}")) / T(t"{p}-{q}")
    r = solve_relation(a, b, shared=True)
    assert (r.same, r.inside, r.contains) == ("never", "never", "never")

    # #160 §6: /True/{f}/{s...}/x.txt vs /True/{f}/True/{f}/{s...}
    a2 = P("/True") / f / s / "x.txt"
    b2 = P("/True") / f / "True" / f / s
    r2 = solve_relation(a2, b2, shared=True)
    assert r2.same == "never" and r2.inside == "never"
    assert r2.contains != "sometimes"
    f_any = Param("f")
    a2_u = P("/True") / f_any / s / "x.txt"
    b2_u = P("/True") / f_any / "True" / f_any / s
    r2_u = solve_relation(a2_u, b2_u, shared=True)
    assert r2_u.same == "never" and r2_u.inside == "never"
    assert r2_u.contains == "sometimes"
    _verify_all_examples(a2_u, b2_u, r2_u)

    # Segment conjugacy solvable: a/{s}/x/y vs a/y/x/{s} -> s="y"
    a3, b3 = P("a") / s / "x" / "y", P("a") / "y" / "x" / s
    r3 = solve_relation(a3, b3, shared=True)
    assert r3.same == "sometimes" and r3.reasons["same"] == "conjugacy"
    assert r3.inside == "never" and r3.contains == "never"
    _verify_all_examples(a3, b3, r3)

    # Segment conjugacy unsolvable: a/{s}/x/z vs a/y/x/{s}
    a4, b4 = P("a") / s / "x" / "z", P("a") / "y" / "x" / s
    r4 = solve_relation(a4, b4, shared=True)
    assert (r4.same, r4.inside, r4.contains) == ("never", "never", "never")

    # Segment conjugacy repeated root: a/{s}/x/x vs a/x/x/{s}
    a5, b5 = P("a") / s / "x" / "x", P("a") / "x" / "x" / s
    r5 = solve_relation(a5, b5, shared=True)
    assert r5.same == "sometimes"
    _verify_all_examples(a5, b5, r5)

    # Character conjugacy with single variable deficit: {q}ab vs {p}a{q} -> p='b', q='b'
    a6, b6 = P("d") / T(t"{q}ab"), P("d") / T(t"{p}a{q}")
    r6 = solve_relation(a6, b6, shared=True)
    assert r6.same == "sometimes"
    _verify_all_examples(a6, b6, r6)


def test_cross_position_and_role_separation():
    root, q, c, p = Param("root"), Param("q"), Param("c"), Param("p")

    # #135 §5: {root}/{q}/{c}/{q} vs /{c}/{p}-{q}/x.txt
    a = P(root) / q / c / q
    b = P("/") / c / T(t"{p}-{q}") / "x.txt"
    r_bi = solve_relation(a, b, shared=True, builtin_values=True)
    assert r_bi.same == "never" and r_bi.contains == "never"

    # Hyphenated literal distinguishes builtin_values=True vs False:
    b_hy = P("/") / c / T(t"{p}-{q}") / "x-y.txt"
    assert solve_relation(a, b_hy, shared=True, builtin_values=True).same == "never"
    r_nb = solve_relation(a, b_hy, shared=True, builtin_values=False)
    assert r_nb.same == "sometimes"
    _verify_all_examples(a, b_hy, r_nb)

    # Direct witness confirmation with custom __fspath__ / __format__:
    x = Param("x")
    a_r, b_r = P("d") / x, P("d") / T(t"{x}-z")
    w = _SplitFormat("a-z", "a")
    assert a_r.render(x=w) == b_r.render(x=w) == "d/a-z"
    assert solve_relation(a_r, b_r, shared=True, builtin_values=False).same == "sometimes"
    assert solve_relation(a_r, b_r, shared=True, builtin_values=True).same == "never"


def test_conflicting_defaults_and_dotdot():
    ra, rb = Param("root", default="a"), Param("root", default="b")
    a, b = P(ra) / "x", P(rb) / "x"
    assert a.render({}) == "a/x" and b.render({}) == "b/x"
    r = solve_relation(a, b, shared=True)
    assert r.same != "always" and r.same != "never"

    # .. segment inside parent: a/.. is strictly inside a lexically
    a_dd, b_dd = P("a") / "..", P("a")
    assert lexically(a_dd.render({}), b_dd.render({})) == "inside"
    assert solve_relation(a_dd, b_dd).inside != "never"


def test_bool_non_plain_format_not_counted():
    f = Param("f", type=bool)
    a = P("d") / T(t"{f}") / T(t"{f:>5}")
    b = P("d") / "True" / "    1"
    assert a.render(f=True) == b.render({}) == "d/True/    1"
    assert solve_relation(a, b, shared=True).same != "never"


# -- 3. Exhaustive small-domain control ----------------------------------------


_SMALL_TEXT = ["", ".", "..", "a", "b", "a-b", "x.txt", "a/b"]
_SMALL_SEG = ["a", "b", "x.txt", "a-b"]
_SMALL_SPLICE = ["", "a", "b", "a/b", "x.txt", "y/x"]
_SMALL_ROOT = ["", "/", "//", "a", "/a", "a/.."]
_SMALL_CUSTOM = [_SplitFormat("a", "b"), _SplitFormat("a-z", "a"), _SplitFormat("x.txt", "y")]


def _check_exhaustive(
    a: Any, b: Any, *, shared: bool, builtin_values: bool, domains: dict[str, list[Any]]
) -> None:
    r = solve_relation(a, b, shared=shared, builtin_values=builtin_values)
    _verify_all_examples(a, b, r)
    if shared:
        names = sorted(a.param_names | b.param_names)
        for combo in itertools.product(*(domains[n] for n in names)):
            env = dict(zip(names, combo, strict=True))
            pa, pb = rendered(a, env), rendered(b, env)
            if pa is None or pb is None:
                continue
            h = lexically(pa, pb)
            for q in HOWS:
                assert not (r[q] == "never" and h == q), (
                    f"FALSE NEVER {q} ({r.reasons[q]}): {a.pattern} vs {b.pattern} env={env} {pa!r} {pb!r}"
                )
                assert not (r[q] == "always" and h != q), (
                    f"FALSE ALWAYS {q} ({r.reasons[q]}): {a.pattern} vs {b.pattern} env={env} {pa!r} {pb!r}"
                )
    else:
        na, nb = sorted(a.param_names), sorted(b.param_names)
        for ca in itertools.product(*(domains[n] for n in na)):
            ea = dict(zip(na, ca, strict=True))
            pa = rendered(a, ea)
            if pa is None:
                continue
            for cb in itertools.product(*(domains[n] for n in nb)):
                eb = dict(zip(nb, cb, strict=True))
                pb = rendered(b, eb)
                if pb is None:
                    continue
                h = lexically(pa, pb)
                for q in HOWS:
                    assert not (r[q] == "never" and h == q), (
                        f"FALSE NEVER {q} ({r.reasons[q]}): {a.pattern} vs {b.pattern} {ea} {eb} {pa!r} {pb!r}"
                    )
                    assert not (r[q] == "always" and h != q), (
                        f"FALSE ALWAYS {q} ({r.reasons[q]}): {a.pattern} vs {b.pattern} {ea} {eb} {pa!r} {pb!r}"
                    )


def test_exhaustive_small_domain_adversarial():
    s = SubPath("s")
    p, q, x, root = Param("p"), Param("q"), Param("x"), Param("root")
    f = Param("f", type=bool)
    n = Param("n", type=int)

    domains_builtin = {
        "s": _SMALL_SPLICE,
        "p": _SMALL_TEXT,
        "q": _SMALL_TEXT,
        "x": _SMALL_TEXT,
        "root": _SMALL_ROOT,
        "f": [False, True],
        "n": [0, 1, 2],
    }
    domains_custom = {
        **domains_builtin,
        "x": [*_SMALL_SEG, *_SMALL_CUSTOM],
        "q": [*_SMALL_SEG, *_SMALL_CUSTOM],
    }

    cases = [
        (P("b") / s / s / "x.txt", P("b") / s / s),
        (P("a") / s / "x" / "y", P("a") / "y" / "x" / s),
        (P("a") / s / "x" / "z", P("a") / "y" / "x" / s),
        (P(T(t"x{p}")) / T(t"{q}.txt"), P(T(t"x{p}")) / T(t"{p}-{q}")),
        (P("d") / x, P("d") / T(t"{x}-z")),
        (P("d") / T(t"{f}") / T(t"{f:>5}"), P("d") / "True" / "    1"),
        (P("d") / T(t"{n}") / T(t"{n:02d}"), P("d") / "1" / "01"),
        (P(root) / "a", P("a") / ".."),
        (P(root) / x, P("a") / x),
        (P(Param("p", default="a")) / "x", P(Param("p", default="b")) / "x"),
    ]
    for a, b in cases:
        for shared in (True, False):
            _check_exhaustive(a, b, shared=shared, builtin_values=True, domains=domains_builtin)
            _check_exhaustive(a, b, shared=shared, builtin_values=False, domains=domains_custom)


# -- 4. Derandomized Hypothesis property tests ---------------------------------


ANY_PAIR = st.one_of(pairs(), renamed(), under_one_head())


@settings(
    max_examples=120,
    deadline=None,
    database=None,
    derandomize=True,
    suppress_health_check=list(HealthCheck),
    phases=[Phase.generate],
)
@given(pair=ANY_PAIR)
def test_property_soundness_and_verified_witnesses(pair: tuple[Any, Any]):
    a, b = pair
    for shared, builtin in ((True, False), (True, True), (False, False), (False, True)):
        r = solve_relation(
            a,
            b,
            shared=shared,
            builtin_values=builtin,
            use_languages=True,
            budget_steps=1_500,
            language_budget=80_000,
        )
        _verify_all_examples(a, b, r)
        if shared:
            names = sorted(a.param_names | b.param_names)
            for combo in itertools.islice(itertools.product(*(POOL[k] for k in names)), 150):
                env = dict(zip(names, combo, strict=True))
                pa, pb = rendered(a, env), rendered(b, env)
                if pa is None or pb is None:
                    continue
                h = lexically(pa, pb)
                for q in HOWS:
                    assert not (r[q] == "never" and h == q), (
                        q,
                        r.reasons[q],
                        a.pattern,
                        b.pattern,
                        env,
                        pa,
                        pb,
                    )
                    assert not (r[q] == "always" and h != q), (
                        q,
                        r.reasons[q],
                        a.pattern,
                        b.pattern,
                        env,
                        pa,
                        pb,
                    )
        else:
            na, nb = sorted(a.param_names), sorted(b.param_names)
            ea = [
                dict(zip(na, c, strict=True))
                for c in itertools.islice(itertools.product(*(POOL[k] for k in na)), 30)
            ]
            eb = [
                dict(zip(nb, c, strict=True))
                for c in itertools.islice(itertools.product(*(POOL[k] for k in nb)), 30)
            ]
            for xa in ea:
                pa = rendered(a, xa)
                if pa is None:
                    continue
                for xb in eb:
                    pb = rendered(b, xb)
                    if pb is None:
                        continue
                    h = lexically(pa, pb)
                    for q in HOWS:
                        assert not (r[q] == "never" and h == q), (
                            q,
                            r.reasons[q],
                            a.pattern,
                            b.pattern,
                            (xa, xb),
                            pa,
                            pb,
                        )
                        assert not (r[q] == "always" and h != q), (
                            q,
                            r.reasons[q],
                            a.pattern,
                            b.pattern,
                            (xa, xb),
                            pa,
                            pb,
                        )


# -- 5. Deterministic mutant-kill harness (11 targeted mutants) ----------------


def _check_mutant_killed(mutant_name: str, cfg: SolverConfig) -> bool:
    """Return True iff the given mutant violates a soundness or power oracle."""
    s = SubPath("s")
    p, q, x = Param("p"), Param("q"), Param("x")
    f = Param("f", type=bool)

    if mutant_name == "drop_hnf":
        a, b = P("b") / s / s / "x.txt", P("b") / s / s
        sa, sb = Side("a"), Side("b")
        both = product(_lang(a, sa), _lang(b, sb))
        return lattice_never(both, {"a": (a, sa), "b": (b, sb)}, frozenset(), cfg=cfg) is None

    if mutant_name == "hnf_wrong_sign":
        n = NFA(edges=[[(None, 1, ())], [(None, 0, ())]], start=0, finals={1})
        vec = {(0, 0): [1], (1, 0): [2]}
        return not _hnf_obstructs(n, vec, 1, wrong_sign=cfg.hnf_wrong_sign)

    if mutant_name == "ignore_role_separation":
        a, b = P("d") / x, P("d") / T(t"{x}-z")
        w = _SplitFormat("a-z", "a")
        assert a.render(x=w) == b.render(x=w)
        r = solve_relation(a, b, shared=True, builtin_values=False, _config=cfg)
        return r.same == "never"

    if mutant_name == "ignore_conflicting_defaults":
        a = P("d") / SubPath("s", default="a")
        b = P("d") / SubPath("s", default="")
        assert lexically(a.render({}), b.render({})) == "inside"
        r = solve_relation(a, b, shared=True, _config=cfg)
        return r.inside == "never"

    if mutant_name == "include_finite_dims":
        a = P("d") / T(t"{f}") / T(t"{f:>5}")
        b = P("d") / "True" / "    1"
        assert a.render(f=True) == b.render({})
        sa, sb = Side("a"), Side("b")
        both = product(_lang(a, sa), _lang(b, sb))
        return lattice_never(both, {"a": (a, sa), "b": (b, sb)}, frozenset({"f"}), cfg=cfg) is not None

    if mutant_name == "drop_dotdot_guard":
        a, b = P(Param("root")) / "..", P("a")
        assert lexically(a.render(root="a"), b.render({})) == "inside"
        r = solve_relation(a, b, shared=True, _config=cfg)
        return r.inside == "never"

    if mutant_name == "drop_branch_exhaustion":
        a = P("d") / T(t"{p}{q}")
        b = P("d") / T(t"{q}{p}")
        assert a.render(p="a", q="a") == b.render(p="a", q="a")
        r = solve_relation(a, b, shared=True, budget_steps=1, use_languages=False, _config=cfg)
        return r.same == "never"

    if mutant_name == "wrong_conjugacy_check":
        a, b = P("a") / s / "x" / "y", P("a") / "y" / "x" / s
        assert a.render(s="y") == b.render(s="y")
        r = solve_relation(a, b, shared=True, _config=cfg)
        return r.same == "never"

    if mutant_name == "merge_seps_and_chars":
        a, b = P(x) / x, P("a") / "a"
        assert a.render(x="a") == b.render({})
        sa, sb = Side("a"), Side("b")
        both = product(_lang(a, sa), _lang(b, sb))
        return lattice_never(both, {"a": (a, sa), "b": (b, sb)}, frozenset({"x"}), cfg=cfg) is not None

    if mutant_name == "skip_verify_witness":
        xi = Param("x", type=int)
        a, b = P("d") / xi, P("d") / "notanint"
        r = solve_relation(a, b, shared=True, builtin_values=True, _config=cfg)
        if not r.examples:
            return False
        ex = r.examples[0]
        try:
            pa = a.render(ex.a_bindings)
            pb = b.render(ex.b_bindings)
            return lexically(pa, pb) != ex.how
        except Exception:  # noqa: BLE001
            return True

    if mutant_name == "ignore_kind_for_seps":
        a, b = P(x) / x, P("a") / "a"
        assert a.render(x="a") == b.render({})
        sa, sb = Side("a"), Side("b")
        both = product(_lang(a, sa), _lang(b, sb))
        return lattice_never(both, {"a": (a, sa), "b": (b, sb)}, frozenset({"x"}), cfg=cfg) is not None

    raise ValueError(f"unknown mutant: {mutant_name}")


MUTANTS = [
    ("drop_hnf", SolverConfig(use_lattice_hnf=False)),
    ("hnf_wrong_sign", SolverConfig(hnf_wrong_sign=True)),
    ("ignore_role_separation", SolverConfig(ignore_role_separation=True)),
    ("ignore_conflicting_defaults", SolverConfig(ignore_conflicting_defaults=True)),
    ("include_finite_dims", SolverConfig(include_finite_dims=True)),
    ("drop_dotdot_guard", SolverConfig(drop_dotdot_guard=True)),
    ("drop_branch_exhaustion", SolverConfig(drop_branch_exhaustion=True)),
    ("wrong_conjugacy_check", SolverConfig(wrong_conjugacy_check=True)),
    ("merge_seps_and_chars", SolverConfig(merge_seps_and_chars=True)),
    ("skip_verify_witness", SolverConfig(skip_verify_witness=True)),
    ("ignore_kind_for_seps", SolverConfig(ignore_kind_for_seps=True)),
]


@pytest.mark.parametrize(("name", "cfg"), MUTANTS)
def test_mutant_is_killed(name: str, cfg: SolverConfig):
    # Sanity check: the unmutated default configuration MUST pass (not be killed).
    assert not _check_mutant_killed(name, SolverConfig()), f"baseline failed {name}"
    # The mutant MUST be killed deterministically.
    assert _check_mutant_killed(name, cfg), f"mutant SURVIVED: {name}"

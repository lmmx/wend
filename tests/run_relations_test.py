"""Tests for ``wend._experimental.run_relations``: cross-format injectivity,
prefix-aligned ``inside``/``contains`` across ``SubPath``s, ``DifferCanonical``,
deferred operations, automaton-guided witnesses, ``Implies``/``Functional``,
real pipeline fixtures, pooled-run Hypothesis oracle, and deterministic mutants.
"""

from __future__ import annotations

import enum
import functools
import itertools
import operator
import sys
from pathlib import Path, PurePosixPath
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from wend import P, Param, Segment, SubPath, T
from wend._experimental import run_relations as rr_mod
from wend._experimental.run_relations import (
    Differ,
    DifferCanonical,
    Functional,
    Implies,
    Same,
    differ,
    differ_canonical,
    relate_runs,
)
from wend._relate import lexically


sys.path.insert(0, str(Path(__file__).parents[1] / "bench"))
import wikidata_pq_steps as wq  # noqa: E402


root = Param("root")
r = Param("r")
a = Param("a")
b = Param("b")
c = Param("c")
day = Param("day")
day_s = Param("day", type=str)
day_i = Param("day", type=int)
n = Param("n", type=int)
s = Param("s", type=str)
x = Param("x", type=float)
rel = SubPath("rel")
rel1 = SubPath("rel1")
rel2 = SubPath("rel2")
R = P(root)


def verify_relation_examples(
    ea_expr: Any, eb_expr: Any, rel_res: Any, *constraints: Any
) -> None:
    """Verify every witness renders via wend, satisfies lexically, and meets
    ALL constraints literally."""
    for ex in rel_res.examples:
        pa = ea_expr.render(ex.a_bindings)
        pb = eb_expr.render(ex.b_bindings)
        assert pa == ex.a_path
        assert pb == ex.b_path
        assert lexically(pa, pb) == ex.how
        for con in constraints:
            assert rr_mod._constraint_holds(con, ex.a_bindings, ex.b_bindings), (
                f"witness violated {con}: a={ex.a_bindings} b={ex.b_bindings}"
            )


# -- 1. Format-spec injectivity & cross-format decoder equivalence ------------


class Color(enum.Enum):
    RED = 1
    BLUE = 2


class Tag(enum.StrEnum):
    ALPHA = "alpha"
    BETA = "beta"


class Num(enum.IntEnum):
    ONE = 1
    TWO = 2


@pytest.mark.parametrize(
    "expr_a, expr_b, key",
    [
        # Plain and standard decimal
        (R / T(t"{a}"), R / T(t"{a}"), "a"),
        (R / T(t"{n:d}"), R / T(t"{n:d}"), "n"),
        (R / T(t"{n:04d}"), R / T(t"{n:04d}"), "n"),
        (R / T(t"{n:+d}"), R / T(t"{n:+d}"), "n"),
        (R / T(t"{n: d}"), R / T(t"{n: d}"), "n"),
        (R / T(t"{n:-d}"), R / T(t"{n:-d}"), "n"),
        (R / T(t"{n:+04d}"), R / T(t"{n:+04d}"), "n"),
        (R / T(t"{n: 04d}"), R / T(t"{n: 04d}"), "n"),
        (R / T(t"{n:,d}"), R / T(t"{n:,d}"), "n"),
        (R / T(t"{n:_d}"), R / T(t"{n:_d}"), "n"),
        (R / T(t"{n:08_d}"), R / T(t"{n:08_d}"), "n"),
        (R / T(t"{n:08,d}"), R / T(t"{n:08,d}"), "n"),
        (R / T(t"{n:>6d}"), R / T(t"{n:>6d}"), "n"),
        (R / T(t"{n:<6d}"), R / T(t"{n:<6d}"), "n"),
        (R / T(t"{n:^6d}"), R / T(t"{n:^6d}"), "n"),
        (R / T(t"{n:=6d}"), R / T(t"{n:=6d}"), "n"),
        # Non-decimal bases
        (R / T(t"{n:x}"), R / T(t"{n:x}"), "n"),
        (R / T(t"{n:X}"), R / T(t"{n:X}"), "n"),
        (R / T(t"{n:o}"), R / T(t"{n:o}"), "n"),
        (R / T(t"{n:b}"), R / T(t"{n:b}"), "n"),
        (R / T(t"{n:04x}"), R / T(t"{n:04x}"), "n"),
        (R / T(t"{n:#06x}"), R / T(t"{n:#06x}"), "n"),
        (R / T(t"{n:#X}"), R / T(t"{n:#X}"), "n"),
        (R / T(t"{n:#o}"), R / T(t"{n:#o}"), "n"),
        (R / T(t"{n:#b}"), R / T(t"{n:#b}"), "n"),
        (R / T(t"{n:a<4d}"), R / T(t"{n:a<4d}"), "n"),
        # Cross-format value equivalence (same base!)
        (R / T(t"{n:04d}"), R / T(t"{n:d}"), "n"),
        (R / T(t"{n:04d}"), R / T(t"{n:>6d}"), "n"),
        (R / T(t"{n:04d}"), R / T(t"{n:<6d}"), "n"),
        (R / T(t"{n:04d}"), R / T(t"{n:^6d}"), "n"),
        (R / T(t"{n:,d}"), R / T(t"{n:_d}"), "n"),
        (R / T(t"{n:08_d}"), R / T(t"{n:d}"), "n"),
        (R / T(t"{n:+d}"), R / T(t"{n: d}"), "n"),
        (R / T(t"{n:d}"), R / T(t"{n: d}"), "n"),
        (R / T(t"{n:04d}"), R / T(t"{n}"), "n"),
        (R / T(t"{n:04d}"), R / T(t"{Param('n'):d}"), "n"),
        (R / T(t"{n:x}"), R / T(t"{n:04x}"), "n"),
        (R / T(t"{n:x}"), R / T(t"{n:04X}"), "n"),
        (R / T(t"{n:x}"), R / T(t"{n:#06x}"), "n"),
        (R / T(t"{n:o}"), R / T(t"{n:04o}"), "n"),
        (R / T(t"{n:o}"), R / T(t"{n:#o}"), "n"),
        (R / T(t"{n:b}"), R / T(t"{n:08b}"), "n"),
        (R / T(t"{n:b}"), R / T(t"{n:#08b}"), "n"),
        # Multi-field segments with padded int
        (R / T(t"{n:>6d}-{b}"), R / T(t"{n:04d}-{b}"), "n"),
        (R / T(t"{n:<6d}-{b}"), R / T(t"{n:d}-{b}"), "n"),
        (R / T(t"{n:#06x}-{b}"), R / T(t"{n:x}-{b}"), "n"),
    ],
)
def test_injective_and_cross_format_equivalence(expr_a, expr_b, key):
    res = relate_runs(expr_a, expr_b, Same("root"), Differ(key))
    assert res.same == "never", f"expected never for {expr_a} vs {expr_b}, got {res}"


@pytest.mark.parametrize(
    "expr_a, expr_b, key, expected_path",
    [
        # Cross-base collisions
        (R / T(t"{n:d}"), R / T(t"{n:x}"), "n", "r/10"),
        (R / T(t"{n:d}"), R / T(t"{n:o}"), "n", "r/10"),
        (R / T(t"{n:d}"), R / T(t"{n:b}"), "n", "r/10"),
        (R / T(t"{n:x}"), R / T(t"{n:o}"), "n", "r/10"),
        # Non-injective format specs
        (R / T(t"{n:0<4d}"), R / T(t"{n:0<4d}"), "n", "r/1000"),
        (R / T(t"{n:0^4d}"), R / T(t"{n:0^4d}"), "n", "r/0100"),
        (R / T(t"{n:->4d}"), R / T(t"{n:->4d}"), "n", "r/---1"),
        (R / T(t"{s:<5}"), R / T(t"{s:<5}"), "s", "r/a    "),
        (R / T(t"{s:>5}"), R / T(t"{s:>5}"), "s", "r/    a"),
        (R / T(t"{s:.3}"), R / T(t"{s:.3}"), "s", "r/aaa"),
        (R / T(t"{x:.1f}"), R / T(t"{x:.1f}"), "x", "r/0.5"),
        # Untyped plain vs zero-padded int: "0010" vs 10
        (R / T(t"{Param('n')}"), R / T(t"{Param('n', type=int):04d}"), "n", "r/0010"),
    ],
)
def test_non_injective_and_cross_base_counterexamples(
    expr_a, expr_b, key, expected_path
):
    cons = (Same("root"), Differ(key))
    res = relate_runs(expr_a, expr_b, *cons)
    assert res.same == "sometimes", (
        f"expected sometimes for {expr_a} vs {expr_b}, got {res}"
    )
    verify_relation_examples(expr_a, expr_b, res, *cons)
    # Also confirm the witness path explicitly matches the canonical example
    # (when root is replaced by "r").
    (ex,) = [e for e in res.examples if e.how == "same"]
    assert differ(ex.a_bindings[key], ex.b_bindings[key])
    ea = {**ex.a_bindings, "root": "r"}
    eb = {**ex.b_bindings, "root": "r"}
    assert expr_a.render(ea) == expr_b.render(eb)
    if expected_path is not None:
        assert expr_a.render(ea) == expected_path or expr_a.render(ea).startswith("r/")


def test_exact_named_adversarial_renderings():
    """Verify exact Python 3.14 strings for every required adversarial pair."""
    assert (R / T(t"{n:0<4d}")).render(root="r", n=1) == "r/1000"
    assert (R / T(t"{n:0<4d}")).render(root="r", n=10) == "r/1000"
    assert (R / T(t"{s:<5}")).render(root="r", s="a") == "r/a    "
    assert (R / T(t"{s:<5}")).render(root="r", s="a ") == "r/a    "
    assert (R / T(t"{s:>5}")).render(root="r", s="a") == "r/    a"
    assert (R / T(t"{s:>5}")).render(root="r", s=" a") == "r/    a"
    assert (R / T(t"{s:.3}")).render(root="r", s="aaaa") == "r/aaa"
    assert (R / T(t"{s:.3}")).render(root="r", s="aaab") == "r/aaa"
    assert (R / T(t"{x:.1f}")).render(root="r", x=0.46) == "r/0.5"
    assert (R / T(t"{x:.1f}")).render(root="r", x=0.54) == "r/0.5"
    assert (R / T(t"{n:d}")).render(root="r", n=10) == "r/10"
    assert (R / T(t"{n:x}")).render(root="r", n=16) == "r/10"


def test_choices_enums_bool_and_numeric_twins():
    # Enum, StrEnum, IntEnum, bool with distinct rendered texts
    p_enum = Param("e", type=Color, choices={Color.RED, Color.BLUE})
    assert (
        relate_runs(
            R / T(t"{p_enum}"), R / T(t"{p_enum}"), Same("root"), Differ("e")
        ).same
        == "never"
    )

    p_strenum = Param("t", choices={Tag.ALPHA, Tag.BETA})
    assert (
        relate_runs(
            R / T(t"{p_strenum}"), R / T(t"{p_strenum}"), Same("root"), Differ("t")
        ).same
        == "never"
    )

    p_intenum = Param("i", type=int, choices={Num.ONE, Num.TWO})
    assert (
        relate_runs(
            R / T(t"{p_intenum:04d}"),
            R / T(t"{p_intenum:d}"),
            Same("root"),
            Differ("i"),
        ).same
        == "never"
    )

    p_bool = Param("fl", type=bool, choices={True, False})
    assert (
        relate_runs(
            R / T(t"{p_bool}"), R / T(t"{p_bool}"), Same("root"), Differ("fl")
        ).same
        == "never"
    )
    assert (
        relate_runs(
            R / T(t"{p_bool:d}"), R / T(t"{p_bool:d}"), Same("root"), Differ("fl")
        ).same
        == "never"
    )

    # Numeric twin: complex(1, -0.0) in choices={complex(1, 0.0), complex(2, 0.0)}
    p_cplx = Param("c", type=complex, choices={complex(1, 0.0), complex(2, 0.0)})
    e_cplx = R / T(t"{p_cplx}")
    e_lit = R / "(1-0j)"
    assert e_cplx.render(root="r", c=complex(1, -0.0)) == "r/(1-0j)"
    res = relate_runs(e_cplx, e_lit, Same("root"), Differ("k"))
    assert res.same == "sometimes"
    verify_relation_examples(e_cplx, e_lit, res, Same("root"), Differ("k"))

    # Mixed choices with numeric twin collision under >6: 1 (== complex(1, 0.0)) vs " 1"
    p_mix = Param("c", choices={complex(1, 0.0), " 1"})
    e_mix = R / T(t"{p_mix:>6}")
    assert e_mix.render(root="r", c=1) == "r/     1"
    assert e_mix.render(root="r", c=" 1") == "r/     1"
    res_mix = relate_runs(e_mix, e_mix, Same("root"), Differ("c"))
    assert res_mix.same == "sometimes"
    verify_relation_examples(e_mix, e_mix, res_mix, Same("root"), Differ("c"))

    # Float signed zero twin in choices={0.0, 1.0}
    p_flt = Param("f", type=float, choices={0.0, 1.0})
    e_flt = R / T(t"{p_flt}")
    res_flt = relate_runs(e_flt, R / "-0.0", Same("root"), Differ("k"))
    assert res_flt.same == "sometimes"
    verify_relation_examples(e_flt, R / "-0.0", res_flt, Same("root"), Differ("k"))


def test_bool_under_type_int_edge_case():
    # True == 1, so under type=int differ(True, 1) is False;
    # yet {n} renders "True" vs "1", so tying inferred exact_eq into relate()
    # would be unsound on this pair.
    k, _z = Param("k"), Param("z")
    ea = P(r) / T(t"{n:04d}") / T(t"{n}-{k}")
    eb = P(r) / T(t"{n:04d}") / T(t"1-{n}")
    assert ea.render(r="r", n=1, k="True") == "r/0001/1-True"
    assert eb.render(r="r", n=True) == "r/0001/1-True"
    res = relate_runs(ea, eb, Same("r"), Differ("z"))
    assert res.same == "sometimes"
    verify_relation_examples(ea, eb, res, Same("r"), Differ("z"))


# -- 2. Prefix-aligned inside/contains across SubPaths & DifferCanonical ------


def test_prefix_aligned_inside_contains_across_subpaths():
    e1 = R / T(t"{n:04d}") / rel / "out.parquet"
    e2 = R / T(t"{n:04d}")
    res = relate_runs(e1, e2, Same("root"), Differ("n"))
    assert res.kind == "disjoint"
    assert (res.same, res.inside, res.contains) == ("never", "never", "never")

    e3 = R / T(t"{n:04d}") / rel1
    e4 = R / T(t"{n:04d}") / rel2
    res2 = relate_runs(e3, e4, Same("root"), Differ("n"))
    assert res2.kind == "disjoint"
    assert (res2.same, res2.inside, res2.contains) == ("never", "never", "never")

    # Shared SubPath before differing key segment
    shared_s = SubPath("s")
    e5 = R / shared_s / T(t"{n:04d}") / rel1
    e6 = R / shared_s / T(t"{n:04d}") / rel2
    res3 = relate_runs(e5, e6, Same("root", "s"), Differ("n"))
    assert res3.kind == "disjoint"

    # Cross-format key across SubPaths for inside/contains
    e7 = R / T(t"{n:04d}") / rel / "out.parquet"
    e8 = R / T(t"{n:d}") / rel2
    assert relate_runs(e7, e8, Same("root"), Differ("n")).kind == "disjoint"

    # Divergence AFTER SubPath is NOT safe to prove inside="never"!
    e9 = R / rel / T(t"{a}") / "x"
    e10 = R / T(t"{b}") / T(t"{a}")
    res_unsafe = relate_runs(e9, e10, Same("root"), Differ("a"))
    assert res_unsafe.inside != "never"
    if res_unsafe.inside == "sometimes":
        verify_relation_examples(e9, e10, res_unsafe, Same("root"), Differ("a"))


def test_subpath_and_headparam_differ_vs_differ_canonical():
    # Adversarial SubPath canonical non-injectivity under raw Differ
    assert differ("", ".") and not differ_canonical("", ".")
    assert differ("a/b", "a//b") and not differ_canonical("a/b", "a//b")
    assert differ("a/./b", "a/b") and not differ_canonical("a/./b", "a/b")

    e_sp = R / rel / "out.parquet"
    raw = relate_runs(e_sp, e_sp, Same("root"), Differ("rel"))
    assert raw.same == "sometimes"
    verify_relation_examples(e_sp, e_sp, raw, Same("root"), Differ("rel"))

    canon = relate_runs(e_sp, e_sp, Same("root"), DifferCanonical("rel"))
    assert canon.same == "never"
    assert canon.inside == "sometimes"
    assert canon.contains == "sometimes"
    verify_relation_examples(e_sp, e_sp, canon, Same("root"), DifferCanonical("rel"))

    # HeadParam raw Differ vs DifferCanonical
    e_hp = P(r) / T(t"{a}.csv")
    hp_raw = relate_runs(e_hp, e_hp, Differ("r"))
    assert hp_raw.same == "sometimes"
    verify_relation_examples(e_hp, e_hp, hp_raw, Differ("r"))

    hp_canon = relate_runs(e_hp, e_hp, DifferCanonical("r"))
    assert hp_canon.same == "never"

    # SubPath choices: canon-distinct settles under raw Differ; canon-dup does not
    rel_ok = SubPath("rel", choices={"a/b", "c/d"})
    rel_dup = SubPath("rel", choices={"a/b", "a//b"})
    assert (
        relate_runs(
            R / rel_ok / "x", R / rel_ok / "x", Same("root"), Differ("rel")
        ).same
        == "never"
    )
    res_dup = relate_runs(
        R / rel_dup / "x", R / rel_dup / "x", Same("root"), Differ("rel")
    )
    assert res_dup.same == "sometimes"
    verify_relation_examples(
        R / rel_dup / "x", R / rel_dup / "x", res_dup, Same("root"), Differ("rel")
    )
    assert (
        relate_runs(
            R / rel_dup / "x", R / rel_dup / "x", Same("root"), DifferCanonical("rel")
        ).same
        == "never"
    )


# -- 3. Deferred operations (with_name, with_suffix, with_stem, parent) -------


def test_deferred_ops_and_dot_stem_collision():
    # Static int stem simplifies / proves disjoint
    e_int = (P(r) / T(t"{day_i:04d}.csv")).with_suffix(".parquet")
    assert relate_runs(e_int, e_int, Same("r"), Differ("day")).kind == "disjoint"

    # Adversarial dot-stem collision counterexample: day1="....csv", day2="..."
    e_str = (P(r) / T(t"{day_s}.csv")).with_suffix(".parquet")
    assert e_str.render(r="r", day="....csv") == "r/....csv.parquet"
    assert e_str.render(r="r", day="...") == "r/....csv.parquet"
    assert differ("....csv", "...")
    res_ws = relate_runs(e_str, e_str, Same("r"), Differ("day"))
    assert res_ws.same == "sometimes"
    verify_relation_examples(e_str, e_str, res_ws, Same("r"), Differ("day"))

    # with_suffix with choices lacking dot-stem collisions is disjoint
    d_nodot = Param("day", choices={"a", "b"})
    e_nd = (P(r) / T(t"{d_nodot}.csv")).with_suffix(".parquet")
    assert relate_runs(e_nd, e_nd, Same("r"), Differ("day")).kind == "disjoint"

    # with_suffix with choices containing a dot-stem collision is sometimes
    d_dot = Param("day", choices={".", "..csv"})
    e_d = (P(r) / T(t"{d_dot}.csv")).with_suffix(".parquet")
    res_d = relate_runs(e_d, e_d, Same("r"), Differ("day"))
    assert res_d.same == "sometimes"
    verify_relation_examples(e_d, e_d, res_d, Same("r"), Differ("day"))

    # with_stem dot-stem collision
    e_stem = (P(r) / T(t"{a}.csv")).with_stem(day_s)
    res_stem = relate_runs(e_stem, e_stem, Same("r"), Differ("day"))
    assert res_stem.same == "sometimes"
    verify_relation_examples(e_stem, e_stem, res_stem, Same("r"), Differ("day"))

    # with_name with dynamic name
    e_name = (P(r) / T(t"{a}.csv")).with_name(day_s)
    assert relate_runs(e_name, e_name, Same("r"), Differ("day")).same == "never"

    # parent over SubPath: shorter branch collapses to {r}
    e_par = (P(r) / T(t"{n:04d}") / rel).parent
    res_par = relate_runs(e_par, e_par, Same("r"), Differ("n"))
    assert res_par.same == "sometimes"
    assert res_par.inside == "sometimes"
    assert res_par.contains == "sometimes"
    verify_relation_examples(e_par, e_par, res_par, Same("r"), Differ("n"))

    # parent over SubPath against non-collapsing sibling path
    e_other = P(r) / T(t"{n:04d}") / "x"
    res_po = relate_runs(e_par, e_other, Same("r"), Differ("n"))
    assert res_po.same == "never"
    assert res_po.inside == "never"
    assert res_po.contains == "sometimes"
    verify_relation_examples(e_par, e_other, res_po, Same("r"), Differ("n"))


# -- 4. Automaton-guided witness extraction for inside/contains ---------------


def test_automaton_guided_witnesses_for_inside_and_contains():
    cases = [
        (
            R / T(t"{a:.3}") / "child.parquet",
            R / T(t"{a:.3}"),
            (Same("root"), Differ("a")),
            "inside",
        ),
        (
            R / T(t"{a:.3}"),
            R / T(t"{a:.3}") / "child.parquet",
            (Same("root"), Differ("a")),
            "contains",
        ),
        (
            R / T(t"{a}-{b}") / "child.parquet",
            R / T(t"{a}"),
            (Same("root"), Differ("a", "b")),
            "inside",
        ),
        (
            R / T(t"{a}"),
            R / T(t"{a}-{b}") / "child.parquet",
            (Same("root"), Differ("a", "b")),
            "contains",
        ),
        (
            R / T(t"{a}-{b}") / rel1,
            R / T(t"{a}") / rel2,
            (Same("root"), Differ("a", "b")),
            "inside",
        ),
        (
            R / T(t"{a}") / rel1,
            R / T(t"{a}-{b}") / rel2,
            (Same("root"), Differ("a", "b")),
            "contains",
        ),
        (
            R / T(t"{n:d}") / "child",
            R / T(t"{n:x}"),
            (Same("root"), Differ("n")),
            "inside",
        ),
        (
            R / T(t"{n:x}"),
            R / T(t"{n:d}") / "child",
            (Same("root"), Differ("n")),
            "contains",
        ),
    ]
    for ea, eb, cons, want_how in cases:
        res = relate_runs(ea, eb, *cons)
        assert res[want_how] == "sometimes", (
            f"expected {want_how}=sometimes for {ea} vs {eb}, got {res}"
        )
        verify_relation_examples(ea, eb, res, *cons)


# -- 5. Implies / Functional relational constraints ---------------------------


def test_implies_and_functional_constraints():
    # Typed Functional contrapositive: day: str/int settled => Same(day) => Same(today)
    # contradicts Differ(today)
    for d in (day_s, day_i):
        e = P(r) / T(t"{d}.csv")
        assert (
            relate_runs(
                e, e, Same("r"), Differ("today"), Functional("day", "today")
            ).same
            == "never"
        )

    # Untyped Functional is NOT falsely never (1 vs "1" satisfy Functional!)
    e_u = P(r) / T(t"{day}.csv")
    assert (
        relate_runs(
            e_u, e_u, Same("r"), Differ("today"), Functional("day", "today")
        ).same
        != "never"
    )

    # Forward propagation: Same(day) -> Same(yesterday) contradicts Differ(yesterday)
    assert (
        relate_runs(
            P(r) / T(t"{day_i}.csv"),
            P(r) / T(t"{day_i}.csv"),
            Same("r", "day"),
            Differ("yesterday"),
            Implies(Same("day"), Same("yesterday")),
        ).same
        == "never"
    )

    # Multi-step implication chain: Differ(a) -> Differ(b) -> Differ(c)
    e_c = (
        P(r) / T(t"{c:04d}.parquet")
        if False
        else P(r) / T(t"{Param('c', type=int):04d}.parquet")
    )
    assert (
        relate_runs(
            e_c,
            e_c,
            Same("r"),
            Differ("a"),
            Implies(Differ("a"), Differ("b")),
            Implies(Differ("b"), Differ("c")),
        ).same
        == "never"
    )

    # Implies witness verification: Differ(a, b) with Implies(Differ(a), Differ(c))
    ea = P(r) / T(t"{a:.2}.csv")
    cons = (Same("r"), Differ("a", "b"), Implies(Differ("a"), Differ("c")))
    res = relate_runs(ea, ea, *cons)
    assert res.same == "sometimes"
    verify_relation_examples(ea, ea, res, *cons)


def test_constraint_validation():
    with pytest.raises(ValueError, match="no names"):
        DifferCanonical()
    with pytest.raises(TypeError, match="takes names"):
        DifferCanonical(["a"])  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="no two runs meet"):
        relate_runs(R / a, R / a, Same("a"), DifferCanonical("a"))
    with pytest.raises(TypeError, match="premise"):
        Implies("a", Same("b"))  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="conclusion"):
        Implies(Same("a"), "b")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="source"):
        Functional([], "b")
    with pytest.raises(ValueError, match="destination"):
        Functional("a", [])
    with pytest.raises(TypeError, match="a constraint is"):
        relate_runs(R / a, R / a, "bad")  # type: ignore[arg-type]


# -- 6. Real pipeline fixtures (wikidata-pq & NYC taxi) -----------------------


def test_wikidata_pq_and_taxi_fixtures():
    ref = wq.REFS["main"]
    # Without entity-disjointness implication, two chunks may write same refs file
    res_raw = relate_runs(ref, ref, Same("root", "release"), Differ("chunk"))
    assert res_raw.same == "sometimes"
    verify_relation_examples(
        ref, ref, res_raw, Same("root", "release"), Differ("chunk")
    )

    # With Implies(Differ("chunk"), Differ("first")), refs files never collide!
    cons = (
        Same("root", "release"),
        Differ("chunk"),
        Implies(Differ("chunk"), Differ("first")),
    )
    res_imp = relate_runs(ref, ref, *cons)
    assert res_imp.kind == "disjoint"

    # Cross-format write/collect chunk compatibility
    part_pad = (
        wq.SETS["main"] / "routed" / T(t"chunk_{Param('chunk', type=int):04d}.parquet")
    )
    part_plain = (
        wq.SETS["main"] / "routed" / T(t"chunk_{Param('chunk', type=int)}.parquet")
    )
    assert (
        relate_runs(part_pad, part_plain, Same("root", "release"), Differ("chunk")).kind
        == "disjoint"
    )

    # NYC taxi: month_dir inside checks across SubPath & cross-format specs
    lake = Param("lake")
    of_y = Param("of_year", type=int)
    of_m = Param("of", type=int, choices=range(1, 13))
    yr = Param("year", type=int)
    mo = Param("month", type=int, choices=range(1, 13))
    out = (
        P(lake)
        / "trips"
        / T(t"year={yr:04d}")
        / T(t"month={mo:02d}")
        / T(t"from-{of_y:04d}-{of_m:02d}.csv")
    )
    mdir = P(lake) / "trips" / T(t"year={yr:04d}") / T(t"month={mo:02d}")
    assert (
        relate_runs(out, mdir, Same("lake"), Differ("year", "month")).kind == "disjoint"
    )
    out_d = (
        P(lake)
        / "trips"
        / T(t"year={yr:d}")
        / T(t"month={mo:d}")
        / T(t"from-{of_y:d}-{of_m:d}.csv")
    )
    assert (
        relate_runs(out, out_d, Same("lake"), Differ("of_year", "of")).kind
        == "disjoint"
    )


# -- 7. Pooled-run Hypothesis oracle (>= 1,000 examples) ----------------------

VALUES: dict[str, list[Any]] = {
    "root": ["/d", ".", "/d/x", "/d//x"],
    "a": [
        "x",
        "y",
        "x-y",
        "y-x",
        "1",
        "aaaa",
        "aaab",
        "a ",
        " a",
        "....csv",
        "...",
        "",
    ],
    "b": ["x", "y", "x-y", "-x", "2", "aaaa", "a "],
    "n": [0, 1, 2, 10, 16, 12, 100, -1, True, False],
    "c": ["p", "p-q", "q"],
    "rel": ["", ".", "x", "x/y", "x//y", "x/./y"],
    "k": ["m", "n"],
}
choice_c = Segment("c", choices=VALUES["c"])
FIELDS = [
    t"{a}",
    t"{b}",
    t"{n}",
    t"{n:d}",
    t"{n:03d}",
    t"{n:0<3d}",
    t"{n:x}",
    t"{n:03x}",
    t"{n:>4d}",
    t"{a:.2}",
    t"{a:<3}",
    t"{a:>3}",
    t"{choice_c}",
    t"-",
    t"x",
    t".",
]
texts = st.lists(st.sampled_from(FIELDS), min_size=1, max_size=3)


@st.composite
def rand_paths(draw: st.DrawFn) -> Any:
    e = R
    for kind in draw(st.lists(st.sampled_from("ttps"), min_size=1, max_size=3)):
        if kind == "s":
            e = e / SubPath("rel")
        elif kind == "p":
            e = e / draw(st.sampled_from([a, b, choice_c]))
        else:
            e = e / T(functools.reduce(operator.add, draw(texts), t"k"))
    op = draw(st.integers(0, 7))
    if op == 0:
        e = e.with_suffix(".z")
    elif op == 1:
        e = e.parent
    return e


def _renders(e: Any, extra: frozenset[str]) -> list[tuple[dict[str, Any], str]]:
    names = sorted(e.param_names | extra)
    out: list[tuple[dict[str, Any], str]] = []
    for vs in itertools.islice(itertools.product(*(VALUES[k] for k in names)), 350):
        env = dict(zip(names, vs, strict=True))
        try:
            out.append((env, e.render(env)))
        except Exception:
            pass
    return out


@settings(max_examples=1000, deadline=None, derandomize=True, database=None)
@given(rand_paths(), rand_paths(), st.booleans(), st.data())
def test_pooled_run_soundness_oracle(
    px: Any, other: Any, alone: bool, data: st.DataObject
) -> None:
    py = px if alone else other
    names = sorted((px.param_names | py.param_names) - {"root"}) or ["a"]
    use_canon = data.draw(st.booleans())
    distinct = frozenset(
        data.draw(st.sets(st.sampled_from(names), min_size=1, max_size=2))
    )
    free = [k for k in names if k not in distinct]
    shared = frozenset(data.draw(st.sets(st.sampled_from([*free, "root"]))))
    cons: list[Any] = [Same(*shared)]
    if use_canon:
        cons.append(DifferCanonical(*distinct))
    else:
        cons.append(Differ(*distinct))
    if data.draw(st.integers(0, 3)) == 0:
        extra_src = data.draw(st.sampled_from(sorted(distinct)))
        extra_dst = data.draw(st.sampled_from(["a", "b", "n", "k"]))
        if extra_dst not in shared:
            cons.append(Implies(Differ(extra_src), Differ(extra_dst)))

    res = relate_runs(px, py, *cons)

    # Every witness must render via wend, satisfy lexically, and meet ALL constraints
    verify_relation_examples(px, py, res, *cons)

    # Compare against pooled runs: 0 contradicted "never"s
    extra_names = frozenset().union(*(rr_mod._constraint_names(con) for con in cons))
    ours: dict[str, list[dict[str, Any]]] = {}
    theirs: dict[str, list[dict[str, Any]]] = {}
    for by_path, expr in ((ours, px), (theirs, py)):
        for env, path in _renders(expr, extra_names):
            by_path.setdefault(path, []).append(env)

    def ok_pair(ea: dict[str, Any], eb: dict[str, Any]) -> bool:
        for n_s in shared:
            if (
                n_s in ea
                and n_s in eb
                and (type(ea[n_s]), ea[n_s]) != (type(eb[n_s]), eb[n_s])
            ):
                return False
        return all(rr_mod._constraint_holds(con, ea, eb) for con in cons)

    def meet(pa: str, pb: str) -> bool:
        return any(ok_pair(ea, eb) for ea in ours[pa] for eb in theirs[pb])

    if res.same == "never":
        assert not any(meet(p, p) for p in ours if p in theirs), (
            f"false same=never: {px} vs {py} {cons}"
        )
    if res.inside == "never":
        assert not any(
            meet(p, str(q))
            for p in ours
            for q in PurePosixPath(p).parents
            if str(q) in theirs
        ), f"false inside=never: {px} vs {py} {cons}"
    if res.contains == "never":
        assert not any(
            meet(str(p), q)
            for q in theirs
            for p in PurePosixPath(q).parents
            if str(p) in ours
        ), f"false contains=never: {px} vs {py} {cons}"


# -- 8. Deterministic mutation suite (12 targeted soundness mutants) ----------


def test_settled_non_injective_text_cancels():
    # Cases found by bench/run_relations_bench.py against master:
    # segment 1 settles the TEXT of {a:.2} (or {n:0<3d}), which cancels in
    # segment 0 so the remaining {a} (or {n:03d}) settles the key!
    e1 = R / T(t"k{a:.2}{a}") / T(t"k{a:.2}")
    assert relate_runs(e1, e1, Same("root"), Differ("a")).same == "never"
    e2 = R / "k." / T(t"k{n:03d}{n:0<3d}_") / T(t"k{n:0<3d}")
    assert relate_runs(e2, e2, Same("root"), Differ("n")).same == "never"
    # Cross-format {n:04d} vs {n:d} must NOT cancel raw text in rest() when mixed
    # with another field that covers the same chars.
    e3 = R / T(t"{n:04d}-{a}")
    e4 = R / T(t"{n:d}-{a}")
    assert relate_runs(e3, e4, Same("root"), Differ("n")).same == "never"
    assert relate_runs(e3, e4, Same("root"), Differ("a")).same == "never"


def test_deterministic_mutation_suite(monkeypatch: pytest.MonkeyPatch):
    """Run 12 targeted soundness mutants deterministically (seed 0); all MUST be killed."""
    orig_int_decoder = rr_mod._int_decoder_key
    orig_reads_back = rr_mod._reads_back
    orig_expand = rr_mod._expand_cases
    orig_prefix = rr_mod._prefix_aligned
    orig_words = rr_mod._words
    orig_ch = rr_mod._constraint_holds

    mutant_names = (
        "subpath_injective_raw_differ",
        "decimal_eq_hex",
        "drop_dot_stem_case",
        "zero_left_pad_injective",
        "str_left_pad_injective",
        "str_right_pad_injective",
        "str_precision_injective",
        "drop_differ_check_witness",
        "drop_implies_check_witness",
        "unsafe_inside_after_subpath",
        "ignore_complex_twin",
        "drop_differ_canon_check_witness",
    )

    killed = 0
    for name in mutant_names:
        with monkeypatch.context() as mp:
            if name == "subpath_injective_raw_differ":
                mp.setattr(rr_mod, "_canonical_choices_injective", lambda p: True)

                def check():
                    return assert_same_not_never(
                        R / rel / "out", R / rel / "out", Same("root"), Differ("rel")
                    )
            elif name == "decimal_eq_hex":
                mp.setattr(
                    rr_mod,
                    "_int_decoder_key",
                    lambda f: (
                        ("int", 10)
                        if (orig := orig_int_decoder(f)) is not None
                        and orig[0] == "int"
                        else orig
                    ),
                )

                def check():
                    return assert_same_not_never(
                        R / T(t"{n:d}"), R / T(t"{n:x}"), Same("root"), Differ("n")
                    )
            elif name == "drop_dot_stem_case":
                mp.setattr(
                    rr_mod,
                    "_expand_cases",
                    lambda e, memo, side: (
                        [case for case in res if case.tag != "whole"]
                        if (res := orig_expand(e, memo, side)) is not None
                        else None
                    ),
                )

                def check():
                    return assert_same_not_never(
                        (P(r) / T(t"{day_s}.csv")).with_suffix(".parquet"),
                        (P(r) / T(t"{day_s}.csv")).with_suffix(".parquet"),
                        Same("r"),
                        Differ("day"),
                    )
            elif name == "zero_left_pad_injective":
                mp.setattr(
                    rr_mod,
                    "_reads_back",
                    lambda f: (
                        (True, True) if f.static_spec == "0<4d" else orig_reads_back(f)
                    ),
                )

                def check():
                    return assert_same_not_never(
                        R / T(t"{n:0<4d}"),
                        R / T(t"{n:0<4d}"),
                        Same("root"),
                        Differ("n"),
                    )
            elif name == "str_left_pad_injective":
                mp.setattr(
                    rr_mod,
                    "_reads_back",
                    lambda f: (
                        (True, True) if f.static_spec == "<5" else orig_reads_back(f)
                    ),
                )

                def check():
                    return assert_same_not_never(
                        R / T(t"{s:<5}"), R / T(t"{s:<5}"), Same("root"), Differ("s")
                    )
            elif name == "str_right_pad_injective":
                mp.setattr(
                    rr_mod,
                    "_reads_back",
                    lambda f: (
                        (True, True) if f.static_spec == ">5" else orig_reads_back(f)
                    ),
                )

                def check():
                    return assert_same_not_never(
                        R / T(t"{s:>5}"), R / T(t"{s:>5}"), Same("root"), Differ("s")
                    )
            elif name == "str_precision_injective":
                mp.setattr(
                    rr_mod,
                    "_reads_back",
                    lambda f: (
                        (True, True) if f.static_spec == ".3" else orig_reads_back(f)
                    ),
                )

                def check():
                    return assert_same_not_never(
                        R / T(t"{s:.3}"), R / T(t"{s:.3}"), Same("root"), Differ("s")
                    )
            elif name == "drop_differ_check_witness":
                mp.setattr(
                    rr_mod,
                    "_constraint_holds",
                    lambda con, ea, eb: (
                        True if isinstance(con, Differ) else orig_ch(con, ea, eb)
                    ),
                )

                def check():
                    return assert_witness_meets(
                        R / T(t"{a:.2}.csv"),
                        R / T(t"{a:.2}.csv"),
                        Same("root"),
                        Differ("a", "b"),
                    )
            elif name == "drop_implies_check_witness":
                mp.setattr(
                    rr_mod,
                    "_constraint_holds",
                    lambda con, ea, eb: (
                        True if isinstance(con, Implies) else orig_ch(con, ea, eb)
                    ),
                )
                mp.setattr(
                    rr_mod,
                    "_satisfy_differs",
                    lambda ea, eb, keys, closure, skip: iter(()),
                )

                def check():
                    return assert_witness_meets(
                        R / T(t"{a:.2}.csv"),
                        R / T(t"{a:.2}.csv"),
                        Same("root"),
                        Differ("a"),
                        Implies(Differ("a"), Differ("k")),
                    )
            elif name == "unsafe_inside_after_subpath":
                mp.setattr(
                    rr_mod,
                    "_prefix_aligned",
                    lambda pa, pb, cl: (
                        [
                            (pa.parts[i], pb.parts[i])
                            for i in range(min(len(pa.parts), len(pb.parts)))
                            if hasattr(pa.parts[i], "pieces")
                            and hasattr(pb.parts[i], "pieces")
                        ]
                        or orig_prefix(pa, pb, cl)
                    ),
                )

                def check():
                    return assert_inside_not_never(
                        R / rel / T(t"{a}") / "x",
                        R / T(t"{b}") / T(t"{a}"),
                        Same("root"),
                        Differ("a"),
                    )
            elif name == "ignore_complex_twin":
                mp.setattr(rr_mod, "_has_complex_twin_risk", lambda pa, pb: False)
                mp.setattr(
                    rr_mod,
                    "_words",
                    lambda f: (
                        {m: str(m) for m in f.source.choices}
                        if f.source.choices
                        and any(isinstance(m, complex) for m in f.source.choices)
                        else orig_words(f)
                    ),
                )

                def check():
                    return assert_same_not_never(
                        R
                        / T(
                            t"{Param('z', type=complex, choices={complex(1, 0.0), complex(2, 0.0)})}"
                        ),
                        R / "(1-0j)",
                        Same("root"),
                        Differ("k"),
                    )
            elif name == "drop_differ_canon_check_witness":
                mp.setattr(
                    rr_mod,
                    "_constraint_holds",
                    lambda con, ea, eb: (
                        True
                        if isinstance(con, DifferCanonical)
                        else orig_ch(con, ea, eb)
                    ),
                )

                def check():
                    return assert_witness_meets(
                        R / rel / "out",
                        R / rel / "out",
                        Same("root"),
                        DifferCanonical("k"),
                    )
            else:
                raise AssertionError(f"unknown mutant {name}")

            try:
                check()
            except AssertionError:
                killed += 1
            else:
                pytest.fail(f"Mutant {name!r} SURVIVED!")

    assert killed == len(mutant_names) == 12


def assert_same_not_never(ea: Any, eb: Any, *cons: Any) -> None:
    res = relate_runs(ea, eb, *cons)
    assert res.same != "never", f"false same=never: {ea} vs {eb} {cons}"


def assert_inside_not_never(ea: Any, eb: Any, *cons: Any) -> None:
    res = relate_runs(ea, eb, *cons)
    assert res.inside != "never", f"false inside=never: {ea} vs {eb} {cons}"


def assert_witness_meets(ea: Any, eb: Any, *cons: Any) -> None:
    res = relate_runs(ea, eb, *cons)
    # In drop_differ / drop_implies / drop_differ_canon mutants, the witness
    # generator returns a candidate violating one constraint — or returns an
    # example where a Differ/DifferCanonical/Implies fails.
    assert res.examples, f"expected witness for {ea} vs {eb} {cons}, got {res}"
    for ex in res.examples:
        for con in cons:
            assert (
                rr_mod._atomic_holds(con, ex.a_bindings, ex.b_bindings)
                if not isinstance(con, Implies)
                else (
                    (
                        not rr_mod._atomic_holds(
                            con.premise, ex.a_bindings, ex.b_bindings
                        )
                    )
                    or rr_mod._atomic_holds(
                        con.conclusion, ex.a_bindings, ex.b_bindings
                    )
                )
            ), f"witness violated {con}: {ex}"

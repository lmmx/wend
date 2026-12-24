"""Relations over builtin values (``wend._values``), behind
``relate(..., builtin_values=True, thorough=True)`` (docs/SEMANTICS.md §15.3, 8).

What each use of a parameter may render is checked against ``format`` and
wend's own checks; every answer against renderings of hostile builtin values."""

import datetime
import enum
import itertools
import random
from pathlib import PurePosixPath

import pytest
from hypothesis import HealthCheck, assume, given, settings
from hypothesis import strategies as st
from relate_test import pairs, renamed, rendered, under_one_head

from wend import Absolute, P, Param, SubPath, T, relate
from wend import _languages as L
from wend import _values as V
from wend._expr import Field
from wend._relate import lexically


HOWS = ("same", "inside", "contains")
x, y, q = Param("x"), Param("y"), Param("q")
n = Param("n", type=int)


def settle(a, b, shared=False):
    r = relate(a, b, shared=shared, builtin_values=True, thorough=True)
    for ex in r.examples:
        assert P(a).render(ex.a_bindings) == ex.a_path
        assert P(b).render(ex.b_bindings) == ex.b_path
        assert lexically(ex.a_path, ex.b_path) == ex.how
        for v in (*ex.a_bindings.values(), *ex.b_bindings.values()):
            assert type(v) in V.SCALARS, ex
    return r


def bound(r, how="same"):
    """The bindings of ``a`` that show ``how``."""
    return next(ex.a_bindings for ex in r.examples if ex.how == how)


# -- what a use renders ------------------------------------------------------------

SCALARS = [
    *("", "a", ".", "..", "a.b", "...", "-1", "01", " 5", "None", "True", "1e5"),
    *("'", '"', "'\"", "\\", "a'b", "\n", "é", "abcdefghijk"),
    *(0, 1, -1, 7, -7, 100, 2026, 10**12, -(10**20), True, False, None),
    *(0.0, -0.0, 1.5, -2.25, 1e16, 1e-7, 1e300, 3.14159),
    *(float("inf"), float("-inf"), float("nan"), -float("nan")),
    *(1 + 2j, -1 - 0.5j, 0j, complex(-0.0, -0.0), complex("nan+infj")),
    *(PurePosixPath("x.txt"), PurePosixPath(".")),
]
PATHS = ["/", "//", "//x", "/a/../b", "a//b", "./a", "a/", "a/..", "///x"]
TYPES = [None, str, int, float, bool, complex, (int, str), int | None, (float, int)]

SPECS = st.one_of(
    st.just(""),
    st.sampled_from(["02d", "03d", "d", ">5", "05", ".2f", "08.3f", "+d", "^7", "08b"]),
    st.tuples(
        st.sampled_from(["", "<", ">", "^", "=", "*<", "0>", "-=", "x^", ".>"]),
        st.sampled_from(["", "+", " ", "-"]),
        st.sampled_from(["", "z"]),
        st.sampled_from(["", "#"]),
        st.sampled_from(["", "0"]),
        st.sampled_from(["", "1", "3", "6", "12"]),
        st.sampled_from(["", ",", "_"]),
        st.sampled_from(["", ".0", ".2", ".7"]),
        st.sampled_from(["", *"dboxXfFeEgG%snc"]),
    ).map("".join),
)


def text_use(p, spec, conversion=None):
    return V.Use(p, "text", Field(p, conversion, (spec,) if spec else ()))


def read(use):
    return V._texts(use, V.admits(use.param))


@settings(max_examples=600, deadline=None)
@given(
    SPECS, st.sampled_from(TYPES), st.sampled_from([None, None, None, "s", "r", "a"])
)
def test_every_text_a_builtin_value_formats_to_is_read(spec, declared, conversion):
    # "never" rests on this: a text the language lacks is one no value renders.
    use = text_use(Param("p", type=declared), spec, conversion)
    lang = read(use)
    for v in SCALARS:
        t = use.show(v)
        assert t is None or L.accepts(lang, use.labels(t)), (use, v, t)


@pytest.mark.parametrize(
    "use",
    [
        V.Use(Param("p"), "head"),
        V.Use(Absolute("p"), "head"),
        V.Use(Param("p", type=str), "head"),
        V.Use(SubPath("p"), "splice"),
        *(
            V.Use(p := Param("p", type=t), "field", Field(p, role="segment"))
            for t in TYPES
        ),
    ],
    ids=repr,
)
def test_every_text_a_builtin_value_renders_in_a_path_is_read(use):
    lang = read(use)
    for v in SCALARS + PATHS:
        t = use.show(v)
        assert t is None or L.accepts(lang, use.labels(t)), (use, v, t)


SUPPORTED = [
    (t, s)
    for t, specs in {
        None: ["", ">5", "<4", "^4", "05", "02d", "d", "+d", "x", "08b", ".2f"],
        str: ["", ">5", "*<4", "^4", "05", ".3", "3.2"],
        int: ["", "02d", "d", ">4", "<4", "+", " d", "x", "08b", "04X", "*>5d"],
        float: ["", ".2f", ".0f", "7.1f", ">8", "+.1f"],
        bool: [""],
    }.items()
    for s in specs
]


@pytest.mark.parametrize(("declared", "spec"), SUPPORTED)
def test_the_supported_fragment_reads_back_as_values(declared, spec):
    # Under these specs the language holds little that no value renders: its
    # shortest texts read back, and each value renders its text exactly.
    use = text_use(Param("p", type=declared), spec)
    words, _ = V._common([V._Lazy(L._trim(read(use)))])
    words = words[:12]
    assert words
    found = {w: V._inverse(use, w)[0] for w in words}
    assert all(use.show(v) == w for w, vs in found.items() for v in vs)
    # "-0" has no int, and "^" pads both sides alike: a few texts go unread.
    assert sum(map(bool, found.values())) >= len(words) / 2, found


@pytest.mark.parametrize("declared", TYPES)
def test_values_read_from_a_text_are_all_that_render_it(declared):
    # Where `_inverse` says it is whole, any value rendering the text renders,
    # in every other use, what one of those read back does.
    p = Param("p", type=declared)
    uses = [
        V.Use(p, "field", Field(p, role="segment")),
        *(text_use(p, s) for s in ("", "02d", ">5", "05", ".2f", "x", "+", "3d")),
        text_use(p, "", "s"),
    ]
    if declared in (None, str):
        uses.append(V.Use(p, "head"))
    for v, use in itertools.product(SCALARS, uses):
        t = use.show(v)
        if t is None:
            continue
        found, whole = V._inverse(use, t)
        if whole:
            shown = [u.show(v) for u in uses]
            # (a path renders in fewer uses than the str it is spelt as)
            assert any(
                all(
                    s is None or s == u.show(w)
                    for u, s in zip(uses, shown, strict=True)
                )
                for w in found
            ), (use, v, found)


# -- one value in every role ------------------------------------------------------------


def test_one_value_renders_a_path_role_and_a_format_role():
    # An int as itself and padded; no str takes the spec 03d.
    e = P("d") / T(t"{x:03d}") / T(t"{x}")
    assert bound(settle(e, P("d/007/7"))) == {"x": 7}
    assert settle(e, P("d/007/8")).same == "never"
    # True is an int: it pads as one, and prints as itself.
    assert bound(settle(e, P("d/001/True"))) == {"x": True}
    e = P("d") / T(t"{x:.2f}") / T(t"{x}")
    assert bound(settle(e, P("d/1.50/1.5"))) == {"x": 1.5}
    assert bound(settle(P("d") / T(t"{x!r}") / x, P("d/'a'/a"))) == {"x": "a"}
    # A head, a segment and text: only a value of one segment is all three.
    e = P(x) / T(t"{x}.x")
    assert bound(settle(e, P("a") / T(t"{y}"))) == {"x": "a"}
    r = settle(e, P("a") / T(t"{y}") / "z")
    assert r.kind == "overlapping" and r.same == "never"
    assert "builtin_values" in r.assumptions


def test_a_witness_has_its_declared_type():
    seven = P("d/7")
    assert type(bound(settle(P("d") / T(t"{x}"), seven))["x"]) is str
    assert type(bound(settle(P("d") / T(t"{n}"), seven))["n"]) is int
    f, b = Param("f", type=float), Param("b", type=bool)
    assert settle(P("d") / T(t"{f}"), seven).same == "never"
    assert type(bound(settle(P("d") / T(t"{f}"), P("d/7.0")))["f"]) is float
    assert bound(settle(P("d") / T(t"{b}"), P("d/True"))) == {"b": True}
    assert settle(P("d") / T(t"{n}"), P("d/seven")).same == "never"
    assert settle(P("d") / T(t"{n:03d}"), P("d/7")).same == "never"


def test_a_choice_admits_the_numbers_equal_to_it():
    c = Param("c", choices={1, "a"})
    e = P("d") / T(t"{c}.x")
    for text, v in [("1", 1), ("1.0", 1.0), ("True", True), ("a", "a")]:
        got = bound(settle(e, P(f"d/{text}.x")))["c"]
        assert type(got) is type(v) and got == v
    assert settle(e, P("d/b.x")).same == "never"
    # 1-0j is 1 too, and prints so.
    o = V.relate_independent(e, P("d/(1-0j).x"))
    assert e.render(o.examples["same"]["a"]) == "d/(1-0j).x"


def test_complex_takes_a_zero_flag_that_does_not_fill():
    # CPython refuses to fill a complex with zeros, not the flag itself.
    use = text_use(Param("p", type=complex), "*>012.1f")
    t = use.show(1 + 2j)
    assert t == "****1.0+2.0j" and L.accepts(read(use), use.labels(t))
    assert text_use(Param("p", type=complex), "012.1f").show(1 + 2j) is None


class Colour(str, enum.Enum):  # noqa: UP042 (a StrEnum formats as its value)
    RED = "b"
    DEEP = "a/b"


def test_a_default_may_be_left_unbound():
    # A default of another type is no builtin value, but unbound it renders.
    day = Param("day", default=datetime.date(2026, 1, 2))
    e = P("d") / T(t"{day}.csv")
    r = settle(e, P("d/2026-01-02.csv"))
    assert r.same == "sometimes"
    day = Param("day", type=datetime.date, default=datetime.date(2026, 1, 2))
    r = settle(P("d") / T(t"{day:%d}") / T(t"{day}"), P("d/02/2026-01-02"))
    assert r.same == "sometimes" and bound(r) == {}
    # Such a default need not render alike in a segment and in text, so no
    # count of characters rules it out,
    red = Param("x", default=Colour.RED)
    e = P("d") / red / T(t"{red}.x")
    assert e.render() == "d/b/Colour.RED.x"
    b = P("d") / Param("c", choices={"a", "b"}) / "Colour.RED.x"
    assert V.relate_independent(e, b).same in L.POSSIBLE
    # nor is it of one segment as a path because it is in text.
    deep = Param("x", default=Colour.DEEP)
    e = P(deep) / T(t"{deep}.x")
    assert e.render() == "a/b/Colour.DEEP.x"
    assert V.relate_independent(e, P("a/b/Colour.DEEP.x")).same in L.POSSIBLE
    # A builtin default is a value like another.
    k = Param("k", type=int, default=3)
    assert settle(P("d") / T(t"{k:02d}"), P("d/03")).same == "sometimes"


def test_defaults_of_a_name_shared_by_both_sides():
    # Unbound, each side renders its own default; bound, both take one value.
    a = P("d") / T(t"{Param('k', default='a')}")
    b = P("d") / T(t"{Param('k', default='b')}.x") / "z"
    assert settle(a, b, shared=True).same == "never"
    a, b = P("d") / Param("k", default="a"), P(T(t"{Param('k', default='d')}")) / "a"
    r = settle(a, b, shared=True)
    assert r.same == "sometimes" and bound(r) == {}


def test_a_name_used_twice_takes_one_value():
    e = P("d") / T(t"{x}-{y}") / T(t"{x}-{y}")
    assert settle(e, P("d/a-b/a-c")).same == "never"
    assert bound(settle(e, P("d/a-b/a-b"))) == {"x": "a", "y": "b"}
    # Two readings of a-b-c agree across the uses only pairwise.
    r = settle(P("d") / T(t"{x}-{y}") / T(t"{y}.{x}"), P("d/a-b-c/c.a-b"))
    assert bound(r) == {"x": "a-b", "y": "c"}
    r = settle(P("d") / T(t"{x}-{y}") / T(t"{y}.{x}"), P("d/a-b-c/b.a-c"))
    assert r.same == "never"
    # No path's own texts agree: x is "A" in one and "B" in the other.
    e = P("d") / T(t"{x}.x") / T(t"{x}.y")
    r = settle(e, P("d") / T(t"A{y}.x") / T(t"{q}B.y"))
    assert r.same == "sometimes"
    assert bound(r)["x"][0] == "A" and bound(r)["x"][-1] == "B"
    # Shared, one value holds on both sides, each in its own role.
    r = settle(P("d") / T(t"{n:03d}") / y, P("d") / y / T(t"{n}"), shared=True)
    assert r.same == "sometimes" and len(str(bound(r)["n"])) == 3


def test_a_sample_of_texts_is_not_all_of_them():
    # x is one character, which its first use does not name: "b" is found
    # through its second.
    a = P("d") / T(t"{x}.q") / T(t"{x:>3}.r")
    y1, c = Param("y", type=str), Param("c", choices={"  b", "  c"})
    b = P("d") / T(t"{y1:.1}.q") / T(t"{c}.r")
    assert bound(settle(a, b)) in ({"x": "b"}, {"x": "c"})
    # A pathlib path is a builtin value, whose repr no str has: not ruled out,
    # though no witness binds one.
    e = P("d") / T(t"{x!r}") / x
    b = P("d") / "PurePosixPath('a')" / "a"
    assert e.render(x=PurePosixPath("a")) == b.render()
    assert V.relate_independent(e, b).same == "undecided"


def test_a_proof_names_what_it_assumes():
    r = settle(P("d") / T(t"{n}"), P("d/zz"))
    assert r.same == "never" and r.assumptions == {"builtin_values"}
    assert relate(P("d") / T(t"{n}"), P("d/zz"), thorough=True).same != "never"
    # A stem is never empty, whatever the values are.
    o = V.relate_independent((P("d") / x).with_suffix(".q"), P("d/.q"))
    assert o.same == "never" and not o.narrowed


# -- unsupported or cut short: no answer ----------------------------------------------------


def test_what_is_not_supported_stays_unknown():
    w = Param("w", type=int)
    e = P("d") / T(t"x{x:{w}}")
    with pytest.raises(L.Unsupported):
        V.relate_independent(e, P("d/x  7"))
    assert relate(e, P("d/x  7"), shared=False, builtin_values=True).same == "unknown"
    assert settle(e, P("d/x  7")).same == "unknown"
    with pytest.raises(L.Unsupported):
        V.relate_independent(P("d") / T(t"{x:9999999999}"), P("d/a"))
    # A type of another kind: nothing is known of its texts, and no value of
    # it is made up, whatever the mode.
    d = Param("d", type=datetime.date)
    e = P("d") / T(t"{d}")
    assert settle(e, P("d/zz")).same == "unknown"
    for shared in (True, False):
        r = relate(e, P("d/zz"), shared=shared, thorough=True)
        assert r.same in ("sometimes", "unknown")


def test_a_search_past_its_limits_says_nothing(monkeypatch):
    e, b = P("d") / T(t"{x}.x") / T(t"{x}.y"), P("d") / T(t"A{y}.x") / T(t"{q}B.y")
    assert V.relate_independent(e, b).same == "possible"
    monkeypatch.setattr(V, "HOLDS", 0)
    assert V.relate_independent(e, b).same == "undecided"
    monkeypatch.undo()
    monkeypatch.setattr(V, "POPS", 1)
    assert V.relate_independent(e, b).same == "undecided"


def test_every_budget_answers_as_without_one_or_not_at_all():
    e = P("d") / T(t"{x}-{y}") / T(t"{x}-{y}")
    cases = [
        (e, P("d/a-b/a-c")),
        (P("d") / T(t"{x:03d}") / T(t"{x}"), P("d/001/True")),
        (P(x) / T(t"{x}.x"), P("a") / T(t"{y}")),
    ]
    for (a, b), decide in itertools.product(
        cases, (V.relate_independent, V.relate_shared)
    ):
        whole = decide(a, b)
        with L.budget(10**9):
            decide(a, b)
            spent = 10**9 - L._left.get()[0]
        for k in (*range(0, spent, max(1, spent // 150)), spent):
            try:
                with L.budget(k):
                    got = decide(a, b)
            except L.Exhausted:
                continue
            for how in HOWS:
                assert got[how] in (whole[how], "undecided"), (k, how)
        assert got == whole  # at last, enough


# -- against hostile builtin values --------------------------------------------------------

TEXTS = [
    *("a", "b", "x", "", ".", "..", "...", ".x", "x.", "a.b", "x.txt", "txt", ".txt"),
    *("x.x.txt", "1", "01", "7", "-1", "True", "a-b", "-", "a-", "001", "data", "xa"),
]
NUMBERS = [0, 1, 7, 12, -1, 100, 2026, True, False]
TREES = [
    ".",
    "",
    "a",
    "a/b",
    "b/x.txt",
    "x.txt",
    "x.txt/x.txt",
    "a/a",
    "a-a/a",
    "1.txt",
]
HEADS = ["", "a", "/", "//", "/a", "..", "a/..", "//x", "x.txt", "/a/b", "data/a", "1"]
ANY = [*TEXTS, *NUMBERS, 2.5, 1.0, None, 1 + 2j, PurePosixPath("x.txt")]
HOSTILE = {
    "p": ANY,
    "q": ANY,
    "n": NUMBERS,
    "c": ["a", "b", "x.txt"],
    "s": TREES,
    "sc": [".", "a", "a/b"],
    "root": HEADS,
    "f": [False, True],
    "ab": [h for h in HEADS if h.startswith("/")],
}


def draws(names, k, rng):
    return [{m: rng.choice(HOSTILE[m]) for m in sorted(names)} for _ in range(k)]


@pytest.mark.parametrize("shared", [False, True])
@settings(max_examples=150, deadline=None, suppress_health_check=list(HealthCheck))
@given(pair=st.one_of(pairs(), renamed(), under_one_head()), seed=st.integers(0, 2**32))
def test_proofs_hold_for_hostile_values_and_witnesses_render(shared, pair, seed):
    a, b = pair
    decide = V.relate_shared if shared else V.relate_independent
    try:
        with L.budget(300_000):
            o = decide(a, b)
    except L.Unsupported:
        assume(False)
    for how, envs in o.examples.items():
        assert o[how] in L.POSSIBLE
        assert L._shows(a, b, how, envs), (a.pattern, b.pattern, how, envs)
        for v in (*envs["a"].values(), *envs["b"].values()):
            assert type(v) in V.SCALARS
    rng = random.Random(seed)
    if shared:
        envs = draws(a.param_names | b.param_names, 400, rng)
        seen = {(rendered(a, env), rendered(b, env)) for env in envs}
    else:
        seen = itertools.product(
            {rendered(a, env) for env in draws(a.param_names, 150, rng)},
            {rendered(b, env) for env in draws(b.param_names, 150, rng)},
        )
    for pa, pb in seen:
        if pa is None or pb is None:
            continue
        rel = lexically(pa, pb)
        for how in HOWS:
            if o[how] == "never":
                assert rel != how, (a.pattern, b.pattern, pa, pb)
            if o[how] == "always":
                assert rel == how, (a.pattern, b.pattern, pa, pb)

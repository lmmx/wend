"""What is accepted without a warning reads back (docs/SEMANTICS.md §3.3, #95).

The oracle below is written from the contract and Python's own formatting. It
takes a declaration as plain data (the choices as listed, the type) and a
field as a conversion and a spec, and says what path a value gives, whether
the declaration covers it, and what must read back. It shares no code with
wend: it finds the choice a value equals by comparing with each in turn, and
renders with ``format``. Every route that renders is then held to it: the
interpreter, `bind` in one step and in two, the compiler alone and in a set,
derived text, deferred operations, unions, steps and Polars; and `match`, with
and without its fast path, and `glob` to what it says reads back.
"""

from __future__ import annotations

import datetime
import enum
import math
import pickle
import subprocess
import sys
import warnings
from decimal import Decimal
from fractions import Fraction
from pathlib import PurePosixPath
from string.templatelib import Interpolation, Template

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

import wend
from wend import (
    AmbiguousMatchError,
    AnyPath,
    Differ,
    InvalidBindingError,
    P,
    Param,
    Same,
    Step,
    SubPath,
    T,
    U,
    WendWarning,
    compile_many,
    relate,
    relate_runs,
)


class Split(enum.StrEnum):
    TRAIN = "train"
    TEST = "test"


class One(enum.IntEnum):
    ONE = 1


class Colour(enum.Enum):
    RED = 1


class Loud(str):
    """A str whose own formatting is not its text."""

    __hash__ = str.__hash__

    def __format__(self, spec: str) -> str:
        return format(self.upper(), spec)


class Word(str):
    """A str subclass that formats as its text."""


class Metres(float):
    """A float that shows its unit in its repr alone, as numpy's float64."""

    def __repr__(self) -> str:
        return f"Metres({float(self)!r})"


# -- the oracle ------------------------------------------------------------------

FAILS = object()


def text_of(value, conversion, spec):
    """What an f-string's ``{value!conversion:spec}`` gives, or FAILS."""
    try:
        if conversion:
            value = {"r": repr, "s": str, "a": ascii}[conversion](value)
        out = format(value, spec)
    except TypeError, ValueError, ArithmeticError:
        return FAILS
    return FAILS if "/" in out or "\x00" in out else str(out)


def accepted(value, listed, kind):
    return (kind is None or isinstance(value, kind)) and (
        listed is None or any(value is m or value == m for m in listed)
    )


def meaning(value, listed, kind):
    """What ``value`` stands for: the listed choice it equals, or the plain
    int, float or str of a value whose class derives from the declared one."""
    if listed is not None:
        return next(m for m in listed if m is value or m == value)
    if type(value) in (kind, *getattr(kind, "__args__", ())):
        return value
    if isinstance(value, int):
        return abs(value) if value >= 0 else -abs(value)
    if isinstance(value, float):
        return float.fromhex(value.hex())
    return "".join(value) if isinstance(value, str) else value


def identical(a, b):
    if type(a) is not type(b):
        return False
    return a is b or a == b or (isinstance(a, float) and math.isnan(a) and b != b)


class Verdict:
    def __init__(self, value, listed, kind, conversion, spec):
        self.text = (
            text_of(value, conversion, spec) if accepted(value, listed, kind) else FAILS
        )
        if self.text in ("", ".", ".."):
            self.text = FAILS  # not a segment (the form below adds no text)
        self.covered = True
        if self.text is not FAILS:
            self.meaning = meaning(value, listed, kind)
            self.covered = text_of(self.meaning, conversion, spec) == self.text


# -- the corpus ------------------------------------------------------------------

DECLARATIONS = [  # (choices as listed, type): no two equal choices
    ([1, 2], None),
    ([1, 2], int),
    ([0, 1], bool | int),
    ([True, False], None),
    ([True], bool),
    ([1.0, 2.5], None),
    ([1.0], int),
    ([0.0], float),
    (["train", "test"], None),
    (["train", "test"], str),
    ([Split.TRAIN, Split.TEST], None),
    ([Split.TRAIN], Split),
    ([One.ONE, 2], None),
    ([Colour.RED], None),
    ([None, "a"], None),
    ([Decimal("1.0"), Decimal("2.50")], None),
    (["1", 1], None),
    ([datetime.date(2026, 1, 1)], None),
    ([PurePosixPath("a"), "b"], None),
    (None, int),
    (None, float),
    (None, str),
    (None, bool),
    (None, int | None),
]
VALUES = [
    *(0, 1, 2, -3, True, False, None),
    *(0.0, -0.0, 1.0, 2.5, float("inf"), Metres(1.0), Metres(2.5)),
    *("train", "test", "a", "b", "1", "", ".", "..", "x/y"),
    *(Loud("train"), Word("train"), Loud("1")),
    *(Split.TRAIN, Split.TEST, One.ONE, Colour.RED),
    *(Decimal("1"), Decimal("1.0"), Decimal("2.5"), Fraction(1), 1 + 0j),
    *(datetime.date(2026, 1, 1), PurePosixPath("a")),
]
FIELDS = [
    *((None, s) for s in ("", "d", "03d", "x", "+", ">4", ".1f", "g", "05", "s")),
    *(("r", ""), ("s", ""), ("a", ""), ("s", ">6")),
]


def template(c, *parts):
    """``x/`` and a segment of literal texts and (conversion, spec) fields."""
    return P("x") / T(
        Template(
            *(p if isinstance(p, str) else Interpolation(c, "c", *p) for p in parts)
        )
    )


def warned(fn):
    """(what ``fn`` returns, or its WendError's class; the warnings' texts)."""
    with warnings.catch_warnings(record=True) as log:
        warnings.simplefilter("always")
        try:
            out = fn()
        except InvalidBindingError as e:
            out = type(e)
    assert all(w.category is WendWarning for w in log), log
    assert all(w.filename == __file__ for w in log), [w.filename for w in log]
    return out, {str(w.message) for w in log}


def routes(e, name, v):
    """Every way of rendering ``e``, which has one parameter."""
    env = {name: v}
    yield "render", lambda: e.render(env)
    yield "resolve", lambda: str(e.resolve(env))
    yield "bind", lambda: e.bind(env).render()
    yield "rename, bind", lambda: e.bind({name: name_as(e, name)}).bind(q=v).render()
    yield "compile", lambda: e.compile().render(env)
    yield "many", lambda: e.compile().many([env])[0]
    yield "columns", lambda: e.compile().columns(**{name: [v]})[0]
    yield "compile_many", lambda: compile_many([e, e / "z"]).render(env)[0]
    yield "union", lambda: U(e, P("never")).renderings(env)[0]
    yield "step", lambda: Step(writes=e).bind(env).paths["writes"].render()
    yield "pickle", lambda: pickle.loads(pickle.dumps(e)).render(env)
    yield "text", lambda: "x/" + e.name.render(env)
    yield (
        "deferred",
        lambda: (
            (SubPath("s") / e.name).parent.joinpath(e.name).render({**env, "s": "x"})
        ),
    )


def name_as(e, name):
    p = e.params[name]
    return Param("q", type=p.type, choices=p.choices)


@pytest.mark.parametrize("listed, kind", DECLARATIONS, ids=repr)
def test_every_route_renders_warns_and_reads_back_as_the_oracle_says(listed, kind):
    seen = {"covered": 0, "unlike": 0, "refused": 0}
    for conversion, spec in FIELDS:
        c = Param("c", type=kind, choices=listed)
        e = template(c, (conversion, spec))
        # A whole segment without conversion or spec is an operand (§4): a
        # path-like or str value gives its own text there, not its format.
        operand = not conversion and not spec
        for v in VALUES:
            want = Verdict(v, listed, kind, conversion, spec)
            if operand and isinstance(v, (str, PurePosixPath)):
                want = Verdict(
                    str.__str__(v) if isinstance(v, str) else str(v),
                    None,
                    None,
                    None,
                    "",
                )
                if not accepted(v, listed, kind):
                    want.text = FAILS
                elif want.text is not FAILS:
                    want.meaning = meaning(v, listed, kind)
            expected = InvalidBindingError if want.text is FAILS else f"x/{want.text}"
            said = None
            for route, run in routes(e, "c", v):
                if operand and route in ("text", "deferred"):
                    continue  # the segment's own text, checked elsewhere
                if route == "text" and text_of(v, conversion, spec) in ("", ".", ".."):
                    continue  # derived text may be empty: it is no segment
                got, messages = warned(run)
                where = (listed, kind, conversion, spec, v, route)
                assert got == expected, where
                if got is InvalidBindingError:
                    continue
                assert bool(messages) is (not want.covered), (where, messages)
                if route in ("render", "bind", "compile", "compile_many"):
                    said = messages if said is None else said
                    assert messages == said, where
            if want.text is FAILS:
                seen["refused"] += 1
                continue
            seen["covered" if want.covered else "unlike"] += 1
            if want.covered:
                reads_back(e, expected, want, conversion, spec)
    assert seen["covered"] and seen["refused"]


def reads_back(e, path, want, conversion, spec):
    """A covered value's path has a reading that is what the value stands for,
    outside the limits of §7."""
    for fast in (True, False):
        found, _ = warned(lambda: e.match_all(path, fast=fast))
        assert all(warned(lambda r=r: e.render(r))[0] == path for r in found)
        if any(identical(r["c"], want.meaning) for r in found):
            continue
        assert limited(want.meaning, e.params["c"], conversion, spec), (
            e.pattern,
            path,
            want.meaning,
            found,
            fast,
        )


def limited(m, p, conversion, spec):
    """The limits of §7, for a field that reads its type's values."""
    if p.choices is not None:
        # A choice always reads back, unless the type beside it refuses it.
        return p.type is not None and not isinstance(m, p.type)
    if conversion in ("r", "a"):  # a repr that is no literal
        return isinstance(m, float) and math.isinf(m)
    return isinstance(m, float) and spec in (".1f", "g")  # rounding


# -- the same, on random declarations, two fields at a time ----------------------

POOL = [1, 2, True, 1.0, 1.5, "a", "1", "train", None, Decimal("1.0"), Colour.RED,
        One.ONE, Split.TRAIN, Word("train")]  # fmt: skip


@settings(max_examples=400, deadline=None)
@given(
    listed=st.lists(st.sampled_from(POOL), min_size=1, max_size=4),
    fields=st.tuples(st.sampled_from(FIELDS), st.sampled_from(FIELDS)),
    v=st.sampled_from(VALUES),
)
@example(listed=[1], fields=((None, "d"), (None, "")), v=True)
@example(listed=[1.0], fields=((None, "d"), (None, "d")), v=1)
def test_a_binding_warns_when_any_field_differs(listed, fields, v):
    kept = []
    for m in listed:
        if not any(m == k for k in kept):
            kept.append(m)
    c = Param("c", choices=kept)
    e = template(c, "k", fields[0], "-", fields[1])
    # ".", ".." and "" are no segments, but may be part of one.
    texts = [text_of(v, *f) for f in fields]
    if not accepted(v, kept, None) or FAILS in texts:
        assert warned(lambda: e.render(c=v))[0] is InvalidBindingError
        return
    path = "x/k" + "-".join(texts)
    m = meaning(v, kept, None)
    covered = [text_of(m, *f) for f in fields] == texts
    for run in (
        lambda: e.render(c=v),
        lambda: e.bind(c=v).render(),
        lambda: e.compile().render(c=v),
    ):
        got, messages = warned(run)
        assert got == path
        assert bool(messages) is (not covered), (e.pattern, v, messages)
    if covered:
        for fast in (True, False):
            found, said = warned(lambda: e.match_all(path, fast=fast))
            assert any(identical(r["c"], m) for r in found), (e.pattern, path, found)


# -- the other positions ---------------------------------------------------------


class Folder(str):
    """A str subclass, as a path library's own path type may be."""


@pytest.mark.parametrize(
    "p, build, v",
    [
        (AnyPath("p", choices={"/srv"}), lambda p: P(p) / "x", Folder("/srv")),
        (AnyPath("p", choices={"a"}), lambda p: P(p) / "x", Loud("a")),
        (SubPath("p", choices={"a/b"}), lambda p: P("r") / p, Folder("a/b")),
        (
            SubPath("p", choices={PurePosixPath("a/b")}),
            lambda p: P("r") / p,
            PurePosixPath("a/b"),
        ),
    ],
)
def test_path_positions_compare_the_paths(p, build, v):
    e = build(p)
    path, said = warned(lambda: e.render(p=v))
    assert said == set()
    assert warned(lambda: e.compile().render(p=v)) == (path, said)
    assert warned(lambda: e.bind(p=v).render()) == (path, said)
    [m] = p.choices
    assert [r["p"] for r in e.match_all(path)] == [m]


class Elsewhere(str):
    """Equal to a path it does not lead to (an alias, say)."""

    def __new__(cls, text, alias):
        self = super().__new__(cls, text)
        self.alias = alias
        return self

    def __eq__(self, other):
        return self.alias == other

    def __hash__(self):
        return hash(self.alias)


@pytest.mark.parametrize("make", [AnyPath, SubPath], ids=["head", "subpath"])
def test_a_path_that_equals_a_choice_and_leads_elsewhere_warns(make):
    p = make("p", choices={"a/b"})
    e = P(p) / "x" if make is AnyPath else P("r") / p
    v = Elsewhere("c", "a/b")
    results = [
        warned(run)
        for run in (
            lambda: e.render(p=v),
            lambda: e.bind(p=v).render(),
            lambda: e.compile().render(p=v),
        )
    ]
    assert results[0] == results[1] == results[2]
    assert results[0][0] in ("c/x", "r/c") and len(results[0][1]) == 1
    # The literal paths that `bind` remembers are kept by their own text.
    assert P("a/b").render() == "a/b"


def test_a_parameter_inside_a_format_spec_is_held_to_its_declaration():
    n, w = Param("n", type=int), Param("w", choices={4})
    e = P("x") / T(t"{n:{w}}")
    assert warned(lambda: e.render(n=7, w=4)) == ("x/   7", set())
    word = Param("w", choices={"04"})
    f = P("x") / T(t"{n:{word}}")
    assert warned(lambda: f.render(n=7, w=Word("04"))) == ("x/0007", set())
    loud = Param("w", choices={"x"})
    g = P("x") / T(t"{n:{loud}}")  # Loud("x") formats as "X"
    results = [
        warned(run)
        for run in (
            lambda: g.render(n=255, w=Loud("x")),
            lambda: g.bind(w=Loud("x")).render(n=255),
            lambda: g.bind(n=255).render(w=Loud("x")),
            lambda: g.compile().render(n=255, w=Loud("x")),
        )
    ]
    assert all(r == results[0] for r in results)
    assert results[0][0] == "x/FF" and len(results[0][1]) == 1


def test_binding_a_value_before_its_spec_still_reports_it():
    # The value is formatted once the width is bound, by which time the
    # expression holds a constant: it keeps the declaration it was bound to.
    n, w = Param("n", type=int), Param("w")
    e = P("x") / T(t"{n!r:>{w}}")
    want = warned(lambda: e.render(n=True, w=5))
    assert want[0] == "x/ True" and len(want[1]) == 1
    half, said = warned(lambda: e.bind(n=True))
    assert said == set()
    assert warned(lambda: half.render(w=5)) == want
    assert warned(lambda: half.compile().render(w=5)) == want
    assert warned(lambda: half.bind(w=5).render()) == want
    assert warned(lambda: pickle.loads(pickle.dumps(half)).render(w=5)) == want


def test_a_default_is_held_to_the_declaration_like_a_binding():
    n = Param("n", type=int, default=True)
    e = P("x") / T(t"{n}")
    want = warned(lambda: e.render(n=True))
    assert len(want[1]) == 1
    assert warned(lambda: e.render()) == want
    assert warned(lambda: e.compile().render()) == want


def test_unlike_values_mix_with_each_other_in_one_type():
    # {1.0, 2} under :d renders no 1.0, so 1 (which equals it) is not covered.
    c = Param("c", choices=[1.0, 2])
    e = P("x") / T(t"{c:d}")
    path, said = warned(lambda: e.render(c=1))
    assert path == "x/1" and "does not render there" in next(iter(said))
    for fast in (True, False):
        found, said = warned(lambda: e.match_all("x/1", fast=fast))
        assert found == [{"c": 1}]
        assert [m[:18] for m in said] == ["In reading 'x/1': "]


# -- Polars ------------------------------------------------------------------------


@pytest.mark.parametrize("listed, kind", [
    (None, int), (None, bool), (None, int | bool), (None, int | None), (None, None),
    ([1], int), ([0, 1], int), ([True], None), ([True, False], int), ([True], int),
], ids=repr)  # fmt: skip
@pytest.mark.parametrize("rows", [[True], [False], [True, False], [1, 0], ["a"]])
def test_polars_warns_and_renders_as_the_interpreter_does(listed, kind, rows):
    pl = pytest.importorskip("polars")
    from wend.frame import resolve_frame, to_polars

    df = pl.DataFrame({"c": rows})
    compared = 0
    for conversion, spec in FIELDS:
        e = template(Param("c", type=kind, choices=listed), (conversion, spec))
        try:
            lowered, static = warned(lambda: to_polars(e, df.schema))
        except NotImplementedError:
            continue
        each = [warned(lambda v=v: e.render(c=v)) for v in rows]
        try:
            got, said = warned(lambda: resolve_frame(e, df))
        except NotImplementedError:  # pragma: no cover
            raise AssertionError("lowered by to_polars alone") from None
        if any(path is InvalidBindingError for path, _ in each):
            assert got is InvalidBindingError
            continue
        compared += 1
        assert got.to_list() == [path for path, _ in each]
        assert df.select(lowered).to_series().to_list() == got.to_list()
        assert said == set().union(*(messages for _, messages in each))
        assert said <= static  # to_polars has not seen the rows
    if kind is None and listed is None or kind is int and listed is None:
        assert compared or rows == ["a"]


def test_a_null_or_an_empty_column_is_no_unlike_value():
    pl = pytest.importorskip("polars")
    from wend.frame import resolve_frame

    e = P("x") / T(t"{Param('n', type=int)}")
    empty = pl.DataFrame({"n": pl.Series([], dtype=pl.Boolean)})
    assert warned(lambda: resolve_frame(e, empty).to_list()) == ([], set())
    nulls = pl.DataFrame({"n": pl.Series([None], dtype=pl.Boolean)})
    assert warned(lambda: resolve_frame(e, nulls)) == (InvalidBindingError, set())


# -- declarations --------------------------------------------------------------------


@pytest.mark.parametrize(
    "listed, clash",
    [
        ([1, True], "1 and True"),
        ([True, 1], "True and 1"),
        ([1, 1.0], "1 and 1.0"),
        ([0.0, -0.0], "0.0 and -0.0"),
        ([Decimal("1.0"), Decimal("1.00")], "Decimal('1.0') and Decimal('1.00')"),
        (["train", Split.TRAIN], "'train' and <Split.TRAIN: 'train'>"),
        ([1, 1], None),
        (["1", 1], None),
        ([Split.TRAIN, Split.TRAIN], None),
        ({1, True}, None),  # the set has merged them already
        (range(1, 3), None),
    ],
    ids=str,
)
def test_equal_choices_that_differ_warn_when_declared(listed, clash):
    p, said = warned(lambda: Param("c", choices=listed))
    if clash is None:
        assert said == set()
    else:
        [message] = said
        assert clash in message and len(p.choices) == 1


def test_choices_that_render_alike_stay_legal_and_say_why_a_path_is_ambiguous():
    c, said = warned(lambda: Param("c", choices=["1", 1]))
    assert said == set()
    e = P("x") / T(t"{c}.txt")
    with pytest.raises(AmbiguousMatchError, match="'1' and 1 .*both choices of 'c'"):
        e.match("x/1.txt")
    # Another field of the path, or a spec, can tell them apart.
    r = P("x") / T(t"{c}.{c!r}")
    assert r.match("x/1.1")["c"] == 1 and r.match("x/1.'1'")["c"] == "1"


# -- what never warns ------------------------------------------------------------------


def test_analyses_and_matching_do_not_warn_of_values_nobody_bound(tmp_path):
    c, n = Param("c", choices=[1, 2]), Param("n", type=int)
    a, b = P("x") / T(t"{c}"), P("x") / T(t"{n}")
    assert warned(lambda: relate(a, b).same)[1] == set()
    assert warned(lambda: relate(a, b, shared=False, thorough=True).same)[1] == set()
    (tmp_path / "1").write_text("")
    (tmp_path / "1.0").write_text("")
    e = P(tmp_path) / T(t"{c}")
    found, said = warned(lambda: [m["c"] for m in e.glob()])
    assert found == [1] and said == set()


@pytest.mark.parametrize("choices", [None, [1, 2], range(1, 4)])
@pytest.mark.parametrize("below", [P(Param("root")), P(Param("root")) / "raw"])
def test_relate_runs_neither_warns_nor_answers_by_the_warning_filter(below, choices):
    # Its search renders runs of its own, some of them (not every case here) at n=True
    a, b = below / Param("a"), below / Param("n", type=int, choices=choices)

    def ask():
        return relate_runs(a, b, Same("root"), Differ("a"))

    answer, messages = warned(ask)
    assert messages == set() and answer.same == "sometimes"
    with warnings.catch_warnings():
        warnings.simplefilter("error", WendWarning)
        assert repr(ask()) == repr(answer)


def test_glob_reports_a_reading_that_is_not_declared(tmp_path):
    (tmp_path / "1.0").write_text("")
    e = P(tmp_path) / T(t"{Param('c', choices=[1, 2])!r}")
    found, said = warned(lambda: [m["c"] for m in e.glob()])
    assert found == [1.0] and len(said) == 1


def test_as_an_error_the_warning_is_the_later_rule():
    # Each route raises, and none falls back to rendering the path.
    n = Param("n", type=int)
    e = P("x") / T(t"{n}")
    with warnings.catch_warnings():
        warnings.simplefilter("error", WendWarning)
        for _, run in routes(e, "n", True):
            with pytest.raises(WendWarning):
                run()
        assert e.render(n=1) == "x/1"
        assert (P("x") / T(t"{n:d}")).render(n=True) == "x/1"


def test_the_warning_shows_by_default():
    code = (
        "from wend import P, Param, T\n"
        "def f():\n"
        "    return (P('x') / T(t'{Param(\"n\", type=int)}')).render(n=True)\n"
        "assert f() == 'x/True'\n"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert out.returncode == 0 and "WendWarning: n=True renders" in out.stderr
    assert issubclass(wend.WendWarning, FutureWarning)

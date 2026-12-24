"""The native matcher held to wend's contract (docs/SEMANTICS.md) on random expressions.

The expressions, bindings and independent evaluator are those of
``tests/contract_test.py``. That evaluator applies pathlib's operations one by one and
shares no code with wend's matcher or its renderer, so agreeing with it is evidence about
the native code that agreeing with wend's own matcher is not.
"""

from __future__ import annotations

from pathlib import PurePosixPath
from string.templatelib import Interpolation, Template

from contract_test import (
    SETTINGS,
    build,
    envs,
    evaluate,
    ref_outcome,
    safe_terms,
    terms,
)
from hypothesis import assume, event, given
from hypothesis import strategies as st
from parity_test import answers, reference, typed

from wend import Absolute, AnyPath, P, Param, PathExpr, Segment, SubPath, T


def built(term) -> PathExpr | None:
    try:
        return build(term)
    except TypeError, ValueError:  # refused at construction
        return None


texts = st.lists(
    st.sampled_from(
        [*"/ab.-_01x9 é", "..", "//", "\x00", "base", "chunk_", ".parquet"]
    ),
    max_size=12,
).map("".join)


@st.composite
def near(draw, path: str) -> str:
    """A path a few edits from ``path``."""
    for _ in range(draw(st.integers(0, 3))):
        i, j = sorted(
            (draw(st.integers(0, len(path))), draw(st.integers(0, len(path))))
        )
        path = path[:i] + draw(texts.map(lambda t: t[:3])) + path[min(j, i + 3) :]
    return path


@SETTINGS
@given(st.data(), terms, envs)
def test_contract(data, term, env):
    """§7: the reading of a rendered path, and of paths near it, is wend's; and every
    reading renders to its path by the independent evaluator."""
    expr = built(term)
    assume(expr is not None)
    kind, value = ref_outcome(term, env)
    path = str(value) if kind == "ok" else data.draw(texts)
    paths = [path, *(data.draw(near(path)) for _ in range(4))]
    found, read = answers(expr, paths)
    event("native" if found.fallback is None else f"fallback: {found.fallback[-30:]}")
    for path, row in read:
        if row is not None:
            event("matched")
            bound = {k: v for k, (_, v) in row.items()}
            assert expr.render(bound) == str(PurePosixPath(path))
            # A parameter that simplification dropped, as `.parent` does, keeps its value
            # of `env`; the evaluator may then refuse what wend never looks at.
            other = ref_outcome(term, {**env, **bound})
            if other[0] == "ok":
                event("evaluator agrees")
                assert str(other[1]) == str(PurePosixPath(path)), (expr, path, bound)


@SETTINGS
@given(st.data(), safe_terms, envs)
def test_bindings_do_not_escape_a_literal_base(data, term, env):
    """§3: what matches below a literal base is inside it, whatever the path says."""
    inner = built(term)
    assume(inner is not None)
    try:
        expr = P("/base") / inner
    except TypeError, ValueError:
        return
    try:
        path = expr.render(env)
    except ValueError:
        path = "/base/" + data.draw(texts)
    paths = [path, *(data.draw(near(path)) for _ in range(5))]
    found, read = answers(expr, paths)
    event("native" if found.fallback is None else "fallback")
    for path, row in read:
        if row is not None:
            event("matched")
            out = PurePosixPath(path)
            assert out.is_relative_to("/base") and ".." not in out.parts, (expr, path)


# Expressions that all have a plan, so that no example is spent on the fallback.
INT_SPECS = [
    "",
    "d",
    "03d",
    "x",
    "#x",
    "02X",
    "+",
    " d",
    ",",
    "08,",
    "_>5",
    "0^5",
    "-=4",
]
STR_SPECS = ["", "4", ">3", "0<3", "a^4", ".2", "_<4.2", "04"]
CHOICES = {"a", "ab", "b-1", "1"}
fields = st.one_of(
    st.builds(
        lambda name, conv, spec: Interpolation(Param(name, type=int), name, conv, spec),
        st.sampled_from(["i", "j"]),
        st.none(),
        st.sampled_from(INT_SPECS),
    ),
    st.builds(
        lambda name, spec: Interpolation(Param(name, type=int), name, "s", spec),
        st.sampled_from(["i", "j"]),
        st.sampled_from(["", ">4", "0^4"]),
    ),
    st.builds(
        lambda name, conv, spec: Interpolation(Param(name, type=str), name, conv, spec),
        st.sampled_from(["w", "v"]),
        st.sampled_from([None, "s"]),
        st.sampled_from(STR_SPECS),
    ),
    st.just(Interpolation(Param("c", choices=CHOICES), "c", None, "")),
    st.just(Interpolation(Param("n", type=int, choices={1, 10, -1}), "n", None, "02d")),
)
literals = st.sampled_from(["", "", "a", "-", "_", ".", "0", "1", "-a", "é", "x."])
templates = st.lists(st.tuples(literals, fields), min_size=1, max_size=3).flatmap(
    lambda pairs: literals.map(
        lambda last: T(Template(*(x for pair in pairs for x in pair), last))
    )
)
parts = st.one_of(
    templates,
    st.sampled_from(["a", "b.c", ".."]),
    st.sampled_from(
        [Segment("s"), SubPath("p"), SubPath("q"), Param("c", choices=CHOICES)]
    ),
)
heads = st.sampled_from(
    [P("."), P("/"), P("//"), P("/r"), P(Param("h")), P(AnyPath("g")), P(Absolute("f"))]
)
values = st.fixed_dictionaries(
    {
        **dict.fromkeys("ij", st.integers(-300, 12000) | st.integers(-(2**65), 2**65)),
        **dict.fromkeys("wv", st.text("ab01-_. é", max_size=4)),
        "c": st.sampled_from(sorted(CHOICES)),
        "n": st.sampled_from([1, 10, -1]),
        "s": st.text("ab01-.", min_size=1, max_size=3),
        **dict.fromkeys("pq", st.sampled_from([".", "a", "a/b.c", "1/a/a"])),
        "h": st.sampled_from([".", "a", "/", "/a/b", "../a", "//a"]),
        "g": st.sampled_from([".", "a/b", "/", "//b"]),
        "f": st.sampled_from(["/", "//a", "/a/b"]),
    }
)


@SETTINGS
@given(st.data(), heads, st.lists(parts, max_size=4), values)
def test_expressions_with_a_plan(data, expr, rest, env):
    try:
        for part in rest:
            expr = expr / part
    except ValueError:
        return
    env = {k: v for k, v in env.items() if k in expr.param_names}
    try:
        path = expr.render(env)
        rendered = True
    except ValueError:
        path, rendered = data.draw(texts), False
    paths = [path, *(data.draw(near(path)) for _ in range(4))]
    found, read = answers(expr, paths)
    # An int alone at the head of an expression is not a path that can be split.
    assert found.fallback in (
        None,
        f"{next(iter(expr.params), None)!r} is declared {int!r}",
    )
    event(f"rendered: {rendered}, matched: {found.matched()[0]}")
    if rendered and ".2" not in expr.pattern:  # a precision loses what it cuts
        # §7's completeness: the binding that was rendered is a reading.
        assert typed(env) in reference(expr, path)
        assert read[0][1] in (None, typed(env))


def test_evaluator_is_independent():
    """The property above means nothing if the evaluator calls wend's matcher."""
    assert "match" not in evaluate.__code__.co_names

"""An exhaustive control for ``relate`` and its oracle: every binding of a
small domain, rendered by wend.

It shares no reasoning with ``wend._relate``, ``wend._overlap`` or
``wend._languages``. It reads an expression only for its parameters and the
characters of its literal text, and asks wend's renderer what each binding
renders. A "never" that a binding here relates is wrong; an "always" that one
here does not relate is wrong. The domain is small, so finding nothing proves
nothing: it is a control, as the pooled bindings are.

Each name ranges over:
- every text of up to ``length`` characters drawn from the expressions'
  literal characters and ``a`` (the small-model alphabet of word equations:
  the constants' letters and one more), the literal segments themselves, and
  a few paths with separators, anchors and ``..``;
- for a declared type, values of it: ``int``s (and a ``bool``, which is
  one), both ``bool``s, and `Faced` values of the type where it may be
  subclassed;
- `Faced` values, whose ``os.fspath`` and ``format`` give different texts, as
  a value of a type of its own may (SEMANTICS §15.3, 1).
"""

from __future__ import annotations

import itertools
from collections.abc import Iterator
from typing import Any

from wend import PathExpr
from wend._expr import Const, Deferred, Field, Seg, Text
from wend._relate import lexically
from wend.errors import WendError


class Faced:
    """A value whose path text and formatted text differ."""

    def __init__(self, path: str, text: str) -> None:
        self.path, self.text = path, text

    def __fspath__(self) -> str:
        return self.path

    def __format__(self, spec: str) -> str:
        return self.text

    def __str__(self) -> str:
        return self.text

    def __repr__(self) -> str:
        return f"Faced({self.path!r}, {self.text!r})"


def _literals(e: Any, out: set[str]) -> None:
    """The literal texts of ``e``: segments, pieces and operation arguments."""
    if isinstance(e, str):
        out.add(e)
    elif isinstance(e, PathExpr):
        _literals(e.head, out)
        for part in e.parts:
            _literals(part, out)
    elif isinstance(e, Deferred):
        _literals(e.base, out)
        _literals(e.arg, out)
    elif isinstance(e, Seg):
        if e.literal is not None:
            out.add(e.literal)
        for piece in e.pieces:
            _literals(piece, out)
    elif isinstance(e, Text):
        for piece in e.pieces:
            _literals(piece, out)
    elif isinstance(e, Field) and isinstance(e.source, Const):
        out.add(str(e.source.value))


def domain(a: PathExpr, b: PathExpr, length: int = 2) -> dict[str, list[Any]]:
    """Each name of ``a`` and ``b``, and the values it ranges over."""
    lits: set[str] = set()
    _literals(a, lits)
    _literals(b, lits)
    lits = {x for x in lits if "/" not in x and x}
    sigma = sorted({c for x in lits for c in x} | {"a"})[:6]
    words = [
        "".join(w)
        for k in range(length + 1)
        for w in itertools.product(sigma, repeat=k)
    ]
    paths = ["a/b", "a/a", "a.b/a", "/a", "//a", "..", "a/..", "x.txt/a"]
    texts = list(dict.fromkeys([*words, *sorted(lits), *paths]))
    faced = [Faced(x, y) for x in ("a", "a.b", "x.txt") for y in ("a", "x", "1")]
    params = {
        **{p.name: p for p in a.params.values()},
        **{p.name: p for p in b.params.values()},
    }
    out: dict[str, list[Any]] = {}
    for name, p in sorted(params.items()):
        if p.type is bool:
            vals: list[Any] = [False, True]
        elif p.type is int:
            vals = [0, 1, 2, 7, 10, 100, -1, True, FacedInt(3, "a", "x")]
        elif p.type is None:
            vals = [*texts, *faced]
        else:
            vals = list(texts)
        if p.choices is not None:
            vals = [
                *sorted(p.choices, key=repr),
                *vals,
                *(Chosen(f.path, f.text, p.choices) for f in faced),
            ]
        out[name] = vals
    return out


class FacedInt(int):
    """An ``int`` whose path text and formatted text are its own."""

    def __new__(cls, v: int, path: str, text: str) -> FacedInt:
        o = int.__new__(cls, v)
        o.path, o.text = path, text
        return o

    __fspath__ = Faced.__fspath__
    __format__ = Faced.__format__
    __str__ = Faced.__str__


class Chosen(Faced):
    """A `Faced` value equal to a choice (SEMANTICS §15.3, 7)."""

    def __init__(self, path: str, text: str, choices: Any) -> None:
        super().__init__(path, text)
        self.choice = min(choices, key=repr)

    def __eq__(self, other: object) -> bool:
        return True

    def __hash__(self) -> int:
        return hash(self.choice)


def layered(pools: list[list[Any]]) -> Iterator[tuple[Any, ...]]:
    """Every combination of one value from each pool, by the greatest index
    it uses: all of the small values together before any large one."""
    if not pools:
        yield ()
        return
    top = max(len(p) for p in pools)
    for level in range(top):
        ranges = [range(min(level + 1, len(p))) for p in pools]
        for idx in itertools.product(*ranges):
            if max(idx) == level:
                yield tuple(p[i] for p, i in zip(pools, idx, strict=True))


def _render(e: PathExpr, env: dict[str, Any]) -> str | None:
    try:
        return e.render({k: v for k, v in env.items() if k in e.param_names})
    except WendError, ValueError, TypeError:
        return None


def counterexample(
    a: PathExpr, b: PathExpr, how: str, claim: str, limit: int = 40_000
) -> dict[str, Any] | None:
    """A shared binding of the small domain, among its first ``limit``, that
    refutes ``claim`` (``"never"`` or ``"always"``) of ``how``; None if none
    does."""
    dom = domain(a, b)
    names = sorted(dom)
    for combo in itertools.islice(layered([dom[k] for k in names]), limit):
        env = dict(zip(names, combo, strict=True))
        pa, pb = _render(a, env), _render(b, env)
        if pa is None or pb is None:
            continue
        holds = lexically(pa, pb) == how
        if (claim == "never" and holds) or (claim == "always" and not holds):
            return env
    return None


# -- the control itself ---------------------------------------------------------------


def test_the_small_domain_finds_what_a_wrong_answer_misses():
    from wend import P, Param, T

    p, q = Param("p"), Param("q")
    # a/{p}/{p} is a/x/x where p is "x": a word of the domain's alphabet.
    env = counterexample(P("a") / p / p, P("a") / "x" / "x", "same", "never")
    assert env == {"p": "x"}
    # It is not always: p = "a" renders a/a/a.
    assert (
        counterexample(P("a") / p / p, P("a") / "x" / "x", "same", "always") is not None
    )
    # A value whose path text and formatted text differ: {q} alone in a
    # segment renders os.fspath, {q}.txt formats it.
    a, b = P("d") / q / T(t"{q}.txt"), P("d") / "x.txt" / "a.txt"
    env = counterexample(a, b, "same", "never")
    assert env is not None
    assert a.render(env) == b.render(env)
    # Nothing in the domain makes d/{p} the same as d/{p}/a.
    assert counterexample(P("d") / p, P("d") / p / "a", "same", "never") is None


def test_the_small_domain_ranges_over_each_declared_type():
    from wend import P, Param

    n, f, c = (
        Param("n", type=int),
        Param("f", type=bool),
        Param("c", choices=("x", "y")),
    )
    dom = domain(P("d") / n / f, P("d") / c)
    assert False in dom["f"] and True in dom["f"] and len(dom["f"]) == 2
    assert any(isinstance(v, FacedInt) for v in dom["n"])
    assert dom["c"][:2] == ["x", "y"] and any(isinstance(v, Chosen) for v in dom["c"])

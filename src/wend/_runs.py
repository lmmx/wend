"""How the paths of two different runs relate (docs/SEMANTICS.md §15.7).

`relate_runs` pairs bindings of one expression with bindings of another, over
the pairs that meet given constraints. `"never"` is proved by reading a name's
value back from the path; `"sometimes"` by rendering two runs that show it.
"""

from __future__ import annotations

import dataclasses
import itertools
import re
from collections import deque
from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any

from . import _languages as L
from ._alike import quietly
from ._expr import REL, Field, PathExpr, Seg
from ._overlap import _alternatives
from ._params import Param
from ._relate import _HOWS, Certainty, Example, How, Relation, _tokens, relate


# -- two runs' paths -----------------------------------------------------------


def differ(v: Any, w: Any) -> bool:
    """Whether two values of a key tell two runs apart: they are unequal, and
    so are their texts. ``1`` and ``"1"`` name one run, as do ``1`` and
    ``True``."""
    return v != w and str(v) != str(w)


class _Names:
    """A constraint on the bindings of two runs, by parameter name."""

    def __init__(self, *names: str) -> None:
        for n in names:
            if not isinstance(n, str):
                raise TypeError(f"{type(self).__name__} takes names, not {n!r}")
        self.names = frozenset(names)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _Names) and (
            (type(self), self.names) == (type(other), other.names)
        )

    def __hash__(self) -> int:
        return hash((type(self), self.names))

    def __repr__(self) -> str:
        return f"{type(self).__name__}({', '.join(map(repr, sorted(self.names)))})"


class Same(_Names):
    """Each of these names has one value in both runs (`relate_runs`), as if both
    bound the same object. Values that are only equal are not one value: ``1``,
    ``1.0`` and ``True`` render three texts, and ``0.0`` and ``-0.0`` two."""


class Differ(_Names):
    """At least one of these names has two values in the two runs, unequal and
    of unequal text: ``1`` and ``"1"`` name one run (`relate_runs`). Several
    ``Differ`` constraints must each hold."""

    def __init__(self, *names: str) -> None:
        super().__init__(*names)
        if not names:
            raise ValueError("Differ() of no names holds of no two runs")


Constraint = Same | Differ


@quietly  # it renders runs of its own, whose values nobody bound
def relate_runs(
    a: Any, b: Any, *constraints: Constraint, thorough: bool = False
) -> Relation:
    """How ``a``'s path in one run relates to ``b``'s in another, over every
    pair of runs that meets all the ``constraints``.

    `Same` ties names, and `Differ` rules out runs alike in all of its names.
    A name no constraint mentions is free: each run binds it for itself. (In
    `relate` a name both sides use is tied, as within one run.)

    ``a`` and ``b`` are expressions, unions or path strings. Values are assumed
    to be of builtin types. ``"never"`` is then a proof that no two such runs
    meet, and every ``"sometimes"`` comes with an example of two that do. What
    is neither is ``"unknown"``, so only ``"never"`` says that runs are apart.
    ``thorough=True`` is `relate`'s. The rules are in docs/SEMANTICS.md §15.7.

    >>> from wend import Differ, P, Param, Same, T, relate_runs
    >>> root, day, part = Param("root"), Param("day"), Param("part")
    >>> out = P(root) / T(t"{day}.csv")
    >>> relate_runs(out, out, Same("root"), Differ("day")).same
    'never'
    >>> out = P(root) / T(t"{day}-{part}.csv")
    >>> relate_runs(out, out, Same("root"), Differ("day", "part")).same
    'sometimes'
    """
    shared, apart = _parted(constraints)
    found = [
        _relate_pair(x, y, shared, apart, thorough)
        for x in _alternatives(a)
        for y in _alternatives(b)
    ]
    if len(found) == 1:
        return found[0]
    # A union's path may be any alternative's, so "always" is not kept, and
    # "sometimes" needs an example from one pair (as in `relate`).
    out: dict[How, Certainty] = {}
    examples = []
    for how in _HOWS:
        shown = [ex for r in found for ex in r.examples if ex.how == how]
        examples += shown[:1]
        if shown:
            out[how] = "sometimes"
        else:
            never = all(r[how] == "never" for r in found)
            out[how] = "never" if never else "unknown"
    return Relation(
        out["same"],
        out["inside"],
        out["contains"],
        shared=False,
        examples=tuple(examples),
        assumptions=frozenset().union(*(r.assumptions for r in found)),
    )


def _relate_pair(
    a: PathExpr,
    b: PathExpr,
    shared: frozenset[str],
    apart: tuple[frozenset[str], ...],
    thorough: bool,
) -> Relation:
    names = _fresh(a.param_names | b.param_names | shared, b.param_names - shared)
    back = {new: old for old, new in names.items()}
    plain = relate(a, _renamed(b, names), builtin_values=True, thorough=thorough)
    examples = {
        ex.how: dataclasses.replace(
            ex, b_bindings={back.get(n, n): v for n, v in ex.b_bindings.items()}
        )
        for ex in plain.examples
    }
    out: dict[How, Certainty] = {how: plain[how] for how in _HOWS}
    if apart:
        proof = _Keys(a, b, shared)
        if out["same"] != "never" and any(map(proof.settle, apart)):
            out["same"] = "never"
        # Where one path is below the other, only their first segments pair.
        below = _Keys(a, b, shared, ends=False)
        if any(map(below.settle, apart)):
            out["inside"] = out["contains"] = "never"
        for how in _HOWS:
            if out[how] == "never":
                examples.pop(how, None)
                continue
            ex = _witness(
                a,
                b,
                how,
                shared,
                apart,
                examples.get(how),
                proof if how == "same" else below,
            )
            examples.pop(how, None)
            if ex is not None:
                examples[how] = ex
            if out[how] != "always":
                out[how] = "unknown" if ex is None else "sometimes"
    return Relation(
        out["same"],
        out["inside"],
        out["contains"],
        shared=False,
        examples=tuple(examples[how] for how in _HOWS if how in examples),
        assumptions=plain.assumptions | {"builtin_values"},
    )


def _parted(
    constraints: Iterable[Constraint],
) -> tuple[frozenset[str], tuple[frozenset[str], ...]]:
    """The names tied, and what is left of each `Differ` once they are."""
    constraints = tuple(constraints)
    for c in constraints:
        if not isinstance(c, (Same, Differ)):
            raise TypeError(f"a constraint is Same(...) or Differ(...), not {c!r}")
    shared = frozenset(n for c in constraints if isinstance(c, Same) for n in c.names)
    apart = []
    for c in constraints:
        if isinstance(c, Differ):
            left = c.names - shared
            if not left:
                raise ValueError(f"no two runs meet {c}: Same ties all its names")
            apart.append(left)
    return shared, tuple(dict.fromkeys(apart))


def _fresh(taken: Iterable[str], names: Iterable[str]) -> dict[str, str]:
    taken, out = set(taken), {}
    for n in sorted(names):
        new = n + "'"
        while new in taken:
            new += "'"
        taken.add(new)
        out[n] = new
    return out


def _renamed(e: PathExpr, names: Mapping[str, str]) -> PathExpr:
    params = e.params
    return e.bind(
        {
            n: dataclasses.replace(params[n], name=new)
            for n, new in names.items()
            if n in params
        }
    )


# -- keys read back from the path ----------------------------------------------

# How a field's text comes from its value. Two uses of one shape render one
# text for one value.
Shape = tuple[Any, ...]
_INT_SPEC = re.compile(r"(?:0\d+)?([dxXob]?)")
_BASES = {"": 10, "d": 10, "x": 16, "X": 16, "o": 8, "b": 2}


def _numeral(digits: str) -> L.NFA:
    return L.concat(L.union(L.text(""), L.text("-")), L.plus(L.word([L.chars(digits)])))


_NUMERALS = {
    "": _numeral("0123456789"),
    "d": _numeral("0123456789"),
    "x": _numeral("0123456789abcdef"),
    "X": _numeral("0123456789ABCDEF"),
    "o": _numeral("01234567"),
    "b": _numeral("01"),
}
_ANY = L.star(L.word([L.SEGCHAR]))
_BOOLS = L.union(L.text("True"), L.text("False"))


def _shape(f: Any) -> Shape | None:
    """How a field derives its text; None where that is not read (a literal
    character, a dynamic spec, a name or stem taken of a path)."""
    if (
        not isinstance(f, Field)
        or not isinstance(f.source, Param)
        or f.static_spec is None
    ):
        return None
    if f.role == "segment" or (f.conversion is None and f.static_spec == ""):
        return ("plain",)
    return ("format", f.conversion, f.static_spec)


def _int_code(f: Any) -> str | None:
    """The presentation type of a field that renders only builtin ints (and
    bools), as their digits; None for any other. ``int(text, base)`` is then
    the value, whatever the padding."""
    if _shape(f) is None or f.conversion is not None:
        return None
    m = _INT_SPEC.fullmatch(f.static_spec)
    # Under d, x, o or b every other builtin value is refused.
    return m[1] if m and (m[1] or f.source.type is int) else None


def _one_value(f: Field, g: Field) -> bool:
    """Whether two builtin values with one text, one in each field, never
    `differ`."""
    m, n = _int_code(f), _int_code(g)
    if m is not None and n is not None:
        return _BASES[m] == _BASES[n]
    return f.source == g.source and _shape(f) == _shape(g) and _reads_back(f)


def _words(f: Field) -> dict[Any, str] | None:
    """The text of each value ``choices`` admits, when builtin values equal to
    a choice all render as it does: strings, and ints under a spec."""
    p = f.source
    assert isinstance(p, Param)
    if not p.choices or f.conversion is not None or f.static_spec is None:
        return None
    strings = all(type(c) is str for c in p.choices)
    ints = p.type is int and f.static_spec and all(type(c) is int for c in p.choices)
    if not (strings or ints):
        return None
    out = {}
    for c in p.choices:
        try:
            out[c] = format(c, f.static_spec)
        except TypeError, ValueError, ArithmeticError:
            pass  # a choice this field refuses renders nothing
    return out


def _reads_back(f: Field) -> bool:
    """Whether two builtin values with one text here never `differ`."""
    p, shape = f.source, _shape(f)
    if shape is None:
        return False
    if shape == ("plain",):
        return True  # the text is str(value)
    assert isinstance(p, Param)
    words = _words(f)
    return words is not None and len(set(words.values())) == len(words)


def _field_language(f: Field) -> L.NFA:
    """Every text ``f`` may render for a builtin value, and maybe more."""
    p, shape = f.source, _shape(f)
    if shape is None:
        return _ANY
    assert isinstance(p, Param)
    words = _words(f)
    if words is not None:
        return L.union(*(L.text(t) for t in words.values())) if words else L.empty()
    code = _int_code(f)
    if code is None:
        return _ANY
    digits = _NUMERALS[code]
    return L.union(digits, _BOOLS) if shape == ("plain",) else digits


Use = tuple[str, int]  # the side, and the field's place in the segment


class _Keys:
    """What one path rendered by both ``a`` and ``b`` says of their fields.

    Segments that hold the same place in both paths render one text. Within
    such a pair, a field of one name and shape on each side renders one text
    too, if on every text both segments render the two fields cover the same
    characters. What is settled so cancels elsewhere, as a shared name does.
    Fields of one name that write an integer in one base give one value too,
    though not one text elsewhere: `{n:04d}` and `{n:d}`.

    With ``ends=False`` the paths need not be one: it is enough that either is
    at or below the other. Only segments counted from the start then pair.
    """

    def __init__(
        self, a: PathExpr, b: PathExpr, shared: frozenset[str], *, ends: bool = True
    ) -> None:
        self.shared = shared
        self.params = (a.params, b.params)
        self.pairs = _aligned(a, b, shared, ends)
        self.settled: set[tuple[str, Shape]] = set()
        self.read: set[str] = set()  # names two such runs agree on
        self.empty = False  # no path is rendered by both
        while self._pass():
            pass

    def settle(self, names: frozenset[str]) -> bool:
        """Whether one path means one value of every name."""
        return self.empty or names <= self.read

    def _alike(self, x: Any, y: Any) -> bool:
        if isinstance(x, str) or isinstance(y, str):
            return x == y
        shape = _shape(x)
        if shape is None or shape != _shape(y) or x.source.name != y.source.name:
            return False
        n = x.source.name
        return (n in self.shared and x.source == y.source) or (n, shape) in self.settled

    def rest(self, x: Seg, y: Seg) -> tuple[list[Any], list[Any]]:
        """The two segments less what is alike at either end."""
        s, t = _tokens(x), _tokens(y)
        while s and t and self._alike(s[0], t[0]):
            s, t = s[1:], t[1:]
        while s and t and self._alike(s[-1], t[-1]):
            s, t = s[:-1], t[:-1]
        return s, t

    def _pass(self) -> bool:
        before = len(self.settled)
        for x, y in self.pairs:
            s, t = self.rest(x, y)
            both = _both(s, t)
            if L.path(both) is None:
                self.empty = True
                return False
            for i, j in _matching(s, t):
                f, g = s[i], t[j]
                n, shape = f.source.name, _shape(f)
                alike = shape == _shape(g)
                if (n, shape) in self.settled if alike else n in self.read:
                    continue
                if _apart_word(both, ("a", i), ("b", j)) is None:
                    if alike:
                        self.settled.add((n, shape))
                    if _one_value(f, g):
                        self.read.add(n)
        return len(self.settled) > before

    def ambiguous(self) -> Iterator[tuple[dict[str, str], dict[str, str]]]:
        """Texts of the fields of each side, on a segment both sides render
        with a field covering different characters."""
        for x, y in self.pairs:
            s, t = self.rest(x, y)
            both = _both(s, t)
            for i, j in _matching(s, t):
                word = _apart_word(both, ("a", i), ("b", j))
                if word is None:
                    continue
                texts: dict[Use, str] = {
                    (side, n): ""
                    for side, toks in (("a", s), ("b", t))
                    for n, f in enumerate(toks)
                    if _shape(f) is not None
                }
                for lab, fx in word:
                    if lab is not None:
                        for use, _ in fx:
                            if use in texts:
                                texts[use] += L.pick(lab)
                ta, tb = (
                    {toks[n].source.name: v for (d, n), v in texts.items() if d == side}
                    for side, toks in (("a", s), ("b", t))
                )
                yield ta, tb


def _aligned(
    a: PathExpr, b: PathExpr, shared: frozenset[str], ends: bool
) -> list[tuple[Seg, Seg]]:
    """Pairs of segments that render the same place of one path. A segment
    renders exactly one, so they pair from the end as far as both sides hold
    segments (if ``ends``, for one path); and from the start, after a head
    both runs share, which holds of a path and one below it too."""
    out: dict[tuple[int, int], tuple[Seg, Seg]] = {}
    n, m = len(a.parts), len(b.parts)
    for k in range(1, min(n, m) + 1 if ends else 1):
        x, y = a.parts[-k], b.parts[-k]
        if not (isinstance(x, Seg) and isinstance(y, Seg)):
            break
        out[n - k, m - k] = (x, y)
    names = PathExpr(a.head, ()).param_names
    if a.head == b.head and names <= shared:
        for k, (x, y) in enumerate(zip(a.parts, b.parts, strict=False)):
            if isinstance(x, Seg) and isinstance(y, Seg):
                out[k, k] = (x, y)
            elif not (x == y and PathExpr(REL, (x,)).param_names <= shared):
                break
    return list(out.values())


def _matching(s: list[Any], t: list[Any]) -> Iterator[tuple[int, int]]:
    """The places of two fields of one name whose texts, if one, tell of
    their values."""
    for i, f in enumerate(s):
        for j, g in enumerate(t):
            if _shape(f) is None or _shape(g) is None or f.source.name != g.source.name:
                continue
            if _shape(f) == _shape(g) or _one_value(f, g):
                yield i, j


def _both(s: list[Any], t: list[Any]) -> L.NFA:
    def side(name: str, toks: list[Any]) -> L.NFA:
        parts = [
            L.text(x) if isinstance(x, str) else L.tag(_field_language(x), (name, i))
            for i, x in enumerate(toks)
        ]
        return L.compact(L.concat(*parts))

    return L.product(side("a", s), side("b", t))


def _apart_word(
    n: L.NFA, u: Use, v: Use
) -> list[tuple[L.Label | None, tuple[L.Effect, ...]]] | None:
    """A shortest word on which fields ``u`` and ``v`` cover different
    characters, or None if they never do."""
    start: tuple[int, bool] = (n.start, False)
    prev: dict[tuple[int, bool], Any] = {start: None}
    todo: deque[tuple[int, bool]] = deque([start])
    while todo:
        at = todo.popleft()
        s, bad = at
        if bad and s in n.finals:
            out = []
            while prev[at] is not None:
                at, step = prev[at]
                out.append(step)
            return out[::-1]
        for lab, t, fx in n.edges[s]:
            uses = {use for use, _ in fx}
            to = (t, bad or (lab is not None and (u in uses) != (v in uses)))
            if to not in prev:
                prev[to] = (at, (lab, fx))
                todo.append(to)
    return None


# -- two runs that show it -------------------------------------------------------

_INTS = (1, 2, 0, 10, 11, 100, 1000, 12345)
_FLOATS = (1.0, 2.0, 1.0000001, 0.5)
_STRS = (
    "a",
    "b",
    "a-b",
    "a_b",
    "a.b",
    "aaaaaaaaaaa1",
    "aaaaaaaaaaa2",
    "1",
    "2",
    "a ",
    " a",
)


def _pool(p: Param) -> tuple[Any, ...]:
    if p.choices is not None:
        return tuple(sorted(p.choices, key=repr))
    if p.type is bool:
        return (False, True)
    return {int: _INTS, float: _FLOATS}.get(p.type, _STRS)


def _of_text(p: Param, text: str) -> list[Any]:
    """Values of ``p`` that may render ``text``."""
    out: list[Any] = [c for c in _pool(p) if p.choices is not None]
    if p.choices is None:
        if p.type is int:
            try:
                out.append(int(text))
            except ValueError:
                pass
        else:
            out.append(text)
    return out


def _witness(
    a: PathExpr,
    b: PathExpr,
    how: How,
    shared: frozenset[str],
    apart: tuple[frozenset[str], ...],
    ex: Example | None,
    proof: _Keys,
) -> Example | None:
    """Bindings of two different runs that show ``how``, if one is found."""
    pa, pb = a.params, b.params
    # A key a side's path does not use still has a value in that side's run.
    declared = {**pb, **pa}
    keys = {n: declared.get(n, Param(n)) for n in sorted(frozenset().union(*apart))}
    base_a = {n: _pool(p)[0] for n, p in {**keys, **pa}.items() if _pool(p)}
    base_b = {n: _pool(p)[0] for n, p in {**keys, **pb}.items() if _pool(p)}
    base_b |= {n: base_a[n] for n in shared & base_a.keys()}
    if ex is not None:
        base_a |= _defaults(pa) | ex.a_bindings
        base_b |= _defaults(pb) | ex.b_bindings

    def show(ea: dict[str, Any], eb: dict[str, Any]) -> Example | None:
        for n in shared:  # one value in both runs, whichever path uses it
            if n in pa and n in pb:
                if ea.get(n) != eb.get(n):
                    return None
            elif n in ea or n in eb:
                ea[n] = eb[n] = eb[n] if n in pb else ea[n]
        for names in apart:
            if not any(differ(ea[n], eb[n]) for n in names if n in ea and n in eb):
                return None
        try:
            x, y = a.render(ea), b.render(eb)
        except Exception:  # not two runs: a binding one side refuses
            return None
        return Example(how, x, y, ea, eb) if _shows(x, y, how) else None

    found = show(dict(base_a), dict(base_b))
    if found is not None:
        return found
    # One name of each Differ told apart, by a few pairs of values.
    for chosen in itertools.islice(itertools.product(*map(sorted, apart)), 64):
        names = sorted(set(chosen))
        pairs = (itertools.permutations(_pool(keys[n]), 2) for n in names)
        for picks in itertools.islice(itertools.product(*pairs), 200):
            ea, eb = dict(base_a), dict(base_b)
            for n, (v, w) in zip(names, picks, strict=True):
                ea[n], eb[n] = v, w
            found = show(ea, eb)
            if found is not None:
                return found
    for ta, tb in proof.ambiguous():
        options = [
            [(d, n, v) for v in _of_text(params[n], text)][:24]
            for d, params, texts in ((0, pa, ta), (1, pb, tb))
            for n, text in texts.items()
        ]
        for picked in itertools.islice(itertools.product(*options), 2000):
            envs = (dict(base_a), dict(base_b))
            for d, n, v in picked:
                envs[d][n] = v
            found = show(*envs)
            if found is not None:
                return found
    return None


def _defaults(params: Mapping[str, Param]) -> dict[str, Any]:
    return {n: p.default for n, p in params.items() if p.has_default}


def _shows(x: str, y: str, how: How) -> bool:
    if how == "same":
        return x == y
    inner, outer = (Path(x), Path(y)) if how == "inside" else (Path(y), Path(x))
    return inner != outer and inner.is_relative_to(outer)


__all__ = ["Constraint", "Differ", "Same", "differ", "relate_runs"]

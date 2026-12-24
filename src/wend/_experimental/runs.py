"""Runs of one step: which may collide, and outputs only the data decides.

Prototype for two gaps the taxi demonstration found
(docs/journal/2026-12-24-runs.md, 2026-12-24-run-constraints.md). Not public API.

A pipeline runs one `Step` many times. Each parameter of the step is then one
of three things, and `Runs` says which:

- *key*: what tells one run from another. Two runs differ in at least one;
- *open*: decided inside a run, by the data, any number of times;
- *shared*, all the others: one value across every run (the data root).

From that one declaration:

- `Runs.crossings` says what two different runs may do to each other's paths,
  without listing any run (`relate_runs`);
- `between` says the same of a run of one step and a run of another, over the
  pairs of runs that meet given constraints (`Same`, `Differ`);
- `kinds` relates several steps, every run of one to every run of another, as
  one `EffectGraph` whose steps stand for all their runs;
- `Runs.enter` runs one of them, checking what is bound on entry and each open
  output as it is written.

``relate_runs`` assumes values of builtin types (``builtin_values=True``).
"""

from __future__ import annotations

import copy
import dataclasses
import itertools
import os
import re
from collections import deque
from collections.abc import Generator, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from wend import _languages as L
from wend._expr import REL, Field, P, PathExpr, Seg, _coerce, _make_env
from wend._kinds import Checked, Confirmed
from wend._params import Param
from wend._relate import (
    _HOWS,
    Certainty,
    Example,
    How,
    Relation,
    _tokens,
    relate,
)
from wend.conditions import Absent, Step
from wend.effects import Dependency, EffectGraph, Hazard
from wend.errors import MissingBindingError
from wend.lineage import Ledger, tags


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
    """Each of these names has one value in both runs."""


class Differ(_Names):
    """At least one of these names `differ`\\ s between the two runs."""

    def __init__(self, *names: str) -> None:
        super().__init__(*names)
        if not names:
            raise ValueError("Differ() of no names holds of no two runs")


Constraint = Same | Differ


def relate_runs(
    a: Any, b: Any, *constraints: Constraint, thorough: bool = False
) -> Relation:
    """How ``a``'s path in one run relates to ``b``'s in another, over every
    pair of runs that meets all the ``constraints``.

    A name no constraint mentions is bound by each run for itself, so with no
    constraint this is ``relate(a, b, shared=False)``, which also compares a
    run with itself. `Same` ties names, and `Differ` rules out runs alike in
    all of its names::

        relate_runs(out, out, Same("root"), Differ("year", "month"))

    ``"never"`` is a proof for builtin values, ``"sometimes"`` comes with
    bindings of two such runs, rendered; anything else is ``"unknown"``.
    """
    a, b = _coerce(a, at_head=True), _coerce(b, at_head=True)
    shared, apart = _parted(constraints)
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
        sides: tuple[tuple[How, PathExpr, PathExpr], ...]
        sides = (("inside", a, b), ("contains", b, a))
        for how, x, y in sides:
            above = _ancestor(x, y, shared)
            if above is not None and out[how] != "never":
                if any(map(_Keys(above, y, shared).settle, apart)):
                    out[how] = "never"
        for how in _HOWS:
            if out[how] == "never":
                examples.pop(how, None)
                continue
            ex = _witness(a, b, how, shared, apart, examples.get(how), proof)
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


def _ancestor(x: PathExpr, y: PathExpr, shared: frozenset[str]) -> PathExpr | None:
    """The one directory above ``x`` that ``y`` can be, where both start in
    one place and hold one segment for each part."""
    head = PathExpr(x.head)
    if x.head != y.head or not head.param_names <= shared:
        return None
    if not all(isinstance(p, Seg) for p in (*x.parts, *y.parts)):
        return None
    if len(x.parts) <= len(y.parts):
        return None
    return PathExpr(x.head, x.parts[: len(y.parts)])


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
_INT_SPEC = re.compile(r"(0\d+)?d?")
_INT = L.concat(
    L.union(L.text(""), L.text("-")), L.plus(L.word([L.chars("0123456789")]))
)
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
    if p.type is int and f.conversion is None and _INT_SPEC.fullmatch(shape[2]):
        return True  # int(text) is the value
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
    if p.type is int and f.conversion is None:
        if shape == ("plain",):
            return L.union(_INT, _BOOLS)
        if _INT_SPEC.fullmatch(shape[2]):
            return _INT
    return _ANY


Use = tuple[str, int]  # the side, and the field's place in the segment


class _Keys:
    """What one path rendered by both ``a`` and ``b`` says of their fields.

    Segments that hold the same place in both paths render one text. Within
    such a pair, a field of one name and shape on each side renders one text
    too, if on every text both segments render the two fields cover the same
    characters. What is settled so cancels elsewhere, as a shared name does.
    """

    def __init__(self, a: PathExpr, b: PathExpr, shared: frozenset[str]) -> None:
        self.shared = shared
        self.params = (a.params, b.params)
        self.pairs = _aligned(a, b, shared)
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
            for i, j, shape in _matching(s, t):
                f, g = s[i], t[j]
                if (f.source.name, shape) in self.settled:
                    continue
                if _apart_word(both, ("a", i), ("b", j)) is None:
                    self.settled.add((f.source.name, shape))
                    if f.source == g.source and _reads_back(f):
                        self.read.add(f.source.name)
        return len(self.settled) > before

    def ambiguous(self) -> Iterator[tuple[dict[str, str], dict[str, str]]]:
        """Texts of the fields of each side, on a segment both sides render
        with a field covering different characters."""
        for x, y in self.pairs:
            s, t = self.rest(x, y)
            both = _both(s, t)
            for i, j, _ in _matching(s, t):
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


def _aligned(a: PathExpr, b: PathExpr, shared: frozenset[str]) -> list[tuple[Seg, Seg]]:
    """Pairs of segments that render the same place of one path. A segment
    renders exactly one, so they pair from the end as far as both sides hold
    segments; and from the start, after a head both runs share."""
    out: dict[tuple[int, int], tuple[Seg, Seg]] = {}
    n, m = len(a.parts), len(b.parts)
    for k in range(1, min(n, m) + 1):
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


def _matching(s: list[Any], t: list[Any]) -> Iterator[tuple[int, int, Shape]]:
    for i, f in enumerate(s):
        for j, g in enumerate(t):
            shape = _shape(f)
            if shape is None or shape != _shape(g) or f.source.name != g.source.name:
                continue
            yield i, j, shape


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
_STRS = ("a", "b", "a-b", "a_b", "a.b", "aaaaaaaaaaa1", "aaaaaaaaaaa2", "1", "2")


def _pool(p: Param) -> tuple[Any, ...]:
    if p.choices is not None:
        return tuple(sorted(p.choices, key=repr))
    if p.type is bool:
        return (False, True)
    return _INTS if p.type is int else _STRS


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
    if how != "same":
        return None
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


# -- a step's runs ---------------------------------------------------------------


@dataclass(frozen=True)
class Crossing:
    """What two runs may do to each other: ``first`` and ``second`` name a
    path of each. A ``"conflict"``
    is two changes of one path; in a ``"dependency"`` the second run reads
    what the first writes; in a ``"hazard"`` the second deletes what the
    first reads."""

    kind: Literal["conflict", "dependency", "hazard"]
    first: str
    second: str
    certainty: Certainty
    example: Example | None = field(default=None, compare=False)

    def __str__(self) -> str:
        text = f"{self.kind} of {self.first} and {self.second}: {self.certainty}"
        ex = self.example
        return text if ex is None else f"{text} (e.g. {ex.a_path})"


class Runs:
    """The runs of ``step``: no two have the same ``key``, and each decides
    its ``open`` parameters for itself, once for each file it writes. Every
    other parameter is shared by all of them.

    A path that uses an open parameter is an *open output*: a run writes any
    number of files of it. A path in ``optional`` is written once or not at
    all. Both may only be created or written: what a run reads must be known
    when it starts.

    A path in ``replace`` holds, once a run ends, the files that run wrote and
    no others of its key: what an earlier run of the key left is deleted. That
    is refused unless the key can be read back from the path, since the files
    deleted could otherwise be another run's, and unless the path is never one
    of the step's others. Of other steps' files it knows nothing: `between`
    does.
    """

    def __init__(
        self,
        step: Step,
        *,
        key: Iterable[str],
        open: Iterable[str] = (),
        optional: Iterable[str] = (),
        replace: Iterable[str] = (),
    ) -> None:
        self.step = step
        self.key, self.open = frozenset(key), frozenset(open)
        self.optional, self.replace = frozenset(optional), frozenset(replace)
        for what, names in (("key", self.key), ("open", self.open)):
            if unknown := names - step.param_names:
                raise ValueError(f"{what}: {step} has no parameter {sorted(unknown)}")
        if both := self.key & self.open:
            raise ValueError(f"both key and open: {sorted(both)}")
        if unknown := self.optional - step.paths.keys():
            raise ValueError(f"optional: {step} has no path {sorted(unknown)}")
        self.shared = step.param_names - self.key - self.open
        self.outputs = {
            k: e
            for k, e in step.paths.items()
            if e.param_names & self.open or k in self.optional
        }
        for k, e in self.outputs.items():
            d = e.declares
            if not d.verbs or d.verbs - {"create", "write"} or "exists" in d.requires:
                raise ValueError(
                    f"{k} is open or optional, so it may only be created or written"
                )
        if unknown := self.replace - self.outputs.keys():
            raise ValueError(f"replace: not open or optional: {sorted(unknown)}")
        for k in sorted(self.replace):
            e = self.outputs[k]
            r = relate_runs(e, e, *self._apart())
            if r.same != "never":
                raise ValueError(
                    f"cannot replace {k}: {e.pattern} may name a file of a run with"
                    f" another key{''.join(f', as {ex.a_path}' for ex in r.examples[:1])}"
                )
            for other, o in step.paths.items():
                # Any run's, this one's included: only what all runs share is tied.
                if other != k and relate_runs(e, o, Same(*self.shared)).same != "never":
                    raise ValueError(
                        f"cannot replace {k}: {e.pattern} may name the step's {other}"
                    )

    def __repr__(self) -> str:
        return f"Runs({self.step}, key={sorted(self.key)}, open={sorted(self.open)})"

    def _apart(self) -> tuple[Constraint, ...]:
        """What holds of any two different runs."""
        if not self.key:
            raise ValueError(f"{self} has no key: nothing tells its runs apart")
        return Same(*self.shared), Differ(*self.key)

    def crossings(self, **options: Any) -> list[Crossing]:
        """What two runs with different keys may do to each other's declared
        paths. Empty: no run changes a path another run declares, for any keys
        of builtin values, so they may run at once or in any order. Otherwise
        the caller must keep the runs apart, or in order."""
        return _crossings(self, self, self._apart(), **options)

    def _defaults(self, env: Mapping[str, Any]) -> dict[str, Any]:
        """The default of each name ``env`` leaves out and the run must know."""
        out: dict[str, Any] = {}
        for e in self.step.paths.values():
            for n, p in e.params.items():
                if n in env or n in self.open or not p.has_default:
                    continue
                if n in out and differ(out[n], p.default):
                    raise ValueError(
                        f"{n!r} has two defaults, {out[n]!r} and {p.default!r}: bind it"
                    )
                out[n] = p.default
        return out

    @contextmanager
    def enter(
        self, mapping: Any = None, /, *, ledger: Ledger | None = None, **kw: Any
    ) -> Generator[Run]:
        """One run, with every parameter bound but the open ones.

        Entering checks the preconditions of every path without an open
        parameter. In the body, ``run.outputs[name](**open)`` writes one file
        of an open output. Leaving without an exception checks the
        postconditions of the other paths, deletes what earlier runs left of
        the outputs in ``replace``, then records what the run did in
        ``ledger``. Of any other output it says nothing of a file the body did
        not write through ``run.outputs``: see `Output.unlisted`.
        """
        env = _make_env(mapping, kw)
        if early := self.open & env.keys():
            raise ValueError(f"{sorted(early)} are open: bind them in the run")
        # Defaults are values of this run too: left out, a key would stay free
        # in its outputs, which would then name every run's files.
        env = {**self._defaults(env), **env}
        outputs = {}
        for k, e in self.outputs.items():
            bound = e.bind(env)
            if missing := set(bound.param_names - self.open):
                raise MissingBindingError(missing)
            outputs[k] = Output(k, bound, self.open)
        closed = {k: e for k, e in self.step.paths.items() if k not in outputs}
        run = Run({k: e.checked(env) for k, e in closed.items()}, outputs)
        try:
            yield run
        finally:
            for o in outputs.values():
                o._over = True
        run.confirmed = {k: e.confirmed(env) for k, e in closed.items()}
        for k in sorted(self.replace):
            outputs[k]._clear()
        if ledger is not None:
            self._record(ledger, run, env)

    def _record(self, ledger: Ledger, run: Run, env: Mapping[str, Any]) -> None:
        paths = self.step.paths
        reads = [
            run.checked[e.name].path for e in self.step.effects() if "read" in e.verbs
        ]
        for e in self.step.effects():
            if not e.verbs & {"create", "write", "delete"}:
                continue
            if e.name in run.outputs:
                o = run.outputs[e.name]
                made = [(w.evidence.path, w.bindings) for w in o.written]
                made += [(c.path, {}) for c in o.cleared]
            else:
                made = [(run.checked[e.name].path, {})]
            used = {k: v for k, v in env.items() if k in paths[e.name].param_names}
            for path, extra in made:
                ledger.record(
                    path,
                    reads,
                    operation=repr(self.step),
                    bindings={**used, **extra},
                    tags=tags(e.expr),
                )


def between(
    x: Runs, y: Runs, *constraints: Constraint, **options: Any
) -> list[Crossing]:
    """What a run of ``x`` and a run of ``y`` may do to each other's declared
    paths, over the pairs that meet ``constraints``. The parameters both share
    are tied already.

    Empty under ``Differ("day")`` means that runs of different days never
    touch: a run of ``y`` has to wait only for the runs of ``x`` of its day."""
    tied = Same(*(x.shared & y.shared))
    return _crossings(x, y, (tied, *constraints), **options)


def _crossings(
    x: Runs, y: Runs, constraints: tuple[Constraint, ...], **options: Any
) -> list[Crossing]:
    graph = _TwoRuns(x.step, y.step, constraints, **options)
    out: dict[Any, Crossing] = {}
    for link in graph.links(*graph.steps):
        if isinstance(link, Dependency):
            kind, p, q = "dependency", link.producer, link.consumer
        elif isinstance(link, Hazard):
            kind, p, q = "hazard", link.reader, link.deleter
        else:
            kind, p, q = "conflict", link.first, link.second
        names: tuple[Any, ...] = (p.name, q.name)
        if x is not y:
            names = (str(p), str(q))
        elif kind == "conflict":
            names = tuple(sorted(names))
        # Of one step's runs each link shows twice: either may be the first.
        key = (kind, getattr(link, "via", ""), names)
        found = Crossing(kind, p.name, q.name, link.certainty, link.example())
        out.setdefault(key, found)
    return list(out.values())


class _TwoRuns(EffectGraph):
    """A run of ``x`` and a run of ``y``, which meet ``constraints``, as the
    graph of two steps: the second with the names not tied renamed. A path
    of one is related to a path of the other by `relate_runs`, so every rule
    of `EffectGraph` holds of what is left once the keys are read."""

    def __init__(
        self, x: Step, y: Step, constraints: tuple[Constraint, ...], **options: Any
    ) -> None:
        tied, _ = _parted(constraints)
        names = _fresh(x.param_names | y.param_names, y.param_names - tied)
        # (rebuilt, so that no path object is on both sides)
        first = Step({k: copy.copy(e) for k, e in x.paths.items()})
        other = Step({k: _renamed(copy.copy(e), names) for k, e in y.paths.items()})
        self._constraints = constraints
        self._side = {
            id(s.paths[k]): (i, e)
            for i, (s, of) in enumerate(((first, x), (other, y)))
            for k, e in of.paths.items()
        }
        self._crossed: dict[tuple[int, int], Any] = {}
        steps = {"one run": first, "another": other}
        super().__init__(steps, builtin_values=True, **options)

    def _analysis(self, a: Any, b: Any) -> Any:
        x, y = self._side.get(id(a)), self._side.get(id(b))
        if x is None or y is None or x[0] == y[0]:
            return super()._analysis(a, b)
        at = (id(a), id(b))
        if at not in self._crossed:
            self._crossed[at] = _Answered(
                relate_runs(x[1], y[1], *self._constraints, thorough=self.thorough)
            )
        return self._crossed[at]


@dataclass(frozen=True)
class _Answered:
    """A `Relation` where `EffectGraph` asks an analysis."""

    relation: Relation

    def __call__(self, how: How) -> Certainty:
        return self.relation[how]

    def example(self, how: How) -> Example | None:
        return next((ex for ex in self.relation.examples if ex.how == how), None)


def _renamed_step(step: Step, names: Mapping[str, str]) -> Step:
    return Step({k: _renamed(e, names) for k, e in step.paths.items()})


def kinds(steps: Mapping[str, Runs], **options: Any) -> EffectGraph:
    """Every run of each step against every run of each other: an
    `EffectGraph` with one step for all the runs of each, whose key and open
    parameters are its own (named ``name@step``). Where it puts one step after
    another, every run of the one follows every run of the other. What the
    runs of one step do to each other is `Runs.crossings`."""
    roles: dict[str, bool] = {}
    out = {}
    for name, runs in steps.items():
        for n in runs.step.param_names:
            if roles.setdefault(n, n in runs.shared) != (n in runs.shared):
                raise ValueError(f"{n!r} is shared by some steps' runs and not others'")
        own = {n: f"{n}@{name}" for n in runs.key | runs.open}
        out[name] = _renamed_step(runs.step, own)
    return EffectGraph(out, **options)


# -- one run ---------------------------------------------------------------------


@dataclass(frozen=True)
class Written:
    """One file of an open output: what the body bound, and the evidence that
    the output's postconditions held when it was written."""

    bindings: dict[str, Any]
    evidence: Confirmed


class Output:
    """One open or optional output within one run. ``written`` lists the files
    made through it, each confirmed as it was made, and ``cleared`` those an
    earlier run left and this one deleted, each found absent after."""

    def __init__(self, name: str, expr: PathExpr, open: frozenset[str]) -> None:
        self.name, self.expr, self.open = name, expr, open
        self.written: list[Written] = []
        self.cleared: list[Confirmed] = []
        self._taken: set[Path] = set()
        self._over = False

    @contextmanager
    def __call__(self, mapping: Any = None, /, **kw: Any) -> Generator[Path]:
        """Write one file: check the output's preconditions of it, give its
        path, then check its postconditions. A run writes a path once."""
        if self._over:
            raise RuntimeError(f"{self.name}: the run is over")
        env = _make_env(mapping, kw)
        used = {n: v for n, v in env.items() if n in self.expr.param_names}
        path = self.expr.resolve(used)
        if path in self._taken:
            raise FileExistsError(f"{self.name}: this run already writes {path}")
        self._taken.add(path)
        try:
            self.expr.check(used)
            yield path
            evidence = self.expr.confirmed(used)
        except BaseException:
            self._taken.discard(path)
            raise
        self.written.append(Written(used, evidence))

    def unlisted(self) -> list[Path]:
        """Files on disk now that this output names and this run did not
        write through it: left by an earlier run of the same key, or written
        past it. Nothing else reports them."""
        mine = {w.evidence.path for w in self.written}
        if self.expr.param_names:
            found = [Path(m.path) for m in self.expr.glob()]
        else:
            found = [p for p in [self.expr.resolve()] if os.path.lexists(p)]
        return sorted(p for p in found if p not in mine)

    def _clear(self) -> None:
        if free := self.expr.param_names - self.open:
            raise RuntimeError(f"{self.name}: {sorted(free)} not bound, so not cleared")
        for p in self.unlisted():
            p.unlink()
            self.cleared.append(P(p).ensures(Absent).confirmed())


@dataclass
class Run:
    """One run. ``checked`` holds the evidence of entry, ``outputs`` the open
    outputs, and ``confirmed`` the evidence of exit: None until then."""

    checked: dict[str, Checked]
    outputs: dict[str, Output]
    confirmed: dict[str, Confirmed] | None = None

    def __getitem__(self, name: str) -> Path:
        return self.checked[name].path


__all__ = [
    "Crossing",
    "Differ",
    "Output",
    "Run",
    "Runs",
    "Same",
    "Written",
    "between",
    "differ",
    "kinds",
    "relate_runs",
]

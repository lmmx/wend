"""An exact decision procedure for ``relate(a, b)`` on a fragment, behind
``relate(..., thorough=True)``.

It shares nothing with ``wend._relate`` or ``wend._overlap``: it reads an
expression's structure and mirrors the interpreter (``wend._expr``'s
``_render_expr`` and the value checks it calls), which is the reference
semantics. Each expression denotes the set of paths it renders over all
bindings, kept as a nondeterministic finite automaton over a path's parts:

    an anchor token, then each segment's characters followed by "/"

so ``/a/b`` is ``S a / b /`` and ``.`` is ``R``. Under independent bindings
the two sides' sets are independent, so ``same`` is possible exactly where the
automata intersect, ``inside`` where ``a``'s meets ``b``'s followed by one
segment or more, and ``always`` where every pair relates.

Every edge also records which parameter emitted its character, including
the characters an operation consumes and drops (``with_suffix`` drops the old
suffix). So every relation the oracle finds possible comes with bindings
(`Answer.examples`), which wend renders to confirm it.

The fragment, with ``builtin_values=False``:

- **Names used twice.** Rendering is a function of structure (SEMANTICS
  §15.3, 1): two uses of a name render one text where they render it the
  same way, its *shape* (as a path or segment, or formatted with one
  conversion and spec). That set is not regular in general (``{p}/{p}``), so
  `language` refuses it; `relate_independent` reads the uses apart and then
  holds them to each text a use can take, and says ``"undecided"`` where
  that does not settle it.
- **Values are any objects.** A value's ``__format__`` may return any text,
  and an object may compare equal to a choice, so neither a spec nor
  ``choices`` narrows a field's text beyond what rendering enforces: no
  separator, no NUL, and a spec's facts (dot-free, non-empty). A declared
  ``type`` of ``bool`` admits two values, formatted exactly; another type may
  be subclassed, so it narrows nothing.
- **Operations.** ``parent``, ``with_name``, ``with_suffix``, ``with_stem``,
  ``relative_to`` and ``join``, as pathlib 3.14 defines them.
"""

from __future__ import annotations

import itertools
import os
from collections import deque
from collections.abc import Generator, Iterable
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from wend._expr import (
    REL,
    Const,
    Deferred,
    Field,
    HeadParam,
    PathExpr,
    Root,
    Seg,
    Text,
    _new,
    _Rel,
    format_field,
)
from wend._params import Kind, Param


class Unsupported(Exception):
    """The expression is outside the fragment the oracle decides."""


class Exhausted(Unsupported):
    """The work exceeded the budget `budget` set."""


_left: ContextVar[list[int] | None] = ContextVar("_left", default=None)
# A second count, for reading uses together (`_together`): drawn from apart,
# so that reading them never leaves less for what the oracle did without.
# One for each relation (same, inside, contains), which the cases decided
# again for it (`_substitute`, `relate_shared`) share: a relation that reads
# a large automaton in vain then leaves the others theirs.
_aside: ContextVar[dict[str, int] | None] = ContextVar("_aside", default=None)
ASIDE = 2_000_000  # the second count of each relation, wherever the first is kept


@contextmanager
def budget(steps: int | None) -> Generator[None]:
    """Bound the work of the oracle within: past ``steps`` steps (a state
    made, an edge built or followed), it raises `Exhausted`. A count, not a
    time, so what is decided within it is a function of the expressions.

    A handler that catches ``Exception`` must not enclose work that spends,
    or it would read an exhausted budget as its own failure."""
    token = _left.set(None if steps is None else [steps])
    aside = _aside.set(None if steps is None else {})
    try:
        yield
    finally:
        _left.reset(token)
        _aside.reset(aside)


def _spend(n: int) -> None:
    left = _left.get()
    if left is not None:
        left[0] -= n
        if left[0] < 0:
            raise Exhausted("the work exceeded its budget")


# -- labels --------------------------------------------------------------------


@dataclass(frozen=True)
class Chars:
    """A set of characters: ``chars`` itself, or all but ``chars``."""

    chars: frozenset[str]
    co: bool = False

    def __and__(self, o: Chars) -> Chars:
        if not self.co and not o.co:
            return Chars(self.chars & o.chars)
        if self.co and o.co:
            return Chars(self.chars | o.chars, True)
        pos, neg = (self, o) if not self.co else (o, self)
        return Chars(pos.chars - neg.chars)

    def __bool__(self) -> bool:
        return self.co or bool(self.chars)

    def pick(self) -> str:
        if not self.co:
            return min(self.chars)
        for c in "axbyc0123456789-_":
            if c not in self.chars:
                return c
        return next(chr(i) for i in itertools.count(0x100) if chr(i) not in self.chars)


def chars(s: str) -> Chars:
    return Chars(frozenset(s))


def but(s: str) -> Chars:
    return Chars(frozenset(s), True)


@dataclass(frozen=True)
class Tok:
    """An anchor: relative ``R``, ``/`` as ``S``, ``//`` as ``D``."""

    name: str


ANCHORS = {"": Tok("R"), "/": Tok("S"), "//": Tok("D")}
ANCHOR_TEXT = {"R": "", "S": "/", "D": "//"}
SEP = chars("/")
SEGCHAR = but("/\x00")  # a character a segment may hold
DOT = chars(".")
NONDOT = but("/\x00.")

Label = Chars | Tok


def meet(x: Label, y: Label) -> Label | None:
    if isinstance(x, Tok) or isinstance(y, Tok):
        return x if x == y else None
    z = x & y
    return z if z else None


def pick(lab: Label) -> str:
    return ANCHOR_TEXT[lab.name] if isinstance(lab, Tok) else lab.pick()


# -- automata ------------------------------------------------------------------

# An effect says a parameter (by key) emitted a character: the edge's own,
# when its label is None, or one of its label, for an edge whose character
# the path does not keep. ("value", v) records a value chosen outright.
Effect = tuple[Any, Any]
Edge = tuple[Label | None, int, tuple[Effect, ...]]


@dataclass
class NFA:
    """States 0..n-1; ``edges[s]`` holds (label or None, target, effects)."""

    edges: list[list[Edge]] = field(default_factory=list)
    start: int = 0
    finals: set[int] = field(default_factory=set)

    def new(self) -> int:
        _spend(1)
        self.edges.append([])
        return len(self.edges) - 1

    def add(
        self, s: int, label: Label | None, t: int, fx: tuple[Effect, ...] = ()
    ) -> None:
        self.edges[s].append((label, t, fx))

    def embed(self, other: NFA) -> tuple[int, set[int]]:
        """Copy ``other`` in; its start and finals here."""
        off = len(self.edges)
        _spend(len(other.edges))
        for es in other.edges:
            self.edges.append([(lab, t + off, fx) for lab, t, fx in es])
        return other.start + off, {f + off for f in other.finals}

    def closure(self, states: Iterable[int]) -> set[int]:
        seen = set(states)
        todo = list(seen)
        while todo:
            s = todo.pop()
            for lab, t, _ in self.edges[s]:
                if lab is None and t not in seen:
                    seen.add(t)
                    todo.append(t)
        return seen


def compact(n: NFA) -> NFA:
    """``n`` without epsilon edges that record nothing, and without states
    that are unreachable or reach no final state. The language and every
    accepted word's effects are unchanged."""

    def quiet_closure(s: int) -> list[int]:
        seen, todo = {s}, [s]
        while todo:
            x = todo.pop()
            _spend(1)
            for lab, t, fx in n.edges[x]:
                if lab is None and not fx and t not in seen:
                    seen.add(t)
                    todo.append(t)
        return sorted(seen)

    _spend(len(n.edges))
    edges: list[list[Edge]] = []
    finals = set()
    for s in range(len(n.edges)):
        out: dict[tuple[Any, int, Any], Edge] = {}
        for x in quiet_closure(s):
            if x in n.finals:
                finals.add(s)
            for lab, t, fx in n.edges[x]:
                if lab is None and not fx:
                    continue
                out[(lab, t, fx)] = (lab, t, fx)
        edges.append(list(out.values()))
    # trim
    reach, todo = {n.start}, [n.start]
    while todo:
        x = todo.pop()
        for _, t, _ in edges[x]:
            if t not in reach:
                reach.add(t)
                todo.append(t)
    back: dict[int, list[int]] = {}
    for x in reach:
        for _, t, _ in edges[x]:
            back.setdefault(t, []).append(x)
    live = {f for f in finals if f in reach}
    todo = list(live)
    while todo:
        t = todo.pop()
        for x in back.get(t, []):
            if x not in live:
                live.add(x)
                todo.append(x)
    keep = sorted(live | {n.start})
    index = {x: i for i, x in enumerate(keep)}
    out_n = NFA(start=index[n.start], finals={index[f] for f in finals if f in index})
    for x in keep:
        out_n.edges.append(
            [(lab, index[t], fx) for lab, t, fx in edges[x] if t in index]
        )
    return out_n


def _trim(n: NFA) -> NFA:
    """``n`` without states that are unreachable or reach no final state,
    its epsilon edges kept: linear, where `compact` is not."""
    _spend(len(n.edges))
    reach, todo = {n.start}, [n.start]
    back: dict[int, list[int]] = {}
    while todo:
        x = todo.pop()
        for _, t, _ in n.edges[x]:
            back.setdefault(t, []).append(x)
            if t not in reach:
                reach.add(t)
                todo.append(t)
    live = {f for f in n.finals if f in reach}
    todo = list(live)
    while todo:
        t = todo.pop()
        for x in back.get(t, []):
            if x not in live:
                live.add(x)
                todo.append(x)
    keep = sorted(live | {n.start})
    index = {x: i for i, x in enumerate(keep)}
    out = NFA(start=index[n.start], finals={index[f] for f in n.finals if f in index})
    for x in keep:
        out.edges.append(
            [(lab, index[t], fx) for lab, t, fx in n.edges[x] if t in index]
        )
    return out


def word(labels: Iterable[Label]) -> NFA:
    n = NFA()
    s = n.new()
    n.start = s
    for lab in labels:
        t = n.new()
        n.add(s, lab, t)
        s = t
    n.finals = {s}
    return n


def text(s: str) -> NFA:
    return word(chars(c) for c in s)


def empty() -> NFA:
    n = NFA()
    n.start = n.new()
    return n


def union(*ns: NFA) -> NFA:
    out = NFA()
    out.start = out.new()
    for n in ns:
        s, fs = out.embed(n)
        out.add(out.start, None, s)
        out.finals |= fs
    return out


def concat(*ns: NFA) -> NFA:
    out = NFA()
    out.start = out.new()
    ends = {out.start}
    for n in ns:
        s, fs = out.embed(n)
        for e in ends:
            out.add(e, None, s)
        ends = fs
    out.finals = set(ends)
    return out


def star(n: NFA) -> NFA:
    out = NFA()
    out.start = out.new()
    s, fs = out.embed(n)
    out.add(out.start, None, s)
    for f in fs:
        out.add(f, None, out.start)
    out.finals = {out.start}
    return out


def plus(n: NFA) -> NFA:
    return concat(n, star(n))


def tag(n: NFA, key: Any) -> NFA:
    """``n`` with every character it reads emitted by ``key``."""
    out = NFA(start=n.start, finals=set(n.finals))
    for es in n.edges:
        out.edges.append(
            [(lab, t, fx if lab is None else (*fx, (key, None))) for lab, t, fx in es]
        )
    return out


def hidden(fx: tuple[Effect, ...], lab: Label) -> tuple[Effect, ...]:
    """Effects of an edge whose character ``lab`` the path drops."""
    return tuple((k, lab) if v is None else (k, v) for k, v in fx)


def product(a: NFA, b: NFA, index: dict[tuple[int, int], int] | None = None) -> NFA:
    """The intersection of two automata, built over reachable pairs; with
    ``index``, filled with each pair's state."""
    out = NFA()
    if index is None:
        index = {}
    todo: deque[tuple[int, int]] = deque()

    def state(p: int, q: int) -> int:
        if (p, q) not in index:
            index[(p, q)] = out.new()
            todo.append((p, q))
        return index[(p, q)]

    out.start = state(a.start, b.start)
    while todo:
        p, q = todo.popleft()
        s = index[(p, q)]
        if p in a.finals and q in b.finals:
            out.finals.add(s)
        for lab, t, fx in a.edges[p]:
            if lab is None:
                out.add(s, None, state(t, q), fx)
        for lab, t, fx in b.edges[q]:
            if lab is None:
                out.add(s, None, state(p, t), fx)
        _spend(len(a.edges[p]) * len(b.edges[q]))
        for la, ta, fa in a.edges[p]:
            if la is None:
                continue
            for lb, tb, fb in b.edges[q]:
                if lb is None:
                    continue
                m = meet(la, lb)
                if m is not None:
                    out.add(s, m, state(ta, tb), fa + fb)
    return out


def path(n: NFA) -> list[tuple[Label | None, tuple[Effect, ...]]] | None:
    """The edges of a shortest accepted word, or None if ``n`` accepts none."""
    prev: dict[int, tuple[int, Label | None, tuple[Effect, ...]] | None] = {
        n.start: None
    }
    todo = deque([n.start])
    while todo:
        s = todo.popleft()
        if s in n.finals:
            out = []
            step = prev[s]
            while step is not None:
                p, lab, fx = step
                out.append((lab, fx))
                s, step = p, prev[p]
            return out[::-1]
        for lab, t, fx in n.edges[s]:
            if t not in prev:
                prev[t] = (s, lab, fx)
                todo.append(t)
    return None


def nonempty(n: NFA) -> bool:
    return path(n) is not None


def accepts(n: NFA, labels: list[Label]) -> bool:
    cur = n.closure({n.start})
    for x in labels:
        nxt = set()
        for s in cur:
            for lab, t, _ in n.edges[s]:
                if lab is not None and meet(lab, x) is not None:
                    nxt.add(t)
        cur = n.closure(nxt)
    return bool(cur & n.finals)


# -- a segment rewritten ---------------------------------------------------------


@dataclass
class FST:
    """A transducer on the last segment: (state, input label or None, output,
    state), where output is "copy", None (the input is dropped), or an
    automaton whose text is inserted. ``sep`` keeps the segment's "/"."""

    edges: list[tuple[int, Chars | None, Any, int]]
    finals: set[int]
    sep: bool = True
    # which part of the name a character read into a state lies in: "stem",
    # "suffix", or "name" where the whole name is read as one
    parts: dict[int, str] = field(default_factory=dict)


# An effect (key, PART) marks a character of a name a deferred operation
# split, with key (SPLIT, side, base, use, part): `_count_dims` holds two
# splits of one text to one length for each part. Readers of uses skip it,
# as they skip a value.
SPLIT = "split"
PART = ("value", SPLIT)


def _last(n: NFA, fst: FST, split: Any = None) -> NFA:
    """``n`` with its last segment rewritten by ``fst``. A path with no
    segment has none to rewrite, and drops. With ``split``, each character
    the transducer reads is marked with the part of the name it lies in."""
    out = NFA()
    index: dict[tuple[Any, ...], int] = {}
    todo: deque[tuple[Any, ...]] = deque()

    def state(key: tuple[Any, ...]) -> int:
        if key not in index:
            index[key] = out.new()
            todo.append(key)
        return index[key]

    accept = out.new()
    out.finals = {accept}
    out.start = state(("pre", n.start, False))
    while todo:
        key = todo.popleft()
        s = index[key]
        if key[0] == "pre":
            _, q, boundary = key
            if boundary:
                out.add(s, None, state(("seg", q, 0)))
            for lab, t, fx in n.edges[q]:
                if lab is None:
                    out.add(s, None, state(("pre", t, boundary)), fx)
                else:
                    at = isinstance(lab, Tok) or lab == SEP
                    out.add(s, lab, state(("pre", t, at)), fx)
            continue
        _, q, f = key
        for lab, t, fx in n.edges[q]:
            if lab is None:
                out.add(s, None, state(("seg", t, f)), fx)
            elif lab == SEP and f in fst.finals and n.closure({t}) & n.finals:
                if fst.sep:
                    out.add(s, SEP, accept, fx)
                else:
                    out.add(s, None, accept, hidden(fx, SEP))
        for f0, inl, emit, f1 in fst.edges:
            if f0 != f:
                continue
            if inl is None:
                if emit is None:
                    out.add(s, None, state(("seg", q, f1)))
                else:
                    a, fins = out.embed(emit)
                    out.add(s, None, a)
                    for x in fins:
                        out.add(x, None, state(("seg", q, f1)))
                continue
            for lab, t, fx in n.edges[q]:
                if lab is None or isinstance(lab, Tok) or lab == SEP:
                    continue
                m = meet(lab, inl)
                if m is None:
                    continue
                part = fst.parts.get(f1)
                mark = (
                    () if split is None or part is None else (((*split, part), PART),)
                )
                if emit == "copy":
                    out.add(s, m, state(("seg", t, f1)), fx + mark)
                else:
                    out.add(s, None, state(("seg", t, f1)), hidden(fx, m) + mark)
    return out


def _prefixed(n: NFA, prefix: NFA, lead: Label | None) -> NFA:
    """The rest of ``n``'s words after a word of ``prefix``, which the path
    drops, with ``lead`` first: ``n``'s left quotient, keeping who emitted
    the dropped prefix."""
    out = NFA()
    index: dict[tuple[Any, ...], int] = {}
    todo: deque[tuple[Any, ...]] = deque()

    def state(key: tuple[Any, ...]) -> int:
        if key not in index:
            index[key] = out.new()
            todo.append(key)
        return index[key]

    first = out.new()
    out.start = first
    out.add(first, lead, state(("pre", n.start, prefix.start)))
    while todo:
        key = todo.popleft()
        s = index[key]
        if key[0] == "rest":
            q = key[1]
            if q in n.finals:
                out.finals.add(s)
            for lab, t, fx in n.edges[q]:
                out.add(s, lab, state(("rest", t)), fx)
            continue
        _, q, r = key
        if r in prefix.finals:
            out.add(s, None, state(("rest", q)))
        for lab, t, fx in n.edges[q]:
            if lab is None:
                out.add(s, None, state(("pre", t, r)), fx)
        for lab, t, fx in prefix.edges[r]:
            if lab is None:
                out.add(s, None, state(("pre", q, t)), fx)
        for la, ta, fa in n.edges[q]:
            if la is None:
                continue
            for lb, tb, fb in prefix.edges[r]:
                if lb is None:
                    continue
                m = meet(la, lb)
                if m is not None:
                    out.add(s, None, state(("pre", ta, tb)), hidden(fa + fb, m))
    return out


def _quiet(n: NFA) -> NFA:
    """``n`` read but not kept: its words become the empty word."""
    out = NFA(start=n.start, finals=set(n.finals))
    for es in n.edges:
        out.edges.append(
            [(None, t, fx if lab is None else hidden(fx, lab)) for lab, t, fx in es]
        )
    return out


# -- the languages of the pieces -------------------------------------------------

ANYTEXT = star(word([SEGCHAR]))  # any text a field may render: no "/", no NUL
NONEMPTY = plus(word([SEGCHAR]))
NAME_OK = union(  # a segment that is not "", "." or ".."
    concat(word([NONDOT]), ANYTEXT),
    concat(text("."), word([NONDOT]), ANYTEXT),
    concat(text(".."), NONEMPTY),
)
NOT_DOT = union(text(""), concat(word([NONDOT]), ANYTEXT), concat(text("."), NONEMPTY))
SEGMENT = concat(NONEMPTY, word([SEP]))  # any segment pathlib keeps, ".." included
CANON_SEG = concat(product(NONEMPTY, NOT_DOT), word([SEP]))  # not ".", ".." allowed
SPLICE_SEG = concat(NAME_OK, word([SEP]))
FINITE_TYPES = {bool: (False, True)}


def _value_text(p: Param, key: Any, render: Any) -> NFA:
    """Any text, emitted by ``key``: a value's ``__format__`` and
    ``__fspath__`` may return anything. A declared type narrows nothing,
    as long as it may be subclassed."""
    if p.type is not None:
        try:
            type("_Sub", (p.type,), {})
        except TypeError:
            raise Unsupported(f"type {p.type!r} cannot be subclassed") from None
    return tag(ANYTEXT, key)


def _chosen(n: NFA, key: Any, v: Any) -> NFA:
    """``n``, recording that ``key`` takes the value ``v``."""
    out = NFA()
    out.start = out.new()
    s, fs = out.embed(n)
    out.add(out.start, None, s, ((key, ("value", v)),))
    out.finals = fs
    return out


# A use's shape is how its text is derived from the value: through
# os.fspath or format(v, "") alone in a segment, a SubPath or a head
# ("fspath"); by format after a conversion with a spec in text; by the value
# itself for a type of two values. Rendering is a function of structure
# (docs/SEMANTICS.md §15.3, 1), so uses of one shape render one text, while
# a value of a type of its own may render different shapes apart.
FSPATH = ("fspath",)
FINITE = ("finite",)


@dataclass
class Side:
    """Who emits a side's characters: keys ``(side, name, shape, use)``,
    with each use of a name in a shape numbered. ``fixed`` holds a text a
    (name, shape) is held to."""

    name: str
    fixed: dict[tuple[str, Any], Any] = field(default_factory=dict)
    uses: dict[tuple[str, Any], int] = field(default_factory=dict)
    # how each use renders: "field" (alone in a segment), "text", "finite",
    # "head" or "splice"
    kinds: dict[Any, str] = field(default_factory=dict)
    # the bases whose splits are marked (`_twice`), how many operations
    # split each, and whether each reads stem and suffix
    marked: frozenset[PathExpr] = frozenset()
    splits: dict[PathExpr, int] = field(default_factory=dict)
    parted: dict[Any, bool] = field(default_factory=dict)

    def key(self, param: str, shape: Any, kind: str) -> tuple[str, str, Any, int]:
        i = self.uses.get((param, shape), 0)
        self.uses[(param, shape)] = i + 1
        k = (self.name, param, shape, i)
        self.kinds[k] = kind
        return k

    def split(
        self, base: PathExpr, parted: bool
    ) -> tuple[str, str, PathExpr, int] | None:
        """The key of a name ``base`` renders, split by an operation: one
        for each such operation on the side, where ``base`` is ``marked``;
        None elsewhere. ``parted`` where it reads the name as stem and
        suffix, not as one."""
        if base not in self.marked:
            return None
        i = self.splits.get(base, 0)
        self.splits[base] = i + 1
        k = (SPLIT, self.name, base, i)
        self.parted[k] = parted
        return k

    @property
    def repeated(self) -> bool:
        return any(n > 1 for n in self.uses.values())


def _held(lang: NFA, side: Side, param: str, shape: Any, words: NFA) -> NFA:
    """``lang``, held to ``words`` where the (name, shape) is fixed."""
    return product(lang, words) if (param, shape) in side.fixed else lang


def _field(f: Field, side: Side) -> NFA:
    src = f.source
    if f.role == "segment":
        if not isinstance(src, Param):
            raise Unsupported("segment field of a non-parameter")
        if src.type in FINITE_TYPES:
            return _finite(src, side, lambda v: format(v, ""), NAME_OK)
        lang = product(
            _value_text(src, side.key(src.name, FSPATH, "field"), None), NAME_OK
        )
        return _held(lang, side, src.name, FSPATH, _fixed_text(side, src.name, FSPATH))
    if isinstance(src, Const):
        if f.static_spec is None:
            raise Unsupported("constant with a dynamic spec")
        try:
            t = format_field(f, src.value, f.static_spec)
        except Exception:  # noqa: BLE001
            return empty()
        return text(t)
    if not isinstance(src, Param):
        raise Unsupported(f"field of {type(src).__name__}")
    if f.static_spec is None:
        raise Unsupported("dynamic spec")
    if f.conversion is not None and f.static_spec:
        raise Unsupported("a conversion with a spec formats a str")
    if f.conversion == "a":
        raise Unsupported("ascii conversion")
    spec = f.static_spec
    if src.type in FINITE_TYPES:
        return _finite(src, side, lambda v: format_field(f, v, spec), None)
    shape = ("format", f.conversion, spec)
    base = _value_text(src, side.key(src.name, shape, "text"), None)
    dot_free, non_empty = f.facts
    if dot_free:
        base = product(base, star(word([NONDOT])))
    if non_empty:
        base = product(base, NONEMPTY)
    return _held(base, side, src.name, shape, _fixed_text(side, src.name, shape))


def _fixed_text(side: Side, param: str, shape: Any) -> NFA:
    t = side.fixed.get((param, shape))
    return text(t) if isinstance(t, str) else empty()


def _finite(p: Param, side: Side, render: Any, within: NFA | None) -> NFA:
    """A field of a type of two values: each value's text, chosen outright."""
    key = side.key(p.name, FINITE, "finite")
    branches = []
    for v in FINITE_TYPES[p.type]:
        if (p.name, FINITE) in side.fixed and side.fixed[(p.name, FINITE)] is not v:
            continue
        try:
            t = render(v)
        except Exception:  # noqa: BLE001 (a value the field refuses renders nothing)
            continue
        lang = _chosen(tag(text(t), key), key, v)
        branches.append(product(lang, within) if within is not None else lang)
    return union(*branches) if branches else empty()


def _pieces(pieces: tuple[Any, ...], side: Side) -> NFA:
    return compact(
        concat(*(text(p) if isinstance(p, str) else _field(p, side) for p in pieces))
    )


def _seg(part: Seg, side: Side) -> NFA:
    if part.literal is not None:
        return concat(text(part.literal), word([SEP]))
    lang = _pieces(part.pieces, side)
    if part.needs_check:
        lang = product(lang, NAME_OK)
    elif nonempty(product(lang, union(text(""), text("."), text("..")))):
        raise Unsupported("an unchecked segment may render '', '.' or '..'")
    return concat(lang, word([SEP]))


def _path_typed(p: Param) -> bool:
    """Whether some value of ``p``'s type renders as a path: any value, if
    the type may be subclassed (a subclass may define ``__fspath__``, as a
    value of untyped ``p`` may), none if it may not and is neither a ``str``
    nor ``os.PathLike`` (``bool``): a head or SubPath takes only those."""
    if p.type is None:
        return True
    try:
        type("_Sub", (p.type,), {})
    except TypeError:
        if issubclass(p.type, (str, os.PathLike)):
            raise Unsupported(f"type {p.type!r} cannot be subclassed") from None
        return False
    return True


def _head_param(p: Param, side: Side) -> NFA:
    if not _path_typed(p):
        side.key(p.name, FSPATH, "head")
        return empty()
    anchors = ["/", "//"] if p.kind is Kind.ABSOLUTE else ["", "/", "//"]
    lang = tag(
        concat(union(*(word([ANCHORS[a]]) for a in anchors)), star(CANON_SEG)),
        side.key(p.name, FSPATH, "head"),
    )
    t = side.fixed.get((p.name, FSPATH))
    return _held(
        lang, side, p.name, FSPATH, word(encode(t)) if isinstance(t, str) else empty()
    )


def _splice(p: Param, side: Side) -> NFA:
    if not _path_typed(p):
        side.key(p.name, FSPATH, "splice")
        return empty()
    lang = tag(star(SPLICE_SEG), side.key(p.name, FSPATH, "splice"))
    t = side.fixed.get((p.name, FSPATH))
    held = empty()
    if isinstance(t, str):
        held = concat(
            *(concat(text(x), word([SEP])) for x in t.split("/") if x not in ("", "."))
        )
    return _held(lang, side, p.name, FSPATH, held)


def _with_name(n: NFA, name: NFA, split: Any = None) -> NFA:
    name = compact(product(name, product(NONEMPTY, NOT_DOT)))
    return _last(
        n,
        FST(
            [(0, None, name, 1), (1, SEGCHAR, None, 2), (2, SEGCHAR, None, 2)],
            {2},
            parts={2: "name"},
        ),
        split,
    )


# A name splits as stem·suffix where the suffix is its last dot onward and the
# stem holds a character other than a dot (pathlib 3.14's suffix and stem).
# Otherwise it is all stem: leading dots, then no dot at all.


def _with_suffix(n: NFA, suffix: str, split: Any = None) -> NFA:
    add = text(suffix)
    return _last(
        n,
        FST(
            [
                # u (holding a non-dot) is kept, ".v" dropped, the suffix added
                (0, None, None, 10),
                (10, SEGCHAR, "copy", 10),
                (10, NONDOT, "copy", 1),
                (1, SEGCHAR, "copy", 1),
                (1, DOT, None, 2),
                (2, NONDOT, None, 2),
                (2, None, add, 9),
                # no suffix: dots, then dot-free text, all kept, the suffix added
                (0, None, None, 3),
                (3, DOT, "copy", 3),
                (3, NONDOT, "copy", 4),
                (4, NONDOT, "copy", 4),
                (3, None, add, 9),
                (4, None, add, 9),
            ],
            {9},
            parts={10: "stem", 1: "stem", 2: "suffix", 3: "stem", 4: "stem"},
        ),
        split,
    )


def _with_stem(n: NFA, stem: NFA, split: Any = None) -> NFA:
    return _last(
        n,
        FST(
            [
                # with a suffix: u dropped, the stem (not empty) added, ".v" kept
                (0, None, compact(product(stem, NONEMPTY)), 1),
                (1, SEGCHAR, None, 1),
                (1, NONDOT, None, 2),
                (2, SEGCHAR, None, 2),
                (2, DOT, "copy", 3),
                (3, NONDOT, "copy", 3),
                # without one: the name dropped, the stem is the new name
                (0, None, compact(product(stem, product(NONEMPTY, NOT_DOT))), 5),
                (5, DOT, None, 5),
                (5, NONDOT, None, 6),
                (6, NONDOT, None, 6),
            ],
            {3, 5, 6},
            parts={1: "stem", 2: "stem", 3: "suffix", 5: "stem", 6: "stem"},
        ),
        split,
    )


# -- expressions -------------------------------------------------------------------


def language(e: PathExpr, side: str = "a") -> NFA:
    """Every path ``e`` renders, over all bindings, as an automaton whose
    edges record which of ``e``'s parameters emit each character. Raises
    `Unsupported` where a name is used twice in one shape: its uses render
    one text, and the set is not regular in general."""
    sd = Side(side)
    lang = _lang(e, sd)
    if sd.repeated:
        raise Unsupported("a name used twice")
    return lang


def _lang(e: PathExpr, side: Side) -> NFA:
    h = e.head
    if isinstance(h, _Rel):
        head = word([ANCHORS[""]])
    elif isinstance(h, Root):
        head = word([ANCHORS[h.anchor]])
    elif isinstance(h, HeadParam):
        head = _head_param(h.param, side)
    elif isinstance(h, Deferred):
        head = _deferred(h, side)
    else:
        raise Unsupported(f"head {h!r}")
    parts = []
    for part in e.parts:
        if isinstance(part, Seg):
            parts.append(_seg(part, side))
        else:
            parts.append(_splice(part.param, side))
    return compact(concat(head, *parts))


def _arg_text(arg: Any, side: Side) -> NFA:
    if isinstance(arg, str):
        return text(arg)
    if isinstance(arg, Text):
        return _pieces(arg.pieces, side)
    raise Unsupported(f"argument {arg!r}")


ABSOLUTE = concat(union(word([ANCHORS["/"]]), word([ANCHORS["//"]])), star(SEGMENT))
RELATIVE = concat(word([ANCHORS[""]]), star(SEGMENT))


def _deferred(h: Deferred, side: Side) -> NFA:
    return compact(_deferred_raw(h, side))


def _deferred_raw(h: Deferred, side: Side) -> NFA:
    base = _lang(h.base, side)
    if h.op == "parent":
        anchor_only = union(*(word([t]) for t in ANCHORS.values()))
        drop = FST(
            [(0, SEGCHAR, None, 1), (1, SEGCHAR, None, 1)],
            {1},
            sep=False,
            parts={1: "name"},
        )
        return union(
            product(base, anchor_only), _last(base, drop, side.split(h.base, False))
        )
    if h.op == "with_name":
        return _with_name(base, _arg_text(h.arg, side), side.split(h.base, False))
    if h.op == "with_suffix":
        if not isinstance(h.arg, str):
            raise Unsupported("dynamic suffix")
        return _with_suffix(base, h.arg, side.split(h.base, True))
    if h.op == "with_stem":
        return _with_stem(base, _arg_text(h.arg, side), side.split(h.base, True))
    if h.op == "relative_to":
        if not isinstance(h.arg, PathExpr):
            raise Unsupported("relative_to of a non-path")
        # The other path is base or one of its parents, anchors included.
        return _prefixed(base, _lang(h.arg, side), ANCHORS[""])
    if h.op == "join":
        if not isinstance(h.arg, PathExpr):
            raise Unsupported("join of a non-path")
        arg = _lang(h.arg, side)
        rel = _prefixed(product(arg, RELATIVE), word([ANCHORS[""]]), None)
        return union(concat(base, rel), concat(_quiet(base), product(arg, ABSOLUTE)))
    raise Unsupported(f"operation {h.op}")


# -- witnesses ----------------------------------------------------------------------


class _Shows:
    """A value that renders its text for each shape: through ``__fspath__``,
    and through ``__format__``, ``__str__`` and ``__repr__`` for each spec
    and conversion."""

    def __init__(self, texts: dict[Any, str]) -> None:
        self.texts = texts

    def _for(self, shape: Any) -> str:
        return self.texts.get(shape, "")

    def __format__(self, spec: str) -> str:
        return self._for(("format", None, spec))

    def __str__(self) -> str:
        return self._for(("format", "s", ""))

    def __repr__(self) -> str:
        return self._for(("format", "r", ""))

    def __fspath__(self) -> str:
        return self._for(FSPATH)


def _value(p: Param, texts: dict[Any, str]) -> Any:
    """A value of ``p`` that renders ``texts[shape]`` in each shape it is
    used in. A plain str does where only its path text is used; otherwise an
    object of its own, of ``p``'s type and equal to a choice where declared."""
    if p.type is None and p.choices is None and set(texts) <= {FSPATH}:
        return texts.get(FSPATH, "")
    bases: tuple[type, ...] = (_Shows,) if p.type is None else (_Shows, p.type)
    cls = type("_Value", bases, {})
    if p.choices is not None:
        c = min(p.choices, key=repr)  # not a set's order, which hashing sets
        cls.__hash__ = lambda self, c=c: hash(c)  # type: ignore[method-assign]
        cls.__eq__ = lambda self, o: True  # type: ignore[method-assign,assignment]
    if p.type is None:
        return cls(texts)
    try:  # a str subclass's own text is its path text
        v = p.type.__new__(cls, texts.get(FSPATH, ""))
    except Exception:  # noqa: BLE001 (a type that is not built from text)
        v = p.type.__new__(cls)
    _Shows.__init__(v, texts)
    return v


def plainly(env: dict[str, Any]) -> dict[str, Any]:
    """``env`` with each value of wend's making that renders one text in
    every shape it is used in replaced by that text, a ``str``. It renders
    the same paths wherever a ``str`` is accepted where the value was."""
    out = {}
    for k, v in env.items():
        texts = set(v.texts.values()) if isinstance(v, _Shows) else set()
        out[k] = texts.pop() if len(texts) == 1 else v
    return out


def _params(e: PathExpr) -> dict[str, Param]:
    return {p.name: p for p in e.params.values()}


@dataclass
class _Reading:
    """What a witness gives each side: a value per name, where each shape's
    uses agree, and the texts of a (name, shape)'s uses where they do not."""

    envs: dict[str, dict[str, Any]]
    conflicts: dict[str, dict[tuple[str, Any], set[Any]]]


TIED = "*"  # the group of a name tied across both sides


def _path_text(t: str) -> str:
    """A path's text as its characters spell it: anchor, then segments each
    followed by "/"; as rendered."""
    return t.rstrip("/") or ("." if not t else t)


def _bindings(
    edges: list[tuple[Label | None, tuple[Effect, ...]]],
    sides: dict[str, tuple[PathExpr, Side]],
    tied: frozenset[str] = frozenset(),
) -> _Reading:
    texts: dict[Any, list[str]] = {}
    chosen: dict[Any, Any] = {}
    for lab, fx in edges:
        for key, how in fx:
            if isinstance(how, tuple) and how and how[0] == "value":
                chosen[key] = how[1]
                continue
            shown = lab if how is None else how
            assert isinstance(shown, Chars | Tok)  # an effect's edge reads one
            texts.setdefault(key, []).append(pick(shown))
    # A name's uses are grouped by side, or across both sides where the
    # name is tied (one value on both, under shared bindings): group "*".
    seen: dict[str, dict[tuple[str, Any], set[Any]]] = {}
    for side, (_, sd) in sides.items():
        for (name, shape), count in sd.uses.items():
            group = seen.setdefault(TIED if name in tied else side, {})
            got = group.setdefault((name, shape), set())
            for use in range(count):
                key = (side, name, shape, use)
                if shape == FINITE:
                    got.add(chosen.get(key))
                    continue
                t = "".join(texts.get(key, []))
                # A path's text ends in "/" (or is empty), a segment's
                # never: both are its value's os.fspath.
                got.add(_path_text(t) if shape == FSPATH else t)
    conflicts = {
        g: {k: v for k, v in groups.items() if len(v) > 1} for g, groups in seen.items()
    }
    conflicts = {g: c for g, c in conflicts.items() if c}
    envs: dict[str, dict[str, Any]] = {}
    for side, (e, _) in sides.items():
        env: dict[str, Any] = {}
        for name, p in _params(e).items():
            g = TIED if name in tied else side
            if any(k[0] == name for k in conflicts.get(g, {})):
                continue
            per_shape = {
                shape: next(iter(v)) for (n, shape), v in seen[g].items() if n == name
            }
            env[name] = (
                per_shape[FINITE] if FINITE in per_shape else _value(p, per_shape)
            )
        envs[side] = env
    return _Reading(envs, conflicts)


# -- relations -----------------------------------------------------------------------

BELOW = plus(SEGMENT)  # one segment or more


def encode(path_text: str) -> list[Label]:
    """A rendered path's labels."""
    from pathlib import PurePosixPath

    p = PurePosixPath(path_text)
    out: list[Label] = [ANCHORS[p.anchor]]
    for seg in p.parts[1:] if p.anchor else p.parts:
        out.extend(chars(c) for c in seg)
        out.append(SEP)
    return out


def _singleton(n: NFA) -> list[Label] | None:
    """The one word ``n`` accepts, if it accepts exactly one."""
    w = path(n)
    if w is None:
        return None
    labels = [lab for lab, _ in w if lab is not None]
    if any(isinstance(x, Chars) and (x.co or len(x.chars) != 1) for x in labels):
        return None
    return None if nonempty(product(n, _not_word(labels, below=False))) else labels


ANYLABEL: list[Label] = [*ANCHORS.values(), but("")]


def _any_star() -> NFA:
    return star(union(*(word([x]) for x in ANYLABEL)))


def _not_word(w: list[Label], below: bool) -> NFA:
    """Every word but ``w`` (whose labels are single); with ``below``, also
    but ``w`` followed by one segment or more (``w`` itself included)."""
    branches = [word(w[:i]) for i in range(len(w))]
    if below:
        branches.append(word(w))
    for i, x in enumerate(w):
        others: list[Label] = [t for t in ANCHORS.values() if t != x]
        others.append(Chars(x.chars, True) if isinstance(x, Chars) else but(""))
        branches.append(
            concat(word(w[:i]), union(*(word([o]) for o in others)), _any_star())
        )
    if not below:
        branches.append(concat(word(w), plus(union(*(word([x]) for x in ANYLABEL)))))
    return union(*branches)


@dataclass(frozen=True)
class Answer:
    """Each relation: ``"never"``, ``"sometimes"`` or ``"always"``, exactly;
    ``"possible"`` where a binding shows it but whether it always holds is
    not decided; ``"undecided"`` where neither is shown."""

    same: str
    inside: str
    contains: str
    # for each relation shown to hold, bindings of each side showing it
    examples: dict[str, dict[str, dict[str, Any]]]

    def __getitem__(self, how: str) -> str:
        return getattr(self, how)


POSSIBLE = ("sometimes", "always", "possible")
HOWS = ("same", "inside", "contains")


def _shows(a: PathExpr, b: PathExpr, how: str, envs: dict[str, dict[str, Any]]) -> bool:
    from wend._relate import lexically  # how two rendered strings relate

    try:
        pa = a.render({k: v for k, v in envs["a"].items() if k in a.param_names})
        pb = b.render({k: v for k, v in envs["b"].items() if k in b.param_names})
    except Exception:  # noqa: BLE001 (a binding either side refuses)
        return False
    return lexically(pa, pb) == how


Fixed = dict[str, dict[tuple[str, Any], Any]]


def relate_independent(
    a: PathExpr, b: PathExpr, *, depth: int = 2, fixed: Fixed | None = None
) -> Answer:
    """The relation of ``a`` and ``b`` under independent bindings (`_relate`)."""
    return _relate(a, b, depth, fixed or {}, frozenset())


def _relate(
    a: PathExpr, b: PathExpr, depth: int, fixed: Fixed, tied: frozenset[str]
) -> Answer:
    """The relation of ``a`` and ``b`` under independent bindings.

    Each use of a name is read on its own, so where a name is used twice in
    one shape the language is larger than what renders, and ``"never"``
    stays exact. A witness counts only where each shape's uses of a name
    agree, which rendering confirms. Failing that, the texts a disagreeing
    (name, shape) can take are fixed one by one (``depth`` times over) and
    decided again; where those were all its texts and none shows the
    relation, it never holds. ``fixed`` holds a side's (name, shape) to a
    text, or a value for a type of two values. A ``tied`` name takes one
    value on both sides: its uses on both are grouped as one name's."""
    marked = _twice({"a": a, "b": b}, tied)
    sa = Side("a", dict(fixed.get("a", {})), marked=marked["a"])
    sb = Side("b", dict(fixed.get("b", {})), marked=marked["b"])
    la, lb = _lang(a, sa), _lang(b, sb)
    exact = not (sa.repeated or sb.repeated or tied)
    if not nonempty(la) or not nonempty(lb):
        # No binding renders both: every relation is vacuously never (§15.1).
        return Answer("never", "never", "never", {})
    sides = {"a": (a, sa), "b": (b, sb)}
    examples: dict[str, dict[str, dict[str, Any]]] = {}
    out: dict[str, str] = {}
    left: list[tuple[str, NFA, NFA, NFA, _Reading]] = []
    for how, x, y in (
        ("same", la, lb),
        ("inside", la, concat(lb, BELOW)),
        ("contains", concat(la, BELOW), lb),
    ):
        both = product(x, y)
        w = path(both)
        if w is None:
            out[how] = "never"
            continue
        reading = _bindings(w, sides, tied)
        if not reading.conflicts and _shows(a, b, how, reading.envs):
            out[how] = "sometimes"
            examples[how] = reading.envs
            continue
        left.append((how, x, y, both, reading))
    # Each relation's uses are read together before any is substituted:
    # substitution reads them together again, and would spend the second
    # count first on its own cases (`_together`).
    verdicts: dict[str, tuple[str, dict[str, dict[str, Any]] | None]] = {}
    for how, x, y, _, _ in left:
        verdicts[how] = ("undecided", None)
        if _sync_groups(sides, tied):
            verdicts[how] = _together(a, b, how, x, y, sides, tied)
    for how, _, _, both, reading in left:
        verdict, envs = verdicts[how]
        if verdict != "undecided":
            pass
        elif _counted_never(both, sides, tied):
            verdict = "never"
        elif reading.conflicts and depth > 0:
            verdict, envs = _substitute(
                a, b, how, _candidates(both, reading, sides), fixed, depth, tied
            )
        out[how] = "sometimes" if verdict == "possible" else verdict
        if envs is not None:
            examples[how] = envs
    # always: every pair relates. Decided on the languages, which are exact
    # without repeats; with them, only where some pair was shown to relate.
    sa_w, sb_w = _singleton(la), _singleton(lb)
    always = {
        "same": sa_w is not None and sb_w is not None and sa_w == sb_w,
        "inside": sb_w is not None
        and not nonempty(product(la, _not_word(sb_w, below=True))),
        "contains": sa_w is not None
        and not nonempty(product(lb, _not_word(sa_w, below=True))),
    }
    for how in HOWS:
        if out[how] == "sometimes":
            if always[how]:
                out[how] = "always"
            elif not exact:
                out[how] = "possible"
    return Answer(out["same"], out["inside"], out["contains"], examples)


def relate_shared(a: PathExpr, b: PathExpr, *, depth: int = 2) -> Answer:
    """The relation of ``a`` and ``b`` under shared bindings (SEMANTICS
    §15.1): a name of both takes one value on both sides, so its uses on both
    are tied as one name's (`_relate`).

    A name both sides give a default may also be left unbound, and each side
    then renders its own default. Each such name is decided both ways: tied,
    and with each side bound to its own default. The relation holds never
    (or always) where it does in every case, and is possible where it is in
    one."""
    pa, pb = _params(a), _params(b)
    common = sorted(pa.keys() & pb.keys())
    for n in common:
        x, y = pa[n], pb[n]
        if x.type is not y.type or x.choices != y.choices or x.kind != y.kind:
            raise Unsupported(f"{n!r} is declared differently on each side")
    split = [n for n in common if pa[n].has_default and pb[n].has_default]
    if len(split) > 3:
        raise Unsupported("more than three names with defaults on both sides")
    cases = []
    for k in range(len(split) + 1):
        for unbound in itertools.combinations(split, k):
            a_ = a.bind({n: pa[n].default for n in unbound}) if unbound else a
            b_ = b.bind({n: pb[n].default for n in unbound}) if unbound else b
            tied = frozenset(common) - set(unbound)
            r = _relate(a_, b_, depth, {}, tied)
            rest = _cancelled(a_, b_)
            if rest is not None:
                r = _refined(r, _relate(*rest, depth, {}, tied))
            cases.append(r)
    out: dict[str, str] = {}
    examples: dict[str, dict[str, dict[str, Any]]] = {}
    for how in HOWS:
        got = [r[how] for r in cases]
        shown = next((r for r in cases if r[how] in POSSIBLE), None)
        if all(g == "never" for g in got):
            out[how] = "never"
        elif all(g == "always" for g in got):
            out[how] = "always"
        elif "sometimes" in got:
            out[how] = "sometimes"
        elif shown is not None:
            out[how] = "possible"
        else:
            out[how] = "undecided"
        if shown is not None and how in shown.examples:
            env = {**shown.examples[how]["a"], **shown.examples[how]["b"]}
            examples[how] = {"a": env, "b": env}
    return Answer(out["same"], out["inside"], out["contains"], examples)


def _cancelled(a: PathExpr, b: PathExpr) -> tuple[PathExpr, PathExpr] | None:
    """What follows a head and leading parts ``a`` and ``b`` share, as two
    relative paths; None if their heads differ.

    Under shared bindings a piece equal on both sides renders one text on
    both (SEMANTICS §15.3, 1), and a path's characters are its head's then
    its parts'. In a free monoid ``uv = uw`` exactly where ``v = w``, and
    ``uv`` is ``uw`` followed by more exactly where ``v`` is ``w`` followed
    by more. So on every binding that renders both, ``a`` and ``b`` relate
    as what follows does. Every such binding renders what follows, since a
    part renders by itself, so a relation never (or always) holding there
    never (or always) holds of ``a`` and ``b``."""
    if a.head != b.head:
        return None
    k = 0
    while k < min(len(a.parts), len(b.parts)) and a.parts[k] == b.parts[k]:
        k += 1
    return _new(REL, a.parts[k:]), _new(REL, b.parts[k:])


def _refined(whole: Answer, rest: Answer) -> Answer:
    """``whole``, with what the parts after a shared prefix decide (`_cancelled`)."""
    out: dict[str, str] = {}
    for how in HOWS:
        mine, theirs = whole[how], rest[how]
        if theirs == "never" and mine in POSSIBLE:
            raise AssertionError(
                f"{how}: a rendered witness, though never after a prefix"
            )
        # "always" only where a binding was shown: one that renders both
        # may not exist, and every possible answer comes with one.
        if theirs == "never" or (theirs == "always" and mine in POSSIBLE):
            out[how] = theirs
        else:
            out[how] = mine
    examples = {how: env for how, env in whole.examples.items() if out[how] in POSSIBLE}
    return Answer(out["same"], out["inside"], out["contains"], examples)


# -- counts --------------------------------------------------------------------
#
# Uses of a name in one shape render one text, so they emit as many
# characters, and uses that each render a path's segments emit as many
# separators. A word of the intersection shows a binding only where those
# counts agree. Each disagreement is a weight on the automaton's edges, and
# where some sum of them is positive (or negative) on every accepting walk,
# no word has them all zero: the relation never holds. The walks' least
# weight is a shortest path, with -infinity where a negative cycle lies on
# one (Bellman-Ford): a Farkas certificate for the counts' integer program.


def _emitted(lab: Label | None, fx: tuple[Effect, ...]) -> list[tuple[Any, str]]:
    """(key, "chars" or "seps") for each character an edge's effects emit."""
    out = []
    for k, how in fx:
        if how == PART:
            # a character of a split name: of its part, and of the whole
            out.append((k, "chars"))
            if k[-1] != "name":
                out.append(((*k[:-1], "name"), "chars"))
            continue
        if isinstance(how, tuple) and how and how[0] == "value":
            continue
        shown = lab if how is None else how
        if isinstance(shown, Chars):
            out.append((k, "seps" if shown == SEP else "chars"))
    return out


def _count_dims(
    sides: dict[str, tuple[PathExpr, Side]], tied: frozenset[str]
) -> list[tuple[str, Any, Any]]:
    """Each count two uses of one (name, shape) must agree on: (measure,
    first use, other use). A type of two values renders each spec its own
    way, so its uses are not compared; separators are compared where every
    use renders a path's segments the same way (all heads, or all
    SubPaths)."""
    groups: dict[tuple[str, str, Any], list[Any]] = {}
    kinds: dict[Any, str] = {}
    for side, (_, sd) in sides.items():
        kinds.update(sd.kinds)
        for (name, shape), n in sd.uses.items():
            if shape == FINITE:
                continue
            g = (TIED if name in tied else side, name, shape)
            groups.setdefault(g, []).extend((side, name, shape, i) for i in range(n))
    dims = []
    for uses in groups.values():
        same_kind = len({kinds.get(u) for u in uses}) == 1
        paths = same_kind and kinds.get(uses[0]) in ("head", "splice")
        for u in uses[1:]:
            dims.append(("chars", uses[0], u))
            if paths:
                dims.append(("seps", uses[0], u))
    return dims + _split_dims(sides, tied)


SPLITTING = ("parent", "with_name", "with_suffix", "with_stem")


def _split_bases(e: PathExpr, out: list[PathExpr]) -> list[PathExpr]:
    """The base of each operation in ``e`` that splits its base's name."""
    h = e.head
    if isinstance(h, Deferred):
        if h.op in SPLITTING:
            out.append(h.base)
        _split_bases(h.base, out)
        if isinstance(h.arg, PathExpr):
            _split_bases(h.arg, out)
    return out


def _twice(
    es: dict[str, PathExpr], tied: frozenset[str]
) -> dict[str, frozenset[PathExpr]]:
    """For each side, the bases two operations split where one text is
    split twice (`_split_dims`): only their splits are worth marking, and a
    mark keeps edges apart that would otherwise merge."""
    groups: dict[tuple[str, PathExpr], list[str]] = {}
    for side, e in es.items():
        for base in _split_bases(e, []):
            g = (TIED if set(_params(base)) <= tied else side, base)
            groups.setdefault(g, []).append(side)
    out: dict[str, set[PathExpr]] = {side: set() for side in es}
    for (_, base), sides in groups.items():
        if len(sides) > 1:
            for side in sides:
                out[side].add(base)
    return {side: frozenset(v) for side, v in out.items()}


def _split_dims(
    sides: dict[str, tuple[PathExpr, Side]], tied: frozenset[str]
) -> list[tuple[str, Any, Any]]:
    """The lengths two splits of one text agree on. One base renders one
    text where it is read on one side, or on both with every name it uses
    tied (rendering is a function of structure and bindings); its name, the
    last segment, splits into stem and suffix by pathlib's rule, which the
    transducers of `_with_suffix` and `_with_stem` share and which a text
    determines (the suffix is its last dot onward, where the stem left holds
    a character other than a dot). So two splits of one base read stems of
    one length, suffixes of one length, and names of one length."""
    groups: dict[tuple[str, PathExpr], list[Any]] = {}
    parted: dict[Any, bool] = {}
    for side, (_, sd) in sides.items():
        parted.update(sd.parted)
        for base, n in sd.splits.items():
            names = set(_params(base))
            g = (TIED if names <= tied else side, base)
            groups.setdefault(g, []).extend((SPLIT, side, base, i) for i in range(n))
    dims = []
    for splits in groups.values():
        for u in splits[1:]:
            dims.append(("chars", (*splits[0], "name"), (*u, "name")))
        # stems and suffixes, among the splits that read them
        cut = [u for u in splits if parted[u]]
        for u in cut[1:]:
            for part in ("stem", "suffix"):
                dims.append(("chars", (*cut[0], part), (*u, part)))
    return dims


def _least_walk(n: NFA, w: dict[tuple[int, int], int]) -> float:
    """The least total weight of a walk from ``n``'s start to a final state,
    over ``n`` trimmed; -inf where a negative cycle lies on one. Bellman-Ford
    by a queue (SPFA): a state is relaxed only after its distance fell, and
    a state queued more often than there are states lies on a negative
    cycle."""
    dist: dict[int, float] = {n.start: 0}
    queued, times = deque([n.start]), {n.start: 1}
    waiting = {n.start}
    limit = len(n.edges)
    while queued:
        s = queued.popleft()
        _spend(1 + len(n.edges[s]))
        waiting.discard(s)
        d = dist[s]
        for i, (_, t, _) in enumerate(n.edges[s]):
            nd = d + w.get((s, i), 0)
            if nd < dist.get(t, float("inf")):
                dist[t] = nd
                if t not in waiting:
                    times[t] = times.get(t, 0) + 1
                    if times[t] > limit:
                        return float("-inf")
                    waiting.add(t)
                    queued.append(t)
    return min((dist[f] for f in n.finals if f in dist), default=float("inf"))


def _components(n: NFA) -> list[int]:
    """Each state's strongly connected component, by number (Tarjan's,
    iteratively)."""
    index: dict[int, int] = {}
    low: dict[int, int] = {}
    comp = [-1] * len(n.edges)
    stack: list[int] = []
    on: set[int] = set()
    counter = 0
    for root in range(len(n.edges)):
        if root in index:
            continue
        work = [(root, 0)]
        while work:
            v, i = work.pop()
            if i == 0:
                index[v] = low[v] = counter
                counter += 1
                stack.append(v)
                on.add(v)
            es = n.edges[v]
            while i < len(es):
                t = es[i][1]
                i += 1
                if t not in index:
                    work.append((v, i))
                    work.append((t, 0))
                    break
                if t in on:
                    low[v] = min(low[v], index[t])
            else:
                if low[v] == index[v]:
                    c = v
                    while True:
                        x = stack.pop()
                        on.discard(x)
                        comp[x] = c
                        if x == v:
                            break
                if work:
                    u = work[-1][0]
                    low[u] = min(low[u], low[v])
    return comp


def _cycles_below(comp: list[int], w: dict[tuple[int, int], int], n: NFA) -> bool:
    """Whether some cycle of ``n`` (trimmed) surely weighs less than zero: a
    component whose internal edges weigh at most zero, one of them less. Any
    edge inside a component lies on a cycle within it."""
    signs: dict[int, set[int]] = {}
    for (s, i), x in w.items():
        if x and comp[s] == comp[n.edges[s][i][1]]:
            signs.setdefault(comp[s], set()).add(1 if x > 0 else -1)
    return any(v == {-1} for v in signs.values())


def _counted_never(
    both: NFA,
    sides: dict[str, tuple[PathExpr, Side]],
    tied: frozenset[str],
    limit: int = 2_000_000,
) -> bool:
    """Whether the counts of `_count_dims` rule out every word of ``both``."""
    dims = _count_dims(sides, tied)
    if not dims:
        return False
    n = compact(both)
    if not n.finals:
        return True
    size = len(n.edges) * max(1, sum(len(es) for es in n.edges))
    if size > limit:
        return False
    index = {d: i for i, d in enumerate(dims)}
    by_use: dict[tuple[str, Any], list[tuple[int, int]]] = {}
    for i, (measure, u0, u) in enumerate(dims):
        by_use.setdefault((measure, u0), []).append((i, 1))
        by_use.setdefault((measure, u), []).append((i, -1))
    vec: dict[tuple[int, int], list[int]] = {}
    for s, es in enumerate(n.edges):
        for j, (lab, _, fx) in enumerate(es):
            v = [0] * len(dims)
            for k, measure in _emitted(lab, fx):
                for i, sign in by_use.get((measure, k), ()):
                    v[i] += sign
            if any(v):
                vec[(s, j)] = v
    if not vec:
        return False
    m = len(index)
    comp = _components(n)

    def signs(k: int) -> list[tuple[int, ...]]:
        """Every combination of the first ``k`` counts with weights -1, 0 or
        1, one of each pair of opposites (the other is tried below)."""
        return [
            (*y, *(0,) * (m - k))
            for y in itertools.product((-1, 0, 1), repeat=k)
            if any(y) and next(c for c in y if c) > 0
        ]

    if m <= 4:
        ys = signs(m)
    else:
        # the uses' counts alone, as without the splits, then each count
        # and each measure's sum
        uses = sum(1 for d in dims if d[1][0] != SPLIT)
        ys = signs(uses) if uses <= 4 else []
        ys += [tuple(int(i == j) for j in range(m)) for i in range(m)]
        for measure in ("chars", "seps"):
            ys.append(tuple(int(d[0] == measure) for d in dims))
    for y in ys:
        w = {e: sum(a * b for a, b in zip(y, v, strict=True)) for e, v in vec.items()}
        if not any(w.values()):
            continue
        for v in (w, {e: -x for e, x in w.items()}):
            if not _cycles_below(comp, v, n) and _least_walk(n, v) > 0:
                return True
    return False


def _projection(n: NFA, key: Any, limit: int = 64) -> set[str] | None:
    """The texts ``key`` emits on the words of ``n``, if there are at most
    ``limit`` of them; None if there are more (or infinitely many)."""
    m = NFA(start=n.start, finals=set(n.finals))
    for es in n.edges:
        row: list[Edge] = []
        for lab, t, fx in es:
            shown = [lab if how is None else how for k, how in fx if k == key]
            shown = [x for x in shown if isinstance(x, Chars | Tok)]
            if len(shown) == 1:
                row.append((shown[0], t, ()))
            else:
                row.append((None, t, ()))
        m.edges.append(row)
    # Trimmed, not compacted: most edges are epsilon, and closing every state
    # is quadratic. Only the states a label leads to (and the start) are
    # closed, as the enumeration reaches them. Finite exactly when no cycle
    # reads a label.
    m = _trim(m)
    closed: dict[int, list[int]] = {}

    def closure(s: int) -> list[int]:
        if s not in closed:
            seen, todo = {s}, [s]
            while todo:
                x = todo.pop()
                _spend(1)
                for lab, t, _ in m.edges[x]:
                    if lab is None and t not in seen:
                        seen.add(t)
                        todo.append(t)
            closed[s] = sorted(seen)
        return closed[s]

    out: set[str] = set()
    todo: list[tuple[int, str]] = [(m.start, "")]
    seen_states: set[tuple[int, str]] = set()
    while todo:
        s, txt = todo.pop()
        if (s, txt) in seen_states:
            continue
        _spend(1)
        seen_states.add((s, txt))
        for x in closure(s):
            if x in m.finals:
                out.add(txt)
                if len(out) > limit:
                    return None
            for lab, t, _ in m.edges[x]:
                if lab is None:
                    continue
                if isinstance(lab, Chars) and (lab.co or len(lab.chars) > 1):
                    return None  # more texts than we enumerate
                if len(txt) > 64:
                    return None  # a cycle reads a label: infinitely many
                todo.append((t, txt + pick(lab)))
    return out


def _candidates(
    both: NFA, reading: _Reading, sides: dict[str, tuple[PathExpr, Side]]
) -> list[tuple[str, tuple[str, Any], list[Any], bool]]:
    """For each (name, shape) whose uses disagreed: the texts to hold it to,
    and whether they are all it can render where the relation holds. Each
    use can emit only texts it emits on some word of ``both``; where one use
    can emit finitely many, the (name, shape)'s text is one of them."""
    out = []
    for group, groups in reading.conflicts.items():
        members = list(sides) if group == TIED else [group]
        for (name, shape), seen in groups.items():
            if shape == FINITE:
                p = next(
                    _params(e)[name]
                    for e, _ in (sides[m] for m in members)
                    if name in _params(e)
                )
                out.append((group, (name, shape), list(FINITE_TYPES[p.type]), True))
                continue
            finite: set[str] | None = None
            for m in members:
                for use in range(sides[m][1].uses.get((name, shape), 0)):
                    texts = _projection(both, (m, name, shape, use))
                    if texts is None:
                        continue
                    if shape == FSPATH:
                        texts = {_path_text(t) for t in texts}
                    finite = texts if finite is None else finite & texts
            if finite is not None:
                out.append((group, (name, shape), sorted(finite), True))
            else:
                out.append((group, (name, shape), sorted(seen, key=repr), False))
    return out


def _substitute(
    a: PathExpr,
    b: PathExpr,
    how: str,
    cands: list[tuple[str, tuple[str, Any], list[Any], bool]],
    fixed: Fixed,
    depth: int,
    tied: frozenset[str] = frozenset(),
    limit: int = 64,
) -> tuple[str, dict[str, dict[str, Any]] | None]:
    """Hold each disagreeing (name, shape) to each of its candidates and
    decide again: ``("possible", bindings)`` where one shows ``how``;
    ``("never", None)`` where the candidates were all its texts and none
    can; otherwise ``("undecided", None)``."""
    combos = list(
        itertools.islice(itertools.product(*(vs for _, _, vs, _ in cands)), limit + 1)
    )
    complete = all(c for _, _, _, c in cands) and len(combos) <= limit
    for combo in combos[:limit]:
        held = {s: dict(fixed.get(s, {})) for s in ("a", "b")}
        for (side, group, _, _), v in zip(cands, combo, strict=True):
            for s in ("a", "b") if side == TIED else (side,):
                held[s][group] = v
        r = _relate(a, b, depth - 1, held, tied)
        if r[how] in POSSIBLE:
            return "possible", r.examples[how]
        if r[how] != "never":
            complete = False
    return ("never", None) if complete else ("undecided", None)


# -- uses read together ------------------------------------------------------------
#
# Uses of one (name, shape) render one text, so on a word that shows a
# binding they emit one stream: the value's text in that shape, which for a
# path is its canonical os.fspath, whichever kind of use renders it (a head,
# a SubPath, a field alone in a segment). `_synchronized` follows pairs of
# such uses along a walk, holding the characters one has emitted ahead of
# the other, and keeps only walks on which they agree. Up to a count of
# characters it holds them exactly; past it, only a class of them (which
# only widens the language).

Group = tuple[str, str, Any]  # (side or TIED, name, shape)
Pair = tuple[Any, Any]
CAP = 4  # how many characters of a pair are held exactly, to rule out
PAIRS = 12  # how many pairs are read, one at a time, to rule out
LIMIT = 25_000  # and with how many states each
CLOSE = 8  # a pair read so in at most this many times the states of the product
SEEK = ((4, 20_000), (12, 20_000))  # to find a witness: characters held, states made
SYNC_STEPS = 1_500_000  # what reading uses together may spend of the budget


def _sync_groups(
    sides: dict[str, tuple[PathExpr, Side]], tied: frozenset[str]
) -> dict[Group, list[Any]]:
    """Each (name, shape) used more than once, by side or across both where
    tied: its uses' keys."""
    groups: dict[Group, list[Any]] = {}
    for side, (_, sd) in sides.items():
        for (name, shape), count in sd.uses.items():
            g = (TIED if name in tied else side, name, shape)
            groups.setdefault(g, []).extend(
                (side, name, shape, i) for i in range(count)
            )
    return {g: us for g, us in groups.items() if len(us) > 1}


def _kinds(sides: dict[str, tuple[PathExpr, Side]]) -> dict[Any, str]:
    kinds: dict[Any, str] = {}
    for _, sd in sides.values():
        kinds.update(sd.kinds)
    return kinds


def _units(x: Label, kind: str, pending: bool) -> tuple[tuple[Label, ...], bool]:
    """What emitting ``x`` adds to a use's stream, and whether a separator
    is then pending: a path's "/" counts only once text follows it, since
    its canonical text has no trailing one. An anchor adds its own text."""
    if isinstance(x, Tok):
        return ((), (SEP,), (SEP, SEP))[("R", "S", "D").index(x.name)], False
    if x == SEP and kind in ("head", "splice"):
        return (), True
    return ((SEP, x) if pending else (x,)), False


def _join(x: Chars, y: Chars) -> Chars:
    """The least class holding both."""
    if not x.co and not y.co:
        return Chars(x.chars | y.chars)
    if x.co and y.co:
        return Chars(x.chars & y.chars, True)
    pos, neg = (x, y) if not x.co else (y, x)
    return Chars(neg.chars - pos.chars, True)


@dataclass(frozen=True)
class _Pair:
    """Two uses read together. ``lead`` (0 or 1) is the one ahead, which has
    emitted ``held`` beyond the other, then, where ``tail`` is a class, any
    number of characters of it: past ``cap`` characters, what is held is
    kept only as a class, which ``loose`` records for good. ``pending`` says
    whether each has a separator pending."""

    lead: int
    held: tuple[Chars, ...]
    tail: Chars | None
    pending: tuple[bool, bool]
    loose: bool

    def level(self) -> bool:
        return not self.held and self.tail is None


_START = _Pair(0, (), None, (False, False), False)


def _advance(
    pr: _Pair, who: int, units: tuple[Label, ...], cap: int, widen: bool
) -> list[_Pair]:
    """Each state ``pr`` may take after use ``who`` emits ``units``: none
    where the two disagree. Past ``cap`` characters held, what is held is
    kept as a class where ``widen`` (and the other may then have caught up
    with any character of it), and otherwise the walk is not followed."""
    states = [(pr.lead, list(pr.held), pr.tail, pr.loose)]
    for u in units:
        assert isinstance(u, Chars)
        nxt = []
        for lead, held, tail, loose in states:
            if (not held and tail is None) or lead == who:
                if tail is not None or len(held) >= cap:
                    if not widen:
                        continue
                    tail, loose = (u if tail is None else _join(tail, u)), True
                else:
                    held = [*held, u]
                nxt.append((who, held, tail, loose))
                continue
            if held:
                if meet(held[0], u) is not None:
                    nxt.append((lead, held[1:], tail, loose))
                continue
            assert tail is not None
            if meet(tail, u) is not None:
                nxt.append(
                    (lead, held, tail, loose)
                )  # one of the class, more may follow
                nxt.append((lead, held, None, loose))  # the last of it
            nxt.append(
                (who, [u], None, loose)
            )  # the class was all caught up: this use leads
        states = nxt
    return [
        _Pair(lead, tuple(held), tail, pr.pending, loose)
        for lead, held, tail, loose in dict.fromkeys(
            (lead, tuple(held), tail, loose) for lead, held, tail, loose in states
        )
    ]


def _with_pending(pr: _Pair, who: int, p: bool) -> _Pair:
    pend = (p, pr.pending[1]) if who == 0 else (pr.pending[0], p)
    return _Pair(pr.lead, pr.held, pr.tail, pend, pr.loose)


def _may_emit(n: NFA, keys: Iterable[Any]) -> dict[Any, set[int]]:
    """For each key, the states of ``n`` from which an edge it emits on is
    reached: elsewhere, its use has emitted all it will."""
    wanted = set(keys)
    back: dict[int, list[int]] = {}
    sources: dict[Any, list[int]] = {k: [] for k in wanted}
    _spend(len(n.edges))
    for s, es in enumerate(n.edges):
        for _, t, fx in es:
            back.setdefault(t, []).append(s)
            for k, _ in fx:
                if k in wanted:
                    sources[k].append(s)
    out: dict[Any, set[int]] = {}
    for k, srcs in sources.items():
        seen, todo = set(srcs), list(srcs)
        while todo:
            t = todo.pop()
            _spend(1)
            for s in back.get(t, ()):
                if s not in seen:
                    seen.add(s)
                    todo.append(s)
        out[k] = seen
    return out


def _settled(pr: _Pair, done: tuple[bool, bool]) -> _Pair | None:
    """``pr`` where its uses have emitted all they will, as ``done`` says:
    None where they then disagree, since the one behind cannot catch up."""
    if not pr.held and pr.tail is None:
        return pr
    if done[1 - pr.lead]:  # the one behind is done
        if pr.held:
            return None
        return _Pair(
            pr.lead, (), None, pr.pending, pr.loose
        )  # none of the class was left
    return pr


def _sync_pairs(groups: dict[Group, list[Any]]) -> list[Pair]:
    """The pairs of uses read together: every pair of a group of up to four
    uses; in a larger one, each use with the next on its side, and the
    i-th use of one side with the i-th of the other."""
    out: list[Pair] = []
    for g, uses in groups.items():
        if g[2] == FINITE:
            continue
        if len(uses) <= 4:
            out.extend(itertools.combinations(uses, 2))
            continue
        by_side: dict[str, list[Any]] = {}
        for u in uses:
            by_side.setdefault(u[0], []).append(u)
        for us in by_side.values():
            out.extend(zip(us, us[1:]))
        if len(by_side) == 2:
            out.extend(zip(by_side["a"], by_side["b"]))
    return out


def _live(n: NFA) -> set[int]:
    """The states of ``n`` from which a final state is reached."""
    back: dict[int, list[int]] = {}
    for s, es in enumerate(n.edges):
        for _, t, _ in es:
            back.setdefault(t, []).append(s)
    live, todo = set(n.finals), list(n.finals)
    _spend(len(n.edges))
    while todo:
        t = todo.pop()
        for s in back.get(t, ()):
            if s not in live:
                live.add(s)
                todo.append(s)
    return live


def _synchronized(
    x: NFA,
    y: NFA,
    sides: dict[str, tuple[PathExpr, Side]],
    tied: frozenset[str],
    pairs: list[Pair],
    cap: int,
    widen: bool,
    seek: int | None = None,
    limit: int | None = None,
) -> tuple[NFA, set[int], bool]:
    """The walks of ``x`` and ``y`` read together (`product`) on which the
    uses of each of ``pairs`` emit one stream, and the uses of a type of two
    values choose one value. Each pair holds up to ``cap`` characters
    exactly; past them, a class of them where ``widen`` (so the automaton
    holds every walk on which they agree, and more), else the walk is not
    followed (so every walk it holds agrees). Returns the automaton, with
    ``product``'s labels and effects, its final states reached with no pair
    kept as a class, and whether it is whole.

    Where a pair's uses lie one on each side, the interleaving of the two
    sides' epsilon edges changes how far apart they are read, not whether
    they agree. So between two edges that read a character on both sides,
    the side to move is the one whose use is behind (``x``'s where they are
    level), until it says it is done; then the other moves. Every walk of
    ``product`` has an interleaving read so, which emits the same streams.

    With ``seek``, the automaton is built only until a first final state
    reached with no pair kept as a class, or until ``seek`` states are made:
    a part, read only for that walk. With ``limit``, it is built until whole
    or ``limit`` states are made."""
    groups = _sync_groups(sides, tied)
    kinds = _kinds(sides)
    finite = [g for g in groups if g[2] == FINITE]
    of_use: dict[Any, list[tuple[int, int]]] = {}
    for i, (u, v) in enumerate(pairs):
        of_use.setdefault(u, []).append((i, 0))
        of_use.setdefault(v, []).append((i, 1))
    fin_of = {u: j for j, g in enumerate(finite) for u in groups[g]}
    used = {u for pr in pairs for u in pr}
    may = {
        **_may_emit(x, [u for u in used if u[0] == "a"]),
        **_may_emit(y, [u for u in used if u[0] == "b"]),
    }
    # for each pair across the sides, which of its uses is x's
    cross = [
        (i, 0 if u[0] == "a" else 1) for i, (u, v) in enumerate(pairs) if u[0] != v[0]
    ]
    plain: dict[tuple[int, int], int] = {}
    live = _live(product(x, y, plain))
    alive = {pq for pq, s in plain.items() if s in live}
    unset = "unset"

    def emit(
        st: tuple[tuple[_Pair, ...], tuple[Any, ...]],
        lab: Label | None,
        fx: tuple[Effect, ...],
    ) -> list[tuple[tuple[_Pair, ...], tuple[Any, ...]]]:
        out = [st]
        for key, how in fx:
            if isinstance(how, tuple) and how and how[0] == "value":
                j = fin_of.get(key)
                if j is None:
                    continue
                kept = []
                for prs, chosen in out:
                    if chosen[j] == unset:
                        chosen = (*chosen[:j], how[1], *chosen[j + 1 :])
                    elif chosen[j] is not how[1]:
                        continue
                    kept.append((prs, chosen))
                out = kept
                continue
            shown = lab if how is None else how
            if not isinstance(shown, Chars | Tok):
                continue
            for i, who in of_use.get(key, ()):
                kept = []
                for prs, chosen in out:
                    pr = prs[i]
                    units, pend = _units(shown, kinds.get(key, "text"), pr.pending[who])
                    for got in _advance(pr, who, units, cap, widen):
                        got = _with_pending(got, who, pend)
                        kept.append(((*prs[:i], got, *prs[i + 1 :]), chosen))
                out = kept
                _spend(len(out))
        return out

    def settle(st: Any, p: int, q: int) -> Any:
        prs = []
        for (u, v), pr in zip(pairs, st[0], strict=True):
            done = tuple((p if w[0] == "a" else q) not in may[w] for w in (u, v))
            pr = _settled(pr, done)
            if pr is None:
                return None
            prs.append(pr)
        return (tuple(prs), st[1])

    def turn(prs: tuple[_Pair, ...]) -> int:
        """The side (0 for x, 1 for y) to move: that of the use behind, in
        the pair furthest apart."""
        best, side = 0, 0
        for i, xs in cross:
            pr = prs[i]
            k = len(pr.held) + (cap + 1 if pr.tail is not None else 0)
            if k > best:
                best, side = k, (1 if pr.lead == xs else 0)
        return side

    out = NFA()
    index: dict[Any, int] = {}
    todo: deque[Any] = deque()

    def state(key: Any) -> int:
        if key not in index:
            index[key] = out.new()
            todo.append(key)
        return index[key]

    first = (tuple(_START for _ in pairs), tuple(unset for _ in finite))
    out.start = state((x.start, y.start, first, (False, False)))
    exact: set[int] = set()
    while todo:
        key = todo.popleft()
        p, q, st, done = key
        s = index[key]
        prs = st[0]
        if p in x.finals and q in y.finals and all(not pr.held for pr in prs):
            out.finals.add(s)
            if all(pr.tail is None and not pr.loose for pr in prs):
                exact.add(s)
                if seek is not None:
                    return out, exact, False
        if len(out.edges) > (seek or limit or len(out.edges)):
            return out, exact, False
        _spend(len(x.edges[p]) + len(y.edges[q]))
        side = turn(prs) if cross else None
        for who, (here, there) in enumerate(((p, q), (q, p))):
            if done[who] or (side is not None and side != who and not done[1 - who]):
                continue
            for lab, t, fx in (x, y)[who].edges[here]:
                if lab is not None:
                    continue
                pq = (t, there) if who == 0 else (there, t)
                if pq not in alive:
                    continue
                for nst in emit(st, None, fx):
                    nst = settle(nst, *pq)
                    if nst is not None:
                        out.add(s, None, state((*pq, nst, done)), fx)
            if side is not None:  # this side says it is done
                nd = (True, done[1]) if who == 0 else (done[0], True)
                out.add(s, None, state((p, q, st, nd)))
        _spend(len(x.edges[p]) * len(y.edges[q]))
        for la, ta, fa in x.edges[p]:
            if la is None:
                continue
            for lb, tb, fb in y.edges[q]:
                if lb is None or (ta, tb) not in alive:
                    continue
                m = meet(la, lb)
                if m is None:
                    continue
                for nst in emit(st, m, fa + fb):
                    nst = settle(nst, ta, tb)
                    if nst is not None:
                        out.add(s, m, state((ta, tb, nst, (False, False))), fa + fb)
    return out, exact, True


def _path_to(
    n: NFA, targets: set[int]
) -> list[tuple[Label | None, tuple[Effect, ...]]]:
    """The edges of a shortest walk from ``n``'s start to one of ``targets``."""
    w = path(NFA(edges=n.edges, start=n.start, finals=targets))
    assert w is not None  # every state built is reached
    return w


def _agreed(
    w: list[tuple[Label | None, tuple[Effect, ...]]],
    sides: dict[str, tuple[PathExpr, Side]],
    tied: frozenset[str],
) -> list[tuple[Label | None, tuple[Effect, ...]]] | None:
    """``w`` with each character narrowed to one that every use of one
    (name, shape) emitting it at that place of its stream shares: places
    are joined by union-find, and each class is the meet of its members'.
    None where some class is empty, or two uses' streams differ in length."""
    groups = _sync_groups(sides, tied)
    kinds = _kinds(sides)
    cells: list[Label] = []
    parent: list[int] = []

    def cell(x: Label) -> int:
        cells.append(x)
        parent.append(len(parent))
        return len(cells) - 1

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    streams: dict[Any, list[int]] = {}
    pending: dict[Any, bool] = {}
    where: list[tuple[int | None, list[int | None]]] = []
    for lab, fx in w:
        own = cell(lab) if lab is not None else None
        hid: list[int | None] = []
        for key, how in fx:
            if isinstance(how, tuple) and how and how[0] == "value":
                hid.append(None)
                continue
            c = own if how is None else cell(how)
            hid.append(None if how is None else c)
            if c is None:
                continue
            x = cells[c]
            units, pend = _units(x, kinds.get(key, "text"), pending.get(key, False))
            pending[key] = pend
            st = streams.setdefault(key, [])
            st.extend(c if u is x else cell(u) for u in units)
        where.append((own, hid))
    for g, uses in groups.items():
        if g[2] == FINITE:
            continue
        first = streams.get(uses[0], [])
        for u in uses[1:]:
            other = streams.get(u, [])
            if len(other) != len(first):
                return None
            for i, j in zip(first, other, strict=True):
                parent[find(i)] = find(j)
    meets: dict[int, Label] = {}
    for i, x in enumerate(cells):
        r = find(i)
        m = meet(meets[r], x) if r in meets else x
        if m is None:
            return None
        meets[r] = m
    one = {r: (x if isinstance(x, Tok) else chars(pick(x))) for r, x in meets.items()}
    out = []
    for (lab, fx), (own, hid) in zip(w, where, strict=True):
        out.append(
            (
                one[find(own)] if own is not None else None,
                tuple(
                    (k, how if h is None else one[find(h)])
                    for (k, how), h in zip(fx, hid, strict=True)
                ),
            )
        )
    return out


def _read_together(
    a: PathExpr,
    b: PathExpr,
    how: str,
    x: NFA,
    y: NFA,
    sides: dict[str, tuple[PathExpr, Side]],
    tied: frozenset[str],
) -> tuple[str, dict[str, dict[str, Any]] | None]:
    """``how`` decided on the walks of ``x`` and ``y`` read together whose
    uses of one (name, shape) agree (`_synchronized`): ``"never"`` where
    there are none, ``"possible"`` with bindings where one agrees in full
    and rendering shows it, else ``"undecided"``.

    To rule it out, the pairs of uses are read at once, widened past ``CAP``
    characters: the automaton holds every walk that agrees, so where it
    accepts nothing, or the counts of `_counted_never` rule out every walk
    it accepts, the relation never holds. Where that is too large to build,
    each pair is read on its own, and then those read close together (whose
    automata were small) at once. To show it, a walk the reading of all
    pairs accepts with none held as a class: on it every pair agrees
    exactly. Failing one, all pairs are read at once, exactly, up to
    ``SEEK`` characters apart, in an automaton built only until a walk on
    which all agree is found.

    So where the reading of all pairs is whole, it decides: it accepts
    nothing, or a walk read exactly, or only walks that hold some pair more
    than ``CAP`` characters apart, outside the fragment it decides."""
    groups = _sync_groups(sides, tied)
    every = [
        p
        for g, us in groups.items()
        if g[2] != FINITE
        for p in itertools.combinations(us, 2)
    ]
    size = len(_trim(product(x, y)).edges)
    close: list[Pair] = []
    if len(every) > 1:  # uses of one name read together keep others close
        sync, exact, whole = _synchronized(
            x, y, sides, tied, every, CAP, True, limit=LIMIT
        )
        if whole and _ruled_out(sync, sides, tied):
            return "never", None
        shown = _witness(a, b, how, sync, exact, sides, tied)
        if shown is not None:
            return "possible", shown
    # Fewer pairs may yet rule out what all did not: each pair is read in
    # its own interleaving, which holds it closest.
    for pair in every[:PAIRS] or ([None] if groups else []):
        pairs = [] if pair is None else [pair]
        sync, _, whole = _synchronized(x, y, sides, tied, pairs, CAP, True, limit=LIMIT)
        if whole and _ruled_out(sync, sides, tied):
            return "never", None
        if whole and pair is not None and len(sync.edges) <= CLOSE * size:
            close.append(pair)
    if 1 < len(close) < len(every):
        sync, _, whole = _synchronized(x, y, sides, tied, close, CAP, True, limit=LIMIT)
        if whole and _ruled_out(sync, sides, tied):
            return "never", None
    for cap, seek in SEEK:
        part, targets, _ = _synchronized(
            x, y, sides, tied, _sync_pairs(groups), cap, False, seek
        )
        shown = _witness(a, b, how, part, targets, sides, tied)
        if shown is not None:
            return "possible", shown
    # Last, over characters (`_alphabet`): larger, but a character held is
    # the one the word reads, so walks a class let agree drop.
    sigma = _alphabet(x, y)
    cx, cy = _concrete(x, sigma), _concrete(y, sigma)
    pairs = every if len(every) > 1 else _sync_pairs(groups)
    sync, exact, whole = _synchronized(
        cx, cy, sides, tied, pairs, CAP, True, limit=LIMIT
    )
    if whole and _ruled_out(sync, sides, tied):
        return "never", None
    shown = _witness(a, b, how, sync, exact, sides, tied)
    if shown is not None:
        return "possible", shown
    return "undecided", None


# A witness is sought over one character for each the automata name, and one
# more. The map sending every character they do not name to that one, and
# each they name to itself, keeps every class's members (a class is a set of
# named characters, or all but such a set), so it sends each accepting walk
# to one, and keeps every two characters that are equal equal: a walk on
# which the pairs agree is sent to one on which they agree, as far apart. So
# a walk agrees, its pairs never more than ``cap`` apart, only where one over
# these characters does; and there, a character held is the one the word
# reads, not a class that two places may draw from apart.


def _alphabet(*ns: NFA) -> list[str]:
    """Each character a class of ``ns`` names, and one it does not."""
    named: set[str] = set()
    for n in ns:
        for es in n.edges:
            for lab, _, fx in es:
                for x in (lab, *(how for _, how in fx)):
                    if isinstance(x, Chars):
                        named |= x.chars
    return sorted(named) + [Chars(frozenset(named), True).pick()]


def _concrete(n: NFA, sigma: list[str]) -> NFA:
    """``n`` with each class, read or hidden, split into the characters of
    ``sigma`` it holds."""

    def split(x: Any) -> list[Any]:
        if not isinstance(x, Chars):
            return [x]
        return [chars(c) for c in sigma if meet(x, chars(c)) is not None]

    m = NFA(start=n.start, finals=set(n.finals))
    for es in n.edges:
        out: list[Edge] = []
        for lab, t, fx in es:
            hows = [[(k, h) for h in split(how)] for k, how in fx]
            for one in split(lab):
                for picked in itertools.product(*hows):
                    out.append((one, t, tuple(picked)))
        _spend(1 + len(out))
        m.edges.append(out)
    return m


def _witness(
    a: PathExpr,
    b: PathExpr,
    how: str,
    sync: NFA,
    targets: set[int],
    sides: dict[str, tuple[PathExpr, Side]],
    tied: frozenset[str],
) -> dict[str, dict[str, Any]] | None:
    """Bindings from a walk of ``sync`` to one of ``targets``, final states
    reached with every pair read exactly, where they render and show
    ``how``."""
    if not targets:
        return None
    w = _agreed(_path_to(sync, targets), sides, tied)
    if w is None:
        return None
    reading = _bindings(w, sides, tied)
    if reading.conflicts or not _shows(a, b, how, reading.envs):
        return None
    return reading.envs


def _ruled_out(
    sync: NFA, sides: dict[str, tuple[PathExpr, Side]], tied: frozenset[str]
) -> bool:
    """Whether no walk of ``sync``, which holds every walk whose uses agree,
    has them agree: it accepts none, or the counts rule out all it does."""
    return not sync.finals or _counted_never(sync, sides, tied)


def _together(
    a: PathExpr,
    b: PathExpr,
    how: str,
    x: NFA,
    y: NFA,
    sides: dict[str, tuple[PathExpr, Side]],
    tied: frozenset[str],
) -> tuple[str, dict[str, dict[str, Any]] | None]:
    """`_read_together`, spending at most ``SYNC_STEPS`` of the second
    count of ``how``, and none of the first: past them, ``"undecided"``. The count is of
    steps, as the budget's, so the answer is a function of the expressions;
    and it is never read as an answer."""
    pool = _aside.get()
    if pool is not None:
        pool.setdefault(how, ASIDE)
    inner = [SYNC_STEPS if pool is None else min(SYNC_STEPS, pool[how])]
    given = inner[0]
    token = _left.set(inner)
    try:
        return _read_together(a, b, how, x, y, sides, tied)
    except Exhausted:
        return "undecided", None
    finally:
        _left.reset(token)
        if pool is not None:
            pool[how] -= given - inner[0]


__all__ = [
    "Answer",
    "Exhausted",
    "NFA",
    "Unsupported",
    "accepts",
    "budget",
    "encode",
    "language",
    "plainly",
    "relate_independent",
    "relate_shared",
]

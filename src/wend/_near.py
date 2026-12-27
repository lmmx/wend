"""Which paths of many may touch, by the literal segments they start with.

`EffectGraph` relates every reader to every writer, and most pairs of a real pipeline
part at a directory: ``/lake/raw/…`` is never at, above or below ``/lake/monthly/…``.
Relating them says so, but costs a walk over both expressions for each pair. Here each
path is filed under its `Start`, the literal segments that every rendering of it begins
with, and `Near` looks up the paths whose start does not part from a given one.

The lookup may return a path that does not touch, and never leaves out one that may
(docs/SEMANTICS.md §15.4): a start holds only what is written in the expression, and
where that says nothing the path is near every other.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from ._expr import _NAME_OPS, REL, Deferred, HeadParam, PathExpr, Root, Seg, _Rel
from ._overlap import _alternatives
from ._relate import Memo, _anchors, _key, _value_key


@dataclass(frozen=True, slots=True)
class Start:
    """How every rendering of a path begins: ``head``, then ``segments``.

    ``anchor`` compares heads: two starts of one anchor begin at one place. ``more`` is
    how many segments follow at least, and ``whole`` whether none ever does."""

    anchor: Any
    head: Any
    segments: tuple[str, ...]
    more: int = 0
    whole: bool = False

    @property
    def unbound(self) -> bool:
        """Whether the head is a parameter, which may be bound to any path."""
        return isinstance(self.head, HeadParam)


def starts(e: Any, shared: bool, memo: Memo) -> tuple[Start, ...] | None:
    """The start of each alternative of ``e``, or None if one has none known."""
    found = [_start(x, shared, memo) for x in _alternatives(e)]
    known = tuple(s for s in found if s is not None)
    return known if len(known) == len(found) else None


def _start(e: PathExpr, shared: bool, memo: Memo) -> Start | None:
    h = e.head
    if isinstance(h, (Root, _Rel)):
        begin: Start | None = Start(_key(h, memo), h, (), whole=True)
    elif isinstance(h, HeadParam):
        # Unshared, one parameter is two values, and says nothing of the other path.
        default = _value_key(h.param.default) if h.param.has_default else None
        begin = Start((_key(h, memo), default), h, (), whole=True) if shared else None
    elif isinstance(h, Deferred):
        begin = _deferred(h, shared, memo)
    else:
        begin = None
    return None if begin is None else _then(begin, e.parts)


def _then(s: Start, parts: tuple[Any, ...]) -> Start:
    """``s`` followed by ``parts``."""
    literal = []
    if s.whole:
        for part in parts:
            if not (isinstance(part, Seg) and part.literal is not None):
                break
            literal.append(part.literal)
    rest = parts[len(literal) :]
    return Start(
        s.anchor,
        s.head,
        (*s.segments, *literal),
        s.more + sum(isinstance(p, Seg) for p in rest),
        s.whole and not rest,
    )


def _deferred(h: Deferred, shared: bool, memo: Memo) -> Start | None:
    """The start of an operation that waits for a binding."""
    if h.op == "relative_to":  # always a relative path, of segments unknown
        return Start(_key(REL, memo), REL, ())
    base = _start(h.base, shared, memo)
    if base is None:
        return None
    if h.op == "parent" or h.op in _NAME_OPS:
        # The last segment goes: one of those that follow, if any must; else it may be
        # the last of the literal ones. A changed name puts another in its place. A
        # parameter alone may lose its own last segment, and begins elsewhere then.
        again = int(h.op != "parent")
        if base.more:
            return Start(base.anchor, base.head, base.segments, base.more - 1 + again)
        if base.segments:
            return Start(base.anchor, base.head, base.segments[:-1], again)
        return None if base.unbound else Start(base.anchor, base.head, ())
    if h.op == "join" and isinstance(h.arg, PathExpr):
        if _anchors(h.arg) != frozenset({""}):
            return None  # an absolute path replaces the base
        arg = _start(h.arg, shared, memo)
        if arg is None or not base.whole:
            more = 0 if arg is None else len(arg.segments) + arg.more
            return Start(base.anchor, base.head, base.segments, base.more + more)
        return Start(
            base.anchor,
            base.head,
            base.segments + arg.segments,
            arg.more,
            arg.whole,
        )
    return None


def part(xs: tuple[Start, ...] | None, ys: tuple[Start, ...] | None) -> bool:
    """Whether paths with these starts never touch, by their starts alone."""
    if xs is None or ys is None:
        return False
    return all(_part(x, y) for x in xs for y in ys)


def _part(x: Start, y: Start) -> bool:
    if x.anchor != y.anchor:
        return not (x.unbound or y.unbound)
    return any(a != b for a, b in zip(x.segments, y.segments, strict=False))


class Near:
    """Items filed by their starts, and looked up by another's.

    It leaves out the items that `part` from what it is asked for. ``anchors_part=False``
    keeps those that part by their anchors alone: `EffectGraph` cannot say which
    directories two such paths share, and reports that it cannot."""

    def __init__(self, *, anchors_part: bool = True) -> None:
        self._anchors_part = anchors_part
        self._size = 0
        self._anywhere: list[int] = []
        # For each anchor: whether it is a parameter, its items, and a tree of literal
        # segments, each node the items that start there and the nodes below it.
        self._trees: dict[Any, tuple[bool, list[int], _Node]] = {}

    def add(self, found: tuple[Start, ...] | None) -> None:
        """File the next item (they are numbered from 0)."""
        i, self._size = self._size, self._size + 1
        if found is None:
            self._anywhere.append(i)
            return
        for s in found:
            _, items, node = self._trees.setdefault(s.anchor, (s.unbound, [], _Node()))
            items.append(i)
            for segment in s.segments:
                node = node.below.setdefault(segment, _Node())
            node.here.append(i)

    def near(self, found: tuple[Start, ...] | None) -> Iterable[int]:
        """The items not shown to part from ``found``, in the order they were filed."""
        if found is None:
            return range(self._size)
        out = set(self._anywhere)
        for s in found:
            for anchor, (unbound, items, node) in self._trees.items():
                if anchor == s.anchor:
                    node.collect(s.segments, out)
                elif unbound or s.unbound or not self._anchors_part:
                    out.update(items)
        return sorted(out)


class _Node:
    __slots__ = ("below", "here")

    def __init__(self) -> None:
        self.here: list[int] = []
        self.below: dict[str, _Node] = {}

    def collect(self, segments: tuple[str, ...], out: set[int]) -> None:
        """Add the items on the way along ``segments``, and all that lie past its end."""
        node = self
        for segment in segments:
            out.update(node.here)
            if segment not in node.below:
                return
            node = node.below[segment]
        todo = [node]
        while todo:
            node = todo.pop()
            out.update(node.here)
            todo.extend(node.below.values())

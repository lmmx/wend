"""Effects across a pipeline, before any binding (docs/SEMANTICS.md §15).

`EffectGraph` takes named steps (`wend.Step`) and relates what each declares it
reads, lists, writes and deletes (`Step.effects`), with `wend.relate`:

- a *dependency* runs from a step that writes a path to one that reads or
  lists it;
- a *hazard* runs from a step that reads or lists a path to one that deletes
  it: the reader has to run first;
- a *conflict* is two steps that write one path, or delete it, or one that
  writes and one that deletes it, or a path declared with no verbs (whose
  effect is unknown) and another: they must not run at once.

A declared path covers what lies below it, since it may be a directory: each
link holds when the two paths are one, or one is inside the other.

Each carries a certainty: ``"always"`` (on every run), ``"sometimes"`` (on
some runs, with an example), or ``"unknown"`` (not ruled out). Pairs the
analysis proves apart are not links at all, and every query but those given
``certain=True`` counts every other link, so a possible conflict is never
taken for independence. By default a parameter name means one value across
every step, as when the pipeline runs with one set of bindings
(``shared=True``)::

    from wend import Creatable, Exists, P, Param, Readable, Step, T
    from wend.effects import EffectGraph

    root, day = Param("root"), Param("day")
    raw = P(root) / "raw" / T(t"{day}.csv")
    clean = P(root) / "clean" / T(t"{day}.parquet")
    graph = EffectGraph(
        {
            "ingest": Step(out=raw.ensures(Exists)),
            "clean": Step(src=raw.requires(Readable), dst=clean.requires(Creatable)),
        },
        existing=[P(root)],  # the data root exists before the pipeline runs
    )
    graph.order()  # ['ingest', 'clean']

A step that creates a path may make its missing parents. The graph assumes it
does so idempotently (as ``os.makedirs(..., exist_ok=True)`` does) unless it
declares the directory as a port of its own. A check that a path may be
created or written (``Creatable``, ``Writable``) then conflicts with a creation
below a directory above both that may be missing. A port requiring a
directory to exist follows the steps that may make it. ``existing`` names the
paths known to exist, which bounds both (docs/SEMANTICS.md §15.4).

What the graph knows is what the steps declare, and its guarantees hold only
as far as the declarations describe what each step's code does: a step's
code can read or write anything, and a path read without ``Readable``
declared is not an input here. Two steps in one stage cannot interfere
through their declared effects; that is no promise about effects a step has
and does not declare. Paths are compared as rendered strings, not as filesystem objects, so
two spellings of one file (a symlink, a relative and an absolute path, a
``..``, a hard link) are two paths.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from ._expr import (
    _NAME_OPS,
    REL,
    Deferred,
    HeadParam,
    P,
    PathExpr,
    Root,
    Seg,
    _Rel,
)
from ._overlap import _alternatives, overlaps
from ._params import Param
from ._relate import (
    Analysis,
    Certainty,
    Example,
    How,
    Memo,
    Relation,
    _anchors,
    _apart_segments,
    _common,
    _conflicting_defaults,
    _key,
    _value_key,
    _view,
    either,
    relate,
)
from .conditions import Step


SUPPLY_VERBS = frozenset({"create", "write"})
DELETE_VERBS = frozenset({"delete"})
INPUT_VERBS = frozenset({"read", "list"})
CHECKS_CREATION = frozenset({"create", "write"})
Via = Literal["read", "list", "exists"]
_TOUCH: tuple[How, ...] = ("same", "inside", "contains")
_INVERSE: dict[How, How] = {"same": "same", "inside": "contains", "contains": "inside"}
# The subject's path, relative to what the object's port does to its own.
_WHAT: dict[How, str] = {
    "same": "what",
    "inside": "inside what",
    "contains": "a directory holding what",
}

_PHRASE = {
    "always": "on every run",
    "sometimes": "on some runs",
    "unknown": "possibly (not ruled out)",
}


@dataclass(frozen=True)
class Port:
    """One declared path of one step, with the verbs it declares."""

    step: str
    name: str
    expr: PathExpr
    verbs: frozenset[str]

    @property
    def supplies(self) -> bool:
        """Whether the step writes or creates this path."""
        return bool(self.verbs & SUPPLY_VERBS)

    @property
    def deletes(self) -> bool:
        """Whether the step deletes this path."""
        return bool(self.verbs & DELETE_VERBS)

    @property
    def is_input(self) -> bool:
        """Whether the step reads this path or lists it."""
        return bool(self.verbs & INPUT_VERBS)

    @property
    def requires(self) -> frozenset[str]:
        """The atoms the step requires of this path before it runs."""
        return self.expr.declares.requires

    @property
    def observes(self) -> bool:
        """Whether the step requires this path to exist (``Exists``): it
        follows any step that may create it, as a path or as a directory
        above one, and precedes any step that may delete it."""
        return "exists" in self.requires

    @property
    def checks_creation(self) -> bool:
        """Whether the step checks that it may create or write this path
        (``Creatable`` or ``Writable``). For a missing path the answer
        depends on which directories above it exist."""
        return bool(self.requires & CHECKS_CREATION)

    def __str__(self) -> str:
        return f"{self.step}.{self.name}"

    def __repr__(self) -> str:
        verbs = ", ".join(sorted(self.verbs)) or "no verbs"
        return f"<{self}: {verbs} {self.expr.pattern}>"


@dataclass(frozen=True)
class _Link:
    certainty: Certainty
    _analysis: Analysis = field(repr=False, compare=False)
    # The answer each relation gave the link, in the order asked.
    _answers: tuple[tuple[How, Certainty], ...] = field(repr=False, compare=False)

    def _how(self) -> How:
        """How the first port's path relates to the second's in the answer
        that gives the link its certainty."""
        for how, c in self._answers:
            if c == self.certainty:
                return how
        return self._answers[0][0] if self._answers else "same"

    def example(self) -> Example | None:
        """Bindings under which the link shows, when it holds always or
        sometimes: the paths both ports render with them."""
        for how, c in self._answers:
            if c in ("always", "sometimes"):
                ex = self._analysis.example(how)
                if ex is not None:
                    return ex
        return None


@dataclass(frozen=True)
class Dependency(_Link):
    """``consumer`` reads (``via="read"``) or lists (``via="list"``) a path
    that is, holds, or lies inside one ``producer`` writes; or requires a
    path to exist (``via="exists"``) that ``producer`` may create, as that
    path or as a directory above one it creates."""

    producer: Port = field(kw_only=True)
    consumer: Port = field(kw_only=True)
    via: Via = field(kw_only=True)

    def __repr__(self) -> str:
        return f"<{self.producer} -> {self.consumer} ({self.via}): {self.certainty}>"


@dataclass(frozen=True)
class Hazard(_Link):
    """``deleter`` deletes the path ``reader`` reads or lists, a directory
    above it, or a path inside it: ``reader`` has to run first."""

    reader: Port = field(kw_only=True)
    deleter: Port = field(kw_only=True)

    def __repr__(self) -> str:
        return f"<{self.reader} before {self.deleter}: {self.certainty}>"


@dataclass(frozen=True)
class Conflict(_Link):
    """Two ports that may change what the other touches: two writes, a write
    and a deletion, or two deletions of one path or of paths one inside the
    other, or a port that declares no verbs (so its effect is unknown) and
    any port it touches (``via="path"``). Or two creations below a directory
    that may be missing, where one checks whether it may create its path:
    making the directory changes what that check finds (``via="parent"``;
    ``parent`` is the directory, when it is known). The steps must not run
    at once; for writes, which one wins depends on their order, which the
    graph does not choose."""

    first: Port = field(kw_only=True)
    second: Port = field(kw_only=True)
    via: Literal["path", "parent"] = field(default="path", kw_only=True)
    parent: PathExpr | None = field(default=None, kw_only=True, compare=False)

    def __repr__(self) -> str:
        return f"<{self.first} x {self.second}: {self.certainty}>"


ObligationStatus = Literal["discharged", "refuted", "at risk", "external"]

# The atoms a run can know of a path once a check of them passed, until a
# declared mutation may change it. Whether a path may be created or written
# depends on its ancestors and permissions at the moment, so those checks are
# never discharged.
_KEPT = frozenset({"exists", "absent", "file", "dir", "read", "list"})
# Atoms one path cannot have at once. File and Dir exclude each other only for
# a path that exists (§10: both hold of a missing path).
_EXCLUSIVE = (
    ("exists", "absent"),
    ("absent", "read"),
    ("absent", "list"),
    ("file", "list"),
)
# The atoms whose passed check says the path exists.
_PRESENT = frozenset({"exists", "read", "list"})
# What a passed check of each atom says of the path's existence: a readable or
# listable path exists (§10), and a listable one is a directory.
_IMPLIES = {"read": ("exists",), "list": ("exists", "dir")}
ASSUMPTIONS = frozenset({"closed world", "declared effects", "lexical identity"})
"""What every `Obligation` rests on (docs/SEMANTICS.md §15.6): nothing outside
the steps changes their paths while they run; each step's declarations
describe what it does; and two spellings of one file are not two paths."""


@dataclass(frozen=True)
class Obligation:
    """What one atom a port requires relies on, under `ASSUMPTIONS`.

    ``status`` is ``"discharged"`` when an earlier step's passed check or
    confirmed promise (``by``) makes it true of the path on every run, and no
    step that may run in between may change it; ``"refuted"`` when such a fact
    makes it false: the check fails wherever both paths render; ``"at risk"``
    when ``by`` may refute it, or may have changed a path it was known of;
    and ``"external"`` when nothing in the pipeline establishes it, so the
    world must provide it. A path given to the graph as ``existing`` is a
    fact too: ``by`` is then a port of no step (``by.step == ""``)."""

    port: Port
    atom: str
    status: ObligationStatus
    by: Port | None = None

    def __str__(self) -> str:
        what = f"{self.port} requires {self.atom} of {self.port.expr.pattern}"
        by = self.by
        if by is not None and not by.step:
            by = f"{by.expr.pattern}, given as existing"
        if self.status == "discharged":
            return f"{what}: discharged by {by}"
        if self.status == "refuted":
            return f"{what}: refuted by {by}, so the check fails"
        if self.status == "at risk":
            return f"{what}: at risk from {self.by}"
        return f"{what}: external, the world must provide it"


@dataclass(frozen=True)
class _Fact:
    atom: str
    port: Port  # whose path the fact is of, and whose check or promise made it


# -- candidate-pruning index ---------------------------------------------------

_MAX_UNION_PREFIXES = 8
_LIT_ANCHOR_HEADS: dict[Any, Any] = {
    ("root", "/"): Root("/"),
    ("root", "//"): Root("//"),
    ("rel",): REL,
}


@dataclass(frozen=True, slots=True)
class _PrefixInfo:
    """Sound static anchor + leading literal segments for a path expression.

    ``anchor`` is ``None`` (wildcard: matches every anchor), a literal anchor
    ``("root", "/")`` / ``("root", "//")`` / ``("rel",)``, or (only when
    ``shared=True``) a head-parameter anchor ``("head", key, default_key)``.
    ``segs`` holds leading literal segments preserved verbatim (including
    ``".."``, matching ``PurePosixPath`` lexical semantics). ``rem_min`` is the
    minimum number of segments guaranteed to follow ``segs`` on every render.
    ``exact`` is True iff no unknown, dynamic, splice, or deferred part follows
    ``segs``.
    """

    anchor: Any | None
    segs: tuple[str, ...]
    rem_min: int
    exact: bool


_WILD = _PrefixInfo(None, (), 0, False)


def _is_head_anchor(anchor: Any) -> bool:
    return isinstance(anchor, tuple) and anchor[0] == "head"


def _seg_min(parts: tuple[Any, ...]) -> int:
    return sum(1 for p in parts if isinstance(p, Seg))


def _lcp(seqs: Sequence[tuple[str, ...]]) -> tuple[str, ...]:
    if not seqs:
        return ()
    first = seqs[0]
    k = len(first)
    for s in seqs[1:]:
        limit = min(k, len(s))
        i = 0
        while i < limit and first[i] == s[i]:
            i += 1
        k = i
        if k == 0:
            return ()
    return first[:k]


def _extract_expr_prefix(
    e: Any,
    *,
    shared: bool,
    memo: Memo,
    anchor_heads: dict[Any, Any] | None = None,
) -> _PrefixInfo:
    """Extract a single sound ``_PrefixInfo`` from a ``PathExpr``."""
    if not isinstance(e, PathExpr):
        return _WILD
    head = e.head
    if isinstance(head, Root):
        anchor: Any = ("root", head.anchor)
        segs: list[str] = []
        rem_min = 0
        exact = True
        collect_lit = True
        if anchor_heads is not None:
            anchor_heads.setdefault(anchor, head)
    elif isinstance(head, _Rel):
        anchor = ("rel",)
        segs = []
        rem_min = 0
        exact = True
        collect_lit = True
        if anchor_heads is not None:
            anchor_heads.setdefault(anchor, head)
    elif isinstance(head, HeadParam):
        if not shared:
            return _WILD
        dk = _value_key(head.param.default) if head.param.has_default else ("none",)
        anchor = ("head", _key(head, memo), dk)
        segs = []
        rem_min = 0
        exact = False
        collect_lit = True
        if anchor_heads is not None:
            anchor_heads.setdefault(anchor, head)
    elif isinstance(head, Deferred):
        op = head.op
        if op == "relative_to":
            # pathlib's relative_to is always relative (anchor "").
            anchor = ("rel",)
            if anchor_heads is not None:
                anchor_heads.setdefault(anchor, REL)
            return _PrefixInfo(anchor, (), _seg_min(e.parts), False)
        if op in _NAME_OPS:
            dinfo = _extract_expr_prefix(
                head.base, shared=shared, memo=memo, anchor_heads=anchor_heads
            )
            if dinfo.anchor is None:
                return _WILD
            tail_min = _seg_min(e.parts)
            if dinfo.rem_min >= 1:
                return _PrefixInfo(
                    dinfo.anchor, dinfo.segs, dinfo.rem_min + tail_min, False
                )
            if dinfo.segs:
                return _PrefixInfo(dinfo.anchor, dinfo.segs[:-1], 1 + tail_min, False)
            return _PrefixInfo(dinfo.anchor, (), tail_min, False)
        if op == "parent":
            dinfo = _extract_expr_prefix(
                head.base, shared=shared, memo=memo, anchor_heads=anchor_heads
            )
            if dinfo.anchor is None:
                return _WILD
            if dinfo.exact:
                anchor = dinfo.anchor
                segs = list(dinfo.segs[:-1]) if dinfo.segs else []
                rem_min = 0
                exact = True
                collect_lit = True
            else:
                tail_min = _seg_min(e.parts)
                if dinfo.rem_min >= 1:
                    return _PrefixInfo(
                        dinfo.anchor, dinfo.segs, dinfo.rem_min - 1 + tail_min, False
                    )
                if dinfo.segs:
                    return _PrefixInfo(dinfo.anchor, dinfo.segs[:-1], tail_min, False)
                return _PrefixInfo(dinfo.anchor, (), tail_min, False)
        elif op == "join" and isinstance(head.arg, PathExpr):
            if _anchors(head.arg) != frozenset({""}):
                return _WILD
            dinfo = _extract_expr_prefix(
                head.base, shared=shared, memo=memo, anchor_heads=anchor_heads
            )
            if dinfo.anchor is None:
                return _WILD
            ainfo = _extract_expr_prefix(
                head.arg, shared=shared, memo=memo, anchor_heads=anchor_heads
            )
            if dinfo.exact:
                anchor = dinfo.anchor
                segs = list(dinfo.segs + ainfo.segs)
                rem_min = ainfo.rem_min
                exact = ainfo.exact
                collect_lit = ainfo.exact
            else:
                return _PrefixInfo(
                    dinfo.anchor,
                    dinfo.segs,
                    dinfo.rem_min + ainfo.rem_min + _seg_min(e.parts),
                    False,
                )
        else:
            return _WILD
    else:
        return _WILD

    parts = e.parts
    if collect_lit:
        for i, part in enumerate(parts):
            if isinstance(part, Seg) and part.literal is not None:
                segs.append(part.literal)
            else:
                exact = False
                rem_min = _seg_min(parts[i:])
                break
    else:
        rem_min += _seg_min(parts)
    return _PrefixInfo(anchor, tuple(segs), rem_min, exact)


def _extract_prefixes(
    e: Any,
    *,
    shared: bool,
    memo: Memo,
    anchor_heads: dict[Any, Any] | None = None,
) -> tuple[_PrefixInfo, ...]:
    """Extract sound prefix entries for a ``PathExpr`` or ``PathUnion``."""
    alts = _alternatives(e)
    if len(alts) == 1:
        return (
            _extract_expr_prefix(
                alts[0], shared=shared, memo=memo, anchor_heads=anchor_heads
            ),
        )
    infos = [
        _extract_expr_prefix(a, shared=shared, memo=memo, anchor_heads=anchor_heads)
        for a in alts
    ]
    if any(info.anchor is None for info in infos):
        return (_WILD,)
    dedup: list[_PrefixInfo] = []
    seen: set[tuple[Any, tuple[str, ...], bool]] = set()
    for info in infos:
        sig = (info.anchor, info.segs, info.exact)
        if sig not in seen:
            seen.add(sig)
            dedup.append(info)
    if len(dedup) <= _MAX_UNION_PREFIXES:
        return tuple(dedup)
    # Collapse per anchor to the longest common literal prefix when large.
    by_anchor: dict[Any, list[_PrefixInfo]] = {}
    for info in dedup:
        by_anchor.setdefault(info.anchor, []).append(info)
    if len(by_anchor) > _MAX_UNION_PREFIXES:
        return (_WILD,)
    return tuple(
        _PrefixInfo(
            anchor,
            _lcp([x.segs for x in group]),
            min(x.rem_min for x in group),
            False,
        )
        for anchor, group in by_anchor.items()
    )


def _prefixes_compatible(
    ea: tuple[_PrefixInfo, ...], eb: tuple[_PrefixInfo, ...]
) -> bool:
    """Whether any entry in ``ea`` may touch a path covered by any entry in ``eb``."""
    for a in ea:
        aa = a.anchor
        if aa is None:
            return True
        ha = _is_head_anchor(aa)
        sa = a.segs
        la = len(sa)
        for b in eb:
            ab = b.anchor
            if ab is None:
                return True
            if aa == ab:
                sb = b.segs
                k = la if la < len(sb) else len(sb)
                if sa[:k] == sb[:k]:
                    return True
            elif ha or _is_head_anchor(ab):
                return True
    return False


def _struct_key(x: Any, cache: dict[int, tuple[Any, Any]]) -> Any:
    """Full structural key preserving parameter types, choices, defaults, and specs.

    Used to memoize ``Analysis`` instances and ``_exists`` queries without relying
    on Python object identity. Falls back to object identity for unhashable or
    custom values.
    """
    if isinstance(x, (str, int, float, bool, bytes, type(None))):
        return ("v", type(x), x, repr(x) if isinstance(x, float) else None)
    oid = id(x)
    hit = cache.get(oid)
    if hit is not None and hit[0] is x:
        return hit[1]
    alts = getattr(x, "alternatives", None)
    if alts is not None:
        key: Any = ("union", tuple(_struct_key(a, cache) for a in alts))
    elif isinstance(x, PathExpr):
        key = (
            "expr",
            _struct_key(x.head, cache),
            tuple(_struct_key(p, cache) for p in x.parts),
        )
    elif isinstance(x, Param):
        choices = (
            None
            if x.choices is None
            else tuple(sorted((_value_key(c) for c in x.choices), key=repr))
        )
        default = _value_key(x.default) if x.has_default else ("none",)
        key = ("param", x.name, x.kind, _value_key(x.type), choices, default)
    elif isinstance(x, tuple):
        key = ("tuple", tuple(_struct_key(p, cache) for p in x))
    elif dataclasses.is_dataclass(x) and not isinstance(x, type):
        key = (
            type(x),
            tuple(
                _struct_key(getattr(x, f.name), cache) for f in dataclasses.fields(x)
            ),
        )
    else:
        key = _value_key(x)
    cache[oid] = (x, key)
    return key


class _AnchorTrie:
    """Prefix trie over literal segment tuples for a single anchor."""

    __slots__ = ("all_indices", "root")

    def __init__(self) -> None:
        self.root: list[Any] = [[], {}]  # [stop_indices, children_dict]
        self.all_indices: list[int] = []

    def add(self, segs: tuple[str, ...], idx: int) -> None:
        self.all_indices.append(idx)
        node = self.root
        for s in segs:
            children = node[1]
            nxt = children.get(s)
            if nxt is None:
                nxt = [[], {}]
                children[s] = nxt
            node = nxt
        node[0].append(idx)

    def collect_compatible(self, segs: tuple[str, ...], out: list[int]) -> None:
        """Append indices whose prefix is a prefix of, or extends, ``segs``."""
        node = self.root
        if node[0]:
            out.extend(node[0])
        for s in segs:
            nxt = node[1].get(s)
            if nxt is None:
                return
            node = nxt
            if node[0]:
                out.extend(node[0])
        # All strict descendants of the node matching full ``segs``.
        children = node[1]
        if children:
            stack = list(children.values())
            while stack:
                cur = stack.pop()
                if cur[0]:
                    out.extend(cur[0])
                if cur[1]:
                    stack.extend(cur[1].values())


class _PrefixIndex:
    """Multi-anchor prefix trie supporting path-touching and missing-ancestor queries."""

    def __init__(self, *, cross_anchor_all: bool = False) -> None:
        self.cross_anchor_all = cross_anchor_all
        self.by_anchor: dict[Any, _AnchorTrie] = {}
        self.anchor_missing: dict[Any, list[int]] = {}
        self.wild: list[int] = []
        self.head_all: list[int] = []
        self.all_indices: list[int] = []
        self._size = 0
        self._stamp: list[int] = []
        self._gen = 0

    def add(
        self, idx: int, entries: Sequence[tuple[Any | None, tuple[str, ...], bool]]
    ) -> None:
        """Insert item ``idx`` with entries ``(anchor, segs, missing_anchor)``."""
        self.all_indices.append(idx)
        if idx >= self._size:
            self._size = idx + 1
        seen_anchor: set[Any] = set()
        seen_head = False
        seen_wild = False
        for anchor, segs, missing_anchor in entries:
            if anchor is None:
                if not seen_wild:
                    self.wild.append(idx)
                    seen_wild = True
                continue
            if missing_anchor:
                bucket = self.anchor_missing.setdefault(anchor, [])
                if anchor not in seen_anchor:
                    bucket.append(idx)
                    seen_anchor.add(anchor)
                # Ensure cross-anchor visibility for this anchor too.
                trie = self.by_anchor.get(anchor)
                if trie is None:
                    trie = _AnchorTrie()
                    self.by_anchor[anchor] = trie
                trie.all_indices.append(idx)
            else:
                trie = self.by_anchor.get(anchor)
                if trie is None:
                    trie = _AnchorTrie()
                    self.by_anchor[anchor] = trie
                trie.add(segs, idx)
            if not seen_head and _is_head_anchor(anchor):
                self.head_all.append(idx)
                seen_head = True

    def finalize(self) -> None:
        self._stamp = [0] * self._size

    def query(
        self,
        entries: Sequence[tuple[Any | None, tuple[str, ...], bool]],
        *,
        min_idx: int = 0,
    ) -> list[int]:
        """Return sorted unique candidate indices compatible with ``entries``."""
        if not self.all_indices:
            return []
        for anchor, _, missing_anchor in entries:
            if anchor is None or (self.cross_anchor_all and missing_anchor):
                if min_idx == 0:
                    return list(self.all_indices)
                return [i for i in self.all_indices if i >= min_idx]

        # Fast path: single anchor matching the query, no wildcards, no missing-anchor bucket.
        if (
            len(entries) == 1
            and not self.wild
            and not self.anchor_missing
            and len(self.by_anchor) == 1
            and entries[0][0] in self.by_anchor
        ):
            anchor, segs, _ = entries[0]
            trie = self.by_anchor.get(anchor)
            if trie is None:
                return []
            raw: list[int] = []
            trie.collect_compatible(segs, raw)
            if min_idx > 0:
                raw = [i for i in raw if i >= min_idx]
            if len(raw) > 1:
                raw.sort()
            return raw

        self._gen += 1
        gen = self._gen
        stamp = self._stamp
        out: list[int] = []

        def emit(items: list[int]) -> None:
            for i in items:
                if i >= min_idx and stamp[i] != gen:
                    stamp[i] = gen
                    out.append(i)

        if self.wild:
            emit(self.wild)

        scratch: list[int] = []
        for anchor, segs, missing_anchor in entries:
            if self.cross_anchor_all:
                if missing_anchor:
                    emit(self.all_indices)
                    break
                for other_a, other_trie in self.by_anchor.items():
                    if other_a != anchor:
                        emit(other_trie.all_indices)
                am = self.anchor_missing.get(anchor)
                if am:
                    emit(am)
                trie = self.by_anchor.get(anchor)
                if trie is not None:
                    scratch.clear()
                    trie.collect_compatible(segs, scratch)
                    if scratch:
                        emit(scratch)
            else:
                trie = self.by_anchor.get(anchor)
                if trie is not None:
                    scratch.clear()
                    trie.collect_compatible(segs, scratch)
                    if scratch:
                        emit(scratch)
                if _is_head_anchor(anchor):
                    for other_a, other_trie in self.by_anchor.items():
                        if other_a != anchor:
                            emit(other_trie.all_indices)
                elif self.head_all:
                    emit(self.head_all)

        if len(out) > 1:
            out.sort()
        return out


class EffectGraph:
    """What a set of named steps declare they do to their paths, related
    before any binding (see the module docstring).

    ``shared=True`` (the default) gives a parameter name one value across
    every step; ``shared=False`` relates every binding of one step to every
    binding of another, as when steps run with bindings of their own.
    ``builtin_values=True`` assumes bound values are of builtin types, which
    proves more paths apart (`wend.relate`). ``thorough=True`` relates each
    pair as ``relate(..., thorough=True)`` does, settling more of what the
    rules leave ``"unknown"`` at a cost of up to seconds a pair.

    ``existing`` names paths (expressions or strings) that exist before the
    pipeline runs and that no step deletes: no step makes them, or a
    directory above them, as a missing parent. Without it, any directory
    above a created path may be missing, except the anchor (``/`` or the
    working directory). A step that may delete one of them, or a directory
    above it, raises ValueError.
    """

    def __init__(
        self,
        steps: Mapping[str, Step],
        *,
        shared: bool = True,
        builtin_values: bool = False,
        thorough: bool = False,
        existing: Iterable[PathExpr | str] = (),
        _index: bool = True,
    ) -> None:
        self.steps: dict[str, Step] = dict(steps)
        self.shared = shared
        self.builtin_values = builtin_values
        self.thorough = thorough
        self.existing: list[PathExpr] = [
            e if isinstance(e, PathExpr) else P(e) for e in existing
        ]
        self.ports: list[Port] = [
            Port(name, e.name, e.expr, e.verbs)
            for name, step in self.steps.items()
            for e in step.effects()
        ]
        self.unassigned: list[Port] = [p for p in self.ports if not p.verbs]
        self._use_index = _index
        self._struct_cache: dict[int, tuple[Any, Any]] = {}
        self._expr_key_cache: dict[int, tuple[Any, Any]] = {}
        self._analyses: dict[tuple[Any, Any], Analysis] = {}
        self._exists_cache: dict[Any, bool] = {}
        self._memo = Memo(builtin_values)
        # A path given as existing, as a port of no step: what obligations
        # name as the fact that it exists.
        self._given = [Port("", "existing", e, frozenset()) for e in self.existing]
        self._memo.reserve(
            n
            for p in (*self.ports, *self._given)
            for x in _alternatives(p.expr)
            for n in x.param_names
        )
        self._anchor_heads: dict[Any, Any] = dict(_LIT_ANCHOR_HEADS)
        self._index = {
            id(p): self._index_key(p.expr) for p in (*self.ports, *self._given)
        }
        self._prefixes: dict[int, tuple[_PrefixInfo, ...]] = {
            id(p): _extract_prefixes(
                p.expr,
                shared=self.shared,
                memo=self._memo,
                anchor_heads=self._anchor_heads,
            )
            for p in (*self.ports, *self._given)
        }
        self._path_entries: dict[
            int, tuple[tuple[Any | None, tuple[str, ...], bool], ...]
        ] = {
            pid: tuple((info.anchor, info.segs, False) for info in infos)
            for pid, infos in self._prefixes.items()
        }
        self._prune_stats: dict[str, int] = {
            "total_pairs": 0,
            "candidate_pairs": 0,
            "skipped_pairs": 0,
            "total_parent_pairs": 0,
            "candidate_parent_pairs": 0,
        }
        suppliers = [p for p in self.ports if p.supplies]
        deleters = [p for p in self.ports if p.deletes]
        inputs = [p for p in self.ports if p.is_input or p.observes]
        for e in self.existing:
            for d in deleters:
                a = self._analysis(d.expr, e)
                if a("same") != "never" or a("contains") != "never":
                    raise ValueError(
                        f"{d} may delete {e.pattern} or a directory above it, so"
                        " it cannot be given as existing"
                    )

        # A declared path covers what lies below it (it may be a directory),
        # so two ports touch when their paths are one, or one is inside the
        # other: every link asks all three.
        self.edges: list[Dependency] = []
        self.hazards: list[Hazard] = []
        self.conflicts: list[Conflict] = []
        joined: set[tuple[int, int]] = set()
        unknown = [p for p in self.unassigned if not p.observes]
        changers = [p for p in self.ports if p.supplies or p.deletes] + unknown
        inputs_only = [r for r in inputs if not (r.supplies or r.deletes)]
        makers = suppliers + unknown
        checking = {id(p) for p in suppliers if p.checks_creation}
        # A step that requires a path to exist (or to be readable or listable)
        # fails while a directory above that path is missing, and so makes
        # nothing below it: where that directory is the one two creations
        # share, neither can make it for the other (§15.4).
        present = {
            s: [p for p in self.ports if p.step == s and p.requires & _PRESENT]
            for s in self.steps
        }

        if self._use_index:
            self._build_indexed(
                suppliers,
                deleters,
                inputs,
                inputs_only,
                unknown,
                changers,
                makers,
                checking,
                present,
                joined,
            )
        else:
            self._build_bruteforce(
                suppliers,
                deleters,
                inputs,
                inputs_only,
                unknown,
                changers,
                makers,
                checking,
                present,
                joined,
            )
        self._prune_stats["skipped_pairs"] = (
            self._prune_stats["total_pairs"] - self._prune_stats["candidate_pairs"]
        )

    def _build_path_trie(self, ports: Sequence[Port]) -> _PrefixIndex:
        idx = _PrefixIndex(cross_anchor_all=False)
        for i, p in enumerate(ports):
            idx.add(i, self._path_entries[id(p)])
        idx.finalize()
        return idx

    def _parent_entries_for(
        self, p: Port, cache: dict[tuple[Any, tuple[str, ...]], bool]
    ) -> tuple[tuple[Any | None, tuple[str, ...], bool], ...]:
        """Compute missing-ancestor trie entries for ``p`` under ``self.existing``."""
        if not isinstance(p.expr, PathExpr):
            return ((None, (), False),)
        vp = _view(p.expr, self._memo)
        if isinstance(vp.head, Deferred):
            return ((None, (), False),)
        out: list[tuple[Any | None, tuple[str, ...], bool]] = []
        for info in self._prefixes[id(p)]:
            anchor = info.anchor
            if anchor is None:
                return ((None, (), False),)
            if not self._exists_prefix(anchor, (), cache):
                out.append((anchor, (), True))
                continue
            segs = info.segs
            miss: tuple[str, ...] | None = None
            for j in range(len(segs)):
                sub = segs[: j + 1]
                if not self._exists_prefix(anchor, sub, cache):
                    miss = sub
                    break
            out.append((anchor, miss if miss is not None else segs, False))
        return tuple(out)

    def _exists_prefix(
        self,
        anchor: Any,
        segs: tuple[str, ...],
        cache: dict[tuple[Any, tuple[str, ...]], bool],
    ) -> bool:
        key = (anchor, segs)
        hit = cache.get(key)
        if hit is not None:
            return hit
        if not segs and not _is_head_anchor(anchor):
            cache[key] = True
            return True
        if not self.existing:
            cache[key] = False
            return False
        head = self._anchor_heads[anchor]
        expr = PathExpr(head, tuple(Seg((s,)) for s in segs))
        val = self._exists(expr)
        cache[key] = val
        return val

    def _build_indexed(
        self,
        suppliers: list[Port],
        deleters: list[Port],
        inputs: list[Port],
        inputs_only: list[Port],
        unknown: list[Port],
        changers: list[Port],
        makers: list[Port],
        checking: set[int],
        present: dict[str, list[Port]],
        joined: set[tuple[int, int]],
    ) -> None:
        stats = self._prune_stats
        stats["total_pairs"] += len(inputs) * len(suppliers)
        stats["total_pairs"] += len(inputs) * len(deleters)
        stats["total_pairs"] += len(changers) * (len(changers) - 1) // 2
        stats["total_pairs"] += len(unknown) * len(inputs_only)

        # Edges: inputs × suppliers
        sup_trie = self._build_path_trie(suppliers)
        for c in inputs:
            vias = [v for v in ("read", "list") if v in c.verbs]
            cands = sup_trie.query(self._path_entries[id(c)])
            stats["candidate_pairs"] += len(cands)
            for j in cands:
                p = suppliers[j]
                for via in vias:
                    pair = (c, p) if via == "read" else (p, c)
                    self._link(Dependency, pair, producer=p, consumer=c, via=via)
                if not vias and p.step != c.step:
                    self._link(
                        Dependency,
                        (c, p),
                        parent="contains",
                        producer=p,
                        consumer=c,
                        via="exists",
                    )

        # Hazards: inputs × deleters
        del_trie = self._build_path_trie(deleters)
        for c in inputs:
            cands = del_trie.query(self._path_entries[id(c)])
            stats["candidate_pairs"] += len(cands)
            for j in cands:
                d = deleters[j]
                if d.step == c.step:
                    continue
                self._link(Hazard, (c, d), reader=c, deleter=d)

        # Conflicts via="path": changers × changers (upper triangle)
        chg_trie = self._build_path_trie(changers)
        for n, x in enumerate(changers):
            cands = chg_trie.query(self._path_entries[id(x)], min_idx=n + 1)
            stats["candidate_pairs"] += len(cands)
            for j in cands:
                y = changers[j]
                if x.step == y.step:
                    continue
                if self._link(Conflict, (x, y), first=x, second=y):
                    joined.add((id(x), id(y)))

        # Conflicts via="path": unknown × inputs_only
        if unknown and inputs_only:
            in_trie = self._build_path_trie(inputs_only)
            for u in unknown:
                cands = in_trie.query(self._path_entries[id(u)])
                stats["candidate_pairs"] += len(cands)
                for j in cands:
                    r = inputs_only[j]
                    if r.step != u.step:
                        self._link(Conflict, (u, r), first=u, second=r)

        # Conflicts via="parent": makers × makers where at least one checks creation.
        stats["total_parent_pairs"] += len(makers) * (len(makers) - 1) // 2
        if not checking:
            return
        prefix_exists_cache: dict[tuple[Any, tuple[str, ...]], bool] = {}
        parent_entries = [
            self._parent_entries_for(m, prefix_exists_cache) for m in makers
        ]
        parent_trie = _PrefixIndex(cross_anchor_all=True)
        for i, ent in enumerate(parent_entries):
            parent_trie.add(i, ent)
        parent_trie.finalize()

        cand_pairs: list[tuple[int, int]] = []
        for i, x in enumerate(makers):
            if id(x) not in checking:
                continue
            for j in parent_trie.query(parent_entries[i]):
                if j == i:
                    continue
                y = makers[j]
                if id(y) in checking and j < i:
                    continue  # emitted when visiting j
                lo, hi = (i, j) if i < j else (j, i)
                cand_pairs.append((lo, hi))
        if len(cand_pairs) > 1:
            cand_pairs.sort()
        stats["candidate_parent_pairs"] += len(cand_pairs)

        for lo, hi in cand_pairs:
            x, y = makers[lo], makers[hi]
            if x.step == y.step or (id(x), id(y)) in joined:
                continue
            missing, parent = self._shared_parent(x.expr, y.expr)
            if missing and parent is not None:
                missing = not any(
                    self._analysis(parent, p.expr)("contains") == "always"
                    for p in (*present[x.step], *present[y.step])
                )
            if missing:
                a = self._analysis(x.expr, y.expr)
                self.conflicts.append(
                    Conflict(
                        "unknown",
                        a,
                        (),
                        first=x,
                        second=y,
                        via="parent",
                        parent=parent,
                    )
                )

    def _build_bruteforce(
        self,
        suppliers: list[Port],
        deleters: list[Port],
        inputs: list[Port],
        inputs_only: list[Port],
        unknown: list[Port],
        changers: list[Port],
        makers: list[Port],
        checking: set[int],
        present: dict[str, list[Port]],
        joined: set[tuple[int, int]],
    ) -> None:
        stats = self._prune_stats
        for c in inputs:
            vias = [v for v in ("read", "list") if v in c.verbs]
            for p in suppliers:
                stats["total_pairs"] += 1
                stats["candidate_pairs"] += 1
                for via in vias:
                    pair = (c, p) if via == "read" else (p, c)
                    self._link(Dependency, pair, producer=p, consumer=c, via=via)
                if not vias and p.step != c.step:
                    self._link(
                        Dependency,
                        (c, p),
                        parent="contains",
                        producer=p,
                        consumer=c,
                        via="exists",
                    )

        for c in inputs:
            for d in deleters:
                stats["total_pairs"] += 1
                stats["candidate_pairs"] += 1
                if d.step == c.step:
                    continue
                self._link(Hazard, (c, d), reader=c, deleter=d)

        for n, x in enumerate(changers):
            for y in changers[n + 1 :]:
                stats["total_pairs"] += 1
                stats["candidate_pairs"] += 1
                if x.step == y.step:
                    continue
                if self._link(Conflict, (x, y), first=x, second=y):
                    joined.add((id(x), id(y)))
        for u in unknown:
            for r in inputs_only:
                stats["total_pairs"] += 1
                stats["candidate_pairs"] += 1
                if r.step != u.step:
                    self._link(Conflict, (u, r), first=u, second=r)

        for n, x in enumerate(makers):
            for y in makers[n + 1 :]:
                stats["total_parent_pairs"] += 1
                if id(x) not in checking and id(y) not in checking:
                    continue
                stats["candidate_parent_pairs"] += 1
                if x.step == y.step or (id(x), id(y)) in joined:
                    continue
                missing, parent = self._shared_parent(x.expr, y.expr)
                if missing and parent is not None:
                    missing = not any(
                        self._analysis(parent, p.expr)("contains") == "always"
                        for p in (*present[x.step], *present[y.step])
                    )
                if missing:
                    a = self._analysis(x.expr, y.expr)
                    self.conflicts.append(
                        Conflict(
                            "unknown",
                            a,
                            (),
                            first=x,
                            second=y,
                            via="parent",
                            parent=parent,
                        )
                    )

    def _index_key(self, e: Any) -> tuple[Any, tuple[str, ...]] | None:
        """The head (with its default, if any) and the literal segments after
        it, up to the first part that is not one; None for a path whose head
        cannot be compared this way."""
        if not isinstance(e, PathExpr) or isinstance(e.head, Deferred):
            return None
        if not self.shared and not isinstance(e.head, (Root, _Rel)):
            return None
        head: Any = _key(e.head, self._memo)
        if isinstance(e.head, HeadParam) and e.head.param.has_default:
            head = (head, _value_key(e.head.param.default))
        literal = []
        for part in e.parts:
            if not (isinstance(part, Seg) and part.literal is not None):
                break
            literal.append(part.literal)
        return head, tuple(literal)

    def _apart(self, a: Port, b: Port) -> bool:
        """Whether two ports are apart by their static prefixes alone: compatible
        anchors/heads, and two different literal segments at one position
        (without building an analysis)."""
        if self._use_index:
            return not _prefixes_compatible(
                self._prefixes[id(a)], self._prefixes[id(b)]
            )
        ka, kb = self._index[id(a)], self._index[id(b)]
        if ka is None or kb is None or ka[0] != kb[0]:
            return False
        k = min(len(ka[1]), len(kb[1]))
        return ka[1][:k] != kb[1][:k]

    def _expr_key(self, e: Any) -> Any:
        oid = id(e)
        hit = self._expr_key_cache.get(oid)
        if hit is not None and hit[0] is e:
            return hit[1]
        key = _struct_key(e, self._struct_cache)
        self._expr_key_cache[oid] = (e, key)
        return key

    def _analysis(self, a: Any, b: Any) -> Analysis:
        if self._use_index:
            key: tuple[Any, Any] = (self._expr_key(a), self._expr_key(b))
        else:
            key = (id(a), id(b))
        if key not in self._analyses:
            self._analyses[key] = Analysis(
                a,
                b,
                shared=self.shared,
                builtin_values=self.builtin_values,
                thorough=self.thorough,
                memo=self._memo,
            )
        return self._analyses[key]

    def _link(
        self,
        kind: type[Dependency] | type[Hazard] | type[Conflict],
        pair: tuple[Port, Port],
        *,
        parent: How | None = None,
        **ports: Any,
    ) -> Dependency | Hazard | Conflict | None:
        """Link ``pair`` by the relations of their paths. ``parent`` names a
        relation by which the first port's path holds a directory the
        second's step may make as a missing parent: it counts as "unknown"
        at most, and not at all when that path is known to exist."""
        if self._apart(*pair):
            return None
        a, b = pair
        analysis = self._analysis(a.expr, b.expr)
        answers: list[tuple[How, Certainty]] = []
        found: list[Certainty] = []
        for how in _TOUCH:
            c: Certainty = analysis(how)
            if how == parent and c != "never":
                c = "never" if self._exists(a.expr) else "unknown"
            answers.append((how, c))
            found.append(c)
            if c == "always":
                break
        certainty = either(*found)
        if certainty == "never":
            return None
        link = kind(certainty, analysis, tuple(answers), **ports)
        if isinstance(link, Dependency):
            self.edges.append(link)
        elif isinstance(link, Hazard):
            self.hazards.append(link)
        else:
            self.conflicts.append(link)
        return link

    def _exists(self, e: Any) -> bool:
        """Whether ``e`` exists throughout the pipeline: an anchor (``/`` or
        the working directory), or at or above a path given as existing."""
        if not isinstance(e, PathExpr):
            return False
        if not e.parts and isinstance(e.head, (Root, _Rel)):
            return True
        if self._use_index:
            ek = self._expr_key(e)
            hit = self._exists_cache.get(ek)
            if hit is not None:
                return hit
            val = False
            for x in self.existing:
                a = self._analysis(x, e)
                if a("same") == "always" or a("inside") == "always":
                    val = True
                    break
            self._exists_cache[ek] = val
            return val
        for x in self.existing:
            a = self._analysis(x, e)
            if a("same") == "always" or a("inside") == "always":
                return True
        return False

    def _shared_parent(self, a: Any, b: Any) -> tuple[bool, PathExpr | None]:
        """Whether a directory above both ``a`` and ``b`` (whose paths do not
        touch) may be missing; and the deepest such directory, when the
        structure says which one it is."""
        if not (isinstance(a, PathExpr) and isinstance(b, PathExpr)):
            return True, None
        # A changed name lies where its base's does (`wend.relate`'s view).
        a, b = _view(a, self._memo), _view(b, self._memo)
        k = _common(a, b, self.shared, self._memo)
        if k is None:
            return True, None
        ra, rb = a.parts[k:], b.parts[k:]
        if not ra or not rb:
            return True, None
        # The paths part at the first remaining part: two segments that render
        # different text on every run, or the last segment of each.
        bad = _conflicting_defaults(a, b) if self.shared else frozenset()
        if not (isinstance(ra[0], Seg) and isinstance(rb[0], Seg)):
            return True, None
        if not (
            len(ra) == len(rb) == 1
            or _apart_segments(ra[0], rb[0], self.shared, bad, self._memo)
            or self._never_one(ra[0], rb[0])
        ):
            return True, None
        parent = PathExpr(a.head, a.parts[:k])
        return not self._exists(parent), parent

    def _never_one(self, x: Seg, y: Seg) -> bool:
        """Whether two segments render different text on every run by what
        their values may be (§15.5): ``{table}``, of a few choices, is never
        ``manifest.jsonl``."""
        a, b = PathExpr(REL, (x,)), PathExpr(REL, (y,))
        found = overlaps(a, b, shared=self.shared, builtin_values=self.builtin_values)
        return found.verdict == "no"

    # -- reading the graph ---------------------------------------------------------

    def dependencies(self, *, certain: bool = False) -> dict[str, set[str]]:
        """For each step, the steps whose writes it may read or list.

        ``certain=True`` keeps the dependencies that hold on every run (under
        which both steps' paths render). Use the default, which also counts
        those that hold on some runs or are not ruled out, to decide what may
        run independently."""
        deps: dict[str, set[str]] = {s: set() for s in self.steps}
        for e in self.edges:
            if certain and e.certainty != "always":
                continue
            if e.producer.step != e.consumer.step:
                deps[e.consumer.step].add(e.producer.step)
        return deps

    def _after(self, *, certain: bool = False) -> dict[str, set[str]]:
        """For each step, the steps it must follow: those it may depend on,
        and the readers of what it deletes."""
        after = self.dependencies(certain=certain)
        for h in self.hazards:
            if h.reader.step != h.deleter.step:
                if not certain or h.certainty == "always":
                    after[h.deleter.step].add(h.reader.step)
        return after

    def order(self) -> list[str] | None:
        """The steps in an order where each follows every step it may depend
        on, and every deleter follows the readers of what it deletes; ties
        keep the order the steps were given in.

        Every link counts, whatever its certainty: a dependency that holds
        on some runs, or that is only not ruled out, orders the steps as one
        that holds on every run does. None if these links form a cycle:
        `cycles` lists the cycles, and ``cycles(certain=True)`` those made of
        links that hold on every run, which no binding avoids. Conflicts do
        not order steps: which writer wins is the caller's choice, and a port
        that declares no verbs is kept apart from others (`stages`) but not
        ordered."""
        stages = self._layers(self._after())
        return None if stages is None else [s for stage in stages for s in stage]

    def stages(self) -> list[list[str]] | None:
        """The steps in groups that may run at the same time: each group
        follows every step it may depend on, and no two steps in a group
        are joined by any link, whatever its certainty. None if the steps
        form a cycle (see `order`).

        That two steps share a stage means their *declared* effects cannot
        interfere, with parents not declared made idempotently
        (docs/SEMANTICS.md §15.4). It is no promise about what a step's code
        does beyond its declarations."""
        layers = self._layers(self._after())
        if layers is None:
            return None
        clash: dict[str, set[str]] = {s: set() for s in self.steps}
        for c in self.conflicts:
            if c.first.step != c.second.step:
                clash[c.first.step].add(c.second.step)
                clash[c.second.step].add(c.first.step)
        out: list[list[str]] = []
        for layer in layers:
            groups: list[list[str]] = []
            for s in layer:
                for g in groups:
                    if not clash[s] & set(g):
                        g.append(s)
                        break
                else:
                    groups.append([s])
            out.extend(groups)
        return out

    def _layers(self, after: dict[str, set[str]]) -> list[list[str]] | None:
        done: set[str] = set()
        left = list(self.steps)
        layers: list[list[str]] = []
        while left:
            ready = [s for s in left if after[s] - {s} <= done]
            if not ready:
                return None
            layers.append(ready)
            done.update(ready)
            left = [s for s in left if s not in done]
        return layers

    def independent(self, x: str, y: str) -> bool:
        """Whether no link joins steps ``x`` and ``y``: no dependency, hazard
        or conflict between them holds always, sometimes, or is even not
        ruled out. Their declared paths, compared as strings, then never
        meet nor nest where either one writes, deletes, or has no known
        effect, and no creation check of one depends on a directory the
        other may make. Independent steps may run in either order, or at
        once, so far as their declarations go: a step's code may touch paths
        it does not declare, and two spellings of one file are two paths
        here."""
        return not self.links(x, y)

    def links(
        self, x: str, y: str | None = None
    ) -> list[Dependency | Hazard | Conflict]:
        """The dependencies, hazards and conflicts between ``x`` and ``y``, in
        either direction; with ``y`` omitted, every one involving ``x``."""

        def steps(link: Dependency | Hazard | Conflict) -> set[str]:
            if isinstance(link, Dependency):
                return {link.producer.step, link.consumer.step}
            if isinstance(link, Hazard):
                return {link.reader.step, link.deleter.step}
            return {link.first.step, link.second.step}

        return [
            link
            for link in [*self.edges, *self.hazards, *self.conflicts]
            if (x in steps(link) if y is None else steps(link) == {x, y})
        ]

    def explain(self, x: str, y: str | None = None) -> list[str]:
        """One sentence per link between ``x`` and ``y`` (or involving ``x``):
        which port relates to which, how surely, and an example when one is
        known."""
        return [_sentence(link) for link in self.links(x, y)]

    def cycles(self, *, certain: bool = False) -> list[list[str]]:
        """Groups of two or more steps that must each run, through the
        others, before themselves, by the dependencies and hazards `order`
        follows. When there is one, `order` and `stages` are None.

        ``certain=True`` keeps the links that hold on every run (under which
        their paths render): a cycle among them is unavoidable. A cycle found
        only without it is possible, not proved: it rests on a link that
        holds on some runs, or is only not ruled out, so it may depend on the
        bindings, as with ``shared=False``, where a step that reads ``{day}``
        and writes ``{day}`` of another run is one."""
        after = self._after(certain=certain)
        return [c for c in _sccs(after) if len(c) > 1]

    def self_loops(self) -> list[Dependency]:
        """Dependencies from a step to itself: it may read what it writes."""
        return [e for e in self.edges if e.producer.step == e.consumer.step]

    def external_inputs(self) -> list[Port]:
        """Inputs no step writes: the paths the pipeline needs from outside."""
        fed = {id(e.consumer) for e in self.edges}
        return [p for p in self.ports if p.is_input and id(p) not in fed]

    def terminal_outputs(self) -> list[Port]:
        """Paths written that no step reads: the pipeline's results."""
        used = {id(e.producer) for e in self.edges}
        return [p for p in self.ports if p.supplies and id(p) not in used]

    def obligations(
        self, schedule: Sequence[str] | Sequence[Sequence[str]] | None = None
    ) -> list[Obligation]:
        """For every atom each port requires, what it relies on (`Obligation`),
        when the steps run by ``schedule``: an order of step names, or groups
        (as `stages` gives) whose steps may interleave in any way. The default
        is `stages`. Raises ValueError if the steps form a cycle and no
        schedule is given.

        A run knows an atom of a path from the moment a check of it passes
        (a step's precondition, or its postcondition once it completes) until
        a declared mutation that may touch the path. A fact is of the paths
        the relation proves the same on every run, or proves below a path
        known to exist (which then exists, as a directory), or above one known
        absent. Static identity is not freshness: a fact about one spelling
        holds of another only while no step that may run in between declares
        a change to either, and only under `ASSUMPTIONS`."""
        groups = self._schedule(schedule)
        # A path given as existing exists throughout: no step may delete it
        # or a directory above it (the constructor refuses one that may).
        given = [_Fact("exists", p) for p in self._given]
        known: list[_Fact] = []
        lost: list[tuple[_Fact, Port]] = []
        out: list[Obligation] = []
        ports = {s: [p for p in self.ports if p.step == s] for s in self.steps}
        changers = {
            s: [p for p in ps if p.supplies or p.deletes or not (p.verbs or p.observes)]
            for s, ps in ports.items()
        }
        for group in groups:
            for s in group:
                # Another step of the group may run first: what it may change
                # is not known here.
                others = [m for o in group if o != s for m in changers[o]]
                here, gone = self._forget(known, others)
                for p in ports[s]:
                    for atom in sorted(p.requires):
                        out.append(
                            self._judge(p, atom, [*given, *here], [*lost, *gone])
                        )
            for s in group:
                for p in ports[s]:
                    known.extend(_Fact(a, p) for a in p.requires & _KEPT)
            for s in group:
                known, gone = self._forget(known, changers[s])
                lost.extend(gone)
            for s in group:
                others = [m for o in group if o != s for m in changers[o]]
                for p in ports[s]:
                    learned = [_Fact(a, p) for a in p.expr.declares.ensures & _KEPT]
                    kept, gone = self._forget(learned, others)
                    known.extend(kept)
                    lost.extend(gone)
        return out

    def _schedule(
        self, schedule: Sequence[str] | Sequence[Sequence[str]] | None
    ) -> list[list[str]]:
        if schedule is None:
            stages = self.stages()
            if stages is None:
                raise ValueError("the steps form a cycle: give a schedule")
            return stages
        groups = [[g] if isinstance(g, str) else list(g) for g in schedule]
        named = [s for g in groups for s in g]
        if sorted(named) != sorted(self.steps):
            raise ValueError("a schedule names every step once")
        return groups

    def _touches(self, a: Port, b: Port) -> bool:
        if self._apart(a, b):
            return False
        analysis = self._analysis(a.expr, b.expr)
        return any(analysis(how) != "never" for how in _TOUCH)

    def _forget(
        self, facts: list[_Fact], mutations: list[Port]
    ) -> tuple[list[_Fact], list[tuple[_Fact, Port]]]:
        """``facts`` split into those no mutation may change, and those one
        may, with the mutation."""
        kept, gone = [], []
        for f in facts:
            m = next((m for m in mutations if self._touches(f.port, m)), None)
            if m is None:
                kept.append(f)
            else:
                gone.append((f, m))
        return kept, gone

    def _holds(self, f: _Fact, p: Port, atom: str, *, certain: bool = True) -> bool:
        """Whether fact ``f`` makes ``atom`` true of ``p``'s path on every run
        under which both render; with ``certain=False``, on some run."""
        if self._apart(p, f.port):
            return False
        analysis = self._analysis(p.expr, f.port.expr)

        def proved(how: How) -> bool:
            answer = analysis(how)
            return answer == "always" if certain else answer != "never"

        if atom in (f.atom, *_IMPLIES.get(f.atom, ())) and proved("same"):
            return True
        # A path below p's exists: p exists, as a directory.
        if (
            atom in ("exists", "dir")
            and f.atom in ("exists", *_IMPLIES)
            and proved("contains")
        ):
            return True
        # p's path is below an absent one: it is absent too.
        return atom == "absent" and f.atom == "absent" and proved("inside")

    def _judge(
        self,
        p: Port,
        atom: str,
        known: list[_Fact],
        lost: list[tuple[_Fact, Port]],
    ) -> Obligation:
        if atom not in _KEPT:
            return Obligation(p, atom, "external")
        for f in known:
            if self._holds(f, p, atom):
                return Obligation(p, atom, "discharged", f.port)
        excluded = [b if atom == a else a for a, b in _EXCLUSIVE if atom in (a, b)]
        if atom in ("file", "dir") and any(self._holds(f, p, "exists") for f in known):
            excluded.append("dir" if atom == "file" else "file")
        for other in excluded:
            for f in known:
                if self._holds(f, p, other):
                    return Obligation(p, atom, "refuted", f.port)
        for other in excluded:
            for f in known:
                if self._holds(f, p, other, certain=False):
                    return Obligation(p, atom, "at risk", f.port)
        for f, m in reversed(lost):
            if self._holds(f, p, atom):
                return Obligation(p, atom, "at risk", m)
        return Obligation(p, atom, "external")

    def compare(self, records: Iterable[Any]) -> dict[str, list[tuple[str, str]]]:
        """Observed lineage (the `wend.lineage.Record` objects a `Ledger`
        writes) against the declarations. A record names its step by
        ``operation`` (``repr(step)``, as `Ledger.run` records it).

        Returns ``undeclared``: observed dependencies (a record's input was a
        record's output) between steps the graph proves apart, which means a
        declaration is wrong or incomplete; and ``unobserved``: dependencies
        declared to hold on every run that no record shows (informational: a
        run need not exercise them). Raises ValueError if two steps have one
        repr, since their records would be indistinguishable."""
        names: dict[str, str] = {}
        for n, s in self.steps.items():
            if repr(s) in names:
                raise ValueError(
                    f"steps {names[repr(s)]!r} and {n!r} declare the same paths, so a"
                    " record (which names its step by repr) cannot tell them apart"
                )
            names[repr(s)] = n
        records = list(records)
        made_by = {r.path: names.get(r.operation) for r in records}
        observed: set[tuple[str, str]] = set()
        for r in records:
            consumer = names.get(r.operation)
            for path, _ in r.inputs:
                producer = made_by.get(path)
                if producer is not None and consumer is not None:
                    observed.add((producer, consumer))
        deps = self.dependencies()
        undeclared = sorted(
            (p, c) for p, c in observed if p != c and p not in deps.get(c, set())
        )
        certain = self.dependencies(certain=True)
        unobserved = sorted(
            (p, c) for c, ps in certain.items() for p in ps if (p, c) not in observed
        )
        return {"undeclared": undeclared, "unobserved": unobserved}

    def __repr__(self) -> str:
        counts = ", ".join(
            _count(n, *words)
            for n, words in (
                (len(self.steps), ("step", "steps")),
                (len(self.edges), ("dependency", "dependencies")),
                (len(self.hazards), ("hazard", "hazards")),
                (len(self.conflicts), ("conflict", "conflicts")),
            )
        )
        return f"EffectGraph({counts})"


def _count(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def _sentence(link: Dependency | Hazard | Conflict) -> str:
    phrase = _PHRASE[link.certainty]
    how = link._how()
    if isinstance(link, Dependency):
        p, c = link.producer, link.consumer
        if link.via == "exists":
            if how == "contains":
                text = (
                    f"{c} requires {c.expr.pattern} to exist, which {p} may make as"
                    f" a missing directory above {p.expr.pattern}, {phrase}"
                )
            else:
                text = (
                    f"{c} requires {_WHAT[how]} {p} writes to exist, {phrase}:"
                    f" {_paths(c, p)}"
                )
        elif link.via == "list":
            # ``how`` is the written path's, relative to the listed one.
            listed, written = c.expr.pattern, p.expr.pattern
            if how == "contains":
                text = (
                    f"{c} lists {listed}, inside {written}, which {p} writes, {phrase}"
                )
            else:
                text = f"{c} lists {listed}, where {p} writes {written}, {phrase}"
        else:
            text = f"{c} reads {_WHAT[how]} {p} writes, {phrase}: {_paths(c, p)}"
    elif isinstance(link, Hazard):
        r, d = link.reader, link.deleter
        verb = "reads" if "read" in r.verbs else "lists"
        text = (
            f"{d} deletes {_WHAT[_INVERSE[how]]} {r} {verb}, {phrase}, so {r.step}"
            f" runs first: {_paths(r, d)}"
        )
    else:
        x, y = link.first, link.second
        if link.via == "parent":
            where = "a directory above both"
            if link.parent is not None:
                where = link.parent.pattern
            if x.checks_creation and y.checks_creation:
                return (
                    f"{x} and {y} each check they may create a path below {where},"
                    f" which either may make if it is missing: what each check"
                    f" finds depends on whether the other has, {phrase}:"
                    f" {_paths(x, y)}"
                )
            checker, other = (x, y) if x.checks_creation else (y, x)
            return (
                f"{other} may make {where} if it is missing, and {checker} checks"
                f" it may create {checker.expr.pattern}, which depends on whether"
                f" {where} exists, {phrase}: {_paths(x, y)}"
            )
        if not x.verbs or not y.verbs:
            u, o = (x, y) if not x.verbs else (y, x)
            text = (
                f"{u} declares no verbs nor that its path exists, so it is kept"
                f" apart from {o}, which may touch its path, {phrase}: {_paths(x, y)}"
            )
        elif x.supplies != y.supplies:
            w, d = (x, y) if x.supplies else (y, x)
            rel = how if d is x else _INVERSE[how]  # the deleted path's
            text = f"{d} deletes {_WHAT[rel]} {w} writes, {phrase}: {_paths(w, d)}"
        else:
            verb = "write" if x.supplies else "delete"
            if how == "same":
                text = f"{x} and {y} {verb} one path, {phrase}: {_paths(x, y)}"
            else:
                inner, outer = (x, y) if how == "inside" else (y, x)
                text = (
                    f"{inner} {verb}s inside what {outer} {verb}s, {phrase}:"
                    f" {_paths(x, y)}"
                )
    ex = link.example()
    if ex is not None:
        bindings = {**ex.a_bindings, **ex.b_bindings}
        shown = ", ".join(f"{k}={v!r}" for k, v in sorted(bindings.items()))
        rendered = (
            ex.a_path if ex.a_path == ex.b_path else f"{ex.a_path} and {ex.b_path}"
        )
        text += f" (e.g. {shown}: {rendered})" if shown else f" (e.g. {rendered})"
    return text


def _paths(x: Port, y: Port) -> str:
    if x.expr.pattern == y.expr.pattern:
        return x.expr.pattern
    return f"{x.expr.pattern} and {y.expr.pattern}"


def _sccs(graph: Mapping[str, set[str]]) -> list[list[str]]:
    """Tarjan's strongly connected components, each sorted."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    on: set[str] = set()
    out: list[list[str]] = []
    counter = 0

    def visit(v: str) -> None:
        nonlocal counter
        index[v] = low[v] = counter
        counter += 1
        stack.append(v)
        on.add(v)
        for w in sorted(graph.get(v, ())):
            if w not in index:
                visit(w)
                low[v] = min(low[v], low[w])
            elif w in on:
                low[v] = min(low[v], index[w])
        if low[v] == index[v]:
            comp = []
            while True:
                w = stack.pop()
                on.discard(w)
                comp.append(w)
                if w == v:
                    break
            out.append(sorted(comp))

    for v in sorted(graph):
        if v not in index:
            visit(v)
    return out


__all__ = [
    "ASSUMPTIONS",
    "Certainty",
    "Conflict",
    "Dependency",
    "EffectGraph",
    "Example",
    "Hazard",
    "Obligation",
    "Port",
    "Relation",
    "relate",
]

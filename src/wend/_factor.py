"""Factoring a set of path patterns into products of small vocabularies.

Inferred layouts repeat one another: ``..._bold.json`` beside
``..._bold.nii.gz``, ``ses-meg/`` beside ``ses-mri/``. Each repetition is a
pattern written again with one stretch of text changed. `factor` rewrites a
set of patterns as fewer *families*: a pattern with *slots*, each ranging over
a finite vocabulary of texts, standing for one pattern per combination.

It is exact. A family's combinations are all patterns of the input, and each
input pattern belongs to one family:

- Two families that differ in one slot only, one ranging over ``A`` and the
  other over ``B``, are together the family ranging over ``A | B`` there.
  Every merge is of this kind (a stretch of text counts as a slot of one text),
  so a product is only ever claimed when all of it was there. This is the
  consensus step of Quine and McCluskey's minimisation, on slots of many values
  instead of bits.
- Patterns merge only when their labels are equal, so a property the label
  carries (for `wend.infer`, the kind and the cardinality) holds of each member.
- Members are proved to share no path: by their literal text, or by
  `wend.relate`. A path therefore has as many readings in the families as in
  the patterns. ``{stem}.gz`` and ``{stem}.tar.gz`` stay apart, since one
  family of both would read ``a.tar.gz`` twice.

What to merge is decided by description length, counted in symbols. A pattern
costs one symbol for each word, punctuation mark, field, slot and ``/``, and
one for being an entry. A vocabulary costs its symbols and one for being
declared, *once*, however many families range over it. `factor` greedily takes
the merge that removes the most symbols until none removes any, and then
splits a vocabulary that is a product itself where that is shorter. So a slot has
to pay for its vocabulary by the text it saves, and a vocabulary in use
elsewhere is cheaper than a new one. A slot replaces every occurrence of its
text when that merges more (``ses-{ses}/..._ses-{ses}_scans.tsv``).

A family keeps some text or a field besides its slot: a list of unrelated
names (``LICENSE``, ``uv.lock``) is no family.
"""

from __future__ import annotations

import heapq
import re
from collections import Counter, defaultdict
from collections.abc import Hashable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from itertools import product
from typing import Any, NamedTuple

from ._expr import REL, Field, Part, PathExpr, Seg, Splice, _norm
from ._params import Param
from ._relate import relate


_WORD = re.compile(r"[^\W_]+|.", re.DOTALL)
_KEY = re.compile(r"(?:^|[^A-Za-z0-9])([A-Za-z]+)[-=]$")


class _Var(NamedTuple):
    """A field or a SubPath: its number by first appearance, and its form."""

    number: int
    form: tuple[Any, ...]


class _Slot(NamedTuple):
    """A slot: its number by first appearance, and its vocabulary, sorted."""

    number: int
    texts: tuple[str, ...]


# A pattern is a tuple of symbols: words and punctuation (str), "/" between
# segments (no literal text holds one), fields and slots. `_CUT` marks the
# place where the patterns of a group differ.
type _Symbols = tuple[str | _Var | _Slot | None, ...]
_CUT = None


@dataclass(frozen=True)
class Family:
    """``expr`` with the parameters ``slots`` ranging over their choices.

    ``members`` gives, for each combination of the slots' values, the position
    of the input pattern it stands for. A pattern that merged with no other is
    a family without slots.
    """

    expr: PathExpr
    slots: tuple[str, ...]
    members: dict[tuple[str, ...], int]


def words(text: str) -> list[str]:
    """The symbols of literal text: words of letters and digits, and marks."""
    return _WORD.findall(text)


def _is_word(s: Any) -> bool:
    return isinstance(s, str) and s[0].isalnum()


def _is_splice(s: Any) -> bool:
    return isinstance(s, _Var) and s.form[-1] == "splice"


def _symbols(e: PathExpr) -> _Symbols | None:
    """``e`` as symbols, or None when it is not a plain relative pattern."""
    if e.head != REL:
        return None
    index: dict[str, int] = {}
    out: list[str | _Var | _Slot | None] = []

    def var(p: Param, *form: Any) -> _Var:
        choices = None if p.choices is None else tuple(sorted(map(repr, p.choices)))
        shown = (p.kind.name, repr(p.type), choices, *form)
        return _Var(index.setdefault(p.name, len(index)), shown)

    for i, part in enumerate(e.parts):
        if i:
            out.append("/")
        if isinstance(part, Splice):
            out.append(var(part.param, "splice"))
            continue
        for piece in part.pieces:
            if isinstance(piece, str):
                out += words(piece)
            elif isinstance(piece.source, Param) and piece.static_spec is not None:
                form = (piece.role, piece.conversion, piece.static_spec)
                out.append(var(piece.source, *form))
            else:
                return None
    return tuple(out)


def _numbered(symbols: Iterable[Any]) -> _Symbols:
    """``symbols`` with their slots numbered by first appearance."""
    index: dict[int, int] = {}
    return tuple(
        _Slot(index.setdefault(s.number, len(index)), s.texts)
        if isinstance(s, _Slot)
        else s
        for s in symbols
    )


def _slots(symbols: _Symbols) -> list[_Slot]:
    """The distinct slots, in order."""
    return sorted({s for s in symbols if isinstance(s, _Slot)})


def _cuts(symbols: _Symbols) -> Iterator[tuple[_Symbols, tuple[str, ...]]]:
    """Each way to cut one place out of a pattern, with the texts cut.

    The place is a slot, or a stretch of literal text within a segment that
    begins and ends with a word or at the segment's ends: at one occurrence,
    and at all of them. A field never binds ``.`` or ``..``, so neither does
    a slot.
    """
    n = len(symbols)
    for slot in _slots(symbols):
        yield _numbered(_CUT if s == slot else s for s in symbols), slot.texts

    def opens(i: int) -> bool:
        return _is_word(symbols[i]) or i == 0 or symbols[i - 1] == "/"

    def closes(j: int) -> bool:  # the stretch ends before j
        return _is_word(symbols[j - 1]) or j == n or symbols[j] == "/"

    def literal(i: int) -> bool:
        return isinstance(symbols[i], str) and symbols[i] != "/"

    done: set[_Symbols] = set()
    for i in range(n):
        if not (literal(i) and opens(i)):
            continue
        j = i
        while j < n and literal(j):
            j += 1
            if not closes(j):
                continue
            stretch = symbols[i:j]
            text = "".join(map(str, stretch))
            if text in (".", ".."):
                continue
            yield _numbered((*symbols[:i], _CUT, *symbols[j:])), (text,)
            if stretch in done:
                continue
            done.add(stretch)
            size, k, places, out = j - i, 0, 0, []
            while k < n:
                if symbols[k : k + size] == stretch and opens(k) and closes(k + size):
                    out.append(_CUT)
                    places, k = places + 1, k + size
                else:
                    out.append(symbols[k])
                    k += 1
            if places > 1:
                yield _numbered(out), (text,)


def _vocabulary_cost(texts: tuple[str, ...]) -> int:
    return 1 + sum(len(words(t)) for t in texts)


def cost(patterns: Iterable[PathExpr], slots: Iterable[Param] = ()) -> int:
    """The description length of patterns in symbols.

    ``slots`` are the parameters whose choices are vocabularies to declare;
    each distinct vocabulary counts once.
    """
    total = 0
    for e in patterns:
        symbols = _symbols(e)
        if symbols is None:
            raise ValueError(f"{e.pattern!r} is not a plain relative pattern")
        total += 1 + len(symbols)
    declared = {tuple(sorted(p.choices or ())) for p in slots}
    return total + sum(map(_vocabulary_cost, declared))


def _expr(
    symbols: _Symbols, like: PathExpr, slot: Any, rename: dict[int, str] | None = None
) -> PathExpr:
    """The expression of ``symbols``, with the fields of the pattern ``like``.

    ``slot(s)`` is the text or the parameter standing for slot ``s``. Slots
    take the place of text only, so the fields come in ``like``'s order.
    ``rename`` names the fields by their number.
    """
    fields = iter(
        [
            piece
            for part in like.parts
            for piece in ([part] if isinstance(part, Splice) else part.pieces)
            if not isinstance(piece, str)
        ]
    )

    def named(p: Param, index: int) -> Param:
        name = p.name if rename is None else rename[index]
        return p if name == p.name else replace(p, name=name)

    parts: list[Part] = []
    pieces: list[Any] = []

    def close() -> None:
        if pieces:
            # A parameter alone in a segment is a path operand there.
            if len(pieces) == 1 and isinstance(pieces[0], Param):
                parts.append(Seg((Field(pieces[0], role="segment"),)))
            else:
                texts = [Field(p) if isinstance(p, Param) else p for p in pieces]
                parts.append(Seg(_norm(texts)))
            pieces.clear()

    for s in symbols:
        if s == "/":
            close()
        elif isinstance(s, _Var):
            f = next(fields)
            if isinstance(f, Splice):
                parts.append(Splice(named(f.param, s.number)))
            else:
                assert isinstance(f, Field) and isinstance(f.source, Param)
                pieces.append(replace(f, source=named(f.source, s.number)))
        else:
            pieces.append(s if isinstance(s, str) else slot(s))
    close()
    return PathExpr(REL, tuple(parts))


def _written(symbols: _Symbols, texts: Mapping[Any, str]) -> _Symbols:
    """``symbols`` with the slots (or the cut) in ``texts`` replaced by text."""
    return tuple(w for s in symbols for w in (words(texts[s]) if s in texts else (s,)))


def _apart(a: str, b: str) -> bool:
    """Neither text begins with the other, so no text begins with both."""
    return not a.startswith(b) and not b.startswith(a)


class _Ends(NamedTuple):
    """What every name at one place begins with, and ends with (reversed)."""

    head: str
    tail: str
    literal: bool


def _ends(key: _Symbols, text: str) -> _Ends | None:
    """The literal ends of the segment ``key`` cuts first, with ``text`` there.

    None when paths may hold that segment at several depths, between two
    SubPaths, so that two patterns' names there are not the same name.
    """
    segments: list[list[Any]] = [[]]
    for s in key:
        if s == "/":
            segments.append([])
        else:
            segments[-1].append(s)
    at = next(i for i, seg in enumerate(segments) if _CUT in seg)
    deep = [i for i, seg in enumerate(segments) if any(map(_is_splice, seg))]
    if deep and deep[0] < at < deep[-1]:
        return None
    # "/" is in no name, so it can stand for a field here.
    name = "".join(
        text if s is _CUT else s if isinstance(s, str) else "/" for s in segments[at]
    )
    return _Ends(name.partition("/")[0], name.rpartition("/")[2][::-1], "/" not in name)


class _Factoring:
    """The state of `factor`: families, and the groups that could merge.

    A group is the families that become one pattern when one place is cut out
    of each. ``saving`` depends on the group's families and on which
    vocabularies are declared, so a change to either puts it up again
    (`_touch`); older entries in the heap are recognised by their number.
    """

    def __init__(self, patterns: Sequence[PathExpr], labels: Sequence[Hashable]):
        self.patterns = patterns
        self.families: dict[int, tuple[_Symbols, Hashable]] = {}
        self.like: dict[int, PathExpr] = {}  # a member of each family
        self.used: Counter[tuple[str, ...]] = Counter()  # families per vocabulary
        self.groups: dict[Any, dict[int, tuple[str, ...]]] = defaultdict(dict)
        self.heeds: dict[tuple[str, ...], set[Any]] = defaultdict(set)
        self.version: Counter[Any] = Counter()
        self.heap: list[tuple[int, int, str, int, Any]] = []
        self.next = 0
        changed: set[Any] = set()
        for e, label in zip(patterns, labels, strict=True):
            symbols = _symbols(e)
            if symbols is not None:
                self._add(symbols, label, e, changed)
        self._touch(changed)

    def _add(
        self, symbols: _Symbols, label: Hashable, like: PathExpr, changed: set[Any]
    ) -> None:
        i, self.next = self.next, self.next + 1
        self.families[i], self.like[i] = (symbols, label), like
        for texts in {s.texts for s in _slots(symbols)}:
            self.used[texts] += 1
            changed |= self.heeds[texts]
        for key, texts in _cuts(symbols):
            self.groups[label, key][i] = texts
            changed.add((label, key))

    def _drop(self, i: int, changed: set[Any]) -> None:
        symbols, label = self.families.pop(i)
        for texts in {s.texts for s in _slots(symbols)}:
            self.used[texts] -= 1
            changed |= self.heeds[texts]
        for key, _ in _cuts(symbols):
            self.groups[label, key].pop(i, None)
            changed.add((label, key))

    def _touch(self, groups: Iterable[Any]) -> None:
        for g in groups:
            self.version[g] += 1
            saving = self._saving(g)
            if saving > 0:
                entry = (-saving, -len(self.groups[g]), repr(g), self.version[g], g)
                heapq.heappush(self.heap, entry)

    def _saving(self, g: Any) -> int:
        """The symbols that merging group ``g`` removes."""
        members, (_, key) = self.groups[g], g
        if len(members) < 2:
            return 0
        if not any(isinstance(s, (_Var, _Slot)) or _is_word(s) for s in key):
            return 0  # nothing in common but a place
        merged = tuple(sorted(t for texts in members.values() for t in texts))
        if len(set(merged)) < len(merged):
            return 0  # patterns that differ in the names of their fields only
        before, uses = 0, Counter[tuple[str, ...]]()
        for i in members:
            symbols, _ = self.families[i]
            before += 1 + len(symbols)
            uses.update({s.texts for s in _slots(symbols)})
        after = {s.texts for s in _slots(key)} | {merged}
        for texts in uses.keys() | after:
            self.heeds[texts].add(g)
        # A vocabulary other families use is declared before and after.
        own = {texts for texts, n in uses.items() if self.used[texts] == n}
        new = {t for t in after if self.used[t] == uses[t]}
        before += sum(map(_vocabulary_cost, own))
        return before - (1 + len(key) + sum(map(_vocabulary_cost, new)))

    def _separable(self, g: Any) -> list[int]:
        """The families of group ``g`` whose members share no path, largest
        vocabulary first, leaving out each that may meet one before it."""
        members, (_, key) = self.groups[g], g
        ends = {t: _ends(key, t) for texts in members.values() for t in texts}
        like = self.like[min(members)]
        # The other slots stay free, on each side apart: whatever they are.
        free = {
            s: Param(f" {s.number}", type=str, choices=frozenset(s.texts))
            for s in _slots(key)
        }

        def expr(text: str) -> PathExpr:
            return _expr(_written(key, {_CUT: text}), like, free.__getitem__)

        def disjoint(a: str, b: str) -> bool:
            ea, eb = ends[a], ends[b]
            if ea is not None and eb is not None:
                if ea.literal and eb.literal:
                    return True  # two names
                if _apart(ea.head, eb.head) or _apart(ea.tail, eb.tail):
                    return True
            # Inferred fields bind the builtin values that matching reads.
            meet = relate(expr(a), expr(b), shared=False, builtin_values=True).same
            return meet == "never"

        kept: list[int] = []
        for i in sorted(members, key=lambda i: (-len(members[i]), members[i])):
            if all(
                disjoint(a, b) for k in kept for a in members[k] for b in members[i]
            ):
                kept.append(i)
        return kept

    def _split(self) -> bool:
        """Replace slots whose vocabulary is itself a product, where shorter.

        Merging many patterns at once can leave a slot over ``{a.c, a.h, b.c,
        b.h}``. The families stand for the same patterns afterwards.
        """
        changed: set[Any] = set()
        for i, (symbols, label) in list(self.families.items()):
            best: tuple[int, _Symbols] | None = None
            for slot in _slots(symbols):
                for left, middle, right in _products(slot.texts):
                    new = len(symbols)  # numbers no slot has
                    pair = (_Slot(new, left), *middle, _Slot(new + 1, right))
                    split = tuple(
                        w for s in symbols for w in (pair if s == slot else (s,))
                    )
                    old = {s.texts for s in _slots(symbols)}
                    now = {s.texts for s in _slots(split)}
                    gone = {t for t in old - now if self.used[t] == 1}
                    come = {t for t in now - old if not self.used[t]}
                    saving = len(symbols) - len(split)
                    saving += sum(map(_vocabulary_cost, gone))
                    saving -= sum(map(_vocabulary_cost, come))
                    if saving > 0 and (best is None or saving > best[0]):
                        best = saving, _numbered(split)
            if best is not None:
                like = self.like[i]
                self._drop(i, changed)
                self._add(best[1], label, like, changed)
        self._touch(changed)
        return bool(changed)

    def run(self) -> None:
        self._merge()
        while self._split():
            self._merge()

    def _merge(self) -> None:
        while self.heap:
            *_, version, g = heapq.heappop(self.heap)
            if version != self.version[g]:
                continue
            members, (label, key) = self.groups[g], g
            kept = self._separable(g)
            if len(kept) < len(members):
                # The others may merge elsewhere, but never here.
                self.groups[g] = {i: members[i] for i in kept}
                self._touch([g])
                continue
            texts = tuple(sorted(t for ts in members.values() for t in ts))
            slot = _Slot(max((s.number for s in _slots(key)), default=-1) + 1, texts)
            like, changed = self.like[min(members)], set[Any]()
            for i in list(members):
                self._drop(i, changed)
            merged = _numbered(slot if s is _CUT else s for s in key)
            self._add(merged, label, like, changed)
            self._touch(changed)


def _products(
    texts: tuple[str, ...],
) -> Iterator[tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]]:
    """The ways ``texts`` are every ``a + middle + b`` for two vocabularies.

    They are found at the first or the last punctuation mark of a kind; the
    middle is that mark with the text around it that all of them share.
    """
    split = [words(t) for t in texts]
    for mark in sorted({w for w in split[0] if not _is_word(w)}):
        if not all(mark in ws for ws in split):
            continue
        for cut in (str.partition, str.rpartition):
            pairs = [cut(t, mark) for t in texts]
            left = sorted({a for a, _, _ in pairs})
            right = sorted({b for _, _, b in pairs})
            if min(len(left), len(right)) < 2 or len(left) * len(right) != len(texts):
                continue
            ends = [words(a)[::-1] for a in left]
            k, n = _shared(ends), _shared([words(b) for b in right])
            before = ends[0][:k][::-1]
            left = tuple(sorted("".join(ws[k:][::-1]) for ws in ends))
            after = words(right[0])[:n]
            right = tuple(sorted("".join(words(b)[n:]) for b in right))
            if all(t[:1].isalnum() and t[-1:].isalnum() for t in (*left, *right)):
                yield left, (*before, mark, *after), right


def _shared(texts: list[list[str]]) -> int:
    """How many words and marks all the texts begin with, leaving each a rest
    that begins with a word."""
    out = 0
    for k in range(1, min(map(len, texts))):
        if len({t[k - 1] for t in texts}) > 1:
            break
        if all(_is_word(t[k]) for t in texts):
            out = k
    return out


def _slot_name(symbols: _Symbols, slot: _Slot, kind: str) -> str:
    """A name for a slot from what stands around it: a file extension, the key
    of a ``key-value`` pair, the parent of a directory."""
    at = symbols.index(slot)
    start = at
    while start and symbols[start - 1] != "/":
        start -= 1
    end = at + 1 == len(symbols)
    if start == at and (end or symbols[at + 1] == "/"):  # a whole segment
        if end:
            return kind
        parent = symbols[start - 2] if start else None
        alone = start == 2 or symbols[start - 3 : start - 2] == ("/",)
        if isinstance(parent, str) and parent.isidentifier() and alone:
            return parent.lower()
        return "dir"
    if end and at > start and symbols[at - 1] == ".":
        return "ext"
    text = ""
    for s in reversed(symbols[start:at]):
        if not isinstance(s, str):
            break
        text = s + text
    key = _KEY.search(text)
    return key[1].lower() if key is not None else "part"


def factor(
    patterns: Sequence[PathExpr],
    labels: Sequence[Hashable],
    kinds: Sequence[str],
) -> list[Family]:
    """``patterns`` as families whose members have equal ``labels``.

    ``kinds`` ("file" or "dir") only name slots. The families' members
    partition the patterns' positions. One slot name means one vocabulary
    in all the families, and is no field's name.
    """
    state = _Factoring(patterns, labels)
    state.run()
    position: dict[Any, int] = {}
    alone = []
    for i, (e, label) in enumerate(zip(patterns, labels, strict=True)):
        symbols = _symbols(e)
        if symbols is None or (label, symbols) in position:
            alone.append(i)  # nothing merges with it (see `_saving`)
        else:
            position[label, symbols] = i
    found: list[tuple[_Symbols, dict[tuple[str, ...], int]]] = []
    for symbols, label in state.families.values():
        slots = _slots(symbols)
        if not slots:
            continue
        members = {}
        for combination in product(*(s.texts for s in slots)):
            written = _written(symbols, dict(zip(slots, combination, strict=True)))
            members[combination] = position.pop((label, written))
        found.append((symbols, members))
    out = [Family(patterns[i], (), {(): i}) for i in (*alone, *position.values())]
    # Name the slots in the order of the patterns.
    taken = {n for e in patterns for n in e.param_names}
    names: dict[tuple[tuple[str, ...], int], str] = {}
    for symbols, members in sorted(found, key=lambda f: min(f[1].values())):
        slots, first = _slots(symbols), min(members.values())
        name: dict[_Slot, str] = {}
        seen: Counter[tuple[str, ...]] = Counter()
        for s in slots:
            # Two slots of one pattern with one vocabulary need two names.
            which = (s.texts, seen[s.texts])
            seen[s.texts] += 1
            if which not in names:
                base = _slot_name(symbols, s, kinds[first])
                new, k = base, 2
                while new in taken:
                    new, k = f"{base}{k}", k + 1
                taken.add(new)
                names[which] = new
            name[s] = names[which]
        param = {s: Param(name[s], type=str, choices=frozenset(s.texts)) for s in slots}
        rename = _field_names(
            [list(patterns[i].params.values()) for i in sorted(members.values())]
        )
        expr = _expr(symbols, patterns[first], param.__getitem__, rename)
        out.append(Family(expr, tuple(name[s] for s in slots), members))
    return out


def _field_names(members: list[list[Param]]) -> dict[int, str]:
    """One name for each field of a family: its members' if they agree.

    A number named after the text before it (``f{f:03d}``, ``s{s:03d}``) has a
    name per member where that text is a slot; it becomes ``n``. Any other
    field takes its name in the first member.
    """
    fields = list(zip(*members, strict=True))
    agree = [len({p.name for p in ps}) == 1 for ps in fields]
    out = {k: ps[0].name for k, ps in enumerate(fields) if agree[k]}
    for index, ps in enumerate(fields):
        if index not in out:
            base = "n" if ps[0].type is int else ps[0].name
            new, k = base, 2
            while new in out.values():
                new, k = f"{base}{k}", k + 1
            out[index] = new
    return out

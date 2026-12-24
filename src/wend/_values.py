"""Relations over builtin values, behind
``relate(..., builtin_values=True, thorough=True)``.

`wend._languages` reads each use of a name as any text at all, since a value
of a type of its own may format as anything. Its bindings are then of values
made to measure, and most are of no builtin type. This module asks the same
automata a narrower question: what can the builtin values render?

**Texts, then values.** Each use of a parameter is read as the texts a
builtin value of its declared type can render *in that use* (`_texts`): as a
head, a ``SubPath``, a segment, or formatted with a conversion and spec. That
set may be too large, never too small, so where no path shows a relation, no
builtin binding does (``"never"``).

A path through the automaton gives each use a text. One value must render the
texts of all the uses of a name, in each use's own way. So the texts are read
back as values (`_inverse`), and a value counts only where wend's own checks
and formatting (`Use.show`) give each use its text back.

**Repeated uses.** Where the path's texts suit no one value, the name is held
to one value after another (`_Search.settle`). The candidates come from what
every use can emit on some path that shows the relation, shortest first
(`_Search.candidates`). Where those are finitely many, and each reads back as
finitely many values, they are all the values there are, and ruling out each
is a proof. Otherwise a search that finds nothing says nothing.

**Unsupported or cut short** is ``"undecided"``, never an answer: a dynamic
spec and whatever else `wend._languages` does not read, a name that only a
value of a declared type of another kind could render, a search past its
limits, or work past its budget.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from pathlib import PosixPath, PurePosixPath
from types import NoneType
from typing import Any

from . import _spec
from ._expr import (
    FORMAT_ERRORS,
    Field,
    PathExpr,
    format_field,
    head_value,
    seg_value,
    splice_value,
)
from ._languages import (
    ANCHORS,
    ANYTEXT,
    BELOW,
    CANON_SEG,
    FSPATH,
    HOWS,
    NAME_OK,
    NFA,
    NONDOT,
    NONEMPTY,
    SEGCHAR,
    SEP,
    SPLICE_SEG,
    TIED,
    Answer,
    Chars,
    Edge,
    Exhausted,
    Label,
    Side,
    Tok,
    Unsupported,
    _always,
    _counted_never,
    _lang,
    _path_text,
    _shared,
    _shows,
    _spend,
    _texts_of,
    _trim,
    but,
    chars,
    concat,
    empty,
    encode,
    nonempty,
    path,
    pick,
    product,
    star,
    tag,
    text,
    union,
    word,
)
from ._params import Kind, Param
from .errors import WendError


# The types a witness binds, those it would rather bind first, which a declared
# ``type`` may name here; and those a default may have. An untyped parameter
# takes pathlib paths too.
SCALARS = (str, int, float, bool, complex, NoneType)
TRUSTED = (*SCALARS, PurePosixPath, PosixPath)

DOMAIN = 64  # a parameter of more values than this is not enumerated
WIDEST = 64  # a wider (or more precise) spec narrows nothing
WORDS = 64  # texts read from the automaton for one name
POPS = 2048  # steps taken to find them
HOLDS = 64  # values a relation's search may hold names to, in all
SAMPLE = 8  # and how many to one name, where they are a sample of its values


class _Default:
    """Stands for a name left unbound, which renders its default."""

    def __repr__(self) -> str:
        return "DEFAULT"


DEFAULT = _Default()


# -- what a parameter accepts ----------------------------------------------------


def admits(p: Param) -> tuple[type, ...] | None:
    """The builtin types whose values ``p`` accepts, or None where ``p`` is
    *opaque*: it is declared with another type, or a choice or a default of
    another type stands beside the builtin values, and may format as
    anything. An opaque parameter's uses are read as any text."""
    if p.has_default and type(p.default) not in TRUSTED:
        return None
    if p.choices is not None and any(type(c) not in SCALARS for c in p.choices):
        return None
    if p.type is None:
        return TRUSTED
    out: list[type] = []
    for t in _spec._members(p.type):
        if not any(t is s for s in SCALARS):
            return None
        out.append(t)
        if t is int:
            out.append(bool)
    return tuple(dict.fromkeys(out))


def _twins(c: Any) -> list[Any]:
    """``c`` and the builtin numbers equal to it: ``value in choices`` admits
    each, and each renders its own way (``1``, ``1.0``, ``True``)."""
    if isinstance(c, str | None):
        return [c]
    try:
        z = complex(c)
    except OverflowError:  # an int no float holds
        return [c]
    if z != c:  # an int between floats, or a nan
        return [c]
    re = (0.0, -0.0) if z.real == 0 else (z.real,)
    im = (0.0, -0.0) if z.imag == 0 else (z.imag,)
    out: list[Any] = [c]
    if z.imag == 0:
        out += re
        if z.real.is_integer():
            out.append(int(z.real))
        if z.real in (0, 1):
            out.append(bool(z.real))
    out += [complex(x, y) for x in re for y in im]
    return out


def domain(p: Param) -> list[Any] | None:
    """Every builtin value ``p`` accepts, where they are few and known: its
    choices and the numbers equal to them, or the values of ``bool``. In an
    order no string hash sets, those a witness may bind first."""
    types = admits(p)
    if types is None:
        return None
    if p.choices is not None:
        found = [v for c in p.choices for v in _twins(c)]
    elif all(t in (bool, NoneType) for t in types):
        found = [
            v for t in types for v in ((None,) if t is NoneType else (False, True))
        ]
    else:
        return None
    values = {(type(v).__name__, repr(v)): v for v in found if type(v) in types}
    if len(values) > DOMAIN:
        return None
    order = {t.__name__: i for i, t in enumerate(TRUSTED)}
    return [values[k] for k in sorted(values, key=lambda k: (order[k[0]], k[1]))]


# -- what a use renders ------------------------------------------------------------


@dataclass(frozen=True)
class Use:
    """One use of a parameter: ``kind`` is ``"head"``, ``"splice"`` (a
    ``SubPath``), ``"field"`` (alone in a segment) or ``"text"``, with the
    text field's own conversion and spec."""

    param: Param
    kind: str
    field: Field | None = None

    @property
    def spec(self) -> str:
        return "" if self.field is None else self.field.static_spec or ""

    @property
    def conversion(self) -> str | None:
        return self.field.conversion if self.field is not None else None

    @property
    def is_path(self) -> bool:
        return self.kind in ("head", "splice")

    @property
    def plain(self) -> bool:
        """Whether it renders ``str(v)`` for a builtin value (SEMANTICS
        §15.3, 1)."""
        return self.kind == "field" or (
            self.kind == "text" and not self.spec and self.conversion in (None, "s")
        )

    @property
    def arbitrary(self) -> Any:
        """The shape `wend._languages` gives the use, where a value of a type
        of its own renders one text for each."""
        if self.kind == "text":
            return ("format", self.conversion, self.spec)
        return FSPATH

    def show(self, v: Any) -> str | None:
        """What wend renders here for ``v``, checked against the declaration,
        as the automaton spells it (a path's segments each end in ``/``);
        None where wend refuses it."""
        p = self.param
        if v is DEFAULT:
            v = p.default
        try:
            if self.kind == "head":
                return "".join(map(pick, encode(head_value(p, v))))
            if self.kind == "splice":
                return "".join(f"{s}/" for s in splice_value(p, v))
            if self.kind == "field":
                return seg_value(p, v)
            p.check(v)
            assert self.field is not None
            return format_field(self.field, v, self.spec)
        except (WendError, *FORMAT_ERRORS):
            return None

    def labels(self, shown: str) -> list[Label]:
        """The labels that spell ``shown``."""
        if self.kind != "head":
            return [chars(c) for c in shown]
        anchor = shown[: len(shown) - len(shown.lstrip("/"))]
        return [ANCHORS[anchor], *(chars(c) for c in shown[len(anchor) :])]


# -- the texts of each type under a spec -----------------------------------------------

DIGIT = chars("0123456789")
NOTHING = text("")
DIGITS = concat(word([DIGIT]), star(word([DIGIT])))


def _opt(n: NFA) -> NFA:
    return union(NOTHING, n)


def _at_least(k: int) -> NFA:
    """Any text of ``k`` characters or more."""
    return concat(word([SEGCHAR] * k), ANYTEXT)


def _at_most(k: int) -> NFA:
    out = word([SEGCHAR] * k)
    out.finals = set(range(k + 1))
    return out


@dataclass(frozen=True)
class _Number:
    """The texts of numbers before padding: those with no minus sign, which
    the spec may mark, and the magnitudes a minus sign may precede."""

    plus: NFA
    minus: NFA


def _padded(core: _Number, info: _spec.Spec, numeric: bool = True) -> NFA:
    """``core`` signed and padded as ``format`` does under ``info``. Too
    large only for ``^``, whose two sides are not held to balance."""
    mark = text(info.sign if info.sign in ("+", " ") else "")
    whole = union(concat(mark, core.plus), concat(text("-"), core.minus))
    if not info.width:
        return whole
    fill, align = info.padding(numeric)
    pad = star(text(fill)) if fill not in "/\x00" else NOTHING
    if align == "=":
        filled = union(concat(mark, pad, core.plus), concat(text("-"), pad, core.minus))
    else:
        filled = concat(
            pad if align in ">^" else NOTHING, whole, pad if align in "<^" else NOTHING
        )
    return union(
        product(filled, word([SEGCHAR] * info.width)),
        product(whole, _at_least(info.width + 1)),
    )


def _integers(kind: str) -> _Number:
    digits = _spec.INT_DIGITS[kind][0]
    positive = concat(word([chars(digits[1:])]), star(word([chars(digits)])))
    return _Number(union(text("0"), positive), positive)


def _reals(info: _spec.Spec | None) -> _Number:
    """Floats: fixed-point under ``f``, else as ``repr`` writes them."""
    if info is not None and info.type in ("f", "F"):
        places = 6 if info.precision is None else info.precision
        point = concat(text("."), word([DIGIT] * places)) if places else NOTHING
        finite = concat(_integers("d").plus, point)
        names = ("inf", "nan") if info.type == "f" else ("INF", "NAN")
    else:
        exponent = concat(text("e"), word([chars("+-"), DIGIT]), DIGITS)
        finite = union(
            concat(DIGITS, text("."), DIGITS),
            concat(word([DIGIT]), _opt(concat(text("."), DIGITS)), exponent),
        )
        names = ("inf", "nan")
    n = union(finite, *map(text, names))
    return _Number(n, n)


def _typed(t: type, info: _spec.Spec) -> NFA | None:
    """The texts ``format(v, spec)`` gives for ``v`` of type ``t`` (or more),
    under a spec that is not empty; None where this module does not say."""
    if t is str:
        if not info.str_formats:
            return empty()
        if info.precision is None:
            return _at_least(info.width or 0)
        return _padded(_Number(_at_most(info.precision), empty()), info, False)
    if t not in (int, bool, float, complex):
        return empty()  # None and paths take the empty spec alone
    if info.type == "s":
        return empty()
    if t in (int, bool):
        if info.type is None or info.type in _spec.INT_TYPES:
            if info.precision is not None or info.z:
                return empty()
            return None if info.alt else _padded(_integers(info.type or "d"), info)
        if info.type in ("c", "n"):
            return None
    elif info.type is not None and info.type in _spec.INT_TYPES | {"c"}:
        return empty()
    if t is complex:
        fill, align = info.padding(True)
        if fill == "0" or align == "=":
            return empty()
        if info.type not in ("f", "F") or info.alt:
            return None
        part = _reals(info)
        tail = concat(word([chars("+-")]), part.plus, text("j"))
        return _padded(_Number(concat(part.plus, tail), concat(part.plus, tail)), info)
    bare = info.type is None and info.precision is None
    if info.alt or not (bare or info.type in ("f", "F")):
        return None
    return _padded(_reals(info), info)


def _formatted(types: tuple[type, ...], spec: str) -> NFA:
    """The texts ``format(v, spec)`` gives for values of ``types`` (or more)."""
    if not spec:
        if str in types:
            return ANYTEXT
        plain = {
            int: _padded(_integers("d"), _EMPTY),
            float: _padded(_reals(None), _EMPTY),
            bool: union(text("True"), text("False")),
            NoneType: text("None"),
        }
        return union(*(plain.get(t, ANYTEXT) for t in types))
    info = _spec.parse_spec(spec)
    # A grouping option (which `Spec` does not wholly record), and a spec
    # that is not of the standard language: nothing is said of the text.
    if info is None or "," in spec or "_" in spec:
        return ANYTEXT
    if max(info.width or 0, info.precision or 0) > WIDEST:
        return ANYTEXT
    # Whatever the type, a result is never shorter than the width.
    wide = _at_least(info.width or 0)
    langs = [_typed(t, info) for t in types]
    return union(*(wide if n is None else n for n in langs))


_EMPTY = _spec.Spec(
    None, None, None, False, False, False, None, None, None, None
)  # no option set


def _quoted(q: str) -> NFA:
    inside = union(
        word([Chars(SEGCHAR.chars | {q, "\\"}, True)]), word([chars("\\"), SEGCHAR])
    )
    return concat(text(q), star(inside), text(q))


# A path whose value also renders whole in text or in a segment, which hold no
# separator: relative, and of one segment or none. (A SubPath has no anchor.)
FLAT = concat(
    _opt(word([ANCHORS[""]])),
    _opt(concat(NONEMPTY, word([SEP]))),
)

REPRS = union(  # what repr and ascii write of a builtin value, or more
    _quoted("'"),
    _quoted('"'),
    concat(word([chars("0123456789+-.()einfaj")]), ANYTEXT),
    text("True"),
    text("False"),
    text("None"),
    concat(word([chars("PW")]), ANYTEXT, text(")")),  # PurePosixPath('a'), ...
)


def _texts(use: Use, types: tuple[type, ...] | None) -> NFA:
    """Every text a builtin value of ``types`` renders in ``use``, or more;
    of an opaque parameter (``types`` None), any text the use may hold."""
    p = use.param
    if use.is_path:
        if types is not None and str not in types:
            return empty()  # neither a str nor a path
        if use.kind == "splice":
            return star(SPLICE_SEG)
        anchors = ("/", "//") if p.kind is Kind.ABSOLUTE else ("", "/", "//")
        return concat(union(*(word([ANCHORS[x]]) for x in anchors)), star(CANON_SEG))
    if use.kind == "field":
        return product(ANYTEXT if types is None else _formatted(types, ""), NAME_OK)
    if types is None:
        lang = ANYTEXT
    elif use.plain:
        lang = _formatted(types, "")
    elif use.conversion in ("r", "a") and not use.spec:
        lang = REPRS
    else:  # a conversion makes a str, which the spec then formats
        lang = _formatted((str,) if use.conversion else types, use.spec)
    assert use.field is not None
    dot_free, non_empty = use.field.facts
    if dot_free:
        lang = product(lang, star(word([NONDOT])))
    return product(lang, NONEMPTY) if non_empty else lang


# -- texts read back as values ------------------------------------------------------------


def _plainly(t: str, types: tuple[type, ...]) -> list[Any]:
    """The builtin values whose ``str`` is ``t``, a ``str`` first: all of
    them but pathlib paths, and what tells no value apart in a format (the
    sign of a nan). A path renders what the ``str`` does wherever wend takes
    it but under ``!r``, and an untyped parameter takes both."""
    out: list[Any] = []
    make: Any
    for make in SCALARS:
        if make not in types:
            continue
        if make in (bool, NoneType):
            out += [v for v in (True, False, None) if type(v) is make and str(v) == t]
            continue
        try:
            v = make(t)
        except ValueError, OverflowError:
            continue
        if str(v) == t:
            out.append(v)
    return out


def _inverse(use: Use, t: str) -> tuple[list[Any], bool]:
    """Values that render ``t`` in ``use``, and whether every builtin value
    that does renders, in every other use, what one of them renders there."""
    p, types = use.param, admits(use.param)
    if types is None:
        types, whole = SCALARS, False
    else:
        whole = True
    known = domain(p)
    if known is not None:
        return [v for v in known if use.show(v) == t], True
    if use.is_path:
        # A path spelt otherwise ("a//b", "./a") holds a separator, so it
        # renders in no text or segment, and renders alike as a path; but
        # "" and "." differ in text.
        found: list[Any] = [_path_text(t), *([""] if not t else [])]
    elif use.plain:
        found = _plainly(t, types)
    else:
        info = _spec.parse_spec(use.spec)
        if use.conversion == "s":
            cores = _spec.unpad(t, info, False)
            found = [v for core in cores for v in _plainly(core, types)]
            whole = False
        elif use.conversion is not None:
            found = _spec.invert(t, use.spec, use.conversion, None)
            whole = False
        else:
            found = [
                v
                for tt in SCALARS
                if tt in types
                for v in _spec.invert(t, use.spec, None, tt)
            ]
            # One int is written each way under an integer type padded with
            # zeros or spaces, and only an int (or a bool) is written so.
            whole = (
                whole
                and info is not None
                and info.padding(True) in (("0", "="), (" ", ">"))
                and (
                    info.type in _spec.INT_TYPES
                    or (info.type is None and set(types) <= {int, bool, NoneType})
                )
            )
    return [v for v in found if use.show(v) == t], whole


# -- a side read as builtin values --------------------------------------------------------


@dataclass
class Reader:
    """Reads each use of a side's parameters as builtin values render it,
    or as the one value its name is held to (`wend._languages.Side`)."""

    held: dict[str, Any] = field(default_factory=dict)
    flat: frozenset[str] = frozenset()  # names whose value holds no "/"
    uses: dict[Any, Use] = field(default_factory=dict)  # by the side's key

    def read(self, side: Side, p: Param, kind: str, f: Field | None = None) -> NFA:
        use = Use(p, kind, f)
        info = _spec.parse_spec(use.spec)
        if info is not None and max(info.width or 0, info.precision or 0) > 1000:
            raise Unsupported("a spec that writes over a thousand characters")
        types = admits(p)
        # Uses of one shape render one text (`Side`): for builtin values,
        # every plain use does, whatever its role.
        shape = ("plain",) if types is not None and use.plain else use.arbitrary
        key = side.key(p.name, shape, kind)
        self.uses[key] = use
        if p.name in self.held:
            values: list[Any] | None = [self.held[p.name]]
        else:
            values = domain(p)
        if values is None:
            lang = _texts(use, types)
            if p.name in self.flat and use.is_path:
                lang = product(lang, FLAT)
        else:
            shown = {t for v in values if (t := use.show(v)) is not None}
            lang = union(*(word(use.labels(t)) for t in sorted(shown)))
        return tag(lang, key)


# -- texts every use can emit ---------------------------------------------------------------


class _Lazy:
    """An automaton read by sets of states, each made when first reached. It
    is given trimmed: every state it holds lies on some word."""

    def __init__(self, n: NFA) -> None:
        self.n = n
        self._row: dict[frozenset[int], tuple[bool, list[tuple[Label, int]]]] = {}
        self._next: dict[tuple[frozenset[int], Label], frozenset[int]] = {}
        self.start = self._closed({self.n.start})

    def _closed(self, states: set[int]) -> frozenset[int]:
        out = self.n.closure(states)
        _spend(1 + len(out))
        return frozenset(out)

    def row(self, s: frozenset[int]) -> tuple[bool, list[tuple[Label, int]]]:
        """Whether ``s`` accepts, and the labels read from it."""
        if s not in self._row:
            es = [(lab, t) for x in s for lab, t, _ in self.n.edges[x] if lab]
            _spend(1 + len(es))
            self._row[s] = (bool(s & self.n.finals), es)
        return self._row[s]

    def step(self, s: frozenset[int], x: Label) -> frozenset[int]:
        """The states read from ``s`` by ``x``, one anchor or character."""
        if (s, x) not in self._next:
            _, es = self.row(s)
            _spend(1 + len(es))
            to = {t for lab, t in es if _holds(lab, x)}
            self._next[(s, x)] = self._closed(to) if to else frozenset()
        return self._next[(s, x)]

    def accepts(self, labels: list[Label]) -> bool:
        s = self.start
        for x in labels:
            s = self.step(s, x)
            if not s:
                return False
        return self.row(s)[0]


def _holds(lab: Label, x: Label) -> bool:
    if isinstance(lab, Tok) or isinstance(x, Tok):
        return lab == x
    return bool(lab & x)


def _emits(n: NFA, key: Any) -> _Lazy:
    """The texts the use ``key`` emits on the words of ``n`` (trimmed, so its
    states still lie on words once every other edge is silent)."""
    m = NFA(start=n.start, finals=set(n.finals))
    _spend(len(n.edges))
    for es in n.edges:
        row: list[Edge] = []
        for lab, t, fx in es:
            shown = next(
                (lab if how is None else how for k, how in fx if k == key), None
            )
            row.append((shown, t, ()))
        m.edges.append(row)
    return _Lazy(m)


def _common(ns: list[_Lazy]) -> tuple[list[str], bool]:
    """Texts every one of ``ns`` accepts, shortest first, and whether they
    are all there are: as many as are found going through each state often
    enough to find them all, or else a few times, which reaches further."""
    for often in (WORDS, 4):
        out, whole = _found(ns, often)
        if out or whole:
            break
    return out, whole


def _found(ns: list[_Lazy], often: int) -> tuple[list[str], bool]:
    """`_common`, each state gone through ``often`` times at most. A set of
    characters is tried by each character some label names, and one that none
    does."""
    out: dict[str, None] = {}
    whole = True
    todo = deque([(tuple(n.start for n in ns), "")])
    times: dict[tuple[frozenset[int], ...], int] = {}
    for _ in range(POPS):
        if not todo:
            return list(out), whole
        at, txt = todo.popleft()
        rows = [n.row(s) for n, s in zip(ns, at, strict=True)]
        if all(final for final, _ in rows):
            out[txt] = None
            if len(out) >= WORDS:
                break
        labels = [{lab for lab, _ in es} for _, es in rows]
        named = {
            c for ls in labels for x in ls if isinstance(x, Chars) for c in x.chars
        }
        tries: list[Label] = [
            x for x in ANCHORS.values() if all(x in ls for ls in labels)
        ]
        tries += [chars(c) for c in sorted(named - {"\x00"})]
        if all(any(isinstance(x, Chars) and x.co for x in ls) for ls in labels):
            whole = False  # and any other character
            tries.append(chars(but("".join(sorted(named))).pick()))
        for x in tries:
            to = tuple(n.step(s, x) for n, s in zip(ns, at, strict=True))
            if all(to):
                times[to] = times.get(to, 0) + 1
                if times[to] <= often:
                    todo.append((to, txt + pick(x)))
                else:
                    whole = False
    return list(out), False


# -- the search ------------------------------------------------------------------------------

Group = tuple[str, str]  # (side, or TIED for a name of both), name
Envs = dict[str, dict[str, Any]]


@dataclass
class _Read:
    """Both sides read, with some names held."""

    sides: dict[str, tuple[PathExpr, Side]]
    readers: dict[str, Reader]
    a: NFA
    b: NFA
    renders: bool  # whether each side renders anything


class _Search:
    """The relations of ``a`` and ``b`` over builtin values, with each
    ``tied`` name one value on both sides."""

    def __init__(self, a: PathExpr, b: PathExpr, tied: frozenset[str]) -> None:
        self.a, self.b, self.tied = a, b, tied
        self.held = 0  # values tried for this relation

    def group(self, side: str, name: str) -> Group:
        return (TIED if name in self.tied else side, name)

    def read(self, held: dict[Group, Any]) -> _Read:
        """Both sides, each use read as what a builtin value renders there; a
        path that also renders whole in text or a segment holds no "/"."""
        r = self._read(held, frozenset())
        flat = frozenset(
            g
            for g, uses in self.groups(r).items()
            if any(use.is_path for use in uses.values())
            and any(use.plain for use in uses.values())
            and all(admits(use.param) is not None for use in uses.values())
        )
        return self._read(held, flat) if flat - held.keys() else r

    def _read(self, held: dict[Group, Any], flat: frozenset[Group]) -> _Read:
        sides, readers, langs = {}, {}, {}
        for s, e in (("a", self.a), ("b", self.b)):
            names = {n: self.group(s, n) for n in sorted(e.param_names)}
            readers[s] = Reader(
                {n: held[g] for n, g in names.items() if g in held},
                frozenset(n for n, g in names.items() if g in flat),
            )
            side = Side(s, reader=readers[s])
            sides[s] = (e, side)
            langs[s] = _lang(e, side)
        both = nonempty(langs["a"]) and nonempty(langs["b"])
        return _Read(sides, readers, langs["a"], langs["b"], both)

    def groups(self, r: _Read) -> dict[Group, dict[Any, Use]]:
        """Each name's uses, on one side or, where it is tied, on both."""
        out: dict[Group, dict[Any, Use]] = {}
        for s, reader in r.readers.items():
            for key, use in reader.uses.items():
                out.setdefault(self.group(s, use.param.name), {})[key] = use
        return out

    def narrowed(self, r: _Read) -> bool:
        """Whether a proof may rest on the values being builtin: a use is
        read as fewer texts than a value of any type may render, or uses
        that such a value may render apart are read as one text."""
        for uses in self.groups(r).values():
            if len({use.arbitrary for use in uses.values()}) > 1:
                return True
            for use in uses.values():
                p = use.param
                if p.type is not None or p.choices is not None or use.spec:
                    return True
                if use.conversion in ("r", "a"):
                    return True
        return False

    def unbound(self, group: Group, uses: dict[Any, Use]) -> list[Any]:
        """`DEFAULT`, where the name may be left unbound: it has a default,
        and no other side needs a value of it. (Where both sides default a
        tied name, `wend._languages._shared` decides it unbound.)"""
        p = next(iter(uses.values())).param
        return [DEFAULT] if group[0] != TIED and p.has_default else []

    def value(
        self, group: Group, uses: dict[Any, Use], texts: dict[Any, str]
    ) -> list[Any]:
        """The first value that renders every use's text, or none."""
        key, use = next(iter(uses.items()))
        for v in (*_inverse(use, texts[key])[0], *self.unbound(group, uses)):
            if all(use.show(v) == texts[key] for key, use in uses.items()):
                return [v]
        return []

    def candidates(
        self, both: NFA, group: Group, uses: dict[Any, Use], texts: dict[Any, str]
    ) -> tuple[list[Any], bool]:
        """Values to hold a name to, and whether every builtin value that
        shows the relation renders as one of them does. Each must render, in
        every use, a text the use emits on some word of ``both``."""
        emits = {key: _emits(both, key) for key in uses}

        def fits(v: Any) -> bool:
            for key, use in uses.items():
                t = use.show(v)
                if t is None or not emits[key].accepts(use.labels(t)):
                    return False
            return True

        params = {id(u.param): u.param for u in uses.values()}.values()
        for p in params:
            known = domain(p)
            if known is not None:
                return [v for v in known if fits(v)], True
        # A path is written by repr as no str is, though read back as one.
        spelt = any(use.conversion in ("r", "a") for use in uses.values())
        found: list[Any] = []
        for key, use in uses.items():  # what the word itself suggests
            found += _inverse(use, texts[key])[0]
        found += self.unbound(group, uses)
        shapes: dict[Any, list[Any]] = {}
        for key in uses:
            shapes.setdefault(key[2], []).append(key)
        for keys in shapes.values():
            words, whole = _common([emits[k] for k in keys])
            values = []
            for t in words:
                vs, exact = _inverse(uses[keys[0]], t)
                values += vs
                whole = whole and exact
            values += self.unbound(group, uses)
            if whole and not spelt:
                return _distinct([v for v in values if fits(v)]), True
            found += values
        return _distinct([v for v in found if fits(v)]), False

    def settle(
        self, how: str, r: _Read, held: dict[Group, Any]
    ) -> tuple[str, Envs | None]:
        """``("possible", bindings)`` where a binding of builtin values shows
        ``how``; ``("never", None)`` where none can, with the names ``held``;
        ``("undecided", None)`` where the search ends first."""
        if not r.renders:
            return "never", None
        x = concat(r.a, BELOW) if how == "contains" else r.a
        y = concat(r.b, BELOW) if how == "inside" else r.b
        both = product(x, y)
        w = path(both)
        if w is None:
            return "never", None
        texts = _texts_of(w)
        groups = self.groups(r)
        bound, stuck = dict(held), []
        for g, uses in groups.items():
            if g in held:
                continue
            own = {key: texts.get(key, "") for key in uses}
            v = self.value(g, uses, own)
            if v:
                bound[g] = v[0]
            else:
                stuck.append(g)
        if not stuck:
            return self.witness(how, bound)
        if _counted_never(both, r.sides, self.tied):
            return "never", None
        both = _trim(both)
        ways = []
        for g in stuck:
            uses = groups[g]
            own = {key: texts.get(key, "") for key in uses}
            values, whole = self.candidates(both, g, uses, own)
            if whole and not values:
                return "never", None
            # Fewest values first; of the names merely sampled, the one whose
            # values are the longest, which the paths constrain the most.
            size = len(values) if whole else -len(str(values[0])) if values else 0
            ways.append((not whole, size, g, values if whole else values[:SAMPLE]))
        # All its values are enough to decide on; after a sample of them,
        # another name is tried.
        for sample, _, g, values in sorted(ways, key=lambda way: way[:3]):
            never = True
            for v in values:
                if self.held >= HOLDS:
                    return "undecided", None
                self.held += 1
                now = {**held, g: v}
                verdict, envs = self.settle(how, self.read(now), now)
                if verdict == "possible":
                    return verdict, envs
                never = never and verdict == "never"
            if not sample:
                return ("never" if never else "undecided"), None
        return "undecided", None

    def witness(self, how: str, bound: dict[Group, Any]) -> tuple[str, Envs | None]:
        """The binding ``bound`` gives, once wend renders it and shows ``how``."""
        envs: Envs = {}
        for s, e in (("a", self.a), ("b", self.b)):
            values = {n: bound[self.group(s, n)] for n in sorted(e.param_names)}
            envs[s] = {n: v for n, v in values.items() if v is not DEFAULT}
        of_ours = all(type(v) in SCALARS for env in envs.values() for v in env.values())
        if of_ours and _shows(self.a, self.b, how, envs):
            return "possible", envs
        return "undecided", None


def _distinct(values: list[Any]) -> list[Any]:
    """``values`` without repeats; ``1``, ``1.0`` and ``True`` are three."""
    return list({(type(v), repr(v)): v for v in values}.values())


@dataclass(frozen=True)
class Decided(Answer):
    """An `Answer`, whose proofs may rest on builtin values (``narrowed``)."""

    narrowed: bool = False


def _decide(a: PathExpr, b: PathExpr, tied: frozenset[str]) -> Decided:
    search = _Search(a, b, tied)
    r = search.read({})
    narrowed = search.narrowed(r)
    if not r.renders:  # no binding renders both: vacuously never (§15.1)
        return Decided("never", "never", "never", {}, narrowed)
    out: dict[str, str] = {}
    examples: dict[str, Envs] = {}
    always: dict[str, bool] | None = None
    for how in HOWS:
        search.held = 0
        try:
            out[how], envs = search.settle(how, r, {})
            if envs is not None:
                examples[how] = envs
                # Every rendering is in the languages, so where every pair of
                # them relates, and one is shown to, every rendering does.
                if always is None:
                    always = _always(r.a, r.b)
                if always[how]:
                    out[how] = "always"
        except Exhausted:  # every later step raises too, so nothing is lost
            out.setdefault(how, "undecided")
    return Decided(out["same"], out["inside"], out["contains"], examples, narrowed)


def relate_independent(a: PathExpr, b: PathExpr) -> Decided:
    """The relation of ``a`` and ``b`` under independent bindings of builtin
    values."""
    return _decide(a, b, frozenset())


def relate_shared(a: PathExpr, b: PathExpr) -> Decided:
    """The relation of ``a`` and ``b`` under shared bindings of builtin
    values."""
    narrowed = []

    def decide(x: PathExpr, y: PathExpr, tied: frozenset[str]) -> Answer:
        r = _decide(x, y, tied)
        narrowed.append(r.narrowed)
        return r

    r = _shared(a, b, decide)
    return Decided(r.same, r.inside, r.contains, r.examples, any(narrowed))


__all__ = ["Decided", "relate_independent", "relate_shared"]

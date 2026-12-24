"""The path expression algebra.

Normal form
-----------
Every expression is held as ``PathExpr(head, parts)``:

- ``head`` is where the path starts: relative (``REL``), a literal anchor
  (``Root("/")``), a path-valued parameter (``HeadParam``), or an operation that
  can only be computed once its inputs are bound (``Deferred``).
- ``parts`` is a tuple of ``Seg`` (exactly one path segment, built from literal
  text and formatted fields) and ``Splice`` (a sub-path parameter of zero or
  more segments).

Resolution validates that each ``Seg`` renders to exactly one canonical segment
(no separator, not "", ".", or a computed ".."), so the segment count of an
expression is known without its bindings. Structural operations (``parent``,
``name``, ``suffix``, ``relative_to``, matching) work on that static structure.
When structure is not enough (the last part is a ``Splice``, or a field might
contain the dot that decides a suffix), the operation is *deferred*: it is
evaluated with pathlib after binding. No rewrite ever changes a result.

Semantics
---------
For every accepted binding, ``expr.render(env)`` equals the eager pathlib
computation of the same operations on the formatted strings. Bindings that
would make eager pathlib silently change the segment structure are rejected
with `InvalidBindingError` instead.
"""

from __future__ import annotations

import ntpath
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from functools import cached_property, partial
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath
from string.templatelib import Interpolation, Template
from types import MappingProxyType
from typing import (
    TYPE_CHECKING,
    Any,
    ClassVar,
    Generic,
    Literal,
    NamedTuple,
    Never,
    cast,
    overload,
)

from . import _flavour, _spec
from ._alike import compare
from ._flavour import POSIX, PURE, WINDOWS, Flavour
from ._kinds import (
    X1,
    X2,
    X3,
    X4,
    X5,
    X6,
    C,
    Checked,
    Confirmed,
    IsFile,
    JoinBelowFile,
    K,
    NotFile,
    Q,
    Unspecified,
)
from ._params import MARKER_RE, NO_DEFAULT, Kind, Param, has_marker, lookup_marker
from .errors import (
    FlavourError,
    InvalidBindingError,
    MissingBindingError,
    NotStaticError,
    ParamConflictError,
    PathOperationError,
    show,
)


if TYPE_CHECKING:
    from ._union import PathUnion
    from .conditions import Condition, Conditions, Declarations, FileCondition, Under
    from .query import Query


# What ``format`` raises for a value it cannot format: TypeError (a type the
# spec does not take), ValueError (an invalid spec, or an int beyond the digit
# limit) and OverflowError, an ArithmeticError (a ``c`` field out of range, an
# int too large for a float presentation type). Each makes the binding invalid.
FORMAT_ERRORS = (TypeError, ValueError, ArithmeticError)


# ---------------------------------------------------------------------------
# Pieces: the contents of a segment or a symbolic string
# ---------------------------------------------------------------------------


class _Cached:
    """Frozen dataclasses whose cached properties (compiled functions, match
    plans, parameter tables) are derived state, left out of pickles and copies."""

    def __getstate__(self) -> dict[str, Any]:
        return {f.name: getattr(self, f.name) for f in fields(self)}  # type: ignore[arg-type]

    def __setstate__(self, state: dict[str, Any]) -> None:
        for k, v in state.items():
            object.__setattr__(self, k, v)


@dataclass(frozen=True)
class Const:
    """A concrete value whose formatting waits on a dynamic format spec."""

    value: Any
    # The parameter `bind` gave the value to, if any: it renders later, and is
    # then held to its declaration as `render` holds it (§3.3).
    param: Param | None = field(default=None, compare=False, repr=False)


@dataclass(frozen=True)
class TextOp:
    """A name, stem or suffix of a path that is only known after binding."""

    op: str
    base: PathExpr


@dataclass(frozen=True)
class Field(_Cached):
    """A formatted interpolation.

    ``role="segment"`` marks a segment-valued parameter used as a path operand
    (its value is a path string); ``role="value"`` is a t-string field whose
    value is converted and formatted.
    """

    source: Param | Text | TextOp | Const
    conversion: str | None = None
    spec: tuple[str | Param, ...] = ()
    role: str = "value"

    @cached_property
    def static_spec(self) -> str | None:
        if all(isinstance(s, str) for s in self.spec):
            return "".join(self.spec)  # type: ignore[arg-type]
        return None

    @cached_property
    def facts(self) -> tuple[bool, bool]:
        """(dot_free, non_empty) guarantees, enforced at resolution."""
        if self.role == "segment" or self.static_spec is None:
            return False, False
        src = self.source
        declared = (
            src.type
            if isinstance(src, Param)
            else type(src.value)
            if isinstance(src, Const)
            else None
        )
        return _spec.facts(self.static_spec, self.conversion, declared)

    @cached_property
    def param_names(self) -> frozenset[str]:
        names = {s.name for s in self.spec if isinstance(s, Param)}
        src = self.source
        if isinstance(src, Param):
            names.add(src.name)
        elif isinstance(src, Text):
            names |= src.param_names
        elif isinstance(src, TextOp):
            names |= src.base.param_names
        return frozenset(names)

    def _params(self) -> list[Param]:
        out = [s for s in self.spec if isinstance(s, Param)]
        src = self.source
        if isinstance(src, Param):
            out.append(src)
        elif isinstance(src, Text):
            out.extend(src._params())
        elif isinstance(src, TextOp):
            out.extend(src.base.params.values())
        return out

    @property
    def pattern(self) -> str:
        src = self.source
        if isinstance(src, Param):
            inner = src.name
        elif isinstance(src, Text):
            inner = f"({src.pattern!r})"
        elif isinstance(src, TextOp):
            inner = f"{src.op}({src.base.pattern})"
        else:
            inner = repr(src.value)
        if self.conversion:
            inner += "!" + self.conversion
        spec = "".join(
            s if isinstance(s, str) else "{" + s.name + "}" for s in self.spec
        )
        if spec:
            inner += ":" + spec
        return "{" + inner + "}"


Piece = str | Field


def _elsewhere(fs: Any) -> Any:
    """The filesystem evidence is recorded as of: None for the local disk."""
    from .fs import LocalFS

    return None if isinstance(fs, LocalFS) else fs


def _norm(pieces: list[Piece] | tuple[Piece, ...]) -> tuple[Piece, ...]:
    """Merge adjacent literal pieces and drop empty ones."""
    out: list[Piece] = []
    for p in pieces:
        if isinstance(p, str):
            if not p:
                continue
            if out and isinstance(out[-1], str):
                out[-1] = out[-1] + p
                continue
        out.append(p)
    return tuple(out)


def _pieces_pattern(pieces: tuple[Piece, ...]) -> str:
    return "".join(
        p.replace("{", "{{").replace("}", "}}") if isinstance(p, str) else p.pattern
        for p in pieces
    )


def _guarantees_nondot(p: Piece) -> bool:
    if isinstance(p, str):
        return any(c != "." for c in p)
    if p.role == "segment":
        return False
    dot_free, non_empty = p.facts
    return dot_free and non_empty


def _may_contain_dot(p: Piece) -> bool:
    if isinstance(p, str):
        return "." in p
    return not p.facts[0]


@dataclass(frozen=True, repr=False)
class Text(_Cached):
    """A symbolic string: literal text and formatted fields.

    Produced by ``PathExpr.name``, ``.stem`` and ``.suffix``; usable in
    ``with_name``, ``with_stem``, as a path operand, and inside t-strings.
    """

    pieces: tuple[Piece, ...]
    # "windows" for text with parameters taken from a Windows expression, whose
    # values follow that expression's rules (§16.6). Other text fits either flavour.
    flavour: Flavour = POSIX

    def __post_init__(self) -> None:
        # Literal text is never NUL (§3), however the Text was built: its
        # pieces reach paths unchecked (as a stem, or spliced into a t-string).
        for p in self.pieces:
            if isinstance(p, str) and "\x00" in p:
                if has_marker(p):
                    raise _fstring_error()
                _check_literal(p)

    @property
    def literal(self) -> str | None:
        if not self.pieces:
            return ""
        if len(self.pieces) == 1 and isinstance(self.pieces[0], str):
            return self.pieces[0]
        return None

    @cached_property
    def param_names(self) -> frozenset[str]:
        out: set[str] = set()
        for p in self.pieces:
            if isinstance(p, Field):
                out |= p.param_names
        return frozenset(out)

    def _params(self) -> list[Param]:
        return [q for p in self.pieces if isinstance(p, Field) for q in p._params()]

    @property
    def pattern(self) -> str:
        return _pieces_pattern(self.pieces)

    def __repr__(self) -> str:
        return f"Text({self.pattern!r})"

    def __add__(self, other: Any) -> Text:
        o = _to_text(other)
        return _text(_norm(self.pieces + o.pieces), self, o)

    def __radd__(self, other: Any) -> Text:
        o = _to_text(other)
        return _text(_norm(o.pieces + self.pieces), self, o)

    def render(self, mapping: Any = None, /, **kw: Any) -> str:
        env = _make_env(mapping, kw)
        if any(_is_symbolic(v) for v in env.values()):
            return self.bind(env).render()
        missing = self.param_names - env.keys()
        if missing:
            env = _with_defaults(self._params(), env, missing)
        if self.flavour == WINDOWS:
            for p in self.pieces:
                # A TextOp's path is checked as it is rendered.
                if isinstance(p, Field) and not isinstance(p.source, TextOp):
                    s = _render_field(p, env)
                    if problem := _flavour.text_problem(s):
                        raise InvalidBindingError(
                            f"{p.pattern} renders to {s!r}: {problem}"
                        )
        return _render_pieces(self.pieces, env)

    def bind(self, mapping: Any = None, /, **kw: Any) -> Text:
        env = _make_env(mapping, kw)
        if not (self.param_names & env.keys()):
            return self
        return _text(_bind_pieces(self.pieces, env), self, *env.values())


def _text(pieces: tuple[Piece, ...], *sources: Any) -> Text:
    """A Text made of ``sources``: Windows text if one of them is Windows (an
    expression or a Text) and a parameter is left to follow its rules."""
    for x in sources:
        if isinstance(x, (Text, PathExpr)) and x.flavour == WINDOWS:
            if any(isinstance(p, Field) for p in pieces):
                return Text(pieces, WINDOWS)
            break
    return Text(pieces)


def _fitting(t: Text, flavour: Flavour) -> Text:
    """``t``, for use in an expression of ``flavour``. Windows text with
    parameters is refused in a POSIX one, which would not check their values."""
    if flavour == POSIX and t.flavour == WINDOWS:
        raise FlavourError(
            f"{t.pattern!r} is text of a Windows expression, with parameters that"
            " a POSIX expression would not check; bind them first"
        )
    return t


def _to_text(x: Any) -> Text:
    if isinstance(x, Text):
        return x
    if isinstance(x, str):
        if has_marker(x):
            raise _fstring_error()
        _check_literal(x)
        return Text(_norm([x]))
    if isinstance(x, Param):
        return Text((Field(x),))
    if isinstance(x, Template):
        pieces: list[Piece] = []
        for item in x:
            if isinstance(item, str):
                _check_literal(item)
                pieces.append(item)
            else:
                pieces.extend(_interp_pieces(item))
        return _text(_norm(pieces), *(i.value for i in x.interpolations))
    raise TypeError(f"Cannot use {type(x).__name__} as text")


def _piece_problem(pieces: tuple[Piece, ...]) -> str | None:
    """Why no binding makes ``pieces`` a storable Windows name (§16.3), as far
    as their literal text decides, or None."""
    if all(isinstance(p, str) for p in pieces):
        return _flavour.name_problem("".join(cast("tuple[str, ...]", pieces)))
    for p in pieces:
        if isinstance(p, str) and (problem := _flavour.text_problem(p)):
            return problem
    return None


def _made_seg(pieces: tuple[Piece, ...], flavour: Flavour) -> Seg:
    """The segment an operation or a formatted template segment makes. On
    Windows it must be a storable name."""
    if flavour == WINDOWS and (problem := _piece_problem(pieces)):
        raise PathOperationError(
            f"Invalid Windows name {_pieces_pattern(pieces)!r}: {problem}"
        )
    return Seg(pieces)


def _text_as_segment(t: Text, flavour: Flavour = POSIX) -> Seg:
    for p in t.pieces:
        if isinstance(p, str) and "/" in p:
            raise PathOperationError(
                f"Invalid name {t.pattern!r}: contains a separator"
            )
        if isinstance(p, str):
            _check_literal(p)
    lit = t.literal
    if lit is not None and lit in ("", "."):
        raise PathOperationError(f"Invalid name {lit!r}")
    return _made_seg(_fitting(t, flavour).pieces, flavour)


# ---------------------------------------------------------------------------
# Parts and heads
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Seg(_Cached):
    """Exactly one path segment."""

    pieces: tuple[Piece, ...]

    @cached_property
    def literal(self) -> str | None:
        if len(self.pieces) == 1 and isinstance(self.pieces[0], str):
            return self.pieces[0]
        return None

    @cached_property
    def needs_check(self) -> bool:
        """Whether a rendering could be "", "." or ".." and must be validated."""
        if self.literal is not None:
            return False
        return not any(
            _guarantees_nondot(p) or (isinstance(p, Field) and p.role == "segment")
            for p in self.pieces
        )

    @cached_property
    def param_names(self) -> frozenset[str]:
        out: set[str] = set()
        for p in self.pieces:
            if isinstance(p, Field):
                out |= p.param_names
        return frozenset(out)

    @cached_property
    def suffix_split(self) -> tuple[tuple[Piece, ...], tuple[Piece, ...]] | None:
        """(stem, suffix) pieces when the split is statically decidable."""
        if self.literal is not None:
            p = PurePosixPath(self.literal)
            suffix = p.suffix
            return _norm([p.stem]), _norm([suffix])
        pieces = self.pieces
        for i in range(len(pieces) - 1, -1, -1):
            piece = pieces[i]
            if not _may_contain_dot(piece):
                continue
            if isinstance(piece, Field):
                return None  # the deciding dot may come from a value
            k = piece.rfind(".")
            if not (
                any(c != "." for c in piece[:k])
                or any(_guarantees_nondot(q) for q in pieces[:i])
            ):
                return None  # the dot might be stripped as a leading dot
            stem = _norm([*pieces[:i], piece[:k]])
            suffix = _norm([piece[k:], *pieces[i + 1 :]])
            return stem, suffix
        return pieces, ()


@dataclass(frozen=True)
class Splice:
    """A relative sub-path parameter: zero or more segments."""

    param: Param


Part = Seg | Splice


@dataclass(frozen=True)
class _Rel:
    def __repr__(self) -> str:
        return "REL"


REL = _Rel()


@dataclass(frozen=True)
class Root:
    # "/" or "//"; on Windows a closed anchor (§16.1): "\\", "C:", "C:\\" or a
    # UNC or device anchor with its root, "\\\\server\\share\\"
    anchor: str


@dataclass(frozen=True)
class HeadParam:
    param: Param


@dataclass(frozen=True)
class Deferred:
    """An operation evaluated with pathlib once its inputs are bound."""

    op: str
    base: PathExpr
    arg: Any = None


Head = _Rel | Root | HeadParam | Deferred


class Derivation(NamedTuple):
    """How an expression was built: the public operation ``op`` applied to
    ``args``, as they were passed (§9).

    Recorded by the operations themselves and left out of equality and hashing,
    so expressions still compare by the paths they denote.
    """

    op: str
    args: tuple[Any, ...]

    def __repr__(self) -> str:
        shown = ", ".join(
            a.pattern if isinstance(a, PathExpr) else repr(a) for a in self.args
        )
        return f"Derivation({self.op}: {shown})"


_NAME_OPS = frozenset({"with_name", "with_suffix", "with_stem"})
_NO_DOTDOT = "{!r} cannot be given a stem that names it '..'"


# ---------------------------------------------------------------------------
# PathExpr
# ---------------------------------------------------------------------------


@dataclass(frozen=True, repr=False)
class PathExpr(_Cached, Generic[C, K, Q]):  # noqa: UP046 (variance is declared, not inferred)
    """A symbolic path. Build with `P`, `T`, or ``Param / ...``.

    For a type checker, ``C`` is what it requires, ``K`` whether it is
    declared a File, and ``Q`` what it ensures (`wend._kinds`)."""

    head: Head
    parts: tuple[Part, ...] = ()
    # Whose rules the path follows (§16). The default stays on the class: `_new`
    # sets it only for Windows, so POSIX construction and pickles are unchanged.
    flavour: Flavour = POSIX
    # How the expression was built (§9). Not a dataclass field: it takes no
    # part in construction, equality or hashing; operations set it per instance.
    derivation: ClassVar[Derivation | None] = None
    # Declared conditions (§10), metadata like the derivation.
    conditions: ClassVar[Conditions | None] = None
    # Tags (§13): what the path is for or where it came from, also metadata.
    tags: ClassVar[Mapping[str, Any]] = MappingProxyType({})

    def __getstate__(self) -> dict[str, Any]:
        state = super().__getstate__()
        if self.derivation is not None:
            state["derivation"] = self.derivation
        if self.conditions is not None:
            state["conditions"] = self.conditions
        if self.tags:
            state["tags"] = dict(self.tags)
        return state

    def __setstate__(self, state: dict[str, Any]) -> None:
        tags = state.pop("tags", None)
        super().__setstate__(state)
        if tags:
            self.__dict__["tags"] = MappingProxyType(tags)

    # -- construction -------------------------------------------------------

    # A receiver of unknown kind must take the first overload, or a join
    # onto an untyped expression would read as one below a File: NotFile is
    # disjoint from IsFile, and an unknown K matches it first.
    @overload
    def __truediv__(
        self: PathExpr[Any, NotFile, Any], other: PathUnion
    ) -> PathUnion: ...
    @overload
    def __truediv__(
        self: PathExpr[Any, NotFile, Any],
        other: str
        | os.PathLike[str]
        | Param
        | PathExpr[Any, Any, Any]
        | Text
        | Template,
    ) -> PathExpr: ...
    # Not @deprecated: a receiver of unknown kind matches this overload too,
    # and ty then warned at every join onto one (103 times in tests/). The
    # result, JoinBelowFile, is not a path, which is enough to reject a use.
    @overload
    def __truediv__(self: PathExpr[Any, IsFile, Any], other: Any) -> JoinBelowFile: ...
    @overload
    def __truediv__(self, other: PathUnion) -> PathUnion: ...
    @overload
    def __truediv__(
        self, other: str | os.PathLike[str] | Param | PathExpr | Text | Template
    ) -> PathExpr: ...
    def __truediv__(self, other: Any) -> Any:
        if _is_alternation(other):
            from ._union import union

            return union((self,)) / other
        if self.conditions is not None:
            from .conditions import declares_file

            if declares_file(self):
                raise PathOperationError(
                    f"{self.pattern!r} is declared a File: nothing can be"
                    " joined below it"
                )
        # §2: an operand joined onto the empty path is still at the head.
        empty = isinstance(self.head, _Rel) and not self.parts
        return _derived(
            _join(self, _coerce(other, at_head=empty, flavour=self.flavour)),
            "join",
            (self, other),
        )

    def __rtruediv__(self, other: Any) -> PathExpr:
        left = _coerce(other, at_head=True, flavour=self.flavour)
        return _derived(_join(left, self), "join", (left, self))

    # As `/`: at least one part below a declared File is not a path.
    @overload
    def joinpath(self: PathExpr[Any, NotFile, Any], *others: Any) -> PathExpr: ...
    @overload
    def joinpath(
        self: PathExpr[Any, IsFile, Any], other: Any, /, *others: Any
    ) -> JoinBelowFile: ...
    @overload
    def joinpath(self, *others: Any) -> PathExpr: ...
    def joinpath(self, *others: Any) -> Any:
        out = self
        for o in others:
            out = out / o
        return out

    # -- unions and queries (§11) -------------------------------------------

    def __or__(self, other: Any) -> PathUnion:
        """The union of this path and ``other``: ``a | b`` (§11)."""
        from ._union import union

        return union((self, other))

    def __ror__(self, other: Any) -> PathUnion:
        from ._union import union

        return union((other, self))

    def __sub__(self, other: Any) -> Query:
        """A query for the paths this one finds that ``other`` does not match."""
        from .query import Query

        return Query(self) - other

    def __and__(self, other: Any) -> Query:
        """A query for the paths this one finds that ``other`` also matches."""
        from .query import Query

        return Query(self) & other

    def where(self, *predicates: Any) -> Query:
        """A query for the paths this one finds for which every predicate holds."""
        from .query import Query

        return Query(self).where(*predicates)

    # -- connectivity (§9) ----------------------------------------------------

    def child(self, *parts: Any) -> PathExpr:
        """``self / part / ...``, remembering ``self`` as the base (§9)."""
        return self.joinpath(*parts)

    def under(self, base: Any) -> PathExpr:
        """``base / self``: place a relative fragment under ``base``."""
        b = _coerce(base, at_head=True, flavour=self.flavour)
        return b / self

    @property
    def base(self) -> PathExpr | None:
        """The path this one was joined onto, or None if it was not built by a
        join. Bases chain: ``(root / "a" / "b").base.base`` is ``root``."""
        d = self.derivation
        return d.args[0] if d is not None and d.op == "join" else None

    @property
    def base_rel(self) -> PathExpr | None:
        """What was joined onto `base`, as an expression in that position."""
        d = self.derivation
        if d is None or d.op != "join":
            return None
        b = d.args[0]
        return _coerce(
            d.args[1],
            at_head=isinstance(b.head, _Rel) and not b.parts,
            flavour=self.flavour,
        )

    def sibling(self, name: Any) -> PathExpr:
        """``self.parent / name``, remembering that it is defined by ``self``:
        rebasing ``self`` elsewhere moves the sibling with it (§9)."""
        return _derived(self.parent / name, "sibling", (self, name))

    def cousin(self, path: Any, *names: Any) -> PathExpr:
        """A path reached from this one's directory: ``path`` is relative to
        ``self.parent``, its leading (or any) ``..`` steps up structurally, and
        ``names`` are joined after it. ``x.cousin("../out", "y.csv")`` is
        ``x.parent.parent / "out" / "y.csv"``, defined by ``x`` (§9)."""
        rel = PURE[self.flavour](os.fspath(path))
        if rel.anchor:
            raise PathOperationError(
                f"cousin() takes a relative path, not {str(rel)!r}"
            )
        out = self.parent
        for part in rel.parts:
            if part == "..":
                out = out.parent
            elif self.flavour == WINDOWS:  # a name, though it read "x:y"
                _check_literal(part)
                out = out / PathExpr(REL, (Seg((part,)),), WINDOWS)
            else:
                out = out / part
        out = out.joinpath(*names)
        return _derived(out, "cousin", (self, path, *names))

    def derived_from(self, other: Any) -> bool:
        """Whether ``other`` is among the expressions this one was built from."""
        o = _coerce(other, at_head=True, flavour=self.flavour)
        return _rederive(self, o, o, {}) is not None

    # -- conditions (§10) -----------------------------------------------------

    @overload
    def requires(self) -> PathExpr[C, K, Q]: ...
    @overload
    def requires(
        self, file: FileCondition, /
    ) -> PathExpr[C | Literal["file"], IsFile, Q]: ...
    @overload
    def requires(
        self, file: FileCondition, c1: Condition[X1, Any], /
    ) -> PathExpr[C | Literal["file"] | X1, IsFile, Q]: ...
    @overload
    def requires(
        self, file: FileCondition, c1: Condition[X1, Any], c2: Condition[X2, Any], /
    ) -> PathExpr[C | Literal["file"] | X1 | X2, IsFile, Q]: ...
    @overload
    def requires(
        self,
        file: FileCondition,
        c1: Condition[X1, Any],
        c2: Condition[X2, Any],
        c3: Condition[X3, Any],
        /,
    ) -> PathExpr[C | Literal["file"] | X1 | X2 | X3, IsFile, Q]: ...
    @overload
    def requires(
        self,
        file: FileCondition,
        c1: Condition[X1, Any],
        c2: Condition[X2, Any],
        c3: Condition[X3, Any],
        c4: Condition[X4, Any],
        /,
    ) -> PathExpr[C | Literal["file"] | X1 | X2 | X3 | X4, IsFile, Q]: ...
    @overload
    def requires(
        self,
        file: FileCondition,
        c1: Condition[X1, Any],
        c2: Condition[X2, Any],
        c3: Condition[X3, Any],
        c4: Condition[X4, Any],
        c5: Condition[X5, Any],
        /,
    ) -> PathExpr[C | Literal["file"] | X1 | X2 | X3 | X4 | X5, IsFile, Q]: ...
    @overload
    def requires(self, c1: Condition[X1, Any], /) -> PathExpr[C | X1, K, Q]: ...
    @overload
    def requires(
        self, c1: Condition[X1, Any], c2: Condition[X2, Any], /
    ) -> PathExpr[C | X1 | X2, K, Q]: ...
    @overload
    def requires(
        self, c1: Condition[X1, Any], c2: Condition[X2, Any], c3: Condition[X3, Any], /
    ) -> PathExpr[C | X1 | X2 | X3, K, Q]: ...
    @overload
    def requires(
        self,
        c1: Condition[X1, Any],
        c2: Condition[X2, Any],
        c3: Condition[X3, Any],
        c4: Condition[X4, Any],
        /,
    ) -> PathExpr[C | X1 | X2 | X3 | X4, K, Q]: ...
    @overload
    def requires(
        self,
        c1: Condition[X1, Any],
        c2: Condition[X2, Any],
        c3: Condition[X3, Any],
        c4: Condition[X4, Any],
        c5: Condition[X5, Any],
        /,
    ) -> PathExpr[C | X1 | X2 | X3 | X4 | X5, K, Q]: ...
    @overload
    def requires(
        self,
        c1: Condition[X1, Any],
        c2: Condition[X2, Any],
        c3: Condition[X3, Any],
        c4: Condition[X4, Any],
        c5: Condition[X5, Any],
        c6: Condition[X6, Any],
        /,
    ) -> PathExpr[C | X1 | X2 | X3 | X4 | X5 | X6, K, Q]: ...
    @overload
    def requires(self, *conditions: Condition[Any, Any]) -> PathExpr[C, K, Q]: ...
    def requires(self, *conditions: Any) -> PathExpr[Any, Any, Any]:
        """This path, declaring conditions that must hold before it is used
        (checked by `check`): ``e.requires(File, Exists, Readable)``. See
        `wend.conditions`. The path, its equality and its derivation are
        unchanged."""
        from .conditions import declare

        return declare(self, conditions, ())

    @overload
    def ensures(self) -> PathExpr[C, K, Q]: ...
    @overload
    def ensures(
        self, file: FileCondition, /
    ) -> PathExpr[C, IsFile, Q | Literal["file"]]: ...
    @overload
    def ensures(
        self, file: FileCondition, c1: Condition[Any, X1], /
    ) -> PathExpr[C, IsFile, Q | Literal["file"] | X1]: ...
    @overload
    def ensures(
        self, file: FileCondition, c1: Condition[Any, X1], c2: Condition[Any, X2], /
    ) -> PathExpr[C, IsFile, Q | Literal["file"] | X1 | X2]: ...
    @overload
    def ensures(
        self,
        file: FileCondition,
        c1: Condition[Any, X1],
        c2: Condition[Any, X2],
        c3: Condition[Any, X3],
        /,
    ) -> PathExpr[C, IsFile, Q | Literal["file"] | X1 | X2 | X3]: ...
    @overload
    def ensures(
        self,
        file: FileCondition,
        c1: Condition[Any, X1],
        c2: Condition[Any, X2],
        c3: Condition[Any, X3],
        c4: Condition[Any, X4],
        /,
    ) -> PathExpr[C, IsFile, Q | Literal["file"] | X1 | X2 | X3 | X4]: ...
    @overload
    def ensures(
        self,
        file: FileCondition,
        c1: Condition[Any, X1],
        c2: Condition[Any, X2],
        c3: Condition[Any, X3],
        c4: Condition[Any, X4],
        c5: Condition[Any, X5],
        /,
    ) -> PathExpr[C, IsFile, Q | Literal["file"] | X1 | X2 | X3 | X4 | X5]: ...
    @overload
    def ensures(self, c1: Condition[Any, X1], /) -> PathExpr[C, K, Q | X1]: ...
    @overload
    def ensures(
        self, c1: Condition[Any, X1], c2: Condition[Any, X2], /
    ) -> PathExpr[C, K, Q | X1 | X2]: ...
    @overload
    def ensures(
        self, c1: Condition[Any, X1], c2: Condition[Any, X2], c3: Condition[Any, X3], /
    ) -> PathExpr[C, K, Q | X1 | X2 | X3]: ...
    @overload
    def ensures(
        self,
        c1: Condition[Any, X1],
        c2: Condition[Any, X2],
        c3: Condition[Any, X3],
        c4: Condition[Any, X4],
        /,
    ) -> PathExpr[C, K, Q | X1 | X2 | X3 | X4]: ...
    @overload
    def ensures(
        self,
        c1: Condition[Any, X1],
        c2: Condition[Any, X2],
        c3: Condition[Any, X3],
        c4: Condition[Any, X4],
        c5: Condition[Any, X5],
        /,
    ) -> PathExpr[C, K, Q | X1 | X2 | X3 | X4 | X5]: ...
    @overload
    def ensures(
        self,
        c1: Condition[Any, X1],
        c2: Condition[Any, X2],
        c3: Condition[Any, X3],
        c4: Condition[Any, X4],
        c5: Condition[Any, X5],
        c6: Condition[Any, X6],
        /,
    ) -> PathExpr[C, K, Q | X1 | X2 | X3 | X4 | X5 | X6]: ...
    @overload
    def ensures(self, *conditions: Condition[Any, Any]) -> PathExpr[C, K, Q]: ...
    def ensures(self, *conditions: Any) -> PathExpr[Any, Any, Any]:
        """This path, declaring conditions that must hold after it has been
        produced (checked by `confirm`): ``e.ensures(File, Exists)``."""
        from .conditions import declare

        return declare(self, (), conditions)

    @property
    def declares(self) -> Declarations:
        """What this expression declares, as atoms per phase and the bases it
        is declared `Under` (docs/SEMANTICS.md §10.1): an obligation the
        runtime checks, not a fact about the filesystem."""
        from .conditions import declarations

        return declarations(self.conditions)

    def tag(self, **tags: Any) -> PathExpr[C, K, Q]:
        """This path, tagged with metadata (``source="upload"``): what it is
        for or where it came from. Tags take no part in equality; `bind` and
        `rebase` keep them, other operations do not, and `wend.lineage`
        collects them through a path's derivation (§13)."""
        out = _carry(self, self)
        out.__dict__["tags"] = MappingProxyType({**self.tags, **tags})
        return cast("PathExpr[C, K, Q]", out)  # _carry keeps the declarations

    def check(self, mapping: Any = None, /, *, fs: Any = None, **kw: Any) -> Path:
        """Render, check every precondition against the filesystem now, and
        return the path. Raises a `ConditionError` for the first that fails:
        `IndeterminateError` when the filesystem cannot say. ``fs`` is a
        `wend.fs` filesystem (the local disk by default). The path carries
        no evidence of the check; `checked` returns the evidence."""
        from .conditions import _check_fs_option, realise

        env = _make_env(mapping, kw)
        _check_fs_option("check", self, env, fs)
        return realise(self, env, after=False, fs=fs)

    def confirm(self, mapping: Any = None, /, *, fs: Any = None, **kw: Any) -> Path:
        """Render, check every postcondition against the filesystem now, and
        return the path. Raises a `ConditionError` for the first that fails,
        as `check` does; `confirmed` returns the evidence."""
        from .conditions import _check_fs_option, realise

        env = _make_env(mapping, kw)
        _check_fs_option("confirm", self, env, fs)
        return realise(self, env, after=True, fs=fs)

    # The kind of evidence is of its own phase: K says File was declared in
    # either, so it would certify at entry what is only ensured.
    @overload
    def checked(
        self: PathExpr[Literal["file"], Any, Any],
        mapping: Any = None,
        /,
        *,
        fs: Any = None,
        **kw: Any,
    ) -> Checked[C, IsFile]: ...
    @overload
    def checked(
        self, mapping: Any = None, /, *, fs: Any = None, **kw: Any
    ) -> Checked[C, Unspecified]: ...
    def checked(
        self, mapping: Any = None, /, *, fs: Any = None, **kw: Any
    ) -> Checked[Any, Any]:
        """`check`, returning the evidence instead of the path (SEMANTICS.md
        §10.2): a `Checked` recording the path, the atoms this expression
        requires and the bases it was found under, each found true by a
        lookup of the path during this call. Raises as `check` does, so there
        is no evidence of a check that failed. Its type carries what this
        expression requires and nothing it ensures. It records the past: a
        later change does not update it."""
        path = self.check(mapping, fs=fs, **kw)
        return Checked(
            path,
            self.declares.requires,
            bases=self._bases(mapping, kw, 0),
            fs=_elsewhere(fs),
        )

    @overload
    def confirmed(
        self: PathExpr[Any, Any, Literal["file"]],
        mapping: Any = None,
        /,
        *,
        fs: Any = None,
        **kw: Any,
    ) -> Confirmed[Q, IsFile]: ...
    @overload
    def confirmed(
        self, mapping: Any = None, /, *, fs: Any = None, **kw: Any
    ) -> Confirmed[Q, Unspecified]: ...
    def confirmed(
        self, mapping: Any = None, /, *, fs: Any = None, **kw: Any
    ) -> Confirmed[Any, Any]:
        """`confirm`, returning the evidence (SEMANTICS.md §10.2): a
        `Confirmed` recording the path and the atoms this expression ensures,
        found true during this call. Its type carries what it ensures and
        nothing it requires."""
        path = self.confirm(mapping, fs=fs, **kw)
        return Confirmed(
            path,
            self.declares.ensures,
            bases=self._bases(mapping, kw, 1),
            fs=_elsewhere(fs),
        )

    def _bases(self, mapping: Any, kw: dict[str, Any], phase: int) -> tuple[Path, ...]:
        """The rendered bases of the Under conditions of one phase."""
        from .conditions import Under

        if self.conditions is None:
            return ()
        env = _make_env(mapping, kw)
        return tuple(
            Path(c.base.render(env))
            for c in self.conditions[phase]
            if isinstance(c, Under)
        )

    # -- introspection ------------------------------------------------------

    @cached_property
    def param_names(self) -> frozenset[str]:
        names: set[str] = set()
        h = self.head
        if isinstance(h, HeadParam):
            names.add(h.param.name)
        elif isinstance(h, Deferred):
            names |= h.base.param_names
            if isinstance(h.arg, (PathExpr, Text)):
                names |= h.arg.param_names
        for part in self.parts:
            if isinstance(part, Seg):
                names |= part.param_names
            else:
                names.add(part.param.name)
        return frozenset(names)

    @cached_property
    def params(self) -> dict[str, Param]:
        """Free parameters by name. Raises ParamConflictError on clashing declarations."""
        found: list[Param] = []
        h = self.head
        if isinstance(h, HeadParam):
            found.append(h.param)
        elif isinstance(h, Deferred):
            found.extend(h.base.params.values())
            if isinstance(h.arg, PathExpr):
                found.extend(h.arg.params.values())
            elif isinstance(h.arg, Text):
                found.extend(h.arg._params())
        for part in self.parts:
            if isinstance(part, Seg):
                for p in part.pieces:
                    if isinstance(p, Field):
                        found.extend(p._params())
            else:
                found.append(part.param)
        out: dict[str, Param] = {}
        for p in found:
            prev = out.setdefault(p.name, p)
            if prev != p:
                raise ParamConflictError(
                    f"Conflicting declarations for {p.name!r}: {prev!r} vs {p!r}"
                )
        return out

    @cached_property
    def _direct(self) -> bool:
        """No deferred head and no field whose text derives from a path, so
        binding a parameter removes that parameter and no other."""
        if isinstance(self.head, Deferred):
            return False
        for part in self.parts:
            if isinstance(part, Seg):
                for p in part.pieces:
                    if isinstance(p, Field) and not isinstance(
                        p.source, (Param, Const)
                    ):
                        return False
        return True

    def required_params(self) -> set[str]:
        """Names of the parameters rendering needs a binding for: every free
        parameter without a default (§3.1)."""
        return {n for n, p in self.params.items() if p.default is NO_DEFAULT}

    @property
    def defaults(self) -> dict[str, Any]:
        """The defaults of the free parameters that declare one, by name.
        Rendering uses them for names it is not given; ``e.bind(e.defaults)``
        applies them explicitly (§3.1)."""
        return {
            n: p.default for n, p in self.params.items() if p.default is not NO_DEFAULT
        }

    @property
    def is_static(self) -> bool:
        """True if the expression has no free parameters."""
        return not self.param_names

    def is_absolute(self) -> bool | None:
        """True/False when known from structure, None when it depends on bindings."""
        h = self.head
        if isinstance(h, _Rel):
            return False
        if isinstance(h, Root):
            return PURE[self.flavour](h.anchor).is_absolute()
        if isinstance(h, HeadParam) and h.param.kind is Kind.ABSOLUTE:
            return True
        return None

    @property
    def pattern(self) -> str:
        """A t-string-like rendering of the expression's structure."""
        h = self.head
        if isinstance(h, _Rel):
            base = ""
        elif isinstance(h, Root):
            base = h.anchor
        elif isinstance(h, HeadParam):
            base = "{" + h.param.name + "}"
        else:
            arg = ""
            if isinstance(h.arg, (PathExpr, Text)):
                arg = ", " + h.arg.pattern
            elif h.arg is not None:
                arg = ", " + repr(h.arg)
            base = f"{h.op}({h.base.pattern}{arg})"
        segs = [
            _pieces_pattern(p.pieces)
            if isinstance(p, Seg)
            else "{" + p.param.name + "...}"
            for p in self.parts
        ]
        if self.flavour == WINDOWS:
            return _flavour.combine(base, segs)
        return _combine(base, segs) if segs or base else "."

    def __repr__(self) -> str:
        c = self.conditions
        if self.flavour != POSIX:
            return f"PathExpr({self.pattern!r}, flavour={self.flavour!r})"
        if c is None and not self.tags:
            return f"PathExpr({self.pattern!r})"
        extra = "".join(
            f", {label}=({', '.join(map(repr, cs))})"
            for label, cs in (
                (("requires", c.requires), ("ensures", c.ensures)) if c else ()
            )
            if cs
        )
        if self.tags:
            extra += f", tags={dict(self.tags)!r}"
        return f"PathExpr({self.pattern!r}{extra})"

    __str__ = __repr__

    # -- structural path operations -----------------------------------------

    def _last_seg(self) -> Seg | None:
        if self.parts and isinstance(self.parts[-1], Seg):
            return self.parts[-1]
        return None

    def _empty_static(self) -> bool:
        """An expression that is just "." or an anchor."""
        return not self.parts and (
            isinstance(self.head, _Rel) or isinstance(self.head, Root)
        )

    def _static_path(self) -> PurePosixPath | PureWindowsPath | None:
        if self.param_names or isinstance(self.head, Deferred):
            return None
        return PURE[self.flavour](_render_expr(self, {}))

    @property
    def parent(self) -> PathExpr:
        return _derived(self._parent(), "parent", (self,))

    def _parent(self) -> PathExpr:
        if self._last_seg() is not None:
            return _new(self.head, self.parts[:-1], flavour=self.flavour)
        if self._empty_static():
            return self
        h = self.head
        if not self.parts and isinstance(h, Deferred) and h.op in _NAME_OPS:
            # with_name/with_suffix/with_stem replace only the last segment, so
            # the parent is the base's (§2 counts; the replaced segment is
            # discarded as §6 permits).
            return h.base.parent
        return PathExpr(Deferred("parent", self), (), self.flavour)

    @property
    def parents(self) -> tuple[PathExpr, ...]:
        out: list[PathExpr] = []
        cur = self
        while cur._last_seg() is not None:
            cur = cur.parent
            out.append(cur)
        if not cur._empty_static():
            raise NotStaticError(
                f"The parents of {self.pattern!r} depend on unbound parameters"
            )
        return tuple(out)

    @property
    def name(self) -> Text:
        seg = self._last_seg()
        if seg is not None:
            return _text(seg.pieces, self)
        if self._empty_static():
            return Text(())
        return _text((Field(TextOp("name", self)),), self)

    def _suffix_split(self) -> tuple[tuple[Piece, ...], tuple[Piece, ...]] | None:
        """Split the last segment into (stem, suffix) pieces when statically decidable."""
        seg = self._last_seg()
        return None if seg is None else seg.suffix_split

    @property
    def suffix(self) -> Text:
        split = self._suffix_split()
        if split is not None:
            return _text(split[1], self)
        if self._empty_static():
            return Text(())
        return _text((Field(TextOp("suffix", self)),), self)

    @property
    def stem(self) -> Text:
        split = self._suffix_split()
        if split is not None:
            return _text(split[0], self)
        if self._empty_static():
            return Text(())
        return _text((Field(TextOp("stem", self)),), self)

    @property
    def suffixes(self) -> tuple[Text, ...]:
        seg = self._last_seg()
        if seg is not None and seg.literal is not None:
            return tuple(Text((s,)) for s in PurePosixPath(seg.literal).suffixes)
        if seg is not None and not any(_may_contain_dot(p) for p in seg.pieces):
            return ()
        if self._empty_static():
            return ()
        raise NotStaticError(
            f"The suffixes of {self.pattern!r} depend on unbound parameters"
        )

    def with_name(self, name: Any) -> PathExpr:
        return _derived(self._with_name(name), "with_name", (self, name))

    def _with_name(self, name: Any) -> PathExpr:
        text = _to_text(name)
        new = _text_as_segment(text, self.flavour)
        if self._last_seg() is not None:
            return PathExpr(self.head, self.parts[:-1] + (new,), self.flavour)
        if self._empty_static():
            raise PathOperationError(f"{self.pattern!r} has an empty name")
        return PathExpr(Deferred("with_name", self, text), (), self.flavour)

    def with_suffix(self, suffix: str) -> PathExpr:
        return _derived(self._with_suffix(suffix), "with_suffix", (self, suffix))

    def _with_suffix(self, suffix: str) -> PathExpr:
        if not isinstance(suffix, str):
            raise TypeError("suffix must be a str")
        if suffix and not suffix.startswith("."):
            raise PathOperationError(f"Invalid suffix {suffix!r}")
        if "/" in suffix or "\x00" in suffix:
            raise PathOperationError(f"Invalid suffix {suffix!r}")
        if self.flavour == WINDOWS and (problem := _flavour.text_problem(suffix)):
            raise PathOperationError(f"Invalid suffix {suffix!r}: {problem}")
        static = self._static_path()
        if static is not None:
            try:
                return self._renamed(static.with_suffix(suffix))
            except ValueError as e:
                raise PathOperationError(str(e)) from None
        split = self._suffix_split()
        if split is not None:
            stem, _ = split
            seg = _made_seg(_norm([*stem, suffix]), self.flavour)
            return _new(self.head, self.parts[:-1] + (seg,), flavour=self.flavour)
        if self._empty_static():
            raise PathOperationError(f"{self.pattern!r} has an empty name")
        return PathExpr(Deferred("with_suffix", self, suffix), (), self.flavour)

    def _renamed(self, path: PurePath) -> PathExpr:
        """``path``, which a name operation made of this static path."""
        _made_seg((path.name,), self.flavour)
        return _literal_expr(str(path), self.flavour)

    def with_stem(self, stem: Any) -> PathExpr:
        return _derived(self._with_stem(stem), "with_stem", (self, stem))

    def _with_stem(self, stem: Any) -> PathExpr:
        text = _fitting(_to_text(stem), self.flavour)
        static = self._static_path()
        if static is not None and text.literal is not None:
            try:
                out = static.with_stem(text.literal)
            except ValueError as e:
                raise PathOperationError(str(e)) from None
            if out.name == "..":
                raise PathOperationError(_NO_DOTDOT.format(str(static)))
            return self._renamed(out)
        split = self._suffix_split()
        if split is not None and text.literal is not None:
            _, suffix = split
            if suffix and not text.literal:
                raise PathOperationError(f"{self.pattern!r} has a non-empty suffix")
            name = Text(_norm([text.literal, *suffix]))
            if name.literal == "..":
                raise PathOperationError(_NO_DOTDOT.format(self.pattern))
            return self.with_name(name)
        if self._empty_static():
            raise PathOperationError(f"{self.pattern!r} has an empty name")
        return PathExpr(Deferred("with_stem", self, text), (), self.flavour)

    def relative_to(self, other: Any) -> PathExpr:
        """The path of self relative to other.

        Static when other is structurally a prefix of self, so a relation
        between unbound paths (``config.relative_to(root)``) needs no bindings.
        """
        return _derived(self._relative_to(other), "relative_to", (self, other))

    def _relative_to(self, other: Any) -> PathExpr:
        o = _coerce(other, at_head=True, flavour=self.flavour)
        if o.head == self.head and self.parts[: len(o.parts)] == o.parts:
            return PathExpr(REL, self.parts[len(o.parts) :], self.flavour)
        a, b = self._static_path(), o._static_path()
        if a is not None and b is not None:
            try:
                return _literal_expr(str(a.relative_to(b)), self.flavour)
            except ValueError as e:
                raise PathOperationError(str(e)) from None
        return PathExpr(Deferred("relative_to", self, o), (), self.flavour)

    def is_relative_to(self, other: Any) -> bool:
        """True if structurally a prefix; raises NotStaticError if it depends on bindings."""
        o = _coerce(other, at_head=True, flavour=self.flavour)
        if o.head == self.head and self.parts[: len(o.parts)] == o.parts:
            return True
        a, b = self._static_path(), o._static_path()
        if a is not None and b is not None:
            return a.is_relative_to(b)
        raise NotStaticError(
            f"Whether {self.pattern!r} is under {o.pattern!r} depends on bindings"
        )

    # -- binding and resolution ---------------------------------------------

    def bind(self, mapping: Any = None, /, **kw: Any) -> PathExpr[C, K, Q]:
        """Substitute some parameters, folding whatever becomes static.

        Values may be concrete (str, PathLike, ints for fields...) or symbolic:
        another PathExpr (rebasing), a Text, or a Param (renaming). Bindings
        come from a mapping, an object's fields (see `wend.bindings`) and
        keywords. Defaults are not applied: a parameter left unbound stays
        free, with its default (§3.1).
        """
        env = _make_env(mapping, kw)
        if not (self.param_names & env.keys()):
            return self
        for v in env.values():
            if isinstance(v, (PathExpr, Text)) and v.flavour != self.flavour:
                if isinstance(v, PathExpr):
                    raise _mixed(v, self.flavour)
                _fitting(v, self.flavour)
        out = _derived(_bind_expr(self, env), "bind", (self, env))
        if self.conditions is not None:
            from .conditions import attach, moved

            out = attach(out, moved(self.conditions, lambda b: b.bind(env)))
        if self.tags:
            out.__dict__["tags"] = self.tags
        return cast("PathExpr[C, K, Q]", out)  # the declarations, moved

    # rebase moves a declared Under base that lies under the old base, so a
    # literal base's identity does not survive it; only "under some base" does.
    # It is kept, as Under[str], in each phase that declared some Under; the
    # other atoms of that phase are dropped (sound, not precise).
    # (Never, not Any, for "whatever this phase declares": Any would make the
    # overloads overlap, and the later ones unreachable.)
    @overload
    def rebase(
        self: PathExpr[Under[Any], Any, Under[Any]], *args: Any
    ) -> PathExpr[Under[str], K, Under[str]]: ...
    @overload
    def rebase(
        self: PathExpr[Under[Any], Any, Never], *args: Any
    ) -> PathExpr[Under[str], K, Never]: ...
    @overload
    def rebase(
        self: PathExpr[Never, Any, Under[Any]], *args: Any
    ) -> PathExpr[C, K, Under[str]]: ...
    @overload
    def rebase(self, *args: Any) -> PathExpr[C, K, Q]: ...
    def rebase(self, *args: Any) -> PathExpr[Any, Any, Any]:
        """Move this path to a new base (§9).

        ``rebase(new)`` replaces the `base` this path was joined onto.
        ``rebase(old, new)`` replaces ``old`` wherever this path was built from
        it (a base, a path it is a sibling or cousin of, any expression in its
        derivation), re-applying the operations that built it; if this path
        was not built from ``old``, ``old`` must be a structural prefix.
        """
        if len(args) == 1:
            d = self.derivation
            if d is None or d.op != "join":
                raise ValueError(
                    f"{self.pattern!r} was not built by joining onto a base;"
                    " use rebase(old, new)"
                )
            old = d.args[0]
            new = _coerce(args[0], at_head=True, flavour=self.flavour)
            out = new / d.args[1]
        elif len(args) == 2:
            old = _coerce(args[0], at_head=True, flavour=self.flavour)
            new = _coerce(args[1], at_head=True, flavour=self.flavour)
            out = self._rebased(old, new)
        else:
            raise TypeError(f"rebase() takes 1 or 2 arguments ({len(args)} given)")
        if self.conditions is not None:
            from .conditions import attach, moved

            def move(b: PathExpr) -> PathExpr:
                r = _rederive(b, old, new, {})
                return b if r is None else r

            out = attach(out, moved(self.conditions, move))
        if self.tags:
            out = _carry(out, out)
            out.__dict__["tags"] = self.tags
        return out

    def _rebased(self, old: PathExpr, new: PathExpr) -> PathExpr:
        redone = _rederive(self, old, new, {})
        if redone is not None:
            return redone
        rel = self.relative_to(old)
        if isinstance(rel.head, Deferred):
            raise NotStaticError(
                f"{self.pattern!r} was not built from {old.pattern!r}, and"
                " it is not a structural prefix"
            )
        return new / rel

    def render(self, mapping: Any = None, /, **kw: Any) -> str:
        """Resolve to a canonical path string (equal to ``str(self.resolve(...))``).

        Bindings come from a mapping (keyed by name or `Param`), an object's
        fields (see `wend.bindings`) and keywords, which take precedence. A
        parameter given no binding takes its default, if it declares one
        (§3.1); otherwise it is a `MissingBindingError`.
        """
        env = _make_env(mapping, kw)
        if any(_is_symbolic(v) for v in env.values()):
            return self.bind(env).render()
        missing = self.param_names - env.keys()
        if missing:
            env = _with_defaults(self.params.values(), env, missing)
        s = _render_expr(self, env)
        if self.conditions is not None:
            from .conditions import guard

            return guard(self, s, env)
        return s

    def resolve(
        self,
        mapping: Any = None,
        /,
        *,
        cls: type = Path,
        **kw: Any,
    ) -> Any:
        """Resolve to a concrete path (``pathlib.Path`` unless ``cls`` is given).

        A parameter named ``cls`` is bound in ``mapping``; a ``cls=`` keyword
        is then the result type. Without it in ``mapping``, a ``cls=`` keyword
        on such an expression is ambiguous and raises `TypeError`.

        A Windows expression resolves to a ``Path`` only on Windows. Elsewhere
        no ``Path`` holds it, so ``cls`` must be given: ``PureWindowsPath``, or
        ``str`` (§16.7).
        """
        if cls is not Path and "cls" in self.param_names:
            from .errors import _check_option_keywords

            env = _make_env(mapping, kw)
            _check_option_keywords("resolve", self, env, [("cls", cls, Path)])
        if self.flavour == WINDOWS:
            _check_windows_class(self, cls)
        return cls(self.render(mapping, **kw))

    # -- matching, discovery, compilation (implemented in sibling modules) --

    def match(self, path: Any) -> Any:
        """Bindings that resolve to ``path``, None if none, AmbiguousMatchError if several."""
        from ._match import match

        return match(self, path)

    def match_all(
        self, path: Any, *, limit: int = 1000, fast: bool = True
    ) -> list[dict[str, Any]]:
        """All distinct verified bindings that render to ``path`` (up to ``limit``)."""
        from ._match import match_all

        return match_all(self, path, limit=limit, fast=fast)

    def glob(self, mapping: Any = None, /, **kw: Any) -> Any:
        """Discover existing paths matching this expression (see `wend.glob`
        for the options, including ``ambiguous=``)."""
        from ._fs import glob

        return glob(self, mapping, **kw)

    def compile(self) -> Any:
        """Compile to a specialised Python function, cached on the expression."""
        return self._compiled

    @cached_property
    def _compiled(self) -> Any:
        from ._compile import compile_expr

        return compile_expr(self)


# ---------------------------------------------------------------------------
# Construction
# ---------------------------------------------------------------------------


def _derived(result: PathExpr, op: str, args: tuple[Any, ...]) -> PathExpr:
    """``result``, recording that the public operation ``op`` built it from
    ``args`` (§9).

    A fresh result takes the derivation in place. One that already existed (an
    argument returned unchanged, or a result with its own derivation) is
    copied, keeping its cached state, so no shared expression is changed.
    """
    d = _new_tuple(Derivation, (op, args))
    if result.derivation is None:
        for a in args:
            if a is result:
                break
        else:
            result.__dict__["derivation"] = d
            return result
    if result.conditions is not None or result.tags:
        # Conditions and tags belong to the expression they were declared on
        # (§10, §13), and cached state (the compiled renderer) depends on them.
        out = PathExpr(result.head, result.parts, result.flavour)
    else:
        out = object.__new__(PathExpr)
        out.__dict__.update(result.__dict__)
    out.__dict__["derivation"] = d
    return out


_new_tuple = tuple.__new__


def _carry(e: PathExpr, meta: PathExpr) -> PathExpr:
    """A fresh copy of ``e`` with ``meta``'s derivation, conditions and tags."""
    out = PathExpr(e.head, e.parts, e.flavour)
    d = out.__dict__
    for k in ("derivation", "conditions", "tags"):
        v = meta.__dict__.get(k)
        if v is not None:
            d[k] = v
    return out


def _apply(op: str, args: tuple[Any, ...]) -> PathExpr:
    first = args[0]
    if op == "join":
        return first / args[1]
    if op == "parent":
        return first.parent
    if op == "bind":
        return first.bind(args[1])
    return getattr(first, op)(*args[1:])


def _rederive(e: Any, old: PathExpr, new: PathExpr, memo: dict[int, Any]) -> Any | None:
    """``e`` rebuilt with ``new`` in place of ``old`` throughout its
    derivation, or None when ``old`` is not among the expressions it was built
    from. Each operation is re-applied, so positions and structural decisions
    are those a fresh build would make."""
    key = id(e)
    if key in memo:
        return memo[key]
    out: Any = None
    if isinstance(e, PathExpr):
        if e == old:
            out = new
        elif e.derivation is not None:
            args = e.derivation.args
            redone = [_rederive(a, old, new, memo) for a in args]
            if any(r is not None for r in redone):
                out = _apply(
                    e.derivation.op,
                    tuple(
                        a if r is None else r for a, r in zip(args, redone, strict=True)
                    ),
                )
    elif isinstance(e, dict):
        redone = {k: _rederive(v, old, new, memo) for k, v in e.items()}
        if any(r is not None for r in redone.values()):
            out = {k: e[k] if r is None else r for k, r in redone.items()}
    memo[key] = out
    return out


def _check_literal(s: str) -> None:
    """Literal text is never NUL: no path can contain it (§1)."""
    if "\x00" in s:
        raise PathOperationError(f"{s!r} contains NUL, which no path can")


def _fstring_error() -> TypeError:
    return TypeError(
        "A Param was formatted into a plain string (an f-string or str.format); "
        "use a t-string instead, e.g. T(t'chunk_{idx:04d}')"
    )


def _mixed(e: PathExpr, flavour: Flavour) -> FlavourError:
    one, other = ("Windows", "POSIX") if e.flavour == WINDOWS else ("POSIX", "Windows")
    return FlavourError(
        f"{e.pattern!r} is a {one} expression, which a {other} one cannot take:"
        " build both with the same flavour="
    )


def _check_windows_class(e: PathExpr, cls: Any) -> None:
    """Refuse a path class that would read a Windows path by POSIX rules."""
    if getattr(cls, "parser", ntpath) is not ntpath:
        raise FlavourError(
            f"{e.pattern!r} is a Windows expression, and {cls.__name__} reads"
            " paths by POSIX rules here; use render(), or"
            " resolve(cls=pathlib.PureWindowsPath)"
        )


def _new(
    head: Head,
    parts: tuple[Part, ...],
    params: dict[str, Param] | None = None,
    flavour: Flavour = POSIX,
) -> PathExpr:
    """A PathExpr built without the dataclass ``__init__`` (construction is
    hot), with its parameter table when the caller already knows it."""
    e = object.__new__(PathExpr)
    d = e.__dict__
    d["head"] = head
    d["parts"] = parts
    if params is not None:
        d["params"] = params
        d["param_names"] = frozenset(params)
    if flavour != POSIX:
        d["flavour"] = flavour
    return e


# Parsed literal paths: the anchor and the segments. Segments are immutable
# and their cached properties are pure, so expressions can share them.
_LITERALS: dict[str, tuple[str, tuple[Seg, ...]]] = {}


def _literal_expr(s: str, flavour: Flavour = POSIX) -> PathExpr:
    s = _plain(s)  # a subclass may equal text it does not hold
    if flavour == WINDOWS:
        return _windows_literal(s)
    hit = _LITERALS.get(s)
    if hit is None:
        if has_marker(s):
            raise _fstring_error()
        _check_literal(s)
        p = PurePosixPath(s)
        anchor = p.anchor
        names = p.parts[1:] if anchor else p.parts
        hit = (anchor, tuple(Seg((n,)) for n in names))
        if len(_LITERALS) >= _CACHE_SIZE:
            _LITERALS.clear()
        _LITERALS[s] = hit
    anchor, segs = hit
    return _new(Root(anchor) if anchor else REL, segs, {})


def _windows_literal(s: str) -> PathExpr:
    if has_marker(s):
        raise _fstring_error()
    _check_literal(s)
    p = PureWindowsPath(s)
    if not _flavour.closed(p):
        raise PathOperationError(_flavour.open_anchor(s))
    segs = tuple(Seg((n,)) for n in _flavour.names_of(p))
    return _new(Root(p.anchor) if p.anchor else REL, segs, {}, WINDOWS)


_CACHE_SIZE = 4096


def _param_expr(p: Param, *, at_head: bool, flavour: Flavour = POSIX) -> PathExpr:
    kind = p.kind
    if kind is Kind.AUTO:
        kind = Kind.PATH if at_head else Kind.SEGMENT
    if kind in (Kind.PATH, Kind.ABSOLUTE):
        return _new(HeadParam(p), (), {p.name: p}, flavour)
    if kind is Kind.SEGMENT:
        return _new(REL, (Seg((Field(p, role="segment"),)),), {p.name: p}, flavour)
    return _new(REL, (Splice(p),), {p.name: p}, flavour)


def _coerce(x: Any, *, at_head: bool, flavour: Flavour = POSIX) -> PathExpr:
    """``x`` as an expression of ``flavour``. Strings, parameters and templates
    have none of their own and take it; an expression of the other flavour is
    refused, so a caller that does not name one takes POSIX expressions only."""
    if isinstance(x, PathExpr):
        if x.flavour != flavour:
            raise _mixed(x, flavour)
        return x
    if isinstance(x, Param):
        return _param_expr(x, at_head=at_head, flavour=flavour)
    if isinstance(x, Template):
        return _from_template(x, flavour)
    if isinstance(x, Text):
        return PathExpr(REL, (_text_as_segment(x, flavour),), flavour)
    if isinstance(x, (str, os.PathLike)):
        s = os.fspath(x)
        if isinstance(s, str):
            return _literal_expr(s, flavour)
    raise TypeError(f"Cannot use {type(x).__name__} as a path")


def _head_param(h: Deferred) -> Param | None:
    """The AUTO parameter at the root of a chain of deferred operations."""
    head: Any = h
    while isinstance(head, Deferred):
        head = head.base.head
    if isinstance(head, HeadParam) and head.param.kind is Kind.AUTO:
        return head.param
    return None


def _join_anchored(left: PathExpr, right: PathExpr) -> PathExpr | None:
    """``left / right`` on Windows where ``right`` starts at an anchor (§16.2), or
    None when it depends on the anchor ``left``'s unbound head will have. ``\\x``
    keeps left's drive, and ``C:x`` below the same drive is joined like ``x``."""
    assert isinstance(right.head, Root)
    anchor = right.head.anchor
    drive, root = _flavour.split_anchor(anchor)
    if isinstance(left.head, Root):
        base = left.head.anchor
    elif isinstance(left.head, _Rel) or (drive and root):
        base = ""
    else:
        return None
    joined = _flavour.join_anchor(base, anchor)
    if joined is None:
        return _new(Root(_flavour.rooted(base, anchor)), right.parts, flavour=WINDOWS)
    out = _new(Root(joined), left.parts + right.parts, flavour=WINDOWS)
    out.params  # noqa: B018 - surface declaration conflicts at construction
    return out


def _join(left: PathExpr, right: PathExpr) -> PathExpr:
    h = right.head
    flavour = left.flavour
    if isinstance(h, _Rel):
        out = _new(left.head, left.parts + right.parts, flavour=flavour)
    elif isinstance(left.head, _Rel) and not left.parts:
        return right  # "." is the identity for joins
    elif isinstance(h, Root) and flavour == POSIX:
        return right
    elif isinstance(h, Root) and (joined := _join_anchored(left, right)) is not None:
        return joined
    elif isinstance(h, HeadParam) and h.param.kind is Kind.AUTO:
        seg = Seg((Field(h.param, role="segment"),))
        out = _new(left.head, left.parts + (seg,) + right.parts, flavour=flavour)
    elif isinstance(h, HeadParam) and h.param.kind is Kind.ABSOLUTE:
        return right
    elif isinstance(h, Deferred) and (p := _head_param(h)) is not None:
        # An AUTO parameter at the root of a deferred operation is moving
        # below the head, where it is a segment: re-apply the operations to
        # it as one, so (base / P(name).with_suffix(x)) cannot escape base.
        seg = PathExpr(REL, (Seg((Field(p, role="segment"),)),), flavour)
        return _join(left, right.bind({p.name: seg}))
    else:
        arg = PathExpr(h, (), flavour)
        out = PathExpr(Deferred("join", left, arg), right.parts, flavour)
        out.params  # noqa: B018 - surface declaration conflicts at construction
        return out
    # Concatenation: merge the operands' cached parameter tables instead of
    # re-walking the tree (this also surfaces declaration conflicts now).
    merged = dict(left.params)
    rp = right.params
    if not rp and not isinstance(h, HeadParam):
        out.__dict__["params"] = merged
        out.__dict__["param_names"] = left.param_names
        return out
    for name, p in rp.items():
        prev = merged.setdefault(name, p)
        if prev != p:
            raise ParamConflictError(
                f"Conflicting declarations for {name!r}: {prev!r} vs {p!r}"
            )
    if isinstance(h, HeadParam):
        prev = merged.setdefault(h.param.name, h.param)
        if prev != h.param:
            raise ParamConflictError(f"Conflicting declarations for {h.param.name!r}")
    out.__dict__["params"] = merged
    out.__dict__["param_names"] = frozenset(merged)
    return out


def _split_spec(spec: str) -> tuple[str | Param, ...]:
    if not has_marker(spec):
        return (spec,) if spec else ()
    out: list[str | Param] = []
    pos = 0
    for m in MARKER_RE.finditer(spec):
        if m.start() > pos:
            out.append(spec[pos : m.start()])
        out.append(lookup_marker(m.group(1)))
        pos = m.end()
    if pos < len(spec):
        out.append(spec[pos:])
    return tuple(out)


# Set by ._union when it is imported (as wend's __init__ does): the types that
# offer alternatives, and the test for a t-string holding them (§11).
_ALTERNATIVES: tuple[type, ...] = ()
_has_alternatives: Any = None


def _is_alternation(x: Any) -> bool:
    """A union, or a t-string offering alternatives (§11)."""
    if isinstance(x, (str, PathExpr, Param)):
        return False
    if isinstance(x, Template):
        return _has_alternatives is not None and _has_alternatives(x)
    return isinstance(x, _ALTERNATIVES)


def _interp_pieces(interp: Interpolation) -> list[Piece]:
    v = interp.value
    conv = interp.conversion
    spec = _split_spec(interp.format_spec)
    if isinstance(v, Param):
        return [Field(v, conv, spec)]
    if isinstance(v, Text):
        if conv is None and not spec:
            return list(v.pieces)
        return [Field(v, conv, spec)]
    if isinstance(v, _ALTERNATIVES):
        raise TypeError(
            f"{interp.expression!r} offers alternatives: build the union with"
            " U(t'...') or '|', not T() or a name"
        )
    if isinstance(v, (PathExpr, Template)):
        raise TypeError(
            f"Cannot interpolate a path inside a segment ({interp.expression!r}); "
            "join paths with '/' instead"
        )
    if any(isinstance(s, Param) for s in spec):
        return [Field(Const(v), conv, spec)]
    s = format(_spec.convert(v, conv), "".join(spec))  # type: ignore[arg-type]
    if "/" in s or "\x00" in s:
        raise ValueError(
            f"Interpolation {interp.expression!r} formats to {s!r}, which contains a separator"
        )
    return [s]


# Built templates by structure: a t-string's strings and, for each
# interpolation, the type and value (a Param, str or int only: values whose
# equality decides their formatting), conversion and spec. Specs that refer
# to a Param by marker are not cached: the marker names an object, not a value.
_TEMPLATES: dict[tuple[Any, ...], tuple[Head, tuple[Part, ...], dict[str, Param]]] = {}
_CACHEABLE = (Param, str, int)


def _template_key(t: Template) -> tuple[Any, ...] | None:
    key: list[Any] = [t.strings]
    for i in t.interpolations:
        v = i.value
        tv = type(v)
        if tv not in _CACHEABLE or "\x00" in i.format_spec:
            return None
        key.append((tv, v, i.conversion, i.format_spec))
    return tuple(key)


def _from_template(t: Template, flavour: Flavour = POSIX) -> PathExpr:
    if flavour == WINDOWS:
        return _build_template(t, WINDOWS)
    key = _template_key(t)
    if key is not None:
        hit = _TEMPLATES.get(key)
        if hit is not None:
            head, parts, params = hit
            return _new(head, parts, dict(params))
    expr = _build_template(t)
    if key is not None and not isinstance(expr.head, Deferred):
        if len(_TEMPLATES) >= _CACHE_SIZE:
            _TEMPLATES.clear()
        _TEMPLATES[key] = (expr.head, expr.parts, expr.params)
    return expr


def _windows_template_anchor(text: str, alone: bool) -> tuple[str, str]:
    """The anchor of a Windows template that starts with ``text`` (its only
    text if ``alone``), and the text after it. No interpolation can be part of
    an anchor: ``//{server}/share`` has none a structure could rely on."""
    drive, root, rest = ntpath.splitroot(text)
    p = PureWindowsPath(text if alone else drive + root)
    if not _flavour.closed(p) or (drive[:1] in ("/", "\\") and not (root or alone)):
        raise PathOperationError(
            _flavour.open_anchor(text) + ", written out before any interpolation"
        )
    return p.anchor, rest


_WINDOWS_SEPARATORS = re.compile(r"[/\\]")


def _build_template(t: Template, flavour: Flavour = POSIX) -> PathExpr:
    windows = flavour == WINDOWS
    segments: list[list[str | Interpolation]] = [[]]
    anchor = ""
    for idx, item in enumerate(t):
        if isinstance(item, str):
            if "\x00" in item:
                if has_marker(item):
                    raise _fstring_error()
                _check_literal(item)
            if windows:
                if idx == 0:
                    alone = not t.interpolations
                    anchor, item = _windows_template_anchor(item, alone)
            elif idx == 0 and item.startswith("/"):
                anchor = (
                    "//"
                    if item.startswith("//") and not item.startswith("///")
                    else "/"
                )
            chunks = _WINDOWS_SEPARATORS.split(item) if windows else item.split("/")
            segments[-1].append(chunks[0])
            for c in chunks[1:]:
                segments.append([c])
        else:
            segments[-1].append(item)
    expr = PathExpr(Root(anchor) if anchor else REL, (), flavour)
    emitted = bool(anchor)
    for seg in segments:
        items = [x for x in seg if x != ""]
        if not items:
            continue
        if len(items) == 1 and isinstance(items[0], Interpolation):
            interp = items[0]
            if (
                interp.conversion is None
                and not interp.format_spec
                and isinstance(
                    interp.value, (Param, PathExpr, Template, Text, str, os.PathLike)
                )
            ):
                operand = _coerce(interp.value, at_head=not emitted, flavour=flavour)
                expr = _join(expr, operand)
                emitted = True
                continue
        pieces: list[Piece] = []
        for x in items:
            if isinstance(x, str):
                pieces.append(x)
            else:
                if isinstance(x.value, Text):
                    _fitting(x.value, flavour)
                pieces.extend(_interp_pieces(x))
        norm = _norm(pieces)
        if windows and any(isinstance(x, Interpolation) for x in items):
            seg_ = _made_seg(norm, WINDOWS)
        elif not norm or norm == (".",):
            continue
        else:
            seg_ = Seg(norm)
        expr = _join(expr, PathExpr(REL, (seg_,), flavour))
        emitted = True
    return expr


@overload
def P[CA, KA: Unspecified, QA](
    x: PathExpr[CA, KA, QA], *, flavour: Flavour | None = None
) -> PathExpr[CA, KA, QA]: ...
@overload
def P(
    x: str | os.PathLike[str] | Param | Template | Text = ".",
    *,
    flavour: Flavour | None = None,
) -> PathExpr: ...
def P(x: Any = ".", *, flavour: Flavour | None = None) -> PathExpr[Any, Any, Any]:
    """Make a path expression from a str, PathLike, Param, t-string, Text or PathExpr.

    ``flavour`` says whose rules the path follows: ``"posix"`` (the default, on
    every host) or ``"windows"``. It is never guessed from the text: ``C:/x`` and
    ``//server/x`` are POSIX paths too. What is joined onto the expression as a
    string, parameter or t-string takes its flavour; an expression keeps its own,
    and the two do not mix (docs/SEMANTICS.md §16).
    """
    if flavour is None:
        return x if isinstance(x, PathExpr) else _coerce(x, at_head=True)
    return _coerce(x, at_head=True, flavour=_flavour.check_flavour(flavour))


def T(template: Template, *, flavour: Flavour = POSIX) -> PathExpr:
    """Make a path expression from a t-string, POSIX unless ``flavour`` is
    ``"windows"`` (see `P`)."""
    if not isinstance(template, Template):
        raise TypeError("T() takes a t-string, e.g. T(t'data/{name}.csv')")
    return _from_template(template, _flavour.check_flavour(flavour))


# ---------------------------------------------------------------------------
# Value validation (shared by the interpreter, bind and the compiler)
# ---------------------------------------------------------------------------


def _plain(s: str) -> str:
    """The text ``s`` holds, as a plain str. A path is text: a str subclass
    (``class Split(str, Enum)``) may print, format or join as something else."""
    return s if type(s) is str else str.__str__(s)


def _fspath_str(name: str, v: Any) -> str:
    if isinstance(v, str):
        s = v
    elif isinstance(v, os.PathLike):
        s = os.fspath(v)
        if not isinstance(s, str):
            raise InvalidBindingError(
                f"{name}={show(v)}: bytes paths are not supported"
            )
    else:
        raise InvalidBindingError(
            f"{name}={show(v)}: expected str or os.PathLike (format other values inside a t-string field)"
        )
    s = _plain(s)
    if "\x00" in s:
        raise InvalidBindingError(f"{name}={s!r}: contains NUL")
    return s


def _segment_text(name: str, v: Any) -> str:
    """A segment value's text: a str or path as is, anything else formatted the
    way an f-string formats ``{v}``."""
    if isinstance(v, (str, os.PathLike)):
        return _fspath_str(name, v)
    if isinstance(v, (bytes, bytearray)):
        raise InvalidBindingError(
            f"{name}={show(v)}: decode bytes before using them in a path"
        )
    try:
        s = _plain(format(v, ""))
    except FORMAT_ERRORS as e:
        raise InvalidBindingError(
            f"{name}={show(v)} cannot be formatted: {e}"
        ) from None
    if "\x00" in s:
        raise InvalidBindingError(f"{name}={s!r}: contains NUL")
    return s


def seg_value(p: Param, v: Any) -> str:
    p.check(v)
    s = _segment_text(p.name, v)
    if "/" in s:
        raise InvalidBindingError(
            f"{p.name}={s!r} is not a single path segment; declare {p.name!r} with "
            f"SubPath({p.name!r}) to bind multi-segment paths"
        )
    if s in ("", ".", ".."):
        raise InvalidBindingError(f"{p.name}={s!r} is not a valid path segment")
    return s


def canonical(s: str) -> str:
    """str(PurePosixPath(s)), skipping the parse when s is already canonical."""
    if s == "." or s == "/" or s == "//":
        return s
    if (
        s
        and s[-1] != "/"
        and "//" not in s[1:]
        and "/./" not in s
        and not s.startswith("./")
        and not s.endswith("/.")
    ):
        return s
    return str(PurePosixPath(s))


def head_value(p: Param, v: Any) -> str:
    p.check(v)
    s = canonical(_fspath_str(p.name, v))
    if p.kind is Kind.ABSOLUTE and not s.startswith("/"):
        raise InvalidBindingError(f"{p.name}={s!r} must be an absolute path")
    return s


def splice_value(p: Param, v: Any) -> list[str]:
    p.check(v)
    s = canonical(_fspath_str(p.name, v))
    if s.startswith("/"):
        raise InvalidBindingError(f"{p.name}={s!r} must be a relative path")
    if s == ".":
        return []
    parts = s.split("/")
    if ".." in parts:
        raise InvalidBindingError(f"{p.name}={s!r} must not contain '..'")
    return parts


def windows_head_value(p: Param, v: Any) -> str:
    p.check(v)
    s = _fspath_str(p.name, v)
    return _flavour.parse_head(p.name, s, p.kind is Kind.ABSOLUTE)


def windows_splice_value(p: Param, v: Any) -> list[str]:
    p.check(v)
    return _flavour.parse_subpath(p.name, _fspath_str(p.name, v))


def format_field(f: Field, v: Any, spec: str) -> str:
    try:
        s = _plain(format(_spec.convert(v, f.conversion), spec))
    except FORMAT_ERRORS as e:
        raise InvalidBindingError(
            f"Cannot format {show(v)} with {f.pattern}: {e}"
        ) from None
    if "/" in s or "\x00" in s:
        raise InvalidBindingError(
            f"{f.pattern} formats {show(v)} to {s!r}, which contains a separator"
        )
    dot_free, non_empty = f.facts
    if (dot_free and "." in s) or (non_empty and not s):
        raise InvalidBindingError(
            f"{f.pattern} formats {show(v)} to {s!r}, breaking its format type"
        )
    return s


def spec_text(p: Param, v: Any) -> str:
    """The text a value bound to ``p`` gives inside a format spec (``{x:{p}}``),
    formatted as an f-string formats a nested replacement field."""
    try:
        return _plain(format(v, ""))
    except FORMAT_ERRORS as e:
        raise InvalidBindingError(
            f"{p.name}={show(v)} cannot be formatted into a format spec: {e}"
        ) from None


# -- values that render unlike what they stand for (§3.3, `wend._alike`) --------
#
# ``type(v) is not p._exact`` first: it settles nearly every value.


def _checked_spec_text(p: Param, v: Any) -> str:
    s = spec_text(p, v)
    if p._promises and type(v) is not p._exact:
        compare(p, v, s, partial(spec_text, p), f"the format spec {{{p.name}}}")
    return s


def _checked_field(f: Field, p: Param | None, v: Any, spec: str) -> str:
    """`format_field` for the value ``v`` of ``p`` (None: no parameter's)."""
    s = format_field(f, v, spec)
    if p is not None and p._promises and type(v) is not p._exact:
        where = Field(p, f.conversion, (spec,) if spec else ()).pattern
        compare(p, v, s, lambda o: format_field(f, o, spec), where)
    return s


def _checked_seg(p: Param, v: Any) -> str:
    s = seg_value(p, v)
    if p._promises and type(v) is not p._exact:
        compare(p, v, s, partial(_segment_text, p.name), f"{{{p.name}}}")
    return s


def _path_text(p: Param, v: Any, flavour: Flavour = POSIX) -> str:
    s = _fspath_str(p.name, v)
    return canonical(s) if flavour == POSIX else str(PureWindowsPath(s))


def _checked_head(p: Param, v: Any, flavour: Flavour = POSIX) -> str:
    s = head_value(p, v) if flavour == POSIX else windows_head_value(p, v)
    if p._promises and type(v) is not p._exact:
        compare(p, v, s, partial(_path_text, p, flavour=flavour), f"{{{p.name}}}")
    return s


def _checked_splice(p: Param, v: Any, flavour: Flavour = POSIX) -> list[str]:
    parts = splice_value(p, v) if flavour == POSIX else windows_splice_value(p, v)
    if p._promises and type(v) is not p._exact:
        text = ("/" if flavour == POSIX else "\\").join(parts) or "."
        compare(p, v, text, partial(_path_text, p, flavour=flavour), f"{{{p.name}...}}")
    return parts


def check_seg(s: str) -> str:
    if s in ("", ".", ".."):
        raise InvalidBindingError(
            f"Segment renders to {s!r}, which is not a valid path segment"
        )
    return s


# ---------------------------------------------------------------------------
# Interpreter (the reference semantics)
# ---------------------------------------------------------------------------


def _make_env(mapping: Any, kw: dict[str, Any]) -> dict[str, Any]:
    """The bindings given as ``mapping`` (a mapping keyed by name or `Param`,
    or an object whose fields bind by name) and keywords, by name."""
    env: dict[str, Any] = {}
    if mapping is not None:
        if type(mapping) is not dict and not isinstance(mapping, Mapping):
            from ._bindings import object_bindings

            mapping = object_bindings(mapping)
        for k, v in mapping.items():
            env[k.name if isinstance(k, Param) else k] = v
    env.update(kw)
    return env


_SYMBOLIC = (PathExpr, Text, Param, Template)


def _is_symbolic(v: Any) -> bool:
    return isinstance(v, _SYMBOLIC)


def _with_defaults(
    params: Any, env: dict[str, Any], missing: frozenset[str]
) -> dict[str, Any]:
    """``env`` with each ``missing`` name bound to its parameter's default
    (§3.1). Raises `MissingBindingError` for those without one."""
    filled = dict(env)
    for p in params:
        if p.name in missing and p.default is not NO_DEFAULT:
            filled[p.name] = p.default
    if len(filled) - len(env) != len(missing):
        raise MissingBindingError(set(missing - filled.keys()))
    return filled


def _combine(base: str, segs: list[str]) -> str:
    if not segs:
        return base or "."
    tail = "/".join(segs)
    if not base or base == ".":
        return tail
    if base.endswith("/"):
        return base + tail
    return base + "/" + tail


def _render_spec(spec: tuple[str | Param, ...], env: Mapping[str, Any]) -> str:
    """A dynamic format spec's text: each nested parameter, checked against its
    declaration, formatted as ``format(v, "")``."""
    out = []
    for s in spec:
        if isinstance(s, str):
            out.append(s)
        else:
            v = env[s.name]
            s.check(v)
            out.append(_checked_spec_text(s, v))
    return "".join(out)


def _render_field(f: Field, env: Mapping[str, Any]) -> str:
    src = f.source
    p: Param | None = None
    if isinstance(src, Param):
        p = src
        v = env[src.name]
        if f.role == "segment":
            return _checked_seg(src, v)
        src.check(v)
    elif isinstance(src, Text):
        v = _render_pieces(src.pieces, env)
    elif isinstance(src, TextOp):
        v = _render_textop(src, env)
    else:
        v, p = src.value, src.param
    spec = f.static_spec
    if spec is None:
        spec = _render_spec(f.spec, env)
    return _checked_field(f, p, v, spec)


def _render_pieces(pieces: tuple[Piece, ...], env: Mapping[str, Any]) -> str:
    return "".join(p if isinstance(p, str) else _render_field(p, env) for p in pieces)


def _render_textop(t: TextOp, env: Mapping[str, Any]) -> str:
    return getattr(PURE[t.base.flavour](_render_expr(t.base, env)), t.op)


def _bound_dotdot(op: str, name: Text) -> InvalidBindingError:
    return InvalidBindingError(
        f"{op}({name.pattern}) renders to '..', which is not a valid path segment"
    )


def _render_deferred(d: Deferred, env: Mapping[str, Any]) -> str:
    p = PURE[d.base.flavour](_render_expr(d.base, env))
    try:
        if d.op == "parent":
            r = p.parent
        elif d.op == "join":
            r = p / _render_expr(d.arg, env)
        elif d.op == "with_suffix":
            r = p.with_suffix(d.arg)
        elif d.op == "with_name":
            r = p.with_name(_render_pieces(d.arg.pieces, env))
        elif d.op == "with_stem":
            r = p.with_stem(_render_pieces(d.arg.pieces, env))
        elif d.op == "relative_to":
            r = p.relative_to(_render_expr(d.arg, env))
        else:  # pragma: no cover
            raise AssertionError(d.op)
    except InvalidBindingError:
        raise  # a binding inside the operation is invalid, not the operation
    except ValueError as e:
        raise PathOperationError(str(e)) from None
    if d.op in _NAME_OPS:
        name = r.name
        if name == "..":  # only a name the program wrote may be (§5)
            if d.op == "with_stem":
                raise PathOperationError(_NO_DOTDOT.format(str(p)))
            if d.op == "with_name" and d.arg.literal != "..":
                raise _bound_dotdot("with_name", d.arg)
        _made_seg((name,), d.base.flavour)
    return str(r)


def _render_windows(e: PathExpr, env: Mapping[str, Any]) -> str:
    """`_render_expr` for a Windows expression (§16)."""
    h = e.head
    if isinstance(h, _Rel):
        base = ""
    elif isinstance(h, Root):
        base = h.anchor
    elif isinstance(h, HeadParam):
        base = _checked_head(h.param, env[h.param.name], WINDOWS)
    else:
        base = _render_deferred(h, env)
    names: list[str] = []
    for part in e.parts:
        if isinstance(part, Splice):
            names.extend(_checked_splice(part.param, env[part.param.name], WINDOWS))
        elif part.literal is not None:
            names.append(part.literal)
        else:
            names.append(_flavour.check_name(_render_pieces(part.pieces, env)))
    return _flavour.combine(base, names)


def _render_expr(e: PathExpr, env: Mapping[str, Any]) -> str:
    if e.flavour == WINDOWS:
        return _render_windows(e, env)
    h = e.head
    if isinstance(h, _Rel):
        base = ""
    elif isinstance(h, Root):
        base = h.anchor
    elif isinstance(h, HeadParam):
        base = _checked_head(h.param, env[h.param.name])
    else:
        base = _render_deferred(h, env)
    segs: list[str] = []
    for part in e.parts:
        if isinstance(part, Seg):
            lit = part.literal
            if lit is not None:
                segs.append(lit)
            else:
                s = _render_pieces(part.pieces, env)
                segs.append(check_seg(s) if part.needs_check else s)
        else:
            segs.extend(_checked_splice(part.param, env[part.param.name]))
    return _combine(base, segs)


# ---------------------------------------------------------------------------
# Binding (partial evaluation by rebuilding through the smart constructors)
# ---------------------------------------------------------------------------


def _bind_spec(
    spec: tuple[str | Param, ...], env: Mapping[str, Any]
) -> tuple[str | Param, ...]:
    out: list[str | Param] = []
    for s in spec:
        if isinstance(s, Param) and s.name in env:
            v = env[s.name]
            if isinstance(v, Param):
                out.append(v)
            else:
                s.check(v)  # as `_render_spec` does: they accept the same values
                out.append(_checked_spec_text(s, v))
        else:
            out.append(s)
    merged: list[str | Param] = []
    for s in out:
        if isinstance(s, str) and merged and isinstance(merged[-1], str):
            merged[-1] = merged[-1] + s
        elif s != "":
            merged.append(s)
    return tuple(merged)


def _bind_field(f: Field, env: Mapping[str, Any]) -> list[Piece]:
    spec = _bind_spec(f.spec, env)
    static = all(isinstance(s, str) for s in spec)
    spec_str = "".join(spec) if static else None  # type: ignore[arg-type]
    src = f.source

    def finish(value_source: Any, concrete: bool, value: Any = None) -> list[Piece]:
        # Validate against the original field's guarantees so that bind and
        # render accept exactly the same values.
        if concrete and spec_str is not None:
            p = value_source.param if isinstance(value_source, Const) else None
            return [_checked_field(f, p, value, spec_str)]
        return [Field(value_source, f.conversion, spec, f.role)]

    if isinstance(src, Param):
        if src.name not in env:
            return [Field(src, f.conversion, spec, f.role)]
        v = env[src.name]
        if f.role == "segment":
            if isinstance(v, Param):
                if v.kind not in (Kind.AUTO, Kind.SEGMENT):
                    raise InvalidBindingError(
                        f"Cannot rename segment {src.name!r} to {v!r}"
                    )
                return [Field(v, role="segment")]
            if isinstance(v, PathExpr):
                if (
                    isinstance(v.head, _Rel)
                    and len(v.parts) == 1
                    and isinstance(v.parts[0], Seg)
                ):
                    return list(v.parts[0].pieces)
                raise InvalidBindingError(
                    f"{src.name!r} must be bound to a single segment, got {v!r}"
                )
            if isinstance(v, Text):
                return list(_text_as_segment(v).pieces)
            return [_checked_seg(src, v)]
        if isinstance(v, Param):
            return [Field(v, f.conversion, spec)]
        if isinstance(v, Text):
            if f.conversion is None and not spec:
                return list(v.pieces)
            return finish(v, v.literal is not None, v.literal)
        if isinstance(v, (PathExpr, Template)):
            raise InvalidBindingError(f"Cannot bind field {f.pattern} to a path")
        src.check(v)
        return finish(Const(v, src), True, v)
    if isinstance(src, Text):
        t = Text(_bind_pieces(src.pieces, env))
        if f.conversion is None and not spec:
            return list(t.pieces)
        return finish(t, t.literal is not None, t.literal)
    if isinstance(src, TextOp):
        t = getattr(_bind_expr(src.base, env), src.op)
        if f.conversion is None and not spec:
            return list(t.pieces)
        return finish(t, t.literal is not None, t.literal)
    return finish(src, True, src.value)


def _bind_pieces(
    pieces: tuple[Piece, ...], env: Mapping[str, Any]
) -> tuple[Piece, ...]:
    out: list[Piece] = []
    for p in pieces:
        if isinstance(p, str) or not (p.param_names & env.keys()):
            out.append(p)
        else:
            out.extend(_bind_field(p, env))
    return _norm(out)


def _bind_head(h: Head, env: Mapping[str, Any], flavour: Flavour) -> PathExpr:
    if isinstance(h, _Rel) or isinstance(h, Root):
        return PathExpr(h, (), flavour)
    if isinstance(h, HeadParam):
        p = h.param
        if p.name not in env:
            return PathExpr(h, (), flavour)
        v = env[p.name]
        if isinstance(v, Param):
            return _param_expr(v, at_head=True, flavour=flavour)
        if isinstance(v, Template):
            v = _from_template(v, flavour)
        if isinstance(v, PathExpr):
            if p.kind is Kind.ABSOLUTE and v.is_absolute() is False:
                raise InvalidBindingError(
                    f"{p.name!r} must be bound to an absolute path"
                )
            return v
        if isinstance(v, Text):
            raise InvalidBindingError(f"Cannot bind path {p.name!r} to text")
        return _literal_expr(_checked_head(p, v, flavour), flavour)
    base = _bind_expr(h.base, env)
    arg: Any = h.arg
    if isinstance(arg, PathExpr):
        arg = _bind_expr(arg, env)
    elif isinstance(arg, Text):
        bound = Text(_bind_pieces(arg.pieces, env))
        if h.op == "with_name" and bound.literal == ".." != arg.literal:
            raise _bound_dotdot("with_name", arg)
        arg = bound
    if h.op == "parent":
        return base.parent
    if h.op == "join":
        return _join(base, arg)
    if h.op == "with_suffix":
        return base.with_suffix(arg)
    if h.op == "with_name":
        return base.with_name(arg)
    if h.op == "with_stem":
        return base.with_stem(arg)
    if h.op == "relative_to":
        return base.relative_to(arg)
    raise AssertionError(h.op)  # pragma: no cover


def _bound_parts(
    part: Part, env: Mapping[str, Any], flavour: Flavour
) -> tuple[Part, ...]:
    if isinstance(part, Seg):
        if not (part.param_names & env.keys()):
            return (part,)
        pieces = _bind_pieces(part.pieces, env)
        if len(pieces) == 1 and isinstance(pieces[0], str):
            check_seg(pieces[0])
            if "/" in pieces[0]:  # a Text bound into a segment
                raise InvalidBindingError(
                    f"Segment renders to {pieces[0]!r}, which contains a separator"
                )
        elif not pieces:
            check_seg("")
        if flavour == WINDOWS and (problem := _piece_problem(pieces)):
            raise InvalidBindingError(
                f"Segment renders to {_pieces_pattern(pieces)!r}, which is not a"
                f" valid Windows name: {problem}"
            )
        return (Seg(pieces),)
    p = part.param
    if p.name not in env:
        return (part,)
    v = env[p.name]
    if isinstance(v, Param):
        return (Splice(v),)
    if isinstance(v, Template):
        v = _from_template(v, flavour)
    if isinstance(v, PathExpr):
        if not isinstance(v.head, _Rel):
            raise InvalidBindingError(
                f"{p.name!r} must be bound to a relative path, got {v!r}"
            )
        return v.parts
    return tuple(Seg((s,)) for s in _checked_splice(p, v, flavour))


def _bind_expr(e: PathExpr, env: Mapping[str, Any]) -> PathExpr:
    if not (e.param_names & env.keys()):
        return e
    flavour = e.flavour
    out = _bind_head(e.head, env, flavour)
    # Every bound part is relative, so joining it is concatenation: collect
    # the parts and build once.
    parts = list(out.parts)
    keys = env.keys()
    for part in e.parts:
        if (
            part.param_names & keys
            if isinstance(part, Seg)
            else part.param.name in keys
        ):
            parts.extend(_bound_parts(part, env, flavour))
        else:
            parts.append(part)
    if e._direct:
        for v in env.values():
            if isinstance(v, _SYMBOLIC):
                break
        else:
            # Concrete values add no parameters, and in an expression without
            # derived text or deferred operations no other parameter can
            # fold away, so the table is the old one without them.
            params = {k: p for k, p in e.params.items() if k not in env}
            return _new(out.head, tuple(parts), params, flavour)
    result = _new(out.head, tuple(parts), flavour=flavour)
    result.params  # noqa: B018 - surface declaration conflicts now
    return result

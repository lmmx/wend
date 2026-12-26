"""Typed bindings: the paths of an expression, each one an instance of a class
(research prototype; see docs/journal/2026-12-24-typed-bindings.md).

A t-string is a plain ``Template`` to a type checker, so an expression built
from one cannot say which parameters it has. A class can. `Records` relates
the two::

    @dataclass(frozen=True)
    class Shard:
        root: str
        split: Literal["train", "val"]
        idx: int

    root, split, idx = Param("root"), Param("split"), Param("idx")
    shards = Records(Shard, P(root) / split / T(t"{idx:05d}.parquet"))

    shards.render(root="/d", split="train", idx=7)   # typed as Shard(...) is
    shards.render(root="/d", split="trian", idx=7)   # an error to the checker
    shard = shards.match("/d/train/00007.parquet")   # Shard | None

Who establishes what:

- **the checker**: each call of ``render`` and ``resolve`` against the class's
  own constructor, and each use of a recovered value against its fields;
- **`Records` itself, once, when it is made**: that the class's fields are the
  expression's parameters and that the two declarations agree. It raises if
  not, so a mistake in a module-level declaration fails at import;
- **each match**: that every value is of its field's type, and that the
  instance, built by calling the class, renders to the path. No value is cast.

``shards.expr`` is the expression, an ordinary `PathExpr` with its parameters
declared by the class, and with the conditions (and their types) it had. The
dynamic API is unchanged and takes the same instances:
``shards.expr.checked(shard)``. A path derived from an expression (``parent``,
``rebase``, a partial ``bind``) has other parameters, so derive first and make
`Records` of the result.
"""

from __future__ import annotations

import dataclasses
import enum
import inspect
import os
import types
import typing
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path, PurePath
from typing import (
    TYPE_CHECKING,
    Any,
    Generic,
    Literal,
    NamedTuple,
    ParamSpec,
    TypeVar,
    cast,
)

from .._bindings import object_bindings
from .._expr import (
    Deferred,
    HeadParam,
    PathExpr,
    Splice,
    _is_symbolic,
    _make_env,
    canonical,
)
from .._match import Match
from .._params import Param, _same_choices
from ..errors import AmbiguousMatchError, InvalidBindingError, WendError, show


if TYPE_CHECKING:
    from pydantic import GetCoreSchemaHandler, GetJsonSchemaHandler
    from pydantic_core import core_schema

    from ..conditions import Step


__all__ = ["RecordError", "Records", "check_fields"]


class RecordError(WendError, TypeError):
    """A class that cannot describe the bindings of an expression: other
    names, a type that cannot be checked, or one the parameters contradict."""


# ---------------------------------------------------------------------------
# Field types: only those whose values the runtime can recognise
# ---------------------------------------------------------------------------


class _Type(NamedTuple):
    """An annotation as a set of values: the instances of ``classes``, and the
    ``members`` of its Literals. ``any`` is the annotation Any or object."""

    classes: tuple[type, ...]
    members: tuple[Any, ...]
    any: bool = False

    def has(self, v: Any) -> bool:
        """Whether ``v`` is a value of the annotation. A Literal's member is
        the same value of the same type: True is not Literal[1]."""
        return (
            self.any
            or isinstance(v, self.classes)
            or any(type(v) is type(m) and v == m for m in self.members)
        )

    @property
    def types(self) -> tuple[type, ...]:
        """The classes to read text as, in order, without repeats."""
        return tuple(dict.fromkeys((*self.classes, *map(type, self.members))))

    @property
    def listed(self) -> tuple[Any, ...] | None:
        """Every value, if the annotation is Literals and enumerations (and
        None); None if it is not a list. A member then reads back as itself,
        where ``Level("1")`` finds no ``Level.LOW``."""
        out = list(self.members)
        for c in self.classes:
            if issubclass(c, enum.Enum) and not issubclass(c, enum.Flag):
                out.extend(c)
            elif c is types.NoneType:
                out.append(None)
            else:
                return None
        return tuple(out) if out != [None] and not self.any else None

    @property
    def textual(self) -> bool:
        """Whether every value is a str or a path."""
        return not self.any and all(
            issubclass(t, str) or hasattr(t, "__fspath__") for t in self.types
        )


def _field_type(ann: Any, where: str) -> _Type:
    """``ann`` as a set of values, or RecordError if membership cannot be
    decided by looking at a value. A type the runtime cannot check (a
    NewType, ``list[int]``, a Protocol) would be a claim nobody verified."""
    if ann is Any or ann is object:
        return _Type((), (), True)
    if ann is None:
        return _Type((types.NoneType,), ())
    if isinstance(ann, typing.TypeAliasType):
        return _field_type(ann.__value__, where)
    origin = typing.get_origin(ann)
    if origin in (typing.Annotated, typing.Final, typing.ReadOnly):
        return _field_type(typing.get_args(ann)[0], where)
    if origin is Literal:
        return _Type((), typing.get_args(ann))
    if origin in (typing.Union, types.UnionType):
        parts = [_field_type(a, where) for a in typing.get_args(ann)]
        return _Type(
            tuple(c for p in parts for c in p.classes),
            tuple(m for p in parts for m in p.members),
            any(p.any for p in parts),
        )
    if (
        isinstance(ann, type)
        and origin is None
        and not typing.is_typeddict(ann)
        and not getattr(ann, "_is_protocol", False)
    ):
        return _Type((ann,), ())
    raise RecordError(
        f"{where}: whether a value is a {ann!r} cannot be checked at run time."
        " Use a class, a Literal, or a union of them"
    )


def _declared_names(cls: type) -> tuple[str, ...]:
    """The fields an instance of ``cls`` binds, as `wend.bindings` reads it."""
    if dataclasses.is_dataclass(cls):
        return tuple(f.name for f in dataclasses.fields(cls))
    attrs = getattr(cls, "__attrs_attrs__", None)
    if attrs is not None:
        return tuple(a.name for a in attrs)
    model = getattr(cls, "__pydantic_fields__", None)
    if isinstance(model, dict):
        return tuple(model)
    named = getattr(cls, "_fields", None)
    if issubclass(cls, tuple) and isinstance(named, tuple):
        return named
    raise RecordError(
        f"{cls.__name__} declares no fields: use a dataclass, a NamedTuple, an"
        " attrs class or a Pydantic model"
    )


def _fields(cls: Any) -> dict[str, _Type]:
    if not isinstance(cls, type):
        raise RecordError(f"{cls!r} is not a class with fields")
    names = _declared_names(cls)
    # The checker types a call by the constructor and a value by the fields,
    # so the two must have the same names (no InitVar, alias, or *args).
    made_by = tuple(inspect.signature(cls).parameters)
    if set(made_by) != set(names):
        raise RecordError(
            f"{cls.__name__} is constructed from {sorted(made_by)}, but its"
            f" fields are {sorted(names)}"
        )
    try:
        hints = typing.get_type_hints(cls, include_extras=True)
    except NameError as e:
        raise RecordError(
            f"The annotations of {cls.__name__} cannot be read ({e})"
        ) from None
    # A field with no annotation (attrs' ``attr.ib(type=int)``) is typed by the
    # checkers in the instance and not in the constructor. Read as Any here,
    # its type would be a claim that nothing checks, so it is refused.
    untyped = [n for n in names if n not in hints]
    if untyped:
        raise RecordError(f"{cls.__name__} has no annotation for {untyped}")
    return {n: _field_type(hints[n], f"{cls.__name__}.{n}") for n in names}


def _agree(name: str, t: _Type, p: Param, where: str) -> None:
    """Raise RecordError unless every value of the field's type is one the
    parameter's own declaration may accept."""
    if t.any:
        return
    if p.type is not None:
        allowed = _field_type(_as_union(p.type), f"The type of {p!r}")
        if (
            not allowed.any
            and not all(allowed.has(m) for m in t.members)
            or not all(issubclass(c, allowed.classes) for c in t.classes)
        ):
            raise RecordError(f"{where}.{name} and {p!r} declare different types")
    if p.choices is not None:
        # Every choice must be a value of the field (or it could never be
        # given or read), and every Literal member a choice.
        if not all(t.has(c) for c in p.choices) or not all(
            any(type(m) is type(c) and m == c for c in p.choices) for m in t.members
        ):
            raise RecordError(f"{where}.{name} and {p!r} declare different values")


def _as_union(declared: Any) -> Any:
    """The type a Param declares, as an annotation (a tuple is a union)."""
    return typing.Union[declared] if isinstance(declared, tuple) else declared  # noqa: UP007


def check_fields(cls: type, target: PathExpr[Any, Any, Any] | Step) -> None:
    """Raise `RecordError` unless an instance of ``cls`` binds every parameter
    ``target`` (an expression or a `wend.Step`) needs, at types its parameters
    accept. Fields it does not use are allowed, as `wend.bindings` allows them.

    ``step(Run(...))`` and ``step.bind(Run(...))`` are then calls whose names
    and types the checker has seen, at the constructor of ``Run``."""
    fields = _fields(cls)
    exprs = [target] if isinstance(target, PathExpr) else list(target.paths.values())
    for e in exprs:
        missing = e.required_params() - fields.keys()
        if missing:
            raise RecordError(
                f"{cls.__name__} has no field for {sorted(missing)} of {e.pattern!r}"
            )
        for name, p in e.params.items():
            if name in fields:
                _agree(name, fields[name], p, cls.__name__)


# ---------------------------------------------------------------------------
# Refining the expression
# ---------------------------------------------------------------------------


def _path_params(e: PathExpr[Any, Any, Any]) -> set[str]:
    """The parameters used as whole paths (a head or a SubPath)."""
    out: set[str] = set()
    h = e.head
    if isinstance(h, HeadParam):
        out.add(h.param.name)
    elif isinstance(h, Deferred):
        out |= _path_params(h.base)
        if isinstance(h.arg, PathExpr):
            out |= _path_params(h.arg)
    out |= {part.param.name for part in e.parts if isinstance(part, Splice)}
    return out


def _refined(p: Param, t: _Type, where: str) -> Param:
    """``p``, declaring what the field's type says, so that matching reads
    text as that type. The kind and the default are the parameter's own."""
    if t.any:
        return p
    choices = p.choices
    if t.listed is not None and (choices is None or t.members):
        choices = frozenset(t.listed)
        if len(choices) != len(t.listed):  # {1, True}: a set keeps one (#95)
            raise RecordError(f"{where}.{p.name}: two of {t.listed} are equal")
    # A str or a path is read as text here and converted by `_value`: a head
    # and a SubPath read only text, whatever type they declare.
    declared = None if t.textual else t.types
    if declared == p.type and _same_choices(choices, p.choices):
        return p
    kw: dict[str, Any] = {"default": p.default} if p.has_default else {}
    try:
        return Param(
            p.name,
            p.kind,
            type=declared[0] if declared and len(declared) == 1 else declared,
            choices=choices,
            **kw,
        )
    except InvalidBindingError as e:  # the parameter's default is no such value
        raise RecordError(f"{where}.{p.name} and {p!r} disagree: {e}") from None


S = ParamSpec("S")
B = TypeVar("B")
E = TypeVar("E", bound=PathExpr[Any, Any, Any])
_LIMIT = 1000


class Records(Generic[S, B, E]):  # noqa: UP046
    """The paths of ``expr``, each one an instance of ``cls`` (see the module
    docstring).

    For a type checker, ``S`` is how ``cls`` is constructed, ``B`` its
    instances and ``E`` the type of the expression, with what it declares."""

    __slots__ = ("_fields", "cls", "expr")

    cls: Callable[S, B]
    expr: E

    def __init__(self, cls: Callable[S, B], expr: E) -> None:
        self._fields = _fields(cls)
        self.cls = cls
        where = cast("type", cls).__name__
        params = expr.params
        if params.keys() != self._fields.keys():
            unknown = sorted(self._fields.keys() - params.keys())
            missing = sorted(params.keys() - self._fields.keys())
            raise RecordError(
                f"{where} does not describe {expr.pattern!r}:"
                + (f" no parameter {unknown}" if unknown else "")
                + (" and" if unknown and missing else "")
                + (f" no field {missing}" if missing else "")
            )
        paths = _path_params(expr)
        refined = {}
        for name, p in params.items():
            t = self._fields[name]
            _agree(name, t, p, where)
            if name in paths and not t.any and not t.textual:
                raise RecordError(
                    f"{where}.{name} is a whole path in {expr.pattern!r}: it"
                    " holds a str or a path"
                )
            new = _refined(p, t, where)
            if new is not p:
                refined[name] = new
        self.expr = cast("E", expr.bind(refined)) if refined else expr

    def __repr__(self) -> str:
        return f"Records({cast('type', self.cls).__name__}, {self.expr.pattern!r})"

    # -- bindings to paths --------------------------------------------------

    def render(self, *args: S.args, **kwargs: S.kwargs) -> str:
        """The path of ``cls(*args, **kwargs)``, as text."""
        return self.text(self.cls(*args, **kwargs))

    def resolve(self, *args: S.args, **kwargs: S.kwargs) -> Path:
        """The path of ``cls(*args, **kwargs)``."""
        return Path(self.render(*args, **kwargs))

    def text(self, record: B, /) -> str:
        """The path of an instance, as text. Its fields are checked against
        their annotations, which a dataclass does not do."""
        return self.expr.render(self._bound(record))

    def path(self, record: B, /) -> Path:
        """The path of an instance."""
        return Path(self.text(record))

    def _bound(self, record: Any) -> dict[str, Any]:
        """The fields of ``record``, each found to be of its declared type."""
        if not isinstance(record, cast("type", self.cls)):
            raise InvalidBindingError(f"{show(record)} is not a {self.cls!r}")
        env = dict(object_bindings(record))
        return self._checked({n: env[n] for n in self._fields if n in env})

    def _checked(self, env: dict[str, Any]) -> dict[str, Any]:
        for n, v in env.items():
            if n in self._fields and (_is_symbolic(v) or not self._fields[n].has(v)):
                raise InvalidBindingError(
                    f"{n}={show(v)}: not a value of the field"
                    f" {cast('type', self.cls).__name__}.{n}"
                )
        return env

    # -- paths to instances -------------------------------------------------

    def match(self, path: Any) -> B | None:
        """The instance whose path is ``path``, None if there is none, and
        AmbiguousMatchError if there are several.

        A reading by the expression counts if its values are of the fields'
        types and the class accepts them (one that raises ValueError refuses
        them), and the instance renders to ``path``."""
        readings = self.expr.match_all(path, limit=_LIMIT)
        found = [r for e in readings if (r := self._record(e, path)) is not None]
        if len(found) > 1 or len(readings) == _LIMIT:
            raise AmbiguousMatchError(os.fspath(path), readings)
        return found[0] if found else None

    def _value(self, name: str, v: Any) -> Any:
        """A path read as text, as the field's path class."""
        t = self._fields[name]
        if type(v) is str and not t.has(v):
            for c in t.classes:
                if issubclass(c, PurePath):
                    return c(v)
        return v

    def _record(self, env: Mapping[str, Any], path: Any) -> B | None:
        values = {n: self._value(n, v) for n, v in env.items()}
        if not all(self._fields[n].has(v) for n, v in values.items()):
            return None
        make = cast("Callable[..., B]", self.cls)  # called, so its result is a B
        try:
            record = make(**values)
            text = self.text(record)
        except ValueError:
            return None
        # What the class made of the values is what is returned, so it is
        # what must stand for the path.
        return record if text == canonical(os.fspath(path)) else None

    def glob(self, mapping: Any = None, /, **kw: Any) -> Iterator[B]:
        """The instances whose paths exist, in path order. The bindings fix
        some parameters first, as for `wend.glob`; no checker can type a
        subset of a constructor's parameters, so these are checked here."""
        given = self._checked(_make_env(mapping, kw))
        ambiguous: list[AmbiguousMatchError] = []
        found: list[tuple[str, B]] = []
        for m in self.expr.glob(given, ambiguous=ambiguous.append):
            r = self._record(m.bindings, m.path)
            if r is not None:
                found.append((os.fspath(m.path), r))
        for e in ambiguous:
            rs = [r for c in e.candidates if (r := self._record(c, e.path)) is not None]
            if len(rs) > 1:
                raise e
            found += [(os.fspath(e.path), r) for r in rs]
        found.sort(key=lambda f: PurePath(f[0]).parts)
        return iter([r for _, r in found])

    # -- Pydantic -----------------------------------------------------------

    def __get_pydantic_core_schema__(
        self, source: Any, handler: GetCoreSchemaHandler
    ) -> core_schema.CoreSchema:
        """``shard: Annotated[Shard, shards]``: the field holds a `Shard`, given
        as one, as its path, or as its bindings, and is its path in JSON. The
        expression's preconditions are checked, as `wend.pydantic.PathOf` does."""
        from pydantic_core import PydanticCustomError, core_schema

        from ..pydantic import PathOf

        # No checker relates a field's type to its metadata; this does.
        if source is not self.cls:
            raise RecordError(f"{self!r} gives a {self.cls!r}, not {source!r}")
        conditions = PathOf(self.expr)

        def validate(value: Any) -> Any:
            try:
                if isinstance(value, cast("type", self.cls)):
                    record = value
                elif isinstance(value, (str, os.PathLike, Match)):
                    record = self.match(
                        value.path if isinstance(value, Match) else value
                    )
                else:
                    env = _make_env(value, {})
                    record = cast("Callable[..., B]", self.cls)(
                        **{n: env[n] for n in self._fields if n in env}
                    )
                if record is None:
                    raise PydanticCustomError(
                        "wend_no_match",
                        "{path} does not match {pattern}",
                        {"path": str(value), "pattern": self.expr.pattern},
                    )
                env = self._bound(record)
            except (TypeError, ValueError) as e:
                if isinstance(e, PydanticCustomError):
                    raise
                raise PydanticCustomError(
                    "wend_record", "{error}", {"error": str(e)}
                ) from None
            conditions.validate(env)
            return record

        return core_schema.no_info_plain_validator_function(
            validate,
            json_schema_input_schema=core_schema.str_schema(),
            serialization=core_schema.plain_serializer_function_ser_schema(
                self.text, when_used="json-unless-none"
            ),
        )

    def __get_pydantic_json_schema__(
        self, schema: core_schema.CoreSchema, handler: GetJsonSchemaHandler
    ) -> dict[str, Any]:
        js = handler.resolve_ref_schema(handler(schema))
        js["format"] = "path"
        js["x-wend-pattern"] = self.expr.pattern
        return js

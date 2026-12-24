"""Typed bindings: the paths of an expression, each one an instance of a class
(research prototype; see docs/journal/2026-12-24-typed-bindings.md).

A t-string is a plain ``Template`` to a type checker, so an expression built
from one cannot say which parameters it has. A class can. `Records` relates
a class to a layout, a function from an instance to its path::

    @dataclass(frozen=True)
    class Shard:
        root: Path
        split: Literal["train", "val"]
        idx: int

    shards = Records(
        Shard, lambda s: P(s.root) / s.split / T(t"{s.idx:05d}.parquet")
    )

    shards.render(root=Path("/d"), split="train", idx=7)  # as Shard(...) is
    shards.render(root=Path("/d"), split="trian", idx=7)  # an error to the checker
    shard = shards.match("/d/train/00007.parquet")        # Shard | None

Each parameter is declared once, as a field. The layout is an ordinary typed
function (or a method, ``Shard.path``): the checker sees ``s`` as a Shard, so
``s.indx`` is an error to it. An expression whose parameters are declared
apart, with `Param`, can be given in the layout's place.

Who establishes what:

- **the checker**: each call of ``render`` and ``resolve`` against the class's
  own constructor, and each use of a recovered value against its fields;
- **`Records` itself, once, when it is made**: that the class's fields are the
  expression's parameters and that the two declarations agree. It raises if
  not, so a mistake in a module-level declaration fails at import;
- **`Records`, by trying samples**: that a layout gives the paths of the
  expression found by calling it with parameters in place of values
  (`_traced`). It is called again with instances made of sample values, and
  with those given as ``samples``, and a difference raises (`_compare`). This
  is a test and no proof: a layout must place its fields and decide nothing
  by them, and one that does so in a way no sample shows is not noticed.
  ``render`` and ``match`` agree with each other even then;
- **each match**: that every value is of its field's type, and that the
  instance, built by calling the class, renders to the path. No value is cast.
  An instance that holds the very values the expression read is known to.

``shards.expr`` is the expression, an ordinary `PathExpr` with its parameters
declared by the class, and with the conditions (and their types) it had. The
dynamic API is unchanged and takes the same instances:
``shards.expr.checked(shard)``. A path derived from an expression (``parent``,
``rebase``, a partial ``bind``) may have other parameters: make `Records` of
it with a class of those.
"""

from __future__ import annotations

import dataclasses
import datetime
import decimal
import enum
import inspect
import itertools
import os
import types
import typing
import uuid
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping
from pathlib import Path, PosixPath, PurePath, PurePosixPath
from typing import (
    TYPE_CHECKING,
    Any,
    Generic,
    Literal,
    NamedTuple,
    ParamSpec,
    TypeVar,
    cast,
    overload,
)

from .._bindings import object_bindings
from .._expr import (
    Deferred,
    Field,
    HeadParam,
    PathExpr,
    Seg,
    Splice,
    _is_symbolic,
    _make_env,
)
from .._match import Match, _canonical, _expr_plan, _field_members
from .._params import Kind, Param, _same_choices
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
    """The type of each field of ``cls``, by name."""
    return {n: _field_type(h, f"{cls.__name__}.{n}") for n, h in _hints(cls).items()}


def _kind(ann: Any) -> Kind:
    """The kind a field gives its parameter: ``Annotated[str, Kind.SUBPATH]``."""
    if typing.get_origin(ann) is typing.Annotated:
        for m in typing.get_args(ann)[1:]:
            if isinstance(m, Kind):
                return m
    return Kind.AUTO


def _hints(cls: Any) -> dict[str, Any]:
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
    return {n: hints[n] for n in names}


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
    declared = t.types[0] if len(t.types) == 1 else t.types
    if declared == p.type and _same_choices(choices, p.choices):
        return p
    kw: dict[str, Any] = {"default": p.default} if p.has_default else {}
    try:
        return Param(p.name, p.kind, type=declared, choices=choices, **kw)
    except InvalidBindingError as e:  # the parameter's default is no such value
        raise RecordError(f"{where}.{p.name} and {p!r} disagree: {e}") from None


# ---------------------------------------------------------------------------
# Layouts: an expression from a function of an instance
# ---------------------------------------------------------------------------


class _Traced(Param):
    """A parameter standing for a field's value while a layout is called. To
    be placed in a path, and nothing else: what would let the layout look at a
    value it does not have raises, rather than answer for the parameter."""

    def _refuse(self, *_: Any) -> Any:
        raise RecordError(
            f"it looks at the value of {self.name!r}: a layout places each field"
            " in the path as it is (format it in a t-string)"
        )

    __bool__ = __hash__ = __str__ = __repr__ = _refuse

    def __eq__(self, other: object) -> bool:
        return super().__eq__(other) if isinstance(other, Param) else self._refuse()


class _Symbol:
    """An instance of ``cls`` whose fields are parameters. Its methods and
    properties are the class's own."""

    def __init__(self, cls: type, params: dict[str, Param]) -> None:
        self.__dict__.update(params)
        self.__dict__["_cls"] = cls

    def __getattr__(self, name: str) -> Any:
        cls = self.__dict__["_cls"]
        found = inspect.getattr_static(cls, name)
        get = getattr(type(found), "__get__", None)
        return found if get is None else get(found, self, cls)


def _traced(cls: type, layout: Any, params: dict[str, Param]) -> Any:
    """The expression ``layout`` gives for ``params``."""
    try:
        e = layout(_Symbol(cls, params))
    except Exception as err:
        raise RecordError(f"The layout of {cls.__name__} fails: {err}") from err
    if not isinstance(e, PathExpr):
        raise RecordError(
            f"The layout of {cls.__name__} gives a {type(e).__name__}, not a"
            " path expression"
        )
    return e


# Sample values of classes that are not made from "a" or 12.
_SAMPLES: dict[type, tuple[Any, ...]] = {
    datetime.date: (datetime.date(2026, 1, 2), datetime.date(2025, 12, 31)),
    datetime.datetime: (
        datetime.datetime(2026, 1, 2, 3, 4, 5),  # noqa: DTZ001 (as most fields hold)
        datetime.datetime(2025, 12, 31, tzinfo=datetime.UTC),
    ),
    datetime.time: (datetime.time(3, 4, 5), datetime.time(23, 0)),
    datetime.timedelta: (datetime.timedelta(1), datetime.timedelta(seconds=5)),
    decimal.Decimal: (decimal.Decimal("1.5"), decimal.Decimal(12)),
    uuid.UUID: (uuid.UUID(int=1), uuid.UUID(int=2**127)),
}


def _samples(t: _Type, kind: Kind) -> list[Any]:
    """Some values of a field, among them each one that is listed."""
    if t.any:
        return ["a", "b", 12, None]
    out = list(t.members)
    for c in t.classes:
        if c is types.NoneType:
            out.append(None)
        elif issubclass(c, enum.Enum):
            out.extend(c)
        elif c is bool:
            out += [True, False]
        elif c in _SAMPLES:
            out += _SAMPLES[c]
        else:
            texts = ["a/b", "."] if kind is Kind.SUBPATH else ["a", "b"]
            number = issubclass(c, (int, float))
            for arg in (0, 1, 12, 2000) if number else texts:
                try:
                    out.append(c(arg))
                except Exception:  # a class made some other way: no sample
                    break
    return out


def _rows(pools: dict[str, list[Any]]) -> Iterator[dict[str, Any]]:
    """The combinations of the fields' samples: the first of each, then those
    that differ from it in one field, in two, and so on."""
    first = {f: v[0] for f, v in pools.items()}
    for n in range(len(pools) + 1):
        for fs in itertools.combinations(pools, n):
            for xs in itertools.product(*(pools[f][1:] for f in fs)):
                yield {**first, **dict(zip(fs, xs, strict=True))}


def _made(cls: Any, row: dict[str, Any]) -> Any:
    """The instance of a combination, or None if the class refuses it."""
    try:
        return cls(**row)
    except Exception:
        return None


def _accepted(cls: Any, pools: dict[str, list[Any]]) -> dict[str, Any] | None:
    """The first combination of samples that the class accepts."""
    tries = itertools.islice(_rows(pools), 1000)
    return next((row for row in tries if _made(cls, row) is not None), None)


_COMBINED = 200


def _sample_rows(
    cls: Any, fields: dict[str, _Type], kinds: dict[str, Kind], given: list[Any]
) -> Iterator[dict[str, Any]]:
    """Combinations of values that the class accepts: one at least with each
    sample of each field, and then up to `_COMBINED` that differ in several
    fields, those that differ in type (None, for one) first.

    RecordError if a field was left untried: no value of one of its classes
    is known or accepted or, unless there are ``given`` instances to say what
    the class accepts, a value its annotation lists is refused."""
    envs = [object_bindings(g) for g in given]
    pools = {
        f: [e[f] for e in envs if f in e] + _samples(t, kinds[f])
        for f, t in fields.items()
    }

    def untried(f: str, what: str) -> RecordError:
        return RecordError(
            f"The layout of {cls.__name__} cannot be tried: no instance with"
            f" {what} for {f!r} could be made. Give some instances of"
            f" {cls.__name__} as samples=[...]"
        )

    def of(c: type) -> str:
        return "None" if c is types.NoneType else f"a {c.__name__}"

    for f, t in fields.items():
        for c in t.classes:
            if not any(isinstance(x, c) for x in pools[f]):
                raise untried(f, of(c))
    base = _accepted(cls, pools)
    if base is None:
        raise untried(next(iter(fields), ""), "any sample")
    # From here on, a sample is tried beside values known to be accepted.
    pools = {
        f: [base[f], *(x for x in v if x is not base[f])] for f, v in pools.items()
    }
    for f, t in fields.items():
        tried = []
        for x in pools[f]:
            row = _accepted(cls, {**{g: [v] for g, v in base.items()}, f: [x]})
            if row is None:
                row = _accepted(cls, {**pools, f: [x]})
            if row is not None:
                tried.append(x)
                yield row
            elif not given and (
                x is None or isinstance(x, (bool, enum.Enum)) or not t.classes
            ):
                raise untried(f, show(x))
        for c in t.classes:
            if not (given and c is types.NoneType) and not any(
                isinstance(x, c) for x in tried
            ):
                raise untried(f, of(c))
    by_type = {
        f: [next(x for x in v if type(x) is c) for c in dict.fromkeys(map(type, v))]
        for f, v in pools.items()
    }
    yield from itertools.islice(
        itertools.chain(_rows(by_type), _rows(pools)), _COMBINED
    )


def _outcome(render: Callable[[], str]) -> str | None:
    try:
        return render()
    except ValueError:  # an invalid binding or condition
        return None


def _compare(
    cls: Any, layout: Any, expr: Any, rows: Iterator[dict[str, Any]], given: list[Any]
) -> None:
    """Raise RecordError if ``layout`` of an instance and ``expr`` with its
    fields give different paths, for the ``given`` instances and those made
    of ``rows``: a layout that asks ``s.run is None`` was traced on one side
    of its question only."""
    made = (_made(cls, row) for row in rows)
    for record in itertools.chain(given, (r for r in made if r is not None)):
        env = object_bindings(record)
        want = _outcome(lambda env=env: expr.render(env))
        try:
            got = _outcome(lambda record=record: layout(record).render())
        except Exception as err:
            raise RecordError(
                f"The layout of {cls.__name__} fails for {record!r}: {err}"
            ) from err
        if got != want:
            gives = ["no path" if x is None else repr(x) for x in (got, want)]
            raise RecordError(
                f"The layout of {cls.__name__} is not one path: for {record!r} it"
                f" gives {gives[0]}, and {gives[1]} by {expr.pattern!r}"
            )


# ---------------------------------------------------------------------------
# Generated readers and writers
# ---------------------------------------------------------------------------


def _is(v: str, k: int, t: _Type, ns: dict[str, Any]) -> str:
    """An expression true if the variable ``v`` holds a value of ``t``: the
    exact class first, which decides nearly every value, then `_Type.has`."""
    ns[f"has{k}"] = t.has
    if t.any:
        ns["symbolic"] = _is_symbolic
        return f"not symbolic({v})"
    if t.classes:
        ns[f"c{k}"] = t.classes[0]
        return f"(type({v}) is c{k} or has{k}({v}))"
    if len({type(m) for m in t.members}) == 1:  # Literal members: hashable
        ns[f"c{k}"], ns[f"m{k}"] = type(t.members[0]), frozenset(t.members)
        return f"(type({v}) is c{k} and {v} in m{k})"
    return f"has{k}({v})"


# Path classes whose text is the canonical text they are made of.
_POSIX = (Path, PurePath, PosixPath, PurePosixPath)


def _uses(e: PathExpr[Any, Any, Any]) -> Counter[str]:
    """How many times an expression without a deferred part uses each name."""
    n: Counter[str] = Counter()
    if isinstance(e.head, HeadParam):
        n[e.head.param.name] += 1
    for part in e.parts:
        if isinstance(part, Splice):
            n[part.param.name] += 1
        else:
            for f in part.pieces:
                if isinstance(f, Field):
                    n.update(p.name for p in f._params())
    return n


def _plan(e: PathExpr[Any, Any, Any]) -> tuple[Any, dict[str, Any]] | None:
    """``(parse, values)``: ``parse(path)`` gives the one reading a path can
    have, or None, and ``values`` a function for each name whose reading is
    still text. None if there is no such function.

    That is the expression's own one-parse plan (SEMANTICS.md §8) or, where it
    has none for reading a class, that of an expression of the same texts: a
    whole path as its text, and a field of listed values as their renderings.
    `_generate` renders what the second kind reads through ``e`` itself."""
    own = _expr_plan(e)
    if own is not None:
        return own, {}
    if isinstance(e.head, Deferred) or any(n > 1 for n in _uses(e).values()):
        return None  # two uses of a name may write one value as two texts
    values: dict[str, Any] = {}

    def path(p: Param) -> Param:
        if p.choices is not None or p.type not in _POSIX:
            return p
        values[p.name] = p.type
        return Param(p.name, p.kind)

    def field(f: Any) -> Any:
        p = f.source if isinstance(f, Field) else None
        if not isinstance(p, Param) or f.static_spec is None:
            return f
        if p.choices is not None:
            texts = _field_members(f)
            if any(len(ms) > 1 for ms in texts.values()):
                return f
            values[p.name] = {t: ms[0] for t, ms in texts.items()}.__getitem__
            return Field(Param(p.name, type=str, choices=frozenset(texts)))
        if f.role == "segment" and p.type is int:
            return Field(p, None, ("d",))  # the text format(v, "") gives an int
        return f

    head = HeadParam(path(e.head.param)) if isinstance(e.head, HeadParam) else e.head
    parts = tuple(
        Splice(path(x.param))
        if isinstance(x, Splice)
        else Seg(tuple(map(field, x.pieces)))
        for x in e.parts
    )
    found = _expr_plan(PathExpr(head, parts))
    return None if found is None else (found, values)


def _undecided(_: Any) -> Any:
    return NotImplemented


def _generate(
    cls: type, fields: dict[str, _Type], expr: PathExpr[Any, Any, Any]
) -> tuple[Any, Any]:
    """``(text, read)`` for a class, as generated Python (as `wend._compile`
    does for rendering). Each has the plain case only, and leaves any other to
    the methods of `Records`:

    - ``text(record)``: the path of an instance whose fields are of their
      types, or None;
    - ``read(path)``: the instance whose fields hold the values read from a
      canonical path themselves, None if the path has no reading, or
      NotImplemented. A reading by the expression's own plan was rendered to
      the path already; any other is rendered here."""
    plan = _plan(expr)
    parse, values = plan if plan is not None else (None, {})
    own = parse is not None and parse is _expr_plan(expr)
    ns: dict[str, Any] = {"cls": cls, "render": expr.compile()._fn, "parse": parse}
    ns |= {f"value{k}": values.get(n) for k, n in enumerate(fields)}
    ks = list(enumerate(fields))
    ok = " and ".join(_is(f"v{k}", k, fields[n], ns) for k, n in ks) or "True"
    env = "{" + ", ".join(f"{n!r}: v{k}" for k, n in ks) + "}"
    held = "".join(f" and r.{n} is v{k}" for k, n in ks)
    gets = [
        f"    v{k} = value{k}(env[{n!r}])" if n in values else f"    v{k} = env[{n!r}]"
        for k, n in ks
    ]
    lines = [
        "def text(r):",
        "    if type(r) is not cls: return None",
        *(f"    v{k} = r.{n}" for k, n in ks),
        f"    return render({env}) if {ok} else None",
        "def read(s):",
        "    env = parse(s)",
        "    if env is None: return None",
        *gets,
        f"    if not ({ok}): return NotImplemented",
        f"    r = cls({', '.join(f'{n}=v{k}' for k, n in ks)})",
        f"    if type(r) is cls{held}{'' if own else f' and render({env}) == s'}: return r",
        "    return NotImplemented",
    ]
    exec(compile("\n".join(lines), f"<wend records {cls.__name__}>", "exec"), ns)  # noqa: S102
    return ns["text"], ns["read"] if parse is not None else _undecided


def _covers(cls: type, fields: dict[str, _Type], expr: PathExpr[Any, Any, Any]) -> None:
    """Raise RecordError unless the fields are the expression's parameters,
    each of a type its parameter and its position can hold."""
    params, where = expr.params, cls.__name__
    if params.keys() != fields.keys():
        unknown = sorted(fields.keys() - params.keys())
        missing = sorted(params.keys() - fields.keys())
        raise RecordError(
            f"{where} does not describe {expr.pattern!r}:"
            + (f" no parameter {unknown}" if unknown else "")
            + (" and" if unknown and missing else "")
            + (f" no field {missing}" if missing else "")
        )
    for name in _path_params(expr):
        t = fields[name]
        if not t.any and not all(
            issubclass(c, str) or hasattr(c, "__fspath__") for c in t.types
        ):
            raise RecordError(
                f"{where}.{name} is a whole path in {expr.pattern!r}: it holds a"
                " str or a path"
            )
    for name, p in params.items():
        _agree(name, fields[name], p, where)


S = ParamSpec("S")
B = TypeVar("B")
E = TypeVar("E", bound=PathExpr[Any, Any, Any])
_LIMIT = 1000


class Records(Generic[S, B, E]):  # noqa: UP046
    """The paths of ``expr``, each one an instance of ``cls`` (see the module
    docstring).

    For a type checker, ``S`` is how ``cls`` is constructed, ``B`` its
    instances and ``E`` the type of the expression, with what it declares."""

    __slots__ = ("_fields", "_read", "_text", "cls", "expr")

    cls: Callable[S, B]
    expr: E

    @overload
    def __init__(self, cls: Callable[S, B], layout: E) -> None: ...
    @overload
    def __init__(
        self,
        cls: Callable[S, B],
        layout: Callable[[B], E],
        *,
        samples: Iterable[B] = (),
    ) -> None: ...
    def __init__(self, cls: Any, layout: Any, *, samples: Iterable[Any] = ()) -> None:
        fields = self._fields = _fields(cls)
        self.cls = cls
        if isinstance(layout, PathExpr):
            _covers(cls, fields, layout)
            refined = {
                n: _refined(p, fields[n], cls.__name__)
                for n, p in layout.params.items()
            }
            changed = {n: p for n, p in refined.items() if p is not layout.params[n]}
            self.expr = cast("E", layout.bind(changed))
        elif callable(layout):
            kinds = {n: _kind(h) for n, h in _hints(cls).items()}
            tried = _traced(cls, layout, {n: _Traced(n, k) for n, k in kinds.items()})
            _covers(cls, fields, tried)
            refined = {
                n: _refined(Param(n, kinds[n]), t, cls.__name__)
                for n, t in fields.items()
            }
            # Called again, so that it is what the layout says and not a binding.
            self.expr = _traced(cls, layout, refined)
            given = list(samples)
            if not all(isinstance(g, cls) for g in given):
                raise RecordError(f"samples: not all are a {cls.__name__}")
            rows = _sample_rows(cls, fields, kinds, given)
            _compare(cls, layout, self.expr, rows, given)
        else:
            raise RecordError(f"{layout!r} is neither a path expression nor a layout")
        self._text, self._read = _generate(cls, fields, self.expr)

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
        try:
            text = self._text(record)
        except AttributeError:  # a field that is not set
            text = None
        return self.expr.render(self._bound(record)) if text is None else text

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
        text = _canonical(path)
        try:
            record = self._read(text)
        except ValueError:  # the class, or its path, refuses the values
            return None
        if record is not NotImplemented:
            return record
        readings = self.expr.match_all(text, limit=_LIMIT)
        found = [r for e in readings if (r := self._record(e, text)) is not None]
        if len(found) > 1 or len(readings) == _LIMIT:
            raise AmbiguousMatchError(text, readings)
        return found[0] if found else None

    def _record(self, env: Mapping[str, Any], text: str) -> B | None:
        """The instance made of ``env``, a reading of the canonical path
        ``text``. The class may change a value: what it made is what is
        returned, so it is what must stand for the path."""
        if not all(self._fields[n].has(v) for n, v in env.items()):
            return None
        make = cast("Callable[..., B]", self.cls)  # called, so what it gives is a B
        try:
            record = make(**env)
            return record if self.text(record) == text else None
        except ValueError:
            return None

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

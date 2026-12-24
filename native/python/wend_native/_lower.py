"""Lower a `wend.PathExpr` to a native plan, or say why it has none.

A plan gives each parameter a slot of one type, int or str, and keeps every field's
conversion and format spec. What is refused here depends on Python values or types
(choices, declared types, deferred operations); the formats themselves are parsed, and
refused, by `src/format.rs`. Refusing is always safe: wend's own matcher then reads the
paths.
"""

from __future__ import annotations

from typing import Any

from wend import Param, PathExpr
from wend import _expr as X
from wend._params import Kind
from wend._spec import implied_types, parse_spec

from ._native import Plan


class Unsupported(Exception):
    """An expression that has no native plan, with the reason."""


def _choices(p: Param, kind: type, *, path: bool, truncated: bool = False) -> Any:
    """The slot's choices, where accepting a value read from a path is the same as
    finding it among them. docs/SEMANTICS.md §7 also reads each declared member that
    renders the text, so they must be the values that the text itself reads as."""
    if p.choices is None:
        return None
    if not all(type(c) is kind for c in p.choices):
        raise Unsupported(f"the choices of {p.name!r} are not all {kind.__name__}")
    if truncated:
        raise Unsupported(f"{p.name!r} has choices and a precision that may cut them")
    if path and any("\x00" in c or X.canonical(c) != c for c in p.choices):
        raise Unsupported(f"the choices of {p.name!r} are not all canonical paths")
    return list(p.choices)


def _text(literal: str) -> str:
    """A literal, refused if it holds a lone surrogate, which the plan's UTF-8 cannot."""
    literal.encode()
    return literal


class _Lowering:
    def __init__(self) -> None:
        self.index: dict[str, int] = {}
        self.slots: list[tuple[str, str, Any]] = []

    def slot(self, p: Param, kind: type, choices: Any) -> int:
        i = self.index.get(p.name)
        if i is None:
            i = self.index[p.name] = len(self.slots)
            self.slots.append((p.name, kind.__name__, choices))
        elif self.slots[i][1] != kind.__name__:
            raise Unsupported(f"{p.name!r} is read as two types")
        return i

    def path(self, p: Param) -> int:
        """A head or `SubPath` parameter: its value is the text of the path."""
        if p.type not in (None, str):
            raise Unsupported(f"{p.name!r} is declared {p.type!r}")
        return self.slot(p, str, _choices(p, str, path=True))

    def field(self, f: X.Field) -> tuple[int, str | None, str | None]:
        p = f.source
        if not isinstance(p, Param):
            raise Unsupported(f"{f.pattern} is not a parameter's value")
        if f.role == "segment":
            if p.type in (None, str):
                return self.slot(p, str, _choices(p, str, path=False)), None, None
            spec = ""  # formatted as an f-string's {v}
        else:
            spec = f.static_spec
            if spec is None:
                raise Unsupported(f"{f.pattern} has a parameter in its format spec")
        info = parse_spec(spec)
        if info is None:
            raise Unsupported(f"{f.pattern} has a format spec that is not standard")
        if p.type is not None:
            kinds = (p.type,)
        elif f.conversion is not None:
            kinds = (str,)
        else:
            kinds = implied_types(info)
        if kinds != (int,) and kinds != (str,):
            raise Unsupported(f"{f.pattern} does not read int or str values alone")
        kind = kinds[0]
        choices = _choices(p, kind, path=False, truncated=info.precision is not None)
        return self.slot(p, kind, choices), f.conversion, spec

    def head(self, h: Any) -> Any:
        if isinstance(h, X._Rel):
            return "."
        if isinstance(h, X.Root):
            return h.anchor
        if isinstance(h, X.HeadParam):
            return self.path(h.param), h.param.kind is Kind.ABSOLUTE
        raise Unsupported(f"it starts with a deferred {h.op!r}")

    def part(self, part: Any) -> Any:
        if isinstance(part, X.Splice):
            return self.path(part.param)
        if part.literal is not None:
            return _text(part.literal)
        return [_text(p) if isinstance(p, str) else self.field(p) for p in part.pieces]


def lower(expr: PathExpr) -> Plan:
    """The native plan of ``expr``. Raises `Unsupported`."""
    if expr.conditions is not None and expr.conditions.bases:
        raise Unsupported("rendering checks its Under conditions")
    low = _Lowering()
    try:
        head = low.head(expr.head)
        parts = [low.part(p) for p in expr.parts]
        return Plan(low.slots, head, parts)
    except NotImplementedError as e:
        raise Unsupported(str(e)) from None
    except UnicodeEncodeError:
        raise Unsupported("its literal text is not valid Unicode") from None
    except OverflowError:
        raise Unsupported("it has a choice outside the 64-bit integers") from None

"""Matching Windows paths against Windows expressions (docs/SEMANTICS.md §16.9).

Two Windows paths are the same when `PureWindowsPath` compares them equal: when
their strings are equal in lower case. So a literal matches in any case, a field's
text may be written in another case than its value formats to, and the text a match
reads keeps the case of the path.

The search is that of `_match`, one ``Seg`` per name and a ``Splice`` per run of
names, over a coarser comparison (`loose`). Each candidate is then verified by
rendering it and comparing with `PureWindowsPath`. There is no regex plan.
"""

from __future__ import annotations

from collections.abc import Iterator
from functools import lru_cache
from pathlib import PureWindowsPath
from typing import Any

from . import _spec
from ._alike import collecting
from ._expr import (
    Deferred,
    Field,
    HeadParam,
    PathExpr,
    Seg,
    Splice,
    _Rel,
    _render_field,
    windows_head_value,
    windows_splice_value,
)
from ._flavour import combine, names_of
from ._match import (
    _UNSET,
    _path_values,
    _same,
    _texts_of,
    _type_values,
    _verified,
    _with_members,
)
from ._params import Param
from .errors import NotInvertibleError


def loose(s: str) -> str:
    """``s`` in lower case, with one form of sigma.

    Lower case writes a sigma by its place in a word, so a path in lower case is
    not its parts in lower case. This is: ``loose(a + b) == loose(a) + loose(b)``.
    Paths that are the same are loosely equal, and hardly any others are.
    """
    return s.lower().replace("ς", "σ")


# -- reading text back -----------------------------------------------------------


def _invert(text: str, spec: str, conversion: str | None, declared: Any) -> list[Any]:
    """`_spec.invert` up to case.

    A type may read one case only (``True``), so others are tried. The first to
    give a value of some type decides that type, so text, and any type that keeps
    the case of its text, is read as the path spells it. Not so an int, which is
    another int in another case under ``c``.
    """
    want = loose(text)

    def same(formatted: str, _: str) -> bool:
        return loose(formatted) == want

    out: list[Any] = []
    for t in dict.fromkeys((text, text.lower(), text.upper(), text.title())):
        types = {type(v) for v in out}
        out += [
            v
            for v in _spec.invert(t, spec, conversion, declared, same)
            if type(v) not in types
            or (type(v) is int and not any(_same(v, o) for o in out))
        ]
    return out


def _folded(values: Any, render: Any) -> dict[str, tuple[Any, ...]]:
    """`_texts_of`, with texts that are loosely equal taken together."""
    out: dict[str, tuple[Any, ...]] = {}
    for text, members in _texts_of(values, render).items():
        out[loose(text)] = (*out.get(loose(text), ()), *members)
    return out


def _field_values(f: Field, text: str, env: dict[str, Any]) -> list[Any]:
    values = _type_values(f, text, env, _invert)
    src = f.source
    assert isinstance(src, Param)  # `_type_values` refuses the others
    if src._named is None:
        return values
    with collecting():  # the search's own renderings: no binding to warn of
        texts = _folded(src._named, lambda m: _render_field(f, {**env, src.name: m}))
    return _with_members(src, values, texts.get(loose(text), ()))


def _path_text(p: Param, value: Any, splice: bool) -> str:
    if splice:
        return combine("", windows_splice_value(p, value))
    return windows_head_value(p, value)


@lru_cache(maxsize=1024)
def _path_members(p: Param, splice: bool) -> dict[str, tuple[Any, ...]]:
    return _folded(p._named or (), lambda m: _path_text(p, m, splice))


def path_readings(p: Param, text: str, splice: bool) -> list[Any]:
    """The values a head (``splice=False``) or SubPath parameter reads from
    the path text ``text``."""
    values = _path_values(p, text, splice, _path_text)
    if p._named is None:
        return values
    return _with_members(p, values, _path_members(p, splice).get(loose(text), ()))


def unify(env: dict[str, Any], name: str, value: Any) -> dict[str, Any] | None:
    """``env`` with ``name`` bound to ``value``, which may differ in case from
    the text it is bound to already. The first spelling stays."""
    prev = env.get(name, _UNSET)
    if prev is _UNSET:
        return {**env, name: value}
    if type(prev) is str and type(value) is str:
        return env if loose(prev) == loose(value) else None
    return env if _same(prev, value) else None


# -- one segment -----------------------------------------------------------------


def match_seg(seg: Seg, text: str, env: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """The bindings under which ``seg`` renders ``text``, up to case."""
    pieces = seg.pieces
    folded = [loose(c) for c in text]
    # `loose` may lengthen a character, so positions in the two texts differ.
    start = {0: 0}  # position in the folded text -> position in ``text``
    where = [0]  # position in ``text`` -> position in the folded text
    for i, c in enumerate(folded, 1):
        where.append(where[-1] + len(c))
        start[where[-1]] = i
    whole = "".join(folded)

    def after(lit: str, pos: int) -> int | None:
        """Where ``lit`` ends if it is at ``pos``."""
        lit = loose(lit)
        at = where[pos]
        return start.get(at + len(lit)) if whole.startswith(lit, at) else None

    def rec(i: int, pos: int, env: dict[str, Any]) -> Iterator[dict[str, Any]]:
        if i == len(pieces):
            if pos == len(text):
                yield env
            return
        piece = pieces[i]
        if isinstance(piece, str):
            end = after(piece, pos)
            if end is not None:
                yield from rec(i + 1, end, env)
            return
        nxt = pieces[i + 1] if i + 1 < len(pieces) else None
        for end in [len(text)] if nxt is None else range(pos, len(text) + 1):
            if isinstance(nxt, str) and after(nxt, end) is None:
                continue
            for v in _field_values(piece, text[pos:end], env):
                env2 = unify(env, piece.source.name, v)  # type: ignore[union-attr]
                if env2 is not None:
                    yield from rec(i + 1, end, env2)

    yield from rec(0, 0, env)


# -- whole paths -----------------------------------------------------------------


def _match_parts(
    parts: tuple[Seg | Splice, ...],
    i: int,
    names: tuple[str, ...],
    j: int,
    env: dict[str, Any],
) -> Iterator[dict[str, Any]]:
    if i == len(parts):
        if j == len(names):
            yield env
        return
    part = parts[i]
    if isinstance(part, Seg):
        if j < len(names):
            for env2 in match_seg(part, names[j], env):
                yield from _match_parts(parts, i + 1, names, j + 1, env2)
        return
    rest_min = sum(isinstance(p, Seg) for p in parts[i + 1 :])
    p = part.param
    for k in range(j, len(names) - rest_min + 1):
        for value in path_readings(p, "\\".join(names[j:k]) or ".", splice=True):
            env2 = unify(env, p.name, value)
            if env2 is not None:
                yield from _match_parts(parts, i + 1, names, k, env2)


def _candidates(expr: PathExpr, path: PureWindowsPath) -> Iterator[dict[str, Any]]:
    h = expr.head
    if isinstance(h, Deferred):
        raise NotInvertibleError(
            f"{expr.pattern!r} starts with a deferred {h.op!r};"
            " bind its parameters before matching"
        )
    names = names_of(path)
    if not isinstance(h, HeadParam):
        anchor = "" if isinstance(h, _Rel) else h.anchor
        if loose(anchor) == loose(path.anchor):
            yield from _match_parts(expr.parts, 0, names, 0, {})
        return
    p = h.param
    rest_min = sum(isinstance(q, Seg) for q in expr.parts)
    most = len(names) - rest_min
    # With no Splice, the head's extent is fixed.
    for k in range(most if rest_min == len(expr.parts) else 0, most + 1):
        if k < 0:
            continue
        for value in path_readings(p, combine(path.anchor, list(names[:k])), False):
            yield from _match_parts(expr.parts, 0, names, k, {p.name: value})


def normal(path: Any) -> PureWindowsPath:
    """``path``, a string or a path object, as Windows reads it."""
    s = path if isinstance(path, str) else path.__fspath__()
    if not isinstance(s, str):
        raise TypeError("match() takes a str or os.PathLike")
    return PureWindowsPath(s)


def same_path(a: str, b: str) -> bool:
    return PureWindowsPath(a) == PureWindowsPath(b)


def match_all(
    expr: PathExpr, path: PureWindowsPath, limit: int
) -> list[dict[str, Any]]:
    """All distinct bindings under which ``expr`` renders the same path as
    ``path``, each verified by rendering it."""
    out: list[dict[str, Any]] = []
    for env in _candidates(expr, path):
        if any(all(_same(env[k], o[k]) for k in env) for o in out):
            continue
        if _verified(expr, env, str(path), same_path):
            out.append(env)
            if len(out) >= limit:
                break
    return out

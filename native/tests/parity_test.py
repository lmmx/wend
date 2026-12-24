"""What the native matcher is compared with.

`reference` is wend's full search (``fast=False``), with neither the regex plans nor
anything native in it. `check` requires the native answers to be the same: the same rows
match, with equal values of equal types, and the same paths are ambiguous, with the same
readings, reported in the same order.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any

import pytest
from wend_native import MatchColumns, match_columns

from wend import AmbiguousMatchError, NotInvertibleError, P, Param, PathExpr, T


def typed(bindings: dict[str, Any] | None) -> Any:
    """Bindings compared with their types, so that 1, True and "1" differ."""
    if bindings is None:
        return None
    return {k: (type(v), v) for k, v in bindings.items()}


def reference(expr: PathExpr, path: Any) -> list[Any]:
    """Every reading of ``path`` that wend's full search finds, up to 1,000."""
    return [typed(r) for r in expr.match_all(path, fast=False)]


def rows(found: MatchColumns) -> list[Any]:
    """The rows of a native answer, as `typed` bindings or None."""
    columns, matched = found.to_pydict(), found.matched()
    assert all(len(c) == len(found) == len(matched) for c in columns.values())
    out = []
    for i, m in enumerate(matched):
        row = {k: c[i] for k, c in columns.items()}
        assert m or all(v is None for v in row.values())
        out.append(typed(row) if m else None)
    return out


def check(expr: PathExpr, paths: Iterable[Any], threads: int = 1) -> MatchColumns:
    """The native answer, compared with the reference's by `answers`."""
    return answers(expr, paths, threads)[0]


def answers(
    expr: PathExpr, paths: Iterable[Any], threads: int = 1
) -> tuple[MatchColumns, list[tuple[Any, Any]]]:
    """The native answer and its row for ``paths``, after comparing it with the reference's. Paths
    that the reference refuses to read must be refused alike, and are then left out."""
    readable = []
    for path in paths:
        try:
            reference(expr, path)
        except NotInvertibleError:
            with pytest.raises(NotInvertibleError):
                match_columns(expr, [path], ambiguous="skip")
        else:
            readable.append(path)
    paths = readable
    errors: list[AmbiguousMatchError] = []
    found = match_columns(expr, paths, ambiguous=errors.append, threads=threads)
    assert list(found.to_pydict()) == list(expr.params), expr
    got = rows(found)
    unread = iter(errors)
    for path, row in zip(paths, got, strict=True):
        want = reference(expr, path)
        label = (expr, path, row, want)
        if len(want) > 1:
            assert row is None, label
            error = next(unread, None)
            assert error is not None, label
            assert unordered(typed(c) for c in error.candidates) == unordered(want), (
                label
            )
        else:
            assert row == (want[0] if want else None), label
    assert next(unread, None) is None, expr
    return found, list(zip(paths, got, strict=True))


def unordered(readings: Iterable[Any]) -> list[str]:
    return sorted(repr(sorted(r.items(), key=lambda kv: kv[0])) for r in readings)


def renderings(expr: PathExpr, envs: Sequence[dict[str, Any]]) -> list[str]:
    """The paths that ``envs`` render to, where they are valid bindings."""
    out = {}
    for env in envs:
        try:
            out[expr.render(env)] = None
        except ValueError:
            continue
    return list(out)


# -- The comparison itself: each kind of wrong answer fails it --------------------------

NAMES = P("d") / T(t"{Param('w', type=str)}_{Param('v', type=str)}")
NUMBER = P("d") / T(t"{Param('i', type=int):03d}")


class Wrong:
    """A native answer with some rows replaced."""

    fallback = None

    def __init__(self, columns: dict[str, list[Any]], matched: list[bool]) -> None:
        self.columns, self.hits = columns, matched

    def __len__(self) -> int:
        return len(self.hits)

    def matched(self) -> list[bool]:
        return self.hits

    def to_pydict(self) -> dict[str, list[Any]]:
        return self.columns


@pytest.mark.parametrize(
    "expr, path, wrong",
    [
        (NUMBER, "d/007", Wrong({"i": [8]}, [True])),
        (NUMBER, "d/001", Wrong({"i": [True]}, [True])),  # equal, of another type
        (NUMBER, "d/007", Wrong({"i": [None]}, [False])),
        (NUMBER, "d/7", Wrong({"i": [7]}, [True])),
        (NAMES, "d/a_b_c", Wrong({"w": ["a"], "v": ["b_c"]}, [True])),
        (NAMES, "d/a_b_c", Wrong({"w": [None], "v": [None]}, [False])),  # not reported
    ],
)
def test_a_wrong_answer_is_noticed(monkeypatch, expr, path, wrong):
    assert check(expr, [path]).fallback is None
    monkeypatch.setitem(check.__globals__, "match_columns", lambda *_, **__: wrong)
    with pytest.raises(AssertionError):
        check(expr, [path])

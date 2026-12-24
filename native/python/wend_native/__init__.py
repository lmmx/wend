"""Match many paths at once against a wend expression, natively where possible.

    >>> from wend import P, Param, T
    >>> from wend_native import match_columns
    >>> root, idx = Param("root"), Param("idx", type=int)
    >>> found = match_columns(
    ...     root / T(t"chunk_{idx:04d}.bin"), ["/a/chunk_0007.bin", "/a/notes.txt"]
    ... )
    >>> found.to_pydict()
    {'root': ['/a', None], 'idx': [7, None]}
    >>> found.fallback is None  # it ran natively
    True

Experimental: it is not released, and wend does not depend on it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from os import process_cpu_count
from typing import Any, Literal

from wend import AmbiguousMatchError, PathExpr
from wend.errors import _ambiguity_handler

from ._lower import Unsupported, lower
from ._native import strings


__all__ = ["MatchColumns", "match_columns"]


def match_columns(
    expr: PathExpr,
    paths: Iterable[Any],
    *,
    ambiguous: Literal["raise", "skip"]
    | Callable[[AmbiguousMatchError], object] = "raise",
    threads: int | None = None,
) -> MatchColumns:
    """What ``expr.match(path)`` gives for each of ``paths``, as one column per
    parameter with a row per path.

    ``paths`` is an iterable of what `match` takes, or an object of Arrow strings (a
    Polars Series, a PyArrow array: anything with the PyCapsule interface).
    ``ambiguous`` is what `wend.glob` takes: raise for the first path with several
    readings, leave such paths without a match, or call back with each error.
    ``threads`` is the most threads to use: by default, one per CPU this process has.

    The answers are `match`'s, whichever way they are found. An expression with no native
    plan is matched by wend, path by path, and ``fallback`` says why. So is a single path
    that the plan cannot decide; ``referred`` counts those.
    """
    if not isinstance(expr, PathExpr):
        raise TypeError(f"match_columns() takes a PathExpr, not {type(expr).__name__}")
    if threads is not None and threads < 1:
        raise ValueError("threads must be at least 1")
    on_ambiguous = _ambiguity_handler(ambiguous)
    match = expr.match

    def reference(path: Any) -> dict[str, Any] | None:
        try:
            m = match(path)
        except AmbiguousMatchError as error:
            if on_ambiguous is None:
                raise
            on_ambiguous(error)
            return None
        return None if m is None else m.bindings

    arrow = hasattr(paths, "__arrow_c_stream__") or hasattr(paths, "__arrow_c_array__")
    if not arrow and type(paths) is not list:
        if isinstance(paths, str):
            raise TypeError("match_columns() takes many paths, not one str")
        paths = list(paths)
    try:
        plan = lower(expr)
    except Unsupported as e:
        rows = [reference(p) for p in (strings(paths) if arrow else paths)]
        return MatchColumns(_Rows(tuple(expr.params), rows), str(e))
    return MatchColumns(
        plan.run(paths, reference, threads or process_cpu_count() or 1), None
    )


class MatchColumns:
    """The bindings of many paths: a column per parameter, a row per path.

    ``fallback`` is None if a native plan ran, else why there is none. ``referred``
    counts the paths that wend's own matcher decided.

    It has Arrow's PyCapsule interface, so ``polars.DataFrame(found)`` and
    ``pyarrow.table(found)`` take the native columns (Int64 and LargeUtf8) as they are,
    with nulls where a path does not match. Only values that such columns hold exactly
    are exported: where wend matched the paths, or read an int beyond 64 bits or a file
    name that is not valid Unicode, exporting raises, and `to_pydict` has the values.
    """

    __slots__ = ("_columns", "fallback")

    def __init__(self, columns: Any, fallback: str | None) -> None:
        self._columns = columns
        self.fallback = fallback

    @property
    def referred(self) -> int:
        return self._columns.referred

    def __len__(self) -> int:
        return len(self._columns)

    def __repr__(self) -> str:
        how = "native" if self.fallback is None else f"fallback: {self.fallback}"
        return f"<MatchColumns of {len(self)} paths, {self.referred} referred, {how}>"

    def matched(self) -> list[bool]:
        """Whether each path matched."""
        return self._columns.matched()

    def to_pydict(self) -> dict[str, list[Any]]:
        """Each column as a list, None where the path did not match."""
        return self._columns.to_pydict()

    def _exported(self) -> Any:
        if self.fallback is not None:
            raise TypeError(
                f"No native columns to export: {self.fallback}. to_pydict() has the values"
            )
        for row, bindings in self._columns.unheld.items():
            raise OverflowError(
                f"Row {row} has a value that no Int64 or UTF-8 column holds: {bindings!r}."
                " to_pydict() has every value"
            )
        return self._columns

    def __arrow_c_schema__(self) -> Any:
        return self._exported().__arrow_c_schema__()

    def __arrow_c_stream__(self, requested_schema: Any = None) -> Any:
        return self._exported().__arrow_c_stream__(requested_schema)


class _Rows:
    """Bindings that wend found, with the interface of the native columns."""

    def __init__(self, names: tuple[str, ...], rows: list[dict[str, Any] | None]):
        self.names = names
        self.rows = rows
        self.referred = len(rows)

    def __len__(self) -> int:
        return len(self.rows)

    def matched(self) -> list[bool]:
        return [r is not None for r in self.rows]

    def to_pydict(self) -> dict[str, list[Any]]:
        return {n: [r and r[n] for r in self.rows] for n in self.names}

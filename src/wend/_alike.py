"""Values that render unlike what they stand for (docs/SEMANTICS.md §3.3).

``choices`` and ``type`` accept a value that is not itself what they declare:
``1.0`` and ``True`` equal the choice ``1``, and ``True`` is an ``int``. Such a
value *stands for* the choice it equals, or for the ``int``, ``float`` or
``str`` it is an instance of (`Param._stands_for`). Where it renders the same
text as what it stands for, that text reads back. Where it does not, the path
is one the declaration never names, so it is accepted with a `WendWarning`
until a later release refuses it.

The rule holds per field, since a value's text depends on its field: ``True``
renders as ``1`` does under ``:d``, and not under an empty spec. Everything
that renders or binds a parameter's value asks `alike`, then `report`:

- the interpreter and `bind` report where they format the value;
- a compiled fast path only asks, and leaves an unlike value to the
  interpreter (`wend._compile`), so both report the same;
- `wend.frame` asks once per column, since it lowers no other case;
- a search that renders candidates of its own collects the reports
  (`collecting`), and passes on those of the readings it returns.
"""

from __future__ import annotations

import os
import warnings
from collections.abc import Callable
from contextvars import ContextVar
from functools import wraps
from typing import Any, NamedTuple

from ._params import Param
from .errors import WendWarning, show


# Frames of wend itself, and of the functions it generates: a warning points
# at the caller's line.
_SKIP = (os.path.dirname(__file__) + os.sep, "<wend ")


class Unlike(NamedTuple):
    """A value bound to ``param`` that rendered ``text`` in ``where``, while
    ``other``, which it stands for, renders ``expected`` there (None if it
    does not render there at all)."""

    param: Param
    value: Any
    text: str
    other: Any
    expected: str | None
    where: str

    def message(self, path: str | None = None) -> str:
        """What a warning says: about a binding, or about a reading of
        ``path``."""
        p = self.param
        if p.choices is not None:
            what, keep = "choice", f"declare {show(self.value)} as the choice"
        else:
            what = type(self.other).__name__
            keep = f"declare type={type(self.value).__name__}"
        renders = (
            "does not render there"
            if self.expected is None
            else f"renders {self.expected!r}"
        )
        said = (
            f"{p.name}={show(self.value)} renders {self.text!r} in {self.where},"
            f" but the {what} {show(self.other)} {renders}."
        )
        if path is not None:
            return f"In reading {path!r}: {said} A later release will not read it"
        return (
            f"{said} A later release will refuse it: bind {show(self.other)}, or"
            f" {keep} to keep this path"
        )


_COLLECTED: ContextVar[list[Unlike] | None] = ContextVar("wend_unlike", default=None)


class collecting:
    """``with collecting() as found:`` puts reports in the list ``found``
    instead of warning."""

    __slots__ = ("_token",)

    def __enter__(self) -> list[Unlike]:
        found: list[Unlike] = []
        self._token = _COLLECTED.set(found)
        return found

    def __exit__(self, *exc: object) -> None:
        _COLLECTED.reset(self._token)


def quietly[**A, R](fn: Callable[A, R]) -> Callable[A, R]:
    """``fn``, whose renderings are of values it made up and nobody bound."""

    @wraps(fn)
    def quiet(*args: A.args, **kwargs: A.kwargs) -> R:
        with collecting():
            return fn(*args, **kwargs)

    return quiet


def warn(message: str, *, above: int = 0) -> None:
    """Warn at the line that called wend, or ``above`` frames above it."""
    warnings.warn(message, WendWarning, stacklevel=2 + above, skip_file_prefixes=_SKIP)


def report(u: Unlike, path: str | None = None) -> None:
    """Warn of ``u`` (as a reading of ``path``, if given), or collect it."""
    found = _COLLECTED.get()
    if found is None:
        warn(u.message(path))
    else:
        found.append(u)


def unlike(
    p: Param, v: Any, text: str, render: Callable[[Any], str], where: str
) -> Unlike | None:
    """How ``v``, accepted by ``p`` and rendered as ``text``, differs from
    what it stands for, which ``render`` renders; None if it does not."""
    other = p._stands_for(v)
    if other is v or (type(other) is type(v) and type(v) in (str, int, bool)):
        return None
    expected: str | None
    try:
        expected = str.__str__(render(other))
    except Exception:  # whatever the other value raises, v did render
        expected = None
    text = str.__str__(text)
    return None if expected == text else Unlike(p, v, text, other, expected, where)


def alike(p: Param, v: Any, text: str, render: Callable[[Any], str]) -> bool:
    """Whether ``v`` renders as what it stands for."""
    return unlike(p, v, text, render, "") is None


def compare(
    p: Param, v: Any, text: str, render: Callable[[Any], str], where: str
) -> None:
    """`report` ``v`` if it renders unlike what it stands for. Callers skip
    values of type ``p._exact``, which stand for themselves."""
    u = unlike(p, v, text, render, where)
    if u is not None:
        report(u)

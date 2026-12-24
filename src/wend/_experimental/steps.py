"""Evidence of a whole step, typed by its ports (research prototype; see
docs/journal/2026-12-24-guarantees.md).

`wend.Step.check` gives ``dict[str, Path]``: the paths of a step that passed
its checks, claiming nothing. `entered` and `finished` make the same checks and
give the evidence of every port instead, looked up *by the expression the port
was declared with*::

    convert = Step(src=raw, dst=out)
    before = entered(convert, env)
    load(before[raw])            # Checked[what raw requires]
    ...
    after = finished(convert, env)
    publish(after[out])          # Confirmed[what out ensures]

An expression already carries its declarations in its type, so the port needs
no second declaration, and the two phases are two values: an exit's evidence
does not exist before the exit was checked. Works wherever `Step` does; the
experimental `Run` adds confinement, held inputs and drafts, on Linux.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import Any, cast

from .._expr import PathExpr
from .._kinds import Checked, Confirmed
from ..conditions import Step


__all__ = ["Entered", "Finished", "entered", "finished"]


def _phases(e: PathExpr[Any, Any, Any]) -> tuple[frozenset[Any], frozenset[Any]]:
    """What ``e`` declares in each phase. `Declarations` holds the bases of
    both phases as one, and evidence of one phase says nothing of the other."""
    c = e.conditions
    if c is None:
        return frozenset(), frozenset()
    return frozenset(c.requires), frozenset(c.ensures)


class _Ports:
    __slots__ = ("_evidence", "step")

    def __init__(self, step: Step, evidence: Mapping[str, Any]) -> None:
        self.step = step
        self._evidence = dict(evidence)

    def _of(self, port: PathExpr[Any, Any, Any]) -> Any:
        """The evidence of the port declared as ``port``. Equality of paths
        ignores their conditions (SEMANTICS.md §10), and the type of the
        result comes from ``port``, so what each phase declares is compared too."""
        for name, e in self.step.paths.items():
            if e == port and _phases(e) == _phases(port):
                return self._evidence[name]
        raise KeyError(
            f"{port.pattern!r}, declaring what it does here, is not a port of"
            f" {self.step!r}"
        )

    def __iter__(self) -> Iterator[str]:
        return iter(self._evidence)

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self._evidence!r})"


class Entered(_Ports):
    """What a step's entry check found, by port."""

    __slots__ = ()

    def __getitem__[A](self, port: PathExpr[A, Any, Any]) -> Checked[A]:
        return cast("Checked[A]", self._of(port))


class Finished(_Ports):
    """What a step's exit check found, by port."""

    __slots__ = ()

    def __getitem__[A](self, port: PathExpr[Any, Any, A]) -> Confirmed[A]:
        return cast("Confirmed[A]", self._of(port))


def entered(step: Step, env: Mapping[str, Any], *, fs: Any = None) -> Entered:
    """Check what every port requires, as `Step.check` does, in declaration
    order; raise the first that fails, or return the evidence."""
    return Entered(step, {n: e.checked(env, fs=fs) for n, e in step.paths.items()})


def finished(step: Step, env: Mapping[str, Any], *, fs: Any = None) -> Finished:
    """Check what every port ensures, as `Step.confirm` does."""
    return Finished(step, {n: e.confirmed(env, fs=fs) for n, e in step.paths.items()})

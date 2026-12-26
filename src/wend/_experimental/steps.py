"""Evidence of a whole step, typed by its ports (research prototype; see
docs/journal/2026-12-24-guarantees.md and 2026-12-24-step-evidence.md).

`wend.Step.check` gives ``dict[str, Path]``: the paths of a step that passed
its checks, claiming nothing. `entered` makes the same checks and gives the
evidence of every port instead, looked up *by the expression the port was
declared with*, and `Entered.finish` does so for the exit::

    convert = Step(src=raw, dst=out)
    before = entered(convert, env)
    load(before[raw])            # Checked[what raw requires]
    ...
    after = before.finish()
    publish(after[out])          # Confirmed[what out ensures]

An expression already carries its declarations in its type, so the port needs
no second declaration, and the two phases are two values: an exit's evidence
does not exist before the exit was checked, nor if the body raised.

What only the data decides is said in the body, and checked at the exit:

- *how a port ended*. A step that writes a file or leaves none declares what
  holds either way, and each ending says more of the same port::

      part = layout.requires(Creatable)        # the port
      made, gone = part.ensures(File, Exists), part.ensures(Absent)
      ...
      run.end(made if rows else gone)
      ...
      after.get(made)            # Confirmed[file, exists], or None

- *which files a port was*. A port with ``open`` parameters is one file for
  each binding the body gives::

      run = entered(split, env, open=["shard"])
      write(run.at(shard, shard=3))            # Checked, of this file
      after = run.finish()
      after.all(shard)           # (({"shard": 3}, Confirmed[...]), ...)

Works wherever `Step` does; the experimental `Run` adds confinement, held
inputs and drafts, on Linux.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any, cast

from .._expr import PathExpr
from .._kinds import Checked, Confirmed
from ..conditions import Step
from ..errors import MissingBindingError, PathOperationError


__all__ = ["Entered", "Finished", "entered", "finished"]


# One file of a step: the port's name and the path rendered. Not the values
# bound: 1, 1.0 and True are one key of a dict, and three names of a file.
type _At = tuple[str, str]


def _phases(e: PathExpr[Any, Any, Any]) -> tuple[frozenset[Any], frozenset[Any]]:
    """What ``e`` declares in each phase. `Declarations` holds the bases of
    both phases as one, and evidence of one phase says nothing of the other."""
    c = e.conditions
    if c is None:
        return frozenset(), frozenset()
    return frozenset(c.requires), frozenset(c.ensures)


def _same(e: PathExpr[Any, Any, Any], port: PathExpr[Any, Any, Any]) -> bool:
    """Equality of paths ignores their conditions (SEMANTICS.md §10), and the
    type of a lookup's result comes from its key, so what each phase
    declares is compared too."""
    return e == port and _phases(e) == _phases(port)


def _ends(ending: PathExpr[Any, Any, Any], port: PathExpr[Any, Any, Any]) -> bool:
    """Whether ``ending`` is ``port`` with nothing changed but more ensured."""
    (before, after), (requires, ensures) = _phases(ending), _phases(port)
    return ending == port and before == requires and after >= ensures


class _Ports:
    __slots__ = ("_bound", "_evidence", "open", "step")

    def __init__(
        self,
        step: Step,
        bound: Step,
        evidence: Mapping[_At, Any],
        open: frozenset[str],
    ) -> None:
        self.step = step
        self._bound = bound
        self.open = open
        self._evidence = dict(evidence)

    def _names(self, port: PathExpr[Any, Any, Any], *, ending: bool) -> list[str]:
        """The ports declared as ``port``, or of which it is an ending."""
        is_it = _ends if ending else _same
        found = [n for n, e in self.step.paths.items() if is_it(port, e)]
        if not found:
            what = "a port, or an ending of one," if ending else "a port"
            raise KeyError(
                f"{port.pattern!r}, declaring what it does here, is not {what} of"
                f" {self.step!r}"
            )
        return found

    def _at(self, name: str, bindings: Mapping[str, Any]) -> _At:
        """The file of port ``name`` at these values of its open parameters."""
        e = self.step.paths[name]
        mine = e.param_names & self.open
        if unknown := bindings.keys() - mine:
            raise TypeError(f"{name} has no open parameter {sorted(unknown)}")
        if missing := mine - bindings.keys():
            raise MissingBindingError(set(missing))
        return name, self._bound.paths[name].render(bindings)

    def __iter__(self) -> Iterator[str]:
        return iter(dict.fromkeys(name for name, _ in self._evidence))

    def __repr__(self) -> str:
        shown = ", ".join(repr(e) for e in self._evidence.values())
        return f"{type(self).__name__}({shown})"


class Entered(_Ports):
    """What a step's entry checks found, by port, while its body runs."""

    __slots__ = ("_bindings", "_endings", "_env", "_fs")

    def __init__(
        self,
        step: Step,
        bound: Step,
        env: Mapping[str, Any],
        evidence: Mapping[_At, Checked],
        open: frozenset[str],
        fs: Any,
    ) -> None:
        super().__init__(step, bound, evidence, open)
        self._env, self._fs = dict(env), fs
        self._bindings: dict[_At, dict[str, Any]] = {at: {} for at in evidence}
        self._endings: dict[_At, PathExpr[Any, Any, Any]] = {}

    def __getitem__[A](self, port: PathExpr[A, Any, Any]) -> Checked[A]:
        """The evidence of a port with no open parameter."""
        name = self._names(port, ending=False)[0]
        return cast("Checked[A]", self._evidence[self._at(name, {})])

    def at[A](self, port: PathExpr[A, Any, Any], /, **open: Any) -> Checked[A]:
        """Check what ``port`` requires of one file of it, now, and make it
        one of the files `finish` confirms. A run names a file once."""
        name = self._names(port, ending=False)[0]
        at = self._at(name, open)
        if not open:
            raise TypeError(f"{name} has no open parameter: entering checked it")
        if at in self._evidence:
            raise FileExistsError(f"{name}: this run already has {at[1]}")
        evidence = self._bound.paths[name].checked(open, fs=self._fs)
        self._evidence[at], self._bindings[at] = evidence, open
        return cast("Checked[A]", evidence)

    def end(self, ending: PathExpr[Any, Any, Any], /, **open: Any) -> None:
        """Say how a port ended: ``ending`` is the port, ensuring more. Nothing
        is checked until `finish`; the last word counts."""
        for name in self._names(ending, ending=True):
            at = self._at(name, open)
            if at not in self._evidence:
                raise KeyError(f"{name} at {open}: `at` has not checked it")
            verbs = self.step.paths[name].declares.verbs
            if more := ending.declares.verbs - verbs:
                # Whoever may write a file may leave none: what a graph knows of
                # the path is forgotten either way. Any other effect is news.
                if not (more <= {"create", "delete"} and verbs & {"create", "write"}):
                    raise PathOperationError(
                        f"{name} does not declare that the step may"
                        f" {' or '.join(sorted(more))} it, as this ending says"
                    )
            self._endings[at] = ending

    def unlisted(self, port: PathExpr[Any, Any, Any], /) -> list[Path]:
        """What is on the filesystem now under ``port``'s expression, for some
        value of its open parameters, that this run has not named with `at`:
        left by an earlier attempt, or written past it."""
        name = self._names(port, ending=False)[0]
        mine = {e.path for (n, _), e in self._evidence.items() if n == name}
        found = self._bound.paths[name].glob(fs=self._fs)
        return sorted(p for m in found if (p := Path(m.path)) not in mine)

    def finish(self) -> Finished:
        """Check what every port ensures, as `Step.confirm` does, and what its
        ending ensures if `end` named one; raise the first that fails."""
        evidence, ended = {}, {}
        for at in self._evidence:
            ended[at] = self._endings.get(at, self.step.paths[at[0]])
            evidence[at] = (
                ended[at].bind(self._env).confirmed(self._bindings[at], fs=self._fs)
            )
        return Finished(
            self.step, self._bound, evidence, self.open, ended, self._bindings
        )


class Finished(_Ports):
    """What a step's exit check found, by port."""

    __slots__ = ("_bindings", "_ended")

    def __init__(
        self,
        step: Step,
        bound: Step,
        evidence: Mapping[_At, Confirmed],
        open: frozenset[str],
        ended: Mapping[_At, PathExpr[Any, Any, Any]],
        bindings: Mapping[_At, dict[str, Any]],
    ) -> None:
        super().__init__(step, bound, evidence, open)
        self._bindings = dict(bindings)
        self._ended = dict(ended)

    def get[A](
        self, ending: PathExpr[Any, Any, A], /, **open: Any
    ) -> Confirmed[A] | None:
        """The evidence of a port that ended as ``ending``, or None if it did
        not, or if the run had no such file. None confirms nothing: that a file
        is absent is an ending of its own."""
        for name in self._names(ending, ending=True):
            at = self._at(name, open)
            if at in self._ended and self._is(ending, at):
                return cast("Confirmed[A]", self._evidence[at])
        return None

    def __getitem__[A](self, port: PathExpr[Any, Any, A]) -> Confirmed[A]:
        """`get`, where the port must have ended so."""
        found = self.get(port)
        if found is None:
            raise KeyError(f"{port.pattern!r} did not end as this declares")
        return found

    def all[A](
        self, ending: PathExpr[Any, Any, A], /
    ) -> tuple[tuple[dict[str, Any], Confirmed[A]], ...]:
        """Every file of a port that ended as ``ending``, with the open
        parameters the body bound, in the order it named them."""
        names = self._names(ending, ending=True)[:1]
        return tuple(
            (dict(self._bindings[at]), cast("Confirmed[A]", e))
            for at, e in self._evidence.items()
            if at[0] in names and self._is(ending, at)
        )

    def _is(self, ending: PathExpr[Any, Any, Any], at: _At) -> bool:
        """The port itself holds of every ending, which ensures no less."""
        return _same(ending, self._ended[at]) or _same(ending, self.step.paths[at[0]])


def entered(
    step: Step, env: Mapping[str, Any], *, open: Iterable[str] = (), fs: Any = None
) -> Entered:
    """Check what every port requires, as `Step.check` does, in declaration
    order; raise the first that fails, or return the evidence. Parameters named
    in ``open`` are left to the body, and so are the ports that use them (see
    `Entered.at`); every other one is bound here."""
    names = frozenset(open)
    if unknown := names - step.param_names:
        raise ValueError(f"open: {step!r} has no parameter {sorted(unknown)}")
    if early := names & env.keys():
        raise ValueError(f"{sorted(early)} are open: bind them in the body")
    bound = _bound(step, env, names)
    evidence: dict[_At, Checked] = {}
    for name, e in bound.paths.items():
        if left := e.param_names - names:
            raise MissingBindingError(set(left))
        if not e.param_names:
            evidence[name, e.render()] = e.checked(fs=fs)
    return Entered(step, bound, env, evidence, names, fs)


def finished(step: Step, env: Mapping[str, Any], *, fs: Any = None) -> Finished:
    """Check what every port ensures, as `Step.confirm` does, for a step that
    was not `entered` here."""
    bound = _bound(step, env, frozenset())
    evidence: dict[_At, Confirmed] = {}
    ended: dict[_At, PathExpr[Any, Any, Any]] = {}
    for name, e in bound.paths.items():
        if e.param_names:
            raise MissingBindingError(set(e.param_names))
        at = name, e.render()
        evidence[at], ended[at] = e.confirmed(fs=fs), step.paths[name]
    bindings: dict[_At, dict[str, Any]] = {at: {} for at in evidence}
    return Finished(step, bound, evidence, frozenset(), ended, bindings)


def _bound(step: Step, env: Mapping[str, Any], open: frozenset[str]) -> Step:
    """``step`` with all a run knows bound: ``env``, and each port's defaults
    for the rest, which a glob of the port would otherwise leave free."""
    ports = step.bind(env).paths
    return Step(
        {
            name: e.bind(
                {
                    n: p.default
                    for n, p in e.params.items()
                    if p.has_default and n not in open
                }
            )
            for name, e in ports.items()
        }
    )

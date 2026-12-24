"""Runs of one step: which may collide, and outputs only the data decides.

Prototype for two gaps the taxi demonstration found
(docs/journal/2026-12-24-runs.md, 2026-12-24-run-constraints.md). Not public API.

A pipeline runs one `Step` many times. Each parameter of the step is then one
of three things, and `Runs` says which:

- *key*: what tells one run from another. Two runs differ in at least one;
- *open*: decided inside a run, by the data, any number of times;
- *shared*, all the others: one value across every run (the data root).

From that one declaration:

- `Runs.crossings` says what two different runs may do to each other's paths,
  without listing any run (`relate_runs`);
- `between` says the same of a run of one step and a run of another, over the
  pairs of runs that meet given constraints (`Same`, `Differ`);
- `kinds` relates several steps, every run of one to every run of another, as
  one `EffectGraph` whose steps stand for all their runs;
- `Runs.enter` runs one of them, checking what is bound on entry and each open
  output as it is written.

``relate_runs`` assumes values of builtin types (``builtin_values=True``).
"""

from __future__ import annotations

import copy
import os
from collections.abc import Generator, Iterable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from wend._expr import P, PathExpr, _make_env
from wend._kinds import Checked, Confirmed
from wend._relate import (
    Certainty,
    Example,
    How,
    Relation,
)
from wend._runs import (
    Constraint,
    Differ,
    Same,
    _fresh,
    _parted,
    _renamed,
    differ,
    relate_runs,
)
from wend.conditions import Absent, Step
from wend.effects import Dependency, EffectGraph, Hazard
from wend.errors import MissingBindingError
from wend.lineage import Ledger, tags


# -- a step's runs ---------------------------------------------------------------


@dataclass(frozen=True)
class Crossing:
    """What two runs may do to each other: ``first`` and ``second`` name a
    path of each. A ``"conflict"``
    is two changes of one path; in a ``"dependency"`` the second run reads
    what the first writes; in a ``"hazard"`` the second deletes what the
    first reads."""

    kind: Literal["conflict", "dependency", "hazard"]
    first: str
    second: str
    certainty: Certainty
    example: Example | None = field(default=None, compare=False)

    def __str__(self) -> str:
        text = f"{self.kind} of {self.first} and {self.second}: {self.certainty}"
        ex = self.example
        return text if ex is None else f"{text} (e.g. {ex.a_path})"


class Runs:
    """The runs of ``step``: no two have the same ``key``, and each decides
    its ``open`` parameters for itself, once for each file it writes. Every
    other parameter is shared by all of them.

    A path that uses an open parameter is an *open output*: a run writes any
    number of files of it. A path in ``optional`` is written once or not at
    all. Both may only be created or written: what a run reads must be known
    when it starts.

    A path in ``replace`` holds, once a run ends, the files that run wrote and
    no others of its key: what an earlier run of the key left is deleted. That
    is refused unless the key can be read back from the path, since the files
    deleted could otherwise be another run's, and unless the path is never one
    of the step's others. Of other steps' files it knows nothing: `between`
    does.
    """

    def __init__(
        self,
        step: Step,
        *,
        key: Iterable[str],
        open: Iterable[str] = (),
        optional: Iterable[str] = (),
        replace: Iterable[str] = (),
    ) -> None:
        self.step = step
        self.key, self.open = frozenset(key), frozenset(open)
        self.optional, self.replace = frozenset(optional), frozenset(replace)
        for what, names in (("key", self.key), ("open", self.open)):
            if unknown := names - step.param_names:
                raise ValueError(f"{what}: {step} has no parameter {sorted(unknown)}")
        if both := self.key & self.open:
            raise ValueError(f"both key and open: {sorted(both)}")
        if unknown := self.optional - step.paths.keys():
            raise ValueError(f"optional: {step} has no path {sorted(unknown)}")
        self.shared = step.param_names - self.key - self.open
        self.outputs = {
            k: e
            for k, e in step.paths.items()
            if e.param_names & self.open or k in self.optional
        }
        for k, e in self.outputs.items():
            d = e.declares
            if not d.verbs or d.verbs - {"create", "write"} or "exists" in d.requires:
                raise ValueError(
                    f"{k} is open or optional, so it may only be created or written"
                )
        if unknown := self.replace - self.outputs.keys():
            raise ValueError(f"replace: not open or optional: {sorted(unknown)}")
        for k in sorted(self.replace):
            e = self.outputs[k]
            r = relate_runs(e, e, *self._apart())
            if r.same != "never":
                raise ValueError(
                    f"cannot replace {k}: {e.pattern} may name a file of a run with"
                    f" another key{''.join(f', as {ex.a_path}' for ex in r.examples[:1])}"
                )
            for other, o in step.paths.items():
                # Any run's, this one's included: only what all runs share is tied.
                if other != k and relate_runs(e, o, Same(*self.shared)).same != "never":
                    raise ValueError(
                        f"cannot replace {k}: {e.pattern} may name the step's {other}"
                    )

    def __repr__(self) -> str:
        return f"Runs({self.step}, key={sorted(self.key)}, open={sorted(self.open)})"

    def _apart(self) -> tuple[Constraint, ...]:
        """What holds of any two different runs."""
        if not self.key:
            raise ValueError(f"{self} has no key: nothing tells its runs apart")
        return Same(*self.shared), Differ(*self.key)

    def crossings(self, **options: Any) -> list[Crossing]:
        """What two runs with different keys may do to each other's declared
        paths. Empty: no run changes a path another run declares, for any keys
        of builtin values, so they may run at once or in any order. Otherwise
        the caller must keep the runs apart, or in order."""
        return _crossings(self, self, self._apart(), **options)

    def _defaults(self, env: Mapping[str, Any]) -> dict[str, Any]:
        """The default of each name ``env`` leaves out and the run must know."""
        out: dict[str, Any] = {}
        for e in self.step.paths.values():
            for n, p in e.params.items():
                if n in env or n in self.open or not p.has_default:
                    continue
                if n in out and differ(out[n], p.default):
                    raise ValueError(
                        f"{n!r} has two defaults, {out[n]!r} and {p.default!r}: bind it"
                    )
                out[n] = p.default
        return out

    @contextmanager
    def enter(
        self, mapping: Any = None, /, *, ledger: Ledger | None = None, **kw: Any
    ) -> Generator[Run]:
        """One run, with every parameter bound but the open ones.

        Entering checks the preconditions of every path without an open
        parameter. In the body, ``run.outputs[name](**open)`` writes one file
        of an open output. Leaving without an exception checks the
        postconditions of the other paths, deletes what earlier runs left of
        the outputs in ``replace``, then records what the run did in
        ``ledger``. Of any other output it says nothing of a file the body did
        not write through ``run.outputs``: see `Output.unlisted`.
        """
        env = _make_env(mapping, kw)
        if early := self.open & env.keys():
            raise ValueError(f"{sorted(early)} are open: bind them in the run")
        # Defaults are values of this run too: left out, a key would stay free
        # in its outputs, which would then name every run's files.
        env = {**self._defaults(env), **env}
        outputs = {}
        for k, e in self.outputs.items():
            bound = e.bind(env)
            if missing := set(bound.param_names - self.open):
                raise MissingBindingError(missing)
            outputs[k] = Output(k, bound, self.open)
        closed = {k: e for k, e in self.step.paths.items() if k not in outputs}
        run = Run({k: e.checked(env) for k, e in closed.items()}, outputs)
        try:
            yield run
        finally:
            for o in outputs.values():
                o._over = True
        run.confirmed = {k: e.confirmed(env) for k, e in closed.items()}
        for k in sorted(self.replace):
            outputs[k]._clear()
        if ledger is not None:
            self._record(ledger, run, env)

    def _record(self, ledger: Ledger, run: Run, env: Mapping[str, Any]) -> None:
        paths = self.step.paths
        reads = [
            run.checked[e.name].path for e in self.step.effects() if "read" in e.verbs
        ]
        for e in self.step.effects():
            if not e.verbs & {"create", "write", "delete"}:
                continue
            if e.name in run.outputs:
                o = run.outputs[e.name]
                made = [(w.evidence.path, w.bindings) for w in o.written]
                made += [(c.path, {}) for c in o.cleared]
            else:
                made = [(run.checked[e.name].path, {})]
            used = {k: v for k, v in env.items() if k in paths[e.name].param_names}
            for path, extra in made:
                ledger.record(
                    path,
                    reads,
                    operation=repr(self.step),
                    bindings={**used, **extra},
                    tags=tags(e.expr),
                )


def between(
    x: Runs, y: Runs, *constraints: Constraint, **options: Any
) -> list[Crossing]:
    """What a run of ``x`` and a run of ``y`` may do to each other's declared
    paths, over the pairs that meet ``constraints``. The parameters both share
    are tied already.

    Empty under ``Differ("day")`` means that runs of different days never
    touch: a run of ``y`` has to wait only for the runs of ``x`` of its day."""
    tied = Same(*(x.shared & y.shared))
    return _crossings(x, y, (tied, *constraints), **options)


def _crossings(
    x: Runs, y: Runs, constraints: tuple[Constraint, ...], **options: Any
) -> list[Crossing]:
    graph = _TwoRuns(x.step, y.step, constraints, **options)
    out: dict[Any, Crossing] = {}
    for link in graph.links(*graph.steps):
        if isinstance(link, Dependency):
            kind, p, q = "dependency", link.producer, link.consumer
        elif isinstance(link, Hazard):
            kind, p, q = "hazard", link.reader, link.deleter
        else:
            kind, p, q = "conflict", link.first, link.second
        names: tuple[Any, ...] = (p.name, q.name)
        if x is not y:
            names = (str(p), str(q))
        elif kind == "conflict":
            names = tuple(sorted(names))
        # Of one step's runs each link shows twice: either may be the first.
        key = (kind, getattr(link, "via", ""), names)
        found = Crossing(kind, p.name, q.name, link.certainty, link.example())
        out.setdefault(key, found)
    return list(out.values())


class _TwoRuns(EffectGraph):
    """A run of ``x`` and a run of ``y``, which meet ``constraints``, as the
    graph of two steps: the second with the names not tied renamed. A path
    of one is related to a path of the other by `relate_runs`, so every rule
    of `EffectGraph` holds of what is left once the keys are read."""

    def __init__(
        self, x: Step, y: Step, constraints: tuple[Constraint, ...], **options: Any
    ) -> None:
        tied, _ = _parted(constraints)
        names = _fresh(x.param_names | y.param_names, y.param_names - tied)
        # (rebuilt, so that no path object is on both sides)
        first = Step({k: copy.copy(e) for k, e in x.paths.items()})
        other = Step({k: _renamed(copy.copy(e), names) for k, e in y.paths.items()})
        self._constraints = constraints
        self._side = {
            id(s.paths[k]): (i, e)
            for i, (s, of) in enumerate(((first, x), (other, y)))
            for k, e in of.paths.items()
        }
        self._crossed: dict[tuple[int, int], Any] = {}
        steps = {"one run": first, "another": other}
        super().__init__(steps, builtin_values=True, **options)

    def _analysis(self, a: Any, b: Any) -> Any:
        x, y = self._side.get(id(a)), self._side.get(id(b))
        if x is None or y is None or x[0] == y[0]:
            return super()._analysis(a, b)
        at = (id(a), id(b))
        if at not in self._crossed:
            self._crossed[at] = _Answered(
                relate_runs(x[1], y[1], *self._constraints, thorough=self.thorough)
            )
        return self._crossed[at]


@dataclass(frozen=True)
class _Answered:
    """A `Relation` where `EffectGraph` asks an analysis."""

    relation: Relation

    def __call__(self, how: How) -> Certainty:
        return self.relation[how]

    def example(self, how: How) -> Example | None:
        return next((ex for ex in self.relation.examples if ex.how == how), None)


def _renamed_step(step: Step, names: Mapping[str, str]) -> Step:
    return Step({k: _renamed(e, names) for k, e in step.paths.items()})


def kinds(steps: Mapping[str, Runs], **options: Any) -> EffectGraph:
    """Every run of each step against every run of each other: an
    `EffectGraph` with one step for all the runs of each, whose key and open
    parameters are its own (named ``name@step``). Where it puts one step after
    another, every run of the one follows every run of the other. What the
    runs of one step do to each other is `Runs.crossings`."""
    roles: dict[str, bool] = {}
    out = {}
    for name, runs in steps.items():
        for n in runs.step.param_names:
            if roles.setdefault(n, n in runs.shared) != (n in runs.shared):
                raise ValueError(f"{n!r} is shared by some steps' runs and not others'")
        own = {n: f"{n}@{name}" for n in runs.key | runs.open}
        out[name] = _renamed_step(runs.step, own)
    return EffectGraph(out, **options)


# -- one run ---------------------------------------------------------------------


@dataclass(frozen=True)
class Written:
    """One file of an open output: what the body bound, and the evidence that
    the output's postconditions held when it was written."""

    bindings: dict[str, Any]
    evidence: Confirmed


class Output:
    """One open or optional output within one run. ``written`` lists the files
    made through it, each confirmed as it was made, and ``cleared`` those an
    earlier run left and this one deleted, each found absent after."""

    def __init__(self, name: str, expr: PathExpr, open: frozenset[str]) -> None:
        self.name, self.expr, self.open = name, expr, open
        self.written: list[Written] = []
        self.cleared: list[Confirmed] = []
        self._taken: set[Path] = set()
        self._over = False

    @contextmanager
    def __call__(self, mapping: Any = None, /, **kw: Any) -> Generator[Path]:
        """Write one file: check the output's preconditions of it, give its
        path, then check its postconditions. A run writes a path once."""
        if self._over:
            raise RuntimeError(f"{self.name}: the run is over")
        env = _make_env(mapping, kw)
        used = {n: v for n, v in env.items() if n in self.expr.param_names}
        path = self.expr.resolve(used)
        if path in self._taken:
            raise FileExistsError(f"{self.name}: this run already writes {path}")
        self._taken.add(path)
        try:
            self.expr.check(used)
            yield path
            evidence = self.expr.confirmed(used)
        except BaseException:
            self._taken.discard(path)
            raise
        self.written.append(Written(used, evidence))

    def unlisted(self) -> list[Path]:
        """Files on disk now that this output names and this run did not
        write through it: left by an earlier run of the same key, or written
        past it. Nothing else reports them."""
        mine = {w.evidence.path for w in self.written}
        if self.expr.param_names:
            found = [Path(m.path) for m in self.expr.glob()]
        else:
            found = [p for p in [self.expr.resolve()] if os.path.lexists(p)]
        return sorted(p for p in found if p not in mine)

    def _clear(self) -> None:
        if free := self.expr.param_names - self.open:
            raise RuntimeError(f"{self.name}: {sorted(free)} not bound, so not cleared")
        for p in self.unlisted():
            p.unlink()
            self.cleared.append(P(p).ensures(Absent).confirmed())


@dataclass
class Run:
    """One run. ``checked`` holds the evidence of entry, ``outputs`` the open
    outputs, and ``confirmed`` the evidence of exit: None until then."""

    checked: dict[str, Checked]
    outputs: dict[str, Output]
    confirmed: dict[str, Confirmed] | None = None

    def __getitem__(self, name: str) -> Path:
        return self.checked[name].path


__all__ = [
    "Crossing",
    "Differ",
    "Output",
    "Run",
    "Runs",
    "Same",
    "Written",
    "between",
    "differ",
    "kinds",
    "relate_runs",
]

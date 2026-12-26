"""Steps whose files only the data decides (research prototype; see
docs/journal/2026-12-26-data-steps.md). Not public API.

A pipeline runs one `Step` many times, and a run may not know which files it
will make until it has read its input. `Runs` declares that::

    split = Runs(
        Step(src=raw, out=trips),
        key=["service", "file_year", "file_month"],  # tells two runs apart
        open=["year", "month"],                      # each run finds these
    )

Four kinds of statement follow from it, and none is ever turned into another:

- *static*: what two runs may do to each other's paths, for every key at once
  (`Runs.crossings`), and what an interrupted attempt may break for the next
  (`Runs.retry`). `Crossings.assumptions` names what the answer rests on, and a
  promise about the data that it needed is among them;
- *observation*: `Checked` and `Confirmed`, as everywhere in wend: one path, at
  one time;
- *receipt*: `Run.receipt`, which exists only once the whole run succeeded. It
  holds the evidence of every file the run named, all of it taken at the exit;
- *standing*: `History` orders the runs of one process, and says of a receipt
  which runs may have changed its paths since (`History.since`).

One run::

    history = History()
    with split.enter(source, history=history) as run:
        for (y, m), rows in by_month(run[raw]):
            write(rows, run.at(trips, year=y, month=m))
    run.receipt.all(trips)  # one Outcome for each file

Leaving the block without an exception checks that:

- every file named is as its port ensures;
- each file the run makes changed since the run started, and nothing it only
  reads did since the run named it;
- nothing else is on disk under the names the run owns.

If a check fails, or the body raises, the run is aborted: it has no receipt, and
everything its step declares it may change counts as changed.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Generator, Iterable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, cast

from .._expr import P, PathExpr, _make_env
from .._kinds import Checked, Confirmed
from .._relate import relate
from .._runs import Constraint, Differ, Same, relate_runs
from ..conditions import Absent, Exists, Step
from ..errors import (
    ConditionError,
    MissingBindingError,
    PathExistsError,
    WendError,
    _check_option_keywords,
)
from ..lineage import Ledger, tags
from .runs import Crossing, _crossings


__all__ = [
    "Crossings",
    "Doubt",
    "History",
    "Outcome",
    "Receipt",
    "Run",
    "Runs",
    "UnsettledError",
]

_CHANGES = frozenset({"create", "write", "delete"})
STATIC = frozenset({"builtin values", "declared effects", "lexical identity"})
"""What every `Crossings` rests on: values bound are of builtin types; a run
does to its paths what its step declares; two spellings are two files."""


# -- the declaration -----------------------------------------------------------


@dataclass(frozen=True)
class Crossings:
    """What pairs of runs may do to each other, for every pair in ``over``.

    ``links`` has each conflict, dependency and hazard that was found or not
    ruled out (`Crossing.certainty` says which). ``assumptions`` names what the
    absence of any other rests on."""

    links: tuple[Crossing, ...]
    over: tuple[Constraint, ...]
    assumptions: frozenset[str]

    @property
    def apart(self) -> bool:
        """No link: under the assumptions, no such pair of runs interferes."""
        return not self.links


class Runs:
    """The runs of ``step``, and what each parameter is across them.

    - ``key``: tells one run from another;
    - ``open``: found by a run from its data, once for each file;
    - all the others are *shared*: the same in every run.

    A path that uses an open parameter names any number of files in one run,
    none included. A path in ``optional`` (by its name in the step) names one
    file or none. A run says which with `Run.at`."""

    def __init__(
        self,
        step: Step,
        *,
        key: Iterable[str],
        open: Iterable[str] = (),
        optional: Iterable[str] = (),
    ) -> None:
        self.step = step
        self.key, self.open = frozenset(key), frozenset(open)
        self.optional = frozenset(optional)
        for what, names, known in (
            ("key", self.key, step.param_names),
            ("open", self.open, step.param_names),
            ("optional", self.optional, step.paths.keys()),
        ):
            if unknown := names - known:
                raise ValueError(f"{what}: {step} has no {sorted(unknown)}")
        if both := self.key & self.open:
            raise ValueError(f"both key and open: {sorted(both)}")
        self.shared = step.param_names - self.key - self.open
        seen: list[tuple[str, PathExpr[Any, Any, Any]]] = []
        for name, e in step.paths.items():
            for other, o in seen:
                if _same(e, o):
                    raise ValueError(f"{name} and {other} are declared alike")
            seen.append((name, e))
        self._verbs = {e.name: e.verbs for e in step.effects()}
        self._owned: dict[str, bool] = {}
        self._apart: dict[Any, bool] = {}

    def __repr__(self) -> str:
        return f"Runs({self.step}, key={sorted(self.key)}, open={sorted(self.open)})"

    # -- static --

    def crossings(
        self,
        other: Runs | None = None,
        *over: Constraint,
        assuming: Iterable[Constraint] = (),
    ) -> Crossings:
        """What a run of this step and a run of ``other`` may do to each
        other's paths, over every pair that meets ``over``. Without ``other``,
        of two runs of this step with different keys. The parameters both share
        have one value.

        ``assuming`` gives constraints that ``over`` does not imply and the
        caller promises, as that two chunks never start at one entity. They are
        used only for what is not settled without them, and are named in the
        result's assumptions where they settled something."""
        if other is None:
            if not self.key:
                raise ValueError(f"{self} has no key: nothing tells its runs apart")
            other, over = self, (*over, Differ(*self.key))
        assuming = tuple(assuming)
        cs = (Same(*(self.shared & other.shared)), *over)
        links = _crossings(cast(Any, self), cast(Any, other), cs)
        assumed: frozenset[str] = frozenset()
        if links and assuming:
            fewer = _crossings(cast(Any, self), cast(Any, other), (*cs, *assuming))
            if len(fewer) < len(links):
                links, assumed = fewer, frozenset(map(repr, assuming))
        return Crossings(tuple(links), cs, STATIC | assumed)

    def retry(self) -> Crossings:
        """What an attempt that stopped anywhere may break for the next attempt
        of the same key: the next reads or needs what the first deletes
        (``"hazard"``), reads what it wrote (``"dependency"``), or needs absent
        what it may have made (``"conflict"``). In each link ``second`` is the
        path the next attempt needs. Apart: a new attempt can always be entered,
        so far as the runs decide it."""
        cs = (Same(*self.shared, *self.key),)
        found: dict[Any, Crossing] = {}
        paths = self.step.paths
        for name, e in paths.items():
            needs = e.declares.requires
            for by, o in paths.items():
                verbs = self._verbs[by]
                kind: Literal["conflict", "dependency", "hazard"]
                if "delete" in verbs and needs & {"exists", "read", "list"}:
                    kind = "hazard"
                elif verbs & {"create", "write"} and needs & {"read", "list"}:
                    kind = "dependency"
                elif verbs & {"create", "write"} and "absent" in needs:
                    kind = "conflict"
                else:
                    continue
                r = relate_runs(o, e, *cs)
                answers = [r.same, r.inside, r.contains]
                if set(answers) == {"never"}:
                    continue
                best = next(
                    a for a in ("always", "sometimes", "unknown") if a in answers
                )
                ex = r.examples[0] if r.examples else None
                found[kind, by, name] = Crossing(kind, by, name, best, ex)
        return Crossings(tuple(found.values()), cs, STATIC)

    def owns(self, name: str) -> bool:
        """Whether the path ``name`` of one run is never that of a run with
        another key, so that what a run finds under it is its own."""
        if name not in self._owned:
            e = self.step.paths[name]
            self._owned[name] = not self.key or (
                relate_runs(e, e, Same(*self.shared), Differ(*self.key)).same == "never"
            )
        return self._owned[name]

    def _names(self, port: PathExpr[Any, Any, Any]) -> str:
        for name, e in self.step.paths.items():
            if _same(e, port):
                return name
        raise KeyError(
            f"{port.pattern!r}, declaring what it does here, is not a path of"
            f" {self.step!r}"
        )

    def _settled(self, name: str) -> bool:
        """Whether a run names exactly one file of ``name``, known at entry."""
        return name not in self.optional and not (
            self.step.paths[name].param_names & self.open
        )

    def _changers(self) -> list[str]:
        """The paths a run may change: as in `EffectGraph`, one that declares
        nothing at all has an unknown effect."""
        return [
            k
            for k, verbs in self._verbs.items()
            if verbs & _CHANGES
            or not (verbs or "exists" in self.step.paths[k].declares.requires)
        ]

    def _env(self, mapping: Any, kw: dict[str, Any]) -> dict[str, Any]:
        env = _make_env(mapping, kw)
        if early := self.open & env.keys():
            raise ValueError(f"{sorted(early)} are open: a run finds them")
        for e in self.step.paths.values():
            for n, p in e.params.items():
                if n not in env and n not in self.open and p.has_default:
                    env[n] = p.default
        if missing := (self.key | self.shared) - env.keys():
            raise MissingBindingError(set(missing))
        return {n: env[n] for n in self.key | self.shared}

    # -- running --

    @contextmanager
    def enter(
        self,
        mapping: Any = None,
        /,
        *,
        history: History | None = None,
        fs: Any = None,
        **kw: Any,
    ) -> Generator[Run]:
        """One run, with every parameter bound but the open ones. Entering
        checks what each path that is known now requires. Leaving without an
        exception seals the run (see the module docstring)."""
        env = _make_env(mapping, kw)
        _check_option_keywords(
            "enter", self.step, env, [("history", history, None), ("fs", fs, None)]
        )
        run = Run(self, self._env(env, {}), fs, history or History())
        run._history._start(run)
        try:
            for name in self.step.paths:
                if self._settled(name):
                    run._name(name, {})
        except BaseException:
            run._state = "aborted"
            run._history._withdraw(run)
            raise
        try:
            yield run
            run._seal()
        except BaseException:
            run._state = "aborted"
            raise
        finally:
            run._history._stop(run)


def _phases(e: PathExpr[Any, Any, Any]) -> tuple[frozenset[Any], frozenset[Any]]:
    c = e.conditions
    if c is None:
        return frozenset(), frozenset()
    return frozenset(c.requires), frozenset(c.ensures)


def _same(e: PathExpr[Any, Any, Any], o: PathExpr[Any, Any, Any]) -> bool:
    """Equality of paths ignores their conditions, and a lookup's type comes
    from its key, so what each phase declares is compared too."""
    return e == o and _phases(e) == _phases(o)


# -- one run -------------------------------------------------------------------

Change = Literal["created", "changed", "removed", "unchanged", "absent", "unknown"]

# A kernel stamps files with a clock that may lag ours by one of its ticks, 1 to
# 10 ms: a change this long before a run started may have been made after it.
_TICK_NS = 20_000_000


# What one lookup of a path saw: its device, inode, size and times, () where the
# filesystem shows none of them, or None if nothing is there.
type _Look = tuple[int, ...] | None


def _look(path: Path, fs: Any) -> _Look:
    from ..fs import LocalFS

    if fs is None or isinstance(fs, LocalFS):
        try:
            s = os.stat(path)
        except OSError:
            return () if os.path.lexists(path) else None
        return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns
    try:  # a store's metadata need not show a write
        P(str(path)).requires(Exists).check(fs=fs)
    except FileNotFoundError:
        return None
    return ()


def _change(before: _Look, after: _Look, start: int) -> Change:
    """How a path went from one lookup to another, in a run that started at
    ``start`` (ns). Found alike, it was changed since the start or not by the
    time of its last change, for a file named only once it was written."""
    if before is None:
        return "absent" if after is None else "created"
    if after is None:
        return "removed"
    if before != after:
        return "changed"
    if not after or start - _TICK_NS <= after[-1] < start:
        return "unknown"
    return "changed" if after[-1] >= start else "unchanged"


@dataclass(frozen=True)
class Outcome[Q]:
    """How one file of a run ended.

    ``evidence`` is that its port's `ensures` held at the exit. ``change``
    says what became of the path while the run was open: ``"unknown"`` is that
    the filesystem does not show it. It says that something changed the file,
    which was this run only if nothing else writes there."""

    port: str
    bindings: Mapping[str, Any]
    evidence: Confirmed[Q]
    change: Change

    @property
    def path(self) -> Path:
        return self.evidence.path


@dataclass
class _Named:
    port: str
    open: dict[str, Any]
    checked: Checked
    before: _Look
    keep: bool = False


class Run:
    """One run, between its entry and its exit. Made by `Runs.enter`."""

    def __init__(
        self, runs: Runs, bindings: dict[str, Any], fs: Any, history: History
    ) -> None:
        self.runs, self.bindings, self.fs = runs, bindings, fs
        self._history = history
        self._started = time.time_ns()
        self._bound = runs.step.bind(bindings)
        self._files: dict[tuple[str, Path], _Named] = {}
        self._state: Literal["open", "sealed", "aborted"] = "open"
        self._receipt: Receipt | None = None

    def __repr__(self) -> str:
        key = ", ".join(f"{k}={self.bindings[k]!r}" for k in sorted(self.runs.key))
        return f"<Run {key}: {self._state}>"

    @property
    def state(self) -> Literal["open", "sealed", "aborted"]:
        return self._state

    @property
    def receipt(self) -> Receipt:
        """What the run did, once all of it succeeded."""
        if self._receipt is None:
            raise UnsettledError(f"{self!r} has no receipt")
        return self._receipt

    def _body(self) -> None:
        if self._state != "open":
            raise UnsettledError(f"{self!r} is over")

    def __getitem__[C](self, port: PathExpr[C, Any, Any]) -> Checked[C]:
        """What entering found of a path that names one file, known then."""
        name = self.runs._names(port)
        if not self.runs._settled(name):
            raise KeyError(f"{name}: the run says which file, with `at`")
        path = Path(self._bound.paths[name].render())
        return cast("Checked[C]", self._files[name, path].checked)

    def at[C](
        self, port: PathExpr[C, Any, Any], mapping: Any = None, /, **open: Any
    ) -> Checked[C]:
        """Name one file of an open or optional path: check now what the path
        requires of it, and at the exit what it ensures. A run names a file
        once, before or after it writes it. A file it makes has to have changed
        since the run started; see `keep`."""
        self._body()
        name = self.runs._names(port)
        if self.runs._settled(name):
            raise TypeError(f"{name} names one file, and entering checked it")
        return cast("Checked[C]", self._name(name, _make_env(mapping, open)))

    def _name(self, name: str, open: dict[str, Any]) -> Checked:
        e = self._bound.paths[name]
        if unknown := open.keys() - e.param_names:
            raise TypeError(f"{name} has no open parameter {sorted(unknown)}")
        if missing := e.param_names - open.keys():
            raise MissingBindingError(set(missing))
        path = Path(e.render(open))
        if (name, path) in self._files:
            raise FileExistsError(f"{name}: this run already names {path}")
        before = _look(path, self.fs)
        checked = e.checked(open, fs=self.fs)
        self._files[name, path] = _Named(name, open, checked, before)
        return checked

    def keep(
        self, port: PathExpr[Any, Any, Any], mapping: Any = None, /, **open: Any
    ) -> None:
        """Say that a file the run makes is left as it was found, already up to
        date: the exit then requires that it did not change. An open or
        optional one that the run has not named is named."""
        self._body()
        name = self.runs._names(port)
        env = _make_env(mapping, open)
        at = name, Path(self._bound.paths[name].render(env))
        if at not in self._files:
            self._name(name, env)
        self._files[at].keep = True

    def unlisted(self, port: PathExpr[Any, Any, Any]) -> list[Path]:
        """What is on disk under the names this run owns of ``port`` and the
        run has not named: left by an earlier attempt, or written past it. The
        exit refuses these, so a body that knows them to be stale deletes them.

        Raises ValueError where another run's file could be among them."""
        name = self.runs._names(port)
        if not self.runs.owns(name):
            raise ValueError(
                f"{name}: {port.pattern!r} may name a file of a run with another key"
            )
        return self._unlisted(name)

    def _unlisted(self, name: str) -> list[Path]:
        e = self._bound.paths[name]
        mine = {path for _, path in self._files}
        if not e.param_names:
            path = Path(e.render())
            found = {path} if _look(path, self.fs) is not None else set()
        else:
            two: list[Any] = []
            # A path with two readings is there all the same.
            matches = e.glob(fs=self.fs, follow_symlinks=True, ambiguous=two.append)
            found = {Path(m.path) for m in matches} | {Path(x.path) for x in two}
        return sorted(found - mine)

    def _only_read(self, name: str) -> bool:
        """Whether the run reads or lists ``name`` and changes nothing at, above
        or below it."""
        runs = self.runs
        verbs = runs._verbs[name]
        return bool(verbs) and not (
            verbs & _CHANGES
            or any(_may_touch(self, name, self, q) for q in runs._changers())
        )

    def _seal(self) -> None:
        self._history._sealing(self)
        runs, outcomes = self.runs, []
        for (name, path), n in self._files.items():
            e = self._bound.paths[name]
            evidence = e.confirmed(n.open, fs=self.fs)
            after = _look(path, self.fs)
            change = _change(n.before, after, self._started)
            made = "create" in runs._verbs[name] and "exists" in evidence.atoms
            # Making a directory that is there leaves it as it was.
            if (
                made
                and not n.keep
                and change == "unchanged"
                and not os.path.isdir(path)
            ):
                raise ConditionError(
                    str(path), Exists, "has not changed since the run started: write it, or say that the run keeps it",
                )  # fmt: skip
            if n.before != after and self._only_read(name):
                raise ConditionError(
                    str(path), Exists, f"was read, and {change} meanwhile"
                )
            if n.keep and change not in ("unchanged", "unknown"):
                raise ConditionError(str(path), Exists, f"was to be kept, and {change}")
            used = {
                k: v
                for k, v in {**self.bindings, **n.open}.items()
                if k in runs.step.paths[name].param_names
            }
            outcomes.append(Outcome(name, used, evidence, change))
        unsearched = set()
        for name in runs.step.paths:
            if runs._settled(name):
                continue
            if not runs.owns(name):
                unsearched.add(name)
            elif left := self._unlisted(name):
                raise PathExistsError(
                    str(left[0]), Absent, f"is a file of {name} that the run did not"
                    f" name{f', as are {len(left) - 1} more' if left[1:] else ''}",
                )  # fmt: skip
        self._receipt = Receipt(self, tuple(outcomes), frozenset(unsearched))
        self._state = "sealed"


@dataclass(frozen=True, eq=False)
class Receipt:
    """What one run did, all of it checked at its exit. It is a record of that
    moment: what may have changed since is `History.since`'s to say.

    ``unsearched`` names the open and optional paths that could name another
    run's files. Of those, files the run did not name were not looked for."""

    run: Run
    outcomes: tuple[Outcome[Any], ...]
    unsearched: frozenset[str]

    @property
    def bindings(self) -> Mapping[str, Any]:
        return dict(self.run.bindings)

    def all[Q](self, port: PathExpr[Any, Any, Q]) -> tuple[Outcome[Q], ...]:
        """Every file the run named of ``port``, in the order it named them.
        Empty: the run named none, and found none unless it is `unsearched`."""
        name = self.run.runs._names(port)
        return tuple(o for o in self.outcomes if o.port == name)

    def __getitem__[Q](self, port: PathExpr[Any, Any, Q]) -> Confirmed[Q]:
        """The evidence of a path that names one file in every run."""
        name = self.run.runs._names(port)
        if not self.run.runs._settled(name):
            raise KeyError(f"{name} may name any number of files: see `all`")
        return self.all(port)[0].evidence

    def record(self, ledger: Ledger) -> None:
        """Record in ``ledger`` each file the run created, changed or removed,
        as made from the files it read."""
        runs = self.run.runs
        reads = [o.path for o in self.outcomes if "read" in runs._verbs[o.port]]
        for o in self.outcomes:
            if runs._verbs[o.port] & _CHANGES and o.change not in (
                "unchanged",
                "absent",
            ):
                ledger.record(
                    o.path,
                    reads,
                    operation=repr(runs.step),
                    bindings=o.bindings,
                    tags=tags(runs.step.paths[o.port]),
                )


# -- the runs of one process, in order -------------------------------------------


class UnsettledError(WendError):
    """What was asked needs a run that succeeded, and whose paths no later run
    may have changed."""


@dataclass(frozen=True)
class Doubt:
    """That ``by`` may have changed what a receipt says of its path ``port``:
    it declares a change to a path that may be one of them (``path``, its name
    in ``by``'s step), and was not over when the receipt was taken."""

    port: str
    by: Run
    path: str


@dataclass
class _Event:
    run: Run
    last: Run | None  # the run of its key before it
    sealing: int | None = None
    end: int | None = None


class History:
    """The runs entered in one process, in order.

    An observation says what was so at one time. Whether it still is depends on
    what ran since, which this knows of the runs entered with it, and of
    nothing else (a closed world). A run counts from its entry to its end, and
    changes what its step declares it may, whether it succeeded or not."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._clock = 0
        self._events: dict[int, _Event] = {}
        self._latest: dict[Any, Run] = {}

    def _tick(self) -> int:
        self._clock += 1
        return self._clock

    def _start(self, run: Run) -> None:
        at = _identity(run.runs, run.bindings)
        with self._lock:
            last = self._latest.get(at)
            if last is not None and self._events[id(last)].end is None:
                raise UnsettledError(f"{last!r} is not over: one run for each key")
            self._latest[at] = run
            self._events[id(run)] = _Event(run, last)

    def _withdraw(self, run: Run) -> None:
        """Forget a run that was refused at its entry: it changed nothing."""
        at = _identity(run.runs, run.bindings)
        with self._lock:
            last = self._events.pop(id(run)).last
            if last is None:
                del self._latest[at]
            else:
                self._latest[at] = last

    def _sealing(self, run: Run) -> None:
        with self._lock:
            self._events[id(run)].sealing = self._tick()

    def _stop(self, run: Run) -> None:
        with self._lock:
            self._events[id(run)].end = self._tick()

    def since(self, receipt: Receipt) -> tuple[Doubt, ...]:
        """The runs that may have changed the receipt's files since it was
        taken, or added to those under the names its run owns. Empty: under closed world, declared
        effects, lexical identity and builtin values, all it says still holds."""
        return self._since(receipt, receipt.run.runs.step.paths)

    def _since(self, receipt: Receipt, ports: Iterable[str]) -> tuple[Doubt, ...]:
        with self._lock:
            mine = self._events.get(id(receipt.run))
            events = list(self._events.values())
        if mine is None or mine.sealing is None:
            raise UnsettledError(f"{receipt.run!r} is not of this history")
        later = [
            e.run
            for e in events
            if e is not mine and (e.end is None or e.end > mine.sealing)
        ]
        return tuple(
            Doubt(p, y, q)
            for p in ports
            for y in later
            for q in y.runs._changers()
            if _doubtful(receipt, p, y, q)
        )

    def gather[Q](
        self,
        runs: Runs,
        port: PathExpr[Any, Any, Q],
        of: Iterable[Any],
    ) -> tuple[Outcome[Q], ...]:
        """Every file of ``port`` that the runs ``of`` made: what a later step
        may take as the whole of it. ``of`` gives each run's bindings, as to
        `Runs.enter`: which runs make up the whole is the caller's to say.

        Raises `UnsettledError` if one of them was not entered, is not over or
        did not succeed the last time, or if a run since may have changed its
        files."""
        name = runs._names(port)
        out: list[Outcome[Q]] = []
        wrong: list[str] = []
        seen = set()
        for mapping in of:
            env = runs._env(mapping, {})
            at = _identity(runs, env)
            if at in seen:
                continue
            seen.add(at)
            run = self._latest.get(at)
            if run is None:
                key = ", ".join(f"{k}={env[k]!r}" for k in sorted(runs.key))
                wrong.append(f"<Run {key}: not entered>")
            elif run._receipt is None:
                wrong.append(repr(run))
            elif doubts := self._since(run._receipt, [name]):
                wrong.append(f"{run!r}, whose {name} {doubts[0].by!r} may have changed")
            else:
                out.extend(run._receipt.all(port))
        if wrong:
            more = f", and {len(wrong) - 3} more" if wrong[3:] else ""
            raise UnsettledError(f"{name} is not whole: {', '.join(wrong[:3])}{more}")
        return tuple(out)


def _identity(runs: Runs, env: Mapping[str, Any]) -> Any:
    """What names a run: 1, 1.0, True and "1" are one key, as for `Differ`."""

    def text(v: Any) -> str:
        whole = isinstance(v, (int, float)) and v == v // 1
        return str(int(v)) if whole else str(v)

    return runs, tuple(text(env[n]) for n in sorted(env))


def _alike(v: Any, w: Any) -> bool:
    return type(v) is type(w) and v == w and repr(v) == repr(w)


def _doubtful(x: Receipt, p: str, y: Run, q: str) -> bool:
    """Whether path ``q`` of ``y`` may touch what ``x`` says of its path ``p``: of
    every file under a name the run owns, there or not, and otherwise only of
    the files it named."""
    if not _may_touch(x.run, p, y, q):
        return False
    if p not in x.unsearched:
        return True
    b = y._bound.paths[q]
    return any(
        not _never(relate(P(str(o.path)), b, shared=False, builtin_values=True))
        for o in x.outcomes
        if o.port == p
    )


def _may_touch(x: Run, p: str, y: Run, q: str) -> bool:
    """Whether path ``p`` of ``x`` may be, hold or lie in path ``q`` of ``y``.
    Asked of every pair of runs alike in the same names first: that answer
    serves the next pair too."""
    both = x.bindings.keys() & y.bindings.keys()
    same = frozenset(n for n in both if _alike(x.bindings[n], y.bindings[n]))
    apart = frozenset(
        n
        for n in both - same
        if x.bindings[n] != y.bindings[n] and str(x.bindings[n]) != str(y.bindings[n])
    )
    at = (p, y.runs, q, same, apart)
    known = x.runs._apart
    if at not in known:
        a, b = x.runs.step.paths[p], y.runs.step.paths[q]
        known[at] = _never(relate_runs(a, b, Same(*same), *(Differ(n) for n in apart)))
    if known[at]:
        return False
    a, b = x._bound.paths[p], y._bound.paths[q]
    return not _never(relate(a, b, shared=False, builtin_values=True))


def _never(r: Any) -> bool:
    return r.same == r.inside == r.contains == "never"

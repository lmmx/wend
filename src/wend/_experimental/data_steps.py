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
- *receipt*: `Run.receipt`, which exists only once the whole run succeeded, and
  never changes. It holds the evidence of every file the run named, all of it
  taken at the exit, and how each came to be there: `Produced` by the run,
  `Retained` because the run said `keep`, `Unverified` where that is not known,
  or `Observed`, for a path that is not an output;
- *standing*: `History` orders the runs of one process, and says of a receipt
  which runs may have changed its paths since (`History.since`), and of many
  that together they are a `Whole` (`History.gather`).

One run::

    history = History()
    with split.enter(source, history=history) as run:
        for (y, m), rows in by_month(run[raw]):
            write(rows, run.at(trips, year=y, month=m))
    run.receipt.all(trips)  # how each file ended

Leaving the block without an exception checks that:

- every file named is as its port ensures;
- no file the run makes is left as it was found, unless the run said `keep`,
  and nothing it only reads changed since the run named it;
- nothing else is on disk under the names the run owns, or in a family of files
  that it reads. A family declared ``partial`` is not looked through, and no
  receipt of such a run says or helps to say that anything is whole.

A directory that cannot be read is not an empty one: the run is refused. If a
check fails, or the body raises, the run is aborted: it has no receipt, and
everything its step declares it may change counts as changed.
"""

from __future__ import annotations

import errno
import os
import threading
import time
from collections.abc import Generator, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal, cast

from .._expr import P, PathExpr, _make_env
from .._kinds import Checked, Confirmed
from .._relate import relate
from .._runs import Constraint, Differ, Same, relate_runs
from ..conditions import Absent, Exists, Listable, Step
from ..errors import (
    ConditionError,
    IndeterminateError,
    MissingBindingError,
    MissingPathError,
    NotInvertibleError,
    PathExistsError,
    WendError,
    _check_option_keywords,
)
from ..fs import FsspecFS, LocalFS
from ..lineage import Ledger, tags
from .runs import Crossing, _crossings


__all__ = [
    "Crossings",
    "Doubt",
    "History",
    "Observed",
    "Outcome",
    "Produced",
    "Receipt",
    "Retained",
    "Run",
    "Runs",
    "Settled",
    "Standing",
    "UnsettledError",
    "Unverified",
    "Whole",
]

_CHANGES = frozenset({"create", "write", "delete"})
STATIC = frozenset({"builtin values", "declared effects", "lexical identity"})
"""What every `Crossings` rests on: values bound are of builtin types; a run
does to its paths what its step declares; two spellings are two files."""
CLOSED = STATIC | {"closed world", "effects end with the run"}
"""What a receipt's account of who made a file, and all standing, rests on too:
only the runs of the history change the files, and none does once it is over."""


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
    file or none. A run says which with `Run.at`.

    A run that reads such a family of files has to name every one there is. One
    that takes a sample or a selection says so here: ``partial`` has the names
    of the families it may leave files of."""

    def __init__(
        self,
        step: Step,
        *,
        key: Iterable[str],
        open: Iterable[str] = (),
        optional: Iterable[str] = (),
        partial: Iterable[str] = (),
    ) -> None:
        self.step = step
        self.key, self.open = frozenset(key), frozenset(open)
        self.optional, self.partial = frozenset(optional), frozenset(partial)
        for what, names, known in (
            ("key", self.key, step.param_names),
            ("open", self.open, step.param_names),
            ("optional", self.optional, step.paths.keys()),
            ("partial", self.partial, step.paths.keys()),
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
        for name in self.partial:
            if self._settled(name) or self._verbs[name] & {"create", "write"}:
                raise ValueError(f"partial: {name} is not a family that a run reads")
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

    def _changers(self, how: frozenset[str] = _CHANGES) -> list[str]:
        """The paths a run may change in one of the ways ``how``: as in
        `EffectGraph`, one that declares nothing at all has an unknown effect."""
        return [
            k
            for k, verbs in self._verbs.items()
            if verbs & how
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
            run._enter()
        except BaseException:
            run._state = "aborted"
            run._history._withdraw(run)
            raise
        run._history._begin(run)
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

type Change = Literal["created", "changed", "removed", "unchanged", "absent", "unknown"]

# A kernel stamps files with a clock that may lag ours by one of its ticks, 1 to
# 10 ms, and some filesystems keep whole seconds, or every other one.
_TICK_NS, _COARSE_NS = 20_000_000, 2_000_000_000


# What one lookup of a path saw: its device, inode, size and times, () where
# something may be there and no more can be seen of it, or None if nothing is. Of
# a store's object, whatever the store says of these.
_SAID = (
    "size", "ETag", "etag", "generation", "version_id", "VersionId", "created",
    "LastModified", "last_modified", "modified", "mtime",
)  # fmt: skip
type _Look = tuple[Any, ...] | None

_GONE = (errno.ENOENT, errno.ENOTDIR)


def _look(path: Path, fs: Any) -> _Look:
    if fs is None or isinstance(fs, LocalFS):
        try:
            s = os.stat(path)
        except OSError as e:
            return None if e.errno in _GONE and not os.path.islink(path) else ()
        return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns
    if isinstance(fs, FsspecFS):
        fs.fs.invalidate_cache()  # a listing kept from before is not one of now
        try:
            said = fs.fs.info(fs._path(str(path)))
        except FileNotFoundError, NotADirectoryError:
            return None
        except OSError:
            return ()
        return ("store", *(str(said.get(k)) for k in _SAID))
    try:
        P(str(path)).requires(Exists).check(fs=fs)
    except MissingPathError:
        return None
    except ConditionError:
        pass
    return ()


def _change(before: _Look, after: _Look, since: int) -> Change:
    """How a path went from one lookup to another. ``since`` (ns) is when the
    first was made or, for a file that was only named later, when the run
    started. A time shows that a file was left alone, if it is old enough. That
    it is recent shows nothing: only a difference is a change."""
    if before is None:
        return "absent" if after is None else "created"
    if after is None:
        return "removed"
    if not before or not after or os.name != "posix":
        return "unknown"
    if before[0] == "store":  # one that says the same may have been written again
        return "unknown" if before == after else "changed"
    if before[:4] != after[:4]:
        return "changed"
    if before[4] != after[4]:  # its mode or links, or a rewrite with its time put back
        return "unknown"
    whole = all(t % 1_000_000_000 == 0 for t in after[3:])
    tick = _COARSE_NS if whole else _TICK_NS
    return "unknown" if after[4] >= since - tick else "unchanged"


@dataclass(frozen=True)
class _Ended[Q]:
    """How one file of a run ended.

    ``evidence`` is that its port's `ensures` held at the exit. ``change``
    says how the path differs from what the run found, whoever changed it."""

    port: str
    bindings: Mapping[str, Any]
    evidence: Confirmed[Q]
    change: Change

    @property
    def path(self) -> Path:
        return self.evidence.path


@dataclass(frozen=True)
class Produced[Q](_Ended[Q]):
    """An output that was not there at the entry, or was another file or other
    contents, and that no other run of the history could have written meanwhile:
    under the receipt's assumptions, this run made it. Not that it is right."""


@dataclass(frozen=True)
class Retained[Q](_Ended[Q]):
    """An output that the run said it keeps, and that did not change. That it is
    up to date is what the run declared, and nothing here has checked it."""


@dataclass(frozen=True)
class Unverified[Q](_Ended[Q]):
    """An output that is there, of which it is not known whether this run made
    it or left it alone; or an input that another run may have written while this
    one read it, where nothing shows that it did not. ``why`` says which."""

    why: str


@dataclass(frozen=True)
class Observed[Q](_Ended[Q]):
    """A path that is not an output: one read, deleted, or written in place."""


type Settled[Q] = Produced[Q] | Retained[Q] | Observed[Q]
type Outcome[Q] = Settled[Q] | Unverified[Q]


@dataclass
class _Named:
    port: str
    open: dict[str, Any]
    checked: Checked
    before: _Look
    since: int
    keep: bool = False


class Run:
    """One run, between its entry and its exit. Made by `Runs.enter`."""

    def __init__(
        self, runs: Runs, bindings: dict[str, Any], fs: Any, history: History
    ) -> None:
        self.runs, self.fs = runs, fs
        self.bindings: Mapping[str, Any] = MappingProxyType(bindings)
        self._history = history
        self._started = time.time_ns()
        self._bound = runs.step.bind(bindings)
        self._files: dict[tuple[str, Path], _Named] = {}
        # What the entry found of each path that is looked through.
        self._found: dict[str, tuple[int, dict[Path, _Look]]] = {}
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
        if self._receipt is None or self._state != "sealed":
            raise UnsettledError(f"{self!r} has no receipt")
        return self._receipt

    def _body(self) -> None:
        if self._state != "open":
            raise UnsettledError(f"{self!r} is over")

    def _enter(self) -> None:
        runs = self.runs
        for name in runs.step.paths:
            if runs._settled(name):
                self._name(name, {})
            elif name not in runs.partial and (
                runs.owns(name) or self._only_read(name)
            ):
                since = time.time_ns()
                found = self._search(name)
                if found is not None:
                    looks = {path: _look(path, self.fs) for path in found}
                    self._found[name] = since, looks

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
        once, before or after it writes it. A file it makes must not be left as
        the run found it; see `keep`."""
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
        if name in self._found and not self._only_read(name):
            since, looks = self._found[name]
            before = looks.get(path)
            if before is not None and self._makes(name):
                # Gone by now, it is made anew if it is there at the exit.
                before = before if _look(path, self.fs) is not None else None
        else:
            since, before = self._started, _look(path, self.fs)
        checked = e.checked(open, fs=self.fs)
        self._files[name, path] = _Named(name, open, checked, before, since)
        return checked

    def keep(
        self, port: PathExpr[Any, Any, Any], mapping: Any = None, /, **open: Any
    ) -> None:
        """Say that a file the run makes is left as it was found, being up to
        date: the exit then requires that it did not change. An open or
        optional one that the run has not named is named. This says what the run
        means to do. That the file is up to date, nothing checks."""
        self._body()
        name = self.runs._names(port)
        if not self._makes(name):
            raise ValueError(f"{name} is not a file that the run makes")
        env = _make_env(mapping, open)
        at = name, Path(self._bound.paths[name].render(env))
        if at not in self._files:
            self._name(name, env)
        self._files[at].keep = True

    def _makes(self, name: str) -> bool:
        declares = self.runs.step.paths[name].declares
        return "create" in self.runs._verbs[name] and "exists" in declares.ensures

    def unlisted(self, port: PathExpr[Any, Any, Any]) -> list[Path]:
        """What is on disk under the names this run owns of ``port``, or in the
        family it reads, and the run has not named: left by an earlier attempt,
        written past it, or not yet read. The exit refuses these, so a body that
        knows them to be stale deletes them.

        Raises ValueError where the exit does not look for them: another run's
        file could be among them, or the family is ``partial``."""
        name = self.runs._names(port)
        if name not in self._found and not self.runs._settled(name):
            raise ValueError(
                f"{name}: {port.pattern!r} may name a file of a run with another"
                " key, or one that this run may leave"
            )
        return self._unlisted(name)

    def _unlisted(self, name: str) -> list[Path]:
        mine = {path for port, path in self._files if port == name}
        return sorted((self._search(name) or set()) - mine)

    def _search(self, name: str) -> set[Path] | None:
        """Every path there is of ``name``, or None if that cannot be told: its
        text does not read back, or the filesystem is one that does not say when
        a directory could not be read. Where it does, that is raised."""
        e = self._bound.paths[name]
        if not e.param_names:
            path = Path(e.render())
            return {path} if _look(path, self.fs) is not None else set()
        fs = _strict(self.fs)
        if fs is None:
            return None
        two: list[Any] = []
        try:
            # A path with two readings is there all the same.
            matches = e.glob(fs=fs, follow_symlinks=True, ambiguous=two.append)
            return {Path(m.path) for m in matches} | {Path(x.path) for x in two}
        except NotInvertibleError:
            return None

    def _only_read(self, name: str) -> bool:
        """Whether the run changes nothing at, above or below ``name``, by what
        its step declares: it reads or lists it, or needs it there."""
        return not any(_may_touch(self, name, self, q) for q in self.runs._changers())

    def _seal(self) -> None:
        self._history._sealing(self)
        runs, ends = self.runs, []
        for (name, path), n in self._files.items():
            evidence = self._bound.paths[name].confirmed(n.open, fs=self.fs)
            after = _look(path, self.fs)
            change = _change(n.before, after, n.since)
            if n.before != after and self._only_read(name):
                raise ConditionError(
                    str(path), Exists, f"was read, and {change} meanwhile"
                )
            ends.append((n, path, evidence, self._how(n, path, after, change), change))
        unsearched = set()
        for name in runs.step.paths:
            if runs._settled(name):
                continue
            if name not in self._found:
                unsearched.add(name)
                continue
            if left := self._unlisted(name):
                raise PathExistsError(
                    str(left[0]), Absent, f"is a file of {name} that the run did not"
                    f" name{f', as are {len(left) - 1} more' if left[1:] else ''}",
                )  # fmt: skip
            named = {path for port, path in self._files if port == name}
            if self._only_read(name) and (gone := self._found[name][1].keys() - named):
                raise MissingPathError(
                    str(min(gone)), Exists, f"was a file of {name} at the entry,"
                    " and is gone without the run having named it",
                )  # fmt: skip
        # Asked last, so that no run which began meanwhile is missed.
        others = [
            (y, q) for y in self._history._during(self) for q in y.runs._changers()
        ]
        outcomes: list[Outcome[Any]] = []
        for n, path, evidence, how, change in ends:
            params = runs.step.paths[n.port].param_names
            used = {k: v for k, v in {**self.bindings, **n.open}.items() if k in params}
            it = n.port, MappingProxyType(used), evidence, change
            read = how is Observed and change == "unknown" and self._only_read(n.port)
            if (how is Produced or read) and (
                by := next(
                    (y for y, q in others
                     if _may_touch(self, n.port, y, q) and _reaches(y, q, path)),
                    None,
                )
            ):  # fmt: skip
                outcomes.append(Unverified(*it, f"{by!r} may have written it"))
            elif isinstance(how, str):
                outcomes.append(Unverified(*it, how))
            else:
                outcomes.append(how(*it))
        self._receipt = Receipt(self, tuple(outcomes), frozenset(unsearched))
        self._state = "sealed"

    def _how(
        self, n: _Named, path: Path, after: _Look, change: Change
    ) -> type[Produced | Retained | Observed] | str:
        """How a file came to be there, or why that is not known."""
        if not self._makes(n.port):
            return Observed
        if change != "created" and os.path.isdir(path) and n.before and after:
            # What is put in a directory changes it, and does not make it.
            change = "unchanged" if n.before[:2] == after[:2] else "changed"
            if change == "unchanged" and not n.keep:
                return "the directory was there"
        if n.keep:
            if change == "unknown":
                return "it was to be kept, and nothing shows that it was"
            if change != "unchanged":
                raise ConditionError(str(path), Exists, f"was to be kept, and {change}")
            return Retained
        if change == "unknown":
            return "it was there, and nothing shows that it was written"
        if change == "unchanged":
            raise ConditionError(
                str(path), Exists, "has not changed since the run started: write it,"
                " or say that the run keeps it",
            )  # fmt: skip
        return Produced


class _LocalStrict(LocalFS):
    """The local disk, where what cannot be read is an error and not nothing."""

    __slots__ = ()

    def scandir(self, path: str) -> list[os.DirEntry[str]]:
        try:
            with os.scandir(path) as it:
                entries = sorted(it, key=lambda entry: entry.name)
            for entry in entries:
                if entry.is_symlink():
                    self.kind(entry.path)
        except OSError as e:
            if e.errno in _GONE:
                return []
            raise _unread(path) from e
        return entries

    def kind(self, path: str, *, follow_symlinks: bool = True) -> Any:
        try:
            os.stat(path, follow_symlinks=follow_symlinks)
        except OSError as e:
            if e.errno in (*_GONE, errno.ELOOP):
                return None
            raise _unread(path) from e
        return super().kind(path, follow_symlinks=follow_symlinks)

    def subtree(self, path: str) -> LocalFS:
        return self


class _StoreStrict(FsspecFS):
    """A store listed one directory at a time: `find` leaves out what it could
    not list."""

    __slots__ = ()

    def scandir(self, path: str) -> Any:
        try:
            self.fs.ls(self._path(path), detail=False)
        except FileNotFoundError, NotADirectoryError:
            return []
        except OSError as e:
            raise _unread(path) from e
        return super().scandir(path)

    def kind(self, path: str, *, follow_symlinks: bool = True) -> Any:
        try:
            self.fs.info(self._path(path))
        except FileNotFoundError, NotADirectoryError:
            return None
        except OSError as e:
            raise _unread(path) from e
        return super().kind(path, follow_symlinks=follow_symlinks)


def _unread(path: str) -> IndeterminateError:
    return IndeterminateError(
        path, Listable, "could not be read, so what is there is not known"
    )


def _strict(fs: Any) -> Any:
    if fs is None or type(fs) is LocalFS:
        return _LocalStrict()
    if type(fs) is FsspecFS:
        fs.fs.invalidate_cache()
        return _StoreStrict(fs.fs, listing="tree")
    return None


@dataclass(frozen=True, eq=False)
class Receipt:
    """What one run did, all of it checked at its exit. It is a record of that
    moment and never changes: what may have changed since is `History.since`'s
    to say, and looking at the files again says nothing of who made them.

    ``unsearched`` names the open and optional paths of which there may be files
    that the run did not name: those that could name another run's files, and
    those declared ``partial``."""

    run: Run
    outcomes: tuple[Outcome[Any], ...]
    unsearched: frozenset[str]
    assumptions: frozenset[str] = CLOSED

    @property
    def bindings(self) -> Mapping[str, Any]:
        return self.run.bindings

    def named[Q](self, port: PathExpr[Any, Any, Q]) -> tuple[Outcome[Q], ...]:
        """The files the run named of ``port``, in the order it named them. There
        may have been others."""
        name = self.run.runs._names(port)
        return tuple(o for o in self.outcomes if o.port == name)

    def all[Q](self, port: PathExpr[Any, Any, Q]) -> tuple[Outcome[Q], ...]:
        """Every file there was of ``port`` at the exit: empty if there was none.
        Raises `UnsettledError` if the run did not look for others."""
        if (name := self.run.runs._names(port)) in self.unsearched:
            raise UnsettledError(
                f"{self.run!r} did not look for others of {name}: see `named`"
            )
        return self.named(port)

    def __getitem__[Q](self, port: PathExpr[Any, Any, Q]) -> Confirmed[Q]:
        """The evidence of a path that names one file in every run."""
        name = self.run.runs._names(port)
        if not self.run.runs._settled(name):
            raise KeyError(f"{name} may name any number of files: see `all`")
        return self.named(port)[0].evidence

    def record(self, ledger: Ledger) -> None:
        """Record in ``ledger`` each file the run produced, or was seen to write
        in place or remove, as made from the files it read. One that is kept or
        unverified is not recorded."""
        runs = self.run.runs
        reads = [o.path for o in self.outcomes if "read" in runs._verbs[o.port]]
        for o in self.outcomes:
            if isinstance(o, Produced) or (
                isinstance(o, Observed)
                and runs._verbs[o.port] & _CHANGES
                and o.change in ("created", "changed", "removed")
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


@dataclass(frozen=True)
class Standing:
    """What the history says of a receipt at the time it was asked. The receipt
    itself is a record, and stays as it is.

    Without a doubt, all the receipt says is still so, under ``assumptions``.
    One doubt is enough to end that for good: only another run that succeeds
    can say it again, in a receipt of its own."""

    receipt: Receipt
    doubts: tuple[Doubt, ...]
    assumptions: frozenset[str] = CLOSED

    @property
    def stands(self) -> bool:
        return not self.doubts

    def __bool__(self) -> bool:
        raise TypeError("ask a Standing for its `stands` or its `doubts`")


@dataclass(frozen=True)
class Whole[Q]:
    """Every file of one path that a set of runs made, at the time it was asked
    for: each run given succeeded, looked through its whole family, vouches for
    each file, and still stood. Only `History.gather` gives one.

    That the runs given are all there are is the caller's to say."""

    outcomes: tuple[Settled[Q], ...]
    receipts: tuple[Receipt, ...]
    assumptions: frozenset[str] = CLOSED

    def __iter__(self) -> Iterator[Settled[Q]]:
        return iter(self.outcomes)

    def __len__(self) -> int:
        return len(self.outcomes)


@dataclass
class _Event:
    run: Run
    last: Run | None  # the run of its key before it
    entered: int
    began: int | None = None  # its entry passed, and its body may change files
    sealing: int | None = None
    end: int | None = None


class History:
    """The runs entered in one process, in order.

    An observation says what was so at one time. Whether it still is depends on
    what ran since, which this knows of the runs entered with it, and of
    nothing else (a closed world). A run counts from its entry to its end, and
    changes what its step declares it may, whether it succeeded or not. One that
    was refused at its entry changed nothing."""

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
            self._events[id(run)] = _Event(run, last, self._tick())

    def _withdraw(self, run: Run) -> None:
        """Forget a run that was refused at its entry: it changed nothing."""
        at = _identity(run.runs, run.bindings)
        with self._lock:
            last = self._events.pop(id(run)).last
            if last is None:
                del self._latest[at]
            else:
                self._latest[at] = last

    def _begin(self, run: Run) -> None:
        with self._lock:
            self._events[id(run)].began = self._tick()

    def _during(self, run: Run) -> list[Run]:
        """The other runs that were open at some time since ``run`` was entered,
        which is before it first looked at anything."""
        with self._lock:
            entered = self._events[id(run)].entered
            return [
                e.run
                for e in self._events.values()
                if e.run is not run
                and e.began is not None
                and (e.end is None or e.end > entered)
            ]

    def _sealing(self, run: Run) -> None:
        with self._lock:
            self._events[id(run)].sealing = self._tick()

    def _stop(self, run: Run) -> None:
        with self._lock:
            self._events[id(run)].end = self._tick()

    def since(self, receipt: Receipt) -> Standing:
        """Whether what the receipt says is still so: the runs that may have
        changed its files since it was taken, or added to a family that it
        speaks for."""
        paths = receipt.run.runs.step.paths
        return Standing(receipt, self._since(receipt, dict.fromkeys(paths, _CHANGES)))

    def _since(
        self, receipt: Receipt, ports: Mapping[str, frozenset[str]]
    ) -> tuple[Doubt, ...]:
        """The doubts about ``ports``, each for the changes given with it."""
        with self._lock:
            mine = self._events.get(id(receipt.run))
            events = list(self._events.values())
        if mine is None or mine.sealing is None:
            raise UnsettledError(f"{receipt.run!r} is not of this history")
        if receipt.run._receipt is not receipt:
            raise UnsettledError(f"not the receipt that {receipt.run!r} was given")
        later = [
            e.run
            for e in events
            if e is not mine
            and e.began is not None
            and (e.end is None or e.end > mine.sealing)
        ]
        return tuple(
            Doubt(p, y, q)
            for p, verbs in ports.items()
            for y in later
            for q in y.runs._changers(verbs)
            if _doubtful(receipt, p, y, q)
        )

    def gather[Q](
        self,
        runs: Runs,
        port: PathExpr[Any, Any, Q],
        of: Iterable[Any],
    ) -> Whole[Q]:
        """Every file of ``port`` that the runs ``of`` made: what a later step
        may take as the whole of it. ``of`` gives each run's bindings, as to
        `Runs.enter`: which runs make up the whole is the caller's to say.

        Raises `UnsettledError` if of one of them, the last time it ran,

        - it was not entered, is not over or did not succeed;
        - it may have left out files of a family that it read, or of ``port``
          (`Receipt.unsearched`);
        - a file of ``port``, or one that it read, is `Unverified`;
        - a run since may have changed its files of ``port``, or written what it
          read. (That an input was deleted since takes nothing from an output.)"""
        name = runs._names(port)
        inputs = {
            k: frozenset({"create", "write"})
            for k, e in runs.step.paths.items()
            if e.declares.requires & {"exists", "read", "list"}
        }
        ports = inputs | {name: _CHANGES}
        out: list[Settled[Q]] = []
        receipts: list[Receipt] = []
        wrong: list[str] = []
        seen = set()
        for mapping in of:
            env = runs._env(mapping, {})
            at = _identity(runs, env)
            if at in seen:
                continue
            seen.add(at)
            with self._lock:
                run = self._latest.get(at)
            if run is None:
                key = ", ".join(f"{k}={env[k]!r}" for k in sorted(runs.key))
                wrong.append(f"<Run {key}: not entered>")
                continue
            receipt = run._receipt
            if receipt is None or run._state != "sealed":
                wrong.append(repr(run))
            elif missed := receipt.unsearched & ports.keys():
                wrong.append(f"{run!r}, which may have left files of {sorted(missed)}")
            elif doubts := self._since(receipt, ports):
                d = doubts[0]
                wrong.append(f"{run!r}, whose {d.port} {d.by!r} may have changed")
            else:
                receipts.append(receipt)
                for o in receipt.outcomes:
                    if o.port not in ports:
                        continue
                    if isinstance(o, Unverified):
                        wrong.append(f"{run!r}, whose {o.path} is unverified: {o.why}")
                    elif o.port == name:
                        out.append(cast("Settled[Q]", o))
        if wrong:
            more = f", and {len(wrong) - 3} more" if wrong[3:] else ""
            raise UnsettledError(f"{name} is not whole: {', '.join(wrong[:3])}{more}")
        return Whole(tuple(out), tuple(receipts))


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
    return any(_reaches(y, q, o.path) for o in x.outcomes if o.port == p)


def _reaches(y: Run, q: str, path: Path) -> bool:
    """Whether path ``q`` of ``y`` may be, hold or lie in ``path``."""
    b = y._bound.paths[q]
    return not _never(relate(P(str(path)), b, shared=False, builtin_values=True))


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

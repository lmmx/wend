"""Runs of a step whose files only its data decides, and what may be relied on later
(docs/SEMANTICS.md §16).

A `wend.Step` checks files that are named before it starts. A job that splits a file by
month learns from the rows which months there are, so nothing can name its outputs in
advance: not to check them, not to notice one left behind by last week's run, and not to
tell a later job that these are all of them. `Runs` declares such a job, and an entered
`Run` names each file as it finds it::

    split = Runs(Step(src=raw, out=trips), key=["file"], open=["year", "month"])
    history = History()
    with split.enter(lake=lake, file="2024-02", history=history) as run:
        for (year, month), rows in by_month(run[raw].path):
            write(rows, run.at(trips, year=year, month=month).path)

    run.receipt.all(trips)                      # every file, and how it came to be there
    history.gather(split, trips, of=sources)    # those of several runs, or an error

Four kinds of statement are kept apart, each in a type of its own:

- a `Receipt` is a record of one run that succeeded, and never changes;
- each file in it is `Produced`, `Retained`, `Observed` or `Unverified`;
- a `Standing` says whether a later run may have undone what a receipt records;
- a `Whole` has every file of a set of runs, none of them unverified or in doubt.

They hold under assumptions that the disk cannot settle, which each of them names in
``assumptions``. The main one is that only the runs of the history write to these paths.

A `History` lives in memory. `History.open` keeps it in a file, for the process that runs
after this one stops or crashes. Both are for the local disk of a POSIX system.
"""

from __future__ import annotations

import errno
import hashlib
import json
import math
import os
import tempfile
import threading
import time
import warnings
from collections.abc import Callable, Generator, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from functools import cached_property
from pathlib import Path, PurePath
from types import MappingProxyType, NoneType
from typing import Any, BinaryIO, Literal, NoReturn, Self, cast
from uuid import UUID

from ._expr import Field, HeadParam, P, PathExpr, Root, _make_env, _Rel
from ._kinds import Checked, Confirmed
from ._near import Near, Start, starts
from ._params import Param, _types
from ._relate import Memo, _family, relate
from ._runs import Differ, Same, relate_runs
from ._spec import parse_spec
from .conditions import Absent, Exists, Listable, Step
from .errors import (
    ConditionError,
    IndeterminateError,
    MissingBindingError,
    MissingPathError,
    NotInvertibleError,
    PathExistsError,
    WendError,
    WendWarning,
    _check_option_keywords,
)
from .fs import LocalFS


__all__ = [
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

_READ_BACK = (str, int, float, NoneType, Decimal, UUID, PurePath, Enum)
"""The types whose values `PathExpr.match` makes from a path's text."""
_CHANGES = frozenset({"create", "write", "delete"})
_PUTS = frozenset({"create", "write"})
_CLOSED = frozenset(
    {
        "builtin values",
        "closed world",
        "declared effects",
        "effects end with the run",
        "lexical identity",
    }
)
"""What any statement about later runs rests on: the values bound are of builtin types;
only the runs of the history change these files; each changes what its step declares; none
does once it is over; and two spellings are two files."""
_SEEN = _CLOSED | {"clock within a tick", "times not set by hand"}
"""What a receipt rests on besides: the filesystem's clock is not behind this machine's by
more than a tick, and no file's times were set, so that no `touch` passes for a write."""
_KEPT = _SEEN | {"no accepted write was lost"}
"""And one read back from a file: the machine did not lose power with writes in memory."""


# -- the declaration -----------------------------------------------------------


class Runs:
    """How the runs of ``step`` differ, and which of its files each finds for itself.

    - ``key`` names the parameters that tell one run from another;
    - ``open`` those that a run finds in its data, a value for each file;
    - any other is *shared*: given on entering, but no reason for two runs to differ.

    A path with an open parameter names any number of files in one run, none included. A
    path named in ``optional`` (by its name in the step) has one file or none. A run says
    which there are with `Run.at`.

    A run that reads a family of files, or deletes one, must name every file that is
    there. ``partial`` lists the families it may leave files of: a sample, a selection, or
    a clearing up of what was used and no more. What was made from a part is not gathered
    as a whole, with one exception: a run that rests on a `Whole` and takes every file of
    it has read all there was to read (`Runs.enter`).

    Every output must distinguish keys. List deliberately shared outputs by port
    name in ``shared_outputs``. Their named files are recorded, but they cannot
    establish completeness.

    Two declarations that say the same are equal, and their runs are the same runs."""

    def __init__(
        self,
        step: Step,
        *,
        key: Iterable[str],
        open: Iterable[str] = (),
        optional: Iterable[str] = (),
        partial: Iterable[str] = (),
        shared_outputs: Iterable[str] = (),
    ) -> None:
        self.step = step
        self.key, self.open = frozenset(key), frozenset(open)
        self.optional, self.partial = frozenset(optional), frozenset(partial)
        self.shared_outputs = frozenset(shared_outputs)
        for what, names, known in (
            ("shared_outputs", self.shared_outputs, step.paths.keys()),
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
        for name, e in step.paths.items():
            if not self._verbs[name] and "exists" not in e.declares.requires:
                raise ValueError(
                    f"{name} does not say what a run does there: declare that it"
                    " is read, made, written or deleted, or at least there"
                )
        for name in self.partial:
            if self._settled(name) or self._outputs(name):
                raise ValueError(
                    f"partial: {name} is not a family that a run reads or deletes"
                )
        for name, e in step.paths.items():
            if name not in self.partial and (field := _unreadable(e, self.open)):
                raise ValueError(
                    f"{name}: no value is read back from what {field.pattern} writes, so"
                    " a run could not find the files that it did not name. Leave out the"
                    " type or the format, or give one that reads back, as int"
                )
        self._roots = frozenset(
            e.head.param.name
            for e in step.paths.values()
            if isinstance(e.head, HeadParam)
        )
        self._declared = ""
        self._owned: dict[str, bool] = {}
        self._apart: dict[Any, bool] = {}
        for name, e in step.paths.items():
            if (
                isinstance(e.head, HeadParam)
                and e.head.param.name in self.key
                and not self._owns(name)
            ):
                root = e.head.param.name
                warnings.warn(
                    f"{root!r} is a key and the root of {name}: one root may lie in"
                    f" another, so no run can tell its own files of {name} from another"
                    f" run's. Leave {root!r} out of the key",
                    WendWarning,
                    stacklevel=2,
                )

            if name in self.shared_outputs:
                if not self._outputs(name) or self._owns(name):
                    raise ValueError(
                        f"shared_outputs: {name} is not an ambiguous output"
                    )
            elif self._outputs(name) and not self._owns(name):
                raise ValueError(
                    f"{name}: {e.pattern!r} may name a file of another key. Include"
                    f" the key in its name or declare shared_outputs=[{name!r}]"
                )

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Runs) and self._text() == other._text()

    def __hash__(self) -> int:
        return hash(self._text())

    def __repr__(self) -> str:
        return f"Runs({self.step}, key={sorted(self.key)}, open={sorted(self.open)})"

    def owns(self, port: PathExpr[Any, Any, Any]) -> bool:
        """Whether the files a run names of ``port`` are never those of a run with
        another key. Only then can a run look for files it did not name, and refuse them
        as left over: elsewhere they may be another run's."""
        return self._owns(self._names(port))

    def _owns(self, name: str) -> bool:
        if name not in self._owned:
            e = _one_root(self.step.paths[name])
            # A different port of the other run can own this name too.
            others = self._changers(_PUTS) if self._outputs(name) else [name]
            self._owned[name] = not self.key or all(
                relate_runs(
                    e,
                    _one_root(self.step.paths[q]),
                    Same(*self.shared),
                    Differ(*self.key),
                ).same
                == "never"
                for q in others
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

    def _outputs(self, name: str) -> bool:
        """Whether a run may put or write a file at ``name``."""
        return bool(self._verbs[name] & _PUTS)

    def _makes(self, name: str) -> bool:
        """Whether a run says that it does, every time."""
        ensures = self.step.paths[name].declares.ensures
        return "create" in self._verbs[name] and "exists" in ensures

    def _inputs(self) -> frozenset[str]:
        """The paths whose files the outputs are made from: those a run reads or lists,
        or needs there and does not write. One that it only adds to, as a manifest, is
        no input of its other outputs."""
        return frozenset(
            k
            for k, e in self.step.paths.items()
            if e.declares.requires & {"read", "list"}
            or ("exists" in e.declares.requires and not self._outputs(k))
        )

    def _settled(self, name: str) -> bool:
        """Whether a run names exactly one file of ``name``, known at entry."""
        return name not in self.optional and not (
            self.step.paths[name].param_names & self.open
        )

    def _changers(self, how: frozenset[str] = _CHANGES) -> list[str]:
        """The paths a run may change in one of the ways ``how``."""
        return [k for k, verbs in self._verbs.items() if verbs & how]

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

    def _text(self) -> str:
        """The declaration: what equality and a log know it by."""
        if self._declared:
            return self._declared
        self._declared = json.dumps(
            {
                "paths": {
                    name: [
                        e.pattern,
                        sorted(repr(p) for p in e.params.values()),
                        *(sorted(map(repr, phase)) for phase in _phases(e)),
                    ]
                    for name, e in self.step.paths.items()
                },
                **{
                    what: sorted(getattr(self, what))
                    for what in ("key", "open", "optional", "partial", "shared_outputs")
                },
            },
            sort_keys=True,
        )
        return self._declared

    @contextmanager
    def enter(
        self,
        mapping: Any = None,
        /,
        *,
        history: History | None = None,
        resting_on: Receipt | Whole[Any] | Iterable[Receipt | Whole[Any]] | None = None,
        **kw: Any,
    ) -> Generator[Run]:
        """One run, with every parameter bound but the open ones.

        Entering checks what each path known now requires. Leaving without an exception
        checks what each file named must be by then, looks for files that were not named,
        and gives the run its `Run.receipt`. After an exception there is none, and what
        the run left behind counts as unknown.

        ``resting_on`` has what this run relies on: a `Whole`, a `Receipt` or several.
        Each must still stand once the run is in ``history``, and its files look as they
        were left, or `UnsettledError` is raised before the body starts. That is asked
        once: of a run that changes them while this one goes on, `History.since` tells.

        Such a run may only delete what was used up. A file that it names in order to
        delete it must be one that those runs read, or those that they rest on in turn; it
        must look as it did to them; and whatever else those further back made of it must
        have been read by one of them too. To say that something made of it needs no
        reader, rest on that as well. So name a file before deleting it. A `Receipt` of a
        run that may have left some of its input says of none that it was used up. A run
        that reads the file itself, and makes something, is not held to this.

        Without ``history`` the run is checked by itself, and nothing remembers it."""
        env = _make_env(mapping, kw)
        _check_option_keywords(
            "enter",
            self.step,
            env,
            [("history", history, None), ("resting_on", resting_on, None)],
        )
        one = isinstance(resting_on, (Receipt, Whole))
        rests = (resting_on,) if one else tuple(cast("Iterable[Any]", resting_on or ()))
        if resting_on is not None and not rests:
            raise ValueError("resting_on: nothing was given to rest on")
        for item in rests:
            if not isinstance(item, (Receipt, Whole)):
                raise TypeError(
                    f"resting_on expects a Receipt or a Whole, not {type(item).__name__}"
                )
        run = Run(self, self._env(env, {}), History() if history is None else history)
        run._history._start(run)
        try:
            behind = {id(r): r for item in rests for r in run._history._rest(run, item)}
            if rests:
                last = {id(r) for x in rests for r in _receipts(x)}
                run._used, run._held = _consumed(behind, last)
            run._rests = tuple(w for w in rests if isinstance(w, Whole))
            run._enter()
            run._history._begin(run)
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


# -- looking at a file ---------------------------------------------------------

type Change = Literal["created", "changed", "removed", "unchanged", "absent", "unknown"]

# A kernel stamps files with a clock that may lag ours by one of its ticks, 1 to
# 10 ms, and some filesystems keep whole seconds, or every other one.
_TICK_NS, _COARSE_NS = 20_000_000, 2_000_000_000

# What one lookup of a path saw: its device, inode, size and times, () where
# something may be there and no more can be seen of it, or None if nothing is.
type _Look = tuple[int, ...] | None

_GONE = (errno.ENOENT, errno.ENOTDIR)


def _look(path: Path) -> _Look:
    try:
        s = os.stat(path)
    except OSError as e:
        return None if e.errno in _GONE and not os.path.islink(path) else ()
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns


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
    if before[:4] != after[:4]:
        return "changed"
    if before[4] != after[4]:  # its mode or links, or a rewrite with its time put back
        return "unknown"
    whole = all(t % 1_000_000_000 == 0 for t in after[3:])
    tick = _COARSE_NS if whole else _TICK_NS
    return "unknown" if after[4] >= since - tick else "unchanged"


class _Link:
    """A link in a listing. Where the walk has to know whether it leads to a
    directory, a target that is not there, or cannot be seen, is an error: it may
    be a disk that is not mounted."""

    def __init__(self, entry: os.DirEntry[str]) -> None:
        self.name, self._path = entry.name, entry.path

    def is_symlink(self) -> bool:
        return True

    def is_dir(self, *, follow_symlinks: bool = True) -> bool:
        return follow_symlinks and _Strict().kind(self._path) == "dir"

    def is_file(self, *, follow_symlinks: bool = True) -> bool:
        return follow_symlinks and _Strict().kind(self._path) == "file"


class _Strict(LocalFS):
    """The local disk, where what cannot be read is an error and not nothing."""

    __slots__ = ()

    def scandir(self, path: str) -> Any:
        try:
            with os.scandir(path) as it:
                entries = sorted(it, key=lambda entry: entry.name)
        except OSError as e:
            if e.errno in _GONE:
                return []
            raise _unread(path) from e
        return [_Link(x) if x.is_symlink() else x for x in entries]

    def kind(self, path: str, *, follow_symlinks: bool = True) -> Any:
        try:
            os.stat(path, follow_symlinks=follow_symlinks)
        except OSError as e:
            if e.errno in _GONE and not (follow_symlinks and os.path.islink(path)):
                return None
            raise _unread(path) from e
        return super().kind(path, follow_symlinks=follow_symlinks)

    def subtree(self, path: str) -> LocalFS:
        """Where a walk starts: a file in the place of the directory is no
        empty directory."""
        if self.kind(path) not in ("dir", None):
            raise _unread(path)
        return self


def _unread(path: str) -> IndeterminateError:
    return IndeterminateError(
        path, Listable, "could not be read, so what is there is not known"
    )


# -- how a file of a run ended -------------------------------------------------


@dataclass(frozen=True)
class _Ended[Q]:
    """How one file of a run ended. ``change`` says how the path differs from
    what the run found, whoever changed it."""

    port: str
    path: Path
    bindings: Mapping[str, Any]
    change: Change
    _evidence: Confirmed[Q] | None = field(repr=False)
    # What the run found of it, and what it left: of a directory, only which one it is.
    _found: _Look = field(repr=False)
    _look: _Look = field(repr=False)

    @property
    def evidence(self) -> Confirmed[Q]:
        """That what the path ensures held when the run ended or, for a file of a
        `Whole` whose run an earlier process recorded, when it was gathered."""
        if self._evidence is None:
            raise UnsettledError(
                f"{self.path} was checked by an earlier process: gather it, which"
                " checks it again"
            )
        return self._evidence


@dataclass(frozen=True)
class Produced[Q](_Ended[Q]):
    """An output that this run made: at the exit it was new, or was another file, or had
    another size or time of writing, and no other run of the history could have written it
    meanwhile. The contents were not compared, and nothing says that they are right."""


@dataclass(frozen=True)
class Retained[Q](_Ended[Q]):
    """An output that the run said it keeps (`Run.keep`), and that did not change. That
    it is up to date is what the run declared, and nothing here has checked it."""


@dataclass(frozen=True)
class Observed[Q](_Ended[Q]):
    """A path that the run read, listed or deleted, or an output that it need not
    make and that is not there."""


@dataclass(frozen=True)
class Unverified[Q](_Ended[Q]):
    """An output that is there, of which it is not known whether this run made
    it or left it alone; or an input that another run may have written while this
    one read it; or a file that another may have deleted. ``why`` says which."""

    why: str


type Settled[Q] = Produced[Q] | Retained[Q] | Observed[Q]
type Outcome[Q] = Settled[Q] | Unverified[Q]


# -- one run -------------------------------------------------------------------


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

    def __init__(self, runs: Runs, bindings: dict[str, Any], history: History) -> None:
        self.runs = runs
        self.bindings: Mapping[str, Any] = MappingProxyType(bindings)
        self._history = history
        self._started = time.time_ns()
        self._bound = runs.step.bind(bindings)
        self._files: dict[tuple[str, Path], _Named] = {}
        # What the entry found of each open or optional path, and which of them
        # the exit looks through for files that were not named.
        self._found: dict[str, tuple[int, dict[Path, _Look]]] = {}
        self._searched: set[str] = set()
        self._rests: tuple[Whole[Any], ...] = ()
        # What the runs it rests on read, and how it looked to them.
        self._used: dict[Path, set[_Look]] | None = None
        # Those of them of which something was made that none of those runs read.
        self._held: dict[Path, Path] = {}
        self._state: Literal["open", "sealed", "aborted"] = "open"
        self._receipt: Receipt | None = None

    def __repr__(self) -> str:
        key = ", ".join(f"{k}={self.bindings[k]!r}" for k in sorted(self.runs.key))
        return f"<Run {key}: {self._state}>"

    @property
    def state(self) -> Literal["open", "sealed", "aborted"]:
        """``"sealed"`` once all of it succeeded, which gives it a `receipt`."""
        return self._state

    @property
    def receipt(self) -> Receipt:
        """What the run did, once all of it succeeded."""
        if self._receipt is None or self._state != "sealed":
            raise UnsettledError(f"{self!r} has no receipt")
        return self._receipt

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

    def keep(
        self, port: PathExpr[Any, Any, Any], mapping: Any = None, /, **open: Any
    ) -> None:
        """Say that a file the run would make is left as it was found, being up to
        date: the exit then requires that it did not change. An open or
        optional one that the run has not named is named. This says what the run
        means to do. That the file is up to date, nothing checks."""
        self._body()
        name = self.runs._names(port)
        if not self.runs._outputs(name):
            raise ValueError(f"{name} is not a file that the run makes")
        env = _make_env(mapping, open)
        at = name, Path(self._bound.paths[name].render(env))
        if at not in self._files:
            self._name(name, env)
        self._files[at].keep = True

    def unlisted(self, port: PathExpr[Any, Any, Any]) -> list[Path]:
        """What is on disk under the names this run owns of ``port``, or in the
        family it reads, and the run has not named: left by an earlier attempt,
        written past it, or not yet read. The exit refuses these, so a body that
        knows them to be stale deletes them.

        Raises ValueError where the exit does not look for them: another run's
        file could be among them, or the family is ``partial``."""
        name = self.runs._names(port)
        if name in self.runs.shared_outputs or (
            name not in self._searched and not self.runs._settled(name)
        ):
            raise ValueError(
                f"{name}: {port.pattern!r} may name a file of a run with another"
                " key, or one that this run may leave"
            )
        return self._unlisted(name)

    # -- the entry --

    def _body(self) -> None:
        if self._state != "open":
            raise UnsettledError(f"{self!r} is over")

    def _enter(self) -> None:
        runs = self.runs
        for name in runs.step.paths:
            if runs._settled(name):
                self._name(name, {})
                continue
            if name in runs.partial:
                continue
            searched = runs._owns(name) or self._only_read(name)
            if not searched and not runs._outputs(name):
                continue
            if name in runs._inputs() and (root := self._no_root(name)):
                raise MissingPathError(
                    root, Exists, f"is where {name!r} is looked for: that it has no files"
                    " is not known, as it may be a disk that is not mounted",
                )  # fmt: skip
            since = time.time_ns()
            try:
                found = self._search(name)
            except IndeterminateError:
                if searched:
                    raise
                continue  # so what is named of it is unverified
            if found is not None:
                self._found[name] = since, {f: _look(f) for f in found}
                if searched:
                    self._searched.add(name)

    def _no_root(self, name: str) -> str | None:
        """The root that was given for ``name``, if it is not there."""
        head = self.runs.step.paths[name].head
        if not isinstance(head, HeadParam):
            return None
        root = str(self.bindings[head.param.name])
        return root if _look(Path(root)) is None else None

    def _name(self, name: str, open: dict[str, Any]) -> Checked:
        e = self._bound.paths[name]
        if unknown := open.keys() - e.param_names:
            raise TypeError(f"{name} has no open parameter {sorted(unknown)}")
        if missing := e.param_names - open.keys():
            raise MissingBindingError(set(missing))
        path = Path(e.render(open))
        if (name, path) in self._files:
            raise ValueError(f"{name}: this run already names {path}")
        if name in self._found and e.param_names and not e.match_all(str(path)):
            raise ValueError(
                f"{name}: {path} does not read back as {e.pattern!r}, so no run could"
                " find it"
            )
        self._history._accepts(open)
        since, before = self._started, _look(path)
        if not self.runs._settled(name):
            if name in self._found and not self._only_read(name):
                # As the entry found it: by now it may have been moved aside.
                since, looks = self._found[name]
                before = looks.get(path)
            elif self.runs._outputs(name):
                before = ()  # nothing says what was there at the entry
        self._may_delete(name, path, before)
        checked = e.checked(open)
        self._files[name, path] = _Named(name, open, checked, before, since)
        return checked

    def _may_delete(self, name: str, path: Path, look: _Look) -> None:
        """Raise if the run rests on others, and is to delete a file that they did not
        read, or that has changed since."""
        runs = self.runs
        if (
            self._used is None
            or look is None
            or "delete" not in runs._verbs[name]
            # What it reads and makes something of, it has used itself.
            or (
                "read" in runs.step.paths[name].declares.requires
                and runs._changers(_PUTS)
            )
        ):
            return
        looks = self._used.get(_norm(path))
        if looks is None:
            why = "was not read by what this run rests on"
        elif not all(_alike_looks(x, look) for x in looks) or not look:
            why = "is not as it was when what this run rests on read it"
        elif made := self._held.get(_norm(path)):
            why = f"went into {made} too, which was not read by what this run rests on"
        else:
            return
        raise UnsettledError(f"{path} {why}, so nothing says that it is used up")

    def _unlisted(self, name: str) -> list[Path]:
        mine = {path for port, path in self._files if port == name}
        return sorted((self._search(name) or set()) - mine)

    def _search(self, name: str) -> set[Path] | None:
        """Every path there is of ``name``, or None if its text does not read back.
        Raises where a directory could not be read."""
        e = self._bound.paths[name]
        if not e.param_names:
            path = Path(e.render())
            return {path} if _look(path) is not None else set()
        two: list[Any] = []
        try:
            # A path with two readings is there all the same.
            matches = e.glob(fs=_Strict(), follow_symlinks=True, ambiguous=two.append)
            return {Path(m.path) for m in matches} | {Path(x.path) for x in two}
        except NotInvertibleError:
            return None

    def _only_read(self, name: str) -> bool:
        """Whether the run changes nothing at, above or below ``name``, by what
        its step declares: it reads or lists it, or needs it there."""
        return not any(_may_touch(self, name, self, q) for q in self.runs._changers())

    # -- the exit --

    def _seal(self) -> None:
        self._history._sealing(self)
        runs, ends = self.runs, []
        for (name, path), n in self._files.items():
            evidence = self._bound.paths[name].confirmed(n.open)
            after = _look(path)
            change = _change(n.before, after, n.since)
            if n.before != after and self._only_read(name):
                how = "its mode or links" if change == "unknown" else "it"
                raise ConditionError(
                    str(path), Exists, f"was read, and {how} changed meanwhile"
                )
            ends.append((n, path, evidence, after, change))
        unsearched = set(runs.shared_outputs)
        for name in runs.step.paths:
            if runs._settled(name):
                continue
            if name not in self._searched:
                unsearched.add(name)
                continue
            if left := self._unlisted(name):
                raise PathExistsError(
                    str(left[0]), Absent, f"is a file of {name!r} that the run did not"
                    f" name{f', as are {len(left) - 1} more' if left[1:] else ''}",
                )  # fmt: skip
            named = {path for port, path in self._files if port == name}
            read = name in runs._inputs() or self._only_read(name)
            if read and (gone := self._found[name][1].keys() - named):
                raise MissingPathError(
                    str(min(gone)), Exists, f"was a file of {name!r} at the entry,"
                    " and is gone without the run having named it",
                )  # fmt: skip
        # Asked last, so that no run which began meanwhile is missed.
        during = self._history._during(self)
        outcomes: list[Outcome[Any]] = []
        for n, path, evidence, after, change in ends:
            params = runs.step.paths[n.port].param_names
            used = {k: v for k, v in {**self.bindings, **n.open}.items() if k in params}
            by = next(
                (y for y, q in during(path) if _may_touch(self, n.port, y, q)), None
            )
            folder = bool(after) and os.path.isdir(path)
            how = self._how(n, folder, after, change, by)
            # What is written in a directory does not show in it, and its times do not
            # say: there is only which directory it is.
            looks = (n.before, after)
            if folder:
                looks = (n.before and n.before[:2], after and after[:2])
            it = n.port, path, MappingProxyType(used), change, evidence, *looks
            outcomes.append(Unverified(*it, how) if isinstance(how, str) else how(*it))
        taken = frozenset(name for name in runs.partial if self._took_all(name))
        self._receipt = Receipt(
            self, tuple(outcomes), frozenset(unsearched), taken, self._history._assumes
        )
        self._state = "sealed"

    def _took_all(self, name: str) -> bool:
        """Whether the files named of a ``partial`` family are those of a `Whole` that
        the run rests on, every one that the family may name."""
        port = self._bound.paths[name]
        offered: set[Path] = set()
        related = False
        for w in self._rests:
            related |= any(_may_touch(self, name, r.run, w.port) for r in w.receipts)
            offered |= {_norm(o.path) for o in w}
        named = {_norm(path) for at, path in self._files if at == name}
        return (
            related
            and named <= offered
            and all(_reads(port, path) == "never" for path in offered - named)
        )

    def _how(
        self, n: _Named, folder: bool, after: _Look, change: Change, by: Run | None
    ) -> type[Produced | Retained | Observed] | str:
        """How a file came to be as it is, or why that is not known. ``by`` is
        another run that was open meanwhile and may have changed it."""
        runs = self.runs
        if not runs._outputs(n.port):
            # What is written in a directory does not show in the directory.
            hidden = change == "unknown" or folder
            if by and (hidden if self._only_read(n.port) else change == "removed"):
                return f"{by!r} may have changed it"
            return Observed
        if folder and n.before and n.before[:2] == (after or ())[:2]:
            if not n.keep:
                return "the directory was there"
            within = [q for q in runs._changers() if q != n.port]
            if by or any(_may_touch(self, n.port, self, q) for q in within):
                return "it was to be kept, and what is in it may have been written"
            return Retained
        if n.keep:
            if change == "unknown":
                return "it was to be kept, and nothing shows that it was"
            if change != "unchanged":
                raise ConditionError(
                    str(n.checked.path), Exists, f"was to be kept, and {change}"
                )
            return Retained
        if change in ("created", "changed"):
            if os.path.islink(n.checked.path):
                return "it is a link, and what it leads to may not be this run's"
            return f"{by!r} may have written it" if by else Produced
        if change == "removed" and by:
            return f"{by!r} may have removed it"
        if change in ("absent", "removed"):
            return Observed
        if change == "unchanged" and runs._makes(n.port):
            raise ConditionError(
                str(n.checked.path), Exists, "has not changed since the run started:"
                " write it, or say that the run keeps it",
            )  # fmt: skip
        return "it was there, and nothing shows that it was written"


@dataclass(frozen=True, eq=False)
class Receipt:
    """What one run did, all of it checked at its exit. It is a record of that
    moment and never changes: what may have changed since is `History.since`'s
    to say, and looking at the files again says nothing of who made them.

    ``unsearched`` names shared outputs (even singletons), partial ports and
    other families whose files the run could not distinguish from another's. ``taken`` names the partial ones of which the run read
    every file of a `Whole` that it rests on."""

    run: Run
    outcomes: tuple[Outcome[Any], ...]
    unsearched: frozenset[str]
    taken: frozenset[str]
    assumptions: frozenset[str]

    @cached_property
    def _by_path(self) -> dict[Path, list[Outcome[Any]]]:
        out: dict[Path, list[Outcome[Any]]] = {}
        for o in self.outcomes:
            out.setdefault(_norm(o.path), []).append(o)
        return out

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
            why = (
                "is partial"
                if name in self.run.runs.partial
                else "may name files of a run with another key"
            )
            raise UnsettledError(
                f"{self.run!r} did not look for others of {name}, which {why}: see"
                " `named`"
            )
        return self.named(port)

    def __getitem__[Q](self, port: PathExpr[Any, Any, Q]) -> Confirmed[Q]:
        """The evidence of a path that names one file in every run."""
        name = self.run.runs._names(port)
        if not self.run.runs._settled(name):
            raise KeyError(f"{name} may name any number of files: see `all`")
        return self.named(port)[0].evidence


# -- the runs, in order --------------------------------------------------------


class UnsettledError(WendError):
    """What was asked needs a run that succeeded, and whose paths no later run
    may have changed."""


@dataclass(frozen=True)
class Doubt:
    """That ``by`` may have changed what a receipt says of its path ``port``:
    it declares a change to a path that may be one of them (``by_port``, its
    name in ``by``'s step), and was not over when the receipt was taken."""

    port: str
    by: Run
    by_port: str


@dataclass(frozen=True)
class Standing:
    """What the history says of a receipt at the time it was asked. The receipt
    itself is a record, and stays as it is.

    Without a doubt, all the receipt says is still so, under ``assumptions``.
    One doubt is enough to end that for good: only another run that succeeds
    can say it again, in a receipt of its own."""

    receipt: Receipt
    doubts: tuple[Doubt, ...]
    assumptions: frozenset[str]

    @property
    def stands(self) -> bool:
        return not self.doubts

    def __bool__(self) -> NoReturn:
        raise TypeError("ask a Standing for its `stands` or its `doubts`")


@dataclass(frozen=True)
class Whole[Q]:
    """Every file of one path that a set of runs made, at the time it was asked
    for: each run given succeeded, looked through its whole family, vouches for
    each file, and still stood; and so, back through the history, for the runs that
    wrote what they read. Only `History.gather` gives one.

    That the runs given are all there are is the caller's to say. So is that what
    a run said it keeps is up to date."""

    port: str
    outcomes: tuple[Settled[Q], ...]
    receipts: tuple[Receipt, ...]
    assumptions: frozenset[str]
    _history: History = field(repr=False, compare=False)
    # What those runs read, and those that they rest on, and how it looked to them.
    _behind: tuple[Receipt, ...] = field(repr=False, compare=False)

    def __iter__(self) -> Iterator[Settled[Q]]:
        return iter(self.outcomes)

    def __len__(self) -> int:
        return len(self.outcomes)


@dataclass(eq=False)
class _Event:
    run: Run
    key: Any
    last: Run | None  # the run of its key before it
    entered: int
    began: int | None = None  # its entry passed, and its body may change files
    sealing: int | None = None
    end: int | None = None

    def over(self, at: int) -> int | None:
        """When it ended, if that was by ``at``."""
        return self.end if self.end is not None and self.end <= at else None


class History:
    """The runs entered with it, in order.

    An observation says what was so at one time. Whether it still is depends on
    what ran since, which this knows of the runs entered with it, and of
    nothing else. A run counts from its entry to its end, and changes what its step
    declares it may, whether it succeeded or not. One that was refused at its entry
    changed nothing.

    ``History()`` is of one process, and ends with it. `History.open` keeps it in a
    file."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._clock = 0
        self._events: dict[int, _Event] = {}
        self._latest: dict[Any, Run] = {}
        # Each path that a run may change, filed by its literal directories, and each
        # file that a sealed one wrote, under its path and, apart, under every directory
        # above it: a question then costs what is near its files, not all that ever ran.
        self._memo = Memo()
        self._near = Near()
        self._changers: list[tuple[_Event, str]] = []
        self._wrote: dict[Path, list[tuple[int, Path, Receipt]]] = {}
        self._below: dict[Path, list[tuple[int, Path, Receipt]]] = {}
        self._assumes = _SEEN
        self._log: _Log | None = None

    # -- kept in a file --

    @classmethod
    def open(cls, log: str | os.PathLike[str], /, *runs: Runs) -> Self:
        """The history kept in the file ``log``, made if there is none, for the runs of
        ``runs``. Use it in a ``with`` statement, or call `close`.

        This reads and writes format 2. Copy an earlier format 1 history
        with `History.migrate_v1` first. Unknown versions are refused.

        A run is written there before its body starts, and again when it ends. So a run
        that the file has begun and not ended was cut off with its process, and counts as
        one that failed: what it left behind is unknown. Receipts of runs that ended are as good
        as they were, and `gather` looks at each file again, since a process that wend
        knows nothing of may have changed it meanwhile.

        One process has the file open at a time: another is refused with
        `UnsettledError`. So is a file that has runs of a step not among ``runs``, or
        since declared otherwise: what those did cannot be told any more. Every path must
        be absolute, and each value bound a ``str``, ``int``, finite ``float``, ``bool``,
        ``None``, date, datetime or path.

        A file that is not there is made, and knows of nothing: what earlier runs left is
        then taken as it is found. So keep it as long as the files it is about."""
        self = cls()
        self._assumes = _KEPT
        self._log = _Log(Path(log), runs)
        try:
            self._log.read(self)
        except BaseException:
            self._log.close()
            raise
        return self

    @classmethod
    def migrate_v1(
        cls,
        source: str | os.PathLike[str],
        destination: str | os.PathLike[str],
        /,
        *runs: Runs,
    ) -> None:
        """Validate a v1 history and publish a new v2 copy, leaving the source
        untouched. Declare every formerly implicit shared output explicitly.
        Stop writers first, then switch them all to the new file."""
        log = _Log(Path(source), runs, legacy=True)
        try:
            path = Path(destination)
            with tempfile.NamedTemporaryFile(dir=path.parent) as new:
                log.read(cls(), migrate=new)
                new.flush()
                os.fsync(new.fileno())
                log.usable()
                os.link(new.name, path)  # publish only a complete copy, never replace
                _sync_directory(path)
        finally:
            log.close()

    def close(self) -> None:
        """Let go of the file. No run can be entered after this."""
        if self._log is not None:
            self._log.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    @property
    def runs(self) -> tuple[Run, ...]:
        """Every run entered with it, in order: of one that succeeded, `Run.receipt` is
        the record, whatever has become of its files since."""
        with self._lock:
            return tuple(event.run for event in self._events.values())

    # -- the clock --

    def _tick(self) -> int:
        self._clock += 1
        return self._clock

    def _start(self, run: Run) -> None:
        for name, e in run._bound.paths.items():
            if any(isinstance(s.head, _Rel) for s in self._start_of(e) or ()):
                raise ValueError(
                    f"{name}: {e.pattern!r} is relative, and means another file from"
                    " another directory: give the whole path"
                )
        if self._log is not None:
            self._log.accepts(run)
        at = _identity(run)
        with self._lock:
            last = self._latest.get(at)
            if last is not None and self._events[id(last)].end is None:
                if last._state == "open":
                    raise UnsettledError(f"{last!r} is not over: one run for each key")
                last._state = "aborted"  # interrupted as it ended
                self._end(self._events[id(last)], self._tick())
            self._latest[at] = run
            self._events[id(run)] = _Event(run, at, last, self._tick())

    def _accepts(self, values: Mapping[str, Any]) -> None:
        """Raise if a file cannot hold these values of one of a run's."""
        if self._log is not None:
            _plain(values)

    def _withdraw(self, run: Run) -> None:
        """Forget a run that was refused at its entry: it changed nothing."""
        at = _identity(run)
        with self._lock:
            last = self._events.pop(id(run)).last
            if last is None:
                del self._latest[at]
            else:
                self._latest[at] = last

    def _begin(self, run: Run) -> None:
        with self._lock:
            event = self._events[id(run)]
            began = self._tick()
            if self._log is not None:
                self._log.began(event, began)
            self._file(event, began)

    def _file(self, event: _Event, began: int) -> None:
        """Count the run among those that may change files, from now on."""
        event.began = began
        for q in event.run.runs._changers():
            self._near.add(self._start_of(event.run._bound.paths[q]))
            self._changers.append((event, q))

    def _start_of(self, e: PathExpr[Any, Any, Any]) -> tuple[Start, ...] | None:
        return starts(_one_root(e), False, self._memo)

    def _sealing(self, run: Run) -> None:
        with self._lock:
            self._events[id(run)].sealing = self._tick()

    def _stop(self, run: Run) -> None:
        with self._lock:
            event = self._events[id(run)]
            end = self._tick()
            try:
                if self._log is not None:
                    self._log.ended(event, end)
            except BaseException as e:
                # With no end in the file, it is one that failed: which it was, or is.
                failed, run._state = run._state == "aborted", "aborted"
                if not failed or not isinstance(e, (OSError, UnsettledError)):
                    raise
            finally:
                self._end(event, end)

    def _end(self, event: _Event, end: int) -> None:
        event.end = end
        run, receipt = event.run, event.run._receipt
        if run._state != "sealed" or receipt is None:
            return
        for o in receipt.outcomes:
            if run.runs._outputs(o.port) and o.change not in ("absent", "removed"):
                path = _norm(o.path)
                self._wrote.setdefault(path, []).append((end, path, receipt))
                for at in path.parents:
                    self._below.setdefault(at, []).append((end, path, receipt))

    def _changing(
        self, e: PathExpr[Any, Any, Any], how: frozenset[str], after: int, at: int
    ) -> list[tuple[_Event, str]]:
        """The runs that may change a path near ``e`` in one of the ways ``how``, and by
        which of their paths: those begun by ``at`` and not over by ``after``."""
        found = self._start_of(e)
        with self._lock:
            near = [self._changers[i] for i in self._near.near(found)]
        return [
            (y, q)
            for y, q in near
            if y.began is not None
            and y.began <= at
            and ((end := y.over(at)) is None or end > after)
            and y.run.runs._verbs[q] & how
        ]

    def _during(self, run: Run) -> Any:
        """For a path, the other runs that were open at some time since ``run`` was
        entered, which is before it first looked at anything, and may have changed it."""
        with self._lock:
            mine, at = self._events[id(run)], self._clock

        def near(path: Path) -> Iterator[tuple[Run, str]]:
            for y, q in self._changing(P(str(path)), _CHANGES, mine.entered, at):
                if y is not mine and _reaches(y.run, q, path):
                    yield y.run, q

        return near

    # -- what may be relied on --

    def since(
        self,
        receipt: Receipt,
        *,
        ports: Iterable[PathExpr[Any, Any, Any]] | None = None,
    ) -> Standing:
        """Whether what the receipt says is still so: the runs that may have
        changed its files since it was taken, or added to a family that it
        speaks for. ``ports`` asks about some of its paths only. This is what the
        history knows, and no file is looked at."""
        self._current()
        runs = receipt.run.runs
        names = runs.step.paths if ports is None else map(runs._names, ports)
        doubts = self._since(receipt, dict.fromkeys(names, _CHANGES), self._now())
        return Standing(receipt, doubts, self._assumes - (_SEEN - _CLOSED))

    def _current(self) -> None:
        """Raise if runs may have been entered that this does not know of: it is closed,
        or it is a forked process's copy."""
        if self._log is not None:
            self._log.usable()

    def _now(self) -> int:
        with self._lock:
            return self._clock

    def _since(
        self, receipt: Receipt, ports: Mapping[str, frozenset[str]], at: int
    ) -> tuple[Doubt, ...]:
        """The doubts about ``ports``, each for the changes given with it."""
        mine = self._events.get(id(receipt.run))
        if mine is None or mine.sealing is None or mine.run is not receipt.run:
            raise UnsettledError(f"{receipt.run!r} is not of this history")
        if receipt.run._receipt is not receipt:
            raise UnsettledError(f"not the receipt that {receipt.run!r} was given")
        return tuple(
            Doubt(p, y.run, q)
            for p, how in ports.items()
            for y, q in self._changing(
                receipt.run._bound.paths[p], how, mine.sealing, at
            )
            if y is not mine and _doubtful(receipt, p, y.run, q)
        )

    def _rest(self, run: Run, item: Receipt | Whole[Any]) -> tuple[Receipt, ...]:
        """The runs that ``item`` is of, and those further back. Raises unless what
        ``run`` is to rest on still stands."""
        if isinstance(item, Whole) and item._history is not self:
            raise UnsettledError(f"the whole of {item.port} is not of this history")
        for r in (item,) if isinstance(item, Receipt) else item.receipts:
            if isinstance(item, Receipt):
                ports = dict.fromkeys(r.run.runs.step.paths, _CHANGES)
                targets = frozenset(ports)
            else:
                ports = _relied_on(r.run.runs, item.port)
                targets = frozenset({item.port})
            for d in self._since(r, ports, self._now()):
                if d.by is not run:
                    raise UnsettledError(
                        f"{r.run!r} no longer stands: {d.by!r} may have changed"
                        f" {d.port} (as its {d.by_port})"
                    )
            if why := _outside(r, ports, targets):
                raise UnsettledError(f"{r.run!r} no longer stands: {why}")
        if isinstance(item, Whole):
            return item._behind
        return () if _flaw(item, item.run.runs._inputs()) else (item,)

    def gather[Q](
        self, runs: Runs, port: PathExpr[Any, Any, Q], of: Iterable[Any]
    ) -> Whole[Q]:
        """Every file of ``port`` that the runs ``of`` made: what a later step
        may take as the whole of it. ``of`` gives each run's bindings, as to
        `Runs.enter`: which runs make up the whole is the caller's to say, and
        none at all is refused.

        Raises `UnsettledError` if of one of them, the last time it ran,

        - it was not entered, is not over or did not succeed;
        - it may have left out files of a family that it read, or of ``port``
          (`Receipt.unsearched`);
        - the last run, before it, of some key that may have put files among those that
          it read, or deleted some, did not succeed;
        - a file of ``port``, or one that it read, is `Unverified`;
        - a run since may have changed its files of ``port``, or written what it
          read. (That an input was deleted since takes nothing from an output.)
        - one of those files does not look as the run left it, or there is one that it
          did not name, so that something outside the history changed them;
        - what it read was written by a run of which the second or third is so,
          or may have been left there by one that did not succeed; and so on
          back. A kept file needs a matching, verified production in this
          history, through every intervening keep.

        A `Whole` says nothing of what has come since for a run further back to read. A
        run that is to delete the files that all began with rests on it (`Runs.enter`),
        and is then held to those that were read."""
        self._current()
        name = runs._names(port)
        if isinstance(of, Mapping):
            raise TypeError("gather: `of` takes the bindings of each run, in a list")
        asked = [Run(runs, runs._env(mapping, {}), self) for mapping in of]
        if not asked:
            raise ValueError("gather: no runs were given")
        with self._lock:
            at = self._clock
            latest = {id(x): self._latest.get(_identity(x)) for x in asked}
        ports = _relied_on(runs, name)
        out: list[Settled[Q]] = []
        receipts: list[Receipt] = []
        wrong: list[str] = []
        seen: set[int] = set()
        for x in asked:
            run = latest[id(x)]
            key = ", ".join(f"{k}={x.bindings[k]!r}" for k in sorted(runs.key))
            if run is None:
                wrong.append(f"<Run {key}: not entered>")
                continue
            if any(
                str(run.bindings[n]) != str(v)
                for n, v in x.bindings.items()
                if n not in runs._roots  # which its paths give in full
            ):
                wrong.append(f"<Run {key}: not entered>, but {run!r}")
                continue
            if id(run) in seen:
                continue
            seen.add(id(run))
            receipt = run._receipt
            if self._events[id(run)].over(at) is None:
                wrong.append(f"{run!r}, which was not over")
            elif receipt is None or run._state != "sealed":
                wrong.append(repr(run))
            elif why := _flaw(receipt, ports):
                wrong.append(f"{run!r}, {why}")
            elif doubts := self._since(receipt, ports, at):
                d = doubts[0]
                wrong.append(f"{run!r}, whose {d.port} {d.by!r} may have changed")
            elif why := _outside(receipt, ports, frozenset({name})):
                wrong.append(f"{run!r}: {why}")
            else:
                receipts.append(receipt)
                for o in receipt.all(port):
                    if o.change in ("absent", "removed"):
                        continue
                    try:
                        out.append(cast("Settled[Q]", _again(run, o)))
                    except ConditionError as e:
                        wrong.append(f"{run!r}: {e}")
        behind: list[Receipt] = []
        if not wrong:
            wrong = self._origins(receipts, name, at, behind)
        if wrong:
            more = f", and {len(wrong) - 3} more" if wrong[3:] else ""
            raise UnsettledError(f"{name!r} is not whole: {', '.join(wrong[:3])}{more}")
        return Whole(
            name, tuple(out), tuple(receipts), self._assumes, self, tuple(behind)
        )

    def _before(self, y: _Event, at: int) -> Iterator[_Event]:
        """The runs of the key of ``y`` that were entered before ``at``, the last first."""
        run = self._latest.get(y.key)
        while run is not None:
            event = self._events[id(run)]
            if event.entered < at:
                yield event
            run = event.last

    def _accounted(self, y: _Event, q: str, by: int) -> bool:
        """Whether a run of the key of ``y`` that came after it succeeded before ``by``,
        having looked for every file of ``q``: so whatever ``y`` left there, that one
        named or deleted."""
        for z in self._before(y, by):
            if z is y:
                return False
            if (end := z.over(by)) is not None and end < by and not _quiet(z, q):
                return True
        return False

    def _unfinished(self, r: Receipt, at: int) -> Run | None:
        """A run that may have put files among those that this one read, or deleted some,
        and is the last of its key before it, and did not succeed: so there may be files
        to read that never came, or that are gone."""
        mine = self._events[id(r.run)]
        sealing = mine.sealing or 0
        folders = {o.port for o in r.outcomes if o._look and len(o._look) <= 2}
        for p in r.run.runs._inputs():
            if r.run.runs._settled(p) and p not in folders:
                continue  # its one file was there
            for y, q in self._changing(r.run._bound.paths[p], _CHANGES, -1, at):
                if y is mine or y.entered >= sealing:
                    continue
                last = next(self._before(y, sealing))
                if last is mine or not _may_touch(r.run, p, y.run, q):
                    continue
                if last.over(at) is None or last.run._state != "sealed":
                    return last.run
        return None

    def _origins(
        self,
        receipts: list[Receipt],
        target: str,
        at: int,
        behind: list[Receipt],
    ) -> list[str]:
        """What is wrong with the runs that wrote what these runs read, or added to or
        kept of ``target``, as far back as the history goes. Puts all of
        them in ``behind``."""
        wrong: list[str] = []
        met: set[int] = set()
        sound: set[tuple[int, frozenset[str]]] = set()
        checked: dict[int, set[str]] = {id(r): {target} for r in receipts}
        todo: list[tuple[Receipt, Receipt, frozenset[str]]] = [
            (r, r, frozenset({target})) for r in receipts
        ]
        while todo:
            r, first, scope = todo.pop()
            if id(r) not in met:
                met.add(id(r))
                behind.append(r)
                if y := self._unfinished(r, at):
                    what = "it" if r is first else repr(r.run)
                    wrong.append(
                        f"{first.run!r}, as {y!r} may have left out, or deleted, files"
                        f" that {what} was to read"
                    )
            mine, runs = self._events[id(r.run)], r.run.runs
            until, sealing = mine.end or 0, mine.sealing or 0
            inputs = runs._inputs()
            for o in r.outcomes:
                kept = isinstance(o, Retained)
                # An output that was added to holds what was there before, and one that
                # was kept is all from before. So a run is asked about the origin of such
                # a file too, but only for the path wanted of it: a manifest that all
                # runs add to is no reason to doubt what else they made.
                before = (
                    o.port in scope
                    and runs._outputs(o.port)
                    and (
                        kept
                        or (
                            not runs._makes(o.port)
                            and o.change not in ("absent", "created")
                        )
                    )
                )
                if o.port not in inputs and not before:
                    continue
                path = _norm(o.path)
                with self._lock:
                    # A directory was written by all that is in it, too.
                    wrote = [*self._wrote.get(path, ()), *self._below.get(path, ())]
                    for p in path.parents:
                        wrote += self._wrote.get(p, ())
                last: dict[Path, tuple[int, Receipt]] = {}
                for end, written, by in wrote:
                    if end < until and end > last.get(written, (0, None))[0]:
                        last[written] = end, by
                newest = last.get(path, (0, None))[0]
                for y, q in self._changing(P(str(path)), _PUTS, newest - 1, at):
                    if y is mine or y.entered > until:
                        continue
                    end = y.over(at)
                    quiet = _quiet(y, q) and (
                        kept or not self._accounted(y, q, sealing)
                    )
                    if (end is None or end >= sealing or quiet) and (
                        _may_touch(r.run, o.port, y.run, q) and _reaches(y.run, q, path)
                    ):
                        wrong.append(
                            f"{first.run!r}, for which {y.run!r} may have left {o.path}"
                        )
                        break
                if kept and not newest:
                    wrong.append(f"{first.run!r}, no recorded producer for kept {path}")
                for written, (_, by) in last.items():
                    if written == path:
                        # Only an output of this exact path can vouch for a keep.
                        # A Retained predecessor is checked recursively below.
                        left = next(
                            x
                            for x in by._by_path[path]
                            if by.run.runs._outputs(x.port)
                            and x.change not in ("absent", "removed")
                        )
                        if kept and (
                            not isinstance(left, (Produced, Retained))
                            or not left._look
                            or not o._found
                            or not o._look
                            or len(left._look) != len(o._found)
                            or len(o._found) != len(o._look)
                            or not _alike_looks(o._found, o._look)
                        ):
                            wrong.append(
                                f"{first.run!r}, unverified origin for kept {path}"
                            )
                        if not _alike_looks(left._look, o._found):
                            wrong.append(
                                f"{first.run!r}, for which {o.path} was changed after"
                                f" {by.run!r} by nothing the history knows of"
                            )
                    # Asked each time: another file of a run seen before may be worse.
                    ports = frozenset(
                        x.port for g in last for x in by._by_path.get(g, ())
                    )
                    if (id(by), ports) in sound:
                        continue
                    why = _flaw(by, ports)
                    if not why:
                        sound.add((id(by), ports))
                    known = checked.get(id(by))
                    if not why and known is None:
                        why = _flaw(by, by.run.runs._inputs())
                        checked[id(by)] = set(ports)
                        todo.append((by, first, ports))
                    elif not why and known is not None and (new := ports - known):
                        known.update(new)
                        todo.append((by, first, frozenset(new)))
                    if why:
                        wrong.append(f"{first.run!r}, which rests on {by.run!r}, {why}")
        return wrong


def _unreadable(e: PathExpr[Any, Any, Any], open: frozenset[str]) -> Field | None:
    """A field of ``e``, of a parameter in ``open``, that writes text which wend does not
    read back: a search would find no file of it, and say that there is none."""
    for part in e.parts:
        for f in getattr(part, "pieces", ()):
            if not (isinstance(f, Field) and isinstance(f.source, Param)):
                continue
            if f.source.name not in open or f.source.choices is not None:
                continue
            if any(
                not (isinstance(t, type) and issubclass(t, _READ_BACK))
                for t in _types(f.source)
            ) or (f.static_spec and parse_spec(f.static_spec) is None):
                return f
    return None


def _relied_on(runs: Runs, name: str) -> dict[str, frozenset[str]]:
    """The paths that a `Whole` of ``name`` speaks of, and the changes that undo it."""
    return dict.fromkeys(runs._inputs(), _PUTS) | {name: _CHANGES}


def _quiet(y: _Event, q: str) -> bool:
    """Whether a run that is over may have written a file of ``q`` and not said so."""
    r = y.run._receipt if y.run._state == "sealed" else None
    return r is None or q in r.unsearched


def _flaw(receipt: Receipt, ports: Iterable[str]) -> str:
    """What a receipt does not vouch for of ``ports``, or nothing."""
    ports = set(ports)
    if missed := (receipt.unsearched - receipt.taken) & ports:
        return f"which may have left files of {sorted(missed)}"
    for o in receipt.outcomes:
        if o.port in ports and isinstance(o, Unverified):
            return f"whose {o.path} is unverified: {o.why}"
    return ""


def _read_by(receipt: Receipt) -> dict[Path, set[_Look]]:
    """The files that a run read, and how each looked to it. Of a directory that it took
    as one, it is not known what it read."""
    inputs = receipt.run.runs._inputs()
    out: dict[Path, set[_Look]] = {}
    for o in receipt.outcomes:
        if o.port in inputs and o._look and len(o._look) > 2:
            out.setdefault(_norm(o.path), set()).add(o._look)
    return out


def _receipts(item: Receipt | Whole[Any]) -> tuple[Receipt, ...]:
    return (item,) if isinstance(item, Receipt) else item.receipts


def _consumed(
    behind: Mapping[int, Receipt], last: set[int]
) -> tuple[dict[Path, set[_Look]], dict[Path, Path]]:
    """The files that the runs ``behind`` read, and how each looked to them; and those of
    these that went into a file which none of these runs read, with that file. What the
    ``last`` ones made is what is rested on, and needs no reader."""
    used: dict[Path, set[_Look]] = {}
    of = {i: _read_by(r) for i, r in behind.items()}
    for files in of.values():
        for path, looks in files.items():
            used.setdefault(path, set()).update(looks)
    # A directory was read by what read it, or a file in it.
    took = {
        _norm(o.path)
        for r in behind.values()
        for o in r.outcomes
        if o.port in r.run.runs._inputs() and o._look
    }
    above = {p for path in took for p in path.parents}
    held: dict[Path, Path] = {}
    for i, r in behind.items():
        if i in last:
            continue
        for o in r.outcomes:
            path = _norm(o.path)
            if (
                r.run.runs._makes(o.port)
                and o._look is not None
                and path not in took
                and path not in above
                and took.isdisjoint(path.parents)
            ):
                held |= dict.fromkeys(of[i], path)
                break
    return used, held


def _outside(receipt: Receipt, ports: Iterable[str], targets: frozenset[str]) -> str:
    """Which file of ``ports`` does not look as the run left it, or was not there then, or
    nothing. No run of the history changed it, so something else did. An input that is
    gone takes nothing from an output, and a mode or a link that changed is no change of a
    file."""
    ports, run = set(ports), receipt.run
    unknown = "by nothing the history knows of"
    for o in receipt.outcomes:
        was = o._look
        if o.port not in ports or was == ():
            continue
        now = _look(o.path)
        if o.port not in targets and (was is None or now is None):
            continue
        if not _alike_looks(was, now):
            how = "is gone" if now is None else "is there" if was is None else "changed"
            return f"{o.path} {how}, {unknown}"
    for name in ports - receipt.unsearched:
        if run.runs._settled(name):
            continue
        try:
            there = run._search(name) or set()
        except IndeterminateError as e:
            return str(e)
        if new := there - {o.path for o in receipt.outcomes if o.port == name}:
            return f"{min(new)} is there, a file of {name!r} that was not, {unknown}"
    return ""


def _alike_looks(was: _Look, now: _Look) -> bool:
    """Whether two lookups may be of one file that nothing wrote between them. A
    device's number is left out: it may change when the disk is mounted again."""
    if not was or not now:
        return was == now or () in (was, now)
    n = min(len(was), len(now), 4)
    return was[1:n] == now[1:n]


def _again(run: Run, o: Outcome[Any]) -> Outcome[Any]:
    """``o`` with evidence: of a run that an earlier process recorded, by a new check."""
    if o._evidence is not None:
        return o
    e = run.runs.step.paths[o.port]
    return replace(o, _evidence=e.confirmed({**run.bindings, **o.bindings}))


def _identity(run: Run) -> Any:
    """Two runs are one key's if they have the same paths: by what the values render,
    so ``Path("/lake")`` and ``"/lake"`` are one, and ``1`` and ``1.0`` are not where
    they name two files."""
    bound = run._bound.paths.values()
    return run.runs, tuple(_family(_one_root(e), Memo()) for e in bound)


def _one_root(e: PathExpr[Any, Any, Any]) -> PathExpr[Any, Any, Any]:
    """``//x`` as ``/x``. `wend.relate` keeps them apart, as POSIX allows a system to
    give ``//`` a meaning of its own; Linux and macOS give it none."""
    if isinstance(e.head, Root) and e.head.anchor == "//":
        return PathExpr(Root("/"), e.parts)
    return e


def _norm(path: Path) -> Path:
    return Path(str(path)[1:]) if path.anchor == "//" else path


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
    return not _never(_relation(P(str(path)), y._bound.paths[q]))


def _reads(port: PathExpr[Any, Any, Any], path: Path) -> str:
    """How surely ``path`` is one that ``port`` names."""
    return _relation(P(str(path)), port).same


def _relation(a: PathExpr[Any, Any, Any], b: PathExpr[Any, Any, Any]) -> Any:
    return relate(_one_root(a), _one_root(b), shared=False, builtin_values=True)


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
        a, b = _one_root(x.runs.step.paths[p]), _one_root(y.runs.step.paths[q])
        known[at] = _never(relate_runs(a, b, Same(*same), *(Differ(n) for n in apart)))
    if known[at]:
        return False
    return not _never(_relation(x._bound.paths[p], y._bound.paths[q]))


def _never(r: Any) -> bool:
    return r.same == r.inside == r.contains == "never"


# -- the file that a history is kept in ------------------------------------------

_HEADER = {"wend.history": 2}


def _object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON field")
    return obj


def _version(line: dict[str, Any]) -> int:
    version = line.get("wend.history")
    if len(line) != 1 or type(version) is not int or version not in (1, 2):
        raise ValueError(f"unknown wend.history version {version!r}")
    return version


_ENDINGS = {c.__name__: c for c in (Produced, Retained, Observed, Unverified)}


class _Log:
    """One line of JSON for each run that began, and one for each that ended, each on
    the disk before the run goes on.

    So a line cut short, which can only be the last, is of a run whose body had not
    started, or of one whose end was not settled. The first changed nothing and the
    second counts as cut off, so in both cases the piece is dropped. Any other line that
    does not read is damage, and refused. Whole lines gone from the end, as of a copy that
    was put back, do not show."""

    def __init__(
        self, path: Path, runs: Iterable[Runs], *, legacy: bool = False
    ) -> None:
        try:
            import fcntl
        except ImportError as e:  # pragma: no cover - not on POSIX
            raise NotImplementedError("History.open needs a POSIX system") from e
        self.path, self._pid = path, os.getpid()
        self._runs = {_digest(r, legacy=legacy): r for r in runs}
        self._numbers: dict[int, int] = {}  # of each run in the file, by its id
        self._count = 0
        flags = os.O_RDONLY if legacy else os.O_RDWR | os.O_CREAT | os.O_APPEND
        self._fd = os.open(path, flags, 0o644)
        try:
            fcntl.flock(self._fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as e:
            os.close(self._fd)
            if e.errno in (errno.EWOULDBLOCK, errno.EACCES):
                raise UnsettledError(
                    f"{path} is open already: here, in another process, or in a worker"
                    " that one left"
                ) from None
            raise

    def close(self) -> None:
        if self._fd >= 0:
            os.close(self._fd)
            self._fd = -1

    # -- writing --

    def accepts(self, run: Run) -> None:
        """Raise if the file could not say what ``run`` is."""
        self.usable()
        if _digest(run.runs) not in self._runs:
            raise ValueError(f"{run.runs!r} was not given to History.open")
        _plain(run.bindings)

    def usable(self) -> None:
        """Raise if this is not, or is no longer, the one history that is in the file."""
        if self._fd < 0:
            raise UnsettledError(f"the history in {self.path} is closed")
        if os.getpid() != self._pid:
            raise UnsettledError(
                f"the history in {self.path} is another process's: use it there"
            )
        mine, there = os.fstat(self._fd), _look(self.path)
        if not there or there[:2] != (mine.st_dev, mine.st_ino):
            raise UnsettledError(
                f"{self.path} is no longer the file that this history is kept in"
            )

    def began(self, event: _Event, began: int) -> None:
        run = event.run
        # Counted before it is written: should this be interrupted once the line is there,
        # it is a run that failed, and the next one has a number of its own.
        number, self._count = self._count, self._count + 1
        self._write(
            {
                "began": number,
                "of": _digest(run.runs),
                "with": _plain(run.bindings),
                "paths": {k: e.pattern for k, e in run._bound.paths.items()},
                "at": [event.entered, began],
            }
        )
        self._numbers[id(run)] = number

    def ended(self, event: _Event, end: int) -> None:
        run, r = event.run, event.run._receipt
        line: dict[str, Any] = {
            "ended": self._numbers[id(run)],
            "at": [event.sealing, end],
        }
        if run._state == "sealed" and r is not None:
            line |= {
                "unsearched": sorted(r.unsearched),
                "taken": sorted(r.taken),
                "files": [
                    [
                        type(o).__name__,
                        o.port,
                        str(o.path),
                        _plain(o.bindings),
                        o.change,
                        o._found,
                        o._look,
                        *([o.why] if isinstance(o, Unverified) else []),
                    ]
                    for o in r.outcomes
                ],
            }
        self._write(line)

    def _write(self, line: dict[str, Any]) -> None:
        self.usable()
        data = (json.dumps(line) + "\n").encode()
        size = os.fstat(self._fd).st_size
        try:
            while data:
                data = data[os.write(self._fd, data) :]
            os.fsync(self._fd)
        except BaseException:
            try:
                os.ftruncate(self._fd, size)
            except BaseException:
                self.close()  # another line after this one would hide where it is cut
                raise
            if "began" in line:
                self._count -= 1
            raise

    # -- reading --

    def read(self, history: History, *, migrate: BinaryIO | None = None) -> None:
        with os.fdopen(os.dup(self._fd), "rb") as f:
            f.seek(0)
            data = f.read()
        end = data.rfind(b"\n") + 1
        lines = data[:end].splitlines()
        if not lines:
            if migrate is not None:
                raise UnsettledError(f"{self.path} has no complete v1 header")
            # Empty, or cut short while its first line was written. Anything else is
            # another's file, and is left alone.
            if not json.dumps(_HEADER).encode().startswith(data):
                raise UnsettledError(f"{self.path} is not a history that wend wrote")
            os.ftruncate(self._fd, 0)
            self._write(_HEADER)
            _sync_directory(self.path)
            return
        runs: list[Run] = []
        for n, line in enumerate(lines, 1):
            try:
                obj = json.loads(line.decode("utf-8"), object_pairs_hook=_object)
                if not isinstance(obj, dict):
                    raise ValueError("expected a JSON object")
                if n == 1:
                    version = _version(obj)
                    if migrate is None and version == 1:
                        raise ValueError(
                            "use History.migrate_v1 to copy a version 1 log"
                        )
                    if migrate is not None and version != 1:
                        raise ValueError("migration requires version 1")
                    obj = _HEADER
                else:
                    self._line(history, runs, obj)
                if migrate is not None:
                    if "began" in obj:
                        obj["of"] = _digest(runs[-1].runs)
                    elif "files" in obj:
                        obj["unsearched"] = sorted(
                            runs[obj["ended"]].receipt.unsearched
                        )
                    migrate.write((json.dumps(obj) + "\n").encode())
            except UnsettledError:
                raise
            except (ValueError, LookupError, TypeError, AttributeError, WendError) as e:
                raise UnsettledError(
                    f"{self.path}, line {n}, is not one that wend wrote: {e}"
                ) from e
        if migrate is not None:
            return  # preserve missing ends for recovery on first open
        if end < len(data):  # and only now, as all before it is a history
            os.ftruncate(self._fd, end)
        for run in runs:
            event = history._events[id(run)]
            if event.end is None:  # cut off with its process
                run._state = "aborted"
                history._stop(run)

    def _line(self, history: History, runs: list[Run], line: dict[str, Any]) -> None:
        if "began" in line:
            if (
                set(line) != {"began", "of", "with", "paths", "at"}
                or type(line["began"]) is not int
            ):
                raise ValueError("invalid beginning")
            declared = self._runs.get(line["of"])
            if declared is None:
                paths = ", ".join(line["paths"].values())
                raise UnsettledError(
                    f"{self.path} has a run of a step that was not given, or was"
                    f" declared otherwise then ({paths}). Give it to History.open, or"
                    " start another file"
                )
            env = {k: _value(v) for k, v in line["with"].items()}
            run = Run(declared, declared._env(env, {}), history)
            if line["paths"] != {k: e.pattern for k, e in run._bound.paths.items()}:
                raise ValueError("its paths are not what its values give")
            if line["began"] != len(runs):
                raise ValueError("a run is missing")
            at = _identity(run)
            entered, began = line["at"]
            if (
                type(entered) is not int
                or type(began) is not int
                or not 0 < entered < began
                or began <= history._clock
            ):
                raise ValueError("invalid beginning times")
            last = history._latest.get(at)
            if last is not None and history._events[id(last)].end is None:
                last._state = "aborted"  # its end is not here, and it was over by now
                history._end(history._events[id(last)], entered)
            event = _Event(run, at, last, entered)
            history._latest[at] = run
            history._events[id(run)] = event
            history._file(event, began)
            history._clock = max(history._clock, began)
            self._numbers[id(run)] = self._count
            self._count += 1
            runs.append(run)
            return
        fields = {"ended", "at"}
        if "files" in line:
            fields.update(("files", "unsearched", "taken"))
        if set(line) != fields or type(line["ended"]) is not int:
            raise ValueError("invalid ending")
        if line["ended"] not in range(len(runs)):
            raise ValueError("a run ends that did not begin")
        run = runs[line["ended"]]
        event = history._events[id(run)]
        if event.end is not None:
            raise ValueError("a run ends twice")
        event.sealing, end = line["at"]
        if (
            type(end) is not int
            or end <= history._clock
            or (
                (event.sealing is not None or "files" in line)
                and (
                    type(event.sealing) is not int
                    or not (event.began or 0) < event.sealing < end
                )
            )
        ):
            raise ValueError("invalid ending times")
        run._state = "aborted"
        if "files" in line:
            if not all(
                isinstance(line[k], list) for k in ("files", "unsearched", "taken")
            ):
                raise ValueError("invalid receipt")
            outcomes = tuple(_read_outcome(run, entry) for entry in line["files"])
            named = {(o.port, o.path) for o in outcomes}
            if len(named) != len(outcomes) or any(
                run.runs._settled(p)
                for p in run.runs.step.paths.keys() - {o.port for o in outcomes}
            ):
                raise ValueError("duplicate or missing file")
            missed = frozenset(line["unsearched"]) | run.runs.shared_outputs
            taken = frozenset(line["taken"])
            if (
                not missed <= run.runs.step.paths.keys()
                or not taken <= run.runs.partial <= missed
            ):
                raise ValueError("invalid unsearched or taken ports")
            run._receipt = Receipt(
                run,
                outcomes,
                missed,
                taken,
                history._assumes,
            )
            run._state = "sealed"
        history._end(event, end)
        history._clock = max(history._clock, end)


def _read_outcome(run: Run, entry: list[Any]) -> Outcome[Any]:
    """Replay a named file only if its evidence describes that same file."""
    kind, port, path, bindings, change, was, now, *why = entry
    found = {k: _value(v) for k, v in bindings.items()}
    declared = run.runs.step.paths[port]
    if found.keys() != declared.param_names or any(
        not _alike(found[k], run.bindings[k])
        for k in found.keys() & run.bindings.keys()
    ):
        raise ValueError("file bindings disagree with run")
    if str(Path(declared.render(found))) != path or not Path(path).is_absolute():
        raise ValueError("file outside the recorded port")
    for look in (was, now):
        if look is not None and (
            not isinstance(look, list)
            or len(look) not in (0, 2, 5)
            or any(type(x) is not int for x in look)
        ):
            raise ValueError("invalid look")
    if was is None:
        possible = {"absent"} if now is None else {"created"}
    elif now is None:
        possible = {"removed"}
    elif not was or not now:
        possible = {"unknown"}
    elif len(now) == 2 and was == now:
        # A retained directory stores identity only, not times or size.
        possible = {"changed", "unchanged", "unknown"}
    elif was[:4] != now[:4]:
        possible = {"changed"}
    else:
        possible = {"unchanged", "unknown"} if was == now else {"unknown"}
    if change not in possible:
        raise ValueError("change disagrees with recorded looks")
    output = run.runs._outputs(port)
    if kind == "Retained":
        if (
            not output
            or not now
            or was != now
            or (len(now) != 2 and change != "unchanged")
        ):
            raise ValueError("invalid retained file")
    elif kind == "Produced":
        if (
            not output
            or now is None
            or change not in ("created", "changed")
            or (len(now) == 2 and was == now)
        ):
            raise ValueError("invalid production")
    elif kind == "Observed" and output and now is not None:
        raise ValueError("output was neither produced nor kept")
    if len(why) != int(kind == "Unverified") or (why and not isinstance(why[0], str)):
        raise ValueError("invalid ending reason")
    return _ENDINGS[kind](
        port,
        Path(path),
        MappingProxyType(found),
        change,
        None,
        None if was is None else tuple(was),
        None if now is None else tuple(now),
        *why,
    )


_VALUES: dict[str, Callable[[str], Any]] = {
    "path": Path,
    "date": date.fromisoformat,
    "datetime": datetime.fromisoformat,
}


def _digest(runs: Runs, *, legacy: bool = False) -> str:
    text = runs._text()
    if legacy:
        declaration = json.loads(text)
        del declaration["shared_outputs"]
        text = json.dumps(declaration, sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def _plain(bindings: Mapping[str, Any]) -> dict[str, Any]:
    """``bindings`` as JSON can hold them, and `_value` gives them back."""
    out: dict[str, Any] = {}
    for name, v in bindings.items():
        if type(v) in (str, int, float, bool, type(None)):
            out[name] = _scalar(v)
        elif isinstance(v, Path):
            out[name] = {"path": str(v)}
        elif type(v) in (date, datetime):
            out[name] = {type(v).__name__: v.isoformat()}
        else:
            raise ValueError(
                f"{name}={v!r}: a history that is kept takes a str, int, float, bool,"
                f" None, date, datetime or path, not a {type(v).__name__}"
            )
    return out


def _scalar(v: Any) -> Any:
    if type(v) is float and not math.isfinite(v):
        raise ValueError("a history requires finite floats")
    if type(v) not in (str, int, float, bool, type(None)):
        raise ValueError("expected a JSON scalar")
    return v


def _value(v: Any) -> Any:
    if not isinstance(v, dict):
        return _scalar(v)
    ((kind, text),) = v.items()
    return _VALUES[kind](text)


def _sync_directory(path: Path) -> None:
    """Have the disk keep the name of a new file, and not only its contents."""
    fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)

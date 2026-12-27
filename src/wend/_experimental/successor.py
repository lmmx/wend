"""Minimal successor API for data-dependent steps (experimental prototype).

Not part of the 0.6.1 public surface exported by ``wend`` (and not a workflow
scheduler, DAG executor, or orchestrator). It declares how a `Step` repeats
across runs when some outputs are discovered only from the data:

    split = Runs(
        Step(src=raw, out=trips),
        key=("service", "file_year", "file_month"),
        open=("year", "month"),
    )
    history = History()
    with split.enter(source, history=history) as run:
        for (y, m), rows in by_month(run[raw]):
            write(rows, run.at(trips, year=y, month=m).path)

Public surface in four tiers:
- Runtime core: `Runs`, `Run`, `History`, `UnsettledError`
- Immutable records: `Receipt`, `Whole`
- Check results: `Crossings`, `Standing`, `Doubt`
- Outcome tagged union: `Produced`, `Retained`, `Observed`, `Unverified`
  (aliases `Settled`, `Outcome`)

Key addition over ``data_steps.py``:
- `Runs.enter(..., resting_on=...)` checks upstream `Receipt` / `Whole`
  standing atomically after registering the run on the clock (ignoring doubts
  caused by the run itself), withdrawing the run on staleness.
- `Crossings.__bool__` raises `TypeError`, matching `Standing.__bool__`, so
  callers ask explicitly for ``.apart`` or ``.links``.
"""


from __future__ import annotations

import errno
import os
import threading
import time
import warnings
from collections.abc import Generator, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal, cast

from .._expr import HeadParam, P, PathExpr, Root, _make_env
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
    WendWarning,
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
_PUTS = frozenset({"create", "write"})
STATIC = frozenset({"builtin values", "declared effects", "lexical identity"})
"""What every `Crossings` rests on: values bound are of builtin types; a run
does to its paths what its step declares; two spellings are two files."""
CLOSED = STATIC | {"closed world", "effects end with the run"}
"""What a receipt's account of who made a file, and all standing, rests on too:
only the runs of the history change the files, and none does once it is over."""
SEEN = CLOSED | {"clock within a tick", "times not set by hand"}
"""What a receipt rests on besides: that the filesystem's clock is not behind
this machine's by more than a tick, and that a file's times are the kernel's, so
that no `touch` passes for a write."""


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

    def __bool__(self) -> bool:
        raise TypeError("ask a Crossings for its `apart` or its `links`")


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
        for name, e in step.paths.items():
            if not self._verbs[name] and "exists" not in e.declares.requires:
                raise ValueError(
                    f"{name} does not say what a run does there: declare that it"
                    " is read, made, written or deleted, or at least there"
                )
        for name in self.partial:
            if self._settled(name) or self._verbs[name] & {"create", "write"}:
                raise ValueError(f"partial: {name} is not a family that a run reads")
        self._owned: dict[str, bool] = {}
        self._apart: dict[Any, bool] = {}
        for name, e in step.paths.items():
            head_param = e.head.param.name if isinstance(e.head, HeadParam) else None
            if (
                head_param is not None
                and head_param in self.key
                and not self.owns(name)
            ):
                warnings.warn(
                    f"Runs key parameter {head_param!r} is the root/head of port"
                    f" {name!r} ({e.pattern!r}), which disables owns({name!r});"
                    " Receipt.all() will raise UnsettledError unless the head"
                    " parameter is left shared",
                    WendWarning,
                    stacklevel=2,
                )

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
                r = relate_runs(
                    _norm_leading_double_slash(o),
                    _norm_leading_double_slash(e),
                    *cs,
                )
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
            e = _norm_leading_double_slash(self.step.paths[name])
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

    def _outputs(self, name: str) -> bool:
        """Whether a run may put or write a file at ``name``."""
        return bool(self._verbs[name] & {"create", "write"})

    def _makes(self, name: str) -> bool:
        """Whether a run says that it does, every time."""
        ensures = self.step.paths[name].declares.ensures
        return "create" in self._verbs[name] and "exists" in ensures

    def _inputs(self) -> frozenset[str]:
        """The paths that a run reads or lists, or requires to exist as a
        non-output. An output declaring ``requires(Exists, Writable)`` without
        ``Readable`` or ``Listable`` is checked when gathered itself (via the
        scoped non-``makes`` rule), not as an input of disjoint sibling ports."""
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

    # -- running --

    @contextmanager
    def enter(
        self,
        mapping: Any = None,
        /,
        *,
        history: History | None = None,
        resting_on: Iterable[Receipt | Whole[Any]] = (),
        fs: Any = None,
        **kw: Any,
    ) -> Generator[Run]:
        """One run, with every parameter bound but the open ones. Entering
        checks what each path that is known now requires. Leaving without an
        exception seals the run (see the module docstring).

        ``resting_on`` names upstream `Receipt` or `Whole` values that must
        still stand when this run is registered on ``history`` (ignoring doubts
        raised by this run itself). If any is stale or from another history,
        the run is withdrawn before its body executes and `UnsettledError` is
        raised."""
        env = _make_env(mapping, kw)
        _check_option_keywords(
            "enter",
            self.step,
            env,
            [
                ("history", history, None),
                ("resting_on", resting_on, ()),
                ("fs", fs, None),
            ],
        )
        deps = tuple(resting_on)
        upstream: list[tuple[Receipt, str | None]] = []
        for item in deps:
            if isinstance(item, Receipt):
                upstream.append((item, None))
            elif isinstance(item, Whole):
                upstream.extend((r, item.port) for r in item.receipts)
            else:
                raise TypeError(
                    f"resting_on expects Receipt or Whole, not {type(item).__name__}"
                )
        run = Run(self, self._env(env, {}), fs, history or History())
        run._history._start(run)
        try:
            if upstream:
                events = run._history._now()
                for r, gathered_port in upstream:
                    if gathered_port is None:
                        ports = dict.fromkeys(r.run.runs.step.paths, _CHANGES)
                    else:
                        ports = dict.fromkeys(r.run.runs._inputs(), _PUTS) | {
                            gathered_port: _CHANGES
                        }
                    doubts = [
                        d
                        for d in run._history._since(r, ports, events)
                        if d.by is not run
                    ]
                    if doubts:
                        d = doubts[0]
                        raise UnsettledError(
                            f"{r.run!r} no longer stands: {d.by!r} may have changed {d.port} (via {d.by_port})"
                        )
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
    """An output, new or written in place, that was not there at the entry, or was
    another file or had other contents, and that no other run of the history could have written meanwhile:
    under the receipt's assumptions, this run made it. Not that it is right."""


@dataclass(frozen=True)
class Retained[Q](_Ended[Q]):
    """An output that the run said it keeps, and that did not change. That it is
    up to date is what the run declared, and nothing here has checked it."""


@dataclass(frozen=True)
class Unverified[Q](_Ended[Q]):
    """An output that is there, of which it is not known whether this run made
    it or left it alone; or an input that another run may have written while this
    one read it, where nothing shows that it did not; or a file that another may
    have deleted. ``why`` says which."""

    why: str


@dataclass(frozen=True)
class Observed[Q](_Ended[Q]):
    """A path that the run read, listed or deleted, or an output that it need not
    make and that is not there."""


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
        # What the entry found of each open or optional path, and which of them
        # the exit looks through for files that were not named.
        self._found: dict[str, tuple[int, dict[Path, _Look]]] = {}
        self._searched: set[str] = set()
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
                continue
            if name in runs.partial:
                continue
            searched = runs.owns(name) or self._only_read(name)
            if not searched and not runs._outputs(name):
                continue
            since = time.time_ns()
            try:
                found = self._search(name)
            except IndeterminateError:
                if searched:
                    raise
                continue  # so what is named of it is unverified
            if found is not None:
                self._found[name] = since, {f: _look(f, self.fs) for f in found}
                if searched:
                    self._searched.add(name)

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
        since, before = self._started, _look(path, self.fs)
        if not self.runs._settled(name):
            if name in self._found and not self._only_read(name):
                # As the entry found it: by now it may have been moved aside.
                since, looks = self._found[name]
                before = looks.get(path)
            elif self.runs._outputs(name):
                before = ()  # nothing says what was there at the entry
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
        if name not in self._searched and not self.runs._settled(name):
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
            ends.append((n, path, evidence, after, change))
        unsearched = set()
        for name in runs.step.paths:
            if runs._settled(name):
                continue
            if name not in self._searched:
                unsearched.add(name)
                continue
            if left := self._unlisted(name):
                raise PathExistsError(
                    str(left[0]), Absent, f"is a file of {name} that the run did not"
                    f" name{f', as are {len(left) - 1} more' if left[1:] else ''}",
                )  # fmt: skip
            named = {path for port, path in self._files if port == name}
            read = name in runs._inputs() or self._only_read(name)
            if read and (gone := self._found[name][1].keys() - named):
                raise MissingPathError(
                    str(min(gone)), Exists, f"was a file of {name} at the entry,"
                    " and is gone without the run having named it",
                )  # fmt: skip
        # Asked last, so that no run which began meanwhile is missed.
        others = [
            (y, q) for y in self._history._during(self) for q in y.runs._changers()
        ]
        outcomes: list[Outcome[Any]] = []
        for n, path, evidence, after, change in ends:
            params = runs.step.paths[n.port].param_names
            used = {k: v for k, v in {**self.bindings, **n.open}.items() if k in params}
            by = next(
                (y for y, q in others
                 if _may_touch(self, n.port, y, q) and _reaches(y, q, path)),
                None,
            )  # fmt: skip
            how = self._how(n, path, after, change, by)
            it = n.port, MappingProxyType(used), evidence, change
            outcomes.append(Unverified(*it, how) if isinstance(how, str) else how(*it))
        self._receipt = Receipt(self, tuple(outcomes), frozenset(unsearched))
        self._state = "sealed"

    def _how(
        self, n: _Named, path: Path, after: _Look, change: Change, by: Run | None
    ) -> type[Produced | Retained | Observed] | str:
        """How a file came to be as it is, or why that is not known. ``by`` is
        another run that was open meanwhile and may have changed it."""
        runs = self.runs
        folder = bool(after) and (self.fs or LocalFS()).kind(str(path)) == "dir"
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
                raise ConditionError(str(path), Exists, f"was to be kept, and {change}")
            return Retained
        if change in ("created", "changed"):
            return f"{by!r} may have written it" if by else Produced
        if change == "removed" and by:
            return f"{by!r} may have removed it"
        if change in ("absent", "removed"):
            return Observed
        if change == "unchanged" and runs._makes(n.port):
            raise ConditionError(
                str(path), Exists, "has not changed since the run started: write it,"
                " or say that the run keeps it",
            )  # fmt: skip
        return "it was there, and nothing shows that it was written"


class _Link:
    """A link in a listing. Where the walk has to know whether it leads to a
    directory, a target that is not there, or cannot be seen, is an error: it may
    be a disk that is not mounted."""

    def __init__(self, entry: os.DirEntry[str]) -> None:
        self.name, self._path = entry.name, entry.path

    def is_symlink(self) -> bool:
        return True

    def is_dir(self, *, follow_symlinks: bool = True) -> bool:
        return follow_symlinks and _LocalStrict().kind(self._path) == "dir"

    def is_file(self, *, follow_symlinks: bool = True) -> bool:
        return follow_symlinks and _LocalStrict().kind(self._path) == "file"


class _LocalStrict(LocalFS):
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

    def subtree(self, path: str) -> Any:
        if self.kind(path) not in ("dir", None):
            raise _unread(path)
        return super().subtree(path)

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
    assumptions: frozenset[str] = SEEN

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
        """Record in ``ledger`` each file the run produced or removed, as made from the files it read. One that is kept or
        unverified is not recorded."""
        runs = self.run.runs
        reads = [o.path for o in self.outcomes if "read" in runs._verbs[o.port]]
        for o in self.outcomes:
            if isinstance(o, Produced) or (
                isinstance(o, Observed)
                and runs._verbs[o.port] & _CHANGES
                and o.change == "removed"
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
    each file, and still stood; and so, back through the history, for the runs that
    wrote what they read. Only `History.gather` gives one.

    That the runs given are all there are is the caller's to say. So is that what
    a run said it keeps is up to date."""

    outcomes: tuple[Settled[Q], ...]
    receipts: tuple[Receipt, ...]
    assumptions: frozenset[str] = SEEN
    port: str | None = None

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

    def since(
        self,
        receipt: Receipt,
        *,
        ports: Iterable[PathExpr[Any, Any, Any] | str] | None = None,
    ) -> Standing:
        """Whether what the receipt says is still so: the runs that may have
        changed its files since it was taken, or added to a family that it
        speaks for. Pass ``ports`` (expressions or port names) to ask only
        about a subset of the receipt's ports."""
        known = receipt.run.runs.step.paths
        if ports is None:
            selected: Iterable[str] = known
        else:
            names: list[str] = []
            for p in ports:
                name = p if isinstance(p, str) else receipt.run.runs._names(p)
                if name not in known:
                    raise KeyError(f"{receipt.run.runs.step!r} has no port {name!r}")
                names.append(name)
            selected = names
        return Standing(
            receipt, self._since(receipt, dict.fromkeys(selected, _CHANGES), self._now())
        )

    def _now(self) -> dict[int, _Event]:
        """The events as they are, copied: later ones do not alter an answer."""
        with self._lock:
            return {k: replace(e) for k, e in self._events.items()}

    def _since(
        self,
        receipt: Receipt,
        ports: Mapping[str, frozenset[str]],
        events: dict[int, _Event],
    ) -> tuple[Doubt, ...]:
        """The doubts about ``ports``, each for the changes given with it."""
        mine = events.get(id(receipt.run))
        if mine is None or mine.sealing is None:
            raise UnsettledError(f"{receipt.run!r} is not of this history")
        if receipt.run._receipt is not receipt:
            raise UnsettledError(f"not the receipt that {receipt.run!r} was given")
        later = [
            e.run
            for e in events.values()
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
        `Runs.enter`: which runs make up the whole is the caller's to say, and
        none at all is refused.

        Raises `UnsettledError` if of one of them, the last time it ran,

        - it was not entered, is not over or did not succeed;
        - it may have left out files of a family that it read, or of ``port``
          (`Receipt.unsearched`);
        - a file of ``port``, or one that it read, is `Unverified`;
        - a run since may have changed its files of ``port``, or written what it
          read. (That an input was deleted since takes nothing from an output.)
        - what it read was written by a run of which the second or third is so,
          or may have been left there by one that did not succeed; and so on
          back. A file that a run said it keeps is taken at its word."""
        name = runs._names(port)
        asked = [runs._env(mapping, {}) for mapping in of]
        if not asked:
            raise ValueError("gather: no runs were given")
        with self._lock:
            latest = dict(self._latest)
        events = self._now()
        ports = dict.fromkeys(runs._inputs(), _PUTS) | {name: _CHANGES}
        out: list[Settled[Q]] = []
        receipts: list[Receipt] = []
        wrong: list[str] = []
        seen = set()
        for env in asked:
            at = _identity(runs, env)
            if at in seen:
                continue
            seen.add(at)
            run = latest.get(at)
            key = ", ".join(f"{k}={env[k]!r}" for k in sorted(runs.key))
            if run is None:
                wrong.append(f"<Run {key}: not entered>")
                continue
            if any(not _alike(run.bindings[k], v) for k, v in env.items()):
                wrong.append(f"<Run {key}: not entered>, but {run!r}")
                continue
            receipt = run._receipt
            if receipt is None or run._state != "sealed":
                wrong.append(repr(run))
            elif why := _flaw(receipt, ports):
                wrong.append(f"{run!r}, {why}")
            elif doubts := self._since(receipt, ports, events):
                d = doubts[0]
                wrong.append(f"{run!r}, whose {d.port} {d.by!r} may have changed")
            else:
                receipts.append(receipt)
                out.extend(cast("Settled[Q]", o) for o in receipt.all(port))
        if not wrong:
            wrong = _origins(receipts, events, frozenset({name}))
        if wrong:
            more = f", and {len(wrong) - 3} more" if wrong[3:] else ""
            raise UnsettledError(f"{name} is not whole: {', '.join(wrong[:3])}{more}")
        return Whole(tuple(out), tuple(receipts), port=name)


def _flaw(receipt: Receipt, ports: Iterable[str]) -> str:
    """What a receipt does not vouch for of ``ports``, or nothing."""
    ports = set(ports)
    if missed := receipt.unsearched & ports:
        return f"which may have left files of {sorted(missed)}"
    for o in receipt.outcomes:
        if o.port in ports and isinstance(o, Unverified):
            return f"whose {o.path} is unverified: {o.why}"
    return ""


def _origins(
    receipts: list[Receipt],
    events: dict[int, _Event],
    target_ports: frozenset[str],
) -> list[str]:
    """What is wrong with the runs that wrote what these runs read (and what
    they added to on the gathered/depended-on ``target_ports``), as far back as
    the history goes."""
    wrote: dict[Path, list[tuple[int, Path, Receipt]]] = {}
    # Runs that may have written a file and do not say so, and all that may.
    loose: list[tuple[_Event, list[str], list[str]]] = []
    for e in events.values():
        run = e.run
        if e.began is None:
            continue
        r = run._receipt if run._state == "sealed" else None
        puts = run.runs._changers(_PUTS)
        quiet = puts
        if r is not None and e.end is not None:
            quiet = [q for q in puts if q in r.unsearched]
            for o in r.outcomes:
                if o.port in puts and o.change != "absent" and o.change != "removed":
                    np = _norm_path(o.path)
                    # A directory that is read was written by all that is in it.
                    for at in (np, *np.parents):
                        wrote.setdefault(at, []).append((e.end, np, r))
        if puts:
            loose.append((e, quiet, puts))
    wrong: list[str] = []
    checked: dict[int, set[str]] = {id(r): set(target_ports) for r in receipts}
    todo: list[tuple[Receipt, Receipt, frozenset[str]]] = [
        (r, r, target_ports) for r in receipts
    ]
    while todo:
        r, first, scoped_ports = todo.pop()
        mine = events[id(r.run)]
        until, sealing = mine.end or 0, mine.sealing or 0
        inputs = r.run.runs._inputs()
        for o in r.outcomes:
            # A non-`makes` output that was added to is an input only for the
            # port being gathered or depended on, so a shared append-only
            # manifest does not poison gather() on a disjoint per-key port.
            added = (
                o.port in scoped_ports
                and r.run.runs._outputs(o.port)
                and not r.run.runs._makes(o.port)
                and o.change not in ("absent", "created")
                and not isinstance(o, Retained)
            )
            if o.port not in inputs and not added:
                continue
            np = _norm_path(o.path)
            last: dict[Path, tuple[int, Receipt]] = {}
            above = [x for p in np.parents for x in wrote.get(p, ()) if x[1] == p]
            for end, path, by in (*wrote.get(np, ()), *above):
                if end < until and end > last.get(path, (0, None))[0]:
                    last[path] = end, by
            newest = last.get(np, (0, None))[0]
            for e, quiet, puts in loose:
                if e is mine or e.entered > until or (e.end and e.end < newest):
                    continue
                y = e.run
                over = e.end is not None and e.end < sealing
                if any(
                    _may_touch(r.run, o.port, y, q) and _reaches(y, q, np)
                    for q in (quiet if over else puts)
                ):
                    wrong.append(
                        f"{first.run!r}, for which {y!r} may have left {o.path}"
                    )
                    break
            for _, by in last.values():
                # Asked each time: another file of a run seen before may be worse.
                by_ports = frozenset(
                    x.port for x in by.outcomes if _norm_path(x.path) in last
                )
                why = _flaw(by, by_ports)
                if not why:
                    already = checked.get(id(by))
                    if already is None:
                        why = _flaw(by, by.run.runs._inputs())
                        checked[id(by)] = set(by_ports)
                        todo.append((by, first, by_ports))
                    elif new_ports := by_ports - already:
                        already.update(new_ports)
                        todo.append((by, first, frozenset(new_ports)))
                if why:
                    wrong.append(f"{first.run!r}, which rests on {by.run!r}, {why}")
    return wrong


def _identity(runs: Runs, env: Mapping[str, Any]) -> Any:
    """Exact run identity matching `_alike`: (type, repr) per binding so
    1, 1.0, True and '1' never overwrite each other or substitute in `gather`."""
    return runs, tuple((n, type(env[n]), repr(env[n])) for n in sorted(env))


def _alike(v: Any, w: Any) -> bool:
    return type(v) is type(w) and v == w and repr(v) == repr(w)


def _norm_leading_double_slash(expr: PathExpr[Any, Any, Any]) -> PathExpr[Any, Any, Any]:
    """Treat leading ``//`` as touching ``/`` on the same remainder inside
    `successor` (Linux resolves both alike), without changing `wend.relate`'s
    POSIX contract."""
    if isinstance(expr.head, Root) and expr.head.anchor == "//":
        return PathExpr(Root("/"), expr.parts)
    return expr


def _norm_path(path: Path) -> Path:
    s = str(path)
    if s.startswith("//") and not s.startswith("///"):
        return Path(s[1:])
    return path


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
    a = _norm_leading_double_slash(P(str(path)))
    b = _norm_leading_double_slash(y._bound.paths[q])
    return not _never(relate(a, b, shared=False, builtin_values=True))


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
        a = _norm_leading_double_slash(x.runs.step.paths[p])
        b = _norm_leading_double_slash(y.runs.step.paths[q])
        known[at] = _never(relate_runs(a, b, Same(*same), *(Differ(n) for n in apart)))
    if known[at]:
        return False
    a = _norm_leading_double_slash(x._bound.paths[p])
    b = _norm_leading_double_slash(y._bound.paths[q])
    return not _never(relate(a, b, shared=False, builtin_values=True))


def _never(r: Any) -> bool:
    return r.same == r.inside == r.contains == "never"

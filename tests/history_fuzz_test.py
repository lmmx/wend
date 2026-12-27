"""`wend.history` against a record of what really happened.

Random runs of seven steps over one small lake: overlapping, failing, killed with their
process, half-reading, keeping, and now and then a write by nobody that the history knows.
Beside it goes a record of every write, by whom and from what, which the history never
sees. What it then says is held to that record, by the numbering of docs/SEMANTICS.md §16.
"""

from __future__ import annotations

import contextlib
import random
import sys
import time
from collections import Counter
from collections.abc import Set
from contextlib import AbstractContextManager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pytest

from wend import Creatable, Exists, File, P, Param, Readable, Step, Writable
from wend.errors import WendError
from wend.history import (
    History,
    Produced,
    Retained,
    Run,
    Runs,
    UnsettledError,
    Unverified,
)


root, f = Param("root"), Param("f")


def at(d: str) -> Any:
    return P(root) / d / f


def reads(d: str) -> Any:
    return at(d).requires(File, Exists, Readable)


def makes(d: str) -> Any:
    return at(d).ensures(File, Exists)


def step(**ports: Any) -> Runs:
    partial = ["i"] if "sample" in ports else []
    ports.pop("sample", None)
    return Runs(Step(**ports), key=[], open=["f"], partial=partial)


STEPS = {
    "ab": step(i=reads("a"), o=makes("b"), p=at("c").requires(Creatable)),
    "sample": step(i=reads("a"), o=makes("b"), sample=True),
    "bc": step(i=reads("b"), o=makes("c")),
    "bcd": step(i=reads("b"), j=reads("c"), o=makes("d")),
    "add": step(
        i=reads("a"),
        o=at("c").requires(File, Exists, Writable).ensures(File, Exists),
    ),
    "de": step(i=reads("d"), o=makes("e")),
    "resample": step(i=reads("b"), o=makes("d"), sample=True),
}


def folder(runs: Runs, port: str) -> str:
    return runs.step.paths[port].pattern.split("/")[1]


@dataclass
class Truth:
    """What is in a file: by which write of which run; whether it is of less than all it
    should be of; and whether its writer failed, or was nobody the history knows."""

    number: int
    writer: int
    part: bool
    failed: bool = False


@dataclass
class Live:
    name: str
    context: AbstractContextManager[Run]
    run: Run
    number: int
    wrote: list[Path] = field(default_factory=list)
    read: dict[Path, int] | None = None
    part: bool = False  # by what it read
    before: dict[Path, Truth] = field(default_factory=dict)  # and it added to

    def of_part(self, kept: Set[Path] = frozenset()) -> bool:
        """Whether it had less than all. Its caller vouches for what a failure left in
        a file that it keeps, and for nothing else that was there."""
        return self.part or any(
            t.part and not (t.failed and path in kept)
            for path, t in self.before.items()
        )


class World:
    def __init__(self, d: Path, seed: int) -> None:
        self.d, self.r = d, random.Random(seed)
        self.truth: dict[Path, Truth] = {}
        self.writes = self.entered = 0
        self.counts: Counter[str] = Counter()
        self.live: list[Live] = []
        self.killed: list[Live] = []  # kept, or closing them would end them
        self.last: dict[str, Live] = {}
        self.many, self.kept_log = seed % 4 >= 2, seed % 2 == 0
        self.log = d / "log.jsonl"
        self.history = self.opened()
        for where in "abc":
            for name in "12":
                if self.r.random() < 0.6:
                    self.write(d / where / name, 0, False)
        time.sleep(0.022)

    def opened(self) -> History:
        if self.kept_log:
            return History.open(self.log, *STEPS.values())
        return History()

    def write(self, path: Path, writer: int, part: bool, failed: bool = False) -> None:
        self.writes += 1
        path.parent.mkdir(exist_ok=True)
        path.write_text("v" * self.writes)
        self.truth[path] = Truth(self.writes, writer, part, failed)

    def files(self, where: str) -> list[Path]:
        x = self.d / where
        return sorted(x.iterdir()) if x.is_dir() else []

    # -- what happens --

    def enter(self) -> None:
        name = self.r.choice(list(STEPS))
        context = STEPS[name].enter(root=self.d, history=self.history)
        try:
            run = context.__enter__()
        except WendError:
            return
        self.entered += 1
        x = Live(name, context, run, self.entered)
        self.live.append(x)
        self.last[name] = x

    def leave(self) -> None:
        x = self.live.pop(self.r.randrange(len(self.live)))
        try:
            self.reads(x)
            self.makes(x)
            if self.r.random() < 0.12:
                raise RuntimeError
        except (RuntimeError, WendError) as e:
            self.failed(x)
            with pytest.raises((RuntimeError, WendError)):
                x.context.__exit__(type(e), e, e.__traceback__)
                raise RuntimeError from e
            self.counts["failed"] += 1
            return
        try:
            x.context.__exit__(None, None, None)
        except WendError:
            self.counts["refused"] += 1
            self.failed(x)
            return
        self.sealed(x)

    def failed(self, x: Live) -> None:
        for path in x.wrote:
            if self.truth[path].writer == x.number:
                self.truth[path].part = self.truth[path].failed = True

    def reads(self, x: Live) -> None:
        if x.read is not None:
            return
        runs, x.read = STEPS[x.name], {}
        for port, e in runs.step.paths.items():
            if port not in "ij":
                continue
            files = self.files(folder(runs, port))
            if port in runs.partial:
                files, x.part = files[:1], True
            for path in files:
                x.run.at(e, f=path.name)
                x.read[path] = self.truth[path].number
                x.part |= self.truth[path].part

    def makes(self, x: Live) -> None:
        runs = STEPS[x.name]
        for port, e in runs.step.paths.items():
            if port not in "op":
                continue
            files = self.files(folder(runs, port))
            if x.name == "add":  # each holds what was there before
                x.before = {path: replace(self.truth[path]) for path in files}
            else:
                files.append(self.d / folder(runs, port) / self.r.choice("12"))
            for path in dict.fromkeys(files):
                if early := self.r.random() < 0.5:
                    x.run.at(e, f=path.name)
                if self.r.random() < 0.65 or not path.exists():
                    self.write(path, x.number, x.of_part())
                    x.wrote.append(path)
                if self.r.random() < 0.15:
                    x.run.keep(e, f=path.name)
                elif not early:
                    x.run.at(e, f=path.name)

    def sealed(self, x: Live) -> None:
        self.counts["sealed"] += 1
        runs, receipt = STEPS[x.name], x.run.receipt
        for port, e in runs.step.paths.items():
            if port not in receipt.unsearched:
                named = {o.path for o in receipt.all(e)}
                assert named >= set(self.files(folder(runs, port))), ("T3", port)
        doubtful = any(
            isinstance(o, Unverified) and o.port in "ij" for o in receipt.outcomes
        )
        kept = {o.path for o in receipt.outcomes if isinstance(o, Retained)}
        for o in receipt.outcomes:
            if o.port not in "op" or not o.path.exists():
                continue
            self.counts[type(o).__name__] += 1
            truth = self.truth[o.path]
            if isinstance(o, Produced):
                assert truth.writer == x.number, ("T1", o)
                truth.part = x.of_part(kept)
            elif isinstance(o, Retained):
                assert truth.writer != x.number, ("T2", o)
                truth.part = x.of_part(kept) or (truth.part and not truth.failed)
            else:
                truth.part = True
            truth.part |= doubtful
            truth.failed = False

    def restart(self) -> None:
        """The process is killed with what it had open, and another takes over."""
        self.history.close()
        for x in self.live:
            with contextlib.suppress(WendError):
                self.reads(x)
                self.makes(x)
            self.failed(x)
        self.killed += self.live
        self.live = []
        self.history = self.opened()
        self.counts["restarted"] += 1

    def meddle(self) -> None:
        """Nobody that the history knows writes a file, or adds one."""
        path = self.d / self.r.choice("abcde") / self.r.choice("123")
        # A file that no run wrote is taken as it is found, whoever wrote it.
        known = path in self.truth and self.truth[path].writer > 0
        self.write(path, -1 if known else 0, part=known, failed=known)
        self.counts["meddled"] += 1

    # -- what is said of it --

    def ask(self) -> None:
        for name, runs in STEPS.items():
            for port, e in runs.step.paths.items():
                if port not in "op":
                    continue
                try:
                    whole = self.history.gather(runs, e, [{"root": self.d}])
                except UnsettledError:
                    self.counts["not whole"] += 1
                    continue
                self.counts["whole"] += 1
                there = {o.path for o in whole if o.path.exists()}
                assert there == set(self.files(folder(runs, port))), ("T6", name)
                read = self.last[name].read or {}
                for path, number in read.items():
                    assert self.truth[path].number == number, ("T6 inputs", name)
                for i in "ij":
                    if i in runs.step.paths:
                        files = set(self.files(folder(runs, i)))
                        assert read.keys() >= files, ("T6 all inputs", name)
                for path in there:
                    assert not self.truth[path].part, ("T7", name, port, path.name)


def play(d: Path, seed: int, steps: int = 30) -> Counter[str]:
    w = World(d, seed)
    for _ in range(steps):
        if w.r.random() < 0.5:
            time.sleep(0.022)
        x = w.r.random()
        if x < 0.5 and len(w.live) < (3 if w.many else 1):
            w.enter()
        elif x < 0.6 and w.live:
            with contextlib.suppress(WendError):
                w.reads(w.r.choice(w.live))
        elif x < 0.94 and w.live:
            w.leave()
        elif x < 0.965 and w.kept_log:
            w.restart()
        elif x >= 0.965 and not w.live:  # or the run open would take it for its own
            w.meddle()
        w.ask()
    w.history.close()
    return w.counts


def test_what_is_said_is_so(tmp_path: Path) -> None:
    counts: Counter[str] = Counter()
    for seed in range(40):
        (tmp_path / str(seed)).mkdir()
        counts += play(tmp_path / str(seed), seed)
    # The worlds hold enough of each kind for the assertions to mean something.
    for kind in ("whole", "sealed", "Retained", "Unverified", "restarted", "meddled"):
        assert counts[kind] >= 5, counts


if __name__ == "__main__":  # python tests/history_fuzz_test.py 0 2000
    import tempfile

    total: Counter[str] = Counter()
    for seed in range(int(sys.argv[1]), int(sys.argv[2])):
        with tempfile.TemporaryDirectory() as d:
            try:
                total += play(Path(d), seed)
            except AssertionError as e:
                print(seed, e)
                total["WRONG"] += 1
    print(dict(total))

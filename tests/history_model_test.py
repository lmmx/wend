"""Runs of twelve steps on the disk, recorded with every verdict that `wend.history`
gave, and replayed by `history_model`, which shares no code with it."""

from __future__ import annotations

import contextlib
import itertools
import random
import time
from pathlib import Path
from typing import Any

import history_model

from wend import (
    Absent,
    Creatable,
    Dir,
    Exists,
    File,
    Listable,
    P,
    Param,
    Readable,
    Step,
    T,
    Writable,
)
from wend import history as subject
from wend.errors import ConditionError
from wend.history import History, Run, Runs, UnsettledError


root, k, p = Param("root"), Param("k", type=int), Param("p", type=int)
MID = P(root) / "mid" / T(t"p{p}") / T(t"{k}.csv")
src = (P(root) / "in" / T(t"{k}.csv")).requires(File, Exists, Readable)
part, mid = MID.requires(File, Exists, Readable), MID.ensures(File, Exists)
out, some, loose = (
    (P(root) / d / T(t"{p}.csv")).ensures(File, Exists)
    for d in ("out", "some", "loose")
)
eaten = MID.requires(File, Exists, Readable).ensures(Absent)
folder = (P(root) / "mid" / T(t"p{p}")).requires(Dir, Exists, Listable)
note = (P(root) / "log").requires(File, Exists, Writable).ensures(File, Exists)
done = (P(root) / "some" / T(t"{p}.csv")).requires(File, Exists, Readable)
page, copy = (
    (P(root) / d / T(t"{p}.csv")).ensures(File, Exists) for d in ("page", "copy")
)
M, N_ = P(root) / "m" / T(t"{k}.csv"), P(root) / "n" / T(t"{k}.csv")
one, two, more = M.ensures(File, Exists), N_.requires(Creatable), M.requires(Writable)
one_, two_ = (e.requires(File, Exists, Readable) for e in (M, N_))
both = (P(root) / "o" / T(t"{k}.csv")).ensures(File, Exists)
STEPS = {
    "split": Runs(Step(src=src, out=mid), key=["k"], open=["p"]),
    "join": Runs(Step(src=part, out=out), key=["p"], open=["k"]),
    "sample": Runs(Step(src=part, out=some), key=["p"], open=["k"], partial=["src"]),
    "eat": Runs(Step(src=eaten, out=out), key=["p"], open=["k"]),
    "list": Runs(Step(src=folder, out=page), key=["p"]),
    "note": Runs(Step(src=part, out=note), key=["p"], open=["k"]),
    "copy": Runs(Step(src=done, out=copy), key=["p"]),
    "two": Runs(Step(src=src, one=one, out=two), key=["k"]),
    "add": Runs(Step(out=more), key=["k"]),
    "both": Runs(Step(one=one_, two=two_, out=both), key=["k"]),
    "drop": Runs(Step(old=MID.ensures(Absent)), key=["k", "p"]),
    "loose": Runs(Step(src=src, out=loose), key=["k"], open=["p"]),
}
N = 3
OF = dict.fromkeys(("split", "add", "both"), ("k", "out")) | dict.fromkeys(
    ("join", "sample", "eat", "list", "note", "copy"), ("p", "out")
)


class Recorder:
    def __init__(self, at: Path, rnd: random.Random) -> None:
        self.at, self.rnd, self.zero = at, rnd, time.time_ns()
        self.history, self.events = History(), []
        self.ids: dict[int, int] = {}
        self.runs: list[tuple[str, Run]] = []
        self.looks: dict[Path, Any] = {}
        self.listed: dict[tuple[int, str], Any] = {}

    def rel(self, path: Path) -> str:
        return str(Path(path).relative_to(self.at))

    def look(self, x: Any) -> Any:
        """One file's device and inode as one number, and times from the start."""
        if not x:
            return x if x is None else []
        dev, ino, size, mtime, ctime = x
        return [f"{dev}:{ino}", size, mtime - self.zero, ctime - self.zero]

    def key(self, runs: Runs, b: Any) -> str:
        return ",".join(str(b[n]) for n in sorted(runs.key))

    def enter(self, name: str, b: dict[str, int]) -> Any:
        runs = STEPS[name]
        cm = runs.enter(root=self.at, history=self.history, **b)
        run = cm.__enter__()
        self.ids[id(run)] = len(self.runs)
        self.runs.append((name, run))
        ports = {}
        for q, e in runs.step.paths.items():
            bound = run._bound.paths[q]
            free = sorted(bound.param_names)
            files = [
                self.rel(bound.render(dict(zip(free, v))))
                for v in itertools.product(range(N), repeat=len(free))
            ]
            ports[q] = {
                "files": files,
                "verbs": sorted(runs._verbs[q]),
                "needs": q in runs._inputs(),
                "makes": runs._makes(q),
                "searched": runs._settled(q) or q in run._searched,
            }
        found = {
            q: {self.rel(f): self.look(x) for f, x in at.items()}
            for q, (_, at) in run._found.items()
        }
        self.events.append(
            {"do": "enter", "run": self.ids[id(run)], "step": name,
             "key": self.key(runs, b), "ports": ports, "found": found}
        )  # fmt: skip
        return cm, run

    def exit(self, name: str, cm: Any, run: Run, fail: bool) -> None:
        self.looks.clear()
        self.listed.clear()
        with contextlib.suppress(ConditionError, ZeroDivisionError):
            cm.__exit__(*((ZeroDivisionError, ZeroDivisionError(), None) if fail
                          else (None, None, None)))  # fmt: skip
        named = [
            {"port": n.port, "file": self.rel(f), "keep": n.keep,
             "folder": f.is_dir(),
             "before": self.look(n.before), "since": n.since - self.zero,
             "after": self.look(self.looks.get(f, subject._look(f)))}
            for (_, f), n in run._files.items()
        ]  # fmt: skip
        listing = {}
        for q in run.runs.step.paths:
            if run.runs._settled(q):  # the one file it has is always named
                listing[q] = []
            elif q in run._searched:
                listing[q] = sorted(map(self.rel, run._search(q) or ()))
        event = {"do": "exit", "run": self.ids[id(run)], "raised": fail, "named": named,
                 "listing": listing, "sealed": run.state == "sealed"}  # fmt: skip
        if run.state == "sealed":
            event["endings"] = [
                [o.port, self.rel(o.path), type(o).__name__.lower()]
                for o in run.receipt.outcomes
            ]
            event["unsearched"] = sorted(run.receipt.unsearched)
        self.events.append(event)

    def ask(self) -> None:
        rnd = self.rnd
        done = [run for _, run in self.runs if run.state == "sealed"]
        for run in rnd.sample(done, min(3, len(done))):
            doubts = self.history.since(run.receipt).doubts
            self.events.append(
                {"do": "since", "run": self.ids[id(run)],
                 "doubts": sorted([d.port, self.ids[id(d.by)], d.by_port] for d in doubts)}
            )  # fmt: skip
        name = rnd.choice(sorted(OF))
        by, port = OF[name]
        of = sorted(rnd.sample(range(N), rnd.randint(1, 2)))
        e = STEPS[name].step.paths[port]
        try:
            whole = self.history.gather(
                STEPS[name], e, of=[{"root": self.at, by: n} for n in of]
            )
            files = sorted(self.rel(o.path) for o in whole)
        except UnsettledError:
            files = None
        self.events.append({"do": "gather", "step": name, "port": port,
                            "of": [str(n) for n in of], "files": files})  # fmt: skip


def put(path: Path, rnd: random.Random) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x" * rnd.randint(1, 2))


def record(at: Path, rnd: random.Random) -> list[dict]:
    r, live = Recorder(at, rnd), []
    for n in range(N):
        put(at / "in" / f"{n}.csv", rnd)
    put(at / "log", rnd)
    chosen = sorted(STEPS)
    if rnd.random() < 0.3:
        chosen = ["add", "both", "two"]
    real = subject._look

    def look(path: Path) -> Any:
        x = r.looks[Path(path)] = real(path)
        return x

    subject._look = look
    try:
        for _ in range(60):
            roll = rnd.random()
            if roll < 0.06:
                time.sleep(0.03)
            elif roll < 0.35 and len(live) < 3:
                name = rnd.choice(chosen)
                b = {n: rnd.randrange(N) for n in STEPS[name].key}
                with contextlib.suppress(UnsettledError, ConditionError):
                    live.append((name, *r.enter(name, b)))
            elif roll < 0.8 and live:
                name, _, run = rnd.choice(live)
                q = rnd.choice(sorted(run.runs.step.paths))
                e, x = run._bound.paths[q], {n: rnd.randrange(N) for n in run.runs.open}
                path = Path(e.render(x))
                gone = "delete" in run.runs._verbs[q]
                if gone and not run.runs._inputs() & {q}:
                    path.unlink(missing_ok=True)
                    continue
                port = run.runs.step.paths[q]
                keep = (
                    q in run.runs._changers(subject._PUTS)
                    and path.exists()
                    and rnd.random() < 0.4
                )
                if (
                    q in run.runs._changers(subject._PUTS)
                    and not keep
                    and rnd.random() < 0.9
                ):
                    put(path, rnd)
                aside = (
                    path.with_name("aside")
                    if q in run.runs._changers(subject._PUTS) and rnd.random() < 0.1
                    else None
                )
                if aside and path.exists():
                    path.rename(aside)
                x = {n: v for n, v in x.items() if n in e.param_names}
                with contextlib.suppress(ValueError, ConditionError):
                    if keep:
                        run.keep(port, x)
                    elif x and rnd.random() < 0.95:
                        run.at(port, x)
                if aside and aside.exists():
                    aside.rename(path)
                if gone:
                    path.unlink(missing_ok=True)
            elif live:
                name, cm, run = live.pop(rnd.randrange(len(live)))
                r.exit(name, cm, run, rnd.random() < 0.1)
            r.ask()
    finally:
        subject._look = real
        for _, cm, _ in live:
            with contextlib.suppress(ZeroDivisionError):
                cm.__exit__(ZeroDivisionError, ZeroDivisionError(), None)
    return r.events


def test_every_verdict_is_the_models(tmp_path: Path) -> None:
    total: dict[str, int] = {}
    for seed in range(60):
        at = tmp_path / str(seed)
        at.mkdir()
        events = record(at, random.Random(seed))
        for k, v in history_model.replay({"id": seed, "events": events}).items():
            total[k] = total.get(k, 0) + v
    for kind in ("whole", "stands", "produced", "retained", "unverified"):
        assert total.get(kind, 0) >= 3, total


def test_the_model_holds_the_theorems() -> None:
    kept = history_model.worlds(150)
    assert not kept["false"], kept
    assert kept["whole"] > 100
    for assumption in ("closed world", "effects end with the run", "declared effects"):
        broken = history_model.worlds(150, assumption)["false"]
        assert broken, f"nothing fails without {assumption!r}"

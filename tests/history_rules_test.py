"""The rules of `wend.history` over finite sets, with no path, file or wend in them:
docs/SEMANTICS.md §16 as a program. Rule numbers are its.

    python tests/history_rules_test.py 2000    # hold T1 to T7 against random worlds

`history_replay_test` replays recorded runs of wend against it, and compares every
verdict. It imports nothing of wend, so another model, in Lean say, can take its place.
"""

import random
import sys
from dataclasses import dataclass, field


TICK, COARSE = 20_000_000, 2_000_000_000
CHANGES, PUTS = {"create", "write", "delete"}, {"create", "write"}
type Look = (
    list | None
)  # None: nothing there. []: hidden. Else [file, size, mtime, ctime]


# -- one file: R1, R2 ----------------------------------------------------------


def change(before: Look, after: Look, since: int) -> str:  # R1
    if before is None:
        return "absent" if after is None else "created"
    if after is None:
        return "removed"
    if not before or not after:
        return "unknown"
    if before[:3] != after[:3]:
        return "changed"
    if before[3] != after[3]:
        return "unknown"
    whole = after[2] % 10**9 == 0 == after[3] % 10**9
    recent = after[3] >= since - (COARSE if whole else TICK)
    return "unknown" if recent else "unchanged"


def ending(port: Port, reads: bool, n: dict, after: Look, how: str, by: bool,
           within: bool) -> str:  # R2  # fmt: skip
    folder = after is not None and n.get("folder", False)
    if not port.verbs & PUTS:
        hidden = how == "unknown" or folder
        return "unverified" if by and (hidden if reads else how == "removed") else "observed"  # fmt: skip
    if folder and n["before"] and n["before"][0] == (after or [None])[0]:
        return "retained" if n["keep"] and not by and not within else "unverified"
    if n["keep"]:
        return {"unchanged": "retained", "unknown": "unverified"}.get(how, "refused")
    if how in ("created", "changed"):
        return "unverified" if by else "produced"
    if how in ("absent", "removed"):
        return "unverified" if by and how == "removed" else "observed"
    return "refused" if how == "unchanged" and port.makes else "unverified"


# -- one run: R3, R4 -----------------------------------------------------------


@dataclass
class Port:
    files: set[str]  # every file the port may name, in this run
    verbs: set[str]
    needs: bool  # it is an input: it has to be there at the entry
    makes: bool  # it says that it makes its files, every time
    searched: bool  # the run looks for files of it that it has not named


@dataclass
class Run:
    id: int
    key: str
    step: str
    ports: dict[str, Port]
    entered: int
    found: dict[str, dict[str, Look]] = field(default_factory=dict)
    named: dict[tuple[str, str], dict] = field(default_factory=dict)
    began: int | None = None
    sealing: int | None = None
    end: int | None = None
    endings: dict[tuple[str, str], str] | None = None
    after: dict[tuple[str, str], Look] = field(default_factory=dict)
    wrote: set[str] = field(default_factory=set)  # outputs named, and there
    there: set[tuple[str, str]] = field(default_factory=set)

    @property
    def unsearched(self) -> set[str]:
        return {p for p, x in self.ports.items() if not x.searched}

    def only_reads(self, p: str) -> bool:
        return not any(may(self, f) for f in self.ports[p].files)


def touch(f: str, g: str) -> bool:
    """One is the other, or a directory that it is in."""
    return f == g or f.startswith(g + "/") or g.startswith(f + "/")


def may(y: Run, f: str, how: set[str] = CHANGES) -> list[str]:
    """The ports by which ``y`` may change ``f``."""
    return [
        q
        for q, x in y.ports.items()
        if x.verbs & how and any(touch(f, g) for g in x.files)
    ]


class History:
    """R5 to R8: the runs in order."""

    def __init__(self) -> None:
        self.runs: dict[int, Run] = {}
        self.latest: dict[tuple[str, str], int] = {}
        self.clock = 0

    def tick(self) -> int:
        self.clock += 1
        return self.clock

    def seal(self, x: Run, looks: dict, listing: dict[str, list | None]) -> bool:
        """R3, R4. ``looks`` has every named file at the exit; ``listing`` every
        searched port, None where a directory could not be read."""
        others = [
            y for y in self.runs.values()
            if y is not x and y.began and (y.end is None or y.end > x.entered)
        ]  # fmt: skip
        ends = {}
        for (p, f), n in x.named.items():
            after = looks[p, f]
            port = x.ports[p]
            if (
                port.makes
                and after is None
                or "delete" in port.verbs
                and after is not None
            ):
                return False
            if x.only_reads(p) and n["before"] != after:
                return False
            how = change(n["before"], after, n["since"])
            by = any(may(y, f) for y in others)
            within = any(q != p for q in may(x, f))
            ends[p, f] = ending(port, x.only_reads(p), n, after, how, by, within)
        if "refused" in ends.values():
            return False
        for p, port in x.ports.items():
            if not port.searched:
                continue
            named = {f for q, f in x.named if q == p}
            if listing[p] is None or set(listing[p]) - named:
                return False
            if (port.needs or x.only_reads(p)) and set(x.found.get(p, ())) - named:
                return False
        x.endings = ends
        x.after = looks
        x.there = {at for at, after in looks.items() if after is not None}
        x.wrote = {f for (p, f), after in looks.items()
                   if x.ports[p].verbs & PUTS and after is not None}  # fmt: skip
        return True

    def doubts(self, x: Run, ports: dict[str, set[str]]) -> set[tuple[str, int, str]]:
        """R6: of a searched port any file it may name, otherwise those named."""
        assert x.endings is not None and x.sealing is not None
        out = set()
        for p, how in ports.items():
            port = x.ports[p]
            of = port.files if port.searched else {f for q, f in x.endings if q == p}
            for y in self.runs.values():
                if y is not x and y.began and (y.end is None or y.end > x.sealing):
                    out |= {(p, y.id, q) for f in of for q in may(y, f, how)}
        return out

    def since(self, x: Run) -> set[tuple[str, int, str]]:
        return self.doubts(x, dict.fromkeys(x.ports, CHANGES))

    def gather(self, step: str, port: str, of: list[str]) -> list[str] | None:  # R7
        out, whole = [], []
        if not of:
            return None
        for key in of:
            if (i := self.latest.get((step, key))) is None:
                return None
            x = self.runs[i]
            if x.endings is None:
                return None
            ports = {p: PUTS for p, q in x.ports.items() if q.needs}
            ports[port] = CHANGES
            if self.flaw(x, set(ports)) or self.doubts(x, ports):
                return None
            whole.append(x)
            out += [f for p, f in x.endings if p == port and (p, f) in x.there]
        return sorted(out) if self.rests(whole, port) else None

    def flaw(self, x: Run, ports: set[str]) -> bool:
        ends = {e for (p, _), e in (x.endings or {}).items() if p in ports}
        return bool(x.unsearched & ports) or "unverified" in ends

    def rests(self, whole: list[Run], target: str) -> bool:  # R7.5
        asked: dict[int, set[str]] = {x.id: {target} for x in whole}
        todo = [(x, {target}) for x in whole]
        while todo:
            x, scope = todo.pop()
            for p, port in x.ports.items():
                if port.needs and self.unfinished(x, port):
                    return False
            for (p, f), end in (x.endings or {}).items():
                port, kept = x.ports[p], end == "retained"
                held = x.named[p, f]["before"] is not None and p in scope
                added = held and port.verbs & PUTS and (kept or not port.makes)
                if not port.needs and not added:
                    continue
                last: dict[str, tuple[int, Run]] = {}
                loose = []
                for y in self.runs.values():
                    if y is x or not (y.began and x.end and y.entered < x.end):
                        continue
                    if not y.end or y.end > (x.sealing or 0):
                        if may(y, f, PUTS):  # not over when x was
                            return False
                    for g in y.wrote if y.end and y.end < x.end else ():
                        if touch(f, g) and y.end > last.get(g, (0, None))[0]:
                            last[g] = y.end, y
                    silent = y.ports if y.endings is None else y.unsearched
                    silent = {q for q in silent if kept or not self.accounted(y, q, x)}
                    if y.end and set(may(y, f, PUTS)) & silent:
                        loose.append(y.end)
                if kept:
                    if f not in last:
                        return False
                    writer = last[f][1]
                    width = 1 if x.named[p, f]["folder"] else 3
                    before, after = x.named[p, f]["before"], x.after[p, f]
                    if not before or not after or before[:width] != after[:width]:
                        return False
                    if not any(
                        g == f
                        and writer.ports[q].verbs & PUTS
                        and how in {"produced", "retained"}
                        and writer.named[q, g]["folder"] == x.named[p, f]["folder"]
                        and (writer.after[q, g] or [])[:width] == before[:width]
                        for (q, g), how in (writer.endings or {}).items()
                    ):
                        return False
                if any(end > last.get(f, (0, None))[0] for end in loose):
                    return False
                for _, y in last.values():
                    ports = {q for q, g in y.endings or {} if g in last}
                    if self.flaw(y, ports):
                        return False
                    if y.id not in asked:
                        if self.flaw(y, {q for q, v in y.ports.items() if v.needs}):
                            return False
                    if new := ports - asked.setdefault(y.id, set()):
                        asked[y.id] |= new
                        todo.append((y, new))
        return True

    def key(self, y: Run, before: int) -> list[Run]:
        """The runs of the key of ``y`` entered before then, in order."""
        same = [z for z in self.runs.values() if (z.step, z.key) == (y.step, y.key)]
        return sorted(
            (z for z in same if z.began and z.entered < before), key=lambda z: z.entered
        )

    def unfinished(self, x: Run, port: Port) -> bool:
        """Whether the last run before ``x`` of some key that may put or delete a file of
        ``port`` did not succeed."""
        sealing = x.sealing or 0
        for y in self.runs.values():
            if y is x or not y.began or y.entered >= sealing:
                continue
            if any(may(y, f) for f in port.files):
                z = self.key(y, sealing)[-1]
                if z is not x and (z.end is None or z.endings is None):
                    return True
        return False

    def accounted(self, y: Run, q: str, x: Run) -> bool:
        """Whether a later run of its key, over before ``x`` was, looked for all of ``q``."""
        sealing = x.sealing or 0
        return any(
            z.entered > y.entered
            and z.endings is not None
            and (z.end or sealing) < sealing
            and q not in z.unsearched
            for z in self.key(y, sealing)
        )


# -- replay ----------------------------------------------------------------------


def replay(trace: dict) -> dict[str, int]:
    h, seen = History(), {}
    for n, e in enumerate(trace["events"]):
        what = e["do"]
        seen[what] = seen.get(what, 0) + 1
        where = f"trace {trace['id']}, event {n}"
        if what == "enter":
            ports = {p: Port(set(v["files"]), set(v["verbs"]), v["needs"], v["makes"], v["searched"])
                     for p, v in e["ports"].items()}  # fmt: skip
            x = h.runs[e["run"]] = Run(e["run"], e["key"], e["step"], ports, h.tick())
            x.found = e["found"]
            x.began = h.tick()
            h.latest[x.step, x.key] = x.id
        elif what == "exit":
            x = h.runs[e["run"]]
            x.named = {(m["port"], m["file"]): m for m in e["named"]}
            looks = {(m["port"], m["file"]): m["after"] for m in e["named"]}
            x.sealing = h.tick()
            ok = not e["raised"] and h.seal(x, looks, e["listing"])
            x.end = h.tick()
            assert ok == e["sealed"], (where, x)
            if ok:
                got = [[p, f, how] for (p, f), how in (x.endings or {}).items()]
                assert sorted(got) == sorted(e["endings"]), (where, got, e["endings"])
                assert x.unsearched == set(e["unsearched"]), where
                for how in e["endings"]:
                    seen[how[2]] = seen.get(how[2], 0) + 1
        elif what == "since":
            got = h.since(h.runs[e["run"]])
            assert got == set(map(tuple, e["doubts"])), (where, got, e["doubts"])
            seen["stands"] = seen.get("stands", 0) + (not got)
        else:
            got = h.gather(e["step"], e["port"], e["of"])
            assert got == e["files"], (where, got, e["files"])
            seen["whole"] = seen.get("whole", 0) + (got is not None)
    return seen


# -- the theorems, on random worlds ------------------------------------------------


@dataclass
class World:
    """What is so, which no rule is shown but through looks."""

    grain: int
    now: int = 10**10
    n: int = 0
    files: dict[str, list] = field(default_factory=dict)
    by: dict[str, int] = field(default_factory=dict)  # who wrote it last
    version: dict[str, int] = field(default_factory=dict)
    folders: dict[str, list] = field(default_factory=dict)

    def at(self) -> int:
        return self.now - self.now % self.grain

    def moved(self, f: str) -> None:
        """An entry of ``f``'s directory came or went: that is all it shows."""
        d = f.rpartition("/")[0]
        old = self.folders.get(d)
        self.folders[d] = [old[0] if old else d, 0, self.at(), self.at()]

    def write(self, f: str, by: int, rnd: random.Random) -> None:
        self.n += 1
        old = self.files.get(f)
        if old is None:
            self.moved(f)
        same = old is not None and rnd.random() < 0.7
        # In place, with a length that may be the same; or a new file put there.
        self.files[f] = [old[0] if same else self.n, rnd.randrange(2), self.at(), self.at()]  # fmt: skip
        self.by[f], self.version[f] = by, self.n

    def delete(self, f: str) -> None:
        self.n += 1
        if self.files.pop(f, None):
            self.moved(f)
        self.version[f] = self.n

    def back(self, f: str, old: list) -> None:
        """A file set aside is put back: a rename changes its ctime alone."""
        self.files[f] = [*old[:3], self.at()]
        self.moved(f)

    def seen(self, f: str) -> Look:
        return self.files.get(f) or self.folders.get(f)

    def state(self, f: str) -> list[tuple[str, int, int]]:
        """The writes that ``f`` has, and of a directory all in it, and by whom."""
        return [(g, self.version[g], self.by[g]) for g in sorted(self.version)
                if g in self.files and (g == f or g.startswith(f + "/"))]  # fmt: skip


NAMES = [f"a{p}/{k}" for p in range(2) for k in range(2)]


def steps() -> dict[str, tuple[list[str], object]]:
    def port(files, *verbs, needs=False, searched=True, makes=None):
        made = "create" in verbs if makes is None else makes
        return Port(set(files), set(verbs), needs, made, searched)

    def split(k):
        return {"src": port([f"in/{k}"], "read", needs=True),
                "out": port([f"a{p}/{k}" for p in range(2)], "create")}  # fmt: skip

    def join(p, to="j", whole=True, *more):
        src = [f"a{p}/{k}" for k in range(2)]
        return {"src": port(src, "read", *more, needs=True, searched=whole),
                "out": port([f"{to}/{p}"], "create")}  # fmt: skip

    def then(p, of, to):
        return {"src": port([of], "read", needs=True), "out": port([to], "create")}

    two = ["0", "1"]
    return {
        "split": (two, split),
        "join": (two, join),
        "sample": (two, lambda p: join(p, "s", False)),
        "eat": (two, lambda p: join(p, "j", True, "delete")),
        "list": (two, lambda p: then(p, f"a{p}", f"l/{p}")),
        "copy": (two, lambda p: then(p, f"s/{p}", f"c/{p}")),
        "last": (two, lambda p: then(p, f"j/{p}", f"e/{p}")),
        "drop": (list("0123"), lambda n: {"old": port([NAMES[int(n)]], "delete")}),
        # Two whose runs share what they write: by any name, and in place.
        "loose": (two, lambda k: {"out": port(["b/0", "b/1"], "create", searched=False)}),
        # One that makes a file and may leave another as it was, one that adds to
        # what is there, and one that reads both.
        "two": (two, lambda k: {"src": port([f"in/{k}"], "read", needs=True),
                                "one": port([f"m/{k}"], "create"),
                                "out": port([f"n/{k}"], "create", makes=False)}),
        "add": (two, lambda k: {"out": port([f"m/{k}"], "write")}),
        "both": (two, lambda k: {"one": port([f"m/{k}"], "read", needs=True),
                                 "two": port([f"n/{k}"], "read", needs=True),
                                 "out": port([f"o/{k}"], "create")}),
        "note": (two, lambda k: {"src": port([f"in/{k}"], "read", needs=True),
                                 "out": port(["log"], "write", needs=True, searched=False)}),
    }  # fmt: skip


GATHERED = "split join sample eat list copy last note add both".split()


def world(rnd: random.Random, breaks: str = "") -> dict[str, int]:
    """One random trace of runs that overlap, lie, fail, set files aside, and are
    looked at by a clock that may be coarse. ``breaks`` names an assumption not
    to keep."""
    w = World(rnd.choice([1, 4_000_000, 10**9]))
    h, live, sealed, count = History(), [], [], {"false": 0}
    for f in ("in/0", "in/1", "log"):
        w.write(f, -1, rnd)
    w.now += 10**10
    zombies: list[Run] = []
    doubted: dict[int, tuple[dict, list[bool]]] = {}
    chosen = rnd.sample(sorted(steps()), 5)
    # Some worlds have few runs at a time, which fail often, on the same files.
    close, most = rnd.random() < 0.5, 3
    fails, waits = 0.15, [0, 1000, 10**6, 10**8, 3 * 10**9]
    if close:
        chosen = rnd.choice(
            [["two", "both"], ["two", "add", "both"], ["split", "join", "last"]]
        )
        most, fails = rnd.choice([1, 2, 3]), 0.4 if "two" in chosen else 0.15
        waits = rnd.choice([waits, waits[3:]])

    def look(f: str) -> Look:
        x = w.seen(f)
        return x if x is None else [] if rnd.random() < 0.02 else list(x)

    def note(what: str, ok: bool = True) -> None:
        count[what] = count.get(what, 0) + 1
        count["false"] += not ok
        if not ok:
            count[f"false {what}"] = count.get(f"false {what}", 0) + 1

    def honest(x: Run, f: str) -> bool:  # T7
        """Whether what ``x`` found in ``f`` was written before the history, or by a run
        that succeeded, having read all there was of what is honest in turn."""
        *_, read = next(s for s in sealed if s[0] is x)
        for g, _, y in read.get(f, ()):
            had = [
                e
                for z, *_ in sealed
                if z is not x and z.end < x.sealing
                for (q, a), e in z.endings.items()
                if a == g and z.ports[q].verbs & PUTS and g in z.wrote
            ]
            if had and had[-1] == "unverified":
                return False
            if y in (-1, -2, x.id):
                continue
            z = h.runs[y]
            if z.endings is None:
                return False
            for (q, a), how in z.endings.items():
                v = z.ports[q]
                if a == g and how == "unverified":
                    return False
                if (v.needs or (a == g and not v.makes)) and not honest(z, a):
                    return False
            if any(v.needs and not v.searched for v in z.ports.values()):
                return False
        return True

    for _ in range(60):
        w.now += rnd.choice(waits)
        roll = rnd.random()
        if breaks == "closed world" and roll < 0.1:
            f = rnd.choice(NAMES)
            w.write(f, -2, rnd) if rnd.random() < 0.7 else w.delete(f)
        elif breaks == "effects end with the run" and roll < 0.1 and zombies:
            y = rnd.choice(zombies)
            q = rnd.choice(list(y.ports.values()))
            f = rnd.choice(sorted(q.files))
            if q.verbs & CHANGES:
                w.delete(f) if "delete" in q.verbs else w.write(f, y.id, rnd)
        elif breaks == "declared effects" and roll < 0.1 and live:
            w.write(rnd.choice(NAMES), live[0][0].id, rnd)
        elif roll < 0.35 and len(live) < most:
            name = rnd.choice(chosen)
            keys, ports = steps()[name]
            key = keys[0] if close else rnd.choice(keys)
            at = h.latest.get((name, key))
            if at is not None and h.runs[at].end is None:
                continue
            x = Run(len(h.runs), key, name, ports(key), h.tick())
            single = [q for q in x.ports.values() if len(q.files) == 1 and q.needs]
            if any(w.seen(f) is None for q in single for f in q.files):
                continue  # refused at its entry
            x.found = {
                p: {f: look(f) for f in q.files if w.seen(f) is not None}
                for p, q in x.ports.items() if q.searched or q.verbs & PUTS
            }  # fmt: skip
            x.began = h.tick()
            h.runs[x.id] = x
            h.latest[name, key] = x.id
            for p, q in x.ports.items():  # what is one file is named on entry
                if len(q.files) == 1:
                    (f,) = q.files
                    x.named[p, f] = {
                        "before": x.found[p].get(f), "since": w.now, "keep": False,
                        "folder": f in w.folders, "read": w.state(f),
                    }  # fmt: skip
            live.append((x, w.now, dict(w.version), {f: w.state(f) for f in w.files}))
        elif roll < 0.8 and live:
            x, since, _, was = rnd.choice(live)
            p = rnd.choice(sorted(x.ports))
            port = x.ports[p]
            f = rnd.choice(sorted(port.files))
            puts, gone = port.verbs & PUTS, "delete" in port.verbs
            keep = puts and f in w.files and rnd.random() < 0.3
            if puts and not keep and rnd.random() < 0.9:
                w.write(f, x.id, rnd)
            aside = w.files.get(f) if puts and rnd.random() < 0.15 else None
            if aside:
                w.files.pop(f)
                w.moved(f)
            missing = port.needs and w.seen(f) is None
            if (p, f) in x.named:
                x.named[p, f]["keep"] |= bool(keep)
            elif not missing and rnd.random() < 0.95:
                before = look(f)
                if puts or (port.searched and not x.only_reads(p)):
                    before = x.found[p].get(f)
                x.named[p, f] = {
                    "before": before, "since": since, "keep": bool(keep),
                    "folder": f in w.folders,
                    "read": was.get(f, []) if puts else w.state(f),
                }  # fmt: skip
            if aside:
                w.back(f, aside)
            if gone:
                w.delete(f)
        elif live:
            x, _, then, _ = live.pop(rnd.randrange(len(live)))
            x.sealing = h.tick()
            listing = {
                p: None if rnd.random() < 0.02
                else [f for f in q.files if w.seen(f) is not None]
                for p, q in x.ports.items() if q.searched
            }  # fmt: skip
            looks = {(p, f): look(f) for p, f in x.named}
            ok = rnd.random() < (1 - fails) and h.seal(x, looks, listing)
            x.end = h.tick()
            zombies.append(x)
            if ok and x.endings is not None:
                read = {
                    f: n["read"]
                    for (p, f), n in x.named.items()
                    if x.ports[p].needs or x.ports[p].verbs & PUTS
                }
                for (p, f), how in x.endings.items():
                    if how == "produced":  # T1
                        note(how, w.by[f] == x.id and w.version[f] != then.get(f))
                    elif how == "retained":  # T2
                        note(how, w.version[f] == then.get(f) and x.named[p, f]["keep"])
                    elif how == "observed" and x.only_reads(p):  # T2, of an input
                        note("read", w.state(f) == x.named[p, f]["read"])
                    else:
                        note(how)
                for p, q in x.ports.items():  # T3
                    if q.searched:
                        named = {f for r, f in x.endings if r == p}
                        there = {f for f in q.files if w.seen(f) is not None}
                        if q.needs:
                            there |= x.found[p].keys()
                        note("searched", named >= there)
                sealed.append((x, dict(w.version), read))
                doubted[x.id] = (dict(x.endings), [False])
        for x, then, *_ in sealed:
            endings, lost = doubted[x.id]
            assert x.endings == endings  # T5
            if h.since(x):
                lost[0] = True
                continue
            of = {f for _, f in endings}
            of |= {f for q in x.ports.values() if q.searched for f in q.files}
            all_ = {g for g in w.version if any(g == f or g.startswith(f + "/") for f in of)}  # fmt: skip
            note("stands", not lost[0] and all(w.version.get(f) == then.get(f) for f in all_))  # fmt: skip  # T4
        for step in GATHERED:
            of = [k for k in "01" if (step, k) in h.latest]
            got = h.gather(step, "out", of)
            if got is None:
                continue
            mine = [h.runs[h.latest[step, k]] for k in of]
            family = set().union(*(x.ports["out"].files for x in mine))
            fine = step != "sample" and set(got) & set(w.files) == {
                f for f in family if f in w.files
            }
            for x in mine:  # and each is of its inputs as they are: T6
                read = next(s[2] for s in sealed if s[0] is x)
                for p, q in x.ports.items():
                    if q.needs and not q.verbs & CHANGES:
                        now = {f: w.state(f) for f in q.files if w.seen(f) is not None}
                        fine &= all(set(v) <= set(read.get(f, ())) for f, v in now.items())  # fmt: skip
                    for (r, f), how in (x.endings or {}).items():
                        held = p == "out" and (how == "retained" or not q.makes)
                        if r == p and (q.needs or held):
                            fine &= honest(x, f)
                fine &= not any(
                    e == "unverified" and (p == "out" or x.ports[p].needs)
                    for (p, _), e in (x.endings or {}).items()
                )
            note("whole", fine)
    return count


def worlds(n: int, breaks: str = "") -> dict[str, int]:
    total: dict[str, int] = {}
    for seed in range(n):
        for k, v in world(random.Random(seed), breaks).items():
            total[k] = total.get(k, 0) + v
    return total


def test_the_model_holds_the_theorems() -> None:
    kept = worlds(150)
    assert not kept["false"], kept
    assert kept["whole"] > 100
    for assumption in ("closed world", "effects end with the run", "declared effects"):
        broken = worlds(150, assumption)["false"]
        assert broken, f"nothing fails without {assumption!r}"


if __name__ == "__main__":
    n = int(sys.argv[1]) if sys.argv[1:] else 2000
    print("all assumptions kept:", worlds(n))
    for a in ("closed world", "effects end with the run", "declared effects"):
        print(f"without {a!r}: {worlds(n // 10, a)['false']} false")

"""The rules of data-dependent steps over finite sets, with no path, file or wend
in them: what `semantics.md` says, as a program. Rule numbers are its.

    python experiments/data_steps/model.py [traces]    # hold T1-T6 against random worlds
    python experiments/data_steps/model.py <file>      # replay recorded traces

A trace is a JSON object, described in `semantics.md`. The replay asks these
rules for every verdict wend gave and compares them. It imports nothing of wend,
so another model, in Lean say, can take its place.
"""

import json
import random
import sys
from dataclasses import dataclass, field


TICK, COARSE = 20_000_000, 2_000_000_000
CHANGES = {"create", "write", "delete"}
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


def ending(output: bool, reads: bool, kept: bool, how: str, shared: bool) -> str:  # R2
    if not output:
        return "unverified" if reads and how == "unknown" and shared else "observed"
    if kept:
        return {"unchanged": "retained", "unknown": "unverified"}.get(how, "refused")
    if how in ("created", "changed"):
        return "unverified" if shared else "produced"
    return "unverified" if how == "unknown" else "refused"


# -- one run: R3, R4 -----------------------------------------------------------


@dataclass
class Port:
    files: set[str]  # every file the port may name, in this run
    verbs: set[str]
    needs: bool  # it is an input: it has to be there at the entry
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

    @property
    def unsearched(self) -> set[str]:
        return {p for p, x in self.ports.items() if not x.searched}

    def only_reads(self, p: str) -> bool:
        written = {f for q in self.ports.values() if q.verbs & CHANGES for f in q.files}
        return not self.ports[p].files & written

    def output(self, p: str) -> bool:
        return "create" in self.ports[p].verbs


def may(y: Run, f: str, how: set[str] = CHANGES) -> list[str]:
    """The ports by which ``y`` may change ``f``."""
    return [q for q, x in y.ports.items() if x.verbs & how and f in x.files]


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
            verbs = x.ports[p].verbs
            if x.output(p) and after is None or "delete" in verbs and after is not None:
                return False
            if x.only_reads(p) and n["before"] != after:
                return False
            how = change(n["before"], after, n["since"])
            shared = any(may(y, f) for y in others)
            ends[p, f] = ending(x.output(p), x.only_reads(p), n["keep"], how, shared)
        if "refused" in ends.values():
            return False
        for p, port in x.ports.items():
            if not port.searched:
                continue
            named = {f for q, f in x.named if q == p}
            if listing[p] is None or set(listing[p]) - named:
                return False
            if x.only_reads(p) and set(x.found.get(p, ())) - named:
                return False
        x.endings = ends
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
        out = []
        for key in of:
            if (i := self.latest.get((step, key))) is None:
                return None
            x = self.runs[i]
            if x.endings is None:
                return None
            ports = {p: {"create", "write"} for p, q in x.ports.items() if q.needs}
            ports[port] = CHANGES
            if x.unsearched & ports.keys() or self.doubts(x, ports):
                return None
            if "unverified" in {e for (p, _), e in x.endings.items() if p in ports}:
                return None
            out += [f for p, f in x.endings if p == port]
        return sorted(out)


# -- replay ----------------------------------------------------------------------


def replay(trace: dict) -> dict[str, int]:
    h, seen = History(), {}
    for n, e in enumerate(trace["events"]):
        what = e["do"]
        seen[what] = seen.get(what, 0) + 1
        where = f"trace {trace['id']}, event {n}"
        if what == "enter":
            ports = {p: Port(set(v["files"]), set(v["verbs"]), v["needs"], v["searched"])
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

    def write(self, f: str, by: int, rnd: random.Random) -> None:
        self.n += 1
        at = self.now - self.now % self.grain
        old = self.files.get(f)
        same = old is not None and rnd.random() < 0.7
        # In place, with a length that may be the same; or a new file put there.
        self.files[f] = [old[0] if same else self.n, rnd.randrange(2), at, at]
        self.by[f], self.version[f] = by, self.n

    def delete(self, f: str) -> None:
        self.n += 1
        self.files.pop(f, None)
        self.version[f] = self.n


NAMES = [f"{d}{p}/{k}" for d in "ab" for p in range(2) for k in range(2)]


def steps() -> dict[str, tuple[list[str], object]]:
    def split(k):
        return {"src": Port({f"in/{k}"}, {"read"}, True, True),
                "out": Port({f"a{p}/{k}" for p in range(2)}, {"create"}, False, True)}  # fmt: skip

    def join(p, whole=True, to="j"):
        return {"src": Port({f"a{p}/{k}" for k in range(2)}, {"read"}, True, whole),
                "out": Port({f"{to}/{p}"}, {"create"}, False, True)}  # fmt: skip

    def drop(n):
        return {"old": Port({NAMES[int(n)]}, {"delete"}, False, True)}

    def loose(k):  # names files that its other runs may name too
        return {"out": Port({"b0/0", "b0/1"}, {"create"}, False, False)}

    two = ["0", "1"]
    return {
        "split": (two, split), "join": (two, join), "loose": (two, loose),
        "drop": (list("0123"), drop),
        "sample": (two, lambda p: join(p, False, "s")),
    }  # fmt: skip


def world(rnd: random.Random, breaks: str = "") -> dict[str, int]:
    """One random trace of runs that overlap, lie, fail, and are looked at by a
    clock that may be coarse. ``breaks`` names an assumption not to keep."""
    w = World(rnd.choice([1, 4_000_000, 10**9]))
    h, live, sealed, count = History(), [], [], {"false": 0}
    for f in ("in/0", "in/1"):
        w.write(f, -1, rnd)
    w.now += 10**10
    zombies: list[Run] = []

    def look(f: str) -> Look:
        if f not in w.files:
            return None
        return [] if rnd.random() < 0.02 else list(w.files[f])

    def note(what: str, ok: bool = True) -> None:
        count[what] = count.get(what, 0) + 1
        count["false"] += not ok

    for _ in range(50):
        w.now += rnd.choice([0, 1000, 10**6, 10**8, 3 * 10**9])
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
        elif roll < 0.35 and len(live) < 3:
            name = rnd.choice(sorted(steps()))
            keys, ports = steps()[name]
            key = rnd.choice(keys)
            at = h.latest.get((name, key))
            if at is not None and h.runs[at].end is None:
                continue
            x = Run(len(h.runs), key, name, ports(key), h.tick())
            x.found = {
                p: {f: look(f) for f in q.files if f in w.files}
                for p, q in x.ports.items() if q.searched
            }  # fmt: skip
            x.began = h.tick()
            h.runs[x.id] = x
            h.latest[name, key] = x.id
            live.append((x, w.now, dict(w.version)))
        elif roll < 0.8 and live:
            x, since, _ = rnd.choice(live)
            p = rnd.choice(sorted(x.ports))
            port = x.ports[p]
            f = rnd.choice(sorted(port.files))
            if "delete" in port.verbs:
                w.delete(f)
            keep = x.output(p) and f in w.files and rnd.random() < 0.3
            if x.output(p) and not keep and rnd.random() < 0.9:
                w.write(f, x.id, rnd)
            if (p, f) not in x.named and rnd.random() < 0.95:
                if x.only_reads(p) and f not in w.files:
                    continue
                before = look(f)
                if port.searched and not x.only_reads(p):
                    before = x.found[p].get(f) if before is not None else None
                x.named[p, f] = {
                    "before": before, "since": since, "keep": keep,
                    "version": w.version.get(f),
                }  # fmt: skip
        elif live:
            x, _, then = live.pop(rnd.randrange(len(live)))
            x.sealing = h.tick()
            listing = {
                p: None if rnd.random() < 0.02 else [f for f in q.files if f in w.files]
                for p, q in x.ports.items() if q.searched
            }  # fmt: skip
            looks = {(p, f): look(f) for p, f in x.named}
            ok = rnd.random() < 0.85 and h.seal(x, looks, listing)
            x.end = h.tick()
            zombies.append(x)
            if ok and x.endings is not None:
                for (p, f), how in x.endings.items():
                    if how == "produced":  # T1
                        note(how, w.by[f] == x.id and w.version[f] != then.get(f))
                    elif how == "retained":  # T2
                        note(how, w.version[f] == then.get(f) and x.named[p, f]["keep"])
                    elif how == "observed" and x.only_reads(p):  # T2, of an input
                        note("read", w.version[f] == x.named[p, f]["version"])
                    else:
                        note(how)
                for p, q in x.ports.items():  # T3
                    if q.searched:
                        named = {f for r, f in x.endings if r == p}
                        there = {f for f in q.files if f in w.files}
                        if x.only_reads(p):  # or was, when it began
                            there |= x.found[p].keys()
                        note("searched", named >= there)
                sealed.append((x, dict(w.version), dict(x.endings), [False]))
        for x, then, endings, lost in sealed:
            assert x.endings == endings  # T5
            if h.since(x):
                lost[0] = True
                continue
            of = set() if lost[0] else {f for _, f in endings}
            of |= {f for q in x.ports.values() if q.searched for f in q.files}
            note("stands", not lost[0] and all(w.version.get(f) == then.get(f) for f in of))  # fmt: skip  # T4
        for step, port in (("split", "out"), ("join", "out"), ("sample", "out")):
            got = h.gather(step, port, ["0", "1"])
            if got is None:
                continue
            mine = [h.runs[h.latest[step, k]] for k in "01"]
            family = set().union(*(x.ports[port].files for x in mine))
            fine = step != "sample" and set(got) == {f for f in family if f in w.files}
            for x in mine:  # and each is of its inputs as they are: T6
                then = next(v for y, v, *_ in sealed if y is x)
                read = {f for f in x.ports["src"].files if f in w.files}
                fine &= all(w.version[f] == then.get(f) for f in read)
                fine &= "unverified" not in (x.endings or {}).values()
            note("whole", fine)
    return count


def worlds(n: int, breaks: str = "") -> dict[str, int]:
    total: dict[str, int] = {}
    for seed in range(n):
        for k, v in world(random.Random(seed), breaks).items():
            total[k] = total.get(k, 0) + v
    return total


def main(arg: str) -> None:
    if arg.isdigit():
        print("all assumptions kept:", worlds(int(arg)))
        for a in ("closed world", "effects end with the run", "declared effects"):
            print(f"without {a!r}: {worlds(int(arg) // 10, a)['false']} false")
        return
    total: dict[str, int] = {}
    with open(arg) as f:
        for line in f:
            for k, v in replay(json.loads(line)).items():
                total[k] = total.get(k, 0) + v
    print("every verdict agrees:", total)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "2000")

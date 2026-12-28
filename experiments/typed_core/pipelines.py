"""Does a static type hold of the value it is given to, through a pipeline?

`soundness.py` compares single expressions with what they declare. This file
generates whole pipelines of the shapes data pipelines take (a landing step,
partitions, a compaction that lists them, a report, a purge), runs each on a
real directory, and has Pyright and ty reveal the type of every expression and
every piece of evidence on the way: evidence of a step by port
(`_experimental.steps`; a key that declares something else must be refused, or
its type is judged like any other), of an ending the data chose (a file made, or
none left) and of each file of an open port, of one path (`checked`, `confirmed`),
joined over a branch, kept in containers, passed through generic helpers, narrowed,
and made
by hand.

**Static.** The runtime value has to *inhabit* the revealed type: its class is
the type's, and it carries every atom, base and kind the type names (of one
member, for a union). A branch is run both ways. The type is *exact* when it
names all the value carries. ``Unknown`` is counted on its own: it accepts
anything, so it is a hole, and allowed only where GAPS names it.

**In context.** Each piece of evidence is demanded with atoms, a kind or a
phase it does not carry (must be an error) and with all it carries (must not).

**Over time.** A type does not change when the disk does. So each piece of
evidence is asked again, after every later step, whether its atoms still hold:
- how many are false by then, with their types unchanged;
- of the atoms `EffectGraph.obligations` discharges at a later step's entry,
  none may be false while only the steps write, nor any it refutes true (some
  steps are generated wrong, and their checks refuse them);
- with another writer, some are. That is the assumption, not a defect.

    uv run python experiments/typed_core/pipelines.py [pipelines] [seed]

Exits non-zero on an unsound type, an accepted demand, a rejected one, a
settled obligation found wrong in a closed world, or a form never reached.
"""

from __future__ import annotations

import os
import random
import re
import shutil
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

from checkers import errors, reveals

import wend as W
from wend import conditions as _c
from wend.effects import EffectGraph
from wend.errors import ConditionError


PRELUDE = """\
from pathlib import Path
from typing import Any, Literal, Never, TypeVar, reveal_type

from wend import (
    Absent, Checked, Confirmed, Creatable, Dir, Exists, File, IsFile, Listable,
    P, Param, PathExpr, Readable, Segment, Step, SubPath, T, Under, Unspecified,
    Writable,
)
from wend._experimental.steps import entered, finished

lake, day = Param("lake"), Param("day", type=str)
service = Segment("service", choices={"green", "yellow"})
year, month = Param("year", type=int), Param("month", type=int)
raw_dir = P(lake) / "raw" / service
raw = raw_dir / T(t"{service}_{year:04d}-{month:02d}.csv")
part_dir = P(lake) / "trips" / T(t"service={service}") / T(t"month={month:02d}")
part = part_dir / T(t"from-{year:04d}.parquet")
monthly = P(lake) / "monthly" / service / T(t"{year:04d}-{month:02d}.parquet")
meta = monthly.with_suffix(".json")
report = P(lake) / "report.html"
mirror = P(lake) / "mirror" / SubPath("rel")
shard = P(lake) / "shards" / T(t"{Param('shard', type=int):03d}.parquet")


def keep[X](x: X) -> X:
    return x


def first[X](xs: list[X]) -> X:
    return xs[0]


def subject[A](e: Checked[A] | Confirmed[A]) -> Path:
    return e.path


def make(p: Path) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("x")
"""

# What each family's step needs, and the declarations a step of each role makes:
# (requires, ensures), each condition a wend expression.
FILES = ["raw", "part", "monthly", "meta", "report", "mirror"]
DIRS = ["raw_dir", "part_dir"]
UNDER = "Under(P(lake))"


def declared(rng: random.Random, base: str, pre: list[str], post: list[str]) -> str:
    """One of the ways the same declaration is written: at once, chained, with
    File first or not."""
    out = base
    for method, conds in (("requires", pre), ("ensures", post)):
        conds = list(conds)
        if rng.random() < 0.4:
            rng.shuffle(conds)
        cut = rng.randint(1, len(conds)) if conds and rng.random() < 0.3 else 0
        for group in (conds[:cut], conds[cut:]):
            if group:
                out += f".{method}({', '.join(group)})"
    return out


def role(rng: random.Random, made: list[str]) -> list[tuple[str, str, str]]:
    """The ports of one step: (declaration, what the body does, name)."""

    def reads(f: str) -> tuple[str, str, str]:
        pre = ["File", "Exists", "Readable"]
        if rng.random() < 0.3:
            pre = ["Exists", "Readable"]
        if rng.random() < 0.3:
            pre.append(UNDER)
        # A step may confirm that its input is still there, and a file.
        post = ["File", "Exists"] if rng.random() < 0.25 else []
        return declared(rng, f, pre, post), "", "src"

    def makes(f: str) -> tuple[str, str, str]:
        pre = ["Absent", "Creatable"] + ([UNDER] if rng.random() < 0.3 else [])
        post = ["File", "Exists"] + ([UNDER] if rng.random() < 0.3 else [])
        return declared(rng, f, pre, post), "make", "out"

    new = [f for f in FILES if f not in made]
    if new and rng.random() < 0.2:  # only the data says whether a file is left
        f = rng.choice(new)
        # The steps after it may count on the file, and be refused, or not.
        if rng.random() < 0.5:
            made.append(f)
        ports = [reads(made[0])] if made and made[0] != f else []
        return [*ports, (declared(rng, f, ["Creatable"], []), "maybe", "out")]
    if made and rng.random() < 0.12:  # ... or how many files are: refused, twice
        return [(makes("shard")[0], "each", "out")]
    if made and rng.random() < 0.06:  # a mistake, which its check refuses
        wrong = [*map(reads, new[:1]), makes(rng.choice(made))]
        return [rng.choice(wrong)]
    r = rng.random()
    if made and r < 0.15:  # purge an input
        f = rng.choice(made)
        made.remove(f)
        return [
            (declared(rng, f, ["File", "Exists"], ["Absent"]), "unlink", "old"),
        ]
    if made and r < 0.3:  # rewrite in place
        f = rng.choice(made)
        return [
            (declared(rng, f, ["Writable"], ["File", "Exists"]), "make", "out"),
        ]
    if r < 0.45 and ("raw" in made or "part" in made):  # list a directory
        d = "raw_dir" if "raw" in made else "part_dir"
        ports = [(declared(rng, d, ["Dir", "Exists", "Listable"], []), "", "src")]
    elif made:
        ports = [reads(rng.choice(made))]
    else:
        ports = []
    if new:
        f = rng.choice(new)
        ports.append(makes(f))
        made.append(f)
    return ports or [reads(made[0])]


# How a piece of evidence gets to where it is used, beyond a plain name.
FORMS = {
    "kept": "keep({a})",
    "either": "({a} if flag else {b})",
    "listed": "first([{a}, {b}])",
    "tupled": "({a}, {b})[1]",
    "mapped": '{{"a": {a}, "b": {b}}}["b"]',
    "by hand": "Checked({a}.path)",
    "subject": "subject({a})",
    "derived": "{a}.path.parent",
}
# A condition chosen at run time: neither checker can name its atom. Pyright
# falls back to the overload that adds none; ty (1.5.0) infers Unknown.
# Mixed values in a dict display: Pyright infers Unknown for them unless
# strictDictionaryInference is set, whatever they are.
GAPS = {"ty": {"chosen condition"}, "pyright": {"mapped"}}


class Program:
    def __init__(self, n: int, rng: random.Random) -> None:
        self.n = n
        self.lines: list[str] = [f"def p{n}(env: dict[str, Any], flag: bool) -> None:"]
        self.form: dict[int, str] = {}  # by offset in this program
        self.steps: list[str] = []
        self.evidence: dict[int, str] = {}  # offset of a reveal -> its expression
        made: list[str] = []
        have: list[str] = []
        for s in range(rng.randint(3, 7)):
            ports = role(rng, made)
            names = []
            for k, (decl, _, _) in enumerate(ports):
                self.add(f"e{s}_{k} = {decl}")
                self.reveal(f"e{s}_{k}", "expression")
                names.append(f"e{s}_{k}")
            args = ", ".join(f"{p[2]}={n}" for p, n in zip(ports, names, strict=True))
            self.add(f"s{s} = Step({args})")
            self.add(f"note('step', 's{s}', s{s})")
            each = ports[-1][1] == "each"
            self.add(f"i{s} = entered(s{s}, env{', open=["shard"]' if each else ''})")
            if each:
                self.each(s, names[0], have)
                self.add(f"note('ran', 's{s}', None)")
                continue
            for k, name in enumerate(names):
                self.add(f"c{s}_{k} = i{s}[{name}]")
                self.reveal(f"c{s}_{k}", "entered by port")
                self.reveal(f"{name}.checked(env)", "checked")
                have.append(f"c{s}_{k}")
            for (_, body, _), name in zip(ports, names, strict=True):
                if body == "make":
                    self.add(f"make({name}.resolve(env))")
                elif body == "maybe":
                    self.maybe(s, name)
                elif body:
                    self.add(f"{name}.resolve(env).unlink()")
            maybe = ports[-1][1] == "maybe"
            exit_ = f"i{s}.finish()" if maybe or s % 2 else f"finished(s{s}, env)"
            self.add(f"o{s} = {exit_}")
            if maybe:
                for how in ("made", "gone"):
                    self.add(f"{how}{s}_is = o{s}.get({how}{s})")
                    self.reveal(f"{how}{s}_is", "ended, or not")
                    self.add(f"if {how}{s}_is is not None:")
                    self.reveal(f"{how}{s}_is", "ended", indent=8)
            for k, name in enumerate(names):
                self.other_key(s, k, ports[k][0])
                self.add(f"d{s}_{k} = o{s}[{name}]")
                self.reveal(f"d{s}_{k}", "finished by port")
                self.reveal(f"{name}.confirmed(env)", "confirmed")
                have.append(f"d{s}_{k}")
            self.add(f"note('ran', 's{s}', None)")
            for form in rng.sample(sorted(FORMS), 2):
                a, b = rng.choice(have), rng.choice(have)
                self.reveal(FORMS[form].format(a=a, b=b), form)
            m = rng.choice(have), rng.choice(have)
            self.add(f"m{s} = {m[0]} if flag else {m[1]}")
            self.add(f"if isinstance(m{s}, Checked):")
            self.reveal(f"m{s}", "narrowed", indent=8)
            if rng.random() < 0.3:
                f = rng.choice(FILES)
                self.reveal(
                    f"{f}.requires(Exists if flag else Readable)", "chosen condition"
                )

    def maybe(self, s: int, name: str) -> None:
        """A body that makes its file or leaves none, and says which."""
        self.add(f"made{s} = {name}.ensures(File, Exists)")
        self.add(f"gone{s} = {name}.ensures(Absent)")
        self.reveal(f"gone{s}", "expression")
        self.add("if flag:")
        self.add(f"    make({name}.resolve(env))")
        self.add(f"    i{s}.end(made{s})")
        self.add("else:")
        self.add(f"    {name}.resolve(env).unlink(missing_ok=True)")
        self.add(f"    i{s}.end(gone{s})")

    def each(self, s: int, name: str, have: list[str]) -> None:
        """A body that makes one file or two, as the flag says."""
        self.add("for n in (1, 2) if flag else (1,):")
        self.add(f"    a{s} = i{s}.at({name}, shard=n)")
        self.reveal(f"a{s}", "at", indent=8)
        self.add(f"    make(a{s}.path)")
        self.add(f"o{s} = i{s}.finish()")
        self.add(f"d{s}_0 = o{s}.all({name})[0][1]")
        self.reveal(f"d{s}_0", "one of all")
        have.append(f"d{s}_0")

    def other_key(self, s: int, k: int, decl: str) -> None:
        """Look a port up by the same path with its base declared of the other
        phase, whose type then says what no check of this one found."""
        m = re.search(rf"\.(requires|ensures)\([^.]*{re.escape(UNDER)}", decl)
        if m is None:
            return
        rest = decl.replace(f", {UNDER}", "").replace(f"{UNDER}, ", "")
        other = "ensures" if m[1] == "requires" else "requires"
        key = f"{rest.replace(UNDER, '')}.{other}({UNDER})"
        for side in "io":
            self.add("try:")
            self.add(f"    x{s}_{k} = {side}{s}[{key}]")
            self.reveal(f"x{s}_{k}", "another key", indent=8)
            self.add("except KeyError:")
            self.add("    pass")

    def add(self, line: str) -> None:
        self.lines.append("    " + line)

    def reveal(self, expr: str, form: str, indent: int = 4) -> None:
        self.lines.append(" " * indent + f"reveal_type({expr})")
        self.form[len(self.lines) - 1] = form
        self.evidence[len(self.lines) - 1] = expr


# -- types, as text ------------------------------------------------------------


def split(s: str, sep: str) -> list[str]:
    """``s`` split at ``sep`` outside brackets and quotes."""
    out, depth, quote, cur = [], 0, "", ""
    i = 0
    while i < len(s):
        ch = s[i]
        if quote:
            quote = "" if ch == quote else quote
        elif ch in "'\"":
            quote = ch
        elif ch in "[(":
            depth += 1
        elif ch in "])":
            depth -= 1
        elif depth == 0 and s.startswith(sep, i):
            out.append(cur.strip())
            cur = ""
            i += len(sep)
            continue
        cur += ch
        i += 1
    return [*out, cur.strip()]


def atoms_of(t: str) -> frozenset[str] | None:
    """The atoms a union of literals and Under markers names; None if part of
    it is Unknown."""
    out: set[str] = set()
    for m in split(t, " | "):
        if m == "Never":
            continue
        if m.startswith("Literal["):
            out |= {a.strip("'\"") for a in split(m[8:-1], ",")}
        elif m.startswith("Under["):
            out.add(m.replace('"', "'"))
        else:
            return None
    return frozenset(out)


KINDS = ("IsFile", "Unspecified")


def inhabits(value: Any, t: str) -> str:
    """How ``value`` stands to the type written ``t``: "exact", "weaker" (the
    type says less), "unknown" (the type accepts anything), or "unsound"."""
    best = "unsound"
    rank = ["unsound", "weaker", "exact"]
    for m in split(t, " | "):
        v = _member(value, m)
        if v == "unknown":
            return v
        best = max(best, v, key=rank.index)
    return best


def _member(value: Any, m: str) -> str:
    if m == "None" or value is None:
        return "exact" if m == "None" and value is None else "unsound"
    if m in ("Unknown", "Any", "Todo") or m.startswith("@"):
        return "unknown"
    name, _, rest = m.partition("[")
    if name == "Path":
        return "exact" if isinstance(value, Path) else "unsound"
    if type(value).__name__ != name:
        return "unsound"
    args = split(rest[:-1], ",")
    if name == "PathExpr":
        c, k, q = args
        d = value.conditions or _c.Conditions((), ())
        want = [(c, names(d.requires)), (q, names(d.ensures))]
        kind = _c.declares_file(value)
    else:
        c, k = args
        base = {"Under[str]"} if value.bases else set()
        want = [(c, value.atoms | base)]
        kind = "file" in value.atoms
    if k not in KINDS:
        return "unknown"
    exact = (k == "IsFile") == kind
    if k == "IsFile" and not kind:
        return "unsound"
    for text, have in want:
        said = atoms_of(text)
        if said is None:
            return "unknown"
        if not said <= have:
            return "unsound"
        exact &= said == have
    return "exact" if exact else "weaker"


def names(conds: tuple[Any, ...]) -> frozenset[str]:
    return frozenset(
        "Under[str]" if isinstance(c, _c.Under) else _c.ATOMS[c] for c in conds
    )


# -- running -------------------------------------------------------------------


class Ran:
    """One run of one program: the value at each reveal, and what became of
    the evidence as the steps went on."""

    def __init__(self) -> None:
        self.values: dict[int, Any] = {}
        self.stopped: str | None = None
        self.stale = 0  # evidence with an atom that is false after some step
        self.fresh = 0
        self.discharged = 0
        self.refuted = 0
        self.false: list[str] = []


def holds(atom: str, path: Path) -> bool:
    cond = {a: c for c, a in _c.ATOMS.items()}[atom]
    try:
        _c.check_conditions(str(path), (cond,), {})
    except ConditionError:
        return False
    return True


def run(program: Program, code: Any, start: int, flag: bool, intruder: Any) -> Ran:
    """Run ``program``. ``intruder(root)`` runs before each step but the first,
    as another writer would."""
    out = Ran()
    root = Path(os.path.realpath(tempfile.mkdtemp()))
    env = dict(lake=root, service="green", year=2024, month=1, rel="a/b.csv")
    steps: dict[str, Any] = {}
    done: list[str] = []
    entries: list[tuple[str, dict[tuple[str, str], bool]]] = []

    def reveal(x: Any) -> Any:
        line = sys._getframe(1).f_lineno
        out.values[line - start] = x
        return x

    def note(what: str, name: str, step: Any) -> None:
        if what == "ran":
            done.append(name)
            return
        if done and intruder is not None:
            intruder(root)
        steps[name] = step
        # Every atom this step requires, as it is on disk when it starts.
        entries.append(
            (
                name,
                {
                    (port, a): holds(a, e.resolve({"shard": 1, **env}))
                    for port, e in step.paths.items()
                    for a in e.declares.requires
                },
            )
        )

    ns: dict[str, Any] = {}
    exec(code, ns)
    ns["reveal_type"], ns["note"] = reveal, note
    try:
        ns[f"p{program.n}"](env, flag)
    except (ConditionError, OSError) as e:
        out.stopped = type(e).__name__
    # Evidence and time: what each piece says, against the disk now.
    for x in {id(v): v for v in out.values.values()}.values():
        if isinstance(x, (W.Checked, W.Confirmed)) and x.atoms:
            if all(holds(a, x.path) for a in x.atoms):
                out.fresh += 1
            else:
                out.stale += 1
    if steps:
        # Judged in the order run, up to the step that stopped it.
        graph = EffectGraph(steps, existing=[W.P(W.Param("lake"))])
        seen = dict(entries)
        for o in graph.obligations(list(steps)):
            held = seen[o.port.step][(o.port.name, o.atom)]
            if o.status == "discharged":
                out.discharged += 1
                if not held:
                    out.false.append(str(o))
            elif o.status == "refuted":
                out.refuted += 1
                if held:
                    out.false.append(str(o))
    shutil.rmtree(root)
    return out


def another_writer(rng: random.Random) -> Any:
    def act(root: Path) -> None:
        files = sorted(p for p in root.rglob("*") if p.is_file())
        if files and rng.random() < 0.3:
            rng.choice(files).unlink()

    return act


# -- demands -------------------------------------------------------------------

ATOMS = ("exists", "absent", "file", "dir", "read", "write", "create", "list")


def demands(
    programs: list[Program], runs: dict[int, list[Ran]], rng: random.Random
) -> tuple[str, set[int], set[int]]:
    """The programs again, with each piece of evidence asked for what it does
    not carry (errors) and for everything it does (none)."""
    out = PRELUDE.splitlines() + ["def note(*a: object) -> None: ..."]
    bad, good = set(), set()
    t = 0
    for p in programs:
        for off, line in enumerate(p.lines):
            form = p.form.get(off)
            if form is None:
                out.append(line)
                continue
            pad = line[: len(line) - len(line.lstrip())]
            out.append(f"{pad}pass")
            values = [r.values[off] for r in runs[p.n] if off in r.values]
            if not values or form not in (
                "entered by port",
                "finished by port",
                "at",
                "ended",
                "one of all",
                "checked",
                "confirmed",
                "narrowed",
                "kept",
                "by hand",
            ):
                continue
            expr = p.evidence[off]
            v = values[0]
            cls = type(v).__name__
            other = "Confirmed" if cls == "Checked" else "Checked"
            shared = frozenset.intersection(*(x.atoms for x in values))
            some = frozenset.union(*(x.atoms for x in values))
            missing = [a for a in ATOMS if a not in some]

            def ask(type_: str, wrong: bool, pad=pad, expr=expr) -> None:
                nonlocal t
                t += 1
                out.append(f"{pad}t{t}: {type_} = {expr}")
                (bad if wrong else good).add(len(out))

            for a in rng.sample(missing, min(2, len(missing))):
                ask(f'{cls}[Literal["{a}"]]', True)
            if "file" not in some:
                ask(f"{cls}[Never, IsFile]", True)
            if some:
                a = sorted(some)[0]
                ask(f'{other}[Literal["{a}"]]', True)
                ask("Path", True)
            if form == "by hand":
                ask('Checked[Literal["exists"]]', True) if not missing else None
                continue
            if len(values) == 2 or form in ("entered by port", "checked", "confirmed"):
                if shared:
                    lits = ", ".join(f'"{a}"' for a in sorted(shared))
                    ask(f"{cls}[Literal[{lits}]]", False)
    return "\n".join(out) + "\n", bad, good


def main() -> int:
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 60
    seed = int(sys.argv[2]) if len(sys.argv) > 2 else 0
    rng = random.Random(seed)
    programs = [Program(i, rng) for i in range(n)]
    text = PRELUDE + "\n\ndef note(*a: object) -> None: ...\n"
    starts = {}
    for p in programs:
        text += "\n\n"
        starts[p.n] = text.count("\n") + 1
        text += "\n".join(p.lines) + "\n"
    code = compile(text, "<pipelines>", "exec")

    runs = {
        p.n: [run(p, code, starts[p.n], f, None) for f in (True, False)]
        for p in programs
    }
    ran = Counter(
        p.form[off]
        for p in programs
        for off in {o for r in runs[p.n] for o in r.values}
    )
    print(f"{n} pipelines, seed {seed}")
    print("reached: " + "  ".join(f"{k}={ran[k]}" for k in sorted(ran)))
    failed = False
    never = {f for p in programs for f in p.form.values()} - set(ran)
    never.discard("another key")  # refused, every time
    never |= {*FORMS, "chosen condition"} - set(ran)
    if never:
        print("NEVER REACHED:", sorted(never))
        failed = True

    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "generated.py"
        f.write_text(text)
        for checker in ("pyright", "ty"):
            types = reveals(checker, f)
            tally: Counter[str] = Counter()
            per: dict[str, Counter[str]] = {}
            shown = 0
            for p in programs:
                for off, form in p.form.items():
                    for r in runs[p.n]:
                        if off not in r.values:
                            continue
                        t = types[starts[p.n] + off]
                        v = inhabits(r.values[off], t)
                        if v == "unknown" and form in GAPS[checker]:
                            v = "known gap"
                        tally[v] += 1
                        per.setdefault(form, Counter())[v] += 1
                        if v in ("unsound", "unknown") and shown < 8:
                            shown += 1
                            print(f"   {v}: {p.evidence[off]}: {t}")
                            print(f"      at run time {r.values[off]!r}")
            failed |= bool(tally["unsound"] or tally["unknown"])
            print(f"{checker}: " + "  ".join(f"{k}={tally[k]}" for k in sorted(tally)))
            for form, c in sorted(per.items()):
                if set(c) != {"exact"}:
                    print(f"   {form}: " + "  ".join(f"{k}={c[k]}" for k in sorted(c)))
        text2, bad, good = demands(programs, runs, rng)
        f = Path(d) / "demands.py"
        f.write_text(text2)
        lines = text2.splitlines()
        for checker in ("pyright", "ty"):
            errs = errors(checker, f)
            accepted, rejected = sorted(bad - errs), sorted(good & errs)
            stray = sorted(errs - bad - good)
            failed |= bool(accepted or rejected or stray)
            print(
                f"{checker} in context: {len(bad)} demands beyond the evidence, "
                f"accepted {len(accepted)}; {len(good)} within it, rejected "
                f"{len(rejected)}; other errors {len(stray)}"
            )
            for x in (*accepted[:4], *rejected[:4], *stray[:4]):
                print("   ", lines[x - 1].strip())

    closed = [r for rs in runs.values() for r in rs]
    opened = [
        run(p, code, starts[p.n], f, another_writer(random.Random(p.n)))
        for p in programs
        for f in (True, False)
    ]
    for label, rs in (("only the steps write", closed), ("another writer", opened)):
        false = sum(len(r.false) for r in rs)
        print(
            f"{label}: {sum(r.stopped is None for r in rs)} of {len(rs)} runs finish; "
            f"evidence no longer true at the end {sum(r.stale for r in rs)} of "
            f"{sum(r.stale + r.fresh for r in rs)}; obligations discharged "
            f"{sum(r.discharged for r in rs)}, refuted "
            f"{sum(r.refuted for r in rs)}, wrong at entry {false}"
        )
        if label.startswith("only") and false:
            failed = True
            print("   ", next(r.false[0] for r in rs if r.false))
    if not any(r.false for r in opened):
        print("the other writer never falsified an obligation")
        failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

"""Do typed bindings claim only what the program does?

Generates classes, expressions with the same parameters, and calls of
`wend._experimental.records`, right and wrong. Each runs, and both checkers
read the same lines. Then:

- **recovered values** (soundness): the value of each field of each instance
  `match` gives must inhabit the type the checker reveals for it, as judged
  here and not by records.py, and the instance must render to the path;
- **names** (soundness): a call with a missing, unknown or misspelt name is an
  error to the checker. The dynamic call beside it says what goes unnoticed;
- **types**: a value the checker accepts and the runtime refuses must have a
  known reason (`REASONS`), and so must the reverse;
- **one meaning**: each program is written twice, with an expression and with a
  layout. Both, the layout called as a function, and the slow path of
  records.py must give the same paths and the same instances;
- **agreement**: a class that contradicts its expression is refused when the
  two are related, which no checker sees.

The last part breaks one rule of records.py at a time, in memory, and expects
these comparisons to fail.

    uv run python experiments/typed_bindings/soundness.py [layouts] [seed]
"""

from __future__ import annotations

import random
import re
import sys
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path, PurePath
from typing import Any
from unittest import mock


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "typed_core"))

from checkers import errors, reveals  # noqa: E402

import wend._experimental.records as records  # noqa: E402


PRELUDE = """\
import enum
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal, NamedTuple, reveal_type
import attrs
from wend import Kind, P, Param, Segment, SubPath, T
from wend._experimental.records import Records


class Split(enum.StrEnum):
    TRAIN = "train"
    VAL = "val"


class Level(enum.IntEnum):
    LOW = 1
    HIGH = 2
"""

# (annotation, how the Param may declare itself, templates, values of the
# type, values that are not). "@" is the parameter.
FIELDS: list[tuple[str, list[str], list[str], list[str], list[str]]] = [
    (
        "int",
        ["", ", type=int"],
        ["{@}", "{@:05d}", "{@!r}", "n{@}_x", "{@:x}", "{@:03d}-{@}"],
        ["0", "7", "-12", "123456"],
        ['"7"', "None", "1.5", 'Path("7")'],
    ),
    (
        "str",
        ["", ", type=str"],
        ["{@}", "s_{@}.csv", "{@!r}", "{@:_<8}"],
        ['"a"', '"train"', '"007"', '"True"', '"1.5"', '"a b"'],
        ["7", "None", 'Path("a")', 'b"a"'],
    ),
    (
        "float",
        ["", ", type=float"],
        ["{@}", "{@:.2f}", "v{@:.1e}"],
        ["0.5", "12.25", "-3.0"],
        ['"0.5"', "None"],
    ),
    ("bool", ["", ", type=bool"], ["{@}", "{@!r}"], ["True", "False"], ['"True"', "1"]),
    (
        'Literal["train", "val"]',
        ["", ", type=str", ', choices=frozenset(["train", "val"])'],
        ["{@}", "s-{@}", "{@!r}"],
        ['"train"', '"val"'],
        ['"trian"', "1", "None"],
    ),
    (
        "Literal[1, 2]",
        ["", ", type=int", ", choices=frozenset([1, 2])"],
        ["{@}", "{@:03d}", "{@!r}", "{@:.1f}", "{@:03d}-{@}"],
        ["1", "2"],
        ["3", "True", "1.0", '"1"'],
    ),
    (
        "Split",
        ["", ", type=Split", ", choices=frozenset(Split)"],
        ["{@}", "x_{@}"],
        ["Split.TRAIN", "Split.VAL"],
        ['"train"', "Level.LOW"],
    ),
    (
        "Level",
        ["", ", type=Level"],
        ["{@}", "{@:d}", "{@:03d}-{@}"],
        ["Level.LOW"],
        ["1", '"1"'],
    ),
    (
        "int | None",
        ["", ", type=int | None", ", type=(int, type(None))"],
        ["{@}", "n_{@}"],
        ["None", "3"],
        ['"3"', "2.5"],
    ),
    (
        'int | Literal["all"]',
        ["", ", type=int | str"],
        ["{@}", "n_{@}"],
        ['"all"', "3"],
        ['"any"', "None"],
    ),
    ("Path", ["", ", type=Path"], ["{@}"], ['Path("p")'], ['"p"', "3"]),
]
TWICE = ("Level", [""], ["{@:03d}-{@}"], ["Level.LOW", "Level.HIGH"], ["1"])
HEADS = [
    ("str", 'Param("@")', ['"/d"', '"rel/d"', '"."'], ['Path("/d")', "3"]),
    ("str", 'Param("@", type=str)', ['"/d"'], ["None"]),
    ("Path", 'Param("@")', ['Path("/d")', 'Path("a/b")'], ['"/d"']),
    ("Path", 'Param("@", type=Path)', ['Path("/d")'], ['"/d"']),
    ("str | Path", 'Param("@")', ['Path("/d")', '"/d"'], ["4"]),
    ('Literal["/a", "/b"]', 'Param("@")', ['"/a"'], ['"/c"']),
]
SUBS = [
    ("Annotated[str, Kind.SUBPATH]", 'SubPath("@")', ['"a/b"', '"."'], ["3"]),
    ("Annotated[Path, Kind.SUBPATH]", 'SubPath("@")', ['Path("a/b")'], ['"a"']),
]
FORMS = {
    "dataclass": "@dataclass(frozen=True)\nclass {c}:",
    "namedtuple": "class {c}(NamedTuple):",
    "attrs": "@attrs.frozen\nclass {c}:",
}
# Texts that read as something surprising, put in place of a field's own.
ODD = ["True", "1", "1.0", "007", "None", "'1'", "nan", "-0", "train", "1_0", "'a'"]
NAMES = ["root", "split", "idx", "year", "tag"]

# Why the runtime may refuse what the checker accepts.
REASONS = {
    "an int where a float is asked (the typing spec's promotion)",
    "a text the position cannot hold",
}


def contradictions(ann: str) -> list[str]:
    """Param declarations that no class with this annotation may have."""
    return {
        "int": [", type=str", ', choices=["a"]'],
        "str": [", type=int", ", choices=[1]"],
        "float": [", type=int"],
        "bool": [", type=str"],
        "Split": [", type=int"],
        "Level": [", type=str"],
        "int | None": [", type=int"],
        "Literal[1, 2]": [", choices=[1]", ", choices=[1, 2, 3]", ", type=str"],
        'Literal["train", "val"]': [", type=int", ', choices=["train"]'],
    }.get(ann, [])


class Program:
    """One class, its expression and its calls, as source lines."""

    def __init__(self, i: int, rng: random.Random) -> None:
        self.i, self.rng = i, rng
        names = rng.sample(NAMES, rng.randint(1, 4))
        self.anns: dict[str, str] = {}
        self.good: dict[str, list[str]] = {}
        self.bad: dict[str, list[str]] = {}
        params, expr, layout = [], [], []
        self.odd = False
        self.broken: list[str] = []  # contradicting Param declarations
        for k, n in enumerate(names):
            r = rng.random()
            if k == 0 and r < 0.7 and i:
                ann, decl, good, bad = rng.choice(HEADS)
                expr.append(f"P({n})")
                layout.append(f"P(s.{n})")
            elif k and r < 0.12 and "SubPath" not in "".join(params):
                ann, decl, good, bad = rng.choice(SUBS)
                expr.append(n)
                layout.append(f"s.{n}")
            else:
                ann, decls, templates, good, bad = rng.choice(FIELDS)
                if i == 0:  # in every run: one value written as two texts
                    ann, decls, templates, good, bad = TWICE
                decl = f'Param("@"{rng.choice(decls)})'
                t = rng.choice(templates)
                if not expr:
                    expr.append('P("base")')
                    layout.append('P("base")')
                layout.append(f"T(t{'"' + t.replace('@', 's.' + n) + '"'})")
                if t == "{@}" and rng.random() < 0.5:
                    expr.append(n)  # a bare segment
                else:
                    expr.append(f"T(t{'"' + t.replace('@', n) + '"'})")
                for c in contradictions(ann):
                    self.broken.append((n, f'{n}=Param("{n}"{c})'))
            params.append(f"{n} = {decl.replace('@', n)}")
            self.anns[n], self.good[n], self.bad[n] = ann, good, bad
        self.names = names
        self.form = rng.choice(list(FORMS))
        head = FORMS[self.form].format(c=f"C{i}")
        self.source = [
            *head.split("\n"),
            *(f"    {n}: {a}" for n, a in self.anns.items()),
            *params,
            f"e{i} = {' / '.join(expr)}",
            f"r{i} = Records(C{i}, e{i})",
            # The same paths, by a layout: each name is written once.
            f"l{i} = Records(C{i}, lambda s: {' / '.join(layout)})",
        ]
        self.layout = f"lambda s: {' / '.join(layout)}"

    def value(self, n: str) -> str:
        return self.rng.choice(self.good[n])

    def calls(self) -> list[tuple[str, dict[str, str]]]:
        """(kind, keywords) for each call."""
        rng, out = self.rng, []
        for _ in range(4):
            out.append(("right", {n: self.value(n) for n in self.names}))
        full = {n: self.value(n) for n in self.names}
        gone = rng.choice(self.names)
        out.append(("missing", {n: v for n, v in full.items() if n != gone}))
        out.append(
            ("misspelt", {(n + "x" if n == gone else n): v for n, v in full.items()})
        )
        out.append(("extra", {**full, "other": "1"}))
        for n in self.names:
            for b in self.bad[n]:
                out.append(("type", {**full, n: b}))
        for n, a in self.anns.items():
            if a == "float":
                out.append(("type", {**full, n: "3"}))
            if a == "str":
                out.append(("type", {**full, n: '"a/../b\\0"'}))
        return out


def inhabits(v: Any, shown: str, ns: dict[str, Any]) -> bool:
    """Whether ``v`` is a value of the type a checker showed, by its text."""
    shown = shown.strip()
    m = re.fullmatch(r"Literal\[(.*)\]", shown)
    if m:
        return any(type(v) is type(x) and v == x for x in eval(f"[{m[1]}]", ns))
    if " | " in shown:
        return any(inhabits(v, s, ns) for s in shown.split(" | "))
    if shown == "None":
        return v is None
    if shown == "float":  # what the typing spec says a float annotation means
        return isinstance(v, (int, float))
    return isinstance(v, eval(shown, ns))


def paths_of(p: Program, rendered: list[str], rng: random.Random) -> list[str]:
    """Paths to match: the rendered ones, and each with one part replaced."""
    out = list(dict.fromkeys(rendered))
    for s in list(out):
        parts = re.split(r"([/_.\-])", s)
        for odd in rng.sample(ODD, 4):
            k = rng.randrange(len(parts))
            out.append("".join([*parts[:k], odd, *parts[k + 1 :]]))
            out.append(re.sub(r"[^/]+$", odd.replace("\\", ""), s))
    return list(dict.fromkeys(x for x in out if x))


class Tally:
    def __init__(self) -> None:
        self.n: Counter[str] = Counter()
        self.bad: list[str] = []

    def fail(self, what: str) -> None:
        self.bad.append(what)


def attempt(r: Any, s: str) -> Any:
    try:
        return r.match(s)
    except records.AmbiguousMatchError:
        return "ambiguous"


def runtime(
    programs: list[Program], ns: dict[str, Any], shown: dict[tuple[int, str], str]
) -> Tally:
    """What the program does, against the revealed types ``shown``."""
    t = Tally()
    for p in programs:
        # Made anew, so that a broken rule is in what is generated for it.
        r = records.Records(ns[f"C{p.i}"], ns[f"e{p.i}"])
        f = eval(p.layout, ns)
        laid = records.Records(r.cls, f)
        slow = records.Records(r.cls, f)
        slow._read = lambda s: NotImplemented  # the full search, and every check
        rng = random.Random(p.i)
        rendered = []
        for kind, kw in p.call_list:
            if kind != "right":
                continue
            env = {n: eval(v, ns) for n, v in kw.items()}
            try:
                rendered.append(r.render(**env))
            except ValueError as err:
                t.fail(f"r{p.i}.render({kw}) refused: {err}")
                continue
            # So do the layout, and the layout as the function it is.
            if laid.render(**env) != rendered[-1]:
                t.fail(f"l{p.i} and r{p.i} render {kw} apart")
            if f(r.cls(**env)).render() != rendered[-1]:
                t.fail(f"l{p.i} is not its layout for {kw}")
            # The same bindings through the dynamic API give the same path.
            if r.expr.render(env) != rendered[-1]:
                t.fail(f"r{p.i}: records and expression differ on {kw}")
        for s in paths_of(p, rendered, rng):
            want = attempt(slow, s)
            for x in (r, laid):
                if repr(attempt(x, s)) != repr(want):
                    t.fail(f"r{p.i}/l{p.i}.match({s!r}): {attempt(x, s)}, not {want}")
            try:
                m = r.match(s)
            except records.AmbiguousMatchError:
                t.n["paths, ambiguous"] += 1
                continue
            if m is None:
                t.n["paths, no match"] += 1
                if s in rendered:
                    t.fail(f"r{p.i}: rendered {s!r} but does not match it")
                continue
            t.n["paths, matched"] += 1
            if type(m) is not r.cls:
                t.fail(f"r{p.i}.match({s!r}) is a {type(m)}")
                continue
            if r.expr.render({n: getattr(m, n) for n in p.names}) != str(PurePath(s)):
                t.fail(f"r{p.i}.match({s!r}) = {m} renders elsewhere")
            for n in p.names:
                v = getattr(m, n)
                t.n["recovered values"] += 1
                if not inhabits(v, shown[p.i, n], ns):
                    t.fail(f"r{p.i}.match({s!r}).{n} = {v!r} is no {shown[p.i, n]}")
        for n, decl in p.broken:
            q = ns[f"e{p.i}"].bind({n: eval(f"dict({decl})", ns)[n]})
            t.n["contradictions"] += 1
            try:
                records.Records(r.cls, q)
            except records.RecordError:
                pass
            else:
                t.fail(f"Records(C{p.i}, ...) accepts {decl} for {p.anns[n]}")
    return t


def reason(p: Program, kw: dict[str, str], error: str) -> str | None:
    if any(
        p.anns.get(n) == "float" and re.fullmatch(r"-?\d+", v) for n, v in kw.items()
    ):
        return "an int where a float is asked (the typing spec's promotion)"
    if any("\\0" in v for v in kw.values()):
        return "a text the position cannot hold"
    return None


def main() -> int:
    count = int(sys.argv[1]) if len(sys.argv) > 1 else 150
    rng = random.Random(int(sys.argv[2]) if len(sys.argv) > 2 else 0)
    programs = [Program(i, rng) for i in range(count)]
    lines = PRELUDE.splitlines()
    for p in programs:
        lines += p.source
        p.call_list = p.calls()
    ns: dict[str, Any] = {"__name__": "generated"}
    sys.modules["generated"] = type(sys)("generated")
    ns = sys.modules["generated"].__dict__
    exec("\n".join(lines), ns)

    where: dict[int, tuple[int, str]] = {}
    called: dict[int, tuple[Program, str, dict[str, str]]] = {}
    for p in programs:
        form = "rl"[p.i % 2]
        lines.append(f'm{p.i} = {form}{p.i}.match("x")')
        lines.append(f"assert m{p.i} is not None")
        for n in p.names:
            lines.append(f"reveal_type(m{p.i}.{n})")
            where[len(lines)] = (p.i, n)
        for kind, kw in p.call_list:
            args = ", ".join(f"{n}={v}" for n, v in kw.items())
            lines.append(f"{form}{p.i}.render({args})")
            called[len(lines)] = (p, kind, kw)

    failed = False
    with tempfile.TemporaryDirectory() as d:
        file = Path(d) / "program.py"
        file.write_text("\n".join(lines) + "\n")
        asked = [(c, f) for c in ("pyright", "ty") for f in (errors, reveals)]
        with ThreadPoolExecutor(2) as pool:
            answers = list(pool.map(lambda q: q[1](q[0], file), asked))
    seen: dict[str, tuple[Any, Any]] = {
        "pyright": (answers[0], answers[1]),
        "ty": (answers[2], answers[3]),
    }
    known = {}
    for checker, (errs, types) in seen.items():
        shown = {key: types.get(line, "missing") for line, key in where.items()}
        t = Tally()
        for key, s in shown.items():
            if s == "missing" or "Unknown" in s or "Any" in s:
                t.fail(f"no type for {key}: {s}")
        if not t.bad:
            ran = runtime(programs, ns, shown)
            t.n += ran.n
            t.bad += ran.bad
            known[checker] = shown
        for line in errs - called.keys():
            t.fail(f"unexpected error: {lines[line - 1]}")
        for line, (p, kind, kw) in called.items():
            env = {n: eval(v, ns) for n, v in kw.items()}
            r, wrong = ns[f"{'rl'[p.i % 2]}{p.i}"], line in errs
            try:
                r.render(**env)
                refused = None
            except (TypeError, ValueError) as err:
                refused = f"{type(err).__name__}: {err}"
            t.n[f"{kind} calls"] += 1
            if kind == "right" and wrong:
                t.fail(f"rejects a right call: {lines[line - 1]}")
            elif kind in ("missing", "misspelt", "extra") and not wrong:
                t.fail(f"accepts a {kind} name: {lines[line - 1]}")
            elif refused and not wrong:
                why = reason(p, kw, refused)
                t.n[f"  accepted, refused at run time: {why}"] += 1
                if why not in REASONS:
                    t.fail(f"accepts what fails: {lines[line - 1]}  ({refused})")
            elif wrong and not refused:
                t.fail(f"rejects what runs: {lines[line - 1]}")
            if wrong:
                t.n["wrong calls the checker rejects"] += 1
                try:
                    ns[f"e{p.i}"].render(env)
                    t.n[f"  {kind}: the dynamic API renders it, no error"] += 1
                except ValueError:
                    pass
        print(f"{checker}: {'ok' if not t.bad else 'FAILED'}")
        for k in t.n:
            print(f"  {t.n[k]:6d}  {k}")
        for b in t.bad[:10]:
            print("   !", b)
        failed |= bool(t.bad)

    # Does the harness see a broken rule? The checkers' answers do not change.
    broken = {
        "values are not checked": {
            (records._Type, "has"): lambda self, v: True,
            (records, "_is"): lambda v, k, t, ns: "True",
        },
        "declarations are not compared": {(records, "_agree"): lambda *a: None},
        "a name used twice is read as if once": {
            (records, "_uses"): lambda e: Counter(),
        },
    }
    if not failed:
        for what, rules in broken.items():
            with ExitStack() as stack:
                for (obj, name), new in rules.items():
                    stack.enter_context(mock.patch.object(obj, name, new))
                try:
                    caught = len(runtime(programs, ns, known["pyright"]).bad)
                except Exception as e:  # noqa: BLE001
                    caught = f"{type(e).__name__}"
            print(f"broken: {what}: {caught or 'NOT SEEN'}")
            failed |= not caught
    return failed


if __name__ == "__main__":
    sys.exit(main())

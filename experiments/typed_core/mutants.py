"""Do the typed harnesses see a type that claims too much? Each mutant breaks
one typing rule (or one rule the types rest on) in a copy of the tree, and
the harness named must then fail.

    uv run python experiments/typed_core/mutants.py

Exits non-zero if a mutant survives, or if the unchanged copy fails.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
EXPR, KINDS = "src/wend/_expr.py", "src/wend/_kinds.py"
STEPS, EFFECTS = "src/wend/_experimental/steps.py", "src/wend/effects.py"
PIPELINES = ("pipelines.py", "40", "0")
SOUNDNESS = ("soundness.py", "150", "1")

# (what it breaks, file, passage, replacement, harness)
MUTANTS = [
    (
        "entry evidence takes the kind of either phase",
        EXPR,
        ") -> Checked[C, Unspecified]: ...",
        ") -> Checked[C, K]: ...",
        PIPELINES,
    ),
    (
        "the same, for single expressions",
        EXPR,
        ") -> Checked[C, Unspecified]: ...",
        ") -> Checked[C, K]: ...",
        SOUNDNESS,
    ),
    (
        "exit evidence takes the kind of either phase",
        EXPR,
        ") -> Confirmed[Q, Unspecified]: ...",
        ") -> Confirmed[Q, K]: ...",
        PIPELINES,
    ),
    (
        "exit evidence carries what was required",
        EXPR,
        ") -> Confirmed[Q, Unspecified]: ...",
        ") -> Confirmed[C, Unspecified]: ...",
        PIPELINES,
    ),
    (
        "evidence made by hand takes the type expected",
        KINDS,
        "self: Checked[Never, Unspecified],",
        "self,",
        PIPELINES,
    ),
    (
        "a step's exit is typed as its entry",
        STEPS,
        "def __getitem__[A](self, port: PathExpr[Any, Any, A]) -> Confirmed[A]:",
        "def __getitem__[A](self, port: PathExpr[A, Any, Any]) -> Confirmed[A]:",
        PIPELINES,
    ),
    (
        "a port is said to have ended as asked, whatever the body said",
        STEPS,
        "if at in self._ended and self._is(ending, at):",
        "if at in self._ended:",
        PIPELINES,
    ),
    (
        "a file of an open port has the evidence of the exit when it is named",
        STEPS,
        "/, **open: Any) -> Checked[A]:",
        "/, **open: Any) -> Confirmed[A]:",
        PIPELINES,
    ),
    (
        "a port is found by a key with its base in the other phase",
        STEPS,
        "return e == port and _phases(e) == _phases(port)",
        "return e == port and e.declares == port.declares",
        PIPELINES,
    ),
    (
        "two conditions declare a third",
        EXPR,
        ") -> PathExpr[C | X1 | X2, K, Q]: ...",
        ') -> PathExpr[C | X1 | X2 | Literal["write"], K, Q]: ...',
        PIPELINES,
    ),
    (
        "conditions covariant, so an expected type widens them",
        KINDS,
        'Pre = TypeVar("Pre")',
        'Pre = TypeVar("Pre", covariant=True)',
        ("check.py",),
    ),
    (
        "obligations keep a fact whatever is changed since",
        EFFECTS,
        "            if m is None:\n",
        "            if True:\n",
        PIPELINES,
    ),
]


def run(where: Path, harness: tuple[str, ...]) -> subprocess.CompletedProcess[str]:
    script, *args = harness
    here = where / "experiments/typed_core"
    # The copy's own package, for the program and for both checkers, which
    # find it through the interpreter's search path.
    env = {**os.environ, "PYTHONPATH": str(where / "src")}
    return subprocess.run(
        [sys.executable, str(here / script), *args],
        capture_output=True,
        text=True,
        env=env,
        cwd=where,
    )


def attempt(n: int, base: Path) -> tuple[str, bool, str]:
    what, file, old, new, harness = ("nothing", "", "", "", PIPELINES)
    if n >= 0:
        what, file, old, new, harness = MUTANTS[n]
    where = base / str(n)
    for part in ("src", "experiments/typed_core", "experiments/synthesis"):
        shutil.copytree(ROOT / part, where / part)
    if file:
        text = (where / file).read_text()
        if text.count(old) != 1:
            return what, False, f"the passage occurs {text.count(old)} times"
        (where / file).write_text(text.replace(old, new))
    out = run(where, harness)
    if "Traceback" in out.stderr:  # died, which is not a verdict
        return what, False, out.stderr.strip().splitlines()[-1]
    failed = out.returncode != 0
    why = next(
        (
            x.strip()
            for x in out.stdout.splitlines()
            if any(w in x for w in ("unsound:", "MISMATCH", "wrong at entry"))
            or ("accepted" in x and "accepted 0" not in x)
        ),
        "",
    )
    return what, failed == (n >= 0), why[:150]


def main() -> int:
    ok = True
    with tempfile.TemporaryDirectory() as d, ThreadPoolExecutor(2) as pool:
        for what, met, why in pool.map(
            lambda n: attempt(n, Path(d)), range(-1, len(MUTANTS))
        ):
            ok &= met
            print(f"{'ok      ' if met else 'SURVIVED'} {what}: {why}", flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

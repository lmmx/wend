"""Run Pyright and ty on the typed core and its three guarantees (this
directory), on the encodings compared before it (``prepost/``) and
after it (``alternatives/``), on the
synthesis pipeline (experiments/synthesis) and on typed bindings
(experiments/typed_bindings), and compare their errors with the
``# E:`` markers: each file must have an error on exactly its marked lines
(none, for a file without markers), in both checkers.

    uv run python experiments/typed_core/check.py

The checkers' versions are pinned in checkers.py and fetched with ``uvx``.
"""

from __future__ import annotations

import sys
from pathlib import Path

from checkers import all_errors


HERE = Path(__file__).resolve().parent


SUITES = {
    HERE: ["common.py", "positive.py", "negative.py", "lake.py"],
    HERE / "prepost": [
        "model_a.py",
        "uses_a.py",
        "model_c.py",
        "uses_c.py",
        "tygap.py",
    ],
    HERE / "alternatives": ["evidence_kind.py", "step_forms.py"],
    HERE.parent / "synthesis": ["pipeline.py", "misuse.py"],
    HERE.parent / "typed_bindings": [
        "tstrings.py",
        "param_types.py",
        "rows.py",
        "fields.py",
        "keywords.py",
        "functions.py",
        "uses.py",
    ],
}


def marked(path: Path, checker: str) -> set[int]:
    """Lines marked ``# E:`` (an error in both checkers), and ``# E-ty:`` or
    ``# E-pyright:`` (a known gap of one checker, expected until it is fixed)."""
    return {
        i
        for i, line in enumerate(path.read_text().splitlines(), 1)
        if "# E:" in line or f"# E-{checker}:" in line
    }


def main() -> int:
    ok = True
    for where, names in SUITES.items():
        files = [where / n for n in names]
        for checker in ("pyright", "ty"):
            got = all_errors(checker, files, where)
            for f in files:
                want, have = marked(f, checker), got.get(f.name, set())
                missing, extra = sorted(want - have), sorted(have - want)
                status = "ok" if not (missing or extra) else "MISMATCH"
                ok &= status == "ok"
                print(
                    f"{checker:8s} {f.name:12s} {status}  expected {len(want)}, got {len(have)}"
                    + (f"  missing {missing}" if missing else "")
                    + (f"  unexpected {extra}" if extra else "")
                )
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

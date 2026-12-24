"""Pyright and ty, pinned, and what they say of one file: shared by the
harnesses of this directory. The entries of 2026-10-22 measured Pyright
1.1.407 and ty 0.0.90. CI runs the pinned versions (the ``types`` job of
.github/workflows/test.yml). ``WEND_CHECKERS=latest`` runs the newest ones, to see
what an upgrade would change before the pins move."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path


PYRIGHT = "pyright@1.1.414"
TY = "ty@1.5.0"
if os.environ.get("WEND_CHECKERS") == "latest":
    PYRIGHT, TY = "pyright@latest", "ty@latest"


def _pyright(files: list[Path], cwd: Path | None) -> list[dict]:
    cmd = ["uvx", "-q", PYRIGHT, "--outputjson", "--pythonpath", sys.executable]
    out = subprocess.run(
        [*cmd, *map(str, files)], capture_output=True, text=True, cwd=cwd
    )
    found = json.loads(out.stdout)["generalDiagnostics"]
    for d in found:
        if "range" not in d:  # a file-level failure: report it loudly
            raise RuntimeError(f"pyright: {d['message']}")
    return found


def _ty(files: list[Path], cwd: Path | None) -> list[tuple[str, int, str, str]]:
    cmd = ["uvx", "-q", TY, "check", "--python", sys.executable]
    out = subprocess.run(
        [*cmd, "--output-format", "concise", *map(str, files)],
        capture_output=True,
        text=True,
        cwd=cwd,
    )
    if out.returncode not in (0, 1):  # 2 and above: ty itself failed
        raise RuntimeError(f"ty: {out.stderr}")
    found = []
    for line in out.stdout.splitlines():
        m = re.match(r"(.+?):(\d+):\d+: (\w+)\[[\w-]+\] (.*)$", line)
        if m:
            found.append((Path(m[1]).name, int(m[2]), m[3], m[4]))
    return found


def all_errors(
    checker: str, files: list[Path], cwd: Path | None = None
) -> dict[str, set[int]]:
    """The lines with an error, by file name."""
    out: dict[str, set[int]] = {}
    if checker == "pyright":
        for d in _pyright(files, cwd):
            if d["severity"] == "error":
                line = d["range"]["start"]["line"] + 1
                out.setdefault(Path(d["file"]).name, set()).add(line)
    else:
        for name, line, severity, _ in _ty(files, cwd):
            if severity == "error":
                out.setdefault(name, set()).add(line)
    return out


def errors(checker: str, file: Path) -> set[int]:
    return all_errors(checker, [file]).get(file.name, set())


def reveals(checker: str, file: Path) -> dict[int, str]:
    """The type each ``reveal_type`` shows, by line (one to a line)."""
    out = {}
    if checker == "pyright":
        for d in _pyright([file], None):
            m = re.match(r'Type of "(?:.*)" is "(.*)"$', d["message"], re.S)
            if m:
                out[d["range"]["start"]["line"] + 1] = m[1]
    else:
        for _, line, _, message in _ty([file], None):
            m = re.match(r"Revealed type: `(.*)`$", message)
            if m:
                out[line] = m[1]
    return out

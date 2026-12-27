"""Minimal trace builder matching ``ref_semantics.md`` / ``ref_model.py`` JSONL schema.

Allows minimized counterexamples to be emitted as ``adversarial_traces.jsonl``
and replayed verbatim by both ``ref_model.py`` and Lean 4 ``trace_checker``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class TraceBuilder:
    """Record a single scenario in the ``semantics.md`` JSONL trace format."""

    trace_id: str
    events: list[dict[str, Any]] = field(default_factory=list)

    def enter(
        self,
        *,
        run: int,
        step: str,
        key: str,
        ports: dict[str, dict[str, Any]],
        found: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        self.events.append(
            {
                "do": "enter",
                "run": run,
                "step": step,
                "key": key,
                "ports": ports,
                "found": found if found is not None else {},
            }
        )

    def exit(
        self,
        *,
        run: int,
        raised: bool,
        named: list[dict[str, Any]],
        listing: dict[str, list[str] | None],
        sealed: bool,
        endings: list[list[str]] | None = None,
        unsearched: list[str] | None = None,
    ) -> None:
        ev: dict[str, Any] = {
            "do": "exit",
            "run": run,
            "raised": raised,
            "named": named,
            "listing": listing,
            "sealed": sealed,
        }
        if sealed:
            ev["endings"] = endings if endings is not None else []
            ev["unsearched"] = unsearched if unsearched is not None else []
        self.events.append(ev)

    def since(self, *, run: int, doubts: list[list[Any]]) -> None:
        self.events.append({"do": "since", "run": run, "doubts": doubts})

    def gather(
        self,
        *,
        step: str,
        port: str,
        of: list[str],
        files: list[str] | None,
    ) -> None:
        self.events.append(
            {"do": "gather", "step": step, "port": port, "of": of, "files": files}
        )

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.trace_id, "events": self.events}


def port_spec(
    files: list[str],
    verbs: list[str],
    *,
    needs: bool = False,
    makes: bool = False,
    searched: bool = True,
) -> dict[str, Any]:
    return {
        "files": files,
        "verbs": verbs,
        "needs": needs,
        "makes": makes,
        "searched": searched,
    }


def named_entry(
    *,
    port: str,
    file: str,
    before: list[Any] | None,
    since: int,
    after: list[Any] | None,
    keep: bool = False,
    folder: bool = False,
) -> dict[str, Any]:
    return {
        "port": port,
        "file": file,
        "folder": folder,
        "keep": keep,
        "before": before,
        "since": since,
        "after": after,
    }


def seen_look(file_id: str, size: int, mtime_ns: int, ctime_ns: int) -> list[Any]:
    return [file_id, size, mtime_ns, ctime_ns]


def write_traces(path: Path, traces: list[dict[str, Any]]) -> None:
    lines = [json.dumps(t, separators=(",", ":")) for t in traces]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")

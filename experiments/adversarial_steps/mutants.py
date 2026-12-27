"""Mutation testing suite against BOTH ``ref_model.py`` (rules R1-R7) and
``target_data_steps.py`` (implementation).

Measures which adversarial checks catch which faults, and honestly reports any
surviving mutants (with why they survived).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from ._loader import HERE, load_data_steps, load_ref_model
from .attacks import (
    run_front1_fan_out,
    run_front2_retries,
    run_front3_provenance,
    run_front4_stealth,
    run_front5_clock_and_env,
)


@dataclass(frozen=True)
class Mutant:
    mutant_id: str
    target: str  # "ref_model" or "data_steps"
    description: str
    old: str
    new: str


@dataclass(frozen=True)
class MutantOutcome:
    mutant_id: str
    target: str
    description: str
    killed: bool
    caught_by: str


REF_MODEL_MUTANTS: list[Mutant] = [
    Mutant(
        "M-R1-ignore-ctime-alone",
        "ref_model",
        "R1: treat ctime-only change as unchanged instead of unknown",
        '    if before[3] != after[3]:\n        return "unknown"',
        '    if before[3] != after[3]:\n        return "unchanged"',
    ),
    Mutant(
        "M-R1-drop-coarse-tick",
        "ref_model",
        "R1: ignore 2s coarse tick (always use 20ms)",
        "    recent = after[3] >= since - (COARSE if whole else TICK)",
        "    recent = after[3] >= since - TICK",
    ),
    Mutant(
        "M-R1-drop-recent-check",
        "ref_model",
        "R1: always return unchanged when stats match (skip clock tick)",
        '    return "unknown" if recent else "unchanged"',
        '    return "unchanged"',
    ),
    Mutant(
        "M-R1-hidden-is-unchanged",
        "ref_model",
        "R1: treat hidden look as unchanged instead of unknown",
        '    if not before or not after:\n        return "unknown"',
        '    if not before or not after:\n        return "unchanged"',
    ),
    Mutant(
        "M-R2-ignore-concurrent-writer",
        "ref_model",
        "R2: mark created/changed output as produced even when by=True",
        '    if how in ("created", "changed"):\n        return "unverified" if by else "produced"',
        '    if how in ("created", "changed"):\n        return "produced"',
    ),
    Mutant(
        "M-R2-keep-unknown-is-retained",
        "ref_model",
        "R2: allow keep() with unknown change to yield retained",
        '        return {"unchanged": "retained", "unknown": "unverified"}.get(how, "refused")',
        '        return {"unchanged": "retained", "unknown": "retained"}.get(how, "refused")',
    ),
    Mutant(
        "M-R2-drop-only-read-hidden-check",
        "ref_model",
        "R2: ignore hidden/folder change on only-read port under concurrent writer",
        '        return "unverified" if by and (hidden if reads else how == "removed") else "observed"',
        '        return "unverified" if by and (how == "removed") else "observed"',
    ),
    Mutant(
        "M-R3-allow-unlisted-files",
        "ref_model",
        "R3: ignore unlisted files on searched port at exit",
        "            if listing[p] is None or set(listing[p]) - named:\n                return False",
        "            if listing[p] is None:\n                return False",
    ),
    Mutant(
        "M-R3-allow-failed-listing",
        "ref_model",
        "R3: treat unreadable listing (None) as empty",
        "            if listing[p] is None or set(listing[p]) - named:\n                return False",
        "            if listing[p] is not None and set(listing[p]) - named:\n                return False",
    ),
    Mutant(
        "M-R6-skip-aborted-doubts",
        "ref_model",
        "R6: ignore aborted runs when computing doubts",
        "                if y is not x and y.began and (y.end is None or y.end > x.sealing):",
        "                if y is not x and y.endings is not None and (y.end is None or y.end > x.sealing):",
    ),
    Mutant(
        "M-R6-skip-unsearched-doubts",
        "ref_model",
        "R6: return no doubts for unsearched ports",
        "            of = port.files if port.searched else {f for q, f in x.endings if q == p}",
        "            of = port.files if port.searched else set()",
    ),
    Mutant(
        "M-R7-allow-empty-gather",
        "ref_model",
        "R7: allow gather with empty key list",
        "        if not of:\n            return None",
        "        if not of:\n            return []",
    ),
    Mutant(
        "M-R7-skip-unsearched-flaw",
        "ref_model",
        "R7: ignore unsearched ports in flaw check",
        '        return bool(x.unsearched & ports) or "unverified" in ends',
        '        return "unverified" in ends',
    ),
    Mutant(
        "M-R7-skip-unverified-flaw",
        "ref_model",
        "R7: ignore unverified endings in flaw check",
        '        return bool(x.unsearched & ports) or "unverified" in ends',
        "        return bool(x.unsearched & ports)",
    ),
    Mutant(
        "M-R7-skip-rests-on",
        "ref_model",
        "R7.5: skip transitive rests-on provenance check",
        "        return sorted(out) if self.rests(whole) else None",
        "        return sorted(out)",
    ),
]


DATA_STEPS_MUTANTS: list[Mutant] = [
    Mutant(
        "M-DS-skip-empty-decl-check",
        "data_steps",
        "Runs.__init__: allow paths with no verbs and no requires(Exists)",
        '            if not self._verbs[name] and "exists" not in e.declares.requires:\n                raise ValueError(',
        '            if False:\n                raise ValueError(',
    ),
    Mutant(
        "M-DS-skip-retry-hazard",
        "data_steps",
        "Runs.retry: stop flagging delete+exists hazards",
        '                if "delete" in verbs and needs & {"exists", "read", "list"}:\n                    kind = "hazard"',
        '                if False:\n                    kind = "hazard"',
    ),
    Mutant(
        "M-DS-store-keep-unchanged",
        "data_steps",
        "_change: treat equal store metadata as unchanged",
        '        return "unknown" if before == after else "changed"',
        '        return "unchanged" if before == after else "changed"',
    ),
    Mutant(
        "M-DS-ignore-ctime-alone",
        "data_steps",
        "_change: treat ctime-only change as unchanged",
        '    if before[4] != after[4]:  # its mode or links, or a rewrite with its time put back\n        return "unknown"',
        '    if before[4] != after[4]:\n        return "unchanged"',
    ),
    Mutant(
        "M-DS-drop-coarse-tick",
        "data_steps",
        "_change: ignore 2s coarse tick (always use 20ms)",
        "    tick = _COARSE_NS if whole else _TICK_NS",
        "    tick = _TICK_NS",
    ),
    Mutant(
        "M-DS-allow-only-read-mutation",
        "data_steps",
        "_seal: skip check that only-read files stay identical",
        "            if n.before != after and self._only_read(name):\n                raise ConditionError(",
        "            if False:\n                raise ConditionError(",
    ),
    Mutant(
        "M-DS-allow-unlisted-exit",
        "data_steps",
        "_seal: skip unlisted-file check on searched ports",
        "            if left := self._unlisted(name):\n                raise PathExistsError(",
        "            if False:\n                raise PathExistsError(",
    ),
    Mutant(
        "M-DS-ignore-concurrent-writer",
        "data_steps",
        "_how: ignore concurrent writer when assigning Produced",
        '        if change in ("created", "changed"):\n            return f"{by!r} may have written it" if by else Produced',
        '        if change in ("created", "changed"):\n            return Produced',
    ),
    Mutant(
        "M-DS-ignore-concurrent-same-key",
        "data_steps",
        "History._start: allow overlapping runs of the same key",
        "            if last is not None and self._events[id(last)].end is None:\n                raise UnsettledError(",
        "            if False:\n                raise UnsettledError(",
    ),
    Mutant(
        "M-DS-allow-cross-history-receipt",
        "data_steps",
        "History._since: stop rejecting receipts from another History",
        "        if mine is None or mine.sealing is None:\n            raise UnsettledError(",
        "        if mine is None:\n            return ()\n        if mine.sealing is None:\n            raise UnsettledError(",
    ),
    Mutant(
        "M-DS-skip-unsearched-doubt",
        "data_steps",
        "_doubtful: drop doubts for unsearched ports",
        "    if p not in x.unsearched:\n        return True\n    return any(_reaches(y, q, o.path) for o in x.outcomes if o.port == p)",
        "    if p not in x.unsearched:\n        return True\n    return False",
    ),
    Mutant(
        "M-DS-gather-skip-inputs",
        "data_steps",
        "History.gather: check only target port, skip _inputs()",
        "        ports = dict.fromkeys(runs._inputs(), _PUTS) | {name: _CHANGES}",
        "        ports = {name: _CHANGES}",
    ),
    Mutant(
        "M-DS-gather-skip-origins",
        "data_steps",
        "History.gather: skip transitive _origins check",
        "        if not wrong:\n            wrong = _origins(receipts, events)",
        "        if False:\n            wrong = _origins(receipts, events)",
    ),
    Mutant(
        "M-DS-skip-ambiguous-glob",
        "data_steps",
        "Run._search: drop ambiguous matches during glob",
        "            return {Path(m.path) for m in matches} | {Path(x.path) for x in two}",
        "            return {Path(m.path) for m in matches}",
    ),
    Mutant(
        "M-DS-ignore-flaw-unsearched",
        "data_steps",
        "_flaw: ignore unsearched ports",
        '    if missed := receipt.unsearched & ports:\n        return f"which may have left files of {sorted(missed)}"',
        '    if False:\n        return ""',
    ),
    Mutant(
        "M-DS-ignore-flaw-unverified",
        "data_steps",
        "_flaw: ignore unverified outcomes",
        "        if o.port in ports and isinstance(o, Unverified):",
        "        if False:",
    ),
]


def _load_traces() -> list[dict[str, Any]]:
    traces: list[dict[str, Any]] = []
    for path in (HERE / "adversarial_traces.jsonl",):
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    traces.append(json.loads(line))
    return traces


def _run_ref_model_checks(mod: Any, traces: list[dict[str, Any]]) -> None:
    """Replay adversarial traces + small targeted assertions for rule mutants."""
    for t in traces:
        mod.replay(t)
    # Targeted checks for rule clauses not covered by the 8 traces alone:
    p = mod.Port({"f"}, {"create"}, needs=False, makes=True, searched=True)
    # M-R1-ignore-ctime-alone
    assert mod.change(["a", 1, 100, 100], ["a", 1, 100, 200], 500) == "unknown"
    # M-R1-hidden-is-unchanged
    assert mod.change([], ["a", 1, 100, 100], 500) == "unknown"
    # M-R2-keep-unknown-is-retained
    assert mod.ending(p, False, {"before": ["a", 1, 100, 100], "keep": True}, ["a", 1, 100, 100], "unknown", False, False) == "unverified"
    # M-R2-drop-only-read-hidden-check
    pr = mod.Port({"f"}, {"read"}, needs=True, makes=False, searched=True)
    assert mod.ending(pr, True, {"before": ["a", 1, 100, 100], "keep": False}, ["a", 1, 100, 100], "unknown", True, False) == "unverified"
    # M-R3-allow-unlisted-files
    h = mod.History()
    r = mod.Run(1, "k", "s", {"out": p}, h.tick())
    r.began = h.tick()
    h.runs[1] = r
    r.sealing = h.tick()
    assert not h.seal(r, {}, {"out": ["f"]})
    # M-R3-allow-failed-listing
    assert not h.seal(r, {}, {"out": None})
    # M-R6-skip-aborted-doubts
    h2 = mod.History()
    r1 = mod.Run(1, "a", "s", {"out": p}, h2.tick())
    r1.began = h2.tick()
    h2.runs[1] = r1
    r1.sealing = h2.tick()
    assert h2.seal(r1, {}, {"out": []})
    r1.end = h2.tick()
    r2 = mod.Run(2, "b", "s", {"out": p}, h2.tick())
    r2.began = h2.tick()
    h2.runs[2] = r2
    r2.sealing = h2.tick()
    r2.end = h2.tick()  # aborted (endings is None)
    assert h2.since(r1) != set()
    # M-R7-allow-empty-gather
    assert h2.gather("s", "out", []) is None


def run_mutation_suite() -> list[MutantOutcome]:
    outcomes: list[MutantOutcome] = []
    traces = _load_traces()

    ref_src = (HERE / "ref_model.py").read_text(encoding="utf-8")
    for m in REF_MODEL_MUTANTS:
        assert ref_src.count(m.old) == 1, f"{m.mutant_id} pattern count != 1"
        mutated = ref_src.replace(m.old, m.new, 1)
        mod = load_ref_model(mutated, module_name=f"_mut_{m.mutant_id}")
        try:
            _run_ref_model_checks(mod, traces)
            outcomes.append(MutantOutcome(m.mutant_id, m.target, m.description, False, "SURVIVED"))
        except BaseException as exc:
            outcomes.append(
                MutantOutcome(m.mutant_id, m.target, m.description, True, f"{type(exc).__name__}: {exc}"[:100])
            )

    ds_src = (HERE / "target_data_steps.py").read_text(encoding="utf-8")
    runners = [
        ("F1", run_front1_fan_out),
        ("F2", run_front2_retries),
        ("F3", run_front3_provenance),
        ("F4", run_front4_stealth),
        ("F5", run_front5_clock_and_env),
    ]
    for m in DATA_STEPS_MUTANTS:
        assert ds_src.count(m.old) == 1, f"{m.mutant_id} pattern count != 1"
        mutated = ds_src.replace(m.old, m.new, 1)
        mod = load_data_steps(mutated, module_name=f"_mut_{m.mutant_id}")
        caught_by = "SURVIVED"
        killed = False
        for front_name, fn in runners:
            try:
                fn(mod)
            except BaseException as exc:
                killed = True
                caught_by = f"{front_name} ({type(exc).__name__})"
                break
        outcomes.append(MutantOutcome(m.mutant_id, m.target, m.description, killed, caught_by))

    return outcomes


if __name__ == "__main__":
    results = run_mutation_suite()
    ref = [r for r in results if r.target == "ref_model"]
    ds = [r for r in results if r.target == "data_steps"]
    print(f"ref_model mutants killed:  {sum(r.killed for r in ref)}/{len(ref)}")
    for r in ref:
        print(f"  [{'KILLED' if r.killed else 'SURV  '}] {r.mutant_id:34s} <- {r.caught_by}")
    print(f"data_steps mutants killed: {sum(r.killed for r in ds)}/{len(ds)}")
    for r in ds:
        print(f"  [{'KILLED' if r.killed else 'SURV  '}] {r.mutant_id:34s} <- {r.caught_by}")

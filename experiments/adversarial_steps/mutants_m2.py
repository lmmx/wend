"""Milestone 2 mutation suite targeting converged ``successor.py``."""

from __future__ import annotations

from ._loader import load_successor_m2, successor_m2_source
from .attacks_m2 import run_m2_attacks
from .mutants import Mutant, MutantOutcome


SUCCESSOR_M2_MUTANTS: list[Mutant] = [
    Mutant(
        "M-M2-drop-norm-double-slash",
        "successor_m2",
        "_norm_leading_double_slash: stop collapsing leading // to /",
        '    if isinstance(expr.head, Root) and expr.head.anchor == "//":\n        return PathExpr(Root("/"), expr.parts)',
        "    if False:\n        return PathExpr(Root('/'), expr.parts)",
    ),
    Mutant(
        "M-M2-revert-identity-folding",
        "successor_m2",
        "_identity: revert to lossy string folding of int/float/bool/str",
        "    return runs, tuple((n, type(env[n]), repr(env[n])) for n in sorted(env))",
        "    return runs, tuple(str(int(env[n])) if isinstance(env[n], (int, float)) and env[n] == env[n] // 1 else str(env[n]) for n in sorted(env))",
    ),
    Mutant(
        "M-M2-revert-gather-str-cmp",
        "successor_m2",
        "History.gather: compare bindings with str() instead of _alike()",
        "            if any(not _alike(run.bindings[k], v) for k, v in env.items()):",
        "            if any(str(run.bindings[k]) != str(v) for k, v in env.items()):",
    ),
    Mutant(
        "M-M2-revert-inputs-includes-outputs",
        "successor_m2",
        "Runs._inputs: include 'exists' on output ports (re-poisons per_key)",
        '            or ("exists" in e.declares.requires and not self._outputs(k))',
        '            or ("exists" in e.declares.requires)',
    ),
    Mutant(
        "M-M2-origins-skip-scoped-added",
        "successor_m2",
        "_origins: skip non-makes added check even for target port",
        "                o.port in scoped_ports\n                and r.run.runs._outputs(o.port)",
        "                False\n                and r.run.runs._outputs(o.port)",
    ),
    Mutant(
        "M-M2-origins-unscoped-added",
        "successor_m2",
        "_origins: ignore scoped_ports filter on non-makes outputs",
        "                o.port in scoped_ports\n                and r.run.runs._outputs(o.port)",
        "                True\n                and r.run.runs._outputs(o.port)",
    ),
    Mutant(
        "M-M2-skip-resting-on-check",
        "successor_m2",
        "Runs.enter: skip resting_on standing verification",
        "            if upstream:",
        "            if False:",
    ),
    Mutant(
        "M-M2-since-ignore-ports-filter",
        "successor_m2",
        "History.since: ignore ports= filter and check all ports",
        "        if ports is None:\n            selected: Iterable[str] = known",
        "        if True:\n            selected: Iterable[str] = known",
    ),
    Mutant(
        "M-M2-crossings-bool-allowed",
        "successor_m2",
        "Crossings.__bool__: allow implicit truthiness",
        '    def __bool__(self) -> bool:\n        raise TypeError("ask a Crossings for its `apart` or its `links`")',
        "    def __bool__(self) -> bool:\n        return not self.links",
    ),
    Mutant(
        "M-M2-skip-head-param-warning",
        "successor_m2",
        "Runs.__init__: suppress WendWarning when key HeadParam disables owns()",
        "                warnings.warn(",
        "                False and warnings.warn(",
    ),
]


def run_m2_mutation_suite() -> list[MutantOutcome]:
    src = successor_m2_source()
    outcomes: list[MutantOutcome] = []
    for m in SUCCESSOR_M2_MUTANTS:
        assert src.count(m.old) == 1, f"{m.mutant_id} pattern count != 1 (got {src.count(m.old)})"
        mutated = src.replace(m.old, m.new, 1)
        mod = load_successor_m2(mutated, module_name=f"_mut_{m.mutant_id}")
        try:
            run_m2_attacks(mod)
            outcomes.append(MutantOutcome(m.mutant_id, m.target, m.description, False, "SURVIVED"))
        except BaseException as exc:
            outcomes.append(
                MutantOutcome(m.mutant_id, m.target, m.description, True, f"{type(exc).__name__}: {exc}"[:100])
            )
    return outcomes


if __name__ == "__main__":
    results = run_m2_mutation_suite()
    print(f"successor_m2 mutants killed: {sum(r.killed for r in results)}/{len(results)}")
    for r in results:
        print(f"  [{'KILLED' if r.killed else 'SURV  '}] {r.mutant_id:38s} <- {r.caught_by}")

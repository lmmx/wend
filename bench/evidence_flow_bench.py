"""Quantitative benchmark for `wend._experimental.evidence_flow`.

Generates multi-stage pipelines (90 pipelines: 30 each across seeds 0, 1, 2) on
real disk and measures:

1. Under **closed world** (all mutations declared & reported to `EvidenceLedger`):
   - obligations/checks soundly propagated without re-statting
     (direct retained beliefs, `entail_exists`/`entail_dir`, `derive_ancestor_dir`,
     `derive_absent_descendant`, `transport`)
   - beliefs invalidated by intervening mutations
   - obligations requiring an external check (first observation or after invalidation)
   - false-belief rate on real disk (**must be 0%**)
   - mean ledger overhead per step (microseconds)
2. Under an **external concurrent writer** (deletes/overwrites unseen by ledger):
   - exact count and % of active beliefs falsified on real disk
3. Under **symlink redirection / aliasing** (file or base symlinked outside):
   - exact count and % of active beliefs falsified on real disk
4. Under a **case-insensitive store** with mixed-case writes/deletes:
   - naive `platform="posix_cs"` false-belief rate vs `platform="posix_ci"` (**0%**)

Run:
    uv run --no-sync python bench/evidence_flow_bench.py
"""

from __future__ import annotations

import random
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import Any

from wend import (
    Absent,
    Checked,
    Creatable,
    Dir,
    Exists,
    File,
    Listable,
    P,
    Readable,
    Step,
    Under,
    Writable,
)
from wend._experimental.evidence_flow import (
    Believed,
    EvidenceLedger,
    entail_dir,
    entail_exists,
    strictly_below,
)
from wend.conditions import ATOMS, check_conditions
from wend.errors import ConditionError, IndeterminateError


CONDITION_BY_ATOM = {atom: cond for cond, atom in ATOMS.items()}
SEEDS = (0, 1, 2)
PIPELINES_PER_SEED = 30

FILES = (
    "raw/green/g_01.csv",
    "raw/yellow/y_01.csv",
    "trips/month=01/part.parquet",
    "monthly/green/m_01.parquet",
    "monthly/green/m_01.json",
    "report.html",
)
DIRS = ("raw", "raw/green", "raw/yellow", "trips/month=01", "monthly/green")


def _holds_on_disk(path: Path, atom: str, bases: tuple[Path, ...] = ()) -> bool:
    conds = [CONDITION_BY_ATOM[atom], *(Under(b) for b in bases)]
    try:
        check_conditions(str(path), tuple(conds), {}, None)
    except (ConditionError, IndeterminateError):
        return False
    return True


def _has_valid_belief(
    ledger: EvidenceLedger, path: Path, atom: str
) -> tuple[bool, str | None]:
    """Return `(covered, rule)` if a valid ledger belief covers `(path, atom)`."""
    for b in ledger.active_beliefs():
        if b.path == path and atom in b.atoms:
            return True, b.rule
        # Same-phase entailment from a valid read/list belief
        if b.path == path and atom == "exists" and "read" in b.atoms:
            return True, "entail_exists"
        if b.path == path and atom in ("exists", "dir") and "list" in b.atoms:
            return True, "entail_dir"
    return False, None


def _try_derive_before_check(
    ledger: EvidenceLedger, path: Path, atom: str
) -> Believed[Any, Any] | None:
    """Attempt structural propagation (`ancestor_dir` or `absent_descendant`)."""
    if atom in ("exists", "dir"):
        for b in ledger.active_beliefs():
            if (b.atoms & {"exists", "read", "list"}) and strictly_below(
                b.path, path, ledger.platform
            ):
                return ledger.derive_ancestor_dir(b, path)
    if atom == "absent":
        for b in ledger.active_beliefs():
            if "absent" in b.atoms and strictly_below(path, b.path, ledger.platform):
                return ledger.derive_absent_descendant(b, path)
    return None


def _build_pipeline_steps(
    root: Path, rng: random.Random
) -> list[tuple[str, str, str]]:
    """Generate a 4–8 step realistic pipeline: `(kind, rel_path, target_or_empty)`."""
    steps: list[tuple[str, str, str]] = []
    made: list[str] = []
    n_steps = rng.randint(4, 8)
    for _ in range(n_steps):
        choices: list[str] = ["make_new"]
        if made:
            choices.extend(["read", "list_parent", "read_twice", "check_ancestor"])
            if rng.random() < 0.45:
                choices.append("rewrite")
            if rng.random() < 0.35:
                choices.append("purge")
        if rng.random() < 0.3:
            choices.append("check_absent_tree")
        kind = rng.choice(choices)
        if kind == "make_new":
            remaining = [f for f in FILES if f not in made]
            if not remaining:
                f = rng.choice(made)
                steps.append(("read", f, ""))
            else:
                f = rng.choice(remaining)
                steps.append(("make", f, ""))
                made.append(f)
        elif kind == "read":
            steps.append(("read", rng.choice(made), ""))
        elif kind == "read_twice":
            f = rng.choice(made)
            steps.append(("read", f, ""))
            steps.append(("read_exists_only", f, ""))
        elif kind == "list_parent":
            f = rng.choice(made)
            parent = str(Path(f).parent)
            steps.append(("list_dir", parent, ""))
        elif kind == "check_ancestor":
            f = rng.choice(made)
            parent = str(Path(f).parent)
            steps.append(("check_dir_exists", parent, ""))
        elif kind == "rewrite":
            steps.append(("rewrite", rng.choice(made), ""))
        elif kind == "purge":
            f = rng.choice(made)
            made.remove(f)
            steps.append(("purge", f, ""))
        elif kind == "check_absent_tree":
            steps.append(("absent_tree", "staging/tmp_dir", "staging/tmp_dir/sub/a.tmp"))
    return steps


def run_closed_world_bench() -> dict[str, Any]:
    counts: Counter[str] = Counter()
    rule_counts: Counter[str] = Counter()
    total_steps = 0
    total_ledger_ns = 0
    total_belief_checks = 0
    false_beliefs = 0
    invalidated_total = 0
    seen_paths: set[Path] = set()

    with tempfile.TemporaryDirectory(prefix="wend_ef_bench_cw_") as base_tmp:
        base = Path(base_tmp)
        for seed in SEEDS:
            for idx in range(PIPELINES_PER_SEED):
                rng = random.Random(seed * 1000 + idx)
                root = base / f"s{seed}_p{idx}"
                root.mkdir(parents=True)
                ledger = EvidenceLedger(platform="posix_cs")
                plan = _build_pipeline_steps(root, rng)
                had_invalidated: set[Path] = set()

                for kind, rel, extra in plan:
                    total_steps += 1
                    p = root / rel
                    t0 = time.perf_counter_ns()

                    if kind == "make":
                        # Check absent & creatable
                        for atom in ("absent", "create"):
                            counts["obligations"] += 1
                            ok, rule = _has_valid_belief(ledger, p, atom)
                            if ok:
                                counts["propagated"] += 1
                                rule_counts[rule or "direct"] += 1
                            elif p in had_invalidated:
                                counts["recheck_after_invalidation"] += 1
                            else:
                                counts["external_check"] += 1
                        expr = P(p).requires(Absent, Creatable, Under(P(root))).ensures(
                            File, Exists, Under(P(root))
                        )
                        with ledger.run_step(Step(out=expr)):
                            p.parent.mkdir(parents=True, exist_ok=True)
                            p.write_text("v1")
                        had_invalidated.add(p)
                        invalidated_total += 1
                        seen_paths.add(p)

                    elif kind == "read":
                        for atom in ("file", "exists", "read"):
                            counts["obligations"] += 1
                            ok, rule = _has_valid_belief(ledger, p, atom)
                            if ok:
                                counts["propagated"] += 1
                                rule_counts[rule or "direct"] += 1
                            elif p in had_invalidated:
                                counts["recheck_after_invalidation"] += 1
                            else:
                                counts["external_check"] += 1
                        expr = P(p).requires(File, Exists, Readable, Under(P(root)))
                        ev = expr.checked()
                        _ = entail_exists(ev)
                        ledger.record(ev, target=expr)

                    elif kind == "read_exists_only":
                        counts["obligations"] += 1
                        ok, rule = _has_valid_belief(ledger, p, "exists")
                        if ok:
                            counts["propagated"] += 1
                            rule_counts[rule or "direct"] += 1
                        else:
                            counts["external_check"] += 1
                        # Also exercise identity transport on the same concrete path
                        for b in ledger.active_beliefs():
                            if b.path == p and "read" in b.atoms:
                                ledger.transport(b, P(root) / rel)
                                break

                    elif kind == "list_dir":
                        for atom in ("dir", "exists", "list"):
                            counts["obligations"] += 1
                            ok, rule = _has_valid_belief(ledger, p, atom)
                            if ok:
                                counts["propagated"] += 1
                                rule_counts[rule or "direct"] += 1
                            elif p in had_invalidated:
                                counts["recheck_after_invalidation"] += 1
                            else:
                                counts["external_check"] += 1
                        expr = P(p).requires(Dir, Exists, Listable)
                        ev = expr.checked()
                        _ = entail_dir(ev)
                        ledger.record(ev, target=expr)

                    elif kind == "check_dir_exists":
                        for atom in ("exists", "dir"):
                            counts["obligations"] += 1
                            ok, rule = _has_valid_belief(ledger, p, atom)
                            if ok:
                                counts["propagated"] += 1
                                rule_counts[rule or "direct"] += 1
                            else:
                                derived = _try_derive_before_check(ledger, p, atom)
                                if derived is not None:
                                    counts["propagated"] += 1
                                    rule_counts[derived.rule] += 1
                                elif p in had_invalidated:
                                    counts["recheck_after_invalidation"] += 1
                                else:
                                    counts["external_check"] += 1

                    elif kind == "rewrite":
                        counts["obligations"] += 1
                        ok, rule = _has_valid_belief(ledger, p, "write")
                        if ok:
                            counts["propagated"] += 1
                            rule_counts[rule or "direct"] += 1
                        else:
                            counts["external_check"] += 1
                        expr = P(p).requires(Writable).ensures(File, Exists)
                        with ledger.run_step(Step(out=expr)):
                            p.write_text("v2")
                        had_invalidated.add(p)
                        invalidated_total += 1

                    elif kind == "purge":
                        for atom in ("file", "exists"):
                            counts["obligations"] += 1
                            ok, rule = _has_valid_belief(ledger, p, atom)
                            if ok:
                                counts["propagated"] += 1
                                rule_counts[rule or "direct"] += 1
                            elif p in had_invalidated:
                                counts["recheck_after_invalidation"] += 1
                            else:
                                counts["external_check"] += 1
                        expr = P(p).requires(File, Exists).ensures(Absent)
                        with ledger.run_step(Step(old=expr)):
                            p.unlink()
                        had_invalidated.add(p)
                        invalidated_total += 1

                    elif kind == "absent_tree":
                        ev = P(p).requires(Absent).checked()
                        ledger.record(ev, target=P(p))
                        child = root / extra
                        counts["obligations"] += 1
                        derived = _try_derive_before_check(ledger, child, "absent")
                        if derived is not None:
                            counts["propagated"] += 1
                            rule_counts[derived.rule] += 1
                        else:
                            counts["external_check"] += 1

                    total_ledger_ns += time.perf_counter_ns() - t0

                    # Verify EVERY active belief against real disk
                    for b in ledger.active_beliefs():
                        for atom in b.atoms:
                            total_belief_checks += 1
                            if not _holds_on_disk(b.path, atom, b.bases):
                                false_beliefs += 1

    return {
        "pipelines": len(SEEDS) * PIPELINES_PER_SEED,
        "steps": total_steps,
        "obligations": counts["obligations"],
        "propagated": counts["propagated"],
        "recheck_after_invalidation": counts["recheck_after_invalidation"],
        "external_check": counts["external_check"],
        "invalidating_mutations": invalidated_total,
        "rule_counts": dict(rule_counts),
        "belief_checks": total_belief_checks,
        "false_beliefs": false_beliefs,
        "mean_step_us": (total_ledger_ns / max(total_steps, 1)) / 1_000.0,
    }


def run_adversarial_bench() -> dict[str, Any]:
    # 1. External concurrent writer (unseen deletions)
    ext_total = 0
    ext_false = 0
    # 2. Symlink redirection / aliasing (file or base redirected outside)
    sym_total = 0
    sym_false = 0

    with tempfile.TemporaryDirectory(prefix="wend_ef_bench_adv_") as base_tmp:
        base = Path(base_tmp)
        outside = base / "_outside"
        outside.mkdir()
        (outside / "secret.csv").write_text("secret")

        for seed in SEEDS:
            for idx in range(PIPELINES_PER_SEED):
                rng = random.Random(10_000 + seed * 1000 + idx)

                # External writer scenario
                root_w = base / f"w_s{seed}_p{idx}"
                root_w.mkdir(parents=True)
                led_w = EvidenceLedger(platform="posix_cs")
                created: list[Path] = []
                for rel in FILES[:4]:
                    p = root_w / rel
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text("ok")
                    led_w.record(P(p).requires(File, Exists, Readable).checked())
                    created.append(p)
                # External writer deletes 1–2 files without calling led_w.mutate
                for victim in rng.sample(created, k=rng.randint(1, 2)):
                    victim.unlink()
                for b in led_w.active_beliefs():
                    for atom in b.atoms:
                        ext_total += 1
                        if not _holds_on_disk(b.path, atom, b.bases):
                            ext_false += 1

                # Symlink redirection scenario
                root_s = base / f"s_s{seed}_p{idx}"
                raw_dir = root_s / "raw"
                raw_dir.mkdir(parents=True)
                target = raw_dir / "a.csv"
                target.write_text("ok")
                led_s = EvidenceLedger(platform="posix_cs")
                expr = P(target).requires(File, Exists, Readable, Under(P(raw_dir)))
                led_s.record(expr.checked(), target=expr)
                # Also derive ancestor directory belief
                led_s.derive_ancestor_dir(expr.checked(), raw_dir)
                # External process swaps file for symlink pointing outside base
                if rng.random() < 0.7:
                    target.unlink()
                    target.symlink_to(outside / "secret.csv")
                else:
                    # Swap parent dir for symlink pointing outside
                    raw_dir.rename(root_s / "raw.old")
                    raw_dir.symlink_to(outside)
                for b in led_s.active_beliefs():
                    for atom in b.atoms:
                        sym_total += 1
                        if not _holds_on_disk(b.path, atom, b.bases):
                            sym_false += 1

    # 3. Case-insensitive store vs naive posix_cs ledger
    ci_total = 0
    ci_false_cs = 0
    ci_false_ci = 0
    for seed in SEEDS:
        for idx in range(PIPELINES_PER_SEED):
            rng = random.Random(20_000 + seed * 1000 + idx)
            rel = rng.choice(FILES)
            flipped = "/".join(
                seg.upper() if i % 2 == 0 else seg
                for i, seg in enumerate(Path(rel).parts)
            )
            ev = Checked(Path(rel), frozenset({"exists", "read"}))
            naive = EvidenceLedger(platform="posix_cs")
            aware = EvidenceLedger(platform="posix_ci")
            naive.record(ev)
            aware.record(ev)
            # Simulated CI store deletes via flipped casing
            naive.mutate(flipped, {"delete"})
            aware.mutate(flipped, {"delete"})
            ci_total += 1
            if any(b.atoms for b in naive.active_beliefs()):
                ci_false_cs += 1
            if any(b.atoms for b in aware.active_beliefs()):
                ci_false_ci += 1

    return {
        "ext_total": ext_total,
        "ext_false": ext_false,
        "sym_total": sym_total,
        "sym_false": sym_false,
        "ci_total": ci_total,
        "ci_false_cs": ci_false_cs,
        "ci_false_ci": ci_false_ci,
    }


def run_pure_ledger_overhead(iterations: int = 2000) -> float:
    """Measure pure EvidenceLedger record + derive + mutate overhead (no disk I/O)."""
    ev = Checked(Path("/root/raw/green/g_01.csv"), frozenset({"file", "exists", "read"}))
    t0 = time.perf_counter_ns()
    for _ in range(iterations):
        ledger = EvidenceLedger(platform="posix_cs")
        b = ledger.record(ev)
        ledger.derive_ancestor_dir(b, Path("/root/raw/green"))
        ledger.mutate("/root/raw/green/g_01.csv", {"delete"})
    elapsed_ns = time.perf_counter_ns() - t0
    return (elapsed_ns / iterations) / 1_000.0


def main() -> None:
    cw = run_closed_world_bench()
    adv = run_adversarial_bench()
    pure_us = run_pure_ledger_overhead()
    prop_pct = 100.0 * cw["propagated"] / max(cw["obligations"], 1)
    cw_pct = 100.0 * cw["false_beliefs"] / max(cw["belief_checks"], 1)
    ext_pct = 100.0 * adv["ext_false"] / max(adv["ext_total"], 1)
    sym_pct = 100.0 * adv["sym_false"] / max(adv["sym_total"], 1)
    cs_ci_pct = 100.0 * adv["ci_false_cs"] / max(adv["ci_total"], 1)
    ci_ci_pct = 100.0 * adv["ci_false_ci"] / max(adv["ci_total"], 1)

    print("=== Evidence Propagation & Soundness Benchmark ===")
    print(f"Pipelines: {cw['pipelines']} (seeds {SEEDS}), steps: {cw['steps']}")
    print(
        f"Obligations: {cw['obligations']} total | "
        f"propagated: {cw['propagated']} ({prop_pct:.1f}%) | "
        f"recheck_after_invalidation: {cw['recheck_after_invalidation']} | "
        f"external_check: {cw['external_check']}"
    )
    print(f"Propagation by rule: {cw['rule_counts']}")
    print(f"Invalidating mutations: {cw['invalidating_mutations']}")
    print(f"Mean ledger+step overhead (incl. real disk I/O): {cw['mean_step_us']:.1f} us/step")
    print(f"Pure ledger overhead (record+derive+mutate):    {pure_us:.1f} us/cycle")
    print(
        f"False beliefs (closed world):       {cw['false_beliefs']} / {cw['belief_checks']} ({cw_pct:.2f}%)"
    )
    print(
        f"False beliefs (external writer):    {adv['ext_false']} / {adv['ext_total']} ({ext_pct:.2f}%)"
    )
    print(
        f"False beliefs (symlink aliasing):   {adv['sym_false']} / {adv['sym_total']} ({sym_pct:.2f}%)"
    )
    print(
        f"False beliefs (CI store, posix_cs): {adv['ci_false_cs']} / {adv['ci_total']} ({cs_ci_pct:.2f}%)"
    )
    print(
        f"False beliefs (CI store, posix_ci): {adv['ci_false_ci']} / {adv['ci_total']} ({ci_ci_pct:.2f}%)"
    )


if __name__ == "__main__":
    main()

"""Head-to-head benchmark: ``wend._experimental.word_eq`` vs master ``relate``
and ``relate(..., thorough=True)`` on:

1. #119's three Hypothesis samples (``pairs``, ``renamed``, ``under_one_head``),
   derandomized with ``database=None``.
2. The targeted unresolved witness bank drawn from:
   - #135 §5 (``{root}/{q}/{c}/{q}`` vs ``/{c}/{p}-{q}/x.txt`` and deferred base)
   - #153 §7 (``b/{s...}/{s...}/x.txt`` vs ``b/{s...}/{s...}`` parity obstruction;
     ``x{p}/{q}.txt`` vs ``x{p}/{p}-{q}`` conjugacy obstruction)
   - #160 §6 (``/True/{f}/{s...}/x.txt`` vs ``/True/{f}/True/{f}/{s...}`` conjugacy;
     segment conjugacy yes/no; multi-dim affine & mod-3 parity obstructions;
     custom ``__format__`` separation)

Reports exact counts (``unknown -> never``, ``unknown -> sometimes``,
``unknown -> always``, remaining ``unknown``, contradictions, unverified
witnesses), median/p95/total runtime, and step cost.

    uv run --no-sync python bench/word_eq_bench.py [n=500]
"""

from __future__ import annotations

import collections
import itertools
import statistics
import sys
import time
from typing import Any

from hypothesis import HealthCheck, Phase, given, settings


sys.path.insert(0, "tests")
from overlap_test import POOL  # noqa: E402
from relate_test import pairs, renamed, rendered, under_one_head  # noqa: E402

from wend import P, Param, SubPath, T, relate  # noqa: E402
from wend._experimental.word_eq import solve_relation  # noqa: E402
from wend._relate import lexically  # noqa: E402


HOWS = ("same", "inside", "contains")
REFINES = {
    "always": {"always"},
    "never": {"never"},
    "sometimes": {"sometimes", "always"},
    "unknown": {"always", "sometimes", "never", "unknown"},
}


def witness_bank() -> list[tuple[str, Any, Any, bool, bool, dict[str, str]]]:
    """Targeted unresolved cases from #135 §5, #153 §7, and #160 §6."""
    s = SubPath("s")
    p = Param("p")
    q = Param("q")
    r = Param("r")
    u = Param("u")
    v = Param("v")
    c = Param("c")
    f = Param("f", type=bool)
    root = Param("root")
    x_int = Param("x")
    base_s = P(root) / s
    return [
        # #153 §7: parity obstruction over Z (mod 2)
        (
            "#153§7 parity mod-2 (indep)",
            P("b") / s / s / "x.txt",
            P("b") / s / s,
            False,
            False,
            {"same": "never"},
        ),
        # Generalized mod-3 parity obstruction over Z
        (
            "parity mod-3 (indep)",
            P("b") / s / s / s / "x.txt",
            P("b") / s / s / s,
            False,
            False,
            {"same": "never"},
        ),
        # Generalized mod-3 with 2 extra segments
        (
            "parity mod-3 +2 (indep)",
            P("b") / s / s / s / "x" / "y",
            P("b") / s / s / s,
            False,
            False,
            {"same": "never"},
        ),
        # #153 §7: character conjugacy uq = qv
        (
            "#153§7 char conjugacy x{p}/{q}.txt vs x{p}/{p}-{q}",
            P(T(t"x{p}")) / T(t"{q}.txt"),
            P(T(t"x{p}")) / T(t"{p}-{q}"),
            True,
            False,
            {"same": "never", "inside": "never", "contains": "never"},
        ),
        # #160 §6: segment conjugacy length mismatch (with bool f, contains is also impossible)
        (
            "#160§6 seg conjugacy /True/{f}/{s}/x.txt vs /True/{f}/True/{f}/{s}",
            P("/True") / f / s / "x.txt",
            P("/True") / f / "True" / f / s,
            True,
            False,
            {"same": "never", "inside": "never"},
        ),
        (
            "#160§6 seg conjugacy (untyped f) contains=sometimes",
            P("/True") / Param("f") / s / "x.txt",
            P("/True") / Param("f") / "True" / Param("f") / s,
            True,
            False,
            {"same": "never", "inside": "never", "contains": "sometimes"},
        ),
        # Segment conjugacy (conjugate -> verified witness)
        (
            "seg conjugacy a/{s}/x/y vs a/y/x/{s}",
            P("a") / s / "x" / "y",
            P("a") / "y" / "x" / s,
            True,
            False,
            {"same": "sometimes", "inside": "never", "contains": "never"},
        ),
        # Segment conjugacy (non-conjugate -> never)
        (
            "seg conjugacy a/{s}/x/z vs a/y/x/{s}",
            P("a") / s / "x" / "z",
            P("a") / "y" / "x" / s,
            True,
            False,
            {"same": "never", "inside": "never", "contains": "never"},
        ),
        # Segment conjugacy with repeated primitive root
        (
            "seg conjugacy a/{s}/x/x vs a/x/x/{s}",
            P("a") / s / "x" / "x",
            P("a") / "x" / "x" / s,
            True,
            False,
            {"same": "sometimes", "inside": "never", "contains": "never"},
        ),
        # #135 §5: cross-position quadratic word equation (builtin_values=True)
        (
            "#135§5 {root}/{q}/{c}/{q} vs /{c}/{p}-{q}/x.txt (builtin)",
            P(root) / q / c / q,
            P("/") / c / T(t"{p}-{q}") / "x.txt",
            True,
            True,
            {"same": "never", "contains": "never"},
        ),
        # Cross-position with hyphenated literal: never under builtin, sometimes without
        (
            "cross-pos x-y.txt (builtin=True -> never)",
            P(root) / q / c / q,
            P("/") / c / T(t"{p}-{q}") / "x-y.txt",
            True,
            True,
            {"same": "never"},
        ),
        (
            "cross-pos x-y.txt (builtin=False -> sometimes)",
            P(root) / q / c / q,
            P("/") / c / T(t"{p}-{q}") / "x-y.txt",
            True,
            False,
            {"same": "sometimes"},
        ),
        # High-dimensional (m=5) affine count obstruction
        (
            "affine m=5 {p}{q}{r}{u}{v} vs {p}{q}{r}{u}{v}-x",
            P("d") / T(t"{p}{q}{r}{u}{v}"),
            P("d") / T(t"{p}{q}{r}{u}{v}-x"),
            True,
            False,
            {"same": "never", "inside": "never", "contains": "never"},
        ),
        # #135 §5: deferred suffix vs base (unknown -> lattice/base)
        (
            "#135§5 with_suffix({root}/{s}, '.b') vs {root}/{s}",
            base_s.with_suffix(".b"),
            base_s,
            True,
            False,
            {"inside": "never", "contains": "never"},
        ),
        # Character conjugacy with single variable deficit (solvable)
        (
            "char conjugacy {q}ab vs {p}a{q}",
            P("d") / T(t"{q}ab"),
            P("d") / T(t"{p}a{q}"),
            True,
            False,
            {"same": "sometimes"},
        ),
        # Character equation with custom __format__ vs role='segment'
        (
            "role sep {x} vs {x}-z (builtin=False)",
            P("d") / x_int,
            P("d") / T(t"{x_int}-z"),
            True,
            False,
            {"same": "sometimes"},
        ),
        (
            "role sep {x} vs {x}-z (builtin=True)",
            P("d") / x_int,
            P("d") / T(t"{x_int}-z"),
            True,
            True,
            {"same": "never"},
        ),
    ]


def verify_witness(a: Any, b: Any, ex: Any) -> bool:
    try:
        pa = a.render({k: v for k, v in ex.a_bindings.items() if k in a.param_names})
        pb = b.render({k: v for k, v in ex.b_bindings.items() if k in b.param_names})
    except Exception:  # noqa: BLE001
        return False
    return lexically(pa, pb) == ex.how


def pool_contradiction(a: Any, b: Any, res: Any, shared: bool, limit: int = 200) -> str | None:
    if shared:
        names = sorted(a.param_names | b.param_names)
        for combo in itertools.islice(
            itertools.product(*(POOL[k] for k in names if k in POOL)), limit
        ):
            if len(combo) != len(names):
                return None
            env = dict(zip(names, combo, strict=True))
            pa, pb = rendered(a, env), rendered(b, env)
            if pa is None or pb is None:
                continue
            h = lexically(pa, pb)
            for q in HOWS:
                if res[q] == "never" and h == q:
                    return f"false never ({q}): {pa!r} vs {pb!r}"
                if res[q] == "always" and h != q:
                    return f"false always ({q}): {pa!r} vs {pb!r}"
    else:
        na, nb = sorted(a.param_names), sorted(b.param_names)
        if not all(k in POOL for k in na) or not all(k in POOL for k in nb):
            return None
        ea = [
            dict(zip(na, c, strict=True))
            for c in itertools.islice(itertools.product(*(POOL[k] for k in na)), 25)
        ]
        eb = [
            dict(zip(nb, c, strict=True))
            for c in itertools.islice(itertools.product(*(POOL[k] for k in nb)), 25)
        ]
        for xa in ea:
            pa = rendered(a, xa)
            if pa is None:
                continue
            for xb in eb:
                pb = rendered(b, xb)
                if pb is None:
                    continue
                h = lexically(pa, pb)
                for q in HOWS:
                    if res[q] == "never" and h == q:
                        return f"false never ({q}): {pa!r} vs {pb!r}"
                    if res[q] == "always" and h != q:
                        return f"false always ({q}): {pa!r} vs {pb!r}"
    return None


def pct(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = min(len(s) - 1, int(round((len(s) - 1) * p)))
    return s[idx]


def run_witness_bank() -> int:
    print("=== Targeted Witness Bank (#135 §5, #153 §7, #160 §6) ===")
    contradictions = 0
    for name, a, b, shared, builtin, expected in witness_bank():
        plain = relate(a, b, shared=shared, builtin_values=builtin)
        t1 = time.perf_counter()
        thor = relate(a, b, shared=shared, builtin_values=builtin, thorough=True)
        t2 = time.perf_counter()
        weq = solve_relation(a, b, shared=shared, builtin_values=builtin)
        t3 = time.perf_counter()
        for ex in weq.examples:
            if not verify_witness(a, b, ex):
                contradictions += 1
                print(f"  UNVERIFIED WITNESS on {name}: {ex}")
        for q, want in expected.items():
            if weq[q] != want:
                print(
                    f"  MISMATCH {name} [{q}]: got={weq[q]} ({weq.reasons.get(q)}) want={want}"
                )
        summary = " ".join(
            f"{q}:{plain[q]}->{thor[q]}->{weq[q]}({weq.reasons.get(q)})" for q in HOWS
        )
        print(
            f"  {name:52s} {summary} "
            f"[t={(t3 - t2) * 1000:.1f}ms vs thor={(t2 - t1) * 1000:.1f}ms, steps={weq.steps}]"
        )
    print(f"  Witness bank contradictions/unverified: {contradictions}\n")
    return contradictions


def run_samples(n: int) -> int:
    print(f"=== #119 Samples (n={n} per strategy, shared=True, builtin_values=False) ===")
    total_contradictions = 0
    for strat in (pairs, renamed, under_one_head):
        tally: collections.Counter[str] = collections.Counter()
        times_plain: list[float] = []
        times_thor: list[float] = []
        times_weq: list[float] = []
        steps_weq: list[int] = []
        reasons: collections.Counter[str] = collections.Counter()

        @settings(
            max_examples=n,
            deadline=None,
            database=None,
            derandomize=True,
            suppress_health_check=list(HealthCheck),
            phases=[Phase.generate],
        )
        @given(strat())
        def one(pair: tuple[Any, Any]) -> None:
            nonlocal total_contradictions
            a, b = pair
            tally["pairs"] += 1
            t0 = time.perf_counter()
            plain = relate(a, b, shared=True, builtin_values=False)
            t1 = time.perf_counter()
            thor = relate(a, b, shared=True, builtin_values=False, thorough=True)
            t2 = time.perf_counter()
            weq = solve_relation(a, b, shared=True, builtin_values=False)
            t3 = time.perf_counter()
            times_plain.append((t1 - t0) * 1000.0)
            times_thor.append((t2 - t1) * 1000.0)
            times_weq.append((t3 - t2) * 1000.0)
            steps_weq.append(weq.steps)

            for ex in weq.examples:
                if not verify_witness(a, b, ex):
                    tally["unverified_witness"] += 1
                    total_contradictions += 1

            c = pool_contradiction(a, b, weq, shared=True)
            if c is not None:
                tally["contradictions"] += 1
                total_contradictions += 1
                print(f"  CONTRADICTION in {strat.__name__}: {c} | {a.pattern} vs {b.pattern}")

            for q in HOWS:
                # Compare against master plain relate
                if plain[q] == "unknown":
                    tally["plain_unknown"] += 1
                    if weq[q] != "unknown":
                        tally[f"plain_unk->{weq[q]}"] += 1
                        reasons[weq.reasons.get(q, "?")] += 1
                    else:
                        tally["plain_unk->unknown"] += 1
                # Compare against master thorough=True
                if thor[q] == "unknown":
                    tally["thor_unknown"] += 1
                    if weq[q] != "unknown":
                        tally[f"thor_unk->{weq[q]}"] += 1
                    else:
                        tally["thor_unk->unknown"] += 1
                # Check strict consistency with master thorough=True
                if thor[q] == "always" and weq[q] == "sometimes":
                    tally["thor_always_weq_sometimes"] += 1
                elif thor[q] in ("never", "always") and weq[q] in ("never", "always", "sometimes"):
                    if weq[q] not in REFINES[thor[q]]:
                        tally["thor_contradictions"] += 1
                        total_contradictions += 1
                        print(
                            f"  THOR CONTRADICTION in {strat.__name__} [{q}]: "
                            f"thor={thor[q]} weq={weq[q]} ({weq.reasons.get(q)}) | {a.pattern} vs {b.pattern}"
                        )
                elif thor[q] == "sometimes" and weq[q] == "never":
                    tally["thor_contradictions"] += 1
                    total_contradictions += 1
                    print(
                        f"  THOR CONTRADICTION in {strat.__name__} [{q}]: "
                        f"thor=sometimes weq=never ({weq.reasons.get(q)}) | {a.pattern} vs {b.pattern}"
                    )

        one()
        print(f"  [{strat.__name__}] pairs={tally['pairs']}")
        print(
            f"    vs plain relate: unknown={tally['plain_unknown']} -> "
            f"never={tally['plain_unk->never']} sometimes={tally['plain_unk->sometimes']} "
            f"always={tally['plain_unk->always']} rem_unk={tally['plain_unk->unknown']}"
        )
        print(
            f"    vs thorough:     unknown={tally['thor_unknown']} -> "
            f"never={tally['thor_unk->never']} sometimes={tally['thor_unk->sometimes']} "
            f"always={tally['thor_unk->always']} rem_unk={tally['thor_unk->unknown']}"
        )
        print(
            f"    contradictions={tally['contradictions']} "
            f"thor_contradictions={tally['thor_contradictions']} "
            f"thor_always_weq_sometimes={tally['thor_always_weq_sometimes']} "
            f"unverified_witness={tally['unverified_witness']}"
        )
        print(
            f"    plain    time: med={statistics.median(times_plain):.2f}ms p95={pct(times_plain, 0.95):.2f}ms tot={sum(times_plain)/1000:.2f}s"
        )
        print(
            f"    thorough time: med={statistics.median(times_thor):.2f}ms p95={pct(times_thor, 0.95):.2f}ms tot={sum(times_thor)/1000:.2f}s"
        )
        print(
            f"    word_eq  time: med={statistics.median(times_weq):.2f}ms p95={pct(times_weq, 0.95):.2f}ms tot={sum(times_weq)/1000:.2f}s"
        )
        print(
            f"    word_eq steps: med={statistics.median(steps_weq):.1f} p95={pct([float(x) for x in steps_weq], 0.95):.1f} tot={sum(steps_weq)}"
        )
        print(f"    reasons (plain_unk resolved): {dict(reasons.most_common())}")
    return total_contradictions


def main() -> int:
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 500
    c1 = run_witness_bank()
    c2 = run_samples(n)
    print(f"TOTAL CONTRADICTIONS: {c1 + c2}")
    return 0 if (c1 + c2) == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())

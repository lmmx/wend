"""What reading a name's uses together (docs/SEMANTICS.md §15.3, 8) settles
of what the language oracle leaves undecided, on #119's samples: each
relation the rules leave "unknown", decided by the oracle with its uses read
apart and then together, with the steps and time each costs.

Every answer the reading changes is checked against two controls that share
nothing with the oracle: a "never" against every binding of a small domain
(tests/small_domain_test.py) and against the pooled bindings of the tests, and a
witness by rendering it. A failure of either is counted, and expected to be
zero.

    PYTHONPATH=src:tests python bench/relate_words.py [examples] [out.json]
"""

import collections
import contextlib
import itertools
import json
import statistics
import sys
import time

from hypothesis import HealthCheck, Phase, given, settings


sys.path.insert(0, "tests")
from lang_oracle_test import renderings, shared_renderings  # noqa: E402
from relate_test import pairs, renamed, under_one_head  # noqa: E402
from small_domain_test import counterexample  # noqa: E402

import wend._languages as L  # noqa: E402
from wend import relate  # noqa: E402
from wend._relate import _BUDGET, lexically  # noqa: E402


HOWS = ("same", "inside", "contains")
DECIDED = ("never", "sometimes", "always", "possible")


@contextlib.contextmanager
def apart():
    """The oracle with each name's uses read apart, as before §15.3, 8: no
    reading together, and no splits counted."""
    together, twice = L._together, L._twice
    L._together = lambda *args: ("undecided", None)
    L._twice = lambda es, tied: {side: frozenset() for side in es}
    try:
        yield
    finally:
        L._together, L._twice = together, twice


def decide(a, b, shared):
    """The oracle's answer, the steps it spent of both counts, and its time."""
    t0 = time.perf_counter()
    try:
        with L.budget(_BUDGET):
            r = (L.relate_shared if shared else L.relate_independent)(a, b)
            spent = _BUDGET - L._left.get()[0]
            spent += sum(L.ASIDE - v for v in L._aside.get().values())
        kind = "answer"
    except L.Exhausted:
        r, spent, kind = None, None, "exhausted"
    except L.Unsupported:
        r, spent, kind = None, None, "unsupported"
    return r, kind, spent, time.perf_counter() - t0


def verdict(r, kind, how):
    return r[how] if kind == "answer" else kind


def refuted(a, b, how, shared):
    """A binding that shows ``how`` where the oracle says never: of the
    small domain (one binding of both sides, which is one of each side
    under independent bindings too), or of the pool."""
    if counterexample(a, b, how, "never", limit=4_000) is not None:
        return "small domain"
    if shared:
        found = shared_renderings(a, b)
    else:
        found = itertools.product(renderings(a, 60), renderings(b, 60))
    if any(lexically(pa, pb) == how for pa, pb in found):
        return "pooled"
    return None


def shown(a, b, how, r):
    env = r.examples[how]
    try:
        pa = a.render({k: v for k, v in env["a"].items() if k in a.param_names})
        pb = b.render({k: v for k, v in env["b"].items() if k in b.param_names})
    except Exception:  # noqa: BLE001
        return False
    return lexically(pa, pb) == how


def run(n):
    tally = collections.Counter()
    steps = collections.defaultdict(list)
    rows = []
    for strategy, shared in itertools.product(
        (pairs, renamed, under_one_head), (True, False)
    ):
        mode = "shared" if shared else "independent"

        @settings(
            max_examples=n,
            deadline=None,
            database=None,
            derandomize=True,
            suppress_health_check=list(HealthCheck),
            phases=[Phase.generate],
        )
        @given(strategy())
        def one(pair):
            a, b = pair
            plain = relate(a, b, shared=shared)
            asked = [h for h in HOWS if plain[h] == "unknown"]
            if not asked:
                return
            with apart():
                r0, k0, s0, t0 = decide(a, b, shared)
            r1, k1, s1, t1 = decide(a, b, shared)
            tally[(mode, "seconds, apart")] += t0
            tally[(mode, "seconds, together")] += t1
            if s0 is not None:
                steps[(mode, "apart")].append(s0)
            if s1 is not None:
                steps[(mode, "together")].append(s1)
            for h in asked:
                v0, v1 = verdict(r0, k0, h), verdict(r1, k1, h)
                if v0 in DECIDED:
                    tally[(mode, "decided apart")] += 1
                    if v1 != v0 and not {v0, v1} <= {"sometimes", "possible"}:
                        tally[(mode, "DECIDED APART, CHANGED TOGETHER")] += 1
                        rows.append(
                            dict(
                                kind="changed",
                                mode=mode,
                                how=h,
                                a=a.pattern,
                                b=b.pattern,
                                apart=v0,
                                together=v1,
                            )
                        )
                    continue
                tally[(mode, "undecided apart")] += 1
                tally[(mode, f"undecided apart -> {v1}")] += 1
                if v1 == "never":
                    by = refuted(a, b, h, shared)
                    if by is not None:
                        tally[(mode, f"NEVER REFUTED ({by})")] += 1
                        rows.append(
                            dict(
                                kind="refuted",
                                by=by,
                                mode=mode,
                                how=h,
                                a=a.pattern,
                                b=b.pattern,
                            )
                        )
                elif v1 in ("sometimes", "always", "possible"):
                    if not shown(a, b, h, r1):
                        tally[(mode, "WITNESS FAILS")] += 1
                        rows.append(
                            dict(
                                kind="witness fails",
                                mode=mode,
                                how=h,
                                a=a.pattern,
                                b=b.pattern,
                            )
                        )
                else:
                    rows.append(
                        dict(
                            kind="left",
                            mode=mode,
                            how=h,
                            a=a.pattern,
                            b=b.pattern,
                            verdict=v1,
                        )
                    )

        one()
    for (mode, which), v in steps.items():
        v.sort()
        tally[(mode, f"steps {which}: median")] = statistics.median(v)
        tally[(mode, f"steps {which}: 95th percentile")] = v[int(0.95 * (len(v) - 1))]
        tally[(mode, f"steps {which}: greatest")] = v[-1]
    return tally, rows


if __name__ == "__main__":
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 300
    tally, rows = run(n)
    for k, v in sorted(tally.items()):
        print(k, round(v, 2) if isinstance(v, float) else v)
    if len(sys.argv) > 2:
        with open(sys.argv[2], "w") as f:
            json.dump(rows, f, indent=1)

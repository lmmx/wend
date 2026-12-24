"""The instruments of docs/journal/2026-12-24-uses-read-together.md.

Run from the repository root, each with ``PYTHONPATH=src:tests``:

    uv run python docs/journal/scripts/2026-12-24-word-equations.py record OUT [examples]
    uv run python docs/journal/scripts/2026-12-24-word-equations.py sample OUT [examples]
    uv run python docs/journal/scripts/2026-12-24-word-equations.py probe IN > PROBE
    uv run python docs/journal/scripts/2026-12-24-word-equations.py compare PROBE PROBE
    uv run python docs/journal/scripts/2026-12-24-word-equations.py classify IN PROBE

- ``record`` runs bench/relate_thorough.py unchanged, so Hypothesis draws its
  pairs, and pickles each relation ``relate(shared=True, thorough=True)``
  leaves "unknown" (the "bench set"). Independent modes are answered by the
  rules alone, to save time.
- ``sample`` draws a second set from the same strategies (the "own sample").
  Hypothesis derives a derandomized seed from the source of the function it
  runs, and what it draws from the Python and Hypothesis versions, so a rerun
  elsewhere may draw other pairs.
- ``probe`` decides each recorded relation with the oracle as ``thorough``
  asks it, under its budget, printing one tuple a pair: patterns, relations,
  kind of answer, answers, seconds.
- ``compare`` counts how each relation's answer moved between two probes.
- ``classify`` reads each relation a probe left undecided past the oracle's
  limits: what the reading of all pairs does with 200,000 states, the shape
  of the expressions, and whether the small domain relates it.
"""

import ast
import collections
import itertools
import pickle
import runpy
import sys
import time


HOWS = ("same", "inside", "contains")


def record(out, *args):
    import wend

    real = wend.relate
    rows = []

    def relate(a, b, *, shared=True, builtin_values=False, thorough=False):
        if not shared:
            return real(a, b, shared=False, builtin_values=builtin_values)
        t0 = time.perf_counter()
        r = real(a, b, shared=True, builtin_values=builtin_values, thorough=thorough)
        if thorough:
            for h in HOWS:
                if r[h] == "unknown":
                    rows.append((builtin_values, h, a, b, time.perf_counter() - t0))
        return r

    wend.relate = relate
    sys.argv = ["bench/relate_thorough.py", *args]
    try:
        runpy.run_path("bench/relate_thorough.py", run_name="__main__")
    finally:
        with open(out, "wb") as f:
            pickle.dump(rows, f)
        print("recorded", len(rows), sum(1 for r in rows if not r[0]))


def sample(out, n="1500"):
    from hypothesis import HealthCheck, Phase, given, settings
    from relate_test import pairs, renamed, under_one_head

    from wend import relate

    n = int(n)
    rows = []
    tally = collections.Counter()
    builtin = False
    for strategy in (pairs, renamed, under_one_head):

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
            tally[strategy.__name__, "pairs"] += 1
            plain = relate(a, b, shared=True, builtin_values=builtin)
            t0 = time.perf_counter()
            r = relate(a, b, shared=True, builtin_values=builtin, thorough=True)
            dt = time.perf_counter() - t0
            for h in HOWS:
                tally[strategy.__name__, plain[h], r[h]] += 1
                if r[h] == "unknown":
                    rows.append((strategy.__name__, h, a, b, dt))

        one()
    print("unknown", len(rows))
    with open(out, "wb") as f:
        pickle.dump(rows, f)


def _recorded(path):
    """Each recorded pair, once, with the relations left unknown of it; a
    relation of the bench set recorded under builtin values is left out."""
    seen = collections.OrderedDict()
    for r in pickle.load(open(path, "rb")):
        if isinstance(r[0], bool) and r[0]:
            continue
        _, h, a, b, _ = r
        seen.setdefault((a.pattern, b.pattern), (a, b, []))[2].append(h)
    return seen


def probe(path):
    import wend._languages as L
    from wend._relate import _BUDGET

    for (pa, pb), (a, b, hs) in _recorded(path).items():
        t0 = time.perf_counter()
        try:
            with L.budget(_BUDGET):
                o = L.relate_shared(a, b)
            res, kind = {h: o[h] for h in hs}, "answer"
        except L.Exhausted:
            res, kind = None, "exhausted"
        except L.Unsupported as e:
            res, kind = str(e), "unsupported"
        print(
            repr((pa, pb, hs, kind, res, round(time.perf_counter() - t0, 2))),
            flush=True,
        )


def _probed(path):
    out = {}
    for line in open(path):
        if line.startswith("("):
            t = ast.literal_eval(line)
            out[(t[0], t[1])] = t
    return out


def _verdict(t, h):
    return t[4][h] if t[3] == "answer" else t[3]


def compare(before, after):
    old, new = _probed(before), _probed(after)
    moved = collections.Counter()
    seconds = [0.0, 0.0]
    for k, t in new.items():
        b = old[k]
        seconds[0] += b[5]
        seconds[1] += t[5]
        for h in dict.fromkeys(t[2]):
            moved[(_verdict(b, h), _verdict(t, h))] += t[2].count(h)
    for k, v in sorted(moved.items()):
        print(k, v)
    print(
        "pairs", len(new), "seconds", round(seconds[0], 1), "->", round(seconds[1], 1)
    )


def classify(path, probed):
    from small_domain_test import counterexample

    import wend._languages as L
    from wend._expr import Deferred

    def ops(e, out):
        h = e.head
        if isinstance(h, Deferred):
            out.append(h)
            ops(h.base, out)
            if hasattr(h.arg, "head"):
                ops(h.arg, out)
        return out

    def shape(a, b):
        f = set()
        for side, e in (("a", a), ("b", b)):
            sd = L.Side(side)
            L._lang(e, sd)
            if any(n > 1 for (_, sh), n in sd.uses.items() if sh != L.FINITE):
                f.add("a name used twice on one side")
            for h in ops(e, []):
                if hasattr(h.arg, "head"):
                    arg = set(L._params(h.arg))
                else:
                    pieces = getattr(h.arg, "pieces", ())
                    arg = {
                        getattr(getattr(p, "source", None), "name", None)
                        for p in pieces
                    }
                if arg & set(L._params(h.base)):
                    f.add("a name in an operation's base and argument")
        bases = collections.Counter(h.base for e in (a, b) for h in ops(e, []))
        if any(v > 1 for v in bases.values()):
            f.add("one base under two operations")
        return sorted(f)

    def joint(a, b, how):
        pa, pb = L._params(a), L._params(b)
        tied = frozenset(pa.keys() & pb.keys())
        marked = L._twice({"a": a, "b": b}, tied)
        sa, sb = L.Side("a", marked=marked["a"]), L.Side("b", marked=marked["b"])
        la, lb = L._lang(a, sa), L._lang(b, sb)
        x, y = {
            "same": (la, lb),
            "inside": (la, L.concat(lb, L.BELOW)),
            "contains": (L.concat(la, L.BELOW), lb),
        }[how]
        sides = {"a": (a, sa), "b": (b, sb)}
        groups = L._sync_groups(sides, tied)
        every = [
            p
            for g, us in groups.items()
            if g[2] != L.FINITE
            for p in itertools.combinations(us, 2)
        ]
        with L.budget(40_000_000):
            sync, exact, whole = L._synchronized(
                x, y, sides, tied, every, L.CAP, True, limit=200_000
            )
            if not whole:
                return "too large to read whole"
            if not sync.finals:
                return "accepts nothing, past the limits"
            if L._counted_never(sync, sides, tied):
                return "counted out, past the limits"
            if exact:
                return "a walk read exactly"
            return "every walk held apart: unbounded lag"

    pairs = _recorded(path)
    for (pa, pb), t in _probed(probed).items():
        a, b, _ = pairs[(pa, pb)]
        for h in dict.fromkeys(t[2]):
            got = _verdict(t, h)
            if got not in ("undecided", "exhausted"):
                continue
            try:
                kind = joint(a, b, h)
            except L.Exhausted:
                kind = "out of budget"
            related = counterexample(a, b, h, "never", limit=40_000) is not None
            print(
                repr((pa, pb, h, t[2].count(h), got, kind, shape(a, b), related)),
                flush=True,
            )


if __name__ == "__main__":
    command, *args = sys.argv[1:]
    {
        "record": record,
        "sample": sample,
        "probe": probe,
        "compare": compare,
        "classify": classify,
    }[command](*args)

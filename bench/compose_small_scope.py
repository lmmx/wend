"""Every small pipeline of wend._experimental.compose, against every small world.

Run with: uv run python bench/compose_small_scope.py [--triples | --orders]

The property tests sample large terms. This takes all the small ones: two steps
of every pair of roles (tests/compose_test.py) over paths one inside the
other, beside it or the same, as a Seq and as a Par, and with ``--triples``
three steps as ``Seq(a, b, c)``, ``Par(Seq(a, b), c)`` and ``Seq(a, Par(b, c))``.
``--orders`` takes `relax` of three steps, and `fuse` of two `Each`es over two
keys: whether the order each allows completes as the one written does.
Every claim is audited, and what is *not* claimed is asked too: whether some
world shows the clash, and whether some world ends the atom that is at risk. A
clash or a risk that no world shows is caution, or a world too small.
"""

import argparse
import itertools
import os
import sys
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from wend import Step
from wend._experimental import small_world as sw
from wend._experimental.compose import Each, Index, Par, Seq, fuse, relax, summarise


sys.path.insert(0, str(Path(__file__).parents[1] / "tests"))
from compose_test import PAIRS, ROLES, D, k, port  # noqa: E402


# Names that agree and names that do not, `r/{k}` being `r/d` in both.
ENVS = [{"x": "a", "y": "b", "k": "d"}, {"x": "a", "y": "a", "k": "d"}]
TRIPLES = [("d_x", "d_x", "d_x"), ("d", "d_x", "d"), ("d_x", "d", "d_x")]
SHAPES = {
    "Seq(a, b)": lambda a, b: Seq(a=a, b=b),
    "Par(a, b)": lambda a, b: Par(a=a, b=b),
    "Seq(a, b, c)": lambda a, b, c: Seq(a=a, b=b, c=c),
    "Par(Seq(a, b), c)": lambda a, b, c: Par(l=Seq(a=a, b=b), r=c),
    "Seq(a, Par(b, c))": lambda a, b, c: Seq(l=a, r=Par(b=b, c=c)),
}


def shown(block, s, env, trees, stingy, fills):
    """Whether two interleavings end differently, and the needs at risk that a
    world, meeting them at the start, ends."""
    process, steps = sw.instances(block, env, {})
    risky = {(n.where, n.port, n.atom) for n in s.with_status("at risk")}
    raced, ended = False, set()
    for tree, tight, fill in itertools.product(
        sw.starts(process, steps, limit=trees)[0], stingy, fills
    ):
        seen = sw.explore(process, steps, tree, stingy=tight, fill=fill)
        raced |= len(seen.ends) > 1
        for n, now in seen.checks if risky else ():
            for name, path, requires, _ in steps[n].ports:
                for a in requires:
                    if (steps[n].where, name, a) in risky:
                        if sw.holds(a, dict(tree), path) != sw.holds(
                            a, dict(now), path
                        ):
                            ended.add((steps[n].where, name, a))
    return raced, ended


def sweep(job):
    shape, families, trees = job
    pair = len(families) == 2
    envs = ENVS if any(f in ("d_y", "k_x", "d_xt") for f in families) else ENVS[:1]
    tight = [frozenset()]
    if "Par" in shape:
        tight += [frozenset({"a"}), frozenset({"b"})] if pair else [frozenset({"r/c"})]
        if shape.startswith("Par(Seq"):
            tight = [frozenset(), frozenset({"r"})]
    fills = [False, True] if pair else [False]
    claims, asked, quiet = Counter(), Counter(), Counter()
    for roles in itertools.product(ROLES, repeat=len(families)):
        steps = [Step(p=port(r, f)) for r, f in zip(roles, families, strict=True)]
        block = SHAPES[shape](*steps)
        s = summarise(block)
        raced, ended = False, set()
        for env in envs:
            options = {"trees": trees, "stingy": tight, "fill": fills}
            claims += sw.audit(block, s, env, {}, **options)
            if s.conditions:
                claims += sw.audit(block, s.given(*s.conditions), env, {}, **options)
            if s.clashes or s.with_status("at risk"):
                r, e = shown(block, s, env, trees, tight, fills)
                raced, ended = raced or r, ended | e
        if s.clashes:
            via = "+".join(sorted({c.via for c in s.clashes}))
            asked[f"clash, {via}"] += 1
            asked[f"clash, {via}, shown"] += raced
            if not raced:
                quiet[via, "/".join(roles)] += 1
        asked["at risk"] += len(s.with_status("at risk"))
        asked["at risk, shown"] += len(ended)
        for w, _, a in {(n.where, n.port, n.atom) for n in s.with_status("at risk")} - {
            *ended
        }:
            quiet[f"at risk: {a} of {w}", "/".join(roles)] += 1
        asked["terms"] += 1
    return shape, families, claims, asked, quiet


KEYED = [("d_k", "d_k"), ("d_kt", "d_ku"), ("d_k", "d"), ("d", "d_k"), ("k_x", "d_k")]


def layers(families):
    """`relax` of every Seq of three roles, where ``r/d`` exists and where not."""
    count = Counter()
    for roles in itertools.product(ROLES, repeat=3):
        steps = [Step(p=port(r, f)) for r, f in zip(roles, families, strict=True)]
        block = Seq(dict(zip("abc", steps, strict=True)))
        for given in ([], [D]):
            names = relax(block, given=given)
            count["terms"] += 1
            if len(names) == 3:
                continue
            count["reordered"] += 1
            allowed = Seq(
                {
                    f"@l{i}": Par({n: block.parts[n] for n in m})
                    for i, m in enumerate(names)
                }
            )
            count += same(block, allowed, given, [frozenset(), *map(frozenset, "abc")])
    return "relax", families, count


def fused(families):
    """`fuse` of every two roles, each for two keys."""
    count = Counter()
    over = Index("I", k)
    for roles in itertools.product(ROLES, repeat=2):
        a, b = (Step(p=port(r, f)) for r, f in zip(roles, families, strict=True))
        for given in ([], [D]):
            count["terms"] += 1
            if fuse(Each(over, a), Each(over, b), given=given):
                continue
            count["reordered"] += 1
            written = Seq(a=Each(over, a), b=Each(over, b))
            count += same(written, Each(over, Seq(a=a, b=b)), given, [frozenset()])
    return "fuse", families, count


def same(written, allowed, given, stingy):
    more = {
        "trees": 12,
        "stingy": stingy,
        "given": [sw.path_of(e, {}) for e in given],
    }
    keys = {"I": [("a",), ("b",)]}
    return sw.audit_same_completions(written, allowed, ENVS[0], keys, **more)


def orders():
    total = Counter()
    with ProcessPoolExecutor(min(4, os.cpu_count() or 1)) as pool:
        jobs = [pool.submit(layers, f) for f in [*TRIPLES, ("d_x", "d_y", "d")]]
        jobs += [pool.submit(fused, f) for f in KEYED]
        for job in jobs:
            what, families, count = job.result()
            total += count
            print(f"{what} over {', '.join(families)}:", dict(sorted(count.items())))
    print("\nevery order allowed completes as written:", dict(sorted(total.items())))


if __name__ == "__main__":
    args = argparse.ArgumentParser()
    args.add_argument("--triples", action="store_true")
    args.add_argument("--orders", action="store_true")
    args.add_argument("--quiet", action="store_true", help="what no world shows")
    args = args.parse_args()
    start = time.perf_counter()
    if args.orders:
        orders()
        print(f"{time.perf_counter() - start:.0f} s")
        raise SystemExit
    if args.triples:
        jobs = [(s, f, 12) for s in list(SHAPES)[2:] for f in TRIPLES]
    else:
        jobs = [(s, f, 61) for s in list(SHAPES)[:2] for f in PAIRS]
    claims, asked = Counter(), Counter()
    with ProcessPoolExecutor(min(4, os.cpu_count() or 1)) as pool:
        for shape, families, c, a, q in pool.map(sweep, jobs):
            claims, asked = claims + c, asked + a
            print(f"{shape} over {', '.join(families)}:", dict(sorted(a.items())))
            if args.quiet:
                for (what, roles), _ in q.items():
                    print("   ", what, roles)
    print("\nevery claim held:", dict(sorted(claims.items())))
    print("asked of what is not claimed:", dict(sorted(asked.items())))
    print(f"{time.perf_counter() - start:.0f} s")

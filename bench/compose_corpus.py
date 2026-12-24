"""What wend._experimental.compose says of nested and parameterised pipelines.

Run with: uv run python bench/compose_corpus.py [--audit] [--explain NAME]

First, pipelines of the shapes people nest and parameterise: sharded datasets,
sweeps, backfills, builds of one template under several profiles, benchmark
grids, thumbnails, tenants. Several come in two versions: as first written, with
the mistake such a pipeline is prone to, and as corrected. For each: its needs
by status, its clashes, the directories that would remove them, and whether
every interleaving then has one end. Then the eight pipelines of
bench/effects_corpus.py, each run at once for every key of its own.

``--audit`` runs each in small worlds (wend._experimental.small_world), checks
every claim, and counts the worlds in which a clash showed.
"""

import argparse
import contextlib
import io
import itertools
import os
import runpy
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from wend import (
    Absent,
    Creatable,
    Dir,
    Exists,
    File,
    Listable,
    P,
    Param,
    Readable,
    Step,
    T,
    Writable,
)
from wend._experimental import small_world as sw
from wend._experimental.compose import Each, Index, Par, Seq, fuse, relax, summarise
from wend.effects import EffectGraph


def reads(e):
    return e.requires(File, Exists, Readable)


def makes(e):
    return e.requires(Absent, Creatable).ensures(File, Exists)


def writes(e):
    return e.requires(Writable).ensures(File, Exists)


def folder(e):
    return e.requires(Absent, Creatable).ensures(Dir, Exists)


def lists(e):
    return e.requires(Dir, Exists, Listable)


def deletes(e):
    return e.requires(Exists).ensures(Absent)


def text(name):
    return Param(name, type=str)


def number(name):
    return Param(name, type=int)


R = P(Param("root"))
split = Param("split", choices={"train", "valid"})
idx, year, month, size = map(number, ("idx", "year", "month", "size"))
day, job, name, model, data, tenant, photo, mod, profile = map(
    text,
    ("day", "job", "name", "model", "data", "tenant", "photo", "mod", "profile"),
)

SPLITS = Index("splits", split)
SHARDS = Index("shards", idx)
DAYS = Index("days", day)
MONTHS = Index("months", year, month)
RUNS = Index("runs", name)
JOBS = Index("jobs", job)
GRID = Index("grid", model, data)
SIZES = Index("sizes", size)
PHOTOS = Index("photos", photo)
MODULES = Index("modules", mod)
TENANTS = Index("tenants", tenant)

# The keys each index has in the small worlds: few, and picked to collide where
# paths let them.
KEYS = {
    "splits": [("train",), ("valid",)],
    "shards": [(0,), (1,)],
    "days": [("mon",), ("tue",)],
    "months": [(2024, 1), (2024, 2)],
    "runs": [("a",), ("b",)],
    "jobs": [("j1",), ("j2",)],
    "grid": [("m", "x_y"), ("m_x", "y")],
    "sizes": [(64,), (128,)],
    "photos": [("p",), ("q",)],
    "modules": [("m",), ("n",)],
    "tenants": [("t1",), ("t2",)],
}
ENV = {
    **{"root": "r", "split": "train", "idx": 0, "day": "mon", "year": 2024},
    **{"month": 1, "size": 64, "job": "j1", "name": "a", "model": "m", "data": "x"},
    **{"tenant": "t1", "photo": "p", "mod": "m", "profile": "debug", "step": 1},
    **{"run": "run", "rel": "f", "old": "g"},
}

PIPES = {}

# One split at a time makes its directory, fills it shard by shard through a
# scratch file, then lists it. Scratch files share one directory.
scratch = R / "tmp" / T(t"{split}-{idx:05d}.part")
shard = R / "shards" / split / T(t"{idx:05d}.tar")
one_shard = Seq(
    fetch=Step(o=makes(scratch)),
    pack=Step(i=reads(scratch), o=makes(shard)),
    tidy=Step(o=deletes(scratch)),
)
PIPES["dataset"] = Each(
    SPLITS,
    Seq(
        layout=Step(o=folder(R / "shards" / split)),
        shard=Each(SHARDS, one_shard),
        manifest=Step(
            i=lists(R / "shards" / split), o=makes(R / "manifests" / T(t"{split}.json"))
        ),
    ),
)
# The same, with a scratch file named for its shard alone.
local = R / "tmp" / T(t"{idx:05d}.part")
PIPES["dataset, scratch by shard"] = Each(
    SPLITS,
    Each(
        SHARDS,
        Seq(
            fetch=Step(o=makes(local)),
            pack=Step(i=reads(local), o=makes(shard)),
            tidy=Step(o=deletes(local)),
        ),
    ),
)

# A month's days land at once, are compacted, then pruned; an index at the end.
part = R / "data" / T(t"{year:04d}-{month:02d}")
monthly = R / "monthly" / T(t"{year:04d}-{month:02d}.parquet")
PIPES["backfill"] = Seq(
    months=Each(
        MONTHS,
        Seq(
            open=Step(o=folder(part)),
            land=Each(DAYS, Step(o=makes(part / T(t"{day}.parquet")))),
            compact=Step(i=lists(part), o=makes(monthly)),
            prune=Each(DAYS, Step(o=deletes(part / T(t"{day}.parquet")))),
        ),
    ),
    index=Step(i=lists(R / "monthly"), o=writes(R / "index.json")),
)

# Runs of a sweep, each in its own directory, then a choice among them.
run = R / "runs" / name
sweep = Seq(
    init=Step(o=folder(run)),
    train=Step(o=makes(run / "model.pt"), log=makes(run / "log.txt")),
    evaluate=Step(i=reads(run / "model.pt"), o=makes(run / "scores.json")),
)
PIPES["sweep"] = Seq(
    runs=Each(RUNS, sweep), select=Step(i=lists(R / "runs"), o=writes(R / "best.json"))
)
# The same, selecting as the runs go.
PIPES["sweep, selecting early"] = Par(
    runs=Each(RUNS, sweep), select=Step(i=lists(R / "runs"), o=writes(R / "best.json"))
)

# One template, built under two profiles at once.
obj = R / "build" / profile / T(t"{mod}.o")
template = Seq(
    compile=Each(MODULES, Step(i=reads(R / "src" / T(t"{mod}.c")), o=makes(obj))),
    link=Step(
        i=lists(R / "build" / profile), o=makes(R / "dist" / T(t"{profile}.bin"))
    ),
)
PIPES["profiles"] = Par(
    debug=template.bind(profile="debug"), release=template.bind(profile="release")
)
# The same, with objects shared between the profiles.
shared = R / "build" / T(t"{mod}.o")
flat_template = Seq(
    compile=Each(MODULES, Step(i=reads(R / "src" / T(t"{mod}.c")), o=makes(shared))),
    link=Step(i=lists(R / "build"), o=makes(R / "dist" / T(t"{profile}.bin"))),
)
PIPES["profiles, shared objects"] = Par(
    debug=flat_template.bind(profile="debug"),
    release=flat_template.bind(profile="release"),
)

# A benchmark of every model on every dataset, results named by both.
PIPES["grid, one name"] = Each(
    GRID, Step(o=makes(R / "results" / T(t"{model}_{data}.json")))
)
PIPES["grid, two levels"] = Each(
    GRID, Step(o=makes(R / "results" / model / T(t"{data}.json")))
)

# Thumbnails of every photo in every size.
PIPES["thumbnails"] = Each(
    PHOTOS,
    Each(
        SIZES,
        Step(
            i=reads(R / "photos" / T(t"{photo}.jpg")),
            o=makes(R / "thumbs" / T(t"{size}px") / T(t"{photo}.webp")),
        ),
    ),
)

# A job publishes through scratch space: private to it, or shared by mistake.
for title, area in (
    ("publish", R / "tmp" / job),
    ("publish, one area", R / "tmp/work"),
):
    PIPES[title] = Each(
        JOBS,
        Seq(
            open=Step(o=folder(area)),
            work=Step(o=makes(area / "out.bin")),
            publish=Step(
                i=reads(area / "out.bin"), o=makes(R / "out" / T(t"{job}.bin"))
            ),
            close=Step(o=deletes(area)),
        ),
    )

# Outputs named after inputs by a changed suffix, for days that are any text, or
# numbers.
number_day = number("day")
for title, d in (("renames", number_day), ("renames, days as text", day)):
    raw = R / "raw" / (T(t"{d:08d}.csv") if d is number_day else T(t"{d}.csv"))
    PIPES[title] = Each(
        DAYS, Step(i=reads(raw), o=makes((R / "clean" / raw.name).with_suffix(".pq")))
    )

# The whole of one pipeline, for each tenant's own root.
PIPES["tenants"] = Each(TENANTS, PIPES["sweep"].bind(root=R / "tenants" / tenant))

# Other keys for some, so that a run may finish within the audit's limit, or the
# paths collide.
KEYS_OF = {
    "dataset": [{"splits": [("train",)]}, {"shards": [(0,)]}],
    "tenants": [{"runs": [("a",)]}, {"tenants": [("t1",)]}],
    "renames": [{"days": [(20240101,), (20240102,)]}],
    "renames, days as text": [{"days": [("",), (".csv",)]}],
}


def eight():
    """bench/effects_corpus.py's pipelines, each step of each run in the graph's
    order, for every key at once."""
    with contextlib.redirect_stdout(io.StringIO()):
        pipes = runpy.run_path(str(Path(__file__).parent / "effects_corpus.py"))[
            "PIPES"
        ]
    indexes = {
        "example": DAYS,
        "partitions": DAYS,
        "checkpoints": Index("steps", "step"),
        "build": MODULES,
        "renames": DAYS,
        "shards": Index("both", "split", "idx"),
        "publish": JOBS,
        "subpaths": Index("rels", "rel"),
    }
    for title, steps in pipes.items():
        order = EffectGraph(steps, builtin_values=True).order()
        yield title, Each(indexes[title], Seq({s: steps[s] for s in order}))


def counts(items):
    return " ".join(f"{k} {v}" for k, v in sorted(Counter(items).items())) or "none"


def line(title, block, explain=False):
    t = time.perf_counter()
    s = summarise(block)
    ms = (time.perf_counter() - t) * 1e3
    print(f"\n{title}  ({len(s.uses)} ports, {ms:.0f} ms)")
    print("   needs:   ", counts(n.status for n in s.needs))
    pairs = {(str(c.x), str(c.y)) for c in s.clashes if c.needs is None}
    if pairs:
        print("   clashes: ", ", ".join(f"{x} x {y}" for x, y in sorted(pairs)))
    elif s.conditions:
        print("   one end if there are:", ", ".join(e.pattern for e in s.conditions))
    else:
        print("   one end, whatever the interleaving")
    if explain:
        print(s.report())


def audited(block, s, keys=None, trees=12, limit=30_000):
    """The summary's claims, checked: as they stand, and given what it asks for."""
    more = {"steps": [(1,), (2,)], "both": [("train", 0), ("train", 1)]}
    more["rels"] = [("a",), ("b",)]
    keysets = {**KEYS, **more, **(keys or {})}
    _, steps = sw.instances(block, ENV, keysets)
    tags = sorted({i.tag for i in steps})
    options = {
        "trees": trees,
        "stingy": [frozenset(), frozenset(tags[:1])],
        "limit": limit,
    }
    out = sw.audit(block, s, ENV, keysets, **options)
    if s.conditions:
        asked = s.given(*s.conditions)
        assert asked.deterministic
        out += sw.audit(block, asked, ENV, keysets, **options)
    return out


def audit_one(which):
    group, title = which
    block = dict(PIPES.items() if group == "nested" else eight())[title]
    s = summarise(block)
    found = Counter()
    for keys in KEYS_OF.get(title, [{}]) if group == "nested" else [{}]:
        found += audited(block, s, keys)
    return which, s.deterministic or bool(s.conditions), found


def audit():
    """Every pipeline's claims, each in a process of its own."""
    todo = [("nested", t) for t in PIPES] + [("eight", t) for t, _ in eight()]
    total, shown = Counter(), Counter()
    with ProcessPoolExecutor(min(4, os.cpu_count() or 1)) as pool:
        for (group, title), clean, found in pool.map(audit_one, todo):
            total += found
            if not clean:
                shown[bool(found["races"])] += 1
            print(f"{group}, {title}:", counts(found.elements()))
    print("\nevery claim held:", counts(total.elements()))
    print(f"pipelines with a clash: {shown[True]} raced, {shown[False]} did not")


def reorderings():
    print("\nReorderings")
    known = [R / d for d in ("raw", "clean", "features", "reports", "stats")]
    raw, clean = R / "raw" / T(t"{day}.csv"), R / "clean" / T(t"{day}.parquet")
    daily = Seq(
        ingest=Step(o=makes(raw)),
        clean=Step(i=reads(raw), o=makes(clean)),
        features=Step(i=reads(clean), o=makes(R / "features" / T(t"{day}.npz"))),
        stats=Step(i=reads(clean), o=makes(R / "stats" / T(t"{day}.json"))),
        purge=Step(o=deletes(raw)),
        report=Step(
            i=reads(R / "stats" / T(t"{day}.json")),
            o=makes(R / "reports" / T(t"{day}.html")),
        ),
    )
    print("   a day, in layers:", relax(daily, given=known))
    for a, b in itertools.pairwise(daily.parts):
        first, second = (Each(DAYS, daily.parts[n]) for n in (a, b))
        stops = fuse(first, second, given=known)
        print(f"   every day's {a}, then every {b}: ", end="")
        print("no barrier needed" if not stops else f"{len(stops)} clashes")
    total = Each(
        DAYS, Step(i=lists(R / "clean"), o=makes(R / "stats" / T(t"{day}.json")))
    )
    stops = fuse(Each(DAYS, daily.parts["clean"]), total, given=known)
    print("   every day's clean, then a step listing them all:", *stops[:1])


def reuse():
    print("\nOne summary, many instances")
    t = time.perf_counter()
    s = summarise(PIPES["sweep"])
    once = time.perf_counter() - t
    values = [{"root": P("/srv") / f"t{i}"} for i in range(20)]
    t = time.perf_counter()
    bound = [s.bind(v) for v in values]
    fast = (time.perf_counter() - t) / len(values)
    t = time.perf_counter()
    fresh = [summarise(PIPES["sweep"].bind(v)) for v in values]
    slow = (time.perf_counter() - t) / len(values)
    same = all(
        [n.status for n in a.needs] == [n.status for n in b.needs]
        for a, b in zip(bound, fresh, strict=True)
    )
    print(
        f"   made once: {once * 1e3:.0f} ms; bound: {fast * 1e3:.1f} ms each;", end=""
    )
    print(f" made again: {slow * 1e3:.0f} ms each; same answers: {same}")


if __name__ == "__main__":
    args = argparse.ArgumentParser()
    args.add_argument("--audit", action="store_true")
    args.add_argument("--explain")
    args = args.parse_args()
    if args.audit:
        audit()
        raise SystemExit
    for title, block in PIPES.items():
        if args.explain in (None, title):
            line(title, block, args.explain is not None)
    if args.explain is None:
        print("\n\nThe eight of bench/effects_corpus.py, for every key at once")
        for title, block in eight():
            line(title, block)
        reorderings()
        reuse()

"""Cost of EffectGraph(..., thorough=True) on pipelines of many steps, and on
pairs built to be hard.

    PYTHONPATH=src python bench/effects_scale.py [--quick] [--json out.json]

A pipeline here is several datasets under one {root}, each taken through the
same stages as real ones are: landed, converted (a changed suffix), cleaned,
summarised (a changed stem), sharded with a manifest, mirrored through a
SubPath, trained on and evaluated, published from a scratch directory, and its raw
files deleted. Datasets differ in how they lay
their files out, so ports of two datasets are not all told apart by a literal
segment. For each size, under shared bindings and (smaller) independent ones: the
seconds taken by the rules alone and with ``thorough``, the links by certainty,
and a digest of every link and its example, to compare versions of wend
(equal digests, equal graphs).

The hard pairs: names used many times over, SubPaths on both sides, and
deferred operations stacked. Each is asked of the oracle alone, in both modes,
within the budget `relate` gives it: the seconds, the steps, and its answers.
Machine-specific: compare runs on one machine.
"""

import collections
import hashlib
import json
import sys
import time

from wend import (
    Absent,
    Creatable,
    Exists,
    File,
    Listable,
    P,
    Param,
    Readable,
    Step,
    SubPath,
    T,
    Writable,
    _languages,
)
from wend._relate import _BUDGET
from wend.effects import EffectGraph


def reads(e):
    return e.requires(File, Exists, Readable)


def makes(e):
    return e.requires(Absent, Creatable).ensures(File, Exists)


def writes(e):
    return e.requires(Writable).ensures(File, Exists)


root, day, run, job = (
    Param("root"),
    Param("day", type=str),
    Param("run", type=str),
    Param("job", type=str),
)
split = Param("split", choices={"train", "valid"})
idx, epoch = Param("idx", type=int), Param("epoch", type=int)
key, rel, table = Param("key", type=str), SubPath("rel"), Param("table", type=str)
R = P(root)


def dataset(d):
    """The steps of dataset ``d`` (thirteen)."""
    # Every third dataset is kept under its key, every third under its table:
    # directories no literal tells apart.
    home = [R / f"set{d}", R / key / f"set{d}", R / "tables" / table][d % 3]
    raw = home / "raw" / T(t"{day}.csv")
    clean = home / "clean" / T(t"{day}.parquet")
    shards = home / "shards" / split
    ckpt = home / "runs" / run
    tmp = R / "tmp" / T(t"{job}")
    return {
        "land": Step(o=makes(raw)),
        "convert": Step(i=reads(raw), o=makes(raw.with_suffix(".parquet"))),
        "clean": Step(i=reads(raw.with_suffix(".parquet")), o=makes(clean)),
        "stats": Step(i=reads(raw), o=writes(raw.with_stem("summary"))),
        "shard": Step(i=reads(clean), o=makes(shards / T(t"{idx:05d}.tar"))),
        "manifest": Step(
            i=shards.requires(Listable), o=writes(home / "shards" / T(t"{split}.json"))
        ),
        "mirror": Step(i=reads(clean), o=writes(home / "mirror" / rel)),
        "train": Step(
            i=reads(home / "shards" / T(t"{split}.json")),
            s=shards.requires(Listable),
            o=makes(ckpt / T(t"{epoch:03d}.pt")),
        ),
        "eval": Step(
            i=reads(ckpt / T(t"{epoch:03d}.pt")),
            o=makes((ckpt / T(t"{epoch:03d}.pt")).with_suffix(".json")),
        ),
        "best": Step(i=ckpt.requires(Listable), o=writes(ckpt / "best" / "model.pt")),
        "stage": Step(i=reads(clean), o=makes(tmp / T(t"set{str(d)}-{day}.parquet"))),
        "publish": Step(
            i=reads(tmp / T(t"set{str(d)}-{day}.parquet")),
            o=makes(R / "out" / f"set{d}" / T(t"{day}.parquet")),
        ),
        "purge": Step(o=raw.requires(Exists).ensures(Absent)),
    }


def pipeline(datasets):
    return {
        f"{name}{d}": step for d in range(datasets) for name, step in dataset(d).items()
    }


def shown(v):
    return sorted(v.texts.items(), key=repr) if hasattr(v, "texts") else v


def digest(g):
    """Every link, its three answers and its example, as text."""
    h = hashlib.sha256()
    for x in (*g.edges, *g.hazards, *g.conflicts):
        ex = x.example()
        bound = ex and [
            sorted((k, repr(shown(v))) for k, v in env.items())
            for env in (ex.a_bindings, ex.b_bindings)
        ]
        h.update(repr((repr(x), x.certainty, x._answers, repr(ex), bound)).encode())
    return h.hexdigest()[:12]


f, n, p, q, r, s, u = (Param(name) for name in "fnpqrsu")
sa, sb = SubPath("sa"), SubPath("sb")
twice = P("d") / T(t"{p}{q}") / T(t"{q}{p}") / T(t"{p}-{q}")
renamed = (P(f) / T(t"{p}.txt") / sa / T(t"{n:d}.{q}") / sb).with_suffix(".b")


def stacked(k):
    """An expression under ``k`` deferred operations and more, each on the
    last, with names and a SubPath of its own used at each."""
    e = R / T(t"{p}.{q}") / sa
    for i in range(k):
        if i % 2:
            e = (e.with_suffix(".b") / T(t"{q}{str(i)}")).parent.with_stem("a")
        else:
            e = e.with_suffix(".c") / sb
    return e


HARD = {
    "seven names": (
        P("d") / T(t"{p}{q}{r}{s}{u}{f}{n}") / T(t"{n}{f}{u}{s}{r}{q}{p}"),
        P("d") / T(t"{f}{n}{p}-{q}{r}{s}{u}") / T(t"{q}{p}{r}{u}{s}{n}{f}"),
    ),
    "literals to factor": (twice, P("d") / "abcabcabc" / "abcabcabc" / "abcabc-abc"),
    "two subpaths, renamed": (
        renamed / T(t"{p}.txt") / T(t"{n:d}.{q}") / T(t"{n:d}.{q}"),
        renamed / T(t"{p}.txt") / T(t"{p}.txt") / sa / T(t"{n:d}.{q}"),
    ),
    "subpaths astride": (R / sa / "k" / sb / "k" / sa, R / sb / "k" / sa / "k" / sb),
    "2 operations stacked": (stacked(2) / T(t"{p}"), stacked(1) / T(t"{q}.x")),
    "4 operations stacked": (stacked(4) / T(t"{p}"), stacked(3) / T(t"{q}.x")),
    "8 operations stacked": (stacked(8) / T(t"{p}"), stacked(7) / T(t"{q}.x")),
}


def main():
    out = {}
    quick = "--quick" in sys.argv
    print(
        f"{'bindings':11} {'steps':>5} {'ports':>5} {'rules s':>8} {'thorough s':>10}"
        f" {'links':>6}"
    )
    # Independent bindings cost far more, in the rules' search for examples.
    for shared, sizes in ((True, (1, 2, 4, 8, 16)), (False, (1, 2))):
        mode = "shared" if shared else "independent"
        for n in sizes[: 1 + shared] if quick else sizes:
            steps = pipeline(n)
            # Bound apart, one run's root may be what another deletes.
            existing = [R] if shared else []
            times = []
            for thorough in (False, True):
                t = time.perf_counter()
                g = EffectGraph(
                    steps, shared=shared, existing=existing, thorough=thorough
                )
                times.append(time.perf_counter() - t)
            links = [*g.edges, *g.hazards, *g.conflicts]
            c = dict(sorted(collections.Counter(x.certainty for x in links).items()))
            d = digest(g)
            out[f"{len(steps)} steps, {mode}"] = [*times, c, d]
            print(
                f"{mode:11} {len(steps):5} {len(g.ports):5} {times[0]:8.2f}"
                f" {times[1]:10.2f} {len(links):6}  {c}  {d}",
                flush=True,
            )
    print()
    for name, (a, b) in HARD.items():
        for mode, decide in (
            ("shared", _languages.relate_shared),
            ("independent", _languages.relate_independent),
        ):
            t = time.perf_counter()
            with _languages.budget(_BUDGET):
                try:
                    found = decide(a, b)
                    answers = [found[how] for how in _languages.HOWS]
                except _languages.Exhausted:
                    answers = ["budget exhausted"]
                left = _languages._left.get()
            t, steps = time.perf_counter() - t, _BUDGET - max(left[0], 0)
            out[f"{name}, {mode}"] = [t, steps, answers]
            print(
                f"{name:22} {mode:11} {t:7.2f} s {steps:8} steps  {' '.join(answers)}",
                flush=True,
            )
    if "--json" in sys.argv:
        with open(sys.argv[sys.argv.index("--json") + 1], "w") as f:
            json.dump(out, f, indent=1)


if __name__ == "__main__":
    main()

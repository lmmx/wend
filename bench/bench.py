"""Benchmarks across workloads, with baselines.

Run with: uv run python bench/bench.py [--quick] [workload ...]

Workloads: single, batch, shared, matching, match_columns, shapes, discovery,
walk_columns, inference, symbolic (all by default). match_columns and
walk_columns are the boundaries a native backend is judged on (#37): paths in,
typed columns out. They time wend_native too where it is installed (native/README.md);
nothing else here needs it. For one core: taskset -c 0 python bench/bench.py ...

Every timing is the median of R repeats (min and max shown), each repeat timing
a loop of N calls; values are nanoseconds per item. Absolute numbers are
machine-specific: compare rows within one run. The environment is printed
first.
"""

from __future__ import annotations

import os
import platform
import re
import statistics
import sys
import tempfile
import timeit
from pathlib import Path

from wend import P, Param, Segment, SubPath, T


QUICK = "--quick" in sys.argv
R = 3 if QUICK else 7


def env_line() -> str:
    cpu = platform.processor() or "unknown"
    if os.path.exists("/proc/cpuinfo"):
        for ln in open("/proc/cpuinfo"):
            if ln.startswith("model name"):
                cpu = ln.split(":", 1)[1].strip()
                break
    try:
        import polars as pl

        plv = pl.__version__
    except ImportError:
        plv = "absent"
    return (
        f"Python {sys.version.split()[0]} | polars {plv} | {platform.platform()} | "
        f"{cpu} | {os.cpu_count()} CPUs"
    )


def bench(fn, number: int) -> tuple[float, float, float]:
    ts = [t / number * 1e9 for t in timeit.repeat(fn, number=number, repeat=R)]
    return statistics.median(ts), min(ts), max(ts)


def interleaved(n: int, cases: dict) -> list[tuple[str, tuple[float, float, float]]]:
    """Per item of ``n``, each case timed once per round, so that a machine whose speed
    drifts slows every row alike and the rows can be compared."""
    for fn in cases.values():
        fn()  # warm up: imports, caches, thread pools
    times: dict = {name: [] for name in cases}
    for _ in range(R):
        for name, fn in cases.items():
            times[name].append(timeit.timeit(fn, number=1) / n * 1e9)
    return [(k, (statistics.median(t), min(t), max(t))) for k, t in times.items()]


def native_matcher():
    """`wend_native.match_columns`, or None where it is not installed."""
    try:
        from wend_native import match_columns as native
    except ImportError:
        return None
    return native


def table(title: str, rows: list[tuple[str, tuple[float, float, float]]]) -> None:
    print(f"\n### {title}\n")
    print("| case | median ns/item | min | max |")
    print("|---|---:|---:|---:|")
    for name, (med, lo, hi) in rows:
        print(f"| {name} | {med:,.0f} | {lo:,.0f} | {hi:,.0f} |")


root, split = Param("root"), Segment("split")
idx, total = Param("idx", type=int), Param("total", type=int)
shard = root / "data" / split / T(t"chunk_{idx:04d}-of-{total:04d}.parquet")
B = {"root": "/mnt/storage", "split": "train", "idx": 7, "total": 100}
OUT = "/mnt/storage/data/train/chunk_0007-of-0100.parquet"
compiled = shard.compile()
assert compiled.render(B) == shard.render(B) == OUT


def single() -> None:
    n = 2_000 if QUICK else 20_000
    rows = [
        ("wend render (interpreter)", bench(lambda: shard.render(B), n)),
        ("wend resolve -> Path (interpreter)", bench(lambda: shard.resolve(B), n)),
        ("wend compiled render -> str", bench(lambda: compiled.render(B), n)),
        ("wend compiled call -> Path", bench(lambda: compiled(B), n)),
        (
            "baseline: eager pathlib joins",
            bench(
                lambda: (
                    Path(B["root"])
                    / "data"
                    / B["split"]
                    / f"chunk_{B['idx']:04d}-of-{B['total']:04d}.parquet"
                ),
                n,
            ),
        ),
        (
            "baseline: f-string -> str (no validation)",
            bench(
                lambda: (
                    f"{B['root']}/data/{B['split']}/chunk_{B['idx']:04d}-of-{B['total']:04d}.parquet"
                ),
                n,
            ),
        ),
        (
            "baseline: os.path.join (no validation)",
            bench(
                lambda: os.path.join(
                    B["root"],
                    "data",
                    B["split"],
                    f"chunk_{B['idx']:04d}-of-{B['total']:04d}.parquet",
                ),
                n,
            ),
        ),
    ]
    table("Single resolution (README shard expression)", rows)


def batch() -> None:
    n = 10_000 if QUICK else 100_000
    data = [
        {"root": "/mnt/storage", "split": "train", "idx": i, "total": n}
        for i in range(n)
    ]
    rows = [
        (
            "wend compiled.many(rows) -> list[str]",
            bench(lambda: compiled.many(data), 1),
        ),
        (
            "baseline: list comprehension f-string",
            bench(
                lambda: [
                    f"{r['root']}/data/{r['split']}/chunk_{r['idx']:04d}-of-{r['total']:04d}.parquet"
                    for r in data
                ],
                1,
            ),
        ),
    ]
    try:
        import polars as pl

        from wend.frame import resolve_frame, to_polars

        df = pl.DataFrame(data)
        assert resolve_frame(shard, df).to_list()[:3] == compiled.many(data[:3])
        lowered = to_polars(shard, df.schema)
        # A root column that render normalises ("/mnt/./storage/" -> "/mnt/storage").
        messy = df.with_columns(root=pl.Series(["/mnt/./storage/"] * n))
        assert resolve_frame(shard, messy).to_list()[:3] == compiled.many(data[:3])
        rows.append(
            (
                "wend.frame.resolve_frame (validated)",
                bench(lambda: resolve_frame(shard, df), 1),
            )
        )
        rows.append(
            (
                "wend.frame.resolve_frame (non-canonical root column)",
                bench(lambda: resolve_frame(shard, messy), 1),
            )
        )
        rows.append(
            (
                "wend.frame to_polars select (no validation)",
                bench(lambda: df.select(lowered), 1),
            )
        )
    except ImportError:
        pass
    rows = [(name, tuple(x / n for x in t)) for name, t in rows]  # type: ignore[misc]
    table(f"Batch resolution ({n:,} rows; per row)", rows)


def shared() -> None:
    """Several expressions rendered together: one compiled set vs one call each."""
    from wend import compile_many

    stem, rel = Param("stem"), SubPath("rel")
    run, index = Param("run", type=int), Param("index", type=int)
    sets = {
        "a lens's two sides": (
            [P("src") / rel / T(t"{stem}.md"), P("site") / rel / T(t"{stem}.html")],
            {"rel": "guide/setup", "stem": "install"},
        ),
        "a project's 6 paths": (
            [
                root / "data/raw",
                root / "data/processed",
                root / "models" / T(t"model-{index:03d}.pt"),
                root / "config.yaml",
                root / "logs" / T(t"run-{run:04d}") / "stdout.txt",
                root / "logs" / T(t"run-{run:04d}") / "stderr.txt",
            ],
            {"root": "/srv/p", "run": 7, "index": 3},
        ),
        "a shard's 3 files": (
            [
                shard,
                shard.with_suffix(".idx"),
                shard.with_suffix(".sha256"),
            ],
            B,
        ),
    }
    n = 2_000 if QUICK else 20_000
    rows = []
    for name, (exprs, env) in sets.items():
        each = [e.compile()._fn for e in exprs]
        together = compile_many(exprs)._fn
        assert together(env) == tuple(f(env) for f in each)
        rows.append(
            (
                f"{name}: compiled, one call each",
                bench(lambda: [f(env) for f in each], n),
            )
        )
        rows.append(
            (f"{name}: compile_many, one call", bench(lambda: together(env), n))
        )
    table("Rendering sets of expressions (per set)", rows)


def matching() -> None:
    n = 2_000 if QUICK else 10_000
    rx = re.compile(
        r"(?P<root>.*)/data/(?P<split>[^/]+)/chunk_(?P<idx>\d{4})-of-(?P<total>\d{4})\.parquet"
    )

    def regex_baseline():
        m = rx.fullmatch(OUT)
        d = m.groupdict()
        return d["root"], d["split"], int(d["idx"]), int(d["total"])

    bound = shard.bind(root="/mnt/storage")
    rows = [
        ("wend match (head unbound)", bench(lambda: shard.match(OUT), n)),
        ("wend match (root bound)", bench(lambda: bound.match(OUT), n)),
        (
            "wend match_all(fast=False) (full search, head unbound)",
            bench(lambda: shard.match_all(OUT, fast=False), n),
        ),
        (
            "baseline: hand-written regex + int() (no round-trip check)",
            bench(regex_baseline, n),
        ),
    ]
    table("Matching one path to typed bindings", rows)


# The shard expression's segments after its head. Searching for them from the end
# of the path, and taking the head as what is left, is about four times as fast in
# Polars as one regex over the whole path with a group for the head.
SHARD_TAIL = r"(/data/([^/]+)/chunk_(-?[0-9]+)-of-(-?[0-9]+)\.parquet)$"
SHARD_COLUMNS = ["root", "split", "idx", "total"]


def polars_match(paths, verified: bool = True):
    """The shard expression's bindings of each path as a frame, null where it
    does not match: a regex and casts on Polars' streaming engine (all cores),
    then (``verified``) each row rendered by `resolve_frame` and compared with
    its path, as `match` verifies a reading.

    The fastest way found in Polars, written by hand for this one layout. It
    assumes canonical paths and a root longer than "/", and leaves null any path
    it cannot read, for whatever reason.
    """
    import polars as pl

    from wend.frame import resolve_frame

    df = (
        pl.LazyFrame({"path": paths}, schema={"path": pl.String})
        .select("path", g=pl.col("path").str.extract_groups(SHARD_TAIL))
        .select(
            "path",
            pl.col("g").struct.rename_fields(["tail", *SHARD_COLUMNS[1:]]),
        )
        .unnest("g")
        .select(
            "path",
            pl.when(pl.col("tail").is_not_null())
            .then(pl.col("path").str.strip_suffix(pl.col("tail")))
            .alias("root"),
            "split",
            pl.col("idx", "total").cast(pl.Int64, strict=False),
        )
        .collect(engine="streaming")
    )
    if verified:
        hit = df if df["idx"].null_count() == 0 else df.drop_nulls()
        # resolve_frame raises if render would refuse a row; the paths here have none.
        ok = resolve_frame(shard, hit.select(SHARD_COLUMNS)) == hit["path"]
        assert ok.all()
    return df


def match_columns() -> None:
    """Many paths to typed columns: every way there is without native code."""
    n = 20_000 if QUICK else 200_000
    paths = [
        f"/mnt/storage/data/split{i % 20}/chunk_{i % 10_000:04d}-of-10000.parquet"
        for i in range(n)
    ]
    rx = re.compile(
        r"(.*)/data/([^/]+)/chunk_(-?[0-9]+)-of-(-?[0-9]+)\.parquet", re.DOTALL
    )

    def loop():
        return [shard.match(p) for p in paths]

    def regex():
        out = []
        for p in paths:
            m = rx.fullmatch(p)
            out.append((m[1], m[2], int(m[3]), int(m[4])))
        return out

    want = [(m["root"], m["split"], m["idx"], m["total"]) for m in loop()]
    assert regex() == want
    cases = {
        "wend match, one call per path (verified)": loop,
        "baseline: hand-written re + int() (unverified)": regex,
    }
    native = native_matcher()
    try:
        import polars as pl
    except ImportError:
        pl = None
    if native is not None:
        assert (
            list(zip(*native(shard, paths).to_pydict().values(), strict=True)) == want
        )
        cases |= {
            "wend_native, list to lists, 1 thread (verified)": (
                lambda: native(shard, paths, threads=1).to_pydict()
            ),
            "wend_native, from a list, 1 thread (verified)": (
                lambda: native(shard, paths, threads=1)
            ),
            "wend_native, from a list (verified)": lambda: native(shard, paths),
        }
    if pl is not None:
        series = pl.Series("path", paths)
        assert polars_match(series).select(SHARD_COLUMNS).rows() == want
        cases |= {
            "Polars, from a list (verified)": lambda: polars_match(paths),
            "Polars, from a Series (verified)": lambda: polars_match(series),
            "Polars, from a Series (unverified)": (
                lambda: polars_match(series, verified=False)
            ),
        }
        if native is not None:
            assert pl.DataFrame(native(shard, series)).rows() == want
            cases |= {
                "wend_native, Series to DataFrame, 1 thread (verified)": (
                    lambda: pl.DataFrame(native(shard, series, threads=1))
                ),
                "wend_native, Series to DataFrame (verified)": (
                    lambda: pl.DataFrame(native(shard, series))
                ),
            }
    table(f"Paths to typed columns ({n:,} paths; per path)", interleaved(n, cases))

    # A layout that no regex reads exactly: a SubPath, a padded name whose fill the name
    # may hold, and a repeated parameter. wend has no fast plan for it.
    n //= 10
    rel, name = SubPath("rel"), Param("name", type=str)
    padded = root / rel / T(t"{name:_<12}") / T(t"{name}-{idx:+06d}.bin")
    bound = padded.bind(root="/mnt/storage")
    paths = [
        f"/mnt/storage/a/b/{f'run_{i % 50}':_<12}/run_{i % 50}-{i:+06d}.bin"
        for i in range(n)
    ]
    want = [bound.match(p).bindings for p in paths]
    cases = {"wend match, one call per path": lambda: [bound.match(p) for p in paths]}
    if native is not None:
        columns = native(bound, paths)
        assert columns.fallback is None and columns.referred == 0
        assert columns.to_pydict() == {k: [m[k] for m in want] for k in want[0]}
        cases["wend_native, 1 thread"] = lambda: native(bound, paths, threads=1)
        cases["wend_native"] = lambda: native(bound, paths)
    table(
        f"A layout without a fast plan ({n:,} paths; per path)", interleaved(n, cases)
    )


def walk_columns() -> None:
    """Files on disk to typed columns: every way there is without native code."""
    dirs, files = (20, 250) if QUICK else (20, 2_000)
    n = dirs * files
    with tempfile.TemporaryDirectory() as tmp:
        for d in range(dirs):
            p = Path(tmp, "data", f"split{d}")
            p.mkdir(parents=True)
            for i in range(files):
                (p / f"chunk_{i:04d}-of-{files:04d}.parquet").touch()
            (p / "README.md").touch()
        data = f"{tmp}/data"

        def names():
            return sum(len(os.listdir(f"{data}/{d}")) for d in os.listdir(data))

        def wend_glob():
            return list(shard.glob(root=tmp))

        def listed():
            """Every path at the depth the expression has, in path order."""
            with os.scandir(data) as it:
                ds = sorted(e.name for e in it if e.is_dir(follow_symlinks=False))
            return [
                f"{data}/{d}/{f}" for d in ds for f in sorted(os.listdir(f"{data}/{d}"))
            ]

        want = [(m["root"], m["split"], m["idx"], m["total"]) for m in wend_glob()]
        assert len(want) == n
        cases = {
            "floor: os.listdir, names only": names,
            "floor: every path as a str, in order": listed,
            "wend glob (verified)": wend_glob,
        }
        try:
            import polars as pl
        except ImportError:
            pl = None
        if pl is not None:

            def columnar(verified=True):
                return polars_match(listed(), verified).drop_nulls()

            assert columnar().select(SHARD_COLUMNS).rows() == want
            cases |= {
                "os.listdir + Polars (verified)": columnar,
                "os.listdir + Polars (unverified)": lambda: columnar(False),
            }
        native = native_matcher()
        if native is not None:

            def walked(threads=None):
                found = native(shard, listed(), threads=threads)
                return found if pl is None else pl.DataFrame(found).drop_nulls()

            if pl is not None:
                assert walked().rows() == want
            cases |= {
                "os.listdir + wend_native, 1 thread (verified)": lambda: walked(1),
                "os.listdir + wend_native (verified)": walked,
            }
        rows = interleaved(n, cases)
        table(f"Files on disk to typed columns ({n:,} matching files; per file)", rows)


def shapes() -> None:
    """Matching layouts beyond the README shard: SubPath, other int bases,
    choices, and a string field before other fields."""
    n = 2_000 if QUICK else 10_000
    rel, stem = SubPath("rel"), Param("stem")
    kind = Param("kind", choices={"img", "txt", "bin"})
    model, epoch = Param("model"), Param("epoch", type=int)
    cases = [
        (
            "SubPath, fixed tail (root bound)",
            (root / "data" / rel / "x" / T(t"chunk_{idx:04d}.bin")).bind(
                root="/mnt/storage"
            ),
            "/mnt/storage/data/a/b/c/x/chunk_0007.bin",
        ),
        (
            "SubPath then a file (root bound)",
            (root / rel / T(t"{stem}.py")).bind(root="/src"),
            "/src/pkg/sub/mod.py",
        ),
        (
            "choices + hex",
            P("/objs") / split / T(t"{kind}_{idx:04x}.bin"),
            "/objs/train/img_00ff.bin",
        ),
        (
            "string before a padded int",
            P("/ckpt") / T(t"{model}_epoch{epoch:03d}.pt"),
            "/ckpt/resnet_50_epoch007.pt",
        ),
    ]
    rows = []
    for name, e, path in cases:
        assert e.match(path) is not None, name
        rows.append((f"wend match: {name}", bench(lambda e=e, p=path: e.match(p), n)))
        rows.append(
            (
                f"wend match_all(fast=False): {name}",
                bench(lambda e=e, p=path: e.match_all(p, fast=False), n),
            )
        )
    rx = re.compile(r"/mnt/storage/data/(?:(.+)/)?x/chunk_(\d{4})\.bin")

    def regex_baseline():
        m = rx.fullmatch(cases[0][2])
        return m[1] or ".", int(m[2])

    rows.append(
        (
            "baseline: hand-written regex, SubPath case (no round-trip check)",
            bench(regex_baseline, n),
        )
    )
    table("Matching other layouts", rows)


def discovery() -> None:
    dirs, files = (5, 200) if QUICK else (20, 500)
    with tempfile.TemporaryDirectory() as tmp:
        for d in range(dirs):
            p = Path(tmp, "data", f"split{d}")
            p.mkdir(parents=True)
            for i in range(files):
                (p / f"chunk_{i:04d}-of-{files:04d}.parquet").touch()
            (p / "README.md").touch()
        total_files = dirs * files
        rx = re.compile(r"chunk_(\d{4})-of-(\d{4})\.parquet")

        def pathlib_glob():
            out = []
            for f in Path(tmp, "data").glob("*/chunk_*-of-*.parquet"):
                m = rx.fullmatch(f.name)
                if m:
                    out.append((f.parent.name, int(m[1]), int(m[2])))
            return out

        def os_walk():
            out = []
            for dp, _, fs in os.walk(os.path.join(tmp, "data")):
                for f in fs:
                    m = rx.fullmatch(f)
                    if m:
                        out.append((os.path.basename(dp), int(m[1]), int(m[2])))
            return out

        def wend_glob():
            return list(shard.glob(root=tmp))

        assert len(wend_glob()) == len(pathlib_glob()) == total_files
        rows = [
            ("wend glob (typed, verified)", bench(wend_glob, 1)),
            ("baseline: Path.glob + regex", bench(pathlib_glob, 1)),
            ("baseline: os.walk + regex", bench(os_walk, 1)),
        ]
        rows = [(name, tuple(x / total_files for x in t)) for name, t in rows]  # type: ignore[misc]
        table(f"Filesystem discovery ({total_files:,} matching files; per file)", rows)


def inference() -> None:
    from wend.infer import infer

    n = 2_000 if QUICK else 20_000
    paths = [f"data/split{i % 20}/chunk_{i:05d}-of-{n:05d}.parquet" for i in range(n)]
    paths += [f"logs/2026-01-{d:02d}.log" for d in range(1, 29)] + [
        "README.md",
        "pyproject.toml",
    ]
    schema = infer(paths)
    assert schema.check(paths[:50]) == []
    rows = [("infer (paths given as strings)", bench(lambda: infer(paths), 1))]
    rows = [(name, tuple(x / len(paths) for x in t)) for name, t in rows]  # type: ignore[misc]
    table(
        f"Layout inference ({len(paths):,} paths -> {len(schema.layouts)} layouts; per path)",
        rows,
    )


def symbolic() -> None:
    n = 2_000 if QUICK else 10_000
    rows = [
        (
            "construct shard expression",
            bench(
                lambda: (
                    root / "data" / split / T(t"chunk_{idx:04d}-of-{total:04d}.parquet")
                ),
                n,
            ),
        ),
        (
            "bind(root=..., total=...)",
            bench(lambda: shard.bind(root="/mnt", total=100), n),
        ),
        (
            "parent / suffix / with_suffix",
            bench(lambda: (shard.parent, shard.suffix, shard.with_suffix(".json")), n),
        ),
        (
            "compile() (cached on the expression)",
            bench(lambda: shard.compile(), n // 10),
        ),
        (
            "construct + render nested SubPath",
            bench(lambda: (P("/srv") / SubPath("rel") / "x").render(rel="a/b"), n),
        ),
    ]
    table("Symbolic operations", rows)


WORKLOADS = {
    "single": single,
    "batch": batch,
    "shared": shared,
    "matching": matching,
    "match_columns": match_columns,
    "shapes": shapes,
    "discovery": discovery,
    "walk_columns": walk_columns,
    "inference": inference,
    "symbolic": symbolic,
}

if __name__ == "__main__":
    chosen = [a for a in sys.argv[1:] if not a.startswith("--")] or list(WORKLOADS)
    unknown = sorted(set(chosen) - WORKLOADS.keys())
    if unknown:
        sys.exit(f"unknown workloads {unknown}; choose from {list(WORKLOADS)}")
    print(env_line())
    for name in chosen:
        WORKLOADS[name]()

"""Run the whole demonstration on real TLC files:  python pipeline.py"""

import hashlib
import shutil
import sys
import tempfile
from pathlib import Path

import jobs
import polars as pl
from get_data import MONTHS, fetch
from lake import Lake, lake, month, partition_naive, plan, service, year

from wend import Lens, P, Param, T


SERVICES = ["green"]


def execute(graph, order=None) -> None:
    """Run each step of `graph`, in its own order unless given another."""
    for name in order or graph.order():
        kind, s, _ = name.split()
        paths = graph.steps[name].paths
        if kind == "partition":
            src = paths["src"].check()
            for (y, m), rows in jobs.split_by_pickup(src, s):
                dst = paths["out"].resolve(year=y, month=m)
                jobs.write(rows, dst)
                paths["out"].confirm(year=y, month=m)
        elif kind == "compact":
            with graph.steps[name]() as p:
                parts = (P(p["src"]) / T(t"{Param('part')}.parquet")).glob()
                jobs.write(jobs.concat(m.path for m in parts), p["out"])
        else:
            with graph.steps[name]() as p:
                p["old"].unlink()


def fresh(work: Path, name: str, cache: Path) -> Path:
    """A new lake root holding only raw files."""
    root = work / name
    for s in SERVICES:
        for y, m in MONTHS:
            dst = lake.raw.resolve(lake=root, service=s, file_year=y, file_month=m)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(cache / dst.name, dst)
    return root


def monthly_rows(root: Path) -> dict[str, int]:
    return {
        f"{m['year']}-{m['month']:02d}": jobs.rows(m.path)
        for m in Lake(root).monthly.glob()
    }


def main(cache: Path, work: Path) -> None:
    print("1. PLAN: relate every run before any starts")
    naive = plan(work / "naive", SERVICES, MONTHS, partition=partition_naive)
    print(f"   one file name per month:   {len(naive.conflicts)} conflicts")
    print(
        "     e.g.",
        naive.explain("partition green 2024-01", "partition green 2024-02")[0],
    )
    root = fresh(work, "lake", cache)
    graph = plan(root, SERVICES, MONTHS)
    print(f"   name carries its source:   {len(graph.conflicts)} conflicts, stages:")
    for stage in graph.stages():
        print("    ", stage)

    print("\n2. WRITE: the planned order, against two plausible mistakes")
    execute(graph)
    good = monthly_rows(root)
    fresh(work, "naive", cache)
    execute(naive)
    fresh(work, "loop", cache)
    loop = plan(work / "loop", SERVICES, MONTHS)
    per_month = [
        f"{k} {s} {y}-{m:02d}"
        for s in SERVICES
        for y, m in MONTHS
        for k in ("partition", "compact", "purge")
    ]
    execute(loop, per_month)
    print(f"   {'monthly rows':<34}" + "".join(f"{k:>10}" for k in good))
    for label, got in [
        ("planned", good),
        ("month-by-month loop", monthly_rows(work / "loop")),
        ("one file name per month", monthly_rows(work / "naive")),
    ]:
        print(f"   {label:<34}" + "".join(f"{got.get(k, 0):>10,}" for k in good))

    print("\n3. DISCOVER: read typed bindings back from the tree")
    found = list(Lake(root).trips.glob())
    spilled = Lake(root).trips.where(
        lambda m: (m["year"], m["month"]) != (m["file_year"], m["file_month"])
    )
    spilled = list(spilled.glob())
    print(
        f"   {len(found)} files, {len(spilled)} holding trips from outside their file's month:"
    )
    for m in spilled:
        print(
            f"     {m['year']}-{m['month']:02d} from file {m['file_year']}-{m['file_month']:02d}:"
            f" {jobs.rows(m.path)} trips"
        )

    print("\n4. ADOPT: a tree Polars partitioned, with its own spelling (month=1)")
    foreign = work / "polars"
    raw = [
        cache / f"{s}_tripdata_{y}-{m:02d}.parquet" for s in SERVICES for y, m in MONTHS
    ]
    at = pl.col(jobs.PICKUP["green"]).dt
    jobs.concat(raw).with_columns(
        service=pl.lit("green"), year=at.year(), month=at.month()
    ).write_parquet(foreign, partition_by=["service", "year", "month"])
    hive = (
        P(foreign)
        / T(t"service={service}")
        / T(t"year={year:d}")
        / T(t"month={month:d}")
        / "00000000.parquet"
    )
    adopt = Lens(hive, Lake(work / "adopted").monthly)
    for src, dst in adopt.map(sorted(foreign.rglob("*.parquet"))):
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(src, dst)
        print(
            f"     {src.relative_to(foreign)}  ->  {dst.relative_to(work / 'adopted')}"
        )
    adopted = monthly_rows(work / "adopted")
    print(
        "   Polars' own partitioning agrees with the planned run:",
        all(adopted[k] == n for k, n in good.items()),
    )

    print("\n5. REBASE: the same dataset under another root")
    new = work / "archive" / "v2"
    moved = 0
    for name in ("trips", "monthly"):
        old = getattr(Lake(root), name)
        move = Lens(old, old.rebase(root, new))
        for src, dst in move.map(m.path for m in old.glob()):
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(src, dst)
            assert digest(src) == digest(dst) and move.backward(dst) == Path(src)
            moved += 1
    print(
        f"   {moved} files copied, digests equal, every new path maps back to its old one"
    )

    print("\n6. VALIDATE: the moved tree, then the same tree damaged")
    print("  ", Lake(new).validate())
    month_dir = lake.month_dir.resolve(lake=new, service="green", year=2024, month=1)
    (month_dir / "from-2024-01.parquet.tmp").touch()  # an interrupted write
    month_dir.with_name("month=1").mkdir()  # another tool's spelling
    (month_dir.with_name("month=1") / "from-2024-01.parquet").touch()
    lost = lake.trips.resolve(
        lake=new, service="green", year=2024, month=4, file_year=2024, file_month=3
    )
    lost.unlink()  # a month left empty
    print(
        "  ", str(Lake(new).validate()).replace(str(new), "v2").replace("\n", "\n   ")
    )


def digest(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


if __name__ == "__main__":
    cache = fetch(Path(sys.argv[1] if len(sys.argv) > 1 else "data"))
    with tempfile.TemporaryDirectory() as tmp:
        main(cache, Path(tmp))

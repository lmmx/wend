"""The NYC taxi lake as data-dependent steps: partition, compact, purge.

Each raw file is split by pickup month, and which months it holds is known only
once it is read: January's trips are partly in February's file. So `partition`
finds its outputs, `compact` takes every file of a month there is, and `purge`
deletes a raw file only once every month it fed is compacted, from the files that
are there now.

    python experiments/data_steps/taxi_lake.py          # made-up trips
    python experiments/data_steps/taxi_lake.py <dir>    # TLC's green files, in <dir>
"""

import shutil
import sys
import tempfile
from collections import defaultdict
from datetime import datetime
from pathlib import Path

import polars as pl

from wend import (
    Absent,
    Exists,
    File,
    P,
    Param,
    Readable,
    Same,
    Segment,
    Step,
    T,
)
from wend._experimental.data_steps import History, Runs, UnsettledError, Whole


lake, service = Param("lake"), Segment("service", choices={"green", "yellow"})
MONTH = {"type": int, "choices": range(1, 13)}
file_year, file_month = Param("file_year", type=int), Param("file_month", **MONTH)
year, month = Param("year", type=int), Param("month", **MONTH)

RAW = (
    P(lake)
    / "raw"
    / service
    / T(t"{service}_tripdata_{file_year:04d}-{file_month:02d}.parquet")
)
TRIPS = (
    P(lake)
    / "trips"
    / T(t"service={service}")
    / T(t"year={year:04d}")
    / T(t"month={month:02d}")
    / T(t"from-{file_year:04d}-{file_month:02d}.parquet")
)
MONTHLY = P(lake) / "monthly" / service / T(t"{year:04d}-{month:02d}.parquet")

raw = RAW.requires(File, Exists, Readable)
trips = TRIPS.ensures(File, Exists)
parts = TRIPS.requires(File, Exists, Readable)
monthly = MONTHLY.ensures(File, Exists)
spent = RAW.ensures(Absent)

SOURCE, FOUND = ("service", "file_year", "file_month"), ("year", "month")
partition = Runs(Step(src=raw, out=trips), key=SOURCE, open=FOUND)
compact = Runs(
    Step(src=parts, out=monthly),
    key=("service", *FOUND),
    open=("file_year", "file_month"),
)
purge = Runs(Step(old=spent), key=SOURCE)


def split(run) -> None:
    """The body of a `partition` run."""
    at = pl.col("lpep_pickup_datetime").dt
    df = pl.read_parquet(run[raw].path).with_columns(_y=at.year(), _m=at.month())
    for (y, m), rows in df.group_by("_y", "_m", maintain_order=True):
        write(rows.drop("_y", "_m"), run.at(trips, year=int(y), month=int(m)).path)


def write(df: pl.DataFrame, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    df.write_parquet(dst)


def backfill(root: Path, sources: list[dict], history: History) -> dict:
    """Every step, for these raw files; the rows of each month found."""
    whole = [{"lake": root, **s} for s in sources]
    for source in whole:
        with partition.enter(source, history=history) as run:
            split(run)

    # What was found, from every run that may have found it.
    found = defaultdict(list)
    for o in history.gather(partition, trips, of=whole):
        b = o.bindings
        found[b["service"], b["year"], b["month"]].append(o)

    rows = {}
    for (s, y, m), files in sorted(found.items()):
        env = {"lake": root, "service": s, "year": y, "month": m}
        with compact.enter(env, history=history) as run:
            read = [
                run.at(parts, {k: o.bindings[k] for k in ("file_year", "file_month")})
                for o in files
            ]
            df = pl.concat(
                [pl.read_parquet(e.path) for e in read], how="vertical_relaxed"
            )
            write(df, run[monthly].path)
        rows[s, y, m] = len(df)

    for source in whole:
        delete(root, source, history)
    return rows


def delete(root: Path, source: dict, history: History) -> None:
    """Delete one raw file, if every month it fed is compacted, of all its files
    as they are now. `gather` refuses anything less."""
    fed = history.gather(partition, trips, of=[source])
    months = [{"lake": root, "service": source["service"]} | keys(o) for o in fed]
    # A file with no trip in it fed no month.
    compacted = history.gather(compact, monthly, of=months) if months else None
    drop(source, fed, compacted, history)


def drop(source: dict, fed: Whole, compacted: Whole | None, history: History) -> None:
    """A `purge` run. It is given two `Whole`s, which only `gather` makes: what this
    file fed, and the months compacted. Both are held against the history again
    once the run is entered, so that a file fetched anew since is not deleted."""
    into = {tuple(keys(o).values()) for o in compacted or ()}
    if {tuple(keys(o).values()) for o in fed} != into:
        raise UnsettledError(f"not every month that {source} fed is compacted")
    with purge.enter(source, history=history) as run:
        for r in (*fed.receipts, *(compacted.receipts if compacted else ())):
            if [d for d in history.since(r).doubts if d.by is not run]:
                raise UnsettledError(f"{r.run!r} no longer stands")
        run[spent].path.unlink()


def keys(o) -> dict:
    return {n: o.bindings[n] for n in FOUND}


def made_up(root: Path) -> list[dict]:
    """Four raw files. February's and March's hold trips of the month before,
    January's of December, which has no raw file, and April's is empty."""
    months = {1: (12, 1, 1), 2: (1, 2), 3: (2, 3, 3), 4: ()}
    for m, held in months.items():
        at = [datetime(2023 if x == 12 else 2024, x, 5) for x in held]
        df = pl.DataFrame(
            {"lpep_pickup_datetime": at}, {"lpep_pickup_datetime": pl.Datetime}
        )
        write(df, RAW.resolve(lake=root, service="green", file_year=2024, file_month=m))
    return [{"service": "green", "file_year": 2024, "file_month": m} for m in months]


def plan() -> None:
    """What holds of every run there could be, before any starts."""
    within = {"partition": partition, "compact": compact, "purge": purge}
    for name, runs in within.items():
        assert runs.crossings().apart
        print(f"any two runs of {name}: apart")
    for a, b, over in (
        ("partition", "compact", (Same("service"),)),
        ("partition", "purge", (Same(*SOURCE),)),
        ("compact", "purge", ()),
    ):
        links = within[a].crossings(within[b], *over).links
        print(f"{a}, {b}: {', '.join(map(str, links)) or 'apart'}")
    for name, runs in within.items():
        again = runs.retry()
        print(
            f"{name} again after it stopped: {', '.join(map(str, again.links)) or 'safe'}"
        )


def main(real: Path | None) -> None:
    plan()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        if real is None:
            sources = made_up(root)
        else:
            sources = []
            for f in sorted(real.glob("green_tripdata_*.parquet")):
                b = RAW.match(root / "raw" / "green" / f.name)
                source = {k: b[k] for k in SOURCE}
                dst = RAW.resolve(lake=root, **source)
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(f, dst)
                sources.append(source)
        history = History()
        for (s, y, m), n in backfill(root, sources, history).items():
            print(f"{s} {y}-{m:02d}: {n:,} trips")
        print("raw files left:", len(list(RAW.glob(lake=root))))


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else None)

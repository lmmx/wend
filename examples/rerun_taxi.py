"""Run a split again, and keep what it no longer makes from being counted.

New York publishes a file of taxi trips each month. A few trips in each were picked up in
another month, so a split by pickup month finds out from the rows which files to write.
Here February's file is published twice. The first version has a trip picked up in
January, and the corrected one has not.

`released` does all that wend 0.6.1 can to check the second run. `recorded` does the same
job with `wend.history`. To run the first on the release:

    uv run --no-project --with wend==0.6.1 python examples/rerun_taxi.py released
"""

import sys
import tempfile
from collections import defaultdict
from pathlib import Path

from wend import (
    Absent,
    Differ,
    Dir,
    Exists,
    File,
    P,
    Param,
    Readable,
    Same,
    Step,
    T,
    relate_runs,
)
from wend.lineage import Ledger
from wend.schema import Tree


JANUARY = ["2024-01-05", "2024-01-20", "2024-01-31"]
FEBRUARY = ["2024-01-31", "2024-02-03", "2024-02-14"]  # one trip is January's
CORRECTED = ["2024-02-03", "2024-02-14"]

published, month = Param("published", type=int), Param("month", type=int)


class Lake(Tree):
    raw = File(P("raw") / T(t"{published:02d}.csv"), many=True, optional=True)
    month_dir = Dir(P("trips") / T(t"month={month:02d}"), many=True)
    part = File(month_dir / T(t"from-{published:02d}.csv"), many=True)
    monthly = File(P("monthly") / T(t"{month:02d}.csv"), many=True, optional=True)


lake = Lake(Param("lake"))
raw, made = lake.raw.requires(File, Exists, Readable), lake.part.ensures(File, Exists)
split = Step(src=raw, out=made)


def write(path: Path, days: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(days) + "\n")


def by_month(path: Path) -> dict[int, list[str]]:
    months = defaultdict(list)
    for day in path.read_text().split():
        months[int(day[5:7])].append(day)
    return months


def trips(paths) -> list[str]:
    return [day for path in paths for day in path.read_text().split()]


def publish(root: Path, n: int, days: list[str]) -> None:
    write(Path(lake.raw.render(lake=root, published=n)), days)


# -- with wend 0.6.1 -----------------------------------------------------------


def released(root: Path) -> None:
    ledger = Ledger(root.parent / "ledger.jsonl")

    def run(n: int) -> None:
        src = raw.check(lake=root, published=n)
        for m, days in by_month(src).items():
            write(made.resolve(lake=root, published=n, month=m), days)
            ledger.record(made.confirm(lake=root, published=n, month=m), [src])

    publish(root, 1, JANUARY), publish(root, 2, FEBRUARY)
    run(1), run(2)
    publish(root, 2, CORRECTED)
    run(2)

    # No two runs write one path; every file made is there; every name is a good one.
    apart = relate_runs(made, made, Same("lake"), Differ("published"))
    print("  two runs may write one path:", apart.same)
    print("  problems in the tree:", len(Lake(root).validate().problems))

    parts = [Path(m.path) for m in lake.part.glob(lake=root, month=1)]
    print("  January's trips:", len(trips(parts)), "(there are 3)")

    # The ledger has the digest of what each part was made from, so it can tell, if it is
    # asked about each part, and as long as February's file has not been deleted.
    late = root / "trips/month=01/from-02.csv"
    print("  the ledger, of the leftover:", len(ledger.stale(late)), "input changed")
    for m in lake.raw.glob(lake=root):
        Path(m.path).unlink()
    print(
        "  the same with the raw files deleted:", [len(ledger.stale(p)) for p in parts]
    )


# -- with wend.history ---------------------------------------------------------


def recorded(root: Path) -> None:
    from wend import PathExistsError
    from wend.history import History, Runs, UnsettledError

    read = lake.part.requires(File, Exists, Readable)
    joined, spent = lake.monthly.ensures(File, Exists), lake.raw.ensures(Absent)
    splits = Runs(split, key=["published"], open=["month"])
    joins = Runs(Step(src=read, out=joined), key=["month"], open=["published"])
    purges = Runs(Step(old=spent), key=["published"])
    sources = [{"lake": root, "published": n} for n in (1, 2)]

    def run(n: int, history: History, *, clean: bool = False) -> None:
        with splits.enter(lake=root, published=n, history=history) as run:
            for m, days in by_month(run[raw].path).items():
                write(run.at(made, month=m).path, days)
            if clean:
                for path in run.unlisted(made):
                    print("  deleted:", path.relative_to(root))
                    path.unlink()

    log = root.parent / "history.jsonl"
    publish(root, 1, JANUARY), publish(root, 2, FEBRUARY)
    with History.open(log, splits, joins, purges) as history:
        run(1, history), run(2, history)
        publish(root, 2, CORRECTED)
        try:
            run(2, history)
        except PathExistsError as e:
            print("  the second run:", str(e).replace(f"{root}/", ""))
        # What it says stays so until a run succeeds: nothing can be joined.
        try:
            history.gather(splits, made, of=sources)
        except UnsettledError as e:
            print("  the parts:", e)

    # Another process, the next day. The failed run is in the file.
    with History.open(log, splits, joins, purges) as history:
        run(2, history, clean=True)
        parts = history.gather(splits, made, of=sources)
        months = sorted({o.bindings["month"] for o in parts})
        for m in months:
            with joins.enter(
                lake=root, month=m, history=history, resting_on=[parts]
            ) as join:
                mine = [o for o in parts if o.bindings["month"] == m]
                read_ = [join.at(read, published=o.bindings["published"]) for o in mine]
                write(join[joined].path, trips(x.path for x in read_))
        whole = [{"lake": root, "month": m} for m in months]
        monthly = history.gather(joins, joined, of=whole)
        for source in sources:
            with purges.enter(source, history=history, resting_on=[monthly]) as purge:
                purge[spent].path.unlink()
        print("  January's trips:", len(trips([root / "monthly/01.csv"])))
        print("  raw files left:", len(list((root / "raw").iterdir())))


if __name__ == "__main__":
    for job in (released, recorded):
        if job.__name__ in sys.argv or not {"released", "recorded"} & {*sys.argv}:
            with tempfile.TemporaryDirectory() as d:
                print(f"{job.__name__}:")
                job(Path(d) / "lake")

"""The layout of the lake, declared once. Everything else is derived from it."""

from wend import (
    Absent,
    Dir,
    Exists,
    File,
    Listable,
    P,
    Param,
    Readable,
    Segment,
    Step,
    T,
)
from wend.effects import EffectGraph
from wend.schema import Tree


service = Segment("service", choices={"green", "yellow"})
# The month TLC published a file for, and the month a trip was picked up in.
# They are different parameters because they are different facts: see README.md.
MONTH = {"type": int, "choices": range(1, 13)}
file_year, file_month = Param("file_year", type=int), Param("file_month", **MONTH)
year, month = Param("year", type=int), Param("month", **MONTH)


class Lake(Tree):
    raw = File(
        P("raw")
        / service
        / T(t"{service}_tripdata_{file_year:04d}-{file_month:02d}.parquet"),
        many=True,
        optional=True,
    )
    month_dir = Dir(
        P("trips")
        / T(t"service={service}")
        / T(t"year={year:04d}")
        / T(t"month={month:02d}"),
        many=True,
    )
    trips = File(
        month_dir / T(t"from-{file_year:04d}-{file_month:02d}.parquet"), many=True
    )
    monthly = File(
        P("monthly") / service / T(t"{year:04d}-{month:02d}.parquet"), many=True
    )


lake = Lake(Param("lake"))  # symbolic: no root chosen yet

# What each step declares it does. `partition` splits one raw file by pickup
# month, so its year and month stay unbound: only the data decides them.
partition = Step(
    src=lake.raw.requires(File, Exists, Readable), out=lake.trips.ensures(File, Exists)
)
compact = Step(
    src=lake.month_dir.requires(Listable), out=lake.monthly.ensures(File, Exists)
)
purge = Step(old=lake.raw.ensures(Absent))

# The tempting alternative: one fixed file name per month directory.
partition_naive = Step(
    src=partition.paths["src"],
    out=(lake.month_dir / "part-0.parquet").ensures(File, Exists),
)


def plan(root, services, months, *, partition=partition) -> EffectGraph:
    """Every run of the backfill, related before any of them starts."""
    runs = {}
    for s in services:
        for y, m in months:
            at = f"{s} {y}-{m:02d}"
            source = dict(lake=root, service=s, file_year=y, file_month=m)
            runs[f"compact {at}"] = compact.bind(lake=root, service=s, year=y, month=m)
            runs[f"purge {at}"] = purge.bind(**source)
            runs[f"partition {at}"] = partition.bind(**source)
    # shared=False: an unbound year in one run is not the year of another.
    return EffectGraph(runs, shared=False, existing=[root])

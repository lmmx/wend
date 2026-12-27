"""Published wend 0.6.1 taxi lake (plus non-breaking UX fixes).

One Tree declares every layout; EffectGraph orders runs before any starts.
Notice gap #1 remains: `partition` still checks its input and confirms each
output by hand because `Step` alone cannot enter open outputs.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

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

from .fixtures import concat_parquet, row_count, split_by_pickup, write_parquet


service = Segment("service", choices={"green", "yellow"})
MONTH: dict[str, Any] = {"type": int, "choices": range(1, 13)}
file_year, file_month = Param("file_year", type=int), Param("file_month", **MONTH)
year, month = Param("year", type=int), Param("month", **MONTH)


class Lake(Tree):
    raw = File(
        P("raw") / service / T(t"{service}_tripdata_{file_year:04d}-{file_month:02d}.parquet"),
        many=True,
        optional=True,
    )
    month_dir = Dir(
        P("trips") / T(t"service={service}") / T(t"year={year:04d}") / T(t"month={month:02d}"),
        many=True,
    )
    trips = File(month_dir / T(t"from-{file_year:04d}-{file_month:02d}.parquet"), many=True)
    monthly = File(P("monthly") / service / T(t"{year:04d}-{month:02d}.parquet"), many=True)


lake = Lake(Param("lake"))

partition = Step(
    src=lake.raw.requires(File, Exists, Readable),
    out=lake.trips.ensures(File, Exists),
)
partition_naive = Step(
    src=partition.paths["src"],
    out=(lake.month_dir / "part-0.parquet").ensures(File, Exists),
)
compact = Step(
    src=lake.month_dir.requires(Listable),
    out=lake.monthly.ensures(File, Exists),
)
purge = Step(old=lake.raw.ensures(Absent))


def plan(
    root: Path,
    services: tuple[str, ...],
    months: tuple[tuple[int, int], ...],
    *,
    partition_step: Step = partition,
) -> EffectGraph:
    runs: dict[str, Step] = {}
    for s in services:
        for y, m in months:
            at = f"{s} {y}-{m:02d}"
            source = {"lake": root, "service": s, "file_year": y, "file_month": m}
            runs[f"partition {at}"] = partition_step.bind(**source)
            runs[f"compact {at}"] = compact.bind(lake=root, service=s, year=y, month=m)
            runs[f"purge {at}"] = purge.bind(**source)
    return EffectGraph(runs, shared=False, existing=[root])


def run_pipeline(
    root: Path,
    services: tuple[str, ...],
    months: tuple[tuple[int, int], ...],
    *,
    partition_step: Step = partition,
) -> dict[tuple[str, int, int], int]:
    """Execute planned stages; partition checks/confirms open outputs by hand."""
    graph = plan(root, services, months, partition_step=partition_step)
    found_months: set[tuple[str, int, int]] = set()
    for s in services:
        for fy, fm in months:
            p = graph.steps[f"partition {s} {fy}-{fm:02d}"].paths
            src = p["src"].check()
            for (y, m), rows in split_by_pickup(src, s):
                dst = p["out"].resolve(year=y, month=m)
                write_parquet(rows, dst)
                p["out"].confirm(year=y, month=m)
                found_months.add((s, y, m))
    out: dict[tuple[str, int, int], int] = {}
    for s, y, m in sorted(found_months):
        bound = compact.bind(lake=root, service=s, year=y, month=m)
        with bound() as p:
            parts = (P(p["src"]) / T(t"{Param('part')}.parquet")).glob()
            write_parquet(concat_parquet([x.path for x in parts]), p["out"])
        out[(s, y, m)] = row_count(bound.paths["out"].render())
    for s in services:
        for fy, fm in months:
            with graph.steps[f"purge {s} {fy}-{fm:02d}"]() as p:
                p["old"].unlink()
    return out


def move_pairs(root: Path, new_root: Path) -> list[tuple[Path, Path]]:
    """Uses Tree.lenses(new_root) instead of getattr + rebase."""
    lenses = Lake(root).lenses(new_root, entries=("trips", "monthly"))
    pairs: list[tuple[Path, Path]] = []
    for name in ("trips", "monthly"):
        old = getattr(Lake(root), name)
        pairs.extend(lenses[name].map(m.path for m in old.glob()))
    return pairs

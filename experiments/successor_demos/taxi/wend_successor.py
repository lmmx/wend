"""Successor wend API taxi lake: open outputs, receipts, gather, resting_on.

Uses `wend._experimental.successor` on top of the exact same `Lake` schema
from `wend_061.py`. No manual `check()`/`confirm()` calls, and no manual
`d.by is not run` standing loop when entering `purge`.
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import Any

from wend import Absent, Exists, File, Readable, Same, Step
from wend._experimental.successor import Crossings, History, Runs, Whole

from .fixtures import concat_parquet, row_count, split_by_pickup, write_parquet
from .wend_061 import Lake, lake


raw = lake.raw.requires(File, Exists, Readable)
trips = lake.trips.ensures(File, Exists)
parts = lake.trips.requires(File, Exists, Readable)
monthly = lake.monthly.ensures(File, Exists)
spent = lake.raw.ensures(Absent)

SOURCE = ("service", "file_year", "file_month")
FOUND = ("year", "month")

partition = Runs(Step(src=raw, out=trips), key=SOURCE, open=FOUND)
compact = Runs(Step(src=parts, out=monthly), key=("service", *FOUND), open=("file_year", "file_month"))
purge = Runs(Step(old=spent), key=SOURCE)


def static_check() -> dict[str, Crossings]:
    """Static checks across all possible inputs, before any file is read."""
    return {
        "partition_self": partition.crossings(),
        "compact_self": compact.crossings(),
        "purge_self": purge.crossings(),
        "partition_compact": partition.crossings(compact, Same("service")),
        "partition_purge": partition.crossings(purge, Same(*SOURCE)),
        "compact_purge": compact.crossings(purge),
        "partition_retry": partition.retry(),
        "compact_retry": compact.retry(),
        "purge_retry": purge.retry(),
    }


def run_pipeline(
    root: Path,
    services: tuple[str, ...],
    months: tuple[tuple[int, int], ...],
) -> tuple[dict[tuple[str, int, int], int], History]:
    """Partition -> gather -> compact -> purge (with atomic resting_on)."""
    history = History()
    whole_sources: list[dict[str, Any]] = [
        {"lake": root, "service": s, "file_year": fy, "file_month": fm}
        for s in services
        for fy, fm in months
    ]
    for source in whole_sources:
        with partition.enter(source, history=history) as run:
            for (y, m), rows in split_by_pickup(run[raw].path, str(source["service"])):
                write_parquet(rows, run.at(trips, year=y, month=m).path)

    found: dict[tuple[str, int, int], list[Any]] = defaultdict(list)
    for o in history.gather(partition, trips, of=whole_sources):
        b = o.bindings
        found[(b["service"], b["year"], b["month"])].append(o)

    out: dict[tuple[str, int, int], int] = {}
    for (s, y, m), files in sorted(found.items()):
        env = {"lake": root, "service": s, "year": y, "month": m}
        with compact.enter(env, history=history) as run:
            read = [
                run.at(parts, {k: o.bindings[k] for k in ("file_year", "file_month")})
                for o in files
            ]
            write_parquet(concat_parquet([e.path for e in read]), run[monthly].path)
        out[(s, y, m)] = row_count(Lake(root).monthly.resolve(service=s, year=y, month=m))

    for source in whole_sources:
        fed: Whole[Any] = history.gather(partition, trips, of=[source])
        month_keys = [
            {"lake": root, "service": source["service"], "year": o.bindings["year"], "month": o.bindings["month"]}
            for o in fed
        ]
        compacted = history.gather(compact, monthly, of=month_keys) if month_keys else None
        deps = (fed, compacted) if compacted is not None else (fed,)
        with purge.enter(source, history=history, resting_on=deps) as run:
            run[spent].path.unlink()

    return out, history

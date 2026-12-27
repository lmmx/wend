"""Honest pathlib + regex + glob baseline for the synthetic taxi lake.

Written to be correct (re-format round-trip catches bad padding, month 13,
unknown services), not to lose. Each layout is spelled in 3 places:
f-string format method, glob pattern, and regex.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

from .fixtures import concat_parquet, row_count, split_by_pickup, write_parquet


SERVICES = ("green", "yellow")


class Raw(NamedTuple):
    service: str
    file_year: int
    file_month: int

    def path(self, root: Path) -> Path:
        s, y, m = self
        return root / "raw" / s / f"{s}_tripdata_{y:04d}-{m:02d}.parquet"


class Trips(NamedTuple):
    service: str
    year: int
    month: int
    file_year: int
    file_month: int

    def path(self, root: Path) -> Path:
        s, y, m, fy, fm = self
        return month_dir(root, s, y, m) / f"from-{fy:04d}-{fm:02d}.parquet"


class Monthly(NamedTuple):
    service: str
    year: int
    month: int

    def path(self, root: Path) -> Path:
        s, y, m = self
        return root / "monthly" / s / f"{y:04d}-{m:02d}.parquet"


def month_dir(root: Path, s: str, y: int, m: int) -> Path:
    return root / "trips" / f"service={s}" / f"year={y:04d}" / f"month={m:02d}"


LAYOUTS = {
    Raw: ("raw/*/*.parquet", re.compile(r"raw/(\w+)/\w+_tripdata_(\d{4,})-(\d\d)\.parquet")),
    Trips: (
        "trips/*/*/*/*.parquet",
        re.compile(r"trips/service=(\w+)/year=(\d{4,})/month=(\d\d)/from-(\d{4,})-(\d\d)\.parquet"),
    ),
    Monthly: ("monthly/*/*.parquet", re.compile(r"monthly/(\w+)/(\d{4,})-(\d\d)\.parquet")),
}


def parse(kind: type[NamedTuple], path: Path, root: Path) -> NamedTuple | None:
    m = LAYOUTS[kind][1].fullmatch(path.relative_to(root).as_posix())
    if m is None:
        return None
    key = kind(m[1], *map(int, m.groups()[1:]))  # type: ignore[call-arg]
    months = [v for f, v in key._asdict().items() if f.endswith("month")]
    ok = key.service in SERVICES and all(1 <= v <= 12 for v in months)  # type: ignore[attr-defined]
    return key if ok and key.path(root) == path else None  # type: ignore[attr-defined]


def find(kind: type[NamedTuple], root: Path) -> Iterator[NamedTuple]:
    for path in sorted(root.glob(LAYOUTS[kind][0])):
        if path.is_file() and (key := parse(kind, path, root)) is not None:
            yield key


def rebased(root: Path, new: Path) -> Iterator[tuple[Path, Path]]:
    for kind in (Trips, Monthly):
        for key in find(kind, root):
            yield key.path(root), key.path(new)  # type: ignore[attr-defined]


def run_pipeline(
    root: Path,
    services: tuple[str, ...],
    months: tuple[tuple[int, int], ...],
    *,
    fixed_name: bool = False,
) -> dict[tuple[str, int, int], int]:
    """Run partition -> compact -> purge by hand."""
    month_inputs: dict[tuple[str, int, int], list[Path]] = defaultdict(list)
    for s in services:
        for fy, fm in months:
            src = Raw(s, fy, fm).path(root)
            for (y, m), rows in split_by_pickup(src, s):
                dst = (
                    month_dir(root, s, y, m) / "part-0.parquet"
                    if fixed_name
                    else Trips(s, y, m, fy, fm).path(root)
                )
                write_parquet(rows, dst)
                month_inputs[(s, y, m)].append(dst)
    out: dict[tuple[str, int, int], int] = {}
    for (s, y, m), parts in sorted(month_inputs.items()):
        # De-duplicate when fixed_name overwrote the same path.
        unique_parts = sorted(set(parts))
        dst = Monthly(s, y, m).path(root)
        write_parquet(concat_parquet(unique_parts), dst)
        out[(s, y, m)] = row_count(dst)
    for s in services:
        for fy, fm in months:
            Raw(s, fy, fm).path(root).unlink()
    return out


def validate(root: Path) -> tuple[list[Path], list[Path]]:
    files = [p for p in root.rglob("*") if p.is_file()]
    extra = [p for p in files if not any(parse(k, p, root) for k in LAYOUTS)]
    held = {k.path(root).parent for k in find(Trips, root)}  # type: ignore[attr-defined]
    dirs = [p for p in root.glob("trips/*/*/*") if p.is_dir()]
    return sorted(extra), sorted(d for d in dirs if d not in held)


def collisions(writes: dict[str, list[Path]]) -> dict[Path, list[str]]:
    by_path: dict[Path, list[str]] = defaultdict(list)
    for run, paths in writes.items():
        for p in paths:
            by_path[p].append(run)
    return {p: runs for p, runs in by_path.items() if len(runs) > 1}

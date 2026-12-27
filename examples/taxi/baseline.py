"""The same layout with pathlib, f-strings and regexes, as carefully as wend does it.

Each layout is a format function and a regex, kept in step by hand; parsing
checks itself by formatting again, which is what catches month=1 or 2024-13.
"""

import re
from collections import defaultdict
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple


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
    Raw: (
        "raw/*/*.parquet",
        re.compile(r"raw/(\w+)/\w+_tripdata_(\d{4,})-(\d\d)\.parquet"),
    ),
    Trips: (
        "trips/*/*/*/*.parquet",
        re.compile(
            r"trips/service=(\w+)/year=(\d{4,})/month=(\d\d)/from-(\d{4,})-(\d\d)\.parquet"
        ),
    ),
    Monthly: (
        "monthly/*/*.parquet",
        re.compile(r"monthly/(\w+)/(\d{4,})-(\d\d)\.parquet"),
    ),
}


def parse(kind, path: Path, root: Path):
    """The typed key `path` was made from, or None."""
    m = LAYOUTS[kind][1].fullmatch(path.relative_to(root).as_posix())
    if m is None:
        return None
    key = kind(m[1], *map(int, m.groups()[1:]))
    months = [v for f, v in key._asdict().items() if f.endswith("month")]
    ok = key.service in SERVICES and all(1 <= v <= 12 for v in months)
    return key if ok and key.path(root) == path else None


def find(kind, root: Path) -> Iterator[tuple]:
    for path in sorted(root.glob(LAYOUTS[kind][0])):
        if path.is_file() and (key := parse(kind, path, root)) is not None:
            yield key


def rebased(root: Path, new: Path) -> Iterator[tuple[Path, Path]]:
    for kind in LAYOUTS:
        for key in find(kind, root):
            yield key.path(root), key.path(new)


def validate(root: Path) -> tuple[list[Path], list[Path]]:
    """(files no layout describes, month directories holding no trips)."""
    files = [p for p in root.rglob("*") if p.is_file()]
    extra = [p for p in files if not any(parse(k, p, root) for k in LAYOUTS)]
    held = {k.path(root).parent for k in find(Trips, root)}
    dirs = [p for p in root.glob("trips/*/*/*") if p.is_dir()]
    return sorted(extra), sorted(d for d in dirs if d not in held)


def collisions(writes: dict[str, list[Path]]) -> dict[Path, list[str]]:
    """Paths more than one run writes. The caller must know every path each
    run will write, which here means reading every raw file first."""
    by_path = defaultdict(list)
    for run, paths in writes.items():
        for p in paths:
            by_path[p].append(run)
    return {p: runs for p, runs in by_path.items() if len(runs) > 1}

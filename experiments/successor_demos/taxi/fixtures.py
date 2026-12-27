"""Deterministic offline TLC-shaped Parquet fixtures for the taxi demo.

All data is synthetic (zero network access). The cross-month pickup spillover
mirrors the real TLC hazard reported in examples/taxi/EVIDENCE.md:
- 2024-01 file holds 2023-12 (orphan month) and 2024-01 (56,549 trips)
- 2024-02 file holds 2024-01 (6 spillover trips!) and 2024-02 (120 trips)
- 2024-03 file holds 2024-02 (7 spillover trips) and 2024-03 (140 trips)
- 2024-04 file is empty (0 trips)

When a naive writer uses one fixed filename per month directory
(``part-0.parquet``), February's 6 January-pickup rows overwrite January's
56,549 rows silently, leaving 2024-01 with 6 rows instead of 56,555.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import polars as pl


MONTHS: tuple[tuple[int, int], ...] = (
    (2024, 1),
    (2024, 2),
    (2024, 3),
    (2024, 4),
)

PICKUP_COL: dict[str, str] = {
    "green": "lpep_pickup_datetime",
    "yellow": "tpep_pickup_datetime",
}

# (file_year, file_month) -> list of (pickup_year, pickup_month, row_count)
SPEC: dict[tuple[int, int], tuple[tuple[int, int, int], ...]] = {
    (2024, 1): ((2023, 12, 12), (2024, 1, 56_549)),
    (2024, 2): ((2024, 1, 6), (2024, 2, 120)),
    (2024, 3): ((2024, 2, 7), (2024, 3, 140)),
    (2024, 4): (),
}

EXPECTED_MONTHLY: dict[tuple[str, int, int], int] = {
    ("green", 2023, 12): 12,
    ("green", 2024, 1): 56_555,
    ("green", 2024, 2): 127,
    ("green", 2024, 3): 140,
}


def make_raw_frame(service: str, fy: int, fm: int) -> pl.DataFrame:
    """Build a deterministic synthetic raw TLC-shaped DataFrame."""
    col = PICKUP_COL[service]
    stamps: list[datetime] = []
    fares: list[float] = []
    for py, pm, count in SPEC[(fy, fm)]:
        base = datetime(py, pm, 5, 8, 0, 0)
        for i in range(count):
            stamps.append(base + timedelta(seconds=i))
            fares.append(round(10.0 + (i % 25) * 0.5, 2))
    return pl.DataFrame(
        {col: stamps, "fare_amount": fares},
        schema={col: pl.Datetime("us"), "fare_amount": pl.Float64},
    )


def write_raw_tree(root: Path, services: tuple[str, ...] = ("green",)) -> list[dict[str, object]]:
    """Write synthetic raw parquet files under ``root/raw/{service}/``."""
    sources: list[dict[str, object]] = []
    for s in services:
        for fy, fm in MONTHS:
            dst = root / "raw" / s / f"{s}_tripdata_{fy:04d}-{fm:02d}.parquet"
            dst.parent.mkdir(parents=True, exist_ok=True)
            make_raw_frame(s, fy, fm).write_parquet(dst)
            sources.append({"service": s, "file_year": fy, "file_month": fm})
    return sources


def split_by_pickup(src: Path, service: str) -> list[tuple[tuple[int, int], pl.DataFrame]]:
    """Split one raw file into ((year, month), rows) ordered by pickup month."""
    col = PICKUP_COL[service]
    at = pl.col(col).dt
    df = pl.read_parquet(src).with_columns(_y=at.year(), _m=at.month())
    if df.is_empty():
        return []
    out: list[tuple[tuple[int, int], pl.DataFrame]] = []
    for (y, m), rows in df.group_by("_y", "_m", maintain_order=True):
        out.append(((int(y), int(m)), rows.drop("_y", "_m")))
    out.sort(key=lambda item: item[0])
    return out


def write_parquet(df: pl.DataFrame, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    df.write_parquet(dst)


def concat_parquet(paths: list[Path]) -> pl.DataFrame:
    return pl.concat([pl.read_parquet(p) for p in sorted(paths)], how="vertical_relaxed")


def row_count(path: Path) -> int:
    return int(pl.scan_parquet(path).select(pl.len()).collect().item())

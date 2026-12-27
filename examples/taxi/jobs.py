"""The data work itself: ordinary Polars, handed ordinary paths."""

from pathlib import Path

import polars as pl


PICKUP = {"green": "lpep_pickup_datetime", "yellow": "tpep_pickup_datetime"}


def split_by_pickup(src: Path, service: str):
    """Yield ((year, month), rows) for each pickup month in a raw file."""
    at = pl.col(PICKUP[service]).dt
    df = pl.read_parquet(src).with_columns(_y=at.year(), _m=at.month())
    for (y, m), rows in df.group_by("_y", "_m", maintain_order=True):
        yield (int(y), int(m)), rows.drop("_y", "_m")


def write(df: pl.DataFrame, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    df.write_parquet(dst)


def concat(paths) -> pl.DataFrame:
    return pl.concat(
        [pl.read_parquet(p) for p in sorted(paths)], how="vertical_relaxed"
    )


def rows(path: Path) -> int:
    return pl.scan_parquet(path).select(pl.len()).collect().item()

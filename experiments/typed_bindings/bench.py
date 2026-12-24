"""What `Records` costs beside the dynamic API, on one layout.

uv run python experiments/typed_bindings/bench.py
"""

from __future__ import annotations

import enum
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from timeit import repeat
from typing import Any, Literal, NamedTuple

from pydantic import BaseModel

from wend import P, Param, T
from wend._experimental.records import Records


class Split(enum.StrEnum):
    TRAIN = "train"
    VAL = "val"


@dataclass(frozen=True)
class Plain:
    root: str
    split: str
    idx: int


@dataclass(frozen=True)
class Typed:
    root: Path
    split: Literal["train", "val"]
    idx: int


@dataclass(frozen=True)
class Enumerated:
    root: Path
    split: Split
    idx: int


class Named(NamedTuple):
    root: Path
    split: Literal["train", "val"]
    idx: int


class Model(BaseModel):
    root: Path
    split: Literal["train", "val"]
    idx: int


def us(f: Callable[[], Any], n: int = 20_000) -> float:
    return min(repeat(f, number=n, repeat=5)) / n * 1e6


def main() -> None:
    root, split, idx = Param("root"), Param("split"), Param("idx")
    dynamic = P(root) / split / T(t"{idx:05d}.parquet")
    path = "/d/train/00007.parquet"
    env = {"root": "/d", "split": "train", "idx": 7}
    print(f"{'microseconds':26s} {'render':>7s} {'match':>7s} {'make once':>10s}")
    print(
        f"{'dynamic, a dict':26s} {us(lambda: dynamic.render(env)):7.1f}"
        f" {us(lambda: dynamic.match(path)):7.1f}"
    )
    for cls in (Plain, Typed, Enumerated, Named, Model):

        def make(cls: Any = cls) -> Any:
            return Records(
                cls, lambda s: P(s.root) / s.split / T(t"{s.idx:05d}.parquet")
            )

        r = make()
        m = r.match(path)
        kw = {n: getattr(m, n) for n in env}
        print(
            f"{cls.__name__ + ', by Records':26s}"
            f" {us(lambda r=r, kw=kw: r.render(**kw)):7.1f}"
            f" {us(lambda r=r: r.match(path)):7.1f} {us(make, 50):10.0f}"
        )


if __name__ == "__main__":
    main()

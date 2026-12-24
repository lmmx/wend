"""`wend._experimental.records` in use: what the checkers accept, reject,
and infer (an error is marked, as check.py reads it). tests/records_test.py runs the same uses."""

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, NamedTuple, assert_type

from wend import Exists, File, P, Param, PathExpr, Readable, Step, T
from wend._experimental.records import Records, check_fields


@dataclass(frozen=True)
class Shard:
    root: Path
    split: Literal["train", "val"]
    idx: int = 0


class Part(NamedTuple):
    root: str
    year: int


@dataclass
class Job:
    root: Path
    split: Literal["train", "val"]
    idx: int
    workers: int = 1


root, split, idx, year = Param("root"), Param("split"), Param("idx"), Param("year")
raw = (P(root) / split / T(t"{idx:05d}.parquet")).requires(File, Exists, Readable)
shards = Records(Shard, raw)
parts = Records(Part, P(root) / T(t"year={year}"))

Read = Literal["file", "exists", "read"]


def load(p: PathExpr[Read]) -> None: ...


def newest[B](found: Iterator[B]) -> B | None:
    return max(found, key=str, default=None)


def bindings() -> None:
    shards.render(root=Path("/d"), split="train", idx=7)
    shards.render(Path("/d"), "val")  # the constructor's order and defaults
    shards.render(root=Path("/d"), idx=7)  # E: split is missing
    shards.render(root=Path("/d"), split="train", indx=7)  # E: no such field
    shards.render(root=Path("/d"), split="trian", idx=7)  # E: not a member
    shards.render(root=Path("/d"), split="train", idx="7")  # E: not an int
    shards.render(root="/d", split="train")  # E: the field is a Path
    shards.path(Shard(Path("/d"), "train", 7))
    shards.path(Part("/d", 2024))  # E: another record
    parts.render(root="/d", year=2024)
    parts.render(root="/d", year="2024")  # E: not an int


def recovered() -> None:
    m = shards.match("/d/train/00007.parquet")
    assert_type(m, Shard | None)
    m.idx  # E: it may be None
    assert m is not None
    assert_type(m.idx, int)
    assert_type(m.root, Path)
    assert_type(m.split, Literal["train", "val"])
    m.indx  # E: no such field
    m.idx.upper()  # E: an int
    assert_type(newest(shards.glob(root=Path("/d"))), Shard | None)
    parts.path(m)  # E: a Shard is no Part
    shards.path(m)


def with_effects() -> None:
    # What the expression declares is still in its type.
    load(shards.expr)
    load(parts.expr)  # E: declares nothing
    shards.expr.checked(Shard(Path("/d"), "train", 7))


def steps() -> None:
    step = Step(src=raw, log=P(root) / "log" / T(t"{idx}.txt"))
    check_fields(Job, step)  # names and types, once, at run time
    step.check(Job(Path("/d"), "train", 7))
    step.check(Job(Path("/d"), "train"))  # E: idx is missing
    step.check(root=Path("/d"), indx=7)  # the dynamic form: not checked


def not_seen() -> None:
    # The checker cannot compare a class with an expression. These raise
    # RecordError when they are made, which for a module is at import.
    Records(Part, raw)
    Records(Shard, P(root) / split)
    # A subset of a constructor's parameters has no type.
    shards.glob(indx=7)

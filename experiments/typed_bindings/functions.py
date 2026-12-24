"""Alternative 5: the layout as a decorated function, with no class. Its
signature declares the parameters, and they are plain names in the template.

It is the shortest form, and it types bindings as well as a class does. What
is recovered has no attributes to type: a ParamSpec can only be passed on, to
a function of the same parameters (``into``)."""

from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal, assert_type

from wend import P, PathExpr, T


class Reading[**S]:
    def into[R](self, f: Callable[S, R]) -> R:
        raise NotImplementedError


class Layout[**S, E: PathExpr[Any, Any, Any]]:
    def __init__(self, f: Callable[S, E]) -> None: ...

    def render(self, *args: S.args, **kwargs: S.kwargs) -> str:
        raise NotImplementedError

    def match(self, path: str) -> Reading[S]:
        raise NotImplementedError


@Layout
def shard(root: Path, split: Literal["train", "val"], idx: int) -> PathExpr:
    return P(root) / split / T(t"{idx:05d}.parquet")


def copy(root: Path, split: Literal["train", "val"], idx: int) -> bytes:
    raise NotImplementedError


def misnamed(root: Path, split: Literal["train", "val"], n: int) -> bytes:
    raise NotImplementedError


def use() -> None:
    shard.render(root=Path("/d"), split="train", idx=7)
    shard.render(root=Path("/d"), split="trian", idx=7)  # E: not a member
    m = shard.match("/d/train/00007.parquet")
    assert_type(m.into(copy), bytes)
    m.into(misnamed)  # E: another signature
    m.idx  # E: a signature has no attributes

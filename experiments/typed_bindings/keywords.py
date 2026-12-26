"""Alternative 4: a TypedDict for the keywords. ``**kw: Unpack[X]`` needs a
concrete TypedDict (PEP 692), so no class generic over one can be written, and
a TypedDict's constructor is overloaded, which a ParamSpec does not capture."""

from collections.abc import Callable
from typing import Any, TypedDict, Unpack


class Shard(TypedDict):
    root: str
    idx: int


class ByTypedDict[X: Shard]:
    def render(self, **kw: Unpack[X]) -> str:  # E: X is a type variable
        raise NotImplementedError


class ByConstructor[**S, B]:
    def __init__(self, cls: Callable[S, B], expr: Any) -> None: ...

    def render(self, *args: S.args, **kwargs: S.kwargs) -> str:
        raise NotImplementedError


def use() -> None:
    shards = ByConstructor(Shard, None)  # E-pyright: the constructor is overloaded
    shards.render(root="/d", idx=7)  # E-pyright: and its first overload is taken
    # One function per layout is fine: it is the class that must be concrete.
    render_shard(root="/d", idx=7)
    render_shard(root="/d", idx="7")  # E: not an int


def render_shard(**kw: Unpack[Shard]) -> str:
    raise NotImplementedError

"""Alternative 3: one class whose attributes are both the parameters and the
fields, by a descriptor: ``Shard.idx`` is a Param, ``Shard(...).idx`` an int.

Both checkers type it, and a wrong name inside a t-string is an error. Next to
an ordinary class (records.py in wend._experimental) it saves writing
``idx = Param("idx")``, which the checker already guards by the variable's
name. It costs a base class and a private field syntax: dataclasses,
NamedTuples, attrs classes and Pydantic models could not be used, and
the class would be checked by a dataclass_transform rather than by what it is."""

from typing import Any, Literal, assert_type, dataclass_transform, overload

from wend import P, Param, T


class Slot[X]:
    @overload
    def __get__(self, obj: None, owner: Any) -> Param: ...
    @overload
    def __get__(self, obj: object, owner: Any) -> X: ...
    def __get__(self, obj: Any, owner: Any) -> Any:
        raise NotImplementedError

    def __set__(self, obj: object, value: X) -> None: ...


@dataclass_transform(kw_only_default=True)
class Fields:
    def __init__(self, **values: Any) -> None: ...


class Shard(Fields):
    root: Slot[str]
    split: Slot[Literal["train", "val"]]
    idx: Slot[int]


def use() -> None:
    P(Shard.root) / Shard.split / T(t"{Shard.idx:05d}.parquet")
    P(Shard.root) / T(t"{Shard.indx:05d}.parquet")  # E: no such field
    s = Shard(root="/d", split="val", idx=7)
    assert_type(s.idx, int)
    Shard(root="/d", idx=7)  # E: split is missing
    Shard(root="/d", split="trian", idx=7)  # E: not a member
    Shard(root="/d", split="val", idx="7")  # E: not an int

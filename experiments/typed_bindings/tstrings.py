"""What a checker knows of a t-string: that it is a Template. The names, the
types of the values, the conversions and the specs are gone from its type, so
nothing built from one can be typed by its parameters."""

from string.templatelib import Interpolation, Template
from typing import Any, assert_type

from wend import P, Param, T


root, idx = Param("root"), Param("idx", type=int)
shard = t"part_{idx:05d}.parquet"

# The whole type, in both checkers:
assert_type(shard, Template)
assert_type(shard.strings, tuple[str, ...])  # not the literal text
assert_type(shard.interpolations, tuple[Interpolation[Any], ...])  # not how many
assert_type(shard.interpolations[0].value, Any)  # not Param
assert_type(shard.interpolations[0].expression, str)  # not Literal["idx"]
assert_type(shard.interpolations[0].format_spec, str)  # not Literal["05d"]

# Each interpolated expression is itself checked, before it is forgotten:
t"part_{indx:05d}.parquet"  # noqa: F821  # E: a name that is not defined
t"part_{idx.nam}.parquet"  # E: an attribute that does not exist
t"part_{'a':05d}.parquet"  # and not the spec: format("a", "05d") raises

# So the dynamic API accepts every binding. All of these fail at run time,
# or render a path nobody meant:
e = P(root) / T(shard)


def dynamic() -> None:
    e.render(root="/d")  # MissingBindingError
    e.render(root="/d", indx=7)  # MissingBindingError
    e.render(root="/d", idx="7")  # InvalidBindingError
    m = e.match("/d/part_00007.parquet")
    assert_type(m, Any)
    m["indx"]  # KeyError

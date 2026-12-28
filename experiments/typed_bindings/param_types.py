"""Alternative 1: a generic Param, and ``m[idx]`` for ``m["idx"]``.

Types one value at a time and needs no class. It cannot say which parameters
an expression has, so a missing or unknown one is not an error, and
``type=int | None`` or a tuple has no type to give (``type[X]`` accepts a
class only; PEP 747's TypeForm would close that)."""

from collections.abc import Iterable
from typing import Any, assert_type, overload


class Param[X]:
    @overload
    def __new__(cls, name: str, *, type: type[X]) -> Param[X]: ...
    @overload
    def __new__(cls, name: str, *, choices: Iterable[X]) -> Param[X]: ...
    @overload
    def __new__(cls, name: str, *, type: Any = ...) -> Param[Any]: ...
    def __new__(cls, name: str, *, type: Any = None, choices: Any = None) -> Any:
        raise NotImplementedError

    def _x(self) -> X:
        raise NotImplementedError


class Match:
    def __getitem__[X](self, key: Param[X]) -> X:
        raise NotImplementedError


idx = Param("idx", type=int)
split = Param("split", choices=("train", "val"))
other = Param("other", type=float)
plain = Param("plain")
maybe = Param("maybe", type=int | None)


def use(m: Match) -> None:
    assert_type(m[idx], int)
    assert_type(m[plain], Any)  # `{plain:05d}` reads an int: the spec decides
    assert_type(m[maybe], Any)  # a union is no type[X]
    m[idx].upper()  # E: an int has no upper
    m[other]  # not an error, whatever the expression was: KeyError

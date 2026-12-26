"""Alternative 2: the parameters of an expression as a union in its type.

The encoding of ``PathExpr``'s ``C``: a union of ``Is[name, type]`` atoms that
``/`` adds to, and bindings that are contravariant in what they bind, so
"binds at least these" is subtyping. It types ``/`` chains with no class:
missing, unknown and wrongly typed bindings are errors, in any order, and
``m[idx]`` is typed and must be one of the parameters.

What it cannot do:

- a t-string adds nothing, so its parameters are listed again beside it, and
  the checker cannot compare the list with the template;
- ``parent`` or ``bind`` would have to take atoms *out* of a union, which no
  type operator does, so either the result is typed by too much or by nothing;
- one name declared with two types is a union of two atoms and not a conflict;
- keywords (``render(idx=7)``) cannot be typed: only ``idx(7)`` carries both;
- it takes a fourth parameter on PathExpr, through every signature that has
  three."""

from string.templatelib import Template
from typing import Any, Generic, LiteralString, Never, TypeVar, assert_type, overload


N = TypeVar("N", bound=LiteralString)
N1 = TypeVar("N1", bound=LiteralString)
N2 = TypeVar("N2", bound=LiteralString)
V = TypeVar("V")
V1 = TypeVar("V1")
V2 = TypeVar("V2")
V_co = TypeVar("V_co", covariant=True)
A = TypeVar("A")
A_co = TypeVar("A_co", covariant=True)
A_contra = TypeVar("A_contra", contravariant=True)
R = TypeVar("R")


class Is(Generic[N, V]):  # noqa: UP046
    """The parameter called N holds a V."""

    name: N
    value: V


class Key(Generic[A_co, V_co]):  # noqa: UP046
    def _key(self) -> tuple[A_co, V_co]:
        raise NotImplementedError


class Slot(Key[Is[N, V], V]):
    def __init__(self, name: N, type: type[V]) -> None: ...

    def __call__(self, value: V) -> Given[Is[N, V]]:
        raise NotImplementedError


class Given(Generic[A_contra]):  # noqa: UP046
    def _given(self, a: A_contra) -> None: ...

    def __and__(self, other: Given[A]) -> Given[A_contra | A]:
        raise NotImplementedError


class Reading(Generic[R]):  # noqa: UP046
    row: R

    def __getitem__(self, key: Key[R, V]) -> V:
        raise NotImplementedError


class Row(Generic[R]):  # noqa: UP046
    row: R

    def __truediv__(self, other: Slot[N, V]) -> Row[R | Is[N, V]]:
        raise NotImplementedError

    @overload
    def t(self, t: Template, a: Slot[N1, V1], /) -> Row[R | Is[N1, V1]]: ...
    @overload
    def t(
        self, t: Template, a: Slot[N1, V1], b: Slot[N2, V2], /
    ) -> Row[R | Is[N1, V1] | Is[N2, V2]]: ...
    def t(self, t: Template, *a: Any) -> Any:
        raise NotImplementedError

    def render(self, given: Given[R], /) -> str:
        raise NotImplementedError

    def match(self, path: str) -> Reading[R]:
        raise NotImplementedError

    @property
    def parent(self) -> Row[Any]:
        raise NotImplementedError


def start() -> Row[Never]:
    raise NotImplementedError


root, split = Slot("root", str), Slot("split", str)
idx, other = Slot("idx", int), Slot("other", int)


def use() -> None:
    e = start() / root / split / idx
    e.render(root("/d") & split("train") & idx(7))
    e.render(idx(7) & split("train") & root("/d"))
    e.render(root("/d") & split("train"))  # E: idx is missing
    e.render(root("/d") & split("train") & other(7))  # E: idx is missing
    idx("7")  # E: not an int
    m = e.match("/d/train/7")
    assert_type(m[idx], int)
    assert_type(m[root], str)
    m[other]  # E: not a parameter of e

    # The list beside the template is believed: it names other, not idx.
    lied = (start() / root).t(t"{idx:05d}.parquet", other)
    lied.render(root("/d") & other(7))  # accepted; the path needs idx
    lied.match("/d/00007.parquet")[idx]  # E: refused, though it is there

    # After `parent` the row is unknown, and everything is accepted.
    e.parent.render(other(7))

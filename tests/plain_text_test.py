"""Rendering returns a plain ``str``, whatever subclass was bound (SEMANTICS §6).

A ``(str, Enum)`` member equals the text it holds but prints as ``SM.A``, so a
path that returned the member itself would be written out wrongly.
"""

from __future__ import annotations

import enum
from pathlib import Path

import pytest

from wend import Kind, P, Param, SubPath, T, compile_many


class SM(str, enum.Enum):  # noqa: UP042 - StrEnum prints its text
    A = "a"
    DEEP = "data/a"


class SE(enum.StrEnum):
    A = "a"
    DEEP = "data/a"


class Loud(str):
    """Prints, formats and joins as something other than the text it holds."""

    __slots__ = ()

    def __str__(self) -> str:
        return "LOUD"

    __repr__ = __str__

    def __format__(self, spec: str) -> str:
        return "LOUD"

    def __radd__(self, other: str) -> str:
        return other + "LOUD"


class Formats:
    """Formats as a `str` subclass."""

    def __format__(self, spec: str) -> str:
        return Loud("a")


class Fspath:
    def __fspath__(self) -> str:
        return Loud("data/a")


def routes(e, v):
    """Every way of rendering ``e`` with ``c`` bound to ``v``."""
    c = e.compile()
    yield e.render(c=v)
    yield e.render({"c": v})
    yield c.render(c=v)
    yield c.render({"c": v})
    yield from c.many([{"c": v}])
    yield from c.columns(c=[v])
    yield from compile_many([e]).render(c=v)
    yield from compile_many({"x": e, "y": e}).render(c=v).values()
    yield from compile_many([e, e]).many([{"c": v}])[0]
    yield e.bind(c=v).render()
    yield e.resolve(c=v).as_posix()
    yield c(c=v).as_posix()
    yield e.resolve(c=v, cls=str)


ONE = [
    lambda **k: P(".") / Param("c", Kind.SEGMENT, **k),
    lambda **k: P(".") / T(t"{Param('c', **k)}"),
    lambda **k: P(".") / Param("c", Kind.SUBPATH, **k),
    lambda **k: P(Param("c", **k)),
    lambda **k: P("x") / Param("c", **k),
    lambda **k: P(Param("c", **k)) / "x",
]
DECLARED = [
    lambda v: {},
    lambda v: {"type": str},
    lambda v: {"type": type(v)},
    lambda v: {"choices": [v]},
]


def assert_plain(e, v, text):
    want = e.render(c=text)
    for got in routes(e, v):
        assert type(got) is str
        assert f"{got}" == str(got) == want


@pytest.mark.parametrize("form", ONE)
@pytest.mark.parametrize("declared", DECLARED)
@pytest.mark.parametrize("v", [SM.A, SE.A, Loud("a")], ids=["SM", "SE", "Loud"])
@pytest.mark.filterwarnings("ignore::wend.WendWarning")
def test_a_str_subclass_renders_as_the_plain_text_it_holds(form, declared, v):
    want = form().render(c="a")
    for got in routes(form(**declared(v)), v):
        assert type(got) is str
        assert f"{got}" == want


@pytest.mark.parametrize(
    "v", [SM.DEEP, SE.DEEP, Loud("data/a"), Fspath()], ids=lambda v: type(v).__name__
)
def test_a_head_or_subpath_renders_as_the_plain_text_it_holds(v):
    assert_plain(P(Param("c")), v, "data/a")
    assert_plain(P(".") / SubPath("c"), v, "data/a")


def test_a_format_that_returns_a_str_subclass_renders_as_plain_text():
    assert_plain(P(".") / Param("c", Kind.SEGMENT), Formats(), "a")
    for e in (P(".") / T(t"{Param('c'):x}"), P(".") / T(t"{Param('c'):x}.b")):
        for got in routes(e, Formats()):
            assert type(got) is str and f"{got}" == e.pattern.replace("{c:x}", "a")


def test_a_default_renders_as_plain_text():
    e = P(Param("c", default=SM.DEEP))
    for got in (e.render(), e.compile().render(), *compile_many([e]).render()):
        assert type(got) is str and f"{got}" == "data/a"
    assert e.resolve() == Path("data/a")

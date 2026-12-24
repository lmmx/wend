"""A value of a declared Enum or path type reads back as itself (SEMANTICS §7).

`render` accepted both and `match` read neither: ``Colour("Colour.RED")`` and
``One("1")`` fail, so an Enum's members are read by their texts, as choices
are; and a head or SubPath was read as ``str`` alone.
"""

from __future__ import annotations

import enum
from pathlib import Path, PurePath, PurePosixPath

import pytest
from hypothesis import given
from hypothesis import strategies as st

from wend import AmbiguousMatchError, Kind, P, Param, T


class Split(enum.StrEnum):
    TRAIN = "train"
    TEST = "test"


class One(enum.IntEnum):
    ONE = 1
    TWO = 2


class Colour(enum.Enum):
    RED = 1
    CRIMSON = 1  # an alias
    BLUE = 2


class Mode(enum.IntFlag):
    R = 1
    W = 2


class Named(enum.Enum):
    A = "a"

    def __str__(self) -> str:
        return self.value


FORMS = [
    lambda c: P("x") / c,
    lambda c: P("x") / T(t"{c}.txt"),
    lambda c: P("x") / T(t"{c!r}"),
    lambda c: P("x") / T(t"{c!s:>8}"),
    lambda c: P("x") / T(t"{c:d}"),
    lambda c: P("x") / T(t"{c}") / T(t"{c}.txt"),
    lambda c: P(c) / "x",
]


@pytest.mark.parametrize("cls", [Split, One, Colour, Mode, Named])
@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("wrap", [lambda t: t, lambda t: t | None])
def test_every_member_of_an_enum_type_reads_back(cls, form, wrap):
    e = form(Param("c", type=wrap(cls)))
    for m in cls:
        try:
            path = e.render(c=m)
        except ValueError:
            continue  # a plain Enum under :d, or at a head
        for fast in (True, False):
            [r] = e.match_all(path, fast=fast)
            assert r["c"] is m


def test_an_enum_type_reads_no_other_text(tmp_path):
    e = P(tmp_path) / T(t"{Param('c', type=One)}.txt")
    for name in ("1.txt", "3.txt", "01.txt", "One.ONE.txt"):
        (tmp_path / name).write_text("")
    assert [m["c"] for m in e.glob()] == [One.ONE]


def test_an_enum_beside_another_type_keeps_the_readings_there_were():
    # 1 is a value of the declared types as it is, and was read so before.
    e = P("x") / T(t"{Param('c', type=int | One)}")
    assert type(e.match("x/1")["c"]) is int
    assert e.match("x/7")["c"] == 7


def test_members_that_a_spec_truncates_alike_are_ambiguous():
    e = P("x") / T(t"{Param('c', type=Split):.1}")
    with pytest.raises(AmbiguousMatchError):
        e.match("x/t")


@pytest.mark.parametrize("cls", [Path, PurePath, PurePosixPath])
@given(
    st.lists(st.sampled_from(["a", "b.c", " "]), max_size=3),
    st.sampled_from(["", "/", "//"]),
)
def test_a_path_type_reads_back_at_a_head_and_in_a_subpath(cls, names, anchor):
    v = cls(anchor + "/".join(names))
    h = Param("p", type=cls)
    for e in (P(h) / "x", P(h)):
        for fast in (True, False):
            [r] = e.match_all(e.render(p=v), fast=fast)
            assert r == {"p": v} and type(r["p"]) is type(v)
    if not anchor:
        e = P("r") / Param("p", Kind.SUBPATH, type=cls) / "f"
        [r] = e.match_all(e.render(p=v))
        assert r == {"p": v} and type(r["p"]) is type(v)


def test_a_path_type_keeps_its_kind_and_choices():
    a = Param("p", Kind.ABSOLUTE, type=Path)
    assert (P(a) / "x").match("a/x") is None
    assert (P(a) / "x").match("/a/x")["p"] == Path("/a")
    c = Param("p", type=Path, choices=[Path("/a")])
    assert (P(c) / "x").match("/a/x")["p"] == Path("/a")
    assert (P(c) / "x").match("/b/x") is None


def test_a_str_beside_a_path_type_reads_as_before():
    e = P(Param("p", type=str | Path)) / "x"
    assert e.match("/a/x") == {"p": "/a"}

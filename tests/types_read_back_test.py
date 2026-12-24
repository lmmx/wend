"""A value of a declared Enum or path type reads back as itself (SEMANTICS §7).

`render` accepted both and `match` read neither: ``Colour("Colour.RED")`` and
``One("1")`` fail, so an Enum's members are read by their texts, as choices
are; and a head or SubPath was read as ``str`` alone.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass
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


# -- what a type beside the Enum, and an unusual Enum, may not break ----------------


class Uno(enum.IntEnum):
    UNO = 1


@dataclass
class Size:
    n: int


class Unhashable(Size, enum.Enum):
    A = 1
    B = 2


class EqOnly(enum.Enum):
    A = 1
    B = 2

    def __eq__(self, other: object) -> bool:
        return self is other


def readings(e, path):
    """The one parameter's (type, value) readings, the same by both routes."""
    fast, full = (
        [(type(v), v) for m in e.match_all(path, fast=f) for v in m.values()]
        for f in (True, False)
    )
    assert fast == full
    return fast


@pytest.mark.parametrize("cls", [Unhashable, EqOnly])
def test_members_need_not_be_hashable(cls):
    with pytest.raises(TypeError):
        hash(cls.A)
    c = Param("c", type=cls)
    for e in (P("r") / T(t"{c}.x"), P("r") / T(t"{c!r}.x")):
        for m in cls:
            assert readings(e, e.render(c=m)) == [(cls, m)]
        assert readings(e, "r/other.x") == []
    assert (P(c) / "x").match("a/x") is None
    with pytest.raises(AmbiguousMatchError):
        (P("r") / T(t"{c!s:.1}")).match("r/" + cls.__name__[0])


@pytest.mark.parametrize("cls", [One, Colour, Unhashable])
def test_a_str_beside_an_enum_reads_every_text_alone(cls, tmp_path):
    c = Param("c", type=str | cls)
    e = P(tmp_path) / T(t"{c}.x")
    for m in cls:
        path = e.render(c=m)
        text = Path(path).name.removesuffix(".x")
        assert readings(e, path) == [(str, text)]
        Path(path).write_text("")
    assert {type(m["c"]) for m in e.glob()} == {str}
    # Choices name the members, so they are read there.
    if cls is One:
        e = P("r") / T(t"{Param('c', type=str | One, choices=list(One))}.x")
        assert readings(e, "r/1.x") == [(One, One.ONE)]


def test_a_str_beside_an_enum_that_reads_its_own_text_stays_ambiguous():
    # Named("a") reads the text as a str does, and always did.
    e = P("r") / T(t"{Param('c', type=str | Named)}.x")
    assert readings(e, "r/a.x") == [(str, "a"), (Named, Named.A)]


def test_an_enum_beside_a_type_that_does_not_read_the_text_is_read():
    e = P("r") / T(t"{Param('c', type=float | One)}.x")
    assert readings(e, "r/1.x") == [(One, One.ONE)]
    assert readings(e, "r/1.0.x") == [(float, 1.0)]


def test_equal_members_of_two_enums_are_both_read():
    e = P("r") / T(t"{Param('c', type=One | Uno)}.x")
    assert readings(e, "r/1.x") == [(One, One.ONE), (Uno, Uno.UNO)]
    assert readings(e, "r/2.x") == [(One, One.TWO)]
    with pytest.raises(AmbiguousMatchError):
        e.match("r/1.x")


def test_a_path_beside_an_enum_at_a_head_reads_every_text_alone():
    e = P(Param("c", type=Path | Split)) / "x"
    assert readings(e, "train/x") == [(type(Path()), Path("train"))]

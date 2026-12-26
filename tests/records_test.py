"""wend._experimental.records at runtime: what relating a class to an
expression checks, once, and what each binding and match checks. What the
checkers say is held by experiments/typed_bindings."""

from __future__ import annotations

import enum
from collections import namedtuple
from dataclasses import InitVar, dataclass
from pathlib import Path
from typing import Annotated, Any, Literal, NamedTuple, NewType, TypedDict

import attr
import attrs
import pytest
from pydantic import BaseModel, ValidationError

from wend import (
    AmbiguousMatchError,
    Checked,
    Exists,
    File,
    InvalidBindingError,
    P,
    Param,
    Readable,
    Step,
    SubPath,
    T,
)
from wend._experimental.records import RecordError, Records, check_fields


class Split(enum.StrEnum):
    TRAIN = "train"
    VAL = "val"


class Level(enum.IntEnum):
    LOW = 1
    HIGH = 2


Idx = NewType("Idx", int)


@dataclass(frozen=True)
class Shard:
    root: Path
    split: Literal["train", "val"]
    idx: int = 0


root, split, idx = Param("root"), Param("split"), Param("idx")
raw = (P(root) / split / T(t"{idx:05d}.parquet")).requires(File, Exists, Readable)
shards = Records(Shard, raw)


def test_render_takes_the_constructors_arguments():
    assert shards.render(root=Path("/d"), split="val", idx=7) == "/d/val/00007.parquet"
    assert shards.resolve(Path("/d"), "val") == Path("/d/val/00000.parquet")
    assert shards.path(Shard(Path("/d"), "val", 1)) == Path("/d/val/00001.parquet")
    with pytest.raises(TypeError, match="split"):
        shards.render(root=Path("/d"), idx=7)
    with pytest.raises(TypeError, match="indx"):
        shards.render(root=Path("/d"), split="val", indx=7)


@pytest.mark.parametrize(
    "kw", [{"split": "trian"}, {"idx": "7"}, {"root": "/d"}, {"idx": Param("n")}]
)
def test_values_are_checked_though_a_dataclass_does_not(kw: Any):
    with pytest.raises(InvalidBindingError, match="not a value of the field"):
        shards.render(**{"root": Path("/d"), "split": "val", "idx": 1, **kw})


def test_match_gives_an_instance_of_the_declared_types():
    m = shards.match("/d/train/00007.parquet")
    assert m == Shard(Path("/d"), "train", 7)
    assert isinstance(m.root, Path)
    assert shards.match("/d/trian/00007.parquet") is None
    assert shards.match("/d/train/7.parquet") is None


def test_the_class_declares_the_parameters_types():
    # Untyped, the segment reads text; the field says int.
    @dataclass
    class Run:
        idx: int

    e = P("runs") / idx
    assert e.match("runs/7")["idx"] == "7"
    assert Records(Run, e).match("runs/7") == Run(7)
    assert Records(Run, e).match("runs/x") is None


class Named(NamedTuple):
    root: str
    idx: int


@attrs.frozen
class Attrs:
    root: str
    idx: int


class Model(BaseModel):
    root: str
    idx: int


@pytest.mark.parametrize("cls", [Named, Attrs, Model])
def test_any_class_with_declared_fields(cls: Any):
    r = Records(cls, P(root) / T(t"{idx}.csv"))
    m = r.match("/d/7.csv")
    assert type(m) is cls
    assert m == cls(root="/d", idx=7)
    assert r.text(m) == "/d/7.csv"


def test_a_field_with_no_annotation_is_refused():
    # Both checkers reveal Old(7).idx as int; "7" would be read into it.
    @attr.s
    class Old:
        idx = attr.ib(type=int)

    for cls in (Old, namedtuple("Bare", ["idx"])):
        with pytest.raises(RecordError, match="has no annotation"):
            Records(cls, P("a") / idx)

    @dataclass
    class Anything:  # said, and the checkers show Any too
        idx: Any

    assert Records(Anything, P("a") / idx).match("a/7") == Anything("7")


def test_a_default_the_field_cannot_hold_is_refused():
    with pytest.raises(RecordError, match="disagree"):
        Records(Shard, P(root) / split / Param("idx", default="zz"))


def test_names_must_be_the_parameters():
    with pytest.raises(RecordError, match=r"no parameter \['idx'\]"):
        Records(Shard, P(root) / split)
    with pytest.raises(RecordError, match=r"no field \['run'\]"):
        Records(Shard, P(root) / Param("run") / split / T(t"{idx}"))


@pytest.mark.parametrize(
    "declared",
    [
        Param("idx", type=str),
        Param("idx", choices=frozenset({"a"})),
        Param("idx", type=int, choices=frozenset({1, "a"})),
    ],
)
def test_declarations_must_agree(declared: Param):
    with pytest.raises(RecordError, match="declare different"):
        Records(Shard, P(root) / split / declared)


def test_a_whole_path_holds_text():
    @dataclass
    class Bad:
        root: int

    with pytest.raises(RecordError, match="whole path"):
        Records(Bad, P(root))


@pytest.mark.parametrize("ann", [Idx, list[int], Literal[1] | list[str]])
def test_a_type_nobody_can_check_is_refused(ann: Any):
    cls = dataclass(type("C", (), {"__annotations__": {"idx": ann}}))
    with pytest.raises(RecordError, match="cannot be checked"):
        Records(cls, P("a") / idx)


def test_equal_members_are_refused():
    cls = dataclass(type("C", (), {"__annotations__": {"idx": Literal[1, True]}}))
    with pytest.raises(RecordError, match="are equal"):
        Records(cls, P("a") / idx)


def test_the_constructor_must_take_the_fields():
    @dataclass
    class Extra:
        idx: int
        scale: InitVar[int]

    class Keys(TypedDict):
        idx: int

    class Plain:
        def __init__(self, idx: int) -> None:
            self.idx = idx

    for cls in (Extra, Keys, Plain):
        with pytest.raises(RecordError):
            Records(cls, P("a") / idx)


def test_a_literal_member_is_read_as_its_own_type():
    # The expression may read True, which equals the choice 1 (#95).
    e = P("a") / T(t"{Param('n', choices=frozenset({1}))!r}")

    @dataclass
    class One:
        n: Literal[1]

    assert Records(One, e).match("a/True") is None
    assert Records(One, e).match("a/1") == One(1)


def test_path_classes_and_enumerations_read_back():
    @dataclass
    class Both:
        root: Path
        n: Level

    r = Records(Both, P(root) / Param("n"))
    assert r.match("/d/1") == Both(Path("/d"), Level.LOW)


def test_fields_can_settle_an_ambiguity():
    e = P("a") / T(t"{Param('n', type=(int, str))}")
    with pytest.raises(AmbiguousMatchError):
        e.match("a/7")

    @dataclass
    class Run:
        n: int | Literal["all"]

    r = Records(Run, e)
    assert (r.match("a/7"), r.match("a/all")) == (Run(7), Run("all"))
    assert r.match("a/some") is None


def test_an_ambiguity_that_is_left_is_raised():
    @dataclass
    class Two:
        root: str
        rest: str

    r = Records(Two, P(root) / SubPath("rest"))
    with pytest.raises(AmbiguousMatchError):
        r.match("/a/b")


def test_a_class_may_refuse_or_change_values():
    @dataclass
    class Year:
        idx: int

        def __post_init__(self) -> None:
            if self.idx < 2000:
                raise ValueError("too early")

    r = Records(Year, P("a") / idx)
    assert r.match("a/2024") == Year(2024)
    assert r.match("a/1999") is None

    @dataclass
    class Lower:
        idx: str

        def __post_init__(self) -> None:
            self.idx = self.idx.lower()

    r2 = Records(Lower, P("a") / idx)
    assert r2.match("a/x") == Lower("x")
    assert r2.match("a/X") is None  # Lower("X") stands for a/x


def test_glob_gives_instances(tmp_path: Path):
    for s, i in [("val", 2), ("train", 1), ("test", 3)]:
        (tmp_path / s).mkdir()
        (tmp_path / s / f"{i:05d}.parquet").touch()
    assert list(shards.glob(root=tmp_path)) == [
        Shard(tmp_path, "train", 1),
        Shard(tmp_path, "val", 2),
    ]
    with pytest.raises(InvalidBindingError):
        shards.glob(root=str(tmp_path))


def test_the_expression_keeps_its_conditions(tmp_path: Path):
    s = Shard(tmp_path, "train", 1)
    shards.path(s).parent.mkdir()
    shards.path(s).touch()
    assert shards.expr.declares == raw.declares
    assert isinstance(shards.expr.checked(s), Checked)


def test_fields_of_a_step():
    @dataclass
    class Job:
        root: Path
        split: Literal["train", "val"]
        idx: int
        workers: int = 1

    step = Step(src=raw, log=P(root) / "log" / T(t"{idx}.txt"))
    check_fields(Job, step)
    with pytest.raises(RecordError, match="no field"):
        check_fields(Named, step)
    with pytest.raises(RecordError, match="different types"):
        check_fields(Job, Step(a=P("a") / Param("idx", type=str)))


def test_a_pydantic_field_is_the_instance(tmp_path: Path):
    plain = Records(Shard, P(root) / split / T(t"{idx:05d}.parquet"))

    class Config(BaseModel):
        shard: Annotated[Shard, plain]

    want = Shard(Path("/d"), "train", 7)
    for given in (
        "/d/train/00007.parquet",
        want,
        {"root": Path("/d"), "split": "train", "idx": 7},
    ):
        assert Config(shard=given).shard == want
    assert Config(shard=want).model_dump_json() == '{"shard":"/d/train/00007.parquet"}'
    assert Config.model_json_schema()["properties"]["shard"]["format"] == "path"
    for bad in ("/d/trian/00007.parquet", {"root": "/d"}, 3, Shard("/d", "x")):  # type: ignore[arg-type]
        with pytest.raises(ValidationError):
            Config(shard=bad)

    class Checks(BaseModel):
        shard: Annotated[Shard, shards]

    with pytest.raises(ValidationError, match="does not exist"):
        Checks(shard=Shard(tmp_path, "train", 1))

    with pytest.raises(RecordError, match="gives a"):

        class Wrong(BaseModel):
            shard: Annotated[str, plain]

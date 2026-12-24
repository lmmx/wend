"""wend._experimental.records at runtime: what relating a class to an
expression checks, once, and what each binding and match checks. What the
checkers say is held by experiments/typed_bindings."""

from __future__ import annotations

import enum
from collections import namedtuple
from dataclasses import InitVar, dataclass, make_dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Literal, NamedTuple, NewType, TypedDict, cast
from uuid import UUID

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
    Kind,
    P,
    Param,
    PathExpr,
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


# -- layouts: the expression from a function of an instance --------------------


@dataclass(frozen=True)
class Day:
    root: Path
    split: Literal["train", "val"]
    idx: int
    run: str | None = None

    @property
    def base(self) -> PathExpr:
        return P(self.root) / self.split

    def path(self) -> PathExpr:
        return self.base / T(t"{self.idx:05d}-{self.run}.csv")


def test_a_layout_names_each_parameter_once():
    r = Records(
        Shard,
        lambda s: (P(s.root) / s.split / T(t"{s.idx:05d}.parquet")).requires(
            File, Exists, Readable
        ),
    )
    assert r.expr == shards.expr
    assert r.expr.declares == raw.declares
    assert r.match("/d/train/00007.parquet") == Shard(Path("/d"), "train", 7)
    # It is built by its layout, so it can be moved as it could be there.
    assert r.expr.rebase("/new").pattern == "/new/{idx:05d}.parquet"


def test_a_layout_may_be_a_method():
    r = Records(Day, Day.path)
    d = Day(Path("/d"), "val", 3, "r1")
    assert r.text(d) == d.path().render() == "/d/val/00003-r1.csv"
    assert r.match("/d/val/00003-r1.csv") == d


def test_a_field_may_declare_its_kind():
    @dataclass
    class File_:
        root: Path
        rel: Annotated[Path, Kind.SUBPATH]
        idx: int

    r = Records(File_, lambda s: P("/srv") / s.rel / T(t"{s.root}") / T(t"{s.idx}"))
    assert r.match("/srv/a/b/x/7") == File_(Path("x"), Path("a/b"), 7)
    assert r.match("/srv/x/7") == File_(Path("x"), Path("."), 7)


def as_text(split: Any) -> str:
    return {"train": "t"}.get(split, "v")


@pytest.mark.parametrize(
    "layout",
    [
        lambda s: P(s.root) / ("a" if s.split == "train" else "b") / T(t"{s.idx}"),
        lambda s: P(s.root) / s.split / ("a" if s.idx > 3 else "b"),
        lambda s: P(s.root) / s.split / ("a" if s.idx else "b"),
        lambda s: P(s.root) / s.split / str(s.idx),
        lambda s: P(s.root) / s.split / f"{s.idx}.csv",
        lambda s: P(s.root) / s.split / f"{s.idx!r}.csv",
        lambda s: P(s.root) / s.split.upper() / T(t"{s.idx}"),
        lambda s: P(s.root) / as_text(s.split) / T(t"{s.split}{s.idx}"),
        lambda s: P(s.root) / s.split / T(t"{s.idx + 1}"),
        lambda s: P(s.root) / s.split / T(t"{s.indx}"),
        lambda s: P(s.root) / s.split,
        lambda s: t"{s.root}/{s.split}/{s.idx}",
        "a/b",
    ],
)
def test_a_layout_only_places_its_fields(layout: Any):
    with pytest.raises(RecordError):
        Records(Shard, layout)


def test_a_layout_that_asks_what_a_value_is_is_refused():
    # A parameter is not None and is no str, so these trace, on one side only.
    def by_none(d: Day) -> PathExpr:
        day = P(d.root) / d.split / T(t"{d.idx}")
        return day if d.run is None else day / T(t"{d.run}")

    def by_type(s: Shard) -> PathExpr:
        n = 0 if isinstance(s.idx, int) else s.idx
        return P(s.root) / s.split / T(t"{n}")

    with pytest.raises(RecordError, match="is not one path"):
        Records(Day, by_none)
    with pytest.raises(RecordError, match="is not one path"):
        Records(Shard, by_type)


def drop_none(s: Any) -> PathExpr:
    day = P("r") / T(t"{s.day}")
    return day if s.run is None else day / T(t"{s.run}")


@pytest.mark.parametrize(
    "of", [date, datetime, time, timedelta, UUID, Decimal, Any, object]
)
def test_a_layout_is_tried_beside_a_field_of_any_class(of: Any):
    cls = make_dataclass("R", [("day", of), ("run", int | None)])
    with pytest.raises(RecordError, match="is not one path"):
        Records(cls, drop_none)
    whole = make_dataclass("R", [("day", of), ("run", int)])
    Records(whole, lambda s: P("r") / T(t"{s.day}-{s.run}"))


def test_a_layout_does_not_read_the_parameter():
    # A Param has a name of its own, and so has a member of an Enum.
    cls = make_dataclass("R", [("day", date), ("lv", Level)])
    with pytest.raises(RecordError, match="is not one path"):
        Records(cls, lambda s: P("r") / T(t"{s.day}{s.lv}") / T(t"{s.lv.name}"))


def test_a_layout_that_asks_about_several_fields_is_refused():
    names = ["a", "b", "c"]
    cls = make_dataclass("R", [(n, int | None) for n in names])

    def layout(s: Any) -> PathExpr:
        if s.a is None and s.b is None and s.c is None:
            return P("r/none")
        return P("r") / T(t"{s.a}") / T(t"{s.b}") / T(t"{s.c}")

    with pytest.raises(RecordError, match="is not one path"):
        Records(cls, layout)


def test_a_layout_is_tried_with_what_the_class_accepts():
    @dataclass
    class Month:
        day: int
        end: int
        run: int | None

        def __post_init__(self) -> None:
            if not 1 <= self.day < self.end:
                raise ValueError(self.day)

    with pytest.raises(RecordError, match="is not one path"):
        Records(Month, lambda s: drop_none(s) / T(t"{s.end}"))
    r = Records(Month, lambda s: P("r") / T(t"{s.day}-{s.end}-{s.run}"))
    assert r.match("r/1-2-3") == Month(1, 2, 3)


class Tag:
    def __init__(self, *, text: str) -> None:
        self.text = text

    def __str__(self) -> str:
        return self.text


@dataclass
class Tagged:
    day: Tag | None
    run: int | None


def test_a_layout_that_cannot_be_tried_is_refused():
    @dataclass
    class Late:
        year: int
        split: Literal["train", "val"]

        def __post_init__(self) -> None:
            if self.year < 3000 or self.split == "val":
                raise ValueError(self.year)

    def tagged(s: Any) -> PathExpr:
        return P("r") / T(t"{s.day}-{s.run}")

    def late(s: Any) -> PathExpr:
        return P("r") / T(t"{s.year}-{s.split}")

    tag = Tagged(Tag(text="x"), 3)
    with pytest.raises(RecordError, match=r"a Tag for 'day'.*samples"):
        Records(Tagged, tagged)
    assert Records(Tagged, tagged, samples=[tag]).text(tag) == "r/x-3"
    with pytest.raises(RecordError, match="is not one path"):
        Records(Tagged, drop_none, samples=[tag])

    with pytest.raises(RecordError, match="samples"):
        Records(Late, late)
    r = Records(Late, late, samples=[Late(3001, "train")])
    assert r.match("r/3002-train") == Late(3002, "train")
    with pytest.raises(RecordError, match="not all are a Late"):
        Records(Late, late, samples=cast("Any", [tag]))


# -- the short way through match gives what the long way does ------------------


def test_a_changed_value_is_still_looked_at():
    @dataclass
    class Clamp:
        root: Path
        idx: int

        def __post_init__(self) -> None:
            self.idx = min(self.idx, 9)

    r = Records(Clamp, lambda s: P(s.root) / T(t"{s.idx:02d}"))
    assert r.match("/d/07") == Clamp(Path("/d"), 7)
    assert r.match("/d/12") is None  # Clamp(12) stands for /d/09


def test_a_name_used_twice_reads_both_texts():
    @dataclass
    class Run:
        lvl: Level

    r = Records(Run, lambda s: P("a") / T(t"{s.lvl:03d}") / T(t"{s.lvl}"))
    assert r.match("a/001/1") == Run(Level.LOW)
    assert r.match("a/001/2") is None

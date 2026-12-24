"""A partitioned dataset in types: what each function of a real pipeline can
ask of its inputs, what it cannot, and the misuses both checkers reject (each
line marked with an E comment, and no other). The layout is the one of the
taxi demonstration: raw files by the month published, partitions by the month
a trip was in, a monthly compaction, and a purge."""

from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from wend import (
    Absent,
    Checked,
    Confirmed,
    Creatable,
    Dir,
    Exists,
    File,
    IsFile,
    Listable,
    P,
    Param,
    PathExpr,
    Readable,
    Segment,
    Step,
    T,
)
from wend._experimental.steps import entered, finished
from wend.effects import EffectGraph


root, service = Param("lake"), Segment("service", choices={"green", "yellow"})
year, month = Param("year", type=int), Param("month", type=int)
file_year, file_month = Param("file_year", type=int), Param("file_month", type=int)

raw = P(root) / "raw" / service / T(t"{file_year:04d}-{file_month:02d}.csv")
month_dir = P(root) / "trips" / service / T(t"{year:04d}-{month:02d}")
part = month_dir / T(t"from-{file_year:04d}-{file_month:02d}.csv")
monthly = P(root) / "monthly" / service / T(t"{year:04d}-{month:02d}.csv")

# An input, an output, a directory listed, a deletion: the four ports.
landed = raw.requires(File, Exists, Readable)
split = part.requires(Absent, Creatable).ensures(File, Exists)
parts = month_dir.requires(Dir, Exists, Listable)
compacted = monthly.requires(Absent, Creatable).ensures(File, Exists)
purged = raw.requires(File, Exists).ensures(Absent)

partition = Step(src=landed, out=split)
compact = Step(src=parts, out=compacted)
purge = Step(old=purged)

# What a function asks: the atoms, of the phase it relies on.
type Input = Checked[Literal["file", "exists", "read"]]
type Folder = Checked[Literal["dir", "exists", "list"]]
type Made = Confirmed[Literal["file", "exists"]]
type Gone = Confirmed[Literal["absent"]]
type Source = PathExpr[Literal["file", "exists", "read"]]


def load(src: Input) -> bytes:
    with open(src, "rb") as f:
        return f.read()


def merge(folder: Folder) -> bytes:
    return b"".join(p.read_bytes() for p in sorted(folder.path.iterdir()))


def announce(made: Made) -> None: ...
def forget(gone: Gone) -> None: ...
def subscribe(source: Source) -> None: ...


def a_month(env: Mapping[str, Any]) -> Made:
    before = entered(partition, env)
    data = load(before[landed])
    split.resolve(env).write_bytes(data)
    announce(finished(partition, env)[split])
    before = entered(compact, env)
    compacted.resolve(env).write_bytes(merge(before[parts]))
    made = finished(compact, env)[compacted]
    announce(made)
    return made


def the_phases_and_ports_do_not_mix(env: Mapping[str, Any]) -> None:
    before, after = entered(partition, env), finished(partition, env)
    load(before[split])  # E: an output is not an input
    announce(before[split])  # E: checked absent at entry, not made
    announce(after[landed])  # E: an input confirms nothing
    load(after[split])  # E: made is not checked readable
    merge(before[landed])  # E: a file is not a folder to list
    load(before[landed].path)  # E: a path carries no evidence
    before["src"]  # E: a name says nothing of what was declared
    forget(finished(purge, env)[purged])
    forget(entered(purge, env)[purged])  # E: still there at entry


# A partition the data may leave empty, and one written once for each month met.
maybe = part.requires(Creatable)
left, none_left = maybe.ensures(File, Exists), maybe.ensures(Absent)
sort = Step(src=landed, out=split)
clean = Step(out=maybe)


def the_data_decides(env: Mapping[str, Any], rows: dict[int, bytes]) -> None:
    run = entered(clean, env)
    run.end(left if rows else none_left)
    after = run.finish()
    announce(after[left])
    made, gone = after.get(left), after.get(none_left)
    announce(made)  # E: it may have ended otherwise
    if made is not None:
        announce(made)
        forget(made)  # E: a file that was made
    if gone is not None:
        forget(gone)
        announce(gone)  # E: none was
    announce(after[maybe])  # E: the port itself promises neither


def the_data_decides_how_many(env: Mapping[str, Any], rows: dict[int, bytes]) -> None:
    run = entered(sort, env, open=["month"])
    for m, data in rows.items():
        before = run.at(split, month=m)
        before.path.write_bytes(data)
        announce(before)  # E: named, not yet confirmed
    for bound, made in run.finish().all(split):
        announce(made)
        load(made)  # E: made is not checked readable
        bound["month"]


def one_family_in_two_roles(env: Mapping[str, Any]) -> None:
    subscribe(landed)
    subscribe(raw)  # E: the layout alone declares nothing
    subscribe(purged)  # E: a deletion does not ask to read
    subscribe(landed.with_suffix(".bak"))  # E: another path declares nothing
    load(landed.bind(service="green").checked(env))  # binding keeps them


def a_kind_is_of_one_phase(env: Mapping[str, Any]) -> None:
    exists_only = raw.requires(Exists, Readable).ensures(File)
    ok: Checked[Literal["file"], IsFile] = landed.checked(env)
    bad: Checked[Literal["read"], IsFile] = exists_only.checked(env)  # E: ensured
    del ok, bad


def nothing_made_by_hand_counts(p: Path) -> None:
    load(Checked(p))  # E: no check was made
    announce(Confirmed(p, frozenset({"file", "exists"})))  # E: nor here


def nothing_joins_below_a_file() -> None:
    a: PathExpr = landed.joinpath("x")  # E: as with `/`
    b: PathExpr = month_dir.joinpath("x")
    del a, b


# -- what the types accept, though it may be false when it runs ----------------


def the_types_do_not_see_time(env: Mapping[str, Any]) -> None:
    src = entered(partition, env)[landed]
    raw.resolve(env).unlink()
    load(src)  # accepted: evidence records the past, and fails here


def the_types_do_not_see_which_path(env: Mapping[str, Any]) -> None:
    january = landed.checked(env, file_month=1)
    february = landed.checked(env, file_month=2)
    load(february)  # accepted where january was meant: `.path` tells them apart
    del january


def the_types_do_not_see_what_else_a_step_does() -> None:
    subscribe(landed.ensures(Absent))  # accepted, and the step deletes it
    EffectGraph({"a": Step(x=landed.ensures(Absent))}).hazards  # this sees it


def an_object_narrowed_is_unknown(x: object) -> None:
    if isinstance(x, Checked):
        load(x)  # accepted: narrowing gives Checked[Unknown, Unknown]


def a_chosen_condition_is_not_named(flag: bool) -> None:
    some = raw.requires(File if flag else Readable)
    e: PathExpr[Literal["read"]] = some  # E-pyright: ty infers Unknown, a known gap
    del e

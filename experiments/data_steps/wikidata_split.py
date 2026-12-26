"""How wikidata-pq splits a Wikidata dump, as data-dependent steps.

`dump.write_chunk` routes a chunk to two sets, either of which may get nothing.
Beside each part made go the tables that could be built from it, in the forms
that fit: which `(table, ext)` there are, only the entry it returns says.
`dump._move_part` then moves each part and its tables to the set's next number,
one file at a time, so that a second attempt finds some of them moved.

The code is called as it is, and what it reports is what the run names. Leaving
the run then holds the report against the disk.

    python experiments/data_steps/wikidata_split.py    # a stand-in for the code

or in wikidata-pq's environment (19d923e, Python 3.14), with its own code:

    cd <wikidata-pq> && uv sync -p 3.14
    PYTHONPATH=<wend>/src:src:bench .venv/bin/python <wend>/experiments/data_steps/wikidata_split.py --real
"""

import itertools
import json
import os
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

from wend import (
    Absent,
    Differ,
    Exists,
    File,
    P,
    Param,
    Segment,
    Step,
    T,
    Writable,
)
from wend._experimental.data_steps import (
    History,
    Receipt,
    Run,
    Runs,
    UnsettledError,
)


BUILT = ("claims", "entities")
TERMS = ("labels", "descriptions", "aliases", "links")
SETS = ("main", "scholar")

chunk = Param("chunk", type=int)
table = Segment("table", choices=(*BUILT, *TERMS))
ext = Param("ext", choices=("parquet", "json"))
passing = Param("passing", choices=("tmp", "json.tmp", "rowgroups"))
rows, first, last = (Param(n, type=int) for n in ("rows", "first", "last"))
first_kind, last_kind = (Param(n, choices=("Q", "P")) for n in ("fk", "lk"))
NUMBER = {s: Param(f"{s}_number", type=int) for s in SETS}


class Layout:
    """The files of one set. ``data`` is its own parameter: the two sets are two
    directories, which `write_chunk` is given."""

    def __init__(self, name: str) -> None:
        data = P(Param("root")) / name / "data"
        routed, number = data / "routed", NUMBER[name]
        part = routed / T(t"chunk_{chunk}.parquet")
        tables = routed / table / T(t"chunk_{chunk}.{ext}")
        self.data = data
        self.part = part.ensures(File, Exists)
        self.tables = tables.ensures(File, Exists)
        # Made and gone before the run ends. The body names none of them: that
        # none is left is what the exit finds.
        self.part_tmp = (routed / T(t"chunk_{chunk}.tmp")).ensures(Absent)
        self.table_tmp = (routed / table / T(t"chunk_{chunk}.{passing}")).ensures(
            Absent
        )
        # Named after the statements they are of, and not after the chunk.
        refs = T(t"{rows}-{first_kind}{first}-{last_kind}{last}.parquet")
        self.refs = (data.parent / "claims_refs" / refs).ensures(File, Exists)
        # The move, in the order the code does it.
        self.taken = part.requires(File, Exists).ensures(Absent)
        self.taken_tables = tables.requires(File, Exists).ensures(Absent)
        self.placed = (data / T(t"chunk_{number}.parquet")).ensures(File, Exists)
        self.placed_tables = (data / table / T(t"chunk_{number}.{ext}")).ensures(
            File, Exists
        )
        self.manifest = (data / "manifest.jsonl").requires(Writable)

    def of(self, *names: str, set: str) -> dict:
        return {f"{set}_{n}": getattr(self, n) for n in names}


LAYOUT = {s: Layout(s) for s in SETS}
WRITES = ("part", "tables", "part_tmp", "table_tmp", "refs")
MOVES = ("taken", "taken_tables", "placed", "placed_tables", "manifest")

write = Runs(
    Step({k: e for s in SETS for k, e in LAYOUT[s].of(*WRITES, set=s).items()}),
    key=["chunk"],
    open=["table", "ext", "passing", "rows", "first", "last", "fk", "lk"],
    optional=[f"{s}_part" for s in SETS],
)
collect = Runs(
    Step({k: e for s in SETS for k, e in LAYOUT[s].of(*MOVES, set=s).items()}),
    key=["chunk"],
    open=["table", "ext", *(n.name for n in NUMBER.values())],
    optional=[f"{s}_taken" for s in SETS],
)

type WriteChunk = Callable[[int, list, Path, Path], dict]
type MovePart = Callable[[Path, dict], None]


# -- the two bodies --------------------------------------------------------------


def route(run: Run, lines: list, write_chunk: WriteChunk) -> dict:
    """One chunk written, and every file its entry reports named."""
    n, dirs = run.bindings["chunk"], [data_dir(run, s) for s in SETS]
    for d in dirs:
        (d / "routed").mkdir(parents=True, exist_ok=True)
    before = {s: run.unlisted(LAYOUT[s].tables) for s in SETS}
    entry = write_chunk(n, lines, *dirs)
    for s in SETS:
        if entry[s] is None:
            continue
        run.at(LAYOUT[s].part)
        for t, e in reported(entry[s]):
            run.at(LAYOUT[s].tables, table=t, ext=e)
    return entry | {"before": before}


def reported(part: dict) -> list[tuple[str, str]]:
    out = [(t, "parquet") for t in BUILT if f"{t}_bytes" in part]
    for t, size in part.get("terms_bytes", {}).items():
        out += [(t, "json")] + ([(t, "parquet")] if size else [])
    return out


def data_dir(run: Run, s: str) -> Path:
    return LAYOUT[s].data.resolve(root=run.bindings["root"])


def move(
    run: Run,
    written: Receipt,
    numbers: dict[str, int],
    move_part: MovePart,
    history: History,
) -> None:
    """One chunk's parts moved to their numbers. ``written`` has to stand, but for
    this move and earlier attempts at it. A file that such an attempt moved is
    kept. Without one, a file that is not where it was written is lost."""
    again = False
    for d in history.since(written).doubts:
        if d.by.runs is not collect or d.by.bindings != run.bindings:
            raise UnsettledError(
                f"{d.by!r} may have changed what {written.run!r} wrote"
            )
        again |= d.by is not run
    for s in SETS:
        at, n = LAYOUT[s], {NUMBER[s].name: numbers.get(s, 0)}
        for o in written.all(at.tables):
            b = {k: o.bindings[k] for k in ("table", "ext")}
            if o.path.exists() or not again:
                run.at(at.taken_tables, b)
                run.at(at.placed_tables, b | n)
            else:
                run.keep(at.placed_tables, b | n)
        for o in written.all(at.part):
            if o.path.exists() or not again:
                run.at(at.taken)
                run.at(at.placed, n)
            else:
                run.keep(at.placed, n)
            number = numbers[s]
            line = {
                "split_chunk": run.bindings["chunk"],
                "file": f"chunk_{number}.parquet",
            }
            move_part(data_dir(run, s), line)
            text, manifest = json.dumps(line) + "\n", run[at.manifest].path
            if not manifest.exists() or text not in manifest.read_text():
                with open(manifest, "a") as f:  # an earlier attempt may have
                    f.write(text)


# -- a stand-in for the code, of the same shape ------------------------------------


def write_chunk(n: int, lines: list, main: Path, scholar: Path) -> dict:
    out: dict = {}
    for name, d in (("scholar", scholar), ("main", main)):
        mine = [x for x in lines if x["scholarly"] == (name == "scholar")]
        files = {(t, e): d / "routed" / t / f"chunk_{n}.{e}"
                 for t in (*BUILT, *TERMS) for e in ("parquet", "json")}  # fmt: skip
        part = d / "routed" / f"chunk_{n}.parquet"
        makes = {
            (t, e) for t, e in files
            if mine and (t in TERMS or e == "parquet")
            and not (t == "claims" and any(x["misfit"] for x in mine))
        }  # fmt: skip
        for at, f in files.items():
            if at not in makes:
                f.unlink(missing_ok=True)
        if not mine:
            part.unlink(missing_ok=True)
            out[name] = None
            continue
        for at in makes:
            _replace(files[at], [at, mine])
        _replace(part, mine)
        out[name] = {"terms_bytes": dict.fromkeys(TERMS, 1), "entities_bytes": 1}
        if ("claims", "parquet") in makes:
            out[name]["claims_bytes"] = 1
    return out


def _replace(dst: Path, what: object) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(".tmp")
    tmp.write_text(json.dumps(what))
    tmp.replace(dst)


def move_part(d: Path, line: dict) -> None:
    for t in ("claims", "entities", *TERMS, "."):
        for e in ("parquet", "json"):
            src = d / "routed" / t / f"chunk_{line['split_chunk']}.{e}"
            if src.exists():
                (d / t).mkdir(exist_ok=True)
                src.replace((d / t / line["file"]).with_suffix(f".{e}"))


def lines(n: int, kind: str) -> list:
    """A chunk all main (m), all scholarly (s), both (b), or both with a claim
    that does not fit the claims table (x)."""
    return [
        {"id": n * 4 + i + 1, "scholarly": kind == "s" or kind in "bx" and i % 2 == 1,
         "misfit": kind == "x" and i == 0}
        for i in range(4)
    ]  # fmt: skip


# -- the pipeline ------------------------------------------------------------------


def plan() -> None:
    """What holds of every run there could be."""
    starts = Differ("first", "fk")  # no two chunks' claims start at one entity
    counts = [Differ(n.name) for n in NUMBER.values()]  # nor share a number
    for what, c in (
        ("two chunks written", write.crossings()),
        ("the same, given where each starts", write.crossings(assuming=[starts])),
        ("two chunks moved", collect.crossings()),
        ("the same, given their numbers", collect.crossings(assuming=counts)),
        ("one written, another moved", write.crossings(collect, Differ("chunk"))),
    ):
        found = sorted({f"{x.first}, {x.second}" for x in c.links})
        promised = sorted(a for a in c.assumptions if a.startswith("Differ"))
        print(f"{what}: {'; '.join(found) or 'apart'} {promised or ''}")
    again = collect.retry()
    print(
        "a stopped move takes from the next:", sorted({x.second for x in again.links})
    )


def pipeline(root: Path, kinds: str, code: dict) -> dict[str, list[str]]:
    history, runs, numbers = History(), {}, dict.fromkeys(SETS, 0)
    for n, kind in enumerate(kinds):
        with write.enter(root=root, chunk=n, history=history) as run:
            route(run, code["lines"](n, kind), code["write_chunk"])
        runs[n] = run.receipt
    for n, receipt in runs.items():
        assert history.since(receipt).stands  # nothing moved it, whatever ran since
        with collect.enter(root=root, chunk=n, history=history) as run:
            move(run, receipt, numbers, code["move_part"], history)
        for s in SETS:
            numbers[s] += len(run.receipt.named(LAYOUT[s].placed))
        assert not history.since(receipt).stands  # and now it has been moved
    return {
        s: sorted(
            str(p.relative_to(root / s / "data"))
            for p in (root / s / "data").rglob("*.*")
            if p.is_file()
        )
        for s in SETS
    }


def reruns(code: dict) -> None:
    """One chunk number routed twice, for every pair of kinds, as after an
    interrupted attempt whose lines changed."""
    for a, b in itertools.product("msbx", repeat=2):
        with tempfile.TemporaryDirectory() as tmp:
            said = []
            for kind in (a, b):
                with write.enter(root=Path(tmp), chunk=3) as run:
                    route(run, code["lines"](3, kind), code["write_chunk"])
                r = run.receipt
                said = [f"{s} {len(r.all(LAYOUT[s].part))}+{len(r.all(LAYOUT[s].tables))}"
                        for s in SETS]  # fmt: skip
            print(f"{a} then {b}: {', '.join(said)}; unsearched {sorted(r.unsearched)}")


def real() -> dict:
    os.environ.setdefault("WIKIDATA_RELEASE", "20260101")
    import orjson
    from dumpslice import entity_line
    from wikidata import dump

    def entity(i: int, scholarly: bool, misfit: bool) -> bytes:
        of = "Q13442814" if scholarly else "Q5"
        value = {"entity-type": "item", "numeric-id": int(of[1:]), "id": of}
        snak = {"snaktype": None if misfit else "value", "property": "P31",
                "datatype": "wikibase-item", "datavalue": value,
                "datavalue_type": "wikibase-entityid"}  # fmt: skip
        claim = {
            "mainsnak": snak,
            "type": "statement",
            "id": f"Q{i}$1",
            "rank": "normal",
        }
        own = {"type": "item", "pageid": i, "ns": 0, "title": f"Q{i}",
               "lastrevid": i, "modified": "2026-01-01T00:00:00Z"}  # fmt: skip
        row = {"labels": {"en": f"n{i}"}, "descriptions": {"en": "d"},
               "aliases": {"en": ["a"]}, "sitelinks": {}, "claims": {"P31": [claim]},
               "entity": own}  # fmt: skip
        return entity_line(
            {"id": f"Q{i}", **{k: orjson.dumps(v).decode() for k, v in row.items()}}
        )

    def made(n: int, kind: str) -> list[bytes]:
        return [entity(x["id"], x["scholarly"], x["misfit"]) for x in lines(n, kind)]

    return {
        "write_chunk": dump.write_chunk,
        "move_part": dump._move_part,
        "lines": made,
    }


STAND_IN = {"write_chunk": write_chunk, "move_part": move_part, "lines": lines}


def main() -> None:
    code = real() if "--real" in sys.argv else STAND_IN
    plan()
    reruns(code)
    with tempfile.TemporaryDirectory() as tmp:
        for s, files in pipeline(Path(tmp), "bmxs", code).items():
            print(f"{s}: {len(files)} files, e.g. {files[:3]}")


if __name__ == "__main__":
    main()

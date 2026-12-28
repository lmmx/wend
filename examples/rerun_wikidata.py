"""Route a chunk of Wikidata again, and keep a table of the first attempt out of the second.

wikidata-pq splits a dump into chunks. For each it writes a part, and beside it a file
for each table that it could build; a table that it could not build stays in the part,
as JSON. Which happens is known once the rows are read. A later step then moves the files
to their place: those that are there. So if a first attempt built the labels and was
interrupted, and the next one leaves them as JSON, the labels of the first are moved as if
they were the second's. The project deletes such leftovers by hand, in four places.

The second half joins two chunks into one file while a third arrives.

`released` does all that wend 0.6.1 can to notice, and `recorded` uses `wend.history`. To
run the first on the release:

    uv run --no-project --with wend==0.6.1 python examples/rerun_wikidata.py released
"""

import json
import sys
import tempfile
from pathlib import Path

from wend import Exists, File, P, Param, Readable, Segment, Step, T
from wend.lineage import Ledger
from wend.schema import Tree


ROWS = {"labels": ["Douglas Adams"], "claims": ["P31 Q5"]}

chunk, first, last = (Param(n, type=int) for n in ("chunk", "first", "last"))
table = Segment("table", choices=("labels", "claims"))


class Release(Tree):
    dump = File(P("dump") / T(t"{chunk:d}.json"), many=True)
    part = File(P("routed") / T(t"chunk_{chunk:d}.json"), many=True, optional=True)
    built = File(
        P("routed") / table / T(t"chunk_{chunk:d}.txt"), many=True, optional=True
    )
    group = File(
        P("compact") / T(t"chunks-{first:05d}-{last:05d}.txt"), many=True, optional=True
    )


release = Release(Param("root"))
dump = release.dump.requires(File, Exists, Readable)
part, built = release.part.ensures(File, Exists), release.built.ensures(File, Exists)
group = release.group.ensures(File, Exists)
route = Step(src=dump, part=part, built=built)


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def download(root: Path, *chunks: int) -> None:
    for n in chunks:
        write(Path(dump.render(root=root, chunk=n)), json.dumps(ROWS))


# -- with wend 0.6.1 -----------------------------------------------------------


def released(root: Path) -> None:
    ledger = Ledger(root.parent / "ledger.jsonl")

    def attempt(n: int, build: tuple[str, ...]) -> None:
        src = dump.check(root=root, chunk=n)
        rows = json.loads(src.read_text())
        for t in build:
            write(built.resolve(root=root, chunk=n, table=t), "\n".join(rows.pop(t)))
            ledger.record(built.confirm(root=root, chunk=n, table=t), [src])
        write(part.resolve(root=root, chunk=n), json.dumps(rows))
        ledger.record(part.confirm(root=root, chunk=n), [src])

    download(root, 7)
    attempt(7, ("labels", "claims"))
    attempt(7, ("claims",))  # the labels stay in the part this time

    moved = [Path(m.path) for m in release.built.glob(root=root, chunk=7)]
    in_part = json.loads(Path(part.render(root=root, chunk=7)).read_text())
    print("  labels in the part:", in_part["labels"])
    print("  tables that would be moved:", sorted(p.parent.name for p in moved))
    print("  problems in the tree:", len(Release(root).validate().problems))
    # Both attempts read the same bytes, so the digests agree.
    print("  inputs changed, by the ledger:", [len(ledger.stale(p)) for p in moved])

    # A join of chunks 0 and 1 that forgets one looks like one that does not.
    download(root, 0, 1, 2)
    for n in (0, 1, 2):
        attempt(n, ("labels", "claims"))
    read = [built.confirm(root=root, chunk=0, table="labels")]
    write(group.resolve(root=root, first=0, last=1), read[0].read_text())
    print("  joined:", group.confirm(root=root, first=0, last=1).name, "of", len(read))


# -- with wend.history ---------------------------------------------------------


def recorded(root: Path) -> None:
    from wend import PathExistsError
    from wend.history import History, Runs, UnsettledError

    routes = Runs(route, key=["chunk"], open=["table"])
    source = release.built.bind(table="labels").requires(File, Exists, Readable)
    # A group takes some of the chunks there are, so `source` is partial.
    joins = Runs(
        Step(src=source, out=group),
        key=["first", "last"],
        open=["chunk"],
        partial=["src"],
    )
    history = History()

    def attempt(n: int, build: tuple[str, ...], *, clean: bool = False) -> None:
        with routes.enter(root=root, chunk=n, history=history) as run:
            rows = json.loads(run[dump].path.read_text())
            for t in build:
                write(run.at(built, table=t).path, "\n".join(rows.pop(t)))
            write(run[part].path, json.dumps(rows))
            for path in run.unlisted(built) if clean else ():
                path.unlink()

    download(root, 7)
    attempt(7, ("labels", "claims"))
    try:
        attempt(7, ("claims",))
    except PathExistsError as e:
        print("  the second attempt:", str(e).replace(f"{root}/", ""))
    attempt(7, ("claims",), clean=True)
    tables = history.gather(routes, built, [{"root": root, "chunk": 7}])
    print("  tables to move:", [o.bindings["table"] for o in tables])

    download(root, 0, 1, 2)
    for n in (0, 1, 2):
        attempt(n, ("labels", "claims"))

    def join(chunks: list[int]) -> str:
        two = [{"root": root, "chunk": n} for n in (0, 1)]
        need = history.gather(routes, built, of=two)
        name = {"root": root, "first": 0, "last": 1}
        with joins.enter(name, history=history, resting_on=[need]) as run:
            texts = [run.at(source, chunk=n).path.read_text() for n in chunks]
            write(run[group].path, "\n".join(texts))
        try:
            return f"whole, {len(history.gather(joins, group, [name]))} file"
        except UnsettledError as e:
            return str(e)

    print("  joined chunk 0 as 0 to 1:", join([0]))
    print("  joined chunks 0 and 1, with 2 there:", join([0, 1]))


if __name__ == "__main__":
    for job in (released, recorded):
        if job.__name__ in sys.argv or not {"released", "recorded"} & {*sys.argv}:
            with tempfile.TemporaryDirectory() as d:
                print(f"{job.__name__}:")
                job(Path(d) / "release")

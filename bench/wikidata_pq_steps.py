"""The steps of a real pipeline, declared: how wikidata-pq splits a Wikidata dump.

https://github.com/lmmx/wikidata-pq, src/wikidata/dump.py and compact.py at
19d923e. It does not use wend; ``bench/runs_wikidata_pq.py`` runs its own code
and holds every file it touches against what is declared here.

- `WRITE` is ``write_chunk``: threads run it at once, one for each chunk. A
  chunk's scholarly works and the rest go to two sets, and either may be empty.
- `COLLECT` is what one thread does for each chunk written, in their order: its
  line goes in the split's log, and each of its parts moves to the next number
  of its set (``_Numbering.advance``) and gets a line in the set's manifest.
- `KEEP` is ``keep_as_hub_copy`` for one partition: its new files replace all
  that were there.
"""

from wend import Absent, Exists, File, P, Param, Segment, Step, T, Writable
from wend._experimental.runs import Runs


root, release = Param("root"), Param("release")
chunk = Param("chunk", type=int)
TERMS = ("labels", "descriptions", "aliases", "links")
BUILT = ("claims", "entities")
TABLES = (*BUILT, *TERMS)
table = Segment("table", choices=TABLES)

# An entity's id is a letter and a number.
kinds = {"choices": ["Q", "P"]}
rows = Param("rows", type=int)
first, last = Param("first", type=int), Param("last", type=int)
first_kind, last_kind = Param("first_kind", **kinds), Param("last_kind", **kinds)

SETS = {
    "main": P(root) / T(t"{release}") / "data",
    "scholar": P(root) / T(t"{release}-scholar") / "data",
}
# The references of a claims file, kept beside the set under a name that says
# which statements they are of, and not which chunk.
REFS = {
    k: data.parent
    / "claims_refs"
    / T(t"{rows}-{first_kind}{first}-{last_kind}{last}.parquet")
    for k, data in SETS.items()
}
NUMBERS = {name: Param(f"{name}_number", type=int) for name in SETS}


def files(data, n):
    """The files of one part named by ``n``: the part, a file for each table
    built beside it, and the terms' indexes."""
    return {
        "part": data / T(t"chunk_{n}.parquet"),
        "built": data / table / T(t"chunk_{n}.parquet"),
        "index": data / table / T(t"chunk_{n}.json"),
    }


def _write():
    made, passing = {}, {}
    for name, data in SETS.items():
        for k, e in files(data / "routed", chunk).items():
            made[f"{name}_{k}"] = e.ensures(File, Exists)
        # written, then renamed or removed before the run ends
        routed = data / "routed"
        passing[f"{name}_part_tmp"] = (routed / T(t"chunk_{chunk}.tmp")).ensures(Absent)
        for t in BUILT:
            tmp = routed / t / T(t"chunk_{chunk}.tmp")
            passing[f"{name}_{t}_tmp"] = tmp.ensures(Absent)
        for t in TERMS:
            tmp = routed / t / T(t"chunk_{chunk}.json.tmp")
            passing[f"{name}_{t}_tmp"] = tmp.ensures(Absent)
        groups = routed / "claims" / T(t"chunk_{chunk}.rowgroups")
        passing[f"{name}_rowgroups"] = groups.ensures(Absent)
    refs = {f"{k}_refs": e.ensures(File, Exists) for k, e in REFS.items()}
    return Runs(
        Step(**made, **passing, **refs),
        key=["chunk"],
        open=["table", "rows", "first", "first_kind", "last", "last_kind"],
        optional=[k for k in made if k.endswith("_part")],
        # Not the refs: whose they are, their names do not say.
        replace=made,
    )


def _collect():
    # A set's numbers are its own: they count its parts, not the chunks.
    to, gone, lists = {}, {}, {}
    for name, data in SETS.items():
        for k, e in files(data, NUMBERS[name]).items():
            to[f"{name}_{k}"] = e.ensures(File, Exists)
        for t in (".", *TABLES):
            part = data / "routed" / t / T(t"chunk_{chunk}.parquet")
            gone[f"{name}_from_{t}"] = part.ensures(Absent)
        for t in TERMS:
            index = data / "routed" / t / T(t"chunk_{chunk}.json")
            gone[f"{name}_from_{t}_index"] = index.ensures(Absent)
        lists[f"{name}_manifest"] = (data / "manifest.jsonl").requires(Writable)
    lists["log"] = (SETS["main"] / "manifest.split.jsonl").requires(Writable)
    opened = [p.name for p in NUMBERS.values()]
    return Runs(Step(**to, **gone, **lists), key=["chunk"], open=[*opened, "table"])


WRITE, COLLECT = _write(), _collect()

key, name = Segment("key"), Segment("name")
KEEP = Runs(
    Step(out=(P(root) / key / T(t"{name}.parquet")).ensures(File, Exists)),
    key=["key"],
    open=["name"],
    replace=["out"],
)

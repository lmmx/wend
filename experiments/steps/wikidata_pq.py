"""wikidata-pq's own chunk routing (`wikidata.dump.write_chunk`), declared as a
`Step` and run under `_experimental.steps`, on made-up entities.

Each chunk is routed into two sets, either of which may get nothing, and beside
each part go as many built tables as fit. Each case routes one chunk number
twice, as a rerun after an interrupted attempt does, with the lines changed in
between, so what the first attempt left is there for the second to clear. The
endings are read from the entry the code returns and checked on disk; then
nothing it did not list may be left. A control stops the code's deletions, and
the exit check has to refuse it.

Run it in wikidata-pq's environment, on Python 3.14, with wend on the path:

    cd <a copy of wikidata-pq> && uv sync -p 3.14
    PYTHONPATH=<wend>/src .venv/bin/python <wend>/experiments/steps/wikidata_pq.py
"""

from __future__ import annotations

import itertools
import json
import os
import sys
import tempfile
from pathlib import Path


os.environ.setdefault("WIKIDATA_RELEASE", "20260101")

from wikidata import dump

from wend import Absent, Creatable, Exists, File, P, Param, Step, T
from wend._experimental.steps import Finished, entered
from wend.errors import ConditionError


chunk = Param("chunk", type=int)
table = Param("table", choices={*dump.BUILT, *map(str, dump.fused.FUSED)})
ext = Param("ext", choices={"parquet", "json"})


def ports(name: str):
    routed = P(Param(name)) / "routed"
    part = (routed / T(t"chunk_{chunk}.parquet")).requires(Creatable)
    tables = (routed / table / T(t"chunk_{chunk}.{ext}")).requires(Creatable)
    return part, tables.ensures(File, Exists)


PORTS = {name: ports(name) for name in ("main", "scholar")}
route = Step(
    {f"{n} {k}": e for n, two in PORTS.items() for k, e in zip(("part", "tables"), two)}
)


def line(n: int, cls: str) -> bytes:
    snak = {
        "snaktype": "value",
        "property": "P31",
        "datavalue": {
            "value": {"entity-type": "item", "numeric-id": int(cls[1:]), "id": cls},
            "type": "wikibase-entityid",
        },
        "datatype": "wikibase-item",
    }
    claim = {
        "mainsnak": snak,
        "type": "statement",
        "id": f"Q{n}$1",
        "rank": "normal",
    }
    label = {"en": {"language": "en", "value": f"item {n}"}}
    entity = {
        "type": "item",
        "id": f"Q{n}",
        "labels": label,
        "descriptions": label,
        "aliases": {"en": [label["en"]]},
        "claims": {"P31": [claim]},
        "sitelinks": {"enwiki": {"site": "enwiki", "title": f"I{n}", "badges": []}},
        "pageid": n,
        "ns": 0,
        "title": f"Q{n}",
        "lastrevid": n,
        "modified": "2026-01-01T00:00:00Z",
    }
    return json.dumps(entity, separators=(",", ":")).encode()


ARTICLE, HUMAN = "Q13442814", "Q5"
KINDS = {
    "main only": [HUMAN, HUMAN],
    "scholar only": [ARTICLE, ARTICLE],
    "both": [HUMAN, ARTICLE],
}


def attempt(root: Path, kinds: list[str]) -> Finished:
    dirs = {name: root / name for name in PORTS}
    for d in dirs.values():
        (d / "routed").mkdir(parents=True, exist_ok=True)
    run = entered(route, {**dirs, "chunk": 0}, open=["table", "ext"])
    lines = [line(i + 1, k) for i, k in enumerate(kinds)]
    entry = dump.write_chunk(0, lines, dirs["main"], dirs["scholar"])
    for name, (part, tables) in PORTS.items():
        wrote = entry[name]
        run.end(part.ensures(*((File, Exists) if wrote else (Absent,))))
        if not wrote:
            continue
        for t in dump.BUILT:
            if f"{t}_bytes" in wrote:
                run.at(tables, table=t, ext="parquet")
        for t, size in wrote.get("terms_bytes", {}).items():
            run.at(tables, table=t, ext="json")
            if size:
                run.at(tables, table=t, ext="parquet")
    after = run.finish()
    for _, tables in PORTS.values():
        if left := run.unlisted(tables):
            raise FileExistsError(f"not listed by this attempt: {left}")
    return after


def ended(after: Finished) -> str:
    says = []
    for name, (part, tables) in PORTS.items():
        made = after.get(part.ensures(File, Exists)) is not None
        gone = after.get(part.ensures(Absent)) is not None
        assert made != gone
        n = len(after.all(tables))
        says.append(f"{name}: {f'a part, {n} table files' if made else 'absent'}")
    return "; ".join(says)


def main() -> int:
    ok = True
    for first, second in itertools.product(KINDS, KINDS):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            attempt(root, KINDS[first])
            print(f"{first}, then {second}: {ended(attempt(root, KINDS[second]))}")
    unlink = Path.unlink
    for first, second in (("scholar only", "main only"), ("main only", "scholar only")):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            attempt(root, KINDS[first])
            Path.unlink = lambda self, missing_ok=False: None  # ty: ignore
            try:
                attempt(root, KINDS[second])
            except ConditionError as e:
                print(f"control, {first} then {second}: refused, {e}")
            else:
                print(f"control, {first} then {second}: NOT REFUSED")
                ok = False
            finally:
                Path.unlink = unlink
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

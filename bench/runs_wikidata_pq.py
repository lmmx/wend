"""Hold wikidata-pq's own code against the steps declared for it.

Run with: uv run python bench/runs_wikidata_pq.py CHECKOUT

CHECKOUT is https://github.com/lmmx/wikidata-pq (19d923e) after ``uv sync``;
Linux, with strace. Everything is written under a temporary directory, from
entities made up here. `tests/_wikidata_pq.py` holds the declarations.

1. ``dump.split`` is run on five chunks, killed once all are written but only
   two are logged, then run again on a dump whose last three chunks changed.
   strace lists every file any thread creates, writes, renames or deletes, and
   each must be a path declared for the chunk that thread is on.
2. ``write_chunk`` and ``keep_as_hub_copy`` delete what an earlier run left.
   `Runs.enter` with ``replace``, given the same new files over a copy of the
   same old ones, must leave the same tree.
"""

from __future__ import annotations

import ast
import re
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path


HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "tests"))

from _wikidata_pq import COLLECT, KEEP, SETS, WRITE  # noqa: E402

from wend._experimental.runs import Differ, Same, between  # noqa: E402


RELEASE = "20260101"

# Run by the checkout's own Python: argv is the checkout, wend's root, the job.
WORKER = r'''
import bz2, os, shutil, sys
from pathlib import Path

checkout, wend, job = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
sys.path[:0] = [str(checkout / "src"), str(checkout / "bench")]
sys.path += [str(wend / "src"), str(wend / "tests")]
import orjson
from dumpslice import entity_line
from wikidata import dump

R = os.environ["WIKIDATA_RELEASE"]
SIZE = dump.CHUNK_ENTITIES = 4


def entity(i, scholarly, misfit=False):
    of = "Q13442814" if scholarly else "Q5"
    value = {"entity-type": "item", "numeric-id": int(of[1:]), "id": of}
    snak = {"snaktype": None if misfit else "value", "property": "P31",
            "datatype": "wikibase-item", "datavalue": value,
            "datavalue_type": "wikibase-entityid"}
    claim = {"mainsnak": snak, "type": "statement", "id": f"Q{i}$1", "rank": "normal"}
    row = {"labels": {"en": f"n{i}"}, "descriptions": {"en": "d"},
           "aliases": {"en": ["a"]}, "sitelinks": {}, "claims": {"P31": [claim]},
           "entity": {"type": "item", "pageid": i, "ns": 0, "title": f"Q{i}",
                      "lastrevid": i, "modified": "2026-01-01T00:00:00Z"}}
    return entity_line({"id": f"Q{i}", **{k: orjson.dumps(v).decode() for k, v in row.items()}})


def chunk(c, kind):
    """Lines of one chunk: all main (m), all scholarly (s), both (b), or both
    with a claim that does not fit the claims table (x)."""
    return [entity(c * SIZE + i + 1, kind == "s" or kind in "bx" and i % 2 == 1,
                   kind == "x" and i == 0) for i in range(SIZE)]


def mark(*what):
    try:
        os.stat("/mark/" + "/".join(map(str, what)))
    except OSError:
        pass


def split(kinds, crash):
    path = dump.dump_path(R)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [x for c, k in enumerate(kinds) for x in chunk(c, k)]
    path.write_bytes(bz2.compress(b"[\n" + b",\n".join(lines) + b"\n]\n"))
    write_chunk, route = dump.write_chunk, dump.route

    def marked(index, *args):
        mark("begin", index)
        try:
            return write_chunk(index, *args)
        finally:
            mark("end", index)

    dump.write_chunk = marked
    dump.route = lambda: (mark("route"), route())
    if crash:  # every chunk written, the first two logged and numbered
        added, add, lines_, advance = [], dump._Census.add, dump._Census.lines, dump._Numbering.advance
        dump._Census.add = lambda self, *a: (added.append(1), add(self, *a))
        dump._Census.lines = lambda self: (e for e in lines_(self) if e["chunk"] < 2)

        def advance_then_die(self, done):
            advance(self, done)
            if len(added) == len(kinds):
                os._exit(3)

        dump._Numbering.advance = advance_then_die
    mark("split")
    dump.split(workers=3)


def tree(d):
    return {str(p.relative_to(d)): p.read_bytes() for p in d.rglob("*") if p.is_file()}


def report(what, before, theirs, ours, cleared):
    gone = before.keys() - theirs.keys()
    print(f"{what}: {len(before)} files, then {len(theirs)}; {len(gone)} stale")
    assert theirs.keys() == ours.keys(), theirs.keys() ^ ours.keys()
    assert theirs == ours, "same names, other bytes"
    assert gone == cleared, gone ^ cleared
    assert gone


def rewrite(first, then):
    from _wikidata_pq import SETS, WRITE

    def write(root, kind):
        sets = [Path(e.render(root=root, release=R)) for e in SETS.values()]
        for d in sets:
            (d / "routed").mkdir(parents=True, exist_ok=True)
        dump.write_chunk(3, chunk(3, kind), *sets)

    theirs, ours, new = Path("theirs"), Path("ours"), Path("new")
    write(theirs, first)
    shutil.copytree(theirs, ours)
    before = tree(theirs)
    write(theirs, then)
    write(new, then)
    with WRITE.enter(root=str(ours), release=R, chunk=3) as run:
        for rel in tree(new):
            for k, o in run.outputs.items():
                m = o.expr.match(str(ours / rel))
                if m is not None:
                    with o(dict(m.bindings)) as dst:
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy(new / rel, dst)
    cleared = {str(c.path.relative_to(ours)) for o in run.outputs.values() for c in o.cleared}
    report(f"write_chunk, {first} then {then}", before, tree(theirs), tree(ours), cleared)
    for d in (theirs, ours, new):
        shutil.rmtree(d)


def keep():
    from _wikidata_pq import KEEP
    from wikidata import compact

    old = {"en": ["chunk_0", "chunk_1", "part-0-of-2"], "fr": ["chunk_0"]}
    new = {"en": ["part-0-of-1"], "fr": ["chunk_0", "chunk_7"]}
    for root, names in (("theirs/t", old), ("ours", old), ("out", new)):
        for key, stems in names.items():
            for s in stems:
                p = Path(root, key, f"{s}.parquet")
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(f"{root == 'out'} {key} {s}")
    before = tree(Path("ours"))
    cleared = set()
    for key, stems in new.items():
        with KEEP.enter(root="ours", key=key) as run:
            for s in stems:
                with run.outputs["out"](name=s) as dst:
                    shutil.copy(f"out/{key}/{s}.parquet", dst)
        cleared |= {str(c.path.relative_to("ours")) for c in run.outputs["out"].cleared}
    entries = {k: {"files": [{"name": f"{s}.parquet"} for s in v]} for k, v in new.items()}
    compact.HUB_COPY_DIR = Path("theirs")
    compact.read_manifest = lambda table: entries
    compact._out_dir = lambda table: Path("out")
    compact.keep_as_hub_copy("t")
    report("keep_as_hub_copy", before, tree(Path("theirs/t")), tree(Path("ours")), cleared)


if job == "replace":
    for first, then in ("bm", "bs", "bx", "ms"):
        rewrite(first, then)
    keep()
else:
    split(sys.argv[4], job == "crash")
'''

CALLS = (
    "openat,open,creat,rename,renameat,renameat2,unlink,unlinkat,mkdir,mkdirat,rmdir"
)
CALLS += ",truncate,link,linkat,symlink,symlinkat,stat,newfstatat,statx"


def syscalls(log: Path, cwd: Path):
    """(thread, call, paths, arguments) of each call that succeeded, or that
    is a mark, in order."""
    begun: dict[str, str] = {}
    for line in log.read_text(errors="replace").splitlines():
        tid, _, rest = line.partition(" ")
        rest = rest.strip()
        if rest.endswith("<unfinished ...>"):
            begun[tid] = rest.removesuffix("<unfinished ...>")
            continue
        if m := re.match(r"<\.\.\. \w+ resumed>(.*)", rest):
            rest = begun.pop(tid, "") + m[1]
        m = re.match(r"(\w+)\((.*)\)\s+= (-?\d+)", rest)
        if m is None or (m[3].startswith("-") and '"/mark/' not in m[2]):
            continue
        paths = []
        at = r'(?:(?:AT_FDCWD|\d+)(?:<([^>]*)>)?, )?("(?:[^"\\]|\\.)*")'
        for base, name in re.findall(at, m[2]):
            paths.append(Path(base or cwd, ast.literal_eval(name)))
        yield tid, m[1], paths, m[2]


def effects(log: Path, cwd: Path):
    """(thread, "put" | "take" | "mark", path) of each change to a file, or
    ("dir") to a directory."""
    for tid, call, paths, args in syscalls(log, cwd):
        if paths and str(paths[0]).startswith("/mark/"):
            yield tid, "mark", paths[0]
        elif call in ("openat", "open", "creat"):
            if call == "creat" or re.search(r"O_(WRONLY|RDWR|CREAT|TRUNC)", args):
                yield tid, "put", paths[0]
        elif call.startswith("rename"):
            yield tid, "take", paths[0]
            yield tid, "put", paths[1]
        elif call in ("mkdir", "mkdirat", "rmdir") or "AT_REMOVEDIR" in args:
            yield tid, "dir", paths[0]
        elif call.startswith("unlink"):
            yield tid, "take", paths[0]
        elif call in ("link", "linkat", "symlink", "symlinkat"):
            yield tid, "put", paths[1]
        elif not call.endswith(("stat", "statat", "statx")):
            raise SystemExit(f"{call} is not accounted for: {args}")


def declared(runs, env, path: Path):
    """The declared paths ``path`` is or, for a directory of working files,
    lies in: (name, bindings)."""
    for name, e in runs.step.paths.items():
        for p in (path, path.parent):
            if p == path or name.endswith("rowgroups"):
                m = e.bind(env).match(str(p))
                if m is not None:
                    yield name, dict(m.bindings)
                    break


def audit(log: Path, cwd: Path) -> Counter:
    env = {"root": str(cwd / "releases"), "release": RELEASE}
    seen: Counter = Counter()
    on: dict[str, int] = {}  # the chunk each worker thread is on
    main, over = None, False
    taken: dict[str, int] = {}
    moves: dict[str, set] = {name: set() for name in SETS}
    for tid, what, path in effects(log, cwd):
        if what == "mark":
            _, _, kind, *n = path.parts
            if kind == "split":
                main = tid
            elif kind == "begin":
                on[tid] = int(n[0])
            elif kind == "end":
                del on[tid]
            elif kind == "route":
                over = True  # the split is done: `route` tidies up, one thread
            continue
        inside = path.is_relative_to(cwd / "releases")
        if main is None or over or not inside or path.parent.name == "dump":
            continue
        if what == "dir":
            seen["directories made or removed"] += 1
            continue
        if tid == main:
            found = list(declared(COLLECT, env, path))
            if path.name == "split.done":
                continue
            assert found, f"the collecting thread did {what} {path}: not declared"
            ((name, b),) = found
            which = name.split("_")[0]
            if what == "take":
                taken[which] = b.get("chunk", taken.get(which))
            elif f"{which}_number" in b:
                moves[which].add((taken[which], b[f"{which}_number"]))
            seen[f"collect: {what}"] += 1
        else:
            final = path
            if path.parent.name == "claims_refs" and path.suffix == ".tmp":
                # Not declared: nothing says "a temporary name of an open output".
                final = path.with_suffix(".parquet")
                seen["  of these, an open output's temporary name"] += 1
            found = list(declared(WRITE, env, final))
            assert found, f"a worker did {what} {path}: not declared"
            ((name, b),) = found
            at = {on[tid]} if tid in on else set(on.values())
            chunk = re.search(r"chunk_(\d+)", str(path))
            if chunk is not None:
                assert int(chunk[1]) in at, f"on chunk {at}: {what} {path}"
            else:
                assert name.endswith("_refs"), path
            passing = name not in WRITE.outputs
            seen[f"write: {what} {'a passing file' if passing else 'an output'}"] += 1
            if tid not in on:
                seen["  of these, by threads of a library's own"] += 1
    for which, pairs in moves.items():
        chunks, numbers = zip(*pairs, strict=True)
        assert len(set(chunks)) == len(set(numbers)) == len(pairs), which
        print(f"  {which}: chunk -> number {dict(sorted(pairs))}")
    return seen


def relations() -> None:
    data = [*SETS.values()]
    existing = data
    chunk = Differ("chunk")
    apart = [Differ(f"{name}_number") for name in SETS]

    def say(what, found):
        kinds = Counter(f"{c.first} x {c.second} {c.certainty}" for c in found)
        print(f"{what}: {', '.join(sorted(kinds)) or 'nothing'}")

    say("write, two chunks", WRITE.crossings(existing=existing))
    say(
        "write, two chunks whose first entities differ too",
        between(WRITE, WRITE, chunk, Differ("first"), existing=existing),
    )
    say("collect, two chunks", COLLECT.crossings(existing=existing))
    say(
        "collect, two chunks whose numbers differ too",
        between(COLLECT, COLLECT, chunk, *apart, existing=existing),
    )
    say("write one, collect another", between(WRITE, COLLECT, chunk, existing=existing))
    both = between(WRITE, COLLECT, Same("chunk"), existing=existing)
    print(f"write and collect one chunk: {len(both)} crossings")
    say("keep, two keys", KEEP.crossings())


def main(checkout: Path) -> None:
    relations()
    python = checkout / ".venv/bin/python"
    with tempfile.TemporaryDirectory() as tmp:
        cwd = Path(tmp).resolve()
        (cwd / "worker.py").write_text(WORKER)

        def run(d: str, *job: str, trace: bool, code: int = 0) -> Path:
            at = cwd / d
            at.mkdir(exist_ok=True)
            log = cwd / f"{d}-{job[0]}.strace"
            args = [str(python), str(cwd / "worker.py"), str(checkout)]
            args += [str(HERE.parent), *job]
            if trace:
                how = ["-f", "-y", "-s", "4096", "-e", f"trace={CALLS}", "-o", str(log)]
                args = ["strace", *how, *args]
            env = {"PATH": "/usr/bin:/bin", "HF_HUB_OFFLINE": "1"}
            env |= {"WIKIDATA_RELEASE": RELEASE, "HOME": str(cwd)}
            p = subprocess.run(args, cwd=at, env=env, capture_output=True, text=True)
            if p.returncode != code:
                raise SystemExit(f"{job}: exit {p.returncode}\n{p.stdout}{p.stderr}")
            print("\n".join(x for x in p.stdout.splitlines() if "stale" in x))
            return log

        # chunk 3 loses its scholarly part, 4 a claims file, and 2 gains a part
        print("split, killed with two chunks of five collected")
        crashed = run("a", "crash", "bmsbb", trace=True, code=3)
        for k, n in audit(crashed, cwd / "a").items():
            print(f"  {k}: {n}")
        print("split again, on a dump whose last three chunks changed")
        again = run("a", "split", "bmbmx", trace=True)
        for k, n in audit(again, cwd / "a").items():
            print(f"  {k}: {n}")
        run("b", "split", "bmbmx", trace=False)

        def tree(d):
            files = (p for p in (cwd / d / "releases").rglob("*") if p.is_file())
            return {str(p.relative_to(cwd / d)): p.read_bytes() for p in files}

        a, b = tree("a"), tree("b")
        assert b.keys() <= a.keys(), b.keys() - a.keys()
        differ = [k for k in b if a[k] != b[k]]
        stale = sorted(a.keys() - b.keys())
        assert all("claims_refs" in k for k in stale), stale
        print(f"against a split never killed: {len(b)} files, {differ} differ")
        print(f"  and {len(stale)} stale: {stale}")
        run("c", "replace", trace=False)


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())

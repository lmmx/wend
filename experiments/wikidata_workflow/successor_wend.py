"""Wikidata-PQ workflow on ``data-steps-model`` (``origin/claude/data-steps-model@7cbd42d8``).

Imports ``_vendor_data_steps`` (a verbatim snapshot of
``src/wend/_experimental/data_steps.py@7cbd42d8`` with only relative imports
rewritten to ``wend.*``), leaving ``src/wend/`` untouched on this branch.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from wend import (
    Absent,
    Differ,
    Exists,
    File,
    P,
    Param,
    Readable,
    Segment,
    Step,
    T,
    Writable,
)

from ._vendor_data_steps import (
    History,
    Receipt,
    Runs,
    UnsettledError,
)
from .fixtures import (
    ALL_TABLES,
    LANGUAGES,
    PARTITION_COLS,
    SITES,
    UNSPLIT_KEY,
    cleanup_routed,
    execute_build_claims_labels,
    execute_compact_group,
    execute_move_part,
    execute_partition_chunk,
    execute_sort_labels,
    execute_write_chunk,
    make_chunk_entities,
    set_dir_name,
)


SETS = ("main", "scholar")

# Parameters
release = Param("release", type=str)
chunk = Param("chunk", type=int)
num = Param("num", type=int)
first = Param("first", type=int)
last = Param("last", type=int)
rows = Param("rows", type=int)
first_qid = Param("first_qid", type=int)
last_qid = Param("last_qid", type=int)
table = Segment("table", choices=ALL_TABLES)
ext = Param("ext", choices=("parquet", "json"))
passing = Param("passing", choices=("tmp", "json.tmp"))
key = Segment("key", choices=tuple(sorted({*LANGUAGES, *SITES, UNSPLIT_KEY})))
NUMBER = {s: Param(f"{s}_number", type=int) for s in SETS}


class SetLayout:
    """Symbolic file families for one set under ``releases/{release}[-scholar]``."""

    def __init__(self, name: str) -> None:
        self.name = name
        rel_dir = release if name == "main" else T(t"{release}-scholar")
        root = P(Param("work")) / "releases" / rel_dir
        data = root / "data"
        routed = data / "routed"
        n_param = NUMBER[name]

        self.root = root
        self.data = data

        # Stage (a): routing and sequential numbering
        part = routed / T(t"chunk_{chunk:d}.parquet")
        tables = routed / table / T(t"chunk_{chunk:d}.{ext}")
        self.part = part.ensures(File, Exists)
        self.tables = tables.ensures(File, Exists)
        self.part_tmp = (routed / T(t"chunk_{chunk:d}.tmp")).ensures(Absent)
        self.table_tmp = (routed / table / T(t"chunk_{chunk:d}.{passing}")).ensures(Absent)
        refs = T(t"{rows:d}-Q{first_qid:d}-Q{last_qid:d}.parquet")
        self.refs = (root / "claims_refs" / refs).ensures(File, Exists)

        self.taken = part.requires(File, Exists).ensures(Absent)
        self.taken_tables = tables.requires(File, Exists).ensures(Absent)
        self.placed = (data / T(t"chunk_{n_param:d}.parquet")).ensures(File, Exists)
        self.placed_tables = (data / table / T(t"chunk_{n_param:d}.{ext}")).ensures(File, Exists)
        self.manifest = (data / "manifest.jsonl").requires(Writable)

        # Stage (b): partitioning, audit sidecars, quarantine, state
        self.part_in = (data / T(t"chunk_{num:d}.parquet")).requires(File, Exists, Readable)
        self.table_in = (data / table / T(t"chunk_{num:d}.{ext}")).requires(File, Exists, Readable)
        self.partition = (root / "partitions" / table / key / T(t"chunk_{num:d}.parquet")).ensures(File, Exists)
        self.audit = (root / "audit" / table / T(t"chunk_{num:d}.parquet")).ensures(File, Exists)
        self.quarantine = (root / "quarantine" / T(t"chunk_{num:d}.parquet")).ensures(File, Exists)
        self.state = (root / "state" / T(t"chunk_{num:d}.jsonl")).ensures(File, Exists)

        # Stage (c): group compaction
        # Gap: a group compacts chunks [first..last], not every chunk in the key
        # directory. Without `partial`, exit checks demand every chunk be named;
        # with `partial`, `gather` refuses outputs and downstream consumers.
        self.compact_in = (root / "partitions" / table / key / T(t"chunk_{num:d}.parquet")).requires(
            File, Exists, Readable
        )
        self.compact_out = (
            root / "compact" / "out" / table / key / T(t"chunks-{first:05d}-{last:05d}.parquet")
        ).ensures(File, Exists)
        self.compact_manifest = (root / "compact" / "out" / table / "manifest.jsonl").requires(Writable)

        # Stage (d): sorted labels and cross-set claims_labels
        self.hub_labels_out = (root / "hub" / "labels" / key / "part-0-of-1.parquet").ensures(File, Exists)
        self.hub_labels_in = (root / "hub" / "labels" / key / "part-0-of-1.parquet").requires(
            File, Exists, Readable
        )
        self.sort_ledger = (root / "state" / "sort.jsonl").requires(Writable)

    def of(self, *names: str) -> dict[str, Any]:
        return {f"{self.name}_{n}": getattr(self, n) for n in names}


LAYOUT = {s: SetLayout(s) for s in SETS}

# Stage (a) Runs
WRITE_PORTS = ("part", "tables", "part_tmp", "table_tmp", "refs")
MOVE_PORTS = ("taken", "taken_tables", "placed", "placed_tables", "manifest")

write_runs = Runs(
    Step({k: e for s in SETS for k, e in LAYOUT[s].of(*WRITE_PORTS).items()}),
    key=["release", "chunk"],
    open=["table", "ext", "passing", "rows", "first_qid", "last_qid"],
    optional=[f"{s}_part" for s in SETS],
)

move_runs = Runs(
    Step({k: e for s in SETS for k, e in LAYOUT[s].of(*MOVE_PORTS).items()}),
    key=["release", "chunk"],
    open=["table", "ext", *(n.name for n in NUMBER.values())],
    optional=[f"{s}_taken" for s in SETS],
)

# Stage (b) Runs (one per set, since main and scholar are numbered independently)
PARTITION_RUNS = {
    s: Runs(
        Step(
            part_in=LAYOUT[s].part_in,
            table_in=LAYOUT[s].table_in,
            partition=LAYOUT[s].partition,
            audit=LAYOUT[s].audit,
            quarantine=LAYOUT[s].quarantine,
            state=LAYOUT[s].state,
        ),
        key=["release", "num"],
        open=["table", "key", "ext"],
        optional=["quarantine"],
    )
    for s in SETS
}

# Stage (c) Runs (demonstrates the partial-input tension directly)
COMPACT_RUNS = {
    s: Runs(
        Step(
            src=LAYOUT[s].compact_in,
            out=LAYOUT[s].compact_out,
            manifest=LAYOUT[s].compact_manifest,
        ),
        key=["release", "table", "first", "last"],
        open=["key", "num"],
        partial=["src"],
    )
    for s in SETS
}

# Stage (d) Runs: sort_labels per set, then claims_labels reading both sets' labels
SORT_LABELS_RUNS = {
    s: Runs(
        Step(
            out=LAYOUT[s].hub_labels_out,
            ledger=LAYOUT[s].sort_ledger,
        ),
        key=["release"],
        open=["key"],
    )
    for s in SETS
}

CLAIMS_LABELS_RUNS = Runs(
    Step(
        main_labels=LAYOUT["main"].hub_labels_in,
        scholar_labels=LAYOUT["scholar"].hub_labels_in,
        out=(
            P(Param("work")) / "releases" / release / "hub" / "claims_labels" / key / "part-0-of-1.parquet"
        ).ensures(File, Exists),
        ledger=LAYOUT["main"].sort_ledger,
    ),
    key=["release"],
    open=["key"],
)


def _parse_refs_name(name: str) -> tuple[int, int, int]:
    # "{rows}-Q{first}-Q{last}.parquet"
    stem = name.removesuffix(".parquet")
    rows_s, first_q, last_q = stem.split("-")
    return int(rows_s), int(first_q[1:]), int(last_q[1:])


def plan_static() -> dict[str, Any]:
    """Static cross-run analysis via ``Runs.crossings()`` and ``Runs.retry()``."""
    starts = [Differ("first_qid"), Differ("last_qid"), Differ("rows")]
    counts = [Differ(n.name) for n in NUMBER.values()]
    summary: dict[str, Any] = {}
    for label, c in (
        ("write_crossings_bare", write_runs.crossings()),
        ("write_crossings_disjoint_refs", write_runs.crossings(assuming=starts)),
        ("move_crossings_bare", move_runs.crossings()),
        ("move_crossings_disjoint_numbers", move_runs.crossings(assuming=counts)),
        ("write_vs_move_diff_chunk", write_runs.crossings(move_runs, Differ("chunk"))),
    ):
        summary[label] = {
            "apart": c.apart,
            "links": sorted({f"{x.first}, {x.second}" for x in c.links}),
            "assumptions": sorted(c.assumptions),
        }
    summary["move_retry"] = sorted({x.second for x in move_runs.retry().links})
    return summary


def _run_write(
    history: History,
    work_root: Path,
    release_id: str,
    chunk_idx: int,
    entities: list[dict[str, Any]],
) -> tuple[Receipt, dict[str, Any]]:
    main_root = work_root / "releases" / set_dir_name(release_id, "main")
    scholar_root = work_root / "releases" / set_dir_name(release_id, "scholar")
    entry_meta: dict[str, Any] = {}
    with write_runs.enter(work=work_root, release=release_id, chunk=chunk_idx, history=history) as run:
        entry_meta = execute_write_chunk(chunk_idx, entities, main_root, scholar_root)
        for s in SETS:
            if entry_meta[s] is None:
                continue
            run.at(LAYOUT[s].part)
            for tbl, e in entry_meta[s]["tables"]:
                run.at(LAYOUT[s].tables, table=tbl, ext=e)
            if entry_meta[s]["refs_file"] is not None:
                r_n, fq, lq = _parse_refs_name(entry_meta[s]["refs_file"])
                run.at(LAYOUT[s].refs, rows=r_n, first_qid=fq, last_qid=lq)
    return run.receipt, entry_meta


def _run_move(
    history: History,
    work_root: Path,
    release_id: str,
    chunk_idx: int,
    written: Receipt,
    entry_meta: dict[str, Any],
    numbers: dict[str, int],
) -> Receipt:
    # Check standing of the write receipt for the ports `move` consumes
    # (tolerate retries of this move). Gap: History.since() has no port-filter
    # argument, so unrelated unowned ports (claims_refs) trigger false-alarm
    # doubts even when a sealed sibling run wrote disjoint concrete files.
    consumed_ports = {f"{s}_{p}" for s in SETS for p in ("part", "tables")}
    again = False
    for d in history.since(written).doubts:
        if d.port not in consumed_ports:
            continue
        if d.by.runs is not move_runs or d.by.bindings != written.bindings:
            raise UnsettledError(f"{d.by!r} may have changed what {written.run!r} wrote")
        again = True

    with move_runs.enter(work=work_root, release=release_id, chunk=chunk_idx, history=history) as run:
        for s in SETS:
            if entry_meta[s] is None:
                continue
            n_val = numbers[s]
            n_kw = {NUMBER[s].name: n_val}
            set_root = work_root / "releases" / set_dir_name(release_id, s)
            # Name taken sources if still present (or first attempt); else keep placed on retry.
            for o in written.all(LAYOUT[s].tables):
                b = {"table": o.bindings["table"], "ext": o.bindings["ext"]}
                if o.path.exists() or not again:
                    run.at(LAYOUT[s].taken_tables, **b)
                    run.at(LAYOUT[s].placed_tables, **b, **n_kw)
                else:
                    run.keep(LAYOUT[s].placed_tables, **b, **n_kw)
            for o in written.all(LAYOUT[s].part):
                if o.path.exists() or not again:
                    run.at(LAYOUT[s].taken)
                    run.at(LAYOUT[s].placed, **n_kw)
                else:
                    run.keep(LAYOUT[s].placed, **n_kw)
                execute_move_part(set_root, chunk_idx, n_val, entry_meta[s])
                # Record manifest write explicitly (shared append-only file).
                _ = run[LAYOUT[s].manifest]
    return run.receipt


def _run_partition(
    history: History,
    work_root: Path,
    release_id: str,
    set_name: str,
    num_idx: int,
    entry_meta: dict[str, Any],
) -> Receipt:
    set_root = work_root / "releases" / set_dir_name(release_id, set_name)
    runs_def = PARTITION_RUNS[set_name]
    layout = LAYOUT[set_name]
    with runs_def.enter(work=work_root, release=release_id, num=num_idx, history=history) as run:
        _ = run[layout.part_in]
        for tbl, e in entry_meta["tables"]:
            run.at(layout.table_in, table=tbl, ext=e)
        res = execute_partition_chunk(set_root, num_idx, meta=entry_meta)
        for tbl, parts in res["partitions"].items():
            for k, _ in parts:
                run.at(layout.partition, table=tbl, key=k)
            run.at(layout.audit, table=tbl)
        if res["quarantine"] is not None:
            run.at(layout.quarantine)
        _ = run[layout.state]
    return run.receipt


def _run_compact(
    history: History,
    work_root: Path,
    release_id: str,
    set_name: str,
    tbl: str,
    g_first: int,
    g_last: int,
    last_c: int,
    part_receipts: dict[int, Receipt],
) -> Receipt:
    set_root = work_root / "releases" / set_dir_name(release_id, set_name)
    runs_def = COMPACT_RUNS[set_name]
    layout = LAYOUT[set_name]
    with runs_def.enter(
        work=work_root,
        release=release_id,
        table=tbl,
        first=g_first,
        last=g_last,
        history=history,
    ) as run:
        # Name the exact partition inputs belonging to this group's chunk range.
        key_files: dict[str, list[Path]] = {}
        for c in range(g_first, g_last + 1):
            for o in part_receipts[c].all(layout.partition):
                if o.bindings["table"] == tbl:
                    k = o.bindings["key"]
                    run.at(layout.compact_in, key=k, num=c)
                    key_files.setdefault(k, []).append(o.path)
        res = execute_compact_group(set_root, tbl, g_first, g_last, last_c, key_files=key_files)
        for k, _ in res["files"]:
            run.at(layout.compact_out, key=k)
        _ = run[layout.compact_manifest]
    return run.receipt


def _run_sort_labels(
    history: History,
    work_root: Path,
    release_id: str,
    set_name: str,
) -> Receipt:
    set_root = work_root / "releases" / set_dir_name(release_id, set_name)
    runs_def = SORT_LABELS_RUNS[set_name]
    layout = LAYOUT[set_name]
    with runs_def.enter(work=work_root, release=release_id, history=history) as run:
        written = execute_sort_labels(set_root)
        for lang, _ in written:
            run.at(layout.hub_labels_out, key=lang)
        _ = run[layout.sort_ledger]
    return run.receipt


def _run_claims_labels(
    history: History,
    work_root: Path,
    release_id: str,
    *,
    require_gather: bool = True,
) -> Receipt:
    main_root = work_root / "releases" / set_dir_name(release_id, "main")
    scholar_root = work_root / "releases" / set_dir_name(release_id, "scholar")
    if require_gather:
        # Cross-set gate via History.gather: refuses if either set's sort_labels
        # was never entered, aborted, left unverified files, or has doubts.
        key_env = [{"work": work_root, "release": release_id}]
        main_whole = history.gather(SORT_LABELS_RUNS["main"], LAYOUT["main"].hub_labels_out, of=key_env)
        scholar_whole = history.gather(
            SORT_LABELS_RUNS["scholar"], LAYOUT["scholar"].hub_labels_out, of=key_env
        )
        main_langs = [o.bindings["key"] for o in main_whole]
        scholar_langs = [o.bindings["key"] for o in scholar_whole]
    else:
        main_langs = [p.parent.name for p in sorted((main_root / "hub" / "labels").glob("*/*.parquet"))]
        scholar_langs = [p.parent.name for p in sorted((scholar_root / "hub" / "labels").glob("*/*.parquet"))]

    with CLAIMS_LABELS_RUNS.enter(work=work_root, release=release_id, history=history) as run:
        for lang in main_langs:
            run.at(LAYOUT["main"].hub_labels_in, key=lang)
        for lang in scholar_langs:
            run.at(LAYOUT["scholar"].hub_labels_in, key=lang)
        res = execute_build_claims_labels(main_root, scholar_root)
        out_port = CLAIMS_LABELS_RUNS.step.paths["out"]
        for lang, _ in res["files"]:
            run.at(out_port, key=lang)
        _ = run[LAYOUT["main"].sort_ledger]
    return run.receipt


def run_workflow(
    work_root: Path,
    *,
    release: str,
    chunk_kinds: str,
    group_size: int = 2,
    entities_per_chunk: int = 8,
    build_claims_labels: bool = True,
) -> dict[str, Any]:
    """Execute the full 4-stage workflow under ``data-steps-model`` receipts."""
    history = History()
    main_root = work_root / "releases" / set_dir_name(release, "main")
    scholar_root = work_root / "releases" / set_dir_name(release, "scholar")

    write_receipts: dict[int, tuple[Receipt, dict[str, Any]]] = {}
    for n, kind in enumerate(chunk_kinds):
        entities = make_chunk_entities(n, kind, entities_per_chunk=entities_per_chunk)
        write_receipts[n] = _run_write(history, work_root, release, n, entities)

    numbers = dict.fromkeys(SETS, 0)
    move_receipts: list[Receipt] = []
    numbered_meta: dict[str, list[tuple[int, dict[str, Any]]]] = {s: [] for s in SETS}
    for n, (written, entry_meta) in write_receipts.items():
        mr = _run_move(history, work_root, release, n, written, entry_meta, numbers)
        move_receipts.append(mr)
        for s in SETS:
            if entry_meta[s] is not None:
                numbered_meta[s].append((numbers[s], entry_meta[s]))
                numbers[s] += 1
    cleanup_routed(main_root)
    cleanup_routed(scholar_root)

    part_receipts: dict[str, dict[int, Receipt]] = {s: {} for s in SETS}
    for s in SETS:
        for num_idx, entry_meta in numbered_meta[s]:
            part_receipts[s][num_idx] = _run_partition(history, work_root, release, s, num_idx, entry_meta)

    compact_receipts: dict[str, list[Receipt]] = {s: [] for s in SETS}
    for s in SETS:
        total = numbers[s]
        if total == 0:
            continue
        last_c = total - 1
        groups = [(g_f, min(g_f + group_size - 1, last_c)) for g_f in range(0, total, group_size)]
        for tbl in ALL_TABLES:
            for g_f, g_l in groups:
                cr = _run_compact(history, work_root, release, s, tbl, g_f, g_l, last_c, part_receipts[s])
                compact_receipts[s].append(cr)

    sort_receipts: dict[str, Receipt] = {}
    for s in SETS:
        if numbers[s] > 0:
            sort_receipts[s] = _run_sort_labels(history, work_root, release, s)

    claims_labels_receipt: Receipt | None = None
    if build_claims_labels:
        claims_labels_receipt = _run_claims_labels(history, work_root, release, require_gather=True)

    return {
        "main_root": main_root,
        "scholar_root": scholar_root,
        "numbered_counts": numbers,
        "partition_cols": dict(PARTITION_COLS),
        "history": history,
        "write_receipts": write_receipts,
        "move_receipts": move_receipts,
        "part_receipts": part_receipts,
        "compact_receipts": compact_receipts,
        "sort_receipts": sort_receipts,
        "claims_labels_receipt": claims_labels_receipt,
    }


def probe_gather_after_partial_compact(work_root: Path, release_id: str) -> str:
    """Show the real friction point: ``gather`` refuses outputs of a ``partial`` run."""
    res = run_workflow(work_root, release=release_id, chunk_kinds="bmb", group_size=2)
    history: History = res["history"]
    try:
        history.gather(
            COMPACT_RUNS["main"],
            LAYOUT["main"].compact_out,
            of=[{"work": work_root, "release": release_id, "table": "labels", "first": 0, "last": 1}],
        )
    except UnsettledError as exc:
        return f"{type(exc).__name__}: {exc}"
    return "unexpected-success"

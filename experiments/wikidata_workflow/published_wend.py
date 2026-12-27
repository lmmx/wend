"""Wikidata-PQ workflow using ONLY the published ``wend`` 0.6.1 API on ``origin/master``.

Does NOT import ``wend._experimental``. Every awkward gap encountered on 0.6.1
is kept visible in code comments (and summarized in ``REPORT.md``):

1. Open/data-dependent outputs (``table``, ``ext``, ``key``, ``rows``,
   ``first_qid``, ``last_qid``) cannot be checked/recorded via ``Step(...)()``
   (raises ``MissingBindingError``), so inputs are checked and outputs are
   confirmed one path at a time.
2. ``PathUnion`` is rejected inside ``PathExpr / ...`` and inside ``Tree``
   entries (``TypeError: Cannot use PathUnion as a path``), so supporting
   legacy 4-digit ``chunks-0000-0002.parquet`` alongside 5-digit names requires
   either a separate ``Tree`` entry or ``U(...)`` outside ``Tree``.
3. ``Tree`` has no dependent key domains (``labels`` -> languages,
   ``links`` -> sites, ``claims`` -> ``all``) unless the path template is
   duplicated across separate entries; we declare one shared layout and verify
   the table->domain rule with a helper predicate.
4. No receipts, standing, or ``gather`` exist in 0.6.1: it proves static
   ``EffectGraph`` ordering/conflicts (including the cross-set ``claims_labels``
   dependency!) and validates directory trees, but cannot attest that a rerun
   left no stale files behind or that a family was read whole.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from wend import (
    Differ,
    Dir,
    Exists,
    File,
    Listable,
    P,
    Param,
    Readable,
    Same,
    Segment,
    Step,
    T,
    U,
    Writable,
    relate_runs,
)
from wend.effects import EffectGraph
from wend.errors import MissingBindingError
from wend.schema import Tree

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
)


# ---------------------------------------------------------------------------
# Single-source symbolic path declarations (wend 0.6.1)
# ---------------------------------------------------------------------------

chunk = Param("chunk", type=int)
num = Param("num", type=int)
first = Param("first", type=int)
last = Param("last", type=int)
part_idx = Param("part_idx", type=int)
part_total = Param("part_total", type=int)
rows = Param("rows", type=int)
first_qid = Param("first_qid", type=int)
last_qid = Param("last_qid", type=int)
release = Param("release", type=str)

table = Segment("table", choices=ALL_TABLES)
known_table = Segment("table", choices=(*ALL_TABLES, "claims_labels"))
ext = Segment("ext", choices=("parquet", "json"))
# Gap: wend 0.6.1 cannot attach a table -> allowed-key dependency in one Entry,
# so a single entry unions languages, sites, and UNSPLIT_KEY and checks the pair.
key = Segment("key", choices=tuple(sorted({*LANGUAGES, *SITES, UNSPLIT_KEY})))

VALID_KEYS: dict[str, frozenset[str]] = {
    "labels": frozenset(LANGUAGES),
    "descriptions": frozenset(LANGUAGES),
    "aliases": frozenset(LANGUAGES),
    "links": frozenset(SITES),
    "claims": frozenset({UNSPLIT_KEY}),
    "entities": frozenset({UNSPLIT_KEY}),
    "claims_labels": frozenset(LANGUAGES),
}


class WikidataSet(Tree):
    """One set's directory layout (``releases/{release}`` or ``...-scholar``)."""

    routed_part = File(P("data") / "routed" / T(t"chunk_{chunk:d}.parquet"), many=True, optional=True)
    routed_table = File(P("data") / "routed" / table / T(t"chunk_{chunk:d}.{ext}"), many=True, optional=True)
    numbered_part = File(P("data") / T(t"chunk_{num:d}.parquet"), many=True, optional=True)
    numbered_table = File(P("data") / table / T(t"chunk_{num:d}.{ext}"), many=True, optional=True)
    data_manifest = File(P("data") / "manifest.jsonl", optional=True)

    claims_refs = File(P("claims_refs") / T(t"{rows:d}-Q{first_qid:d}-Q{last_qid:d}.parquet"), many=True, optional=True)

    partition = File(P("partitions") / table / key / T(t"chunk_{chunk:d}.parquet"), many=True, optional=True)
    audit = File(P("audit") / table / T(t"chunk_{chunk:d}.parquet"), many=True, optional=True)
    quarantine = File(P("quarantine") / T(t"chunk_{chunk:d}.parquet"), many=True, optional=True)
    state = File(P("state") / T(t"chunk_{chunk:d}.jsonl"), many=True, optional=True)

    compact_file = File(
        P("compact") / "out" / known_table / key / T(t"chunks-{first:05d}-{last:05d}.parquet"),
        many=True,
        optional=True,
    )
    # Gap: PathUnion cannot be placed inside Tree, so legacy 4-digit names need a second entry.
    compact_legacy = File(
        P("compact") / "out" / known_table / key / T(t"chunks-{first:04d}-{last:04d}.parquet"),
        many=True,
        optional=True,
    )
    compact_manifest = File(P("compact") / "out" / known_table / "manifest.jsonl", many=True, optional=True)

    hub_part = File(
        P("hub") / known_table / key / T(t"part-{part_idx:d}-of-{part_total:d}.parquet"),
        many=True,
        optional=True,
    )
    hub_labels_dir = Dir(P("hub") / "labels", optional=True)
    sort_ledger = File(P("state") / "sort.jsonl", optional=True)


# Outside Tree, PathUnion *does* work for parsing both 5-digit and 4-digit ranges.
COMPACT_ANY_WIDTH = U(
    P("compact") / "out" / known_table / key / T(t"chunks-{first:05d}-{last:05d}.parquet"),
    P("compact") / "out" / known_table / key / T(t"chunks-{first:04d}-{last:04d}.parquet"),
)


def symbolic_sets(work: Any) -> tuple[WikidataSet, WikidataSet]:
    """Symbolic main and scholarly set trees under ``work``."""
    base = P(work) / "releases"
    return WikidataSet(base / release), WikidataSet(base / T(t"{release}-scholar"))


# ---------------------------------------------------------------------------
# Steps and static EffectGraph planning (including cross-set claims_labels)
# ---------------------------------------------------------------------------


def build_steps(work: Any) -> dict[str, Step]:
    main_set, scholar_set = symbolic_sets(work)
    return {
        "write_chunk": Step(
            main_part=main_set.routed_part.ensures(File, Exists),
            main_table=main_set.routed_table.ensures(File, Exists),
            scholar_part=scholar_set.routed_part.ensures(File, Exists),
            scholar_table=scholar_set.routed_table.ensures(File, Exists),
        ),
        "partition_main": Step(
            src=main_set.numbered_part.requires(File, Exists, Readable),
            out=main_set.partition.ensures(File, Exists),
            audit=main_set.audit.ensures(File, Exists),
            quarantine=main_set.quarantine.ensures(File, Exists),
            state=main_set.state.ensures(File, Exists),
        ),
        "compact_main": Step(
            src=main_set.partition.requires(File, Exists, Readable),
            out=main_set.compact_file.ensures(File, Exists),
            manifest=main_set.compact_manifest.requires(Writable),
        ),
        "sort_labels_main": Step(
            src=main_set.compact_file.bind(table="labels").requires(File, Exists, Readable),
            out=main_set.hub_part.bind(table="labels").ensures(File, Exists),
            ledger=main_set.sort_ledger.requires(Writable),
        ),
        "sort_labels_scholar": Step(
            src=scholar_set.compact_file.bind(table="labels").requires(File, Exists, Readable),
            out=scholar_set.hub_part.bind(table="labels").ensures(File, Exists),
            ledger=scholar_set.sort_ledger.requires(Writable),
        ),
        "claims_labels": Step(
            refs=(P(work) / "releases" / release / "claims_refs").requires(Listable),
            main_labels=main_set.hub_labels_dir.requires(Listable),
            scholar_labels=scholar_set.hub_labels_dir.requires(Listable),
            out=main_set.hub_part.bind(table="claims_labels").ensures(File, Exists),
            ledger=main_set.sort_ledger.requires(Writable),
        ),
    }


def plan_cross_set(work: Path, release_id: str) -> EffectGraph:
    """Relate ``sort_labels_main``, ``sort_labels_scholar``, and ``claims_labels``.

    Demonstrates that ``wend`` 0.6.1 derives the cross-set ordering:
    ``claims_labels`` cannot start before *both* ``sort_labels_main`` and
    ``sort_labels_scholar`` finish writing ``hub/labels``.
    """
    main_set, scholar_set = symbolic_sets(work)
    rel = release_id
    runs = {
        "sort_labels_main": Step(
            out=(main_set.hub_labels_dir / key / "part-0-of-1.parquet").bind(release=rel).ensures(File, Exists),
        ),
        "sort_labels_scholar": Step(
            out=(scholar_set.hub_labels_dir / key / "part-0-of-1.parquet").bind(release=rel).ensures(File, Exists),
        ),
        "claims_labels": Step(
            main_labels=main_set.hub_labels_dir.bind(release=rel).requires(Listable),
            scholar_labels=scholar_set.hub_labels_dir.bind(release=rel).requires(Listable),
            out=(P(work) / "releases" / rel / "hub" / "claims_labels" / key / "part-0-of-1.parquet").ensures(File, Exists),
        ),
    }
    return EffectGraph(runs, shared=False, existing=[work, work / "releases"])


def plan_chunk_compaction(set_root: Path, table_name: str, groups: list[tuple[int, int]]) -> EffectGraph:
    """Build an ``EffectGraph`` for compaction groups on ``table_name``."""
    tree = WikidataSet(set_root)
    runs: dict[str, Step] = {}
    for g_first, g_last in groups:
        name = f"compact {table_name} {g_first:05d}-{g_last:05d}"
        runs[name] = Step(
            out=tree.compact_file.bind(table=table_name, first=g_first, last=g_last).ensures(File, Exists),
        )
    return EffectGraph(runs, shared=False, existing=[set_root])


def check_static_disjointness() -> dict[str, str]:
    """Check static path relations via ``wend.relate_runs`` (0.6.1)."""
    main_set, scholar_set = symbolic_sets(Param("work"))
    r_routed_same = relate_runs(
        main_set.routed_table,
        main_set.routed_table,
        Same("work", "release", "table", "ext"),
        Differ("chunk"),
    )
    r_sets = relate_runs(
        main_set.routed_part,
        scholar_set.routed_part,
        Same("work", "release"),
    )
    r_compact_diff_first = relate_runs(
        main_set.compact_file,
        main_set.compact_file,
        Same("work", "release", "table", "key"),
        Differ("first"),
    )
    # Gap: semantic range overlap between chunks-00000-00002 and chunks-00002-00004
    # is path-disjoint, so relate_runs reports "never".
    r_compact_width = relate_runs(
        main_set.compact_file,
        main_set.compact_legacy,
        Same("work", "release", "table", "key"),
    )
    return {
        "routed_different_chunk": r_routed_same.same,
        "main_vs_scholar_routed": r_sets.same,
        "compact_different_first": r_compact_diff_first.same,
        "compact_5digit_vs_4digit": r_compact_width.same,
    }


def open_output_gap_probe(set_root: Path) -> str:
    """Demonstrate gap #1: entering ``Step`` with open outputs fails in 0.6.1."""
    tree = WikidataSet(set_root)
    src = set_root / "data" / "chunk_0.parquet"
    src.parent.mkdir(parents=True, exist_ok=True)
    src.touch()
    step = Step(
        src=tree.numbered_part.bind(num=0).requires(File, Exists),
        out=tree.partition.bind(chunk=0).ensures(File, Exists),
    )
    try:
        with step():
            pass
    except MissingBindingError as exc:
        return f"{type(exc).__name__}: {exc}"
    return "unexpected-success"


# ---------------------------------------------------------------------------
# Discovery and validation
# ---------------------------------------------------------------------------


def discover_partitions(set_root: Path) -> Iterator[tuple[str, str, int, Path]]:
    tree = WikidataSet(set_root)
    for m in tree.partition.glob():
        tbl, k, c = m["table"], m["key"], m["chunk"]
        if k in VALID_KEYS[tbl]:
            yield (tbl, k, c, m.path)


def rebase_lenses(old_root: Path, new_root: Path) -> dict[str, Any]:
    """Return per-entry ``Lens`` objects using ``Tree.lenses()`` (no ``getattr`` loop)."""
    return WikidataSet(old_root).lenses(new_root)


def validate_set(set_root: Path, *, inspect_stray: bool = False) -> dict[str, list[str]]:
    """Validate via ``Tree.validate()`` plus semantic checks wend cannot express.

    With ``inspect_stray=True``, nested invalid files inside stray directories
    (such as ``partitions/labels/ZZ/chunk_0.parquet`` and
    ``quarantine/chunk_00.parquet``) are reported via ``misfiled`` problems
    carrying structured ``expr`` and ``bindings``.
    """
    tree = WikidataSet(set_root)
    report = tree.validate(inspect_stray=inspect_stray)
    stray = [Path(p.path).relative_to(set_root).as_posix() for p in report.problems if p.kind == "extra"]
    misfiled = [Path(p.path).relative_to(set_root).as_posix() for p in report.problems if p.kind == "misfiled"]

    # Check domain-coupled table/key validity (gap: Tree entry unions domains)
    bad_domain: list[str] = []
    for m in tree.partition.glob():
        if m["key"] not in VALID_KEYS[m["table"]]:
            bad_domain.append(Path(m.path).relative_to(set_root).as_posix())
    for m in tree.compact_file.glob():
        if m["key"] not in VALID_KEYS[m["table"]]:
            bad_domain.append(Path(m.path).relative_to(set_root).as_posix())

    # Check semantic range invariants (first <= last, overlaps, width mismatch)
    overlaps: list[str] = []
    inverted: list[str] = []
    width_mismatch: list[str] = []
    by_tk: dict[tuple[str, str], list[tuple[int, int, int]]] = defaultdict(list)
    for m in tree.compact_file.glob():
        f_i, l_i = m["first"], m["last"]
        if f_i > l_i:
            inverted.append(Path(m.path).relative_to(set_root).as_posix())
        by_tk[(m["table"], m["key"])].append((f_i, l_i, 5))
    for m in tree.compact_legacy.glob():
        f_i, l_i = m["first"], m["last"]
        if f_i > l_i:
            inverted.append(Path(m.path).relative_to(set_root).as_posix())
        by_tk[(m["table"], m["key"])].append((f_i, l_i, 4))
    for (tbl, k), items in sorted(by_tk.items()):
        widths = {w for _, _, w in items}
        if len(widths) > 1:
            width_mismatch.append(f"{tbl}/{k}: widths={sorted(widths)}")
        ordered = sorted(items)
        for a, b in zip(ordered, ordered[1:]):
            if b[0] <= a[1]:
                overlaps.append(f"{tbl}/{k}: [{a[0]},{a[1]}] overlaps [{b[0]},{b[1]}]")

    # Partial-rerun gap check: partitions without audit sidecar
    part_chunks = {(m["table"], m["chunk"]) for m in tree.partition.glob()}
    audit_chunks = {(m["table"], m["chunk"]) for m in tree.audit.glob()}
    missing_audits = sorted(f"{t}/chunk_{c}" for t, c in (part_chunks - audit_chunks))

    out = {
        "stray": sorted(stray),
        "bad_domain": sorted(bad_domain),
        "inverted": sorted(inverted),
        "overlaps": overlaps,
        "width_mismatch": width_mismatch,
        "missing_audits": missing_audits,
    }
    if inspect_stray:
        out["misfiled"] = sorted(misfiled)
    return out


# ---------------------------------------------------------------------------
# End-to-end execution
# ---------------------------------------------------------------------------


def run_workflow(
    work_root: Path,
    *,
    release: str,
    chunk_kinds: str,
    group_size: int = 2,
    entities_per_chunk: int = 8,
    build_claims_labels: bool = True,
) -> dict[str, Any]:
    """Execute the full 4-stage workflow using published ``wend`` 0.6.1."""
    base = P(work_root) / "releases"
    main_root = Path(str((base / release).resolve(release=release)))
    scholar_root = Path(str((base / T(t"{release}-scholar")).resolve(release=release)))
    trees = {"main": WikidataSet(main_root), "scholar": WikidataSet(scholar_root)}
    roots = {"main": main_root, "scholar": scholar_root}

    # Plan cross-set order statically before running claims_labels.
    graph = plan_cross_set(work_root, release)
    order = graph.order()

    # Stage (a): write_chunk + _move_part (confirm each written path by hand; gap #1)
    numbered_counts = {"main": 0, "scholar": 0}
    routed_meta: dict[str, list[tuple[int, dict[str, Any]]]] = {"main": [], "scholar": []}
    for n, kind in enumerate(chunk_kinds):
        entities = make_chunk_entities(n, kind, entities_per_chunk=entities_per_chunk)
        entry = execute_write_chunk(n, entities, main_root, scholar_root)
        for s in ("main", "scholar"):
            if entry[s] is None:
                continue
            trees[s].routed_part.confirm(chunk=n)
            for tbl, e in entry[s]["tables"]:
                trees[s].routed_table.confirm(table=tbl, chunk=n, ext=e)
            num_idx = numbered_counts[s]
            execute_move_part(roots[s], n, num_idx, entry[s])
            trees[s].numbered_part.confirm(num=num_idx)
            for tbl, e in entry[s]["tables"]:
                trees[s].numbered_table.confirm(table=tbl, num=num_idx, ext=e)
            routed_meta[s].append((num_idx, entry[s]))
            numbered_counts[s] += 1
    for s in ("main", "scholar"):
        cleanup_routed(roots[s])

    # Stage (b): partitioning + audit + quarantine + state
    for s in ("main", "scholar"):
        for num_idx, meta in routed_meta[s]:
            trees[s].numbered_part.check(num=num_idx)
            res = execute_partition_chunk(roots[s], num_idx, meta=meta)
            for tbl, parts in res["partitions"].items():
                for k, _ in parts:
                    trees[s].partition.confirm(table=tbl, key=k, chunk=num_idx)
                trees[s].audit.confirm(table=tbl, chunk=num_idx)
            if res["quarantine"] is not None:
                trees[s].quarantine.confirm(chunk=num_idx)
            trees[s].state.confirm(chunk=num_idx)

    # Stage (c): group compaction
    for s in ("main", "scholar"):
        total = numbered_counts[s]
        if total == 0:
            continue
        last_c = total - 1
        groups = [(g_f, min(g_f + group_size - 1, last_c)) for g_f in range(0, total, group_size)]
        for tbl in ALL_TABLES:
            for g_f, g_l in groups:
                res = execute_compact_group(roots[s], tbl, g_f, g_l, last_c)
                for k, _ in res["files"]:
                    trees[s].compact_file.confirm(table=tbl, key=k, first=g_f, last=g_l)
                trees[s].compact_manifest.confirm(table=tbl)

    # Stage (d): execute cross-set stage in EffectGraph-derived order
    for step_name in order:
        if step_name == "sort_labels_main" and numbered_counts["main"] > 0:
            execute_sort_labels(main_root)
        elif step_name == "sort_labels_scholar" and numbered_counts["scholar"] > 0:
            execute_sort_labels(scholar_root)
        elif step_name == "claims_labels" and build_claims_labels:
            execute_build_claims_labels(main_root, scholar_root)

    return {
        "main_root": main_root,
        "scholar_root": scholar_root,
        "numbered_counts": numbered_counts,
        "partition_cols": dict(PARTITION_COLS),
        "cross_set_order": order,
    }

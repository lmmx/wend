"""Faithful pathlib + regex + glob implementation mirroring ``lmmx/wikidata-pq``.

Written to be *correct*, not to lose: every ``parse_*`` function re-formats
its parsed key to reject wrong zero-padding, unknown tables/extensions,
out-of-range chunk indexes, and stray files (matching the fairness standard of
``examples/taxi/baseline.py``).
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from collections.abc import Iterator
from pathlib import Path
from typing import Any, NamedTuple

from .fixtures import (
    ALL_TABLES,
    LANGUAGES,
    PARTITION_COLS,
    SITES,
    UNSPLIT_KEY,
    chunk_range_name,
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


# ---------------------------------------------------------------------------
# Path declarations: f-strings, regexes, globs (intentionally mirroring how
# wikidata-pq spells each convention across config/dump/state/compact/cross_run)
# ---------------------------------------------------------------------------

# Regexes
ROUTED_PART_RE = re.compile(r"^data/routed/chunk_(\d+)\.parquet$")
ROUTED_TABLE_RE = re.compile(r"^data/routed/([a-z_]+)/chunk_(\d+)\.(parquet|json)$")
NUMBERED_PART_RE = re.compile(r"^data/chunk_(\d+)\.parquet$")
NUMBERED_TABLE_RE = re.compile(r"^data/([a-z_]+)/chunk_(\d+)\.(parquet|json)$")
CLAIMS_REFS_RE = re.compile(r"^claims_refs/(\d+)-(Q\d+)-(Q\d+)\.parquet$")
PARTITION_RE = re.compile(r"^partitions/([a-z_]+)/([a-z0-9]+)/chunk_(\d+)\.parquet$")
AUDIT_RE = re.compile(r"^audit/([a-z_]+)/chunk_(\d+)\.parquet$")
QUARANTINE_RE = re.compile(r"^quarantine/chunk_(\d+)\.parquet$")
STATE_RE = re.compile(r"^state/chunk_(\d+)\.jsonl$")
COMPACT_RE = re.compile(r"^compact/out/([a-z_]+)/([a-z0-9]+)/chunks-(\d+)-(\d+)\.parquet$")
COMPACT_LEGACY_RE = re.compile(r"^([^/]+)/chunks-(\d+)-(\d+)\.parquet$")
HUB_PART_RE = re.compile(r"^hub/([a-z_]+)/([a-z0-9]+)/part-(\d+)-of-(\d+)\.parquet$")
MANIFEST_RE = re.compile(r"^(data|compact/out/[a-z_]+)/manifest\.jsonl$")
SORT_LEDGER_RE = re.compile(r"^state/sort\.jsonl$")

# Globs
ROUTED_PART_GLOB = "data/routed/chunk_*.parquet"
ROUTED_TABLE_GLOB = "data/routed/*/chunk_*.*"
NUMBERED_PART_GLOB = "data/chunk_*.parquet"
NUMBERED_TABLE_GLOB = "data/*/chunk_*.*"
CLAIMS_REFS_GLOB = "claims_refs/*.parquet"
PARTITION_GLOB = "partitions/*/*/chunk_*.parquet"
AUDIT_GLOB = "audit/*/chunk_*.parquet"
QUARANTINE_GLOB = "quarantine/chunk_*.parquet"
STATE_GLOB = "state/chunk_*.jsonl"
COMPACT_GLOB = "compact/out/*/*/chunks-*.parquet"
HUB_GLOB = "hub/*/*/part-*-of-*.parquet"

VALID_KEYS: dict[str, frozenset[str]] = {
    "labels": frozenset(LANGUAGES),
    "descriptions": frozenset(LANGUAGES),
    "aliases": frozenset(LANGUAGES),
    "links": frozenset(SITES),
    "claims": frozenset({UNSPLIT_KEY}),
    "entities": frozenset({UNSPLIT_KEY}),
    "claims_labels": frozenset(LANGUAGES),
}

VALID_EXTS = frozenset({"parquet", "json"})
ALL_KNOWN_TABLES = frozenset((*ALL_TABLES, "claims_labels"))


class PartitionKey(NamedTuple):
    table: str
    key: str
    chunk: int

    def path(self, set_root: Path) -> Path:
        return set_root / "partitions" / self.table / self.key / f"chunk_{self.chunk}.parquet"


class CompactKey(NamedTuple):
    table: str
    key: str
    first: int
    last: int
    width: int

    def path(self, set_root: Path) -> Path:
        return (
            set_root
            / "compact"
            / "out"
            / self.table
            / self.key
            / f"chunks-{self.first:0{self.width}d}-{self.last:0{self.width}d}.parquet"
        )


def parse_partition(path: Path, set_root: Path) -> PartitionKey | None:
    rel = path.relative_to(set_root).as_posix()
    m = PARTITION_RE.fullmatch(rel)
    if m is None:
        return None
    table, key, chunk_s = m.groups()
    if table not in ALL_TABLES or key not in VALID_KEYS[table]:
        return None
    chunk = int(chunk_s)
    pk = PartitionKey(table, key, chunk)
    return pk if pk.path(set_root) == path else None


def parse_compact(path: Path, set_root: Path, *, allow_legacy_width: bool = True) -> CompactKey | None:
    rel = path.relative_to(set_root).as_posix()
    m = COMPACT_RE.fullmatch(rel)
    if m is None:
        return None
    table, key, first_s, last_s = m.groups()
    if table not in ALL_KNOWN_TABLES or key not in VALID_KEYS[table]:
        return None
    if len(first_s) != len(last_s):
        return None
    width = len(first_s)
    if width < 4 or (not allow_legacy_width and width < 5):
        return None
    first, last = int(first_s), int(last_s)
    if first > last:
        return None
    ck = CompactKey(table, key, first, last, width)
    return ck if ck.path(set_root) == path else None


def parse_routed_table(path: Path, set_root: Path) -> tuple[str, int, str] | None:
    rel = path.relative_to(set_root).as_posix()
    m = ROUTED_TABLE_RE.fullmatch(rel)
    if m is None:
        return None
    table, chunk_s, ext = m.groups()
    if table not in ALL_TABLES or ext not in VALID_EXTS:
        return None
    chunk = int(chunk_s)
    expected = set_root / "data" / "routed" / table / f"chunk_{chunk}.{ext}"
    return (table, chunk, ext) if expected == path else None


def parse_audit(path: Path, set_root: Path) -> tuple[str, int] | None:
    rel = path.relative_to(set_root).as_posix()
    m = AUDIT_RE.fullmatch(rel)
    if m is None:
        return None
    table, chunk_s = m.groups()
    if table not in ALL_TABLES:
        return None
    chunk = int(chunk_s)
    expected = set_root / "audit" / table / f"chunk_{chunk}.parquet"
    return (table, chunk) if expected == path else None


def parse_state(path: Path, set_root: Path) -> int | None:
    rel = path.relative_to(set_root).as_posix()
    m = STATE_RE.fullmatch(rel)
    if m is None:
        return None
    chunk = int(m.group(1))
    expected = set_root / "state" / f"chunk_{chunk}.jsonl"
    return chunk if expected == path else None


def parse_quarantine(path: Path, set_root: Path) -> int | None:
    rel = path.relative_to(set_root).as_posix()
    m = QUARANTINE_RE.fullmatch(rel)
    if m is None:
        return None
    chunk = int(m.group(1))
    expected = set_root / "quarantine" / f"chunk_{chunk}.parquet"
    return chunk if expected == path else None


def parse_numbered_part(path: Path, set_root: Path) -> int | None:
    rel = path.relative_to(set_root).as_posix()
    m = NUMBERED_PART_RE.fullmatch(rel)
    if m is None:
        return None
    chunk = int(m.group(1))
    expected = set_root / "data" / f"chunk_{chunk}.parquet"
    return chunk if expected == path else None


def parse_numbered_table(path: Path, set_root: Path) -> tuple[str, int, str] | None:
    rel = path.relative_to(set_root).as_posix()
    m = NUMBERED_TABLE_RE.fullmatch(rel)
    if m is None:
        return None
    table, chunk_s, ext = m.groups()
    if table not in ALL_TABLES or ext not in VALID_EXTS:
        return None
    chunk = int(chunk_s)
    expected = set_root / "data" / table / f"chunk_{chunk}.{ext}"
    return (table, chunk, ext) if expected == path else None


def parse_claims_refs(path: Path, set_root: Path) -> tuple[int, str, str] | None:
    rel = path.relative_to(set_root).as_posix()
    m = CLAIMS_REFS_RE.fullmatch(rel)
    if m is None:
        return None
    rows_s, first, last = m.groups()
    rows = int(rows_s)
    expected = set_root / "claims_refs" / f"{rows}-{first}-{last}.parquet"
    return (rows, first, last) if expected == path else None


def parse_hub(path: Path, set_root: Path) -> tuple[str, str, int, int] | None:
    rel = path.relative_to(set_root).as_posix()
    m = HUB_PART_RE.fullmatch(rel)
    if m is None:
        return None
    table, key, idx_s, total_s = m.groups()
    if table not in ALL_KNOWN_TABLES or key not in VALID_KEYS[table]:
        return None
    idx, total = int(idx_s), int(total_s)
    w = len(str(total))
    expected = set_root / "hub" / table / key / f"part-{idx:0{w}d}-of-{total:0{w}d}.parquet"
    return (table, key, idx, total) if expected == path else None


def parse_any(path: Path, set_root: Path) -> bool:
    rel = path.relative_to(set_root).as_posix()
    if ROUTED_PART_RE.fullmatch(rel):
        chunk = int(ROUTED_PART_RE.fullmatch(rel).group(1))  # type: ignore[union-attr]
        return (set_root / "data" / "routed" / f"chunk_{chunk}.parquet") == path
    if MANIFEST_RE.fullmatch(rel) or SORT_LEDGER_RE.fullmatch(rel):
        return True
    return any(
        fn(path, set_root) is not None
        for fn in (
            parse_routed_table,
            parse_numbered_part,
            parse_numbered_table,
            parse_claims_refs,
            parse_partition,
            parse_audit,
            parse_quarantine,
            parse_state,
            parse_compact,
            parse_hub,
        )
    )


def discover_partitions(set_root: Path) -> Iterator[PartitionKey]:
    for p in sorted(set_root.glob(PARTITION_GLOB)):
        if p.is_file() and (pk := parse_partition(p, set_root)) is not None:
            yield pk


def discover_compacted(set_root: Path) -> Iterator[CompactKey]:
    for p in sorted(set_root.glob(COMPACT_GLOB)):
        if p.is_file() and (ck := parse_compact(p, set_root)) is not None:
            yield ck


# ---------------------------------------------------------------------------
# Hazard checks (ad-hoc regex/filesystem checks, mirroring wikidata-pq)
# ---------------------------------------------------------------------------


def validate_set(set_root: Path) -> dict[str, list[str]]:
    """Scan ``set_root`` for stray/malformed files, missing audits, and bad ranges."""
    stray: list[str] = []
    for p in sorted(set_root.rglob("*")):
        if p.is_file() and not parse_any(p, set_root):
            stray.append(p.relative_to(set_root).as_posix())

    # Check overlapping chunk ranges per (table, key) in compact/out
    by_tk: dict[tuple[str, str], list[CompactKey]] = defaultdict(list)
    for ck in discover_compacted(set_root):
        by_tk[(ck.table, ck.key)].append(ck)
    overlaps: list[str] = []
    width_mismatch: list[str] = []
    for (tbl, key), items in sorted(by_tk.items()):
        widths = {c.width for c in items}
        if len(widths) > 1:
            width_mismatch.append(f"{tbl}/{key}: widths={sorted(widths)}")
        ordered = sorted(items, key=lambda c: (c.first, c.last))
        for a, b in zip(ordered, ordered[1:]):
            if b.first <= a.last:
                overlaps.append(
                    f"{tbl}/{key}: [{a.first},{a.last}] overlaps [{b.first},{b.last}]"
                )

    # Check partition/audit correspondence (partial-rerun gap check)
    part_chunks: set[tuple[str, int]] = {
        (pk.table, pk.chunk) for pk in discover_partitions(set_root)
    }
    audit_chunks: set[tuple[str, int]] = set()
    for p in sorted(set_root.glob(AUDIT_GLOB)):
        if (parsed := parse_audit(p, set_root)) is not None:
            audit_chunks.add(parsed)
    missing_audits = sorted(f"{t}/chunk_{c}" for t, c in (part_chunks - audit_chunks))

    return {
        "stray": stray,
        "overlaps": overlaps,
        "width_mismatch": width_mismatch,
        "missing_audits": missing_audits,
    }


def check_claims_labels_gate(main_root: Path, scholar_root: Path) -> bool:
    """Mirror ``cross_run.py`` / ``main.py``: check both sets' ``sort.jsonl`` for labels=done."""
    for root in (main_root, scholar_root):
        ledger = root / "state" / "sort.jsonl"
        if not ledger.exists():
            return False
        entries = [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines() if line]
        stage = next((e["stage"] for e in reversed(entries) if e.get("table") == "labels"), None)
        if stage != "done":
            return False
    return True


def check_group_ranges_from_data(ranges: list[tuple[int, int]]) -> list[tuple[tuple[int, int], tuple[int, int]]]:
    """Check overlap only once concrete chunk ranges are already known."""
    out: list[tuple[tuple[int, int], tuple[int, int]]] = []
    ordered = sorted(ranges)
    for a, b in zip(ordered, ordered[1:]):
        if b[0] <= a[1]:
            out.append((a, b))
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
    """Execute the full 4-stage Wikidata-PQ workflow using pathlib/regex/glob."""
    releases = work_root / "releases"
    main_root = releases / set_dir_name(release, "main")
    scholar_root = releases / set_dir_name(release, "scholar")
    roots = {"main": main_root, "scholar": scholar_root}

    # Stage (a): write_chunk + _move_part
    numbered_counts = {"main": 0, "scholar": 0}
    routed_meta: dict[str, list[tuple[int, dict[str, Any]]]] = {"main": [], "scholar": []}
    for n, kind in enumerate(chunk_kinds):
        entities = make_chunk_entities(n, kind, entities_per_chunk=entities_per_chunk)
        entry = execute_write_chunk(n, entities, main_root, scholar_root)
        for s in ("main", "scholar"):
            if entry[s] is None:
                continue
            num = numbered_counts[s]
            execute_move_part(roots[s], n, num, entry[s])
            routed_meta[s].append((num, entry[s]))
            numbered_counts[s] += 1
    for s in ("main", "scholar"):
        cleanup_routed(roots[s])

    # Stage (b): per-chunk partitioning + audit sidecars + quarantine + state
    for s in ("main", "scholar"):
        for num, meta in routed_meta[s]:
            execute_partition_chunk(roots[s], num, meta=meta)

    # Stage (c): group compaction per table
    for s in ("main", "scholar"):
        total = numbered_counts[s]
        if total == 0:
            continue
        last_chunk = total - 1
        groups = [
            (first, min(first + group_size - 1, last_chunk))
            for first in range(0, total, group_size)
        ]
        for tbl in ALL_TABLES:
            for first, last in groups:
                execute_compact_group(roots[s], tbl, first, last, last_chunk)
                _ = chunk_range_name(first, last, last_chunk)

    # Stage (d): sort labels for both sets, then gate main's claims_labels
    for s in ("main", "scholar"):
        if numbered_counts[s] > 0:
            execute_sort_labels(roots[s])

    if build_claims_labels:
        if not check_claims_labels_gate(main_root, scholar_root):
            raise RuntimeError("claims_labels gate failed: labels not sorted in both sets")
        execute_build_claims_labels(main_root, scholar_root)

    return {
        "main_root": main_root,
        "scholar_root": scholar_root,
        "numbered_counts": numbered_counts,
        "partition_cols": dict(PARTITION_COLS),
    }


def make_compact_path(set_root: Path, table: str, key: str, first: int, last: int, last_chunk: int) -> Path:
    return set_root / "compact" / "out" / table / key / f"{chunk_range_name(first, last, last_chunk)}.parquet"

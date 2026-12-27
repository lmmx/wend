"""Deterministic synthetic Wikidata-PQ fixtures and shared execution primitives.

Path conventions, schemas, regexes, and multi-stage semantics mirror
``lmmx/wikidata-pq`` (HEAD ``afd65496``):

- ``src/wikidata/config.py``: ``Table``, ``PARTITION_COLS``, ``UNSPLIT_KEY``,
  ``CHUNK_RE``, ``set_name``, ``AUDIT_DIR``, ``QUARANTINE_DIR``, ``STATE_DIR``
- ``src/wikidata/dump.py``: ``write_chunk`` -> ``routed/{table}/chunk_{n}.{ext}``,
  ``routed/chunk_{n}.parquet``, ``_move_part`` -> ``data/chunk_{num}.parquet`` +
  ``data/manifest.jsonl``
- ``src/wikidata/claims_refs.py``: ``claims_refs/{rows}-{fk}{first}-{lk}{last}.parquet``
- ``src/wikidata/partitioning/core.py``: audit sidecars
  ``audit/{table}/chunk_{n}.parquet`` with ``(path, num_rows, file_size, key, min_id, max_id)``
- ``src/wikidata/process.py``: ``quarantine/chunk_{n}.parquet`` for deleted-property snaks
- ``src/wikidata/state.py``: ``state/chunk_{n}.jsonl`` with ``Step`` IntEnum
- ``src/wikidata/push/groups.py``: ``NAME_WIDTH = 5``, ``chunk_range_name``
- ``src/wikidata/compact.py``: ``FILE_RE`` and ``compact/out/{table}/manifest.jsonl``
- ``src/wikidata/cross_run.py`` / ``main.py``: ``claims_labels`` reads both sets'
  sorted labels (``releases/{release}/hub/labels`` and
  ``releases/{release}-scholar/hub/labels``)
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import IntEnum
from pathlib import Path
from typing import Any

import polars as pl


RELEASE_DEFAULT = "20260928"
SETS = ("main", "scholar")
BUILT_TABLES = ("claims", "entities")
TERM_TABLES = ("labels", "descriptions", "aliases", "links")
ALL_TABLES = (*TERM_TABLES, *BUILT_TABLES)
FINALISE_TABLES = (*ALL_TABLES, "claims_labels")

PARTITION_COLS: dict[str, str] = {
    "labels": "language",
    "descriptions": "language",
    "aliases": "language",
    "links": "site",
    "claims": "partition",
    "entities": "partition",
    "claims_labels": "language",
}

UNSPLIT_KEY = "all"
NAME_WIDTH = 5

LANGUAGES = ("ar", "de", "en", "es", "fr", "ja")
SITES = ("dewiki", "enwiki", "frwiki", "jawiki")
DELETED_PROPERTIES = frozenset({"P9999"})
SCHOLARLY_QID = "Q13442814"
HUMAN_QID = "Q5"

# Mirrors wikidata-pq/src/wikidata/state.py:Step
class PipelineStep(IntEnum):
    INIT = 0
    PULL = 1
    PROCESS = 2
    PARTITION = 3
    PUSH = 4
    POST_CHECK = 5
    COMPLETE = 6


# Default scenario covering every edge case:
# b = both sets, m = main only, x = claims JSON fallback, q = quarantined snak,
# s = scholar only, t = terms JSON fallback (all 4 term tables stay JSON)
DEFAULT_CHUNK_KINDS = "bmxqsb"


def set_dir_name(release: str, set_name: str) -> str:
    """Directory name under ``releases/``, matching ``config.set_name``."""
    return f"{release}-scholar" if set_name == "scholar" else release


def chunk_range_name(first: int, last: int, last_chunk: int) -> str:
    """``chunks-{first}-{last}`` zero-padded to at least ``NAME_WIDTH`` digits."""
    w = max(NAME_WIDTH, len(str(last_chunk)))
    return f"chunks-{first:0{w}d}-{last:0{w}d}"


def _atomic_write_text(dst: Path, text: str) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(dst)


def _atomic_write_parquet(df: pl.DataFrame, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".tmp")
    df.write_parquet(tmp, compression="zstd")
    tmp.replace(dst)


def make_chunk_entities(
    chunk_idx: int,
    kind: str,
    *,
    entities_per_chunk: int = 8,
    languages: Sequence[str] = LANGUAGES,
    sites: Sequence[str] = SITES,
) -> list[dict[str, Any]]:
    """Generate deterministic synthetic Wikidata entities for one dump chunk.

    ``kind`` characters:
    - ``m``: all main entities
    - ``s``: all scholarly entities
    - ``b``: alternating main and scholarly entities
    - ``x``: both sets, with a misfit claim (``snaktype=None``) in the main part
    - ``q``: both sets, with a deleted-property snak (``P9999``) in the main part
    - ``t``: both sets, with a misfit term cell so term tables stay JSON
    """
    if kind not in ("m", "s", "b", "x", "q", "t"):
        raise ValueError(f"unknown chunk kind {kind!r}")
    rows: list[dict[str, Any]] = []
    # Cross-set reference target: deterministic scholarly entity ID from earlier
    # or same chunk so main claims_labels genuinely depends on scholar labels.
    scholar_ref = f"Q{chunk_idx * entities_per_chunk + 2}"
    for i in range(entities_per_chunk):
        num = chunk_idx * entities_per_chunk + i + 1
        qid = f"Q{num}"
        scholarly = kind == "s" or (kind in "bxqt" and i % 2 == 1)
        misfit_claim = kind == "x" and i == 0
        has_deleted_prop = kind == "q" and i == 0
        misfit_term = kind == "t" and i == 0

        langs = languages[: 2 + ((num) % (len(languages) - 1))]
        entity_sites = sites[: 1 + (num % len(sites))]
        labels = {lang: f"{'paper' if scholarly else 'item'}_{qid}_{lang}" for lang in langs}
        if misfit_term:
            labels = {**labels, "en": None}  # type: ignore[dict-item]
        descriptions = {lang: f"desc_{qid}_{lang}" for lang in langs}
        aliases = {lang: [f"alias_{qid}_{lang}"] for lang in langs}
        sitelinks = {site: f"Page_{qid}_{site}" for site in entity_sites}

        target = SCHOLARLY_QID if scholarly else HUMAN_QID
        claims: list[dict[str, Any]] = [
            {
                "id": qid,
                "statement_id": f"{qid}$1",
                "property": "P31",
                "snaktype": None if misfit_claim else "value",
                "ref": target,
            }
        ]
        # Give main entities a deterministic citation to a scholarly item in this
        # batch so claims_labels must consult scholar's sorted labels table.
        if not scholarly and kind in "bqt" and entities_per_chunk >= 2:
            claims.append(
                {
                    "id": qid,
                    "statement_id": f"{qid}$2",
                    "property": "P2860",  # cites work
                    "snaktype": "value",
                    "ref": scholar_ref,
                }
            )
        if has_deleted_prop:
            claims.append(
                {
                    "id": qid,
                    "statement_id": f"{qid}$del",
                    "property": "P9999",
                    "snaktype": "value",
                    "ref": "Q1",
                }
            )

        rows.append(
            {
                "id": qid,
                "num": num,
                "scholarly": scholarly,
                "misfit_claim": misfit_claim,
                "misfit_term": misfit_term,
                "labels": labels,
                "descriptions": descriptions,
                "aliases": aliases,
                "sitelinks": sitelinks,
                "claims": claims,
                "entity": {
                    "id": qid,
                    "type": "item",
                    "ns": 0,
                    "title": qid,
                    "pageid": num,
                    "lastrevid": 1000 + num,
                    "modified": "2026-09-28T00:00:00Z",
                },
            }
        )
    return rows


def _entity_part_rows(entities: list[dict[str, Any]]) -> pl.DataFrame:
    return pl.DataFrame([e["entity"] for e in entities]).sort("id")


def _claims_rows(entities: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    kept: list[dict[str, Any]] = []
    quarantined: list[dict[str, Any]] = []
    for e in entities:
        for c in e["claims"]:
            if c["property"] in DELETED_PROPERTIES:
                quarantined.append(c)
            else:
                kept.append(c)
    return kept, quarantined


def _term_rows(entities: list[dict[str, Any]], table: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for e in entities:
        if table == "labels":
            for lang, val in sorted(e["labels"].items()):
                rows.append({"id": e["id"], "language": lang, "value": "" if val is None else str(val)})
        elif table == "descriptions":
            for lang, val in sorted(e["descriptions"].items()):
                rows.append({"id": e["id"], "language": lang, "value": val})
        elif table == "aliases":
            for lang, vals in sorted(e["aliases"].items()):
                for val in vals:
                    rows.append({"id": e["id"], "language": lang, "value": val})
        elif table == "links":
            for site, title in sorted(e["sitelinks"].items()):
                rows.append({"id": e["id"], "site": site, "title": title})
    return rows


def _refs_filename(claims: list[dict[str, Any]]) -> str:
    """Match ``claims_refs.py`` / ``wikidata_split.py``: ``{rows}-{first}-{last}.parquet``."""
    ids = sorted({c["id"] for c in claims}, key=lambda q: int(q[1:]))
    first = ids[0]
    last = ids[-1]
    return f"{len(claims)}-{first}-{last}.parquet"


def execute_write_chunk(
    chunk_idx: int,
    entities: list[dict[str, Any]],
    main_dir: Path,
    scholar_dir: Path,
    *,
    write_refs: bool = True,
) -> dict[str, Any]:
    """Model ``dump.write_chunk`` routing one chunk into main and scholarly sets.

    Returns a dict keyed by ``"main"`` / ``"scholar"`` describing the files
    written (``None`` if that set had no entities in this chunk).
    """
    out: dict[str, Any] = {}
    for set_name, set_root in (("scholar", scholar_dir), ("main", main_dir)):
        mine = [e for e in entities if e["scholarly"] == (set_name == "scholar")]
        data_dir = set_root / "data"
        routed = data_dir / "routed"
        part_path = routed / f"chunk_{chunk_idx}.parquet"
        # Clean up any prior attempt's routed artifacts for this chunk index.
        for tbl in ALL_TABLES:
            for ext in ("parquet", "json"):
                (routed / tbl / f"chunk_{chunk_idx}.{ext}").unlink(missing_ok=True)
        if not mine:
            part_path.unlink(missing_ok=True)
            out[set_name] = None
            continue

        claims_misfit = any(e["misfit_claim"] for e in mine)
        terms_misfit = any(e["misfit_term"] for e in mine)
        all_claims = [c for e in mine for c in e["claims"]]
        kept_claims, _ = _claims_rows(mine)

        # Build metadata records returned to callers.
        tables_written: list[tuple[str, str]] = []
        refs_file: str | None = None

        # claims & entities (keep deleted-property snaks until partition stage prunes them to quarantine/)
        if not claims_misfit and all_claims:
            claims_df = pl.DataFrame(all_claims).sort(["id", "statement_id"])
            _atomic_write_parquet(claims_df, routed / "claims" / f"chunk_{chunk_idx}.parquet")
            tables_written.append(("claims", "parquet"))
            if write_refs and kept_claims:
                refs_name = _refs_filename(kept_claims)
                refs_df = pl.DataFrame(
                    [{"ref": r} for r in sorted({c["ref"] for c in kept_claims} | {c["property"] for c in kept_claims})]
                )
                _atomic_write_parquet(refs_df, set_root / "claims_refs" / refs_name)
                refs_file = refs_name

        entities_df = _entity_part_rows(mine)
        _atomic_write_parquet(entities_df, routed / "entities" / f"chunk_{chunk_idx}.parquet")
        tables_written.append(("entities", "parquet"))

        # term tables: parquet when clean, json fallback when any cell misfits
        for tbl in TERM_TABLES:
            trows = _term_rows(mine, tbl)
            if terms_misfit:
                _atomic_write_text(
                    routed / tbl / f"chunk_{chunk_idx}.json",
                    json.dumps(trows, sort_keys=True),
                )
                tables_written.append((tbl, "json"))
            else:
                df = pl.DataFrame(trows).sort(list(trows[0].keys())) if trows else pl.DataFrame(schema={"id": pl.String})
                _atomic_write_parquet(df, routed / tbl / f"chunk_{chunk_idx}.parquet")
                tables_written.append((tbl, "parquet"))

        # routed/chunk_{n}.parquet carries metadata plus any fallback JSON columns
        part_rows = []
        for e in mine:
            rec: dict[str, Any] = {
                "id": e["id"],
                "claims_json": json.dumps(e["claims"], sort_keys=True) if claims_misfit else None,
                "terms_json": json.dumps(
                    {
                        "labels": e["labels"],
                        "descriptions": e["descriptions"],
                        "aliases": e["aliases"],
                        "sitelinks": e["sitelinks"],
                    },
                    sort_keys=True,
                )
                if terms_misfit
                else None,
            }
            part_rows.append(rec)
        _atomic_write_parquet(pl.DataFrame(part_rows).sort("id"), part_path)

        out[set_name] = {
            "rows": len(mine),
            "first": mine[0]["id"],
            "last": mine[-1]["id"],
            "tables": tables_written,
            "claims_json": "misfit" if claims_misfit else None,
            "terms_json": "misfit" if terms_misfit else None,
            "refs_file": refs_file,
        }
    return out


def execute_move_part(
    set_root: Path,
    split_chunk: int,
    number: int,
    meta: dict[str, Any],
) -> dict[str, Any]:
    """Model ``dump._move_part`` moving routed files to their sequential set number."""
    data_dir = set_root / "data"
    file_name = f"chunk_{number}.parquet"
    for tbl, ext in meta["tables"]:
        src = data_dir / "routed" / tbl / f"chunk_{split_chunk}.{ext}"
        if src.exists():
            dst = data_dir / tbl / f"chunk_{number}.{ext}"
            dst.parent.mkdir(parents=True, exist_ok=True)
            src.replace(dst)
    part_src = data_dir / "routed" / f"chunk_{split_chunk}.parquet"
    if part_src.exists():
        part_dst = data_dir / file_name
        part_dst.parent.mkdir(parents=True, exist_ok=True)
        part_src.replace(part_dst)

    entry = {
        "chunk": number,
        "file": file_name,
        "split_chunk": split_chunk,
        "rows": meta["rows"],
        "first": meta["first"],
        "last": meta["last"],
        "tables": [[t, e] for t, e in meta["tables"]],
    }
    manifest = data_dir / "manifest.jsonl"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(entry, sort_keys=True) + "\n"
    if not manifest.exists() or line not in manifest.read_text(encoding="utf-8"):
        with manifest.open("a", encoding="utf-8") as f:
            f.write(line)
    return entry


def cleanup_routed(set_root: Path) -> None:
    """Remove empty ``data/routed`` subdirectories after all parts are moved
    (mirroring ``dump._move_routed``)."""
    routed = set_root / "data" / "routed"
    if not routed.exists():
        return
    for tbl in ALL_TABLES:
        sub = routed / tbl
        if sub.exists() and not any(sub.iterdir()):
            sub.rmdir()
    if routed.exists() and not any(routed.iterdir()):
        routed.rmdir()


def _write_state(state_dir: Path, chunk_num: int, step: PipelineStep) -> Path:
    dst = state_dir / f"chunk_{chunk_num}.jsonl"
    _atomic_write_text(dst, json.dumps({"step": int(step)}) + "\n")
    return dst


def _write_audit_sidecar(
    table: str,
    chunk_num: int,
    audit_dir: Path,
    rows: list[tuple[str, int, int, str, str | None, str | None]],
) -> Path:
    col = PARTITION_COLS[table]
    schema = {
        "path": pl.String,
        "num_rows": pl.UInt64,
        "file_size": pl.UInt64,
        col: pl.String,
        "min_id": pl.String,
        "max_id": pl.String,
    }
    dst = audit_dir / table / f"chunk_{chunk_num}.parquet"
    _atomic_write_parquet(pl.DataFrame(rows, schema=schema, orient="row"), dst)
    return dst


def execute_partition_chunk(
    set_root: Path,
    chunk_num: int,
    *,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Partition one numbered set chunk into per-table/key Parquet files, audit
    sidecars, quarantine sidecar (if any deleted-property snaks), and state file.
    """
    data_dir = set_root / "data"
    part_root = set_root / "partitions"
    audit_dir = set_root / "audit"
    quarantine_dir = set_root / "quarantine"
    state_dir = set_root / "state"

    _write_state(state_dir, chunk_num, PipelineStep.PROCESS)

    part_df = pl.read_parquet(data_dir / f"chunk_{chunk_num}.parquet")
    quarantined_rows: list[dict[str, Any]] = []
    written_partitions: dict[str, list[tuple[str, Path]]] = {}
    written_audits: list[Path] = []
    quarantine_path: Path | None = None

    for tbl in ALL_TABLES:
        col = PARTITION_COLS[tbl]
        pq_src = data_dir / tbl / f"chunk_{chunk_num}.parquet"
        js_src = data_dir / tbl / f"chunk_{chunk_num}.json"

        if tbl == "claims":
            if pq_src.exists():
                df = pl.read_parquet(pq_src)
            else:
                kept: list[dict[str, Any]] = []
                for rec in part_df.iter_rows(named=True):
                    raw_claims = json.loads(rec["claims_json"])
                    for c in raw_claims:
                        if c["property"] in DELETED_PROPERTIES:
                            quarantined_rows.append(c)
                        else:
                            kept.append(c)
                claims_cols = ["id", "statement_id", "property", "snaktype", "ref"]
                df = (
                    pl.DataFrame(kept).select(claims_cols).sort(["id", "statement_id"])
                    if kept
                    else pl.DataFrame(schema=dict.fromkeys(claims_cols, pl.String))
                )
        elif tbl == "entities":
            df = pl.read_parquet(pq_src)
        else:
            if pq_src.exists():
                df = pl.read_parquet(pq_src)
            elif js_src.exists():
                raw = json.loads(js_src.read_text(encoding="utf-8"))
                df = pl.DataFrame(raw) if raw else pl.DataFrame(schema={"id": pl.String, col: pl.String})
            else:
                raise FileNotFoundError(f"missing source for {tbl} chunk_{chunk_num}")

        # Split claims may still carry deleted-property snaks when prebuilt;
        # quarantine them consistently if present.
        if tbl == "claims" and df.height > 0:
            bad = df.filter(pl.col("property").is_in(list(DELETED_PROPERTIES)))
            if bad.height > 0:
                quarantined_rows.extend(bad.to_dicts())
                df = df.filter(~pl.col("property").is_in(list(DELETED_PROPERTIES)))

        audit_rows: list[tuple[str, int, int, str, str | None, str | None]] = []
        table_parts: list[tuple[str, Path]] = []
        if df.height > 0:
            if col == "partition":
                groups = [(UNSPLIT_KEY, df.sort(["id"]))]
            else:
                groups = [
                    (str(key), sub.sort(sub.columns))
                    for (key,), sub in df.partition_by(col, as_dict=True, maintain_order=False).items()
                ]
                groups.sort(key=lambda kv: kv[0])
            for key, sub in groups:
                dst = part_root / tbl / key / f"chunk_{chunk_num}.parquet"
                _atomic_write_parquet(sub, dst)
                rel_path = dst.relative_to(set_root).as_posix()
                ids = sub.get_column("id")
                audit_rows.append(
                    (rel_path, sub.height, dst.stat().st_size, key, ids.min(), ids.max())
                )
                table_parts.append((key, dst))

        written_partitions[tbl] = table_parts
        written_audits.append(_write_audit_sidecar(tbl, chunk_num, audit_dir, audit_rows))

    if quarantined_rows:
        q_df = pl.DataFrame(quarantined_rows).sort(["id", "statement_id"])
        quarantine_path = quarantine_dir / f"chunk_{chunk_num}.parquet"
        _atomic_write_parquet(q_df, quarantine_path)

    _write_state(state_dir, chunk_num, PipelineStep.PARTITION)
    return {
        "partitions": written_partitions,
        "audits": written_audits,
        "quarantine": quarantine_path,
        "state": state_dir / f"chunk_{chunk_num}.jsonl",
    }


def execute_compact_group(
    set_root: Path,
    table: str,
    first: int,
    last: int,
    last_chunk: int,
    *,
    key_files: dict[str, list[Path]] | None = None,
) -> dict[str, Any]:
    """Compact one contiguous chunk range ``[first, last]`` per key for ``table``."""
    part_dir = set_root / "partitions" / table
    out_dir = set_root / "compact" / "out" / table
    range_name = chunk_range_name(first, last, last_chunk)

    if key_files is None:
        key_files = {}
        for c in range(first, last + 1):
            for p in sorted(part_dir.glob(f"*/chunk_{c}.parquet")):
                key_files.setdefault(p.parent.name, []).append(p)

    manifest_rows: list[dict[str, Any]] = []
    written: list[tuple[str, Path]] = []
    for key in sorted(key_files):
        srcs = sorted(key_files[key], key=lambda p: p.name)
        frames = [pl.read_parquet(s) for s in srcs]
        merged = pl.concat(frames, how="vertical")
        sort_cols = ["id", "statement_id"] if "statement_id" in merged.columns else merged.columns
        merged = merged.sort(sort_cols)
        dst = out_dir / key / f"{range_name}.parquet"
        _atomic_write_parquet(merged, dst)
        written.append((key, dst))
        manifest_rows.append(
            {
                "table": table,
                "key": key,
                "file": f"{key}/{range_name}.parquet",
                "first": first,
                "last": last,
                "rows": merged.height,
            }
        )

    manifest_path = out_dir / "manifest.jsonl"
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    # Keep deterministic sorted order across re-invocations of distinct groups.
    existing: list[dict[str, Any]] = []
    if manifest_path.exists():
        existing = [
            json.loads(line)
            for line in manifest_path.read_text(encoding="utf-8").splitlines()
            if line
        ]
    by_file = {r["file"]: r for r in existing}
    for r in manifest_rows:
        by_file[r["file"]] = r
    ordered = [by_file[k] for k in sorted(by_file)]
    _atomic_write_text(
        manifest_path,
        "".join(json.dumps(r, sort_keys=True) + "\n" for r in ordered),
    )

    return {"files": written, "manifest": manifest_path, "range_name": range_name}


def execute_sort_labels(set_root: Path) -> list[tuple[str, Path]]:
    """Produce sorted ``hub/labels/{lang}/part-0-of-1.parquet`` from compacted labels."""
    compact_dir = set_root / "compact" / "out" / "labels"
    hub_dir = set_root / "hub" / "labels"
    by_lang: dict[str, list[Path]] = {}
    for p in sorted(compact_dir.glob("*/*.parquet")):
        by_lang.setdefault(p.parent.name, []).append(p)
    written: list[tuple[str, Path]] = []
    for lang in sorted(by_lang):
        df = pl.concat([pl.read_parquet(p) for p in by_lang[lang]]).sort(["id", "language"])
        dst = hub_dir / lang / "part-0-of-1.parquet"
        _atomic_write_parquet(df, dst)
        written.append((lang, dst))
    state_dir = set_root / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    with (state_dir / "sort.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps({"table": "labels", "stage": "done"}) + "\n")
    return written


def execute_build_claims_labels(
    main_root: Path,
    scholar_root: Path,
) -> dict[str, Any]:
    """Build ``main``'s ``claims_labels`` by resolving ``claims_refs`` against both
    ``main`` and ``scholar`` sorted labels (modeling ``claims_labels.py``).
    """
    refs_dir = main_root / "claims_refs"
    refs: set[str] = set()
    for p in sorted(refs_dir.glob("*.parquet")):
        refs.update(pl.read_parquet(p).get_column("ref").to_list())

    # If a claims chunk fell back to JSON, collect refs from partitioned claims too.
    claims_dir = main_root / "partitions" / "claims" / UNSPLIT_KEY
    for p in sorted(claims_dir.glob("*.parquet")):
        df = pl.read_parquet(p)
        if df.height > 0:
            refs.update(df.get_column("ref").to_list())
            refs.update(df.get_column("property").to_list())

    frames: list[pl.DataFrame] = []
    for label_root, source in ((main_root, "main"), (scholar_root, "scholar")):
        hub_labels = label_root / "hub" / "labels"
        for p in sorted(hub_labels.glob("*/*.parquet")):
            df = pl.read_parquet(p).filter(pl.col("id").is_in(sorted(refs)))
            if df.height > 0:
                frames.append(df.with_columns(pl.lit(source).alias("source")))

    out_dir = main_root / "hub" / "claims_labels"
    written: list[tuple[str, Path]] = []
    if frames:
        all_df = pl.concat(frames).rename({"id": "ref", "value": "label"})
        for (lang,), sub in all_df.partition_by("language", as_dict=True).items():
            sub_sorted = sub.select("ref", "language", "label", "source").unique().sort(["ref", "language", "source"])
            dst = out_dir / str(lang) / "part-0-of-1.parquet"
            _atomic_write_parquet(sub_sorted, dst)
            written.append((str(lang), dst))

    state_dir = main_root / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    with (state_dir / "sort.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps({"table": "claims_labels", "stage": "done"}) + "\n")
    return {"files": written, "refs_count": len(refs)}


@dataclass(frozen=True)
class TreeSnapshot:
    files: tuple[str, ...]
    row_counts: dict[str, int]
    digests: dict[str, str]
    manifests: dict[str, list[dict[str, Any]]]


def _logical_digest(path: Path) -> tuple[int, str]:
    """Return ``(row_count, sha256)`` for Parquet (sorted logical rows) or text."""
    if path.suffix == ".parquet":
        df = pl.read_parquet(path)
        cols = sorted(df.columns)
        df = df.select(cols)
        if cols and df.height > 0:
            df = df.sort(cols)
        payload = json.dumps(df.to_dicts(), sort_keys=True, separators=(",", ":")).encode("utf-8")
        return df.height, hashlib.sha256(payload).hexdigest()
    raw = path.read_bytes()
    rows = raw.count(b"\n") if path.suffix == ".jsonl" else 1
    return rows, hashlib.sha256(raw).hexdigest()


def snapshot_tree(root: Path, *, ignore_names: Iterable[str] = ()) -> TreeSnapshot:
    """Capture complete deterministic snapshot of a pipeline output directory."""
    ignored = set(ignore_names)
    files: list[str] = []
    row_counts: dict[str, int] = {}
    digests: dict[str, str] = {}
    manifests: dict[str, list[dict[str, Any]]] = {}

    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(root).as_posix()
        if p.name in ignored:
            continue
        files.append(rel)
        n, d = _logical_digest(p)
        row_counts[rel] = n
        digests[rel] = d
        if p.name == "manifest.jsonl":
            manifests[rel] = [
                json.loads(line)
                for line in p.read_text(encoding="utf-8").splitlines()
                if line
            ]

    return TreeSnapshot(
        files=tuple(files),
        row_counts=row_counts,
        digests=digests,
        manifests=manifests,
    )

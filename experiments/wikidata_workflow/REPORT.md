# Wikidata-PQ Workflow Adoption & Exact Output Parity Report

This report evaluates adopting `wend` on a realistic, deterministic four-stage
workflow modeled directly on `lmmx/wikidata-pq` (`afd65496`), comparing three
side-by-side implementations in `experiments/wikidata_workflow/`:

- **`baseline.py`**: faithful `pathlib` + `re` + `glob` mirroring actual
  `wikidata-pq` conventions (`CHUNK_RE`, `FILE_RE`, `chunk_range_name`,
  re-format validation to reject bad zero-padding/unknown keys, `audit/`
  sidecars, `quarantine/`, `state/chunk_{n}.jsonl`, and `cross_run.py`
  label-readiness gating).
- **`published_wend.py`**: ONLY the published `wend` 0.6.1 API on
  `origin/master` (`661e899`). Zero imports from `wend._experimental`.
- **`successor_wend.py`**: `data-steps-model` vendored verbatim from
  `origin/claude/data-steps-model@7cbd42d8` (`_vendor_data_steps.py`, with only
  relative imports rewritten to `wend.*`). `src/wend/` is untouched on this
  branch.

## 1. Workflow Scope & Fixture

The deterministic synthetic fixture (`fixtures.py`, default chunk sequence
`"bmxqsb"`, release `20260928`) covers four real stages of `wikidata-pq`:

1. **Chunk routing and sequential numbering** (`dump.py`, `claims_refs.py`):
   - `write_chunk` writes `data/routed/chunk_{n}.parquet`,
     `data/routed/{table}/chunk_{n}.{parquet,json}`, and
     `claims_refs/{rows}-Q{first}-Q{last}.parquet`.
   - Exercises all-main (`m`), all-scholar (`s`), mixed (`b`), claims JSON
     fallback (`x`), deleted-property snak (`q`, `P9999`), and term-table JSON
     fallback (`t`).
   - `_move_part` moves routed files to sequential set numbers
     `data/chunk_{num}.parquet` + `data/{table}/chunk_{num}.{ext}` and appends
     to `data/manifest.jsonl`.
2. **Partitioning, audit sidecars, quarantine, and state tracking**
   (`partitioning/core.py`, `process.py`, `state.py`):
   - Partitions `labels`, `descriptions`, `aliases` by `language`; `links` by
     `site`; `claims` and `entities` under `all`.
   - Writes `audit/{table}/chunk_{num}.parquet` with schema
     `(path, num_rows, file_size, {partition_col}, min_id, max_id)`.
   - Writes `quarantine/chunk_{num}.parquet` for pruned `P9999` snaks.
   - Writes `state/chunk_{num}.jsonl` with `{"step": int}` matching
     `state.Step`.
3. **Group compaction** (`push/groups.py`, `compact.py`):
   - Compacts contiguous chunk ranges into
     `compact/out/{table}/{key}/chunks-{first:05d}-{last:05d}.parquet`
     (`NAME_WIDTH = 5`) and writes `compact/out/{table}/manifest.jsonl`.
   - Preserves read compatibility with legacy 4-digit names from release
     `20260928` (`compact.FILE_RE`).
4. **Cross-set finalise gate** (`cross_run.py`, `main.py`, `claims_labels.py`):
   - Both `main` (`releases/20260928/`) and `scholar`
     (`releases/20260928-scholar/`) sort labels into
     `hub/labels/{lang}/part-0-of-1.parquet`.
   - `main`'s `claims_labels` resolves `claims_refs` against **both** sets'
     sorted labels and produces rows sourced from both `"main"` and `"scholar"`.

No network or Hugging Face Hub access is required.

## 2. Exact Output Parity

On the default 6-chunk scenario (`"bmxqsb"`, 5 main chunks and 5 scholarly
chunks, 547 files total including `quarantine/chunk_3.parquet`) and on the
term-JSON-fallback scenario (`"bt"`):

| Check | `baseline.py` vs `published_wend.py` vs `successor_wend.py` |
|---|---|
| File trees | Identical (`547` files) |
| Row counts (every Parquet & JSONL file) | Identical |
| Logical SHA-256 content hashes (sorted rows for Parquet, raw bytes for text/JSON/JSONL) | Identical |
| `data/manifest.jsonl` and `compact/out/*/manifest.jsonl` | Identical |
| `hub/claims_labels` contains labels from both `main` and `scholar` | Confirmed (`{"main", "scholar"}`) |

## 3. Path Declaration Audit (AST Measurement)

Measured directly by `benchmark.audit_path_declarations()` (AST walk,
excluding comments and docstrings):

| Implementation | Non-blank LOC | `re.compile` | Glob literals | Path f-strings | Path t-strings | `/` joins | Total pattern sites |
|---|---:|---:|---:|---:|---:|---:|---:|
| `baseline.py` | 337 | 14 | 11 | 11 | 0 | 19 | **36** |
| `published_wend.py` | 364 | 0 | 0 | 1 | 16 | 24 | **17** |
| `successor_wend.py` | 434 | 0 | 2 | 0 | 16 | 41 | **18** |

Notes on honesty:
- `baseline.py` spells each layout in **3 places** (f-string formatter,
  regex parser, glob pattern). `published_wend.py` and `successor_wend.py`
  eliminate all 14 `re.compile` calls and drop total pattern sites from
  **36 -> 17** (`-53%`) and **36 -> 18** (`-50%`).
- `successor_wend.py` retains **2 glob literals** in the explicit
  `require_gather=False` fallback branch of `_run_claims_labels`
  (`hub/labels/*/*.parquet`).
- Total non-blank LOC is **slightly higher** in `published_wend.py` (364 vs
  337) and `successor_wend.py` (434 vs 337) because of explicit `Step`/`Runs`
  declarations, cross-set planning, semantic range checks, and workarounds for
  API gaps documented below. Wend removes *duplicated path spellings*, not
  total pipeline code.

## 4. Hazard Detection Matrix

| Hazard | `baseline.py` | `published_wend.py` (0.6.1) | `successor_wend.py` (`data-steps@7cbd42d8`) |
|---|---|---|---|
| Overlapping chunk ranges (`chunks-00000-00002` vs `chunks-00001-00002`) | Detected post-hoc in `validate_set()` | Detected post-hoc in `validate_set()`; **MISSED** statically by `relate_runs` (`"never"`) | Same: path-disjoint ranges are invisible to path-only `crossings()` |
| Mixed 4-digit & 5-digit range widths | Detected in `validate_set()` | Detected in `validate_set()` via separate `compact_legacy` entry; `relate_runs` returns `"unknown"` | Same |
| Inverted range (`chunks-00005-00002.parquet`) | Rejected as stray | Matched by `compact_file`, caught by explicit `f_i > l_i` check | Same |
| Stale `routed/claims/chunk_n.parquet` or `.tmp` left on rerun | Only if caller calls `validate_set()` | Only if caller calls `validate_set()` | **Caught automatically at run exit** (`ensures(Absent)` + ownership scan refuses to seal) |
| Unlisted stale `routed/labels/chunk_n.json` left on rerun | Only if caller calls `validate_set()` | Only if caller calls `validate_set()` | **Caught automatically at run exit** (unlisted file in owned family aborts run) |
| Cross-set `claims_labels` started before `scholar` labels finish | Runtime check on `state/sort.jsonl` (`check_claims_labels_gate`) | **Derived statically** by `EffectGraph` (`claims_labels` depends on both `sort_labels_main` & `sort_labels_scholar`) | **Enforced at runtime** by `History.gather()` (`UnsettledError: not entered`) |
| `{release}-scholar` suffix collision (`release="20260928-scholar"` collides with `scholar` of `"20260928"`) | **Missed** | **Missed** unless modeled with `release: str` across releases | **Caught statically** by `write_runs.crossings()` when `release` is `str` |
| Malformed names (`chunk_01`, `chunk_abc`, `ZZ`, `chunk_00`) | All 4 rejected as stray | `data/chunk_01`, `data/chunk_abc` reported as files; `partitions/labels/ZZ` and `quarantine` collapsed to stray directories (reproducing `EVIDENCE.md` gap #5) | Same |
| Table/key domain mismatch (`labels/enwiki`, `claims/en`) | Rejected as stray | **Missed by `Tree.validate()` alone**; caught by explicit `VALID_KEYS[table]` check | Same |
| Partial rerun missing `audit/labels/chunk_1.parquet` | Detected in `validate_set()` | Detected in `validate_set()` | Enforced if `audit` is produced in the same sealed run |
| Interrupted `_move_part` retry after partial move | Manual idempotency | Manual idempotency | **Handled via `run.keep()`**; receipt records `Retained` |

## 5. Timing Measurements

Measured on Python 3.14.10, Polars 2.0.0, Linux (overlayfs):

### End-to-end workflow execution

| Batch | Chunks | Group size | `baseline.py` | `published_wend.py` | `successor_wend.py` |
|---|---:|---:|---:|---:|---:|
| `6-chunks` (`bmxqsb`) | 6 | 2 | 1.40 s | 0.98 s | 2.95 s |
| `12-chunks` (`bmxqsb` x2) | 12 | 3 | 3.12 s | 2.02 s | 4.90 s |
| `24-chunks` (`bmxqsb` x4) | 24 | 4 | 3.37 s | 3.75 s | not run |

Note: `baseline.py` and `published_wend.py` are dominated by Parquet I/O; the
~1.0 s difference on 6-12 chunks reflects run-to-run filesystem variance rather
than a speed advantage of `wend`. `successor_wend.py` adds ~1.9-2.9 s for exit
directory listings, stat comparisons, and `_may_touch` checks, plus
`plan_static()` takes **1.72 s**.

### Partition discovery

| Tree | Files | `baseline.py` (glob+regex+reformat) | Bare glob+regex | `published_wend.py` |
|---|---:|---:|---:|---:|
| `24-chunks` | 468 | 14.9 ms (31.8 µs/file) | 8.3 ms (17.8 µs/file) | 3.5 ms (7.5 µs/file) |
| Synthetic | 1,440 | 41.3 ms (28.7 µs/file) | 23.0 ms (15.9 µs/file) | 7.3 ms (5.1 µs/file) |

### `EffectGraph` planning (compaction groups)

| Groups (`labels`) | Elapsed | Conflicts |
|---:|---:|---:|
| 10 | 3.0 ms | 0 |
| 30 | 20.5 ms | 0 |
| 60 | 68.5 ms | 0 |

## 6. Comparison Across Tools

| Tool | What it actually gives `wikidata-pq` | Where it stops |
|---|---|---|
| **`pathlib` + `re` + `glob`** | Zero extra dependencies; full control over `VALID_KEYS`, `first <= last`, cross-file audit checks, and `sort.jsonl` | Each layout spelled 3 times; no static conflict/ordering analysis; stale-file checks are opt-in |
| **`wend` 0.6.1** | Single t-string layout drives formatting, matching, discovery, validation; `EffectGraph` derives cross-set `claims_labels` ordering; `relate_runs` proves disjointness across chunks | Cannot enter/check open-output steps; rejects `PathUnion` in `Tree`; no dependent key domains; no receipts, standing, or `gather`; cannot express range-overlap or `first <= last` |
| **`data-steps-model@7cbd42d8`** | Catches leftover `.tmp` and stale unlisted files at exit; models interrupted `_move_part` retries via `Retained`; `History.gather` gates `claims_labels` on sealed, whole label runs; `crossings()` catches the `release`-suffix collision | False-alarm doubts on unowned `claims_refs`; `partial` compaction inputs poison `gather()`; shared append-only `manifest.jsonl` poisons `gather()` across chunks; ~1.9-2.9 s overhead on small batches; in-process `History` only (no crash/restart persistence) |
| **Polars Hive reading** | Fast typed column pruning when *reading* Hive-partitioned trees | Read-side only; `wikidata-pq` uses bare `{key}/` directories (not `language=en/`), does not address writing, compaction manifests, quarantine, or cross-set gating |
| **PyArrow `write_dataset`** | Fast Parquet writes with strict schema handling and `existing_data_behavior="error"` | No layout inversion/discovery, no static cross-run analysis, no multi-stage lineage or cross-set gating |
| **Snakemake** | Derives and *executes* rule DAGs from wildcard patterns; handles cross-set ordering natively | For data-dependent outputs (`routed/{table}/chunk_{n}.{ext}`, dynamic language/site keys), checkpoints degrade to opaque directories; does not inspect stale files or JSON-vs-Parquet fallback inside a checkpoint (doc comparison; not re-implemented here) |
| **`wikidata-pq`'s own `state.py` / `cross_run.py`** | Production-tested across real 23k-chunk dumps: flock-based cross-process coordination (`finalise.lock`), `wait_labels` polling, `groups.jsonl`/`sort.jsonl` durability across restarts | Path patterns scattered across modules (`config.py`, `dump.py`, `compact.py`, `sort_by_id.py`, `state.py`); invariants are maintained by convention and per-module asserts rather than unified declarations |

## 7. Negative Results, Friction Points & API Gaps

Every negative result below is backed by an executable test in
`tests/wikidata_workflow_test.py`:

1. **`wend` 0.6.1 cannot enter or check open-output steps**:
   `Step(src=..., out=tree.partition.bind(chunk=0))()` raises
   `MissingBindingError: Missing bindings: ['key', 'table']`. Outputs must be
   confirmed one path at a time.
2. **`wend` 0.6.1 rejects `PathUnion` inside `Tree` / `File()`**:
   `File(U(p5, p4), many=True)` raises `TypeError: Cannot use PathUnion as a
   path`. Supporting legacy 4-digit `chunks-0000-0002.parquet` alongside
   5-digit names forces a duplicate `Tree` entry (`compact_legacy`).
3. **`Match.path` and `Problem.path` are `str`, not `Path`**:
   Callers must wrap every `.path` in `Path(...)` before using `relative_to`.
4. **No dependent key domains inside one `Tree` entry**:
   `labels` accepts languages, `links` accepts sites, and `claims` accepts
   only `all`. A single `Tree` entry unions them and lets `labels/enwiki/` and
   `claims/en/` pass `Tree.validate()`, requiring an explicit `VALID_KEYS`
   check.
5. **Semantic range overlap is invisible to path-only analysis**:
   `relate_runs` reports `disjoint` (`"never"`) between
   `chunks-00000-00002.parquet` and `chunks-00002-00004.parquet`, and
   `"unknown"` between 5-digit and 4-digit templates.
6. **`data-steps`: `HeadParam` in `Runs(key=[...])` silently disables
   `owns()`**:
   Putting `work` (a root `Param`) in `key=["work", "release", "chunk"]` emits
   no warning at construction time, returns `owns() == False` for every port,
   and causes `Receipt.all()` to raise `UnsettledError` only after the run
   seals. Removing `work` from `key` fixes `owns()`, yet `History.gather(...,
   of=[...])` still requires `"work"` in `of`.
7. **`data-steps`: false-alarm doubts on unowned `claims_refs`**:
   After chunk 0 and chunk 1 both seal (writing distinct concrete files
   `12-Q1-Q7.parquet` and `12-Q9-Q15.parquet`), `History.since(write_0)` still
   reports `Doubt`s on `main_refs` and `scholar_refs`. Because `History.since`
   has no `ports=` filter, `_run_move` must filter `d.port` by hand.
   Moreover, `Doubt.path` stores the other run's *port name* rather than a
   distinct `by_port` attribute.
8. **`data-steps`: `partial` compaction input poisons `gather()`**:
   A group compaction run reads only chunks `[first..last]` in a shared
   `partitions/{table}/{key}/` directory. Without `partial`, exit checks
   demand every chunk be named; with `partial`, `History.gather` refuses the
   compaction output (`UnsettledError: which may have left files of ['src']`).
9. **`data-steps`: shared append-only `manifest.jsonl` poisons multi-chunk
   `gather()`**:
   Because `data/manifest.jsonl` and `compact/out/{table}/manifest.jsonl` are
   declared `Writable` across runs, every run appends to the same file. This
   also matches the limitation noted by the adversarial harness (`crossings()`
   flags `main_manifest` against every other port under unconstrained
   `release: str`).
10. **Not tested here**: `wikidata-pq`'s real `dump.write_chunk` with live
    23k-chunk dumps, Polars streaming sinks, Snakemake execution, and
    cross-process `History` persistence (the last is an explicit limitation of
    `data-steps-model@7cbd42d8`).

## 8. Reproducing

```bash
uv run --python 3.14 pytest tests/wikidata_workflow_test.py
uv run --python 3.14 python -m experiments.wikidata_workflow.benchmark
```

# Wikidata-PQ Workflow Adoption & Exact Output Parity Report

This report evaluates adopting `wend` on a realistic, deterministic four-stage
workflow modeled directly on `lmmx/wikidata-pq` (`afd65496`), comparing three
side-by-side implementations in `experiments/wikidata_workflow/`:

- **`baseline.py`**: faithful `pathlib` + `re` + `glob` mirroring actual
  `wikidata-pq` conventions (`CHUNK_RE`, `FILE_RE`, `chunk_range_name`,
  re-format validation to reject bad zero-padding/unknown keys, `audit/`
  sidecars, `quarantine/`, `state/chunk_{n}.jsonl`, and `cross_run.py`
  label-readiness gating).
- **`published_wend.py`**: the published `wend` 0.6.1 API on `origin/master`
  plus the non-breaking Milestone 1/2 `Tree` UX additions (`Tree.lenses()`,
  `Tree.validate(inspect_stray=True)`, structured `Problem.expr`/`bindings`).
  Zero imports from `wend._experimental`.
- **`successor_wend.py`**: the converged `wend._experimental.successor` API
  (cherry-picked from `wip/peer-api@6a685b01`; the Milestone 1
  `_vendor_data_steps.py` snapshot has been removed). Uses
  `History.since(ports=...)`, `Runs.enter(..., resting_on=...)`,
  `Doubt.by_port`, the scoped R7 non-`makes` rule for shared append-only
  `manifest.jsonl`, and `HeadParam` warning checks.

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
chunks, **547 files** total including `quarantine/chunk_3.parquet`) and on the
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

| Implementation | Non-blank LOC (M1 -> M2) | `re.compile` | Glob literals | Path f-strings | Path t-strings | `/` joins | Total pattern sites |
|---|---:|---:|---:|---:|---:|---:|---:|
| `baseline.py` | 337 -> 337 | 14 | 11 | 11 | 0 | 19 | **36** |
| `published_wend.py` | 364 -> 376 | 0 | 0 | 1 | 16 | 24 | **17** |
| `successor_wend.py` | 434 -> 439 | 0 | 2 | 0 | 16 | 41 | **18** |

Notes on honesty:
- `baseline.py` spells each layout in **3 places** (f-string formatter,
  regex parser, glob pattern). `published_wend.py` and `successor_wend.py`
  eliminate all 14 `re.compile` calls and drop total pattern sites from
  **36 -> 17** (`-53%`) and **36 -> 18** (`-50%`).
- `successor_wend.py` retains **2 glob literals** in the explicit
  `require_gather=False` fallback branch of `_run_claims_labels`
  (`hub/labels/*/*.parquet`).
- Total non-blank LOC is slightly higher in `published_wend.py` (376 vs 337)
  and `successor_wend.py` (439 vs 337) because of explicit `Step`/`Runs`
  declarations, cross-set planning, `rebase_lenses()`, semantic range checks,
  and workarounds for remaining gaps below. Wend removes *duplicated path
  spellings*, not total pipeline code.

## 4. Hazard Detection Matrix

| Hazard | `baseline.py` | `published_wend.py` | `successor_wend.py` (`successor@6a685b01`) |
|---|---|---|---|
| Overlapping chunk ranges (`chunks-00000-00002` vs `chunks-00001-00002`) | Detected post-hoc in `validate_set()` | Detected post-hoc in `validate_set()`; **MISSED** statically by `relate_runs` (`"never"`) | Same: path-disjoint ranges are invisible to path-only `crossings()` |
| Mixed 4-digit & 5-digit range widths | Detected in `validate_set()` | Detected in `validate_set()` via separate `compact_legacy` entry; `relate_runs` returns `"unknown"` | Same |
| Inverted range (`chunks-00005-00002.parquet`) | Rejected as stray | Matched by `compact_file`, caught by explicit `f_i > l_i` check | Same |
| Stale `routed/claims/chunk_n.parquet` or `.tmp` left on rerun | Only if caller calls `validate_set()` | Only if caller calls `validate_set()` | **Caught automatically at run exit** (`ensures(Absent)` + ownership scan refuses to seal) |
| Unlisted stale `routed/labels/chunk_n.json` left on rerun | Only if caller calls `validate_set()` | Only if caller calls `validate_set()` | **Caught automatically at run exit** (unlisted file in owned family aborts run) |
| Cross-set `claims_labels` started before `scholar` labels finish | Runtime check on `state/sort.jsonl` (`check_claims_labels_gate`) | **Derived statically** by `EffectGraph` (`claims_labels` depends on both `sort_labels_main` & `sort_labels_scholar`) | **Enforced atomically** by `History.gather()` + `Runs.enter(..., resting_on=(main_whole, scholar_whole))` |
| `{release}-scholar` suffix collision (`release="20260928-scholar"` collides with `scholar` of `"20260928"`) | **Missed** | **Missed** unless modeled with `release: str` across releases | **Caught statically** by `write_runs.crossings()` when `release` is `str` |
| Malformed names (`chunk_01`, `chunk_abc`, `ZZ`, `chunk_00`) | All 4 rejected as stray | Default `validate()` collapses `partitions/labels/ZZ` & `quarantine`; `validate(inspect_stray=True)` surfaces `partitions/labels/ZZ/chunk_0.parquet` as `misfiled` (note: wrong-padding `quarantine/chunk_00.parquet` still stays under `extra quarantine`) | Same |
| Table/key domain mismatch (`labels/enwiki`, `claims/en`) | Rejected as stray | **Missed by `Tree.validate()` alone**; caught by explicit `VALID_KEYS[table]` check | Same |
| Partial rerun missing `audit/labels/chunk_1.parquet` | Detected in `validate_set()` | Detected in `validate_set()` | Enforced if `audit` is produced in the same sealed run |
| Interrupted `_move_part` retry after partial move | Manual idempotency | Manual idempotency | **Handled via `run.keep()`**; receipt records `Retained` (after sub-second 20 ms tick) |
| Shared append-only `manifest.jsonl` on per-key `gather()` | N/A | N/A | **Fixed in M2 scoped R7**: `gather(move, placed, ...)` succeeds while `gather(move, manifest, ...)` is still refused |
| Unrelated `claims_refs` doubts before `move` | N/A | N/A | **Fixed in M2**: `History.since(written, ports=consumed_ports)` returns `stands=True` |

## 5. Timing Measurements (M1 vs M2)

Measured on Python 3.14.10, Polars 2.0.0, Linux (overlayfs):

### End-to-end workflow execution

| Batch | Chunks | Group size | `baseline.py` (M1 -> M2) | `published_wend.py` (M1 -> M2) | `successor_wend.py` (M1 -> M2) |
|---|---:|---:|---:|---:|---:|
| `6-chunks` (`bmxqsb`) | 6 | 2 | 1.40 s -> 1.06 s | 0.98 s -> 1.14 s | 2.95 s -> 2.72 s |
| `12-chunks` (`bmxqsb` x2) | 12 | 3 | 3.12 s -> 1.89 s | 2.02 s -> 1.94 s | 4.90 s -> 4.58 s |
| `24-chunks` (`bmxqsb` x4) | 24 | 4 | 3.37 s -> 3.68 s | 3.75 s -> 3.62 s | not run |

Note: `baseline.py` and `published_wend.py` are dominated by Parquet I/O;
differences across runs reflect filesystem variance rather than a speed gap.
`successor_wend.py` adds ~1.7-2.6 s for exit directory listings, stat
comparisons, and `_may_touch` checks. `plan_static()` improved slightly from
**1.72 s -> 1.59 s**.

### Partition discovery

| Tree | Files | `baseline.py` (glob+regex+reformat) | Bare glob+regex | `published_wend.py` |
|---|---:|---:|---:|---:|
| `24-chunks` | 468 | 14.7 ms (31.3 µs/file) | 8.4 ms (17.9 µs/file) | 3.3 ms (7.1 µs/file) |
| Synthetic | 1,440 | 41.9 ms (29.1 µs/file) | 24.8 ms (17.3 µs/file) | 7.3 ms (5.1 µs/file) |

### `EffectGraph` planning (compaction groups)

| Groups (`labels`) | M1 Elapsed | M2 Elapsed (with prefix index) | Conflicts |
|---:|---:|---:|---:|
| 10 | 3.0 ms | 3.2 ms | 0 |
| 30 | 20.5 ms | 22.2 ms | 0 |
| 60 | 68.5 ms | 76.3 ms | 0 |

Honest note: for `compact_file` at N <= 60 groups, prefix-index setup overhead
slightly outweighs pair pruning (~2-8 ms difference). The prefix index pays off
sharply on larger disjoint multi-stage graphs (see
`experiments/scale_audit/REPORT.md`).

## 6. Comparison Across Tools

| Tool | What it actually gives `wikidata-pq` | Where it stops |
|---|---|---|
| **`pathlib` + `re` + `glob`** | Zero extra dependencies; full control over `VALID_KEYS`, `first <= last`, cross-file audit checks, and `sort.jsonl` | Each layout spelled 3 times; no static conflict/ordering analysis; stale-file checks are opt-in |
| **`wend` 0.6.1 (+ M2 `Tree` UX)** | Single t-string layout drives formatting, matching, discovery, rebasing (`Tree.lenses()`), and validation (`validate(inspect_stray=True)`); `EffectGraph` derives cross-set `claims_labels` ordering; `relate_runs` proves disjointness across chunks | Cannot enter/check open-output steps; rejects `PathUnion` in `Tree`; no dependent key domains; no receipts, standing, or `gather`; cannot express range-overlap or `first <= last` |
| **`wend._experimental.successor`** | Catches leftover `.tmp` and stale unlisted files at exit; models interrupted `_move_part` retries via `Retained`; `History.gather` + `resting_on=` gate `claims_labels` atomically; `since(ports=)` eliminates false-alarm `claims_refs` doubts; scoped R7 stops append-only `manifest.jsonl` from poisoning per-key `gather()`; `HeadParam` in `key=` warns; `crossings()` catches the `release`-suffix collision | `partial` compaction inputs still poison `gather()`; ~1.7-2.6 s overhead on small batches; in-process `History` only (no crash/restart persistence); `//` normalized only inside `successor.py`, not `wend.relate` |
| **Polars Hive reading** | Fast typed column pruning when *reading* Hive-partitioned trees | Read-side only; `wikidata-pq` uses bare `{key}/` directories (not `language=en/`), does not address writing, compaction manifests, quarantine, or cross-set gating |
| **PyArrow `write_dataset`** | Fast Parquet writes with strict schema handling and `existing_data_behavior="error"` | No layout inversion/discovery, no static cross-run analysis, no multi-stage lineage or cross-set gating |
| **Snakemake** | Derives and *executes* rule DAGs from wildcard patterns; handles cross-set ordering natively | For data-dependent outputs (`routed/{table}/chunk_{n}.{ext}`, dynamic language/site keys), checkpoints degrade to opaque directories; does not inspect stale files or JSON-vs-Parquet fallback inside a checkpoint (doc comparison; not re-implemented here) |
| **`wikidata-pq`'s own `state.py` / `cross_run.py`** | Production-tested across real 23k-chunk dumps: flock-based cross-process coordination (`finalise.lock`), `wait_labels` polling, `groups.jsonl`/`sort.jsonl` durability across restarts | Path patterns scattered across modules (`config.py`, `dump.py`, `compact.py`, `sort_by_id.py`, `state.py`); invariants are maintained by convention and per-module asserts rather than unified declarations |

## 7. M1 Gaps: Closed vs Remaining

**Closed in Milestone 2 (`6a685b01` + `7c51d0f`):**
- `Tree.lenses(new_root)` removes `getattr` rebasing loops (`published_wend.rebase_lenses`).
- `Tree.validate(inspect_stray=True)` surfaces valid-basename files inside stray directories with `expr`/`bindings`.
- `History.since(receipt, ports=...)` scopes out unrelated `claims_refs` doubts.
- `Doubt.by_port` replaces the ambiguous `Doubt.path`.
- `Runs(...)` emits a `WendWarning` when a `HeadParam` in `key=` disables `owns()`.
- Scoped R7 non-`makes` rule allows `gather(move, placed)` while still refusing `gather(move, manifest)`.
- `Runs.enter(..., resting_on=...)` checks upstream `Whole`/`Receipt` atomically at entry.

**Still open (honest limitations):**
1. **Published 0.6.1 cannot enter or check open-output steps** (`MissingBindingError: Missing bindings: ['key', 'table']`).
2. **Published 0.6.1 rejects `PathUnion` inside `Tree` / `File()`** (`TypeError: Cannot use PathUnion as a path`), forcing a duplicate `compact_legacy` entry for 4-digit release `20260928` files.
3. **`Match.path` and `Problem.path` remain `str`, not `Path`**.
4. **No dependent key domains inside one `Tree` entry** (`labels/enwiki` and `claims/en` still need `VALID_KEYS[table]`).
5. **Semantic range overlap is invisible to path-only analysis** (`relate_runs` returns `disjoint` on `chunks-00000-00002` vs `chunks-00002-00004`, and `unknown` on 5-digit vs 4-digit templates).
6. **`validate(inspect_stray=True)` nuance**: `partitions/labels/ZZ/chunk_0.parquet` is reported as `misfiled` matched against `data/routed/chunk_{chunk:d}.parquet` (first entry with matching basename), while malformed-padding `quarantine/chunk_00.parquet` stays collapsed under `extra quarantine`.
7. **`partial` compaction inputs still poison `gather()`** (`UnsettledError: which may have left files of ['src']`).
8. **Cross-process / restart `History` persistence** is still absent from `successor.py`.
9. **`HeadParam` in `key=` still requires `"work"` in `gather(..., of=[...])`** when `work` is shared.
10. **Sub-second retention tick**: immediate retries within 20 ms produce `Unverified` rather than `Retained` unless time advances past the filesystem tick.

## 8. Exported Lean 4 Traces

`export_traces.py` generates `experiments/wikidata_workflow/wikidata_traces.jsonl`
(6 traces in `semantics.md` JSONL format recorded directly from
`wend._experimental.successor@6a685b01` on disk):

1. `wd_write_and_check_clean`
2. `wd_write_stale_tmp_aborts`
3. `wd_move_retry_retained`
4. `wd_shared_manifest_scoped_gather` (scoped R7 showcase)
5. `wd_cross_set_claims_labels_gate`
6. `wd_partial_compact_refused`

## 9. Reproducing

```bash
uv run --no-sync --python 3.14 pytest tests/wikidata_workflow_test.py
uv run --no-sync --python 3.14 python -m experiments.wikidata_workflow.benchmark
uv run --no-sync --python 3.14 python -m experiments.wikidata_workflow.export_traces
```

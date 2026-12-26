# 2026-12-26: Small-step operational semantics and crash-resume equivalence

Experimental research prototype in `wend._experimental.resumable_exec` (branch
`research/resumable-parallel-semantics`, base `5b2582ddf46215bdb095334506bc4104f20990ab`).
No core `src/wend/*.py` files, contracts, or release artifacts are modified.

Labels: **[Definition]**, **[Fact]**, **[Proven]**, **[Measured]**, **[Refuted]**,
**[Open]**, **[Proposal]**.

## 1. Epistemic discipline (PR #165)

- **[Definition]** Four distinct artifacts are kept strictly separate across types and
  control flow:
  1. `StaticCertificate` — pre-launch analysis from `wend._experimental.runs.between`,
     carrying explicit `assumptions=("builtin_values", "declared_effects",
     "lexical_identity", "closed_world")` and a 4-answer status
     (`"conditional" | "witnessed" | "unknown"` — never bare `"proved"` for cross-run
     claims depending on `builtin_values`).
  2. `CheckEvent` — point-in-time filesystem observation at a cut (`exists`, `kind`,
     `inode_id`, `partial`, `manifest_tail_torn`).
  3. `RuntimeReceipt` — per-step completion receipt emitted only after micro-steps run,
     always carrying `verdict="witnessed"`.
  4. `TraceAuditReport` — output of the independent operational trace checker
     `audit_trace`, which imports zero code from `wend.effects`, `wend.relate`, or static
     certificates and always reports `answer_kind="witnessed"` scoped to
     `("finite_observed_trace_only",)`.

## 2. Small-step operational model

- **[Definition]** State `σ = (dentries, inodes, alloc, alloc_history, pending_alloc,
  trace, receipts, crashes, epoch)` separates POSIX directory entries from inodes so
  symlinks, hardlinks, `O_CREAT|O_TRUNC` temp replacements, and in-place mutations behave
  faithfully.
- **[Definition]** Concrete micro-step labels `σ --ℓ--> σ'`:
  `Mkdir`, `WriteTmp`, `DirectWrite`, `AtomicRename`, `Unlink`, `AppendManifest`
  (supporting torn tails without trailing `\n`), `RepairManifestTail`, `AllocNext`
  (stateful injective `_Numbering.advance` counter), `WriteWalIntent`, `Crash(cut_id,
  reset_volatile_alloc)`, `ExternalMutate(write|delete|replace|corrupt)`,
  `AliasLink(symlink|hardlink)`, and `ReadFile`.
- **[Definition]** Volatile vs durable allocator state: `AllocNext` appends to
  `pending_alloc`; only a non-torn `WriteWalIntent` or `AppendManifest` flushes
  `pending_alloc` into durable `alloc_history`. `Crash(reset_volatile_alloc=True)` clears
  in-memory `alloc` and `pending_alloc`, modeling process death faithfully.
- **[Definition]** Three equivalence / bisimulation relations:
  - **Exact clean-equivalence (`≡_clean`)**: equal canonical file tree and exact bytes,
    non-torn equal manifests (order-sensitive by default), and injective durable allocator.
  - **`ResidualSet`-equivalence (`≡_res(S)`)**: exact equality outside declared residual
    family `S` (`claims_refs/`), `clean ∩ S ⊆ resumed ∩ S` with matching bytes, and
    `stale = (resumed \ clean) ⊆ S`. Always labeled `answer_kind="conditional"`.
  - **Interleaving bisimulation (`≈_α`)**: equivalence across worker interleavings
    (`sequential`, `round_robin`, `reverse`, `interleave_pairs`).

## 3. Recovery protocols compared

Three protocols are executed over the full `WRITE -> COLLECT` Wikidata-pq pipeline
(optional `main`/`scholar`, dynamic `table × ext`, JSON-fallback `"x"` chunks, passing
`.tmp`/`.rowgroups` files, unreplaceable `claims_refs/` with `.tmp`, and `replace`
cleanup of stale chunk-owned `routed/` files):

- `naive`: `DirectWrite`, unguarded `AppendManifest`, no torn-tail repair, no WAL, no
  dedup.
- `move_then_log`: `WriteTmp -> AtomicRename`, `replace` cleanup, then `AppendManifest`
  with no WAL intent record.
- `wal_idempotent`: tail repair (`RepairManifestTail`) and temp/passing-file GC on resume,
  durable allocator floor reconstruction from manifests + WAL intents, `WriteWalIntent`
  before `AtomicRename`, idempotent replay, and manifest dedup by `chunk_id`.

## 4. Measured results

- **[Measured]** `uv run --no-sync pytest tests/resumable_exec_test.py -v`:
  **31 passed in 6.80s** (including all 16 `(m, s, b, x) × (m, s, b, x)` rerun
  transitions, exhaustive Wikidata-pq and NYC Taxi crash suites, and **14/14
  deterministic mutants killed**).

- **[Measured]** Wikidata-pq execution & exhaustive crash-cut scaling
  (`bench/resumable_exec_bench.py`, `pattern="bmx"`):

  | `N` | steps | `run_ms` | `audit_ms` | cuts | `crash_ms` | `ms/cut` |
  |---:|---:|---:|---:|---:|---:|---:|
  | 2 | 136 | 2.48 | 0.43 | 137 | 831.0 | 6.07 |
  | 4 | 292 | 4.67 | 0.71 | 293 | 3460.2 | 11.81 |
  | 8 | 556 | 9.11 | 1.26 | (557) | — | — |
  | 16 | 1132 | 19.33 | 2.53 | (1133) | — | — |
  | 32 | 2236 | 39.40 | 4.76 | (2237) | — | — |

  Clean execution and trace auditing scale linearly `O(N)`. Exhaustive cut-point crash
  testing runs `L + 1` full crash+resume+audit traces, so cost scales quadratically
  `O(L²) = O(N²)`.

- **[Measured]** Recovery protocol comparison on 2 chunks `(b, m) -> (b, s)` with
  `inject_torn_on_manifest=True`:

  | protocol | cuts | `clean_ok` | `res_ok` | `audit_ok` | `ms` |
  |---|---:|---:|---:|---:|---:|
  | `naive` | 88 | 32 | 32 | 70 | 451.9 |
  | `move_then_log` | 135 | 68 | 106 | 105 | 813.4 |
  | `wal_idempotent` | 137 | 95 | **137** | **137** | 825.9 |

  The 42 non-`clean_ok` cuts under `wal_idempotent` are all uncommitted post-`claims_refs`
  cuts where chunk 1 changed `m -> s` (dropping `claims`), leaving its stale `claims_refs/`
  file strictly inside the declared residual set. `wal_idempotent` achieves **100%**
  residual equivalence and **100%** trace-audit safety at **+1.5%** wall-clock overhead
  over `move_then_log`.

- **[Measured]** Parallel `WRITE` interleaving space pricing (`k = 54` micro-steps/worker):

  | `W` | `k/worker` | full multinomial `(W·k)!/(k!)^W` | sampled schedules ok | `ms` |
  |---:|---:|---:|---:|---:|
  | 1 | 54 | 1 | 4/4 | 4.68 |
  | 2 | 54 | ~10^31.4 | 4/4 | 8.28 |
  | 4 | 54 | ~10^126.5 | 4/4 | 16.68 |
  | 8 | 54 | ~10^381.7 | 4/4 | 32.50 |

  Full interleaving enumeration is computationally impossible for real chunks, which
  explains why pre-launch static certificates (`StaticCertificate`) and sampled runtime
  trace audits (`audit_trace`) are both necessary and distinct.

- **[Measured]** NYC Taxi scaling (`parallel-partition -> dynamic-compact -> purge`):

  | months | steps | `run_ms` | `audit_ms` | cuts | `crash_ms` | `purged_fail` |
  |---:|---:|---:|---:|---:|---:|---:|
  | 3 | 27 | 0.66 | 0.06 | 25 | 22.2 | 3 |
  | 6 | 57 | 1.04 | 0.12 | 52 | 97.5 | 6 |
  | 12 | 117 | 1.98 | 0.21 | 106 | 349.2 | 12 |
  | 24 | 237 | 3.87 | 0.42 | (238) | — | — |
  | 36 | 357 | 5.61 | 0.67 | (358) | — | — |

## 5. Failed routes / counterexamples

- **[Refuted]** *`naive` recovery protocol*: fails on partial direct writes (readers see
  truncated bytes), torn manifest tails (`audit_trace` flags `torn_manifest`), and
  concurrent `COLLECT` (`write_write_conflict` on `manifest.jsonl` /
  `manifest.split.jsonl`). Only 32/88 cuts satisfy residual equivalence under torn tails.
- **[Refuted]** *`move_then_log` without WAL*: crashing between `AtomicRename` and
  `AppendManifest` leaves an orphan numbered file in `data/` with no manifest record.
  Resume re-allocates a fresh number and fails both `≡_clean`, `≡_res`, and `audit_trace`
  (`orphan_moved_file`). 106/135 cuts pass residual equivalence; 29 fail.
- **[Refuted]** *`partition_naive` (fixed `part-0.parquet` in NYC Taxi)*: parallel
  interleaving loses January spilled trips and fails `audit_trace`
  (`write_write_conflict`).
- **[Refuted]** *Lexical-only or inode-only trace checking*:
  - Checking only lexical paths misses symlinked directory aliasing
    (`/alias/dir/out.parquet` vs `/real/dir/out.parquet`).
  - Checking only `inode_id` misses `WriteTmp` + `AtomicRename` conflicts that create
    distinct inodes at the same resolved path (`part-0.parquet`), and disabling inode
    tracking misses hardlink collisions sharing one inode across distinct paths.
  - Both resolved path **and** `inode_id` must be tracked together.
- **[Refuted]** *Retaining volatile pre-WAL `AllocNext` across a crash cut* (caught by our
  own exhaustive test at cut 170): before the fix, crashing between `AllocNext` and
  `WriteWalIntent` left uncommitted `(key='1', num=1)` in `alloc_history`, causing a false
  non-injectivity error when resumed chunk 1 switched `m -> s` and chunk 2 legitimately
  received `main=1`. Separating `pending_alloc` from durable `alloc_history` fixed both
  the simulator and `audit_trace`.
- **[Proven]** *Impossibility 1 (exact `≡_clean` on `claims_refs/`)*: when an uncommitted
  chunk changes entity range (`v1 -> v2`) or drops `claims` after writing `claims_refs/`,
  no protocol without external provenance/GC can restore exact clean-equivalence
  (`test_impossibility_1_claims_refs_cannot_be_clean_equivalent`).
- **[Proven]** *Impossibility 2 (uncoordinated external writers)*: even with `WriteTmp`,
  `AtomicRename`, and `wal_idempotent`, an `ExternalMutate` corrupting or replacing a
  file defeats clean-equivalence and raises `external_interference` / `external_read_race`
  (`test_impossibility_2_external_writer_defeats_clean_equivalence`).
- **[Proven]** *Impossibility 3 (destructive `purge` before downstream completion)*:
  unlinking raw source inputs before `compact` finishes makes post-`purge` crash recovery
  unconditionally fail (`FileNotFoundError: already purged`, verified at every month scale
  `3, 6, 12`).

## 6. Deterministic mutation suite

**[Measured]** 14/14 deterministic mutants killed (100% kill rate) in
`tests/resumable_exec_test.py::test_mutation_suite_all_14_killed`:
`M01_skip_torn_tail_repair`, `M02_skip_wal_intent`, `M03_skip_manifest_dedup`,
`M04_non_atomic_direct_write`, `M05_skip_replace_cleanup`, `M06_non_injective_alloc`,
`M07_concurrent_collect`, `M08_naive_taxi_partition`, `M09_purge_before_compact`,
`M10_checker_ignores_hardlink`, `M11_checker_ignores_symlink`,
`M12_checker_ignores_partial`, `M13_checker_ignores_external`, and
`M14_equiv_ignores_residual`.

## 7. Open limitations

- **[Open]** The virtual store models POSIX inode/dentry/symlink/hardlink semantics in
  memory without real power-loss write reordering, fsync omission faults, or NFS/object
  store eventual consistency.
- **[Open]** Interleaving verification samples 4 deterministic schedules rather than
  exploring partial-order-reduced equivalence classes across arbitrary `W`.
- **[Open]** `claims_refs/` garbage collection is not modeled; only `ResidualSet`
  containment is proved.

## 8. Reviewable implementation proposal

**[Proposal]** If any piece of this prototype is promoted after review (not proposed for
this branch):
1. Keep `StaticCertificate`, `CheckEvent`, `RuntimeReceipt`, and `TraceAuditReport` as
   separate non-interchangeable types with explicit 4-answer status (`conditional`,
   `witnessed`, `unknown`) and explicit assumption tuples.
2. Add a small, standalone operational trace auditor helper (checking both resolved path
   and `(st_dev, st_ino)`, torn JSONL tails, leftover `.tmp` files, and allocator
   injectivity) that can consume `strace` logs from `bench/runs_wikidata_pq.py` without
   importing `wend.effects` or `wend.relate`.
3. Pair `Runs(..., replace=...)` with an optional write-ahead intent / torn-tail-repair
   reference helper for multi-file `move_then_log` stages (like `COLLECT`), explicitly
   requiring callers to either declare a `ResidualSet` for non-key-owned open families
   (`claims_refs/`) or attach external provenance/GC.

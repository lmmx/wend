# 2026-12-26: Evidence scoped to a successful whole step

This entry documents `wend._experimental.step_receipt` (with static stub
`src/wend/_experimental/step_receipt.pyi`), a transactional whole-step receipt
system building critically on the open gaps of PR #145 (`wend._experimental.steps`,
`docs/journal/2026-12-24-step-evidence.md`) without modifying core `src/wend/*.py`.
Nothing here changes public API or `docs/SEMANTICS.md`.

Labels: **[Definition]**, **[Fact]**, **[Proven]**, **[Measured]**, **[Refuted]**,
**[Open]**, **[Proposal]**.

## 1. Formal model and typestate lifecycle

- **[Definition] Single-step typestate.** `begin_step(spec, env, open=...)` checks
  all fixed/non-open ports and returns an active `InFlight` handle (never on entry
  failure). `InFlight` transitions irrevocably to exactly one terminal state:
  - sealed `StepReceipt` via `InFlight.finish()`, only after every fixed port,
    touched open port, branching-port ending, write-attribution check, and temp
    cleanup passes; or
  - `Aborted` via exception, exiting the `with` block without `finish()`, explicit
    `abort()`, or any failure inside `finish()`.
  On transition to either terminal state, every `InFlightCheck` and `TempHandle`
  minted during that attempt becomes invalid (`valid == False`; `.atoms` and
  `.bases` raise `AbortedStepError` after abort and `LifecycleError` after seal).

- **[Definition] Explicit port roles.** `StepSpec` pairs port names with distinct
  `PortSpec` instances:
  - `FixedPort`: all parameters bound on entry (`run[port]` → `InFlightCheck`,
    `receipt[port]` → `ExitReceipt`).
  - `OpenPort`: dynamically discovered parameters bound in-body via `run.at(port, **open)`
    (`receipt.all(port)` → `tuple[tuple[dict[str, Any], ExitReceipt], ...]`).
  - `TempPort`: transient open-key or fixed scratch files (e.g. `claims_refs/*.tmp`,
    `routed/chunk_{chunk}.tmp`, `routed/claims/chunk_{chunk}.rowgroups`) registered
    with `begin_temp()` and required `Absent` at `finish()`. With `scan_temps=True`,
    `finish()` also checks fixed temp paths via `lstat` and scans open temp paths
    via `glob`, rejecting unregistered orphan temps with `UncleanTempError`.
  - `OptionalPort` (`made | gone`), `FallbackPort` (`made | gone | fallback`, allowing
    a variant suffix path such as `.json` when Parquet fails), and general
    `BranchingPort`. Every ending must refine the port's base: same path (except
    declared `FallbackPort` variant tags), identical `requires` atoms and `Under`
    bases, and `ensures >= base.ensures`. No duplicate ending signatures are allowed.

- **[Definition] Exhaustive sum outcomes (no quiet `None`).** Every branching port
  instance must be resolved explicitly via `run.resolve(port, tag, **open)`. Calling
  `finish()` with any unresolved instance raises `MissingEndingError` and aborts the
  attempt. On a sealed `StepReceipt`, `receipt.outcome(port)` returns a discriminated
  union (`MadeOutcome | GoneOutcome` for `OptionalPort`, `MadeOutcome | GoneOutcome |
  FallbackOutcome` for `FallbackPort`) rather than `Confirmed | None`. When a
  `FallbackPort` resolves to a variant tag (e.g. JSON fallback), `finish()` also
  confirms the unselected primary path is `Absent` (recording `cleared_primary` on
  `FallbackOutcome`); when it resolves to `made` or `gone`, unselected variant paths
  must be `Absent`.

- **[Definition] Sound `may_delete` and optional directory-absence.** `EffectProfile`
  computes the join of verbs across the port's base expression and *all* declared
  endings (plus `{"create", "write", "delete"}` for `TempPort`). Whenever any ending
  ensures `Absent` without `requires(Absent)`, `may_delete=True` and `"delete"` is
  in `EffectProfile.verbs`. Unless the port's base restricts `File` in `requires` (and
  no ending declares `Dir`), `may_delete_dir=True` and `affects_descendants=True`.
  When such a port resolves to `Absent`, `StepReceipt.descendant_invalidations` emits
  `DescendantInvalidation(dir_path, port_name, reason)`, and
  `receipt.may_invalidate_descendant(target)` answers `("conditional", True,
  ("declared_effects", "lexical_identity"))` for any path lexically at or below
  `dir_path` without `..` traversal.

- **[Definition] Separation of static declarations, check events, receipts, and the
  4 answer kinds.** Following PR #165 §1:
  - Static declarations (`PortSpec`, `EffectProfile`) perform no I/O.
  - Point-in-time check events (`wend.Checked`, `wend.Confirmed`) state only what one
    lookup observed at one instant. `ExitReceipt.to_confirmed()` projects out the
    underlying `Confirmed` explicitly; `InFlightCheck` has no conversion and no
    `__fspath__` or `/` join.
  - Pre/post snapshots `PreSnapshot(exists, lstat_exists, is_symlink, is_dir,
    realpath, dev, ino, size, mtime_ns, ctime_ns, sha256, indeterminate, fs_kind)`
    produce an `AttributionReport(status, answer_kind, reason, assumptions, pre, post)`:
    - identical pre/post snapshot on a materialized ending raises `StaleOutputError`
      (or yields `answer_kind="unknown"` when `allow_noop=True` or
      `strict_attribution=False`);
    - observed creation, inode replacement, byte/size change, or metadata change
      always reports `answer_kind="conditional"` with assumptions
      `("no_external_writer", "declared_effects", "lexical_identity",
      "no_inode_reuse_race")`, never unconditional `"proved"`;
    - symlink target drift (`realpath` changed) raises `AttributionError` when
      `strict_attribution=True` and reports `answer_kind="unknown"` otherwise;
    - `remained_absent` reports `"witnessed"` with `("point_in_time_check",)`;
    - `unlisted_reports` and `temp_scan_reports` are strictly separate `UnlistedReport`s
      carrying `answer_kind="conditional"` and `"closed_listing"` when scanned, or
      `"unknown"` when `scan_temps=False`.

## 2. Real pipelines previously unrepresentable in PR #145

- **[Fact] Full Wikidata `write_chunk`.** `tests/step_receipt_test.py` models both
  `main` and `scholar` sets with 4-way combined `(main?, scholar?)` optional endings
  (`neither`, `main_only`, `scholar_only`, `both`), dynamic `{table} × {ext}` open
  outputs, the **JSON-fallback branch** on `claims` (`FallbackPort` with variant
  `.json` suffix, explicitly noted missing in PR #145 §3), all five temp ports
  (`part_tmp`, `built_tmp`, `term_tmp`, `rowgroups`, and dynamic open
  `claims_refs/{rows}-{fk}{first}-{lk}{last}.tmp`), and non-key-owned `refs_out`.
  All 9 rerun transitions across `{main_only, scholar_only, both} × {main_only,
  scholar_only, both}`, the 4th `(gone, gone)` outcome, and all 4 JSON-fallback
  transitions (`parquet → json_fallback`, `json_fallback → parquet`,
  `json_fallback → gone`, `gone → json_fallback`) pass. Unremoved stale `.parquet`
  during JSON fallback, orphan `claims_refs/*.tmp`, leftover `.rowgroups`, and stale
  `chunk_0.parquet` masquerades are each refused.

- **[Fact] NYC Taxi `partition` open-output sealing.** Models fixed `raw` input port,
  dynamic spilled-month `trips/service={service}/year={y:04d}/month={m:02d}/
  from-{fy:04d}-{fm:02d}.parquet` outputs, and `.tmp` staging port. Covers multi-month
  spills, empty raw files (0 outputs sealed cleanly), and leftover `.tmp` rejection.

- **[Fact] Remote `fsspec` stores.** `test_fsspec_memory_fs_metadata_attribution`
  verifies `wend.fs.FsspecFS` wrapping an isolated `MemoryFileSystem` (`store = {}`,
  `pseudo_dirs = [""]`): creation yields `answer_kind="conditional"`, stale remote
  metadata raises `StaleOutputError`, and `os.fspath(receipt.to_confirmed())` raises
  `TypeError` for non-local evidence.

## 3. Failed routes, executable counterexamples, and impossibility results

- **[Refuted] PR #145 stale-file masquerade.** If run 1 writes `chunk_0.parquet` and
  run 2 skips writing while claiming `made`, PR #145-style `made.confirmed()` succeeds
  silently (`test_counterexample_pr145_stale_file_masquerade`). `step_receipt`
  rejects it with `StaleOutputError` because `pre` and `post` snapshots match.

- **[Refuted] PR #145 quiet `None` on forgotten `end()`.** Calling `finish()` without
  naming an ending returns `None` for both `made` and `gone` in PR #145
  (`test_counterexample_pr145_forgotten_end_quiet_none`). `step_receipt` raises
  `MissingEndingError`.

- **[Refuted] Leaking in-flight `at()` evidence from an aborted step.** Returning a
  plain `wend.Checked` from `at()` leaves the object indistinguishable and readable
  after a mid-body crash (`test_counterexample_leaking_in_flight_at_from_aborted_step`).
  `step_receipt` both separates `InFlightCheck` statically from `ExitReceipt` /
  `Checked` / `Confirmed` and revokes it at runtime on abort (`AbortedStepError`).

- **[Refuted] `create`-only effect on optional directory ports.** Core
  `Step(part=d_base).effects()` reports `frozenset({"create"})` without `"delete"`
  (`test_counterexample_optional_dir_absent_breaks_descendant_fact`), missing both
  deletion and descendant invalidation when an optional directory ends `Absent`.
  `step_receipt` derives `may_delete=True`, `may_delete_dir=True`,
  `affects_descendants=True` and emits `DescendantInvalidation`.

- **[Refuted] Naive `mtime_ns`-only stale detection.** Overwriting a file in place
  with equal length, different bytes, and restored `mtime_ns` (`os.utime`) fools
  `(ino, size, mtime_ns)` comparisons
  (`test_counterexample_naive_mtime_only_misses_same_mtime_rewrite`). Including
  SHA-256 distinguishes the rewritten content.

- **[Refuted] Unconditional user-space write attribution (impossibility result).**
  Without kernel write provenance, pre/post snapshots cannot distinguish a step's own
  write from (a) an external writer emitting identical intended bytes between `pre`
  and `post` (`test_impossibility_identical_byte_external_race_never_unconditional`),
  or (b) an external unlink-and-recreate reusing a freed inode number (demonstrated in
  `_SmallWorldFS(reuse_inodes=True)` inside
  `test_independent_small_world_operational_model`: 20 / 20 external-writer races
  indistinguishable by snapshots alone). Attribution is therefore always labeled
  `conditional` with explicit assumptions.

- **[Refuted] Catch-all `BranchingPort` overload in `.pyi` (caught during Phase 2).**
  Initially, `OptionalPort` and `FallbackPort` subclassed `BranchingPort`, which had
  a fallback overload `resolve(self, port: BranchingPort, tag: str)`. Both
  `pyright@1.1.414` and `ty@1.5.0` fell through to that overload and silently accepted
  `run.resolve(part, "bogus")` and `run.resolve(part, "fallback")`. Introducing
  `_BaseBranchingPort` with sibling `OptionalPort`, `FallbackPort`, and
  `BranchingPort` in `step_receipt.pyi` closed the gap in both checkers.

- **[Refuted] Missing fixed `TempPort` scan and contradicting variant `ensures`
  (caught during Phase 2).** Early drafts skipped `_glob_unlisted` for `TempPort`s
  with no remaining open parameters (such as `routed/chunk_0.tmp`) and called
  `vexpr.ensures(Absent)` on variant expressions that already declared `Exists`.
  Fixed by stat-checking fixed temp ports explicitly and confirming
  `P(vp).ensures(Absent)` for unselected variant paths.

- **[Refuted] `ConditionError` 3-arg constructor and `FsspecFS` unwrapping.** Early
  drafts subclassed `ConditionError` with 1-arg messages and passed raw `fsspec`
  objects; fixed to match `wend.errors.ConditionError(path, condition, message)` and
  unwrap `wend.fs.FsspecFS.fs` / `wend.fs.LocalFS`.

## 4. Verification results

- **[Measured] Static type checking (`pyright@1.1.414` and `ty@1.5.0`).**
  `uv run --no-sync python experiments/typed_core/step_receipt_check.py`:
  - `pyright@1.1.414`: `positive_step_receipt.py` `ok` (expected 0, got 0);
    `negative_step_receipt.py` `ok` (expected 40, got 40).
  - `ty@1.5.0`: `positive_step_receipt.py` `ok` (expected 0, got 0);
    `negative_step_receipt.py` `ok` (expected 40, got 40).
  Verified rejections include forged `InFlightCheck`/`ExitReceipt`/`MadeOutcome`/
  `GoneOutcome`/`FallbackOutcome`, `InFlightCheck` used as `ExitReceipt`/`Checked`/
  `Confirmed`/`Path`/`PathLike` or joined with `/`, `InFlight` vs `StepReceipt`
  method confusion, `TempPort` passed to `at()`/`__getitem__`/`all()`/`outcome()`,
  invalid tags on `OptionalPort`/`FallbackPort`, unnarrowed sum outcomes, missing
  `GoneOutcome`/`FallbackOutcome`/`MadeOutcome` arms under `assert_never`, wrong arm
  atom expectations, and widening `ExitReceipt` atoms.

- **[Measured] Runtime tests and independent small-world operational model.**
  `uv run --no-sync pytest tests/step_receipt_test.py -q`: **24 passed in 0.80s**.
  In `test_independent_small_world_operational_model` (standalone inode/dentry
  simulator with zero calls to internal helpers of `step_receipt`):
  - Closed-world clean runs (`clean_make`, `clean_overwrite`, `clean_gone`):
    **0 / 60 false receipts (0.00%)**.
  - Stale-file masquerades rejected: **20 / 20 (100%)**.
  - Leftover temp files rejected: **20 / 20 (100%)**.
  - Forgotten endings rejected: **20 / 20 (100%)**.
  - Aborted in-flight handles revoked: **20 / 20 (100%)**.
  - Dropped-assumption external-writer + inode-reuse races: **20 / 20 (100%)**
    indistinguishable by user-space snapshots (each honestly labeled `"conditional"`
    with `("no_external_writer", "declared_effects", "lexical_identity",
    "no_inode_reuse_race")`).

- **[Measured] Deterministic mutation suite.**
  **18 / 18 mutants killed (100%)** (`test_deterministic_mutation_suite_kills_all_18_mutants`):
  `m01_skip_missing_ending`, `m02_disable_stale_check`,
  `m03_ignore_sha256_in_snapshot_eq`, `m04_ignore_inode_in_snapshot_eq`,
  `m05_downgrade_conditional_to_proved`, `m06_hide_may_delete_in_effect_profile`,
  `m07_drop_affects_descendants`, `m08_leave_in_flight_active_on_abort`,
  `m09_skip_require_active_on_finish`, `m10_allow_changed_requires_in_refines`,
  `m11_allow_dropped_ensures_in_refines`, `m12_skip_symlink_swap_check`,
  `m13_allow_dotdot_in_descendant_check`, `m14_skip_temp_scan`,
  `m15_skip_registered_temp_absent_check`, `m16_allow_noop_as_proved`,
  `m17_drop_descendant_invalidation_lookup`, and
  `m18_skip_variant_primary_clear_check`.

- **[Measured] Benchmarks and complexity pricing.**
  `uv run --no-sync python bench/step_receipt_bench.py`:
  - Complexity:
    - `metadata-only`: `O(|P_fixed| + |P_open| + |T|)` `stat`/`lstat` calls per step.
    - `metadata+sha256`: `+ O(bytes_pre_existing + bytes_written)`.
    - `metadata+sha256+unlisted`: `+ O(|dir_entries|)` per open/temp `glob`.
    - Independent of total pipeline run count `N` (single-step sealing).
  - Wikidata `write_chunk` (mean receipt overhead across 9 rerun + 3 JSON-fallback
    transitions, excluding file writes):

    | payload | `metadata-only` | `metadata+sha256` | `metadata+sha256+unlisted` |
    |---|---|---|---|
    | 1 KiB | 4.83 ms/attempt | 6.41 ms/attempt | 9.78 ms/attempt |
    | 64 KiB | 5.34 ms/attempt | 9.29 ms/attempt | 9.49 ms/attempt |
    | 512 KiB | 4.31 ms/attempt | 16.70 ms/attempt | 19.45 ms/attempt |

  - NYC Taxi `partition` (2 spilled months/run + `.tmp` staging, excluding writes):

    | runs | outputs | `metadata-only` | `metadata+sha256` | `metadata+sha256+unlisted` |
    |---|---|---|---|---|
    | 12 | 24 | 18.7 ms (1.56 ms/run) | 24.1 ms (2.00 ms/run) | 34.2 ms (2.85 ms/run) |
    | 36 | 72 | 58.1 ms (1.61 ms/run) | 76.5 ms (2.12 ms/run) | 106.3 ms (2.95 ms/run) |
    | 72 | 144 | 105.5 ms (1.46 ms/run) | 163.0 ms (2.26 ms/run) | 276.2 ms (3.84 ms/run) |
    | 144 | 288 | 243.2 ms (1.69 ms/run) | 406.5 ms (2.82 ms/run) | 665.7 ms (4.62 ms/run) |

## 5. Open limitations

- **[Open]** `fixed_port` / `open_port` / `optional_port` / `fallback_port` in
  `step_receipt.pyi` conservatively emit `Unspecified` for the `IsFile` kind parameter
  so `requires(File)` never leaks into `ensures` `IsFile` (or `GoneOutcome`). A
  phase-indexed `PathExpr` in core `wend` would allow preserving `KReq` and `KEns`
  precisely.
- **[Open]** Python type checkers do not enforce linear/affine consumption of
  `InFlight` or `InFlightCheck` statically (calling `run.finish()` twice or reading
  `tok.atoms` after `abort()` is caught at runtime via `LifecycleError` /
  `AbortedStepError`).
- **[Open]** Large-file SHA-256 hashing adds linear read cost (`16.70 ms` at 512 KiB
  across Wikidata files); streaming hash capture on write or opt-in `hash_contents=False`
  avoids the double read where metadata precision suffices.
- **[Open]** Kernel-level write provenance (`openat2` / `fanotify` / eBPF / Linux
  leases) is outside this module's portable scope and would be required to move
  write attribution beyond `"conditional"`. (`/tmp` in this VM is overlayfs, so
  Linux file leases are not relied on.)
- **[Open]** `step_receipt.py` covers single-step receipts; composing receipts across
  multi-stage pipelines requires pairing with dynamic key-set barriers, causal
  invalidation, and crash-resume protocols.

## 6. Reviewable Implementation Proposal

- **[Proposal]** If promoted out of `_experimental`, add a small opt-in API beside
  `Step.check` / `Step.confirm` in a future PR (no core edits made here):
  1. Port wrappers (`FixedPort`, `OpenPort`, `TempPort`, `OptionalPort`,
     `FallbackPort`) with explicit `EffectProfile` computing sound `may_delete` and
     `may_delete_dir` across all declared endings.
  2. `Step.begin(env, open=..., *, hash_contents=True, scan_temps=True)` returning a
     context-managed `InFlight` handle whose `finish()` seals an immutable
     `StepReceipt` (raising `MissingEndingError` on unresolved branching ports,
     `UncleanTempError` on leftover/orphan temps, and `StaleOutputError` on identical
     pre/post snapshots unless `allow_noop=True`).
  3. Exhaustive `MadeOutcome | GoneOutcome | FallbackOutcome` discrimination with
     `ExitReceipt` kept distinct from `Checked`, `Confirmed`, and `Path`, and
     `AttributionReport` always explicitly marking user-space snapshot deltas as
     `"conditional"` with named assumptions.
  4. `DescendantInvalidation` emission on `Absent` endings of directory or
     non-`File`-restricted ports so downstream belief stores can drop covered
     descendant facts soundly.
  5. Keep `unlisted_reports` opt-in and explicitly tagged `"conditional"` on
     `"closed_listing"`, matching `bench/step_receipt_bench.py`'s measured cost.

## 7. Verification commands

```bash
ruff check src/wend/_experimental/step_receipt.py tests/step_receipt_test.py bench/step_receipt_bench.py experiments/typed_core/step_receipt_check.py
uv run --no-sync pytest tests/step_receipt_test.py -q
uv run --no-sync python experiments/typed_core/step_receipt_check.py
uv run --no-sync python bench/step_receipt_bench.py
```

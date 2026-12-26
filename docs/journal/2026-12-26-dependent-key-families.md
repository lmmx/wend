# 2026-12-26: Dynamically Discovered Keys (`ΣK. ...`)

Experimental prototype `wend._experimental.dep_keys` (with static stub
`src/wend/_experimental/dep_keys.pyi` and type-check harness
`experiments/typed_core/dep_keys_check.py`) modeling existential / dependent
key-set families across stages, built on `master` at `5b2582d` without changing
any core module.

Labels: **[Definition]**, **[Fact]**, **[Proven]**, **[Measured]**,
**[Refuted]**, **[Open]**, **[Proposal]**.

## 1. Motivation and Scope

In `examples/taxi` (`origin/claude/taxi-demo`) and `bench/wikidata_pq_steps.py`,
Stage 1 executes a data-dependent fan-out whose output keys are unknown before
running:

- NYC Taxi `partition` splits one raw file `(service, file_year, file_month)`
  into whichever pickup months `(year, month)` appear in the data (including
  spilled months that have no raw file of their own, and empty months that emit
  nothing). Stage 2 (`compact`) must quantify over *only* the materialized
  `(service, year, month)` keys without failing `Listable` on empty months or
  statically enumerating every possible month.
- Wikidata `write_chunk` discovers `(table, ext)` pairs dynamically across
  optional `main`/`scholar` branches, including the JSON-fallback case where
  `terms_bytes == 0` emits `(table, "json")` without `(table, "parquet")`.

In PR #145 (`origin/claude/step-evidence`), `Entered.at()` and `Finished.all()`
return a bag of per-file confirmations with no existential family identity `K`,
no coverage mode separating reported emissions from scanned disk state, and no
typed Stage-2 fan-in barrier quantifying strictly over discovered keys.

This branch owns **only** the `ΣK` discovery / fan-out → fan-in mechanism. It
does not implement single-step sum-outcome `Made | Gone` typestates, dual-outcome
`Seq`/`Each` composition, causal belief invalidation or OS case/Unicode folding,
two-sorted first-order disjointness solving, or crash-resume bisimulation.

## 2. Formal Mechanism

**[Definition]** Four artifacts are kept strictly separate (following
`docs/SEMANTICS.md` §10 and PR #165 §1):

1. **Static declaration** — `FamilyDecl[KeyT, C, K, Q]`: pairs a `PathExpr[C, K, Q]`
   with explicit `open_params`, a typed `encode`/`decode` key codec, optional
   `scan_root` and `sibling_expr` (for stray and symlink-alias audits when
   sibling runs share a parent directory), and `allow_empty: bool = True`.
2. **Runtime existential package** — `Pack[KeyT, Q, K]` /
   `ReconciledPack[KeyT, Q, K]`:
   ```
   Γ ⊢ fan : FanOut[KeyT, C, _, Q]   ∀k ∈ K_rep. confirmed(e[k])
   ─────────────────────────────────────────────────────────────────────────── (Σ-Intro)
   Γ ⊢ fan.seal() : ΣK. (KeySet[K] × Πk∈K. Confirmed[Q, Unspecified](e[k]))
   ```
   `FanOut` exposes no `member()`, `members()`, or `tokens`. Calling `seal()`
   marks the session spent immediately (all-or-none) before confirming every
   emitted key, so a partial-write failure never leaks a partial `Pack`.
3. **Coverage mode** — `KeySet.coverage: Literal["reported", "scanned", "reconciled"]`:
   - `"reported"`: body `emit(k)` calls only; `assumptions=("reported_only",)`.
   - `"scanned"`: point-in-time `glob` snapshot from `scan_family`;
     `assumptions=("point_in_time_snapshot", "closed_world", "lexical_identity")`.
   - `"reconciled"`: `emit` matched a full scan with zero `unlisted` keys,
     zero `missing_on_disk` keys, zero `strays`, and zero symlink `aliased`
     paths; `assumptions=("closed_world", "complete_listing", "no_alias", "truthful_emit")`.
4. **Epistemic query answer** — `FamilyAnswer(status, value, assumptions, witness, reason)`
   with `status ∈ {"proved", "conditional", "witnessed", "unknown"}`:
   - `proved` requires `assumptions == ()` and non-null `value` (used **only**
     for pure finite witness inclusion in `all_in_keyset`).
   - `conditional` requires non-empty `assumptions` (used for reconciled/scanned
     absence, disjointness, and `purge_safe`).
   - `witnessed` requires a concrete `witness` (used for key presence, key
     overlap, or missing Stage-2 keys).
   - `unknown` requires `value is None` (used when an unreconciled
     `"reported"` key set cannot rule out unlisted disk keys).

**[Definition]** Dynamic fan-in barrier (`Σ-Elim`):

- `fan_in(packs, *, require_reconciled=False)` computes `K_∪ = ⋃ K_i`, preserves
  per-key provenance `sources: Mapping[KeyT, tuple[str, ...]]`, skips empty
  packs cleanly, and mints fresh `KeyToken`s scoped to the barrier's own ID.
- `ReconciledBarrier` is produced only when every input pack is a
  `ReconciledPack` (or `require_reconciled=True` passes at runtime).
- `barrier.recheck()` / `barrier.assert_fresh()` compares `K_∪` against the live
  filesystem immediately before Stage 2 runs, catching inter-stage external
  writers, deletions, strays, and symlink aliases.
- `stage2_for_each(barrier, decl, fixed_env, body, ...)` iterates exclusively
  over `tok ∈ barrier.tokens` and aborts cleanly if `body` raises.

## 3. Static vs Runtime Token Guarantees

**[Fact]** `src/wend/_experimental/dep_keys.pyi` encodes:

- `KeyToken[KeyT]` requires a private `_TokenSeal` in `__init__`, so raw keys
  (including elements pulled from `KeySet`) cannot be passed to `Pack.member()`.
- `FanOut` exposes no `member()`, `members()`, or `tokens`.
- `Checked[C, ...]` and `Confirmed[Q, ...]` are non-interchangeable, and none of
  `Pack`, `Barrier`, or `KeySet` is assignable to `Path` or `PathLike[str]`.
- `ReconciledPack <: Pack` and `ReconciledBarrier <: Barrier`, so a Stage-2
  consumer demanding reconciled discovery rejects unreconciled packs/barriers
  statically.
- `seal(reconcile=True)` narrows to `ReconciledPack`; `fan_in` over
  `Sequence[ReconciledPack]` or `require_reconciled=True` narrows to
  `ReconciledBarrier`.

**[Measured]** Running `uv run --no-sync python experiments/typed_core/dep_keys_check.py`:
- `pyright@1.1.414`: `ok — expected 14, got 14` (every diagnostic verified to
  fire for the intended reason).
- `ty@1.5.0`: `ok — expected 14, got 14`.

**[Proven]** *Cross-instance existential limitation:* Python type checkers lack
generative existential type variables. Two `Pack` instances returned from the
same `FamilyDecl` share the identical static type `Pack[KeyT, Q, Unspecified]`,
so passing `other_pack.tokens[0]` into `reported_pack.member(...)` passes both
`pyright` and `ty` (case 12 of `dep_keys_check.py`). Cross-instance isolation is
therefore enforced at **runtime** via `KeyToken._pack_id` raising
`ForeignKeyError`.

## 4. Real Pipelines Exercised

**[Measured]** Both pipelines pass in `tests/dep_keys_test.py`:

1. **NYC Taxi dynamic `partition -> compact -> purge`**
   (`test_nyc_taxi_full_dynamic_pipeline`): raw inputs `2024-01` (spills to
   `2023-12`, a month with *no* raw file), `2024-02` (spills to `2024-01`),
   `2024-03` (spills to `2024-02`), and `2024-04` (empty raw file, 0 emitted
   keys). `fan_in` discovers `{(2023, 12), (2024, 1), (2024, 2), (2024, 3)}`,
   records `len(barrier.empty_packs) == 1`, records 2 source packs for
   `(2024, 1)`, compacts all 7 rows without touching empty `2024-04` or
   `2024-05`, and gates `purge` on `purge_safe(barrier, monthly_pack)` returning
   `status="conditional", value=True` with explicit assumptions.
2. **Wikidata dynamic `(table, ext)` discovery**
   (`test_wikidata_dynamic_table_ext_discovery`): covers `main_only`,
   `scholar_only`, and `both_with_json_fallback` (where `descriptions` has
   `("descriptions", "json")` without `.parquet`). Stage-2 `COLLECT` moves
   strictly the discovered `(table, ext)` files from `routed/` to `data/`.

## 5. Impossibility and Undecidability Boundaries

- **[Proven]** *Static key-set emptiness and coverage are undecidable* for
  arbitrary data-dependent step bodies (direct reduction from the Halting
  Problem / Rice's theorem). `test_undecidability_identical_declaration_diverging_bodies`
  demonstrates three bodies sharing the exact same static `FamilyDecl` that emit
  `∅`, `{(2024, 1)}`, and `{(2023, 12)}`.
- **[Proven]** *Unconditional open-world completeness is impossible* without a
  closed-world assumption or atomic snapshot isolation: a reconciliation scan
  that succeeds at `t₁` cannot prevent an external writer at `t₂` before Stage 2
  opens at `t₃`. Therefore `covers`, `disjoint_keys`, and `purge_safe` never
  return `"proved"` for disk-level completeness.
- **[Fact]** *Hardlinks and bind mounts* are not detected by `os.path.realpath`
  or `is_symlink()`. `dep_keys` catches symlinks, symlinked ancestors, escapes
  below `scan_root`, and duplicate `realpath`s; hardlink/bind-mount aliasing
  remains outside lexical/realpath checking and is reflected in the `no_alias`
  assumption.
- **[Fact]** `dep_keys.pyi` types `Checked`/`Confirmed`'s second parameter as
  `Unspecified` rather than propagating `PathExpr`'s `K` (`IsFile`), because `K`
  records whether `File` was declared in *either* phase (`SEMANTICS.md` §10.2).

## 6. Failed Routes / Counterexamples

- **[Refuted]** *`FamilyDecl.bind_sibling` binding all of `fixed_env` (caught
  during development).* The first draft bound `file_year` and `file_month` onto
  `sibling_expr`, causing `partition 2024-02` to falsely flag `from-2024-01.parquet`
  as a stray. Fixed by scoping `bind_sibling` to `scan_root.param_names` (so
  other source runs' parameters stay free while `lake` and `service` stay bound).
- **[Refuted]** *Subclassing `ConditionError` with a 1-arg `super().__init__(message)`
  (caught during development).* `wend.errors.ConditionError.__init__` requires
  `(path, condition, message)`. Fixed in `AliasError` and
  `UnreconciledFamilyError` following `NoAlternativeError`.
- **[Refuted]** *CE1 — Spilled month missed (`test_ce1_spilled_month_missed`).*
  Writing `2023-12` without calling `emit((2023, 12))` is silently missed by
  `seal(reconcile=False)` (where `covers` honestly returns `"unknown"`).
  `seal(reconcile=True)` catches it in `report.unlisted` and raises
  `UnreconciledFamilyError`.
- **[Refuted]** *CE2 — Static enumeration failing `Listable` on empty months
  (`test_ce2_empty_month_fails_static_listable`).* Checking `MONTH_DIR_EXPR` for
  empty `(2024, 5)` raises `MissingPathError`; dynamic `fan_in` skips it.
- **[Refuted]** *CE3 — External writer between stages
  (`test_ce3_external_writer_between_stages`).* A Stage-1 `ReconciledPack`
  cannot prevent a writer adding `month=09/from-external.parquet` before Stage 2;
  `stage2_for_each(..., verify_decl=...)` catches the drift in `report.unlisted`.
- **[Refuted]** *CE4 — Symlink-aliased partition directories
  (`test_ce4_symlink_aliased_partition_dir`).* Both internal alias
  (`month=02 -> month=01`) and escape symlink (`month=03 -> outside`) are
  caught in `report.aliased` and rejected.
- **[Refuted]** *CE5 — Partial-write fan-out crash & stray `.tmp`
  (`test_ce5_partial_write_fan_out_crash_and_stray_tmp`).* Emitting two keys and
  writing only one fails `seal()` with `MissingPathError` and leaves `FanOut`
  permanently spent (no partial `Pack` leaked). A leftover `.tmp` file is caught
  in `report.strays`.
- **[Refuted]** *CE6 — Foreign `KeyToken` swap
  (`test_fan_out_lifecycle_and_token_isolation`).* Accepted statically (due to
  no generative existentials in Python), rejected at runtime with
  `ForeignKeyError`.

## 7. Independent Small-World Model and Mutation Results

**[Measured]** `test_independent_small_world_model` uses an independent
`WorldModel` (zero calls to `dep_keys` rules) tracking ground-truth directories,
files, symlinks, and strays:

- Clean exhaustive subsets of `{(2023, 12), (2024, 1), (2024, 2)}` (8 subsets ×
  3 probes = 24 checks): **0 missed keys, 0 false claims**, every present key
  `witnessed`, every absent key `conditional`.
- Assumption-drop trials (4 trials each for `missed_emit`, `stray_tmp`,
  `external_writer`, `symlink_alias`, `partial_crash`): **20/20 (100%) caught**
  by `reconcile=True` / `verify_decl`, while weak `reconcile=False` missed
  **4/4 (100%)** of `missed_emit` trials.

**[Measured]** `test_deterministic_mutation_suite_100_percent_kill_rate`:
**14/14 deterministic mutants killed (100%)**:
`M01_skip_unlisted`, `M02_skip_missing`, `M03_skip_strays`,
`M04_skip_symlinks`, `M05_leak_partial_seal`, `M06_skip_confirm_on_seal`,
`M07_allow_foreign_token`, `M08_allow_duplicate_emit`,
`M09_allow_empty_forbidden`, `M10_reported_claims_false`,
`M11_reconciled_claims_proved`, `M12_purge_claims_proved`,
`M13_fan_in_promotes_reported`, `M14_stage2_skips_verify`.

Full test suite: `uv run --no-sync pytest tests/dep_keys_test.py -q` →
**17 passed in 0.49s**.

## 8. Complexity Pricing and Benchmarks

**[Measured]** `uv run --no-sync python bench/dep_keys_bench.py`:

### NYC Taxi dynamic fan-out → fan-in scaling (2 services)

| runs | `reported(s)` | `barrier_rec(s)` | `per_run_rec(s)` | emitted | compacted |
|---:|---:|---:|---:|---:|---:|
| 12 | 0.0206 | 0.0620 | 0.1276 | 14 | 10 |
| 36 | 0.0511 | 0.0967 | 0.2802 | 38 | 28 |
| 72 | 0.0511 | 0.0799 | 0.5510 | 72 | 54 |
| 144 | 0.1048 | 0.1598 | 1.8791 | 144 | 108 |
| 288 | 0.2283 | 0.2898 | (skipped) | 288 | 216 |

### Baseline static `EffectGraph` construction (pairwise O(N²))

| steps | `EffectGraph(s)` |
|---:|---:|
| 36 | 0.3070 |
| 72 | 1.1777 |
| 144 | 4.9498 |

### Wikidata dynamic `(table, ext)` discovery (`scan_root=None`)

| chunks | `reported(s)` | `reconciled(s)` | files |
|---:|---:|---:|---:|
| 16 | 0.0141 | 0.0352 | 48 |
| 64 | 0.0557 | 0.1472 | 192 |
| 128 | 0.1105 | 0.3254 | 383 |

**[Fact]** Pricing takeaway: reconciling *every* Stage-1 pack against a shared
`scan_root` costs **O(N · F)** (1.88 s at 144 runs, 3.41× jump from 72 → 144).
Reconciling **once** at the Stage-2 barrier (`barrier_rec`) keeps runtime
nearly linear (**O(K_total + F)**): **0.16 s at 144 runs** (**11.8× faster**
than per-run reconciliation) and **0.29 s at 288 runs**.

## 9. Open Questions

- **[Open]** Should a `Barrier` accept a *prefix-partitioned* reconciliation
  scan (one `os.scandir` per `year=YYYY/month=MM` dir) or integrate with a
  directory-descriptor-pinned `Confined` handle (`SEMANTICS.md` §14.1) to close
  the TOCTOU gap between `recheck()` and Stage-2 opens on Linux?
- **[Open]** How should `dep_keys` compose with `step_receipt`'s `TempPort` /
  `BranchingPort` (`research/whole-step-evidence`) if both graduate beyond
  `_experimental`?

## 10. Reviewable Implementation Proposal

**[Proposal]** If a later PR promotes dependent key-set families beyond
`wend._experimental`:

1. **Minimal public surface**: `FamilyDecl`, `KeySet`, `KeyToken`, `FanOut`,
   `Pack`, `ReconciledPack`, `Barrier`, `ReconciledBarrier`, `open_fan_out`,
   `fan_in`, `stage2_for_each`, `scan_family`, and the four epistemic queries
   (`covers`, `disjoint_keys`, `all_in_keyset`, `purge_safe`).
2. **Default reconciliation policy**: prefer **barrier-level reconciliation**
   (`seal(reconcile=False)` per Stage-1 run + `barrier.assert_fresh(...)` once
   at Stage 2) for shared-root fan-out jobs to avoid O(N · F) scans, reserving
   per-run `seal(reconcile=True)` for disjoint-root fan-out steps like
   `wikidata-pq` chunks.
3. **Hard non-goals**: do not claim static completeness of key sets, do not
   claim generative cross-instance existential typing in `pyright`/`ty`, and do
   not omit explicit assumptions on `conditional` answers.
4. **Suggested follow-up**: add a `SiblingScope` / explicit
   `sibling_free_params` parameter on `FamilyDecl` if pipelines arise where
   sibling scope differs from `scan_root.param_names`.

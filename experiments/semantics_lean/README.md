# Mechanized Semantics in Lean 4 (`experiments/semantics_lean`)

A self-contained Lean 4 formalization of `wend`'s path-family relations,
effect-composition algebra, and data-step rules (`R1`–`R7`), paired with a
decidable JSONL trace checker that replays both the frozen data-step traces
and adversarial counterexample traces.

## Toolchain & Dependencies

- **Lean**: `4.37.1` (`leanprover/lean4:v4.37.1`, commit `6be762c4573d`)
- **Lake**: `5.0.0`
- **Dependencies**: Lean 4 core + bundled `Std` / `Lean.Data.Json` only.
  **No Mathlib dependency**: `lake build` compiles from scratch in a few seconds
  with zero network fetches and zero external packages. Every theorem here is
  elementary set/list/lattice/order reasoning where Mathlib's hierarchy adds
  download and build overhead without strengthening any statement.

## Verification Summary

| Check | Result |
|---|---|
| `lake build` | 20/20 jobs succeeded, **0 errors, 0 warnings** |
| `sorry` / `admit` / custom `axiom` | **0** across all modules |
| `#print axioms` audit (33 theorems) | Only standard Lean 4 axioms (`propext`, `Classical.choice`, `Quot.sound`); 2 theorems use **no axioms at all** (`seq_abort_mayMut_assoc`, `T5_doubt_monotone`) |
| `lake exe trace_checker --scoped` (default) | **30/30 traces, 2,183/2,183 events** — 100% agreement across all 4 suites below |
| `lake exe trace_checker --legacy` | **20/20 traces, 2,127/2,127 events** — 100% agreement on frozen M1 suites |
| Tamper / non-vacuity checks | **4/4** corrupted verdicts (`sealed`, `ending`, `since`, `gather`) rejected with exit code 1 |

Suite breakdown under `--scoped`:
- `fixtures/traces.jsonl` (`7cbd42d8`): **12/12 traces, 2,081 events** (`enter=119`, `exit=107`, `since=1145`, `gather=710`, `stands=614`, `whole=4`)
- `fixtures/adversarial_traces.jsonl` (`4a138008`): **8/8 traces, 46 events** (`enter=17`, `exit=17`, `since=3`, `gather=9`, `stands=2`, `whole=5`)
- `fixtures/adversarial_traces_m2.jsonl`: **4/4 traces, 25 events** (`enter=8`, `exit=8`, `since=3`, `gather=6`, `stands=0`, `whole=2`)
- `fixtures/wikidata_traces.jsonl`: **6/6 traces, 31 events** (`enter=10`, `exit=10`, `since=1`, `gather=10`, `stands=1`, `whole=6`)

## Module & Theorem Inventory

### 1. `SemanticsLean/PathFamilies.lean`

Canonical POSIX paths (`Anchor` = `rel | abs | dbl`, segment lists), symbolic
path terms (`lit`, `param`, `segTmpl`, `join`, `parent`, `withSuffix`), strict
reference evaluator `render`, read-back injectivity (`Same`/`Differ`), the
four-valued verdict lattice (`always | sometimes | never | unknown`), and
prefix-trie / wildcard-bucket + `via="parent"` candidate pruning soundness
matching `src/wend/effects.py`.

| Theorem | Statement |
|---|---|
| `CPath.same_refl`, `same_symm`, `same_trans` | Equivalence laws for lexical equality |
| `CPath.inside_irrefl`, `inside_asymm`, `inside_trans` | Strict partial order for nesting |
| `CPath.joinRel_injective`, `joinRel_preserves_inside` | Prefix cancellation (`SEMANTICS.md` §15.3 (4)) |
| `CPath.commonPrefix_isPrefix_left`, `commonPrefix_isPrefix_right`, `commonPrefix_maximal` | Longest-common-prefix specification |
| `render_congr` | Equal rendered parameter texts yield equal renderings |
| `readback_differ_disjoint` | Injective formatter in prefix/suffix frame separates `Differ` values |
| `equal_value_unequal_text_collision` | Refutes treating equal numeric values as equal text (`"1" ++ ".0x" = "1.0" ++ "x"`) |
| `Verdict.combine_sound`, `combine_comm`, `combine_assoc`, `combine_idem` | Soundness and semilattice laws of `either` |
| `Verdict.overapprox_never_sound`, `witness_sometimes_sound`, `never_and_sometimes_incompatible`, `unknown_sound` | Core 4-valued soundness obligations |
| `StaticPrefix.pruning_sound`, `incompatible_disjoint` | Direct-touch prefix/wildcard pruning never drops a touching pair |
| `StaticPrefix.parent_pruning_sound`, `sibling_parent_example` | Missing-ancestor pruning keeps disjoint siblings (e.g. `/a/b/x` vs `/a/c/y`) whenever `/a` may be missing |
| `StaticPrefix.indexPrefix_compatible_sound` | Soundness with `AnchorKey` (`lit` vs shared `head` param) matching `EffectGraph`'s index |
| `StaticPrefix.firstMissingPrefix_isPrefix`, `firstMissingPrefix_eq_of_prefix_missing`, `parentBucket_pruning_sound` | Soundness of `EffectGraph`'s exact first-missing-prefix `via="parent"` bucketing |
| `StaticPrefix.extractExact_sound`, `extract_sound` | Soundness of static prefix extraction against `render` (extending across `join` only when the left operand is statically exact) |

### 2. `SemanticsLean/Effects.lean`

Filesystem effect verbs (`read`, `list`, `create`, `write`, `delete`),
condition atoms (`SEMANTICS.md` §10.1), dual-outcome (`norm`, `abort`) summary
algebra, idempotent parent creation (`mkdirs`), and explicit Lean counterexamples.

| Theorem | Statement |
|---|---|
| `decl_verbs_not_monotone` | Adding `requires(Exists)` removes `create` (`SEMANTICS.md` §10.1) |
| `Outcome.seq_empty_left`, `seq_empty_right`, `seq_assoc` | Monoid laws for sound single-outcome sequential composition |
| `Outcome.alt_comm`, `alt_assoc`, `alt_idem`, `par_comm` | Algebraic laws for `Alt` and `Par` |
| `Outcome.seq_alt_left`, `seq_alt_right_must_le` | Exact left-distributivity and sound right-distributivity inequality |
| `DualSummary.seq_norm_assoc` | Normal outcome of `DualSummary.seq` is strictly associative |
| `DualSummary.seq_abort_mayMut_assoc` | Abort `mayMut` of `DualSummary.seq` is strictly associative (**no axioms**) |
| `DualSummary.seq_abort_must_sound` | Right-association on abort `must` facts is always a sound over-approximation of left-association |
| `DualSummary.dual_seq_abort_must_strict` | Explicit witness showing abort `must` facts are strictly *finer* under left-association than right-association (discovered during mechanization) |
| `alt_union_unsound` | Counterexample refuting union of `must` facts in `Alt(make, gone)` |
| `NaiveSeqBug.naive_seq_not_associative` | Counterexample refuting naive non-associative `Seq` on `make; touch; use` (`docs/journal/2026-12-26-research-integration.md` §3): left-association yields `atRisk`, right-association yields `discharged` |
| `NaiveSeqBug.sound_seq_agrees_on_make_touch_use` | Fix tracking `mayWrite` agrees on `atRisk` under both associations |
| `SerialEachBug.buggy_serial_each_refuted` | Counterexample refuting serial `Each` skipping cross-key checks (`docs/journal/2026-12-26-research-integration.md` §3) |
| `SerialEachBug.sound_each_preserves_entry` | Cross-key clash-free bodies preserve entry checks across serial turns |
| `mkdirs_comm`, `mkdirs_idem`, `sibling_creation_changes_shared_ancestor` | Idempotent parent creation laws and missing-ancestor witness |

### 3. `SemanticsLean/DataSteps.lean`

Exact Lean formalization of rules `R1`–`R7` from
`7cbd42d8:experiments/data_steps/semantics.md` and
`model.py` (`classifyChange`, `classifyEnding`, `sealRun`, `doubtsFor`,
`since`, `stands`, `restsFuel`/`rests`, `gather`), explicit `WorldAssumptions`
predicate structure, theorems matching `T1`–`T7`, and 5 assumption-necessity
counterexamples.

| Theorem | Statement |
|---|---|
| `touch_refl`, `touch_symm` | Reflexivity and symmetry of path touching (kernel-reducible pure `strStartsWith`) |
| `change_unchanged_inv` | `unchanged` implies equal `seen` stats older than `since - tick` (R1) |
| `ending_produced_inv`, `ending_retained_inv`, `ending_observed_only_read_inv` | Exact structural inversions of R2 |
| `T1_produced_written_by_run` | Under `WorldAssumptions`, writes during `(entered, ended]` to a `produced` file came from the run itself |
| `T2_retained_unchanged`, `T2_observed_only_read_sound` | `retained` implies `keep = true` and no write since `since` (for non-folders under `clockWithinTick` ∧ `timesNotSetByHand`); read-only `observed` soundness |
| `T3_searched_port_complete` | Sealed searched ports had a complete listing covering every named file |
| `T4_standing_no_concurrent_changer` | Standing receipts have no other begun run open past `sealing` that may change any covered file |
| `T5_doubt_monotone` | Once a run is a doubt killer for `x`, it remains one across history extensions (**no axioms**) |
| `T6_gather_sound` | Successful `gather` has non-empty `keys`, latest sealed runs, and no flaw on the gathered port |
| `T7_rests_all_sealed` | Successful `restsFuel` implies every run in its queue is sealed |
| `counterexample_without_closed_world` | Explicit witness breaking T1 without `ClosedWorld` |
| `counterexample_without_declared_effects` | Explicit witness breaking T4 without `DeclaredEffects` |
| `counterexample_without_effects_end_with_run` | Explicit witness breaking T4 without `EffectsEndWithRun` |
| `counterexample_without_clock_within_tick` | Explicit witness breaking T2 without `ClockWithinTick` |
| `counterexample_without_lexical_identity` | Explicit witness (`"dir/file"` vs `"dir/./file"`) breaking T4 without `LexicalIdentity` |
| `touchPosix_refl`, `touchPosix_symm`, `touch_imp_touchPosix` | Laws for leading-`//`-folding POSIX touch (`F4-leading-double-slash-bypass`) |
| `leading_double_slash_touch_witness` | Strict lexical `touch` says `//tmp/x` and `/tmp/x` are disjoint; `touchPosix` detects overlap |
| `T6_gatherScoped_sound` | Scoped M2 `gatherScoped` guarantees non-empty `keys`, latest sealed runs, and no flaw on the gathered port |
| `T7_restsScoped_all_sealed` | Successful `restsScopedFuel` guarantees every queued run is sealed (re-checking `(run.id, port)` pairs across diamonds) |
| `scoped_disjoint_manifest_allowed_and_manifest_refused` | Witness separating legacy and scoped R7: disjoint per-key `out` passes under `gatherScoped` while legacy `gather` refuses it, and `gatherScoped` still refuses `manifest` itself |
| `scoped_readable_manifest_still_refused` | Declaring `needs = true` (`Readable`) on `manifest.jsonl` still causes `gatherScoped` to refuse `out` after an aborted prior writer |

### 4. `SemanticsLean/TraceChecker.lean` & `Main.lean`

Executable JSONL verifier using `Lean.Data.Json` and directly invoking
`SemanticsLean.DataSteps` (`--scoped` uses `sealRunPosix`, `sincePosix`,
`gatherScoped` with `touchPosix`; `--legacy` uses `sealRun`, `since`,
`gather` for frozen `7cbd42d8` semantics) with no duplicated rule logic.

Fixtures included:
- `fixtures/traces.jsonl`: frozen copy of
  `7cbd42d8:experiments/data_steps/traces.jsonl`
  (12 traces, 2,081 events).
- `fixtures/adversarial_traces.jsonl`: minimized M1 counterexample traces from
  `experiments/adversarial_steps/adversarial_traces.jsonl` (8 traces, 46 events):
  `adv_empty_fanout`, `adv_diamond_partial`, `adv_retained_launders_partial`,
  `adv_retained_launders_aborted`, `adv_only_read_false`,
  `adv_clock_within_tick`, `adv_concurrent_unverified`,
  `adv_shared_open_unsearched`.
- `fixtures/adversarial_traces_m2.jsonl`: minimized M2 regression traces from
  `experiments/adversarial_steps/adversarial_traces_m2.jsonl` (4 traces, 25 events):
  `adv_scoped_manifest_per_key`, `adv_scoped_manifest_aborted`,
  `adv_scoped_manifest_readable_refused`, `adv_leading_double_slash_doubt`.
- `fixtures/wikidata_traces.jsonl`: realistic Wikidata-PQ workflow traces from
  `experiments/wikidata_workflow/wikidata_traces.jsonl` (6 traces, 31 events):
  `wd_write_and_check_clean`, `wd_write_stale_tmp_aborts`,
  `wd_move_retry_retained`, `wd_shared_manifest_scoped_gather`,
  `wd_cross_set_claims_labels_gate`, `wd_partial_compact_refused`.

## What Is Proved vs. What Is NOT Proved

**Proved**:
- Mathematical laws of the abstract path-family, prefix-trie / `via="parent"`
  pruning, effect-composition, and `R1`–`R7` (both legacy and converged scoped
  M2) run-history models.
- Exact counterexamples refuting naive `Alt` union, non-associative `Seq`,
  buggy serial `Each`, equal-value/unequal-text `Functional` assumptions, and
  each of the five dropped `DataSteps` assumptions.
- 100% verdict conformance across all 30 traces (2,183 events) in `--scoped`
  mode and both frozen M1 suites (20 traces, 2,127 events) in `--legacy` mode.

**NOT proved** (out of scope for this mechanization):
- Correctness of the CPython interpreter, `src/wend/` implementation code,
  or `src/wend/_experimental/successor.py` / `data_steps.py` (only trace-level
  conformance is checked against `R1`–`R7`).
- OS kernel behavior (POSIX, Linux overlayfs/ext4, macOS APFS Unicode
  normalization, Windows case mapping / reserved names / `//` normalization).
- Syscall atomicity, `stat` clock fidelity, hard-link / symlink aliasing,
  power-loss durability, or crash recovery.
- Full `PathUnion` / deferred `relative_to` / regex-language automaton
  (`wend._languages`) equivalence in `PathFamilies.lean`.
- Key-equality bugs in the Python wrapper (`str(1) == str("1")`), which live
  outside the abstract `R1`–`R7` string model.
- Full transitive `rests` / `restsScoped` provenance induction over all
  historical writers (beyond `T7_rests_all_sealed` / `T7_restsScoped_all_sealed`,
  which prove every queued run in a passing call is sealed).

## Reproducing

From `experiments/semantics_lean/`:

```bash
# Build all modules and the trace_checker executable
lake build

# Replay all 4 fixture suites under converged scoped M2 semantics (default)
lake exe trace_checker --scoped

# Replay frozen M1 suites under legacy unscoped R7 semantics
lake exe trace_checker --legacy

# Replay any custom JSONL trace file
lake exe trace_checker --scoped path/to/custom_traces.jsonl
```

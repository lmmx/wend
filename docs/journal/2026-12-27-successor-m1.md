# 2026-12-27: Milestone 1 — five directions toward a filesystem-effects successor

Five independent investigations ran in parallel from `origin/master` at `661e899`,
`claude/data-steps-model` at `7cbd42d8`, `claude/taxi-demo` at `246461b8`, and
`lmmx/wikidata-pq` at `afd65496`. All five branches merged cleanly with no overlapping
files onto `origin/master` at `9fbaece` on durable branch
`research/successor-m1-2026-12-27` (`7c51d0fa00472b8f8d4aba6c99a9f387de0d470f`).
No public API or released behavior changed on `master`.

Labels: **[Definition]**, **[Fact]**, **[Refuted]**, **[Measured]**, **[Open]**, **[Proposal]**.

## 1. Baselines and durable checkpoint

- **[Fact]** `origin/master` at start: `661e8992b81a168080db5e170b49adcbe9eca3de` (advanced to `9fbaece` by docs PRs #176–#180 while Milestone 1 ran).
- **[Fact]** `origin/claude/data-steps-model`: `7cbd42d87813b1e782edd5a4eebe022a54815421`.
- **[Fact]** `origin/claude/taxi-demo`: `246461b80e127813c9250fd0196d128d79f1b92c`.
- **[Fact]** `lmmx/wikidata-pq`: `afd6549624a37fbae12f94df7d1c389ec84a409e`.
- **[Fact]** Durable Milestone 1 branch: `research/successor-m1-2026-12-27` at `7c51d0fa00472b8f8d4aba6c99a9f387de0d470f` (verified on `origin`).
- **[Fact]** Environment: CPython 3.14.10, `ruff 0.17.8`, `pyright 1.1.414`, `ty 1.5.0`, Lean 4.37.1, Lake 5.0.0. On overlayfs (`0x794c7630`), `fcntl(F_SETLEASE)` fails with `EINVAL`, so `tests/consistency_test.py` (2 tests) and `tests/leases_test.py` (29 tests) fail in `_experimental/fresh.py` on unmodified `origin/master`.

## 2. Wikidata-PQ workflow adoption (`experiments/wikidata_workflow/`)

A deterministic four-stage workflow models `lmmx/wikidata-pq@afd65496`: chunk routing
(`write_chunk` and `_move_part`), language/site/`all` partitioning with `audit/`,
`quarantine/` and `state/chunk_{n}.jsonl`, group compaction (`chunks-{first:05d}-{last:05d}.parquet`
plus legacy 4-digit reads), and the cross-set `main` + `scholar` labels gate for `claims_labels`.

- **[Measured]** Exact three-way output parity across `baseline.py` (`pathlib`, `re`, `glob`),
  `published_wend.py` (`wend` 0.6.1 only), and `successor_wend.py` (`data_steps.py@7cbd42d8`):
  identical file trees (547 files on `"bmxqsb"`, plus term-JSON fallback `"bt"`), row counts,
  sorted logical SHA-256 hashes, manifests, and `claims_labels` inputs.
- **[Measured]** AST path-declaration sites: `baseline.py` 36 (14 `re.compile`, 11 globs,
  11 f-strings, 337 non-blank LOC); `published_wend.py` 17 (0 regex, 0 glob, 1 f-string,
  16 t-strings, 364 LOC, -53%); `successor_wend.py` 18 (0 regex, 2 fallback globs,
  16 t-strings, 434 LOC, -50%).
- **[Measured]** End-to-end 6-chunk timing: `baseline` 1.40 s, `published_wend` 0.98 s,
  `successor_wend` 2.95 s (12 chunks: 3.12 s / 2.02 s / 4.90 s; `plan_static`: 1.72 s).
  Discovery over 1,440 synthetic partitions: baseline 28.7 µs/file, bare regex 15.9 µs/file,
  published `wend` 5.1 µs/file.
- **[Fact]** Gaps observed against 0.6.1 and `data_steps@7cbd42d8`:
  - `Tree` and `File()` reject `PathUnion`, requiring a second entry for legacy 4-digit compaction names.
  - `Match.path` and `Problem.path` are `str`, not `Path`.
  - Dependent table-to-key domains (`labels` -> languages, `links` -> sites, `claims` -> `all`) require an external check.
  - `HeadParam` in `Runs(key=...)` silently disables `owns()` while `gather(of=...)` still requires the key.
  - `History.since(receipt)` lacks a `ports=` filter; `Doubt.path` stores the other run's port name.
  - `relate_runs` reports `disjoint` on distinct filenames with overlapping chunk ranges, and flags a real `{release}-scholar` collision when `release` is `str`.

## 3. Lean 4 mechanization (`experiments/semantics_lean/`)

Four Lean 4.37.1 modules built with core and bundled `Std` (no Mathlib dependency):
`PathFamilies.lean`, `Effects.lean`, `DataSteps.lean`, and `TraceChecker.lean`.

- **[Measured]** `lake build`: 20/20 jobs, 0 errors, 0 warnings, 0 `sorry`/admit/custom axioms.
  `#print axioms` over 25 theorems shows only standard axioms (`propext`, `Classical.choice`,
  `Quot.sound`), and two theorems (`seq_abort_mayMut_assoc`, `T5_doubt_monotone`) use none.
- **[Fact]** Proved laws include read-back injectivity (`readback_differ_disjoint`),
  four-valued verdict lattice soundness, prefix/parent-bucket pruning soundness
  (`extract_sound`, `parentBucket_pruning_sound`), ordered effect composition associativity,
  `T1`–`T7` under explicit `WorldAssumptions`, and five assumption-necessity counterexamples
  (`closed_world`, `declared_effects`, `effects_end_with_run`, `clock_within_tick`,
  `lexical_identity`).
- **[Refuted]** Explicit Lean counterexamples refute naive `Alt` union (`alt_union_unsound`),
  naive non-associative `Seq` on `make; touch; use` (`naive_seq_not_associative`), and buggy
  serial `Each` (`buggy_serial_each_refuted`).
- **[Fact]** Mechanization finding: `DualSummary.seq` abort `must` facts are strictly finer
  under left-association than right-association (`dual_seq_abort_must_strict`).
- **[Measured]** `lake exe trace_checker` matches 20/20 traces (2,127/2,127 events):
  12 from `7cbd42d8` (`enter=119`, `exit=107`, `since=1145`, `gather=710`) and 8 minimized
  adversarial traces (`enter=17`, `exit=17`, `since=3`, `gather=9`). Four corrupted verdict
  tamper checks are rejected with exit code 1.

Scope: proves laws of the mathematical model and checks trace conformance. It does not prove
properties of CPython, OS kernels, or physical filesystems.

## 4. Adversarial attacks and executable twins (`experiments/adversarial_steps/`)

39 executable attacks ran against byte-identical snapshots of `data_steps.py` and `model.py`
at `7cbd42d8` across fan-out, interrupted moves/retries, partial reads/transitive provenance,
false declarations/stealth writes, and external mutation/clock/persistence:
3 soundness bugs, 7 assumption violations, 11 limitations, 18 defended.

- **[Refuted]** `F1-identity-int-vs-str-silent` (`soundness_bug`): `gather(ks=1)` silently
  returns `ks='1'`'s receipt because `_identity` folds both to `'1'` and lookup compares `str()`.
- **[Refuted]** `F1-identity-float-vs-str-overwrites-latest` (`soundness_bug`): entering
  `ks='1'` creates `1.csv` yet overwrites `_latest` for `ks=1.0` (`1.0.csv`), causing false
  `not entered` (same for `1`/`True` and `0`/`False`).
- **[Refuted]** `F4-leading-double-slash-bypass` (`soundness_bug`): `wend.relate` normalizes
  `/tmp/x/` and `/tmp//x/` yet answers `disjoint` for `//tmp/x` vs `/tmp/x`, so `History.since`
  reports `stands=True` after an overwrite on Linux.
- **[Fact]** Limitations confirmed with `wikidata-pq`: a shared append-only `manifest.jsonl`
  poisons `gather()` on disjoint per-key outputs (`F1-shared-manifest-per-key`); `retry().apart`
  checks entry only (`F2-retry-apart-vs-exit-leftover`, `F2-retry-write-exists-misses-truncation`);
  `keep()` resets `_origins` over `partial`/`aborted` ancestors.
- **[Measured]** Mutation testing kills 15/15 `ref_model.py` mutants and 16/16
  `target_data_steps.py` mutants (31/31).
- **[Fact]** Negative results on storage/persistence: raw content-MD5 ETags fail retention
  when identical bytes are rewritten (only immutable `version_id`/`generation` is safe); a
  durable JSONL `History` log is fragile without an exclusive writer lock, fail-closed torn-tail
  rejection, and seal-time `stat` re-check on reload.

## 5. Scalable collision and dependency analysis (`src/wend/effects.py`, `experiments/scale_audit/`)

A sound multi-anchor literal-prefix trie, `via="parent"` missing-ancestor bucket index, and
structural memoization key (`_struct_key`) keep `EffectGraph`'s public API unchanged (internal
`_index=True` enables differential comparison).

- **[Measured]** Before/after wall times on CPython 3.14.10:
  - `disjoint_chain` N=1000: 1,249.43 -> 125.69 ms (9.9x); `_apart` 1,696,500 -> 1,200 (1,414x fewer).
  - `wikidata` N=144 (`existing=["/wd"]`): 496.32 -> 37.50 ms (13.2x); peak MB 23.80 -> 2.77 (8.6x less). N=500: 9,547.41 -> 415.85 ms (23.0x).
  - `wikidata_deep` N=500 (`existing=["/wd", "/wd/partitioned"]`): 6,179.30 -> 110.27 ms (56.0x).
  - `taxi` N=144 (negative result for prefix pruning alone): `_apart` dropped 24,120 -> 1,752
    (92.7% skipped), yet wall time stayed 2,707.08 -> 2,872.89 ms. Profiling shows 99.5% of
    time is inside `_relate._overlap` and `_search` (~158 `render()` calls/pair) on genuinely
    overlapping `(partition.out, compact.src)` pairs.
  - `adversarial_wildcard` N=12: 1,955.08 -> 1,877.68 ms (210/210 pairs, honest O(N^2) worst case).
- **[Measured]** Differential oracle (`tests/effects_scale_oracle_test.py`): 1,200/1,200
  randomized pipelines, 50/50 `thorough=True`, and 5/5 targeted edge cases produce identical
  `edges`, `hazards`, `conflicts`, `dependencies()`, `order()`, `stages()`, `cycles()`, and
  `obligations()`. Platform probes (`tests/platform_semantics_probe_test.py`): 14 passed.
- **[Fact]** `History._since` is O(E*P*Q), `History.gather` is O(N^2), and `_origins` is
  O(R*O*|loose|) in `data_steps.py@7cbd42d8`.

## 6. Minimal successor API and demos (`src/wend/_experimental/successor.py`, `experiments/successor_demos/`)

- **[Proposal]** A 15-name experimental surface (`Runs`, `Run`, `History`, `UnsettledError`,
  `Receipt`, `Whole`, `Crossings`, `Standing`, `Doubt`, `Produced`, `Retained`, `Observed`,
  `Unverified`, `Settled`, `Outcome`) adds `Runs.enter(..., resting_on=...)`,
  `History.since(..., ports=...)`, `Crossings.__bool__` raising `TypeError`, and the
  `(name, type(v), repr(v))` identity fix.
- **[Fact]** Non-breaking UX prototypes address `EVIDENCE.md` gaps #3–#6: `Tree.lenses`,
  optional `expr`/`bindings` on `Problem`, opt-in `Tree.validate(inspect_stray=True)`, and
  numeric sorting in `_show_choices`.
- **[Measured]** `experiments/typed_core/successor_typing.py`: `pyright 1.1.414` rejects
  34/34 marked misuses (0 missed, 0 extra); `ty 1.5.0` rejects 34/34 (0 missed, 0 extra).
- **[Measured]** Offline synthetic TLC-shaped taxi demo achieves exact 56,555-row parity across
  `baseline.py` (98 code lines), `wend_061.py` (102), and `wend_successor.py` (70 + 17 shared
  `Lake` lines); fixed `part-0.parquet` drops 56,549 rows leaving 6.

## 7. Integrated Milestone 1 verification

- **[Measured]** `uv run --no-sync --python 3.14 pytest` on `tests/wikidata_workflow_test.py`,
  `experiments/adversarial_steps/test_adversarial.py`, `tests/successor_api_test.py`,
  `tests/platform_semantics_probe_test.py`, `tests/effects_graph_test.py`, and
  `tests/schema_test.py`: 77 passed in 27.41 s.
- **[Measured]** `uvx ruff check` across all new and modified Python files: passed.
- **[Measured]** `python3 .github/check_attribution.py push --before origin/master --after HEAD`:
  exit 0 across all 10 commits on `research/successor-m1-2026-12-27`.

## 8. Open for Milestone 2

- **[Open]** Close `F4-leading-double-slash-bypass`, scope R7's non-`makes` input check for
  shared append-only manifests, rename `Doubt.path` to `Doubt.by_port`, and warn on `HeadParam`
  in `Runs(key=...)`.
- **[Open]** Attack the 99.5% `_relate._overlap` / `_search` bottleneck on `taxi` N=144 and
  `History.gather`'s O(N^2) scan.
- **[Open]** Migrate `wikidata` off `_vendor_data_steps.py` onto `wend._experimental.successor`,
  export Wikidata traces for Lean replay, retarget `adversary` at the converged successor, and
  update Lean's R7 proof to match.

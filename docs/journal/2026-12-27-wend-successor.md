# 2026-12-27: Converged proposed successor for filesystem-effects paths

Milestone 2 converged the five Milestone 1 investigations (`docs/journal/2026-12-27-successor-m1.md`)
onto one durable branch, `research/wend-successor-2026-12-27`
(`6b397021be3ea2bc1a4eec1e1df57c46f150b149`). All Milestone 1 soundness bugs and the
Milestone 2 `resting_on` scoping issue are fixed and tested, `wikidata-pq` runs directly
against the converged experimental module with no vendored copy, Lean 4 replays 30/30 traces
with zero `sorry`s, and `EffectGraph` runs 21.1x faster on `taxi 144` and 57.2x faster on
`wikidata_deep 500`. No breaking public API change or release occurred on `master`.

Labels: **[Definition]**, **[Fact]**, **[Refuted]**, **[Measured]**, **[Open]**, **[Proposal]**.

## 1. Baselines and durable checkpoints

- **[Fact]** `origin/master` at start: `661e8992b81a168080db5e170b49adcbe9eca3de` (advanced to
  `9fbaece` by docs PRs #176–#180, then to `d37692b` by Milestone 1 journal PR #181).
- **[Fact]** `origin/claude/data-steps-model`: `7cbd42d87813b1e782edd5a4eebe022a54815421`.
- **[Fact]** `origin/claude/taxi-demo`: `246461b80e127813c9250fd0196d128d79f1b92c`.
- **[Fact]** `lmmx/wikidata-pq`: `afd6549624a37fbae12f94df7d1c389ec84a409e`.
- **[Fact]** Milestone 1 durable branch: `research/successor-m1-2026-12-27` at
  `7c51d0fa00472b8f8d4aba6c99a9f387de0d470f` (verified on `origin`).
- **[Fact]** Milestone 2 converged durable branch: `research/wend-successor-2026-12-27` at
  `6b397021be3ea2bc1a4eec1e1df57c46f150b149` (verified on `origin`).
- **[Fact]** Environment: CPython 3.14.10, `ruff 0.17.8`, `pyright 1.1.414`, `ty 1.5.0`,
  Lean 4.37.1, Lake 5.0.0. On overlayfs (`0x794c7630`), `fcntl(F_SETLEASE)` fails with
  `EINVAL`, so `tests/consistency_test.py` (2) and `tests/leases_test.py` (29) fail in
  `_experimental/fresh.py` on unmodified `origin/master`.

## 2. Coherent proposed successor surface

- **[Proposal]** A 15-name experimental surface in `src/wend/_experimental/successor.py`
  (with `successor.pyi`) keeps `src/wend/__init__.py` backwards-compatible with 0.6.1:
  - Runtime core: `Runs`, `Run`, `History`, `UnsettledError`.
  - Immutable records: `Receipt`, `Whole` (with optional `port: str | None = None`).
  - Static and freshness results: `Crossings`, `Standing` (both forbid truthiness via
    `__bool__` raising `TypeError`), `Doubt` (`by_port` replacing `path`).
  - Outcome tagged union: `Produced`, `Retained`, `Observed`, `Unverified` plus type aliases
    `Settled` and `Outcome`.
- **[Fact]** Changes earned by Milestone 1 findings and verified in Milestone 2:
  - `Runs.enter(..., resting_on=...)`: checks upstream `Receipt` or `Whole` after registering
    `run` on the clock (ignoring `d.by is run`), withdrawing on staleness. A `Whole` scopes its
    check to `{whole.port: _CHANGES, **dict.fromkeys(inputs, _PUTS)}` so a disjoint append-only
    manifest does not block `resting_on=(whole,)`; a bare `Receipt` checks all ports.
  - `History.since(receipt, *, ports=...)`: scopes standing checks so disjoint sibling writes
    do not produce false-alarm doubts on unrelated ports.
  - Scoped R7 non-`makes` input rule: `Runs._inputs()` returns ports declaring `read`/`list`,
    or `exists` on a non-output port. `History.gather(step, port, keys)` checks declared inputs
    plus `port` itself when `port` does not `makes`. A write-only `requires(Exists, Writable)`
    manifest no longer poisons `gather()` on a disjoint per-key output, while gathering the
    manifest itself (or declaring `Readable` on it) still checks it as an input.
  - Leading `//` soundness fix inside `successor.py` (`_norm_leading_double_slash` folding
    `Root("//")` to `Root("/")`), leaving `SEMANTICS.md` §15.3(2) unchanged in `wend.relate`.
  - Key identity fix: `_identity` and `gather` distinguish `(name, type(v), repr(v))`, so
    `1`, `'1'`, `1.0`, `True`, `0`, `False`, `0.0`, and `-0.0` never collide in `_latest` or
    `gather`.
  - `HeadParam` in `Runs(key=...)` emits a `WendWarning` at construction time when it disables
    `owns()`.
- **[Fact]** Four non-breaking UX fixes address `EVIDENCE.md` gaps #3–#6 in `src/wend/schema.py`
  and `src/wend/_params.py`: `Tree.lenses(new_root, *, entries=None)`, optional
  `expr`/`bindings` on `Problem` (`compare=False, hash=False`, `repr` unchanged), opt-in
  `Tree.validate(inspect_stray=False)`, and numeric sorting in `_show_choices`.
- **[Measured]** `experiments/typed_core/successor_typing.py`: `pyright 1.1.414` rejects
  34/34 marked misuses (0 missed, 0 extra); `ty 1.5.0` rejects 34/34 (0 missed, 0 extra).

## 3. Wikidata-PQ workflow adoption (`experiments/wikidata_workflow/`)

- **[Fact]** `_vendor_data_steps.py` (1,285 lines) is deleted; `successor_wend.py` runs
  directly against `wend._experimental.successor`, using `since(ports=...)`, `Doubt.by_port`,
  `resting_on=(main_whole, scholar_whole)`, and scoped R7 (`gather(move, placed)` succeeds
  while `gather(move, manifest)` returns `None`).
- **[Measured]** Exact three-way output parity across `baseline.py`, `published_wend.py`, and
  `successor_wend.py`: 547 files on `"bmxqsb"`, term-JSON fallback `"bt"`, row counts, sorted
  logical SHA-256 hashes, manifests, and `claims_labels` inputs (`{"main", "scholar"}`).
- **[Measured]** AST path-declaration sites: `baseline.py` 36 (337 LOC), `published_wend.py`
  17 (376 LOC, -53%), `successor_wend.py` 18 (439 LOC, -50%).
- **[Measured]** End-to-end 6-chunk timings: `baseline` 1.06 s, `published_wend` 1.14 s,
  `successor_wend` 2.72 s (12 chunks: 1.89 s / 1.94 s / 4.58 s; `plan_static`: 1.59 s).
  Discovery over 1,440 synthetic partitions: baseline 29.1 µs/file, bare regex 17.3 µs/file,
  published `wend` 5.1 µs/file.
- **[Measured]** 15/15 `tests/wikidata_workflow_test.py` pass. Six realistic traces exported
  to `wikidata_traces.jsonl` match Lean 4 `--scoped` 100%.

## 4. Scaling and platform semantics (`src/wend/effects.py`, `_overlap.py`, `_relate.py`)

Milestone 1 added a sound multi-anchor literal-prefix trie, `via="parent"` missing-ancestor
bucket index, and `_struct_key` memoization. Milestone 2 addressed the 99.5% `_overlap`/`_search`
bottleneck on genuinely overlapping pairs via `_cached_domain`, verifying shape-solver
candidates before 96 `_samples()` `render()` calls, verifying complete solver seeds before
sample search, and adding a zero-compile `_direct_nested_example` fast path for literal
relative remainders under `shared=False`.

- **[Measured]** Before (origin `661e899`) -> after (`research/wend-successor-2026-12-27`),
  CPython 3.14.10:
  - `taxi 12`: 18.93 -> 1.66 ms (11.4x).
  - `taxi 72`: 692.16 -> 32.43 ms (21.3x).
  - `taxi 144`: 2,707.08 -> 128.02 ms (21.1x), identical 1,200 links / 1,800 analyses.
  - `taxi 500`: 33,979.54 -> 1,511.08 ms (22.5x, 38.8 MB).
  - `taxi 1000`: 5,950.66 ms (151.3 MB).
  - `disjoint_chain 1000`: 1,249.43 -> 111.51 ms (11.2x).
  - `wikidata 500`: 9,547.41 -> 410.63 ms (23.3x); `1000`: 1,864.42 ms.
  - `wikidata_deep 500`: 6,179.30 -> 108.09 ms (57.2x); `1000`: 401.42 ms.
  - `symbolic_indep 12`: 11,562.80 -> 4,314.02 ms (2.68x).
- **[Measured]** Standalone `History` indexing prototype (`experiments/scale_audit/history_scale.py`,
  snapshot `_ChangerTrie` + interval `bisect_right`): `since[0]` at N=500 drops 2.82 -> 0.02 ms
  (141x); `gather` at N=500 drops 598.87 -> 132.45 ms (4.5x), with remaining time in `_origins()`.
- **[Measured]** Differential oracle (`tests/effects_scale_oracle_test.py`): 1,200/1,200
  randomized pipelines, 50/50 `thorough=True`, and 5/5 targeted edge cases produce identical
  graphs, orders, stages, cycles, and obligations. Platform probes (`tests/platform_semantics_probe_test.py`):
  14 passed.

## 5. Lean 4 mechanization (`experiments/semantics_lean/`)

Lean 4.37.1 / Lake 5.0.0 project using Lean 4 core and bundled `Std` (no Mathlib dependency).

- **[Measured]** `lake build`: 20/20 jobs, 0 errors, 0 warnings, 0 `sorry`/admit/custom axioms.
  `#print axioms` over 33 theorems shows only standard axioms (`propext`, `Classical.choice`,
  `Quot.sound`), and two theorems (`seq_abort_mayMut_assoc`, `T5_doubt_monotone`) use none.
- **[Fact]** Milestone 2 theorems added on top of `T1`–`T7` and the five assumption-necessity
  counterexamples: `touchPosix_refl`, `touchPosix_symm`, `touch_imp_touchPosix`,
  `leading_double_slash_touch_witness`, `T6_gatherScoped_sound`, `T7_restsScoped_all_sealed`,
  `scoped_disjoint_manifest_allowed_and_manifest_refused`, and `scoped_readable_manifest_still_refused`.
- **[Measured]** `lake exe trace_checker --scoped`: 30/30 traces, 2,183/2,183 events, 100%
  agreement (`traces.jsonl` 12/12, `adversarial_traces.jsonl` 8/8, `adversarial_traces_m2.jsonl`
  4/4, `wikidata_traces.jsonl` 6/6). `--legacy`: 20/20 traces, 2,127/2,127 events, 100%
  agreement. 6/6 tampered verdicts rejected with exit code 1.

Scope: proves laws of the mathematical model and checks trace conformance; it does not prove
properties of CPython, OS kernels, or physical filesystems.

## 6. Adversarial verification (`experiments/adversarial_steps/`)

- **[Fact]** Against converged `successor.py@972a4089`, all three Milestone 1 soundness bugs
  (`F1-identity-int-vs-str-silent`, `F1-identity-float-vs-str-overwrites-latest`,
  `F4-leading-double-slash-bypass`) and Milestone 2's `M2-F7-resting-on-whole-manifest-scope`
  are defended. Frozen Milestone 1 snapshots (`target_data_steps.py@7cbd42d8`, `ref_model.py`,
  `adversarial_traces.jsonl`) remain unchanged for before/after comparison.
- **[Measured]** Mutation testing kills 15/15 `ref_model.py` mutants, 16/16
  `target_data_steps.py` mutants, and 9/10 `mutants_m2.py` mutants (one equivalent
  defense-in-depth survivor: reverting the redundant `str()` compare in `gather` once
  `_identity` keys on `(name, type, repr)`).

## 7. Integrated Milestone 2 verification

- **[Measured]** `uv run --no-sync --python 3.14 pytest` across 15 test modules (all new
  suites plus `effects_graph_test`, `effects_test`, `relate_test`, `runs_test`, `overlap_test`,
  `schema_test`, `choices_semantics_test`, `match_choices_test`, `conditions_test`,
  `defaults_test`, `infer_test`): **522 passed in 379.36 s**.
- **[Measured]** `uvx ruff check` across all new and modified Python files: passed.
- **[Measured]** `python3 .github/check_attribution.py push --before 9fbaece --after research/wend-successor-2026-12-27`:
  exit 0 across all 21 commits.

## 8. Negative results, limitations, and non-goals

- **[Fact]** Implicit `_makes=True` footgun: `requires(File, Writable).ensures(File, Exists)`
  infers verb `'create'` (`_makes=True`, skipping R7.5 `_origins` even on append-only files);
  append-only manifests must declare `requires(File, Exists, Writable).ensures(File, Exists)`
  (`verbs={'write'}`, `_makes=False`).
- **[Fact]** Prefix-index setup slightly exceeds pruning for tiny graphs (`wikidata`
  compaction planning at N<=60: 68.5 -> 76.3 ms), and `adversarial_wildcard` remains an
  honest O(N^2) worst case.
- **[Fact]** Raw content-MD5 ETags are unsafe for retention (identical-byte rewrites look
  unchanged); durable JSONL `History` is fragile without an exclusive writer lock, fail-closed
  torn-tail rejection, and seal-time `stat` re-checks.
- **[Fact]** `validate(inspect_stray=True)` surfaces `partitions/labels/ZZ/chunk_0.parquet` as
  `misfiled`, while wrong-padding `quarantine/chunk_00.parquet` stays collapsed under
  `extra quarantine`.
- **[Open]** Remaining `wikidata-pq` gaps outside this prototype: `File(PathUnion)` in `Tree`,
  `str` vs `Path` on `Match.path`/`Problem.path`, dependent table-to-key domains in `Tree`,
  semantic chunk-range overlap beyond filenames, `partial` compaction inputs poisoning `gather()`,
  and integrating `history_scale.py`'s index into `History` and `_origins()`.
- **[Definition]** Non-goals: Wend checks path declarations and runtime receipts against
  explicit assumptions. It is not a general workflow scheduler, DAG executor, or content
  verifier.

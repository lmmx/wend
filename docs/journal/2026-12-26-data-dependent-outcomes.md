# 2026-12-26: Compositional Dual-Outcome Effect Algebra (`outcome_algebra`)

Experimental prototype in `wend._experimental.outcome_algebra` on branch
`research/data-dependent-outcomes` (base `master` `5b2582d`). No core `src/wend/*.py`
files, `SEMANTICS.md`, `pyproject.toml`, or existing `research/*` branches are modified.

Labels: **[Definition]**, **[Fact]**, **[Proven]**, **[Measured]**, **[Refuted]**,
**[Open]**, **[Proposal]**.

## 1. Epistemic discipline and scope

- **[Definition]** Every obligation, clash, rerun verdict, and fusion verdict follows
  PR #165's 4-answer separation: `"proved"`, `"conditional"`, `"witnessed"`, or
  `"unknown"`. Check events (`Checked`, `Confirmed`) are never ingested as continuing
  beliefs; `summarize`, `rerun_analysis`, and `fuse` never touch the filesystem.
- **[Definition]** Standard named assumptions are carried explicitly on every summary
  and verdict: `closed_world`, `declared_effects`, `lexical_identity`, `builtin_values`,
  `permissions_preserved` (when `create`/`write` entry checks are retried), and
  `collapsed_abort_overapprox` (when `collapse_abort` is applied).
- **[Fact]** This module owns compositional term algebra (`Atomic`, `Seq`, `Par`, `Alt`,
  `Branch`, `Each`, `Barrier`, `Retry`, `Bound`), multi-phase abort transformers
  (`pre_commit`, `mid_body`, `post_commit`), `Seq` associativity, sound serial `Each`,
  rerun fixed points (`Ab+`), and cross-stage fusion soundness. It does not overlap with
  existential key discovery (`dep_keys`), single-step typestate receipts (`step_receipt`),
  causal belief invalidation (`invalidation`), two-sorted quantified disjointness
  (`quant_disjoint`), or small-step crash-resume bisimulation (`resumable_exec`).

## 2. Formal mechanism and algebraic laws

- **[Definition]** **Normal transformer**:
  `N(T) = (gen, kill, parent_creations, lost)` acts on an incoming fact set `X` by
  `N(T)(X) = (X \ kill) ∪ gen`, where `gen` is a canonical right-biased map keyed by
  `(atom, pattern)` and `lost: frozenset[FactKey]` records every generated fact key
  touched by a subsequent mutation.
  Composition:
  - `kill(A ; B) = kill(A) ∪ kill(B)`
  - `gen(A ; B) = survive(gen(A), kill(B)) ∪_R gen(B)`
  - `lost(A ; B) = lost(A) ∪ lost(B) ∪ killed_keys(gen(A), kill(B))`
  - `pc(A ; B) = pc(A) ∪ pc(B)`

- **[Proven]** **Genuine associativity of `Seq`**:
  Because `survive(F, M)` distributes over union and satisfies
  `survive(survive(F, M₁), M₂) = survive(F, M₁ ∪ M₂)` (an action of the union monoid
  `(℘(M), ∪, ∅)`), and right-biased map merge `∪_R` is associative:
  1. `N((A ; B) ; C) = N(A ; (B ; C))` identically (including `gen` origins!).
  2. `lost((A ; B) ; C) = lost(A ; (B ; C))` identically because
     `touches(M_B, k) ∨ (¬touches(M_B, k) ∧ touches(M_C, k)) ⟺ touches(M_B ∪ M_C, k)`.
  3. **Prefix-context `ObligationSite`**: every site `s` carries
     `(prior_kill, prior_gen, prior_lost)` and shifts across `N(A)` via the exact same
     monoid action — never prematurely freezing `"external"` status across intervening
     mutations. Evaluating `s` happens against `(given, s.prior_gen, s.prior_lost,
     s.prior_kill)`.
  4. **Multi-phase abort transformer set `Ab(T)`**: each `AbortPath` carries
     `(phase, kill, gen, parent_creations, lost, cut_label)` with
     `phase ∈ {"pre_commit", "mid_body", "post_commit"}` ordered by `max`.
     `Ab(A ; B) = Ab(A) ∪ {N(A) ; p | p ∈ Ab(B)}` is strictly associative (unlike
     `effect_algebra.py`'s collapsed `intersect_facts` abort summary).

- **[Definition]** **Sound serial and parallel `Each`**:
  - Under `Same(*shared), Differ(*key)`:
    - `parallel=True` checks symmetric concurrent cross-key clashes (`B(k₁) ↔ B(k₂)`
      across `norm` and abort phases, including `temp`, `replace`, `post_commit`,
      `unassigned`, and `parent_conflict`) **and** sequential cross-iteration hazards.
    - `parallel=False` permits sequential writes to a shared path when no precondition is
      violated, **and** checks sequential cross-iteration precondition hazards
      (`B(k₁).norm` and `B(k₁).abort` against `B(k₂).entry_reqs`). Any violation emits
      `Clash(kind="cross_iter_hazard")` and overrides the obligation site to `"refuted"`
      (when unconditional & always in `norm`) or `"at risk"` (`context="cross_iteration"`).

- **[Definition]** **Multi-phase `PostCommit` cuts**:
  An `Atomic` step with `atomic_commit=True` and `post_commit=(PostCommit(...),)` emits:
  - `pre_commit` (`cut_label="before_commit"`): outputs untouched; only temps/parents apply.
  - `post_commit` (`cut_label`, e.g. `"post_rename_pre_manifest"`): main commit/renames
    succeeded (`main_ensures` hold where untouched), post-commit tail has not run.
  - `post_commit` (`"{cut_label}_partial_tail"`): main commit succeeded and tail partially
    ran (`gen` conservative).

- **[Definition]** **Tagged branching (`Branch` / `Alt`) & dynamic `Barrier`**:
  `Branch(label, term)` retains per-branch `BranchFootprint` records inside `Summary.branches`
  while `Alt` joins via sound fact intersection (`intersect_facts`) and mutation union.
  `Barrier(name, stage)` seals a stage boundary and causes `fuse` to refuse fusing across it.

- **[Definition]** **Exact vs collapsed abort sets (`collapse_abort`)**:
  `collapse_abort(summary)` is a sound over-approximation merging all `AbortPath`s into a
  single worst-case cut (`kill = ⋃`, `pc = ⋃`, `lost = ⋃`, `gen = ⋂`, `phase = max`),
  explicitly tagging `COLLAPSED_ABORT_OVERAPPROX`.

- **[Fact]** **Non-widening `Bound` and `Replace` readback**:
  `Bound` rejects `Kind`, `type` (treating `bool` distinct from `int`), `choices`, `..`,
  rooted-path widening, and key-to-shared collapses (`WideningError`). `Replace` requires
  `relate_runs(expr, expr, Same(*shared), Differ(*key)).same == "never"` and zero sibling
  port collisions (`UnsafeReplaceError`).

## 3. Failed routes / counterexamples

- **[Refuted]** **PR #165 `Seq` associativity bug (`effect_algebra.py`)**:
  With `make` (`ensures(File, Exists)`), `touch` (`requires(Writable)`, no `delete`), and
  `use` (`requires(File, Exists, Readable)`), the old rule left `use`'s obligations
  `"external"` inside `Seq(touch, use)`, letting `Seq(make, Seq(touch, use))` falsely
  discharge them across `touch`, while `Seq(Seq(make, touch), use)` reported `"at risk"`.
  Reproduced and fixed in `tests/outcome_algebra_test.py::test_pr165_seq_associativity_refutation_and_fix`.
  New algebra gives canonical equality and exact agreement with `EffectGraph.obligations`:
  `exists: at risk`, `file: at risk`, `read: external`.
- **[Refuted]** **First draft of `eval_site` lost-fact check**:
  Initially, `eval_site` checked `f_atom in _IMPLIES.get(s.atom, ())` (reversed implication)
  plus an overly broad `if s.prior_lost:` catch-all. On `make -> touch -> use`, that marked
  `use.inp requires read` as `"at risk"` even though `make` never established `read` and
  `touch` declared no `delete`. Fixed to require `s.atom in (f_atom, *_IMPLIES.get(f_atom, ()))`,
  matching `EffectGraph.obligations` 100%.
- **[Refuted]** **PR #165 serial `Each` bug (`effect_algebra.py`)**:
  `Each(..., parallel=False)` skipped cross-key checks, silently discharging a body that
  requires `Exists(lock.txt)` and then deletes `lock.txt`, even though iteration 2 fails.
  Fixed in `test_pr165_serial_each_refutation_and_fix` and verified concretely by the 2-key
  operational oracle `test_small_world_each_and_fuse_oracle`.
- **[Refuted]** **Collapsed `abort.must_facts` non-associativity**:
  In `effect_algebra.py`, collapsing `abort` with `intersect_facts` at each `Seq` step is
  not associative when `B` deletes/mutates on `norm` with empty `B.abort` and `C` restores
  on `C.abort`. Keeping `Ab(T)` as an explicit `AbortPath` transformer set eliminates this.
- **[Refuted]** **`atomic_commit=True` alone is safe against post-commit crashes**:
  When a step renames `routed/chunk_{chunk}.parquet` → `data/chunk_{chunk}.parquet` and
  then appends `manifest.jsonl` (`PostCommit`), crashing between rename and manifest
  append leaves `dst` existing and `src` absent — retry fails unconditionally (`status="unsafe"`,
  `phase="post_commit"`, `cut_label="post_rename_pre_manifest"`).
  Verified in `test_post_commit_crash_counterexample`.
- **[Refuted]** **Undecidability of exact data-dependent weakest preconditions**:
  Two `Alt` programs with identical static declarations and summaries whose runtime branch
  predicates depend on arbitrary file contents diverge on whether `out` exists or is absent
  (`test_undecidable_data_dependent_branch_predicate_boundary`). No sound static outcome
  algebra can discharge either outcome unconditionally.
- **[Refuted]** **`collapse_abort` precision loss**:
  Collapsing the 3 exact cuts of a `PostCommit` step into 1 merged cut loses the
  `"between_rename_and_manifest"` cut label and drops `exists(data.pq)` from cut 1's
  `must_keys` while remaining sound (`collapsed.abort_must_keys <= exact.abort_must_keys`).
- **[Refuted]** **Oracle crash-cut mismatch on `atomic_commit=True`**:
  Running `mid_body` and `post_commit_before_tail` cuts against `make_f_abs` and `del_f`
  (declared `atomic_commit=True`, no `PostCommit`) broke retry in **8/8** enterable worlds
  per cut (**48** failures total). Scoping oracle cuts to each step's declared commit
  contract yields **0** failures, proving why `PostCommit` must be declared explicitly.
- **[Refuted]** **Leftover `.tmp`, non-injective `Replace`, `Alt` union**:
  Leftover `Temp` requiring `Absent` blocks retry even under `atomic_commit=True`;
  `Replace` is refused on `claims_refs` (missing `chunk`) and `{a}-{b}.csv` (key `a`);
  `Alt(made, gone)` discharges neither `exists` nor `absent`.

## 4. Real pipelines previously unrepresentable

1. **Wikidata `WRITE -> COLLECT -> KEEP`** (`test_wikidata_write_collect_keep_pipeline`,
   `bench/outcome_algebra_bench.py`):
   - `WRITE`: 4-way tagged branches (`['both', 'json_fallback', 'main_only', 'scholar_only']`),
     open `table`, `rows`/`first`/`last`/`first_kind`/`last_kind`, open temps
     (`*.tmp`, `*.rowgroups`, `claims_refs/*.tmp`), `Replace` on `routed/` and explicit
     `UnsafeReplaceError` refusal on `claims_refs/`. `clashes=80`, `parallel_safe=False`.
   - `COLLECT`: serial `Each`, atomic move `routed/ → data/{num}`, `PostCommit` on
     `manifest.jsonl` and `manifest.split.jsonl` (`abort_paths=3`, `post_commit=True`,
     `rerun=unsafe`, `cuts=3`).
   - `KEEP`: key-owned `Replace`, `abort_paths=1`, `clashes=0`.
   - `fuse(WRITE, COLLECT)`: `fusible=False` (`reasons=184`), and also blocked by
     `Barrier("after_write", write_stage)`.
2. **NYC Taxi `partition -> compact -> purge`** (`test_nyc_taxi_partition_compact_purge_pipeline`):
   - `partition` (open `(year, month)` + `.tmp`) vs `partition_naive` (fixed `part-0.parquet`
     collision detected), dynamic `Barrier("all_partitioned", part_stage)` blocking fusion
     into `compact`, destructive `purge` with `PostCommit("audit", purge.log)` reported
     `unsafe` (`post_commit_hazard=True`).

## 5. Verification and measured results

- **[Measured]** `ruff check src/wend/_experimental/outcome_algebra.py tests/outcome_algebra_test.py bench/outcome_algebra_bench.py`:
  **All checks passed (0 errors)**.
- **[Measured]** `uv run --no-sync pytest tests/outcome_algebra_test.py -q`:
  **16 passed in 5.40s**.
  - Exhaustive `Seq` associativity over all **8³ = 512 triples**: **0 mismatches** (`2,519.6 ms` standalone).
  - Compound `Seq` associativity across `Alt`, `Par`, `Branch`, `Retry`, `Each`, `Barrier`: **0 mismatches**.
  - Independent small-world operational trace verifier (zero calls to `outcome_algebra`
    rules; 16 initial worlds, all permitted crash cuts, all pairs + 120 random triples):
    **0 broken `must_facts`, 0 broken `discharged`, 0 broken `refuted`, 0 broken `rerun_safe`**.
  - Independent 2-key (`k1`, `k2`) `Each`/fusion oracle: exact match on `consume_shared_lock`
    (`serial_safe=False`, `k2` fails), `append_shared_log` (`serial_safe=True`, `k2` succeeds),
    `disjoint_per_key` (`serial_safe=True`), and fused vs unfused equivalence.
  - Deterministic live monkeypatched mutation suite: **16/16 killed (100% kill rate)**
    (`M01_seq_drop_prior_kill`, `M02_serial_each_skip_cross_iter`, `M03_ignore_post_commit_cut`,
    `M04_alt_union_must_facts`, `M05_temp_absent_in_abort`, `M06_replace_skips_readback`,
    `M07_bound_allows_widening`, `M08_barrier_allows_fusion`, `M09_fuse_skips_reverse`,
    `M10_fuse_skips_abort_temp`, `M11_par_forgets_mate_kill`, `M12_collapse_hides_assumption`,
    `M13_retry_ignores_rerun`, `M14_abort_compose_drops_phase`, `M15_branch_loses_label`,
    `M16_each_keeps_non_existing_must`).
- **[Measured]** `bench/outcome_algebra_bench.py`:
  - `effects_corpus.py` (8 pipelines, `1,522.2 ms`):
    - per-step (`atomic_commit=False`): `16 safe, 0 at_risk, 16 unsafe`
    - per-step (`atomic_commit=True`): `32 safe, 0 at_risk, 0 unsafe`
    - pipeline (`atomic_commit=False`): `0 safe, 0 at_risk, 8 unsafe`
    - pipeline (`atomic_commit=True`): `2 safe, 0 at_risk, 6 unsafe`
  - Wikidata `WRITE -> COLLECT -> KEEP`: **`917.2 ms`** (vs `5,615 ms` in `effect_algebra.py`,
    **6.1× faster** while modeling 4-way tagged branches, JSON fallback, and post-commit cuts).
  - NYC Taxi `partition -> compact -> purge`: **`86.7 ms`**.
  - Complexity pricing (`n` sequential `PostCommit` steps, exact `AbortPath` set vs `collapse_abort`):

| `n` | exact `AbortPath`s | exact time (ms) | collapsed paths | collapse time (ms) | sites |
|---:|---:|---:|---:|---:|---:|
| 2 | 6 | 3.24 | 1 | 1.48 | 4 |
| 4 | 12 | 10.00 | 1 | 4.76 | 8 |
| 8 | 24 | 36.28 | 1 | 12.51 | 16 |
| 16 | 48 | 153.34 | 1 | 63.66 | 32 |
| 32 | 96 | 745.34 | 1 | 442.55 | 64 |

  Exact `AbortPath` count grows linearly (`3n`), avoiding exponential blowup; runtime scales
  quadratically in `n` due to `survive`/`gen_merge` across `O(n)` sites and `O(n)` abort cuts.

## 6. Open items

- **[Open]** `Par` abort-path composition uses antichain pruning (`prune_abort_paths`) to
  prevent blowup on wide parallel trees; worst-case incomparable parallel `Alt` nests can
  still grow exponentially without `collapse_abort`.
- **[Open]** `NO_POST_COMMIT_CRASH` is defined as an assumption constant; deciding whether
  `rerun_analysis` should automatically attach it to every `atomic_commit=True` step lacking
  `post_commit` declarations is left open for review.
- **[Open]** `fuse` currently re-checks `Seq(A, B)` cross-iteration hazards in addition to
  symmetric `_pair_clashes`, which provided defense-in-depth (requiring M09 and M10 mutants
  to disable both paths to demonstrate necessity).

## 7. Reviewable implementation proposal

**[Proposal]** If any piece graduates from `wend._experimental.outcome_algebra` toward core
`wend`, keep it minimal and staged:
1. Adopt the **prefix-context `ObligationSite`** and **transformer `NormalTransformer`**
   composition laws first — small surface area (~120 lines), directly fixes `Seq`
   associativity and agrees 100% with `EffectGraph.obligations`.
2. Add **serial `Each` cross-iteration precondition checking** (`_cross_iter_hazards`)
   before considering fusion or retry combinators.
3. Introduce **`PostCommit`** as an explicit declaration on steps that mutate manifests or
   logs after atomic renames, so `atomic_commit=True` is never mistaken for full
   end-to-end crash-idempotency.
4. Keep `Branch`, `Barrier`, and `collapse_abort` experimental until real pipeline
   callers validate their ergonomic shape.

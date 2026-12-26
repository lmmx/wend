# 2026-12-26: Dual-outcome effect composition and crash algebra

Prototype extending `wend.effects.EffectGraph` and `wend._experimental.runs.Runs` with
compositional dual-outcome (normal + abort) may/must summaries, explicit temporary and
replace-family effects, rerun/idempotency classification, cross-key loop fusion, and
non-widening substitution checking (`src/wend/_experimental/effect_algebra.py`).
Not public API; nothing in core `wend` changes.

Labels: **[Definition]**, **[Fact]**, **[Proven]**, **[Measured]**, **[Refuted]**, **[Open]**.

## 1. Domain and term grammar

- **[Definition]** The term grammar has seven constructors (`src/wend/_experimental/effect_algebra.py:457-668`):
  `Atomic(step, temps=(), replaces=(), key=(), shared=(), open=(), optional=(), atomic_commit=False, existing=(), abort_temps=())`,
  `Seq(a, b)`, `Par(a, b)`, `Alt(a, b)`, `Each(key, body, shared=(), parallel=True)`,
  `Retry(body)`, and `Bound(body, env)`.
- **[Definition]** Each term evaluates to a `Summary(req, norm, abort, clashes, dir_conds, assumptions, ...)`
  where `norm` and `abort` each carry `(must_facts, may_mutations, parent_creations, lost)`.
  `must_facts` holds on every execution taking that outcome; `may_mutations` over-approximates
  every write, create, delete, temp, replace, parent creation, or unassigned port.
- **[Definition]** `abort` models failure at any intermediate point after entry checks pass.
  For `atomic_commit=False`, `abort.may_mutations` includes all normal outputs, missing parent
  creations, temps, and abort-only temps. For `atomic_commit=True`, `abort.may_mutations`
  excludes normal outputs (pre-commit abort model) and retains missing parent creations and
  temps; `assumptions` records `"atomic_commit"`.
- **[Definition]** Explicit primitives address the open gaps of `docs/journal/2026-12-24-run-constraints.md` §5:
  - `Alt(a, b)` computes `must_facts = intersect_facts(a, b)` (using implication closure:
    `read => exists`, `list => exists ∧ dir`, child presence => ancestor `exists ∧ dir`,
    ancestor absence => child `absent`, and common parent directories implied by both branches)
    and `may_mutations = a ∪ b` for both `norm` and `abort`.
  - `Temp(name, expr)` records `create|write|delete` in `norm.may_mutations` and `abort.may_mutations`,
    adds `absent(expr)` to `norm.must_facts`, and omits `absent(expr)` from `abort.must_facts`.
  - `Replace(name, expr, key, shared=())` verifies
    `relate_runs(expr, expr, Same(*shared), Differ(*key)).same == "never"` via
    `check_replace_soundness` (raising `UnsafeReplaceError` on failure, empty key, overlapping
    key/shared, or sibling-port collision) and records `delete` in `may_mutations`.
- **[Fact]** Every `Summary` records explicit assumptions in `Summary.assumptions`:
  `closed world`, `declared effects`, `lexical identity`, plus `builtin_values` when enabled,
  `atomic_commit` when pre-commit abort is assumed, and `permissions_preserved` when rerun
  checks inspect `create`/`write` preconditions.
- **[Fact]** Observes-only ports (`requires(Exists)` with empty `verbs`) classify as
  non-mutating observers rather than unknown-effect changers (`effect_algebra.py:1512`),
  matching `wend.effects.EffectGraph` (`src/wend/effects.py:401,756`).

## 2. Algebraic laws and theorems

- **[Proven]** Associativity of `Seq`: `norm.must_facts` satisfies
  `((A.must \ B.muts) ∪ B.must) \ C.muts ∪ C.must = (A.must \ (B.muts ∪ C.muts)) ∪ (B.must \ C.muts) ∪ C.must`.
  `abort(Seq(A, B)) = A.abort ∪ (A.norm ; B.abort)` distributes identically over `Seq` for both
  `must_facts` and `may_mutations`.
- **[Proven]** Commutativity and associativity of `Par` and `Alt`, plus idempotence of
  `Alt(A, A)` modulo logical entailment of redundant implied parent facts (`exists`, `dir`).
- **[Proven]** Cross-key fusion soundness (`fuse(Seq(Each(k, A, shared), Each(k, B, shared)))` →
  `Each(k, Seq(A, B), shared)`): requires matching `key` and `shared` and zero clashes under
  `Same(*shared), Differ(*k)` across (1) forward `A(k1) ↔ B(k2)`, (2) reverse `B(k1) ↔ A(k2)`,
  (3) self-crossings `A(k1) ↔ A(k2)` and `B(k1) ↔ B(k2)` when `parallel=True`, and
  (4) abort cross-key crossings `A.abort(k1) ↔ B(k2)` and `B.abort(k1) ↔ A(k2)` (plus self-abort
  when parallel). Non-shared parameters on the second path are renamed before `shared_parent`
  checks (`effect_algebra.py:1849-1854`) so distinct keys do not collapse into a false shared parent.
- **[Proven]** Substitution monotonicity (`Bound(body, env)`): `check_non_widening` rejects
  concrete or symbolic substitutions that widen `Kind`, `type` (treating `bool` as distinct from
  `int`), or `choices` (keyed by `(type, value, repr)`), introduce `".."` or rooted paths into
  `SubPath`/`Segment`, or collapse a key parameter into a shared parameter, raising
  `WideningError`. For non-widening `σ`, `L(σ(e)) ⊆ L(e)` preserves `"never"`, disjointness,
  and fusion soundness.
- **[Fact]** `rerun_analysis(P)` iterates the monotone abort outcome `ab+` to a fixed point
  (`_abort_fixed_point`) and classifies every exposed entry precondition as `"safe"`,
  `"at_risk"`, or `"unsafe"` with offending port/mutation provenance. `Retry(P)` propagates
  rerun findings into `req` with context `"rerun"` so upstream `Seq(Init, Retry(P))` cannot
  falsely discharge an endangered precondition.

## 3. Refuted claims and adversarial counterexamples

- **[Refuted]** Union of `must_facts` on `Alt(made, gone)` discharges neither `exists` nor
  `absent`; `tests/effect_algebra_test.py::test_alt_intersection_never_union_of_must_facts`
  verifies both downstream checks become `"at risk"`.
- **[Refuted]** Two `Absent`-guarded outputs with `atomic_commit=False` self-refute on rerun
  after partial publication (`"unsafe"` on both `o1` and `o2`); `atomic_commit=True` alone
  becomes `"safe"` under pre-commit abort (`test_partial_publish_rerun_failure_vs_atomic_commit`).
- **[Refuted]** `atomic_commit=True` does not make a step rerun-safe when a `Temp` port requires
  `Absent`; leftover `.tmp` files block retry (`test_leftover_tmp_blocks_rerun_even_with_atomic_commit`).
- **[Refuted]** `Seq(s1, s2)` of two individually `atomic_commit=True` steps is `"unsafe"` when
  `s1` creates an `Absent`-guarded output before `s2` aborts (`test_seq_abort_after_step1_breaks_rerun_and_par_mate_risk`).
- **[Refuted]** `Replace` on `{a}-{b}.csv` with key `a` is refused with `UnsafeReplaceError`, as
  are empty keys and sibling-port collisions (`test_replace_refused_on_non_injective_key`,
  `test_replace_refused_when_colliding_with_sibling_port`).
- **[Refuted]** Allowing `Path("../secret")` for `SubPath("rel")` under `/r/m/` breaks lexical
  disjointness (`posixpath.normpath("/r/m/../secret") == "/r/secret"`); `Bound` rejects all
  tested widening forms (`test_bound_rejects_widening_substitutions`).
- **[Refuted]** `Seq(Each(A), Each(B))` where `A` reads `state.json` and `B` writes `state.json`
  is rejected by `fuse` due to reverse cross-key interference, even with `parallel=False`
  (`test_fuse_rejects_reverse_cross_key_hazard_and_allows_disjoint`, mutant `M10`).
- **[Refuted]** `fuse` rejects abort-only cross-key temp interference in `staging/`
  (`test_fuse_rejects_abort_only_cross_key_interference`, mutant `M11`).
- **[Refuted]** Missing-parent race between `A(k1)` and `A(k2)` under `parallel=True` blocks
  fusion of `out/{k}.csv` → `done/{k}.ok` when only `{root}` is declared `existing`; adding
  `out/` and `done/` to `existing` or setting `parallel=False` allows fusion.

## 4. Verification and measurements

- **[Measured]** Independent small-world operational trace verifier (`tests/effect_algebra_test.py`,
  zero calls to `effect_algebra` summary/obligation/rerun/fuse rules):
  - Main suite: **478 terms** (14 `Atomic`, all `Seq`/`Par`/`Alt` pairs, 100 sampled nested
    triples, seed 0) × **16 initial filesystem states** = **22,263 traces** exploring every
    mid-step crash cut (outputs, missing parent dirs, temps) and `Par` interleavings —
    **0 broken `discharged`, 0 broken `refuted`, 0 broken `must_facts`, 0 broken `rerun_safe`**.
  - Fusion suite (`test_small_world_fuse_verifier`): **9 pairs × 8 states** (2 concrete keys
    `k1`, `k2`): **3 fusible**, **6 rejected**, **0 unsound fuses**.
- **[Measured]** Deterministic mutation suite (`tests/effect_algebra_test.py`, 14 mutants):
  **14/14 killed** (`M01_alt_union_norm`, `M02_alt_union_abort`, `M03_alt_forgets_branch_muts`,
  `M04_temp_no_norm_mutation`, `M05_temp_keeps_absent_in_abort`, `M06_replace_omits_delete`,
  `M07_replace_skips_readback`, `M08_atomic_false_omits_partial_cuts`, `M09_retry_ignores_abort`,
  `M10_fuse_skips_reverse_check`, `M11_fuse_skips_abort_check`, `M12_bound_allows_widening`,
  `M13_par_forgets_mate_mutations`, `M14_seq_skips_parent_invalidation`).
- **[Measured]** `bench/effect_algebra_bench.py` on `bench/effects_corpus.py` (8 pipelines, 339.4 ms):
  - Per-step rerun (`atomic_commit=False`): **16 safe, 16 unsafe**.
  - Per-step rerun (`atomic_commit=True`): **32 safe**.
  - Pipeline rerun (`atomic_commit=False`): **8 unsafe**.
  - Pipeline rerun (`atomic_commit=True`): **1 safe (`subpaths`), 7 unsafe**.
  - `renames` sequential-order obligations match `EffectGraph.obligations(g.order())` (8/8
    non-external obligations identical).
- **[Measured]** `bench/effect_algebra_bench.py` on `bench/wikidata_pq_steps.py` (5,615 ms):
  - `WRITE` (with 2 explicit `Temp`s, 6 `Replace` outputs, optional parts): `norm_must=16`,
    `abort_must=0`, `replace_del_muts=6`, `temp_muts=2`, `rerun=safe`, `each_clashes=2`
    (`claims_refs` self-collision).
  - `COLLECT`: `norm_must=22`, `abort_must=0`, `rerun=safe`, `each_clashes=9` (23 w/ parent).
  - `KEEP`: `norm_must=0`, `abort_must=0`, `replace_del_muts=1`, `rerun=safe`, `each_clashes=0`.
  - `Alt(main?, scholar?)`: `norm_must=0`, `norm_muts=6` (discharges neither `exists` nor `absent`).
  - `fuse(Each(WRITE); Each(COLLECT))`: `fusible=False` (8 reasons, including `claims_refs`
    and `{root}/{release}/data` parent conflicts).
- **[Measured]** Synthetic multi-stage `Each` fusion suite (117.1 ms): **4/8 fusible**
  (`disjoint_map_map`, `disjoint_map_map_serial`, `shared_readonly_cfg`, `existing_parent_ok`),
  **4/8 rejected** (`map_reduce_barrier`, `reverse_state_update`, `abort_only_crash_log`,
  `missing_parent_no_existing`).

## 5. Open items

- **[Open]** `EffectGraph` core issue noted in `docs/journal/2026-12-24-run-constraints.md` §5
  (`data/{table}/…` vs `data/manifest.jsonl` left `"unknown"`) remains untouched in core
  `src/wend/effects.py`.
- **[Open]** `atomic_commit=True` models pre-commit aborts only; post-commit crashes before
  process return are not distinguished as a separate outcome class.
- **[Open]** `rerun_analysis` assumes permissions on `Writable`/`Creatable` outputs are
  preserved across retries (`permissions_preserved`).
- **[Open]** `Each` currently drops non-existing per-key `must_facts` on exit because the key
  universe may be empty; tracking universally quantified per-key facts for non-empty domains
  remains open.

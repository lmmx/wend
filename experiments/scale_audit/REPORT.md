# Scalable Sound Collision and Dependency Analysis Report

## Scope

This report records the design, formal pruning invariant, before/after benchmarks,
differential equivalence verification, and honest negative results for the
candidate-pruning index and structural memoization added to `src/wend/effects.py`.

All measurements were taken on CPython 3.14.10 on Linux (`x86_64`), with clean
timing passes (no `tracemalloc` overhead) and separate `tracemalloc` heap passes.
Reproduce with:

```bash
uv run --python 3.14 python bench/scale_effects.py
uv run --python 3.14 pytest tests/effects_scale_oracle_test.py -q
uv run --python 3.14 pytest tests/platform_semantics_probe_test.py -q
```

Baseline commit: `origin/master` (`661e8992b81a168080db5e170b49adcbe9eca3de`).
Raw JSON outputs: `baseline.json`, `baseline_sym_indep.json`, `optimized.json`.

## Summary of Changes (`src/wend/effects.py`)

Public API is unchanged. An internal keyword-only flag `_index: bool = True` was
added to `EffectGraph.__init__` solely for differential equivalence testing
against exact brute-force iteration (`_index=False`).

1. **Sound multi-anchor prefix extraction (`_extract_prefixes`)**:
   - Extracts `(anchor, segs, rem_min, exact)` for each `PathExpr` or `PathUnion`
     alternative (collapsing per anchor to LCP when a union exceeds 8 distinct
     alternatives).
   - Preserves literal `".."` segments verbatim in `segs`, matching
     `PurePosixPath` lexical identity (`docs/SEMANTICS.md` §15, §15.4).
   - Distinguishes `collect_lit` from `exact` so a shared `HeadParam` collects its
     leading literal segments (e.g. `P(root) / "stage42" / ...`) while keeping
     `exact=False` for deferred operations.
   - Handles `Deferred` ops soundly: `relative_to` -> relative anchor `("rel",)`
     with empty prefix; `with_name` / `with_suffix` / `with_stem` -> preserves
     `segs` when `rem_min >= 1`, otherwise drops the trailing literal segment;
     `parent` -> pops one segment when `exact` or decrements `rem_min`; `join` ->
     extends only when `left` is `exact` and `right` is guaranteed relative.
   - Under `shared=False`, `HeadParam` maps to `Wild` (`anchor=None`).
2. **Multi-anchor prefix trie (`_PrefixIndex` / `_AnchorTrie`)**:
   - Direct-touch queries (`Dependency`, `Hazard`, `Conflict(via="path")`) treat
     literal anchors (`"/"`, `"//"`, `""`) as pairwise disjoint, and treat any
     `HeadAnchor` (including differing defaults under `shared=True`) conservatively
     against all other anchors.
   - Candidate indices are returned sorted in brute-force order so `edges`,
     `hazards`, and `conflicts` preserve deterministic ordering.
3. **Sound `via="parent"` missing-ancestor bucket index (`_parent_entries_for`)**:
   - Indexes only when at least one port checks creation (`Creatable`/`Writable`).
   - Maps each port to its shallowest non-existing literal prefix below a
     guaranteed-existing prefix (using memoized `_exists_prefix`), ensuring sibling
     ports such as `/p/a/b/x.csv` and `/p/a/c/y.csv` with missing `/p/a` stay in
     the same bucket and never drop a `via="parent"` conflict.
   - Cross-anchor pairs and non-`PathExpr` / `Deferred`-after-`_view` heads are
     handled conservatively to match `EffectGraph._shared_parent` identically.
4. **Structural memoization**:
   - `self._analyses` is keyed by full structural key (`_struct_key`, preserving
     parameter types, choices, defaults, format specs, and union alternatives,
     ignoring declarations) rather than Python `id()`.
   - `self._exists_cache` caches `_exists(expr)` results by `_expr_key`.

## Before / After Benchmarks

### Primary workloads (median wall time, ms; `_apart` calls; `new_ana` built; peak MB)

| Workload | N | Ports | Base ms | Opt ms | Speedup | Base `_apart` | Opt `_apart` | Base `new_ana` | Opt `new_ana` | Base MB | Opt MB |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `disjoint_chain` | 12 | 24 | 0.84 | 0.91 | 0.92× | 210 | 15 | 16 | 14 | 0.03 | 0.05 |
| `disjoint_chain` | 72 | 156 | 9.88 | 5.48 | 1.8× | 8,604 | 87 | 88 | 86 | 0.18 | 0.27 |
| `disjoint_chain` | 144 | 314 | 31.95 | 11.38 | **2.8×** | 34,776 | **173** | 174 | 172 | 0.37 | 0.62 |
| `disjoint_chain` | 500 | 1,097 | 318.89 | 51.04 | **6.2×** | 423,250 | **600** | 601 | 599 | 1.54 | 2.84 |
| `disjoint_chain` | 1,000 | 2,197 | 1,249.43 | 125.69 | **9.9×** | 1,696,500 | **1,200** | 1,201 | 1,199 | 3.28 | 6.09 |
| `wikidata` | 12 | 32 | 3.32 | 1.43 | 2.3× | 452 | 8 | 104 | 25 | 0.15 | 0.09 |
| `wikidata` | 72 | 192 | 132.95 | 12.10 | **11.0×** | 17,112 | 48 | 3,984 | 385 | 5.78 | 0.83 |
| `wikidata` | 144 | 384 | 496.32 | 37.50 | **13.2×** | 68,784 | **144** | 16,080 | **1,405** | 23.80 | **2.77** |
| `wikidata` | 500 | 1,334 | 9,547.41 | 415.85 | **23.0×** | n/a | 1,323 | n/a | 14,733 | n/a | 27.30 |
| `wikidata` | 1,000 | 2,666 | skipped | 1,974.02 | — | n/a | 4,956 | n/a | 56,980 | n/a | 103.62 |
| `wikidata_deep` | 12 | 32 | 3.23 | 1.62 | 2.0× | 452 | 8 | 92 | 29 | 0.14 | 0.10 |
| `wikidata_deep` | 72 | 192 | 105.46 | 7.41 | **14.2×** | 17,112 | 48 | 3,540 | 133 | 5.32 | 0.45 |
| `wikidata_deep` | 144 | 384 | 452.78 | 21.81 | **20.8×** | 68,784 | **144** | 14,328 | **433** | 21.97 | **1.15** |
| `wikidata_deep` | 500 | 1,334 | 6,179.30 | 110.27 | **56.0×** | n/a | 1,323 | n/a | 2,982 | n/a | 7.48 |
| `wikidata_deep` | 1,000 | 2,666 | skipped | 460.87 | — | n/a | 4,956 | n/a | 10,480 | n/a | 23.75 |
| `taxi` | 12 | 20 | 18.93 | 19.04 | 1.00× | 162 | 14 | 18 | 18 | 0.26 | 0.27 |
| `taxi` | 72 | 120 | 692.16 | 658.21 | 1.05× | 6,012 | 444 | 468 | 468 | 1.06 | 1.20 |
| `taxi` | 144 | 240 | 2,707.08 | 2,872.89 | 0.94× | 24,120 | **1,752** | 1,800 | 1,800 | 3.59 | 3.99 |
| `taxi` | 500 | 834 | 33,979.54 | 31,228.98 | 1.09× | n/a | n/a | n/a | n/a | n/a | n/a |
| `symbolic_shared` | 12 | 24 | 527.54 | 488.89 | 1.08× | 227 | **36** | 153 | **49** | 0.50 | 0.51 |
| `symbolic_shared` | 72 | 144 | 19,868.86 | 18,379.34 | 1.08× | n/a | n/a | n/a | n/a | n/a | n/a |
| `symbolic_indep` | 12 | 24 | 11,562.80 | PENDING | PENDING | n/a | n/a | n/a | n/a | n/a | n/a |

Notes:
- On `disjoint_chain 1000`, candidate pruning drops `_apart` calls by **1,414×**
  (1,696,500 -> 1,200) with strictly linear scaling in N.
- On `wikidata` and `wikidata_deep`, the combined prefix trie, missing-ancestor
  bucket index, and `_exists_cache` reduce `new_ana` by **11.4×–33.1×** at N=144,
  reduce peak heap memory by **8.6×–19.1×**, and deliver **13×–56×** wall-time
  speedups (bringing N=1,000 from infeasible to 0.46 s / 1.97 s).
- At N=500 in `wikidata` (`existing=["/wd"]`), 13,861 of the 15,184 links are
  genuinely true `via="parent"` conflicts (all `partition` steps share missing
  ancestor `/wd/partitioned`). Adding `/wd/partitioned` to `existing`
  (`wikidata_deep`) eliminates those cross-table/lang parent conflicts and drops
  N=1,000 to 0.46 s.

## Honest Negative Results

1. **Candidate pruning alone does NOT speed up `taxi`'s 2.7 s / 144-run wall time.**
   The prefix trie skips **92.7%** of pair comparisons on `taxi 144`
   (24,120 -> 1,752 `_apart` calls), yet wall time remains ~2.7–2.9 s.
   `cProfile` on `taxi 72` shows **99.5%** of runtime (2.17 s of 2.21 s) is inside
   `_relate._overlap` + `_relate._search` evaluating the remaining **genuinely
   overlapping** `(partition.out, compact.src)` pairs: `partition.out` has open
   `year`/`month` under `trips/service=green/`, and `compact.src` names concrete
   `year=2020..2023/month=01..12`. Each pair triggers ~158 `PathExpr.render()`
   calls searching for a witness (`year=2020` is absent from the small sample pool,
   so `_overlap` returns `maybe` and `_search` retries and returns `unknown`).
   Speeding up `taxi` requires optimizing `_overlap`/`_search` (or analytic
   witness construction for fixed-width formatted integers), not candidate pruning.
2. **Same pattern in `symbolic_shared`.** The trie cuts `_apart` calls by **6.3×**
   (227 -> 36 at N=12) and `new_ana` by **3.1×** (153 -> 49), yet the remaining
   36 `SubPath`/`Deferred`/`PathUnion` pairs consume ~489 ms inside `_overlap`.
3. **All-wildcard graphs remain O(N²).** When every port starts with a `HeadParam`
   plus `SubPath` and no literal prefix discriminates, sound pruning must keep all
   pairs as candidates.
4. **Bugs caught during development:**
   - Single-anchor fast path in `_PrefixIndex.query` initially omitted
     `entries[0][0] in self.by_anchor`, dropping a `HeadAnchor` vs `LitAnchor`
     hazard (caught by `tests/effects_scale_oracle_test.py` on `thorough#20`).
   - `_parent_entries_for` initially trusted `extract(e)` for `Deferred` heads
     whose `_view(e).head` remains `Deferred` (e.g. `parent` of a `SubPath`),
     missing a `via="parent"` conflict where `EffectGraph._shared_parent` returns
     `(True, None)` (caught by `tests/effects_scale_oracle_test.py` on `seed#280`).
   - `_extract_expr_prefix` initially set `collect_lit = exact`, failing to
     collect literal segments after a shared `HeadParam` (caught by the
     `disjoint_chain` benchmark).

## `History.since` / `_origins` Scaling Audit (`data-steps-model@7cbd42d8`)

Inspected `origin/claude/data-steps-model:src/wend/_experimental/data_steps.py`
lines 1044–1220:

- `History._since(receipt, ports, events)` scans all `events.values()` linearly
  and checks every `(port, later_run, changer)` triple via `_doubtful`, giving
  **O(E · P · Q)** per call.
- `History.gather(runs, port, of)` calls `self._since` inside `for env in asked`,
  giving **O(N²)** when gathering N runs from a history of N runs.
- `_origins(receipts, events)` indexes `wrote` by `(path, *path.parents)` but
  then loops over all `loose` (unsealed/failed/unsearched) runs for each outcome
  of every ancestor receipt, giving **O(R · O · |loose|)**.

Shared with `@api` on the swarm board (#10) as a documented scaling limit for any
future successor indexing pass.

## Platform Semantics Audit

See [`PLATFORM_SEMANTICS.md`](PLATFORM_SEMANTICS.md) and
[`tests/platform_semantics_probe_test.py`](../../tests/platform_semantics_probe_test.py).
Core lexical modules contain zero `str.casefold`, `unicodedata.normalize`,
`PureWindowsPath`, or `os.path.normcase` calls; the pruning index uses exact
code-point string equality matching `wend.relate` strictly.

## Verification Status

- Differential oracle (`tests/effects_scale_oracle_test.py`):
  - **1,200/1,200** randomized pipelines (incl. `PathUnion`, `Deferred`, `HeadParam`,
    `SubPath`, `..`, `existing=`, `shared=True/False`, `builtin_values=True/False`,
    `via="parent"`, `obligations()`): **100% identical** (run across 4 parallel
    processes: `[0,300)` 162.4 s, `[300,600)` 165.8 s, `[600,900)` 171.9 s,
    `[900,1200)` 167.5 s).
  - **50/50** `thorough=True` randomized pipelines + **5/5** targeted edge-case
    tests: **passed**.
- `tests/platform_semantics_probe_test.py`: **14 passed**.
- Core suites: `tests/effects_test.py` (64), `tests/relate_test.py` (134),
  `tests/effects_graph_test.py` (12), `tests/runs_test.py` (56): **266 passed**.
- `uvx ruff check` and `uvx ruff format --check` on all 4 modified/added Python files:
  **All checks passed**.

## Milestone 2: `taxi` Witness-Path Optimization & `History` Scaling

### Root Cause & Changes (`src/wend/_overlap.py`, `src/wend/_relate.py`)

Milestone 1 showed candidate pruning skipped 92.7% of `_apart` calls on `taxi 144`,
yet 99.5% of runtime remained inside `_relate._overlap` + `_search` on the 1,752
genuinely overlapping `(partition.out, compact.src)` pairs. Profiling identified
four redundant costs, all eliminated without altering `SEMANTICS.md` §15 or losing
valid witnesses:

1. **`_overlap._domain` LRU cache (`_cached_domain`)**: eliminates redundant `_twins()`
   computation for finite-choice parameters (previously 9,600 calls per 200 pairs).
2. **`_overlap._overlap` solved-candidate fast path**: verifies shape-solver
   candidates via `_readings()` before spending 96 `render()` calls on `_samples()`,
   falling through identically to `_samples()` if none verifies (skipping already-checked
   failed solver paths).
3. **`_relate._search` complete-seed fast path**: verifies complete solver witness
   seeds directly before spending ~62 `render()` calls on sample values.
4. **`_relate._direct_nested_example` zero-compile fast path**: for `inside`/`contains`
   queries against a concrete literal relative remainder (under `shared=False`),
   matches simple single-field segments directly and verifies with full `_example()`
   rendering, avoiding `shapes()`, `overlaps()`, and `builtins.compile()` inside
   `_match._build_expr_plan` (which otherwise accounted for 44% of remaining `taxi`
   runtime). Strictly falls through to `_overlap.overlaps()` when unmatched.

### Milestone 2 Before / After Benchmarks (`m2_optimized.json`)

| Workload | N | Ports | Base (`661e899`) ms | M1 (`01711ec`) ms | M2 ms | Total Speedup | M2 MB |
|---|---:|---:|---:|---:|---:|---:|---:|
| `taxi` | 12 | 20 | 18.93 | 19.04 | **1.66** | **11.4×** | 0.06 |
| `taxi` | 72 | 120 | 692.16 | 658.21 | **32.43** | **21.3×** | 0.96 |
| `taxi` | 144 | 240 | 2,707.08 | 2,872.89 | **128.02** | **21.1×** | 3.52 |
| `taxi` | 500 | 834 | 33,979.54 | 31,228.98 | **1,511.08** | **22.5×** | 38.82 |
| `taxi` | 1,000 | 1,667 | skipped | skipped | **5,950.66** | — | 151.28 |
| `disjoint_chain` | 1,000 | 2,197 | 1,249.43 | 125.69 | **111.51** | **11.2×** | 6.09 |
| `wikidata` | 144 | 384 | 496.32 | 37.50 | **37.42** | **13.3×** | 2.76 |
| `wikidata` | 500 | 1,334 | 9,547.41 | 415.85 | **410.63** | **23.3×** | 27.19 |
| `wikidata` | 1,000 | 2,666 | skipped | 1,974.02 | **1,864.42** | — | 103.17 |
| `wikidata_deep` | 144 | 384 | 452.78 | 21.81 | **18.00** | **25.2×** | 1.15 |
| `wikidata_deep` | 500 | 1,334 | 6,179.30 | 110.27 | **108.09** | **57.2×** | 7.47 |
| `wikidata_deep` | 1,000 | 2,666 | skipped | 460.87 | **401.42** | — | 23.67 |
| `symbolic_shared` | 12 | 24 | 527.54 | 488.89 | **473.68** | **1.11×** | 0.48 |
| `symbolic_indep` | 12 | 24 | 11,562.80 | 10,713.09 | **4,314.02** | **2.68×** | 1.15 |

### `History._since` / `History.gather` Prototype (`experiments/scale_audit/history_scale.py`)

Benchmarked read-only against `6a685b01:src/wend/_experimental/successor.py`
(without editing `successor.py`). Adding a snapshot `_ChangerTrie` (literal-prefix
trie with wildcard bucket, pre-normalizing `_norm_leading_double_slash` once per
`(run, port)`) plus interval `bisect_right` on closed events gives identical `Whole`
and `Doubt` results at every tested size:

| N | Base `gather` ms | Opt `gather` ms | Speedup | Base `since[0]` ms | Opt `since[0]` ms |
|---:|---:|---:|---:|---:|---:|
| 20 | 5.47 | 1.32 | 4.2× | 0.11 | **0.01** |
| 60 | 13.91 | 4.90 | 2.8× | 0.32 | **0.01** |
| 120 | 46.42 | 12.91 | 3.6× | 0.62 | **0.01** |
| 250 | 160.66 | 42.58 | 3.8× | 1.35 | **0.02** |
| 500 | 598.87 | 132.45 | 4.5× | 2.82 | **0.02** |

`since[0]` drops from 2.82 ms to 0.02 ms (**141×**, O(1) for disjoint ports).
The remaining ~120 ms in `gather(N=500)` is inside `_origins()`, which can reuse
the same interval/prefix indexing for `loose` writers.

### Milestone 2 Verification

- `tests/relate_test.py` (134), `tests/effects_graph_test.py` (12), `tests/runs_test.py` (56), `tests/platform_semantics_probe_test.py` (14): **216 passed**.
- `tests/effects_test.py` (64), `tests/effects_scale_oracle_test.py` (5 edge cases + 50 `thorough=True` + **1,200/1,200** randomized pipelines across 3 procs in 73.0–78.5 s, ~2.9× faster than M1): **all passed**.
- `uvx ruff check` & `uvx ruff format --check`: **All checks passed**.


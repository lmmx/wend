# 2026-12-26: Pipeline precision, numeric twins, unassigned parents, and platform diagnostics

Labels: **[Definition]**, **[Proven]**, **[Measured]**, **[Fact]**, **[Refuted]**, **[Open]**.

Three surgical fixes to core `wend` (`src/wend/_overlap.py`, `src/wend/effects.py`),
one experimental module (`src/wend/_experimental/pipeline_precision.py`), a 16-fixture
pipeline benchmark (`bench/pipeline_fixtures.py`), and a soundness/mutation test suite
(`tests/pipeline_precision_test.py`) — all preserving 100% of default POSIX
case-sensitive semantics of `wend.relate` and `wend.effects.EffectGraph`.

## 1. Numeric twins completeness (`src/wend/_overlap.py::_numeric_twins`)

- **[Refuted]** `_overlap._numeric_twins` previously emitted `[float(real), complex(real)]`
  and only signed zeros for `real == 0`, causing `relate(P(t"d/{c}.x"), P("d/(1-0j).x"), builtin_values=True)`
  with `choices={1, "a"}` to return a false `"never"` (`complex(1.0, -0.0) == 1` and
  `complex(1.0, -0.0) in {1, "a"}` hold, while `str(complex(1.0, -0.0)) == "(1-0j)"`).
- **[Refuted]** The previous implementation also omitted `complex(-0.0, c.imag)` for
  pure imaginary values (`complex(-0.0, 2.0) == 2j` renders `"(-0+2j)"`), omitted
  `complex(inf, -0.0)` / `complex(-inf, -0.0)`, emitted non-member `complex(nan)` for
  `nan`, threw `OverflowError` on `float(10**400)`, and emitted imprecise `float(10**25 + 1)`
  (`1e+25 != 10**25 + 1`).
- **[Proven]** `_numeric_twins(c)` now enumerates every Python builtin number (`int`,
  `bool`, `float`, `complex`) equal to `c`:
  - `real == 0`: all 8 zero twins (`0`, `False`, `0.0`, `-0.0`, `0j`, `-0j`, `(-0+0j)`, `(-0-0j)`).
  - `real in (inf, -inf)`: `float(real)`, `complex(real, 0.0)`, `complex(real, -0.0)`.
  - finite nonzero `real`: `float(real)`, `complex(f, 0.0)`, `complex(f, -0.0)` only when
    `float(real)` succeeds without `OverflowError` and `f == real`; `int(real)` only when
    `int(real) == real` (plus `True` when `i == 1`).
  - nonzero non-NaN `c.imag` with `c.real == 0`: `complex(0.0, c.imag)`, `complex(-0.0, c.imag)`.
  - `NaN` real or imaginary: `[]` (no value equals `NaN`).
- **[Measured]** `relate(P(t"d/{c}.x"), P("d/(1-0j).x"), builtin_values=True)` with
  `choices={1, "a"}` returns `same="sometimes"` with witness `c=complex(1.0, -0.0)`,
  and `test_numeric_twins_exhaustive_pool_sound_and_complete` checks every pair across
  43 numeric edge cases (`int`, `bool`, `float`, `complex`, signed zeros, `2**53 + 1`,
  `2**53 + 2`, `10**25 + 1`, `10**400`, `inf`, `-inf`, `nan`).

## 2. Segment-language divergence in `_shared_parent` (`src/wend/effects.py`)

- **[Fact]** `2026-12-24-run-constraints.md` §5 reported that `EffectGraph(..., existing=[data], builtin_values=True)`
  left `data/{table}/chunk_{n}.parquet` against `data/manifest.jsonl` `"unknown"` as a
  missing-parent conflict even though `table` had `choices` disjoint from `"manifest.jsonl"`,
  because `_shared_parent` only called `_apart_segments`.
- **[Proven]** When `self.builtin_values=True` and `ra[0]`, `rb[0]` are both `Seg`s,
  each renders exactly one segment. If `_overlap.overlaps(PathExpr(REL, (ra[0],)), PathExpr(REL, (rb[0],)), shared=self.shared, builtin_values=True).verdict == "no"`,
  the two paths must diverge at position `k`, so `parent = PathExpr(a.head, a.parts[:k])`
  is the exact deepest shared directory.
- **[Proven]** Domain divergence MUST stay off when `self.builtin_values=False`: an
  adversarial `str` subclass `Sly("claims")` with `__format__` returning `"manifest"`
  passes `sly in ("claims", "entities")` and renders `data / T(t"{table}.jsonl") / chunk_0.parquet`
  as `data/manifest.jsonl/chunk_0.parquet`, which lies strictly inside `data/manifest.jsonl`
  (`tests/pipeline_precision_test.py::test_custom_format_object_proves_builtin_false_must_stay_unknown`).
- **[Measured]** On `wikidata-pq` (`data/{table}/chunk_{n}.parquet` vs `data/manifest.jsonl`,
  `existing=[data]`): `builtin_values=True` gives `conflicts=[]`, `stages=[['w1', 'w2']]`;
  `builtin_values=False` keeps `conflicts=[<w1.o x w2.o: unknown>]` (`via="path"`).

## 3. Unassigned-port missing-parent conflicts and PR #153 diagnosis (`src/wend/effects.py`)

- **[Proven]** An unassigned port `u` with no verbs and no `Exists` requirement (`unknown = [p for p in self.unassigned if not p.observes]`)
  may create its path and missing parent directories, racing with another step's
  `Creatable`/`Writable` check below a shared missing directory. `EffectGraph.__init__`
  now checks `via="parent"` conflicts between creation-checking `suppliers` and `unknown`
  ports using the same `_parent_conflict` helper and `present` exemption rule (sound
  because any `u` capable of creating the `present` port is already linked by a `via="path"`
  conflict in `effects.py:409-412`).
- **[Measured]** A simulated non-root `Creatable` oracle shows that creating `out/` with
  restrictive permissions (`0o555`) before `a` checks `Creatable` on `out/a.csv` flips
  `a`'s precondition from `True` to `False` (`tests/pipeline_precision_test.py::test_simulated_creatable_parent_race_oracle`).
- **[Proven]** Root cause of the PR `#153` random failure in
  `tests/effects_test.py::test_order_and_stages_hold_for_every_rendered_run`
  ("one step creates `{root}/a` and reads `{root}/a/a/a`, another creates `{root}/b`, and
  they share a stage"): `EffectGraph` (`src/wend/effects.py:426-441`) was already sound —
  because `s0.p1` (`{root}/a/a/a`) requires `Readable` (`_PRESENT`) strictly inside
  `{root}`, `s0` fails while `{root}` is missing and makes nothing. The failure came from
  the pre-`#151` (`68d1be0~1`) test oracle, which checked `parent_shared(px, py)` without
  checking SEMANTICS §15.4's `needs_inside` exemption: on `root` in
  `{'..', '//x', '/a', 'a', 'a/..'}`, the pre-`#151` oracle falsely placed `['s0', 's1']`
  in `apart`, whereas the post-`#151` oracle (`68d1be0`) gives `apart=[]`. Exhaustive checks
  over all `VERBS × {Readable, Listable, "exists"} × VERBS × POOL["root"]` produce `0`
  discrepancies on `master`.

## 4. Dominator-based schedule-aware parent-conflict refiner (`src/wend/_experimental/pipeline_precision.py`)

- **[Definition]** `refine_parent_conflicts(graph, *, schedule=None, certain_only=False)`
  returns a `RefinedGraph` without mutating `graph`. It eliminates a `via="parent"`
  conflict on directory `D` between `X` and `Y` when some step `m`:
  1. unconditionally leaves `D` existing (clean of `..` and `Deferred`, has a port with
     `requires` or `ensures` intersecting `_PRESENT` at or strictly below `D`, and has no
     deleter or unknown-effect port touching `D` or an ancestor);
  2. strictly precedes both `X` and `Y` in every valid topological order of
     `graph._after(certain=certain_only)` (or in the explicit `schedule`);
  3. has no potential destroyer of `D` (including `X`, `Y`, or any step in
     `Between(m, X) | Between(m, Y)`).
- **[Proven]** Assumptions: `REFINER_ASSUMPTIONS = ASSUMPTIONS | {"precondition gating", "total predecessor success", "acyclic ordering"}`.
  Adversarial counterexamples verified in `tests/pipeline_precision_test.py::test_dominator_refiner_adversarial_counterexamples`:
  intervening deleter (`ci_build_reset`), non-dominating maker, `ensures(File)` without
  `Exists`, literal `..` segment, self-deleting maker, concurrent unassigned port touching
  `D`, and `"sometimes"`-only dominance under `certain_only=True` all keep the conflict.

## 5. Platform-aware lexical diagnostics (`src/wend/_experimental/pipeline_precision.py`)

- **[Definition]** Opt-in `platform_audit(graph, platform="case_insensitive" | "windows")`
  reports distinct-step pairs that are `"disjoint"` under POSIX case-sensitive `relate`
  yet collide or nest under case folding (macOS/Windows) or Win32 path rules (case
  folding, trailing dots/spaces, `\` vs `/` separators, and reserved device names
  `CON`/`PRN`/`AUX`/`NUL`/`COM1`–`COM9`/`LPT1`–`LPT9` with or without extensions/trailing
  spaces), plus single-port Windows reserved device hazards. Every collision finding
  carries a verified witness rendered from the original expressions with
  `lexically(a_path, b_path) is None`.
- **[Fact]** Default POSIX `wend.relate` and `wend.effects.EffectGraph` remain unchanged.

## 6. Benchmarks and mutation results

- **[Measured]** `bench/effects_corpus.py`:
  - plain: `total {'always': 30, 'unknown': 6, 'sometimes': 6}` (unchanged; 0 regressions).
  - `--builtin`: `total {'always': 30, 'unknown': 3, 'sometimes': 6}` (unchanged; 3 shard unknowns resolved).
- **[Measured]** `bench/pipeline_fixtures.py` (16 fixtures):
  - `--posix`: `TOTAL: unknowns=37 parent=17->6 eliminated=11 ci_findings=1 win_findings=6`.
  - `--builtin`: `TOTAL: unknowns=27 parent=17->6 eliminated=11 ci_findings=2 win_findings=7`.
  - Default mode (per-fixture `default_builtin`): `TOTAL: unknowns=30 parent=17->6 eliminated=11 ci_findings=2 win_findings=7`.
  - Per-fixture parent-conflict elimination and stage collapse:
    - `nyc_taxi`: `parent 1->0`, `stages 5->4` (0.2 ms refine).
    - `ml_training`: `parent 3->0`, `stages 6->4` (0.2 ms refine).
    - `etl_staging`: `parent 3->0`, `stages 6->4` (0.2 ms refine).
    - `ci_build_clean`: `parent 3->0`, `stages 6->4` (0.2 ms refine).
    - `ci_build_reset`: `parent 1->1`, `stages 4->4` (intervening deleter kept conflict).
    - `symlink_staging`: `parent 1->0`, `stages 5->4` (0.1 ms refine).
    - `shards`: unknowns `3 -> 0` under `--builtin` (audit time `29.4 ms -> 2.6 ms`).
    - `wikidata_pq`: unknowns `8 -> 4` under `--builtin` (graph time `29.8 ms -> 4.2 ms`); remaining 4 are `{root}/hub/{key}/{name}.parquet` against untyped `{release}`.
    - `case_folding_docs`: `2` `case_insensitive` findings and `7` `windows` findings under `--builtin`.
- **[Measured]** Mutation suite (`tests/pipeline_precision_test.py::test_mutation_suite_kills_all_targeted_mutants`):
  13/13 targeted mutants killed (`_numeric_twins`: omit `complex(r, -0.0)`, omit `-0.0`,
  omit `complex(-0.0, c.imag)`, emit imprecise float for huge int; `_shared_parent`:
  run domain divergence with `builtin_values=False`; `EffectGraph`: drop unassigned-port
  parent conflicts; `refine_parent_conflicts`: ignore intervening deleter, accept
  non-dominating maker, ignore `certain_only=True`; `platform_audit`: miss case-folding,
  miss Windows reserved names, miss trailing dot/space stripping, miss backslash separator
  normalization).
- **[Measured]** Verification across the full repository test suite (`uv run --no-sync pytest`):
  - Every non-lease test across all 59 test files passed (including `tests/effects_test.py`
    62/62, `tests/relate_test.py` 47/47, `tests/runs_test.py` 48/48,
    `tests/runs_wikidata_pq_test.py` 4/4, `tests/overlap_test.py` 29/29,
    `tests/lang_oracle_test.py` 17/17, `tests/oracle_test.py` 41/41,
    `tests/choices_semantics_test.py` 35/35, `tests/match_exhaustive_test.py` 87/87,
    `tests/types_read_back_test.py` 87/87, and `tests/pipeline_precision_test.py` 15/15).
  - The 31 failures (`tests/consistency_test.py`: 2, `tests/leases_test.py`: 28,
    `tests/synthesis_test.py::test_the_pipeline_under_interference[pair_updated_mid_entry_leased]`: 1)
    are all environmental: `/tmp` in this VM is overlayfs (`0x794c7630`), which
    `wend._experimental.fresh.Leases` explicitly refuses with `Unleasable` (`[Errno 22]`).
  - `uv run --no-sync ruff check` passes cleanly on all 5 Python files.
- **[Open]** `wikidata_pq`'s 4 remaining parent conflicts in `bench/pipeline_fixtures.py`
  exist because `release` is an untyped `Param("release", type=str)` and `R` is not in
  `existing`, so `{root}/{release}/data/...` is not proven disjoint from `{root}/hub/...`.
- **[Open]** `tests/effects_test.py::test_order_and_stages_hold_for_every_rendered_run`'s
  oracle still checks only `x.supplies and y.supplies` (not unassigned `unknown` ports);
  extending the oracle would exercise Fix 3 under Hypothesis fuzzing too.

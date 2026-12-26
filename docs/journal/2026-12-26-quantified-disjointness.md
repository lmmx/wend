# 2026-12-26: Two-sorted quantified disjointness over path families

Prototype branch: `research/quantified-disjointness` (from `master` `5b2582ddf46215bdb095334506bc4104f20990ab`, CPython 3.14.10).
Owned files (no core edits):

- `src/wend/_experimental/quant_disjoint.py`
- `tests/quant_disjoint_test.py`
- `bench/quant_disjoint_bench.py`
- `docs/journal/2026-12-26-quantified-disjointness.md`

Labels: **[Definition]**, **[Fact]**, **[Proven]**, **[Measured]**, **[Refuted]**, **[Open]**, **[Proposal]**.

## 1. Formal Mechanism & PR #165 Fix

- **[Definition]** Judgments have the two-sorted first-order form
  `Γ; A ⊢ ∀Shared. ∀K₁,K₂. Φ(Shared, K₁, K₂) ∧ H ⇒ ∀O₁,O₂. Rel(P₁, P₂) : Answer`,
  where sort 1 is Python `Value` and sort 2 is format-indexed `Text` / canonical POSIX `Path` (`RenderSite(role, conversion, static_spec)`).
- **[Definition]** Strict 4-answer discipline (matching PR #165 §1), enforced by `Verdict.__post_init__`:
  - `proved`: proved with empty `assumptions` (pure structural / anchor / literal mismatch valid even for arbitrary custom `__format__`).
  - `conditional`: proved only under the explicitly named `assumptions` (`builtin_values`, `assume:<label>`, etc.).
  - `witnessed`: concrete pair of runs rendered via `wend` and verified against `lexically` and every constraint in `Φ ∧ H`.
  - `unknown`: neither proved nor witnessed (must be treated as a possible link).
- **[Definition]** Strictly separates five equivalence predicates (fixing PR #165's refutation of `research/run-collision-relations`):
  1. `IdentEq(n)` (top-level `Same`: same exact type, value, and `repr`),
  2. `ValEq(n)` (Python `ea[n] == eb[n]`, where `1 == 1.0 == True`, `0.0 == -0.0`, `complex(1, 0.0) == complex(1, -0.0)`),
  3. `TextEq(n, site)` (`render(ea[n], site) == render(eb[n], site)`),
  4. `CanonEq(n)` (`PurePosixPath(os.fspath(ea[n])) == PurePosixPath(os.fspath(eb[n]))`),
  5. `NotDiffer(n)` / `NotDifferCanon(n)` (negated `Differ` / `DifferCanonical`).
- **[Definition]** `Functional(src, dst)` constructs `Implies(ValEq(*src), ValEq(*dst))`, and `Same` inside `Implies` is interpreted conservatively as `ValEq` (matching `run_relations._atomic_holds`'s `ea[n] == eb[n]`).
- **[Proven]** **Value-to-text congruence gate** (`check_value_to_text_congruence`): `ValEq(n)` transfers `TextEq(n, site)` **only** when `(param, site)` is proved value-to-text congruent:
  - `type=bool` (final class, `True != False`) for valid non-locale specs;
  - `type=int` under `conv is None` and standard integer specs (`b/d/o/x/X`, no `n`/`c`/precision/`z`), where `format(1, spec) == format(True, spec)`;
  - `type=str` (and `str`/`StrEnum` choices without numeric twins) under `segment` role or `conv in (None, "s"), spec == ""`;
  - plain `Enum` choices (not subclassing `int`/`float`/`complex`/`str`) under empty spec.
  - Untyped `Param`, `type=int` with empty spec (`1` vs `True`), `type=float` (`0.0` vs `-0.0`), `type=complex` (`1+0j` vs `1-0j`), `!r`/`!a`, non-empty specs on `str`/`StrEnum`, locale `n`, and dynamic specs are **never** congruent.
- **[Proven]** **Minimal assumption provenance**: `_Closure` stores each derived fact with its assumption provenance `frozenset[str]`, and `_solve_pair_how` attempts a proof *without* external `Assume(...)` clauses first. Structurally disjoint pairs remain `proved` with empty assumptions even when unused `Assume` hypotheses are in scope; `claims_refs/` reports `assume:chunk_implies_first` only when that hypothesis actually settles the clause.
- **[Fact]** Stacked name operations (`with_suffix`, `with_stem`, `with_name`, `parent`) delegate automaton reasoning to master's PR #163/#164-fixed `wend._relate.relate` and `_tagged_cases`, inheriting the dropped-count fix (#164).

## 2. Previously Unrepresentable Real Pipelines

1. **NYC Taxi (`partition` / `compact` / `purge` over unbounded arbitrary months)**:
   - `analyze_family_self(partition)` proves zero cross-run collisions across arbitrary months (`replace` ownership `safe`); `partition_naive` (`part-0.parquet`) is `refused` (`witnessed`).
   - `cross_stage_fanin(partition, compact)` derives in **O(1)** (93 symbolic queries, independent of N) that `Differ("service")` completely decouples `partition` and `compact`, while `Same("service")` witnesses a cross-month collision via spilled pickup months.
   - `purge` vs `compact` is disjoint; `purge` vs `partition` reports the `raw` hazard.
2. **Wikidata (`bench/wikidata_pq_steps.py`: `WRITE` / `COLLECT` / `KEEP`)**:
   - `check_open_temps(WRITE)` clears all 16 passing/open `.tmp` and `.rowgroups` ports (0 cross-run collisions, 0 sibling conflicts).
   - `check_replace_ownership`: 6 `routed/` outputs `safe`, `KEEP.out` `safe`, and `main_refs` / `scholar_refs` explicitly `refused` (`witnessed`).
   - `analyze_family_self(WRITE)`: without external hypotheses, reports only `main_refs` and `scholar_refs` (`witnessed`). With `Assume("chunk_implies_first", Implies(Differ("chunk"), Differ("first")))`, reports 0 collisions, with `assume:chunk_implies_first` explicitly attached to `claims_refs` verdicts.
   - `analyze_family_self(COLLECT)`: reports 9 collisions without `Differ(number)` and strictly the 3 manifest/log collisions (`main_manifest`, `scholar_manifest`, `log`) with `Differ("main_number"), Differ("scholar_number")`.
   - `cross_stage_fanin(WRITE, COLLECT)`: `Differ("chunk")` decouples all interacting pairs; `Same("chunk")` witnesses collision.

## 3. Decidability & Impossibility Boundaries

- **[Proven]** **Non-builtin `__format__` (Rice / arbitrary execution)**: a custom `int` subclass returning `"42"` for distinct values (`_WeirdInt(1) != _WeirdInt(2)`) breaks conditional `builtin_values` verdicts (`r/42.txt`), while purely structural `proved` verdicts (`alpha/{x}` vs `beta/{y}`) remain valid even for `_EvilFormat`.
- **[Fact]** **Uninterpreted relational constraints & word equations**: arbitrary `Implies`/`Assume` theories and multi-variable quadratic word equations (PCP reduction) are undecidable in general; the solver uses bounded witness search and returns `unknown` when neither proved nor witnessed, never promoting search exhaustion to `proved`.

## 4. Failed Routes / Counterexamples

- **[Refuted]** **PR #165 `Functional`/`Implies` bug** (`_unsafe_val_eq_cancels_text=True`): `{root}/{day:d}/{n}{k}` under `Same("root"), Differ("k"), Functional("day", "n")` was falsely answered `"never"` because `ValEq("n")` cancelled `{n}` directly. Fixed: returns `witnessed` (`n=1, k=".0x"` vs `n=1.0, k="x"` rendering `r/1/1.0x`) for all three spellings (`Functional`, `Implies(Same, Same)`, `Implies(ValEq, ValEq)`).
- **[Refuted]** **Single-sided vs two-sided twin alignment**: `{root}/{day:d}/{n_int}{k}` (`type=int`, empty spec) cannot align `'1'` vs `'True'` at index 0 (`unknown`), and `{root}/{day:d}/{x_float}{k}` cannot align `'0'` vs `'-'` at index 0 (`unknown`); left-neighbor `{p}{x_float}` (`x-0.0`) and two-sided `{p}{n_int}{k}` (`xTrue1x`), `{p}{x_cplx}{k}` (`x(1-0j)(1+0j)x`) all synthesize verified `witnessed` collisions.
- **[Refuted]** **Empty-spec `int` in `_field_language`**: `dec == ("int", 10)` with `static_spec == ""` initially fell through to `_ANY`, causing `wq.REFS` (`{rows}-{first_kind}{first}-{last_kind}{last}.parquet`) to stay `unknown` under `Assume("chunk_implies_first", ...)`. Fixed to return `L.union(_INT, _BOOLS)`.
- **[Refuted]** **Asymmetric `_effect_kind` hazard check**: `purge` (`delete`) vs `partition` (`read`) initially missed `(v1 & delete) and (v2 & read)`. Fixed symmetrically.
- **[Refuted]** **Untagged `_tagged_cases` tuple unpacking & witness seeding**: `_tagged_cases` returns `(tag, PathExpr)` tuples (not dataclass objects); untyped integer-formatted `{day:d}` params needed `int` seeding (`1`) in witness synthesis; dot-stem pairs `("....csv", "...")` sat past the first 64 generic permutations of `_STRS` and needed explicit candidate checks.

## 5. Verification & Measured Results

All commands run inside `/home/antigravity/lmmx/wend-wt-quant-disjoint` on CPython 3.14.10:

- **[Measured]** `ruff check src/wend/_experimental/quant_disjoint.py tests/quant_disjoint_test.py bench/quant_disjoint_bench.py` → `All checks passed!`
- **[Measured]** `uv run --no-sync pytest tests/quant_disjoint_test.py -q` → **`18 passed in 17.62s`**:
  - Independent small-domain mixed-type oracle (zero calls to solver internals; covering `1`/`1.0`/`True`/`0.0`/`-0.0`/`complex(1, ±0.0)`/`IntEnum`/`StrEnum`/plain `Enum`/`SubPath` delimiters): **0** false `never` verdicts, **0** unverified witnesses.
  - Deterministic mutation suite (`test_deterministic_mutation_suite_100pct`): **14/14 mutants killed (100%)** (`val_eq_cancels_text`, `int_empty_spec_congruent`, `float_congruent`, `complex_congruent`, `str_nonempty_spec_congruent`, `conv_r_congruent`, `subpath_canon_as_raw_differ`, `drop_assume_provenance`, `drop_builtin_provenance`, `skip_witness_verification`, `same_in_implies_as_ident`, `ignore_replace_sibling_check`, `drop_differ_check_in_witness`, `drop_dot_stem_case`).
- **[Measured]** `uv run --no-sync python bench/quant_disjoint_bench.py`:

### NYC Taxi: `EffectGraph` O(N²) vs `quant_disjoint` O(1)

| Runs N | `EffectGraph` | `quant_disjoint` | Speedup | Symbolic queries |
|---:|---:|---:|---:|---:|
| 36 | 287.2 ms | 473.54 ms | 0.6× | 93 |
| 72 | 1249.6 ms | 473.54 ms | 2.6× | 93 |
| 144 | 4483.7 ms | 473.54 ms | 9.5× | 93 |
| 1000 | ~216.2 s *(O(N²) extrapolated from N=144)* | 473.54 ms *(measured O(1))* | ~457× *(proj.)* | 93 |

### Wikidata (`WRITE` / `COLLECT` / `KEEP`)

- Open temps (16 ports): `1056.9 ms` (0 collisions, 0 sibling conflicts)
- `replace` ownership (6 safe, 2 refused, `KEEP=safe`): `1280.2 ms`
- `WRITE` self (unconditional): `2` collisions (`main_refs`, `scholar_refs`), `900` queries
- `WRITE` self (with `Assume`): `0` collisions, `900` queries
- `COLLECT` self (no `Differ(number)`): `9` collisions, `1488` queries
- `COLLECT` self (`Differ(main_number), Differ(scholar_number)`): `3` collisions, `1488` queries
- `WRITE -> COLLECT` fan-in: `decouples=('chunk',)`, `6696` queries
- Total symbolic time: `13291.4 ms`

### PR #165 Value-vs-Text Suite

`untyped_n_empty`: `witnessed`; `int_n_d`: `conditional`; `int_n_empty_1s`: `unknown`; `int_n_empty_2s`: `witnessed`; `bool_n_empty`: `conditional`; `float_x_left`: `witnessed`; `complex_x_2s`: `witnessed`; `struct_literal`: `proved`.
Counts: `{'witnessed': 4, 'conditional': 2, 'unknown': 1, 'proved': 1}`, total `127.4 ms`.

## 6. Open Questions

- **[Open]** Caching `wend.relate` and `_Keys` queries per `(expr_a, expr_b, shared)` would cut the `WRITE -> COLLECT` fan-in time (currently ~13 s for 6,696 uncached queries across all port pairs) by an order of magnitude.
- **[Open]** `StrEnum` formatting under non-empty specs (e.g. `.3`) varies across CPython 3.14 patch releases; congruence stays conservatively `False` for non-empty specs on `str` until exact-type narrowing (`exact_builtin_type`) is opted into.
- **[Open]** Chained multi-level deferred name operations (`e.with_suffix(".tmp").with_suffix(".parquet")`) still fall back to `_relate`'s view rather than recursive case expansion.

## 7. Reviewable Implementation Proposal

- **[Proposal]** Any future PR should adopt **only** the minimal sound core of this prototype:
  1. Separate `ValEq` (`==`) from `IdentEq` (top-level `Same`) and gate `ValEq ⇒ TextEq(site)` exclusively through `check_value_to_text_congruence` — keeping `Functional(src, dst)` defined as `Implies(ValEq(*src), ValEq(*dst))`.
  2. Enforce `Verdict`'s 4-answer invariant (`proved` ⇒ empty `assumptions`, `conditional` ⇒ non-empty `assumptions`, `witnessed` ⇒ verified `wend` rendering).
  3. Add explicit `Assume(label, formula)` for external data invariants (e.g. `wikidata-pq` `claims_refs/`), propagating provenance only when used.
  4. Expose O(1) `cross_stage_fanin` and `check_replace_ownership` over `StepFamily` as an alternative to `EffectGraph` when N > ~55 runs.

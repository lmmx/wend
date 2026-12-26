# 2026-12-26: Cross-format decoders, prefix-aligned SubPaths, deferred ops, and relational constraints for multi-run collisions

Follows [Runs of one step](2026-12-24-runs.md) and [Constraints between two runs](2026-12-24-run-constraints.md). `src/wend/_experimental/run_relations.py` prototypes five extensions to `wend._runs.relate_runs` without editing `src/wend/_runs.py` or any core module.

Labels: **[Definition]**, **[Fact]**, **[Proven]**, **[Measured]**, **[Refuted]**, **[Open]**.

## 1. Format-spec injectivity classification and cross-format decoder equivalence

- **[Definition]** A decoder equivalence key (`DecoderKey`, `src/wend/_experimental/run_relations.py:478-638`) groups fields by their decoding function rather than syntactic `(conversion, static_spec)` equality.
- **[Proven]** **Cross-Format Base Equivalence Theorem:** For every standard integer format spec `S` with base `B ∈ {2, 8, 10, 16}`, `fill ∈ {' ', '0'}` (with `align == '='` when `fill == '0'`, or `width is None`), `sign ∈ {None, '+', '-', ' '}`, `grouping ∈ {None, ',', '_'}`, and `alt ∈ {False, True}`, the canonical base-`B` decoder `D_B` (strip `' '`, `','`, `'_'`, leading `'+'`, optional base prefix `0x`/`0X`/`0o`/`0O`/`0b`/`0B` after optional `'-'`, then parse `int(s, B)`) satisfies `D_B(format(n, S)) == n` for every `int` and `bool` `n`. Any two fields sharing `("int", B)` settle `n` to the same exact value on every shared rendered text — covering `{n:04d}` vs `{n:d}`, `{n:x}` vs `{n:04x}` vs `{n:04X}` vs `{n:#06x}`, `{n:o}` vs `{n:04o}` vs `{n:#o}`, `{n:b}` vs `{n:08b}`, `{n:04d}` vs `{n:>6d}`/`{n:<6d}`/`{n:^6d}`, `{n:,d}` vs `{n:_d}`, `{n:+d}` vs `{n: d}`, and `{n:04d}` (`type=int`) vs `{n}` (`type=int`).
- **[Proven]** Cancelling two fields inside `_Keys.rest` (`src/wend/_experimental/run_relations.py:1024-1049`) requires identical rendered text (`conversion` and `static_spec`), not merely equal decoded integer value — `{n:04d}` and `{n:d}` render `"0001"` vs `"1"`. Non-injective settled shapes (such as `{a:.2}` or `{n:0<3d}` settled on another segment) still cancel by identical text, fixing two cases (`{root}/k{a:.2}{a}/k{a:.2}` and `{root}/k./k{n:03d}{n:0<3d}_/k{n:0<3d}`) where an earlier draft returned `"unknown"` against master's `"never"`.
- **[Proven]** Untyped `{n}` (empty spec) is excluded from `("int", 10)` because `n="0010"` and `n=10` collide on `"0010"` under `{n}` vs `{n:04d}` with `differ("0010", 10) == True`.
- **[Proven]** In `bool`-under-`type=int` edge cases, `ea[n] = 1, eb[n] = True` satisfy `ea[n] == eb[n]` while rendering `"1"` vs `"True"` under plain `{n}`. `_prove_never_pair` (`src/wend/_experimental/run_relations.py:1289-1326`) passes only `closure.shared` (never inferred `exact_eq`) to core `relate(...)` so `P(r)/T(t"{n:04d}")/T(t"{n}-{k}")` vs `P(r)/T(t"{n:04d}")/T(t"1-{n}")` (`n=1, k="True"` vs `n=True`) stays `"sometimes"`.
- **[Refuted]** Format specs outside the injective classes produce verified colliding witnesses in Python 3.14.10 (`tests/run_relations_test.py`):
  - `{n:0<4d}`: `1` and `10` both render `"r/1000"`.
  - `{n:0^4d}`: `1` and `10` both render `"r/0100"`.
  - `{n:->4d}`: `1` and `-1` both render `"r/---1"`.
  - `{s:<5}`: `"a"` and `"a "` both render `"r/a    "`.
  - `{s:>5}`: `"a"` and `" a"` both render `"r/    a"`.
  - `{s:.3}`: `"aaaa"` and `"aaab"` both render `"r/aaa"`.
  - `{x:.1f}`: `0.46` and `0.54` both render `"r/0.5"`.
  - `{n:d}` vs `{n:x}`: `10` and `16` both render `"r/10"`.
  - `{n:d}` vs `{n:o}`: `10` and `12` both render `"r/10"`.
  - `{n:d}` vs `{n:b}`: `10` and `2` both render `"r/10"`.
  - `{n:x}` vs `{n:o}`: `16` and `8` both render `"r/10"`.
- **[Fact]** Core `wend._overlap._numeric_twins` (`src/wend/_overlap.py:437-452`) appends only `complex(real)` (positive imaginary zero), returns `[]` whenever `c.imag` is non-zero, and omits `complex(real, -0.0)` and `complex(-0.0, imag)`. As a result, core `relate(P(r)/T(t"{c}"), P(r)/"(1-0j)", builtin_values=True)` with `c = Param("c", type=complex, choices={complex(1, 0.0), complex(2, 0.0)})` returns `"never"`, even though `c=complex(1, -0.0)` renders `"r/(1-0j)"` with a `WendWarning`. `run_relations._has_complex_twin_risk` (`src/wend/_experimental/run_relations.py:1289-1299`) disables core `builtin_values=True` for affected numeric `choices` parameters, and `_words` excludes numeric-twin-risk choices (`float`, `complex`, untyped `int`), returning `"sometimes"` with a verified witness.
- **[Fact]** Mixed numeric choices also collide under padding: `choices={complex(1, 0.0), " 1"}` under `{c:>6}` renders `"r/     1"` for both `c=1` (accepted via `1 == complex(1, 0.0)`) and `c=" 1"`, with `differ(1, " 1") == True`.

## 2. Prefix-aligned `inside`/`contains` across `SubPath`s and `DifferCanonical`

- **[Proven]** `_prefix_aligned` (`src/wend/_experimental/run_relations.py:849-873`) aligns leading `Seg`s after a head with equal canonical POSIX path (and across identical `Splice`s whose name lies in `closure.not_differ_canon`), stopping at the first non-shared `Splice`. Because `inside` and `contains` require the shorter path's canonical segments to be a prefix of the longer path's, settling a `Differ` key on those leading segments proves `same=inside=contains="never"` — e.g. `{root}/{year:04d}/{rel...}/out.parquet` vs `{root}/{year:04d}` and `{root}/{year:04d}/{rel1...}` vs `{root}/{year:04d}/{rel2...}` under `Same("root"), Differ("year")`. Suffix pairs after a `Splice` are never used for `inside`/`contains`.
- **[Refuted]** `SubPath("rel")` and `HeadParam("root")` are not injective under raw `Differ`: `""` vs `"."`, `"a/b"` vs `"a//b"`, and `"a/./b"` vs `"a/b"` all render identical canonical POSIX paths while `differ(v, w)` is `True`.
- **[Definition]** `DifferCanonical(*names)` and `differ_canonical(v, w)` (`src/wend/_experimental/run_relations.py:88-126`) compare `str(PurePosixPath(os.fspath(v))) != str(PurePosixPath(os.fspath(w)))` for `str`/`PathLike` values and fall back to `differ` otherwise, leaving raw `Differ` semantics unchanged.
- **[Proven]** A single matching `Splice` with identical fixed segment counts before and after it (`_single_splice_key`, `src/wend/_experimental/run_relations.py:919-941`) and a matching `HeadParam` with identical trailing `Seg` count (`_head_param_key`, `src/wend/_experimental/run_relations.py:944-960`) recover the canonical POSIX path (`not_differ_canon`), settling `DifferCanonical` to `same="never"`. Raw `Differ` is settled only when `choices` consists solely of `str`/`StrEnum` values with distinct canonical POSIX path texts.

## 3. Deferred operations (`with_name`, `with_suffix`, `with_stem`, `parent`)

- **[Proven]** `_expand_cases` (`src/wend/_experimental/run_relations.py:1219-1286`) expands deferred `with_suffix`, `with_stem`, `with_name`, and `parent` into cases. A `"never"` verdict holds only when every compatible pair of cases proves `"never"` (pairs across different `longer`/`shorter` tags of a split `SubPath` base are skipped only when the base's parameters lie in `closure.shared`).
- **[Proven]** On the dot-stem `whole` branch of `with_suffix`/`with_stem`, every preceding field in `before` is intersected with `.*` (`_DOTS = L.star(L.word([L.DOT]))`), because `PurePosixPath` treats a segment as suffixless iff every character before the last dot in the literal tail is a dot.
- **[Refuted]** `(P(r) / T(t"{day}.csv")).with_suffix(".parquet")` with `day: str` is `"sometimes"` under `Same("r"), Differ("day")`: `day="....csv"` and `day="..."` both render `"r/....csv.parquet"` with `differ("....csv", "...") == True`. Likewise `(P(r) / T(t"{a}.csv")).with_stem(day)` is `"sometimes"` (`a=".", day="out.csv"` vs `a="x", day="out"` both render `"r/out.csv"`).

## 4. Automaton-guided witnesses for `inside`/`contains` and relational constraints

- **[Definition]** `_witness` (`src/wend/_experimental/run_relations.py:1635-1827`) extends automaton-guided witness extraction to `inside` and `contains` (closing the `if how != "same": return None` omission at `src/wend/_runs.py:547`) and adds targeted collision synthesis for non-injective specs, cross-base ints, dot-stem `with_suffix`/`with_stem`, `SubPath`/`HeadParam` canonical collisions, and numeric twins. Every returned witness is rendered by `wend` and checked against `lexically` and all constraints.
- **[Definition]** `Implies(premise, conclusion)` holds of `(ea, eb)` iff `(not premise(ea, eb)) or conclusion(ea, eb)`. `Functional(src, dst)` constructs `Implies(Same(*src), Same(*dst))`.
- **[Proven]** `_Closure` (`src/wend/_experimental/run_relations.py:217-425`) separates `exact_eq` (`ea[n] == eb[n]`), `not_differ` (`not differ(ea[n], eb[n])`), and `not_differ_canon` (`not differ_canonical(ea[n], eb[n])`) during fixed-point modus ponens and modus tollens propagation. Under `Functional("day", "today")`, typed `day: int` or `day: str` settles `exact_eq`, proving `same="never"` under `Differ("today")`; untyped `day` settles only `not_differ`, so `Functional("day", "today")` stays `"unknown"` (since `day=1` and `day="1"` satisfy `Functional`). On `bench/wikidata_pq_steps.py`'s `REFS["main"]`, `Implies(Differ("chunk"), Differ("first"))` settles the collision to `disjoint`.

## 5. Verification and benchmark measurements

- **[Measured]** `bench/run_relations_bench.py` on 700 deterministic hard expression pairs (seed 0, comparing `wend._runs.relate_runs` vs `wend._experimental.run_relations.relate_runs`):
  - Wall-clock: master `11.406s`, `run_relations` `23.508s` (`2.06x`).
  - `[same]`: master `never=271, sometimes=168, unknown=253, always=8`; `run_relations` `never=306, sometimes=279, unknown=107, always=8`. Transitions: `unknown->never=35`, `unknown->sometimes=111`, `sometimes->never=0`, `never->nonnever=0` (`57.7%` reduction in `unknown`).
  - `[inside]`: `unknown->never=1`, `unknown->sometimes=0`, `sometimes->never=0`, `never->nonnever=0` (`never=418, sometimes=169, unknown=102, always=11`).
  - `[contains]`: `unknown->never=0`, `unknown->sometimes=0`, `sometimes->never=0`, `never->nonnever=0` (`never=419, sometimes=171, unknown=100, always=10`).
  - Unverified witnesses: `0`.
- **[Measured]** Targeted deferred/cross-format/SubPath suite (25 cases): all 8 same-base cross-format pairs moved `unknown->never`; `d vs x` moved `unknown->sometimes`; `prefix SubPath vs seg` and `prefix two SubPaths` moved `inside`/`contains` from `unknown->never`; `with_suffix str (dot-stem)`, `with_stem str`, `s:<5`, `s:>5`, and `x:.1f` moved `unknown->sometimes`; `parent SubPath vs sibling` moved `same`/`inside` from `unknown->never`.
- **[Measured]** Pipeline suite (10 cases across `bench/wikidata_pq_steps.py` and NYC taxi): `wq WRITE pad vs plain` moved `unknown->never`; `wq REFS Implies(chunk->first)` proved `disjoint`; `taxi split pad vs d` moved `unknown->never`; `taxi subpath vs merge dir` moved `inside` from `unknown->never`.
- **[Measured]** Pooled-run Hypothesis oracle (`tests/run_relations_test.py::test_pooled_run_soundness_oracle`, `max_examples=1000`, `derandomize=True`, `database=None`): 0 contradicted `"never"`s and 0 unverified witnesses across random expressions with repeated names, lossy formats, cross-format specs, `SubPath`s, deferred ops, and `Same`/`Differ`/`DifferCanonical`/`Implies` constraints.
- **[Measured]** Deterministic mutation suite (`tests/run_relations_test.py::test_deterministic_mutation_suite`): 12/12 soundness mutants killed (`subpath_injective_raw_differ`, `decimal_eq_hex`, `drop_dot_stem_case`, `zero_left_pad_injective`, `str_left_pad_injective`, `str_right_pad_injective`, `str_precision_injective`, `drop_differ_check_witness`, `drop_implies_check_witness`, `unsafe_inside_after_subpath`, `ignore_complex_twin`, `drop_differ_canon_check_witness`).

## 6. Open

- **[Open]** Core `wend._overlap._numeric_twins` (`src/wend/_overlap.py:437-452`) omits signed-zero complex twins (`complex(r, -0.0)`, `complex(-0.0, im)`); fixing it in core removes the need for `_has_complex_twin_risk` in `run_relations.py`.
- **[Open]** `StrEnum` under non-empty string specs (e.g. `format(Tag.ALPHA, ".3")`) skips truncation in Python 3.14; `_words` currently admits `StrEnum` choices only under the empty spec.
- **[Open]** Chained deferred name operations (`e.with_suffix(".tmp").with_suffix(".parquet")`) fall back to `_independent_view` rather than multi-level case expansion.
- **[Open]** `Functional(src, dst)` on untyped parameters remains `"unknown"` when `src` is read only as `not_differ` (`1` vs `"1"`), and no automatic witness generator currently synthesizes `(1, "1")` cross-type counterexamples for untyped `Functional`.

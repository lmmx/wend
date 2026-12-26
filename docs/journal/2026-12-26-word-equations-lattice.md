# 2026-12-26: Exact Z-lattice (HNF) obstructions and symbolic word-equation solving

`relate(..., thorough=True)` (#135, #136) checks rational positive-cone count
obstructions via Bellman-Ford over `{-1, 0, 1}^m` for `m <= 4`, and leaves modular/parity
obstructions (e.g. `b/{s...}/{s...}/x.txt` vs `b/{s...}/{s...}`), arbitrary-dimension
affine obstructions, conjugacy equations (`X · u = v · X`), and quadratic cross-position
word equations undecided. PR #160 (bounded-lag synchronized reading) leaves 87 unknowns
on #119's shared panel and identifies Lyndon-Schutzenberger conjugacy and Nielsen
quadratic rewriting as the missing algebraic tools.

This entry documents `src/wend/_experimental/word_eq.py`, which combines:
1. an exact big-int **Hermite Normal Form (HNF)** $\mathbb{Z}$-lattice obstruction
   over `wend._languages` intersection NFAs (complementing directed positive-cone checks),
   and
2. a sound **symbolic word-equation solver** over both the segment monoid and the
   character monoid (`solve_relation`).

Labels: **[Definition]**, **[Proven]**, **[Measured]**, **[Fact]**, **[Refuted]**, **[Open]**.

## 1. Exact $\mathbb{Z}$-lattice (Hermite Normal Form) obstruction

**[Definition]** Let $n = (V, E, q_0, F)$ be a trimmed intersection NFA built by
`L.compact(both)` from `wend._languages`, and let $v: E \to \mathbb{Z}^m$ assign to each
edge its count-difference vector across dimensions from `L._count_dims(sides, tied)`
plus optional anchor-equality dimensions (`anchor_R`, `anchor_S`, `anchor_D`) for
repeated `HeadParam` uses. All soundness guards of `wend._languages` are preserved:
- `FINITE` (`bool`) shapes are excluded from count dimensions;
- `"chars"` and `"seps"` are kept strictly separate;
- `"seps"` is compared only when every use in the group has the same kind and that kind
  is `"head"` or `"splice"`;
- hidden/dropped characters emitted by `with_suffix`, `with_stem`, `parent`, and
  `relative_to` are included via `L._emitted`.

Choose a BFS spanning tree $T$ of $n$ rooted at $q_0$ (all states in a trimmed NFA are
reachable from $q_0$). Assign exact integer potentials $\phi: V \to \mathbb{Z}^m$ by
$\phi(q_0) = \mathbf{0}$ and $\phi(w) = \phi(u) + v(e)$ for every tree edge $e=(u,w)\in T$.
For every edge $e = (u \to w) \in E$, define its fundamental-cycle vector:
$$c(e) = \phi(u) + v(e) - \phi(w) \in \mathbb{Z}^m.$$
Let $L_{\mathbb{Z}} = \operatorname{span}_{\mathbb{Z}}\{c(e) : e \in E\} \subseteq \mathbb{Z}^m$,
maintained in upper-triangular row-style Hermite Normal Form (`_IncrementalHNF`) using
iterative extended-GCD unimodular row operations (`det = s·u + t·v = 1`).

**[Proven]** *(Spanning-tree lattice soundness)* Every accepting walk
$\pi = (e_1, \dots, e_k)$ from $q_0 = u_0$ to $f = u_k \in F$ satisfies
$$\sum_{i=1}^{k} v(e_i) = \sum_{i=1}^{k} \big(c(e_i) + \phi(u_i) - \phi(u_{i-1})\big)
= \phi(f) + \sum_{i=1}^{k} c(e_i) \in \phi(f) + L_{\mathbb{Z}}.$$
Since $L_{\mathbb{Z}}$ is an additive subgroup of $\mathbb{Z}^m$, $\mathbf{0} \in \phi(f) + L_{\mathbb{Z}}$
if and only if $\phi(f) \in L_{\mathbb{Z}}$. Therefore, if $\phi(f) \notin L_{\mathbb{Z}}$
for every $f \in F$, no accepting walk has zero count difference, proving `"never"`.

**[Fact]** Taking the $\mathbb{Z}$-span relaxes edge multiplicities from $\mathbb{N}$ to
$\mathbb{Z}$ and ignores walk connectivity, so it is always a sound over-approximation.
Conversely, HNF cannot catch directed obstructions where $L_{\mathbb{Z}} = \mathbb{Z}^m$
(e.g. a 2-state NFA with offset $+1$ and self-loop $+1$, where every walk has weight
$\ge 1$ yet $1 \in \mathbb{Z}$). Combining `_hnf_obstructs` with
`_directed_count_obstructs` (Bellman-Ford positive-cone check) strictly dominates
either alone.

**[Fact]** On `b/{s...}/{s...}/x.txt` vs `b/{s...}/{s...}` (`shared=False`, #153 §7),
`L._counted_never` returns `False`, while `_hnf_obstructs` returns `True` (`"lattice_hnf"`):
every cycle vector satisfies $v_0 + v_1 \equiv 0 \pmod 2$, while every final potential
$\phi(f)$ satisfies $\phi_0(f) + \phi_1(f) \equiv 1 \pmod 2$. The same mechanism proves
arbitrary $\bmod k$ parity obstructions and arbitrary-dimension ($m > 4$) affine
obstructions in polynomial time, aborting safely to `None` (`"unknown"`) if entry bit
length exceeds 256 bits or the step limit is hit.

## 2. Symbolic word-equation solver

**[Definition]** `solve_relation(a, b, *, shared=True, builtin_values=False, use_languages=True, budget_steps=10_000, language_budget=500_000)`
evaluates relations in three stages:
1. **Base rules** (`_base_rules_pair`): anchor disjointness, depth bounds
   (`_depths_never`), and shared prefix cancellation honoring `_conflicting_defaults`
   and `_relate._view`.
2. **Symbolic word equations** (`_solve_word_eq_pair`): lowers concrete-anchor and
   `HeadParam` expressions into coupled segment-monoid (`LitSeg`, `CharSeg`, `SegVar`,
   `SpliceVar`) and character-monoid (`str`, `Var`) equations, splitting conflicting
   defaults into up to $2^3 = 8$ cases (returning `"unknown"` beyond 3 conflicts).
   Variable identity is keyed by `(group, name, shape, "splice" | "str")`:
   - with `builtin_values=False`, `role="segment"` (`("fspath",)`) and `role="text"`
     (`("format", conversion, spec)`) remain strictly separate;
   - with `builtin_values=True`, plain fields share `("plain",)` across both roles;
   - `HeadParam` segment splices use `("head_segs", name)` to avoid colliding with a
     same-named segment variable, and restore the anchor when reconstructing witnesses.
3. **Exact $\mathbb{Z}$-lattice + directed cone** (`_lattice_relate_pair`): runs on any
   relation left `"unknown"` by stages 1–2 (including `Deferred` heads such as
   `with_suffix`, `with_stem`, `with_name`, `parent`, `relative_to`).

Within stage 2, `_simplify_state` and `_solve_eq_system` apply:
- left/right cancellation of equal atoms and fixed-length-1 segment alignment;
- exact elimination/substitution (`X = w`, $X \notin \operatorname{vars}(w)$) with
  non-empty, `/`/`\x00`-free, and `".."`-free domain checks;
- length, GCD/parity, and literal-count Parikh checks at both segment and character level;
- **Lyndon-Schutzenberger conjugacy** for $X \cdot u = v \cdot X$ ($X \notin \operatorname{vars}(u) \cup \operatorname{vars}(v)$)
  at both segment and character level: rejects length mismatches, literal Parikh
  deficits (solving `x{p}/{q}.txt` vs `x{p}/{p}-{q}` immediately because `"-"` is absent
  from `".txt"`), and non-conjugate concrete pairs; solves unique single-variable
  multiset deficits (e.g. `{q}ab` vs `{p}a{q}` $\implies p = \text{"b"}$); and synthesizes
  candidate witnesses $X = v^k v[:d]$ when conjugate (e.g. `a/{s}/x/y` vs `a/y/x/{s}`
  $\implies s = \text{"y"}$);
- **Bounded Levi's Lemma / Nielsen rewriting** with canonical fresh-variable cycle
  subsumption (only pruning a repeated state when total solution length strictly
  decreased along the cycle path).

**[Proven]** *(Strict soundness rule)*
- `"never"` is returned only when every branch (and every conflicting-default case)
  closes with an exact contradiction without hitting a budget, depth, or unsupported
  limit.
- `"sometimes"` is returned only after `a.render(ea)`, `b.render(eb)`, and
  `lexically(pa, pb) == how` all succeed (checking builtin types when
  `builtin_values=True`).
- On `inside`/`contains`, fresh suffix variables set `allow_dotdot = _may_render_dotdot(inner)`
  so `".."` segments can never be falsely excluded.

## 3. Defects caught during verification

**[Refuted]** Three real bugs were found and fixed by fuzzing and tests before final
measurement:
1. **`TypeError` on non-subclassable types in witness construction:** `_make_value`
   called `L._value(p, per_shape)` on `type=bool`, raising `TypeError`. Fixed by catching
   `TypeError` cleanly and falling back to concrete text (which `_verify_candidate`
   then validates against `a.render` / `b.render`).
2. **Seg-to-CharSeg substitution gap:** `_subst_seg_word` only propagated `var.kind == "text"`
   into `CharSeg` atoms, missing `var.kind == "seg"` when `builtin_values=True` unified
   the two roles under `shape=("plain",)`. Fixed to `var.kind in ("text", "seg")`.
3. **Zero-slack Parikh false `"never"` (12 failures in initial Hypothesis fuzz):**
   `_check_seg_parikh` and `_check_char_parikh` correctly computed
   `slack = const_diff + sum(d_v * min_len(v)) == 0`, which forces `len(v) == min_len(v)`,
   not `len(v) == 0`. `_simplify_state` previously raised `_Unsat("parikh")` when a
   zero-slack variable had `min_len > 0` (e.g. a fresh tail `SegVar` `_t0` with
   `min_len=1`), producing false `"never"`s on `inside`/`contains` (e.g. `{ab}/a/a/a`
   inside `{ab}`). Fixed to only bind variables with `min_len == 0` (and `kind != "seg"`).

**[Fact]** Two additional improvements surfaced by `word_eq_bench.py`:
- `_eval_assigns` now prefixes `head_segs` splice values with the opposing concrete
  anchor and records fallback values chosen for unconstrained variables in
  `per_group_shape`, enabling verified custom-`__format__` witnesses (e.g.
  `{root}/{q}/{c}/{q}` vs `/{c}/{p}-{q}/x-y.txt` under `builtin_values=False`).
- `_base_rules_pair` now cancels matching `HeadParam` and `Deferred` heads via
  `_relate._alike`, eliminating 80 weaker `thor=always, weq=sometimes` results.

## 4. Benchmark results

**[Measured]** `bench/word_eq_bench.py 500` (Python 3.14.10, `database=None`,
`derandomize=True`, `shared=True`, `builtin_values=False`), run on #119's three
samples against master `relate` and `relate(..., thorough=True)`:

| sample | pairs | vs plain `unknown` → never / sometimes / always / rem | vs `thorough` `unknown` → never / sometimes / always / rem | plain time (tot) | thorough time (med / p95 / tot) | `word_eq` time (med / p95 / tot) | `word_eq` steps (med / p95 / tot) |
|---|---:|---|---|---|---|---|---|
| `pairs` | 500 | 98 → 20 / 36 / 0 / 42 | 18 → 0 / **8** / 0 / 10 | 0.83s | 0.11ms / 25.70ms / 3.09s | 0.08ms / 5.57ms / **0.59s** | 0.0 / 15.0 / 1,620 |
| `renamed` | 500 | 159 → 27 / 40 / 0 / 92 | 25 → 0 / **5** / 0 / 20 | 1.70s | 0.18ms / 55.19ms / 7.66s | 0.25ms / 14.61ms / **2.31s** | 0.0 / 10.0 / 1,054 |
| `under_one_head` | 500 | 168 → 36 / 0 / 0 / 132 | 31 → 0 / 0 / 0 / 31 | 3.51s | 0.24ms / 346.44ms / 33.69s | 0.22ms / 107.39ms / **10.02s** | 0.0 / 0.0 / 0 |
| **total** | **1,500** | **425 → 83 / 76 / 0 / 266** | **74 → 0 / 13 / 0 / 61** | **6.04s** | **44.44s** | **12.92s (3.4× faster)** | **2,674** |

Across all 1,500 pairs (4,500 relations):
- **pool contradictions:** `0`
- **`thorough` contradictions:** `0`
- **`thor=always, weq=sometimes` weakenings:** `0`
- **unverified witnesses:** `0`

Resolution reasons for `plain_unknown` (159 resolved of 425):
- `pairs`: `cancellation: 36`, `empty_nfa: 8`, `elimination: 6`, `parikh: 4`, `directed_count: 2`
- `renamed`: `cancellation: 40`, `directed_count: 16`, `empty_nfa: 10`, `elimination: 1`
- `under_one_head`: `directed_count: 17`, `empty_nfa: 17`, `lattice_hnf: 2`

**[Measured]** Targeted witness bank (#135 §5, #153 §7, #160 §6; 0 contradictions,
0 unverified witnesses):

| case | `same`: plain → thorough → `word_eq` | `word_eq` time vs `thorough` | steps |
|---|---|---|---:|
| `#153§7` `b/{s}/{s}/x.txt` vs `b/{s}/{s}` (indep, mod-2) | `unknown → unknown → never (parikh)` | 1.0ms vs 242.6ms | 28 |
| `b/{s}/{s}/{s}/x.txt` vs `b/{s}/{s}/{s}` (indep, mod-3) | `unknown → unknown → never (parikh)` | 0.8ms vs 358.0ms | 28 |
| `b/{s}/{s}/{s}/x/y` vs `b/{s}/{s}/{s}` (indep, mod-3 +2) | `unknown → unknown → never (parikh)` | 0.9ms vs 190.5ms | 39 |
| `#153§7` `x{p}/{q}.txt` vs `x{p}/{p}-{q}` (char conjugacy) | `unknown → unknown → never (parikh)` | 0.2ms vs 15.0ms | 2 |
| `#160§6` `/True/{f}/{s}/x.txt` vs `/True/{f}/True/{f}/{s}` (`f: bool`) | `never` (`inside: never`, `contains: unknown`) | 3.4ms vs 78.4ms | 22 |
| `#160§6` same, untyped `f` | `never` (`inside: never`, `contains: sometimes`) | 0.6ms vs 44.1ms | 14 |
| `a/{s}/x/y` vs `a/y/x/{s}` (conjugate) | `sometimes (conjugacy)` | 0.2ms vs 7.3ms | 5 |
| `a/{s}/x/z` vs `a/y/x/{s}` (non-conjugate) | `unknown → unknown → never (parikh)` | 0.1ms vs 20.2ms | 2 |
| `a/{s}/x/x` vs `a/x/x/{s}` (repeated root) | `sometimes (conjugacy)` | 0.2ms vs 7.1ms | 5 |
| `#135§5` `{root}/{q}/{c}/{q}` vs `/{c}/{p}-{q}/x.txt` (`builtin=True`) | `never (cancellation)` | 0.8ms vs 78.1ms | 23 |
| `{root}/{q}/{c}/{q}` vs `/{c}/{p}-{q}/x-y.txt` (`builtin=True`) | `unknown → unknown → never (cancellation)` | 0.7ms vs 88.4ms | 23 |
| `{root}/{q}/{c}/{q}` vs `/{c}/{p}-{q}/x-y.txt` (`builtin=False`) | `unknown → unknown → sometimes (cancellation)` | 1.3ms vs 52.1ms | 58 |
| `{q}ab` vs `{p}a{q}` (multiset deficit) | `unknown → sometimes → sometimes (conjugacy)` | 0.4ms vs 11.6ms | 5 |
| `{x}` vs `{x}-z` (`builtin=False` / `True`) | `sometimes` / `never` | 0.2ms / 0.1ms | 4 / 2 |
| `affine m=5 {p}{q}{r}{u}{v}` vs `{p}{q}{r}{u}{v}-x` | `never (cancellation)` | 0.2ms vs 0.1ms | 2 |
| `#135§5` `with_suffix({root}/{s}, '.b')` vs `{root}/{s}` | `inside/contains: never`, `same: unknown` | 8.2ms vs 83.5ms | 0 |

(Note: direct `lattice_never` without the symbolic word-equation stage independently
proves `b/{s}/{s}/x.txt` vs `b/{s}/{s}`, mod-3 variants, and `m=5` affine obstructions
as `"lattice_hnf"`, tested in `tests/word_eq_test.py`.)

## 5. Tests and mutant kills

**[Measured]** `tests/word_eq_test.py` (23 passed in 6.52s, derandomized, `database=None`):
- Unit tests for `_egcd`, `_IncrementalHNF`, bit-limit abort, mod-2/mod-3/mod-3+2 HNF,
  `m=5` affine HNF, directed-cone complement, conjugacy (character & segment),
  cross-position equations, role separation, conflicting defaults, `..`, and `bool`.
- Exhaustive small-domain control covering `""`, `"."`, `".."`, delimiters, custom
  `__fspath__`/`__format__` objects, ints, bools, and conflicting defaults: 0 failures.
- Hypothesis property test across `pairs`, `renamed`, `under_one_head` in all 4 modes
  (`shared` × `builtin_values`): 0 false `"never"`s, 0 false `"always"`es, 0 unverified
  witnesses.
- **11 / 11 targeted mutants killed deterministically** via `SolverConfig`:
  1. `drop_hnf` (`use_lattice_hnf=False`) — killed
  2. `hnf_wrong_sign` (`phi(u) - v(e) - phi(w)`) — killed
  3. `ignore_role_separation` (`role="segment"` merged with `role="text"` when `builtin_values=False`) — killed
  4. `ignore_conflicting_defaults` (conflicting `SubPath` defaults tied) — killed
  5. `include_finite_dims` (`bool`/`FINITE` included in count dims) — killed
  6. `drop_dotdot_guard` (`allow_dotdot=False` on `fresh_tail` when inner may render `".."`) — killed
  7. `drop_branch_exhaustion` (budget abort turned into `"never"`) — killed
  8. `wrong_conjugacy_check` (non-equal conjugate pair declared `"never"`) — killed
  9. `merge_seps_and_chars` (`"seps"` collapsed into `"chars"`) — killed
  10. `skip_verify_witness` (unverified candidate returned without render check) — killed
  11. `ignore_kind_for_seps` (`"seps"` compared across `head` and `field`) — killed

## 6. Open questions

**[Open]**
- **Deferred heads inside stage 2:** `word_eq` currently hands `Deferred` heads
  (`with_suffix`, `with_stem`, `with_name`, `parent`, `relative_to`) to stage 3
  (`_lattice_relate_pair`). Lifting `_relate._tagged_cases` and FST-level split counts
  into the solver would recover the remaining `under_one_head` unknowns and cases like
  `with_suffix({root}/{s}, '.b')` vs `{root}/{s}` (`same`).
- **Two-variable / multi-variable conjugacy & one-variable equations with splits:**
  `with_stem({ab}/{p}, {p})` (`p·w = v·p·w'`) needs Jeż's recompression or symbolic
  split tracking.
- **Non-linear integer feasibility over NFA walks:** HNF decides $\mathbb{Z}$-lattice
  feasibility and Bellman-Ford decides 1D directed cones; combining both into a single
  $\mathbb{Z}^m$ linear/integer feasibility check (or adding split-part dimensions from
  PR #160) would strengthen stage 3 further.

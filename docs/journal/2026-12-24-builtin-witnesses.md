# 2026-12-24: A search for builtin values (#152)

#136 put the oracle behind `relate(..., thorough=True)`. With `builtin_values=True` it
left most of the `"unknown"` relations under independent bindings unknown: the oracle makes
up a value per text, and only then tries whether one `str` renders them all (that entry's
§7). This entry adds `wend._values`, which asks the same automata what *builtin* values
render.

Labels: **[Fact]**, **[Measured]**, **[Proven]**, **[Definition]**.

## 1. What was missing

**[Fact]** Two things, not one:
- *The language was too large.* `wend._languages` reads `{n:03d}` as any text and
  `{x}` in two shapes (`FSPATH`, `("format", None, "")`) as two unrelated texts. Both are
  right for a value of a type of its own. For builtin values they hide proofs: `d/{n:03d}`
  never renders `d/ab`.
- *The value was looked for last.* The path the automaton gave was the shortest, chosen
  with no regard to values, and one `str` was tried against it. `d/{n:03d}/{n}` against
  itself or `d/007/7` needs `n=7`, which no `str` is.

## 2. The search

**[Definition]** For a use `u` of a parameter with builtin types `T`, `show_u(v)` is what
wend renders there for `v`, or nothing where it refuses `v`. `L_u` is a regular language
with `show_u(v) ∈ L_u` for every `v` of `T`: a superset, by type and spec. The names' uses
are read as `L_u`, tagged, in the automata of `wend._languages`.

**[Proven]** *Never.* If the relation's product automaton is empty, no builtin binding
shows it. Each side's language holds every rendering of that side.

**[Definition]** *Sometimes.* A path through the product gives each use a text `t_u`. The
name's value is sought in `inverse_u(t_u)`, the values whose `show_u` is `t_u`, and it
counts where `show_w(v) = t_w` for every other use `w` of the name. Last, wend renders
the whole binding and compares the paths: only then is there an answer.

**[Definition]** *Repeated uses.* Where some name has no such value, the search holds that
name to one value and asks again, reading each of its uses as that value's text alone.
The values come from the product automaton itself: the texts each use can emit on *some*
accepted word, intersected over the uses that render alike, shortest first, read back,
and kept only if every other use can emit the value's text too.

**[Proven]** *When holding values is a proof.* Suppose the intersected texts are finite
and all found, and `inverse_u` of each gives, for every builtin value that renders it, one
that renders the same in every use. Then a binding that shows the relation binds the
name to something that renders as one of the values held, and the relation never holds if
it never does with each held in turn. The set is empty, or each is `"never"`: a proof.
In any other case, a search that finds nothing is `"undecided"`.

The names with all their values known are held first; among the rest, the one with the
longest texts, which the paths constrain the most.

## 3. The supported fragment

**[Definition]** Values: `str`, `int`, `float`, `bool`, `complex`, `None`, and pathlib's
pure and concrete POSIX paths. A witness never binds a path object, since a `str` renders
the same as a head, a `SubPath`, a segment or in text (not under `!r`, where the search is
therefore never called complete).

| what | read as | read back |
|---|---|---|
| head, `SubPath` | canonical paths of its anchors | the path's `str`, and `""` for `.` |
| alone in a segment, `{x}`, `{x!s}` | `str(v)` for each type | each type `T` with `str(T(t)) == t` |
| `str` spec: fill, align, width, precision | padded, cut text | each core the padding may hide |
| `int`, `bool`: sign, fill, align, `0`, width, `d b o x X` | the exact digits, signed, padded | the number |
| `float`: sign, fill, align, `0`, width; `f F` with precision | fixed point, or `repr`'s forms | the number written, a rounding of it otherwise |
| `complex`: the same with `f F`, no zero fill | two parts and `j` | only from a plain use |
| `{x!r}`, `{x!a}` | quoted strings, numbers, `PurePosixPath(...)` | where `wend._spec.invert` reads it |
| other specs (`e g % n c #`, grouping, width over 64) | any text at least as wide | only where the text happens to read back |
| dynamic specs; a width or precision over 1,000 | not read: undecided | |

**[Fact]** *Ambiguity.* A text may have many values: `7` is `"7"` or `7`; `1.0` is `1.0`
or `"1.0"`; `001` under `03d` is `1` or `True`, which then differ in a plain use. A
witness needs one of them and takes the first in the order `str`, `int`, `float`, `bool`,
`complex`, `None` that the declaration admits. A proof needs all: `inverse_u` says whether
its list is whole. It is for plain uses, paths, choices and integers padded with zeros
or spaces on the left. It is not for rounded floats, cut strings or other fills.

**[Fact]** *Choices.* `value in choices` compares by `==`, so `choices={1}` admits `1.0`,
`True`, `1+0j` and `1-0j`, which render five ways in all. The domain is the choices and
these, filtered by the declared type, up to 64 values.

**[Fact]** *Defaults.* Under independent bindings a name may be left unbound, and the
witness then omits it. A default meets its own declaration (SEMANTICS §3), so it widens no
language, but it may be the one value a witness can use: a path object, which the search
does not bind itself, or a value of another type. Under shared bindings a name defaulted
on both sides is decided bound and unbound, as #132 did. A default or choice of another
type (a `date`, an `Enum` member) makes the parameter *opaque*: its uses are read as any
text, and nothing is proved from its type.

**[Proven]** *A name that is a path and a plain field.* `{q}/{q}.x`: as text, the value
holds no `/`, so as a path it is relative with one segment or none. This narrows the path
use before any value is held, and decides an `inside` that no finite set of held values
does. It does not hold for an opaque parameter, whose text may differ from its path.

## 4. How it was checked

**[Measured]** Soundness has two halves, and each has a check that shares nothing with
the search:
- *`L_u` holds every rendering.* The two `test_every_text_a_builtin_value_…_is_read`
  tests, and a longer run: specs and values drawn at random, 28,400 to 28,600 renderings under each of
  three seeds, none missing. An earlier version failed it: `complex` was read as refusing
  any `0` flag, and CPython refuses only actual zero padding.
- *A proof survives hostile values.* Property tests relate the generators' pairs, and
  compare every `"never"` and `"always"` with renderings of pooled values picked to
  collide (`"01"`, `1`, `True`, `""`, `"."`, `-0.0`). The same check over the bench's
  pairs, with each side also matched against the other's paths, tried every `"never"` and
  `"always"` this change adds to the rules': 846 independent and 412 shared, none refuted.

**[Measured]** Every witness is rendered by `relate` before it is given. The bench renders
each again, and the counts of failures below are zero.

**[Measured]** Mutants of `wend._values`, against `tests/values_test.py` under seed 0: 19
of 20 are killed. They cover each `whole` flag, the default left unbound, the numeric
twins, the opaque guard, exhaustion and the hold limit read as `"never"`. The survivor
drops the final rendering of the binding. With it instrumented, 2,291 of 2,291 complete
bindings rendered and showed their relation, so it is a safety net, not a filter.

## 5. Results

**[Measured]** `bench/relate_thorough.py 1500`, 4,500 pairs a mode: #136's merged commit
(87b69ec, its bench unmodified) against this change. A fingerprint of the pairs drawn is
the same on both sides, and so are the rules' answers in every cell. In every mode no
answer fails to refine the rules', and every example renders and shows its relation.

| mode | rules' `"unknown"` | | → `"never"` | → `"sometimes"` | → `"always"` | still `"unknown"` |
|---|---|---|---|---|---|---|
| independent, builtin values | 2,941 | #136 | 263 | 838 | 2 | 1,838 |
| | | now | 834 | 2,029 | 3 | **75** |
| shared, builtin values | 900 | #136 | 180 | 155 | 2 | 563 |
| | | now | 403 | 372 | 3 | **122** |
| independent | 3,359 | both | 273 | 2,806 | 3 | 277 |
| shared | 1,173 | both | 196 | 746 | 3 | 228 |

By sample, what is still `"unknown"`:

| | pairs | renamed | under one head |
|---|---|---|---|
| independent, builtin values: #136 | 271 | 410 | 1,157 |
| now | 6 | 6 | 63 |
| shared, builtin values: #136 | 130 | 186 | 247 |
| now | 19 | 35 | 68 |

**[Fact]** #136's entry reports other totals: 1,947 left of 3,093 independent and 513 of
954 shared, with builtin values. Its merged commit does not give them here: it gives
1,838 of 2,941 and 563 of 900. The bench, the tests, the source and the lock file are
the same from the commit that first recorded the 1,947 to the merge, so another
environment drew other pairs. Hypothesis draws them, and its version is one cause that
exists (6.140 and 6.150 draw one sample, 6.158 to 6.170.12 another), but neither sample
has the rules' 954, so the cause is not established. The table compares the two versions
on one sample, in one environment.

**[Measured]** The modes without `builtin_values` must not move, and an earlier version
of this change moved them. It computed the oracle's test for `"always"` once per relation
in place of once per pair, so one pair went from 3,643,504 steps to past the budget of
5,000,000, and two of its answers were lost. The bench's totals showed it: 2,804
`"sometimes"` for 2,806. The pair takes 3,643,504 steps again.

**[Measured]** Pair by pair, not only in total: every relation the rules leave
`"unknown"` or `"sometimes"` with builtin values, against #136's answer on the same
pair. Of 9,207 independent (3,069 pairs) and 4,002 shared (1,334 pairs), none is lost or
contradicted: each answer is #136's, or refines it.

**[Measured]** Cost. With independent bindings of builtin values, on the same 4,500 pairs,
both versions at once, two processes each: `thorough` took 736 s before and takes 729 s
now. The median pair goes from 15 to 18 ms, the 99th percentile from 2.47 to 2.15 s, the
slowest from 23.7 to 32.0 s, and pairs over 2 s from 56 to 48. Three pairs still
run out of budget. The default, and `thorough` without `builtin_values`, never call
`wend._values`.

**[Measured]** What holding names to values buys, on every ninth pair (304 relations the
rules leave `"unknown"`):

| values held at most | → `"sometimes"` | → `"never"` | left |
|---|---|---|---|
| 0 | 133 | 87 | 84 |
| 8 | 206 | 90 | 8 |
| 32 | 207 | 90 | 7 |
| 64 (as shipped) | 208 | 90 | 6 |
| 128 | 209 | 90 | 5 |

The narrower languages and one value per path settle 72%; a few held values settle most
of the rest.

**[Measured]** `bench/effects_corpus.py --builtin --thorough` answers as in #136's §9: 30
always, 6 sometimes, 3 unknown.

## 6. Two faults found on the way

**[Fact]** *Fixed.* `relate(..., thorough=True)` raised `TypeError` in every mode where a
parameter is declared with a type such as `datetime.date`: the oracle made a value of a
subclass of it, whose constructor needs arguments. It is now `Unsupported`, and the
rules' answer stands.

**[Fact]** *Not fixed, in the rules.* `relate(P(t"d/{c}.x"), P("d/(1-0j).x"),
builtin_values=True)` with `c` declared `choices={1, "a"}` answers `"never"`. But
`complex(1, -0.0) == 1`, so wend accepts it and renders `d/(1-0j).x`.
`wend._overlap._numeric_twins` lists the values equal to a choice and leaves this one
out. `thorough` keeps the rules' `"never"`. `_values._twins` does list it, so sharing
one list would fix it; that changes the default analysis, which this change leaves alone.

## 7. What is left

**[Measured]** Of the 75 relations left under independent bindings, 73 have an operation
deferred on one side or both (`with_stem`, `parent`, `relative_to`), as have 119 of the
122 left under shared bindings. Three kinds recur:
- **A repeated `SubPath` or name whose uses constrain each other at a distance.**
  `b/{s...}/{s...}/x.txt` against `b/{s...}/{s...}`, each side with its own `s`, asks for
  `x x (x.txt) = y y`, a word equation. One side has an odd number of segments below `b`
  and the other an even number, so the answer is `"never"`, but no finite set of values
  shows it, and #135's counts, an argument over the rationals, do not see parity.
- **One value under shared bindings, in two places that cannot agree.** `x{p}/{q}.txt`
  against `x{p}/{p}-{q}` asks for `q.txt = p-q`. Then `p-` is a rotation of `.txt`
  (`uq = qv` makes `u` and `v` conjugate), which has no `-`: `"never"`, for a `q` of any
  length.
- **Deferred heads of one base.** `with_suffix({root}/…, "")` against
  `with_suffix({root}/…, ".txt")`: the same base rewritten twice at its last segment.

Next steps, by what they would settle:
- counts of a tied name's segments and characters modulo a small number (the first
  kind), and conjugacy for an equation with one unknown at both ends (the second);
- cancellation inside a deferred operation, from #132's §4, for the third;
- languages for `e`, `g`, `%` and grouping. The generators draw none of these specs, so
  the bench cannot show what is lost there;
- one numeric-twins list, shared with the rules (§6);
- a cache of each expression's language across an `EffectGraph`, as #136's §7 says: the
  cost is still the under-one-head pairs.


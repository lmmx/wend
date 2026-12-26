# 2026-12-26: Five research branches against one baseline

Five branches were pushed as checkpoints on 2026-12-26. Each was run against master at
0.6.0 plus #163 and #164, with small-domain generators written apart from the branches'
own tests. The entry records what moved to the core, what was refuted and by which
example, and what stays outside the wheel. The branches are kept as they were pushed.

Labels: **[Definition]**, **[Fact]**, **[Refuted]**, **[Measured]**, **[Open]**.

## 1. Four kinds of answer

**[Definition]** Every relation, conflict and obligation is one of four, and no layer
turns one into another:

| kind | what it says | what shows it |
|---|---|---|
| proved | no binding, or every binding, has the relation | a rule of SEMANTICS §15, for every value the assumptions admit |
| conditional | proved, if something outside the paths holds | the assumption is named in the result (`builtin_values`, closed world, a predecessor that succeeded) |
| witnessed | some binding has it | the binding, rendered and compared |
| unknown | neither was found | nothing: it counts as a possible link |

**[Definition]** A check event (`Checked`, `Confirmed`) is a fifth thing. It says what one
path was at one time. It is not a relation and never becomes a belief about later.

## 2. In the core

- `EffectGraph`: a port of unassigned effect may make a missing parent
  (`research/pipeline-precision-fixtures`, and #147 on its own), and two paths part below
  a directory where their values cannot agree (`_never_one`).
- `relate(thorough=True)`: the remainder argument of `research/word-eq-solver`
  (`_off_lattice`), about 60 lines where the branch has 2,500. #160 leaves
  `b/{s...}/{s...}/x` against `b/{s...}/{s...}` unknown, so the two do not overlap.
- `relate_runs`: from `research/run-collision-relations`, one integer across formats of
  one base, pairing from the start for `inside` and `contains`, and examples for keys a
  format shortens or pads. No new constraint.

**[Measured]** On the branch's own 700 pairs, unknown `same` answers fall from 253 to 212
in the same time; the branch reaches 107 in twice the time. All of its taxi and
wikidata-pq cases are settled by the smaller change.

**[Measured]** No wrong answer in 1,200 generated pairs of runs, 750 pairs with stacked
name operations and 500 other pairs, each against every binding of small domains.

## 3. Refuted

- **[Refuted]** `Functional` and `Implies` (`run_relations.py`) treat equal values as one
  text. With `Same("root"), Differ("k"), Functional("day", "n")`, the path
  `{root}/{day:d}/{n}{k}` is answered `"never"`. The runs `n=1, k=".0x"` and
  `n=1.0, k="x"` both render `r/1/1.0x`.
- **[Refuted]** `EvidenceLedger.record` (`evidence_flow.py`) refuses stale evidence only
  where the evidence has an epoch. `PathExpr.checked` gives none, so evidence recorded
  after a declared delete is held valid while the file is gone.
- **[Refuted]** `Seq` (`effect_algebra.py`) is not associative. `Seq(make, Seq(touch,
  use))` discharges the read of `state.json`; `Seq(Seq(make, touch), use)` and
  `EffectGraph.obligations` say it is at risk.
- **[Refuted]** A serial `Each` whose body requires and then deletes one shared file is
  discharged with no clash, though its second turn fails. `compose` (#147) answers both
  this and the case above correctly.
- **[Refuted]** `platform_audit` calls its examples verified. It folds case with
  `str.casefold`, so `straße.csv` and `STRASSE.csv` are reported to be one file on
  Windows, whose file systems map one character to one. It reports nothing for `é`
  composed and decomposed, or where its first few values show nothing, and does not say
  that such a pair is undecided.
- **[Refuted]** The word-equation solver and #160 inherited the dropped-count bug (#164):
  6 wrong `"never"`s in 700 stacked pairs for the solver. With #164's fix, #160 has none
  in 390.

## 4. Outside the wheel

- `refine_parent_conflicts` is right only where every predecessor succeeded, a condition
  `EffectGraph` does not assume. `existing=` says the same of a directory in one word.
- **[Fact]** `entered(step, env, open=["year", "month"])` (#145) enters the taxi demo's
  `partition`, which `Step.check` refuses. A file reported and not written raises at the
  exit; a file written and not reported is in `unlisted` and in no evidence; a run that
  reports nothing confirms nothing.
- **[Open]** Abort, retry and replacement have no counterpart in #147.
- **[Open]** `EffectGraph` compares every two runs: 3.2 s for the taxi demo's 144.

# 2026-12-24: Which guarantees are types, which are evidence, which are conditional

The typed core (#113), its evidence (`2026-10-22-evidence.md`), the run model (#115) and the
effect graph (#118 to #136) each say what they guarantee. This entry checks how they fit
together, settles which guarantee belongs where, and extends the typed harness from single
expressions to pipelines, on the current Pyright (1.1.414) and ty (1.5.0). The contract is
SEMANTICS.md §10.3, new here, with §10.2 and §14.2 corrected.

Labels: **[Fact]**, **[Measured]**, **[Refuted]**, **[Interpretation]**, **[Proposal]**.

## 1. The rule

**[Interpretation]** A guarantee belongs in a static type if it is true of every value of the
type for as long as the value exists, *and* stays true when atoms are forgotten, since a type
can always be widened. That gives three places:

| guarantee | carried by | why there |
|---|---|---|
| what an expression declares, per phase | `PathExpr[C, K, Q]` | fixed when it is built; "at least these" survives widening |
| which conditions a check found true, and in which phase | `Checked`, `Confirmed` | a record of the past does not change |
| which path, which filesystem, which rendered base, which step | fields of the evidence | they depend on the bindings; two paths' evidence has one type |
| what a step may write, create or delete | `Step.effects`, `EffectGraph` | not monotone: `create` needs `exists` *not* to be required, which widening hides |
| how two paths relate, what an earlier step settles | `relate`, `obligations` | a decision over the whole pipeline |
| which object, and that a copy cannot change | `Held`, `Sealed` | durable, because the kernel keeps them; Linux only, so experimental |
| that a condition *still* holds | nothing; conditional | closed world, declared effects, lexical identity (§15.6), or §14's assumptions |

So `PathExpr[C, K, Q]`, `Checked` and `Confirmed` are the public static types, and no more are
needed. A type for "still true", or for "does not write", would claim what widening or another
process can falsify.

## 2. What the audit found

**[Refuted]** Five places claimed more than was checked. All are fixed here. The first three
are in released versions (0.3.0 to 0.5.0).

1. **The kind leaked between phases.** `checked()` returned `Checked[C, K]`, and `K` is `IsFile`
   when `File` is declared in *either* phase. So `P(x).requires(Exists, Readable).ensures(File)`
   gave entry evidence typed as of a file. Its check passes on a directory, and both checkers
   accepted it. The evidence entry's rule was that a check certifies only what it checked; it
   was applied to the atoms and not to the kind. `Uses` had the same leak.
2. **Evidence made by hand took the type expected of it.** `load(Checked(path))` passed in both.
3. **Evidence forgot its filesystem.** `e.checked(fs=store)` gave evidence whose `os.fspath` was
   the bare text, so `open` read the *local* file of that name.
4. **`Run.known` answered about atoms, not the event.** §14.2 said "since it was checked". A path
   checked, deleted by a step and made again by another had its first evidence known again, for
   another file. Evidence of another run, or with no atoms, was known too.
5. **`Run.confirmed` was typed `Confirmed[Any, Any]`**, which is accepted wherever any
   confirmation is asked. It is now `Confirmed`, which claims nothing, and
   `Run.confirmation(port, env)` gives the typed one.

`joinpath` below a `File` is now an error to the checkers, as `/` is.

**[Measured] The ty gap of October is closed.** ty 1.5.0 accepts
`f: ReadableFile = P("a").requires(File, Exists, Readable)` and the inline `Holds(...)`, which
0.0.90 rejected. Inline declarations are now safe in both checkers. The covariant alternative
is worse than before: ty now widens it. The condition stays invariant.

## 3. Alternatives for the kind of evidence

`experiments/typed_core/alternatives/evidence_kind.py`, in both checkers:

| model | sound | existing annotations |
|---|---|---|
| copied from the expression (0.5.0) | no | |
| dropped: `Checked[C]`, the atom `file` says it | yes | `Checked[..., IsFile]` becomes an error |
| asked: `IsFile` exactly where `file` is in that phase, by an overload on `self` | yes | keep their meaning, now true |

The third is taken. **[Interpretation]** The parameter is redundant, and the advice is to ask
for the atom (`Checked[Literal["file", "read"]]`), not the kind.

## 4. Alternatives for a step's evidence

`Step.check` gives `dict[str, Path]`, which claims nothing. `alternatives/step_forms.py`
compares ways to give evidence of each port:

| form | precise | both phases | a wrong port |
|---|---|---|---|
| by name, `dict[str, Checked]` | no | yes | `KeyError` |
| by position, a tuple | yes | yes | a different type, if they differ |
| by class attribute (`Spec`, #113) | yes | entry; the exit by `confirmation` | an error to the checker |
| by the port's expression, `before[raw]` | yes | yes, as two values | `KeyError` |

**[Proposal]** The fourth, as `wend._experimental.steps`: `entered(step, env)[raw]` is a
`Checked` of what `raw` requires and `finished(step, env)[out]` a `Confirmed` of what `out`
ensures. The expression already has its declarations in its type, so nothing is declared twice
and today's `Step` works unchanged. Equality of paths ignores conditions, so the lookup compares
the declarations too. Without that, `before[raw.ensures(Exists)]` would find the port `raw` and
type it by the wrong key (`steps_test.py`). They are compared phase by phase: `Declarations.under`
holds the bases of both, and a port that *ensures* `Under` must not answer a key that *requires* it.
The review of this change found that hole here and in `Run.confirmation`; the generated pipelines
now look ports up by such keys, and see it. `Spec` stays the form for `Run`, whose ports also
choose a mechanism (hold, draft, commit).

**[Measured] Evidence tied to one path.** The same file brands evidence with a type variable
that stands for one path (`Of[S, A]`). Inside a function generic over `S`, both checkers refuse
one path's digest for another's. Neither stops evidence leaving its scope, each use needs a
named generic function, and nothing is gained about time. It is not proposed: compare
`evidence.path` instead.

## 5. The harness over pipelines

`experiments/typed_core/pipelines.py` generates pipelines of three to seven steps over one
partitioned layout (land, partition, list and compact, rewrite, purge, and some steps that are
wrong). Each runs on a real directory, both ways round its branches. Both checkers reveal every
expression and every piece of evidence: by port, from `checked` and `confirmed`, joined by a
branch, in containers, through generic helpers, narrowed, and made by hand. A value must
*inhabit* its revealed type.

**[Measured]** 180 pipelines (60 each at seeds 0, 1 and 2):

| | Pyright | ty |
|---|---|---|
| values that do not inhabit their type | **0** | **0** |
| exact / weaker | 11,900 / 4,078 | 11,993 / 3,759 |
| `Unknown`, in a known gap (§6) | 230 | 456 |
| demands beyond the evidence, accepted | **0** of 24,246 | **0** of 24,246 |
| demands within it, rejected | 0 of 4,357 | 0 of 4,357 |

`checked()` and `confirmed()` are exact every time. At seed 0, almost all that is weaker
outside a chosen condition is the kind alone (`File` written after another condition, or a
lookup by port, which gives atoms only). Atoms are lost only where containers and branches join
different evidence.

**[Measured] Over time**, on the same pipelines, judged on disk:

| | only the steps write | another writer deletes files |
|---|---|---|
| evidence no longer true at the end, its type unchanged | 2,912 of 8,116 (36%) | 2,180 of 5,248 (42%) |
| atoms `obligations` settles, wrong at a step's entry | **0** of 2,018 | 206 of 1,444 |

The first row is why "still true" is in no type. The second is what the closed-world assumption
is worth: the analysis is right under it, and wrong about one time in seven under this writer.

**[Measured]** `mutants.py` breaks ten rules in a copy of the tree (the kind leaks, the phases
swapped, a condition that adds an atom, covariant conditions, obligations that never forget).
Each is caught by the harness named. The last survived until the generator made mistaken steps.
`lake.py` states the same in a pipeline written by hand, 16 misuses in Pyright and 15 in ty.

`soundness.py` (400 programs, seed 1) now asks for the kind of evidence as well: 0 unsound of
1,475 statements, 0 of 11,029 undeclared demands accepted, 0 of 936 declared ones rejected.
Checker errors on `src/`, `tests/` and `examples/` are as many as before, in both.

## 6. The candidate, and what it does not do

**The candidate API** is what 0.5.0 has, corrected:
- `PathExpr[C, K, Q]`, `Checked` and `Confirmed` as the only public static types, made by
  `requires`, `ensures`, `checked` and `confirmed`;
- `evidence.path`, `.atoms`, `.bases` and the new `.fs` for what only the run knows;
- `Step.effects`, `EffectGraph` and `obligations` as values, with their assumptions named;
- **[Proposal]** typed step evidence by port (§4), still in `_experimental`, to move onto `Step`
  if wanted;
- `Held`, `Sealed` and `Run` stay experimental.

**Limitations**, each stated in `lake.py` or in a gap the harness names:
- **Time.** Evidence is accepted after its path is deleted.
- **Which path.** January's evidence is accepted for February's.
- **Declarations are not behaviour.** A step can do what it does not declare, and every answer
  about a pipeline then rests on a false premise. No type can prevent it in Python.
- **`isinstance` from `object`** gives `Checked[Unknown, Unknown]` in both checkers, accepted
  anywhere.
- **A condition chosen at run time** (`requires(File if flag else Readable)`): Pyright drops the
  atom, ty infers `Unknown`, which is accepted anywhere.
- **A dict of different evidence** is `Unknown` in Pyright unless `strictDictionaryInference` is
  set.
- **Contradictions** (`Exists` with `Absent`) are errors when declared, not to a checker.
- **Implied atoms.** `Readable` implies the path exists, and `obligations` uses it, but
  `Checked[Literal["read"]]` is not accepted where `exists` is asked. Declare both.
- **Unions** declare nothing in types. More than six conditions in one call add no atoms; chain
  the calls.
- **Kinds.** `File` must come first in `requires` for a join below it to be an error.
- Only Pyright and ty are checked, at the pinned versions, in the `types` job of CI.

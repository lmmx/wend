# 2026-12-24: Constraints between two runs, and wikidata-pq's own runs (#146)

Follows [Runs of one step](2026-12-24-runs.md) (#140). `relate_runs` now takes what holds
between two runs as values, `Same(...)` and `Differ(...)`, in place of two keywords. `Runs`
gains outputs a run may skip and outputs it replaces. All of it is held against the code of
a pipeline that does not use wend: [wikidata-pq](https://github.com/lmmx/wikidata-pq) at
19d923e, which splits a Wikidata dump. Still `wend._experimental.runs`: no change to the
core, nothing in the wheel.

Labels: **[Definition]**, **[Fact]**, **[Proven]**, **[Measured]**, **[Open]**.

## 1. Constraints as values

```python
relate_runs(out, out, Same("root"), Differ("year", "month"))
```

**[Definition]** A pair of runs is two bindings. `Same(names)` holds of a pair that gives
each name one value. `Differ(names)` holds of a pair that `differ`s in at least one.
`relate_runs(a, b, *constraints)` relates `a` under the first binding to `b` under the
second, over every pair that meets all the constraints. A name no constraint mentions is
free on both sides.

**[Fact]** `relate`'s two modes are not touched. No constraint is `relate(a, b,
shared=False)`, which goes on comparing a run with itself.

**[Fact]** A list of clauses says what one `distinct=` set could not. `Differ("chunk"),
Differ("number")` is two facts, "both differ", and `Differ("chunk", "number")` is one,
"not alike in both". §3 needs the first. A `Differ` whose every name is tied by `Same`
holds of no pair, and raises.

**[Proven]** `same="never"` follows if any one clause has all its names read back from the
path: a pair that meets the constraints meets that clause, and one path would give one value
of each of its names. An example must meet every clause.

**[Proven]** A path strictly inside another is now ruled out too, where both start at one
head that the runs share and every part is one segment. The only directory above
`{root}/{a}/{b}` that `{root}/{a}` can be is then its first part, so "inside" is a question
of `same`. A run of a later step that lists `month=…/` thus waits only for the runs that
wrote in that month: `between(split, merge, Differ("year", "month"))` is empty.

**[Measured]** The property test now draws one or two clauses, and holds `inside` and
`contains` to the rendered pairs as well as `same`. No `"never"` was contradicted in its 400
examples, or in 3,000 more under three seeds. Of ten mutants, nine are caught. The tenth
lets an example meet one clause of two, and no test tells it apart: the pairs tried are
made to differ in every clause already.

## 2. Outputs a run may skip, and outputs it replaces

**[Definition]**
- `optional=` names outputs written once or not at all. An open output is optional already.
- `replace=` names open or optional outputs that hold, when a run ends, what that run wrote
  and nothing else under its own key. What an earlier run of the key left is deleted after
  the body and the other postconditions succeed, never when a run fails.
- `Output.cleared` lists each file deleted, with the check that found it absent after. The
  ledger records it as a deletion.
- `between(x, y, *constraints)` is `crossings` for a run of one step and a run of another.

**[Fact]** Deleting by pattern is safe only if the pattern names no other run's files.
`replace` is therefore refused unless `relate_runs(out, out, Same(shared), Differ(key))` is
`"never"`, and unless no other path of the step can be one it names. `{a}-{b}.csv` with key
`a` is refused, with the file two runs share as the reason. Another step's files are not
considered: `between` answers for those.

**[Fact]** That proof is of runs whose key is bound. In a first version a key left to its
default stayed free in the output, which then named every run's files, and `replace` deleted
another run's (found in review). A run now binds each default it relies on as it starts,
refuses a name with two defaults, and deletes nothing while any name but an open one is
free.

**[Fact]** Four things are kept apart here, as SEMANTICS §10 and §15 keep them:

| | what it says | when |
|---|---|---|
| `Runs(...)`, `crossings`, `between` | what the *declarations* allow | of any runs, before one starts |
| `Written.evidence`, `cleared` | a *check* passed, of one path | at that moment, once |
| a held object | nothing here: no run holds a file open or locks it | |
| continuing validity | nothing here: a cleared path may be made again at once | |

## 3. wikidata-pq's split

`bench/wikidata_pq_steps.py` declares three steps, and `tests/runs_wikidata_pq_test.py` checks
the answers below.

- `WRITE`: threads run `write_chunk` at once, one for each chunk. Scholarly works and the
  rest go to two sets. Either part may be empty, and each has up to eleven files beside it.
- `COLLECT`: one thread, in chunk order, logs each chunk, moves its parts to the next number
  of each set and appends to that set's `manifest.jsonl`.
- `KEEP`: `keep_as_hub_copy`, which replaces a partition's files.

**[Fact]** What wend says of two runs, from the paths alone:

| two runs | answer |
|---|---|
| `WRITE`, chunks differ | apart, but for `claims_refs/{rows}-{first}-{last}.parquet` |
| the same, and their first entities differ | apart |
| `COLLECT`, chunks differ | the two manifests and the log: always meet. The numbered files: may meet |
| the same, and each set's numbers differ | the two manifests and the log: always meet |
| `WRITE` one chunk, `COLLECT` another | apart |
| `WRITE` and `COLLECT` one chunk | meet |
| `KEEP`, keys differ | apart |

**Main and scholar outputs.** The two parts are optional outputs of one run. Each empty part
is a file not written, and nothing has to be bound for it.

**Stale parts.** `write_chunk` and `keep_as_hub_copy` each delete what an earlier run left
with code of their own. `replace` is accepted for all of their outputs but one.

**The one name without its key.** `claims_refs/` names a file by its rows and its first and
last entity, not by its chunk. So a rerun on changed data leaves the old file, `replace` is
refused for it, and two chunks are apart only because no entity is in both: a fact about the
data that `Differ("first")` states and wend cannot check. wikidata-pq expects a stray file
there: when the rows do not add up it reads the claims again, which is slower and right.

**The serial writer.** No constraint on the names separates two appends to one manifest, so
"one thread collects" is an assumption about how the pipeline runs. wend finds where it is
needed, and does not show that it holds. The numbers are a second assumption: that no two
chunks get one. With it the moved files are apart, and only the manifests need the thread.

**[Fact]** Outside what paths can say: that a line follows every earlier chunk's, that a
number counts the parts before it, and that a reader following `manifest.jsonl` sees whole
lines.

## 4. Held against its code

`bench/runs_wikidata_pq.py CHECKOUT` runs wikidata-pq's own functions on made-up entities
in a temporary directory (13 s).

**[Measured]** *Every file touched is declared.* `dump.split` ran under strace on five
chunks. It was killed with all five written and two collected, then run again on a dump
whose last three chunks had changed: one gained a part, one lost its scholarly part, one
kept its claims as JSON. Every file any thread made, wrote, renamed or deleted under the
release (626 calls, those of the Rust and Arrow threads included) is a declared path. Each
that names a chunk names one a worker was on at that moment. Only the collecting thread
touched a manifest, and no set gave a number twice. Leaving one declaration out makes the
check fail.

**[Measured]** *The rerun ends as a clean split does.* All 95 files are byte for byte those of
a split of the same dump that was never killed. Four more are left, all in `claims_refs/`.

**[Measured]** *`replace` deletes what their code deletes.* `Runs.enter`, given the same new
files over a copy of the same old ones, left the same tree in five cases, and cleared the
same files: 10, 10, 1 and 10 for `write_chunk`, 3 for `keep_as_hub_copy`.

**[Fact]** This is one trace of one schedule for each run. It shows that the declarations
cover what that code did, not that they cover all it can do. `route`, which tidies up after
the split, and the Hub's uploads and deletions are not covered.

## 5. What the pipeline showed is missing

- **[Open]** A temporary name of an open output cannot be declared. Closed temporaries are
  declared as paths `Absent` after the run, which also hides that they are made. The bench
  allows for `claims_refs/*.tmp` by hand.
- **[Open]** `EffectGraph` leaves `data/{table}/…` against `data/manifest.jsonl` `"unknown"`,
  as two files that may be made below one missing directory, though `data` is given as
  existing and `table` has `choices`. The rule compares the two segments without reading
  the choices, which `relate` with `builtin_values=True` does. A fix belongs in the core.
- **[Open]** A deletion by `replace` is not among the step's declared effects: it reads
  `create`. It crosses no other run of the step, by the condition above. A step that reads the
  output should run after, as for any write, but `obligations` does not know that a file
  may go.

## 6. The public form

**[Definition]** Settled by the maintainer: comparing two runs is a function of its own,
`relate_runs(a, b, *constraints)`, beside `relate`. `relate` ties every name by default, and
`relate_runs` frees every name not mentioned, so one function would give a name left out two
meanings. `relate` keeps its signature and its modes. `relate_runs` stays experimental until
it is moved to the public API. The public form of `Runs` is not settled.

# 2026-12-27: `wend.history`, from the converged successor

This continues [the converged successor](2026-12-27-wend-successor.md)
(`research/wend-successor-2026-12-27` at `6b397021be`). It says what was taken from that branch,
what was changed or left there, what two independent reviews found, and what is recommended for a
release. The module is proposed in #185, and nothing here is released.

Labels: **[Fact]**, run or read here; **[Decision]**; **[Limit]**; **[Open]**, for the owner to settle.

## Current State

### What went to master first

- **[Fact]** #183 (`af0031f`): `EffectGraph` relates only paths whose literal directories do not
  part. A 144-step taxi graph takes 0.10 s where it took 2.8 s. On 9,000 generated relations four
  verdicts differ from 0.6.1's, all from `"unknown"` to `"sometimes"`.
- **[Fact]** #184 (`0060586`): `Tree.lenses`, `Tree.validate(inspect_stray=True)`, and the values and
  expression of each `Problem`. The branch's version broke `asdict` and pickling of a `Problem`;
  that was corrected first.

### Why a new module

Two failures were built from the real jobs and run against wend 0.6.1 from PyPI
(`python examples/rerun_taxi.py released`, `python examples/rerun_wikidata.py released`):

| the job is run again and | what 0.6.1 can say | what is wrong |
|---|---|---|
| a corrected taxi file no longer has January trips | the runs never write one path; the tree has no problems | last week's part is counted: 4 trips, not 3 |
| the taxi inputs have been deleted since | the ledger has one changed input for every part, good or left over | nothing tells them apart |
| a Wikidata chunk is routed again from the same bytes, and has no labels this time | no changed input, no problem in the tree | the first attempt's labels table would be moved with the rest |
| a join leaves out a chunk | every condition holds | the product looks whole |

Each needs a fact that no path, condition or digest holds: *which files one run made, and that these
are all*. With `recorded`, each is refused, and the job then ends with the right files.

**[Fact]** In lmmx/wikidata-pq at `afd6549` leftovers are cleared by hand in four places (`dump.py`
near 1027 and 1058, `fused.py` 217 and 238), and `_move_part` moves whatever is there. With
`WIKIDATA_SPLIT_TERMS=json`, `write_one_file` returns before it clears old files. This was read and
not run.

### What it is

`Runs` declares how runs differ and what each finds. A `Run` names its files. It ends with a
`Receipt`, or none. A `History` orders the runs, and gives a `Standing` for one receipt and a `Whole`
for a set. The rules are SEMANTICS.md §16, and the guide is `guides/reruns.md`.

The four questions that the work was to settle:

- **Identity.** A run is its declaration and the paths its values render. `1` and `"1"` are one run
  where they name one file. A root is not a reason for runs to differ.
- **Scoped manifests.** `gather(runs, port, of=…)` is about one path of the step, for the runs that
  the caller lists. It asks nothing of the step's other outputs.
- **Partial outputs.** A run that raises, or is killed, has no receipt, and what it may have written
  is in doubt until a run of the same key succeeds. A partial *input* is declared, and what was made
  from it is never gathered, unless the run took every file of a `Whole`.
- **Durable history.** One line, forced to the disk, before a body starts and one after it ends. One
  process at a time. What cannot be understood is refused.

External writers are an assumption, named in every answer. `gather` and `resting_on` look at the
files again, so they find most changes from outside. `since` looks at nothing.

### What was changed from the branch

- **[Decision]** Left out: `Crossings`, `crossings()` and `retry()` (`relate_runs` in 0.6.1 answers
  them), `Receipt.record`, and stores other than the local disk.
- **[Decision]** Its scalable `History` was integrated, not written again beside it. Asking of a file
  and of what is below a directory are now two indexes, as one of them made `gather` quadratic.
- **[Fact]** 2,000 runs: 0.6 ms to enter (1.4 ms kept in a file), 0.19 s to gather all 2,000 keys'
  products, 0.35 s to open the file (`bench/scale_history.py`).
- **[Decision]** An input may be deleted only once everything made from it was read on the way to what
  the deletion rests on. The branch asked only that the input had been read. A source split into
  January and March could then be deleted when January was done, which goes against the rule that
  partial use must never justify a purge.

### What the reviews found

The first reviewer had the code and rules, and found 14 defects. The second had the guide before
anything else, then the code, and found 7:

| | found | now |
|---|---|---|
| critical | names written from `type=date` do not read back, so a search found none, and an old file passed as *produced* and a set of none as whole | such a family is refused when declared, and such a value when named |
| high | `History.open` on another file cut or replaced it | a file is not touched until it has been read as a history |
| high | an input was deletable when only some of its products were used | the rule above |
| medium | `resting_on=[]` allowed any deletion | refused |
| medium | a step that also reads the file was free to delete it | only if it makes something |
| medium | a deletion cut off halfway put later products of that key in doubt for good | a failed run can only hide files of a family that was searched |
| low | a line of the log could end the run before the first | refused |

Its reading of the guide changed the guide more than the defects did: the case where wend does *not*
look, and the run succeeds with the leftover, was there in half a sentence.

### How it was checked

- **[Fact]** The whole suite passes: 1,964 tests, 125 of them of this module.
- **[Fact]** `tests/history_fuzz_test.py` plays jobs on a real disk, with kills, overlaps and changes
  from outside, and compares every claim with what is known to have been written: 1,540 worlds of the
  last two forms, none wrong. More changes from outside showed two worlds that looked wrong. The
  fault was in the comparison, which held a file against a run that had vouched for it with `keep`.
- **[Fact]** `tests/history_rules_test.py` is the rules written again without wend, and recorded runs are
  replayed on it.
- **[Fact]** The module was broken on purpose 42 ways after the first review and 15 after the second.
  The tests now catch all of them but one, which changes no behaviour.
- **[Fact]** The second reviewer killed the process 258 times at random and compared 485 wholes with the
  files: none wrong. That was before its other findings were fixed.
- **[Fact]** Pyright and ty reject the 31 marked misuses of `experiments/typed_core/receipts.py`, and
  nothing else in it.

## Missing

- **[Limit]** The Lean proofs on the research branch are of an earlier form. R7.5 has changed, and R4's
  *taken*, R7.6, R8 and R9 were never in them. What is claimed of those is tested, not proved.
- **[Limit]** Not tried: macOS, a disk that ignores case, network disks, a real power loss.
- **[Limit]** A key whose input is withdrawn after a failed run is settled only by running it on an empty
  input. The log is never shortened. `touch` passes for a write.
- **[Limit]** An output whose name lacks the key is not searched, and the run succeeds. `Runs.owns`
  tells, and nothing warns.

## Release recommendation

**Release what is on master as 0.7.0 when convenient, and `wend.history` with it only if the three
questions below are settled.** Everything on master since 0.6.1 adds to the API or corrects it,
and MIGRATING.md has two rows, neither of which needs a change in ordinary code. Neither part waits
for the other. If the questions take time, 0.7.0 can go without the module and 0.8.0 can bring it.

No existing code has to change for `wend.history`: it is a new module that nothing imports.

- **[Open]** *May a kept file count towards a whole?* Now it does, on the run's word, even where the file
  was left by a run that failed. The stricter choice is that `gather` refuses a kept file unless the
  history has it from a run that succeeded. That is safer, and a job that adopts wend with files
  already on disk would have to make them all again.
- **[Open]** *Should a name that lacks the key be refused?* Now it is allowed and the run's receipt
  says that it did not look. Refusing would stop a silent leftover, and also stop shared files such
  as manifests unless they are declared so.
- **[Open]** *Is the log's format a promise?* Now a changed declaration or a later version may
  refuse an old file, and the answer is to start again. If histories are to last for years, the
  format needs a version policy before it is released.

#169 and #145 are superseded by this (#185). #148 is separate and still conflicts with master.

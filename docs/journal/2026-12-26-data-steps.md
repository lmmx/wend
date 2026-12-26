# 2026-12-26: Steps whose files only the data decides

Six research branches were pushed as checkpoints on 2026-12-26, each with a prototype of
1,200 to 3,000 lines: `dependent-key-families` (316f592d), `whole-step-evidence` (5da13094),
`data-dependent-outcomes` (2aa51e69), `dynamic-invalidation` (305f49ce),
`quantified-disjointness` (0d4f2b43) and `resumable-parallel-semantics` (db0a21e7). This entry
takes what holds in the first five into one model, `wend._experimental.data_steps`, of about
1,300 lines. No prototype is merged, no core module changes, and nothing here is in the wheel.
The branches are kept as they were pushed.

Revised the same day on three decisions of Louis's, which are marked **[Decided]**, and then after an
adversarial review in two passes, whose findings are in §3. The rules are in `experiments/data_steps/semantics.md`,
as R1 to R7 and what follows from them, T1 to T7.

Labels: **[Decided]**, **[Definition]**, **[Fact]**, **[Refuted]**, **[Measured]**, **[Open]**, **[Proposal]**.

## 1. The model

**[Definition]** `Runs(step, key=, open=, optional=, partial=)` says what each parameter of a `Step` is
across its runs: a *key* tells two runs apart, an *open* one is found by a run from its data,
and the rest are shared. A path with an open parameter names any number of files in one run,
none included; an `optional` path names one or none.

```python
split = Runs(
    Step(src=raw, out=trips),
    key=["service", "file_year", "file_month"],
    open=["year", "month"],
)
history = History()
with split.enter(source, history=history) as run:
    for (y, m), rows in by_month(run[raw]):
        write(rows, run.at(trips, year=y, month=m))
run.receipt.all(trips)  # every file, and how it came to be there
history.gather(split, trips, of=sources)  # a Whole: all the files of these runs
```

**[Definition]** Five kinds of statement, each with its own type. None is ever made into another:

| kind | says | given by | rests on |
|---|---|---|---|
| static | what any two runs may do to each other, for every key | `Runs.crossings`, `Runs.retry`: `Crossings` | its `assumptions`: builtin values, declared effects, lexical identity, and any promise about the data that settled something |
| observation | what one path was, at one time | `Checked`, `Confirmed` | nothing; it says nothing of later |
| receipt | that a whole run succeeded, every file it named, and how each ended | `Run.receipt`: `Receipt`, of `Produced`, `Retained`, `Unverified`, `Observed` | the checks at the exit, and its `assumptions` |
| standing | whether what a receipt says is still so | `History.since`: `Standing` | closed world, declared effects, effects end with the run, lexical identity, builtin values |
| whole | that many runs together made every file there is of a path | `History.gather`: `Whole` | the same, and that the runs given are all there are |

**[Decided]** *Produced, retained, unverified.* An output that is as it was found is refused, unless
the run says `keep`. An output is `Produced` only if a difference shows it: it was not there, or its
inode, size or mtime is another, and no other run that was open meanwhile may have written it. That
it exists, that its time is recent, and that only its ctime moved show nothing: it is `Unverified`,
and says why. `keep` declares what the run means to do. With a file that is seen not to have
changed, it gives `Retained`, which says nothing of the contents. A file that a step may write but
does not say it makes, and one written in place, are outputs too. Left alone and not kept, they
are `Unverified`. A path that declares nothing that is done there is refused by `Runs`.

**[Decided]** *A family that is read is read whole.* Every file that is there under an open path that
the run reads has to be named, at the entry and at the exit, whether or not other runs read it too
or this one deletes it. A step that takes a
sample declares the path `partial`. Its receipts then list the path in `unsearched`, `Receipt.all`
refuses it, and `gather` refuses every output of such a run, and of any run that read what it wrote,
so that nothing is purged on its word. A directory that cannot be read, or a link to one that is not there, raises `IndeterminateError`,
on the disk and on a store. A
filesystem of the caller's own, which the protocol lets list such a directory as empty, gives
`unsearched`.

**[Decided]** *A receipt is a record.* It is frozen, and is the one its run was given. A later run
that may have changed its files puts its `Standing` in doubt for good. Looking again gives a
`Confirmed`, which is an observation and nothing more. Only another run gives another receipt,
and what that run kept is `Retained` in it, not `Produced`.

**[Definition]** *The exit.* A run is sealed when its body ends and
1. each file it named is as its port `ensures`, all looked up at the exit;
2. no output is as it was found, unless it is kept, and no kept one has changed;
3. nothing it only reads changed since the run named it;
4. no file it did not name is on disk under the names it *owns* (those from which its key can be
   read back, by `relate_runs`), or in a family it only reads; and none that was in a family it
   reads at the entry went unnamed. Paths not looked through are in `Receipt.unsearched`.

Otherwise it is *aborted*: no receipt, and all that its step declares it may change counts as
changed. A run refused at its entry changed nothing.

**[Definition]** *Standing.* A run may interfere with a receipt if it was not over when the
receipt's checks began, whether it succeeded or not. It is a doubt if a path it declares it
changes may touch one the receipt speaks of: for a path the run looked through, any file under
that name, there or not. `gather` takes the runs that make up a whole from the caller, and refuses
if one was not entered, is open, aborted or in doubt, may have left files out, or has one
unverified. It also refuses if an input was written since, as when a rerun of `partition` adds
to a month already compacted. That an input was deleted since takes nothing from an output.
Then it goes back through the history. What each run read, or added to, must have been written by a run that
left nothing out and vouches for it, and not have been left by one that failed. A file from before
the history is taken as given, and a kept one at its word.

## 2. What each checkpoint gave

| branch | taken | left out, and why |
|---|---|---|
| dependent-key-families | keys found by a run; a later step takes only what was found; a listing held against what was named | `Pack`, `Barrier`, `KeyToken` and codecs: bindings of the path expression are the keys |
| whole-step-evidence | one receipt, after all checks; a stale file refused | five kinds of port, `resolve`, SHA-256: an optional file not named has to be absent, so no ending can be forgotten, and a difference between two lookups shows a rewrite |
| data-dependent-outcomes | an abort has effects; what a stopped attempt breaks (`retry`) | the term algebra: no pipeline here needs a composed summary |
| dynamic-invalidation | runs in order, and doubts scoped by declared paths | beliefs, brackets, platform models: a receipt is dated by its run |
| quantified-disjointness | one answer for all keys settles most pairs of a history; assumptions named where used | the solver, `Functional`, `Implies`: given `Differ` of the key, an implication from it is a second `Differ` |
| resumable-parallel-semantics | nothing yet | the trace auditor and the write-ahead log are a later layer |

**[Fact]** `{table}/chunk_{chunk}.{ext}` with `table` and `ext` open is all that the JSON fallback
needs. Which forms a table has is found, and one left in the other form is on disk and not named.

## 3. Refuted

All 132 tests of the six branches pass. These claims failed when attacked from outside them:

- **[Refuted]** `CausalLedger.record` refuses stale evidence (dynamic-invalidation §2.1). It
  checks the bracket and not when the evidence was made. Evidence taken before a declared
  delete, given a bracket opened after it, is held valid while the file is gone.
- **[Refuted]** `purge_safe` (dependent-key-families §2). With January's run sealed and February's
  aborted after it wrote a trip of January, `fan_in` over what sealed gives a
  `ReconciledBarrier`, and `purge_safe` answers `True`. No listed assumption says that a run is
  missing. Hence `gather(..., of=)`.
- **[Refuted]** A receipt means that nothing else was written (whole-step-evidence). A body that
  writes a file and does not name it is sealed with `unlisted_reports == {}`; the scan is opt-in.

The same attack found nothing wrong in quantified-disjointness: 0 of 116 `"never"` answers, on
360 generated pairs, against every binding of small mixed domains.

**[Refuted]** Drafts of this model:
- *A last change after the run started shows that the run wrote the file.* A chmod moves ctime, and
  under a clock that runs ahead every file looks new. The entry now looks at every file under the names the run owns,
  which serves code that says only afterwards what it wrote, as wikidata-pq's `write_chunk` does.
- *Two lookups alike mean no write.* Kernels stamp files with a clock that ticks every 1 to 10 ms,
  and some filesystems keep whole seconds. A file as recent as that is `"unknown"`.
- *A file that changed while the run was open was changed by it.* An overlapping run, aborted or
  not, may have written it. The random worlds found the same of inputs: one rewritten within a
  tick, by a run that ended before this one, was taken for unread. It is now `Unverified`.
- *A listing is what is there.* `glob` reads a directory it cannot open as empty, `find` of fsspec
  leaves out what fails, and a store's client may answer from a listing it kept. The exit now
  lists strictly, and afresh.
- *An output that stands is up to date.* `gather` asked only about the output, and would have let
  `purge` delete a raw file whose rows were partitioned again after the month was compacted.
- *A later run of another key doubts every receipt whose name it might share.* wikidata-pq's
  `claims_refs/` names no chunk, so every chunk doubted every other. For names a run does not
  own, only the files it named are compared.

**[Refuted]** Found by the adversarial review of PR 169, each now a test:
- *A file absent when it is named was made.* It may be set aside and put back. What the entry saw
  now counts, and a shared path is listed at the entry too.
- *A family that a run deletes needs no count.* A file deleted unread left no trace.
- *A link to a directory that is not there is an empty family*, as where a disk is not mounted.
- *A directory shows what is written in it.* It shows entries that come and go, and no more.
- *A change that a run saw is its own*, of a file written in place or deleted. The ledger was told
  so too.
- *A check before a step is enough.* The taxi `purge` and the wikidata move now ask again once they
  are entered, and take no doubt but their own.
- *What a sample made is refused, so the sample is contained.* The next step's output was whole.
- *No runs make up an empty whole*, on which January was purged. `gather` refuses an empty `of`.
- *`of` can be read as it is answered.* The runs that it makes meanwhile changed the answer.
- *The keys `1` and `1.0` are one.* They are one for `Differ`, and name two files.
- *The assumptions were all named.* The clock, and times set by hand, were not.

**[Refuted]** Found by its second pass, each now a test:
- *A run is asked about once.* A run made one file and left another `Unverified`. A step that read both
  was whole if the good one was looked at first: 130 false wholes in the reviewer's 600 seeds, and
  none in them now. The rules had the same fault, so replaying wend against them could not show it.
  The worlds had no step that reads two outputs of one run, and now have.
- *Only a declared input is one.* What a run appended to a half-written file, by a path declared only
  as `Writable` or `Creatable`, was `Produced`, and whole.
- *A path that declares nothing may have any effect*, and is safe for that. Its run was sealed and
  nothing was said of the path. It is refused when the `Runs` is made.

**[Refuted]** Found by the random worlds, once they had those moves in them: *a run that failed
matters only once it is over.* A run read a file that another was still writing, which failed later.
What was made from it was refused, and what was made from that was not.

**[Fact]** `EffectGraph.obligations` takes `out/{part}.csv` with `ensures(Exists)` as making
`out/`, and discharges a later step that needs it. A run that finds no file leaves none. SEMANTICS
§15.6 speaks of bindings, and that run is not one, so the graph has no way to say it. Nothing in
this model reads facts from a graph.

**[Fact]** #165 reviewed the six checkpoints against the core, and found no fault in it
(`2026-12-26-research-integration.md` §5). Two of its findings are of declarations that say too
little, and a run holds both against the disk. A step that rewrites a file it declares only as
`requires(File, Exists).ensures(File, Exists)` reads as one that changes nothing: its run is
refused, since a file that it only reads changed. An optional output whose ending nobody named is
found on disk and refused. All that is measured here is on #165's `relate_runs`.

## 4. The two pipelines

**[Measured]** *NYC taxi* (`experiments/data_steps/taxi_lake.py`). On TLC's green files for January
to March 2024: six months found, three of them with no raw file, and 56,555, 53,578 and 57,447
trips in the three that have one, as the 0.6.0 demonstration counted. `compact` has to
read every file of a month there is, and `purge` is given a `Whole`. With `compact` declared
`partial`, no raw file is purged. The month-by-month loop that lost trips is refused twice:
`gather` names the partitions not yet run, and a month compacted too early is in doubt once
February's file is partitioned, and is then refused to `purge`.

**[Measured]** *Wikidata* (`experiments/data_steps/wikidata_split.py`), on wikidata-pq's own
`write_chunk` and `_move_part` at 19d923e. All 16 reruns of a chunk over {main, scholarly, both,
both with a claim that does not fit} are sealed with what the code reports, and a four-chunk
pipeline is written and moved. The static answers:

| two runs | answer |
|---|---|
| two chunks written | may write one `claims_refs/` file |
| the same, promised that no two start at one entity | apart, with `Differ('first', 'fk')` among the assumptions |
| two chunks moved, promised different numbers | only through each set's manifest |
| one written, another moved | apart |

A stand-in of the same shape runs in the tests. There, a move stopped before each of its renames is
finished by a second attempt with the same files, and with the code's deletions stopped, a
rerun that leaves a stale file is refused in each of the three kinds tried.

## 5. How it was tested

- **[Measured]** *Random traces.* Overlapping runs of six steps, which lie about what they wrote,
  keep, sample, fail or stay open, against a model of the files that shares no code with wend and
  knows who wrote each. In 600 traces: 5,487 receipts, 3,931 files
  produced, 266 retained and 130,240 answers that a receipt still stands, none false. With a
  writer the history does not know of, false answers appear, so the closed world is needed.
- **[Measured]** *The rules alone.* `model.py` holds T1 to T7 against random worlds of thirteen steps, with
  clocks of 1 ns, 4 ms and 1 s, looks that fail, files set aside and put back, directories, and
  writes in place: in 20,000, 634,578 answers that a receipt stands, 33,344 files produced,
  2,811 retained and 143,659 wholes, none false. Half of the worlds have few runs at a time, on the
  same files: without that, two broken rules were not caught. Without the closed world, without effects ending
  with the run, or without declared effects, there are false ones.
- **[Measured]** *wend against the rules.* In 300 traces of runs on the disk, all 49,006 verdicts
  (exits, standings and wholes) are what the rules give. Twelve such traces are in `traces.jsonl`.
- **[Measured]** *Broken rules.* 77 changes to the source, 27 to the rules, and 5 replaced while the
  traces run: all caught. Some of them only after a test or a claim was added for them.
- **[Measured]** *`retry`.* Every pair of small port declarations, stopped after every order of every
  subset of their changes: no refused second entry without a link.
- **[Measured]** *Types.* Pyright 1.1.414 and ty 1.5.0 reject all 32 marked misuses and nothing else
  (`experiments/typed_core/data_steps.py`, now in CI). Among them: evidence of entry used as
  evidence of exit, a run used as its receipt, a kept or unverified file
  used as one produced, and a receipt used as a whole.
- **[Measured]** *Cost.* 144 runs of two files each: 0.44 s to enter, write and seal, 0.10 s to
  gather, and 0.11 s to ask what stands of all of them. 288 runs: 0.85, 0.36 and 0.41 s.

## 6. What it does not say

- That a file's *content* is right or complete, or that a kept one is up to date. That a run and not
  another writer made a file rests on the closed world.
- That a run read all that is in a directory which it takes as one input. A family with an open name
  says that.
- That an output is up to date more than one step back: each step is asked in its turn, as
  `purge` asks for `compact` and for `partition`.
- That a run which found nothing looked properly. A body that names no output and leaves none is
  sealed, and what it found is nothing.
- That nothing is missing upstream. A step that reads a family reads what is there. If a run that should
  have added to it failed before it wrote, or a file of it was deleted, the step's output is still
  whole. Gathering the step before, for every key, shows it, as `purge` does.
- That a path which says it makes a file did not add to one instead. With `ensures(File, Exists)` alone,
  what was there before is taken as replaced.
- That nothing starts between the last check and the act that rests on it, as a deletion.
- That two paths are two files. `data` and `/abs/data` are two. A symlinked directory is looked into, and a file reached by a
  second name counts as not named; hard links and bind mounts are not seen.
- That a file system's clock is this machine's. A tick is allowed for. On one that runs further
  behind, a rewrite in the same tick as the lookup before it could be missed. One that runs ahead
  gives `Unverified`.
- That an output was written, where someone sets its times by hand: a `touch` looks like a write.
- On a store, that a file was left alone: what is kept there is `Unverified`, so `gather` refuses it.
  Listing is by directory there, which costs more requests than `glob` makes.
- Anything of a run in another process, or after a restart: `History` is in memory.

## 7. Open, for review

- **[Proposal]** Two public names to learn, `Runs` and `History`, and the values they give. They
  would replace `_experimental.runs.Runs` and `_experimental.steps`, whose tests and benchmarks
  still use them.
- **[Open]** The independent Lean model is in no branch of this repository. `semantics.md` and
  `traces.jsonl` are what it can be held against. Nothing here has been checked in Lean.
- **[Open]** Outputs on a store that a run keeps can never be gathered. Trusting an ETag would do,
  and would be one more assumption to name.

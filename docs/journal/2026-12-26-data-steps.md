# 2026-12-26: Steps whose files only the data decides

Six research branches were pushed as checkpoints on 2026-12-26, each with a prototype of
1,200 to 3,000 lines: `dependent-key-families` (316f592d), `whole-step-evidence` (5da13094),
`data-dependent-outcomes` (2aa51e69), `dynamic-invalidation` (305f49ce),
`quantified-disjointness` (0d4f2b43) and `resumable-parallel-semantics` (db0a21e7). This entry
takes what holds in the first five into one model, `wend._experimental.data_steps`, of about
800 lines. No prototype is merged, no core module changes, and nothing here is in the wheel.
The branches are kept as they were pushed.

Labels: **[Definition]**, **[Fact]**, **[Refuted]**, **[Measured]**, **[Open]**, **[Proposal]**.

## 1. The model

**[Definition]** `Runs(step, key=, open=, optional=)` says what each parameter of a `Step` is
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
run.receipt.all(trips)  # an Outcome for each file
history.gather(split, trips, of=sources)  # all the files of these runs, or an error
```

**[Definition]** Four kinds of statement, each with its own type. None is ever made into another:

| kind | says | given by | rests on |
|---|---|---|---|
| static | what any two runs may do to each other, for every key | `Runs.crossings`, `Runs.retry`: `Crossings` | its `assumptions`: builtin values, declared effects, lexical identity, and any promise about the data that settled something |
| observation | what one path was, at one time | `Checked`, `Confirmed` | nothing; it says nothing of later |
| receipt | that a whole run succeeded, and every file it named | `Run.receipt`: `Receipt` | the checks at the exit, and a complete listing |
| standing | which runs may have changed a receipt's files since | `History.since`, `History.gather` | closed world, declared effects, lexical identity, builtin values |

**[Definition]** *The exit.* A run is sealed when its body ends and
1. each file it named is as its port `ensures`, all looked up at the exit;
2. each file it makes changed since the run started, unless it says `keep`;
3. nothing it only reads changed since the run named it;
4. no file it did not name is on disk under the names it *owns*: those from which its key can be
   read back, by `relate_runs`. Paths it does not own are in `Receipt.unsearched`.

Otherwise it is *aborted*: no receipt, and all that its step declares it may change counts as
changed. A run refused at its entry changed nothing.

**[Definition]** *Standing.* A run may interfere with a receipt if it was not over when the
receipt's checks began, whether it succeeded or not. It is a doubt if a path it declares it
changes may touch one the receipt speaks of: for a name the run owns, any file under that name,
there or not. `gather` takes the runs that make up a whole from the caller, and refuses if one
was not entered, is open, aborted, or in doubt.

## 2. What each checkpoint gave

| branch | taken | left out, and why |
|---|---|---|
| dependent-key-families | keys found by a run; a later step takes only what was found; a listing held against what was named | `Pack`, `Barrier`, `KeyToken` and codecs: bindings of the path expression are the keys |
| whole-step-evidence | one receipt, after all checks; a stale file refused | five kinds of port, `resolve`, SHA-256: an optional file not named has to be absent, so no ending can be forgotten, and the inode's change time shows a rewrite |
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
- *Compare each file with how it was when it was named.* wikidata-pq's `write_chunk` says what it
  wrote only afterwards, so each rewritten file looked untouched. The time of its last change is
  now held against the start of the run.
- *Two lookups alike mean no write.* Kernels stamp files with a clock that ticks every 1 to 10 ms.
  A last change within 20 ms before the run started is `"unknown"`, and is not refused.
- *A later run of another key doubts every receipt whose name it might share.* wikidata-pq's
  `claims_refs/` names no chunk, so every chunk doubted every other. For names a run does not
  own, only the files it named are compared.

**[Fact]** `EffectGraph.obligations` takes `out/{part}.csv` with `ensures(Exists)` as making
`out/`, and discharges a later step that needs it. A run that finds no file leaves none. SEMANTICS
§15.6 speaks of bindings, and that run is not one, so the graph has no way to say it. Nothing in
this model reads facts from a graph.

## 4. The two pipelines

**[Measured]** *NYC taxi* (`experiments/data_steps/taxi_lake.py`). On TLC's green files for January
to March 2024: six months found, three of them with no raw file, and 56,555, 53,578 and 57,447
trips in the three that have one, as the 0.6.0 demonstration counted. `compact` takes its files
from `gather`, and `purge` deletes a raw file only when every month it fed is compacted and still
stands. The month-by-month loop that lost trips is refused twice: `gather` names the partitions
not yet run, and a month compacted too early is in doubt once February's is.

**[Measured]** *Wikidata* (`experiments/data_steps/wikidata_split.py`), on wikidata-pq's own
`write_chunk` and `_move_part` at 19d923e. All 16 reruns of a chunk over {main, scholarly, both,
both with a claim that does not fit} are sealed with what the code reports, and a four-chunk
pipeline is written and moved. The static answers:

| two runs | answer |
|---|---|
| two chunks written | may write one `claims_refs/` file |
| the same, promised that no two start at one entity | apart, with `Differ('first', 'fk')` among the assumptions |
| two chunks moved, promised different numbers | only through each set's manifest and the directory it shares |
| one written, another moved | apart |

A stand-in of the same shape runs in the tests. There, a move stopped before each of its renames is
finished by a second attempt with the same files, and with the code's deletions stopped, a
rerun that leaves a stale file is refused in each of the three kinds tried.

## 5. How it was tested

- **[Measured]** *Random traces.* Overlapping runs of five steps, which lie about what they wrote,
  fail or stay open, against a model of the files that shares no code with wend. In 600 traces:
  2,802 receipts and 36,485 answers that a receipt still stands, none false. With a writer the
  history does not know of, false answers appear, so the closed world is needed.
- **[Measured]** *Broken rules.* 21 changes to the source and 5 rules replaced while the traces run:
  all caught. One (a port with no declared effect) was caught only after a test was added.
- **[Measured]** *`retry`.* Every pair of small port declarations, stopped after every order of every
  subset of their changes: no refused second entry without a link.
- **[Measured]** *Types.* Pyright 1.1.414 and ty 1.5.0 reject all 18 marked misuses and nothing else
  (`experiments/typed_core/data_steps.py`, now in CI). Among them: evidence of entry used as
  evidence of exit, a run used as its receipt, and a static answer used as evidence.
- **[Measured]** *Cost.* 144 runs of two files each: 0.17 s to enter, write and seal, 0.04 s to
  gather, and 0.07 s to ask what stands of all of them. 288 runs: 0.47, 0.16 and 0.31 s.

## 6. What it does not say

- That a file's *content* is right, or complete, or that the run and not another writer made it.
- That two paths are two files. A symlinked directory is looked into, and a file reached by a
  second name counts as not named; hard links and bind mounts are not seen.
- Anything of a directory that cannot be read: a listing leaves it out.
- That a file system's clock is this machine's. On one that runs behind, a fresh write can be
  taken for stale.
- On an fsspec store, whether a file that was there was written: its change is `"unknown"`.
- Anything of a run in another process, or after a restart: `History` is in memory.

## 7. Open, for review

- **[Proposal]** Two public names to learn, `Runs` and `History`, and the values they give: `Run`,
  `Receipt`, `Outcome`, `Crossings`, `Doubt`, and one error. They would replace
  `_experimental.runs.Runs` and `_experimental.steps`, whose tests and benchmarks still use them.
- **[Open]** A run whose file was there and is up to date must say `keep`. The alternative is to
  seal it and only report `"unchanged"`, which lets a stale file through unless it is looked at.
- **[Open]** A receipt in doubt is settled only by another run of its key. Looking again would show
  that the files are there, not that they are the ones this run wrote.
- **[Open]** An open path that is only read is searched too, so `compact` refuses a file it did not
  read. That is right where a step takes all of a directory, and strict where it takes a sample.

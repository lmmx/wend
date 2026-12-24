# 2026-12-24: The evidence of a whole step

`2026-12-24-guarantees.md` §4 gave a step typed evidence by port, for steps whose files are all
known when they start. This entry extends it to steps whose files only the data decides: an
output that may turn out empty, and one file for each value met. It is
`wend._experimental.steps`, built on `Step.bind` (#138). Nothing in the core changes.

Labels: **[Fact]**, **[Measured]**, **[Refuted]**, **[Interpretation]**, **[Proposal]**.

## 1. The form

```python
part = layout.requires(Creatable)                          # the port: true either way
made, gone = part.ensures(File, Exists), part.ensures(Absent)   # its two endings
tables = by_table.requires(Creatable).ensures(File, Exists)     # {table} is open
route = Step(src=src, part=part, tables=tables)

run = entered(route, {"root": root, "chunk": 3}, open=["table"])
load(run[src])                         # Checked[what src requires]
write(run.at(tables, table="claims"))  # Checked, of this one file, checked now
run.end(made if rows else gone)        # which ending: said here, checked at the exit
after = run.finish()                   # raises, or every file is confirmed

after.get(made)      # Confirmed[file, exists] | None
after.get(gone)      # Confirmed[absent] | None
after.all(tables)    # (({"table": "claims"}, Confirmed[file, exists]), ...)
```

`entered` binds what the run knows with `Step.bind`. Parameters left to the data are named in
`open`, so a forgotten binding is still an error. The four things SEMANTICS.md §10 and §15 keep
apart stay apart:

| | here |
|---|---|
| a declaration | the port, and each ending: expressions, before any run |
| a check event | `entered`, `at` and `finish`; `end` checks nothing and gives nothing |
| a held object | none: `Run` and `Held` do that, on Linux |
| continuing validity | none: evidence is of the moment it was made (§4) |

**[Interpretation]** No new static type is needed. An ending is the port ensuring more, so its
own type already says what its evidence carries, and `None` says "not so", never "absent".
Absence is an ending with evidence of its own.

## 2. How the port should declare it

**[Refuted]** *Both endings as two ports of the step.* A graph reads a step's ports as all of
them holding. With `made` and `gone` both declared, a later step that needs the path absent has
that obligation *discharged* by `gone`, though the file may be there; and a later reader and the
step form a cycle, since the reader must follow the write and precede the deletion
(`test_both_endings_as_two_ports_would_mislead_a_graph`).

**[Refuted]** *The usual ending as the port.* `Step(part=made)` settles a later step's `exists`,
which is false whenever the part was empty.

So the port declares what holds either way. Then the graph orders the steps and settles nothing
about the file, which is right. `end` refuses an ending that requires something else, or that
adds an effect the step does not declare. One exception is allowed: whoever declares that it may
write a file may leave it absent. The graph already forgets what it knew of a path that is
written.

**[Fact]** Hence a gap: `Step.effects` of such a port says `create`, not `delete`. There is no
way to declare "may delete" without promising absence. For files this loses nothing known, since
a write already orders or conflicts with every use of the path. For a directory a deletion also
reaches what is below, so an ending `Absent` of a directory is not covered.

## 3. What it was tried on

**[Measured] wikidata-pq's own code.** `experiments/steps/wikidata_pq.py` declares the routing of
a chunk as a `Step` and calls the real `write_chunk` on made-up entities: two optional parts
(`main`, `scholar`) and, for each part made, its built tables (`{table}` and `{ext}` open). Each
chunk is routed twice, as a rerun is, over all nine pairs of main only, scholar only and both. In
every case the exit check agrees with the entry the code returns (a part and 10 table files, or
absent), and `unlisted` finds nothing the attempt did not name. With the code's deletions stopped,
the exit check refuses the stale part both times. Not covered: a part whose claims or terms do
not fit and stay as JSON.

**[Measured] The same shape, stopped anywhere.** `tests/steps_test.py` has a small pipeline of
that shape. Each chunk goes to two optional parts, and one writer numbers the parts in chunk
order, moves each and then appends its line. It is stopped before and after every change it makes
to the disk, then run again: every resume ends with the same files and manifests as a run that
was never stopped. In another test four workers route the chunks and the single writer takes
their evidence in order.

**[Measured] Generated pipelines.** `pipelines.py` now also makes steps that write a file or
leave none, and steps that write one file or two. Over 180 pipelines (seeds 0 to 2), in Pyright
and ty alike: no value outside its type, 0 of 24,539 demands beyond the evidence accepted, 0 of
3,682 within it rejected. With only the steps writing, 0 of 1,647 obligations judged were wrong at
entry; with another writer, 185 of 1,186 were. Two new mutants (an ending reported whatever the
body said, and `at` typed as exit evidence) are caught, with the nine before. `lake.py` states 6
more misuses.

## 4. What stays conditional

- **That the body tells the truth about who wrote.** `finish` checks that the ending holds, not
  that this run made it so. A stale file passes as `made` if the body says `made`. `gone` cannot
  be claimed over a stale file.
- **That a file the body did not name is noticed.** `unlisted` finds what the port's expression
  covers when it is asked. It is a listing, not evidence, and `finish` does not call it.
- **That evidence still holds.** The single writer moves the parts the workers confirmed, so
  their evidence is false by the end, with its type unchanged. The writer's own step
  (`taken.ensures(Absent)`, `given.ensures(File, Exists)`) gives the evidence to write a line on.
- **Order and serial writing.** Nothing here says that lines go in chunk order or that one writer
  appends. A function can ask for the evidence of a part before it writes the line, and no more.
- **Which run.** Two chunks' evidence has one type; compare `evidence.path`. Whether two chunks'
  runs can collide is `relate`'s question (#140).

## 5. If it were to become public

**[Proposal]** `entered` would become a method of `Step`, beside `check`, since `Step.__call__`
yields a `dict[str, Path]` that callers use. `end`, `at`, `finish`, `get` and `all` come with it.
One choice is consequential and is left open: whether the step should be made to name an ending
for each port that ensures nothing. Today a forgotten `end` gives `None` for every ending, which
is honest but quiet.

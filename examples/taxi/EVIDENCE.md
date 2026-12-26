# Evidence for the launch, and what to fix first

Measured on 26 December 2026 with `wend` 0.6.0 from PyPI, CPython 3.14.6 and Polars 2.2.0, in one cloud
container. The project's 33 tests pass there, and the full run prints what it printed on 0.5.0.

## Verdict

**Lead with the plan, not the paths.** Building, parsing, moving and validating paths is
shorter and safer with wend, but a careful engineer gets the same answers from pathlib and
regexes. What the baseline could not do is say *before reading any data* that January's
compaction must wait for February's file, or that two runs may write one path.

The hazard is real. All eight TLC files checked (green and yellow, December 2023 to
March 2024) hold trips from another month. In the demo, a fixed file name leaves
January 2024 with 6 rows instead of 56,555, with no error.

## Against pathlib, regex and glob

`baseline.py` is written to be correct, not to lose: it validates by formatting each parsed
key again. The tests check that both versions render, parse and reject the same paths.

| | wend | pathlib and regex |
|---|---|---|
| Layout, parsing, discovery, moving, validation | 21 non-blank lines (`lake.py` up to the steps) | 67 (`baseline.py` up to `collisions`) |
| Places that spell each layout | 1 | 3: f-string, regex, glob |
| Wrong padding, month 13, unknown service, misfiled raw file | rejected | rejected, by the re-format check |
| Two runs writing one path | found from declarations, for any data | found only once every output path is known, so after reading every raw file |
| Which runs must wait | derived | known by the author, or missed |
| False alarms | yes: it orders runs that might meet, even if this data never does | none, for the data it read |
| Discovery, 10,080 files | 7 µs a file | 39 µs with the checks; 3 µs for a bare glob and regex |
| Dependency | wend, Python 3.14+ | none |

The 39 µs is the cost of this `pathlib` style. A string-based rewrite would be faster, so
it is no basis for a speed claim.

**The fix without wend is short:** run every partition before any compaction, and put the
source in the file name. wend's contribution is saying that both are needed.

**Other tools cover parts of this:**
- **Polars** reads Hive partitions into typed columns and prunes by them
  ([guide](https://docs.pola.rs/user-guide/io/hive/)). For only *reading* such a tree, use it.
- **PyArrow** names files `part-{i}` by default, the name that loses data here. It refuses to
  write where data exists, and its docs advise a unique `basename_template` for appending
  ([`write_dataset`](https://arrow.apache.org/docs/python/generated/pyarrow.dataset.write_dataset.html)).
- **Snakemake** also derives dependencies from file patterns, and runs them, which
  wend does not. Where outputs depend on the data, a checkpoint declares only a directory
  ([rules](https://snakemake.readthedocs.io/en/stable/snakefiles/rules.html)). I read its docs
  and did not build this demo in it.

## Awkward or missing operations

The demo was first built on 0.5.0. Two of the gaps it found are closed in 0.6.0, and the demo now
uses both:
- **`Step.bind`** replaces the helper that rebuilt each step for a run.
- **`relate_runs`** proves that two different source files never share an output path, or shows
  two that do. Its `never` assumes values of builtin types.

The rest were checked again on 0.6.0 and remain. The names proposed are suggestions; none is used
in the demo.

| | What happened | Proposal |
|---|---|---|
| 1 | A step whose outputs depend on the data cannot be entered, checked or recorded: `partition.check(...)` and `Ledger.run` raise `MissingBindingError` for `year` and `month`. The demo checks its input and each output by hand. | **Let a step name an open output.** Entering checks the bound paths and yields the open one as an expression; outputs are confirmed and recorded as they are written. Needs a design: leaving the block must not imply that an unlisted output was confirmed. |
| 2 | `EffectGraph` compares runs in pairs: 72 runs take 0.8 s, 144 take 3.2 s. `relate_runs` answers the collision question in one comparison, but the order still needs the graph. | **Group ports by their literal prefix**, so runs that cannot meet are not compared. |
| 3 | Moving a dataset means looping over entries with `getattr`. | **`Tree.lenses(new_root)`**, one `Lens` per entry. |
| 4 | A `missing` problem carries its path as text containing `{file_year:04d}`, so code cannot act on it. | **Add the expression and known bindings to `Problem`.** |
| 5 | When a whole directory is stray, a misfiled file inside it is reported only as an extra directory (`raw/yellow`). | **Look inside a stray directory** for files another entry would name. |
| 6 | A rejected month lists its choices as `{1, 10, 11, 12, 2, ...}`. | **Sort numeric choices as numbers.** |

The first matters most: it is the one place where a real fan-out step still does not fit. The last
is a quick fix.

## What the announcement can say

Supported by this project:
- "One declaration writes, finds, moves and validates a partitioned dataset."
- "On real taxi data, wend showed before running that one month's compaction depends on
  the next month's file. The obvious loop silently lost 13 trips over two months."
- "One comparison shows that no two source files ever write the same path, for every month at
  once." (For values of builtin types, and for the declared paths.)
- "A fixed file name per partition left January with 6 rows of 56,555. wend reports the conflict from the
  declarations."

Not supported, so avoid:
- "Prevents data loss" or "proves a pipeline safe". It checks declarations, not code. A
  test shows a wrong declaration getting a wrong answer.
- "Faster than pathlib". A bare glob and regex is about twice as fast.
- "Finds the exact dependencies". It is deliberately cautious, and may order runs that
  never meet.
- Anything about `wend._experimental`, which is not in the wheel. `thorough=True` is in 0.6.0,
  but the demo does not use it, so this is no evidence for it.

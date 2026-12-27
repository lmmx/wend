# 2026-12-27: The taxi tutorial

#176 put a tutorial on the documentation site and its full project in `examples/taxi`. The
entry records what was measured, what the review refuted, and what the example cannot do.

Labels: **[Fact]**, **[Measured]**, **[Refuted]**, **[Decision]**, **[Open]**.

## 1. Current state

- **[Fact]** `docs/site/tutorial/taxi-dataset.md` declares one `Tree`, relates the runs that
  write it with `relate_runs` and `EffectGraph`, runs them, and then discovers, copies and
  validates the files. It runs on small stand-in files with no extras.
- **[Fact]** `examples/taxi` does the same on TLC's green taxi files for January to March 2024,
  checked by digest. It pins wend 0.6.1 from PyPI, and nothing in it needs a later wend.
- **[Fact]** `site.yml` runs the project's 33 tests and the tutorial page on that release, and
  every page on the repository's source. The real files are not downloaded in CI: a test compares
  the page's row counts with the recorded `output.txt`.
- **[Decision]** The project is a new commit on master. The branch `claude/taxi-demo`, whose
  commit carries AI attribution, is not merged.

## 2. Measured

**[Measured]** Rows in each monthly file, on wend 0.6.1, CPython 3.14.6 and Polars 2.2.0:

| | 2024-01 | 2024-02 | 2024-03 |
|---|---:|---:|---:|
| the graph's order | 56,555 | 53,578 | 57,447 |
| each month finished before the next | 56,549 | 53,571 | 57,447 |
| one fixed file name per month | 6 | 7 | 57,447 |

- **[Measured]** The first row is also what Polars gives when it partitions the three files in one
  pass.
- **[Measured]** The TLC files for green and yellow taxis, December 2023 to March 2024, eight in
  all, each hold trips from another month.
- **[Measured]** `EffectGraph` compares runs in pairs: 72 runs take 0.8 s and 144 take 3.2 s, on
  0.6.0.

## 3. Refuted in review

A second session reviewed the page against 0.6.1 before it landed. Ten points changed it. These
were wrong:

- **[Refuted]** "A `Ledger` cannot record them", of outputs the data decides. `Ledger.record` and
  `confirm` take each one by hand. `Ledger.run` and `Step.check` refuse the step.
- **[Refuted]** "A bare `glob` and regex took under half the time." Two measurements disagreed on
  the pathlib side, and no script in the project settles it. The page makes no speed claim.
- **[Refuted]** Polars named only as a reader of such trees. It writes them too, and for files that
  fit in one pass neither mistake can happen. The page now begins its comparison there.
- **[Refuted]** Outputs the data decides, shown as a gap without naming Snakemake's checkpoints,
  which address it in a workflow engine.

## 4. Missing

- **[Open]** A `Step` with an output still open cannot be entered, so its parts are confirmed by
  hand. #169 is an experimental model of such steps, in no release.
- **[Open]** `Tree` has no operation that maps every entry to another root: the example loops over
  entries.
- **[Open]** A `missing` problem from `validate` gives its path as text with the open fields in it,
  not as an expression.
- **[Open]** A misfiled file in a directory that no entry describes is reported as an extra
  directory.

## 5. The published site

- **[Fact]** #176 landed as `0fc7656`, and the site deployed from it. In a browser, the homepage,
  quickstart, installation page and two guides at <https://lmmx.github.io/wend/> link to
  [the tutorial](https://lmmx.github.io/wend/tutorial/taxi-dataset/), which is also in the
  navigation. It renders with its tables and code, without a script error, and every link in it
  opens.
- **[Fact]** 0.6.1 stays unannounced. The change is to the documentation alone.

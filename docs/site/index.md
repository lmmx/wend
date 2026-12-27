---
description: "wend describes a file path once, as a t-string with named gaps, then uses the description to name files, find them, read values back out of their names, and compare the jobs that write them."
---

<div class="home-hero" markdown>

![The wend logo: two snakes, one blue and one yellow, twisted into a W](assets/logo.png){ .home-hero-logo width="180" }

<div class="home-hero-text" markdown>

# wend

<p class="home-hero-tagline">Describe a path once. Use it to name files, find them, read them back, and see which jobs would collide.</p>

</div>

</div>

wend is a Python library for programs that keep many files in a regular layout: a dataset in
numbered chunks, a folder for each day, an output beside each input. It needs Python 3.14 or later.

## One layout, written down three times

Suppose a program saves a dataset in chunks. When it saves one, an f-string gives the file its name:

```pycon
>>> split, idx = "train", 7
>>> f"data/{split}/chunk_{idx:04d}.parquet"
'data/train/chunk_0007.parquet'
```

Later, something has to find the chunks again and learn which is which. For that you write a glob
pattern, and then a regular expression to get the `7` back out of the name. Now the layout is written
down in three places, in three notations, and nothing checks that they agree.

They can disagree without anyone changing a line. Here is a careful-looking regular expression for the
names above:

```pycon
>>> import re
>>> chunk_name = re.compile(r"chunk_(\d{4})\.parquet")
>>> bool(chunk_name.fullmatch(f"chunk_{9999:04d}.parquet"))
True
>>> bool(chunk_name.fullmatch(f"chunk_{10000:04d}.parquet"))
False
```

In the f-string, `04d` means *at least* four digits. In the regular expression, `\d{4}` means *exactly*
four. The day the dataset reaches chunk 10,000, the writer carries on and the reader stops seeing new
chunks. There is no error.

## Written once, and read in both directions

With wend you write the layout down once, and leave a named gap for each value that changes:

<!--
```python
from pathlib import Path

for name in [
    "train/chunk_0000",
    "train/chunk_0001",
    "train/chunk_10000",
    "test/chunk_0000",
]:
    Path("data", name + ".parquet").parent.mkdir(parents=True, exist_ok=True)
    Path("data", name + ".parquet").touch()
```
-->

```python
from wend import Param, Segment, T

split = Segment("split", choices={"train", "test"})
idx = Param("idx", type=int)

chunk = T(t"data/{split}/chunk_{idx:04d}.parquet")
```

The `t"..."` is a [template string](https://peps.python.org/pep-0750/), new in Python 3.14. It looks
like an f-string, but the gaps stay open. So the same line can be filled in to name a file, held
against a name to get the values back, or used to search the disk. (The search is shown with four chunks already saved.)

```pycon
>>> chunk.render(split="train", idx=7)
'data/train/chunk_0007.parquet'
>>> chunk.match("data/train/chunk_10000.parquet")["idx"]
10000
>>> [(m["split"], m["idx"]) for m in chunk.glob()]
[('test', 0), ('train', 0), ('train', 1), ('train', 10000)]
```

Chunk 10,000 is read back as the integer it was written from. Every reading is checked by rendering it
again, so what `match` and `glob` accept is what `render` could have written.

The [quickstart](getting-started/quickstart.md) builds on this example, in about ten minutes.

## Two jobs, compared before either runs

A description with open gaps can also answer a question that a finished path cannot: could two jobs
ever write the *same* file?

That question comes from real data. New York's taxi commission publishes a file of trips for each
month, and a few trips in each were *picked up* in a different month: February 2024's file of green
taxi trips has six from January, and March's has seven from February. Suppose you want one output file
for each **pickup** month. You split each input file by pickup month, then join the parts for each
month.

Two reasonable ways to write that lose trips, without an error:

- **Joining too early.** Handle one month at a time, and January's output is written before
  February's file has added its six January trips.
- **Overwriting.** Give every part the same name, `part-0.parquet`, and February's six January trips
  replace the ones January's file wrote.

This is how many trips each output file keeps. The first row is right, so compare the others with it:

| How the job is run | Jan output | Feb output | Mar output |
|---|---:|---:|---:|
| Correct: split every file, then join | 56,555 | 53,578 | 57,447 |
| Joining too early: one month at a time | 56,549 | 53,571 | 57,447 |
| Overwriting: one fixed part name | **6** | **7** | 57,447 |

The second row is short by six and seven trips, few enough to go unnoticed. The third has lost nearly
everything but March.

You can write the correct job without wend. The hard part is noticing that the others are wrong, and
that is what the descriptions are for. Here `year` and `month` are when a trip was picked up, and
`file_year` and `file_month` are the month in the input file's name:

```python
from wend import Differ, P, Same, relate_runs

lake = Param("lake")
year, month = Param("year", type=int), Param("month", type=int)
file_year, file_month = Param("file_year", type=int), Param("file_month", type=int)

month_dir = P(lake) / T(t"year={year:04d}") / T(t"month={month:02d}")
fixed = month_dir / "part-0.parquet"
named = month_dir / T(t"from-{file_year:04d}-{file_month:02d}.parquet")

two_files = Same("lake"), Differ("file_year", "file_month")
```

The last line sets up the comparison: one dataset, and two runs whose input files are from a different year or month. The
pickup month isn't mentioned, so it may be the same or not. Can two such runs write the same part?

```pycon
>>> relate_runs(fixed, fixed, *two_files).same
'sometimes'
>>> relate_runs(named, named, *two_files).same
'never'
```

With the fixed name they sometimes can, so one may overwrite the other. With the input's month in the
name they never can, whatever the months. No file was opened to find this out.

The [taxi tutorial](tutorial/taxi-dataset.md) builds the job with nine trips, and deals with the other mistake too: wend
works out that January's output must wait for all three input files, which the month-by-month job doesn't do.

## What wend knows, and what it takes your word for

`'never'` is a statement about the two descriptions, for values of Python's builtin types. It is
worth as much as what you told wend. If a job also writes a file that you didn't declare, wend can't
tell you, because it never reads the job's code. Other answers come from looking at the disk, and are
true at the moment of looking.

It is worth knowing which kind you have. [What wend promises](concepts/guarantees.md) sets them side
by side.

## When an f-string is enough

If a path is built in one place and nothing ever has to read it back, keep the f-string. wend starts to
pay when the same layout appears in a second place: a reader, a cleanup job, a test, another
machine's root directory, or a step that must not run too soon.

## Where to go next

| You want to | Go to |
|---|---|
| try it on a small dataset | [Quickstart](getting-started/quickstart.md) |
| see it find two mistakes in a real job | [Taxi trips, lost and found](tutorial/taxi-dataset.md) |
| understand the idea before using it | [Why describe a path?](concepts/index.md), the first of nine short chapters |
| do one particular job | the guides, such as [finding missing shards](guides/datasets.md), [running a step safely](guides/pipelines.md) or [accepting file names from users](guides/untrusted-input.md) |
| look up a name | [API reference](reference/index.md) |

```sh
pip install wend
```

The core has no dependencies. [Installation](getting-started/installation.md) lists the optional
extras for Pydantic, Polars and object stores.

wend grew out of the [Future Paths](https://cog.spin.systems/future-paths) essays, which asked what
Python's paths forget and what they might remember. [From the essays to the
library](background/future-paths.md) follows each idea to where it ended up.

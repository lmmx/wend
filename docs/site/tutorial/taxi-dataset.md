---
description: "Group New York's taxi trips by pickup month. See two ways the job can silently lose trips, and how wend finds both from the paths before it runs. Then find, copy and check the files."
---

# Taxi trips, lost and found

You have one file of taxi trips for each month, and you want to group the trips by the month
they were *picked up* in. It sounds like the same thing. It isn't, and two reasonable
ways to write the job lose trips without raising an error.

This tutorial shows how the trips get lost, and then how wend points to both mistakes from the
paths alone, before the job has run or read any data.

## The files hold each other's trips

New York's taxi commission publishes a file for each month. A few of the trips in a file were
picked up in a different month. So there are two months to keep apart:

- the **published month**, in the name of the input file;
- the **pickup month**, which is a fact about each trip, and decides which output it belongs in.

Here is a tiny version with nine trips. February's file has one trip picked up in January, and
March's file has one picked up in February:

| Input file | Picked up in Jan | Picked up in Feb | Picked up in Mar |
|---|---:|---:|---:|
| published for January | 3 | | |
| published for February | **1** | 2 | |
| published for March | | **1** | 2 |
| **Correct output** | **4** | **3** | **2** |

The job has two steps:

1. **Split** each input file by pickup month. Each part goes into a directory for its pickup month.
2. **Join** the parts in each directory into one output file for that month. Data engineers call
   this *compacting*.

After every file is split, January's directory holds two parts, one from each of two
input files:

```text
trips/year=2024/month=01/
  from-2024-01.csv  3 trips
  from-2024-02.csv  1 trip
```

## Two ways to lose trips

**Joining too early.** A natural loop handles one month at a time: split January's file, join
January's directory, then go on to February. But January's directory is not complete yet. When
February's file is split, its January trip arrives after January's output was written, and the
output never gets it.

**Overwriting.** Suppose every input file writes its part under one fixed name, such as
`part-0.csv`. January's file writes `month=01/part-0.csv` with three trips. Then February's file
writes the same `month=01/part-0.csv` with one trip, and the first three are gone. Splitting every
file before joining does not help.

This is how many of the nine trips reach each output file:

| How the job is run | Jan output | Feb output | Mar output |
|---|---:|---:|---:|
| Correct: split every file, then join | 4 | 3 | 2 |
| Joining too early: one month at a time | 3 | 2 | 2 |
| Overwriting: one fixed part name | 1 | 1 | 2 |

The same happens with the real files for green taxis, January to March 2024. There, February's
file holds six trips picked up in January, and March's file holds seven picked up in February.
Again, each number is the trips *kept in the output* for a pickup month, not the size of an input
file:

| How the job is run | Jan output | Feb output | Mar output |
|---|---:|---:|---:|
| Correct: split every file, then join | 56,555 | 53,578 | 57,447 |
| Joining too early: one month at a time | 56,549 | 53,571 | 57,447 |
| Overwriting: one fixed part name | **6** | **7** | 57,447 |

- Joining too early loses exactly the late trips: six from January and seven from February.
- Overwriting keeps *only* the late trips, because the later file replaced everything before it.
- March is the same in every row because no file after March's is part of the job.

You don't need wend to do this correctly. Splitting every file first and putting the input's month
in the part's name is enough, in ordinary Python or in Polars. The hard part is noticing that you
need both. wend can tell you, from a description of the paths each step reads and writes.

## What changes in your code

Usually a path is a string made at the moment it is needed:

```python
def part_path(lake, year, month, file_year, file_month):
    return (
        f"{lake}/trips/year={year:04d}/month={month:02d}"
        f"/from-{file_year:04d}-{file_month:02d}.csv"
    )
```

Python can use the string, but it can't tell what the parts mean. With wend, you describe the path
once, and leave the values as named blanks. You can fill them in to get a path, read them back out
of a path, or compare two descriptions before any value is known. The last is what finds the two
mistakes.

Your own code still does the work of reading and writing the data.

The rest of this page builds the nine-trip job. It needs Python 3.14 and wend 0.6.1 or later, with
no extras. Run the examples in order, in an empty directory. The [full
project](https://github.com/lmmx/wend/tree/master/examples/taxi) does the same with the real
files.

## Set up the nine trips

Each date stands for one trip, by the day it was picked up. The key is the month its file was
published for:

```python
from pathlib import Path

RAW = {
    (2024, 1): ["2024-01-05", "2024-01-20", "2024-01-31"],
    (2024, 2): ["2024-01-31", "2024-02-03", "2024-02-14"],
    (2024, 3): ["2024-02-29", "2024-03-02", "2024-03-09"],
}
```

## Describe the paths once {#describe-the-paths-once}

A [`Param`][wend.Param] is a named blank. The two kinds of month get different names, since they
are different facts:

```python
from wend import Dir, File, P, Param, T
from wend.schema import Tree

MONTH = {"type": int, "choices": range(1, 13)}

# The month a file was published for
file_year, file_month = Param("file_year", type=int), Param("file_month", **MONTH)
# The month a trip was picked up in
year, month = Param("year", type=int), Param("month", **MONTH)
```

A [`Tree`][wend.schema.Tree] lists every kind of file and directory in the dataset:

```python
class Lake(Tree):
    # The input files
    raw = File(
        P("raw") / T(t"{file_year:04d}-{file_month:02d}.csv"), many=True, optional=True
    )
    # One directory for each pickup month, and the parts in it
    month_dir = Dir(
        P("trips") / T(t"year={year:04d}") / T(t"month={month:02d}"), many=True
    )
    trips = File(month_dir / T(t"from-{file_year:04d}-{file_month:02d}.csv"), many=True)
    # The output files
    monthly = File(P("monthly") / T(t"{year:04d}-{month:02d}.csv"), many=True)


lake = Lake(Param("lake"))
```

`T(t"...")` looks like an f-string, but keeps the blanks instead of filling them in. `File` and `Dir`
say which of the two each path is. `many=True` says there can be more than one, and `optional=True`
that there may be none, since input files can be deleted once they are used. The dataset's own directory,
`lake`, is a blank as well.

Filling in the blanks gives a path, and matching a path gives the values back, as integers:

```pycon
>>> values = {"year": 2024, "month": 1, "file_year": 2024, "file_month": 2}
>>> path = lake.trips.render(values, lake="data")
>>> path
'data/trips/year=2024/month=01/from-2024-02.csv'
>>> found = lake.trips.match(path)
>>> found["month"], found["file_month"]
(1, 2)
```

That is the late part: picked up in month 1, published in month 2.

## Say what each step reads and writes

A [`Step`][wend.Step] lists the paths one step of the job uses. It doesn't contain the code that
does the work. Splitting and joining are two of the steps. The third deletes each input file afterwards, as
jobs like this often do to save space, and it adds a way to go wrong: deleting a file too soon.

```python
from wend import Absent, Exists, Listable, Readable, Step

# Split one input file by pickup month
partition = Step(
    src=lake.raw.requires(File, Exists, Readable),
    out=lake.trips.ensures(File, Exists),
)
# Join the parts of one pickup month
compact = Step(
    src=lake.month_dir.requires(Listable),
    out=lake.monthly.ensures(File, Exists),
)
# Delete an input file that is no longer needed
purge = Step(old=lake.raw.ensures(Absent))
```

`requires` says what must be true of a path before the step runs, and `ensures` what will be true
after it. The words in brackets are conditions: `File` (which, as well as declaring a file in a `Tree`, can say that a path must be one), `Exists`,
`Readable`, and `Listable`, for a directory whose contents can be listed. From these, wend knows that `partition` reads `src` and writes `out`.

You can't say which pickup months an input file holds until you open it. So `partition` leaves
`year` and `month` blank, which tells wend that it may write to *any* month.

Here is the version that overwrites, with a fixed name for every part:

```python
fixed_name = Step(
    src=partition.paths["src"],
    out=(lake.month_dir / "part-0.csv").ensures(File, Exists),
)
```

## Catch the overwriting

Can splitting two *different* input files write the same path? [`relate_runs`][wend.relate_runs]
answers that from the descriptions:

```pycon
>>> from wend import Differ, Same, relate_runs
>>> two_files = Same("lake"), Differ("file_year", "file_month")
>>> relate_runs(fixed_name.paths["out"], fixed_name.paths["out"], *two_files).same
'sometimes'
>>> relate_runs(partition.paths["out"], partition.paths["out"], *two_files).same
'never'
```

`two_files` describes the question. `Same` says that both runs use one dataset, and `Differ` that they
have a different published year or month, or both. `year` and `month` are in neither, so they may be
the same or not, which is right: two input files can hold trips from the same pickup month.

- **`'sometimes'`**: with the fixed name, two input files can write one path, so one can overwrite
  the other.
- **`'never'`**: with the published month in the name, they can't. This covers every
  possible month, not only these three. It assumes ordinary values, of Python's builtin types.

## Catch the early join

Now list the whole job: three files to split, three months to join and three files to delete.
[`Step.bind`][wend.conditions.Step.bind] fills in the blanks that are known in advance, and an
[`EffectGraph`][wend.effects.EffectGraph] compares every step's paths with every other's:

```python
from wend.effects import EffectGraph


def plan(root, partition=partition):
    runs = {}
    for y, m in RAW:
        source = {"lake": root, "file_year": y, "file_month": m}
        runs[f"compact {y}-{m:02d}"] = compact.bind(lake=root, year=y, month=m)
        runs[f"purge {y}-{m:02d}"] = purge.bind(source)
        runs[f"partition {y}-{m:02d}"] = partition.bind(source)
    return EffectGraph(runs, shared=False, existing=[root])


graph = plan("planned")
```

The two extra arguments tell wend about this job. `partition` still has `year` and `month` blank, and
`shared=False` says that each run fills them in for itself: February's file can write to January while
March's writes to February. `existing=[root]` says that the dataset's directory is there already, so no
step has to wait for another to make it.

What does joining January have to wait for?

```pycon
>>> needs = graph.dependencies()
>>> sorted(needs["compact 2024-01"])
['partition 2024-01', 'partition 2024-02', 'partition 2024-03']
```

All three files, not only January's. `compact` reads January's *directory*, each `partition` may write a
file inside any month's directory, and so any of the three may add to January.

Now hold your own plan against that. wend doesn't see the month-by-month loop unless you show it, so
write down its order and ask which of the needed steps come too late:

```pycon
>>> loop = [
...     f"{kind} {y}-{m:02d}" for y, m in RAW for kind in ("partition", "compact", "purge")
... ]
>>> joined = loop.index("compact 2024-01")
>>> [step for step in loop[joined:] if step in needs["compact 2024-01"]]
['partition 2024-02', 'partition 2024-03']
```

February's and March's files would be split after January is joined. That is the first mistake, and nothing
has run yet. You could go on comparing orders by hand, but it is easier to take one that waits for every file, from
`graph.order()`:

```pycon
>>> order = graph.order()
>>> max(order.index(f"partition 2024-{m:02d}") for m in (1, 2, 3)) < order.index(
...     "compact 2024-01"
... )
True
```

The graph finds two more things:

```pycon
>>> graph.hazards[0]
<partition 2024-01.src before purge 2024-01.old: always>
>>> len(graph.conflicts), len(plan("fixed", fixed_name).conflicts)
(0, 3)
```

- A **hazard** is a file that must be read before it is deleted. `order()` respects these too.
- A **conflict** is two steps that may write one path. The good plan has none. With the fixed name,
  each of the three pairs of input files has one. `order()` can't fix a conflict, so look at
  `conflicts` before you run.

## Run all three

The work is ordinary Python. `split` and `write` handle the data, and `execute` runs the steps in
the order it is given, then counts the trips in each output:

```python
from collections import defaultdict


def split(src, out):
    months = defaultdict(list)
    for day in src.read_text().split():
        months[int(day[:4]), int(day[5:7])].append(day)
    for (y, m), days in months.items():
        write(out.resolve(year=y, month=m), days)


def write(path, days):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(days) + "\n")


def execute(root, graph, order):
    for (y, m), days in RAW.items():
        write(lake.raw.resolve(lake=root, file_year=y, file_month=m), days)
    for name in order:
        step = graph.steps[name]
        if name.startswith("partition"):
            split(step.paths["src"].check(), step.paths["out"])
        elif name.startswith("compact"):
            with step() as p:
                parts = sorted(p["src"].iterdir())
                write(p["out"], [d for f in parts for d in f.read_text().split()])
        else:
            with step() as p:
                p["old"].unlink()
    return {
        m["month"]: len(Path(m.path).read_text().split())
        for m in Lake(root).monthly.glob()
    }
```

First the planned order, then the month-by-month loop, then the fixed name:

```pycon
>>> execute("planned", graph, graph.order())
{1: 4, 2: 3, 3: 2}
>>> execute("loop", plan("loop"), loop)
{1: 3, 2: 2, 3: 2}
>>> fixed = plan("fixed", fixed_name)
>>> execute("fixed", fixed, fixed.order())
{1: 1, 2: 1, 3: 2}
```

These are the three rows of the nine-trip table. The planned order keeps all nine trips. The loop
loses two and the fixed name loses five, and neither raises an error.

## Find the files with the same description

The descriptions that wrote the files can also find them. [`glob`][wend.PathExpr.glob] looks through
the directory and gives each file's values, and [`where`][wend.PathExpr.where] keeps the ones you
want. These parts hold the late trips, where the pickup month and the published month differ:

```pycon
>>> late = Lake("planned").trips.where(lambda m: m["month"] != m["file_month"])
>>> for m in late.glob():
...     print("picked up in", m["month"], "published in", m["file_month"], m.path)
picked up in 1 published in 2 planned/trips/year=2024/month=01/from-2024-02.csv
picked up in 2 published in 3 planned/trips/year=2024/month=02/from-2024-03.csv
```

There is no regular expression to keep in step with the code that writes the names.

## Copy the dataset to another root

[`rebase`][wend.PathExpr.rebase] gives the same description under another directory. A
[`Lens`][wend.Lens] pairs the two, so it can turn each old path into the new one, and back. This
copies the files and leaves the old ones in place:

```python
import shutil

from wend import Lens

for name in ("trips", "monthly"):
    old = getattr(Lake("planned"), name)
    move = Lens(old, old.rebase("planned", "archive"))
    for source, target in move.map(m.path for m in old.glob()):
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(source, target)
```

```pycon
>>> print(move.backward("archive/monthly/2024-01.csv"))
planned/monthly/2024-01.csv
```

A lens can also translate between two ways of naming files. Polars writes January's directory as
`month=1`, not `month=01`, and the full project uses a lens to bring its files into this dataset.

## Check that nothing is out of place

[`validate`][wend.schema.Tree.validate] compares what is on disk with the description of the
dataset. The copy is fine at first. Then add a leftover from an interrupted write, and a directory
from a tool that writes `month=1`:

```pycon
>>> Lake("archive").validate().ok
True
>>> Path("archive/trips/year=2024/month=01/from-2024-01.csv.tmp").touch()
>>> Path("archive/trips/year=2024/month=1").mkdir()
>>> Lake("archive").validate()
Report('archive': 2 extra)
  <extra 'archive/trips/year=2024/month=1'>
  <extra 'archive/trips/year=2024/month=01/from-2024-01.csv.tmp' [month_dir]>
```

## Do you need wend for this?

Not for these three files. Polars can read them all at once and write one directory for each
pickup month (`write_parquet` with `partition_by=["year", "month"]`), and then neither mistake can
happen. The full project does this too, and gets the same counts. That stops being enough when
files arrive over time, when they are too large to read together, or when several jobs write to
the same dataset. Then each file is handled on its own, and the two mistakes are possible again.

The fix is short in pathlib as well: split every file before joining any, and put the published
month in the part's name. What wend adds is saying that both are needed.

The project includes a careful
[pathlib and regex version](https://github.com/lmmx/wend/blob/master/examples/taxi/baseline.py),
whose tests check that the two write, read and reject the same paths:

| | wend | pathlib and regexes |
|---|---|---|
| Places you write each path's pattern | one | three: an f-string, a regex and a glob |
| `month=1`, month 13, or an input file in the wrong place | rejected | rejected, by formatting each parsed path again |
| Two input files writing one path | found from the declared paths | found before writing only by reading every raw file, or as the second write starts, with `open(path, "x")` |
| Which steps have to wait | worked out for you | up to you to notice |
| False alarms | possible: steps that *might* touch one path are kept apart | none, for the data it read |
| Needs | wend and Python 3.14 | nothing |

Other tools cover parts of this:

- **Polars** [writes and reads](https://docs.pola.rs/user-guide/io/hive/) datasets split into
  directories like this one.
- **Snakemake** derives dependencies from [file patterns](https://snakemake.readthedocs.io/en/stable/snakefiles/rules.html),
  refuses to choose between two rules that can make one file, and has *checkpoints* for outputs
  that are not known before a job runs. It also runs the jobs, which wend does not.

## What these answers rest on

- **It believes what you tell it.** wend compares the paths you declare and never looks at your
  code. Had `partition` said that a file holds only its own month's trips, wend would have called
  the loop safe.
- **It covers the steps you list.** April's file may hold March trips. It isn't in this job, so
  March's output doesn't have them.
- **It compares paths as text.** A symlink can give one file two names.
- **`validate` looks at names, not contents,** at the moment it runs.

[What wend promises](../concepts/guarantees.md) sorts these from the answers that hold however you use it.

## The next gap: outputs you only know from the data {#outputs-known-only-from-the-data}

A `Step` can also check its paths for you: that its inputs are there before it starts, and its
outputs after it ends. `execute` uses this for `compact` and `purge`, with `with step() as p`. It
can't for `partition`, because a `Step` has to know all its paths before it starts, and the pickup
months are only known once the file is open. (The job has deleted January's input, so this puts it back first.)

```pycon
>>> write(Path("planned/raw/2024-01.csv"), RAW[2024, 1])
>>> partition.check(lake="planned", file_year=2024, file_month=1)
Traceback (most recent call last):
  ...
wend.errors.MissingBindingError: Missing bindings: ['month', 'year']
```

So `execute` above checks the input itself, and the parts it writes are neither checked nor
recorded for you. You can do both by hand, one part at a time, with
[`confirm`][wend.PathExpr.confirm] and [`Ledger.record`][wend.lineage.Ledger.record]. The full
project confirms each part. Snakemake's checkpoints address the same problem in a workflow engine.

Checking each part you write still leaves out the parts you *didn't* write: if January's file is
corrected and split again, a part from the first time can stay behind and be counted. A proposed
module, `wend.history`, lets a step name each output once it has seen the data, and stops when one is
left over. [Run a job again without counting its old files](../guides/reruns.md) shows it on a smaller
version of this job. It is **not part of any release**, its names and rules may change, and nothing on
this page uses it.

## Where this leads

- [Reading a pipeline that doesn't use wend](wikidata-pq.md) asks the same question of a real program with many threads.
- [What steps do to each other](../concepts/interference.md) explains the answers you saw here: `'never'`, `'sometimes'`,
  hazards and conflicts.
- [Run a step safely](../guides/pipelines.md) has more on the checks before and after a step.
- [Know which outputs need rebuilding](../guides/lenses.md) has more on `Lens`.

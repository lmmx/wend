---
description: "Split New York's taxi files into a partitioned dataset with one path schema: find which runs collide or must wait before any starts, then discover, copy and validate the files."
---

# Tutorial: a partitioned dataset

New York's taxi commission publishes one file of trips a month. This tutorial splits those
files into a dataset partitioned by pickup month, and declares its paths **once**. That
declaration writes the files, finds them again, copies them to a new root and checks the tree. It also shows,
before anything runs, two mistakes that would lose trips without an error.

A file published for one month holds a few trips picked up in another. These are the rows each
monthly file ends up with, from the real green taxi files for January to March 2024:

| | 2024-01 | 2024-02 | 2024-03 |
|---|---:|---:|---:|
| in the order wend plans | 56,555 | 53,578 | 57,447 |
| finishing each month before the next | 56,549 | 53,571 | 57,447 |
| one fixed file name per month | **6** | **7** | 57,447 |

The page needs Python 3.14 and wend 0.6.1 or later, with no extras. Its examples build on each
other: run them in order, in an empty directory. They use small stand-in files. The
[full project](https://github.com/lmmx/wend/tree/master/examples/taxi) runs on the real ones.

## Make the files

Each line stands for one trip, by its pickup date. February's file has a trip from January, and
March's has one from February.

```python
from pathlib import Path

RAW = {
    (2024, 1): ["2024-01-05", "2024-01-20", "2024-01-31"],
    (2024, 2): ["2024-01-31", "2024-02-03", "2024-02-14"],
    (2024, 3): ["2024-02-29", "2024-03-02", "2024-03-09"],
}
```

## Declare the layout once

A [`Tree`][wend.schema.Tree] names every kind of path in the dataset:

```python
from wend import Dir, File, P, Param, T
from wend.schema import Tree

MONTH = {"type": int, "choices": range(1, 13)}
file_year, file_month = Param("file_year", type=int), Param("file_month", **MONTH)
year, month = Param("year", type=int), Param("month", **MONTH)


class Lake(Tree):
    raw = File(
        P("raw") / T(t"{file_year:04d}-{file_month:02d}.csv"), many=True, optional=True
    )
    month_dir = Dir(
        P("trips") / T(t"year={year:04d}") / T(t"month={month:02d}"), many=True
    )
    trips = File(month_dir / T(t"from-{file_year:04d}-{file_month:02d}.csv"), many=True)
    monthly = File(P("monthly") / T(t"{year:04d}-{month:02d}.csv"), many=True)


lake = Lake(Param("lake"))
```

- The month a file was published for and the month a trip was picked up in are different facts,
  so they are different parameters.
- `lake` is still symbolic. No directory has been chosen.

The same expression writes a path and reads it back as typed values:

```pycon
>>> values = {"year": 2024, "month": 1, "file_year": 2024, "file_month": 2}
>>> path = lake.trips.render(values, lake="data")
>>> path
'data/trips/year=2024/month=01/from-2024-02.csv'
>>> found = lake.trips.match(path)
>>> found["month"], found["file_month"]
(1, 2)
>>> print(lake.trips.match("data/trips/year=2024/month=1/from-2024-02.csv"))
None
```

`month=1` is not how this layout writes January, so it does not match.

## Say what each step does

A [`Step`][wend.Step] declares the paths a step uses:

```python
from wend import Absent, Exists, Listable, Readable, Step

partition = Step(
    src=lake.raw.requires(File, Exists, Readable),
    out=lake.trips.ensures(File, Exists),
)
compact = Step(
    src=lake.month_dir.requires(Listable),
    out=lake.monthly.ensures(File, Exists),
)
purge = Step(old=lake.raw.ensures(Absent))
```

`partition` splits one raw file by pickup month, `compact` joins the parts of one month, and
`purge` deletes a raw file. Only the data knows which months a raw file holds, so `partition`
leaves `year` and `month` open.

The simpler choice is one fixed name in each month's directory:

```python
fixed_name = Step(
    src=partition.paths["src"],
    out=(lake.month_dir / "part-0.csv").ensures(File, Exists),
)
```

## Find collisions between runs

[`relate_runs`][wend.relate_runs] asks whether two different runs can write one path. Here they
share a lake and read different files:

```pycon
>>> from wend import Differ, Same, relate_runs
>>> two_files = Same("lake"), Differ("file_year", "file_month")
>>> relate_runs(fixed_name.paths["out"], fixed_name.paths["out"], *two_files).same
'sometimes'
>>> relate_runs(partition.paths["out"], partition.paths["out"], *two_files).same
'never'
```

With a fixed name, two files that both hold January trips overwrite each other. With the source
in the name, no two files ever share a path. That holds for every month, not only for these
three, provided the values are of builtin types.

## Find what has to wait

[`Step.bind`][wend.conditions.Step.bind] fixes what is known about one run. An
[`EffectGraph`][wend.effects.EffectGraph] then relates every run to every other:

```python
from wend.effects import EffectGraph


def plan(root, partition=partition):
    runs = {}
    for y, m in RAW:
        source = {"lake": root, "file_year": y, "file_month": m}
        runs[f"compact {y}-{m:02d}"] = compact.bind(lake=root, year=y, month=m)
        runs[f"purge {y}-{m:02d}"] = purge.bind(source)
        runs[f"partition {y}-{m:02d}"] = partition.bind(source)
    # An open year in one run is not the year of another: shared=False.
    return EffectGraph(runs, shared=False, existing=[root])


graph = plan("planned")
```

```pycon
>>> sorted(graph.dependencies()["compact 2024-01"])
['partition 2024-01', 'partition 2024-02', 'partition 2024-03']
>>> graph.hazards
[<partition 2024-01.src before purge 2024-01.old: always>, <partition 2024-02.src before purge 2024-02.old: always>, <partition 2024-03.src before purge 2024-03.old: always>]
>>> graph.conflicts
[]
>>> [conflict.certainty for conflict in plan("fixed", fixed_name).conflicts]
['sometimes', 'sometimes', 'sometimes']
```

- **A dependency:** January's compaction waits for *every* file, since any of them may hold
  January trips. A loop that finishes one month before the next is wrong.
- **A hazard:** a raw file is purged only after it has been split.
- **A conflict:** with a fixed name, each pair of files may write one path.

`graph.order()` is an order that respects the first two.

## See what each mistake costs

The work itself is ordinary Python:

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

```pycon
>>> execute("planned", graph, graph.order())
{1: 4, 2: 3, 3: 2}
>>> loop = [
...     f"{kind} {y}-{m:02d}" for y, m in RAW for kind in ("partition", "compact", "purge")
... ]
>>> execute("loop", plan("loop"), loop)
{1: 3, 2: 2, 3: 2}
>>> fixed = plan("fixed", fixed_name)
>>> execute("fixed", fixed, fixed.order())
{1: 1, 2: 1, 3: 2}
```

The planned order keeps all nine trips. The loop loses two and the fixed name loses five, and
neither raises an error.

`order()` returns an order for `fixed` even though its steps conflict: the graph reports a
conflict, and choosing a winner is up to you. Look at `conflicts` before you run.

## Discover what is there

[`glob`][wend.PathExpr.glob] finds the files and gives their typed values, and
[`where`][wend.PathExpr.where] filters them. These parts hold trips from outside their file's
month:

```pycon
>>> spilled = Lake("planned").trips.where(lambda m: m["month"] != m["file_month"])
>>> for m in spilled.glob():
...     print(m["month"], m["file_month"], m.path)
1 2 planned/trips/year=2024/month=01/from-2024-02.csv
2 3 planned/trips/year=2024/month=02/from-2024-03.csv
```

## Copy the dataset to another root

[`rebase`][wend.PathExpr.rebase] puts the layout under another root, and a
[`Lens`][wend.Lens] between the two maps each file to its new path and back. This copies the files and leaves the old tree:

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

A lens can also map between two spellings. The full project takes a tree Polars wrote, with
`month=1`, into this layout.

## Validate the tree

[`validate`][wend.schema.Tree.validate] compares a directory with the schema. First as copied,
then with an interrupted write and a directory from a tool that spells months its own way:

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

Not for these three files. Read them all at once and let Polars write the partitions
(`write_parquet` with `partition_by=["year", "month"]`), and neither mistake can happen. The full
project does this too, and gets the same row counts. That stops being enough when files
arrive over time, when they are too large for one pass, or when several jobs share the tree. Then
each file is a run of its own, and runs can collide or start too early.

The fix for those runs is short in pathlib as well: split every file before compacting any, and
put the source in the file name. What wend adds is saying that both are needed.

The project includes a careful
[pathlib and regex version](https://github.com/lmmx/wend/blob/master/examples/taxi/baseline.py),
whose tests check that the two write, read and reject the same paths:

| | wend | pathlib and regexes |
|---|---|---|
| Places that spell each layout | one | three: an f-string, a regex and a glob |
| Bad padding, month 13, misfiled raw files | rejected | rejected, by formatting each parsed path again |
| Two runs writing one path | found from the declarations | found before writing only by reading every raw file, or as the second write starts, with `open(path, "x")` |
| What has to wait | derived | up to the author |
| False alarms | possible: runs that *might* meet are kept apart | none, for the data it read |
| Needs | wend and Python 3.14 | nothing |

Other tools cover parts of this:

- **Polars** [writes and reads](https://docs.pola.rs/user-guide/io/hive/) trees partitioned like
  this one.
- **Snakemake** derives dependencies from [file patterns](https://snakemake.readthedocs.io/en/stable/snakefiles/rules.html),
  refuses to choose between two rules that can make one file, and has *checkpoints* for outputs
  that are not known before a job runs. It also runs the jobs, which wend does not.

## What wend promises here

- **It reasons about declarations, not code.** Had `partition` said that a file holds only its
  own month, wend would have called the loop safe. Nothing checks that a step does only
  what it declares.
- **It covers the runs you list.** March's total is short of any March trips in April's file.
- **It compares paths as text.** A symlink can give one file two names.
- **`validate` looks at names, not contents,** at the moment it runs.

[Effects](../concepts/effects.md) has the detail.

## The next gap: outputs the data decides

wend can *plan* a step whose outputs depend on the data, but not *run* one. A `Step` has to know
all its paths on entry, and `partition` does not know its months yet:

```pycon
>>> partition.check(lake="planned", file_year=2024, file_month=1)
Traceback (most recent call last):
  ...
wend.errors.MissingPathError: 'planned/raw/2024-01.csv' does not exist (required: Exists)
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

An [experimental design](https://github.com/lmmx/wend/pull/169) lets a run name each output as
the data reveals it. At the end, the run lists each file it named and whether it was produced, kept
or could not be verified. That list lives in memory and is not a saved log. The design is **not part of any release**,
its names and rules may change, and nothing on this page uses it.

## Next

- [Relations](../concepts/relations.md) and [Effects](../concepts/effects.md): how wend compares
  paths and steps.
- [Pipeline steps](../guides/pipelines.md): conditions checked before and after a step.
- [Mapping between trees](../guides/lenses.md): more about `Lens`.

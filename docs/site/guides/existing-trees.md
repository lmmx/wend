---
description: "Start from a directory you already have: have wend suggest its layout, turn the suggestion into a schema you can check against, and describe files whose names come in several forms."
---

# Describe a directory you already have

The other guides begin with a layout and make files. More often the files are there first. A colleague's results,
or your own from last year, sit in a directory with names that follow a pattern, mostly. You want to know what
the pattern is, which files break it, and to be told if tomorrow's do.

This guide does that for a small directory of training runs. It needs Python 3.14 and wend, with no extras. Run
the examples in order, in an empty directory.

## Ask what the pattern is

Here is the directory. There are two runs with a checkpoint for each epoch, some data in numbered parts, and somebody's
notes:

```python
from pathlib import Path

names = [f"data/{split}/part-{i:03d}.parquet" for split in ("train", "valid") for i in range(5)]
names += [f"checkpoints/run_{run}/epoch_{e:02d}.pt" for run in (1, 2) for e in (1, 2, 3)]
names += ["checkpoints/run_2/notes.txt", "README.md"]

for name in names:
    path = Path("project", name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
```

[`infer`][wend.infer.infer] reads the names and suggests expressions that account for them:

```pycon
>>> from wend.infer import infer
>>> found = infer("project")
>>> print(found)
Schema(18 paths, 4 layouts)
      10  file 1..*  data/{data}/part-{part:03d}.parquet
       6  file 1..*  checkpoints/run_{run:d}/epoch_{epoch:02d}.pt
       1  file 1     README.md
       1  file 0..1  checkpoints/run_{run:d}/notes.txt
```

Each line is a layout, with the number of files it accounts for, and every file is in exactly one. The middle column says how many
of them a directory holds: `1..*` is one or more, and `0..1` means that some have it and some don't. Only one of the two runs
has notes.

It is a suggestion made from the names alone. It can see that `part-000` to `part-004` differ in a number, padded to
three digits. It can't know that `data` holds *splits*, so the gap is named after the directory it was found in. You can put that right:

```pycon
>>> parts = next(layout for layout in found.layouts if "part-" in layout.expr.pattern)
>>> parts.rename(data="split").expr
PathExpr('data/{split}/part-{part:03d}.parquet')
```

What you have is an ordinary expression, good for everything in the [quickstart](../getting-started/quickstart.md).

## See which new files don't fit

Tomorrow three more files arrive. Hold their names against what was found:

```pycon
>>> found.check(
...     [
...         "data/test/part-000.parquet",
...         "data/train/part_7.parquet",
...         "checkpoints/run_3/epoch_01.pt",
...     ]
... )
['data/train/part_7.parquet']
```

What comes back is what doesn't fit. A third run and a new split are fine, because those were gaps. `part_7` has an underscore where the
others have a hyphen, and no padding.

## Write the layout down as a schema

A suggestion made from today's files will be different after tomorrow's. When you know what the directory is *meant* to
look like, write it down. A [`Tree`][wend.schema.Tree] is a class with one line for each kind of file or directory:

```python
from wend import Dir, File, Param, Segment, T
from wend.schema import Tree

split = Segment("split", choices={"train", "valid"})
part, run, epoch = Param("part", type=int), Param("run", type=int), Param("epoch", type=int)


class Project(Tree):
    readme = File("README.md")
    data = Dir("data")
    parts = File(data / split / T(t"part-{part:03d}.parquet"), many=True)
    checkpoints = Dir("checkpoints")
    epochs = File(checkpoints / T(t"run_{run}") / T(t"epoch_{epoch:02d}.pt"), many=True)
    notes = File(checkpoints / T(t"run_{run}") / "notes.txt", optional=True)
```

`many=True` says there may be more than one, and `optional=True` that there may be none. (To start from the suggestion,
[`from_inferred`][wend.schema.from_inferred] makes a schema from it, and its `source()` prints that as code to edit.)

Give the class a root directory, and each line is an expression below it:

```pycon
>>> project = Project("project")
>>> project.epochs.render(run=3, epoch=1)
'project/checkpoints/run_3/epoch_01.pt'
>>> project.validate().ok
True
```

## Find everything that is out of place

Now let three things go wrong: a part with the wrong name, a directory nobody described, and a deleted README:

```python
Path("project/data/train/part_7.parquet").touch()
Path("project/scratch").mkdir()
Path("project/README.md").unlink()
```

[`validate`][wend.schema.Tree.validate] compares the whole tree with the schema, and reports every difference at once:

```pycon
>>> project.validate()
Report('project': 2 extra, 1 missing)
  <missing 'project/README.md' [readme]>
  <extra 'project/scratch'>
  <extra 'project/data/train/part_7.parquet' [data]>
```

It looks at names, and at whether each is a file or a directory. It doesn't open anything, so an empty Parquet file passes. And
it describes the tree at the moment it ran, as [any check does](../concepts/effects.md#checks-are-point-in-time).

The same schema can make the directories for a new project. [`scaffold`][wend.schema.Tree.scaffold] creates what is missing
and never overwrites:

```pycon
>>> new = Project("another")
>>> new.scaffold()
[PosixPath('another'), PosixPath('another/data'), PosixPath('another/checkpoints')]
```

## When one kind of file has several names

Not every pattern fits one expression. Rotated logs are the classic case: today's log is `app.log`, yesterday's is
`app.log.1`, and older ones are compressed:

```python
Path("logs").mkdir()
for name in ["app.log", "app.log.1", "app.log.2.gz", "app.log.3.gz", "cron.log"]:
    Path("logs", name).touch()
```

A **union** is several expressions treated as one. You can join them with `|`, or, when only a part of the name varies, list the
alternatives inside the t-string with [`Alt`][wend.Alt] and wrap it in [`U`][wend.U]:

```pycon
>>> from wend import Alt, U
>>> k = Param("k", type=int)
>>> logs = U(t"logs/app.log{Alt('', t'.{k}')}{Alt('', '.gz')}")
>>> for m in logs.glob():
...     print(m.path, m.get("k"))
logs/app.log None
logs/app.log.1 1
logs/app.log.2.gz 2
logs/app.log.3.gz 3
```

`k` is there only for the names that have a number, so ask for it with `get`. A union can also be a list of places to
look, in order. [`first`][wend.PathUnion.first] returns the first that exists:

```pycon
>>> from wend import P
>>> settings = P("local.toml") | P("project/settings.toml") | P("logs/app.log")
>>> settings.first()
PosixPath('logs/app.log')
```

If two alternatives fit one path, that is [an ambiguous name](../concepts/matching.md#ambiguity-is-an-error), and an error.

## Search with more than a name

Sometimes the name says enough to find a file, and not enough to know whether you want it. [`where`][wend.PathExpr.where] adds tests
to a search. This finds the last checkpoint of each run, and leaves out the empty ones:

```python
Path("project/checkpoints/run_1/epoch_03.pt").write_bytes(b"weights")
```

```pycon
>>> from wend.query import larger_than
>>> done = project.epochs.where(lambda m: m["epoch"] == 3, larger_than(0))
>>> [m["run"] for m in done.glob()]
[1]
```

Tests on the name's values run first, so the disk is asked about as few files as possible.
[`wend.query`][wend.query] has others, for size and age.

## Where this leads

- [Find the missing shards](datasets.md): what should be there, against what is.
- [Taxi trips, lost and found](../tutorial/taxi-dataset.md): one `Tree` for a dataset that several jobs write.
- API reference: [`wend.infer`][wend.infer], [`wend.schema`][wend.schema], [`wend.PathUnion`][wend.PathUnion],
  [`wend.query`][wend.query].

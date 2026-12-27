---
description: "Describe a small dataset's layout once, then use the description to name its files, find the ones that exist, spot the missing one, and refuse to read a file that isn't there. About ten minutes."
---

# Quickstart: one small dataset, described once

You have a dataset split into numbered chunks, with some for training and some for testing:

```text
data/
  train/
    chunk_0000.parquet
    chunk_0001.parquet
    chunk_0003.parquet
  test/
    chunk_0000.parquet
```

Chunk 2 of the training data is missing. By the end of this page a few lines of Python will have
noticed, from a description of the layout that is also what names the files.

You need Python 3.14 and wend, with no extras ([Installation](installation.md)). The examples build on
each other, so run them in order, in an empty directory.

## Describe the layout

Three things vary from file to file: the directory it all lives in, the split, and the chunk's
number. Each becomes a named gap, called a *parameter*:

```python
from wend import Param, Segment, T

root = Param("root")
split = Segment("split", choices={"train", "test"})
idx = Param("idx", type=int)

shard = root / split / T(t"chunk_{idx:04d}.parquet")
```

- [`Param`][wend.Param] makes a gap with a name. `type=int` says that this one holds whole numbers.
- [`Segment`][wend.Segment] makes a gap for exactly one directory or file name. `choices=` lists the
  only names it accepts.
- [`T`][wend.T] turns a t-string into a description. `:04d` means what it does in an f-string: at
  least four digits, padded with zeros.
- `/` joins the pieces, as it does in `pathlib`.

Nothing has been filled in, so what you have is not a path yet. It is a description of every path of
this shape, which wend calls a *path expression*:

```pycon
>>> shard
PathExpr('{root}/{split}/chunk_{idx:04d}.parquet')
```

## Fill it in to name a file

Give each gap a value, and you get a path. [`render`][wend.PathExpr.render] returns it as a string, and
[`resolve`][wend.PathExpr.resolve] as a `pathlib.Path`:

```pycon
>>> shard.render(root="data", split="train", idx=7)
'data/train/chunk_0007.parquet'
>>> shard.resolve(root="data", split="train", idx=7)
PosixPath('data/train/chunk_0007.parquet')
```

A value that doesn't suit its gap is refused here, before it can become the name of a file:

```pycon
>>> shard.render(root="data", split="train", idx="7")
Traceback (most recent call last):
  ...
wend.errors.InvalidBindingError: idx='7': expected int
```

## Hold it against a name to get the values back

The same description works in the other direction. [`match`][wend.PathExpr.match] takes a path and says
what each gap must have held:

```pycon
>>> m = shard.match("data/test/chunk_0042.parquet")
>>> m
Match('data/test/chunk_0042.parquet', {'root': 'data', 'split': 'test', 'idx': 42})
>>> m["idx"]
42
```

`idx` comes back as the integer 42, not the text `"0042"`, because you declared it as one. If the
path isn't of this shape, the answer is `None`. Here, `val` is not one of the splits:

```pycon
>>> print(shard.match("data/val/chunk_0042.parquet"))
None
```

## Find the files that exist

Now make the dataset from the top of the page, with two files that don't belong to it:

```python
from pathlib import Path

for name in [
    "train/chunk_0000.parquet",
    "train/chunk_0001.parquet",
    "train/chunk_0003.parquet",
    "train/notes.txt",
    "test/chunk_0000.parquet",
    "val/chunk_0000.parquet",
]:
    path = Path("data", name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
```

[`glob`][wend.PathExpr.glob] searches the disk for every file the description fits. You don't write a
search pattern, and each result already has its values:

```pycon
>>> for m in shard.glob(root="data"):
...     print(m["split"], m["idx"], m.path)
test 0 data/test/chunk_0000.parquet
train 0 data/train/chunk_0000.parquet
train 1 data/train/chunk_0001.parquet
train 3 data/train/chunk_0003.parquet
```

`notes.txt` and the `val` directory are passed over, for the same reason that `match` returned `None`.

## Notice what is missing

The files can't tell you how many there should have been. You have to know that from somewhere, such as the job that wrote them.
Say it wrote four chunks of training data, 0 to 3. Since `idx` is a number, the rest is arithmetic:

```pycon
>>> found = {m["idx"] for m in shard.glob(root="data", split="train")}
>>> sorted(set(range(4)) - found)
[2]
```

Giving `split` to `glob` fills that gap before the search, so only `data/train` is listed.

## Name a second file from the first

Say each chunk has a JSON file of metadata beside it. Its name differs only in the suffix, so describe
it from the first, as you would with a `pathlib.Path`:

```pycon
>>> meta = shard.with_suffix(".json")
>>> meta
PathExpr('{root}/{split}/chunk_{idx:04d}.json')
```

The gaps are still open. The values read from one file's name can fill in the other's:

```pycon
>>> meta.render(shard.match("data/train/chunk_0003.parquet"))
'data/train/chunk_0003.json'
```

## Refuse to go on without a file

So far only `glob` has looked at the disk. `render` will happily name a file that doesn't exist, which
is what you want when you are about to write it. When you are about to *read* it, say so in the
description:

```python
from wend import Exists, File

stored = shard.requires(File, Exists)
```

[`check`][wend.PathExpr.check] fills in the gaps, looks at the disk, and returns the path only if
what you required is true:

```pycon
>>> stored.check(root="data", split="train", idx=1)
PosixPath('data/train/chunk_0001.parquet')
>>> stored.check(root="data", split="train", idx=2)
Traceback (most recent call last):
  ...
wend.errors.MissingPathError: 'data/train/chunk_0002.parquet' does not exist (required: Exists)
```

[`MissingPathError`][wend.MissingPathError] is also a `FileNotFoundError`, so code that already catches
that will catch this.

## What you have now

One description named the files, read their names, found them, showed which was missing, named their
neighbours and guarded a read. If the layout changes, you change one line.

From here:

- [Taxi trips, lost and found](../tutorial/taxi-dataset.md) is the next step up. Several jobs write one
  dataset, and the question is whether they get in each other's way.
- [Why describe a path?](../concepts/index.md) begins the explanation of how this works, one idea at a
  time.
- [Find the missing shards](../guides/datasets.md) takes this page's example to a full-sized dataset.

---
description: "Find out which shards of a dataset are missing before training on it: declare the layout once, list what should exist and what does, and print the paths of the difference."
---

# Find the missing shards

A dataset was written as numbered shards by a job that ran for hours, and the job was interrupted. Some shards are
there. You want to know which aren't, so that you can write those and no others.

It comes down to two lists: the shards that should exist, and the shards that do. Getting both from one description is
what keeps them comparable. This guide builds the first by filling the description in and the second by searching with
it, and subtracts.

It needs Python 3.14 and wend, with no extras. Run the examples in order, in an empty directory. If `Param` and `glob` are
new to you, start with the [quickstart](../getting-started/quickstart.md).

## Describe the layout

The names look like `shard-00000-of-00004.parquet`, a common convention: each says how many shards there are, so a stray one
from a different run can be recognised. [`counter`][wend.counter] writes names of this kind for you:

```python
from wend import Param, Segment, counter

root = Param("root")
dataset = Segment("dataset")
split = Segment("split", choices={"train", "test"})
name = counter("shard", width=5, of_total=True, sep="-", suffix=".parquet")

shard = root / dataset / split / name
```

```pycon
>>> name
PathExpr('shard-{idx:05d}-of-{total:05d}.parquet')
>>> shard
PathExpr('{root}/{dataset}/{split}/shard-{idx:05d}-of-{total:05d}.parquet')
>>> shard.render(root="data", dataset="tiny", split="train", idx=0, total=4)
'data/tiny/train/shard-00000-of-00004.parquet'
```

There is nothing special about what it returns. It is the expression you would have got by writing the t-string:

```pycon
>>> from wend import T
>>> idx, total = Param("idx", type=int), Param("total", type=int)
>>> name == T(t"shard-{idx:05d}-of-{total:05d}.parquet")
True
```

## List what should exist {#render-every-expected-path}

The writer knew the root, the dataset and the number of shards before it began. Fill those in once with
[`bind`][wend.PathExpr.bind]. What is left open is what varies from shard to shard:

```pycon
>>> layout = shard.bind(root="data", dataset="tiny", total=4)
>>> layout
PathExpr('data/tiny/{split}/shard-{idx:05d}-of-00004.parquet')
```

Now make every path. You could call `render` in a loop. For thousands of shards,
[`compile`][wend.PathExpr.compile] turns the expression into a Python function made for it, and `many` calls that once
for each row of values:

```pycon
>>> compiled = layout.compile()
>>> rows = [{"split": s, "idx": i} for s in ("train", "test") for i in range(4)]
>>> paths = compiled.many(rows)
>>> len(paths)
8
>>> for path in paths[:3]:
...     print(path)
data/tiny/train/shard-00000-of-00004.parquet
data/tiny/train/shard-00001-of-00004.parquet
data/tiny/train/shard-00002-of-00004.parquet
```

It gives what `render` would, and refuses what `render` would:

```pycon
>>> compiled.many([{"split": "val", "idx": 0}])
Traceback (most recent call last):
  ...
wend.errors.InvalidBindingError: split='val': not one of {'test', 'train'}
```

If your values are in columns and not rows, use `columns`. Calling the compiled function itself gives one `pathlib.Path`:

```pycon
>>> for path in compiled.columns(split=["test", "test"], idx=range(2)):
...     print(path)
data/tiny/test/shard-00000-of-00004.parquet
data/tiny/test/shard-00001-of-00004.parquet
>>> compiled(split="test", idx=3)
PosixPath('data/tiny/test/shard-00003-of-00004.parquet')
```

## Pretend the job was interrupted

This writes five of the eight. It also leaves two files that don't belong: one with a careless name, and one from an earlier
run that made three shards:

```python
from pathlib import Path

written = [("train", 0), ("train", 1), ("train", 3), ("test", 0), ("test", 1)]
for path in compiled.many({"split": s, "idx": i} for s, i in written):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).touch()

Path("data/tiny/train/shard-2.parquet").touch()
Path("data/tiny/test/shard-00002-of-00003.parquet").touch()
```

## List what does exist

[`glob`][wend.PathExpr.glob] finds the files that fit, and reads their values from their names:

```pycon
>>> for m in layout.glob():
...     print(m["split"], m["idx"], m.path)
test 0 data/tiny/test/shard-00000-of-00004.parquet
test 1 data/tiny/test/shard-00001-of-00004.parquet
train 0 data/tiny/train/shard-00000-of-00004.parquet
train 1 data/tiny/train/shard-00001-of-00004.parquet
train 3 data/tiny/train/shard-00003-of-00004.parquet
```

Neither stray file is here. `shard-2.parquet` hasn't the right form, and the other says it is one of *three*, when `layout`
says four. A search for `shard-*.parquet` would have counted both.

This finds the shards that *exist*. One that was being written when the job stopped may exist and be cut short, as every file here is empty. To leave out the
empty ones, search with `layout.where(larger_than(0))`, from [`wend.query`][wend.query]. To be sure of the rest, have the writer use a temporary name and [move each
file into place](pipelines.md#you-do-want-to-overwrite) when it is complete.

## Subtract

Both lists hold the same kind of thing, a split and a number, so the difference is a set operation. The same description then
turns the missing ones back into paths, ready to write:

```pycon
>>> expected = {(r["split"], r["idx"]) for r in rows}
>>> found = {(m["split"], m["idx"]) for m in layout.glob()}
>>> missing = sorted(expected - found)
>>> missing
[('test', 2), ('test', 3), ('train', 2)]
>>> for path in compiled.many({"split": s, "idx": i} for s, i in missing):
...     print(path)
data/tiny/test/shard-00002-of-00004.parquet
data/tiny/test/shard-00003-of-00004.parquet
data/tiny/train/shard-00002-of-00004.parquet
```

## Find what an earlier run left behind

`layout` had the total filled in. The original `shard` doesn't, so searching with it reads the total from each name. Anything that
isn't 4 is from another run:

```pycon
>>> for m in shard.glob(root="data", dataset="tiny"):
...     if m["total"] != 4:
...         print(m.path, m["total"])
data/tiny/test/shard-00002-of-00003.parquet 3
```

The values given to `glob` are filled in before it searches, so it looks only in `data/tiny`.

## Write a second file for each shard

Each shard has metadata beside it, and you want both paths at once. [`compile_many`][wend.compile_many] makes one function for
several expressions. A value they share is checked and formatted once:

```pycon
>>> from wend import compile_many
>>> outputs = compile_many({"data": layout, "meta": layout.with_suffix(".json")})
>>> shard_0 = outputs.render(split="train", idx=0)
>>> shard_0["data"]
'data/tiny/train/shard-00000-of-00004.parquet'
>>> shard_0["meta"]
'data/tiny/train/shard-00000-of-00004.json'
>>> for data, meta in outputs.many(rows[:2]):
...     print(meta)
data/tiny/train/shard-00000-of-00004.json
data/tiny/train/shard-00001-of-00004.json
```

From a dictionary of expressions, `render` gives a dictionary. `many` gives a tuple for each row, in the same order.

## When nobody knows the total

A log directory has no last file. Leave out `of_total`, and the name holds only its number. The next name is one more than the
largest there is:

```python
log = root / "logs" / counter("log", width=3, suffix=".jsonl")

Path("data/logs").mkdir()
for i in range(3):
    Path(log.render(root="data", idx=i)).touch()
```

```pycon
>>> log
PathExpr('{root}/logs/log_{idx:03d}.jsonl')
>>> last = max(m["idx"] for m in log.glob(root="data"))
>>> log.render(root="data", idx=last + 1)
'data/logs/log_003.jsonl'
```

Two processes that do this at once will choose the same number. If that can happen, create the file with
`open(path, "x")`, which fails when it already exists.

Decide on padding at the start. A name is only a match if the expression would have written it that way, so a counter without a
width doesn't accept padded names:

```pycon
>>> part = counter("part", suffix=".csv")
>>> part
PathExpr('part_{idx:d}.csv')
>>> part.match("part_12.csv")
Match('part_12.csv', {'idx': 12})
>>> print(part.match("part_012.csv"))
None
```

## Where this leads

- [Changes to one dataset by several jobs](../tutorial/taxi-dataset.md) are the subject of the taxi tutorial.
- [Make a path for every row of a DataFrame](../integrations/polars.md) does the first list in Polars.
- [Describe a directory you already have](existing-trees.md) is for when there is no description to start from.
- API reference: [`counter`][wend.counter], [`PathExpr.compile`][wend.PathExpr.compile],
  [`compile_many`][wend.compile_many], [`CompiledSet`][wend.CompiledSet], [`glob`][wend.glob].

---
description: "Make a path for every row of a Polars DataFrame, with each row checked as render would check it: what is supported, what is refused, and what to use when it is."
---

# Make a path for every row of a DataFrame

You have a DataFrame with a row for each shard, and want a column with its path. In Polars you could join strings: a slash here, some
zero-padding there. Then a null turns up, or a split called `val`, and the column has a plausible path to nowhere.

[`resolve_frame`][wend.frame.resolve_frame] makes the column from an expression whose gaps have the columns' names. Every row is checked by the rules that
[`render`][wend.PathExpr.render] uses, and the strings are then built by Polars.

You need Python 3.14 and the `polars` extra:

```sh
pip install "wend[polars]"
```

Run the examples in order.

## Make the column {#render-a-column-of-paths}

```python
import polars as pl

from wend import Param, Segment, counter
from wend.frame import resolve_frame

root = Param("root")
split = Segment("split", choices={"train", "test"})
filename = counter("shard", width=5, of_total=True, sep="-", suffix=".parquet")
shard = root / split / filename

frame = pl.DataFrame(
    {
        "root": ["data", "data", "/mnt/data", "/mnt/data"],
        "split": ["train", "train", "test", "test"],
        "idx": [0, 1, 0, 1],
        "total": [2, 2, 2, 2],
    }
)
```

```pycon
>>> paths = resolve_frame(shard, frame)
>>> paths.name, paths.dtype
('path', String)
>>> for path in paths:
...     print(path)
data/train/shard-00000-of-00002.parquet
data/train/shard-00001-of-00002.parquet
/mnt/data/test/shard-00000-of-00002.parquet
/mnt/data/test/shard-00001-of-00002.parquet
```

Each is the path that `render` would give for the row:

```pycon
>>> paths.to_list() == [shard.render(row) for row in frame.iter_rows(named=True)]
True
>>> frame.with_columns(path=paths).columns
['root', 'split', 'idx', 'total', 'path']
```

You can pass a `LazyFrame` too. It is collected, because the rows have to be checked.

## One bad row stops it {#every-row-is-checked}

If a row wouldn't render, you get the error and the number of the first bad row, and no paths:

```pycon
>>> bad = frame.with_columns(pl.Series("split", ["train", "val", "test", "test"]))
>>> resolve_frame(shard, bad)
Traceback (most recent call last):
  ...
wend.errors.InvalidBindingError: Row 1: split not in choices
>>> shard.render(root="data", split="val", idx=1, total=2)
Traceback (most recent call last):
  ...
wend.errors.InvalidBindingError: split='val': not one of {'test', 'train'}
```

A null is always refused. `render` would write the word `None` into the name, which is rarely what anyone wants from a column:

```pycon
>>> from wend import P, T
>>> name = Param("name")
>>> note = P("notes") / T(t"note_{name}.txt")
>>> note.render(name=None)
'notes/note_None.txt'
>>> resolve_frame(note, pl.DataFrame({"name": ["a", None]}))
Traceback (most recent call last):
  ...
wend.errors.InvalidBindingError: Row 1: name is null
```

## Untidy roots, and missing columns {#path-columns-are-normalised}

A column of directories is tidied as `pathlib` would tidy it, so `data/` and `./data` become `data`:

```pycon
>>> messy = frame.with_columns(
...     pl.Series("root", ["data/", "./data", "/mnt//data", "/mnt/./data"])
... )
>>> resolve_frame(shard, messy).to_list() == paths.to_list()
True
```

### A gap with no column {#missing-columns-take-defaults}

It takes its default, on every row:

```pycon
>>> total = Param("total", type=int, default=2)
>>> sized_filename = counter(
...     "shard", width=5, of_total=True, sep="-", suffix=".parquet", total=total
... )
>>> sized = root / split / sized_filename
>>> resolve_frame(sized, frame.drop("total")).to_list() == paths.to_list()
True
```

## Columns it refuses, and what to do {#what-it-refuses}

Polars and Python don't always write a value the same way. Dates and floats are two cases. Where wend can't be sure that Polars will give exactly what `render`
gives, it raises `NotImplementedError` and says why:

```pycon
>>> score = Param("score")
>>> checkpoint = root / T(t"model-{score:.3f}.pt")
>>> scores = pl.DataFrame({"root": ["runs", "runs"], "score": [0.91234, 0.8]})
>>> resolve_frame(checkpoint, scores)
Traceback (most recent call last):
  ...
NotImplementedError: Column 'score' of type Float64 cannot be lowered to Polars exactly; use expr.compile().many(rows)
```

The same goes for a conversion such as `!r`, which asks for Python's own way of writing the value:

```pycon
>>> quoted = root / T(t"{name!r}.txt")
>>> resolve_frame(quoted, pl.DataFrame({"root": ["out"], "name": ["a"]}))
Traceback (most recent call last):
  ...
NotImplementedError: {name!r} (!r on a string) cannot be lowered to Polars exactly; use expr.compile().many(rows)
```

The compiled renderer covers these. It is plain Python, takes one mapping for each row, and gives the same paths as `render`:

```pycon
>>> checkpoint.compile().many(scores.iter_rows(named=True))
['runs/model-0.912.pt', 'runs/model-0.800.pt']
```

It does for dates too, which are written as Python writes them:

```pycon
>>> from datetime import date
>>> daily = P("daily") / T(t"{Param('day')}.parquet")
>>> days = pl.DataFrame({"day": [date(2026, 1, 1), date(2026, 1, 2)]})
>>> daily.compile().many(days.iter_rows(named=True))
['daily/2026-01-01.parquet', 'daily/2026-01-02.parquet']
```

In short:

- **Supported:** columns of strings, integers and Booleans; the usual integer and string formats; and `parent`, `with_name`, `with_stem`,
  `with_suffix` and joins that had to wait for a value.
- **Refused:** floats, dates and other types; `!r` and `!a` on strings; a format that is itself a gap; `relative_to` when it has to wait for a
  value; and a column whose values aren't of the declared `type=`.

The [`wend.frame`][wend.frame] reference has the complete list.

## Inside a larger query

[`to_polars`][wend.frame.to_polars] gives you the Polars expression itself, to use in a query of your own:

```pycon
>>> from wend.frame import to_polars
>>> frame.lazy().select(to_polars(shard, frame.schema)).collect().to_series()[0]
'data/train/shard-00000-of-00002.parquet'
```

It builds the paths and **checks nothing**, because it can't see the rows. A row that `render` would refuse gets some path or other, and it can be a
harmful one: a `name` of `../../etc` goes straight in. Use it only on values you have already checked, and never on text from users.

Both functions may warn you about a value that equals the one you declared and is [written differently in the
name](../concepts/parameters.md#values-that-equal-a-choice). The usual cause here is a Boolean column where an integer was declared: `True` equals 1, and is written
`True`.

## Where this leads

- [Find the missing shards](../guides/datasets.md#render-every-expected-path): the same job without Polars, using `compile` and `many`.
- API reference: [`wend.frame`][wend.frame], [`resolve_frame`][wend.frame.resolve_frame],
  [`to_polars`][wend.frame.to_polars], [`PathExpr.compile`][wend.PathExpr.compile].

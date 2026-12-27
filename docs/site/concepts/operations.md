---
description: "Take the parent, suffix or name of a path that isn't filled in yet: when the answer is known at once, when it has to wait for a value, and when it can never be right."
---

# Changing a path before it has values

Beside every chunk of a dataset you want a metadata file: same directory, same name, but `.json`. With a
finished path you would write `path.with_suffix(".json")`, once for each chunk. An expression has the same
method, and one call covers every chunk:

```python
from wend import Param, SubPath, T

root, split = Param("root"), Param("split")
idx = Param("idx", type=int)

shard = root / split / T(t"chunk_{idx:04d}.parquet")
```

```pycon
>>> shard.with_suffix(".json")
PathExpr('{root}/{split}/chunk_{idx:04d}.json')
>>> shard.parent
PathExpr('{root}/{split}')
```

This works because the answer doesn't depend on the values. Whatever the split and the number are, the
name ends in `.parquet` and the directory is `{root}/{split}`. That isn't always so. The question for
this chapter is what happens when it isn't.

## When the answer is already settled {#static-operations}

If the fixed parts of an expression decide the answer, wend works it out there and then:

```pycon
>>> shard.name
Text('chunk_{idx:04d}.parquet')
>>> shard.suffix
Text('.parquet')
>>> shard.with_name("index.json")
PathExpr('{root}/{split}/index.json')
>>> shard.relative_to(root)
PathExpr('{split}/chunk_{idx:04d}.parquet')
```

[`name`][wend.PathExpr.name], [`stem`][wend.PathExpr.stem] and [`suffix`][wend.PathExpr.suffix] are pieces
of text and not paths, so they come back as [`Text`][wend.Text], which has gaps and a `render` of its own.

A gap can drop out altogether. The grandparent of a chunk is `{root}`, whichever split it was in, so the
result no longer asks for one:

```pycon
>>> shard.parent.parent
PathExpr('{root}')
>>> shard.parent.parent.render(root="data")
'data'
```

## When the answer depends on a value {#deferred-operations}

Take a path that ends in a [`SubPath`][wend.SubPath], which may be any number of directories:

```pycon
>>> source = root / SubPath("rel")
>>> source.parent
PathExpr('parent({root}/{rel...})')
```

What is its parent? If `rel` is `a/b`, it is `{root}/a`. If `rel` is empty, the path is the root itself, and
its parent is somewhere *above* it. There is no single answer yet, so wend writes down the question. You can
see it in the pattern, as a call. It is answered by `pathlib` once the values are there:

```pycon
>>> source.parent.render(root="/srv", rel="a/b")
'/srv/a'
>>> source.parent.render(root="/srv", rel="")
'/'
```

Suffixes have the same subtlety, and it is easy to miss. A free-text name may bring its own dots:

```pycon
>>> name = Param("name")
>>> upload = root / "uploads" / name
>>> upload.suffix
Text('{suffix({root}/uploads/{name})}')
>>> upload.suffix.render(root="data", name="photo.tar.gz")
'.gz'
```

Even `{name}.csv` has to wait, although it looks settled. If the name is empty the file is called `.csv`, a
hidden file with no suffix at all. Put any fixed text in front and the doubt goes:

```pycon
>>> (root / T(t"{name}.csv")).suffix
Text('{suffix({root}/{name}.csv)}')
>>> (root / T(t"report_{name}.csv")).suffix
Text('.csv')
```

You can usually ignore whether an operation was settled or left for later, since the rendered path is the
same. It matters when you want to read a path back, because an expression that *starts* with an unanswered
question [can't be matched](matching.md#not-invertible) until you bind its parameters.

## When no value could make it right {#rejected-operations}

Some requests are mistakes whatever the values. Those raise
[`PathOperationError`][wend.PathOperationError] on the line that makes them, and not later when the first
path is rendered:

```pycon
>>> shard.with_suffix("json")
Traceback (most recent call last):
  ...
wend.errors.PathOperationError: Invalid suffix 'json'
>>> from wend import P
>>> P("/").with_name("x")
Traceback (most recent call last):
  ...
wend.errors.PathOperationError: '/' has an empty name
```

It is a `ValueError`, as `pathlib`'s own error is.

## Filling in some of the gaps {#bind-is-partial-evaluation}

A job usually knows some values from the start, such as the root directory, and gets the rest as it goes.
[`bind`][wend.PathExpr.bind] fills in the ones you have and leaves the others open:

```pycon
>>> here = shard.bind(root="data")
>>> here
PathExpr('data/{split}/chunk_{idx:04d}.parquet')
>>> here.bind(split="train", idx=3).is_static
True
```

What you put in a gap can itself have gaps. Binding the root to another expression moves the whole layout
under it, and binding a parameter to a new one renames it:

```pycon
>>> shard.bind(root=P("/mnt") / Param("user"))
PathExpr('/mnt/{user}/{split}/chunk_{idx:04d}.parquet')
>>> shard.bind(split=Param("part"))
PathExpr('{root}/{part}/chunk_{idx:04d}.parquet')
```

## The result is what pathlib would have given {#render-equals-the-pathlib-computation}

Settled now or left for later, an operation has to give the right path in the end. The standard is
`pathlib`: fill in the values first, do the same operations on the finished path, and you must get the same
result.

```pycon
>>> from pathlib import PurePosixPath
>>> shard.with_suffix(".json").relative_to(root).render(root="data", split="train", idx=3)
'train/chunk_0003.json'
>>> finished = PurePosixPath("data") / "train" / f"chunk_{3:04d}.parquet"
>>> str(finished.with_suffix(".json").relative_to("data"))
'train/chunk_0003.json'
```

wend is stricter in one way: it refuses a value that would change the path's *structure* where `pathlib`
would carry on, such as a `/` inside a name, an empty name, or a `..` that climbs out.

And it has one blind spot. If an operation throws part of a path away, a bad value for that part may never be
looked at. After `.parent` has dropped the file's name, nobody checks the number that would have gone in it.

## What this leaves open

`shard` and its `.json` neighbour are now two separate expressions. If the dataset moves, both have to be
changed, unless the second remembers that it came from the first. It does, and [Paths that move
together](relations.md) shows what that is good for.

*Reference:* [`PathExpr`][wend.PathExpr], [`Text`][wend.Text],
[`PathOperationError`][wend.PathOperationError], and SEMANTICS.md
[§5](https://github.com/lmmx/wend/blob/master/docs/SEMANTICS.md#5-operations) (operations, with the exact
rules for when each is settled) and
[§6](https://github.com/lmmx/wend/blob/master/docs/SEMANTICS.md#6-the-reference-value-and-wends-obligations)
(what they must agree with).

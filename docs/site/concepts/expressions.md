---
description: "How to write a path expression from text, parameters and t-strings, and why knowing where the slashes are before any value arrives makes the rest of wend possible."
---

# What an expression keeps

[The last chapter](index.md) said that an expression is a path from before its values went in. This one
is about writing one down. The aim is to be able to look at a line of code and say which parts of the
path are already settled.

## Two ways to write the same description

You can join the pieces with `/`, or write the whole path as one t-string:

```python
from wend import P, Param, T

root, split = Param("root"), Param("split")
idx = Param("idx", type=int)

joined = root / "data" / split / T(t"chunk_{idx:04d}.parquet")
written = T(t"{root}/data/{split}/chunk_{idx:04d}.parquet")
```

They describe the same paths, so they are equal. Choose whichever is easier to read:

```pycon
>>> joined
PathExpr('{root}/data/{split}/chunk_{idx:04d}.parquet')
>>> joined == written
True
```

What is printed is the expression's [`pattern`][wend.PathExpr.pattern]. Everything outside braces is
**literal text**, the same in every path. Everything inside braces is a gap, and the expression keeps
the declaration of each:

```pycon
>>> joined.params
{'root': Param('root'), 'split': Param('split'), 'idx': Param('idx', type=int)}
```

If you start from a plain string, wrap it in [`P`][wend.P] so that the joins that follow are wend's. A
t-string on the right of a `/` then needs no [`T`][wend.T]:

```pycon
>>> name = Param("name")
>>> P("data") / t"{name}.csv"
PathExpr('data/{name}.csv')
```

A `str` joined with `/` follows `pathlib`'s rules. It may hold several directories, and an absolute
one replaces what came before:

```pycon
>>> P("data") / "raw/2026"
PathExpr('data/raw/2026')
>>> P("data") / "/srv"
PathExpr('/srv')
```

## The slashes are settled before the values arrive {#how-a-t-string-is-split}

Look again at `{root}/data/{split}/chunk_{idx:04d}.parquet`. You don't know the split or the number, but
you do know that the last piece is the file's name and that `{split}` is its directory. So does wend. It
cuts the text at every `/` when you write it, so questions about structure don't have to wait for
values:

```pycon
>>> T(t"reports/{split}/{name}.csv").parent
PathExpr('reports/{split}')
```

For that to stay true, a value that arrives later must not bring slashes of its own. A name of
`2026/q1` would turn one piece into two, and the "directory" above would be wrong. So wend refuses it:

```pycon
>>> T(t"{name}.csv").render(name="a/b")
Traceback (most recent call last):
  ...
wend.errors.InvalidBindingError: {name} formats 'a/b' to 'a/b', which contains a separator
```

Much of wend rests on this one rule. It is why a path can be read back, why a file name from a stranger
can't leave its directory, and why two descriptions can be compared. Where you do want a value to hold
several directories, you say so when you declare the gap, and
[the next chapter](parameters.md) shows how.

## A gap can be a whole piece, or part of one {#path-operands-and-formatted-fields}

In `t"{root}/data/{split}"`, each gap fills a whole piece between slashes. wend calls that a **path
operand**, and joins its value the way `/` would. `T(t"{root}/data")` and `root / "data"` are the same
expression.

In `t"chunk_{idx:04d}"` the gap is part of a name. That is a **formatted field**: the value is turned
into text exactly as an f-string would, with any `:04d` or `!r`, and the text becomes part of the
name. A gap with a format or conversion is always one of these, even when it stands alone.

The difference shows in one case that catches people out. If a value is empty, an f-string leaves the
slash that followed it, and a relative path becomes an absolute one:

```pycon
>>> from pathlib import Path
>>> value = ""
>>> Path(f"{value}/data")
PosixPath('/data')
>>> T(t"{root}/data").render(root=value)
'data'
```

wend joined an empty path to `data`, as `Path("") / "data"` would. This is one of the few places where a
template and an f-string differ, and [SEMANTICS.md
§4.1](https://github.com/lmmx/wend/blob/master/docs/SEMANTICS.md#41-differences-from-formatting-the-t-string-as-an-f-string)
lists them all.

## If you type `f` for `t`

It is an easy slip, and a bad one: an f-string would turn the gap into text before wend ever saw it. wend
notices, and says what to write:

```pycon
>>> P(f"{root}/data")
Traceback (most recent call last):
  ...
TypeError: A Param was formatted into a plain string (an f-string or str.format); use a t-string instead, e.g. T(t'chunk_{idx:04d}')
```

## When the format is itself a gap {#dynamic-format-specs}

Some datasets choose the padding when they are created: four digits for a small one, six for a large
one. The width can be a parameter too:

```python
width = Param("width", type=int)
chunk = T(t"chunk_{idx:0{width}d}.parquet")
```

```pycon
>>> chunk.render(idx=7, width=6)
'chunk_000007.parquet'
```

A name can't be read back while the width is unknown, because `chunk_000007` alone doesn't say what
padding was asked for. Bind the width first, and it can:

```pycon
>>> chunk.bind(width=6).match("chunk_000007.parquet")
Match('chunk_000007.parquet', {'idx': 7})
```

## What this leaves open

You can now write down which parts of a path are fixed. The gaps are still quite trusting: `split`
would accept `validation`, or `trian`. [What a value may do to a path](parameters.md) is about how to
say what belongs in each.

*Reference:* [`P`][wend.P], [`T`][wend.T], [`PathExpr`][wend.PathExpr], and [SEMANTICS.md
§1](https://github.com/lmmx/wend/blob/master/docs/SEMANTICS.md#1-terms) (terms) and
[§4](https://github.com/lmmx/wend/blob/master/docs/SEMANTICS.md#4-templates) (templates).

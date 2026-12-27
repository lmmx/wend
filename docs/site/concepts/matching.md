---
description: "How a path is read back into the values that made it, why every reading is checked, and why a name that can be read two ways raises an error where a regular expression would pick one."
---

# From values to a path, and back

Someone hands you a file called `chunk_0007.parquet` and asks which chunk it is. You answer without
thinking, because you know how the names are made. An expression knows that too:

```python
from wend import P, Param, T

idx = Param("idx", type=int)
chunk = P("data") / T(t"chunk_{idx:04d}.parquet")
```

```pycon
>>> chunk.render(idx=7)
'data/chunk_0007.parquet'
>>> chunk.match("data/chunk_0007.parquet")
Match('data/chunk_0007.parquet', {'idx': 7})
```

[`render`][wend.PathExpr.render] goes from values to a path. [`match`][wend.PathExpr.match] goes from a
path to the values. The first is the easy direction, since there is always one answer. Going back there
may be none, or more than one, and this chapter is mostly about those two cases.

## Going out: ways to give the values

`render` returns a `str`, and [`resolve`][wend.PathExpr.resolve] a `pathlib.Path`, or another path class
if you ask for one. You can give values as keywords, as a mapping, or as an object whose fields have the
parameters' names, such as a dataclass:

```pycon
>>> from pathlib import PurePosixPath
>>> chunk.render({"idx": 7})
'data/chunk_0007.parquet'
>>> chunk.resolve(idx=7, cls=PurePosixPath)
PurePosixPath('data/chunk_0007.parquet')
```

A keyword wins over a mapping or an object. A gap with no value takes its default, if it has one, and
otherwise you are told:

```pycon
>>> chunk.render()
Traceback (most recent call last):
  ...
wend.errors.MissingBindingError: Missing bindings: ['idx']
```

A value that doesn't suit its gap raises [`InvalidBindingError`][wend.InvalidBindingError], as in [the
last chapter](parameters.md).

## Coming back: a reading is checked before you get it {#matches-are-verified}

Is `chunk_007.parquet` chunk 7? It has the right look, but this expression would never have written it.
It pads to four digits, so chunk 7 is `chunk_0007`:

```pycon
>>> print(chunk.match("data/chunk_007.parquet"))
None
```

Before `match` returns anything, it renders the values again and compares the result with the path. If
the two differ, there is no match. So a `Match` always renders back to the path it came from, and a file
made by some other program, with nearly the right name, isn't mistaken for one of yours.

The check works in your favour too. Four digits is a minimum, and the expression writes chunk 12345 with
five, so it reads five:

```pycon
>>> chunk.match("data/chunk_12345.parquet")
Match('data/chunk_12345.parquet', {'idx': 12345})
```

The path is tidied first, as `pathlib` does it, so `data//chunk_0007.parquet` matches as well.

What you get is a [`Match`][wend.Match]: a read-only mapping from names to values, with the path as
`.path`. Values have the type you declared. If you declared none, the format decides, so a hexadecimal
gap gives a number and a plain one gives text:

```pycon
>>> n, label = Param("n"), Param("label")
>>> T(t"run_{n:x}").match("run_1f")
Match('run_1f', {'n': 31})
>>> T(t"run_{label}").match("run_1f")
Match('run_1f', {'label': '1f'})
```

[`glob`][wend.PathExpr.glob] checks every file it finds in the same way.

## A path that can be read two ways is an error {#ambiguity-is-an-error}

A release directory holds files named after a tool and an extension:

```python
stem, ext = Param("stem"), Param("ext")
dist = P("dist") / T(t"{stem}.{ext}")
```

```pycon
>>> dist.match("dist/tool.whl")
Match('dist/tool.whl', {'stem': 'tool', 'ext': 'whl'})
```

Now try `tool-1.0.tar.gz`. It has three dots. Is the extension `gz`, `tar.gz` or `0.tar.gz`? You know,
because you know what a tarball is. Nothing in the expression says so, and all three pairs of values
would have produced this name:

```pycon
>>> dist.match_all("dist/tool-1.0.tar.gz")
[{'stem': 'tool-1', 'ext': '0.tar.gz'}, {'stem': 'tool-1.0', 'ext': 'tar.gz'}, {'stem': 'tool-1.0.tar', 'ext': 'gz'}]
```

A regular expression would quietly choose one, according to which part is greedy. `match` stops:

```pycon
>>> dist.match("dist/tool-1.0.tar.gz")
Traceback (most recent call last):
  ...
wend.errors.AmbiguousMatchError: 'dist/tool-1.0.tar.gz' matches ambiguously: ...
```

The way out is to tell the expression what you know. If the only extensions are `whl` and `tar.gz`, there
is one reading left:

```pycon
>>> known = Param("ext", choices={"whl", "tar.gz"})
>>> package = P("dist") / T(t"{stem}.{known}")
>>> package.match("dist/tool-1.0.tar.gz")
Match('dist/tool-1.0.tar.gz', {'stem': 'tool-1.0', 'ext': 'tar.gz'})
```

Binding one of the gaps works too, when you know its value:

```pycon
>>> dist.bind(ext="gz").match("dist/tool-1.0.tar.gz")
Match('dist/tool-1.0.tar.gz', {'stem': 'tool-1.0.tar'})
```

The same trouble comes from two text gaps with nothing between them, `{a}{b}`, and from an open starting
directory followed by a [`SubPath`][wend.SubPath], where nothing marks the end of one and the start of
the other. If you see this error while designing a layout, take it seriously. The names don't hold enough to
tell your files apart by.

`glob` raises the error for the first such file it finds. Pass `ambiguous="skip"` to leave those files
out, or a function to be given each one ([`wend.glob`][wend.glob]).

## Some expressions can't be read back at all {#not-invertible}

Sometimes there is nothing to read *from*. The next chapter shows how to take the parent of a path before
it has values. If the last part of that path could be any number of directories, the values are lost once
the parent is taken: many different values lead to `/srv/a`.

```pycon
>>> from wend import SubPath
>>> root, rel = Param("root"), SubPath("rel")
>>> up = (root / rel).parent
>>> up.match("/srv/a")
Traceback (most recent call last):
  ...
wend.errors.NotInvertibleError: 'parent({root}/{rel...})' starts with a deferred 'parent'; bind its parameters before matching
```

[`NotInvertibleError`][wend.NotInvertibleError] names the part at fault. With the values bound there is
nothing left to work out, and matching becomes a plain comparison:

```pycon
>>> up.bind(root="/srv", rel="a/b").match("/srv/a")
Match('/srv/a', {})
```

A [format that is itself a gap](expressions.md#dynamic-format-specs) has the same problem, and the same
cure.

## What this leaves open

So far each expression has described one kind of file. Real layouts have files that go together: a chunk
and its metadata, a page and its source. [Changing a path before it has
values](operations.md) makes the second from the first.

*Reference:* [`PathExpr.render`][wend.PathExpr.render], [`PathExpr.resolve`][wend.PathExpr.resolve],
[`PathExpr.match`][wend.PathExpr.match], [`PathExpr.match_all`][wend.PathExpr.match_all],
[`Match`][wend.Match], [`bindings`][wend.bindings], and SEMANTICS.md
[§7](https://github.com/lmmx/wend/blob/master/docs/SEMANTICS.md#7-matching) (matching) and
[§3.2](https://github.com/lmmx/wend/blob/master/docs/SEMANTICS.md#32-environments) (where values come from).

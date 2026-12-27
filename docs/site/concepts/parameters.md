---
description: "How to say what belongs in each gap of a path: one name or several directories, a type, a list of choices, a default. And why a value for one name can never lead somewhere else."
---

# What a value may do to a path

A web app keeps its images in `/srv/static`, and the name of the image comes from the address the visitor
typed. Joining the two looks harmless until someone types this:

```pycon
>>> from pathlib import Path
>>> Path("/srv/static") / "../../etc/passwd"
PosixPath('/srv/static/../../etc/passwd')
```

You meant the visitor's text to be the *name of a file in this directory*. `pathlib` can't know that. It
was given two paths and joined them. In wend the intention is part of the description:

```python
from wend import P, Param

asset = P("/srv/static") / Param("name")
```

```pycon
>>> asset.render(name="logo.png")
'/srv/static/logo.png'
>>> asset.render(name="../../etc/passwd")
Traceback (most recent call last):
  ...
wend.errors.InvalidBindingError: name='../../etc/passwd' is not a single path segment; declare 'name' with SubPath('name') to bind multi-segment paths
```

A **segment** is one piece of a path between slashes. After the start of an expression, a parameter is
one segment unless you say otherwise. This chapter is about what else you can say.

## How much of the path the value may be {#the-four-kinds}

The first choice is how many pieces a value may bring. There are four answers, called **kinds**:

| the value is | write | and it accepts |
|---|---|---|
| one name | `Segment("split")`, or `Param(...)` after the start | exactly one segment: not empty, no `/`, not `.` or `..` |
| some directories below here | `SubPath("rel")` | a relative path of any length, even none, without `..` |
| the place everything starts from | `Param("root")` at the start, or `AnyPath("root")` | any path, joined by `pathlib`'s rules |
| a place that must be absolute | `Absolute("home")` | an absolute path |

A plain [`Param`][wend.Param] takes the usual meaning for where it stands: a starting directory at the
start, a single name anywhere else. The others mean the same wherever you use them.

Source code is a good case for the second kind. A module can be any number of packages deep, including
none, so one segment is too strict:

```python
from wend import SubPath, T

root, rel, stem = Param("root"), SubPath("rel"), Param("stem")
module = root / "src" / rel / T(t"{stem}.py")
```

```pycon
>>> module
PathExpr('{root}/src/{rel...}/{stem}.py')
>>> module.render(root="project", rel="pkg/sub", stem="io")
'project/src/pkg/sub/io.py'
>>> module.render(root="project", rel="", stem="setup")
'project/src/setup.py'
```

The `...` in the pattern marks the gap that can hold several directories. It may go down as far as it
likes, and still not up:

```pycon
>>> module.render(root="project", rel="../..", stem="setup")
Traceback (most recent call last):
  ...
wend.errors.InvalidBindingError: rel='../..' must not contain '..'
```

An [`Absolute`][wend.Absolute] parameter is for places like a home directory, where a relative path means
that something upstream went wrong:

```pycon
>>> from wend import Absolute
>>> home = Absolute("home")
>>> (home / ".config").render(home="/home/a")
'/home/a/.config'
>>> (home / ".config").render(home="home/a")
Traceback (most recent call last):
  ...
wend.errors.InvalidBindingError: home='home/a' must be an absolute path
```

Kinds are for gaps that fill a whole piece. A gap inside a name, like `{stem}` in `{stem}.py`, is always
text within that one piece.

## What this keeps in, and what it doesn't {#why-a-segment-cannot-traverse}

A segment or sub-path value can't contain `..` or start from `/`. So if the text before it is a directory
you chose, every path you can render lies at or below that directory. This is a property of how paths are
rendered, not a check you have to remember, and wend's tests try to break it with random expressions
([SEMANTICS.md
§8](https://github.com/lmmx/wend/blob/master/docs/SEMANTICS.md#8-what-is-guaranteed-by-construction-and-what-is-only-tested)).

The property belongs to the *text* of the path, and to *bound* values. Four things are outside it:

- **A starting directory.** `Param` at the start, `AnyPath` and `Absolute` are for choosing the place,
  so a value for them can lead anywhere. If that value comes from outside, add
  [`Under`][wend.Under], which refuses a result outside a base you name
  ([What must be true on the disk](effects.md#conditions-that-need-no-filesystem)).
- **Text you join yourself.** A `str` after `/` is part of your program, and wend trusts it as it trusts
  the rest of your code. Bind values from outside, and don't join them:

    ```pycon
    >>> asset / "../../etc"
    PathExpr('/srv/static/{name}/../../etc')
    ```

- **The disk.** A symbolic link inside `/srv/static` can point elsewhere, and the text of the path won't
  show it.
- **Windows.** wend divides paths at `/`, so a value with a backslash in it is one piece here and several
  there. Windows paths aren't part of [its
  contract](https://github.com/lmmx/wend/blob/master/docs/SEMANTICS.md) yet.

There is one more case to know about. A sub-path may be empty, and then the path *is* the base. Ask for
its parent or change its suffix, and it is the base's own name that changes, as it would be in `pathlib`:

```pycon
>>> page = P("/srv/static") / SubPath("page")
>>> page.with_suffix(".html").render(page="docs/intro")
'/srv/static/docs/intro.html'
>>> page.with_suffix(".html").render(page="")
'/srv/static.html'
```

Where that matters, use a segment, which is never empty, or declare `Under` on the result. [Accept file
names from users](../guides/untrusted-input.md) works through all of this for an upload service.

## Which values make sense {#type-choices-and-default}

A kind says how much path a value may be. You often know more: that a split is one of two words, that an
index is a number, that nearly every dataset has 100 parts.

```python
from wend import Segment

split = Segment("split", choices={"train", "test"})
idx = Param("idx", type=int)
total = Param("total", type=int, default=100)

shard = P("data") / split / T(t"chunk_{idx:04d}-of-{total:04d}.parquet")
```

These catch mistakes on the way out:

```pycon
>>> shard.render(split="train", idx=7)
'data/train/chunk_0007-of-0100.parquet'
>>> shard.render(split="val", idx=7)
Traceback (most recent call last):
  ...
wend.errors.InvalidBindingError: split='val': not one of {'test', 'train'}
```

and they say how to read a name on the way back:

```pycon
>>> shard.match("data/test/chunk_0003-of-0100.parquet")
Match('data/test/chunk_0003-of-0100.parquet', {'split': 'test', 'idx': 3, 'total': 100})
```

- **`type=`** is checked with `isinstance`. When reading, it decides what you get: an `int`, a member of
  an `Enum`, or a `Path` for `type=Path` at the start. Only `Param` and `Segment` take it, since the
  others always hold paths.
- **`choices=`** lists every value allowed. When reading, it can also settle a name that would otherwise
  have two readings, as [the next chapter](matching.md#ambiguity-is-an-error) shows.
- **`default=`** is used when you render without giving a value.

### A default fills in, and never assumes {#defaults}

A default applies when a path is *rendered*, and nowhere else. It would be wrong for reading: a file named
`chunk_0003.parquet` doesn't say it is one of 100, and pretending that it does would invent a fact.

```pycon
>>> print(shard.match("data/test/chunk_0003.parquet"))
None
```

For the same reason `glob` reads the total from each file it finds, and
[`bind`][wend.PathExpr.bind] leaves the gap open. To fill the defaults in on purpose, bind them:

```pycon
>>> sorted(shard.required_params())
['idx', 'split']
>>> shard.bind(shard.defaults)
PathExpr('data/{split}/chunk_{idx:04d}-of-0100.parquet')
```

A default has to be a value that its own parameter would accept, and that is checked when you declare it.
Declaring two different parameters under one name in one expression raises
[`ParamConflictError`][wend.ParamConflictError].

### When an equal value writes a different name {#values-that-equal-a-choice}

A column of vendor numbers, 1 and 2, has a missing value in it. pandas then reads the whole column as
floats, and `1` arrives as `1.0`. In Python those are equal, so `1.0` *is* one of the choices. As text
they differ, and that is the text that names your file:

```python
import warnings

from wend import WendWarning

vendor = Param("vendor", choices={1, 2})
trips = P("trips") / T(t"{vendor}.parquet")
```

```pycon
>>> trips.render(vendor=1)
'trips/1.parquet'
>>> with warnings.catch_warnings(record=True) as caught:
...     warnings.simplefilter("always")
...     print(trips.render(vendor=1.0))
trips/1.0.parquet
>>> print(caught[0].message)
vendor=1.0 renders '1.0' in {vendor}, but the choice 1 renders '1'. A later release will refuse it: bind 1, or declare 1.0 as the choice to keep this path
```

The same can happen with `type=int`, because `True` counts as an `int` and is written `True`. With a
number format, as in `{n:d}`, both are written `1` and there is nothing to warn about. A later release will
refuse what warns now ([SEMANTICS.md
§3.3](https://github.com/lmmx/wend/blob/master/docs/SEMANTICS.md#33-values-that-stand-for-others)). To
find such values in your own tests, turn the warning into an error with
`warnings.filterwarnings("error", category=WendWarning)`.

## What this leaves open

An expression now says what is fixed and what belongs in each gap. That is enough to read a name
backwards, as `match` just did. [From values to a path, and back](matching.md) looks at how far that can
be trusted.

*Reference:* [`Param`][wend.Param], [`Segment`][wend.Segment], [`SubPath`][wend.SubPath],
[`AnyPath`][wend.AnyPath], [`Absolute`][wend.Absolute], [`Kind`][wend.Kind], and SEMANTICS.md
[§2](https://github.com/lmmx/wend/blob/master/docs/SEMANTICS.md#2-position-of-a-parameter-operand)
(position), [§3](https://github.com/lmmx/wend/blob/master/docs/SEMANTICS.md#3-values-of-parameter-operands)
(values) and [§3.1](https://github.com/lmmx/wend/blob/master/docs/SEMANTICS.md#31-defaults) (defaults).

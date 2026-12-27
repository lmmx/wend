---
description: "Say what must be true of a file before a job uses it and after, and have the disk checked at those two moments: conditions, steps, and why a check is only about the instant it ran."
---

# What must be true on the disk

A nightly job reads `raw/mon.csv` and writes a cleaned copy to `clean/mon.csv`. It rests on some
assumptions. The raw file is there. The clean one isn't, because nobody wants last night's work overwritten. When
the job ends, the clean file exists. Usually these live in the author's head, and come to light as a traceback
from the middle of the job, after half the work is done.

To follow along, make Monday's raw file:

```python
from pathlib import Path

Path("data/raw").mkdir(parents=True)
Path("data/raw/mon.csv").write_text("a,b\n1,2\n")
```

In wend an assumption about a file can be part of its description:

```python
from wend import Absent, Creatable, Exists, File, P, Param, Readable, T

root, day = Param("root"), Param("day")

src = (P(root) / "raw" / T(t"{day}.csv")).requires(File, Exists, Readable)
dst = (P(root) / "clean" / T(t"{day}.csv")).requires(Absent, Creatable)
dst = dst.ensures(File, Exists)
```

[`requires`][wend.PathExpr.requires] says what must be true before the file is used.
[`ensures`][wend.PathExpr.ensures] says what will be true once the job has done its work. The words in the
brackets are **conditions**.

## Declaring is not checking {#pure-operations-and-effects}

Writing those lines looked at nothing. Rendering looks at nothing either, so it will name a file for Tuesday
although there isn't one:

```pycon
>>> src.render(root="data", day="tue")
'data/raw/tue.csv'
```

The disk is read when you ask for a check:

```pycon
>>> src.check(root="data", day="mon")
PosixPath('data/raw/mon.csv')
>>> src.check(root="data", day="tue")
Traceback (most recent call last):
  ...
wend.errors.MissingPathError: 'data/raw/tue.csv' does not exist (required: Exists)
```

[`check`][wend.PathExpr.check] tests what a path requires, and [`confirm`][wend.PathExpr.confirm] what it
ensures. It is a small distinction with a large use. You can build, combine and compare descriptions in a
test or on a laptop, with none of the files present. And when a line of code *can* fail because of the disk,
you can see it.

Everything in the earlier chapters is of the first sort. These are of the second:

| this reads the disk | to |
|---|---|
| [`glob`][wend.PathExpr.glob] | find the files a description fits |
| [`check`][wend.PathExpr.check], [`confirm`][wend.PathExpr.confirm] and [`Step`][wend.Step] | test conditions |
| [`PathUnion.first`][wend.PathUnion.first] | take the first of several places that has the file |
| [`Tree.validate`][wend.schema.Tree.validate], [`infer`][wend.infer.infer] | compare a directory with its description, or suggest one |
| [`Ledger`][wend.lineage.Ledger] | record what was made from what, and notice changes |

Of these, `Ledger` also writes its own record file. [`Tree.scaffold`][wend.schema.Tree.scaffold] is the one operation that makes
the directories (and, if asked, empty files) you described. It never overwrites anything.

## The conditions

| say | when the path |
|---|---|
| [`Exists`][wend.Exists] | must be there (following symbolic links) |
| [`Absent`][wend.Absent] | must not be there, not even as a broken link |
| [`File`][wend.File], [`Dir`][wend.Dir] | must be a file, or a directory, *if* it is there |
| [`Readable`][wend.Readable] | must be there, and you may read it |
| [`Listable`][wend.Listable] | must be a directory whose contents you may list |
| [`Writable`][wend.Writable] | may be overwritten if it is there, or created if not |
| [`Creatable`][wend.Creatable] | is there, or could be made: the nearest directory above it accepts new entries |
| [`Under(base)`][wend.Under] | must be inside `base`, even after following symbolic links |

`File` alone doesn't say that the file exists, which is why you will often see it with `Exists`. Asking for
two things that can't both hold, such as `Exists` and `Absent`, raises an error as you write it.

Conditions don't change which path is described, so an expression equals the same one without them:

```pycon
>>> src == P(root) / "raw" / T(t"{day}.csv")
True
```

### Two that apply before the disk is read {#conditions-that-need-no-filesystem}

`Under` is partly about the text of a path, and that part is enforced whenever the path is rendered. A value
can't lead outside the base with `..` or by being absolute:

```pycon
>>> from wend import AnyPath, Under
>>> upload = (P(root) / AnyPath("rel")).requires(Under(P(root)))
>>> upload.render(root="/srv", rel="a/b.txt")
'/srv/a/b.txt'
>>> upload.render(root="/srv", rel="../etc/passwd")
Traceback (most recent call last):
  ...
wend.errors.ContainmentError: '/srv/../etc/passwd' is not under '/srv' (required: Under('{root}'))
```

A symbolic link can still lead outside, and only `check` looks for that.

And nothing can be inside a file. If you join something below a path you called a `File`, you hear of it at once:

```pycon
>>> src / "x"
Traceback (most recent call last):
  ...
wend.errors.PathOperationError: '{root}/raw/{day}.csv' is declared a File: nothing can be joined below it
```

## A step checks at both ends {#steps}

The clean-up job has two paths and one `day`. A [`Step`][wend.Step] holds them together:

```pycon
>>> from wend import Step
>>> convert = Step(src=src, dst=dst)
>>> with convert(root="data", day="mon") as p:
...     p["dst"].parent.mkdir()
...     _ = p["dst"].write_text(p["src"].read_text().upper())
>>> Path("data/clean/mon.csv").read_text()
'A,B\n1,2\n'
```

On the way into the `with` block, everything required is checked, and you are given the finished paths. On the way
out, everything ensured is checked. The code between is yours, and if it raises an exception, that is the one you
get. Run it again, and it stops before touching
anything, since the clean file is no longer absent:

```pycon
>>> with convert(root="data", day="mon") as p:
...     print("not reached")
Traceback (most recent call last):
  ...
wend.errors.PathExistsError: 'data/clean/mon.csv' already exists (required: Absent)
```

[Run a step safely](../guides/pipelines.md) follows one job through a rerun, a missing input and a step that
forgets to write its output.

From the conditions, wend can also say what each path is *for*:

```pycon
>>> convert.effects()
[<src: read {root}/raw/{day}.csv>, <dst: create {root}/clean/{day}.csv>]
```

It worked that out from what you declared. It hasn't watched the code, and if the code also writes a log
somewhere, this list won't say so. The next chapter depends on that list.

When you know some values early, [`bind`][wend.conditions.Step.bind] gives a step with those filled in:

```pycon
>>> monday = convert.bind(day="mon")
>>> monday.paths["dst"].pattern
'{root}/clean/mon.csv'
```

## A check is about one moment {#checks-are-point-in-time}

Between the check and the line that opens the file, another program can delete it. wend can't prevent that, and no
library that checks first and acts second can. A passed check says *it was so when I looked*.

So conditions are good at catching mistakes: a missing input, a rerun that would overwrite, a step that never
wrote its result. They are not a lock, and they are no protection against someone who is trying to get
past them. If another process may be changing the same files, handle the failure where you open the file as
well.

Permissions are reported for the real user of the process.

### Passing a check on to a function {#what-a-type-checker-sees}

A function that reads a file may want to insist that somebody has checked it. [`checked`][wend.PathExpr.checked]
does what `check` does, and returns a record of what was found, which a function can ask for by type:

```python
from typing import Literal

from wend import Checked


def load(src: Checked[Literal["file", "read"]]) -> bytes:
    with open(src, "rb") as f:
        return f.read()
```

```pycon
>>> load(src.checked(root="data", day="mon"))
b'a,b\n1,2\n'
```

Pyright and ty accept that call because `src` requires `File` and `Readable`. They reject a plain path, or a
record of other conditions. ([`confirmed`][wend.PathExpr.confirmed] does the same for what is ensured.) The
record is about the past, like any check. It stays valid as a *type* after the file has been deleted, so `load`
must still be ready for that.

## When a condition fails {#errors}

Each failure has its own exception, and most are also the built-in one you would expect, so code that
already catches `FileNotFoundError` keeps working:

| exception | is also a | because |
|---|---|---|
| [`MissingPathError`][wend.MissingPathError] | `FileNotFoundError` | something that must exist doesn't |
| [`PathExistsError`][wend.PathExistsError] | `FileExistsError` | something that must be absent is there |
| [`CapabilityError`][wend.CapabilityError] | `PermissionError` | it can't be read, written, created or listed |
| [`WrongKindError`][wend.WrongKindError] | | it is a directory where a file was wanted, or the reverse |
| [`ContainmentError`][wend.ContainmentError] | `ValueError`, through [`InvalidBindingError`][wend.InvalidBindingError] | it is outside the base it must be under |
| [`NoAlternativeError`][wend.NoAlternativeError] | `FileNotFoundError` | none of a union's places will do |

All of them are [`ConditionError`][wend.ConditionError]s, and record the `path` and the `condition` that failed.

## Disks that aren't local {#other-filesystems}

Checks and searches use the local disk unless you pass `fs=`. With the `fsspec` extra,
[`url_to_fs`][wend.fs.url_to_fs] gives you an object store to pass to `glob`, `infer`, the checks, `Step` and
`first`. `Tree.validate`, `Tree.scaffold` and `Ledger` are local only. An object store can't always say whether
you could write to it, and then the check reports that it can't tell.

## What this leaves open

A step guards one job against the state of the disk. It says nothing about the *other* jobs: whether one is
about to delete this one's input, or two will write the same output. That can't be seen by looking at the disk
beforehand, because it hasn't happened yet. It can be seen in the descriptions.
[What steps do to each other](interference.md) reads it from there.

*Reference:* [`wend.conditions`][wend.conditions], [`Step`][wend.Step],
[`PathExpr.check`][wend.PathExpr.check], [`PathExpr.confirm`][wend.PathExpr.confirm],
[`wend.errors`][wend.errors], and SEMANTICS.md
[§10](https://github.com/lmmx/wend/blob/master/docs/SEMANTICS.md#10-conditions) (conditions, and what each
means on an object store).

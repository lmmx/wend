---
description: "Make a job that refuses to start without its input, refuses to overwrite its output, and notices if it finished without writing anything, by declaring what it needs and what it promises."
---

# Run a step safely

A job runs every night. It reads the day's sensor readings, drops the rows with no value, and writes a clean copy. Most nights
it is fine. This guide is about the other nights: it is run twice, the readings haven't arrived, or it finishes without an
error and without a file.

For each you could write an `if`. Here you declare what the step needs and what it promises, and wend makes the checks at the
right moments. The conditions are explained in [What must be true on the disk](../concepts/effects.md). This guide uses them on one
job from start to finish.

It needs Python 3.14 and wend, with no extras. Run the examples in order, in an empty directory.

## Declare what the step needs and promises

```python
from wend import Absent, Creatable, Exists, File, P, Param, Readable, Step, T

root, day = Param("root"), Param("day")

raw = (P(root) / "raw" / T(t"{day}.csv")).requires(File, Exists, Readable)
clean = (P(root) / "clean" / T(t"{day}.csv")).requires(Absent, Creatable)
clean = clean.ensures(File, Exists)

convert = Step(raw=raw, clean=clean)
```

Read it as three sentences. The raw file must be there, and be a file that can be read. The clean file must *not* be there, and it
must be possible to make it. When the step is over, the clean file is there.

[`Step`][wend.Step] ties the two paths to one `root` and one `day`. It can tell you what each is for, going by the conditions:

```pycon
>>> convert
Step(raw='{root}/raw/{day}.csv', clean='{root}/clean/{day}.csv')
>>> convert.effects()
[<raw: read {root}/raw/{day}.csv>, <clean: create {root}/clean/{day}.csv>]
```

## Write the job as you would anyway

The code that does the work is ordinary Python with two ordinary paths. It doesn't need to know about wend:

```python
import csv
from pathlib import Path


def drop_missing(src: Path, dst: Path) -> None:
    with src.open(newline="") as f:
        rows = [row for row in csv.DictReader(f) if row["temp_c"].strip()]
    dst.parent.mkdir(parents=True, exist_ok=True)
    with dst.open("w", newline="") as f:
        out = csv.DictWriter(f, fieldnames=["station", "temp_c"])
        out.writeheader()
        out.writerows(rows)


Path("data/raw").mkdir(parents=True)
Path("data/raw/2026-10-17.csv").write_text("station,temp_c\nA,11.5\nB,\nC,9.0\n")
```

## An ordinary night

Give the step its values, and use it in a `with` statement. Going in, it checks what is required and hands you the
paths. Coming out, it checks what was promised:

```pycon
>>> with convert(root="data", day="2026-10-17") as p:
...     print(p)
...     drop_missing(p["raw"], p["clean"])
{'raw': PosixPath('data/raw/2026-10-17.csv'), 'clean': PosixPath('data/clean/2026-10-17.csv')}
>>> print(Path("data/clean/2026-10-17.csv").read_text())
station,temp_c
A,11.5
C,9.0
<BLANKLINE>
```

## It runs twice

The clean file is there now, and it was required to be absent. The second run stops before your code starts, and last night's file is
untouched:

```pycon
>>> with convert(root="data", day="2026-10-17") as p:
...     drop_missing(p["raw"], p["clean"])
Traceback (most recent call last):
  ...
wend.errors.PathExistsError: 'data/clean/2026-10-17.csv' already exists (required: Absent)
```

[`PathExistsError`][wend.PathExistsError] is also a `FileExistsError`. That makes it easy to catch up after a few missed nights: run
the step for every raw file, and let it turn down the days that are done.

```python
Path("data/raw/2026-10-18.csv").write_text("station,temp_c\nA,12.0\nB,10.5\n")
```

```pycon
>>> for m in raw.glob(root="data"):
...     try:
...         with convert(m) as p:
...             drop_missing(p["raw"], p["clean"])
...     except FileExistsError:
...         print("skipped", m["day"])
...     else:
...         print("converted", m["day"])
skipped 2026-10-17
converted 2026-10-18
```

`raw.glob` finds the raw files, and each result holds the `root` and `day` that the step needs, so you can pass it straight in.

## The input never came

There is no file for the 19th, and again nothing runs:

```pycon
>>> with convert(root="data", day="2026-10-19") as p:
...     drop_missing(p["raw"], p["clean"])
Traceback (most recent call last):
  ...
wend.errors.MissingPathError: 'data/raw/2026-10-19.csv' does not exist (required: Exists)
```

To ask in advance without running anything, use [`check`][wend.conditions.Step.check]. Once the file arrives, it passes and gives you
the paths:

```python
Path("data/raw/2026-10-19.csv").write_text("station,temp_c\n")
```

```pycon
>>> convert.check(root="data", day="2026-10-19")
{'raw': PosixPath('data/raw/2026-10-19.csv'), 'clean': PosixPath('data/clean/2026-10-19.csv')}
```

## It finishes, and there is no output

This is the failure that usually goes unnoticed. The code returned, so the scheduler reports success. Here the body does nothing:

```pycon
>>> with convert(root="data", day="2026-10-19") as p:
...     pass
Traceback (most recent call last):
  ...
wend.errors.MissingPathError: 'data/clean/2026-10-19.csv' does not exist (required: Exists)
```

The error comes from the promise and not from your code. If your code raises an exception of its own, you get that one, and the promise
isn't checked. [`confirm`][wend.conditions.Step.confirm] checks the promise by itself.

wend checks that the file *exists*. A step that dies halfway through writing can leave half a file, and an existing half-file meets the
promise. If that matters, write to a temporary name and rename it at the end.

## You do want to overwrite

Refusing to overwrite is a choice you made with `Absent`. For a step that should replace its output, ask for
[`Writable`][wend.Writable], which is satisfied by a file you can write to, or by the possibility of making one:

```pycon
>>> from wend import Writable
>>> output = (P(root) / "clean" / T(t"{day}.csv")).requires(Writable)
>>> rebuild = Step(raw=raw, clean=output.ensures(File, Exists))
>>> rebuild.effects()
[<raw: read {root}/raw/{day}.csv>, <clean: create, write {root}/clean/{day}.csv>]
>>> with rebuild(root="data", day="2026-10-17") as p:
...     drop_missing(p["raw"], p["clean"])
```

## What you are protected from {#what-the-checks-guarantee}

Each check is made at one moment. If something else deletes the raw file after the step begins, your code will still fail when it opens
it. And two copies of the job started together could both find the clean file absent. So this catches missing inputs, reruns and
silent failures. It isn't a lock. [What wend promises](../concepts/guarantees.md) has the whole picture.

## Where this leads

- When there are several steps, one can get in another's way. [What steps do to each other](../concepts/interference.md) finds that
  before you run them.
- To keep a record of what each run made, use the step with a [ledger](lineage.md).
- API reference: [`Step`][wend.Step], [`PathExpr.requires`][wend.PathExpr.requires],
  [`PathExpr.ensures`][wend.PathExpr.ensures], [`wend.conditions`][wend.conditions], [`wend.errors`][wend.errors].

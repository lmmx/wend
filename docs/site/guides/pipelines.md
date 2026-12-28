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

It needs Python 3.14 and wend, with no extras. Run the examples in order, in an empty directory. If `Param` and `T` are new
to you, the [quickstart](../getting-started/quickstart.md) introduces them.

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

An exception that nobody catches ends the script with a failing exit status, and that is what `cron` or a scheduler goes by. So in the nightly
script, let it through.

The same refusal helps when you catch up after a few missed nights. Run the step for every raw file, and let it turn down the days
that already have a clean one. Catch [`PathExistsError`][wend.PathExistsError], which comes from the check. It is a kind of
`FileExistsError`, and catching *that* could also hide an error from your own code.

```python
Path("data/raw/2026-10-18.csv").write_text("station,temp_c\nA,12.0\nB,10.5\n")
```

```pycon
>>> from wend import PathExistsError
>>> for m in raw.glob(root="data"):
...     try:
...         with convert(m) as p:
...             drop_missing(p["raw"], p["clean"])
...     except PathExistsError:
...         print("skipped", m["day"])
...     else:
...         print("converted", m["day"])
skipped 2026-10-17
converted 2026-10-18
```

`raw.glob` finds the raw files, and each result holds the `root` and `day` that the step needs, so you can pass it straight in.

This skips every day that *has* a clean file, whatever is in it. If a run died halfway through writing, its half-file would be skipped for good. The
way to prevent that is [below](#you-do-want-to-overwrite).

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

The promise is that the file *exists*. wend doesn't look inside, so an empty file keeps the promise, and so does half of one.

## You do want to overwrite {#you-do-want-to-overwrite}

Refusing to overwrite is a choice you made with `Absent`. Some jobs should replace last night's file. For those, ask for
[`Writable`][wend.Writable], which is satisfied by a file you can write to, or by the possibility of making one:

```pycon
>>> from wend import Writable
>>> output = (P(root) / "clean" / T(t"{day}.csv")).requires(Writable)
>>> replace = Step(raw=raw, clean=output.ensures(File, Exists))
>>> replace.effects()
[<raw: read {root}/raw/{day}.csv>, <clean: create, write {root}/clean/{day}.csv>]
>>> with replace(root="data", day="2026-10-17") as p:
...     drop_missing(p["raw"], p["clean"])
```

But this has let two failures back in. If the body writes nothing, *last night's* file is still there, and it keeps the promise:

```pycon
>>> with replace(root="data", day="2026-10-17") as p:
...     pass
```

No error. And if the job crashes after opening the file, last night's good copy is gone, with half of a new one in its place.

Both come from writing over the only copy. So write the new one beside it, under a name that must be absent at the start, and
move it into place when it is finished:

```python
import os

part = P(root) / "clean" / T(t"{day}.csv.part")
rebuild = Step(
    raw=raw,
    part=part.requires(Absent, Creatable).ensures(File, Exists),
    clean=output,
)


def refresh(root, day):
    part.resolve(root=root, day=day).unlink(missing_ok=True)  # left by a crash
    with rebuild(root=root, day=day) as p:
        drop_missing(p["raw"], p["part"])
    os.replace(p["part"], p["clean"])
```

```pycon
>>> refresh("data", "2026-10-17")
>>> sorted(path.name for path in Path("data/clean").iterdir())
['2026-10-17.csv', '2026-10-18.csv']
```

Now the promise is about a file that wasn't there before, so keeping it means that a new one was written. If the body writes nothing, the
step fails before the last line, and the old file is untouched:

```pycon
>>> with rebuild(root="data", day="2026-10-17") as p:
...     pass
Traceback (most recent call last):
  ...
wend.errors.MissingPathError: 'data/clean/2026-10-17.csv.part' does not exist (required: Exists)
```

`os.replace` swaps the file in one move, so nobody reading `clean/` sees half of it. It is also the last chance to look inside: an empty upload
would pass everything so far and replace a good file with a header and no rows. If you know that can't be right, count the rows in the `.part` file
before the swap.

The job that refuses to overwrite can use the same pattern, with `clean` still requiring `Absent`. Keep the line that clears the old `.part`. Without
it, a crash leaves a file that makes every later run refuse, and the catch-up loop above would report that day as skipped.

### Only one copy at a time

All of this supposes that one copy runs at once. If two overlap, the second deletes the `.part` file that the first is still writing, or the first
moves the second's half-file into place. Where that could happen, hold a lock for the *whole* of `refresh`, from the clearing to the swap:

```python
import fcntl


def refresh_alone(root, day):
    with open(f"{root}/refresh.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # waits for the other copy to finish
        refresh(root, day)
```

```pycon
>>> refresh_alone("data", "2026-10-17")
```

`fcntl` is for Linux and macOS, and its locks are not dependable on every network drive.

## What you are protected from {#what-the-checks-guarantee}

Each check is made at one moment. If something else deletes the raw file after the step begins, your code will still fail when it opens
it. And two copies of the job started together could both find the clean file absent. So this catches missing inputs, reruns, and
runs that wrote no file. It isn't a lock, which is why [the last section](#only-one-copy-at-a-time) adds one. [What wend
promises](../concepts/guarantees.md) has the whole picture.

## Where this leads

- When there are several steps, one can get in another's way. [What steps do to each other](../concepts/interference.md) finds that
  before you run them.
- If a job finds out what to write only from its input, [running it again](reruns.md) can leave old files behind.
- To keep a record of what each run made, use a [ledger](lineage.md). If you swap files as `refresh` does, record the output
  [after the swap](lineage.md#recording-after-a-swap).
- API reference: [`Step`][wend.Step], [`PathExpr.requires`][wend.PathExpr.requires],
  [`PathExpr.ensures`][wend.PathExpr.ensures], [`wend.conditions`][wend.conditions], [`wend.errors`][wend.errors].

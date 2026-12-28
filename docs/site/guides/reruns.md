---
description: "A job writes a file for each month it finds in its input. Run it on a corrected input, and last week's file for a month it no longer finds is still there, and is counted. Make the job notice."
---

# Run a job again without counting its old files

You split a file of taxi trips by the month each trip was picked up in. Last week February's file had three trips, one of them from
the last night of January, so the job wrote two files. Now February's file has been corrected. The January trip was a mistake and is gone. You run the job
again, it writes one file, and it reports no error.

Last week's other file is still there. The next job reads everything in January's directory and counts a trip that never happened.

This guide makes the job notice. The same few lines then answer two questions that come up next: whether *all* the
files are there, and whether the input can be deleted.

!!! warning "Not in a release yet"

    `wend.history` is proposed, and is on wend's `master` branch only. It isn't in wend 0.6.1, and its names and rules may still change.

It needs Python 3.14, on Linux or macOS, and no extras. Run the examples in order, in an empty directory. It uses `Step`,
`requires` and `ensures`, which [Run a step safely](pipelines.md) introduces.

## The leftover looks like any other file

Here are the paths. Everything is under one directory, the `lake`. `published` is the month a file was published for, and `month` is the month of the trips in a part:

```python
from pathlib import Path

from wend import Exists, File, P, Param, Readable, Step, T

lake = Param("lake")
published, month = Param("published", type=int), Param("month", type=int)

raw = (P(lake) / "raw" / T(t"{published:02d}.csv")).requires(File, Exists, Readable)
PART = P(lake) / "trips" / T(t"month={month:02d}") / T(t"from-{published:02d}.csv")
part = PART.ensures(File, Exists)
```

The work is ordinary Python, on two small inputs. Each line is one trip, by its pickup date:

```python
def write(path, days):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(days) + "\n")


def by_month(path):
    months = {}
    for day in path.read_text().split():
        months.setdefault(int(day[5:7]), []).append(day)
    return months


LAKE = Path("lake").absolute()
write(LAKE / "raw/01.csv", ["2024-01-05", "2024-01-20", "2024-01-31"])
write(LAKE / "raw/02.csv", ["2024-01-31", "2024-02-03", "2024-02-14"])


def split(n):
    source = raw.check(lake=LAKE, published=n)
    for m, days in by_month(source).items():
        write(PART.resolve(lake=LAKE, published=n, month=m), days)
        part.confirm(lake=LAKE, published=n, month=m)


split(1)
split(2)
```

That job is careful. It checks its input, and it checks each file it wrote. Now correct February's file and split it again:

```pycon
>>> write(LAKE / "raw/02.csv", ["2024-02-03", "2024-02-14"])
>>> split(2)
>>> january = sorted(m.path for m in PART.glob(lake=LAKE, month=1))
>>> [Path(p).name for p in january]
['from-01.csv', 'from-02.csv']
>>> sum(len(Path(p).read_text().split()) for p in january)
4
```

There are three trips in January, and the answer is four. Every check passed, because each was about a file the job *did* write. Nobody asked about
the one that it didn't.

A `Step` can't ask either. Entering it checks every path, so every path has to be known by then, and which months there are is known
only once the file has been read.

## Say which values only the run will find

What is missing is a way to say: *for one published month, I will find the pickup months myself, and when I'm done, those are all*. That is what
[`Runs`][wend.history.Runs] declares about a step:

```python
from wend.history import History, Runs

splits = Runs(Step(src=raw, out=part), key=["published"], open=["month"])
```

`splits` is about all the parts that one published file may turn into, however many there are. The files that one pattern can name in this way are a *family*.

`key` is what tells one run from another, and `open` is what a run finds for itself. The dataset's directory, `lake`, is in neither. It has to be given,
but two runs don't differ by it. If something else does make two runs different, such as a region, put it in the key too.

Inside a run you name each output with `run.at` as you come to it. `run[raw]` is the input, whose name was known on entering. Both give the record of a
check, and its `path` is what you open. The `history` is where wend remembers the run. Leave it out, and the run is checked but forgotten:

```python
def split(n, history):
    with splits.enter(lake=LAKE, published=n, history=history) as run:
        for m, days in by_month(run[raw].path).items():
            write(run.at(part, month=m).path, days)
    return run
```

## The second run stops at the file it didn't name

Every name of the form `month=…/from-02.csv` belongs to February's run: `published` is in it, and no other run has that value. So when the run is
over, wend looks for such files, and compares them with those that the run named:

```pycon
>>> history = History()
>>> split(1, history)
<Run published=1: sealed>
```

*Sealed* means that it finished, and that every check passed. February's doesn't get that far:

```pycon
>>> split(2, history)
Traceback (most recent call last):
  ...
wend.errors.PathExistsError: '.../trips/month=01/from-02.csv' is a file of 'out' that the run did not name (required: Absent)
```

A part called `part-0.csv`, without the published month, could belong to another run.
`Runs` refuses that declaration. Even a key present in the name can lose information
through rounding. Choose names that distinguish runs across all outputs. You can
check the result with `owns`:

```pycon
>>> splits.owns(part)
True
```

It doesn't delete the file for you. It can't know that the file is stale, and not something you forgot to name. You do know, so ask for what is left over with
`run.unlisted`, and delete it. This deletes whatever the new input doesn't mention. If the input arrived empty, that would be everything, so this job refuses an empty one first:

```python
def split(n, history):
    with splits.enter(lake=LAKE, published=n, history=history) as run:
        months = by_month(run[raw].path)
        if not months:
            raise ValueError(f"{run[raw].path} has no trips")
        for m, days in months.items():
            write(run.at(part, month=m).path, days)
        for stale in run.unlisted(part):
            stale.unlink()
    return run
```

```pycon
>>> february = split(2, history)
>>> [(o.path.parent.name, type(o).__name__) for o in february.receipt.all(part)]
[('month=02', 'Produced')]
```

A sealed run has a [`receipt`][wend.history.Receipt], which lists what it read and wrote. `all` means all: it raises an error where wend didn't look for others.

Each file is listed with how it came to be there. `Produced` means that this run made it. A file can exist without that, so wend compared what was there before the run with what was
there after. [Later](#a-file-that-is-there-may-not-be-this-runs) we'll meet a run that leaves a file as it was.

## All the parts, or an error

The next step joins January's parts. You could list the directory. But suppose February's split had crashed: its January part would be missing, or half
written, and the listing would look just as good.

Ask the history instead. [`gather`][wend.history.History.gather] takes the runs that you need, and gives every file that they made:

```pycon
>>> sources = [{"lake": LAKE, "published": n} for n in (1, 2)]
>>> parts = history.gather(splits, part, of=sources)
>>> [(o.bindings["month"], o.path.name) for o in parts]
[(1, 'from-01.csv'), (2, 'from-02.csv')]
```

You say which runs there should be, since wend can't know that March's file was published this morning. For each of them, `gather` wants the *last* run to have succeeded.
Let February's fail. Its state is then *aborted*:

```pycon
>>> try:
...     with splits.enter(sources[1], history=history) as run:
...         raise RuntimeError("out of memory")
... except RuntimeError:
...     pass
>>> history.gather(splits, part, of=sources)
Traceback (most recent call last):
  ...
wend.history.UnsettledError: 'out' is not whole: <Run published=2: aborted>
```

That run did no harm, as it happens. But it was allowed to write those files, and nothing says how far it got. Another run that succeeds settles it:

```pycon
>>> split(2, history)
<Run published=2: sealed>
>>> parts = history.gather(splits, part, of=sources)
```

What `gather` returns is a [`Whole`][wend.history.Whole], and only `gather` makes one. So a function that must not be given half of the parts can ask for a
`Whole`, and a type checker will hold its callers to it.

## Join every part, not just the ones you listed

Joining January is the opposite case: the *input* is now several files, and the run finds out which. The published month is open this time:

```python
read = PART.requires(File, Exists, Readable)
monthly = (P(lake) / "monthly" / T(t"{month:02d}.csv")).ensures(File, Exists)

joins = Runs(Step(src=read, out=monthly), key=["month"], open=["published"])


def join(m, parts, history):
    with joins.enter(lake=LAKE, month=m, history=history, resting_on=parts) as run:
        mine = [o for o in parts if o.bindings["month"] == m]
        names = [run.at(read, published=o.bindings["published"]) for o in mine]
        days = [day for part in names for day in part.path.read_text().split()]
        write(run[monthly].path, days)
    return days
```

```pycon
>>> months = sorted({o.bindings["month"] for o in parts})
>>> [len(join(m, parts, history)) for m in months]
[3, 2]
```

Two things are checked here that a loop over a directory leaves out:

- **A run must name every file of the family it reads:** here, every part of the month. If `join` skipped one, it would fail when it finished, as `split` did. Some jobs mean to skip,
  such as one that takes a sample. They say so, with `partial=["src"]`, and what they make is never accepted as made from the whole.
- **`resting_on=parts`** says that this run is only right if `parts` still is. If a split had run again after `gather`, they would be out of date, and `join` would be refused before it started.

The `join` runs once for each month. A month that has vanished from all of the parts gets no run, so nothing looks at last week's `monthly/03.csv`. Take the months from the parts, as
below, and read `monthly/` through `gather` too, rather than by listing it.

## Delete an input only once all of it was used

To save space, you delete each input once its trips are in the monthly files. This is where a mistake can't be undone. Here is the deletion, resting on the
finished months. The step needs nothing to be there. It promises only that the file is gone:

```python
from wend import Absent

spent = (P(lake) / "raw" / T(t"{published:02d}.csv")).ensures(Absent)
purges = Runs(Step(old=spent), key=["published"])


def purge(n, finished, history):
    with purges.enter(
        lake=LAKE, published=n, history=history, resting_on=finished
    ) as run:
        run[spent].path.unlink(missing_ok=True)
```

`missing_ok` is for a deletion that is stopped halfway: running it again should finish it.

Two mistakes are easy to make here. The first is to delete when only some of the months are done. February's file has nothing for January any more, but suppose you had rested on
January alone:

```pycon
>>> january = history.gather(joins, monthly, of=[{"lake": LAKE, "month": 1}])
>>> purge(2, january, history)
Traceback (most recent call last):
  ...
wend.history.UnsettledError: .../raw/02.csv was not read by what this run rests on, so nothing says that it is used up
```

It would be refused, too, if the file had trips for January *and* February. wend follows everything that was made from the file, and each part has to have been read on the way to what you rest on.

The second is a file that changed. Another correction for February arrives before the deletion. The monthly files are complete, for what was split, and the new trip is not in
them:

```pycon
>>> finished = history.gather(
...     joins, monthly, of=[{"lake": LAKE, "month": m} for m in months]
... )
>>> write(LAKE / "raw/02.csv", ["2024-02-03", "2024-02-14", "2024-02-29"])
>>> purge(1, finished, history)
>>> purge(2, finished, history)
Traceback (most recent call last):
  ...
wend.history.UnsettledError: .../raw/02.csv is not as it was when what this run rests on read it, so nothing says that it is used up
>>> [p.name for p in (LAKE / "raw").iterdir()]
['02.csv']
```

January's input is gone, and February's is kept. The history goes back from the monthly files to the parts, and from the parts to the inputs, and it kept a note of how each file
looked when it was read.

Two ways of writing the step get round this. If the files to delete are a family, name each one with `run.at` *before* you delete it, since wend can't stop what is already done. And a
step that reads the file itself, and makes something from it, is taken to have used it.

## Keep the history as long as the files

`History()` is in memory. If the split runs tonight and the join tomorrow, or the machine restarts in between, a new process starts with an empty one, and knows nothing about
any file. Give it a file to live in, and the steps it is for. It starts empty, so split February's new file again with it:

```pycon
>>> with History.open("lake.history", splits, joins, purges) as history:
...     print(split(2, history))
<Run published=2: sealed>
```

Tomorrow, in another process, the run is there:

```pycon
>>> with History.open("lake.history", splits, joins, purges) as history:
...     parts = history.gather(splits, part, of=[{"lake": LAKE, "published": 2}])
...     print([o.path.name for o in parts], history.runs)
['from-02.csv'] (<Run published=2: sealed>,)
```

A run is written to that file *before* its body starts, and again when it ends. So if the process is killed in the middle of a split, the next one finds a run
that began and never ended, and treats it as failed. The half-written parts don't pass for good ones. That is about the process. If the machine loses power, files that were not yet on the
disk may be lost, and wend can't tell.

One process can have the file open at a time. New files use format 2. An unknown
version is refused without changing the file.

### Moving a format 1 history to format 2

1. Stop all writers. Use the original declarations, adding
   `shared_outputs=["log"]` for a manifest named `log` or listing any other
   ambiguous outputs.
2. Run `History.migrate_v1("lake.history", "lake.v2", splits, joins, purges)`.
   It checks the old history and writes a separate file. The destination must be new.
3. Open it with `History.open("lake.v2", splits, joins, purges)` and check the expected
   gathers. Rewrite any kept file without verified production. Shared outputs cannot
   be gathered.
4. Switch all writers together and archive the original. Never continue both
   histories against the same files.

Non-finite floats fall outside JSON and are refused even in format 1 bindings.
If the declarations changed or the old log used non-finite values, rebuild
the products from source with a fresh history and finite values. Leave an unknown
version intact for a compatible reader. Editing the header loses the information
needed to interpret the records.

### If a failed run can't be repeated

A split fails, and then its input is withdrawn. It can't be run again without an input, and until it is, every month it might have written to stays in doubt. Put an empty file in the input's place and
run the split on it. It names no parts, `run.unlisted` finds what the failed run left, and the key is settled. (The version above refuses an empty file, so do this with one that doesn't.)

## A file that is there may not be this run's

Splitting a large file is slow, and a careful job skips it when the part is already up to date. But then the run hasn't made the file, and it says so with `run.keep`:

```pycon
>>> import time
>>> time.sleep(0.1)
>>> with splits.enter(lake=LAKE, published=2, history=History()) as run:
...     run.keep(part, month=2)
>>> [type(o).__name__ for o in run.receipt.all(part)]
['Retained']
```

`Retained` records that the file stayed unchanged. Whether its contents are up to date is your decision.
The fresh history above has no producer, so `gather` would refuse it. Use the same history as the
original split. Each keep must lead back through matching observations to a successful production.
An outside rewrite, a failed attempt that could have written the file or a producer that read only a
sample breaks that chain. Rewrite the part to establish a new production.

Without the `keep`, the run fails, because it promised to write a file and didn't:

```pycon
>>> with splits.enter(lake=LAKE, published=2, history=History()) as run:
...     _ = run.at(part, month=2)
Traceback (most recent call last):
  ...
wend.errors.ConditionError: '.../trips/month=02/from-02.csv' has not changed since the run started: write it, or say that the run keeps it (required: Exists)
```

Sometimes neither can be said. Two runs overlap, and both may write the file. Or the file's time is so close to the start of the run that it could be from just before or just after, which is why the
example waits a moment. The file is then `Unverified`, its `why` gives the reason, and `gather` refuses it. A guess would usually be right, and you would never know about the other times.

A file that a run read or deleted is `Observed`.

## What this rests on {#what-this-rests-on}

wend sees the runs you enter with the history, and the disk at the moments it looks. It doesn't watch the disk in between. So:

- **Every job that writes these files should use the same history.** When you call `gather`, or rest a run on something, wend looks again at the files of those runs and at what they read, and
  refuses if something else changed or added one. But a change made *while* a run is going may be taken for the run's own, and `gather` doesn't look at files further back.
- **A step must declare everything it writes.** If the split also touched the monthly files, nothing would tell wend.
- **It is about which files there are and where they came from.** It doesn't compare contents, and it doesn't know whether they are right.
- **It needs a local disk.** A file's times are what it goes by, and those of network drives and object stores say less.

Each answer names what it assumes about the disk and the other jobs, as `assumptions`. [What wend promises](../concepts/guarantees.md) puts it beside the others, and [SEMANTICS.md
§16](https://github.com/lmmx/wend/blob/master/docs/SEMANTICS.md#16-runs-that-find-their-files-and-their-history-proposed) has the exact rules.

If every output's name is known before the job starts, you don't need any of this: a [`Step`](pipelines.md) checks them. If you want to know whether the *contents* of an input
changed, keep a [ledger](lineage.md), which compares digests. A ledger and a history can be used together. Each needs its own file.

## Where this leads

- For a manifest declared as `Step(out=part, log=append)`, pass `shared_outputs=["log"]` to `Runs`.
  Use `receipt.named(append)`. The manifest is unsearched, so `unlisted`, `receipt.all` and `gather`
  refuse it. The separate parts can still be gathered. Require that the manifest exists: `log.requires(File, Exists, Writable).ensures(File,
  Exists)`. Otherwise each run claims to have made it, and takes the last one's place. Create the file once, before the first run.
- Leave out `type=date` for a day that a run finds. wend can write a date into a name, and doesn't read one back from it, so it would never find a leftover. It refuses the declaration. Without the
  type, you can still pass a `date`, and get the text back.
- A complete version of this job is in [`examples/rerun_taxi.py`](https://github.com/lmmx/wend/blob/master/examples/rerun_taxi.py), beside what the job can check without a history.
  [`rerun_wikidata.py`](https://github.com/lmmx/wend/blob/master/examples/rerun_wikidata.py) has the same failure in a job that splits up Wikidata, where the leftover came from the very same
  input, so that comparing digests doesn't find it.
- API reference: [`wend.history`][wend.history].

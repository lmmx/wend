# wend.history

Runs of a step whose files only its data decides, and what may be relied on later (docs/SEMANTICS.md §16).

A `wend.Step` checks files that are named before it starts. A job that splits a file by month learns from the rows which months there are, so nothing can name its outputs in advance: not to check them, not to notice one left behind by last week's run, and not to tell a later job that these are all of them. `Runs` declares such a job, and an entered `Run` names each file as it finds it::

```text
split = Runs(Step(src=raw, out=trips), key=["file"], open=["year", "month"])
history = History()
with split.enter(lake=lake, file="2024-02", history=history) as run:
    for (year, month), rows in by_month(run[raw].path):
        write(rows, run.at(trips, year=year, month=month).path)

run.receipt.all(trips)                      # every file, and how it came to be there
history.gather(split, trips, of=sources)    # those of several runs, or an error
```

Four kinds of statement are kept apart, each in a type of its own:

- a `Receipt` is a record of one run that succeeded, and never changes;
- each file in it is `Produced`, `Retained`, `Observed` or `Unverified`;
- a `Standing` says whether a later run may have undone what a receipt records;
- a `Whole` has every file of a set of runs, none of them unverified or in doubt.

They hold under assumptions that the disk cannot settle, which each of them names in `assumptions`. The main one is that only the runs of the history write to these paths.

A `History` lives in memory. `History.open` keeps it in a file, for the process that runs after this one stops or crashes. Both are for the local disk of a POSIX system.

## Doubt

```python
Doubt(port: str, by: Run, by_port: str)
```

That `by` may have changed what a receipt says of its path `port`: it declares a change to a path that may be one of them (`by_port`, its name in `by`'s step), and was not over when the receipt was taken.

### port

```python
port: str
```

### by

```python
by: Run
```

### by\_port

```python
by_port: str
```

## History

```python
History()
```

The runs entered with it, in order.

An observation says what was so at one time. Whether it still is depends on what ran since, which this knows of the runs entered with it, and of nothing else. A run counts from its entry to its end, and changes what its step declares it may, whether it succeeded or not. One that was refused at its entry changed nothing.

`History()` is of one process, and ends with it. `History.open` keeps it in a file.

### open

```python
open(log: str | PathLike[str], /, *runs: Runs) -> Self
```

The history kept in the file `log`, made if there is none, for the runs of `runs`. Use it in a `with` statement, or call `close`.

This reads and writes format 2. Copy an earlier format 1 history with `History.migrate_v1` first. Unknown versions are refused.

A run is written there before its body starts, and again when it ends. So a run that the file has begun and not ended was cut off with its process, and counts as one that failed: what it left behind is unknown. Receipts of runs that ended are as good as they were, and `gather` looks at each file again, since a process that wend knows nothing of may have changed it meanwhile.

One process has the file open at a time: another is refused with `UnsettledError`. So is a file that has runs of a step not among `runs`, or since declared otherwise: what those did cannot be told any more. Every path must be absolute, and each value bound a `str`, `int`, finite `float`, `bool`, `None`, date, datetime or path.

A file that is not there is made, and knows of nothing: what earlier runs left is then taken as it is found. So keep it as long as the files it is about.

### migrate\_v1

```python
migrate_v1(
    source: str | PathLike[str], destination: str | PathLike[str], /, *runs: Runs
) -> None
```

Validate a v1 history and publish a new v2 copy, leaving the source untouched. Declare every formerly implicit shared output explicitly. Stop writers first, then switch them all to the new file.

### close

```python
close() -> None
```

Let go of the file. No run can be entered after this.

### \_\_enter\_\_

```python
__enter__() -> Self
```

### \_\_exit\_\_

```python
__exit__(*exc: object) -> None
```

### runs

```python
runs: tuple[Run, ...]
```

Every run entered with it, in order: of one that succeeded, `Run.receipt` is the record, whatever has become of its files since.

### since

```python
since(
    receipt: Receipt, *, ports: Iterable[PathExpr[Any, Any, Any]] | None = None
) -> Standing
```

Whether what the receipt says is still so: the runs that may have changed its files since it was taken, or added to a family that it speaks for. `ports` asks about some of its paths only. This is what the history knows, and no file is looked at.

### gather

```python
gather(runs: Runs, port: PathExpr[Any, Any, Q], of: Iterable[Any]) -> Whole[Q]
```

Every file of `port` that the runs `of` made: what a later step may take as the whole of it. `of` gives each run's bindings, as to `Runs.enter`: which runs make up the whole is the caller's to say, and none at all is refused.

Raises `UnsettledError` if of one of them, the last time it ran,

- it was not entered, is not over or did not succeed;
- it may have left out files of a family that it read, or of `port` (`Receipt.unsearched`);
- the last run, before it, of some key that may have put files among those that it read, or deleted some, did not succeed;
- a file of `port`, or one that it read, is `Unverified`;
- a run since may have changed its files of `port`, or written what it read. (That an input was deleted since takes nothing from an output.)
- one of those files does not look as the run left it, or there is one that it did not name, so that something outside the history changed them;
- what it read was written by a run of which the second or third is so, or may have been left there by one that did not succeed; and so on back. A kept file needs a matching, verified production in this history, through every intervening keep.

A `Whole` says nothing of what has come since for a run further back to read. A run that is to delete the files that all began with rests on it (`Runs.enter`), and is then held to those that were read.

## Observed

```python
Observed(
    port: str,
    path: Path,
    bindings: Mapping[str, Any],
    change: Change,
    _evidence: Confirmed[Q] | None,
    _found: _Look,
    _look: _Look,
)
```

Bases: `_Ended[Q]`

A path that the run read, listed or deleted, or an output that it need not make and that is not there.

## Outcome

```python
Outcome = Settled[Q] | Unverified[Q]
```

## Produced

```python
Produced(
    port: str,
    path: Path,
    bindings: Mapping[str, Any],
    change: Change,
    _evidence: Confirmed[Q] | None,
    _found: _Look,
    _look: _Look,
)
```

Bases: `_Ended[Q]`

An output that this run made: at the exit it was new, or was another file, or had another size or time of writing, and no other run of the history could have written it meanwhile. The contents were not compared, and nothing says that they are right.

## Receipt

```python
Receipt(
    run: Run,
    outcomes: tuple[Outcome[Any], ...],
    unsearched: frozenset[str],
    taken: frozenset[str],
    assumptions: frozenset[str],
)
```

What one run did, all of it checked at its exit. It is a record of that moment and never changes: what may have changed since is `History.since`'s to say, and looking at the files again says nothing of who made them.

`unsearched` names shared outputs (even singletons), partial ports and other families whose files the run could not distinguish from another's. `taken` names the partial ones of which the run read every file of a `Whole` that it rests on.

### run

```python
run: Run
```

### outcomes

```python
outcomes: tuple[Outcome[Any], ...]
```

### unsearched

```python
unsearched: frozenset[str]
```

### taken

```python
taken: frozenset[str]
```

### assumptions

```python
assumptions: frozenset[str]
```

### bindings

```python
bindings: Mapping[str, Any]
```

### named

```python
named(port: PathExpr[Any, Any, Q]) -> tuple[Outcome[Q], ...]
```

The files the run named of `port`, in the order it named them. There may have been others.

### all

```python
all(port: PathExpr[Any, Any, Q]) -> tuple[Outcome[Q], ...]
```

Every file there was of `port` at the exit: empty if there was none. Raises `UnsettledError` if the run did not look for others.

### \_\_getitem\_\_

```python
__getitem__(port: PathExpr[Any, Any, Q]) -> Confirmed[Q]
```

The evidence of a path that names one file in every run.

## Retained

```python
Retained(
    port: str,
    path: Path,
    bindings: Mapping[str, Any],
    change: Change,
    _evidence: Confirmed[Q] | None,
    _found: _Look,
    _look: _Look,
)
```

Bases: `_Ended[Q]`

An output that the run said it keeps (`Run.keep`), and that did not change. That it is up to date is what the run declared, and nothing here has checked it.

## Run

```python
Run(runs: Runs, bindings: dict[str, Any], history: History)
```

One run, between its entry and its exit. Made by `Runs.enter`.

### runs

```python
runs = runs
```

### bindings

```python
bindings: Mapping[str, Any] = MappingProxyType(bindings)
```

### state

```python
state: Literal['open', 'sealed', 'aborted']
```

`"sealed"` once all of it succeeded, which gives it a `receipt`.

### receipt

```python
receipt: Receipt
```

What the run did, once all of it succeeded.

### \_\_getitem\_\_

```python
__getitem__(port: PathExpr[C, Any, Any]) -> Checked[C]
```

What entering found of a path that names one file, known then.

### at

```python
at(port: PathExpr[C, Any, Any], mapping: Any = None, /, **open: Any) -> Checked[C]
```

Name one file of an open or optional path: check now what the path requires of it, and at the exit what it ensures. A run names a file once, before or after it writes it. A file it makes must not be left as the run found it; see `keep`.

### keep

```python
keep(port: PathExpr[Any, Any, Any], mapping: Any = None, /, **open: Any) -> None
```

Say that a file the run would make is left as it was found, being up to date: the exit then requires that it did not change. An open or optional one that the run has not named is named. This says what the run means to do. That the file is up to date, nothing checks.

### unlisted

```python
unlisted(port: PathExpr[Any, Any, Any]) -> list[Path]
```

What is on disk under the names this run owns of `port`, or in the family it reads, and the run has not named: left by an earlier attempt, written past it, or not yet read. The exit refuses these, so a body that knows them to be stale deletes them.

Raises ValueError where the exit does not look for them: another run's file could be among them, or the family is `partial`.

## Runs

```python
Runs(
    step: Step,
    *,
    key: Iterable[str],
    open: Iterable[str] = (),
    optional: Iterable[str] = (),
    partial: Iterable[str] = (),
    shared_outputs: Iterable[str] = (),
)
```

How the runs of `step` differ, and which of its files each finds for itself.

- `key` names the parameters that tell one run from another;
- `open` those that a run finds in its data, a value for each file;
- any other is *shared*: given on entering, but no reason for two runs to differ.

A path with an open parameter names any number of files in one run, none included. A path named in `optional` (by its name in the step) has one file or none. A run says which there are with `Run.at`.

A run that reads a family of files, or deletes one, must name every file that is there. `partial` lists the families it may leave files of: a sample, a selection, or a clearing up of what was used and no more. What was made from a part is not gathered as a whole, with one exception: a run that rests on a `Whole` and takes every file of it has read all there was to read (`Runs.enter`).

Every output must distinguish keys. List deliberately shared outputs by port name in `shared_outputs`. Their named files are recorded, but they cannot establish completeness.

Two declarations that say the same are equal, and their runs are the same runs.

### step

```python
step = step
```

### shared\_outputs

```python
shared_outputs = frozenset(shared_outputs)
```

### shared

```python
shared = step.param_names - self.key - self.open
```

### owns

```python
owns(port: PathExpr[Any, Any, Any]) -> bool
```

Whether the files a run names of `port` are never those of a run with another key. Only then can a run look for files it did not name, and refuse them as left over: elsewhere they may be another run's.

### enter

```python
enter(
    mapping: Any = None,
    /,
    *,
    history: History | None = None,
    resting_on: Receipt | Whole[Any] | Iterable[Receipt | Whole[Any]] | None = None,
    **kw: Any,
) -> Generator[Run]
```

One run, with every parameter bound but the open ones.

Entering checks what each path known now requires. Leaving without an exception checks what each file named must be by then, looks for files that were not named, and gives the run its `Run.receipt`. After an exception there is none, and what the run left behind counts as unknown.

`resting_on` has what this run relies on: a `Whole`, a `Receipt` or several. Each must still stand once the run is in `history`, and its files look as they were left, or `UnsettledError` is raised before the body starts. That is asked once: of a run that changes them while this one goes on, `History.since` tells.

Such a run may only delete what was used up. A file that it names in order to delete it must be one that those runs read, or those that they rest on in turn; it must look as it did to them; and whatever else those further back made of it must have been read by one of them too. To say that something made of it needs no reader, rest on that as well. So name a file before deleting it. A `Receipt` of a run that may have left some of its input says of none that it was used up. A run that reads the file itself, and makes something, is not held to this.

Without `history` the run is checked by itself, and nothing remembers it.

## Settled

```python
Settled = Produced[Q] | Retained[Q] | Observed[Q]
```

## Standing

```python
Standing(receipt: Receipt, doubts: tuple[Doubt, ...], assumptions: frozenset[str])
```

What the history says of a receipt at the time it was asked. The receipt itself is a record, and stays as it is.

Without a doubt, all the receipt says is still so, under `assumptions`. One doubt is enough to end that for good: only another run that succeeds can say it again, in a receipt of its own.

### receipt

```python
receipt: Receipt
```

### doubts

```python
doubts: tuple[Doubt, ...]
```

### assumptions

```python
assumptions: frozenset[str]
```

### stands

```python
stands: bool
```

## UnsettledError

Bases: `WendError`

What was asked needs a run that succeeded, and whose paths no later run may have changed.

## Unverified

```python
Unverified(
    port: str,
    path: Path,
    bindings: Mapping[str, Any],
    change: Change,
    _evidence: Confirmed[Q] | None,
    _found: _Look,
    _look: _Look,
    why: str,
)
```

Bases: `_Ended[Q]`

An output that is there, of which it is not known whether this run made it or left it alone; or an input that another run may have written while this one read it; or a file that another may have deleted. `why` says which.

### why

```python
why: str
```

## Whole

```python
Whole(
    port: str,
    outcomes: tuple[Settled[Q], ...],
    receipts: tuple[Receipt, ...],
    assumptions: frozenset[str],
    _history: History,
    _behind: tuple[Receipt, ...],
)
```

Every file of one path that a set of runs made, at the time it was asked for: each run given succeeded, looked through its whole family, vouches for each file, and still stood; and so, back through the history, for the runs that wrote what they read. Only `History.gather` gives one.

That the runs given are all there are is the caller's to say. So is that what a run said it keeps is up to date.

### port

```python
port: str
```

### outcomes

```python
outcomes: tuple[Settled[Q], ...]
```

### receipts

```python
receipts: tuple[Receipt, ...]
```

### assumptions

```python
assumptions: frozenset[str]
```

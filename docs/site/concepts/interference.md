---
description: "Two jobs can be correct alone and lose data together. How wend compares the paths they declare, before any value is known, to find overwrites, early deletions and missing waits."
---

# What steps do to each other

Every night, one job cleans `raw/mon.csv` into `clean/mon.csv`. A second makes a report from the clean file. A
third deletes the raw file to save space. Each is correct. Run the third one first, and there is nothing left to
clean.

For Monday you can see this by reading the paths. For a pipeline of thirty steps, run for every day of the year,
you would like something else to read them. The jobs' descriptions say enough to do it: which files each reads,
writes and deletes, for *any* day. This chapter is about comparing those, before anything has run.

Here are the three jobs, as [steps](effects.md#steps):

```python
from wend import Absent, Creatable, Exists, File, P, Param, Readable, Step, T

root, day = Param("root"), Param("day")
raw = P(root) / "raw" / T(t"{day}.csv")
clean = P(root) / "clean" / T(t"{day}.csv")
page = P(root) / "reports" / T(t"{day}.html")

convert = Step(
    src=raw.requires(File, Exists, Readable),
    dst=clean.requires(Absent, Creatable).ensures(File, Exists),
)
report = Step(src=clean.requires(Readable), out=page.ensures(Exists))
purge = Step(old=raw.ensures(Absent))
```

## Start with two paths

Under the question about jobs is a smaller one: could *this* path and *that* one be the same file? Since `day` has
no value yet, each expression stands for a whole **family** of paths, one for every value. [`relate`][wend.relate]
compares two families:

```pycon
>>> from wend import relate
>>> relate(raw, raw).same
'always'
>>> relate(raw, clean).same
'never'
```

`'always'` and `'never'` are about every root and every day at once. The raw and the clean file differ in a fixed
part of the path, `raw` against `clean`, so no value can bring them together. That is a stronger statement than any
number of examples would give you.

In both questions, `day` had *one* value, the same on both sides. That is the right reading for steps run together
for one day. Two different names can hold two different values, and then the answer may depend on them:

```pycon
>>> other = P(root) / "raw" / T(t"{Param('another_day')}.csv")
>>> relate(raw, other).same
'sometimes'
```

They are the same file when the two days are equal. `'sometimes'` always comes with an example that shows it, in
[`examples`][wend.Relation].

A path can also be *inside* another. A step that deletes the directory `raw/` takes every file in it:

```pycon
>>> relate(raw, P(root) / "raw").inside
'always'
```

### When wend can't tell

There is a fourth answer. Here a name begins with `x`, and has its suffix removed. Could what is left ever be `a`?
You can see that it couldn't, since it still starts with `x`. `relate` uses quick rules, which don't get that far, and it says so:

```pycon
>>> stem = (P(root) / "raw" / T(t"x{Param('p')}")).with_suffix("")
>>> relate(stem, P(root) / "raw" / "a").same
'unknown'
```

`'unknown'` doesn't mean "probably not". Treat it as "possibly", which is what the rest of wend does. A slower, more
thorough comparison, which can take seconds for a pair, settles more of them:

```pycon
>>> relate(stem, P(root) / "raw" / "a", thorough=True).same
'never'
```

Names changed with `with_suffix` are where intuition slips most easily. Is `{day}.csv` with the suffix `.parquet`
the same as `{day}.parquet`? Nearly always. But if `day` is empty the file is called `.csv`, which has no suffix to
replace:

```pycon
>>> relate(raw.with_suffix(".parquet"), P(root) / "raw" / T(t"{day}.parquet")).same
'sometimes'
>>> raw.with_suffix(".parquet").render(root="data", day="")
'data/raw/.csv.parquet'
```

## Then compare whole steps {#across-a-pipeline}

An [`EffectGraph`][wend.effects.EffectGraph] takes a set of steps and relates every path of each with every path of
the others. It knows what each path is for, so it knows what a meeting would mean:

```pycon
>>> from wend.effects import EffectGraph
>>> graph = EffectGraph({"convert": convert, "report": report, "purge": purge})
>>> for line in graph.explain("purge"):
...     print(line)
purge.old deletes what convert.src reads, on every run, so convert runs first: {root}/raw/{day}.csv (e.g. day='data', root='out': out/raw/data.csv)
```

That is the problem from the top of the page, in one sentence. The values in the brackets are made up: wend picked some
that show a case where the two paths meet. The graph has a name for each way that two steps can meet:

- a **dependency**: one reads what the other writes, so it must wait;
- a **hazard**: one deletes what the other reads, so the reader goes first;
- a **conflict**: both would write or delete one path, and no order makes that right.

From the first two it can put the steps in an order, and group those that may run at the same time:

```pycon
>>> graph.order()
['convert', 'report', 'purge']
>>> graph.stages()
[['convert'], ['report', 'purge']]
>>> graph.independent("report", "purge")
True
```

The report and the purge touch different files, so they can share a stage.

An order is not an all-clear. If two steps have a conflict, `order()` still puts one before the other, and the later one
overwrites. Only you know which file you meant to keep, so look at `graph.conflicts` before you run anything:

```pycon
>>> graph.conflicts
[]
```

No two of *these* steps clash. The graph compares each step with the others, and not with a second run of itself. If a step runs
many times at once, that is [another question](#across-runs-of-one-step), with its own function.

### A possible clash counts as a clash

Every link is marked `"always"`, `"sometimes"` or `"unknown"`, and all of them keep steps apart. If wend dropped
the uncertain ones, it might run two jobs at once that do sometimes meet. So it can be too careful: it may have you
wait when you needn't, and it won't call two steps independent when it hasn't ruled a meeting out. To see only what
holds on every run, ask for [`dependencies(certain=True)`][wend.effects.EffectGraph.dependencies] or
[`cycles(certain=True)`][wend.effects.EffectGraph.cycles].

### When steps run for different days {#shared-names}

By default a name has one value across the whole graph, as when every step runs for the same day. If the steps run
for different days, pass `shared=False`, and each step's gaps are its own. That applies to *every* gap still open. Here it
would let each step have a different `root` as well, and then almost any two paths could meet. So fill in what does stay the
same first:

```pycon
>>> steps = {"convert": convert, "report": report, "purge": purge}
>>> print(EffectGraph(steps, shared=False).order())
None
>>> at_data = {name: step.bind(root="data") for name, step in steps.items()}
>>> EffectGraph(at_data, shared=False).order()
['convert', 'report', 'purge']
```

`None` means that no order satisfies every wait: with roots that can differ, each step might have to come before the others.
The [taxi tutorial](../tutorial/taxi-dataset.md) needs `shared=False`, because a file published for one month holds trips
from another.

## The same step, run twice {#across-runs-of-one-step}

A step is often run many times, once for each day or each file, and two of its runs can write one path. The graph above
doesn't look for that. [`relate_runs`][wend.relate_runs] asks about that.

Two runs of a step have the same names and different values, so you have to say how the runs are related:

- [`Same("root")`][wend.Same]: both runs have one value for `root`.
- [`Differ("src", "dst")`][wend.Differ]: *at least one* of these differs between the runs. To say that both do, write
  `Differ("src"), Differ("dst")`.
- A name you mention in neither may be the same or different. This is unlike `relate`, where a name used on both sides has
  one value.

These are facts about your program, and wend takes your word for them. Suppose an export writes one file for each pair of
cities:

```pycon
>>> from wend import Differ, Same, relate_runs
>>> pair = P(root) / T(t"{Param('src')}-{Param('dst')}.csv")
>>> found = relate_runs(pair, pair, Same("root"), Differ("src", "dst"))
>>> found.same
'sometimes'
```

Two different pairs can share a name. The trouble is the hyphen. From `x-y` to `z`, and from `x` to `y-z`, both come
out as `x-y-z.csv`. This is the [name that reads two ways](matching.md#ambiguity-is-an-error) again, seen from the
writer's side, and the cure is the same: give each part its own directory, or say with a type or `choices` what each
can be. When the parts can be told apart, so can the runs:

```pycon
>>> month, service = Param("month", type=int), Param("service", type=str)
>>> monthly = P(root) / T(t"{month:02d}-{service}.csv")
>>> relate_runs(monthly, monthly, Same("root"), Differ("service", "month")).same
'never'
```

That is as good as the `Differ` in it. If two of your runs do have the same month and service, they will write the same file.
To *differ*, two values have to be written differently too. `1` and `"1"` are different in Python and the same in a file name,
so they count as one value here. Declaring a `type=`, as above, keeps such pairs out.

## Will a step's requirements be met? {#obligations}

`convert` requires a raw file. Whether there is one is for the world to provide. `report` requires a clean one, and
`convert` ensures that. [`obligations`][wend.effects.EffectGraph.obligations] sorts every requirement in a schedule
this way. Add a step that audits the clean file, and one that tries to read the raw file after it is deleted:

```pycon
>>> audit = Step(out=clean.requires(File, Exists))
>>> late = Step(src=raw.requires(File, Exists, Readable))
>>> graph = EffectGraph({"convert": convert, "audit": audit, "purge": purge, "late": late})
>>> for o in graph.obligations(["convert", "audit", "purge", "late"]):
...     if o.status in ("discharged", "refuted"):
...         print(o)
audit.out requires exists of {root}/clean/{day}.csv: discharged by convert.dst
audit.out requires file of {root}/clean/{day}.csv: discharged by convert.dst
late.src requires exists of {root}/raw/{day}.csv: refuted by purge.old, so the check fails
late.src requires read of {root}/raw/{day}.csv: refuted by purge.old, so the check fails
```

*Discharged* means an earlier step provides it. *Refuted* means an earlier step makes it false, and this one will
fail. The rest are *external*, for the world to provide, or *at risk*, because a step in between may change it. All
of this supposes that each step does what it declares and that nothing else touches the files
([`ASSUMPTIONS`][wend.effects.ASSUMPTIONS]).

## Directories that a step makes on the way

Writing `out/mon.csv` may also make `out/`. That can matter to a step that checks whether it *could* create
something there, because the answer changes once the directory appears. So two steps like these are kept apart:

```pycon
>>> stats = Step(out=(P(root) / "out" / "summary.json").requires(Creatable).ensures(File))
>>> export = Step(out=(P(root) / "out" / T(t"{day}.csv")).requires(Creatable).ensures(File))
>>> EffectGraph({"export": export, "stats": stats}).stages()
[['export'], ['stats']]
```

If you know that the directory is there before the pipeline starts, say so:

```pycon
>>> EffectGraph({"export": export, "stats": stats}, existing=[P(root) / "out"]).stages()
[['export', 'stats']]
```

wend assumes that a step makes missing directories in the forgiving way, as `os.makedirs(..., exist_ok=True)` does. If
a step needs a directory to exist, or insists on making it, declare the directory as one of its paths: with
`requires(Exists, Dir)`, or with `requires(Absent)` and `ensures(Exists, Dir)`.

A path declared with no conditions at all is kept apart from everything it touches, since nothing says what happens
to it.

## What this can't see {#what-the-graph-cannot-see}

- **Code.** wend compares what steps *declare*. If `purge` also empties a cache and doesn't say so, no comparison of
  descriptions will find it.
- **Files with two names.** Paths are compared as text. A symbolic link, a `..`, or one absolute and one relative
  spelling of a file look like two files. So do `Report.csv` and `report.csv`, which are one file on most Macs and on Windows.
- **Steps you left out.** Another job that writes to the same directory is invisible until you add it to the graph.
- **Outputs known only from the data.** A step can leave a parameter open, to say "one of these, I don't know which",
  and wend then allows for all of them. It is a safe answer, and it may order more than is needed.

## What this leaves open

You have now seen answers that hold for every value, answers that hold for one moment, and answers that hold if you
described your steps correctly. [What wend promises](guarantees.md) sorts them out.

*In use:* [Taxi trips, lost and found](../tutorial/taxi-dataset.md), where all of this finds two mistakes in a real job, and
[Reading a pipeline that doesn't use wend](../tutorial/wikidata-pq.md), where it finds what a design rests on.

*Reference:* [`relate`][wend.relate], [`relate_runs`][wend.relate_runs], [`wend.effects`][wend.effects], and
[SEMANTICS.md
§15](https://github.com/lmmx/wend/blob/master/docs/SEMANTICS.md#15-relations-between-families), which has the exact
rules.

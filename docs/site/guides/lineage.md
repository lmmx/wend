---
description: "An upload is corrected and you need to know which reports are now wrong. Record what each step makes from what, find what depends on a changed file, and name cached results after their inputs."
---

# Know what a file was made from

On Monday an upload arrives, a step cleans it, and another writes a report. On Wednesday the upload is corrected. Which files are
wrong now?

If the names are regular you might guess. But a name says what a file is *for*, and not which contents it was made from. That has to
be written down when the file is made. A [`Ledger`][wend.lineage.Ledger] does this: each time a step runs, it adds a line saying
what was made from what, with a digest of each file's contents.

If every output has one source and its name says which, you may not need this: a [lens](lenses.md) works from the names alone. A ledger is
for outputs with several inputs, and for knowing whether the *contents* are still what they were. It only knows about work that was run through it.

This guide records two steps, finds what a correction affects, and then uses the same digests to name cached results. It needs Python
3.14 and wend, with no extras. Run the examples in order, in an empty directory. If `Param` and `T` are new to you, the
[quickstart](../getting-started/quickstart.md) introduces them.

## Two steps, and a ledger

Each path is defined from the one before. [`cousin`][wend.PathExpr.cousin] goes from a file to a neighbouring directory, here up one and into
`clean`, and names a file there. The `tag`s are notes to yourself, which will turn up again later:

```python
from wend import P, Param, T
from wend.lineage import explain, tags

root, day = Param("root"), Param("day")

raw = (P(root) / "raw" / T(t"{day}.csv")).tag(source="upload")
clean = raw.cousin("../clean", T(t"{day}.csv")).tag(stage="clean")
report = clean.cousin("../reports", T(t"{day}.md"))
```

The steps say what they read and what they create, as in [Run a step safely](pipelines.md):

```python
from pathlib import Path

from wend import Absent, Creatable, Exists, File, Readable, Step
from wend.lineage import Ledger

clean_step = Step(
    raw=raw.requires(File, Exists, Readable),
    clean=clean.requires(Absent, Creatable).ensures(File, Exists),
)
report_step = Step(
    clean=clean.requires(File, Exists, Readable),
    report=report.requires(Absent, Creatable).ensures(File, Exists),
)

Path("data/raw").mkdir(parents=True)
Path("data/raw/mon.csv").write_text("id,value\n1,3\n2,4\n")
ledger = Ledger("data/lineage.jsonl")
```

## Record each step as it runs

[`Ledger.run`][wend.lineage.Ledger.run] runs a step just as `with step(...)` does. If it succeeds, a line is added to the file. What
goes in the line is what the step *declared*, so a file it read without saying so isn't recorded:

```python
with ledger.run(clean_step, root="data", day="mon") as p:
    p["clean"].parent.mkdir(exist_ok=True)
    p["clean"].write_text(p["raw"].read_text().replace(",", "\t"))

with ledger.run(report_step, root="data", day="mon") as p:
    p["report"].parent.mkdir(exist_ok=True)
    rows = p["clean"].read_text().splitlines()[1:]
    p["report"].write_text(f"{len(rows)} rows\n")
```

```pycon
>>> len(ledger.records())
2
```

The ledger stores absolute paths. This shortens them for the page:

```python
import os


def rel(paths):
    return [os.path.relpath(p) for p in paths]
```

## Ask what the correction affects

First, where did the report come from? [`upstream`][wend.lineage.Ledger.upstream] goes back through everything that led to it, and
[`downstream`][wend.lineage.Ledger.downstream] forward to everything that follows from a file:

```pycon
>>> rel(ledger.upstream("data/reports/mon.md"))
['data/clean/mon.csv', 'data/raw/mon.csv']
>>> rel(ledger.downstream("data/raw/mon.csv"))
['data/clean/mon.csv', 'data/reports/mon.md']
```

Now the correction arrives:

```python
Path("data/raw/mon.csv").write_text("id,value\n1,3\n2,5\n")
```

[`stale`][wend.lineage.Ledger.stale] reads a file's inputs again and lists those that are no longer what they were:

```pycon
>>> rel(ledger.stale("data/clean/mon.csv"))
['data/raw/mon.csv']
>>> ledger.stale("data/reports/mon.md")
[]
```

The clean file is out of date, because the upload it was made from has changed. But the report's list is empty. That is right, and could
mislead you. The report was made from the *clean* file, and nobody has remade that yet. `stale` looks one step back, and only at inputs.

So an empty list doesn't mean that a file is good. You also get one for a file that was never recorded, or was deleted, or was edited by hand after it was
made. To find what has to be made again, ask of each output whether it is missing, was never recorded, or has inputs that changed. Then
look forward from those:

```python
def to_rebuild(outputs):
    todo = [
        p
        for p in outputs
        if not os.path.exists(p) or ledger.provenance(p) is None or ledger.stale(p)
    ]
    for path in list(todo):
        todo += [p for p in ledger.downstream(path) if p not in todo]
    return todo
```

```pycon
>>> rel(to_rebuild(["data/clean/mon.csv", "data/reports/mon.md"]))
['data/clean/mon.csv', 'data/reports/mon.md']
```

The list of outputs is yours to supply, from what you *meant* to make. ([Find the missing shards](datasets.md) shows how to list
that.) This still doesn't notice an output that someone edited by hand, or an input that changed *while* the step was reading it, since the
ledger takes its digests when the step has finished.

wend tells you what is affected. Making the files again, and in what order, is for your code or a workflow tool. The two steps on this
page would refuse, because each requires its output to be `Absent`: delete the old file first, or [declare that the step may
replace it](pipelines.md#you-do-want-to-overwrite).

### If the step swaps its output into place {#recording-after-a-swap}

`Ledger.run` records the output as the step ends. The safe way to replace a file writes a temporary one, and moves it into place *after* the step. The
ledger would then store a digest of the old file. In that case, run the step with a plain `with`, and record the result yourself once it is in place:

```python
from wend import Writable

part = clean.with_suffix(".csv.part")
again = Step(
    raw=raw.requires(File, Exists, Readable),
    part=part.requires(Absent, Creatable).ensures(File, Exists),
    clean=clean.requires(Writable),
)

with again(root="data", day="mon") as p:
    p["part"].write_text(p["raw"].read_text().replace(",", "\t"))
os.replace(p["part"], p["clean"])
ledger.record(p["clean"], inputs=[p["raw"]])
```

```pycon
>>> ledger.stale("data/clean/mon.csv")
[]
>>> rel(ledger.stale("data/reports/mon.md"))
['data/clean/mon.csv']
```

The clean file is up to date, and now it is the report's turn.

## Look up how one file was made

When a file looks wrong, its record says where to look. Each record also says which step made a file, with which values, and what tags its description carried:

```pycon
>>> record = ledger.provenance("data/reports/mon.md")
>>> rel(path for path, digest in record.inputs)
['data/clean/mon.csv']
>>> record.operation
"Step(clean='{root}/clean/{day}.csv', report='{root}/reports/{day}.md')"
>>> record.bindings
{'root': 'data', 'day': 'mon'}
>>> record.tags
{'source': 'upload', 'stage': 'clean'}
```

## See which path was defined from which

There are two histories here. The ledger has the history of the *files*. The *description* of the report has one too, since it was
defined from the clean file's, and that from the raw one's ([Paths that move
together](../concepts/relations.md#derivations)). [`explain`][wend.lineage.explain] prints it, and needs no files at all:

```pycon
>>> print(explain(report))
{root}/raw = join({root}, 'raw')
{root}/raw/{day}.csv = join({root}/raw, {day}.csv)
{root}/clean/{day}.csv = cousin({root}/raw/{day}.csv, '../clean', {day}.csv)
{root}/reports/{day}.md = cousin({root}/clean/{day}.csv, '../reports', {day}.md)
```

Tags follow the same chain. The report has none of its own, and [`tags`][wend.lineage.tags] collects those of everything it was built
from. If two share a name, the nearer one wins:

```pycon
>>> dict(clean.tags), dict(report.tags)
({'stage': 'clean'}, {})
>>> tags(report)
{'source': 'upload', 'stage': 'clean'}
```

Neither the history nor the tags are part of the path. They survive `bind`, and don't affect whether two expressions are equal:

```pycon
>>> report == P(root) / "reports" / T(t"{day}.md")
True
>>> tags(report.bind(root="data"))
{'source': 'upload', 'stage': 'clean'}
```

## Name a cached result after its input

A summary takes a while to compute, so you keep it. How do you know, later, that it still belongs to the upload? One way is to put a digest
of the input in its name. If the input changes, so does the name, and the old result is no longer found.

[`content_key`][wend.lineage.content_key] reads a file and gives a short digest. It goes into the path like any other value:

```python
import json

from wend.lineage import content_key

key = Param("key")
summary = P(root) / "cache" / key / "summary.json"


def cached_summary(src):
    out = summary.resolve(root="data", key=content_key(src))
    if not out.exists():
        print("computing", out)
        rows = Path(src).read_text().splitlines()[1:]
        out.parent.mkdir(parents=True, exist_ok=True)
        part = out.with_suffix(".part")
        part.write_text(json.dumps({"rows": len(rows)}))
        os.replace(part, out)
    return out
```

The summary is written under another name and then moved, because a cache trusts any file it finds. Half a file left by a crash would be served
from then on.

The first call does the work. The second finds it done:

```pycon
>>> first = cached_summary("data/raw/mon.csv")
computing data/cache/28c614b91d6d0aec/summary.json
>>> cached_summary("data/raw/mon.csv") == first
True
```

The key can be read back out of the path, and compared with the file as it is now:

```pycon
>>> summary.match(first)["key"] == content_key("data/raw/mon.csv")
True
```

Change the upload, and the two no longer agree. The summary is computed again, under another name:

```python
Path("data/raw/mon.csv").write_text("id,value\n1,3\n2,5\n3,8\n")
```

```pycon
>>> summary.match(first)["key"] == content_key("data/raw/mon.csv")
False
>>> cached_summary("data/raw/mon.csv")
computing data/cache/df0124d58739da13/summary.json
PosixPath('data/cache/df0124d58739da13/summary.json')
```

A result often depends on settings as well as files. [`values_key`][wend.lineage.values_key] makes a key from values, whatever order you
give them in:

```pycon
>>> from wend.lineage import values_key
>>> values_key(model="tiny", epochs=3)
'74341c5f7f50e110'
>>> values_key(epochs=3, model="tiny")
'74341c5f7f50e110'
```

## Where this leads

- [Know which outputs need rebuilding](lenses.md): when each output has one input, and its name says which.
- API reference: [`wend.lineage`][wend.lineage], [`Ledger`][wend.lineage.Ledger],
  [`content_key`][wend.lineage.content_key], [`values_key`][wend.lineage.values_key],
  [`explain`][wend.lineage.explain], [`tags`][wend.lineage.tags]. The rules are in [SEMANTICS.md
  §13](https://github.com/lmmx/wend/blob/master/docs/SEMANTICS.md#13-lineage).

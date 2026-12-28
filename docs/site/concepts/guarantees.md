---
description: "Four kinds of answer, and what each one rests on: how paths are rendered, what you declared, what the disk said at one moment, and what is still being worked out."
---

# What wend promises

Two answers from the earlier chapters look alike:

- *these two steps never write the same file*;
- *this file exists*.

Each came from one call. Suppose each turns out to be wrong. In the first case, a step probably wrote something that
nobody declared. In the second, something probably deleted the file a moment after wend looked. You would look for
the fault in different places, because the two answers rest on different things.

This chapter sorts wend's answers by what they rest on. It is the one to come back to before relying on one.

## The four kinds

| the answer | rests on | so if it is wrong |
|---|---|---|
| As text, a value for one name can't lead out of its directory | how wend renders every path | it is a bug in wend (a link on the disk is another matter: see the third row) |
| Two steps never write the same file | what you declared about them | something you told wend isn't so, or was left out ([the list](#what-you-vouch-for)) |
| The input exists | the disk, at the moment of the check | something changed after it |
| Anything about steps that name their outputs as they go | a proposed module | it isn't in a release, and may change |

## What holds however you use it

These are about the text of paths, and need nothing from you or from the disk:

- **A rendered path is the one `pathlib` would build** from the same values. Where that would change the
  path's structure, such as a `/` inside a name, wend refuses the value.
- **A reading renders back to its path.** What [`match`][wend.PathExpr.match] and [`glob`][wend.PathExpr.glob] return
  has been rendered and compared. If a name has two readings, you get an error and not a guess.
- **A bound name stays put.** A value for a segment or a [`SubPath`][wend.SubPath] renders at or below the directory
  you joined it to. [The limits](parameters.md#why-a-segment-cannot-traverse) are about starting directories, text
  you join yourself, and changing the name of an empty sub-path.
- **[`Under`][wend.Under] holds for every path rendered with it,** as far as the text goes.

Some of these hold because of how the code is built: a reading is always checked before it is returned. Others are
properties that wend's tests try to break with random expressions. [SEMANTICS.md
§8](https://github.com/lmmx/wend/blob/master/docs/SEMANTICS.md#8-what-is-guaranteed-by-construction-and-what-is-only-tested)
says which is which.

## What holds if your declarations do

[`relate`][wend.relate], [`relate_runs`][wend.relate_runs] and
[`EffectGraph`][wend.effects.EffectGraph] compare descriptions. `'never'` is a statement about every value the
descriptions allow, and not a sample of them: none makes the two paths equal. It assumes values of Python's builtin types,
since a class of your own can print itself as anything it likes. If it were wrong about the descriptions themselves, that
would be a bug in wend, and its tests look for one by trying many small expressions exhaustively.

Whether the descriptions match your program is up to you. Take this step, whose code does more than it says:

```python
from pathlib import Path

from wend import Exists, P, Param, Step, T

day = Param("day")
tidy = Step(out=(P("tidy") / T(t"{day}.csv")).ensures(Exists))
other = Step(out=(P("latest") / "today.csv").ensures(Exists))


def run_tidy(paths):
    for target in (paths["out"], Path("latest/today.csv")):  # the second is undeclared
        target.parent.mkdir(exist_ok=True)
        target.write_text("tidy\n")
```

```pycon
>>> from wend.effects import EffectGraph
>>> EffectGraph({"tidy": tidy, "other": other}).independent("tidy", "other")
True
>>> with tidy(day="mon") as p:
...     run_tidy(p)
>>> Path("latest/today.csv").exists()
True
```

wend calls the two steps independent, and they aren't. It read `tidy` and not `run_tidy`. Nothing raised an error,
either: a [`Step`][wend.Step] checks the paths it was told about.

### If a `'never'` turns out to be wrong {#what-you-vouch-for}

These are the places to look. You vouch for all of them:

- every path a step touches is declared, with what it does there;
- every step that shares the files is in the graph, and if a step runs several times at once, you asked
  [`relate_runs`][wend.relate_runs] about it too;
- two runs do differ in what you gave to [`Differ`][wend.Differ];
- the directories named in `existing=` were there at the start;
- one file isn't reached by two names: through a link or a `..`, by an absolute and a relative path, or by capital and small letters on
  a disk that treats them alike.

**What you get in return** is the part that is hard to do by eye: every pair of paths compared, for every value, with
the doubtful cases reported as doubtful.

## What was true when wend looked

[`check`][wend.PathExpr.check], [`confirm`][wend.PathExpr.confirm], a `Step` on its way in and out,
[`Tree.validate`][wend.schema.Tree.validate] and `glob` report on the disk. Each is right about a moment that has
passed by the time you have the answer. They find mistakes. They don't hold the files still, and they aren't a
security boundary against a program that is changing the disk under you.

A record from [`checked`][wend.PathExpr.checked] is the same: it says that a check was made, and what it found. The
[lineage ledger](../guides/lineage.md) can tell you later that an input has changed since, by reading it again.

## What is still being worked out

One kind of step doesn't fit well yet: one that learns what to write from the data it reads. It can be *compared* with others
today, and its outputs have to be checked and recorded by hand, as [the end of the taxi
tutorial](../tutorial/taxi-dataset.md#outputs-known-only-from-the-data) shows.

A module for such steps, `wend.history`, is proposed and is not in any release. Its answers would mix the second and third
kinds: what the disk said when each run began and ended, and your word that every job which writes those files is
recorded. [Run a job again without counting its old files](../guides/reruns.md) works through one, and [lists what it rests
on](../guides/reruns.md#what-this-rests-on). Only that guide depends on it.

## Using it with this in mind

- Declare *every* path a step touches, including the temporary ones. The comparison is only as good as the list.
- Treat `'sometimes'` and `'unknown'` as yes.
- Where a mistake would be costly, use both kinds of answer. Compare the plan before you run it, then check each
  step as it runs.

That is the end of the explanation. To put it to work, take the guide nearest to your problem, or read [how it applies to
a real pipeline](../tutorial/wikidata-pq.md) that was written without wend.

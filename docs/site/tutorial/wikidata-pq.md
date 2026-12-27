---
description: "A real pipeline splits a Wikidata dump with many threads and one careful collector. Describe three of its files, and wend shows which names keep the threads apart, which relies on the data, and which needs the collector."
---

# Reading a pipeline that doesn't use wend

[wikidata-pq](https://github.com/lmmx/wikidata-pq) turns a dump of Wikidata, one enormous JSON file, into Parquet
tables. The dump is cut into chunks, and many threads work at once, one chunk each. When a chunk is done, a single
thread collects it: it gives the chunk's files their final numbers, and adds a line for them to a manifest.

It works, and it was written with no help from wend. That makes it a fair test of a question you may have about
your own code: *why* is this safe? Which part of the design stops two threads from writing one file? The answer is
usually in somebody's head. Here we describe three of the pipeline's files and see what the descriptions can tell us,
and what they can't.

The page assumes that you have met `Same` and `Differ`, in the [taxi tutorial](taxi-dataset.md) or in [What steps do
to each other](../concepts/interference.md#across-runs-of-one-step).

## Three files, three ways of being named

Every thread writes to the same release of the dataset, and no two work on the same chunk:

```python
from wend import Differ, P, Param, Same, T, relate_runs

root, release = Param("root"), Param("release")
chunk = Param("chunk", type=int)

two_chunks = Same("root", "release"), Differ("chunk")
```

First, the **part** that holds a chunk's rows. It is named after the chunk:

```python
data = P(root) / release / "data"
part = data / "routed" / T(t"chunk_{chunk}.parquet")
```

Second, the **references** cited by those rows. This file is named after what is in it: the number of rows, and the
first and last entity. (Wikidata numbers its entities: Q42 is Douglas Adams.)

```python
rows = Param("rows", type=int)
first, last = Param("first", type=int), Param("last", type=int)
refs = P(root) / release / "claims_refs" / T(t"{rows}-Q{first}-Q{last}.parquet")
```

Third, the **manifest**, one list for the whole dataset:

```python
manifest = data / "manifest.jsonl"
```

(The real pipeline has more: a second set for scholarly articles, and up to eleven files beside each part. They follow
the same three patterns. Entities can also be properties, with a P for the Q.)

The question is the same for each of the three: can two threads, on different chunks, meet at one path?

## What the names say

```pycon
>>> for name, path in [("part", part), ("refs", refs), ("manifest", manifest)]:
...     print(f"{name:9}", relate_runs(path, path, *two_chunks).same)
part      never
refs      sometimes
manifest  always
```

**The part is safe by its name.** Two chunks have two numbers, so they have two files. That holds as long as no two threads
are given the same chunk, which is what `Differ("chunk")` told wend. The name does the rest, and nothing about the data
matters.

**The manifest is never safe by its name.** Every chunk's line goes to the same file. If the threads wrote it
themselves, one could write over another. This is why there is one collecting thread, and it shows exactly which file
needs it. But look at what wend has *not* said. It hasn't said that there is only one collector. That is a fact about how
the program runs, and no path mentions it. The comparison shows where the design leans on that fact.

**The references are the interesting case.** The name never mentions the chunk, so as far as the names go, two chunks
could produce the same one.

## What the data has to promise

What keeps them apart is the data. The pipeline relies on each entity being listed once in the dump. If so, two chunks can't
begin with the same one. Say that, in place of "the chunks differ":

```pycon
>>> relate_runs(refs, refs, Same("root", "release"), Differ("first")).same
'never'
```

So the file is safe *if* no two chunks start with the same entity. wend found what the name needs, and took your word
that it is so. It can't look in the dump. You now have a sentence that you could write in a comment, or test.

## The same name, on a second run

A name made from the data has another consequence, which has nothing to do with two threads. Suppose the pipeline is stopped, and
run again on a newer dump, in which chunk 7 has gained a row:

```pycon
>>> values = {"root": "wd", "release": "2026", "chunk": 7, "first": 42, "last": 99}
>>> part.render(values, rows=1000) == part.render(values, rows=1001)
True
>>> refs.render(values, rows=1000)
'wd/2026/claims_refs/1000-Q42-Q99.parquet'
>>> refs.render(values, rows=1001)
'wd/2026/claims_refs/1001-Q42-Q99.parquet'
```

The part's name depends only on the chunk, so the second run replaces the first run's file. The references' name has the number
of rows in it, so the second run writes a *new* file, and the old one stays behind. wend's journal records [running the pipeline's own
code](https://github.com/lmmx/wend/blob/master/docs/journal/2026-12-24-run-constraints.md) in this way, on made-up data, and four
old files were left, all of them in `claims_refs`. wikidata-pq is ready for that: when it later finds that the row counts in those
files don't add up, it goes back to the original claims, which is slower and right.

## What each file's safety rests on

| file | why two threads don't collide | who vouches for it |
|---|---|---|
| part | the chunk's number is in the name, and each chunk goes to one thread | wend for the name, you for the threads |
| references | no two chunks start with the same entity | you, about the data |
| manifest | only one thread writes it | you, about the program |

Nothing here was broken. What the exercise gave is the third column. The next person to change this code can see that
renaming a part is delicate, that the references depend on the dump, and that a second collecting thread would need
some other protection for the manifest.

It also shows where descriptions of paths run out. That the manifest's lines are in order, that a
number counts the parts before it, or that someone reading the manifest sees only whole lines: those are about what is *in* a file
and *when*, and no comparison of names will settle them.

## Trying it on your own code

You don't have to adopt wend to do this. Pick a step that runs in parallel, write down the path of each file it
writes, and ask `relate_runs` about two runs. Where it says `'never'`, the name is doing the work. Where it
doesn't, find out what is, and write it down.

The journal entry above describes the whole of the pipeline's split, and checks the description against every file that the real
code touched. Part of it uses an experimental model of runs that is not in any release. Everything on this page
runs on the released wend.

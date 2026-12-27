---
description: "In January 2026 five essays asked what Python's paths forget. How each idea fared when it was built: which worked as written, which needed a condition nobody had stated, and which are still open."
---

# From the Future Paths essays to wend

wend began as a complaint. In January 2026 its author wrote that [Python never got better path
types](https://cog.spin.systems/future-paths): a path that must exist and one that must not are the same type, and once you have
joined a file name to a directory, nothing remembers that you did. Five essays followed, each taking the idea further, and the last two asked how
to make it fast.

This page follows the ideas from the essays into the library. It is for readers who came from the essays and want to know what became of them,
and for anyone curious about why wend is the way it is. You don't need it to use wend.

One distinction runs through all five: *describing* a path is different from *having* one. The library is built on it. Several of the
details had to change, and the sections below say which and why.

## Part 1: could a path say what it is for? {#part-1-semantic-types}

[Semantic Types](https://cog.spin.systems/future-paths-types) begins with Pydantic's `FilePath` and `NewPath`, which say that a file must
exist, or must not. It asks why Python's own paths can't. From there it goes on to permissions, paths that work in both directions, schemas
for directories, and paths named after their contents.

Two of its sketches work as written, with wend's names:

```pycon
>>> from wend import P, Param
>>> leaf = P("bar")
>>> [p.render() for p in map(leaf.under, ["foo1", "foo2"])]
['foo1/bar', 'foo2/bar']
>>> ROOT = Param("root")
>>> CONFIG = ROOT / "config.yaml"
>>> CONFIG.resolve(root="/actual/root")
PosixPath('/actual/root/config.yaml')
```

Most of the rest is there too, under some name:

| the essay's sketch | in wend |
|---|---|
| `Path.fragment(...)`, `leaf.under(parent)` | an expression and [`under`][wend.PathExpr.under] |
| `PathVar("root")`, `CONFIG.collect(paths)` | [`Param`][wend.Param], [`resolve`][wend.PathExpr.resolve], and [values from objects][wend.bindings] |
| `FilePath`, `DirectoryPath`, `NewPath` | the conditions [`File`][wend.File], [`Dir`][wend.Dir], [`Exists`][wend.Exists] and [`Absent`][wend.Absent] |
| `Path[Readable]`, `Path[Writable, MayCreate]` | [`Readable`][wend.Readable], [`Writable`][wend.Writable], [`Creatable`][wend.Creatable] and [`Listable`][wend.Listable] |
| `Path[Under[STATIC_ROOT]]` | [`Under`][wend.Under], and names that can't leave their directory |
| pre- and postconditions on pipeline steps | [`requires`][wend.PathExpr.requires], [`ensures`][wend.PathExpr.ensures] and [`Step`][wend.Step] |
| `PathLens(forward=..., backward=...)` | [`Lens`][wend.Lens], built from two expressions instead of two functions |
| `.tag(...)`, `provenance`, `trace_lineage()` | [`tag`][wend.PathExpr.tag], [`explain`][wend.lineage.explain] and [`Ledger`][wend.lineage.Ledger] |
| content-addressed paths, as in Nix | [`content_key`][wend.lineage.content_key] |
| `@directory_schema class MLProject` | [`wend.schema.Tree`][wend.schema.Tree], with `validate` and `scaffold` |
| schema inference, after genson | [`wend.infer.infer`][wend.infer.infer] and [`from_inferred`][wend.schema.from_inferred] |
| `UserConfig`, `SystemConfig` and `DefaultConfig`, tried in order; `&`, `-` and `PathQ` | [unions][wend.PathUnion] with [`first`][wend.PathUnion.first], and [queries][wend.Query] |
| `XDG.CACHE_HOME` | [`wend.anchors`][wend.anchors] |
| fsspec and other filesystems | [`wend.fs.FsspecFS`][wend.fs.FsspecFS], for searches, inference and checks |

Two ideas changed on the way.

**A type can't promise that a file is readable.** The essay hoped that `Path[Readable]` in a signature would be something a type checker could
verify. But a file can stop being readable while the program runs, and a type can't change with it. In wend a condition is
[checked when the program runs](../concepts/effects.md). What a type *can* say is something about the past: that somebody did check, and what they
found. That is what [`Checked`][wend.Checked] is for. A function that asks for one can't be called with a path nobody has looked at, and must still be
ready for the file to have gone.

**A lens doesn't need two functions.** The essay's takes one for each direction. If you write both, they can disagree. wend's takes two
*descriptions* and derives both directions, by reading one and filling in the other.

## Part 2: could it remember where it came from? {#part-2-connectivity}

[Connectivity](https://cog.spin.systems/future-paths-connectivity) begins with one line:

```python
from pathlib import Path

project_root = Path("/home/me/myproject")
config = project_root / "config.yaml"
```

After it runs, `config` is a path that happens to begin with the same letters as `project_root`. That one was built from the other is gone. The
essay asks for the relation to be kept, so that you could move the root and have the config follow.

That is what [Paths that move together](../concepts/relations.md) describes:

```pycon
>>> Root = Param("Root")
>>> csv_in = Root / "data" / "input.csv"
>>> schema = csv_in.sibling("schema.json")
>>> schema.render(Root="/tmp/proj")
'/tmp/proj/data/schema.json'
>>> moved = schema.rebase(csv_in, P("/archive/input.csv"))
>>> moved.render()
'/archive/schema.json'
```

A path made from a path that was itself made from another keeps the whole chain, so moving any of them moves what follows.

The essay also wondered about putting this in the types, as `Path[Under[root]]` for one particular `root`. Python's types can't refer to a
value like that. `Under` is checked as the program runs.

## Part 3: could it wait for its values? {#part-3-deferred-path-ification}

[Deferred Path-ification](https://cog.spin.systems/future-paths-template-strings) has the first working code. Python 3.14's t-strings keep
their pieces apart, so a gap can be put in one and filled later. The essay's examples still run:

```pycon
>>> from pathlib import Path
>>> from wend import T
>>> root, idx, total = Param("root"), Param("idx"), Param("total")
>>> chunk_file_t = root / "chunks" / T(t"chunk_{idx:03}-of-{total:03}.parquet")
>>> chunk_file_t.resolve({"root": Path("/data"), "idx": 1, "total": 10})
PosixPath('/data/chunks/chunk_001-of-010.parquet')
>>> chunk_file_t.parent.resolve({"root": Path("/data")})
PosixPath('/data/chunks')
>>> chunk_file_t.with_suffix(".json").resolve(
...     {"root": Path("/data"), "idx": 5, "total": 10}
... )
PosixPath('/data/chunks/chunk_005-of-010.json')
```

The proof of concept kept a tree of joins: this, joined to that, joined to the other. wend cuts every path at its slashes instead, and keeps a
list of pieces. It is a small change on paper, and it is what everything since has rested on. When you know how many pieces a path has
before its values arrive:

- you know when `.parent` can be answered now, and [when it has to wait](../concepts/operations.md);
- a value for one piece [can't bring others with it](../concepts/parameters.md);
- a finished path can be lined up with its description and [read back](../concepts/matching.md). None of the essays has this. It came
  with the list.

## Part 4: is it a kind of compiler? {#part-4-compilation-theory}

[Compilation Theory](https://cog.spin.systems/future-paths-compilation-theory) looks at path operations as terms to be simplified. One of its
rules is that the parent of a join is what was on the left:

```text
Parent(Join(a, b)) → a
```

It looks obvious, and it is wrong as it stands. If `b` is two directories, `x/y`, the parent is `a/x` and not `a`. wend applies the rule only where it
holds, and leaves the question open where it can't know:

```pycon
>>> from wend import SubPath
>>> (Root / "a/b").parent
PathExpr('{Root}/a')
>>> (Root / SubPath("rel")).parent
PathExpr('parent({Root}/{rel...})')
```

The rule holds when the right-hand side is exactly *one* piece, a condition that the essay didn't state. The first release, wend 0.1, didn't have it either, and
gave `/x` for `(root / "a/b").parent` where `pathlib` gives `/x/a`. The
[retrospective](https://github.com/lmmx/wend/blob/master/docs/journal/2026-10-17-retrospective-17.md) tells how that was found. It is the reason that
wend now has [a written contract](https://github.com/lmmx/wend/blob/master/docs/SEMANTICS.md), and tests that compare it with `pathlib` on random
expressions.

The essay's main conclusion held: Python's own operators build the expression, and no parser is needed. The machine it sketched for running
expressions wasn't built. Its chief benefit was to compute a shared part once, and [`compile_many`][wend.compile_many] does that.

## Part 5: does it need Rust to be fast? {#part-5-lazy-execution}

[Lazy Execution](https://cog.spin.systems/future-paths-lazy-execution) designs a backend in Rust, after the way Polars works: collect the operations,
simplify them, and run the result many times.

**wend has no Rust backend.** The aim was to compile once and make many paths without walking the expression each time, and that turned out to be
possible in Python:

- [`compile`][wend.PathExpr.compile] writes a Python function for one expression, with its checks and formats built in;
- `compile().many` and `compile().columns` run it over many rows;
- [`resolve_frame`][wend.frame.resolve_frame] makes a whole column in Polars, which is written in Rust already.

The essay's own interface, `T("chunk_{idx}.parquet", ["idx"])`, left formatting to the caller. A t-string keeps it in place. Whether a native backend
would be worth having is still open, and is to be decided by measurement ([issue #37](https://github.com/lmmx/wend/issues/37)).

## What came after the essays

The essays are about one path at a time. The question that wend now spends most effort on isn't in them: given two *descriptions*, [could they ever
name the same file](../concepts/interference.md)? It grew out of part 1's idea of saying what a pipeline step needs and promises. Once steps say that, they
can be compared.

Still open:

- **Steps that find out their outputs as they go.** [An experiment](../concepts/guarantees.md#what-is-still-being-worked-out), in no release.
- **Types that follow a pipeline.** A type can record that a check was made. Whether what it found is still true three steps later depends on
  everything in between, which is a question for the [graph](../concepts/interference.md#obligations).
- **A native backend,** if measurements ever justify one.

The [project history](history.md) lists the journal entries where each of these was worked out. The [trajectory
entry](https://github.com/lmmx/wend/blob/master/docs/journal/2026-10-17-trajectory-40.md) tells the story up to October in more detail.

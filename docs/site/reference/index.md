---
description: "Look up a name in wend's public API: by what you want to do, or by module. Generated from the docstrings, with links to the page that explains each part."
---

# API reference

The pages below this one list every public name, module by module, with its arguments, what it returns and what it raises. They are written for someone who knows what they are
looking for. If you don't yet, the middle column says where each idea is explained.

## By what you want to do

| to | read | then look up |
|---|---|---|
| write a path with gaps | [What an expression keeps](../concepts/expressions.md) | [`P`][wend.P], [`T`][wend.T], [`PathExpr`][wend.PathExpr] |
| say what may go in a gap | [What a value may do to a path](../concepts/parameters.md) | [`Param`][wend.Param], [`Segment`][wend.Segment], [`SubPath`][wend.SubPath], [`AnyPath`][wend.AnyPath], [`Absolute`][wend.Absolute] |
| fill it in | [From values to a path, and back](../concepts/matching.md) | [`render`][wend.PathExpr.render], [`resolve`][wend.PathExpr.resolve], [`bind`][wend.PathExpr.bind], [`bindings`][wend.bindings] |
| read values out of a path | [From values to a path, and back](../concepts/matching.md) | [`match`][wend.PathExpr.match], [`match_all`][wend.PathExpr.match_all], [`Match`][wend.Match] |
| find files | [Find the missing shards](../guides/datasets.md) | [`glob`][wend.PathExpr.glob], [`where`][wend.PathExpr.where], [`Query`][wend.Query] |
| take or change a part of a path | [Changing a path before it has values](../concepts/operations.md) | [`parent`][wend.PathExpr.parent], [`with_suffix`][wend.PathExpr.with_suffix], [`relative_to`][wend.PathExpr.relative_to] |
| move a path, or define one beside another | [Paths that move together](../concepts/relations.md) | [`sibling`][wend.PathExpr.sibling], [`cousin`][wend.PathExpr.cousin], [`rebase`][wend.PathExpr.rebase] |
| pair two layouts | [Know which outputs need rebuilding](../guides/lenses.md) | [`Lens`][wend.Lens] |
| check the disk around a job | [What must be true on the disk](../concepts/effects.md) | [`requires`][wend.PathExpr.requires], [`ensures`][wend.PathExpr.ensures], [`Step`][wend.Step], [conditions][wend.conditions] |
| compare jobs before they run | [What steps do to each other](../concepts/interference.md) | [`relate`][wend.relate], [`relate_runs`][wend.relate_runs], [`EffectGraph`][wend.effects.EffectGraph] |
| describe a whole directory | [Describe a directory you already have](../guides/existing-trees.md) | [`infer`][wend.infer.infer], [`Tree`][wend.schema.Tree], [`PathUnion`][wend.PathUnion] |
| make many paths quickly | [Find the missing shards](../guides/datasets.md#render-every-expected-path) | [`compile`][wend.PathExpr.compile], [`compile_many`][wend.compile_many], [`resolve_frame`][wend.frame.resolve_frame] |
| run a job again when its outputs depend on the data (not in a release yet) | [Run a job again without counting its old files](../guides/reruns.md) | [`Runs`][wend.history.Runs], [`History`][wend.history.History] |
| record what was made from what | [Know what a file was made from](../guides/lineage.md) | [`Ledger`][wend.lineage.Ledger], [`content_key`][wend.lineage.content_key], [`explain`][wend.lineage.explain] |

## By module

Most names can be imported from `wend` itself. The others live in the module that shows them.

| module | holds |
|---|---|
| [`wend`](api/wend.md) | expressions, parameters, matching, lenses, unions, and comparing paths |
| [`wend.conditions`](api/conditions.md) | what a path can be required to be, and `Step` |
| [`wend.effects`](api/effects.md) | comparing the steps of a pipeline |
| [`wend.schema`](api/schema.md) | describing and validating a directory |
| [`wend.infer`](api/infer.md) | suggesting a layout from the files that are there |
| [`wend.query`](api/query.md) | filters for a search |
| [`wend.lineage`](api/lineage.md) | the ledger, digests, and how an expression was built |
| [`wend.history`](api/history.md) | runs that find their own files, and what they leave (not in a release yet) |
| [`wend.anchors`](api/anchors.md) | the home, working and XDG directories |
| [`wend.templates`](api/templates.md) | ready-made numbered names |
| [`wend.errors`](api/errors.md) | every exception |
| [`wend.fs`](api/fs.md) | disks other than the local one (needs `wend[fsspec]` for `FsspecFS`) |
| [`wend.frame`](api/frame.md) | paths for the rows of a DataFrame (needs `wend[polars]`) |
| [`wend.pydantic`](api/pydantic.md) | paths in the fields of a model (needs `wend[pydantic]`) |

Names that begin with `_` are private and aren't listed. For the exact rules that these functions follow, see
[SEMANTICS.md](https://github.com/lmmx/wend/blob/master/docs/SEMANTICS.md). For what changed between releases, see
[MIGRATING.md](https://github.com/lmmx/wend/blob/master/docs/MIGRATING.md).

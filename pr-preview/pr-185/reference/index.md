# API reference

The pages below this one list every public name, module by module, with its arguments, what it returns and what it raises. They are written for someone who knows what they are looking for. If you don't yet, the middle column says where each idea is explained.

## By what you want to do

| to | read | then look up |
| --- | --- | --- |
| write a path with gaps | [What an expression keeps](<https://lmmx.github.io/wend/pr-preview/pr-185/concepts/expressions/index.md>) | `P`, `T`, `PathExpr` |
| say what may go in a gap | [What a value may do to a path](<https://lmmx.github.io/wend/pr-preview/pr-185/concepts/parameters/index.md>) | `Param`, `Segment`, `SubPath`, `AnyPath`, `Absolute` |
| fill it in | [From values to a path, and back](<https://lmmx.github.io/wend/pr-preview/pr-185/concepts/matching/index.md>) | `render`, `resolve`, `bind`, `bindings` |
| read values out of a path | [From values to a path, and back](<https://lmmx.github.io/wend/pr-preview/pr-185/concepts/matching/index.md>) | `match`, `match_all`, `Match` |
| find files | [Find the missing shards](<https://lmmx.github.io/wend/pr-preview/pr-185/guides/datasets/index.md>) | `glob`, `where`, `Query` |
| take or change a part of a path | [Changing a path before it has values](<https://lmmx.github.io/wend/pr-preview/pr-185/concepts/operations/index.md>) | `parent`, `with_suffix`, `relative_to` |
| move a path, or define one beside another | [Paths that move together](<https://lmmx.github.io/wend/pr-preview/pr-185/concepts/relations/index.md>) | `sibling`, `cousin`, `rebase` |
| pair two layouts | [Know which outputs need rebuilding](<https://lmmx.github.io/wend/pr-preview/pr-185/guides/lenses/index.md>) | `Lens` |
| check the disk around a job | [What must be true on the disk](<https://lmmx.github.io/wend/pr-preview/pr-185/concepts/effects/index.md>) | `requires`, `ensures`, `Step`, conditions |
| compare jobs before they run | [What steps do to each other](<https://lmmx.github.io/wend/pr-preview/pr-185/concepts/interference/index.md>) | `relate`, `relate_runs`, `EffectGraph` |
| describe a whole directory | [Describe a directory you already have](<https://lmmx.github.io/wend/pr-preview/pr-185/guides/existing-trees/index.md>) | `infer`, `Tree`, `PathUnion` |
| make many paths quickly | [Find the missing shards](<https://lmmx.github.io/wend/pr-preview/pr-185/guides/datasets/#render-every-expected-path>) | `compile`, `compile_many`, `resolve_frame` |
| run a job again when its outputs depend on the data (not in a release yet) | [Run a job again without counting its old files](<https://lmmx.github.io/wend/pr-preview/pr-185/guides/reruns/index.md>) | `Runs`, `History` |
| record what was made from what | [Know what a file was made from](<https://lmmx.github.io/wend/pr-preview/pr-185/guides/lineage/index.md>) | `Ledger`, `content_key`, `explain` |

## By module

Most names can be imported from `wend` itself. The others live in the module that shows them.

| module | holds |
| --- | --- |
| [`wend`](<https://lmmx.github.io/wend/pr-preview/pr-185/reference/api/wend/index.md>) | expressions, parameters, matching, lenses, unions, and comparing paths |
| [`wend.conditions`](<https://lmmx.github.io/wend/pr-preview/pr-185/reference/api/conditions/index.md>) | what a path can be required to be, and `Step` |
| [`wend.effects`](<https://lmmx.github.io/wend/pr-preview/pr-185/reference/api/effects/index.md>) | comparing the steps of a pipeline |
| [`wend.schema`](<https://lmmx.github.io/wend/pr-preview/pr-185/reference/api/schema/index.md>) | describing and validating a directory |
| [`wend.infer`](<https://lmmx.github.io/wend/pr-preview/pr-185/reference/api/infer/index.md>) | suggesting a layout from the files that are there |
| [`wend.query`](<https://lmmx.github.io/wend/pr-preview/pr-185/reference/api/query/index.md>) | filters for a search |
| [`wend.lineage`](<https://lmmx.github.io/wend/pr-preview/pr-185/reference/api/lineage/index.md>) | the ledger, digests, and how an expression was built |
| [`wend.history`](<https://lmmx.github.io/wend/pr-preview/pr-185/reference/api/history/index.md>) | runs that find their own files, and what they leave (not in a release yet) |
| [`wend.anchors`](<https://lmmx.github.io/wend/pr-preview/pr-185/reference/api/anchors/index.md>) | the home, working and XDG directories |
| [`wend.templates`](<https://lmmx.github.io/wend/pr-preview/pr-185/reference/api/templates/index.md>) | ready-made numbered names |
| [`wend.errors`](<https://lmmx.github.io/wend/pr-preview/pr-185/reference/api/errors/index.md>) | every exception |
| [`wend.fs`](<https://lmmx.github.io/wend/pr-preview/pr-185/reference/api/fs/index.md>) | disks other than the local one (needs `wend[fsspec]` for `FsspecFS`) |
| [`wend.frame`](<https://lmmx.github.io/wend/pr-preview/pr-185/reference/api/frame/index.md>) | paths for the rows of a DataFrame (needs `wend[polars]`) |
| [`wend.pydantic`](<https://lmmx.github.io/wend/pr-preview/pr-185/reference/api/pydantic/index.md>) | paths in the fields of a model (needs `wend[pydantic]`) |

Names that begin with `_` are private and aren't listed. For the exact rules that these functions follow, see [SEMANTICS.md](<https://github.com/lmmx/wend/blob/master/docs/SEMANTICS.md>). For what changed between releases, see [MIGRATING.md](<https://github.com/lmmx/wend/blob/master/docs/MIGRATING.md>).

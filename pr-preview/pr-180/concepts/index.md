# Why describe a path?

A script saves chunk 7 of a dataset. It knows three things: which split the chunk belongs to, that its number is 7, and that numbers are padded to four digits. Then it makes the path:

```pycon
>>> from pathlib import Path
>>> split, i = "train", 7
>>> Path("data") / split / f"chunk_{i:04d}.parquet"
PosixPath('data/train/chunk_0007.parquet')
```

The path is correct, and all three facts are gone from it. Nothing in `data/train/chunk_0007.parquet` says that `train` was a choice between two, that `0007` was a number, or that `chunk_` is the same in every name. A person can guess. A program that needs to know has to be told again: once as a glob pattern to list the files, once as a regular expression to read their numbers, and often once more in a comment.

## Keep the gaps, and the facts stay

wend works with the path as it was *before* the values went in:

```python
from wend import Param, T

root, split, idx = Param("root"), Param("split"), Param("idx", type=int)
shard = root / split / T(t"chunk_{idx:04d}.parquet")
```

```pycon
>>> shard
PathExpr('{root}/{split}/chunk_{idx:04d}.parquet')
```

This object is a **path expression**. The gaps in it are **parameters**, and giving one a value is **binding** it. The expression knows which parts are fixed, which are gaps, what may go in each gap, and how the value will be written.

An expression becomes an ordinary path when you bind all its parameters and **render** it. For every set of values it accepts, the result is the path `pathlib` would have built from the same values. So you give nothing up by starting from a description. You can also ask it questions first.

## Three questions a finished path can't answer

**Which path do these values make?** An f-string can do this one too:

```pycon
>>> shard.render(root="data", split="train", idx=7)
'data/train/chunk_0007.parquet'
```

**Which values made this path?** The expression is read in the other direction, and the number comes back as a number:

```pycon
>>> shard.match("data/train/chunk_0007.parquet")
Match('data/train/chunk_0007.parquet', {'root': 'data', 'split': 'train', 'idx': 7})
```

**Could these two ever be the same path?** This one is about every value at once. Say a metadata file sits beside each chunk, and you wonder whether writing one could ever overwrite the other:

```pycon
>>> from wend import relate
>>> relate(shard, shard.with_suffix(".json")).same
'never'
```

You could try a thousand values and see no clash. wend compares the two descriptions and sees that the names end differently whatever goes in the gaps.

Most of the library is one of these questions, put to use. Finding files is the second question, asked of each name on the disk. Checking that jobs won't interfere is the third, asked of every pair of files they touch.

## Two kinds of answer

None of those three looked at a disk. They depend only on the expression and the values, so they come out the same on any machine, whether or not the files exist.

Other questions can only be settled by looking. *Does this chunk exist? Can I write here?* wend asks those when you tell it to, and the answer describes the moment it looked.

Keep the two apart as you read on. The first kind stays true. The second can go out of date before the next line runs.

## The rest of the explanation

Eight more chapters follow, in order, and each uses what came before. The first three are about describing one path, the next two about making more paths from it, and the last three about using paths in jobs. You can start using wend after the [quickstart](<https://lmmx.github.io/wend/pr-preview/pr-180/getting-started/quickstart/index.md>) and come back when something surprises you.

1. [What an expression keeps](<https://lmmx.github.io/wend/pr-preview/pr-180/concepts/expressions/index.md>): how to write one down, and what is fixed the moment you do.
2. [What a value may do to a path](<https://lmmx.github.io/wend/pr-preview/pr-180/concepts/parameters/index.md>): why a chunk's name can't climb out of its directory.
3. [From values to a path, and back](<https://lmmx.github.io/wend/pr-preview/pr-180/concepts/matching/index.md>): how a name is read, and what happens when it can be read two ways.
4. [Changing a path before it has values](<https://lmmx.github.io/wend/pr-preview/pr-180/concepts/operations/index.md>): taking the parent or suffix of something that isn't filled in yet.
5. [Paths that move together](<https://lmmx.github.io/wend/pr-preview/pr-180/concepts/relations/index.md>): keeping a report beside its data when the data moves.
6. [What must be true on the disk](<https://lmmx.github.io/wend/pr-preview/pr-180/concepts/effects/index.md>): saying what a step needs, and having it checked.
7. [What steps do to each other](<https://lmmx.github.io/wend/pr-preview/pr-180/concepts/interference/index.md>): finding overwrites and missing waits before anything runs.
8. [What wend promises](<https://lmmx.github.io/wend/pr-preview/pr-180/concepts/guarantees/index.md>): which of these answers you can lean on, and what each leans on.

The exact rules behind them all are in [SEMANTICS.md](<https://github.com/lmmx/wend/blob/master/docs/SEMANTICS.md>), the contract that wend's tests check it against.

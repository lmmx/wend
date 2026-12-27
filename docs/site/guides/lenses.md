---
description: "A site generator turns each Markdown file into a page. Describe that relation once, then use it both ways: which pages need rebuilding, and which pages have lost their source?"
---

# Know which outputs need rebuilding

A site generator turns every Markdown file under `src/` into a page at the same place under `site/`. Two questions come up every
time it runs. Which pages are out of date? And which are left over from a source file that has since been deleted?

The first needs the way from a source to its page. The second needs the way *back*. People usually write two functions, and
the day one is changed without the other, the second answer is wrong. A [`Lens`][wend.Lens] is made from a description of each side,
and goes in both directions.

This is for outputs that each come from *one* source, whose name says which. If an output is made from several files, or you need to know
whether their contents changed, use a [ledger](lineage.md). The two go together: a lens says what a page should be called, and a ledger records what
was in the files when it was made.

This guide needs Python 3.14 and wend, with no extras. Run the examples in order, in an empty directory. If
`Param` and `T` are new to you, the [quickstart](../getting-started/quickstart.md) introduces them.

## Describe both sides

```python
from wend import Lens, P, Param, SubPath, T

rel, stem = SubPath("rel"), Param("stem")
source = P("src") / rel / T(t"{stem}.md")
output = P("site") / rel / T(t"{stem}.html")

build = Lens(source, output)
```

The two share their gaps. `rel` is some number of directories, perhaps none, and `stem` is the name without its ending. To
go from a source to its page, the lens reads the values from one path and puts them in the other:

```pycon
>>> build
Lens('src/{rel...}/{stem}.md' -> 'site/{rel...}/{stem}.html')
>>> build("src/guide/install.md")
PosixPath('site/guide/install.html')
>>> build("src/index.md")
PosixPath('site/index.html')
>>> build.backward("site/guide/install.html")
PosixPath('src/guide/install.md')
```

[`backward`][wend.Lens.backward] does the same from the other side. A file that isn't a source is refused, with a
`ValueError`:

```pycon
>>> from wend import NoMatchError
>>> try:
...     build("src/notes/todo.txt")
... except NoMatchError as e:
...     print(e)
'src/notes/todo.txt' does not match 'src/{rel...}/{stem}.md'
```

## Find the pages that are out of date

Make three sources, and a text file that isn't one:

```python
from pathlib import Path

for name in ["index.md", "guide/install.md", "guide/usage.md", "notes/todo.txt"]:
    path = Path("src", name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"# {path.stem}\n")
```

Given a list of files, [`map`][wend.Lens.map] pairs each source with its page and skips the rest:

```pycon
>>> files = sorted(str(p) for p in Path("src").rglob("*") if p.is_file())
>>> for src, out in build.map(files):
...     print(src, "->", out)
src/guide/install.md -> site/guide/install.html
src/guide/usage.md -> site/guide/usage.html
src/index.md -> site/index.html
```

If you don't have a list, the source's own description can find them:

```pycon
>>> [m.path for m in source.glob()]
['src/guide/install.md', 'src/guide/usage.md', 'src/index.md']
```

A page is out of date if it isn't there, or is older than its source. Build two of the three, then edit one. (The example sets the
times by hand, so that it comes out the same however fast it runs.)

```python
import os

for src, out in build.map(["src/guide/install.md", "src/guide/usage.md"]):
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(f"<h1>{out.stem}</h1>\n")
    os.utime(src, (1_700_000_000, 1_700_000_000))
    os.utime(out, (1_700_000_060, 1_700_000_060))

os.utime("src/guide/usage.md", (1_700_000_120, 1_700_000_120))


def stale(src, out):
    return not out.exists() or out.stat().st_mtime < os.stat(src).st_mtime
```

```pycon
>>> [src for src, out in build.map(m.path for m in source.glob()) if stale(src, out)]
['src/guide/usage.md', 'src/index.md']
```

`index.md` was never built, and `usage.md` was changed after its page was made. The lens said which file goes with which. Deciding
what "out of date" means was up to you, and here it is a comparison of two times. That misses anything else a page depends on: edit the
template that all pages share, and this finds nothing to do. Compare with the template's time as well, or keep a [ledger](lineage.md),
which records every input you declare and compares contents.

## Find the pages with no source

Someone deleted `old.md`, and its page is still being served:

```python
Path("site/old.html").write_text("<h1>old</h1>\n")
```

Turn the lens around with [`inverse`][wend.Lens.inverse], and ask of each page whether its source is there:

```pycon
>>> pages = [m.path for m in output.glob()]
>>> pages
['site/guide/install.html', 'site/guide/usage.html', 'site/old.html']
>>> [out for out, src in build.inverse().map(pages) if not src.exists()]
['site/old.html']
```

## When two sources would make one page {#two-sources-for-one-target}

You decide to flatten the site: `src/api/read.md` should become `flat/api-read.html`. It works for that file, and then fails on
another:

```pycon
>>> section = Param("section")
>>> page = P("src") / section / T(t"{stem}.md")
>>> flat = P("flat") / T(t"{section}-{stem}.html")
>>> flatten = Lens(page, flat)
>>> flatten("src/api/read.md")
PosixPath('flat/api-read.html')
>>> flatten("src/api/io-read.md")
Traceback (most recent call last):
  ...
wend.errors.AmbiguousMatchError: 'flat/api-io-read.html' matches ambiguously: {'section': 'api', 'stem': 'io-read'}, {'section': 'api-io', 'stem': 'read'}. ...
```

Think about what else could make `flat/api-io-read.html`. The file `io-read.md` in `api/` could, and so could `read.md` in `api-io/`.
If both existed, one page would overwrite the other. The lens refuses whether or not the second one is there today, since the page's
name alone could never tell you where it came from.

This is what wend calls [a name with two readings](../concepts/matching.md#ambiguity-is-an-error). Saying which sections exist
leaves one:

```pycon
>>> from wend import Segment
>>> section = Segment("section", choices={"api", "guide"})
>>> page = P("src") / section / T(t"{stem}.md")
>>> flat = P("flat") / T(t"{section}-{stem}.html")
>>> flatten = Lens(page, flat)
>>> flatten("src/api/io-read.md")
PosixPath('flat/api-io-read.html')
>>> flatten.backward("flat/api-io-read.html")
PosixPath('src/api/io-read.md')
```

### When the page's name leaves something out

The lens can make that check because both sides have the same gaps, so it should be possible to go back. It calls such a pair
[`lossless`][wend.Lens.lossless]. If you drop the section from the page's name, there is no way back, and it doesn't check:

```pycon
>>> dropped = Lens(page, P("flat") / T(t"{stem}.html"))
>>> dropped.lossless
False
>>> dropped("src/api/read.md") == dropped("src/guide/read.md")
True
```

Two sources, one page, and no error. When `lossless` is `False`, look for repeats before you write anything:

```pycon
>>> from collections import Counter
>>> targets = Counter(
...     out for _, out in dropped.map(["src/api/read.md", "src/guide/read.md"])
... )
>>> [str(out) for out, times in targets.items() if times > 1]
['flat/read.html']
```

## When the page's path has something extra

The published site keeps a copy for each version. No source says which version it is, so you give that value when you use the
lens:

```pycon
>>> versioned = Lens(source, P("site") / Param("version") / rel / T(t"{stem}.html"))
>>> versioned("src/index.md", version="1.2")
PosixPath('site/1.2/index.html')
>>> versioned.backward("site/1.2/guide/install.html")
PosixPath('src/guide/install.md')
>>> versioned("src/index.md")
Traceback (most recent call last):
  ...
wend.errors.MissingBindingError: Missing bindings: ['version']
```

## Where this leads

- [Copying a dataset to another root](../tutorial/taxi-dataset.md#copy-the-dataset-to-another-root) uses a lens to
  move files between two directories.
- [Know what a file was made from](lineage.md) is for outputs with several inputs, or whose names don't say what they
  came from.
- API reference: [`Lens`][wend.Lens], [`Lens.map`][wend.Lens.map], [`NoMatchError`][wend.NoMatchError],
  [`AmbiguousMatchError`][wend.AmbiguousMatchError].

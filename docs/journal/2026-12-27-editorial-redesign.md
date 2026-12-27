# 2026-12-27: The documentation site, rebuilt and read back

The [editorial principles](2026-12-27-editorial-principles.md) were merged first (pull request 179).
This entry records what the audit against them found, how the site is now arranged, what three fresh
readers made of it, and what is still wrong with it. The site before the change is the one at
`586384e`.

Labels: **[Fact]**, checked against the file named or by running it; **[Interpretation]**, a reading
of the facts; **[Decision]**, what was chosen.

## 1. What the audit found

**The navigation was a list of parts.** [Fact] It read Concepts, Guides, Integrations, Reference,
Background, and under Concepts: Expressions, Parameters, Operations, Rendering and matching,
Relations, Effects. [Interpretation] Each is a name from the library, so the list means something
only to a person who has read the pages.

**The chapters began with code.** [Fact] The six concept pages after the index each opened with
an import and some declarations. No sentence before it said what situation the code belonged to.

**One page held three subjects.** [Fact] *Effects* covered conditions on one file, comparisons
between the steps of a pipeline, and comparisons between runs of one step. [Interpretation] The
first is about the disk at a moment. The others are about descriptions, for every value, with no disk at
all. That is the distinction a reader most needs, and one heading covered both sides of it.

**Nothing said what the answers rest on.** [Fact] The limits were stated, one by one, on the pages
where they arose. No page set a rendering guarantee beside a declaration and a check.

**Released features had no explanation.** [Fact] `infer`, `Tree`, unions and `Query` appeared in the
API reference, in passing on other pages, and in no guide of their own.

**A few statements had gone stale.** [Fact] The page on the essays described the evidence types and
the effects of a pipeline as they were before 0.6.

## 2. The arrangement now

[Decision] Each page has one reader and one question. The table is in
[the maintainers' page](../site/maintainers/documentation.md), where whoever edits a page will see it.

| part | question |
|---|---|
| Home | What goes wrong with paths in a regular layout, and do I have that problem? |
| Start here | What can I do with one description, in ten minutes? |
| Real jobs, worked through | What does it find in a job somebody really has, and what can't it find? |
| How it works | Why does it answer as it does, and what is each answer worth? |
| Guides | How do I do this one task, and what is still left to me? |
| API reference | What exactly does this name do? |
| Where it came from | How did it come to be like this? |

*How it works* is a sequence of nine. It goes from one description, to paths made from it, to the disk,
to other jobs, and ends by sorting every answer by what it rests on. Each chapter closes with the
question it leaves open. Matching now comes before changing a path, because reading a name back is
what shows a reader that the gaps are worth keeping.

New pages:

- [What steps do to each other](../site/concepts/interference.md), separated from *Effects*;
- [What wend promises](../site/concepts/guarantees.md): how paths are rendered, what was declared, a check at one
  moment, and what is an experiment;
- [Describe a directory you already have](../site/guides/existing-trees.md), for `infer`, `Tree`, unions
  and queries;
- [Reading a pipeline that doesn't use wend](../site/tutorial/wikidata-pq.md), which takes three files from
  the [wikidata-pq research](2026-12-24-run-constraints.md) and asks why each is safe. It uses only
  `relate_runs`, which is released. The run model in that entry is not, and the page says so.

The taxi tutorial had been rewritten the same day (pull request 178). Its account of the experiment and
its numbers are unchanged. The README opens with one small example and no longer with a list of features.

## 3. What the readers found

[Fact] Three agents, with no knowledge of the repository or of each other, were given the built site and
told to read nothing else. One read from the homepage through the chapters. One arrived mid-site eight
times, each time as a different person with a task. After the revisions, a third read ten pages, those
that had changed most among them. Each was asked what they understood, to quote what stopped them,
and to try to break the advice on 0.6.1. They are language models, and not the people the site is for.

They could all say what wend does, what a passed check means, and most of what can make a `'never'` wrong.
What they found falls into three groups.

**Advice that would have hurt someone.** This was the largest group, and most of it was in examples
that the old site had too, and that passed their tests.

| page | what was wrong | now |
|---|---|---|
| untrusted input | the archive example failed on a zip with directory entries, and wrote through a symlink | skips directories, and uses `check` with `Under` |
| untrusted input | a second upload of the same name replaced the first | opens with `"x"`, and recommends generated names |
| untrusted input | nothing said that Windows paths are outside the contract | in a list of what isn't protected |
| run a step safely | a step that overwrites passed when its body did nothing, because the old file was there | writes a `.part` file that must be absent, then swaps |
| run a step safely | the catch-up loop caught `FileExistsError`, which could be the job's own | catches `PathExistsError` |
| what a file was made from | `stale()` returning nothing read as "up to date" | says what it doesn't mean, with a function that finds what to rebuild |
| what a file was made from | a crash could leave a corrupt cached result for good | writes, then moves |
| outputs to rebuild | a lens whose output drops a gap maps two sources to one page without an error | shown, with a check for repeats |

The third reader broke some of the new advice as well. The lock covered too little, one `Under` was not
enough, and a ledger's record came before the swap. Those are fixed too.

**A claim in the wrong hands.** The first draft of the wikidata-pq page said that wend alone vouches for the
part files. It doesn't. The answer supposes that no two threads take one chunk, and that was
*given* to it, as `Differ("chunk")`. This is principle 9 broken on the page meant to illustrate it.
`Differ` with two names means that *at least one* differs, and a name left out may do either. Only
the API reference had said so.

**Missing steps.** Among them: why a graph with `shared=False` can have no order until the root is bound; that a
graph never compares a step with a second run of itself; that `order()` returns an order even when there
is a conflict; and where two code blocks got the files they relied on.

[Interpretation] The examples were tested, and the tests couldn't find any of this. A test shows that the
code prints what the page says. It doesn't show that the page's advice works for the
person who takes it. Asking a reader to *break* the advice found more than asking what was unclear.

## 4. What was checked

[Fact]

- Every example on the 24 tested pages runs on this source and on wend 0.6.1 from PyPI. The taxi
  project's own tests pass.
- The site builds with `--strict` and without docstring warnings. `check_site.py` found no broken link and no
  page outside the navigation.
- Every page was loaded in Chrome at 1280 and 390 pixels. None overflowed, no table was cut off, and no
  image or script failed. A sample was looked at by eye, one page of it in dark mode.
- Every page of the old site still has its address. Many of its section anchors are gone, because their headings
  are: a saved link to one opens the page at the top.
- No behaviour changed. The one edit under `src/` is the docstring of `PathExpr.rebase`, which gained two
  examples and its errors.

**A fault in the site generator.** [Fact] Zensical rewrites `src='data/…'` as though it were an HTML
attribute, even inside a printed result, so a page showed `src='../data/…'`. The example now prints
something else. The fault itself is still there, and the docs tests can't see it, since they read the
Markdown and not the built page.

## 5. What is still wrong

- **No person outside the project has read it.** The readers were models. Whether someone with a real directory and a
  free afternoon gets anywhere is not known.
- **The reference is generated from docstrings** written for people who know the terms. Only `rebase` was
  improved. Some entries still cite sections of `SEMANTICS.md` by number alone.
- **`rebase` and similar methods show `*args: Any`** as their signature. The page can't fix that.
- **The homepage and the taxi tutorial tell the same story** with the same table. That was kept,
  because each is read by people who never see the other, and it is a cost to those who read both.
- **The taxi tutorial is long.** Its second half shows finding, copying and validating files, which the
  question on its first page doesn't need.
- **There is no walkthrough of adopting wend in an existing codebase.** The wikidata-pq page describes such a
  code base from outside. Nobody has yet moved one over, so there is nothing true to write.
- **Windows is not covered,** by the contract or by the site.
- **Long lines of code scroll sideways** on a phone.

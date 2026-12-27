# 2026-12-27: Editorial principles for the documentation

wend's documentation is correct, tested and hard to learn from. This entry studies how
[lmmx/mibz2](https://github.com/lmmx/mibz2) learned to explain a harder subject, draws eleven
principles from it, and tries them on passages of wend's site. It was written before any page was
rewritten, so that the rewrite, and whatever is written after it, can be judged by something other
than itself.

Labels: **[Fact]**, checked against the file named; **[Interpretation]**, a reading of the facts;
**[Decision]**, a rule adopted here. mibz2 is quoted at `f10d99c7cb` unless a commit is given.

## 1. What was studied

mibz2 decompresses bzip2 files. Its central method, *first-return induction*, takes a permutation
of 900,000 rows and removes nine tenths of them without losing any of the text. That method has
been explained at least five times, for readers who know very different amounts:

| who is reading | where | what they are given |
|---|---|---|
| someone scrolling past | [`SOCIAL.md`](https://github.com/lmmx/mibz2/blob/master/research/explainer-film/SOCIAL.md), 18 posts | one claim a post, a clip, a link further in |
| someone with twenty minutes and no knowledge of bzip2 | the film, [`SCRIPT.md`](https://github.com/lmmx/mibz2/blob/master/research/explainer-film/SCRIPT.md), 17 chapters | one small text, worked by hand from end to end |
| a programmer who wants the reasoning | the [Open Returns](https://lmmx.github.io/mibz2/blog/2026-11-19-open-returns/) post | the toy, the mechanism, the measurement, when not to use it |
| someone changing the decoder | [`stages/pass-1.md`](https://github.com/lmmx/mibz2/blob/master/docs/site/stages/pass-1.md) and `stages/induction.md` | layouts, instructions, counts and prices |
| someone who doubts it | `src/open.rs`, `research/lean-bwt/` | the code and the proofs |

The study also read the project's own rules for writing, in
[`write-blog-post/SKILL.md`](https://github.com/lmmx/mibz2/blob/master/.claude/skills/write-blog-post/SKILL.md),
and the places where the writing had to be done again. Those are the most useful part. The film's
narration went through several complete drafts, and
[`NARRATION-REWRITE.md`](https://github.com/lmmx/mibz2/blob/master/research/explainer-film/NARRATION-REWRITE.md)
says why. A blog post's opening was replaced twice in one day. In each case the facts
hardly changed between a version that failed and the version that worked, so the difference between
them is the explanation.

## 2. One idea, told until it worked

The idea is that some rows of the table keep their own entry and the others do not. The first cut
of the film (`580c39c193`) gave it two lines at 2:11 and one more at 3:34:

> Long runs become ribbons. Rows of short runs are kept, and the text's own row.
>
> […] A ribbon is one entry, whatever its width.

Every word is true. A viewer cannot use it, because nothing says what a row is kept *in*, or what
would be lost by keeping them all. The project's own diagnosis was: "It gives events without
reasons. Rows are 'kept' at 2:11, but the reason, that a join costs the same however wide it is,
comes at 3:39."

A later draft (`e85751ba58`) moved a reason next to the event:

> This only saves work where the runs are long. So the long runs become ribbons, and the rows in
> short runs are kept as they are, together with row fourteen, where the text starts. Those are the
> rows in gold, and there are six of them.

Now there is a *because*. "Kept" still has no object. The draft after it
(`NARRATION-THIRD-CUT.md`) added a definition by decree: "We'll colour them gold, and call them the
kept rows." That is a name, and the viewer still
does not have the thing it names.

The cut that shipped spends a chapter on it, titled *Which rows do we keep?*, and begins from
something the viewer has already seen:

> Remember the list in memory? At the moment, there's an entry for every row. […] What would a
> shorter list look like? Let's try a shortcut, starting at row fourteen. Suppose we put the first
> nine characters together in one entry. That takes us all the way to row two. […] We could skip
> the eight lookups in between, because we've already got all their characters. A row that still
> has its own entry in the shorter list is called a kept row.

**[Interpretation]** Four things changed, and none is a matter of style.

- **The object came first.** The list was built in an earlier chapter, as the thing that makes
  decoding slow. "Kept" now means kept in *that list*.
- **The purpose came before the mechanism.** A shorter list is wanted, so the question "which
  entries can go?" exists before it is answered.
- **One case was worked.** Row 14 to row 2, nine characters, eight lookups saved. The viewer can
  count them.
- **The name came last**, as a short way to say what had just been seen.

Then it raises the objection a careful viewer has at that moment: "So why keep row two and skip
row five? They both start with a space." The answer brings in the cost of a join, exactly where the
cost is needed.

**[Fact]** None of this loosened the tie to the program. The entries skipped are the walk
`14 → 5 → 26 → 23 → 32 → 20 → 29 → 17 → 11 → 2` in `fixtures/mini.json`, made by tracing a real
bzip2 stream. "In our example, we keep every row where the bottom character stands alone or comes in
a pair" is the fixture's `limit: 2`. The shipped decoder's limit is `LIMIT: u32 = 16` in
`src/open.rs`, and the film says so when it turns to a real block. That rows of one run move
together is a theorem, `lf_const_run_translate` in `research/lean-bwt/LeanBwt/BWT.lean`.
`FIGURES.md` gives a source for every number on screen, and a test holds the pictures to it.

## 3. The same idea at other depths

The social post for that chapter says:

> To cut down on pointer chasing, we want a smaller lookup table
>
> Only 5% of runs in Wikidata are "thick" (17+ identical chars), but make up 87% of the rows. We
> compute shortcuts through the thick runs, and only keep table entries for rows in "thin" ones

It is far shorter and has the same order: what is wanted, the fact that makes it
possible, what is done. It uses *pointer chasing*, which the film never says, because its
readers are likely to know the term, and an earlier post in the thread explained it anyway. It ends with a link
to the stage page.

The stage page opens "With the run records of the Burrows–Wheeler last column $L$ in hand, the
decoder enters Open's inversion pipeline", followed by a table of cycle shares. For someone changing
that stage it is right, and for anyone else it is a wall. **[Interpretation]** It is good
*reference* and would be a bad *introduction*. mibz2 can afford it because three other accounts lead
there. wend's site has pages written like that one, and nothing that leads there.

**[Interpretation]** What stays constant across the levels is the claim and its evidence. What
changes is which things the reader already has. So a short version is not made by compressing the
long one: it is made by choosing one claim and giving it what it needs.

mibz2 learned that directly. A finished article was squeezed into about 1,800 characters that
preserved "the substantive findings, reasoning and conclusions"
([`compressed-exposition.md`](https://github.com/lmmx/mibz2/blob/master/docs/journal/2026-12-03-agent-management-science/first-attempt/compressed-exposition.md)).
The owner's reply, about one of its sentences: "I'm not really sure what that means […] Can't really
read that at face value." Everything had been kept except the parts that made it readable.

## 4. More background is not a better opening

The post on [Huffman decoding](https://lmmx.github.io/mibz2/blog/2026-11-05-huffman-bit-buffer/) is
about keeping a decoder's *bit buffer* in a register. Its opening was written three ways in a day.

1. `f9319482b4`: "A bzip2 block stores its contents as Huffman-coded symbols: short bit patterns for
   common symbols and longer ones for rare ones, packed end to end with nothing between them."
2. `122fd74dc6`, with more background: "bzip2 compresses a file in layers, and a decoder undoes them
   in reverse order. The outermost layer is Huffman coding."
3. `9eb9d69b70`, which stayed: "A decoder reads a compressed file one byte at a time, but the codes
   inside a bzip2 file aren't whole bytes. […] So a decoder keeps a bit buffer, a small holding area
   for bits it has read from the file but not yet decoded."

**[Interpretation]** The second version starts further back and is no easier, because it leads to
the file format and the post is about the buffer. The third opens on a mismatch, bytes against codes, whose
consequence *is* the post's subject. By the end of the paragraph the reader knows what the buffer is
and why there has to be one. An opening is a route to the subject, and extra history is a longer
route to somewhere else.

## 5. A table that answers a doubt

In [Using what the last stage already knew](https://lmmx.github.io/mibz2/blog/2026-12-26-using-what-the-last-stage-already-knew/),
two stages of the decoder are merged. Before its table, the post says:

> Moving the work is not the same as removing it, though, and it was fair to doubt whether the first
> stage would simply become slower by the same amount.

| Stage | Before (million cycles) | After |
| --- | ---: | ---: |
| Move-to-front | 69.0 | 96.2 |
| Pass 1 | 70.8 | 0.5 |
| Preparing the long runs | 31.7 | 20.7 |

> Pass 1 had cost 71 million cycles, and its useful work cost 27 million once it was done in the
> first stage. The rest had gone on writing the list, reading it, and deciding a second time what
> kind of run each record described.

**[Interpretation]** The doubt tells the reader which two cells to compare. Without it, the first
row is a puzzle: a stage got slower in a post about a speed-up. With it, 69 to 96 is the cost being
looked for and 71 to 0.5 is what it bought. The sentence after does not read the table aloud. It
says what the difference *was*. The post then says what the figures do not allow: "It would be wrong
to multiply the ratios".

The post's headings ask what a reader would ask on arriving at each: *Why write a list that is
read once?*, and later *What is still done twice?*

## 6. A picture, and where it stops

[Why 32 couriers beat one](https://github.com/lmmx/mibz2/blob/master/docs/site/concepts/couriers.md)
explains overlapping memory reads through a courier who learns each address only by opening the
envelope at the last one. It then names each part of the machine that the picture stands for, and
corrects it at the point where a reader would take it too far: "The CPU doesn't employ 32 workers,
and the lanes aren't threads".

[What is checked, and when](https://github.com/lmmx/mibz2/blob/master/docs/site/concepts/checks.md)
does the same for a promise. It does not say that output is verified. It says at which moment: "a
streaming caller has the whole stream verified only once a read reaches its end without an error:
until then, what it has read is provisional."

**[Interpretation]** Both state the limit as part of the idea. A list of caveats at the end of a
page asks the reader to go back and correct what they have already understood.

## 7. Where mibz2 is no guide

- **[Fact]** Its homepage and concepts index end in lists of links labelled by topic, and its blog
  is a flat list of more than eighty posts. Neither tells a reader what order things come in. wend's
  navigation has to be designed, and cannot be copied from there.
- **[Interpretation]** The film can hold a listener for two minutes on one row. A page is skimmed
  and returned to, so its headings must carry the argument alone.
- **[Interpretation]** mibz2 has one long story. wend has a small idea and many uses, so it needs
  several short stories that share an opening.

## 8. The principles

Each has a test that someone other than the author can apply.

**1. Begin where the reader could already be standing.** Open on a situation with people, files and
a task in it, then what goes wrong, then what is needed. Code is not an opening, unless the reader
knows what the program is for.
*Test:* cover everything after the first paragraph. Can a reader say who is doing what, to which
files, and what the difficulty is?

**2. Bring in a name when the reader needs one.** Show the thing, let the reader want to refer to
it, then name it. A definition does not repair a term that arrived early.
*Test:* list each term with the sentence that first uses it. Is there an example of it before that
sentence, on this page or one the page says it follows?

**3. Let each section answer what the last one left open.** A section that could be moved without
harm is an entry in a list.
*Test:* write the question between each pair of headings. If the only one is "what else is there?",
the order is a catalogue's.

**4. Make headings say something.** A title and its headings, read alone, should give the page's
argument. "Matching" is a drawer. "A path that can be read two ways is an error" is a claim.
In reference pages, where a reader arrives knowing the word, the word is the better heading.
*Test:* read the table of contents aloud to someone who has not read the page.

**5. Give the reason with the event.** If a rule is stated here and explained three sections later,
the reader spends three sections with an arbitrary rule.
*Test:* after each "must", "is rejected" or "is kept", look for the *because*, within a
sentence or two.

**6. Work one small case in full, then widen.** Small enough to check by hand, real enough to show
the difficulty. Large numbers come after it, and a toy is never evidence of size or speed.
*Test:* can the reader predict the next line of output before reading it?

**7. Set up evidence with the doubt it settles.** Before a table, figure, measurement or snippet:
what one cell or line stands for, and which comparison matters. After it: what follows, and what
does not.
*Test:* remove the table. Does the text still say what question it was there to answer?

**8. Explain, don't compress.** A sentence that packs five facts leaves the reader to rebuild the
links between them. The links are what the page is for. Length is spent on the step readers miss, and
saved by leaving out what the page doesn't need.
*Test:* could a reader who knew only this paragraph do one step themselves?

**9. Say who vouches for each claim, where the claim is made.** wend's statements rest on four
different things, and a reader who confuses them will be hurt by it:

| the claim rests on | for example | it fails when |
|---|---|---|
| how expressions are built | a value for a segment never adds a directory | wend has a bug |
| what the author declared | two steps never write one path | the declaration is wrong or incomplete: wend does not read the step's code |
| a check at run time | the input exists | something changes after the check |
| an experiment | a step that names its outputs as it finds them | it is in no release, and may change |

*Test:* for each "never", "safe" or "guarantees", ask who would be to blame if it turned out false.

**10. When a phrase is vague, look for the missing idea.** "The approach", "the work itself", "the
description" are often fine. They are a fault when the writer has not decided what they refer to.
Replacing the word does nothing. Decide what is being talked about, and the sentence usually needs a
different subject.
*Test:* ask "which?" of each. If the answer is not already on the page, the passage is unfinished.

**11. Give each page one job.** An introduction, a worked task and a reference are read
differently. Let reference be dense, and make sure something leads to it.
*Test:* name the reader, what they know on arrival, and what they can do on leaving. Two readers
means two pages.

And one about method: **revise by rebuilding.** Between `dab752c768` and `580c39c193`
the film's line went from "Every long run is such a ribbon. The rows of short runs are kept as they
are." to the one quoted in section 2, and it was no clearer. The version that worked had a different
order. If a passage fails tests 1 to 3, no
change to its sentences will fix it.

## 9. Trying them on wend

These are trials on passages of the site at `9b8194c`. They check that the principles
find something and point somewhere. The pages themselves come later and need not use these words.

### The first sentences of the homepage

> A wend expression records *how* a path is built — which parts are literal, which are parameters,
> how values are formatted — instead of collapsing it to a string. The same expression can be
> resolved, partially bound, transformed structurally, matched against concrete paths, used to
> discover files on disk, compiled for batch resolution, and inferred from an existing directory
> tree.

It fails test 1: there is no person, file or problem. It fails 8: seven operations in one sentence,
each a term from later in the site. "Collapsing" (10) hints at a loss and never says what is lost, or
who misses it.

What it is trying to say is that a program usually needs one layout several times. That can be shown:

> A program that saves a dataset in numbered chunks writes the layout down more than once. An
> f-string names chunk 7 when it is saved. A glob pattern finds the chunks later. A regular
> expression gets the 7 back out of the name. The three have to agree, and nothing checks that they
> do. With wend you write the layout once, and use it for all three.

"Render", "glob" and "match" now each have a job waiting for them.

### Relating two steps

From *Effects*, the heading "Across a pipeline":

> Because a step declares its paths as expressions, what several steps do to each other can be worked
> out before any of them runs, and before any value is bound. `relate` says how two families of paths
> relate: whether they name the same path, one inside the other, or neither, for every binding
> (`"always"`), for some (`"sometimes"`, with an example), for none (`"never"`), or `"unknown"`

"What several steps do to each other" is standing in for the idea (10): one may delete a file that
another has yet to read. "Families of paths" is needed and arrives without an example (2). Four
answers come before any question (3).

> Every night one step cleans the day's file, `raw/mon.csv`, into `clean/mon.csv`, and another
> deletes the raw file. The order matters: delete first, and there is nothing to clean. For Monday
> you can see it by reading the two paths. wend can see it for every day at once, because it
> compares `raw/{day}.csv` with `raw/{day}.csv` before `day` has a value.

After that, a *family* is "all the paths one expression can produce", and `"always"` and `"never"`
are the two easy answers. `"sometimes"` needs its own small case, two names that meet only for some
values, and `"unknown"` follows as what to do when wend cannot tell.

### How the concept pages open

**[Fact]** Expressions, Parameters, Operations, Rendering and matching, Relations and Effects all
begin with a block of code, then its output, and then a sentence that explains the output. In five of
the six, nothing says what the program is for. *Parameters* comes closest, since `../../etc/passwd` is
a situation in itself, but it does not say that the name came from a stranger.

**[Interpretation]** The pattern was chosen so that readers see something real at once. mibz2's
openings are concrete too, and what is concrete in them is the *difficulty*. Code shows a reader a
solution before they have the problem.

### The headings of *Effects*

Pure operations and effects · Conditions · Steps · Across a pipeline · Across runs of one step ·
Errors · Checks are point-in-time · Other filesystems.

Between the first seven the only question is "what else is there?" (3), and the page holds two
different subjects, whose claims rest on different rows of the table in principle 9. Conditions are
checked against the disk while a program runs. The comparison of steps reads only declarations and
never touches the disk. A reader who has just learned that a check is out of date as soon as it is
made has no way to see that `"never"` is another kind of statement. That is two pages (11).

### Which claims need a voucher

*Parameters* says of untrusted input: "no value joined below a literal base takes the rendered path
outside it". That rests on construction. The same page then says an operation on an empty sub-path
can change the base's own name, and *Untrusted input* that a symlink can lead elsewhere. All three
are true, and a reader meets them as an assurance followed by two retractions. By principle 9 the
claim is about *text*: the path wend writes stays under the base. What the disk does with the path is a separate question,
for a check at run time. Said in that order, nothing has to be taken back.

## 10. What this does not settle

- **[Interpretation]** The principles come from one project's explanations of one algorithm, and
  from its author's judgement of them. No one has measured what readers of either site learn.
- Whether they work is to be tested on wend by a reader who has not seen the site, following the
  paths a visitor would take, and recorded in a later entry, with what they did not understand.

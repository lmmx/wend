# 2026-12-24: Factoring inferred layouts into their vocabularies

This entry revisits inference on large, irregular data and project trees,
after [infer-kinds](2026-10-18-infer-kinds-59.md),
[infer-empty-dirs](2026-10-18-infer-empty-dirs-64.md) and
[schemas](2026-10-18-schemas-52.md). It adds `infer(..., factor=True)` and
`each=` on schema entries, and fixes three failures of the round trip through
`from_inferred`.

Labels: **[Fact]**, **[Measured]**, **[Interpretation]**, **[Decision]**.

---

## What was left to compress

**[Measured]** On a BIDS dataset (OpenNeuro ds000117, 2,076 paths), master
infers 41 layouts. Each one generalises well: subjects, runs and stimuli are
fields. But together they are the products of a few small vocabularies, written
out: `{json, nii.gz}`, `{meg, mri}`, and five recordings for every run.

**[Interpretation]** Field inference answers "what varies without limit here?".
The rest varies over a *finite* vocabulary: file formats, sessions, tasks,
assays. Making those free fields would lose what is known. `..._{part}` with a
free `part` accepts any name, and "every subject has a `T1w.json` and a
`T1w.nii.gz`" becomes "every subject has some files". So the texts are kept,
and only their repetition is removed.

## The procedure

**[Fact]** `wend._factor` takes the inferred layouts as patterns with labels
(kind and cardinality) and rewrites them as *families*: patterns with slots,
each over a finite vocabulary, standing for one pattern per combination.

1. **Merging is exact.** Families that become one pattern when one place is cut
   out of each are together a family with a slot there. Two products that differ
   in one factor are a product, so a combination is only ever claimed when it was
   there. This is the consensus step of Quine and McCluskey's logic minimisation,
   on slots of many values instead of bits.
2. **A place** is a slot, or a stretch of whole words within a segment: at one
   occurrence, or at all of them. The second gives tied slots:
   `ses-{ses}/sub-{sub:02d}_ses-{ses}_scans.tsv`.
3. **Description length decides.** A pattern costs a symbol per word, mark,
   field and slot, and one for being an entry. A vocabulary costs its words and
   one for being declared, once, however many families use it. The merge that
   removes the most symbols is taken until none removes any.
4. **Splitting** undoes a greedy step that memorised a product. Six names merged
   at once are a slot over six texts; if these are every `a + middle + b`, two
   slots replace it where that is shorter.

**[Decision]** Members of a family never share a path. That is proved from
the literal ends of the cut segment, else by `relate(shared=False).same ==
"never"`. `{stem}.gz` and `{stem}.tar.gz` both match `a.tar.gz`, which is two
readings by two layouts. One pattern over `{gz, tar.gz}` would raise
`AmbiguousMatchError` instead, so the two stay apart.

**[Decision]** Cardinality holds *for each* member (`Layout.each`). Read as a
property of the union, `1` for each of two formats would become `1..*`, and a
missing file would go unreported. Layouts of different cardinality never merge.

**[Decision]** Schema entries take the same `each=`, and an entry with it is
validated as the entries it stands for. An inferred family is then declared
like any other entry. It is useful by hand too: before, no single entry could
say "both files".

**[Decision]** `factor` is off by default. The plain layouts are what 0.5 returns,
code selects them by pattern, and `Layout.cardinality` of a family has to be
read with `each`. On all 36 listings below, `infer` without `factor` gives
the same output as on master (patterns, kinds, counts, cardinalities and field
statistics).

## Measurements

**[Fact]** The listings are real: public OpenNeuro, 1000 Genomes, PhysioNet,
Sentinel, GOES, HRRR and gnomAD buckets, Hugging Face repositories, and PyPI
and npm packages (`bench/layouts/fetch.py`). They are kept with their hashes. There are
three sets:
- `dev` (7 listings) was read while designing.
- `held_out` (18) was committed unmeasured, together with the procedure
  (`factor layouts that differ in small vocabularies`), and measured after that.
- `confirm` (11) was chosen after that measurement. Writing
  `examples/factor_layout.py` had shown splits that left shared text inside both
  vocabularies. The fix was committed first, then `confirm` was measured. The
  fix changed no total of `dev` or `held_out`.

**[Measured]** `bench/infer_layouts.py`, plain (as on master) → factored:

| set | layouts | symbols | source, characters | source, gzipped |
|---|---:|---:|---:|---:|
| dev | 196 → 86 | 2,608 → 1,427 | 21,815 → 14,130 | 4,538 → 4,599 |
| held_out | 454 → 212 | 7,440 → 3,418 | 62,254 → 34,764 | 10,932 → 10,889 |
| confirm | 676 → 327 | 10,857 → 6,267 | 95,145 → 57,114 | 13,175 → 13,039 |

Symbols are what the procedure minimises; the other columns it does not see.
Some listings:

| listing | paths | layouts | source, characters |
|---|---:|---:|---:|
| 1000 Genomes, `phase3/data` | 4,999 | 54 → 11 | 11,266 → 2,975 |
| BIDS MEG with FreeSurfer output (ds003104) | 345 | 110 → 28 | 14,335 → 5,494 |
| BIDS MNE sample (ds000248) | 1,231 | 225 → 52 | 37,860 → 13,296 |
| Sentinel-2 COGs, one tile | 5,000 | 14 → 5 | 3,167 → 1,512 |
| matplotlib sdist | 4,587 | 211 → 126 | 21,462 → 17,779 |
| Django wheel | 3,658 | 53 → 37 | 7,873 → 6,454 |
| `@mui/material` | 2,421 | 17 → 13 | 1,247 → 1,313 |
| allenai/c4 | 5,995 | 4 → 4 | 569 → 569 |

**[Interpretation]** The gzipped size does not move. gzip already finds the
repeated text, so factoring adds no information about the tree. What it changes
is that the repetition is stated, once, as named and typed parameters that can be
read, bound, queried and validated. Data layouts gain most. Code trees gain
less, since their leftover names are irregular. In small schemas the source can
get longer (`@mui/material`), as a declared vocabulary has its own line.

**[Measured]** The vocabularies are ones their projects use. On listings never
read before: `{ERR, SRR}` (archives), `{FIN, GBR}` (populations) and
`{bam, bam.bai, bam.bas}` for 1000 Genomes; `{lh, rh}` (hemispheres) in FreeSurfer.

**[Measured]** Losslessness, on all 36 listings (`--check`), with no exception:
- the families' members are the plain layouts: patterns up to field names,
  kinds, counts, cardinalities and field statistics;
- up to 600 observed and 600 altered paths each have as many readings;
- after files are deleted, renamed, added and replaced by directories, the plain
  declaration, the factored one and its `source()` report the same problems at the
  same places.

The same properties are Hypothesis tests on unions of products with holes
(`tests/factor_test.py`), which also ran 900 examples each on the final code.
Disabling the disjointness proof, the cardinality labels, `each` or `crowded`
each fails a test.

**[Measured]** Cost: factoring takes a few to 100 ms on the listings. On
`/opt/google-cloud-sdk` (37,791 paths) 813 layouts become 398, and inference
goes from 7.2 to 7.8 s.

**[Measured]** Validating a whole tree against the inferred class, in
milliseconds, best of three in each of two runs (run-to-run noise is up to a half):

| listing | master | plain | factored |
|---|---:|---:|---:|
| 1000 Genomes | 179, 228 | 152, 145 | 90, 82 |
| BIDS, many sessions | 134, 143 | 118, 181 | 94, 126 |
| BIDS MNE sample | 89, 83 | 61, 58 | 41, 44 |
| scikit-learn wheel | 37, 35 | 31, 42 | 29, 39 |

**[Interpretation]** Factored classes validate faster on the data trees, as
one pattern is matched in place of several. On the code tree the difference is
within the noise.

## Round trips that failed

**[Fact]** The Hypothesis comparison found these on master, without factoring.
Each has a test in `tests/schema_test.py`:
- **An empty directory beside full ones.** `p/a/*.md`, `p/b/*.md` and an empty
  `p/todo/` give a dir layout `p/{p}` of one path, declared exactly one.
  Validation counts every directory the pattern matches, and found three.
  Layouts now record this (`Layout.crowded`), and `from_inferred` declares them many.
  `Layout.many` keeps its meaning, which is about observed paths.
- **One name, two declarations.** `source()` kept one variable per parameter
  name. With `run/{run}/x.txt` and `logs/run_{run:d}.log`, `run` became an int
  in both, and the printed class rejected the tree.
- **Braces in names.** A literal directory `{a}` was printed as `'{{a}}/...'`
  in a plain string.

## Left open

- **What inference generalised is gone.** Factoring starts from the inferred
  layouts. Directories `ses-pre/` and `ses-post/` with like contents
  collapse into `{dir}` first, so the family is
  `{dir}/func/..._ses-{ses}_...`: `dir` and `ses` are not tied, and the
  cardinality is `0..*`. Numbered sessions do tie. Likewise three one-off
  `.bam` names in a directory are `{stem}.bam` before their vocabulary is seen.
  Looking for vocabularies before collapsing directories would address both, and
  would change the plain layouts.
- **Almost-products** stay several families. A product with one hole is not a
  product, and saying "all but one" needs an exception in the pattern language.
- **Greedy search.** The result is a local minimum of the description length.
  Finding the least one is a covering problem.
- **Slot names** come from the text around a slot (`ext`, a key such as `ses`,
  the parent directory) and are otherwise `part`. `Layout.rename` changes them.

---

## Current State

- `infer(..., factor=True)` returns layouts with `each` and `members`, and `Schema.expanded()` returns the plain layouts (`src/wend/infer.py`)
- `factor` partitions labelled patterns into families of proved-disjoint members by greedy description length, with splitting of product vocabularies (`src/wend/_factor.py`)
- `Entry` accepts `each=` through `File(...)` and `Dir(...)`, `Tree.validate` counts each member, and `Tree.source` writes `each=` (`src/wend/schema.py`, `src/wend/conditions.py`)
- `from_inferred` declares a dir layout many when some directory holds more than one directory that the layout matches (`src/wend/schema.py`)
- `bench/infer_layouts.py` compares plain and factored layouts on 36 stored listings in `bench/layouts`

## Missing

- No vocabulary detection before similar directories collapse into a field
- No pattern for a product with exceptions

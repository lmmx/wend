# 2026-12-24: Uses read together: the shared-binding word equations (#135, #136 continued)

#136 left 213 relations `"unknown"` under shared bindings after `thorough=True`, "mostly word
equations the counts cannot settle". This entry reproduces that remainder, sorts it by what
blocks a proof, and adds to the oracle a reading that decides a fragment of it exactly: a
name's uses read together, as one stream, instead of apart and tied only by their counts.

Labels: **[Fact]**, **[Measured]**, **[Proven]**, **[Definition]**.

## 1. The remainder, reproduced

**[Measured]** `bench/relate_thorough.py 1500` on master (87b69ec), Python 3.14.6,
Hypothesis 6.170.1 (as `uv.lock` pins), run unchanged: under shared bindings the rules
leave 1,173 relations `"unknown"` and `thorough` leaves 228 of them, against #136's 1,210
and 213. The bench is derandomized, yet it drew other pairs here: #136 does not record
its Python or Hypothesis version, and what a derandomized run draws depends on both. So
the 213 themselves are not recoverable. The 228 are this entry's set, recorded by wrapping
`relate` without changing the bench (`docs/journal/scripts/2026-12-24-word-equations.py
record`, as #135's `record_bench.py` did).

**[Measured]** A second set, drawn from the same strategies by a function of its own (the
script's `sample`), so with its own seed:
186 relations of 150 pairs that `thorough` left `"unknown"`. Its pairs are not the bench's
(Hypothesis derives a derandomized seed from the source of the function it runs), so the
two sets are two samples of one population. Every figure below is given for both.

What the oracle said of them, on master:

| | bench set | own sample |
|---|---|---|
| relations | 228 | 186 |
| `"undecided"` | 180 | 154 |
| `Unsupported`: a head or `SubPath` declared a type | 45 | 29 |
| out of budget | 3 | 1 |

## 2. What blocks a proof

**[Definition]** Reading apart, as #129 to #136 do, each use of a name has its own copy of
the name's text. A relation is a word equation over those texts with regular constraints
on each: `with_suffix(/{p}{q}, "")/a` inside `with_suffix(/{p}{q}, ".txt")` asks whether a
text `u` with its suffix dropped, then `/a`, can begin a text `u'` with `.txt` for its
suffix, where `u` and `u'` are one text, `pq`. Reading apart forgets the last clause and
keeps only that `|u| = |u'|` (the counts, #135).

**[Measured]** From the oracle's failures on both sets, read one by one while the reading of
§3 was built, and then by the instrument of §6 on what remains, the obstructions are:
1. **A head or `SubPath` declared a type** (`Param("h", type=int)` as a head): outside the
   languages altogether, 45 and 29.
2. **Aligned uses, apart only in when they emit.** Two uses of one name that render at the
   same place of the two words, but with characters an operation drops (#129) or a
   separator in between, read on unlabelled edges whose interleaving is free. Read
   together naively, the two sides' unlabelled edges can drift apart without bound.
3. **Uses that hold each other close.** Tying one name's uses aligns another's: in
   `{p}{q}` against `{p}{q}`, `q` is aligned only once `p` is. Pairs read one at a time
   each look unbounded.
4. **Two splits of one text.** `with_stem(B, x)` against `with_suffix(B, ".txt")`: each
   splits the name `B` renders by pathlib's rule, and the two splits are of one text, so
   they agree, which neither reading apart nor the counts know.
5. **Unbounded lag.** One name read at two depths: `/True/{f}/{s...}/x.txt` against
   `/True/{f}/True/{f}/{s...}`, a conjugacy `s·u = v·s`; a name used twice on one side and
   split on the other, `data/{p}{q}/{p}{q}` against `with_stem(data/{p}{q}/{s...}, "..")`;
   a name in both an operation's base and its argument, `with_stem({ab}/{p}, {p})`. Every
   walk on which the uses agree holds one use's text ahead of the other's by as much as
   the text is long.

(1) is a gap in the languages; (2) to (4) are what a reading of uses together must
handle to be small; (5) is what it cannot, in general, and what is left (§6).

## 3. The reading

**[Definition]** On a rendering, the uses of one name in one shape render one text (SEMANTICS
§15.3, 1), so they emit one *stream*: the value's text in that shape; for a path its
canonical `os.fspath`, whichever kind of use renders it, with a separator counted only once
text follows it, and an anchor as its own text. `_synchronized` builds the product of the
two sides' automata with, for each *pair* of such uses, the characters one has emitted
ahead of the other. A walk on which a pair disagrees is not followed. What is held is kept
exactly up to `CAP` = 4 characters, and past that as a class of characters (`_join`),
marked *loose* for good.

**[Proven]** *Widened, it holds every walk that agrees.* The state of a pair is `(lead, held,
tail)`, standing for the lags `held·t` for `t` in `tail*`. Each step `_advance` takes is
the image of the real lag's: the leader emitting `u` appends `u`, to `held` if under `CAP`,
else to the class; the other emitting `u` consumes the first held character if it meets
`u`, or, with `held` empty, one of the class (which may be the last of it), or, where the
class was empty, becomes the leader. So the lag of every walk on which the uses agree
stays among those the state stands for, and the walk ends with nothing held.

**[Proven]** *One interleaving keeps every walk.* The two sides' unlabelled edges commute:
their order changes when a use emits, not what. Between two edges that read a character
on both sides, the side whose use is behind (in the cross-side pair furthest apart) moves;
it may instead declare itself done, and then the other side moves until the next joint
edge. Whatever the policy chooses, each side's remaining unlabelled edges of a walk can be
taken in their order, so every walk of the product has an interleaving the reading
follows, which emits the same streams. Widened, that interleaving is followed to the end
(the previous fact holds for any interleaving). Obstruction (2) needs only that one
interleaving is read, not all of them; which side moves first is a matter of size alone,
and reversing it changed no answer on the sample (§7).

**[Proven]** *The end of a use.* `_may_emit` marks, for each use, the states from which an
edge it emits on can be reached. Where the use behind is past all of them and the other is
ahead by a held character, the two streams differ on every completion, and the state is
dropped (`_settled`). Where only a class is outstanding it may stand for nothing, and the
pair is made level instead. Neither drops a walk that agrees.

**[Proven]** *Every pair at once.* All pairs are read in one automaton first, then each alone,
then those whose automata were small together (`CLOSE`); each holds every walk that
agrees, so each empty one proves `"never"`, and so does each the counts rule out
(`_counted_never` on it: a walk that agrees is among those it accepts, and has every count
equal). Reading all at once is what keeps obstruction (3) small: in `{p}{q}` against
`{p}{q}`, tracking `p` makes `q` aligned.

**[Proven]** *Over characters, for precision.* A class held is a set a later character is
matched against, not the character the word read; two places can draw on one class apart.
The last pass reads both automata split into characters (`_concrete`): each character
some class names, and one that none does (`_alphabet`). The map sending each unnamed
character to that one, and each named one to itself, keeps every class's members (a class
is a set of named characters or all but one) and every equality of characters, so it sends
every walk that agrees to one over these characters, held as far apart. So the split
reading also holds the image of every walk that agrees, and its emptiness also proves
`"never"`; and on it a held character is the word's.

**[Proven]** *Split names.* Two operations that split the name one base renders, on one
side, or on both where all of the base's names are tied, split one text (SEMANTICS §15.3,
1). pathlib's split is a function of the text, and the transducers of `_with_suffix` and
`_with_stem` read it the same way: the suffix is the last dot onward where what precedes it
holds a character other than a dot, and the name is all stem otherwise. Each character
they read is marked with its part (`PART`), so the two splits read stems of one length,
suffixes of one length, and names of one length (a parent and `with_name` read the name
whole, and are compared on that alone). These are three more counts for #135's
certificate. Only bases split twice are marked (`_twice`), since a mark keeps apart edges
that would otherwise merge.

**[Proven]** *Witnesses.* A walk to a final state on which no pair was ever held as a class
agrees exactly on every pair read; the pairs join every use of a name to every other
(every pair, or each use to the next on its side and the i-th of each side to each other),
so every use of a name emits one stream on it. `_agreed` narrows each class to one
character shared by every place of one stream position (union-find), and the bindings are
rendered: only a rendering that shows the relation counts.

**[Definition]** *The fragment decided.* For a relation, the reading of all pairs widened at
`CAP` is *whole* when it is built within its limit. Where it is whole and accepts nothing,
the relation is `"never"`; where it is whole and accepts a walk read exactly, a witness is
on that walk. It leaves a relation undecided only where every accepting walk holds some
pair more than `CAP` characters apart (obstruction 5), or where it is not whole. That is
the fragment of *bounded lag*: the relations whose agreeing walks, if any, include one
with every pair within `CAP` characters, and the relations with none; on it the procedure
decides, up to its count of steps and the precision of a class (§5).

**[Fact]** *Typed heads.* A head or `SubPath` declared a type that can be subclassed renders,
through a value of a type of its own with `__fspath__`, any text a path may; one declared a
type that can be neither subclassed nor a path renders nothing (`bool`: no `bool` is a
`str` or `os.PathLike`), so every relation of it is vacuously `"never"`. A `str` or path
type that cannot be subclassed is still outside (`Unsupported`).

**[Definition]** *Budget.* The reading spends a count of steps of its own, `ASIDE` =
2,000,000 for each relation (`same`, `inside`, `contains`), shared by the cases decided
again for it (candidate texts substituted, defaults left unbound), and at most
`SYNC_STEPS` = 1,500,000 a call. Past either, the relation is left undecided and the rest
of the oracle goes on: the reading's exhaustion is never an answer, and never spends the
oracle's own budget. Each relation is read together before any is substituted, so one
relation's cases do not spend another's count.

## 4. Controls

**[Definition]** Two controls share nothing with the oracle:
- **The small domain** (`tests/small_domain_test.py`): every binding of a small domain,
  rendered by wend and compared as strings (`lexically`). Each name ranges over every text
  of up to two characters of the expressions' literal characters and `a` (the small-model
  alphabet of word equations: the constants' letters and one more), the literal segments,
  a few paths with separators, anchors and `..`, values of a declared type (`int`s, both
  `bool`s, an `int` of a type of its own), values whose path text and formatted text
  differ, and values equal to a choice. A `"never"` that a binding there relates is wrong;
  it finds nothing in a domain this small proves nothing.
- **The pool** of the existing property tests, as before.

**[Measured]** Tests (`tests/lang_oracle_test.py`, `tests/small_domain_test.py`):
- `test_shared_never_and_always_hold_on_a_small_domain`: every `"never"` and `"always"`
  against the small domain, over generated pairs and over pairs of ten repeated-name
  expressions under tails (`word_pairs`);
- `test_every_possible_word_relation_renders`: each witness of `word_pairs` rendered;
- `test_uses_read_together_decide_what_reading_them_apart_cannot`,
  `test_a_name_split_twice_splits_alike`, `test_a_typed_head_renders_its_type_or_nothing`:
  the cases of §2, each way;
- `test_reading_together_out_of_steps_is_never_an_answer`: under every allowance of
  `SYNC_STEPS` from 0 to 100,000 the answer is the whole one, or undecided;
- the small domain tested itself: it finds `p = "x"` for `a/{p}/{p}` against `a/x/x`, a
  value whose two texts differ where one is needed, and nothing where nothing renders.

**[Fact]** One agreement test changed. `relative_to(//a/{f}/{s...}, {p})/a/{f}/{p}` renders
nothing: `p` is a parent of `//a/...` and a segment at once. `relate` answers `contains`
`"always"` and the oracle, reading `p`'s uses together, `"never"`; both are true. The test's
vacuity check read uses apart and missed it. It now also accepts a side the oracle finds
never the same as itself, but only where neither the pool nor the small domain renders it,
so the oracle's proof is not taken alone.

## 5. Results

**[Measured]** Each set's relations decided again by the oracle, as `thorough` asks it
(`relate_shared` under the oracle's budget), on master and with this entry:

| | bench set | own sample |
|---|---|---|
| relations | 228 | 186 |
| → `"never"` | 100 | 68 |
| → `"possible"`, a witness rendered | 26 | 44 |
| → `"sometimes"`, a witness rendered | 15 | 3 |
| still `"undecided"` | 84 | 70 |
| still out of budget | 3 | 1 |
| **settled** | **141 (61.8%)** | **115 (61.8%)** |

By what settled them (each mechanism measured by removing it):
- typed heads: all 45 and 29 that were `Unsupported` (bench: 22 `"never"`, 8
  `"possible"`, 15 `"sometimes"`);
- the reading together: 96 of 180 and 86 of 154 that were `"undecided"`;
- of these, split counts alone: 13 on the sample (`"undecided"` without them);
- the pass over characters: 2 on the bench set, none on the sample.

**[Measured]** Against the reading with an unbounded second count (`ASIDE` = 10¹²), the
per-relation count loses 1 relation on the bench set and 2 on the sample: the count is not
what bounds the result. A first version with one count for all three relations lost a
`"never"` of the sample to the order in which relations spent it: the substituted cases of
`inside` drained it before `contains` ran, whose reading needed 61,593 steps. Reading every
relation before substituting any brings it back, and loses a `"possible"` that substituted
cases found while the count lasted; it is one of the 2.

**[Measured]** Steps of each call of the reading (`_together`) on the sample, the second count
unbounded, 664 calls: of the 537 that decided, 376 took at most 50,000 steps, 457 at most
250,000, 532 at most 1,000,000, all at most 1,500,000; witnesses cost most (median 243,664
at the top level). Calls that decide nothing run to the cap.

**[Measured]** Time on these hard pairs (four jobs on four cores, so high):

| | pairs | master | now | median a pair | 90th percentile | greatest | over 10 s |
|---|---|---|---|---|---|---|---|
| bench set | 172 | 49.1 s | 668.7 s | 0.86 s | 11.98 s | 30.48 s | 24 |
| own sample | 150 | 30.6 s | 551.3 s | 0.58 s | 11.34 s | 23.60 s | 21 |

Most of it is the reading of relations it does not decide, which runs to its cap.

**[Measured]** Two changes were tried and reverted:
- *Reading every pass over characters*: 30 relations of the first 94 bench pairs lost, 1
  gained; the split automata are larger and the cap is reached sooner. Over characters
  only as the last pass, nothing is lost.
- *Skipping the one-pair passes where all pairs were read whole*: 5 `"never"`s lost on the
  sample for 5% of its time. Fewer pairs are not a weaker reading here: each pair alone is
  read in the interleaving that holds it closest, which the joint reading's policy, led by
  the pair furthest apart, need not choose.

**[Measured]** `bench/relate_words.py 1500` on #119's three samples, both binding modes: each
relation the rules leave `"unknown"`, decided by the oracle with uses read apart (this
entry's reading and split counts removed, typed heads kept) and then together:

| | shared | independent |
|---|---|---|
| decided apart | 1,019 | 3,556 |
| undecided apart | 197 | 139 |
| → `"never"` together | 89 | 25 |
| → a witness together | 24 | 18 |
| → still undecided | 83 | 90 |
| → out of budget | 1 | 6 |
| decided apart, answered otherwise together | 0 | 0 |
| a `"never"` the small domain or the pool refutes | 0 | 0 |
| a witness that does not render | 0 | 0 |
| oracle seconds, apart → together | 253.5 → 2,122.1 | 460.9 → 3,687.4 |
| steps a pair, median, apart → together | 20,438 → 26,749 | 16,561 → 16,427 |
| steps a pair, 95th percentile | 483,545 → 4,271,939 | 388,766 → 3,684,809 |
| steps a pair, greatest | 4,283,768 → 10,434,403 | 3,979,993 → 9,904,173 |

Under shared bindings the reading settles 113 of the 197 (57%); under independent
bindings, where it reads only names used twice on one side, 43 of 139 (31%). The 7 out of
budget were undecided apart, and `relate` answers `"unknown"` for both; they run out of
the oracle's own count, since the reading's exhaustion is caught; what spends it more than
before (the split marks' larger automata, or substitution now run after the reading) was
not isolated. The median pair costs what it did;
the tail, relations the reading reads to its cap without deciding, costs eight to nine
times more.

**[Measured]** `bench/relate_thorough.py 1500`, shared bindings without builtin values (the
mode #136 reported), with this PR, here: of the 1,173 relations the rules leave
`"unknown"`, `thorough` settles 1,086 (92.6%): 296 `"never"`, 787 `"sometimes"`, 3
`"always"`. That leaves 87, against 228 before the PR on the same pairs. No answer fails to
refine the rules', and every example renders. `thorough` spends 2,205 s on the 4,500
pairs, about half a second a pair (#136 reported a twentieth, on its own machine). 232 pairs take over 2 s, 192 of
them `under_one_head`, and the oracle's budget runs out on 2. The other three modes ran
under the full suite's property tests, not this bench, so no table is given for them.

| sample | unknown | → never | → sometimes | → always | → unknown | seconds |
|---|---|---|---|---|---|---|
| pairs | 285 | 55 | 219 | 2 | 9 | 105.8 |
| renamed | 398 | 92 | 294 | 0 | 12 | 178.9 |
| under_one_head | 490 | 149 | 274 | 1 | 66 | 1,920.5 |

## 6. What is left

**[Measured]** Each relation still undecided, by what the reading of all pairs does with a
larger limit (200,000 states, 40,000,000 steps: the script's `classify`, the reading as
the oracle builds it, run past the oracle's limits), by the shape of the expressions, and whether the
small domain (its first 40,000 bindings) relates it:

| the reading of all pairs | bench set | own sample |
|---|---|---|
| holds every accepting walk more than `CAP` apart: unbounded lag | 34 | 34 |
| · a name used twice on one side | 16 | 21 |
| · a name in an operation's base and in its argument | 11 | 4 |
| · one base under two operations | 6 | 3 |
| · tied names across the sides only | 1 | 6 |
| too large to read whole | 36 | 26 |
| accepts nothing, but only past the oracle's limits | 10 | 6 |
| accepts a walk read exactly over classes, with no witness | 4 | 2 |
| out of budget | 3 | 3 |
| **total** | **87** | **71** |
| of which the small domain relates | 4 | 2 |

**[Fact]** The small domain relates 6 of the 158: the rest are, as far as it can see,
`"never"` without a proof. One of the 6: `with_stem(/{q}/{q}/{q}, x)` is
`with_suffix(/{q}/{q}/{q}, ".txt")` where `q` is `x.txt`, on a walk that holds all five of
`q`'s first characters until its third use emits them, past `CAP`.

What each kind of remainder needs:
- **Unbounded lag** is a word equation in earnest. Across sides with one name, `s·u = v·s`,
  it is conjugacy: by Lyndon and Schützenberger, solutions exist only where `u` and `v` are
  conjugate, `u = qp` and `v = pq`, and are `s ∈ (pq)*p`. `/True/{f}/{s...}/x.txt` against
  `/True/{f}/True/{f}/{s...}` is of that shape, with `v` the segments `True/{f}`. With a
  name twice on one side, the equations are quadratic (each name at most twice), which
  Nielsen's transformations decide; they are NP-hard in general. A name in an
  operation's base and its argument, `with_stem({ab}/{p}, {p})`, is one-variable
  (`p·w = v·p·w'` with `w`, `w'` pathlib's split of `p`'s text), for which Jeż's
  recompression decides in linear time. Each would replace the lag buffer by a symbolic
  remainder of one name's text; none is attempted here.
- **Too large, or past the limits**: 16 of the 158 the reading proves `"never"` with eight
  times the states (200,000). Each of the 62 too large even so holds a `SubPath` (58) or a
  name used twice on one side (54), whose uses multiply the pairs.
- **A walk exact over classes**: the pass over characters, added after this table was
  made, settles 1 of the 4 on the bench set.

## 7. Mutants

**[Measured]** Mutants of the reading, against the new tests and the shared pooled-binding
and witness tests of `tests/lang_oracle_test.py` (`-k` of the eight; the unmutated code
passes them), under seed 0:

| mutant | sound? | killed by |
|---|---|---|
| the side told to move cannot declare itself done | no: walks lost | `test_shared_never_and_always_hold_for_pooled_bindings` |
| with_suffix's dot read as stem | no | `test_uses_read_together_decide_what_reading_them_apart_cannot` |
| a path's trailing `/` counted in its stream | no | survived; killed once the test held `{x}/{x}` against `{x}/a` (below) |
| splits of one base compared across sides untied | no | `test_a_name_split_twice_splits_alike`, on the counts it builds |
| a state with only a class outstanding dropped where the use behind is done | yes | survived: equivalent |
| the branch where a class was all caught up dropped | yes | survived: equivalent |
| a witness taken without rendering it | — | survived |
| the use ahead moved first, not the one behind | yes | survived: power, not soundness |

**[Proven]** The two equivalent mutants are equivalent. A class is started only when the
leader runs `CAP` characters ahead, and the use behind consumes it by two branches, one
that keeps it and one that takes its last character. So every walk that agrees has a
reading in which the class is dropped exactly when the real lag falls back to the
characters held: a class can be read as one character or more, under which both the
level-making in `_settled` and the caught-up branch of `_advance` are redundant. They are
kept as the simpler argument (a class of zero or more), at the cost of a few states.

**[Fact]** The trailing-separator mutant was found surviving and then killed. A head and a
field of one name emit one stream only if a path's text has no trailing `/`. The
generated pairs reach the reading only where the first walk read apart is no witness,
and no generated pair had a head and a field of one name there. A search over 980 small
pairs found `{x}/{x}` against `{x}/a` (`"possible"`, `x = "a"`), answered `"never"` by the
mutant; it is now in the test and in the word pairs the property tests draw from.

**[Fact]** The untied-splits mutant is unsound under independent bindings, where the two
bases render two texts. 54 pairs of one base under two operations, related independently,
answer alike with and without it: two texts drawn independently can almost always be given
parts of equal length. Only the test of the counts themselves kills it.

**[Fact]** The witness mutant survives because no generated pair produced a walk read exactly
whose bindings do not render the relation: what `_agreed` builds from such a walk rendered
every time. The check stays, and `relate` renders every example again before using it.

**[Measured]** The reversed policy on the own sample: every answer as before; 464.5 s against
551.3 s, under different loads, so not a difference.

## 8. Files

- `src/wend/_languages.py`: §"uses read together" (`_synchronized`, `_advance`,
  `_settled`, `_may_emit`, `_read_together`, `_together`, `_witness`, `_agreed`,
  `_alphabet`, `_concrete`); split marks (`FST.parts`, `PART`, `Side.split`, `_twice`,
  `_split_dims`); typed heads (`_path_typed`); the second count (`_aside`, `ASIDE`).
- `tests/small_domain_test.py`: the exhaustive control.
- `bench/relate_words.py`: the reading's ablation on #119's samples, with both controls on
  every answer it changes.
- `docs/journal/scripts/2026-12-24-word-equations.py`: the two sets recorded, probed,
  compared and classified (§1, §5, §6).
- `docs/SEMANTICS.md` §15.3, 7 and 8.

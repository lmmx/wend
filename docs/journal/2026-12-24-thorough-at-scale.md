# 2026-12-24: `thorough` at the scale of a pipeline (#145)

#136 made the language oracle an option of `relate` and `EffectGraph`. Its cost notes
(§7) named the next step: a cache of each expression's language, across the pairs of a
graph. This entry tests that, finds it is not where most of the time goes, and records
what is.

Labels: **[Fact]**, **[Measured]**, **[Proven]**, **[Definition]**.

## 1. Where the time went

**[Measured]** `bench/effects_scale.py` builds pipelines of 13 steps a dataset, whose
datasets lay their files out three ways. At 208 steps (400 ports), before:
- the graph built 55,668 analyses, of 15,200 distinct pairs of expressions;
- it asked the oracle 1,939 times about 248 distinct pairs, of 103 expressions.

Each `.requires(...)` and `.ensures(...)` makes an expression of its own, and the graph
kept its analyses by the identity of the two expressions.

**[Measured]** Inside the oracle, on a 52-step graph, compiling the languages was 23% of
its time. Intersections were half. On the panel's slowest pairs a disagreeing name's
candidate texts (up to 64, twice over) each decided all three relations where one was
asked.

## 2. What changed

Each of these keeps the answers. The first four keep the witnesses too, for the reasons
given; §4 measures both.

1. **One analysis for each pair of families.** **[Definition]** Two expressions are of
   one family when their structure is equal (`_key`, a constant by type and repr) and so
   is each parameter's declaration: name, kind, type, choices and default, the last two
   by type and repr (`Param.__eq__`). The graph relates the first expression of each
   family. Conditions, tags and derivations are not read by a relation.
2. **An intersection stops at its first accepting pair** (`Meet`). **[Proven]** The
   intersection makes its states in the order a breadth-first search first sees them, by
   the same edges in the same order, and leaves them in that order too. So the search's
   word is known when the first accepting state is left, and the rest is built only if
   that word shows no binding.
3. **States that read alike are one** (`_merged`, in `compact`). States are merged by
   bisimulation: both final or both not, and the same labels *and effects*, in the same
   order, to merged states. **[Proven]** Merged states have the same walks, reading and
   recording the same things in the same order, so the language, who emits each
   character and the first shortest word of that automaton stay. An unordered
   bisimulation, which would not keep the word, merges hardly more: 111,589 states left
   against 111,654 of 189,284, over 600 pairs.
4. **Only what is asked is decided.** A candidate text is tried for the relation it was a
   candidate for. What follows a shared prefix is decided first, and the whole is asked
   only what that does not rule out. "Always" is asked only of a relation shown to hold.
   A language is seen to have more than one word from one edge of several characters.
5. **Languages are kept across the pairs of a graph** (`_compile`), by expression and
   side, where no text is held. The key is the expression, equal only where declared
   alike, and its pattern, which tells the constant `1` from `True`.
6. **The rules' search renders each side once.** Bound apart, it compared up to 50
   samples of `a` with 50 of `b`, and rendered both for every pair.

**[Definition]** *The budget.* A language taken from those kept costs the steps it took to
compile. So whether a pair runs out does not depend on which pairs came before, and an
`EffectGraph` answers as `relate` does.

## 3. What each is worth

**[Measured]** CPU seconds with one part taken out, on this machine. The graph has 104
steps, under shared bindings (least of three runs); the panel is 300 of §4's pairs, each
alone (least of two).

| | graph | the oracle in it | panel, shared | panel, independent |
|---|---|---|---|---|
| all of it | 1.27 | 0.49 | 1.51 | 1.65 |
| each port related (1) | 3.53 | 1.42 | | |
| languages not kept (5) | 1.53 | 0.73 | 1.53 | 1.81 |
| states not merged (3) | 1.35 | 0.53 | 2.70 | 3.35 |

- The cache #136 proposed takes a third off the oracle's time in a graph. Relating each
  pair of families once takes off two thirds, and helps the rules as much.
- Merging states halves the time of the panel's pairs, whose heads are often deferred.
  On a graph of mostly simple paths it is worth little.
- Within one pair, keeping languages saves little on most: of 17,295 languages compiled
  for 2,650 shared pairs, 5% were compiled already. On the slowest independent pairs,
  which try one side's texts against the other as it was, 60% were.

## 4. The same answers

**[Measured]** The 4,500 pairs of `bench/relate_oracle.py --shared`, drawn once and given
to the code before and after, asked in both modes (9,000 questions) within #136's budget:

| | shared | independent |
|---|---|---|
| seconds | 337 → 26 | 224 → 27 |
| steps | 350 M → 56 M | 210 M → 55 M |
| median pair | 5.0 → 1.8 ms | 3.5 → 1.7 ms |
| 99th percentile | 1,624 → 67 ms | 1,017 → 91 ms |
| slowest | 8.6 → 0.3 s | 9.3 → 0.3 s |
| budget run out | 10 → 0 | 2 → 0 |
| same three answers | 4,461 | 4,498 |
| more decided | 39 | 2 |
| answers contradicted or lost | 0 | 0 |

**[Measured]** On every pair with the same answers, every witness is the same: values,
texts and paths, 9,600 of them, each rendered.

**[Measured]** The 41 that differ are 12 that ran out of budget, and 29 where
`"undecided"` became `"never"`. The counts (`_counted_never`) decline an automaton past a
size, and merged ones are smaller. This is no new reasoning: the code before, with that
cap and the budget lifted, gives the new answer on all 41.

**[Measured]** `bench/relate_thorough.py 1500`, `relate` itself, one process a mode, all four
at once, on one machine before and after (Hypothesis draws other pairs here than it did for #136's
table, so its counts differ from that one):

| mode | rules, before → after | with `thorough` | budget run out | still `"unknown"` |
|---|---|---|---|---|
| shared | 23 → 14 s | 247 → 33 s | 2 → 0 | 228 → 226 |
| shared, builtin values | 24 → 15 s | 211 → 30 s | 1 → 0 | 563 → 561 |
| independent | 183 → 69 s | 539 → 106 s | 3 → 0 | 277 → 275 |
| independent, builtin values | 192 → 88 s | 595 → 122 s | 3 → 0 | 1,838 → 1,838 |

Every answer still refines the rules', every example renders, and every other count of the
bench is equal but one that follows from these (examples binding values of their own,
1,918 → 1,920). `bench/relate_oracle.py --shared 1500` finds no contradiction between
`relate` and the oracle.

## 5. Pipelines

**[Measured]** `bench/effects_scale.py`, one process at a time, on a 4-core machine. The
digest of every link, its answers and its example is equal before and after on every row.

| bindings | steps | rules, before | after | `thorough`, before | after | |
|---|---|---|---|---|---|---|
| shared | 13 | 0.04 s | 0.02 s | 0.32 s | 0.04 s | 7× |
| shared | 26 | 0.12 s | 0.07 s | 0.53 s | 0.12 s | 4× |
| shared | 52 | 0.48 s | 0.27 s | 1.90 s | 0.49 s | 4× |
| shared | 104 | 2.13 s | 0.80 s | 7.65 s | 1.34 s | 6× |
| shared | 208 | 8.92 s | 1.91 s | 33.53 s | 2.95 s | 11× |
| independent | 13 | 11.25 s | 1.10 s | 19.88 s | 1.29 s | 15× |
| independent | 26 | 44.63 s | 4.84 s | 77.18 s | 5.76 s | 13× |

At 416 steps, in CPU seconds and shared: 158.6 before, 8.2 after, and 421 MB before, 150
MB after; the same digest.

`bench/effects_corpus.py --thorough` (#122's eight pipelines) prints the same before and
after, line for line.

## 6. Hard pairs

**[Measured]** The same bench, the oracle alone, within its budget:

| pair | mode | before | after | steps, before | after | answers after |
|---|---|---|---|---|---|---|
| seven names | shared | 1.01 s | 0.30 s | 0.93 M | 0.34 M | undecided never never |
| seven names | independent | 1.17 s | 0.33 s | 0.89 M | 0.38 M | undecided never never |
| literals to factor | shared | 0.07 s | 0.03 s | 0.17 M | 0.09 M | possible never never |
| literals to factor | independent | 0.04 s | 0.02 s | 0.09 M | 0.05 M | possible never never |
| two subpaths, renamed | shared | 3.54 s | 0.31 s | 3.67 M | 0.65 M | possible never undecided |
| two subpaths, renamed | independent | 1.06 s | 0.15 s | 1.01 M | 0.20 M | possible possible possible |
| subpaths astride | shared | 0.22 s | 0.03 s | 0.38 M | 0.05 M | possible possible possible |
| subpaths astride | independent | 0.01 s | 0.00 s | 0.03 M | 0.01 M | possible possible possible |
| 2 operations stacked | shared | 3.28 s | 0.11 s | 2.76 M | 0.17 M | possible never never (before: possible undecided undecided) |
| 2 operations stacked | independent | 0.20 s | 0.03 s | 0.23 M | 0.05 M | possible possible possible |
| 4 operations stacked | shared | 12.02 s | 1.72 s | 5.00 M | 2.56 M | possible undecided undecided (before: budget exhausted) |
| 4 operations stacked | independent | 7.91 s | 0.77 s | 5.00 M | 1.14 M | possible possible possible (before: budget exhausted) |
| 8 operations stacked | shared | 2.45 s | 3.37 s | 5.00 M | 5.00 M | budget exhausted |
| 8 operations stacked | independent | 2.55 s | 2.99 s | 5.00 M | 5.00 M | budget exhausted |

Where an answer moved, it is as in §4: the counts now take the automaton, and the code
before says the same with its cap lifted (checked for two operations stacked). Eight
operations run out either way, and take a little longer to: a step that merges states
costs more time than one that follows an edge.

## 7. Mutants

**[Measured]** Eighteen, each against the tests named for it, seed 0, all killed: a kept
language that costs nothing, or forgets the uses or kinds of its keys; a key without the
side, without the pattern, or of the pattern alone; held languages kept; merging that
ignores finals or effects, or stops after a round; the last accepting state taken for
the first; the prefix's "never" inverted; a family without its declarations or without
its structure; the graph relating every port; a negative walk that need not end; and two
that at first survived, for want of a test (`b`'s samples compared with one of `a`'s only,
and a one-word language told apart too late, which only cost time).

## 8. What is left

- **Stacked operations.** Eight deferred operations, one on the other, still run out of
  budget: each multiplies the states its base has.
- **Independent bindings.** There the rules, not the oracle, take most of a graph's time,
  spread over the overlap analysis with no one part to blame.
- **Pairs.** A graph still asks about every two ports not told apart by a literal
  segment, so its time grows as their square.
- **Outside the fragment.** What follows a shared prefix could be decided where the
  prefix itself is outside the fragment (a typed root, say). It is not, so that the
  answers stay as they were.

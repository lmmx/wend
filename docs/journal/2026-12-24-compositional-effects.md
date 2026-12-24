# 2026-12-24: Summaries of nested and parameterised pipelines, before binding

`wend.effects.EffectGraph` relates a flat set of steps, under one set of bindings (§15.4),
and `obligations()` says what each requirement relies on (#120). People nest pipelines and
run them once per key: a dataset per split and shard, a sweep per run, a build per
profile. This entry gives such a pipeline a *summary*, computed from its parts' summaries
alone, before any path is bound. It says which requirements are met inside, which effects
may interfere, and which steps may be reordered.

It is a research prototype, `wend._experimental.compose`. `relate`, the oracle, the
declarations and `wend.effects` are used as they are; none was changed.

## 1. The model

**[Definition]** A pipeline is a term:

    block ::= Step                 one step
            | Seq(name=block, ..)  one after another; a failure stops it
            | Par(name=block, ..)  at once, in any interleaving
            | Each(index, block)   one instance per key of an `Index`, at once
            | Bound(block, {..})   the block with some parameters substituted

A step checks all it requires at one moment, and fails there or not at all; then acts
(reads, makes missing parents, makes or writes its paths, deletes); then confirms what it
ensures. Another block's events may fall between any two of these. An `Index` names
parameters and stands for a finite set of distinct keys, possibly empty.

**[Definition]** A summary holds:
- *uses*: every declared path and what is done to it. This is the footprint. A requirement
  met inside a block leaves its needs, never its footprint: a scratch file made, read and
  deleted inside a block still clashes with a sibling's.
- *needs*: for each required atom, one of `discharged` (holds whenever the step starts),
  `refuted` (never does), `entry` (holds if it held when the block started), `at risk`
  (some change may end it) and `local` (`Creatable` and `Writable`, which depend on
  whatever directory is above at the moment).
- *facts*: what holds once the block completes.
- *clashes*: pairs of ports that may run at once and interfere. Some are conditional: they
  vanish where a directory exists.

`Each` closes a summary over its index: a key `k` of index `I` becomes the name `k∈I`,
which nothing outside can capture, and a second instance has it primed.

**[Definition]** The assumptions, which `Summary.assumptions` lists:

| assumption | when | what it says |
|---|---|---|
| closed world, declared effects, lexical identity | always | as in `wend.effects.ASSUMPTIONS` |
| one user | always | every step's checks see the same permissions, and no step changes those of a path that exists |
| builtin values | default; `builtin_values=False` drops it | bound values are of builtin types, as for `relate` |
| distinct keys | an `Each` occurs | two keys of an index differ in some component, by `!=` and by `str` |
| `I` is not empty | `Index(..., nonempty=True)` | |
| `d` exists at the start | `given=[d]` | for every key, if `d` names one; a path some key does not render exists nowhere, so nothing is promised of a run with that key |
| open parents | `open_parents=True` | a directory a step makes as a missing parent is one every step may create in |

*One user* is not in `wend.effects.ASSUMPTIONS`, though discharging a `read` or a `list`
there rests on it too. *Open parents* is what §15.4 assumes of every parent a step does
not declare; here it is a choice, off by default.

**What is claimed**, for every binding the declarations allow and every interleaving:

1. a `discharged` need holds whenever its step starts, and a `refuted` one fails;
2. an `entry` need holds when its step starts if it held when the whole block did;
3. every fact holds once the block completes;
4. a block with no clash has one outcome and one final tree per start;
5. the orders `relax` and `fuse` allow complete on the same starts as the one written, with
   the same final trees;
6. 1 to 4 survive `Summary.bind`.

## 2. Four lemmas

### 2.1 Substitution (Lemma 1)

**[Proven]** `relate`'s `"always"` and `"never"` hold of every binding. A substitution σ
applied to both sides at once sends each binding β of the instance to the binding β∘σ of
the generic. If β∘σ is one the generic's declarations allow, both answers hold of the
instance too. So a proof made once is kept by every instance, and only `"sometimes"` and
`"unknown"` need be asked again.

**The side condition matters.** `bind` checks a concrete value against the declaration it
replaces. It does not check a symbolic one, which brings a declaration of its own:
- `{day}.csv` with `day ∈ {mon, tue}` is never `wed.csv`; renamed to a free `d`, it may be.
- `{root}/{rel}` with a `SubPath` `rel` is always inside `{root}`; with `P("..") / x` for
  `rel`, it renders `r/../z`.

`Summary.bind` refuses such a value with `WideningError`; `Bound`, analysed afresh, takes
it. **[Fact]** The second is an inconsistency of `bind` itself: `rel="../x"` raises
`InvalidBindingError`, and `rel=P("..") / "x"` does not. It is reported here, not changed.

### 2.2 Keys told apart (Lemma 2)

No relation of two expressions can say that two *different* keys give paths apart. `relate`
of `d/{k}` and `d/{k′}` is `"sometimes"`, rightly.

**[Definition]** A segment *tells* a key component `k` apart if equal renderings of it,
under two keys, imply equal values of `k`.

**[Proven]** Let two paths be built alike but for primed keys, and let every component of
the key be told apart by some segment, at a position both have, below parts that are alike.
Then for two different keys the paths are neither the same nor nested. *Proof.* If they were,
every segment at a position both have would be equal, so every component would be, so the
keys would be. ∎

**When does a segment tell?** It is a row of fields and literals. Read from the left, a
varying field's text ends where a character it cannot hold does, so two equal segments have
equal texts in that field, and the reading goes on to the next. The same from the right. The
one field the two readings leave between them is then equal too. A text tells its value if
it is injective in it: a plain field, or an integer in decimal, padded or not.

**What does not tell**, each shown by two keys that collide:

| path | keys | both render |
|---|---|---|
| `{model}_{data}.json` | `("m", "x_y")`, `("m_x", "y")` | `m_x_y.json` |
| `{k}-{n:02d}` | `("a", -10)`, `("a-", 10)` | `a--10` |
| `{day}.csv` with the suffix changed to `.pq` | `""`, `".csv"` | `.csv.pq` |
| `{k}/d`, `k` a path | `"a"`, `"a/d"` | `a/d`, inside which is `a/d/d` |

The second is the sharpest. `-` is a separator the text may hold and the integer may start
with. `{k}_{n:02d}`, read from the right, does tell.

### 2.3 What a change leaves (Lemma 3)

**[Proven]** Let a change `m` be made to a path, and an atom hold of a path `e`.
- If `m`'s path never touches `e`, the atom stays.
- If, wherever they touch, `m`'s path is strictly inside `e`, then `exists`, `dir`, `read`
  and `list` stay: nothing made or removed below a directory removes it or changes its
  permissions (one user). `absent` does not: making something below makes `e`. Nor does
  `file`, which holds of a missing path (§10).
- If `m` only deletes, `absent`, `file` and `dir` stay.

**[Proven]** A change that leaves a fact leaves everything the fact implies: that a
directory above exists, or that a path below an absent one is absent. *Proof.* What would
end an implied atom touches the implied path. For `exists` of a directory above `e`, the
change is at or above that directory, hence at or above `e`. For `absent` below `e`, it
makes something there, hence below `e`. Either way it ends the fact. ∎

The converse fails, and matters: deleting `d/a` ends `exists(d/a)` and leaves `exists(d)`.
A summary therefore remembers a fact a later part ended, with the changes since, and asks
of each what it implied. Without that, `Seq(Seq(a, b), c)` and `Seq(a, Seq(b, c))` gave
different answers.

**[Proven]** *Discharge.* In `Seq(L, R)`, a fact of `L` makes a need of `R` true at the
step if the atom outlasts every change `R` may make before the step. Beside a sibling, a
discharged or refuted need stands only if the sibling leaves both the fact it rests on and
the atom itself; otherwise it is at risk.

**[Fact]** *A fact over an empty index.* `Each(I, make d/{k})` completes, having made
nothing, when `I` is empty. Its fact holds for every key and does not give `exists(d)`,
unless `I` is said to be nonempty or the need ranges over the same index.

### 2.4 Clashes (Lemma 4)

**[Proven]** Two steps that may run at once commute, event by event, unless
- *path*: they touch, and one of the two ports changes its path. A port of unknown effect
  may.
- *watch*: one requires only that `d` exists, and the other makes something strictly inside
  `d`. The making may make `d`. Where `d` exists already, the two commute.
- *parent*: both may make a path below a directory `d` that may be missing. Whoever comes
  first makes `d`, with its own umask, and what the other then finds depends on who. Where
  `d` exists already, the two commute. Where either requires something strictly inside `d`,
  they commute too (#122).

*Proof.* What an event of a step does and sees depends on its own paths, on what is below
them, and on the nearest existing directory above. The first two are the path case. The
third changes only when a directory above is made or removed. Removing it touches the path;
making it as a missing parent is the watch or the parent case; making it as a declared path
touches. By induction on the number of adjacent events exchanged, a block with no clash has
one end. ∎

So a watch or parent clash is a need, `exists(d)`, and is discharged by the same machinery
as any other: by an earlier `mkdir`, or by `given`. `Summary.conditions` lists the least
directories that, existing at the start, leave no clash, or None if none would do.

### 2.5 Reorderings

**[Proven]** `relax(Seq)` puts each part in the first layer after every earlier part it may
clash with: the Foata normal form of the trace. Parts of one layer commute, so the layers
complete where the sequence does, with the same tree. A directory `given` is relied on only
if no part may remove it.

**[Proven]** `fuse(Each(I, a), Each(I, b))` lists the clashes of one key's `b` with
*another* key's `a`. With none, `Each(I, Seq(a, b))` completes where the two in turn do: the
barrier between them can go. The clash of `b` with its own key's `a` is kept by the `Seq`.

**[Fact]** Both are equal *on completing runs*. Where a part fails, a sequence stops and a
layer's other parts do not, so the trees left may differ.

## 3. What it says of realistic pipelines

`bench/compose_corpus.py` has fifteen nested, parameterised pipelines, several in pairs: as
first written, with the mistake such a pipeline is prone to, and as corrected.

**[Measured]** The mistakes, all found with nothing bound:

| pipeline | mistake | clash | corrected |
|---|---|---|---|
| dataset | scratch named by shard, not by split and shard | `fetch.o x fetch.o`, … | one end, if `tmp`, `shards`, `manifests` exist |
| sweep | the best run chosen while runs write | `runs/train.o x select.i`, … | one end, if `runs` exists |
| profiles | objects shared between debug and release | `debug/compile.o x release/compile.o`, … | one end, if the two build directories and `dist` exist |
| grid | results named `{model}_{data}.json` | `.o x .o` | `{model}/{data}.json`: one end, if every `results/{model}` exists |
| publish | one scratch area for all jobs | `open.o x close.o`, … | one end, if `tmp` and `out` exist |
| renames | the day any text, and its suffix changed | `.o x .o` | a number: one end, if `clean` exists |

The backfill, the thumbnails and the tenants (the whole sweep under each tenant's root) have
one end under conditions of the same kind.

**[Measured]** What is met inside, in the corrected dataset, of 15 needs:
- 5 are discharged: the split's directory and each scratch file are made and used within
  the block;
- 3 are asked of the world: that each split's directory, scratch file and manifest be absent;
- 3 are at risk, each for something no declaration says: whether `fetch` leaves its file
  readable, whether `layout` leaves its directory listable, and whether it leaves it empty
  (a step that makes a directory may fill it, §15.4);
- 4 are `Creatable`, known only at the moment.

**[Measured]** The eight pipelines of `bench/effects_corpus.py`, one instance per key at
once: all eight clash. Each was written to run once, and names some output without the key:
`stats.out`, `index.o`, `package.o`, `manifest.o`. That is the mistake the analysis is for.

**[Measured]** Reorderings, for six steps a day (ingest, clean, features, stats, purge,
report), where the five directories exist: a day runs in the layers `ingest`; `clean`;
`features, stats, purge`; `report`. No barrier between days is needed for any two successive
stages. A step that *lists* `clean/` does need one after `clean`.

**[Measured]** The sweep's summary takes 4 ms, binding it 0.7 ms, and making it again for one
tenant 5 ms, with the same answers. `thorough=True` changes no count on the 23 pipelines.

## 4. Against the flat graph

**[Measured]** A `Seq` of steps is what `EffectGraph.obligations()` answers about, and a
`Par` of two is what `independent` does. On generated pipelines, all the flat graph discharges
or refutes, the summary does too, or it knows the opposite of contradictory facts.

Two steps without a clash are independent in the flat graph, but for one case. Where the
structure does not say which directory two paths share (`d/{x}.t` with its suffix changed,
and `d/{x}/z`), the flat graph links them whatever they require. The summary takes a
directory at or below any they share, the parent of one of the two, for which §2.4's
argument holds as well. Of 12,996 pairs of steps the two differ on 35, all of this kind, and
none of the 35 raced in 12,681 starts. A random seed found it, as a failure of a test that
took the flat graph to be the more precise.

Two steps that clash are independent there for missing parents alone, in two ways:
- **[Fact]** Two makers below one missing directory, neither checking `Creatable`, have no
  link in the flat graph. §15.4 says so: parents are assumed made idempotently, and that is
  `open_parents=True` here.
- **[Fact]** A port of unknown effect may write (§15.4), and so may make a missing parent,
  but the flat graph asks about parents only of two suppliers. A `Par` of a step that checks
  it may create `d/a` and an unknown use of `d/b` clashes here and has no link there. The
  contract does not name the case. It is reported, not changed.

## 5. An independent evaluator

`wend._experimental.small_world` runs a term in worlds small enough to follow *every*
interleaving. It imports from `compose` the terms, and the type of a summary; from wend,
rendering and declared atoms. It relates no expressions, and reads a substitution as an
environment, not as `bind`. A world is a tree of missing paths, files with contents and
directories, each of which may be unreadable or closed to new entries. What a step writes
is a value of the step and of all it read, so that a race shows in the contents.

**A stingy umask.** #122 found that no disk oracle can see a parent conflict while the tests
run as root. Here a step may be *stingy*: the directories it makes are closed to others. That
makes who comes first visible.

**[Measured]** The evidence, on the final code:

| check | terms | starts | runs that complete | broken |
|---|---|---|---|---|
| pairs of 14 roles over 6 pairs of paths, as `Seq` and `Par` | 2,352 | 429,520 | 79,874 | 0 |
| triples, as `Seq`, `Par(Seq, c)`, `Seq(a, Par)`, over 3 triples of paths | 24,696 | 174,005 | 38,543 | 0 |
| `relax` of triples, `fuse` of pairs over two keys | 23,912, of which 5,806 reordered | 77,375 | 12,862 | 0 |
| the 23 pipelines | 23 | 547 | 99 | 0 |

(`bench/compose_small_scope.py`, with `--triples` and `--orders`, half a minute or less each;
`bench/compose_corpus.py --audit`. "Starts" counts a start with a choice of umasks. The
starts are all there are for pairs of paths of one branch, and a sample elsewhere.) The
property tests add nested terms with `Each` and `Bound`, 400 a claim and a seed. The final
code passes 24 seeds of each claim's property not run before. In the
corpus, three starts had more states than allowed and establish nothing. The counts are the
same under any hash seed.

**[Measured] How cautious it is.** The same sweep asks what is *not* claimed:

| answer | pairs | shown by some world |
|---|---|---|
| clash, path | 825 | 579 |
| clash, watch | 30 | 24 |
| clash, parent | 56 | 45 |
| need at risk | 1,534 | 874 |

Those no world shows are mostly steps that can never both start (one requires a file where the
other works inside it), which the analysis does not ask, and changes the evaluator does not
make (a declared write that adds a file inside its path). All 14 corpus pipelines with an
unconditional clash raced.

## 6. What the evaluator found

Each was a rule believed while it was written, and is now a test:
- a port of unknown effect was not taken to make parents;
- `given=[r/d/{k∈I}]` lost its index, and so established `r/d` though `I` may be empty;
- a fact ended by its own block's next step took what it implied with it, so that answers
  depended on how a `Seq` was bracketed;
- `conditions` offered directories for a clash whose need was already refuted.

Late in the work the random properties, on a seed not run before, found a fault in the
evaluator instead: given `r/d/{k∈J}` with `""` among the keys, it dropped the path that does
not render and started without `r`. The claim is of starts where every key's directory
exists, and there are none. It now asks nothing there, and the assumption says so (§1).

**[Measured] Mutants.** `experiments/mutation/mutants.py compose:` has 58, one or more to each
side condition of §2; each is rejected by a named, deterministic test. The first pass, against
the random properties and the tests then written, let 18 of 55 through. That is the more
useful number:
- most needed one pair of roles, a missing directory and a stingy umask together, which
  sampling seldom drew. The sweep of all pairs, 5 s in the suite, exists because of them;
- two were not holes but rules that did nothing: remembering a sibling's changes with an
  ended fact, and asking whether `given` outlasts a fusion. The first is the second part of
  Lemma 3; both were removed.

One mutant changes no claim that is known: treating a path that may be *the* watched one as
if it were inside it. It is kept out because nothing declared says a write leaves a path's
kind alone; the test that rejects it asks for the kind of clash, not for a race.

## 7. What is not established

- **One user, one machine, strings.** Aliases (#110), changes of permission and other
  programs are outside, as for the flat graph.
- **Runs that fail.** §2.5 is about completing runs only. What is left after a failure,
  and so whether a rerun is safe, is not asked.
- **The proofs are by hand**; the evaluator checks their conclusions in small worlds. Its
  model of a step is a reading of §10 and §15.4, not of any file system.
- **`d` as a condition is sufficient, not necessary**, and names a directory by its
  expression: for a key's directory, that every key's exists.
- **Precision left behind**:
  - two free texts in one segment are never told apart, even if the separator is one no key
    holds: nothing declares that. `choices` or a second level do;
  - `{k:x}` and other injective formats have no rule;
  - a `Seq` of two `Each`es over one index is compared as if every key met every other,
    except by `fuse`;
  - steps whose checks contradict each other are still said to clash.
- **`Each` is a barrier** at its end, and every instance may run at once. A pool of limited
  size only removes interleavings, so the answers stand; a window or an order between keys
  would allow more, and cannot be said.
- **Whether any of this belongs in the public API** is the owner's decision. The least that
  would help is `conditions` for a flat graph: which directories to make first.

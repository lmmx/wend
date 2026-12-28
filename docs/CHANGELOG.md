# Changelog

Each release's notes, newest first. A release's GitHub Release takes its notes from here,
followed by the pull requests it includes, which GitHub lists. Write the next release's
notes under "Unreleased": `just release` titles them with the new version in the release
commit. Changes in behaviour also go in [MIGRATING.md](MIGRATING.md).

## Unreleased

### Proposed

- `wend.history`, for steps that learn what to write from what they read. `Runs` says which
  parameters tell runs apart and which a run finds for itself. A run that leaves a file it did not
  name fails, so a rerun no longer counts what an earlier attempt left. A `History`, in memory or in
  a file, gives every file that a set of runs made, or says why it can't, and lets a later step delete
  only what was used. The rules are in SEMANTICS.md §16. Nothing else in wend uses it.

### Fixed

- `EffectGraph` puts a step that checks it may create a path (`Creatable`, `Writable`) in
  another stage than one that declares a path with no conditions below the same directory,
  where that directory may be missing. Such a path's effect is unknown, so the step may make
  the directory, which changes what the check finds.

### Added

- `Tree.lenses(new_root)` gives a `Lens` for each entry, from its paths under this root to the
  same layout under another. `entries=` picks some of them.
- `Tree.validate(inspect_stray=True)` looks inside a directory that no entry describes, and
  reports each file there that is named as an entry's files are. Without it, only the directory is
  reported, as before.
- A `Problem` that a file is missing, misfiled or of the wrong kind has the entry's expression as
  `expr` and the values its path gives as `bindings`, so a caller can say which month is missing
  without reading it back out of `path`.

### Changed

- Choices are listed in the order of their values where they are numbers, in error messages, in
  `repr` and in `Tree.source()`: `{1, 2, 10}`, where it was `{1, 10, 2}`.
- `EffectGraph` finds the directory two paths share in more cases, by the values their
  parameters may take, and so reports fewer `via="parent"` conflicts: `data/{table}/x`, for a
  `table` of declared `choices`, parts from `data/manifest.jsonl` at `data/`, and does not
  conflict with it where `data` is in `existing=` (`builtin_values=True`).
- `relate(..., thorough=True)` answers `"never"` where a name's uses leave a remainder: two
  uses of a `SubPath` are an even number of segments, so `b/{s...}/{s...}/x` and
  `b/{s...}/{s...}` are never one path, whatever each side's `s`.
- `EffectGraph` is built faster, with the same links. It compares only paths whose leading
  directories do not already part, and relates two paths once however many ports declare them.
  The graph of a 144-step taxi pipeline takes about 0.1 s where it took 2.8 s. A few links that were
  `"unknown"` are now `"sometimes"`, with an example. Where two paths meet for some values only, the
  example that `relate` gives may be another one.
- `relate_runs` proves more runs apart: a key written with different padding or letter case on
  each side (`{n:04d}` and `{n:d}`, `{n:x}` and `{n:04X}`), and a run's directory against
  whatever another run writes below its own (`{day}/{rest...}` and `{day}`). It also finds
  examples for keys that a format shortens or pads, as `{x:.1f}`.

## 0.6.1

### Fixed

- **`relate`, `relate_runs` and `EffectGraph` no longer answer `"never"` for paths that
  meet.** Three kinds of declaration accept values the analysis did not count, so two steps
  that write one path could be reported apart, and share a stage. 0.4.0 to 0.6.0 were
  affected.
  - `type=` an `enum.Flag` or `IntFlag`, with any options: `Perm.R | Perm.W` and `Perm(0)`
    are instances and not members. So was any `Enum` type whose `_missing_` makes
    instances, and `type=enum.Enum` itself. An `Enum` type with a `_missing_` of its own
    is now never taken to be only its members.
  - `choices` with a member of a `(str, Enum)` class, under `builtin_values=True` and in
    `relate_runs`: `"dark"` equals `Shade.DARK`, and renders `dark` in text where the member
    renders `Shade.DARK`.
  - `choices` with a number, under the same: a `complex` equal to it may hold a negative
    zero, as `(1-0j)` for `1`, and a `float` may equal a `Fraction`. A choice whose type has
    an `==` of its own (a tuple, a NumPy scalar) now proves nothing.
- **`relate` takes an `int` choice too large for a `float`.** It raised `OverflowError`.
- **`relate(..., thorough=True)` takes a parameter whose `type` is an `Enum`.** It raised
  `AttributeError` where the rules had not settled the answer.
- `relate(..., thorough=True)`, and `EffectGraph` and `relate_runs` with it, could answer
  `"never"` for paths that do meet, where a name operation or a second `parent` was applied to
  the parent of a path ending in a `SubPath`: with `e = P(root) / SubPath("s")`, `e` against
  `e.parent.with_name(n)`. The default analysis was not affected.
- `relate(..., thorough=True)` raised `InvalidBindingError` where a parameter's default was one
  its own field refuses. It now leaves the answer to the default analysis.

## 0.6.0

This release asks questions of a pipeline's *runs*: `Step.bind` turns one declared step into
a step for each run, and `relate_runs` says whether two different runs may write one path,
before either starts. It also makes more of what wend renders read back, and warns where a
value will not.

**Before upgrading:**
- A test suite that turns warnings into errors may fail on the new `WendWarning`. It marks
  bindings a later release will refuse, most often `1.0` where `1` was declared, as pandas
  gives for an integer column with missing values.
- `with_stem` and `with_name` now refuse bindings that name a path `..`, and evidence checked on
  another filesystem no longer opens as a local file.

[MIGRATING.md](https://github.com/lmmx/wend/blob/master/docs/MIGRATING.md#from-05-to-06) lists
every change in behaviour, and how to find the code it affects.

What `relate`, `relate_runs` and `EffectGraph` prove is about declared paths, compared as
text. They do not look at a disk, nor check that a step does what it declares.

### New

- **`Step.bind`** (#138). `step.bind(root="/data", day="mon")` fixes some of a step's
  parameters and gives another `Step`, with each path's conditions and tags kept. One
  declaration then gives a step for each run, for `EffectGraph` to relate.
- **`relate_runs`** (#150). `relate_runs(out, out, Same("root"), Differ("year", "month"))`
  says whether two different runs may write one path, without listing the runs.
  `"never"` is a proof for values of builtin types, and `"sometimes"` comes with two runs
  that meet. `relate` is unchanged: it ties the names two paths share, and
  `relate_runs` frees each name no constraint mentions
  ([SEMANTICS.md §15.7](https://github.com/lmmx/wend/blob/master/docs/SEMANTICS.md#157-two-different-runs)).
- **`WendWarning`: values that render unlike their declaration** (#95). `choices` accepts
  what equals a choice and `type` what is an instance, so `1.0` for `choices={1}` rendered
  `x/1.0` and `True` for `type=int` rendered `x/True`, which nothing reads back. Paths do
  not change, but such a binding now warns, on every route that renders or binds, and a
  later release will refuse it. A value that renders as its choice does (`Split.TRAIN`
  for `"train"`, `True` in `{n:d}`) is fine. Listing equal choices of different types,
  such as `[1, True]`, warns too. [MIGRATING.md](https://github.com/lmmx/wend/blob/master/docs/MIGRATING.md#finding-and-fixing-wendwarnings)
  says how to find and fix
  them.
- **`relate(..., thorough=True)`** (#136). Where wend's rules leave a relation
  `"unknown"`, or only `"sometimes"`, it is decided on automata of what each side can
  render (the language oracle of #129 to #135, now `wend._languages`). Its `"never"`
  is a proof; its `"sometimes"` and `"always"` come with a binding wend renders. The work
  is bounded by a count of steps, not a time, so answers stay a function of the
  expressions, but a pair can take seconds. `EffectGraph(..., thorough=True)` relates its
  ports so, and is slow on a large graph. On #119's samples, under
  shared bindings, it settles 997 of the 1,210 relations left `"unknown"`: 244 `"never"`,
  751 `"sometimes"` and 2 `"always"`.
- **`builtin_values=True` relates a field in either role** (#125). A parameter alone in
  a segment (`P(root) / split`, or `T(t"{split}")`) and the same parameter plainly in
  text (`T(t"{split}.json")`) render one text for a value of a builtin type. With
  `builtin_values=True`, `relate` and `EffectGraph` now cancel them, so a shard
  directory and its manifest never meet. `Relation.assumptions` names
  `builtin_values` wherever such an answer may rest on it. Without the option nothing
  changes: a `str` subclass may render the two apart.
- **Names changed below a `SubPath` are written out** (#127). A name changed by
  `with_name`, `with_suffix` or `with_stem` while its base ends in a `SubPath` had no
  view, and `relate` left most such answers `"unknown"`. It is now written out as the
  change of the `SubPath`'s last segment, or of what precedes the `SubPath`. A path that
  begins with the same base is split alike, so `({root}/raw/{rel...}).with_suffix(".csv")`
  is never `{root}/out/x`, and `(data/{sc...}).with_suffix(".b")` is never strictly
  inside or above `data/{sc...}`. On #119's samples, 288 more `"unknown"` answers are now
  `"never"`.
- **Stems of `.` and `..` have a view** (#128). `with_stem(".")` and
  `with_stem("..")` of a name whose suffix is unknown are now related as the stem, a dot
  and the suffix's text, so `({root}/{x}).with_stem("..")` is never `{root}/a`. On
  #119's samples, 552 more `"unknown"` answers became `"never"`.
- **Depths decide through `SubPath`s and deferred operations** (#131). A path's
  depth is its count of segments plus what its `SubPath`s, head parameters and deferred
  heads render. Changed names keep their base's depth, parents have one fewer, paths made
  relative drop the other's and joins add theirs. Under shared bindings a part both
  sides share cancels, and every part renders no segments or more, so depths bound the
  relations: `({root}/{n:d}.{p}/{s...}).with_suffix("")` is never
  `{root}/{n:d}.{p}/{n:d}.{p}/{s...}`. On #119's samples, 282 more `"unknown"` answers
  are now `"never"`.

### Fixed

- **No binding of a segment or a sub-path names a path `..` through `with_stem` or
  `with_name`.** `(P("a") / p).with_stem(s) / "etc"` rendered `a/../etc` from `p="a."`
  and `s="."`, or from `s=".."`, which leads outside `a`; so did
  `(P("a") / SubPath("d")).with_name(s) / "etc"` from `s=".."`. Both
  are now refused, in `render`, `bind`, compiled functions and Polars. `with_stem("..")`
  of a literal name without a suffix is refused as well; `with_name("..")`, written
  literally, is kept. 0.5.0 was affected.
- **Evidence at entry no longer says that a path is a file because its step will make
  one.** `e.checked()` was typed `Checked[..., IsFile]` where `File` was only *ensured*, so
  both Pyright and ty accepted it where evidence of a file was asked, though a directory
  passes that check. The kind of `checked()` and `confirmed()` is now that of their own
  phase. 0.3.0 to 0.5.0 were affected, in the types only.
- **Evidence made by hand claims nothing to a type checker.** `Checked(path)` took whatever
  type was expected of it. It is now `Checked[Never, Unspecified]`.
- **Evidence of a path on another filesystem is not taken for a local path.** It records
  the filesystem it was checked on (`.fs`), and `os.fspath` of it, and so `open`, raises
  TypeError where it is not the local disk. `open(e.checked(fs=store))` opened the local
  file of that name.
- **`joinpath` below a declared `File` is an error to a type checker**, as `/` is.
- **Values of an `Enum` or `Path` type read back** (#95). `Param("c", type=Colour)` and an
  `IntEnum` type rendered paths that `match` and `glob` never found, as did a head declared
  `type=Path`. An `Enum` type's members are now read as choices are, and a head or `SubPath`
  as its declared type. A type beside the `Enum` keeps its readings: `type=str | One` still
  reads `1` as the str alone. No reading there was before changes, but a spec that renders
  two members alike (`{split:.1}` for `train` and `t`) is now ambiguous where `t` alone was
  read.
- **A `Decimal` or `float` choice under a spec for numbers reads back** (#95).
  `choices=[Decimal("1.5")]` in `{c:+}` rendered `+1.5` and did not match it: the
  matcher looked for the characters of an integer alone.
- **An ambiguity between two choices says so** (#95). Where `choices=["1", 1]` make a path
  ambiguous, `AmbiguousMatchError` advised constraining the parameter with `choices=`. It
  now names the choices that render alike.
- **Rendering always returns a plain `str`.** A path made of one parameter alone returned
  the bound value itself where that was a `str` subclass: with `class SM(str, Enum)`,
  `P(root).render(root=SM.A)` equalled its text but printed as `SM.A`. `render`, compiled
  renderers and `resolve(cls=str)` now return the text, as every longer path did.
- **`bind` checks a parameter inside a format spec** (#138). With
  `Param("wid", type=int)`, binding `wid="3"` in `T(t"{n:0{wid}d}")` was accepted by
  `bind` and refused by `render`. Both now raise `InvalidBindingError`.
- **`relate` gives the same answers whatever `PYTHONHASHSEED` is** (#126). Whether a
  bounded search found an example, and so `"sometimes"` or `"unknown"`, could depend on
  string hashing. A parameter's `choices` were tried in set order, and the names `relate`
  makes up for its own reasoning came from `hash()`. Choices are now tried in a fixed
  order, and those names are numbered. They also never take the name of a parameter of
  either expression, which `hash()` made unlikely but did not rule out.
- **`relate` no longer takes minutes over many finite choices** (#125). With
  `builtin_values=True`, each `SubPath` or parameter with `choices` multiplies the
  shapes the overlap analysis pairs, and keeping its candidate paths took quadratic
  time. An expression with five `SubPath`s of three choices took longer than two
  minutes; it now takes a third of a second, and no answer changes.
- **The documentation says where an operation can leave a literal base.** It said that no
  binding of a segment or a sub-path leads outside one, whatever the operations. An
  empty `SubPath` leaves only the base, so `(P("/srv/static") / SubPath("d"))`'s `parent`
  is then `/srv`, and `with_name("x")` gives `/srv/x`, as in pathlib. SEMANTICS §8 now
  says so. Declare `Under` on such a path. Behaviour is unchanged.

### Research, in the repository but not the wheel

`wend._experimental` ships in the sdist and not the wheel, and none of it is a supported API.
The [research index](https://github.com/lmmx/wend/blob/master/docs/journal/2026-10-22-research-index.md)
and the journals hold the detail.

- **An exact oracle for `relate`** (#129, #130, #132, #135), built from wend's interpreter and
  pathlib's rules and nothing of `relate`'s own. On #119's samples it contradicts no answer of
  `relate`. `thorough=True` is built on it.
- **Runs of one step** (#140, #146): `Runs` runs a step whose outputs the data decides. Only
  `relate_runs`, `Same` and `Differ` came out of it as public API.
- **Publication by exchange is fooled by a reused inode number** (#133), and
  `publish.identity()` tells the two objects apart.

## 0.5.0

### New

- **What paths given as existing, reads and listings establish** (#121).
  `EffectGraph.obligations()` takes a path given as `existing` as a fact from the start
  that no step forgets: it exists, and so does every directory above it. A passed
  `Readable` check says its path exists, and a passed `Listable` check that it exists as
  a directory, so later requirements of either are discharged, and a requirement that
  the path be absent is refuted.
- **Fewer unknowns on realistic pipelines** (#122). Over eight realistic pipelines
  (`bench/effects_corpus.py`), the links `EffectGraph` could neither prove nor rule out
  fall from 19 to 6:
  - `relate` cancels equal pieces at either end of two segments, so `{day}.csv` and
    `{day}.csv.gz`, or `run{s}/x` and `run{s}.log`, never meet;
  - a suffix or stem changed from one base is written out by how pathlib splits the
    base's name, so `{day}.parquet` and `with_stem("summary")` of `{day}.csv` never
    meet;
  - `EffectGraph` drops a parent conflict where either step requires a path inside the
    shared directory to exist: while it is missing, that step fails and makes nothing.
- **Deferred operations keep what pathlib guarantees of them** (#123). A deferred
  `parent` keeps its base's anchor, a deferred `relative_to` is relative, and a deferred
  join keeps the anchors its sides allow, so `relate` rules out more paths by anchor
  alone. A parent deferred because its base ends in a `SubPath` is written out by what
  the `SubPath` renders: `parent({root}/raw/{rel...})` is `{root}/raw/{rest...}` or
  `{root}`, so it never meets `{root}/out/x`. Below one deferred head, a third of the
  answers `relate` left `"unknown"` on #119's sample are now `"never"`.
### Fixed

- **A name defaulted differently on each side is no longer tied inside a changed name**
  (#124). `relate` could answer `"always"` or `"never"` wrongly for two expressions in
  which one name has a different default on each side, and the name sits inside a name
  changed by `with_suffix`, `with_stem` or `with_name`, or inside a parent of a
  `SubPath`. Left unbound, each side renders its own default, but the analysis tied the
  two texts. `(data/{x}).with_suffix(".q")/y`, with `x` defaulting to `a` on one side
  and `b` on the other, was "always" the same, though unbound it renders `data/a.q/y`
  and `data/b.q/y`. `EffectGraph.obligations()` could then discharge a requirement by
  a fact about the other path. 0.4.0 was affected through changed names. Pairs whose
  names have the same defaults on both sides, and every `relate(e, e)`, were not.

## 0.4.0

### New

- **Relations between families** (#118). `wend.relate(a, b)` says, before any binding,
  whether two expressions, unions or strings name the same path, one inside the other, or
  neither. Each of its three answers, `same`, `inside` and `contains`, is `"always"`,
  `"sometimes"` (with an example of the bindings and the paths), `"never"` or
  `"unknown"`. A parameter name means one value on both sides unless `shared=False`.
  `Relation.kind` sums it up in one word: `"same"`, `"inside"`, `"contains"`,
  `"disjoint"`, `"overlapping"` or `"unknown"`.
  [SEMANTICS.md §15](https://github.com/lmmx/wend/blob/master/docs/SEMANTICS.md) says how
  each answer is proved, and that identity is lexical: a symlink, `..` resolved on disk
  or case folding are not seen.
- **Effects across a pipeline** (#118). `wend.effects.EffectGraph(steps)` relates what a
  set of `Step`s declare they read, list, write and delete, with every link as sure as its
  relation:
  - dependencies, hazards (a step that reads or lists a path another deletes) and
    conflicts (two steps that write, or delete, or write and delete one path, or a path
    declared with no verbs and another). A declared path covers what lies below it, so
    a step that writes `{root}/raw` and one that reads `{root}/raw/{day}.csv` are linked;
  - `order()`, `stages()` (the groups that may run at once), `independent(x, y)`,
    `cycles()`, `dependencies(certain=True)` (the links that hold on every run) and
    `explain()`, one sentence per link with an example.

  Every query counts every link, whatever its certainty, so a possible interference is
  never taken for independence; `cycles(certain=True)` lists the cycles no binding
  avoids. Parents a creation may make are part of its effect: a port requiring a
  directory to exist follows the steps that may make it, and a `Creatable` or `Writable`
  check is kept apart from a creation below a directory that may be missing.
  `existing=[...]` names the directories that exist before the run. The guarantees hold
  for the effects the steps declare, with paths compared as rendered strings, not as
  files.

  Under one shared `{root}`, a six-step pipeline that the experimental graph could not
  order (four "maybe" edges and a false cycle) gets five certain dependencies, an order and
  stages, in about 0.2 ms where the experimental graph took 27 to 40 ms.

- **`relate` proves more** (#119). Paths with different anchors (relative, `/`, `//`) are
  never related; paths of segments alone nest only by depth; and a name changed by
  `with_suffix`, `with_stem` or `with_name` while its value is unknown is related as its
  base's parent and one segment of which the operation fixes the suffix, the stem or
  the name. Over the property tests' pairs, `"unknown"` answers fall from 15% to 8%,
  and from 26% to 11% for changed names, with no answer lost. `EffectGraph` gains as
  much: outputs named after one input by different suffixes are independent.

- **What a requirement relies on** (#120). `EffectGraph.obligations(schedule=None)` says,
  for each condition a step requires, what settles it when the steps run in order or by
  stages: `"discharged"` by an earlier check or promise of the same path (however it is
  spelt) that no step in between may change, so it holds whenever the earlier steps
  completed; `"refuted"`, so the step fails; `"at risk"`, naming the step that may have
  broken it; or `"external"`, for the world to provide. Creating and writing are never
  discharged. The answers rest on `wend.effects.ASSUMPTIONS`: nothing outside the steps
  changes their paths, each step does what it declares, and no two spellings name one
  file. It carries the experimental families analysis into the library, and a disk
  oracle checks it as that analysis was checked.
- **A deferred head is itself** (#120). Two paths below one `parent`, `relative_to` or
  changed name that is not known until binding now cancel it as a shared prefix, so
  `relate(e, e)` is `"same"` for every expression, and what follows the head decides.
  Over pairs below one such head, `"unknown"` answers fall from 64% to 33%, with no
  answer lost.

### Fixed

- **A changed name may be `..`** (#120). `relate` could answer `"never"` for paths that
  meet, where a name changed by binding renders `..`: pathlib keeps the name `..` through
  `with_suffix("")`, and makes it from the stem `..`, or the stem `.` before the suffix
  `.`. Neither the overlap analysis nor the view of a changed name (#119) allowed it.
  `relate` is new since 0.3.0, so no release gave these answers.

### Changed

- The overlap analysis behind `relate` moved from `wend._experimental.overlap` into the
  wheel as the private `wend._overlap`. The experimental name is an alias for it, and
  `wend._experimental.effects` stays, superseded by `wend.effects`.

## 0.3.0

wend 0.3.0 adds typed declarations and evidence to `PathExpr`, and makes `Creatable` refuse
a path that a broken symlink blocks. The research behind them lands in the repository as
experimental code and journals, and is not in the wheel.

```sh
pip install -U wend   # Python 3.14+
```

Documentation: https://lmmx.github.io/wend/

### Upgrading from 0.2

[MIGRATING.md](https://github.com/lmmx/wend/blob/master/docs/MIGRATING.md#from-02-to-03)
lists the changes in behaviour. In short:

- **`Creatable`, and `Writable` for a missing path, fail when a broken symlink occupies the
  path's name or a name above it** (#111). Before, the check passed, and then no way of
  creating the path worked: `mkdir -p` failed with `EEXIST`, and `open(path, "w")` wrote
  through the link to wherever it pointed. The check now raises a `CapabilityError` saying
  the name "is a broken symlink". A symlink loop stays indeterminate.
- **`PathExpr` is generic** (#113). Its type parameters have defaults that accept any
  expression, so an unparameterised `PathExpr` annotation means what it did, and `check()`
  and `confirm()` still return a plain `Path`.
- **A `Param`'s repr and its `choices` error** show the members as one set,
  `{'test', 'train'}`, instead of a list of quoted reprs (#102).

### New

- **What an expression declares** (#107). `PathExpr.declares` and `PathUnion.declares`
  return a `Declarations`: the atoms the expression requires, the atoms it ensures, and the
  bases it is declared `Under`. `Step.effects` is now computed from it, with unchanged
  output. [SEMANTICS.md §10.1](https://github.com/lmmx/wend/blob/master/docs/SEMANTICS.md)
  states that a declaration is an obligation the runtime checks, not a fact about the
  filesystem.
- **Typed declarations** (#113). `PathExpr` is generic, `PathExpr[C, K, Q]`:
  - `C` is what `requires` declares and `Q` what `ensures` declares, as literal atoms such
    as `Literal["read", "exists"]` and `Under` markers;
  - `K` is `IsFile` once `File` is declared, and `Unspecified` otherwise.

  A function can ask for an expression that declares what it needs, and Pyright and ty both
  reject one that does not, with no plugin. Joining below a declared `File` gives
  `JoinBelowFile`, which is not a path. One known gap: ty 0.0.90 can reject an inline
  declaration of several atoms passed where a multi-atom type is expected. Binding the
  expression to a name first avoids it.
- **Evidence** (#113). `checked()` and `confirmed()` run the same checks as `check()` and
  `confirm()`, and return evidence instead of the path: `Checked[C, K]` and
  `Confirmed[Q, K]`, which record the rendered path and the atoms found true of it at that
  moment.
  - Evidence is not a path: `.path` holds the path, and nothing derived from it inherits
    the evidence.
  - A later change to the filesystem leaves it as it was.
  - [SEMANTICS.md §10.2](https://github.com/lmmx/wend/blob/master/docs/SEMANTICS.md) says
    what it establishes, and what it does not.
- New names: `Checked`, `Confirmed`, `IsFile`, `NotFile`, `Unspecified`, `JoinBelowFile`.

### Research, in the repository but not the wheel

The research programme from path algebra to typed knowledge of program state is in
`wend._experimental`, with its tests and journals; the
[research index](https://github.com/lmmx/wend/blob/master/docs/journal/2026-10-22-research-index.md)
orders them. It covers:
- what a program knows about a path before and after each step (#108, #109);
- when two strings name one file, and confinement with `openat2` (#110, #112);
- freshness, atomic publication and consistency (#114);
- a synthesis with read leases, an experimental run model (SEMANTICS.md §14), a privileged
  CI job and a mutation harness (#115).

`wend._experimental` ships in the sdist but not the wheel, and none of it is a supported
API.

### Releasing

A release is made in CI from start to finish. "Deploy Release" bumps and tags the version
and CI publishes it to PyPI (#116), then the GitHub Release workflow makes its GitHub
Release from these notes.

## 0.2.0

The first release of the rebuilt library: see its
[GitHub Release](https://github.com/lmmx/wend/releases/tag/0.2.0) and
[MIGRATING.md](https://github.com/lmmx/wend/blob/master/docs/MIGRATING.md#from-01x-to-02).

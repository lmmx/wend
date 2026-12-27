# Minimal Successor API Design

This document specifies the smallest coherent successor API for data-dependent
steps in `wend`, prototyped in `src/wend/_experimental/successor.py` with type
stub `src/wend/_experimental/successor.pyi`, plus four small non-breaking UX
fixes in `src/wend/_params.py` and `src/wend/schema.py`.

`src/wend/__init__.py` is unchanged and remains 100% backwards-compatible with
`wend` 0.6.1. `src/wend/effects.py` is left untouched for the scalable indexing
work.

## Scope Boundary

Wend stays focused on **symbolic path layouts, declared path effects, and
evidence about those paths**:

- **In scope**: declaring layouts once; resolving/parsing/matching/moving/validating
  paths; static crossing and retry analysis across runs; entering steps whose
  outputs depend on data; immutable receipts and whole-family provenance checks
  under explicit assumptions.
- **Out of scope**: Wend is **not** a workflow scheduler, DAG executor, task
  queue, worker pool, retry controller, or cluster orchestrator. It checks
  declarations and records evidence; the caller's own Python code runs the jobs.

## Proposed Surface (15 Names, Four Tiers)

A developer who only needs to run an open-output step imports **4 names**. The
remaining names appear only when wiring downstream stages, inspecting static
analysis results, or distinguishing how each output file ended.

### Tier 1 — Runtime core (4 names)

| Name | Role | Why it earns its existence |
|---|---|---|
| `Runs` | Declares `(step, key, open, optional, partial)` and provides `crossings()`, `retry()`, `owns()`, and `enter()`. | Solves `EVIDENCE.md` gap #1 without adding dependent types to `PathExpr`. Keeps `Step` unchanged for closed steps. |
| `Run` | Context handle yielded by `with runs.enter(...) as run:`. Exposes `run[port]`, `run.at(port, ...)`, `run.keep(...)`, `run.unlisted(port)`, and `run.receipt`. | Separates an active run from an immutable `Receipt` so callers cannot pass a live run to `History.since` or call `all()` before sealing. |
| `History` | Orders runs of one process and provides `since(receipt)` and `gather(runs, port, of=...)`. | Supplies the clock and closed-world ordering required by rules R5–R7 (`T4`–`T7`). |
| `UnsettledError` | Exception raised when a receipt, `gather`, `resting_on`, or `all()` lacks the required evidence or standing. | Single domain error distinguishing unsettled provenance from path-level `ConditionError`. |

### Tier 2 — Immutable records (2 names)

| Name | Role | Why it earns its existence |
|---|---|---|
| `Receipt` | Immutable record created once a run seals (`receipt[port]`, `receipt.all(port)`, `receipt.named(port)`, `receipt.record(ledger)`). | Separates point-in-time exit verification from later staleness (`T5`). Static typing prevents passing bare `Confirmed` evidence as a `Receipt`. |
| `Whole` | Collection of `Settled[Q]` outcomes returned only by `History.gather`. | Carries both the outcomes and backing `receipts` so downstream `enter(..., resting_on=...)` can re-verify standing atomically (`T6`–`T7`). |

### Tier 3 — Check results (3 names)

| Name | Role | Why it earns its existence |
|---|---|---|
| `Crossings` | Result of `Runs.crossings()` / `Runs.retry()` with `links`, `over`, `assumptions`, and `.apart`. | Keeps `assumptions` attached to every static verdict. `__bool__` raises `TypeError` so callers cannot invert `if split.crossings():`. |
| `Standing` | Result of `History.since(receipt)` with `receipt`, `doubts`, `assumptions`, and `.stands`. | Same truthiness guard as `Crossings`: `__bool__` raises `TypeError` to prevent `if history.since(r):` inversion bugs. |
| `Doubt` | Structured `(port, by, by_port)` entry inside `Standing.doubts`. | Explains which later run and port (`by_port` in `by`'s step) may have invalidated a receipt without opaque tuples or string parsing. |

### Tier 4 — Outcome tagged union (4 classes + 2 aliases)

| Name | Role | Why it earns its existence |
|---|---|---|
| `Produced[Q]` | Output created or changed by this run (`T1`). | Distinct class lets `pyright` and `ty` enforce that only `Produced` satisfies `credit(o)` or records lineage in `Ledger`. |
| `Retained[Q]` | Output the run explicitly kept unchanged via `run.keep()` (`T2`). | Distinguishes caller-asserted retention from fresh writes without dropping exit verification. |
| `Observed[Q]` | Non-output path (read/list/delete) or absent optional output (`T2`). | Completes the exhaustive `if/elif/else` match over outcomes. |
| `Unverified[Q]` | Output or input whose provenance/change could not be established, with `why: str`. | Forces callers to handle uncertainty explicitly; excluded from `Whole.outcomes`. |
| `Settled[Q]` | Type alias `Produced[Q] | Retained[Q] | Observed[Q]`. | Documents and enforces statically that `Whole[Q]` never contains `Unverified[Q]`. |
| `Outcome[Q]` | Type alias `Settled[Q] | Unverified[Q]`. | Keeps `Receipt.all()` / `Receipt.named()` signatures readable. |

## Additions and Refinements Over `data_steps.py@7cbd42d8`

1. **`Runs.enter(..., resting_on=())`**: accepts `Iterable[Receipt | Whole[Any]]`,
   registers `run` on `history` first, checks standing of every upstream receipt
   (ignoring doubts raised by `run` itself), and withdraws `run` before executing
   its body if any receipt is stale or belongs to another `History`.
   - *Before* (`taxi_lake.py:drop`):
     ```python
     with purge.enter(source, history=history) as run:
         for r in (*fed.receipts, *(compacted.receipts if compacted else ())):
             if [d for d in history.since(r).doubts if d.by is not run]:
                 raise UnsettledError(f"{r.run!r} no longer stands")
         run[spent].path.unlink()
     ```
   - *After* (`experiments/successor_demos/taxi/wend_successor.py`):
     ```python
     deps = (fed, compacted) if compacted is not None else (fed,)
     with purge.enter(source, history=history, resting_on=deps) as run:
         run[spent].path.unlink()
     ```
   - Also eliminates the window where a caller forgets to filter self-doubt or
     runs body code before checking upstream standing.

2. **`Crossings.__bool__` raises `TypeError`**: mirrors `Standing.__bool__`,
   forcing callers to write `.apart` or `.links` explicitly.

3. **`src/wend/_experimental/successor.pyi`**: standalone type stub tightening
   every misuse boundary under both `pyright@1.1.414` and `ty@1.5.0`.

## Audit of `examples/taxi/EVIDENCE.md` Gaps (#1–#6)

| # | Gap | Status | Decision / Trade-off |
|---|---|---|---|
| 1 | Open outputs / data-dependent step entry | Prototyped in `src/wend/_experimental/successor.py` + `.pyi` | Kept out of `wend.__init__` until adversarial and Lean checks land. |
| 2 | Scalable `EffectGraph` | Deferred to `scale` peer (`src/wend/effects.py`) | Not duplicated here. Note from `scale`: `History._since` is `O(E*P*Q)`, `History.gather` is `O(N^2)` when gathering `N` runs from a history of `N` runs, and `_origins` is `O(R*O*|loose|)`. Documented as a known scaling limit for future interval/prefix indexing. |
| 3 | `Tree.lenses(new_root)` | Added in `src/wend/schema.py` | Small (17 lines), non-breaking, preserves `self.bindings`, works on symbolic roots, and removes `getattr` + `rebase` mismatch. Earns its existence as the symmetric partner to `Tree.paths()`. |
| 4 | Structured `Problem` with `expr` and `bindings` | Added in `src/wend/schema.py` | Optional `expr` and `bindings` fields with `compare=False, hash=False` so equality, hashing, and `repr` stay 100% compatible with 0.6.1. Populated on `missing`, `wrong-kind`, and `misfiled`. |
| 5 | Stray-directory inspection during `validate()` | Added as opt-in `validate(inspect_stray=False)` in `src/wend/schema.py` | Kept opt-in (`False` default) because 0.6.1 documents reporting only the topmost stray directory. With `inspect_stray=True`, files inside stray dirs matching any entry's filename pattern are also reported as `misfiled` with `expr` and `bindings`. |
| 6 | Numeric sorting of numeric choices in error messages | Fixed in `src/wend/_params.py` and reused in `src/wend/schema.py` | `_sort_choices` orders `range(1, 13)` as `{1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12}` while staying deterministic for `bool`, `float('nan')`, mixed `int`/`str`, and unrepr-able values. Also cleans up `Tree.source()`. |

## Names Cut, Rejected, or Deferred (Honest Negative Results)

- **Cut: `Runs.__call__` alias for `Runs.enter`.** Redundant with `enter`, and
  `enter` signals clearly that entry checks inputs and registers on `History`.
- **Rejected: collapsing `Produced`, `Retained`, `Observed`, `Unverified` into one `Outcome[Q, S]` dataclass.**
  Python type checkers (`pyright` and `ty`) do not reliably narrow generic
  literal parameters from `if o.kind == "produced":`, and `why: str | None`
  weakens `Unverified.why`. Distinct dataclasses give clean, exhaustive narrowing
  in both checkers.
- **Deferred: `resting_on` accepting `None` entries.** Silently skipping `None`
  could mask an unexpected `None` return value. Callers pass only `Receipt | Whole`.
- **Deferred: durable cross-process `History` log.** Belongs only after the
  adversarial audit establishes whether a minimal JSONL log is sound under
  real crash/restart assumptions.
- **Known typing asymmetry: `__bool__ -> NoReturn`.** On `Standing` and
  `Crossings`, `pyright@1.1.414` rejects `if s:` and `if c:`, while `ty@1.5.0`
  currently accepts them (relying on the runtime `TypeError`). Neither rejects
  explicit `bool(s)` / `bool(c)`.
- **Known runtime limit: `run[port]` vs `run.at(port, ...)`.** `PathExpr` does
  not track whether a parameter belongs to `key` or `open` at the type level;
  mixing them up raises `KeyError` / `TypeError` at runtime rather than statically.

## Adversarial Audit Findings & Fixes

From the concurrent adversarial review against `data_steps.py@7cbd42d8`:

- **Fixed in `successor.py` — `_identity` / `gather` type collision**:
  In `data_steps.py@7cbd42d8`, `_identity` collapsed `1`, `1.0`, `True`, and
  `"1"` (and `0` / `False`) into one key in `History._latest`, and `gather`
  compared bindings with `str(a) != str(b)`. Entering `ks="1"` after `ks=1.0`
  (distinct files `1.csv` vs `1.0.csv`) overwrote `_latest`, and
  `gather(of=[{"ks": 1}])` silently returned the receipt for `ks="1"`.
  `successor.py` now keys `_identity` by `(name, type(v), repr(v))` and compares
  with `_alike(a, b)` in `gather`. Covered by
  `test_identity_keeps_distinct_python_types_apart`.
- **Fixed in `successor.py` — leading `//` touch detection (`F4-leading-double-slash-bypass`)**:
  `wend.relate` keeps leading `//` separate from `/` (POSIX leaves leading
  `//` implementation-defined, preserving `SEMANTICS.md` §15.3(2)). Inside
  `successor.py`, `_norm_leading_double_slash` and `_norm_path` conservatively
  treat leading `//` as touching `/` on the same remainder across `owns()`,
  `retry()`, `_may_touch()`, `_reaches()`, and `_origins()`.
- **Fixed in `successor.py` — scoped R7 non-`makes` input rule (`F1-shared-manifest-per-key`)**:
  `Runs._inputs()` covers declared `read`/`list` ports plus non-output `exists`
  guards (excluding write-only `requires(Exists, Writable)` outputs).
  `_origins()` checks non-`makes` outputs only for the gathered or depended-on
  `scoped_ports`, tracking `checked: dict[int, set[str]]` across multi-port
  ancestors. `Whole` records its gathered `port`, so `resting_on=(whole,)`
  checks `{whole.port, *receipt.runs._inputs()}` (matching `gather()`), while
  `resting_on=(receipt,)` conservatively checks all ports of `receipt`.
  - **Declaration footgun**: `requires(File, Writable).ensures(File, Exists)`
    (omitting `Exists` from `requires`) infers verb `'create'` -> `_makes=True`,
    which skips R7.5 `_origins` even on append-only files. Always include
    `Exists` on append-only manifests (`requires(File, Exists, Writable).ensures(File, Exists)`)
    so `verbs == {'write'}` and `_makes=False`.
- **Known limitation — `retry().apart` vs exit-seal**:
  `retry().apart` checks static precondition compatibility, not whether stale
  files left by a crashed attempt on an open `makes` port will trigger
  `PathExistsError` at exit unless the body cleans them via `run.unlisted()`.
- **Known assumption — `keep()` resets `_origins`**:
  Consistent with `semantics.md` (`T2`/`T7`), calling `run.keep()` vouches that
  the file is up to date, so `_origins` does not trace past a kept file to
  aborted or partial ancestors.

## Real-World Gaps From Wikidata-PQ Adoption

From the concurrent `wikidata-pq` workflow study (added to `API_DESIGN.md` so
the next milestone targets real friction instead of guesswork):

- **Fixed in `successor.py` — `History.since(receipt, *, ports=...)`**:
  Checking standing across all ports raises false-alarm doubts when a sibling
  write touches a disjoint port (e.g. `claims_refs/`). Callers can now pass
  `ports=(...)` (expressions or names) to scope standing checks cleanly.
- **Fixed in `successor.py` — `Doubt.by_port`**:
  Renamed `Doubt.path` to `Doubt.by_port` so the other run's port name matches
  `Doubt.by` and `Doubt.port`.
- **Fixed in `successor.py` — `HeadParam` warning in `Runs(...)`**:
  Emits a `WendWarning` at construction time if a `key=` parameter is a port's
  `HeadParam` and disables `owns()` for that port.
- **Open (0.6.1 `Tree`)**:
  - `PathUnion` is rejected inside `Tree` / `File(...)` (`TypeError`), forcing
    duplicate entries for legacy 4-digit vs 5-digit filenames.
  - `Match.path` and `Problem.path` are `str`, not `Path`.
  - No dependent key domains within one `Tree` entry (`labels` → languages,
    `links` → sites, `claims` → `all`).
- **Open (`Runs` / `History`)**:
  - Compaction reading a subset of chunks `[first..last]` from a shared
    partition directory hits a tension: without `partial`, exit checks demand
    every chunk; with `partial`, `gather()` refuses downstream consumers.
- **Notable static win**: with `release = Param("release", type=str)`,
  `write_runs.crossings()` caught a real `{release}-scholar` suffix collision
  that vanishes when `release` is constrained to `int` (`YYYYMMDD`).

## Before / After Examples

### Moving a dataset (`Tree.lenses`)

Before:
```python
for name in ("trips", "monthly"):
    old = getattr(Lake(root), name)
    move = Lens(old, old.rebase(root, new))
    pairs.extend(move.map(m.path for m in old.glob()))
```

After:
```python
lenses = Lake(root).lenses(new, entries=("trips", "monthly"))
for name, move in lenses.items():
    pairs.extend(move.map(m.path for m in getattr(Lake(root), name).glob()))
```

### Acting on validation failures (`Problem` + `inspect_stray`)

Before:
```python
rep = Lake(root).validate()
# rep.problems -> [Problem('extra', '.../trips/.../month=1', None, '')]
# missing path -> '.../year=2024/month={month:02d}' (string template, not actionable)
```

After:
```python
rep = Lake(root).validate(inspect_stray=True)
# [('extra', 'month=1', None, {}),
#  ('misfiled', 'from-2024-01.parquet', 'trips', {'file_year': 2024, 'file_month': 1})]
# For 'missing' problems: p.expr and p.bindings carry the PathExpr and known dir bindings.
```

### Numeric choice errors

Before:
```text
InvalidBindingError: month=13: not one of {1, 10, 11, 12, 2, 3, 4, 5, 6, 7, 8, 9}
```

After:
```text
InvalidBindingError: month=13: not one of {1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12}
```

## Offline Synthetic Taxi Demo Comparison

Executed via `uv run --python 3.14 python -m experiments.successor_demos.taxi.run_demo`
(100% offline deterministic synthetic TLC-shaped Parquet fixtures mirroring the
real cross-month spillover hazard from `examples/taxi/EVIDENCE.md`):

- Expected `2024-01` rows: `56,555` (`56,549` in Jan file + `6` in Feb file)
- Fixed `part-0.parquet` rows: `6` (silently lost `56,549` rows)
- `baseline.py`, `wend_061.py`, `wend_successor.py`: all produce `56,555` rows and
  identical output Parquet file trees
- `wend_061.EffectGraph`: `6` conflicts on `partition_naive`, `0` on `partition`
- `wend_successor.static_check()`:
  - `partition_self`, `compact_self`, `purge_self`: `apart`
  - `partition_retry`, `compact_retry`, `purge_retry`: `apart`
  - `partition_compact`: `dependency of out and src: sometimes`
  - `partition_purge`: `hazard of src and old: always`
  - `compact_purge`: `apart`
- Non-blank, non-comment, non-docstring module code lines:
  - `baseline.py`: `98` (standalone; each layout spelled 3 times: f-string, glob, regex)
  - `wend_061.py`: `102` (standalone; includes `plan()` and `move_pairs()`, 1 spelling per layout)
  - `wend_successor.py`: `70` (`+ 17` shared `Lake` schema lines = `87` total)

### Honest Comparison With Other Tools

- **Polars Hive partitioning**: best choice if you only *read* typed Hive
  directories with predicate pushdown. Does not check write conflicts or run
  ordering before execution.
- **PyArrow `write_dataset`**: defaults to `part-{i}` (the exact naming pattern
  that loses rows when two runs share a partition dir). Refuses to overwrite
  existing data unless configured otherwise; docs advise a unique
  `basename_template` for appending.
- **Snakemake**: derives DAG dependencies from filename patterns *and* executes
  them (which Wend deliberately does not). For data-dependent outputs, a
  Snakemake `checkpoint` declares a directory rather than typed open output
  parameters with receipt-level provenance.

## Static Typing Verification

Executed via `uv run --python 3.14 python experiments/typed_core/successor_typing.py`:

```text
pyright: 34 of 34 misuses rejected; missed [], extra []
ty: 34 of 34 misuses rejected; missed [], extra []
```

Verified versions: `pyright@1.1.414`, `ty@1.5.0`, CPython `3.14.10`.
Covers entry vs exit evidence (`Checked` vs `Confirmed`), immutable receipts,
exhaustive outcome narrowing (`Produced`, `Retained`, `Observed`, `Unverified`),
`Whole` excluding `Unverified`, `Standing` / `Crossings` separation, and
`resting_on` rejecting live `Run` and bare `Confirmed` observations.

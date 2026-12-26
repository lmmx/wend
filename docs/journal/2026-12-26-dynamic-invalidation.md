# 2026-12-26: Causal-version and region-based mutation invalidation

Experimental research prototype on branch `research/dynamic-invalidation` (based on
`master` `5b2582ddf46215bdb095334506bc4104f20990ab`). Nothing in `src/wend/` core,
`pyproject.toml`, `CHANGELOG.md`, `docs/SEMANTICS.md`, or `.github/` was modified.

This work addresses when an already-minted, assumption-scoped belief ceases to be valid
across mutations, moves/renames, pattern-scoped `replace` sweeps, directory capability vs
snapshot invalidation, and platform/alias boundaries — and explicitly fixes two PR #165
refutations (`evidence_flow.py` epochless-delete and `platform_audit` `str.casefold`/Unicode).

Labels: **[Definition]**, **[Fact]**, **[Proven]**, **[Measured]**, **[Refuted]**,
**[Open]**, **[Proposal]**.

## 1. Epistemic separation and four-answer discipline

**[Definition]** Four artifacts stay strictly separated (matching PR #165 §1):

1. **Static declarations** (`wend.PathExpr`, `wend.Step`): obligations before any run.
2. **Historical check events** (`wend.Checked`, `wend.Confirmed`): point-in-time records
   returned by `PathExpr.checked()` / `PathExpr.confirmed()`. They carry `epoch=None`
   outside a `Run` and are never beliefs about later states.
3. **Assumption-scoped beliefs** (`Belief[A, K]` in `src/wend/_experimental/invalidation.py`):
   immutable, causally versioned claims minted by `CausalLedger`, carrying explicit
   `assumptions` and permanently tombstoned on invalidation.
4. **Four-answer alias verdicts** (`AliasVerdict`): `kind` in
   `{"proved", "conditional", "witnessed", "unknown"}` paired with `relation` in
   `{"same", "ancestor", "descendant", "disjoint", "undecided"}`.

**[Definition]** *Conservative invalidation rule.* Whenever `platform_alias_verdict(a, b, platform)`
returns `relation != "disjoint"` — explicitly including `"undecided"` — any mutation on `a`
MUST conservatively revoke beliefs on `b`.

## 2. Formal mechanism

### 2.1 Causal versioning and bracketed observation (fixes PR #165 Refutation #1)

- **[Definition]** `CausalLedger.version: int` starts at `0` and increments monotonically
  (`version += 1`) on every committed mutation (`apply_mutation`, `mutate`, `move`,
  `replace_sweep`).
- **[Definition]** `CausalBracket(after_version, before_version)` brackets an epochless
  filesystem check. `CausalLedger.bracket()` yields an `ObservationWindow` whose
  `.bracket` records the live ledger version at entry and exit.
- **[Proven]** Rejecting unordered evidence:
  - Calling `CausalLedger.record(ev)` when `ev.epoch is None` and `bracket is None` raises
    `UnorderedEvidenceError`.
  - Calling `CausalLedger.record(ev, bracket=b)` rejects with `StaleEvidenceError` if any
    mutation at `mv > b.after_version` conflicts with `(ev.path, ev.bases, atoms)`.
  - Epoch-stamped evidence (`ev.epoch is not None`) is rejected with `StaleEvidenceError`
    if any overlapping mutation has `mv > ev.epoch`.
  - Once invalidated, `belief.id` enters `_tombstones` permanently; recreating or
    re-checking the path later mints a new `Belief` with a new `id` and never revives the
    earlier belief.

### 2.2 Honest platform and alias model (fixes PR #165 Refutation #2)

- **[Definition]** `platform_alias_verdict(a, b, platform)` supports six platform models:
  `posix_cs`, `posix_ci`, `windows`, `macos_apfs_ci`, `macos_hfs_plus`, and `fsspec`.
- **[Fact]** `src/wend/_experimental/invalidation.py` contains **zero** calls to
  `str.casefold()` (verified by AST inspection in
  `tests/invalidation_test.py::test_no_casefold_call_in_invalidation_module`).
- **[Definition]** Platform rules:
  - `posix_cs`, `fsspec`: byte-exact segment equality; NFC `é` (`U+00E9`) ≠ NFD `e\u0301`.
  - `windows`: 1:1 BMP uppercase mapping (`_one_to_one_upper`, never expanding `ß` to `SS`),
    `\` ≡ `/` and trailing dot/space stripping on non-verbatim paths (preserved under `\\?\`),
    reserved device names (`CON`, `PRN`, `AUX`, `NUL`, `COM1`–`COM9`, `LPT1`–`LPT9`), and
    **no Unicode normalization** (NFC `caf\u00e9.csv` ≠ NFD `cafe\u0301.csv`).
  - `macos_apfs_ci`, `macos_hfs_plus`: NFD canonical normalization equivalence (`caf\u00e9.csv`
    ≡ `cafe\u0301.csv`, `kind="conditional"` naming `macos_unicode_norm` and
    `unicode_table_version`) combined with 1:1 case mapping.
  - `posix_ci`: 1:1 case mapping (not `str.casefold()`).
  - Table-version-sensitive single-code-point pairs (`ß`/`ẞ`, `µ`/`μ`, `ſ`, `İ`/`ı`, etc.),
    unassigned/PUA code points (`Cn`/`Co`), astral code points (`> 0xFFFF`), and `..`
    segments report `relation="undecided"`, `kind="unknown"` and trigger conservative
    invalidation.

### 2.3 Region algebra, directory capability vs snapshot, and indexing

- **[Definition]** Mutation regions: `ExactPath`, `Subtree`,
  `FamilyRegion(expr, key_env, open_params, verbs)`, `ReplaceSweep(expr, key_env, open_params, kept_paths)`,
  and `MoveRegion(src, dst, verbs)`.
- **[Definition]** Atom separation:
  - `DIR_CAPABILITY_ATOMS` (`list`, `exists`, `dir`): a child create/delete/rename does NOT
    invalidate `Listable` on a directory (per `docs/SEMANTICS.md` §10); mutating the directory
    itself (`delete`, `rename`, `chmod`) or an ancestor does.
  - `DIR_SNAPSHOT_ATOMS` (`listing`, `absent`, `empty_dir`, `keyset_snapshot`): invalidated
    by structural child mutations (direct parent for `listing`/`empty_dir`; any descendant
    for `absent`/`keyset_snapshot`).
  - `INODE_CONTENT_PERM_ATOMS` vs `NAME_ONLY_ATOMS`: writing/truncating/chmodding a
    registered hardlink invalidates content/permission beliefs on its aliases; unlinking
    one hardlink spares the surviving link's existence belief. Registered bind mounts
    propagate all mutations across mount roots.
- **[Definition]** `_RegionIndex` buckets active beliefs by canonical directory path and
  prefix, keeping beliefs with `..`, `Under` bases, missing-parent-sensitive `create`/`write`
  atoms, or platform-ambiguous segments in conservative fallback sets.

## 3. Failed routes / counterexamples

- **[Refuted] Epochless `Checked` recorded after declared delete (PR #165 refutation of `evidence_flow.py`).**
  `PathExpr.checked()` returns `Checked(..., epoch=None)`. Skipping staleness checks when
  `epoch is None` silently accepts stale evidence while the file is gone: **1,832 / 1,832
  (100.00%)** false beliefs in the small-world benchmark when re-enabled. Fixed by
  `UnorderedEvidenceError` / `StaleEvidenceError` in
  `tests/invalidation_test.py::test_pr165_epochless_delete_refutation_fixed`.
- **[Refuted] `str.casefold()` and `str.upper()` for Windows/macOS path folding (PR #165 refutation of `platform_audit`).**
  Python gives `"straße.csv".casefold() == "STRASSE.csv".casefold()` and
  `"ﬁ.csv".casefold() == "fi.csv".casefold()` (and `"straße.csv".upper() == "STRASSE.csv".upper()`).
  Under 1:1 mapping they have distinct code-point lengths (`10` vs `11`) and are
  `"disjoint"`; `straße.csv` vs `STRAẞE.csv` (`U+00DF` vs `U+1E9E`) is `"undecided"`
  (`kind="unknown"`).
- **[Refuted] Unconditional lexical invalidation.** Executable witness
  (`tests/invalidation_test.py::test_impossibility_of_unconditional_lexical_invalidation`):
  without alias topology or closed world, ANY purely lexical calculus holds false beliefs
  under unregistered hardlinks (content write via `/a.bin` mutates `/b.bin`), unregistered
  bind mounts (unlink via `/real/data.parquet` removes `/alias/data.parquet`), symlink
  redirection (`/live` repointed from `/v1` to `/v2`), or external concurrent writers.
- **[Refuted] Initial `FamilyRegion` implementation calling `wend.relate()` on concrete beliefs.**
  The first benchmark run took **1,101.0 ms** for 16 Wikidata chunks because every concrete
  bound belief (zero free params) triggered a full symbolic `relate()` call. Guarding
  `relate()` with `belief.target.params` dropped 16-chunk latency to **46.2 ms** (**23.8×**
  faster) with identical test semantics.
- **[Refuted] Naive `SmallWorldFS.rename` on case-insensitive filesystems.**
  Renaming `/d/A.csv` to `/d/a.csv` deleted the dentry before looking up the destination.
  Fixed to handle case-preserving same-entry renames explicitly.
- **[Fact] Partial-write crash invalidation requires mutating declared verbs.**
  An initial test using `Step(out=P(target).requires(File, Exists).ensures(File, Exists))`
  left `declares.verbs` empty, so `finally` did not invalidate the target. Adding
  `Creatable` (or `Writable`) supplies a mutating verb and triggers invalidation even when
  the step body raises mid-write.

## 4. Real pipeline scenarios

- **[Measured] Wikidata `WRITE` (parallel) → `ReplaceSweep` rerun → `COLLECT` (move + manifest)**
  (`tests/invalidation_test.py::test_wikidata_write_replace_collect_pipeline`):
  - Rerunning `WRITE` on `chunk=1` via `ReplaceSweep` revokes only `chunk=1`'s `routed/`
    (and `scholar/routed/`) beliefs while sparing `chunk=0`, `chunk=2`, and `claims_refs/`.
  - `COLLECT`'s `MoveRegion` permanently revokes `routed/chunk_0.*` beliefs (never revived
    even if a later rerun recreates `routed/chunk_0.parquet`), invalidates `routed/` and
    `data/` listing snapshots, and spares `chunk=2` and `claims_refs/`.
  - Appending `manifest.jsonl` revokes prior manifest beliefs without disturbing data parts.
- **[Measured] NYC Taxi `partition → compact → purge`**
  (`tests/invalidation_test.py::test_nyc_taxi_purge_spares_trips_and_monthly`):
  - Purging `raw/green/green_tripdata_2024-01.parquet` revokes the `raw` belief and
    `raw/green` listing snapshot while preserving `raw/green`'s `Listable` capability,
    `raw/yellow`, `trips/` (including spilled months), and `monthly/`.

## 5. Verification results

### 5.1 Static type checking (`pyright@1.1.414` + `ty@1.5.0`)

- **[Measured]** `uv run --no-sync python experiments/typed_core/invalidation_check.py`:
  - `pyright@1.1.414`: `ok — expected 34, got 34`
  - `ty@1.5.0`: `ok — expected 34, got 34`
- Verified negative cases include forged `Belief`, forged `Checked`, cross-phase
  `Checked`↔`Confirmed`, `IsFile` retention across `entail_exists`/`entail_dir`, `Belief`
  posed as `Checked`/`Confirmed`, dynamic `atoms=` subsetting keeping static atoms,
  `observe()` cross-phase leaks and `ensures(File)` leaking into entry `IsFile`, invalid
  `derive_ancestor_dir` sources/outputs, snapshot beliefs claiming static atoms, and
  `Belief / "child"`, `os.fspath(b)`, `open(b)`.

### 5.2 Tests, fuzzing, and mutation suite

- **[Measured]** `ruff check src/wend/_experimental/invalidation.py tests/invalidation_test.py bench/invalidation_bench.py experiments/typed_core/invalidation_check.py`: `All checks passed!`
- **[Measured]** `uv run --no-sync pytest tests/invalidation_test.py -q`: `26 passed in 1.00s`
- **[Measured]** `_RegionIndex` vs linear scan randomized equivalence: 0 mismatches across
  `posix_cs`, `windows`, and `macos_apfs_ci` (60 beliefs × 30 mixed exact/subtree/move
  mutations each, including `..`, `straße`/`STRAẞE`, and NFC/NFD `café`).
- **[Measured]** Deterministic mutation suite: **18 / 18 mutants killed (100%)**:
  `m01_allow_epochless_record`, `m02_skip_stale_check`, `m03_revive_tombstone`,
  `m04_use_casefold_in_1to1`, `m05_drop_ambiguous_sharp_s`,
  `m06_disable_macos_unicode_norm`, `m07_disable_win_dot_space_strip`,
  `m08_disable_win_reserved_device`, `m09_ignore_dotdot`, `m10_drop_may_redirect`,
  `m11_drop_dir_snapshot_atoms`, `m12_drop_hardlink_content_atoms`,
  `m13_drop_bind_mount_rewrite`, `m14_drop_move_source`, `m15_drop_family_match`,
  `m16_drop_missing_parent_sensitive`, `m17_ignore_fs_mismatch`,
  `m18_drop_ambiguous_fold_set`.

### 5.3 Benchmarks and independent small-world operational model

**[Measured]** `uv run --no-sync python bench/invalidation_bench.py`:

**`RegionIndex` vs linear scan (exact path mutations, 100 mutations each):**

| Active beliefs `N` | Indexed (µs/mut) | Linear (µs/mut) | Speedup |
|---:|---:|---:|---:|
| 100 | 47.0 | 404.2 | 8.61× |
| 1,000 | 52.7 | 7,218.0 | 137.03× |
| 5,000 | 58.0 | 37,369.0 | 644.68× |

**Wikidata `WRITE → ReplaceSweep rerun → COLLECT`:**

| Chunks (beliefs) | Time (ms) | Sweep revoked | Move revoked | `claims_refs` spared |
|---:|---:|---:|---:|---|
| 16 (81) | 46.2 | 20 | 60 | `True` |
| 64 (321) | 292.5 | 80 | 240 | `True` |
| 128 (641) | 867.8 | 160 | 480 | `True` |

**NYC Taxi `partition → compact → purge` (144 runs, 434 beliefs):**
- `40.7 ms`, `purge_revoked=146` (144 raw files + 2 `raw/<service>` listing snapshots),
  `raw_alive=0`, `snaps_alive=0`, `trips_alive=144/144`, `monthly_alive=144/144`.

**Independent small-world false-belief rates (30 trials × 35 random ops, zero calls to `invalidation.py` rules inside simulator):**

| Scenario | False / checked beliefs | Rate |
|---|---:|---:|
| `posix_cs` on `posix_cs` (assumptions hold) | 0 / 402 | 0.00% |
| `windows` on `windows` (assumptions hold) | 0 / 357 | 0.00% |
| `macos_apfs_ci` on `macos_apfs_ci` (assumptions hold) | 0 / 423 | 0.00% |
| drop `closed_world` (external delete) | 154 / 327 | 47.09% |
| drop `no_symlink_redirection` | 1,014 / 1,486 | 68.24% |
| drop `no_hardlink_aliasing` (content) | 9,147 / 9,575 | 95.53% |
| drop `no_bind_mount_aliasing` | 1,014 / 1,486 | 68.24% |
| wrong platform: `posix_cs` on `windows` | 20 / 409 | 4.89% |
| wrong platform: `posix_cs` on `macos_apfs_ci` | 44 / 518 | 8.49% |
| PR #165 bug: epochless record after delete | 1,832 / 1,832 | 100.00% |

## 6. Open items

- **[Open]** Python type checkers (`pyright`/`ty`) cannot statically distinguish
  `Checked(epoch=None)` from `Checked(epoch=int)` on the current core `Checked` type, so
  `UnorderedEvidenceError` is enforced at runtime rather than statically on `record()`.
- **[Open]** `windows` NTFS `$UpCase` table versioning and macOS APFS/HFS+ CJK/Hangul
  normalization edge cases vary across OS versions; our model conservatively returns
  `relation="undecided"` rather than bundling a frozen OS-specific table.
- **[Open]** `FamilyRegion` scaling at 128 chunks (867.8 ms) is dominated by scanning
  `routed/` buckets for each chunk's `FamilyRegion` because `chunk` sits in the leaf
  filename rather than a parent directory bucket; adding a literal-suffix or key-bucket
  index would reduce this further.
- **[Open]** Hard-link and bind-mount detection without caller-declared topology requires
  OS-level observation (`stat` `(st_dev, st_ino)` or mountinfo), outside lexical analysis.

## 7. Reviewable implementation proposal

**[Proposal]** If promoted from `wend._experimental` in a future PR (not proposed here as
a breaking change):

1. Keep `Checked`/`Confirmed` strictly as point-in-time historical events; add an optional
   opt-in causal ledger (`CausalLedger`, `CausalBracket`, `Belief`, `InvalidationReceipt`)
   that always rejects epochless evidence without an explicit bracket.
2. Replace any `str.casefold()`-based platform diagnostics with
   `platform_alias_verdict`'s 1:1 mapping + explicit NFD normalization + `"undecided"`
   reporting (and never report `"undecided"` pairs as verified collisions).
3. Separate directory capability (`Listable`) from snapshot atoms (`listing`, `empty_dir`,
   `keyset_snapshot`) and add `ExactPath` / `Subtree` / `FamilyRegion` / `MoveRegion` /
   `ReplaceSweep` with `_RegionIndex` prefix bucketing (644× speedup at `N=5,000`).
4. Keep `closed_world`, `declared_effects`, `lexical_identity`, `no_symlink_redirection`,
   `no_hardlink_aliasing`, and `no_bind_mount_aliasing` explicitly named on every belief
   and receipt; never promote conditional beliefs to unconditional facts.

## 8. Reproduction commands

```bash
ruff check src/wend/_experimental/invalidation.py tests/invalidation_test.py bench/invalidation_bench.py experiments/typed_core/invalidation_check.py
uv run --no-sync pytest tests/invalidation_test.py -q
uv run --no-sync python experiments/typed_core/invalidation_check.py
uv run --no-sync python bench/invalidation_bench.py
```

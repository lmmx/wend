# 2026-12-26: Evidence propagation, assumption-scoped beliefs, and soundness

Labels: **[Definition]**, **[Proven]**, **[Measured]**, **[Fact]**, **[Refuted]**, **[Open]**.

This entry extends `docs/journal/2026-12-24-guarantees.md` and `docs/SEMANTICS.md` §10.1–§10.3 with an experimental calculus in `src/wend/_experimental/evidence_flow.py` and `src/wend/_experimental/evidence_flow.pyi`. Core `src/wend/_kinds.py` (`Checked[C, K]` and `Confirmed[Q, K]`) remains unchanged.

## 1. Calculus and definitions

- **[Definition] Historical evidence vs assumption-scoped beliefs.** `Checked[C, K]` and `Confirmed[Q, K]` remain immutable records of what one check found of one rendered name, on one filesystem, in one phase, at one moment (`src/wend/_kinds.py`). `Believed[A, K]` (`src/wend/_experimental/evidence_flow.py`, `src/wend/_experimental/evidence_flow.pyi`) is a separate immutable type carrying `origin: Checked | Confirmed | None`, `target: PathExpr | None`, `path: Path`, `epoch: int | None`, `fs: Any`, `platform: PlatformModel`, `bases: tuple[Path, ...]`, `assumptions: frozenset[str]`, and `rule: str`.
- **[Definition] Unforgeability.** Directly constructed `Believed(path, ...)` has static type `Believed[Never, Unspecified]` in `evidence_flow.pyi`, carries no path operations or `__fspath__`, and returns `False` from `EvidenceLedger.is_valid` with reason `"belief was not recorded by this ledger"`.
- **[Definition] Assumption tokens.** Every belief minted by `EvidenceLedger` names `"closed world"`, `"declared effects"`, and `"lexical identity"`; it adds `"case_sensitive"` on `"posix_cs"` and `"fsspec"`, `"case_insensitive_folding"` when `transport` folds differing case spellings on `"posix_ci"` or `"windows"`, and `"no_symlink_redirection"` when physical `Under` bases are present or structural derivation runs on symlink-capable platforms (`"posix_cs"`, `"posix_ci"`, `"windows"`).
- **[Definition] Same-phase, assumption-free atom entailment.** `entail_exists` weakens `read` to `exists` within the same phase (`Checked` → `Checked`, `Confirmed` → `Confirmed`); `entail_dir` weakens `list` to `exists` and `dir` within the same phase. Both preserve `path`, `epoch`, `bases`, and `fs`, always drop `IsFile` to `Unspecified`, and check `'read' in ev.atoms` / `'list' in ev.atoms` at runtime.
- **[Definition] Platform-aware lexical relations.** `PlatformModel` distinguishes `"posix_cs"`, `"posix_ci"`, `"windows"` (`\` normalized to `/`, drive letters and segments case-folded), and `"fsspec"` (no symlinks). `canonical_path` preserves `..` segments explicitly rather than collapsing them.
- **[Definition] Structural derivation.** Through `EvidenceLedger` only (returning `Believed`, never bare `Checked`/`Confirmed`):
  - `derive_ancestor_dir(source, ancestor)` produces `Believed[Literal["exists", "dir"], Unspecified]` only when `source` carries at least one atom in `{"exists", "read", "list"}` and `strictly_below(source.path, ancestor, platform)` holds (same anchor, strict prefix, no `..` in `ancestor` or below it in `source.path`).
  - `derive_absent_descendant(source, descendant)` produces `Believed[Literal["absent"], Unspecified]` only when `source` carries `"absent"` and `strictly_below(descendant, source.path, platform)` holds with no `..` segment.
- **[Definition] Identity transport.** `EvidenceLedger.transport` transfers a valid belief (or non-stale `Checked`/`Confirmed`) to `target` only when `fs` matches (`None` and `None`, or exact object identity `fs1 is fs2`), `platform` matches, and canonical paths agree under `platform`. When `require_symbolic_same=True`, it additionally requires `relate(source.target, target).same == "always"`. Transport refuses `'create'` and `'write'` whenever `source.epoch != self.epoch`.
- **[Definition] Monotone invalidation.** `EvidenceLedger.mutate(path, verbs)` increments `self.epoch`, records `(epoch, canonical_path, verbs)`, and permanently tombstones affected beliefs in a `WeakKeyDictionary` (`_invalidated`). A mutation invalidates a belief when:
  1. `affected(mutated, b.path, platform)` holds (same path, ancestor, descendant, or same anchor with `..` in either path);
  2. any physical `Under` base `base` in `b.bases` satisfies `may_redirect(mutated, base, platform)` (`mutated` equals `base`, lies above `base`, or shares an anchor with `..`);
  3. `b` carries `'create'` or `'write'`, `b.path` is not known to exist, and `_contained_path(b.path, r, platform)` holds for some missing ancestor `r` of `mutated` below the deepest ancestor known to exist.
- **[Definition] Strict phase and epoch order in steps.** `EvidenceLedger.run_step` assigns strictly increasing epochs `entry_epoch < mut_epoch < exit_epoch`. Entry checks only `requires` (never `ensures` atoms or `ensures` `IsFile`); `finally` invalidates every port whose `declares.verbs` intersects `{"write", "create", "delete"}` even when the body raises; exit checks only `ensures` on normal completion.

## 2. Soundness properties and adversarial counterexamples

- **[Proven] Contravariant atom unions without unsafe `IsFile` retention.** In `evidence_flow.pyi`, `entail_exists` accepts `Checked[Literal["read"], Any]` and returns `Checked[Literal["exists"], Unspecified]` (and mirror for `Confirmed`). Because `Checked`/`Confirmed` are contravariant in their atom parameter, `Checked[Literal["read", "file"], IsFile]` is accepted directly and returns `Checked[Literal["exists"], Unspecified]` (`IsFile` dropped).
- **[Proven] Dynamic subsetting drops static atom claims.** `EvidenceLedger.record(ev, atoms=subset)` has return type `Believed[Never, Unspecified]` in `evidence_flow.pyi`, preventing a runtime-filtered subset from retaining the caller's original static atoms.
- **[Proven] Delete-then-recreate epoch monotonicity.** Tombstoned beliefs remain invalid permanently after later recreation (`is_valid(b1) is False`). Re-recording a stale `Checked`/`Confirmed` event whose `epoch` precedes a conflicting mutation raises `ValueError("stale evidence ...")` (`tests/evidence_flow_test.py::test_delete_then_recreate_never_revives_old_epoch_belief`).
- **[Refuted] Naive POSIX-cs invalidation on a case-insensitive store.** On a simulated case-insensitive filesystem where `data/foo.csv` is deleted via `data/Foo.csv`, `EvidenceLedger(platform="posix_cs")` retains a false belief in 90 of 90 trials (100.00%); `EvidenceLedger(platform="posix_ci")` invalidates it in 90 of 90 trials (0.00% false beliefs).
- **[Fact] `fsspec.implementations.memory.MemoryFileSystem` shares class-level storage.** Two calls to `fsspec.filesystem("memory", skip_instance_cache=True)` produce distinct objects (`raw1 is not raw2`) that share the same `store` dict by default; `tests/evidence_flow_test.py::_distinct_memory_fs` assigns fresh per-instance `store` and `pseudo_dirs` so cross-filesystem tests exercise genuinely isolated namespaces while `EvidenceLedger` enforces `fs1 is fs2`.
- **[Refuted] Ancestor derivation across `..`.** On real disk where `raw/nonexistent_b` does not exist and `raw/nonexistent_b/../sub/a.csv` exists, `strictly_below` rejects both `raw/nonexistent_b` and `raw`; `derive_ancestor_dir` raises `ValueError` (`tests/evidence_flow_test.py::test_dotdot_traversal_blocked_in_structural_derivation`).
- **[Fact] Sibling writes do not spuriously invalidate `Under(base)`.** Mutating `raw/other.csv` leaves a belief on `raw/sub/a.csv` with `bases=(raw,)` valid; redirecting `raw` or any ancestor of a base invalidates it (`tests/evidence_flow_test.py::test_under_base_redirection_and_ancestor_redirection_invalidate`).

## 3. Static type checker verification

- **[Measured]** `uv run --no-sync python experiments/typed_core/evidence_flow_check.py`:
  - `pyright@1.1.414`: `ok` — expected 36 `# E:` errors, got 36 (0 unsound acceptances, 0 false rejections).
  - `ty@1.5.0`: `ok` — expected 36 `# E:` errors, got 36 (0 unsound acceptances, 0 false rejections).
- Verified negative cases include forged `Believed(Path("/a"))` and `Believed(Path("/a"), frozenset({"exists"}))`, forged `Checked(Path("/a"))` into `entail_exists`, cross-phase `Checked`/`Confirmed` conversions, `IsFile` retention across `entail_exists`/`entail_dir`, `entail_exists` on `write`/`exists`/`create`, `entail_dir` on `read`/`exists`, `Believed` posed as `Checked`/`Confirmed`, dynamic `atoms=` subsetting keeping static atoms, ancestor derivation claiming `read`/`create` or accepting `write`/`absent`/`file`-only, `ensures(File)` leaking into entry `Believed`, `Believed / "child"`, and `StepEvidence` phase swapping.

## 4. Runtime tests and mutation suite

- **[Measured]** `uv run --no-sync pytest tests/evidence_flow_test.py tests/evidence_test.py tests/steps_test.py -q`: 48 passed in 0.41s (including 30 tests in `tests/evidence_flow_test.py`, 12 in `tests/evidence_test.py`, 6 in `tests/steps_test.py`).
- **[Measured]** Hypothesis closed-world oracle (`max_examples=80`, random sequences of `mkdir`, `write_file`, `delete`, `check_exists`, `check_read`, `check_list`, `check_absent`, `derive_anc`, `derive_abs` on real disk): 0 false beliefs across all generated sequences.
- **[Measured]** Deterministic mutation suite: **16 / 16 mutants killed**:
  1. `m01_ignore_fs_mismatch`
  2. `m02_ignore_case_folding_posix_ci`
  3. `m03_ignore_case_folding_windows`
  4. `m04_allow_dotdot_ancestor`
  5. `m05_derive_read_for_ancestor`
  6. `m06_derive_write_for_ancestor`
  7. `m07_keep_create_write_across_epochs`
  8. `m08_revive_invalidated_after_recreate`
  9. `m09_drop_under_base_invalidation`
  10. `m10_skip_runtime_atom_check_entail_exists`
  11. `m11_skip_runtime_atom_check_entail_dir`
  12. `m12_upgrade_checked_to_confirmed`
  13. `m13_leak_ensures_into_entry`
  14. `m14_forget_group_mate_mutation`
  15. `m15_drop_assumptions_metadata`
  16. `m16_skip_missing_parent_invalidation`

## 5. Quantitative benchmark

- **[Measured]** `uv run --no-sync python bench/evidence_flow_bench.py` (90 pipelines: 30 each for seeds `(0, 1, 2)`, 611 steps total, real disk):
  - Obligations: 1,287 total — **682 propagated (53.0%)**, 87 rechecked after invalidation, 518 external first checks.
  - Propagation breakdown (exact counts vary slightly with `set` iteration order when multiple rules cover one obligation): `direct`: 458, `ancestor_dir`: 158, `absent_descendant`: 42, `identity_transport`: 24.
  - Invalidating mutations: 220.
  - Mean ledger + step overhead (including real disk I/O): **237.7 µs/step**.
  - Pure in-memory ledger overhead (`record` + `derive_ancestor_dir` + `mutate`, 2,000 iterations): **38.0 µs/cycle**.
  - False beliefs under closed world: **0 / 4,840 (0.00%)**.
  - False beliefs under external concurrent writer (unseen deletions): **276 / 1,080 (25.56%)**.
  - False beliefs under symlink aliasing (file or base redirected outside): **490 / 720 (68.06%)**.
  - False beliefs on case-insensitive store with `platform="posix_cs"`: **90 / 90 (100.00%)**.
  - False beliefs on case-insensitive store with `platform="posix_ci"`: **0 / 90 (0.00%)**.

## 6. Open items

- **[Open]** Symbolic `relate(a, b)` precision on case-insensitive platforms (`posix_ci`, `windows`): `wend._relate` compares rendered strings case-sensitively, so `require_symbolic_same=True` stays conservative for differing case spellings.
- **[Open]** Hard links and bind mounts: lexical identity plus `no_symlink_redirection` cannot detect two distinct non-symlink names sharing one inode or two mount paths reaching one directory.
- **[Open]** `EvidenceLedger.active_beliefs()` returns a `tuple` from an unordered `set`; deterministic ordering is not enforced if multiple rules overlap on one `(path, atom)`.
- **[Open]** Sub-second/intra-call TOCTOU races (`open` vs `stat` vs `access`) remain outside the ledger's epoch model and belong to `wend._experimental.events` (`Held`/`Sealed` with Linux `openat2` and leases).

## 7. Reproduction commands

```bash
ruff check src/wend/_experimental/evidence_flow.py tests/evidence_flow_test.py experiments/typed_core/evidence_flow_check.py bench/evidence_flow_bench.py
uv run --no-sync python experiments/typed_core/evidence_flow_check.py
uv run --no-sync pytest tests/evidence_flow_test.py tests/evidence_test.py tests/steps_test.py -q
uv run --no-sync python bench/evidence_flow_bench.py
```

# Adversarial Report: `data_steps.py` & `model.py` (`7cbd42d8`)

Target snapshot (kept byte-identical in this directory, `src/wend/` untouched):
- `target_data_steps.py`: `origin/claude/data-steps-model@7cbd42d8:src/wend/_experimental/data_steps.py`
- `ref_model.py`: `origin/claude/data-steps-model@7cbd42d8:experiments/data_steps/model.py`
- `ref_record.py`: `origin/claude/data-steps-model@7cbd42d8:experiments/data_steps/record.py`
- `ref_semantics.md`: `origin/claude/data-steps-model@7cbd42d8:experiments/data_steps/semantics.md`

## Summary

- **39 executable attacks across 5 fronts**: **3 soundness bugs**, **7 assumption violations**, **11 limitations**, **18 defended**.
- **8 minimized `semantics.md` traces** in `adversarial_traces.jsonl` (17 `enter`, 17 `exit`, 3 `since`, 9 `gather`), **100% verdict match** with `ref_model.py`, ready for Lean 4 `trace_checker`.
- **Mutation testing**: **15/15** `ref_model.py` rule mutants killed; **16/16** `target_data_steps.py` implementation mutants killed (31/31 total). Two `data_steps` mutants initially survived (`M-DS-ignore-concurrent-writer`, `M-DS-ignore-flaw-unverified`) and were killed by adding `F3-concurrent-unverified-gather-refused`.
- **No `src/wend/` changes** were made. Minimal patches for all 3 soundness bugs were verified in `test_adversarial.py` against a patched copy loaded via `_loader.load_patched_data_steps()`.

## Real Soundness Bugs (3)

1. **`F1-identity-int-vs-str-silent`** (`target_data_steps.py:1127`, `:1229-1236`)
   - `_identity` folds `1`, `1.0`, `True`, and `"1"` onto `"1"`. `History.gather` attempts to catch collisions with `str(run.bindings[k]) != str(v)`, which passes for `1` vs `"1"`.
   - **Minimized counterexample**: Enter `ks=1` (`int`), then enter `ks="1"` (`str`). `gather(of=[{"ks": 1}])` silently returns the receipt and `Whole` for `ks="1"`.
   - **Patch**: Compare with `_alike` instead of `str()` (and key `_identity` on `(type(v), repr(v))` to fix #2 too).

2. **`F1-identity-float-vs-str-overwrites-latest`** (`target_data_steps.py:1229-1236`)
   - Entering `ks="1"` writes `1.csv` (distinct from `1.0.csv`), yet overwrites `History._latest[(R, ("1", root))]`, erasing `ks=1.0`. The same collision erases `ks=1` when `ks=True` enters, and `ks=0` when `ks=False` enters.
   - **Minimized counterexample**: Enter `ks=1.0`, then enter `ks="1"`. Both files exist on disk (`1.0.csv`, `1.csv`), yet `gather(of=[{"ks": 1.0}])` raises `UnsettledError: <Run ks=1.0: not entered>, but <Run ks='1': sealed>`.
   - **Patch**: Key `_identity` on `tuple((type(env[n]), repr(env[n])) for n in sorted(env))`. (Trade-off: concurrent `ks=1` and `ks=True` are no longer blocked by `_start`; `_may_touch` still detects path overlap via `relate_runs`, yielding `Unverified` and `Doubt`.)

3. **`F4-leading-double-slash-bypass`** (`wend.relate` / `target_data_steps.py:1254-1279`)
   - `wend.relate` normalizes trailing `/` (`/tmp/x/` == `/tmp/x`), trailing `/.` (`/tmp/x/.` == `/tmp/x`), and internal `//` (`/tmp//x/a.csv` == `/tmp/x/a.csv`), yet returns `disjoint (never, never, never)` for leading `//` (`//tmp/x/a.csv` vs `/tmp/x/a.csv`).
   - **Minimized counterexample**: Enter with `root=td`, write `x.csv = "v1"`, seal. Enter with `root="/" + td` (same inode on Linux), overwrite `x.csv = "v2"`, seal. `History.since(ra.receipt).stands` returns `True`.
   - **Note**: Under strict POSIX (IEEE 1003.1 §4.13) leading `//` is implementation-defined; on Linux it is always `/`. Fixing it either belongs in platform-aware normalization in `wend._expr` or explicitly documented as part of `lexical identity`.

## Full Five-Front Attack Matrix

| ID | Front | Class | Verdict |
|---|---|---|---|
| `F1-empty-fanout` | 1 Fan-out | `defended` | Empty owned family seals cleanly (`unsearched=set()`); `gather` returns empty `Whole`. Trace: `adv_empty_fanout`. |
| `F1-overlapping-open-keys` | 1 Fan-out | `defended` | Shared open dir sets `unsearched={"out"}`, doubts prior run, refuses `gather`. Trace: `adv_shared_open_unsearched`. |
| `F1-shared-manifest-per-key` | 1 Fan-out | `limitation` | `since()` scopes doubts per port (`out` clean), yet `gather(out)` checks all `_inputs()` for `_PUTS`: a shared append-only `manifest.jsonl` (`requires(Exists, Writable)`) poisons `gather()` on disjoint per-key outputs. Confirmed on `wikidata-pq`'s `_move_part` pattern. |
| `F1-identity-int-vs-str-silent` | 1 Fan-out | `soundness_bug` | See bug #1 above. |
| `F1-identity-float-vs-str-overwrites-latest` | 1 Fan-out | `soundness_bug` | See bug #2 above. |
| `F1-ambiguous-glob-readback` | 1 Fan-out | `defended` | Pre-existing `x_y_z.csv` with two valid `(a,b)` readings is still caught as unlisted (`PathExistsError`) when owned by typed key `k`. (Also noted: using a `str` `HeadParam` like `root` as `key` silently disables `owns()`.) |
| `F2-retry-apart-vs-exit-leftover` | 2 Retries | `limitation` | `retry().apart` is `True` for an open `makes` port without `requires(Absent)`, yet crashed attempt 1 leaving `k1/1.csv` causes attempt 2 (writing `k1/2.csv`) to fail at exit with `PathExistsError`. (`retry()` guarantees entry only, not exit sealing.) |
| `F2-crash-rename-before-manifest-orphan` | 2 Retries | `limitation` | `retry()` rightly returns `apart=False` (hazard+dependency). Unowned `data/chunk_{o}.parquet` stays `unsearched` after retry leaves orphan `chunk_0.parquet`; `gather()` properly refuses it. |
| `F2-concurrent-same-key-retry` | 2 Retries | `defended` | `History._start` refuses overlapping runs of the same `(step, key)`. |
| `F2-retry-mixed-keep-replace` | 2 Retries | `defended` | Keeping `1.csv` (`Retained`) and writing `2.csv` (`Produced`) gathers cleanly. |
| `F2-retry-write-exists-misses-truncation` | 2 Retries | `limitation` | `retry().apart` is `True` for `write` + `requires(Exists)` (without `read`/`list`) even when attempt 1 truncates the file to 0 bytes. |
| `F2-retry-partial-delete-hazard` | 2 Retries | `defended` | `retry()` flags `hazard` for `delete` + `requires(Exists)`; crashed unlink blocks retry entry. |
| `F3-diamond-mixed-full-partial` | 3 Provenance | `defended` | Consumer of one full + one `partial` ancestor is refused by `gather()`. Trace: `adv_diamond_partial`. |
| `F3-retained-launders-partial` | 3 Provenance | `assumption_violation` | `keep()` on a file made by a `partial` run resets `_origins` and lets `gather()` accept downstream consumers. Documented in `semantics.md` ("taken at its word"), yet easy to trigger accidentally. Trace: `adv_retained_launders_partial`. |
| `F3-retained-launders-aborted` | 3 Provenance | `assumption_violation` | Same "taken at its word" rule: `keep()` on a file left by an aborted run satisfies `gather()`. Trace: `adv_retained_launders_aborted`. |
| `F3-append-on-makes-port` | 3 Provenance | `limitation` | Appending to a corrupted file left by an aborted run on a `makes` port yields `Produced` and passes `gather()` (`added=False`). Documented in journal §6. |
| `F3-transitive-aborted-ancestor` | 3 Provenance | `defended` | Consumer reading an unkept file left by an aborted run is refused by `gather()`. |
| `F3-reentrant-rests-on-dag` | 3 Provenance | `defended` | Re-entrant step cycle `r1(a) <- r2(b) <- r3(a)` terminates cleanly in `_origins`. |
| `F3-only-read-false-concurrent-dir-edit` | 3 Provenance | `limitation` | When `_only_read` is `False` (dir input + child output), a concurrent sealed write inside the dir finishing before sealing yields `Observed` (not `Unverified`) and passes `gather()`. Matches R2/R7 literally. Trace: `adv_only_read_false`. |
| `F3-concurrent-unverified-gather-refused` | 3 Provenance | `defended` | Concurrent writer forces `Unverified`; `gather()` refuses it. Trace: `adv_concurrent_unverified`. |
| `F4-leading-double-slash-bypass` | 4 Stealth | `soundness_bug` | See bug #3 above. |
| `F4-dotdot-root-aliasing` | 4 Stealth | `assumption_violation` | `root=".../sub/.."` overwrites `.../x.csv` with `since().stands == True`. Covered by `lexical identity` (note asymmetry: open bindings reject `..`, `root` does not). |
| `F4-hardlink-aliasing` | 4 Stealth | `assumption_violation` | Write through hardlink alias mutates `real.csv` with `since().stands == True` (`lexical identity`). |
| `F4-undeclared-rewrite-requires-ensures-exists` | 4 Stealth | `defended` | `_only_read` is `True`, so rewriting `requires(Exists).ensures(Exists)` raises `ConditionError` at `_seal()`. |
| `F4-undeclared-delete-on-creatable` | 4 Stealth | `limitation` | `requires(Creatable)` without `ensures(Exists)` accepts deleting an existing file and seals as `Observed(removed)`. |
| `F4-stray-tmp-file` | 4 Stealth | `limitation` | Stray `1.parquet.tmp` inside an owned directory does not match `*.parquet` and is ignored by `_seal()`. |
| `F4-dir-port-inner-overwrite` | 4 Stealth | `limitation` | In-place overwrite of a child file inside a `Dir` port seals cleanly (dir stat unchanged). Documented in `semantics.md`. |
| `F4-broken-symlink-dir-segment` | 4 Stealth | `defended` | Dangling symlink in a searched directory segment raises `IndeterminateError`. |
| `F4-symlink-loop-leaf` | 4 Stealth | `defended` | Self-referential symlink in an owned dir terminates safely for fixed-depth leaf patterns. |
| `F4-empty-declaration-rejected` | 4 Stealth | `defended` | Bare `PathExpr` with no verbs and no `requires(Exists)` raises `ValueError` in `Runs.__init__`. |
| `F4-open-param-dotdot-rejected` | 4 Stealth | `defended` | Open segment binding `".."` raises `InvalidBindingError`. |
| `F5-external-mutation` | 5 Clock/Env | `assumption_violation` | Out-of-band edit after sealing leaves `since().stands == True` (`closed world`). |
| `F5-backdated-mtime-caught-by-ctime` | 5 Clock/Env | `defended` | Same-size write with restored mtime moves ctime alone -> caught as `Unverified`. |
| `F5-touch-without-write-false-produced` | 5 Clock/Env | `assumption_violation` | `utime`/`touch` with zero write yields false `Produced` (`times not set by hand`). |
| `F5-same-tick-clock-lag` | 5 Clock/Env | `assumption_violation` | Whole-second stat within 2s gives `unknown`; clock lagging >2s gives `unchanged` (`clock within a tick`). Trace: `adv_clock_within_tick`. |
| `F5-unlink-create-inode-reuse` | 5 Clock/Env | `defended` | Unlink+create is detected via mtime/ctime under live clock even if inode is reused. |
| `F5-fsspec-memory-keep-unverified` | 5 Clock/Env | `limitation` | `FsspecFS(MemoryFileSystem)` `keep()` always yields `Unverified` (no ETag/version_id). |
| `F5-cross-history-restart` | 5 Clock/Env | `limitation` | Fresh `History` after restart refuses receipts from a prior `History`. |
| `F5-concurrent-disjoint-threads` | 5 Clock/Env | `defended` | 12 concurrent threads on disjoint typed keys yield 12 standing receipts (`History._lock`). |

## Honest Evaluation: Open Proposals (`eval_store_and_history.py`)

### 1. ETag-based `FsspecFS` retention

| Store mode | Baseline `keep()` | Patched `keep()` | Patched same-size rewrite | `gather()` |
|---|---|---|---|---|
| `strong_etag` (versioned ETag + `version_id`) | `Unverified` | `Retained` | `Produced` | `False -> True` |
| `weak_etag` (`W/"size-4"`) | `Unverified` | `Unverified` | `Unverified` | `False -> False` |
| `missing_etag` (`MemoryFileSystem`) | `Unverified` | `Unverified` | `Unverified` | `False -> False` |
| `overwrite_same_md5` (identical-byte rewrite, no `version_id`) | `Unverified` | `Retained` | **`ConditionError` (false unchanged)** | `False -> True` |

**Verdict**: **Do NOT trust raw content-MD5 ETags.** Trusting an ETag earns its keep *only* when an explicit `"immutable version_id / generation"` assumption is named (or strong opaque per-write versions like GCS `generation` / S3 `VersionId` are present). Content-MD5 ETags falsely reject legitimate identical-byte rewrites (`ConditionError: has not changed since the run started`).

### 2. Minimal durable JSONL `History` log

| Scenario | Log says `stands` | Seal `stat` re-check | Torn lines | Verdict |
|---|---|---|---|---|
| `clean_restart_unchanged` | `True` | `True` | `0` | Works when closed world holds |
| `offline_external_mutation` | **`True` (false)** | `False` | `0` | Fragile without seal-time `stat` re-check |
| `torn_tail_on_crash` | **`True` (false)** | `False` | `1` | Fragile: skipping torn tail drops aborted run's doubt; must fail closed |
| `second_process_unlogged` | **`True` (false)** | `False` | `0` | Fragile without single-writer `flock` + closed world across restarts |

**Verdict**: **Do NOT ship a naive JSONL history log as a drop-in `History` replacement.** For single-host restartable pipelines like `wikidata-pq`, it earns its keep *only* with three strict additions: (1) exclusive writer lock (`flock`), (2) fail-closed refusal on any torn JSONL tail, and (3) seal-time `stat` snapshot re-verification on reload (making explicit that it weakens `closed world` to `stat-detectable changes`).

## Milestone 2 Verification (`successor.py@6a685b01`)

Retargeted against converged `src/wend/_experimental/successor.py@6a685b01` (loaded via `_loader.load_successor_m2()`, which switches automatically to the live file post-merge). Frozen M1 snapshots (`target_data_steps.py`, `ref_model.py`, `ref_record.py`, `ref_semantics.md`, `adversarial_traces.jsonl`) stay byte-identical.

### Status of M1 Soundness Bugs & Key Limitations

| M1 Finding | Status on `successor.py@6a685b01` | Verification |
|---|---|---|
| `F1-identity-int-vs-str-silent` | **Fixed** | `M2-B-identity-distinct-types`: `gather(ks=1)` raises `UnsettledError` citing `ks='1'` doubt. |
| `F1-identity-float-vs-str-overwrites-latest` | **Fixed** | `M2-B-identity-distinct-types`: `1`, `'1'`, `1.0`, `True`, `0`, `False`, `0.0`, `-0.0` all gather their own exact receipts. |
| `F4-leading-double-slash-bypass` | **Fixed** | `M2-A-leading-double-slash-fixed`: `/->//`, `//->/`, `/->///`, and open ports under `//root` vs `/root` all raise doubt. |
| `F1-shared-manifest-per-key` | **Fixed** | `M2-C1`–`M2-C4`: `Writable` and `File+Exists+Writable` (no `Readable`) manifests do not poison `gather(per_key)`, while `gather(manifest)` and `Readable+Writable` manifests still fail. |
| `HeadParam` silently disabling `owns()` | **Fixed (warning)** | `M2-E-head-param-key-warning`: `key=['root']` emits `WendWarning`; shared `root` with typed `key=['k']` stays silent. |
| `Doubt.path` confusion & missing `since(ports=)` | **Fixed** | `M2-D-doubt-by-port-and-since-ports`: `Doubt.by_port` replaces `Doubt.path`; `since(ports=...)` scopes cleanly and rejects unknown names/exprs. |
| `resting_on=` atomicity & `Crossings.__bool__` | **Verified** | `M2-F-resting-on-atomicity`: rejects cross-`History`, `history=None`, bad types, stale `Whole`; withdraws cleanly; allows self-doubt & duplicates; `bool(Crossings)` raises `TypeError`. |

### M1 Regression Check on `successor.py@6a685b01`

- Front 2 (6/6), Front 3 (8/8), and Front 5 (8/8) pass unchanged.
- Front 1 and Front 4 diverge strictly on the 4 fixed items above (`F1-shared-manifest-per-key`, `F1-identity-*`, `F4-leading-double-slash-bypass`).

### New Milestone 2 Findings

1. **`M2-F7-resting-on-whole-manifest-scope` (`limitation`)**:
   - After `whole_pk = history.gather(R_mfw, pk3, [k=1, k=2])` **succeeds**, entering a downstream run with `resting_on=[whole_pk]` fails with `UnsettledError: <Run k=1: sealed> no longer stands: <Run k=2: sealed> may have changed manifest (via manifest)`.
   - Cause: `resting_on=` checks every port of `whole.receipts` (`dict.fromkeys(r.run.runs.step.paths, _CHANGES)`), rather than scoping each `Whole` to `{gathered_port, *_inputs()}`.
2. **Implicit `_makes=True` footgun on `requires(File, Writable).ensures(File, Exists)`**:
   - Omitting `Exists` from `requires` causes Wend to infer verb `'create'`, making `_makes=True`, which skips R7.5 (`_origins`) even on an append-only file. Declare `requires(File, Exists, Writable).ensures(File, Exists)` (`verbs=['write']`, `_makes=False`) for genuinely non-`makes` append-only manifests.

### Milestone 2 Mutation Results (`mutants_m2.py`)

- **9/10 killed** against `successor.py@6a685b01`:
  - Killed: `M-M2-drop-norm-double-slash`, `M-M2-revert-identity-folding`, `M-M2-revert-inputs-includes-outputs`, `M-M2-origins-skip-scoped-added`, `M-M2-origins-unscoped-added`, `M-M2-skip-resting-on-check`, `M-M2-since-ignore-ports-filter`, `M-M2-crossings-bool-allowed`, `M-M2-skip-head-param-warning`.
  - Equivalent survivor (honest): `M-M2-revert-gather-str-cmp` — redundant defense-in-depth now that `_identity` keys on `(name, type, repr)`.

### Milestone 2 Traces (`adversarial_traces_m2.jsonl`)

4 minimized traces matching Lean 4 `trace_checker --scoped` and `touchPosix`:
- `adv_scoped_manifest_per_key`
- `adv_scoped_manifest_aborted`
- `adv_scoped_manifest_readable_refused`
- `adv_leading_double_slash_doubt`

## Reproduction

```bash
uv run --python 3.14 pytest experiments/adversarial_steps/test_adversarial.py
uv run --python 3.14 python -m experiments.adversarial_steps.attacks
uv run --python 3.14 python -m experiments.adversarial_steps.eval_store_and_history
uv run --python 3.14 python -m experiments.adversarial_steps.mutants
uv run --python 3.14 python -m experiments.adversarial_steps.mutants_m2
uv run --python 3.14 python experiments/adversarial_steps/ref_model.py experiments/adversarial_steps/adversarial_traces.jsonl
```

# 2026-12-28: History decisions and review of the #185 delta

## Current State

[PR #185](https://github.com/lmmx/wend/pull/185) continued on
`history/public-candidate` from `9ce33eac5535d6463713a4ccc0f4588b59675bcc`.
The [original checkpoint](2026-12-27-history-module.md) records the first
two reviews (14 and 7 findings), mutation work and original tests. Those results
belong to that revision. This entry covers only the subsequent changes.
No merge, version bump, tag or release.

### Decisions

- **Keep.** A receipt can record a keep. A whole needs a chain of matching
  visible observations of the exact path back to a sealed production in this
  history. An intervening failed or unsearched possible writer breaks the
  chain. A new production can restore it. The test applies to dependencies too.
  Ordinary inputs can still come from before the log.
- **Ownership.** Each keyed output has to be provably separate across keys,
  including from other output ports. Missing keys, lossy formatting and
  inconclusive relations require a different name or explicit
  `shared_outputs`. Shared files can be named. They never establish coverage,
  even as singletons. A separate owned product can still be gathered.
- **Storage.** [§16](../SEMANTICS.md#16-runs-that-find-their-files-and-their-history-proposed)
  defines v2. [The guide](../site/guides/reruns.md#moving-a-format-1-history-to-format-2)
  describes the exclusive, copy-only v1 migration. Unknown versions fail before
  repair. An original log written with the old checkout migrated and reopened
  with a retained part and an unsearched shared output. The normalized fixture
  lives in `tests/fixtures/history-v1.jsonl`.

### Independent review

The reviewer inspected `9ce33ea..5898aa0`, then just the fixes in
`5898aa0..e0f5994` and `e0f5994..a1f3180`. The four initial findings and one
follow-up were reproduced or covered by regression tests and rechecked.

| Finding | Correction |
|---|---|
| A valid hidden exit look failed replay | Distinguish a hidden file from an absent one. A hidden production cannot back a keep. |
| A directory keep labelled created bypassed provenance | Validate changes against the recorded looks and trace every keep. |
| Conflicting bindings moved evidence to another file | Validate per-port keys, bound values and rendered path before accepting a record. |
| Lean skipped the latest writer in the recursive overlap check | Include the cutoff itself and check a downstream counterexample. |
| A NaN key could seal a log that would never reopen | Refuse non-finite bindings before recording and during migration. |

While the work was in progress, #186 added release migration notes to master
at `98eafa8`. Commit `1cdfbe4` moves the candidate-specific instructions to the
guide and drops the competing release edits. A tree comparison against that
master reported no conflicts.

### Verification

- At `a1f3180`, `python -m pytest -q tests/history*py` passed all 157 on
  CPython 3.14.10 and 3.15.2, Linux. The original 128 history tests remain,
  with declarations and expectations updated for the new rules. The replay
  and disk oracles no longer excuse failed writes on a keeper's word.
- `python examples/rerun_taxi.py recorded` rejected a leftover and refused the
  aborted key. After reopening and cleanup, January had three trips and the
  purge left no raw files. `python examples/rerun_wikidata.py recorded` moved
  only claims for chunk 7, refused the missing chunk and accepted 0 and 1
  while 2 was present. The tests inspect the files as well as the diagnostics.
- The Python 3.14 suite run by file with temporary test directories on tmpfs
  gave 1,803 passes outside history, 27 skips and six failures. The same six
  failed in a separate checkout of `9ce33ea` on the same filesystem. One
  same-UID draft operation returned EPERM and five lease tests could not see
  the expected leases. The original mixed-workspace run was stopped and is
  excluded from the counts.
- `python tests/history_fuzz_test.py 0 160` on the initial delta reported 814
  wholes, 456 restarts, 58 outside changes and zero false claims.
  `python experiments/typed_core/check.py` matched all expectations, including
  31 marked misuses of receipts for each checker. Ruff 0.17.1 passed.
  Strict Zensical build, link checks and all 25 documentation tests passed.
- `cd experiments/semantics_lean && lean History.lean` passed with Lean
  4.37.1. The finite model adapts the early rules from `6b397021be`. It checks
  scoped recursive origins, ownership, partial coverage, current observations,
  deletion, version selection and missing ends. Its examples include orphan,
  changed, overlapping and failed origins and an accepted chain of two keeps.

## Missing

The Lean model assumes normalized finite names, supplied path relations and
observations, valid parsed events and the dependency closure for deletion.
It does not prove the implementation, the parser, all T1–T7 or disk durability.
A matching look cannot prove content freshness. Power loss, network filesystems,
case-insensitive disks and macOS were outside this run. Privileged tests and
the six local failures still need a suitable Linux runner.

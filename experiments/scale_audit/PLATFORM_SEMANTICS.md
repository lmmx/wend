# Filesystem and Platform Semantics Audit

This audit checks whether `wend`'s lexical relation engine (`src/wend/_relate.py`),
overlap analyzer (`src/wend/_overlap.py`), expression engine (`src/wend/_expr.py`),
and candidate-pruning index (`src/wend/effects.py`) contain any unsound platform
assumptions across POSIX, Windows (NTFS/Win32), and macOS (APFS/HFS+).

## Summary

- **No hidden case folding or Unicode normalization exists in the core.** A repo-wide
  scan of `src/wend/` confirms zero uses of `str.casefold`, `unicodedata.normalize`,
  `PureWindowsPath`, or `os.path.normcase`.
- **The contract is strictly POSIX lexical string identity** (`docs/SEMANTICS.md` §15,
  §15.4, `wend.effects.ASSUMPTIONS = {"closed world", "declared effects", "lexical identity"}`).
- **The candidate-pruning index preserves exact equivalence with brute-force lexical
  `EffectGraph`.** It compares literal segments using Python exact code-point string
  equality (`==`) and exact `PurePosixPath` anchor/segment structure — introducing zero
  new case-folding, Unicode-normalization, backslash, or `..`-resolution assumptions.
- **Ambiguous cross-platform pairs are NOT falsely verified as OS-disjoint.** Any tool
  or caller checking OS-level non-aliasing across Windows or macOS must treat the
  classes below as `"unknown"` / ambiguous rather than assuming POSIX byte-exactness.

## Platform Comparison Matrix

| Hazard class | Example pair | POSIX (ext4/xfs/tmpfs) | Windows (NTFS / Win32) | macOS (APFS / HFS+) | `wend.relate` (lexical) |
|---|---|---|---|---|---|
| ASCII case | `a/FOO.csv` vs `a/foo.csv` | Distinct | Usually same (case-insensitive, preserving) | Usually same (default APFS CI) | `"disjoint"` (lexical only) |
| 1-to-many case fold (`ß`/`SS`) | `straße.csv` vs `STRASSE.csv` | Distinct | **Distinct** (NTFS `$UpCase` maps 1-to-1) | Distinct or folded depending on Unicode table version | `"disjoint"` |
| Non-ASCII 1-to-1 case | `café.csv` vs `CAFÉ.csv` | Distinct | Same (1-to-1 uppercase map) | Same (default APFS CI) | `"disjoint"` (lexical only) |
| NFC vs NFD Unicode | `caf\u00e9.csv` vs `cafe\u0301.csv` | Distinct | Distinct | **Same** (APFS normalization-insensitive; HFS+ decomposes) | `"disjoint"` (lexical only) |
| Backslash in segment | `a\b.csv` vs `a/b.csv` | Distinct (`\` is literal char) | **Same** (`\` is separator) | Distinct (`\` is literal char) | `"disjoint"` (lexical only) |
| Reserved device names | `CON`, `NUL.csv`, `COM1.parquet` | Normal files | Reserved / redirected by Win32 | Normal files | Allowed as normal segments |
| Trailing dots / spaces | `foo.csv` vs `foo.csv.` vs `foo.csv ` | Distinct | Stripped / aliased by Win32 | Distinct | `"disjoint"` (lexical only) |
| Dotdot (`..`) | `a/b/../c.csv` vs `a/c.csv` | **Same** (if `a/b` exists, non-symlink) | **Same** | **Same** | `"disjoint"` (lexical only; `PurePosixPath` keeps `..`) |
| Symlinks / hard links | `link.csv` vs `target.csv` | **Same** inode / target | **Same** | **Same** | `"disjoint"` (lexical only) |

## Refuted `str.casefold` Bug (`2026-12-26-research-integration.md` §3)

Earlier research (`platform_audit`, refuted in `docs/journal/2026-12-26-research-integration.md` §3)
used Python's `str.casefold()` to model Windows case-insensitivity. That is **unsound**:

- `"straße.csv".casefold() == "STRASSE.csv".casefold() == "strasse.csv"` (True),
- because `str.casefold()` performs Unicode *full* (1-to-many) case folding (`ß` -> `ss`).
- Windows NTFS compares filenames using a fixed 65,536-entry 1-to-1 UTF-16 uppercase
  mapping table (`$UpCase`), where `U+00DF` (`ß`) maps to itself — NOT to `SS`.
- Therefore `straße.csv` and `STRASSE.csv` are **two separate files** on Windows NTFS.
  A 1-to-1 map probe also shows differences for other 1-to-many code points such as
  `ﬁ` (U+FB01, ligature `fi`) vs `FI`, and `ﬀ` (U+FB00) vs `FF`.
- Likewise, NFC (`\u00e9`) and NFD (`e\u0301`) have distinct byte strings and distinct
  `str.casefold()` outputs, yet APFS treats them as the same directory entry.

Using `str.casefold()` as a filesystem equivalence oracle therefore produces both:
1. **False positives** (claiming `straße.csv` and `STRASSE.csv` collide on Windows), and
2. **False negatives** (claiming `caf\u00e9.csv` and `cafe\u0301.csv` cannot collide on macOS APFS).

## Audit of `src/wend/`

Hits for `casefold`, `.lower(`, `.upper(`, `unicodedata`, `PureWindowsPath`,
`normcase`, `normpath`, `realpath`, and `normalize(` across `src/wend/`:

| Location | Code | Role | Affects `relate`/`EffectGraph`? |
|---|---|---|---|
| `src/wend/infer.py:663` | `.lower()` | Slugifying inferred param names | No |
| `src/wend/schema.py:699` | `.lower()` | Slugifying inferred field names | No |
| `src/wend/_spec.py:352, 517` | `.lower()` | Parsing format-spec repr prefixes and `inf`/`nan` | No |
| `src/wend/conditions.py:414` | `os.path.realpath` | Containment check on concrete runtime paths | No (runtime only) |
| `src/wend/lineage.py:196` | `os.path.normpath(os.path.abspath(...))` | Canonicalizing concrete lineage paths | No (runtime only) |
| `src/wend/_experimental/identity.py:108` | `os.path.realpath` | Experimental root identity | No (experimental) |

Segment validation (`src/wend/_compile.py:125, 148`) rejects only `'/'` and `'\x00'`.
Backslashes (`'\\'`), trailing dots/spaces, and Windows reserved device names are not
rejected or normalized. This is consistent with the documented POSIX-only lexical
contract (`docs/SEMANTICS.md` line 35: "A later version is expected to extend the
contract for Windows path flavours.").

## Soundness Guidance for Cross-Platform Callers

When deciding whether two lexically disjoint paths could alias on an unknown target
filesystem:

1. Never use `str.casefold()` as a proxy for Windows NTFS equality.
2. Keep `EffectGraph` pruning strictly exact-equality on canonical POSIX segments, matching
   `wend.relate`'s lexical semantics.
3. For any pair differing lexically, cross-platform non-aliasing is `"unknown"` if the
   pair differs only in:
   - case (ASCII or 1-to-1 Unicode),
   - Unicode normalization (NFC vs NFD/NFKC/NFKD),
   - separator choice (`\` vs `/`),
   - trailing dots or spaces,
   - `..` segments or symlinks/hard links,
   or if either path contains a Windows reserved device name segment.

## Runnable Probe Tests

See [`tests/platform_semantics_probe_test.py`](../../tests/platform_semantics_probe_test.py).
Run with:

```bash
uv run --python 3.14 pytest tests/platform_semantics_probe_test.py -q
```

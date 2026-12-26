"""Causal-version / region-based invalidation calculus for ``wend``.

Experimental research prototype (`research/dynamic-invalidation`). Not public API.

Fixes two PR #165 refutations:
1. ``research/evidence-propagation-soundness``: epochless ``Checked`` / ``Confirmed``
   (as returned by ``PathExpr.checked()`` / ``PathExpr.confirmed()``) are unordered
   historical events. ``CausalLedger.record`` **rejects** them with
   ``UnorderedEvidenceError`` unless supplied with an explicit ``CausalBracket``
   whose ``after_version`` precedes no conflicting mutation (else
   ``StaleEvidenceError``).
2. ``research/pipeline-precision-fixtures``: honest platform alias verdicts that
   **never** use ``str.casefold()``. Windows uses 1:1 BMP uppercase mapping
   (so ``straße.csv`` != ``STRASSE.csv``), macOS models NFC/NFD normalization,
   and table-version-sensitive / unassigned / ``..`` pairs explicitly report
   ``relation="undecided"`` with ``answer="unknown"`` (triggering conservative
   invalidation whenever ``relation != "disjoint"``).

Separates:
- Static declarations (``PathExpr`` / ``Step``)
- Check events (``Checked`` / ``Confirmed`` — historical point-in-time records)
- Assumption-scoped beliefs (``Belief`` — causally versioned, tombstoned on mutation)
- PR #165 4-answer verdicts (``proved`` / ``conditional`` / ``witnessed`` / ``unknown``)
"""

from __future__ import annotations

import itertools
import re
import unicodedata
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from wend._expr import PathExpr
from wend._kinds import Checked, Confirmed
from wend._relate import relate
from wend.conditions import Step


type PlatformModel = Literal[
    "posix_cs",
    "posix_ci",
    "windows",
    "macos_apfs_ci",
    "macos_hfs_plus",
    "fsspec",
]
type AnswerKind = Literal["proved", "conditional", "witnessed", "unknown"]
type AliasRelation = Literal["same", "ancestor", "descendant", "disjoint", "undecided"]

PLATFORMS: frozenset[str] = frozenset(
    {"posix_cs", "posix_ci", "windows", "macos_apfs_ci", "macos_hfs_plus", "fsspec"}
)
CASE_INSENSITIVE_PLATFORMS: frozenset[str] = frozenset(
    {"posix_ci", "windows", "macos_apfs_ci", "macos_hfs_plus"}
)
UNICODE_NORM_PLATFORMS: frozenset[str] = frozenset({"macos_apfs_ci", "macos_hfs_plus"})
SYMLINK_CAPABLE_PLATFORMS: frozenset[str] = frozenset(
    {"posix_cs", "posix_ci", "windows", "macos_apfs_ci", "macos_hfs_plus"}
)

# Explicit assumptions named in Belief.assumptions and AliasVerdict.assumptions
ASSUMPTION_CLOSED_WORLD = "closed_world"
ASSUMPTION_DECLARED_EFFECTS = "declared_effects"
ASSUMPTION_LEXICAL_IDENTITY = "lexical_identity"
ASSUMPTION_CASE_SENSITIVE = "case_sensitive"
ASSUMPTION_CASE_1TO1 = "unicode_1to1_case_map"
ASSUMPTION_NTFS_UPCASE = "ntfs_1to1_upcase"
ASSUMPTION_UNICODE_NORM = "macos_unicode_norm"
ASSUMPTION_UNICODE_TABLE_VER = "unicode_table_version"
ASSUMPTION_WIN32_STRIP = "win32_trailing_dot_space_strip"
ASSUMPTION_NO_SYMLINK_REDIRECTION = "no_symlink_redirection"
ASSUMPTION_NO_HARDLINK_ALIASING = "no_hardlink_aliasing"
ASSUMPTION_NO_BIND_MOUNT_ALIASING = "no_bind_mount_aliasing"
ASSUMPTION_NO_EXTERNAL_UNORDERED_WRITER = "no_external_unordered_writer"

# Atom classification (SEMANTICS.md §10 + directory snapshot extensions)
EXISTENCE_IMPLYING_ATOMS: frozenset[str] = frozenset({"exists", "read", "list"})
DIR_CAPABILITY_ATOMS: frozenset[str] = frozenset({"list", "exists", "dir"})
DIR_SNAPSHOT_ATOMS: frozenset[str] = frozenset(
    {"listing", "absent", "empty_dir", "keyset_snapshot"}
)
# Hardlinks share inode content & mode/ACL, NOT the directory entry name.
INODE_CONTENT_PERM_ATOMS: frozenset[str] = frozenset(
    {"read", "write", "list", "content", "digest", "size", "mtime", "mode"}
)
NAME_ONLY_ATOMS: frozenset[str] = frozenset(
    {"exists", "absent", "file", "dir", "create", "listing", "empty_dir", "keyset_snapshot"}
)
MUTATING_VERBS: frozenset[str] = frozenset(
    {"write", "create", "delete", "rename", "chmod", "truncate", "replace"}
)
CONTENT_VERBS: frozenset[str] = frozenset({"write", "truncate", "chmod", "replace"})
STRUCTURAL_VERBS: frozenset[str] = frozenset({"create", "delete", "rename", "replace"})
NON_EPOCH_TRANSPORTABLE_ATOMS: frozenset[str] = frozenset({"create", "write"})

# Windows reserved device names (case-insensitive, with optional extension)
_WIN_RESERVED_RE = re.compile(
    r"^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(\..*)?$", re.IGNORECASE
)

# Characters known to have OS/Unicode-table-version-sensitive 1:1 case mappings
# (e.g., German sharp-s U+00DF vs capital sharp-s U+1E9E, Greek/Cherokee/micro sign).
_AMBIGUOUS_SHARP_S: frozenset[str] = frozenset({"\u00df", "\u1e9e"})
_AMBIGUOUS_FOLD_SINGLE: frozenset[str] = frozenset(
    {
        "\u00df",  # ß
        "\u1e9e",  # ẞ
        "\u00b5",  # µ (micro sign vs Greek mu)
        "\u03bc",  # μ
        "\u039c",  # Μ
        "\u017f",  # ſ (long s)
        "\u212a",  # K (Kelvin sign)
        "\u212b",  # Å (Angstrom sign)
        "\u2126",  # Ω (Ohm sign)
        "\u03a9",  # Ω
        "\u03c9",  # ω
        "\u03c2",  # ς (final sigma)
        "\u03c3",  # σ
        "\u03a3",  # Σ
        "\u0130",  # İ (Turkish dotted capital I)
        "\u0131",  # ı (Turkish dotless lowercase i)
    }
)

_UNSET = object()
_ID_COUNTER = itertools.count(1)


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class InvalidationError(ValueError):
    """Base error for causal-invalidation rejections."""


class UnorderedEvidenceError(InvalidationError):
    """Raised when epochless evidence is recorded without a causal bracket."""


class StaleEvidenceError(InvalidationError):
    """Raised when evidence or a bracket conflicts with a later mutation."""


class ForeignBeliefError(InvalidationError):
    """Raised when a belief from another ledger, filesystem, or platform is used."""


# ---------------------------------------------------------------------------
# Causal versioning & bracket
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CausalBracket:
    """Explicit causal window around a point-in-time filesystem observation.

    Records the ledger version immediately before the check began
    (``after_version``) and immediately after it ended (``before_version``).
    """

    after_version: int
    before_version: int

    def __post_init__(self) -> None:
        if self.after_version < 0 or self.before_version < self.after_version:
            raise ValueError(
                f"invalid causal bracket [{self.after_version}, {self.before_version}]"
            )


class ObservationWindow:
    """Live causal window yielded by ``CausalLedger.bracket()``.

    Read ``window.bracket`` after running filesystem checks inside the ``with``
    block; it captures ``after_version`` at entry and the ledger's live
    ``version`` (or closed version on exit).
    """

    __slots__ = ("_after", "_closed_before", "_ledger")

    def __init__(self, ledger: CausalLedger, after_version: int) -> None:
        self._ledger = ledger
        self._after = after_version
        self._closed_before: int | None = None

    def _close(self) -> None:
        if self._closed_before is None:
            self._closed_before = self._ledger.version

    @property
    def after_version(self) -> int:
        return self._after

    @property
    def bracket(self) -> CausalBracket:
        before = (
            self._ledger.version
            if self._closed_before is None
            else self._closed_before
        )
        return CausalBracket(self._after, before)


# ---------------------------------------------------------------------------
# Platform path parsing & honest alias verdicts
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class AliasVerdict:
    """Honest 4-answer verdict comparing two paths on a specific platform model.

    ``kind`` follows PR #165: ``"proved" | "conditional" | "witnessed" | "unknown"``.
    ``relation`` is ``"same" | "ancestor" | "descendant" | "disjoint" | "undecided"``.
    Any verdict with ``relation != "disjoint"`` (including ``"undecided"``) MUST
    conservatively trigger invalidation.
    """

    kind: AnswerKind
    relation: AliasRelation
    platform: PlatformModel
    assumptions: frozenset[str] = frozenset()
    detail: str = ""

    @property
    def may_alias(self) -> bool:
        """True unless the paths are established disjoint on this platform."""
        return self.relation != "disjoint"


def _win_is_verbatim(raw: str) -> bool:
    return raw.startswith("\\\\?\\") or raw.startswith("//?/")


def _strip_win_dot_space(seg: str) -> str:
    if seg in (".", ".."):
        return seg
    stripped = seg.rstrip(" .")
    return stripped if stripped else seg


def win_reserved_device(seg: str) -> str | None:
    """Return the uppercase Win32 reserved device name for ``seg``, or None."""
    cleaned = _strip_win_dot_space(seg)
    m = _WIN_RESERVED_RE.match(cleaned)
    return m.group(1).upper() if m else None


def _split_raw(path: str | Path, platform: PlatformModel) -> tuple[str, tuple[str, ...]]:
    """Split ``path`` into ``(anchor, raw_segments)`` preserving character case/form."""
    if platform not in PLATFORMS:
        raise ValueError(f"unknown platform model: {platform!r}")
    s = str(path)
    verbatim = False
    if platform == "windows":
        verbatim = _win_is_verbatim(s)
        if verbatim:
            s = s[4:]
        else:
            s = s.replace("\\", "/")

    # Handle anchor
    anchor = ""
    rest = s
    if platform == "windows" and len(s) >= 2 and s[1] == ":" and s[0].isalpha():
        drive = s[0].upper() + ":"
        if len(s) >= 3 and s[2] == "/":
            anchor = drive + "/"
            rest = s[3:]
        else:
            anchor = drive
            rest = s[2:]
    elif s.startswith("//") and not s.startswith("///"):
        anchor = "//"
        rest = s[2:]
    elif s.startswith("/"):
        anchor = "/"
        rest = s.lstrip("/")

    parts: list[str] = []
    for piece in rest.split("/"):
        if piece == "" or piece == ".":
            continue
        if platform == "windows" and not verbatim:
            piece = _strip_win_dot_space(piece)
        parts.append(piece)
    return anchor, tuple(parts)


def _one_to_one_upper(seg: str) -> str:
    """Strict 1:1 Unicode uppercase mapping — NEVER expands ``ß`` to ``SS``.

    Unlike ``str.casefold()`` or ``str.upper()``, every input code point maps
    to exactly one output code point.
    """
    out: list[str] = []
    for ch in seg:
        up = ch.upper()
        out.append(up if len(up) == 1 else ch)
    return "".join(out)


def _has_dotdot(parts: tuple[str, ...]) -> bool:
    return ".." in parts


def _is_unassigned_or_pua(ch: str) -> bool:
    return unicodedata.category(ch) in ("Cn", "Co")


def _compare_segments(
    a: str,
    b: str,
    platform: PlatformModel,
) -> tuple[AliasRelation, AnswerKind, frozenset[str], str]:
    """Compare two single path segments honestly without ``str.casefold()``."""
    if a == b:
        return "same", "proved", frozenset(), "byte-exact segment equality"

    if platform in ("posix_cs", "fsspec"):
        return (
            "disjoint",
            "proved",
            frozenset({ASSUMPTION_CASE_SENSITIVE}),
            "byte-exact segment inequality",
        )

    if platform == "windows":
        # Check Windows reserved device names on non-verbatim segments.
        dev_a, dev_b = win_reserved_device(a), win_reserved_device(b)
        if dev_a is not None and dev_a == dev_b:
            return (
                "same",
                "conditional",
                frozenset({ASSUMPTION_NTFS_UPCASE}),
                f"both segments name Windows reserved device {dev_a}",
            )
        # NTFS does NOT normalize Unicode (NFC != NFD), and uses 1:1 BMP $UpCase.
        ua, ub = _one_to_one_upper(a), _one_to_one_upper(b)
        if len(a) != len(b):
            # 1:1 mapping cannot equate segments of different code-point lengths.
            # Notably: "straße.csv" (len 10) vs "STRASSE.csv" (len 11) -> disjoint!
            return (
                "disjoint",
                "conditional",
                frozenset({ASSUMPTION_NTFS_UPCASE, ASSUMPTION_CASE_1TO1}),
                "different code-point lengths cannot match under 1:1 NTFS $UpCase",
            )
        if ua == ub:
            pure_ascii = a.isascii() and b.isascii()
            assump = (
                frozenset({ASSUMPTION_NTFS_UPCASE})
                if pure_ascii
                else frozenset({ASSUMPTION_NTFS_UPCASE, ASSUMPTION_UNICODE_TABLE_VER})
            )
            return (
                "same",
                "conditional",
                assump,
                "equal under 1:1 NTFS $UpCase mapping",
            )
        # Same length, differ under 1:1 upper: check for table-version-sensitive
        # pairs (e.g., ß vs ẞ, astral plane, unassigned/PUA, or ambiguous folds).
        for ca, cb in zip(a, b, strict=True):
            if _one_to_one_upper(ca) == _one_to_one_upper(cb):
                continue
            if (
                {ca, cb} == _AMBIGUOUS_SHARP_S
                or (ca in _AMBIGUOUS_FOLD_SINGLE and cb in _AMBIGUOUS_FOLD_SINGLE)
                or _is_unassigned_or_pua(ca)
                or _is_unassigned_or_pua(cb)
                or ord(ca) > 0xFFFF
                or ord(cb) > 0xFFFF
            ):
                return (
                    "undecided",
                    "unknown",
                    frozenset({ASSUMPTION_NTFS_UPCASE, ASSUMPTION_UNICODE_TABLE_VER}),
                    f"NTFS $UpCase table behavior undecided for {ca!r} vs {cb!r}",
                )
        # Check if NFC/NFD normalization alone differs: NTFS does NOT normalize.
        if unicodedata.normalize("NFC", a) == unicodedata.normalize("NFC", b):
            return (
                "disjoint",
                "conditional",
                frozenset({ASSUMPTION_NTFS_UPCASE}),
                "NTFS preserves Unicode normalization form (NFC != NFD)",
            )
        return (
            "disjoint",
            "conditional",
            frozenset({ASSUMPTION_NTFS_UPCASE, ASSUMPTION_CASE_1TO1}),
            "distinct under 1:1 NTFS $UpCase mapping",
        )

    if platform in UNICODE_NORM_PLATFORMS:
        # macOS APFS / HFS+: normalization-insensitive (NFD canonical equivalence)
        # + 1:1 case mapping (NOT str.casefold(), so straße != STRASSE).
        na = unicodedata.normalize("NFD", a)
        nb = unicodedata.normalize("NFD", b)
        if na == nb:
            return (
                "same",
                "conditional",
                frozenset({ASSUMPTION_UNICODE_NORM, ASSUMPTION_UNICODE_TABLE_VER}),
                "equal under macOS NFD Unicode normalization",
            )
        # Check astral / unassigned / PUA before deciding length or char diff
        if any(_is_unassigned_or_pua(c) for c in na + nb):
            if len(na) == len(nb):
                return (
                    "undecided",
                    "unknown",
                    frozenset({ASSUMPTION_UNICODE_NORM, ASSUMPTION_UNICODE_TABLE_VER}),
                    "unassigned/PUA code point normalization undecided on macOS",
                )
        if len(na) != len(nb):
            return (
                "disjoint",
                "conditional",
                frozenset({ASSUMPTION_UNICODE_NORM, ASSUMPTION_CASE_1TO1}),
                "different NFD lengths cannot match under 1:1 macOS case folding",
            )
        ua, ub = _one_to_one_upper(na), _one_to_one_upper(nb)
        if ua == ub:
            pure_ascii = a.isascii() and b.isascii()
            assump = (
                frozenset({ASSUMPTION_CASE_1TO1})
                if pure_ascii
                else frozenset(
                    {
                        ASSUMPTION_UNICODE_NORM,
                        ASSUMPTION_CASE_1TO1,
                        ASSUMPTION_UNICODE_TABLE_VER,
                    }
                )
            )
            return (
                "same",
                "conditional",
                assump,
                "equal under macOS NFD + 1:1 case mapping",
            )
        for ca, cb in zip(na, nb, strict=True):
            if _one_to_one_upper(ca) == _one_to_one_upper(cb):
                continue
            if (
                {ca, cb} == _AMBIGUOUS_SHARP_S
                or (ca in _AMBIGUOUS_FOLD_SINGLE and cb in _AMBIGUOUS_FOLD_SINGLE)
                or _is_unassigned_or_pua(ca)
                or _is_unassigned_or_pua(cb)
                or ord(ca) > 0xFFFF
                or ord(cb) > 0xFFFF
            ):
                return (
                    "undecided",
                    "unknown",
                    frozenset(
                        {
                            ASSUMPTION_UNICODE_NORM,
                            ASSUMPTION_CASE_1TO1,
                            ASSUMPTION_UNICODE_TABLE_VER,
                        }
                    ),
                    f"macOS case/normalization undecided for {ca!r} vs {cb!r}",
                )
        return (
            "disjoint",
            "conditional",
            frozenset({ASSUMPTION_UNICODE_NORM, ASSUMPTION_CASE_1TO1}),
            "distinct under macOS NFD + 1:1 case mapping",
        )

    # platform == "posix_ci": 1:1 uppercase mapping (NOT str.casefold())
    if len(a) != len(b):
        return (
            "disjoint",
            "conditional",
            frozenset({ASSUMPTION_CASE_1TO1}),
            "different lengths cannot match under 1:1 case mapping",
        )
    ua, ub = _one_to_one_upper(a), _one_to_one_upper(b)
    if ua == ub:
        assump = (
            frozenset({ASSUMPTION_CASE_1TO1})
            if (a.isascii() and b.isascii())
            else frozenset({ASSUMPTION_CASE_1TO1, ASSUMPTION_UNICODE_TABLE_VER})
        )
        return "same", "conditional", assump, "equal under 1:1 case mapping"
    for ca, cb in zip(a, b, strict=True):
        if _one_to_one_upper(ca) == _one_to_one_upper(cb):
            continue
        if (
            {ca, cb} == _AMBIGUOUS_SHARP_S
            or (ca in _AMBIGUOUS_FOLD_SINGLE and cb in _AMBIGUOUS_FOLD_SINGLE)
            or _is_unassigned_or_pua(ca)
            or _is_unassigned_or_pua(cb)
            or ord(ca) > 0xFFFF
            or ord(cb) > 0xFFFF
        ):
            return (
                "undecided",
                "unknown",
                frozenset({ASSUMPTION_CASE_1TO1, ASSUMPTION_UNICODE_TABLE_VER}),
                f"1:1 case mapping undecided for {ca!r} vs {cb!r}",
            )
    return (
        "disjoint",
        "conditional",
        frozenset({ASSUMPTION_CASE_1TO1}),
        "distinct under 1:1 case mapping",
    )


def _norm_segment_key(seg: str, platform: PlatformModel) -> str:
    """Lossy bucket key for ``RegionIndex`` — NEVER used for disjointness proofs!

    Two segments that could possibly alias on ``platform`` MUST map to the
    same bucket key (or fall back to the wildcard bucket when unsafe).
    """
    if platform in ("posix_cs", "fsspec"):
        return seg
    if platform == "windows":
        cleaned = _strip_win_dot_space(seg)
        return _one_to_one_upper(cleaned)
    if platform in UNICODE_NORM_PLATFORMS:
        return _one_to_one_upper(unicodedata.normalize("NFD", seg))
    return _one_to_one_upper(seg)


def _segment_is_bucket_safe(seg: str, platform: PlatformModel) -> bool:
    """False when a segment could alias another bucket key on ``platform``."""
    if seg == "..":
        return False
    if platform in ("posix_cs", "fsspec"):
        return True
    if platform == "windows" and win_reserved_device(seg) is not None:
        return False
    return all(
        c not in _AMBIGUOUS_FOLD_SINGLE
        and not _is_unassigned_or_pua(c)
        and ord(c) <= 0xFFFF
        for c in seg
    )


def canonical_path(path: str | Path, platform: PlatformModel = "posix_cs") -> str:
    """Canonical display key of ``path`` under ``platform`` (no ``str.casefold``)."""
    anchor, parts = _split_raw(path, platform)
    if platform == "windows":
        norm_parts = tuple(_one_to_one_upper(p) for p in parts)
    elif platform in UNICODE_NORM_PLATFORMS:
        norm_parts = tuple(
            _one_to_one_upper(unicodedata.normalize("NFD", p)) for p in parts
        )
    elif platform == "posix_ci":
        norm_parts = tuple(_one_to_one_upper(p) for p in parts)
    else:
        norm_parts = parts
    if not norm_parts:
        return anchor if anchor else "."
    if not anchor:
        return "/".join(norm_parts)
    if anchor.endswith("/"):
        return anchor + "/".join(norm_parts)
    return anchor + "/" + "/".join(norm_parts)


def platform_alias_verdict(
    a: str | Path,
    b: str | Path,
    platform: PlatformModel = "posix_cs",
) -> AliasVerdict:
    """Compare two paths under ``platform`` with honest 4-answer & ``undecided`` output.

    Never uses ``str.casefold()``. Windows uses 1:1 BMP uppercase mapping and
    trailing dot/space stripping without Unicode normalization; macOS uses NFD
    normalization + 1:1 case mapping; ambiguous/table-version-sensitive/unassigned
    or ``..`` pairs return ``AliasVerdict(kind="unknown", relation="undecided")``.
    """
    a_anchor, a_parts = _split_raw(a, platform)
    b_anchor, b_parts = _split_raw(b, platform)

    if a_anchor != b_anchor:
        return AliasVerdict(
            kind="proved",
            relation="disjoint",
            platform=platform,
            assumptions=frozenset({ASSUMPTION_LEXICAL_IDENTITY}),
            detail=f"different anchors: {a_anchor!r} vs {b_anchor!r}",
        )

    if _has_dotdot(a_parts) or _has_dotdot(b_parts):
        return AliasVerdict(
            kind="unknown",
            relation="undecided",
            platform=platform,
            assumptions=frozenset({ASSUMPTION_LEXICAL_IDENTITY}),
            detail="path contains '..'; alias relation undecided without resolution",
        )

    shared = min(len(a_parts), len(b_parts))
    saw_undecided = False
    undecided_reason = ""
    assumptions: set[str] = set()
    any_conditional = False

    if platform == "windows":
        sa, sb = str(a), str(b)
        sa_norm = sa if _win_is_verbatim(sa) else sa.replace("\\", "/")
        sb_norm = sb if _win_is_verbatim(sb) else sb.replace("\\", "/")
        if sa != sa_norm or sb != sb_norm:
            any_conditional = True
            assumptions.add(ASSUMPTION_WIN32_STRIP)
        if (
            not _win_is_verbatim(sa)
            and any(
                p != p.rstrip(" .")
                for p in sa_norm.split("/")
                if p not in ("", ".", "..")
            )
        ) or (
            not _win_is_verbatim(sb)
            and any(
                p != p.rstrip(" .")
                for p in sb_norm.split("/")
                if p not in ("", ".", "..")
            )
        ):
            any_conditional = True
            assumptions.add(ASSUMPTION_WIN32_STRIP)

    for i in range(shared):
        rel, kind, seg_assump, detail = _compare_segments(a_parts[i], b_parts[i], platform)
        assumptions |= seg_assump
        if kind == "conditional":
            any_conditional = True
        if rel == "disjoint":
            return AliasVerdict(
                kind=kind,
                relation="disjoint",
                platform=platform,
                assumptions=frozenset(assumptions),
                detail=f"segment {i}: {detail}",
            )
        if rel == "undecided":
            saw_undecided = True
            undecided_reason = f"segment {i}: {detail}"

    if saw_undecided:
        return AliasVerdict(
            kind="unknown",
            relation="undecided",
            platform=platform,
            assumptions=frozenset(assumptions),
            detail=undecided_reason,
        )

    kind: AnswerKind = "conditional" if any_conditional else "proved"
    if len(a_parts) == len(b_parts):
        return AliasVerdict(
            kind=kind,
            relation="same",
            platform=platform,
            assumptions=frozenset(assumptions),
            detail="all segments match",
        )
    if len(a_parts) < len(b_parts):
        return AliasVerdict(
            kind=kind,
            relation="ancestor",
            platform=platform,
            assumptions=frozenset(assumptions),
            detail="first path is a strict ancestor of second",
        )
    return AliasVerdict(
        kind=kind,
        relation="descendant",
        platform=platform,
        assumptions=frozenset(assumptions),
        detail="first path is a strict descendant of second",
    )


def strictly_below(
    child: str | Path,
    parent: str | Path,
    platform: PlatformModel = "posix_cs",
) -> bool:
    """True when ``child`` is proved/conditionally strictly below ``parent`` (no ``..``)."""
    v = platform_alias_verdict(parent, child, platform)
    return v.relation == "ancestor"


def may_redirect(
    mutated: str | Path,
    base: str | Path,
    platform: PlatformModel = "posix_cs",
) -> bool:
    """True when mutating ``mutated`` could redirect ``base`` (via symlink swap etc.)."""
    v = platform_alias_verdict(mutated, base, platform)
    return v.relation in ("same", "ancestor", "undecided")


def _parent_of(path: str | Path, platform: PlatformModel) -> str | None:
    """Direct lexical parent directory of ``path``, or None for root/``..``."""
    anchor, parts = _split_raw(path, platform)
    if _has_dotdot(parts) or not parts:
        return None
    parent_parts = parts[:-1]
    if not parent_parts:
        return anchor if anchor else "."
    if not anchor:
        return "/".join(parent_parts)
    if anchor.endswith("/"):
        return anchor + "/".join(parent_parts)
    return anchor + "/" + "/".join(parent_parts)


def _ancestors(path: str | Path, platform: PlatformModel) -> list[str]:
    """Strict ancestors of ``path`` from deepest to shallowest."""
    anchor, parts = _split_raw(path, platform)
    if _has_dotdot(parts):
        return []
    out: list[str] = []
    for n in range(len(parts) - 1, -1, -1):
        prefix = parts[:n]
        if not prefix:
            if anchor:
                out.append(anchor)
            elif parts:
                out.append(".")
        elif not anchor:
            out.append("/".join(prefix))
        elif anchor.endswith("/"):
            out.append(anchor + "/".join(prefix))
        else:
            out.append(anchor + "/" + "/".join(prefix))
    return out


def _same_fs(a: Any, b: Any) -> bool:
    return a is b


def _base_assumptions(
    platform: PlatformModel,
    *,
    needs_no_symlink_redirection: bool = False,
    uses_content_or_perm: bool = False,
) -> frozenset[str]:
    items = {
        ASSUMPTION_CLOSED_WORLD,
        ASSUMPTION_DECLARED_EFFECTS,
        ASSUMPTION_LEXICAL_IDENTITY,
        ASSUMPTION_NO_BIND_MOUNT_ALIASING,
    }
    if platform in ("posix_cs", "fsspec"):
        items.add(ASSUMPTION_CASE_SENSITIVE)
    elif platform == "windows":
        items.add(ASSUMPTION_NTFS_UPCASE)
    elif platform in UNICODE_NORM_PLATFORMS:
        items.add(ASSUMPTION_UNICODE_NORM)
        items.add(ASSUMPTION_CASE_1TO1)
    else:
        items.add(ASSUMPTION_CASE_1TO1)
    if needs_no_symlink_redirection and platform in SYMLINK_CAPABLE_PLATFORMS:
        items.add(ASSUMPTION_NO_SYMLINK_REDIRECTION)
    if uses_content_or_perm and platform != "fsspec":
        items.add(ASSUMPTION_NO_HARDLINK_ALIASING)
    return frozenset(items)


# ---------------------------------------------------------------------------
# Same-phase, assumption-free historical evidence entailment
# ---------------------------------------------------------------------------


def entail_exists(ev: Checked[Any, Any] | Confirmed[Any, Any]) -> Any:
    """Weaken ``read`` evidence to ``exists`` in the *same* phase, dropping ``IsFile``."""
    if not isinstance(ev, (Checked, Confirmed)):
        raise TypeError(
            f"entail_exists expects Checked or Confirmed, not {type(ev).__name__}"
        )
    if "read" not in ev.atoms:
        raise ValueError(f"{ev!r} lacks 'read'; cannot entail 'exists'")
    cls = Checked if isinstance(ev, Checked) else Confirmed
    return cls(ev.path, frozenset({"exists"}), epoch=ev.epoch, bases=ev.bases, fs=ev.fs)


def entail_dir(ev: Checked[Any, Any] | Confirmed[Any, Any]) -> Any:
    """Weaken ``list`` evidence to ``exists`` + ``dir`` in the *same* phase, dropping ``IsFile``."""
    if not isinstance(ev, (Checked, Confirmed)):
        raise TypeError(
            f"entail_dir expects Checked or Confirmed, not {type(ev).__name__}"
        )
    if "list" not in ev.atoms:
        raise ValueError(f"{ev!r} lacks 'list'; cannot entail 'exists' and 'dir'")
    cls = Checked if isinstance(ev, Checked) else Confirmed
    return cls(
        ev.path,
        frozenset({"exists", "dir"}),
        epoch=ev.epoch,
        bases=ev.bases,
        fs=ev.fs,
    )


# ---------------------------------------------------------------------------
# Mutation regions
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ExactPath:
    """Single concrete path mutation."""

    path: Path | str
    verbs: frozenset[str] = frozenset({"write"})

    def __post_init__(self) -> None:
        object.__setattr__(self, "path", Path(self.path))
        object.__setattr__(self, "verbs", frozenset(self.verbs))


@dataclass(frozen=True)
class Subtree:
    """Directory and every path lexically beneath it."""

    root: Path | str
    verbs: frozenset[str] = frozenset({"delete"})

    def __post_init__(self) -> None:
        object.__setattr__(self, "root", Path(self.root))
        object.__setattr__(self, "verbs", frozenset(self.verbs))


@dataclass(frozen=True)
class FamilyRegion:
    """Parameterized ``wend.PathExpr`` region bound to ``key_env`` with ``open_params`` free."""

    expr: PathExpr[Any, Any, Any]
    key_env: Mapping[str, Any]
    open_params: frozenset[str] = frozenset()
    verbs: frozenset[str] = frozenset({"create", "write"})

    def __post_init__(self) -> None:
        object.__setattr__(self, "key_env", dict(self.key_env))
        object.__setattr__(self, "open_params", frozenset(self.open_params))
        object.__setattr__(self, "verbs", frozenset(self.verbs))
        bound = self.expr.bind(self.key_env)
        object.__setattr__(self, "_bound", bound)
        object.__setattr__(self, "_prefix", _literal_prefix(bound))

    @property
    def bound_expr(self) -> PathExpr[Any, Any, Any]:
        return getattr(self, "_bound")

    @property
    def literal_prefix(self) -> tuple[str, tuple[str, ...]] | None:
        return getattr(self, "_prefix")


@dataclass(frozen=True)
class ReplaceSweep:
    """Pattern-scoped replacement sweep: revokes all stale beliefs matching the key family."""

    expr: PathExpr[Any, Any, Any]
    key_env: Mapping[str, Any]
    open_params: frozenset[str] = frozenset()
    kept_paths: frozenset[Path] = frozenset()

    def __post_init__(self) -> None:
        object.__setattr__(self, "key_env", dict(self.key_env))
        object.__setattr__(self, "open_params", frozenset(self.open_params))
        object.__setattr__(
            self, "kept_paths", frozenset(Path(p) for p in self.kept_paths)
        )
        bound = self.expr.bind(self.key_env)
        object.__setattr__(self, "_bound", bound)
        object.__setattr__(self, "_prefix", _literal_prefix(bound))

    @property
    def as_family(self) -> FamilyRegion:
        return FamilyRegion(
            self.expr,
            self.key_env,
            self.open_params,
            verbs=frozenset({"create", "write", "delete", "replace"}),
        )


@dataclass(frozen=True)
class MoveRegion:
    """Logical/atomic move or rename from ``src`` to ``dst``."""

    src: ExactPath | Subtree | FamilyRegion
    dst: ExactPath | Subtree | FamilyRegion
    verbs: frozenset[str] = frozenset({"rename", "delete", "create"})

    def __post_init__(self) -> None:
        object.__setattr__(self, "verbs", frozenset(self.verbs))


type MutationRegion = ExactPath | Subtree | FamilyRegion | ReplaceSweep | MoveRegion


def _literal_prefix(expr: PathExpr[Any, Any, Any]) -> tuple[str, tuple[str, ...]] | None:
    """Extract the longest guaranteed literal ``(anchor, segments)`` prefix of ``expr``."""
    pat = expr.pattern
    # Split before the first template hole '{'
    cut = pat.find("{")
    if cut != -1:
        # Keep only segments strictly before the segment containing '{'
        head = pat[:cut]
        slash = head.rfind("/")
        if slash == -1:
            return None
        prefix_str = head[:slash] if slash > 0 else "/"
    else:
        prefix_str = pat
    if not prefix_str:
        return None
    anchor, parts = _split_raw(prefix_str, "posix_cs")
    if _has_dotdot(parts):
        return None
    return anchor, parts


# ---------------------------------------------------------------------------
# Assumption-scoped beliefs & receipts
# ---------------------------------------------------------------------------


class Belief:
    """Immutable, causally versioned belief scoped to a ``CausalLedger``.

    Distinct from historical ``Checked`` / ``Confirmed`` events.
    Constructed directly, it carries no authority in any ledger and its static
    type is ``Belief[Never, Unspecified]``. Exposes no path operations or
    ``__fspath__``.
    """

    __slots__ = (
        "__weakref__",
        "_assumptions",
        "_atoms",
        "_bases",
        "_id",
        "_origin",
        "_path",
        "_platform",
        "_rule",
        "_target",
        "_version",
    )

    def __init__(
        self,
        path: Path,
        atoms: frozenset[str] = frozenset(),
        *,
        origin: Checked[Any, Any] | Confirmed[Any, Any] | None = None,
        target: PathExpr[Any, Any, Any] | None = None,
        version: int | None = None,
        platform: PlatformModel = "posix_cs",
        bases: tuple[Path, ...] = (),
        assumptions: frozenset[str] = frozenset(),
        rule: str = "forged",
    ) -> None:
        object.__setattr__(self, "_id", next(_ID_COUNTER))
        object.__setattr__(self, "_path", Path(path))
        object.__setattr__(self, "_atoms", frozenset(atoms))
        object.__setattr__(self, "_origin", origin)
        object.__setattr__(self, "_target", target)
        object.__setattr__(self, "_version", version)
        object.__setattr__(self, "_platform", platform)
        object.__setattr__(self, "_bases", tuple(Path(b) for b in bases))
        object.__setattr__(self, "_assumptions", frozenset(assumptions))
        object.__setattr__(self, "_rule", rule)

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError("Belief cannot be altered")

    def __delattr__(self, name: str) -> None:
        raise AttributeError("Belief cannot be altered")

    @property
    def id(self) -> int:
        return self._id

    @property
    def path(self) -> Path:
        return self._path

    @property
    def atoms(self) -> frozenset[str]:
        return self._atoms

    @property
    def origin(self) -> Checked[Any, Any] | Confirmed[Any, Any] | None:
        return self._origin

    @property
    def target(self) -> PathExpr[Any, Any, Any] | None:
        return self._target

    @property
    def version(self) -> int | None:
        return self._version

    @property
    def platform(self) -> PlatformModel:
        return self._platform

    @property
    def bases(self) -> tuple[Path, ...]:
        return self._bases

    @property
    def assumptions(self) -> frozenset[str]:
        return self._assumptions

    @property
    def rule(self) -> str:
        return self._rule

    def __repr__(self) -> str:
        return (
            f"Belief({str(self._path)!r}, {sorted(self._atoms)}, "
            f"v={self._version}, rule={self._rule!r})"
        )


@dataclass(frozen=True)
class InvalidationReceipt:
    """Record of what a single mutation event invalidated at version ``version``."""

    version: int
    region: MutationRegion
    revoked_ids: tuple[int, ...]
    reasons: Mapping[int, str]
    answer_kind: AnswerKind = "conditional"
    assumptions: frozenset[str] = frozenset()


# ---------------------------------------------------------------------------
# RegionIndex: prefix-bucketed lookup with wildcard fallback
# ---------------------------------------------------------------------------


class _RegionIndex:
    """Buckets active beliefs by canonical directory path for fast invalidation.

    Any belief with ``..``, ``Under`` bases, or platform-ambiguous segments is
    also indexed in ``_fallback`` (or ``_base_index``) so precision indexing can
    never miss a potential alias.
    """

    def __init__(self, platform: PlatformModel) -> None:
        self.platform = platform
        self._by_id: dict[int, Belief] = {}
        # Maps bucket key (anchor, norm_dir_parts) -> set of belief ids in that dir
        self._by_dir: dict[tuple[str, tuple[str, ...]], set[int]] = {}
        # Maps bucket key -> set of belief ids *strictly at or below* that dir
        self._by_prefix: dict[tuple[str, tuple[str, ...]], set[int]] = {}
        # Beliefs that cannot be safely bucketed by lexical prefix alone
        self._fallback: set[int] = set()
        # Beliefs carrying Under(base) bases
        self._with_bases: set[int] = set()
        # Beliefs carrying non-existence-implying create/write (missing-parent sensitive)
        self._missing_parent_sensitive: set[int] = set()

    def _safe_key(self, path: Path) -> tuple[str, tuple[str, ...]] | None:
        anchor, parts = _split_raw(path, self.platform)
        if _has_dotdot(parts):
            return None
        if not all(_segment_is_bucket_safe(p, self.platform) for p in parts):
            return None
        norm = tuple(_norm_segment_key(p, self.platform) for p in parts)
        return anchor, norm

    def add(self, belief: Belief) -> None:
        bid = belief.id
        self._by_id[bid] = belief
        if belief.bases:
            self._with_bases.add(bid)
        if belief.atoms & NON_EPOCH_TRANSPORTABLE_ATOMS:
            self._missing_parent_sensitive.add(bid)

        key = self._safe_key(belief.path)
        if key is None:
            self._fallback.add(bid)
            return
        anchor, parts = key
        # Belief sits at (anchor, parts); its direct parent is parts[:-1]
        self._by_dir.setdefault((anchor, parts), set()).add(bid)
        for k in range(len(parts) + 1):
            self._by_prefix.setdefault((anchor, parts[:k]), set()).add(bid)

    def remove(self, bid: int) -> None:
        belief = self._by_id.pop(bid, None)
        if belief is None:
            return
        self._fallback.discard(bid)
        self._with_bases.discard(bid)
        self._missing_parent_sensitive.discard(bid)
        key = self._safe_key(belief.path)
        if key is None:
            return
        anchor, parts = key
        s = self._by_dir.get((anchor, parts))
        if s is not None:
            s.discard(bid)
            if not s:
                del self._by_dir[(anchor, parts)]
        for k in range(len(parts) + 1):
            pk = (anchor, parts[:k])
            ps = self._by_prefix.get(pk)
            if ps is not None:
                ps.discard(bid)
                if not ps:
                    del self._by_prefix[pk]

    def candidates_for_path(self, path: Path) -> set[int]:
        """Superset of belief IDs that could be affected by mutating ``path``."""
        cands = set(self._fallback)
        cands |= self._with_bases
        cands |= self._missing_parent_sensitive
        key = self._safe_key(path)
        if key is None:
            return set(self._by_id.keys())
        anchor, parts = key
        # 1. All beliefs at or below `path`
        cands.update(self._by_prefix.get((anchor, parts), ()))
        # 2. All strict ancestors of `path` (for directory snapshots / subtree checks)
        for k in range(len(parts)):
            cands.update(self._by_dir.get((anchor, parts[:k]), ()))
        return cands

    def candidates_for_prefix(
        self, prefix: tuple[str, tuple[str, ...]] | None
    ) -> set[int]:
        if prefix is None:
            return set(self._by_id.keys())
        anchor, raw_parts = prefix
        if not all(_segment_is_bucket_safe(p, self.platform) for p in raw_parts):
            return set(self._by_id.keys())
        norm_parts = tuple(_norm_segment_key(p, self.platform) for p in raw_parts)
        cands = set(self._fallback)
        cands |= self._with_bases
        cands |= self._missing_parent_sensitive
        cands.update(self._by_prefix.get((anchor, norm_parts), ()))
        for k in range(len(norm_parts)):
            cands.update(self._by_dir.get((anchor, norm_parts[:k]), ()))
        return cands


# ---------------------------------------------------------------------------
# Matching a belief against a mutation region
# ---------------------------------------------------------------------------


def _match_family_path(
    region: FamilyRegion,
    target_path: Path,
    platform: PlatformModel,
) -> bool:
    """Return True if ``target_path`` could belong to ``region`` on ``platform``."""
    bound = region.bound_expr
    # 1. Exact wend match on POSIX/fsspec when no '..'
    if platform in ("posix_cs", "fsspec"):
        _, parts = _split_raw(target_path, platform)
        if _has_dotdot(parts):
            return True
        if bound.match(str(target_path)) is not None:
            return True
        # Also check whether target_path is a strict ancestor of the family
        # (for DIR_SNAPSHOT_ATOMS or directory deletion checks, handled by caller).
        return False

    # 2. On case-insensitive / Unicode-normalizing platforms:
    # First check exact match.
    if bound.match(str(target_path)) is not None:
        return True
    # Check normalized prefix: if the literal prefix is disjoint under platform
    # alias rules, we can safely spare the belief!
    prefix = region.literal_prefix
    if prefix is not None:
        p_anchor, p_parts = prefix
        t_anchor, t_parts = _split_raw(target_path, platform)
        if p_anchor != t_anchor:
            return False
        if _has_dotdot(t_parts):
            return True
        # Compare shared prefix segments honestly.
        shared = min(len(p_parts), len(t_parts))
        for i in range(shared):
            rel, _, _, _ = _compare_segments(p_parts[i], t_parts[i], platform)
            if rel == "disjoint":
                return False
        # Otherwise compare remaining pattern segments if free of format holes.
    # Conservative fallback: check segment-by-segment regex against bound.pattern
    return _conservative_family_segment_match(bound, target_path, platform)


def _conservative_family_segment_match(
    bound: PathExpr[Any, Any, Any],
    target_path: Path,
    platform: PlatformModel,
) -> bool:
    """Conservative matcher for case/Unicode-folding platforms.

    Returns ``False`` only when a literal segment at the same position is
    proved/conditionally ``"disjoint"`` under ``_compare_segments``.
    """
    pat_anchor, pat_parts = _split_raw(bound.pattern, platform)
    t_anchor, t_parts = _split_raw(target_path, platform)
    if pat_anchor != t_anchor:
        return False
    if _has_dotdot(t_parts):
        return True
    # If pattern contains a SubPath/ellipsis or arbitrary path param, length may vary.
    if any("..." in p for p in pat_parts):
        return True
    if len(pat_parts) != len(t_parts):
        return False
    for pp, tp in zip(pat_parts, t_parts, strict=True):
        if "{" not in pp and "}" not in pp:
            rel, _, _, _ = _compare_segments(pp, tp, platform)
            if rel == "disjoint":
                return False
        else:
            # Literal prefix/suffix around holes: compare if single hole?
            # Check fixed literal prefix before first '{' and suffix after last '}'
            if pp.count("{") == 1 and pp.count("}") == 1:
                pre, rest = pp.split("{", 1)
                hole, post = rest.split("}", 1)
                # Strip format spec if any (e.g. chunk_{chunk:04d}.parquet)
                if len(tp) < len(pre) + len(post):
                    return False
                if pre:
                    pre_rel, _, _, _ = _compare_segments(pre, tp[: len(pre)], platform)
                    if pre_rel == "disjoint":
                        return False
                if post:
                    post_rel, _, _, _ = _compare_segments(
                        post, tp[len(tp) - len(post) :], platform
                    )
                    if post_rel == "disjoint":
                        return False
                # If hole is an integer literal format without params, bound matched above;
                # wait: for bound.pattern like chunk_3.parquet it has no '{'!
                _ = hole
    return True


def _is_direct_parent(
    parent_path: Path,
    child_path: Path,
    platform: PlatformModel,
) -> bool:
    """True if ``parent_path`` is (or may be) the direct parent dir of ``child_path``."""
    child_parent = _parent_of(child_path, platform)
    if child_parent is None:
        return False
    v = platform_alias_verdict(parent_path, child_parent, platform)
    return v.may_alias


def _is_dir_snapshot_hit_by_region(
    belief: Belief,
    region: ExactPath | Subtree | FamilyRegion,
    platform: PlatformModel,
) -> bool:
    """True if a directory snapshot belief is invalidated by a structural mutation."""
    if not (belief.atoms & DIR_SNAPSHOT_ATOMS):
        return False
    if isinstance(region, ExactPath):
        v = platform_alias_verdict(belief.path, region.path, platform)
        if v.relation == "ancestor":
            # Direct child change invalidates 'listing' / 'empty_dir' / 'keyset_snapshot';
            # any descendant change invalidates 'absent' (creating below absent) and
            # recursive snapshots.
            if "absent" in belief.atoms or "keyset_snapshot" in belief.atoms:
                return True
            if _is_direct_parent(belief.path, region.path, platform):
                return True
        if v.relation == "undecided":
            return True
        return False
    if isinstance(region, Subtree):
        v = platform_alias_verdict(belief.path, region.root, platform)
        return v.may_alias
    # FamilyRegion: invalidate snapshot of any directory that is an ancestor of
    # the family's literal prefix (or matches/undecided).
    if region.literal_prefix is None:
        return True
    p_anchor, p_parts = region.literal_prefix
    b_anchor, b_parts = _split_raw(belief.path, platform)
    if p_anchor != b_anchor or _has_dotdot(b_parts):
        return True
    # Check whether belief.path is an ancestor of or inside the family directory.
    shared = min(len(p_parts), len(b_parts))
    for i in range(shared):
        rel, _, _, _ = _compare_segments(p_parts[i], b_parts[i], platform)
        if rel == "disjoint":
            return False
    return True


def _check_belief_against_atomic_region(
    belief: Belief,
    region: ExactPath | Subtree | FamilyRegion,
    platform: PlatformModel,
    *,
    hardlink_aliases: Mapping[str, frozenset[str]],
    bind_mounts: tuple[tuple[str, str], ...],
    knows_exists: Any,
    may_create_parents: Any,
    move_role: str | None = None,
) -> str | None:
    """Return an invalidation reason string if ``region`` invalidates ``belief``, else None."""
    verbs = region.verbs
    if not (verbs & MUTATING_VERBS):
        return None
    is_structural = bool(verbs & STRUCTURAL_VERBS)
    is_content = bool(verbs & CONTENT_VERBS)

    # 1. Under(base) redirection check
    if belief.bases:
        if isinstance(region, ExactPath):
            for base in belief.bases:
                if may_redirect(region.path, base, platform):
                    return f"base {str(base)!r} may be redirected by {sorted(verbs)} of {str(region.path)!r}"
        elif isinstance(region, Subtree):
            for base in belief.bases:
                if platform_alias_verdict(region.root, base, platform).may_alias:
                    return f"base {str(base)!r} may be redirected by subtree {str(region.root)!r}"
        else:
            # FamilyRegion: check if literal prefix could redirect a base
            if region.literal_prefix is None:
                return f"base redirection possible by unbounded family {region.expr.pattern!r}"
            p_anchor, p_parts = region.literal_prefix
            for base in belief.bases:
                b_anchor, b_parts = _split_raw(base, platform)
                if p_anchor == b_anchor:
                    if _has_dotdot(b_parts):
                        return f"base {str(base)!r} contains '..'"
                    shared = min(len(p_parts), len(b_parts))
                    if all(
                        _compare_segments(p_parts[i], b_parts[i], platform)[0]
                        != "disjoint"
                        for i in range(shared)
                    ):
                        return f"base {str(base)!r} may be redirected by family {region.expr.pattern!r}"

    # 2. Direct path / family / subtree match
    role_tag = f"moved ({move_role}) " if move_role else ""
    if isinstance(region, ExactPath):
        v = platform_alias_verdict(region.path, belief.path, platform)
        if v.relation == "undecided":
            return f"{role_tag}undecided alias ({v.detail}) with {str(region.path)!r}"
        if v.relation == "same":
            return f"{role_tag}{sorted(verbs)} of {str(region.path)!r}"
        if v.relation == "ancestor":
            # Mutating an ancestor dir (delete/rename/chmod) affects descendants.
            if verbs & frozenset({"delete", "rename", "chmod", "replace"}):
                return f"{role_tag}ancestor {str(region.path)!r} mutated ({sorted(verbs)})"
        if v.relation == "descendant":
            # Creating/deleting a child does NOT invalidate dir capability (Listable/Dir/Exists)
            # unless the parent might not exist or belief is a directory snapshot.
            if is_structural and _is_dir_snapshot_hit_by_region(belief, region, platform):
                return (
                    f"{role_tag}directory snapshot invalidated by child {sorted(verbs)} "
                    f"of {str(region.path)!r}"
                )
        # Missing-parent creation sensitivity for create/write
        if (
            (belief.atoms & NON_EPOCH_TRANSPORTABLE_ATOMS)
            and is_structural
            and not knows_exists(canonical_path(belief.path, platform))
        ):
            for missing_anc in may_create_parents(str(region.path)):
                if platform_alias_verdict(missing_anc, belief.path, platform).relation in (
                    "same",
                    "ancestor",
                    "undecided",
                ):
                    return (
                        f"creating {str(region.path)!r} may create missing ancestor "
                        f"{missing_anc!r}"
                    )
        # Explicit known hardlink aliases: content/perm mutations propagate;
        # unlink/rename does NOT drop another link's directory entry!
        if is_content and (belief.atoms & INODE_CONTENT_PERM_ATOMS):
            m_canon = canonical_path(region.path, platform)
            aliases = hardlink_aliases.get(m_canon, frozenset())
            for alias_p in aliases:
                if platform_alias_verdict(alias_p, belief.path, platform).may_alias:
                    return (
                        f"hardlink inode mutation ({sorted(verbs)}) via {str(region.path)!r} "
                        f"affects aliased path {alias_p!r}"
                    )
        # Explicit known bind mounts: ALL mutations propagate across mount roots.
        if bind_mounts:
            for mnt_a, mnt_b in bind_mounts:
                for src_mnt, dst_mnt in ((mnt_a, mnt_b), (mnt_b, mnt_a)):
                    rel_to_mnt = _rewrite_mount(region.path, src_mnt, dst_mnt, platform)
                    if rel_to_mnt is not None:
                        sub_v = platform_alias_verdict(rel_to_mnt, belief.path, platform)
                        if sub_v.relation in ("same", "ancestor", "undecided"):
                            return (
                                f"bind-mount alias {src_mnt!r} <-> {dst_mnt!r}: "
                                f"{sorted(verbs)} of {str(region.path)!r}"
                            )
                        if (
                            sub_v.relation == "descendant"
                            and is_structural
                            and (belief.atoms & DIR_SNAPSHOT_ATOMS)
                        ):
                            return (
                                f"bind-mount snapshot invalidated via {str(region.path)!r}"
                            )
        return None

    if isinstance(region, Subtree):
        v = platform_alias_verdict(region.root, belief.path, platform)
        if v.relation in ("same", "ancestor", "undecided"):
            return f"{role_tag}subtree {sorted(verbs)} of {str(region.root)!r}"
        if v.relation == "descendant" and is_structural:
            if _is_dir_snapshot_hit_by_region(belief, region, platform):
                return f"{role_tag}snapshot invalidated by subtree {str(region.root)!r}"
        if bind_mounts:
            for mnt_a, mnt_b in bind_mounts:
                for src_mnt, dst_mnt in ((mnt_a, mnt_b), (mnt_b, mnt_a)):
                    rewritten = _rewrite_mount(region.root, src_mnt, dst_mnt, platform)
                    if rewritten is not None:
                        sub_v = platform_alias_verdict(rewritten, belief.path, platform)
                        if sub_v.relation in ("same", "ancestor", "undecided"):
                            return (
                                f"bind-mount subtree {src_mnt!r} <-> {dst_mnt!r}: "
                                f"{str(region.root)!r}"
                            )
        return None

    # FamilyRegion
    if (
        belief.target is not None
        and belief.target.params
        and platform in ("posix_cs", "fsspec")
    ):
        # Symbolic check when belief.target still has free parameters.
        rel = relate(region.bound_expr, belief.target, shared=True)
        if rel.disjoint and not hardlink_aliases and not bind_mounts:
            return None
        if rel.same == "always" or rel.inside == "always":
            return f"{role_tag}family {sorted(verbs)} of {region.bound_expr.pattern!r}"
    if _match_family_path(region, belief.path, platform):
        return f"{role_tag}family {sorted(verbs)} matching {region.bound_expr.pattern!r}"
    if is_content and (belief.atoms & INODE_CONTENT_PERM_ATOMS) and hardlink_aliases:
        b_canon = canonical_path(belief.path, platform)
        for alias_p in hardlink_aliases.get(b_canon, frozenset()):
            if _match_family_path(region, Path(alias_p), platform):
                return (
                    f"{role_tag}hardlink alias {alias_p!r} matched family "
                    f"{region.bound_expr.pattern!r}"
                )
    if bind_mounts:
        for mnt_a, mnt_b in bind_mounts:
            for src_mnt, dst_mnt in ((mnt_a, mnt_b), (mnt_b, mnt_a)):
                rewritten = _rewrite_mount(belief.path, src_mnt, dst_mnt, platform)
                if rewritten is not None and _match_family_path(
                    region, rewritten, platform
                ):
                    return (
                        f"{role_tag}bind-mount alias {src_mnt!r} <-> {dst_mnt!r} "
                        f"matched family {region.bound_expr.pattern!r}"
                    )
    if is_structural and (belief.atoms & DIR_SNAPSHOT_ATOMS):
        if _is_dir_snapshot_hit_by_region(belief, region, platform):
            return (
                f"{role_tag}directory snapshot invalidated by family "
                f"{region.bound_expr.pattern!r}"
            )
    return None


def _rewrite_mount(
    path: Path | str,
    src_mnt: str,
    dst_mnt: str,
    platform: PlatformModel,
) -> Path | None:
    """If ``path`` is at or below ``src_mnt``, return its corresponding path under ``dst_mnt``."""
    v = platform_alias_verdict(src_mnt, path, platform)
    if v.relation == "same":
        return Path(dst_mnt)
    if v.relation != "ancestor":
        return None
    _, s_parts = _split_raw(src_mnt, platform)
    _, p_parts = _split_raw(path, platform)
    tail = p_parts[len(s_parts) :]
    d_anchor, d_parts = _split_raw(dst_mnt, platform)
    joined = d_parts + tail
    if not d_anchor:
        return Path("/".join(joined))
    if d_anchor.endswith("/"):
        return Path(d_anchor + "/".join(joined))
    return Path(d_anchor + "/" + "/".join(joined))


# ---------------------------------------------------------------------------
# CausalLedger
# ---------------------------------------------------------------------------


class CausalLedger:
    """Causally versioned belief ledger with permanent tombstones and region invalidation.

    Every mutation advances ``version`` monotonically (1, 2, 3, ...).
    Epochless ``Checked`` / ``Confirmed`` events cannot be recorded silently:
    they require an explicit ``CausalBracket`` whose window is checked against
    the mutation log.
    """

    def __init__(
        self,
        *,
        fs: Any = None,
        platform: PlatformModel = "posix_cs",
        use_index: bool = True,
    ) -> None:
        if platform not in PLATFORMS:
            raise ValueError(f"unknown platform model: {platform!r}")
        self.fs = fs
        self.platform: PlatformModel = platform
        self.use_index = use_index
        self.version: int = 0
        self._active: dict[int, Belief] = {}
        self._index = _RegionIndex(platform)
        self._tombstones: dict[int, str] = {}
        self._mutations: list[tuple[int, MutationRegion]] = []
        self._hardlinks: dict[str, set[str]] = {}
        self._bind_mounts: list[tuple[str, str]] = []

    def advance_version(self) -> int:
        self.version += 1
        return self.version

    # -- optional declared alias topology (for testing/modeling) -----------

    def register_hardlink(self, path_a: Path | str, path_b: Path | str) -> None:
        """Declare that ``path_a`` and ``path_b`` share an inode (hard links)."""
        ca = canonical_path(path_a, self.platform)
        cb = canonical_path(path_b, self.platform)
        self._hardlinks.setdefault(ca, set()).add(cb)
        self._hardlinks.setdefault(cb, set()).add(ca)

    def register_bind_mount(self, mount_a: Path | str, mount_b: Path | str) -> None:
        """Declare that ``mount_a`` and ``mount_b`` alias the same directory tree."""
        self._bind_mounts.append((str(mount_a), str(mount_b)))

    # -- queries -----------------------------------------------------------

    def is_valid(self, belief: Belief) -> bool:
        """True iff ``belief`` is active in this ledger and not tombstoned."""
        return (
            belief.id in self._active
            and belief.id not in self._tombstones
            and self._active[belief.id] is belief
        )

    def invalidation_reason(self, belief: Belief) -> str | None:
        if belief.id in self._tombstones:
            return self._tombstones[belief.id]
        if belief.id not in self._active:
            return "belief was never minted by this ledger"
        return None

    def active_beliefs(self) -> tuple[Belief, ...]:
        """Deterministic snapshot of currently valid beliefs ordered by ID."""
        return tuple(self._active[k] for k in sorted(self._active))

    def _check_fs(self, fs: Any, what: str) -> None:
        if not _same_fs(fs, self.fs):
            raise ForeignBeliefError(
                f"filesystem mismatch for {what}: ledger={self.fs!r}, got={fs!r}"
            )

    def _knows_exists(self, canon: str) -> bool:
        for b in self._active.values():
            if (b.atoms & EXISTENCE_IMPLYING_ATOMS) and canonical_path(
                b.path, self.platform
            ) == canon:
                return True
        return False

    def _may_create_parents(self, path_str: str) -> list[str]:
        out: list[str] = []
        for anc in _ancestors(path_str, self.platform):
            if self._knows_exists(canonical_path(anc, self.platform)):
                break
            out.append(anc)
        return out

    def _expand_atomic(
        self, region: MutationRegion
    ) -> list[tuple[ExactPath | Subtree | FamilyRegion, str | None]]:
        if isinstance(region, MoveRegion):
            return [(region.src, "source"), (region.dst, "dest")]
        if isinstance(region, ReplaceSweep):
            return [(region.as_family, None)]
        return [(region, None)]

    def _check_not_stale_since(
        self,
        path: Path,
        since_version: int,
        bases: tuple[Path, ...],
        atoms: frozenset[str],
        target: PathExpr[Any, Any, Any] | None = None,
    ) -> None:
        """Reject evidence if any mutation at ``mv > since_version`` could affect it."""
        probe = Belief(
            path,
            atoms,
            target=target,
            version=since_version,
            platform=self.platform,
            bases=bases,
            rule="probe",
        )
        hl_map = {k: frozenset(v) for k, v in self._hardlinks.items()}
        bm = tuple(self._bind_mounts)
        for m_ver, m_reg in self._mutations:
            if m_ver <= since_version:
                continue
            for atomic, role in self._expand_atomic(m_reg):
                reason = _check_belief_against_atomic_region(
                    probe,
                    atomic,
                    self.platform,
                    hardlink_aliases=hl_map,
                    bind_mounts=bm,
                    knows_exists=self._knows_exists,
                    may_create_parents=self._may_create_parents,
                    move_role=role,
                )
                if reason is not None:
                    raise StaleEvidenceError(
                        f"stale evidence for {str(path)!r} observed after v={since_version}: "
                        f"conflicted with v={m_ver} ({reason})"
                    )

    def _mint(
        self,
        *,
        path: Path,
        atoms: frozenset[str],
        origin: Checked[Any, Any] | Confirmed[Any, Any],
        target: PathExpr[Any, Any, Any] | None,
        version: int,
        bases: tuple[Path, ...],
        assumptions: frozenset[str],
        rule: str,
    ) -> Belief:
        b = Belief(
            path,
            atoms,
            origin=origin,
            target=target,
            version=version,
            platform=self.platform,
            bases=bases,
            assumptions=assumptions,
            rule=rule,
        )
        self._active[b.id] = b
        self._index.add(b)
        return b

    # -- causal bracketing -------------------------------------------------

    @contextmanager
    def bracket(self) -> Iterator[ObservationWindow]:
        """Open a causal observation window around filesystem check calls."""
        window = ObservationWindow(self, self.version)
        try:
            yield window
        finally:
            window._close()

    def current_bracket(self, after_version: int) -> CausalBracket:
        """Close a bracket starting at ``after_version`` at the ledger's current version."""
        return CausalBracket(after_version, self.version)

    # -- recording historical evidence -------------------------------------

    def record(
        self,
        ev: Checked[Any, Any] | Confirmed[Any, Any],
        *,
        bracket: CausalBracket | None = None,
        target: PathExpr[Any, Any, Any] | None = None,
        atoms: frozenset[str] | None = None,
    ) -> Belief:
        """Record historical ``Checked`` or ``Confirmed`` evidence as a ``Belief``.

        **PR #165 Fix**: Epochless evidence (``ev.epoch is None``) is REJECTED
        with ``UnorderedEvidenceError`` unless an explicit ``bracket`` is
        supplied. Even with a bracket, any overlapping mutation at
        ``mv > bracket.after_version`` raises ``StaleEvidenceError``.
        """
        if not isinstance(ev, (Checked, Confirmed)):
            raise TypeError(
                f"record expects Checked or Confirmed, not {type(ev).__name__}"
            )
        self._check_fs(ev.fs, repr(ev))

        if atoms is None:
            selected = ev.atoms
        else:
            missing = atoms - ev.atoms
            if missing:
                raise ValueError(
                    f"cannot record atoms {sorted(missing)} not present in {ev!r}"
                )
            selected = frozenset(atoms)

        if ev.epoch is None:
            if bracket is None:
                raise UnorderedEvidenceError(
                    f"cannot record epochless evidence for {str(ev.path)!r} without a "
                    "CausalBracket (unordered with respect to ledger mutations)"
                )
            if bracket.before_version > self.version:
                raise StaleEvidenceError(
                    f"bracket before_version={bracket.before_version} exceeds "
                    f"ledger version={self.version}"
                )
            self._check_not_stale_since(
                ev.path, bracket.after_version, ev.bases, selected, target=target
            )
            obs_version = bracket.after_version
        else:
            self._check_not_stale_since(
                ev.path, ev.epoch, ev.bases, selected, target=target
            )
            obs_version = ev.epoch

        assumptions = _base_assumptions(
            self.platform,
            needs_no_symlink_redirection=bool(ev.bases),
            uses_content_or_perm=bool(selected & INODE_CONTENT_PERM_ATOMS),
        )
        return self._mint(
            path=ev.path,
            atoms=selected,
            origin=ev,
            target=target,
            version=obs_version,
            bases=ev.bases,
            assumptions=assumptions,
            rule="direct",
        )

    def observe(
        self,
        expr: PathExpr[Any, Any, Any],
        env: Mapping[str, Any] | None = None,
        *,
        phase: Literal["requires", "ensures"] = "requires",
    ) -> Belief:
        """Check ``expr`` inside a causal bracket and immediately record a ``Belief``."""
        start = self.version
        bindings = env or {}
        if phase == "requires":
            ev: Checked[Any, Any] | Confirmed[Any, Any] = expr.checked(
                bindings, fs=self.fs
            )
        else:
            ev = expr.confirmed(bindings, fs=self.fs)
        brk = CausalBracket(start, self.version)
        return self.record(ev, bracket=brk, target=expr)

    # -- recording directory snapshot beliefs (non-core atoms) -------------

    def record_snapshot(
        self,
        dir_path: Path | str,
        atoms: frozenset[str],
        *,
        bracket: CausalBracket,
        target: PathExpr[Any, Any, Any] | None = None,
    ) -> Belief:
        """Record a directory snapshot belief (``listing``, ``empty_dir``, ``keyset_snapshot``)."""
        if bracket.before_version > self.version:
            raise StaleEvidenceError(
                f"bracket before_version={bracket.before_version} exceeds "
                f"ledger version={self.version}"
            )
        p = Path(dir_path)
        self._check_not_stale_since(p, bracket.after_version, (), atoms, target=target)
        origin = Confirmed(p, frozenset(atoms), epoch=bracket.after_version, fs=self.fs)
        assumptions = _base_assumptions(
            self.platform,
            needs_no_symlink_redirection=True,
            uses_content_or_perm=bool(atoms & INODE_CONTENT_PERM_ATOMS),
        )
        return self._mint(
            path=p,
            atoms=frozenset(atoms),
            origin=origin,
            target=target,
            version=bracket.after_version,
            bases=(),
            assumptions=assumptions,
            rule="dir_snapshot",
        )

    # -- structural derivation ---------------------------------------------

    def _resolve_valid(self, belief: Belief) -> Belief:
        if not isinstance(belief, Belief):
            raise TypeError(f"expected Belief, not {type(belief).__name__}")
        if belief.platform != self.platform:
            raise ForeignBeliefError(
                f"platform mismatch: ledger={self.platform!r}, belief={belief.platform!r}"
            )
        if not self.is_valid(belief):
            raise StaleEvidenceError(
                f"belief is not valid in this ledger: {self.invalidation_reason(belief)}"
            )
        return belief

    def derive_ancestor_dir(
        self,
        source: Belief,
        ancestor: Path | str | PathExpr[Any, Any, Any],
        *,
        env: Mapping[str, Any] | None = None,
    ) -> Belief:
        """Derive ``Belief({'exists', 'dir'})`` for a strict lexical ancestor."""
        src = self._resolve_valid(source)
        if not (src.atoms & EXISTENCE_IMPLYING_ATOMS):
            raise ValueError(
                f"cannot derive ancestor dir from {sorted(src.atoms)}"
            )
        anc_path = Path(ancestor.render(env or {})) if isinstance(ancestor, PathExpr) else Path(ancestor)
        anc_expr = ancestor if isinstance(ancestor, PathExpr) else None
        if not strictly_below(src.path, anc_path, self.platform):
            raise ValueError(
                f"{str(src.path)!r} is not strictly below {str(anc_path)!r} on {self.platform!r}"
            )
        assert src.origin is not None
        assert src.version is not None
        return self._mint(
            path=anc_path,
            atoms=frozenset({"exists", "dir"}),
            origin=src.origin,
            target=anc_expr,
            version=src.version,
            bases=src.bases,
            assumptions=src.assumptions | {ASSUMPTION_NO_SYMLINK_REDIRECTION},
            rule="ancestor_dir",
        )

    # -- mutation / region invalidation ------------------------------------

    def apply_mutation(
        self,
        region: MutationRegion,
        *,
        fs: Any = _UNSET,
    ) -> InvalidationReceipt:
        """Apply ``region`` mutation, advancing ``version`` and permanently tombstoning hits."""
        if fs is not _UNSET:
            self._check_fs(fs, repr(region))
        self.version += 1
        cur_ver = self.version
        self._mutations.append((cur_ver, region))

        hl_map = {k: frozenset(v) for k, v in self._hardlinks.items()}
        bm = tuple(self._bind_mounts)

        # Gather candidate belief IDs (indexed or full linear scan).
        atomics = self._expand_atomic(region)
        if self.use_index and not hl_map and not bm:
            cand_ids: set[int] = set()
            for atomic, _ in atomics:
                if isinstance(atomic, ExactPath):
                    cand_ids |= self._index.candidates_for_path(Path(atomic.path))
                elif isinstance(atomic, Subtree):
                    cand_ids |= self._index.candidates_for_path(Path(atomic.root))
                else:
                    cand_ids |= self._index.candidates_for_prefix(atomic.literal_prefix)
        else:
            cand_ids = set(self._active.keys())

        revoked: list[int] = []
        reasons: dict[int, str] = {}
        for bid in sorted(cand_ids):
            belief = self._active.get(bid)
            if belief is None:
                continue
            for atomic, role in atomics:
                reason = _check_belief_against_atomic_region(
                    belief,
                    atomic,
                    self.platform,
                    hardlink_aliases=hl_map,
                    bind_mounts=bm,
                    knows_exists=self._knows_exists,
                    may_create_parents=self._may_create_parents,
                    move_role=role,
                )
                if reason is not None:
                    full_reason = f"v={cur_ver}: {reason}"
                    revoked.append(bid)
                    reasons[bid] = full_reason
                    break

        for bid in revoked:
            self._active.pop(bid, None)
            self._index.remove(bid)
            self._tombstones[bid] = reasons[bid]

        return InvalidationReceipt(
            version=cur_ver,
            region=region,
            revoked_ids=tuple(revoked),
            reasons=reasons,
            answer_kind="conditional",
            assumptions=_base_assumptions(self.platform),
        )

    def mutate(
        self,
        path: Path | str,
        verbs: Iterable[str] = ("write",),
        *,
        fs: Any = _UNSET,
    ) -> InvalidationReceipt:
        """Convenience wrapper for ``apply_mutation(ExactPath(...))``."""
        return self.apply_mutation(ExactPath(path, frozenset(verbs)), fs=fs)

    def move(
        self,
        src: Path | str | Subtree | FamilyRegion,
        dst: Path | str | Subtree | FamilyRegion,
    ) -> InvalidationReceipt:
        """Apply a ``MoveRegion``, permanently revoking ``src`` (never revived) and ``dst``."""
        src_r = src if isinstance(src, (ExactPath, Subtree, FamilyRegion)) else ExactPath(src, frozenset({"delete", "rename"}))
        dst_r = dst if isinstance(dst, (ExactPath, Subtree, FamilyRegion)) else ExactPath(dst, frozenset({"create", "write", "rename"}))
        return self.apply_mutation(MoveRegion(src_r, dst_r))

    def replace_sweep(
        self,
        expr: PathExpr[Any, Any, Any],
        key_env: Mapping[str, Any],
        *,
        open_params: Iterable[str] = (),
        kept_paths: Iterable[Path | str] = (),
    ) -> InvalidationReceipt:
        """Apply a pattern-scoped ``ReplaceSweep`` revoking only the owning key's family."""
        return self.apply_mutation(
            ReplaceSweep(
                expr,
                key_env,
                frozenset(open_params),
                frozenset(Path(p) for p in kept_paths),
            )
        )

    # -- step execution with crash/partial-write invalidation --------------

    @contextmanager
    def run_step(
        self,
        step: Step,
        env: Mapping[str, Any] | None = None,
    ) -> Iterator[dict[str, Belief]]:
        """Run a ``Step`` with strict causal bracketing and ``finally`` invalidation.

        Even if the body raises mid-write (partial-write crash), every port with
        mutating declared verbs is invalidated in ``finally`` so no stale belief
        survives.
        """
        bindings = env or {}
        start = self.version
        rendered: dict[str, str] = {}
        entry_beliefs: dict[str, Belief] = {}

        for name, expr in step.paths.items():
            raw = expr.checked(bindings, fs=self.fs)
            rendered[name] = str(raw.path)
            entry_beliefs[name] = self.record(
                raw,
                bracket=CausalBracket(start, self.version),
                target=expr,
            )

        try:
            yield entry_beliefs
        finally:
            for name, expr in step.paths.items():
                verbs = expr.declares.verbs
                if verbs & MUTATING_VERBS:
                    self.mutate(rendered[name], verbs)


__all__ = [
    "ASSUMPTION_CASE_1TO1",
    "ASSUMPTION_CASE_SENSITIVE",
    "ASSUMPTION_CLOSED_WORLD",
    "ASSUMPTION_DECLARED_EFFECTS",
    "ASSUMPTION_LEXICAL_IDENTITY",
    "ASSUMPTION_NO_BIND_MOUNT_ALIASING",
    "ASSUMPTION_NO_EXTERNAL_UNORDERED_WRITER",
    "ASSUMPTION_NO_HARDLINK_ALIASING",
    "ASSUMPTION_NO_SYMLINK_REDIRECTION",
    "ASSUMPTION_NTFS_UPCASE",
    "ASSUMPTION_UNICODE_NORM",
    "ASSUMPTION_UNICODE_TABLE_VER",
    "ASSUMPTION_WIN32_STRIP",
    "CASE_INSENSITIVE_PLATFORMS",
    "CONTENT_VERBS",
    "DIR_CAPABILITY_ATOMS",
    "DIR_SNAPSHOT_ATOMS",
    "EXISTENCE_IMPLYING_ATOMS",
    "INODE_CONTENT_PERM_ATOMS",
    "MUTATING_VERBS",
    "NAME_ONLY_ATOMS",
    "NON_EPOCH_TRANSPORTABLE_ATOMS",
    "PLATFORMS",
    "STRUCTURAL_VERBS",
    "SYMLINK_CAPABLE_PLATFORMS",
    "UNICODE_NORM_PLATFORMS",
    "AliasRelation",
    "AliasVerdict",
    "AnswerKind",
    "Belief",
    "CausalBracket",
    "CausalLedger",
    "ExactPath",
    "FamilyRegion",
    "ForeignBeliefError",
    "InvalidationError",
    "InvalidationReceipt",
    "MoveRegion",
    "MutationRegion",
    "ObservationWindow",
    "PlatformModel",
    "ReplaceSweep",
    "StaleEvidenceError",
    "Subtree",
    "UnorderedEvidenceError",
    "canonical_path",
    "entail_dir",
    "entail_exists",
    "may_redirect",
    "platform_alias_verdict",
    "strictly_below",
    "win_reserved_device",
]

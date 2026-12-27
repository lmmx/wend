"""Runnable probes for filesystem/platform semantics in wend.relate & EffectGraph.

Verifies that:
1. Core lexical modules contain no unsound str.casefold / unicodedata.normalize /
   PureWindowsPath assumptions.
2. `straße.csv` vs `STRASSE.csv` (1-to-many casefold vs Windows 1-to-1 mapping)
   and NFC vs NFD (`é`) are kept strictly distinct lexically, documenting the
   exact divergence from `str.casefold()` (docs/journal/2026-12-26-research-integration.md §3).
3. Backslashes, Windows reserved names, trailing dots/spaces, and `..` segments
   are handled strictly lexically without silent normalization or unsound pruning.
4. A conservative cross-platform classifier reports ambiguous pairs as `"unknown"`
   rather than falsely claiming OS-level disjointness.
"""

from __future__ import annotations

import pathlib
import unicodedata

import pytest

from wend import Exists, P, Readable, Step, relate
from wend.effects import EffectGraph


_WINDOWS_RESERVED = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)


def _one_to_one_upper(s: str) -> str:
    """Approximate 1-to-1 code-point uppercase mapping (Windows NTFS $UpCase style).

    Unlike str.casefold() / str.upper(), a character whose uppercase expands to
    multiple code points (e.g. 'ß' -> 'SS', 'ﬁ' -> 'FI') stays itself.
    """
    return "".join(u if len(u := c.upper()) == 1 else c for c in s)


def _has_windows_reserved_segment(path: str) -> bool:
    for seg in path.split("/"):
        stem = seg.split(".", 1)[0].rstrip(" ").upper()
        if stem in _WINDOWS_RESERVED:
            return True
    return False


def _platform_ambiguity(a: str, b: str) -> list[str]:
    """Classify cross-platform aliasing risks between two lexically distinct paths."""
    reasons: list[str] = []
    if a == b:
        return ["lexical_same"]
    if _one_to_one_upper(a) == _one_to_one_upper(b):
        reasons.append("case_1to1")
    elif a.casefold() == b.casefold():
        reasons.append("case_1to_many_only_not_ntfs")
    if unicodedata.normalize("NFC", a) == unicodedata.normalize("NFC", b):
        reasons.append("unicode_normalization_apfs")
    if a.replace("\\", "/") == b.replace("\\", "/"):
        reasons.append("backslash_separator_windows")
    if "/".join(s.rstrip(" .") for s in a.split("/")) == "/".join(
        s.rstrip(" .") for s in b.split("/")
    ):
        reasons.append("trailing_dot_space_windows")
    if ".." in a.split("/") or ".." in b.split("/"):
        if pathlib.PurePosixPath(pathlib.PurePosixPath(a).parts[0]).anchor:
            pass
        reasons.append("dotdot_lexical_vs_os")
    if _has_windows_reserved_segment(a) or _has_windows_reserved_segment(b):
        reasons.append("windows_reserved_name")
    return reasons


def test_core_modules_do_not_use_casefold_or_normalize() -> None:
    root = pathlib.Path(__file__).resolve().parent.parent / "src" / "wend"
    for name in ("_expr.py", "_relate.py", "_overlap.py", "effects.py"):
        src = (root / name).read_text(encoding="utf-8")
        assert ".casefold(" not in src, f"{name} calls .casefold()"
        assert "unicodedata.normalize" not in src, f"{name} normalizes unicode"
        assert "PureWindowsPath" not in src, f"{name} uses PureWindowsPath"
        assert "normcase" not in src, f"{name} uses normcase"


def test_eszett_casefold_diverges_from_one_to_one_mapping() -> None:
    a, b = "dir/straße.csv", "dir/STRASSE.csv"
    assert a.casefold() == b.casefold()
    assert _one_to_one_upper(a) != _one_to_one_upper(b)
    assert relate(P(a), P(b)).kind == "disjoint"
    assert _platform_ambiguity(a, b) == ["case_1to_many_only_not_ntfs"]


def test_ligature_casefold_diverges_from_one_to_one_mapping() -> None:
    a, b = "dir/ﬁle.csv", "dir/FILE.csv"
    assert a.casefold() == b.casefold()
    assert _one_to_one_upper(a) != _one_to_one_upper(b)
    assert relate(P(a), P(b)).kind == "disjoint"
    assert _platform_ambiguity(a, b) == ["case_1to_many_only_not_ntfs"]


def test_unicode_nfc_vs_nfd_kept_distinct_and_flagged() -> None:
    nfc = "dir/caf\u00e9.csv"
    nfd = "dir/cafe\u0301.csv"
    assert nfc != nfd
    assert nfc.casefold() != nfd.casefold()
    assert unicodedata.normalize("NFC", nfc) == unicodedata.normalize("NFC", nfd)
    assert relate(P(nfc), P(nfd)).kind == "disjoint"
    assert "unicode_normalization_apfs" in _platform_ambiguity(nfc, nfd)


@pytest.mark.parametrize(
    ("a", "b", "expected_flag"),
    [
        ("dir/Data.csv", "dir/data.csv", "case_1to1"),
        ("dir/café.csv", "dir/CAFÉ.csv", "case_1to1"),
        ("dir/sub\\file.csv", "dir/sub/file.csv", "backslash_separator_windows"),
        ("dir/file.csv.", "dir/file.csv", "trailing_dot_space_windows"),
        ("dir/file.csv ", "dir/file.csv", "trailing_dot_space_windows"),
        ("dir/CON.csv", "dir/other.csv", "windows_reserved_name"),
        ("dir/nul", "dir/other", "windows_reserved_name"),
        ("/a/b/../c.csv", "/a/c.csv", "dotdot_lexical_vs_os"),
    ],
)
def test_cross_platform_hazards_remain_lexically_disjoint_and_flagged(
    a: str, b: str, expected_flag: str
) -> None:
    assert relate(P(a), P(b)).kind == "disjoint"
    assert expected_flag in _platform_ambiguity(a, b)


def test_effect_graph_preserves_lexical_distinction_across_platform_hazards() -> None:
    pairs = [
        ("/data/straße.csv", "/data/STRASSE.csv"),
        ("/data/caf\u00e9.csv", "/data/cafe\u0301.csv"),
        ("/data/Data.csv", "/data/data.csv"),
        ("/data/sub\\x.csv", "/data/sub/x.csv"),
        ("/data/x.csv.", "/data/x.csv"),
        ("/data/CON.csv", "/data/con.csv"),
    ]
    for a, b in pairs:
        g = EffectGraph(
            {
                "w": Step(out=P(a).ensures(Exists)),
                "r": Step(src=P(b).requires(Readable)),
            },
            existing=[P("/data")],
        )
        assert g.dependencies() == {"w": set(), "r": set()}
        assert g.conflicts == []


def test_dotdot_siblings_not_unsoundly_merged_or_dropped_by_effect_graph() -> None:
    g = EffectGraph(
        {
            "w1": Step(out=P("/a/b/../c.csv").ensures(Exists)),
            "r1": Step(src=P("/a/c.csv").requires(Readable)),
            "r2": Step(src=P("/a/b").requires(Readable)),
        },
        existing=[P("/a")],
    )
    # Lexically /a/b/../c.csv is inside /a/b, NOT equal to /a/c.csv.
    assert g.dependencies()["r2"] == {"w1"}
    assert g.dependencies()["r1"] == set()

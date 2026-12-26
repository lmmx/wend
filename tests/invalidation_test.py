"""Tests, counterexamples, independent small-world operational model, and
deterministic mutation suite for ``wend._experimental.invalidation``.
"""

from __future__ import annotations

import ast
import random
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from wend import (
    Creatable,
    Exists,
    File,
    P,
    Param,
    Readable,
    Segment,
    Step,
    T,
)
from wend._experimental import invalidation as inv
from wend._experimental.invalidation import (
    ASSUMPTION_CASE_1TO1,
    ASSUMPTION_NTFS_UPCASE,
    ASSUMPTION_UNICODE_NORM,
    ASSUMPTION_UNICODE_TABLE_VER,
    ASSUMPTION_WIN32_STRIP,
    Belief,
    CausalBracket,
    CausalLedger,
    FamilyRegion,
    ForeignBeliefError,
    MoveRegion,
    PlatformModel,
    ReplaceSweep,
    StaleEvidenceError,
    Subtree,
    UnorderedEvidenceError,
    canonical_path,
    entail_dir,
    entail_exists,
    may_redirect,
    platform_alias_verdict,
    strictly_below,
    win_reserved_device,
)
from wend._kinds import Checked, Confirmed


# ---------------------------------------------------------------------------
# Helpers: independent small-world inode/dentry operational model
# (ZERO calls to invalidation.py rules inside this simulator!)
# ---------------------------------------------------------------------------


@dataclass
class _Inode:
    ino: int
    kind: str  # "file" | "dir" | "symlink"
    mode: int = 0o755
    content: bytes = b""
    target: str = ""  # for symlink
    entries: dict[str, int] = field(default_factory=dict)  # for dir
    link_count: int = 0


class SmallWorldFS:
    """Independent in-memory inode/dentry filesystem for testing invalidation.

    Models inodes, dentries, hard links, symlinks, bind mounts, Windows 1:1
    $UpCase + trailing dot/space + backslash rules, and macOS NFD normalization
    without importing or calling any rule from ``wend._experimental.invalidation``.
    """

    def __init__(self, platform: str = "posix_cs") -> None:
        self.platform = platform
        self._next_ino = 1
        self._inodes: dict[int, _Inode] = {}
        self.root_ino = self._alloc_inode("dir", mode=0o755)
        self._inodes[self.root_ino].link_count = 1
        # Bind mounts: list of (mount_path_parts, target_dir_ino)
        self._mounts: list[tuple[tuple[str, ...], int]] = []

    def _alloc_inode(
        self, kind: str, *, mode: int = 0o644, content: bytes = b"", target: str = ""
    ) -> int:
        ino = self._next_ino
        self._next_ino += 1
        if kind == "dir":
            mode = 0o755
        self._inodes[ino] = _Inode(
            ino=ino, kind=kind, mode=mode, content=content, target=target
        )
        return ino

    def _norm_key(self, seg: str) -> str:
        if self.platform == "posix_cs":
            return seg
        if self.platform == "windows":
            s = seg.rstrip(" .") if seg not in (".", "..") else seg
            return "".join(c.upper() if len(c.upper()) == 1 else c for c in s)
        if self.platform in ("macos_apfs_ci", "macos_hfs_plus"):
            nfd = unicodedata.normalize("NFD", seg)
            return "".join(c.upper() if len(c.upper()) == 1 else c for c in nfd)
        return "".join(c.upper() if len(c.upper()) == 1 else c for c in seg)

    def _split(self, path: str) -> list[str]:
        s = path.replace("\\", "/") if self.platform == "windows" else path
        parts = [p for p in s.split("/") if p and p != "."]
        if self.platform == "windows":
            parts = [p.rstrip(" .") if p not in (".", "..") else p for p in parts]
        return parts

    def _lookup_entry(self, dir_ino: int, name: str) -> tuple[str, int] | None:
        key = self._norm_key(name)
        dir_node = self._inodes[dir_ino]
        for stored_name, child_ino in dir_node.entries.items():
            if self._norm_key(stored_name) == key:
                return stored_name, child_ino
        return None

    def _walk(
        self, path: str, *, follow_last: bool = True, max_links: int = 16
    ) -> tuple[int, str, int | None]:
        """Return (parent_dir_ino, leaf_name, target_ino_or_None)."""
        parts = self._split(path)
        if not parts:
            return self.root_ino, "", self.root_ino
        cur_ino = self.root_ino
        i = 0
        hops = 0
        # Apply longest matching bind mount prefix
        mount_match: tuple[int, int] | None = None
        for mparts, m_ino in self._mounts:
            if len(parts) >= len(mparts) and all(
                self._norm_key(parts[k]) == self._norm_key(mparts[k])
                for k in range(len(mparts))
            ):
                if mount_match is None or len(mparts) > mount_match[0]:
                    mount_match = (len(mparts), m_ino)
        if mount_match is not None:
            i, cur_ino = mount_match
            if i == len(parts):
                return cur_ino, "", cur_ino

        while i < len(parts):
            seg = parts[i]
            is_last = i == len(parts) - 1
            hit = self._lookup_entry(cur_ino, seg)
            if hit is None:
                if is_last:
                    return cur_ino, seg, None
                raise FileNotFoundError(path)
            _, child_ino = hit
            node = self._inodes[child_ino]
            if node.kind == "symlink" and (not is_last or follow_last):
                hops += 1
                if hops > max_links:
                    raise OSError("too many symlinks")
                t_parts = self._split(node.target)
                parts = t_parts + parts[i + 1 :]
                cur_ino = self.root_ino
                i = 0
                continue
            if is_last:
                return cur_ino, seg, child_ino
            if node.kind != "dir":
                raise NotADirectoryError(path)
            cur_ino = child_ino
            i += 1
        return cur_ino, "", cur_ino

    def mkdir(self, path: str, *, parents: bool = True) -> None:
        parts = self._split(path)
        cur = self.root_ino
        for idx, seg in enumerate(parts):
            hit = self._lookup_entry(cur, seg)
            if hit is None:
                if not parents and idx < len(parts) - 1:
                    raise FileNotFoundError(path)
                ino = self._alloc_inode("dir", mode=0o755)
                self._inodes[cur].entries[seg] = ino
                self._inodes[ino].link_count += 1
                cur = ino
            else:
                cur = hit[1]

    def write_file(self, path: str, data: bytes, *, in_place: bool = True) -> None:
        parts = self._split(path)
        if len(parts) > 1:
            self.mkdir("/" + "/".join(parts[:-1]), parents=True)
        parent, leaf, ino = self._walk(path, follow_last=True)
        if ino is None:
            new_ino = self._alloc_inode("file", mode=0o644, content=data)
            self._inodes[parent].entries[leaf] = new_ino
            self._inodes[new_ino].link_count += 1
        elif in_place:
            self._inodes[ino].content = data
        else:
            new_ino = self._alloc_inode("file", mode=0o644, content=data)
            hit = self._lookup_entry(parent, leaf)
            assert hit is not None
            stored, old_ino = hit
            self._inodes[parent].entries[stored] = new_ino
            self._inodes[new_ino].link_count += 1
            self._inodes[old_ino].link_count -= 1

    def unlink(self, path: str) -> None:
        parent, leaf, ino = self._walk(path, follow_last=False)
        if ino is None:
            raise FileNotFoundError(path)
        hit = self._lookup_entry(parent, leaf)
        assert hit is not None
        stored, _ = hit
        del self._inodes[parent].entries[stored]
        self._inodes[ino].link_count -= 1

    def chmod(self, path: str, mode: int) -> None:
        _, _, ino = self._walk(path, follow_last=True)
        if ino is None:
            raise FileNotFoundError(path)
        self._inodes[ino].mode = mode

    def symlink(self, link_path: str, target: str) -> None:
        parts = self._split(link_path)
        if len(parts) > 1:
            self.mkdir("/" + "/".join(parts[:-1]), parents=True)
        parent, leaf, ino = self._walk(link_path, follow_last=False)
        if ino is not None:
            self.unlink(link_path)
        new_ino = self._alloc_inode("symlink", mode=0o777, target=target)
        self._inodes[parent].entries[leaf] = new_ino
        self._inodes[new_ino].link_count += 1

    def hardlink(self, src_path: str, dst_path: str) -> None:
        _, _, src_ino = self._walk(src_path, follow_last=False)
        if src_ino is None or self._inodes[src_ino].kind == "dir":
            raise ValueError(f"cannot hardlink {src_path}")
        parts = self._split(dst_path)
        if len(parts) > 1:
            self.mkdir("/" + "/".join(parts[:-1]), parents=True)
        parent, leaf, existing = self._walk(dst_path, follow_last=False)
        if existing is not None:
            raise FileExistsError(dst_path)
        self._inodes[parent].entries[leaf] = src_ino
        self._inodes[src_ino].link_count += 1

    def bind_mount(self, mount_path: str, target_dir: str) -> None:
        _, _, tgt_ino = self._walk(target_dir, follow_last=True)
        if tgt_ino is None or self._inodes[tgt_ino].kind != "dir":
            raise ValueError(f"bind target not a dir: {target_dir}")
        self._mounts.append((tuple(self._split(mount_path)), tgt_ino))

    def rename(self, src_path: str, dst_path: str) -> None:
        src_p, src_leaf, src_ino = self._walk(src_path, follow_last=False)
        if src_ino is None:
            raise FileNotFoundError(src_path)
        dst_parts = self._split(dst_path)
        if len(dst_parts) > 1:
            self.mkdir("/" + "/".join(dst_parts[:-1]), parents=True)
        dst_p, dst_leaf, dst_ino = self._walk(dst_path, follow_last=False)
        src_hit = self._lookup_entry(src_p, src_leaf)
        assert src_hit is not None
        if src_p == dst_p and self._norm_key(src_leaf) == self._norm_key(dst_leaf):
            # Case-preserving rename of the same dentry
            del self._inodes[src_p].entries[src_hit[0]]
            self._inodes[dst_p].entries[dst_leaf] = src_ino
            return
        del self._inodes[src_p].entries[src_hit[0]]
        if dst_ino is not None:
            dst_hit = self._lookup_entry(dst_p, dst_leaf)
            if dst_hit is not None:
                del self._inodes[dst_p].entries[dst_hit[0]]
                self._inodes[dst_ino].link_count -= 1
        self._inodes[dst_p].entries[dst_leaf] = src_ino

    def check_atoms(self, path: str, atoms: frozenset[str]) -> bool:
        try:
            _, _, l_ino = self._walk(path, follow_last=False)
        except OSError:
            return False
        try:
            _, _, ino = self._walk(path, follow_last=True)
        except OSError:
            ino = None
        for atom in atoms:
            if atom == "exists" and ino is None:
                return False
            if atom == "absent" and l_ino is not None:
                return False
            if atom == "file" and (ino is None or self._inodes[ino].kind != "file"):
                return False
            if atom == "dir" and (ino is None or self._inodes[ino].kind != "dir"):
                return False
            if atom == "read" and (ino is None or (self._inodes[ino].mode & 0o444) == 0):
                return False
            if atom == "list" and (
                ino is None
                or self._inodes[ino].kind != "dir"
                or (self._inodes[ino].mode & 0o555) != 0o555
            ):
                return False
        return True

    def listing(self, dir_path: str) -> frozenset[str] | None:
        try:
            _, _, ino = self._walk(dir_path, follow_last=True)
        except OSError:
            return None
        if ino is None or self._inodes[ino].kind != "dir":
            return None
        return frozenset(self._inodes[ino].entries.keys())

    def content_of(self, path: str) -> bytes | None:
        try:
            _, _, ino = self._walk(path, follow_last=True)
        except OSError:
            return None
        if ino is None or self._inodes[ino].kind != "file":
            return None
        return self._inodes[ino].content


# ---------------------------------------------------------------------------
# 1. PR #165 Refutation #1: Epochless checked() recorded after delete
# ---------------------------------------------------------------------------


def _buggy_pr165_record(
    active: list[tuple[Path, frozenset[str], int]],
    mutations: list[tuple[int, str]],
    ev: Checked[Any, Any],
    cur_epoch: int,
) -> bool:
    """Faithful 4-line reproduction of evidence_flow.py's PR #165 bug."""
    if ev.epoch is not None:  # BUG: skips check when ev.epoch is None!
        for m_ep, m_path in mutations:
            if m_ep > ev.epoch and m_path == str(ev.path):
                return False
    active.append((ev.path, ev.atoms, cur_epoch))
    return True


def test_pr165_epochless_delete_refutation_fixed(tmp_path: Path) -> None:
    target = tmp_path / "state.json"
    target.write_text("{}")
    expr = P(target).requires(File, Exists, Readable)

    # Historical check event from PathExpr.checked() carries epoch=None!
    raw_ev = expr.checked()
    assert raw_ev.epoch is None

    # Delete the file AFTER checking.
    target.unlink()
    assert not target.exists()

    # Reproduce the PR #165 bug: epochless event silently recorded as valid!
    buggy_active: list[tuple[Path, frozenset[str], int]] = []
    assert _buggy_pr165_record(buggy_active, [(1, str(target))], raw_ev, 1) is True
    assert len(buggy_active) == 1  # BUG: claims deleted file exists!

    # Fix in CausalLedger:
    ledger = CausalLedger()
    ledger.mutate(target, ("delete",))

    # 1. Unbracketed epochless record is REJECTED unconditionally.
    with pytest.raises(UnorderedEvidenceError):
        ledger.record(raw_ev)

    # 2. Bracket taken BEFORE the delete is REJECTED as stale.
    with pytest.raises(StaleEvidenceError):
        ledger.record(raw_ev, bracket=CausalBracket(0, 1))

    # 3. Even if caller passes (1, 1) after delete? The check actually ran before!
    # A valid bracket taken inside `with ledger.bracket()` while mutation happens
    # mid-window also detects the conflict!
    with ledger.bracket() as win:
        ledger.mutate(target, ("delete",))
    with pytest.raises(StaleEvidenceError):
        ledger.record(raw_ev, bracket=win.bracket)


def test_bracket_and_observe_accept_fresh_evidence(tmp_path: Path) -> None:
    f = tmp_path / "ok.csv"
    f.write_text("a,b\n")
    expr = P(f).requires(File, Exists, Readable)
    ledger = CausalLedger()

    b = ledger.observe(expr)
    assert ledger.is_valid(b)
    assert b.version == 0
    assert "exists" in b.atoms and "read" in b.atoms

    # Epoch-stamped evidence from earlier version fails after mutation
    ledger.mutate(f, ("delete",))
    assert not ledger.is_valid(b)
    stale_stamped = Checked(f, frozenset({"exists"}), epoch=0)
    with pytest.raises(StaleEvidenceError):
        ledger.record(stale_stamped)


# ---------------------------------------------------------------------------
# 2. PR #165 Refutation #2: Honest platform alias model (NO str.casefold!)
# ---------------------------------------------------------------------------


def test_no_casefold_call_in_invalidation_module() -> None:
    src = Path(inv.__file__).read_text()
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == "casefold":
            raise AssertionError(f"str.casefold used at line {node.lineno}")


def test_strasse_vs_strasse_not_collapsed_on_any_platform() -> None:
    # str.casefold() wrongly claims these are identical!
    assert "straße.csv".casefold() == "STRASSE.csv".casefold()
    assert "straße.csv".upper() == "STRASSE.csv".upper()

    for plat in inv.PLATFORMS:
        v = platform_alias_verdict("data/straße.csv", "data/STRASSE.csv", plat)  # type: ignore[arg-type]
        assert v.relation == "disjoint", f"{plat}: {v}"
        assert v.may_alias is False

    # Same for Unicode ligature fi vs ﬁ
    assert "ﬁ.csv".casefold() == "fi.csv".casefold()
    for plat in inv.PLATFORMS:
        v = platform_alias_verdict("data/ﬁ.csv", "data/fi.csv", plat)  # type: ignore[arg-type]
        assert v.relation == "disjoint", f"{plat}: {v}"

    # Verify Windows ledger spares straße.csv when STRASSE.csv is deleted
    ledger = CausalLedger(platform="windows")
    b = ledger.record(
        Checked(Path("C:/data/straße.csv"), frozenset({"exists"}), epoch=0)
    )
    ledger.mutate("C:/data/STRASSE.csv", ("delete",))
    assert ledger.is_valid(b)


def test_ambiguous_sharp_s_and_unassigned_report_undecided_and_invalidate() -> None:
    for plat in ("windows", "posix_ci", "macos_apfs_ci", "macos_hfs_plus"):
        v = platform_alias_verdict("data/straße.csv", "data/STRAẞE.csv", plat)  # type: ignore[arg-type]
        assert v.relation == "undecided", f"{plat}: {v}"
        assert v.kind == "unknown"
        assert v.may_alias is True

        # Conservative invalidation: undecided MUST revoke!
        ledger = CausalLedger(platform=plat)  # type: ignore[arg-type]
        b = ledger.record(
            Checked(Path("/data/straße.csv"), frozenset({"exists"}), epoch=0)
        )
        ledger.mutate("/data/STRAẞE.csv", ("delete",))
        assert not ledger.is_valid(b), f"{plat} failed to invalidate on undecided"

    # Unassigned code point U+0378 vs ASCII/similar length
    v_cn = platform_alias_verdict("data/a\u0378.csv", "data/ab.csv", "windows")
    assert v_cn.relation == "undecided"
    assert v_cn.kind == "unknown"


def test_nfc_nfd_unicode_normalization_per_platform() -> None:
    nfc = "data/caf\u00e9.csv"
    nfd = "data/cafe\u0301.csv"
    assert nfc != nfd

    for plat in ("posix_cs", "fsspec", "windows"):
        v = platform_alias_verdict(nfc, nfd, plat)  # type: ignore[arg-type]
        assert v.relation == "disjoint", f"{plat}: {v}"
        assert v.may_alias is False

    for plat in ("macos_apfs_ci", "macos_hfs_plus"):
        v = platform_alias_verdict(nfc, nfd, plat)  # type: ignore[arg-type]
        assert v.relation == "same", f"{plat}: {v}"
        assert v.kind == "conditional"
        assert ASSUMPTION_UNICODE_NORM in v.assumptions
        assert ASSUMPTION_UNICODE_TABLE_VER in v.assumptions

        # macOS ledger revokes NFC belief when NFD spelling is deleted!
        ledger = CausalLedger(platform=plat)  # type: ignore[arg-type]
        b = ledger.record(Checked(Path("/" + nfc), frozenset({"exists"}), epoch=0))
        ledger.mutate("/" + nfd, ("delete",))
        assert not ledger.is_valid(b)


def test_windows_rules_backslash_trailing_dot_space_verbatim_and_devices() -> None:
    # Backslash equivalence + ASCII 1:1 case mapping
    v1 = platform_alias_verdict("C:\\Data\\Foo.csv", "c:/data/FOO.CSV", "windows")
    assert v1.relation == "same"
    assert v1.kind == "conditional"
    assert ASSUMPTION_NTFS_UPCASE in v1.assumptions
    assert ASSUMPTION_WIN32_STRIP in v1.assumptions

    # Trailing dots/spaces stripped on non-verbatim paths
    v2 = platform_alias_verdict("C:\\Data\\foo.csv. ", "C:/Data/foo.csv", "windows")
    assert v2.relation == "same"
    assert ASSUMPTION_WIN32_STRIP in v2.assumptions

    # Verbatim \\?\ prefix preserves trailing dot!
    v3 = platform_alias_verdict("\\\\?\\C:\\Data\\foo.csv.", "\\\\?\\C:\\Data\\foo.csv", "windows")
    assert v3.relation == "disjoint"

    # Reserved device names
    assert win_reserved_device("CON") == "CON"
    assert win_reserved_device("nul.txt") == "NUL"
    assert win_reserved_device("com1. ") == "COM1"
    assert win_reserved_device("LPT9.parquet") == "LPT9"
    assert win_reserved_device("console.csv") is None

    v_dev = platform_alias_verdict("C:/a/NUL.txt", "C:/a/nul.csv", "windows")
    assert v_dev.relation == "same"
    assert v_dev.kind == "conditional"

    # dotdot is always undecided
    v_dd = platform_alias_verdict("/a/b/../c", "/a/c", "posix_cs")
    assert v_dd.relation == "undecided"
    assert v_dd.kind == "unknown"


def test_platform_alias_assumptions_present() -> None:
    v_ascii = platform_alias_verdict("/a/foo.csv", "/a/FOO.csv", "posix_ci")
    assert v_ascii.relation == "same"
    assert ASSUMPTION_CASE_1TO1 in v_ascii.assumptions
    assert canonical_path("C:\\data\\Foo.csv.", "windows") == "C:/DATA/FOO.CSV"
    assert strictly_below("/a/b/c.csv", "/a", "posix_cs") is True
    assert strictly_below("/a/b/../c.csv", "/a", "posix_cs") is False
    assert may_redirect("/a", "/a/b", "posix_cs") is True
    assert may_redirect("/a/other", "/a/b", "posix_cs") is False


# ---------------------------------------------------------------------------
# 3. Tombstones, phase separation, entailment, and non-path Belief
# ---------------------------------------------------------------------------


def test_tombstone_never_revives_on_recreate_or_move() -> None:
    ledger = CausalLedger()
    p = Path("/data/routed/chunk_0.parquet")
    b1 = ledger.record(Checked(p, frozenset({"file", "exists"}), epoch=0))
    assert ledger.is_valid(b1)

    ledger.move(p, Path("/data/chunk_0.parquet"))
    assert not ledger.is_valid(b1)
    assert "moved" in (ledger.invalidation_reason(b1) or "")

    # Recreating the path at a newer version mints a NEW belief; b1 stays dead.
    ledger.mutate(p, ("create",))
    assert not ledger.is_valid(b1)
    b2 = ledger.record(Checked(p, frozenset({"file", "exists"}), epoch=ledger.version))
    assert ledger.is_valid(b2)
    assert not ledger.is_valid(b1)


def test_entailment_and_belief_invariants() -> None:
    c_read = Checked(Path("/a/b"), frozenset({"read", "file"}), epoch=1)
    c_ex = entail_exists(c_read)
    assert isinstance(c_ex, Checked) and c_ex.atoms == frozenset({"exists"}) and c_ex.epoch == 1

    q_list = Confirmed(Path("/a"), frozenset({"list"}), epoch=2)
    q_dir = entail_dir(q_list)
    assert isinstance(q_dir, Confirmed) and q_dir.atoms == frozenset({"exists", "dir"})

    with pytest.raises(ValueError, match="read"):
        entail_exists(Checked(Path("/a"), frozenset({"exists"}), epoch=1))
    with pytest.raises(ValueError, match="list"):
        entail_dir(Checked(Path("/a"), frozenset({"read"}), epoch=1))

    # Foreign platform / fs rejected
    l_posix = CausalLedger(platform="posix_cs")
    l_win = CausalLedger(platform="windows")
    b = l_posix.record(Checked(Path("/a/b"), frozenset({"exists"}), epoch=0))
    with pytest.raises(ForeignBeliefError):
        l_win.derive_ancestor_dir(b, Path("/a"))

    with pytest.raises(AttributeError):
        b.path = Path("/other")  # type: ignore[misc]
    assert not hasattr(b, "__fspath__")
    assert not hasattr(b, "__truediv__")


# ---------------------------------------------------------------------------
# 4. Ancestor Listable (capability) vs directory snapshots
# ---------------------------------------------------------------------------


def test_listable_capability_vs_directory_snapshot_invalidation() -> None:
    ledger = CausalLedger()
    d = Path("/lake/trips/service=green/year=2024/month=01")
    child = d / "from-2024-01.parquet"

    b_cap = ledger.record(Checked(d, frozenset({"list", "exists", "dir"}), epoch=0))
    b_snap = ledger.record_snapshot(
        d, frozenset({"listing"}), bracket=CausalBracket(0, 0)
    )
    b_empty = ledger.record_snapshot(
        d, frozenset({"empty_dir"}), bracket=CausalBracket(0, 0)
    )
    b_keyset = ledger.record_snapshot(
        Path("/lake/trips"), frozenset({"keyset_snapshot"}), bracket=CausalBracket(0, 0)
    )

    # Creating a child revokes snapshots & recursive keyset_snapshot,
    # but Listable capability on d SURVIVES!
    ledger.mutate(child, ("create", "write"))
    assert ledger.is_valid(b_cap)
    assert not ledger.is_valid(b_snap)
    assert not ledger.is_valid(b_empty)
    assert not ledger.is_valid(b_keyset)

    # Deleting/renaming/chmodding the directory itself revokes Listable too!
    ledger.mutate(d, ("chmod",))
    assert not ledger.is_valid(b_cap)


def test_missing_parent_creation_invalidates_create_belief() -> None:
    ledger = CausalLedger()
    # Neither /out nor /out/sub exists in ledger beliefs
    b_create = ledger.record(
        Checked(Path("/out/sub"), frozenset({"create"}), epoch=0)
    )
    ledger.mutate("/out/sub/file.parquet", ("create",))
    assert not ledger.is_valid(b_create)


# ---------------------------------------------------------------------------
# 5. Hardlinks, symlinks, bind mounts, crashes & impossibility result
# ---------------------------------------------------------------------------


def test_hardlink_content_vs_unlink_semantics() -> None:
    ledger = CausalLedger()
    a, b = Path("/d/a.bin"), Path("/d/b.bin")
    ledger.register_hardlink(a, b)

    b_exists = ledger.record(Checked(b, frozenset({"exists", "file"}), epoch=0))
    b_content = ledger.record(Checked(b, frozenset({"read", "content"}), epoch=0))

    # Unlinking hardlink `a` leaves `b`'s dentry and content intact!
    ledger.mutate(a, ("delete",))
    assert ledger.is_valid(b_exists)
    assert ledger.is_valid(b_content)

    # Writing through `a` mutates the shared inode: content/read belief on `b`
    # MUST be invalidated, while `b`'s existence belief survives!
    ledger.mutate(a, ("write",))
    assert ledger.is_valid(b_exists)
    assert not ledger.is_valid(b_content)


def test_bind_mount_and_under_base_redirection() -> None:
    ledger = CausalLedger()
    ledger.register_bind_mount("/mnt1", "/mnt2")
    b_mnt2 = ledger.record(Checked(Path("/mnt2/sub/x.parquet"), frozenset({"exists"}), epoch=0))
    ledger.mutate("/mnt1/sub/x.parquet", ("delete",))
    assert not ledger.is_valid(b_mnt2)

    # Under(base) redirection: sibling write spares, base/ancestor mut revokes
    ledger2 = CausalLedger()
    b_under = ledger2.record(
        Checked(
            Path("/root/raw/a.csv"),
            frozenset({"exists"}),
            epoch=0,
            bases=(Path("/root/raw"),),
        )
    )
    ledger2.mutate("/root/raw/other.csv", ("write",))
    assert ledger2.is_valid(b_under)
    ledger2.mutate("/root/raw", ("rename",))
    assert not ledger2.is_valid(b_under)


def test_impossibility_of_unconditional_lexical_invalidation() -> None:
    """Executable witness: without alias topology or closed world, ANY purely
    lexical invalidation calculus holds false beliefs under hardlinks, bind
    mounts, symlink redirection, or external writers.
    """
    # 1. Hardlink content race (unregistered)
    fs1 = SmallWorldFS("posix_cs")
    fs1.write_file("/a.bin", b"v1")
    fs1.hardlink("/a.bin", "/b.bin")
    lex = CausalLedger(platform="posix_cs")  # hardlink NOT registered
    b1 = lex.record(Checked(Path("/b.bin"), frozenset({"read", "content"}), epoch=0))
    fs1.write_file("/a.bin", b"v2", in_place=True)
    lex.mutate("/a.bin", ("write",))
    assert lex.is_valid(b1)  # lexical calculus cannot see /a.bin == /b.bin!
    assert fs1.content_of("/b.bin") == b"v2"  # ground truth changed!

    # 2. Bind-mount unlink race (unregistered)
    fs2 = SmallWorldFS("posix_cs")
    fs2.write_file("/real/data.parquet", b"x")
    fs2.bind_mount("/alias", "/real")
    lex2 = CausalLedger(platform="posix_cs")
    b2 = lex2.record(Checked(Path("/alias/data.parquet"), frozenset({"exists"}), epoch=0))
    fs2.unlink("/real/data.parquet")
    lex2.mutate("/real/data.parquet", ("delete",))
    assert lex2.is_valid(b2)
    assert not fs2.check_atoms("/alias/data.parquet", frozenset({"exists"}))

    # 3. Symlink redirection race (no base tracked)
    fs3 = SmallWorldFS("posix_cs")
    fs3.write_file("/v1/item.csv", b"ok")
    fs3.symlink("/live", "/v1")
    lex3 = CausalLedger(platform="posix_cs")
    b3 = lex3.record(Checked(Path("/live/item.csv"), frozenset({"exists"}), epoch=0))
    fs3.symlink("/live", "/v2")
    assert lex3.is_valid(b3)
    assert not fs3.check_atoms("/live/item.csv", frozenset({"exists"}))


def test_partial_write_crash_invalidates_target(tmp_path: Path) -> None:
    target = tmp_path / "out.parquet"
    target.write_text("good")
    step = Step(out=P(target).requires(File, Exists, Creatable).ensures(File, Exists))
    ledger = CausalLedger()

    with pytest.raises(RuntimeError, match="crash mid-write"):
        with ledger.run_step(step) as entry:
            b_out = entry["out"]
            assert ledger.is_valid(b_out)
            target.write_text("CORRUPT_PARTIAL")
            raise RuntimeError("crash mid-write")

    # Even though the step crashed, `finally` revoked the belief!
    assert not ledger.is_valid(b_out)


# ---------------------------------------------------------------------------
# 6. Real Pipeline 1: Wikidata WRITE (parallel) -> ReplaceSweep -> COLLECT
# ---------------------------------------------------------------------------


def test_wikidata_write_replace_collect_pipeline() -> None:
    root = Path("/wd")
    release = "20260101"
    chunk = Param("chunk", type=int)
    table = Segment("table", choices=("claims", "entities", "labels"))
    ext = Segment("ext", choices=("parquet", "json"))

    main_dir = root / release / "data"
    scholar_dir = root / f"{release}-scholar" / "data"
    main_data = P(main_dir)
    scholar_data = P(scholar_dir)
    routed_tables = main_data / "routed" / table / T(t"chunk_{chunk}.{ext}")
    routed_part = main_data / "routed" / T(t"chunk_{chunk}.parquet")
    scholar_part = scholar_data / "routed" / T(t"chunk_{chunk}.parquet")
    refs = main_dir.parent / "claims_refs" / "10-Q1-Q9.parquet"

    ledger = CausalLedger(platform="posix_cs")

    # Parallel workers WRITE chunks 0, 1, 2
    b_c0_part = ledger.record(Checked(main_dir / "routed/chunk_0.parquet", frozenset({"file", "exists"}), epoch=0), target=routed_part.bind(chunk=0))
    b_c0_claims = ledger.record(Checked(main_dir / "routed/claims/chunk_0.parquet", frozenset({"file", "exists"}), epoch=0), target=routed_tables.bind(chunk=0, table="claims", ext="parquet"))
    b_c1_part = ledger.record(Checked(main_dir / "routed/chunk_1.parquet", frozenset({"file", "exists"}), epoch=0), target=routed_part.bind(chunk=1))
    b_c1_claims = ledger.record(Checked(main_dir / "routed/claims/chunk_1.parquet", frozenset({"file", "exists"}), epoch=0), target=routed_tables.bind(chunk=1, table="claims", ext="parquet"))
    b_c1_labels = ledger.record(Checked(main_dir / "routed/labels/chunk_1.json", frozenset({"file", "exists"}), epoch=0), target=routed_tables.bind(chunk=1, table="labels", ext="json"))
    b_c1_scholar = ledger.record(Checked(scholar_dir / "routed/chunk_1.parquet", frozenset({"file", "exists"}), epoch=0), target=scholar_part.bind(chunk=1))
    b_c2_part = ledger.record(Checked(main_dir / "routed/chunk_2.parquet", frozenset({"file", "exists"}), epoch=0), target=routed_part.bind(chunk=2))
    b_refs = ledger.record(Checked(refs, frozenset({"file", "exists"}), epoch=0))

    # Rerun WRITE on chunk=1 with ReplaceSweep: revokes chunk=1 family beliefs,
    # spares chunk=0, chunk=2, and claims_refs!
    ledger.replace_sweep(routed_tables, {"chunk": 1}, open_params={"table", "ext"})
    ledger.replace_sweep(routed_part, {"chunk": 1})
    ledger.replace_sweep(scholar_part, {"chunk": 1})

    assert not ledger.is_valid(b_c1_part)
    assert not ledger.is_valid(b_c1_claims)
    assert not ledger.is_valid(b_c1_labels)
    assert not ledger.is_valid(b_c1_scholar)
    assert ledger.is_valid(b_c0_part)
    assert ledger.is_valid(b_c0_claims)
    assert ledger.is_valid(b_c2_part)
    assert ledger.is_valid(b_refs)

    # Snapshots of routed/ and data/
    b_routed_snap = ledger.record_snapshot(main_dir / "routed", frozenset({"listing"}), bracket=CausalBracket(ledger.version, ledger.version))
    b_data_snap = ledger.record_snapshot(main_dir, frozenset({"listing"}), bracket=CausalBracket(ledger.version, ledger.version))
    b_manifest = ledger.record(Checked(main_dir / "manifest.jsonl", frozenset({"file", "exists", "read"}), epoch=ledger.version))

    # COLLECT moves chunk=0's routed/ outputs to numbered data/chunk_0.parquet
    ledger.move(
        main_dir / "routed/chunk_0.parquet",
        main_dir / "chunk_0.parquet",
    )
    ledger.move(
        FamilyRegion(routed_tables, {"chunk": 0}, frozenset({"table", "ext"}), frozenset({"delete", "rename"})),
        FamilyRegion(main_data / table / T(t"chunk_0.{ext}"), {}, frozenset({"table", "ext"}), frozenset({"create", "write", "rename"})),
    )

    assert not ledger.is_valid(b_c0_part)
    assert not ledger.is_valid(b_c0_claims)
    assert not ledger.is_valid(b_routed_snap)
    assert not ledger.is_valid(b_data_snap)
    assert ledger.is_valid(b_c2_part)
    assert ledger.is_valid(b_refs)

    # Recreating routed/chunk_0.parquet does NOT revive b_c0_part!
    ledger.mutate(main_dir / "routed/chunk_0.parquet", ("create", "write"))
    assert not ledger.is_valid(b_c0_part)

    # COLLECT appends manifest.jsonl: invalidates manifest belief, spares chunk=2 & refs!
    b_c0_final = ledger.record(Checked(main_dir / "chunk_0.parquet", frozenset({"file", "exists"}), epoch=ledger.version))
    ledger.mutate(main_dir / "manifest.jsonl", ("write",))
    assert not ledger.is_valid(b_manifest)
    assert ledger.is_valid(b_c0_final)
    assert ledger.is_valid(b_c2_part)
    assert ledger.is_valid(b_refs)


# ---------------------------------------------------------------------------
# 7. Real Pipeline 2: NYC Taxi partition -> compact -> purge
# ---------------------------------------------------------------------------


def test_nyc_taxi_purge_spares_trips_and_monthly() -> None:
    root = Path("/taxi")
    ledger = CausalLedger(platform="posix_cs")

    raw_g_jan = root / "raw/green/green_tripdata_2024-01.parquet"
    raw_y_jan = root / "raw/yellow/yellow_tripdata_2024-01.parquet"
    trip_jan = root / "trips/service=green/year=2024/month=01/from-2024-01.parquet"
    trip_spill = root / "trips/service=green/year=2024/month=02/from-2024-01.parquet"
    monthly_jan = root / "monthly/green/2024-01.parquet"

    b_raw_g = ledger.record(Checked(raw_g_jan, frozenset({"file", "exists", "read"}), epoch=0))
    b_raw_y = ledger.record(Checked(raw_y_jan, frozenset({"file", "exists", "read"}), epoch=0))
    b_raw_g_dir_cap = ledger.record(Checked(raw_g_jan.parent, frozenset({"list", "exists", "dir"}), epoch=0))
    b_raw_g_snap = ledger.record_snapshot(raw_g_jan.parent, frozenset({"listing"}), bracket=CausalBracket(0, 0))
    b_trip_jan = ledger.record(Checked(trip_jan, frozenset({"file", "exists", "read"}), epoch=0))
    b_trip_spill = ledger.record(Checked(trip_spill, frozenset({"file", "exists", "read"}), epoch=0))
    b_monthly_jan = ledger.record(Checked(monthly_jan, frozenset({"file", "exists", "read"}), epoch=0))

    # Purge raw green 2024-01
    ledger.mutate(raw_g_jan, ("delete",))

    assert not ledger.is_valid(b_raw_g)
    assert not ledger.is_valid(b_raw_g_snap)
    assert ledger.is_valid(b_raw_g_dir_cap)  # Listable survives child unlink
    assert ledger.is_valid(b_raw_y)
    assert ledger.is_valid(b_trip_jan)
    assert ledger.is_valid(b_trip_spill)
    assert ledger.is_valid(b_monthly_jan)


# ---------------------------------------------------------------------------
# 8. RegionIndex vs linear scan equivalence (randomized fuzzing)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("platform", ["posix_cs", "windows", "macos_apfs_ci"])
def test_region_index_matches_linear_scan(platform: PlatformModel) -> None:
    rng = random.Random(42)
    l_idx = CausalLedger(platform=platform, use_index=True)
    l_lin = CausalLedger(platform=platform, use_index=False)

    names = [
        "a.csv",
        "A.CSV",
        "caf\u00e9.csv",
        "cafe\u0301.csv",
        "straße.csv",
        "STRAẞE.csv",
        "STRASSE.csv",
        "chunk_0.parquet",
        "chunk_1.parquet",
    ]
    dirs = ["/r/d1", "/r/d1/sub", "/r/d2", "/r/d1/../d2"]

    pair_ids: list[tuple[Belief, Belief]] = []
    for _ in range(60):
        d = rng.choice(dirs)
        n = rng.choice(names)
        p = Path(f"{d}/{n}")
        atoms = rng.choice(
            [
                frozenset({"exists", "file"}),
                frozenset({"list", "exists", "dir"}),
                frozenset({"listing"}),
                frozenset({"absent"}),
                frozenset({"create"}),
            ]
        )
        b1 = l_idx.record(Checked(p, atoms, epoch=l_idx.version))
        b2 = l_lin.record(Checked(p, atoms, epoch=l_lin.version))
        pair_ids.append((b1, b2))

    for _ in range(30):
        op = rng.choice(["exact", "subtree", "move"])
        d1 = rng.choice(dirs)
        n1 = rng.choice(names)
        v = rng.choice([("write",), ("delete",), ("create",), ("chmod",)])
        if op == "exact":
            l_idx.mutate(f"{d1}/{n1}", v)
            l_lin.mutate(f"{d1}/{n1}", v)
        elif op == "subtree":
            l_idx.apply_mutation(Subtree(d1, frozenset({"delete"})))
            l_lin.apply_mutation(Subtree(d1, frozenset({"delete"})))
        else:
            d2 = rng.choice(dirs)
            n2 = rng.choice(names)
            l_idx.move(f"{d1}/{n1}", f"{d2}/{n2}")
            l_lin.move(f"{d1}/{n1}", f"{d2}/{n2}")
        for b1, b2 in pair_ids:
            assert l_idx.is_valid(b1) == l_lin.is_valid(b2)


# ---------------------------------------------------------------------------
# 9. Independent Small-World Operational Model (0% false beliefs under
#    assumptions vs quantified failure rates when each assumption drops)
# ---------------------------------------------------------------------------


def _run_small_world_trial(
    *,
    ledger_platform: PlatformModel,
    fs_platform: PlatformModel,
    seed: int,
    drop_closed_world: bool = False,
    drop_no_symlink: bool = False,
    drop_no_hardlink: bool = False,
    drop_no_bind_mount: bool = False,
    use_epochless_bug: bool = False,
) -> tuple[int, int]:
    """Return (false_beliefs, checked_active_beliefs) across random ops."""
    rng = random.Random(seed)
    fs = SmallWorldFS(fs_platform)
    ledger = CausalLedger(platform=ledger_platform)

    paths = [
        "/d/a.csv",
        "/d/A.csv",
        "/d/caf\u00e9.csv",
        "/d/cafe\u0301.csv",
        "/d/straße.csv",
        "/d/STRASSE.csv",
        "/d/sub/x.parquet",
        "/d/sub/y.parquet",
        "/d/other/z.parquet",
    ]
    fs.mkdir("/d/sub")
    fs.mkdir("/d/other")

    if drop_no_symlink:
        fs.write_file("/alt/x.parquet", b"alt")
        fs.symlink("/d/linkdir", "/alt")
    if drop_no_hardlink:
        fs.write_file("/d/hl1.bin", b"v0")
        fs.hardlink("/d/hl1.bin", "/d/hl2.bin")
    if drop_no_bind_mount:
        fs.mkdir("/mnt_a")
        fs.bind_mount("/mnt_b", "/mnt_a")
        fs.write_file("/mnt_a/shared.bin", b"s0")

    beliefs: list[tuple[Belief, bytes | None, bool]] = []  # (belief, expected_bytes, is_listing)
    listings: dict[int, frozenset[str] | None] = {}

    def record_obs(path: str, kind: str) -> None:
        if kind == "exists":
            if fs.check_atoms(path, frozenset({"exists"})):
                ev = Checked(Path(path), frozenset({"exists"}), epoch=None if use_epochless_bug else ledger.version)
                if use_epochless_bug:
                    # Simulate bypassing CausalLedger's epochless check
                    b = ledger._mint(
                        path=ev.path,
                        atoms=ev.atoms,
                        origin=ev,
                        target=None,
                        version=ledger.version,
                        bases=(),
                        assumptions=frozenset(),
                        rule="buggy_epochless",
                    )
                else:
                    b = ledger.record(ev)
                beliefs.append((b, None, False))
        elif kind == "content":
            c = fs.content_of(path)
            if c is not None:
                b = ledger.record(
                    Checked(Path(path), frozenset({"read", "content"}), epoch=ledger.version)
                )
                beliefs.append((b, c, False))
        elif kind == "listing":
            lst = fs.listing(path)
            if lst is not None:
                b = ledger.record_snapshot(
                    path, frozenset({"listing"}), bracket=CausalBracket(ledger.version, ledger.version)
                )
                listings[b.id] = lst
                beliefs.append((b, None, True))

    false_count = 0
    total_checked = 0

    for _ in range(35):
        action = rng.choice(["write", "delete", "rename", "obs", "obs_list"])
        p = rng.choice(paths)
        if action == "write":
            fs.write_file(p, f"v{rng.randint(1, 999)}".encode())
            ledger.mutate(p, ("create", "write"))
        elif action == "delete":
            if fs.check_atoms(p, frozenset({"exists"})):
                fs.unlink(p)
            ledger.mutate(p, ("delete",))
        elif action == "rename":
            q = rng.choice(paths)
            if fs.check_atoms(p, frozenset({"exists"})) and p != q:
                fs.rename(p, q)
            ledger.move(p, q)
        elif action == "obs":
            record_obs(p, "exists")
        else:
            record_obs("/d/sub", "listing")

        # Inject assumption violations if enabled
        if drop_closed_world and rng.random() < 0.35:
            if fs.check_atoms(p, frozenset({"exists"})):
                fs.unlink(p)  # unseen external delete!
        if drop_no_symlink:
            if rng.random() < 0.5:
                record_obs("/d/linkdir/x.parquet", "exists")
                fs.symlink("/d/linkdir", "/nonexistent")
        if drop_no_hardlink:
            if rng.random() < 0.5:
                record_obs("/d/hl2.bin", "content")
                fs.write_file("/d/hl1.bin", f"mut{rng.randint(1, 999)}".encode(), in_place=True)
                ledger.mutate("/d/hl1.bin", ("write",))
        if drop_no_bind_mount:
            if rng.random() < 0.5:
                record_obs("/mnt_b/shared.bin", "exists")
                if fs.check_atoms("/mnt_a/shared.bin", frozenset({"exists"})):
                    fs.unlink("/mnt_a/shared.bin")
                ledger.mutate("/mnt_a/shared.bin", ("delete",))
        if use_epochless_bug and fs.check_atoms(p, frozenset({"exists"})):
            # Faithful PR #165 repro: observe epochless Checked, delete, then record it.
            stale_ev = Checked(Path(p), frozenset({"exists"}), epoch=None)
            fs.unlink(p)
            ledger.mutate(p, ("delete",))
            b_stale = ledger._mint(
                path=stale_ev.path,
                atoms=stale_ev.atoms,
                origin=stale_ev,
                target=None,
                version=ledger.version,
                bases=(),
                assumptions=frozenset(),
                rule="buggy_epochless",
            )
            beliefs.append((b_stale, None, False))

        # Check every currently valid belief against ground-truth SmallWorldFS!
        for b, expected_bytes, is_list in beliefs:
            if not ledger.is_valid(b):
                continue
            total_checked += 1
            if is_list:
                if fs.listing(str(b.path)) != listings[b.id]:
                    false_count += 1
            elif expected_bytes is not None:
                if fs.content_of(str(b.path)) != expected_bytes:
                    false_count += 1
            else:
                if not fs.check_atoms(str(b.path), b.atoms):
                    false_count += 1

    return false_count, total_checked


@pytest.mark.parametrize("platform", ["posix_cs", "windows", "macos_apfs_ci"])
def test_small_world_zero_false_beliefs_under_assumptions(
    platform: PlatformModel,
) -> None:
    total_false = 0
    total_checked = 0
    for seed in range(25):
        f, c = _run_small_world_trial(
            ledger_platform=platform, fs_platform=platform, seed=seed
        )
        total_false += f
        total_checked += c
    assert total_checked > 0
    assert total_false == 0


def test_small_world_dropping_each_assumption_produces_false_beliefs() -> None:
    for kwargs in [
        {"ledger_platform": "posix_cs", "fs_platform": "posix_cs", "drop_closed_world": True},
        {"ledger_platform": "posix_cs", "fs_platform": "posix_cs", "drop_no_symlink": True},
        {"ledger_platform": "posix_cs", "fs_platform": "posix_cs", "drop_no_hardlink": True},
        {"ledger_platform": "posix_cs", "fs_platform": "posix_cs", "drop_no_bind_mount": True},
        {"ledger_platform": "posix_cs", "fs_platform": "windows"},
        {"ledger_platform": "posix_cs", "fs_platform": "macos_apfs_ci"},
        {"ledger_platform": "posix_cs", "fs_platform": "posix_cs", "use_epochless_bug": True},
    ]:
        false_sum = sum(
            _run_small_world_trial(seed=s, **kwargs)[0] for s in range(15)
        )
        assert false_sum > 0, f"expected false beliefs for {kwargs}"


# ---------------------------------------------------------------------------
# 10. Deterministic mutation suite (18 mutants, 100% kill rate)
# ---------------------------------------------------------------------------


def _run_all_core_probes() -> None:
    """Compact deterministic probe suite that kills every mutant below."""
    # Probe 1: epochless rejection
    l1 = CausalLedger()
    raw = Checked(Path("/a"), frozenset({"exists"}), epoch=None)
    with pytest.raises(UnorderedEvidenceError):
        l1.record(raw)

    # Probe 2: stale bracket rejection
    l2 = CausalLedger()
    l2.mutate("/a", ("delete",))
    with pytest.raises(StaleEvidenceError):
        l2.record(raw, bracket=CausalBracket(0, 1))

    # Probe 3: stale stamped rejection
    with pytest.raises(StaleEvidenceError):
        l2.record(Checked(Path("/a"), frozenset({"exists"}), epoch=0))

    # Probe 4: tombstone never revives
    l3 = CausalLedger()
    b3 = l3.record(Checked(Path("/a"), frozenset({"exists"}), epoch=0))
    l3.mutate("/a", ("delete",))
    l3.mutate("/a", ("create",))
    assert not l3.is_valid(b3)

    # Probe 5: straße != STRASSE on windows
    assert platform_alias_verdict("d/straße.csv", "d/STRASSE.csv", "windows").relation == "disjoint"

    # Probe 6: ß vs ẞ undecided & invalidates
    assert platform_alias_verdict("d/straße.csv", "d/STRAẞE.csv", "windows").relation == "undecided"
    l4 = CausalLedger(platform="windows")
    b4 = l4.record(Checked(Path("/d/straße.csv"), frozenset({"exists"}), epoch=0))
    l4.mutate("/d/STRAẞE.csv", ("delete",))
    assert not l4.is_valid(b4)

    # Probe 7: NFC/NFD macOS same, Windows disjoint
    assert platform_alias_verdict("d/caf\u00e9.csv", "d/cafe\u0301.csv", "macos_apfs_ci").relation == "same"
    assert platform_alias_verdict("d/caf\u00e9.csv", "d/cafe\u0301.csv", "windows").relation == "disjoint"

    # Probe 8: Windows trailing dot/space & backslash
    assert platform_alias_verdict("C:\\d\\a.csv.", "c:/d/A.CSV", "windows").relation == "same"

    # Probe 9: Windows reserved device
    assert win_reserved_device("NUL.txt") == "NUL"

    # Probe 10: dotdot undecided & invalidates
    assert platform_alias_verdict("/a/../b", "/b", "posix_cs").relation == "undecided"

    # Probe 11: Under(base) redirection invalidates
    l5 = CausalLedger()
    b5 = l5.record(Checked(Path("/root/s/x"), frozenset({"exists"}), epoch=0, bases=(Path("/root/s"),)))
    l5.mutate("/root", ("rename",))
    assert not l5.is_valid(b5)

    # Probe 12: Directory snapshot invalidated on child create; Listable spared
    l6 = CausalLedger()
    b6_cap = l6.record(Checked(Path("/d"), frozenset({"list", "exists", "dir"}), epoch=0))
    b6_snap = l6.record_snapshot(Path("/d"), frozenset({"listing"}), bracket=CausalBracket(0, 0))
    l6.mutate("/d/f", ("create",))
    assert l6.is_valid(b6_cap)
    assert not l6.is_valid(b6_snap)

    # Probe 13: Hardlink content write invalidates alias; unlink spares exists
    l7 = CausalLedger()
    l7.register_hardlink("/h1", "/h2")
    b7_c = l7.record(Checked(Path("/h2"), frozenset({"read", "content"}), epoch=0))
    b7_e = l7.record(Checked(Path("/h2"), frozenset({"exists"}), epoch=0))
    l7.mutate("/h1", ("delete",))
    assert l7.is_valid(b7_e)
    l7.mutate("/h1", ("write",))
    assert not l7.is_valid(b7_c)

    # Probe 14: Bind mount propagates delete
    l8 = CausalLedger()
    l8.register_bind_mount("/m1", "/m2")
    b8 = l8.record(Checked(Path("/m2/f"), frozenset({"exists"}), epoch=0))
    l8.mutate("/m1/f", ("delete",))
    assert not l8.is_valid(b8)

    # Probe 15: MoveRegion revokes src permanently
    l9 = CausalLedger()
    b9 = l9.record(Checked(Path("/r/c0"), frozenset({"exists"}), epoch=0))
    l9.move("/r/c0", "/d/c0")
    assert not l9.is_valid(b9)

    # Probe 16: ReplaceSweep revokes chunk=1, spares chunk=2
    t = Segment("t", choices=("claims", "labels"))
    c = Param("c", type=int)
    fam = P("/wd") / t / T(t"c_{c}.parquet")
    l10 = CausalLedger()
    b10_1 = l10.record(Checked(Path("/wd/claims/c_1.parquet"), frozenset({"exists"}), epoch=0), target=fam.bind(c=1, t="claims"))
    b10_2 = l10.record(Checked(Path("/wd/claims/c_2.parquet"), frozenset({"exists"}), epoch=0), target=fam.bind(c=2, t="claims"))
    l10.replace_sweep(fam, {"c": 1}, open_params={"t"})
    assert not l10.is_valid(b10_1)
    assert l10.is_valid(b10_2)

    # Probe 17: missing-parent create sensitivity
    l11 = CausalLedger()
    b11 = l11.record(Checked(Path("/np/sub"), frozenset({"create"}), epoch=0))
    l11.mutate("/np/sub/f", ("create",))
    assert not l11.is_valid(b11)

    # Probe 18: foreign fs rejected
    l12 = CausalLedger(fs="fs1")
    with pytest.raises(ForeignBeliefError):
        l12.record(Checked(Path("/a"), frozenset({"exists"}), epoch=0, fs="fs2"))


def test_mutation_suite_100_percent_killed(monkeypatch: pytest.MonkeyPatch) -> None:
    # Baseline must pass cleanly
    _run_all_core_probes()

    mutants: list[tuple[str, Any]] = []

    def make_mutant(name: str, patch_fn: Any) -> None:
        mutants.append((name, patch_fn))

    make_mutant(
        "m01_allow_epochless_record",
        lambda mp: mp.setattr(CausalLedger, "record", lambda self, ev, **kw: self._mint(path=ev.path, atoms=ev.atoms, origin=ev, target=kw.get("target"), version=self.version, bases=ev.bases, assumptions=frozenset(), rule="mut")),
    )
    make_mutant(
        "m02_skip_stale_check",
        lambda mp: mp.setattr(CausalLedger, "_check_not_stale_since", lambda *a, **kw: None),
    )
    make_mutant(
        "m03_revive_tombstone",
        lambda mp: mp.setattr(CausalLedger, "is_valid", lambda self, b: True),
    )
    make_mutant(
        "m04_use_casefold_in_1to1",
        lambda mp: mp.setattr(inv, "_one_to_one_upper", lambda s: s.casefold()),
    )
    make_mutant(
        "m05_drop_ambiguous_sharp_s",
        lambda mp: mp.setattr(inv, "_AMBIGUOUS_SHARP_S", frozenset()),
    )
    make_mutant(
        "m06_disable_macos_unicode_norm",
        lambda mp: mp.setattr(inv, "UNICODE_NORM_PLATFORMS", frozenset()),
    )
    make_mutant(
        "m07_disable_win_dot_space_strip",
        lambda mp: mp.setattr(inv, "_strip_win_dot_space", lambda s: s),
    )
    make_mutant(
        "m08_disable_win_reserved_device",
        lambda mp: mp.setattr(inv, "win_reserved_device", lambda s: None),
    )
    make_mutant(
        "m09_ignore_dotdot",
        lambda mp: mp.setattr(inv, "_has_dotdot", lambda parts: False),
    )
    make_mutant(
        "m10_drop_may_redirect",
        lambda mp: mp.setattr(inv, "may_redirect", lambda *a, **kw: False),
    )
    make_mutant(
        "m11_drop_dir_snapshot_atoms",
        lambda mp: mp.setattr(inv, "DIR_SNAPSHOT_ATOMS", frozenset()),
    )
    make_mutant(
        "m12_drop_hardlink_content_atoms",
        lambda mp: mp.setattr(inv, "INODE_CONTENT_PERM_ATOMS", frozenset()),
    )
    make_mutant(
        "m13_drop_bind_mount_rewrite",
        lambda mp: mp.setattr(inv, "_rewrite_mount", lambda *a, **kw: None),
    )
    make_mutant(
        "m14_drop_move_source",
        lambda mp: mp.setattr(CausalLedger, "_expand_atomic", lambda self, r: [(r.dst, "dest")] if isinstance(r, MoveRegion) else ([(r.as_family, None)] if isinstance(r, ReplaceSweep) else [(r, None)])),
    )
    make_mutant(
        "m15_drop_family_match",
        lambda mp: mp.setattr(inv, "_match_family_path", lambda *a, **kw: False),
    )
    make_mutant(
        "m16_drop_missing_parent_sensitive",
        lambda mp: mp.setattr(inv, "NON_EPOCH_TRANSPORTABLE_ATOMS", frozenset()),
    )
    make_mutant(
        "m17_ignore_fs_mismatch",
        lambda mp: mp.setattr(inv, "_same_fs", lambda a, b: True),
    )
    make_mutant(
        "m18_drop_ambiguous_fold_set",
        lambda mp: mp.setattr(inv, "_AMBIGUOUS_FOLD_SINGLE", frozenset()),
    )

    # Note: m18 overlaps with m05 for sharp-s; verify with a non-sharp-s probe too
    killed: list[str] = []
    survived: list[str] = []
    for name, patch_fn in mutants:
        with pytest.MonkeyPatch.context() as mp:
            patch_fn(mp)
            try:
                _run_all_core_probes()
                # Extra probe specifically exercising _AMBIGUOUS_FOLD_SINGLE (micro vs Greek mu)
                assert platform_alias_verdict("d/\u00b5.csv", "d/\u03bc.csv", "windows").relation == "undecided"
            except (AssertionError, pytest.fail.Exception, ValueError, RuntimeError):
                killed.append(name)
            else:
                survived.append(name)

    assert not survived, f"surviving mutants: {survived}"
    assert len(killed) == 18

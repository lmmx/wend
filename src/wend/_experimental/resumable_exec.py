"""Small-step operational semantics and crash-resume equivalence for wend pipelines.

Research prototype (not public API). Models concrete POSIX-like micro-steps,
parallel interleavings, exhaustive cut-point crash injection, changed-input
resumption, recovery protocols (``naive``, ``move_then_log``,
``wal_idempotent``), and an independent operational trace checker that does not
call ``wend.effects``, ``wend.relate``, or any static rule.

Design discipline (PR #165):
- Static pre-launch certificates (``StaticCertificate``), point-in-time
  observations (``CheckEvent``), runtime completion receipts
  (``RuntimeReceipt``), and trace audit reports (``TraceAuditReport``) are
  distinct types with distinct epistemologies.
- Every verdict carries an explicit 4-answer status:
  ``"proved" | "conditional" | "witnessed" | "unknown"``.
  Finite trace observations are always ``"witnessed"`` (never ``"proved"``).
  Closed-world, declared-effects, lexical-identity, and builtin-value
  hypotheses are always named explicitly in ``assumptions``.
"""

from __future__ import annotations

import copy
import json
import posixpath
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal


AnswerKind = Literal["proved", "conditional", "witnessed", "unknown"]
Protocol = Literal["naive", "move_then_log", "wal_idempotent"]
InodeKind = Literal["file", "dir", "symlink"]
AliasKind = Literal["symlink", "hardlink"]
ExternalOp = Literal["write", "delete", "replace", "corrupt"]

# ---------------------------------------------------------------------------
# Strict epistemic separation: certificates, check events, runtime receipts
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class StaticCertificate:
    """Pre-launch static analysis result from ``wend._experimental.runs``.

    Never consumed by the independent operational trace checker.
    """

    label: str
    answer_kind: AnswerKind
    crossings: tuple[tuple[str, str, str, str], ...]
    assumptions: tuple[str, ...]


@dataclass(frozen=True)
class CheckEvent:
    """Point-in-time filesystem observation at a cut.

    A check event says what a path looked like at one instant; it is neither a
    static certificate nor a durable belief about later states.
    """

    cut_id: str
    path: str
    exists: bool
    kind: InodeKind | None
    inode_id: int | None
    partial: bool
    manifest_tail_torn: bool


@dataclass(frozen=True)
class RuntimeReceipt:
    """Per-step completion receipt emitted only after micro-steps execute."""

    actor: str
    step: str
    key: str
    epoch: int
    read_paths: tuple[str, ...]
    written_paths: tuple[str, ...]
    written_inodes: tuple[int, ...]
    deleted_paths: tuple[str, ...]
    alloc_pairs: tuple[tuple[str, int], ...]
    manifest_offsets: tuple[tuple[str, int], ...]
    verdict: Literal["witnessed"] = "witnessed"
    assumptions: tuple[str, ...] = ("observed_micro_step_trace",)


# ---------------------------------------------------------------------------
# Micro-step label vocabulary (σ --ℓ--> σ')
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Mkdir:
    actor: str
    path: str
    kind: Literal["Mkdir"] = "Mkdir"


@dataclass(frozen=True)
class WriteTmp:
    actor: str
    path: str
    payload: bytes
    partial: bool = False
    kind: Literal["WriteTmp"] = "WriteTmp"


@dataclass(frozen=True)
class DirectWrite:
    actor: str
    path: str
    payload: bytes
    partial: bool = False
    kind: Literal["DirectWrite"] = "DirectWrite"


@dataclass(frozen=True)
class AtomicRename:
    actor: str
    src: str
    dst: str
    kind: Literal["AtomicRename"] = "AtomicRename"


@dataclass(frozen=True)
class Unlink:
    actor: str
    path: str
    missing_ok: bool = False
    kind: Literal["Unlink"] = "Unlink"


@dataclass(frozen=True)
class AppendManifest:
    actor: str
    log_path: str
    entry: Mapping[str, Any]
    torn: bool = False
    kind: Literal["AppendManifest"] = "AppendManifest"


@dataclass(frozen=True)
class RepairManifestTail:
    actor: str
    log_path: str
    kind: Literal["RepairManifestTail"] = "RepairManifestTail"


@dataclass(frozen=True)
class AllocNext:
    actor: str
    pool: str
    key: str
    kind: Literal["AllocNext"] = "AllocNext"


@dataclass(frozen=True)
class Crash:
    cut_id: str
    reset_volatile_alloc: bool = False
    actor: str = "SYSTEM"
    kind: Literal["Crash"] = "Crash"


@dataclass(frozen=True)
class ExternalMutate:
    writer: str
    path: str
    op: ExternalOp
    payload: bytes = b""
    kind: Literal["ExternalMutate"] = "ExternalMutate"

    @property
    def actor(self) -> str:
        return self.writer


@dataclass(frozen=True)
class AliasLink:
    actor: str
    link_path: str
    target_path: str
    alias_kind: AliasKind
    kind: Literal["AliasLink"] = "AliasLink"


@dataclass(frozen=True)
class ReadFile:
    actor: str
    path: str
    kind: Literal["ReadFile"] = "ReadFile"


@dataclass(frozen=True)
class WriteWalIntent:
    actor: str
    wal_path: str
    entry: Mapping[str, Any]
    kind: Literal["WriteWalIntent"] = "WriteWalIntent"


Event = (
    Mkdir
    | WriteTmp
    | DirectWrite
    | AtomicRename
    | Unlink
    | AppendManifest
    | RepairManifestTail
    | AllocNext
    | Crash
    | ExternalMutate
    | AliasLink
    | ReadFile
    | WriteWalIntent
)


@dataclass(frozen=True)
class TraceEntry:
    """Single recorded transition in the raw operational trace."""

    seq: int
    event: Event
    ok: bool
    detail: str
    resolved_path: str | None = None
    src_resolved_path: str | None = None
    inode_id: int | None = None
    src_inode_id: int | None = None
    partial_seen: bool = False
    torn_seen: bool = False
    alloc_value: int | None = None
    concurrent_group: str | None = None


# ---------------------------------------------------------------------------
# Inode-separated POSIX-like filesystem state
# ---------------------------------------------------------------------------


def _norm(path: str) -> str:
    p = posixpath.normpath(path)
    if not p.startswith("/"):
        p = "/" + p
    return p


@dataclass
class Inode:
    inode_id: int
    kind: InodeKind
    content: bytes = b""
    partial: bool = False
    link_target: str | None = None
    link_count: int = 1


@dataclass
class WorldState:
    """Virtual inode-backed filesystem + allocator + trace state."""

    dentries: dict[str, int] = field(default_factory=dict)
    inodes: dict[int, Inode] = field(default_factory=dict)
    next_inode: int = 1
    alloc: dict[str, int] = field(default_factory=dict)
    alloc_history: dict[str, list[tuple[str, int]]] = field(default_factory=dict)
    pending_alloc: dict[str, list[tuple[str, int]]] = field(default_factory=dict)
    volatile_alloc: dict[str, int] = field(default_factory=dict)
    trace: list[TraceEntry] = field(default_factory=list)
    receipts: list[RuntimeReceipt] = field(default_factory=list)
    crashes: list[str] = field(default_factory=list)
    epoch: int = 0

    def __post_init__(self) -> None:
        if "/" not in self.dentries:
            iid = self._new_inode("dir")
            self.dentries["/"] = iid

    def _new_inode(
        self,
        kind: InodeKind,
        content: bytes = b"",
        partial: bool = False,
        link_target: str | None = None,
    ) -> int:
        iid = self.next_inode
        self.next_inode += 1
        self.inodes[iid] = Inode(
            inode_id=iid,
            kind=kind,
            content=content,
            partial=partial,
            link_target=link_target,
            link_count=1,
        )
        return iid

    def _dec_link(self, iid: int) -> None:
        ino = self.inodes.get(iid)
        if ino is None:
            return
        ino.link_count -= 1
        if ino.link_count <= 0:
            del self.inodes[iid]

    def _ensure_parents(self, path: str) -> str:
        """Ensure parent directories exist (resolving intermediate symlinks)."""
        p = _norm(path)
        parent = posixpath.dirname(p)
        resolved_parent = self.resolve_path(parent, follow_leaf=True, create_dirs=True)
        name = posixpath.basename(p)
        if resolved_parent == "/":
            return "/" + name
        return resolved_parent + "/" + name

    def resolve_path(
        self,
        path: str,
        *,
        follow_leaf: bool = True,
        create_dirs: bool = False,
        max_hops: int = 16,
    ) -> str:
        """Resolve symlinks component by component (POSIX semantics)."""
        parts = [p for p in _norm(path).split("/") if p]
        cur = "/"
        hops = 0
        idx = 0
        while idx < len(parts):
            seg = parts[idx]
            is_last = idx == len(parts) - 1
            nxt = "/" + seg if cur == "/" else cur + "/" + seg
            iid = self.dentries.get(nxt)
            if iid is None:
                if create_dirs and not is_last:
                    new_id = self._new_inode("dir")
                    self.dentries[nxt] = new_id
                elif create_dirs and is_last:
                    new_id = self._new_inode("dir")
                    self.dentries[nxt] = new_id
                cur = nxt
                idx += 1
                continue
            ino = self.inodes[iid]
            if ino.kind == "symlink" and (not is_last or follow_leaf):
                hops += 1
                if hops > max_hops:
                    raise RuntimeError(f"symlink loop resolving {path!r}")
                assert ino.link_target is not None
                target = ino.link_target
                if not target.startswith("/"):
                    target = posixpath.join(cur, target)
                target_parts = [p for p in _norm(target).split("/") if p]
                parts = target_parts + parts[idx + 1 :]
                cur = "/"
                idx = 0
                continue
            cur = nxt
            idx += 1
        return cur

    def lookup(self, path: str, *, follow_leaf: bool = True) -> tuple[str, Inode | None]:
        """Return ``(resolved_path, inode_or_None)``."""
        rp = self.resolve_path(path, follow_leaf=follow_leaf)
        iid = self.dentries.get(rp)
        return rp, (self.inodes[iid] if iid is not None else None)

    def read_bytes(self, path: str) -> tuple[bytes, bool]:
        _, ino = self.lookup(path, follow_leaf=True)
        if ino is None or ino.kind != "file":
            raise FileNotFoundError(path)
        return ino.content, ino.partial

    def list_files(self, prefix: str = "/") -> list[str]:
        """Return sorted normalized file dentry paths under ``prefix``."""
        p = _norm(prefix)
        pfx = "/" if p == "/" else p + "/"
        out = []
        for path, iid in self.dentries.items():
            ino = self.inodes.get(iid)
            if ino is not None and ino.kind == "file":
                if p == "/" or path == p or path.startswith(pfx):
                    out.append(path)
        return sorted(out)

    def parse_jsonl(self, log_path: str) -> tuple[list[dict[str, Any]], bool]:
        """Parse a JSONL manifest file.

        Returns ``(valid_entries, is_torn)``. A torn tail is either missing a
        trailing newline or fails JSON decoding on the last line.
        """
        _, ino = self.lookup(log_path, follow_leaf=True)
        if ino is None:
            return [], False
        raw = ino.content
        if not raw:
            return [], ino.partial
        torn = ino.partial or not raw.endswith(b"\n")
        lines = raw.split(b"\n")
        if raw.endswith(b"\n"):
            lines = lines[:-1]
        entries: list[dict[str, Any]] = []
        for i, line in enumerate(lines):
            if not line:
                continue
            try:
                obj = json.loads(line.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                torn = True
                break
            if i == len(lines) - 1 and not raw.endswith(b"\n"):
                torn = True
                break
            if isinstance(obj, dict):
                entries.append(obj)
            else:
                torn = True
                break
        return entries, torn

    def snapshot_tree(
        self,
        *,
        exclude_wal: bool = True,
        exclude_suffixes: tuple[str, ...] = (),
        exclude_prefixes: tuple[str, ...] = (),
    ) -> dict[str, bytes]:
        """Canonical map of file path -> exact bytes for regular files."""
        out: dict[str, bytes] = {}
        for path in sorted(self.dentries):
            if exclude_wal and (
                path.endswith(".wal.jsonl") or "/.wal/" in path
            ):
                continue
            if exclude_suffixes and path.endswith(exclude_suffixes):
                continue
            if exclude_prefixes and any(path.startswith(p) for p in exclude_prefixes):
                continue
            ino = self.inodes.get(self.dentries[path])
            if ino is None:
                continue
            if ino.kind == "file":
                out[path] = ino.content
            elif ino.kind == "symlink":
                _, target_ino = self.lookup(path, follow_leaf=True)
                if target_ino is not None and target_ino.kind == "file":
                    out[path] = target_ino.content
        return out

    def check_event(self, cut_id: str, path: str) -> CheckEvent:
        """Create a point-in-time observation of ``path``."""
        rp, ino = self.lookup(path, follow_leaf=True)
        torn = False
        if ino is not None and rp.endswith(".jsonl"):
            _, torn = self.parse_jsonl(rp)
        return CheckEvent(
            cut_id=cut_id,
            path=rp,
            exists=ino is not None,
            kind=ino.kind if ino is not None else None,
            inode_id=ino.inode_id if ino is not None else None,
            partial=ino.partial if ino is not None else False,
            manifest_tail_torn=torn,
        )

    def clone(self) -> WorldState:
        """Deep copy for deterministic cut-point crash branching."""
        return WorldState(
            dentries=dict(self.dentries),
            inodes={k: copy.copy(v) for k, v in self.inodes.items()},
            next_inode=self.next_inode,
            alloc=dict(self.alloc),
            alloc_history={k: list(v) for k, v in self.alloc_history.items()},
            pending_alloc={k: list(v) for k, v in self.pending_alloc.items()},
            volatile_alloc=dict(self.volatile_alloc),
            trace=list(self.trace),
            receipts=list(self.receipts),
            crashes=list(self.crashes),
            epoch=self.epoch,
        )


def _truncate_partial(payload: bytes) -> bytes:
    half = max(1, len(payload) // 2) if payload else 0
    return payload[:half] + b"<PARTIAL>"


def apply_event(
    state: WorldState,
    event: Event,
    *,
    concurrent_group: str | None = None,
) -> TraceEntry:
    """Small-step operational transition ``σ --event--> σ'``."""
    seq = len(state.trace)

    def rec(
        ok: bool,
        detail: str,
        *,
        resolved_path: str | None = None,
        src_resolved_path: str | None = None,
        inode_id: int | None = None,
        src_inode_id: int | None = None,
        partial_seen: bool = False,
        torn_seen: bool = False,
        alloc_value: int | None = None,
    ) -> TraceEntry:
        te = TraceEntry(
            seq=seq,
            event=event,
            ok=ok,
            detail=detail,
            resolved_path=resolved_path,
            src_resolved_path=src_resolved_path,
            inode_id=inode_id,
            src_inode_id=src_inode_id,
            partial_seen=partial_seen,
            torn_seen=torn_seen,
            alloc_value=alloc_value,
            concurrent_group=concurrent_group,
        )
        state.trace.append(te)
        return te

    if isinstance(event, Mkdir):
        rp = state.resolve_path(event.path, follow_leaf=True, create_dirs=True)
        existing = state.dentries.get(rp)
        if existing is not None and state.inodes[existing].kind != "dir":
            return rec(False, "not a directory", resolved_path=rp, inode_id=existing)
        if existing is None:
            iid = state._new_inode("dir")
            state.dentries[rp] = iid
        else:
            iid = existing
        return rec(True, "mkdir", resolved_path=rp, inode_id=iid)

    if isinstance(event, WriteTmp):
        rp = state._ensure_parents(event.path)
        data = _truncate_partial(event.payload) if event.partial else event.payload
        # Temp write creates a fresh inode and binds the dentry (POSIX O_CREAT|O_TRUNC)
        old_id = state.dentries.get(rp)
        iid = state._new_inode("file", content=data, partial=event.partial)
        state.dentries[rp] = iid
        if old_id is not None:
            state._dec_link(old_id)
        return rec(
            True,
            "write_tmp_partial" if event.partial else "write_tmp",
            resolved_path=rp,
            inode_id=iid,
            partial_seen=event.partial,
        )

    if isinstance(event, DirectWrite):
        # In-place write: follows symlinks and mutates existing inode (visible via hardlinks!)
        rp = state._ensure_parents(event.path)
        rp = state.resolve_path(rp, follow_leaf=True)
        data = _truncate_partial(event.payload) if event.partial else event.payload
        old_id = state.dentries.get(rp)
        if old_id is not None and state.inodes[old_id].kind == "file":
            ino = state.inodes[old_id]
            ino.content = data
            ino.partial = event.partial
            iid = old_id
        else:
            iid = state._new_inode("file", content=data, partial=event.partial)
            state.dentries[rp] = iid
            if old_id is not None:
                state._dec_link(old_id)
        return rec(
            True,
            "direct_write_partial" if event.partial else "direct_write",
            resolved_path=rp,
            inode_id=iid,
            partial_seen=event.partial,
        )

    if isinstance(event, AtomicRename):
        src_rp = state._ensure_parents(event.src)
        dst_rp = state._ensure_parents(event.dst)
        src_id = state.dentries.get(src_rp)
        if src_id is None:
            return rec(False, "rename_missing_src", resolved_path=dst_rp, src_resolved_path=src_rp)
        old_dst_id = state.dentries.get(dst_rp)
        if src_rp != dst_rp:
            state.dentries[dst_rp] = src_id
            del state.dentries[src_rp]
            if old_dst_id is not None and old_dst_id != src_id:
                state._dec_link(old_dst_id)
        ino = state.inodes[src_id]
        return rec(
            True,
            "atomic_rename",
            resolved_path=dst_rp,
            src_resolved_path=src_rp,
            inode_id=src_id,
            src_inode_id=src_id,
            partial_seen=ino.partial,
        )

    if isinstance(event, Unlink):
        # POSIX unlink removes the dentry (does not follow leaf symlink)
        p = _norm(event.path)
        parent_rp = state.resolve_path(posixpath.dirname(p), follow_leaf=True)
        name = posixpath.basename(p)
        rp = "/" + name if parent_rp == "/" else parent_rp + "/" + name
        iid = state.dentries.pop(rp, None)
        if iid is None:
            return rec(event.missing_ok, "unlink_missing", resolved_path=rp)
        state._dec_link(iid)
        return rec(True, "unlink", resolved_path=rp, inode_id=iid)

    if isinstance(event, (AppendManifest, WriteWalIntent)):
        log_path = event.log_path if isinstance(event, AppendManifest) else event.wal_path
        is_torn = event.torn if isinstance(event, AppendManifest) else False
        rp = state._ensure_parents(log_path)
        rp = state.resolve_path(rp, follow_leaf=True)
        line = (json.dumps(dict(event.entry), sort_keys=True) + "\n").encode("utf-8")
        if is_torn:
            cut = max(1, len(line) // 2)
            line = line[:cut]  # truncated, no trailing newline
        old_id = state.dentries.get(rp)
        if old_id is not None and state.inodes[old_id].kind == "file":
            ino = state.inodes[old_id]
            ino.content = ino.content + line
            if is_torn:
                ino.partial = True
            iid = old_id
        else:
            iid = state._new_inode("file", content=line, partial=is_torn)
            state.dentries[rp] = iid
        if not is_torn and state.pending_alloc:
            for pool, pairs in state.pending_alloc.items():
                state.alloc_history.setdefault(pool, []).extend(pairs)
            state.pending_alloc.clear()
        detail = (
            "append_manifest_torn"
            if is_torn
            else ("append_manifest" if isinstance(event, AppendManifest) else "write_wal_intent")
        )
        return rec(
            True,
            detail,
            resolved_path=rp,
            inode_id=iid,
            torn_seen=is_torn,
        )

    if isinstance(event, RepairManifestTail):
        rp, ino = state.lookup(event.log_path, follow_leaf=True)
        if ino is None or ino.kind != "file":
            return rec(True, "repair_noop", resolved_path=rp)
        entries, torn = state.parse_jsonl(rp)
        if torn:
            rebuilt = b"".join(
                (json.dumps(e, sort_keys=True) + "\n").encode("utf-8") for e in entries
            )
            ino.content = rebuilt
            ino.partial = False
            return rec(True, "repair_truncated", resolved_path=rp, inode_id=ino.inode_id)
        return rec(True, "repair_clean", resolved_path=rp, inode_id=ino.inode_id)

    if isinstance(event, AllocNext):
        val = state.alloc.get(event.pool, 0)
        state.alloc[event.pool] = val + 1
        state.pending_alloc.setdefault(event.pool, []).append((event.key, val))
        return rec(True, f"alloc:{event.pool}={val}", alloc_value=val)

    if isinstance(event, Crash):
        state.crashes.append(event.cut_id)
        state.epoch += 1
        if event.reset_volatile_alloc:
            state.alloc = dict(state.volatile_alloc)
            state.pending_alloc.clear()
        return rec(True, f"crash:{event.cut_id}")

    if isinstance(event, ExternalMutate):
        rp = state._ensure_parents(event.path)
        if event.op == "delete":
            iid = state.dentries.pop(rp, None)
            if iid is not None:
                state._dec_link(iid)
            return rec(True, "external_delete", resolved_path=rp, inode_id=iid)
        if event.op == "replace":
            old_id = state.dentries.get(rp)
            iid = state._new_inode("file", content=event.payload, partial=False)
            state.dentries[rp] = iid
            if old_id is not None:
                state._dec_link(old_id)
            return rec(True, "external_replace", resolved_path=rp, inode_id=iid)
        # write or corrupt: follows symlink & mutates inode in place (visible via hardlinks)
        rp = state.resolve_path(rp, follow_leaf=True)
        is_corrupt = event.op == "corrupt"
        data = _truncate_partial(event.payload) if is_corrupt else event.payload
        old_id = state.dentries.get(rp)
        if old_id is not None and state.inodes[old_id].kind == "file":
            ino = state.inodes[old_id]
            ino.content = data
            ino.partial = is_corrupt
            iid = old_id
        else:
            iid = state._new_inode("file", content=data, partial=is_corrupt)
            state.dentries[rp] = iid
        return rec(
            True,
            f"external_{event.op}",
            resolved_path=rp,
            inode_id=iid,
            partial_seen=is_corrupt,
        )

    if isinstance(event, AliasLink):
        link_rp = state._ensure_parents(event.link_path)
        if event.alias_kind == "symlink":
            old_id = state.dentries.get(link_rp)
            iid = state._new_inode("symlink", link_target=_norm(event.target_path))
            state.dentries[link_rp] = iid
            if old_id is not None:
                state._dec_link(old_id)
            return rec(
                True,
                "symlink",
                resolved_path=link_rp,
                src_resolved_path=_norm(event.target_path),
                inode_id=iid,
            )
        # hardlink
        tgt_rp, tgt_ino = state.lookup(event.target_path, follow_leaf=True)
        if tgt_ino is None or tgt_ino.kind != "file":
            return rec(
                False,
                "hardlink_missing_target",
                resolved_path=link_rp,
                src_resolved_path=tgt_rp,
            )
        old_id = state.dentries.get(link_rp)
        state.dentries[link_rp] = tgt_ino.inode_id
        tgt_ino.link_count += 1
        if old_id is not None:
            state._dec_link(old_id)
        return rec(
            True,
            "hardlink",
            resolved_path=link_rp,
            src_resolved_path=tgt_rp,
            inode_id=tgt_ino.inode_id,
            src_inode_id=tgt_ino.inode_id,
        )

    if isinstance(event, ReadFile):
        rp, ino = state.lookup(event.path, follow_leaf=True)
        if ino is None or ino.kind != "file":
            return rec(False, "read_missing", resolved_path=rp)
        torn = False
        if rp.endswith(".jsonl"):
            _, torn = state.parse_jsonl(rp)
        return rec(
            True,
            "read",
            resolved_path=rp,
            inode_id=ino.inode_id,
            partial_seen=ino.partial,
            torn_seen=torn,
        )

    raise TypeError(f"unknown event: {event!r}")


# ---------------------------------------------------------------------------
# Equivalence and bisimulation relations
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class EquivalenceResult:
    """Outcome of comparing a resumed or interleaved state against a reference."""

    relation: Literal["clean", "residual", "bisimulation"]
    holds: bool
    answer_kind: AnswerKind
    reason: str
    missing: tuple[str, ...] = ()
    extra: tuple[str, ...] = ()
    content_diffs: tuple[str, ...] = ()
    manifest_diffs: tuple[str, ...] = ()
    alloc_issues: tuple[str, ...] = ()
    residual_stale: tuple[str, ...] = ()
    assumptions: tuple[str, ...] = ()


def _compare_manifests(
    left: WorldState,
    right: WorldState,
    manifest_paths: Sequence[str],
    *,
    require_order: bool,
) -> list[str]:
    diffs: list[str] = []
    for mp in manifest_paths:
        le, lt = left.parse_jsonl(mp)
        re_, rt = right.parse_jsonl(mp)
        if lt:
            diffs.append(f"{mp}: left manifest tail is torn")
        if rt:
            diffs.append(f"{mp}: right manifest tail is torn")
        if require_order:
            if le != re_:
                diffs.append(f"{mp}: order/content mismatch ({len(le)} vs {len(re_)})")
        else:
            lset = sorted(json.dumps(e, sort_keys=True) for e in le)
            rset = sorted(json.dumps(e, sort_keys=True) for e in re_)
            if lset != rset:
                diffs.append(f"{mp}: entry-set mismatch ({len(le)} vs {len(re_)})")
    return diffs


def _check_alloc_injective(state: WorldState) -> list[str]:
    issues: list[str] = []
    for pool, pairs in state.alloc_history.items():
        seen_nums: dict[int, str] = {}
        for key, num in pairs:
            if num in seen_nums and seen_nums[num] != key:
                issues.append(
                    f"pool {pool}: number {num} reused for {seen_nums[num]!r} and {key!r}"
                )
            seen_nums[num] = key
    return issues


def check_clean_equivalence(
    resumed: WorldState,
    clean: WorldState,
    *,
    manifest_paths: Sequence[str] = (),
    require_manifest_order: bool = True,
    ignore_wal: bool = True,
    ignore_residual_for_mutant: Callable[[str], bool] | None = None,
) -> EquivalenceResult:
    """Check ``resumed ≡_clean clean`` (exact tree, bytes, manifests, allocator)."""
    ltree = resumed.snapshot_tree(exclude_wal=ignore_wal)
    rtree = clean.snapshot_tree(exclude_wal=ignore_wal)
    if ignore_residual_for_mutant is not None:
        ltree = {k: v for k, v in ltree.items() if not ignore_residual_for_mutant(k)}
        rtree = {k: v for k, v in rtree.items() if not ignore_residual_for_mutant(k)}
    missing = tuple(sorted(rtree.keys() - ltree.keys()))
    extra = tuple(sorted(ltree.keys() - rtree.keys()))
    diffs = tuple(sorted(k for k in (ltree.keys() & rtree.keys()) if ltree[k] != rtree[k]))
    mdiffs = tuple(
        _compare_manifests(resumed, clean, manifest_paths, require_order=require_manifest_order)
    )
    aissues = tuple(_check_alloc_injective(resumed))
    holds = not (missing or extra or diffs or mdiffs or aissues)
    reason = "exact clean-equivalence" if holds else _summarize_eq_failure(
        missing, extra, diffs, mdiffs, aissues
    )
    return EquivalenceResult(
        relation="clean",
        holds=holds,
        answer_kind="witnessed",
        reason=reason,
        missing=missing,
        extra=extra,
        content_diffs=diffs,
        manifest_diffs=mdiffs,
        alloc_issues=aissues,
        assumptions=("closed_world", "finite_execution_pair"),
    )


def check_residual_equivalence(
    resumed: WorldState,
    clean: WorldState,
    *,
    residual_predicate: Callable[[str], bool],
    manifest_paths: Sequence[str] = (),
    require_manifest_order: bool = True,
    ignore_wal: bool = True,
) -> EquivalenceResult:
    """Check ``resumed ≡_res(S) clean``.

    Outside residual family ``S``: exact tree & byte equality.
    Inside ``S``: every clean path exists with exact bytes in ``resumed``, and
    any extra stale paths lie strictly within ``S``.
    """
    ltree = resumed.snapshot_tree(exclude_wal=ignore_wal)
    rtree = clean.snapshot_tree(exclude_wal=ignore_wal)
    l_owned = {k: v for k, v in ltree.items() if not residual_predicate(k)}
    r_owned = {k: v for k, v in rtree.items() if not residual_predicate(k)}
    l_res = {k: v for k, v in ltree.items() if residual_predicate(k)}
    r_res = {k: v for k, v in rtree.items() if residual_predicate(k)}

    missing = tuple(sorted((r_owned.keys() - l_owned.keys()) | (r_res.keys() - l_res.keys())))
    extra = tuple(sorted(l_owned.keys() - r_owned.keys()))
    diffs = tuple(
        sorted(
            [k for k in (l_owned.keys() & r_owned.keys()) if l_owned[k] != r_owned[k]]
            + [k for k in (l_res.keys() & r_res.keys()) if l_res[k] != r_res[k]]
        )
    )
    stale = tuple(sorted(l_res.keys() - r_res.keys()))
    mdiffs = tuple(
        _compare_manifests(resumed, clean, manifest_paths, require_order=require_manifest_order)
    )
    aissues = tuple(_check_alloc_injective(resumed))
    holds = not (missing or extra or diffs or mdiffs or aissues)
    reason = (
        f"residual-equivalent ({len(stale)} stale file(s) confined to residual set)"
        if holds
        else _summarize_eq_failure(missing, extra, diffs, mdiffs, aissues)
    )
    return EquivalenceResult(
        relation="residual",
        holds=holds,
        answer_kind="conditional",
        reason=reason,
        missing=missing,
        extra=extra,
        content_diffs=diffs,
        manifest_diffs=mdiffs,
        alloc_issues=aissues,
        residual_stale=stale,
        assumptions=("closed_world", "residual_family_declared", "finite_execution_pair"),
    )


def check_interleaving_bisimulation(
    state_a: WorldState,
    state_b: WorldState,
    *,
    manifest_paths: Sequence[str] = (),
    order_sensitive: bool = True,
    ignore_wal: bool = True,
) -> EquivalenceResult:
    """Check ``state_a ≈_α state_b`` across parallel schedules."""
    atree = state_a.snapshot_tree(exclude_wal=ignore_wal)
    btree = state_b.snapshot_tree(exclude_wal=ignore_wal)
    missing = tuple(sorted(btree.keys() - atree.keys()))
    extra = tuple(sorted(atree.keys() - btree.keys()))
    diffs = tuple(sorted(k for k in (atree.keys() & btree.keys()) if atree[k] != btree[k]))
    mdiffs = tuple(
        _compare_manifests(state_a, state_b, manifest_paths, require_order=order_sensitive)
    )
    aissues = tuple(_check_alloc_injective(state_a) + _check_alloc_injective(state_b))
    holds = not (missing or extra or diffs or mdiffs or aissues)
    reason = "bisimilar across interleaving" if holds else _summarize_eq_failure(
        missing, extra, diffs, mdiffs, aissues
    )
    return EquivalenceResult(
        relation="bisimulation",
        holds=holds,
        answer_kind="witnessed",
        reason=reason,
        missing=missing,
        extra=extra,
        content_diffs=diffs,
        manifest_diffs=mdiffs,
        alloc_issues=aissues,
        assumptions=("closed_world", "finite_schedule_pair"),
    )


def _summarize_eq_failure(
    missing: tuple[str, ...],
    extra: tuple[str, ...],
    diffs: tuple[str, ...],
    mdiffs: tuple[str, ...],
    aissues: tuple[str, ...],
) -> str:
    parts = []
    if missing:
        parts.append(f"missing={list(missing[:3])}")
    if extra:
        parts.append(f"extra={list(extra[:3])}")
    if diffs:
        parts.append(f"content_diffs={list(diffs[:3])}")
    if mdiffs:
        parts.append(f"manifest_diffs={list(mdiffs[:2])}")
    if aissues:
        parts.append(f"alloc_issues={list(aissues[:2])}")
    return "; ".join(parts)


# ---------------------------------------------------------------------------
# Independent operational trace checker (ZERO calls to wend.effects / relate)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TraceViolation:
    kind: str
    seq: int
    detail: str
    actors: tuple[str, ...] = ()
    path: str | None = None


@dataclass(frozen=True)
class TraceAuditReport:
    ok: bool
    violations: tuple[TraceViolation, ...]
    events_checked: int
    answer_kind: AnswerKind = "witnessed"
    assumptions: tuple[str, ...] = ("finite_observed_trace_only",)


def _is_temp_path(path: str) -> bool:
    return path.endswith(".tmp") or path.endswith(".rowgroups")


def audit_trace(
    state: WorldState,
    *,
    manifest_paths: Sequence[str] = (),
    data_prefixes: Sequence[str] = (),
    allow_temp_leftovers: bool = False,
    track_inodes: bool = True,
    track_symlinks: bool = True,
    check_partial_reads: bool = True,
    check_external_interference: bool = True,
    check_manifest_tails: bool = True,
    check_alloc_injectivity: bool = True,
    check_orphan_numbered: bool = True,
) -> TraceAuditReport:
    """Audit raw micro-step trace independently of static rules or protocols.

    The optional boolean flags default to ``True`` and exist so deterministic
    mutants can explicitly demonstrate what each check catches.
    """
    violations: list[TraceViolation] = []
    # Track last writer per path and per inode inside the current concurrent window
    group_writes_by_path: dict[tuple[str, str], tuple[str, str, int]] = {}
    group_writes_by_ino: dict[tuple[str, int], tuple[str, str, int]] = {}
    external_touched_paths: set[str] = set()
    external_touched_inodes: set[int] = set()
    alloc_by_pool: dict[str, dict[int, str]] = {}
    pending_allocs: list[tuple[int, str, str, int, str]] = []

    for te in state.trace:
        ev = te.event
        if isinstance(ev, Crash):
            group_writes_by_path.clear()
            group_writes_by_ino.clear()
            if ev.reset_volatile_alloc:
                pending_allocs.clear()
            continue

        rp = te.resolved_path if track_symlinks else _event_lexical_path(ev)
        lex_path = _event_lexical_path(ev) or ""

        if isinstance(ev, ExternalMutate):
            if rp is not None:
                external_touched_paths.add(rp)
            if te.inode_id is not None:
                external_touched_inodes.add(te.inode_id)
            if check_external_interference:
                violations.append(
                    TraceViolation(
                        kind="external_interference",
                        seq=te.seq,
                        detail=f"external writer {ev.writer!r} performed {ev.op} on {rp}",
                        actors=(ev.writer,),
                        path=rp,
                    )
                )
            continue

        if isinstance(ev, ReadFile):
            if check_partial_reads and (te.partial_seen or te.torn_seen):
                what = "torn manifest" if te.torn_seen else "partial write"
                violations.append(
                    TraceViolation(
                        kind="partial_read",
                        seq=te.seq,
                        detail=f"actor {ev.actor!r} read {what} at {rp}",
                        actors=(ev.actor,),
                        path=rp,
                    )
                )
            if check_external_interference and (
                (rp in external_touched_paths)
                or (track_inodes and te.inode_id in external_touched_inodes)
            ):
                violations.append(
                    TraceViolation(
                        kind="external_read_race",
                        seq=te.seq,
                        detail=f"actor {ev.actor!r} read externally mutated {rp}",
                        actors=(ev.actor,),
                        path=rp,
                    )
                )
            continue

        if isinstance(ev, AllocNext) and te.alloc_value is not None:
            if check_alloc_injectivity:
                pending_allocs.append((te.seq, ev.actor, ev.pool, te.alloc_value, ev.key))
            continue

        if isinstance(ev, (AppendManifest, WriteWalIntent)) and not te.torn_seen:
            if check_alloc_injectivity and pending_allocs:
                for pseq, pactor, ppool, pval, pkey in pending_allocs:
                    pool_map = alloc_by_pool.setdefault(ppool, {})
                    prev_key = pool_map.get(pval)
                    if prev_key is not None and prev_key != pkey:
                        violations.append(
                            TraceViolation(
                                kind="alloc_non_injective",
                                seq=pseq,
                                detail=(
                                    f"pool {ppool!r} reused {pval} for "
                                    f"{prev_key!r} and {pkey!r}"
                                ),
                                actors=(pactor,),
                            )
                        )
                    pool_map[pval] = pkey
                pending_allocs.clear()
            if isinstance(ev, WriteWalIntent):
                continue

        if isinstance(ev, (WriteTmp, DirectWrite, AtomicRename, AppendManifest, Unlink)):
            if check_external_interference and (
                (rp in external_touched_paths)
                or (track_inodes and te.inode_id in external_touched_inodes)
            ):
                violations.append(
                    TraceViolation(
                        kind="external_write_race",
                        seq=te.seq,
                        detail=f"actor {ev.actor!r} mutated externally touched {rp}",
                        actors=(ev.actor,),
                        path=rp,
                    )
                )

            if te.concurrent_group is not None:
                reported_seq = False
                if rp is not None:
                    prev = group_writes_by_path.get((te.concurrent_group, rp))
                    if prev is not None and prev[0] != ev.actor:
                        prev_actor, prev_lex, prev_seq = prev
                        is_alias = prev_lex != lex_path
                        vkind = "alias_collision" if is_alias else "write_write_conflict"
                        violations.append(
                            TraceViolation(
                                kind=vkind,
                                seq=te.seq,
                                detail=(
                                    f"{prev_actor} (seq {prev_seq}, {prev_lex}) and "
                                    f"{ev.actor} (seq {te.seq}, {lex_path}) "
                                    f"both mutated path {rp} in group {te.concurrent_group!r}"
                                ),
                                actors=(prev_actor, ev.actor),
                                path=rp,
                            )
                        )
                        reported_seq = True
                    group_writes_by_path[(te.concurrent_group, rp)] = (
                        ev.actor,
                        lex_path,
                        te.seq,
                    )
                if track_inodes and te.inode_id is not None:
                    prev_i = group_writes_by_ino.get((te.concurrent_group, te.inode_id))
                    if not reported_seq and prev_i is not None and prev_i[0] != ev.actor:
                        prev_actor, prev_lex, prev_seq = prev_i
                        is_alias = prev_lex != lex_path
                        vkind = "alias_collision" if is_alias else "write_write_conflict"
                        violations.append(
                            TraceViolation(
                                kind=vkind,
                                seq=te.seq,
                                detail=(
                                    f"{prev_actor} (seq {prev_seq}, {prev_lex}) and "
                                    f"{ev.actor} (seq {te.seq}, {lex_path}) "
                                    f"both mutated inode {te.inode_id} in group {te.concurrent_group!r}"
                                ),
                                actors=(prev_actor, ev.actor),
                                path=rp,
                            )
                        )
                    group_writes_by_ino[(te.concurrent_group, te.inode_id)] = (
                        ev.actor,
                        lex_path,
                        te.seq,
                    )

    if not allow_temp_leftovers:
        for path in state.list_files("/"):
            if _is_temp_path(path):
                violations.append(
                    TraceViolation(
                        kind="uncleaned_temp",
                        seq=len(state.trace),
                        detail=f"leftover temp/passing file {path}",
                        path=path,
                    )
                )

    if check_manifest_tails:
        for mp in manifest_paths:
            _, torn = state.parse_jsonl(mp)
            if torn:
                violations.append(
                    TraceViolation(
                        kind="torn_manifest",
                        seq=len(state.trace),
                        detail=f"manifest {mp} has torn JSONL tail",
                        path=mp,
                    )
                )

    if check_orphan_numbered and manifest_paths and data_prefixes:
        # Check that every numbered chunk_N.parquet in data_prefixes is logged
        logged_nums: set[tuple[str, int]] = set()
        for mp in manifest_paths:
            if not mp.endswith("manifest.jsonl"):
                continue
            set_dir = posixpath.dirname(mp)
            entries, _ = state.parse_jsonl(mp)
            for e in entries:
                if "number" in e:
                    logged_nums.add((set_dir, int(e["number"])))
        for pfx in data_prefixes:
            for fpath in state.list_files(pfx):
                base = posixpath.basename(fpath)
                if "/routed/" in fpath or not base.startswith("chunk_"):
                    continue
                stem = base.removesuffix(".parquet").removesuffix(".json")
                num_str = stem.removeprefix("chunk_")
                if num_str.isdigit():
                    num = int(num_str)
                    if (pfx, num) not in logged_nums:
                        violations.append(
                            TraceViolation(
                                kind="orphan_moved_file",
                                seq=len(state.trace),
                                detail=f"numbered file {fpath} has no manifest entry",
                                path=fpath,
                            )
                        )

    return TraceAuditReport(
        ok=not violations,
        violations=tuple(violations),
        events_checked=len(state.trace),
        answer_kind="witnessed",
        assumptions=("finite_observed_trace_only",),
    )


def _event_lexical_path(ev: Event) -> str | None:
    if isinstance(ev, (Mkdir, WriteTmp, DirectWrite, Unlink, ReadFile, ExternalMutate)):
        return _norm(ev.path)
    if isinstance(ev, AtomicRename):
        return _norm(ev.dst)
    if isinstance(ev, (AppendManifest, RepairManifestTail)):
        return _norm(ev.log_path)
    if isinstance(ev, WriteWalIntent):
        return _norm(ev.wal_path)
    if isinstance(ev, AliasLink):
        return _norm(ev.link_path)
    return None


# ---------------------------------------------------------------------------
# Pipeline A: Wikidata-pq shape (parallel WRITE + serial COLLECT + allocator)
# ---------------------------------------------------------------------------


BUILT_TABLES = ("claims", "entities")
TERM_TABLES = ("labels", "descriptions", "aliases", "links")


@dataclass(frozen=True)
class ChunkSpec:
    """Data-dependent specification of one Wikidata-pq chunk."""

    chunk_id: int
    kind: str  # "m", "s", "b", "x", etc.
    has_main: bool
    has_scholar: bool
    main_built: tuple[str, ...] = BUILT_TABLES
    scholar_built: tuple[str, ...] = BUILT_TABLES
    main_json_only_terms: tuple[str, ...] = ()
    scholar_json_only_terms: tuple[str, ...] = ()
    main_ref_key: str = ""
    scholar_ref_key: str = ""
    payload_tag: str = ""

    def __post_init__(self) -> None:
        if not self.payload_tag:
            object.__setattr__(self, "payload_tag", f"{self.kind}:c{self.chunk_id}")


def make_chunk_spec(
    chunk_id: int,
    kind: str,
    *,
    ref_version: str = "v1",
    payload_tag: str | None = None,
) -> ChunkSpec:
    """Construct a chunk spec matching ``bench/runs_wikidata_pq.py`` shapes.

    - ``"m"``: main only (scholar absent)
    - ``"s"``: scholar only (main absent)
    - ``"b"``: both main and scholar, all tables parquet
    - ``"x"``: both, with a misfit claim (``claims`` omitted) and JSON-only
      fallback on ``labels``
    """
    tag = payload_tag or f"{kind}:{ref_version}:c{chunk_id}"
    base = chunk_id * 4 + 1
    ref_key = f"4-Q{base}-Q{base + 3}" if ref_version == "v1" else f"4-Q{base + 100}-Q{base + 103}"
    if kind == "m":
        return ChunkSpec(
            chunk_id=chunk_id,
            kind=kind,
            has_main=True,
            has_scholar=False,
            main_ref_key=f"{ref_key}.parquet",
            payload_tag=tag,
        )
    if kind == "s":
        return ChunkSpec(
            chunk_id=chunk_id,
            kind=kind,
            has_main=False,
            has_scholar=True,
            scholar_ref_key=f"{ref_key}.parquet",
            payload_tag=tag,
        )
    if kind == "b":
        return ChunkSpec(
            chunk_id=chunk_id,
            kind=kind,
            has_main=True,
            has_scholar=True,
            main_ref_key=f"{ref_key}.parquet",
            scholar_ref_key=f"{ref_key}.parquet",
            payload_tag=tag,
        )
    if kind == "x":
        return ChunkSpec(
            chunk_id=chunk_id,
            kind=kind,
            has_main=True,
            has_scholar=True,
            main_built=("entities",),  # misfit claims dropped
            scholar_built=BUILT_TABLES,
            main_json_only_terms=("labels",),  # JSON fallback
            main_ref_key=f"{ref_key}.parquet",
            scholar_ref_key=f"{ref_key}.parquet",
            payload_tag=tag,
        )
    raise ValueError(f"unknown chunk kind {kind!r}")


@dataclass(frozen=True)
class WikidataLayout:
    root: str = "/releases"
    release: str = "20260101"

    def set_dir(self, name: str) -> str:
        suffix = "" if name == "main" else "-scholar"
        return f"{self.root}/{self.release}{suffix}/data"

    def routed_dir(self, name: str) -> str:
        return f"{self.set_dir(name)}/routed"

    def refs_dir(self, name: str) -> str:
        suffix = "" if name == "main" else "-scholar"
        return f"{self.root}/{self.release}{suffix}/claims_refs"

    def manifest_path(self, name: str) -> str:
        return f"{self.set_dir(name)}/manifest.jsonl"

    def split_log_path(self) -> str:
        return f"{self.set_dir('main')}/manifest.split.jsonl"

    def wal_path(self) -> str:
        return f"{self.set_dir('main')}/.wal/split.wal.jsonl"

    def all_manifests(self) -> tuple[str, ...]:
        return (
            self.manifest_path("main"),
            self.manifest_path("scholar"),
            self.split_log_path(),
        )

    def data_dirs(self) -> tuple[str, ...]:
        return (self.set_dir("main"), self.set_dir("scholar"))

    def is_residual_path(self, path: str) -> bool:
        return "/claims_refs/" in path


def _expected_routed_files(
    layout: WikidataLayout, spec: ChunkSpec, set_name: str
) -> dict[str, bytes]:
    present = spec.has_main if set_name == "main" else spec.has_scholar
    if not present:
        return {}
    routed = layout.routed_dir(set_name)
    cid = spec.chunk_id
    out: dict[str, bytes] = {
        f"{routed}/chunk_{cid}.parquet": f"part:{spec.payload_tag}:{set_name}".encode()
    }
    built = spec.main_built if set_name == "main" else spec.scholar_built
    json_only = (
        spec.main_json_only_terms if set_name == "main" else spec.scholar_json_only_terms
    )
    for t in built:
        out[f"{routed}/{t}/chunk_{cid}.parquet"] = (
            f"{t}:{spec.payload_tag}:{set_name}".encode()
        )
    for t in TERM_TABLES:
        out[f"{routed}/{t}/chunk_{cid}.json"] = (
            f"{t}-idx:{spec.payload_tag}:{set_name}".encode()
        )
        if t not in json_only:
            out[f"{routed}/{t}/chunk_{cid}.parquet"] = (
                f"{t}:{spec.payload_tag}:{set_name}".encode()
            )
    return out


def _possible_routed_paths(layout: WikidataLayout, chunk_id: int, set_name: str) -> list[str]:
    routed = layout.routed_dir(set_name)
    paths = [f"{routed}/chunk_{chunk_id}.parquet"]
    for t in BUILT_TABLES:
        paths.append(f"{routed}/{t}/chunk_{chunk_id}.parquet")
    for t in TERM_TABLES:
        paths.append(f"{routed}/{t}/chunk_{chunk_id}.parquet")
        paths.append(f"{routed}/{t}/chunk_{chunk_id}.json")
    return paths


def _expected_refs_files(
    layout: WikidataLayout, spec: ChunkSpec, set_name: str
) -> dict[str, bytes]:
    present = spec.has_main if set_name == "main" else spec.has_scholar
    ref_key = spec.main_ref_key if set_name == "main" else spec.scholar_ref_key
    built = spec.main_built if set_name == "main" else spec.scholar_built
    if not present or not ref_key or "claims" not in built:
        return {}
    return {
        f"{layout.refs_dir(set_name)}/{ref_key}": (
            f"refs:{spec.payload_tag}:{set_name}".encode()
        )
    }


def plan_write_chunk(
    layout: WikidataLayout,
    spec: ChunkSpec,
    *,
    protocol: Protocol = "wal_idempotent",
    skip_replace_cleanup: bool = False,
    direct_write: bool = False,
) -> list[Event]:
    """Generate concrete micro-steps for ``WRITE(chunk)``."""
    actor = f"write_c{spec.chunk_id}"
    cid = spec.chunk_id
    events: list[Event] = []
    use_direct = direct_write or protocol == "naive"
    for set_name in ("main", "scholar"):
        routed = layout.routed_dir(set_name)
        events.append(Mkdir(actor, routed))
        files = _expected_routed_files(layout, spec, set_name)
        refs = _expected_refs_files(layout, spec, set_name)
        # Write part and table files
        for path, payload in sorted(files.items()):
            if use_direct:
                events.append(DirectWrite(actor, path, payload))
            else:
                tmp = path + ".tmp"
                events.append(WriteTmp(actor, tmp, payload))
                events.append(AtomicRename(actor, tmp, path))
        # Passing rowgroups file (when claims built)
        if any("/claims/" in p for p in files):
            rg = f"{routed}/claims/chunk_{cid}.rowgroups"
            events.append(WriteTmp(actor, rg, b"rowgroups"))
            events.append(Unlink(actor, rg, missing_ok=True))
        # Unreplaceable open claims_refs (with open .tmp!)
        for rpath, rpayload in sorted(refs.items()):
            if use_direct:
                events.append(DirectWrite(actor, rpath, rpayload))
            else:
                rtmp = rpath.removesuffix(".parquet") + ".tmp"
                events.append(WriteTmp(actor, rtmp, rpayload))
                events.append(AtomicRename(actor, rtmp, rpath))
        # Replace cleanup of stale chunk-owned routed files (never claims_refs/)
        if protocol != "naive" and not skip_replace_cleanup:
            keep = set(files.keys())
            for candidate in _possible_routed_paths(layout, cid, set_name):
                if candidate not in keep:
                    events.append(Unlink(actor, candidate, missing_ok=True))
    return events


def _existing_moved_pairs(
    layout: WikidataLayout,
    spec: ChunkSpec,
    set_name: str,
    num: int,
) -> list[tuple[str, str]]:
    routed = layout.routed_dir(set_name)
    data = layout.set_dir(set_name)
    pairs: list[tuple[str, str]] = []
    for src in sorted(_expected_routed_files(layout, spec, set_name)):
        rel = src.removeprefix(routed + "/")
        dst_rel = rel.replace(f"chunk_{spec.chunk_id}.", f"chunk_{num}.")
        pairs.append((src, f"{data}/{dst_rel}"))
    return pairs


def _max_allocated_in_manifest(state: WorldState, manifest_path: str) -> int:
    entries, _ = state.parse_jsonl(manifest_path)
    if not entries:
        return 0
    return max(int(e["number"]) for e in entries if "number" in e) + 1


def _logged_chunks(state: WorldState, split_log: str) -> set[int]:
    entries, _ = state.parse_jsonl(split_log)
    return {int(e["chunk"]) for e in entries if "chunk" in e}


def _logged_set_chunks(state: WorldState, manifest_path: str) -> dict[int, int]:
    entries, _ = state.parse_jsonl(manifest_path)
    return {int(e["chunk"]): int(e["number"]) for e in entries if "chunk" in e and "number" in e}


def run_wikidata_pipeline(
    layout: WikidataLayout,
    chunks: Sequence[ChunkSpec],
    *,
    protocol: Protocol = "wal_idempotent",
    initial_state: WorldState | None = None,
    resume_mode: bool = False,
    skip_torn_tail_repair: bool = False,
    skip_wal_intent: bool = False,
    skip_manifest_dedup: bool = False,
    skip_replace_cleanup: bool = False,
    direct_write: bool = False,
    non_injective_alloc: bool = False,
) -> WorldState:
    """Execute full ``WRITE -> COLLECT`` Wikidata-pq pipeline on ``state``."""
    state = initial_state if initial_state is not None else WorldState()
    split_log = layout.split_log_path()
    wal_path = layout.wal_path()

    # Step 1 on resume under wal_idempotent: repair torn manifest & WAL tails
    # and clean up any orphaned temp/passing files from interrupted WRITEs.
    if resume_mode and protocol == "wal_idempotent":
        if not skip_torn_tail_repair:
            for mp in (*layout.all_manifests(), wal_path):
                apply_event(state, RepairManifestTail("recover", mp))
        for p in list(state.list_files(layout.root)):
            if _is_temp_path(p):
                apply_event(state, Unlink("recover", p, missing_ok=True))

    # Read committed state after tail repair
    committed_chunks = _logged_chunks(state, split_log) if resume_mode else set()
    main_logged = _logged_set_chunks(state, layout.manifest_path("main")) if resume_mode else {}
    scholar_logged = (
        _logged_set_chunks(state, layout.manifest_path("scholar")) if resume_mode else {}
    )

    # Read WAL intents (for post-rename pre-manifest crash recovery)
    wal_intents: dict[int, dict[str, Any]] = {}
    if resume_mode and protocol == "wal_idempotent" and not skip_wal_intent:
        entries, _ = state.parse_jsonl(wal_path)
        for e in entries:
            if e.get("phase") == "intent" and "chunk" in e:
                wal_intents[int(e["chunk"])] = e

    # Restore durable allocator floor from manifests + WAL intents
    if resume_mode and protocol == "wal_idempotent":
        for set_name, logged in (("main", main_logged), ("scholar", scholar_logged)):
            floor = _max_allocated_in_manifest(state, layout.manifest_path(set_name))
            for e in wal_intents.values():
                if set_name in e.get("numbers", {}):
                    floor = max(floor, int(e["numbers"][set_name]) + 1)
            state.alloc[set_name] = max(state.alloc.get(set_name, 0), floor)
            for c, n in logged.items():
                if (str(c), n) not in state.alloc_history.get(set_name, []):
                    state.alloc_history.setdefault(set_name, []).append((str(c), n))

    # Write phase: skip already committed chunks on resume
    for spec in chunks:
        if spec.chunk_id in committed_chunks:
            continue
        # If WAL intent already exists and files were moved out of routed/, don't rewrite!
        if spec.chunk_id in wal_intents:
            continue
        start_seq = len(state.trace)
        for ev in plan_write_chunk(
            layout,
            spec,
            protocol=protocol,
            skip_replace_cleanup=skip_replace_cleanup,
            direct_write=direct_write,
        ):
            apply_event(state, ev)
        w_entries = state.trace[start_seq:]
        state.receipts.append(
            RuntimeReceipt(
                actor=f"write_c{spec.chunk_id}",
                step="WRITE",
                key=str(spec.chunk_id),
                epoch=state.epoch,
                read_paths=(),
                written_paths=tuple(
                    te.resolved_path
                    for te in w_entries
                    if te.resolved_path
                    and isinstance(te.event, (AtomicRename, DirectWrite))
                ),
                written_inodes=tuple(
                    te.inode_id
                    for te in w_entries
                    if te.inode_id is not None
                    and isinstance(te.event, (AtomicRename, DirectWrite))
                ),
                deleted_paths=tuple(
                    te.resolved_path
                    for te in w_entries
                    if te.resolved_path and te.ok and isinstance(te.event, Unlink)
                ),
                alloc_pairs=(),
                manifest_offsets=(),
            )
        )

    # Serial COLLECT phase (in deterministic chunk order)
    for spec in chunks:
        cid = spec.chunk_id
        actor = f"collect_c{cid}"
        if cid in committed_chunks and not skip_manifest_dedup:
            continue

        # Recover from WAL intent if present
        intent = wal_intents.get(cid)
        if intent is not None:
            moves: list[tuple[str, str]] = [tuple(m) for m in intent["moves"]]
            numbers: dict[str, int] = dict(intent["numbers"])
            for src, dst in moves:
                _, src_ino = state.lookup(src)
                _, dst_ino = state.lookup(dst)
                if src_ino is not None:
                    apply_event(state, AtomicRename(actor, src, dst))
                elif dst_ino is None:
                    raise RuntimeError(f"WAL recovery missing both {src} and {dst}")
            for set_name, num in sorted(numbers.items()):
                mp = layout.manifest_path(set_name)
                already = (
                    (cid in _logged_set_chunks(state, mp))
                    if not skip_manifest_dedup
                    else False
                )
                if not already:
                    apply_event(
                        state, AppendManifest(actor, mp, {"chunk": cid, "number": num})
                    )
            already_split = (
                (cid in _logged_chunks(state, split_log))
                if not skip_manifest_dedup
                else False
            )
            if not already_split:
                apply_event(
                    state,
                    AppendManifest(actor, split_log, {"chunk": cid, "numbers": numbers}),
                )
            continue

        # Allocate next number per present set
        numbers = {}
        all_moves: list[tuple[str, str]] = []
        for set_name in ("main", "scholar"):
            present = spec.has_main if set_name == "main" else spec.has_scholar
            if not present:
                continue
            if non_injective_alloc:
                num = 0  # Mutant M06: always reuses 0
                state.alloc_history.setdefault(set_name, []).append((str(cid), num))
            else:
                te = apply_event(state, AllocNext(actor, set_name, str(cid)))
                assert te.alloc_value is not None
                num = te.alloc_value
            numbers[set_name] = num
            all_moves.extend(_expected_moves_for_set(layout, spec, set_name, num))

        # Write-ahead intent before moving files
        if protocol == "wal_idempotent" and not skip_wal_intent:
            apply_event(
                state,
                WriteWalIntent(
                    actor,
                    wal_path,
                    {
                        "phase": "intent",
                        "chunk": cid,
                        "numbers": numbers,
                        "moves": [[s, d] for s, d in all_moves],
                    },
                ),
            )

        # Atomic move from routed/ -> numbered data/
        for src, dst in all_moves:
            apply_event(state, AtomicRename(actor, src, dst))

        # Append per-set manifest + split log
        for set_name, num in sorted(numbers.items()):
            mp = layout.manifest_path(set_name)
            apply_event(
                state, AppendManifest(actor, mp, {"chunk": cid, "number": num})
            )
        apply_event(
            state,
            AppendManifest(actor, split_log, {"chunk": cid, "numbers": numbers}),
        )

    return state


def _expected_moves_for_set(
    layout: WikidataLayout, spec: ChunkSpec, set_name: str, num: int
) -> list[tuple[str, str]]:
    return _existing_moved_pairs(layout, spec, set_name, num)


def _expected_chunks_after_crash(
    state_at_cut: WorldState,
    layout: WikidataLayout,
    initial_chunks: Sequence[ChunkSpec],
    resumed_chunks: Sequence[ChunkSpec],
    protocol: Protocol,
) -> list[ChunkSpec]:
    """Compute the true specification committed before cut + resumed after cut."""
    # For clean commit-boundary equivalence, any chunk already fully logged in
    # manifest.split.jsonl (or having a durable WAL intent) retains its initial
    # spec; uncommitted chunks take their resumed spec.
    committed = _logged_chunks(state_at_cut, layout.split_log_path())
    wal_chunks: set[int] = set()
    if protocol == "wal_idempotent":
        entries, _ = state_at_cut.parse_jsonl(layout.wal_path())
        wal_chunks = {int(e["chunk"]) for e in entries if e.get("phase") == "intent"}
    init_by_id = {c.chunk_id: c for c in initial_chunks}
    out: list[ChunkSpec] = []
    for rspec in resumed_chunks:
        if rspec.chunk_id in committed or rspec.chunk_id in wal_chunks:
            out.append(init_by_id[rspec.chunk_id])
        else:
            out.append(rspec)
    return out


@dataclass(frozen=True)
class CrashCutOutcome:
    cut_index: int
    event_desc: str
    holds_clean: bool
    holds_residual: bool
    residual_stale: tuple[str, ...]
    reason: str
    audit_ok: bool


def run_exhaustive_wikidata_crashes(
    layout: WikidataLayout,
    initial_chunks: Sequence[ChunkSpec],
    resumed_chunks: Sequence[ChunkSpec],
    *,
    protocol: Protocol = "wal_idempotent",
    inject_torn_on_manifest: bool = False,
    skip_torn_tail_repair: bool = False,
    skip_wal_intent: bool = False,
    skip_manifest_dedup: bool = False,
    skip_replace_cleanup: bool = False,
) -> list[CrashCutOutcome]:
    """Crash after every single micro-step of ``initial_chunks`` and resume on ``resumed_chunks``."""
    base_state = run_wikidata_pipeline(layout, initial_chunks, protocol=protocol)
    total_steps = len(base_state.trace)
    outcomes: list[CrashCutOutcome] = []

    for cut in range(total_steps + 1):
        # Replay exact prefix [0, cut)
        cut_state = WorldState()
        for te in base_state.trace[:cut]:
            ev = te.event
            if inject_torn_on_manifest and cut > 0 and te.seq == cut - 1 and isinstance(
                ev, (AppendManifest, WriteWalIntent)
            ):
                if isinstance(ev, AppendManifest):
                    ev = AppendManifest(ev.actor, ev.log_path, ev.entry, torn=True)
            apply_event(cut_state, ev)

        event_desc = (
            "initial"
            if cut == 0
            else f"{base_state.trace[cut - 1].event.kind}:{base_state.trace[cut - 1].detail}"
        )
        expected_specs = _expected_chunks_after_crash(
            cut_state, layout, initial_chunks, resumed_chunks, protocol
        )
        clean_ref = run_wikidata_pipeline(layout, expected_specs, protocol="wal_idempotent")

        apply_event(cut_state, Crash(cut_id=f"cut_{cut}", reset_volatile_alloc=True))
        resumed = run_wikidata_pipeline(
            layout,
            resumed_chunks,
            protocol=protocol,
            initial_state=cut_state,
            resume_mode=True,
            skip_torn_tail_repair=skip_torn_tail_repair,
            skip_wal_intent=skip_wal_intent,
            skip_manifest_dedup=skip_manifest_dedup,
            skip_replace_cleanup=skip_replace_cleanup,
        )
        eq_clean = check_clean_equivalence(
            resumed, clean_ref, manifest_paths=layout.all_manifests()
        )
        eq_res = check_residual_equivalence(
            resumed,
            clean_ref,
            residual_predicate=layout.is_residual_path,
            manifest_paths=layout.all_manifests(),
        )
        audit = audit_trace(
            resumed,
            manifest_paths=layout.all_manifests(),
            data_prefixes=layout.data_dirs(),
        )
        outcomes.append(
            CrashCutOutcome(
                cut_index=cut,
                event_desc=event_desc,
                holds_clean=eq_clean.holds,
                holds_residual=eq_res.holds,
                residual_stale=eq_res.residual_stale,
                reason=eq_res.reason if not eq_res.holds else eq_clean.reason,
                audit_ok=audit.ok,
            )
        )
    return outcomes


# ---------------------------------------------------------------------------
# Interleaving runner (WRITE ∥ WRITE, WRITE ∥ COLLECT, COLLECT ∥ COLLECT)
# ---------------------------------------------------------------------------


def interleave_streams(
    streams: Mapping[str, Sequence[Event]],
    *,
    schedule: Literal["sequential", "round_robin", "reverse", "interleave_pairs"] = "round_robin",
    group: str = "par",
    initial_state: WorldState | None = None,
) -> WorldState:
    """Execute labeled event streams under a deterministic interleaving policy."""
    state = initial_state if initial_state is not None else WorldState()
    names = list(streams.keys())
    if schedule == "reverse":
        names = list(reversed(names))
    if schedule in ("sequential", "reverse"):
        for n in names:
            for ev in streams[n]:
                apply_event(state, ev, concurrent_group=group)
        return state
    if schedule == "round_robin":
        ptrs = dict.fromkeys(names, 0)
        while any(ptrs[n] < len(streams[n]) for n in names):
            for n in names:
                if ptrs[n] < len(streams[n]):
                    apply_event(state, streams[n][ptrs[n]], concurrent_group=group)
                    ptrs[n] += 1
        return state
    # interleave_pairs: yield every 2 steps per stream
    ptrs = dict.fromkeys(names, 0)
    while any(ptrs[n] < len(streams[n]) for n in names):
        for n in names:
            for _ in range(2):
                if ptrs[n] < len(streams[n]):
                    apply_event(state, streams[n][ptrs[n]], concurrent_group=group)
                    ptrs[n] += 1
    return state


# ---------------------------------------------------------------------------
# Pipeline B: NYC Taxi shape (parallel partition -> dynamic compact -> purge)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TaxiMonthSpec:
    """Raw monthly TLC file with possibly spilled pickup months."""

    service: str
    file_year: int
    file_month: int
    spilled: Mapping[tuple[int, int], bytes]

    @property
    def key(self) -> str:
        return f"{self.service}_{self.file_year:04d}-{self.file_month:02d}"


@dataclass(frozen=True)
class TaxiLayout:
    root: str = "/lake"

    def raw_path(self, s: str, fy: int, fm: int) -> str:
        return f"{self.root}/raw/{s}/{s}_tripdata_{fy:04d}-{fm:02d}.parquet"

    def month_dir(self, s: str, y: int, m: int) -> str:
        return f"{self.root}/trips/service={s}/year={y:04d}/month={m:02d}"

    def trip_path(self, s: str, y: int, m: int, fy: int, fm: int, *, naive: bool = False) -> str:
        if naive:
            return f"{self.month_dir(s, y, m)}/part-0.parquet"
        return f"{self.month_dir(s, y, m)}/from-{fy:04d}-{fm:02d}.parquet"

    def monthly_path(self, s: str, y: int, m: int) -> str:
        return f"{self.root}/monthly/{s}/{y:04d}-{m:02d}.parquet"

    def wal_path(self) -> str:
        return f"{self.root}/.wal/taxi.wal.jsonl"


def seed_taxi_raw(state: WorldState, layout: TaxiLayout, specs: Sequence[TaxiMonthSpec]) -> None:
    for sp in specs:
        payload = json.dumps(
            {f"{y:04d}-{m:02d}": v.decode("utf-8") for (y, m), v in sorted(sp.spilled.items())},
            sort_keys=True,
        ).encode("utf-8")
        apply_event(state, DirectWrite("seed", layout.raw_path(sp.service, sp.file_year, sp.file_month), payload))


def plan_taxi_partition(
    layout: TaxiLayout,
    spec: TaxiMonthSpec,
    *,
    naive: bool = False,
    protocol: Protocol = "wal_idempotent",
    existing_trip_paths: Sequence[str] = (),
) -> list[Event]:
    actor = f"part_{spec.key}"
    events: list[Event] = [
        ReadFile(actor, layout.raw_path(spec.service, spec.file_year, spec.file_month))
    ]
    keep: set[str] = set()
    for (y, m), payload in sorted(spec.spilled.items()):
        dst = layout.trip_path(spec.service, y, m, spec.file_year, spec.file_month, naive=naive)
        keep.add(dst)
        if protocol == "naive":
            events.append(DirectWrite(actor, dst, payload))
        else:
            tmp = dst + ".tmp"
            events.append(WriteTmp(actor, tmp, payload))
            events.append(AtomicRename(actor, tmp, dst))
    # Replace cleanup: remove any previously spilled partition owned by this source file
    if not naive and protocol != "naive":
        suffix = f"/from-{spec.file_year:04d}-{spec.file_month:02d}.parquet"
        svc_prefix = f"{layout.root}/trips/service={spec.service}/"
        for p in sorted(existing_trip_paths):
            if p.startswith(svc_prefix) and p.endswith(suffix) and p not in keep:
                events.append(Unlink(actor, p, missing_ok=True))
    return events


def discover_materialized_months(
    state: WorldState, layout: TaxiLayout
) -> list[tuple[str, int, int, list[str]]]:
    """Dynamically discover non-empty ``(service, year, month)`` directories."""
    groups: dict[tuple[str, int, int], list[str]] = {}
    prefix = f"{layout.root}/trips/"
    for path in state.list_files(prefix):
        if path.endswith(".tmp"):
            continue
        rel = path.removeprefix(prefix)
        parts = rel.split("/")
        if len(parts) != 4:
            continue
        svc = parts[0].removeprefix("service=")
        y = int(parts[1].removeprefix("year="))
        m = int(parts[2].removeprefix("month="))
        groups.setdefault((svc, y, m), []).append(path)
    return [(s, y, m, sorted(ps)) for (s, y, m), ps in sorted(groups.items())]


def run_taxi_pipeline(
    layout: TaxiLayout,
    specs: Sequence[TaxiMonthSpec],
    *,
    naive: bool = False,
    protocol: Protocol = "wal_idempotent",
    purge: bool = True,
    purge_before_compact: bool = False,
    initial_state: WorldState | None = None,
    resume_mode: bool = False,
    schedule: Literal["sequential", "round_robin", "reverse"] = "sequential",
) -> WorldState:
    """Execute ``parallel-partition -> dynamic-compact -> purge``."""
    state = initial_state if initial_state is not None else WorldState()
    if not resume_mode:
        seed_taxi_raw(state, layout, specs)

    existing_trips = state.list_files(f"{layout.root}/trips/")

    # Check raw availability before attempting partition
    part_streams: dict[str, list[Event]] = {}
    for sp in specs:
        raw_p = layout.raw_path(sp.service, sp.file_year, sp.file_month)
        _, ino = state.lookup(raw_p)
        if ino is None:
            # Cannot re-partition once raw source is purged!
            if resume_mode and purge:
                raise FileNotFoundError(
                    f"non-resumable state: raw source {raw_p} was already purged"
                )
            continue
        part_streams[sp.key] = plan_taxi_partition(
            layout,
            sp,
            naive=naive,
            protocol=protocol,
            existing_trip_paths=existing_trips,
        )

    interleave_streams(part_streams, schedule=schedule, group="partition", initial_state=state)

    if purge and purge_before_compact:
        # Mutant M09: destructive purge before compact reads trips/raw
        for sp in specs:
            apply_event(
                state,
                Unlink(
                    f"purge_{sp.key}",
                    layout.raw_path(sp.service, sp.file_year, sp.file_month),
                    missing_ok=True,
                ),
            )

    # Dynamic compact over materialized months only (no failure on empty months)
    materialized = discover_materialized_months(state, layout)
    # Track expected monthly paths for cleanup if a spilled month disappeared on rerun
    expected_monthly: set[str] = set()
    for svc, y, m, parts in materialized:
        actor = f"compact_{svc}_{y:04d}-{m:02d}"
        chunks_bytes: list[bytes] = []
        for p in parts:
            apply_event(state, ReadFile(actor, p))
            data, _ = state.read_bytes(p)
            chunks_bytes.append(f"{posixpath.basename(p)}={data.decode('utf-8')}".encode())
        payload = b"|".join(chunks_bytes)
        dst = layout.monthly_path(svc, y, m)
        expected_monthly.add(dst)
        if protocol == "naive":
            apply_event(state, DirectWrite(actor, dst, payload))
        else:
            tmp = dst + ".tmp"
            apply_event(state, WriteTmp(actor, tmp, payload))
            apply_event(state, AtomicRename(actor, tmp, dst))

    if protocol != "naive":
        for existing_m in state.list_files(f"{layout.root}/monthly/"):
            if existing_m.endswith(".tmp"):
                continue
            if existing_m not in expected_monthly:
                apply_event(state, Unlink("compact_gc", existing_m, missing_ok=True))

    if purge and not purge_before_compact:
        for sp in specs:
            apply_event(
                state,
                Unlink(
                    f"purge_{sp.key}",
                    layout.raw_path(sp.service, sp.file_year, sp.file_month),
                    missing_ok=True,
                ),
            )

    return state


def run_exhaustive_taxi_crashes(
    layout: TaxiLayout,
    initial_specs: Sequence[TaxiMonthSpec],
    resumed_specs: Sequence[TaxiMonthSpec],
    *,
    protocol: Protocol = "wal_idempotent",
    purge: bool = False,
) -> list[CrashCutOutcome]:
    """Crash after every micro-step of the taxi pipeline and resume on ``resumed_specs``."""
    base_state = run_taxi_pipeline(layout, initial_specs, protocol=protocol, purge=purge)
    clean_ref = run_taxi_pipeline(layout, resumed_specs, protocol="wal_idempotent", purge=purge)
    outcomes: list[CrashCutOutcome] = []

    seed_count = sum(1 for te in base_state.trace if te.event.actor == "seed")

    for cut in range(seed_count, len(base_state.trace) + 1):
        cut_state = WorldState()
        for te in base_state.trace[:cut]:
            apply_event(cut_state, te.event)
        apply_event(cut_state, Crash(f"taxi_cut_{cut}", reset_volatile_alloc=True))
        # Refresh raw inputs for changed-input resume only if purge hasn't deleted them
        any_purged = any(
            isinstance(te.event, Unlink) and te.event.actor.startswith("purge_")
            for te in base_state.trace[:cut]
        )
        if not any_purged:
            seed_taxi_raw(cut_state, layout, resumed_specs)
        # Remove leftover .tmp files before re-running safe protocol
        if protocol != "naive":
            for p in list(cut_state.list_files(layout.root)):
                if p.endswith(".tmp"):
                    apply_event(cut_state, Unlink("recover", p, missing_ok=True))
        event_desc = (
            "initial"
            if cut == seed_count
            else f"{base_state.trace[cut - 1].event.kind}:{base_state.trace[cut - 1].detail}"
        )
        try:
            resumed = run_taxi_pipeline(
                layout,
                resumed_specs,
                protocol=protocol,
                purge=purge,
                initial_state=cut_state,
                resume_mode=True,
            )
        except FileNotFoundError as exc:
            outcomes.append(
                CrashCutOutcome(
                    cut_index=cut,
                    event_desc=event_desc,
                    holds_clean=False,
                    holds_residual=False,
                    residual_stale=(),
                    reason=str(exc),
                    audit_ok=False,
                )
            )
            continue
        eq = check_clean_equivalence(resumed, clean_ref)
        audit = audit_trace(resumed)
        outcomes.append(
            CrashCutOutcome(
                cut_index=cut,
                event_desc=event_desc,
                holds_clean=eq.holds,
                holds_residual=eq.holds,
                residual_stale=(),
                reason=eq.reason,
                audit_ok=audit.ok,
            )
        )
    return outcomes


# ---------------------------------------------------------------------------
# Pre-launch static certificate bridge (strictly separated from trace checker)
# ---------------------------------------------------------------------------


def certify_runs_between(
    label: str,
    first_runs: Any,
    second_runs: Any,
    *constraints: Any,
    existing: Iterable[Any] = (),
) -> StaticCertificate:
    """Compute a pre-launch ``StaticCertificate`` via ``wend._experimental.runs``."""
    from wend._experimental.runs import between

    found = between(first_runs, second_runs, *constraints, existing=list(existing))
    crossings = tuple(
        sorted((c.kind, c.first, c.second, c.certainty) for c in found)
    )
    assumptions = (
        "builtin_values",
        "declared_effects",
        "lexical_identity",
        "closed_world",
    )
    has_witness = any(c[3] == "sometimes" for c in crossings)
    has_unknown = any(c[3] == "unknown" for c in crossings)
    answer_kind: AnswerKind = (
        "witnessed" if has_witness else ("unknown" if has_unknown else "conditional")
    )
    return StaticCertificate(
        label=label,
        answer_kind=answer_kind,
        crossings=crossings,
        assumptions=assumptions,
    )


__all__ = [
    "BUILT_TABLES",
    "TERM_TABLES",
    "AliasLink",
    "AllocNext",
    "AnswerKind",
    "AppendManifest",
    "AtomicRename",
    "CheckEvent",
    "ChunkSpec",
    "Crash",
    "CrashCutOutcome",
    "DirectWrite",
    "EquivalenceResult",
    "Event",
    "ExternalMutate",
    "Inode",
    "Mkdir",
    "Protocol",
    "ReadFile",
    "RepairManifestTail",
    "RuntimeReceipt",
    "StaticCertificate",
    "TaxiLayout",
    "TaxiMonthSpec",
    "TraceAuditReport",
    "TraceEntry",
    "TraceViolation",
    "Unlink",
    "WikidataLayout",
    "WorldState",
    "WriteTmp",
    "WriteWalIntent",
    "apply_event",
    "audit_trace",
    "certify_runs_between",
    "check_clean_equivalence",
    "check_interleaving_bisimulation",
    "check_residual_equivalence",
    "discover_materialized_months",
    "interleave_streams",
    "make_chunk_spec",
    "plan_taxi_partition",
    "plan_write_chunk",
    "run_exhaustive_taxi_crashes",
    "run_exhaustive_wikidata_crashes",
    "run_taxi_pipeline",
    "run_wikidata_pipeline",
    "seed_taxi_raw",
]

"""Existential / dependent key-set families (``ΣK. ...``) for data-dependent
filesystem pipelines (research prototype; see
docs/journal/2026-12-26-dependent-key-families.md).

A data-dependent fan-out step (such as NYC Taxi ``partition`` splitting a raw
file by pickup month, or Wikidata ``write_chunk`` emitting ``(table, ext)``
pairs) discovers its finite set of keys ``K`` only when it executes. A
downstream fan-in step (such as ``compact`` or ``collect``) must quantify over
only the materialized keys ``k ∈ K``, without failing ``Listable`` on empty
months or statically enumerating all possible keys.

This module separates four things that must not be conflated:

1. **Static declaration**: `FamilyDecl[KeyT, C, K, Q]` (template + open
   parameters + key codec + cardinality rule).
2. **Runtime existential package**: `Pack` / `ReconciledPack` carrying a
   `KeySet` witness, opaque `KeyToken` handles, and per-member `Confirmed`
   evidence. `FanOut` exposes no `member()` until `seal()` succeeds for every
   emitted key (all-or-none).
3. **Coverage mode**: `"reported"` (body emissions only), `"scanned"`
   (point-in-time listing snapshot), or `"reconciled"` (reported matches
   scanned with zero unlisted keys, zero strays, and zero symlink aliases).
4. **Epistemic answer kind** (PR #165): `FamilyAnswer` with `status` in
   ``{"proved", "conditional", "witnessed", "unknown"}`` and explicit
   ``assumptions``.

Cross-instance `KeyToken` isolation (rejecting a token minted by ``pack_a``
when passed to ``pack_b``) is enforced at runtime via `ForeignKeyError`, since
Python static type checkers lack generative existential variables.
"""

from __future__ import annotations

import itertools
import os
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Generic, Literal, TypeVar, cast

from .._expr import PathExpr
from .._kinds import Checked, Confirmed, Unspecified
from ..conditions import Step
from ..errors import (
    ConditionError,
    ContainmentError,
    InvalidBindingError,
    MissingBindingError,
)


__all__ = [
    "AliasError",
    "AnswerKind",
    "Barrier",
    "CoverageMode",
    "DepKeyError",
    "DuplicateKeyError",
    "EmptyFamilyError",
    "FamilyAnswer",
    "FamilyDecl",
    "FanOut",
    "ForeignKeyError",
    "KeySet",
    "KeyToken",
    "Pack",
    "ReconciledBarrier",
    "ReconciledPack",
    "ReconciliationReport",
    "UnreconciledFamilyError",
    "all_in_keyset",
    "covers",
    "disjoint_keys",
    "fan_in",
    "open_fan_out",
    "promote_reconciled",
    "purge_safe",
    "scan_family",
    "stage2_for_each",
]

KeyT = TypeVar("KeyT")
C = TypeVar("C", default=Any)
K = TypeVar("K", default=Unspecified)
Q = TypeVar("Q", default=Any)

AnswerKind = Literal["proved", "conditional", "witnessed", "unknown"]
CoverageMode = Literal["reported", "scanned", "reconciled"]

_REPORTED_ASSUMPTIONS: tuple[str, ...] = ("reported_only",)
_SCANNED_ASSUMPTIONS: tuple[str, ...] = (
    "point_in_time_snapshot",
    "closed_world",
    "lexical_identity",
)
_RECONCILED_ASSUMPTIONS: tuple[str, ...] = (
    "closed_world",
    "complete_listing",
    "no_alias",
    "truthful_emit",
)
_BARRIER_RECONCILED_ASSUMPTIONS: tuple[str, ...] = (
    "closed_world",
    "complete_listing",
    "no_alias",
    "truthful_emit",
    "no_inter_stage_writer",
)
_BARRIER_REPORTED_ASSUMPTIONS: tuple[str, ...] = (
    "reported_only",
    "no_inter_stage_writer",
)

_ID_SEQ = itertools.count(1)


def _fresh_id(prefix: str) -> str:
    return f"{prefix}-{next(_ID_SEQ)}"


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class DepKeyError(Exception):
    """Base error for dependent key-set families."""


class ForeignKeyError(DepKeyError, KeyError):
    """A `KeyToken` was presented to a `Pack` or `Barrier` that did not mint it."""


class DuplicateKeyError(DepKeyError, ValueError):
    """`FanOut.emit` was called twice for the same key with duplicates disabled."""


class EmptyFamilyError(DepKeyError, ValueError):
    """`FanOut.seal` found zero keys on a family declaring ``allow_empty=False``."""


class AliasError(DepKeyError, ContainmentError):
    """A symlink or realpath alias/escape was found under a family root."""

    def __init__(self, path: str, message: str) -> None:
        super().__init__(path, "no_alias", message)


class UnreconciledFamilyError(DepKeyError, ConditionError):
    """Reconciliation failed due to unlisted, missing, stray, or aliased paths."""

    def __init__(self, report: ReconciliationReport[Any], message: str = "") -> None:
        self.report = report
        if not message:
            parts: list[str] = []
            if report.unlisted:
                parts.append(f"{len(report.unlisted)} unlisted")
            if report.missing_on_disk:
                parts.append(f"{len(report.missing_on_disk)} missing")
            if report.strays:
                parts.append(f"{len(report.strays)} stray")
            if report.aliased:
                parts.append(f"{len(report.aliased)} aliased")
            detail = ", ".join(parts) or "unreconciled"
            message = f"family reconciliation failed: {detail}"
        sample_path = ""
        if report.unlisted:
            sample_path = str(report.unlisted[0][1])
        elif report.strays:
            sample_path = str(report.strays[0])
        elif report.aliased:
            sample_path = str(report.aliased[0][0])
        super().__init__(sample_path, "reconciled", message)


# ---------------------------------------------------------------------------
# Epistemic answer type (PR #165 4-answer discipline)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FamilyAnswer:
    """Result of an epistemic query over a `KeySet`, `Pack`, or `Barrier`."""

    status: AnswerKind
    value: bool | None
    assumptions: tuple[str, ...] = ()
    witness: dict[str, Any] | None = None
    rendered: str | None = None
    reason: str = ""

    def __post_init__(self) -> None:
        if self.status == "proved":
            if self.assumptions:
                raise ValueError("proved answer cannot carry assumptions")
            if self.value is None:
                raise ValueError("proved answer requires a boolean value")
        elif self.status == "conditional":
            if not self.assumptions:
                raise ValueError("conditional answer must name its assumptions")
            if self.value is None:
                raise ValueError("conditional answer requires a boolean value")
        elif self.status == "witnessed":
            if self.witness is None:
                raise ValueError("witnessed answer requires a concrete witness")
            if self.value is None:
                raise ValueError("witnessed answer requires a boolean value")
        elif self.status == "unknown":
            if self.value is not None:
                raise ValueError("unknown answer must have value=None")


# ---------------------------------------------------------------------------
# Static family declaration & key codec
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FamilyDecl(Generic[KeyT, C, K, Q]):  # noqa: UP046
    """Declaration of a parameterized path family whose open parameters are
    discovered dynamically at runtime."""

    expr: PathExpr[C, K, Q]
    open_params: tuple[str, ...]
    encode: Callable[[KeyT], Mapping[str, Any]]
    decode: Callable[[Mapping[str, Any]], KeyT]
    scan_root: PathExpr[Any, Any, Any] | None = None
    sibling_expr: PathExpr[Any, Any, Any] | None = None
    allow_empty: bool = True
    name: str = ""

    def __post_init__(self) -> None:
        if not self.open_params:
            raise ValueError("open_params must be non-empty")
        if len(set(self.open_params)) != len(self.open_params):
            raise ValueError(f"duplicate names in open_params: {self.open_params}")
        missing = set(self.open_params) - self.expr.param_names
        if missing:
            raise ValueError(
                f"open_params {sorted(missing)} are not parameters of {self.expr.pattern!r}"
            )
        if not self.name:
            object.__setattr__(self, "name", self.expr.pattern)

    @property
    def open_set(self) -> frozenset[str]:
        return frozenset(self.open_params)

    def validate_fixed_env(self, fixed_env: Mapping[str, Any]) -> None:
        early = self.open_set & fixed_env.keys()
        if early:
            raise ValueError(
                f"open parameter(s) {sorted(early)} cannot be bound in fixed_env"
            )
        required = {
            n
            for n, p in self.expr.params.items()
            if n not in self.open_set and not p.has_default
        }
        missing = required - fixed_env.keys()
        if missing:
            raise MissingBindingError(missing)

    def bind(self, fixed_env: Mapping[str, Any]) -> PathExpr[C, K, Q]:
        """Bind all non-open parameters (and their declared defaults) so that
        only ``open_params`` remain free."""
        self.validate_fixed_env(fixed_env)
        bound = self.expr.bind(fixed_env)
        defaults = {
            n: p.default
            for n, p in bound.params.items()
            if p.has_default and n not in self.open_set
        }
        return cast("PathExpr[C, K, Q]", bound.bind(defaults) if defaults else bound)

    def encode_key(self, key: KeyT) -> dict[str, Any]:
        raw = dict(self.encode(key))
        if set(raw.keys()) != self.open_set:
            raise InvalidBindingError(
                f"encode({key!r}) returned keys {sorted(raw)}, "
                f"expected {sorted(self.open_set)}"
            )
        return raw

    def render_key(self, fixed_env: Mapping[str, Any], key: KeyT) -> Path:
        return self.bind(fixed_env).resolve(self.encode_key(key))

    def bind_scan_root(self, fixed_env: Mapping[str, Any]) -> Path | None:
        if self.scan_root is None:
            return None
        needed = self.scan_root.param_names
        sub_env = {k: v for k, v in fixed_env.items() if k in needed}
        defaults = {
            n: p.default
            for n, p in self.scan_root.params.items()
            if p.has_default and n not in sub_env
        }
        return self.scan_root.resolve({**defaults, **sub_env})

    def bind_sibling(self, fixed_env: Mapping[str, Any]) -> PathExpr[Any, Any, Any] | None:
        if self.sibling_expr is None:
            return None
        scope = (
            self.scan_root.param_names
            if self.scan_root is not None
            else (self.sibling_expr.param_names - self.open_set)
        )
        needed = self.sibling_expr.param_names & scope
        sub_env = {k: v for k, v in fixed_env.items() if k in needed}
        defaults = {
            n: p.default
            for n, p in self.sibling_expr.params.items()
            if p.has_default and n in scope and n not in sub_env
        }
        return self.sibling_expr.bind({**defaults, **sub_env})


# ---------------------------------------------------------------------------
# Runtime KeySet witness, unforgeable KeyToken, and ReconciliationReport
# ---------------------------------------------------------------------------


class KeyToken(Generic[KeyT]):  # noqa: UP046
    """Opaque handle to a member key minted by a single `Pack` or `Barrier`.

    Cannot be constructed safely by user code: `member()` verifies both the
    type (`KeyToken`) statically and the issuing ``_pack_id`` at runtime.
    """

    __slots__ = ("_key", "_pack_id")

    def __init__(self, _pack_id: str, _key: KeyT) -> None:
        object.__setattr__(self, "_pack_id", _pack_id)
        object.__setattr__(self, "_key", _key)

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError("KeyToken is immutable")

    def __delattr__(self, name: str) -> None:
        raise AttributeError("KeyToken is immutable")

    @property
    def key(self) -> KeyT:
        return self._key

    def __repr__(self) -> str:
        return f"KeyToken({self._pack_id!r}, {self._key!r})"


@dataclass(frozen=True, slots=True)
class KeySet(Generic[KeyT]):  # noqa: UP046
    """Runtime witness of a finite discovered key set with an explicit
    coverage mode and assumption list."""

    keys: frozenset[KeyT]
    ordered: tuple[KeyT, ...]
    coverage: CoverageMode
    assumptions: tuple[str, ...]
    pack_id: str
    family_name: str
    snapshot_paths: Mapping[KeyT, Path]

    def __len__(self) -> int:
        return len(self.keys)

    def __contains__(self, item: object) -> bool:
        return item in self.keys

    def __iter__(self) -> Iterator[KeyT]:
        return iter(self.ordered)


@dataclass(frozen=True, slots=True)
class ReconciliationReport(Generic[KeyT]):  # noqa: UP046
    """Point-in-time audit comparing a reported/expected key set against the
    filesystem listing, stray entries, and physical symlink aliases."""

    reported: frozenset[KeyT]
    scanned: frozenset[KeyT]
    unlisted: tuple[tuple[KeyT, Path], ...]
    missing_on_disk: tuple[KeyT, ...]
    strays: tuple[Path, ...]
    aliased: tuple[tuple[Path, Path], ...]
    assumptions: tuple[str, ...] = (
        "point_in_time_snapshot",
        "closed_world",
        "complete_listing",
        "no_alias",
    )

    @property
    def is_clean(self) -> bool:
        return not (
            self.unlisted or self.missing_on_disk or self.strays or self.aliased
        )


def _check_local_aliases_and_strays(
    bound_expr: PathExpr[Any, Any, Any],
    scan_root: Path | None,
    sibling_expr: PathExpr[Any, Any, Any] | None,
    matched_paths: Mapping[Any, Path],
) -> tuple[tuple[Path, ...], tuple[tuple[Path, Path], ...]]:
    """Detect symlink aliases/escapes and stray entries on the local disk."""
    strays: list[Path] = []
    aliased: list[tuple[Path, Path]] = []
    seen_real: dict[Path, Path] = {}
    seen_alias_pairs: set[tuple[Path, Path]] = set()

    def record_alias(lex: Path, real: Path) -> None:
        pair = (lex, real)
        if pair not in seen_alias_pairs:
            seen_alias_pairs.add(pair)
            aliased.append(pair)

    def is_under(child: Path, parent: Path) -> bool:
        try:
            child.relative_to(parent)
        except ValueError:
            return False
        return True

    if scan_root is not None:
        root_real: Path | None = None
        if scan_root.exists() or scan_root.is_symlink():
            if scan_root.is_symlink():
                record_alias(scan_root, scan_root.resolve())
            root_real = scan_root.resolve()

            # Check every entry below scan_root without following symlinks.
            matched_set = set(matched_paths.values())
            for dirpath, dirnames, filenames in os.walk(
                scan_root, followlinks=False
            ):
                dp = Path(dirpath)
                # Track directories that resolve to the same physical inode/path.
                for dname in list(dirnames):
                    entry = dp / dname
                    if entry.is_symlink():
                        real = Path(os.path.realpath(entry))
                        record_alias(entry, real)
                        # Do not descend into symlinked directories.
                        dirnames.remove(dname)
                        continue
                    real = Path(os.path.realpath(entry))
                    if root_real is not None and not is_under(real, root_real):
                        record_alias(entry, real)
                    elif real in seen_real and seen_real[real] != entry:
                        record_alias(entry, real)
                    else:
                        seen_real[real] = entry
                for fname in filenames:
                    entry = dp / fname
                    if entry.is_symlink():
                        real = Path(os.path.realpath(entry))
                        record_alias(entry, real)
                        continue
                    real = Path(os.path.realpath(entry))
                    if root_real is not None and not is_under(real, root_real):
                        record_alias(entry, real)
                    elif real in seen_real and seen_real[real] != entry:
                        record_alias(entry, real)
                    else:
                        seen_real[real] = entry
                    if entry in matched_set:
                        continue
                    if bound_expr.match(str(entry)) is not None:
                        continue
                    if (
                        sibling_expr is not None
                        and sibling_expr.match(str(entry)) is not None
                    ):
                        continue
                    strays.append(entry)

        # Also flag matched paths whose physical target escapes scan_root
        # or traverses a symlink along any ancestor below scan_root.
        for path in matched_paths.values():
            cur = path
            while cur != cur.parent:
                if scan_root is not None and cur == scan_root:
                    if cur.is_symlink():
                        record_alias(cur, Path(os.path.realpath(cur)))
                    break
                if cur.is_symlink():
                    record_alias(cur, Path(os.path.realpath(cur)))
                cur = cur.parent
            if root_real is not None and (path.exists() or path.is_symlink()):
                real = Path(os.path.realpath(path))
                if not is_under(real, root_real):
                    record_alias(path, real)
    else:
        # No scan_root: inspect matched paths directly for symlinks and
        # duplicate realpaths across distinct lexical spellings.
        for path in matched_paths.values():
            if path.is_symlink():
                record_alias(path, Path(os.path.realpath(path)))
            elif path.exists():
                real = Path(os.path.realpath(path))
                if real in seen_real and seen_real[real] != path:
                    record_alias(path, real)
                else:
                    seen_real[real] = path

    return tuple(sorted(set(strays))), tuple(aliased)


def _reconcile_against_disk[KeyT](
    decl: FamilyDecl[KeyT, Any, Any, Any],
    fixed_env: Mapping[str, Any],
    reported: Mapping[KeyT, Path],
    *,
    fs: Any = None,
) -> ReconciliationReport[KeyT]:
    """Scan ``decl`` bound to ``fixed_env`` and reconcile against ``reported``."""
    bound_expr = decl.bind(fixed_env)
    scanned: dict[KeyT, Path] = {}
    for m in bound_expr.glob(fs=fs):
        key = decl.decode({n: m[n] for n in decl.open_params})
        scanned[key] = Path(m.path)

    unlisted: list[tuple[KeyT, Path]] = sorted(
        ((k, p) for k, p in scanned.items() if k not in reported),
        key=lambda item: str(item[1]),
    )
    missing: list[KeyT] = [k for k in reported if k not in scanned]

    strays: tuple[Path, ...] = ()
    aliased: tuple[tuple[Path, Path], ...] = ()
    if fs is None:
        scan_root = decl.bind_scan_root(fixed_env)
        sibling_expr = decl.bind_sibling(fixed_env)
        all_paths = {**scanned, **reported}
        strays, aliased = _check_local_aliases_and_strays(
            bound_expr, scan_root, sibling_expr, all_paths
        )

    return ReconciliationReport(
        reported=frozenset(reported.keys()),
        scanned=frozenset(scanned.keys()),
        unlisted=tuple(unlisted),
        missing_on_disk=tuple(missing),
        strays=strays,
        aliased=aliased,
    )


def scan_family[KeyT](
    decl: FamilyDecl[KeyT, Any, Any, Any],
    fixed_env: Mapping[str, Any],
    *,
    fs: Any = None,
) -> KeySet[KeyT]:
    """Perform a point-in-time listing scan of ``decl`` and return a `KeySet`
    marked ``coverage="scanned"`` (never ``"reconciled"``)."""
    bound_expr = decl.bind(fixed_env)
    found: dict[KeyT, Path] = {}
    ordered: list[KeyT] = []
    for m in bound_expr.glob(fs=fs):
        key = decl.decode({n: m[n] for n in decl.open_params})
        if key not in found:
            found[key] = Path(m.path)
            ordered.append(key)
    return KeySet(
        keys=frozenset(found.keys()),
        ordered=tuple(ordered),
        coverage="scanned",
        assumptions=_SCANNED_ASSUMPTIONS,
        pack_id=_fresh_id("scan"),
        family_name=decl.name,
        snapshot_paths=MappingProxyType(found),
    )


# ---------------------------------------------------------------------------
# Sealed existential packages: Pack & ReconciledPack
# ---------------------------------------------------------------------------


class Pack(Generic[KeyT, Q, K]):  # noqa: UP046
    """Sealed existential package ``ΣK. (KeySet[K] × Πk∈K. Confirmed[Q, K])``."""

    __slots__ = (
        "_evidence",
        "_tokens",
        "context_evidence",
        "decl",
        "fixed_env",
        "keyset",
    )

    def __init__(
        self,
        keyset: KeySet[KeyT],
        decl: FamilyDecl[KeyT, Any, Any, Q],
        fixed_env: Mapping[str, Any],
        evidence: Mapping[KeyT, Confirmed[Q, K]],
        context_evidence: Mapping[str, Checked[Any, Any]],
    ) -> None:
        self.keyset = keyset
        self.decl = decl
        self.fixed_env: Mapping[str, Any] = MappingProxyType(dict(fixed_env))
        self.context_evidence: Mapping[str, Checked[Any, Any]] = MappingProxyType(
            dict(context_evidence)
        )
        self._evidence: dict[KeyT, Confirmed[Q, K]] = dict(evidence)
        self._tokens: tuple[KeyToken[KeyT], ...] = tuple(
            KeyToken(keyset.pack_id, k) for k in keyset.ordered
        )

    @property
    def tokens(self) -> tuple[KeyToken[KeyT], ...]:
        return self._tokens

    def __len__(self) -> int:
        return len(self._tokens)

    def __iter__(self) -> Iterator[KeyToken[KeyT]]:
        return iter(self._tokens)

    def member(self, token: KeyToken[KeyT]) -> Confirmed[Q, K]:
        """Return the `Confirmed` evidence for ``token``.

        Raises `ForeignKeyError` if ``token`` was not minted by this `Pack`.
        """
        if not isinstance(token, KeyToken) or token._pack_id != self.keyset.pack_id:
            raise ForeignKeyError(
                f"{token!r} was not minted by pack {self.keyset.pack_id!r}"
            )
        return self._evidence[token._key]

    def members(self) -> tuple[tuple[KeyToken[KeyT], Confirmed[Q, K]], ...]:
        return tuple((tok, self._evidence[tok._key]) for tok in self._tokens)

    def require_reconciled(self) -> ReconciledPack[KeyT, Q, K]:
        """Narrow to `ReconciledPack` if already reconciled; else raise."""
        if isinstance(self, ReconciledPack):
            return self
        report = ReconciliationReport(
            reported=self.keyset.keys,
            scanned=frozenset(),
            unlisted=(),
            missing_on_disk=(),
            strays=(),
            aliased=(),
        )
        raise UnreconciledFamilyError(
            report,
            f"pack {self.keyset.pack_id!r} has coverage={self.keyset.coverage!r}, "
            "not 'reconciled'",
        )

    def reconcile_now(self, *, fs: Any = None) -> ReconciliationReport[KeyT]:
        """Run a point-in-time reconciliation audit against the filesystem."""
        return _reconcile_against_disk(
            self.decl, self.fixed_env, self.keyset.snapshot_paths, fs=fs
        )

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}(id={self.keyset.pack_id!r}, "
            f"keys={len(self.keyset)}, coverage={self.keyset.coverage!r})"
        )


class ReconciledPack(Pack[KeyT, Q, K]):  # noqa: UP046
    """A `Pack` whose emitted key set reconciled cleanly against a full
    point-in-time scan (zero unlisted keys, zero missing, zero strays, zero
    symlink aliases). Still conditional on `KeySet.assumptions`."""

    __slots__ = ("report",)

    def __init__(
        self,
        keyset: KeySet[KeyT],
        decl: FamilyDecl[KeyT, Any, Any, Q],
        fixed_env: Mapping[str, Any],
        evidence: Mapping[KeyT, Confirmed[Q, K]],
        context_evidence: Mapping[str, Checked[Any, Any]],
        report: ReconciliationReport[KeyT],
    ) -> None:
        if keyset.coverage != "reconciled":
            raise ValueError("ReconciledPack requires coverage='reconciled'")
        if not report.is_clean:
            raise UnreconciledFamilyError(report)
        super().__init__(keyset, decl, fixed_env, evidence, context_evidence)
        self.report = report


def promote_reconciled(
    pack: Pack[KeyT, Q, K], *, fs: Any = None
) -> ReconciledPack[KeyT, Q, K]:
    """Audit an existing `Pack` against the filesystem and return a
    `ReconciledPack` if clean, otherwise raise `UnreconciledFamilyError`."""
    report = pack.reconcile_now(fs=fs)
    if not report.is_clean:
        raise UnreconciledFamilyError(report)
    new_keyset = KeySet(
        keys=pack.keyset.keys,
        ordered=pack.keyset.ordered,
        coverage="reconciled",
        assumptions=_RECONCILED_ASSUMPTIONS,
        pack_id=_fresh_id("pack"),
        family_name=pack.keyset.family_name,
        snapshot_paths=pack.keyset.snapshot_paths,
    )
    return ReconciledPack(
        new_keyset,
        pack.decl,
        pack.fixed_env,
        pack._evidence,
        pack.context_evidence,
        report,
    )


# ---------------------------------------------------------------------------
# Stage-1 Fan-Out Builder (Σ-Intro)
# ---------------------------------------------------------------------------


class FanOut(Generic[KeyT, C, K, Q]):  # noqa: UP046
    """Active fan-out session discovering keys one by one.

    Exposes no `member()` / `members()` / `tokens`: exit `Confirmed` evidence
    is accessible only after `seal()` succeeds for every emitted key.
    """

    __slots__ = (
        "_aborted",
        "_allow_duplicate",
        "_bound",
        "_emitted",
        "_fs",
        "_ordered",
        "_sealed",
        "context_evidence",
        "decl",
        "fixed_env",
    )

    def __init__(
        self,
        decl: FamilyDecl[KeyT, C, K, Q],
        fixed_env: Mapping[str, Any],
        bound: PathExpr[C, K, Q],
        context_evidence: Mapping[str, Checked[Any, Any]],
        *,
        allow_duplicate: bool = False,
        fs: Any = None,
    ) -> None:
        self.decl = decl
        self.fixed_env: Mapping[str, Any] = MappingProxyType(dict(fixed_env))
        self._bound = bound
        self.context_evidence: Mapping[str, Checked[Any, Any]] = MappingProxyType(
            dict(context_evidence)
        )
        self._allow_duplicate = allow_duplicate
        self._fs = fs
        self._emitted: dict[KeyT, Path] = {}
        self._ordered: list[KeyT] = []
        self._sealed = False
        self._aborted = False

    @property
    def emitted_keys(self) -> frozenset[KeyT]:
        return frozenset(self._emitted.keys())

    @property
    def is_sealed(self) -> bool:
        return self._sealed

    def path_for(self, key: KeyT) -> Path:
        """Render the path for ``key`` without recording or checking it."""
        return self._bound.resolve(self.decl.encode_key(key))

    def emit(self, key: KeyT) -> Checked[C, Any]:
        """Check entry preconditions for ``key`` and record it in the open
        discovered key set. Returns entry `Checked` evidence only."""
        if self._sealed:
            raise DepKeyError("FanOut is already sealed or aborted")
        if key in self._emitted and not self._allow_duplicate:
            raise DuplicateKeyError(f"key {key!r} already emitted")
        open_env = self.decl.encode_key(key)
        chk = self._bound.checked(open_env, fs=self._fs)
        if key not in self._emitted:
            self._ordered.append(key)
        self._emitted[key] = chk.path
        return cast("Checked[C, Any]", chk)

    def abort(self, reason: str = "") -> None:
        """Permanently cancel this fan-out session so it can never seal."""
        self._sealed = True
        self._aborted = True
        self._emitted.clear()
        self._ordered.clear()

    def seal(self, *, reconcile: bool = False) -> Pack[KeyT, Q, Any]:
        """Confirm every emitted key and freeze the discovered key set into a
        `Pack` (or `ReconciledPack` when ``reconcile=True``).

        All-or-none: marks this `FanOut` spent immediately so a partial-write
        failure never leaks a `Pack` containing only the keys that succeeded.
        """
        if self._sealed:
            raise DepKeyError("FanOut is already sealed or aborted")
        self._sealed = True

        if not self._emitted and not self.decl.allow_empty:
            raise EmptyFamilyError(
                f"family {self.decl.name!r} forbids empty key sets"
            )

        evidence: dict[KeyT, Confirmed[Q, Any]] = {}
        for key in self._ordered:
            open_env = self.decl.encode_key(key)
            evidence[key] = cast(
                "Confirmed[Q, Any]", self._bound.confirmed(open_env, fs=self._fs)
            )

        snapshot = MappingProxyType(dict(self._emitted))
        ordered = tuple(self._ordered)
        pack_id = _fresh_id("pack")

        if reconcile:
            report = _reconcile_against_disk(
                self.decl, self.fixed_env, snapshot, fs=self._fs
            )
            if not report.is_clean:
                raise UnreconciledFamilyError(report)
            keyset = KeySet(
                keys=frozenset(ordered),
                ordered=ordered,
                coverage="reconciled",
                assumptions=_RECONCILED_ASSUMPTIONS,
                pack_id=pack_id,
                family_name=self.decl.name,
                snapshot_paths=snapshot,
            )
            return ReconciledPack(
                keyset,
                self.decl,
                self.fixed_env,
                evidence,
                self.context_evidence,
                report,
            )

        keyset = KeySet(
            keys=frozenset(ordered),
            ordered=ordered,
            coverage="reported",
            assumptions=_REPORTED_ASSUMPTIONS,
            pack_id=pack_id,
            family_name=self.decl.name,
            snapshot_paths=snapshot,
        )
        return Pack(
            keyset, self.decl, self.fixed_env, evidence, self.context_evidence
        )


def open_fan_out(
    decl: FamilyDecl[KeyT, C, K, Q],
    fixed_env: Mapping[str, Any],
    *,
    context: Step | Mapping[str, PathExpr[Any, Any, Any]] | None = None,
    allow_duplicate: bool = False,
    fs: Any = None,
) -> FanOut[KeyT, C, K, Q]:
    """Validate ``fixed_env``, check any bound context ports, and start a
    `FanOut` session for ``decl``."""
    bound = decl.bind(fixed_env)
    ctx_evidence: dict[str, Checked[Any, Any]] = {}
    if context is not None:
        ports = context.paths if isinstance(context, Step) else context
        for name, expr in ports.items():
            sub_env = {k: v for k, v in fixed_env.items() if k in expr.param_names}
            ctx_evidence[name] = expr.checked(sub_env, fs=fs)
    return FanOut(
        decl,
        fixed_env,
        bound,
        ctx_evidence,
        allow_duplicate=allow_duplicate,
        fs=fs,
    )


# ---------------------------------------------------------------------------
# Stage-2 Dynamic Fan-In Barrier (Σ-Elim)
# ---------------------------------------------------------------------------


class Barrier(Generic[KeyT]):  # noqa: UP046
    """Dynamic fan-in barrier holding the union ``K_∪ = ⋃ K_i`` of keys
    discovered across one or more Stage-1 `Pack`s, with per-key provenance."""

    __slots__ = ("_tokens", "empty_packs", "keyset", "pack_count", "sources")

    def __init__(
        self,
        keyset: KeySet[KeyT],
        sources: Mapping[KeyT, tuple[str, ...]],
        pack_count: int,
        empty_packs: tuple[str, ...],
    ) -> None:
        self.keyset = keyset
        self.sources: Mapping[KeyT, tuple[str, ...]] = MappingProxyType(dict(sources))
        self.pack_count = pack_count
        self.empty_packs = empty_packs
        self._tokens: tuple[KeyToken[KeyT], ...] = tuple(
            KeyToken(keyset.pack_id, k) for k in keyset.ordered
        )

    @property
    def tokens(self) -> tuple[KeyToken[KeyT], ...]:
        return self._tokens

    def __len__(self) -> int:
        return len(self._tokens)

    def __iter__(self) -> Iterator[KeyToken[KeyT]]:
        return iter(self._tokens)

    def sources_of(self, token: KeyToken[KeyT]) -> tuple[str, ...]:
        """Return the ordered Stage-1 pack IDs that materialized ``token``.

        Raises `ForeignKeyError` if ``token`` was not minted by this `Barrier`.
        """
        if not isinstance(token, KeyToken) or token._pack_id != self.keyset.pack_id:
            raise ForeignKeyError(
                f"{token!r} was not minted by barrier {self.keyset.pack_id!r}"
            )
        return self.sources[token._key]

    def recheck(
        self,
        decl: FamilyDecl[KeyT, Any, Any, Any],
        fixed_env: Mapping[str, Any],
        *,
        fs: Any = None,
    ) -> ReconciliationReport[KeyT]:
        """Compare the barrier's ``K_∪`` against the live filesystem listing
        to catch external writers, deletions, strays, and symlink aliases."""
        expected: dict[KeyT, Path] = {
            k: self.keyset.snapshot_paths[k]
            if k in self.keyset.snapshot_paths
            else decl.render_key(fixed_env, k)
            for k in self.keyset.ordered
        }
        return _reconcile_against_disk(decl, fixed_env, expected, fs=fs)

    def assert_fresh(
        self,
        decl: FamilyDecl[KeyT, Any, Any, Any],
        fixed_env: Mapping[str, Any],
        *,
        fs: Any = None,
    ) -> ReconciliationReport[KeyT]:
        """Raise `UnreconciledFamilyError` if the filesystem drifted from
        ``K_∪`` or contains strays/aliases."""
        report = self.recheck(decl, fixed_env, fs=fs)
        if not report.is_clean:
            raise UnreconciledFamilyError(report)
        return report

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}(id={self.keyset.pack_id!r}, "
            f"keys={len(self.keyset)}, packs={self.pack_count}, "
            f"coverage={self.keyset.coverage!r})"
        )


class ReconciledBarrier(Barrier[KeyT]):  # noqa: UP046
    """A `Barrier` whose Stage-1 input packs were all `ReconciledPack`s."""

    __slots__ = ()


def fan_in[KeyT](
    packs: Sequence[Pack[KeyT, Any, Any]],
    *,
    require_reconciled: bool = False,
    name: str = "barrier",
) -> Barrier[KeyT]:
    """Compute the dynamic union barrier over Stage-1 `Pack`s.

    Empty packs contribute nothing and never cause errors. Provenance of each
    discovered key is preserved in ``barrier.sources``.
    """
    if require_reconciled:
        for p in packs:
            if not isinstance(p, ReconciledPack):
                report = ReconciliationReport(
                    reported=p.keyset.keys,
                    scanned=frozenset(),
                    unlisted=(),
                    missing_on_disk=(),
                    strays=(),
                    aliased=(),
                )
                raise UnreconciledFamilyError(
                    report,
                    f"fan_in(require_reconciled=True) rejected pack {p.keyset.pack_id!r} "
                    f"with coverage={p.keyset.coverage!r}",
                )

    ordered: list[KeyT] = []
    sources_mut: dict[KeyT, list[str]] = {}
    snapshots: dict[KeyT, Path] = {}
    empty_packs: list[str] = []

    for p in packs:
        if len(p.keyset) == 0:
            empty_packs.append(p.keyset.pack_id)
            continue
        for k in p.keyset.ordered:
            if k not in sources_mut:
                sources_mut[k] = []
                ordered.append(k)
                if k in p.keyset.snapshot_paths:
                    snapshots[k] = p.keyset.snapshot_paths[k]
            sources_mut[k].append(p.keyset.pack_id)

    sources = {k: tuple(v) for k, v in sources_mut.items()}
    all_reconciled = bool(packs) and all(
        isinstance(p, ReconciledPack) for p in packs
    )
    coverage: CoverageMode = "reconciled" if all_reconciled else "reported"
    assumptions = (
        _BARRIER_RECONCILED_ASSUMPTIONS
        if all_reconciled
        else (("empty_input_set",) if not packs else _BARRIER_REPORTED_ASSUMPTIONS)
    )
    keyset = KeySet(
        keys=frozenset(ordered),
        ordered=tuple(ordered),
        coverage=coverage,
        assumptions=assumptions,
        pack_id=_fresh_id("barrier"),
        family_name=name,
        snapshot_paths=MappingProxyType(snapshots),
    )
    if all_reconciled:
        return ReconciledBarrier(keyset, sources, len(packs), tuple(empty_packs))
    return Barrier(keyset, sources, len(packs), tuple(empty_packs))


def stage2_for_each(
    barrier: Barrier[KeyT],
    decl: FamilyDecl[KeyT, C, K, Q],
    fixed_env: Mapping[str, Any],
    body: Callable[[KeyToken[KeyT], Checked[C, Any]], None],
    *,
    reconcile: bool = False,
    verify_decl: FamilyDecl[KeyT, Any, Any, Any] | None = None,
    verify_env: Mapping[str, Any] | None = None,
    fs: Any = None,
) -> Pack[KeyT, Q, Any]:
    """Run a Stage-2 step body exclusively over the discovered tokens of
    ``barrier``.

    If ``verify_decl`` is given, checks the live filesystem against
    ``barrier`` before invoking ``body`` for any key.
    """
    if verify_decl is not None:
        barrier.assert_fresh(
            verify_decl,
            fixed_env if verify_env is None else verify_env,
            fs=fs,
        )
    fan = open_fan_out(decl, fixed_env, fs=fs)
    try:
        for tok in barrier:
            chk = fan.emit(tok.key)
            body(tok, chk)
    except BaseException:
        fan.abort("stage2 body raised")
        raise
    return fan.seal(reconcile=reconcile)


# ---------------------------------------------------------------------------
# Epistemic queries (strict 4-answer discipline)
# ---------------------------------------------------------------------------


def covers[KeyT](
    target: KeySet[KeyT] | Pack[KeyT, Any, Any] | Barrier[KeyT], key: KeyT
) -> FamilyAnswer:
    """Does ``target`` cover ``key``?"""
    ks = target if isinstance(target, KeySet) else target.keyset
    if key in ks.keys:
        p = ks.snapshot_paths.get(key)
        return FamilyAnswer(
            status="witnessed",
            value=True,
            assumptions=(),
            witness={"key": key},
            rendered=None if p is None else str(p),
            reason="key is present in the recorded KeySet witness",
        )
    if ks.coverage == "reconciled":
        return FamilyAnswer(
            status="conditional",
            value=False,
            assumptions=ks.assumptions,
            reason="key absent from reconciled snapshot; conditional on assumptions",
        )
    if ks.coverage == "scanned":
        return FamilyAnswer(
            status="conditional",
            value=False,
            assumptions=ks.assumptions,
            reason="key absent from point-in-time scan; conditional on assumptions",
        )
    return FamilyAnswer(
        status="unknown",
        value=None,
        assumptions=(),
        reason="coverage='reported' only; an unreported key may exist on disk",
    )


def disjoint_keys[KeyT](
    left: KeySet[KeyT] | Pack[KeyT, Any, Any] | Barrier[KeyT],
    right: KeySet[KeyT] | Pack[KeyT, Any, Any] | Barrier[KeyT],
) -> FamilyAnswer:
    """Are the key sets of ``left`` and ``right`` disjoint?"""
    lks = left if isinstance(left, KeySet) else left.keyset
    rks = right if isinstance(right, KeySet) else right.keyset
    overlap = lks.keys & rks.keys
    if overlap:
        sample = next(iter(sorted(overlap, key=repr)))
        lp = lks.snapshot_paths.get(sample)
        return FamilyAnswer(
            status="witnessed",
            value=False,
            assumptions=(),
            witness={"shared_key": sample},
            rendered=None if lp is None else str(lp),
            reason="both key sets contain a shared key",
        )
    if lks.coverage == "reconciled" and rks.coverage == "reconciled":
        combined = tuple(sorted(set(lks.assumptions) | set(rks.assumptions)))
        return FamilyAnswer(
            status="conditional",
            value=True,
            assumptions=combined,
            reason="no overlap between reconciled snapshots",
        )
    return FamilyAnswer(
        status="unknown",
        value=None,
        assumptions=(),
        reason="at least one side is not reconciled; unreported keys may collide",
    )


def all_in_keyset[KeyT](
    target: KeySet[KeyT] | Pack[KeyT, Any, Any] | Barrier[KeyT],
    required_keys: Iterable[KeyT],
) -> FamilyAnswer:
    """Pure witness query: is every key in ``required_keys`` contained in the
    recorded finite `KeySet` witness (says nothing about unlisted disk keys)?"""
    ks = target if isinstance(target, KeySet) else target.keyset
    missing = [k for k in required_keys if k not in ks.keys]
    if not missing:
        return FamilyAnswer(
            status="proved",
            value=True,
            assumptions=(),
            reason="every required key is a member of the finite KeySet witness",
        )
    first = missing[0]
    return FamilyAnswer(
        status="witnessed",
        value=False,
        assumptions=(),
        witness={"missing_key": first},
        reason="required key is absent from the finite KeySet witness",
    )


def purge_safe[KeyT](
    stage1_barrier: Barrier[KeyT],
    stage2_pack: Pack[KeyT, Any, Any],
) -> FamilyAnswer:
    """Is it safe to purge Stage-1 raw inputs given ``stage1_barrier`` and
    ``stage2_pack``?

    Never returns ``"proved"``: filesystem purge safety always depends on
    closed-world, complete-listing, no-alias, and no-inter-stage-writer
    assumptions.
    """
    missing = [k for k in stage1_barrier.keyset.ordered if k not in stage2_pack.keyset.keys]
    if missing:
        first = missing[0]
        return FamilyAnswer(
            status="witnessed",
            value=False,
            assumptions=(),
            witness={"missing_key": first},
            reason="a discovered Stage-1 key was not confirmed in Stage-2 pack",
        )
    if (
        stage1_barrier.keyset.coverage == "reconciled"
        and stage2_pack.keyset.coverage == "reconciled"
    ):
        assumptions = tuple(
            sorted(
                set(stage1_barrier.keyset.assumptions)
                | set(stage2_pack.keyset.assumptions)
            )
        )
        return FamilyAnswer(
            status="conditional",
            value=True,
            assumptions=assumptions,
            reason="every reconciled Stage-1 key is confirmed in reconciled Stage-2 pack",
        )
    return FamilyAnswer(
        status="unknown",
        value=None,
        assumptions=(),
        reason="purge safety cannot be decided from unreconciled (reported-only) families",
    )

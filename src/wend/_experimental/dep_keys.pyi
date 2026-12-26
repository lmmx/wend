# Static half of wend._experimental.dep_keys: existential / dependent key-set
# families (ΣK. ...).
#
# What pyright/ty enforce statically:
# - KeyToken[KeyT] cannot be constructed from raw KeyT or a KeySet: only a
#   sealed Pack or Barrier yields tokens via iteration or `.tokens`.
# - FanOut exposes no member()/members()/tokens: Confirmed exit evidence does
#   not exist before seal() succeeds.
# - Checked[C, K] and Confirmed[Q, K] are not assignable to each other, nor to
#   Path, Pack, Barrier, or KeySet.
# - ReconciledPack <: Pack and ReconciledBarrier <: Barrier: a consumer
#   requiring reconciled discovery rejects an unreconciled Pack/Barrier.
# - Seal overload: seal(reconcile=True) -> ReconciledPack; default -> Pack.
#
# What pyright/ty do NOT enforce statically (enforced at runtime via
# ForeignKeyError):
# - Cross-instance token isolation (a KeyToken from pack_a passed to pack_b),
#   because Python type checkers lack generative existential type variables.

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Generic, Literal, TypeVar, overload

from .._expr import PathExpr
from .._kinds import Checked, Confirmed, Unspecified
from ..conditions import Step
from ..errors import ConditionError, ContainmentError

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

class DepKeyError(Exception): ...
class ForeignKeyError(DepKeyError, KeyError): ...
class DuplicateKeyError(DepKeyError, ValueError): ...
class EmptyFamilyError(DepKeyError, ValueError): ...
class AliasError(DepKeyError, ContainmentError): ...

class UnreconciledFamilyError(DepKeyError, ConditionError):
    report: ReconciliationReport[Any]
    def __init__(
        self, report: ReconciliationReport[Any], message: str = ...
    ) -> None: ...

@dataclass(frozen=True, slots=True)
class FamilyAnswer:
    status: AnswerKind
    value: bool | None
    assumptions: tuple[str, ...] = ...
    witness: dict[str, Any] | None = ...
    rendered: str | None = ...
    reason: str = ...

@dataclass(frozen=True, slots=True)
class FamilyDecl(Generic[KeyT, C, K, Q]):  # noqa: UP046
    expr: PathExpr[C, K, Q]
    open_params: tuple[str, ...]
    encode: Callable[[KeyT], Mapping[str, Any]]
    decode: Callable[[Mapping[str, Any]], KeyT]
    scan_root: PathExpr[Any, Any, Any] | None = ...
    sibling_expr: PathExpr[Any, Any, Any] | None = ...
    allow_empty: bool = ...
    name: str = ...
    @property
    def open_set(self) -> frozenset[str]: ...
    def validate_fixed_env(self, fixed_env: Mapping[str, Any]) -> None: ...
    def bind(self, fixed_env: Mapping[str, Any]) -> PathExpr[C, K, Q]: ...
    def encode_key(self, key: KeyT) -> dict[str, Any]: ...
    def render_key(self, fixed_env: Mapping[str, Any], key: KeyT) -> Path: ...
    def bind_scan_root(self, fixed_env: Mapping[str, Any]) -> Path | None: ...
    def bind_sibling(
        self, fixed_env: Mapping[str, Any]
    ) -> PathExpr[Any, Any, Any] | None: ...

class _TokenSeal:
    """Private sentinel preventing direct construction of `KeyToken`."""

class KeyToken(Generic[KeyT]):  # noqa: UP046
    def __init__(self, _seal: _TokenSeal, _key: KeyT) -> None: ...
    @property
    def key(self) -> KeyT: ...

@dataclass(frozen=True, slots=True)
class KeySet(Generic[KeyT]):  # noqa: UP046
    keys: frozenset[KeyT]
    ordered: tuple[KeyT, ...]
    coverage: CoverageMode
    assumptions: tuple[str, ...]
    pack_id: str
    family_name: str
    snapshot_paths: Mapping[KeyT, Path]
    def __len__(self) -> int: ...
    def __contains__(self, item: object) -> bool: ...
    def __iter__(self) -> Iterator[KeyT]: ...

@dataclass(frozen=True, slots=True)
class ReconciliationReport(Generic[KeyT]):  # noqa: UP046
    reported: frozenset[KeyT]
    scanned: frozenset[KeyT]
    unlisted: tuple[tuple[KeyT, Path], ...]
    missing_on_disk: tuple[KeyT, ...]
    strays: tuple[Path, ...]
    aliased: tuple[tuple[Path, Path], ...]
    assumptions: tuple[str, ...] = ...
    @property
    def is_clean(self) -> bool: ...

class Pack(Generic[KeyT, Q, K]):  # noqa: UP046
    keyset: KeySet[KeyT]
    decl: FamilyDecl[KeyT, Any, Any, Q]
    fixed_env: Mapping[str, Any]
    context_evidence: Mapping[str, Checked[Any, Any]]
    @property
    def tokens(self) -> tuple[KeyToken[KeyT], ...]: ...
    def __len__(self) -> int: ...
    def __iter__(self) -> Iterator[KeyToken[KeyT]]: ...
    def member(self, token: KeyToken[KeyT]) -> Confirmed[Q, K]: ...
    def members(self) -> tuple[tuple[KeyToken[KeyT], Confirmed[Q, K]], ...]: ...
    def require_reconciled(self) -> ReconciledPack[KeyT, Q, K]: ...
    def reconcile_now(self, *, fs: Any = ...) -> ReconciliationReport[KeyT]: ...

class ReconciledPack(Pack[KeyT, Q, K]):  # noqa: UP046
    report: ReconciliationReport[KeyT]

class FanOut(Generic[KeyT, C, K, Q]):  # noqa: UP046
    decl: FamilyDecl[KeyT, C, K, Q]
    fixed_env: Mapping[str, Any]
    context_evidence: Mapping[str, Checked[Any, Any]]
    @property
    def emitted_keys(self) -> frozenset[KeyT]: ...
    @property
    def is_sealed(self) -> bool: ...
    def path_for(self, key: KeyT) -> Path: ...
    def emit(self, key: KeyT) -> Checked[C, Unspecified]: ...
    def abort(self, reason: str = ...) -> None: ...
    @overload
    def seal(self, *, reconcile: Literal[True]) -> ReconciledPack[KeyT, Q, Unspecified]: ...
    @overload
    def seal(
        self, *, reconcile: Literal[False] = ...
    ) -> Pack[KeyT, Q, Unspecified]: ...

class Barrier(Generic[KeyT]):  # noqa: UP046
    keyset: KeySet[KeyT]
    sources: Mapping[KeyT, tuple[str, ...]]
    pack_count: int
    empty_packs: tuple[str, ...]
    @property
    def tokens(self) -> tuple[KeyToken[KeyT], ...]: ...
    def __len__(self) -> int: ...
    def __iter__(self) -> Iterator[KeyToken[KeyT]]: ...
    def sources_of(self, token: KeyToken[KeyT]) -> tuple[str, ...]: ...
    def recheck(
        self,
        decl: FamilyDecl[KeyT, Any, Any, Any],
        fixed_env: Mapping[str, Any],
        *,
        fs: Any = ...,
    ) -> ReconciliationReport[KeyT]: ...
    def assert_fresh(
        self,
        decl: FamilyDecl[KeyT, Any, Any, Any],
        fixed_env: Mapping[str, Any],
        *,
        fs: Any = ...,
    ) -> ReconciliationReport[KeyT]: ...

class ReconciledBarrier(Barrier[KeyT]):  # noqa: UP046
    ...

def open_fan_out(
    decl: FamilyDecl[KeyT, C, K, Q],
    fixed_env: Mapping[str, Any],
    *,
    context: Step | Mapping[str, PathExpr[Any, Any, Any]] | None = ...,
    allow_duplicate: bool = ...,
    fs: Any = ...,
) -> FanOut[KeyT, C, K, Q]: ...
def promote_reconciled(
    pack: Pack[KeyT, Q, K], *, fs: Any = ...
) -> ReconciledPack[KeyT, Q, K]: ...
@overload
def fan_in(
    packs: Sequence[ReconciledPack[KeyT, Any, Any]],
    *,
    require_reconciled: bool = ...,
    name: str = ...,
) -> ReconciledBarrier[KeyT]: ...
@overload
def fan_in(
    packs: Sequence[Pack[KeyT, Any, Any]],
    *,
    require_reconciled: Literal[True],
    name: str = ...,
) -> ReconciledBarrier[KeyT]: ...
@overload
def fan_in(
    packs: Sequence[Pack[KeyT, Any, Any]],
    *,
    require_reconciled: Literal[False] = ...,
    name: str = ...,
) -> Barrier[KeyT]: ...
@overload
def stage2_for_each(
    barrier: Barrier[KeyT],
    decl: FamilyDecl[KeyT, C, K, Q],
    fixed_env: Mapping[str, Any],
    body: Callable[[KeyToken[KeyT], Checked[C, Unspecified]], None],
    *,
    reconcile: Literal[True],
    verify_decl: FamilyDecl[KeyT, Any, Any, Any] | None = ...,
    verify_env: Mapping[str, Any] | None = ...,
    fs: Any = ...,
) -> ReconciledPack[KeyT, Q, Unspecified]: ...
@overload
def stage2_for_each(
    barrier: Barrier[KeyT],
    decl: FamilyDecl[KeyT, C, K, Q],
    fixed_env: Mapping[str, Any],
    body: Callable[[KeyToken[KeyT], Checked[C, Unspecified]], None],
    *,
    reconcile: Literal[False] = ...,
    verify_decl: FamilyDecl[KeyT, Any, Any, Any] | None = ...,
    verify_env: Mapping[str, Any] | None = ...,
    fs: Any = ...,
) -> Pack[KeyT, Q, Unspecified]: ...
def scan_family(
    decl: FamilyDecl[KeyT, Any, Any, Any],
    fixed_env: Mapping[str, Any],
    *,
    fs: Any = ...,
) -> KeySet[KeyT]: ...
def covers(
    target: KeySet[KeyT] | Pack[KeyT, Any, Any] | Barrier[KeyT], key: KeyT
) -> FamilyAnswer: ...
def disjoint_keys(
    left: KeySet[KeyT] | Pack[KeyT, Any, Any] | Barrier[KeyT],
    right: KeySet[KeyT] | Pack[KeyT, Any, Any] | Barrier[KeyT],
) -> FamilyAnswer: ...
def all_in_keyset(
    target: KeySet[KeyT] | Pack[KeyT, Any, Any] | Barrier[KeyT],
    required_keys: Iterable[KeyT],
) -> FamilyAnswer: ...
def purge_safe(
    stage1_barrier: Barrier[KeyT],
    stage2_pack: Pack[KeyT, Any, Any],
) -> FamilyAnswer: ...

# Static type half of wend._experimental.evidence_flow.
# Keeps historical evidence (Checked, Confirmed) strictly separate from
# assumption-scoped beliefs (Believed), makes directly constructed Believed
# unforgeable (Believed[Never, Unspecified]), preserves phase separation, and
# never preserves IsFile unsafely across entailment.

from collections.abc import Iterable, Mapping
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any, Final, Generic, Literal, Never, TypeVar, overload

from .._expr import PathExpr
from .._kinds import C, Checked, Confirmed, Q, Unspecified
from ..conditions import Step

type PlatformModel = Literal["posix_cs", "posix_ci", "windows", "fsspec"]

PLATFORMS: Final[frozenset[str]]
CASE_INSENSITIVE_PLATFORMS: Final[frozenset[str]]
SYMLINK_CAPABLE_PLATFORMS: Final[frozenset[str]]

ASSUMPTION_CLOSED_WORLD: Final[str]
ASSUMPTION_DECLARED_EFFECTS: Final[str]
ASSUMPTION_LEXICAL_IDENTITY: Final[str]
ASSUMPTION_CASE_SENSITIVE: Final[str]
ASSUMPTION_CASE_INSENSITIVE: Final[str]
ASSUMPTION_NO_SYMLINK_REDIRECTION: Final[str]

MUTATING_VERBS: Final[frozenset[str]]
EXISTENCE_IMPLYING_ATOMS: Final[frozenset[str]]
NON_EPOCH_TRANSPORTABLE_ATOMS: Final[frozenset[str]]

A = TypeVar("A", contravariant=True, default=Never)
K = TypeVar("K", bound=Unspecified, covariant=True, default=Unspecified)
_A_inv = TypeVar("_A_inv")
_K_inv = TypeVar("_K_inv", bound=Unspecified)

__all__ = [
    "ASSUMPTION_CASE_INSENSITIVE",
    "ASSUMPTION_CASE_SENSITIVE",
    "ASSUMPTION_CLOSED_WORLD",
    "ASSUMPTION_DECLARED_EFFECTS",
    "ASSUMPTION_LEXICAL_IDENTITY",
    "ASSUMPTION_NO_SYMLINK_REDIRECTION",
    "Believed",
    "EvidenceLedger",
    "PlatformModel",
    "StepEvidence",
    "affected",
    "canonical_path",
    "entail_dir",
    "entail_exists",
    "may_redirect",
    "strictly_below",
]

def canonical_path(
    path: str | Path, platform: PlatformModel = "posix_cs"
) -> str: ...
def strictly_below(
    child: str | Path,
    parent: str | Path,
    platform: PlatformModel = "posix_cs",
) -> bool: ...
def affected(
    mutated: str | Path,
    target: str | Path,
    platform: PlatformModel = "posix_cs",
) -> bool: ...
def may_redirect(
    mutated: str | Path,
    base: str | Path,
    platform: PlatformModel = "posix_cs",
) -> bool: ...

# Same-phase, same-moment, assumption-free historical evidence entailment.
# Because Checked/Confirmed are contravariant in their atom parameter,
# Checked[Literal["read", "file"], IsFile] <: Checked[Literal["read"], Any].
# Return type always drops IsFile (Unspecified) and never crosses phases.
@overload
def entail_exists(
    ev: Checked[Literal["read"], Any],
) -> Checked[Literal["exists"], Unspecified]: ...
@overload
def entail_exists(
    ev: Confirmed[Literal["read"], Any],
) -> Confirmed[Literal["exists"], Unspecified]: ...
@overload
def entail_dir(
    ev: Checked[Literal["list"], Any],
) -> Checked[Literal["exists", "dir"], Unspecified]: ...
@overload
def entail_dir(
    ev: Confirmed[Literal["list"], Any],
) -> Confirmed[Literal["exists", "dir"], Unspecified]: ...

class Believed(Generic[A, K]):  # noqa: UP046
    """An immutable belief scoped to an EvidenceLedger's assumptions.

    Constructed directly, it certifies nothing: Believed[Never, Unspecified].
    """

    def __init__(
        self: Believed[Never, Unspecified],
        path: Path,
        atoms: frozenset[str] = ...,
        *,
        origin: Checked[Any, Any] | Confirmed[Any, Any] | None = ...,
        target: PathExpr[Any, Any, Any] | None = ...,
        epoch: int | None = ...,
        fs: Any = ...,
        platform: PlatformModel = ...,
        bases: tuple[Path, ...] = ...,
        assumptions: frozenset[str] = ...,
        rule: str = ...,
    ) -> None: ...
    @property
    def path(self) -> Path: ...
    @property
    def atoms(self) -> frozenset[str]: ...
    @property
    def origin(self) -> Checked[Any, Any] | Confirmed[Any, Any] | None: ...
    @property
    def target(self) -> PathExpr[Any, Any, Any] | None: ...
    @property
    def epoch(self) -> int | None: ...
    @property
    def fs(self) -> Any: ...
    @property
    def platform(self) -> PlatformModel: ...
    @property
    def bases(self) -> tuple[Path, ...]: ...
    @property
    def assumptions(self) -> frozenset[str]: ...
    @property
    def rule(self) -> str: ...

class StepEvidence:
    step: Step
    entry_epoch: int
    exit_epoch: int | None
    checked: dict[str, Checked[Any, Any]]
    believed: dict[str, Believed[Any, Any]]
    confirmed: dict[str, Confirmed[Any, Any]]
    confirmed_believed: dict[str, Believed[Any, Any]]
    def entry_checked(self, port: PathExpr[C, Any, Any]) -> Checked[C]: ...
    def exit_confirmed(self, port: PathExpr[Any, Any, Q]) -> Confirmed[Q]: ...

type _ExistsSource = (
    Believed[Literal["exists"], Any]
    | Believed[Literal["read"], Any]
    | Believed[Literal["list"], Any]
    | Checked[Literal["exists"], Any]
    | Checked[Literal["read"], Any]
    | Checked[Literal["list"], Any]
    | Confirmed[Literal["exists"], Any]
    | Confirmed[Literal["read"], Any]
    | Confirmed[Literal["list"], Any]
)

type _AbsentSource = (
    Believed[Literal["absent"], Any]
    | Checked[Literal["absent"], Any]
    | Confirmed[Literal["absent"], Any]
)

class EvidenceLedger:
    platform: PlatformModel
    fs: Any
    epoch: int
    def __init__(
        self,
        *,
        fs: Any = None,
        platform: PlatformModel = "posix_cs",
    ) -> None: ...
    def advance_epoch(self) -> int: ...
    def is_valid(self, belief: Believed[Any, Any]) -> bool: ...
    def invalidation_reason(self, belief: Believed[Any, Any]) -> str | None: ...
    def active_beliefs(self) -> tuple[Believed[Any, Any], ...]: ...
    @overload
    def record(
        self,
        ev: Checked[_A_inv, _K_inv],
        *,
        target: PathExpr[Any, Any, Any] | None = None,
        atoms: None = None,
    ) -> Believed[_A_inv, _K_inv]: ...
    @overload
    def record(
        self,
        ev: Confirmed[_A_inv, _K_inv],
        *,
        target: PathExpr[Any, Any, Any] | None = None,
        atoms: None = None,
    ) -> Believed[_A_inv, _K_inv]: ...
    @overload
    def record(
        self,
        ev: Checked[Any, Any] | Confirmed[Any, Any],
        *,
        target: PathExpr[Any, Any, Any] | None = None,
        atoms: frozenset[str],
    ) -> Believed[Never, Unspecified]: ...
    def derive_ancestor_dir(
        self,
        source: _ExistsSource,
        ancestor: Path | str | PathExpr[Any, Any, Any],
        *,
        env: Mapping[str, Any] | None = None,
    ) -> Believed[Literal["exists", "dir"], Unspecified]: ...
    def derive_absent_descendant(
        self,
        source: _AbsentSource,
        descendant: Path | str | PathExpr[Any, Any, Any],
        *,
        env: Mapping[str, Any] | None = None,
    ) -> Believed[Literal["absent"], Unspecified]: ...
    @overload
    def transport(
        self,
        source: Believed[_A_inv, _K_inv],
        target: PathExpr[Any, Any, Any],
        *,
        env: Mapping[str, Any] | None = None,
        require_symbolic_same: bool = False,
    ) -> Believed[_A_inv, _K_inv]: ...
    @overload
    def transport(
        self,
        source: Checked[_A_inv, _K_inv],
        target: PathExpr[Any, Any, Any],
        *,
        env: Mapping[str, Any] | None = None,
        require_symbolic_same: bool = False,
    ) -> Believed[_A_inv, _K_inv]: ...
    @overload
    def transport(
        self,
        source: Confirmed[_A_inv, _K_inv],
        target: PathExpr[Any, Any, Any],
        *,
        env: Mapping[str, Any] | None = None,
        require_symbolic_same: bool = False,
    ) -> Believed[_A_inv, _K_inv]: ...
    def mutate(
        self,
        path: Path | str,
        verbs: Iterable[str] = ...,
        *,
        fs: Any = ...,
    ) -> int: ...
    def run_step(
        self,
        step: Step,
        env: Mapping[str, Any] | None = None,
    ) -> AbstractContextManager[StepEvidence]: ...

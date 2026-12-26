# Static type half of wend._experimental.invalidation.
# Separates historical check events (Checked, Confirmed) from causally
# versioned, assumption-scoped beliefs (Belief). Directly constructed Belief
# carries Belief[Never, Unspecified]; dynamic atoms= subsetting drops static
# atom claims; entail_exists/entail_dir drop IsFile and preserve phase.

from collections.abc import Iterable, Mapping
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any, Final, Generic, Literal, Never, TypeVar, overload

from .._expr import PathExpr
from .._kinds import Checked, Confirmed, Unspecified
from ..conditions import Step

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

PLATFORMS: Final[frozenset[str]]
CASE_INSENSITIVE_PLATFORMS: Final[frozenset[str]]
UNICODE_NORM_PLATFORMS: Final[frozenset[str]]
SYMLINK_CAPABLE_PLATFORMS: Final[frozenset[str]]

ASSUMPTION_CLOSED_WORLD: Final[str]
ASSUMPTION_DECLARED_EFFECTS: Final[str]
ASSUMPTION_LEXICAL_IDENTITY: Final[str]
ASSUMPTION_CASE_SENSITIVE: Final[str]
ASSUMPTION_CASE_1TO1: Final[str]
ASSUMPTION_NTFS_UPCASE: Final[str]
ASSUMPTION_UNICODE_NORM: Final[str]
ASSUMPTION_UNICODE_TABLE_VER: Final[str]
ASSUMPTION_WIN32_STRIP: Final[str]
ASSUMPTION_NO_SYMLINK_REDIRECTION: Final[str]
ASSUMPTION_NO_HARDLINK_ALIASING: Final[str]
ASSUMPTION_NO_BIND_MOUNT_ALIASING: Final[str]
ASSUMPTION_NO_EXTERNAL_UNORDERED_WRITER: Final[str]

EXISTENCE_IMPLYING_ATOMS: Final[frozenset[str]]
DIR_CAPABILITY_ATOMS: Final[frozenset[str]]
DIR_SNAPSHOT_ATOMS: Final[frozenset[str]]
INODE_CONTENT_PERM_ATOMS: Final[frozenset[str]]
NAME_ONLY_ATOMS: Final[frozenset[str]]
MUTATING_VERBS: Final[frozenset[str]]
CONTENT_VERBS: Final[frozenset[str]]
STRUCTURAL_VERBS: Final[frozenset[str]]
NON_EPOCH_TRANSPORTABLE_ATOMS: Final[frozenset[str]]

A = TypeVar("A", contravariant=True, default=Never)
K = TypeVar("K", bound=Unspecified, covariant=True, default=Unspecified)
_A_inv = TypeVar("_A_inv")
_K_inv = TypeVar("_K_inv", bound=Unspecified)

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

class InvalidationError(ValueError): ...
class UnorderedEvidenceError(InvalidationError): ...
class StaleEvidenceError(InvalidationError): ...
class ForeignBeliefError(InvalidationError): ...

class CausalBracket:
    after_version: int
    before_version: int
    def __init__(self, after_version: int, before_version: int) -> None: ...

class ObservationWindow:
    @property
    def after_version(self) -> int: ...
    @property
    def bracket(self) -> CausalBracket: ...

class AliasVerdict:
    kind: AnswerKind
    relation: AliasRelation
    platform: PlatformModel
    assumptions: frozenset[str]
    detail: str
    @property
    def may_alias(self) -> bool: ...

def win_reserved_device(seg: str) -> str | None: ...
def canonical_path(
    path: str | Path, platform: PlatformModel = "posix_cs"
) -> str: ...
def platform_alias_verdict(
    a: str | Path, b: str | Path, platform: PlatformModel = "posix_cs"
) -> AliasVerdict: ...
def strictly_below(
    child: str | Path, parent: str | Path, platform: PlatformModel = "posix_cs"
) -> bool: ...
def may_redirect(
    mutated: str | Path, base: str | Path, platform: PlatformModel = "posix_cs"
) -> bool: ...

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

class ExactPath:
    path: Path
    verbs: frozenset[str]
    def __init__(self, path: Path | str, verbs: frozenset[str] = ...) -> None: ...

class Subtree:
    root: Path
    verbs: frozenset[str]
    def __init__(self, root: Path | str, verbs: frozenset[str] = ...) -> None: ...

class FamilyRegion:
    expr: PathExpr[Any, Any, Any]
    key_env: Mapping[str, Any]
    open_params: frozenset[str]
    verbs: frozenset[str]
    def __init__(
        self,
        expr: PathExpr[Any, Any, Any],
        key_env: Mapping[str, Any],
        open_params: frozenset[str] = ...,
        verbs: frozenset[str] = ...,
    ) -> None: ...
    @property
    def bound_expr(self) -> PathExpr[Any, Any, Any]: ...
    @property
    def literal_prefix(self) -> tuple[str, tuple[str, ...]] | None: ...

class ReplaceSweep:
    expr: PathExpr[Any, Any, Any]
    key_env: Mapping[str, Any]
    open_params: frozenset[str]
    kept_paths: frozenset[Path]
    def __init__(
        self,
        expr: PathExpr[Any, Any, Any],
        key_env: Mapping[str, Any],
        open_params: frozenset[str] = ...,
        kept_paths: frozenset[Path] = ...,
    ) -> None: ...
    @property
    def as_family(self) -> FamilyRegion: ...

class MoveRegion:
    src: ExactPath | Subtree | FamilyRegion
    dst: ExactPath | Subtree | FamilyRegion
    verbs: frozenset[str]
    def __init__(
        self,
        src: ExactPath | Subtree | FamilyRegion,
        dst: ExactPath | Subtree | FamilyRegion,
        verbs: frozenset[str] = ...,
    ) -> None: ...

type MutationRegion = ExactPath | Subtree | FamilyRegion | ReplaceSweep | MoveRegion

class Belief(Generic[A, K]):  # noqa: UP046
    def __init__(
        self: Belief[Never, Unspecified],
        path: Path,
        atoms: frozenset[str] = ...,
        *,
        origin: Checked[Any, Any] | Confirmed[Any, Any] | None = ...,
        target: PathExpr[Any, Any, Any] | None = ...,
        version: int | None = ...,
        platform: PlatformModel = ...,
        bases: tuple[Path, ...] = ...,
        assumptions: frozenset[str] = ...,
        rule: str = ...,
    ) -> None: ...
    @property
    def id(self) -> int: ...
    @property
    def path(self) -> Path: ...
    @property
    def atoms(self) -> frozenset[str]: ...
    @property
    def origin(self) -> Checked[Any, Any] | Confirmed[Any, Any] | None: ...
    @property
    def target(self) -> PathExpr[Any, Any, Any] | None: ...
    @property
    def version(self) -> int | None: ...
    @property
    def platform(self) -> PlatformModel: ...
    @property
    def bases(self) -> tuple[Path, ...]: ...
    @property
    def assumptions(self) -> frozenset[str]: ...
    @property
    def rule(self) -> str: ...

class InvalidationReceipt:
    version: int
    region: MutationRegion
    revoked_ids: tuple[int, ...]
    reasons: Mapping[int, str]
    answer_kind: AnswerKind
    assumptions: frozenset[str]

type _ExistsBelief = (
    Belief[Literal["exists"], Any]
    | Belief[Literal["read"], Any]
    | Belief[Literal["list"], Any]
)

class CausalLedger:
    platform: PlatformModel
    fs: Any
    version: int
    use_index: bool
    def __init__(
        self,
        *,
        fs: Any = None,
        platform: PlatformModel = "posix_cs",
        use_index: bool = True,
    ) -> None: ...
    def advance_version(self) -> int: ...
    def register_hardlink(self, path_a: Path | str, path_b: Path | str) -> None: ...
    def register_bind_mount(self, mount_a: Path | str, mount_b: Path | str) -> None: ...
    def is_valid(self, belief: Belief[Any, Any]) -> bool: ...
    def invalidation_reason(self, belief: Belief[Any, Any]) -> str | None: ...
    def active_beliefs(self) -> tuple[Belief[Any, Any], ...]: ...
    def bracket(self) -> AbstractContextManager[ObservationWindow]: ...
    def current_bracket(self, after_version: int) -> CausalBracket: ...
    @overload
    def record(
        self,
        ev: Checked[_A_inv, _K_inv],
        *,
        bracket: CausalBracket | None = None,
        target: PathExpr[Any, Any, Any] | None = None,
        atoms: None = None,
    ) -> Belief[_A_inv, _K_inv]: ...
    @overload
    def record(
        self,
        ev: Confirmed[_A_inv, _K_inv],
        *,
        bracket: CausalBracket | None = None,
        target: PathExpr[Any, Any, Any] | None = None,
        atoms: None = None,
    ) -> Belief[_A_inv, _K_inv]: ...
    @overload
    def record(
        self,
        ev: Checked[Any, Any] | Confirmed[Any, Any],
        *,
        bracket: CausalBracket | None = None,
        target: PathExpr[Any, Any, Any] | None = None,
        atoms: frozenset[str],
    ) -> Belief[Never, Unspecified]: ...
    @overload
    def observe(
        self,
        expr: PathExpr[_A_inv, Any, Any],
        env: Mapping[str, Any] | None = None,
        *,
        phase: Literal["requires"] = "requires",
    ) -> Belief[_A_inv, Unspecified]: ...
    @overload
    def observe(
        self,
        expr: PathExpr[Any, Any, _A_inv],
        env: Mapping[str, Any] | None = None,
        *,
        phase: Literal["ensures"],
    ) -> Belief[_A_inv, Unspecified]: ...
    def record_snapshot(
        self,
        dir_path: Path | str,
        atoms: frozenset[str],
        *,
        bracket: CausalBracket,
        target: PathExpr[Any, Any, Any] | None = None,
    ) -> Belief[Never, Unspecified]: ...
    def derive_ancestor_dir(
        self,
        source: _ExistsBelief,
        ancestor: Path | str | PathExpr[Any, Any, Any],
        *,
        env: Mapping[str, Any] | None = None,
    ) -> Belief[Literal["exists", "dir"], Unspecified]: ...
    def apply_mutation(
        self,
        region: MutationRegion,
        *,
        fs: Any = ...,
    ) -> InvalidationReceipt: ...
    def mutate(
        self,
        path: Path | str,
        verbs: Iterable[str] = ...,
        *,
        fs: Any = ...,
    ) -> InvalidationReceipt: ...
    def move(
        self,
        src: Path | str | Subtree | FamilyRegion,
        dst: Path | str | Subtree | FamilyRegion,
    ) -> InvalidationReceipt: ...
    def replace_sweep(
        self,
        expr: PathExpr[Any, Any, Any],
        key_env: Mapping[str, Any],
        *,
        open_params: Iterable[str] = ...,
        kept_paths: Iterable[Path | str] = ...,
    ) -> InvalidationReceipt: ...
    def run_step(
        self,
        step: Step,
        env: Mapping[str, Any] | None = None,
    ) -> AbstractContextManager[dict[str, Belief[Any, Any]]]: ...

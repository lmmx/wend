# Static typestate & sum-outcome interface for wend._experimental.step_receipt.
#
# Guarantees checked by pyright@1.1.414 and ty@1.5.0:
# 1. `InFlightCheck` is strictly distinct from `ExitReceipt`, `Checked`,
#    `Confirmed`, and `Path` (no `/` join, no `__fspath__`).
# 2. `ExitReceipt` is distinct from `Checked` and `Confirmed` (explicit
#    `.to_confirmed()` projects out the point-in-time check event).
# 3. `InFlight` (active body handle) and `StepReceipt` (sealed post-finish
#    receipt) are distinct typestates: no `.outcome()` / `.all()` on `InFlight`,
#    no `.at()` / `.resolve()` / `.begin_temp()` / `.finish()` on `StepReceipt`.
# 4. `OptionalPort` yields `MadeOutcome | GoneOutcome` and `FallbackPort` yields
#    `MadeOutcome | GoneOutcome | FallbackOutcome` (exhaustive narrowing).
# 5. Hand-forging `InFlightCheck`, `ExitReceipt`, `MadeOutcome`, `GoneOutcome`,
#    or `FallbackOutcome` directly yields `Never` atoms / `Unspecified` kind.
# 6. `TempPort` cannot be passed to `StepReceipt.__getitem__`, `all()`,
#    `outcome()`, or `InFlight.at()`.

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Generic, Literal, Never, TypeVar, overload

from .._expr import PathExpr
from .._kinds import C, Confirmed, K, Q, Unspecified
from ..conditions import Step
from ..errors import ConditionError

__all__ = [
    "AbortedStepError",
    "AnswerKind",
    "AttributionError",
    "AttributionReport",
    "BranchOutcome",
    "BranchingPort",
    "DescendantInvalidation",
    "EffectProfile",
    "ExitReceipt",
    "FallbackOutcome",
    "FallbackPort",
    "FixedPort",
    "GoneOutcome",
    "InFlight",
    "InFlightCheck",
    "InvalidEndingError",
    "LifecycleError",
    "MadeOutcome",
    "MissingEndingError",
    "OpenPort",
    "OptionalPort",
    "PortSpec",
    "PreSnapshot",
    "StaleOutputError",
    "StepReceipt",
    "StepSpec",
    "TempHandle",
    "TempPort",
    "UncleanTempError",
    "UnlistedReport",
    "begin_step",
    "branching_port",
    "fallback_port",
    "fixed_port",
    "open_port",
    "optional_port",
    "temp_port",
]

type AnswerKind = Literal["proved", "conditional", "witnessed", "unknown"]

KReq = TypeVar("KReq", bound=Unspecified, covariant=True, default=Unspecified)
KEns = TypeVar("KEns", bound=Unspecified, covariant=True, default=Unspecified)
QM = TypeVar("QM", contravariant=True, default=Never)
KM = TypeVar("KM", bound=Unspecified, covariant=True, default=Unspecified)
QG = TypeVar("QG", contravariant=True, default=Never)
KG = TypeVar("KG", bound=Unspecified, covariant=True, default=Unspecified)
QF = TypeVar("QF", contravariant=True, default=Never)
KF = TypeVar("KF", bound=Unspecified, covariant=True, default=Unspecified)

class LifecycleError(RuntimeError): ...
class AbortedStepError(LifecycleError): ...
class MissingEndingError(LifecycleError): ...
class InvalidEndingError(ValueError): ...
class StaleOutputError(ConditionError):
    def __init__(self, message: str, *, path: str = "", condition: str = "write_attributed") -> None: ...

class UncleanTempError(ConditionError):
    def __init__(self, message: str, *, path: str = "", condition: str = "temp_absent") -> None: ...

class AttributionError(ConditionError):
    def __init__(self, message: str, *, path: str = "", condition: str = "attribution") -> None: ...

@dataclass(frozen=True, slots=True)
class PreSnapshot:
    path: Path
    exists: bool
    lstat_exists: bool
    is_symlink: bool
    is_dir: bool
    realpath: str | None
    dev: int | None
    ino: int | None
    size: int | None
    mtime_ns: int | None
    ctime_ns: int | None
    sha256: str | None
    indeterminate: bool = False
    fs_kind: str = "local"

@dataclass(frozen=True, slots=True)
class AttributionReport:
    path: Path
    status: str
    answer_kind: AnswerKind
    reason: str
    assumptions: tuple[str, ...]
    pre: PreSnapshot | None
    post: PreSnapshot | None

@dataclass(frozen=True, slots=True)
class UnlistedReport:
    port_name: str
    scanned: bool
    found: tuple[Path, ...]
    answer_kind: AnswerKind
    assumptions: tuple[str, ...]
    reason: str

@dataclass(frozen=True, slots=True)
class DescendantInvalidation:
    dir_path: Path
    port_name: str
    reason: str

@dataclass(frozen=True, slots=True)
class EffectProfile:
    verbs: frozenset[str]
    may_create: bool
    may_write: bool
    may_delete: bool
    may_delete_dir: bool
    affects_descendants: bool
    is_temp: bool
    is_directory: bool
    assumptions: tuple[str, ...] = ("declared_effects",)

class PortSpec:
    base: PathExpr[Any, Any, Any]
    effects: EffectProfile
    is_dir: bool
    is_temp: bool
    name: str
    @property
    def param_names(self) -> frozenset[str]: ...
    def all_exprs(self) -> tuple[PathExpr[Any, Any, Any], ...]: ...

class FixedPort(PortSpec, Generic[C, KReq, Q, KEns]):  # noqa: UP046
    expect_materialized: bool

class OpenPort(PortSpec, Generic[C, KReq, Q, KEns]):  # noqa: UP046
    expect_materialized: bool

class TempPort(PortSpec):
    def __init__(self, expr: PathExpr[Any, Any, Any]) -> None: ...

class _BaseBranchingPort(PortSpec):
    endings: dict[str, PathExpr[Any, Any, Any]]
    variant_paths: dict[str, PathExpr[Any, Any, Any]]

class BranchingPort(_BaseBranchingPort):
    def __init__(
        self,
        base: PathExpr[Any, Any, Any],
        endings: Mapping[str, PathExpr[Any, Any, Any]],
        *,
        is_dir: bool = False,
        allow_variant_tags: frozenset[str] = ...,
    ) -> None: ...

class OptionalPort(_BaseBranchingPort, Generic[QM, KM, QG, KG]):  # noqa: UP046
    made: PathExpr[Any, KM, QM]
    gone: PathExpr[Any, KG, QG]

class FallbackPort(_BaseBranchingPort, Generic[QM, KM, QG, KG, QF, KF]):  # noqa: UP046
    made: PathExpr[Any, KM, QM]
    gone: PathExpr[Any, KG, QG]
    fallback: PathExpr[Any, KF, QF]

def fixed_port(
    expr: PathExpr[C, Any, Q],
    *,
    is_dir: bool = False,
    expect_materialized: bool | None = None,
) -> FixedPort[C, Unspecified, Q, Unspecified]: ...

def open_port(
    expr: PathExpr[C, Any, Q],
    *,
    is_dir: bool = False,
    expect_materialized: bool | None = None,
) -> OpenPort[C, Unspecified, Q, Unspecified]: ...

def temp_port(expr: PathExpr[Any, Any, Any]) -> TempPort: ...

def optional_port(
    base: PathExpr[Any, Any, Any],
    *,
    made: PathExpr[Any, Any, QM],
    gone: PathExpr[Any, Any, QG],
    is_dir: bool = False,
) -> OptionalPort[QM, Unspecified, QG, Unspecified]: ...

def fallback_port(
    base: PathExpr[Any, Any, Any],
    *,
    made: PathExpr[Any, Any, QM],
    gone: PathExpr[Any, Any, QG],
    fallback: PathExpr[Any, Any, QF],
    is_dir: bool = False,
) -> FallbackPort[QM, Unspecified, QG, Unspecified, QF, Unspecified]: ...

def branching_port(
    base: PathExpr[Any, Any, Any],
    endings: Mapping[str, PathExpr[Any, Any, Any]],
    *,
    is_dir: bool = False,
) -> BranchingPort: ...

class StepSpec:
    effects: dict[str, EffectProfile]
    def __init__(
        self, ports: Mapping[str, PortSpec] | None = None, /, **kw: PortSpec
    ) -> None: ...
    @property
    def ports(self) -> Mapping[str, PortSpec]: ...
    @property
    def param_names(self) -> frozenset[str]: ...
    def name_of(self, port: PortSpec) -> str: ...
    def as_wend_step(self) -> Step: ...

class InFlightCheck(Generic[C, K]):  # noqa: UP046
    """In-flight precondition evidence; NOT a Checked, Confirmed, ExitReceipt, or Path."""

    def __init__(
        self: InFlightCheck[Never, Unspecified],
        path: Path,
        atoms: frozenset[str] = ...,
        bases: tuple[Path, ...] = ...,
        *,
        attempt_id: int = -1,
        port_name: str = "",
        fs: Any = None,
    ) -> None: ...
    @property
    def path(self) -> Path: ...
    @property
    def attempt_id(self) -> int: ...
    @property
    def port_name(self) -> str: ...
    @property
    def valid(self) -> bool: ...
    def require_active(self) -> None: ...
    @property
    def atoms(self) -> frozenset[str]: ...
    @property
    def bases(self) -> tuple[Path, ...]: ...

class TempHandle:
    @property
    def path(self) -> Path: ...
    @property
    def port_name(self) -> str: ...
    @property
    def attempt_id(self) -> int: ...
    @property
    def valid(self) -> bool: ...
    def require_active(self) -> None: ...

class ExitReceipt(Generic[Q, K]):  # noqa: UP046
    """Sealed post-exit evidence; NOT a Checked, Confirmed, InFlightCheck, or Path."""

    def __init__(
        self: ExitReceipt[Never, Unspecified],
        path: Path,
        atoms: frozenset[str] = ...,
        *,
        attempt_id: int = -1,
        port_name: str = "",
        bases: tuple[Path, ...] = ...,
        fs: Any = None,
        attribution: AttributionReport | None = None,
    ) -> None: ...
    @property
    def path(self) -> Path: ...
    @property
    def atoms(self) -> frozenset[str]: ...
    @property
    def bases(self) -> tuple[Path, ...]: ...
    @property
    def fs(self) -> Any: ...
    @property
    def attempt_id(self) -> int: ...
    @property
    def port_name(self) -> str: ...
    @property
    def attribution(self) -> AttributionReport: ...
    def to_confirmed(self) -> Confirmed[Q, K]: ...

@dataclass(frozen=True, slots=True)
class TempCleanupReceipt:
    port_name: str
    path: Path
    bindings: dict[str, Any]
    attribution: AttributionReport
    confirmed: Confirmed[Literal["absent"], Unspecified]

class BranchOutcome(Generic[Q, K]):  # noqa: UP046
    tag: str
    receipt: ExitReceipt[Q, K]
    descendant_invalidations: tuple[DescendantInvalidation, ...]
    @property
    def path(self) -> Path: ...
    @property
    def attribution(self) -> AttributionReport: ...

class MadeOutcome(BranchOutcome[Q, K]):
    tag: Literal["made"]
    def __init__(
        self: MadeOutcome[Never, Unspecified],
        tag: Literal["made"] = "made",
        receipt: ExitReceipt[Any, Any] = ...,
        descendant_invalidations: tuple[DescendantInvalidation, ...] = ...,
    ) -> None: ...

class GoneOutcome(BranchOutcome[Q, K]):
    tag: Literal["gone"]
    def __init__(
        self: GoneOutcome[Never, Unspecified],
        tag: Literal["gone"] = "gone",
        receipt: ExitReceipt[Any, Any] = ...,
        descendant_invalidations: tuple[DescendantInvalidation, ...] = ...,
    ) -> None: ...

class FallbackOutcome(BranchOutcome[Q, K]):
    tag: Literal["fallback"]
    cleared_primary: Confirmed[Literal["absent"], Unspecified] | None
    def __init__(
        self: FallbackOutcome[Never, Unspecified],
        tag: Literal["fallback"] = "fallback",
        receipt: ExitReceipt[Any, Any] = ...,
        descendant_invalidations: tuple[DescendantInvalidation, ...] = ...,
        cleared_primary: Confirmed[Literal["absent"], Unspecified] | None = None,
    ) -> None: ...

class InFlight:
    spec: StepSpec
    @property
    def attempt_id(self) -> int: ...
    @property
    def status(self) -> Literal["active", "finished", "aborted"]: ...
    @property
    def open(self) -> frozenset[str]: ...
    @overload
    def __getitem__(
        self, port: FixedPort[C, KReq, Any, Any]
    ) -> InFlightCheck[C, KReq]: ...
    @overload
    def __getitem__(
        self, port: _BaseBranchingPort
    ) -> InFlightCheck[Never, Unspecified]: ...
    @overload
    def at(
        self, port: OpenPort[C, KReq, Any, Any], /, **open: Any
    ) -> InFlightCheck[C, KReq]: ...
    @overload
    def at(
        self, port: _BaseBranchingPort, /, **open: Any
    ) -> InFlightCheck[Never, Unspecified]: ...
    def begin_temp(self, port: TempPort, /, **open: Any) -> TempHandle: ...
    @overload
    def resolve(
        self,
        port: OptionalPort[Any, Any, Any, Any],
        tag: Literal["made", "gone"],
        /,
        *,
        allow_noop: bool = False,
        **open: Any,
    ) -> None: ...
    @overload
    def resolve(
        self,
        port: FallbackPort[Any, Any, Any, Any, Any, Any],
        tag: Literal["made", "gone", "fallback"],
        /,
        *,
        allow_noop: bool = False,
        **open: Any,
    ) -> None: ...
    @overload
    def resolve(
        self,
        port: BranchingPort,
        tag: str,
        /,
        *,
        allow_noop: bool = False,
        **open: Any,
    ) -> None: ...
    def unlisted(self, port: PortSpec, /) -> UnlistedReport: ...
    def abort(self, reason: str = "aborted") -> None: ...
    def finish(self) -> StepReceipt: ...
    def __enter__(self) -> InFlight: ...
    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None: ...

class StepReceipt:
    spec: StepSpec
    @property
    def attempt_id(self) -> int: ...
    @property
    def temps_cleaned(self) -> tuple[TempCleanupReceipt, ...]: ...
    @property
    def temp_scan_reports(self) -> Mapping[str, UnlistedReport]: ...
    @property
    def unlisted_reports(self) -> Mapping[str, UnlistedReport]: ...
    @property
    def descendant_invalidations(self) -> tuple[DescendantInvalidation, ...]: ...
    @property
    def attributions(self) -> Mapping[str, tuple[AttributionReport, ...]]: ...
    def __getitem__(
        self, port: FixedPort[Any, Any, Q, KEns]
    ) -> ExitReceipt[Q, KEns]: ...
    def all(
        self, port: OpenPort[Any, Any, Q, KEns]
    ) -> tuple[tuple[dict[str, Any], ExitReceipt[Q, KEns]], ...]: ...
    @overload
    def outcome(
        self, port: OptionalPort[QM, KM, QG, KG]
    ) -> MadeOutcome[QM, KM] | GoneOutcome[QG, KG]: ...
    @overload
    def outcome(
        self, port: FallbackPort[QM, KM, QG, KG, QF, KF]
    ) -> MadeOutcome[QM, KM] | GoneOutcome[QG, KG] | FallbackOutcome[QF, KF]: ...
    @overload
    def outcome(self, port: BranchingPort) -> BranchOutcome[Never, Unspecified]: ...
    @overload
    def outcomes(
        self, port: OptionalPort[QM, KM, QG, KG]
    ) -> tuple[tuple[dict[str, Any], MadeOutcome[QM, KM] | GoneOutcome[QG, KG]], ...]: ...
    @overload
    def outcomes(
        self, port: FallbackPort[QM, KM, QG, KG, QF, KF]
    ) -> tuple[
        tuple[
            dict[str, Any],
            MadeOutcome[QM, KM] | GoneOutcome[QG, KG] | FallbackOutcome[QF, KF],
        ],
        ...,
    ]: ...
    @overload
    def outcomes(
        self, port: BranchingPort
    ) -> tuple[tuple[dict[str, Any], BranchOutcome[Never, Unspecified]], ...]: ...
    def may_invalidate_descendant(
        self, target: Path
    ) -> tuple[AnswerKind, bool, tuple[str, ...]]: ...
    def __iter__(self) -> Iterator[str]: ...

def begin_step(
    spec: StepSpec,
    env: Mapping[str, Any],
    *,
    open: Iterable[str] = (),
    fs: Any = None,
    strict_attribution: bool = True,
    hash_contents: bool = True,
    scan_temps: bool = True,
    scan_unlisted: bool = False,
) -> InFlight: ...

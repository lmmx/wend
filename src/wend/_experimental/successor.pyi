"""Type stub for `wend._experimental.successor`.

Locks down the static boundary between:
- static run-level analysis (`Crossings`),
- live run handles (`Run`),
- entry vs exit path evidence (`Checked[C]` vs `Confirmed[Q]`),
- immutable run receipts (`Receipt`),
- history freshness checks (`Standing`, `Doubt`),
- whole-family collections (`Whole[Q]`, containing only `Settled[Q]`),
- outcome tagged union (`Produced`, `Retained`, `Observed`, `Unverified`).
"""

from collections.abc import Generator, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, NoReturn

from .._expr import PathExpr
from .._kinds import Checked, Confirmed
from .._runs import Constraint
from ..conditions import Step
from ..errors import WendError
from ..lineage import Ledger
from .runs import Crossing

type Change = Literal["created", "changed", "removed", "unchanged", "absent", "unknown"]

STATIC: frozenset[str]
CLOSED: frozenset[str]
SEEN: frozenset[str]

@dataclass(frozen=True)
class Crossings:
    links: tuple[Crossing, ...]
    over: tuple[Constraint, ...]
    assumptions: frozenset[str]
    @property
    def apart(self) -> bool: ...
    def __bool__(self) -> NoReturn: ...

class Runs:
    step: Step
    key: frozenset[str]
    open: frozenset[str]
    optional: frozenset[str]
    partial: frozenset[str]
    shared: frozenset[str]
    def __init__(
        self,
        step: Step,
        *,
        key: Iterable[str],
        open: Iterable[str] = (),
        optional: Iterable[str] = (),
        partial: Iterable[str] = (),
    ) -> None: ...
    def crossings(
        self,
        other: Runs | None = None,
        *over: Constraint,
        assuming: Iterable[Constraint] = (),
    ) -> Crossings: ...
    def retry(self) -> Crossings: ...
    def owns(self, name: str) -> bool: ...
    @contextmanager
    def enter(
        self,
        mapping: Any = None,
        /,
        *,
        history: History | None = None,
        resting_on: Iterable[Receipt | Whole[Any]] = (),
        fs: Any = None,
        **kw: Any,
    ) -> Generator[Run]: ...

@dataclass(frozen=True)
class _Ended[Q]:
    port: str
    bindings: Mapping[str, Any]
    evidence: Confirmed[Q]
    change: Change
    @property
    def path(self) -> Path: ...

@dataclass(frozen=True)
class Produced[Q](_Ended[Q]): ...

@dataclass(frozen=True)
class Retained[Q](_Ended[Q]): ...

@dataclass(frozen=True)
class Unverified[Q](_Ended[Q]):
    why: str

@dataclass(frozen=True)
class Observed[Q](_Ended[Q]): ...

type Settled[Q] = Produced[Q] | Retained[Q] | Observed[Q]
type Outcome[Q] = Settled[Q] | Unverified[Q]

class Run:
    runs: Runs
    fs: Any
    bindings: Mapping[str, Any]
    @property
    def state(self) -> Literal["open", "sealed", "aborted"]: ...
    @property
    def receipt(self) -> Receipt: ...
    def __getitem__[C](self, port: PathExpr[C, Any, Any]) -> Checked[C]: ...
    def at[C](
        self, port: PathExpr[C, Any, Any], mapping: Any = None, /, **open: Any
    ) -> Checked[C]: ...
    def keep(
        self, port: PathExpr[Any, Any, Any], mapping: Any = None, /, **open: Any
    ) -> None: ...
    def unlisted(self, port: PathExpr[Any, Any, Any]) -> list[Path]: ...

@dataclass(frozen=True, eq=False)
class Receipt:
    run: Run
    outcomes: tuple[Outcome[Any], ...]
    unsearched: frozenset[str]
    assumptions: frozenset[str] = ...
    @property
    def bindings(self) -> Mapping[str, Any]: ...
    def named[Q](self, port: PathExpr[Any, Any, Q]) -> tuple[Outcome[Q], ...]: ...
    def all[Q](self, port: PathExpr[Any, Any, Q]) -> tuple[Outcome[Q], ...]: ...
    def __getitem__[Q](self, port: PathExpr[Any, Any, Q]) -> Confirmed[Q]: ...
    def record(self, ledger: Ledger) -> None: ...

class UnsettledError(WendError): ...

@dataclass(frozen=True)
class Doubt:
    port: str
    by: Run
    by_port: str

@dataclass(frozen=True)
class Standing:
    receipt: Receipt
    doubts: tuple[Doubt, ...]
    assumptions: frozenset[str] = ...
    @property
    def stands(self) -> bool: ...
    def __bool__(self) -> NoReturn: ...

@dataclass(frozen=True)
class Whole[Q]:
    outcomes: tuple[Settled[Q], ...]
    receipts: tuple[Receipt, ...]
    assumptions: frozenset[str] = ...
    port: str | None = ...
    def __iter__(self) -> Iterator[Settled[Q]]: ...
    def __len__(self) -> int: ...

class History:
    def __init__(self) -> None: ...
    def since(
        self,
        receipt: Receipt,
        *,
        ports: Iterable[PathExpr[Any, Any, Any] | str] | None = None,
    ) -> Standing: ...
    def gather[Q](
        self,
        runs: Runs,
        port: PathExpr[Any, Any, Q],
        of: Iterable[Any],
    ) -> Whole[Q]: ...

__all__ = [
    "Crossings",
    "Doubt",
    "History",
    "Observed",
    "Outcome",
    "Produced",
    "Receipt",
    "Retained",
    "Run",
    "Runs",
    "Settled",
    "Standing",
    "UnsettledError",
    "Unverified",
    "Whole",
]

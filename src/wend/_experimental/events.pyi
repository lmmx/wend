# The static half of wend._experimental.events: which of three guarantees
# each value carries. Checked and Confirmed are evidence (it was true, of one
# path, for what it requires or ensures), Held is an open object (which
# object), Sealed is a copy no one can change (it remains so). None is
# assignable to another, and none is a path.

from collections.abc import Mapping
from contextlib import AbstractContextManager
from typing import Any, Generic, Literal, Self, overload

from .._expr import PathExpr
from .._kinds import C, Checked, Confirmed, IsFile, K, Q, Unspecified
from ..conditions import Step
from .confined import Confined
from .knowledge import Knowledge
from .publish import Derivation, Draft, Published, Version, VersionDraft

__all__ = [
    "Commits",
    "Held",
    "Holds",
    "Makes",
    "Run",
    "Sealed",
    "Spec",
    "Uses",
    "seal",
]

class Held(Generic[C, K]):  # noqa: UP046
    """An open regular file: its object, kind and access are durable while it
    is open; its contents, size and names are not."""

    path: str  # the name it was opened by: reopening it may reach another object
    fd: int
    access: frozenset[str]
    used: list[str]  # a digest of what each read returned
    @property
    def ident(self) -> tuple[int, int]: ...
    @property
    def is_file(self) -> bool: ...
    def read(self) -> bytes: ...
    def close(self) -> None: ...
    def __enter__(self) -> Self: ...
    def __exit__(self, *exc: object) -> None: ...

class Sealed:
    """A copy of a held file's contents that no holder can change."""

    source: tuple[int, int]
    fd: int
    def __init__(self, data: bytes, source: tuple[int, int]) -> None: ...
    def read(self) -> bytes: ...
    def close(self) -> None: ...

def seal(h: Held[Literal["read"], IsFile]) -> Sealed: ...

# C and Q contravariant, as in PathExpr, so that __get__ can ask whether File
# is among what was required: K says it was declared in either phase, and entry
# evidence certifies only one.
class Uses(Generic[C, K, Q]):  # noqa: UP046
    def __init__(self, expr: PathExpr[C, K, Q]) -> None: ...
    @overload
    def __get__(
        self, obj: None, owner: type[Any] | None = None
    ) -> PathExpr[C, K, Q]: ...
    @overload
    def __get__(
        self: Uses[Literal["file"], Any, Any],
        obj: Spec,
        owner: type[Any] | None = None,
    ) -> Checked[C, IsFile]: ...
    @overload
    def __get__(
        self, obj: Spec, owner: type[Any] | None = None
    ) -> Checked[C, Unspecified]: ...

class Holds:
    """Only an expression declaring an existing, readable File can be held."""

    def __init__(
        self, expr: PathExpr[Literal["file", "exists", "read"], IsFile]
    ) -> None: ...
    @overload
    def __get__(
        self, obj: None, owner: type[Any] | None = None
    ) -> PathExpr[Literal["file", "exists", "read"], IsFile]: ...
    @overload
    def __get__(
        self, obj: Spec, owner: type[Any] | None = None
    ) -> Held[Literal["read"], IsFile]: ...

class Makes:
    """Only an expression declaring a new file can be made."""

    def __init__(
        self,
        expr: PathExpr[Literal["absent", "create"], IsFile, Literal["file", "exists"]],
    ) -> None: ...
    @overload
    def __get__(
        self, obj: None, owner: type[Any] | None = None
    ) -> PathExpr[Literal["absent", "create"], IsFile, Literal["file", "exists"]]: ...
    @overload
    def __get__(self, obj: Spec, owner: type[Any] | None = None) -> Draft: ...

class Commits:
    """Only an expression declaring a directory, there once made, can hold
    versions."""

    immutable: bool
    def __init__(
        self,
        expr: PathExpr[Literal["dir"], Unspecified, Literal["dir", "exists"]],
        *,
        immutable: bool = False,
    ) -> None: ...
    @overload
    def __get__(
        self, obj: None, owner: type[Any] | None = None
    ) -> PathExpr[Literal["dir"], Unspecified, Literal["dir", "exists"]]: ...
    @overload
    def __get__(self, obj: Spec, owner: type[Any] | None = None) -> VersionDraft: ...

class Spec:
    def __init__(self, entered: Mapping[str, Any]) -> None: ...
    @classmethod
    def ports(cls) -> dict[str, Any]: ...
    @classmethod
    def step(cls) -> Step: ...

class Run:
    io: Confined
    knowledge: Knowledge
    epoch: int
    # By path below the root. A path does not say what was confirmed of it, so
    # the type claims nothing (Any would be accepted anywhere): `confirmation`
    # gives it typed, by port.
    confirmed: dict[str, Confirmed]
    published: dict[str, Published | Version]  # by output (or store) path
    derivations: list[Derivation]
    lease: bool
    def __init__(self, root: str, *, lease: bool = False) -> None: ...
    def known(self, event: Checked[Any, Any] | Confirmed[Any, Any]) -> bool:
        """Made by this run and not invalidated by its steps since: conditional
        on no other writer."""
    def confirmation[A](
        self, port: PathExpr[Any, Any, A], env: Mapping[str, Any]
    ) -> Confirmed[A]: ...
    def enter[S: Spec](
        self, spec: type[S], env: Mapping[str, Any]
    ) -> AbstractContextManager[S]: ...

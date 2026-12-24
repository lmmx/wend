"""What the kind of evidence should be, in three models with one use each
(docs/journal/2026-12-24-guarantees.md §3). ``File`` ensured makes an
expression `IsFile`, since nothing joins below it; evidence of its *entry* has
found no file. Lines marked E are errors in both checkers; the unmarked line
that should be one says so."""

from typing import Any, Generic, Literal, Never, TypeVar, overload


class Unspecified: ...


class IsFile(Unspecified): ...


C = TypeVar("C", contravariant=True, default=Never)
K = TypeVar("K", bound=Unspecified, covariant=True, default=Unspecified)
Q = TypeVar("Q", contravariant=True, default=Never)


class Checked(Generic[C, K]): ...  # noqa: UP046


class Dropped(Generic[C]): ...  # noqa: UP046


class Expr(Generic[C, K, Q]):  # noqa: UP046
    # Copied: the kind of the expression, whichever phase declared it (0.5.0).
    def copied(self) -> Checked[C, K]:
        raise NotImplementedError

    # Dropped: no kind, since the atom "file" says it.
    def dropped(self) -> Dropped[C]:
        raise NotImplementedError

    # Asked: IsFile exactly where "file" is among what was required.
    @overload
    def asked(self: Expr[Literal["file"], Any, Any]) -> Checked[C, IsFile]: ...
    @overload
    def asked(self) -> Checked[C, Unspecified]: ...
    def asked(self) -> Checked[Any, Any]:
        raise NotImplementedError


def a_file(c: Checked[Literal["read"], IsFile]) -> None: ...
def a_file_by_atom(c: Dropped[Literal["read", "file"]]) -> None: ...


def uses(
    required: Expr[Literal["file", "read"], IsFile],
    ensured: Expr[Literal["read"], IsFile, Literal["file"]],
) -> None:
    a_file(required.copied())
    a_file_by_atom(required.dropped())
    a_file(required.asked())
    a_file(ensured.copied())  # unsound: accepted by both
    a_file_by_atom(ensured.dropped())  # E: only ensured
    a_file(ensured.asked())  # E: only ensured

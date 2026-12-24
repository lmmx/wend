"""Path flavours: the lexical rules that differ between POSIX and Windows.

An expression has a *flavour*, ``"posix"`` unless it was built with
``flavour="windows"``. It is a property of the expression, never of the host, so
one program renders the same strings everywhere. docs/SEMANTICS.md §16 gives the
rules; this module holds the Windows ones, on strings alone. What depends on the
structure of an expression is in `_expr`, `_match_windows` and `_fs`.

Windows paths are `pathlib.PureWindowsPath` values, with two additions that wend's
guarantees need:

- an **anchor** must be closed (`closed`): a segment joined onto ``\\\\srv`` would
  become the share, part of the anchor;
- a name that a binding, a format or an operation makes must be **storable**
  (`name_problem`): Windows reads other names as something else (``a.`` as
  ``a``, ``f:x`` as a stream of ``f``, ``nul`` as a device).
"""

from __future__ import annotations

import ntpath
from pathlib import PurePosixPath, PureWindowsPath
from typing import Any, Final, Literal

from .errors import FlavourError, InvalidBindingError


type Flavour = Literal["posix", "windows"]

POSIX: Final = "posix"
WINDOWS: Final = "windows"

# The pure path class whose semantics each flavour has.
PURE: dict[str, type[PurePosixPath] | type[PureWindowsPath]] = {
    POSIX: PurePosixPath,
    WINDOWS: PureWindowsPath,
}


def check_flavour(flavour: Any) -> Flavour:
    if flavour not in (POSIX, WINDOWS):
        raise ValueError(f"flavour must be 'posix' or 'windows', not {flavour!r}")
    return flavour


def refuse_windows(e: Any, what: str) -> None:
    """Refuse a Windows expression where wend knows only POSIX rules, rather
    than answer by the wrong ones (§16.8)."""
    if getattr(e, "flavour", POSIX) == WINDOWS:
        raise FlavourError(
            f"{what} does not support Windows expressions yet, and {e.pattern!r}"
            " is one (docs/SEMANTICS.md §16.8 lists what does)"
        )


# -- names ---------------------------------------------------------------------


def text_problem(s: str) -> str | None:
    """Why no storable name contains the text ``s``, or None if one may."""
    for c in s:
        if c in "/\\":
            return f"{c!r} is a separator on Windows"
        if c == ":":
            return "':' marks a drive or a stream on Windows"
        if c in '*?"<>|' or c < " ":
            return f"{c!r} cannot be in a Windows file name"
    return None


def name_problem(s: str) -> str | None:
    """Why ``s`` is not a storable Windows name (§16.3), or None if it is."""
    if s in ("", ".", ".."):
        return "it is not a name"
    problem = text_problem(s)
    if problem is not None:
        return problem
    if s[-1] in ". ":
        return "Windows drops a name's trailing dots and spaces"
    if ntpath.isreserved(s):
        return "it is a Windows device name"
    return None


def looks_driven(name: str) -> bool:
    """Whether a relative path starting with ``name`` would read as having a
    drive, so that it is written ``.\\name``."""
    return name[1:2] == ":"


# -- anchors -------------------------------------------------------------------


def closed(p: PureWindowsPath) -> bool:
    """Whether joining a name onto ``p`` leaves its anchor as it is.

    A drive letter, a root and none are closed. A UNC or device anchor is
    closed when it names a server and a share (or a device) and has its root.
    """
    drive = p.drive
    if drive[:1] != "\\":
        return True
    return p.root != "" and all(drive[2:].split("\\"))


def open_anchor(s: str) -> str:
    return (
        f"{s!r} has an incomplete Windows anchor: a UNC path names a server and"
        r" a share (\\server\share\), and a device path has a root (\\?\C:\)"
    )


def split_anchor(anchor: str) -> tuple[str, str]:
    """(drive, root) of a closed anchor."""
    drive = anchor.removesuffix("\\")
    return drive, anchor[len(drive) :]


def join_anchor(left: str, right: str) -> str | None:
    """The anchor of ``left / right`` when ``left``'s own parts survive the
    join, or None when ``right``'s anchor replaces everything (as
    ``ntpath.join`` decides it)."""
    ld, lr = split_anchor(left)
    rd, rr = split_anchor(right)
    if rr or rd.lower() != ld.lower():
        return None
    return rd + lr


def rooted(left: str, right: str) -> str:
    """The anchor of ``left / right`` when ``right``'s replaces everything: a
    root without a drive stays on ``left``'s drive."""
    rd, rr = split_anchor(right)
    return (rd or split_anchor(left)[0]) + rr


# -- values --------------------------------------------------------------------


def names_of(p: PureWindowsPath) -> tuple[str, ...]:
    return p.parts[1:] if p.anchor else p.parts


def combine(base: str, names: list[str]) -> str:
    """``base`` (a rendered head, "" or "." if relative) with ``names`` below it."""
    if not names:
        return base or "."
    tail = "\\".join(names)
    if not base or base == ".":
        return ".\\" + tail if looks_driven(names[0]) else tail
    if base[-1] == "\\" or (len(base) == 2 and base[1] == ":"):
        return base + tail  # C:x stays relative to the drive's directory
    return base + "\\" + tail


def parse_head(name: str, s: str, absolute: bool) -> str:
    """The text of a head parameter ``name`` bound to the path ``s``."""
    p = PureWindowsPath(s)
    if not closed(p):
        raise InvalidBindingError(f"{name}={open_anchor(s)}")
    if absolute and not p.is_absolute():
        raise InvalidBindingError(
            f"{name}={s!r} must be an absolute path: on Windows, a drive and a"
            " root, or a UNC share"
        )
    return str(p)


def parse_subpath(name: str, s: str) -> list[str]:
    """The segments of a SubPath parameter ``name`` bound to the path ``s``."""
    p = PureWindowsPath(s)
    if p.anchor:
        raise InvalidBindingError(
            f"{name}={s!r} must be a relative path, without a drive or root"
        )
    for part in p.parts:
        if part == "..":
            raise InvalidBindingError(f"{name}={s!r} must not contain '..'")
        problem = name_problem(part)
        if problem is not None:
            raise InvalidBindingError(f"{name}={s!r}: segment {part!r}: {problem}")
    return list(p.parts)


def check_name(s: str) -> str:
    """``s``, the text of a segment that a binding contributes to."""
    problem = name_problem(s)
    if problem is not None:
        raise InvalidBindingError(
            f"Segment renders to {s!r}, which is not a valid Windows name: {problem}"
        )
    return s

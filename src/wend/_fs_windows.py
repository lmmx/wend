"""Discovery for Windows expressions (docs/SEMANTICS.md §16.10).

`_fs` walks a tree for both flavours. This is what it does differently on
Windows: how names are joined and compared, and how a path that the walk found
under one spelling is checked under the one its bindings render.
"""

from __future__ import annotations

import os
import stat
from collections import Counter
from collections.abc import Iterator
from pathlib import PureWindowsPath
from typing import Any

from ._expr import PathExpr
from ._flavour import POSIX, WINDOWS, combine
from ._match_windows import loose
from .errors import FlavourError
from .fs import EntryKind, FileSystem, LocalFS


class _Entry:
    """An `os.DirEntry` that calls a directory junction a link.

    Python calls it a directory that is not a link, so a walk that follows no
    links would follow it, and a junction can point above itself.
    """

    __slots__ = ("_entry", "name")

    def __init__(self, entry: os.DirEntry[str]) -> None:
        self._entry = entry
        self.name = entry.name

    def is_symlink(self) -> bool:
        return self._entry.is_symlink() or self._entry.is_junction()

    def is_dir(self, *, follow_symlinks: bool = True) -> bool:
        if not follow_symlinks and self._entry.is_junction():
            return False
        return self._entry.is_dir(follow_symlinks=follow_symlinks)

    def is_file(self, *, follow_symlinks: bool = True) -> bool:
        return self._entry.is_file(follow_symlinks=follow_symlinks)


class WindowsLocalFS(LocalFS):
    """The local disk of a Windows host."""

    __slots__ = ()
    flavour = WINDOWS

    def scandir(self, path: str) -> list[Any]:
        return [_Entry(e) for e in super().scandir(path)]

    def kind(self, path: str, *, follow_symlinks: bool = True) -> EntryKind | None:
        if not follow_symlinks:
            try:
                st = os.lstat(path)
            except OSError, ValueError:
                return None
            tag = getattr(st, "st_reparse_tag", 0)
            if tag == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None):
                return "link"
        return super().kind(path, follow_symlinks=follow_symlinks)


def filesystem_for(e: PathExpr, fs: FileSystem) -> FileSystem:
    """The filesystem to walk for ``e``: ``fs``, whose names must follow the
    rules of ``e``'s flavour."""
    flavour = getattr(fs, "flavour", POSIX)
    if e.flavour == flavour:
        return fs
    if e.flavour == POSIX:
        raise FlavourError(
            f"{fs!r} holds Windows paths, and {e.pattern!r} is a POSIX expression:"
            " build it with flavour='windows'"
        )
    if type(fs) is LocalFS:
        if os.name == "nt":
            return WindowsLocalFS()
        raise FlavourError(
            f"{e.pattern!r} is a Windows expression, and this host's disk holds POSIX"
            " paths. Give glob an fs= that declares flavour = 'windows'"
        )
    raise FlavourError(
        f"{e.pattern!r} is a Windows expression, and {fs!r} does not declare"
        " flavour = 'windows'"
    )


def child(d: str, name: str) -> str:
    return combine(d, [name])


def dirname(path: str) -> str:
    parent = str(PureWindowsPath(path).parent)
    return "" if parent in (".", path) else parent


def _steps(path: str) -> Iterator[tuple[str, str]]:
    """(directory, name) of each name of ``path``, the last first."""
    p = PureWindowsPath(path)
    while p.name:
        yield str(p.parent), p.name
        p = p.parent


class Finder:
    """Checks what a walk of ``fs`` found against what its bindings render."""

    __slots__ = ("_fs", "_listed")

    def __init__(self, fs: FileSystem) -> None:
        self._fs = fs
        # directory -> how many of its names are loosely equal to each
        self._listed: dict[str, Counter[str]] = {}

    def _alike(self, d: str) -> Counter[str]:
        found = self._listed.get(d)
        if found is None:
            entries = self._fs.scandir(d)
            found = self._listed[d] = Counter(loose(e.name) for e in entries)
        return found

    def same(self, rendered: str, walked: str) -> bool:
        """Whether the filesystem finds, as ``rendered``, what the walk found as
        ``walked``, a path that differs from it at most in case.

        A name spelled another way must be found when it is looked up. It must
        also be like one listed name only: the lookup does not say which it found.
        """
        if rendered == walked:
            return True
        asked, seen = [*_steps(rendered)], [*_steps(walked)]
        if len(asked) != len(seen):
            return False
        for (_, name), (d, listed) in zip(asked, seen, strict=True):
            if name == listed:
                continue
            key = loose(name)
            if key != loose(listed) or self._alike(d)[key] != 1:
                return False
            if self._fs.kind(child(d, name), follow_symlinks=False) is None:
                return False
        return True

"""Discovery with Windows expressions (docs/SEMANTICS.md §16.10), on any host.

`FakeDisk` is a Windows volume in memory: each directory looks names up in any case
or, as `fsutil file setCaseSensitiveInfo` makes it, by their exact case. `glob` is
checked against it by brute force. tests/windows_host_test.py uses a real disk.
"""

from __future__ import annotations

import itertools
import os
from dataclasses import dataclass, field
from pathlib import PureWindowsPath

import pytest
from contract_test import WINDOWS, Invalid, OpError, evaluate
from hypothesis import event, given, settings
from hypothesis import strategies as st
from windows_match_test import E, canon, canon_env

from wend import AmbiguousMatchError, FlavourError, P, Param, SubPath, T, glob
from wend._fs_windows import WindowsLocalFS, _Entry
from wend.fs import FsspecFS, LocalFS


@dataclass(eq=False)
class Node:
    kind: str  # "dir", "file" or "link"
    names: dict[str, Node] = field(default_factory=dict)
    sensitive: bool = False
    target: str = ""  # of a link

    def lookup(self, name: str) -> Node | None:
        if name in self.names or self.sensitive:
            return self.names.get(name)
        # NTFS compares by a table of upper-case characters.
        up = [*map(str.upper, name)]
        return next(
            (n for k, n in self.names.items() if [*map(str.upper, k)] == up), None
        )


@dataclass
class FakeEntry:
    name: str
    node: Node
    disk: FakeDisk

    def is_symlink(self):
        return self.node.kind == "link"

    def is_dir(self, *, follow_symlinks=True):
        return self._kind(follow_symlinks) == "dir"

    def is_file(self, *, follow_symlinks=True):
        return self._kind(follow_symlinks) == "file"

    def _kind(self, follow):
        if self.node.kind == "link" and follow:
            return self.disk.kind(self.node.target)
        return self.node.kind


class FakeDisk:
    flavour = "windows"

    def __init__(self, root: Node):
        self.root = root

    def find(self, path: str, follow: bool = True, depth: int = 0) -> Node | None:
        node = self.root
        parts = PureWindowsPath(path).parts
        if depth > 8:
            return None
        for i, name in enumerate(parts):
            if name == "C:\\":
                continue
            found = node.lookup(name) if node.kind == "dir" else None
            if found is None:
                return None
            if found.kind == "link" and (follow or i < len(parts) - 1):
                found = self.find(found.target, True, depth + 1)
                if found is None:
                    return None
            node = found
        return node

    def scandir(self, path):
        node = self.find(path)
        if node is None or node.kind != "dir":
            return []
        return [FakeEntry(k, n, self) for k, n in sorted(node.names.items())]

    def kind(self, path, *, follow_symlinks=True):
        node = self.find(path, follow_symlinks)
        return node and node.kind

    def dir_key(self, path):
        node = self.find(path)
        if node is None:
            raise FileNotFoundError(path)
        return id(node)

    def walk(self, top):
        raise NotImplementedError

    def subtree(self, path):
        return self


def disk(tree, sensitive=()) -> FakeDisk:
    """A volume from nested dicts, with None for a file and a str for a link."""

    def node(t, at):
        if t is None:
            return Node("file")
        if isinstance(t, str):
            return Node("link", target=t)
        return Node(
            "dir", {k: node(v, f"{at}{k}/") for k, v in t.items()}, at in sensitive
        )

    return FakeDisk(node(tree, "/"))


x, y = Param("x", type=str), Param("y", type=str)
n = Param("n", type=int)
r, s = Param("r"), SubPath("s")


def found(e, fs, **kw):
    return [(m.path, m.bindings) for m in e.glob(fs=fs, **kw)]


# -- names in another case --------------------------------------------------------------


def test_the_directory_decides_whether_another_case_is_the_file():
    tree = {"d": {"CHUNK_1.CSV": None, "chunk_2.csv": None, "Chunk_x.csv": None}}
    e = E(t"C:/D/chunk_{n}.csv")
    assert found(e, disk(tree)) == [
        ("C:\\D\\chunk_1.csv", {"n": 1}),
        ("C:\\D\\chunk_2.csv", {"n": 2}),
    ]
    assert found(e, disk(tree, {"/d/"})) == [("C:\\D\\chunk_2.csv", {"n": 2})]
    assert found(e, disk(tree, {"/"})) == []  # no "D" there


def test_names_equal_but_for_case_are_two_files():
    """§16.10: each is found only by bindings that spell it exactly."""
    tree = {"d": {"a.csv": None, "A.csv": None, "B.csv": None}}
    for sensitive in ((), {"/d/"}):
        fs = disk(tree, sensitive)
        assert found(E(t"d/{x}.csv"), fs) == [
            ("d\\A.csv", {"x": "A"}),
            ("d\\B.csv", {"x": "B"}),
            ("d\\a.csv", {"x": "a"}),
        ]
        c = Param("c", choices={"a", "b"})
        want = [("d\\a.csv", {"c": "a"})]
        if not sensitive:
            want.append(("d\\b.csv", {"c": "b"}))
        assert sorted(found(E(t"d/{c}.csv"), fs)) == want
        assert found(E(t"d/{x}.CSV"), fs) == (
            [] if sensitive else [("d\\B.CSV", {"x": "B"})]
        )


def test_choices_that_differ_in_case():
    """They are one file, read two ways, unless the directory tells them apart."""
    c = Param("c", choices={"a", "A"})
    e = E(t"d/{c}")
    with pytest.raises(AmbiguousMatchError):
        found(e, disk({"d": {"a": None}}))
    assert found(e, disk({"d": {"a": None}}, {"/d/"})) == [("d\\a", {"c": "a"})]


def test_a_name_the_volume_lists_but_no_binding_renders():
    """Names made through ``\\\\?\\`` are not storable (§16.3), and are passed over."""
    fs = disk({"d": {"a.": None, "nul": None, "ok": None}})
    assert found(E(t"d/{x}"), fs) == [("d\\ok", {"x": "ok"})]
    assert found(P("d", flavour="windows") / s, fs, kind="file") == [
        ("d\\ok", {"s": "ok"})
    ]


# -- roots -------------------------------------------------------------------------------


def test_a_bound_root_keeps_its_spelling():
    fs = disk({"Data": {"x": {"1.t": None}}})
    e = E(t"{r}/{x}/{n}.T")
    assert found(e, fs, r="c:/data") == []  # the fake knows only "C:\"
    assert found(e, fs, r="C:/data") == [
        ("C:\\data\\x\\1.T", {"r": "C:/data", "x": "x", "n": 1})
    ]


# -- links and junctions ------------------------------------------------------------------


def test_a_junction_cycle_ends_the_walk():
    fs = disk({"d": {"up": "C:/d", "f": None}})
    e = P("d", flavour="windows") / s
    names = [".", "f", "up"]
    assert [b["s"] for _, b in found(e, fs)] == names
    assert [b["s"] for _, b in found(e, fs, recurse_symlinks=True)] == names
    assert found(E(t"d/{x}/f"), fs) == []
    assert found(E(t"d/{x}/F"), fs, follow_symlinks=True) == [("d\\up\\F", {"x": "up"})]


def test_readings_through_a_link_are_those_the_disk_finds():
    """Below a followed link paths are counted by matching, which knows no disk."""
    c = Param("c", choices={"a", "A"})
    e = P("d", flavour="windows") / s / T(t"{c}", flavour="windows")
    tree = {"d": {"l": "C:/e"}, "e": {"a": None}}
    got = found(e, disk(tree, {"/e/"}), recurse_symlinks=True)
    assert got == [("d\\l\\a", {"s": "l", "c": "a"})]
    with pytest.raises(AmbiguousMatchError):
        found(e, disk(tree), recurse_symlinks=True)


class JunctionEntry:
    """What `os.DirEntry` says of a directory junction."""

    name = "j"

    def is_symlink(self):
        return False

    def is_junction(self):
        return True

    def is_dir(self, *, follow_symlinks=True):
        return True

    def is_file(self, *, follow_symlinks=True):
        return False


def test_a_junction_is_a_link_to_glob():
    entry = _Entry(JunctionEntry())
    assert entry.is_symlink()
    assert entry.is_dir() and not entry.is_dir(follow_symlinks=False)


# -- which filesystem -----------------------------------------------------------------------


def test_the_flavours_of_expression_and_filesystem_must_agree():
    fs = disk({"d": {"a": None}})
    with pytest.raises(FlavourError):
        T(t"d/{x}").glob(fs=fs)
    with pytest.raises(FlavourError):
        glob(E(t"d/{x}"), fs=object())

    class Memory:
        protocol = "memory"

    with pytest.raises(FlavourError):
        E(t"d/{x}").glob(fs=FsspecFS(Memory()))


@pytest.mark.skipif(os.name == "nt", reason="the disk here holds Windows paths")
def test_a_posix_disk_is_refused_by_the_call():
    for fs in (None, LocalFS()):
        with pytest.raises(FlavourError):
            E(t"d/{x}").glob(fs=fs)


def test_the_windows_disk_reads_a_tree_as_the_local_one(tmp_path):
    """The parts of `WindowsLocalFS` that do not need Windows."""
    (tmp_path / "f").touch()
    (tmp_path / "l").symlink_to("f")
    here, there = LocalFS(), WindowsLocalFS()
    for name in ("", "f", "l", "none"):
        path = os.path.join(tmp_path, name)
        for follow in (True, False):
            assert here.kind(path, follow_symlinks=follow) == there.kind(
                path, follow_symlinks=follow
            )


# -- brute force ------------------------------------------------------------------------------

NAMES = ["a", "A", "ab", "aB", "a_b", "FF", "ff", "b", "Σ", "ς"]


def trees(depth):
    leaf = st.none()
    if depth == 0:
        return leaf
    return st.dictionaries(
        st.sampled_from(NAMES), st.one_of(leaf, trees(depth - 1)), max_size=4
    )


def some_dirs(tree, at="/"):
    yield at
    for k, v in tree.items():
        if v is not None:
            yield from some_dirs(v, f"{at}{k}/")


DOMAINS = {
    "x": NAMES,
    "y": ["a", "A", "b", "B", "Σ"],
    "n": [10, 11, 255],
    "c": ["a", "AB"],
    "s": [
        ".",
        *NAMES,
        *("\\".join(p) for p in itertools.product(NAMES, repeat=2)),
    ],
}
c = Param("c", choices={"a", "AB"})
FAMILIES = [
    t"C:/{x}",
    t"C:/{x}/{y}",
    t"C:/a{x}",
    t"C:/{x}_{y}",
    t"C:/{x}{y}",
    t"C:/{n:x}",
    t"C:/{c}/{x}",
    t"C:/A/{x}",
    t"C:/{x}/B",
    t"C:/{s}",
    t"C:/{s}/{x}",
    t"C:/{s}/{c}",
    t"C:/{x}/{s}",
]


def renderings(t):
    names = sorted(E(t).params)
    out = []
    for values in itertools.product(*(DOMAINS[k] for k in names)):
        env = dict(zip(names, values, strict=True))
        try:
            out.append((env, evaluate(("tpl", t), env, True, WINDOWS)))
        except Invalid, OpError:
            pass
    return out


RENDERINGS = [renderings(t) for t in FAMILIES]


def where_found(fs: FakeDisk, path: PureWindowsPath):
    """The listed path that ``path`` finds, by §16.10, or None."""
    node, listed = fs.root, []
    for name in path.parts[1:]:
        if node.kind != "dir":
            return None
        if name not in node.names:
            alike = [k for k in node.names if canon(k) == canon(name)]
            if node.lookup(name) is None or len(alike) != 1:
                return None
            name = alike[0]
        listed.append(name)
        node = node.names[name]
    return tuple(listed)


@settings(max_examples=400, deadline=None)
@given(trees(3).filter(lambda t: t is not None), st.data())
def test_glob_against_brute_force(tree, data):
    """Every binding whose rendering the disk finds is found, up to case, and is
    rendered as an existing path; two for one file are reported."""
    dirs = [*some_dirs(tree)]
    fs = disk(tree, {d for d in dirs if data.draw(st.booleans(), label=d)})
    i = data.draw(st.integers(0, len(FAMILIES) - 1))
    e = E(FAMILIES[i])
    want: dict[tuple, set] = {}
    for env, path in RENDERINGS[i]:
        at = where_found(fs, path)
        if at is not None:
            want.setdefault(at, set()).add(canon_env(env))
    errors: list[AmbiguousMatchError] = []
    got = list(e.glob(fs=fs, ambiguous=errors.append))
    event(f"{min(len(got), 3)} found, {min(len(errors), 1)} ambiguous")
    assert [m.path for m in got] == sorted({m.path for m in got})
    seen = {}
    for m in got:
        assert m.path == e.render(m)
        seen[where_found(fs, PureWindowsPath(m.path))] = {canon_env(m)}
    for err in errors:
        at = PureWindowsPath(err.path).parts[1:]
        seen[at] = {canon_env(b) for b in err.candidates}
        assert len(seen[at]) == len(err.candidates) > 1
        for b in err.candidates:
            assert where_found(fs, PureWindowsPath(e.render(b))) == at
    assert None not in seen
    for at, envs in want.items():
        assert envs <= seen.get(at, set()), (e, at, envs, seen.get(at))

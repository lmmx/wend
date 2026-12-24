"""What docs/SEMANTICS.md §16 says of Windows itself, checked on Windows.

The other windows_*_test.py files are lexical and run on every host. This one needs
the disk and `GetFullPathNameW`, which reads a path as opening it would.
"""

from __future__ import annotations

import ntpath
import os
import subprocess
import sys
from pathlib import Path, PureWindowsPath, WindowsPath

import pytest
from contract_test import _storable
from hypothesis import given
from hypothesis import strategies as st
from windows_contract_test import SETTINGS, _names

from wend import AmbiguousMatchError, FlavourError, P, Param, SubPath, T


pytestmark = pytest.mark.skipif(os.name != "nt", reason="needs a Windows host")

x = Param("x", type=str)
n = Param("n", type=int)
root = Param("root")


def E(t):
    return T(t, flavour="windows")


# -- names (§16.3) ------------------------------------------------------------------------


@SETTINGS
@given(st.lists(st.text(max_size=6).filter(_storable), min_size=1, max_size=3))
def test_windows_reads_storable_names_as_they_are(names):
    path = "\\".join([r"C:\base", *names])
    assert ntpath.abspath(path) == path


@pytest.mark.parametrize(
    ("name", "reads"),
    [
        ("..\\up", r"C:\base\up"),
        ("a.", r"C:\base\d\a"),
        ("a ", r"C:\base\d\a"),
        ("a. .", r"C:\base\d\a"),
        (".. ", r"C:\base\d"),
        ("...", r"C:\base\d"),
        ("NUL", r"\\.\NUL"),
    ],
)
def test_windows_reads_other_names_as_something_else(name, reads):
    """The hazards of §16.3, as the host reads them. Device names with an
    extension are devices on some versions only, so none is asserted here."""
    assert not _storable(name)
    assert ntpath.abspath("C:\\base\\d\\" + name).rstrip("\\") == reads


def test_storable_names_are_created_and_listed_as_they_are(tmp_path):
    """In a directory each, since names may be equal but for case."""
    names = [m for m in _names() if _storable(m) and "\ud800" not in m]
    assert len(names) > 1000
    for i, name in enumerate(names):
        d = tmp_path / str(i)
        d.mkdir()
        out = E(t"{root}/{x}").resolve(root=d, x=name)
        assert type(out) is WindowsPath
        out.touch()
        assert os.listdir(d) == [name]


def test_a_colon_names_a_stream(tmp_path):
    with open(f"{tmp_path}\\f:s", "w") as f:
        f.write("hidden")
    assert os.listdir(tmp_path) == ["f"]
    assert os.path.getsize(tmp_path / "f") == 0
    # With one letter before the colon, joining reads a drive instead.
    assert os.path.join(tmp_path, "f:s") == "f:s"


# -- the host (§16.7) ------------------------------------------------------------------------


def test_a_posix_expression_is_read_by_the_host():
    """The converse that §16.7 says is not checked."""
    out = (P("base") / x).resolve(x="..\\up")
    assert out == Path("base/../up")


# -- discovery (§16.10) ------------------------------------------------------------------------


@pytest.fixture
def tree(tmp_path):
    for name in ("Raw/CHUNK_0001.CSV", "Raw/chunk_0002.csv", "Raw/x.txt", "raw2/a/b"):
        f = tmp_path / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.touch()
    return tmp_path


def test_glob_finds_names_in_any_case(tree):
    e = E(t"{root}/raw/chunk_{n:04d}.csv")
    got = list(e.glob(root=tree))
    assert [m["n"] for m in got] == [1, 2]
    for m in got:
        assert m.path == e.render(m)
        assert os.path.isfile(m.path)
        assert e.match(m.path) is not None


def test_glob_agrees_with_pathlib(tree, monkeypatch):
    e = P(root, flavour="windows") / SubPath("s")
    got = {PureWindowsPath(m.path) for m in e.glob(root=tree)}
    assert got == {tree, *tree.rglob("*")}
    drive_relative = E(t"{root}/{x}")
    monkeypatch.chdir(tree)
    drive = tree.drive
    assert [m.path for m in drive_relative.glob(root=drive)] == [
        f"{drive}Raw",
        f"{drive}raw2",
    ]


def test_a_junction_is_not_followed_unless_asked(tree):
    import _winapi

    _winapi.CreateJunction(str(tree), str(tree / "raw2" / "loop"))
    e = P(root, flavour="windows") / SubPath("s")
    got = [m["s"] for m in e.glob(root=tree)]
    assert "raw2\\loop" in got
    assert not any(s.startswith("raw2\\loop\\") for s in got)
    assert [m["s"] for m in e.glob(root=tree, recurse_symlinks=True)] == got
    through = E(t"{root}/raw2/{x}/raw2/a/b")
    assert list(through.glob(root=tree)) == []
    assert [m["x"] for m in through.glob(root=tree, follow_symlinks=True)] == ["loop"]


def test_a_case_sensitive_directory(tree):
    d = tree / "cs"
    d.mkdir()
    done = subprocess.run(
        ["fsutil", "file", "setCaseSensitiveInfo", str(d), "enable"],
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode:
        pytest.skip(f"fsutil: {done.stdout.strip()}{done.stderr.strip()}")
    for name in ("a.t", "A.t", "B.T"):
        (d / name).touch()
    c = Param("c", choices={"a", "A", "b"})
    got = [(m["c"], m.path) for m in E(t"{root}/cs/{c}.t").glob(root=tree)]
    assert got == [("A", f"{d}\\A.t"), ("a", f"{d}\\a.t")]
    assert [m["x"] for m in E(t"{root}/cs/{x}.t").glob(root=tree)] == ["A", "a"]


def test_one_file_read_two_ways_is_ambiguous(tree):
    c = Param("c", choices={"x", "X"})
    with pytest.raises(AmbiguousMatchError):
        list(E(t"{root}/Raw/{c}.txt").glob(root=tree))


def test_a_posix_filesystem_is_still_refused(tree):
    class Store:
        def __repr__(self):
            return "Store()"

    with pytest.raises(FlavourError, match="Store"):
        E(t"{root}/{x}").glob(root=tree, fs=Store())


def test_the_version_is_recorded(record_property):
    """Device names depend on the version, so the report says which this was."""
    v = sys.getwindowsversion()
    record_property("windows", f"{v.major}.{v.minor}.{v.build}")
    os_reads = {name: ntpath.abspath(name) for name in ("NUL.txt", "COM1.x", "CON")}
    print(v, os_reads)

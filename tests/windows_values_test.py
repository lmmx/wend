"""What a value of a Windows expression stands for, and reads back as
(docs/SEMANTICS.md §3.3, §7 and §16.9).

A field formats a value alike under both flavours. The POSIX routes are held to an
oracle in tests/alike_test.py, so the Windows ones are held to them, but for names
that Windows does not store. What must read back is taken from that oracle.
"""

from __future__ import annotations

import enum
import warnings
from pathlib import Path, PurePath, PureWindowsPath
from string.templatelib import Interpolation, Template

import pytest
from alike_test import (
    DECLARATIONS,
    FIELDS,
    VALUES,
    Verdict,
    Word,
    identical,
    limited,
)
from contract_test import _storable
from types_read_back_test import Colour, Mode, Named, One, Split, Unhashable
from windows_glob_test import FakeDisk, Node

from wend import (
    AmbiguousMatchError,
    AnyPath,
    InvalidBindingError,
    Kind,
    P,
    Param,
    SubPath,
    T,
    WendWarning,
    compile_many,
    relate_runs,
)
from wend.errors import FlavourError


def said(fn):
    """(what ``fn`` returns, or the error's class; the texts of the warnings)."""
    with warnings.catch_warnings(record=True) as log:
        warnings.simplefilter("always")
        try:
            out = fn()
        except InvalidBindingError as e:
            out = type(e)
    assert all((w.category, w.filename) == (WendWarning, __file__) for w in log)
    return out, [str(w.message) for w in log]


def routes(e, env):
    yield lambda: e.render(env)
    yield lambda: e.bind(env).render()
    yield lambda: e.compile().render(env)
    yield lambda: compile_many([e]).render(env)[0]


@pytest.mark.parametrize("listed, kind", DECLARATIONS, ids=repr)
def test_a_field_renders_and_warns_as_a_posix_one_and_reads_back(listed, kind):
    stored = 0
    c = Param("c", type=kind, choices=listed)
    for conversion, spec in FIELDS:
        t = Template(Interpolation(c, "c", conversion, spec))
        posix, e = P("x") / T(t), P("x", flavour="windows") / T(t, flavour="windows")
        for v in VALUES:
            path, messages = said(lambda v=v: posix.render(c=v))
            if path is not InvalidBindingError:
                name = path.removeprefix("x/")
                stored += _storable(name)
                path = "x\\" + name if _storable(name) else InvalidBindingError
            for run in routes(e, {"c": v}):
                got, heard = said(run)
                assert got == path, (conversion, spec, v)
                if path is not InvalidBindingError:
                    assert heard == messages, (conversion, spec, v)
            want = Verdict(v, listed, kind, conversion, spec)
            if path is InvalidBindingError or messages or not want.covered:
                continue
            found, _ = said(lambda p=path: e.match_all(p))
            assert any(identical(r["c"], want.meaning) for r in found) or limited(
                want.meaning, c, conversion, spec
            ), (conversion, spec, v, found)
    assert stored


def test_a_text_that_windows_does_not_store_is_refused_on_every_route():
    e = P("x", flavour="windows") / T(t"{Param('c'):>4}", flavour="windows")
    for run in routes(e, {"c": "a:"}):
        assert said(run) == (InvalidBindingError, [])
    for run in routes(e, {"c": "a."}):
        assert said(run) == (InvalidBindingError, [])


@pytest.mark.parametrize("make", [AnyPath, SubPath], ids=["head", "subpath"])
def test_a_path_that_equals_a_choice_in_another_case_warns(make):
    # Windows paths are equal in any case, and render as they are spelled.
    p = make("p", choices=[PureWindowsPath("Data/raw")])
    e = P(p, flavour="windows") if make is AnyPath else P("x", flavour="windows") / p
    x = "" if make is AnyPath else "x\\"
    for run in routes(e, {"p": PureWindowsPath("data/RAW")}):
        got, messages = said(run)
        assert got == x + "data\\RAW" and len(messages) == 1
    assert said(lambda: e.render(p=PureWindowsPath("Data/raw"))) == (
        x + "Data\\raw",
        [],
    )
    # and either spelling is read as the choice
    [r], messages = said(lambda: e.match_all(x + "DATA/raw"))
    assert str(r["p"]) == "Data\\raw" and not messages


def test_a_str_subclass_is_compared_as_the_windows_path_it_holds():
    # Word("C:/a/b") stands for "C:/a/b", and both render C:\\a\\b.
    e = P(Param("p", type=str), flavour="windows") / SubPath("s", choices=["a/b"])
    env = {"p": Word("C:/a/b"), "s": Word("a/b")}
    for run in routes(e, env):
        assert said(run) == ("C:\\a\\b\\a\\b", [])


def test_a_search_does_not_warn_of_what_it_tries():
    # w reads True, which stands for the choice 1, before {n:0{w}d} refuses it.
    w, n = Param("w", choices=[1]), Param("n", choices=[5])
    e = P("x", flavour="windows") / T(t"{w!r}-{n:0{w}d}", flavour="windows")
    assert said(lambda: e.match_all("x/True-05")) == ([], [])
    assert said(lambda: e.match_all("x/1-5")) == ([{"w": 1, "n": 5}], [])


def test_match_and_glob_warn_once_of_a_reading_they_return():
    e = P("C:/d", flavour="windows") / T(
        t"{Param('c', choices=[1])!r}.x", flavour="windows"
    )
    names = ("1.0.X", "1.x", "2.x")
    fs = FakeDisk(Node("dir", {"d": Node("dir", {n: Node("file") for n in names})}))
    for run, want in (
        (lambda: [e.match("c:/D/1.0.X")["c"]], [1.0]),
        (lambda: [m["c"] for m in e.glob(fs=fs)], [1.0, 1]),
    ):
        got, messages = said(run)
        assert got == want and [type(v) for v in got] == [type(v) for v in want]
        assert len(messages) == 1 and "In reading" in messages[0]


# -- types that are read by their members, or as paths --------------------------------


@pytest.mark.parametrize("cls", [Split, One, Colour, Mode, Named, Unhashable])
@pytest.mark.parametrize("respell", [str, str.upper, str.lower])
def test_every_member_of_an_enum_type_reads_back_in_any_case(cls, respell):
    c = Param("c", type=cls)
    for t in (t"{c}.x", t"{c!s:_>16}", t"{c}-{c}"):
        e = T(t, flavour="windows")
        for m in cls:
            [r] = e.match_all(respell(e.render(c=m)))
            assert r["c"] is m


def test_an_enum_beside_another_type_keeps_the_readings_there_were():
    x = P("x", flavour="windows")
    assert type((x / Param("c", type=int | One)).match("X/1")["c"]) is int
    assert (x / Param("c", type=str | One)).match("X/1") == {"c": "1"}


@pytest.mark.parametrize("cls", [Path, PurePath, PureWindowsPath])
def test_a_path_type_reads_back_at_a_head_and_in_a_subpath(cls):
    e = P(Param("p", type=cls), flavour="windows") / "x"
    [r] = e.match_all("C:/Data/raw/X")
    assert r == {"p": cls("C:\\Data\\raw")} and isinstance(r["p"], cls)
    assert e.match("x") == {"p": cls(".")}
    e = P(Param("p", Kind.ABSOLUTE, type=cls), flavour="windows") / "x"
    assert e.match("c:/a/x") == {"p": cls("c:\\a")} and e.match("a/x") is None
    e = P("r", flavour="windows") / Param("p", Kind.SUBPATH, type=cls) / "x"
    [r] = e.match_all("R/a/B/x")
    assert r == {"p": cls("a\\B")} and isinstance(r["p"], cls)


def test_an_int_under_c_is_another_int_in_another_case():
    e = T(t"x{Param('n', type=int):c}", flavour="windows")
    assert [r["n"] for r in e.match_all("XA")] == [65, 97]
    with pytest.raises(AmbiguousMatchError):
        e.match("xa")


def test_choices_that_differ_in_case_say_why_a_path_is_ambiguous():
    e = T(t"{Param('c', choices=['a', 'A'])}.x", flavour="windows")
    with pytest.raises(AmbiguousMatchError, match="render alike here"):
        e.match("a.x")


def test_a_str_subclass_renders_as_the_text_it_holds():
    class SM(str, enum.Enum):  # noqa: UP042 (StrEnum prints as its text)
        A = "C:\\a"

    e = P(Param("p"), flavour="windows")
    for run in routes(e, {"p": SM.A}):
        assert type(run()) is str and run() == "C:\\a"


def test_two_runs_of_windows_paths_are_not_compared():
    e = P("a", flavour="windows") / Param("n")
    with pytest.raises(FlavourError):
        relate_runs(e, e)

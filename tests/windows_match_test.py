"""Matching Windows paths (docs/SEMANTICS.md §16.9), on any host.

The relation is checked against brute force: every binding from a small domain is
rendered by the reference evaluator of tests/contract_test.py, and `match_all` must
find those that render the path up to case, and nothing else.
"""

from __future__ import annotations

import itertools
import sys
from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from pathlib import PureWindowsPath

import pytest
from contract_test import WINDOWS, Invalid, OpError, evaluate, ref_outcome
from hypothesis import event, given
from hypothesis import strategies as st
from windows_contract_test import SETTINGS, build, win_terms

from wend import (
    Absolute,
    AmbiguousMatchError,
    AnyPath,
    Match,
    NotInvertibleError,
    P,
    Param,
    PathOperationError,
    Segment,
    SubPath,
    T,
)
from wend._match_windows import loose


def E(t):
    return T(t, flavour="windows")


def canon(v):
    """A value up to case, as `match_all` reads it."""
    if isinstance(v, str):
        return "str", loose(v)
    return type(v).__name__, v


def canon_env(env):
    return frozenset((k, canon(v)) for k, v in env.items())


# -- brute force ---------------------------------------------------------------------

TEXTS = ["a", "A", "b", "ab", "aB", "a.b", "ba", "σ", "ς"]
INTS = [0, 1, 10, 171, 255, -11]
HEADS = ["", "a", "a/B", "C:", "C:/", "c:/a", "C:a", "/a", "//s/h/a", "//S/h", "./a:b"]
SUBS = [".", "a", "a/b", "A\\b", "ab", "a/a/b"]

x, y = Param("x", type=str), Param("y", type=str)
n = Param("n", type=int)
r, s, u = Param("r"), SubPath("s"), SubPath("u")
DOMAINS = {
    "x": TEXTS,
    "y": ["a", "B", "b.a", "σ"],
    "n": INTS,
    "b": [True, False],
    "c": ["a", "Ab", "ab"],
    "r": HEADS,
    "q": HEADS,
    "s": SUBS,
    "u": ["a", ".", "b/a"],
}
b = Param("b", type=bool)
c = Param("c", choices={"a", "Ab", "ab"})
q = Absolute("q")
FAMILIES = [
    t"d/{x}",
    t"d/{x}_{y}",
    t"d/A{x}{y}",
    t"d/{x}/{x}.TXT",
    t"d/{x}-{y}/{x}",
    t"d/{n:x}",
    t"d/{n:X}.{n:x}",
    t"d/f{n:#x}{x}",
    t"d/{n:03d}{x}",
    t"d/{b}{x}",
    t"d/{b!r}",
    t"d/{c}",
    t"d/{c}{x}",
    t"d/{x!s}",
    t"{r}",
    t"{r}/{x}",
    t"{r}/{s}/B",
    t"{q}/{x}",
    t"C:/{s}/{x}",
    t"C:{s}",
    t"/{s}/{u}",
    t"//S/h/{x}Σ",
    t"d/{s}/{x}/{u}",
    t"d/İ{x}",
    t"d/{x}ß",
]


def spellings(p: PureWindowsPath):
    """``p`` in other cases that pathlib holds to be the same path."""
    text = str(p)
    for t in (text, text.upper(), text.lower(), text.swapcase(), text.title()):
        if PureWindowsPath(t) == p:
            yield t


@pytest.mark.parametrize("t", FAMILIES, ids=lambda t: E(t).pattern)
def test_match_all_against_brute_force(t):
    e = E(t)
    names = sorted(e.params)
    by_path: dict[PureWindowsPath, set] = {}
    for values in itertools.product(*(DOMAINS[k] for k in names)):
        env = dict(zip(names, values, strict=True))
        try:
            out = evaluate(("tpl", t), env, True, WINDOWS)
        except Invalid, OpError:
            continue
        # A path value is read as the path it is.
        read = {
            k: str(PureWindowsPath(v)) if k in ("r", "q", "s", "u") else v
            for k, v in env.items()
        }
        by_path.setdefault(out, set()).add(canon_env(read))
    assert by_path
    domain = {k: {canon(v) for v in DOMAINS[k]} for k in names}
    for k in ("r", "q", "s", "u"):
        if k in domain:
            domain[k] = {canon(str(PureWindowsPath(v))) for v in DOMAINS[k]}
    for path, want in by_path.items():
        for text in spellings(path):
            got = e.match_all(text)
            for reading in got:  # soundness, by the reference
                assert evaluate(("tpl", t), reading, True, WINDOWS) == path, reading
            found = {canon_env(reading) for reading in got}
            assert want <= found, (text, want - found)
            extra = {f for f in found - want if all(v in domain[k] for k, v in f)}
            assert not extra, (text, extra)
            if "c" not in names:
                assert len(found) == len(got), (text, got)


PATHS = st.sampled_from(
    ["C:\\Mnt\\x", "c:\\m", "D:rel", "\\r", "\\\\s\\h\\K", "rel\\B", "."]
)
ROOTS = st.sampled_from(["C:\\Abs", "\\\\s\\h\\"])
NAMES = st.text(alphabet="abAB1_-", min_size=1, max_size=3)
SOME = st.sampled_from(["a\\B", "k", "."])
# contract_test's parameters, with values that are spelled as they are read.
plain_envs = st.fixed_dictionaries(
    {
        **dict.fromkeys(("root", "any", "droot"), PATHS),
        **dict.fromkeys(("abs", "dabs"), ROOTS),
        **dict.fromkeys(("seg", "w", "dseg", "ds"), NAMES),
        **dict.fromkeys(("sub", "dsub"), SOME),
        **dict.fromkeys(("n", "dn"), st.integers(-5, 300)),
        **dict.fromkeys(("wid", "dw"), st.integers(0, 5)),
    }
)


@SETTINGS
@given(win_terms, plain_envs, st.sampled_from([str, str.upper, str.lower]))
def test_match_is_sound_and_finds_what_was_rendered(term, env, respell):
    """On random terms: a reading renders the path, by the reference evaluator, and
    the bindings that rendered it are read back up to case."""
    kind, out = ref_outcome(term, env, WINDOWS)
    if kind != "ok":
        return
    try:
        e = build(term, "windows")
    except PathOperationError, TypeError, ValueError:
        return
    text = respell(str(out))
    if PureWindowsPath(text) != out:
        return
    try:
        got = e.match_all(text, limit=10_000)
    except NotInvertibleError:
        event("not invertible")
        return
    event("matched")
    for reading in got:
        again = ref_outcome(term, {**env, **reading}, WINDOWS)
        assert again == ("ok", out), (e, text, reading)
    want = canon_env({k: env[k] for k in e.params})
    assert want in map(canon_env, got), (e, text, want, got)


# -- the comparison --------------------------------------------------------------------


def test_loose_is_a_homomorphism_that_pathlib_equality_refines():
    """What lets a segment be compared piece by piece (`loose`'s docstring), over
    every character, next to a cased letter and to a sigma."""
    for i in range(sys.maxunicode + 1):
        ch = chr(i)
        if ch.isascii() or ch.lower() != ch or ch.upper() != ch or i % 97 == 0:
            k = loose(ch)
            assert k
            for left, right in (("a", "b"), ("Σ", ""), ("", "Σ"), ("aΣ", "")):
                assert loose(left + ch + right) == loose(left) + k + loose(right)


def test_a_sigma_is_compared_as_pathlib_compares_it():
    """`str.lower` writes a last sigma its own way, and reads ``C:Σ`` as a word."""
    assert E(t"d/{x}").match("d/aΣ") == {"x": "aΣ"}
    assert P("aΣ", flavour="windows").match("Aς") is not None
    # Not equal to pathlib, so not a match, though each part is equal.
    assert PureWindowsPath("C:Σ") != PureWindowsPath("C:σ")
    assert P("C:Σ", flavour="windows").match("C:σ") is None


# -- values ----------------------------------------------------------------------------


class Colour(Enum):
    RED = "red"
    BLUE = "bLue"

    def __str__(self) -> str:
        return self.value


@dataclass(frozen=True)
class Word:
    """A type that keeps the case of its text."""

    text: str

    def __str__(self) -> str:
        return self.text


class Lower(Word):
    """One that reads lower case only."""

    def __init__(self, text: str) -> None:
        if text != text.lower():
            raise ValueError(text)
        super().__init__(text)


class Upper(Word):
    """One that reads upper case only."""

    def __init__(self, text: str) -> None:
        if text != text.upper():
            raise ValueError(text)
        super().__init__(text)


@pytest.mark.parametrize(
    ("t", "path", "want"),
    [
        (t"r/{n:x}", "R/FF", {"n": 255}),
        (t"r/{n:#06x}", "r/0X00Ff", {"n": 255}),
        (t"r/{n:X}", "r/ff", {"n": 255}),
        (t"r/{b}", "r/TRUE", {"b": True}),
        (t"r/{Param('f', type=float):.1e}", "r/1.5E+01", {"f": 15.0}),
        (t"r/{Param('k', type=Colour)}.t", "r/BLUE.t", {"k": Colour.BLUE}),
        (t"r/{Param('z', type=Decimal)}", "r/1e+5", {"z": Decimal("1E+5")}),
        (t"r/{Param('l', type=Lower)}", "r/AB", {"l": Lower("ab")}),
        (t"r/{Param('l', type=Upper)}", "r/ab", {"l": Upper("AB")}),
        (t"r/{Param('w', type=Word)}", "r/aB", {"w": Word("aB")}),
        (
            t"{r}/{Param('c', choices={'train', 'test'})}",
            "D:/TRAIN",
            {"r": "D:\\", "c": "train"},  # the member, not the path's spelling
        ),
        (t"{r}/{n:05d}.csv", "//S/h/x/00012.CSV", {"r": "\\\\S\\h\\x", "n": 12}),
        (t"r/{x}/{x}", "r/Foo/fOO", {"x": "Foo"}),
        (t"C:/{s}/END", "c:/A/b/end", {"s": "A\\b"}),
        (t"{AnyPath('p')}", "a/B/", {"p": "a\\B"}),
        (t"{q}/{x}", "C:a", None),
        (t"{q}/{x}", "\\a", None),
        (t"{q}/{x}", "C:/a", {"q": "C:\\", "x": "a"}),
    ],
    ids=lambda v: v if isinstance(v, str) else "",
)
def test_values_are_read_in_any_case(t, path, want):
    got = E(t).match(path)
    assert got == want
    if want is not None:
        assert {k: type(v) for k, v in got.items()} == {
            k: type(v) for k, v in want.items()
        }


def test_match_path_is_the_path_as_given():
    m = E(t"C:/d/{x}").match("c:/D//./A")
    assert m == Match("c:\\D\\A", {"x": "A"})
    assert E(t"C:/d/{x}").match(PureWindowsPath("c:/D/A")) == m


def test_choices_that_differ_in_case_are_ambiguous():
    with pytest.raises(AmbiguousMatchError) as e:
        E(t"r/{Param('c', choices={'a', 'A'})}").match("r/a")
    assert e.value.path == "r\\a"


@pytest.mark.parametrize("path", ["//srv", "\\\\?\\C:", "//./COM1", "//srv//x"])
def test_an_open_anchor_matches_nothing(path):
    assert E(t"{r}").match_all(path) == []
    assert E(t"{r}/{x}").match_all(path) == []


def test_a_posix_expression_reads_what_it_read():
    assert T(t"{r}/{x}").match("C:\\a/b") == {"r": "C:\\a", "x": "b"}
    assert T(t"r/{x}").match("R/b") is None
    assert T(t"{Segment('g')}").match("a\\b") == {"g": "a\\b"}


def test_an_operation_on_a_head_parameter_is_not_invertible():
    with pytest.raises(NotInvertibleError):
        (P(r, flavour="windows").parent / "x").match("a/x")

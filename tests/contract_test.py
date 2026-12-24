"""Contract tests: wend against a reference evaluator for docs/SEMANTICS.md.

The reference evaluator below is written from the contract alone. It evaluates
*terms* (nested tuples) strictly with pathlib, and imports only wend's
parameter declarations, never its expressions, evaluator, matcher or compiler.
Random terms are trees (not just left-deep chains), so the position rule for
parameters and nested joins are exercised.

The evaluator takes the rules of a path flavour (`Rules`, §16). Those for Windows
are written from §16's tables, without wend's `_flavour` or `ntpath.isreserved`;
tests/windows_contract_test.py runs the same obligations under them.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from pathlib import PurePath, PurePosixPath, PureWindowsPath
from string.templatelib import Interpolation, Template
from typing import NamedTuple

from wend import Kind, Param


class Invalid(Exception):
    """The reference rejects a binding (contract §3, §4)."""


class OpError(Exception):
    """pathlib rejects an operation (contract §5)."""


class Rules(NamedTuple):
    """What §16 makes depend on the flavour."""

    flavour: str
    pure: type[PurePosixPath] | type[PureWindowsPath]
    separators: str
    # §16.1: whether a path's anchor is closed
    closed: Callable[[PurePath], bool]
    # §16.3: whether a name a binding or an operation makes is allowed
    storable: Callable[[str], bool]
    # §4, §16.4: a template's leading text as (anchor, the rest)
    anchor: Callable[[str, bool], tuple[str, str]]

    def split(self, text: str) -> list[str]:
        return re.split(f"[{re.escape(self.separators)}]", text)

    def join(self, a: PurePath, b: PurePath) -> PurePath:
        """``a / b`` on values (§16.2). pathlib joins the texts that ``b`` was
        made from, and gives equal Windows paths different results."""
        return a / self.pure(str(b))


def _posix_anchor(text: str, alone: bool) -> tuple[str, str]:
    if not text.startswith("/"):
        return "", text
    two = text.startswith("//") and not text.startswith("///")
    return ("//" if two else "/"), text


_DEVICES = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"} | {
    f"{port}{n}" for port in ("COM", "LPT") for n in "123456789¹²³"
}


def _storable(name: str) -> bool:
    if name in ("", ".", "..") or name[-1] in (".", " "):
        return False
    if any(c in '/\\:*?"<>|' or ord(c) < 0x20 for c in name):
        return False
    return name.split(".")[0].rstrip(" ").upper() not in _DEVICES


_CLOSED = re.compile(r"([^\\]:)?\\?|\\\\[^\\]+(\\[^\\]+)+\\")
_LEADING = re.compile(
    r"(?P<unc>[/\\]{2}(?:\?[/\\]UNC[/\\][^/\\]+|[^/\\]+)[/\\][^/\\]+)(?P<root>[/\\]?)"
    r"|(?![/\\]{2})(?:[^/\\]:)?[/\\]?"
)


def _windows_anchor(text: str, alone: bool) -> tuple[str, str]:
    m = _LEADING.match(text)
    if m is None or (
        m["unc"] and not m["root"] and not (alone and m.end() == len(text))
    ):
        raise OpError("open anchor")
    return m[0], text[m.end() :]


POSIX = Rules(
    "posix", PurePosixPath, "/", lambda p: True, lambda name: True, _posix_anchor
)
WINDOWS = Rules(
    "windows",
    PureWindowsPath,
    "/\\",
    lambda p: _CLOSED.fullmatch(p.anchor) is not None,
    _storable,
    _windows_anchor,
)


def _value(p: Param, env: dict):
    """§3.1: the value bound to ``p``'s name, or ``p``'s default when the name
    is unbound."""
    if p.name not in env and p.has_default:
        return p.default
    return env[p.name]


def _checked(p: Param, v):
    if p.type is not None and not isinstance(v, p.type):
        raise Invalid(f"{p.name}: type")
    if p.choices is not None and v not in p.choices:
        raise Invalid(f"{p.name}: choices")
    return v


def _path_string(p: Param, v) -> str:
    _checked(p, v)
    if isinstance(v, str):
        s = v
    elif isinstance(v, os.PathLike) and isinstance(os.fspath(v), str):
        s = os.fspath(v)
    else:
        raise Invalid(f"{p.name}: not a path")
    if "\x00" in s:
        raise Invalid(f"{p.name}: NUL")
    return s


def _segment_string(p: Param, v) -> str:
    """§3: a segment takes a path string, or any other value formatted as f"{v}"."""
    _checked(p, v)
    if isinstance(v, (str, os.PathLike)):
        return _path_string(p, v)
    if isinstance(v, (bytes, bytearray)):
        raise Invalid(f"{p.name}: bytes")
    try:
        s = format(v, "")
    except (TypeError, ValueError, ArithmeticError) as e:  # §4: a failing format
        raise Invalid(f"{p.name}: format: {e}") from None
    if "\x00" in s:
        raise Invalid(f"{p.name}: NUL")
    return s


def operand(p: Param, env: dict, at_head: bool, r: Rules = POSIX) -> PurePath:
    kind = p.kind
    if kind is Kind.AUTO:
        kind = Kind.PATH if at_head else Kind.SEGMENT
    if kind is Kind.SEGMENT:
        s = _segment_string(p, _value(p, env))
        if "/" in s or s in ("", ".", "..") or not r.storable(s):
            raise Invalid(f"{p.name}: not a segment")
        return r.pure(s)
    s = _path_string(p, _value(p, env))
    q = r.pure(s)
    if not r.closed(q):
        raise Invalid(f"{p.name}: open anchor")
    if kind is Kind.PATH:
        return q
    if kind is Kind.ABSOLUTE:
        if not q.is_absolute():
            raise Invalid(f"{p.name}: not absolute")
        return q
    if q.anchor or ".." in q.parts or not all(map(r.storable, q.parts)):
        raise Invalid(f"{p.name}: not a relative sub-path")
    return q


def _convert(v, conversion):
    if conversion is None:
        return v
    return {"r": repr, "s": str, "a": ascii}[conversion](v)


# Parameters that may appear inside format specs. A t-string evaluates a nested
# interpolation such as the ``{w}`` in ``{x:{w}}`` eagerly, by calling
# ``format(w, "")``; for a Param that yields a marker standing for it (§4).
SPEC_PARAMS: list[Param] = []

_SPEC = re.compile(
    r"(?:(?P<fill>.)?(?P<align>[<>=^]))?[-+ ]?z?#?0?[0-9]*[_,]?(?:\.[0-9]+)?"
    r"(?P<type>[bcdeEfFgGnosxX%])?",
    re.S,
)


def _spec_text(spec: str, env: dict) -> tuple[str, bool]:
    """§4: the spec with each nested parameter formatted as format(v, ""), and
    whether it was static (had no nested parameter)."""
    static = True
    for p in SPEC_PARAMS:
        marker = format(p, "")
        if marker in spec:
            static = False
            spec = spec.replace(marker, format(_checked(p, _value(p, env)), ""))
    return spec, static


def _int_fill(spec: str, declared) -> str | None:
    """§4: the fill character of an integer-formatted spec, else None."""
    m = _SPEC.fullmatch(spec)
    if m is None:
        return None
    kind = m["type"]
    if kind is not None and kind in "bdoxX":
        return m["fill"] or " " if m["align"] else " "
    if kind is None and declared is int:
        return m["fill"] or " " if m["align"] else " "
    return None


def _field(x: Interpolation, env: dict) -> str:
    v = x.value
    if isinstance(v, Param):
        declared = v.type
        v = _checked(v, _value(v, env))
    else:
        declared = type(v)
    spec, static = _spec_text(x.format_spec, env)
    try:
        s = format(_convert(v, x.conversion), spec)
    except (TypeError, ValueError, ArithmeticError) as e:  # §4: a failing format
        raise Invalid(f"format: {e}") from None
    if "/" in s or "\x00" in s:
        raise Invalid("field contains a separator or NUL")
    fill = _int_fill(spec, declared) if static and x.conversion is None else None
    if fill is not None and (not s or (fill != "." and "." in s)):
        raise Invalid("integer-formatted field breaks its format type")
    return s


def _is_path_like(v) -> bool:
    return isinstance(v, (Param, str, os.PathLike, Template))


def _split_template(t: Template, r: Rules) -> tuple[str, list[list]]:
    """§4: a template's anchor, and its text and interpolations by segment."""
    segments: list[list] = [[]]
    anchor = ""
    for i, item in enumerate(t):
        if isinstance(item, str):
            literal(item)
            if i == 0:
                anchor, item = r.anchor(item, not t.interpolations)
            chunks = r.split(item)
            segments[-1].append(chunks[0])
            segments.extend([c] for c in chunks[1:])
        else:
            segments[-1].append(item)
    return anchor, [items for seg in segments if (items := [x for x in seg if x != ""])]


def _operand_value(items: list):
    """The value of a segment that is one path operand (§4), else None."""
    if len(items) != 1 or isinstance(items[0], str):
        return None
    x = items[0]
    if x.conversion is None and not x.format_spec and _is_path_like(x.value):
        return x.value
    return None


def template(t: Template, env: dict, at_head: bool, r: Rules = POSIX) -> PurePath:
    anchor, segments = _split_template(t, r)
    result = r.pure(anchor)
    head = at_head and not anchor
    for items in segments:
        if all(isinstance(x, str) for x in items):
            text = "".join(items)
            if text == ".":
                continue
            # "./" keeps the text a name where it would read as a drive (§16.4)
            result, head = result / f"./{text}", False
            continue
        v = _operand_value(items)
        if v is not None:
            if isinstance(v, Param):
                sub = operand(v, env, head, r)
            elif isinstance(v, Template):
                sub = template(v, env, head, r)
            else:
                sub = literal_path(os.fspath(v), r)
            result, head = r.join(result, sub), False
            continue
        text = "".join(x if isinstance(x, str) else _field(x, env) for x in items)
        if text in ("", ".", "..") or not r.storable(text):
            raise Invalid(f"segment renders to {text!r}")
        result, head = result / text, False
    return result


def _plain(term):
    """``joinp`` (a join with a bare Param on the right) is a join (§1)."""
    if term[0] == "joinp":
        return ("join", term[1], ("param", term[2]))
    return term


def _has_params(term) -> bool:
    term = _plain(term)
    kind = term[0]
    if kind == "param":
        return True
    if kind == "tfield":
        return _has_params(term[2])
    if kind == "tpl":
        return any(isinstance(x.value, Param) for x in term[1].interpolations)
    if kind == "lit":
        return False
    return any(
        isinstance(t, Param) or (isinstance(t, tuple) and _has_params(t))
        for t in term[1:]
    )


def _operand_len(p: Param, at_head: bool) -> int | None:
    kind = p.kind
    if kind is Kind.AUTO:
        kind = Kind.PATH if at_head else Kind.SEGMENT
    return 1 if kind is Kind.SEGMENT else None


def _template_len(t: Template, at_head: bool, r: Rules) -> int | None:
    anchor, segments = _split_template(t, r)
    if anchor:
        return None
    n, head = 0, at_head
    for items in segments:
        if all(isinstance(x, str) for x in items) and "".join(items) == ".":
            continue
        v = _operand_value(items)
        if v is not None:
            if isinstance(v, Param):
                k = _operand_len(v, head)
            elif isinstance(v, Template):
                k = _template_len(v, head, r)
            else:
                q = literal_path(os.fspath(v), r)
                k = None if q.anchor else len(q.parts)
            if k is None:
                return None
            n += k
        else:
            n += 1
        head = False
    return n


def static_len(term, at_head: bool, r: Rules = POSIX) -> int | None:
    """§2: the number of segments of a relative term, when its structure fixes
    it for every binding (None when it depends on a binding or is absolute)."""
    term = _plain(term)
    if not _has_params(term):
        try:
            q = evaluate(term, {}, at_head, r)
        except Invalid, OpError:
            return None
        return None if q.anchor else len(q.parts)
    kind = term[0]
    if kind == "param":
        return _operand_len(term[1], at_head)
    if kind == "tpl":
        return _template_len(term[1], at_head, r)
    if kind == "tfield":
        return 1
    if kind == "join":
        a = static_len(term[1], at_head, r)
        if a is None:
            return None
        b = static_len(term[2], at_head and a == 0, r)
        return None if b is None else a + b
    if kind == "parent":
        a = static_len(term[1], at_head, r)
        return None if a is None else max(a - 1, 0)
    if kind in ("with_suffix", "with_name", "with_stem"):
        return static_len(term[1], at_head, r)
    if kind in ("sibling", "cousin"):  # §9: defined by parent and join
        a = static_len(term[1], at_head, r)
        if a is None:
            return None
        n = max(a - 1, 0)
        if kind == "sibling":
            return n + len(r.pure(term[2]).parts)
        for part in r.pure(term[2]).parts:
            n = max(n - 1, 0) if part == ".." else n + 1
        return n + (1 if term[3] else 0)
    if kind == "relative_to":
        a, b = term[1], term[2]
        if a == b:
            return 0
        if a[0] == "join" and a[1] == b:
            return static_len(a[2], at_head and is_empty(b, at_head, r), r)
    return None


def is_empty(term, at_head: bool, r: Rules = POSIX) -> bool:
    """§2: statically the empty relative path."""
    return static_len(term, at_head, r) == 0


def literal(text: str) -> str:
    """§1: literal text containing NUL is an operation error."""
    if "\x00" in text:
        raise OpError("literal text contains NUL")
    return text


def literal_path(text: str, r: Rules) -> PurePath:
    """§16.1: a literal path, whose anchor must be closed."""
    q = r.pure(literal(text))
    if not r.closed(q):
        raise OpError("open anchor")
    return q


def _renamed(q: PurePath, r: Rules) -> PurePath:
    """§16.3: what a name operation results in."""
    if not r.storable(q.name):
        raise OpError(f"{q.name!r} is not storable")
    return q


def _field_text(p: Param, env: dict) -> str:
    """§4: the text of the plain field ``{p}``."""
    text = format(_checked(p, env[p.name]), "")
    if "/" in text or "\x00" in text:
        raise Invalid("field contains a separator or NUL")
    return text


def evaluate(term, env: dict, at_head: bool = True, r: Rules = POSIX):
    term = _plain(term)
    kind = term[0]
    try:
        if kind == "lit":
            return literal_path(term[1], r)
        if kind == "param":
            return operand(term[1], env, at_head, r)
        if kind == "tpl":
            return template(term[1], env, at_head, r)
        if kind == "tfield":
            return text_field(term, env, r)
        if kind == "join":
            a = evaluate(term[1], env, at_head, r)
            b = evaluate(term[2], env, at_head and is_empty(term[1], at_head, r), r)
            return r.join(a, b)
        if kind == "parent":
            return evaluate(term[1], env, at_head, r).parent
        if kind == "sibling":  # §9: parent(a) / name
            a = evaluate(term[1], env, at_head, r).parent
            return r.join(a, evaluate(("lit", term[2]), env, True, r))
        if kind == "cousin":  # §9: from parent(a), ".." steps up, then join
            cur = evaluate(term[1], env, at_head, r).parent
            rel = r.pure(literal(term[2]))
            if rel.anchor:
                raise OpError("a cousin path is relative")
            for part in rel.parts:
                cur = cur.parent if part == ".." else cur / f"./{part}"
            return r.join(cur, literal_path(term[3], r)) if term[3] else cur
        if kind in ("with_suffix", "with_name", "with_stem"):
            a, arg = evaluate(term[1], env, at_head, r), term[2]
            new = _field_text(arg, env) if isinstance(arg, Param) else literal(arg)
            out = getattr(a, kind)(new)
            # §5: a path is named ".." only by a with_name that says so.
            if out.name == ".." and kind == "with_stem":
                raise OpError("a stem that names the path '..'")
            if out.name == ".." and kind == "with_name" and arg != "..":
                raise Invalid("a name bound to '..'")
            return _renamed(out, r)
        if kind == "relative_to":
            return evaluate(term[1], env, at_head, r).relative_to(
                evaluate(term[2], env, True, r)
            )
        if kind in ("name", "stem", "suffix"):
            return getattr(evaluate(term[1], env, at_head, r), kind)
    except ValueError as e:
        raise OpError(str(e)) from None
    raise AssertionError(kind)


def text_field(term, env: dict, r: Rules) -> PurePath:
    """§4: one segment ``pre{x.attr!conv:spec}post``, where ``x`` is a path."""
    _, attr, sub, conv, spec, (pre, post) = term
    value = getattr(evaluate(sub, env, True, r), attr)
    try:
        text = format(_convert(value, conv), spec)
    except (TypeError, ValueError) as e:
        raise Invalid(f"format: {e}") from None
    if "/" in text or "\x00" in text:
        raise Invalid("field contains a separator or NUL")
    segment = pre + text + post
    if segment in ("", ".", "..") or not r.storable(segment):
        raise Invalid(f"segment renders to {segment!r}")
    return r.pure(segment)


def elimination_free(term, r: Rules = POSIX) -> bool:
    """Only joins of relative literals, non-head-sensitive operands and templates."""
    term = _plain(term)
    kind = term[0]
    if kind == "lit":
        return not r.pure(term[1]).anchor
    if kind == "param":
        return term[1].kind in (Kind.AUTO, Kind.SEGMENT, Kind.SUBPATH)
    if kind == "tpl":
        return not r.pure(term[1].strings[0]).anchor
    if kind == "join":
        return elimination_free(term[1], r) and elimination_free(term[2], r)
    return False


# ---------------------------------------------------------------------------
# Building the same term with wend
# ---------------------------------------------------------------------------

import string  # noqa: E402

import pytest  # noqa: E402
from hypothesis import HealthCheck, event, given, settings  # noqa: E402
from hypothesis import strategies as st  # noqa: E402

from wend import (  # noqa: E402
    Absolute,
    AnyPath,
    InvalidBindingError,
    MissingBindingError,
    P,
    PathOperationError,
    Segment,
    SubPath,
    T,
    Under,
    WendError,
)


ROOT = Param("root")
SEG = Param("seg")
SUB = SubPath("sub")
N = Param("n", type=int)
W = Param("w", type=str)
WID = Param("wid", type=int)
ANY = AnyPath("any")
ABS = Absolute("abs")
# Parameters with defaults (§3.1), left unbound by some environments. An AUTO
# default that is a valid path but not a segment is valid only at the head.
DROOT = Param("droot", default="/d/r")
DSEG = Segment("dseg", default="dv.x")
DSUB = SubPath("dsub", default="s/t")
DABS = Absolute("dabs", default="//dn/a")
DN = Param("dn", type=int, default=7)
DW = Param("dw", type=int, default=3)
DS = Param("ds", default="q.r")
SPEC_PARAMS.extend([ROOT, SEG, SUB, N, W, WID, ANY, ABS, DW, DN])
DEFAULTED = {p.name: p for p in (DROOT, DSEG, DSUB, DABS, DN, DW, DS)}


class _Formats(int):
    """An int whose ``__format__`` ignores the spec, to probe §4's facts."""

    text = ""

    def __format__(self, spec: str) -> str:
        return self.text

    def __repr__(self) -> str:
        return f"{type(self).__name__}({int(self)})"


class Dotty(_Formats):
    text = "1.5"


class Blank(_Formats):
    text = ""


class Slashy(_Formats):
    text = "a/b"


TEMPLATES = [
    t"chunk_{N:04d}.parquet",
    t"z\x00{SEG}",
    t"{W}.csv",
    t"{W}_{N}",
    t"{N:d}",
    t"{W}.{N:02d}",
    t"{W!r}",
    t"x{N:x}",
    t"x{N:c}",  # OverflowError for n < 0: an invalid binding
    t"{SEG}/{W}.txt",
    t"{ROOT}/data",
    t"./{SEG}",
    t"/anchored/{W}",
    t"{W:>4}",
    t"",
    t"c{N:0{WID}d}",
    t"{W:>{WID}}",
    t"v{N:#{WID}x}",
    t"{N:{WID}}.bin",
    t"d{DN:03d}",
    t"c{N:0{DW}d}",
    t"{DS}.{DN}",
    t"{DS}",
    t"{DSEG}/{W}_{DN:{DW}}",
    t"{DROOT}/x",
]
CONV_SPECS = [(None, ""), ("r", ""), (None, ">6"), (None, ".2"), ("s", "^5"), ("a", "")]
AFFIXES = [("", ""), ("bk_", ""), ("", ".bak"), ("x", "y")]
LITERALS = [
    "a",
    "b.txt",
    "c/d",
    "..",
    ".",
    "",
    "/abs",
    ".hid",
    "x.tar.gz",
    "a.",
    "e/./f",
    "//net",
    "x\x00y",
]
SUFFIXES = ["", ".json", ".tar.gz", ".", "json", "a/b", ".j\x00"]
NAMES = ["new.txt", "", ".", "a/b", "..", ".rc", "z", "n\x00"]
STEMS = ["st", "", ".s", "s\x00", ".", ".."]
SIBLINGS = ["schema.json", "a/b", "..", ".", "", "s\x00"]
COUSINS = ["../out", "..", "../../x", "sub", "./y", "../\x00x"]


def build(term, flavour: str = "posix"):
    kind = term[0]
    if kind == "lit":
        return P(term[1], flavour=flavour)
    if kind == "param":
        return P(term[1], flavour=flavour)
    if kind == "tpl":
        return T(term[1], flavour=flavour)
    if kind == "join":
        return build(term[1], flavour) / build(term[2], flavour)
    if kind == "joinp":
        return build(term[1], flavour) / term[2]  # §1: ``x / p`` with a bare Param
    if kind == "parent":
        return build(term[1], flavour).parent
    if kind in ("with_suffix", "with_name", "with_stem"):
        return getattr(build(term[1], flavour), kind)(term[2])
    if kind == "relative_to":
        return build(term[1], flavour).relative_to(build(term[2], flavour))
    if kind == "sibling":
        return build(term[1], flavour).sibling(term[2])
    if kind == "cousin":
        names = (term[3],) if term[3] else ()
        return build(term[1], flavour).cousin(term[2], *names)
    if kind == "tfield":
        _, attr, sub, conv, spec, (pre, post) = term
        text = getattr(build(sub, flavour), attr)
        return T(
            Template(pre, Interpolation(text, attr, conv, spec), post), flavour=flavour
        )
    raise AssertionError(kind)


OPERANDS = [ROOT, SEG, SUB, ANY, ABS, DROOT, DSEG, DSUB, DABS, DS]


def terms_over(literals, templates, suffixes, names, stems, siblings, cousins):
    """Random terms (§1) with literal arguments drawn from these lists."""
    leaves = st.one_of(
        st.tuples(st.just("lit"), st.sampled_from(literals)),
        st.tuples(st.just("param"), st.sampled_from(OPERANDS)),
        st.tuples(st.just("tpl"), st.sampled_from(templates)),
    )
    return st.recursive(
        leaves,
        lambda kids: st.one_of(
            st.tuples(st.just("joinp"), kids, st.sampled_from(OPERANDS)),
            st.tuples(
                st.just("tfield"),
                st.sampled_from(["name", "stem", "suffix"]),
                kids,
                st.sampled_from(CONV_SPECS),
                st.sampled_from(AFFIXES),
            ).map(lambda t: (t[0], t[1], t[2], t[3][0], t[3][1], t[4])),
            st.tuples(st.just("join"), kids, kids),
            st.tuples(st.just("parent"), kids),
            st.tuples(st.just("with_suffix"), kids, st.sampled_from(suffixes)),
            st.tuples(st.just("with_name"), kids, st.sampled_from(names)),
            st.tuples(st.just("with_stem"), kids, st.sampled_from(stems)),
            st.tuples(st.just("relative_to"), kids, kids),
            st.tuples(st.just("sibling"), kids, st.sampled_from(siblings)),
            st.tuples(
                st.just("cousin"),
                kids,
                st.sampled_from(cousins),
                st.sampled_from(["", "o.csv"]),
            ),
        ),
        max_leaves=7,
    )


terms = terms_over(
    LITERALS, TEMPLATES, SUFFIXES, [*NAMES, W], [*STEMS, W], SIBLINGS, COUSINS
)

name = st.text(alphabet="abz019_-.", min_size=1, max_size=5).filter(
    lambda s: s not in (".", "..")
)
hostile = st.one_of(
    st.text(alphabet="ab./\\\x00 ", max_size=5),
    st.sampled_from(
        [
            "..",
            "../x",
            "/etc/passwd",
            "a/../b",
            "",
            ".",
            "x\x00y",
            "∕slash",
            "a//b",
            "a/./b",
        ]
    ),
    st.builds(PurePosixPath, st.sampled_from(["p", "q/r", "/abs"])),
    st.integers(-3, 3),
    st.just(b"bytes"),
    st.sampled_from([None, 1.5, True, ["a"]]),
)
envs = st.fixed_dictionaries(
    {
        "root": st.one_of(
            st.sampled_from(["/mnt/x", "rel", "/", ".", "a/b", "//net", "/x.y/", ""]),
            hostile,
        ),
        "seg": st.one_of(name, hostile),
        "sub": st.one_of(
            st.lists(name, max_size=3).map(lambda xs: "/".join(xs) or "."), hostile
        ),
        "n": st.one_of(
            st.integers(-5, 70000),
            st.just("7"),
            st.just(True),
            st.builds(
                lambda c, i: c(i),
                st.sampled_from([Dotty, Blank, Slashy]),
                st.integers(0, 9),
            ),
        ),
        "w": st.one_of(name, hostile, st.just("x/y")),
        "wid": st.one_of(
            st.integers(-2, 9), st.just("3"), st.just(True), st.just(Dotty(3))
        ),
        "any": st.one_of(
            st.sampled_from(["/mnt/y", "rel/x", "", ".", "a/../b", "//h", "q"]), hostile
        ),
        "abs": st.one_of(
            st.sampled_from(["/abs", "/a/b/", "//net/x", "rel", "/"]), hostile
        ),
    },
    # Parameters with defaults: absent from an environment, they take them.
    optional={
        "droot": st.one_of(st.sampled_from(["/o", "rel", "a/b"]), name, hostile),
        "dseg": st.one_of(name, hostile),
        "dsub": st.one_of(st.sampled_from(["a/b", ".", "c"]), hostile),
        "dabs": st.one_of(st.sampled_from(["/z", "rel"]), hostile),
        "dn": st.one_of(st.integers(-5, 1000), st.just("7"), st.just(True)),
        "dw": st.one_of(st.integers(-2, 9), st.just(True)),
        "ds": st.one_of(name, hostile),
    },
)


def ref_outcome(term, env, r: Rules = POSIX):
    try:
        return "ok", evaluate(term, env, True, r)
    except Invalid as e:
        return "invalid", e
    except OpError as e:
        return "op", e


def wend_outcome(fn):
    try:
        return "ok", fn()
    except InvalidBindingError as e:
        return "invalid", e
    except PathOperationError as e:
        return "op", e
    except MissingBindingError as e:  # pragma: no cover - every param is bound
        return "missing", e


SETTINGS = settings(
    max_examples=1500, deadline=None, suppress_health_check=[HealthCheck.too_slow]
)


@SETTINGS
@given(terms, envs)
def test_contract(term, env):
    ref = ref_outcome(term, env)
    event(f"reference: {ref[0]}")
    event(f"elimination-free: {elimination_free(term)}")
    try:
        expr = build(term)
    except (PathOperationError, TypeError, ValueError) as e:
        event("construction rejected")
        # A construction-time rejection claims failure for every binding.
        assert ref[0] != "ok", (
            f"wend rejected {term} at construction ({e!r}); reference gave {ref[1]}"
        )
        return
    got = wend_outcome(lambda: expr.render(env))
    # Obligations 1 and 2: agreement, no spurious rejection.
    if ref[0] == "ok":
        assert got == ("ok", str(ref[1])), (
            f"{expr!r} {env}: wend {got}, reference {ref[1]}"
        )
        for attr in ("name", "stem", "suffix"):
            assert getattr(expr, attr).render(env) == getattr(ref[1], attr), attr
    # Obligation 3: strictness for terms that cannot discard anything.
    if elimination_free(term):
        assert (got[0] == "ok") == (ref[0] == "ok"), (
            f"{expr!r} {env}: wend {got}, reference {ref}"
        )
    # Obligation 5: errors are typed (anything else would have propagated).
    assert got[0] != "missing"


@SETTINGS
@given(terms, envs)
def test_compiled_obeys_the_contract_too(term, env):
    ref = ref_outcome(term, env)
    try:
        expr = build(term)
    except PathOperationError, TypeError, ValueError:
        return
    got = wend_outcome(lambda: expr.compile().render(env))
    if ref[0] == "ok":
        assert got == ("ok", str(ref[1]))
    if elimination_free(term):
        assert (got[0] == "ok") == (ref[0] == "ok")


SAFE_LITERALS = [x for x in LITERALS if ".." not in x and not x.startswith("/")]
SAFE_TEMPLATES = [x for x in TEMPLATES if not x.strings[0].startswith("/")]
SAFE_NAMES = [x for x in NAMES if x != ".."]  # literal arguments are trusted
safe_terms = st.recursive(
    st.one_of(
        st.tuples(st.just("lit"), st.sampled_from(SAFE_LITERALS)),
        st.tuples(st.just("param"), st.sampled_from([ROOT, SEG, SUB])),
        st.tuples(st.just("tpl"), st.sampled_from(SAFE_TEMPLATES)),
    ),
    lambda kids: st.one_of(
        st.tuples(st.just("join"), kids, kids),
        st.tuples(st.just("parent"), kids),
        st.tuples(st.just("with_suffix"), kids, st.sampled_from(SUFFIXES)),
        st.tuples(st.just("with_name"), kids, st.sampled_from([*SAFE_NAMES, W])),
        st.tuples(st.just("with_stem"), kids, st.sampled_from([*STEMS, W])),
    ),
    max_leaves=7,
)


@SETTINGS
@given(safe_terms, envs)
def test_bindings_cannot_escape_a_literal_base(term, env):
    """§3: below a literal base, no binding of an AUTO, Segment or SubPath
    parameter leads outside it, however the term was composed."""
    try:
        expr = P("/base") / build(term)
    except PathOperationError, TypeError, ValueError:
        return
    got = wend_outcome(lambda: expr.render(env))
    if got[0] == "ok":
        out = PurePosixPath(got[1])
        assert out == PurePosixPath("/base") or out.is_relative_to("/base"), (
            expr,
            env,
            out,
        )
        assert ".." not in out.parts, (expr, env, out)


OUTER = {
    "parent": lambda e: e.parent,
    "with_suffix": lambda e: e.with_suffix(".x"),
    "with_name": lambda e: e.with_name("x"),
    "with_name bound": lambda e: e.with_name(W),
    "with_stem": lambda e: e.with_stem("x"),
    "with_stem dots": lambda e: e.with_stem(".."),
    "with_stem bound": lambda e: e.with_stem(W),
    "sibling": lambda e: e.sibling("x"),
}


@SETTINGS
@given(safe_terms, st.sampled_from(sorted(OUTER)), envs)
def test_an_operation_leaves_a_literal_base_only_from_the_base(term, op, env):
    """§8: an operation on the whole path leads outside a literal base only
    where the path is the base itself, as an empty SubPath leaves it, and
    `Under` refuses that."""
    base = PurePosixPath("/srv/base")
    try:
        whole = P(str(base)) / build(term)
        expr = OUTER[op](whole)
    except PathOperationError, TypeError, ValueError:
        return
    got = wend_outcome(lambda: expr.render(env))
    if got[0] != "ok":
        return
    out = PurePosixPath(got[1])
    assert ".." not in out.parts, (expr, env, out)
    guarded = wend_outcome(lambda: expr.requires(Under(base)).render(env))
    if out.is_relative_to(base):
        assert guarded == got
    else:
        event("outside")
        assert PurePosixPath(whole.render(env)) == base, (expr, env, out)
        assert guarded[0] != "ok"


def _explicit(env: dict) -> dict:
    """``env`` with every default it leaves unbound bound explicitly."""
    return {**{n: p.default for n, p in DEFAULTED.items()}, **env}


@SETTINGS
@given(terms, envs)
def test_a_default_renders_as_if_it_were_bound(term, env):
    """§3.1: rendering with a parameter's default equals rendering with the
    default bound explicitly, in the interpreter and the compiled renderer
    (with name and `Param` keys), and only parameters without a default are
    required."""
    try:
        expr = build(term)
    except PathOperationError, TypeError, ValueError:
        return
    assert expr.required_params() == expr.param_names - DEFAULTED.keys()
    assert expr.defaults == {
        n: DEFAULTED[n].default for n in expr.param_names & DEFAULTED.keys()
    }
    want = wend_outcome(lambda: expr.render(_explicit(env)))
    by_param = {expr.params.get(k, k): v for k, v in env.items()}
    event(f"defaults used: {bool(expr.defaults.keys() - env.keys())}")
    for got in (
        wend_outcome(lambda: expr.render(env)),
        wend_outcome(lambda: expr.compile().render(env)),
        wend_outcome(lambda: expr.compile().render(by_param)),
    ):
        assert got[0] == want[0], (expr, env, got, want)
        if got[0] == "ok":
            assert got[1] == want[1], (expr, env, got, want)


@SETTINGS
@given(terms, envs)
def test_bind_leaves_defaulted_parameters_free(term, env):
    """§3.1: `bind` does not apply defaults. Binding everything an
    environment gives leaves the defaulted parameters it omits free, with
    their declarations, and rendering the result applies them as `render`
    would have."""
    try:
        expr = build(term)
    except PathOperationError, TypeError, ValueError:
        return
    bound = wend_outcome(lambda: expr.bind(env))
    if bound[0] != "ok":
        return
    b = bound[1]
    assert b.param_names <= DEFAULTED.keys() - env.keys(), (expr, b)
    for n, p in b.params.items():
        assert p == DEFAULTED[n]
    direct = wend_outcome(lambda: expr.render(env))
    staged = wend_outcome(lambda: b.render())
    if direct[0] == staged[0] == "ok":
        assert direct[1] == staged[1], (expr, env)


@SETTINGS
@given(terms, envs)
def test_matching_reads_defaulted_parameters_from_the_path(term, env):
    """§7: a default plays no part in matching. Every reading of a rendering
    binds every parameter, defaulted or not, to what the path holds."""
    try:
        expr = build(term)
        s = expr.render(env)
        readings = expr.match_all(s)
    except PathOperationError, TypeError, ValueError, WendError:
        return
    for r in readings:
        assert r.keys() == expr.param_names, (expr, s, r)
        assert expr.render(r) == s


@pytest.mark.parametrize(
    "bad",
    ["'", '"', "\\", "\n", "{", "}", "');import os;('", "__import__('os')", "é", "\t"],
)
def test_generated_code_is_injection_safe(bad):
    """Literal text, spec text and parameter names reach generated code only via repr()."""
    p = Param(f"p{bad}")
    e = P(f"/a{bad}") / Param(f"x{bad}") / T(t"{p}{bad}.txt") / f"lit{bad}"
    env = {f"x{bad}": "seg", f"p{bad}": "v"}
    assert (
        e.compile().render(env) == e.render(env) == f"/a{bad}/seg/v{bad}.txt/lit{bad}"
    )
    assert e.match(e.render(env)) == env


def test_wend_errors_are_wend_errors():
    assert issubclass(InvalidBindingError, (WendError, ValueError))
    assert issubclass(PathOperationError, (WendError, ValueError))
    assert set(string.ascii_letters) <= set(string.printable)

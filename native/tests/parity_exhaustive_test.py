"""The native matcher against wend's full search, over enumerated expressions and paths."""

from __future__ import annotations

import itertools
import random
from string.templatelib import Interpolation, Template

import match_exhaustive_test as corpus
import pytest
from parity_test import check, renderings

from wend import Absolute, AnyPath, P, Param, Segment, SubPath, T


def bindings(domains):
    names = list(domains)
    for values in itertools.product(*(domains[k] for k in names)):
        yield dict(zip(names, values, strict=True))


def damaged(path: str, extra: str = "-0a/.") -> list[str]:
    """``path`` and paths one edit away from it, most of which do not match."""
    out = {path: None}
    for i in range(len(path) + 1):
        out[path[:i] + path[i + 1 :]] = None
        for c in extra:
            out[path[:i] + c + path[i:]] = None
    return list(out)


# The families of wend's own exhaustive tests that have a plan. Listed, so that a change
# that sends one to the fallback (where parity is trivial) is noticed.
FALLBACK = {
    "conversion and string",  # !r
    "untyped padded spec",  # an untyped 05 reads both int and str
    "untyped padded spec, then a string",
    "bool then string",
    "bool as a number",
    "bool segment, bool as a float",
}


@pytest.mark.parametrize("family", sorted(corpus.FAMILIES))
def test_families(family):
    expr, domains = corpus.FAMILIES[family]
    paths = renderings(expr, list(bindings(domains)))
    if len(paths) < 60:
        paths = list(dict.fromkeys(d for p in paths for d in damaged(p)))
    found = check(expr, paths)
    assert (found.fallback is not None) == (family in FALLBACK), found.fallback


@pytest.mark.parametrize("first", sorted(corpus.FIRST | corpus.PADDED))
def test_two_field_templates(first):
    """Every pair of field kinds around every literal, planned or not: the corpus is
    built so that literals touch the fields' digits, signs and choices."""
    p1, spec1, dom1 = (corpus.FIRST | corpus.PADDED)[first]
    native = 0
    for (p2, spec2, dom2), lit, (lead, trail) in itertools.product(
        corpus.SECOND.values(), corpus.LITERALS, [("", ""), ("r", ".t")]
    ):
        expr = P("/q") / Template(
            lead,
            Interpolation(p1, p1.name, None, spec1),
            lit,
            Interpolation(p2, p2.name, None, spec2),
            trail,
        )
        same = p1 is p2
        domains = {p1.name: dom1} if same else {p1.name: dom1, p2.name: dom2}
        native += (
            check(expr, renderings(expr, list(bindings(domains)))).fallback is None
        )
    # An untyped 03 reads both int and str, so it has no plan.
    assert native > 0 if first != "u:03" else native == 0


INTS = [0, 1, -1, 7, -10, 10, 100, -255, 999, 1000, -1234, 65535, 1234567]
STRS = [
    "",
    "a",
    "ab",
    "-1",
    "0",
    "00",
    " a ",
    "xx",
    "é",
    "日本語",
    "_a_",
    "0a0",
    "a\nb",
]
FILLS = ["", "0", "1", "-", "+", " ", "x", "a", "_", ",", "é", "日", "b", "{"]
ALIGNS = ["<", ">", "^", "="]


def int_specs():
    pads = [""] + [f + a for f in FILLS for a in ALIGNS]
    return [
        "".join(s)
        for s in itertools.product(
            pads,
            ["", "+", "-", " "],
            ["", "#"],
            ["", "0"],
            ["", "1", "3", "6", "9"],
            ["", ",", "_"],
            ["", "d", "x", "X", "o", "b"],
        )
    ]


def str_specs():
    pads = [""] + [f + a for f in FILLS for a in ALIGNS]
    return [
        "".join(s)
        for s in itertools.product(
            pads, ["", "0"], ["", "1", "3", "6"], ["", ".0", ".2", ".5"], ["", "s"]
        )
    ]


def field(p: Param, conversion, spec: str):
    return T(Template("k", Interpolation(p, p.name, conversion, spec)))


def specs(kind: str, shard: int):
    """A fixed random sample of the specs, a tenth in each shard."""
    rng = random.Random(f"{kind}{shard}")
    every = int_specs() if kind == "int" else str_specs()
    return rng.sample(every, 260), rng


@pytest.mark.parametrize("shard", range(10))
@pytest.mark.parametrize("kind", ["int", "int!s", "str", "str!s"])
def test_format_specs(kind, shard):
    declared, _, conversion = kind.partition("!")
    p = Param("v", type=int if declared == "int" else str)
    values = INTS if declared == "int" else STRS
    chosen, rng = specs("int" if kind == "int" else "str", shard)
    native = refused = 0
    for spec in chosen:
        try:
            expr = field(p, conversion or None, spec)
        except ValueError:
            refused += 1
            continue
        paths = renderings(expr, [{"v": v} for v in values])
        # Texts that only nearly render: a character lost, repeated, or made a fill.
        for path in rng.sample(paths, min(4, len(paths))):
            i = rng.randrange(1, len(path) + 1)
            c = rng.choice([path[i - 1], spec[0] if spec else "0", "0", "-", " ", ","])
            paths += [path[: i - 1] + path[i:], path[:i] + c + path[i:]]
        native += check(expr, dict.fromkeys(paths)).fallback is None
    assert native > len(chosen) / 4, (native, refused)


@pytest.mark.parametrize("spec", sorted(corpus.PAD_SPECS))
def test_padded_fields_over_closed_domains(spec):
    """Every text over the alphabets of wend's padded-field tests, rendered or not."""
    width, alphabet, _ = corpus.PAD_SPECS[spec]
    texts = [
        "d/" + "".join(t)
        for k in range(1, width + 2)
        for t in itertools.product(alphabet, repeat=k)
    ]
    for declared in (str, int):
        check(P("d") / field(Param("u", type=declared), None, spec), texts)


root, seg, sub = Param("root"), Segment("seg"), SubPath("sub")
sub2, anypath, absolute = SubPath("sub2"), AnyPath("any"), Absolute("abs")
w, i = Param("w", type=str), Param("i", type=int)
kind = Param("kind", choices={"a", "b", "a-b"})
level = Param("level", type=int, choices={1, 2, -3})
where = SubPath("where", choices={".", "a", "a/b"})

LAYOUTS = {
    "head": P(root),
    "head, name": root / seg,
    "head, template": root / T(t"{w}-{i:02d}"),
    "head, splice": root / sub,
    "head, splice, name": root / sub / "a",
    "any head": P(anypath) / T(t"{w}"),
    "absolute head": P(absolute) / "a",
    "absolute head, splice": P(absolute) / sub,
    "two splices": P("/") / sub / "a" / sub2,
    "adjacent splices": sub / sub2,
    "splice twice": P(sub) / "b" / sub,
    "name twice": P(seg) / seg,
    "name, then in a template": seg / T(t"{seg}-{w}"),
    "head as a name too": root / T(t"{root}"),
    "int twice": P("a") / T(t"{i}") / T(t"{i:03d}"),
    "int twice, converted": T(t"{i:x}") / T(t"{i!s:>3}"),
    "literal": P("a/b"),
    "literal, absolute": P("/a/b"),
    "literal, two slashes": P("//a/b"),
    "root": P("/"),
    "root, two slashes": P("//"),
    "here": P("."),
    "up": P("../a"),
    "up inside": P("a") / T(t"{w}") / "..",
    "choices": kind / T(t"{level}{w}"),
    "choices, adjacent": T(t"{kind}{w}"),
    "choices, splice": P(where) / seg,
    "dot, then a name": P("a") / T(t".{w}"),  # ".." is no name, whatever spells it
    "name, then a dot": P("a") / T(t"{w}."),
    "two strings": P("a") / T(t"{w}{Param('w2')}"),
    "repeated literal": T(t"{w}a{w}"),
}


def test_layouts():
    """Every path of up to four names, with every anchor, canonical or not."""
    names = ["a", "b", "a-b", "a-01", "1", "001", "-3", "..", ".", "", "a\x00", "é"]
    texts = ["/".join(p) for k in range(4) for p in itertools.product(names, repeat=k)]
    paths = [a + t for a in ("", "/", "//", "///") for t in texts]
    rng = random.Random(37)
    unread = []
    for name, expr in LAYOUTS.items():
        found = check(expr, rng.sample(paths, 900))
        assert found.fallback is None, (expr, found.fallback)
        if not any(found.matched()):
            unread.append(name)
    # Layouts that need related names, which a sample of the paths may not have.
    assert len(unread) < len(LAYOUTS) / 3, unread

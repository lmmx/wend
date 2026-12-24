"""`PathExpr.glob_pattern`: every path an expression renders matches its
pattern, under each reader of globs wend is used with. Expressions come from the
contract's term strategy (tests/contract_test.py)."""

import glob
import re
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath

import fsspec
import polars as pl
import pytest
from contract_test import build, envs, terms
from hypothesis import HealthCheck, assume, given, settings
from hypothesis import strategies as st

from wend import P, Param, Segment, SubPath, T
from wend.errors import NotStaticError, WendError


n, key, root = Param("n", type=int), Segment("key"), Param("root")
a, b = Param("a", type=str), Param("b", type=str)
SETTINGS = settings(
    max_examples=1500, deadline=None, suppress_health_check=[HealthCheck.too_slow]
)


@SETTINGS
@given(terms, envs, st.data())
def test_every_rendered_path_matches(term, env, data):
    try:
        e = build(term)
        path = e.render(env)
    except WendError, ValueError, TypeError:
        assume(False)
    names = sorted(e.param_names & env.keys())
    fixed = data.draw(st.sets(st.sampled_from(names)) if names else st.just(set()))
    try:
        pattern = e.glob_pattern({k: env[k] for k in fixed})
    except NotStaticError:
        assume(False)
    assert fnmatchcase(path, pattern)
    assert re.match(glob.translate(pattern, include_hidden=True), path)
    if path != ".":  # (pathlib reads no pattern from ".")
        assert PurePosixPath(path).full_match(pattern)


@pytest.mark.parametrize(
    ("e", "given_", "pattern"),
    [
        (key / T(t"chunks-{n:05d}.parquet"), {}, "*/chunks-*.parquet"),
        (key / T(t"chunks-{n:05d}.parquet"), {"n": 7}, "*/chunks-00007.parquet"),
        (P(root) / key / "x", {"root": "/data"}, "/data/*/x"),
        (P(root) / key, {"root": "/"}, "/*"),
        (P(root) / key, {"root": "."}, "*"),
        (P(root), {"root": "a"}, "a"),
        # Adjacent fields are one `*`: `**` would match any number of segments
        (P("d") / T(t"{a}{b}"), {}, "d/*"),
        (P("d") / T(t"{a}{b}") / "x", {}, "d/*/x"),
        (P("d") / T(t"{a}.{b}{n}"), {}, "d/*.*"),
        # Literal and bound wildcards match themselves
        (P("a[1]") / T(t"{n}?*"), {}, "a[[]1]/*[?][*]"),
        (P("d") / T(t"{a}{b}"), {"a": "**"}, "d/[*][*]*"),
        (P(root) / key, {"root": "[x]"}, "[[]x]/*"),
        (P("d") / SubPath("s") / key, {"s": "p/q"}, "d/p/q/*"),
        (P("d") / T(t"{n}.csv").with_suffix(".parquet"), {}, "d/*.parquet"),
    ],
)
def test_patterns(e, given_, pattern):
    assert e.glob_pattern(given_) == pattern


@pytest.mark.parametrize(
    ("e", "says"),
    [
        (P(root) / "x", "Bind 'root'"),
        (P(Param("root", default="d")) / "x", "does not apply defaults"),
        ((P(root) / "x").parent.parent, "depends on unbound"),
        (P("d") / SubPath("s") / "x", "Bind 's', a SubPath"),
    ],
)
def test_refused(e, says):
    with pytest.raises(NotStaticError, match=re.escape(says)):
        e.glob_pattern()


def test_readers_of_globs_find_what_glob_does(tmp_path):
    """pathlib, glob, fsspec and Polars list with the pattern what wend's own walk
    finds, below a directory whose name holds wildcards."""
    base = tmp_path / "v[1]*?"
    shard = P(root) / key / T(t"part-{n}.parquet")
    for k in ("en", "zh-hans", "[x]"):
        for i in (1, 10):
            f = shard.resolve(root=base, key=k, n=i)
            f.parent.mkdir(parents=True, exist_ok=True)
            pl.DataFrame({"at": [str(f)]}).write_parquet(f)
    # What the wildcards of the base would match, and a file of another depth
    for other in (tmp_path / "v1ab" / "en", base / "en" / "deeper"):
        other.mkdir(parents=True)
        pl.DataFrame({"at": ["no"]}).write_parquet(other / "part-1.parquet")
    pattern = shard.glob_pattern(root=base)
    want = sorted(m.path for m in shard.glob(root=base))
    assert len(want) == 6
    assert sorted(glob.glob(pattern)) == want
    relative = str(Path(pattern).relative_to("/"))
    assert sorted(map(str, Path("/").glob(relative))) == want
    assert sorted(fsspec.filesystem("file").glob(pattern)) == want
    assert sorted(pl.scan_parquet(pattern).collect()["at"]) == want

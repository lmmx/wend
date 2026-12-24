"""`match_columns`: ambiguity, fallback, threads, and Arrow in and out."""

from __future__ import annotations

import pathlib
import random
from string.templatelib import Interpolation, Template

import pytest
from parity_test import check, reference, rows, typed
from wend_native import match_columns

from wend import (
    AmbiguousMatchError,
    NotInvertibleError,
    P,
    Param,
    SubPath,
    T,
    Under,
)
from wend.conditions import Exists


root, w, v = Param("root"), Param("w", type=str), Param("v", type=str)
u, i, x = Param("u"), Param("i", type=int), Param("x", type=float)
SHARD = root / T(t"{w}-{i:05d}.bin")
PAIR = P("d") / T(t"{w}_{v}")  # d/a_b_c has two readings

BIG = [2**63 - 1, -(2**63), 2**63, -(2**63) - 1, 2**64, 10**30, -(10**30)]


# -- ambiguity --------------------------------------------------------------------


def test_ambiguous_paths_raise_as_match_does():
    with pytest.raises(AmbiguousMatchError) as native:
        match_columns(PAIR, ["d/a_b", "d/a_b_c", "d/p_q_r"])
    with pytest.raises(AmbiguousMatchError) as wend:
        PAIR.match("d/a_b_c")
    assert str(native.value) == str(wend.value)
    assert native.value.candidates == wend.value.candidates


def test_ambiguous_paths_skip_or_call_back():
    paths = ["d/a_b", "d/a_b_c", "x", "d/p_q_r"]
    skipped = match_columns(PAIR, paths, ambiguous="skip")
    assert skipped.fallback is None and skipped.referred == 2
    assert skipped.to_pydict() == {"w": ["a", *[None] * 3], "v": ["b", *[None] * 3]}
    errors = []
    match_columns(PAIR, paths, ambiguous=errors.append)
    assert [e.path for e in errors] == ["d/a_b_c", "d/p_q_r"]

    def stop(error):
        raise KeyError(error.path)

    with pytest.raises(KeyError, match="d/a_b_c"):
        match_columns(PAIR, paths, ambiguous=stop)


def test_a_repeated_parameter_can_settle_an_ambiguity():
    expr = P("d") / w / T(t"{w}_{v}")
    found = check(expr, ["d/a/a_b_c", "d/a_b/a_b_c", "d/c/a_b_c"])
    assert found.fallback is None and found.referred == 0
    assert found.to_pydict() == {"w": ["a", "a_b", None], "v": ["b_c", "c", None]}


# -- expressions without a plan ------------------------------------------------------

UNPLANNED = {
    "conversion !r": (T(t"{w!r}_{i}"), ["'a'_1", "a_1"]),
    "does not read int or str": (T(t"{x:.1f}"), ["1.5", "a"]),
    "untyped 05": (T(t"{u:05}"), ["00012", "ab000", "abcdef"]),
    'spec "c" is not read natively on an int': (T(t"a{i:c}"), ["ab", "a"]),
    "in its format spec": (T(t"a{i}/{w:>{i}}"), ["a3/  a", "a3/abc"]),
    "Under": (
        (P("/") / SubPath("s")).requires(Under(P("/b"))),
        ["a", "/b", "/b/a", "/b/../a"],
    ),
    "are not all str": (P("a") / Param("c", choices={1, "b"}), ["a/1", "a/b"]),
    "are not all int": (
        T(t"a{Param('c', type=int, choices={True, 2})}"),
        ["a1", "a2", "aTrue"],
    ),
    "64-bit": (T(t"a{Param('c', type=int, choices={2**64})}"), [f"a{2**64}", "a1"]),
    "may cut": (T(t"{Param('c', choices={'abc', 'xyz'}):.2}"), ["ab", "abc", "xy"]),
    "canonical": (P("a") / SubPath("s", choices={"a//b", "c"}), ["a/a/b", "a/c"]),
    "two types": (T(t"{Param('q')}_{Param('q'):+d}"), ["1_+1", "a_+1"]),
    "is declared": (P(i) / "a", ["1/a", "b/a"]),
    "not valid Unicode": (P("a\udcff") / w, ["a\udcff/b", "a/b"]),
    "text is not valid Unicode": (P("a") / T(t"\udcff{w}"), ["a/\udcffb", "a/b"]),
    "literal text is not valid Unicode": (P("/\udcff") / "a", ["/\udcff/a", "/a"]),
}


@pytest.mark.parametrize("reason", UNPLANNED)
def test_an_expression_without_a_plan_is_matched_by_wend(reason):
    expr, paths = UNPLANNED[reason]
    found = check(expr, paths)
    if reason == "untyped 05":
        reason = "does not read int or str"
    elif reason == "Under":
        reason = "Under conditions"
    assert reason in found.fallback
    assert found.referred == len(found) and "fallback" in repr(found)
    # An int is never read from the head, nor a value as two types at once.
    assert any(found.matched()) or reason in ("is declared", "two types")
    with pytest.raises(TypeError, match=r"to_pydict\(\) has the values"):
        found.__arrow_c_stream__()


def test_too_many_fields_have_no_plan():
    """The search nests once per field, so plans are bounded, and the stack with them."""
    expr = P("a")
    for k in range(257):
        expr = expr / Param(f"p{k}")
    found = check(expr, ["a/" + "/".join("b" * 257), "a"])
    assert "more than 256 fields" in found.fallback
    deep = T(Template(*(Interpolation(w, "w", None, "") for _ in range(256))))
    assert check(deep, ["a" * 255, "a"], threads=1).fallback is None


def test_a_deferred_head_raises_as_match_does():
    expr = P(root).parent / "a"
    with pytest.raises(NotInvertibleError) as wend:
        expr.match("b/a")
    with pytest.raises(NotInvertibleError) as native:
        match_columns(expr, ["b/a"])
    assert str(native.value) == str(wend.value)


def test_other_conditions_do_not_need_the_fallback():
    expr = SHARD.requires(Exists)
    assert check(expr, ["/a/b-00001.bin"]).fallback is None


# -- paths that a plan cannot decide ---------------------------------------------------


@pytest.mark.parametrize("spec", ["", "d", "05d", "x", "#b", "+,", "_<40", "=+30d"])
@pytest.mark.parametrize("conversion", [None, "s"])
def test_integers_beyond_64_bits(spec, conversion):
    try:
        expr = T(Template("k", Interpolation(i, "i", conversion, spec), ".t"))
        paths = [expr.render(i=n) for n in [*BIG, 5]]
    except ValueError:
        pytest.skip("not a spec of str")
    found = check(expr, paths)
    assert found.fallback is None
    assert found.matched() == [True] * 8
    assert found.to_pydict()["i"] == [*BIG, 5]
    assert found.referred >= 5  # never an answer of the plan's
    with pytest.raises(OverflowError, match="Row 2 has a value"):
        found.__arrow_c_stream__()
    check(expr, [p.replace("9", "8", 1) for p in paths])


def test_a_large_number_elsewhere_is_not_a_reading():
    """A literal of many digits, or a name beside the field, does not make a row unheld."""
    digits = "9" * 30
    assert check(P(digits) / T(t"{i:d}"), [f"{digits}/7"]).referred == 0
    found = check(P("a") / T(t"{i:03d}"), [f"a/{digits}", f"a/0{digits}", "a/001"])
    assert found.matched() == [True, False, True]


def test_paths_that_are_not_plain_strings():
    expr = root / T(t"{w}.txt")
    paths = [
        "/a/b.txt",
        pathlib.PurePosixPath("/a/c.txt"),
        pathlib.Path("d.txt"),
        "/a/\udcff.txt",  # a file name that is not UTF-8, as os.listdir gives it
        "/\udcff/e.txt",
        "/a/é.txt",
        "/a/\x00.txt",
        "",
    ]
    found = check(expr, paths)
    assert found.fallback is None and found.referred == 4
    assert found.to_pydict()["w"][3] == "\udcff"
    with pytest.raises(OverflowError, match="Row 3"):
        found.__arrow_c_stream__()


@pytest.mark.parametrize("bad", [None, 3, b"a/b.txt", 1.5, ["a"]])
def test_what_is_not_a_path_raises_as_match_does(bad):
    expr = root / T(t"{w}.txt")
    with pytest.raises(Exception) as wend:
        expr.match(bad)
    with pytest.raises(type(wend.value)) as native:
        match_columns(expr, ["a/b.txt", bad])
    assert str(native.value) == str(wend.value)


def test_arguments():
    with pytest.raises(TypeError, match="not one str"):
        match_columns(SHARD, "/a/b-00001.bin")
    with pytest.raises(TypeError, match="takes a PathExpr, not str"):
        match_columns("a", ["a"])
    with pytest.raises(TypeError, match="takes a PathExpr"):
        match_columns(P("a") | P("b"), ["a"])
    with pytest.raises(ValueError, match="threads"):
        match_columns(SHARD, [], threads=0)
    with pytest.raises(ValueError, match="ambiguous must be"):
        match_columns(SHARD, [], ambiguous="first")


def test_iterables_and_empty_input():
    assert rows(match_columns(SHARD, (f"r/a-0000{k}.bin" for k in range(3)))) == [
        typed({"root": "r", "w": "a", "i": k}) for k in range(3)
    ]
    empty = match_columns(SHARD, [])
    assert len(empty) == 0 and empty.to_pydict() == {"root": [], "w": [], "i": []}


def test_an_expression_without_parameters():
    found = check(P("/a") / "b", ["/a/b", "/a//b/.", "/a", "//a/b"])
    assert found.matched() == [True, True, False, False]
    assert found.to_pydict() == {}


def test_a_list_changed_by_the_callback():
    """The callback is Python, and may drop the last reference to paths still unread."""
    paths = ["d/a_b_c", *(f"d/x{k}_y{k}" for k in range(50))]

    def clear(error):
        paths.clear()

    found = match_columns(PAIR, paths, ambiguous=clear)
    assert found.to_pydict()["v"] == [None, *(f"y{k}" for k in range(50))]


# -- threads --------------------------------------------------------------------------


def shards(n: int) -> list[str]:
    return [f"/data/run{k % 7}/part-{k:05d}.bin" for k in range(n)]


@pytest.mark.parametrize("n", [8191, 8192, 8193, 16384, 16385, 40000])
def test_threads_give_the_rows_in_order(n):
    paths = shards(n)
    one = match_columns(SHARD, paths, threads=1)
    assert one.to_pydict()["i"] == list(range(n))
    for threads in (2, 3, 16):
        many = match_columns(SHARD, paths, threads=threads)
        assert many.to_pydict() == one.to_pydict()
        assert many.matched() == one.matched() == [True] * n


def test_threads_refer_the_same_paths_in_order():
    rng = random.Random(37)
    paths = [f"d/x{k}_y" for k in range(40000)]
    odd = sorted(rng.sample(range(40000), 9))
    for k in odd:
        paths[k] = f"d/a_b_{k}"
    paths[20000] = pathlib.PurePosixPath("d/p_q")
    for threads in (1, 4):
        errors = []
        found = match_columns(PAIR, paths, ambiguous=errors.append, threads=threads)
        assert [e.path for e in errors] == [paths[k] for k in odd if k != 20000]
        assert found.matched() == [k not in odd or k == 20000 for k in range(40000)]
        assert found.to_pydict()["w"][20000] == "p"
        assert found.referred == len(set(odd) | {20000})
        with pytest.raises(AmbiguousMatchError) as first:
            match_columns(PAIR, paths, threads=threads)
        assert first.value.path == errors[0].path


def test_threads_keep_values_no_column_holds():
    paths = shards(30000)
    paths[25000] = f"/data/part-{2**70}.bin"
    found = match_columns(SHARD, paths, threads=4)
    assert found.to_pydict()["i"][25000] == 2**70
    with pytest.raises(OverflowError, match="Row 25000"):
        found.__arrow_c_stream__()


# -- Arrow --------------------------------------------------------------------------------

PATHS = ["/a/b-00001.bin", "/a/x", "é/日-00020.bin", "", "//n/-00000.bin"]


def test_polars_in_and_out():
    pl = pytest.importorskip("polars")
    found = match_columns(SHARD, pl.Series(PATHS))
    assert found.to_pydict() == check(SHARD, PATHS).to_pydict()
    frame = pl.DataFrame(found)
    assert frame.schema == {"root": pl.String, "w": pl.String, "i": pl.Int64}
    assert frame.to_dict(as_series=False) == found.to_pydict()
    assert pl.DataFrame(match_columns(SHARD, pl.Series([], dtype=pl.String))).shape == (
        0,
        3,
    )
    chunked = pl.concat([pl.Series(PATHS), pl.Series(PATHS[:2])], rechunk=False)
    assert chunked.n_chunks() == 2
    assert len(match_columns(SHARD, chunked)) == 7
    big = pl.DataFrame(match_columns(SHARD, pl.Series(shards(30000)), threads=4))
    assert big["i"].to_list() == list(range(30000))


@pytest.mark.parametrize("kind", ["string", "large_string", "string_view"])
def test_pyarrow_in_and_out(kind):
    pa = pytest.importorskip("pyarrow")
    column = pa.array(PATHS, getattr(pa, kind)())
    want = check(SHARD, PATHS).to_pydict()
    for paths in (
        column,
        column[1:4],
        pa.chunked_array([column, column[:0], column[2:]]),
    ):
        found = match_columns(SHARD, paths)
        table = pa.table(found)
        table.validate(full=True)
        assert table.to_pydict() == found.to_pydict()
        assert table.schema.types == [pa.large_string(), pa.large_string(), pa.int64()]
        texts = paths.to_pylist()
        assert rows(found) == [(reference(SHARD, p) or [None])[0] for p in texts]
    assert pa.schema(match_columns(SHARD, column)).names == list(want)


def test_arrow_paths_reach_the_fallback_and_the_reference():
    pa = pytest.importorskip("pyarrow")
    found = match_columns(T(t"{x:.1f}"), pa.array(["1.5", "b"]))
    assert found.fallback is not None and found.to_pydict() == {"x": [1.5, None]}
    found = match_columns(PAIR, pa.array(["d/a_b_c", "d/a_b"]), ambiguous="skip")
    assert found.referred == 1 and found.matched() == [False, True]


def test_arrow_nulls_and_other_types_are_refused():
    pa = pytest.importorskip("pyarrow")
    with pytest.raises(TypeError, match="row 1 is null"):
        match_columns(SHARD, pa.array(["a", None]))
    for wrong in (pa.array([1, 2]), pa.array([b"a"]), pa.table({"p": ["a"]})):
        with pytest.raises(TypeError, match="paths must be strings"):
            match_columns(SHARD, wrong)


def test_a_result_can_be_exported_twice():
    pa = pytest.importorskip("pyarrow")
    found = match_columns(SHARD, PATHS)
    assert pa.table(found).equals(pa.table(found))

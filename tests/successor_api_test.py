"""Tests for the non-breaking UX fixes, experimental successor API, and taxi demo."""

from __future__ import annotations

import math
import sys
from pathlib import Path

import pytest

import wend
from wend import (
    Absent,
    Dir,
    Exists,
    File,
    InvalidBindingError,
    P,
    Param,
    Readable,
    Step,
    T,
    WendWarning,
    Writable,
)
from wend._experimental.successor import (
    History,
    Produced,
    Runs,
    UnsettledError,
)
from wend._params import _show_choices
from wend.schema import Problem, Tree


_ROOT = str(Path(__file__).resolve().parent.parent)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from experiments.successor_demos.taxi import baseline, wend_061, wend_successor  # noqa: E402
from experiments.successor_demos.taxi.fixtures import (  # noqa: E402
    EXPECTED_MONTHLY,
    MONTHS,
    write_raw_tree,
)


# -- Gap #6: numeric sorting of choices ----------------------------------------


def test_numeric_choices_sorted_numerically() -> None:
    month = Param("month", type=int, choices=range(1, 13))
    e = P("m") / T(t"{month:02d}.parquet")
    with pytest.raises(InvalidBindingError) as exc:
        e.render(month=13)
    assert "{1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12}" in str(exc.value)


def test_show_choices_handles_mixed_bool_and_nan() -> None:
    assert _show_choices(frozenset({10, 2, 1})) == "{1, 2, 10}"
    mixed = _show_choices(frozenset({10, 2, "b", "a"}))
    assert mixed == "{2, 10, 'a', 'b'}"
    with_nan = _show_choices(frozenset({float("nan"), 2.0, 1.0}))
    assert with_nan.startswith("{1.0, 2.0, ")
    bools_and_ints = _show_choices(frozenset({False, 2}))
    assert bools_and_ints == "{False, 2}"
    assert math.isnan(float("nan"))


def test_tree_source_sorts_numeric_choices() -> None:
    month = Param("month", type=int, choices=range(1, 13))

    class Months(Tree):
        item = File(T(t"m={month:02d}.parquet"), many=True)

    src = Months.source()
    assert "choices=[1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12]" in src


# -- Gap #3: Tree.lenses(new_root) ---------------------------------------------


def test_tree_lenses_maps_and_preserves_bindings(tmp_path: Path) -> None:
    service = Param("service", choices={"green", "yellow"})
    year = Param("year", type=int)

    class Demo(Tree):
        data = File(P(service) / T(t"{year:04d}.parquet"), many=True)
        index = File("index.json")

    old_root = tmp_path / "old"
    new_root = tmp_path / "new"
    tree = Demo(old_root, service="green")
    lenses = tree.lenses(new_root)
    assert list(lenses) == ["data", "index"]
    src = old_root / "green" / "2024.parquet"
    dst = lenses["data"](src)
    assert dst == new_root / "green" / "2024.parquet"
    assert lenses["data"].backward(dst) == src

    subset = tree.lenses(new_root, entries=("index",))
    assert list(subset) == ["index"]
    with pytest.raises(KeyError):
        tree.lenses(new_root, entries=("nope",))

    # Works on symbolic roots too.
    sym = Demo(Param("root"))
    sym_lenses = sym.lenses(Param("archive"))
    assert sym_lenses["data"].source.pattern == "{root}/{service}/{year:04d}.parquet"
    assert sym_lenses["data"].target.pattern == "{archive}/{service}/{year:04d}.parquet"


# -- Gap #4 & #5: structured Problem & inspect_stray ---------------------------


def test_problem_carries_expr_and_bindings_without_breaking_equality_or_hash(
    tmp_path: Path,
) -> None:
    month = Param("month", type=int, choices=range(1, 13))
    part = Param("part", type=int)

    class Layout(Tree):
        mdir = Dir(P("m") / T(t"month={month:02d}"), many=True)
        file = File(mdir / T(t"part-{part:02d}.parquet"), many=True)

    d = tmp_path / "m" / "month=01"
    d.mkdir(parents=True)
    rep = Layout(tmp_path).validate()
    missing = rep.of("missing")
    assert len(missing) == 1
    p = missing[0]
    assert p.entry == "file"
    assert p.expr is not None
    assert p.bindings is not None
    assert dict(p.bindings) == {"month": 1}
    assert p.expr.render({**p.bindings, "part": 3}) == str(d / "part-03.parquet")

    # Backwards-compatible equality, hashing, and repr.
    plain = Problem(p.kind, p.path, p.entry, p.detail)
    assert p == plain
    assert hash(p) == hash(plain)
    assert len({p, plain}) == 1
    assert repr(p) == repr(plain)


def test_validate_inspect_stray_optional(tmp_path: Path) -> None:
    write_raw_tree(tmp_path, ("green",))
    valid_dir = tmp_path / "trips" / "service=green" / "year=2024" / "month=01"
    valid_dir.mkdir(parents=True)
    (valid_dir / "from-2024-01.parquet").write_bytes(b"")
    stray = tmp_path / "trips" / "service=green" / "year=2024" / "month=1"
    stray.mkdir(parents=True)
    (stray / "from-2024-01.parquet").write_bytes(b"")

    default_rep = wend_061.Lake(tmp_path).validate()
    assert [p.kind for p in default_rep.problems] == ["extra"]

    deep_rep = wend_061.Lake(tmp_path).validate(inspect_stray=True)
    assert [p.kind for p in deep_rep.problems] == ["extra", "misfiled"]
    mis = deep_rep.of("misfiled")[0]
    assert mis.entry == "trips"
    assert mis.bindings is not None
    assert dict(mis.bindings) == {"file_year": 2024, "file_month": 1}


# -- Successor API: Crossings.__bool__, resting_on, withdrawal -----------------


def test_crossings_and_standing_refuse_bool(tmp_path: Path) -> None:
    k = Param("k", type=int)
    src = (P(tmp_path) / "in" / T(t"{k}.txt")).requires(File, Exists, Readable)
    dst = (P(tmp_path) / "out" / T(t"{k}.txt")).ensures(File, Exists)
    runs = Runs(Step(src=src, dst=dst), key=("k",))

    c = runs.crossings()
    assert c.apart is True
    with pytest.raises(TypeError, match="apart"):
        bool(c)

    (tmp_path / "in").mkdir()
    (tmp_path / "in" / "1.txt").write_text("hi")
    history = History()
    with runs.enter(k=1, history=history) as run:
        out = run[dst].path
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("HI")

    standing = history.since(run.receipt)
    assert standing.stands is True
    with pytest.raises(TypeError, match="stands"):
        bool(standing)


def test_resting_on_checks_atomically_and_withdraws_on_stale(tmp_path: Path) -> None:
    k = Param("k", type=int)
    src = (P(tmp_path) / "in" / T(t"{k}.txt")).requires(File, Exists, Readable)
    dst = (P(tmp_path) / "out" / T(t"{k}.txt")).ensures(File, Exists)
    gone = (P(tmp_path) / "in" / T(t"{k}.txt")).ensures(Absent)
    build = Runs(Step(src=src, dst=dst), key=("k",))
    purge = Runs(Step(old=gone), key=("k",))

    in_file = tmp_path / "in" / "1.txt"
    in_file.parent.mkdir()
    in_file.write_text("v1")
    history = History()
    with build.enter(k=1, history=history) as r1:
        r1[dst].path.parent.mkdir(parents=True, exist_ok=True)
        r1[dst].path.write_text("out1")
    whole = history.gather(build, dst, of=[{"k": 1}])
    assert isinstance(whole.outcomes[0], Produced)

    # Wrong type rejected before entering.
    with pytest.raises(TypeError, match="resting_on"):
        with purge.enter(k=1, history=history, resting_on=("bad",)):  # type: ignore[arg-type]
            pass

    # Receipt from another history rejected and withdrawn.
    other = History()
    with pytest.raises(UnsettledError, match="not of this history"):
        with purge.enter(k=1, history=other, resting_on=(whole,)):
            pass

    # Stale receipt rejected and withdrawn (leaving earlier run unaffected).
    rewrite = Runs(Step(target=(P(tmp_path) / "out" / T(t"{k}.txt")).ensures(File, Exists)), key=("k",))
    with rewrite.enter(k=1, history=history) as rw:
        rw.runs.step.paths["target"].render(k=1)
        (tmp_path / "out" / "1.txt").write_text("out2")
    with pytest.raises(UnsettledError, match="no longer stands"):
        with purge.enter(k=1, history=history, resting_on=(r1.receipt,)):
            raise AssertionError("body must not execute")
    # Still runnable using fresh receipt, and self-doubt on `src` is ignored.
    with purge.enter(k=1, history=history, resting_on=(rw.receipt,)) as p_run:
        p_run[gone].path.unlink()
    assert p_run.state == "sealed"


def test_identity_keeps_distinct_python_types_apart(tmp_path: Path) -> None:
    ks = Param("ks")
    dst = (P(tmp_path) / T(t"{ks}.csv")).ensures(File, Exists)
    runs = Runs(Step(dst=dst), key=("ks",))
    history = History()

    with runs.enter(ks=1.0, history=history) as r_float:
        r_float[dst].path.write_text("float")
    with runs.enter(ks="1", history=history) as r_str:
        r_str[dst].path.write_text("str")

    # Entering ks="1" must not overwrite ks=1.0 in _latest.
    w_float = history.gather(runs, dst, of=[{"ks": 1.0}])
    assert w_float.outcomes[0].path.name == "1.0.csv"
    # Asking for ks=1 (int) must NOT return ks="1" (str).
    with pytest.raises(UnsettledError, match="not entered"):
        history.gather(runs, dst, of=[{"ks": 1}])
    # Asking for ks=True must NOT return ks="1" or ks=1.0.
    with pytest.raises(UnsettledError, match="not entered"):
        history.gather(runs, dst, of=[{"ks": True}])


def test_history_since_ports_filter(tmp_path: Path) -> None:
    a = (P(tmp_path) / "a.txt").ensures(File, Exists)
    b = (P(tmp_path) / "b.txt").ensures(File, Exists)
    both = Runs(Step(a=a, b=b), key=())
    touch_b = Runs(Step(b=b), key=())
    history = History()

    with both.enter(history=history) as r1:
        r1[a].path.write_text("a1")
        r1[b].path.write_text("b1")
    with touch_b.enter(history=history) as r2:
        r2[b].path.write_text("b2")

    assert not history.since(r1.receipt).stands
    assert history.since(r1.receipt, ports=(a,)).stands
    st_b = history.since(r1.receipt, ports=("b",))
    assert not st_b.stands
    assert st_b.doubts[0].port == "b"
    assert st_b.doubts[0].by_port == "b"
    assert not hasattr(st_b.doubts[0], "path")
    with pytest.raises(KeyError):
        history.since(r1.receipt, ports=("unknown",))


def test_leading_double_slash_touch_detection(tmp_path: Path) -> None:
    target = tmp_path / "x.txt"
    norm = (P(str(target))).ensures(File, Exists)
    dslashed = (P("/" + str(target))).ensures(File, Exists)
    w1 = Runs(Step(out=norm), key=())
    w2 = Runs(Step(over=dslashed), key=())
    history = History()

    with w1.enter(history=history) as r1:
        r1[norm].path.write_text("v1")
    with w2.enter(history=history) as r2:
        r2[dslashed].path.write_text("v2")

    st = history.since(r1.receipt)
    assert not st.stands
    assert st.doubts[0].port == "out"
    assert st.doubts[0].by_port == "over"


def test_scoped_r7_shared_append_only_manifest(tmp_path: Path) -> None:
    k = Param("k", type=int)
    pk = (P(tmp_path) / "pk" / T(t"k{k}.csv")).ensures(File, Exists)
    manifest_path = tmp_path / "manifest.jsonl"
    manifest_path.write_text("")
    manifest_w = P(str(manifest_path)).requires(Exists, Writable).ensures(File, Exists)
    manifest_rw = (
        P(str(manifest_path)).requires(Exists, Readable, Writable).ensures(File, Exists)
    )

    # Disjoint per-key `makes` output is NOT poisoned by a non-Readable Writable manifest.
    emit = Runs(Step(pk=pk, manifest=manifest_w), key=("k",))
    h1 = History()
    for i in (1, 2):
        with emit.enter(k=i, history=h1) as run:
            p = run[pk].path
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(f"row-{i}\n")
            with run[manifest_w].path.open("a") as fh:
                fh.write(f"k={i}\n")
    whole_pk = h1.gather(emit, pk, of=[{"k": 1}, {"k": 2}])
    assert len(whole_pk.outcomes) == 2
    assert whole_pk.port == "pk"

    # resting_on=(whole_pk,) checks {pk, *_inputs()} — disjoint manifest does NOT block it.
    downstream = Runs(Step(marker=(P(tmp_path) / "done.flag").ensures(File, Exists)), key=())
    with downstream.enter(history=h1, resting_on=(whole_pk,)) as d_run:
        d_run.runs.step.paths["marker"].render()
        (tmp_path / "done.flag").write_text("ok")
    assert d_run.state == "sealed"

    # A bare Receipt has no single gathered port, so resting_on=(receipt,) still checks manifest.
    r1 = whole_pk.receipts[0]
    with pytest.raises(UnsettledError, match="manifest"):
        with downstream.enter(history=h1, resting_on=(r1,)):
            raise AssertionError("body must not run")

    # Gathering the non-`makes` manifest itself STILL fails (modified by k=2).
    with pytest.raises(UnsettledError):
        h1.gather(emit, manifest_w, of=[{"k": 1}, {"k": 2}])

    # Declaring Readable on the manifest STILL poisons gather(pk).
    emit_rw = Runs(Step(pk=pk, manifest=manifest_rw), key=("k",))
    h2 = History()
    for i in (1, 2):
        with emit_rw.enter(k=i, history=h2) as run:
            p = run[pk].path
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(f"row-{i}\n")
            with run[manifest_rw].path.open("a") as fh:
                fh.write(f"k={i}\n")
    with pytest.raises(UnsettledError):
        h2.gather(emit_rw, pk, of=[{"k": 1}, {"k": 2}])


def test_head_param_in_key_warns(tmp_path: Path) -> None:
    work = Param("work")
    chunk = Param("chunk", type=int)
    p = (P(work) / T(t"chunk_{chunk}.parquet")).ensures(File, Exists)

    with pytest.warns(WendWarning, match="disables owns"):
        r_bad = Runs(Step(out=p), key=("work", "chunk"))
    assert not r_bad.owns("out")

    import warnings as _warnings

    with _warnings.catch_warnings():
        _warnings.simplefilter("error", WendWarning)
        r_ok = Runs(Step(out=p), key=("chunk",))
    assert r_ok.owns("out")


def test_resting_on_withdrawal_restores_latest(tmp_path: Path) -> None:
    k = Param("k", type=int)
    src = (P(tmp_path) / "in" / T(t"{k}.txt")).requires(File, Exists, Readable)
    dst = (P(tmp_path) / "out" / T(t"{k}.txt")).ensures(File, Exists)
    build = Runs(Step(src=src, dst=dst), key=("k",))
    (tmp_path / "in").mkdir()
    (tmp_path / "in" / "1.txt").write_text("a")
    (tmp_path / "in" / "2.txt").write_text("b")

    h = History()
    with build.enter(k=1, history=h) as r1:
        r1[dst].path.parent.mkdir(parents=True, exist_ok=True)
        r1[dst].path.write_text("1")

    # Cross-history receipt withdraws r_bad cleanly before body runs.
    other = History()
    with pytest.raises(UnsettledError, match="not of this history"):
        with build.enter(k=2, history=other, resting_on=(r1.receipt,)):
            raise AssertionError("body must not run")
    # Verify k=2 was withdrawn (gather reports not entered).
    with pytest.raises(UnsettledError, match="not entered"):
        other.gather(build, dst, of=[{"k": 2}])


# -- Offline synthetic taxi demo parity ----------------------------------------


def test_taxi_demo_parity_and_fixed_name_loss(tmp_path: Path) -> None:
    services = ("green",)
    roots = {name: tmp_path / name for name in ("fixed", "baseline", "w061", "succ")}
    for r in roots.values():
        write_raw_tree(r, services)

    fixed = baseline.run_pipeline(roots["fixed"], services, MONTHS, fixed_name=True)
    assert fixed[("green", 2024, 1)] == 6  # silently lost 56,549 rows

    base = baseline.run_pipeline(roots["baseline"], services, MONTHS)
    w061 = wend_061.run_pipeline(roots["w061"], services, MONTHS)
    succ, history = wend_successor.run_pipeline(roots["succ"], services, MONTHS)

    assert base == EXPECTED_MONTHLY
    assert w061 == EXPECTED_MONTHLY
    assert succ == EXPECTED_MONTHLY

    # File tree parity across all three correct implementations.
    def rel_parquets(root: Path) -> set[str]:
        return {p.relative_to(root).as_posix() for p in root.rglob("*.parquet")}

    assert rel_parquets(roots["baseline"]) == rel_parquets(roots["w061"])
    assert rel_parquets(roots["w061"]) == rel_parquets(roots["succ"])

    # Static checks match expected hazards/conflicts.
    naive_graph = wend_061.plan(
        tmp_path / "naive_plan", services, MONTHS, partition_step=wend_061.partition_naive
    )
    good_graph = wend_061.plan(tmp_path / "good_plan", services, MONTHS)
    assert len(naive_graph.conflicts) == 6
    assert len(good_graph.conflicts) == 0

    checks = wend_successor.static_check()
    assert checks["partition_self"].apart
    assert checks["compact_self"].apart
    assert checks["purge_self"].apart
    assert checks["partition_retry"].apart
    assert checks["compact_retry"].apart
    assert checks["purge_retry"].apart
    assert not checks["partition_compact"].apart
    assert not checks["partition_purge"].apart

    # Tree.lenses() move pairs round-trip.
    archive = tmp_path / "archive"
    pairs = wend_061.move_pairs(roots["w061"], archive)
    assert len(pairs) == len(rel_parquets(roots["w061"]))
    assert all(dst.is_relative_to(archive) for _, dst in pairs)

    # Confirm experimental names did not leak into public wend.__all__.
    assert "Runs" not in wend.__all__
    assert "History" not in wend.__all__
    assert history is not None

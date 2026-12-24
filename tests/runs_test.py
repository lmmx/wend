"""Runs of one step (docs/journal/2026-12-24-runs.md): `wend._experimental.runs`."""

import functools
import itertools
import operator

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from wend import (
    Absent,
    Creatable,
    Exists,
    File,
    Listable,
    MissingBindingError,
    MissingPathError,
    P,
    Param,
    PathExistsError,
    Readable,
    Segment,
    Step,
    SubPath,
    T,
    Under,
)
from wend._experimental.runs import Runs, differ, kinds, relate_runs
from wend.effects import EffectGraph
from wend.lineage import Ledger


root = Param("root")
MONTH = {"type": int, "choices": range(1, 13)}
of, month = Param("of", **MONTH), Param("month", **MONTH)
of_year, year = Param("of_year", type=int), Param("year", type=int)
a, b = Param("a"), Param("b")
n = Param("n", type=int)
R = P(root)

raw = R / "raw" / T(t"{of_year:04d}-{of:02d}.csv")
month_dir = R / "trips" / T(t"year={year:04d}") / T(t"month={month:02d}")
split = Step(
    src=raw.requires(File, Exists, Readable),
    out=(month_dir / T(t"from-{of_year:04d}-{of:02d}.csv")).ensures(File, Exists),
)
naive = Step(
    src=split.paths["src"], out=(month_dir / "part-0.csv").ensures(File, Exists)
)
merge = Step(
    src=month_dir.requires(Listable),
    out=(R / "monthly" / T(t"{year:04d}-{month:02d}.csv")).ensures(File, Exists),
)
purge = Step(old=raw.ensures(Absent))
KEY, OPEN = ("of_year", "of"), ("year", "month")


def same(e, *distinct, f=None, shared=("root",)):
    return relate_runs(e, e if f is None else f, shared=shared, distinct=distinct).same


# -- relate_runs -----------------------------------------------------------------


def test_a_name_that_carries_the_key_never_collides():
    out = split.paths["out"]
    assert relate_runs(out, out, shared=["root"], distinct=KEY).kind == "disjoint"
    # without `distinct` a run is compared with itself too
    assert relate_runs(out, out, shared=["root"]).same == "sometimes"
    # each run writes its own names whatever the root is, but only names
    assert same(out, *KEY, shared=()) == "never"
    # half the key is not enough: two years' files of one month
    half = month_dir / T(t"from-{of:02d}.csv")
    r = relate_runs(half, half, shared=["root"], distinct=KEY)
    (ex,) = r.examples
    assert r.same == "sometimes" and ex.a_path == ex.b_path
    assert ex.a_bindings["of_year"] != ex.b_bindings["of_year"]


@pytest.mark.parametrize(
    "e, distinct, want",
    [
        (R / T(t"{a}.csv"), ["a"], "never"),
        (R / a / b, ["a", "b"], "never"),
        # a delimiter the values may hold: x-y + z and x + y-z
        (R / T(t"{a}-{b}.csv"), ["a", "b"], "sometimes"),
        # unless one of them is read elsewhere, and so cancels
        (R / a / T(t"{a}-{b}.csv"), ["a", "b"], "never"),
        (R / T(t"{n:04d}-{b}.csv"), ["n", "b"], "never"),
        (R / T(t"{n}-{b}.csv"), ["n", "b"], "never"),
        # texts that lose part of the value
        (R / T(t"{a:.3}.csv"), ["a"], "sometimes"),
        (R / T(t"{n:0<4d}.csv"), ["n"], "sometimes"),  # 1 and 10
        # a key the path does not hold
        (R / "part-0.csv", ["a"], "always"),
        (R / T(t"{b}.csv"), ["a"], "sometimes"),
        # choices decide where a field ends
        (
            R / T(t"{Param('x', choices={'p', 'p-q'})}-{b}"),
            ["x", "b"],
            "sometimes",
        ),
        (R / T(t"{Param('x', choices={'p', 'q'})}-{b}"), ["x", "b"], "never"),
        # read from the end, past a part of any length
        (R / SubPath("s") / T(t"{a}.csv"), ["a"], "never"),
        (R / a / SubPath("s") / "x", ["a"], "never"),
    ],
)
def test_whether_two_runs_may_write_one_path(e, distinct, want):
    assert same(e, *distinct) == want


def test_what_is_not_read_is_unknown_not_never():
    # The key may hold what the SubPath does: a real collision, not found.
    e = R / SubPath("s") / a / SubPath("t") / "x"
    assert same(e, "a") in ("unknown", "sometimes")
    # a deferred name is not read back
    assert same((R / T(t"{a}.csv")).with_suffix(".txt"), "a") != "never"


def test_two_ports_are_read_side_by_side():
    x, y = R / T(t"{a}.csv"), R / T(t"{b}.csv")
    # b's text says nothing of a
    assert same(x, "a", f=y) == "sometimes"
    assert same(x, "a", f=R / T(t"{a}.csv")) == "never"
    # one name declared apart is not one key
    assert same(x, "a", f=R / T(t"{Param('a', type=int)}.csv")) != "never"


def test_one_use_may_cover_more_than_the_other():
    x, y = R / T(t"{a}-1"), R / T(t"{a}")
    assert same(x, "a", f=y) == same(y, "a", f=x) == "sometimes"  # x and x-1


def test_places_count_from_the_start_only_after_a_shared_head():
    e = R / a / SubPath("s") / "x"
    assert same(e, "a") == "never"
    # /d + x + y and /d/x + y + nothing
    assert same(e, "a", shared=()) != "never"


def test_a_bool_is_an_int():
    x, y = R / T(t"{n}-{b}"), R / T(t"Tru{b}-{n}")
    assert x.render(root="r", n=True, b="1") == y.render(root="r", n=1, b="e")
    assert same(x, "b", f=y) != "never"


def test_a_name_is_shared_or_distinct():
    with pytest.raises(ValueError, match="both shared and distinct"):
        relate_runs(R / a, R / a, shared=["a"], distinct=["a"])
    assert not differ(1, "1") and not differ(1, True) and differ(1, 2)


VALUES = {
    "root": ["/d", ".", "/d/x"],
    "a": ["x", "y", "x-y", "y-x", "x.y", "1", "aaaa", "aaab", "-"],
    "b": ["x", "y", "x-y", "y-x", "-x", "2", "aaaa"],
    "n": [0, 1, 10, 100, -1, 12, True],
    "c": ["p", "p-q", "q"],
    "s": [".", "x", "x/y", "p/x-y"],
}
choice = Segment("c", choices=VALUES["c"])
FIELDS = [
    *(t"{a}", t"{b}", t"{n}", t"{choice}", t"{n:03d}", t"{n:0<3d}"),
    *(t"{a:.2}", t"{a!r}", t"{choice:_<3}", t"{n:x}", t"{a:>3}"),
    *(t"-", t"x", t".", t"_", t"1"),
]
texts = st.lists(st.sampled_from(FIELDS), min_size=1, max_size=4)


@st.composite
def paths(draw):
    e = R
    for kind in draw(st.lists(st.sampled_from("tttps"), min_size=1, max_size=3)):
        if kind == "s":
            e = e / SubPath("s")
        elif kind == "p":
            e = e / draw(st.sampled_from([a, b, choice]))
        else:
            e = e / T(functools.reduce(operator.add, draw(texts), t"k"))
    if draw(st.integers(0, 5)) == 0:
        e = e.with_suffix(".z")
    return e


def renders(e, extra):
    """(bindings, path) of ``e`` under every pooled binding, up to a limit."""
    names = sorted(e.param_names | extra)
    for vs in itertools.islice(itertools.product(*(VALUES[k] for k in names)), 700):
        env = dict(zip(names, vs, strict=True))
        try:
            yield env, e.render(env)
        except Exception:
            pass


@settings(max_examples=400, deadline=None)
@given(paths(), paths(), st.booleans(), st.data())
def test_every_answer_holds_for_pooled_runs(x, other, alone, data):
    y = x if alone else other
    names = sorted((x.param_names | y.param_names) - {"root"}) or ["a"]
    distinct = data.draw(st.sets(st.sampled_from(names), min_size=1))
    free = [k for k in names if k not in distinct]
    shared = data.draw(st.sets(st.sampled_from([*free, "root"])))
    r = relate_runs(x, y, shared=shared, distinct=distinct)

    def apart(ea, eb):
        return any(differ(ea[k], eb[k]) for k in distinct) and all(
            (type(ea[k]), ea[k]) == (type(eb[k]), eb[k])
            for k in shared & ea.keys() & eb.keys()
        )

    by_path: dict = {}
    for eb, pb in renders(y, distinct):
        by_path.setdefault(pb, []).append(eb)
    met = any(
        apart(ea, eb) for ea, pa in renders(x, distinct) for eb in by_path.get(pa, ())
    )
    if met:
        assert r.same != "never"
    for ex in r.examples:
        assert x.render(ex.a_bindings) == ex.a_path
        assert y.render(ex.b_bindings) == ex.b_path
        assert any(
            differ(ex.a_bindings[k], ex.b_bindings[k])
            for k in distinct
            if k in ex.a_bindings and k in ex.b_bindings
        )
        assert all(
            ex.a_bindings[k] == ex.b_bindings[k]
            for k in shared & ex.a_bindings.keys() & ex.b_bindings.keys()
        )
        assert ex.how != "same" or ex.a_path == ex.b_path


# -- Runs ------------------------------------------------------------------------


def test_runs_of_one_step_say_what_they_may_do_to_each_other():
    assert Runs(split, key=KEY, open=OPEN).crossings() == []
    assert Runs(merge, key=OPEN).crossings() == []
    (c,) = Runs(naive, key=KEY, open=OPEN).crossings()
    assert (c.kind, c.first, c.second, c.certainty) == (
        *("conflict", "out", "out"),
        "sometimes",
    )
    # a run that reads what the run before it wrote
    prev = Param("prev")
    chain = Step(
        src=(R / T(t"{prev}.csv")).requires(Readable),
        dst=(R / T(t"{a}.csv")).ensures(Exists),
    )
    found = {
        (c.kind, c.first, c.second) for c in Runs(chain, key=["a", "prev"]).crossings()
    }
    # a key says no more than it says: two runs of one `a` may differ in `prev`
    assert found == {("dependency", "dst", "src"), ("conflict", "dst", "dst")}


def test_a_directory_two_runs_may_make_is_still_a_crossing():
    made = Step(out=(R / "d" / T(t"{a}.csv")).requires(Creatable).ensures(Exists))
    (c,) = Runs(made, key=["a"]).crossings()
    assert (c.kind, c.certainty) == ("conflict", "unknown")
    assert Runs(made, key=["a"]).crossings(existing=[R / "d"]) == []


def test_runs_refuse_roles_that_do_not_fit():
    with pytest.raises(ValueError, match="no parameter"):
        Runs(split, key=["day"])
    with pytest.raises(ValueError, match="both key and open"):
        Runs(split, key=["of", "month"], open=["month"])
    with pytest.raises(ValueError, match="only be created or written"):
        Runs(merge, key=["year"], open=["month"])  # it lists an unknown directory
    with pytest.raises(ValueError, match="no key"):
        Runs(split, key=[], open=OPEN).crossings()
    with pytest.raises(ValueError, match="shared by some"):
        kinds({"split": Runs(split, key=["of"], open=OPEN), "m": Runs(purge, key=KEY)})


STEPS = {
    "split": Runs(split, key=KEY, open=OPEN),
    "naive": Runs(naive, key=KEY, open=OPEN),
    "merge": Runs(merge, key=OPEN),
    "purge": Runs(purge, key=KEY),
}


def test_kinds_order_every_run_as_listing_them_does():
    steps = {k: STEPS[k] for k in ("merge", "purge", "split")}
    g = kinds(steps, existing=[R])
    assert g.stages() == [["split"], ["merge", "purge"]]


@pytest.mark.parametrize("chosen", [["split", "merge", "purge"], ["naive", "merge"]])
def test_no_link_between_listed_runs_is_missed(chosen):
    steps = {k: STEPS[k] for k in chosen}
    g = kinds(steps, existing=[R])
    crossing = {k: bool(r.crossings(existing=[R])) for k, r in steps.items()}
    runs = {
        f"{k} {y} {m}": r.step.bind(
            dict(zip(sorted(r.key), (m, y), strict=True)), root="/d"
        )
        for k, r in steps.items()
        for y, m in [(2023, 12), (2024, 1), (2024, 2)]
    }
    for r in runs.values():
        assert not r.param_names - set(OPEN)
    listed = EffectGraph(runs, shared=False, existing=["/d"])
    linked = set()
    for x, y in itertools.combinations(runs, 2):
        kx, ky = x.split()[0], y.split()[0]
        if listed.links(x, y):
            linked.add(frozenset((kx, ky)))
            assert crossing[kx] if kx == ky else g.links(kx, ky)
    # and here nothing more is reported than listing the runs shows
    pairs = itertools.combinations_with_replacement(steps, 2)
    said = {
        frozenset((x, y))
        for x, y in pairs
        if (crossing[x] if x == y else g.links(x, y))
    }
    assert said == linked


# -- one run ---------------------------------------------------------------------


@pytest.fixture
def lake(tmp_path):
    (tmp_path / "raw").mkdir()
    for m in (1, 2):
        (tmp_path / "raw" / f"2024-{m:02d}.csv").write_text("1\n2\n")
    return tmp_path


RUNS = STEPS["split"]


def write(run, y, m, text="x"):
    with run.outputs["out"](year=y, month=m) as dst:
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(text)
    return dst


def test_a_run_confirms_and_records_each_file_it_writes(lake):
    ledger = Ledger(lake / "ledger.jsonl")
    with RUNS.enter(root=lake, of_year=2024, of=2, ledger=ledger) as run:
        assert run["src"] == lake / "raw" / "2024-02.csv"
        assert run.checked["src"].atoms == {"file", "exists", "read"}
        jan, feb = write(run, 2024, 1), write(run, 2024, 2)
        assert ledger.records() == []  # as Ledger.run: once the run succeeds
    out = run.outputs["out"]
    assert [w.evidence.path for w in out.written] == [jan, feb]
    assert all(w.evidence.atoms == {"file", "exists"} for w in out.written)
    recs = ledger.records()
    assert [r.path for r in recs] == [str(jan), str(feb)]
    assert ledger.upstream(jan) == [str(run["src"])]
    assert recs[0].bindings == {
        **{"root": str(lake), "of_year": 2024, "of": 2},
        **{"year": 2024, "month": 1},
    }
    # the records name the step, so its declarations can be compared with them
    graph = EffectGraph({"split": split, "merge": merge}, shared=False)
    assert graph.compare(recs)["undeclared"] == []
    with pytest.raises(RuntimeError, match="the run is over"):
        write(run, 2024, 3)


def test_leaving_claims_nothing_of_what_was_not_listed(lake):
    with RUNS.enter(root=lake, of_year=2024, of=2) as run:
        write(run, 2024, 1)
        write(run, 2024, 2)
    # A second run, of data that now holds one month: the other file is stale.
    with RUNS.enter(root=lake, of_year=2024, of=2) as run:
        dst = write(run, 2024, 2)
        dst.with_name("from-2024-01.csv").touch()  # another run's, not ours
    out = run.outputs["out"]
    assert len(out.written) == 1
    assert out.unlisted() == [
        lake / "trips" / "year=2024" / "month=01" / "from-2024-02.csv"
    ]
    # Writing nothing is a run too: the data may hold no month.
    with RUNS.enter(root=lake, of_year=2024, of=1) as run:
        pass
    assert run.outputs["out"].written == []


def test_a_file_that_fails_is_not_listed_and_may_be_tried_again(lake):
    with RUNS.enter(root=lake, of_year=2024, of=2) as run:
        out = run.outputs["out"]
        with pytest.raises(MissingPathError):  # the body did not write it
            with out(year=2024, month=1):
                pass
        with pytest.raises(ZeroDivisionError):
            with out(year=2024, month=1):
                raise ZeroDivisionError
        assert out.written == []
        write(run, 2024, 1)
        with pytest.raises(FileExistsError, match="already writes"):  # one run's own
            write(run, 2024, 1)
        with pytest.raises(MissingBindingError):
            with out(year=2024):
                pass
    assert len(out.written) == 1


def test_preconditions_of_an_open_output_are_checked_for_each_file(lake):
    step = Step(
        src=split.paths["src"],
        out=(month_dir / T(t"{of_year}-{of}.csv"))
        .requires(Absent, Creatable, Under(R))
        .ensures(Exists),
    )
    runs = Runs(step, key=KEY, open=OPEN)
    for last in (False, True):
        with runs.enter(root=lake, of_year=2024, of=1) as run:
            if last:
                with pytest.raises(PathExistsError):
                    write(run, 2024, 1)
            else:
                write(run, 2024, 1)


def test_a_failed_run_records_nothing(lake):
    ledger = Ledger(lake / "ledger.jsonl")
    with pytest.raises(ZeroDivisionError):
        with RUNS.enter(root=lake, of_year=2024, of=2, ledger=ledger) as run:
            write(run, 2024, 1)
            raise ZeroDivisionError
    assert ledger.records() == [] and run.confirmed is None
    assert len(run.outputs["out"].written) == 1  # what it did finish is known


def test_only_open_parameters_wait_for_the_body(lake):
    with pytest.raises(ValueError, match="open"):
        with RUNS.enter(root=lake, of_year=2024, of=2, month=1):
            pass
    ran = False
    step = Step(out=split.paths["out"])  # nothing else would notice `of` missing
    with pytest.raises(MissingBindingError, match="of"):
        with Runs(step, key=KEY, open=OPEN).enter(root=lake, of_year=2024):
            ran = True
    assert not ran
    with pytest.raises(MissingPathError):
        with RUNS.enter(root=lake, of_year=2024, of=3):
            ran = True
    assert not ran


def test_an_untyped_step_writes_beside_closed_outputs(lake):
    done = (R / "done" / T(t"{of_year}-{of}")).ensures(File, Exists)
    runs = Runs(Step(**split.paths, done=done), key=KEY, open=OPEN)
    ledger = Ledger(lake / "ledger.jsonl")
    with pytest.raises(MissingPathError):  # a closed output is still promised
        with runs.enter(root=lake, of_year=2024, of=2, ledger=ledger) as run:
            write(run, 2024, 1)
    assert ledger.records() == []
    with runs.enter(root=lake, of_year=2024, of=2, ledger=ledger) as run:
        write(run, 2024, 1)
        run["done"].parent.mkdir()
        run["done"].touch()
    assert run.confirmed is not None and run.confirmed["done"].path == run["done"]
    assert len(ledger.records()) == 2

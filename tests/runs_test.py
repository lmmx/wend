"""Runs of one step (docs/journal/2026-12-24-runs.md): `wend._experimental.runs`."""

import functools
import itertools
import operator
from pathlib import PurePosixPath

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from wend import (
    Absent,
    Creatable,
    Differ,
    Exists,
    File,
    Listable,
    MissingBindingError,
    MissingPathError,
    P,
    Param,
    PathExistsError,
    Readable,
    Same,
    Segment,
    Step,
    SubPath,
    T,
    Under,
    relate,
    relate_runs,
)
from wend._experimental.runs import (
    Output,
    Runs,
    between,
    differ,
    kinds,
)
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
    apart = [Differ(*distinct)] if distinct else []
    return relate_runs(e, e if f is None else f, Same(*shared), *apart).same


# -- relate_runs -----------------------------------------------------------------


def test_a_name_that_carries_the_key_never_collides():
    out = split.paths["out"]
    assert relate_runs(out, out, Same("root"), Differ(*KEY)).kind == "disjoint"
    # without `Differ` a run is compared with itself too
    assert relate_runs(out, out, Same("root")).same == "sometimes"
    # each run writes its own names whatever the root is, but only names
    assert same(out, *KEY, shared=()) == "never"
    # half the key is not enough: two years' files of one month
    half = month_dir / T(t"from-{of:02d}.csv")
    r = relate_runs(half, half, Same("root"), Differ(*KEY))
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


@pytest.mark.parametrize(
    "x, y",
    [
        (t"{n:04d}", t"{n:d}"),
        (t"{n:04d}", t"{n}"),
        (t"{n:x}", t"{n:04X}"),
        # `d` takes no other builtin value, whatever is declared
        (t"{n:04d}", t"{Param('n'):d}"),
    ],
)
def test_an_integer_is_read_back_across_its_formats(x, y):
    x, y = R / T(x), R / T(y)
    assert same(x, "n", f=y) == same(y, "n", f=x) == "never"


@pytest.mark.parametrize(
    "x, y, ea, eb",
    [
        # 10 is ten or sixteen
        (R / T(t"{n:d}"), R / T(t"{n:x}"), {"n": 10}, {"n": 16}),
        # `04` pads a string too, at its end
        (R / T(t"{n:04}"), R / T(t"{Param('n'):04}"), {"n": 1000}, {"n": "10"}),
        # one n in both runs has two texts, so it does not cancel after b
        (
            R / T(t"{n:d}") / T(t"{b}{n:d}"),
            R / T(t"{n:d}") / T(t"{b}{n:02d}"),
            {"n": 1, "b": "k0"},
            {"n": 1, "b": "k"},
        ),
    ],
)
def test_an_integers_formats_are_not_confused(x, y, ea, eb):
    assert x.render(ea, root="r") == y.render(eb, root="r")
    (key,) = [k for k in ea if differ(ea[k], eb[k])]
    assert same(x, key, f=y) != "never"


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


def test_constraints_that_no_two_runs_meet_are_refused():
    with pytest.raises(ValueError, match="no two runs meet"):
        relate_runs(R / a, R / a, Same("a"), Differ("a"))
    with pytest.raises(ValueError, match="no names"):
        Differ()
    with pytest.raises(TypeError, match="a constraint is Same"):
        relate_runs(R / a, R / a, "a")  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match="takes names"):
        Same(["a"])  # ty: ignore[invalid-argument-type]


def test_each_constraint_holds_on_its_own():
    # Two Differs are two facts: both names differ, not one of them.
    e = R / T(t"{a}.csv")
    assert same(e, "a", "b") == "sometimes"  # alike in a, apart in b
    r = relate_runs(e, e, Same("root"), Differ("a"), Differ("b"))
    assert r.same == "never"
    # and an example shows both
    short = R / T(t"{a:.1}.csv")
    (ex,) = relate_runs(
        short, short, Same("root"), Differ("a"), Differ("a", "b")
    ).examples
    assert differ(ex.a_bindings["a"], ex.b_bindings["a"])
    lossy = R / T(t"{a:.1}{b:.1}.csv")
    (ex,) = relate_runs(lossy, lossy, Same("root"), Differ("a"), Differ("b")).examples
    assert all(differ(ex.a_bindings[k], ex.b_bindings[k]) for k in "ab")
    # a name tied leaves the rest of a Differ to tell the runs apart
    assert same(R / a / b, "a", "b", shared=("root", "a")) == "never"
    assert same(R / a, "a", "b", shared=("root", "a")) != "never"


def test_without_a_constraint_it_is_relate_with_independent_bindings():
    for e in (R / T(t"{a}.csv"), R / a / b, R / "part-0.csv"):
        ours = relate_runs(e, e)
        theirs = relate(e, e, shared=False, builtin_values=True)
        assert (ours.same, ours.inside, ours.contains) == (
            theirs.same,
            theirs.inside,
            theirs.contains,
        )


def test_same_is_one_value_and_not_two_equal_ones():
    # n=1, b=".0x" and n=1.0, b="x" write one path. Same("n") leaves them out:
    # it ties n's text with its value. Free, they are found.
    u = Param("u")
    e = R / T(t"{u}{b}")
    assert e.render(root="r", u=1, b=".0x") == e.render(root="r", u=1.0, b="x")
    assert same(e, "b", shared=("root", "u")) == "never"
    assert same(e, "b") == "sometimes"
    # Nor does reading n elsewhere tie its text here: 1 and True, 0.0 and -0.0.
    for p in (n, Param("n", type=float), Param("n", type=complex)):
        e = R / T(t"{p}") / T(t"{b}{p}{b}")
        assert same(e, "b") != "never" or p is n
    e = R / T(t"{Param('day'):d}") / T(t"{u}{b}")
    assert same(e, "b") != "never"


def test_two_values_of_one_text_are_one_run():
    assert not differ(1, "1") and not differ(1, True) and differ(1, 2)


def test_a_directory_named_by_a_key_holds_no_other_keys_files():
    at = [Same("root"), Differ("a")]
    r = relate_runs(R / a / b, R / a, *at)
    assert (r.inside, r.contains) == ("never", "never")
    assert relate_runs(R / a, R / a / b, *at).contains == "never"
    # whatever is below it, on either side
    under = R / a / SubPath("s")
    assert relate_runs(under, R / a, *at).kind == "disjoint"
    assert relate_runs(under / "x", R / a / SubPath("t"), *at).kind == "disjoint"
    # the directory says too little, or the file may be any depth below
    assert relate_runs(R / T(t"{a:.1}") / b, R / T(t"{a:.1}"), *at).inside != "never"
    assert relate_runs(R / a / b, R, *at).inside == "always"
    assert relate_runs(R / SubPath("s") / b, R / a, *at).inside != "never"
    assert relate_runs(R / SubPath("s") / a / "c", R / b / a, *at).inside != "never"
    # one run's root may be the other's directory
    assert relate_runs(R / a / b, R / a, Differ("a")).inside != "never"


VALUES = {
    "root": ["/d", ".", "/d/x"],
    "a": ["x", "y", "x-y", "y-x", "x.y", "1", "aaaa", "aaab", "-"],
    "b": ["x", "y", "x-y", "y-x", "-x", "2", "aaaa"],
    "n": [0, 1, 10, 100, -1, 12, 16, True],
    "c": ["p", "p-q", "q"],
    "s": [".", "x", "x/y", "p/x-y"],
}
choice = Segment("c", choices=VALUES["c"])
FIELDS = [
    *(t"{a}", t"{b}", t"{n}", t"{choice}", t"{n:03d}", t"{n:0<3d}"),
    *(t"{a:.2}", t"{a!r}", t"{choice:_<3}", t"{n:x}", t"{a:>3}"),
    *(t"{n:d}", t"{n:02d}", t"{n:03X}"),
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
    clauses = [distinct]
    if data.draw(st.booleans()):
        clauses.append({data.draw(st.sampled_from(sorted(distinct)))})
    r = relate_runs(x, y, Same(*shared), *(Differ(*c) for c in clauses))

    def apart(ea, eb):
        return all(any(differ(ea[k], eb[k]) for k in c) for c in clauses) and all(
            (type(ea[k]), ea[k]) == (type(eb[k]), eb[k])
            for k in shared & ea.keys() & eb.keys()
        )

    ours, theirs = {}, {}
    for by_path, e in (ours, x), (theirs, y):
        for env, path in renders(e, distinct):
            by_path.setdefault(path, []).append(env)

    def above(p):
        return map(str, PurePosixPath(p).parents)

    def meet(pa, pb):
        return any(apart(ea, eb) for ea in ours[pa] for eb in theirs[pb])

    if any(meet(p, p) for p in ours if p in theirs):
        assert r.same != "never"
    if any(meet(p, q) for p in ours for q in above(p) if q in theirs):
        assert r.inside != "never"
    if any(meet(p, q) for q in theirs for p in above(q) if p in ours):
        assert r.contains != "never"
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


def test_a_union_relates_as_its_alternatives_do():
    at = [Same("root"), Differ("a")]
    named, fixed = R / T(t"{a}.csv"), R / "all.csv"
    assert relate_runs(named | (R / a / b), named, *at).same == "never"
    r = relate_runs(named | fixed, fixed, *at)
    (ex,) = r.examples
    assert r.same == "sometimes" and ex.a_path == ex.b_path  # and never "always"
    assert relate_runs(fixed, fixed, *at).same == "always"
    assert r.assumptions == {"builtin_values"}
    assert relate_runs("x/y", "x").inside == "always"  # path strings too


# -- outputs a run may not make, and files it replaces ------------------------------


def test_an_optional_output_is_written_once_or_not_at_all(lake):
    extra = (R / "extra" / T(t"{of_year}-{of}.csv")).ensures(File, Exists)
    step = Step(src=split.paths["src"], extra=extra)
    runs = Runs(step, key=KEY, optional=["extra"], replace=["extra"])
    assert runs.crossings() == []
    for y, m in ((2024, 1), (2024, 2)):
        raw.resolve(root=lake, of_year=y, of=m).parent.mkdir(exist_ok=True)
        raw.resolve(root=lake, of_year=y, of=m).touch()
    kept = lake / "extra" / "2024-2.csv"
    kept.parent.mkdir()
    (lake / "extra" / "2024-1.csv").touch()  # another run's
    ledger = Ledger(lake / "ledger.jsonl")
    with runs.enter(root=lake, of_year=2024, of=2, ledger=ledger) as run:
        with run.outputs["extra"]() as dst:
            dst.write_text("x")
        with pytest.raises(FileExistsError):
            with run.outputs["extra"]():
                pass
    assert dst == kept and kept.exists() and run.outputs["extra"].cleared == []
    # run again on data that has none: the earlier file goes, and only that
    with runs.enter(root=lake, of_year=2024, of=2, ledger=ledger) as run:
        assert kept.exists()  # until the run ends well
    (gone,) = run.outputs["extra"].cleared
    assert gone.path == kept
    assert not kept.exists() and (lake / "extra" / "2024-1.csv").exists()
    last = ledger.provenance(kept)
    assert last is not None and last.digest is None


def test_replacing_leaves_what_this_run_wrote_and_no_more_of_its_key(tmp_path):
    part, count = Param("part", type=int), Param("count", type=int)
    parts = R / "sorted" / a / T(t"part-{part}-of-{count}.parquet")
    step = Step(out=parts.ensures(File, Exists))
    runs = Runs(step, key=["a"], open=["part", "count"], replace=["out"])

    def go(key, n):
        with runs.enter(root=tmp_path, a=key) as run:
            for i in range(n):
                with run.outputs["out"](part=i, count=n) as dst:
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    dst.touch()
        return run

    go("en", 3)
    go("fr", 2)
    en, fr = tmp_path / "sorted" / "en", tmp_path / "sorted" / "fr"
    (en / "notes.txt").touch()
    run = go("en", 2)
    assert len(run.outputs["out"].cleared) == 3
    assert sorted(p.name for p in en.iterdir()) == [
        "notes.txt",  # not a file this output names
        "part-0-of-2.parquet",
        "part-1-of-2.parquet",
    ]
    assert len(list(fr.iterdir())) == 2
    with pytest.raises(ZeroDivisionError):  # a run that fails deletes nothing
        with runs.enter(root=tmp_path, a="en"):
            raise ZeroDivisionError
    assert len(list(en.iterdir())) == 3


def test_replacing_is_refused_where_it_could_delete_another_file():
    # Run a="x" with b free names x-*.csv, which holds a="x-y"'s files.
    step = Step(out=(R / T(t"{a}-{b}.csv")).ensures(Exists))
    with pytest.raises(ValueError, match="another key, as "):
        Runs(step, key=["a"], open=["b"], replace=["out"])
    with pytest.raises(ValueError, match="another key, as "):
        Runs(naive, key=KEY, open=OPEN, replace=["out"])
    # or the step's own summary, written beside its parts
    step = Step(
        out=(R / a / T(t"{b}.csv")).ensures(Exists),
        total=(R / a / "total.csv").ensures(Exists),
    )
    with pytest.raises(ValueError, match="may name the step's total"):
        Runs(step, key=["a"], open=["b"], replace=["out"])
    with pytest.raises(ValueError, match="not open or optional"):
        Runs(merge, key=OPEN, replace=["out"])
    with pytest.raises(ValueError, match="no path"):
        Runs(merge, key=OPEN, optional=["other"])
    with pytest.raises(ValueError, match="no key"):
        Runs(split, key=[], open=OPEN, replace=["out"])


@pytest.mark.parametrize("given", [{}, {"day": "tue"}])
def test_a_name_left_to_its_default_is_bound_in_the_run(tmp_path, given):
    """Free, it would name every run's files, and `replace` would delete them."""
    day = Param("day", default="mon")
    lake = Param("lake", default=str(tmp_path / "a"))
    out = (P(lake) / day / T(t"{b}.csv")).ensures(File, Exists)
    runs = Runs(Step(out=out), key=["day"], open=["b"], replace=["out"])
    old = [tmp_path / r / d / "old.csv" for r in "ab" for d in ("mon", "tue")]
    for p in old:
        p.parent.mkdir(parents=True)
        p.touch()
    ledger = Ledger(tmp_path / "ledger.jsonl")
    with runs.enter(**given, ledger=ledger) as run:
        with run.outputs["out"](b="new") as dst:
            dst.touch()
        mine = tmp_path / "a" / given.get("day", "mon")
        assert run.outputs["out"].unlisted() == [mine / "old.csv"]
    assert [c.path for c in run.outputs["out"].cleared] == [mine / "old.csv"]
    assert [p for p in old if not p.exists()] == [mine / "old.csv"]
    assert dst == mine / "new.csv" and dst.exists()


def test_a_name_with_two_defaults_must_be_bound(tmp_path):
    x, y = Param("a", default="x"), Param("a", default="y")
    step = Step(p=(R / x / T(t"{b}.csv")).ensures(Exists), q=(R / y).ensures(Exists))
    with pytest.raises(ValueError, match="two defaults"):
        with Runs(step, key=["a"], open=["b"]).enter(root=tmp_path):
            pass


def test_an_output_with_a_key_left_free_clears_nothing(tmp_path):
    e = (P(tmp_path) / a / T(t"{b}.csv")).ensures(Exists)
    (tmp_path / "x").mkdir()
    (tmp_path / "x" / "old.csv").touch()
    with pytest.raises(RuntimeError, match="not bound"):
        Output("out", e, frozenset({"b"}))._clear()
    assert (tmp_path / "x" / "old.csv").exists()


# -- a run of one step and a run of another -------------------------------------------


def test_which_runs_of_another_step_a_run_waits_for():
    splits, purges = Runs(split, key=KEY, open=OPEN), Runs(purge, key=KEY)
    merges = Runs(merge, key=OPEN)
    # purge and split name one raw file by one key: only one key's runs meet
    assert between(splits, purges, Differ(*KEY)) == []
    (c,) = between(splits, purges, Same(*KEY))
    assert (c.kind, c.first, c.second, c.certainty) == (
        "hazard",
        "src",
        "old",
        "always",
    )
    # a split may write to any merge's directory, whatever its key
    (c,) = between(splits, merges)
    assert (c.kind, c.first, c.second) == ("dependency", "out", "src")
    # but not to one of a month it found no trips of
    assert between(splits, merges, Differ("year", "month")) == []

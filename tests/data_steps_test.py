"""wend._experimental.data_steps: what a run's receipt, a history and the static
answers each promise, against a model that shares no code with them. The types
are checked by experiments/typed_core/data_steps.py."""

import contextlib
import itertools
import os
import random
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from wend import (
    Absent,
    Checked,
    Confirmed,
    Creatable,
    Differ,
    Dir,
    Exists,
    File,
    Listable,
    P,
    Param,
    Readable,
    Step,
    T,
)
from wend._experimental.data_steps import (
    STATIC,
    History,
    Runs,
    UnsettledError,
)
from wend.errors import (
    ConditionError,
    MissingBindingError,
    MissingPathError,
    PathExistsError,
)
from wend.lineage import Ledger


sys.path.insert(0, str(Path(__file__).parents[1] / "experiments" / "data_steps"))
import taxi_lake as taxi  # noqa: E402
import wikidata_split as wiki  # noqa: E402


root, k, p = Param("root"), Param("k", type=int), Param("p", type=int)
SRC, MID = P(root) / "in" / T(t"{k}.csv"), P(root) / "mid" / T(t"p{p}") / T(t"{k}.csv")
src, mid = SRC.requires(File, Exists, Readable), MID.ensures(File, Exists)
part = MID.requires(File, Exists, Readable)
out = (P(root) / "out" / T(t"{p}.csv")).ensures(File, Exists)
extra = (P(root) / "extra" / T(t"{k}.csv")).ensures(File, Exists)
loose = (P(root) / "loose" / T(t"{p}.csv")).ensures(File, Exists)  # names no k

split = Runs(Step(src=src, mid=mid), key=["k"], open=["p"])
join = Runs(Step(part=part, out=out), key=["p"], open=["k"])
drop = Runs(Step(old=MID.ensures(Absent)), key=["k", "p"])
maybe = Runs(Step(src=src, extra=extra), key=["k"], optional=["extra"])
naive = Runs(Step(src=src, loose=loose), key=["k"], open=["p"])


def put(path, text="x"):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


@pytest.fixture
def env(tmp_path):
    for n in range(3):
        put(tmp_path / "in" / f"{n}.csv")
    return {"root": tmp_path, "k": 1}


def settle():
    """Past the kernel's tick, so that a file's age shows."""
    time.sleep(0.03)


# -- one run -------------------------------------------------------------------


def test_a_run_names_what_it_finds_and_its_receipt_holds_the_evidence(env):
    with split.enter(env) as run:
        assert isinstance(run[src], Checked) and run[src].atoms == {
            "file",
            "exists",
            "read",
        }
        for n in (4, 2):
            put(run.at(mid, p=n).path)
        with pytest.raises(UnsettledError):
            _ = run.receipt
    r = run.receipt
    assert [o.bindings["p"] for o in r.all(mid)] == [4, 2]
    assert {o.change for o in r.all(mid)} == {"created"}
    assert all(isinstance(o.evidence, Confirmed) for o in r.outcomes)
    assert r[src].atoms == frozenset()
    assert not r.unsearched and r.bindings == env


def test_a_run_may_find_nothing(env):
    with split.enter(env) as run:
        pass
    assert run.receipt.all(mid) == ()


def test_what_must_be_known_at_entry(env):
    with pytest.raises(MissingBindingError):
        split.enter(root=env["root"]).__enter__()
    with pytest.raises(ValueError, match="open"):
        split.enter({**env, "p": 1}).__enter__()
    with pytest.raises(MissingPathError):
        split.enter({**env, "k": 9}).__enter__()


def test_misuse_of_names(env):
    with split.enter(env) as run:
        put(run.at(mid, p=1).path)
        with pytest.raises(FileExistsError):
            run.at(mid, p=1)
        with pytest.raises(TypeError):
            run.at(src)
        with pytest.raises(KeyError):
            run[mid]
        with pytest.raises(KeyError):
            run.at(MID.ensures(File), p=2)
        with pytest.raises(MissingBindingError):
            run.at(mid)
        with pytest.raises(TypeError):
            run.at(mid, p=2, q=3)
    with pytest.raises(UnsettledError):
        run.at(mid, p=5)
    with pytest.raises(KeyError):
        run.receipt[mid]


def test_declarations_refused():
    with pytest.raises(ValueError, match="key"):
        Runs(split.step, key=["nope"])
    with pytest.raises(ValueError, match="both"):
        Runs(split.step, key=["k"], open=["k"])
    with pytest.raises(ValueError, match="alike"):
        Runs(Step(a=mid, b=mid), key=["k"])
    with pytest.raises(ValueError, match="no key"):
        Runs(split.step, key=[]).crossings()


# -- the checkpoints' counterexamples, each refused here --------------------------


def test_a_stale_file_does_not_pass_as_made(env):
    """whole-step-evidence: run 1 wrote it, run 2 only says that it did."""
    put(MID.resolve(env, p=1))
    settle()
    with pytest.raises(ConditionError, match="has not changed"):
        with split.enter(env) as run:
            run.at(mid, p=1)
    with split.enter(env) as run:  # said outright, it is no lie
        run.keep(mid, p=1)
    assert [o.change for o in run.receipt.all(mid)] == ["unchanged"]


def test_a_rewrite_that_restores_the_time_is_seen(env):
    """whole-step-evidence: mtime and size alone miss it; ctime does not."""
    path = put(MID.resolve(env, p=1), "aa")
    old = path.stat().st_mtime_ns
    settle()
    with split.enter(env) as run:
        run.at(mid, p=1).path.write_text("bb")
        os.utime(path, ns=(old, old))
    assert [o.change for o in run.receipt.all(mid)] == ["changed"]


def test_a_file_named_after_it_was_written_is_known_to_be_new(env):
    """Code that reports what it wrote is named afterwards (wikidata-pq)."""
    put(MID.resolve(env, p=1))
    settle()
    with split.enter(env) as run:
        put(MID.resolve(env, p=1), "again")
        run.at(mid, p=1)
    assert [o.change for o in run.receipt.all(mid)] == ["changed"]


def test_a_change_within_the_clocks_tick_is_not_called_stale(env):
    put(MID.resolve(env, p=1))
    os.utime(MID.resolve(env, p=1))  # just now
    with split.enter(env) as run:
        run.at(mid, p=1)
    assert [o.change for o in run.receipt.all(mid)] == ["unknown"]


def test_a_kept_file_must_not_change(env):
    put(MID.resolve(env, p=1))
    settle()
    with pytest.raises(ConditionError, match="to be kept"):
        with split.enter(env) as run:
            run.keep(mid, p=1)
            put(MID.resolve(env, p=1), "other")


def test_a_forgotten_ending_is_found(env):
    """whole-step-evidence: neither ending named gives no answer. Here an
    optional file not named has to be absent."""
    with maybe.enter(env) as run:
        pass
    assert run.receipt.all(extra) == ()
    with pytest.raises(PathExistsError, match="did not name"):
        with maybe.enter(env) as run:
            put(extra.resolve(env))
    with maybe.enter(env) as run:
        assert run.unlisted(extra) == [Path(extra.resolve(env))]
        run.at(extra)
        put(extra.resolve(env), "new")
    assert len(run.receipt.all(extra)) == 1


def test_a_spilled_month_written_and_not_named_is_found(env):
    """dependent-key-families, CE1; also a file left by an earlier attempt."""
    stale = put(MID.resolve(env, p=7))
    with pytest.raises(PathExistsError):
        with split.enter(env) as run:
            put(run.at(mid, p=1).path)
    with split.enter(env) as run:
        assert run.unlisted(mid) == [stale, Path(MID.resolve(env, p=1))][::-1]
        for path in run.unlisted(mid):
            path.unlink()
    assert run.receipt.all(mid) == ()


def test_a_file_named_and_not_written_or_deleted_again(env):
    """dependent-key-families, CE5: no part of a receipt leaks."""
    for body in (lambda f: None, lambda f: put(f).unlink()):
        with pytest.raises(MissingPathError):
            with split.enter(env) as run:
                put(run.at(mid, p=1).path)
                body(run.at(mid, p=2).path)
        assert run.state == "aborted"
        with pytest.raises(UnsettledError):
            _ = run.receipt
        Path(MID.resolve(env, p=1)).unlink()


def test_an_input_that_changed_meanwhile_gives_no_receipt(env):
    with pytest.raises(ConditionError, match="was read"):
        with split.enter(env) as run:
            settle()
            put(run[src].path, "other")


def test_a_run_may_list_the_directory_it_writes_in(tmp_path):
    folder = (P(root) / "d").requires(Dir, Exists, Listable)
    made = (P(root) / "d" / T(t"{k}.csv")).ensures(File, Exists)
    (tmp_path / "d").mkdir()
    settle()
    with Runs(Step(d=folder, f=made), key=["k"]).enter(root=tmp_path, k=1) as run:
        put(run[made].path)
    assert run.receipt[made].atoms == {"file", "exists"}


def test_making_a_directory_that_is_there(tmp_path):
    made = (P(root) / "d").ensures(Dir, Exists)
    (tmp_path / "d").mkdir()
    settle()
    with Runs(Step(d=made), key=[]).enter(root=tmp_path) as run:
        run[made].path.mkdir(exist_ok=True)
    assert run.receipt.outcomes[0].change == "unchanged"


def test_a_month_directory_that_is_a_symlink_is_looked_into(env):
    """dependent-key-families, CE4: a path two names reach is found twice."""
    with pytest.raises(PathExistsError):
        with split.enter(env) as run:
            put(run.at(mid, p=1).path)
            os.symlink(env["root"] / "mid" / "p1", env["root"] / "mid" / "p2")


def test_another_runs_files_are_never_taken_for_left_over(env):
    put(env["root"] / "loose" / "9.csv")
    assert not naive.owns("loose") and split.owns("mid")
    with naive.enter(env) as run:
        with pytest.raises(ValueError, match="another key"):
            run.unlisted(loose)
        put(run.at(loose, p=1).path)
    assert run.receipt.unsearched == {"loose"}


def test_on_a_store(tmp_path):
    fsspec = pytest.importorskip("fsspec")
    from wend.fs import FsspecFS

    fs = fsspec.filesystem("memory", skip_instance_cache=True)
    fs.store, fs.pseudo_dirs = {}, [""]
    made = (P("/m") / T(t"p{p}") / T(t"{k}.csv")).ensures(File, Exists)
    runs = Runs(Step(made=made), key=["k"], open=["p"])
    with runs.enter(k=1, fs=FsspecFS(fs)) as run:
        fs.pipe(str(run.at(made, p=1).path), b"x")
    assert [o.change for o in run.receipt.all(made)] == ["created"]
    with runs.enter(k=1, fs=FsspecFS(fs)) as run:
        run.at(made, p=1)  # nothing shows that it was not written
    assert [o.change for o in run.receipt.all(made)] == ["unknown"]
    with pytest.raises(PathExistsError):
        with runs.enter(k=1, fs=FsspecFS(fs)):
            pass


# -- what ran since ---------------------------------------------------------------


def one(history, root, n, ps=(1,), fail=False):
    with contextlib.suppress(ZeroDivisionError):
        with split.enter(root=root, k=n, history=history) as run:
            for x in ps:
                put(run.at(mid, p=x).path)
            if fail:
                raise ZeroDivisionError
    return run


def test_a_receipt_is_doubted_only_for_runs_that_may_touch_it(env):
    h, at = History(), env["root"]
    r = one(h, at, 1).receipt
    one(h, at, 2, ps=(1, 2))
    assert h.since(r) == ()  # another key's files are never its own
    with drop.enter(root=at, k=2, p=1, history=h) as gone:
        Path(MID.resolve(root=at, k=2, p=1)).unlink()
    assert h.since(r) == ()
    with drop.enter(root=at, k=1, p=1, history=h) as gone:
        Path(MID.resolve(root=at, k=1, p=1)).unlink()
    assert [(d.port, d.by, d.path) for d in h.since(r)] == [("mid", gone, "old")]


def test_a_failed_run_may_have_changed_what_it_declares(env):
    """data-dependent-outcomes: an abort is an outcome, with effects."""
    h, at = History(), env["root"]
    r = one(h, at, 1).receipt
    with pytest.raises(ZeroDivisionError):
        with drop.enter(root=at, k=1, p=1, history=h):
            Path(MID.resolve(root=at, k=1, p=1)).unlink()
            raise ZeroDivisionError
    assert h.since(r)
    with pytest.raises(UnsettledError, match="may have changed"):
        h.gather(split, mid, of=[{"root": at, "k": 1}])


def test_a_run_refused_at_entry_changed_nothing(env):
    h, at = History(), env["root"]
    r = one(h, at, 1).receipt
    (at / "in" / "1.csv").unlink()
    with pytest.raises(MissingPathError):
        split.enter(root=at, k=1, history=h).__enter__()
    assert h.since(r) == ()
    assert len(h.gather(split, mid, of=[{"root": at, "k": 1}])) == 1


def test_a_run_still_open_counts(env):
    h, at = History(), env["root"]
    r = one(h, at, 1).receipt
    with drop.enter(root=at, k=1, p=1, history=h) as run:
        assert [d.by for d in h.since(r)] == [run]
        Path(MID.resolve(root=at, k=1, p=1)).unlink()


def test_a_run_that_declares_no_effect_may_have_had_any(env):
    h, at = History(), env["root"]
    r = one(h, at, 1).receipt
    unknown = Runs(Step(d=P(root) / "mid"), key=[])
    with unknown.enter(root=at, history=h) as run:
        pass
    assert [d.by for d in h.since(r)] == [run]


def test_runs_in_threads(env):
    h, at = History(), env["root"]
    with ThreadPoolExecutor(3) as pool:
        list(pool.map(lambda n: one(h, at, n, ps=(1, 2)), range(3)))
    of = [{"root": at, "k": n} for n in range(3)]
    assert len(h.gather(split, mid, of=of)) == 6


def test_one_run_for_each_key(env):
    h, at = History(), env["root"]
    with split.enter(root=at, k=1, history=h):
        with pytest.raises(UnsettledError, match="one run for each key"):
            split.enter(root=str(at), k=1, history=h).__enter__()
        with split.enter(root=at, k=2, history=h):
            pass


def test_evidence_from_before_a_change_cannot_enter_a_history(env):
    """dynamic-invalidation accepts evidence taken before a delete, if the
    bracket it is given was opened after it. A history takes no evidence: a
    receipt is made, and dated, by the run itself."""
    h, at = History(), env["root"]
    r = one(h, at, 1).receipt
    with pytest.raises(UnsettledError, match="not of this history"):
        History().since(r)
    assert not hasattr(h, "record")


def test_a_whole_needs_every_run_that_makes_it_up(env):
    """dependent-key-families' `fan_in` says nothing of a run that aborted or
    was never started: the loop that loses trips."""
    h, at = History(), env["root"]
    of = [{"root": at, "k": n} for n in range(3)]
    one(h, at, 0), one(h, at, 1, ps=(1, 2), fail=True)
    with pytest.raises(UnsettledError, match="k=1: aborted.*k=2: not entered"):
        h.gather(split, mid, of=of)
    for path in (at / "mid").rglob("1.csv"):
        path.unlink()
    one(h, at, 1, ps=(2,)), one(h, at, 2, ps=())
    whole = h.gather(split, mid, of=[*of, of[0]])
    assert [(o.bindings["k"], o.bindings["p"]) for o in whole] == [(0, 1), (1, 2)]


def test_an_input_family_is_doubted_when_a_file_may_be_added(env):
    """The month-by-month loop: February's file adds to January's month after
    January was joined."""
    h, at = History(), env["root"]
    one(h, at, 1)
    with join.enter(root=at, p=1, history=h) as run:
        run.at(part, k=1)
        put(run[out].path)
    assert h.since(run.receipt) == ()
    late = one(h, at, 2)
    assert {(d.port, d.by) for d in h.since(run.receipt)} == {("part", late)}


# -- what holds of every run ---------------------------------------------------------


def test_static_answers_name_what_they_rest_on():
    c = split.crossings()
    assert c.apart and c.assumptions == STATIC
    assert not naive.crossings().apart
    promised = naive.crossings(assuming=[Differ("p")])
    assert promised.apart and promised.assumptions == STATIC | {"Differ('p')"}
    # a promise that settled nothing is not named
    assert split.crossings(assuming=[Differ("p")]).assumptions == STATIC
    assert split.crossings(join, Differ("p")).apart
    assert not split.crossings(join).apart


def test_what_a_stopped_attempt_breaks():
    assert split.retry().apart and join.retry().apart and drop.retry().apart
    fresh = MID.requires(Absent, Creatable).ensures(File, Exists)
    once = Runs(Step(src=src, new=fresh), key=["k"], open=["p"])
    assert [(x.kind, x.second) for x in once.retry().links] == [("conflict", "new")]
    move = Runs(Step(a=SRC.requires(File, Exists).ensures(Absent), b=extra), key=["k"])
    assert [(x.kind, x.second) for x in move.retry().links] == [("hazard", "a")]


# -- a receipt in the ledger -----------------------------------------------------------


def test_a_receipt_is_recorded_once_for_each_file(env, tmp_path):
    ledger = Ledger(tmp_path / "ledger.jsonl")
    r = one(History(), env["root"], 1, ps=(1, 2)).receipt
    r.record(ledger)
    assert [x.bindings["p"] for x in ledger.records()] == [1, 2]
    made = MID.resolve(root=env["root"], k=1, p=2)
    assert ledger.upstream(made) == [str(env["root"] / "in" / "1.csv")]


# -- random traces, judged by a model ----------------------------------------------------


class World:
    """The files there really are, and who wrote each when: kept beside the disk
    by the test, and asked nothing of wend."""

    def __init__(self, at: Path) -> None:
        self.at, self.now, self.files = at, 0, {}

    def write(self, rel):
        self.now += 1
        self.files[rel] = self.now
        put(self.at / rel, str(self.now))

    def delete(self, rel):
        self.now += 1
        if self.files.pop(rel, None):
            (self.at / rel).unlink()

    def under(self, test):
        return {rel: v for rel, v in self.files.items() if test(rel)}


# For each step, the files a run of these bindings can own or read, by plain text.
FAMILY = {
    "split": lambda b, r: r.startswith("mid/") and r.endswith(f"/{b['k']}.csv"),
    "join": lambda b, r: r.startswith(f"mid/p{b['p']}/") or r == f"out/{b['p']}.csv",
    "drop": lambda b, r: r == f"mid/p{b['p']}/{b['k']}.csv",
    "maybe": lambda b, r: r == f"extra/{b['k']}.csv",
    "naive": lambda b, r: False,
}
RUNS = {"split": split, "join": join, "drop": drop, "maybe": maybe, "naive": naive}


def trace(at: Path, rnd: random.Random, *, honest: bool = True) -> dict[str, int]:
    """Runs of five steps, overlapping, that may lie about what they wrote or
    fail anywhere. After every event, each receipt is held against the world."""
    w, h, count = (
        World(at),
        History(),
        dict.fromkeys(("sealed", "stands", "whole", "false"), 0),
    )
    for n in range(3):
        w.write(f"in/{n}.csv")
    live, sealed = [], []

    def actions(name, b, run):
        """What a body may do next: (what it does, whether it tells)."""
        if name in ("split", "naive"):
            x = rnd.randrange(3)
            rel = f"mid/p{x}/{b['k']}.csv" if name == "split" else f"loose/{x}.csv"
            return rel, lambda: run.at(mid if name == "split" else loose, p=x)
        if name == "join":
            left = [r for r in w.files if r.startswith(f"mid/p{b['p']}/")]
            if left and rnd.random() < 0.7:
                x = rnd.choice(left)
                return None, lambda: run.at(part, k=int(Path(x).stem))
            return f"out/{b['p']}.csv", lambda: None
        if name == "maybe":
            return f"extra/{b['k']}.csv", lambda: run.at(extra)
        return f"mid/p{b['p']}/{b['k']}.csv", None  # drop: a deletion

    for _ in range(40):
        roll = rnd.random()
        if not honest and roll < 0.1 and w.files:  # someone else, undeclared
            rel = rnd.choice(sorted(w.files))
            w.delete(rel) if rnd.random() < 0.5 else w.write(rel)
        elif roll < 0.35 and len(live) < 3:
            name = rnd.choice(sorted(RUNS))
            b = {n: rnd.randrange(3) for n in RUNS[name].key}
            cm = RUNS[name].enter(root=at, history=h, **b)
            with contextlib.suppress(UnsettledError, MissingPathError):
                live.append((name, b, cm, cm.__enter__(), {}))
        elif roll < 0.8 and live:
            name, b, _, run, told = rnd.choice(live)
            rel, tell = actions(name, b, run)
            if tell is None:
                w.delete(rel)
            else:
                if rel and rnd.random() < 0.9:
                    w.write(rel)
                if rnd.random() < 0.95:
                    with contextlib.suppress(FileExistsError, MissingPathError):
                        tell()
                        told[rel] = w.now
        elif live:
            name, b, cm, run, _ = live.pop(rnd.randrange(len(live)))
            fail = rnd.random() < 0.15
            args = (ValueError, ValueError(), None) if fail else (None, None, None)
            with contextlib.suppress(ConditionError, ValueError):
                cm.__exit__(*args)
            if run.state == "sealed":
                assert not fail
                r = run.receipt
                there = {
                    str(o.path.relative_to(at))
                    for o in r.outcomes
                    if "exists" in o.evidence.atoms or o.port == "part"
                }
                # At its exit: all it named is there, and nothing else it owns is.
                assert there <= w.files.keys()
                assert w.under(lambda x: FAMILY[name](b, x)).keys() <= there
                sealed.append((name, b, r, {x: w.files[x] for x in there}))
                count["sealed"] += 1
            else:
                with pytest.raises(UnsettledError):
                    _ = run.receipt
        for name, b, r, then in sealed:
            if h.since(r):
                continue
            # Nothing it says has changed: not one file, nor what is there.
            now = {x: w.files.get(x) for x in then}
            now |= w.under(lambda x: FAMILY[name](b, x))
            if now == then:
                count["stands"] += 1
            else:
                count["false"] += 1
        with contextlib.suppress(UnsettledError):
            of = [{"root": at, "k": n} for n in rnd.sample(range(3), 2)]
            got = {str(o.path.relative_to(at)) for o in h.gather(split, mid, of=of)}
            want = w.under(lambda x: any(FAMILY["split"](b, x) for b in of))
            count["whole" if got == want.keys() else "false"] += 1
    for *_, cm, _, _ in live:
        with contextlib.suppress(ConditionError, ValueError):
            cm.__exit__(ValueError, ValueError(), None)
    return count


def many(tmp_path, seeds, **how):
    total: dict[str, int] = {}
    for seed in seeds:
        for what, n in trace(tmp_path / str(seed), random.Random(seed), **how).items():
            total[what] = total.get(what, 0) + n
    return total


def test_no_receipt_and_no_standing_is_false_in_random_traces(tmp_path):
    total = many(tmp_path, range(30))
    assert total["false"] == 0
    assert min(total["sealed"], total["stands"]) > 100 and total["whole"] > 5, total


def test_the_closed_world_is_needed(tmp_path):
    assert many(tmp_path, range(10), honest=False)["false"] > 0


BREAKS = {
    "an aborted run changes nothing": (
        "wend._experimental.data_steps.History._stop",
        lambda self, run: (
            setattr(self._events[id(run)], "end", 0) if run.state == "aborted" else STOP(self, run)
        ),
    ),
    "a run still open changes nothing": (
        "wend._experimental.data_steps.History._start",
        lambda self, run: (START(self, run), setattr(self._events[id(run)], "end", 0))[0],
    ),
    "what the run did not name is not looked for": (
        "wend._experimental.data_steps.Run._unlisted",
        lambda self, name: [],
    ),
    "every pair of runs is apart": (
        "wend._experimental.data_steps._may_touch",
        lambda *a: False,
    ),
    "a name's file is only what was named": (
        "wend._experimental.data_steps._doubtful",
        lambda x, p, y, q: any(
            str(o.path) == str(z.path) for o in x.outcomes if o.port == p
            for z in (y._receipt.outcomes if y._receipt else ()) if z.port == q
        ),
    ),
}  # fmt: skip
STOP, START = History._stop, History._start


@pytest.mark.parametrize("what", BREAKS)
def test_the_traces_catch_a_broken_rule(tmp_path, monkeypatch, what):
    monkeypatch.setattr(*BREAKS[what])
    for seed in range(60):
        try:
            if trace(tmp_path / str(seed), random.Random(seed))["false"]:
                return
        except AssertionError:  # a receipt that is false at its own exit
            return
    pytest.fail("not caught")


def test_retry_misses_nothing_an_attempt_can_break(tmp_path):
    """Attempts stopped after any prefix of their changes, in any order, and
    entered again with other finds: whatever the second is refused for is a link."""
    names = [SRC, MID, P(root) / "o" / T(t"{k}.csv")]
    pre = [(), (Exists,), (Absent,), (Exists, Readable)]
    post = [(), (Exists,), (Absent,)]
    seen = refused = 0
    for n, (a, b) in enumerate(itertools.product(range(12), repeat=2)):
        ports = {}
        for name, e, i in (("x", names[n % 3], a), ("y", names[(n + 1) % 3], b)):
            if set(pre[i % 4]) & {Exists} and post[i // 4] == () and i % 4 == 1:
                continue
            ports[name] = e.requires(*pre[i % 4]).ensures(*post[i // 4])
        if not ports or not any("k" in e.param_names for e in ports.values()):
            continue
        runs = Runs(Step(ports), key=["k"], open={"p"} & Step(ports).param_names)
        blamed = {x.second for x in runs.retry().links}
        change = [
            (m, v)
            for m, e in ports.items()
            for v in sorted(e.declares.verbs - {"read"})
        ]
        for size in range(1, len(change) + 1):
            for done in itertools.permutations(change, size):
                files = {}
                env = {"root": "r", "k": 1, "p": 1}
                for m, e in ports.items():
                    if e.declares.requires & {"exists"}:
                        files[e.render(env)] = 1
                if any(
                    "absent" in e.declares.requires and e.render(env) in files
                    for e in ports.values()
                ):
                    break
                for m, verb in done:
                    path = ports[m].render(env)
                    files.pop(path, None) if verb == "delete" else files.update(
                        {path: 1}
                    )
                for m, e in ports.items():
                    need = e.declares.requires
                    there = e.render(env) in files
                    seen += 1
                    if ("exists" in need and not there) or ("absent" in need and there):
                        refused += 1
                        assert m in blamed, (ports, done, m)
    assert seen > 100 and refused > 20


# -- the two pipelines ------------------------------------------------------------------


def test_the_taxi_lake(tmp_path):
    h = History()
    sources = taxi.made_up(tmp_path)
    assert taxi.backfill(tmp_path, sources, h) == {
        ("green", 2023, 12): 1,  # a month with no raw file
        ("green", 2024, 1): 3,
        ("green", 2024, 2): 2,
        ("green", 2024, 3): 2,
    }
    assert not list(taxi.RAW.glob(lake=tmp_path))


def test_the_taxi_lake_refuses_the_loop_that_loses_trips(tmp_path):
    h, sources = History(), taxi.made_up(tmp_path)
    whole = [{"lake": tmp_path, **s} for s in sources]
    with taxi.partition.enter(whole[0], history=h) as run:
        taxi.split(run)
    with pytest.raises(UnsettledError, match="not entered"):
        h.gather(taxi.partition, taxi.trips, of=whole)
    with pytest.raises(UnsettledError, match="not entered"):  # nothing compacted
        taxi.delete(tmp_path, whole[0], h)
    assert taxi.RAW.resolve(whole[0]).exists()


def test_the_taxi_lake_keeps_a_raw_file_whose_month_has_grown(tmp_path):
    h, sources = History(), taxi.made_up(tmp_path)
    jan = {"lake": tmp_path, "service": "green", "year": 2024, "month": 1}
    with taxi.partition.enter({"lake": tmp_path, **sources[0]}, history=h) as run:
        taxi.split(run)
    with taxi.compact.enter(jan, history=h) as joined:
        for o in run.receipt.all(taxi.trips):
            if o.bindings["month"] == 1:
                joined.at(taxi.parts, file_year=2024, file_month=1)
        put(joined[taxi.monthly].path)
    assert not h.since(joined.receipt)
    with taxi.partition.enter({"lake": tmp_path, **sources[1]}, history=h) as run:
        taxi.split(run)  # February's file holds a trip of January
    assert {d.port for d in h.since(joined.receipt)} == {"src"}


@pytest.mark.parametrize("a, b", itertools.product("msbx", repeat=2))
def test_a_chunk_routed_again(tmp_path, a, b):
    for kind in (a, b):
        with wiki.write.enter(root=tmp_path, chunk=3) as run:
            wiki.route(run, wiki.lines(3, kind), wiki.write_chunk)
    for s, mine in (("main", b in "mbx"), ("scholar", b in "sbx")):
        tables = {
            (o.bindings["table"], o.bindings["ext"])
            for o in run.receipt.all(wiki.LAYOUT[s].tables)
        }
        assert bool(tables) == mine == bool(run.receipt.all(wiki.LAYOUT[s].part))
        assert (("claims", "parquet") in tables) == (
            mine and not (b == "x" and s == "main")
        )


def test_a_stale_table_left_beside_a_chunk_is_found(tmp_path, monkeypatch):
    """wikidata-pq's own deletions stopped: every pair that leaves one is refused."""
    with wiki.write.enter(root=tmp_path, chunk=3) as run:
        wiki.route(run, wiki.lines(3, "b"), wiki.write_chunk)
    monkeypatch.setattr(Path, "unlink", lambda self, missing_ok=False: None)
    for kind in "msx":
        with pytest.raises(PathExistsError):
            with wiki.write.enter(root=tmp_path, chunk=3) as run:
                wiki.route(run, wiki.lines(3, kind), wiki.write_chunk)


def test_a_move_stopped_anywhere_can_be_finished(tmp_path):
    want = wiki.pipeline(tmp_path / "whole", "bx", wiki.STAND_IN)
    for stop in range(1, 24):
        h, at = History(), tmp_path / str(stop)
        written = {}
        for n, kind in enumerate("bx"):
            with wiki.write.enter(root=at, chunk=n, history=h) as run:
                wiki.route(run, wiki.lines(n, kind), wiki.write_chunk)
            written[n] = run.receipt
        moved = [0]

        def replace(self, dst, real=Path.replace):
            moved[0] += 1
            if moved[0] == stop:
                raise InterruptedError
            return real(self, dst)

        with pytest.MonkeyPatch.context() as m:
            m.setattr(Path, "replace", replace)
            with contextlib.suppress(InterruptedError):
                with wiki.collect.enter(root=at, chunk=0, history=h) as run:
                    wiki.move(
                        run, written[0], {"main": 0, "scholar": 0}, wiki.move_part
                    )
        if run.state == "aborted":
            assert h.since(written[0]) and not h.since(written[1])
            settle()
            with wiki.collect.enter(root=at, chunk=0, history=h) as run:
                wiki.move(run, written[0], {"main": 0, "scholar": 0}, wiki.move_part)
        with wiki.collect.enter(root=at, chunk=1, history=h) as run:
            wiki.move(run, written[1], {"main": 1, "scholar": 1}, wiki.move_part)
        for s in wiki.SETS:
            data = at / s / "data"
            got = sorted(
                str(f.relative_to(data)) for f in data.rglob("*.*") if f.is_file()
            )
            assert got == want[s]

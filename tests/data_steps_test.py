"""wend._experimental.data_steps: what a run's receipt, a history and the static
answers each promise, against a model that shares no code with them. The types
are checked by experiments/typed_core/data_steps.py."""

import contextlib
import dataclasses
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
    Writable,
)
from wend._experimental.data_steps import (
    CLOSED,
    SEEN,
    STATIC,
    History,
    Observed,
    Produced,
    Retained,
    Runs,
    UnsettledError,
    Unverified,
    Whole,
    _change,
    _look,
)
from wend.errors import (
    ConditionError,
    IndeterminateError,
    MissingBindingError,
    MissingPathError,
    PathExistsError,
)
from wend.lineage import Ledger


sys.path.insert(0, str(Path(__file__).parents[1] / "experiments" / "data_steps"))
import model  # noqa: E402
import record  # noqa: E402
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
sample = Runs(
    Step(part=part, out=(P(root) / "some" / T(t"{p}.csv")).ensures(File, Exists)),
    key=["p"],
    open=["k"],
    partial=["part"],
)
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


def kinds(run, port):
    return [type(o) for o in run.receipt.named(port)]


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
    """whole-step-evidence: mtime and size alone miss it; ctime does not. But a
    chmod shows the same, so it is not said that the run wrote it."""
    path = put(MID.resolve(env, p=1), "aa")
    old = path.stat().st_mtime_ns
    settle()
    with split.enter(env) as run:
        run.at(mid, p=1).path.write_text("bb")
        os.utime(path, ns=(old, old))
    assert kinds(run, mid) == [Unverified]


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


def test_a_rewrite_that_was_not_declared_is_refused(env):
    """research-integration §5: the graph reads this step as changing nothing."""
    both = MID.requires(File, Exists).ensures(File, Exists)
    put(MID.resolve(env, p=1))
    with pytest.raises(ConditionError, match="was read, and changed"):
        with Runs(Step(f=both), key=["k", "p"]).enter(env, p=1) as run:
            put(run[both].path, "other")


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
    assert kinds(run, made) == [Unverified]
    with Runs(Step(d=made), key=[]).enter(root=tmp_path) as run:
        run.keep(made)
        put(tmp_path / "d" / "x")  # what is put in it does not make it
    assert kinds(run, made) == [Retained]
    with Runs(Step(d=made), key=[]).enter(root=tmp_path / "new") as run:
        run[made].path.mkdir(parents=True)
    assert kinds(run, made) == [Produced]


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


# -- how an output came to be there ---------------------------------------------


def test_only_a_difference_is_a_change():
    """Lookups as (device, inode, size, mtime, ctime), in seconds."""
    s = 1_000_000_000

    def go(before, after, since):
        a, b = ((1, i, n, int(m * s), int(c * s)) for i, n, m, c in (before, after))
        return _change(a, b, int(since * s))

    old = (7, 3, 10.5, 10.5)
    assert go(old, old, 11) == "unchanged"
    assert go(old, (7, 3, 20.5, 20.5), 11) == "changed"
    assert go(old, (8, 3, 10.5, 20.5), 11) == "changed"  # another file put there
    assert go(old, (7, 3, 10.5, 20.5), 11) == "unknown"  # chmod, or time put back
    # As recent as the run: written since, or just before. It does not show.
    for c in (10.99, 11.5, 99.5):  # 99.5: a clock that runs ahead
        assert go((7, 3, c, c), (7, 3, c, c), 11) == "unknown"
    # A filesystem that keeps whole seconds hides a rewrite for longer.
    assert go((7, 3, 10, 10), (7, 3, 10, 10), 11) == "unknown"
    assert go((7, 3, 10, 10), (7, 3, 10, 10), 12.5) == "unchanged"
    # The same where the filesystem's clock is behind, and all of it looks old.
    assert go((7, 3, 10.5, 10.5), (7, 3, 10.5, 10.8), 12) == "unknown"
    for seen in ((), (1, 7, 3, 10, 10)):  # something is there that cannot be seen
        assert _change((), seen, 0) == _change(seen, (), 0) == "unknown"
    assert _change(None, (), 0) == "created" and _change((), None, 0) == "removed"


def test_an_output_is_produced_retained_or_unverified(env):
    for n in (1, 2):
        put(MID.resolve(env, p=n), "old")
    settle()
    put(MID.resolve(env, p=3), "old")  # too young to show whether it is touched
    with split.enter(env) as run:
        put(run.at(mid, p=0).path)
        put(run.at(mid, p=1).path, "new!")
        run.keep(mid, p=2)
        run.at(mid, p=3)
    assert kinds(run, mid) == [Produced, Produced, Retained, Unverified]
    assert kinds(run, src) == [Observed]
    assert "nothing shows" in run.receipt.all(mid)[3].why


def test_a_touched_mode_is_not_production(env):
    path = put(MID.resolve(env, p=1))
    settle()
    with split.enter(env) as run:
        run.at(mid, p=1).path.chmod(0o600)
    assert kinds(run, mid) == [Unverified] and path.exists()


def test_keep_vouches_for_nothing_it_cannot_see(env):
    put(MID.resolve(env, p=1))  # within the tick: a rewrite would not show
    with split.enter(env) as run:
        run.keep(mid, p=1)
    assert kinds(run, mid) == [Unverified]
    with pytest.raises(ConditionError, match="to be kept, and created"):
        with split.enter({**env, "k": 2}) as run:
            run.keep(mid, p=1)
            put(MID.resolve(env, k=2, p=1))
    with split.enter({**env, "k": 0}) as run:
        with pytest.raises(ValueError, match="not a file that the run makes"):
            run.keep(src)


@pytest.mark.parametrize("fail", [False, True])
def test_a_file_that_another_open_run_may_write_is_unverified(env, fail):
    """An aborted writer beside this one: which of the two wrote the file that
    is there, no lookup can say."""
    h = History()
    other = naive.enter({**env, "k": 2}, history=h)
    theirs = other.__enter__()
    with naive.enter(env, history=h) as run:
        put(run.at(loose, p=1).path, "mine")
        put(theirs.at(loose, p=1).path, "theirs")
        with contextlib.suppress(ZeroDivisionError):
            other.__exit__(*((ZeroDivisionError, ZeroDivisionError(), None) if fail
                             else (None, None, None)))  # fmt: skip
        assert theirs.state == ("aborted" if fail else "sealed")
    assert kinds(run, loose) == [Unverified]
    assert repr(theirs) in run.receipt.named(loose)[0].why
    with naive.enter({**env, "k": 0}, history=h) as after:  # both are over
        put(after.at(loose, p=2).path)
    assert kinds(after, loose) == [Produced]


def test_an_input_that_another_run_may_have_written_meanwhile(env):
    """A rewrite within one tick, of one length, may look like none at all."""
    h, at = History(), env["root"]
    path = one(h, at, 1).receipt.all(mid)[0].path
    with join.enter(root=at, p=1, history=h) as run:
        run.at(part, k=1)
        put(run[out].path)
        with split.enter(env, history=h) as other:
            other.at(mid, p=1)  # it may have written it, or not
    assert (
        kinds(run, part) == [Unverified] and repr(other) in run.receipt.all(part)[0].why
    )
    with pytest.raises(UnsettledError, match="unverified"):
        h.gather(join, out, of=[{"root": at, "p": 1}])
    settle()  # and here it shows that it was not
    with join.enter(root=at, p=1, history=h) as run:
        run.at(part, k=1)
        put(run[out].path)
        with contextlib.suppress(ConditionError):
            with split.enter(env, history=h) as other:
                other.at(mid, p=1)
    assert kinds(run, part) == [Observed] and path.exists()


def test_a_store_that_shows_a_write_and_one_that_does_not():
    fsspec = pytest.importorskip("fsspec")
    from wend.fs import FsspecFS

    fs = fsspec.filesystem("memory", skip_instance_cache=True)
    fs.store, fs.pseudo_dirs = {}, [""]
    made = (P("/m") / T(t"{k}.csv")).ensures(File, Exists)
    runs = Runs(Step(made=made), key=["k"])
    fs.pipe("/m/1.csv", b"x")
    with runs.enter(k=1, fs=FsspecFS(fs)) as run:
        fs.pipe("/m/1.csv", b"y")
    assert kinds(run, made) == [Produced]
    with runs.enter(k=1, fs=FsspecFS(fs)) as run:
        run.keep(made)
    assert kinds(run, made) == [Unverified]


def test_a_file_gone_when_it_is_named_may_come_back_as_it_was():
    """Where a rewrite would not show: the store says nothing but the size."""
    fsspec = pytest.importorskip("fsspec")
    from wend.fs import FsspecFS

    fs = fsspec.filesystem("memory", skip_instance_cache=True)
    fs.store, fs.pseudo_dirs = {}, [""]
    real = fs.info
    fs.info = lambda path, **kw: {k: v for k, v in real(path).items() if k != "created"}
    made = (P("/m") / T(t"p{p}") / T(t"{k}.csv")).ensures(File, Exists)
    runs = Runs(Step(made=made), key=["k"], open=["p"])
    for n, how in ((0, Produced), (1, Unverified), (2, Unverified)):
        with runs.enter(k=1, fs=FsspecFS(fs)) as run:
            if n == 2:
                fs.rm("/m/p1/1.csv")
            run.at(made, p=1)
            fs.pipe("/m/p1/1.csv", b"x")
        assert kinds(run, made) == [how]


def test_a_link_to_nothing_is_something(tmp_path):
    os.symlink(tmp_path / "gone", tmp_path / "link")
    assert (
        _look(tmp_path / "gone", None) is None and _look(tmp_path / "link", None) == ()
    )


# -- a family that a run reads -----------------------------------------------------


def test_an_empty_family_is_whole_and_empty(env):
    """No directory, an empty one, and one that holds other things."""
    h, at = History(), env["root"]
    for make in (lambda: None, (at / "mid/p1").mkdir, (at / "mid/p1/x.txt").touch):
        (at / "mid").mkdir(exist_ok=True)
        make()
        with join.enter(root=at, p=1, history=h) as run:
            run[out].path.unlink(missing_ok=True)
            put(run[out].path)
        assert run.receipt.all(part) == ()
        assert len(h.gather(join, part, of=[{"root": at, "p": 1}])) == 0


def test_a_family_is_read_whole_unless_said_otherwise(env):
    h, at = History(), env["root"]
    one(h, at, 1), one(h, at, 2)
    with pytest.raises(PathExistsError, match=r"2\.csv.*part"):
        with join.enter(root=at, p=1, history=h) as run:
            run.at(part, k=1)
            put(run[out].path)
    with sample.enter(root=at, p=1, history=h) as run:
        run.at(part, k=1)
        with pytest.raises(ValueError, match="may leave"):
            run.unlisted(part)
        put(run[sample.step.paths["out"]].path)
    r = run.receipt
    assert r.unsearched == {"part"} and len(r.named(part)) == 1
    with pytest.raises(UnsettledError, match="did not look"):
        r.all(part)
    for port in (part, sample.step.paths["out"]):
        with pytest.raises(UnsettledError, match="may have left files"):
            h.gather(sample, port, of=[{"root": at, "p": 1}])
    one(h, at, 0)  # a file added to what it did not claim to have read
    assert h.since(r).stands
    one(h, at, 1)
    assert {d.port for d in h.since(r).doubts} == {"part"}


def test_a_family_that_other_runs_read_too_is_read_whole(env):
    """No key is in its name, so it is not this run's own. It is all to be read."""
    every = (P(root) / "in" / T(t"{p}.csv")).requires(File, Exists, Readable)
    runs = Runs(Step(all=every, out=extra), key=["k"], open=["p"])
    assert not runs.owns("all")
    with pytest.raises(PathExistsError):
        with runs.enter(env) as run:
            run.at(every, p=1)
            put(run[extra].path)
    with runs.enter(env) as run:
        for n in range(3):
            run.at(every, p=n)
        put(run[extra].path, "again")
    assert len(run.receipt.all(every)) == 3


def test_a_file_of_the_family_that_went_before_it_was_named(env):
    h, at = History(), env["root"]
    one(h, at, 1), one(h, at, 2)
    with pytest.raises(MissingPathError, match="gone without"):
        with join.enter(root=at, p=1) as run:
            Path(MID.resolve(root=at, k=2, p=1)).unlink()
            run.at(part, k=1)
            put(run[out].path)


def test_a_file_named_by_another_path_of_the_step_is_not_named_by_this_one(env):
    """Else `all` would leave it out."""
    clear = Runs(Step(new=mid, old=part), key=["k"], open=["p"])
    put(MID.resolve(env, p=1))
    with pytest.raises(PathExistsError):
        with clear.enter(env) as run:
            run.at(part, p=1)


def test_partial_is_only_of_what_is_read():
    for name in ("src", "mid"):  # one file, and one that is made
        with pytest.raises(ValueError, match="partial"):
            Runs(split.step, key=["k"], open=["p"], partial=[name])
    with pytest.raises(ValueError, match="partial"):
        Runs(split.step, key=["k"], open=["p"], partial=["nope"])


def denied(monkeypatch, where):
    real = os.scandir

    def scandir(path="."):
        if str(path) == str(where):
            raise PermissionError(13, "denied", str(path))
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)


@pytest.mark.parametrize("when", ["entry", "exit"])
def test_a_directory_that_cannot_be_read_is_not_empty(env, monkeypatch, when):
    h, at = History(), env["root"]
    one(h, at, 1), one(h, at, 2)
    with pytest.raises(IndeterminateError, match="not known"):
        with monkeypatch.context() as m:
            if when == "entry":
                denied(m, at / "mid/p1")
            with join.enter(root=at, p=1, history=h) as run:
                run.at(part, k=1)
                put(run[out].path)
                denied(m, at / "mid/p1")
    with pytest.raises(UnsettledError):
        h.gather(join, part, of=[{"root": at, "p": 1}])


def test_a_link_whose_target_cannot_be_examined(env, monkeypatch):
    at, real = env["root"], os.stat
    (at / "mid").mkdir()
    os.symlink(at / "far", at / "mid/p2")

    def stat(path, **kw):
        if str(path) == str(at / "mid/p2") and kw.get("follow_symlinks", True):
            raise PermissionError(13, "denied", str(path))
        return real(path, **kw)

    monkeypatch.setattr(os, "stat", stat)
    with pytest.raises(IndeterminateError):
        with split.enter(env):
            pass


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="root reads all")
def test_a_directory_closed_to_the_user(env):
    at = env["root"]
    one(History(), at, 1)
    for mode in (0o000, 0o300, 0o600):  # none, not listed, listed and not entered
        (at / "mid/p1").chmod(mode)
        try:
            with pytest.raises(ConditionError):
                with join.enter(root=at, p=1) as run:
                    put(run[out].path)
        finally:
            (at / "mid/p1").chmod(0o700)


def test_a_store_that_hides_a_listing():
    """`find` leaves out a prefix that it may not list, and a listing kept from
    before leaves out what was written since."""
    fsspec = pytest.importorskip("fsspec")
    from wend.fs import FsspecFS

    fs = fsspec.filesystem("memory", skip_instance_cache=True)
    fs.store, fs.pseudo_dirs = {}, [""]
    fs.pipe("/m/a/1.csv", b"x")
    p_ = Param("p")
    every = (P("/m") / T(t"{p_}") / T(t"{k}.csv")).requires(File, Exists)
    runs = Runs(Step(all=every), key=[], open=["p", "k"])
    real = fs.ls

    def ls(path, detail=True, **kw):
        if path.strip("/") == "m/a":
            raise PermissionError(path)
        return real(path, detail=detail, **kw)

    fs.ls = ls
    with pytest.raises(IndeterminateError):
        with runs.enter(fs=FsspecFS(fs)):
            pass
    kept: dict[str, list] = {}  # as s3fs keeps what it listed

    def cached(path, detail=True, **kw):
        if path not in kept:
            kept[path] = real(path, detail=True, **kw)
        return kept[path] if detail else [x["name"] for x in kept[path]]

    fs.ls, fs.invalidate_cache = cached, lambda path=None: kept.clear()
    with pytest.raises(PathExistsError, match="2.csv"):
        fs.pipe("/m/a/note.txt", b"x")
        fs.rm("/m/a/1.csv")
        with runs.enter(fs=FsspecFS(fs)):
            other = fsspec.filesystem("memory", skip_instance_cache=True)
            other.store = fs.store  # another client of it
            other.pipe("/m/a/2.csv", b"x")


def test_a_filesystem_that_cannot_say_gives_no_whole(env):
    """The protocol lets a filesystem list what it cannot read as empty."""
    from wend.fs import LocalFS

    class Mine(LocalFS):
        pass

    h = History()
    with split.enter(env, history=h, fs=Mine()) as run:
        put(run.at(mid, p=1).path)
    assert run.receipt.unsearched == {"mid"}
    with pytest.raises(UnsettledError):
        h.gather(split, mid, of=[env])


# -- what the review of PR 169 found -------------------------------------------------


def test_a_stale_file_set_aside_and_put_back_is_not_made(env):
    path = put(MID.resolve(env, p=1), "stale")
    every = (P(root) / "loose" / T(t"{p}.csv")).ensures(File, Exists)
    shared = put(env["root"] / "loose" / "1.csv", "stale")
    settle()
    both = Runs(Step(src=src, mid=mid, loose=every), key=["k"], open=["p"])
    with both.enter(env) as run:
        for port, f in ((mid, path), (every, shared)):
            aside = f.rename(f.with_suffix(".old"))
            run.at(port, p=1)
            aside.rename(f)
    assert kinds(run, mid) == kinds(run, every) == [Unverified]


def test_a_family_read_and_then_deleted_is_read_whole(env):
    eaten = MID.requires(File, Exists, Readable).ensures(Absent)
    eat = Runs(Step(src=eaten, out=out), key=["p"], open=["k"])
    h, at = History(), env["root"]
    one(h, at, 1), one(h, at, 2)
    with pytest.raises(MissingPathError, match=r"2\.csv.*gone without"):
        with eat.enter(root=at, p=1, history=h) as run:
            put(run[out].path)
            run.at(eaten, k=1).path.unlink()
            Path(MID.resolve(root=at, k=2, p=1)).unlink()


def test_a_link_to_a_directory_that_is_not_there(env):
    """It may be a disk that is not mounted. A link to a file is another matter:
    it is there, and has to be named."""
    at = env["root"]
    (at / "mid").mkdir()
    os.symlink(at / "far", at / "mid/p1")
    with pytest.raises(IndeterminateError):
        with join.enter(root=at, p=1):
            pass
    with pytest.raises(IndeterminateError):  # met on the way, not asked for
        with split.enter(env):
            pass
    (at / "far").mkdir()
    os.symlink(at / "nowhere", at / "far/2.csv")
    with pytest.raises(PathExistsError):
        with join.enter(root=at, p=1) as run:
            put(run[out].path)


def test_what_is_written_in_a_directory_does_not_show_in_it(tmp_path):
    folder = P(root) / "d"
    inside = (P(root) / "d" / T(t"{k}.csv")).ensures(File, Exists)
    listed, kept = folder.requires(Dir, Exists, Listable), folder.ensures(Dir, Exists)
    reads, makes = Runs(Step(d=listed), key=[]), Runs(Step(d=kept), key=[])
    fill, h = Runs(Step(f=inside), key=["k"]), History()
    put(tmp_path / "d" / "1.csv")
    settle()
    for fails in (False, True):
        with reads.enter(root=tmp_path, history=h) as run:
            with contextlib.suppress(ZeroDivisionError):
                with fill.enter(root=tmp_path, k=1, history=h) as other:
                    (tmp_path / "d" / "1.csv").write_text("other")
                    1 / (not fails)
        assert other.state == ("aborted" if fails else "sealed")
        assert kinds(run, listed) == [Unverified]
    with makes.enter(root=tmp_path, history=h) as run:
        run.keep(kept)
        with fill.enter(root=tmp_path, k=1, history=h):
            (tmp_path / "d" / "1.csv").write_text("again")
    assert kinds(run, kept) == [Unverified]
    own = Runs(Step(d=kept, f=inside), key=["k"])
    with own.enter(root=tmp_path, k=1, history=h) as run:
        run.keep(kept)
        (tmp_path / "d" / "1.csv").write_text("and again")
    assert kinds(run, kept) == [Unverified]


STATE = P(root) / "state.json"
state = STATE.requires(File, Exists, Writable).ensures(File, Exists)
update = Runs(Step(s=state, out=extra), key=["k"])


def test_a_write_in_place_is_of_the_run_that_did_it(env, tmp_path):
    h, at, ledger = History(), env["root"], Ledger(tmp_path / "ledger.jsonl")
    put(at / "state.json")
    settle()
    with update.enter(env, history=h) as run:
        put(run[extra].path)
        with update.enter({**env, "k": 2}, history=h) as other:
            put(other[extra].path)
            put(other[state].path, "by the other")
    assert kinds(run, state) == kinds(other, state) == [Unverified]
    run.receipt.record(ledger)
    assert [Path(x.path).name for x in ledger.records()] == ["1.csv"]
    with pytest.raises(UnsettledError):
        h.gather(update, state, of=[env])
    with update.enter({**env, "k": 0}, history=h) as alone:
        put(alone[extra].path)
        put(alone[state].path, "by this one alone")
    assert kinds(alone, state) == [Produced]


def test_an_output_that_promises_nothing_is_not_vouched_for(env):
    """Left as it was, it may be stale. That is no fault, but it is not whole."""
    h, at = History(), env["root"]
    put(at / "x.csv"), put(at / "state.json")
    settle()
    for port in (
        (P(root) / "x.csv").requires(Creatable),
        (P(root) / "x.csv").requires(Writable),
        state,
    ):
        runs = Runs(Step(o=port), key=[])
        with runs.enter(root=at, history=h) as run:
            pass
        assert kinds(run, port) == [Unverified]
        with pytest.raises(UnsettledError, match="unverified"):
            h.gather(runs, port, of=[{"root": at}])
        with runs.enter(root=at, history=h) as run:
            run.keep(port)
        assert kinds(run, port) == [Retained]


def deleted(h, at, n):
    with drop.enter(root=at, k=n, p=1, history=h):
        Path(MID.resolve(root=at, k=n, p=1)).unlink(missing_ok=True)


FINAL = P(root) / "final" / T(t"{p}.csv")
OUTS = {"join": out, "sample": sample.step.paths["out"]}


def finish(h, at, port):
    """A second step, which reads what the first made, and a third."""
    read, last = port.requires(File, Exists, Readable), FINAL.ensures(File, Exists)
    end = (P(root) / "end" / T(t"{p}.csv")).ensures(File, Exists)
    two = Runs(Step(src=read, out=last), key=["p"])
    three = Runs(Step(src=FINAL.requires(File, Exists, Readable), out=end), key=["p"])
    for runs, made in ((two, last), (three, end)):
        with runs.enter(root=at, p=1, history=h) as run:
            put(run[made].path, os.urandom(4).hex())
    return [lambda: h.gather(two, last, of=[{"root": at, "p": 1}]),
            lambda: h.gather(three, end, of=[{"root": at, "p": 1}])]  # fmt: skip


@pytest.mark.parametrize("how", ["whole", "sample", "unverified", "aborted", "again"])
def test_a_whole_rests_on_whole_ones_all_the_way_back(env, how):
    h, at = History(), env["root"]
    one(h, at, 1)
    runs = sample if how == "sample" else join
    made = OUTS["sample" if how == "sample" else "join"]
    with contextlib.suppress(ZeroDivisionError):
        if how == "unverified":
            put(at / "out/1.csv")
        with runs.enter(root=at, p=1, history=h) as run:
            run.at(part, k=1)
            if how != "unverified":
                put(run[made].path)
            1 / (how not in ("aborted", "again"))
    if how == "again":  # what the one that failed left is written over
        with runs.enter(root=at, p=1, history=h) as run:
            run.at(part, k=1)
            put(run[made].path, "all of it")
    asks = finish(h, at, OUTS["sample" if how == "sample" else "join"])
    for ask in asks:
        if how in ("whole", "again"):
            assert len(ask()) == 1
            continue
        why = {"sample": "rests on.*left files", "unverified": "rests on.*unverified",
               "aborted": "aborted> may have left"}[how]  # fmt: skip
        with pytest.raises(UnsettledError, match=why):
            ask()


@pytest.mark.parametrize("fails", [False, True])
def test_a_whole_rests_on_no_run_that_read_what_was_being_written(env, fails):
    """The second step's own input stands. What that was made from was written
    by a run that was still open, and could have written it again."""
    h, at = History(), env["root"]
    with contextlib.suppress(ZeroDivisionError):
        with split.enter(env, history=h) as run:
            put(run.at(mid, p=1).path)
            settle()  # so that it shows no later change
            with join.enter(root=at, p=1, history=h) as joined:
                joined.at(part, k=1)
                put(joined[out].path)
            1 / (not fails)
    for ask in finish(h, at, out):
        with pytest.raises(UnsettledError, match="> may have left"):
            ask()


def test_a_whole_rests_on_what_was_read_and_not_on_what_came_after(env):
    h, at = History(), env["root"]
    one(h, at, 1)
    with join.enter(root=at, p=1, history=h) as run:
        run.at(part, k=1)
        put(run[out].path)
    second, _ = finish(h, at, out)
    put(MID.resolve(env, p=1))
    with split.enter(env, history=h) as again:
        again.at(mid, p=1)
    assert kinds(again, mid) == [Unverified]
    assert len(second()) == 1  # its input stands, and that is what it is made of
    with pytest.raises(UnsettledError, match="part"):  # which is out of date
        h.gather(join, out, of=[{"root": at, "p": 1}])


MADE, LEFT = P(root) / "m" / T(t"{k}.csv"), P(root) / "n" / T(t"{k}.csv")
made_, left_ = MADE.ensures(File, Exists), LEFT.requires(Creatable)
pair = Runs(Step(src=src, made=made_, left=left_), key=["k"])


def test_each_file_of_a_run_is_asked_about(env):
    """One that it made says nothing of another that it left as it was."""
    h, at = History(), env["root"]
    put(at / "n/1.csv", "stale")
    settle()
    with pair.enter(env, history=h) as run:
        put(run[made_].path)
    assert kinds(run, made_) == [Produced] and kinds(run, left_) == [Unverified]
    g = Param("g")
    read = (P(root) / g / T(t"{k}.csv")).requires(File, Exists, Readable)
    last = (P(root) / "last" / T(t"{g}-{k}.csv")).ensures(File, Exists)
    copy = Runs(Step(src=read, out=last), key=["g", "k"])
    for name in "mn":
        with copy.enter(env, g=name, history=h) as run:
            put(run[last].path)
    both = Runs(
        Step(a=MADE.requires(File, Exists), b=LEFT.requires(File, Exists), o=extra),
        key=["k"],
    )
    with both.enter(env, history=h) as run:
        put(run[extra].path)
    with pytest.raises(UnsettledError, match="rests on.*unverified"):
        h.gather(both, extra, of=[env])
    assert len(h.gather(copy, last, of=[{**env, "g": "m"}])) == 1
    for of in ("n", "mn", "nm"):
        with pytest.raises(UnsettledError, match="rests on.*unverified"):
            h.gather(copy, last, of=[{**env, "g": name} for name in of])
    for of in ([made_, left_], [left_, made_]):  # and of a run asked for itself
        with pytest.raises(UnsettledError):
            [h.gather(pair, port, of=[env]) for port in of]


@pytest.mark.parametrize("needs", [(Writable,), (Creatable,), (File, Exists, Writable)])
def test_what_is_added_to_is_an_input(env, needs):
    """A change does not show that the run wrote all that is there."""
    h, at = History(), env["root"]
    begun = Runs(Step(o=made_), key=["k"])
    more = MADE.requires(*needs)
    add = Runs(Step(o=more), key=["k"])

    def go(n):
        settle()
        with add.enter(root=at, k=n, history=h) as run:
            with open(MADE.resolve(root=at, k=n), "a") as f:
                f.write("more")
        assert kinds(run, more) == [Produced]
        return h.gather(add, more, of=[{"root": at, "k": n}])

    put(MADE.resolve(root=at, k=0))  # from before the history
    assert len(go(0)) == 1
    with begun.enter(root=at, k=1, history=h) as run:
        put(run[made_].path)
    assert len(go(1)) == 1
    with pytest.raises(ZeroDivisionError):
        with begun.enter(root=at, k=2, history=h) as run:
            put(run[made_].path, "half")
            raise ZeroDivisionError
    with pytest.raises(UnsettledError, match="aborted> may have left"):
        go(2)
    if File in needs:
        return
    with pytest.raises(ZeroDivisionError):  # nothing was there to add to
        with begun.enter(root=at, k=3, history=h):
            raise ZeroDivisionError
    (at / "m").mkdir(exist_ok=True)
    if needs == (Creatable,):
        assert len(go(3)) == 1
    with pytest.raises(ZeroDivisionError):
        with begun.enter(root=at, k=4, history=h) as run:
            put(run[made_].path, "all")
            raise ZeroDivisionError
    settle()
    with add.enter(root=at, k=4, history=h) as run:
        run.keep(more)  # taken at its word
    assert len(h.gather(add, more, of=[{"root": at, "k": 4}])) == 1


def test_a_file_that_another_run_may_have_deleted(env):
    h, at = History(), env["root"]
    other = Runs(Step(o=(P(root) / "x.csv").ensures(Absent)), key=[])
    gone = (P(root) / "x.csv").ensures(Absent)
    perhaps = (P(root) / "x.csv").requires(Creatable)
    for port in (gone, perhaps):
        for beside in (False, True):
            path = put(at / "x.csv")
            runs = Runs(Step(o=port, e=extra), key=["k"])
            with runs.enter(env, history=h) as run:
                put(run[extra].path, os.urandom(4).hex())
                if beside:
                    with other.enter(root=at, history=h):
                        path.unlink()
                else:
                    path.unlink()
            assert kinds(run, port) == [Unverified if beside else Observed]


def test_a_shared_directory_not_read_at_the_entry_vouches_for_nothing(env, monkeypatch):
    (env["root"] / "loose").mkdir()
    with monkeypatch.context() as m:
        denied(m, env["root"] / "loose")
        run_ = naive.enter(env)
        run = run_.__enter__()
    put(run.at(loose, p=1).path)
    run_.__exit__(None, None, None)
    assert kinds(run, loose) == [Unverified]


def test_a_file_in_the_place_of_a_directory_is_no_empty_one(env):
    put(env["root"] / "mid/p1")
    with pytest.raises(IndeterminateError):
        with join.enter(root=env["root"], p=1):
            pass


def test_a_directory_rests_on_all_that_is_in_it(env):
    h, at = History(), env["root"]
    one(h, at, 1), one(h, at, 2)
    folder = (P(root) / "some").requires(Dir, Exists, Listable)
    end = (P(root) / "end.csv").ensures(File, Exists)
    runs, some = Runs(Step(d=folder, out=end), key=[]), OUTS["sample"]
    with sample.enter(root=at, p=1, history=h) as run:
        run.at(part, k=1)
        put(run[some].path)
    with runs.enter(root=at, history=h) as run:
        put(run[end].path)
    with pytest.raises(UnsettledError, match="rests on"):
        h.gather(runs, end, of=[{"root": at}])


def test_what_is_asked_of_gather_is_read_first(env):
    h, at = History(), env["root"]

    def lazy():
        one(h, at, 1)
        yield {"root": at, "k": 1}
        deleted(h, at, 1)
        one(h, at, 2)
        yield {"root": at, "k": 2}

    with pytest.raises(UnsettledError, match="may have changed"):
        h.gather(split, mid, of=lazy())
    with pytest.raises(ValueError, match="no runs"):
        h.gather(split, mid, of=[])


def test_one_key_of_two_texts_is_not_taken_for_the_other(tmp_path):
    k_ = Param("k")
    made = (P(root) / T(t"{k_}.csv")).ensures(File, Exists)
    runs, h = Runs(Step(o=made), key=["k"]), History()
    for v in (1, 1.0):
        with runs.enter(root=tmp_path, k=v, history=h) as run:
            put(run[made].path)
    assert [
        o.path.name for o in h.gather(runs, made, of=[{"root": tmp_path, "k": 1.0}])
    ] == ["1.0.csv"]
    with pytest.raises(UnsettledError, match="k=1: not entered>, but"):
        h.gather(runs, made, of=[{"root": tmp_path, "k": 1}])


# -- a receipt is a record ------------------------------------------------------------


def test_a_receipt_is_not_altered_nor_made_by_hand(env):
    h = History()
    r = one(h, env["root"], 1).receipt
    (made,) = r.all(mid)
    with pytest.raises(dataclasses.FrozenInstanceError):
        r.outcomes = ()
    for b in (r.bindings, made.bindings):
        with pytest.raises(TypeError):
            b["k"] = 2
    with pytest.raises(UnsettledError, match="not the receipt"):
        h.since(dataclasses.replace(r, unsearched=frozenset()))
    assert r.assumptions == SEEN > h.since(r).assumptions == CLOSED > STATIC
    with pytest.raises(TypeError, match="stands"):
        bool(h.since(r))


def test_looking_again_does_not_restore_a_receipt(env):
    h, at = History(), env["root"]
    of = [{"root": at, "k": 1}]
    r = one(h, at, 1).receipt
    with drop.enter(root=at, k=1, p=1, history=h):
        Path(MID.resolve(root=at, k=1, p=1)).unlink()
    put(MID.resolve(root=at, k=1, p=1))  # there again, the same to look at
    assert mid.confirmed(root=at, k=1, p=1).path.exists()  # an observation
    assert not h.since(r).stands and isinstance(r.all(mid)[0], Produced)
    with pytest.raises(UnsettledError):
        h.gather(split, mid, of=of)
    settle()
    with split.enter(root=at, k=1, history=h) as run:
        run.keep(mid, p=1)
    whole = h.gather(split, mid, of=of)
    assert isinstance(whole, Whole) and whole.receipts == (run.receipt,)
    assert [type(o) for o in whole] == [Retained]  # not said to be made again
    assert not h.since(r).stands


def test_a_whole_is_of_the_inputs_as_they_are(env):
    """What a joined file was made from may go, but not be written since."""
    h, at = History(), env["root"]
    one(h, at, 1)
    with join.enter(root=at, p=1, history=h) as run:
        run.at(part, k=1)
        put(run[out].path)
    of = [{"root": at, "p": 1}]
    with drop.enter(root=at, k=1, p=1, history=h):
        Path(MID.resolve(root=at, k=1, p=1)).unlink()
    assert not h.since(run.receipt).stands and len(h.gather(join, out, of=of)) == 1
    one(h, at, 2, fail=True)
    with pytest.raises(UnsettledError, match="part"):
        h.gather(join, out, of=of)


def test_an_unverified_file_is_not_part_of_a_whole(env):
    h, at = History(), env["root"]
    put(MID.resolve(env, p=1))
    with split.enter(env, history=h) as run:
        run.at(mid, p=1)
    assert kinds(run, mid) == [Unverified]
    with pytest.raises(UnsettledError, match="unverified: it was there"):
        h.gather(split, mid, of=[{"root": at, "k": 1}])


def test_a_run_not_yet_entered_changes_nothing(env, monkeypatch):
    """While its entry is checked, a run casts no doubt that a refusal would
    have to take back."""
    from wend._experimental.data_steps import Run

    h, at = History(), env["root"]
    r, seen = one(h, at, 1).receipt, []
    real = Run._enter
    monkeypatch.setattr(
        Run, "_enter", lambda self: (real(self), seen.append(h.since(r).stands))
    )
    with drop.enter(root=at, k=1, p=1, history=h):
        assert not h.since(r).stands
        Path(MID.resolve(root=at, k=1, p=1)).unlink()
    assert seen == [True]


def test_the_ledger_is_told_only_what_the_run_did(env, tmp_path):
    ledger = Ledger(tmp_path / "ledger.jsonl")
    put(MID.resolve(env, p=1))
    settle()
    put(MID.resolve(env, p=2))
    with split.enter(env) as run:
        run.keep(mid, p=1)
        run.at(mid, p=2)
        put(run.at(mid, p=3).path)
    run.receipt.record(ledger)
    assert [x.bindings["p"] for x in ledger.records()] == [3]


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
    assert h.since(r).stands  # another key's files are never its own
    with drop.enter(root=at, k=2, p=1, history=h) as gone:
        Path(MID.resolve(root=at, k=2, p=1)).unlink()
    assert h.since(r).stands
    with drop.enter(root=at, k=1, p=1, history=h) as gone:
        Path(MID.resolve(root=at, k=1, p=1)).unlink()
    assert [(d.port, d.by, d.path) for d in h.since(r).doubts] == [("mid", gone, "old")]


def test_a_failed_run_may_have_changed_what_it_declares(env):
    """data-dependent-outcomes: an abort is an outcome, with effects."""
    h, at = History(), env["root"]
    r = one(h, at, 1).receipt
    with pytest.raises(ZeroDivisionError):
        with drop.enter(root=at, k=1, p=1, history=h):
            Path(MID.resolve(root=at, k=1, p=1)).unlink()
            raise ZeroDivisionError
    assert not h.since(r).stands
    with pytest.raises(UnsettledError, match="may have changed"):
        h.gather(split, mid, of=[{"root": at, "k": 1}])


def test_a_run_refused_at_entry_changed_nothing(env):
    h, at = History(), env["root"]
    r = one(h, at, 1).receipt
    (at / "in" / "1.csv").unlink()
    with pytest.raises(MissingPathError):
        split.enter(root=at, k=1, history=h).__enter__()
    assert h.since(r).stands
    assert len(h.gather(split, mid, of=[{"root": at, "k": 1}])) == 1


def test_a_run_still_open_counts(env):
    h, at = History(), env["root"]
    r = one(h, at, 1).receipt
    with drop.enter(root=at, k=1, p=1, history=h) as run:
        assert [d.by for d in h.since(r).doubts] == [run]
        Path(MID.resolve(root=at, k=1, p=1)).unlink()


def test_a_path_that_says_nothing_is_refused(env):
    """What a run did there could be neither counted nor credited."""
    for bare in (MID, MID.requires(File), P(root) / "mid"):
        with pytest.raises(ValueError, match="does not say"):
            Runs(Step(d=bare, out=out), key=[], open={"k", "p"} & bare.param_names)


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
    assert h.since(run.receipt).stands
    late = one(h, at, 2)
    assert {(d.port, d.by) for d in h.since(run.receipt).doubts} == {("part", late)}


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
    """The files there really are, and who wrote each last and when: kept beside the disk
    by the test, and asked nothing of wend."""

    def __init__(self, at: Path) -> None:
        self.at, self.now, self.files, self.by = at, 0, {}, {}

    def write(self, rel, by=None):
        self.now += 1
        self.by[rel] = by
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
    "sample": lambda b, r: r == f"some/{b['p']}.csv",
}
ENDS = (Produced, Retained, Unverified, Observed)
RUNS = {
    "sample": sample,
    "split": split,
    "join": join,
    "drop": drop,
    "maybe": maybe,
    "naive": naive,
}


def trace(at: Path, rnd: random.Random, *, honest: bool = True) -> dict[str, int]:
    """Runs of five steps, overlapping, that may lie about what they wrote or
    fail anywhere. After every event, each receipt is held against the world."""
    w, h, count = (
        World(at),
        History(),
        dict.fromkeys(
            ("sealed", "stands", "whole", "false", *(x.__name__ for x in ENDS)), 0
        ),
    )
    for n in range(3):
        w.write(f"in/{n}.csv")
    live, sealed, doubted = [], [], set()

    def actions(name, b, run):
        """What a body may do next: (what it does, whether it tells)."""
        done = {r for r, by in w.by.items() if by is run}
        if name in ("split", "naive"):
            x = rnd.randrange(3)
            rel = f"mid/p{x}/{b['k']}.csv" if name == "split" else f"loose/{x}.csv"
            port = mid if name == "split" else loose
            if rnd.random() < 0.8 and rel in w.files and rel not in done:
                return None, lambda: run.keep(port, p=x)
            return rel, lambda: run.at(port, p=x)
        if name in ("join", "sample"):
            left = [r for r in w.files if r.startswith(f"mid/p{b['p']}/")]
            if left and rnd.random() < 0.7:
                x = rnd.choice(left)
                return None, lambda: run.at(part, k=int(Path(x).stem))
            to = "out" if name == "join" else "some"
            return f"{to}/{b['p']}.csv", lambda: None
        if name == "maybe":
            return f"extra/{b['k']}.csv", lambda: run.at(extra)
        return f"mid/p{b['p']}/{b['k']}.csv", None  # drop: a deletion

    for _ in range(80):
        roll = rnd.random()
        if rnd.random() < 0.05:
            settle()
        if not honest and roll < 0.1 and w.files:  # someone else, undeclared
            rel = rnd.choice(sorted(w.files))
            w.delete(rel) if rnd.random() < 0.5 else w.write(rel)
        elif roll < 0.35 and len(live) < 3:
            name = rnd.choice(sorted(RUNS))
            b = {n: rnd.randrange(3) for n in RUNS[name].key}
            cm = RUNS[name].enter(root=at, history=h, **b)
            with contextlib.suppress(UnsettledError, MissingPathError):
                then = dict(w.files)
                live.append((name, b, cm, cm.__enter__(), then))
        elif roll < 0.8 and live:
            name, b, _, run, _ = rnd.choice(live)
            rel, tell = actions(name, b, run)
            if tell is None:
                w.delete(rel)
            else:
                if rel and rnd.random() < 0.9:
                    w.write(rel, run)
                if rnd.random() < 0.95:
                    with contextlib.suppress(FileExistsError, MissingPathError):
                        tell()
        elif live:
            name, b, cm, run, entry = live.pop(rnd.randrange(len(live)))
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
                for o in r.outcomes:
                    rel = str(o.path.relative_to(at))
                    count[type(o).__name__] += 1
                    if isinstance(o, Produced):  # this run wrote what is there
                        count["false"] += w.by[rel] is not run
                    elif isinstance(o, Retained):  # and here nobody did
                        count["false"] += w.files[rel] != entry[rel]
                sealed.append((name, b, r, {x: w.files[x] for x in there}))
                count["sealed"] += 1
            else:
                with pytest.raises(UnsettledError):
                    _ = run.receipt
        for name, b, r, then in sealed:
            if not h.since(r).stands:
                doubted.add(id(r))
                continue
            assert id(r) not in doubted  # no receipt is ever good again
            # Nothing it says has changed: not one file, nor what is there.
            now = {x: w.files.get(x) for x in then}
            now |= w.under(lambda x: FAMILY[name](b, x))
            now.pop(None, None)
            if now == then:
                count["stands"] += 1
            else:
                count["false"] += 1
        with contextlib.suppress(UnsettledError):
            of = [{"root": at, "k": n} for n in rnd.sample(range(3), 2)]
            whole = h.gather(split, mid, of=of)
            assert not any(isinstance(o, Unverified) for o in whole)
            got = {str(o.path.relative_to(at)) for o in whole}
            want = w.under(lambda x: any(FAMILY["split"](b, x) for b in of))
            count["whole" if got == want.keys() else "false"] += 1
        with contextlib.suppress(UnsettledError):
            # A joined file is of all the parts there are now, as they are now;
            # a part deleted since is no loss to it.
            (o,) = h.gather(join, out, of=[{"root": at, "p": 1}])
            (r,) = h.gather(join, out, of=[{"root": at, "p": 1}]).receipts
            read = next(then for *_, x, then in sealed if x is r)
            now = w.under(lambda x: x.startswith("mid/p1/"))
            count["false"] += not now.items() <= read.items()
            count["joined"] = count.get("joined", 0) + 1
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
    total = many(tmp_path, range(12))
    assert total["false"] == 0
    assert min(total["sealed"], total["stands"]) > 60 and total["whole"] > 5, total
    assert min(total[x.__name__] for x in ENDS) > 0 and total["joined"], total


def test_the_closed_world_is_needed(tmp_path):
    assert many(tmp_path, range(3), honest=False)["false"] > 0


def test_the_rules_alone_are_sound():
    """Those of semantics.md, in worlds with no path in them."""
    kept = model.worlds(300)
    assert kept["false"] == 0 and min(kept["whole"], kept["retained"]) > 10, kept
    for a in ("closed world", "effects end with the run", "declared effects"):
        assert model.worlds(100, a)["false"], a


def test_every_verdict_is_what_the_rules_give(tmp_path):
    for seed in range(8):
        events = record.record(tmp_path / str(seed), random.Random(seed))
        model.replay({"id": seed, "events": events})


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
            if Exists not in pre[i % 4] and post[i // 4] in ((), pre[i % 4]):
                continue  # it does not say what is done there, and is refused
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


def test_the_taxi_lake_purges_nothing_on_a_sample(tmp_path):
    """The same compaction, declared to take only some of a month's files."""
    h, sources = History(), taxi.made_up(tmp_path)
    whole = [{"lake": tmp_path, **s} for s in sources]
    for source in whole:
        with taxi.partition.enter(source, history=h) as run:
            taxi.split(run)
    jan = {"lake": tmp_path, "service": "green", "year": 2024, "month": 1}
    first = {"file_year": 2024, "file_month": 1}
    with pytest.raises(PathExistsError, match="from-2024-02"):
        with taxi.compact.enter(jan, history=h) as run:
            put(run[taxi.monthly].path, str(run.at(taxi.parts, first)))
    some = Runs(
        taxi.compact.step, key=taxi.compact.key, open=taxi.compact.open, partial=["src"]
    )
    with some.enter(jan, history=h) as run:
        put(run[taxi.monthly].path, str(run.at(taxi.parts, first)))
    with pytest.raises(UnsettledError, match="may have left files of"):
        h.gather(some, taxi.monthly, of=[jan])
    with pytest.raises(UnsettledError):
        taxi.delete(tmp_path, whole[0], h)
    assert taxi.RAW.resolve(whole[0]).exists()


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
    assert h.since(joined.receipt).stands
    with taxi.partition.enter({"lake": tmp_path, **sources[1]}, history=h) as run:
        taxi.split(run)  # February's file holds a trip of January
    assert {d.port for d in h.since(joined.receipt).doubts} == {"src"}
    with pytest.raises(UnsettledError, match="src"):  # out of date, though whole
        h.gather(taxi.compact, taxi.monthly, of=[jan])
    with pytest.raises(UnsettledError, match="src"):
        taxi.delete(tmp_path, {"lake": tmp_path, **sources[0]}, h)


def test_the_taxi_lake_keeps_a_raw_file_fetched_again(tmp_path):
    h, sources = History(), taxi.made_up(tmp_path)
    feb = {"lake": tmp_path, **sources[1]}
    fetched = taxi.RAW.ensures(File, Exists)
    fetch = Runs(Step(new=fetched), key=taxi.SOURCE)
    real, gone = taxi.drop, []

    def drop(source, *given):
        if source == feb:
            with fetch.enter(source, history=h) as run:
                put(run[fetched].path, "not read by anyone")
        real(source, *given)
        gone.append(source)

    with pytest.MonkeyPatch.context() as m:
        m.setattr(taxi, "drop", drop)
        with pytest.raises(UnsettledError, match="no longer stands"):
            taxi.backfill(tmp_path, sources, h)
    assert len(gone) == 1 and taxi.RAW.resolve(feb).exists()


def test_the_taxi_lake_purges_nothing_on_nothing(tmp_path):
    h, sources = History(), taxi.made_up(tmp_path)
    jan = {"lake": tmp_path, **sources[0]}
    with taxi.partition.enter(jan, history=h) as run:
        taxi.split(run)
    with pytest.raises(UnsettledError, match="not every month"):
        taxi.drop(jan, h.gather(taxi.partition, taxi.trips, of=[jan]), None, h)
    assert taxi.RAW.resolve(jan).exists()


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
    first, then = {"main": 0, "scholar": 0}, {"main": 1, "scholar": 1}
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
                    wiki.move(run, written[0], first, wiki.move_part, h)
        if run.state == "aborted":
            assert not h.since(written[0]).stands and h.since(written[1]).stands
            settle()
            with wiki.collect.enter(root=at, chunk=0, history=h) as run:
                wiki.move(run, written[0], first, wiki.move_part, h)
        with wiki.collect.enter(root=at, chunk=1, history=h) as run:
            wiki.move(run, written[1], then, wiki.move_part, h)
        for s in wiki.SETS:
            data = at / s / "data"
            got = sorted(
                str(f.relative_to(data)) for f in data.rglob("*.*") if f.is_file()
            )
            assert got == want[s]
            assert len((data / "manifest.jsonl").read_text().splitlines()) == 2


def test_a_move_takes_only_what_still_stands(tmp_path):
    numbers = {"main": 0, "scholar": 0}

    def written(h, at, n, kind="m"):
        with wiki.write.enter(root=at, chunk=n, history=h) as run:
            wiki.route(run, wiki.lines(n, kind), wiki.write_chunk)
        return run.receipt

    def moved(h, at, n, receipt):
        with wiki.collect.enter(root=at, chunk=n, history=h) as run:
            wiki.move(run, receipt, numbers, wiki.move_part, h)

    h, at = History(), tmp_path / "rewritten"
    r = written(h, at, 1)
    with pytest.raises(ZeroDivisionError):
        with wiki.write.enter(root=at, chunk=1, history=h):
            raise ZeroDivisionError
    with pytest.raises(UnsettledError, match="may have changed what"):
        moved(h, at, 1, r)
    h, at = History(), tmp_path / "lost"
    one_, two = written(h, at, 1), written(h, at, 2)
    moved(h, at, 1, one_)
    for o in two.all(wiki.LAYOUT["main"].tables):
        o.path.unlink()
    with pytest.raises(MissingPathError):  # not chunk 1's files, at that number
        moved(h, at, 2, two)

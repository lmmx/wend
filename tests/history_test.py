"""`wend.history`: what a run of a data-dependent step may be said to have done, and what
a later one may rely on. Every rule here is written out in docs/SEMANTICS.md §16."""

from __future__ import annotations

import json
import multiprocessing
import os
import signal
import subprocess
import sys
import textwrap
import threading
import time
from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pytest

from wend import (
    Absent,
    ConditionError,
    Creatable,
    Dir,
    Exists,
    File,
    IndeterminateError,
    Listable,
    MissingPathError,
    P,
    Param,
    PathExistsError,
    Readable,
    Step,
    T,
    WendWarning,
    Writable,
)
from wend.history import (
    History,
    Observed,
    Produced,
    Retained,
    Run,
    Runs,
    UnsettledError,
    Unverified,
    Whole,
    _change,
)


root, k, f = Param("root"), Param("k"), Param("f")
READ = (File, Exists, Readable)
A, B, C = (P(root) / d / k / T(t"{f}") for d in "abc")
read_a, make_b = A.requires(*READ), B.ensures(File, Exists)
read_b, make_c = B.requires(*READ), C.ensures(File, Exists)
gone_a = A.ensures(Absent)
one = P(root) / "one" / T(t"{k}.csv")
make_one, read_one = one.ensures(File, Exists), one.requires(*READ)

copy = Runs(Step(src=read_a, dst=make_b), key=["k"], open=["f"])
sample = Runs(Step(src=read_a, dst=make_b), key=["k"], open=["f"], partial=["src"])
onward = Runs(Step(src=read_b, dst=make_c), key=["k"], open=["f"])
merge = Runs(Step(src=read_b, dst=make_one), key=["k"], open=["f"])
purge = Runs(Step(old=gone_a), key=["k"], open=["f"])
total = P(root) / "total.csv"
make_total = total.ensures(File, Exists)
add = Runs(Step(src=read_one, dst=make_total), key=[], open=["k"])


def write(path: Path, text: str = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def settle() -> None:
    """Let the files so far be older than a tick of the filesystem's clock."""
    time.sleep(0.03)


def names(outcomes: Any) -> list[tuple[str, str]]:
    return [(o.path.name, type(o).__name__) for o in outcomes]


def do_copy(
    d: Path, history: History, key: str = "x", runs: Runs = copy, **kw: Any
) -> Run:
    with runs.enter(root=d, k=key, history=history, **kw) as run:
        for m in A.glob(root=d, k=key):
            text = run.at(read_a, f=m["f"]).path.read_text()
            write(run.at(make_b, f=m["f"]).path, text)
    return run


def of(d: Path, *keys: str) -> list[dict[str, Any]]:
    return [{"root": d, "k": key} for key in keys or ("x",)]


# -- the declaration -----------------------------------------------------------


def test_a_declaration_is_checked_against_its_step() -> None:
    step = Step(src=read_a, dst=make_b)
    for kw, message in (
        ({"key": ["nope"]}, "key: .* has no"),
        ({"key": ["k"], "open": ["k"]}, "both key and open"),
        ({"key": ["k"], "optional": ["nope"]}, "optional: .* has no"),
        ({"key": ["k"], "open": ["f"], "partial": ["dst"]}, "not a family"),
        ({"key": ["k", "f"], "partial": ["src"]}, "not a family"),
    ):
        with pytest.raises(ValueError, match=message):
            Runs(step, **kw)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="declared alike"):
        Runs(Step(a=read_a, b=read_a), key=["k"])
    with pytest.raises(ValueError, match="does not say what a run does"):
        Runs(Step(a=A.requires(File)), key=["k"])


def test_a_root_in_the_key_is_warned_of() -> None:
    with pytest.warns(WendWarning, match="'root' is a key and the root of dst"):
        runs = Runs(
            Step(dst=make_b), key=["root", "k"], open=["f"], shared_outputs=["dst"]
        )
    assert not runs.owns(make_b)
    assert copy.owns(make_b)


def test_open_parameters_are_not_given_on_entering(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="open: a run finds them"):
        with copy.enter(root=tmp_path, k="x", f="1"):
            raise AssertionError("entered")


# -- how each file ended -------------------------------------------------------


def test_a_rerun_that_leaves_a_file_behind_is_refused(tmp_path: Path) -> None:
    write(tmp_path / "a/x/1"), write(tmp_path / "a/x/2")
    history = History()
    first = do_copy(tmp_path, history)
    assert names(first.receipt.all(make_b)) == [("1", "Produced"), ("2", "Produced")]
    (tmp_path / "a/x/2").unlink()
    with pytest.raises(PathExistsError, match="the run did not name"):
        do_copy(tmp_path, history)
    with copy.enter(root=tmp_path, k="x", history=history) as run:
        run.at(read_a, f="1")
        write(run.at(make_b, f="1").path)
        for stale in run.unlisted(make_b):
            stale.unlink()
    assert names(run.receipt.all(make_b)) == [("1", "Produced")]


def test_a_file_made_must_change_or_be_kept(tmp_path: Path) -> None:
    write(tmp_path / "a/x/1")
    write(tmp_path / "b/x/1")
    settle()
    with pytest.raises(ConditionError, match="has not changed since"):
        with copy.enter(root=tmp_path, k="x") as run:
            run.at(read_a, f="1"), run.at(make_b, f="1")
    with copy.enter(root=tmp_path, k="x") as run:
        run.at(read_a, f="1")
        run.keep(make_b, f="1")
    assert names(run.receipt.all(make_b)) == [("1", "Retained")]
    with pytest.raises(ConditionError, match="was to be kept, and changed"):
        with copy.enter(root=tmp_path, k="x") as run:
            run.at(read_a, f="1")
            run.keep(make_b, f="1")
            write(tmp_path / "b/x/1", "longer")


def test_a_recent_time_shows_nothing(tmp_path: Path) -> None:
    """A file written just before the entry looks like one written since."""
    write(tmp_path / "a/x/1")
    write(tmp_path / "b/x/1")
    with copy.enter(root=tmp_path, k="x") as run:
        run.at(read_a, f="1"), run.at(make_b, f="1")
    (outcome,) = run.receipt.all(make_b)
    assert isinstance(outcome, Unverified)
    assert "nothing shows that it was written" in outcome.why


def test_a_failed_run_has_no_receipt(tmp_path: Path) -> None:
    write(tmp_path / "a/x/1")
    history = History()
    with (
        pytest.raises(RuntimeError),
        copy.enter(root=tmp_path, k="x", history=history) as run,
    ):
        raise RuntimeError
    assert run.state == "aborted"
    with pytest.raises(UnsettledError, match="has no receipt"):
        _ = run.receipt
    with pytest.raises(UnsettledError, match="aborted"):
        history.gather(copy, make_b, of(tmp_path))


def test_what_two_runs_may_have_written_is_neither_ones(tmp_path: Path) -> None:
    other = Runs(Step(dst=(P(root) / "b" / k / "1").ensures(File, Exists)), key=["k"])
    write(tmp_path / "a/x/1")
    history = History()
    with copy.enter(root=tmp_path, k="x", history=history) as run:
        run.at(read_a, f="1")
        write(run.at(make_b, f="1").path)
        with other.enter(root=tmp_path, k="x", history=history):
            write(tmp_path / "b/x/1", "theirs")
    (outcome,) = run.receipt.all(make_b)
    assert isinstance(outcome, Unverified)
    with pytest.raises(UnsettledError, match="unverified"):
        history.gather(copy, make_b, of(tmp_path))


# -- the families a run reads --------------------------------------------------


def test_every_input_must_be_read(tmp_path: Path) -> None:
    write(tmp_path / "a/x/1"), write(tmp_path / "a/x/2")
    with pytest.raises(PathExistsError, match="a file of .src. that the run did not"):
        with copy.enter(root=tmp_path, k="x") as run:
            run.at(read_a, f="1")
            write(run.at(make_b, f="1").path)


def test_no_input_at_all_is_a_whole_answer(tmp_path: Path) -> None:
    history = History()
    run = do_copy(tmp_path, history)
    assert run.receipt.all(read_a) == ()
    assert len(history.gather(copy, make_b, of(tmp_path))) == 0


def test_an_unreadable_directory_is_not_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(tmp_path / "a/x/1")
    real = os.scandir

    def scandir(path: Any) -> Any:
        if str(path).endswith("a/x"):
            raise PermissionError(13, "Permission denied", str(path))
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)
    with pytest.raises(IndeterminateError, match="could not be read"):
        with copy.enter(root=tmp_path, k="x"):
            raise AssertionError("entered")


def test_a_link_to_nowhere_is_not_empty(tmp_path: Path) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "a/x").symlink_to("/not/mounted")
    with pytest.raises((IndeterminateError, MissingPathError)):
        do_copy(tmp_path, History())


def test_a_sample_never_makes_a_whole(tmp_path: Path) -> None:
    write(tmp_path / "a/x/1"), write(tmp_path / "a/x/2")
    history = History()
    with sample.enter(root=tmp_path, k="x", history=history) as run:
        run.at(read_a, f="1")
        write(run.at(make_b, f="1").path)
    assert run.receipt.unsearched == {"src"}
    with pytest.raises(UnsettledError, match="is partial"):
        run.receipt.all(read_a)
    with pytest.raises(UnsettledError, match="may have left files of"):
        history.gather(sample, make_b, of(tmp_path))


def test_keeping_a_sample_does_not_make_it_a_whole(tmp_path: Path) -> None:
    """``keep`` says a file is up to date. The history knows it better: a run that may
    have left out some of the input wrote it."""
    write(tmp_path / "a/x/1")
    history = History()
    with sample.enter(root=tmp_path, k="x", history=history) as run:
        run.at(read_a, f="1")
        write(run.at(make_b, f="1").path)
    settle()
    for _ in range(2):  # kept, and then what was kept is kept again
        with copy.enter(root=tmp_path, k="x", history=history) as run:
            run.at(read_a, f="1")
            run.keep(make_b, f="1")
        with pytest.raises(UnsettledError, match="rests on .* may have left files"):
            history.gather(copy, make_b, of(tmp_path))
    do_copy(tmp_path, history)
    assert len(history.gather(copy, make_b, of(tmp_path))) == 1


def test_a_kept_file_of_a_failed_run_has_no_producer(tmp_path: Path) -> None:
    write(tmp_path / "a/x/1")
    history = History()
    with pytest.raises(RuntimeError):
        with copy.enter(root=tmp_path, k="x", history=history) as run:
            write(run.at(make_b, f="1").path)
            raise RuntimeError
    settle()
    with copy.enter(root=tmp_path, k="x", history=history) as run:
        run.at(read_a, f="1")
        run.keep(make_b, f="1")
    assert isinstance(run.receipt.all(make_b)[0], Retained)
    with pytest.raises(UnsettledError, match="no recorded producer"):
        history.gather(copy, make_b, of(tmp_path))


# -- a part that is a scoped manifest --------------------------------------------

chunk = Param("chunk", type=int)
piece = P(root) / "pieces" / T(t"{chunk:03d}.csv")
make_piece, read_piece = piece.ensures(File, Exists), piece.requires(*READ)
make_group = (P(root) / "group" / T(t"{k}.csv")).ensures(File, Exists)
chunks = Runs(Step(out=make_piece), key=["chunk"])
group = Runs(
    Step(src=read_piece, out=make_group), key=["k"], open=["chunk"], partial=["src"]
)


def do_chunks(d: Path, history: History, *numbers: int) -> Whole[Any]:
    for n in numbers:
        with chunks.enter(root=d, chunk=n, history=history) as run:
            write(run[make_piece].path, str(n))
    return history.gather(
        chunks, make_piece, [{"root": d, "chunk": n} for n in numbers]
    )


def do_group(d: Path, history: History, numbers: Any, **kw: Any) -> Run:
    with group.enter(root=d, k="g", history=history, **kw) as run:
        for n in numbers:
            run.at(read_piece, chunk=n)
        write(run[make_group].path)
    return run


def test_a_part_is_whole_against_the_manifest_it_rests_on(tmp_path: Path) -> None:
    history = History()
    first = do_chunks(tmp_path, history, 0, 1)
    write(tmp_path / "pieces/002.csv", "arrives meanwhile")
    run = do_group(tmp_path, history, [0, 1], resting_on=[first])
    assert run.receipt.taken == {"src"}
    whole = history.gather(group, make_group, of(tmp_path, "g"))
    assert names(whole) == [("g.csv", "Produced")]
    # It read the manifest, and still not the directory.
    with pytest.raises(UnsettledError, match="is partial"):
        run.receipt.all(read_piece)


@pytest.mark.parametrize("numbers", [[0], [0, 1, 2]])
def test_less_or_more_than_the_manifest_is_a_part(
    tmp_path: Path, numbers: list[int]
) -> None:
    history = History()
    first = do_chunks(tmp_path, history, 0, 1)
    do_chunks(tmp_path, history, 2)
    run = do_group(tmp_path, history, numbers, resting_on=[first])
    assert run.receipt.taken == frozenset()
    with pytest.raises(UnsettledError, match="may have left files"):
        history.gather(group, make_group, of(tmp_path, "g"))


def test_a_manifest_of_other_files_says_nothing(tmp_path: Path) -> None:
    history = History()
    do_chunks(tmp_path, history, 0)
    write(tmp_path / "a/x/1")
    do_copy(tmp_path, history)
    elsewhere = history.gather(copy, make_b, of(tmp_path))
    run = do_group(tmp_path, history, [], resting_on=[elsewhere])
    assert run.receipt.taken == frozenset()


def test_a_manifest_of_two_wholes(tmp_path: Path) -> None:
    history = History()
    parts = [do_chunks(tmp_path, history, n) for n in range(3)]
    run = do_group(tmp_path, history, range(3), resting_on=parts)
    assert run.receipt.taken == {"src"}


# -- identity ------------------------------------------------------------------


def test_a_run_is_known_by_the_paths_it_has(tmp_path: Path) -> None:
    history = History()
    with chunks.enter(root=tmp_path, chunk=1, history=history) as run:
        write(run[make_piece].path)
    for spelling in (str(tmp_path), "/" + str(tmp_path), Path(tmp_path)):
        whole = history.gather(chunks, make_piece, [{"root": spelling, "chunk": 1}])
        assert whole.receipts == (run.receipt,)


def test_two_values_with_one_file_are_not_taken_for_each_other(tmp_path: Path) -> None:
    x = Param("x")
    out = (P(root) / T(t"{x:.1f}.csv")).ensures(File, Exists)
    runs = Runs(Step(out=out), key=["x"], shared_outputs=["out"])
    history = History()
    with runs.enter(root=tmp_path, x=1.01, history=history) as run:
        write(run[out].path)
    with pytest.raises(UnsettledError, match="not entered>, but <Run x=1.01"):
        history.gather(runs, out, [{"root": tmp_path, "x": 1.04}])


def test_values_that_name_two_files_are_two_runs(tmp_path: Path) -> None:
    out = (P(root) / T(t"{k}.csv")).ensures(File, Exists)
    runs = Runs(Step(out=out), key=["k"])
    history = History()
    for value in (1.0, "1"):
        with runs.enter(root=tmp_path, k=value, history=history) as run:
            write(run[out].path)
    for value, name in ((1.0, "1.0.csv"), ("1", "1.csv"), (1, "1.csv")):
        whole = history.gather(runs, out, [{"root": tmp_path, "k": value}])
        assert [o.path.name for o in whole] == [name]


def test_one_run_of_a_key_at_a_time(tmp_path: Path) -> None:
    history = History()
    with chunks.enter(root=tmp_path, chunk=1, history=history) as run:
        write(run[make_piece].path)
        with pytest.raises(UnsettledError, match="is not over"):
            with chunks.enter(root=str(tmp_path), chunk=1, history=history):
                raise AssertionError("entered")


# -- what a later run undoes ----------------------------------------------------


def test_a_doubt_is_final_until_another_run(tmp_path: Path) -> None:
    write(tmp_path / "a/x/1")
    history = History()
    run = do_copy(tmp_path, history)
    assert history.since(run.receipt).stands
    with pytest.raises(TypeError, match="stands"):
        bool(history.since(run.receipt))
    again = do_copy(tmp_path, history)
    (doubt,) = history.since(run.receipt).doubts
    assert (doubt.port, doubt.by, doubt.by_port) == ("dst", again, "dst")
    assert history.since(run.receipt, ports=[read_a]).stands
    assert history.since(again.receipt).stands
    assert run.receipt.all(make_b)  # and the record is as it was


def test_an_input_rewritten_is_a_doubt_and_one_deleted_is_not(tmp_path: Path) -> None:
    write(tmp_path / "a/x/1")
    history = History()
    do_copy(tmp_path, history)
    whole = history.gather(copy, make_b, of(tmp_path))
    with purge.enter(root=tmp_path, k="x", history=history, resting_on=[whole]) as run:
        run.at(gone_a, f="1").path.unlink()
    assert len(history.gather(copy, make_b, of(tmp_path))) == 1
    refill = Runs(Step(dst=A.ensures(File, Exists)), key=["k"], open=["f"])
    with refill.enter(root=tmp_path, k="x", history=history) as run:
        write(run.at(A.ensures(File, Exists), f="1").path)
    with pytest.raises(UnsettledError, match="may have changed"):
        history.gather(copy, make_b, of(tmp_path))


def test_a_purge_that_rests_on_a_stale_whole_does_not_start(tmp_path: Path) -> None:
    write(tmp_path / "a/x/1")
    history = History()
    do_copy(tmp_path, history)
    whole = history.gather(copy, make_b, of(tmp_path))
    do_copy(tmp_path, history)
    with pytest.raises(UnsettledError, match="no longer stands"):
        with purge.enter(root=tmp_path, k="x", history=history, resting_on=[whole]):
            raise AssertionError("entered")
    with purge.enter(
        root=tmp_path,
        k="x",
        history=history,
        resting_on=[history.gather(copy, make_b, of(tmp_path))],
    ) as run:
        run.at(gone_a, f="1").path.unlink()


def test_a_whole_is_whole_all_the_way_back(tmp_path: Path) -> None:
    write(tmp_path / "a/x/1")
    history = History()

    def go_on() -> None:
        with onward.enter(root=tmp_path, k="x", history=history) as run:
            run.at(read_b, f="1")
            write(run.at(make_c, f="1").path)

    do_copy(tmp_path, history, runs=sample)
    go_on()
    with pytest.raises(UnsettledError, match="rests on .* may have left files"):
        history.gather(onward, make_c, of(tmp_path))
    do_copy(tmp_path, history)
    go_on()
    assert len(history.gather(onward, make_c, of(tmp_path))) == 1


def test_what_a_failed_run_may_have_left_is_not_taken(tmp_path: Path) -> None:
    write(tmp_path / "a/x/1")
    history = History()
    with pytest.raises(RuntimeError):
        with copy.enter(root=tmp_path, k="x", history=history) as run:
            write(run.at(make_b, f="1").path)
            raise RuntimeError
    with merge.enter(root=tmp_path, k="x", history=history) as run:
        run.at(read_b, f="1")
        write(run[make_one].path)
    with pytest.raises(UnsettledError, match="may have left .*b/x/1"):
        history.gather(merge, make_one, of(tmp_path))


def test_a_manifest_that_all_runs_add_to(tmp_path: Path) -> None:
    log = P(root) / "log.jsonl"
    append = log.requires(File, Exists, Writable).ensures(File, Exists)
    runs = Runs(Step(out=make_one, log=append), key=["k"], shared_outputs=["log"])
    write(tmp_path / "log.jsonl", "")
    history = History()
    for key in "xy":
        with runs.enter(root=tmp_path, k=key, history=history) as run:
            write(run[make_one].path)
            with run[append].path.open("a") as out:
                out.write(f"{key}\n")
    assert len(history.gather(runs, make_one, of(tmp_path, "x", "y"))) == 2
    with pytest.raises(UnsettledError):
        history.gather(runs, append, of(tmp_path, "x", "y"))


def test_each_question_is_asked_of_its_own_history(tmp_path: Path) -> None:
    write(tmp_path / "a/x/1")
    run = do_copy(tmp_path, History())
    with pytest.raises(UnsettledError, match="not of this history"):
        History().since(run.receipt)
    with pytest.raises(TypeError, match="expects a Receipt or a Whole"):
        do_copy(tmp_path, History(), resting_on=["bad"])
    with pytest.raises(ValueError, match="no runs were given"):
        History().gather(copy, make_b, [])


# -- what no run of the history did ----------------------------------------------


@pytest.mark.parametrize("where", ["a/x/1", "b/x/1"])
def test_a_change_from_outside_is_seen_when_it_matters(
    tmp_path: Path, where: str
) -> None:
    write(tmp_path / "a/x/1"), write(tmp_path / "a/x/2")
    history = History()
    run = do_copy(tmp_path, history)
    whole = history.gather(copy, make_b, of(tmp_path))
    write(tmp_path / where, "edited by hand")
    with pytest.raises(UnsettledError, match="changed, by nothing the history knows"):
        history.gather(copy, make_b, of(tmp_path))
    with pytest.raises(UnsettledError, match="changed, by nothing the history knows"):
        with purge.enter(root=tmp_path, k="x", history=history, resting_on=[whole]):
            raise AssertionError("entered")
    # The history itself speaks of its own runs, and says so.
    standing = history.since(run.receipt)
    assert standing.stands
    assert "closed world" in standing.assumptions


def test_an_output_gone_is_seen_and_an_input_gone_is_no_matter(tmp_path: Path) -> None:
    write(tmp_path / "a/x/1")
    history = History()
    do_copy(tmp_path, history)
    (tmp_path / "a/x/1").unlink()
    assert len(history.gather(copy, make_b, of(tmp_path))) == 1
    (tmp_path / "b/x/1").unlink()
    with pytest.raises(UnsettledError, match="is gone, by nothing"):
        history.gather(copy, make_b, of(tmp_path))


def test_a_mode_changed_is_not_a_file_changed(tmp_path: Path) -> None:
    write(tmp_path / "a/x/1")
    history = History()
    do_copy(tmp_path, history)
    (tmp_path / "b/x/1").chmod(0o600)
    assert len(history.gather(copy, make_b, of(tmp_path))) == 1


# -- directories, optional files --------------------------------------------------


def test_a_directory_that_was_there_is_not_made(tmp_path: Path) -> None:
    out = (P(root) / "d" / k).ensures(Dir, Exists)
    runs = Runs(Step(out=out), key=["k"])
    (tmp_path / "d").mkdir()
    with runs.enter(root=tmp_path, k="x") as run:
        run[out].path.mkdir()
    assert isinstance(run.receipt.all(out)[0], Produced)
    with runs.enter(root=tmp_path, k="x") as run:
        write(tmp_path / "d/x/1")
    assert isinstance(run.receipt.all(out)[0], Unverified)


def test_an_optional_file(tmp_path: Path) -> None:
    ext = (P(root) / "ext" / T(t"{k}.csv")).ensures(File, Exists)
    runs = Runs(Step(src=read_one, ext=ext), key=["k"], optional=["ext"])
    write(tmp_path / "one/x.csv")
    history = History()
    with runs.enter(root=tmp_path, k="x", history=history) as run:
        write(run.at(ext).path)
    assert names(run.receipt.all(ext)) == [("x.csv", "Produced")]
    with pytest.raises(PathExistsError, match="did not name"):
        with runs.enter(root=tmp_path, k="x", history=history):
            pass  # no such table this time, and last week's is still there
    with runs.enter(root=tmp_path, k="x", history=history) as run:
        for stale in run.unlisted(ext):
            stale.unlink()
    assert run.receipt.all(ext) == ()


def test_a_file_that_a_run_may_not_make(tmp_path: Path) -> None:
    maybe = (P(root) / "maybe" / T(t"{k}.csv")).requires(Creatable)
    runs = Runs(Step(out=maybe), key=["k"])
    with runs.enter(root=tmp_path, k="x") as run:
        pass
    (outcome,) = run.receipt.all(maybe)
    assert isinstance(outcome, Observed)
    assert outcome.change == "absent"


def test_threads_enter_one_history(tmp_path: Path) -> None:
    history = History()
    keys = [f"k{n}" for n in range(12)]
    for key in keys:
        write(tmp_path / "a" / key / "1")
    workers = [
        threading.Thread(target=do_copy, args=(tmp_path, history, key)) for key in keys
    ]
    for w in workers:
        w.start()
    for w in workers:
        w.join()
    assert len(history.gather(copy, make_b, of(tmp_path, *keys))) == len(keys)


# -- kept in a file ----------------------------------------------------------------


@pytest.fixture
def log(tmp_path: Path) -> Path:
    return tmp_path / "history.jsonl"


def test_a_history_goes_on_in_the_next_process(tmp_path: Path, log: Path) -> None:
    write(tmp_path / "a/x/1")
    with History.open(log, copy, purge) as history:
        do_copy(tmp_path, history)
    with History.open(log, copy, purge) as history:
        whole = history.gather(copy, make_b, of(tmp_path))
        assert names(whole) == [("1", "Produced")]
        assert whole.outcomes[0].evidence.path == tmp_path / "b/x/1"
        assert "no accepted write was lost" in whole.assumptions
        with pytest.raises(UnsettledError, match="gather it"):
            _ = whole.receipts[0].all(make_b)[0].evidence
        with purge.enter(
            root=tmp_path, k="x", history=history, resting_on=[whole]
        ) as run:
            run.at(gone_a, f="1").path.unlink()
    with History.open(log, copy, purge) as history:
        assert len(history.gather(copy, make_b, of(tmp_path))) == 1


def test_a_change_between_processes_is_seen(tmp_path: Path, log: Path) -> None:
    write(tmp_path / "a/x/1")
    with History.open(log, copy) as history:
        do_copy(tmp_path, history)
    write(tmp_path / "b/x/1", "edited by hand")
    with History.open(log, copy) as history:
        with pytest.raises(UnsettledError, match="by nothing the history knows"):
            history.gather(copy, make_b, of(tmp_path))


CRASH = """
    import os, signal, sys
    from pathlib import Path
    sys.path.insert(0, {tests!r})
    from history_test import *
    d = Path({root!r})
    history = History.open(d / "history.jsonl", copy, merge)
    do_copy(d, history, "x")
    with copy.enter(root=d, k="y", history=history) as run:
        run.at(read_a, f="1")
        write(run.at(make_b, f="1").path, "half")
        os.kill(os.getpid(), signal.SIGKILL)
"""


def crash(d: Path) -> None:
    code = textwrap.dedent(CRASH).format(tests=str(Path(__file__).parent), root=str(d))
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert done.returncode == -signal.SIGKILL, done.stderr


def test_a_run_cut_off_by_a_crash_is_one_that_failed(tmp_path: Path, log: Path) -> None:
    write(tmp_path / "a/x/1"), write(tmp_path / "a/y/1")
    crash(tmp_path)
    assert (tmp_path / "b/y/1").read_text() == "half"  # it looks as good as the other
    for _ in range(2):  # the second time from the line that the first one added
        with History.open(log, copy, merge) as history:
            assert len(history.gather(copy, make_b, of(tmp_path, "x"))) == 1
            with pytest.raises(UnsettledError, match="k='y': aborted"):
                history.gather(copy, make_b, of(tmp_path, "x", "y"))
    with History.open(log, copy, merge) as history:
        with merge.enter(root=tmp_path, k="y", history=history) as run:
            run.at(read_b, f="1")
            write(run[make_one].path)
        with pytest.raises(UnsettledError, match="may have left"):
            history.gather(merge, make_one, of(tmp_path, "y"))
        do_copy(tmp_path, history, "y")
        assert len(history.gather(copy, make_b, of(tmp_path, "x", "y"))) == 2


def test_every_place_the_file_may_be_cut(tmp_path: Path, log: Path) -> None:
    """Of a history cut anywhere in its last line, what is left is a history: the run
    whose line it was counts as cut off, or as never begun."""
    write(tmp_path / "a/x/1")
    with History.open(log, copy) as history:
        do_copy(tmp_path, history)
    data = log.read_bytes()
    lines = data.splitlines(keepends=True)
    assert len(lines) == 3
    for upto, message in ((2, "aborted"), (1, "not entered")):
        start = len(b"".join(lines[:upto]))
        for cut in range(start, start + len(lines[upto]), 7):
            log.write_bytes(data[:cut])
            with History.open(log, copy) as history:
                with pytest.raises(UnsettledError, match=message):
                    history.gather(copy, make_b, of(tmp_path))
                do_copy(tmp_path, history)
            with History.open(log, copy) as history:
                assert len(history.gather(copy, make_b, of(tmp_path))) == 1


def test_damage_elsewhere_is_refused(tmp_path: Path, log: Path) -> None:
    for key in "xy":
        write(tmp_path / "a" / key / "1")
    with History.open(log, copy) as history:
        do_copy(tmp_path, history, "x"), do_copy(tmp_path, history, "y")
    lines = log.read_bytes().splitlines(keepends=True)
    for bad in (
        lines[:1] + lines[2:],  # a run that never began
        lines[:2] + lines[3:4] + lines[3:],  # one that begins twice
        [*lines[:2], b"\0" * 40 + b"\n", *lines[2:]],
        [b'{"wend.history": 3}\n', *lines[1:]],
        lines[1:],
    ):
        log.write_bytes(b"".join(bad))
        with pytest.raises(UnsettledError, match="not one that wend wrote"):
            History.open(log, copy)
    log.write_bytes(b"".join(lines))
    History.open(log, copy).close()  # and each refusal let go of the file


def test_a_step_declared_otherwise_is_refused(tmp_path: Path, log: Path) -> None:
    write(tmp_path / "a/x/1")
    with History.open(log, copy) as history:
        do_copy(tmp_path, history)
    for other in ((), (sample,), (onward,)):
        with pytest.raises(UnsettledError, match="declared otherwise then"):
            History.open(log, *other)
    same = Runs(Step(src=read_a, dst=make_b), key=["k"], open=["f"])
    with History.open(log, same, onward) as history:
        assert len(history.gather(same, make_b, of(tmp_path))) == 1


def test_one_process_at_a_time(tmp_path: Path, log: Path) -> None:
    with History.open(log, copy):
        with pytest.raises(UnsettledError, match="is open already"):
            History.open(log, copy)
    History.open(log, copy).close()


def _enter_in_child(history: History, d: Path, say: Any) -> None:
    try:
        do_copy(d, history)
    except UnsettledError as e:
        say.put(str(e))


def test_a_forked_worker_may_not_enter(tmp_path: Path, log: Path) -> None:
    fork = multiprocessing.get_context("fork")
    say = fork.Queue()
    with History.open(log, copy) as history:
        child = fork.Process(target=_enter_in_child, args=(history, tmp_path, say))
        child.start()
        assert "another process's" in say.get(timeout=20)
        child.join()


def test_a_worker_that_outlives_its_process_keeps_the_file(
    tmp_path: Path, log: Path
) -> None:
    """While it runs, it may still write what the run it was forked in declared."""
    code = f"""
        import os, sys, time
        sys.path.insert(0, {str(Path(__file__).parent)!r})
        from history_test import *
        history = History.open({str(log)!r}, copy)
        if os.fork() == 0:
            os.close(1); os.close(2)
            time.sleep(1.5)
        os._exit(0)
    """
    subprocess.run([sys.executable, "-c", textwrap.dedent(code)], check=True)
    with pytest.raises(UnsettledError, match="a worker that one left"):
        History.open(log, copy)
    time.sleep(2)
    History.open(log, copy).close()


def test_what_a_file_cannot_hold_is_refused(
    tmp_path: Path, log: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    with History.open(log, copy) as history:
        with pytest.raises(ValueError, match="is relative"):
            do_copy(Path("here"), history)
        with pytest.raises(ValueError, match="takes a str"):
            do_copy(tmp_path, history, key=(1, 2))  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="not given to History.open"):
            do_copy(tmp_path, history, runs=sample)
    with pytest.raises(UnsettledError, match="is closed"):
        do_copy(tmp_path, history)


def test_a_run_whose_end_cannot_be_written_did_not_succeed(
    tmp_path: Path, log: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(tmp_path / "a/x/1")
    full: Callable[[int], None] = os.fsync
    with History.open(log, copy) as history:
        with pytest.raises(OSError, match="disk full"):
            with copy.enter(root=tmp_path, k="x", history=history) as run:
                run.at(read_a, f="1")
                write(run.at(make_b, f="1").path)

                def fsync(fd: int) -> None:
                    raise OSError("disk full")

                monkeypatch.setattr(os, "fsync", fsync)
        assert run.state == "aborted"
        monkeypatch.setattr(os, "fsync", full)
        with pytest.raises(UnsettledError, match="aborted"):
            history.gather(copy, make_b, of(tmp_path))
    assert len(log.read_text().splitlines()) == 2
    with History.open(log, copy) as history:
        with pytest.raises(UnsettledError, match="aborted"):
            history.gather(copy, make_b, of(tmp_path))


def test_the_file_is_lines_of_json(tmp_path: Path, log: Path) -> None:
    write(tmp_path / "a/x/1")
    with History.open(log, copy) as history:
        do_copy(tmp_path, history)
    header, began, ended = map(json.loads, log.read_text().splitlines())
    assert header == {"wend.history": 2}
    assert began["with"] == {"k": "x", "root": {"path": str(tmp_path)}}
    assert [x[:2] for x in ended["files"]] == [["Observed", "src"], ["Produced", "dst"]]


# -- what a purge may delete -------------------------------------------------------


def do_merge(d: Path, history: History, key: str = "x") -> Whole[Any]:
    with merge.enter(root=d, k=key, history=history) as run:
        texts = [
            run.at(read_b, f=m["f"]).path.read_text() for m in B.glob(root=d, k=key)
        ]
        write(run[make_one].path, "\n".join(texts))
    return history.gather(merge, make_one, of(d, key))


def do_purge(d: Path, history: History, rest: Any, *files: str, **kw: Any) -> None:
    runs = Runs(Step(old=gone_a), key=["k"], open=["f"], **kw)
    with runs.enter(root=d, k="x", history=history, resting_on=rest) as run:
        for name in files:
            run.at(gone_a, f=name).path.unlink()


def test_a_purge_may_rest_on_what_was_made_further_on(tmp_path: Path) -> None:
    write(tmp_path / "a/x/1")
    history = History()
    do_copy(tmp_path, history)
    do_purge(tmp_path, history, do_merge(tmp_path, history), "1")
    assert not (tmp_path / "a/x/1").exists()


def test_a_purge_keeps_what_came_after_the_whole(tmp_path: Path) -> None:
    """The product is whole, and says nothing of a source corrected since."""
    write(tmp_path / "a/x/1")
    history = History()
    do_copy(tmp_path, history)
    do_merge(tmp_path, history)
    write(tmp_path / "a/x/1", "corrected")
    whole = history.gather(merge, make_one, of(tmp_path))
    with pytest.raises(UnsettledError, match="is not as it was when"):
        do_purge(tmp_path, history, whole, "1")
    assert (tmp_path / "a/x/1").read_text() == "corrected"


def test_a_purge_keeps_what_was_not_read(tmp_path: Path) -> None:
    write(tmp_path / "a/x/1")
    history = History()
    do_copy(tmp_path, history)
    whole = do_merge(tmp_path, history)
    write(tmp_path / "a/x/2", "arrived since")
    with pytest.raises(UnsettledError, match="a/x/2 was not read by"):
        do_purge(tmp_path, history, whole, "2")
    do_purge(tmp_path, history, whole, "1", partial=["old"])
    assert [x.name for x in (tmp_path / "a/x").iterdir()] == ["2"]


@pytest.mark.parametrize("name", ["1", "2"])
def test_a_sample_is_no_ground_for_a_purge(tmp_path: Path, name: str) -> None:
    write(tmp_path / "a/x/1"), write(tmp_path / "a/x/2")
    history = History()
    with sample.enter(root=tmp_path, k="x", history=history) as run:
        run.at(read_a, f="1")
        write(run.at(make_b, f="1").path)
    with pytest.raises(UnsettledError, match="was not read by"):
        do_purge(tmp_path, history, run.receipt, name)
    assert len(list((tmp_path / "a/x").iterdir())) == 2


def test_another_keys_whole_is_no_ground_for_a_purge(tmp_path: Path) -> None:
    write(tmp_path / "a/x/1"), write(tmp_path / "a/y/1")
    history = History()
    do_copy(tmp_path, history, "y")
    whole = history.gather(copy, make_b, of(tmp_path, "y"))
    with pytest.raises(UnsettledError, match="was not read by"):
        do_purge(tmp_path, history, whole, "1")


def test_one_thing_to_rest_on_needs_no_list(tmp_path: Path) -> None:
    """An empty whole is iterable too, and must not pass for nothing to rest on."""
    history = History()
    (tmp_path / "a/x").mkdir(parents=True)
    do_copy(tmp_path, history)
    whole = history.gather(copy, make_b, of(tmp_path))
    assert len(whole) == 0
    do_copy(tmp_path, history)
    with pytest.raises(UnsettledError, match="no longer stands"):
        do_purge(tmp_path, history, whole)


def test_a_whole_of_another_history_is_refused(tmp_path: Path) -> None:
    write(tmp_path / "a/x/1")
    history = History()
    do_copy(tmp_path, history)
    whole = history.gather(copy, make_b, of(tmp_path))
    with pytest.raises(UnsettledError, match="not of this history"):
        do_purge(tmp_path, History(), whole, "1")


# -- files that never came -----------------------------------------------------------


def test_what_a_failed_run_did_not_write_is_missed(tmp_path: Path) -> None:
    write(tmp_path / "a/x/1")
    history = History()
    with pytest.raises(RuntimeError):
        with copy.enter(root=tmp_path, k="x", history=history):
            raise RuntimeError
    with pytest.raises(UnsettledError, match="may have left out, or deleted"):
        do_merge(tmp_path, history)
    do_copy(tmp_path, history)
    assert len(do_merge(tmp_path, history)) == 1


def test_what_a_failed_purge_deleted_is_missed(tmp_path: Path) -> None:
    write(tmp_path / "a/x/1"), write(tmp_path / "a/x/2")
    history = History()
    with pytest.raises(RuntimeError):
        with purge.enter(root=tmp_path, k="x", history=history) as run:
            run.at(gone_a, f="1").path.unlink()
            raise RuntimeError
    do_copy(tmp_path, history)
    with pytest.raises(UnsettledError, match="may have left out, or deleted"):
        history.gather(copy, make_b, of(tmp_path))


def test_a_directory_is_accounted_for_by_the_run_that_succeeds(tmp_path: Path) -> None:
    folder = (P(root) / "b" / k).requires(Dir, Exists, Listable)
    runs = Runs(Step(src=folder, dst=make_one), key=["k"])
    write(tmp_path / "a/x/1")
    history = History()

    def whole() -> Whole[Any]:
        with runs.enter(root=tmp_path, k="x", history=history) as run:
            write(run[make_one].path)
        return history.gather(runs, make_one, of(tmp_path))

    with pytest.raises(RuntimeError):
        with copy.enter(root=tmp_path, k="x", history=history) as run:
            write(run.at(make_b, f="1").path)
            raise RuntimeError
    with pytest.raises(UnsettledError):
        whole()
    do_copy(tmp_path, history)
    assert len(whole()) == 1
    # What it read in the directory is not known, so the directory is not used up.
    drop = Runs(Step(old=(P(root) / "b" / k).ensures(Absent)), key=["k"])
    with pytest.raises(UnsettledError, match="was not read by"):
        with drop.enter(root=tmp_path, k="x", history=history, resting_on=whole()):
            raise AssertionError("entered")


def test_a_root_that_is_not_there_has_no_files_to_tell_of(tmp_path: Path) -> None:
    with pytest.raises(MissingPathError, match="not mounted"):
        do_copy(tmp_path / "lake", History())


@pytest.mark.parametrize("where", ["a/x/2", "b/x/2"])
def test_a_file_from_outside_is_seen(tmp_path: Path, where: str) -> None:
    write(tmp_path / "a/x/1")
    history = History()
    do_copy(tmp_path, history)
    write(tmp_path / where)
    with pytest.raises(UnsettledError, match="is there, a file of"):
        history.gather(copy, make_b, of(tmp_path))


def test_a_directory_gone_or_replaced_is_seen(tmp_path: Path) -> None:
    out = (P(root) / "d" / k).ensures(Dir, Exists)
    runs = Runs(Step(out=out), key=["k"])
    history = History()
    (tmp_path / "d").mkdir()
    with runs.enter(root=tmp_path, k="x", history=history) as run:
        run[out].path.mkdir()
    write(tmp_path / "d/x/1")
    assert len(history.gather(runs, out, of(tmp_path))) == 1
    (tmp_path / "d/x").rename(tmp_path / "aside")
    with pytest.raises(UnsettledError, match="is gone"):
        history.gather(runs, out, of(tmp_path))
    (tmp_path / "d/x").mkdir()
    with pytest.raises(UnsettledError, match="changed"):
        history.gather(runs, out, of(tmp_path))


def test_an_output_that_is_a_link_is_not_known_to_be_made(tmp_path: Path) -> None:
    write(tmp_path / "a/x/1")
    history = History()
    with copy.enter(root=tmp_path, k="x", history=history) as run:
        run.at(read_a, f="1")
        (tmp_path / "b/x").mkdir(parents=True)
        run.at(make_b, f="1").path.symlink_to(tmp_path / "a/x/1")
    with pytest.raises(UnsettledError, match="it is a link"):
        history.gather(copy, make_b, of(tmp_path))


def test_a_whole_holds_only_files_that_are_there(tmp_path: Path) -> None:
    maybe = (P(root) / "maybe" / T(t"{k}.csv")).requires(Creatable)
    runs = Runs(Step(out=maybe), key=["k"])
    history = History()
    with runs.enter(root=tmp_path, k="x", history=history):
        pass
    assert list(history.gather(runs, maybe, of(tmp_path))) == []


def test_equal_declarations_have_the_same_runs(tmp_path: Path) -> None:
    write(tmp_path / "a/x/1")
    again = Runs(Step(src=read_a, dst=make_b), key=["k"], open=["f"])
    assert again == copy != sample
    history = History()
    do_copy(tmp_path, history)
    assert len(history.gather(again, make_b, of(tmp_path))) == 1


def test_the_bindings_of_runs_come_in_a_list(tmp_path: Path) -> None:
    with pytest.raises(TypeError, match="in a list"):
        History().gather(copy, make_b, of(tmp_path)[0])


# -- an interruption at any moment ----------------------------------------------------


@pytest.mark.parametrize("call", ["write", "fsync"])
@pytest.mark.parametrize("nth", [1, 2])
@pytest.mark.parametrize("after", [False, True])
def test_an_interruption_leaves_a_file_that_opens(
    tmp_path: Path,
    log: Path,
    monkeypatch: pytest.MonkeyPatch,
    call: str,
    nth: int,
    after: bool,
) -> None:
    write(tmp_path / "a/x/1"), write(tmp_path / "a/y/1")
    real, count = getattr(os, call), 0

    def interrupted(*args: Any) -> Any:
        nonlocal count
        count += 1
        if count != nth:
            return real(*args)
        if after:
            real(*args)
        raise KeyboardInterrupt

    with History.open(log, copy) as history:
        with monkeypatch.context() as m:
            m.setattr(os, call, interrupted)
            with pytest.raises(KeyboardInterrupt):
                do_copy(tmp_path, history)
        with pytest.raises(UnsettledError):
            history.gather(copy, make_b, of(tmp_path))
        do_copy(tmp_path, history, "y"), do_copy(tmp_path, history)
        live = names(history.gather(copy, make_b, of(tmp_path, "x", "y")))
    with History.open(log, copy) as history:
        assert names(history.gather(copy, make_b, of(tmp_path, "x", "y"))) == live


def test_a_value_the_file_cannot_hold_is_refused_before_the_work(
    tmp_path: Path, log: Path
) -> None:
    write(tmp_path / "a/x/1")
    with History.open(log, copy) as history:
        with pytest.raises(ValueError, match="takes a str"):
            with copy.enter(root=tmp_path, k="x", history=history) as run:
                run.at(read_a, f=b"1".decode)
        assert run.state == "aborted"


def test_a_file_that_is_no_longer_the_histories(tmp_path: Path, log: Path) -> None:
    write(tmp_path / "a/x/1")
    with History.open(log, copy) as history:
        run = do_copy(tmp_path, history)
        log.unlink()
        for ask in (
            lambda: do_copy(tmp_path, history),
            lambda: history.since(run.receipt),
            lambda: history.gather(copy, make_b, of(tmp_path)),
        ):
            with pytest.raises(UnsettledError, match="no longer the file"):
                ask()


def test_a_history_that_is_closed_says_nothing_of_now(
    tmp_path: Path, log: Path
) -> None:
    write(tmp_path / "a/x/1")
    with History.open(log, copy) as history:
        run = do_copy(tmp_path, history)
    with pytest.raises(UnsettledError, match="is closed"):
        history.since(run.receipt)
    with pytest.raises(UnsettledError, match="is closed"):
        history.gather(copy, make_b, of(tmp_path))
    assert run.receipt.all(make_b)  # and the record is a record


def test_every_receipt_can_be_read_back(tmp_path: Path, log: Path) -> None:
    write(tmp_path / "a/x/1")
    with History.open(log, copy, sample) as history:
        with sample.enter(root=tmp_path, k="x", history=history) as run:
            run.at(read_a, f="1")
            write(run.at(make_b, f="1").path)
        do_copy(tmp_path, history)
    with History.open(log, copy, sample) as history:
        first, second = history.runs
        assert first.receipt.unsearched == {"src"}
        assert names(second.receipt.all(make_b)) == [("1", "Produced")]


@pytest.mark.parametrize(
    "value", [date(2024, 1, 2), datetime(2024, 1, 2, 3, 4), 7, 1.5, True, None, "a b"]
)
def test_a_value_is_read_back_as_it_was(tmp_path: Path, log: Path, value: Any) -> None:
    write(tmp_path / f"a/x/{value}")
    with History.open(log, copy) as history:
        with copy.enter(root=tmp_path, k="x", history=history) as run:
            run.at(read_a, f=value)
            write(run.at(make_b, f=value).path)
    with History.open(log, copy) as history:
        (outcome,) = history.gather(copy, make_b, of(tmp_path))
        found = outcome.bindings["f"]
        assert (type(found), found) == (type(value), value)
        assert outcome.evidence.path == outcome.path


# -- one lookup and the next ------------------------------------------------------------

S = 1_000_000_000


@pytest.mark.parametrize(
    ("before", "after", "since", "change"),
    [
        (None, None, 0, "absent"),
        (None, (1, 1, 1, 1, 1), 0, "created"),
        ((1, 1, 1, 1, 1), None, 0, "removed"),
        ((), (1, 1, 1, 1, 1), 0, "unknown"),
        ((1, 1, 1, 5, 5), (1, 1, 1, 6, 6), 0, "changed"),
        # The time of writing was put back, or its mode changed: it is not known which.
        ((1, 1, 1, 5, 5), (1, 1, 1, 5, 6), 9 * S, "unknown"),
        ((1, 1, 1, 5, 5), (1, 1, 1, 5, 5), 9 * S, "unchanged"),
        ((1, 1, 1, S + 5, S + 5), (1, 1, 1, S + 5, S + 5), S + 6, "unknown"),
        # A filesystem that keeps whole seconds says less of what is recent.
        ((1, 1, 1, 5 * S, 5 * S), (1, 1, 1, 5 * S, 5 * S), 6 * S, "unknown"),
        ((1, 1, 1, 5 * S, 5 * S), (1, 1, 1, 5 * S, 5 * S), 8 * S, "unchanged"),
        ((1, 1, 1, 5 * S, 5 * S + 1), (1, 1, 1, 5 * S, 5 * S + 1), 6 * S, "unchanged"),
    ],
)
def test_change(before: Any, after: Any, since: int, change: str) -> None:
    assert _change(before, after, since) == change


def test_an_input_edited_while_it_is_read(tmp_path: Path) -> None:
    write(tmp_path / "a/x/1")
    with pytest.raises(ConditionError, match="was read, and it changed meanwhile"):
        with copy.enter(root=tmp_path, k="x") as run:
            write(run.at(read_a, f="1").path, "edited")
            write(run.at(make_b, f="1").path)


def test_an_input_that_goes_before_it_is_read(tmp_path: Path) -> None:
    write(tmp_path / "a/x/1")
    with pytest.raises(MissingPathError, match="gone without the run having named"):
        with copy.enter(root=tmp_path, k="x"):
            (tmp_path / "a/x/1").unlink()


def test_a_file_edited_between_two_runs_is_not_the_firsts(tmp_path: Path) -> None:
    write(tmp_path / "a/x/1")
    history = History()
    do_copy(tmp_path, history)
    write(tmp_path / "b/x/1", "edited by hand")
    with pytest.raises(UnsettledError, match="b/x/1 was changed after <Run k='x'"):
        do_merge(tmp_path, history)


def test_a_whole_made_by_hand_is_refused(tmp_path: Path) -> None:
    made = Whole("dst", (), (), frozenset(), History(), {})
    with pytest.raises(UnsettledError, match="not of this history"):
        do_purge(tmp_path, History(), made)


def test_a_run_interrupted_as_it_ends_does_not_hold_its_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(tmp_path / "a/x/1")
    history = History()
    with monkeypatch.context() as m:

        def interrupted(*args: Any) -> None:
            raise KeyboardInterrupt

        m.setattr(History, "_stop", interrupted)
        with pytest.raises(KeyboardInterrupt):
            do_copy(tmp_path, history)
    with pytest.raises(UnsettledError, match="was not over"):
        history.gather(copy, make_b, of(tmp_path))
    do_copy(tmp_path, history)
    assert [run.state for run in history.runs] == ["aborted", "sealed"]
    assert len(history.gather(copy, make_b, of(tmp_path))) == 1


# -- what a second review found ------------------------------------------------


def dated(**declared: Any) -> Any:
    day = Param("day", **declared)
    return (P(root) / "o" / T(t"{day}.csv")).ensures(File, Exists)


def test_names_that_do_not_read_back_are_refused_where_files_are_looked_for() -> None:
    for kind in (date, datetime, bytes, list, object, (str, date), int | date):
        out = dated(type=kind)
        with pytest.raises(ValueError, match="no value is read back from what {day}"):
            Runs(Step(o=out), key=[], open=["day"])
        Runs(Step(o=out), key=["day"])  # named at the entry, and looked for by nobody
    day = Param("day")
    out = (P(root) / "o" / T(t"{day:%Y-%m}.csv")).ensures(File, Exists)
    with pytest.raises(ValueError, match="no value is read back"):
        Runs(Step(o=out), key=[], open=["day"])
    for declared in (
        {},
        {"type": str},
        {"type": int},
        {"choices": [date(2024, 1, 31)]},
    ):
        Runs(Step(o=dated(**declared)), key=[], open=["day"])


def test_a_leftover_named_by_a_date_is_found(tmp_path: Path) -> None:
    out, history = dated(), History()
    days = Runs(Step(o=out), key=[], open=["day"])
    write(tmp_path / "o" / "2024-01-31.csv", "old")
    settle()
    with pytest.raises(ConditionError, match="has not changed"):
        with days.enter(root=tmp_path, history=history) as run:
            run.at(out, day=date(2024, 1, 31))
    with pytest.raises(PathExistsError, match="did not name"):
        with days.enter(root=tmp_path, history=history):
            pass


def test_a_value_that_does_not_read_back_is_refused_when_named(tmp_path: Path) -> None:
    out = dated(type=int)
    with pytest.raises(ValueError, match="does not read back"):
        with Runs(Step(o=out), key=[], open=["day"]).enter(root=tmp_path) as run:
            run.at(out, day=True)


@pytest.mark.parametrize(
    "text",
    ['{"json": "one line, no newline"}', '{"json": 1}\nand more', "\0" * 50, "x", "\n"],
)
def test_a_file_that_is_no_history_is_left_alone(tmp_path: Path, text: str) -> None:
    log = write(tmp_path / "log", text)
    with pytest.raises(UnsettledError):
        History.open(log, copy)
    assert log.read_text() == text


def test_a_first_line_cut_short_is_a_new_history(tmp_path: Path) -> None:
    for text in ("", '{"wend.his', '{"wend.history": 2}'):
        log = write(tmp_path / "log", text)
        with History.open(log, copy) as history:
            assert history.runs == ()
        assert log.read_text() == '{"wend.history": 2}\n'


def test_a_run_that_ends_before_the_first_is_damage(tmp_path: Path) -> None:
    write(tmp_path / "a/x/1")
    log = tmp_path / "log"
    with History.open(log, copy) as history:
        do_copy(tmp_path, history)
    log.write_text(log.read_text().replace('"ended": 0', '"ended": -1'))
    with pytest.raises(UnsettledError, match="did not begin"):
        History.open(log, copy)


def test_nothing_to_rest_on_is_not_leave_to_delete(tmp_path: Path) -> None:
    write(tmp_path / "a/x/1")
    for rests in ([], ()):
        with pytest.raises(ValueError, match="nothing was given"):
            with purge.enter(root=tmp_path, k="x", resting_on=rests):
                pass


part = P(root) / "part" / f / T(t"{k}")
make_part, read_part = part.ensures(File, Exists), part.requires(*READ)
raw_file = P(root) / "raw" / T(t"{k}")
end = P(root) / "end" / T(t"{f}")
make_end = end.ensures(File, Exists)
split = Runs(Step(src=raw_file.requires(*READ), dst=make_part), key=["k"], open=["f"])
join = Runs(Step(src=read_part, dst=make_end), key=["f"], open=["k"])
drop_raw = Runs(Step(old=raw_file.ensures(Absent)), key=["k"])


def do_split(d: Path, history: History, key: str, *into: str) -> None:
    with split.enter(root=d, k=key, history=history) as run:
        for x in into:
            write(run.at(make_part, f=x).path)


def do_join(d: Path, history: History, into: str) -> None:
    with join.enter(root=d, f=into, history=history) as run:
        for m in part.glob(root=d, f=into):
            run.at(read_part, k=m["k"])
        write(run[make_end].path)


def ends(d: Path, history: History, *into: str) -> Whole[Any]:
    return history.gather(join, make_end, [{"root": d, "f": x} for x in into])


def do_drop(d: Path, history: History, key: str, rests: Any) -> None:
    with drop_raw.enter(root=d, k=key, history=history, resting_on=rests) as run:
        run[raw_file.ensures(Absent)].path.unlink()


def test_an_input_is_used_up_once_all_that_was_made_of_it_is(tmp_path: Path) -> None:
    history = History()
    for key in "pq":
        write(tmp_path / "raw" / key)
    do_split(tmp_path, history, "p", "1")
    do_split(tmp_path, history, "q", "1", "2")
    do_join(tmp_path, history, "1")
    first = ends(tmp_path, history, "1")
    with pytest.raises(UnsettledError, match=r"went into .*part/2/q too"):
        do_drop(tmp_path, history, "q", first)
    assert (tmp_path / "raw/q").exists()
    do_drop(tmp_path, history, "p", first)
    do_join(tmp_path, history, "2")
    # The two may come from two wholes: what one lacks the other has.
    do_drop(tmp_path, history, "q", [first, ends(tmp_path, history, "2")])
    assert not (tmp_path / "raw/q").exists()


def test_resting_on_the_parts_too_says_that_they_need_no_reader(tmp_path: Path) -> None:
    history = History()
    write(tmp_path / "raw/q")
    do_split(tmp_path, history, "q", "1", "2")
    do_join(tmp_path, history, "1")
    parts = history.gather(split, make_part, of(tmp_path, "q"))
    do_drop(tmp_path, history, "q", [ends(tmp_path, history, "1"), parts])
    assert not (tmp_path / "raw/q").exists()


def test_to_read_what_it_deletes_frees_no_run_that_makes_nothing(
    tmp_path: Path,
) -> None:
    history = History()
    raw = write(tmp_path / "raw/q")
    do_split(tmp_path, history, "q", "1")
    do_join(tmp_path, history, "1")
    settle()
    raw.write_text("corrected")
    old = raw_file.requires(*READ).ensures(Absent)
    careful = Runs(Step(old=old), key=["k"])
    rests = ends(tmp_path, history, "1")
    with pytest.raises(UnsettledError, match="is not as it was"):
        with careful.enter(root=tmp_path, k="q", history=history, resting_on=rests):
            raw.unlink()
    assert raw.exists()


def test_a_deletion_cut_off_does_not_taint_a_file_that_came_later(
    tmp_path: Path,
) -> None:
    history = History()
    raw = write(tmp_path / "raw/q")
    do_split(tmp_path, history, "q", "1")
    do_join(tmp_path, history, "1")
    with pytest.raises(KeyboardInterrupt):
        with drop_raw.enter(
            root=tmp_path,
            k="q",
            history=history,
            resting_on=ends(tmp_path, history, "1"),
        ):
            raw.unlink()
            raise KeyboardInterrupt
    write(raw, "corrected")
    settle()
    do_split(tmp_path, history, "q", "1")
    settle()
    do_join(tmp_path, history, "1")
    do_drop(tmp_path, history, "q", ends(tmp_path, history, "1"))


mart, notes = P(root) / "mart", P(root) / "notes.txt"
make_mart = mart.ensures(Dir, Exists)
read_mart = mart.requires(Dir, Exists, Listable)
in_mart = P(root) / "mart" / "sub" / T(t"{f}")


def test_what_went_into_a_directory_is_used_by_what_reads_it(tmp_path: Path) -> None:
    build = Runs(Step(src=raw_file.requires(*READ), dst=make_mart), key=[])
    of_key = (P(root) / "mart" / "sub" / T(t"{k}.csv")).ensures(File, Exists)
    fill = Runs(Step(src=raw_file.requires(*READ), dst=of_key), key=["k"])
    whole_mart = Runs(Step(src=read_mart, dst=notes.ensures(File, Exists)), key=[])
    by_file = Runs(
        Step(src=in_mart.requires(*READ), dst=notes.ensures(File, Exists)),
        key=[],
        open=["f"],
    )

    def made(runs: Runs, reader: Runs, d: Path) -> None:
        history = History()
        write(d / "raw/q")
        with runs.enter(root=d, k="q", history=history):
            write(d / "mart/sub/q.csv")
        with reader.enter(root=d, history=history) as run:
            if reader is by_file:
                run.at(in_mart.requires(*READ), f="q.csv")
            write(d / "notes.txt")
        done = history.gather(reader, notes.ensures(File, Exists), [{"root": d}])
        do_drop(d, history, "q", done)
        assert not (d / "raw/q").exists()

    made(build, whole_mart, tmp_path / "one")  # the directory made, and read as one
    made(build, by_file, tmp_path / "two")  # made as one, and a file in it read
    made(fill, whole_mart, tmp_path / "three")  # a file made in it, and read as one


def test_a_file_only_added_to_needs_no_reader(tmp_path: Path) -> None:
    history = History()
    write(tmp_path / "raw/q")
    write(tmp_path / "notes.txt")
    settle()
    added = notes.requires(File, Exists, Writable).ensures(File, Exists)
    noting = Runs(
        Step(src=raw_file.requires(*READ), dst=make_part, log=added),
        shared_outputs=["log"],
        key=["k"],
        open=["f"],
    )
    with noting.enter(root=tmp_path, k="q", history=history) as run:
        write(run.at(make_part, f="1").path)
        (tmp_path / "notes.txt").write_text("q was split")
    do_join(tmp_path, history, "1")
    do_drop(tmp_path, history, "q", ends(tmp_path, history, "1"))
    assert not (tmp_path / "raw/q").exists()


def test_a_directory_read_as_one_may_lack_what_a_failed_run_was_to_put(
    tmp_path: Path,
) -> None:
    history = History()
    fill = Runs(Step(dst=in_mart.ensures(File, Exists)), key=["f"])
    read = Runs(Step(src=read_mart, dst=notes.ensures(File, Exists)), key=[])
    write(tmp_path / "mart/sub/1")
    with pytest.raises(RuntimeError):
        with fill.enter(root=tmp_path, f="2", history=history):
            raise RuntimeError
    with read.enter(root=tmp_path, history=history):
        write(tmp_path / "notes.txt")
    with pytest.raises(UnsettledError, match="may have left"):
        history.gather(read, notes.ensures(File, Exists), [{"root": tmp_path}])


def test_an_empty_input_settles_a_key_that_was_withdrawn(tmp_path: Path) -> None:
    history = History()
    write(tmp_path / "raw/p")
    do_split(tmp_path, history, "p", "1")
    write(tmp_path / "raw/q")
    with pytest.raises(RuntimeError):
        with split.enter(root=tmp_path, k="q", history=history) as run:
            write(run.at(make_part, f="1").path)
            raise RuntimeError
    (tmp_path / "raw/q").unlink()
    (tmp_path / "part/1/q").unlink()
    do_join(tmp_path, history, "1")
    with pytest.raises(UnsettledError, match="may have left out"):
        ends(tmp_path, history, "1")
    write(tmp_path / "raw/q", "")
    do_split(tmp_path, history, "q")
    do_join(tmp_path, history, "1")
    assert len(ends(tmp_path, history, "1")) == 1


def test_a_directory_read_as_one_may_lack_what_a_failed_run_deleted(
    tmp_path: Path,
) -> None:
    history = History()
    clear = Runs(Step(old=in_mart.ensures(Absent)), key=["f"])
    read = Runs(Step(src=read_mart, dst=notes.ensures(File, Exists)), key=[])
    write(tmp_path / "mart/sub/1")
    with pytest.raises(RuntimeError):
        with clear.enter(root=tmp_path, f="2", history=history):
            raise RuntimeError
    with read.enter(root=tmp_path, history=history):
        write(tmp_path / "notes.txt")
    with pytest.raises(UnsettledError, match="may have left out, or deleted"):
        history.gather(read, notes.ensures(File, Exists), [{"root": tmp_path}])


@pytest.mark.parametrize("before", ["outside", "changed", "failed", "produced"])
def test_kept_provenance_survives_replay(
    tmp_path: Path, log: Path, before: str
) -> None:
    write(tmp_path / "a/x/1")
    path = tmp_path / "b/x/1"
    with History.open(log, copy, merge) as h:
        if before != "outside":
            do_copy(tmp_path, h)
        if before in {"outside", "changed"}:
            write(path, "unrecorded")
        if before == "failed":
            with pytest.raises(RuntimeError):
                with copy.enter(root=tmp_path, k="x", history=h):
                    # Even a failure with no detectable change breaks provenance.
                    raise RuntimeError
        settle()
        for _ in range(2):
            with copy.enter(root=tmp_path, k="x", history=h) as run:
                run.at(read_a, f="1")
                run.keep(make_b, f="1")
            assert isinstance(run.receipt.all(make_b)[0], Retained)
        with merge.enter(root=tmp_path, k="x", history=h) as join:
            join.at(read_b, f="1")
            write(join[make_one].path)
    with History.open(log, copy, merge) as h:
        for runs, port in ((copy, make_b), (merge, make_one)):
            if before == "produced":
                assert len(h.gather(runs, port, of(tmp_path))) == 1
            else:
                with pytest.raises(
                    UnsettledError, match="producer|changed after|may have left"
                ):
                    h.gather(runs, port, of(tmp_path))
        do_copy(tmp_path, h)
        assert len(h.gather(copy, make_b, of(tmp_path))) == 1


def test_ownership_is_required_even_for_one_file(tmp_path: Path, log: Path) -> None:
    for port in (make_total, (P(root) / f).ensures(File, Exists)):
        step = Step(src=read_one, out=port)
        for bad in ([], ["src"], ["unknown"]):
            with pytest.raises(ValueError, match="shared_outputs"):
                Runs(step, key=["k"], open=port.param_names & {"f"}, shared_outputs=bad)
        runs = Runs(
            step, key=["k"], open=port.param_names & {"f"}, shared_outputs=["out"]
        )
        assert not runs.owns(port)
        write(tmp_path / "one/x.csv")
        with History.open(log, runs) as h:
            with runs.enter(root=tmp_path, k="x", history=h) as r:
                write((r.at(port, f="shared") if runs.open else r[port]).path)
                with pytest.raises(ValueError):
                    r.unlisted(port)
        with History.open(log, runs) as h:
            receipt = h.runs[0].receipt
            assert receipt.unsearched == {"out"}
            assert len(receipt.named(port)) == 1
            with pytest.raises(UnsettledError):
                receipt.all(port)
            with pytest.raises(UnsettledError):
                h.gather(runs, port, of(tmp_path))
        log.unlink()
    with pytest.raises(ValueError, match="shared_outputs"):
        Runs(copy.step, key=["k"], open=["f"], shared_outputs=["dst"])
    x = Param("x")
    with pytest.raises(ValueError, match="shared_outputs"):
        Runs(Step(out=(P(root) / T(t"{x:.1f}.csv")).ensures(File, Exists)), key=["x"])


@pytest.mark.parametrize(
    "header",
    [
        '{"wend.history": 0}',
        '{"wend.history": 3}',
        '{"wend.history": 2.0}',
        '{"wend.history": true}',
        '{"wend.history": "2"}',
        '{"wend.history": null}',
        '{"wend.history": 99, "wend.history": 2}',
        '{"wend.history": 2, "other": 1}',
        "[]",
        "{}",
    ],
)
def test_unknown_format_is_never_repaired(
    tmp_path: Path, log: Path, header: str
) -> None:
    dest = tmp_path / "new"
    for suffix in ("", '\n{"began":'):
        data = (header + suffix).encode()
        log.write_bytes(data)
        with pytest.raises(UnsettledError):
            History.open(log, copy)
        with pytest.raises(UnsettledError):
            History.migrate_v1(log, dest, copy)
        assert log.read_bytes() == data and not dest.exists()


def test_migrate_original_log(tmp_path: Path, log: Path) -> None:
    # Written at 9ce33ea, with its absolute root renamed to /lake.
    original = Path(__file__).with_name("fixtures") / "history-v1.jsonl"
    data = original.read_bytes() + b'{"began":'
    log.write_bytes(data)
    dest = tmp_path / "new"
    shared = Runs(Step(src=read_one, dst=make_total), key=["k"], shared_outputs=["dst"])
    with pytest.raises(UnsettledError, match="migrate_v1"):
        History.open(log, copy, shared)
    with pytest.raises(UnsettledError, match="not given"):
        History.migrate_v1(log, dest, copy)
    assert not dest.exists()
    History.migrate_v1(log, dest, copy, shared)
    assert log.read_bytes() == data
    with pytest.raises(FileExistsError):
        History.migrate_v1(log, dest, copy, shared)
    with History.open(dest, copy, shared) as h:
        first, second, third = h.runs
        assert isinstance(first.receipt.all(make_b)[0], Produced)
        assert isinstance(second.receipt.all(make_b)[0], Retained)
        assert third.receipt.unsearched == {"dst"}
        do_copy(tmp_path, h)
    with History.open(dest, copy, shared) as h:
        assert len(h.runs) == 4


def test_migrated_v1_orphan_keep_is_refused(tmp_path: Path, log: Path) -> None:
    # A real look on this disk, serialised with the old declaration fingerprint.
    write(tmp_path / "b/x/1")
    settle()
    with History.open(log, copy) as h:
        with copy.enter(root=tmp_path, k="x", history=h) as run:
            run.keep(make_b, f="1")
    _, begin, end = map(json.loads, log.read_text().splitlines())
    begin["of"] = "6f9b8fff8f83d414"
    log.write_text(
        "".join(json.dumps(x) + "\n" for x in ({"wend.history": 1}, begin, end))
    )
    dest = tmp_path / "converted"
    History.migrate_v1(log, dest, copy)
    with History.open(dest, copy) as h:
        with pytest.raises(UnsettledError, match="producer"):
            h.gather(copy, make_b, of(tmp_path))


def test_a_different_output_can_name_another_keys_file() -> None:
    first = (P(root) / T(t"{k}.csv")).ensures(File, Exists)
    other = (P(root) / T(t"a{k}.csv")).ensures(File, Exists)
    with pytest.raises(ValueError, match="shared_outputs"):
        Runs(Step(first=first, other=other), key=["k"])


@pytest.mark.parametrize("change", ["created", "removed", "absent", "other"])
def test_a_kept_directory_cannot_be_relabelled(
    tmp_path: Path, log: Path, change: str
) -> None:
    out = (P(root) / "d" / k).ensures(Dir, Exists)
    runs = Runs(Step(out=out), key=["k"])
    (tmp_path / "d/x").mkdir(parents=True)
    with History.open(log, runs) as h:
        with runs.enter(root=tmp_path, k="x", history=h) as r:
            r.keep(out)
    with History.open(log, runs) as h:
        with pytest.raises(UnsettledError, match="producer"):
            h.gather(runs, out, of(tmp_path))
    header, begin, end = map(json.loads, log.read_text().splitlines())
    end["files"][0][4] = change
    data = "".join(json.dumps(x) + "\n" for x in (header, begin, end)).encode()
    log.write_bytes(data)
    with pytest.raises(UnsettledError, match="change disagrees"):
        History.open(log, runs)
    assert log.read_bytes() == data


def test_migration_checks_evidence_bindings(tmp_path: Path, log: Path) -> None:
    original = Path(__file__).with_name("fixtures") / "history-v1.jsonl"
    header, begin, end, *_ = map(json.loads, original.read_text().splitlines())
    end["files"][1][3]["k"] = "y"
    data = "".join(json.dumps(x) + "\n" for x in (header, begin, end)).encode()
    log.write_bytes(data)
    dest = tmp_path / "new"
    with pytest.raises(UnsettledError, match="bindings disagree"):
        History.migrate_v1(log, dest, copy)
    assert not dest.exists() and log.read_bytes() == data


def test_hidden_production_round_trips_but_cannot_back_a_keep(
    tmp_path: Path, log: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from wend import history as subject

    out = (P(root) / k).requires(Creatable)
    create = Runs(Step(dst=out), key=["k"])
    after = (P(root) / k).ensures(File, Exists)
    retain = Runs(Step(dst=after), key=["k"])
    path = tmp_path / "x"
    look = subject._look
    with History.open(log, create, retain) as h, monkeypatch.context() as mp:
        with create.enter(root=tmp_path, k="x", history=h) as run:
            write(run[out].path)
            mp.setattr(subject, "_look", lambda p: () if p == path else look(p))
        assert isinstance(run.receipt.all(out)[0], Produced)
    settle()
    with History.open(log, create, retain) as h:
        with retain.enter(root=tmp_path, k="x", history=h) as run:
            run.keep(after)
        with pytest.raises(UnsettledError, match="unverified origin"):
            h.gather(retain, after, of(tmp_path))


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_nonfinite_bindings_cannot_make_an_unreadable_log(
    tmp_path: Path, log: Path, value: float
) -> None:
    with History.open(log, copy) as h:
        with pytest.raises(ValueError, match="finite floats"):
            with copy.enter(root=tmp_path, k=value, history=h):
                pytest.fail("entered")
        assert not h.runs
    with History.open(log, copy) as h:
        assert not h.runs

    original = Path(__file__).with_name("fixtures") / "history-v1.jsonl"
    data = original.read_bytes().replace(
        b'"k": "x"', b'"k": ' + json.dumps(value).encode(), 1
    )
    log.write_bytes(data)
    with pytest.raises(UnsettledError, match="finite floats"):
        History.migrate_v1(log, tmp_path / "converted", copy)
    assert log.read_bytes() == data and not (tmp_path / "converted").exists()

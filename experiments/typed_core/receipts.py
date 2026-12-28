"""What `wend.history` lets a function ask of its caller, and the misuses that both
type checkers reject: each is marked with an E comment (see check.py)."""

from pathlib import Path
from typing import Literal, assert_type

from wend import (
    Absent,
    Checked,
    Confirmed,
    Exists,
    File,
    P,
    Param,
    Readable,
    Step,
    T,
)
from wend.history import (
    History,
    Observed,
    Outcome,
    Produced,
    Receipt,
    Retained,
    Run,
    Runs,
    Settled,
    Standing,
    Unverified,
    Whole,
)


root, k, p = Param("root"), Param("k", type=int), Param("p", type=int)
src = (P(root) / "in" / T(t"{k}.csv")).requires(File, Exists, Readable)
MID = P(root) / "mid" / T(t"{p}") / T(t"{k}.csv")
mid, gone = MID.ensures(File, Exists), MID.ensures(Absent)
split = Runs(Step(src=src, mid=mid), key=["k"], open=["p"])

type Input = Checked[Literal["file", "exists", "read"]]
type Made = Confirmed[Literal["file", "exists"]]
type Gone = Confirmed[Literal["absent"]]


def load(e: Input) -> None: ...
def publish(e: Made) -> None: ...
def forget(e: Gone) -> None: ...
def keep(o: Outcome[Literal["file"]]) -> None: ...
def credit(o: Produced[Literal["file", "exists"]]) -> None: ...
def seen(o: Observed[Literal["file", "exists"]]) -> None: ...
def purge(w: Whole[Literal["file", "exists"]]) -> None: ...


def body(run: Run) -> None:
    load(run[src])
    path: Path = run.at(mid, p=1).path
    publish(run.at(mid, p=2))  # E: named is not made
    publish(run[src])  # E: an entry's evidence is not an exit's
    load(run.at(mid, p=3))  # E: nothing was required of it
    run.all(mid)  # E: a run is not its receipt
    split.enter({"root": path, "k": 1}).receipt  # E: nor is one not yet entered


def after(run: Run, history: History) -> None:
    receipt = run.receipt
    assert_type(receipt, Receipt)
    for o in receipt.all(mid):
        publish(o.evidence)
        load(o.evidence)  # E: an exit's evidence is not an entry's
        forget(o.evidence)  # E: it was made, not removed
        publish(o)  # E: an outcome is not its evidence
        o.change = "created"  # E: a record is not altered
        credit(o)  # E: it may be kept, or unverified
        if isinstance(o, Produced):
            credit(o)
        elif isinstance(o, Retained):
            credit(o)  # E: kept is not made
        elif isinstance(o, Unverified):
            credit(o)  # E: there is not made
            assert_type(o.why, str)
        else:
            seen(o)  # nothing else is left
    for o in receipt.all(gone):
        forget(o.evidence)
        publish(o.evidence)  # E: likewise
    publish(receipt[mid])
    publish(receipt[src])  # E: it ensures nothing
    receipt.at(mid, p=1)  # E: it is over
    earlier: tuple[Run, ...] = history.runs
    publish(earlier[0].receipt[mid])
    whole = history.gather(split, mid, of=[{"root": "/", "k": 1}])
    publish(whole.outcomes[0].evidence)
    purge(whole)
    purge(receipt)  # E: one run is not the whole
    purge(receipt.all(mid))  # E: nor are its files, however many
    purge(receipt.named(mid))  # E: likewise
    for o in whole:
        assert_type(o, Settled[Literal["file", "exists"]])  # none is unverified
        credit(o)  # E: but it may be kept
    now = history.since(receipt)
    assert_type(now, Standing)
    publish(now)  # E: standing is not evidence
    purge(now)  # E: nor a whole
    assert_type(now.receipt, Receipt)
    receipt.outcomes = ()  # E: a receipt is not altered
    receipt.unsearched = frozenset()  # E: likewise
    again = mid.confirmed(root="/", k=1, p=1)
    publish(again)  # looked at again: an observation
    credit(again)  # E: which does not say who made it
    history.since(again)  # E: or bring a receipt back
    history.since(run)  # E: only a whole run is asked about
    alone = whole.outcomes[0].evidence
    history.since(alone)  # E: evidence alone has no place in the order
    history.gather(split, mid)  # E: which runs make up the whole is asked
    at = {"root": "/", "k": 2}
    split.enter(at, history=history, resting_on=whole)
    split.enter(at, history=history, resting_on=[receipt, whole])
    split.enter(at, history=history, resting_on=run)  # E: it may not be over
    split.enter(at, history=history, resting_on=[again])  # E: an observation has no run
    split.enter(at, history=history, resting_on=now)  # E: what stood may stand no more

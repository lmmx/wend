"""What the successor data-steps API lets a function ask, and the misuses both
type checkers reject (each marked with an E comment, and no other).

    uv run --python 3.14 python experiments/typed_core/successor_typing.py
"""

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
    Same,
    Step,
    T,
)
from wend._experimental.successor import (
    Crossings,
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
        publish(o.evidence)  # E
    publish(receipt[mid])
    publish(receipt[src])  # E: it ensures nothing
    receipt.at(mid, p=1)  # E: it is over
    whole = history.gather(split, mid, of=[{"root": "/", "k": 1}])
    publish(whole.outcomes[0].evidence)
    purge(whole)
    purge(receipt)  # E: one run is not the whole
    purge(receipt.all(mid))  # E: nor are its files, however many
    purge(receipt.named(mid))  # E
    for o in whole:
        assert_type(o, Settled[Literal["file", "exists"]])  # none is unverified
        credit(o)  # E: but it may be kept
    now = history.since(receipt)
    assert_type(now, Standing)
    publish(now)  # E: standing is not evidence
    purge(now)  # E: nor a whole
    assert_type(now.receipt, Receipt)
    receipt.outcomes = ()  # E: a receipt is not altered
    receipt.unsearched = frozenset()  # E
    again = mid.confirmed(root="/", k=1, p=1)
    publish(again)  # looked at again: an observation
    credit(again)  # E: which does not say who made it
    history.since(again)  # E: or bring a receipt back
    history.since(run)  # E: only a whole run is asked about
    alone = whole.outcomes[0].evidence
    history.since(alone)  # E: evidence alone has no place in the order
    history.gather(split, mid)  # E: which runs make up the whole is asked
    with split.enter({"root": "/", "k": 2}, history=history, resting_on=(receipt, whole)):
        pass
    with split.enter({"root": "/", "k": 2}, history=history, resting_on=(run,)):  # E: live run cannot be rested on
        pass
    with split.enter({"root": "/", "k": 2}, history=history, resting_on=(again,)):  # E: bare observation cannot be rested on
        pass


def static() -> None:
    assert_type(split.crossings(), Crossings)
    split.crossings(split, Same("k"), assuming=["k"])  # E: a promise is a constraint
    publish(split.crossings())  # E: a proof about runs is not evidence of a file
    keep(split.crossings())  # E: nor an outcome
    purge(split.crossings())  # E: nor a whole


if __name__ == "__main__":
    import sys

    from checkers import errors

    here = Path(__file__)
    lines = here.read_text().splitlines()
    stop = lines.index('if __name__ == "__main__":')
    want = {n for n, x in enumerate(lines, 1) if "  # E" in x and n < stop}
    bad = 0
    for checker in ("pyright", "ty"):
        got = errors(checker, here)
        bad += got != want
        print(
            f"{checker}: {len(got & want)} of {len(want)} misuses rejected;"
            f" missed {sorted(want - got)}, extra {sorted(got - want)}"
        )
    sys.exit(bool(bad))

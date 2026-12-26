"""What a data-dependent step's types let a function ask, and the misuses both
checkers reject (each line marked with an E comment, and no other).

    python experiments/typed_core/data_steps.py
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
from wend._experimental.data_steps import (
    Crossings,
    Doubt,
    History,
    Outcome,
    Receipt,
    Run,
    Runs,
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
    for o in receipt.all(gone):
        forget(o.evidence)
        publish(o.evidence)  # E
    publish(receipt[mid])
    publish(receipt[src])  # E: it ensures nothing
    receipt.at(mid, p=1)  # E: it is over
    whole = history.gather(split, mid, of=[{"root": "/", "k": 1}])
    publish(whole[0].evidence)
    assert_type(history.since(receipt), tuple[Doubt, ...])
    history.since(run)  # E: only a whole run is asked about
    history.since(whole[0].evidence)  # E: evidence alone has no place in the order
    history.gather(split, mid)  # E: which runs make up the whole is asked


def static() -> None:
    assert_type(split.crossings(), Crossings)
    split.crossings(split, Same("k"), assuming=["k"])  # E: a promise is a constraint
    publish(split.crossings())  # E: a proof about runs is not evidence of a file
    keep(split.crossings())  # E: nor an outcome


if __name__ == "__main__":
    import sys

    from checkers import errors

    here = Path(__file__)
    want = {n for n, x in enumerate(here.read_text().splitlines(), 1) if "  # E" in x}
    want = {
        n
        for n in want
        if n < here.read_text().splitlines().index('if __name__ == "__main__":')
    }
    bad = 0
    for checker in ("pyright", "ty"):
        got = errors(checker, here)
        bad += got != want
        print(f"{checker}: {len(got & want)} of {len(want)} misuses rejected;"
              f" missed {sorted(want - got)}, extra {sorted(got - want)}")  # fmt: skip
    sys.exit(bool(bad))

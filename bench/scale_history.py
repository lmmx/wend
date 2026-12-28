"""How the cost of asking a history grows with the runs in it.

    uv run python bench/scale_history.py [runs ...]

Each run reads one file and writes one, the next reads that, and the runs are of as many
keys as there are. `gather` is of all of them; `since`, `enter` and `one` are of one.
"""

import sys
import tempfile
import time
from pathlib import Path

from wend import Exists, File, P, Param, Readable, Step, T
from wend.history import History, Runs


root, k = Param("root"), Param("k", type=int)
raw = (P(root) / "raw" / T(t"{k}.csv")).requires(File, Exists, Readable)
clean = (P(root) / "clean" / T(t"{k}.csv")).ensures(File, Exists)
report = (P(root) / "report" / T(t"{k}.csv")).ensures(File, Exists)
cleans = Runs(Step(src=raw, dst=clean), key=["k"])
reports = Runs(Step(src=clean.requires(File, Exists, Readable), dst=report), key=["k"])


def ms(f) -> float:
    start = time.perf_counter()
    f()
    return (time.perf_counter() - start) * 1000


def measure(n: int, kept: bool) -> None:
    with tempfile.TemporaryDirectory() as d:
        at = Path(d)
        for folder in ("raw", "clean", "report"):
            (at / folder).mkdir()
        for i in range(n):
            (at / "raw" / f"{i}.csv").write_text("x")
        history = History.open(at / "log", cleans, reports) if kept else History()

        def run(runs: Runs, i: int) -> None:
            with runs.enter(root=at, k=i, history=history) as r:
                r[runs.step.paths["dst"]].path.write_text("y")

        def fill() -> None:
            for i in range(n):
                run(cleans, i), run(reports, i)

        filled = ms(fill)
        of = [{"root": at, "k": i} for i in range(n)]
        whole = history.gather(reports, report, of)
        row = {
            "enter": filled / (2 * n),
            "since": ms(lambda: history.since(whole.receipts[0])),
            "one": ms(lambda: history.gather(reports, report, of[:1])),
            "gather": ms(lambda: history.gather(reports, report, of)),
        }
        if kept:
            history.close()
            row["open"] = ms(lambda: History.open(at / "log", cleans, reports))
        cells = "  ".join(f"{name} {t:8.2f} ms" for name, t in row.items())
        print(
            f"{2 * n:6} runs, {'kept in a file' if kept else 'in memory':14}  {cells}"
        )


if __name__ == "__main__":
    for n in [int(x) for x in sys.argv[1:]] or [50, 500, 2000]:
        for kept in (False, True):
            measure(n // 2, kept)

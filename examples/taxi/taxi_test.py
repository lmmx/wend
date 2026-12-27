"""The demo's claims, on synthetic raw files (no download needed)."""

import itertools
from datetime import datetime
from importlib.metadata import version
from pathlib import Path

import baseline
import pipeline
import polars as pl
import pytest
from lake import (
    Lake,
    compact,
    file_month,
    file_year,
    lake,
    partition,
    partition_naive,
    plan,
)

import wend
from wend import Differ, Exists, File, MissingBindingError, Same, Step, relate_runs
from wend.effects import EffectGraph


MONTHS = [(2024, 1), (2024, 2), (2024, 3)]
KEYS = list(
    itertools.product(("green", "yellow"), (2008, 2024), (1, 12), (2024,), (1, 2))
)


@pytest.fixture
def cache(tmp_path):
    """Three raw files of 5 trips; February's and March's hold one from the month before."""
    out = tmp_path / "cache"
    out.mkdir()
    for y, m in MONTHS:
        at = [datetime(y, m, d) for d in range(1, 6 if m == 1 else 5)]
        at += [datetime(y, m - 1, 28)] if m > 1 else []
        pl.DataFrame({"lpep_pickup_datetime": at}).write_parquet(
            out / f"green_tripdata_{y}-{m:02d}.parquet"
        )
    return out


def test_wend_is_the_installed_release():
    assert "site-packages" in wend.__file__ and version("wend") == "0.6.1"


@pytest.mark.parametrize(
    "partition_step, conflicts", [(partition, 0), (partition_naive, 3)]
)
def test_conflicts_are_found_before_running(partition_step, conflicts):
    graph = plan("/lake", ["green"], MONTHS, partition=partition_step)
    assert len(graph.conflicts) == conflicts


@pytest.mark.parametrize(
    "step, answer", [(partition, "never"), (partition_naive, "sometimes")]
)
def test_whether_any_two_source_files_can_share_an_output(step, answer):
    out = step.paths["out"]
    files = Same("lake", "service"), Differ("file_year", "file_month")
    assert relate_runs(out, out, *files).same == answer


def test_every_compaction_waits_for_every_partition_of_its_service():
    graph = plan("/lake", ["green", "yellow"], MONTHS)
    needs = graph.dependencies()
    for s, (y, m) in itertools.product(["green", "yellow"], MONTHS):
        want = {f"partition {s} {fy}-{fm:02d}" for fy, fm in MONTHS}
        assert needs[f"compact {s} {y}-{m:02d}"] == want


def test_planned_order_keeps_every_trip_and_the_mistakes_do_not(cache, tmp_path):
    def run(name, partition_step, order=None):
        root = pipeline.fresh(tmp_path, name, cache)
        pipeline.execute(plan(root, ["green"], MONTHS, partition=partition_step), order)
        return pipeline.monthly_rows(root)

    loop = [
        f"{k} green {y}-{m:02d}" for y, m in MONTHS for k in ("partition", "compact")
    ]
    assert run("good", partition) == {"2024-01": 6, "2024-02": 5, "2024-03": 4}
    assert run("loop", partition, loop) == {"2024-01": 5, "2024-02": 4, "2024-03": 4}
    assert run("naive", partition_naive) == {"2024-01": 1, "2024-02": 1, "2024-03": 4}


def test_a_wrong_declaration_gives_a_wrong_answer():
    """If the step claims a file holds only its own month, wend believes it."""
    claim = Step(
        out=lake.trips.bind(year=file_year, month=file_month).ensures(File, Exists)
    )
    graph = EffectGraph(
        {
            "feb": claim.bind(lake="/l", service="green", file_year=2024, file_month=2),
            "jan": compact.bind(lake="/l", service="green", year=2024, month=1),
        },
        shared=False,
    )
    assert graph.independent("feb", "jan")


def test_a_step_cannot_be_entered_while_an_output_is_unbound(cache, tmp_path):
    root = pipeline.fresh(tmp_path, "lake", cache)
    with pytest.raises(MissingBindingError):
        partition.check(lake=root, service="green", file_year=2024, file_month=1)


# -- wend and the baseline agree wherever both have an answer --------------------


@pytest.mark.parametrize("key", KEYS)
def test_both_render_and_parse_alike(key):
    root = Path("/lake")
    service, year, month, file_year, file_month = key
    for name, made in {
        "trips": baseline.Trips(*key),
        "raw": baseline.Raw(service, file_year, file_month),
        "monthly": baseline.Monthly(service, year, month),
    }.items():
        entry, path = getattr(Lake(root), name), made.path(root)
        assert entry.resolve(**made._asdict()) == path
        assert dict(entry.match(path)) == made._asdict()
        assert baseline.parse(type(made), path, root) == made


STRAYS = [
    "trips/service=green/year=2024/month=1/from-2024-01.parquet",
    "trips/service=green/year=2024/month=13/from-2024-01.parquet",
    "trips/service=blue/year=2024/month=01/from-2024-01.parquet",
    "trips/service=green/year=2024/month=01/from-2024-01.parquet.tmp",
    "raw/yellow/green_tripdata_2024-01.parquet",
    "monthly/green/02024-01.parquet",
]


@pytest.mark.parametrize("stray", STRAYS)
def test_both_reject_strays(stray, tmp_path):
    for s in ("green", "yellow"):
        for path in (
            baseline.Trips(s, 2024, 1, 2024, 1).path(tmp_path),
            baseline.Monthly(s, 2024, 1).path(tmp_path),
            baseline.Raw(s, 2024, 1).path(tmp_path),
        ):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
    assert Lake(tmp_path).validate().ok and baseline.validate(tmp_path) == ([], [])
    path = tmp_path / stray
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
    assert not Lake(tmp_path).validate().ok
    assert baseline.validate(tmp_path)[0] == [path]


def test_the_baseline_finds_the_collision_once_it_knows_every_output():
    root = Path("/lake")
    seen = {"jan": [(2024, 1)], "feb": [(2024, 1), (2024, 2)]}  # from reading the files
    writes = {
        run: [baseline.month_dir(root, "green", *k) / "part-0.parquet" for k in ks]
        for run, ks in seen.items()
    }
    assert baseline.collisions(writes) == {
        baseline.month_dir(root, "green", 2024, 1) / "part-0.parquet": ["jan", "feb"]
    }


def test_the_tutorial_shows_the_recorded_output():
    here = Path(__file__).parent
    page = (
        (here / "../../docs/site/tutorial/taxi-dataset.md")
        .read_text()
        .replace("**", "")
    )
    output = (here / "output.txt").read_text()
    for label in ("planned", "month-by-month loop", "one file name per month"):
        line = next(
            x
            for x in output.splitlines()
            if x.strip().startswith(label) and x[-1].isdigit()
        )
        assert " | ".join(line.split()[-3:]) in page

"""Exercise the example jobs themselves and inspect what they left on disk."""

import json
import runpy
from pathlib import Path


def test_corrected_taxi(tmp_path, capsys):
    job = runpy.run_path(str(Path(__file__).parents[1] / "examples/rerun_taxi.py"))
    lake = tmp_path / "lake"
    job["recorded"](lake)
    output = capsys.readouterr().out
    assert "did not name" in output and "published=2: aborted" in output
    assert not (lake / "trips/month=01/from-02.csv").exists()
    assert (lake / "monthly/01.csv").read_text().splitlines() == job["JANUARY"]
    assert (lake / "monthly/02.csv").read_text().splitlines() == job["CORRECTED"]
    assert not list((lake / "raw").iterdir())


def test_corrected_wikidata(tmp_path, capsys):
    job = runpy.run_path(str(Path(__file__).parents[1] / "examples/rerun_wikidata.py"))
    release = tmp_path / "release"
    job["recorded"](release)
    output = capsys.readouterr().out
    assert "did not name" in output and "tables to move: ['claims']" in output
    assert "is not whole" in output and "with 2 there: whole, 1 file" in output
    assert not (release / "routed/labels/chunk_7.txt").exists()
    assert json.loads((release / "routed/chunk_7.json").read_text()) == {
        "labels": ["Douglas Adams"]
    }
    assert (release / "routed/claims/chunk_7.txt").read_text() == "P31 Q5"
    group = release / "compact/chunks-00000-00001.txt"
    assert group.read_text().splitlines() == ["Douglas Adams"] * 2

"""What wend says of a real pipeline's runs (``bench/wikidata_pq_steps.py``), from the paths
alone. ``bench/runs_wikidata_pq.py`` holds the declarations against its code."""

import sys
from pathlib import Path

import pytest

from wend import Differ, Same
from wend._experimental.runs import Runs, between


sys.path.insert(0, str(Path(__file__).parents[1] / "bench"))

from wikidata_pq_steps import COLLECT, KEEP, SETS, WRITE  # noqa: E402


CHUNK = Differ("chunk")
NUMBERS = [Differ(f"{name}_number") for name in SETS]


def crossings(x, y, *constraints):
    found = between(x, y, *constraints, existing=SETS.values())
    return {(c.first, c.second): c.certainty for c in found}


def test_chunks_written_at_once_meet_only_where_a_name_leaves_the_chunk_out():
    meet = {f"{name}_refs" for name in SETS}
    assert crossings(WRITE, WRITE, CHUNK) == {(k, k): "sometimes" for k in meet}
    # which the data rules out, if no two chunks start with one entity
    assert crossings(WRITE, WRITE, CHUNK, Differ("first")) == {}


def test_one_thread_must_collect_even_if_it_never_gives_a_number_twice():
    lists = {(k, k) for k in ("main_manifest", "scholar_manifest", "log")}
    found = crossings(COLLECT, COLLECT, CHUNK)
    assert {k for k, v in found.items() if v == "always"} == lists
    parts = {(f"{s}_{k}",) * 2 for s in SETS for k in ("part", "built", "index")}
    assert {k for k, v in found.items() if v == "sometimes"} == parts
    # Numbers apart, the parts are too, but not the manifests.
    found = crossings(COLLECT, COLLECT, CHUNK, *NUMBERS)
    assert {k for k, v in found.items() if v == "always"} == lists
    assert not found.keys() & parts


def test_a_chunk_is_collected_while_others_are_written():
    assert crossings(WRITE, COLLECT, CHUNK) == {}
    assert ("main_part", "main_from_.") in crossings(WRITE, COLLECT, Same("chunk"))


def test_what_a_run_may_delete_is_what_its_names_say_is_its_own():
    assert KEEP.crossings() == []
    refs = [f"{name}_refs" for name in SETS]
    with pytest.raises(ValueError, match="another key"):
        Runs(WRITE.step, key=["chunk"], open=WRITE.open, replace=refs)

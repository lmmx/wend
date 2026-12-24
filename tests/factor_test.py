"""Factored layouts (`infer(..., factor=True)`) stand for exactly the plain ones."""

import os
import re
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st

from wend import Dir, File, Param, SubPath, T
from wend._factor import cost, factor
from wend.infer import infer
from wend.schema import Cardinality, Tree, from_inferred


def bids(subjects=4):
    """A BIDS-like dataset: names built from small vocabularies."""
    out = ["dataset_description.json", "participants.tsv"]
    for s in range(1, subjects + 1):
        sub = f"sub-{s:02d}"
        out += [
            f"{sub}/anat/{sub}_{image}.{ext}"
            for image in ("T1w", "inplane")
            for ext in ("json", "nii.gz")
        ]
        out += [
            f"{sub}/func/{sub}_task-{task}_run-{r}_{end}"
            for task in ("rest", "nback")
            for r in (1, 2)
            for end in ("bold.json", "bold.nii.gz", "events.tsv")
        ]
    return out


def make(root, entries):
    for e in entries:
        p = Path(root, e)
        if e.endswith("/"):
            p.mkdir(parents=True, exist_ok=True)
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.touch()


def described(schema):
    return {
        (lay.expr.pattern, lay.cardinality.value, len(lay.expanded()))
        for lay in schema.layouts
    }


def anonymous(lay):
    """A layout without its field names, which a family may change."""
    renamed = lay.rename(**{n: f"_{i}" for i, n in enumerate(lay.expr.params)})
    stats = [
        (f.type, f.count, f.distinct, f.min, f.max, f.sample)
        for f in lay.fields.values()
    ]
    key = (renamed.expr.pattern, lay.kind, lay.count, lay.optional, lay.many)
    return (*key, repr(stats))


def problems(cls, root):
    """Problems by kind and place (a missing place shows a pattern, whose
    field names a family may change)."""
    found = cls(root).validate().problems
    return Counter((p.kind, re.sub(r"\{\w+", "{", p.path)) for p in found)


# -- what families look like --------------------------------------------------


def test_a_dataset_is_a_few_families():
    paths = bids()
    plain, schema = infer(paths), infer(paths, factor=True)
    assert len(plain.layouts) == 12
    func, anat, *records = schema.layouts
    assert func.expr.pattern == (
        "sub-{sub:02d}/func/sub-{sub:02d}_task-{task}_run-{run:d}_{part}"
    )
    assert func.each == ("task", "part") and len(func.members) == 6
    assert func.cardinality is Cardinality.AT_LEAST_ONE and func.count == 48
    assert anat.expr.pattern == "sub-{sub:02d}/anat/sub-{sub:02d}_{part2}.{ext}"
    assert anat.cardinality is Cardinality.ONE and anat.count == 16
    assert anat.expr.params["ext"].choices == {"json", "nii.gz"}
    assert sorted(r.expr.pattern for r in records) == paths[:2]
    # slots are fields like any other: statistics, matching, queries
    assert func.fields["task"].sample == ("nback", "rest")
    assert func.match("sub-01/func/sub-01_task-rest_run-2_events.tsv") == {
        "sub": 1,
        "task": "rest",
        "run": 2,
        "part": "events.tsv",
    }
    assert func.match("sub-01/func/sub-01_task-motor_run-2_events.tsv") is None
    shown = repr(schema)
    assert "4 layouts for 12" in shown and "each ext: json, nii.gz" in shown


def test_one_text_in_several_places_is_one_slot():
    paths = [
        f"s{s}/ses-{x}/s{s}_ses-{x}_scans.tsv"
        for s in (1, 2, 3)
        for x in ("meg", "mri")
    ]
    # different contents keep the two session directories apart
    paths += [f"s{s}/ses-meg/{n}.fif" for s in (1, 2, 3) for n in ("a", "b")]
    paths += [f"s{s}/ses-mri/{n}/v.nii" for s in (1, 2, 3) for n in ("t1", "t2")]
    schema = infer(paths, factor=True)
    [lay] = [lay for lay in schema.layouts if "scans" in lay.expr.pattern]
    assert lay.expr.pattern == "s{s:d}/ses-{ses}/s{s:d}_ses-{ses}_scans.tsv"
    assert lay.each == ("ses",)
    assert lay.expr.params["ses"].choices == {"meg", "mri"}
    assert lay.match("s1/ses-meg/s1_ses-mri_scans.tsv") is None


def test_a_product_is_claimed_only_when_all_of_it_was_there():
    full = [f"{a}/mod_{b}.{c}" for a in ("lib",) for b in "pqrs" for c in ("c", "h")]
    names = {lay.expr.pattern: lay for lay in infer(full, factor=True).layouts}
    assert len(names) <= 2
    holed = [p for p in full if p != "lib/mod_q.h"]
    schema = infer(holed, min_files=99, factor=True)
    assert schema.check(["lib/mod_q.h"]) == ["lib/mod_q.h"]
    assert schema.check(holed) == []


def test_a_vocabulary_that_is_a_product_becomes_two_slots():
    paths = [
        f"src/{d}/_{m}.{e}"
        for d, ms in (("one", ("ab_c", "d")), ("two", ("e", "f_g")))
        for m in ms
        for e in ("cpython-314-x86_64-linux-gnu.so", "pyx")
    ]
    schema = infer(paths, min_dirs=9, min_files=9, factor=True)
    vocabularies = [
        lay.expr.params[n].choices for lay in schema.layouts for n in lay.each
    ]
    assert {"cpython-314-x86_64-linux-gnu.so", "pyx"} in vocabularies
    assert not any("d.pyx" in v for v in vocabularies)


def test_text_that_a_product_shares_stays_in_the_pattern():
    # merged at once, the six names are {mapped.x.y_z.bam, ...}
    paths = [
        f"s{s}/{sub}/s{s}.{reads}.x.y_{sub}.{ext}"
        for s in (1, 2, 3)
        for sub in ("low", "exome")
        for reads in ("mapped", "unmapped", "chrom1", "chrom2")
        for ext in ("bam", "bam.bai", "bam.bas")
    ]
    lays = {lay.expr.pattern: lay for lay in infer(paths, factor=True).layouts}
    assert lays.keys() == {
        "s{s:d}/{dir}/s{s:d}.chrom{chrom:d}.x.y_{dir}.{ext}",
        "s{s:d}/{dir}/s{s:d}.{part}.x.y_{dir}.{ext}",
    }
    lay = lays["s{s:d}/{dir}/s{s:d}.{part}.x.y_{dir}.{ext}"]
    assert {n: lay.expr.params[n].choices for n in lay.each} == {
        "dir": {"exome", "low"},
        "part": {"mapped", "unmapped"},
        "ext": {"bam", "bam.bai", "bam.bas"},
    }
    assert lay.cardinality is Cardinality.ONE and len(lay.members) == 12


def test_a_vocabulary_has_one_name_wherever_it_is_used():
    paths = [
        f"{d}/{p}_{i:03d}.{e}"
        for d, p in (("raw", "scan"), ("clean", "image"))
        for i in (range(3) if d == "raw" else range(1))
        for e in ("json", "nii.gz")
    ]
    schema = infer(paths, factor=True)
    slots = {}
    for lay in schema.layouts:
        for n in lay.each:
            slots.setdefault(n, set()).add(lay.expr.params[n])
    assert all(len(ps) == 1 for ps in slots.values())
    assert any(p.choices == {"json", "nii.gz"} for ps in slots.values() for p in ps)


def test_unrelated_names_are_no_family():
    paths = ["LICENSE", "Makefile", "uv.lock", ".gitignore", "setup.cfg", "x.py"]
    paths += ["NOTICE", "tox.ini", "a.toml", "b.json", "c.yaml", "d.txt"]
    schema = infer(paths, min_files=9, factor=True)
    assert all(not lay.each for lay in schema.layouts)


def test_layouts_of_different_kinds_or_cardinalities_stay_apart():
    # every run has a model.pt; only one has a model.onnx
    paths = [f"runs/run_{r}/model.pt" for r in (1, 2, 3)] + ["runs/run_1/model.onnx"]
    paths += [f"runs/run_{r}/logs/" for r in (1, 2, 3)]
    schema = infer(paths, factor=True)
    assert described(schema) == described(infer(paths))


# -- ambiguity ----------------------------------------------------------------


def test_members_that_share_a_path_stay_apart():
    paths = [f"d/{n}.tar.gz" for n in "abc"] + [f"d/{n}.log.gz" for n in "xyz"]
    stem = Param("stem", type=str)
    patterns = [T(t"d/{stem}.{e}") for e in ("gz", "tar.gz", "zip", "tar.zst")]
    families = factor(patterns, ["same"] * 4, ["file"] * 4)
    for f in families:
        texts = [t for vs in f.members for t in vs]
        assert not {"gz", "tar.gz"} <= set(texts)
    # a.tar.gz has two readings, one in each of two families
    readings = [f.expr.match("d/a.tar.gz") for f in families]
    assert sum(m is not None for m in readings) == 2
    assert infer(paths, factor=True).check(paths) == []


# -- exactness, on random trees -----------------------------------------------

WORDS = ["a", "b", "ab", "a1", "json", "gz", "tar.gz", "x-y", "_a", "a..b", "{a}", "é"]
word = st.sampled_from(WORDS)
number = st.sampled_from(["1", "2", "10", "01", "02"])


@st.composite
def products(draw):
    """Unions of products of vocabularies, some with paths missing."""
    out = set()
    for _ in range(draw(st.integers(1, 4))):
        levels = draw(st.integers(1, 3))
        slots = draw(
            st.lists(
                st.lists(st.one_of(word, number), min_size=1, max_size=4, unique=True),
                min_size=levels + 1,
                max_size=levels + 2,
            )
        )
        sep = draw(st.sampled_from(["_", ".", "-"]))
        rows = [()]
        for vocabulary in slots:
            rows = [(*r, v) for r in rows for v in vocabulary]
        tied = draw(st.booleans())
        for row in rows[:40]:
            *dirs, a, b = row if len(row) > levels + 1 else (*row, "z")
            if tied and dirs:
                a = f"{dirs[0]}{sep}{a}"
            out.add("/".join([*dirs, f"{a}{sep}{b}"]))
    paths = sorted(out)
    drop = draw(st.sets(st.sampled_from(paths), max_size=3))
    paths = [p for p in paths if p not in drop] or paths
    # what is a directory is no file
    paths = [p for p in paths if not any(q.startswith(p + "/") for q in paths)]
    return [p + "/" if draw(st.integers(0, 9)) == 0 else p for p in paths]


SETTINGS = settings(
    max_examples=60, deadline=None, suppress_health_check=list(HealthCheck)
)


def neighbours(paths):
    """Paths near the given ones: other suffixes, names under other parents."""
    plain = [p.rstrip("/") for p in paths]
    names = [p.rpartition("/")[2] for p in plain]
    for p, name in zip(plain, reversed(names), strict=True):
        yield p
        yield p + ".gz"
        yield (p.rpartition("/")[0] + "/" + name).strip("/")
        yield p.replace("json", "gz").replace("a", "b", 1)


@SETTINGS
@example([f"d/{x}{n}.{e}" for x in ("a", "a1") for n in (1, 2) for e in ("gz", "b.gz")])
@example([f"{a}/{b}_{a}" for a in ("a", "b", "ab") for b in ("a", "b")])
@given(products())
def test_families_stand_for_the_plain_layouts(paths):
    for options in ({}, {"min_dirs": 99, "min_files": 99}):
        plain = infer(paths, **options)
        schema = infer(paths, factor=True, **options)
        members = schema.expanded()
        # the same patterns, kinds, counts, cardinalities and statistics
        assert Counter(map(anonymous, plain.layouts)) == Counter(
            map(anonymous, members.layouts)
        )
        assert schema.total == plain.total == sum(x.count for x in schema.layouts)
        assert schema.check(paths) == []
        # never longer to write
        slots = [lay.expr.params[n] for lay in schema.layouts for n in lay.each]
        assert cost((x.expr for x in schema.layouts), slots) <= cost(
            x.expr for x in plain.layouts
        )
        for lay in schema.layouts:
            size = 1
            for n in lay.each:
                size *= len(lay.expr.params[n].choices)
            assert len(lay.expanded()) == size  # a product, all of it observed
            for m in lay.members:
                assert (m.kind, m.cardinality) == (lay.kind, lay.cardinality)
        # as many readings of any path, by kind
        for p in neighbours(paths):
            a, b = plain.match(p), schema.match(p)
            assert Counter(x.kind for x, _ in a) == Counter(x.kind for x, _ in b), p


@SETTINGS
@given(products(), st.randoms(use_true_random=False))
def test_families_validate_as_the_plain_layouts(paths, rnd):
    plain = from_inferred(infer(paths), hidden=True)
    factored = from_inferred(infer(paths, factor=True), hidden=True)
    ns: dict = {}
    exec(factored.source("Again"), ns)  # noqa: S102 - the source is generated above
    with tempfile.TemporaryDirectory() as tmp:
        make(tmp, paths)
        for cls in (plain, factored, ns["Again"]):
            assert cls(tmp).validate().ok
        files = [p for p in paths if not p.endswith("/")]
        for p in rnd.sample(files, min(3, len(files))):
            at = Path(tmp, p)
            at.unlink()
            how = rnd.randrange(4)
            if how == 1:
                at.mkdir()
            elif how == 2:
                at.with_name(at.name + ".gz").touch()
            elif how == 3:
                other = at.with_name(rnd.choice(files).rpartition("/")[2])
                if not other.exists():
                    other.touch()
        want = problems(plain, tmp)
        assert problems(factored, tmp) == want
        assert problems(ns["Again"], tmp) == want


def test_factoring_does_not_depend_on_hashing_or_order():
    code = (
        "import sys; from wend.infer import infer; "
        "print(infer(sys.stdin.read().split(), factor=True))"
    )
    paths = bids() + [f"lib/{m}.{e}" for m in ("ab_c", "d") for e in ("so", "pyx")]
    shown = set()
    for seed, order in (("0", 1), ("1", -1), ("2", 1)):
        shown.add(
            subprocess.run(
                [sys.executable, "-c", code],
                input="\n".join(paths[::order]),
                env={**os.environ, "PYTHONHASHSEED": seed},
                capture_output=True,
                text=True,
                check=True,
            ).stdout
        )
    assert len(shown) == 1


def test_renaming_a_factored_layout_keeps_its_vocabularies():
    [lay] = [x for x in infer(bids(), factor=True).layouts if "ext" in x.each]
    ext = next(n for n in lay.each if "json" in lay.expr.params[n].choices)
    renamed = lay.rename(sub="subject", **{ext: "format"})
    assert "format" in renamed.each and ext not in renamed.each
    assert renamed.expr.params["format"].choices == lay.expr.params[ext].choices
    assert all("subject" in m.expr.params for m in renamed.members)
    assert "for each" in repr(renamed)


# -- each, in declared schemas ------------------------------------------------


def test_each_requires_every_choice(tmp_path):
    sub = Param("sub", type=int)
    ext = Param("ext", choices=["json", "nii.gz"])

    class Each(Tree):
        scan = File(T(t"sub-{sub:02d}/T1w.{ext}"), each=ext)

    class Either(Tree):
        scan = File(T(t"sub-{sub:02d}/T1w.{ext}"))

    make(tmp_path, ["sub-01/T1w.json", "sub-01/T1w.nii.gz", "sub-02/T1w.json"])
    [p] = Each(tmp_path).validate().problems
    assert (p.kind, os.path.relpath(p.path, tmp_path)) == (
        "missing",
        "sub-02/T1w.nii.gz",
    )
    # without each, one file of either kind is what a subject holds
    [p] = Either(tmp_path).validate().problems
    assert (p.kind, os.path.relpath(p.path, tmp_path)) == ("too-many", "sub-01")
    # a bound parameter leaves only its value to look for
    assert Each(tmp_path, ext="json").validate().of("missing") == []


def test_each_over_directories_finds_a_missing_one(tmp_path):
    split = Param("split", choices=["train", "valid"])
    rel = SubPath("rel")

    class Data(Tree):
        parts = Dir(T(t"data/{split}"), each=[split])
        manifest = File(T(t"data/{split}/manifest.json"), each="split")
        notes = File(
            T(t"data/{split}/notes/{rel}/{Param('n')}.md"), optional=True, many=True
        )

    make(tmp_path, ["data/train/manifest.json"])
    found = Data(tmp_path).validate().problems
    assert {(p.kind, os.path.relpath(p.path, tmp_path)) for p in found} == {
        ("missing", "data/valid"),
        ("missing", "data/valid/manifest.json"),
    }
    assert "each split" in repr(Data.parts)
    assert Data(tmp_path).scaffold(files=True) == [
        tmp_path / "data/valid",
        tmp_path / "data/valid/manifest.json",
    ]
    assert Data(tmp_path).validate().ok


def test_each_names_parameters_with_choices():
    x, y = Param("x", choices=["a", "b"]), Param("y")
    with pytest.raises(ValueError, match="not a parameter"):
        File(T(t"d/{y}"), each=x)
    with pytest.raises(ValueError, match="not a parameter"):
        File(T(t"d/{x}"), each=Param("x", choices=["a"]))
    with pytest.raises(ValueError, match="needs a parameter with choices"):
        File(T(t"d/{y}"), each="y")

"""wend._experimental.steps: the evidence of a whole step, by port, with the
endings and the files that only the data decides. The types
are checked by experiments/typed_core (lake.py, pipelines.py)."""

from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

from wend import (
    Absent,
    Checked,
    Confirmed,
    Creatable,
    Exists,
    File,
    P,
    Param,
    PathExpr,
    Readable,
    Segment,
    Step,
    T,
    Under,
)
from wend._experimental.steps import entered, finished
from wend.effects import EffectGraph
from wend.errors import (
    ConditionError,
    ContainmentError,
    MissingBindingError,
    PathOperationError,
)


root, name = Param("root"), Param("name")
layout = P(root) / T(t"{name}.csv")
raw = layout.requires(File, Exists, Readable)
out = (P(root) / T(t"{name}.txt")).requires(Absent, Creatable).ensures(File, Exists)
convert = Step(src=raw, dst=out)


@pytest.fixture
def env(tmp_path):
    (tmp_path / "a.csv").write_text("a")
    return {"root": tmp_path, "name": "a"}


def test_each_phase_gives_its_own_evidence_of_each_port(env):
    before = entered(convert, env)
    assert isinstance(before[raw], Checked) and isinstance(before[out], Checked)
    assert before[raw].atoms == {"file", "exists", "read"}
    assert before[out].atoms == {"absent", "create"}
    with pytest.raises(ConditionError):  # not made: no exit evidence at all
        finished(convert, env)
    before[out].path.write_text("made")
    after = finished(convert, env)
    assert isinstance(after[out], Confirmed)
    assert after[out].atoms == {"file", "exists"}
    assert after[raw].atoms == frozenset()


def test_entry_checks_every_port_or_gives_nothing(env):
    entered(convert, env)[out].path.write_text("already there")
    with pytest.raises(ConditionError):
        entered(convert, env)


def test_a_port_is_looked_up_with_its_declarations(env):
    # The type of the result comes from the key. A path equals itself whatever
    # it declares, so a lookup by the path alone would give evidence of three
    # atoms the type of four.
    before = entered(convert, env)
    more = raw.ensures(Exists)
    assert more == raw and hash(more) == hash(raw)
    for key in (more, layout, raw.bind(name="a"), layout.requires(Exists)):
        with pytest.raises(KeyError):
            before[key]


def test_a_base_of_the_other_phase_is_not_evidence(tmp_path):
    # `declares.under` is of both phases together.
    (tmp_path / "root").mkdir()
    (tmp_path / "away.csv").write_text("a")
    (tmp_path / "root" / "a.csv").symlink_to(tmp_path / "away.csv")
    env = {"root": tmp_path / "root", "name": "a"}
    late = layout.requires(Exists).ensures(Under(P(root)))
    early = layout.requires(Exists, Under(P(root)))
    assert late.declares.under == early.declares.under
    with pytest.raises(ContainmentError):
        early.checked(env)
    before = entered(Step(x=late), env)
    assert before[late].bases == ()
    with pytest.raises(KeyError):
        before[early]
    both = layout.requires(Exists).ensures(Exists)
    after = finished(Step(x=both.requires(Under(P(root)))), env)
    with pytest.raises(KeyError):
        after[both.ensures(Under(P(root)))]


def test_the_order_of_declarations_does_not_matter(env):
    again = layout.requires(Readable, Exists).requires(File)
    before = entered(convert, env)
    assert before[again] is before[raw]


def test_one_path_in_two_roles_gives_each_its_own(env):
    exists = layout.requires(Exists)
    before = entered(Step(a=exists, b=raw), env)
    assert before[exists].atoms == {"exists"}
    assert before[raw].atoms == {"file", "exists", "read"}


# -- what only the data decides ------------------------------------------------

chunk, table = Param("chunk", type=int), Param("table")
part = (P(root) / T(t"chunk_{chunk}.txt")).requires(Creatable)
made, gone = part.ensures(File, Exists), part.ensures(Absent)
tables = (P(root) / table / T(t"chunk_{chunk}.txt")).requires(Creatable)
built = tables.ensures(File, Exists)
route = Step(part=part, tables=built)


def routed(tmp_path, **options):
    env = {"root": tmp_path, "chunk": 3}
    return entered(route, env, open=["table"], **options)


def test_a_port_ends_as_the_body_says_and_the_exit_checks(tmp_path):
    run = routed(tmp_path)
    run[part].path.write_text("x")
    run.end(made)
    after = run.finish()
    evidence = after.get(made)
    assert evidence is not None and evidence.atoms == {"file", "exists"}
    assert after[made] is evidence
    assert after.get(gone) is None
    with pytest.raises(KeyError):
        after[gone]
    assert after[part].path == evidence.path  # the port holds of any ending


def test_a_file_left_by_an_earlier_attempt_is_not_absent(tmp_path):
    (tmp_path / "chunk_3.txt").write_text("stale")
    run = routed(tmp_path)
    run.end(gone)
    with pytest.raises(ConditionError):
        run.finish()
    run[part].path.unlink()
    after = run.finish()
    evidence = after.get(gone)
    assert evidence is not None and evidence.atoms == {"absent"}


def test_an_ending_nobody_named_is_not_guessed(tmp_path):
    run = routed(tmp_path)
    run[part].path.write_text("x")
    after = run.finish()
    assert after.get(made) is None and after.get(gone) is None
    assert after[part].atoms == frozenset()


def test_the_last_word_on_an_ending_counts(tmp_path):
    run = routed(tmp_path)
    run.end(made)
    run.end(gone)
    after = run.finish()
    assert after.get(made) is None and after.get(gone) is not None


def test_an_ending_is_the_port_ensuring_more(tmp_path):
    run = routed(tmp_path)
    layout = P(root) / T(t"chunk_{chunk}.txt")
    others: list[PathExpr[Any, Any, Any]] = [
        layout.ensures(Absent),  # requires less than was checked
        made.requires(Readable),  # requires what was not
        layout.bind(chunk=3).requires(Creatable).ensures(Absent),
    ]
    for other in others:
        with pytest.raises(KeyError):
            run.end(other)
        with pytest.raises(KeyError):
            run.finish().get(other)
    with pytest.raises(KeyError):
        run.end(tables, table="a")  # ensures less than the port does


def test_an_ending_moves_no_base_between_the_phases(tmp_path):
    run = routed(tmp_path)
    inside = (P(root) / T(t"chunk_{chunk}.txt")).requires(Creatable, Under(P(root)))
    with pytest.raises(KeyError):
        run.end(inside.ensures(Absent))  # required, and not checked at entry
    run.end(gone.ensures(Under(P(root))))
    evidence = run.finish().get(gone.ensures(Under(P(root))))
    assert evidence is not None and evidence.bases == (tmp_path,)


def test_an_ending_adds_no_effect_the_step_did_not_declare(tmp_path):
    (tmp_path / "a.csv").write_text("a")
    run = entered(Step(src=raw), {"root": tmp_path, "name": "a"})
    with pytest.raises(PathOperationError, match="may delete"):
        run.end(raw.ensures(Absent))
    out = layout.requires(Creatable)
    run = entered(Step(out=out), {"root": tmp_path, "name": "a"})
    with pytest.raises(PathOperationError, match="may read"):
        run.end(out.ensures(Readable))


def test_an_open_port_is_one_file_for_each_binding(tmp_path):
    run = routed(tmp_path)
    with pytest.raises(MissingBindingError):
        run[built]
    for name in ("claims", "terms"):
        before = run.at(built, table=name)
        assert before.atoms == {"create"}
        before.path.parent.mkdir()
        before.path.write_text(name)
    after = run.finish()
    assert [b for b, _ in after.all(built)] == [{"table": "claims"}, {"table": "terms"}]
    for bound, evidence in after.all(built):
        assert evidence.path == tmp_path / bound["table"] / "chunk_3.txt"
        assert evidence.atoms == {"file", "exists"}
        assert after.get(built, **bound) is evidence
    assert after.get(built, table="links") is None


def test_equal_values_that_name_two_files_are_two_files(tmp_path):
    k = Param("k")
    out = (P(root) / T(t"{k}.csv")).requires(Creatable).ensures(File, Exists)
    run = entered(Step(out=out), {"root": tmp_path}, open=["k"])
    for value in (1, 1.0, True):
        run.at(out, k=value).path.write_text("x")
    with pytest.raises(FileExistsError):
        run.at(out, k="1")  # another value, one name
    after = run.finish()
    assert [e.path.name for _, e in after.all(out)] == ["1.csv", "1.0.csv", "True.csv"]
    found = after.get(out, k=1.0)
    assert found is not None and found.path.name == "1.0.csv"
    (tmp_path / "1.0.csv").unlink()
    with pytest.raises(ConditionError):
        run.finish()


def test_a_default_is_bound_for_the_whole_run(tmp_path):
    year = Param("year", default="2026")
    shards = (P(root) / year / T(t"{table}.csv")).requires(Creatable)
    for y in ("2025", "2026"):
        (tmp_path / y).mkdir()
        (tmp_path / y / "old.csv").write_text("x")
    run = entered(Step(shards=shards), {"root": tmp_path}, open=["table"])
    # Another year's files are another run's.
    assert run.unlisted(shards) == [tmp_path / "2026" / "old.csv"]
    assert run.at(shards, table="new").path == tmp_path / "2026" / "new.csv"
    env = {"root": tmp_path, "year": "2025"}
    run = entered(Step(shards=shards), env, open=["table"])
    assert run.unlisted(shards) == [tmp_path / "2025" / "old.csv"]


def test_a_file_named_and_not_made_fails_the_exit(tmp_path):
    run = routed(tmp_path)
    run.at(built, table="claims")
    with pytest.raises(ConditionError):
        run.finish()


def test_an_open_port_is_named_once_and_in_full(tmp_path):
    run = routed(tmp_path)
    run.at(built, table="claims")
    with pytest.raises(FileExistsError):
        run.at(built, table="claims")
    with pytest.raises(MissingBindingError):
        run.at(built)
    with pytest.raises(TypeError):
        run.at(built, table="a", chunk=4)  # bound when it was entered
    with pytest.raises(TypeError):
        run.at(part)
    with pytest.raises(KeyError):
        run.end(built, table="terms")  # never checked


def test_what_an_earlier_attempt_left_is_listed_and_confirmed_of_nothing(tmp_path):
    for name in ("claims", "terms"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "chunk_3.txt").write_text("stale")
    (tmp_path / "terms" / "chunk_4.txt").write_text("another run's")
    run = routed(tmp_path)
    run.at(built, table="claims").path.write_text("new")
    assert run.unlisted(built) == [tmp_path / "terms" / "chunk_3.txt"]
    after = run.finish()
    assert [b for b, _ in after.all(built)] == [{"table": "claims"}]


def test_open_parameters_are_declared(tmp_path):
    with pytest.raises(MissingBindingError):
        entered(route, {"root": tmp_path, "chunk": 3})
    with pytest.raises(ValueError, match="no parameter"):
        entered(route, {"root": tmp_path, "chunk": 3}, open=["tabel"])
    with pytest.raises(ValueError, match="are open"):
        entered(route, {"root": tmp_path, "chunk": 3, "table": "a"}, open=["table"])


def test_a_step_bound_before_is_entered_with_its_own_ports(tmp_path):
    third = route.bind(root=tmp_path, chunk=3)
    run = entered(third, {}, open=["table"])
    mine = made.bind(root=tmp_path, chunk=3)
    run[part.bind(root=tmp_path, chunk=3)].path.write_text("x")
    run.end(mine)
    assert run.finish()[mine].path == tmp_path / "chunk_3.txt"
    with pytest.raises(KeyError):
        run[part]


def test_a_graph_relies_on_no_ending(tmp_path):
    # What `use` needs of the part depends on the data, so nothing in the
    # pipeline settles it; `made` declared as the port would settle it wrongly.
    use = Step(src=part.requires(File, Exists))

    def settled(first):
        graph = EffectGraph({"route": first, "use": use})
        return {o.atom for o in graph.obligations() if o.status == "discharged"}

    assert "exists" not in settled(route)
    assert "exists" in settled(Step(part=made))
    assert EffectGraph({"route": route, "use": use}).dependencies()["use"] == {"route"}


def test_both_endings_as_two_ports_would_mislead_a_graph(tmp_path):
    # Why the port says only what holds either way: a graph reads a step's
    # ports as all of them holding, so a path left absent *or* made counts as
    # absent for whoever needs that.
    both = Step(made=made, gone=gone)
    again = Step(out=made.requires(Absent))
    graph = EffectGraph({"route": both, "again": again})
    absent = [o for o in graph.obligations(["route", "again"]) if o.atom == "absent"]
    assert [o.status for o in absent] == ["discharged"]
    (tmp_path / "chunk_3.txt").write_text("made")
    with pytest.raises(ConditionError):  # nor can its own exit check pass
        both.confirm(root=tmp_path, chunk=3)
    weak = EffectGraph({"route": Step(out=part), "again": again})
    absent = [o for o in weak.obligations(["route", "again"]) if o.atom == "absent"]
    assert [o.status for o in absent] == ["external"]


# -- a pipeline of such steps, stopped anywhere --------------------------------
#
# The shape of wikidata-pq's split: workers route each chunk into two sets,
# either of which may get nothing, and a writer of its own numbers the parts in
# chunk order, moves each to its number and then gives it its line.

set_ = Segment("set", choices={"main", "scholar"})
number = Param("number", type=int)
source = (P(root) / "in" / T(t"{chunk}.txt")).requires(File, Exists, Readable)
placed = (P(root) / set_ / "routed" / T(t"chunk_{chunk}.txt")).requires(Creatable)
MAIN, SCHOLAR = placed.bind(set="main"), placed.bind(set="scholar")
split = Step(src=source, main=MAIN, scholar=SCHOLAR)
numbered = P(root) / set_ / T(t"chunk_{number}.txt")
taken = (
    (P(root) / set_ / "routed" / T(t"chunk_{chunk}.txt"))
    .requires(File, Exists)
    .ensures(Absent)
)
given = numbered.requires(Absent, Creatable).ensures(File, Exists)
move = Step(src=taken, dst=given)


class Stopped(Exception):
    pass


class Disk:
    """Every change the pipeline makes, one of which stops it: before it is
    made, or just after."""

    def __init__(self, stop=None):
        self.left, self.after = divmod(stop, 2) if stop is not None else (-1, 0)

    def _do(self, change):
        self.left -= 1
        if self.left == -1 and not self.after:
            raise Stopped
        change()
        if self.left == -1:
            raise Stopped

    def write(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        self._do(lambda: tmp.write_text(text))
        self._do(lambda: tmp.replace(path))

    def unlink(self, path):
        self._do(lambda: path.unlink(missing_ok=True))

    def rename(self, src, dst):
        self._do(lambda: src.replace(dst))

    def append(self, path, line):
        self._do(lambda: path.open("a").write(line))


def split_chunk(disk, tmp_path, n, of):
    run = entered(split, {"root": tmp_path, "chunk": n})
    lines = run[source].path.read_text().split()
    for port, name in ((MAIN, "main"), (SCHOLAR, "scholar")):
        mine = [x for x in lines if of(x) == name]
        if mine:
            disk.write(run[port].path, " ".join(mine))
            run.end(port.ensures(File, Exists))
        else:
            disk.unlink(run[port].path)
            run.end(port.ensures(Absent))
    return run.finish()


def number_part(disk, tmp_path, name, n, chunk):
    """Move a part to its number, unless an earlier attempt had just done so."""
    env = {"root": tmp_path, "set": name, "number": n, "chunk": chunk}
    try:
        after = finished(move, env)
    except ConditionError:
        run = entered(move, env)
        disk.rename(run[taken].path, run[given].path)
        after = run.finish()
    line = f"{after[given].path.name} {chunk}\n"
    disk.append(tmp_path / name / "manifest", line)


def pipeline(tmp_path, chunks, of, disk):
    have = {
        s: [int(x.split()[1]) for x in f.read_text().splitlines()]
        if (f := tmp_path / s / "manifest").exists()
        else []
        for s in ("main", "scholar")
    }
    done = tmp_path / "done"
    first = len(done.read_text().split()) if done.exists() else 0
    for n in range(first, chunks):
        ports = (("main", MAIN), ("scholar", SCHOLAR))
        # A part moved already is not routed again.
        moved = [s for s, _ in ports if n in have[s]] or [
            s
            for s, _ in ports
            if numbered.resolve(root=tmp_path, set=s, number=len(have[s])).exists()
        ]
        after = None if moved else split_chunk(disk, tmp_path, n, of)
        for s, port in ports:
            if n in have[s]:
                continue
            at = {"root": tmp_path, "set": s}
            if after is not None:
                there = after.get(port.ensures(File, Exists)) is not None
            else:
                there = any(
                    e.resolve(at, chunk=n, number=len(have[s])).exists()
                    for e in (taken, given)
                )
            if there:
                number_part(disk, tmp_path, s, len(have[s]), n)
                have[s].append(n)
        disk.append(done, f"{n}\n")


def tree(top):
    return {
        str(p.relative_to(top)): p.read_text()
        for p in sorted(top.rglob("*"))
        if p.is_file()
    }


CHUNKS = ["a1 b1", "b2", "a3", "a4 b4 b5"]


def by_letter(x):
    return {"a": "main", "b": "scholar"}[x[0]]


def start(top):
    (top / "in").mkdir(parents=True)
    for n, text in enumerate(CHUNKS):
        (top / "in" / f"{n}.txt").write_text(text)
    return top


def test_a_pipeline_stopped_at_any_change_resumes_to_the_same_files(tmp_path):
    whole = start(tmp_path / "whole")
    pipeline(whole, len(CHUNKS), by_letter, Disk())
    want = tree(whole)
    assert want["main/manifest"] == "chunk_0.txt 0\nchunk_1.txt 2\nchunk_2.txt 3\n"
    stops = 0
    while True:
        top = start(tmp_path / str(stops))
        try:
            pipeline(top, len(CHUNKS), by_letter, Disk(stops))
        except Stopped:
            pipeline(top, len(CHUNKS), by_letter, Disk())
            assert tree(top) == want, stops
            stops += 1
        else:
            break
    assert stops > 50


def test_a_part_of_an_earlier_attempt_does_not_outlive_it(tmp_path):
    # The attempt before put every line in the main set, and stopped.
    top = start(tmp_path)
    split_chunk(Disk(), top, 1, lambda x: "main")
    after = split_chunk(Disk(), top, 1, by_letter)
    assert after.get(MAIN.ensures(Absent)) is not None
    assert not (top / "main" / "routed" / "chunk_1.txt").exists()

    class Forgets(Disk):
        def unlink(self, path):
            pass

    split_chunk(Disk(), top, 1, lambda x: "main")
    with pytest.raises(ConditionError):
        split_chunk(Forgets(), top, 1, by_letter)


def test_one_writer_takes_the_evidence_of_many_workers_in_order(tmp_path):
    top = start(tmp_path)
    with ThreadPoolExecutor(4) as pool:
        after = list(
            pool.map(
                lambda n: split_chunk(Disk(), top, n, by_letter), range(len(CHUNKS))
            )
        )
    for name, port in (("main", MAIN), ("scholar", SCHOLAR)):
        parts = [
            n
            for n, a in enumerate(after)
            if a.get(port.ensures(File, Exists)) is not None
        ]
        for i, n in enumerate(parts):
            number_part(Disk(), top, name, i, n)
    assert (top / "scholar" / "manifest").read_text().split()[1::2] == ["0", "1", "3"]
    # The writer moved what the workers confirmed: theirs is of the past.
    moved = after[0].get(MAIN.ensures(File, Exists))
    assert moved is not None and not moved.path.exists()

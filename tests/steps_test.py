"""wend._experimental.steps: the evidence of a whole step, by port. The types
are checked by experiments/typed_core (lake.py, pipelines.py)."""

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
    Readable,
    Step,
    T,
)
from wend._experimental.steps import entered, finished
from wend.errors import ConditionError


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


def test_one_path_in_two_roles_gives_each_its_own(env):
    exists = layout.requires(Exists)
    before = entered(Step(a=exists, b=raw), env)
    assert before[exists].atoms == {"exists"}
    assert before[raw].atoms == {"file", "exists", "read"}

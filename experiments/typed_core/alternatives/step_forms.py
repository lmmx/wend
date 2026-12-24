"""How a step could give typed evidence of its ports, in four forms
(docs/journal/2026-12-24-guarantees.md §4). Lines marked E are errors in both
checkers."""

from collections.abc import Mapping
from typing import Any, Literal, Protocol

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
    Step,
    T,
)
from wend._experimental.events import Run, Spec, Uses
from wend._experimental.steps import entered, finished


root, name = Param("root"), Param("name")
raw = (P(root) / "raw" / T(t"{name}.csv")).requires(File, Exists, Readable)
out = (
    (P(root) / "out" / T(t"{name}.csv"))
    .requires(Absent, Creatable)
    .ensures(File, Exists)
)
type Env = Mapping[str, Any]


def load(c: Checked[Literal["file", "read"]]) -> None: ...
def publish(c: Confirmed[Literal["file", "exists"]]) -> None: ...


# 1. By name, in a dict: one type for every port, so it can claim nothing.
def by_name(step: Step, env: Env) -> dict[str, Checked]:
    return {n: e.checked(env) for n, e in step.paths.items()}


def uses_by_name(env: Env) -> None:
    load(by_name(Step(src=raw, dst=out), env)["src"])  # E: a valid use, refused


# 2. By position: precise, one overload for each number of ports.
def by_position[A, B](
    a: PathExpr[A, Any, Any], b: PathExpr[B, Any, Any], env: Env
) -> tuple[Checked[A], Checked[B]]:
    return a.checked(env), b.checked(env)


def uses_by_position(env: Env) -> None:
    src, dst = by_position(raw, out, env)
    load(src)
    load(dst)  # E: an output
    load(by_position(out, raw, env)[0])  # E: the order is the only name


# 3. By the attributes of a class: precise, and a wrong name is an error. A
# second way to declare a step, and entry evidence only.
class Convert(Spec):
    src = Uses(raw)
    dst = Uses(out)


def uses_by_class(run: Run, env: Env) -> None:
    with run.enter(Convert, env) as s:
        load(s.src)
        load(s.dst)  # E: an output
        s.missing  # E: no such port
    publish(run.confirmation(Convert.dst, env))
    publish(run.confirmation(Convert.src, env))  # E: an input


# 4. By the port's own expression: precise, both phases, on today's Step. A
# port of another step is refused when it runs, not by the checker.
def uses_by_port(env: Env) -> None:
    step = Step(src=raw, dst=out)
    before = entered(step, env)
    load(before[raw])
    load(before[out])  # E: an output
    after = finished(step, env)
    publish(after[out])
    publish(before[out])  # E: the wrong phase
    before[raw.bind(name="x")]  # accepted; KeyError when it runs


# -- evidence of one path, within one scope ------------------------------------


class Of[S, A]:
    """Evidence branded with the path it is about, by a type S that stands for
    that path alone: `scoped` calls a body that must work for any S, so one
    path's evidence cannot be exchanged for another's. It should not leave the
    call either, but both checkers let it (`uses_scoped`)."""

    brand: S  # assignable, so S is invariant: one path's, not some path's

    def asks(self, a: A) -> None: ...  # contravariant in A


class Body[A, R](Protocol):
    def __call__[S](self, c: Of[S, A], /) -> R: ...


def scoped[A, R](e: PathExpr[A, Any, Any], env: Env, body: Body[A, R]) -> R:
    raise NotImplementedError


class Digest[S]:
    """What was read of the path S stands for."""

    brand: S

    def __init__(self, of: Of[S, Any]) -> None: ...


def record[S](of: Of[S, Any], digest: Digest[S]) -> None: ...


def two_paths[S1, S2](a: Of[S1, Literal["read"]], b: Of[S2, Literal["read"]]) -> None:
    record(a, Digest(a))
    record(a, Digest(b))  # E: the digest of another path


def size[S](c: Of[S, Literal["read"]]) -> int:
    return 0


def writes[S](c: Of[S, Literal["write"]]) -> int:
    return 0


def leaks[S](c: Of[S, Literal["read"]]) -> Of[S, Literal["read"]]:
    return c


def uses_scoped(env: Env) -> None:
    n: int = scoped(raw, env, size)
    scoped(raw, env, writes)  # E: not declared writable
    scoped(raw, env, leaks)  # accepted by both: the scope is not enforced
    del n

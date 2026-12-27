"""Differential equivalence oracle for EffectGraph's candidate-pruning index.

Asserts identical dependencies(), hazards, conflicts (including via="parent"),
order(), stages(), cycles(), and obligations() between indexed EffectGraph
(_index=True, the default) and exact brute-force EffectGraph (_index=False)
across 1,000+ deterministic randomized pipelines plus targeted edge cases.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Any

import pytest

from wend import (
    Absent,
    Creatable,
    Dir,
    Exists,
    File,
    Listable,
    P,
    Param,
    Readable,
    Segment,
    Step,
    SubPath,
    T,
    Writable,
)
from wend._union import union
from wend.effects import Conflict, Dependency, EffectGraph, Hazard


@dataclass(frozen=True)
class _UnionEffect:
    name: str
    expr: Any
    verbs: frozenset[str]


class _UnionStep:
    """Minimal step exposing a PathUnion port to EffectGraph."""

    def __init__(self, effects: list[_UnionEffect]) -> None:
        self._effects = effects

    def effects(self) -> list[_UnionEffect]:
        return self._effects


def _link_key(link: Dependency | Hazard | Conflict) -> tuple[Any, ...]:
    if isinstance(link, Dependency):
        return (
            "dep",
            str(link.producer),
            str(link.consumer),
            link.via,
            link.certainty,
        )
    if isinstance(link, Hazard):
        return ("haz", str(link.reader), str(link.deleter), link.certainty)
    return (
        "con",
        str(link.first),
        str(link.second),
        link.via,
        link.certainty,
        None if link.parent is None else link.parent.pattern,
    )


def _obl_key(o: Any) -> tuple[Any, ...]:
    by = None if o.by is None else (o.by.step, o.by.name, o.by.expr.pattern)
    return (str(o.port), o.atom, o.status, by)


def _assert_equivalent(
    steps: dict[str, Any],
    *,
    shared: bool = True,
    builtin_values: bool = False,
    thorough: bool = False,
    existing: list[Any] = (),
    label: str = "",
) -> None:
    kw = {
        "shared": shared,
        "builtin_values": builtin_values,
        "thorough": thorough,
        "existing": existing,
    }
    try:
        bf = EffectGraph(steps, _index=False, **kw)
    except ValueError as bf_err:
        with pytest.raises(ValueError) as idx_err:
            EffectGraph(steps, _index=True, **kw)
        assert str(idx_err.value) == str(bf_err), label
        return

    idx = EffectGraph(steps, _index=True, **kw)

    assert [_link_key(x) for x in idx.edges] == [_link_key(x) for x in bf.edges], (
        f"{label}: edges mismatch"
    )
    assert [_link_key(x) for x in idx.hazards] == [_link_key(x) for x in bf.hazards], (
        f"{label}: hazards mismatch"
    )
    assert [_link_key(x) for x in idx.conflicts] == [
        _link_key(x) for x in bf.conflicts
    ], f"{label}: conflicts mismatch"

    assert idx.dependencies() == bf.dependencies(), label
    assert idx.dependencies(certain=True) == bf.dependencies(certain=True), label
    assert idx.order() == bf.order(), label
    assert idx.stages() == bf.stages(), label
    assert idx.cycles() == bf.cycles(), label
    assert idx.cycles(certain=True) == bf.cycles(certain=True), label

    sched = None if bf.stages() is not None else list(steps)
    assert [_obl_key(o) for o in idx.obligations(sched)] == [
        _obl_key(o) for o in bf.obligations(sched)
    ], f"{label}: obligations mismatch"


def _random_expr(rng: random.Random) -> Any:
    """Generate a diverse PathExpr (or occasionally a PathUnion)."""
    head_kind = rng.choice(
        ["abs", "abs", "abs", "double_slash", "rel", "param_r", "param_r2", "param_def"]
    )
    if head_kind == "abs":
        e = P("/")
    elif head_kind == "double_slash":
        e = P("//")
    elif head_kind == "rel":
        e = P("relroot") if rng.random() < 0.5 else P(".")
    elif head_kind == "param_r":
        e = P(Param("root"))
    elif head_kind == "param_r2":
        e = P(Param("other_root"))
    else:
        default = rng.choice(["/d1", "/d2"])
        e = P(Param("root", default=default))

    n_parts = rng.randint(0, 4)
    for _ in range(n_parts):
        pk = rng.choice(
            ["lit", "lit", "lit", "dotdot", "seg_param", "tmpl", "subpath", "choice"]
        )
        if pk == "lit":
            e = e / rng.choice(["a", "b", "c", "x.csv", "y.parquet"])
        elif pk == "dotdot":
            e = e / ".."
        elif pk == "seg_param":
            e = e / Segment(rng.choice(["sp", "sq"]))
        elif pk == "tmpl":
            p = rng.choice(["p", "q", "day"])
            ext = rng.choice([".csv", ".parquet", ".done", ""])
            e = e / T(t"{Param(p)}{ext}")
        elif pk == "subpath":
            e = e / SubPath(rng.choice(["s", "t"]))
        else:
            e = e / Segment("k", choices={"a", "b", "c"})

    # Optionally wrap in a deferred operation.
    if rng.random() < 0.30:
        op = rng.choice(
            ["parent", "with_name", "with_suffix", "with_stem", "rel_to", "join"]
        )
        try:
            if op == "parent":
                e = e.parent
            elif op == "with_name":
                e = e.with_name(
                    rng.choice(["out.csv", "meta.json", T(t"{Param('p')}.dat")])
                )
            elif op == "with_suffix":
                e = e.with_suffix(rng.choice([".csv", ".done", ""]))
            elif op == "with_stem":
                e = e.with_stem(rng.choice(["stem", "other"]))
            elif op == "rel_to":
                e = e.relative_to(P("/a"))
            else:
                e = e.joinpath(rng.choice(["tail", SubPath("s"), P("/abs")]))
        except ValueError, TypeError:
            pass

    return e


def _apply_condition(rng: random.Random, expr: Any) -> Any:
    cond = rng.choice(
        [
            "read",
            "list",
            "exists_req",
            "create",
            "creatable",
            "writable",
            "delete",
            "unassigned",
            "rw",
            "file_create",
        ]
    )
    if cond == "read":
        return expr.requires(Readable)
    if cond == "list":
        return expr.requires(Listable)
    if cond == "exists_req":
        return expr.requires(Exists)
    if cond == "create":
        return expr.ensures(Exists)
    if cond == "creatable":
        return expr.requires(Creatable).ensures(Exists)
    if cond == "writable":
        return expr.requires(Writable).ensures(Exists)
    if cond == "delete":
        return expr.ensures(Absent)
    if cond == "rw":
        return expr.requires(Readable).ensures(Exists)
    if cond == "file_create":
        return expr.requires(Creatable).ensures(File, Exists)
    return expr


def _build_random_pipeline(
    rng: random.Random, *, include_union: bool = False
) -> tuple[dict[str, Any], dict[str, Any]]:
    n_steps = rng.randint(2, 7)
    steps: dict[str, Any] = {}
    for i in range(n_steps):
        n_ports = rng.randint(1, 3)
        if include_union and rng.random() < 0.25:
            effs = []
            for j in range(n_ports):
                if rng.random() < 0.5:
                    alts = [_random_expr(rng) for _ in range(rng.randint(2, 4))]
                    expr = union(alts)
                    verbs = rng.choice(
                        [
                            frozenset({"read"}),
                            frozenset({"create"}),
                            frozenset({"delete"}),
                            frozenset({"list"}),
                            frozenset(),
                        ]
                    )
                    effs.append(_UnionEffect(f"p{j}", expr, verbs))
                else:
                    raw = _apply_condition(rng, _random_expr(rng))
                    effs.append(_UnionEffect(f"p{j}", raw, raw.declares.verbs))
            steps[f"s{i}"] = _UnionStep(effs)
        else:
            ports = {
                f"p{j}": _apply_condition(rng, _random_expr(rng))
                for j in range(n_ports)
            }
            steps[f"s{i}"] = Step(ports)

    existing_choice = rng.choice(["none", "root_abs", "sub_abs", "param_root", "multi"])
    if existing_choice == "none":
        existing: list[Any] = []
    elif existing_choice == "root_abs":
        existing = [P("/a")]
    elif existing_choice == "sub_abs":
        existing = [P("/a/b")]
    elif existing_choice == "param_root":
        existing = [P(Param("root"))]
    else:
        existing = [P("/a"), P("/b/c")]

    return steps, {
        "shared": rng.choice([True, False]),
        "builtin_values": rng.choice([True, False]),
        "existing": existing,
    }


def test_differential_oracle_1200_randomized_pipelines() -> None:
    rng = random.Random(20261226)
    for i in range(1200):
        steps, kw = _build_random_pipeline(rng, include_union=(i % 4 == 0))
        _assert_equivalent(steps, label=f"seed#{i}", **kw)


def test_differential_oracle_thorough_mode() -> None:
    rng = random.Random(990011)
    for i in range(50):
        steps, kw = _build_random_pipeline(rng, include_union=False)
        _assert_equivalent(steps, thorough=True, label=f"thorough#{i}", **kw)


def test_via_parent_sibling_conflict_preserved() -> None:
    # Sibling files under missing directory /p/a must still conflict via="parent".
    steps = {
        "w1": Step(out=(P("/p/a/b/x.csv")).requires(Creatable).ensures(Exists)),
        "w2": Step(out=(P("/p/a/c/y.csv")).ensures(Exists)),
        "w3": Step(out=(P("/p/d/e/z.csv")).ensures(Exists)),
    }
    _assert_equivalent(steps, existing=[P("/p")], label="parent-sibling")
    g = EffectGraph(steps, existing=[P("/p")])
    pairs = {(c.first.step, c.second.step) for c in g.conflicts if c.via == "parent"}
    assert ("w1", "w2") in pairs
    assert ("w1", "w3") not in pairs


def test_head_param_differing_defaults_and_vs_root() -> None:
    steps = {
        "a": Step(
            out=(P(Param("root", default="/x")) / "d1" / "f.csv").ensures(Exists)
        ),
        "b": Step(
            src=(P(Param("root", default="/y")) / "d1" / "f.csv").requires(Readable)
        ),
        "c": Step(src=(P("/x/d1/f.csv")).requires(Readable)),
        "d": Step(
            out=(P(Param("other")) / "d2" / "g.csv").requires(Creatable).ensures(Exists)
        ),
    }
    for shared in (True, False):
        _assert_equivalent(
            steps, shared=shared, existing=[], label=f"head-def-{shared}"
        )
        _assert_equivalent(
            steps, shared=shared, existing=[P("/x")], label=f"head-def-ex-{shared}"
        )


def test_relative_vs_absolute_via_parent_matches_bruteforce() -> None:
    steps = {
        "abs": Step(out=P("/a/b/x.csv").requires(Creatable).ensures(Exists)),
        "rel": Step(out=P("b/y.csv").ensures(Exists)),
        "dbl": Step(out=P("//a/b/z.csv").ensures(Exists)),
    }
    _assert_equivalent(steps, existing=[P("/a")], label="cross-anchor-parent")


def test_union_over_8_alternatives_lcp_collapse() -> None:
    many = union([P(f"/pool/b{i}/file.csv") for i in range(12)])
    mixed = union([P("/alpha/x.csv"), P("rel/y.csv"), P("//unc/z.csv")])
    steps = {
        "u1": _UnionStep([_UnionEffect("src", many, frozenset({"read"}))]),
        "u2": _UnionStep([_UnionEffect("out", mixed, frozenset({"create"}))]),
        "w1": Step(out=P("/pool/b7/file.csv").ensures(Exists)),
        "w2": Step(out=P("/pool/b99/other.csv").ensures(Exists)),
        "w3": Step(out=P("/alpha/x.csv").ensures(Exists)),
        "w4": Step(out=P("rel/y.csv").requires(Creatable).ensures(Exists)),
    }
    _assert_equivalent(steps, existing=[P("/pool")], label="union-lcp")
    _assert_equivalent(steps, shared=False, existing=[], label="union-lcp-indep")


def test_deferred_nested_operations_oracle() -> None:
    r = P(Param("root"))
    s = SubPath("sub")
    p = Param("day", type=str)
    steps = {
        "d1": Step(
            out=(r / "a" / "b" / T(t"{p}.csv")).with_suffix(".done").ensures(Exists)
        ),
        "d2": Step(src=(r / "a" / "b").requires(Listable)),
        "d3": Step(src=(r / "a" / s).parent.requires(Dir, Exists)),
        "d4": Step(
            out=(r / "a" / s)
            .with_name("index.json")
            .requires(Creatable)
            .ensures(Exists)
        ),
        "d5": Step(
            out=(r / "a" / "b" / "x.csv").with_suffix(".tmp").parent.ensures(Exists)
        ),
        "d6": Step(out=(r / "c" / "d.csv").relative_to(P("/c")).ensures(Exists)),
        "d7": Step(src=(r / "a" / s).joinpath("leaf.txt").requires(Readable)),
    }
    for shared in (True, False):
        _assert_equivalent(
            steps, shared=shared, existing=[r], label=f"deferred-{shared}"
        )
        _assert_equivalent(
            steps, shared=shared, existing=[], label=f"deferred-noex-{shared}"
        )

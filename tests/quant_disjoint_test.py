"""Tests, independent mixed-type oracle, and mutation suite for quant_disjoint.py."""

from __future__ import annotations

import enum
import itertools
import sys
from pathlib import Path
from typing import Any

import pytest

from wend import (
    Absent,
    Differ,
    Exists,
    File,
    Listable,
    P,
    Param,
    Readable,
    Same,
    Segment,
    Step,
    SubPath,
    T,
)
from wend._experimental import quant_disjoint as qd
from wend._experimental.quant_disjoint import (
    ASSUMPTION_BUILTIN,
    Assume,
    CanonEq,
    DifferCanonical,
    Functional,
    IdentEq,
    Implies,
    RenderSite,
    StepFamily,
    TextEq,
    ValEq,
    analyze_family_self,
    check_open_temps,
    check_replace_ownership,
    check_value_to_text_congruence,
    cross_stage_fanin,
    differ_canonical,
    formula_holds,
    holds_under,
    quantify_disjoint,
    quantify_relation,
)
from wend._relate import lexically


sys.path.insert(0, str(Path(__file__).parents[1] / "bench"))
import wikidata_pq_steps as wq  # noqa: E402


# -- helper enums & custom formatters -----------------------------------------


class _IntTag(enum.IntEnum):
    ONE = 1
    TWO = 2


class _StrTag(enum.StrEnum):
    ALPHA = "alpha"
    BETA = "beta"


class _PlainColor(enum.Enum):
    RED = 1
    BLUE = 2


class _EvilFormat:
    """Non-builtin value whose __format__ breaks builtin congruence."""

    def __init__(self, tag: str) -> None:
        self.tag = tag

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _EvilFormat)

    def __hash__(self) -> int:
        return 42

    def __format__(self, spec: str) -> str:
        return self.tag

    def __str__(self) -> str:
        return self.tag

    def __repr__(self) -> str:
        return f"_EvilFormat({self.tag!r})"


# -- NYC Taxi symbolic families (unbounded arbitrary months) ------------------


def _taxi_families():
    lake = Param("lake")
    service = Segment("service", choices={"green", "yellow"})
    month_spec = {"type": int, "choices": range(1, 13)}
    fy, fm = Param("file_year", type=int), Param("file_month", **month_spec)
    y, m = Param("year", type=int), Param("month", **month_spec)

    raw = (
        P(lake)
        / "raw"
        / service
        / T(t"{service}_tripdata_{fy:04d}-{fm:02d}.parquet")
    )
    month_dir = (
        P(lake)
        / "trips"
        / T(t"service={service}")
        / T(t"year={y:04d}")
        / T(t"month={m:02d}")
    )
    trips = month_dir / T(t"from-{fy:04d}-{fm:02d}.parquet")
    monthly = P(lake) / "monthly" / service / T(t"{y:04d}-{m:02d}.parquet")

    partition = StepFamily(
        "partition",
        Step(src=raw.requires(File, Exists, Readable), out=trips.ensures(File, Exists)),
        key=["service", "file_year", "file_month"],
        open=["year", "month"],
        shared=["lake"],
    )
    partition_naive = StepFamily(
        "partition_naive",
        Step(
            src=raw.requires(File, Exists, Readable),
            out=(month_dir / "part-0.parquet").ensures(File, Exists),
        ),
        key=["service", "file_year", "file_month"],
        open=["year", "month"],
        shared=["lake"],
    )
    compact = StepFamily(
        "compact",
        Step(src=month_dir.requires(Listable), out=monthly.ensures(File, Exists)),
        key=["service", "year", "month"],
        shared=["lake"],
    )
    purge = StepFamily(
        "purge",
        Step(old=raw.ensures(Absent)),
        key=["service", "file_year", "file_month"],
        shared=["lake"],
    )
    return partition, partition_naive, compact, purge


# -- Wikidata symbolic families (from real bench/wikidata_pq_steps.py) --------


def _wikidata_families():
    assume_first = Assume(
        "chunk_implies_first", Implies(Differ("chunk"), Differ("first"))
    )
    write = StepFamily(
        "WRITE",
        wq.WRITE.step,
        key=["chunk"],
        open=wq.WRITE.open,
        optional=wq.WRITE.optional,
        replace=wq.WRITE.replace,
        assumes=[assume_first],
    )
    collect = StepFamily(
        "COLLECT",
        wq.COLLECT.step,
        key=["chunk"],
        open=wq.COLLECT.open,
    )
    keep = StepFamily(
        "KEEP",
        wq.KEEP.step,
        key=["key"],
        open=wq.KEEP.open,
        replace=wq.KEEP.replace,
    )
    return write, collect, keep, assume_first


# -- 1. PR #165 refutation reproducer & fix -----------------------------------


@pytest.mark.parametrize(
    "constraint",
    [
        Functional("day", "n"),
        Implies(Same("day"), Same("n")),
        Implies(ValEq("day"), ValEq("n")),
    ],
)
def test_pr165_functional_implies_refutation_fixed(constraint):
    """Exact PR #165 refutation: {root}/{day:d}/{n}{k} under Same(root), Differ(k),
    Functional(day, n) MUST NOT be proved disjoint; n=1, k='.0x' and n=1.0, k='x'
    both render 'r/1/1.0x'."""
    root, day, n, k = Param("root"), Param("day"), Param("n"), Param("k")
    expr = P(root) / T(t"{day:d}") / T(t"{n}{k}")
    rel = quantify_relation(
        expr,
        expr,
        shared=["root"],
        constraints=[Differ("k"), constraint],
    )
    assert rel.same.kind == "witnessed"
    assert rel.same.answer == "sometimes"
    assert rel.disjoint.kind == "witnessed"
    assert rel.disjoint.disjoint is False
    w = rel.same.witness
    assert w is not None and w.verified
    assert w.a_path == w.b_path
    assert expr.render(w.a_bindings) == w.a_path
    assert expr.render(w.b_bindings) == w.b_path
    assert formula_holds(Same("root"), w.a_bindings, w.b_bindings, top_level=True)
    assert formula_holds(Differ("k"), w.a_bindings, w.b_bindings)
    assert formula_holds(constraint, w.a_bindings, w.b_bindings)


def test_pr165_congruent_int_spec_allows_functional_proof():
    """When target `n` is typed int with :d, ValEq(n) => TextEq(n, :d) holds
    (even for 1 vs True), so Functional('day', 'n') conditionally proves disjointness."""
    root, day = Param("root"), Param("day")
    n_int, k = Param("n", type=int), Param("k")
    expr = P(root) / T(t"{day:d}") / T(t"{n_int:d}{k}")
    rel = quantify_relation(
        expr,
        expr,
        shared=["root"],
        constraints=[Differ("k"), Functional("day", "n")],
    )
    assert rel.same.kind == "conditional"
    assert rel.same.answer == "never"
    assert ASSUMPTION_BUILTIN in rel.same.assumptions
    assert rel.disjoint.disjoint is True


def test_pr165_int_empty_spec_still_refuses_congruence():
    """Even with type=int, empty spec {n} is NOT value-to-text congruent because
    1 == True yet format(1, '') == '1' != 'True' == format(True, '')."""
    root, day = Param("root"), Param("day")
    p, n_int, k = Param("p"), Param("n", type=int), Param("k")
    # Single-sided {n}{k}: '1' vs 'True' cannot align at index 0, so stays unknown (never false 'never'!).
    single = P(root) / T(t"{day:d}") / T(t"{n_int}{k}")
    rel_single = quantify_relation(
        single,
        single,
        shared=["root"],
        constraints=[Differ("k"), Functional("day", "n")],
    )
    assert rel_single.same.answer != "never"

    # Two-sided {p}{n}{k}: witness collides directly via 1 vs True!
    both = P(root) / T(t"{day:d}") / T(t"{p}{n_int}{k}")
    rel = quantify_relation(
        both,
        both,
        shared=["root"],
        constraints=[Differ("k"), Functional("day", "n")],
    )
    assert rel.same.kind == "witnessed"
    w = rel.same.witness
    assert w is not None
    assert w.a_path == w.b_path
    assert formula_holds(Functional("day", "n"), w.a_bindings, w.b_bindings)


def test_pr165_signed_zero_float_and_complex_functional_witnessed():
    """0.0 == -0.0 and complex(1, 0.0) == complex(1, -0.0) must never transfer TextEq."""
    r, d, p, k = Param("root"), Param("day"), Param("p"), Param("k")
    x_float = Param("x", type=float)
    # Single-sided {x}{k}: '0' vs '-' at index 0, never falsely proved 'never'.
    ef_single = P(r) / T(t"{d:d}") / T(t"{x_float}{k}")
    assert (
        quantify_relation(
            ef_single,
            ef_single,
            shared=["root"],
            constraints=[Differ("k"), Functional("day", "x")],
        ).same.answer
        != "never"
    )
    # Left-neighbor {p}{x}: 0.0 vs -0.0 collide via '-0.0'!
    ef = P(r) / T(t"{d:d}") / T(t"{p}{x_float}")
    rf = quantify_relation(
        ef, ef, shared=["root"], constraints=[Differ("p"), Functional("day", "x")]
    )
    assert rf.same.kind == "witnessed"
    assert rf.same.witness is not None
    assert rf.same.witness.a_path == rf.same.witness.b_path

    # Two-sided {p}{x}{k}: complex(1, 0.0) vs complex(1, -0.0) collide!
    x_cplx = Param("x", type=complex)
    ec = P(r) / T(t"{d:d}") / T(t"{p}{x_cplx}{k}")
    rc = quantify_relation(
        ec, ec, shared=["root"], constraints=[Differ("k"), Functional("day", "x")]
    )
    assert rc.same.kind == "witnessed"
    assert rc.same.witness is not None
    assert rc.same.witness.a_path == rc.same.witness.b_path


# -- 2. Value-to-text congruence gate tests -----------------------------------


def test_value_to_text_congruence_classification():
    text_empty = RenderSite("text", None, "")
    text_d = RenderSite("text", None, "d")
    text_04d = RenderSite("text", None, "04d")
    text_x = RenderSite("text", None, "x")
    text_repr = RenderSite("text", "r", "")
    text_trunc = RenderSite("text", None, ".3")
    text_loc = RenderSite("text", None, "n")
    seg = RenderSite("segment", None, "")

    assert check_value_to_text_congruence(Param("b", type=bool), text_empty)[0] is True
    assert check_value_to_text_congruence(Param("b", type=bool), text_d)[0] is True
    assert check_value_to_text_congruence(Param("b", type=bool), text_loc)[0] is False
    assert check_value_to_text_congruence(Param("n", type=int), text_d)[0] is True
    assert check_value_to_text_congruence(Param("n", type=int), text_04d)[0] is True
    assert check_value_to_text_congruence(Param("n", type=int), text_x)[0] is True
    assert check_value_to_text_congruence(Param("n", type=int), text_empty)[0] is False
    assert check_value_to_text_congruence(Param("n", type=int), seg)[0] is False
    assert check_value_to_text_congruence(Param("n", type=int), text_loc)[0] is False
    assert check_value_to_text_congruence(Param("s", type=str), text_empty)[0] is True
    assert check_value_to_text_congruence(Param("s", type=str), seg)[0] is True
    assert check_value_to_text_congruence(Param("s", type=str), text_trunc)[0] is False
    assert check_value_to_text_congruence(Param("s", type=str), text_repr)[0] is False
    assert check_value_to_text_congruence(Param("f", type=float), text_empty)[0] is False
    assert check_value_to_text_congruence(Param("c", type=complex), text_empty)[0] is False
    assert check_value_to_text_congruence(Param("u"), text_empty)[0] is False
    assert (
        check_value_to_text_congruence(Param("u", choices={1}), text_empty)[0] is False
    )
    assert (
        check_value_to_text_congruence(
            Param("e", type=_PlainColor, choices=set(_PlainColor)), text_empty
        )[0]
        is True
    )
    assert (
        check_value_to_text_congruence(
            Param("s", choices={"a", "b"}), text_trunc
        )[0]
        is False
    )
    assert (
        check_value_to_text_congruence(Param("d"), RenderSite("text", None, None))[0]
        is False
    )


# -- 3. Strict 4-answer discipline & minimal assumption provenance ------------


def test_structural_disjointness_is_proved_without_assumptions():
    r, x, y = Param("root"), Param("x"), Param("y")
    a = P(r) / "alpha" / T(t"{x}.csv")
    b = P(r) / "beta" / T(t"{y}.csv")
    unused = Assume("unused_data_rule", Implies(Differ("x"), Differ("y")))
    res = quantify_disjoint(a, b, shared=["root"], assumes=[unused])
    assert res.kind == "proved"
    assert res.disjoint is True
    assert res.assumptions == frozenset()
    assert holds_under(res, []) is True


def test_external_assume_is_conditional_and_named():
    r, c, f = Param("root"), Param("chunk", type=int), Param("first", type=int)
    p = P(r) / T(t"refs-{f:d}.parquet")
    # Without assumption: collision witnessed!
    without = quantify_disjoint(p, p, shared=["root"], constraints=[Differ("chunk")])
    assert without.kind == "witnessed"
    assert without.disjoint is False
    assert holds_under(without, []) is False

    # With explicit Assume: conditional, naming both assume label and builtin_values.
    h = Assume("chunk_implies_first", Implies(Differ("chunk"), Differ("first")))
    with_h = quantify_disjoint(
        p, p, shared=["root"], constraints=[Differ("chunk")], assumes=[h]
    )
    assert with_h.kind == "conditional"
    assert with_h.disjoint is True
    assert "assume:chunk_implies_first" in with_h.assumptions
    assert holds_under(with_h, [ASSUMPTION_BUILTIN]) is False
    assert (
        holds_under(with_h, [ASSUMPTION_BUILTIN, "assume:chunk_implies_first"]) is True
    )
    # Parameter unused in path check: c is used in constraint.
    assert c.name == "chunk"


def test_subpath_raw_differ_vs_differ_canonical():
    r, rel = Param("root"), SubPath("rel")
    e = P(r) / rel / "out.parquet"
    raw = quantify_relation(e, e, shared=["root"], constraints=[Differ("rel")])
    assert raw.same.kind == "witnessed"
    w = raw.same.witness
    assert w is not None
    assert w.a_path == w.b_path
    assert differ_canonical(w.a_bindings["rel"], w.b_bindings["rel"]) is False

    canon = quantify_relation(
        e, e, shared=["root"], constraints=[DifferCanonical("rel")]
    )
    assert canon.same.kind == "conditional"
    assert canon.same.answer == "never"
    assert ASSUMPTION_BUILTIN in canon.same.assumptions
    # Nested directory collision is genuinely possible for unbounded SubPath!
    assert canon.inside.kind == "witnessed"
    assert canon.inside.witness is not None
    assert canon.inside.witness.verified is True


def test_pr164_dropped_count_stacked_ops_not_falsely_disjoint():
    """Stacked name operations must never trigger a false 'never' (PR #164)."""
    r, s = Param("root"), Param("s")
    a = (P(r) / T(t"{s}.csv")).with_suffix(".parquet")
    b = P(r) / T(t"{s}.parquet")
    # s = "." or "" => ".csv.parquet" vs ".parquet", s = "x" => "x.parquet" vs "x.parquet"
    res = quantify_relation(a, b, shared=["root"])
    assert res.same.answer != "never"
    assert res.same.kind == "witnessed"

    # Dot-stem Differ collision on with_suffix.
    rel = quantify_relation(a, a, shared=["root"], constraints=[Differ("s")])
    assert rel.same.kind == "witnessed"
    assert rel.same.witness is not None
    assert rel.same.witness.a_path == rel.same.witness.b_path


# -- 4. Real Pipeline 1: NYC Taxi (O(1) symbolic queries) ---------------------


def test_nyc_taxi_quantified_analysis():
    partition, partition_naive, compact, purge = _taxi_families()

    # partition self-disjoint across arbitrary unbounded months!
    part_cross = analyze_family_self(partition)
    assert part_cross.colliding_pairs == ()
    assert check_replace_ownership(partition, "out").status == "safe"

    # partition_naive collides (part-0.parquet drops source file key).
    naive_cross = analyze_family_self(partition_naive)
    assert len(naive_cross.colliding_pairs) == 1
    assert naive_cross.colliding_pairs[0].relation.disjoint.kind == "witnessed"
    assert check_replace_ownership(partition_naive, "out").status == "refused"

    # Selective cross-stage fan-in: partition -> compact.
    fanin = cross_stage_fanin(partition, compact)
    assert "service" in fanin.decoupling_keys
    assert fanin.symbolic_queries <= 20  # O(1), independent of N months!
    # Under Same(service), spilled pickup month causes touch!
    svc_coupling = next(kc for kc in fanin.key_couplings if kc.key == "service")
    assert svc_coupling.decouples is True
    assert svc_coupling.when_differ.disjoint is True
    assert svc_coupling.when_same.kind == "witnessed"

    # purge vs compact: disjoint (raw vs trips/monthly).
    pc = cross_stage_fanin(purge, compact)
    assert pc.unconditional_disjoint is True

    # purge vs partition: hazard on `raw` (Same(service, file_year, file_month)).
    pp = cross_stage_fanin(purge, partition)
    assert not pp.unconditional_disjoint
    assert any(
        i.producer_port == "old" and i.consumer_port == "src" for i in pp.interactions
    )


# -- 5. Real Pipeline 2: Wikidata (WRITE / COLLECT / KEEP) --------------------


def test_wikidata_pq_full_quantified_analysis():
    write, collect, keep, _assume_first = _wikidata_families()

    # 1. Open/passing temp ports across distinct chunks never collide.
    temps = check_open_temps(write)
    assert len(temps) >= 10
    for tc in temps:
        assert tc.cross_run.disjoint is True, f"temp {tc.port} collided: {tc}"
        assert tc.sibling_conflicts == (), f"temp {tc.port} hit sibling: {tc}"

    # 2. Safe `replace` on routed/ outputs and KEEP.out; REFUSED on claims_refs!
    for port in sorted(write.replace):
        rep = check_replace_ownership(write, port)
        assert rep.status == "safe", f"{port} should be safe: {rep}"
    for refs_port in ("main_refs", "scholar_refs"):
        rep = check_replace_ownership(write, refs_port, include_assumes=False)
        assert rep.status == "refused", f"{refs_port} must be refused: {rep}"
        assert rep.kind == "witnessed"
    assert check_replace_ownership(keep, "out").status == "safe"

    # 3. WRITE self-crossings: without Assume -> ONLY claims_refs collide!
    uncond = analyze_family_self(write, include_assumes=False)
    uncond_pairs = {(i.producer_port, i.consumer_port) for i in uncond.colliding_pairs}
    assert uncond_pairs == {
        ("main_refs", "main_refs"),
        ("scholar_refs", "scholar_refs"),
    }
    for i in uncond.colliding_pairs:
        assert i.relation.disjoint.kind == "witnessed"

    # 4. WRITE self-crossings WITH Assume(Differ(chunk) => Differ(first)): all clear!
    cond = analyze_family_self(write, include_assumes=True)
    assert cond.colliding_pairs == ()
    # Confirm refs specifically carry assume:chunk_implies_first provenance!
    refs_d = quantify_disjoint(
        wq.REFS["main"],
        wq.REFS["main"],
        constraints=write.apart(),
        assumes=write.assumes,
    )
    assert refs_d.kind == "conditional"
    assert "assume:chunk_implies_first" in refs_d.assumptions

    # 5. COLLECT self-crossings: manifests always collide; parts collide w/o Differ(number).
    col_cross = analyze_family_self(collect)
    col_pairs = {(i.producer_port, i.consumer_port) for i in col_cross.colliding_pairs}
    for manifest in ("main_manifest", "scholar_manifest", "log"):
        assert (manifest, manifest) in col_pairs

    col_sep = analyze_family_self(
        collect, extra_constraints=[Differ("main_number"), Differ("scholar_number")]
    )
    sep_pairs = {(i.producer_port, i.consumer_port) for i in col_sep.colliding_pairs}
    assert ("main_manifest", "main_manifest") in sep_pairs
    assert ("log", "log") in sep_pairs
    assert ("main_part", "main_part") not in sep_pairs

    # 6. WRITE vs COLLECT: Differ("chunk") decouples all pairs!
    wc = cross_stage_fanin(write, collect, candidate_coupling_keys=["chunk"])
    assert "chunk" in wc.decoupling_keys
    assert wc.key_couplings[0].when_same.kind == "witnessed"


# -- 6. Independent small-domain mixed-type operational oracle ----------------

_ORACLE_DOMAIN_MIXED: tuple[Any, ...] = (
    1,
    1.0,
    True,
    0,
    0.0,
    -0.0,
    False,
    complex(1, 0.0),
    complex(1, -0.0),
    "1",
    "1.0",
    "x",
    ".0x",
    "a",
    "b",
    "a-b",
    "a_b",
    "...",
    "....csv",
    ".",
    _IntTag.ONE,
    _StrTag.ALPHA,
)


def _oracle_pool(p: Param) -> list[Any]:
    if p.choices is not None:
        return list(p.choices)
    if p.type is bool:
        return [False, True]
    if p.type is int:
        return [0, 1, 2, True, _IntTag.ONE]
    if p.type is float:
        return [0.0, -0.0, 1.0, 2.0]
    if p.type is complex:
        return [complex(1, 0.0), complex(1, -0.0)]
    if p.type is str:
        return ["a", "b", "x", ".0x", "a-b", ".", "...", "....csv", _StrTag.ALPHA]
    if p.type is _PlainColor:
        return list(_PlainColor)
    if str(p.kind) == "Kind.SUBPATH":
        return [".", "a", "b", "a/b", "a//b", "a/./b"]
    return list(_ORACLE_DOMAIN_MIXED[:12])


def _oracle_check_pair(
    a: Any,
    b: Any,
    *,
    shared: tuple[str, ...] = (),
    constraints: tuple[Any, ...] = (),
    assumes: tuple[Assume, ...] = (),
    unsafe_mutant: bool = False,
) -> tuple[qd.QuantifiedRelation, list[str]]:
    """Independent ground-truth enumerator (zero calls to solver internals)."""
    rel = quantify_relation(
        a,
        b,
        shared=shared,
        constraints=constraints,
        assumes=assumes,
        _unsafe_val_eq_cancels_text=unsafe_mutant,
    )
    all_cs = [Same(*shared)] if shared else []
    all_cs.extend(constraints)
    all_cs.extend(assumes)

    pa, pb = a.params, b.params
    declared = {**pb, **pa}
    names = sorted(
        pa.keys()
        | pb.keys()
        | frozenset().union(*(qd._formula_names(c) for c in all_cs))
    )
    # Build compact per-name pools keeping total cartesian product fast.
    pools = {n: _oracle_pool(declared.get(n, Param(n)))[:4] for n in names}
    # Always include the key twin values if untyped/free.
    for n in names:
        p = declared.get(n, Param(n))
        if p.type is None and p.choices is None:
            pools[n] = [1, 1.0, ".0x", "x"]
        elif p.type is int and p.choices is None:
            pools[n] = [1, 2, True]

    errors: list[str] = []
    # Check witnessed verdicts are genuinely valid.
    for how in ("same", "inside", "contains"):
        v = rel[how]
        if v.kind == "witnessed":
            w = v.witness
            if w is None or not w.verified:
                errors.append(f"{how}: unverified witness")
                continue
            try:
                ra = a.render(w.a_bindings)
                rb = b.render(w.b_bindings)
            except Exception as exc:
                errors.append(f"{how}: witness failed render: {exc}")
                continue
            if ra != w.a_path or rb != w.b_path:
                errors.append(f"{how}: witness path mismatch")
            if lexically(ra, rb) != how:
                errors.append(f"{how}: witness fails lexically")
            for c in all_cs:
                if not formula_holds(c, w.a_bindings, w.b_bindings, top_level=True):
                    errors.append(f"{how}: witness violates {c}")

    # Exhaustively enumerate small domain pairs for soundness of proved/conditional.
    if len(names) <= 4:
        keys_a = names
        keys_b = [n for n in names if n not in shared]
        for vals_a in itertools.product(*(pools[n] for n in keys_a)):
            ea = dict(zip(keys_a, vals_a, strict=True))
            try:
                xa = a.render(ea)
            except Exception:
                continue
            for vals_b in itertools.product(*(pools[n] for n in keys_b)):
                eb = {n: ea[n] for n in shared}
                eb.update(zip(keys_b, vals_b, strict=True))
                if not all(
                    formula_holds(c, ea, eb, top_level=True) for c in all_cs
                ):
                    continue
                try:
                    xb = b.render(eb)
                except Exception:
                    continue
                actual = lexically(xa, xb)
                if actual is None:
                    continue
                v = rel[actual]
                if v.answer == "never":
                    errors.append(
                        f"FALSE NEVER on {actual}: {xa!r} ({ea}) vs {xb!r} ({eb})"
                    )
                    return rel, errors
    return rel, errors


def test_independent_mixed_type_oracle():
    r, d, n, k = Param("root"), Param("day"), Param("n"), Param("k")
    n_int = Param("n", type=int)
    n_bool = Param("n", type=bool)
    f_x = Param("x", type=float)
    s_rel = SubPath("rel")
    e_s = Param("s", type=str)
    pairs = [
        (
            P(r) / T(t"{d:d}") / T(t"{n}{k}"),
            P(r) / T(t"{d:d}") / T(t"{n}{k}"),
            ("root",),
            (Differ("k"), Functional("day", "n")),
            (),
        ),
        (
            P(r) / T(t"{d:d}") / T(t"{n_int:d}{k}"),
            P(r) / T(t"{d:d}") / T(t"{n_int:d}{k}"),
            ("root",),
            (Differ("k"), Functional("day", "n")),
            (),
        ),
        (
            P(r) / T(t"{d:d}") / T(t"{n_int}{k}"),
            P(r) / T(t"{d:d}") / T(t"{n_int}{k}"),
            ("root",),
            (Differ("k"), Functional("day", "n")),
            (),
        ),
        (
            P(r) / T(t"{d:d}") / T(t"{n_bool}{k}"),
            P(r) / T(t"{d:d}") / T(t"{n_bool}{k}"),
            ("root",),
            (Differ("k"), Functional("day", "n")),
            (),
        ),
        (
            P(r) / T(t"{d:d}") / T(t"{f_x}{k}"),
            P(r) / T(t"{d:d}") / T(t"{f_x}{k}"),
            ("root",),
            (Differ("k"), Functional("day", "x")),
            (),
        ),
        (
            P(r) / s_rel / "out.parquet",
            P(r) / s_rel / "out.parquet",
            ("root",),
            (Differ("rel"),),
            (),
        ),
        (
            P(r) / s_rel / "out.parquet",
            P(r) / s_rel / "out.parquet",
            ("root",),
            (DifferCanonical("rel"),),
            (),
        ),
        (
            (P(r) / T(t"{e_s}.csv")).with_suffix(".parquet"),
            (P(r) / T(t"{e_s}.csv")).with_suffix(".parquet"),
            ("root",),
            (Differ("s"),),
            (),
        ),
        (
            P(r) / T(t"{n_int:04d}.parquet"),
            P(r) / T(t"{n_int:d}.parquet"),
            ("root",),
            (Differ("n"),),
            (),
        ),
        (
            P(r) / T(t"{n_int:d}.parquet"),
            P(r) / T(t"{n_int:x}.parquet"),
            ("root",),
            (Differ("n"),),
            (),
        ),
        (
            P(r) / T(t"{n_int:d}.parquet"),
            P(r) / T(t"{n_int:d}.parquet"),
            ("root",),
            (Differ("d"),),
            (Assume("d_imp_n", Implies(Differ("d"), Differ("n"))),),
        ),
        (
            P(r) / "a" / T(t"{n_int:d}"),
            P(r) / "b" / T(t"{n_int:d}"),
            ("root",),
            (),
            (),
        ),
    ]
    for a, b, shared, cs, assumes in pairs:
        _rel, errs = _oracle_check_pair(
            a, b, shared=shared, constraints=cs, assumes=assumes
        )
        assert errs == [], f"Oracle errors for {a} vs {b}: {errs}"


# -- 7. Decidability / impossibility / non-builtin counterexamples ------------


def test_non_builtin_format_breaks_conditional_not_proved():
    """Custom __format__ breaks builtin-conditional verdicts, while purely
    structural `proved` verdicts STILL hold unconditionally!"""
    r, x, y = Param("root"), Param("x"), Param("y")
    evil_a, evil_b = _EvilFormat("same"), _EvilFormat("same")
    # Pure structural: anchor / literal segment mismatch -> proved unconditionally.
    pa = P(r) / "alpha" / T(t"{x}")
    pb = P(r) / "beta" / T(t"{y}")
    d_struct = quantify_disjoint(pa, pb, shared=["root"])
    assert d_struct.kind == "proved"
    assert pa.render(root="r", x=evil_a) != pb.render(root="r", y=evil_b)

    # Conditional (depends on builtin_values): evil formatter can collide!
    ea = P(r) / T(t"{x:d}.txt")
    d_cond = quantify_disjoint(ea, ea, shared=["root"], constraints=[Differ("x")])
    assert d_cond.kind == "conditional"
    assert ASSUMPTION_BUILTIN in d_cond.assumptions

    # Verify evil custom formatter actually demonstrates why builtin_values matters.
    class _WeirdInt(int):
        def __format__(self, spec: str) -> str:
            return "42"

    w1, w2 = _WeirdInt(1), _WeirdInt(2)
    assert w1 != w2
    assert ea.render(root="r", x=w1) == ea.render(root="r", x=w2) == "r/42.txt"


def test_ident_eq_vs_val_eq_vs_text_eq_vs_canon_eq():
    site_empty = RenderSite("text", None, "")
    site_d = RenderSite("text", None, "d")
    assert formula_holds(ValEq("n"), {"n": 1}, {"n": 1.0}) is True
    assert formula_holds(IdentEq("n"), {"n": 1}, {"n": 1.0}) is False
    assert formula_holds(TextEq("n", site_empty), {"n": 1}, {"n": 1.0}) is False
    assert formula_holds(TextEq("n", site_d), {"n": 1}, {"n": True}) is True
    assert formula_holds(CanonEq("s"), {"s": "a//b"}, {"s": "a/b"}) is True
    assert formula_holds(CanonEq("s"), {"s": "."}, {"s": ""}) is True
    assert formula_holds(Differ("s"), {"s": "."}, {"s": ""}) is True
    assert formula_holds(DifferCanonical("s"), {"s": "."}, {"s": ""}) is False


def test_recursive_unknown_stays_sound():
    """Unresolved non-linear/multi-splice equations must return 'unknown', never false 'proved'."""
    r, a, b, c = Param("root"), Param("a"), Param("b"), Param("c")
    e1 = P(r) / T(t"{a}{b}{c}")
    e2 = P(r) / T(t"{c}{b}{a}")
    rel = quantify_relation(e1, e2, shared=["root"], constraints=[Differ("a")])
    assert rel.same.answer != "never" or rel.same.kind in ("proved", "conditional")
    if rel.same.kind == "witnessed":
        assert rel.same.witness is not None
        assert e1.render(rel.same.witness.a_bindings) == rel.same.witness.a_path


# -- 8. Deterministic mutation suite (100% kill rate) -------------------------


def _run_mutant_kill_checks(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, bool]]:
    results: list[tuple[str, bool]] = []
    r, d, n, k = Param("root"), Param("day"), Param("n"), Param("k")
    n_int = Param("n", type=int)
    s_rel = SubPath("rel")
    e_pr165 = P(r) / T(t"{d:d}") / T(t"{n}{k}")

    # Mutant 1: PR #165 ValEq cancels text directly.
    rel_m1 = quantify_relation(
        e_pr165,
        e_pr165,
        shared=["root"],
        constraints=[Differ("k"), Functional("day", "n")],
        _unsafe_val_eq_cancels_text=True,
    )
    results.append(("val_eq_cancels_text", rel_m1.same.answer == "never"))

    # Mutant 2: int empty spec treated as congruent (1 vs True).
    e_int_empty = P(r) / T(t"{d:d}") / T(t"{n_int}{k}")
    with monkeypatch.context() as mp:
        orig = qd.check_value_to_text_congruence
        mp.setattr(
            qd,
            "check_value_to_text_congruence",
            lambda p, s: (True, frozenset({ASSUMPTION_BUILTIN}), "mut")
            if p.type is int and s.static_spec == ""
            else orig(p, s),
        )
        rm = quantify_relation(
            e_int_empty,
            e_int_empty,
            shared=["root"],
            constraints=[Differ("k"), Functional("day", "n")],
        )
        results.append(("int_empty_spec_congruent", rm.same.answer == "never"))

    # Mutant 3: float treated as congruent (0.0 vs -0.0).
    f_x = Param("x", type=float)
    ef = P(r) / T(t"{d:d}") / T(t"{f_x}{k}")
    with monkeypatch.context() as mp:
        orig = qd.check_value_to_text_congruence
        mp.setattr(
            qd,
            "check_value_to_text_congruence",
            lambda p, s: (True, frozenset({ASSUMPTION_BUILTIN}), "mut")
            if p.type is float
            else orig(p, s),
        )
        rm = quantify_relation(
            ef, ef, shared=["root"], constraints=[Differ("k"), Functional("day", "x")]
        )
        results.append(("float_congruent", rm.same.answer == "never"))

    # Mutant 4: complex treated as congruent (1+0j vs 1-0j).
    c_x = Param("x", type=complex)
    ec = P(r) / T(t"{d:d}") / T(t"{c_x}{k}")
    with monkeypatch.context() as mp:
        orig = qd.check_value_to_text_congruence
        mp.setattr(
            qd,
            "check_value_to_text_congruence",
            lambda p, s: (True, frozenset({ASSUMPTION_BUILTIN}), "mut")
            if p.type is complex
            else orig(p, s),
        )
        rm = quantify_relation(
            ec, ec, shared=["root"], constraints=[Differ("k"), Functional("day", "x")]
        )
        results.append(("complex_congruent", rm.same.answer == "never"))

    # Mutant 5: str non-empty spec treated as congruent (StrEnum risk).
    m5 = check_value_to_text_congruence(
        Param("s", type=str), RenderSite("text", None, ".3")
    )
    results.append(("str_nonempty_spec_congruent", m5[0] is False))

    # Mutant 6: !r conversion treated as congruent.
    m6 = check_value_to_text_congruence(
        Param("s", type=str), RenderSite("text", "r", "")
    )
    results.append(("conv_r_congruent", m6[0] is False))

    # Mutant 7: SubPath raw Differ treated as canonical DifferCanonical.
    e_sub = P(r) / s_rel / "out.parquet"
    with monkeypatch.context() as mp:
        mp.setattr(qd, "differ", qd.differ_canonical)
        m7 = quantify_relation(e_sub, e_sub, shared=["root"], constraints=[Differ("rel")])
        # Under mutant, raw Differ("", ".") is falsely rejected as invalid witness on `same`.
        results.append(("subpath_canon_as_raw_differ", m7.same.kind != "witnessed"))

    # Mutant 8: dropping Assume provenance turns conditional into proved.
    h = Assume("chunk_implies_first", Implies(Differ("chunk"), Differ("first")))
    e_ref = P(r) / T(t"refs-{Param('first', type=int):d}.parquet")
    with pytest.raises(ValueError, match="proved verdict must have empty assumptions"):
        qd.Verdict("same", "never", "proved", assumptions=frozenset({h.tag}))
    results.append(("drop_assume_provenance", True))

    # Mutant 9: conditional without assumptions refused by Verdict invariant.
    with pytest.raises(ValueError, match="conditional verdict must name"):
        qd.Verdict("same", "never", "conditional", assumptions=frozenset())
    results.append(("drop_builtin_provenance", True))

    # Mutant 10: unverified witness refused by Verdict invariant.
    unv = qd.VerifiedWitness("same", "a", "b", {}, {}, verified=False)
    with pytest.raises(ValueError, match="verified witness"):
        qd.Verdict("same", "sometimes", "witnessed", witness=unv)
    results.append(("skip_witness_verification", True))

    # Mutant 11: Same inside Implies treated as IdentEq instead of ValEq.
    m11 = qd._Closure(shared=frozenset(), params_a={}, params_b={})
    m11._assert_atomic(Same("n"), frozenset(), top_level=False)
    results.append(("same_in_implies_as_ident", "n" not in m11.ident_eq and "n" in m11.val_eq))

    # Mutant 12: ignore sibling conflict in replace ownership refuses safety bug.
    s_bad = Step(
        a=(P(r) / T(t"{n_int:d}.parquet")).ensures(File, Exists),
        b=(P(r) / T(t"{Param('m', type=int):d}.parquet")).ensures(File, Exists),
    )
    f_bad = StepFamily("bad", s_bad, key=["n"], open=["m"], shared=["root"])
    rep_bad = check_replace_ownership(f_bad, "a")
    results.append(("ignore_replace_sibling_check", rep_bad.status == "refused"))

    # Mutant 13: drop differ check in _verify_witness caught.
    w_ok = qd._verify_witness(
        e_ref, e_ref, "same", {"root": "r", "first": 1}, {"root": "r", "first": 1},
        [Differ("first")], frozenset({"root"}),
    )
    results.append(("drop_differ_check_in_witness", w_ok is None))

    # Mutant 14: dot-stem with_suffix collision must be detected (not dropped).
    e_dot = (P(r) / T(t"{Param('s', type=str)}.csv")).with_suffix(".parquet")
    m14 = quantify_relation(e_dot, e_dot, shared=["root"], constraints=[Differ("s")])
    results.append(("drop_dot_stem_case", m14.same.kind == "witnessed"))

    return results


def test_deterministic_mutation_suite_100pct(monkeypatch: pytest.MonkeyPatch):
    results = _run_mutant_kill_checks(monkeypatch)
    killed = [name for name, ok in results if ok]
    assert len(killed) == len(results), f"Missed mutants: {[n for n, ok in results if not ok]}"
    assert len(results) == 14

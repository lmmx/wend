"""Verification suite for ``wend._experimental.effect_algebra``.

Covers:
1. Algebraic laws (associativity of Seq/Par/Alt, commutativity of Par/Alt,
   idempotence of Alt, distributivity bounds, Retry fixed point).
2. Adversarial counterexamples (partial-publish rerun, leftover .tmp blocking
   rerun, Alt union-of-must, Replace deleting another step's file, Replace
   refused on non-injective key, reverse cross-key fuse hazard, abort-only
   cross-key fuse interference, widening substitution, unassigned parent race,
   Seq abort after step 1, Par mate clobbering, Seq(Init, Retry)).
3. Corpus & real-pipeline fixtures (all 8 ``bench/effects_corpus.py`` pipelines
   and ``bench/wikidata_pq_steps.py`` WRITE/COLLECT/KEEP).
4. Completely independent small-world operational trace verifier (interleavings
   of Par, both branches of Alt, every mid-step crash cut, Retry reruns, and
   2-key barriered vs fused Each).
5. Deterministic mutation suite killing 14 targeted mutants (seed 0).
"""

from __future__ import annotations

import itertools
import pathlib
import random
import sys
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import pytest

from wend import (
    Absent,
    Creatable,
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
    relate,
)
from wend._experimental import effect_algebra as ea
from wend._experimental.effect_algebra import (
    Alt,
    Atomic,
    Bound,
    Each,
    Par,
    Replace,
    Retry,
    Seq,
    Temp,
    UnsafeReplaceError,
    WideningError,
    fuse,
    rerun_analysis,
    summarize,
)
from wend._params import Kind


# -- helpers -------------------------------------------------------------------


def _reads(e: Any) -> Any:
    return e.requires(File, Exists, Readable)


def _makes(e: Any) -> Any:
    return e.requires(Absent, Creatable).ensures(File, Exists)


def _writes(e: Any) -> Any:
    return e.requires(Writable).ensures(File, Exists)


def _deletes(e: Any) -> Any:
    return e.requires(Exists).ensures(Absent)


def _summary_signature(s: ea.Summary) -> tuple[Any, ...]:
    return (
        s.norm.must_keys,
        s.norm.mutation_keys,
        frozenset((m.step, m.name, m.expr.pattern) for m in s.norm.parent_creations),
        s.abort.must_keys,
        s.abort.mutation_keys,
        frozenset((m.step, m.name, m.expr.pattern) for m in s.abort.parent_creations),
    )


# -- 1. Algebraic laws ---------------------------------------------------------


def _law_atoms() -> tuple[Atomic, Atomic, Atomic]:
    r = P("/r")
    a = Atomic.from_step(
        "a",
        Step(x=_makes(r / "x"), y=_writes(r / "y")),
        temps=(Temp("ta", r / "a.tmp"),),
        existing=(r,),
    )
    b = Atomic.from_step(
        "b",
        Step(y=_reads(r / "y"), z=_makes(r / "z")),
        existing=(r,),
    )
    c = Atomic.from_step(
        "c",
        Step(x=_deletes(r / "x"), w=_writes(r / "w")),
        temps=(Temp("tc", r / "c.tmp"),),
        existing=(r,),
    )
    return a, b, c


def test_seq_associativity() -> None:
    a, b, c = _law_atoms()
    lhs = summarize(Seq(Seq(a, b), c))
    rhs = summarize(Seq(a, Seq(b, c)))
    assert _summary_signature(lhs) == _summary_signature(rhs)


def test_par_commutativity_and_associativity() -> None:
    a, b, c = _law_atoms()
    assert _summary_signature(summarize(Par(a, b))) == _summary_signature(
        summarize(Par(b, a))
    )
    assert _summary_signature(summarize(Par(Par(a, b), c))) == _summary_signature(
        summarize(Par(a, Par(b, c)))
    )


def test_alt_commutativity_associativity_idempotence() -> None:
    a, b, c = _law_atoms()
    assert _summary_signature(summarize(Alt(a, b))) == _summary_signature(
        summarize(Alt(b, a))
    )
    assert _summary_signature(summarize(Alt(Alt(a, b), c))) == _summary_signature(
        summarize(Alt(a, Alt(b, c)))
    )
    sa = summarize(a)
    saa = summarize(Alt(a, a))
    assert saa.norm.mutation_keys == sa.norm.mutation_keys
    assert saa.abort.mutation_keys == sa.abort.mutation_keys
    assert sa.norm.must_keys <= saa.norm.must_keys
    assert sa.abort.must_keys <= saa.abort.must_keys
    eng = ea._Engine(existing=(P("/r"),))
    for f in saa.norm.must_facts:
        assert any(eng.fact_holds(g, f.expr, f.atom) for g in sa.norm.must_facts)
    for f in saa.abort.must_facts:
        assert any(eng.fact_holds(g, f.expr, f.atom) for g in sa.abort.must_facts)


def test_alt_distributivity_bounds() -> None:
    a, b, c = _law_atoms()
    # Left distributivity: Seq(A, Alt(B, C)) vs Alt(Seq(A, B), Seq(A, C))
    lhs_l = summarize(Seq(a, Alt(b, c)))
    rhs_l = summarize(Alt(Seq(a, b), Seq(a, c)))
    assert lhs_l.norm.mutation_keys == rhs_l.norm.mutation_keys
    assert lhs_l.abort.mutation_keys == rhs_l.abort.mutation_keys
    # LHS must_facts is a sound subset (or equal) of RHS must_facts.
    assert lhs_l.norm.must_keys <= rhs_l.norm.must_keys
    assert lhs_l.abort.must_keys <= rhs_l.abort.must_keys

    # Right distributivity: Seq(Alt(A, B), C) vs Alt(Seq(A, C), Seq(B, C))
    lhs_r = summarize(Seq(Alt(a, b), c))
    rhs_r = summarize(Alt(Seq(a, c), Seq(b, c)))
    assert lhs_r.norm.mutation_keys == rhs_r.norm.mutation_keys
    assert lhs_r.abort.mutation_keys == rhs_r.abort.mutation_keys
    assert lhs_r.norm.must_keys <= rhs_r.norm.must_keys
    assert lhs_r.abort.must_keys <= rhs_r.abort.must_keys


def test_retry_mutation_idempotence() -> None:
    a, _, _ = _law_atoms()
    r1 = summarize(Retry(a))
    r2 = summarize(Retry(Retry(a)))
    assert r1.norm.mutation_keys == r2.norm.mutation_keys
    assert r1.abort.mutation_keys == r2.abort.mutation_keys
    assert r1.abort.must_keys == r2.abort.must_keys


# -- 2. Adversarial counterexamples --------------------------------------------


def test_partial_publish_rerun_failure_vs_atomic_commit() -> None:
    r = P("/r")
    step = Step(o1=_makes(r / "o1"), o2=_makes(r / "o2"))
    non_atomic = Atomic.from_step("pub", step, atomic_commit=False, existing=(r,))
    rep_bad = rerun_analysis(non_atomic)
    assert rep_bad.status == "unsafe"
    assert not rep_bad.is_safe
    offending = {(f.port.name, f.atom) for f in rep_bad.findings}
    assert ("o1", "absent") in offending
    assert ("o2", "absent") in offending

    atomic = Atomic.from_step("pub", step, atomic_commit=True, existing=(r,))
    rep_ok = rerun_analysis(atomic)
    assert rep_ok.status == "safe"
    assert rep_ok.is_safe
    assert ea.ATOMIC_COMMIT_ASSUMPTION in rep_ok.assumptions


def test_leftover_tmp_blocks_rerun_even_with_atomic_commit() -> None:
    r = P("/r")
    step = Step(out=_writes(r / "out"))
    tmp = Temp("stage", (r / "out.tmp").requires(Absent))
    term = Atomic.from_step("write", step, temps=(tmp,), atomic_commit=True, existing=(r,))
    rep = rerun_analysis(term)
    assert rep.status == "unsafe"
    assert any(f.port.name == "stage" and f.atom == "absent" for f in rep.findings)

    # Normal exit guarantees out.tmp is absent; abort does NOT!
    s = summarize(term)
    assert ("absent", (r / "out.tmp").pattern) in s.norm.must_keys
    assert ("absent", (r / "out.tmp").pattern) not in s.abort.must_keys


def test_alt_intersection_never_union_of_must_facts() -> None:
    r = P("/r")
    target = r / "opt.parquet"
    made = Atomic.from_step("made", Step(o=target.ensures(Exists)), existing=(r,))
    gone = Atomic.from_step("gone", Step(o=target.ensures(Absent)), existing=(r,))
    choice = Alt(made, gone)
    # Prior step establishes exists(target); Alt(made, gone) must invalidate it
    # and establish neither exists nor absent!
    check_exists = Atomic.from_step("need_e", Step(i=target.requires(Exists)), existing=(r,))
    check_absent = Atomic.from_step("need_a", Step(i=target.requires(Absent)), existing=(r,))

    s_choice = summarize(choice)
    assert ("exists", target.pattern) not in s_choice.norm.must_keys
    assert ("absent", target.pattern) not in s_choice.norm.must_keys

    s_after_e = summarize(Seq(Seq(made, choice), check_exists))
    obs_e = [o for o in s_after_e.req if o.port.step == "need_e"]
    assert obs_e and obs_e[0].status == "at risk"

    s_after_a = summarize(Seq(Seq(made, choice), check_absent))
    obs_a = [o for o in s_after_a.req if o.port.step == "need_a"]
    assert obs_a and obs_a[0].status == "at risk"


def test_alt_preserves_implied_parent_exists_and_dir() -> None:
    r = P("/r")
    d = r / "d"
    b1 = Atomic.from_step("b1", Step(a=_reads(d / "a.csv")), existing=(r,))
    b2 = Atomic.from_step("b2", Step(d=d.requires(Listable)), existing=(r,))
    s = summarize(Alt(b1, b2))
    assert ("exists", d.pattern) in s.norm.must_keys
    assert ("dir", d.pattern) in s.norm.must_keys


def test_replace_deletes_other_steps_file_and_records_delete() -> None:
    root, k, name = Param("root"), Param("k", type=str), Param("name", type=str)
    out = P(root) / T(t"{k}") / T(t"{name}.parquet")
    rep = Replace("out", out.ensures(File, Exists), key=("k",), shared=("root",), open=("name",))
    writer = Atomic.from_step(
        "keep",
        Step(out=out.ensures(File, Exists)),
        replaces=(rep,),
        key=("k",),
        shared=("root",),
        open=("name",),
        existing=(P(root),),
    )
    reader = Atomic.from_step(
        "read",
        Step(src=_reads(P(root) / T(t"{k}") / "old.parquet")),
        existing=(P(root),),
    )
    s_writer = summarize(writer)
    assert any("delete" in m.verbs and m.kind == "replace" for m in s_writer.norm.may_mutations)

    s_seq = summarize(Seq(Seq(reader, writer), reader))
    second_read = [o for o in s_seq.req if o.port.step == "read"][-1]
    assert second_read.status != "discharged"

    s_par = summarize(Par(writer, reader))
    assert any(c.kind == "hazard" and c.via == "replace" for c in s_par.clashes)


def test_replace_refused_on_non_injective_key() -> None:
    root, a, b = Param("root"), Param("a", type=str), Param("b", type=str)
    ambiguous = P(root) / T(t"{a}-{b}.csv")
    with pytest.raises(UnsafeReplaceError, match="may name a file of another key"):
        Replace("out", ambiguous.ensures(File, Exists), key=("a",), shared=("root",))
    with pytest.raises(UnsafeReplaceError, match="empty key"):
        Replace("out", ambiguous.ensures(File, Exists), key=(), shared=("root",))


def test_replace_refused_when_colliding_with_sibling_port() -> None:
    root, k, name = Param("root"), Param("k", type=str), Param("name", type=str)
    out = P(root) / T(t"{k}") / T(t"{name}.csv")
    log = P(root) / T(t"{k}") / "meta.csv"
    rep = Replace("out", out.ensures(File, Exists), key=("k",), shared=("root",), open=("name",))
    with pytest.raises(UnsafeReplaceError, match="meta"):
        Atomic.from_step(
            "bad",
            Step(out=out.ensures(File, Exists), meta=_writes(log)),
            replaces=(rep,),
            key=("k",),
            shared=("root",),
            open=("name",),
        )


def test_fuse_rejects_reverse_cross_key_hazard_and_allows_disjoint() -> None:
    root, k = Param("root"), Param("k", type=str)
    r = P(root)
    # Safe fusible pair: A(k) writes out/{k}.csv, B(k) reads out/{k}.csv and writes done/{k}.ok
    base = (r, r / "out", r / "done")
    a_ok = Atomic.from_step("A", Step(o=_writes(r / "out" / T(t"{k}.csv"))), existing=base)
    b_ok = Atomic.from_step(
        "B",
        Step(i=_reads(r / "out" / T(t"{k}.csv")), o=_writes(r / "done" / T(t"{k}.ok"))),
        existing=base,
    )
    ok_dec = fuse(
        Seq(Each("k", a_ok, shared=("root",)), Each("k", b_ok, shared=("root",))),
        existing=base,
    )
    assert ok_dec.fusible
    assert ok_dec.fused is not None

    # Reverse hazard: A(k) reads shared state.json, B(k) reads out/{k} and WRITES state.json!
    # In barriered execution every A(k) sees the initial state.json before any B(k) writes it.
    # In fused execution B(k1) can write state.json BEFORE A(k2) reads it!
    state = r / "state.json"
    a_rev = Atomic.from_step(
        "A",
        Step(s=_reads(state), o=_writes(r / "out" / T(t"{k}.csv"))),
        existing=base,
    )
    b_rev = Atomic.from_step(
        "B",
        Step(i=_reads(r / "out" / T(t"{k}.csv")), s=_writes(state)),
        existing=base,
    )
    bad_dec = fuse(
        Seq(Each("k", a_rev, shared=("root",)), Each("k", b_rev, shared=("root",))),
        existing=base,
    )
    assert not bad_dec.fusible
    assert any("reverse" in reason for reason in bad_dec.reasons)


def test_fuse_rejects_abort_only_cross_key_interference() -> None:
    root, k = Param("root"), Param("k", type=str)
    r = P(root)
    a = Atomic.from_step(
        "A",
        Step(o=_writes(r / "out" / T(t"{k}.csv"))),
        abort_temps=(Temp("crash", r / "staging" / "crash.log"),),
        existing=(r,),
    )
    b = Atomic.from_step(
        "B",
        Step(i=(r / "staging").requires(Listable), o=_writes(r / "done" / T(t"{k}.ok"))),
        existing=(r,),
    )
    dec = fuse(Seq(Each("k", a, shared=("root",)), Each("k", b, shared=("root",))))
    assert not dec.fusible
    assert any("abort" in reason for reason in dec.reasons)


def test_bound_rejects_widening_substitutions() -> None:
    r = P("/r")
    rel = SubPath("rel")
    seg = Segment("seg")
    n = Param("n", type=int)
    split = Param("split", choices={"train", "valid"})
    k = Param("k", type=str)
    s_param = Param("s", type=str)

    t_sub = Atomic.from_step("t", Step(o=_writes(r / "m" / rel)), existing=(r,))
    t_seg = Atomic.from_step("t", Step(o=_writes(r / "m" / seg)), existing=(r,))
    t_int = Atomic.from_step("t", Step(o=_writes(r / T(t"{n}.csv"))), existing=(r,))
    t_choice = Atomic.from_step("t", Step(o=_writes(r / T(t"{split}.csv"))), existing=(r,))
    t_key = Atomic.from_step(
        "t", Step(o=_writes(r / T(t"{s_param}") / T(t"{k}.csv"))), key=("k",), shared=("s",)
    )

    # Path("..") and ".." for SubPath / Segment
    with pytest.raises(WideningError):
        Bound(t_sub, {"rel": Path("..")})
    with pytest.raises(WideningError):
        Bound(t_sub, {"rel": "a/../b"})
    with pytest.raises(WideningError):
        Bound(t_sub, {"rel": P("a") / ".." / "b"})
    with pytest.raises(WideningError):
        Bound(t_sub, {"rel": Param("wide", kind=Kind.PATH)})
    with pytest.raises(WideningError):
        Bound(t_seg, {"seg": ".."})
    with pytest.raises(WideningError):
        Bound(t_seg, {"seg": Param("wide", kind=Kind.SUBPATH)})

    # Type widening & bool-as-int widening
    with pytest.raises(WideningError):
        Bound(t_int, {"n": Param("wide", type=int | str)})
    with pytest.raises(WideningError):
        Bound(t_int, {"n": Param("b", type=bool)})
    with pytest.raises(WideningError):
        Bound(t_int, {"n": True})

    # Choice widening
    with pytest.raises(WideningError):
        Bound(t_choice, {"split": Param("wide", choices={"train", "valid", "test"})})
    with pytest.raises(WideningError):
        Bound(t_choice, {"split": Param("unbounded", type=str)})

    # Collapsing key into shared
    with pytest.raises(WideningError):
        Bound(t_key, {"k": s_param})

    # Adversarial proof that allowing ".." breaks relate == "never"!
    safe_a = P("/r") / "secret"
    safe_b = P("/r") / "m" / rel
    assert relate(safe_a, safe_b).same == "never"
    # If rel were widened to Path("../secret"), posixpath resolves to /r/secret!
    assert str(Path("/r/m") / Path("../secret")) != "/r/secret"
    import posixpath

    assert posixpath.normpath(str(Path("/r/m") / Path("../secret"))) == "/r/secret"

    # Valid narrowings succeed!
    ok_sub = Bound(t_sub, {"rel": "sub/file.txt"})
    ok_int = Bound(t_int, {"n": 42})
    ok_choice = Bound(t_choice, {"split": Param("s2", choices={"train"})})
    assert summarize(ok_sub).norm.may_mutations
    assert summarize(ok_int).norm.may_mutations
    assert summarize(ok_choice).norm.may_mutations


def test_unassigned_port_missing_parent_race() -> None:
    r = P("/r")
    d = r / "sub"
    u = Atomic.from_step("mystery", Step(p=d / "x.bin"), existing=(r,))
    c = Atomic.from_step("creator", Step(o=_makes(d / "y.bin")), existing=(r,))
    s = summarize(Par(u, c))
    assert any(cl.kind == "parent_conflict" for cl in s.clashes)
    # Also invalidates prior absent(d) fact!
    pre = Atomic.from_step("pre", Step(d=d.ensures(Absent)), existing=(r,))
    check = Atomic.from_step("chk", Step(d=d.requires(Absent)), existing=(r,))
    s2 = summarize(Seq(Seq(pre, u), check))
    obs = [o for o in s2.req if o.port.step == "chk"]
    assert obs and obs[0].status == "at risk"


def test_seq_abort_after_step1_breaks_rerun_and_par_mate_risk() -> None:
    r = P("/r")
    # Each atomic step alone is atomic_commit=True (safe alone),
    # yet Seq(s1, s2) is unsafe because s1.norm creates f1 before s2 aborts!
    s1 = Atomic.from_step("s1", Step(o=_makes(r / "f1")), atomic_commit=True, existing=(r,))
    s2 = Atomic.from_step(
        "s2", Step(i=_reads(r / "f1"), o=_writes(r / "f2")), atomic_commit=True, existing=(r,)
    )
    assert rerun_analysis(s1).is_safe
    assert rerun_analysis(s2).is_safe
    rep = rerun_analysis(Seq(s1, s2))
    assert rep.status == "unsafe"
    assert any(f.port.step == "s1" and f.atom == "absent" for f in rep.findings)

    # Seq(Init, Par(A, B)) where B deletes x must NOT discharge A's Exists(x).
    init = Atomic.from_step("init", Step(x=(r / "x").ensures(Exists)), existing=(r,))
    reader = Atomic.from_step("a", Step(x=(r / "x").requires(Exists)), existing=(r,))
    deleter = Atomic.from_step("b", Step(x=_deletes(r / "x")), existing=(r,))
    sp = summarize(Seq(init, Par(reader, deleter)))
    obs_a = [o for o in sp.req if o.port.step == "a"]
    assert obs_a and obs_a[0].status == "at risk"

    # Seq(Init, Retry(P)) where P is non-idempotent must NOT discharge P's Absent(o).
    p_bad = Atomic.from_step("p", Step(o=_makes(r / "o")), atomic_commit=False, existing=(r,))
    init_abs = Atomic.from_step("init", Step(o=(r / "o").ensures(Absent)), existing=(r,))
    sr = summarize(Seq(init_abs, Retry(p_bad)))
    obs_p = [o for o in sr.req if o.port.step == "p" and o.atom == "absent"]
    assert obs_p and obs_p[0].status == "at risk"


# -- 3. effects_corpus & wikidata_pq fixtures ----------------------------------


def _load_bench_modules() -> tuple[Any, Any]:
    bench_dir = str(pathlib.Path(__file__).parent.parent / "bench")
    examples_dir = str(pathlib.Path(__file__).parent.parent / "examples")
    if bench_dir not in sys.path:
        sys.path.insert(0, bench_dir)
    if examples_dir not in sys.path:
        sys.path.insert(0, examples_dir)
    import effects_corpus
    import wikidata_pq_steps

    return effects_corpus, wikidata_pq_steps


def test_effects_corpus_pipelines_summarize_and_rerun() -> None:
    ec, _ = _load_bench_modules()
    for name, steps in ec.PIPES.items():
        existing = [ec.R] if name not in ("build", "checkpoints") else []
        term: ea.Term | None = None
        for sname, step in steps.items():
            at = Atomic.from_step(sname, step, existing=existing)
            term = at if term is None else Seq(term, at)
        assert term is not None
        s = summarize(term, existing=existing)
        rep = rerun_analysis(term, existing=existing)
        assert len(s.step_names) == len(steps)
        assert rep.status in ("safe", "at_risk", "unsafe")


def test_wikidata_pq_steps_with_temps_alt_and_replace() -> None:
    _, wpq = _load_bench_modules()
    existing = [P(wpq.root)]

    # Model WRITE with closed temporaries as explicit Temp descriptors and
    # optional main/scholar parts via Alt!
    write_temps = (
        Temp("main_part_tmp", wpq.SETS["main"] / "routed" / T(t"chunk_{wpq.chunk}.tmp")),
        Temp("scholar_part_tmp", wpq.SETS["scholar"] / "routed" / T(t"chunk_{wpq.chunk}.tmp")),
    )
    t_write = Atomic.from_runs("write", wpq.WRITE, temps=write_temps, existing=existing)
    t_collect = Atomic.from_runs("collect", wpq.COLLECT, existing=existing)
    t_keep = Atomic.from_runs("keep", wpq.KEEP, existing=existing)

    # WRITE has Replace outputs recording delete verbs.
    sw = summarize(t_write, existing=existing)
    assert any(m.kind == "replace" and "delete" in m.verbs for m in sw.norm.may_mutations)
    # Normal exit of WRITE guarantees its explicit temps are absent; abort does NOT!
    tmp_pat = (wpq.SETS["main"] / "routed" / T(t"chunk_{wpq.chunk}.tmp")).pattern
    assert ("absent", tmp_pat) in sw.norm.must_keys
    assert ("absent", tmp_pat) not in sw.abort.must_keys

    # KEEP is rerun-safe (Writable/Ensures with Replace, no Absent preconditions).
    assert rerun_analysis(t_keep, existing=existing).is_safe
    # WRITE self-crossing under Differ("chunk") flags claims_refs collision!
    each_write = summarize(Each("chunk", t_write, shared=("root", "release")), existing=existing)
    assert any("claims_refs" in str(c.first) or "claims_refs" in str(c.second) for c in each_write.clashes)
    # KEEP self-crossing under Differ("key") is completely disjoint!
    each_keep = summarize(Each("key", t_keep, shared=("root",)), existing=existing)
    assert not any(c.via != "parent" for c in each_keep.clashes)
    # Optional main/scholar parts via Alt discharge neither exists nor absent.
    main_part = wpq.SETS["main"] / "routed" / T(t"chunk_{wpq.chunk}.parquet")
    alt_main = Alt(
        Atomic.from_step("main_present", Step(p=main_part.ensures(File, Exists)), existing=existing),
        Atomic.from_step("main_empty", Step(p=main_part.ensures(Absent)), existing=existing),
    )
    sa = summarize(alt_main, existing=existing)
    assert ("exists", main_part.pattern) not in sa.norm.must_keys
    assert ("absent", main_part.pattern) not in sa.norm.must_keys
    assert t_collect.name == "collect"


# -- 4. Independent small-world operational trace verifier ---------------------

FSKind = Literal["file", "dir"]
FSState = frozenset[tuple[str, FSKind]]


def _fs_get(st: FSState, path: str) -> FSKind | None:
    for p, k in st:
        if p == path:
            return k
    return None


def _fs_put(st: FSState, path: str, kind: FSKind, *, make_parents: bool = False) -> FSState:
    d = dict(st)
    if make_parents:
        cur = Path(path).parent
        while str(cur) != "/" and str(cur) != ".":
            d[str(cur)] = "dir"
            cur = cur.parent
    d[path] = kind
    return frozenset(d.items())


def _fs_del(st: FSState, path: str) -> FSState:
    prefix = path.rstrip("/") + "/"
    return frozenset((p, k) for p, k in st if p != path and not p.startswith(prefix))


def _fs_has_atom(st: FSState, path: str, atom: str) -> bool:
    k = _fs_get(st, path)
    if atom == "exists":
        return k is not None
    if atom == "absent":
        return k is None
    if atom == "file":
        return k in (None, "file")
    if atom == "dir":
        return k in (None, "dir")
    if atom == "read":
        return k is not None
    if atom == "list":
        return k == "dir"
    if atom in ("create", "write"):
        return True
    return True


def _fs_parents_missing(st: FSState, path: str, root: str) -> list[str]:
    out: list[str] = []
    cur = Path(path).parent
    while str(cur) != root and str(cur) != "/" and str(cur) != ".":
        if _fs_get(st, str(cur)) is None:
            out.append(str(cur))
        cur = cur.parent
    return out


def _fs_check_entry(st: FSState, t: Atomic, root: str) -> bool:
    """Return True iff every entry precondition of ``t`` holds in ``st``."""
    for e in t.step.paths.values():
        p = str(e.render())
        for atom in e.declares.requires:
            if not _fs_has_atom(st, p, atom):
                return False
    for tmp in t.temps:
        p = str(tmp.expr.render())
        for atom in tmp.expr.declares.requires:
            if not _fs_has_atom(st, p, atom):
                return False
    return True


def _apply_atomic_mutation(
    st: FSState,
    kind: str,
    path: str,
    ensures: frozenset[str],
    verbs: frozenset[str],
    root: str,
) -> FSState:
    if kind == "parent":
        return _fs_put(st, path, "dir")
    if kind == "temp_create":
        return _fs_put(st, path, "file", make_parents=True)
    if kind == "temp_del":
        return _fs_del(st, path)
    if kind == "delete":
        return _fs_del(st, path)
    if kind == "create":
        fk: FSKind = "dir" if ("dir" in ensures and "file" not in ensures) else "file"
        return _fs_put(st, path, fk, make_parents=True)
    return st


def _atomic_ops(t: Atomic, st: FSState, root: str) -> tuple[list[tuple[str, str, frozenset[str], frozenset[str]]], list[tuple[str, str, frozenset[str], frozenset[str]]]]:
    """Return (normal_ops, abortable_ops) independently of effect_algebra."""
    out_ops: list[tuple[str, str, frozenset[str], frozenset[str]]] = []
    parent_ops: list[tuple[str, str, frozenset[str], frozenset[str]]] = []
    tmp_create_ops: list[tuple[str, str, frozenset[str], frozenset[str]]] = []
    tmp_del_ops: list[tuple[str, str, frozenset[str], frozenset[str]]] = []

    for eff in t.step.effects():
        p = str(eff.expr.render())
        if "create" in eff.verbs or "write" in eff.verbs:
            for mp in _fs_parents_missing(st, p, root):
                parent_ops.append(("parent", mp, frozenset({"dir"}), frozenset({"create"})))
            out_ops.append(("create", p, eff.expr.declares.ensures, eff.verbs))
        if "delete" in eff.verbs:
            out_ops.append(("delete", p, eff.expr.declares.ensures, eff.verbs))
        if not eff.verbs:
            # Unassigned port may create or delete its path (and missing parents).
            for mp in _fs_parents_missing(st, p, root):
                parent_ops.append(("parent", mp, frozenset({"dir"}), frozenset({"create"})))
            out_ops.append(("create", p, frozenset(), frozenset()))
            out_ops.append(("delete", p, frozenset(), frozenset()))

    for tmp in t.temps:
        p = str(tmp.expr.render())
        for mp in _fs_parents_missing(st, p, root):
            parent_ops.append(("parent", mp, frozenset({"dir"}), frozenset({"create"})))
        tmp_create_ops.append(("temp_create", p, frozenset({"file"}), frozenset({"create"})))
        tmp_del_ops.append(("temp_del", p, frozenset({"absent"}), frozenset({"delete"})))

    norm_ops = parent_ops + tmp_create_ops + out_ops + tmp_del_ops
    if t.atomic_commit:
        # Pre-commit abort: only missing parents and temps may be touched!
        abort_ops = parent_ops + tmp_create_ops + tmp_del_ops
    else:
        abort_ops = parent_ops + tmp_create_ops + out_ops + tmp_del_ops
    return norm_ops, abort_ops


@dataclass(frozen=True)
class _TraceOutcome:
    kind: Literal["norm", "abort"]
    state: FSState
    # Every (step_name, port_name, path, atom) check observed during the trace
    # and whether it passed (True) or failed (False).
    checks: tuple[tuple[str, str, str, str, bool], ...]


def _op_run_atomic(
    t: Atomic, st: FSState, root: str
) -> list[_TraceOutcome]:
    """Explore normal completion AND every mid-step crash cut of ``t``."""
    checks: list[tuple[str, str, str, str, bool]] = []
    ok = True
    sname = t.name or "step"
    for eff in t.step.effects():
        p = str(eff.expr.render())
        for atom in sorted(eff.expr.declares.requires):
            passed = _fs_has_atom(st, p, atom)
            checks.append((sname, eff.name, p, atom, passed))
            if not passed:
                ok = False
    for tmp in t.temps:
        p = str(tmp.expr.render())
        for atom in sorted(tmp.expr.declares.requires):
            passed = _fs_has_atom(st, p, atom)
            checks.append((sname, tmp.name, p, atom, passed))
            if not passed:
                ok = False
    if not ok:
        # Entry check failed -> abort immediately with unchanged state.
        return [_TraceOutcome("abort", st, tuple(checks))]

    norm_ops, abort_ops = _atomic_ops(t, st, root)
    results: list[_TraceOutcome] = []

    # Normal completion: apply all norm_ops in order.
    cur = st
    for kind, path, ens, verbs in norm_ops:
        cur = _apply_atomic_mutation(cur, kind, path, ens, verbs, root)
    results.append(_TraceOutcome("norm", cur, tuple(checks)))

    # Abort cuts: every subset of abort_ops (capped cleanly for small-world).
    unique_ab: list[tuple[str, str, frozenset[str], frozenset[str]]] = []
    for op in abort_ops:
        if op not in unique_ab:
            unique_ab.append(op)
    # Explore all subsets up to size len(unique_ab) (small-world has <= 5 ops).
    for k in range(len(unique_ab) + 1):
        for subset in itertools.combinations(unique_ab, k):
            cur = st
            for kind, path, ens, verbs in subset:
                cur = _apply_atomic_mutation(cur, kind, path, ens, verbs, root)
            results.append(_TraceOutcome("abort", cur, tuple(checks)))

    # Deduplicate by (kind, state, checks).
    seen: set[tuple[str, FSState, frozenset[Any]]] = set()
    deduped: list[_TraceOutcome] = []
    for res in results:
        ck = frozenset(res.checks)
        key = (res.kind, res.state, ck)
        if key not in seen:
            seen.add(key)
            deduped.append(_TraceOutcome(res.kind, res.state, tuple(sorted(ck))))
    return deduped


def _op_run_term(
    t: ea.Term,
    st: FSState,
    root: str,
    memo: dict[tuple[int, FSState], list[_TraceOutcome]] | None = None,
) -> list[_TraceOutcome]:
    """Independent operational trace explorer for ``Atomic|Seq|Par|Alt``."""
    if memo is not None and (id(t), st) in memo:
        return memo[(id(t), st)]
    if isinstance(t, Atomic):
        res = _op_run_atomic(t, st, root)
    elif isinstance(t, Alt):
        res = _dedup_outcomes(
            _op_run_term(t.a, st, root, memo) + _op_run_term(t.b, st, root, memo)
        )
    elif isinstance(t, Seq):
        out: list[_TraceOutcome] = []
        for ra in _op_run_term(t.a, st, root, memo):
            if ra.kind == "abort":
                out.append(ra)
            else:
                for rb in _op_run_term(t.b, ra.state, root, memo):
                    out.append(_TraceOutcome(rb.kind, rb.state, ra.checks + rb.checks))
        res = _dedup_outcomes(out)
    elif isinstance(t, Par):
        out = []
        for ra in _op_run_term(t.a, st, root, memo):
            for rb in _op_run_term(t.b, ra.state, root, memo):
                kind: Literal["norm", "abort"] = (
                    "norm" if (ra.kind == "norm" and rb.kind == "norm") else "abort"
                )
                out.append(_TraceOutcome(kind, rb.state, ra.checks + rb.checks))
        for rb in _op_run_term(t.b, st, root, memo):
            for ra in _op_run_term(t.a, rb.state, root, memo):
                kind = "norm" if (ra.kind == "norm" and rb.kind == "norm") else "abort"
                out.append(_TraceOutcome(kind, ra.state, rb.checks + ra.checks))
        res = _dedup_outcomes(out)
    else:
        raise TypeError(f"unsupported operational term: {t!r}")
    if memo is not None:
        memo[(id(t), st)] = res
    return res


def _dedup_outcomes(outcomes: list[_TraceOutcome]) -> list[_TraceOutcome]:
    seen: set[tuple[str, FSState, bool, frozenset[Any]]] = set()
    out: list[_TraceOutcome] = []
    for o in outcomes:
        all_ok = all(ok for _, _, _, _, ok in o.checks)
        ck = frozenset(o.checks) if o.kind == "norm" else frozenset()
        k = (o.kind, o.state, all_ok, ck)
        if k not in seen:
            seen.add(k)
            out.append(_TraceOutcome(o.kind, o.state, tuple(sorted(ck)) if ck else o.checks))
    return out


def _small_world_states(root: str, paths: tuple[str, ...]) -> list[FSState]:
    """Generate consistent small-world filesystem states containing ``root``."""
    states: set[FSState] = set()
    for mask in range(1 << len(paths)):
        d: dict[str, FSKind] = {root: "dir"}
        for i, p in enumerate(paths):
            if mask & (1 << i):
                cur = Path(p).parent
                while str(cur) not in (root, "/", "."):
                    d[str(cur)] = "dir"
                    cur = cur.parent
                d[p] = "file"
        states.add(frozenset(d.items()))
    return sorted(states, key=lambda s: (len(s), sorted(s)))


def test_small_world_operational_verifier() -> None:
    """Exhaustively verify effect_algebra claims against independent trace model."""
    root = "/r"
    r = P(root)
    p_a = r / "a"
    p_b = r / "b"
    p_t = r / "t.tmp"
    d_x = r / "x"
    p_xc = d_x / "c"

    pool: list[Atomic] = [
        Atomic.from_step("mk_a", Step(a=_makes(p_a)), existing=(r,)),
        Atomic.from_step("mk_a_ac", Step(a=_makes(p_a)), atomic_commit=True, existing=(r,)),
        Atomic.from_step("wr_a", Step(a=_writes(p_a)), existing=(r,)),
        Atomic.from_step("rd_a", Step(a=_reads(p_a)), existing=(r,)),
        Atomic.from_step("rm_a", Step(a=_deletes(p_a)), existing=(r,)),
        Atomic.from_step("mk_b", Step(b=_makes(p_b)), existing=(r,)),
        Atomic.from_step("wr_b", Step(b=_writes(p_b)), existing=(r,)),
        Atomic.from_step("rd_b", Step(b=_reads(p_b)), existing=(r,)),
        Atomic.from_step("rm_b", Step(b=_deletes(p_b)), existing=(r,)),
        Atomic.from_step("wr_a_tmp", Step(a=_writes(p_a)), temps=(Temp("t", p_t),), existing=(r,)),
        Atomic.from_step(
            "wr_a_tmpreq",
            Step(a=_writes(p_a)),
            temps=(Temp("t", p_t.requires(Absent)),),
            atomic_commit=True,
            existing=(r,),
        ),
        Atomic.from_step("mk_xc", Step(c=_makes(p_xc)), existing=(r,)),
        Atomic.from_step("ls_x", Step(x=d_x.requires(Listable)), existing=(r,)),
        Atomic.from_step("rm_x", Step(x=_deletes(d_x)), existing=(r,)),
    ]

    states = _small_world_states(
        root, (p_a.render(), p_b.render(), p_t.render(), p_xc.render())
    )
    rng = random.Random(0)

    terms: list[ea.Term] = []
    terms.extend(pool)
    for i, a in enumerate(pool):
        for j, b in enumerate(pool):
            if i == j:
                continue
            terms.append(Seq(a, b))
            if i < j:
                terms.append(Par(a, b))
                terms.append(Alt(a, b))
    for _ in range(100):
        a, b, c = rng.sample(pool, 3)
        kind = rng.choice(["seq_alt", "alt_seq", "seq_par", "par_seq", "seq3"])
        if kind == "seq_alt":
            terms.append(Seq(a, Alt(b, c)))
        elif kind == "alt_seq":
            terms.append(Seq(Alt(a, b), c))
        elif kind == "seq_par":
            terms.append(Seq(a, Par(b, c)))
        elif kind == "par_seq":
            terms.append(Par(Seq(a, b), c))
        else:
            terms.append(Seq(Seq(a, b), c))

    memo: dict[tuple[int, FSState], list[_TraceOutcome]] = {}
    total_traces = 0
    broken_discharged = 0
    broken_refuted = 0
    broken_must = 0
    broken_rerun = 0

    for term in terms:
        summ = summarize(term, existing=(r,))
        rep = rerun_analysis(term, existing=(r,))

        for st in states:
            outcomes = _op_run_term(term, st, root, memo)
            total_traces += len(outcomes)

            for out in outcomes:
                # 1. Verify must_facts hold on EVERY matching trace outcome!
                # Note: entry facts only hold when entry checks passed (not aborted on entry).
                if out.kind == "norm":
                    for fact in summ.norm.must_facts:
                        if not _fs_has_atom(out.state, str(fact.expr.render()), fact.atom):
                            broken_must += 1
                elif out.kind == "abort":
                    # Only check abort must_facts when the term actually passed its entry
                    # checks (matching SEMANTICS: abort models failure after entry checks pass).
                    entry_passed = all(ok for _, _, _, _, ok in out.checks)
                    if entry_passed:
                        for fact in summ.abort.must_facts:
                            if not _fs_has_atom(out.state, str(fact.expr.render()), fact.atom):
                                broken_must += 1

                # 2. Verify discharged / refuted obligations on traces where earlier
                # steps completed normally.
                if out.kind == "norm":
                    for rec in summ.req:
                        if rec.status not in ("discharged", "refuted"):
                            continue
                        for sn, pn, path, atom, passed in out.checks:
                            if sn == rec.port.step and pn == rec.port.name and atom == rec.atom:
                                if rec.status == "discharged" and not passed:
                                    broken_discharged += 1
                                if rec.status == "refuted" and passed:
                                    broken_refuted += 1

            # 3. Verify rerun_analysis: if rep.is_safe and term passed entry checks
            # in st, then after ANY abort outcome from st, retrying term must NOT
            # fail an entry precondition!
            if rep.is_safe:
                for out in outcomes:
                    if out.kind == "abort" and all(ok for _, _, _, _, ok in out.checks):
                        # Re-run term from out.state: check if any initial-step check fails
                        # (for Atomic terms directly; for Seq/Par/Alt check first runnable step).
                        if isinstance(term, Atomic):
                            for retry_out in _op_run_atomic(term, out.state, root):
                                if any(not ok for _, _, _, _, ok in retry_out.checks):
                                    broken_rerun += 1
                        elif isinstance(term, Seq) and isinstance(term.a, Atomic):
                            if not _fs_check_entry(out.state, term.a, root):
                                broken_rerun += 1

    assert len(terms) > 400
    assert total_traces > 10_000
    assert broken_discharged == 0
    assert broken_refuted == 0
    assert broken_must == 0
    assert broken_rerun == 0


def test_small_world_fuse_verifier() -> None:
    """Exhaustively verify fuse() soundness over 2 concrete keys k1, k2."""
    root = "/r"
    r = P(root)
    k = Param("k", type=str)
    s_file = r / "shared.txt"

    base = (r, r / "out", r / "done")
    a_pool = [
        Atomic.from_step("A", Step(o=_writes(r / "out" / T(t"{k}.csv"))), existing=base),
        Atomic.from_step("A", Step(i=_reads(s_file), o=_writes(r / "out" / T(t"{k}.csv"))), existing=base),
        Atomic.from_step("A", Step(o=_makes(r / "out" / T(t"{k}.csv"))), atomic_commit=True, existing=base),
    ]
    b_pool = [
        Atomic.from_step("B", Step(i=_reads(r / "out" / T(t"{k}.csv")), o=_writes(r / "done" / T(t"{k}.ok"))), existing=base),
        Atomic.from_step("B", Step(i=_reads(r / "out" / T(t"{k}.csv")), s=_writes(s_file)), existing=base),
        Atomic.from_step("B", Step(i=_reads(r / "out" / T(t"{k}.csv")), s=_deletes(s_file)), existing=base),
    ]
    states = _small_world_states(
        root, (s_file.render(), f"{root}/out/k1.csv", f"{root}/out/k2.csv")
    )

    unsound_fuses = 0
    fusible_count = 0
    rejected_count = 0

    for a in a_pool:
        for b in b_pool:
            dec = fuse(
                Seq(Each("k", a, shared=("root",)), Each("k", b, shared=("root",))),
                existing=base,
            )
            if not dec.fusible:
                rejected_count += 1
                continue
            fusible_count += 1
            a1 = Atomic.from_step(a.name, a.step.bind({"root": root, "k": "k1"}), atomic_commit=a.atomic_commit, existing=base)
            a2 = Atomic.from_step(a.name, a.step.bind({"root": root, "k": "k2"}), atomic_commit=a.atomic_commit, existing=base)
            b1 = Atomic.from_step(b.name, b.step.bind({"root": root, "k": "k1"}), atomic_commit=b.atomic_commit, existing=base)
            b2 = Atomic.from_step(b.name, b.step.bind({"root": root, "k": "k2"}), atomic_commit=b.atomic_commit, existing=base)
            barriered = Seq(Par(a1, a2), Par(b1, b2))
            fused = Par(Seq(a1, b1), Seq(a2, b2))
            for st in states:
                b_states = {o.state for o in _op_run_term(barriered, st, root) if o.kind == "norm"}
                f_states = {o.state for o in _op_run_term(fused, st, root) if o.kind == "norm"}
                if not f_states <= b_states:
                    unsound_fuses += 1

    assert fusible_count > 0
    assert rejected_count > 0
    assert unsound_fuses == 0


# -- 5. Deterministic mutation suite (14 targeted mutants, seed 0) -------------


@contextmanager
def _patch_attr(obj: Any, name: str, value: Any) -> Any:
    orig = getattr(obj, name)
    setattr(obj, name, value)
    try:
        yield
    finally:
        setattr(obj, name, orig)


def _mutant_1_alt_union_norm() -> bool:
    """Alt takes union instead of intersection of must_facts (norm)."""
    def bad_alt(term: Alt, eng: ea._Engine, existing: tuple[Any, ...]) -> ea.Summary:
        sa = ea._summarize(term.a, eng, existing)
        sb = ea._summarize(term.b, eng, existing)
        norm_must = eng.dedup_facts((*sa.norm.must_facts, *sb.norm.must_facts))
        ab_must = eng.intersect_facts(sa.abort.must_facts, sb.abort.must_facts)
        return ea.Summary(
            req=(*sa.req, *sb.req),
            norm=ea.Outcome(norm_must, eng.dedup_muts((*sa.norm.may_mutations, *sb.norm.may_mutations)), eng.dedup_muts((*sa.norm.parent_creations, *sb.norm.parent_creations))),
            abort=ea.Outcome(ab_must, eng.dedup_muts((*sa.abort.may_mutations, *sb.abort.may_mutations)), eng.dedup_muts((*sa.abort.parent_creations, *sb.abort.parent_creations))),
            clashes=(),
            dir_conds=(),
            assumptions=sa.assumptions | sb.assumptions,
            ports=(*sa.ports, *sb.ports),
            step_names=sa.step_names | sb.step_names,
            existing=existing,
        )

    with _patch_attr(ea, "_summarize_alt", bad_alt):
        r = P("/r")
        s = summarize(Alt(Atomic.from_step("m", Step(o=(r / "o").ensures(Exists))), Atomic.from_step("g", Step(o=(r / "o").ensures(Absent)))))
        return ("exists", (r / "o").pattern) not in s.norm.must_keys


def _mutant_2_alt_union_abort() -> bool:
    """Alt takes union instead of intersection of must_facts (abort)."""
    def bad_alt(term: Alt, eng: ea._Engine, existing: tuple[Any, ...]) -> ea.Summary:
        sa = ea._summarize(term.a, eng, existing)
        sb = ea._summarize(term.b, eng, existing)
        norm_must = eng.intersect_facts(sa.norm.must_facts, sb.norm.must_facts)
        ab_must = eng.dedup_facts((*sa.abort.must_facts, *sb.abort.must_facts))
        return ea.Summary(
            req=(*sa.req, *sb.req),
            norm=ea.Outcome(norm_must, eng.dedup_muts((*sa.norm.may_mutations, *sb.norm.may_mutations)), eng.dedup_muts((*sa.norm.parent_creations, *sb.norm.parent_creations))),
            abort=ea.Outcome(ab_must, eng.dedup_muts((*sa.abort.may_mutations, *sb.abort.may_mutations)), eng.dedup_muts((*sa.abort.parent_creations, *sb.abort.parent_creations))),
            clashes=(),
            dir_conds=(),
            assumptions=sa.assumptions | sb.assumptions,
            ports=(*sa.ports, *sb.ports),
            step_names=sa.step_names | sb.step_names,
            existing=existing,
        )

    with _patch_attr(ea, "_summarize_alt", bad_alt):
        r = P("/r")
        b1 = Atomic.from_step("b1", Step(x=(r / "x").requires(Exists)), existing=(r,))
        b2 = Atomic.from_step("b2", Step(y=(r / "y").requires(Exists)), existing=(r,))
        s = summarize(Alt(b1, b2))
        return ("exists", (r / "x").pattern) not in s.abort.must_keys


def _mutant_3_alt_forgets_branch_muts() -> bool:
    """Alt forgets second branch's mutations."""
    def bad_alt(term: Alt, eng: ea._Engine, existing: tuple[Any, ...]) -> ea.Summary:
        sa = ea._summarize(term.a, eng, existing)
        sb = ea._summarize(term.b, eng, existing)
        norm_must = eng.intersect_facts(sa.norm.must_facts, sb.norm.must_facts)
        ab_must = eng.intersect_facts(sa.abort.must_facts, sb.abort.must_facts)
        return ea.Summary(
            req=(*sa.req, *sb.req),
            norm=ea.Outcome(norm_must, sa.norm.may_mutations, sa.norm.parent_creations),
            abort=ea.Outcome(ab_must, sa.abort.may_mutations, sa.abort.parent_creations),
            clashes=(),
            dir_conds=(),
            assumptions=sa.assumptions | sb.assumptions,
            ports=(*sa.ports, *sb.ports),
            step_names=sa.step_names | sb.step_names,
            existing=existing,
        )

    with _patch_attr(ea, "_summarize_alt", bad_alt):
        r = P("/r")
        a = Atomic.from_step("a", Step(o=_writes(r / "a")), existing=(r,))
        b = Atomic.from_step("b", Step(o=_deletes(r / "b")), existing=(r,))
        s = summarize(Alt(a, b))
        return any(m.step == "b" for m in s.norm.may_mutations)


def _mutant_4_temp_no_norm_mutation() -> bool:
    """Temp leaves no mutation in norm."""
    orig = ea._Engine.dedup_muts

    def bad_dedup(self: ea._Engine, muts: Any) -> tuple[ea.Mutation, ...]:
        return orig(self, [m for m in muts if m.kind != "temp"])

    with _patch_attr(ea._Engine, "dedup_muts", bad_dedup):
        r = P("/r")
        t = Atomic.from_step("w", Step(o=_writes(r / "o")), temps=(Temp("t", r / "t.tmp"),), existing=(r,))
        s = summarize(t)
        return any(m.kind == "temp" for m in s.norm.may_mutations)


def _mutant_5_temp_keeps_absent_in_abort() -> bool:
    """Temp keeps absent in abort."""
    orig = ea._summarize_atomic

    def bad_atomic(term: Atomic, eng: ea._Engine, existing: tuple[Any, ...]) -> ea.Summary:
        s = orig(term, eng, existing)
        extra = tuple(
            ea.Fact("absent", tmp.expr, ea.PortRef(term.name, tmp.name, tmp.expr, kind="temp"))
            for tmp in term.temps
        )
        return ea.Summary(**{**s.__dict__, "abort": ea.Outcome(eng.dedup_facts((*s.abort.must_facts, *extra)), s.abort.may_mutations, s.abort.parent_creations, s.abort.lost)})

    with _patch_attr(ea, "_summarize_atomic", bad_atomic):
        r = P("/r")
        t = Atomic.from_step("w", Step(o=_writes(r / "o")), temps=(Temp("t", r / "t.tmp"),), existing=(r,))
        s = summarize(t)
        return ("absent", (r / "t.tmp").pattern) not in s.abort.must_keys


def _mutant_6_replace_omits_delete() -> bool:
    """Replace omits delete verb."""
    orig = ea._summarize_atomic

    def bad_atomic(term: Atomic, eng: ea._Engine, existing: tuple[Any, ...]) -> ea.Summary:
        s = orig(term, eng, existing)
        muts = tuple(
            ea.Mutation(m.step, m.name, m.expr, m.verbs - {"delete"}, kind="port")
            if m.kind == "replace"
            else m
            for m in s.norm.may_mutations
        )
        return ea.Summary(**{**s.__dict__, "norm": ea.Outcome(s.norm.must_facts, muts, s.norm.parent_creations, s.norm.lost)})

    with _patch_attr(ea, "_summarize_atomic", bad_atomic):
        root, k, name = Param("root"), Param("k", type=str), Param("name", type=str)
        out = P(root) / T(t"{k}") / T(t"{name}.parquet")
        rep = Replace("out", out.ensures(File, Exists), key=("k",), shared=("root",), open=("name",))
        w = Atomic.from_step("k", Step(out=out.ensures(File, Exists)), replaces=(rep,), key=("k",), shared=("root",), open=("name",), existing=(P(root),))
        return any("delete" in m.verbs for m in summarize(w).norm.may_mutations)


def _mutant_7_replace_skips_readback_check() -> bool:
    """Replace skips key-readback check."""
    with _patch_attr(ea, "check_replace_soundness", lambda e, k, s=(): (True, None)):
        root, a, b = Param("root"), Param("a", type=str), Param("b", type=str)
        try:
            Replace("out", (P(root) / T(t"{a}-{b}.csv")).ensures(File, Exists), key=("a",), shared=("root",))
        except UnsafeReplaceError:
            return True
        return False


def _mutant_8_atomic_false_omits_partial_cuts() -> bool:
    """atomic_commit=False omits partial crash cuts."""
    orig = ea._summarize_atomic

    def bad_atomic(term: Atomic, eng: ea._Engine, existing: tuple[Any, ...]) -> ea.Summary:
        s = orig(term, eng, existing)
        return ea.Summary(**{**s.__dict__, "abort": ea.Outcome(s.abort.must_facts, (), (), ())})

    with _patch_attr(ea, "_summarize_atomic", bad_atomic):
        r = P("/r")
        step = Step(o1=_makes(r / "o1"), o2=_makes(r / "o2"))
        return rerun_analysis(Atomic.from_step("pub", step, atomic_commit=False, existing=(r,))).status == "unsafe"


def _mutant_9_retry_ignores_abort() -> bool:
    """Retry/rerun_analysis ignores abort."""
    orig = ea._rerun_report

    def bad_rerun(sb: ea.Summary, eng: ea._Engine) -> ea.RerunReport:
        clean = ea.Summary(**{**sb.__dict__, "abort": ea.Outcome()})
        return orig(clean, eng)

    with _patch_attr(ea, "_rerun_report", bad_rerun):
        r = P("/r")
        step = Step(o1=_makes(r / "o1"), o2=_makes(r / "o2"))
        return rerun_analysis(Atomic.from_step("pub", step, atomic_commit=False, existing=(r,))).status == "unsafe"


def _mutant_10_fuse_skips_reverse_check() -> bool:
    """fuse skips reverse B(k1) <-> A(k2) check."""
    orig = ea._cross_key_clashes
    calls = {"n": 0}

    def bad_cross(sa: ea.Summary, sb: ea.Summary, *args: Any, **kw: Any) -> list[ea.Clash]:
        calls["n"] += 1
        # Skip the reverse B(k1) <-> A(k2) check (call #2) and abort reverse check (call #6).
        if sa.step_names == {"B"} and sb.step_names == {"A"}:
            return []
        if sa.step_names == {"A"} and sb.step_names == {"B"}:
            # Also emulate a forward-only producer->consumer check!
            return [c for c in orig(sa, sb, *args, **kw) if c.kind != "dependency" or c.first.step == "A"]
        return orig(sa, sb, *args, **kw)

    with _patch_attr(ea, "_cross_key_clashes", bad_cross):
        root, k = Param("root"), Param("k", type=str)
        r = P(root)
        base = (r, r / "out", r / "done")
        state = r / "state.json"
        a_rev = Atomic.from_step("A", Step(s=_reads(state), o=_writes(r / "out" / T(t"{k}.csv"))), existing=base)
        b_rev = Atomic.from_step("B", Step(i=_reads(r / "out" / T(t"{k}.csv")), s=_writes(state)), existing=base)
        return not fuse(
            Seq(
                Each("k", a_rev, shared=("root",), parallel=False),
                Each("k", b_rev, shared=("root",), parallel=False),
            ),
            existing=base,
        ).fusible


def _mutant_11_fuse_skips_abort_check() -> bool:
    """fuse skips abort cross-key check."""
    orig = ea._cross_key_clashes

    def bad_cross(*args: Any, **kw: Any) -> list[ea.Clash]:
        if kw.get("phase") == "abort":
            return []
        return orig(*args, **kw)

    with _patch_attr(ea, "_cross_key_clashes", bad_cross):
        root, k = Param("root"), Param("k", type=str)
        r = P(root)
        base = (r, r / "out", r / "done")
        a = Atomic.from_step("A", Step(o=_writes(r / "out" / T(t"{k}.csv"))), abort_temps=(Temp("crash", r / "staging" / "crash.log"),), existing=base)
        b = Atomic.from_step("B", Step(i=(r / "staging").requires(Listable), o=_writes(r / "done" / T(t"{k}.ok"))), existing=base)
        return not fuse(
            Seq(Each("k", a, shared=("root",)), Each("k", b, shared=("root",))),
            existing=base,
        ).fusible


def _mutant_12_bound_allows_widening() -> bool:
    """Bound allows widening."""
    with _patch_attr(ea, "check_non_widening", lambda t, e: None):
        r = P("/r")
        t_sub = Atomic.from_step("t", Step(o=_writes(r / "m" / SubPath("rel"))), existing=(r,))
        try:
            Bound(t_sub, {"rel": Path("..")})
        except WideningError:
            return True
        return False


def _mutant_13_par_forgets_mate_mutations() -> bool:
    """Par forgets group-mate mutations."""
    with _patch_attr(ea, "_risk_reqs_by_mate", lambda reqs, muts, eng: list(reqs)):
        r = P("/r")
        init = Atomic.from_step("init", Step(x=(r / "x").ensures(Exists)), existing=(r,))
        reader = Atomic.from_step("a", Step(x=(r / "x").requires(Exists)), existing=(r,))
        deleter = Atomic.from_step("b", Step(x=_deletes(r / "x")), existing=(r,))
        sp = summarize(Seq(init, Par(reader, deleter)))
        obs_a = [o for o in sp.req if o.port.step == "a"]
        return bool(obs_a) and obs_a[0].status == "at risk"


def _mutant_14_seq_skips_parent_invalidation() -> bool:
    """Seq does not invalidate parent-touching facts."""
    orig = ea._Engine.mut_touches_expr

    def bad_touches(self: ea._Engine, m: ea.Mutation, expr: Any) -> bool:
        if m.kind == "parent":
            return False
        return orig(self, m, expr)

    with _patch_attr(ea._Engine, "mut_touches_expr", bad_touches):
        r = P("/r")
        d = r / "sub"
        pre = Atomic.from_step("pre", Step(d=d.ensures(Absent)), existing=(r,))
        mk = Atomic.from_step("mk", Step(o=_writes(d / "file.txt")), existing=(r,))
        chk = Atomic.from_step("chk", Step(d=d.requires(Absent)), existing=(r,))
        s = summarize(Seq(Seq(pre, mk), chk))
        obs = [o for o in s.req if o.port.step == "chk"]
        return bool(obs) and obs[0].status == "at risk"


MUTANTS: list[tuple[str, Callable[[], bool]]] = [
    ("M01_alt_union_norm", _mutant_1_alt_union_norm),
    ("M02_alt_union_abort", _mutant_2_alt_union_abort),
    ("M03_alt_forgets_branch_muts", _mutant_3_alt_forgets_branch_muts),
    ("M04_temp_no_norm_mutation", _mutant_4_temp_no_norm_mutation),
    ("M05_temp_keeps_absent_in_abort", _mutant_5_temp_keeps_absent_in_abort),
    ("M06_replace_omits_delete", _mutant_6_replace_omits_delete),
    ("M07_replace_skips_readback", _mutant_7_replace_skips_readback_check),
    ("M08_atomic_false_omits_partial_cuts", _mutant_8_atomic_false_omits_partial_cuts),
    ("M09_retry_ignores_abort", _mutant_9_retry_ignores_abort),
    ("M10_fuse_skips_reverse_check", _mutant_10_fuse_skips_reverse_check),
    ("M11_fuse_skips_abort_check", _mutant_11_fuse_skips_abort_check),
    ("M12_bound_allows_widening", _mutant_12_bound_allows_widening),
    ("M13_par_forgets_mate_mutations", _mutant_13_par_forgets_mate_mutations),
    ("M14_seq_skips_parent_invalidation", _mutant_14_seq_skips_parent_invalidation),
]


@pytest.mark.parametrize(("name", "fn"), MUTANTS, ids=[m[0] for m in MUTANTS])
def test_mutation_killed(name: str, fn: Callable[[], bool]) -> None:
    assert not fn(), f"mutant {name} survived!"

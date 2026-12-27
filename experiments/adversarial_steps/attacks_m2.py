"""Milestone 2 adversarial suite targeting converged ``wend._experimental.successor``.

Tests every M2 soundness fix and API addition while preserving
``target_data_steps.py@7cbd42d8`` as the frozen baseline snapshot.
"""

from __future__ import annotations

import tempfile
import warnings
from pathlib import Path
from typing import Any

from wend import Absent, Exists, File, P, Param, Readable, Step, T, Writable
from wend._experimental import successor as succ
from wend.errors import WendWarning

from .attacks import AttackResult


def run_m2_attacks(ds: Any = succ) -> list[AttackResult]:
    out: list[AttackResult] = []
    root = Param("root")
    k = Param("k", type=int)
    ks = Param("ks")
    o = Param("o", type=int)

    with tempfile.TemporaryDirectory() as td:
        base = Path(td)

        # -- M2-A: Leading '//' soundness fix ---------------------------------
        d1 = base / "m2a"
        d1.mkdir()
        p1 = (P(root) / "x.csv").ensures(File, Exists)
        R1 = ds.Runs(Step(out=p1), key=["root"])
        # Case 1: /tmp -> //tmp
        h1 = ds.History()
        with R1.enter(root=str(d1), history=h1) as ra:
            ra[p1].path.write_text("v1")
        with R1.enter(root="/" + str(d1), history=h1) as rb:
            rb[p1].path.write_text("v2")
        assert (d1 / "x.csv").read_text() == "v2"
        assert h1.since(ra.receipt).stands is False
        # Case 2: //tmp -> /tmp (reversed order)
        h1b = ds.History()
        with R1.enter(root="/" + str(d1), history=h1b) as ra2:
            ra2[p1].path.write_text("v3")
        with R1.enter(root=str(d1), history=h1b) as rb2:
            rb2[p1].path.write_text("v4")
        assert h1b.since(ra2.receipt).stands is False
        # Case 3: ///tmp -> /tmp (POSIX mandates 3+ slashes == single /)
        h1c = ds.History()
        with R1.enter(root=str(d1), history=h1c) as ra3:
            ra3[p1].path.write_text("v5")
        with R1.enter(root="//" + str(d1), history=h1c) as rb3:
            rb3[p1].path.write_text("v6")
        assert h1c.since(ra3.receipt).stands is False
        # Case 4: open port under //root vs /root
        d1o = base / "m2a_open"
        (d1o / "k1").mkdir(parents=True)
        po = (P(root) / T(t"k{k}") / T(t"{o}.csv")).ensures(File, Exists)
        Ro = ds.Runs(Step(out=po), key=["k"], open=["o"])
        h1o = ds.History()
        with Ro.enter(root=str(d1o), k=1, history=h1o) as rao:
            rao.at(po, o=1).path.write_text("a")
        with Ro.enter(root="/" + str(d1o), k=1, history=h1o) as rbo:
            rbo.at(po, o=1).path.write_text("b")
        assert h1o.since(rao.receipt).stands is False
        out.append(
            AttackResult(
                "M2-A-leading-double-slash-fixed",
                "m2_double_slash",
                "Leading '//' and '///' roots raise doubt against '/' in both orders and on open ports",
                "defended",
                "since().stands is False for /->//, //->/, /->///, and open ports under //root vs /root.",
            )
        )

        # -- M2-B: _identity / _alike fix -------------------------------------
        d2 = base / "m2b"
        d2.mkdir()
        pk_any = (P(root) / T(t"{ks}.csv")).ensures(File, Exists)
        R_any = ds.Runs(Step(out=pk_any), key=["ks"])
        h2 = ds.History()
        with R_any.enter(root=str(d2), ks=1, history=h2) as r_int:
            r_int[pk_any].path.write_text("int")
        with R_any.enter(root=str(d2), ks="1", history=h2) as r_str:
            r_str[pk_any].path.write_text("str")
        with R_any.enter(root=str(d2), ks=1.0, history=h2) as r_flt:
            r_flt[pk_any].path.write_text("flt")
        with R_any.enter(root=str(d2), ks=True, history=h2) as r_bool:
            r_bool[pk_any].path.write_text("bool")
        with R_any.enter(root=str(d2), ks=0, history=h2) as r_zero:
            r_zero[pk_any].path.write_text("zero")
        with R_any.enter(root=str(d2), ks=False, history=h2) as r_false:
            r_false[pk_any].path.write_text("false")
        with R_any.enter(root=str(d2), ks=0.0, history=h2) as r_pzero:
            r_pzero[pk_any].path.write_text("+0.0")
        with R_any.enter(root=str(d2), ks=-0.0, history=h2) as r_nzero:
            r_nzero[pk_any].path.write_text("-0.0")
        # ks='1' overwrote 1.csv, so gather(ks=1) MUST refuse with doubt from ks='1'!
        try:
            h2.gather(R_any, pk_any, [{"root": str(d2), "ks": 1}])
            raise AssertionError("gather(ks=1) must refuse after ks='1' overwrote 1.csv")
        except ds.UnsettledError as exc:
            assert "ks='1'" in str(exc)
        assert h2.gather(R_any, pk_any, [{"root": str(d2), "ks": "1"}]).receipts[0] is r_str.receipt
        assert h2.gather(R_any, pk_any, [{"root": str(d2), "ks": 1.0}]).receipts[0] is r_flt.receipt
        assert h2.gather(R_any, pk_any, [{"root": str(d2), "ks": True}]).receipts[0] is r_bool.receipt
        assert h2.gather(R_any, pk_any, [{"root": str(d2), "ks": 0}]).receipts[0] is r_zero.receipt
        assert h2.gather(R_any, pk_any, [{"root": str(d2), "ks": False}]).receipts[0] is r_false.receipt
        assert h2.gather(R_any, pk_any, [{"root": str(d2), "ks": 0.0}]).receipts[0] is r_pzero.receipt
        assert h2.gather(R_any, pk_any, [{"root": str(d2), "ks": -0.0}]).receipts[0] is r_nzero.receipt
        out.append(
            AttackResult(
                "M2-B-identity-distinct-types",
                "m2_identity",
                "_identity/_alike keep 1, '1', 1.0, True, 0, False, 0.0, -0.0 distinct in History._latest and gather",
                "defended",
                "gather(ks=1) refuses with doubt from ks='1'; all other distinct filenames gather their own exact receipts.",
            )
        )

        # -- M2-C: Scoped R7 non-makes input rule -----------------------------
        # (i) Writable manifest (NO Readable, NO requires(Exists)): gather(per_key) PASSES, gather(manifest) FAILS
        d3 = base / "m2c_w"
        (d3 / "pk").mkdir(parents=True)
        (d3 / "manifest.jsonl").write_text("")
        mf_w = (P(root) / "manifest.jsonl").requires(File, Writable).ensures(File, Exists)
        pk3 = (P(root) / "pk" / T(t"k{k}.csv")).ensures(File, Exists)
        R_mfw = ds.Runs(Step(manifest=mf_w, out=pk3), key=["k"])
        h3 = ds.History()
        with R_mfw.enter(root=str(d3), k=1, history=h3) as r1:
            r1[pk3].path.write_text("a")
            with r1[mf_w].path.open("a") as fh:
                fh.write('{"k":1}\n')
        with R_mfw.enter(root=str(d3), k=2, history=h3) as r2:
            r2[pk3].path.write_text("b")
            with r2[mf_w].path.open("a") as fh:
                fh.write('{"k":2}\n')
        whole_pk = h3.gather(R_mfw, pk3, [{"root": str(d3), "k": 1}, {"root": str(d3), "k": 2}])
        assert len(whole_pk) == 2
        try:
            h3.gather(R_mfw, mf_w, [{"root": str(d3), "k": 1}, {"root": str(d3), "k": 2}])
            raise AssertionError("gather(manifest) must still refuse doubted manifest")
        except ds.UnsettledError:
            pass
        out.append(
            AttackResult(
                "M2-C1-scoped-manifest-writable-only",
                "m2_scoped_r7",
                "Writable (non-Readable) shared manifest does NOT poison gather(per_key), yet gather(manifest) still fails",
                "defended",
                "Scoped R7 lets gather(pk) succeed for [k=1, k=2] while gather(manifest) still refuses r1.",
            )
        )

        # (ii) Readable + Writable manifest: gather(per_key) MUST STILL FAIL!
        d3r = base / "m2c_rw"
        (d3r / "pk").mkdir(parents=True)
        (d3r / "manifest.jsonl").write_text("")
        mf_rw = (P(root) / "manifest.jsonl").requires(File, Exists, Readable, Writable).ensures(File, Exists)
        R_mfrw = ds.Runs(Step(manifest=mf_rw, out=pk3), key=["k"])
        h3r = ds.History()
        with R_mfrw.enter(root=str(d3r), k=1, history=h3r) as rr1:
            rr1[pk3].path.write_text("a")
            with rr1[mf_rw].path.open("a") as fh:
                fh.write('{"k":1}\n')
        with R_mfrw.enter(root=str(d3r), k=2, history=h3r) as rr2:
            rr2[pk3].path.write_text("b")
            with rr2[mf_rw].path.open("a") as fh:
                fh.write('{"k":2}\n')
        try:
            h3r.gather(R_mfrw, pk3, [{"root": str(d3r), "k": 1}, {"root": str(d3r), "k": 2}])
            raise AssertionError("Readable manifest must still poison gather(per_key)")
        except ds.UnsettledError as exc:
            assert "manifest" in str(exc)
        out.append(
            AttackResult(
                "M2-C2-scoped-manifest-readable-still-refused",
                "m2_scoped_r7",
                "Manifest declared Readable + Writable still poisons gather(per_key)",
                "defended",
                "Declared read input is checked by R7.3 and R7.5 regardless of gathered port.",
            )
        )

        # (iii) Aborted prior writer to non-makes Writable manifest:
        #       NOTE: requires(File, Writable).ensures(File, Exists) infers verb 'create' (_makes=True),
        #       whereas requires(File, Exists, Writable).ensures(File, Exists) has verbs=['write'] (_makes=False)!
        d3a = base / "m2c_ab"
        (d3a / "pk").mkdir(parents=True)
        (d3a / "manifest.jsonl").write_text("")
        mf_ew = (P(root) / "manifest.jsonl").requires(File, Exists, Writable).ensures(File, Exists)
        R_mfew = ds.Runs(Step(manifest=mf_ew, out=pk3), key=["k"])
        assert not R_mfew._makes("manifest")
        assert R_mfw._makes("manifest")
        h3a = ds.History()
        try:
            with R_mfew.enter(root=str(d3a), k=1, history=h3a) as rab:
                with rab[mf_ew].path.open("a") as fh:
                    fh.write('{"torn":')
                raise RuntimeError("crash")
        except RuntimeError:
            pass
        with R_mfew.enter(root=str(d3a), k=1, history=h3a) as rok:
            rok[pk3].path.write_text("ok")
            with rok[mf_ew].path.open("a") as fh:
                fh.write('{"k":1}\n')
        assert len(h3a.gather(R_mfew, pk3, [{"root": str(d3a), "k": 1}])) == 1
        try:
            h3a.gather(R_mfew, mf_ew, [{"root": str(d3a), "k": 1}])
            raise AssertionError("gather(manifest) must refuse aborted prior writer")
        except ds.UnsettledError:
            pass
        out.append(
            AttackResult(
                "M2-C3-scoped-manifest-aborted-writer",
                "m2_scoped_r7",
                "Aborted prior writer to non-makes manifest refuses gather(manifest) without poisoning gather(per_key)",
                "defended",
                "gather(per_key) succeeds; gather(manifest) checks manifest as a non-makes input and refuses rab. (Also confirms requires(File, Writable).ensures(File, Exists) infers 'create' -> _makes=True, skipping R7.5!)",
            )
        )

        # (iv) File, Exists, Writable (NO Readable) manifest across k=1, k=2: gather(per_key) passes!
        d3e = base / "m2c_ew"
        (d3e / "pk").mkdir(parents=True)
        (d3e / "manifest.jsonl").write_text("")
        h3e = ds.History()
        with R_mfew.enter(root=str(d3e), k=1, history=h3e) as re1:
            re1[pk3].path.write_text("a")
            with re1[mf_ew].path.open("a") as fh:
                fh.write('{"k":1}\n')
        with R_mfew.enter(root=str(d3e), k=2, history=h3e) as re2:
            re2[pk3].path.write_text("b")
            with re2[mf_ew].path.open("a") as fh:
                fh.write('{"k":2}\n')
        try:
            w_ew = h3e.gather(R_mfew, pk3, [{"root": str(d3e), "k": 1}, {"root": str(d3e), "k": 2}])
            assert len(w_ew) == 2
            c4_cls = "defended"
            c4_sum = "File+Exists+Writable (no Readable) output does not poison gather(per_key)."
        except ds.UnsettledError as exc:
            c4_cls = "limitation"
            c4_sum = f"File+Exists+Writable still counts as _inputs() via 'exists': {exc}"
        out.append(
            AttackResult(
                "M2-C4-scoped-manifest-exists-writable",
                "m2_scoped_r7",
                "File+Exists+Writable (no Readable) manifest vs gather(per_key)",
                c4_cls,  # type: ignore[arg-type]
                c4_sum,
            )
        )

        # -- M2-D: Doubt.by_port & History.since(ports=...) -------------------
        doubts_all = h3.since(r1.receipt)
        assert not doubts_all.stands
        d0 = doubts_all.doubts[0]
        assert d0.port == "manifest"
        assert d0.by_port == "manifest"
        assert not hasattr(d0, "path")
        assert h3.since(r1.receipt, ports=["out"]).stands is True
        assert h3.since(r1.receipt, ports=[pk3]).stands is True
        assert h3.since(r1.receipt, ports=()).stands is True
        assert h3.since(r1.receipt, ports=["manifest"]).stands is False
        try:
            h3.since(r1.receipt, ports=["does_not_exist"])
            raise AssertionError("Unknown port name should raise KeyError")
        except KeyError:
            pass
        foreign = (P(root) / "other.csv").ensures(File, Exists)
        try:
            h3.since(r1.receipt, ports=[foreign])
            raise AssertionError("Foreign PathExpr should raise KeyError")
        except KeyError:
            pass
        out.append(
            AttackResult(
                "M2-D-doubt-by-port-and-since-ports",
                "m2_api",
                "Doubt.by_port replaces Doubt.path; History.since(ports=...) scopes cleanly and rejects unknown ports",
                "defended",
                "Disjoint port 'out' stands while 'manifest' is doubted; unknown names/exprs raise KeyError.",
            )
        )

        # -- M2-E: HeadParam key warning --------------------------------------
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            R_head = ds.Runs(Step(out=p1), key=["root"])
        assert not R_head.owns("out")
        assert any(issubclass(w.category, WendWarning) for w in caught)
        with warnings.catch_warnings(record=True) as caught_ok:
            warnings.simplefilter("always")
            R_ok = ds.Runs(Step(out=pk3), key=["k"])
        assert R_ok.owns("out")
        assert not any(issubclass(w.category, WendWarning) for w in caught_ok)
        out.append(
            AttackResult(
                "M2-E-head-param-key-warning",
                "m2_api",
                "Runs emits WendWarning when a HeadParam in key disables owns()",
                "defended",
                "key=['root'] emits WendWarning; shared root with typed key=['k'] stays silent.",
            )
        )

        # -- M2-F: resting_on= atomicity & edge cases -------------------------
        d6 = base / "m2f"
        d6.mkdir()
        src6 = (P(root) / T(t"k{k}.csv")).ensures(File, Exists)
        drop6 = (P(root) / T(t"k{k}.csv")).requires(File, Exists).ensures(Absent)
        R_mk = ds.Runs(Step(out=src6), key=["k"])
        R_dp = ds.Runs(Step(old=drop6), key=["k"])
        h6 = ds.History()
        with R_mk.enter(root=str(d6), k=1, history=h6) as rm1:
            rm1[src6].path.write_text("data")
        # 1. Cross-history receipt refused (and withdrawn)
        h_other = ds.History()
        try:
            with R_dp.enter(root=str(d6), k=1, history=h_other, resting_on=[rm1.receipt]):
                raise AssertionError("Cross-history receipt must raise UnsettledError")
        except ds.UnsettledError:
            pass
        assert not h_other._events
        # 2. history=None + resting_on=[receipt] refused
        try:
            with R_dp.enter(root=str(d6), k=1, resting_on=[rm1.receipt]):
                raise AssertionError("history=None must refuse receipt from h6")
        except ds.UnsettledError:
            pass
        # 3. Non-Receipt/Whole raises TypeError
        try:
            with R_dp.enter(root=str(d6), k=1, history=h6, resting_on=["not_a_receipt"]):  # type: ignore[list-item]
                raise AssertionError("Bad resting_on item must raise TypeError")
        except TypeError:
            pass
        # 4. Concurrent writer invalidates receipt between gather and enter -> refused & withdrawn
        w_mk = h6.gather(R_mk, src6, [{"root": str(d6), "k": 1}])
        R_clobber = ds.Runs(Step(out=src6), key=["k"])
        with R_clobber.enter(root=str(d6), k=1, history=h6) as rcl:
            rcl[src6].path.write_text("clobbered")
        events_before = len(h6._events)
        try:
            with R_dp.enter(root=str(d6), k=1, history=h6, resting_on=[w_mk]):
                raise AssertionError("Stale Whole must refuse enter")
        except ds.UnsettledError:
            pass
        assert len(h6._events) == events_before  # withdrawn cleanly!
        # 5. Self-doubt exclusion lets drop delete rcl's output when resting_on=[rcl.receipt, rcl.receipt]
        with R_dp.enter(root=str(d6), k=1, history=h6, resting_on=[rcl.receipt, rcl.receipt]) as rd:
            rd[drop6].path.unlink()
        assert not (d6 / "k1.csv").exists()
        # 6. Crossings.__bool__ raises TypeError
        cx = R_mk.crossings()
        try:
            bool(cx)
            raise AssertionError("bool(Crossings) must raise TypeError")
        except TypeError:
            pass
        # 7. resting_on=[whole] when unrelated run k=3 appends to shared manifest port
        try:
            with R_mfw.enter(root=str(d3), k=3, history=h3) as r3:
                r3[pk3].path.write_text("c")
                with r3[mf_w].path.open("a") as fh:
                    fh.write('{"k":3}\n')
            noop_port = (P(root) / "noop.csv").ensures(File, Exists)
            with ds.Runs(Step(out=noop_port), key=["root"]).enter(
                root=str(d3), history=h3, resting_on=[whole_pk]
            ) as rn:
                rn[noop_port].path.write_text("ok")
            f7_cls = "defended"
            f7_sum = "resting_on=[whole] ignores unrelated manifest writes outside whole's gathered port."
        except ds.UnsettledError as exc:
            f7_cls = "limitation"
            f7_sum = f"resting_on=[whole] checks all ports of whole.receipts (including manifest), not just the gathered port: {exc}"
        out.append(
            AttackResult(
                "M2-F-resting-on-atomicity",
                "m2_resting_on",
                "resting_on= rejects cross-History, history=None, bad types, stale Whole, withdraws cleanly, allows self-doubt & duplicates",
                "defended",
                "All 6 atomic guard invariants held; Crossings.__bool__ raises TypeError.",
            )
        )
        out.append(
            AttackResult(
                "M2-F7-resting-on-whole-manifest-scope",
                "m2_resting_on",
                "resting_on=[whole] when unrelated run appends to shared manifest outside gathered port",
                f7_cls,  # type: ignore[arg-type]
                f7_sum,
            )
        )

    return out


def build_adversarial_traces_m2() -> list[dict[str, Any]]:
    """Build 4 minimized M2 traces exercising scoped R7 and leading '//' POSIX touch."""
    from ._trace_recorder import TraceBuilder, named_entry, port_spec, seen_look

    traces: list[dict[str, Any]] = []
    old = 1_000_000_000
    t_now = 10_000_000_000

    # 1. Scoped R7: shared append-only Writable (non-Readable) manifest does NOT poison gather(out),
    #    yet gather(manifest) is still refused.
    tb = TraceBuilder("adv_scoped_manifest_per_key")
    tb.enter(
        run=1,
        step="move",
        key="1",
        ports={
            "out": port_spec(["pk/k1"], ["create"], makes=True),
            "manifest": port_spec(["manifest"], ["write"], needs=False, makes=False),
        },
        found={"manifest": {"manifest": seen_look("m0", 0, old, old)}},
    )
    tb.exit(
        run=1,
        raised=False,
        named=[
            named_entry(port="out", file="pk/k1", before=None, since=t_now, after=seen_look("k1", 4, t_now, t_now)),
            named_entry(port="manifest", file="manifest", before=seen_look("m0", 0, old, old), since=t_now, after=seen_look("m0", 8, t_now, t_now)),
        ],
        listing={"out": ["pk/k1"], "manifest": ["manifest"]},
        sealed=True,
        endings=[["manifest", "manifest", "produced"], ["out", "pk/k1", "produced"]],
        unsearched=[],
    )
    tb.enter(
        run=2,
        step="move",
        key="2",
        ports={
            "out": port_spec(["pk/k2"], ["create"], makes=True),
            "manifest": port_spec(["manifest"], ["write"], needs=False, makes=False),
        },
        found={"manifest": {"manifest": seen_look("m0", 8, t_now, t_now)}},
    )
    tb.exit(
        run=2,
        raised=False,
        named=[
            named_entry(port="out", file="pk/k2", before=None, since=t_now + 1000, after=seen_look("k2", 4, t_now + 1000, t_now + 1000)),
            named_entry(port="manifest", file="manifest", before=seen_look("m0", 8, t_now, t_now), since=t_now + 1000, after=seen_look("m0", 16, t_now + 1000, t_now + 1000)),
        ],
        listing={"out": ["pk/k2"], "manifest": ["manifest"]},
        sealed=True,
        endings=[["manifest", "manifest", "produced"], ["out", "pk/k2", "produced"]],
        unsearched=[],
    )
    tb.since(run=1, doubts=[["manifest", 2, "manifest"]])
    tb.gather(step="move", port="out", of=["1", "2"], files=["pk/k1", "pk/k2"])
    tb.gather(step="move", port="manifest", of=["1", "2"], files=None)
    traces.append(tb.to_dict())

    # 2. Scoped R7: aborted prior writer to Writable-only manifest refuses gather(manifest),
    #    while gather(out) succeeds.
    tb = TraceBuilder("adv_scoped_manifest_aborted")
    tb.enter(
        run=1,
        step="move",
        key="1",
        ports={
            "out": port_spec(["pk/k1"], ["create"], makes=True),
            "manifest": port_spec(["manifest"], ["write"], needs=False, makes=False),
        },
        found={"manifest": {"manifest": seen_look("m0", 0, old, old)}},
    )
    tb.exit(
        run=1,
        raised=True,
        named=[
            named_entry(port="manifest", file="manifest", before=seen_look("m0", 0, old, old), since=t_now, after=seen_look("m0", 4, t_now, t_now)),
        ],
        listing={"out": [], "manifest": ["manifest"]},
        sealed=False,
    )
    tb.enter(
        run=2,
        step="move",
        key="1",
        ports={
            "out": port_spec(["pk/k1"], ["create"], makes=True),
            "manifest": port_spec(["manifest"], ["write"], needs=False, makes=False),
        },
        found={"manifest": {"manifest": seen_look("m0", 4, t_now, t_now)}},
    )
    tb.exit(
        run=2,
        raised=False,
        named=[
            named_entry(port="out", file="pk/k1", before=None, since=t_now + 1000, after=seen_look("k1", 4, t_now + 1000, t_now + 1000)),
            named_entry(port="manifest", file="manifest", before=seen_look("m0", 4, t_now, t_now), since=t_now + 1000, after=seen_look("m0", 12, t_now + 1000, t_now + 1000)),
        ],
        listing={"out": ["pk/k1"], "manifest": ["manifest"]},
        sealed=True,
        endings=[["manifest", "manifest", "produced"], ["out", "pk/k1", "produced"]],
        unsearched=[],
    )
    tb.gather(step="move", port="out", of=["1"], files=["pk/k1"])
    tb.gather(step="move", port="manifest", of=["1"], files=None)
    traces.append(tb.to_dict())

    # 3. Scoped R7: manifest declared Readable + Writable (needs=True) still poisons gather(out).
    tb = TraceBuilder("adv_scoped_manifest_readable_refused")
    tb.enter(
        run=1,
        step="move",
        key="1",
        ports={
            "out": port_spec(["pk/k1"], ["create"], makes=True),
            "manifest": port_spec(["manifest"], ["read", "write"], needs=True, makes=False),
        },
        found={"manifest": {"manifest": seen_look("m0", 0, old, old)}},
    )
    tb.exit(
        run=1,
        raised=False,
        named=[
            named_entry(port="out", file="pk/k1", before=None, since=t_now, after=seen_look("k1", 4, t_now, t_now)),
            named_entry(port="manifest", file="manifest", before=seen_look("m0", 0, old, old), since=t_now, after=seen_look("m0", 8, t_now, t_now)),
        ],
        listing={"out": ["pk/k1"], "manifest": ["manifest"]},
        sealed=True,
        endings=[["manifest", "manifest", "produced"], ["out", "pk/k1", "produced"]],
        unsearched=[],
    )
    tb.enter(
        run=2,
        step="move",
        key="2",
        ports={
            "out": port_spec(["pk/k2"], ["create"], makes=True),
            "manifest": port_spec(["manifest"], ["read", "write"], needs=True, makes=False),
        },
        found={"manifest": {"manifest": seen_look("m0", 8, t_now, t_now)}},
    )
    tb.exit(
        run=2,
        raised=False,
        named=[
            named_entry(port="out", file="pk/k2", before=None, since=t_now + 1000, after=seen_look("k2", 4, t_now + 1000, t_now + 1000)),
            named_entry(port="manifest", file="manifest", before=seen_look("m0", 8, t_now, t_now), since=t_now + 1000, after=seen_look("m0", 16, t_now + 1000, t_now + 1000)),
        ],
        listing={"out": ["pk/k2"], "manifest": ["manifest"]},
        sealed=True,
        endings=[["manifest", "manifest", "produced"], ["out", "pk/k2", "produced"]],
        unsearched=[],
    )
    tb.since(run=1, doubts=[["manifest", 2, "manifest"]])
    tb.gather(step="move", port="out", of=["1", "2"], files=None)
    traces.append(tb.to_dict())

    # 4. Leading '//' POSIX touch: //tmp/x doubts /tmp/x!
    tb = TraceBuilder("adv_leading_double_slash_doubt")
    tb.enter(
        run=1,
        step="make",
        key="a",
        ports={"out": port_spec(["/tmp/x.csv"], ["create"], makes=True)},
    )
    tb.exit(
        run=1,
        raised=False,
        named=[
            named_entry(port="out", file="/tmp/x.csv", before=None, since=t_now, after=seen_look("x1", 2, t_now, t_now)),
        ],
        listing={"out": ["/tmp/x.csv"]},
        sealed=True,
        endings=[["out", "/tmp/x.csv", "produced"]],
        unsearched=[],
    )
    tb.enter(
        run=2,
        step="make",
        key="b",
        ports={"out": port_spec(["//tmp/x.csv"], ["create"], makes=True)},
    )
    tb.exit(
        run=2,
        raised=False,
        named=[
            named_entry(port="out", file="//tmp/x.csv", before=seen_look("x1", 2, t_now, t_now), since=t_now + 1000, after=seen_look("x1", 4, t_now + 1000, t_now + 1000)),
        ],
        listing={"out": ["//tmp/x.csv"]},
        sealed=True,
        endings=[["out", "//tmp/x.csv", "produced"]],
        unsearched=[],
    )
    tb.since(run=1, doubts=[["out", 2, "out"]])
    tb.gather(step="make", port="out", of=["a"], files=None)
    traces.append(tb.to_dict())

    return traces


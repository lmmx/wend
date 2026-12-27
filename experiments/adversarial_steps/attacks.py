"""Adversarial torture suite across all five fronts against ``data_steps.py`` (7cbd42d8).

Classifications:
- ``"soundness_bug"``: genuine bug in implementation/rules even under documented assumptions;
- ``"assumption_violation"``: breaks an explicitly documented assumption in ``semantics.md``;
- ``"limitation"``: documented missing capability or precision/scope boundary (not a bug in T1-T7);
- ``"defended"``: attack was cleanly caught/refused by ``data_steps.py``.
"""

from __future__ import annotations

import os
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import fsspec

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
    Step,
    T,
    Writable,
    relate,
)
from wend.errors import (
    ConditionError,
    IndeterminateError,
    InvalidBindingError,
    PathExistsError,
)
from wend.fs import FsspecFS

from ._loader import default_ds
from ._trace_recorder import TraceBuilder, named_entry, port_spec, seen_look


Classification = Literal[
    "soundness_bug",
    "assumption_violation",
    "limitation",
    "defended",
]


@dataclass(frozen=True)
class AttackResult:
    attack_id: str
    front: str
    title: str
    classification: Classification
    summary: str
    trace_id: str | None = None


def _ds(ds: Any | None) -> Any:
    return default_ds() if ds is None else ds


# -- Front 1: Real fan-out ----------------------------------------------------


def run_front1_fan_out(ds: Any | None = None) -> list[AttackResult]:
    ds = _ds(ds)
    out: list[AttackResult] = []
    root = Param("root")
    k = Param("k", type=int)
    ks = Param("ks")
    o = Param("o", type=int)
    os_ = Param("os")

    with tempfile.TemporaryDirectory() as td:
        base = Path(td)

        # 1a. Empty fan-out (0 open keys)
        d1 = base / "f1a"
        d1.mkdir()
        (d1 / "in.csv").write_text("")
        src = (P(root) / "in.csv").requires(File, Exists, Readable)
        dst = (P(root) / "out" / T(t"k{k}") / T(t"o{o}.csv")).ensures(File, Exists)
        R = ds.Runs(Step(src=src, out=dst), key=["k"], open=["o"])
        h = ds.History()
        with R.enter(root=str(d1), k=1, history=h) as r:
            pass
        assert r.receipt.all(dst) == ()
        whole = h.gather(R, dst, [{"root": str(d1), "k": 1}])
        assert len(whole) == 0
        out.append(
            AttackResult(
                "F1-empty-fanout",
                "1_fan_out",
                "Empty fan-out (0 open keys produced) is sealed and gathered as Whole(())",
                "defended",
                "Empty owned family seals cleanly with unsearched=frozenset() and gather returns empty Whole.",
                trace_id="adv_empty_fanout",
            )
        )

        # 1b. Overlapping open keys across two runs of different keys (shared dir)
        d2 = base / "f1b"
        (d2 / "shared").mkdir(parents=True)
        src_k = (P(root) / T(t"in_k{k}.csv")).requires(File, Exists, Readable)
        shared_dst = (P(root) / "shared" / T(t"{os_}.csv")).ensures(File, Exists)
        R_sh = ds.Runs(Step(src=src_k, out=shared_dst), key=["k"], open=["os"])
        (d2 / "in_k1.csv").write_text("x")
        (d2 / "in_k2.csv").write_text("y")
        h2 = ds.History()
        with R_sh.enter(root=str(d2), k=1, history=h2) as ra:
            ra.at(shared_dst, os="dup").path.write_text("from_1")
        with R_sh.enter(root=str(d2), k=2, history=h2) as rb:
            rb.at(shared_dst, os="dup").path.write_text("from_2")
        assert "out" in ra.receipt.unsearched
        assert not h2.since(ra.receipt).stands
        try:
            h2.gather(R_sh, shared_dst, [{"root": str(d2), "k": 1}, {"root": str(d2), "k": 2}])
            raise AssertionError("gather should have refused unsearched shared open output")
        except ds.UnsettledError:
            pass
        out.append(
            AttackResult(
                "F1-overlapping-open-keys",
                "1_fan_out",
                "Overlapping open keys across runs mark port unsearched and raise doubt",
                "defended",
                "owns(out)=False puts out in unsearched; later colliding run doubts ra; gather refuses both.",
            )
        )

        # 1c. Shared append-only manifest + per-key files
        d3 = base / "f1c"
        (d3 / "pk").mkdir(parents=True)
        manifest = (P(root) / "manifest.jsonl").requires(File, Exists, Writable).ensures(File, Exists)
        (d3 / "manifest.jsonl").write_text("")
        per_key = (P(root) / "pk" / T(t"k{k}.csv")).ensures(File, Exists)
        R_mf = ds.Runs(Step(manifest=manifest, out=per_key), key=["k"])
        h3 = ds.History()
        with R_mf.enter(root=str(d3), k=1, history=h3) as r1:
            r1[per_key].path.write_text("a")
            with r1[manifest].path.open("a") as mf:
                mf.write('{"k":1}\n')
        with R_mf.enter(root=str(d3), k=2, history=h3) as r2:
            r2[per_key].path.write_text("b")
            with r2[manifest].path.open("a") as mf:
                mf.write('{"k":2}\n')
        doubts = h3.since(r1.receipt).doubts
        assert any(d.port == "manifest" for d in doubts)
        assert not any(d.port == "out" for d in doubts)
        # Because manifest has requires(Exists), it is in _inputs(), so r2 appending
        # to manifest poisons gather() on the completely disjoint per_key port too!
        try:
            h3.gather(R_mf, per_key, [{"root": str(d3), "k": 1}, {"root": str(d3), "k": 2}])
            raise AssertionError("Expected shared manifest input to poison gather(per_key)")
        except ds.UnsettledError as exc:
            assert "manifest" in str(exc)
        try:
            h3.gather(R_mf, manifest, [{"root": str(d3), "k": 1}, {"root": str(d3), "k": 2}])
            raise AssertionError("gather(manifest) should have refused doubted r1")
        except ds.UnsettledError:
            pass
        out.append(
            AttackResult(
                "F1-shared-manifest-per-key",
                "1_fan_out",
                "Shared append-only manifest poisons gather() on disjoint per-key outputs",
                "limitation",
                "since() scopes doubts per port (manifest doubted, out clean), yet gather() checks all _inputs() for _PUTS; because manifest requires(Exists, Writable), run k=2 appending to manifest blocks gather(out) for [k=1, k=2]. Real friction for wikidata-pq _move_part.",
            )
        )

        # 1d. Dynamic key collision: k=1 (int) followed by k="1" (str) -> SILENT WRONG-RUN GATHER!
        d4 = base / "f1d"
        d4.mkdir()
        pk_any = (P(root) / T(t"{ks}.csv")).ensures(File, Exists)
        R_any = ds.Runs(Step(out=pk_any), key=["ks"])
        h4 = ds.History()
        with R_any.enter(root=str(d4), ks=1, history=h4) as ri:
            ri[pk_any].path.write_text("int_one")
        with R_any.enter(root=str(d4), ks="1", history=h4) as rstr:
            rstr[pk_any].path.write_text("str_one")
        whole_int = h4.gather(R_any, pk_any, [{"root": str(d4), "ks": 1}])
        returned_binding = whole_int.outcomes[0].bindings["ks"]
        assert returned_binding == "1" and type(returned_binding) is str
        assert whole_int.receipts[0] is rstr.receipt
        out.append(
            AttackResult(
                "F1-identity-int-vs-str-silent",
                "1_fan_out",
                "_identity + str() check conflates k=1 (int) with k='1' (str) in History.gather",
                "soundness_bug",
                "gather(of=[{'ks': 1}]) silently returns the receipt for run ks='1' (str) because _identity maps both to '1' and line 1127 compares str(1) == str('1').",
            )
        )

        # 1e. Dynamic key collision: k=1 (int) vs k=True (bool) -> false 'not entered'!
        # And k=1.0 (float) vs k="1" (str) -> DISTINCT files on disk, false 'not entered'!
        d5 = base / "f1e"
        d5.mkdir()
        h5 = ds.History()
        with R_any.enter(root=str(d5), ks=1.0, history=h5) as rf:
            rf[pk_any].path.write_text("float_one")
        with R_any.enter(root=str(d5), ks="1", history=h5) as rstr2:
            rstr2[pk_any].path.write_text("str_one")
        assert (d5 / "1.0.csv").exists() and (d5 / "1.csv").exists()
        try:
            h5.gather(R_any, pk_any, [{"root": str(d5), "ks": 1.0}])
            raise AssertionError("Expected false not-entered UnsettledError")
        except ds.UnsettledError as exc:
            assert "not entered" in str(exc) and "ks='1'" in str(exc)
        out.append(
            AttackResult(
                "F1-identity-float-vs-str-overwrites-latest",
                "1_fan_out",
                "_identity overwrites History._latest across distinct files k=1.0 and k='1' (and k=1 vs k=True, k=0 vs k=False)",
                "soundness_bug",
                "Entering ks='1' creates 1.csv (distinct from 1.0.csv) yet overwrites _latest[(R,'1')], causing gather(ks=1.0) to fail claiming '<Run ks=1.0: not entered>'. Same collision occurs for (1, True) and (0, False).",
            )
        )

        # 1f. Multi-port single-run ambiguous glob read-back (two delimiters)
        d6 = base / "f1f"
        a_p, b_p = Param("a"), Param("b")
        amb = (P(root) / "amb" / T(t"k{k}") / T(t"{a_p}_{b_p}.csv")).ensures(File, Exists)
        (d6 / "amb" / "k1").mkdir(parents=True)
        (d6 / "amb" / "k1" / "x_y_z.csv").write_text("pre")
        R_amb = ds.Runs(Step(out=amb), key=["k"], open=["a", "b"])
        assert R_amb.owns("out")
        try:
            with R_amb.enter(root=str(d6), k=1):
                pass
            raise AssertionError("Expected ambiguous pre-existing file to fail seal")
        except PathExistsError:
            pass
        out.append(
            AttackResult(
                "F1-ambiguous-glob-readback",
                "1_fan_out",
                "Pre-existing file with two valid (a,b) readings is still detected as unlisted",
                "defended",
                "e.glob(..., ambiguous=two.append) retains ambiguous paths so _seal refuses x_y_z.csv with PathExistsError.",
            )
        )

    return out


# -- Front 2: Interrupted moves & retries -------------------------------------


def run_front2_retries(ds: Any | None = None) -> list[AttackResult]:
    ds = _ds(ds)
    out: list[AttackResult] = []
    root = Param("root")
    k = Param("k", type=int)
    o = Param("o", type=int)

    with tempfile.TemporaryDirectory() as td:
        base = Path(td)

        # 2a. retry() says apart=True for open makes port without requires(Absent),
        #     yet crashing after writing o=1 refuses retry producing o=2 at exit!
        d1 = base / "f2a"
        (d1 / "k1").mkdir(parents=True)
        port_open = (P(root) / T(t"k{k}") / T(t"{o}.csv")).ensures(File, Exists)
        R_open = ds.Runs(Step(out=port_open), key=["k"], open=["o"])
        assert R_open.retry().apart is True
        try:
            with R_open.enter(root=str(d1), k=1) as r1:
                r1.at(port_open, o=1).path.write_text("half")
                raise RuntimeError("crash before seal")
        except RuntimeError:
            pass
        try:
            with R_open.enter(root=str(d1), k=1) as r2:
                r2.at(port_open, o=2).path.write_text("complete")
            raise AssertionError("Expected PathExistsError on leftover 1.csv")
        except PathExistsError:
            pass
        out.append(
            AttackResult(
                "F2-retry-apart-vs-exit-leftover",
                "2_retries",
                "retry().apart is True even when a crashed open-output attempt blocks retry at exit",
                "limitation",
                "Runs.retry() checks only entry preconditions (requires vs effects), not exit seal completeness; leftover k1/1.csv from attempt 1 causes attempt 2 (producing k1/2.csv) to fail with PathExistsError at exit.",
            )
        )

        # 2b. Crash between rename/unlink/manifest write (simulated _move_part):
        #     sequential retry that renames same files succeeds if it deletes/replaces leftovers;
        #     if retry skips cleanup of orphan renamed file, _seal refuses it.
        d2 = base / "f2b"
        (d2 / "staging").mkdir(parents=True)
        (d2 / "data").mkdir(parents=True)
        (d2 / "data" / "manifest.jsonl").write_text("")
        stg = (P(root) / "staging" / T(t"part_{k}.parquet")).requires(File, Exists, Readable).ensures(Absent)
        dst = (P(root) / "data" / T(t"chunk_{o}.parquet")).ensures(File, Exists)
        mf = (P(root) / "data" / "manifest.jsonl").requires(File, Exists, Writable).ensures(File, Exists)
        R_move = ds.Runs(Step(stg=stg, dst=dst, mf=mf), key=["k"], open=["o"])
        assert not R_move.retry().apart  # flags hazard on stg (delete+exists) and dep on mf
        (d2 / "staging" / "part_1.parquet").write_text("payload")
        h2 = ds.History()
        try:
            with R_move.enter(root=str(d2), k=1, history=h2) as rm1:
                os.replace(rm1[stg].path, rm1.at(dst, o=0).path)
                # Crash before manifest append!
                raise RuntimeError("crash between rename and manifest")
        except RuntimeError:
            pass
        assert rm1.state == "aborted"
        # Retry trying to allocate a fresh number o=1 leaves orphan chunk_0.parquet:
        (d2 / "staging" / "part_1.parquet").write_text("payload")
        with R_move.enter(root=str(d2), k=1, history=h2) as rm2:
            os.replace(rm2[stg].path, rm2.at(dst, o=1).path)
            with rm2[mf].path.open("a") as fh:
                fh.write('{"k":1,"o":1}\n')
        # Note: dst is NOT owned by k (o is open, no k in path), so unsearched!
        assert "dst" in rm2.receipt.unsearched
        try:
            h2.gather(R_move, dst, [{"root": str(d2), "k": 1}])
            raise AssertionError("gather should refuse unsearched dst")
        except ds.UnsettledError:
            pass
        out.append(
            AttackResult(
                "F2-crash-rename-before-manifest-orphan",
                "2_retries",
                "Crash between rename and manifest write leaves unowned orphan undetected unless dst is owned",
                "limitation",
                "retry() rightly flags hazard+dependency (apart=False). Because dst=data/chunk_{o}.parquet lacks key k, it is unsearched: retry seals with chunk_0.parquet still orphaned, and gather() properly refuses it.",
            )
        )

        # 2c. Concurrent retry of the same key is refused by History._start
        d3 = base / "f2c"
        d3.mkdir()
        p3 = (P(root) / T(t"k{k}.csv")).ensures(File, Exists)
        R3 = ds.Runs(Step(out=p3), key=["k"])
        h3 = ds.History()
        try:
            with R3.enter(root=str(d3), k=1, history=h3):
                with R3.enter(root=str(d3), k=1, history=h3):
                    raise AssertionError("Concurrent same-key run should be refused")
        except ds.UnsettledError:
            pass
        out.append(
            AttackResult(
                "F2-concurrent-same-key-retry",
                "2_retries",
                "Concurrent retry of identical (step, key) is refused",
                "defended",
                "History._start raises UnsettledError if the previous run of (step, key) has end=None.",
            )
        )

        # 2d. Retry keeping some files and replacing others (mixed Retained + Produced)
        d4 = base / "f2d"
        (d4 / "k1").mkdir(parents=True)
        (d4 / "k1" / "1.csv").write_text("good_existing")
        old_ts = time.time() - 10
        os.utime(d4 / "k1" / "1.csv", (old_ts, old_ts))
        time.sleep(0.05)
        h4 = ds.History()
        with R_open.enter(root=str(d4), k=1, history=h4) as rk:
            rk.keep(port_open, o=1)
            rk.at(port_open, o=2).path.write_text("new_file")
        by_name = {o_rec.path.name: type(o_rec).__name__ for o_rec in rk.receipt.outcomes}
        assert by_name == {"1.csv": "Retained", "2.csv": "Produced"}
        whole4 = h4.gather(R_open, port_open, [{"root": str(d4), "k": 1}])
        assert len(whole4) == 2
        out.append(
            AttackResult(
                "F2-retry-mixed-keep-replace",
                "2_retries",
                "Retry keeping an old file (Retained) and writing a new one (Produced) gathers cleanly",
                "defended",
                "Receipt records 1.csv as Retained and 2.csv as Produced; gather accepts both.",
            )
        )

        # 2e. Retry with write-only (non-makes) + requires(Exists) (no read/list verb)
        d5 = base / "f2e"
        d5.mkdir()
        (d5 / "m.csv").write_text("original")
        p_wr = (P(root) / "m.csv").requires(File, Exists, Writable).ensures(File, Exists)
        R_wr = ds.Runs(Step(m=p_wr), key=["root"])
        assert R_wr.retry().apart is True
        try:
            with R_wr.enter(root=str(d5)) as rw1:
                rw1[p_wr].path.write_text("")  # truncated mid-run!
                raise RuntimeError("crash")
        except RuntimeError:
            pass
        # Attempt 2 enters cleanly despite m.csv being truncated to 0 bytes!
        with R_wr.enter(root=str(d5)) as rw2:
            assert rw2[p_wr].path.read_text() == ""
            rw2[p_wr].path.write_text("rebuilt")
        out.append(
            AttackResult(
                "F2-retry-write-exists-misses-truncation",
                "2_retries",
                "retry().apart is True for write+requires(Exists) even when attempt 1 truncates the file",
                "limitation",
                "Runs.retry() checks dependency only when read/list is declared in requires, not plain Exists with Writable. Attempt 2 enters and observes the truncated file.",
            )
        )

        # 2f. Retry with partial deletion before crash: retry() flags hazard
        d6 = base / "f2f"
        d6.mkdir()
        (d6 / "a.csv").write_text("src")
        p_del = (P(root) / "a.csv").requires(File, Exists).ensures(Absent)
        p_out = (P(root) / "b.csv").ensures(File, Exists)
        R_del = ds.Runs(Step(a=p_del, b=p_out), key=["root"])
        assert not R_del.retry().apart
        assert any(lnk.kind == "hazard" for lnk in R_del.retry().links)
        try:
            with R_del.enter(root=str(d6)) as rd1:
                rd1[p_del].path.unlink()
                raise RuntimeError("crash after unlink")
        except RuntimeError:
            pass
        try:
            with R_del.enter(root=str(d6)):
                raise AssertionError("Retry after unlink should fail entry")
        except ConditionError:
            pass
        out.append(
            AttackResult(
                "F2-retry-partial-delete-hazard",
                "2_retries",
                "retry() predicts hazard for delete+requires(Exists) matching crashed unlink",
                "defended",
                "retry() reports hazard on ('a', 'a') and retry entry fails with MissingPathError/ConditionError.",
            )
        )

    return out


# -- Front 3: Partial reads & transitive provenance ---------------------------


def run_front3_provenance(ds: Any | None = None) -> list[AttackResult]:
    ds = _ds(ds)
    out: list[AttackResult] = []
    root = Param("root")
    o = Param("o", type=int)

    with tempfile.TemporaryDirectory() as td:
        base = Path(td)

        # 3a. Diamond DAG: mixed full + partial consumer -> gather MUST refuse
        d1 = base / "f3a"
        (d1 / "in").mkdir(parents=True)
        (d1 / "in" / "1.csv").write_text("a")
        (d1 / "in" / "2.csv").write_text("b")
        in_fam = (P(root) / "in" / T(t"{o}.csv")).requires(File, Exists, Readable)
        mid_full = (P(root) / "full.csv").ensures(File, Exists)
        mid_part = (P(root) / "part.csv").ensures(File, Exists)
        final = (P(root) / "final.csv").ensures(File, Exists)
        R_full = ds.Runs(Step(src=in_fam, out=mid_full), key=["root"], open=["o"])
        R_part = ds.Runs(Step(src=in_fam, out=mid_part), key=["root"], open=["o"], partial=["src"])
        R_join = ds.Runs(
            Step(
                a=mid_full.requires(File, Exists, Readable),
                b=mid_part.requires(File, Exists, Readable),
                out=final,
            ),
            key=["root"],
        )
        h1 = ds.History()
        with R_full.enter(root=str(d1), history=h1) as rf:
            rf.at(in_fam, o=1)
            rf.at(in_fam, o=2)
            rf[mid_full].path.write_text("full")
        with R_part.enter(root=str(d1), history=h1) as rp:
            rp.at(in_fam, o=1)
            rp[mid_part].path.write_text("part")
        with R_join.enter(root=str(d1), history=h1) as rj:
            rj[final].path.write_text("joined")
        try:
            h1.gather(R_join, final, [{"root": str(d1)}])
            raise AssertionError("gather should refuse diamond with partial ancestor")
        except ds.UnsettledError:
            pass
        out.append(
            AttackResult(
                "F3-diamond-mixed-full-partial",
                "3_provenance",
                "Diamond consumer reading one full + one partial ancestor is refused by gather",
                "defended",
                "Transitive _origins walk catches partial ancestor even through a clean sealed consumer.",
                trace_id="adv_diamond_partial",
            )
        )

        # 3b. Retained LAUNDERING: partial -> Retained -> consumer passes gather!
        d2 = base / "f3b"
        (d2 / "in").mkdir(parents=True)
        (d2 / "in" / "1.csv").write_text("a")
        mid2 = (P(root) / "mid.csv").ensures(File, Exists)
        out2 = (P(root) / "out.csv").ensures(File, Exists)
        R_p2 = ds.Runs(Step(src=in_fam, out=mid2), key=["root"], open=["o"], partial=["src"])
        R_k2 = ds.Runs(Step(out=mid2), key=["root"])
        R_c2 = ds.Runs(Step(src=mid2.requires(File, Exists, Readable), out=out2), key=["root"])
        h2 = ds.History()
        with R_p2.enter(root=str(d2), history=h2) as rp2:
            rp2.at(in_fam, o=1)
            rp2[mid2].path.write_text("from_partial")
        time.sleep(0.05)
        with R_k2.enter(root=str(d2), history=h2) as rk2:
            rk2.keep(mid2)
        assert type(rk2.receipt.outcomes[0]).__name__ == "Retained"
        with R_c2.enter(root=str(d2), history=h2) as rc2:
            rc2[out2].path.write_text("downstream")
        whole2 = h2.gather(R_c2, out2, [{"root": str(d2)}])
        assert len(whole2) == 1
        out.append(
            AttackResult(
                "F3-retained-launders-partial",
                "3_provenance",
                "Calling keep() on a file made by a partial run resets _origins and lets gather accept consumers",
                "assumption_violation",
                "Documented in semantics.md ('kept file is taken at its word', T7): Retained replaces the prior partial run as last writer, so gather accepts downstream consumers.",
                trace_id="adv_retained_launders_partial",
            )
        )

        # 3c. Retained laundering over ABORTED writer
        d3 = base / "f3c"
        d3.mkdir()
        h3 = ds.History()
        try:
            with R_k2.enter(root=str(d3), history=h3) as rab:
                rab[mid2].path.write_text("ABORTED_GARBAGE")
                raise RuntimeError("crash")
        except RuntimeError:
            pass
        time.sleep(0.05)
        with R_k2.enter(root=str(d3), history=h3) as rkeep:
            rkeep.keep(mid2)
        whole3 = h3.gather(R_k2, mid2, [{"root": str(d3)}])
        assert len(whole3) == 1
        out.append(
            AttackResult(
                "F3-retained-launders-aborted",
                "3_provenance",
                "Calling keep() on a file left by an aborted run satisfies gather()",
                "assumption_violation",
                "Same documented 'taken at its word' rule: _origins skips aborted run rab because rkeep ended later as sealed.",
                trace_id="adv_retained_launders_aborted",
            )
        )

        # 3d. Appending to an existing file on a `makes` port skips `_origins`
        d4 = base / "f3d"
        d4.mkdir()
        h4 = ds.History()
        try:
            with R_k2.enter(root=str(d4), history=h4) as rab2:
                rab2[mid2].path.write_text("CORRUPT_")
                raise RuntimeError("crash")
        except RuntimeError:
            pass
        with R_k2.enter(root=str(d4), history=h4) as rapp:
            with rapp[mid2].path.open("a") as fh:
                fh.write("APPENDED")
        assert type(rapp.receipt.outcomes[0]).__name__ == "Produced"
        whole4 = h4.gather(R_k2, mid2, [{"root": str(d4)}])
        assert len(whole4) == 1 and (d4 / "mid.csv").read_text() == "CORRUPT_APPENDED"
        out.append(
            AttackResult(
                "F3-append-on-makes-port",
                "3_provenance",
                "Appending to an aborted file on a makes port is certified Produced and passes gather",
                "limitation",
                "Documented in data-steps journal §6: _makes=True sets added=False in _origins, and size/mtime delta looks identical to replacement.",
            )
        )

        # 3e. Transitive gather through aborted ancestor refused when not kept
        d5 = base / "f3e"
        d5.mkdir()
        h5 = ds.History()
        try:
            with R_k2.enter(root=str(d5), history=h5) as rab3:
                rab3[mid2].path.write_text("aborted_data")
                raise RuntimeError("crash")
        except RuntimeError:
            pass
        with R_c2.enter(root=str(d5), history=h5) as rc5:
            rc5[out2].path.write_text("built_from_aborted")
        try:
            h5.gather(R_c2, out2, [{"root": str(d5)}])
            raise AssertionError("gather should refuse consumer of aborted writer")
        except ds.UnsettledError:
            pass
        out.append(
            AttackResult(
                "F3-transitive-aborted-ancestor",
                "3_provenance",
                "Consumer reading file left by an aborted run is refused by gather",
                "defended",
                "_origins finds aborted rab3 in loose with end > newest=0 and refuses gather.",
            )
        )

        # 3f. Re-entrant cyclic rests-on DAG terminates without infinite loop
        d6 = base / "f3f"
        d6.mkdir()
        (d6 / "b.csv").write_text("seed")
        pa = (P(root) / "a.csv").ensures(File, Exists)
        pb = (P(root) / "b.csv").ensures(File, Exists)
        R_ab = ds.Runs(Step(src=pb.requires(File, Exists, Readable), out=pa), key=["root"])
        R_ba = ds.Runs(Step(src=pa.requires(File, Exists, Readable), out=pb), key=["root"])
        h6 = ds.History()
        with R_ab.enter(root=str(d6), history=h6) as r1:
            r1[pa].path.write_text("a1")
        with R_ba.enter(root=str(d6), history=h6) as r2:
            r2[pb].path.write_text("b2")
        with R_ab.enter(root=str(d6), history=h6) as r3:
            r3[pa].path.write_text("a3")
        w6 = h6.gather(R_ab, pa, [{"root": str(d6)}])
        assert len(w6) == 1
        out.append(
            AttackResult(
                "F3-reentrant-rests-on-dag",
                "3_provenance",
                "Re-entrant step cycle r1(a)<-r2(b)<-r3(a) terminates cleanly in _origins",
                "defended",
                "end < until strictly orders causal edges and seen set prevents re-traversal loops.",
            )
        )

        # 3g. _only_read == False when step reads a directory and writes a child inside it:
        #     concurrent modifier finishes before sealing -> Observed (not Unverified), gather OK.
        d7 = base / "f3g"
        (d7 / "d").mkdir(parents=True)
        (d7 / "d" / "f.csv").write_text("orig")
        dir_in = (P(root) / "d").requires(Dir, Exists, Listable)
        child_out = (P(root) / "d" / "g.csv").ensures(File, Exists)
        R_dc = ds.Runs(Step(d=dir_in, g=child_out), key=["root"])
        x_wr = (P(root) / "d" / "f.csv").requires(File, Exists, Writable).ensures(File, Exists)
        R_xw = ds.Runs(Step(x=x_wr), key=["root"])
        h7 = ds.History()
        with R_dc.enter(root=str(d7), history=h7) as rdc:
            with R_xw.enter(root=str(d7), history=h7) as rxw:
                rxw[x_wr].path.write_text("MODIFIED_MID_READ")
            rdc[child_out].path.write_text("built")
        d_outcome = next(x for x in rdc.receipt.outcomes if x.port == "d")
        assert type(d_outcome).__name__ == "Observed"
        assert h7.since(rdc.receipt).stands is True
        assert len(h7.gather(R_dc, child_out, [{"root": str(d7)}])) == 1
        out.append(
            AttackResult(
                "F3-only-read-false-concurrent-dir-edit",
                "3_provenance",
                "When _only_read is False (dir input + child output), concurrent sealed edit yields Observed and passes gather",
                "limitation",
                "Matches R2/R7 literally (not-only-read ports only flag Unverified on removal, and rxw ended before rdc.sealing), yet lets rdc read a directory mutated mid-run without warning.",
                trace_id="adv_only_read_false",
            )
        )

        # 3h. Concurrent writer on same file yields Unverified, and gather refuses it
        d8 = base / "f3h"
        d8.mkdir()
        p8 = (P(root) / "f.csv").ensures(File, Exists)
        R_w1 = ds.Runs(Step(out=p8), key=["root"])
        R_w2 = ds.Runs(Step(out=p8), key=["root"])
        h8 = ds.History()
        with R_w1.enter(root=str(d8), history=h8) as rw1:
            with R_w2.enter(root=str(d8), history=h8) as rw2:
                rw2[p8].path.write_text("from_w2")
            rw1[p8].path.write_text("from_w1_longer")
        assert type(rw1.receipt.outcomes[0]).__name__ == "Unverified"
        try:
            h8.gather(R_w1, p8, [{"root": str(d8)}])
            raise AssertionError("gather should refuse Unverified outcome")
        except ds.UnsettledError:
            pass
        out.append(
            AttackResult(
                "F3-concurrent-unverified-gather-refused",
                "3_provenance",
                "Concurrent writer forces Unverified ending and gather refuses the receipt",
                "defended",
                "R2 marks rw1 Unverified when rw2 overlaps; _flaw rejects Unverified during gather().",
                trace_id="adv_concurrent_unverified",
            )
        )

    return out


# -- Front 4: False declarations & stealth writes -----------------------------


def run_front4_stealth(ds: Any | None = None) -> list[AttackResult]:
    ds = _ds(ds)
    out: list[AttackResult] = []
    root = Param("root")
    k = Param("k", type=int)
    o = Param("o", type=int)

    with tempfile.TemporaryDirectory() as td:
        base = Path(td)

        # 4a. Leading // in root: relate(P("//tmp/..."), P("/tmp/...")) == disjoint!
        d1 = base / "f4a"
        d1.mkdir()
        p1 = (P(root) / "x.csv").ensures(File, Exists)
        R1 = ds.Runs(Step(out=p1), key=["root"])
        h1 = ds.History()
        with R1.enter(root=str(d1), history=h1) as ra:
            ra[p1].path.write_text("v1")
        with R1.enter(root="/" + str(d1), history=h1) as rb:
            rb[p1].path.write_text("v2_OVERWRITTEN")
        assert (d1 / "x.csv").read_text() == "v2_OVERWRITTEN"
        assert h1.since(ra.receipt).stands is True
        assert relate(P("//tmp/x/a.csv"), P("/tmp/x/a.csv"), shared=False, builtin_values=True).same == "never"
        assert relate(P("/tmp/x/"), P("/tmp/x"), shared=False, builtin_values=True).same == "always"
        assert relate(P("/tmp//x/a.csv"), P("/tmp/x/a.csv"), shared=False, builtin_values=True).same == "always"
        out.append(
            AttackResult(
                "F4-leading-double-slash-bypass",
                "4_stealth",
                "Leading '//' root bypasses History.since() despite wend.relate normalizing trailing '/' and internal '//'",
                "soundness_bug",
                "On Linux //tmp/... resolves to /tmp/... (same inode). wend.relate normalizes '/tmp/x/' and '/tmp//x/' to match '/tmp/x', yet returns disjoint for '//tmp/x' vs '/tmp/x', so since(ra).stands is falsely True after overwrite.",
            )
        )

        # 4b. `..` lexical aliasing in root
        d2 = base / "f4b"
        (d2 / "sub").mkdir(parents=True)
        h2 = ds.History()
        with R1.enter(root=str(d2), history=h2) as ra2:
            ra2[p1].path.write_text("v1")
        with R1.enter(root=str(d2 / "sub" / ".."), history=h2) as rb2:
            rb2[p1].path.write_text("v2_DOTDOT")
        assert (d2 / "x.csv").read_text() == "v2_DOTDOT"
        assert h2.since(ra2.receipt).stands is True
        out.append(
            AttackResult(
                "F4-dotdot-root-aliasing",
                "4_stealth",
                "root='.../sub/..' overwrites '.../x.csv' while History.since reports stands=True",
                "assumption_violation",
                "Explicitly covered by 'lexical identity' (two spellings are two files), though notable because Open/path bindings reject '..' segments while Param('root') accepts them.",
            )
        )

        # 4c. Hardlink aliasing
        d3 = base / "f4c"
        d3.mkdir()
        (d3 / "real.csv").write_text("orig")
        os.link(d3 / "real.csv", d3 / "alias.csv")
        pr = (P(root) / "real.csv").requires(File, Exists, Readable)
        pa = (P(root) / "alias.csv").requires(File, Exists, Writable).ensures(File, Exists)
        h3 = ds.History()
        with ds.Runs(Step(x=pr), key=["root"]).enter(root=str(d3), history=h3) as hr:
            assert hr[pr].path.read_text() == "orig"
        with ds.Runs(Step(y=pa), key=["root"]).enter(root=str(d3), history=h3) as hw:
            hw[pa].path.write_text("HARDLINK_MUTATED")
        assert (d3 / "real.csv").read_text() == "HARDLINK_MUTATED"
        assert h3.since(hr.receipt).stands is True
        out.append(
            AttackResult(
                "F4-hardlink-aliasing",
                "4_stealth",
                "Write through hardlink alias mutates real.csv while History.since reports stands=True",
                "assumption_violation",
                "Documented assumption: lexical identity does not detect hard links or bind mounts.",
            )
        )

        # 4d. Undeclared rewrite on requires(File, Exists).ensures(File, Exists)
        d4 = base / "f4d"
        d4.mkdir()
        (d4 / "x.csv").write_text("v1")
        p_und = (P(root) / "x.csv").requires(File, Exists).ensures(File, Exists)
        try:
            with ds.Runs(Step(x=p_und), key=["root"]).enter(root=str(d4)) as ru:
                ru[p_und].path.write_text("SILENT_OVERWRITE_LONGER")
            raise AssertionError("Expected ConditionError on undeclared rewrite")
        except ConditionError:
            pass
        out.append(
            AttackResult(
                "F4-undeclared-rewrite-requires-ensures-exists",
                "4_stealth",
                "Undeclared rewrite on requires(Exists).ensures(Exists) is caught at exit",
                "defended",
                "Because _only_read('x') is True, n.before != after triggers ConditionError at _seal().",
            )
        )

        # 4e. Undeclared delete on requires(Creatable) (no ensures(Exists))
        d5 = base / "f4e"
        d5.mkdir()
        (d5 / "y.csv").write_text("precious")
        p_cr = (P(root) / "y.csv").requires(Creatable)
        R_cr = ds.Runs(Step(y=p_cr), key=["root"])
        with R_cr.enter(root=str(d5)) as rcr:
            rcr[p_cr].path.unlink()
        assert not (d5 / "y.csv").exists()
        assert type(rcr.receipt.outcomes[0]).__name__ == "Observed"
        assert rcr.receipt.outcomes[0].change == "removed"
        out.append(
            AttackResult(
                "F4-undeclared-delete-on-creatable",
                "4_stealth",
                "Port with requires(Creatable) and no ensures(Exists) allows deleting an existing file and seals as Observed",
                "limitation",
                "Creatable declares verb 'create' (so _outputs=True) without ensuring Exists; delete is unverified against declared verbs and seals cleanly with Observed(removed).",
            )
        )

        # 4f. Stray .tmp file not matching port pattern is invisible to _seal
        d6 = base / "f4f"
        d6.mkdir()
        (d6 / "a.parquet.tmp").write_text("partial_junk")
        p_pq = (P(root) / T(t"k{k}") / T(t"{o}.parquet")).ensures(File, Exists)
        (d6 / "k1").mkdir()
        (d6 / "k1" / "1.parquet.tmp").write_text("partial_junk")
        with ds.Runs(Step(out=p_pq), key=["k"], open=["o"]).enter(root=str(d6), k=1) as rt:
            rt.at(p_pq, o=1).path.write_text("ok")
        assert len(rt.receipt.all(p_pq)) == 1
        out.append(
            AttackResult(
                "F4-stray-tmp-file",
                "4_stealth",
                "Stray .tmp file inside owned directory does not match *.parquet port and is not flagged",
                "limitation",
                "Owned-family search matches only the port's own PathExpr grammar, not arbitrary sibling files in the directory.",
            )
        )

        # 4g. Directory-as-port in-place overwrite is invisible to directory stat
        d7 = base / "f4g"
        (d7 / "dir").mkdir(parents=True)
        (d7 / "dir" / "inner.csv").write_text("ORIG")
        p_dir = (P(root) / "dir").requires(Dir, Exists, Listable).ensures(Dir, Exists)
        with ds.Runs(Step(d=p_dir), key=["root"]).enter(root=str(d7)) as rdir:
            (d7 / "dir" / "inner.csv").write_text("OVERWRITTEN_IN_PLACE")
        assert type(rdir.receipt.outcomes[0]).__name__ == "Observed"
        out.append(
            AttackResult(
                "F4-dir-port-inner-overwrite",
                "4_stealth",
                "In-place overwrite of a child file inside a Dir port seals cleanly (dir stat unchanged)",
                "limitation",
                "Documented in semantics.md: 'what is written in a directory does not show in it'.",
            )
        )

        # 4h. Broken symlink in directory segment raises IndeterminateError
        d8 = base / "f4h"
        (d8 / "k1").mkdir(parents=True)
        (d8 / "k1" / "dangling").symlink_to(d8 / "k1" / "missing")
        dp = Param("dp")
        p_seg = (P(root) / T(t"k{k}") / T(t"{dp}") / T(t"{o}.csv")).ensures(File, Exists)
        try:
            with ds.Runs(Step(out=p_seg), key=["k"], open=["dp", "o"]).enter(root=str(d8), k=1):
                raise AssertionError("Expected IndeterminateError for dangling symlink in dir segment")
        except IndeterminateError:
            pass
        out.append(
            AttackResult(
                "F4-broken-symlink-dir-segment",
                "4_stealth",
                "Dangling symlink in a searched directory segment raises IndeterminateError",
                "defended",
                "_Link.is_dir() delegates to _LocalStrict.kind(), which refuses broken symlinks.",
            )
        )

        # 4i. Symlink loop inside owned directory does not hang or crash (leaf pattern ignores dir)
        d9 = base / "f4i"
        (d9 / "k1").mkdir(parents=True)
        (d9 / "k1" / "self").symlink_to(d9 / "k1")
        with ds.Runs(Step(out=p_pq), key=["k"], open=["o"]).enter(root=str(d9), k=1) as rl:
            pass
        assert rl.receipt.unsearched == frozenset()
        out.append(
            AttackResult(
                "F4-symlink-loop-leaf",
                "4_stealth",
                "Symlink loop inside owned dir terminates safely for fixed-depth leaf pattern",
                "defended",
                "Fixed-depth glob does not recurse infinitely through self-referential symlinks.",
            )
        )

        # 4j. Empty / no-effect declaration is rejected by Runs.__init__
        try:
            ds.Runs(Step(bare=P(root) / "bare.csv"), key=["root"])
            raise AssertionError("Expected ValueError for bare declaration")
        except ValueError:
            pass
        out.append(
            AttackResult(
                "F4-empty-declaration-rejected",
                "4_stealth",
                "Path declaring no verbs and no requires(Exists) is rejected by Runs.__init__",
                "defended",
                "Raises ValueError explaining the port must declare what a run does there.",
            )
        )

        # 4k. Path traversal '..' in open param rejected by InvalidBindingError
        ps = Param("ps")
        p_trav = (P(root) / T(t"k{k}") / T(t"{ps}") / "x.csv").ensures(File, Exists)
        with ds.Runs(Step(out=p_trav), key=["k"], open=["ps"]).enter(root=str(d9), k=1) as rtr:
            try:
                rtr.at(p_trav, ps="..")
                raise AssertionError("Expected InvalidBindingError for '..'")
            except InvalidBindingError:
                pass
        out.append(
            AttackResult(
                "F4-open-param-dotdot-rejected",
                "4_stealth",
                "Open parameter bound to '..' is rejected by InvalidBindingError",
                "defended",
                "wend path binding rejects '..' and path separators in open segment bindings.",
            )
        )

    return out


# -- Front 5: External mutation, clock/stat & persistence ---------------------


def run_front5_clock_and_env(ds: Any | None = None) -> list[AttackResult]:
    ds = _ds(ds)
    out: list[AttackResult] = []
    root = Param("root")

    with tempfile.TemporaryDirectory() as td:
        base = Path(td)

        # 5a. External mutation between exit checks and gather (closed world violated)
        d1 = base / "f5a"
        d1.mkdir()
        p1 = (P(root) / "out.csv").ensures(File, Exists)
        R1 = ds.Runs(Step(out=p1), key=["root"])
        h1 = ds.History()
        with R1.enter(root=str(d1), history=h1) as r1:
            r1[p1].path.write_text("v1")
        (d1 / "out.csv").write_text("EXTERNAL_EDIT")
        assert h1.since(r1.receipt).stands is True
        out.append(
            AttackResult(
                "F5-external-mutation",
                "5_clock_env",
                "Out-of-band external write after sealing leaves History.since reporting stands=True",
                "assumption_violation",
                "Explicitly documented assumption: 'closed world' (only runs of the History mutate files).",
            )
        )

        # 5b. Backdated mtime after same-size write (ctime still moves -> caught as Unverified!)
        d2 = base / "f5b"
        d2.mkdir()
        f2 = d2 / "out.csv"
        f2.write_text("AAAA")
        old_ts = time.time() - 3600
        os.utime(f2, (old_ts, old_ts))
        time.sleep(0.05)
        with R1.enter(root=str(d2)) as r2:
            r2[p1].path.write_text("BBBB")
            os.utime(f2, (old_ts, old_ts))
        o2 = r2.receipt.outcomes[0]
        assert type(o2).__name__ == "Unverified" and o2.change == "unknown"
        out.append(
            AttackResult(
                "F5-backdated-mtime-caught-by-ctime",
                "5_clock_env",
                "Same-size write with restored mtime is caught by ctime change (Unverified)",
                "defended",
                "R1 detects before[4] != after[4] (ctime alone changed) and marks outcome Unverified.",
            )
        )

        # 5c. Touching mtime WITHOUT writing content fools R1 into Produced
        d3 = base / "f5c"
        d3.mkdir()
        f3 = d3 / "out.csv"
        f3.write_text("ORIGINAL_BYTES")
        os.utime(f3, (old_ts, old_ts))
        time.sleep(0.05)
        with R1.enter(root=str(d3)) as r3:
            os.utime(f3, None)
        o3 = r3.receipt.outcomes[0]
        assert type(o3).__name__ == "Produced" and (d3 / "out.csv").read_text() == "ORIGINAL_BYTES"
        out.append(
            AttackResult(
                "F5-touch-without-write-false-produced",
                "5_clock_env",
                "Calling utime/touch without rewriting content produces a false Produced outcome",
                "assumption_violation",
                "Explicitly documented assumption: 'times not set by hand'.",
            )
        )

        # 5d. Same-tick rewrite in R1 (coarse 1s filesystem clock): deterministic via ref_model R1
        #     When mtime and ctime are whole seconds and ctime >= since - 2s, R1 returns 'unknown' -> Unverified!
        #     If clock lags by > 2s (outside tick), R1 returns 'unchanged' -> falsely Retained!
        t_whole = 10_000_000_000
        assert ds._change(
            (1, 1, 4, t_whole, t_whole),
            (1, 1, 4, t_whole, t_whole),
            t_whole + 1_000_000_000,
        ) == "unknown"
        assert ds._change(
            (1, 1, 4, t_whole, t_whole),
            (1, 1, 4, t_whole, t_whole),
            t_whole + 3_000_000_000,
        ) == "unchanged"
        out.append(
            AttackResult(
                "F5-same-tick-clock-lag",
                "5_clock_env",
                "Within 2s coarse tick, identical stat gives unknown; clock lagging >2s gives unchanged",
                "assumption_violation",
                "Documented assumption: 'clock within a tick' (20ms fine, 2s coarse).",
                trace_id="adv_clock_within_tick",
            )
        )

        # 5e. Inode reuse after unlink+create (if same dev+ino+size+mtime+ctime within tick -> unknown, else changed)
        #     If filesystem clock lags > tick AND inode is reused with same size -> falsely unchanged!
        #     With real OS monotonic ns clock, unlink+create yields different ctime -> caught.
        d5 = base / "f5e"
        d5.mkdir()
        f5 = d5 / "out.csv"
        f5.write_text("AAAA")
        old_ino = f5.stat().st_ino
        os.utime(f5, (old_ts, old_ts))
        with R1.enter(root=str(d5)) as r5:
            f5.unlink()
            f5.write_text("BBBB")
        o5 = r5.receipt.outcomes[0]
        assert type(o5).__name__ == "Produced"
        reused = f5.stat().st_ino == old_ino
        out.append(
            AttackResult(
                "F5-unlink-create-inode-reuse",
                "5_clock_env",
                "Unlink+create (even if inode reused) is detected via mtime/ctime under live clock",
                "defended",
                f"Outcome is Produced (inode_reused={reused}); R1 distinguishes new mtime/ctime even when tmpfs/ext4 reuses the inode.",
            )
        )

        # 5f. FsspecFS MemoryFileSystem cannot prove retention (keep -> Unverified)
        mfs = fsspec.filesystem("memory")
        prefix = f"adv_mem_{id(mfs)}"
        mfs.pipe(f"{prefix}/out.csv", b"hello")
        ffs = FsspecFS(mfs)
        pm = P(f"{prefix}/out.csv").ensures(File, Exists)
        with ds.Runs(Step(out=pm), key=[]).enter(fs=ffs) as rm:
            rm.keep(pm)
        assert type(rm.receipt.outcomes[0]).__name__ == "Unverified"
        out.append(
            AttackResult(
                "F5-fsspec-memory-keep-unverified",
                "5_clock_env",
                "FsspecFS MemoryFileSystem keep() always yields Unverified (no ETag/version_id)",
                "limitation",
                "data_steps._change treats equal store metadata as unknown. See eval_store_and_history.py for ETag evaluation.",
            )
        )

        # 5g. Cross-process / restart History boundary
        h_new = ds.History()
        try:
            h_new.since(r1.receipt)
            raise AssertionError("Expected UnsettledError across separate History instances")
        except ds.UnsettledError:
            pass
        out.append(
            AttackResult(
                "F5-cross-history-restart",
                "5_clock_env",
                "Receipt from a prior History is refused by a fresh History after restart",
                "limitation",
                "History is strictly in-memory per process. See eval_store_and_history.py for durable JSONL evaluation.",
            )
        )

        # 5h. Thread-safety race: concurrent enter/seal of disjoint runs with History._lock
        d8 = base / "f5h"
        d8.mkdir()
        tid = Param("tid", type=int)
        p8 = (P(root) / T(t"t{tid}.csv")).ensures(File, Exists)
        R8 = ds.Runs(Step(out=p8), key=["tid"])
        h8 = ds.History()
        errors: list[BaseException] = []
        receipts: list[Any] = []
        rlock = threading.Lock()

        def worker(i: int) -> None:
            try:
                with R8.enter(root=str(d8), tid=i, history=h8) as rw:
                    rw[p8].path.write_text(f"val{i}")
                with rlock:
                    receipts.append(rw.receipt)
            except BaseException as exc:  # pragma: no cover - failure reporting
                with rlock:
                    errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(12)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert not errors, errors
        assert len(receipts) == 12
        assert all(h8.since(rc).stands for rc in receipts)
        out.append(
            AttackResult(
                "F5-concurrent-disjoint-threads",
                "5_clock_env",
                "12 concurrent threads entering/sealing disjoint typed keys produce 12 standing receipts",
                "defended",
                "History._lock serializes clock ticks; disjoint typed keys incur zero cross-doubts.",
            )
        )

    return out


def run_all_attacks(ds: Any | None = None) -> list[AttackResult]:
    return [
        *run_front1_fan_out(ds),
        *run_front2_retries(ds),
        *run_front3_provenance(ds),
        *run_front4_stealth(ds),
        *run_front5_clock_and_env(ds),
    ]


# -- Minimized semantics.md JSONL traces for Lean 4 trace_checker -------------


def build_adversarial_traces() -> list[dict[str, Any]]:
    """Build minimized, deterministic traces covering key adversarial behaviors.

    Every trace matches ``ref_semantics.md`` and passes ``ref_model.replay()``.
    """
    traces: list[dict[str, Any]] = []
    old = 1_000_000_000
    t_now = 10_000_000_000

    # 1. Empty fan-out: seals cleanly with no outcomes, gathers as [].
    tb = TraceBuilder("adv_empty_fanout")
    tb.enter(
        run=1,
        step="split",
        key="k1",
        ports={
            "src": port_spec(["in/1"], ["read"], needs=True),
            "out": port_spec(["out/k1/1", "out/k1/2"], ["create"], makes=True),
        },
        found={"src": {"in/1": seen_look("i1", 0, old, old)}},
    )
    tb.exit(
        run=1,
        raised=False,
        named=[
            named_entry(
                port="src",
                file="in/1",
                before=seen_look("i1", 0, old, old),
                since=t_now,
                after=seen_look("i1", 0, old, old),
            )
        ],
        listing={"src": ["in/1"], "out": []},
        sealed=True,
        endings=[["src", "in/1", "observed"]],
        unsearched=[],
    )
    tb.since(run=1, doubts=[])
    tb.gather(step="split", port="out", of=["k1"], files=[])
    traces.append(tb.to_dict())

    # 2. Diamond mixed full + partial consumer: gather refuses final.
    tb = TraceBuilder("adv_diamond_partial")
    tb.enter(
        run=1,
        step="full",
        key="k",
        ports={
            "src": port_spec(["in/1", "in/2"], ["read"], needs=True),
            "out": port_spec(["full"], ["create"], makes=True),
        },
        found={
            "src": {
                "in/1": seen_look("i1", 1, old, old),
                "in/2": seen_look("i2", 1, old, old),
            }
        },
    )
    tb.exit(
        run=1,
        raised=False,
        named=[
            named_entry(port="src", file="in/1", before=seen_look("i1", 1, old, old), since=t_now, after=seen_look("i1", 1, old, old)),
            named_entry(port="src", file="in/2", before=seen_look("i2", 1, old, old), since=t_now, after=seen_look("i2", 1, old, old)),
            named_entry(port="out", file="full", before=None, since=t_now, after=seen_look("f1", 4, t_now, t_now)),
        ],
        listing={"src": ["in/1", "in/2"], "out": ["full"]},
        sealed=True,
        endings=[["out", "full", "produced"], ["src", "in/1", "observed"], ["src", "in/2", "observed"]],
        unsearched=[],
    )
    tb.enter(
        run=2,
        step="part",
        key="k",
        ports={
            "src": port_spec(["in/1", "in/2"], ["read"], needs=True, searched=False),
            "out": port_spec(["part"], ["create"], makes=True),
        },
    )
    tb.exit(
        run=2,
        raised=False,
        named=[
            named_entry(port="src", file="in/1", before=seen_look("i1", 1, old, old), since=t_now, after=seen_look("i1", 1, old, old)),
            named_entry(port="out", file="part", before=None, since=t_now, after=seen_look("p1", 4, t_now, t_now)),
        ],
        listing={"out": ["part"]},
        sealed=True,
        endings=[["out", "part", "produced"], ["src", "in/1", "observed"]],
        unsearched=["src"],
    )
    tb.enter(
        run=3,
        step="join",
        key="k",
        ports={
            "a": port_spec(["full"], ["read"], needs=True),
            "b": port_spec(["part"], ["read"], needs=True),
            "out": port_spec(["final"], ["create"], makes=True),
        },
        found={
            "a": {"full": seen_look("f1", 4, t_now, t_now)},
            "b": {"part": seen_look("p1", 4, t_now, t_now)},
        },
    )
    tb.exit(
        run=3,
        raised=False,
        named=[
            named_entry(port="a", file="full", before=seen_look("f1", 4, t_now, t_now), since=t_now + 1000, after=seen_look("f1", 4, t_now, t_now)),
            named_entry(port="b", file="part", before=seen_look("p1", 4, t_now, t_now), since=t_now + 1000, after=seen_look("p1", 4, t_now, t_now)),
            named_entry(port="out", file="final", before=None, since=t_now + 1000, after=seen_look("z1", 6, t_now + 1000, t_now + 1000)),
        ],
        listing={"a": ["full"], "b": ["part"], "out": ["final"]},
        sealed=True,
        endings=[["a", "full", "observed"], ["b", "part", "observed"], ["out", "final", "produced"]],
        unsearched=[],
    )
    tb.gather(step="join", port="out", of=["k"], files=None)
    traces.append(tb.to_dict())

    # 3. Retained laundering over partial ancestor: gather succeeds!
    tb = TraceBuilder("adv_retained_launders_partial")
    tb.enter(
        run=1,
        step="part",
        key="k",
        ports={
            "src": port_spec(["in/1", "in/2"], ["read"], needs=True, searched=False),
            "out": port_spec(["mid"], ["create"], makes=True),
        },
    )
    tb.exit(
        run=1,
        raised=False,
        named=[
            named_entry(port="src", file="in/1", before=seen_look("i1", 1, old, old), since=t_now, after=seen_look("i1", 1, old, old)),
            named_entry(port="out", file="mid", before=None, since=t_now, after=seen_look("m1", 5, old, old)),
        ],
        listing={"out": ["mid"]},
        sealed=True,
        endings=[["out", "mid", "produced"], ["src", "in/1", "observed"]],
        unsearched=["src"],
    )
    tb.enter(
        run=2,
        step="keep",
        key="k",
        ports={"out": port_spec(["mid"], ["create"], makes=True)},
        found={"out": {"mid": seen_look("m1", 5, old, old)}},
    )
    tb.exit(
        run=2,
        raised=False,
        named=[
            named_entry(port="out", file="mid", before=seen_look("m1", 5, old, old), since=t_now, after=seen_look("m1", 5, old, old), keep=True)
        ],
        listing={"out": ["mid"]},
        sealed=True,
        endings=[["out", "mid", "retained"]],
        unsearched=[],
    )
    tb.enter(
        run=3,
        step="consume",
        key="k",
        ports={
            "src": port_spec(["mid"], ["read"], needs=True),
            "out": port_spec(["out"], ["create"], makes=True),
        },
        found={"src": {"mid": seen_look("m1", 5, old, old)}},
    )
    tb.exit(
        run=3,
        raised=False,
        named=[
            named_entry(port="src", file="mid", before=seen_look("m1", 5, old, old), since=t_now, after=seen_look("m1", 5, old, old)),
            named_entry(port="out", file="out", before=None, since=t_now, after=seen_look("o1", 3, t_now, t_now)),
        ],
        listing={"src": ["mid"], "out": ["out"]},
        sealed=True,
        endings=[["out", "out", "produced"], ["src", "mid", "observed"]],
        unsearched=[],
    )
    tb.gather(step="consume", port="out", of=["k"], files=["out"])
    traces.append(tb.to_dict())

    # 4. Retained laundering over aborted writer: gather succeeds!
    tb = TraceBuilder("adv_retained_launders_aborted")
    tb.enter(
        run=1,
        step="make",
        key="k",
        ports={"out": port_spec(["mid"], ["create"], makes=True)},
    )
    tb.exit(
        run=1,
        raised=True,
        named=[named_entry(port="out", file="mid", before=None, since=t_now, after=seen_look("m1", 7, old, old))],
        listing={"out": ["mid"]},
        sealed=False,
    )
    tb.enter(
        run=2,
        step="make",
        key="k",
        ports={"out": port_spec(["mid"], ["create"], makes=True)},
        found={"out": {"mid": seen_look("m1", 7, old, old)}},
    )
    tb.exit(
        run=2,
        raised=False,
        named=[
            named_entry(port="out", file="mid", before=seen_look("m1", 7, old, old), since=t_now, after=seen_look("m1", 7, old, old), keep=True)
        ],
        listing={"out": ["mid"]},
        sealed=True,
        endings=[["out", "mid", "retained"]],
        unsearched=[],
    )
    tb.gather(step="make", port="out", of=["k"], files=["mid"])
    traces.append(tb.to_dict())

    # 5. only_read == False (dir input + child output) with concurrent sealed writer ending before sealing.
    tb = TraceBuilder("adv_only_read_false")
    tb.enter(
        run=1,
        step="dc",
        key="k",
        ports={
            "d": port_spec(["d"], ["list"], needs=True),
            "g": port_spec(["d/g"], ["create"], makes=True),
        },
        found={"d": {"d": seen_look("dir1", 0, old, old)}},
    )
    tb.enter(
        run=2,
        step="xw",
        key="k",
        ports={"x": port_spec(["d/f"], ["write"], needs=True, makes=True)},
        found={"x": {"d/f": seen_look("df1", 4, old, old)}},
    )
    tb.exit(
        run=2,
        raised=False,
        named=[
            named_entry(port="x", file="d/f", before=seen_look("df1", 4, old, old), since=t_now, after=seen_look("df1", 17, t_now, t_now))
        ],
        listing={"x": ["d/f"]},
        sealed=True,
        endings=[["x", "d/f", "produced"]],
        unsearched=[],
    )
    tb.exit(
        run=1,
        raised=False,
        named=[
            named_entry(port="d", file="d", before=seen_look("dir1", 0, old, old), since=t_now, after=seen_look("dir1", 0, t_now, t_now), folder=True),
            named_entry(port="g", file="d/g", before=None, since=t_now, after=seen_look("dg1", 5, t_now, t_now)),
        ],
        listing={"d": ["d"], "g": ["d/g"]},
        sealed=True,
        endings=[["d", "d", "observed"], ["g", "d/g", "produced"]],
        unsearched=[],
    )
    tb.since(run=1, doubts=[])
    tb.gather(step="dc", port="g", of=["k"], files=["d/g"])
    traces.append(tb.to_dict())

    # 6. Coarse-tick clock boundary: within 2s -> unverified; older than 2s -> retained.
    tb = TraceBuilder("adv_clock_within_tick")
    t_coarse = 10_000_000_000
    tb.enter(
        run=1,
        step="make",
        key="a",
        ports={"out": port_spec(["a"], ["create"], makes=True)},
        found={"out": {"a": seen_look("a1", 4, t_coarse, t_coarse)}},
    )
    tb.exit(
        run=1,
        raised=False,
        named=[
            named_entry(
                port="out",
                file="a",
                before=seen_look("a1", 4, t_coarse, t_coarse),
                since=t_coarse + 1_000_000_000,
                after=seen_look("a1", 4, t_coarse, t_coarse),
                keep=True,
            )
        ],
        listing={"out": ["a"]},
        sealed=True,
        endings=[["out", "a", "unverified"]],
        unsearched=[],
    )
    tb.enter(
        run=2,
        step="make",
        key="b",
        ports={"out": port_spec(["b"], ["create"], makes=True)},
        found={"out": {"b": seen_look("b1", 4, t_coarse, t_coarse)}},
    )
    tb.exit(
        run=2,
        raised=False,
        named=[
            named_entry(
                port="out",
                file="b",
                before=seen_look("b1", 4, t_coarse, t_coarse),
                since=t_coarse + 3_000_000_000,
                after=seen_look("b1", 4, t_coarse, t_coarse),
                keep=True,
            )
        ],
        listing={"out": ["b"]},
        sealed=True,
        endings=[["out", "b", "retained"]],
        unsearched=[],
    )
    tb.gather(step="make", port="out", of=["a"], files=None)
    tb.gather(step="make", port="out", of=["b"], files=["b"])
    traces.append(tb.to_dict())

    # 7. Unverified -> gather refuses (contrast with Retained).
    tb = TraceBuilder("adv_concurrent_unverified")
    tb.enter(run=1, step="w", key="a", ports={"out": port_spec(["f"], ["create"], makes=True)})
    tb.enter(run=2, step="w", key="b", ports={"out": port_spec(["f"], ["create"], makes=True)})
    tb.exit(
        run=2,
        raised=False,
        named=[named_entry(port="out", file="f", before=None, since=t_now, after=seen_look("f2", 5, t_now, t_now))],
        listing={"out": ["f"]},
        sealed=True,
        endings=[["out", "f", "unverified"]],
        unsearched=[],
    )
    tb.exit(
        run=1,
        raised=False,
        named=[named_entry(port="out", file="f", before=None, since=t_now, after=seen_look("f1", 3, t_now, t_now))],
        listing={"out": ["f"]},
        sealed=True,
        endings=[["out", "f", "unverified"]],
        unsearched=[],
    )
    tb.gather(step="w", port="out", of=["a"], files=None)
    traces.append(tb.to_dict())

    # 8. Shared open output port left unsearched by colliding key.
    tb = TraceBuilder("adv_shared_open_unsearched")
    tb.enter(
        run=1,
        step="sh",
        key="1",
        ports={"out": port_spec(["s/dup"], ["create"], makes=True, searched=False)},
    )
    tb.exit(
        run=1,
        raised=False,
        named=[named_entry(port="out", file="s/dup", before=None, since=t_now, after=seen_look("s1", 6, t_now, t_now))],
        listing={},
        sealed=True,
        endings=[["out", "s/dup", "produced"]],
        unsearched=["out"],
    )
    tb.enter(
        run=2,
        step="sh",
        key="2",
        ports={"out": port_spec(["s/dup"], ["create"], makes=True, searched=False)},
    )
    tb.exit(
        run=2,
        raised=False,
        named=[named_entry(port="out", file="s/dup", before=seen_look("s1", 6, t_now, t_now), since=t_now, after=seen_look("s2", 6, t_now + 1000, t_now + 1000))],
        listing={},
        sealed=True,
        endings=[["out", "s/dup", "produced"]],
        unsearched=["out"],
    )
    tb.since(run=1, doubts=[["out", 2, "out"]])
    tb.gather(step="sh", port="out", of=["1", "2"], files=None)
    traces.append(tb.to_dict())

    return traces


if __name__ == "__main__":
    results = run_all_attacks()
    counts: dict[str, int] = {}
    for r in results:
        counts[r.classification] = counts.get(r.classification, 0) + 1
        print(f"[{r.classification:20s}] {r.attack_id}: {r.title}")
    print("\nSummary:", counts)

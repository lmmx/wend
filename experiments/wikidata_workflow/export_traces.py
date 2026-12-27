"""Export realistic Wikidata-PQ workflow traces in ``semantics.md`` JSONL format.

Runs real ``wend._experimental.successor`` steps on disk and records every
``enter``, ``exit``, ``since``, and ``gather`` verdict so the Lean 4 checker
(``experiments/semantics_lean`` ``lake exe trace_checker --scoped``) can replay
and cross-verify them independently.

Generate ``wikidata_traces.jsonl`` with::

    uv run --no-sync --python 3.14 python -m experiments.wikidata_workflow.export_traces
"""

from __future__ import annotations

import contextlib
import itertools
import json
import tempfile
import time
from pathlib import Path
from typing import Any

from wend import Absent, Exists, File, P, Param, Readable, Step, T, Writable
from wend._experimental import successor
from wend._experimental.successor import History, Run, Runs, UnsettledError
from wend.errors import ConditionError


HERE = Path(__file__).resolve().parent
OUT_PATH = HERE / "wikidata_traces.jsonl"


def _build_steps(root: Path) -> dict[str, Runs]:
    """Compact symbolic Wikidata-PQ steps matching the 4-stage workflow."""
    chunk = Param("chunk", type=int)
    num = Param("num", type=int)
    tbl = Param("table", choices=("claims", "labels"))
    ext = Param("ext", choices=("parquet", "json"))
    lang = Param("lang", choices=("en", "de"))

    # Stage (a): write_chunk -> routed/{table}/chunk_{chunk}.{ext} + routed/chunk_{chunk}.parquet + tmp
    routed_part = (P(root) / "main" / "data" / "routed" / T(t"chunk_{chunk:d}.parquet")).ensures(File, Exists)
    routed_tbl = (P(root) / "main" / "data" / "routed" / tbl / T(t"chunk_{chunk:d}.{ext}")).ensures(File, Exists)
    routed_tmp = (P(root) / "main" / "data" / "routed" / T(t"chunk_{chunk:d}.tmp")).ensures(Absent)

    # Stage (a2): _move_part -> data/chunk_{num}.parquet + shared append-only data/manifest.jsonl
    taken_part = (P(root) / "main" / "data" / "routed" / T(t"chunk_{chunk:d}.parquet")).requires(File, Exists).ensures(Absent)
    placed_part = (P(root) / "main" / "data" / T(t"chunk_{num:d}.parquet")).ensures(File, Exists)
    manifest = (P(root) / "main" / "data" / "manifest.jsonl").requires(Writable)

    # Stage (b): partition one numbered chunk into per-language partitions
    part_in = (P(root) / "main" / "data" / T(t"chunk_{num:d}.parquet")).requires(File, Exists, Readable)
    part_out = (P(root) / "main" / "partitions" / "labels" / lang / T(t"chunk_{num:d}.parquet")).ensures(File, Exists)

    # Stage (c): compaction with partial read on shared partitions dir
    cmp_src = (P(root) / "main" / "partitions" / "labels" / lang / T(t"chunk_{num:d}.parquet")).requires(
        File, Exists, Readable
    )
    cmp_out = (P(root) / "main" / "compact" / "labels" / lang / T(t"chunks-{chunk:05d}.parquet")).ensures(File, Exists)

    # Stage (d): cross-set labels -> claims_labels gate
    main_lbl_out = (P(root) / "main" / "hub" / "labels" / lang / "part-0-of-1.parquet").ensures(File, Exists)
    sch_lbl_out = (P(root) / "scholar" / "hub" / "labels" / lang / "part-0-of-1.parquet").ensures(File, Exists)
    main_lbl_in = (P(root) / "main" / "hub" / "labels" / lang / "part-0-of-1.parquet").requires(File, Exists, Readable)
    sch_lbl_in = (P(root) / "scholar" / "hub" / "labels" / lang / "part-0-of-1.parquet").requires(File, Exists, Readable)
    cl_out = (P(root) / "main" / "hub" / "claims_labels" / lang / "part-0-of-1.parquet").ensures(File, Exists)

    return {
        "write": Runs(
            Step(part=routed_part, tbl=routed_tbl, tmp=routed_tmp),
            key=["chunk"],
            open=["table", "ext"],
        ),
        "move": Runs(
            Step(taken=taken_part, placed=placed_part, manifest=manifest),
            key=["chunk"],
            open=["num"],
        ),
        "partition": Runs(
            Step(src=part_in, out=part_out),
            key=["num"],
            open=["lang"],
        ),
        "compact": Runs(
            Step(src=cmp_src, out=cmp_out),
            key=["chunk"],
            open=["lang", "num"],
            partial=["src"],
        ),
        "sort_main": Runs(Step(out=main_lbl_out), key=[], open=["lang"]),
        "sort_scholar": Runs(Step(out=sch_lbl_out), key=[], open=["lang"]),
        "claims_labels": Runs(
            Step(main_labels=main_lbl_in, scholar_labels=sch_lbl_in, out=cl_out),
            key=[],
            open=["lang"],
        ),
        # Variant using open-less single-file `placed` for scoped R7 manifest trace
        "move_seq": Runs(
            Step(
                placed=(P(root) / "main" / "data" / T(t"chunk_{chunk:d}.parquet")).ensures(File, Exists),
                manifest=manifest,
            ),
            key=["chunk"],
        ),
        # Retry variant without `taken` for interrupted move where source is already gone
        "move_retry": Runs(
            Step(
                placed=(P(root) / "main" / "data" / T(t"chunk_{chunk:d}.parquet")).ensures(File, Exists),
                manifest=manifest,
            ),
            key=["chunk"],
        ),
    }


class TraceRecorder:
    def __init__(self, root: Path, steps: dict[str, Runs]) -> None:
        self.root = root
        self.steps = steps
        self.zero = time.time_ns()
        self.history = History()
        self.events: list[dict[str, Any]] = []
        self._ids: dict[int, int] = {}
        self._next_id = 1
        self._by_id: dict[int, Run] = {}

    def _rel(self, path: Path) -> str:
        return Path(path).relative_to(self.root).as_posix()

    def _look(self, x: Any) -> Any:
        if not x:
            return x if x is None else []
        dev, ino, size, mtime, ctime = x
        return [f"{dev}:{ino}", size, mtime - self.zero, ctime - self.zero]

    def _key_str(self, runs: Runs, b: dict[str, Any]) -> str:
        return ",".join(str(b[n]) for n in sorted(runs.key))

    def _domain_values(self, param_name: str) -> list[Any]:
        if param_name == "table":
            return ["claims", "labels"]
        if param_name == "ext":
            return ["parquet", "json"]
        if param_name == "lang":
            return ["en", "de"]
        return [0, 1]

    def enter(self, step_name: str, **bindings: Any) -> tuple[Any, Run, int]:
        runs = self.steps[step_name]
        cm = runs.enter(history=self.history, **bindings)
        run = cm.__enter__()
        rid = self._next_id
        self._next_id += 1
        self._ids[id(run)] = rid
        self._by_id[rid] = run

        ports: dict[str, Any] = {}
        for q in runs.step.paths:
            bound = run._bound.paths[q]
            free = sorted(bound.param_names)
            combos = itertools.product(*(self._domain_values(n) for n in free))
            files = [self._rel(bound.render(dict(zip(free, vals)))) for vals in combos]
            ports[q] = {
                "files": files,
                "verbs": sorted(runs._verbs[q]),
                "needs": q in runs._inputs(),
                "makes": runs._makes(q),
                "searched": runs._settled(q) or q in run._searched,
            }
        found = {
            q: {self._rel(f): self._look(x) for f, x in at.items()}
            for q, (_, at) in run._found.items()
        }
        self.events.append(
            {
                "do": "enter",
                "run": rid,
                "step": step_name,
                "key": self._key_str(runs, bindings),
                "ports": ports,
                "found": found,
            }
        )
        return cm, run, rid

    def exit(self, cm: Any, run: Run, rid: int, *, fail: bool = False) -> None:
        exc_info = (RuntimeError, RuntimeError("injected"), None) if fail else (None, None, None)
        with contextlib.suppress(ConditionError, RuntimeError):
            cm.__exit__(*exc_info)
        named = [
            {
                "port": n.port,
                "file": self._rel(f),
                "folder": f.is_dir(),
                "keep": n.keep,
                "before": self._look(n.before),
                "since": n.since - self.zero,
                "after": self._look(successor._look(f, None)),
            }
            for (_, f), n in run._files.items()
        ]
        listing: dict[str, Any] = {}
        for q in run.runs.step.paths:
            if run.runs._settled(q):
                listing[q] = []
            elif q in run._searched:
                listing[q] = sorted(map(self._rel, run._search(q) or ()))
        ev: dict[str, Any] = {
            "do": "exit",
            "run": rid,
            "raised": fail,
            "named": named,
            "listing": listing,
            "sealed": run.state == "sealed",
        }
        if run.state == "sealed":
            ev["endings"] = [
                [o.port, self._rel(o.path), type(o).__name__.lower()]
                for o in run.receipt.outcomes
            ]
            ev["unsearched"] = sorted(run.receipt.unsearched)
        self.events.append(ev)

    def since(self, run: Run, rid: int) -> None:
        st = self.history.since(run.receipt)
        doubts = [[d.port, self._ids[id(d.by)], d.by_port] for d in st.doubts]
        self.events.append({"do": "since", "run": rid, "doubts": doubts})

    def gather(self, step_name: str, port_name: str, of_bindings: list[dict[str, Any]]) -> None:
        runs = self.steps[step_name]
        port_expr = runs.step.paths[port_name]
        keys = [self._key_str(runs, b) for b in of_bindings]
        try:
            whole = self.history.gather(runs, port_expr, of=of_bindings)
            files: list[str] | None = sorted(self._rel(o.path) for o in whole)
        except UnsettledError:
            files = None
        self.events.append(
            {
                "do": "gather",
                "step": step_name,
                "port": port_name,
                "of": keys,
                "files": files,
            }
        )


def _write_file(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _trace_write_and_partition() -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        steps = _build_steps(root)
        rec = TraceRecorder(root, steps)

        cm, r, rid = rec.enter("write", chunk=0)
        _write_file(r[steps["write"].step.paths["part"]].path, b"part0")
        _write_file(r.at(steps["write"].step.paths["tbl"], table="claims", ext="parquet").path, b"claims0")
        _write_file(r.at(steps["write"].step.paths["tbl"], table="labels", ext="parquet").path, b"labels0")
        rec.exit(cm, r, rid)
        rec.since(r, rid)
        rec.gather("write", "tbl", [{"chunk": 0}])

        return {"id": "wd_write_and_check_clean", "events": rec.events}


def _trace_write_stale_tmp_aborts() -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        steps = _build_steps(root)
        rec = TraceRecorder(root, steps)

        cm, r, rid = rec.enter("write", chunk=0)
        _write_file(r[steps["write"].step.paths["part"]].path, b"part0")
        _write_file(r.at(steps["write"].step.paths["tbl"], table="labels", ext="json").path, b"[]")
        # Leftover .tmp file violates ensures(Absent) at exit
        _write_file(root / "main" / "data" / "routed" / "chunk_0.tmp", b"partial")
        rec.exit(cm, r, rid)
        rec.gather("write", "part", [{"chunk": 0}])

        return {"id": "wd_write_stale_tmp_aborts", "events": rec.events}


def _trace_move_retry_retained() -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        steps = _build_steps(root)
        rec = TraceRecorder(root, steps)

        # Seed routed chunk_0
        _write_file(root / "main" / "data" / "routed" / "chunk_0.parquet", b"part0")

        # Attempt 1: moves file, appends manifest, crashes before sealing
        cm1, r1, rid1 = rec.enter("move_retry", chunk=0)
        dst = r1[steps["move_retry"].step.paths["placed"]].path
        dst.parent.mkdir(parents=True, exist_ok=True)
        (root / "main" / "data" / "routed" / "chunk_0.parquet").replace(dst)
        m = r1[steps["move_retry"].step.paths["manifest"]].path
        with m.open("a", encoding="utf-8") as f:
            f.write('{"chunk":0}\n')
        rec.exit(cm1, r1, rid1, fail=True)

        # Wait past sub-second tick (20 ms) so retention sees an older ctime
        time.sleep(0.05)

        # Attempt 2: keeps already-moved file, records manifest, seals with retained
        cm2, r2, rid2 = rec.enter("move_retry", chunk=0)
        r2.keep(steps["move_retry"].step.paths["placed"])
        _ = r2[steps["move_retry"].step.paths["manifest"]]
        rec.exit(cm2, r2, rid2)
        rec.gather("move_retry", "placed", [{"chunk": 0}])

        return {"id": "wd_move_retry_retained", "events": rec.events}


def _trace_shared_manifest_scoped_gather() -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        steps = _build_steps(root)
        rec = TraceRecorder(root, steps)

        for c in (0, 1):
            cm, r, rid = rec.enter("move_seq", chunk=c)
            _write_file(r[steps["move_seq"].step.paths["placed"]].path, f"chunk-{c}".encode())
            m = r[steps["move_seq"].step.paths["manifest"]].path
            m.parent.mkdir(parents=True, exist_ok=True)
            with m.open("a", encoding="utf-8") as f:
                f.write(f'{{"chunk":{c}}}\n')
            rec.exit(cm, r, rid)

        # Scoped R7: disjoint per-key `placed` succeeds, shared `manifest` is refused!
        rec.gather("move_seq", "placed", [{"chunk": 0}, {"chunk": 1}])
        rec.gather("move_seq", "manifest", [{"chunk": 0}, {"chunk": 1}])

        return {"id": "wd_shared_manifest_scoped_gather", "events": rec.events}


def _trace_cross_set_claims_labels_gate() -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        steps = _build_steps(root)
        rec = TraceRecorder(root, steps)

        # Sort main labels
        cm_m, r_m, rid_m = rec.enter("sort_main")
        _write_file(r_m.at(steps["sort_main"].step.paths["out"], lang="en").path, b"main-en")
        rec.exit(cm_m, r_m, rid_m)

        # Before scholar finishes, gather(sort_scholar) must refuse
        rec.gather("sort_scholar", "out", [{}])

        # Sort scholar labels
        cm_s, r_s, rid_s = rec.enter("sort_scholar")
        _write_file(r_s.at(steps["sort_scholar"].step.paths["out"], lang="en").path, b"sch-en")
        rec.exit(cm_s, r_s, rid_s)

        # Now both gather calls succeed and claims_labels seals
        rec.gather("sort_main", "out", [{}])
        rec.gather("sort_scholar", "out", [{}])

        cm_cl, r_cl, rid_cl = rec.enter("claims_labels")
        _ = r_cl.at(steps["claims_labels"].step.paths["main_labels"], lang="en")
        _ = r_cl.at(steps["claims_labels"].step.paths["scholar_labels"], lang="en")
        _write_file(r_cl.at(steps["claims_labels"].step.paths["out"], lang="en").path, b"cl-en")
        rec.exit(cm_cl, r_cl, rid_cl)
        rec.gather("claims_labels", "out", [{}])

        return {"id": "wd_cross_set_claims_labels_gate", "events": rec.events}


def _trace_partial_compact_refused() -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        steps = _build_steps(root)
        rec = TraceRecorder(root, steps)

        _write_file(root / "main" / "partitions" / "labels" / "en" / "chunk_0.parquet", b"p0")
        _write_file(root / "main" / "partitions" / "labels" / "en" / "chunk_1.parquet", b"p1")

        cm, r, rid = rec.enter("compact", chunk=0)
        _ = r.at(steps["compact"].step.paths["src"], lang="en", num=0)
        _write_file(r.at(steps["compact"].step.paths["out"], lang="en").path, b"cmp0")
        rec.exit(cm, r, rid)
        rec.gather("compact", "out", [{"chunk": 0}])

        return {"id": "wd_partial_compact_refused", "events": rec.events}


def build_traces() -> list[dict[str, Any]]:
    return [
        _trace_write_and_partition(),
        _trace_write_stale_tmp_aborts(),
        _trace_move_retry_retained(),
        _trace_shared_manifest_scoped_gather(),
        _trace_cross_set_claims_labels_gate(),
        _trace_partial_compact_refused(),
    ]


def main() -> None:
    traces = build_traces()
    text = "".join(json.dumps(t, separators=(",", ":")) + "\n" for t in traces)
    OUT_PATH.write_text(text, encoding="utf-8")
    print(f"Wrote {len(traces)} traces to {OUT_PATH}")


if __name__ == "__main__":
    main()

"""Realistic benchmarks and complexity pricing for `wend._experimental.step_receipt`.

Measures:
1. Wikidata `write_chunk` (all 9 rerun transitions + JSON fallback + open `.tmp`
   cleanup) across payload sizes and verification modes:
   - `metadata-only` (`hash_contents=False, scan_temps=False, scan_unlisted=False`)
   - `metadata+sha256` (`hash_contents=True, scan_temps=True, scan_unlisted=False`)
   - `metadata+sha256+unlisted` (`hash_contents=True, scan_temps=True, scan_unlisted=True`)
2. NYC Taxi `partition` open-output sealing at 12, 36, 72, and 144 runs (2-3
   spilled pickup months per run plus `.tmp` staging cleanup).
3. Complexity summary contrasting `O(|P_fixed| + |P_open| + |T|)` metadata
   snapshots, `+ O(bytes_written)` SHA-256 hashing, and `+ O(|dir_entries|)`
   closed-listing scans.

Run:
    uv run --no-sync python bench/step_receipt_bench.py
"""

from __future__ import annotations

import itertools
import os
import tempfile
import time
from pathlib import Path
from typing import Any

from wend import Absent, Creatable, Exists, File, P, Param, Readable, T
from wend._experimental.step_receipt import (
    StepSpec,
    begin_step,
    fallback_port,
    fixed_port,
    open_port,
    optional_port,
    temp_port,
)


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.w")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def _wikidata_spec():
    root = Param("root")
    release = Param("release")
    chunk = Param("chunk", type=int)
    built_tables = frozenset({"claims", "entities"})
    term_tables = frozenset({"labels", "descriptions", "aliases", "links"})
    table = Param("table", choices=built_tables | term_tables)
    built_t = Param("built_t", choices=built_tables)
    term_t = Param("term_t", choices=term_tables)
    ext = Param("ext", choices=frozenset({"parquet", "json"}))
    rows = Param("rows", type=int)
    fk = Param("first_kind", choices=frozenset({"Q", "P"}))
    lk = Param("last_kind", choices=frozenset({"Q", "P"}))
    first, last = Param("first", type=int), Param("last", type=int)

    ports: dict[str, Any] = {}
    handles: dict[str, dict[str, Any]] = {}
    for s in ("main", "scholar"):
        data = P(root) / (T(t"{release}") if s == "main" else T(t"{release}-scholar")) / "data"
        routed = data / "routed"
        p_base = (routed / T(t"chunk_{chunk}.parquet")).requires(Creatable)
        c_base = (routed / "claims" / T(t"chunk_{chunk}.parquet")).requires(Creatable)
        c_json = (routed / "claims" / T(t"chunk_{chunk}.json")).requires(Creatable)
        h = {
            "part": optional_port(p_base, made=p_base.ensures(File, Exists), gone=p_base.ensures(Absent)),
            "claims": fallback_port(
                c_base,
                made=c_base.ensures(File, Exists),
                gone=c_base.ensures(Absent),
                fallback=c_json.ensures(File, Exists),
            ),
            "tables": open_port(
                (routed / table / T(t"chunk_{chunk}.{ext}")).requires(Creatable).ensures(File, Exists)
            ),
            "part_tmp": temp_port(routed / T(t"chunk_{chunk}.tmp")),
            "built_tmp": temp_port(routed / built_t / T(t"chunk_{chunk}.tmp")),
            "term_tmp": temp_port(routed / term_t / T(t"chunk_{chunk}.json.tmp")),
            "rowgroups": temp_port(routed / "claims" / T(t"chunk_{chunk}.rowgroups")),
            "refs_tmp": temp_port(
                data.parent / "claims_refs" / T(t"{rows}-{fk}{first}-{lk}{last}.tmp")
            ),
            "refs_out": open_port(
                (data.parent / "claims_refs" / T(t"{rows}-{fk}{first}-{lk}{last}.parquet"))
                .requires(Creatable)
                .ensures(File, Exists)
            ),
        }
        handles[s] = h
        for k, p in h.items():
            ports[f"{s}_{k}"] = p
    return StepSpec(ports), handles


def _run_wikidata_attempt(
    spec: StepSpec,
    handles: dict[str, dict[str, Any]],
    root: Path,
    chunk: int,
    main_mode: str,
    scholar_mode: str,
    payload: bytes,
    *,
    hash_contents: bool,
    scan_temps: bool,
    scan_unlisted: bool,
    tag: str,
) -> float:
    """Return step-receipt overhead (excluding payload write bytes? No, total - io_time)."""
    env = {"root": root, "release": "20260101", "chunk": chunk}
    open_names = ("table", "built_t", "term_t", "ext", "rows", "first_kind", "first", "last_kind", "last")
    t0 = time.perf_counter()
    io_time = 0.0
    with begin_step(
        spec,
        env,
        open=open_names,
        hash_contents=hash_contents,
        scan_temps=scan_temps,
        scan_unlisted=scan_unlisted,
    ) as run:
        for s, mode in (("main", main_mode), ("scholar", scholar_mode)):
            h = handles[s]
            set_dir = root / ("20260101" if s == "main" else "20260101-scholar")
            routed = set_dir / "data" / "routed"
            ti = time.perf_counter()
            routed.mkdir(parents=True, exist_ok=True)
            (set_dir / "claims_refs").mkdir(parents=True, exist_ok=True)
            (routed / f"chunk_{chunk}.parquet").unlink(missing_ok=True)
            for t in ("claims", "entities", "labels", "descriptions", "aliases", "links"):
                for e in ("parquet", "json"):
                    (routed / t / f"chunk_{chunk}.{e}").unlink(missing_ok=True)
            io_time += time.perf_counter() - ti

            if mode == "gone":
                run.resolve(h["part"], "gone")
                run.resolve(h["claims"], "gone")
                continue

            th_part = run.begin_temp(h["part_tmp"])
            th_rg = run.begin_temp(h["rowgroups"])
            th_b = run.begin_temp(h["built_tmp"], built_t="claims")
            th_t = run.begin_temp(h["term_tmp"], term_t="labels")
            th_r = run.begin_temp(h["refs_tmp"], rows=10, first_kind="Q", first=1, last_kind="Q", last=10)
            ent = run.at(h["tables"], table="entities", ext="parquet")
            lbl_j = run.at(h["tables"], table="labels", ext="json")
            ref = run.at(h["refs_out"], rows=10, first_kind="Q", first=1, last_kind="Q", last=10)

            ti = time.perf_counter()
            _write(th_part.path, payload + tag.encode())
            _write(th_rg.path, b"rg")
            _write(th_b.path, payload + b"c")
            _write(th_t.path, b"{}" + tag.encode())
            _write(th_r.path, payload[: max(16, len(payload) // 4)])
            os.replace(th_part.path, routed / f"chunk_{chunk}.parquet")
            if mode == "parquet":
                os.replace(th_b.path, routed / "claims" / f"chunk_{chunk}.parquet")
            else:
                th_b.path.unlink()
                _write(routed / "claims" / f"chunk_{chunk}.json", b'{"fb":true}' + tag.encode())
            _write(ent.path, payload + b"e")
            os.replace(th_t.path, lbl_j.path)
            os.replace(th_r.path, ref.path)
            th_rg.path.unlink()
            io_time += time.perf_counter() - ti

            run.resolve(h["claims"], "made" if mode == "parquet" else "fallback")
            run.resolve(h["part"], "made")
        run.finish()
    total = time.perf_counter() - t0
    return max(0.0, total - io_time)


def bench_wikidata(tmp: Path) -> None:
    print("=== Wikidata write_chunk (9 rerun transitions + 3 JSON fallback transitions) ===")
    spec, handles = _wikidata_spec()
    kinds = {
        "main": ("parquet", "gone"),
        "scholar": ("gone", "parquet"),
        "both": ("parquet", "parquet"),
    }
    modes = [
        ("metadata-only", False, False, False),
        ("metadata+sha256", True, True, False),
        ("metadata+sha256+unlisted", True, True, True),
    ]
    for size_kb in (1, 64, 512):
        payload = b"x" * (size_kb * 1024)
        for label, hc, st, su in modes:
            case_root = tmp / f"wd_{size_kb}_{label}"
            overheads: list[float] = []
            for idx, (k1, k2) in enumerate(itertools.product(kinds, kinds)):
                d = case_root / f"t_{idx}"
                _run_wikidata_attempt(
                    spec, handles, d, 0, *kinds[k1], payload,
                    hash_contents=hc, scan_temps=st, scan_unlisted=su, tag="1",
                )
                oh = _run_wikidata_attempt(
                    spec, handles, d, 0, *kinds[k2], payload,
                    hash_contents=hc, scan_temps=st, scan_unlisted=su, tag="2",
                )
                overheads.append(oh)
            for idx, (m1, m2) in enumerate((("parquet", "json_fallback"), ("json_fallback", "parquet"), ("json_fallback", "gone"))):
                d = case_root / f"fb_{idx}"
                _run_wikidata_attempt(
                    spec, handles, d, 0, m1, "gone", payload,
                    hash_contents=hc, scan_temps=st, scan_unlisted=su, tag="1",
                )
                oh = _run_wikidata_attempt(
                    spec, handles, d, 0, m2, "gone", payload,
                    hash_contents=hc, scan_temps=st, scan_unlisted=su, tag="2",
                )
                overheads.append(oh)
            mean_ms = 1000.0 * sum(overheads) / len(overheads)
            print(f"  payload={size_kb:3d} KiB  mode={label:26s}  receipt_overhead={mean_ms:6.2f} ms/attempt")


def _taxi_spec():
    root = Param("root")
    service = Param("service", choices=frozenset({"green", "yellow"}))
    fy, fm = Param("file_year", type=int), Param("file_month", type=int)
    y, m = Param("year", type=int), Param("month", type=int)
    raw = fixed_port(
        (P(root) / "raw" / service / T(t"{service}_tripdata_{fy:04d}-{fm:02d}.parquet"))
        .requires(File, Exists, Readable)
    )
    out = open_port(
        (P(root) / "trips" / T(t"service={service}") / T(t"year={y:04d}") / T(t"month={m:02d}") / T(t"from-{fy:04d}-{fm:02d}.parquet"))
        .requires(Creatable)
        .ensures(File, Exists)
    )
    tmp = temp_port(
        P(root) / "trips" / T(t"service={service}") / T(t"year={y:04d}") / T(t"month={m:02d}") / T(t"from-{fy:04d}-{fm:02d}.parquet.tmp")
    )
    return StepSpec(src=raw, out=out, tmp=tmp), raw, out, tmp


def bench_taxi(tmp: Path) -> None:
    print("\n=== NYC Taxi partition open-output sealing (2 spilled months/run) ===")
    spec, _raw, out, tmp_p = _taxi_spec()
    payload = b"p" * 4096
    for n_runs in (12, 36, 72, 144):
        for label, hc, st, su in (
            ("metadata-only", False, False, False),
            ("metadata+sha256", True, True, False),
            ("metadata+sha256+unlisted", True, True, True),
        ):
            root = tmp / f"taxi_{n_runs}_{label}"
            overhead = 0.0
            total_outputs = 0
            for i in range(n_runs):
                svc = "green" if i % 2 == 0 else "yellow"
                fy = 2020 + (i // 24)
                fm = 1 + ((i // 2) % 12)
                raw_file = root / "raw" / svc / f"{svc}_tripdata_{fy:04d}-{fm:02d}.parquet"
                _write(raw_file, payload)
                spilled = [(fy, fm), (fy + (1 if fm == 12 else 0), 1 if fm == 12 else fm + 1)]
                env = {"root": root, "service": svc, "file_year": fy, "file_month": fm}
                t0 = time.perf_counter()
                io_t = 0.0
                with begin_step(
                    spec,
                    env,
                    open=["year", "month"],
                    hash_contents=hc,
                    scan_temps=st,
                    scan_unlisted=su,
                ) as run:
                    for py, pm in spilled:
                        tok = run.at(out, year=py, month=pm)
                        th = run.begin_temp(tmp_p, year=py, month=pm)
                        ti = time.perf_counter()
                        _write(th.path, payload)
                        os.replace(th.path, tok.path)
                        io_t += time.perf_counter() - ti
                        total_outputs += 1
                    run.finish()
                overhead += max(0.0, (time.perf_counter() - t0) - io_t)
            per_run_ms = 1000.0 * overhead / n_runs
            per_out_us = 1_000_000.0 * overhead / total_outputs
            print(
                f"  runs={n_runs:3d}  outputs={total_outputs:3d}  mode={label:26s}  "
                f"total={overhead*1000:7.1f} ms  per_run={per_run_ms:5.2f} ms  per_out={per_out_us:6.1f} us"
            )


def main() -> None:
    print("Complexity pricing:")
    print("  metadata-only           : O(|P_fixed| + |P_open| + |T|) stat/lstat calls (linear per step)")
    print("  metadata+sha256         : + O(bytes_read_on_pre_existing + bytes_written_on_post)")
    print("  metadata+sha256+unlisted: + O(|dir_entries|) per open/temp port glob scan")
    print("  note: single-step sealing is O(1) in total pipeline runs N (vs O(N^2) EffectGraph).\n")
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        bench_wikidata(tmp)
        bench_taxi(tmp)


if __name__ == "__main__":
    main()

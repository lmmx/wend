"""Benchmarks and complexity pricing for wend._experimental.resumable_exec.

Run with: uv run --no-sync python bench/resumable_exec_bench.py
"""

from __future__ import annotations

import math
import time

from wend._experimental.resumable_exec import (
    TaxiLayout,
    TaxiMonthSpec,
    WikidataLayout,
    audit_trace,
    check_interleaving_bisimulation,
    interleave_streams,
    make_chunk_spec,
    plan_write_chunk,
    run_exhaustive_taxi_crashes,
    run_exhaustive_wikidata_crashes,
    run_taxi_pipeline,
    run_wikidata_pipeline,
)


def _wikidata_specs(n: int, *, pattern: str = "bmx") -> list:
    return [make_chunk_spec(i, pattern[i % len(pattern)]) for i in range(n)]


def _taxi_specs(months: int) -> list[TaxiMonthSpec]:
    out: list[TaxiMonthSpec] = []
    for idx in range(months):
        y = 2024 + (idx // 12)
        m = (idx % 12) + 1
        spilled: dict[tuple[int, int], bytes] = {(y, m): f"r{idx}".encode()}
        if idx > 0:
            py = 2024 + ((idx - 1) // 12)
            pm = ((idx - 1) % 12) + 1
            spilled[(py, pm)] = f"spill{idx}".encode()
        out.append(TaxiMonthSpec("green", y, m, spilled))
    return out


def bench_wikidata_scaling() -> None:
    layout = WikidataLayout()
    print("=== 1. Wikidata-pq Execution & Exhaustive Crash-Cut Scaling ===")
    print(f"{'N':>4} {'steps':>7} {'run_ms':>9} {'audit_ms':>10} {'cuts':>6} {'crash_ms':>10} {'ms/cut':>8}")
    for n in (2, 4, 8, 16, 32):
        specs = _wikidata_specs(n)
        t0 = time.perf_counter()
        st = run_wikidata_pipeline(layout, specs, protocol="wal_idempotent")
        run_ms = (time.perf_counter() - t0) * 1000
        t1 = time.perf_counter()
        rep = audit_trace(st, manifest_paths=layout.all_manifests(), data_prefixes=layout.data_dirs())
        audit_ms = (time.perf_counter() - t1) * 1000
        assert rep.ok
        if n <= 4:
            changed = [
                make_chunk_spec(i, "bsm"[i % 3], payload_tag=f"r{i}") for i in range(n)
            ]
            t2 = time.perf_counter()
            outs = run_exhaustive_wikidata_crashes(
                layout, specs, changed, protocol="wal_idempotent"
            )
            crash_ms = (time.perf_counter() - t2) * 1000
            assert all(o.holds_residual and o.audit_ok for o in outs)
            cuts_str = str(len(outs))
            cms_str = f"{crash_ms:.1f}"
            per_str = f"{crash_ms / len(outs):.2f}"
        else:
            cuts_str, cms_str, per_str = f"({len(st.trace) + 1})", "-", "-"
        print(
            f"{n:>4} {len(st.trace):>7} {run_ms:>9.2f} {audit_ms:>10.2f}"
            f" {cuts_str:>6} {cms_str:>10} {per_str:>8}"
        )


def bench_protocol_comparison() -> None:
    layout = WikidataLayout()
    init = [make_chunk_spec(0, "b"), make_chunk_spec(1, "m")]
    res = [make_chunk_spec(0, "b"), make_chunk_spec(1, "s")]
    print("\n=== 2. Recovery Protocol Comparison (2 chunks b,m -> b,s; torn manifest=True) ===")
    print(f"{'protocol':<16} {'cuts':>6} {'clean_ok':>9} {'res_ok':>8} {'audit_ok':>9} {'ms':>8}")
    for proto in ("naive", "move_then_log", "wal_idempotent"):
        t0 = time.perf_counter()
        outs = run_exhaustive_wikidata_crashes(
            layout, init, res, protocol=proto, inject_torn_on_manifest=True
        )
        ms = (time.perf_counter() - t0) * 1000
        clean_ok = sum(o.holds_clean for o in outs)
        res_ok = sum(o.holds_residual for o in outs)
        aud_ok = sum(o.audit_ok for o in outs)
        print(f"{proto:<16} {len(outs):>6} {clean_ok:>9} {res_ok:>8} {aud_ok:>9} {ms:>8.1f}")


def bench_interleaving_space() -> None:
    layout = WikidataLayout()
    print("\n=== 3. Parallel WRITE Interleaving Space Pricing ===")
    print(f"{'W':>3} {'k/worker':>9} {'full_multinomial':>22} {'sampled_ok':>12} {'ms':>8}")
    for w in (1, 2, 4, 8):
        streams = {
            f"w{i}": plan_write_chunk(layout, make_chunk_spec(i, "b"), protocol="wal_idempotent")
            for i in range(w)
        }
        k = len(next(iter(streams.values())))
        # Exact multinomial coefficient (W*k)! / (k!)^W (use log10 if huge)
        total_events = w * k
        log10_space = (
            math.lgamma(total_events + 1) - w * math.lgamma(k + 1)
        ) / math.log(10)
        space_str = f"~10^{log10_space:.1f}" if log10_space >= 6 else str(
            math.factorial(total_events) // (math.factorial(k) ** w)
        )
        t0 = time.perf_counter()
        ref = interleave_streams(streams, schedule="sequential", group="par")
        ok_count = 0
        for sched in ("sequential", "round_robin", "reverse", "interleave_pairs"):
            st = interleave_streams(streams, schedule=sched, group="par")
            if audit_trace(st).ok and check_interleaving_bisimulation(st, ref).holds:
                ok_count += 1
        ms = (time.perf_counter() - t0) * 1000
        print(f"{w:>3} {k:>9} {space_str:>22} {ok_count:>9}/4 {ms:>8.2f}")


def bench_taxi_scaling() -> None:
    layout = TaxiLayout()
    print("\n=== 4. NYC Taxi Scaling (parallel-partition -> dynamic-compact -> purge) ===")
    print(
        f"{'months':>6} {'steps':>7} {'run_ms':>9} {'audit_ms':>10}"
        f" {'cuts':>6} {'crash_ms':>10} {'purged_fail':>12}"
    )
    for months in (3, 6, 12, 24, 36):
        specs = _taxi_specs(months)
        t0 = time.perf_counter()
        st = run_taxi_pipeline(layout, specs, protocol="wal_idempotent", purge=False)
        run_ms = (time.perf_counter() - t0) * 1000
        t1 = time.perf_counter()
        rep = audit_trace(st)
        audit_ms = (time.perf_counter() - t1) * 1000
        assert rep.ok
        if months <= 12:
            t2 = time.perf_counter()
            outs = run_exhaustive_taxi_crashes(
                layout, specs, specs, protocol="wal_idempotent", purge=False
            )
            crash_ms = (time.perf_counter() - t2) * 1000
            assert all(o.holds_clean and o.audit_ok for o in outs)
            outs_p = run_exhaustive_taxi_crashes(
                layout, specs, specs, protocol="wal_idempotent", purge=True
            )
            purged_fail = sum(
                1 for o in outs_p if not o.holds_clean and "already purged" in o.reason
            )
            cuts_s, cms_s, pf_s = str(len(outs)), f"{crash_ms:.1f}", str(purged_fail)
        else:
            cuts_s, cms_s, pf_s = f"({len(st.trace) + 1})", "-", "-"
        print(
            f"{months:>6} {len(st.trace):>7} {run_ms:>9.2f} {audit_ms:>10.2f}"
            f" {cuts_s:>6} {cms_s:>10} {pf_s:>12}"
        )


def main() -> None:
    bench_wikidata_scaling()
    bench_protocol_comparison()
    bench_interleaving_space()
    bench_taxi_scaling()


if __name__ == "__main__":
    main()

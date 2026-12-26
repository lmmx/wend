"""Complexity pricing & scaling benchmarks for ``wend._experimental.dep_keys``.

Measures wall-clock cost across NYC Taxi scales (12, 36, 72, 144, 288 runs):
1. ``reported``: per-run ``seal(reconcile=False)`` + ``fan_in`` + ``stage2_for_each``
   (asymptotic O(K_total)).
2. ``barrier_reconcile``: per-run ``seal(reconcile=False)`` + single barrier
   ``assert_fresh`` scan at Stage 2 (asymptotic O(K_total + F)).
3. ``per_run_reconcile``: per-run ``seal(reconcile=True)`` + ``fan_in`` +
   ``stage2_for_each(..., verify_decl=...)`` (exposes the O(N * F) scan cost of
   walking ``scan_root`` once per Stage-1 run!).
4. ``static_EffectGraph``: baseline ``wend.effects.EffectGraph`` construction
   for the same N runs (O(N^2) pairwise comparison; measured up to 144 runs).

Also measures Wikidata ``(table, ext)`` discovery across 16 / 64 / 128 chunks.

Run:
    uv run --no-sync python bench/dep_keys_bench.py
"""

from __future__ import annotations

import tempfile
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from wend import Creatable, Exists, File, Listable, P, Param, Readable, Step, T
from wend._experimental.dep_keys import (
    FamilyDecl,
    KeyToken,
    Pack,
    fan_in,
    open_fan_out,
    stage2_for_each,
)
from wend.effects import EffectGraph


YM = tuple[int, int]
TE = tuple[str, str]

lake_p = Param("lake")
service_p = Param("service", choices={"green", "yellow"})
file_year_p = Param("file_year", type=int)
file_month_p = Param("file_month", type=int, choices=set(range(1, 13)))
year_p = Param("year", type=int)
month_p = Param("month", type=int, choices=set(range(1, 13)))

RAW_EXPR = (
    P(lake_p)
    / "raw"
    / service_p
    / T(t"{service_p}_tripdata_{file_year_p:04d}-{file_month_p:02d}.parquet")
).requires(File, Exists, Readable)

MONTH_DIR_EXPR = (
    P(lake_p)
    / "trips"
    / T(t"service={service_p}")
    / T(t"year={year_p:04d}")
    / T(t"month={month_p:02d}")
).requires(Listable)

TRIPS_EXPR = (
    P(lake_p)
    / "trips"
    / T(t"service={service_p}")
    / T(t"year={year_p:04d}")
    / T(t"month={month_p:02d}")
    / T(t"from-{file_year_p:04d}-{file_month_p:02d}.parquet")
).requires(Creatable).ensures(File, Exists)

MONTHLY_EXPR = (
    P(lake_p)
    / "monthly"
    / service_p
    / T(t"{year_p:04d}-{month_p:02d}.parquet")
).requires(Creatable).ensures(File, Exists)

SERVICE_TRIPS_ROOT = P(lake_p) / "trips" / T(t"service={service_p}")
SERVICE_MONTHLY_ROOT = P(lake_p) / "monthly" / service_p


def enc_ym(k: YM) -> Mapping[str, Any]:
    return {"year": k[0], "month": k[1]}


def dec_ym(b: Mapping[str, Any]) -> YM:
    return (int(b["year"]), int(b["month"]))


def taxi_months(n_months: int) -> list[YM]:
    return [(2020 + i // 12, (i % 12) + 1) for i in range(n_months)]


def prev_month(ym: YM) -> YM:
    y, m = ym
    return (y - 1, 12) if m == 1 else (y, m - 1)


def _taxi_decls() -> tuple[
    FamilyDecl[YM, Any, Any, Any],
    FamilyDecl[YM, Any, Any, Any],
    FamilyDecl[YM, Any, Any, Any],
]:
    trips = FamilyDecl(
        expr=TRIPS_EXPR,
        open_params=("year", "month"),
        encode=enc_ym,
        decode=dec_ym,
        scan_root=SERVICE_TRIPS_ROOT,
        sibling_expr=TRIPS_EXPR,
        allow_empty=True,
        name="taxi.trips",
    )
    mdir = FamilyDecl(
        expr=MONTH_DIR_EXPR,
        open_params=("year", "month"),
        encode=enc_ym,
        decode=dec_ym,
        scan_root=SERVICE_TRIPS_ROOT,
        sibling_expr=TRIPS_EXPR,
        allow_empty=True,
        name="taxi.month_dir",
    )
    monthly = FamilyDecl(
        expr=MONTHLY_EXPR,
        open_params=("year", "month"),
        encode=enc_ym,
        decode=dec_ym,
        scan_root=SERVICE_MONTHLY_ROOT,
        allow_empty=True,
        name="taxi.monthly",
    )
    return trips, mdir, monthly


def bench_taxi(n_runs: int, mode: str) -> tuple[float, int, int]:
    """Run N taxi partition+compact jobs under ``mode``.

    ``n_runs`` counts total raw-file runs across 2 services (each service runs
    ``n_runs // 2`` months; every 4th month is empty; every other spills 1 trip
    into the previous month).
    """
    services = ("green", "yellow")
    per_service = n_runs // 2
    months = taxi_months(per_service)
    trips_decl, mdir_decl, monthly_decl = _taxi_decls()
    reconcile_s1 = mode == "per_run_reconcile"
    reconcile_s2 = mode in ("per_run_reconcile", "barrier_reconcile")
    verify_s2 = mode in ("per_run_reconcile", "barrier_reconcile")

    t0 = time.perf_counter()
    total_emitted = 0
    total_compacted = 0
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for s in services:
            packs: list[Pack[YM, Any, Any]] = []
            for idx, (fy, fm) in enumerate(months):
                env = {"lake": root, "service": s, "file_year": fy, "file_month": fm}
                fan = open_fan_out(trips_decl, env)
                if idx % 4 == 3:
                    keys: list[YM] = []
                elif idx % 2 == 1:
                    keys = [prev_month((fy, fm)), (fy, fm)]
                else:
                    keys = [(fy, fm)]
                for ym in keys:
                    chk = fan.emit(ym)
                    chk.path.parent.mkdir(parents=True, exist_ok=True)
                    chk.path.write_bytes(b"ok")
                    total_emitted += 1
                packs.append(fan.seal(reconcile=reconcile_s1))

            barrier = fan_in(packs, require_reconciled=reconcile_s1)

            def _compact(_tok: KeyToken[YM], chk: Any) -> None:
                nonlocal total_compacted
                chk.path.parent.mkdir(parents=True, exist_ok=True)
                chk.path.write_bytes(b"c")
                total_compacted += 1

            stage2_for_each(
                barrier,
                monthly_decl,
                {"lake": root, "service": s},
                _compact,
                reconcile=reconcile_s2,
                verify_decl=mdir_decl if verify_s2 else None,
                verify_env={"lake": root, "service": s} if verify_s2 else None,
            )
    elapsed = time.perf_counter() - t0
    return elapsed, total_emitted, total_compacted


def bench_effect_graph(n_runs: int) -> float:
    """Measure static ``wend.effects.EffectGraph`` construction for N taxi runs
    (matching taxi-demo's 3 steps per (service, month) pair: N = 3*2*M)."""
    services = ("green", "yellow")
    # Match total steps = n_runs (partition + compact + purge per month-service)
    n_ms = max(1, n_runs // 3)
    per_service = max(1, n_ms // len(services))
    months = taxi_months(per_service)
    partition = Step(src=RAW_EXPR, out=TRIPS_EXPR)
    compact = Step(src=MONTH_DIR_EXPR, out=MONTHLY_EXPR)
    purge = Step(old=RAW_EXPR.ensures())
    runs: dict[str, Step] = {}
    root = "/lake"
    for s in services:
        for y, m in months:
            at = f"{s} {y}-{m:02d}"
            src_env = {"lake": root, "service": s, "file_year": y, "file_month": m}
            runs[f"partition {at}"] = partition.bind(src_env)
            runs[f"compact {at}"] = compact.bind(
                {"lake": root, "service": s, "year": y, "month": m}
            )
            runs[f"purge {at}"] = purge.bind(src_env)
    t0 = time.perf_counter()
    EffectGraph(runs, shared=False, existing=[root])
    return time.perf_counter() - t0


def bench_wikidata(n_chunks: int, *, reconcile: bool) -> tuple[float, int]:
    wd_root = Param("root")
    wd_chunk = Param("chunk", type=int)
    wd_table = Param("table", choices={"claims", "entities", "labels", "descriptions", "aliases", "links"})
    wd_ext = Param("ext", choices={"parquet", "json"})
    expr = (P(wd_root) / "routed" / wd_table / T(t"chunk_{wd_chunk}.{wd_ext}")).requires(Creatable).ensures(File, Exists)
    decl = FamilyDecl(
        expr=expr,
        open_params=("table", "ext"),
        encode=lambda k: {"table": k[0], "ext": k[1]},
        decode=lambda b: (str(b["table"]), str(b["ext"])),
        scan_root=None,
        allow_empty=True,
        name="wd.routed",
    )
    sample_sets = [
        [("claims", "parquet"), ("labels", "json"), ("labels", "parquet")],
        [("entities", "parquet"), ("descriptions", "json")],
        [("claims", "parquet"), ("aliases", "json"), ("aliases", "parquet"), ("links", "json")],
    ]
    t0 = time.perf_counter()
    total = 0
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for c in range(n_chunks):
            fan = open_fan_out(decl, {"root": root, "chunk": c})
            for te in sample_sets[c % len(sample_sets)]:
                chk = fan.emit(te)
                chk.path.parent.mkdir(parents=True, exist_ok=True)
                chk.path.write_bytes(b"w")
                total += 1
            fan.seal(reconcile=reconcile)
    return time.perf_counter() - t0, total


def main() -> None:
    print("=== NYC Taxi Dynamic Fan-Out -> Fan-In Scaling ===")
    print(f"{'runs':>6}  {'reported(s)':>11}  {'barrier_rec(s)':>14}  {'per_run_rec(s)':>14}  {'emitted':>7}  {'compacted':>9}")
    for n in (12, 36, 72, 144, 288):
        t_rep, e1, c1 = bench_taxi(n, "reported")
        t_bar, _, _ = bench_taxi(n, "barrier_reconcile")
        t_per, _, _ = bench_taxi(n, "per_run_reconcile") if n <= 144 else (float("nan"), 0, 0)
        per_str = f"{t_per:14.4f}" if n <= 144 else f"{'(skipped)':>14}"
        print(f"{n:6d}  {t_rep:11.4f}  {t_bar:14.4f}  {per_str}  {e1:7d}  {c1:9d}")

    print("\n=== Baseline EffectGraph Construction (pairwise O(N^2)) ===")
    print(f"{'steps':>6}  {'EffectGraph(s)':>14}")
    for n in (36, 72, 144):
        print(f"{n:6d}  {bench_effect_graph(n):14.4f}")

    print("\n=== Wikidata Dynamic (table, ext) Discovery ===")
    print(f"{'chunks':>6}  {'reported(s)':>11}  {'reconciled(s)':>13}  {'files':>6}")
    for c in (16, 64, 128):
        t_r, files = bench_wikidata(c, reconcile=False)
        t_c, _ = bench_wikidata(c, reconcile=True)
        print(f"{c:6d}  {t_r:11.4f}  {t_c:13.4f}  {files:6d}")


if __name__ == "__main__":
    main()

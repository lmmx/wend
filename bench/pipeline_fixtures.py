"""Benchmark of 15 realistic multi-stage pipeline fixtures.

Run with: uv run --no-sync python bench/pipeline_fixtures.py [--builtin] [--json]

Covers the eight pipelines from `bench/effects_corpus.py`, a `wikidata-pq`
`WRITE`/`COLLECT`/`KEEP` pipeline, NYC taxi analytics, ML training with a
dominating run-directory initializer, ETL staging, CI build/clean (with and
without an intervening cleaner), versioned symlink-staging release, and a
case-folding / Windows-compatibility publishing pipeline.

For each fixture, reports link counts by certainty, `via="parent"` conflicts
before and after `refine_parent_conflicts`, runtime in milliseconds, and
`platform_audit` findings under both `"case_insensitive"` and `"windows"`.
"""

from __future__ import annotations

import collections
import dataclasses
import json
import pathlib
import sys
import time


sys.path.insert(0, str(pathlib.Path(__file__).parent.parent / "examples"))
import pipeline_effects as ex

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
from wend._experimental.pipeline_precision import (
    platform_audit,
    refine_parent_conflicts,
)
from wend.effects import EffectGraph


def reads(e):
    return e.requires(File, Exists, Readable)


def makes(e):
    return e.requires(Absent, Creatable).ensures(File, Exists)


def writes(e):
    return e.requires(Writable).ensures(File, Exists)


@dataclasses.dataclass(frozen=True)
class Fixture:
    name: str
    description: str
    steps: dict[str, Step]
    existing: tuple = ()
    shared: bool = True
    default_builtin: bool = False


def build_fixtures() -> list[Fixture]:
    root = Param("root")
    day = Param("day", type=str)
    year = Param("year", type=int)
    month = Param("month", type=int)
    run = Param("run", type=str)
    step = Param("step", type=int)
    split = Param("split", choices={"train", "valid"})
    idx = Param("idx", type=int)
    job = Param("job", type=str)
    name = Param("name", type=str)
    mod = Param("mod", type=str)
    release = Param("release", type=str)
    chunk = Param("chunk", type=int)
    table = Segment(
        "table",
        choices=("claims", "entities", "labels", "descriptions", "aliases", "links"),
    )
    key = Segment("key", type=str)
    ver = Param("ver", type=str)

    R = P(root)
    fixtures: list[Fixture] = []

    # 1. example (from effects_corpus)
    fixtures.append(
        Fixture(
            "example",
            "Seven-step ML example with stats/featurise sharing features/",
            dict(ex.steps),
            existing=(R,),
        )
    )

    # 2. partitions
    part = R / "data" / T(t"{year:04d}") / T(t"{month:02d}")
    fixtures.append(
        Fixture(
            "partitions",
            "Date-partitioned parquet compacted by month and pruned",
            {
                "land": Step(o=makes(part / T(t"{day}.parquet"))),
                "compact": Step(
                    i=part.requires(Listable),
                    o=makes(R / "data" / T(t"{year:04d}") / T(t"{month:02d}.parquet")),
                ),
                "prune": Step(
                    o=(part / T(t"{day}.parquet")).requires(Exists).ensures(Absent)
                ),
                "index": Step(
                    i=reads(R / "data" / T(t"{year:04d}") / T(t"{month:02d}.parquet")),
                    o=writes(R / "index.json"),
                ),
            },
            existing=(R,),
        )
    )

    # 3. checkpoints
    ck = P(run) / "ckpt"
    fixtures.append(
        Fixture(
            "checkpoints",
            "Training checkpoints evaluated, selected, and garbage-collected",
            {
                "train": Step(
                    o=makes(ck / T(t"{step:06d}.pt")),
                    log=writes(P(run) / "logs" / T(t"{step}.json")),
                ),
                "eval": Step(
                    i=reads(ck / T(t"{step:06d}.pt")),
                    o=makes(P(run) / "eval" / T(t"{step}.json")),
                ),
                "select": Step(
                    i=(P(run) / "eval").requires(Listable),
                    o=writes(P(run) / "best.pt"),
                ),
                "gc": Step(
                    o=(ck / T(t"{step:06d}.pt")).requires(Exists).ensures(Absent)
                ),
            },
        )
    )

    # 4. build
    fixtures.append(
        Fixture(
            "build",
            "Compile, package, and clean build artifacts",
            {
                "compile": Step(
                    i=reads(P("src") / T(t"{mod}.py")),
                    o=writes(P("build") / T(t"{mod}.pyc")),
                ),
                "package": Step(
                    i=P("build").requires(Listable),
                    o=makes(P("dist") / T(t"{name}.whl")),
                ),
                "clean": Step(o=P("build").requires(Exists).ensures(Absent)),
            },
        )
    )

    # 5. renames
    raw = R / "raw" / T(t"{day}.csv")
    fixtures.append(
        Fixture(
            "renames",
            "Outputs named after input by changed suffix and stem",
            {
                "convert": Step(i=reads(raw), o=makes(raw.with_suffix(".parquet"))),
                "meta": Step(i=reads(raw), o=makes(raw.with_suffix(".meta.json"))),
                "stats": Step(i=reads(raw), o=writes(raw.with_stem("summary"))),
                "check": Step(
                    i=reads(raw.with_suffix(".parquet")), o=makes(raw.with_name("ok"))
                ),
            },
            existing=(R,),
        )
    )

    # 6. shards
    fixtures.append(
        Fixture(
            "shards",
            "Split shard directories and sibling JSON manifests",
            {
                "shard": Step(
                    o=makes(R / "shards" / T(t"{split}") / T(t"{idx:05d}.tar"))
                ),
                "manifest": Step(
                    i=(R / "shards" / T(t"{split}")).requires(Listable),
                    o=writes(R / "shards" / T(t"{split}.json")),
                ),
                "verify": Step(i=reads(R / "shards" / T(t"{split}.json"))),
            },
            existing=(R,),
        )
    )

    # 7. publish
    fixtures.append(
        Fixture(
            "publish",
            "Scratch work published to out/ and tidied",
            {
                "work": Step(o=makes(R / "tmp" / T(t"{job}") / T(t"{name}"))),
                "publish": Step(
                    i=reads(R / "tmp" / T(t"{job}") / T(t"{name}")),
                    o=makes(R / "out" / T(t"{name}")),
                ),
                "tidy": Step(
                    o=(R / "tmp" / T(t"{job}")).requires(Exists).ensures(Absent)
                ),
                "serve": Step(i=(R / "out").requires(Listable)),
            },
            existing=(R,),
        )
    )

    # 8. subpaths
    fixtures.append(
        Fixture(
            "subpaths",
            "Mirror synced, scanned, and dropped via SubPaths",
            {
                "sync": Step(o=writes(R / "mirror" / SubPath("rel"))),
                "scan": Step(i=reads(R / "mirror" / SubPath("rel"))),
                "drop": Step(
                    o=(R / "mirror" / SubPath("old")).requires(Exists).ensures(Absent)
                ),
            },
            existing=(R,),
        )
    )

    # 9. wikidata-pq WRITE / COLLECT / KEEP
    wd_data = R / T(t"{release}") / "data"
    fixtures.append(
        Fixture(
            "wikidata_pq",
            "wikidata-pq WRITE/COLLECT/KEEP over tables and manifest.jsonl",
            {
                "write_table": Step(
                    o=makes(wd_data / "routed" / table / T(t"chunk_{chunk}.parquet"))
                ),
                "collect_table": Step(
                    src=reads(wd_data / "routed" / table / T(t"chunk_{chunk}.parquet")),
                    dst=makes(wd_data / table / T(t"chunk_{chunk}.parquet")),
                ),
                "collect_manifest": Step(
                    m=makes(wd_data / "manifest.jsonl"),
                    log=writes(wd_data / "manifest.split.jsonl"),
                ),
                "keep_hub": Step(
                    src=reads(wd_data / "manifest.jsonl"),
                    hub=makes(R / "hub" / key / T(t"{name}.parquet")),
                ),
            },
            existing=(wd_data,),
            default_builtin=True,
        )
    )

    # 10. NYC taxi analytics (dominated curated/ directory via external sentinel)
    curated = R / "curated"
    taxi_raw = R / "landing" / T(t"yellow_{year:04d}-{month:02d}.parquet")
    taxi_ready = R / "state" / "curated.ready"
    fixtures.append(
        Fixture(
            "nyc_taxi",
            "NYC taxi ingest -> init_curated -> parallel agg/zones -> report",
            {
                "ingest": Step(o=makes(taxi_raw)),
                "init_curated": Step(
                    src=reads(taxi_raw),
                    d=curated.requires(Creatable).ensures(Dir, Exists),
                    sentinel=makes(taxi_ready),
                ),
                "agg_monthly": Step(
                    ready=reads(taxi_ready),
                    o=makes(curated / T(t"monthly_{year:04d}_{month:02d}.parquet")),
                ),
                "agg_zones": Step(
                    ready=reads(taxi_ready),
                    o=makes(curated / "zones_summary.parquet"),
                ),
                "report": Step(
                    m=reads(curated / T(t"monthly_{year:04d}_{month:02d}.parquet")),
                    z=reads(curated / "zones_summary.parquet"),
                    o=makes(R / "reports" / T(t"taxi_{year:04d}_{month:02d}.html")),
                ),
            },
            existing=(R,),
        )
    )

    # 11. ML training with dominating run initializer (external sentinel)
    run_dir = R / "runs" / T(t"{run}")
    run_ready = R / "state" / T(t"{run}.init")
    fixtures.append(
        Fixture(
            "ml_training",
            "ML pipeline: init_run dominates parallel features/config/vocab writers",
            {
                "init_run": Step(
                    d=run_dir.ensures(Dir, Exists),
                    sentinel=makes(run_ready),
                ),
                "dump_features": Step(
                    m=reads(run_ready),
                    o=makes(run_dir / "features.parquet"),
                ),
                "dump_config": Step(
                    m=reads(run_ready),
                    o=makes(run_dir / "config.yaml"),
                ),
                "dump_vocab": Step(
                    m=reads(run_ready),
                    o=makes(run_dir / "vocab.txt"),
                ),
                "train": Step(
                    f=reads(run_dir / "features.parquet"),
                    c=reads(run_dir / "config.yaml"),
                    v=reads(run_dir / "vocab.txt"),
                    ckpt=makes(run_dir / "model.pt"),
                ),
                "export": Step(
                    ckpt=reads(run_dir / "model.pt"),
                    o=makes(R / "models" / T(t"{run}.onnx")),
                ),
            },
            existing=(R,),
        )
    )

    # 12. ETL staging (parallel extractors under staging/ dominated by stage_init)
    staging = R / "staging"
    stage_token = R / "state" / "staging.ok"
    fixtures.append(
        Fixture(
            "etl_staging",
            "ETL staging with stage_init establishing staging/ before parallel extracts",
            {
                "stage_init": Step(
                    d=staging.ensures(Dir, Exists),
                    token=makes(stage_token),
                ),
                "extract_orders": Step(
                    s=reads(stage_token),
                    o=makes(staging / "orders.csv"),
                ),
                "extract_users": Step(
                    s=reads(stage_token),
                    o=makes(staging / "users.csv"),
                ),
                "extract_events": Step(
                    s=reads(stage_token),
                    o=makes(staging / "events.csv"),
                ),
                "load": Step(
                    o1=reads(staging / "orders.csv"),
                    o2=reads(staging / "users.csv"),
                    o3=reads(staging / "events.csv"),
                    out=makes(R / "warehouse" / T(t"{day}.parquet")),
                ),
                "wipe_staging": Step(
                    done=reads(R / "warehouse" / T(t"{day}.parquet")),
                    gone=staging.requires(Exists).ensures(Absent),
                ),
            },
            existing=(R,),
        )
    )

    # 13. CI build/clean (parallel writers under artifacts/ dominated by prep)
    art = P("artifacts")
    prep_ok = P("state") / "prep.ok"
    fixtures.append(
        Fixture(
            "ci_build_clean",
            "CI build: prep dominates parallel compilers before bundle/clean",
            {
                "prep": Step(
                    d=art.ensures(Dir, Exists),
                    token=makes(prep_ok),
                ),
                "compile_py": Step(
                    s=reads(prep_ok),
                    o=makes(art / "wheel.whl"),
                ),
                "compile_rs": Step(
                    s=reads(prep_ok),
                    o=makes(art / "ext.so"),
                ),
                "build_docs": Step(
                    s=reads(prep_ok),
                    o=makes(art / "docs.tar.gz"),
                ),
                "bundle": Step(
                    w=reads(art / "wheel.whl"),
                    e=reads(art / "ext.so"),
                    d=reads(art / "docs.tar.gz"),
                    o=makes(P("release") / "bundle.tar.gz"),
                ),
                "clean": Step(
                    b=reads(P("release") / "bundle.tar.gz"),
                    gone=art.requires(Exists).ensures(Absent),
                ),
            },
        )
    )

    # 14. CI build with an intervening deleter (refiner MUST keep parent conflicts)
    fixtures.append(
        Fixture(
            "ci_build_reset",
            "CI build with an intervening reset step that may delete artifacts/",
            {
                "prep": Step(
                    d=art.ensures(Dir, Exists),
                    token=makes(prep_ok),
                ),
                "maybe_reset": Step(
                    s=reads(prep_ok),
                    gone=art.ensures(Absent),
                    after=makes(P("state") / "reset.ok"),
                ),
                "compile_py": Step(
                    s=reads(P("state") / "reset.ok"),
                    o=makes(art / "wheel.whl"),
                ),
                "compile_rs": Step(
                    s=reads(P("state") / "reset.ok"),
                    o=makes(art / "ext.so"),
                ),
            },
        )
    )

    # 15. symlink-staging release
    rel_dir = R / "releases" / T(t"{ver}")
    rel_ready = R / "state" / T(t"{ver}.staged")
    fixtures.append(
        Fixture(
            "symlink_staging",
            "Versioned release staging with parallel artifact writes and current swap",
            {
                "stage_release": Step(
                    d=rel_dir.ensures(Dir, Exists),
                    token=makes(rel_ready),
                ),
                "write_bin": Step(
                    s=reads(rel_ready),
                    o=makes(rel_dir / "app.bin"),
                ),
                "write_meta": Step(
                    s=reads(rel_ready),
                    o=makes(rel_dir / "manifest.json"),
                ),
                "swap_current": Step(
                    b=reads(rel_dir / "app.bin"),
                    m=reads(rel_dir / "manifest.json"),
                    cur=writes(R / "current" / "RELEASE"),
                ),
                "prune_old": Step(
                    cur=reads(R / "current" / "RELEASE"),
                    old=(R / "releases" / "previous").requires(Exists).ensures(Absent),
                ),
            },
            existing=(R,),
        )
    )

    # 16. case-folding & Windows-compatibility publishing pipeline
    fixtures.append(
        Fixture(
            "case_folding_docs",
            "Docs/data publishing pipeline exercising case-fold, dot/space, slash, and reserved names",
            {
                "write_upper": Step(o=makes(P("data") / "README.md")),
                "write_lower": Step(o=makes(P("data") / "readme.md")),
                "write_split": Step(o=makes(P("data") / T(t"{split}") / "part.pq")),
                "write_train": Step(o=makes(P("data") / "TRAIN" / "part.pq")),
                "write_dot": Step(o=makes(P("notes") / "todo.")),
                "write_plain": Step(o=makes(P("notes") / "todo")),
                "write_con": Step(o=makes(P("logs") / "CON.log")),
                "write_con_txt": Step(o=makes(P("archive") / "con.txt")),
                "write_bs": Step(o=makes(P("out\\summary.json"))),
                "write_fs": Step(o=makes(P("out") / "summary.json")),
            },
            existing=(P("data"), P("notes"), P("logs"), P("archive"), P("out")),
            default_builtin=True,
        )
    )

    return fixtures


def measure_fixture(f: Fixture, *, builtin: bool | None = None) -> dict:
    use_builtin = f.default_builtin if builtin is None else builtin
    t0 = time.perf_counter()
    g = EffectGraph(
        f.steps,
        existing=f.existing,
        shared=f.shared,
        builtin_values=use_builtin,
    )
    t_graph = (time.perf_counter() - t0) * 1000.0
    links = [*g.edges, *g.hazards, *g.conflicts]
    by_cert = dict(collections.Counter(lnk.certainty for lnk in links))
    parent_before = sum(1 for c in g.conflicts if c.via == "parent")

    t1 = time.perf_counter()
    ref = refine_parent_conflicts(g)
    t_ref = (time.perf_counter() - t1) * 1000.0
    parent_after = len(ref.remaining_parent_conflicts)

    t2 = time.perf_counter()
    ci_findings = platform_audit(g, platform="case_insensitive")
    win_findings = platform_audit(g, platform="windows")
    t_audit = (time.perf_counter() - t2) * 1000.0

    return {
        "name": f.name,
        "builtin": use_builtin,
        "steps": len(f.steps),
        "links": by_cert,
        "unknowns": by_cert.get("unknown", 0),
        "parent_before": parent_before,
        "parent_after": parent_after,
        "eliminated": len(ref.eliminated),
        "stages_before": len(g.stages() or []),
        "stages_after": len(ref.stages or []),
        "ci_findings": len(ci_findings),
        "win_findings": len(win_findings),
        "ms_graph": round(t_graph, 2),
        "ms_refine": round(t_ref, 2),
        "ms_audit": round(t_audit, 2),
    }


FIXTURES: list[Fixture] = build_fixtures()


def main(argv: list[str] | None = None) -> None:
    args = sys.argv[1:] if argv is None else argv
    force_builtin = True if "--builtin" in args else (False if "--posix" in args else None)
    rows = [measure_fixture(f, builtin=force_builtin) for f in FIXTURES]
    if "--json" in args:
        print(json.dumps(rows, indent=2))
        return
    tot_unk = tot_pb = tot_pa = tot_el = tot_ci = tot_win = 0
    print(
        f"{'fixture':18} {'bi':3} {'links':>28} {'par':>7} {'elim':>4}"
        f" {'stg':>5} {'ci':>3} {'win':>3} {'ms(g/r/a)':>16}"
    )
    for r in rows:
        tot_unk += r["unknowns"]
        tot_pb += r["parent_before"]
        tot_pa += r["parent_after"]
        tot_el += r["eliminated"]
        tot_ci += r["ci_findings"]
        tot_win += r["win_findings"]
        par = f"{r['parent_before']}->{r['parent_after']}"
        stg = f"{r['stages_before']}->{r['stages_after']}"
        ms = f"{r['ms_graph']:.1f}/{r['ms_refine']:.1f}/{r['ms_audit']:.1f}"
        print(
            f"{r['name']:18} {'Y' if r['builtin'] else 'N':3}"
            f" {str(r['links']):>28} {par:>7} {r['eliminated']:>4}"
            f" {stg:>5} {r['ci_findings']:>3} {r['win_findings']:>3} {ms:>16}"
        )
    print(
        f"TOTAL: unknowns={tot_unk} parent={tot_pb}->{tot_pa}"
        f" eliminated={tot_el} ci_findings={tot_ci} win_findings={tot_win}"
    )


if __name__ == "__main__":
    main()

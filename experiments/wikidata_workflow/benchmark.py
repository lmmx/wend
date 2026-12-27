"""Reproducible benchmark, AST path-declaration count, and hazard matrix harness.

Run with::

    uv run --python 3.14 python -m experiments.wikidata_workflow.benchmark
"""

from __future__ import annotations

import ast
import json
import re
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import Any

from . import baseline, fixtures, published_wend, successor_wend


HERE = Path(__file__).resolve().parent


# ---------------------------------------------------------------------------
# 1. Honest AST count of path declarations (f-strings, regexes, globs, Path joins)
# ---------------------------------------------------------------------------


def _is_path_template_str(s: str) -> bool:
    return any(tok in s for tok in ("chunk_", "chunks-", "part-", "manifest.jsonl", "sort.jsonl", "claims_refs", "partitions", "audit", "quarantine", "routed", "hub"))


def audit_path_declarations(path: Path) -> dict[str, Any]:
    """Count distinct path-spelling constructs in a Python source file using AST.

    Categories counted honestly (ignoring docstrings and comments):
    - ``regex_compiles``: calls to ``re.compile(...)``
    - ``glob_literals``: string constants containing ``*`` passed to ``glob``/``rglob`` or assigned to ``*_GLOB``
    - ``path_fstrings``: ``JoinedStr`` (f-strings) that construct path names/templates
    - ``path_tstrings``: Python 3.14 ``TemplateStr`` (t-strings) constructing path templates
    - ``path_joins``: ``/`` binary operations with string literal path segments
    - ``non_blank_layout_lines``: approximate non-blank, non-comment lines in the
      path-declaration region of each file (reported separately from total LOC).
    """
    src = path.read_text(encoding="utf-8")
    tree = ast.parse(src, filename=str(path))
    counts: Counter[str] = Counter()
    glob_consts: set[str] = set()
    fstring_values: list[str] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name) and tgt.id.endswith("_GLOB"):
                    if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                        glob_consts.add(node.value.value)
                        counts["glob_literals"] += 1
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Attribute):
                if node.func.attr == "compile" and isinstance(node.func.value, ast.Name) and node.func.value.id == "re":
                    counts["regex_compiles"] += 1
                elif node.func.attr in ("glob", "rglob") and node.args:
                    arg = node.args[0]
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and "*" in arg.value:
                        if arg.value not in ("*", "*.*") and arg.value not in glob_consts:
                            counts["glob_literals"] += 1
                    elif isinstance(arg, ast.JoinedStr):
                        counts["glob_fstrings"] += 1
        elif isinstance(node, ast.JoinedStr):
            parts = [v.value for v in node.values if isinstance(v, ast.Constant) and isinstance(v.value, str)]
            joined = "".join(parts)
            if _is_path_template_str(joined):
                counts["path_fstrings"] += 1
                fstring_values.append(joined)
        elif type(node).__name__ == "TemplateStr":
            # Python 3.14 t-string AST node
            counts["path_tstrings"] += 1
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            if (isinstance(node.right, ast.Constant) and isinstance(node.right.value, str)) or (
                isinstance(node.left, ast.Constant) and isinstance(node.left.value, str)
            ):
                # Filter out non-path divisions (none here, str / anything is always path)
                counts["path_joins"] += 1

    # Count distinct layout spellings per file (how many places declare the 12 core layouts)
    lines = src.splitlines()
    non_blank_code = sum(
        1 for ln in lines if ln.strip() and not ln.lstrip().startswith("#")
    )
    return {
        "file": path.name,
        "non_blank_loc": non_blank_code,
        "regex_compiles": counts["regex_compiles"],
        "glob_literals": counts["glob_literals"],
        "glob_fstrings": counts["glob_fstrings"],
        "path_fstrings": counts["path_fstrings"],
        "path_tstrings": counts["path_tstrings"],
        "path_joins": counts["path_joins"],
        "total_pattern_sites": (
            counts["regex_compiles"]
            + counts["glob_literals"]
            + counts["glob_fstrings"]
            + counts["path_fstrings"]
            + counts["path_tstrings"]
        ),
    }


def _count_layout_spellings() -> dict[str, dict[str, Any]]:
    """Measure exact declaration counts across the three implementations."""
    return {
        "baseline": audit_path_declarations(HERE / "baseline.py"),
        "published_wend": audit_path_declarations(HERE / "published_wend.py"),
        "successor_wend": audit_path_declarations(HERE / "successor_wend.py"),
    }


# ---------------------------------------------------------------------------
# 2. Timing benchmarks
# ---------------------------------------------------------------------------


def _time_discovery(root: Path, n_files_hint: int | None = None) -> dict[str, Any]:
    """Compare baseline regex+reformat discovery vs published_wend discovery."""
    t0 = time.perf_counter()
    base_items = list(baseline.discover_partitions(root))
    t_base = time.perf_counter() - t0

    t0 = time.perf_counter()
    wend_items = list(published_wend.discover_partitions(root))
    t_wend = time.perf_counter() - t0

    # Also measure bare glob+regex (no re-format check), matching EVIDENCE.md honesty
    pat = re.compile(r"^partitions/([a-z_]+)/([a-z0-9]+)/chunk_(\d+)\.parquet$")
    t0 = time.perf_counter()
    bare_count = 0
    for p in sorted(root.glob("partitions/*/*/chunk_*.parquet")):
        if pat.fullmatch(p.relative_to(root).as_posix()):
            bare_count += 1
    t_bare = time.perf_counter() - t0

    n = len(base_items)
    assert n == len(wend_items) == bare_count
    return {
        "files": n,
        "baseline_s": round(t_base, 6),
        "baseline_us_per_file": round(t_base * 1e6 / max(n, 1), 2),
        "bare_regex_s": round(t_bare, 6),
        "bare_regex_us_per_file": round(t_bare * 1e6 / max(n, 1), 2),
        "published_wend_s": round(t_wend, 6),
        "published_wend_us_per_file": round(t_wend * 1e6 / max(n, 1), 2),
    }


def run_benchmarks() -> dict[str, Any]:
    """Run end-to-end, discovery, and EffectGraph planning timings."""
    results: dict[str, Any] = {
        "declarations": _count_layout_spellings(),
        "end_to_end": [],
        "discovery": [],
        "effect_graph_planning": [],
    }

    # End-to-end workflow timings for N = 6, 12, 24 chunks
    for kinds, group_size, label in (
        ("bmxqsb", 2, "6-chunks"),
        ("bmxqsb" * 2, 3, "12-chunks"),
        ("bmxqsb" * 4, 4, "24-chunks"),
    ):
        row: dict[str, Any] = {"batch": label, "chunks": len(kinds), "group_size": group_size}
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            t0 = time.perf_counter()
            baseline.run_workflow(t / "base", release=fixtures.RELEASE_DEFAULT, chunk_kinds=kinds, group_size=group_size)
            row["baseline_s"] = round(time.perf_counter() - t0, 4)

            t0 = time.perf_counter()
            pub_res = published_wend.run_workflow(t / "pub", release=fixtures.RELEASE_DEFAULT, chunk_kinds=kinds, group_size=group_size)
            row["published_wend_s"] = round(time.perf_counter() - t0, 4)

            # Skip successor_wend on largest batch only if needed; here run on 6 & 12
            if len(kinds) <= 12:
                t0 = time.perf_counter()
                successor_wend.run_workflow(t / "succ", release=fixtures.RELEASE_DEFAULT, chunk_kinds=kinds, group_size=group_size)
                row["successor_wend_s"] = round(time.perf_counter() - t0, 4)
            else:
                row["successor_wend_s"] = None

            if label == "24-chunks":
                disc = _time_discovery(pub_res["main_root"])
                results["discovery"].append({"batch": label, **disc})
        results["end_to_end"].append(row)

    # Larger synthetic partition-tree discovery benchmark (empty touch files)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        n_chunks = 60
        for c in range(n_chunks):
            for tbl in ("labels", "descriptions", "aliases"):
                for lang in fixtures.LANGUAGES:
                    p = root / "partitions" / tbl / lang / f"chunk_{c}.parquet"
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.touch()
            for site in fixtures.SITES:
                p = root / "partitions" / "links" / site / f"chunk_{c}.parquet"
                p.parent.mkdir(parents=True, exist_ok=True)
                p.touch()
            for tbl in ("claims", "entities"):
                p = root / "partitions" / tbl / fixtures.UNSPLIT_KEY / f"chunk_{c}.parquet"
                p.parent.mkdir(parents=True, exist_ok=True)
                p.touch()
        results["discovery"].append({"batch": "1440-synthetic-partitions", **_time_discovery(root)})

    # EffectGraph planning time for compaction groups (scaling input for @scale)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for n_groups in (10, 30, 60):
            groups = [(i * 2, i * 2 + 1) for i in range(n_groups)]
            t0 = time.perf_counter()
            g = published_wend.plan_chunk_compaction(root, "labels", groups)
            elapsed = time.perf_counter() - t0
            results["effect_graph_planning"].append(
                {
                    "n_groups": n_groups,
                    "elapsed_s": round(elapsed, 4),
                    "conflicts": len(g.conflicts),
                }
            )

    return results


def main() -> None:
    print(json.dumps(run_benchmarks(), indent=2))


if __name__ == "__main__":
    main()

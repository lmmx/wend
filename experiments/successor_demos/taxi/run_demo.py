"""Runnable offline side-by-side comparison for the synthetic taxi lake.

    uv run --python 3.14 python -m experiments.successor_demos.taxi.run_demo
"""

from __future__ import annotations

import hashlib
import tempfile
from pathlib import Path

from . import baseline, wend_061, wend_successor
from .fixtures import EXPECTED_MONTHLY, MONTHS, write_raw_tree


def _tree_digests(root: Path) -> dict[str, str]:
    return {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*.parquet"))
    }


def _nonblank_code_lines(path: Path) -> int:
    count = 0
    in_doc = False
    for line in path.read_text().splitlines():
        s = line.strip()
        if s.startswith('"""') or s.startswith("'''"):
            if s.count('"""') == 1 or s.count("'''") == 1:
                in_doc = not in_doc
            continue
        if in_doc or not s or s.startswith("#"):
            continue
        count += 1
    return count


def main() -> None:
    here = Path(__file__).parent
    services = ("green",)

    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        roots = {name: work / name for name in ("fixed", "baseline", "wend061", "successor")}
        for r in roots.values():
            write_raw_tree(r, services)

        fixed_rows = baseline.run_pipeline(roots["fixed"], services, MONTHS, fixed_name=True)
        base_rows = baseline.run_pipeline(roots["baseline"], services, MONTHS)
        w061_rows = wend_061.run_pipeline(roots["wend061"], services, MONTHS)
        succ_rows, _history = wend_successor.run_pipeline(roots["successor"], services, MONTHS)

        assert base_rows == EXPECTED_MONTHLY
        assert w061_rows == EXPECTED_MONTHLY
        assert succ_rows == EXPECTED_MONTHLY
        assert _tree_digests(roots["baseline"]).keys() == _tree_digests(roots["wend061"]).keys()
        assert _tree_digests(roots["wend061"]).keys() == _tree_digests(roots["successor"]).keys()

        print("=== Offline Synthetic Taxi Demo ===")
        print(f"Expected 2024-01 rows:     {EXPECTED_MONTHLY[('green', 2024, 1)]:,}")
        print(f"Fixed part-0.parquet rows: {fixed_rows[('green', 2024, 1)]:,}  (silently lost 56,549 rows!)")
        print(f"baseline rows:             {base_rows[('green', 2024, 1)]:,}")
        print(f"wend 0.6.1 rows:           {w061_rows[('green', 2024, 1)]:,}")
        print(f"wend successor rows:       {succ_rows[('green', 2024, 1)]:,}")
        print()

        naive_graph = wend_061.plan(work / "naive_plan", services, MONTHS, partition_step=wend_061.partition_naive)
        good_graph = wend_061.plan(work / "good_plan", services, MONTHS)
        print(f"wend 0.6.1 EffectGraph naive conflicts: {len(naive_graph.conflicts)}")
        print(f"wend 0.6.1 EffectGraph good conflicts:  {len(good_graph.conflicts)}")
        print()

        checks = wend_successor.static_check()
        print("wend successor static crossings:")
        for label, c in checks.items():
            verdict = "apart" if c.apart else ", ".join(map(str, c.links))
            print(f"  {label:<20} {verdict}")
        print()

        print("Non-blank, non-comment, non-docstring code lines (full module):")
        base_lines = _nonblank_code_lines(here / "baseline.py")
        w061_lines = _nonblank_code_lines(here / "wend_061.py")
        succ_lines = _nonblank_code_lines(here / "wend_successor.py")
        print(f"  baseline.py                  {base_lines} (standalone)")
        print(f"  wend_061.py                  {w061_lines} (standalone; includes plan + move_pairs)")
        print(f"  wend_successor.py            {succ_lines} (+ 17 shared Lake schema lines = {succ_lines + 17})")
        print()

        # Validate damaged tree using new Problem fields & inspect_stray=True
        dmg = roots["wend061"]
        raw_dir = dmg / "raw"
        if raw_dir.exists():
            import shutil

            shutil.rmtree(raw_dir)
        stray_dir = dmg / "trips" / "service=green" / "year=2024" / "month=1"
        stray_dir.mkdir(parents=True)
        (stray_dir / "from-2024-01.parquet").write_bytes(b"")
        rep_default = wend_061.Lake(dmg).validate()
        rep_deep = wend_061.Lake(dmg).validate(inspect_stray=True)
        print(f"validate(inspect_stray=False): {[(p.kind, Path(p.path).name) for p in rep_default.problems]}")
        print(
            "validate(inspect_stray=True):  "
            f"{[(p.kind, Path(p.path).name, p.entry, dict(p.bindings or {})) for p in rep_deep.problems]}"
        )


if __name__ == "__main__":
    main()

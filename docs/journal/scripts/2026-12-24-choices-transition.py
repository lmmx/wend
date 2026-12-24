"""What the `WendWarning` for unlike values touches (journal entry
2026-12-24-choices-that-read-back).

Two measurements, neither of which changes wend:

- the 2026-10-21 audit's corpus, bound under today's core: how many accepted
  bindings warn, and whether what does not warn reads back;
- a month of New York green taxi trips (56,551 rows, public), whose coded
  columns are bound to declared parameters as four libraries hand them over.
  Every row is rendered and every distinct path matched.

    curl -o green.parquet https://d37ci6vzurychx.cloudfront.net/trip-data/green_tripdata_2024-01.parquet
    uv run --with pandas --with pyarrow --with numpy \\
        python docs/journal/scripts/2026-12-24-choices-transition.py green.parquet
"""

from __future__ import annotations

import collections
import importlib.util
import sys
import warnings
from pathlib import Path
from typing import Any

from wend import P, Param, T, WendWarning
from wend.errors import NotInvertibleError, WendError


def audit_module() -> Any:
    path = Path(__file__).with_name("2026-10-21-choices-audit.py")
    spec = importlib.util.spec_from_file_location("choices_audit", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["choices_audit"] = module
    spec.loader.exec_module(module)
    return module


def bound(e: Any, env: dict[str, Any]) -> tuple[str | None, bool]:
    """(the path, or None if refused; whether it warned)."""
    with warnings.catch_warnings(record=True) as log:
        warnings.simplefilter("always")
        try:
            path = e.render(env)
        except WendError, ValueError, TypeError:
            return None, False
    return path, any(w.category is WendWarning for w in log)


def reads(e: Any, path: str) -> bool:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", WendWarning)
        try:
            return bool(e.match_all(path, limit=4))
        except NotInvertibleError:
            return False


def corpus() -> None:
    A = audit_module()
    count: collections.Counter[tuple[str, str]] = collections.Counter()
    unread: collections.Counter[str] = collections.Counter()
    for label, choices, typ, kind in A.DECLS:
        if kind == "sub":
            p = A.SubPath("s", choices=choices)
        elif kind == "head":
            p = A.AnyPath("h", choices=choices)
        else:
            p = Param("c", type=typ, choices=choices)
        values = (
            [v for m in sorted(choices, key=repr) for v in A.twins(m)]
            if choices is not None
            else A.TYPE_POOLS[typ]
        )
        for form, e in A.forms(p, kind):
            for v in values:
                path, warned = bound(e, {p.name: v})
                if path is None:
                    count["refused", ""] += 1
                    continue
                back = reads(e, path)
                count[
                    "warns" if warned else "silent", "read" if back else "unread"
                ] += 1
                if not warned and not back:
                    unread[f"{label} {form} {v!r}"] += 1
    print("the 2026-10-21 corpus")
    for (what, back), n in sorted(count.items()):
        print(f"  {what:8} {back:7} {n}")
    print("  silent and unread:", *unread, sep="\n    ")


CODES = {
    "VendorID": [1, 2],
    "RatecodeID": [1, 2, 3, 4, 5, 6, 99],
    "payment_type": [0, 1, 2, 3, 4, 5, 6],
    "trip_type": [1, 2],
    "store_and_fwd_flag": ["Y", "N"],
}


def rows_of(file: str) -> dict[str, Any]:
    import pandas as pd
    import polars as pl
    import pyarrow.parquet as pq

    names = list(CODES)
    frame = pd.read_parquet(file)[names]
    numbers = names[:-1]
    return {
        "polars iter_rows": pl.read_parquet(file, columns=names).iter_rows(named=True),
        "pyarrow to_pylist": pq.read_table(file, columns=names).to_pylist(),
        "pandas to_dict": frame.to_dict("records"),
        "pandas iterrows, codes": (r.to_dict() for _, r in frame[numbers].iterrows()),
        "pandas, dtype_backend": pd.read_parquet(file, dtype_backend="pyarrow")[
            names
        ].to_dict("records"),
    }


def taxi(file: str) -> None:
    import pandas as pd

    print("taxi rows: bindings of one code column to one parameter, nulls left out")
    print(f"  {'source':24}{'declared':26}{'bound':>8}{'refused':>9}{'warned':>8}"
          f"{'warned, unread':>16}{'silent, unread':>16}")  # fmt: skip
    for source, rows in rows_of(file).items():
        values: collections.Counter[tuple[str, type, Any]] = collections.Counter()
        for row in rows:
            for name, v in row.items():
                if not pd.isna(v):
                    values[name, type(v), v] += 1
        for label, declare, form in [
            ("choices", lambda n: Param(n, choices=CODES[n]), "{}"),
            ("choices, {:02d}", lambda n: Param(n, choices=CODES[n]), "{:02d}"),
            ("choices, type=int", lambda n: Param(n, type=int, choices=CODES[n]), "{}"),
            ("type=int", lambda n: Param(n, type=int), "{}"),
        ]:
            tally: collections.Counter[str] = collections.Counter()
            for (name, _, v), n in values.items():
                if label != "choices" and name == "store_and_fwd_flag":
                    continue
                p = declare(name)
                e = P("trips") / (T(t"{p}") if form == "{}" else T(t"{p:02d}"))
                path, warned = bound(e, {name: v})
                tally["bound"] += n
                if path is None:
                    tally["refused"] += n
                    continue
                back = reads(e, path)
                tally["warned"] += n * warned
                tally["warned unread"] += n * (warned and not back)
                tally["silent unread"] += n * (not warned and not back)
            print(f"  {source:24}{label:26}{tally['bound']:8}{tally['refused']:9}"
                  f"{tally['warned']:8}{tally['warned unread']:16}"
                  f"{tally['silent unread']:16}")  # fmt: skip


def scalars() -> None:
    import numpy as np

    print("one numpy scalar per declaration")
    cases = [
        ("{1, 2}", Param("c", choices=[1, 2]), np.int64(1)),
        ("{1, 2}", Param("c", choices=[1, 2]), np.float64(1)),
        ("{True, False}", Param("c", choices=[True, False]), np.bool_(True)),
        ("{'a'}", Param("c", choices=["a"]), np.str_("a")),
        ("float", Param("c", type=float), np.float64(1.5)),
        ("str", Param("c", type=str), np.str_("a")),
        ("int", Param("c", type=int), np.int64(1)),
        ("np.unique", Param("c", choices=np.unique([1, 2])), 1),
    ]
    for label, p, v in cases:
        for e in (P("x") / T(t"{p}"), P("x") / T(t"{p!r}")):
            path, warned = bound(e, {"c": v})
            back = path is not None and reads(e, path)
            print(f"  {label:14}{v!r:18}{e.pattern:9}{path!s:20}warns={warned!s:6}"
                  f"reads back={back}")  # fmt: skip


if __name__ == "__main__":
    corpus()
    if len(sys.argv) > 1:
        scalars()
        taxi(sys.argv[1])

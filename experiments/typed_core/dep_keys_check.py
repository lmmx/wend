"""Static type-check harness for ``wend._experimental.dep_keys`` (pyright + ty).

Verifies that ``src/wend/_experimental/dep_keys.pyi`` enforces:
1. ``KeyToken[KeyT]`` cannot be forged from raw ``KeyT`` or constructed directly.
2. ``FanOut`` exposes no ``member()`` / ``members()`` / ``tokens`` before ``seal()``.
3. ``Checked[C]`` and ``Confirmed[Q]`` stay separate and never accept ``Path`` / ``Pack`` / ``KeySet``.
4. ``ReconciledPack <: Pack`` and ``ReconciledBarrier <: Barrier`` (unreconciled
   packs/barriers are rejected by consumers demanding complete discovery).
5. ``KeyToken`` key-type mismatches (``str`` vs ``tuple[int, int]``) are rejected.
6. ``Confirmed`` condition-atom mismatches (``"exists"`` vs ``"file" | "exists"``) are rejected.
7. ``seal(reconcile=True)`` narrows statically to ``ReconciledPack``.
8. ``fan_in`` over reconciled packs (or ``require_reconciled=True``) narrows statically to ``ReconciledBarrier``.

Also documents what Python static type checkers CANNOT enforce without generative
existential variables (cross-instance token swap between two packs of the same
``FamilyDecl``), which is enforced at runtime via ``ForeignKeyError``.

Run:
    uv run --no-sync python experiments/typed_core/dep_keys_check.py
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path
from typing import Any

from checkers import PYRIGHT, TY, all_errors


FIXTURE = r'''
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from wend import Checked, Confirmed, Creatable, Exists, File, P, Param, PathExpr, T
from wend._experimental.dep_keys import (
    Barrier,
    FamilyDecl,
    KeySet,
    KeyToken,
    Pack,
    ReconciledBarrier,
    ReconciledPack,
    fan_in,
    open_fan_out,
    purge_safe,
    stage2_for_each,
)

YM = tuple[int, int]
year = Param("year", type=int)
month = Param("month", type=int)
lake = Param("lake")
table = Param("table", type=str)

trips_expr = (
    P(lake)
    / "trips"
    / T(t"year={year:04d}")
    / T(t"month={month:02d}")
    / "part.parquet"
).requires(Creatable).ensures(File, Exists)

exists_only_expr = (
    P(lake) / "marker" / T(t"{year:04d}-{month:02d}.ok")
).requires(Creatable).ensures(Exists)

table_expr = (P(lake) / "routed" / T(t"{table}.parquet")).requires(Creatable).ensures(File, Exists)


def enc_ym(k: YM) -> Mapping[str, Any]:
    return {"year": k[0], "month": k[1]}


def dec_ym(b: Mapping[str, Any]) -> YM:
    return (int(b["year"]), int(b["month"]))


def enc_t(k: str) -> Mapping[str, Any]:
    return {"table": k}


def dec_t(b: Mapping[str, Any]) -> str:
    return str(b["table"])


trips_decl: FamilyDecl[YM, Literal["create"], Any, Literal["file", "exists"]] = FamilyDecl(
    expr=trips_expr,
    open_params=("year", "month"),
    encode=enc_ym,
    decode=dec_ym,
)

exists_decl: FamilyDecl[YM, Literal["create"], Any, Literal["exists"]] = FamilyDecl(
    expr=exists_only_expr,
    open_params=("year", "month"),
    encode=enc_ym,
    decode=dec_ym,
)

table_decl: FamilyDecl[str, Literal["create"], Any, Literal["file", "exists"]] = FamilyDecl(
    expr=table_expr,
    open_params=("table",),
    encode=enc_t,
    decode=dec_t,
)


def need_creatable_check(c: Checked[Literal["create"], Any]) -> None: ...
def need_file_exists_confirmed(c: Confirmed[Literal["file", "exists"], Any]) -> None: ...
def need_any_pack(p: Pack[YM, Any, Any]) -> None: ...
def need_reconciled_pack(p: ReconciledPack[YM, Any, Any]) -> None: ...
def need_reconciled_barrier(b: ReconciledBarrier[YM]) -> None: ...
def need_pathlike(p: os.PathLike[str] | Path) -> None: ...


# --- Positive cases (must produce zero errors) ---
fan = open_fan_out(trips_decl, {"lake": "/tmp/lake"})
chk = fan.emit((2024, 1))
need_creatable_check(chk)

reported_pack = fan.seal()
need_any_pack(reported_pack)
for tok in reported_pack:
    need_file_exists_confirmed(reported_pack.member(tok))

fan_r = open_fan_out(trips_decl, {"lake": "/tmp/lake"})
fan_r.emit((2024, 1))
reconciled_pack = fan_r.seal(reconcile=True)
need_any_pack(reconciled_pack)
need_reconciled_pack(reconciled_pack)
for tok in reconciled_pack:
    need_file_exists_confirmed(reconciled_pack.member(tok))

# ReconciledBarrier from Sequence[ReconciledPack]
r_barrier = fan_in([reconciled_pack])
need_reconciled_barrier(r_barrier)

# ReconciledBarrier from require_reconciled=True
r_barrier2 = fan_in([reported_pack], require_reconciled=True)
need_reconciled_barrier(r_barrier2)

# Unreconciled Barrier from reported pack
u_barrier = fan_in([reported_pack])

# Stage 2 over barrier tokens
s2_pack = stage2_for_each(r_barrier, trips_decl, {"lake": "/tmp/lake"}, lambda tok, c: None, reconcile=True)
need_reconciled_pack(s2_pack)
_ans = purge_safe(r_barrier, s2_pack)

# Table family (str keys)
tfan = open_fan_out(table_decl, {"lake": "/tmp/lake"})
tpack = tfan.seal()
ttok = tpack.tokens[0]
need_file_exists_confirmed(tpack.member(ttok))

# Exists-only family
efan = open_fan_out(exists_decl, {"lake": "/tmp/lake"})
epack = efan.seal()


# --- Negative cases (must error in BOTH pyright and ty) ---

# 1. Raw key cannot be passed to Pack.member()
reported_pack.member((2024, 1))  # E:

# 2. KeyToken cannot be forged directly without a private _TokenSeal
KeyToken("fake", (2024, 1))  # E:

# 3. Wrong key type token rejected
reported_pack.member(ttok)  # E:

# 4. FanOut exposes no member() / tokens before seal()
fan.member(reconciled_pack.tokens[0])  # E:
_ = fan.tokens  # E:

# 5. Checked cannot stand in for Confirmed
need_file_exists_confirmed(chk)  # E:

# 6. Confirmed cannot stand in for Checked
need_creatable_check(reconciled_pack.member(reconciled_pack.tokens[0]))  # E:

# 7. Unreconciled Pack rejected where ReconciledPack is required
need_reconciled_pack(reported_pack)  # E:

# 8. Unreconciled Barrier rejected where ReconciledBarrier is required
need_reconciled_barrier(u_barrier)  # E:

# 9. Confirmed[Literal["exists"]] rejected where Confirmed[Literal["file", "exists"]] is required
need_file_exists_confirmed(epack.member(epack.tokens[0]))  # E:

# 10. Pack, Barrier, and KeySet are not PathLike / Path
need_pathlike(reported_pack)  # E:
need_pathlike(u_barrier)  # E:
need_pathlike(reported_pack.keyset)  # E:

# 11. Raw key extracted from KeySet still cannot be passed to Pack.member()
raw_k = next(iter(reported_pack.keyset))
reported_pack.member(raw_k)  # E:

# 12. Documented static limit (NO error expected): cross-instance token swap
# between two Pack instances of the same FamilyDecl compiles in pyright/ty
# because Python lacks generative existential type variables. Enforced at
# runtime by ForeignKeyError instead.
fan_other = open_fan_out(trips_decl, {"lake": "/tmp/lake2"})
other_pack = fan_other.seal()
_runtime_foreign_error = reported_pack.member(other_pack.tokens[0])
'''


def marked(path: Path, checker: str) -> set[int]:
    return {
        i
        for i, line in enumerate(path.read_text().splitlines(), 1)
        if "# E:" in line or f"# E-{checker}:" in line
    }


def run_check() -> tuple[bool, dict[str, dict[str, Any]]]:
    ok = True
    summary: dict[str, dict[str, Any]] = {}
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        f = d / "dep_keys_fixture.py"
        f.write_text(FIXTURE)
        for checker in ("pyright", "ty"):
            got = all_errors(checker, [f], d)
            want, have = marked(f, checker), got.get(f.name, set())
            missing, extra = sorted(want - have), sorted(have - want)
            status = "ok" if not (missing or extra) else "MISMATCH"
            ok &= status == "ok"
            summary[checker] = {
                "expected": len(want),
                "got": len(have),
                "missing": missing,
                "extra": extra,
                "status": status,
            }
            print(
                f"{checker:8s} {f.name:22s} {status}  "
                f"expected {len(want)}, got {len(have)}"
                + (f"  missing {missing}" if missing else "")
                + (f"  unexpected {extra}" if extra else "")
            )
    return ok, summary


def main() -> int:
    print(f"Checking dep_keys.pyi with {PYRIGHT} and {TY}")
    ok, _ = run_check()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

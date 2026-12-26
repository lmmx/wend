"""Run pinned Pyright (1.1.414) and ty (1.5.0) against `step_receipt.pyi`.

Checks positive end-to-end usages (Wikidata `write_chunk` 4-way + JSON
fallback + `.tmp` cleanup, NYC Taxi `partition` open-output sealing) and every
marked `# E:` negative line (forged receipts/outcomes, phase/typestate leaks,
missing `Gone`/`Fallback` match arms, `TempPort` misuse, and wrong atoms).

Run:
    uv run --no-sync python experiments/typed_core/step_receipt_check.py
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

from checkers import PYRIGHT, TY, all_errors


HERE = Path(__file__).resolve().parent

POSITIVE_SRC = '''\
from pathlib import Path
from typing import Literal, assert_never

from wend import Absent, Confirmed, Creatable, Exists, File, P, Param, Readable, T, Unspecified
from wend._experimental.step_receipt import (
    ExitReceipt,
    FallbackOutcome,
    GoneOutcome,
    InFlightCheck,
    MadeOutcome,
    StepSpec,
    begin_step,
    fallback_port,
    fixed_port,
    open_port,
    optional_port,
    temp_port,
)

root = Param("root")
chunk = Param("chunk", type=int)
table = Param("table", choices=frozenset({"claims", "entities", "labels"}))
ext = Param("ext", choices=frozenset({"parquet", "json"}))
service = Param("service", choices=frozenset({"green", "yellow"}))
fy, fm = Param("file_year", type=int), Param("file_month", type=int)
y, m = Param("year", type=int), Param("month", type=int)

# Wikidata write_chunk shape: 4-way (main?, scholar?) + JSON fallback + .tmp
m_base = (P(root) / "main" / "routed" / T(t"chunk_{chunk}.parquet")).requires(Creatable)
s_base = (P(root) / "scholar" / "routed" / T(t"chunk_{chunk}.parquet")).requires(Creatable)
c_base = (P(root) / "main" / "routed" / "claims" / T(t"chunk_{chunk}.parquet")).requires(Creatable)
c_json = (P(root) / "main" / "routed" / "claims" / T(t"chunk_{chunk}.json")).requires(Creatable)

main_part = optional_port(m_base, made=m_base.ensures(File, Exists), gone=m_base.ensures(Absent))
scholar_part = optional_port(s_base, made=s_base.ensures(File, Exists), gone=s_base.ensures(Absent))
claims_port = fallback_port(
    c_base,
    made=c_base.ensures(File, Exists),
    gone=c_base.ensures(Absent),
    fallback=c_json.ensures(File, Exists),
)
tables = open_port(
    (P(root) / "main" / "routed" / table / T(t"chunk_{chunk}.{ext}")).requires(Creatable).ensures(File, Exists)
)
part_tmp = temp_port(P(root) / "main" / "routed" / T(t"chunk_{chunk}.tmp"))
refs_tmp = temp_port(P(root) / "main" / "claims_refs" / T(t"{table}.tmp"))

WRITE_SPEC = StepSpec(
    main_part=main_part,
    scholar_part=scholar_part,
    claims=claims_port,
    tables=tables,
    part_tmp=part_tmp,
    refs_tmp=refs_tmp,
)


def need_in_flight(tok: InFlightCheck[Literal["create"], Unspecified]) -> Path:
    return tok.path


def need_exit_made(r: ExitReceipt[Literal["file", "exists"], Unspecified]) -> Confirmed[Literal["exists"], Unspecified]:
    return r.to_confirmed()


def need_exit_absent(r: ExitReceipt[Literal["absent"], Unspecified]) -> Path:
    return r.path


def run_wikidata(env: dict[str, object]) -> str:
    with begin_step(WRITE_SPEC, env, open=["table", "ext"]) as run:
        need_in_flight(run.at(tables, table="entities", ext="parquet"))
        th = run.begin_temp(refs_tmp, table="claims")
        _ = th.path
        run.resolve(main_part, "made")
        run.resolve(scholar_part, "gone")
        run.resolve(claims_port, "fallback")
        receipt = run.finish()

    out_m = receipt.outcome(main_part)
    match out_m:
        case MadeOutcome() as mo:
            need_exit_made(mo.receipt)
        case GoneOutcome() as go:
            need_exit_absent(go.receipt)
        case other:
            assert_never(other)

    out_c = receipt.outcome(claims_port)
    match out_c:
        case MadeOutcome() as mo:
            need_exit_made(mo.receipt)
            return "made"
        case FallbackOutcome() as fo:
            need_exit_made(fo.receipt)
            return "fallback"
        case GoneOutcome() as go:
            need_exit_absent(go.receipt)
            return "gone"
        case other:
            assert_never(other)


# NYC Taxi partition shape
raw = fixed_port(
    (P(root) / "raw" / service / T(t"{service}_{fy:04d}-{fm:02d}.parquet")).requires(File, Exists, Readable)
)
trip_out = open_port(
    (P(root) / "trips" / T(t"service={service}") / T(t"year={y:04d}") / T(t"month={m:02d}") / T(t"from-{fy:04d}-{fm:02d}.parquet")).requires(Creatable).ensures(File, Exists)
)
trip_tmp = temp_port(
    P(root) / "trips" / T(t"service={service}") / T(t"year={y:04d}") / T(t"month={m:02d}") / T(t"from-{fy:04d}-{fm:02d}.parquet.tmp")
)
PARTITION = StepSpec(src=raw, out=trip_out, tmp=trip_tmp)


def run_taxi(env: dict[str, object]) -> None:
    with begin_step(PARTITION, env, open=["year", "month"]) as run:
        src_tok: InFlightCheck[Literal["file", "exists", "read"], Unspecified] = run[raw]
        _ = src_tok.path
        _ = run.at(trip_out, year=2024, month=1).path
        _ = run.begin_temp(trip_tmp, year=2024, month=1).path
        receipt = run.finish()
    for _, er in receipt.all(trip_out):
        need_exit_made(er)
'''

NEGATIVE_SRC = '''\
import os
from pathlib import Path
from typing import Literal, assert_never

from wend import Absent, Checked, Confirmed, Creatable, Exists, File, P, Param, Readable, T, Unspecified
from wend._experimental.step_receipt import (
    ExitReceipt,
    FallbackOutcome,
    GoneOutcome,
    InFlightCheck,
    MadeOutcome,
    StepSpec,
    begin_step,
    fallback_port,
    fixed_port,
    open_port,
    optional_port,
    temp_port,
)

root = Param("root")
chunk = Param("chunk", type=int)
table = Param("table", choices=frozenset({"claims", "entities"}))

base = (P(root) / T(t"chunk_{chunk}.parquet")).requires(Creatable)
c_json = (P(root) / T(t"chunk_{chunk}.json")).requires(Creatable)
src = fixed_port((P(root) / "in.csv").requires(File, Exists, Readable))
part = optional_port(base, made=base.ensures(File, Exists), gone=base.ensures(Absent))
fb = fallback_port(
    base,
    made=base.ensures(File, Exists),
    gone=base.ensures(Absent),
    fallback=c_json.ensures(File, Exists),
)
dyn = open_port((P(root) / table / "a.parquet").requires(Creatable).ensures(File, Exists))
tmp = temp_port(P(root) / "a.tmp")
SPEC = StepSpec(src=src, part=part, fb=fb, dyn=dyn, tmp=tmp)


def take_exit_made(r: ExitReceipt[Literal["file", "exists"], Unspecified]) -> None: ...
def take_exit_absent(r: ExitReceipt[Literal["absent"], Unspecified]) -> None: ...
def take_checked(c: Checked[Literal["exists"], Unspecified]) -> None: ...
def take_confirmed(c: Confirmed[Literal["exists"], Unspecified]) -> None: ...
def take_path(p: Path) -> None: ...
def take_fspath(p: os.PathLike[str]) -> None: ...


def bad_cases(env: dict[str, object]) -> None:
    # 1. Forged receipts and outcomes carry Never atoms
    forged_in = InFlightCheck(Path("/a"))
    forged_ex = ExitReceipt(Path("/a"))
    forged_made = MadeOutcome()
    forged_gone = GoneOutcome()
    forged_fb = FallbackOutcome()
    take_exit_made(forged_ex)  # E: forged ExitReceipt has Never
    take_exit_made(forged_made.receipt)  # E: forged MadeOutcome has Never
    take_exit_absent(forged_gone.receipt)  # E: forged GoneOutcome has Never
    take_exit_made(forged_fb.receipt)  # E: forged FallbackOutcome has Never
    _a: InFlightCheck[Literal["exists"], Unspecified] = forged_in  # E: forged InFlightCheck has Never

    with begin_step(SPEC, env, open=["table"]) as run:
        tok = run[src]
        dtok = run.at(dyn, table="claims")
        # 2. InFlightCheck cannot masquerade as ExitReceipt, Checked, Confirmed, or Path
        take_exit_made(tok)  # E: InFlightCheck is not ExitReceipt
        take_exit_made(dtok)  # E: in-flight at() is not ExitReceipt
        take_checked(tok)  # E: InFlightCheck is not Checked
        take_confirmed(tok)  # E: InFlightCheck is not Confirmed
        take_path(tok)  # E: InFlightCheck is not Path
        take_fspath(tok)  # E: InFlightCheck has no __fspath__
        _ = tok / "x"  # E: InFlightCheck has no path join
        # 3. InFlight typestate has no receipt read methods
        _ = run.outcome(part)  # E: InFlight has no outcome()
        _ = run.all(dyn)  # E: InFlight has no all()
        # 4. TempPort rejected from at() and resolve()
        _ = run.at(tmp)  # E: TempPort not allowed in at()
        run.resolve(part, "bogus")  # E: invalid branch tag
        run.resolve(part, "fallback")  # E: OptionalPort has no fallback tag
        receipt = run.finish()

    # 5. Sealed StepReceipt has no mutating body methods
    _ = receipt.at(dyn, table="claims")  # E: StepReceipt has no at()
    receipt.resolve(part, "made")  # E: StepReceipt has no resolve()
    _ = receipt.finish()  # E: StepReceipt has no finish()
    _ = receipt.begin_temp(tmp)  # E: StepReceipt has no begin_temp()
    # 6. TempPort rejected from receipt lookups
    _ = receipt[tmp]  # E: TempPort not a FixedPort
    _ = receipt.all(tmp)  # E: TempPort not an OpenPort
    _ = receipt.outcome(tmp)  # E: TempPort not a BranchingPort

    # 7. ExitReceipt is not Checked, Confirmed, Path, or wrong atoms
    er_src = receipt[src]
    take_checked(er_src)  # E: ExitReceipt is not Checked
    take_confirmed(er_src)  # E: ExitReceipt is not Confirmed directly
    take_path(er_src)  # E: ExitReceipt is not Path
    _ = er_src / "y"  # E: ExitReceipt has no path join
    take_exit_made(er_src)  # E: src has no ensured file/exists atoms

    # 8. Unnarrowed sum outcome & missing arm exhaustiveness
    o_part = receipt.outcome(part)
    take_exit_made(o_part.receipt)  # E: unnarrowed Made|Gone cannot satisfy Made
    match o_part:
        case MadeOutcome() as mo:
            take_exit_made(mo.receipt)
        case other:
            assert_never(other)  # E: GoneOutcome arm missing

    o_fb = receipt.outcome(fb)
    match o_fb:
        case MadeOutcome() as mo:
            take_exit_made(mo.receipt)
        case GoneOutcome() as go:
            take_exit_absent(go.receipt)
        case other:
            assert_never(other)  # E: FallbackOutcome arm missing

    # 9. Wrong arm atom expectations (fresh binding so control-flow narrowing doesn't hide GoneOutcome)
    o_part2 = receipt.outcome(part)
    match o_part2:
        case MadeOutcome() as mo:
            take_exit_absent(mo.receipt)  # E: MadeOutcome is not Absent
        case GoneOutcome() as go:
            take_exit_made(go.receipt)  # E: GoneOutcome is not Made

    # 10. Additional typestate & contravariance checks
    run_fb = begin_step(SPEC, env, open=["table"])
    run_fb.resolve(fb, "bogus")  # E: FallbackPort rejects unknown tag
    run_fb.abort()
    _ = receipt[part]  # E: OptionalPort is not FixedPort
    _ = receipt.all(part)  # E: OptionalPort is not OpenPort
    _ = receipt[dyn]  # E: OpenPort is not FixedPort
    o_part3 = receipt.outcome(part)
    match o_part3:
        case MadeOutcome() as mo:
            take_exit_made(mo.receipt)
        case _:
            pass
    def take_made_with_write(r: ExitReceipt[Literal["file", "exists", "write"], Unspecified]) -> None: ...
    match o_part3:
        case MadeOutcome() as mo:
            take_made_with_write(mo.receipt)  # E: cannot widen ExitReceipt atoms
        case GoneOutcome():
            pass
    o_fb2 = receipt.outcome(fb)
    match o_fb2:
        case GoneOutcome() as go:
            take_exit_absent(go.receipt)
        case FallbackOutcome() as fo:
            take_exit_made(fo.receipt)
        case other:
            assert_never(other)  # E: MadeOutcome arm missing
'''


def _marked(path: Path, checker: str) -> set[int]:
    return {
        i
        for i, line in enumerate(path.read_text().splitlines(), 1)
        if "# E:" in line or f"# E-{checker}:" in line
    }


def main() -> int:
    ok = True
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        pos = d / "positive_step_receipt.py"
        neg = d / "negative_step_receipt.py"
        pos.write_text(POSITIVE_SRC)
        neg.write_text(NEGATIVE_SRC)
        files = [pos, neg]
        print(f"Checking with {PYRIGHT} and {TY}")
        for checker in ("pyright", "ty"):
            got = all_errors(checker, files, d)
            for f in files:
                want, have = _marked(f, checker), got.get(f.name, set())
                missing, extra = sorted(want - have), sorted(have - want)
                status = "ok" if not (missing or extra) else "MISMATCH"
                ok &= status == "ok"
                print(
                    f"{checker:8s} {f.name:28s} {status}  "
                    f"expected {len(want)}, got {len(have)}"
                )
                if missing:
                    print(f"  missing errors on lines: {missing}")
                if extra:
                    print(f"  extra errors on lines:   {extra}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

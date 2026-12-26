"""Static type soundness check for `wend._experimental.evidence_flow`.

Checks both positive (valid entailments, beliefs, provenance, contravariance)
and negative (forging, phase leaks, cross-type confusion, IsFile preservation,
unjustified atom entailment, non-path operations) cases under BOTH pinned
`pyright@1.1.414` and `ty@1.5.0` via `experiments/typed_core/checkers.py`.

    uv run --no-sync python experiments/typed_core/evidence_flow_check.py

Exits 0 iff both checkers report errors on every `# E:` line and zero errors on
all other lines.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

from checkers import PYRIGHT, TY, all_errors


SAMPLE = '''\
from pathlib import Path
from typing import Literal, Never, reveal_type

from wend import (
    Checked,
    Confirmed,
    Dir,
    Exists,
    File,
    IsFile,
    Listable,
    P,
    Readable,
    Step,
    Unspecified,
)
from wend._experimental.evidence_flow import (
    Believed,
    EvidenceLedger,
    entail_dir,
    entail_exists,
)


def accept_c_exists(ev: Checked[Literal["exists"], Unspecified]) -> None: ...
def accept_c_exists_file(ev: Checked[Literal["exists"], IsFile]) -> None: ...
def accept_c_dir(ev: Checked[Literal["exists", "dir"], Unspecified]) -> None: ...
def accept_c_dir_file(ev: Checked[Literal["exists", "dir"], IsFile]) -> None: ...
def accept_c_read(ev: Checked[Literal["read"], Unspecified]) -> None: ...
def accept_q_exists(ev: Confirmed[Literal["exists"], Unspecified]) -> None: ...
def accept_q_dir(ev: Confirmed[Literal["exists", "dir"], Unspecified]) -> None: ...
def accept_q_read(ev: Confirmed[Literal["read"], Unspecified]) -> None: ...
def accept_b_never(b: Believed[Never, Unspecified]) -> None: ...
def accept_b_exists(b: Believed[Literal["exists"], Unspecified]) -> None: ...
def accept_b_dir(b: Believed[Literal["dir"], Unspecified]) -> None: ...
def accept_b_exists_dir(b: Believed[Literal["exists", "dir"], Unspecified]) -> None: ...
def accept_b_read(b: Believed[Literal["read"], Unspecified]) -> None: ...
def accept_b_write(b: Believed[Literal["write"], Unspecified]) -> None: ...
def accept_b_create(b: Believed[Literal["create"], Unspecified]) -> None: ...
def accept_b_absent(b: Believed[Literal["absent"], Unspecified]) -> None: ...
def accept_b_file_read(b: Believed[Literal["file", "read"], IsFile]) -> None: ...
def accept_b_exists_read_file(b: Believed[Literal["exists", "read"], IsFile]) -> None: ...
def accept_b_exists_dir_read(
    b: Believed[Literal["exists", "dir", "read"], Unspecified],
) -> None: ...
def accept_b_exists_write(
    b: Believed[Literal["exists", "write"], Unspecified],
) -> None: ...


def check_positive(
    ledger: EvidenceLedger,
    c_read: Checked[Literal["read"], Unspecified],
    c_read_file: Checked[Literal["read", "file"], IsFile],
    c_list: Checked[Literal["list"], Unspecified],
    c_list_dir: Checked[Literal["list", "dir"], Unspecified],
    c_exists: Checked[Literal["exists"], Unspecified],
    c_absent: Checked[Literal["absent"], Unspecified],
    q_read: Confirmed[Literal["read"], Unspecified],
    q_read_file: Confirmed[Literal["read", "file"], IsFile],
    q_list: Confirmed[Literal["list"], Unspecified],
    q_list_dir: Confirmed[Literal["list", "dir"], Unspecified],
) -> None:
    # Same-phase entailment: Checked
    accept_c_exists(entail_exists(c_read))
    accept_c_exists(entail_exists(c_read_file))
    accept_c_dir(entail_dir(c_list))
    accept_c_dir(entail_dir(c_list_dir))

    # Same-phase entailment: Confirmed
    accept_q_exists(entail_exists(q_read))
    accept_q_exists(entail_exists(q_read_file))
    accept_q_dir(entail_dir(q_list))
    accept_q_dir(entail_dir(q_list_dir))

    # Real PathExpr checked/confirmed into entailment
    expr_r = P("/a/b").requires(File, Exists, Readable)
    expr_d = P("/a").requires(Dir, Exists, Listable)
    expr_q = P("/a/b").ensures(File, Exists, Readable)
    accept_c_exists(entail_exists(expr_r.checked()))
    accept_c_dir(entail_dir(expr_d.checked()))
    accept_q_exists(entail_exists(expr_q.confirmed()))

    # Direct construction is Believed[Never, Unspecified]
    forged = Believed(Path("/a"))
    accept_b_never(forged)

    # Recording preserves phase-scoped atoms and kind
    b_read = ledger.record(c_read)
    accept_b_read(b_read)
    b_rf = ledger.record(c_read_file)
    accept_b_file_read(b_rf)
    b_re = ledger.record(P("/a/b").requires(Exists, Readable).checked())
    accept_b_exists(b_re)
    accept_b_read(b_re)
    b_q = ledger.record(q_read)
    accept_b_read(b_q)
    b_sub = ledger.record(c_read, atoms=frozenset({"exists"}))
    accept_b_never(b_sub)

    # Structural derivations return Believed (never bare Checked/Confirmed)
    b_anc1 = ledger.derive_ancestor_dir(c_exists, P("/a"))
    b_anc2 = ledger.derive_ancestor_dir(c_read, P("/a"))
    b_anc3 = ledger.derive_ancestor_dir(c_list, P("/a"))
    b_anc4 = ledger.derive_ancestor_dir(b_re, P("/a"))
    accept_b_exists_dir(b_anc1)
    accept_b_exists(b_anc2)
    accept_b_dir(b_anc3)
    accept_b_exists_dir(b_anc4)

    b_abs = ledger.derive_absent_descendant(c_absent, P("/a/b"))
    accept_b_absent(b_abs)
    accept_b_absent(ledger.derive_absent_descendant(b_abs, P("/a/b/c")))

    # Identity transport preserves atoms and kind
    accept_b_read(ledger.transport(b_read, P("/a/b")))
    accept_b_read(ledger.transport(c_read, P("/a/b")))
    accept_b_file_read(ledger.transport(c_read_file, P("/a/b")))


def check_negative(
    ledger: EvidenceLedger,
    c_read: Checked[Literal["read"], Unspecified],
    c_read_file_k: Checked[Literal["read"], IsFile],
    c_read_file: Checked[Literal["read", "file"], IsFile],
    c_list_file_k: Checked[Literal["list"], IsFile],
    c_exists: Checked[Literal["exists"], Unspecified],
    c_write: Checked[Literal["write"], Unspecified],
    c_create: Checked[Literal["create"], Unspecified],
    c_absent: Checked[Literal["absent"], Unspecified],
    c_file_only: Checked[Literal["file"], IsFile],
    q_read: Confirmed[Literal["read"], Unspecified],
    b_exists: Believed[Literal["exists"], Unspecified],
    b_read: Believed[Literal["read"], Unspecified],
    b_write: Believed[Literal["write"], Unspecified],
    b_absent: Believed[Literal["absent"], Unspecified],
) -> None:
    # Direct constructor forging rejected
    accept_b_exists(Believed(Path("/a")))  # E: forged Believed
    accept_b_exists(Believed(Path("/a"), frozenset({"exists"})))  # E: forged with atoms
    entail_exists(Checked(Path("/a")))  # E: forged Checked into entail_exists
    ledger.derive_ancestor_dir(Believed(Path("/a")), P("/"))  # E: forged Believed as source

    # No cross-phase conversion
    accept_q_read(c_read)  # E: Checked as Confirmed
    accept_c_read(q_read)  # E: Confirmed as Checked
    accept_q_exists(entail_exists(c_read))  # E: entail_exists upgrades Checked to Confirmed
    accept_c_exists(entail_exists(q_read))  # E: entail_exists downgrades Confirmed to Checked

    # Entailment never preserves IsFile unsafely
    accept_c_exists_file(entail_exists(c_read_file_k))  # E: IsFile must be dropped
    accept_c_exists_file(entail_exists(c_read_file))  # E: IsFile must be dropped
    accept_c_dir_file(entail_dir(c_list_file_k))  # E: IsFile must be dropped

    # Unsound atom entailments rejected
    entail_exists(c_write)  # E: write does not entail exists
    entail_exists(c_exists)  # E: entail_exists requires read
    entail_exists(c_create)  # E: create does not entail exists
    entail_dir(c_read)  # E: read does not entail dir
    entail_dir(c_exists)  # E: exists does not entail dir

    # Strict separation of Believed vs Checked/Confirmed
    accept_c_exists(b_exists)  # E: Believed is not Checked
    accept_q_exists(b_exists)  # E: Believed is not Confirmed
    accept_b_exists(c_exists)  # E: Checked is not Believed
    entail_exists(b_read)  # E: Believed into historical entail_exists

    # Dynamic atom subsetting drops static atom guarantees
    accept_b_exists(ledger.record(c_read, atoms=frozenset({"exists"})))  # E: subset loses static atoms

    # Unsound structural derivations rejected
    accept_b_read(ledger.derive_ancestor_dir(c_read, P("/a")))  # E: ancestor never gets read
    accept_b_create(ledger.derive_ancestor_dir(c_read, P("/a")))  # E: ancestor never gets create
    accept_b_exists_dir_read(ledger.derive_ancestor_dir(b_exists, P("/a")))  # E: cannot invent read
    ledger.derive_ancestor_dir(c_write, P("/a"))  # E: write does not imply existence
    ledger.derive_ancestor_dir(b_write, P("/a"))  # E: Believed write does not imply existence
    ledger.derive_ancestor_dir(c_absent, P("/a"))  # E: absent does not imply existence
    ledger.derive_ancestor_dir(c_file_only, P("/a"))  # E: file alone does not imply existence
    ledger.derive_absent_descendant(c_exists, P("/a/b"))  # E: exists does not imply absent
    ledger.derive_absent_descendant(b_exists, P("/a/b"))  # E: Believed exists does not imply absent
    accept_c_dir(ledger.derive_ancestor_dir(c_read, P("/a")))  # E: derived belief is not bare Checked

    # Transport never invents atoms
    accept_b_exists_write(ledger.transport(b_exists, P("/a/b")))  # E: cannot invent write

    # Phase leak prevention: File in ensures never leaks into entry Checked or Believed
    ensures_file = P("/a/b").requires(Exists, Readable).ensures(File)
    accept_b_exists_read_file(ledger.record(ensures_file.checked()))  # E: ensures File must not leak

    # Believed is not a path (no join operator)
    _ = b_exists / "child"  # E: Believed has no / operator

    # StepEvidence phase separation
    step = Step(src=P("/a/b").requires(Exists, Readable).ensures(File, Exists))
    with ledger.run_step(step) as sev:
        accept_c_read(sev.entry_checked(P("/a/b").requires(Exists, Readable)))
        accept_q_exists(sev.exit_confirmed(P("/a/b").ensures(File, Exists)))
        accept_c_read(sev.exit_confirmed(P("/a/b").ensures(File, Exists)))  # E: exit Confirmed is not Checked
        accept_q_exists(sev.entry_checked(P("/a/b").requires(Exists, Readable)))  # E: entry Checked is not Confirmed
    _ = b_absent
'''


def marked(source: str, checker: str) -> set[int]:
    return {
        i
        for i, line in enumerate(source.splitlines(), 1)
        if "# E:" in line or f"# E-{checker}:" in line
    }


def main() -> int:
    ok = True
    with tempfile.TemporaryDirectory(prefix="wend_ef_check_") as tmp:
        sample_path = Path(tmp) / "ef_sample.py"
        sample_path.write_text(SAMPLE)
        for checker, version in (("pyright", PYRIGHT), ("ty", TY)):
            got = all_errors(checker, [sample_path], cwd=Path(tmp)).get(
                sample_path.name, set()
            )
            want = marked(SAMPLE, checker)
            missing = sorted(want - got)
            extra = sorted(got - want)
            status = "ok" if not (missing or extra) else "MISMATCH"
            ok &= status == "ok"
            print(f"{checker:8s} ({version})  {status}  expected {len(want)}, got {len(got)}")
            if missing:
                print(f"  MISSING (unsound acceptances!): {missing}")
                lines = SAMPLE.splitlines()
                for ln in missing:
                    print(f"    L{ln}: {lines[ln - 1]}")
            if extra:
                print(f"  UNEXPECTED (false rejections!): {extra}")
                lines = SAMPLE.splitlines()
                for ln in extra:
                    print(f"    L{ln}: {lines[ln - 1]}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

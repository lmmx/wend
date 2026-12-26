"""Static type soundness check for `wend._experimental.invalidation`.

Checks both positive (valid entailments, beliefs, causal brackets, phase
separation, contravariance) and negative (forging, phase leaks, cross-type
confusion, IsFile retention, dynamic subsetting, non-path operations,
`ensures(File)` leaking into entry belief) cases under BOTH pinned
`pyright@1.1.414` and `ty@1.5.0` via `experiments/typed_core/checkers.py`.

    uv run --no-sync python experiments/typed_core/invalidation_check.py

Exits 0 iff both checkers report errors on every `# E:` line and zero errors on
all other lines.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

from checkers import PYRIGHT, TY, all_errors


SAMPLE = '''\
import os
from pathlib import Path
from typing import Literal, Never

from wend import (
    Absent,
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
from wend._experimental.invalidation import (
    Belief,
    CausalBracket,
    CausalLedger,
    entail_dir,
    entail_exists,
)


def accept_c_exists(ev: Checked[Literal["exists"], Unspecified]) -> None: ...
def accept_c_exists_file(ev: Checked[Literal["exists"], IsFile]) -> None: ...
def accept_c_dir(ev: Checked[Literal["exists", "dir"], Unspecified]) -> None: ...
def accept_c_dir_file(ev: Checked[Literal["exists", "dir"], IsFile]) -> None: ...
def accept_q_exists(ev: Confirmed[Literal["exists"], Unspecified]) -> None: ...
def accept_q_dir(ev: Confirmed[Literal["exists", "dir"], Unspecified]) -> None: ...
def accept_q_read(ev: Confirmed[Literal["read"], Unspecified]) -> None: ...
def accept_c_read(ev: Checked[Literal["read"], Unspecified]) -> None: ...
def accept_b_never(b: Belief[Never, Unspecified]) -> None: ...
def accept_b_exists(b: Belief[Literal["exists"], Unspecified]) -> None: ...
def accept_b_dir(b: Belief[Literal["dir"], Unspecified]) -> None: ...
def accept_b_exists_dir(b: Belief[Literal["exists", "dir"], Unspecified]) -> None: ...
def accept_b_read(b: Belief[Literal["read"], Unspecified]) -> None: ...
def accept_b_absent(b: Belief[Literal["absent"], Unspecified]) -> None: ...
def accept_b_write(b: Belief[Literal["write"], Unspecified]) -> None: ...
def accept_b_file_read(b: Belief[Literal["file", "read"], IsFile]) -> None: ...
def accept_b_exists_read(b: Belief[Literal["exists", "read"], Unspecified]) -> None: ...


def check_positive(
    ledger: CausalLedger,
    brk: CausalBracket,
    c_read: Checked[Literal["read"], Unspecified],
    c_read_file: Checked[Literal["read", "file"], IsFile],
    c_list: Checked[Literal["list"], Unspecified],
    c_list_dir: Checked[Literal["list", "dir"], Unspecified],
    q_read: Confirmed[Literal["read"], Unspecified],
    q_read_file: Confirmed[Literal["read", "file"], IsFile],
    q_list: Confirmed[Literal["list"], Unspecified],
    q_list_dir: Confirmed[Literal["list", "dir"], Unspecified],
) -> None:
    # Same-phase entailment preserves phase and drops IsFile
    accept_c_exists(entail_exists(c_read))
    accept_c_exists(entail_exists(c_read_file))
    accept_c_dir(entail_dir(c_list))
    accept_c_dir(entail_dir(c_list_dir))
    accept_q_exists(entail_exists(q_read))
    accept_q_exists(entail_exists(q_read_file))
    accept_q_dir(entail_dir(q_list))
    accept_q_dir(entail_dir(q_list_dir))

    # Recording Checked / Confirmed yields Belief with preserved static atoms
    b_read = ledger.record(c_read_file, bracket=brk)
    accept_b_file_read(b_read)
    accept_b_read(b_read)

    # Dynamic subsetting drops static atom claims to Never
    b_sub = ledger.record(c_read_file, bracket=brk, atoms=frozenset({"read"}))
    accept_b_never(b_sub)

    # observe() separates requires vs ensures phases
    expr = P("/a/b").requires(Exists, Readable).ensures(Absent, File)
    b_in = ledger.observe(expr)
    accept_b_exists_read(b_in)
    accept_b_exists(b_in)
    accept_b_read(b_in)
    b_out = ledger.observe(expr, phase="ensures")
    accept_b_absent(b_out)

    # Ancestor derivation returns Belief[Literal["exists", "dir"], Unspecified]
    anc = ledger.derive_ancestor_dir(b_read, P("/a"))
    accept_b_exists_dir(anc)
    accept_b_exists(anc)
    accept_b_dir(anc)

    # Snapshot returns Belief[Never, Unspecified]
    snap = ledger.record_snapshot("/a", frozenset({"listing"}), bracket=brk)
    accept_b_never(snap)

    # Forged Belief carries Never
    forged = Belief(Path("/a"), frozenset({"exists"}))
    accept_b_never(forged)

    # Bracket context manager
    with ledger.bracket() as win:
        _ = win.bracket

    # Step execution
    step = Step(src=expr)
    with ledger.run_step(step) as entry:
        _ = entry["src"]


def check_negative(
    ledger: CausalLedger,
    brk: CausalBracket,
    c_read: Checked[Literal["read"], Unspecified],
    c_read_file: Checked[Literal["read", "file"], IsFile],
    c_list: Checked[Literal["list"], Unspecified],
    c_exists: Checked[Literal["exists"], Unspecified],
    c_write: Checked[Literal["write"], Unspecified],
    c_absent: Checked[Literal["absent"], Unspecified],
    q_read: Confirmed[Literal["read"], Unspecified],
    q_list: Confirmed[Literal["list"], Unspecified],
    b_read: Belief[Literal["read"], Unspecified],
    b_write: Belief[Literal["write"], Unspecified],
    b_absent: Belief[Literal["absent"], Unspecified],
    b_file_read: Belief[Literal["file", "read"], IsFile],
) -> None:
    # 1. Forged Belief cannot claim any atom
    accept_b_exists(Belief(Path("/a")))  # E: forged empty Belief as exists
    accept_b_exists(Belief(Path("/a"), frozenset({"exists"})))  # E: forged Belief with atoms as exists
    accept_b_read(Belief(Path("/a"), frozenset({"read"})))  # E: forged Belief as read

    # 2. Forged Checked cannot pass entailment
    accept_c_exists(entail_exists(Checked(Path("/a"))))  # E: forged Checked into entail_exists
    accept_c_dir(entail_dir(Checked(Path("/a"))))  # E: forged Checked into entail_dir

    # 3. Cross-phase Checked <-> Confirmed separation
    accept_q_exists(entail_exists(c_read))  # E: Checked entailment as Confirmed
    accept_c_exists(entail_exists(q_read))  # E: Confirmed entailment as Checked
    accept_q_dir(entail_dir(c_list))  # E: Checked dir entailment as Confirmed
    accept_c_dir(entail_dir(q_list))  # E: Confirmed dir entailment as Checked

    # 4. IsFile never retained across entailment
    accept_c_exists_file(entail_exists(c_read_file))  # E: IsFile retained across entail_exists
    accept_c_dir_file(entail_dir(c_list))  # E: IsFile retained across entail_dir

    # 5. Unjustified entailment
    accept_c_exists(entail_exists(c_exists))  # E: entail_exists requires read, not exists
    accept_c_exists(entail_exists(c_write))  # E: entail_exists rejects write
    accept_c_exists(entail_exists(c_absent))  # E: entail_exists rejects absent
    accept_c_dir(entail_dir(c_exists))  # E: entail_dir requires list, not exists
    accept_c_dir(entail_dir(c_read))  # E: entail_dir requires list, not read

    # 6. Belief is NOT historical Checked or Confirmed
    accept_c_read(b_read)  # E: Belief passed as Checked
    accept_q_read(b_read)  # E: Belief passed as Confirmed
    accept_c_exists(entail_exists(b_read))  # E: Belief passed into entail_exists

    # 7. Dynamic atoms= subsetting drops static atom claims
    sub = ledger.record(c_read_file, bracket=brk, atoms=frozenset({"read"}))
    accept_b_read(sub)  # E: subsetted Belief retains read
    accept_b_file_read(sub)  # E: subsetted Belief retains file/IsFile

    # 8. observe() phase separation and no ensures(File) leak
    expr = P("/a/b").requires(Exists, Readable).ensures(Absent, File)
    b_in = ledger.observe(expr)
    accept_b_absent(b_in)  # E: ensures(Absent) leaked into entry Belief
    b_in_file: Belief[Literal["exists", "read"], IsFile] = b_in  # E: ensures(File) leaked into entry IsFile
    b_out = ledger.observe(expr, phase="ensures")
    accept_b_read(b_out)  # E: requires(Readable) leaked into exit Belief

    # 9. Ancestor derivation rejects non-existence atoms and never grants read/write/absent
    ledger.derive_ancestor_dir(b_write, P("/a"))  # E: derive_ancestor_dir rejects write
    ledger.derive_ancestor_dir(b_absent, P("/a"))  # E: derive_ancestor_dir rejects absent
    ledger.derive_ancestor_dir(c_read, P("/a"))  # E: derive_ancestor_dir expects Belief, not Checked
    anc = ledger.derive_ancestor_dir(b_read, P("/a"))
    accept_b_read(anc)  # E: ancestor derivation does not grant read
    accept_b_write(anc)  # E: ancestor derivation does not grant write
    accept_b_absent(anc)  # E: ancestor derivation does not grant absent

    # 10. Snapshot never claims static atoms
    snap = ledger.record_snapshot("/a", frozenset({"listing"}), bracket=brk)
    accept_b_exists(snap)  # E: snapshot Belief cannot claim static exists

    # 11. Belief is not a path
    _ = b_read / "child"  # E: Belief has no __truediv__
    os.fspath(b_read)  # E: Belief has no __fspath__
    open(b_read)  # E: Belief cannot be passed to open()

    # 12. Unused bindings warning suppression
    _ = (b_file_read, c_read_file, accept_b_dir, Dir, Listable)
'''


def main() -> int:
    expected = {
        i for i, line in enumerate(SAMPLE.splitlines(), 1) if "# E:" in line
    }
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "invalidation_sample.py"
        path.write_text(SAMPLE)
        ok = True
        for checker, pin in (("pyright", PYRIGHT), ("ty", TY)):
            got = all_errors(checker, [path]).get(path.name, set())
            missed = sorted(expected - got)
            extra = sorted(got - expected)
            status = "ok" if not missed and not extra else "FAIL"
            print(f"{pin}: {status} — expected {len(expected)}, got {len(got)}")
            if missed:
                print(f"  missed # E: lines: {missed}")
                for ln in missed:
                    print(f"    {ln}: {SAMPLE.splitlines()[ln - 1]}")
            if extra:
                print(f"  unexpected errors: {extra}")
                for ln in extra:
                    print(f"    {ln}: {SAMPLE.splitlines()[ln - 1]}")
            if status != "ok":
                ok = False
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

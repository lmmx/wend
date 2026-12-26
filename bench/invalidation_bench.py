"""Benchmarks and complexity pricing for ``wend._experimental.invalidation``.

Run with:
    uv run --no-sync python bench/invalidation_bench.py

Measures:
1. ``RegionIndex`` vs linear scan per-mutation latency at N = 100, 1,000, 5,000.
2. Wikidata ``WRITE -> ReplaceSweep rerun -> COLLECT`` pipeline timing and precision.
3. NYC Taxi ``partition -> compact -> purge`` pipeline across 144 runs.
4. Independent small-world operational model false-belief rates under declared
   assumptions vs dropping each assumption one by one.
"""

from __future__ import annotations

import random
import sys
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from wend import P, Param, Segment, T
from wend._experimental.invalidation import (
    CausalBracket,
    CausalLedger,
    FamilyRegion,
    PlatformModel,
)
from wend._kinds import Checked


# ---------------------------------------------------------------------------
# Minimal standalone small-world FS (mirrors tests/invalidation_test.py)
# ---------------------------------------------------------------------------


@dataclass
class _Inode:
    ino: int
    kind: str
    mode: int = 0o644
    content: bytes = b""
    target: str = ""
    entries: dict[str, int] = field(default_factory=dict)


class _SmallWorldFS:
    def __init__(self, platform: str = "posix_cs") -> None:
        self.platform = platform
        self._next = 1
        self._inodes: dict[int, _Inode] = {}
        self.root = self._alloc("dir", mode=0o755)
        self._mounts: list[tuple[tuple[str, ...], int]] = []

    def _alloc(self, kind: str, *, mode: int = 0o644, content: bytes = b"", target: str = "") -> int:
        ino = self._next
        self._next += 1
        self._inodes[ino] = _Inode(ino, kind, mode, content, target)
        return ino

    def _key(self, seg: str) -> str:
        if self.platform == "posix_cs":
            return seg
        if self.platform == "windows":
            s = seg.rstrip(" .") if seg not in (".", "..") else seg
            return "".join(c.upper() if len(c.upper()) == 1 else c for c in s)
        nfd = unicodedata.normalize("NFD", seg)
        return "".join(c.upper() if len(c.upper()) == 1 else c for c in nfd)

    def _split(self, path: str) -> list[str]:
        s = path.replace("\\", "/") if self.platform == "windows" else path
        parts = [p for p in s.split("/") if p and p != "."]
        if self.platform == "windows":
            parts = [p.rstrip(" .") if p not in (".", "..") else p for p in parts]
        return parts

    def _lookup(self, dir_ino: int, name: str) -> tuple[str, int] | None:
        k = self._key(name)
        for stored, ino in self._inodes[dir_ino].entries.items():
            if self._key(stored) == k:
                return stored, ino
        return None

    def _walk(self, path: str, *, follow_last: bool = True) -> tuple[int, str, int | None]:
        parts = self._split(path)
        if not parts:
            return self.root, "", self.root
        cur, i, hops = self.root, 0, 0
        for mparts, mino in self._mounts:
            if len(parts) >= len(mparts) and all(
                self._key(parts[k]) == self._key(mparts[k]) for k in range(len(mparts))
            ):
                i, cur = len(mparts), mino
                if i == len(parts):
                    return cur, "", cur
                break
        while i < len(parts):
            seg = parts[i]
            is_last = i == len(parts) - 1
            hit = self._lookup(cur, seg)
            if hit is None:
                if is_last:
                    return cur, seg, None
                raise FileNotFoundError(path)
            _, cino = hit
            node = self._inodes[cino]
            if node.kind == "symlink" and (not is_last or follow_last):
                hops += 1
                if hops > 16:
                    raise OSError("symlink loop")
                parts = self._split(node.target) + parts[i + 1 :]
                cur, i = self.root, 0
                continue
            if is_last:
                return cur, seg, cino
            cur = cino
            i += 1
        return cur, "", cur

    def mkdir(self, path: str) -> None:
        cur = self.root
        for seg in self._split(path):
            hit = self._lookup(cur, seg)
            if hit is None:
                ino = self._alloc("dir", mode=0o755)
                self._inodes[cur].entries[seg] = ino
                cur = ino
            else:
                cur = hit[1]

    def write(self, path: str, data: bytes) -> None:
        parts = self._split(path)
        if len(parts) > 1:
            self.mkdir("/" + "/".join(parts[:-1]))
        p, leaf, ino = self._walk(path)
        if ino is None:
            new = self._alloc("file", content=data)
            self._inodes[p].entries[leaf] = new
        else:
            self._inodes[ino].content = data

    def unlink(self, path: str) -> None:
        p, leaf, ino = self._walk(path, follow_last=False)
        if ino is None:
            return
        hit = self._lookup(p, leaf)
        if hit is not None:
            del self._inodes[p].entries[hit[0]]

    def symlink(self, link: str, target: str) -> None:
        parts = self._split(link)
        if len(parts) > 1:
            self.mkdir("/" + "/".join(parts[:-1]))
        p, leaf, ino = self._walk(link, follow_last=False)
        if ino is not None:
            self.unlink(link)
        self._inodes[p].entries[leaf] = self._alloc("symlink", mode=0o777, target=target)

    def hardlink(self, src: str, dst: str) -> None:
        _, _, sino = self._walk(src, follow_last=False)
        assert sino is not None
        parts = self._split(dst)
        if len(parts) > 1:
            self.mkdir("/" + "/".join(parts[:-1]))
        p, leaf, _ = self._walk(dst, follow_last=False)
        self._inodes[p].entries[leaf] = sino

    def bind_mount(self, mnt: str, target: str) -> None:
        _, _, tino = self._walk(target)
        assert tino is not None
        self._mounts.append((tuple(self._split(mnt)), tino))

    def rename(self, src: str, dst: str) -> None:
        sp, sleaf, sino = self._walk(src, follow_last=False)
        if sino is None:
            return
        dparts = self._split(dst)
        if len(dparts) > 1:
            self.mkdir("/" + "/".join(dparts[:-1]))
        dp, dleaf, dino = self._walk(dst, follow_last=False)
        shit = self._lookup(sp, sleaf)
        assert shit is not None
        if sp == dp and self._key(sleaf) == self._key(dleaf):
            del self._inodes[sp].entries[shit[0]]
            self._inodes[dp].entries[dleaf] = sino
            return
        del self._inodes[sp].entries[shit[0]]
        if dino is not None:
            dhit = self._lookup(dp, dleaf)
            if dhit is not None:
                del self._inodes[dp].entries[dhit[0]]
        self._inodes[dp].entries[dleaf] = sino

    def exists(self, path: str) -> bool:
        try:
            _, _, ino = self._walk(path)
            return ino is not None
        except OSError:
            return False

    def content(self, path: str) -> bytes | None:
        try:
            _, _, ino = self._walk(path)
            return None if ino is None else self._inodes[ino].content
        except OSError:
            return None


# ---------------------------------------------------------------------------
# Benchmarks
# ---------------------------------------------------------------------------


def bench_index_vs_linear() -> None:
    print("== 1. RegionIndex vs linear scan (exact path mutations) ==")
    for n in (100, 1_000, 5_000):
        muts = 100
        timings: dict[bool, float] = {}
        for use_index in (True, False):
            ledger = CausalLedger(platform="posix_cs", use_index=use_index)
            for i in range(n):
                p = Path(f"/lake/bucket_{i // 20:03d}/sub_{i % 5}/file_{i}.parquet")
                ledger.record(Checked(p, frozenset({"exists", "file"}), epoch=0))
            t0 = time.perf_counter()
            for j in range(muts):
                idx = (j * 37) % n
                p = Path(f"/lake/bucket_{idx // 20:03d}/sub_{idx % 5}/file_{idx}.parquet")
                ledger.mutate(p, ("write",))
            elapsed_us = (time.perf_counter() - t0) * 1e6 / muts
            timings[use_index] = elapsed_us
        speedup = timings[False] / timings[True]
        print(
            f"  N={n:5d}: indexed={timings[True]:7.1f} us/mut  "
            f"linear={timings[False]:8.1f} us/mut  speedup={speedup:5.2f}x"
        )


def bench_wikidata_pipeline() -> None:
    print("\n== 2. Wikidata WRITE -> ReplaceSweep rerun -> COLLECT ==")
    chunk = Param("chunk", type=int)
    table = Segment("table", choices=("claims", "entities", "labels", "descriptions"))
    ext = Segment("ext", choices=("parquet", "json"))
    main_dir = Path("/wd/20260101/data")
    main_data = P(main_dir)
    routed_tables = main_data / "routed" / table / T(t"chunk_{chunk}.{ext}")
    routed_part = main_data / "routed" / T(t"chunk_{chunk}.parquet")
    data_tables = main_data / table / T(t"chunk_{chunk}.{ext}")

    for n_chunks in (16, 64, 128):
        ledger = CausalLedger(platform="posix_cs")
        t0 = time.perf_counter()
        by_chunk: dict[int, list] = {}
        for c in range(n_chunks):
            bs = [
                ledger.record(
                    Checked(main_dir / f"routed/chunk_{c}.parquet", frozenset({"file", "exists"}), epoch=ledger.version),
                    target=routed_part.bind(chunk=c),
                )
            ]
            for tbl in ("claims", "entities", "labels", "descriptions"):
                e_ext = "parquet" if tbl in ("claims", "entities") else "json"
                bs.append(
                    ledger.record(
                        Checked(main_dir / f"routed/{tbl}/chunk_{c}.{e_ext}", frozenset({"file", "exists"}), epoch=ledger.version),
                        target=routed_tables.bind(chunk=c, table=tbl, ext=e_ext),
                    )
                )
            by_chunk[c] = bs
        refs = ledger.record(
            Checked(main_dir.parent / "claims_refs/10-Q1-Q9.parquet", frozenset({"file", "exists"}), epoch=ledger.version)
        )

        # Rerun ReplaceSweep on 25% of chunks
        swept_revoked = 0
        for c in range(0, n_chunks, 4):
            r1 = ledger.replace_sweep(routed_tables, {"chunk": c}, open_params={"table", "ext"})
            r2 = ledger.replace_sweep(routed_part, {"chunk": c})
            swept_revoked += len(r1.revoked_ids) + len(r2.revoked_ids)

        # COLLECT moves remaining chunks to data/
        move_revoked = 0
        for c in range(n_chunks):
            r = ledger.move(
                FamilyRegion(routed_tables, {"chunk": c}, frozenset({"table", "ext"}), frozenset({"delete", "rename"})),
                FamilyRegion(data_tables, {"chunk": c}, frozenset({"table", "ext"}), frozenset({"create", "write", "rename"})),
            )
            r_p = ledger.move(
                main_dir / f"routed/chunk_{c}.parquet",
                main_dir / f"chunk_{c}.parquet",
            )
            move_revoked += len(r.revoked_ids) + len(r_p.revoked_ids)
        ledger.mutate(main_dir / "manifest.jsonl", ("write",))
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert ledger.is_valid(refs)
        print(
            f"  chunks={n_chunks:3d} ({n_chunks * 5 + 1:3d} beliefs): "
            f"{elapsed_ms:6.1f} ms  sweep_revoked={swept_revoked:3d}  "
            f"move_revoked={move_revoked:3d}  refs_spared=True"
        )


def bench_nyc_taxi_144() -> None:
    print("\n== 3. NYC Taxi partition -> compact -> purge (144 runs) ==")
    root = Path("/taxi")
    services = ("green", "yellow")
    # 2 services * 12 months * 6 years = 144 runs
    runs = [(s, y, m) for s in services for y in range(2020, 2026) for m in range(1, 13)]
    assert len(runs) == 144

    ledger = CausalLedger(platform="posix_cs")
    t0 = time.perf_counter()
    raw_b = []
    trip_b = []
    monthly_b = []
    raw_snap_b = []
    for s, y, m in runs:
        raw_p = root / f"raw/{s}/{s}_tripdata_{y:04d}-{m:02d}.parquet"
        trip_p = root / f"trips/service={s}/year={y:04d}/month={m:02d}/from-{y:04d}-{m:02d}.parquet"
        monthly_p = root / f"monthly/{s}/{y:04d}-{m:02d}.parquet"
        raw_b.append(ledger.record(Checked(raw_p, frozenset({"file", "exists", "read"}), epoch=ledger.version)))
        trip_b.append(ledger.record(Checked(trip_p, frozenset({"file", "exists", "read"}), epoch=ledger.version)))
        monthly_b.append(ledger.record(Checked(monthly_p, frozenset({"file", "exists", "read"}), epoch=ledger.version)))
    for s in services:
        raw_snap_b.append(
            ledger.record_snapshot(root / f"raw/{s}", frozenset({"listing"}), bracket=CausalBracket(ledger.version, ledger.version))
        )

    purge_revoked = 0
    for s, y, m in runs:
        raw_p = root / f"raw/{s}/{s}_tripdata_{y:04d}-{m:02d}.parquet"
        purge_revoked += len(ledger.mutate(raw_p, ("delete",)).revoked_ids)

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    trips_alive = sum(1 for b in trip_b if ledger.is_valid(b))
    monthly_alive = sum(1 for b in monthly_b if ledger.is_valid(b))
    raw_alive = sum(1 for b in raw_b if ledger.is_valid(b))
    snaps_alive = sum(1 for b in raw_snap_b if ledger.is_valid(b))
    print(
        f"  144 runs (434 beliefs): {elapsed_ms:6.1f} ms  purge_revoked={purge_revoked}  "
        f"raw_alive={raw_alive}  snaps_alive={snaps_alive}  "
        f"trips_alive={trips_alive}/144  monthly_alive={monthly_alive}/144"
    )


def _eval_scenario(
    label: str,
    ledger_plat: PlatformModel,
    fs_plat: str,
    *,
    drop_closed_world: bool = False,
    drop_no_symlink: bool = False,
    drop_no_hardlink: bool = False,
    drop_no_bind_mount: bool = False,
    epochless_bug: bool = False,
    trials: int = 30,
) -> None:
    paths = [
        "/d/a.csv",
        "/d/A.csv",
        "/d/caf\u00e9.csv",
        "/d/cafe\u0301.csv",
        "/d/straße.csv",
        "/d/STRASSE.csv",
        "/d/sub/x.parquet",
        "/d/sub/y.parquet",
    ]
    false_n = 0
    total_n = 0
    for seed in range(trials):
        rng = random.Random(seed)
        fs = _SmallWorldFS(fs_plat)
        ledger = CausalLedger(platform=ledger_plat)
        fs.mkdir("/d/sub")
        if drop_no_symlink:
            fs.write("/alt/x.parquet", b"alt")
            fs.symlink("/d/linkdir", "/alt")
        if drop_no_hardlink:
            fs.write("/d/hl1.bin", b"v0")
            fs.hardlink("/d/hl1.bin", "/d/hl2.bin")
        if drop_no_bind_mount:
            fs.mkdir("/mnt_a")
            fs.bind_mount("/mnt_b", "/mnt_a")
            fs.write("/mnt_a/s.bin", b"s0")

        tracked: list[tuple[object, bytes | None]] = []
        for _ in range(35):
            act = rng.choice(["write", "delete", "rename", "obs"])
            p = rng.choice(paths)
            if act == "write":
                fs.write(p, f"v{rng.randint(1, 999)}".encode())
                ledger.mutate(p, ("create", "write"))
            elif act == "delete":
                fs.unlink(p)
                ledger.mutate(p, ("delete",))
            elif act == "rename":
                q = rng.choice(paths)
                if p != q:
                    fs.rename(p, q)
                ledger.move(p, q)
            elif fs.exists(p):
                b = ledger.record(Checked(Path(p), frozenset({"exists"}), epoch=ledger.version))
                tracked.append((b, None))

            if drop_closed_world and rng.random() < 0.35 and fs.exists(p):
                fs.unlink(p)
            if drop_no_symlink and rng.random() < 0.5:
                if fs.exists("/d/linkdir/x.parquet"):
                    b = ledger.record(Checked(Path("/d/linkdir/x.parquet"), frozenset({"exists"}), epoch=ledger.version))
                    tracked.append((b, None))
                fs.symlink("/d/linkdir", "/nonexistent")
            if drop_no_hardlink and rng.random() < 0.5:
                c = fs.content("/d/hl2.bin")
                if c is not None:
                    b = ledger.record(Checked(Path("/d/hl2.bin"), frozenset({"read", "content"}), epoch=ledger.version))
                    tracked.append((b, c))
                fs.write("/d/hl1.bin", f"mut{rng.randint(1, 999)}".encode())
                ledger.mutate("/d/hl1.bin", ("write",))
            if drop_no_bind_mount and rng.random() < 0.5:
                if fs.exists("/mnt_b/s.bin"):
                    b = ledger.record(Checked(Path("/mnt_b/s.bin"), frozenset({"exists"}), epoch=ledger.version))
                    tracked.append((b, None))
                fs.unlink("/mnt_a/s.bin")
                ledger.mutate("/mnt_a/s.bin", ("delete",))
            if epochless_bug and fs.exists(p):
                ev = Checked(Path(p), frozenset({"exists"}), epoch=None)
                fs.unlink(p)
                ledger.mutate(p, ("delete",))
                b = ledger._mint(
                    path=ev.path,
                    atoms=ev.atoms,
                    origin=ev,
                    target=None,
                    version=ledger.version,
                    bases=(),
                    assumptions=frozenset(),
                    rule="buggy_epochless",
                )
                tracked.append((b, None))

            for b, exp in tracked:
                if not ledger.is_valid(b):  # type: ignore[arg-type]
                    continue
                total_n += 1
                if exp is not None:
                    if fs.content(str(b.path)) != exp:  # type: ignore[attr-defined]
                        false_n += 1
                elif not fs.exists(str(b.path)):  # type: ignore[attr-defined]
                    false_n += 1

    pct = (100.0 * false_n / total_n) if total_n else 0.0
    print(f"  {label:<42} {false_n:5d} / {total_n:6d}  ({pct:5.2f}%)")


def bench_small_world_table() -> None:
    print("\n== 4. Small-world false-belief rates (30 trials x 35 ops) ==")
    _eval_scenario("posix_cs on posix_cs (assumptions hold)", "posix_cs", "posix_cs")
    _eval_scenario("windows on windows (assumptions hold)", "windows", "windows")
    _eval_scenario("macos_apfs_ci on macos (assumptions hold)", "macos_apfs_ci", "macos_apfs_ci")
    _eval_scenario("drop closed_world (external delete)", "posix_cs", "posix_cs", drop_closed_world=True)
    _eval_scenario("drop no_symlink_redirection", "posix_cs", "posix_cs", drop_no_symlink=True)
    _eval_scenario("drop no_hardlink_aliasing (content)", "posix_cs", "posix_cs", drop_no_hardlink=True)
    _eval_scenario("drop no_bind_mount_aliasing", "posix_cs", "posix_cs", drop_no_bind_mount=True)
    _eval_scenario("wrong platform: posix_cs on windows", "posix_cs", "windows")
    _eval_scenario("wrong platform: posix_cs on macos_apfs_ci", "posix_cs", "macos_apfs_ci")
    _eval_scenario("PR #165 bug: epochless record after del", "posix_cs", "posix_cs", epochless_bug=True)


def main() -> int:
    bench_index_vs_linear()
    bench_wikidata_pipeline()
    bench_nyc_taxi_144()
    bench_small_world_table()
    return 0


if __name__ == "__main__":
    sys.exit(main())

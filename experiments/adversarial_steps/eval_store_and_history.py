"""Honest evaluation of two open proposals from ``docs/journal/2026-12-26-data-steps.md`` §7:

1. ETag-based retention on ``FsspecFS`` stores (under explicit assumption
   ``"strong etag / immutable version"``).
2. Minimal durable JSONL ``History`` log for restartable pipelines such as
   ``wikidata-pq``.

Both prototypes live solely inside ``experiments/adversarial_steps/`` and are
tested against adversarial cases so we can evaluate honestly whether each earns
its keep.
"""

from __future__ import annotations

import hashlib
import json
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from wend import Exists, File, P, Param, Step
from wend.fs import FsspecFS

from ._loader import default_ds, load_patched_data_steps


# -- 1. ETag-based FsspecFS retention -----------------------------------------


class MockObjectStore:
    """Minimal fsspec-like in-memory store with configurable ETag / version semantics.

    ``mode`` controls metadata fidelity:
    - ``"strong_etag"``: strong content/version ETag + monotonic version_id;
    - ``"weak_etag"``: weak/unchanged ETag (``W/"same"``) across same-size overwrites;
    - ``"missing_etag"``: mimics ``fsspec.MemoryFileSystem`` (no ETag/version/mtime);
    - ``"overwrite_same_md5"``: MD5 ETag stays identical on same-byte rewrite (e.g.
      metadata rewrite or identical re-upload without version_id).
    """

    protocol = "mock"

    def __init__(self, mode: str = "strong_etag") -> None:
        self.mode = mode
        self._data: dict[str, bytes] = {}
        self._ver: dict[str, int] = {}
        self._next_ver = 1
        self._lock = threading.Lock()

    def _strip_protocol(self, path: str) -> str:
        return path

    def invalidate_cache(self) -> None:
        return None

    def put(self, path: str, data: bytes) -> None:
        with self._lock:
            self._data[path] = data
            self._ver[path] = self._next_ver
            self._next_ver += 1

    def delete(self, path: str) -> None:
        with self._lock:
            self._data.pop(path, None)
            self._ver.pop(path, None)

    def info(self, path: str) -> dict[str, Any]:
        with self._lock:
            if path not in self._data:
                raise FileNotFoundError(path)
            raw = self._data[path]
            ver = self._ver[path]
        base: dict[str, Any] = {
            "name": path,
            "size": len(raw),
            "type": "file",
        }
        if self.mode == "strong_etag":
            base["ETag"] = f'"{hashlib.sha256(raw).hexdigest()[:16]}-{ver}"'
            base["version_id"] = str(ver)
        elif self.mode == "weak_etag":
            base["ETag"] = f'W/"size-{len(raw)}"'
        elif self.mode == "overwrite_same_md5":
            base["ETag"] = f'"{hashlib.md5(raw).hexdigest()}"'
        # "missing_etag" leaves base as {name, size, type}
        return base

    def exists(self, path: str) -> bool:
        with self._lock:
            return path in self._data

    def isfile(self, path: str) -> bool:
        return self.exists(path)

    def isdir(self, path: str) -> bool:
        return False

    def ls(self, path: str, detail: bool = True) -> list[Any]:
        return []

    def makedirs(self, path: str, exist_ok: bool = True) -> None:
        return None


def _etag_patched_data_steps() -> Any:
    """Minimal patch trusting strong, non-weak ETag + version_id on stores."""
    old = """    if before[0] == "store":  # one that says the same may have been written again
        return "unknown" if before == after else "changed\""""
    new = """    if before[0] == "store":
        if before != after:
            return "changed"
        # _SAID indices (+1 for "store" tag): ETag=2, etag=3, generation=4,
        # version_id=5, VersionId=6. Trust only strong (non-W/) opaque versions
        # or version_id/generation, never size/mtime alone.
        strong_ver = any(
            v != "None" and not v.startswith("W/")
            for v in before[2:7]
        )
        return "unchanged" if strong_ver else "unknown\""""
    return load_patched_data_steps([(old, new)], module_name="_wend_ds_etag_patch")


@dataclass(frozen=True)
class ETagEvalResult:
    mode: str
    baseline_keep: str
    patched_keep: str
    patched_same_size_rewrite: str
    baseline_gather_ok: bool
    patched_gather_ok: bool
    note: str


def evaluate_etag_retention() -> list[ETagEvalResult]:
    """Compare baseline vs ETag-patched ``data_steps`` across four store modes."""
    base_ds = default_ds()
    etag_ds = _etag_patched_data_steps()
    results: list[ETagEvalResult] = []
    notes = {
        "strong_etag": (
            "Patched turns keep() from Unverified -> Retained and allows gather(); "
            "same-size rewrite moves version_id and gives Produced. Safe ONLY with "
            "explicit 'strong versioned ETag' assumption."
        ),
        "weak_etag": (
            "Patched refuses W/ weak ETags -> stays Unverified; same-size rewrite "
            "is NOT falsely marked unchanged."
        ),
        "missing_etag": (
            "Matches fsspec.MemoryFileSystem: no ETag/version_id, so patched stays "
            "Unverified (no false Retained)."
        ),
        "overwrite_same_md5": (
            "Same-byte rewrite preserves MD5 ETag: patched returns Retained even "
            "though an overwrite occurred (wait: content identical, write event "
            "masked — violates T1/T2 'no write' if strong version_id is absent!)."
        ),
    }

    for mode in ("strong_etag", "weak_etag", "missing_etag", "overwrite_same_md5"):
        store = MockObjectStore(mode=mode)
        store.put("bucket/out.csv", b"AAAA")
        ffs = FsspecFS(store)
        port = P("bucket/out.csv").ensures(File, Exists)
        step = Step(out=port)

        # Baseline keep
        rb = base_ds.Runs(step, key=[])
        hb = base_ds.History()
        with rb.enter(fs=ffs, history=hb) as r:
            r.keep(port)
        b_keep = type(r.receipt.outcomes[0]).__name__
        try:
            hb.gather(rb, port, [{}])
            b_gather = True
        except base_ds.UnsettledError:
            b_gather = False

        # Patched keep
        rp = etag_ds.Runs(step, key=[])
        hp = etag_ds.History()
        with rp.enter(fs=ffs, history=hp) as r2:
            r2.keep(port)
        p_keep = type(r2.receipt.outcomes[0]).__name__
        try:
            hp.gather(rp, port, [{}])
            p_gather = True
        except etag_ds.UnsettledError:
            p_gather = False

        # Patched same-size rewrite (different bytes for strong/weak/missing;
        # identical bytes for overwrite_same_md5 to expose the write-event blind spot)
        payload = b"AAAA" if mode == "overwrite_same_md5" else b"BBBB"
        try:
            with rp.enter(fs=ffs, history=hp) as r3:
                store.put("bucket/out.csv", payload)
            p_rw = type(r3.receipt.outcomes[0]).__name__
        except Exception as exc:
            p_rw = f"{type(exc).__name__} (false unchanged)"

        results.append(
            ETagEvalResult(
                mode=mode,
                baseline_keep=b_keep,
                patched_keep=p_keep,
                patched_same_size_rewrite=p_rw,
                baseline_gather_ok=b_gather,
                patched_gather_ok=p_gather,
                note=notes[mode],
            )
        )
    return results


# -- 2. Minimal durable JSONL History log -------------------------------------


class DurableHistoryLog:
    """Prototype append-only JSONL log for cross-process / restart ``History``.

    Demonstrates both what works (clean restart preserves run order and doubts
    for known steps) and why naive persistence is fragile (torn tail lines,
    external edits while offline, unlogged concurrent processes, missing
    ``stat`` re-verification on reload).
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self.lock = threading.Lock()
        self.events: list[dict[str, Any]] = []
        self.torn_lines = 0

    def append(self, event: dict[str, Any]) -> None:
        line = json.dumps(event, separators=(",", ":")) + "\n"
        with self.lock, self.path.open("a", encoding="utf-8") as f:
            f.write(line)
            f.flush()
        self.events.append(event)

    @classmethod
    def load(cls, path: Path) -> DurableHistoryLog:
        log = cls(path)
        if not path.exists():
            return log
        for raw in path.read_text(encoding="utf-8").splitlines():
            if not raw.strip():
                continue
            try:
                log.events.append(json.loads(raw))
            except json.JSONDecodeError:
                log.torn_lines += 1
        return log

    def latest_sealed(self, step: str, key: str) -> dict[str, Any] | None:
        found: dict[str, Any] | None = None
        for ev in self.events:
            if ev.get("step") == step and ev.get("key") == key:
                if ev.get("event") == "seal":
                    found = ev
                elif ev.get("event") == "abort":
                    found = None
        return found

    def stands_against_log(self, step: str, key: str, touched_paths: set[str]) -> bool:
        """Check whether any later logged run declared a change overlapping ``touched_paths``."""
        target = self.latest_sealed(step, key)
        if target is None:
            return False
        target_seq = target["seq"]
        for ev in self.events:
            if ev["seq"] <= target_seq:
                continue
            if ev.get("event") in ("enter", "seal", "abort"):
                if set(ev.get("changes", ())) & touched_paths:
                    return False
        return True

    def verify_stat_snapshot(self, ev: dict[str, Any]) -> bool:
        """Re-stat paths recorded at seal time to detect offline external mutation."""
        for p_str, snap in ev.get("stats", {}).items():
            p = Path(p_str)
            if not p.exists():
                return False
            st = p.stat()
            if [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns] != snap[:4]:
                return False
        return True


@dataclass(frozen=True)
class PersistenceEvalResult:
    scenario: str
    log_says_stands: bool
    disk_matches_seal: bool
    torn_lines: int
    verdict: str


def evaluate_durable_history() -> list[PersistenceEvalResult]:
    """Evaluate a minimal durable JSONL history log on 4 restart scenarios."""
    results: list[PersistenceEvalResult] = []
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)

        # Scenario 1: Clean restart, no changes while stopped.
        d1 = base / "s1"
        d1.mkdir()
        f1 = d1 / "chunk_0.parquet"
        f1.write_text("chunk0")
        st1 = f1.stat()
        log1_path = d1 / "history.jsonl"
        log1 = DurableHistoryLog(log1_path)
        log1.append(
            {
                "seq": 1,
                "event": "seal",
                "step": "write_chunk",
                "key": "0",
                "changes": [str(f1)],
                "stats": {
                    str(f1): [st1.st_dev, st1.st_ino, st1.st_size, st1.st_mtime_ns, st1.st_ctime_ns]
                },
            }
        )
        reloaded1 = DurableHistoryLog.load(log1_path)
        ev1 = reloaded1.latest_sealed("write_chunk", "0")
        assert ev1 is not None
        results.append(
            PersistenceEvalResult(
                scenario="clean_restart_unchanged",
                log_says_stands=reloaded1.stands_against_log("write_chunk", "0", {str(f1)}),
                disk_matches_seal=reloaded1.verify_stat_snapshot(ev1),
                torn_lines=reloaded1.torn_lines,
                verdict="OK: preserves receipt across clean restart when closed world holds",
            )
        )

        # Scenario 2: External edit while process was stopped.
        d2 = base / "s2"
        d2.mkdir()
        f2 = d2 / "chunk_0.parquet"
        f2.write_text("chunk0")
        st2 = f2.stat()
        log2_path = d2 / "history.jsonl"
        log2 = DurableHistoryLog(log2_path)
        log2.append(
            {
                "seq": 1,
                "event": "seal",
                "step": "write_chunk",
                "key": "0",
                "changes": [str(f2)],
                "stats": {
                    str(f2): [st2.st_dev, st2.st_ino, st2.st_size, st2.st_mtime_ns, st2.st_ctime_ns]
                },
            }
        )
        # Process stopped; external writer mutates f2!
        time.sleep(0.01)
        f2.write_text("CORRUPTED_OFFLINE")
        reloaded2 = DurableHistoryLog.load(log2_path)
        ev2 = reloaded2.latest_sealed("write_chunk", "0")
        assert ev2 is not None
        results.append(
            PersistenceEvalResult(
                scenario="offline_external_mutation",
                log_says_stands=reloaded2.stands_against_log("write_chunk", "0", {str(f2)}),
                disk_matches_seal=reloaded2.verify_stat_snapshot(ev2),
                torn_lines=reloaded2.torn_lines,
                verdict="FRAGILE: log alone falsely reports stands=True; stat re-check catches it",
            )
        )

        # Scenario 3: Crash leaves a torn JSONL tail line for a later abort/write.
        d3 = base / "s3"
        d3.mkdir()
        f3 = d3 / "chunk_0.parquet"
        f3.write_text("v1")
        st3 = f3.stat()
        log3_path = d3 / "history.jsonl"
        log3 = DurableHistoryLog(log3_path)
        log3.append(
            {
                "seq": 1,
                "event": "seal",
                "step": "write_chunk",
                "key": "0",
                "changes": [str(f3)],
                "stats": {
                    str(f3): [st3.st_dev, st3.st_ino, st3.st_size, st3.st_mtime_ns, st3.st_ctime_ns]
                },
            }
        )
        # Second run crashes mid-append (and overwrote f3 before dying).
        f3.write_text("v2_partial")
        with log3_path.open("a", encoding="utf-8") as fh:
            fh.write('{"seq":2,"event":"enter","step":"write_ch')  # torn!
        reloaded3 = DurableHistoryLog.load(log3_path)
        ev3 = reloaded3.latest_sealed("write_chunk", "0")
        assert ev3 is not None
        results.append(
            PersistenceEvalResult(
                scenario="torn_tail_on_crash",
                log_says_stands=reloaded3.stands_against_log("write_chunk", "0", {str(f3)}),
                disk_matches_seal=reloaded3.verify_stat_snapshot(ev3),
                torn_lines=reloaded3.torn_lines,
                verdict="FRAGILE: silently skipping torn line loses the aborted run's doubt; must refuse entire log on torn tail",
            )
        )

        # Scenario 4: Second uncoordinated process runs without sharing the log.
        d4 = base / "s4"
        d4.mkdir()
        f4 = d4 / "chunk_0.parquet"
        f4.write_text("v1")
        st4 = f4.stat()
        log4_path = d4 / "history.jsonl"
        log4 = DurableHistoryLog(log4_path)
        log4.append(
            {
                "seq": 1,
                "event": "seal",
                "step": "write_chunk",
                "key": "0",
                "changes": [str(f4)],
                "stats": {
                    str(f4): [st4.st_dev, st4.st_ino, st4.st_size, st4.st_mtime_ns, st4.st_ctime_ns]
                },
            }
        )
        # Second process uses the disk (e.g. a different log or in-memory History).
        ds = default_ds()
        root = Param("root")
        port = (P(root) / "chunk_0.parquet").ensures(File, Exists)
        with ds.Runs(Step(out=port), key=["root"]).enter(root=str(d4)) as r_other:
            r_other[port].path.write_text("v2_other_proc")
        reloaded4 = DurableHistoryLog.load(log4_path)
        ev4 = reloaded4.latest_sealed("write_chunk", "0")
        assert ev4 is not None
        results.append(
            PersistenceEvalResult(
                scenario="second_process_unlogged",
                log_says_stands=reloaded4.stands_against_log("write_chunk", "0", {str(f4)}),
                disk_matches_seal=reloaded4.verify_stat_snapshot(ev4),
                torn_lines=reloaded4.torn_lines,
                verdict="FRAGILE: without single-writer flock + closed world across restarts, log misses concurrent process writes",
            )
        )

    return results


if __name__ == "__main__":
    print("=== ETag retention evaluation ===")
    for r in evaluate_etag_retention():
        print(f"  {r.mode}: base_keep={r.baseline_keep} patched_keep={r.patched_keep} patched_rw={r.patched_same_size_rewrite} gather={r.baseline_gather_ok}->{r.patched_gather_ok}")
        print(f"    {r.note}")
    print("\n=== Durable JSONL History evaluation ===")
    for r in evaluate_durable_history():
        print(f"  {r.scenario}: log_stands={r.log_says_stands} disk_ok={r.disk_matches_seal} torn={r.torn_lines}")
        print(f"    {r.verdict}")

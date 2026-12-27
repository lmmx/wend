"""Benchmark and patch prototype for History._since / History.gather / _origins scaling.

Loads `6a685b01:src/wend/_experimental/successor.py` read-only via `git show`
(never modifies `successor.py`), measures baseline wall time for N=20, 60, 120,
250, 500 sequential runs in `History.gather()` and `History.since()`, and
compares against:
  1. `_EventIndex`: events partitioned into open vs closed-sorted-by-`end`
     (queried with `bisect_right(closed_ends, mine.sealing)`).
  2. Prefix-bucketed changer index (`_ChangerIndex`): each `(run, port)` changer
     is pre-normalized once (`_norm_leading_double_slash`) and indexed by its
     literal segment prefix (with a wildcard bucket for non-literal anchors).
  3. Per-`(receipt_port, runs, changer_port)` caching inside `gather()`.

Run with:
    uv run --python 3.14 python experiments/scale_audit/history_scale.py
"""

from __future__ import annotations

import bisect
import subprocess
import sys
import tempfile
import time
import types
from pathlib import Path
from typing import Any

from wend import Exists, File, P, Param, Readable, Step, T
from wend._expr import PathExpr, Root, Seg, _Rel


def _load_successor(ref: str = "6a685b01") -> types.ModuleType:
    src = subprocess.check_output(
        ["git", "show", f"{ref}:src/wend/_experimental/successor.py"], text=True
    )
    mod = types.ModuleType("_successor_m2_ref")
    mod.__package__ = "wend._experimental"
    mod.__file__ = f"<{ref}:successor.py>"
    sys.modules[mod.__name__] = mod
    exec(compile(src, mod.__file__, "exec"), mod.__dict__)
    return mod


def _literal_prefix(e: Any) -> tuple[Any, tuple[str, ...]] | None:
    if not isinstance(e, PathExpr):
        return None
    if isinstance(e.head, Root):
        head: Any = ("root", e.head.anchor)
    elif isinstance(e.head, _Rel):
        head = ("rel",)
    else:
        return None
    segs: list[str] = []
    for p in e.parts:
        if isinstance(p, Seg) and p.literal is not None:
            segs.append(p.literal)
        else:
            break
    return head, tuple(segs)


class _ChangerTrie:
    """Literal-prefix trie over `(end_or_none, run, port, norm_expr)` entries."""

    def __init__(self) -> None:
        self.root: list[Any] = [[], {}]  # [stop_entries, children]
        self.wild: list[tuple[int | None, Any, str, Any]] = []

    def add(
        self,
        prefix: tuple[Any, tuple[str, ...]] | None,
        entry: tuple[int | None, Any, str, Any],
    ) -> None:
        if prefix is None:
            self.wild.append(entry)
            return
        anchor, segs = prefix
        node = self.root
        children = node[1]
        nxt = children.get(anchor)
        if nxt is None:
            nxt = [[], {}]
            children[anchor] = nxt
        node = nxt
        for s in segs:
            children = node[1]
            nxt = children.get(s)
            if nxt is None:
                nxt = [[], {}]
                children[s] = nxt
            node = nxt
        node[0].append(entry)

    def query(
        self,
        prefix: tuple[Any, tuple[str, ...]] | None,
        sealing: int,
        exclude_run: Any,
    ) -> list[tuple[Any, str, Any]]:
        out: list[tuple[Any, str, Any]] = []
        for end, run, q, expr in self.wild:
            if run is not exclude_run and (end is None or end > sealing):
                out.append((run, q, expr))
        if prefix is None:
            # Wildcard query: collect entire trie.
            stack = [self.root]
            while stack:
                cur = stack.pop()
                for end, run, q, expr in cur[0]:
                    if run is not exclude_run and (end is None or end > sealing):
                        out.append((run, q, expr))
                if cur[1]:
                    stack.extend(cur[1].values())
            return out
        anchor, segs = prefix
        node = self.root[1].get(anchor)
        if node is None:
            return out
        for end, run, q, expr in node[0]:
            if run is not exclude_run and (end is None or end > sealing):
                out.append((run, q, expr))
        for s in segs:
            node = node[1].get(s)
            if node is None:
                return out
            for end, run, q, expr in node[0]:
                if run is not exclude_run and (end is None or end > sealing):
                    out.append((run, q, expr))
        stack = list(node[1].values())
        while stack:
            cur = stack.pop()
            for end, run, q, expr in cur[0]:
                if run is not exclude_run and (end is None or end > sealing):
                    out.append((run, q, expr))
            if cur[1]:
                stack.extend(cur[1].values())
        return out


def _build_snapshot_index(
    mod: types.ModuleType, events: dict[int, Any]
) -> dict[str, Any]:
    closed: list[tuple[int, Any]] = []
    open_evs: list[Any] = []
    tries: dict[frozenset[str], _ChangerTrie] = {}
    norm_cache: dict[tuple[int, str], Any] = {}
    pref_cache: dict[tuple[int, str], tuple[Any, tuple[str, ...]] | None] = {}
    for e in events.values():
        if e.began is None:
            continue
        if e.end is None:
            open_evs.append(e)
        else:
            closed.append((e.end, e))
        for verbs in (mod._PUTS, mod._CHANGES):
            trie = tries.setdefault(verbs, _ChangerTrie())
            for q in e.run.runs._changers(verbs):
                ck = (id(e.run), q)
                expr = norm_cache.get(ck)
                if expr is None:
                    expr = mod._norm_leading_double_slash(e.run._bound.paths[q])
                    norm_cache[ck] = expr
                    pref_cache[ck] = _literal_prefix(expr)
                trie.add(pref_cache[ck], (e.end, e.run, q, expr))
    closed.sort(key=lambda pair: pair[0])
    return {
        "closed_ends": [p[0] for p in closed],
        "closed_evs": [p[1] for p in closed],
        "open_evs": open_evs,
        "tries": tries,
        "norm_cache": norm_cache,
        "pref_cache": pref_cache,
    }


def _build_history(
    mod: types.ModuleType, tmp: Path, n: int
) -> tuple[Any, Any, Any, list[dict[str, Any]], list[Any]]:
    k = Param("k", type=int)
    src_e = P(tmp) / "in" / "src.txt"
    dst_e = P(tmp) / "out" / T(t"item_{k}.txt")
    step = Step(
        src=src_e.requires(File, Exists, Readable), out=dst_e.ensures(File, Exists)
    )
    runs = mod.Runs(step, key=("k",))
    src_file = tmp / "in" / "src.txt"
    src_file.parent.mkdir(parents=True, exist_ok=True)
    src_file.write_text("seed\n")

    hist = mod.History()
    keys: list[dict[str, Any]] = []
    receipts: list[Any] = []
    for i in range(n):
        env = {"k": i}
        with runs.enter(env, history=hist) as r:
            p = tmp / "out" / f"item_{i}.txt"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(f"{i}\n")
        receipts.append(r.receipt)
        keys.append(env)
    return hist, runs, step.paths["out"], keys, receipts


def _make_fast_ops(mod: types.ModuleType):
    def fast_since(
        receipt: Any,
        ports: dict[str, frozenset[str]],
        events: dict[int, Any],
        snap: dict[str, Any],
    ) -> tuple[Any, ...]:
        mine = events.get(id(receipt.run))
        if mine is None or mine.sealing is None:
            raise mod.UnsettledError(f"{receipt.run!r} is not of this history")
        if receipt.run._receipt is not receipt:
            raise mod.UnsettledError(f"not the receipt that {receipt.run!r} was given")
        doubts: list[Any] = []
        tries = snap["tries"]
        norm_cache = snap["norm_cache"]
        pref_cache = snap["pref_cache"]
        for p, verbs in ports.items():
            pk = (id(receipt.run), p)
            expr = norm_cache.get(pk)
            if expr is None:
                expr = mod._norm_leading_double_slash(receipt.run._bound.paths[p])
                norm_cache[pk] = expr
                pref_cache[pk] = _literal_prefix(expr)
            trie = tries.get(verbs)
            if trie is not None:
                cands = trie.query(pref_cache[pk], mine.sealing, receipt.run)
            else:
                start = bisect.bisect_right(snap["closed_ends"], mine.sealing)
                cands = [
                    (e.run, q, mod._norm_leading_double_slash(e.run._bound.paths[q]))
                    for e in (*snap["open_evs"], *snap["closed_evs"][start:])
                    if e is not mine
                    for q in e.run.runs._changers(verbs)
                ]
            for y, q, _ in cands:
                if mod._doubtful(receipt, p, y, q):
                    doubts.append(mod.Doubt(p, y, q))
        return tuple(doubts)

    def fast_gather(self: Any, runs: Any, port: Any, of: Any) -> Any:
        name = runs._names(port)
        asked = [runs._env(mapping, {}) for mapping in of]
        if not asked:
            raise ValueError("gather: no runs were given")
        with self._lock:
            latest = dict(self._latest)
        events = self._now()
        snap = _build_snapshot_index(mod, events)
        ports = dict.fromkeys(runs._inputs(), mod._PUTS) | {name: mod._CHANGES}
        out: list[Any] = []
        receipts: list[Any] = []
        wrong: list[str] = []
        seen: set[Any] = set()
        for env in asked:
            at = mod._identity(runs, env)
            if at in seen:
                continue
            seen.add(at)
            run = latest.get(at)
            key = ", ".join(f"{k}={env[k]!r}" for k in sorted(runs.key))
            if run is None:
                wrong.append(f"<Run {key}: not entered>")
                continue
            if any(not mod._alike(run.bindings[k], v) for k, v in env.items()):
                wrong.append(f"<Run {key}: not entered>, but {run!r}")
                continue
            receipt = run._receipt
            if receipt is None or run._state != "sealed":
                wrong.append(repr(run))
            elif why := mod._flaw(receipt, ports):
                wrong.append(f"{run!r}, {why}")
            elif doubts := fast_since(receipt, ports, events, snap):
                d = doubts[0]
                wrong.append(f"{run!r}, whose {d.port} {d.by!r} may have changed")
            else:
                receipts.append(receipt)
                out.extend(receipt.all(port))
        if not wrong:
            wrong = mod._origins(receipts, events, frozenset({name}))
        if wrong:
            more = f", and {len(wrong) - 3} more" if wrong[3:] else ""
            raise mod.UnsettledError(
                f"{name} is not whole: {', '.join(wrong[:3])}{more}"
            )
        return mod.Whole(tuple(out), tuple(receipts))

    return fast_since, fast_gather


def main() -> None:
    mod = _load_successor("6a685b01")
    fast_since, fast_gather = _make_fast_ops(mod)
    print(
        f"{'N':>5} {'base gather ms':>15} {'opt gather ms':>14} {'speedup':>8} "
        f"{'base since[0]':>14} {'opt since[0]':>13}"
    )
    print("-" * 74)
    for n in (20, 60, 120, 250, 500):
        with tempfile.TemporaryDirectory() as d:
            hist, runs, dst_e, keys, receipts = _build_history(mod, Path(d), n)
            t0 = time.perf_counter()
            w_base = hist.gather(runs, dst_e, keys)
            base_g = (time.perf_counter() - t0) * 1e3

            t0 = time.perf_counter()
            w_opt = fast_gather(hist, runs, dst_e, keys)
            opt_g = (time.perf_counter() - t0) * 1e3
            assert len(w_base.outcomes) == len(w_opt.outcomes) == n

            t0 = time.perf_counter()
            s_base = hist.since(receipts[0])
            base_s = (time.perf_counter() - t0) * 1e3

            events = hist._now()
            snap = _build_snapshot_index(mod, events)
            t0 = time.perf_counter()
            s_opt = fast_since(
                receipts[0],
                dict.fromkeys(runs.step.paths, mod._CHANGES),
                events,
                snap,
            )
            opt_s = (time.perf_counter() - t0) * 1e3
            assert s_base.doubts == s_opt

            sp = base_g / opt_g if opt_g > 0 else float("inf")
            print(
                f"{n:5} {base_g:15.2f} {opt_g:14.2f} {sp:7.1f}x {base_s:14.2f} {opt_s:13.2f}"
            )


if __name__ == "__main__":
    main()

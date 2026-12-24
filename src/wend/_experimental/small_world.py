"""An evaluator of `wend._experimental.compose` terms in small worlds, to check
what a `Summary` claims (docs/journal/2026-12-24-compositional-effects.md §5).

It takes from `compose` the terms alone, and from wend only rendering
(`PathExpr.render`, of a step's own expressions) and each path's declared
atoms. It relates no expressions, substitutes nothing into one, and reads a
summary only to compare what it says with what happened. A substitution is
read as an environment, not as `bind`: the inner parameter takes the value the
outer expression renders.

A *world* is a tree: each path is missing, a file with contents, or a
directory, and each may be unreadable and each directory closed to new entries.
A step is several events, any of which another block's may fall between:

- check every required atom, at once; the step fails here or never;
- read each path it reads, taking in all below it;
- for each path it supplies, make the missing directories above it, then the
  path itself (or, where it is a directory, an entry in it);
- delete each path it deletes; for a path of unknown effect, make it if it
  is missing and delete it if not;
- confirm every ensured atom.

What a step writes is a value of the step and of all it read, so a race shows in
the contents. A *stingy* step makes directories no step may create in, and
paths no step may read: its umask differs. That makes a shared missing parent
matter, which no test on a real disk run as root can see.

`explore` follows every interleaving, and `audit` checks a summary's claims
against them."""

from __future__ import annotations

import itertools
import random
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

from .._expr import PathExpr, Template, Text
from .._params import Param
from ..conditions import Step
from ..errors import WendError
from .compose import Bound, Each, Par, Seq, Summary


Path = tuple[str, ...]  # the anchor, then segments
# (kind, contents, whether entries may be made in it, whether it may be read)
Node = tuple[str, Any, bool, bool]
Tree = frozenset[tuple[Path, Node]]
KeySets = Mapping[str, Sequence[tuple[Any, ...]]]

DIR: Node = ("dir", None, True, True)
CLOSED: Node = ("dir", None, False, True)
FILE: Node = ("file", "old", True, True)
HIDDEN: Node = ("file", "old", True, False)
_UNBOUND = object()


class TooBig(Exception):
    """More states than the caller allowed: nothing was established."""


# -- terms, read under an environment ------------------------------------------------


@dataclass(frozen=True)
class Instance:
    """One step for one key of each `Each` around it."""

    where: str
    ports: tuple[tuple[str, Path | None, frozenset[str], frozenset[str]], ...]
    verbs: tuple[frozenset[str], ...]
    keys: tuple[tuple[str, Any], ...]  # by the name a summary gives each

    @property
    def tag(self) -> str:
        """Its name less any part that starts with ``@``, so that a step keeps
        its name in a rearranged block."""
        return "/".join(s for s in self.where.split("/") if s[:1] != "@")


def path_of(e: PathExpr, env: Mapping[str, Any]) -> Path | None:
    known = {n: v for n, v in env.items() if n in e.param_names}
    if any(v is _UNBOUND for v in known.values()):
        return None
    try:
        p = PurePosixPath(e.render(known))
    except WendError, ValueError, TypeError:
        return None
    return (p.anchor, *(p.parts[1:] if p.anchor else p.parts))


def _evaluate(v: Any, env: Mapping[str, Any]) -> Any:
    """What a substituted value is in the environment around it."""
    if isinstance(v, Param):
        if v.name in env:
            try:
                v.check(env[v.name])
            except WendError:
                return _UNBOUND
            return env[v.name]
        return v.default if v.has_default else _UNBOUND
    if isinstance(v, (PathExpr, Text, Template)):
        if isinstance(v, Template):
            from .._expr import T

            v = T(v)
        known = {n: x for n, x in env.items() if n in v.param_names}
        if any(x is _UNBOUND for x in known.values()):
            return _UNBOUND
        try:
            return v.render(known)
        except WendError, ValueError, TypeError:
            return _UNBOUND
    return v


def instances(
    block: Any, env: Mapping[str, Any], keysets: KeySets
) -> tuple[Any, list[Instance]]:
    """The process a term is under ``env``, and its step instances."""
    found: list[Instance] = []

    def walk(b: Any, env: Mapping[str, Any], at: tuple[str, ...], keys: Any) -> Any:
        if isinstance(b, Step):
            ports = tuple(
                (n, path_of(e, env), e.declares.requires, e.declares.ensures)
                for n, e in b.paths.items()
            )
            verbs = tuple(e.declares.verbs for e in b.paths.values())
            found.append(Instance("/".join(at), ports, verbs, keys))
            return ("leaf", len(found) - 1, 0, ())
        if isinstance(b, Bound):
            new = {n: _evaluate(v, env) for n, v in b.values.items()}
            return walk(b.block, {**env, **new}, at, keys)
        if isinstance(b, Each):
            names = b.index.params
            return (
                "par",
                tuple(
                    walk(
                        b.body,
                        {**env, **dict(zip(names, k, strict=True))},
                        at,
                        (*keys, *zip(map(b.index.key, names), k, strict=True)),
                    )
                    for k in keysets[b.index.name]
                ),
            )
        kind = {Seq: "seq", Par: "par"}[type(b)]
        return (kind, tuple(walk(x, env, (*at, n), keys) for n, x in b.parts.items()))

    return walk(block, env, (), ()), found


# -- the filesystem ------------------------------------------------------------------


def _get(fs: Mapping[Path, Node], p: Path) -> Node | None:
    return DIR if len(p) == 1 else fs.get(p)


def _creatable(fs: Mapping[Path, Node], p: Path) -> bool:
    while len(p) > 1:
        p = p[:-1]
        node = _get(fs, p)
        if node is not None:
            return node[0] == "dir" and node[2]
    return True


def holds(atom: str, fs: Mapping[Path, Node], p: Path) -> bool:
    """SEMANTICS §10's table, in this filesystem."""
    node = _get(fs, p)
    if atom == "exists":
        return node is not None
    if atom == "absent":
        return node is None
    if atom in ("file", "dir"):
        return node is None or node[0] == atom
    if atom == "read":
        return node is not None and node[3]
    if atom == "list":
        return node is not None and node[0] == "dir" and node[3]
    if atom == "create":
        return node is not None or _creatable(fs, p)
    assert atom == "write"
    if node is None:
        return _creatable(fs, p)
    return node[0] == "file" or node[2]


def _below(fs: Mapping[Path, Node], p: Path) -> list[Path]:
    return [q for q in fs if q[: len(p)] == p]


def _make(fs: dict[Path, Node], p: Path, node: Node) -> bool:
    parent = _get(fs, p[:-1])
    if parent is None or parent[0] != "dir" or not parent[2]:
        return False
    fs[p] = node
    return True


def _events(i: Instance, fill: bool) -> list[tuple[str, int]]:
    out = [("check", 0)]
    kinds = list(enumerate(i.verbs))
    out += [("read", n) for n, v in kinds if v & {"read", "list"}]
    for n, v in kinds:
        if v & {"create", "write"}:
            out += [("parents", n), ("fill" if fill else "put", n)]
    out += [("delete", n) for n, v in kinds if "delete" in v]
    watched = [r for _, _, r, _ in i.ports]
    out += [("toggle", n) for n, v in kinds if not v and "exists" not in watched[n]]
    return [*out, ("confirm", 0)]


def _act(
    i: Instance, event: tuple[str, int], fs: dict[Path, Node], seen: Any, stingy: bool
) -> tuple[bool, Any]:
    """Do one event in place: whether it succeeded, and all read so far."""
    kind, n = event
    if kind in ("check", "confirm"):
        phase = 2 if kind == "check" else 3
        good = all(holds(a, fs, p[1]) for p in i.ports for a in p[phase])
        return good, seen
    path = i.ports[n][1]
    node = _get(fs, path)
    if kind == "read":
        if node is None or not node[3]:
            return False, seen
        below = [(q, *_get(fs, q)[:2]) for q in (path, *_below(fs, path))]
        return True, (*seen, tuple(sorted(set(below), key=repr)))
    if kind == "parents":
        for k in range(2, len(path)):
            there = _get(fs, path[:k])
            if there is None:
                made = ("dir", None, not stingy, not stingy)
                if not _make(fs, path[:k], made):
                    return False, seen
            elif there[0] != "dir":
                return False, seen
        return True, seen
    if kind == "toggle":
        kind = "put" if node is None else "delete"
    if kind == "delete":
        if node is None or len(path) == 1 or not _get(fs, path[:-1])[2]:
            return False, seen
        for q in _below(fs, path):
            del fs[q]
        return True, seen
    text = (i.tag, i.keys, seen)
    if node is not None and node[0] == "dir":
        return _make(fs, (*path, "_new"), ("file", text, True, not stingy)), seen
    asked = i.ports[n][3]
    if node is None and ("dir" in asked or (kind == "fill" and "file" not in asked)):
        if not _make(fs, path, ("dir", None, not stingy, not stingy)):
            return False, seen
        return "dir" in asked or _make(fs, (*path, "_new"), ("file", text, 1, 1)), seen
    if node is not None:
        fs[path] = ("file", text, *node[2:])
        return True, seen
    return _make(fs, path, ("file", text, True, not stingy)), seen


# -- interleavings -------------------------------------------------------------------


@dataclass
class Explored:
    """Every end a start may reach, and the state each step's check may find."""

    ends: set[tuple[bool, frozenset[Any], Tree]] = field(default_factory=set)
    checks: set[tuple[int, Tree]] = field(default_factory=set)
    states: int = 0

    @property
    def completed(self) -> set[Tree]:
        return {t for ok, _, t in self.ends if ok}


def _settle(p: Any) -> Any:
    """A process with what has ended folded away: True, False or what is left."""
    if isinstance(p, bool) or p[0] == "leaf":
        return p
    kind, parts = p
    if kind == "seq":
        while parts and parts[0] is True:
            parts = parts[1:]
        if not parts:
            return True
        return False if parts[0] is False else ("seq", parts)
    if all(isinstance(x, bool) for x in parts):
        return all(parts)
    return ("par", parts)


def _settled(p: Any) -> Any:
    if isinstance(p, bool) or p[0] == "leaf":
        return p
    return _settle((p[0], tuple(map(_settled, p[1]))))


def _ready(p: Any) -> Iterator[tuple[Any, Any]]:
    """Each leaf that may act next, with the process its successor leaves."""
    if isinstance(p, bool):
        return
    if p[0] == "leaf":
        yield p, lambda new: new
        return
    kind, parts = p
    for n in range(1 if kind == "seq" else len(parts)):
        for leaf, rest in _ready(parts[n]):

            def put(new: Any, n: int = n, rest: Any = rest) -> Any:
                return _settle((kind, (*parts[:n], rest(new), *parts[n + 1 :])))

            yield leaf, put


def explore(
    process: Any,
    steps: Sequence[Instance],
    tree: Tree,
    *,
    stingy: frozenset[str] = frozenset(),
    fill: bool = False,
    limit: int = 200_000,
) -> Explored:
    """Every interleaving of ``process`` from ``tree``."""
    held = dict(tree)
    assert all(_get(held, p[:-1]) in (DIR, CLOSED) for p in held), "not a tree"
    out = Explored()
    events = [_events(i, fill) for i in steps]
    start = (_settled(process), tree, frozenset())
    todo, seen_states = [start], {start}
    while todo:
        p, fs_, done = todo.pop()
        if isinstance(p, bool):
            out.ends.add((p, done, fs_))
            continue
        for (_, n, pc, seen), put in _ready(p):
            i, fs = steps[n], dict(fs_)
            if any(path is None for _, path, _, _ in i.ports):
                good = False  # a step renders every path before anything else
            else:
                if pc == 0:
                    out.checks.add((n, fs_))
                good, seen = _act(i, events[n][pc], fs, seen, i.tag in stingy)
            if good and pc + 1 < len(events[n]):
                new, ended = ("leaf", n, pc + 1, seen), done
            else:
                new, ended = good, done | {(n, good, seen)}
            state = (put(new), frozenset(fs.items()), ended)
            if state not in seen_states:
                if len(seen_states) >= limit:
                    raise TooBig(limit)
                seen_states.add(state)
                todo.append(state)
    out.states = len(seen_states)
    return out


# -- starts --------------------------------------------------------------------------


def _universe(paths: Iterable[Path]) -> dict[str, Any]:
    trie: dict[str, Any] = {}
    for p in paths:
        node = trie
        for s in p:
            node = node.setdefault(s, {})
    return trie


def _count(trie: Mapping[str, Any]) -> int:
    """How many trees `_all_trees` gives below one directory."""
    out = 1
    for below in trie.values():
        out *= 3 + 2 * _count(below)
    return out


def _all_trees(trie: Mapping[str, Any], at: Path) -> Iterator[list[tuple[Path, Node]]]:
    def one(p: Path, below: Any) -> Iterator[list[tuple[Path, Node]]]:
        yield []
        yield [(p, FILE)]
        yield [(p, HIDDEN)]
        for rest in _all_trees(below, p):
            yield [(p, DIR), *rest]
            yield [(p, CLOSED), *rest]

    names = list(trie.items())
    for combo in itertools.product(*(list(one((*at, n), b)) for n, b in names)):
        yield [x for part in combo for x in part]


def _random_tree(trie: Any, at: Path, rng: random.Random) -> list[tuple[Path, Node]]:
    out: list[tuple[Path, Node]] = []
    for n, below in trie.items():
        p, r = (*at, n), rng.random()
        if below and r < 0.8 or not below and 0.8 < r < 0.9:
            out.append((p, CLOSED if rng.random() < 0.1 else DIR))
            out += _random_tree(below, p, rng)
        elif not below and r < 0.4:
            out.append((p, HIDDEN if rng.random() < 0.1 else FILE))
    return out


def satisfying(process: Any, steps: Sequence[Instance]) -> Tree:
    """A start from which the steps, run in order, get as far as putting right
    what each finds wrong can take them. Random starts seldom let a
    pipeline finish."""
    start: dict[Path, Node] = {}
    for _ in range(4 * len(steps) + 4):
        fs = dict(start)
        for i in steps:
            if any(p is None for _, p, _, _ in i.ports):
                continue
            wrong = [
                (a, p, r)
                for _, p, r, _ in i.ports
                for a in sorted(r)
                if not holds(a, fs, p)
            ]
            if wrong:
                break
            seen: Any = ()
            for e in _events(i, False):
                _, seen = _act(i, e, fs, seen, False)
        else:
            break
        a, p, r = wrong[0]
        if a == "absent":
            start = {q: n for q, n in start.items() if q[: len(p)] != p}
        else:
            for k in range(2, len(p)):
                start[p[:k]] = DIR
            start[p] = DIR if r & {"dir", "list"} else FILE
            if start[p] == FILE:
                start = {q: x for q, x in start.items() if q == p or q[: len(p)] != p}
    return frozenset(start.items())


def starts(
    process: Any,
    steps: Sequence[Instance],
    *,
    limit: int = 40,
    seed: int = 0,
    given: Iterable[Path | None] = (),
) -> tuple[list[Tree], bool]:
    """Trees to start from over the steps' paths, those above them included, in
    which ``given`` are directories; and whether they are all there are. A path
    that does not render (None) exists in no tree, so there are none."""
    given = list(given)
    if None in given:
        return [], True
    paths = {p for i in steps for _, p, _, _ in i.ports if p is not None} | {*given}
    by_anchor = _universe(sorted(paths))  # so that a seed gives the same trees
    exhaustive = sum(map(_count, by_anchor.values())) <= limit and len(by_anchor) == 1
    rng = random.Random(seed)
    found: dict[Tree, None] = {satisfying(process, steps): None, frozenset(): None}
    if exhaustive:
        for a, trie in by_anchor.items():
            for t in _all_trees(trie, (a,)):
                found.setdefault(frozenset(t))
    else:
        for _ in range(limit):
            found.setdefault(
                frozenset(
                    x for a, t in by_anchor.items() for x in _random_tree(t, (a,), rng)
                )
            )

    def grant(t: Tree) -> Tree:
        fs = dict(t)
        for p in given:
            for k in range(2, len(p) + 1):
                if fs.get(p[:k], FILE)[0] == "file":
                    fs[p[:k]] = DIR
        return frozenset(fs.items())

    return list(dict.fromkeys(map(grant, found))), exhaustive


# -- what a summary says, against what happened ----------------------------------------


def _key_environments(
    keys: Iterable[tuple[str, Any]], keysets: KeySets
) -> Iterator[dict[str, Any]]:
    indexes = {i.name: i for _, i in keys}
    pools = [
        [dict(zip(map(i.key, i.params), k, strict=True)) for k in keysets[n]]
        for n, i in indexes.items()
    ]
    for combo in itertools.product(*pools):
        yield {n: v for part in combo for n, v in part.items()}


def _given_paths(exprs: Iterable[PathExpr], env: Any, keysets: KeySets, summary: Any):
    """The paths ``exprs`` render, for every key of the indexes they name."""
    for e in exprs:
        keys = [
            (n, i)
            for i in summary.indexes
            for n in map(i.key, i.params)
            if n in e.param_names
        ]
        for more in _key_environments(keys, keysets):
            yield path_of(e, {**env, **more})


def audit(
    block: Any,
    summary: Summary,
    env: Mapping[str, Any],
    keysets: KeySets,
    *,
    trees: int = 40,
    seed: int = 0,
    stingy: Iterable[frozenset[str]] = (frozenset(),),
    fill: Iterable[bool] = (False,),
    limit: int = 200_000,
) -> Counter[str]:
    """Check every claim of ``summary`` in every interleaving of ``block`` from
    many starts. Returns how often each claim was put to the test; raises
    AssertionError with the world that breaks one. Nothing is counted where a
    path the summary was given does not render: no start is one it speaks of."""
    process, steps = instances(block, env, keysets)
    needs: dict[tuple[str, str, str], Any] = {
        (n.where, n.port, n.atom): n for n in summary.needs
    }
    given = list(_given_paths(summary.start, env, keysets, summary))
    count: Counter[str] = Counter()
    # A summary names each step's paths as the step itself does.
    for i in steps:
        for port, path, requires, _ in i.ports:
            for a in requires:
                said = path_of(needs[i.where, port, a].expr, {**env, **dict(i.keys)})
                if path is not None:
                    assert said == path, (i, port, said)
                    count["paths"] += 1
    worlds, _ = starts(process, steps, limit=trees, seed=seed, given=given)
    for tree, tight, filled in itertools.product(worlds, stingy, fill):
        try:
            seen = explore(process, steps, tree, stingy=tight, fill=filled, limit=limit)
        except TooBig:
            count["too big"] += 1
            continue
        count["starts"] += 1
        count["states"] += seen.states
        start = dict(tree)
        context = (env, dict(keysets), sorted(tree), tight, filled)
        for n, found in seen.checks:
            now = dict(found)
            for port, path, requires, _ in steps[n].ports:
                for a in requires:
                    need = needs[steps[n].where, port, a]
                    if need.status == "discharged":
                        assert holds(a, now, path), (str(need), path, now, context)
                    elif need.status == "refuted":
                        assert not holds(a, now, path), (str(need), path, now, context)
                    elif need.status == "entry" and holds(a, start, path):
                        assert holds(a, now, path), (str(need), path, now, context)
                    else:
                        continue
                    count[need.status] += 1
        for end in seen.completed:
            for f in summary.facts:
                for more in _key_environments(f.keys, keysets):
                    path = path_of(f.expr, {**env, **more})
                    if path is not None:
                        assert holds(f.atom, dict(end), path), (str(f), path, context)
                        count["facts"] += 1
        count["completed"] += bool(seen.completed)
        if len(seen.ends) > 1:
            count["races"] += 1
        if summary.deterministic:
            assert len(seen.ends) == 1, (list(seen.ends)[:2], context)
            count["one end"] += 1
    return count


def audit_same_completions(
    a: Any,
    b: Any,
    env: Mapping[str, Any],
    keysets: KeySets,
    *,
    given: Iterable[Path | None] = (),
    trees: int = 40,
    seed: int = 0,
    stingy: Iterable[frozenset[str]] = (frozenset(),),
    limit: int = 200_000,
) -> Counter[str]:
    """Check that two blocks complete from the same starts, with the same final
    trees. Both hold the same steps, by `Instance.tag`."""
    (pa, sa), (pb, sb) = (instances(x, env, keysets) for x in (a, b))
    count: Counter[str] = Counter()
    worlds, _ = starts(pa, sa, limit=trees, seed=seed, given=given)
    for tree, tight in itertools.product(worlds, stingy):
        try:
            x = explore(pa, sa, tree, stingy=tight, limit=limit)
            y = explore(pb, sb, tree, stingy=tight, limit=limit)
        except TooBig:
            count["too big"] += 1
            continue
        assert x.completed == y.completed, (
            sorted(tree),
            tight,
            x.completed,
            y.completed,
        )
        count["starts"] += 1
        count["completed"] += bool(x.completed)
    return count

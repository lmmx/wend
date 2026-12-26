"""Schedule-aware parent-conflict refinement and platform-aware diagnostics.

Experimental module (`wend._experimental.pipeline_precision`): does not change
the default POSIX case-sensitive semantics of `wend.relate` or
`wend.effects.EffectGraph`.

Two analyses:

1. ``refine_parent_conflicts(graph, *, schedule=None, certain_only=False)``
   Eliminates `via="parent"` conflicts whose shared directory ``D`` is
   unconditionally established by a dominator step ``m`` that strictly
   precedes both conflicting steps in every valid topological order (or in
   the given ``schedule``), with no intervening step (including the pair
   themselves) that may delete ``D`` or an ancestor of ``D`` or touch it
   through an unassigned port.

2. ``platform_audit(graph, platform="case_insensitive" | "windows")``
   Opt-in diagnostic that finds pairs of distinct-step ports that are
   `"disjoint"` under POSIX case-sensitive `wend.relate` yet collide or nest
   under case-folding (macOS/Windows) or Windows Win32 path rules (case
   folding, trailing dots/spaces, ``\\`` vs ``/`` separators, and reserved
   device names ``CON``/``PRN``/``AUX``/``NUL``/``COM1``-``9``/``LPT1``-``9``),
   plus single-port Windows reserved device hazards. Every reported collision
   carries a verified witness rendered from the original expressions.
"""

from __future__ import annotations

import enum
import itertools
from collections import deque
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from .._expr import (
    REL,
    Deferred,
    Field,
    HeadParam,
    PathExpr,
    Root,
    Seg,
    Splice,
    _norm,
    _Rel,
)
from .._params import Kind, Param
from .._relate import How, lexically, relate
from ..effects import _PRESENT, ASSUMPTIONS, Conflict, EffectGraph, Port
from ..errors import WendError


Platform = Literal["case_insensitive", "windows"]
FindingKind = Literal["case_fold", "trailing_dot_space", "separator", "reserved_name"]

REFINER_ASSUMPTIONS: frozenset[str] = ASSUMPTIONS | frozenset(
    {
        "precondition gating",
        "total predecessor success",
        "acyclic ordering",
    }
)

_WIN_RESERVED: frozenset[str] = frozenset(
    {
        "con",
        "prn",
        "aux",
        "nul",
        *(f"com{i}" for i in range(1, 10)),
        *(f"lpt{i}" for i in range(1, 10)),
    }
)
_MAX_AUDIT_DOMAIN = 64
_MAX_AUDIT_ENVS = 256


# -- dominator-based parent-conflict refiner -----------------------------------


@dataclass(frozen=True)
class EliminatedParentConflict:
    """One `via="parent"` conflict eliminated by a dominating step."""

    conflict: Conflict
    witness_step: str
    witness_port: Port
    directory: PathExpr
    reason: str


@dataclass(frozen=True)
class RefinedGraph:
    """Result of `refine_parent_conflicts` without mutating ``graph``."""

    graph: EffectGraph
    eliminated: tuple[EliminatedParentConflict, ...]
    remaining_conflicts: tuple[Conflict, ...]
    remaining_parent_conflicts: tuple[Conflict, ...]
    stages: list[list[str]] | None
    certain_only: bool
    assumptions: frozenset[str] = REFINER_ASSUMPTIONS


def _has_deferred(expr: PathExpr) -> bool:
    return isinstance(expr.head, Deferred)


def _has_dotdot_parts(expr: PathExpr) -> bool:
    for part in expr.parts:
        if isinstance(part, Seg) and part.literal == "..":
            return True
    return False


def _is_clean_for_dominance(expr: Any) -> bool:
    """Whether ``expr`` is free of deferred operations and literal ``..``
    segments, so lexical containment soundly implies directory existence."""
    if not isinstance(expr, PathExpr):
        return False
    return not _has_deferred(expr) and not _has_dotdot_parts(expr)


def _may_destroy(graph: EffectGraph, step: str, directory: PathExpr) -> bool:
    """Whether any port of ``step`` may delete ``directory`` or an ancestor,
    or touch it with no declared verbs and no ``Exists`` requirement."""
    for q in graph.ports:
        if q.step != step:
            continue
        if not (q.deletes or (not q.verbs and not q.observes)):
            continue
        a = graph._analysis(q.expr, directory)
        if a("same") != "never" or a("contains") != "never":
            return True
    return False


def _establishes(graph: EffectGraph, step: str, directory: PathExpr) -> Port | None:
    """A port of ``step`` that unconditionally leaves ``directory`` existing
    when ``step`` succeeds, or None."""
    if not _is_clean_for_dominance(directory):
        return None
    if _may_destroy(graph, step, directory):
        return None
    for p in graph.ports:
        if p.step != step:
            continue
        if not _is_clean_for_dominance(p.expr):
            continue
        if not ((p.requires & _PRESENT) or (p.expr.declares.ensures & _PRESENT)):
            continue
        a = graph._analysis(directory, p.expr)
        if a("same") == "always" or a("contains") == "always":
            return p
    return None


def _reachable(edges: Mapping[str, set[str]], start: str) -> set[str]:
    """Strict nodes reachable from ``start`` following ``edges``."""
    seen: set[str] = set()
    queue = deque(edges.get(start, ()))
    while queue:
        node = queue.popleft()
        if node == start or node in seen:
            continue
        seen.add(node)
        queue.extend(edges.get(node, ()))
    return seen


def _stages_with_conflicts(
    graph: EffectGraph, conflicts: Iterable[Conflict]
) -> list[list[str]] | None:
    layers = graph._layers(graph._after())
    if layers is None:
        return None
    clash: dict[str, set[str]] = {s: set() for s in graph.steps}
    for c in conflicts:
        if c.first.step != c.second.step:
            clash[c.first.step].add(c.second.step)
            clash[c.second.step].add(c.first.step)
    out: list[list[str]] = []
    for layer in layers:
        groups: list[list[str]] = []
        for s in layer:
            for g in groups:
                if not clash[s] & set(g):
                    g.append(s)
                    break
            else:
                groups.append([s])
        out.extend(groups)
    return out


def refine_parent_conflicts(
    graph: EffectGraph,
    *,
    schedule: Sequence[str] | Sequence[Sequence[str]] | None = None,
    certain_only: bool = False,
) -> RefinedGraph:
    """Eliminate `via="parent"` conflicts whose shared directory ``D`` is
    guaranteed to exist before both steps run.

    Parameters
    ----------
    graph:
        An acyclic `EffectGraph` (not mutated).
    schedule:
        Optional explicit schedule (list of step names or list of stages).
        When omitted, dominance is proven over ALL valid topological orders
        of ``graph._after(certain=certain_only)``.
    certain_only:
        When True (and ``schedule`` is None), require dominance using only
        ``"always"`` dependencies and hazards.
    """
    all_steps = set(graph.steps)
    stage_of: dict[str, int] | None = None
    explicit_stages: list[list[str]] | None = None
    anc: dict[str, set[str]] = {}
    desc: dict[str, set[str]] = {}

    if schedule is not None:
        explicit_stages = graph._schedule(schedule)
        stage_of = {s: idx for idx, grp in enumerate(explicit_stages) for s in grp}
    else:
        after = graph._after(certain=certain_only)
        if graph._layers(after) is None:
            # Cyclic ordering DAG: no sound dominance proof.
            rem = tuple(graph.conflicts)
            return RefinedGraph(
                graph=graph,
                eliminated=(),
                remaining_conflicts=rem,
                remaining_parent_conflicts=tuple(c for c in rem if c.via == "parent"),
                stages=None,
                certain_only=certain_only,
            )
        fwd: dict[str, set[str]] = {s: set() for s in graph.steps}
        for u, preds in after.items():
            for p in preds:
                if p != u:
                    fwd[p].add(u)
        anc = {s: _reachable(after, s) for s in graph.steps}
        desc = {s: _reachable(fwd, s) for s in graph.steps}

    est_cache: dict[tuple[str, int], Port | None] = {}
    des_cache: dict[tuple[str, int], bool] = {}

    def establishes(step: str, directory: PathExpr) -> Port | None:
        key = (step, id(directory))
        if key not in est_cache:
            est_cache[key] = _establishes(graph, step, directory)
        return est_cache[key]

    def may_destroy(step: str, directory: PathExpr) -> bool:
        key = (step, id(directory))
        if key not in des_cache:
            des_cache[key] = _may_destroy(graph, step, directory)
        return des_cache[key]

    eliminated: list[EliminatedParentConflict] = []
    remaining: list[Conflict] = []

    for c in graph.conflicts:
        if c.via != "parent" or c.parent is None:
            remaining.append(c)
            continue
        directory = c.parent
        x_step, y_step = c.first.step, c.second.step
        if not _is_clean_for_dominance(directory):
            remaining.append(c)
            continue
        # Neither conflicting step may destroy D (or an ancestor) if they may
        # run together after removing this conflict.
        if may_destroy(x_step, directory) or may_destroy(y_step, directory):
            remaining.append(c)
            continue

        found: EliminatedParentConflict | None = None
        for m in graph.steps:
            if m in (x_step, y_step):
                continue
            if stage_of is not None:
                if not (stage_of[m] < stage_of[x_step] and stage_of[m] < stage_of[y_step]):
                    continue
                hi = max(stage_of[x_step], stage_of[y_step])
                between = {
                    w
                    for w in all_steps
                    if w != m and stage_of[m] <= stage_of[w] <= hi
                }
            else:
                if not (m in anc[x_step] and m in anc[y_step]):
                    continue
                between = (
                    (all_steps - {m, x_step}) - anc[m] - desc[x_step]
                ) | ((all_steps - {m, y_step}) - anc[m] - desc[y_step])
            if any(may_destroy(w, directory) for w in between):
                continue
            wport = establishes(m, directory)
            if wport is None:
                continue
            mode = (
                "schedule"
                if stage_of is not None
                else ("certain-order DAG" if certain_only else "all-order DAG")
            )
            found = EliminatedParentConflict(
                conflict=c,
                witness_step=m,
                witness_port=wport,
                directory=directory,
                reason=(
                    f"{wport} unconditionally establishes {directory.pattern}"
                    f" and strictly precedes both {x_step} and {y_step} in every"
                    f" valid order ({mode}), with no intervening deleter"
                ),
            )
            break
        if found is not None:
            eliminated.append(found)
        else:
            remaining.append(c)

    stages = (
        explicit_stages
        if explicit_stages is not None
        else _stages_with_conflicts(graph, remaining)
    )
    return RefinedGraph(
        graph=graph,
        eliminated=tuple(eliminated),
        remaining_conflicts=tuple(remaining),
        remaining_parent_conflicts=tuple(c for c in remaining if c.via == "parent"),
        stages=stages,
        certain_only=certain_only,
    )


# -- platform-aware lexical relation diagnostics -------------------------------


@dataclass(frozen=True)
class PlatformFinding:
    """One potential platform-specific collision or hazard."""

    platform: Platform
    kind: FindingKind
    first: Port
    second: Port | None
    how: How | Literal["device"]
    a_path: str
    b_path: str | None
    normalized: str
    a_bindings: dict[str, Any]
    b_bindings: dict[str, Any] | None
    detail: str


def win_reserved_device(segment: str) -> str | None:
    """Return the lowercase Win32 reserved device name (e.g. ``"con"``) if
    ``segment`` names one (with or without extension/trailing spaces), else None."""
    base = segment.split(".", 1)[0].rstrip(" ").casefold()
    return base if base in _WIN_RESERVED else None


def _split_platform_path(path: str, platform: Platform) -> tuple[str, tuple[str, ...]]:
    """Split ``path`` into ``(anchor, segments)`` under ``platform``."""
    raw = path.replace("\\", "/") if platform == "windows" else path
    if raw.startswith("//") and not raw.startswith("///"):
        anchor, rest = "//", raw[2:]
    elif raw.startswith("/"):
        anchor, rest = "/", raw.lstrip("/")
    else:
        anchor, rest = "", raw
    parts: list[str] = []
    for seg in rest.split("/"):
        if not seg or seg == ".":
            continue
        if platform == "windows" and seg != "..":
            seg = seg.rstrip(". ")
            if not seg:
                continue
        parts.append(seg.casefold())
    return anchor, tuple(parts)


def normalize_path(path: str, platform: Platform) -> str:
    """Normalize a rendered path string under ``platform`` semantics."""
    anchor, parts = _split_platform_path(path, platform)
    if not parts:
        return anchor or "."
    return anchor + "/".join(parts)


def _platform_relation(
    a_path: str, b_path: str, platform: Platform
) -> tuple[How, str] | None:
    """How ``a_path`` relates to ``b_path`` after ``platform`` normalization,
    returning ``(how, normalized_target)`` or None if disjoint."""
    na = normalize_path(a_path, platform)
    nb = normalize_path(b_path, platform)
    how = lexically(na, nb)
    if how is not None:
        return how, na if how != "contains" else nb
    return None


def _classify_collision(
    a_path: str, b_path: str, platform: Platform
) -> FindingKind:
    if platform == "windows":
        if ("\\" in a_path) != ("\\" in b_path) or (
            "\\" in a_path or "\\" in b_path
        ) and _split_platform_path(a_path.replace("\\", "/"), "case_insensitive") == _split_platform_path(b_path.replace("\\", "/"), "case_insensitive"):
            if normalize_path(a_path, "case_insensitive") != normalize_path(
                b_path, "case_insensitive"
            ):
                return "separator"
        _, sa = _split_platform_path(a_path.replace("\\", "/"), "case_insensitive")
        _, sb = _split_platform_path(b_path.replace("\\", "/"), "case_insensitive")
        if sa != sb:
            raw_a = any(
                s != ".." and s != s.rstrip(". ")
                for s in a_path.replace("\\", "/").split("/")
                if s
            )
            raw_b = any(
                s != ".." and s != s.rstrip(". ")
                for s in b_path.replace("\\", "/").split("/")
                if s
            )
            if raw_a or raw_b:
                return "trailing_dot_space"
    return "case_fold"


def _find_reserved(path: str) -> str | None:
    for seg in path.replace("\\", "/").split("/"):
        if not seg or seg in (".", ".."):
            continue
        dev = win_reserved_device(seg)
        if dev is not None:
            return dev
    return None


def _param_candidates(param: Param, words: Sequence[str]) -> list[Any]:
    vals: list[Any] = []
    if param.type is bool:
        vals.extend((False, True))
    elif isinstance(param.type, type) and issubclass(param.type, enum.Enum):
        vals.extend(param.type)
    elif param.choices is not None:
        vals.extend(sorted(param.choices, key=lambda v: (type(v).__name__, repr(v))))
    else:
        if param.has_default:
            vals.append(param.default)
        if param.kind is Kind.ABSOLUTE:
            vals.extend(("/", "/a", *(f"/{w}" for w in words if "/" not in w)))
        elif param.kind is Kind.SUBPATH:
            vals.extend((".", *words))
        else:
            vals.extend(words)
            if param.type is int:
                vals.extend((0, 1))
            elif param.type is float:
                vals.extend((0.0, 1.0))
            else:
                vals.extend(("a", "A"))
    # Deduplicate preserving order
    out: list[Any] = []
    for v in vals:
        if not any(type(x) is type(v) and repr(x) == repr(v) for x in out):
            out.append(v)
    return out[:_MAX_AUDIT_DOMAIN]


def _extract_words(*exprs: PathExpr) -> list[str]:
    words: list[str] = []

    def add(w: str) -> None:
        if w and w not in words:
            words.append(w)

    for e in exprs:
        for part in e.parts:
            if isinstance(part, Seg):
                if part.literal is not None:
                    for piece in part.literal.replace("\\", "/").split("/"):
                        add(piece)
                        add(piece.casefold())
                        add(piece.upper())
                        add(piece.rstrip(". "))
                else:
                    for pc in part.pieces:
                        if isinstance(pc, str):
                            add(pc)
                            add(pc.casefold())
                            add(pc.upper())
            elif isinstance(part, Splice):
                pass
    return words[:24]


def _safe_render(expr: PathExpr, env: Mapping[str, Any]) -> str | None:
    try:
        return expr.render({k: v for k, v in env.items() if k in expr.param_names})
    except WendError, ValueError, TypeError:
        return None


def _sample_envs(
    params: Sequence[Param], words: Sequence[str], limit: int = _MAX_AUDIT_ENVS
) -> list[dict[str, Any]]:
    if not params:
        return [{}]
    domains = [_param_candidates(p, words) for p in params]
    if any(not d for d in domains):
        return []
    out: list[dict[str, Any]] = []
    for combo in itertools.islice(itertools.product(*domains), limit):
        out.append({p.name: v for p, v in zip(params, combo, strict=True)})
    return out


def _normalize_expr(expr: PathExpr, platform: Platform) -> PathExpr | None:
    """Over-approximate ``expr`` after ``platform`` lexical normalization so
    structural `wend.relate` can spot case-fold/dot-space/separator collisions
    even for parameters without small finite domains."""
    head = expr.head
    if isinstance(head, Deferred):
        return None
    parts: list[Any] = []
    if isinstance(head, Root):
        out_head: Any = head
    elif isinstance(head, _Rel):
        out_head = REL
    elif isinstance(head, HeadParam):
        p = head.param
        if p.choices is not None:
            new_choices = {
                normalize_path(c, platform) if isinstance(c, str) else c
                for c in p.choices
            }
            out_head = HeadParam(
                Param(p.name, type=p.type, kind=p.kind, choices=new_choices)
            )
        else:
            out_head = head
    else:
        return None

    for part in expr.parts:
        if isinstance(part, Seg):
            if part.literal is not None:
                raw = (
                    part.literal.replace("\\", "/")
                    if platform == "windows"
                    else part.literal
                )
                for seg in raw.split("/"):
                    if not seg or seg == ".":
                        continue
                    if platform == "windows" and seg != "..":
                        seg = seg.rstrip(". ")
                        if not seg:
                            continue
                    parts.append(Seg((seg.casefold(),)))
            else:
                new_pieces: list[Any] = []
                for pc in part.pieces:
                    if isinstance(pc, str):
                        s = pc.replace("\\", "/") if platform == "windows" else pc
                        new_pieces.append(s.casefold())
                    elif isinstance(pc, Field) and isinstance(pc.source, Param):
                        q = pc.source
                        if q.choices is not None:
                            folded = {
                                (
                                    c.rstrip(". ").casefold()
                                    if platform == "windows"
                                    else c.casefold()
                                )
                                if isinstance(c, str)
                                else c
                                for c in q.choices
                            }
                            new_q = Param(
                                q.name, type=q.type, kind=q.kind, choices=folded
                            )
                            new_pieces.append(
                                Field(
                                    new_q,
                                    pc.conversion,
                                    pc.spec,
                                    pc.role,
                                )
                            )
                        else:
                            new_pieces.append(pc)
                    else:
                        new_pieces.append(pc)
                # Splitting on "/" inside a literal piece could produce multiple segs;
                # join back conservatively unless a single clean Seg.
                normed = _norm(new_pieces)
                if any(isinstance(x, str) and "/" in x for x in normed):
                    return None
                parts.append(Seg(normed))
        else:
            parts.append(part)
    return PathExpr(out_head, tuple(parts))


def _find_collision_witness(
    a: PathExpr, b: PathExpr, platform: Platform, *, shared: bool
) -> tuple[How, str, str, str, dict[str, Any], dict[str, Any], FindingKind] | None:
    words = _extract_words(a, b)
    pa = sorted(a.params.values(), key=lambda p: p.name)
    pb = sorted(b.params.values(), key=lambda p: p.name)
    if shared:
        joint: dict[str, Param] = {}
        for p in (*pa, *pb):
            joint.setdefault(p.name, p)
        for env in _sample_envs(sorted(joint.values(), key=lambda p: p.name), words):
            ap = _safe_render(a, env)
            bp = _safe_render(b, env)
            if ap is None or bp is None:
                continue
            if lexically(ap, bp) is not None:
                continue
            rel = _platform_relation(ap, bp, platform)
            if rel is not None:
                how, norm = rel
                kind = _classify_collision(ap, bp, platform)
                ea = {k: env[k] for k in a.param_names if k in env}
                eb = {k: env[k] for k in b.param_names if k in env}
                return how, ap, bp, norm, ea, eb, kind
    else:
        ra = [(env, _safe_render(a, env)) for env in _sample_envs(pa, words, 64)]
        rb = [(env, _safe_render(b, env)) for env in _sample_envs(pb, words, 64)]
        for ea, ap in ra:
            if ap is None:
                continue
            for eb, bp in rb:
                if bp is None:
                    continue
                if lexically(ap, bp) is not None:
                    continue
                rel = _platform_relation(ap, bp, platform)
                if rel is not None:
                    how, norm = rel
                    kind = _classify_collision(ap, bp, platform)
                    return how, ap, bp, norm, ea, eb, kind
    return None


def platform_audit(
    graph: EffectGraph,
    platform: Platform = "case_insensitive",
) -> list[PlatformFinding]:
    """Audit ``graph`` for POSIX-disjoint pairs that may collide under
    ``platform`` (``"case_insensitive"`` or ``"windows"``), and on Windows
    also for reserved device names.

    Never modifies ``graph`` or changes default POSIX `relate` behavior.
    """
    if platform not in ("case_insensitive", "windows"):
        raise ValueError(
            f"unknown platform {platform!r}: expected 'case_insensitive' or 'windows'"
        )
    findings: list[PlatformFinding] = []
    ports = graph.ports

    # 1. Windows single-port reserved device hazards (and track device hits).
    device_hits: dict[str, list[tuple[Port, str, dict[str, Any]]]] = {}
    if platform == "windows":
        for p in ports:
            words = _extract_words(p.expr)
            params = sorted(p.expr.params.values(), key=lambda q: q.name)
            for env in _sample_envs(params, words, 64):
                rendered = _safe_render(p.expr, env)
                if rendered is None:
                    continue
                dev = _find_reserved(rendered)
                if dev is not None:
                    device_hits.setdefault(dev, []).append((p, rendered, env))
                    findings.append(
                        PlatformFinding(
                            platform=platform,
                            kind="reserved_name",
                            first=p,
                            second=None,
                            how="device",
                            a_path=rendered,
                            b_path=None,
                            normalized=f"\\\\.\\{dev.upper()}",
                            a_bindings=env,
                            b_bindings=None,
                            detail=(
                                f"{p} renders Windows reserved device name"
                                f" {dev.upper()!r} ({rendered!r})"
                            ),
                        )
                    )
                    break  # one verified witness per port

    # 2. Cross-port POSIX-disjoint collisions under platform normalization.
    norm_cache: dict[int, PathExpr | None] = {
        id(p): _normalize_expr(p.expr, platform) for p in ports
    }
    seen_device_pairs: set[tuple[int, int]] = set()
    if platform == "windows":
        for dev, hits in sorted(device_hits.items()):
            for i, (pa, ra, ea) in enumerate(hits):
                for pb, rb, eb in hits[i + 1 :]:
                    if pa.step == pb.step:
                        continue
                    pair_key = (id(pa), id(pb))
                    if pair_key in seen_device_pairs:
                        continue
                    if lexically(ra, rb) is not None:
                        continue
                    seen_device_pairs.add(pair_key)
                    findings.append(
                        PlatformFinding(
                            platform=platform,
                            kind="reserved_name",
                            first=pa,
                            second=pb,
                            how="device",
                            a_path=ra,
                            b_path=rb,
                            normalized=f"\\\\.\\{dev.upper()}",
                            a_bindings=ea,
                            b_bindings=eb,
                            detail=(
                                f"{pa} ({ra!r}) and {pb} ({rb!r}) are POSIX-disjoint"
                                f" but both target Windows device {dev.upper()!r}"
                            ),
                        )
                    )

    for i, pa in enumerate(ports):
        for pb in ports[i + 1 :]:
            if pa.step == pb.step:
                continue
            if (id(pa), id(pb)) in seen_device_pairs:
                continue
            posix_rel = relate(
                pa.expr,
                pb.expr,
                shared=graph.shared,
                builtin_values=graph.builtin_values,
            )
            if not posix_rel.disjoint:
                continue
            # Check normalized expression relation first when available.
            na, nb = norm_cache[id(pa)], norm_cache[id(pb)]
            if na is not None and nb is not None:
                nrel = relate(
                    na,
                    nb,
                    shared=graph.shared,
                    builtin_values=graph.builtin_values,
                )
                if nrel.disjoint:
                    continue
            witness = _find_collision_witness(
                pa.expr, pb.expr, platform, shared=graph.shared
            )
            if witness is None:
                continue
            how, ap, bp, norm, ea, eb, kind = witness
            findings.append(
                PlatformFinding(
                    platform=platform,
                    kind=kind,
                    first=pa,
                    second=pb,
                    how=how,
                    a_path=ap,
                    b_path=bp,
                    normalized=norm,
                    a_bindings=ea,
                    b_bindings=eb,
                    detail=(
                        f"{pa} ({ap!r}) and {pb} ({bp!r}) are POSIX-disjoint"
                        f" but {how} under {platform} as {norm!r} ({kind})"
                    ),
                )
            )
    return findings


__all__ = [
    "REFINER_ASSUMPTIONS",
    "EliminatedParentConflict",
    "FindingKind",
    "Platform",
    "PlatformFinding",
    "RefinedGraph",
    "normalize_path",
    "platform_audit",
    "refine_parent_conflicts",
    "win_reserved_device",
]

"""Compositional dual-outcome (normal vs multi-phase abort) effect algebra.

Experimental prototype (`research/data-dependent-outcomes`). Not public API.

Fixes both PR #165 refutations of ``research/effect-composition-algebra``:

1. **Genuine associativity of ``Seq``**: ``Summary`` represents normal execution
   as an affine fact transformer ``(gen, kill, lost, pc)`` and every obligation
   as a prefix-context ``ObligationSite(prior_kill, prior_gen, prior_lost)``
   rather than prematurely freezing obligations as ``"external"``. For every
   triple ``(A, B, C)``, ``Seq(A, Seq(B, C))`` and ``Seq(Seq(A, B), C)`` produce
   identical canonical summaries (including ``gen``, ``kill``, ``lost``,
   ``abort`` cut paths, and obligation sites).
2. **Sound serial ``Each``**: ``Each(..., parallel=False)`` skips concurrent
   write/write races while still checking sequential cross-iteration
   precondition hazards (``B(k1).norm`` and ``B(k1).abort`` against ``B(k2).req``
   under ``Same(*shared), Differ(*key)``). A body that requires then deletes a
   shared file reports ``cross_iter_hazard`` and refutes the obligation.

In addition, this module models:

- **Multi-phase aborts** (``pre_commit``, ``mid_body``, ``post_commit``) via
  explicit ``PostCommit`` actions so ``atomic_commit=True`` still exposes
  post-rename / pre-manifest crashes.
- **Tagged branching** (``Branch(label, term)`` + ``Alt(a, b)``) keeping
  per-branch footprints alongside the sound joined summary.
- **Dynamic stage barriers** (``Barrier(name, stage)``) blocking cross-stage
  fusion and sealing stage boundaries.
- **Exact vs collapsed abort sets** (``collapse_abort``) for explicit
  precision-vs-complexity tradeoffs.
- **Strict 4-answer separation** (``proved`` / ``conditional`` / ``witnessed``
  / ``unknown``) with named assumptions. Nothing here inspects the filesystem
  or treats ``Checked`` / ``Confirmed`` as continuing beliefs.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from wend._expr import Deferred, HeadParam, P, PathExpr, Root, Seg, Text, _Rel
from wend._params import Kind, Param
from wend._relate import (
    Certainty,
    Memo,
    Relation,
    _apart_segments,
    _common,
    _conflicting_defaults,
    _view,
    either,
    relate,
)
from wend._runs import Differ, Same, _fresh, _renamed, relate_runs
from wend.conditions import Step
from wend.effects import CHECKS_CREATION, DELETE_VERBS, INPUT_VERBS, SUPPLY_VERBS
from wend.errors import InvalidBindingError


# -- epistemic vocabulary (PR #165 §1) ----------------------------------------

AnswerKind = Literal["proved", "conditional", "witnessed", "unknown"]
AbortPhase = Literal["pre_commit", "mid_body", "post_commit"]
ObligationStatus = Literal["discharged", "refuted", "at risk", "external"]
RerunStatus = Literal["safe", "at_risk", "unsafe"]
ClashKind = Literal[
    "dependency",
    "hazard",
    "conflict",
    "parent_conflict",
    "cross_iter_hazard",
]
MutationKind = Literal["port", "temp", "replace", "post_commit", "parent", "unassigned"]

CLOSED_WORLD = "closed_world"
DECLARED_EFFECTS = "declared_effects"
LEXICAL_IDENTITY = "lexical_identity"
BUILTIN_VALUES = "builtin_values"
PERMISSIONS_PRESERVED = "permissions_preserved"
COLLAPSED_ABORT_OVERAPPROX = "collapsed_abort_overapprox"
NO_POST_COMMIT_CRASH = "no_post_commit_crash"

BASE_ASSUMPTIONS: frozenset[str] = frozenset(
    {CLOSED_WORLD, DECLARED_EFFECTS, LEXICAL_IDENTITY}
)

_PHASE_RANK: dict[AbortPhase, int] = {
    "pre_commit": 0,
    "mid_body": 1,
    "post_commit": 2,
}

_TEMP_VERBS: frozenset[str] = frozenset({"create", "write", "delete"})
_KEPT: frozenset[str] = frozenset({"exists", "absent", "file", "dir", "read", "list"})
_PRESENT: frozenset[str] = frozenset({"exists", "read", "list"})
_IMPLIES: dict[str, tuple[str, ...]] = {
    "read": ("exists",),
    "list": ("exists", "dir"),
}
_EXCLUSIVE: tuple[tuple[str, str], ...] = (
    ("exists", "absent"),
    ("absent", "read"),
    ("absent", "list"),
    ("file", "list"),
)

_KIND_ORDER: dict[Kind, frozenset[Kind]] = {
    Kind.SEGMENT: frozenset({Kind.SEGMENT}),
    Kind.SUBPATH: frozenset({Kind.SEGMENT, Kind.SUBPATH}),
    Kind.ABSOLUTE: frozenset({Kind.ABSOLUTE}),
    Kind.PATH: frozenset({Kind.SEGMENT, Kind.SUBPATH, Kind.ABSOLUTE, Kind.PATH}),
    Kind.AUTO: frozenset({Kind.SEGMENT, Kind.SUBPATH, Kind.ABSOLUTE, Kind.PATH, Kind.AUTO}),
}

FactKey = tuple[str, str]


class UnsafeReplaceError(ValueError):
    """Raised when ``Replace`` cannot prove its key identifies owned paths."""


class WideningError(ValueError):
    """Raised when ``Bound`` attempts to widen a parameter or collapse a key."""


# -- term descriptors ----------------------------------------------------------


@dataclass(frozen=True)
class Temp:
    """Transient scratch path mutated in normal & abort, absent only in normal."""

    name: str
    expr: PathExpr
    open: frozenset[str] = frozenset()

    def __init__(
        self, name: str, expr: PathExpr | str, *, open: Iterable[str] = ()
    ) -> None:
        e = expr if isinstance(expr, PathExpr) else P(expr)
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "expr", e)
        object.__setattr__(self, "open", frozenset(open))


@dataclass(frozen=True)
class PostCommit:
    """Action executed *after* main atomic commit (e.g. manifest append).

    Exposes a ``post_commit`` abort cut even when ``atomic_commit=True``.
    """

    name: str
    expr: PathExpr
    verbs: frozenset[str] = frozenset({"write"})
    cut_label: str = "post_rename_pre_manifest"
    open: frozenset[str] = frozenset()

    def __init__(
        self,
        name: str,
        expr: PathExpr | str,
        verbs: Iterable[str] = ("write",),
        *,
        cut_label: str = "post_rename_pre_manifest",
        open: Iterable[str] = (),
    ) -> None:
        e = expr if isinstance(expr, PathExpr) else P(expr)
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "expr", e)
        object.__setattr__(self, "verbs", frozenset(verbs))
        object.__setattr__(self, "cut_label", cut_label)
        object.__setattr__(self, "open", frozenset(open))


@dataclass(frozen=True)
class Replace:
    """Pattern-scoped replacement deletion whose key must read back from ``expr``."""

    name: str
    expr: PathExpr
    key: frozenset[str] = field(default_factory=frozenset)
    shared: frozenset[str] = field(default_factory=frozenset)
    open: frozenset[str] = field(default_factory=frozenset)
    optional: bool = False

    def __init__(
        self,
        name: str,
        expr: PathExpr | str,
        key: Iterable[str],
        shared: Iterable[str] = (),
        *,
        open: Iterable[str] = (),
        optional: bool = False,
        verify: bool = True,
    ) -> None:
        e = expr if isinstance(expr, PathExpr) else P(expr)
        k = frozenset(key)
        s = frozenset(shared)
        o = frozenset(open)
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "expr", e)
        object.__setattr__(self, "key", k)
        object.__setattr__(self, "shared", s)
        object.__setattr__(self, "open", o)
        object.__setattr__(self, "optional", optional)
        if verify:
            ok, rel = check_replace_soundness(e, k, s)
            if not ok:
                ex = next((x.a_path for x in rel.examples if x.how == "same"), None)
                detail = f" (e.g. {ex})" if ex else ""
                raise UnsafeReplaceError(
                    f"cannot replace {name!r}: {e.pattern} may name a file of another"
                    f" key under Same({sorted(s)}), Differ({sorted(k)})"
                    f" -> same={rel.same}{detail}"
                )


def check_replace_soundness(
    expr: PathExpr, key: Iterable[str], shared: Iterable[str] = ()
) -> tuple[bool, Relation]:
    """Return ``(True, rel)`` iff distinct keys cannot render the same ``expr``."""
    k = frozenset(key)
    s = frozenset(shared)
    if not k:
        raise UnsafeReplaceError(
            f"cannot replace {expr.pattern!r}: empty key tells no two runs apart"
        )
    if k & s:
        raise UnsafeReplaceError(
            f"cannot replace {expr.pattern!r}: key and shared overlap on"
            f" {sorted(k & s)}"
        )
    rel = relate_runs(expr, expr, Same(*sorted(s)), Differ(*sorted(k)))
    return rel.same == "never", rel


# -- algebraic term constructors -----------------------------------------------


@dataclass(frozen=True)
class Atomic:
    """One declared step with optional temps, replaces, and post-commit actions."""

    step: Step
    name: str = ""
    temps: tuple[Temp, ...] = ()
    replaces: tuple[Replace, ...] = ()
    post_commit: tuple[PostCommit, ...] = ()
    abort_temps: tuple[Temp, ...] = ()
    key: tuple[str, ...] = ()
    shared: tuple[str, ...] = ()
    open: tuple[str, ...] = ()
    optional: tuple[str, ...] = ()
    atomic_commit: bool = False
    existing: tuple[PathExpr, ...] = ()

    def __post_init__(self) -> None:
        if self.replaces:
            rep_names = {r.name for r in self.replaces}
            for rep in self.replaces:
                # Sibling port collision check only for explicit non-replace ports.
                for pname, pe in self.step.paths.items():
                    if pname == rep.name or pname in rep_names:
                        continue
                    rel = relate(rep.expr, pe, shared=True, builtin_values=True)
                    if rel.same != "never":
                        raise UnsafeReplaceError(
                            f"replace {rep.name!r} ({rep.expr.pattern}) may collide"
                            f" with sibling port {pname!r} ({pe.pattern})"
                        )


@dataclass(frozen=True)
class Seq:
    """Sequential composition ``a ; b``."""

    a: Term
    b: Term


@dataclass(frozen=True)
class Par:
    """Parallel composition ``a ∥ b``."""

    a: Term
    b: Term


@dataclass(frozen=True)
class Alt:
    """Nondeterministic branching ``a ∪ b`` (sound intersection of must-facts)."""

    a: Term
    b: Term


@dataclass(frozen=True)
class Branch:
    """Tagged branch wrapper preserving per-branch outcome footprint under ``Alt``."""

    label: str
    body: Term


@dataclass(frozen=True)
class Each:
    """Quantified iteration over a dynamic key universe."""

    key: tuple[str, ...]
    body: Term
    shared: tuple[str, ...] = ()
    parallel: bool = True

    def __init__(
        self,
        key: Iterable[str],
        body: Term,
        shared: Iterable[str] = (),
        *,
        parallel: bool = True,
    ) -> None:
        k = tuple(sorted(set(key)))
        if not k:
            raise ValueError("Each requires at least one key parameter")
        object.__setattr__(self, "key", k)
        object.__setattr__(self, "body", body)
        object.__setattr__(self, "shared", tuple(sorted(set(shared))))
        object.__setattr__(self, "parallel", parallel)


@dataclass(frozen=True)
class Barrier:
    """Explicit dynamic stage barrier sealing ``stage`` and blocking fusion across it."""

    name: str
    stage: Term


@dataclass(frozen=True)
class Retry:
    """Retry loop iterating ``Ab+`` to a fixed point and propagating rerun hazards."""

    body: Term


@dataclass(frozen=True)
class Bound:
    """Non-widening substitution ``body[env]``."""

    body: Term
    env: tuple[tuple[str, Any], ...]

    def __init__(self, body: Term, env: Mapping[str, Any]) -> None:
        check_non_widening(body, env)
        object.__setattr__(self, "body", body)
        object.__setattr__(self, "env", tuple(sorted(env.items())))

    @property
    def env_dict(self) -> dict[str, Any]:
        return dict(self.env)


Term = Atomic | Seq | Par | Alt | Branch | Each | Barrier | Retry | Bound


# -- semantic summary records --------------------------------------------------


@dataclass(frozen=True)
class PortRef:
    """Reference to one declared path."""

    step: str
    name: str
    expr: PathExpr
    verbs: frozenset[str] = frozenset()
    kind: MutationKind = "port"
    is_given: bool = False
    is_open: bool = False
    is_optional: bool = False

    @property
    def supplies(self) -> bool:
        return bool(self.verbs & SUPPLY_VERBS)

    @property
    def deletes(self) -> bool:
        return bool(self.verbs & DELETE_VERBS)

    @property
    def is_input(self) -> bool:
        return bool(self.verbs & INPUT_VERBS)

    @property
    def requires(self) -> frozenset[str]:
        return self.expr.declares.requires

    @property
    def ensures(self) -> frozenset[str]:
        return self.expr.declares.ensures

    @property
    def observes(self) -> bool:
        return "exists" in self.requires

    @property
    def checks_creation(self) -> bool:
        return bool(self.requires & CHECKS_CREATION)

    def sort_key(self) -> tuple[str, str, str, str, bool]:
        return (self.step, self.name, self.expr.pattern, self.kind, self.is_given)

    def __str__(self) -> str:
        if self.is_given:
            return f"{self.expr.pattern} (existing)"
        return f"{self.step}.{self.name}" if self.step else self.name


@dataclass(frozen=True)
class Fact:
    """A filesystem fact guaranteed to hold along one outcome transformer."""

    atom: str
    expr: PathExpr
    origin: PortRef

    def key(self) -> FactKey:
        return (self.atom, self.expr.pattern)

    def __str__(self) -> str:
        return f"{self.atom}({self.expr.pattern})"


@dataclass(frozen=True)
class Mutation:
    """One declared effect that may change filesystem state."""

    step: str
    name: str
    expr: PathExpr
    verbs: frozenset[str]
    kind: MutationKind = "port"
    conditional: bool = False

    @property
    def supplies(self) -> bool:
        return bool(self.verbs & SUPPLY_VERBS) or self.kind in ("temp", "parent")

    @property
    def deletes(self) -> bool:
        return bool(self.verbs & DELETE_VERBS) or self.kind in ("temp", "replace")

    @property
    def is_unknown_effect(self) -> bool:
        return self.kind == "unassigned" or (not self.verbs and self.kind == "port")

    def sort_key(self) -> tuple[str, str, str, tuple[str, ...], str, bool]:
        return (
            self.step,
            self.name,
            self.expr.pattern,
            tuple(sorted(self.verbs)),
            self.kind,
            self.conditional,
        )

    def to_port_ref(self) -> PortRef:
        return PortRef(
            self.step,
            self.name,
            self.expr,
            self.verbs,
            kind=self.kind,
            is_optional=self.conditional,
        )

    def __str__(self) -> str:
        v = ",".join(sorted(self.verbs)) or "unassigned"
        tag = f":{self.kind}" if self.kind != "port" else ""
        return f"{self.step}.{self.name}[{v}{tag}]({self.expr.pattern})"


@dataclass(frozen=True)
class NormalTransformer:
    """Affine fact transformer ``X |-> (X \\ kill) U gen`` for normal completion."""

    gen: tuple[Fact, ...] = ()
    kill: frozenset[Mutation] = frozenset()
    parent_creations: frozenset[Mutation] = frozenset()
    lost: frozenset[FactKey] = frozenset()

    @property
    def must_facts(self) -> tuple[Fact, ...]:
        return self.gen

    @property
    def may_mutations(self) -> tuple[Mutation, ...]:
        return tuple(sorted(self.kill, key=lambda m: m.sort_key()))

    @property
    def must_keys(self) -> frozenset[FactKey]:
        return frozenset(f.key() for f in self.gen)


@dataclass(frozen=True)
class AbortPath:
    """One abort-cut transformer tagged with its phase and optional cut label."""

    phase: AbortPhase
    kill: frozenset[Mutation] = frozenset()
    gen: tuple[Fact, ...] = ()
    parent_creations: frozenset[Mutation] = frozenset()
    lost: frozenset[FactKey] = frozenset()
    cut_label: str = ""

    @property
    def must_keys(self) -> frozenset[FactKey]:
        return frozenset(f.key() for f in self.gen)


@dataclass(frozen=True)
class ObligationSite:
    """Prefix-context obligation preserving exact ``Seq`` associativity."""

    port: PortRef
    atom: str
    conditional: bool = False
    context: str = ""
    prior_kill: frozenset[Mutation] = frozenset()
    prior_gen: tuple[Fact, ...] = ()
    prior_lost: frozenset[FactKey] = frozenset()
    forced_status: ObligationStatus | None = None
    forced_by: PortRef | Mutation | None = None
    forced_context: str = ""


@dataclass(frozen=True)
class ObligationRecord:
    """Evaluated obligation status with strict 4-answer metadata."""

    port: PortRef
    atom: str
    status: ObligationStatus
    by: PortRef | Mutation | None = None
    context: str = ""
    answer_kind: AnswerKind = "conditional"
    assumptions: frozenset[str] = BASE_ASSUMPTIONS

    def __str__(self) -> str:
        ctx = f" [{self.context}]" if self.context else ""
        who = f" by {self.by}" if self.by is not None else ""
        return f"{self.port} requires {self.atom}{ctx}: {self.status}{who} ({self.answer_kind})"


@dataclass(frozen=True)
class EntryReq:
    """Raw precondition required when entering a term."""

    port: PortRef
    atom: str
    conditional: bool = False


@dataclass(frozen=True)
class Clash:
    """A dependency, hazard, conflict, parent conflict, or cross-iteration hazard."""

    kind: ClashKind
    first: PortRef | Mutation
    second: PortRef | Mutation
    certainty: Certainty
    via: str
    reason: str
    phase: AbortPhase | Literal["norm"] = "norm"
    answer_kind: AnswerKind = "conditional"
    assumptions: frozenset[str] = BASE_ASSUMPTIONS

    def __str__(self) -> str:
        return (
            f"{self.kind}({self.via}, {self.phase}): {self.first} x {self.second}"
            f" [{self.certainty}/{self.answer_kind}] — {self.reason}"
        )


@dataclass(frozen=True)
class BranchFootprint:
    """Footprint preserved for one tagged ``Branch`` inside ``Alt``."""

    label: str
    norm: NormalTransformer
    abort_paths: frozenset[AbortPath]
    has_post_commit: bool


@dataclass(frozen=True)
class RerunFinding:
    """One precondition endangered or broken by retrying after an abort."""

    port: PortRef
    atom: str
    status: RerunStatus
    by: Mutation | PortRef
    phase: AbortPhase
    cut_label: str
    reason: str
    answer_kind: AnswerKind = "conditional"
    assumptions: frozenset[str] = BASE_ASSUMPTIONS

    def __str__(self) -> str:
        cut = f"@{self.cut_label}" if self.cut_label else ""
        return (
            f"{self.port} requires {self.atom}: {self.status}"
            f" [{self.phase}{cut}] from {self.by} ({self.reason})"
        )


@dataclass(frozen=True)
class RerunReport:
    """Result of ``rerun_analysis(term)``."""

    status: RerunStatus
    findings: tuple[RerunFinding, ...]
    answer_kind: AnswerKind
    assumptions: frozenset[str]
    fixed_point_iterations: int
    abort_path_count: int
    has_post_commit_hazard: bool

    @property
    def is_safe(self) -> bool:
        return self.status == "safe"


@dataclass(frozen=True)
class FusionReport:
    """Result of ``fuse(Seq(Each(A), Each(B)))``."""

    fusible: bool
    reasons: tuple[str, ...]
    answer_kind: AnswerKind
    assumptions: frozenset[str]
    clashes: tuple[Clash, ...] = ()
    fused: Each | None = None


@dataclass(frozen=True)
class Summary:
    """Canonical compositional dual-outcome effect summary for a ``Term``."""

    norm: NormalTransformer
    abort_paths: frozenset[AbortPath]
    sites: tuple[ObligationSite, ...]
    req: tuple[ObligationRecord, ...]
    clashes: tuple[Clash, ...]
    entry_reqs: tuple[EntryReq, ...]
    entry_present: tuple[PortRef, ...]
    entry_checks_creation: tuple[PortRef, ...]
    ports: tuple[PortRef, ...]
    step_names: frozenset[str]
    branches: tuple[BranchFootprint, ...]
    barriers: frozenset[str]
    assumptions: frozenset[str]
    existing: tuple[PathExpr, ...] = ()
    collapsed: bool = False

    @property
    def has_post_commit_abort(self) -> bool:
        return any(p.phase == "post_commit" for p in self.abort_paths)

    @property
    def is_serial_safe(self) -> bool:
        return not any(c.kind == "cross_iter_hazard" for c in self.clashes) and not any(
            r.status == "refuted" and r.context == "cross_iteration" for r in self.req
        )

    @property
    def is_parallel_safe(self) -> bool:
        return not any(
            c.kind in ("conflict", "parent_conflict", "hazard", "cross_iter_hazard")
            for c in self.clashes
        )

    @property
    def abort_may_mutations(self) -> frozenset[Mutation]:
        out: set[Mutation] = set()
        for p in self.abort_paths:
            out.update(p.kill)
        return frozenset(out)

    @property
    def abort_must_keys(self) -> frozenset[FactKey]:
        if not self.abort_paths:
            return frozenset()
        it = iter(self.abort_paths)
        acc = set(next(it).must_keys)
        for p in it:
            acc &= p.must_keys
        return frozenset(acc)

    def req_map(self) -> dict[tuple[str, str], ObligationStatus]:
        return {(str(r.port), r.atom): r.status for r in self.req}

    def canonical_eq(self, other: Summary) -> bool:
        """Semantic equality ignoring Python object identity / ordering noise."""
        return (
            self.norm.must_keys == other.norm.must_keys
            and {f.key(): f.origin.sort_key() for f in self.norm.gen}
            == {f.key(): f.origin.sort_key() for f in other.norm.gen}
            and self.norm.kill == other.norm.kill
            and self.norm.parent_creations == other.norm.parent_creations
            and self.norm.lost == other.norm.lost
            and self.abort_paths == other.abort_paths
            and self.sites == other.sites
            and self.req == other.req
            and set(self.clashes) == set(other.clashes)
            and self.barriers == other.barriers
            and self.assumptions == other.assumptions
        )


# -- non-widening substitution checks -----------------------------------------


def _choice_key(v: Any) -> tuple[type, Any, str]:
    return (type(v), v, repr(v))


def _type_narrower_or_equal(new_t: Any, old_t: Any) -> bool:
    if old_t is None:
        return True
    if new_t is None:
        return False
    old_members = old_t if isinstance(old_t, tuple) else (old_t,)
    new_members = new_t if isinstance(new_t, tuple) else (new_t,)
    for nt in new_members:
        if not isinstance(nt, type):
            return False
        matched = False
        for ot in old_members:
            if not isinstance(ot, type):
                continue
            if nt is ot:
                matched = True
                break
            if nt is bool and ot is int:
                # bool is a subclass of int in Python but renders "True" vs "1".
                matched = False
                continue
            if issubclass(nt, ot):
                matched = True
                break
        if not matched:
            return False
    return True


def _effective_kind(p: Param, role: str) -> Kind:
    if p.kind is not Kind.AUTO:
        return p.kind
    return Kind.PATH if role == "head" else Kind.SEGMENT


def _check_concrete_kind(name: str, eff: Kind, value: Any) -> None:
    s = str(value)
    if eff is Kind.SEGMENT and ("/" in s or s in ("", ".", "..")):
        raise WideningError(f"{name}={value!r} is not a valid {eff.name}")
    if eff is Kind.SUBPATH and (s.startswith("/") or ".." in s.split("/")):
        raise WideningError(f"{name}={value!r} introduces rooted path or '..' in SUBPATH")


def _check_expr_for_param(name: str, old: Param, eff: Kind, e: PathExpr) -> None:
    s = e.pattern
    if eff in (Kind.SEGMENT, Kind.SUBPATH):
        if s.startswith("/"):
            raise WideningError(f"{name}={s!r} introduces rooted path into {eff.name}")
        if ".." in s.split("/"):
            raise WideningError(f"{name}={s!r} introduces '..' into {eff.name}")
    if eff is Kind.SEGMENT and len(e.parts) > 1:
        raise WideningError(f"{name}={s!r} widens SEGMENT to multi-segment expression")
    for p in e.params.values():
        _check_param_substitution(name, old, "body", p)


def _check_param_substitution(name: str, old: Param, role: str, value: Any) -> None:
    eff = _effective_kind(old, role)
    if isinstance(value, Param):
        new_eff = _effective_kind(value, role)
        if new_eff not in _KIND_ORDER[eff]:
            raise WideningError(f"{name}={value!r} widens {eff.name} to {new_eff.name}")
        if not _type_narrower_or_equal(value.type, old.type):
            raise WideningError(
                f"{name}={value!r} widens type {old.type!r} to {value.type!r}"
            )
        if old.choices is not None:
            if value.choices is None:
                raise WideningError(
                    f"{name}={value!r} widens finite choices to unbounded parameter"
                )
            old_keys = {_choice_key(c) for c in old.choices}
            new_keys = {_choice_key(c) for c in value.choices}
            if not new_keys <= old_keys:
                extra = [c for c in value.choices if _choice_key(c) not in old_keys]
                raise WideningError(f"{name}={value!r} widens choices with {extra!r}")
    elif isinstance(value, PathExpr):
        _check_expr_for_param(name, old, eff, value)
    elif isinstance(value, Text):
        for p in value.params.values():
            _check_param_substitution(name, old, role, p)
    else:
        try:
            old.check(value)
        except InvalidBindingError as exc:
            raise WideningError(
                f"{name}={value!r} violates parameter contract: {exc}"
            ) from exc
        if old.type is int and type(value) is bool:
            raise WideningError(f"{name}={value!r} widens int parameter with bool")
        _check_concrete_kind(name, eff, value)


def _collect_params(term: Term) -> list[tuple[Param, str]]:
    out: list[tuple[Param, str]] = []

    def visit_expr(e: PathExpr) -> None:
        head_name = e.head.param.name if isinstance(e.head, HeadParam) else None
        for p in e.params.values():
            role = "head" if p.name == head_name else "body"
            out.append((p, role))

    def visit(t: Term) -> None:
        if isinstance(t, Atomic):
            for e in t.step.paths.values():
                visit_expr(e)
            for x in (*t.temps, *t.abort_temps, *t.replaces, *t.post_commit):
                visit_expr(x.expr)
        elif isinstance(t, (Seq, Par, Alt)):
            visit(t.a)
            visit(t.b)
        elif isinstance(t, Branch):
            visit(t.body)
        elif isinstance(t, Barrier):
            visit(t.stage)
        elif isinstance(t, (Each, Retry)):
            visit(t.body)
        elif isinstance(t, Bound):
            visit(t.body)

    visit(term)
    return out


def _check_key_preservation(term: Term, env: Mapping[str, Any]) -> None:
    if isinstance(term, (Atomic, Each)):
        key_set = set(term.key)
        shared_set = set(term.shared)
        for k in key_set:
            if k in env and isinstance(env[k], Param) and env[k].name in shared_set:
                raise WideningError(
                    f"binding key {k!r} to shared parameter {env[k].name!r}"
                    " collapses distinct runs"
                )
        if isinstance(term, Each):
            _check_key_preservation(term.body, env)
    elif isinstance(term, (Seq, Par, Alt)):
        _check_key_preservation(term.a, env)
        _check_key_preservation(term.b, env)
    elif isinstance(term, Branch):
        _check_key_preservation(term.body, env)
    elif isinstance(term, Barrier):
        _check_key_preservation(term.stage, env)
    elif isinstance(term, (Retry, Bound)):
        _check_key_preservation(term.body, env)


def check_non_widening(term: Term, env: Mapping[str, Any]) -> None:
    """Verify ``env`` cannot widen any parameter kind/type/choices or collapse keys."""
    _check_key_preservation(term, env)
    for param, role in _collect_params(term):
        if param.name in env:
            _check_param_substitution(param.name, param, role, env[param.name])


def _apply_bound(term: Term, env: Mapping[str, Any]) -> Term:
    if not env:
        return term

    def be(e: PathExpr) -> PathExpr:
        return e.bind(env)

    def remap(names: Sequence[str]) -> tuple[str, ...]:
        return tuple(
            env[n].name if n in env and isinstance(env[n], Param) else n
            for n in names
            if not (n in env and not isinstance(env[n], (Param, PathExpr, Text)))
        )

    if isinstance(term, Atomic):
        nk, ns, no = remap(term.key), remap(term.shared), remap(term.open)
        return Atomic(
            step=term.step.bind(env),
            name=term.name,
            temps=tuple(Temp(t.name, be(t.expr), open=no) for t in term.temps),
            abort_temps=tuple(
                Temp(t.name, be(t.expr), open=no) for t in term.abort_temps
            ),
            replaces=tuple(
                Replace(
                    r.name,
                    be(r.expr),
                    key=nk or r.key,
                    shared=ns or r.shared,
                    open=no,
                    optional=r.optional,
                    verify=bool(nk),
                )
                for r in term.replaces
            ),
            post_commit=tuple(
                PostCommit(
                    pc.name,
                    be(pc.expr),
                    pc.verbs,
                    cut_label=pc.cut_label,
                    open=no,
                )
                for pc in term.post_commit
            ),
            key=nk,
            shared=ns,
            open=no,
            optional=term.optional,
            atomic_commit=term.atomic_commit,
            existing=tuple(be(e) for e in term.existing),
        )
    if isinstance(term, Seq):
        return Seq(_apply_bound(term.a, env), _apply_bound(term.b, env))
    if isinstance(term, Par):
        return Par(_apply_bound(term.a, env), _apply_bound(term.b, env))
    if isinstance(term, Alt):
        return Alt(_apply_bound(term.a, env), _apply_bound(term.b, env))
    if isinstance(term, Branch):
        return Branch(term.label, _apply_bound(term.body, env))
    if isinstance(term, Barrier):
        return Barrier(term.name, _apply_bound(term.stage, env))
    if isinstance(term, Each):
        nk = remap(term.key)
        ns = remap(term.shared)
        nb = _apply_bound(term.body, env)
        return nb if not nk else Each(nk, nb, ns, parallel=term.parallel)
    if isinstance(term, Retry):
        return Retry(_apply_bound(term.body, env))
    if isinstance(term, Bound):
        return _apply_bound(_apply_bound(term.body, term.env_dict), env)
    raise TypeError(f"unsupported term: {term!r}")


# -- relational helper engine --------------------------------------------------


class _Engine:
    """Memoized relation and transformer helpers for one analysis call."""

    def __init__(
        self,
        *,
        shared: bool = True,
        builtin_values: bool = True,
        thorough: bool = False,
        existing: tuple[PathExpr, ...] = (),
    ) -> None:
        self.shared = shared
        self.builtin_values = builtin_values
        self.thorough = thorough
        self.existing = existing
        self._memo = Memo()
        self._rel_cache: dict[tuple[str, str], Relation] = {}

    def reserve(self, exprs: Iterable[PathExpr]) -> None:
        self._memo.reserve(list(exprs))

    def relation(self, a: PathExpr, b: PathExpr) -> Relation:
        key = (a.pattern, b.pattern)
        if key not in self._rel_cache:
            self._rel_cache[key] = relate(
                a,
                b,
                shared=self.shared,
                builtin_values=self.builtin_values,
                thorough=self.thorough,
            )
        return self._rel_cache[key]

    def rel(self, a: PathExpr, b: PathExpr, how: Literal["same", "inside", "contains"]) -> Certainty:
        return getattr(self.relation(a, b), how)

    def touch(self, a: PathExpr, b: PathExpr) -> Certainty:
        r = self.relation(a, b)
        return either(r.same, r.inside, r.contains)

    def touches(self, a: PathExpr, b: PathExpr) -> bool:
        return self.touch(a, b) != "never"

    def exists_always(self, e: PathExpr, extra: Sequence[PathExpr] = ()) -> bool:
        if not e.parts and isinstance(e.head, (Root, _Rel)):
            return True
        for x in (*self.existing, *extra):
            if self.rel(x, e, "same") == "always" or self.rel(x, e, "inside") == "always":
                return True
        return False

    def shared_parent(
        self, a: PathExpr, b: PathExpr, extra: Sequence[PathExpr] = ()
    ) -> tuple[bool, PathExpr | None]:
        av, bv = _view(a, self._memo), _view(b, self._memo)
        k = _common(av, bv, self.shared, self._memo)
        if k is None:
            return True, None
        ra, rb = av.parts[k:], bv.parts[k:]
        if not ra or not rb:
            return True, None
        bad = _conflicting_defaults(av, bv) if self.shared else frozenset()
        diverge = (
            isinstance(ra[0], Seg)
            and isinstance(rb[0], Seg)
            and _apart_segments(ra[0], rb[0], self.shared, bad, self._memo)
        )
        last = len(ra) == len(rb) == 1 and all(
            isinstance(x, Seg) for x in (ra[0], rb[0])
        )
        if not (diverge or last):
            return True, None
        parent = PathExpr(av.head, av.parts[:k])
        return not self.exists_always(parent, extra), parent

    def mut_touches_expr(self, m: Mutation, expr: PathExpr) -> bool:
        if m.kind == "parent":
            if self.exists_always(expr):
                return False
            return self.rel(expr, m.expr, "contains") != "never"
        return self.touches(expr, m.expr)

    def mut_violates_atom(
        self,
        m: Mutation,
        expr: PathExpr,
        atom: str,
        *,
        rel_fn: Any = None,
    ) -> tuple[bool, bool, str]:
        """Return ``(may_violate, always_violate, reason)``."""

        def get_rel(a: PathExpr, b: PathExpr) -> tuple[Certainty, Certainty, Certainty]:
            if rel_fn is not None:
                r = rel_fn(a, b)
                return r.same, r.inside, r.contains
            r = self.relation(a, b)
            return r.same, r.inside, r.contains

        same_c, inside_c, contains_c = get_rel(expr, m.expr)
        touch_c = either(same_c, inside_c, contains_c)

        if m.kind == "parent":
            if atom == "absent" and not self.exists_always(expr):
                if contains_c != "never":
                    return (
                        True,
                        contains_c == "always" and not m.conditional,
                        f"missing parent creation for {m.expr.pattern} may create {expr.pattern}",
                    )
            return False, False, ""

        if touch_c == "never":
            return False, False, ""

        if m.is_unknown_effect:
            return (
                True,
                False,
                f"unassigned port {m.name} has unknown effect on {expr.pattern}",
            )

        if atom == "absent":
            if m.kind == "temp":
                return (
                    True,
                    same_c == "always" and not m.conditional,
                    f"temp {m.name} may remain at {m.expr.pattern}",
                )
            if m.supplies:
                hit = either(same_c, contains_c)
                if hit != "never":
                    always = (
                        (same_c == "always" or contains_c == "always")
                        and not m.conditional
                    )
                    return (
                        True,
                        always,
                        f"{m.name} may create {m.expr.pattern}, violating Absent",
                    )
            return False, False, ""

        if atom in ("exists", "read", "list"):
            if m.deletes:
                hit = either(same_c, inside_c)
                if hit != "never":
                    always = (
                        (same_c == "always" or inside_c == "always")
                        and not m.conditional
                        and m.kind != "replace"
                    )
                    verb = "replace may delete" if m.kind == "replace" else "may delete"
                    return (
                        True,
                        always,
                        f"{m.name} ({verb}) {m.expr.pattern}, violating {atom}",
                    )
            if m.kind == "temp" and atom in ("read", "list"):
                return (
                    True,
                    same_c == "always" and not m.conditional,
                    f"temp {m.name} may overwrite/remove {m.expr.pattern}",
                )
            return False, False, ""

        if atom == "file":
            if m.kind == "temp" or (m.supplies and "file" not in m.expr.declares.ensures):
                if same_c != "never":
                    return (
                        True,
                        False,
                        f"{m.name} may replace {m.expr.pattern} with non-file",
                    )
            return False, False, ""

        if atom == "dir":
            if m.kind == "temp" or (m.supplies and "dir" not in m.expr.declares.ensures):
                if same_c != "never":
                    return (
                        True,
                        False,
                        f"{m.name} may replace {m.expr.pattern} with non-dir",
                    )
            return False, False, ""

        if atom in ("create", "write"):
            if m.deletes and inside_c != "never":
                return (
                    True,
                    inside_c == "always" and not m.conditional,
                    f"{m.name} may delete ancestor {m.expr.pattern} of {expr.pattern}",
                )
            return False, False, ""

        return False, False, ""

    def fact_holds(
        self,
        f: Fact,
        expr: PathExpr,
        atom: str,
        *,
        certain: bool = True,
        rel_fn: Any = None,
    ) -> bool:
        def ok(how: Literal["same", "inside", "contains"]) -> bool:
            c = getattr(rel_fn(expr, f.expr), how) if rel_fn is not None else self.rel(expr, f.expr, how)
            return c == "always" if certain else c != "never"

        if atom in (f.atom, *_IMPLIES.get(f.atom, ())) and ok("same"):
            return True
        if atom in ("exists", "dir") and f.atom in ("exists", *_IMPLIES) and ok("contains"):
            return True
        return atom == "absent" and f.atom == "absent" and ok("inside")

    def fact_key_entails(self, fk: FactKey, expr: PathExpr, atom: str) -> bool:
        """Whether a lost fact key ``(atom, pattern)`` entails ``atom(expr)``."""
        f_atom, f_pat = fk
        if f_atom not in (atom, *_IMPLIES.get(atom, ())):
            # Also handle f_atom implying atom (e.g. read -> exists).
            if atom not in _IMPLIES.get(f_atom, ()):
                if not (atom in ("exists", "dir") and f_atom in ("exists", *_IMPLIES)):
                    return False
        if f_pat == expr.pattern:
            if atom in (f_atom, *_IMPLIES.get(f_atom, ())):
                return True
        # Fall back to exact expression lookup? No: handle matching via helper.
        return False

    def survive(
        self, facts: Sequence[Fact], muts: Iterable[Mutation]
    ) -> tuple[Fact, ...]:
        m_list = list(muts)
        if not m_list:
            return tuple(sorted({f.key(): f for f in facts}.values(), key=lambda f: f.key()))
        kept = [f for f in facts if not any(self.mut_touches_expr(m, f.expr) for m in m_list)]
        return tuple(sorted({f.key(): f for f in kept}.values(), key=lambda f: f.key()))

    def killed_keys(
        self, facts: Sequence[Fact], muts: Iterable[Mutation]
    ) -> frozenset[FactKey]:
        m_list = list(muts)
        if not m_list or not facts:
            return frozenset()
        return frozenset(
            f.key() for f in facts if any(self.mut_touches_expr(m, f.expr) for m in m_list)
        )

    def gen_merge(self, a: Sequence[Fact], b: Sequence[Fact]) -> tuple[Fact, ...]:
        """Right-biased merge of canonical fact maps (strictly associative)."""
        d: dict[FactKey, Fact] = {f.key(): f for f in a}
        for f in b:
            d[f.key()] = f
        return tuple(d[k] for k in sorted(d))

    def intersect_facts(
        self, a: Sequence[Fact], b: Sequence[Fact]
    ) -> tuple[Fact, ...]:
        candidates: list[Fact] = []
        for f in (*a, *b):
            candidates.append(f)
            for imp in _IMPLIES.get(f.atom, ()):
                candidates.append(Fact(imp, f.expr, f.origin))

        # Common parent directories implied by both branches establishing a child.
        present_a = [f for f in a if f.atom in ("exists", *_IMPLIES)]
        present_b = [f for f in b if f.atom in ("exists", *_IMPLIES)]
        for fa in present_a:
            for fb in present_b:
                av, bv = _view(fa.expr, self._memo), _view(fb.expr, self._memo)
                k = _common(av, bv, self.shared, self._memo)
                if k is not None and k < len(av.parts) and k < len(bv.parts):
                    parent = PathExpr(av.head, av.parts[:k])
                    if not isinstance(parent.head, Deferred):
                        candidates.append(Fact("exists", parent, fa.origin))
                        candidates.append(Fact("dir", parent, fa.origin))

        kept: dict[FactKey, Fact] = {}
        for c in candidates:
            ck = c.key()
            if ck in kept:
                continue
            in_a = any(self.fact_holds(fa, c.expr, c.atom, certain=True) for fa in a)
            in_b = any(self.fact_holds(fb, c.expr, c.atom, certain=True) for fb in b)
            if in_a and in_b:
                kept[ck] = c
        return tuple(kept[k] for k in sorted(kept))

    def compose_norm(
        self, a: NormalTransformer, b: NormalTransformer
    ) -> NormalTransformer:
        """Strictly associative sequential composition ``a ; b``."""
        surv = self.survive(a.gen, b.kill)
        gen = self.gen_merge(surv, b.gen)
        kill = a.kill | b.kill
        pc = a.parent_creations | b.parent_creations
        lost = a.lost | b.lost | self.killed_keys(a.gen, b.kill)
        return NormalTransformer(gen=gen, kill=kill, parent_creations=pc, lost=lost)

    def compose_norm_abort(
        self, n: NormalTransformer, p: AbortPath
    ) -> AbortPath:
        """Compose normal prefix ``n`` with abort cut ``p``."""
        surv = self.survive(n.gen, p.kill)
        gen = self.gen_merge(surv, p.gen)
        kill = n.kill | p.kill
        pc = n.parent_creations | p.parent_creations
        lost = n.lost | p.lost | self.killed_keys(n.gen, p.kill)
        n_phase: AbortPhase = "pre_commit" if not n.kill else "mid_body"
        phase = n_phase if _PHASE_RANK[n_phase] >= _PHASE_RANK[p.phase] else p.phase
        return AbortPath(
            phase=phase,
            kill=kill,
            gen=gen,
            parent_creations=pc,
            lost=lost,
            cut_label=p.cut_label,
        )

    def prune_abort_paths(self, paths: Iterable[AbortPath]) -> frozenset[AbortPath]:
        """Keep the exact antichain of non-dominated abort paths."""
        # p1 dominates p2 (p1 is at least as bad as p2) iff:
        #   p1.kill >= p2.kill, p1.pc >= p2.pc, p1.must_keys <= p2.must_keys,
        #   and phase/cut_label preserved (only drop if same cut_label or
        #   strictly worse in kill/gen with >= phase).
        uniq = list(set(paths))
        kept: list[AbortPath] = []
        for i, p in enumerate(uniq):
            dominated = False
            for j, q in enumerate(uniq):
                if i == j:
                    continue
                if q.cut_label != p.cut_label:
                    continue
                if (
                    q.kill >= p.kill
                    and q.parent_creations >= p.parent_creations
                    and q.lost >= p.lost
                    and q.must_keys <= p.must_keys
                    and _PHASE_RANK[q.phase] >= _PHASE_RANK[p.phase]
                ):
                    if (
                        q.kill != p.kill
                        or q.parent_creations != p.parent_creations
                        or q.lost != p.lost
                        or q.must_keys != p.must_keys
                        or q.phase != p.phase
                    ):
                        dominated = True
                        break
            if not dominated:
                kept.append(p)
        return frozenset(kept)

    def shift_site(self, prefix: NormalTransformer, s: ObligationSite) -> ObligationSite:
        """Shift obligation site ``s`` right across prefix transformer ``prefix``."""
        surv = self.survive(prefix.gen, s.prior_kill)
        new_gen = self.gen_merge(surv, s.prior_gen)
        new_lost = prefix.lost | s.prior_lost | self.killed_keys(prefix.gen, s.prior_kill)
        new_kill = prefix.kill | s.prior_kill
        return ObligationSite(
            port=s.port,
            atom=s.atom,
            conditional=s.conditional,
            context=s.context,
            prior_kill=new_kill,
            prior_gen=new_gen,
            prior_lost=new_lost,
            forced_status=s.forced_status,
            forced_by=s.forced_by,
            forced_context=s.forced_context,
        )

    def eval_site(
        self,
        s: ObligationSite,
        given: Sequence[Fact],
        assumptions: frozenset[str],
    ) -> ObligationRecord:
        if s.forced_status is not None:
            return ObligationRecord(
                port=s.port,
                atom=s.atom,
                status=s.forced_status,
                by=s.forced_by,
                context=s.forced_context or s.context,
                answer_kind="conditional",
                assumptions=assumptions,
            )
        if s.atom not in _KEPT:
            return ObligationRecord(
                port=s.port,
                atom=s.atom,
                status="external",
                by=None,
                context=s.context,
                answer_kind="unknown",
                assumptions=assumptions,
            )
        avail = self.gen_merge(given, s.prior_gen)
        for f in avail:
            if self.fact_holds(f, s.port.expr, s.atom, certain=True):
                return ObligationRecord(
                    port=s.port,
                    atom=s.atom,
                    status="discharged",
                    by=f.origin,
                    context=s.context,
                    answer_kind="conditional",
                    assumptions=assumptions,
                )
        excluded = [b if s.atom == a else a for a, b in _EXCLUSIVE if s.atom in (a, b)]
        if s.atom in ("file", "dir") and any(
            self.fact_holds(f, s.port.expr, "exists", certain=True) for f in avail
        ):
            excluded.append("dir" if s.atom == "file" else "file")
        for other in excluded:
            for f in avail:
                if self.fact_holds(f, s.port.expr, other, certain=True):
                    return ObligationRecord(
                        port=s.port,
                        atom=s.atom,
                        status="refuted",
                        by=f.origin,
                        context=s.context,
                        answer_kind="conditional",
                        assumptions=assumptions,
                    )
        for other in excluded:
            for f in avail:
                if self.fact_holds(f, s.port.expr, other, certain=False):
                    return ObligationRecord(
                        port=s.port,
                        atom=s.atom,
                        status="at risk",
                        by=f.origin,
                        context=s.context,
                        answer_kind="unknown",
                        assumptions=assumptions,
                    )
        # Check whether any mutation in prior_kill touched a lost fact matching
        # this obligation, or directly violates the atom.
        sorted_kill = sorted(s.prior_kill, key=lambda m: m.sort_key())
        for fk in sorted(s.prior_lost):
            f_atom, f_pat = fk
            if f_pat == s.port.expr.pattern and s.atom in (f_atom, *_IMPLIES.get(f_atom, ())):
                offender = next(
                    (m for m in sorted_kill if self.mut_touches_expr(m, s.port.expr)),
                    None,
                )
                return ObligationRecord(
                    port=s.port,
                    atom=s.atom,
                    status="at risk",
                    by=offender,
                    context=s.context,
                    answer_kind="unknown",
                    assumptions=assumptions,
                )
        for m in sorted_kill:
            if self.mut_touches_expr(m, s.port.expr):
                may_v, _, _ = self.mut_violates_atom(m, s.port.expr, s.atom)
                if may_v:
                    return ObligationRecord(
                        port=s.port,
                        atom=s.atom,
                        status="at risk",
                        by=m,
                        context=s.context,
                        answer_kind="unknown",
                        assumptions=assumptions,
                    )
        return ObligationRecord(
            port=s.port,
            atom=s.atom,
            status="external",
            by=None,
            context=s.context,
            answer_kind="unknown",
            assumptions=assumptions,
        )


# -- summary computation -------------------------------------------------------


def _collect_existing(term: Term, base: tuple[PathExpr, ...]) -> tuple[PathExpr, ...]:
    seen: dict[str, PathExpr] = {e.pattern: e for e in base}

    def visit(t: Term) -> None:
        if isinstance(t, Atomic):
            for e in t.existing:
                seen.setdefault(e.pattern, e)
        elif isinstance(t, (Seq, Par, Alt)):
            visit(t.a)
            visit(t.b)
        elif isinstance(t, Branch):
            visit(t.body)
        elif isinstance(t, Barrier):
            visit(t.stage)
        elif isinstance(t, (Each, Retry)):
            visit(t.body)
        elif isinstance(t, Bound):
            visit(_apply_bound(t.body, t.env_dict))

    visit(term)
    return tuple(seen.values())


def _collect_exprs(term: Term, existing: tuple[PathExpr, ...]) -> list[PathExpr]:
    out: list[PathExpr] = list(existing)

    def visit(t: Term) -> None:
        if isinstance(t, Atomic):
            out.extend(t.step.paths.values())
            for x in (*t.temps, *t.abort_temps, *t.replaces, *t.post_commit):
                out.append(x.expr)
        elif isinstance(t, (Seq, Par, Alt)):
            visit(t.a)
            visit(t.b)
        elif isinstance(t, Branch):
            visit(t.body)
        elif isinstance(t, Barrier):
            visit(t.stage)
        elif isinstance(t, (Each, Retry)):
            visit(t.body)
        elif isinstance(t, Bound):
            visit(_apply_bound(t.body, t.env_dict))

    visit(term)
    return out


def _given_facts(existing: Sequence[PathExpr]) -> tuple[Fact, ...]:
    return tuple(
        sorted(
            (
                Fact("exists", e, PortRef("", "existing", e, is_given=True))
                for e in existing
            ),
            key=lambda f: f.key(),
        )
    )


def summarize(
    term: Term,
    *,
    existing: Iterable[PathExpr | str] = (),
    shared: bool = True,
    builtin_values: bool = True,
    thorough: bool = False,
) -> Summary:
    """Compute the canonical dual-outcome effect summary of ``term``."""
    base_ex = tuple(e if isinstance(e, PathExpr) else P(e) for e in existing)
    all_ex = _collect_existing(term, base_ex)
    eng = _Engine(
        shared=shared,
        builtin_values=builtin_values,
        thorough=thorough,
        existing=all_ex,
    )
    eng.reserve(_collect_exprs(term, all_ex))
    return _summarize(term, eng, all_ex)


def _summarize(term: Term, eng: _Engine, existing: tuple[PathExpr, ...]) -> Summary:
    if isinstance(term, Atomic):
        return _summarize_atomic(term, eng, existing)
    if isinstance(term, Seq):
        return _summarize_seq(term, eng, existing)
    if isinstance(term, Par):
        return _summarize_par(term, eng, existing)
    if isinstance(term, Alt):
        return _summarize_alt(term, eng, existing)
    if isinstance(term, Branch):
        return _summarize_branch(term, eng, existing)
    if isinstance(term, Barrier):
        return _summarize_barrier(term, eng, existing)
    if isinstance(term, Each):
        return _summarize_each(term, eng, existing)
    if isinstance(term, Retry):
        return _summarize_retry(term, eng, existing)
    if isinstance(term, Bound):
        return _summarize(_apply_bound(term.body, term.env_dict), eng, existing)
    raise TypeError(f"unsupported term: {term!r}")


def _check_not_deleting_existing(
    pr: PortRef, existing: Sequence[PathExpr], eng: _Engine
) -> None:
    if not pr.deletes:
        return
    for ex in existing:
        if eng.rel(pr.expr, ex, "same") != "never" or eng.rel(pr.expr, ex, "contains") != "never":
            raise ValueError(
                f"{pr} may delete {ex.pattern} or a directory above it,"
                " so it cannot be given as existing"
            )


def _summarize_atomic(
    term: Atomic, eng: _Engine, existing: tuple[PathExpr, ...]
) -> Summary:
    step_name = term.name or "step"
    open_set = set(term.open)
    opt_set = set(term.optional)
    replace_by_name = {r.name: r for r in term.replaces}

    ports: list[PortRef] = []
    entry_reqs: list[EntryReq] = []
    entry_facts: list[Fact] = []
    entry_present: list[PortRef] = []
    entry_checks_creation: list[PortRef] = []
    sites: list[ObligationSite] = []

    norm_muts: set[Mutation] = set()
    norm_pc: set[Mutation] = set()
    pre_abort_muts: set[Mutation] = set()
    pre_abort_pc: set[Mutation] = set()
    main_muts: set[Mutation] = set()
    main_pc: set[Mutation] = set()
    post_muts: set[Mutation] = set()
    post_pc: set[Mutation] = set()

    norm_ensures: list[Fact] = []
    main_ensures: list[Fact] = []

    assumptions = set(BASE_ASSUMPTIONS)
    if eng.builtin_values:
        assumptions.add(BUILTIN_VALUES)

    for eff in term.step.effects():
        rep = replace_by_name.get(eff.name)
        is_open = bool(eff.expr.param_names & (open_set | (rep.open if rep else frozenset())))
        is_opt = eff.name in opt_set or (rep.optional if rep else False) or is_open
        verbs = frozenset(eff.verbs)
        kind: MutationKind = "port"
        if rep is not None:
            verbs = verbs | {"delete"}
            kind = "replace"
        elif not verbs:
            kind = "unassigned"

        pr = PortRef(
            step_name,
            eff.name,
            eff.expr,
            verbs,
            kind=kind,
            is_open=is_open,
            is_optional=is_opt,
        )
        ports.append(pr)
        _check_not_deleting_existing(pr, existing, eng)

        for atom in sorted(pr.requires):
            entry_reqs.append(EntryReq(pr, atom, conditional=is_opt))
            sites.append(ObligationSite(port=pr, atom=atom, conditional=is_opt))
            if not is_open and not is_opt and atom in _KEPT:
                entry_facts.append(Fact(atom, pr.expr, pr))
        if not is_open and not is_opt and (pr.requires & _PRESENT):
            entry_present.append(pr)
        if pr.checks_creation:
            entry_checks_creation.append(pr)

        is_mut = bool(verbs & (SUPPLY_VERBS | DELETE_VERBS)) or kind in (
            "replace",
            "unassigned",
        )
        if is_mut:
            m = Mutation(step_name, eff.name, eff.expr, verbs, kind=kind, conditional=is_opt)
            norm_muts.add(m)
            main_muts.add(m)
            if not term.atomic_commit:
                pre_abort_muts.add(m)
            if pr.supplies or kind == "unassigned":
                pm = Mutation(
                    step_name,
                    eff.name,
                    eff.expr,
                    frozenset({"create"}),
                    kind="parent",
                    conditional=is_opt,
                )
                norm_pc.add(pm)
                main_pc.add(pm)
                pre_abort_pc.add(pm)
                norm_muts.add(pm)
                main_muts.add(pm)
                pre_abort_muts.add(pm)

        if not is_opt and not is_open and kind != "replace":
            for atom in sorted(pr.ensures & _KEPT):
                f = Fact(atom, pr.expr, pr)
                norm_ensures.append(f)
                main_ensures.append(f)

    # Replaces not already declared as a step port.
    for rep in term.replaces:
        if rep.name in term.step.paths:
            continue
        is_open = bool(rep.expr.param_names & (open_set | rep.open))
        is_opt = rep.optional or is_open
        verbs = rep.expr.declares.verbs | {"delete"}
        pr = PortRef(
            step_name,
            rep.name,
            rep.expr,
            verbs,
            kind="replace",
            is_open=is_open,
            is_optional=is_opt,
        )
        ports.append(pr)
        _check_not_deleting_existing(pr, existing, eng)
        m = Mutation(step_name, rep.name, rep.expr, verbs, kind="replace", conditional=is_opt)
        norm_muts.add(m)
        main_muts.add(m)
        if not term.atomic_commit:
            pre_abort_muts.add(m)
        if pr.supplies:
            pm = Mutation(
                step_name,
                rep.name,
                rep.expr,
                frozenset({"create"}),
                kind="parent",
                conditional=is_opt,
            )
            norm_pc.add(pm)
            main_pc.add(pm)
            pre_abort_pc.add(pm)
            norm_muts.add(pm)
            main_muts.add(pm)
            pre_abort_muts.add(pm)

    # Temporary paths: mutated in norm + abort; absent ONLY in norm.
    for tmp in term.temps:
        pr = PortRef(step_name, tmp.name, tmp.expr, _TEMP_VERBS, kind="temp")
        ports.append(pr)
        for atom in sorted(tmp.expr.declares.requires):
            entry_reqs.append(EntryReq(pr, atom, conditional=False))
            sites.append(ObligationSite(port=pr, atom=atom, conditional=False))
            if atom in _KEPT:
                entry_facts.append(Fact(atom, tmp.expr, pr))
        tm = Mutation(step_name, tmp.name, tmp.expr, _TEMP_VERBS, kind="temp")
        pm = Mutation(step_name, tmp.name, tmp.expr, frozenset({"create"}), kind="parent")
        norm_muts.update((tm, pm))
        main_muts.update((tm, pm))
        pre_abort_muts.update((tm, pm))
        norm_pc.add(pm)
        main_pc.add(pm)
        pre_abort_pc.add(pm)
        norm_ensures.append(Fact("absent", tmp.expr, pr))

    # Abort-only temporaries (crash logs, rollback staging).
    for tmp in term.abort_temps:
        pr = PortRef(
            step_name, tmp.name, tmp.expr, _TEMP_VERBS, kind="temp", is_optional=True
        )
        ports.append(pr)
        tm = Mutation(step_name, tmp.name, tmp.expr, _TEMP_VERBS, kind="temp")
        pm = Mutation(step_name, tmp.name, tmp.expr, frozenset({"create"}), kind="parent")
        pre_abort_muts.update((tm, pm))
        pre_abort_pc.add(pm)

    # Post-commit actions (executed after main atomic commit/rename).
    for pc in term.post_commit:
        is_open = bool(pc.expr.param_names & (open_set | pc.open))
        pr = PortRef(
            step_name,
            pc.name,
            pc.expr,
            pc.verbs,
            kind="post_commit",
            is_open=is_open,
            is_optional=is_open,
        )
        ports.append(pr)
        _check_not_deleting_existing(pr, existing, eng)
        pm_act = Mutation(
            step_name,
            pc.name,
            pc.expr,
            pc.verbs,
            kind="post_commit",
            conditional=is_open,
        )
        norm_muts.add(pm_act)
        post_muts.add(pm_act)
        if pr.supplies:
            pp = Mutation(
                step_name,
                pc.name,
                pc.expr,
                frozenset({"create"}),
                kind="parent",
                conditional=is_open,
            )
            norm_pc.add(pp)
            post_pc.add(pp)
            norm_muts.add(pp)
            post_muts.add(pp)
        if not is_open:
            for atom in sorted(pr.ensures & _KEPT):
                norm_ensures.append(Fact(atom, pc.expr, pr))

    # Normal transformer: surviving entry facts + exit ensures.
    kept_entry_n = eng.survive(entry_facts, norm_muts)
    lost_n = eng.killed_keys(entry_facts, norm_muts)
    norm_gen = eng.gen_merge(kept_entry_n, norm_ensures)
    norm = NormalTransformer(
        gen=norm_gen,
        kill=frozenset(norm_muts),
        parent_creations=frozenset(norm_pc),
        lost=lost_n,
    )

    # Multi-phase abort paths.
    abort_paths: set[AbortPath] = set()
    if term.atomic_commit:
        kept_pre = eng.survive(entry_facts, pre_abort_muts)
        lost_pre = eng.killed_keys(entry_facts, pre_abort_muts)
        abort_paths.add(
            AbortPath(
                phase="pre_commit",
                kill=frozenset(pre_abort_muts),
                gen=kept_pre,
                parent_creations=frozenset(pre_abort_pc),
                lost=lost_pre,
                cut_label="before_commit",
            )
        )
    else:
        kept_mid = eng.survive(entry_facts, pre_abort_muts)
        lost_mid = eng.killed_keys(entry_facts, pre_abort_muts)
        abort_paths.add(
            AbortPath(
                phase="mid_body" if main_muts else "pre_commit",
                kill=frozenset(pre_abort_muts),
                gen=kept_mid,
                parent_creations=frozenset(pre_abort_pc),
                lost=lost_mid,
                cut_label="partial_write" if main_muts else "before_commit",
            )
        )

    if term.post_commit:
        # Cut 1: main commit/renames SUCCEEDED, post-commit tail has NOT run!
        main_kill = frozenset(main_muts | pre_abort_muts)
        main_all_pc = frozenset(main_pc | pre_abort_pc)
        kept_m = eng.survive(entry_facts, main_kill)
        lost_m = eng.killed_keys(entry_facts, main_kill)
        # Main ensures hold at this cut only if not touched by temps/replaces.
        post_cut_gen = eng.gen_merge(kept_m, main_ensures)
        cut_lbl = term.post_commit[0].cut_label
        abort_paths.add(
            AbortPath(
                phase="post_commit",
                kill=main_kill,
                gen=post_cut_gen,
                parent_creations=main_all_pc,
                lost=lost_m,
                cut_label=cut_lbl,
            )
        )
        # Cut 2: main commit succeeded and post-commit tail partially ran.
        full_kill = frozenset(main_kill | post_muts)
        full_pc = frozenset(main_all_pc | post_pc)
        kept_f = eng.survive(entry_facts, full_kill)
        lost_f = eng.killed_keys(entry_facts, full_kill)
        abort_paths.add(
            AbortPath(
                phase="post_commit",
                kill=full_kill,
                gen=kept_f,
                parent_creations=full_pc,
                lost=lost_f,
                cut_label=f"{cut_lbl}_partial_tail",
            )
        )

    given = _given_facts(existing)
    assump_fs = frozenset(assumptions)
    sites_t = tuple(sites)
    reqs = tuple(eng.eval_site(s, given, assump_fs) for s in sites_t)
    return Summary(
        norm=norm,
        abort_paths=frozenset(abort_paths),
        sites=sites_t,
        req=reqs,
        clashes=(),
        entry_reqs=tuple(entry_reqs),
        entry_present=tuple(entry_present),
        entry_checks_creation=tuple(entry_checks_creation),
        ports=tuple(ports),
        step_names=frozenset({step_name}),
        branches=(),
        barriers=frozenset(),
        assumptions=assump_fs,
        existing=existing,
    )


def _summarize_seq(
    term: Seq, eng: _Engine, existing: tuple[PathExpr, ...]
) -> Summary:
    sa = _summarize(term.a, eng, existing)
    sb = _summarize(term.b, eng, existing)

    norm = eng.compose_norm(sa.norm, sb.norm)
    abort_paths = sa.abort_paths | {
        eng.compose_norm_abort(sa.norm, p) for p in sb.abort_paths
    }
    shifted_b = tuple(eng.shift_site(sa.norm, s) for s in sb.sites)
    sites = (*sa.sites, *shifted_b)

    given = _given_facts(existing)
    assumptions = sa.assumptions | sb.assumptions
    reqs = tuple(eng.eval_site(s, given, assumptions) for s in sites)

    # Entry requirements exposed on retry: A's always, plus B's whose site
    # is NOT guaranteed discharged by A's normal prefix.
    b_discharged = {
        (str(r.port), r.atom)
        for s, r in zip(shifted_b, reqs[len(sa.sites) :])
        if r.status == "discharged"
    }
    exposed_b = tuple(
        er for er in sb.entry_reqs if (str(er.port), er.atom) not in b_discharged
    )
    return Summary(
        norm=norm,
        abort_paths=frozenset(abort_paths),
        sites=sites,
        req=reqs,
        clashes=(*sa.clashes, *sb.clashes),
        entry_reqs=(*sa.entry_reqs, *exposed_b),
        entry_present=sa.entry_present,
        entry_checks_creation=(*sa.entry_checks_creation, *sb.entry_checks_creation),
        ports=(*sa.ports, *sb.ports),
        step_names=sa.step_names | sb.step_names,
        branches=(*sa.branches, *sb.branches),
        barriers=sa.barriers | sb.barriers,
        assumptions=assumptions,
        existing=existing,
        collapsed=sa.collapsed or sb.collapsed,
    )


def _summarize_branch(
    term: Branch, eng: _Engine, existing: tuple[PathExpr, ...]
) -> Summary:
    sb = _summarize(term.body, eng, existing)
    fp = BranchFootprint(
        label=term.label,
        norm=sb.norm,
        abort_paths=sb.abort_paths,
        has_post_commit=sb.has_post_commit_abort,
    )
    return Summary(
        norm=sb.norm,
        abort_paths=sb.abort_paths,
        sites=sb.sites,
        req=sb.req,
        clashes=sb.clashes,
        entry_reqs=sb.entry_reqs,
        entry_present=sb.entry_present,
        entry_checks_creation=sb.entry_checks_creation,
        ports=sb.ports,
        step_names=sb.step_names,
        branches=(fp, *sb.branches),
        barriers=sb.barriers,
        assumptions=sb.assumptions,
        existing=existing,
        collapsed=sb.collapsed,
    )


def _summarize_barrier(
    term: Barrier, eng: _Engine, existing: tuple[PathExpr, ...]
) -> Summary:
    st = _summarize(term.stage, eng, existing)
    return Summary(
        norm=st.norm,
        abort_paths=st.abort_paths,
        sites=st.sites,
        req=st.req,
        clashes=st.clashes,
        entry_reqs=st.entry_reqs,
        entry_present=st.entry_present,
        entry_checks_creation=st.entry_checks_creation,
        ports=st.ports,
        step_names=st.step_names,
        branches=st.branches,
        barriers=st.barriers | {term.name},
        assumptions=st.assumptions,
        existing=existing,
        collapsed=st.collapsed,
    )


def _summarize_alt(
    term: Alt, eng: _Engine, existing: tuple[PathExpr, ...]
) -> Summary:
    sa = _summarize(term.a, eng, existing)
    sb = _summarize(term.b, eng, existing)

    norm_gen = eng.intersect_facts(sa.norm.gen, sb.norm.gen)
    norm = NormalTransformer(
        gen=norm_gen,
        kill=sa.norm.kill | sb.norm.kill,
        parent_creations=sa.norm.parent_creations | sb.norm.parent_creations,
        lost=sa.norm.lost | sb.norm.lost,
    )
    abort_paths = eng.prune_abort_paths(sa.abort_paths | sb.abort_paths)
    sites = tuple(
        ObligationSite(
            port=s.port,
            atom=s.atom,
            conditional=True,
            context=s.context,
            prior_kill=s.prior_kill,
            prior_gen=s.prior_gen,
            prior_lost=s.prior_lost,
            forced_status=s.forced_status,
            forced_by=s.forced_by,
            forced_context=s.forced_context,
        )
        for s in (*sa.sites, *sb.sites)
    )
    given = _given_facts(existing)
    assumptions = sa.assumptions | sb.assumptions
    reqs = tuple(eng.eval_site(s, given, assumptions) for s in sites)
    entry_reqs = tuple(
        EntryReq(er.port, er.atom, conditional=True)
        for er in (*sa.entry_reqs, *sb.entry_reqs)
    )
    return Summary(
        norm=norm,
        abort_paths=abort_paths,
        sites=sites,
        req=reqs,
        clashes=(*sa.clashes, *sb.clashes),
        entry_reqs=entry_reqs,
        entry_present=(),
        entry_checks_creation=(*sa.entry_checks_creation, *sb.entry_checks_creation),
        ports=(*sa.ports, *sb.ports),
        step_names=sa.step_names | sb.step_names,
        branches=(*sa.branches, *sb.branches),
        barriers=sa.barriers | sb.barriers,
        assumptions=assumptions,
        existing=existing,
        collapsed=sa.collapsed or sb.collapsed,
    )


def _pair_clashes(
    sa: Summary,
    sb: Summary,
    eng: _Engine,
    existing: tuple[PathExpr, ...],
    *,
    phase: AbortPhase | Literal["norm"] = "norm",
    rel_fn: Any = None,
    cross_shared: frozenset[str] | None = None,
    assumptions: frozenset[str] = BASE_ASSUMPTIONS,
) -> list[Clash]:
    out: list[Clash] = []
    seen: set[tuple[str, str, str, str, str]] = set()

    def relation(a: PathExpr, b: PathExpr) -> tuple[Certainty, Certainty, Certainty]:
        if rel_fn is not None:
            r = rel_fn(a, b)
            return r.same, r.inside, r.contains
        r = eng.relation(a, b)
        return r.same, r.inside, r.contains

    def touch_of(a: PathExpr, b: PathExpr) -> Certainty:
        return either(*relation(a, b))

    def cross_parent(a: PathExpr, b: PathExpr) -> tuple[bool, PathExpr | None]:
        if cross_shared is None:
            return eng.shared_parent(a, b, existing)
        names = _fresh(
            a.param_names | b.param_names | cross_shared, b.param_names - cross_shared
        )
        return eng.shared_parent(a, _renamed(b, names), existing)

    def ak(c: Certainty) -> AnswerKind:
        if c == "sometimes":
            return "witnessed"
        if c == "unknown":
            return "unknown"
        return "conditional"

    def emit(
        kind: ClashKind,
        first: PortRef | Mutation,
        second: PortRef | Mutation,
        cert: Certainty,
        via: str,
        reason: str,
    ) -> None:
        key = (kind, str(first), str(second), via, phase)
        if key not in seen:
            seen.add(key)
            out.append(
                Clash(
                    kind=kind,
                    first=first,
                    second=second,
                    certainty=cert,
                    via=via,
                    reason=reason,
                    phase=phase,
                    answer_kind=ak(cert),
                    assumptions=assumptions,
                )
            )

    if phase == "norm":
        muts_a = sa.norm.kill
        muts_b = sb.norm.kill
        pc_a = sa.norm.parent_creations
        pc_b = sb.norm.parent_creations
    else:
        muts_a = sa.norm.kill | sa.abort_may_mutations
        muts_b = sb.norm.kill | sb.abort_may_mutations
        pc_a = sa.norm.parent_creations | frozenset().union(
            *(p.parent_creations for p in sa.abort_paths)
        )
        pc_b = sb.norm.parent_creations | frozenset().union(
            *(p.parent_creations for p in sb.abort_paths)
        )

    real_a = sorted((m for m in muts_a if m.kind != "parent"), key=lambda m: m.sort_key())
    real_b = sorted((m for m in muts_b if m.kind != "parent"), key=lambda m: m.sort_key())
    for ma in real_a:
        for mb in real_b:
            c = touch_of(ma.expr, mb.expr)
            if c == "never":
                continue
            if ma.is_unknown_effect or mb.is_unknown_effect:
                emit("conflict", ma, mb, c, "unassigned", "unknown effect may touch concurrent mutation")
            elif ma.kind == "temp" or mb.kind == "temp":
                emit("conflict", ma, mb, c, "temp", "temporary file mutation touches concurrent mutation")
            elif ma.kind == "replace" or mb.kind == "replace":
                emit("conflict", ma, mb, c, "replace", "replace may delete or write concurrent mutation's path")
            elif ma.kind == "post_commit" or mb.kind == "post_commit":
                emit("conflict", ma, mb, c, "post_commit", "post-commit action touches concurrent mutation")
            elif ma.deletes or mb.deletes or (ma.supplies and mb.supplies):
                emit("conflict", ma, mb, c, "path", "concurrent write/delete or write/write or delete/delete")

    inputs_a = [p for p in sa.ports if p.is_input or p.observes]
    inputs_b = [p for p in sb.ports if p.is_input or p.observes]
    for src_muts, dst_inputs in ((real_a, inputs_b), (real_b, inputs_a)):
        for m in src_muts:
            for p in dst_inputs:
                c = touch_of(m.expr, p.expr)
                if c == "never":
                    continue
                if m.is_unknown_effect:
                    emit("conflict", m, p, c, "unassigned", "unknown effect may touch input")
                elif m.kind == "temp":
                    emit("conflict", m, p, c, "temp", "temp file touches input")
                elif m.deletes:
                    emit(
                        "hazard",
                        p,
                        m,
                        c,
                        "replace" if m.kind == "replace" else "path",
                        "deleter may remove path read/observed by other side",
                    )
                elif m.supplies:
                    emit(
                        "dependency",
                        m,
                        p,
                        c,
                        "path",
                        "producer writes path read/listed/observed by other side",
                    )

    for src_pc, dst_chk in ((pc_a, sb.entry_checks_creation), (pc_b, sa.entry_checks_creation)):
        for pm in sorted(src_pc, key=lambda m: m.sort_key()):
            for chk in dst_chk:
                missing, parent = cross_parent(pm.expr, chk.expr)
                if rel_fn is not None and missing and parent is not None:
                    missing = not eng.exists_always(parent, existing)
                if missing and parent is not None:
                    if any(
                        eng.rel(parent, p.expr, "contains") == "always"
                        for p in (*sa.entry_present, *sb.entry_present)
                    ):
                        missing = False
                if missing:
                    where = parent.pattern if parent is not None else "an ancestor"
                    emit(
                        "parent_conflict",
                        pm,
                        chk,
                        "unknown",
                        "parent",
                        f"creation may make missing {where} while {chk} checks creation",
                    )
    return out


def _cross_iter_hazards(
    sb: Summary,
    key: tuple[str, ...],
    shared: tuple[str, ...],
    eng: _Engine,
    existing: tuple[PathExpr, ...],
    assumptions: frozenset[str],
) -> tuple[list[Clash], dict[tuple[str, str], tuple[ObligationStatus, PortRef | Mutation, str]]]:
    """Check sequential cross-iteration precondition safety: ``B(k1) ; B(k2)``.

    Fixes PR #165's serial ``Each`` refutation: if iteration 1's normal or abort
    outcome can delete/create/invalidate a precondition of iteration 2 under
    ``Same(*shared), Differ(*key)``, report a ``cross_iter_hazard`` and mark the
    affected obligation ``refuted`` (when unconditional & always) or ``at risk``.
    """
    constraints = (
        *((Same(*sorted(shared)),) if shared else ()),
        Differ(*sorted(key)),
    )
    cache: dict[tuple[str, str], Relation] = {}

    def rel_fn(a: PathExpr, b: PathExpr) -> Relation:
        ck = (a.pattern, b.pattern)
        if ck not in cache:
            cache[ck] = relate_runs(a, b, *constraints, thorough=eng.thorough)
        return cache[ck]

    clashes: list[Clash] = []
    seen: set[tuple[str, str, str, str]] = set()
    overrides: dict[tuple[str, str], tuple[ObligationStatus, PortRef | Mutation, str]] = {}

    def record_override(
        port: PortRef,
        atom: str,
        status: ObligationStatus,
        by: PortRef | Mutation,
        reason: str,
    ) -> None:
        pk = (str(port), atom)
        prev = overrides.get(pk)
        if prev is None or (status == "refuted" and prev[0] != "refuted"):
            overrides[pk] = (status, by, reason)

    # Check both normal completion and abort cuts of iteration 1 against iteration 2's entry_reqs.
    stages: list[tuple[AbortPhase | Literal["norm"], frozenset[Mutation], tuple[Fact, ...]]] = [
        ("norm", sb.norm.kill, sb.norm.gen),
        *((p.phase, p.kill, p.gen) for p in sorted(sb.abort_paths, key=lambda x: (_PHASE_RANK[x.phase], x.cut_label))),
    ]
    for phase, muts, facts in stages:
        sorted_muts = sorted(muts, key=lambda m: m.sort_key())
        for er in sb.entry_reqs:
            # 1. Guaranteed fact refutation (e.g. iteration 1 ensures Absent(f) while iteration 2 requires Exists(f)).
            if er.atom in _KEPT:
                excluded = [b if er.atom == a else a for a, b in _EXCLUSIVE if er.atom in (a, b)]
                if er.atom in ("file", "dir") and any(
                    eng.fact_holds(f, er.port.expr, "exists", certain=True, rel_fn=rel_fn)
                    for f in facts
                ):
                    excluded.append("dir" if er.atom == "file" else "file")
                for other in excluded:
                    for f in facts:
                        if eng.fact_holds(f, er.port.expr, other, certain=True, rel_fn=rel_fn):
                            msg = (
                                f"prior iteration establishes {other}({f.expr.pattern})"
                                f" in {phase}, refuting {er.atom} on next iteration"
                            )
                            ck = (str(f.origin), str(er.port), er.atom, phase)
                            if ck not in seen:
                                seen.add(ck)
                                clashes.append(
                                    Clash(
                                        kind="cross_iter_hazard",
                                        first=f.origin,
                                        second=er.port,
                                        certainty="always",
                                        via="cross_iter",
                                        reason=msg,
                                        phase=phase,
                                        answer_kind="conditional",
                                        assumptions=assumptions,
                                    )
                                )
                            if phase == "norm" and not er.conditional:
                                record_override(er.port, er.atom, "refuted", f.origin, msg)
                            else:
                                record_override(er.port, er.atom, "at risk", f.origin, msg)

            # 2. Mutation violation (e.g. iteration 1 deletes or writes a file needed by iteration 2).
            for m in sorted_muts:
                if m.kind == "parent":
                    # Only flag parent creation vs Absent or Creatable/Writable checks.
                    if er.atom not in ("absent", "create", "write"):
                        continue
                may_v, always_v, reason = eng.mut_violates_atom(
                    m, er.port.expr, er.atom, rel_fn=rel_fn
                )
                if not may_v:
                    continue
                cert: Certainty = "always" if always_v else "unknown"
                ak: AnswerKind = "conditional" if always_v else "unknown"
                ck = (str(m), str(er.port), er.atom, phase)
                if ck not in seen:
                    seen.add(ck)
                    clashes.append(
                        Clash(
                            kind="cross_iter_hazard",
                            first=m,
                            second=er.port,
                            certainty=cert,
                            via="cross_iter",
                            reason=f"iteration 1 ({phase}): {reason}",
                            phase=phase,
                            answer_kind=ak,
                            assumptions=assumptions,
                        )
                    )
                if phase == "norm" and always_v and not er.conditional:
                    record_override(er.port, er.atom, "refuted", m, reason)
                else:
                    record_override(er.port, er.atom, "at risk", m, reason)
    return clashes, overrides


def _summarize_par(
    term: Par, eng: _Engine, existing: tuple[PathExpr, ...]
) -> Summary:
    sa = _summarize(term.a, eng, existing)
    sb = _summarize(term.b, eng, existing)

    a_all_kill = sa.norm.kill | sa.abort_may_mutations
    b_all_kill = sb.norm.kill | sb.abort_may_mutations

    a_norm_gen = eng.survive(sa.norm.gen, sb.norm.kill)
    b_norm_gen = eng.survive(sb.norm.gen, sa.norm.kill)
    norm = NormalTransformer(
        gen=eng.gen_merge(a_norm_gen, b_norm_gen),
        kill=sa.norm.kill | sb.norm.kill,
        parent_creations=sa.norm.parent_creations | sb.norm.parent_creations,
        lost=(
            sa.norm.lost
            | sb.norm.lost
            | eng.killed_keys(sa.norm.gen, sb.norm.kill)
            | eng.killed_keys(sb.norm.gen, sa.norm.kill)
        ),
    )

    def combine_par_abort(p: AbortPath, q_kill: frozenset[Mutation], q_gen: tuple[Fact, ...], q_pc: frozenset[Mutation], q_lost: frozenset[FactKey], q_phase: AbortPhase) -> AbortPath:
        pg = eng.survive(p.gen, q_kill)
        qg = eng.survive(q_gen, p.kill)
        phase = p.phase if _PHASE_RANK[p.phase] >= _PHASE_RANK[q_phase] else q_phase
        return AbortPath(
            phase=phase,
            kill=p.kill | q_kill,
            gen=eng.gen_merge(pg, qg),
            parent_creations=p.parent_creations | q_pc,
            lost=p.lost | q_lost | eng.killed_keys(p.gen, q_kill) | eng.killed_keys(q_gen, p.kill),
            cut_label=p.cut_label,
        )

    ab_candidates: set[AbortPath] = set()
    for pa in sa.abort_paths:
        ab_candidates.add(pa)
        ab_candidates.add(
            combine_par_abort(pa, sb.norm.kill, sb.norm.gen, sb.norm.parent_creations, sb.norm.lost, "mid_body" if sb.norm.kill else "pre_commit")
        )
        for pb in sb.abort_paths:
            ab_candidates.add(
                combine_par_abort(pa, pb.kill, pb.gen, pb.parent_creations, pb.lost, pb.phase)
            )
    for pb in sb.abort_paths:
        ab_candidates.add(pb)
        ab_candidates.add(
            combine_par_abort(pb, sa.norm.kill, sa.norm.gen, sa.norm.parent_creations, sa.norm.lost, "mid_body" if sa.norm.kill else "pre_commit")
        )
    abort_paths = eng.prune_abort_paths(ab_candidates)

    def risk_by_mate(sites: Sequence[ObligationSite], mate_kill: frozenset[Mutation]) -> list[ObligationSite]:
        out: list[ObligationSite] = []
        for s in sites:
            surv = eng.survive(s.prior_gen, mate_kill)
            lost = s.prior_lost | eng.killed_keys(s.prior_gen, mate_kill)
            out.append(
                ObligationSite(
                    port=s.port,
                    atom=s.atom,
                    conditional=s.conditional,
                    context=s.context,
                    prior_kill=s.prior_kill | mate_kill,
                    prior_gen=surv,
                    prior_lost=lost,
                    forced_status=s.forced_status,
                    forced_by=s.forced_by,
                    forced_context=s.forced_context,
                )
            )
        return out

    sites = (*risk_by_mate(sa.sites, b_all_kill), *risk_by_mate(sb.sites, a_all_kill))
    given = _given_facts(existing)
    assumptions = sa.assumptions | sb.assumptions
    reqs = tuple(eng.eval_site(s, given, assumptions) for s in sites)

    clashes_n = _pair_clashes(sa, sb, eng, existing, phase="norm", assumptions=assumptions)
    clashes_ab = _pair_clashes(sa, sb, eng, existing, phase="mid_body", assumptions=assumptions)
    norm_keys = {(c.kind, str(c.first), str(c.second), c.via) for c in clashes_n}
    extra_ab = [
        c for c in clashes_ab if (c.kind, str(c.first), str(c.second), c.via) not in norm_keys
    ]
    return Summary(
        norm=norm,
        abort_paths=abort_paths,
        sites=sites,
        req=reqs,
        clashes=(*sa.clashes, *sb.clashes, *clashes_n, *extra_ab),
        entry_reqs=(*sa.entry_reqs, *sb.entry_reqs),
        entry_present=(*sa.entry_present, *sb.entry_present),
        entry_checks_creation=(*sa.entry_checks_creation, *sb.entry_checks_creation),
        ports=(*sa.ports, *sb.ports),
        step_names=sa.step_names | sb.step_names,
        branches=(*sa.branches, *sb.branches),
        barriers=sa.barriers | sb.barriers,
        assumptions=assumptions,
        existing=existing,
        collapsed=sa.collapsed or sb.collapsed,
    )


def _cross_key_clashes(
    sa: Summary,
    sb: Summary,
    key: tuple[str, ...],
    shared: tuple[str, ...],
    eng: _Engine,
    existing: tuple[PathExpr, ...],
    *,
    phase: AbortPhase | Literal["norm"] = "norm",
    assumptions: frozenset[str] = BASE_ASSUMPTIONS | {BUILTIN_VALUES},
) -> list[Clash]:
    constraints = (
        *((Same(*sorted(shared)),) if shared else ()),
        Differ(*sorted(key)),
    )
    cache: dict[tuple[str, str], Relation] = {}

    def rel_fn(a: PathExpr, b: PathExpr) -> Relation:
        ck = (a.pattern, b.pattern)
        if ck not in cache:
            cache[ck] = relate_runs(a, b, *constraints, thorough=eng.thorough)
        return cache[ck]

    return _pair_clashes(
        sa,
        sb,
        eng,
        existing,
        phase=phase,
        rel_fn=rel_fn,
        cross_shared=frozenset(shared),
        assumptions=assumptions,
    )


def _summarize_each(
    term: Each, eng: _Engine, existing: tuple[PathExpr, ...]
) -> Summary:
    sb = _summarize(term.body, eng, existing)
    assumptions = sb.assumptions | {BUILTIN_VALUES}
    clashes: list[Clash] = list(sb.clashes)

    # ALWAYS check sequential cross-iteration precondition safety (both serial & parallel!).
    ci_clashes, ci_overrides = _cross_iter_hazards(
        sb, term.key, term.shared, eng, existing, assumptions
    )
    clashes.extend(ci_clashes)

    # When parallel=True, ALSO check symmetric concurrent cross-key clashes.
    if term.parallel:
        cross_n = _cross_key_clashes(
            sb, sb, term.key, term.shared, eng, existing, phase="norm", assumptions=assumptions
        )
        cross_ab = _cross_key_clashes(
            sb, sb, term.key, term.shared, eng, existing, phase="mid_body", assumptions=assumptions
        )
        norm_keys = {(c.kind, str(c.first), str(c.second), c.via) for c in cross_n}
        extra_ab = [
            c for c in cross_ab if (c.kind, str(c.first), str(c.second), c.via) not in norm_keys
        ]
        clashes.extend(cross_n)
        clashes.extend(extra_ab)

    # Apply cross-iteration overrides to exposed sites so downstream/callers see them.
    sites: list[ObligationSite] = []
    for s in sb.sites:
        ov = ci_overrides.get((str(s.port), s.atom))
        if ov is not None and s.forced_status is None:
            st, by, _ = ov
            sites.append(
                ObligationSite(
                    port=s.port,
                    atom=s.atom,
                    conditional=s.conditional,
                    context="cross_iteration",
                    prior_kill=s.prior_kill,
                    prior_gen=s.prior_gen,
                    prior_lost=s.prior_lost,
                    forced_status=st,
                    forced_by=by,
                    forced_context="cross_iteration",
                )
            )
        else:
            sites.append(s)

    # Each may run 0..N times: norm.gen is empty (existing facts are supplied externally).
    norm = NormalTransformer(
        gen=(),
        kill=sb.norm.kill,
        parent_creations=sb.norm.parent_creations,
        lost=sb.norm.lost,
    )
    # Abort may occur on iteration 1 OR after 1+ completed iterations.
    prefix_norm = NormalTransformer(
        gen=(),
        kill=sb.norm.kill,
        parent_creations=sb.norm.parent_creations,
        lost=sb.norm.lost,
    )
    ab_paths = eng.prune_abort_paths(
        sb.abort_paths
        | {eng.compose_norm_abort(prefix_norm, p) for p in sb.abort_paths}
    )

    given = _given_facts(existing)
    sites_t = tuple(sites)
    reqs = tuple(eng.eval_site(s, given, assumptions) for s in sites_t)
    return Summary(
        norm=norm,
        abort_paths=ab_paths,
        sites=sites_t,
        req=reqs,
        clashes=tuple(clashes),
        entry_reqs=sb.entry_reqs,
        entry_present=sb.entry_present,
        entry_checks_creation=sb.entry_checks_creation,
        ports=sb.ports,
        step_names=sb.step_names,
        branches=sb.branches,
        barriers=sb.barriers,
        assumptions=assumptions,
        existing=existing,
        collapsed=sb.collapsed,
    )


def _abort_fixed_point(
    paths: frozenset[AbortPath], eng: _Engine
) -> tuple[frozenset[AbortPath], int]:
    """Iterate ``Ab+`` (repeated aborts before retry) to a fixed point."""
    cur = paths
    iters = 1
    while True:
        # One more abort after any previous abort path.
        nxt_set: set[AbortPath] = set(cur)
        for p1 in cur:
            n1 = NormalTransformer(
                gen=p1.gen,
                kill=p1.kill,
                parent_creations=p1.parent_creations,
                lost=p1.lost,
            )
            for p2 in paths:
                c = eng.compose_norm_abort(n1, p2)
                if _PHASE_RANK[p1.phase] > _PHASE_RANK[c.phase]:
                    c = AbortPath(
                        phase=p1.phase,
                        kill=c.kill,
                        gen=c.gen,
                        parent_creations=c.parent_creations,
                        lost=c.lost,
                        cut_label=c.cut_label,
                    )
                nxt_set.add(c)
        nxt = eng.prune_abort_paths(nxt_set)
        if nxt == cur:
            return nxt, iters
        cur = nxt
        iters += 1
        if iters > 8:
            return cur, iters


def _rerun_report_from_summary(sb: Summary, eng: _Engine) -> RerunReport:
    fixed_paths, iters = _abort_fixed_point(sb.abort_paths, eng)
    findings: list[RerunFinding] = []
    seen: set[tuple[str, str, str, str, str]] = set()
    has_post_commit = False

    assumptions = set(sb.assumptions)
    if any(er.atom in ("create", "write") for er in sb.entry_reqs):
        assumptions.add(PERMISSIONS_PRESERVED)
    assump_fs = frozenset(assumptions)

    def add(
        port: PortRef,
        atom: str,
        status: RerunStatus,
        by: Mutation | PortRef,
        phase: AbortPhase,
        cut_label: str,
        reason: str,
        ak: AnswerKind,
    ) -> None:
        nonlocal has_post_commit
        k = (str(port), atom, status, str(by), phase)
        if k not in seen:
            seen.add(k)
            if phase == "post_commit":
                has_post_commit = True
            findings.append(
                RerunFinding(
                    port=port,
                    atom=atom,
                    status=status,
                    by=by,
                    phase=phase,
                    cut_label=cut_label,
                    reason=reason,
                    answer_kind=ak,
                    assumptions=assump_fs,
                )
            )

    for p in sorted(fixed_paths, key=lambda x: (-_PHASE_RANK[x.phase], x.cut_label)):
        sorted_kill = sorted(p.kill, key=lambda m: m.sort_key())
        for er in sb.entry_reqs:
            # 1. Definite fact refutation at this abort cut.
            if er.atom in _KEPT:
                excluded = [b if er.atom == a else a for a, b in _EXCLUSIVE if er.atom in (a, b)]
                if er.atom in ("file", "dir") and any(
                    eng.fact_holds(f, er.port.expr, "exists", certain=True)
                    for f in p.gen
                ):
                    excluded.append("dir" if er.atom == "file" else "file")
                refuted = False
                for other in excluded:
                    for f in p.gen:
                        if eng.fact_holds(f, er.port.expr, other, certain=True):
                            add(
                                er.port,
                                er.atom,
                                "unsafe",
                                f.origin,
                                p.phase,
                                p.cut_label,
                                f"abort establishes {other}({f.expr.pattern})",
                                "conditional",
                            )
                            refuted = True
                            break
                    if refuted:
                        break
                if refuted:
                    continue

            # 2. Mutation violation at this abort cut.
            for m in sorted_kill:
                may_v, always_v, reason = eng.mut_violates_atom(m, er.port.expr, er.atom)
                if not may_v:
                    continue
                st: RerunStatus = "unsafe" if (always_v and not er.conditional) else "at_risk"
                ak: AnswerKind = "conditional" if always_v else "unknown"
                add(er.port, er.atom, st, m, p.phase, p.cut_label, reason, ak)
                if st == "unsafe":
                    break

    status: RerunStatus = "safe"
    if any(f.status == "unsafe" for f in findings):
        status = "unsafe"
    elif any(f.status == "at_risk" for f in findings):
        status = "at_risk"

    answer_kind: AnswerKind = "conditional"
    if status == "at_risk":
        answer_kind = "unknown"
    return RerunReport(
        status=status,
        findings=tuple(findings),
        answer_kind=answer_kind,
        assumptions=assump_fs,
        fixed_point_iterations=iters,
        abort_path_count=len(fixed_paths),
        has_post_commit_hazard=has_post_commit,
    )


def _summarize_retry(
    term: Retry, eng: _Engine, existing: tuple[PathExpr, ...]
) -> Summary:
    sb = _summarize(term.body, eng, existing)
    report = _rerun_report_from_summary(sb, eng)
    by_pa: dict[tuple[str, str], RerunFinding] = {}
    for f in report.findings:
        pk = (str(f.port), f.atom)
        prev = by_pa.get(pk)
        if prev is None or (f.status == "unsafe" and prev.status != "unsafe"):
            by_pa[pk] = f

    sites: list[ObligationSite] = []
    for s in sb.sites:
        rf = by_pa.get((str(s.port), s.atom))
        if rf is not None and s.forced_status is None:
            st: ObligationStatus = "refuted" if rf.status == "unsafe" else "at risk"
            sites.append(
                ObligationSite(
                    port=s.port,
                    atom=s.atom,
                    conditional=s.conditional,
                    context="rerun",
                    prior_kill=s.prior_kill,
                    prior_gen=s.prior_gen,
                    prior_lost=s.prior_lost,
                    forced_status=st,
                    forced_by=rf.by,
                    forced_context="rerun",
                )
            )
        else:
            sites.append(s)

    given = _given_facts(existing)
    sites_t = tuple(sites)
    reqs = tuple(eng.eval_site(s, given, report.assumptions) for s in sites_t)
    return Summary(
        norm=sb.norm,
        abort_paths=sb.abort_paths,
        sites=sites_t,
        req=reqs,
        clashes=sb.clashes,
        entry_reqs=sb.entry_reqs,
        entry_present=sb.entry_present,
        entry_checks_creation=sb.entry_checks_creation,
        ports=sb.ports,
        step_names=sb.step_names,
        branches=sb.branches,
        barriers=sb.barriers,
        assumptions=report.assumptions,
        existing=existing,
        collapsed=sb.collapsed,
    )


# -- public analyses -----------------------------------------------------------


def rerun_analysis(
    term: Term,
    *,
    existing: Iterable[PathExpr | str] = (),
    shared: bool = True,
    builtin_values: bool = True,
    thorough: bool = False,
) -> RerunReport:
    """Analyze whether retrying ``term`` after any abort (incl. post-commit) is safe."""
    base_ex = tuple(e if isinstance(e, PathExpr) else P(e) for e in existing)
    all_ex = _collect_existing(term, base_ex)
    eng = _Engine(
        shared=shared,
        builtin_values=builtin_values,
        thorough=thorough,
        existing=all_ex,
    )
    eng.reserve(_collect_exprs(term, all_ex))
    sb = _summarize(term, eng, all_ex)
    return _rerun_report_from_summary(sb, eng)


def collapse_abort(summary: Summary, *, existing: Iterable[PathExpr | str] = ()) -> Summary:
    """Sound over-approximation collapsing all abort cuts into one worst-case path.

    Marks the summary with ``COLLAPSED_ABORT_OVERAPPROX`` so precision loss is
    never silent.
    """
    if not summary.abort_paths:
        return summary
    all_ex = tuple(e if isinstance(e, PathExpr) else P(e) for e in existing) or summary.existing
    eng = _Engine(existing=all_ex)
    paths = list(summary.abort_paths)
    kill = frozenset().union(*(p.kill for p in paths))
    pc = frozenset().union(*(p.parent_creations for p in paths))
    lost = frozenset().union(*(p.lost for p in paths))
    phase = max((p.phase for p in paths), key=lambda ph: _PHASE_RANK[ph])
    gen = paths[0].gen
    for p in paths[1:]:
        gen = eng.intersect_facts(gen, p.gen)
    collapsed_path = AbortPath(
        phase=phase,
        kill=kill,
        gen=gen,
        parent_creations=pc,
        lost=lost,
        cut_label="collapsed",
    )
    return Summary(
        norm=summary.norm,
        abort_paths=frozenset({collapsed_path}),
        sites=summary.sites,
        req=summary.req,
        clashes=summary.clashes,
        entry_reqs=summary.entry_reqs,
        entry_present=summary.entry_present,
        entry_checks_creation=summary.entry_checks_creation,
        ports=summary.ports,
        step_names=summary.step_names,
        branches=summary.branches,
        barriers=summary.barriers,
        assumptions=summary.assumptions | {COLLAPSED_ABORT_OVERAPPROX},
        existing=summary.existing,
        collapsed=True,
    )


def fuse(
    term: Seq,
    *,
    existing: Iterable[PathExpr | str] = (),
    builtin_values: bool = True,
    thorough: bool = False,
) -> FusionReport:
    """Check whether ``Seq(Each(k, A, shared), Each(k, B, shared))`` can fuse.

    Refuses fusion across explicit ``Barrier`` stages, mismatched keys/shared,
    forward ``A(k1) <-> B(k2)``, reverse ``B(k1) <-> A(k2)``, abort/post-commit
    crossings, self-crossings when ``parallel=True``, and missing-parent races.
    """
    assumptions = BASE_ASSUMPTIONS | ({BUILTIN_VALUES} if builtin_values else set())
    if not isinstance(term, Seq):
        return FusionReport(False, ("term is not a Seq",), "conditional", assumptions)
    if isinstance(term.a, Barrier) or isinstance(term.b, Barrier):
        bname = term.a.name if isinstance(term.a, Barrier) else term.b.name  # type: ignore[union-attr]
        return FusionReport(
            False,
            (f"explicit dynamic stage barrier {bname!r} blocks fusion",),
            "conditional",
            assumptions,
        )
    if not (isinstance(term.a, Each) and isinstance(term.b, Each)):
        return FusionReport(
            False,
            ("both sides of Seq must be Each without a barrier",),
            "conditional",
            assumptions,
        )
    ea, eb = term.a, term.b
    if ea.key != eb.key or ea.shared != eb.shared:
        return FusionReport(
            False,
            (
                f"key/shared mismatch: ({ea.key}, {ea.shared}) vs ({eb.key}, {eb.shared})",
            ),
            "conditional",
            assumptions,
        )
    base_ex = tuple(e if isinstance(e, PathExpr) else P(e) for e in existing)
    all_ex = _collect_existing(term, base_ex)
    eng = _Engine(
        shared=True,
        builtin_values=builtin_values,
        thorough=thorough,
        existing=all_ex,
    )
    eng.reserve(_collect_exprs(term, all_ex))
    sa = _summarize(ea.body, eng, all_ex)
    sb = _summarize(eb.body, eng, all_ex)
    if sa.barriers or sb.barriers:
        return FusionReport(
            False,
            (f"inner barrier {sorted(sa.barriers | sb.barriers)} blocks fusion",),
            "conditional",
            assumptions,
        )

    par = ea.parallel or eb.parallel
    clashes: list[Clash] = []
    # Forward A(k1) <-> B(k2) and reverse B(k1) <-> A(k2) across norm and abort.
    clashes.extend(
        _cross_key_clashes(sa, sb, ea.key, ea.shared, eng, all_ex, phase="norm", assumptions=assumptions)
    )
    clashes.extend(
        _cross_key_clashes(sa, sb, ea.key, ea.shared, eng, all_ex, phase="mid_body", assumptions=assumptions)
    )
    # Reverse check (explicit for clarity even though _pair_clashes is symmetric).
    rev = _cross_key_clashes(sb, sa, ea.key, ea.shared, eng, all_ex, phase="norm", assumptions=assumptions)
    existing_keys = {(c.kind, str(c.first), str(c.second), c.via, c.phase) for c in clashes}
    for c in rev:
        ck = (c.kind, str(c.first), str(c.second), c.via, c.phase)
        if ck not in existing_keys:
            clashes.append(c)
            existing_keys.add(ck)

    if par:
        for label, s in (("A", sa), ("B", sb)):
            self_c = _cross_key_clashes(s, s, ea.key, ea.shared, eng, all_ex, phase="norm", assumptions=assumptions)
            self_ab = _cross_key_clashes(s, s, ea.key, ea.shared, eng, all_ex, phase="mid_body", assumptions=assumptions)
            for c in (*self_c, *self_ab):
                ck = (c.kind, str(c.first), str(c.second), c.via, c.phase)
                if ck not in existing_keys:
                    clashes.append(c)
                    existing_keys.add(ck)

    # Also check sequential cross-iteration precondition safety of fused body Seq(A, B).
    fused_body = Seq(ea.body, eb.body)
    sf = _summarize(fused_body, eng, all_ex)
    ci_clashes, _ = _cross_iter_hazards(sf, ea.key, ea.shared, eng, all_ex, assumptions)
    clashes.extend(ci_clashes)

    if clashes:
        reasons = tuple(str(c) for c in clashes)
        ak: AnswerKind = (
            "unknown" if any(c.certainty == "unknown" for c in clashes) else "conditional"
        )
        return FusionReport(False, reasons, ak, assumptions, clashes=tuple(clashes), fused=None)
    return FusionReport(
        True,
        (),
        "conditional",
        assumptions,
        clashes=(),
        fused=Each(ea.key, fused_body, ea.shared, parallel=par),
    )


__all__ = [
    "AbortPath",
    "AbortPhase",
    "Alt",
    "AnswerKind",
    "Atomic",
    "BASE_ASSUMPTIONS",
    "BUILTIN_VALUES",
    "Barrier",
    "Bound",
    "Branch",
    "BranchFootprint",
    "CLOSED_WORLD",
    "COLLAPSED_ABORT_OVERAPPROX",
    "Clash",
    "ClashKind",
    "DECLARED_EFFECTS",
    "Each",
    "EntryReq",
    "Fact",
    "FusionReport",
    "LEXICAL_IDENTITY",
    "Mutation",
    "MutationKind",
    "NO_POST_COMMIT_CRASH",
    "NormalTransformer",
    "ObligationRecord",
    "ObligationSite",
    "ObligationStatus",
    "PERMISSIONS_PRESERVED",
    "Par",
    "PortRef",
    "PostCommit",
    "Replace",
    "RerunFinding",
    "RerunReport",
    "RerunStatus",
    "Retry",
    "Seq",
    "Summary",
    "Temp",
    "Term",
    "UnsafeReplaceError",
    "WideningError",
    "check_non_widening",
    "check_replace_soundness",
    "collapse_abort",
    "fuse",
    "rerun_analysis",
    "summarize",
]

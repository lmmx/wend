"""Dual-outcome (normal + abort) may/must filesystem effect algebra.

Experimental prototype (not public API). Extends ``wend.effects.EffectGraph``
and ``wend._experimental.runs.Runs`` with compositional terms, crash/abort
outcomes, temporary and replace-family effects, rerun/idempotency analysis,
cross-key loop fusion, and non-widening substitution checking.

Term grammar::

    Term ::= Atomic(step, temps=(), replaces=(), key=(), shared=(),
                    open=(), optional=(), atomic_commit=False, ...)
           | Seq(a, b)
           | Par(a, b)
           | Alt(a, b)
           | Each(key, body, shared=(), parallel=True)
           | Retry(body)
           | Bound(body, env)

Summary domain::

    Summary = (req, norm, abort, clashes, dir_conds, assumptions, ...)

where:

- ``req`` holds entry preconditions / obligations with status
  (``"discharged"``, ``"refuted"``, ``"at risk"``, ``"external"``) and
  provenance (``by``).
- ``norm`` is ``(must_facts, may_mutations, parent_creations, lost)`` for every
  normal completing execution.
- ``abort`` is ``(must_facts, may_mutations, parent_creations, lost)`` for
  failure at any intermediate point after entry checks pass. For
  ``atomic_commit=False``, any subset of outputs + missing parent dirs +
  temporary files may have been created/modified/deleted before crash; for
  ``atomic_commit=True``, normal outputs are not modified on abort (pre-commit
  abort model), while missing parent dirs and temps may still be left behind.
- ``clashes`` records dependencies, hazards, conflicts, and parent-creation
  conflicts inside ``Par`` and concurrent ``Each`` terms.
- ``dir_conds`` records directories whose existence affects creation checks.
- ``assumptions`` records every assumption the summary rests on.

Explicit effect primitives addressing ``docs/journal/2026-12-24-run-constraints.md`` §5:

- ``Alt(a, b)``: branching / optional / multi-ending steps.
  ``must_facts(Alt(a, b)) = must_facts(a) ∩ must_facts(b)`` (never union!)
  and ``may_mutations(Alt(a, b)) = may_mutations(a) ∪ may_mutations(b)``,
  for both ``norm`` and ``abort``.
- ``Temp(name, expr)``: temporary path created/written and cleaned on normal
  exit. In ``norm``, records ``may_mutate(expr)`` and ``must_fact: absent(expr)``.
  In ``abort``, records ``may_mutate(expr)`` WITHOUT ``absent(expr)``.
- ``Replace(name, expr, key, shared=())``: key-scoped replacement output.
  Requires key-readback soundness via
  ``relate_runs(expr, expr, Same(*shared), Differ(*key)).same == "never"``;
  records ``delete`` in ``may_mutations`` so downstream readers and concurrent
  touches see that prior files may be deleted.

Soundness contract: unknowns are never turned into ``"never"``,
``"discharged"``, ``"safe"``, or ``fusible=True``. All guarantees rest on
declared effects, closed world, lexical identity, and (where recorded)
``builtin_values`` / ``atomic_commit`` / ``permissions_preserved``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from wend._expr import (
    REL,
    Deferred,
    HeadParam,
    P,
    PathExpr,
    Root,
    Seg,
    Splice,
    Text,
    _Rel,
)
from wend._overlap import _alternatives
from wend._params import Kind, Param
from wend._relate import (
    Analysis,
    Certainty,
    How,
    Memo,
    Relation,
    _apart_segments,
    _common,
    _conflicting_defaults,
    _key,
    _value_key,
    _view,
    either,
)
from wend._runs import Differ, Same, _fresh, _renamed, relate_runs
from wend._spec import _members
from wend.conditions import Step
from wend.effects import (
    _EXCLUSIVE,
    _IMPLIES,
    _KEPT,
    _PRESENT,
    CHECKS_CREATION,
    DELETE_VERBS,
    INPUT_VERBS,
    SUPPLY_VERBS,
    ObligationStatus,
)
from wend.effects import (
    ASSUMPTIONS as _BASE_ASSUMPTIONS,
)
from wend.errors import InvalidBindingError, WendError


# -- errors --------------------------------------------------------------------


class UnsafeReplaceError(WendError, ValueError):
    """Raised when ``Replace`` cannot prove its key reads back from its path."""


class WideningError(WendError, ValueError):
    """Raised when ``Bound`` substitutes a wider type, choice set, or kind."""


# -- effect descriptors & summary types ----------------------------------------

MutationKind = Literal["port", "temp", "replace", "parent", "unassigned"]
RerunStatus = Literal["safe", "at_risk", "unsafe"]
ClashKind = Literal["conflict", "dependency", "hazard", "parent_conflict"]
Phase = Literal["norm", "abort"]

BASE_ASSUMPTIONS: frozenset[str] = _BASE_ASSUMPTIONS
ATOMIC_COMMIT_ASSUMPTION = "atomic_commit"
BUILTIN_VALUES_ASSUMPTION = "builtin_values"
PERMISSIONS_PRESERVED_ASSUMPTION = "permissions_preserved"

_TOUCH: tuple[How, ...] = ("same", "inside", "contains")
_TEMP_VERBS = frozenset({"create", "write", "delete"})


@dataclass(frozen=True)
class Temp:
    """A temporary path created/written during a step and removed on normal exit.

    If ``expr`` declares ``requires`` (for example ``Absent``), those become
    entry preconditions of the enclosing ``Atomic`` step: a stale temp file left
    by an aborted run can then block reruns.
    """

    name: str
    expr: PathExpr

    def __post_init__(self) -> None:
        if not isinstance(self.expr, PathExpr):
            object.__setattr__(self, "expr", P(self.expr))


@dataclass(frozen=True)
class Replace:
    """A key-scoped output that deletes prior files of its own key on commit.

    Construction verifies key-readback soundness via ``relate_runs`` unless
    deferred by ``check_replace_soundness``.
    """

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
    """Check whether ``key`` can be read back from ``expr`` under ``shared``.

    Returns ``(True, rel)`` iff ``relate_runs(expr, expr, Same(*shared),
    Differ(*key)).same == "never"``. Raises ``UnsafeReplaceError`` when ``key``
    is empty.
    """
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


@dataclass(frozen=True)
class PortRef:
    """Reference to one declared path (port, temp, replace, or given existing)."""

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

    def __str__(self) -> str:
        if self.is_given:
            return f"{self.expr.pattern} (existing)"
        return f"{self.step}.{self.name}" if self.step else self.name


@dataclass(frozen=True)
class Fact:
    """A filesystem fact known to hold of ``expr`` on every execution."""

    atom: str
    expr: PathExpr
    origin: PortRef

    def key(self) -> tuple[str, str]:
        return (self.atom, self.expr.pattern)

    def __str__(self) -> str:
        return f"{self.atom}({self.expr.pattern})"


@dataclass(frozen=True)
class Mutation:
    """A declared effect that may change filesystem state."""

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
class Outcome:
    """May/must summary of one outcome class (normal completion or abort)."""

    must_facts: tuple[Fact, ...] = ()
    may_mutations: tuple[Mutation, ...] = ()
    parent_creations: tuple[Mutation, ...] = ()
    lost: tuple[tuple[Fact, Mutation], ...] = ()

    @property
    def must_keys(self) -> frozenset[tuple[str, str]]:
        return frozenset(f.key() for f in self.must_facts)

    @property
    def mutation_keys(self) -> frozenset[tuple[str, str, str, frozenset[str], str]]:
        return frozenset(
            (m.step, m.name, m.expr.pattern, m.verbs, m.kind)
            for m in self.may_mutations
        )


@dataclass(frozen=True)
class ObligationRecord:
    """Status and provenance of one required atom on one port."""

    port: PortRef
    atom: str
    status: ObligationStatus
    by: PortRef | Mutation | None = None
    context: str = ""

    def __str__(self) -> str:
        ctx = f" [{self.context}]" if self.context else ""
        who = f" by {self.by}" if self.by is not None else ""
        return f"{self.port} requires {self.atom}{ctx}: {self.status}{who}"


@dataclass(frozen=True)
class EntryReq:
    """Raw precondition required when entering a term."""

    port: PortRef
    atom: str
    conditional: bool = False


@dataclass(frozen=True)
class Clash:
    """A dependency, hazard, conflict, or parent-creation conflict."""

    kind: ClashKind
    first: PortRef | Mutation
    second: PortRef | Mutation
    certainty: Certainty
    via: str
    reason: str
    phase: Phase = "norm"

    def __str__(self) -> str:
        return (
            f"{self.kind}({self.via}, {self.phase}): {self.first} x {self.second}"
            f" [{self.certainty}] — {self.reason}"
        )


@dataclass(frozen=True)
class DirCondition:
    """A directory whose existence affects creation checks."""

    expr: PathExpr | None
    port: PortRef
    reason: str


@dataclass(frozen=True)
class RerunFinding:
    """One precondition endangered or broken by retrying after an abort."""

    port: PortRef
    atom: str
    status: RerunStatus
    by: Mutation | PortRef
    reason: str

    def __str__(self) -> str:
        return f"{self.port} requires {self.atom}: {self.status} from {self.by} ({self.reason})"


@dataclass(frozen=True)
class RerunReport:
    """Result of ``rerun_analysis(term)``."""

    status: RerunStatus
    findings: tuple[RerunFinding, ...]
    assumptions: frozenset[str]
    fixed_point_iterations: int

    @property
    def is_safe(self) -> bool:
        return self.status == "safe"


@dataclass(frozen=True)
class Summary:
    """Compositional dual-outcome effect summary for a ``Term``."""

    req: tuple[ObligationRecord, ...]
    norm: Outcome
    abort: Outcome
    clashes: tuple[Clash, ...]
    dir_conds: tuple[DirCondition, ...]
    assumptions: frozenset[str]
    entry_reqs: tuple[EntryReq, ...] = ()
    entry_present: tuple[PortRef, ...] = ()
    entry_checks_creation: tuple[PortRef, ...] = ()
    ports: tuple[PortRef, ...] = ()
    step_names: frozenset[str] = frozenset()
    existing: tuple[PathExpr, ...] = ()
    abort_only_mutations: tuple[Mutation, ...] = ()

    def obligations_by_status(self) -> dict[ObligationStatus, list[ObligationRecord]]:
        out: dict[ObligationStatus, list[ObligationRecord]] = {
            "discharged": [],
            "refuted": [],
            "at risk": [],
            "external": [],
        }
        for r in self.req:
            out[r.status].append(r)
        return out


# -- term grammar --------------------------------------------------------------


@dataclass(frozen=True)
class Atomic:
    """A single step with optional temporaries, replacements, and crash model."""

    step: Step
    name: str = ""
    temps: tuple[Temp, ...] = ()
    replaces: tuple[Replace, ...] = ()
    key: tuple[str, ...] = ()
    shared: tuple[str, ...] = ()
    open: tuple[str, ...] = ()
    optional: tuple[str, ...] = ()
    atomic_commit: bool = False
    existing: tuple[PathExpr, ...] = ()
    abort_temps: tuple[Temp, ...] = ()

    def __post_init__(self) -> None:
        if self.existing:
            coerced = tuple(
                e if isinstance(e, PathExpr) else P(e) for e in self.existing
            )
            object.__setattr__(self, "existing", coerced)
        for col in ("key", "shared", "open", "optional"):
            val = getattr(self, col)
            if not isinstance(val, tuple):
                object.__setattr__(self, col, tuple(val))
        # Ensure replace descriptors are sound when not already verified.
        key_set = set(self.key)
        open_set = set(self.open)
        opt_set = set(self.optional)
        if key_set & open_set:
            raise ValueError(f"both key and open: {sorted(key_set & open_set)}")
        for rep in self.replaces:
            if rep.name in self.step.paths:
                for other_name, other_expr in self.step.paths.items():
                    if other_name == rep.name:
                        continue
                    rel = relate_runs(
                        rep.expr, other_expr, Same(*sorted(rep.shared))
                    )
                    if rel.same != "never":
                        raise UnsafeReplaceError(
                            f"cannot replace {rep.name!r}: {rep.expr.pattern} may"
                            f" name the step's {other_name}"
                        )
        # Validate optional names exist on step if non-empty.
        if opt_set and (unknown := opt_set - self.step.paths.keys()):
            raise ValueError(f"optional: step has no path {sorted(unknown)}")
        # Check open/optional paths only create or write (if they declare verbs).
        for k, e in self.step.paths.items():
            if k in opt_set or (e.param_names & open_set):
                d = e.declares
                if d.verbs - {"create", "write"} or "exists" in d.requires:
                    raise ValueError(
                        f"{k} is open or optional, so it may only be created or written"
                    )

    @classmethod
    def from_step(
        cls,
        name: str,
        step: Step,
        *,
        temps: Iterable[Temp] = (),
        replaces: Iterable[Replace] = (),
        key: Iterable[str] = (),
        shared: Iterable[str] = (),
        open: Iterable[str] = (),
        optional: Iterable[str] = (),
        atomic_commit: bool = False,
        existing: Iterable[PathExpr | str] = (),
        abort_temps: Iterable[Temp] = (),
    ) -> Atomic:
        return cls(
            step=step,
            name=name,
            temps=tuple(temps),
            replaces=tuple(replaces),
            key=tuple(key),
            shared=tuple(shared),
            open=tuple(open),
            optional=tuple(optional),
            atomic_commit=atomic_commit,
            existing=tuple(e if isinstance(e, PathExpr) else P(e) for e in existing),
            abort_temps=tuple(abort_temps),
        )

    @classmethod
    def from_runs(
        cls,
        name: str,
        runs: Any,
        *,
        temps: Iterable[Temp] = (),
        atomic_commit: bool = False,
        existing: Iterable[PathExpr | str] = (),
        abort_temps: Iterable[Temp] = (),
    ) -> Atomic:
        """Build an ``Atomic`` term from a ``wend._experimental.runs.Runs``."""
        replaces = tuple(
            Replace(
                k,
                runs.outputs[k],
                key=runs.key,
                shared=runs.shared,
                open=runs.open,
                optional=k in runs.optional,
            )
            for k in sorted(runs.replace)
        )
        return cls(
            step=runs.step,
            name=name,
            temps=tuple(temps),
            replaces=replaces,
            key=tuple(sorted(runs.key)),
            shared=tuple(sorted(runs.shared)),
            open=tuple(sorted(runs.open)),
            optional=tuple(sorted(runs.optional)),
            atomic_commit=atomic_commit,
            existing=tuple(e if isinstance(e, PathExpr) else P(e) for e in existing),
            abort_temps=tuple(abort_temps),
        )


@dataclass(frozen=True)
class Seq:
    """Sequential composition: ``a`` runs to completion, then ``b`` runs."""

    a: Term
    b: Term


@dataclass(frozen=True)
class Par:
    """Concurrent composition: ``a`` and ``b`` may interleave arbitrarily."""

    a: Term
    b: Term


@dataclass(frozen=True)
class Alt:
    """Non-deterministic choice / branching: either ``a`` or ``b`` runs."""

    a: Term
    b: Term


@dataclass(frozen=True)
class Each:
    """Parameterized fan-out over distinct values of ``key``."""

    key: tuple[str, ...]
    body: Term
    shared: tuple[str, ...] = ()
    parallel: bool = True

    def __init__(
        self,
        key: str | Iterable[str],
        body: Term,
        shared: Iterable[str] = (),
        *,
        parallel: bool = True,
    ) -> None:
        k = (key,) if isinstance(key, str) else tuple(sorted(set(key)))
        if not k:
            raise ValueError("Each requires at least one key parameter")
        s = tuple(sorted(set(shared)))
        if set(k) & set(s):
            raise ValueError(f"Each key and shared overlap on {sorted(set(k) & set(s))}")
        object.__setattr__(self, "key", k)
        object.__setattr__(self, "body", body)
        object.__setattr__(self, "shared", s)
        object.__setattr__(self, "parallel", parallel)


@dataclass(frozen=True)
class Retry:
    """Retry loop: ``body`` may abort zero or more times before completing."""

    body: Term


@dataclass(frozen=True)
class Bound:
    """Substitution of parameters in ``body`` under a non-widening check."""

    body: Term
    env: tuple[tuple[str, Any], ...]

    def __init__(self, body: Term, env: Mapping[str, Any]) -> None:
        check_non_widening(body, env)
        object.__setattr__(self, "body", body)
        object.__setattr__(self, "env", tuple(sorted(env.items(), key=lambda kv: kv[0])))

    @property
    def env_dict(self) -> dict[str, Any]:
        return dict(self.env)


Term = Atomic | Seq | Par | Alt | Each | Retry | Bound


# -- non-widening substitution lemma ------------------------------------------


_KIND_ORDER: dict[Kind, frozenset[Kind]] = {
    Kind.PATH: frozenset({Kind.PATH, Kind.ABSOLUTE, Kind.SUBPATH, Kind.SEGMENT}),
    Kind.ABSOLUTE: frozenset({Kind.ABSOLUTE}),
    Kind.SUBPATH: frozenset({Kind.SUBPATH, Kind.SEGMENT}),
    Kind.SEGMENT: frozenset({Kind.SEGMENT}),
    Kind.AUTO: frozenset({Kind.AUTO, Kind.SEGMENT}),
}


def _collect_params(term: Term) -> list[tuple[Param, str]]:
    """Collect every ``(param, context_role)`` appearing in ``term``.

    ``context_role`` is ``"head"`` when the parameter is at a ``HeadParam``,
    ``"splice"`` for a ``Splice``, ``"seg"`` for a ``Seg`` field, or
    ``"expr"`` otherwise.
    """
    out: list[tuple[Param, str]] = []

    def visit_expr(e: Any) -> None:
        if not isinstance(e, PathExpr):
            return
        for alt in _alternatives(e):
            if isinstance(alt.head, HeadParam):
                out.append((alt.head.param, "head"))
            for part in alt.parts:
                if isinstance(part, Splice):
                    out.append((part.param, "splice"))
                elif isinstance(part, Seg):
                    for p in PathExpr(REL, (part,)).params.values():
                        out.append((p, "seg"))

    def visit_term(t: Term) -> None:
        if isinstance(t, Atomic):
            for e in t.step.paths.values():
                visit_expr(e)
            for tmp in (*t.temps, *t.abort_temps):
                visit_expr(tmp.expr)
            for rep in t.replaces:
                visit_expr(rep.expr)
            for e in t.existing:
                visit_expr(e)
        elif isinstance(t, (Seq, Par, Alt)):
            visit_term(t.a)
            visit_term(t.b)
        elif isinstance(t, (Each, Retry)):
            visit_term(t.body)
        elif isinstance(t, Bound):
            bound_term = _apply_bound(t.body, t.env_dict)
            visit_term(bound_term)

    visit_term(term)
    return out


def _effective_kind(param: Param, role: str) -> Kind:
    if param.kind is not Kind.AUTO:
        return param.kind
    if role == "head":
        return Kind.PATH
    if role == "splice":
        return Kind.SUBPATH
    return Kind.SEGMENT


def _type_narrower_or_equal(new_type: Any, old_type: Any) -> bool:
    """Return True iff every value accepted by ``new_type`` is accepted by ``old_type``.

    Treats ``bool`` as strictly distinct from ``int`` so ``bool`` cannot
    silently masquerade as ``int`` (since ``str(True) != str(1)``).
    """
    if old_type is None:
        return True
    if new_type is None:
        return False
    old_members = tuple(dict.fromkeys(_members(old_type)))
    new_members = tuple(dict.fromkeys(_members(new_type)))
    for nt in new_members:
        if nt is bool:
            if not any(ot is bool for ot in old_members):
                return False
            continue
        if not any(
            isinstance(nt, type) and isinstance(ot, type) and issubclass(nt, ot)
            for ot in old_members
        ):
            return False
    return True


def _choice_key(c: Any) -> tuple[type, Any, str]:
    return (type(c), c, repr(c))


def _check_concrete_kind(name: str, eff: Kind, value: Any) -> None:
    if isinstance(value, os_pathlike_types()):
        s = str(value)
    elif isinstance(value, str):
        s = value
    else:
        return
    if eff is Kind.SEGMENT:
        if not s or "/" in s or "\\" in s or s in (".", ".."):
            raise WideningError(
                f"{name}={value!r} widens SEGMENT parameter (must be one safe segment)"
            )
    elif eff is Kind.SUBPATH:
        p = Path(s)
        if p.is_absolute() or ".." in p.parts:
            raise WideningError(
                f"{name}={value!r} widens SUBPATH parameter (must be relative"
                " without '..')"
            )
    elif eff is Kind.ABSOLUTE:
        if not Path(s).is_absolute():
            raise WideningError(
                f"{name}={value!r} widens ABSOLUTE parameter (must be absolute)"
            )


def os_pathlike_types() -> tuple[type, ...]:
    import os

    return (Path, os.PathLike)


def _check_expr_for_param(name: str, old: Param, eff: Kind, value: PathExpr) -> None:
    """Reject a ``PathExpr`` substitution that can widen ``old``."""
    for alt in _alternatives(value):
        if eff in (Kind.SUBPATH, Kind.SEGMENT) and isinstance(alt.head, Root):
            raise WideningError(
                f"{name}={value.pattern!r} widens {eff.name} parameter with rooted path"
            )
        if eff is Kind.SEGMENT:
            if len(alt.parts) != 1 or not isinstance(alt.parts[0], Seg):
                raise WideningError(
                    f"{name}={value.pattern!r} widens SEGMENT parameter (not one segment)"
                )
        for part in alt.parts:
            if isinstance(part, Seg):
                if part.literal == "..":
                    raise WideningError(
                        f"{name}={value.pattern!r} widens {eff.name} parameter with '..'"
                    )
                for p in PathExpr(REL, (part,)).params.values():
                    if old.type is not None and not _type_narrower_or_equal(
                        p.type, old.type
                    ):
                        raise WideningError(
                            f"{name}={value.pattern!r} widens type {old.type!r}"
                            f" with {p.type!r}"
                        )
            elif isinstance(part, Splice):
                if eff is Kind.SEGMENT:
                    raise WideningError(
                        f"{name}={value.pattern!r} widens SEGMENT parameter with SubPath"
                    )
                if part.param.kind not in (Kind.SUBPATH, Kind.SEGMENT):
                    raise WideningError(
                        f"{name}={value.pattern!r} widens {eff.name} parameter with"
                        f" {part.param.kind.name}"
                    )
        if isinstance(alt.head, HeadParam):
            hp = alt.head.param
            if eff is Kind.SUBPATH and hp.kind not in (Kind.SUBPATH, Kind.SEGMENT):
                raise WideningError(
                    f"{name}={value.pattern!r} widens SUBPATH parameter with"
                    f" {hp.kind.name} head {hp.name!r}"
                )
            if eff is Kind.SEGMENT and hp.kind is not Kind.SEGMENT:
                raise WideningError(
                    f"{name}={value.pattern!r} widens SEGMENT parameter with"
                    f" {hp.kind.name} head {hp.name!r}"
                )


def _check_param_substitution(name: str, old: Param, role: str, value: Any) -> None:
    eff = _effective_kind(old, role)
    if isinstance(value, Param):
        new_kind = value.kind
        allowed = _KIND_ORDER[eff]
        if new_kind is Kind.AUTO:
            # AUTO in a narrower role stays that role; only reject if old was
            # explicitly constrained more tightly than head/splice allows.
            new_eff = _effective_kind(value, role)
            if new_eff not in allowed:
                raise WideningError(
                    f"{name}={value!r} widens kind {eff.name} to {new_eff.name}"
                )
        elif new_kind not in allowed:
            raise WideningError(
                f"{name}={value!r} widens kind {eff.name} to {new_kind.name}"
            )
        if not _type_narrower_or_equal(value.type, old.type):
            raise WideningError(
                f"{name}={value!r} widens type {old.type!r} to {value.type!r}"
            )
        if old.choices is not None:
            if value.choices is None:
                raise WideningError(
                    f"{name}={value!r} widens finite choices {sorted(old.choices, key=repr)}"
                    " to unbounded parameter"
                )
            old_keys = {_choice_key(c) for c in old.choices}
            new_keys = {_choice_key(c) for c in value.choices}
            if not new_keys <= old_keys:
                extra = sorted(value.choices - old.choices, key=repr)
                if not extra:
                    # Type/repr mismatch such as True vs 1.
                    extra = [
                        c for c in value.choices if _choice_key(c) not in old_keys
                    ]
                raise WideningError(
                    f"{name}={value!r} widens choices with {extra!r}"
                )
    elif isinstance(value, PathExpr):
        _check_expr_for_param(name, old, eff, value)
    elif isinstance(value, Text):
        for p in value.params.values():
            _check_param_substitution(name, old, role, p)
    else:
        # Concrete value: check type, choices, and path kind!
        try:
            old.check(value)
        except InvalidBindingError as exc:
            raise WideningError(f"{name}={value!r} violates parameter contract: {exc}") from exc
        if old.type is int and type(value) is bool:
            raise WideningError(
                f"{name}={value!r} widens int parameter with bool"
            )
        _check_concrete_kind(name, eff, value)


def _check_key_preservation(term: Term, env: Mapping[str, Any]) -> None:
    """Prevent collapsing a key parameter into a shared parameter."""
    if isinstance(term, Atomic):
        key_set = set(term.key)
        shared_set = set(term.shared)
        for k in key_set:
            if k in env and isinstance(env[k], Param) and env[k].name in shared_set:
                raise WideningError(
                    f"binding key {k!r} to shared parameter {env[k].name!r}"
                    " collapses distinct runs"
                )
    elif isinstance(term, Each):
        key_set = set(term.key)
        shared_set = set(term.shared)
        for k in key_set:
            if k in env and isinstance(env[k], Param) and env[k].name in shared_set:
                raise WideningError(
                    f"binding Each key {k!r} to shared parameter {env[k].name!r}"
                    " collapses distinct keys"
                )
        _check_key_preservation(term.body, env)
    elif isinstance(term, (Seq, Par, Alt)):
        _check_key_preservation(term.a, env)
        _check_key_preservation(term.b, env)
    elif isinstance(term, Retry):
        _check_key_preservation(term.body, env)
    elif isinstance(term, Bound):
        _check_key_preservation(term.body, env)


def check_non_widening(term: Term, env: Mapping[str, Any]) -> None:
    """Verify that substituting ``env`` into ``term`` cannot widen any parameter.

    Raises ``WideningError`` on any kind, type, choice-set, or ``..`` widening.
    """
    _check_key_preservation(term, env)
    for param, role in _collect_params(term):
        if param.name in env:
            _check_param_substitution(param.name, param, role, env[param.name])


def _apply_bound(term: Term, env: Mapping[str, Any]) -> Term:
    """Apply a verified non-widening substitution ``env`` to ``term``."""
    if not env:
        return term

    def bind_expr(e: PathExpr) -> PathExpr:
        return e.bind(env)

    if isinstance(term, Atomic):
        new_step = term.step.bind(env)
        new_temps = tuple(Temp(t.name, bind_expr(t.expr)) for t in term.temps)
        new_abort_temps = tuple(
            Temp(t.name, bind_expr(t.expr)) for t in term.abort_temps
        )
        new_key = tuple(
            env[k].name
            if k in env and isinstance(env[k], Param)
            else k
            for k in term.key
            if not (k in env and not isinstance(env[k], (Param, PathExpr, Text)))
        )
        new_shared = tuple(
            env[s].name
            if s in env and isinstance(env[s], Param)
            else s
            for s in term.shared
            if not (s in env and not isinstance(env[s], (Param, PathExpr, Text)))
        )
        new_open = tuple(
            env[o].name
            if o in env and isinstance(env[o], Param)
            else o
            for o in term.open
            if not (o in env and not isinstance(env[o], (Param, PathExpr, Text)))
        )
        new_replaces = tuple(
            Replace(
                r.name,
                bind_expr(r.expr),
                key=new_key if new_key else r.key,
                shared=new_shared if new_shared else r.shared,
                open=new_open,
                optional=r.optional,
                verify=bool(new_key),
            )
            for r in term.replaces
        )
        new_existing = tuple(bind_expr(e) for e in term.existing)
        return Atomic(
            step=new_step,
            name=term.name,
            temps=new_temps,
            replaces=new_replaces,
            key=new_key,
            shared=new_shared,
            open=new_open,
            optional=term.optional,
            atomic_commit=term.atomic_commit,
            existing=new_existing,
            abort_temps=new_abort_temps,
        )
    if isinstance(term, Seq):
        return Seq(_apply_bound(term.a, env), _apply_bound(term.b, env))
    if isinstance(term, Par):
        return Par(_apply_bound(term.a, env), _apply_bound(term.b, env))
    if isinstance(term, Alt):
        return Alt(_apply_bound(term.a, env), _apply_bound(term.b, env))
    if isinstance(term, Each):
        new_key = tuple(
            env[k].name if k in env and isinstance(env[k], Param) else k
            for k in term.key
            if not (k in env and not isinstance(env[k], (Param, PathExpr, Text)))
        )
        new_shared = tuple(
            env[s].name if s in env and isinstance(env[s], Param) else s
            for s in term.shared
            if not (s in env and not isinstance(env[s], (Param, PathExpr, Text)))
        )
        new_body = _apply_bound(term.body, env)
        if not new_key:
            return new_body
        return Each(new_key, new_body, new_shared, parallel=term.parallel)
    if isinstance(term, Retry):
        return Retry(_apply_bound(term.body, env))
    if isinstance(term, Bound):
        return _apply_bound(_apply_bound(term.body, term.env_dict), env)
    raise TypeError(f"unsupported term: {term!r}")


# -- relational helper engine --------------------------------------------------


class _Engine:
    """Memoized relation and fact-algebra helpers for one analysis call."""

    def __init__(
        self,
        *,
        shared: bool = True,
        builtin_values: bool = True,
        thorough: bool = False,
        existing: Iterable[PathExpr | str] = (),
    ) -> None:
        self.shared = shared
        self.builtin_values = builtin_values
        self.thorough = thorough
        self.existing: tuple[PathExpr, ...] = tuple(
            e if isinstance(e, PathExpr) else P(e) for e in existing
        )
        self._memo = Memo(builtin_values)
        self._analyses: dict[tuple[int, int], Analysis] = {}
        self._index: dict[int, tuple[Any, tuple[str, ...]] | None] = {}

    def reserve(self, exprs: Iterable[PathExpr]) -> None:
        self._memo.reserve(
            n
            for e in exprs
            for x in _alternatives(e)
            for n in x.param_names
        )

    def _index_key(self, e: Any) -> tuple[Any, tuple[str, ...]] | None:
        eid = id(e)
        if eid in self._index:
            return self._index[eid]
        if not isinstance(e, PathExpr) or isinstance(e.head, Deferred):
            self._index[eid] = None
            return None
        if not self.shared and not isinstance(e.head, (Root, _Rel)):
            self._index[eid] = None
            return None
        head: Any = _key(e.head, self._memo)
        if isinstance(e.head, HeadParam) and e.head.param.has_default:
            head = (head, _value_key(e.head.param.default))
        literal: list[str] = []
        for part in e.parts:
            if not (isinstance(part, Seg) and part.literal is not None):
                break
            literal.append(part.literal)
        res = (head, tuple(literal))
        self._index[eid] = res
        return res

    def apart(self, a: PathExpr, b: PathExpr) -> bool:
        ka, kb = self._index_key(a), self._index_key(b)
        if ka is None or kb is None or ka[0] != kb[0]:
            return False
        k = min(len(ka[1]), len(kb[1]))
        return ka[1][:k] != kb[1][:k]

    def analysis(self, a: PathExpr, b: PathExpr) -> Analysis:
        key = (id(a), id(b))
        if key not in self._analyses:
            self._analyses[key] = Analysis(
                a,
                b,
                shared=self.shared,
                builtin_values=self.builtin_values,
                thorough=self.thorough,
                memo=self._memo,
            )
        return self._analyses[key]

    def rel(self, a: PathExpr, b: PathExpr, how: How) -> Certainty:
        if self.apart(a, b):
            return "never"
        return self.analysis(a, b)(how)

    def touch(self, a: PathExpr, b: PathExpr) -> Certainty:
        if self.apart(a, b):
            return "never"
        an = self.analysis(a, b)
        found: list[Certainty] = []
        for how in _TOUCH:
            c = an(how)
            found.append(c)
            if c == "always":
                break
        return either(*found)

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
        """Whether mutation ``m`` may change any fact about ``expr``."""
        if m.kind == "parent":
            # Creating missing parents strictly above m.expr only touches
            # ancestors strictly containing m.expr (that aren't known existing).
            if self.exists_always(expr):
                return False
            return self.rel(expr, m.expr, "contains") != "never"
        return self.touches(expr, m.expr)

    def mut_violates_atom(
        self, m: Mutation, expr: PathExpr, atom: str
    ) -> tuple[bool, bool, str]:
        """Return ``(may_violate, always_same_target, reason)``.

        ``always_same_target`` is True only when the mutation definitely hits
        the path (or an ancestor/descendant whose change unconditionally breaks
        ``atom``) and is not merely conditional/optional/open.
        """
        if m.kind == "parent":
            if atom == "absent" and not self.exists_always(expr):
                c = self.rel(expr, m.expr, "contains")
                if c != "never":
                    return (
                        True,
                        c == "always" and not m.conditional,
                        f"missing parent creation for {m.expr.pattern} may create {expr.pattern}",
                    )
            return False, False, ""

        if m.is_unknown_effect:
            t = self.touch(expr, m.expr)
            if t != "never":
                return True, False, f"unassigned port {m.name} has unknown effect on {expr.pattern}"
            return False, False, ""

        same_c = self.rel(expr, m.expr, "same")
        inside_c = self.rel(expr, m.expr, "inside")
        contains_c = self.rel(expr, m.expr, "contains")
        touch_c = either(same_c, inside_c, contains_c)
        if touch_c == "never":
            return False, False, ""

        if atom == "absent":
            if m.kind == "temp":
                return (
                    True,
                    same_c == "always" and not m.conditional,
                    f"temp {m.name} may be left behind at {m.expr.pattern}",
                )
            if m.supplies:
                # Creating/writing expr or a path inside expr makes expr exist!
                hit = either(same_c, contains_c)
                if hit != "never":
                    always = (same_c == "always" or contains_c == "always") and not m.conditional
                    return (
                        True,
                        always,
                        f"{m.name} may create {m.expr.pattern}, violating Absent",
                    )
            return False, False, ""

        if atom in ("exists", "read", "list"):
            if m.deletes:
                # Deleting expr or a parent above expr deletes expr!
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
            # Deletion of self or ancestor can break Writability/Creatability.
            # (Wait: deleting a file itself when parent is writable still allows
            # creating, so be careful: ancestor deletion definitely breaks it!)
            if m.deletes and inside_c != "never":
                return (
                    True,
                    inside_c == "always" and not m.conditional,
                    f"{m.name} may delete ancestor {m.expr.pattern} of {expr.pattern}",
                )
            return False, False, ""

        return False, False, ""

    def fact_holds(
        self, f: Fact, expr: PathExpr, atom: str, *, certain: bool = True
    ) -> bool:
        """Whether fact ``f`` entails ``atom(expr)``."""
        if self.apart(expr, f.expr):
            return False

        def ok(how: How) -> bool:
            c = self.rel(expr, f.expr, how)
            return c == "always" if certain else c != "never"

        if atom in (f.atom, *_IMPLIES.get(f.atom, ())) and ok("same"):
            return True
        if atom in ("exists", "dir") and f.atom in ("exists", *_IMPLIES) and ok("contains"):
            return True
        return atom == "absent" and f.atom == "absent" and ok("inside")

    def forget(
        self, facts: Sequence[Fact], mutations: Sequence[Mutation]
    ) -> tuple[tuple[Fact, ...], tuple[tuple[Fact, Mutation], ...]]:
        kept: list[Fact] = []
        gone: list[tuple[Fact, Mutation]] = []
        for f in facts:
            offender = next(
                (m for m in mutations if self.mut_touches_expr(m, f.expr)), None
            )
            if offender is None:
                kept.append(f)
            else:
                gone.append((f, offender))
        return tuple(kept), tuple(gone)

    def dedup_facts(self, facts: Iterable[Fact]) -> tuple[Fact, ...]:
        seen: dict[tuple[str, str], Fact] = {}
        for f in facts:
            k = f.key()
            if k not in seen:
                seen[k] = f
        return tuple(seen[k] for k in sorted(seen))

    def dedup_muts(self, muts: Iterable[Mutation]) -> tuple[Mutation, ...]:
        seen: dict[tuple[str, str, str, frozenset[str], str, bool], Mutation] = {}
        for m in muts:
            k = (m.step, m.name, m.expr.pattern, m.verbs, m.kind, m.conditional)
            if k not in seen:
                seen[k] = m
        return tuple(seen[k] for k in sorted(seen))

    def intersect_facts(
        self, a: Sequence[Fact], b: Sequence[Fact]
    ) -> tuple[Fact, ...]:
        """Sound intersection of two fact sets using implication closure."""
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

        kept: list[Fact] = []
        seen: set[tuple[str, str]] = set()
        for c in candidates:
            ck = c.key()
            if ck in seen:
                continue
            in_a = any(self.fact_holds(fa, c.expr, c.atom, certain=True) for fa in a)
            in_b = any(self.fact_holds(fb, c.expr, c.atom, certain=True) for fb in b)
            if in_a and in_b:
                seen.add(ck)
                kept.append(c)
        return tuple(sorted(kept, key=lambda f: f.key()))

    def judge(
        self,
        port: PortRef,
        atom: str,
        known: Sequence[Fact],
        lost: Sequence[tuple[Fact, Mutation]],
        *,
        context: str = "",
    ) -> ObligationRecord:
        if atom not in _KEPT:
            return ObligationRecord(port, atom, "external", None, context)
        for f in known:
            if self.fact_holds(f, port.expr, atom, certain=True):
                return ObligationRecord(port, atom, "discharged", f.origin, context)
        excluded = [b if atom == a else a for a, b in _EXCLUSIVE if atom in (a, b)]
        if atom in ("file", "dir") and any(
            self.fact_holds(f, port.expr, "exists", certain=True) for f in known
        ):
            excluded.append("dir" if atom == "file" else "file")
        for other in excluded:
            for f in known:
                if self.fact_holds(f, port.expr, other, certain=True):
                    return ObligationRecord(port, atom, "refuted", f.origin, context)
        for other in excluded:
            for f in known:
                if self.fact_holds(f, port.expr, other, certain=False):
                    return ObligationRecord(port, atom, "at risk", f.origin, context)
        for f, m in reversed(lost):
            if self.fact_holds(f, port.expr, atom, certain=True):
                return ObligationRecord(port, atom, "at risk", m, context)
        return ObligationRecord(port, atom, "external", None, context)


# -- summary computation -------------------------------------------------------


def summarize(
    term: Term,
    *,
    existing: Iterable[PathExpr | str] = (),
    shared: bool = True,
    builtin_values: bool = True,
    thorough: bool = False,
) -> Summary:
    """Compute the dual-outcome (normal + abort) effect summary of ``term``."""
    base_existing = tuple(e if isinstance(e, PathExpr) else P(e) for e in existing)
    all_existing = _collect_existing(term, base_existing)
    eng = _Engine(
        shared=shared,
        builtin_values=builtin_values,
        thorough=thorough,
        existing=all_existing,
    )
    eng.reserve(_collect_all_exprs(term, all_existing))
    return _summarize(term, eng, all_existing)


def _collect_existing(term: Term, base: tuple[PathExpr, ...]) -> tuple[PathExpr, ...]:
    seen: dict[str, PathExpr] = {e.pattern: e for e in base}

    def visit(t: Term) -> None:
        if isinstance(t, Atomic):
            for e in t.existing:
                seen.setdefault(e.pattern, e)
        elif isinstance(t, (Seq, Par, Alt)):
            visit(t.a)
            visit(t.b)
        elif isinstance(t, (Each, Retry)):
            visit(t.body)
        elif isinstance(t, Bound):
            visit(_apply_bound(t.body, t.env_dict))

    visit(term)
    return tuple(seen.values())


def _collect_all_exprs(term: Term, existing: tuple[PathExpr, ...]) -> list[PathExpr]:
    out: list[PathExpr] = list(existing)

    def visit(t: Term) -> None:
        if isinstance(t, Atomic):
            out.extend(t.step.paths.values())
            for tmp in (*t.temps, *t.abort_temps):
                out.append(tmp.expr)
            for rep in t.replaces:
                out.append(rep.expr)
        elif isinstance(t, (Seq, Par, Alt)):
            visit(t.a)
            visit(t.b)
        elif isinstance(t, (Each, Retry)):
            visit(t.body)
        elif isinstance(t, Bound):
            visit(_apply_bound(t.body, t.env_dict))

    visit(term)
    return out


def _given_facts(existing: Sequence[PathExpr]) -> tuple[Fact, ...]:
    return tuple(
        Fact("exists", e, PortRef("", "existing", e, is_given=True)) for e in existing
    )


def _summarize(term: Term, eng: _Engine, existing: tuple[PathExpr, ...]) -> Summary:
    if isinstance(term, Atomic):
        return _summarize_atomic(term, eng, existing)
    if isinstance(term, Seq):
        return _summarize_seq(term, eng, existing)
    if isinstance(term, Par):
        return _summarize_par(term, eng, existing)
    if isinstance(term, Alt):
        return _summarize_alt(term, eng, existing)
    if isinstance(term, Each):
        return _summarize_each(term, eng, existing)
    if isinstance(term, Retry):
        return _summarize_retry(term, eng, existing)
    if isinstance(term, Bound):
        return _summarize(_apply_bound(term.body, term.env_dict), eng, existing)
    raise TypeError(f"unsupported term: {term!r}")


def _summarize_atomic(
    term: Atomic, eng: _Engine, existing: tuple[PathExpr, ...]
) -> Summary:
    step_name = term.name or "step"
    open_set = set(term.open)
    opt_set = set(term.optional)
    replace_by_name = {r.name: r for r in term.replaces}

    ports: list[PortRef] = []
    entry_reqs: list[EntryReq] = []
    entry_present: list[PortRef] = []
    entry_checks_creation: list[PortRef] = []
    entry_facts: list[Fact] = []
    norm_muts: list[Mutation] = []
    abort_muts: list[Mutation] = []
    norm_ensures: list[Fact] = []
    norm_pc: list[Mutation] = []
    abort_pc: list[Mutation] = []
    abort_only_muts: list[Mutation] = []
    dir_conds: list[DirCondition] = []

    assumptions = set(BASE_ASSUMPTIONS)
    if eng.builtin_values:
        assumptions.add(BUILTIN_VALUES_ASSUMPTION)
    if term.atomic_commit:
        assumptions.add(ATOMIC_COMMIT_ASSUMPTION)

    # Regular step ports.
    for eff in term.step.effects():
        is_open = bool(eff.expr.param_names & open_set)
        is_opt = eff.name in opt_set or is_open
        rep = replace_by_name.get(eff.name)
        is_unassigned_changer = not eff.verbs and "exists" not in eff.expr.declares.requires
        if rep is not None:
            verbs = eff.verbs | {"delete"}
            kind: MutationKind = "replace"
            is_opt = is_opt or rep.optional or bool(rep.open & eff.expr.param_names)
        elif is_unassigned_changer:
            verbs = frozenset()
            kind = "unassigned"
        else:
            verbs = eff.verbs
            kind = "port"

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

        # Reject deleting a path declared existing.
        if pr.deletes:
            for ex in existing:
                if eng.rel(pr.expr, ex, "same") != "never" or eng.rel(pr.expr, ex, "contains") != "never":
                    raise ValueError(
                        f"{pr} may delete {ex.pattern} or a directory above it,"
                        " so it cannot be given as existing"
                    )

        for atom in sorted(pr.requires):
            entry_reqs.append(EntryReq(pr, atom, conditional=is_opt))
            if not is_open and not is_opt and atom in _KEPT:
                entry_facts.append(Fact(atom, pr.expr, pr))
        if not is_open and not is_opt and (pr.requires & _PRESENT):
            entry_present.append(pr)
        if pr.checks_creation:
            entry_checks_creation.append(pr)
            if not eng.exists_always(pr.expr, existing):
                dir_conds.append(
                    DirCondition(None, pr, "creation check depends on ancestor existence")
                )

        is_mutating = bool(verbs & (SUPPLY_VERBS | DELETE_VERBS)) or kind in (
            "replace",
            "unassigned",
        )
        if is_mutating:
            m = Mutation(step_name, eff.name, eff.expr, verbs, kind=kind, conditional=is_opt)
            norm_muts.append(m)
            if not term.atomic_commit:
                abort_muts.append(m)
            if pr.supplies or kind == "unassigned":
                pm = Mutation(
                    step_name,
                    eff.name,
                    eff.expr,
                    frozenset({"create"}),
                    kind="parent",
                    conditional=is_opt,
                )
                norm_pc.append(pm)
                abort_pc.append(pm)
                norm_muts.append(pm)
                abort_muts.append(pm)

        if not is_opt and not is_open and kind != "replace":
            for atom in sorted(pr.ensures & _KEPT):
                norm_ensures.append(Fact(atom, pr.expr, pr))

    # Replace descriptors not already named by a step port.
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
        for ex in existing:
            if eng.rel(pr.expr, ex, "same") != "never" or eng.rel(pr.expr, ex, "contains") != "never":
                raise ValueError(
                    f"{pr} may delete {ex.pattern} or a directory above it,"
                    " so it cannot be given as existing"
                )
        m = Mutation(step_name, rep.name, rep.expr, verbs, kind="replace", conditional=is_opt)
        norm_muts.append(m)
        if not term.atomic_commit:
            abort_muts.append(m)
        if pr.supplies:
            pm = Mutation(
                step_name,
                rep.name,
                rep.expr,
                frozenset({"create"}),
                kind="parent",
                conditional=is_opt,
            )
            norm_pc.append(pm)
            abort_pc.append(pm)
            norm_muts.append(pm)
            abort_muts.append(pm)

    # Temporary paths: mutated in norm + abort; absent ONLY in norm!
    for tmp in term.temps:
        pr = PortRef(step_name, tmp.name, tmp.expr, _TEMP_VERBS, kind="temp")
        ports.append(pr)
        for atom in sorted(tmp.expr.declares.requires):
            entry_reqs.append(EntryReq(pr, atom, conditional=False))
            if atom in _KEPT:
                entry_facts.append(Fact(atom, tmp.expr, pr))
        tm = Mutation(step_name, tmp.name, tmp.expr, _TEMP_VERBS, kind="temp")
        norm_muts.append(tm)
        abort_muts.append(tm)
        pm = Mutation(
            step_name,
            tmp.name,
            tmp.expr,
            frozenset({"create"}),
            kind="parent",
        )
        norm_pc.append(pm)
        abort_pc.append(pm)
        norm_muts.append(pm)
        abort_muts.append(pm)
        norm_ensures.append(Fact("absent", tmp.expr, pr))

    # Abort-only temporaries (e.g. crash logs or rollback staging files).
    for tmp in term.abort_temps:
        pr = PortRef(step_name, tmp.name, tmp.expr, _TEMP_VERBS, kind="temp", is_optional=True)
        ports.append(pr)
        tm = Mutation(step_name, tmp.name, tmp.expr, _TEMP_VERBS, kind="temp")
        abort_muts.append(tm)
        abort_only_muts.append(tm)
        pm = Mutation(
            step_name,
            tmp.name,
            tmp.expr,
            frozenset({"create"}),
            kind="parent",
        )
        abort_pc.append(pm)
        abort_muts.append(pm)

    given = _given_facts(existing)
    req_records = tuple(
        eng.judge(er.port, er.atom, given, ()) for er in entry_reqs
    )

    norm_muts_t = eng.dedup_muts(norm_muts)
    abort_muts_t = eng.dedup_muts(abort_muts)

    # Normal must facts: surviving entry facts + exit ensures (including temp absent).
    kept_entry_norm, lost_norm = eng.forget(entry_facts, norm_muts_t)
    # Ensures established at exit override any mutation on that same port.
    norm_must = eng.dedup_facts((*kept_entry_norm, *norm_ensures))

    # Abort must facts: entry facts surviving abort mutations (NO exit ensures,
    # NO absent on temps!).
    kept_entry_abort, lost_abort = eng.forget(entry_facts, abort_muts_t)
    abort_must = eng.dedup_facts(kept_entry_abort)

    return Summary(
        req=req_records,
        norm=Outcome(norm_must, norm_muts_t, eng.dedup_muts(norm_pc), lost_norm),
        abort=Outcome(abort_must, abort_muts_t, eng.dedup_muts(abort_pc), lost_abort),
        clashes=(),
        dir_conds=tuple(dir_conds),
        assumptions=frozenset(assumptions),
        entry_reqs=tuple(entry_reqs),
        entry_present=tuple(entry_present),
        entry_checks_creation=tuple(entry_checks_creation),
        ports=tuple(ports),
        step_names=frozenset({step_name}),
        existing=existing,
        abort_only_mutations=eng.dedup_muts(abort_only_muts),
    )


def _summarize_seq(
    term: Seq, eng: _Engine, existing: tuple[PathExpr, ...]
) -> Summary:
    sa = _summarize(term.a, eng, existing)
    sb = _summarize(term.b, eng, existing)
    given = _given_facts(existing)

    # Update B's exposed ("external") obligations using A's normal outcome.
    # Obligations already discharged/refuted/at-risk inside B are preserved.
    a_known = eng.dedup_facts((*given, *sa.norm.must_facts))
    new_b_reqs: list[ObligationRecord] = []
    for r in sb.req:
        if r.status == "external":
            updated = eng.judge(r.port, r.atom, a_known, sa.norm.lost, context=r.context)
            # Also check if A's norm mutations can violate r (e.g. create vs absent,
            # delete vs exists, parent creation vs absent, temp vs absent).
            if updated.status == "external":
                for m in sa.norm.may_mutations:
                    may_v, _, _ = eng.mut_violates_atom(m, r.port.expr, r.atom)
                    if may_v:
                        updated = ObligationRecord(r.port, r.atom, "at risk", m, r.context)
                        break
            new_b_reqs.append(updated)
        elif r.status == "discharged" and r.by is not None:
            # If discharged by an internal fact of B, it stays discharged.
            new_b_reqs.append(r)
        else:
            new_b_reqs.append(r)

    # Normal outcome: A.norm ; B.norm
    a_kept_n, a_lost_n = eng.forget(sa.norm.must_facts, sb.norm.may_mutations)
    norm_must = eng.dedup_facts((*a_kept_n, *sb.norm.must_facts))
    norm_muts = eng.dedup_muts((*sa.norm.may_mutations, *sb.norm.may_mutations))
    norm_pc = eng.dedup_muts((*sa.norm.parent_creations, *sb.norm.parent_creations))
    norm_lost = (*sa.norm.lost, *a_lost_n, *sb.norm.lost)

    # Abort outcome: abort(A ; B) = A.abort ∪ (A.norm ; B.abort)
    ab_muts = eng.dedup_muts(
        (*sa.abort.may_mutations, *sa.norm.may_mutations, *sb.abort.may_mutations)
    )
    ab_pc = eng.dedup_muts(
        (*sa.abort.parent_creations, *sa.norm.parent_creations, *sb.abort.parent_creations)
    )
    a_kept_ab, a_lost_ab = eng.forget(sa.norm.must_facts, sb.abort.may_mutations)
    a_then_b_ab = eng.dedup_facts((*a_kept_ab, *sb.abort.must_facts))
    ab_must = eng.intersect_facts(sa.abort.must_facts, a_then_b_ab)
    ab_lost = (*sa.abort.lost, *sa.norm.lost, *a_lost_ab, *sb.abort.lost)

    # Entry requirements of Seq(A, B): A's entry reqs, plus B's entry reqs that
    # are not already discharged by A.norm. (If A discharges B's Exists(f) via
    # Writable and B deletes f, retrying Seq(A, B) runs A first, restoring f.)
    b_discharged = {
        (str(r.port), r.atom) for r in new_b_reqs if r.status == "discharged"
    }
    exposed_b_reqs = tuple(
        er
        for er in sb.entry_reqs
        if (str(er.port), er.atom) not in b_discharged
    )
    entry_reqs = (*sa.entry_reqs, *exposed_b_reqs)
    return Summary(
        req=(*sa.req, *new_b_reqs),
        norm=Outcome(norm_must, norm_muts, norm_pc, norm_lost),
        abort=Outcome(ab_must, ab_muts, ab_pc, ab_lost),
        clashes=(*sa.clashes, *sb.clashes),
        dir_conds=(*sa.dir_conds, *sb.dir_conds),
        assumptions=sa.assumptions | sb.assumptions,
        entry_reqs=entry_reqs,
        entry_present=sa.entry_present,
        entry_checks_creation=(*sa.entry_checks_creation, *sb.entry_checks_creation),
        ports=(*sa.ports, *sb.ports),
        step_names=sa.step_names | sb.step_names,
        existing=existing,
        abort_only_mutations=eng.dedup_muts(
            (*sa.abort_only_mutations, *sb.abort_only_mutations)
        ),
    )


def _summarize_alt(
    term: Alt, eng: _Engine, existing: tuple[PathExpr, ...]
) -> Summary:
    sa = _summarize(term.a, eng, existing)
    sb = _summarize(term.b, eng, existing)

    norm_must = eng.intersect_facts(sa.norm.must_facts, sb.norm.must_facts)
    norm_muts = eng.dedup_muts((*sa.norm.may_mutations, *sb.norm.may_mutations))
    norm_pc = eng.dedup_muts((*sa.norm.parent_creations, *sb.norm.parent_creations))
    norm_lost = (*sa.norm.lost, *sb.norm.lost)

    ab_must = eng.intersect_facts(sa.abort.must_facts, sb.abort.must_facts)
    ab_muts = eng.dedup_muts((*sa.abort.may_mutations, *sb.abort.may_mutations))
    ab_pc = eng.dedup_muts((*sa.abort.parent_creations, *sb.abort.parent_creations))
    ab_lost = (*sa.abort.lost, *sb.abort.lost)

    # Mark entry requirements of Alt branches as conditional since either may run.
    entry_reqs = tuple(
        EntryReq(er.port, er.atom, conditional=True)
        for er in (*sa.entry_reqs, *sb.entry_reqs)
    )
    return Summary(
        req=(*sa.req, *sb.req),
        norm=Outcome(norm_must, norm_muts, norm_pc, norm_lost),
        abort=Outcome(ab_must, ab_muts, ab_pc, ab_lost),
        clashes=(*sa.clashes, *sb.clashes),
        dir_conds=(*sa.dir_conds, *sb.dir_conds),
        assumptions=sa.assumptions | sb.assumptions,
        entry_reqs=entry_reqs,
        entry_present=(),  # Neither branch is guaranteed to run its entry checks.
        entry_checks_creation=(*sa.entry_checks_creation, *sb.entry_checks_creation),
        ports=(*sa.ports, *sb.ports),
        step_names=sa.step_names | sb.step_names,
        existing=existing,
        abort_only_mutations=eng.dedup_muts(
            (*sa.abort_only_mutations, *sb.abort_only_mutations)
        ),
    )


def _pair_clashes(
    sa: Summary,
    sb: Summary,
    eng: _Engine,
    existing: tuple[PathExpr, ...],
    *,
    phase: Phase = "norm",
    rel_fn: Any = None,
    cross_shared: frozenset[str] | None = None,
) -> list[Clash]:
    """Find all clashes between ``sa`` and ``sb``.

    If ``rel_fn(expr_a, expr_b) -> Relation`` is given, it is used instead of
    ``eng.analysis`` (for cross-key ``relate_runs`` analysis in ``Each``/``fuse``).
    When ``cross_shared`` is provided, non-shared parameters on the second path
    are renamed before calling ``shared_parent`` so distinct keys do not collapse.
    """
    out: list[Clash] = []
    seen: set[tuple[str, str, str, str, str]] = set()

    def relation(a: PathExpr, b: PathExpr) -> tuple[Certainty, Certainty, Certainty]:
        if rel_fn is not None:
            r = rel_fn(a, b)
            return r.same, r.inside, r.contains
        if eng.apart(a, b):
            return ("never", "never", "never")
        an = eng.analysis(a, b)
        return an("same"), an("inside"), an("contains")

    def touch_of(a: PathExpr, b: PathExpr) -> Certainty:
        return either(*relation(a, b))

    def cross_parent(a: PathExpr, b: PathExpr) -> tuple[bool, PathExpr | None]:
        if cross_shared is None:
            return eng.shared_parent(a, b, existing)
        names = _fresh(a.param_names | b.param_names | cross_shared, b.param_names - cross_shared)
        b_ren = _renamed(b, names)
        return eng.shared_parent(a, b_ren, existing)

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
            out.append(Clash(kind, first, second, cert, via, reason, phase))

    muts_a = (
        sa.norm.may_mutations
        if phase == "norm"
        else eng.dedup_muts((*sa.norm.may_mutations, *sa.abort.may_mutations))
    )
    muts_b = (
        sb.norm.may_mutations
        if phase == "norm"
        else eng.dedup_muts((*sb.norm.may_mutations, *sb.abort.may_mutations))
    )
    pc_a = sa.norm.parent_creations if phase == "norm" else sa.abort.parent_creations
    pc_b = sb.norm.parent_creations if phase == "norm" else sb.abort.parent_creations

    # Real (non-parent) mutations against real mutations.
    real_a = [m for m in muts_a if m.kind != "parent"]
    real_b = [m for m in muts_b if m.kind != "parent"]
    for ma in real_a:
        for mb in real_b:
            c = touch_of(ma.expr, mb.expr)
            if c == "never":
                continue
            if ma.is_unknown_effect or mb.is_unknown_effect:
                emit(
                    "conflict",
                    ma,
                    mb,
                    c,
                    "unassigned",
                    "unknown effect may touch concurrent mutation",
                )
            elif ma.kind == "temp" or mb.kind == "temp":
                emit(
                    "conflict",
                    ma,
                    mb,
                    c,
                    "temp",
                    "temporary file mutation touches concurrent mutation",
                )
            elif ma.kind == "replace" or mb.kind == "replace":
                emit(
                    "conflict",
                    ma,
                    mb,
                    c,
                    "replace",
                    "replace may delete or write concurrent mutation's path",
                )
            elif ma.deletes or mb.deletes or (ma.supplies and mb.supplies):
                emit(
                    "conflict",
                    ma,
                    mb,
                    c,
                    "path",
                    "concurrent write/delete or write/write or delete/delete",
                )

    # Mutations against inputs / observes on the other side.
    inputs_a = [p for p in sa.ports if p.is_input or p.observes]
    inputs_b = [p for p in sb.ports if p.is_input or p.observes]
    for ma in real_a:
        for pb in inputs_b:
            same_c, inside_c, contains_c = relation(ma.expr, pb.expr)
            c = either(same_c, inside_c, contains_c)
            if c == "never":
                continue
            if ma.is_unknown_effect:
                emit("conflict", ma, pb, c, "unassigned", "unknown effect may touch input")
            elif ma.kind == "temp":
                emit("conflict", ma, pb, c, "temp", "temp file touches input")
            elif ma.deletes:
                emit(
                    "hazard",
                    pb,
                    ma,
                    c,
                    "replace" if ma.kind == "replace" else "path",
                    "deleter may remove path read/observed by other side",
                )
            elif ma.supplies:
                emit(
                    "dependency",
                    ma,
                    pb,
                    c,
                    "path",
                    "producer writes path read/listed/observed by other side",
                )
    for mb in real_b:
        for pa in inputs_a:
            same_c, inside_c, contains_c = relation(mb.expr, pa.expr)
            c = either(same_c, inside_c, contains_c)
            if c == "never":
                continue
            if mb.is_unknown_effect:
                emit("conflict", mb, pa, c, "unassigned", "unknown effect may touch input")
            elif mb.kind == "temp":
                emit("conflict", mb, pa, c, "temp", "temp file touches input")
            elif mb.deletes:
                emit(
                    "hazard",
                    pa,
                    mb,
                    c,
                    "replace" if mb.kind == "replace" else "path",
                    "deleter may remove path read/observed by other side",
                )
            elif mb.supplies:
                emit(
                    "dependency",
                    mb,
                    pa,
                    c,
                    "path",
                    "producer writes path read/listed/observed by other side",
                )

    # Parent creation vs Exists observers.
    for pm in pc_a:
        for pb in inputs_b:
            if not pb.observes:
                continue
            _, _, contains_c = relation(pb.expr, pm.expr)
            if contains_c != "never" and not eng.exists_always(pb.expr, existing):
                emit(
                    "dependency",
                    pm,
                    pb,
                    "unknown",
                    "parent",
                    "creation may make missing parent required by observer",
                )
    for pm in pc_b:
        for pa in inputs_a:
            if not pa.observes:
                continue
            _, _, contains_c = relation(pa.expr, pm.expr)
            if contains_c != "never" and not eng.exists_always(pa.expr, existing):
                emit(
                    "dependency",
                    pm,
                    pa,
                    "unknown",
                    "parent",
                    "creation may make missing parent required by observer",
                )

    # Parent creation conflicts with Creatable/Writable checks.
    for pm in pc_a:
        for chk in sb.entry_checks_creation:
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
    for pm in pc_b:
        for chk in sa.entry_checks_creation:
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


def _risk_reqs_by_mate(
    reqs: Sequence[ObligationRecord],
    mate_muts: Sequence[Mutation],
    eng: _Engine,
) -> list[ObligationRecord]:
    out: list[ObligationRecord] = []
    for r in reqs:
        if r.status == "discharged" and isinstance(r.by, PortRef) and r.by.is_given:
            # Paths given as existing are never deleted by any step.
            out.append(r)
            continue
        if r.status in ("discharged", "external"):
            offender = next(
                (m for m in mate_muts if eng.mut_touches_expr(m, r.port.expr)),
                None,
            )
            if offender is not None:
                out.append(
                    ObligationRecord(r.port, r.atom, "at risk", offender, r.context)
                )
                continue
        out.append(r)
    return out


def _summarize_par(
    term: Par, eng: _Engine, existing: tuple[PathExpr, ...]
) -> Summary:
    sa = _summarize(term.a, eng, existing)
    sb = _summarize(term.b, eng, existing)

    a_all_muts = eng.dedup_muts((*sa.norm.may_mutations, *sa.abort.may_mutations))
    b_all_muts = eng.dedup_muts((*sb.norm.may_mutations, *sb.abort.may_mutations))

    reqs_a = _risk_reqs_by_mate(sa.req, b_all_muts, eng)
    reqs_b = _risk_reqs_by_mate(sb.req, a_all_muts, eng)

    # Normal outcome: both complete, but either may have mutated in between.
    a_kept_n, a_lost_n = eng.forget(sa.norm.must_facts, sb.norm.may_mutations)
    b_kept_n, b_lost_n = eng.forget(sb.norm.must_facts, sa.norm.may_mutations)
    norm_must = eng.dedup_facts((*a_kept_n, *b_kept_n))
    norm_muts = eng.dedup_muts((*sa.norm.may_mutations, *sb.norm.may_mutations))
    norm_pc = eng.dedup_muts((*sa.norm.parent_creations, *sb.norm.parent_creations))
    norm_lost = (*sa.norm.lost, *a_lost_n, *sb.norm.lost, *b_lost_n)

    # Abort outcome: either may abort while the other completed, aborted, or didn't start.
    ab_muts = eng.dedup_muts((*a_all_muts, *b_all_muts))
    ab_pc = eng.dedup_muts(
        (
            *sa.norm.parent_creations,
            *sa.abort.parent_creations,
            *sb.norm.parent_creations,
            *sb.abort.parent_creations,
        )
    )
    a_kept_ab, a_lost_ab = eng.forget(sa.abort.must_facts, b_all_muts)
    b_kept_ab, b_lost_ab = eng.forget(sb.abort.must_facts, a_all_muts)
    ab_must = eng.intersect_facts(a_kept_ab, b_kept_ab)
    ab_lost = (*sa.abort.lost, *a_lost_ab, *sb.abort.lost, *b_lost_ab)

    clashes = _pair_clashes(sa, sb, eng, existing, phase="norm")
    abort_clashes = _pair_clashes(sa, sb, eng, existing, phase="abort")
    # Deduplicate abort clashes identical to norm clashes except phase.
    norm_keys = {(c.kind, str(c.first), str(c.second), c.via) for c in clashes}
    extra_ab = [
        c
        for c in abort_clashes
        if (c.kind, str(c.first), str(c.second), c.via) not in norm_keys
    ]

    return Summary(
        req=(*reqs_a, *reqs_b),
        norm=Outcome(norm_must, norm_muts, norm_pc, norm_lost),
        abort=Outcome(ab_must, ab_muts, ab_pc, ab_lost),
        clashes=(*sa.clashes, *sb.clashes, *clashes, *extra_ab),
        dir_conds=(*sa.dir_conds, *sb.dir_conds),
        assumptions=sa.assumptions | sb.assumptions,
        entry_reqs=(*sa.entry_reqs, *sb.entry_reqs),
        entry_present=(*sa.entry_present, *sb.entry_present),
        entry_checks_creation=(*sa.entry_checks_creation, *sb.entry_checks_creation),
        ports=(*sa.ports, *sb.ports),
        step_names=sa.step_names | sb.step_names,
        existing=existing,
        abort_only_mutations=eng.dedup_muts(
            (*sa.abort_only_mutations, *sb.abort_only_mutations)
        ),
    )


def _cross_key_clashes(
    sa: Summary,
    sb: Summary,
    key: tuple[str, ...],
    shared: tuple[str, ...],
    eng: _Engine,
    existing: tuple[PathExpr, ...],
    *,
    phase: Phase = "norm",
) -> list[Clash]:
    constraints = (
        *((Same(*sorted(shared)),) if shared else ()),
        Differ(*sorted(key)),
    )
    cache: dict[tuple[int, int], Relation] = {}

    def rel_fn(a: PathExpr, b: PathExpr) -> Relation:
        ck = (id(a), id(b))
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
    )


def _summarize_each(
    term: Each, eng: _Engine, existing: tuple[PathExpr, ...]
) -> Summary:
    sb = _summarize(term.body, eng, existing)
    clashes: list[Clash] = list(sb.clashes)
    if term.parallel:
        cross_norm = _cross_key_clashes(
            sb, sb, term.key, term.shared, eng, existing, phase="norm"
        )
        cross_ab = _cross_key_clashes(
            sb, sb, term.key, term.shared, eng, existing, phase="abort"
        )
        norm_keys = {(c.kind, str(c.first), str(c.second), c.via) for c in cross_norm}
        extra_ab = [
            c
            for c in cross_ab
            if (c.kind, str(c.first), str(c.second), c.via) not in norm_keys
        ]
        clashes.extend(cross_norm)
        clashes.extend(extra_ab)

    # An Each may run for zero or many keys: only keep facts about existing paths
    # as unconditional must_facts.
    given = _given_facts(existing)
    all_muts = eng.dedup_muts((*sb.norm.may_mutations, *sb.abort.may_mutations))
    all_pc = eng.dedup_muts((*sb.norm.parent_creations, *sb.abort.parent_creations))

    return Summary(
        req=sb.req,
        norm=Outcome(given, sb.norm.may_mutations, sb.norm.parent_creations, sb.norm.lost),
        abort=Outcome(given, all_muts, all_pc, (*sb.norm.lost, *sb.abort.lost)),
        clashes=tuple(clashes),
        dir_conds=sb.dir_conds,
        assumptions=sb.assumptions | {BUILTIN_VALUES_ASSUMPTION},
        entry_reqs=sb.entry_reqs,
        entry_present=sb.entry_present,
        entry_checks_creation=sb.entry_checks_creation,
        ports=sb.ports,
        step_names=sb.step_names,
        existing=existing,
        abort_only_mutations=sb.abort_only_mutations,
    )


def _abort_fixed_point(
    ab: Outcome, eng: _Engine
) -> tuple[Outcome, int]:
    """Compute the fixed point of repeated aborts ``ab+``."""
    cur = ab
    iters = 1
    while True:
        kept, lost = eng.forget(cur.must_facts, cur.may_mutations)
        nxt_must = eng.intersect_facts(cur.must_facts, kept)
        nxt_muts = eng.dedup_muts((*cur.may_mutations, *ab.may_mutations))
        nxt_pc = eng.dedup_muts((*cur.parent_creations, *ab.parent_creations))
        nxt = Outcome(nxt_must, nxt_muts, nxt_pc, (*cur.lost, *lost))
        if (
            nxt.must_keys == cur.must_keys
            and nxt.mutation_keys == cur.mutation_keys
            and len(nxt.parent_creations) == len(cur.parent_creations)
        ):
            return nxt, iters
        cur = nxt
        iters += 1
        if iters > 8:  # defensive bound; monotone finite lattice terminates early
            return cur, iters


def _rerun_report(sb: Summary, eng: _Engine) -> RerunReport:
    fixed_ab, iters = _abort_fixed_point(sb.abort, eng)
    findings: list[RerunFinding] = []
    seen: set[tuple[str, str, str, str]] = set()

    def add(port: PortRef, atom: str, status: RerunStatus, by: Mutation | PortRef, reason: str) -> None:
        k = (str(port), atom, status, str(by))
        if k not in seen:
            seen.add(k)
            findings.append(RerunFinding(port, atom, status, by, reason))

    for er in sb.entry_reqs:
        # Check whether fixed_ab.must_facts definitely refutes er.
        if er.atom in _KEPT:
            excluded = [b if er.atom == a else a for a, b in _EXCLUSIVE if er.atom in (a, b)]
            if er.atom in ("file", "dir") and any(
                eng.fact_holds(f, er.port.expr, "exists", certain=True)
                for f in fixed_ab.must_facts
            ):
                excluded.append("dir" if er.atom == "file" else "file")
            refuted = False
            for other in excluded:
                for f in fixed_ab.must_facts:
                    if eng.fact_holds(f, er.port.expr, other, certain=True):
                        add(
                            er.port,
                            er.atom,
                            "unsafe",
                            f.origin,
                            f"abort always establishes {other}({f.expr.pattern})",
                        )
                        refuted = True
                        break
                if refuted:
                    break
            if refuted:
                continue

        # Check every mutation in fixed_ab.may_mutations against er.
        worst: RerunStatus | None = None
        worst_by: Mutation | None = None
        worst_reason = ""
        for m in fixed_ab.may_mutations:
            may_v, always_v, reason = eng.mut_violates_atom(m, er.port.expr, er.atom)
            if not may_v:
                continue
            cand: RerunStatus = "unsafe" if (always_v and not er.conditional) else "at_risk"
            if worst is None or (cand == "unsafe" and worst != "unsafe"):
                worst = cand
                worst_by = m
                worst_reason = reason
                if worst == "unsafe":
                    break
        if worst is not None and worst_by is not None:
            add(er.port, er.atom, worst, worst_by, worst_reason)

    status: RerunStatus = "safe"
    if any(f.status == "unsafe" for f in findings):
        status = "unsafe"
    elif any(f.status == "at_risk" for f in findings):
        status = "at_risk"

    assumptions = set(sb.assumptions)
    if any(er.atom in ("create", "write") for er in sb.entry_reqs):
        assumptions.add(PERMISSIONS_PRESERVED_ASSUMPTION)
    return RerunReport(
        status=status,
        findings=tuple(findings),
        assumptions=frozenset(assumptions),
        fixed_point_iterations=iters,
    )


def _summarize_retry(
    term: Retry, eng: _Engine, existing: tuple[PathExpr, ...]
) -> Summary:
    sb = _summarize(term.body, eng, existing)
    report = _rerun_report(sb, eng)
    fixed_ab, _ = _abort_fixed_point(sb.abort, eng)

    # Mark any precondition endangered by rerun so upstream Seq cannot falsely
    # discharge it.
    by_port_atom: dict[tuple[str, str], RerunFinding] = {
        (str(f.port), f.atom): f for f in report.findings
    }
    new_reqs: list[ObligationRecord] = []
    for r in sb.req:
        rf = by_port_atom.get((str(r.port), r.atom))
        if rf is not None and r.status in ("discharged", "external"):
            st: ObligationStatus = "at risk"
            new_reqs.append(ObligationRecord(r.port, r.atom, st, rf.by, "rerun"))
        else:
            new_reqs.append(r)

    # Normal outcome of Retry(P): completing run includes any prior abort mutations!
    norm_muts = eng.dedup_muts((*fixed_ab.may_mutations, *sb.norm.may_mutations))
    norm_pc = eng.dedup_muts((*fixed_ab.parent_creations, *sb.norm.parent_creations))
    if report.is_safe:
        norm_must = sb.norm.must_facts
    else:
        kept_n, _ = eng.forget(sb.norm.must_facts, fixed_ab.may_mutations)
        norm_must = kept_n

    ab_muts = eng.dedup_muts((*fixed_ab.may_mutations, *sb.abort.may_mutations))
    ab_pc = eng.dedup_muts((*fixed_ab.parent_creations, *sb.abort.parent_creations))

    return Summary(
        req=tuple(new_reqs),
        norm=Outcome(norm_must, norm_muts, norm_pc, (*fixed_ab.lost, *sb.norm.lost)),
        abort=Outcome(fixed_ab.must_facts, ab_muts, ab_pc, fixed_ab.lost),
        clashes=sb.clashes,
        dir_conds=sb.dir_conds,
        assumptions=sb.assumptions | report.assumptions,
        entry_reqs=sb.entry_reqs,
        entry_present=sb.entry_present,
        entry_checks_creation=sb.entry_checks_creation,
        ports=sb.ports,
        step_names=sb.step_names,
        existing=existing,
        abort_only_mutations=sb.abort_only_mutations,
    )


# -- rerun analysis & loop fusion ---------------------------------------------


def rerun_analysis(
    term: Term,
    *,
    existing: Iterable[PathExpr | str] = (),
    shared: bool = True,
    builtin_values: bool = True,
    thorough: bool = False,
) -> RerunReport:
    """Classify whether ``term`` can safely be retried after any abort."""
    all_existing = _collect_existing(
        term, tuple(e if isinstance(e, PathExpr) else P(e) for e in existing)
    )
    eng = _Engine(
        shared=shared,
        builtin_values=builtin_values,
        thorough=thorough,
        existing=all_existing,
    )
    eng.reserve(_collect_all_exprs(term, all_existing))
    sb = _summarize(term, eng, all_existing)
    return _rerun_report(sb, eng)


@dataclass(frozen=True)
class FuseDecision:
    """Result of checking whether ``Seq(Each(k, A), Each(k, B))`` can fuse."""

    fusible: bool
    reasons: tuple[str, ...]
    conflicts: tuple[Clash, ...]
    assumptions: frozenset[str]
    fused: Each | None = None


def fuse(
    term: Term,
    *,
    existing: Iterable[PathExpr | str] = (),
    thorough: bool = False,
) -> FuseDecision:
    """Check whether ``Seq(Each(k, A, shared), Each(k, B, shared))`` fuses to
    ``Each(k, Seq(A, B), shared)`` under cross-key non-interference.

    Checks all four interference surfaces under ``Same(*shared), Differ(*k)``:
    1. Forward cross-key ``A(k1) ↔ B(k2)`` (norm);
    2. Reverse cross-key ``B(k1) ↔ A(k2)`` (norm — critical because fused
       execution allows ``B(k1)`` to run before ``A(k2)``!);
    3. Self-crossings ``A(k1) ↔ A(k2)`` and ``B(k1) ↔ B(k2)`` when parallel;
    4. Abort cross-key interference ``A.abort(k1) ↔ B(k2)`` and
       ``B.abort(k1) ↔ A(k2)`` (plus self-abort crossings when parallel).
    """
    if not isinstance(term, Seq) or not (
        isinstance(term.a, Each) and isinstance(term.b, Each)
    ):
        return FuseDecision(
            False,
            ("term is not Seq(Each(...), Each(...))",),
            (),
            BASE_ASSUMPTIONS,
            None,
        )
    ea, eb = term.a, term.b
    if ea.key != eb.key:
        return FuseDecision(
            False,
            (f"mismatched Each keys: {ea.key} vs {eb.key}",),
            (),
            BASE_ASSUMPTIONS,
            None,
        )
    if ea.shared != eb.shared:
        return FuseDecision(
            False,
            (f"mismatched Each shared sets: {ea.shared} vs {eb.shared}",),
            (),
            BASE_ASSUMPTIONS,
            None,
        )

    all_existing = _collect_existing(
        term, tuple(e if isinstance(e, PathExpr) else P(e) for e in existing)
    )
    eng = _Engine(
        shared=True, builtin_values=True, thorough=thorough, existing=all_existing
    )
    eng.reserve(_collect_all_exprs(term, all_existing))
    sa = _summarize(ea.body, eng, all_existing)
    sb = _summarize(eb.body, eng, all_existing)
    parallel = ea.parallel or eb.parallel

    conflicts: list[Clash] = []
    reasons: list[str] = []

    def add_check(label: str, found: list[Clash]) -> None:
        if found:
            conflicts.extend(found)
            reasons.append(f"{label}: {len(found)} clash(es) — {found[0]}")

    # 1. Forward cross-key A(k1) <-> B(k2) (norm).
    add_check(
        "forward A(k1) <-> B(k2)",
        _cross_key_clashes(sa, sb, ea.key, ea.shared, eng, all_existing, phase="norm"),
    )
    # 2. Reverse cross-key B(k1) <-> A(k2) (norm).
    add_check(
        "reverse B(k1) <-> A(k2)",
        _cross_key_clashes(sb, sa, ea.key, ea.shared, eng, all_existing, phase="norm"),
    )
    # 3. Self-crossings when parallel.
    if parallel:
        add_check(
            "self A(k1) <-> A(k2)",
            _cross_key_clashes(sa, sa, ea.key, ea.shared, eng, all_existing, phase="norm"),
        )
        add_check(
            "self B(k1) <-> B(k2)",
            _cross_key_clashes(sb, sb, ea.key, ea.shared, eng, all_existing, phase="norm"),
        )
    # 4. Abort cross-key interference.
    add_check(
        "abort A.abort(k1) <-> B(k2)",
        _cross_key_clashes(sa, sb, ea.key, ea.shared, eng, all_existing, phase="abort"),
    )
    add_check(
        "abort B.abort(k1) <-> A(k2)",
        _cross_key_clashes(sb, sa, ea.key, ea.shared, eng, all_existing, phase="abort"),
    )
    if parallel:
        add_check(
            "abort self A(k1) <-> A(k2)",
            _cross_key_clashes(sa, sa, ea.key, ea.shared, eng, all_existing, phase="abort"),
        )
        add_check(
            "abort self B(k1) <-> B(k2)",
            _cross_key_clashes(sb, sb, ea.key, ea.shared, eng, all_existing, phase="abort"),
        )

    assumptions = sa.assumptions | sb.assumptions | {BUILTIN_VALUES_ASSUMPTION}
    if conflicts:
        return FuseDecision(False, tuple(reasons), tuple(conflicts), assumptions, None)
    fused = Each(ea.key, Seq(ea.body, eb.body), ea.shared, parallel=parallel)
    return FuseDecision(True, (), (), assumptions, fused)


# -- utility: rename helper for callers ----------------------------------------


def _rename_term(term: Term, names: Mapping[str, str]) -> Term:
    """Rename parameters in ``term`` using ``names`` (internal utility)."""
    env = {
        old: Param(new) for old, new in names.items()
    }
    return _apply_bound(term, env)


__all__ = [
    "ATOMIC_COMMIT_ASSUMPTION",
    "BASE_ASSUMPTIONS",
    "BUILTIN_VALUES_ASSUMPTION",
    "PERMISSIONS_PRESERVED_ASSUMPTION",
    "Alt",
    "Atomic",
    "Bound",
    "Clash",
    "DirCondition",
    "Each",
    "EntryReq",
    "Fact",
    "FuseDecision",
    "Mutation",
    "ObligationRecord",
    "Outcome",
    "Par",
    "PortRef",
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
    "fuse",
    "rerun_analysis",
    "summarize",
]

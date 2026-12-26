"""Two-sorted first-order quantified disjointness logic & solver (experimental).

Models parameterized filesystem path families via quantified judgments::

    Gamma; A |= forall Shared. forall K1, K2. Phi(Shared, K1, K2) /\\ H
                ==> forall O1, O2. Rel(P1, P2) : Answer

where sort 1 is Python ``Value`` and sort 2 is format-indexed ``Text`` /
canonical POSIX ``Path``.

Key design invariants
---------------------
1. **Strict 4-answer discipline** (PR #165): every verdict has ``kind`` in
   ``{"proved", "conditional", "witnessed", "unknown"}``.
   - ``proved``: proved with zero builtin/external assumptions (pure structure).
   - ``conditional``: proved only under the explicitly named ``assumptions``
     (e.g. ``"builtin_values"``, ``"exact_builtin_type"``, ``"assume:<label>"``).
   - ``witnessed``: refuted by a concrete pair of runs rendered through ``wend``
     and verified against ``lexically`` and every constraint in ``Phi /\\ H``.
   - ``unknown``: neither proved nor witnessed (must be treated as possible).
2. **Fixes PR #165's refutation of ``run_relations.py``**: strictly separates
   - ``IdentEq`` (top-level ``Same``: identical type, repr, and value),
   - ``ValEq`` (Python ``==``, where ``1 == 1.0 == True`` and ``0.0 == -0.0``),
   - ``TextEq(site)`` (render-text equality at ``site=(role, conv, spec)``),
   - ``CanonEq`` (``PurePosixPath`` canonical equality),
   - ``NotDiffer`` / ``NotDifferCanon`` (negated ``Differ`` / ``DifferCanonical``).
   ``Functional(src, dst)`` produces ``Implies(ValEq(*src), ValEq(*dst))``, and
   ``Same`` inside ``Implies`` is interpreted conservatively as ``ValEq``.
   ``ValEq`` transfers ``TextEq(site)`` ONLY when ``check_value_to_text_congruence``
   proves the parameter and render site value-to-text congruent.
3. **Minimal assumption provenance**: each fact derived in ``_Closure`` carries
   the set of assumptions used to derive it, so structural proofs stay
   ``"proved"`` and external ``Assume(label, formula)`` labels appear only when
   the proof actually relies on them.
4. **O(1) symbolic pipeline queries**: supports ``check_replace_ownership``,
   ``check_open_temps``, ``analyze_family_self``, and ``cross_stage_fanin``
   (exact key-coupling conditions across arbitrary unbounded key spaces).

Nothing here modifies core ``wend`` modules or is public API.
"""

from __future__ import annotations

import enum
import itertools
import os
from collections import deque
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any, Literal

from wend import _languages as L
from wend import _spec
from wend._alike import quietly
from wend._expr import (
    _NAME_OPS,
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
from wend._overlap import _alternatives
from wend._params import Kind as ParamKind
from wend._params import Param
from wend._relate import (
    _HOWS,
    Certainty,
    How,
    Memo,
    _split_alike,
    _split_base,
    _tagged_cases,
    _tokens,
    lexically,
    relate,
)
from wend._runs import (
    Differ,
    Same,
    _fresh,
    _renamed,
    differ,
)
from wend.conditions import Step


# -- constants & answer types -------------------------------------------------

AnswerKind = Literal["proved", "conditional", "witnessed", "unknown"]

ASSUMPTION_BUILTIN = "builtin_values"
ASSUMPTION_EXACT_BUILTIN = "exact_builtin_type"
ASSUMPTION_LEXICAL = "lexical_identity"
ASSUMPTION_CLOSED_WORLD = "closed_world"
ASSUMPTION_DECLARED_EFFECTS = "declared_effects"

_BASE_OF_TYPE: dict[str, int] = {"b": 2, "o": 8, "d": 10, "x": 16, "X": 16}
_DIGITS_OF_BASE: dict[int, str] = {
    2: "01",
    8: "01234567",
    10: "0123456789",
    16: "0123456789abcdefABCDEF",
}
_PREFIX_CHARS_OF_BASE: dict[int, str] = {2: "bB", 8: "oO", 16: "xX"}

_INT = L.concat(
    L.union(L.text(""), L.text("-")), L.plus(L.word([L.chars("0123456789")]))
)
_ANY = L.star(L.word([L.SEGCHAR]))
_BOOLS = L.union(L.text("True"), L.text("False"))
_DOTS = L.star(L.word([L.DOT]))


@dataclass(frozen=True)
class RenderSite:
    """Format-indexed render site of a parameter occurrence."""

    role: Literal["segment", "text"]
    conversion: str | None
    static_spec: str | None

    @property
    def is_plain(self) -> bool:
        return self.role == "segment" or (
            self.conversion in (None, "s") and self.static_spec == ""
        )


def site_of(f: Field) -> RenderSite:
    """Extract the ``RenderSite`` of a template ``Field``."""
    return RenderSite(
        role="segment" if f.role == "segment" else "text",
        conversion=f.conversion,
        static_spec=f.static_spec,
    )


def _ident_equal(v: Any, w: Any) -> bool:
    """Strict identity-level equality: same exact type, value, and repr."""
    if type(v) is not type(w):
        return False
    try:
        return bool(v == w) and repr(v) == repr(w)
    except Exception:
        return False


def differ_canonical(v: Any, w: Any) -> bool:
    """Whether two values differ after POSIX path canonicalization."""
    if isinstance(v, (str, os.PathLike)) and isinstance(w, (str, os.PathLike)):
        try:
            pv = os.fspath(v)
            pw = os.fspath(w)
            if isinstance(pv, str) and isinstance(pw, str):
                return str(PurePosixPath(pv)) != str(PurePosixPath(pw))
        except TypeError, ValueError:
            pass
    return differ(v, w)


# -- constraints & formulas ---------------------------------------------------


def _check_names(cls_name: str, names: tuple[str, ...], *, nonempty: bool = False) -> frozenset[str]:
    for n in names:
        if not isinstance(n, str):
            raise TypeError(f"{cls_name} takes parameter names (str), not {n!r}")
    if nonempty and not names:
        raise ValueError(f"{cls_name}() of no names holds of no pair of runs")
    return frozenset(names)


@dataclass(frozen=True)
class ValEq:
    """Python value equality ``ea[n] == eb[n]`` for all named parameters.

    Strictly weaker than ``Same`` (identity): ``1 == 1.0 == True``,
    ``0.0 == -0.0``, and ``complex(1, 0.0) == complex(1, -0.0)`` satisfy
    ``ValEq`` even though they render different text.
    """

    names: frozenset[str]

    def __init__(self, *names: str) -> None:
        object.__setattr__(self, "names", _check_names("ValEq", names))

    def __repr__(self) -> str:
        return f"ValEq({', '.join(map(repr, sorted(self.names)))})"


@dataclass(frozen=True)
class IdentEq:
    """Explicit identity equality: same exact type, value, and repr."""

    names: frozenset[str]

    def __init__(self, *names: str) -> None:
        object.__setattr__(self, "names", _check_names("IdentEq", names))

    def __repr__(self) -> str:
        return f"IdentEq({', '.join(map(repr, sorted(self.names)))})"


@dataclass(frozen=True)
class TextEq:
    """Format-indexed render-text equality at a specific ``RenderSite``."""

    name: str
    site: RenderSite

    def __repr__(self) -> str:
        return f"TextEq({self.name!r}, {self.site!r})"


@dataclass(frozen=True)
class CanonEq:
    """Canonical POSIX path equality ``PurePosixPath(os.fspath(ea[n])) == PurePosixPath(os.fspath(eb[n]))``."""

    names: frozenset[str]

    def __init__(self, *names: str) -> None:
        object.__setattr__(self, "names", _check_names("CanonEq", names))

    def __repr__(self) -> str:
        return f"CanonEq({', '.join(map(repr, sorted(self.names)))})"


@dataclass(frozen=True)
class DifferCanonical:
    """At least one named parameter differs after POSIX canonicalization."""

    names: frozenset[str]

    def __init__(self, *names: str) -> None:
        object.__setattr__(
            self, "names", _check_names("DifferCanonical", names, nonempty=True)
        )

    def __repr__(self) -> str:
        return f"DifferCanonical({', '.join(map(repr, sorted(self.names)))})"


AtomicFormula = (
    Same | ValEq | IdentEq | TextEq | CanonEq | Differ | DifferCanonical
)


@dataclass(frozen=True)
class Implies:
    """Implication ``premise => conclusion`` over a pair of runs."""

    premise: AtomicFormula
    conclusion: AtomicFormula

    def __post_init__(self) -> None:
        ok = (Same, ValEq, IdentEq, TextEq, CanonEq, Differ, DifferCanonical)
        if not isinstance(self.premise, ok):
            raise TypeError(f"Implies premise must be atomic, not {self.premise!r}")
        if not isinstance(self.conclusion, ok):
            raise TypeError(
                f"Implies conclusion must be atomic, not {self.conclusion!r}"
            )

    def __repr__(self) -> str:
        return f"Implies({self.premise!r}, {self.conclusion!r})"


def Functional(
    src_names: str | Iterable[str], dst_names: str | Iterable[str]
) -> Implies:
    """Functional dependency ``ValEq(src_names) => ValEq(dst_names)``.

    Explicitly produces ``ValEq`` (Python ``==``), NOT ``IdentEq`` or
    ``TextEq``. Transfer to ``TextEq(dst, site)`` is gated by
    ``check_value_to_text_congruence``.
    """
    srcs = (src_names,) if isinstance(src_names, str) else tuple(src_names)
    dsts = (dst_names,) if isinstance(dst_names, str) else tuple(dst_names)
    if not srcs:
        raise ValueError("Functional requires at least one source name")
    if not dsts:
        raise ValueError("Functional requires at least one destination name")
    return Implies(ValEq(*srcs), ValEq(*dsts))


Formula = AtomicFormula | Implies


@dataclass(frozen=True)
class Assume:
    """Named external data-invariant hypothesis (e.g. from data guarantees).

    Any proof relying on an ``Assume`` is always ``"conditional"`` with
    ``f"assume:{label}"`` listed in ``assumptions``. Witnesses must satisfy
    all active ``Assume`` formulas as well as ``Phi``.
    """

    label: str
    formula: Formula

    def __post_init__(self) -> None:
        if not isinstance(self.label, str) or not self.label:
            raise ValueError("Assume requires a non-empty string label")
        if not isinstance(
            self.formula,
            (Same, ValEq, IdentEq, TextEq, CanonEq, Differ, DifferCanonical, Implies),
        ):
            raise TypeError(f"Assume formula must be a Formula, not {self.formula!r}")

    @property
    def tag(self) -> str:
        return f"assume:{self.label}"


Constraint = Formula | Assume


def _render_at_site(v: Any, site: RenderSite) -> str | None:
    """Render ``v`` at ``site`` using wend's native segment/field rules."""
    try:
        if site.role == "segment":
            if isinstance(v, str):
                return str.__str__(v)
            if isinstance(v, os.PathLike):
                fp = os.fspath(v)
                return str.__str__(fp) if isinstance(fp, str) else None
            if isinstance(v, bytes):
                return None
            return str.__str__(format(v, ""))
        if site.static_spec is None:
            return None
        val = v
        if site.conversion == "s":
            val = str(v)
        elif site.conversion == "r":
            val = repr(v)
        elif site.conversion == "a":
            val = ascii(v)
        return str.__str__(format(val, site.static_spec))
    except Exception:
        return None


def _atomic_holds(
    c: AtomicFormula,
    ea: Mapping[str, Any],
    eb: Mapping[str, Any],
    *,
    top_level_same_is_ident: bool = False,
) -> bool:
    if isinstance(c, IdentEq):
        return all(n in ea and n in eb and _ident_equal(ea[n], eb[n]) for n in c.names)
    if isinstance(c, Same):
        # Top-level Same ties runs to one identical binding; inside Implies,
        # match PR #165 / run_relations.py semantics (Python `==`) soundly!
        if top_level_same_is_ident:
            return all(
                n in ea and n in eb and _ident_equal(ea[n], eb[n]) for n in c.names
            )
        return all(n in ea and n in eb and bool(ea[n] == eb[n]) for n in c.names)
    if isinstance(c, ValEq):
        return all(n in ea and n in eb and bool(ea[n] == eb[n]) for n in c.names)
    if isinstance(c, TextEq):
        if c.name not in ea or c.name not in eb:
            return False
        ta = _render_at_site(ea[c.name], c.site)
        tb = _render_at_site(eb[c.name], c.site)
        return ta is not None and tb is not None and ta == tb
    if isinstance(c, CanonEq):
        for n in c.names:
            if n not in ea or n not in eb:
                return False
            va, vb = ea[n], eb[n]
            if isinstance(va, (str, os.PathLike)) and isinstance(
                vb, (str, os.PathLike)
            ):
                try:
                    pa, pb = os.fspath(va), os.fspath(vb)
                    if not (
                        isinstance(pa, str)
                        and isinstance(pb, str)
                        and str(PurePosixPath(pa)) == str(PurePosixPath(pb))
                    ):
                        return False
                except TypeError, ValueError:
                    return False
            elif va != vb:
                return False
        return True
    if isinstance(c, Differ):
        return any(n in ea and n in eb and differ(ea[n], eb[n]) for n in c.names)
    return any(n in ea and n in eb and differ_canonical(ea[n], eb[n]) for n in c.names)


def formula_holds(
    c: Constraint,
    ea: Mapping[str, Any],
    eb: Mapping[str, Any],
    *,
    top_level: bool = True,
) -> bool:
    """Evaluate a constraint/formula on a concrete pair of run environments."""
    if isinstance(c, Assume):
        return formula_holds(c.formula, ea, eb, top_level=top_level)
    if isinstance(c, Implies):
        return (
            not _atomic_holds(c.premise, ea, eb, top_level_same_is_ident=False)
        ) or _atomic_holds(c.conclusion, ea, eb, top_level_same_is_ident=False)
    return _atomic_holds(c, ea, eb, top_level_same_is_ident=top_level)


def _formula_names(c: Constraint) -> frozenset[str]:
    if isinstance(c, Assume):
        return _formula_names(c.formula)
    if isinstance(c, Implies):
        return _formula_names(c.premise) | _formula_names(c.conclusion)
    if isinstance(c, TextEq):
        return frozenset({c.name})
    return c.names


# -- answer & witness types ---------------------------------------------------


@dataclass(frozen=True)
class VerifiedWitness:
    """A concrete pair of runs rendered via ``wend`` and verified."""

    how: How
    a_path: str
    b_path: str
    a_bindings: dict[str, Any]
    b_bindings: dict[str, Any]
    verified: bool = True

    def __str__(self) -> str:
        return f"{self.how}: {self.a_path!r} ({self.a_bindings}) vs {self.b_path!r} ({self.b_bindings})"


@dataclass(frozen=True)
class Verdict:
    """Strict 4-answer verdict for a single relation query."""

    relation: How
    answer: Certainty  # "always" | "sometimes" | "never" | "unknown"
    kind: AnswerKind  # "proved" | "conditional" | "witnessed" | "unknown"
    assumptions: frozenset[str] = frozenset()
    witness: VerifiedWitness | None = field(default=None, compare=False)
    reason: str = ""

    def __post_init__(self) -> None:
        if self.kind == "proved" and self.assumptions:
            raise ValueError(
                f"proved verdict must have empty assumptions, got {self.assumptions}"
            )
        if self.kind == "conditional" and not self.assumptions:
            raise ValueError("conditional verdict must name at least one assumption")
        if self.kind == "witnessed" and (
            self.witness is None or not self.witness.verified
        ):
            raise ValueError("witnessed verdict requires a verified witness")


@dataclass(frozen=True)
class DisjointAnswer:
    """Summary disjointness verdict: are two families guaranteed disjoint?"""

    kind: AnswerKind
    disjoint: bool | None  # True / False / None
    assumptions: frozenset[str] = frozenset()
    witness: VerifiedWitness | None = field(default=None, compare=False)
    reason: str = ""


@dataclass(frozen=True)
class QuantifiedRelation:
    """Complete quantified relation over ``same``, ``inside``, ``contains``."""

    same: Verdict
    inside: Verdict
    contains: Verdict
    query_count: int = 1

    def __getitem__(self, how: How) -> Verdict:
        if how == "same":
            return self.same
        if how == "inside":
            return self.inside
        return self.contains

    @property
    def disjoint(self) -> DisjointAnswer:
        verdicts = (self.same, self.inside, self.contains)
        for v in verdicts:
            if v.kind == "witnessed":
                return DisjointAnswer(
                    kind="witnessed",
                    disjoint=False,
                    assumptions=v.assumptions,
                    witness=v.witness,
                    reason=f"{v.relation} collision witnessed ({v.reason})",
                )
        if all(v.answer == "never" for v in verdicts):
            all_assump = frozenset().union(*(v.assumptions for v in verdicts))
            kind: AnswerKind = "conditional" if all_assump else "proved"
            reasons = "; ".join(f"{v.relation}:{v.reason}" for v in verdicts)
            return DisjointAnswer(
                kind=kind,
                disjoint=True,
                assumptions=all_assump,
                reason=reasons,
            )
        for v in verdicts:
            if v.answer == "always":
                return DisjointAnswer(
                    kind=v.kind,
                    disjoint=False,
                    assumptions=v.assumptions,
                    reason=f"{v.relation} holds always ({v.reason})",
                )
        all_assump = frozenset().union(*(v.assumptions for v in verdicts))
        return DisjointAnswer(
            kind="unknown",
            disjoint=None,
            assumptions=all_assump,
            reason="; ".join(
                f"{v.relation}:{v.answer}({v.reason})" for v in verdicts
            ),
        )


def holds_under(
    result: Verdict | DisjointAnswer, available_assumptions: Iterable[str]
) -> bool:
    """Whether a proved/conditional verdict is justified by ``available_assumptions``."""
    avail = frozenset(available_assumptions)
    if result.kind == "proved":
        return True
    if result.kind == "conditional":
        return result.assumptions <= avail
    return False


# -- numeric twins & value-to-text congruence ---------------------------------


def _numeric_twins(v: Any) -> tuple[Any, ...]:
    """Builtin values comparing equal to ``v`` that may render differently."""
    out: list[Any] = [v]
    if isinstance(v, (bool, int, float, complex)) and not isinstance(v, enum.Enum):
        try:
            r = v.real if isinstance(v, complex) else float(v)
            im = v.imag if isinstance(v, complex) else 0.0
        except OverflowError:
            return tuple(out)
        reals = (r, -r) if r == 0.0 else (r,)
        imags = (im, -im) if im == 0.0 else (im,)
        for rr in reals:
            for ii in imags:
                c = complex(rr, ii)
                if c == v:
                    out.append(c)
        if im == 0.0:
            for rr in reals:
                f = float(rr)
                if f == v:
                    out.append(f)
            if r.is_integer():
                iv = int(r)
                if iv == v:
                    out.append(iv)
                if iv in (0, 1):
                    bv = bool(iv)
                    if bv == v:
                        out.append(bv)
    seen: set[tuple[type, str]] = set()
    uniq: list[Any] = []
    for x in out:
        k = (type(x), repr(x))
        if k not in seen:
            seen.add(k)
            uniq.append(x)
    return tuple(uniq)


def _has_numeric_twin_risk(p: Param) -> bool:
    """Whether ``p.choices`` admits numeric twins rendering differently."""
    if not p.choices:
        return False
    for c in p.choices:
        if isinstance(c, (float, complex)):
            return True
        if type(c) is int and p.type is not int:
            return True
        if isinstance(c, enum.Enum) and isinstance(c, (float, complex)):
            return True
    return False


def _is_int_domain(p: Param, info: _spec.Spec) -> int | None:
    """Base in {2, 8, 10, 16} when Python accepts only int/bool/IntEnum here."""
    if info.type in _BASE_OF_TYPE:
        return _BASE_OF_TYPE[info.type]
    if info.type is None and p.type is int and info.precision is None and not info.z:
        return 10
    return None


def check_value_to_text_congruence(
    p: Param, site: RenderSite
) -> tuple[bool, frozenset[str], str]:
    """Decide whether ``ea[p.name] == eb[p.name]`` implies equal text at ``site``.

    Returns ``(is_congruent, required_assumptions, reason)``.

    This is the exact soundness gate that fixes PR #165's refutation of
    ``Functional``/``Implies``: ``ValEq(n)`` may transfer ``TextEq(n, site)``
    ONLY when this function returns ``True``.
    """
    if site.static_spec is None:
        return False, frozenset(), "dynamic format spec"
    spec = site.static_spec
    conv = site.conversion
    builtin = frozenset({ASSUMPTION_BUILTIN})

    # bool is final (cannot be subclassed) and True != False.
    if p.type is bool:
        if conv in (None, "s", "r", "a"):
            if conv is None and spec:
                info = _spec.parse_spec(spec)
                if info is None or info.type == "n":
                    return False, frozenset(), "locale or unparseable spec"
            return True, builtin, "bool is final with distinct values"

    # Segment role: renders os.fspath(str/PathLike) or format(v, "").
    if site.role == "segment":
        if p.type is str:
            return True, builtin, "str/StrEnum segment text matches =="
        if p.choices is not None and not _has_numeric_twin_risk(p):
            if all(type(c) is str or isinstance(c, enum.StrEnum) for c in p.choices):
                return True, builtin, "str/StrEnum choices segment text"
            if isinstance(p.type, enum.EnumType) and not issubclass(
                p.type, (int, float, complex, str)
            ):
                if all(isinstance(c, p.type) for c in p.choices):
                    return True, builtin, "plain Enum choices"
        return False, frozenset(), "segment role admits unequal texts for =="

    # Text role with conversion.
    if conv in ("r", "a"):
        # repr(1) != repr(1.0) != repr(True); repr(StrEnum) != repr(str).
        return False, frozenset(), f"conversion !{conv} distinguishes equal subclasses"
    if conv == "s":
        if spec == "" and p.type is str:
            return True, builtin, "str/StrEnum under !s and empty spec"
        return False, frozenset(), "conversion !s with non-empty spec or non-str type"

    # Text role, conv is None.
    if spec == "":
        if p.type is str:
            return True, builtin, "str/StrEnum under empty spec"
        if p.choices is not None and not _has_numeric_twin_risk(p):
            if all(type(c) is str or isinstance(c, enum.StrEnum) for c in p.choices):
                return True, builtin, "str/StrEnum choices under empty spec"
            if (
                isinstance(p.type, enum.EnumType)
                and not issubclass(p.type, (int, float, complex, str))
                and all(isinstance(c, p.type) for c in p.choices)
            ):
                return True, builtin, "plain Enum choices under empty spec"
        # Note: untyped Param, type=int (1 vs True!), type=float (0.0 vs -0.0!),
        # and type=complex (1+0j vs 1-0j!) are ALL intentionally rejected here.
        return (
            False,
            frozenset(),
            f"empty spec with type={p.type!r} admits equal values rendering apart",
        )

    # Non-empty static spec, conv is None.
    info = _spec.parse_spec(spec)
    if info is None:
        return False, frozenset(), "unparseable format spec"
    if info.type == "n":
        return False, frozenset(), "locale-dependent 'n' presentation type"
    if info.precision is not None or info.z:
        return False, frozenset(), "precision/z spec (float/truncation)"
    base = _is_int_domain(p, info)
    if base is not None:
        # Check int/bool/IntEnum agreement: for standard int specs in {b,d,o,x,X}
        # (and non-empty specs with type=int), format(1, spec) == format(True, spec).
        # Refuse 'c' (non-numeric char) and float presentation types.
        if info.type in _BASE_OF_TYPE or (
            info.type is None and p.type is int and spec != ""
        ):
            return True, builtin, f"int-domain base-{base} spec {spec!r}"
    if p.choices is not None and not _has_numeric_twin_risk(p):
        if all(type(c) is str for c in p.choices):
            # StrEnum subclasses standing for str choices may format differently
            # under non-empty specs; do not treat as congruent without exact type.
            return (
                False,
                frozenset(),
                "str choices with non-empty spec may admit StrEnum subclass",
            )
    return False, frozenset(), f"spec {spec!r} with type={p.type!r} not congruent"


# -- decoder equivalence keys -------------------------------------------------

DecoderKey = tuple[Any, ...]


def _int_decoder_key(f: Field) -> DecoderKey | None:
    if not isinstance(f.source, Param) or f.conversion is not None:
        return None
    if f.static_spec is None:
        return None
    p = f.source
    spec = f.static_spec
    if spec == "":
        return ("int", 10) if p.type is int else None
    info = _spec.parse_spec(spec)
    if info is None or info.precision is not None or info.z:
        return None
    base = _is_int_domain(p, info)
    if base is None:
        return None
    fill, align = info.padding(numeric=True)
    if info.width is None or fill == " " or (fill == "0" and align == "="):
        return ("int", base)
    digits = _DIGITS_OF_BASE[base]
    forbidden = set(digits) | {"-", "+", " ", "#", "_", ","}
    if info.alt:
        forbidden |= set(_PREFIX_CHARS_OF_BASE.get(base, ""))
    if fill not in forbidden:
        return (
            "int-custom",
            base,
            fill,
            align,
            info.width,
            info.sign,
            info.alt,
            info.grouping,
        )
    return None


def _decoder(f: Any) -> DecoderKey | None:
    if not isinstance(f, Field) or not isinstance(f.source, Param):
        return None
    if f.static_spec is None:
        return None
    ik = _int_decoder_key(f)
    if ik is not None:
        return ik
    site = site_of(f)
    if site.is_plain:
        return ("plain",)
    return ("format", f.conversion, f.static_spec)


def _words(f: Field) -> dict[Any, str] | None:
    p = f.source
    assert isinstance(p, Param)
    if not p.choices or f.conversion is not None or f.static_spec is None:
        return None
    if _has_numeric_twin_risk(p):
        return None
    spec = f.static_spec
    info = _spec.parse_spec(spec)
    strings = all(type(c) is str or isinstance(c, enum.StrEnum) for c in p.choices)
    if strings and any(isinstance(c, enum.StrEnum) for c in p.choices) and spec != "":
        strings = False
    bools = p.type is bool and all(type(c) is bool for c in p.choices)
    ints_by_type = (
        p.type is int
        and bool(spec)
        and all(type(c) is int or isinstance(c, enum.IntEnum) for c in p.choices)
    )
    ints_by_spec = (
        info is not None
        and info.type in _BASE_OF_TYPE
        and all(
            type(c) is int or type(c) is bool or isinstance(c, enum.IntEnum)
            for c in p.choices
        )
    )
    plain_enums = (
        isinstance(p.type, enum.EnumType)
        and not issubclass(p.type, (int, float, complex, str))
        and all(isinstance(c, p.type) for c in p.choices)
    )
    if not (strings or bools or ints_by_type or ints_by_spec or plain_enums):
        return None
    out: dict[Any, str] = {}
    for c in p.choices:
        try:
            out[c] = str.__str__(format(c, spec))
        except TypeError, ValueError, ArithmeticError:
            pass
    return out


def _reads_back(f: Field) -> tuple[bool, bool, bool]:
    """Return ``(not_differ, val_eq, ident_eq)`` settled by equal text at ``f``."""
    if not isinstance(f.source, Param):
        return False, False, False
    p = f.source
    dec = _decoder(f)
    if dec is None:
        return False, False, False
    if dec[0] in ("int", "int-custom"):
        # Equal decoded int implies v == w (ValEq) and not differ; does NOT
        # imply IdentEq because 1 and True both format to "0001".
        return True, True, False
    if dec == ("plain",):
        # Text is str(v) => not differ!
        # ValEq holds for exact single types without cross-type str collisions.
        val_eq = p.type in (str, bool, int)
        # IdentEq holds only for bool (final, no subclass with same str).
        ident_eq = p.type is bool
        return True, val_eq, ident_eq
    words = _words(f)
    if words is not None and len(set(words.values())) == len(words):
        ident = p.type is bool or (
            isinstance(p.type, enum.EnumType)
            and not issubclass(p.type, (int, float, complex, str))
        )
        return True, True, ident
    return False, False, False


def _canonical_choices_injective(p: Param) -> bool:
    if not p.choices:
        return False
    if not all(type(c) is str or isinstance(c, enum.StrEnum) for c in p.choices):
        return False
    try:
        canons = [str(PurePosixPath(str.__str__(c))) for c in p.choices]
    except TypeError, ValueError:
        return False
    return len(set(canons)) == len(canons)


def _int_language(info: _spec.Spec, base: int) -> L.NFA:
    digits = _DIGITS_OF_BASE[base]
    digit_chars = digits + (info.grouping or "")
    body = L.plus(L.word([L.chars(digit_chars)]))
    if info.sign == "+":
        sign = L.union(L.text("+"), L.text("-"))
    elif info.sign == " ":
        sign = L.union(L.text(" "), L.text("-"))
    else:
        sign = L.union(L.text(""), L.text("-"))
    if info.alt and base in _PREFIX_CHARS_OF_BASE:
        pc = "0x" if info.type == "x" else "0X" if info.type == "X" else f"0{info.type}"
        prefix = L.text(pc)
    else:
        prefix = L.text("")
    if info.width is None:
        return L.concat(sign, prefix, body)
    fill, align = info.padding(numeric=True)
    pad = L.star(L.word([L.chars(fill)]))
    if align == "<":
        return L.concat(sign, prefix, body, pad)
    if align == ">":
        return L.concat(pad, sign, prefix, body)
    if align == "^":
        return L.concat(pad, sign, prefix, body, pad)
    if info.grouping and fill == "0":
        mid = L.star(L.word([L.chars("0" + info.grouping)]))
        return L.concat(sign, prefix, mid, body)
    return L.concat(sign, prefix, pad, body)


def _field_language(f: Field, *, dot_only: bool = False) -> L.NFA:
    if dot_only:
        return _DOTS
    if not isinstance(f.source, Param):
        return _ANY
    p = f.source
    dec = _decoder(f)
    if dec is None:
        return _ANY
    words = _words(f)
    if words is not None:
        return L.union(*(L.text(t) for t in words.values())) if words else L.empty()
    if p.type is bool and f.conversion is None and f.static_spec == "":
        return _BOOLS
    if dec == ("plain",):
        if p.type is int and f.conversion is None:
            return L.union(_INT, _BOOLS)
        return _ANY
    if dec[0] in ("int", "int-custom"):
        if not f.static_spec:
            return L.union(_INT, _BOOLS)
        info = _spec.parse_spec(f.static_spec)
        if info is not None:
            base = _is_int_domain(p, info)
            if base is not None:
                return _int_language(info, base)
    return _ANY


# -- provenance-tracked congruence-gated closure ------------------------------


@dataclass
class _Clause:
    constraint: AtomicFormula
    prov: frozenset[str]


@dataclass
class _Closure:
    """Monotone constraint closure with strict sort/equality separation and provenance.

    Separates:
    - ``ident_eq``: identical type, value, and repr (top-level ``Same``).
    - ``val_eq``: Python ``ea[n] == eb[n]`` (``ValEq`` / ``Functional`` / ``Same`` in ``Implies``).
    - ``text_eq``: ``render(ea[n], site) == render(eb[n], site)`` at a specific ``RenderSite``.
    - ``canon_eq``: ``PurePosixPath(os.fspath(ea[n])) == PurePosixPath(os.fspath(eb[n]))``.
    - ``not_differ``: ``ea[n] == eb[n] or str(ea[n]) == str(eb[n])``.
    - ``not_differ_canon``: ``not differ_canonical(ea[n], eb[n])``.

    ``val_eq`` transfers to ``text_eq`` ONLY when gated by
    ``check_value_to_text_congruence(param, site)``.
    """

    shared: frozenset[str]
    params_a: Mapping[str, Param]
    params_b: Mapping[str, Param]
    ident_eq: dict[str, frozenset[str]] = field(default_factory=dict)
    val_eq: dict[str, frozenset[str]] = field(default_factory=dict)
    text_eq: dict[tuple[str, RenderSite], frozenset[str]] = field(default_factory=dict)
    canon_eq: dict[str, frozenset[str]] = field(default_factory=dict)
    not_differ: dict[str, frozenset[str]] = field(default_factory=dict)
    not_differ_canon: dict[str, frozenset[str]] = field(default_factory=dict)
    differs: list[tuple[frozenset[str], frozenset[str]]] = field(default_factory=list)
    differs_canon: list[tuple[frozenset[str], frozenset[str]]] = field(
        default_factory=list
    )
    not_val_eq: dict[frozenset[str], frozenset[str]] = field(default_factory=dict)
    not_ident_eq: dict[frozenset[str], frozenset[str]] = field(default_factory=dict)
    not_canon_eq: dict[frozenset[str], frozenset[str]] = field(default_factory=dict)
    not_text_eq: dict[tuple[str, RenderSite], frozenset[str]] = field(
        default_factory=dict
    )
    implications: list[tuple[Implies, frozenset[str]]] = field(default_factory=list)
    contradiction_prov: frozenset[str] | None = None
    # Mutation knob for deterministic testing ONLY.
    _unsafe_val_eq_cancels_text: bool = False

    def copy(self) -> _Closure:
        return _Closure(
            shared=self.shared,
            params_a=self.params_a,
            params_b=self.params_b,
            ident_eq=dict(self.ident_eq),
            val_eq=dict(self.val_eq),
            text_eq=dict(self.text_eq),
            canon_eq=dict(self.canon_eq),
            not_differ=dict(self.not_differ),
            not_differ_canon=dict(self.not_differ_canon),
            differs=list(self.differs),
            differs_canon=list(self.differs_canon),
            not_val_eq=dict(self.not_val_eq),
            not_ident_eq=dict(self.not_ident_eq),
            not_canon_eq=dict(self.not_canon_eq),
            not_text_eq=dict(self.not_text_eq),
            implications=list(self.implications),
            contradiction_prov=self.contradiction_prov,
            _unsafe_val_eq_cancels_text=self._unsafe_val_eq_cancels_text,
        )

    @staticmethod
    def _record(store: dict[Any, frozenset[str]], key: Any, prov: frozenset[str]) -> bool:
        old = store.get(key)
        if old is None:
            store[key] = prov
            return True
        # Prefer smaller assumption sets if strictly better.
        if prov < old:
            store[key] = prov
            return True
        return False

    def _add_ident(self, name: str, prov: frozenset[str]) -> bool:
        changed = self._record(self.ident_eq, name, prov)
        changed |= self._add_val(name, prov)
        changed |= self._add_canon(name, prov)
        return changed

    def _add_val(self, name: str, prov: frozenset[str]) -> bool:
        changed = self._record(self.val_eq, name, prov)
        # v == w => not (v != w and str(v) != str(w)) unconditionally.
        changed |= self._add_not_differ(name, prov)
        return changed

    def _add_text(
        self, name: str, site: RenderSite, prov: frozenset[str]
    ) -> bool:
        changed = self._record(self.text_eq, (name, site), prov)
        if site.is_plain:
            changed |= self._add_not_differ(name, prov)
        return changed

    def _add_canon(self, name: str, prov: frozenset[str]) -> bool:
        changed = self._record(self.canon_eq, name, prov)
        changed |= self._add_not_differ_canon(name, prov)
        return changed

    def _add_not_differ(self, name: str, prov: frozenset[str]) -> bool:
        changed = self._record(self.not_differ, name, prov)
        changed |= self._add_not_differ_canon(name, prov | {ASSUMPTION_BUILTIN})
        return changed

    def _add_not_differ_canon(self, name: str, prov: frozenset[str]) -> bool:
        return self._record(self.not_differ_canon, name, prov)

    def _set_contradiction(self, prov: frozenset[str]) -> None:
        if self.contradiction_prov is None or prov < self.contradiction_prov:
            self.contradiction_prov = prov

    def _assert_atomic(
        self, c: AtomicFormula, prov: frozenset[str], *, top_level: bool = False
    ) -> bool:
        changed = False
        if isinstance(c, IdentEq):
            for n in c.names:
                changed |= self._add_ident(n, prov)
        elif isinstance(c, Same):
            for n in c.names:
                if top_level:
                    changed |= self._add_ident(n, prov)
                else:
                    # Sound PR #165 fix: Same inside Implies means ValEq!
                    changed |= self._add_val(n, prov)
        elif isinstance(c, ValEq):
            for n in c.names:
                changed |= self._add_val(n, prov)
        elif isinstance(c, TextEq):
            changed |= self._add_text(c.name, c.site, prov)
        elif isinstance(c, CanonEq):
            for n in c.names:
                changed |= self._add_canon(n, prov)
        elif isinstance(c, Differ):
            pair = (c.names, prov)
            if pair not in self.differs:
                self.differs.append(pair)
                changed = True
        else:
            pair = (c.names, prov)
            if pair not in self.differs_canon:
                self.differs_canon.append(pair)
                changed = True
        return changed

    def _refute_atomic(self, c: AtomicFormula, prov: frozenset[str]) -> bool:
        changed = False
        if isinstance(c, IdentEq):
            changed |= self._record(self.not_ident_eq, c.names, prov)
        elif isinstance(c, (Same, ValEq)):
            changed |= self._record(self.not_val_eq, c.names, prov)
        elif isinstance(c, TextEq):
            changed |= self._record(self.not_text_eq, (c.name, c.site), prov)
        elif isinstance(c, CanonEq):
            changed |= self._record(self.not_canon_eq, c.names, prov)
        elif isinstance(c, Differ):
            for n in c.names:
                changed |= self._add_not_differ(n, prov)
        else:
            for n in c.names:
                changed |= self._add_not_differ_canon(n, prov)
        return changed

    def _known_true(self, c: AtomicFormula) -> frozenset[str] | None:
        if isinstance(c, IdentEq):
            if c.names <= self.ident_eq.keys():
                return frozenset().union(*(self.ident_eq[n] for n in c.names))
            return None
        if isinstance(c, (Same, ValEq)):
            if c.names <= self.val_eq.keys():
                return frozenset().union(*(self.val_eq[n] for n in c.names))
            return None
        if isinstance(c, TextEq):
            return self.text_eq.get((c.name, c.site))
        if isinstance(c, CanonEq):
            if c.names <= self.canon_eq.keys():
                return frozenset().union(*(self.canon_eq[n] for n in c.names))
            return None
        if isinstance(c, Differ):
            best: frozenset[str] | None = None
            for d, dp in self.differs:
                if d <= c.names:
                    if best is None or len(dp) < len(best):
                        best = dp
            return best
        best = None
        for d, dp in self.differs_canon:
            if d <= c.names:
                if best is None or len(dp) < len(best):
                    best = dp
        return best

    def _known_false(self, c: AtomicFormula) -> frozenset[str] | None:
        if isinstance(c, IdentEq):
            best: frozenset[str] | None = None
            for s, sp in self.not_ident_eq.items():
                if s <= c.names and (best is None or len(sp) < len(best)):
                    best = sp
            for s, sp in self.not_val_eq.items():
                if s <= c.names and (best is None or len(sp) < len(best)):
                    best = sp
            for d, dp in self.differs:
                if d <= c.names and (best is None or len(dp) < len(best)):
                    best = dp
            for d, dp in self.differs_canon:
                if d <= c.names and (best is None or len(dp) < len(best)):
                    best = dp
            return best
        if isinstance(c, (Same, ValEq)):
            best = None
            for s, sp in self.not_val_eq.items():
                if s <= c.names and (best is None or len(sp) < len(best)):
                    best = sp
            for d, dp in self.differs:
                if d <= c.names and (best is None or len(dp) < len(best)):
                    best = dp
            for d, dp in self.differs_canon:
                if d <= c.names and (best is None or len(dp) < len(best)):
                    best = dp
            return best
        if isinstance(c, TextEq):
            return self.not_text_eq.get((c.name, c.site))
        if isinstance(c, CanonEq):
            best = None
            for s, sp in self.not_canon_eq.items():
                if s <= c.names and (best is None or len(sp) < len(best)):
                    best = sp
            for d, dp in self.differs_canon:
                if d <= c.names and (best is None or len(dp) < len(best)):
                    best = dp
            return best
        if isinstance(c, Differ):
            if c.names <= self.not_differ.keys():
                return frozenset().union(*(self.not_differ[n] for n in c.names))
            return None
        if c.names <= self.not_differ_canon.keys():
            return frozenset().union(*(self.not_differ_canon[n] for n in c.names))
        return None

    def _check_contradictions(self) -> bool:
        for d, dp in self.differs:
            if d <= self.not_differ.keys():
                prov = dp | frozenset().union(*(self.not_differ[n] for n in d))
                self._set_contradiction(prov)
        for d, dp in self.differs_canon:
            if d <= self.not_differ_canon.keys():
                prov = dp | frozenset().union(*(self.not_differ_canon[n] for n in d))
                self._set_contradiction(prov)
        for s, sp in self.not_val_eq.items():
            if s <= self.val_eq.keys():
                prov = sp | frozenset().union(*(self.val_eq[n] for n in s))
                self._set_contradiction(prov)
        for s, sp in self.not_ident_eq.items():
            if s <= self.ident_eq.keys():
                prov = sp | frozenset().union(*(self.ident_eq[n] for n in s))
                self._set_contradiction(prov)
        for s, sp in self.not_canon_eq.items():
            if s <= self.canon_eq.keys():
                prov = sp | frozenset().union(*(self.canon_eq[n] for n in s))
                self._set_contradiction(prov)
        for k, kp in self.not_text_eq.items():
            if k in self.text_eq:
                self._set_contradiction(kp | self.text_eq[k])
        return self.contradiction_prov is not None

    def propagate(self) -> bool:
        ever = False
        while True:
            if self._check_contradictions():
                return True
            changed = False
            # Narrow Differ / DifferCanonical clauses by settled names.
            new_differs: list[tuple[frozenset[str], frozenset[str]]] = []
            for d, dp in self.differs:
                settled = d & self.not_differ.keys()
                left = d - settled
                lprov = dp | frozenset().union(*(self.not_differ[n] for n in settled))
                if not left:
                    self._set_contradiction(lprov)
                    return True
                item = (left, lprov)
                if item not in new_differs:
                    new_differs.append(item)
                if left != d:
                    changed = True
            self.differs = new_differs

            new_canon: list[tuple[frozenset[str], frozenset[str]]] = []
            for d, dp in self.differs_canon:
                settled = d & self.not_differ_canon.keys()
                left = d - settled
                lprov = dp | frozenset().union(
                    *(self.not_differ_canon[n] for n in settled)
                )
                if not left:
                    self._set_contradiction(lprov)
                    return True
                item = (left, lprov)
                if item not in new_canon:
                    new_canon.append(item)
                if left != d:
                    changed = True
            self.differs_canon = new_canon

            # Modus ponens and modus tollens across active implications.
            for imp, rprov in self.implications:
                p_true = self._known_true(imp.premise)
                if p_true is not None:
                    changed |= self._assert_atomic(
                        imp.conclusion, p_true | rprov, top_level=False
                    )
                c_false = self._known_false(imp.conclusion)
                if c_false is not None:
                    changed |= self._refute_atomic(imp.premise, c_false | rprov)
            if not changed:
                break
            ever = True
        return ever

    def can_cancel_field(self, x: Field, y: Field) -> frozenset[str] | None:
        """Provenance if ``x`` and ``y`` provably render identical text, else None.

        This is the exact value-to-text congruence gate fixing PR #165.
        """
        if not isinstance(x.source, Param) or not isinstance(y.source, Param):
            return None
        if x.source.name != y.source.name:
            return None
        sx, sy = site_of(x), site_of(y)
        if x.conversion != y.conversion or x.static_spec != y.static_spec:
            if not (sx.is_plain and sy.is_plain):
                return None
        n = x.source.name
        # 1. Explicit IdentEq (top-level Same): same object+type+repr.
        if n in self.ident_eq and x.source == y.source:
            prov = self.ident_eq[n]
            if sx.is_plain and sy.is_plain:
                return prov | {ASSUMPTION_BUILTIN} if sx != sy else prov
            return prov | {ASSUMPTION_BUILTIN}

        # 2. Direct TextEq observed at this exact RenderSite.
        if (n, sx) in self.text_eq and sx == sy and x.source == y.source:
            return self.text_eq[(n, sx)]
        # Cross-site plain equivalence requires builtin_values.
        if (
            sx.is_plain
            and sy.is_plain
            and x.source == y.source
            and n in self.not_differ
        ):
            # WAIT: Is `not_differ` (`v == w or str(v) == str(w)`) enough to cancel
            # plain `{n}`?!
            # NO!! If `v = 1` and `w = 1.0`, `not_differ` is TRUE (because `1 == 1.0`),
            # yet `format(1, "") == "1" != "1.0" == format(1.0, "")`!
            # Only `str(v) == str(w)` cancels plain `{n}`, NOT `v == w`!
            pass

        # 3. Value-to-text congruence gate for ValEq (fixes PR #165!).
        if n in self.val_eq:
            if self._unsafe_val_eq_cancels_text and x.source == y.source:
                return self.val_eq[n]
            cx, ax, _ = check_value_to_text_congruence(x.source, sx)
            cy, ay, _ = check_value_to_text_congruence(y.source, sy)
            if cx and cy and x.source == y.source:
                return self.val_eq[n] | ax | ay

        # 4. Same integer decoder settled (e.g. from another segment).
        dx, dy = _decoder(x), _decoder(y)
        if (
            dx is not None
            and dx == dy
            and dx[0] in ("int", "int-custom")
            and (n, sx) in self.text_eq
        ):
            return self.text_eq[(n, sx)]
        return None


def _build_closure(
    params_a: Mapping[str, Param],
    params_b: Mapping[str, Param],
    constraints: Sequence[Constraint],
    *,
    include_assumes: bool,
    unsafe_val_eq_cancels_text: bool = False,
) -> tuple[frozenset[str], _Closure]:
    shared = frozenset(
        n
        for c in constraints
        if isinstance(c, (Same, IdentEq))
        for n in c.names
    )
    cl = _Closure(
        shared=shared,
        params_a=params_a,
        params_b=params_b,
        _unsafe_val_eq_cancels_text=unsafe_val_eq_cancels_text,
    )
    for c in constraints:
        if isinstance(c, Assume):
            if not include_assumes:
                continue
            prov = frozenset({c.tag})
            inner = c.formula
        else:
            prov = frozenset()
            inner = c
        if isinstance(inner, Implies):
            cl.implications.append((inner, prov))
        else:
            cl._assert_atomic(inner, prov, top_level=not isinstance(c, Assume))
    cl.propagate()
    return shared, cl


# -- alignment & key-reading solver -------------------------------------------


def _heads_canon_equal(h1: Any, h2: Any, cl: _Closure) -> frozenset[str] | None:
    if isinstance(h1, Root) and isinstance(h2, Root):
        return frozenset() if h1 == h2 else None
    if h1 is _Rel and h2 is _Rel:
        return frozenset()
    if isinstance(h1, HeadParam) and isinstance(h2, HeadParam):
        if h1.param.name == h2.param.name and h1.param == h2.param:
            n = h1.param.name
            if n in cl.canon_eq:
                return cl.canon_eq[n]
            if n in cl.ident_eq:
                return cl.ident_eq[n]
    return None


def _prefix_aligned(
    a: PathExpr, b: PathExpr, cl: _Closure
) -> tuple[list[tuple[Seg, Seg]], frozenset[str]]:
    out: list[tuple[Seg, Seg]] = []
    hprov = _heads_canon_equal(a.head, b.head, cl)
    if hprov is None:
        return out, frozenset()
    prov = hprov
    for x, y in zip(a.parts, b.parts, strict=False):
        if isinstance(x, Seg) and isinstance(y, Seg):
            out.append((x, y))
        elif (
            isinstance(x, Splice)
            and isinstance(y, Splice)
            and x.param.name == y.param.name
            and x.param == y.param
            and x.param.name in cl.canon_eq
        ):
            prov = prov | cl.canon_eq[x.param.name]
        else:
            break
    return out, prov


def _aligned(
    a: PathExpr, b: PathExpr, cl: _Closure
) -> tuple[list[tuple[Seg, Seg]], frozenset[str]]:
    out: dict[tuple[int, int], tuple[Seg, Seg]] = {}
    n, m = len(a.parts), len(b.parts)
    for k in range(1, min(n, m) + 1):
        x, y = a.parts[-k], b.parts[-k]
        if not (isinstance(x, Seg) and isinstance(y, Seg)):
            break
        out[n - k, m - k] = (x, y)
    pref, prov = _prefix_aligned(a, b, cl)
    for k, pair in enumerate(pref):
        out[k, k] = pair
    return list(out.values()), prov


def _single_splice_key(
    a: PathExpr, b: PathExpr, cl: _Closure
) -> tuple[str, frozenset[str]] | None:
    hprov = _heads_canon_equal(a.head, b.head, cl)
    if hprov is None:
        return None
    sa = [i for i, p in enumerate(a.parts) if not isinstance(p, Seg)]
    sb = [i for i, p in enumerate(b.parts) if not isinstance(p, Seg)]
    if len(sa) != 1 or len(sb) != 1:
        return None
    ia, ib = sa[0], sb[0]
    pa, pb = a.parts[ia], b.parts[ib]
    if not (isinstance(pa, Splice) and isinstance(pb, Splice)):
        return None
    if pa.param.name != pb.param.name:
        return None
    if ia == ib and (len(a.parts) - ia) == (len(b.parts) - ib):
        return pa.param.name, hprov
    return None


def _head_param_key(a: PathExpr, b: PathExpr) -> tuple[str, Param, Param] | None:
    if not (isinstance(a.head, HeadParam) and isinstance(b.head, HeadParam)):
        return None
    if a.head.param.name != b.head.param.name:
        return None
    if not all(isinstance(p, Seg) for p in (*a.parts, *b.parts)):
        return None
    if len(a.parts) != len(b.parts):
        return None
    return a.head.param.name, a.head.param, b.head.param


def _both(
    s: list[Any],
    t: list[Any],
    dot_a: frozenset[str],
    dot_b: frozenset[str],
) -> L.NFA:
    def side(name: str, toks: list[Any], dots: frozenset[str]) -> L.NFA:
        parts = [
            L.text(x)
            if isinstance(x, str)
            else L.tag(
                _field_language(
                    x,
                    dot_only=isinstance(x.source, Param) and x.source.name in dots,
                ),
                (name, i),
            )
            for i, x in enumerate(toks)
        ]
        return L.compact(L.concat(*parts))

    return L.product(side("a", s, dot_a), side("b", t, dot_b))


def _apart_word(
    n: L.NFA, u: tuple[str, int], v: tuple[str, int]
) -> list[tuple[L.Label | None, tuple[L.Effect, ...]]] | None:
    start: tuple[int, bool] = (n.start, False)
    prev: dict[tuple[int, bool], Any] = {start: None}
    todo: deque[tuple[int, bool]] = deque([start])
    while todo:
        at = todo.popleft()
        s, bad = at
        if bad and s in n.finals:
            out = []
            while prev[at] is not None:
                at, step = prev[at]
                out.append(step)
            return out[::-1]
        for lab, t, fx in n.edges[s]:
            uses = {use for use, _ in fx}
            to = (t, bad or (lab is not None and (u in uses) != (v in uses)))
            if to not in prev:
                prev[to] = (at, (lab, fx))
                todo.append(to)
    return None


class _Keys:
    """Congruence-gated key-reading & constraint-closure solver."""

    def __init__(
        self,
        a: PathExpr,
        b: PathExpr,
        closure: _Closure,
        *,
        prefix_only: bool = False,
        dot_fields_a: frozenset[str] = frozenset(),
        dot_fields_b: frozenset[str] = frozenset(),
    ) -> None:
        self.a = a
        self.b = b
        self.closure = closure.copy()
        self.prefix_only = prefix_only
        self.dot_fields_a = dot_fields_a
        self.dot_fields_b = dot_fields_b
        self.empty_prov: frozenset[str] | None = None
        self._run()

    def _pairs(self) -> tuple[list[tuple[Seg, Seg]], frozenset[str]]:
        if self.prefix_only:
            return _prefix_aligned(self.a, self.b, self.closure)
        return _aligned(self.a, self.b, self.closure)

    def _run(self) -> None:
        if not self.prefix_only:
            sk = _single_splice_key(self.a, self.b, self.closure)
            if sk is not None:
                name, hprov = sk
                self.closure._add_canon(name, hprov | {ASSUMPTION_BUILTIN})
                pa, pb = self.a.params.get(name), self.b.params.get(name)
                if (
                    pa is not None
                    and pb is not None
                    and pa == pb
                    and _canonical_choices_injective(pa)
                ):
                    self.closure._add_val(name, hprov | {ASSUMPTION_BUILTIN})
            hp = _head_param_key(self.a, self.b)
            if hp is not None:
                name, pa, pb = hp
                self.closure._add_canon(name, frozenset({ASSUMPTION_BUILTIN}))
                if pa == pb and _canonical_choices_injective(pa):
                    self.closure._add_val(name, frozenset({ASSUMPTION_BUILTIN}))
            self.closure.propagate()
        while self._pass():
            self.closure.propagate()
            if self.closure.contradiction_prov is not None:
                break

    def settle(self) -> frozenset[str] | None:
        """Return assumption provenance if proved empty/contradictory, else None."""
        if self.empty_prov is not None:
            return self.empty_prov
        self.closure.propagate()
        return self.closure.contradiction_prov

    def rest(self, x: Seg, y: Seg) -> tuple[list[Any], list[Any], frozenset[str]]:
        s, t = _tokens(x), _tokens(y)
        prov: set[str] = set()
        while s and t:
            p = self._alike(s[0], t[0])
            if p is None:
                break
            prov |= p
            s, t = s[1:], t[1:]
        while s and t:
            p = self._alike(s[-1], t[-1])
            if p is None:
                break
            prov |= p
            s, t = s[:-1], t[:-1]
        return s, t, frozenset(prov)

    def _alike(self, x: Any, y: Any) -> frozenset[str] | None:
        if isinstance(x, str) or isinstance(y, str):
            return frozenset() if x == y else None
        return self.closure.can_cancel_field(x, y)

    def _pass(self) -> bool:
        changed = False
        pairs, align_prov = self._pairs()
        for x, y in pairs:
            s, t, rprov = self.rest(x, y)
            base_prov = align_prov | rprov | {ASSUMPTION_BUILTIN}
            both = _both(s, t, self.dot_fields_a, self.dot_fields_b)
            if L.path(both) is None:
                # Pure literal mismatch needs zero builtin assumptions!
                if not any(isinstance(tok, Field) for tok in (*s, *t)):
                    self.empty_prov = rprov
                else:
                    self.empty_prov = base_prov
                return False
            for i, f in enumerate(s):
                if not isinstance(f, Field) or not isinstance(f.source, Param):
                    continue
                df = _decoder(f)
                if df is None:
                    continue
                sf = site_of(f)
                for j, g in enumerate(t):
                    if not isinstance(g, Field) or not isinstance(g.source, Param):
                        continue
                    if f.source.name != g.source.name:
                        continue
                    dg = _decoder(g)
                    if dg is None or df != dg:
                        continue
                    if _apart_word(both, ("a", i), ("b", j)) is None:
                        sg = site_of(g)
                        # Record exact TextEq at matched site (if same spec/conv).
                        if (
                            f.conversion == g.conversion
                            and f.static_spec == g.static_spec
                        ):
                            changed |= self.closure._add_text(
                                f.source.name, sf, base_prov
                            )
                            if sf != sg:
                                changed |= self.closure._add_text(
                                    f.source.name, sg, base_prov
                                )
                        elif sf.is_plain and sg.is_plain:
                            changed |= self.closure._add_not_differ(
                                f.source.name, base_prov
                            )
                        if f.source == g.source or (
                            df[0] in ("int", "int-custom")
                            and dg[0] in ("int", "int-custom")
                        ):
                            nd, vq, idq = _reads_back(f)
                            nd2, vq2, idq2 = _reads_back(g)
                            if nd and nd2:
                                changed |= self.closure._add_not_differ(
                                    f.source.name, base_prov
                                )
                            if vq and vq2:
                                changed |= self.closure._add_val(
                                    f.source.name, base_prov
                                )
                            if idq and idq2 and f.source == g.source:
                                changed |= self.closure._add_ident(
                                    f.source.name, base_prov
                                )
        return changed


# -- deferred op case expansion (inheriting PR #164 safety) -------------------


@dataclass(frozen=True)
class _Case:
    expr: PathExpr
    tags: frozenset[Any] = frozenset()
    dot_fields: frozenset[str] = frozenset()


def _dot_whole_fields(before: Any) -> frozenset[str]:
    names: set[str] = set()
    for tok in _tokens(before):
        if isinstance(tok, Field) and isinstance(tok.source, Param):
            names.add(tok.source.name)
    return frozenset(names)


def _expand_cases(e: PathExpr, memo: Memo, *, max_cases: int = 16) -> list[_Case]:
    head, parts = e.head, list(e.parts)
    if isinstance(head, Deferred) and head.op in _NAME_OPS:
        raw = _tagged_cases(e, memo)
        if raw:
            out: list[_Case] = []
            for tag, tc_expr in raw[:max_cases]:
                tags = frozenset({tag}) if tag is not None else frozenset()
                sub_expr = PathExpr(tc_expr.head, tc_expr.parts)
                out.append(_Case(sub_expr, tags, frozenset()))
            return out
    # Check trailing Deferred name op embedded in parts.
    if parts and isinstance(parts[-1], Deferred) and parts[-1].op in _NAME_OPS:
        d = parts[-1]
        if d.op in ("with_suffix", "with_stem"):
            raw = _tagged_cases(e, memo)
            if raw:
                out = []
                for tag, tc_expr in raw[:max_cases]:
                    tags = frozenset({tag}) if tag is not None else frozenset()
                    out.append(_Case(tc_expr, tags, frozenset()))
                return out
    return [_Case(e)]


def _cases_compatible(c1: _Case, c2: _Case, ident_eq: Mapping[str, Any]) -> bool:
    for t1 in c1.tags:
        for t2 in c2.tags:
            if (
                isinstance(t1, tuple)
                and isinstance(t2, tuple)
                and len(t1) >= 2
                and len(t2) >= 2
                and t1[0] == t2[0]
                and t1[1] != t2[1]
            ):
                base_params = t1[2] if len(t1) >= 3 else frozenset()
                if isinstance(base_params, frozenset) and base_params <= ident_eq.keys():
                    return False
    return True


def _split_subpath_cases(e: PathExpr) -> list[tuple[PathExpr, str]]:
    """If ``e`` is ``parent(base / SubPath)``, expose longer/shorter cases."""
    head = e.head
    if isinstance(head, Deferred) and head.op == "parent":
        inner = head.args[0]
        if isinstance(inner, PathExpr) and _split_base(inner) is not None:
            return _split_alike(inner)
    return []


# -- witness synthesis & verification -----------------------------------------

_INTS = (1, 2, 0, 10, 11, 16, 100, -1, 1000)
_STRS = (
    "a",
    "b",
    "x",
    ".0x",
    "a-b",
    "a_b",
    "a.b",
    "1",
    "2",
    " ",
    "a ",
    " 1",
    "...",
    "....csv",
    ".",
)
_SUBPATHS = (".", "a", "b", "a/b", "a//b", "a/./b")
_TWINS: tuple[tuple[Any, Any], ...] = (
    (1, 1.0),
    (1, True),
    (0, False),
    (0, 0.0),
    (0.0, -0.0),
    (complex(1, 0.0), complex(1, -0.0)),
    (complex(0.0, 0.0), complex(0.0, -0.0)),
)


def _pool(p: Param) -> tuple[Any, ...]:
    if p.choices is not None:
        return tuple(sorted(p.choices, key=repr))
    if p.type is bool:
        return (False, True)
    if p.type is int:
        return _INTS
    if p.type is float:
        return (0.0, -0.0, 1.0, 1.01, 1.02, 2.0)
    if p.type is complex:
        return (complex(1, 0.0), complex(1, -0.0), complex(0.0, 0.0))
    if p.kind in (ParamKind.SUBPATH,):
        return _SUBPATHS
    return _STRS


def _verify_witness(
    a: PathExpr,
    b: PathExpr,
    how: How,
    ea: dict[str, Any],
    eb: dict[str, Any],
    constraints: Sequence[Constraint],
    shared: frozenset[str],
) -> VerifiedWitness | None:
    """Render both sides through ``wend`` and verify ``how`` and every constraint."""
    for n in shared:
        if n in ea and n in eb:
            if not _ident_equal(ea[n], eb[n]):
                return None
    for c in constraints:
        if not formula_holds(c, ea, eb, top_level=True):
            return None
    try:
        xa = a.render(ea)
        xb = b.render(eb)
    except Exception:
        return None
    if lexically(xa, xb) != how:
        return None
    return VerifiedWitness(
        how=how,
        a_path=xa,
        b_path=xb,
        a_bindings=dict(ea),
        b_bindings=dict(eb),
        verified=True,
    )


def _seg_fields(e: PathExpr) -> list[tuple[Field, int, Seg]]:
    out: list[tuple[Field, int, Seg]] = []
    for p in e.parts:
        if isinstance(p, Seg):
            toks = _tokens(p)
            for idx, tok in enumerate(toks):
                if isinstance(tok, Field) and isinstance(tok.source, Param):
                    out.append((tok, idx, p))
    return out


def _synthesize_twin_witnesses(
    a: PathExpr,
    b: PathExpr,
    how: How,
    base_a: dict[str, Any],
    base_b: dict[str, Any],
    constraints: Sequence[Constraint],
    shared: frozenset[str],
) -> VerifiedWitness | None:
    """Targeted synthesis for PR #165 value-vs-text twin collisions!

    Tries pairs ``(va, vb)`` with ``va == vb`` and ``format(va, spec) != format(vb, spec)``
    (e.g. ``(1, 1.0)``, ``(1, True)``, ``(0.0, -0.0)``, ``(1+0j, 1-0j)``) and
    compensates any adjacent free string field so the concatenated segments match.
    """
    fa = _seg_fields(a)
    fb = _seg_fields(b)
    if not fa or not fb:
        return None
    for f, i, seg_a in fa:
        n = f.source.name
        if n in shared:
            continue
        toks_a = _tokens(seg_a)
        for g, j, seg_b in fb:
            if g.source.name != n:
                continue
            toks_b = _tokens(seg_b)
            sa, sb = site_of(f), site_of(g)
            for va, vb in _TWINS:
                ta = _render_at_site(va, sa)
                tb = _render_at_site(vb, sb)
                if ta is None or tb is None or ta == tb:
                    continue
                # Base attempt without compensation.
                ea, eb = dict(base_a), dict(base_b)
                ea[n], eb[n] = va, vb
                w = _verify_witness(a, b, how, ea, eb, constraints, shared)
                if w is not None:
                    return w
                # Try right-neighbor suffix compensation: ta + ka == tb + kb!
                if (
                    i + 1 < len(toks_a)
                    and j + 1 < len(toks_b)
                    and isinstance(toks_a[i + 1], Field)
                    and isinstance(toks_b[j + 1], Field)
                    and isinstance(toks_a[i + 1].source, Param)
                    and isinstance(toks_b[j + 1].source, Param)
                ):
                    kn_a = toks_a[i + 1].source.name
                    kn_b = toks_b[j + 1].source.name
                    if tb.startswith(ta):
                        diff = tb[len(ta) :]
                        for tail in ("x", "a", ""):
                            ea2, eb2 = dict(ea), dict(eb)
                            ea2[kn_a] = diff + tail
                            eb2[kn_b] = tail
                            w = _verify_witness(a, b, how, ea2, eb2, constraints, shared)
                            if w is not None:
                                return w
                    elif ta.startswith(tb):
                        diff = ta[len(tb) :]
                        for tail in ("x", "a", ""):
                            ea2, eb2 = dict(ea), dict(eb)
                            ea2[kn_a] = tail
                            eb2[kn_b] = diff + tail
                            w = _verify_witness(a, b, how, ea2, eb2, constraints, shared)
                            if w is not None:
                                return w
                # Try left-neighbor prefix compensation: pa + ta == pb + tb!
                if (
                    i - 1 >= 0
                    and j - 1 >= 0
                    and isinstance(toks_a[i - 1], Field)
                    and isinstance(toks_b[j - 1], Field)
                    and isinstance(toks_a[i - 1].source, Param)
                    and isinstance(toks_b[j - 1].source, Param)
                ):
                    pn_a = toks_a[i - 1].source.name
                    pn_b = toks_b[j - 1].source.name
                    if tb.endswith(ta):
                        diff = tb[: len(tb) - len(ta)]
                        for head in ("x", "a", ""):
                            ea2, eb2 = dict(ea), dict(eb)
                            ea2[pn_a] = head + diff
                            eb2[pn_b] = head
                            w = _verify_witness(a, b, how, ea2, eb2, constraints, shared)
                            if w is not None:
                                return w
                    elif ta.endswith(tb):
                        diff = ta[: len(ta) - len(tb)]
                        for head in ("x", "a", ""):
                            ea2, eb2 = dict(ea), dict(eb)
                            ea2[pn_a] = head
                            eb2[pn_b] = head + diff
                            w = _verify_witness(a, b, how, ea2, eb2, constraints, shared)
                            if w is not None:
                                return w
                # Try two-sided swap compensation: (pa=tb, ta, ka="") vs (pb="", tb, kb=ta)
                # renders tb + ta on both sides even for complex (1+0j)/(1-0j) or 1/True!
                if (
                    i - 1 >= 0
                    and i + 1 < len(toks_a)
                    and j - 1 >= 0
                    and j + 1 < len(toks_b)
                    and isinstance(toks_a[i - 1], Field)
                    and isinstance(toks_a[i + 1], Field)
                    and isinstance(toks_b[j - 1], Field)
                    and isinstance(toks_b[j + 1], Field)
                    and isinstance(toks_a[i - 1].source, Param)
                    and isinstance(toks_a[i + 1].source, Param)
                    and isinstance(toks_b[j - 1].source, Param)
                    and isinstance(toks_b[j + 1].source, Param)
                ):
                    pn_a, kn_a = toks_a[i - 1].source.name, toks_a[i + 1].source.name
                    pn_b, kn_b = toks_b[j - 1].source.name, toks_b[j + 1].source.name
                    for pad in ("x", "a"):
                        ea2, eb2 = dict(ea), dict(eb)
                        ea2[pn_a], ea2[kn_a] = pad + tb, pad
                        eb2[pn_b], eb2[kn_b] = pad, ta + pad
                        w = _verify_witness(a, b, how, ea2, eb2, constraints, shared)
                        if w is not None:
                            return w
    return None


def _synthesize_witness(
    a: PathExpr,
    b: PathExpr,
    how: How,
    shared: frozenset[str],
    constraints: Sequence[Constraint],
    hint_a: Mapping[str, Any] | None = None,
    hint_b: Mapping[str, Any] | None = None,
) -> VerifiedWitness | None:
    pa, pb = a.params, b.params
    declared = {**pb, **pa}
    all_names = pa.keys() | pb.keys() | frozenset().union(
        *(_formula_names(c) for c in constraints)
    )
    params = {n: declared.get(n, Param(n)) for n in sorted(all_names)}

    # Infer untyped params used with integer presentation specs (e.g. {day:d}).
    int_formatted: set[str] = set()
    for expr in (a, b):
        for f, _i, _s in _seg_fields(expr):
            if f.conversion is None and f.static_spec:
                info = _spec.parse_spec(f.static_spec)
                if info is not None and info.type in _BASE_OF_TYPE:
                    int_formatted.add(f.source.name)

    def default_env(ps: Mapping[str, Param]) -> dict[str, Any]:
        env: dict[str, Any] = {}
        for n, p in ps.items():
            if p.has_default:
                env[n] = p.default
            elif n in int_formatted and p.choices is None and p.type is None:
                env[n] = 1
            else:
                pool = _pool(p)
                if pool:
                    env[n] = pool[0]
        return env

    base_a = default_env(params)
    base_b = default_env(params)
    if hint_a:
        base_a.update(hint_a)
    if hint_b:
        base_b.update(hint_b)
    for n in shared:
        if n in base_a:
            base_b[n] = base_a[n]

    # 1. Direct hint / default check.
    w = _verify_witness(a, b, how, base_a, base_b, constraints, shared)
    if w is not None:
        return w

    # 2. PR #165 twin compensation synthesis (catches 1 vs 1.0, 1 vs True, 0.0 vs -0.0, complex!).
    w = _synthesize_twin_witnesses(a, b, how, base_a, base_b, constraints, shared)
    if w is not None:
        return w

    # 3. Try varying Differ / DifferCanonical / Implies names cleanly.
    differ_names: list[str] = []
    for c in constraints:
        inner = c.formula if isinstance(c, Assume) else c
        if isinstance(inner, (Differ, DifferCanonical)):
            differ_names.extend(sorted(inner.names - shared))
        elif isinstance(inner, Implies):
            if isinstance(inner.premise, (Differ, DifferCanonical)):
                differ_names.extend(sorted(inner.premise.names - shared))
            if isinstance(inner.conclusion, (Differ, DifferCanonical)):
                differ_names.extend(sorted(inner.conclusion.names - shared))
    differ_names = list(dict.fromkeys(differ_names))
    if differ_names:
        for n in differ_names:
            pool = _pool(params[n])
            for va, vb in itertools.islice(itertools.permutations(pool, 2), 64):
                ea, eb = dict(base_a), dict(base_b)
                ea[n], eb[n] = va, vb
                w = _verify_witness(a, b, how, ea, eb, constraints, shared)
                if w is not None:
                    return w
        if len(differ_names) >= 2:
            # Also try setting all differ names distinct simultaneously.
            pools = [list(_pool(params[n])[:4]) for n in differ_names[:4]]
            for picks in itertools.islice(
                itertools.product(
                    *(itertools.permutations(pl, 2) if len(pl) >= 2 else () for pl in pools)
                ),
                256,
            ):
                ea, eb = dict(base_a), dict(base_b)
                for n, (va, vb) in zip(differ_names[:4], picks, strict=True):
                    ea[n], eb[n] = va, vb
                w = _verify_witness(a, b, how, ea, eb, constraints, shared)
                if w is not None:
                    return w

    # 4. Ask wend.relate on renamed pair (with fresh names for non-shared params)
    #    for structural/automaton witnesses of `same`, `inside`, `contains`.
    free_b = pb.keys() - shared
    rename_map = _fresh(all_names, free_b)
    back = {new: old for old, new in rename_map.items()}
    b_ren = _renamed(b, rename_map)
    rel = relate(a, b_ren, shared=True, builtin_values=True, thorough=False)
    for ex in rel.examples:
        if ex.how != how:
            continue
        ea = dict(base_a) | ex.a_bindings
        eb = dict(base_b) | {back.get(k, k): v for k, v in ex.b_bindings.items()}
        for n in shared:
            if n in ea:
                eb[n] = ea[n]
        w = _verify_witness(a, b, how, ea, eb, constraints, shared)
        if w is not None:
            return w
        # Re-try twins on top of relate's witness!
        w = _synthesize_twin_witnesses(a, b, how, ea, eb, constraints, shared)
        if w is not None:
            return w

    # 5. Canonical SubPath / HeadParam collision pairs.
    for n in sorted(all_names - shared):
        p = params[n]
        if p.kind in (ParamKind.SUBPATH, ParamKind.PATH, ParamKind.AUTO):
            for va, vb in ((".", ""), ("a//b", "a/b"), ("a/./b", "a/b")):
                ea, eb = dict(base_a), dict(base_b)
                ea[n], eb[n] = va, vb
                w = _verify_witness(a, b, how, ea, eb, constraints, shared)
                if w is not None:
                    return w

    # 6. Dot-stem with_suffix / with_stem collision pairs.
    for n in sorted(all_names - shared):
        for va, vb in (("....csv", "..."), ("...", "....csv"), (".", "x"), ("x", ".")):
            ea, eb = dict(base_a), dict(base_b)
            ea[n], eb[n] = va, vb
            w = _verify_witness(a, b, how, ea, eb, constraints, shared)
            if w is not None:
                return w

    return None


# -- main quantified solver ---------------------------------------------------


def _to_expr(x: Any) -> PathExpr:
    return x if isinstance(x, PathExpr) else _norm(x)


def _solve_pair_how(
    a: PathExpr,
    b: PathExpr,
    how: How,
    constraints: Sequence[Constraint],
    *,
    thorough: bool = False,
    unsafe_val_eq_cancels_text: bool = False,
) -> Verdict:
    """Solve one relation ``how`` between two normalized ``PathExpr``s."""
    # First try WITHOUT external Assume formulas so provenance stays minimal.
    has_assumes = any(isinstance(c, Assume) for c in constraints)
    passes = (False, True) if has_assumes else (False,)

    for include_assumes in passes:
        shared, cl = _build_closure(
            a.params,
            b.params,
            constraints,
            include_assumes=include_assumes,
            unsafe_val_eq_cancels_text=unsafe_val_eq_cancels_text,
        )
        # Immediate constraint contradiction (e.g. Same(x) + Differ(x)).
        if cl.contradiction_prov is not None:
            prov = cl.contradiction_prov
            return Verdict(
                relation=how,
                answer="never",
                kind="conditional" if prov else "proved",
                assumptions=prov,
                reason="unsatisfiable constraint conjunction",
            )

        # 1. Assumption-free structural check via wend.relate (zero builtin assumptions).
        free_b = b.param_names - shared
        rename_map = _fresh(a.param_names | b.param_names | shared, free_b)
        b_ren = _renamed(b, rename_map)
        plain_no_builtin = relate(
            a, b_ren, shared=True, builtin_values=False, thorough=False
        )
        if plain_no_builtin[how] == "never" and not plain_no_builtin.assumptions:
            return Verdict(
                relation=how,
                answer="never",
                kind="proved",
                assumptions=frozenset(),
                reason="structural/anchor/literal mismatch",
            )
        if (
            plain_no_builtin[how] == "always"
            and not plain_no_builtin.assumptions
            and not has_assumes
        ):
            return Verdict(
                relation=how,
                answer="always",
                kind="proved",
                assumptions=frozenset(),
                reason="structural identity/containment",
            )

        # 2. Check wend.relate with builtin_values=True (and optional thorough=True,
        #    inheriting master's PR #163/#164 fixes).
        plain_builtin = relate(
            a, b_ren, shared=True, builtin_values=True, thorough=thorough
        )
        if plain_builtin[how] == "never":
            assump = plain_builtin.assumptions | {ASSUMPTION_BUILTIN}
            return Verdict(
                relation=how,
                answer="never",
                kind="conditional",
                assumptions=assump,
                reason="wend.relate (builtin_values)",
            )

        # 3. Congruence-gated _Keys solver with deferred-op case expansion.
        memo = Memo()
        cases_a = _expand_cases(a, memo)
        cases_b = _expand_cases(b, memo)
        all_settled = True
        merged_prov: set[str] = set()
        for ca in cases_a:
            for cb in cases_b:
                if not _cases_compatible(ca, cb, cl.ident_eq):
                    continue
                if how == "same":
                    k = _Keys(
                        ca.expr,
                        cb.expr,
                        cl,
                        prefix_only=False,
                        dot_fields_a=ca.dot_fields,
                        dot_fields_b=cb.dot_fields,
                    )
                    sp = k.settle()
                    if sp is None:
                        all_settled = False
                        break
                    merged_prov |= sp
                else:
                    x, y = (ca.expr, cb.expr) if how == "inside" else (cb.expr, ca.expr)
                    dx, dy = (
                        (ca.dot_fields, cb.dot_fields)
                        if how == "inside"
                        else (cb.dot_fields, ca.dot_fields)
                    )
                    k = _Keys(
                        x,
                        y,
                        cl,
                        prefix_only=True,
                        dot_fields_a=dx,
                        dot_fields_b=dy,
                    )
                    sp = k.settle()
                    if sp is None:
                        all_settled = False
                        break
                    merged_prov |= sp
            if not all_settled:
                break

        if all_settled:
            assump = frozenset(merged_prov)
            tag = (
                "congruence-gated key closure (with external assume)"
                if any(s.startswith("assume:") for s in assump)
                else "congruence-gated key closure"
            )
            return Verdict(
                relation=how,
                answer="never",
                kind="conditional" if assump else "proved",
                assumptions=assump,
                reason=tag,
            )

        # 4. Handle "always" when plain_builtin proved it.
        if plain_builtin[how] == "always":
            assump = plain_builtin.assumptions | {ASSUMPTION_BUILTIN}
            # Only claim "always" if constraints don't make it vacuous (checked above).
            return Verdict(
                relation=how,
                answer="always",
                kind="conditional",
                assumptions=assump,
                reason="wend.relate always (builtin_values)",
            )

    # 5. Not proved — search for a verified concrete witness satisfying ALL constraints!
    shared_all = frozenset(
        n
        for c in constraints
        if isinstance(c, (Same, IdentEq))
        for n in c.names
    )
    w = _synthesize_witness(a, b, how, shared_all, constraints)
    if w is not None:
        return Verdict(
            relation=how,
            answer="sometimes",
            kind="witnessed",
            assumptions=frozenset(),
            witness=w,
            reason="verified wend rendering",
        )

    return Verdict(
        relation=how,
        answer="unknown",
        kind="unknown",
        assumptions=frozenset(),
        reason="neither proved nor witnessed",
    )


@quietly
def quantify_relation(
    a: Any,
    b: Any,
    *,
    shared: Iterable[str] = (),
    constraints: Iterable[Constraint] = (),
    assumes: Iterable[Assume] = (),
    thorough: bool = False,
    _unsafe_val_eq_cancels_text: bool = False,
) -> QuantifiedRelation:
    """Evaluate ``forall Shared. forall K1, K2. Phi /\\ H ==> forall O1, O2. Rel(a, b)``.

    Uses strict 4-answer discipline across ``same``, ``inside``, and ``contains``.
    """
    cs: list[Constraint] = []
    shared_set = frozenset(shared)
    if shared_set:
        cs.append(Same(*sorted(shared_set)))
    cs.extend(constraints)
    cs.extend(assumes)

    alts_a = _alternatives(_to_expr(a))
    alts_b = _alternatives(_to_expr(b))

    def combine(how: How, vs: list[Verdict]) -> Verdict:
        if len(vs) == 1:
            return vs[0]
        for v in vs:
            if v.kind == "witnessed":
                return v
        if all(v.answer == "never" for v in vs):
            all_a = frozenset().union(*(v.assumptions for v in vs))
            return Verdict(
                relation=how,
                answer="never",
                kind="conditional" if all_a else "proved",
                assumptions=all_a,
                reason="all union alternatives proved never",
            )
        return Verdict(
            relation=how,
            answer="unknown",
            kind="unknown",
            reason="union contains undecided alternative",
        )

    by_how: dict[How, list[Verdict]] = {h: [] for h in _HOWS}
    queries = 0
    for ea in alts_a:
        for eb in alts_b:
            for h in _HOWS:
                queries += 1
                by_how[h].append(
                    _solve_pair_how(
                        ea,
                        eb,
                        h,
                        cs,
                        thorough=thorough,
                        unsafe_val_eq_cancels_text=_unsafe_val_eq_cancels_text,
                    )
                )
    return QuantifiedRelation(
        same=combine("same", by_how["same"]),
        inside=combine("inside", by_how["inside"]),
        contains=combine("contains", by_how["contains"]),
        query_count=queries,
    )


def quantify_disjoint(
    a: Any,
    b: Any,
    *,
    shared: Iterable[str] = (),
    constraints: Iterable[Constraint] = (),
    assumes: Iterable[Assume] = (),
    thorough: bool = False,
) -> DisjointAnswer:
    """Convenience wrapper returning the combined ``DisjointAnswer``."""
    return quantify_relation(
        a,
        b,
        shared=shared,
        constraints=constraints,
        assumes=assumes,
        thorough=thorough,
    ).disjoint


# -- quantified pipeline family analysis (O(1) symbolic queries) --------------


@dataclass(frozen=True)
class StepFamily:
    """Declarative parameterized step family ``forall Shared, Key, Open``."""

    name: str
    step: Step
    key: frozenset[str]
    open: frozenset[str] = frozenset()
    optional: frozenset[str] = frozenset()
    replace: frozenset[str] = frozenset()
    shared: frozenset[str] = field(default_factory=frozenset)
    assumes: tuple[Assume, ...] = ()

    def __init__(
        self,
        name: str,
        step: Step,
        *,
        key: Iterable[str],
        open: Iterable[str] = (),
        optional: Iterable[str] = (),
        replace: Iterable[str] = (),
        shared: Iterable[str] | None = None,
        assumes: Iterable[Assume] = (),
    ) -> None:
        kf = frozenset(key)
        of = frozenset(open)
        if kf & of:
            raise ValueError(f"parameters both key and open: {sorted(kf & of)}")
        if unknown := (kf | of) - step.param_names:
            raise ValueError(f"{name}: unknown parameters {sorted(unknown)}")
        sf = (
            (step.param_names - kf - of)
            if shared is None
            else frozenset(shared)
        )
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "step", step)
        object.__setattr__(self, "key", kf)
        object.__setattr__(self, "open", of)
        object.__setattr__(self, "optional", frozenset(optional))
        object.__setattr__(self, "replace", frozenset(replace))
        object.__setattr__(self, "shared", sf)
        object.__setattr__(self, "assumes", tuple(assumes))

    def apart(self) -> tuple[Constraint, ...]:
        out: list[Constraint] = []
        if self.shared:
            out.append(Same(*sorted(self.shared)))
        if self.key:
            out.append(Differ(*sorted(self.key)))
        return tuple(out)


@dataclass(frozen=True)
class ReplaceOwnershipReport:
    """Ownership proof result for declaring ``replace`` on a family port."""

    family: str
    port: str
    status: Literal["safe", "refused", "unverified"]
    kind: AnswerKind
    assumptions: frozenset[str]
    self_disjoint: DisjointAnswer
    sibling_conflicts: tuple[tuple[str, DisjointAnswer], ...]
    reason: str


@dataclass(frozen=True)
class TempCheck:
    """Non-interference check for a passing/open temporary port."""

    port: str
    cross_run: DisjointAnswer
    sibling_conflicts: tuple[tuple[str, DisjointAnswer], ...]


@dataclass(frozen=True)
class PortInteraction:
    """Symbolic interaction between one port of producer and one of consumer."""

    producer_port: str
    consumer_port: str
    relation: QuantifiedRelation
    effect_kind: Literal["dependency", "hazard", "conflict"]
    assumptions: frozenset[str]


@dataclass(frozen=True)
class KeyCoupling:
    """Minimal symbolic key-coupling condition for a candidate key parameter."""

    key: str
    when_differ: DisjointAnswer
    when_same: DisjointAnswer
    decouples: bool  # True if Differ(key) proves/conditionally proves disjointness


@dataclass(frozen=True)
class FanInReport:
    """O(1) symbolic cross-stage fan-in analysis between two step families."""

    producer: str
    consumer: str
    interactions: tuple[PortInteraction, ...]
    key_couplings: tuple[KeyCoupling, ...]
    symbolic_queries: int

    @property
    def decoupling_keys(self) -> tuple[str, ...]:
        return tuple(kc.key for kc in self.key_couplings if kc.decouples)

    @property
    def unconditional_disjoint(self) -> bool:
        return not any(
            i.relation.disjoint.disjoint is not True for i in self.interactions
        )


@dataclass(frozen=True)
class FamilyCrossingReport:
    """All pairwise cross-run interactions for ``K1 != K2`` of one family."""

    family: str
    interactions: tuple[PortInteraction, ...]
    symbolic_queries: int

    @property
    def colliding_pairs(self) -> tuple[PortInteraction, ...]:
        return tuple(
            i for i in self.interactions if i.relation.disjoint.disjoint is not True
        )


def _port_verbs(step: Step) -> dict[str, frozenset[str]]:
    return {e.name: e.verbs for e in step.effects()}


def _effect_kind(
    v1: frozenset[str], v2: frozenset[str]
) -> Literal["dependency", "hazard", "conflict"] | None:
    supply = {"create", "write"}
    delete = {"delete"}
    read = {"read", "list"}
    if (v1 & supply) and (v2 & read):
        return "dependency"
    if ((v1 & read) and (v2 & delete)) or ((v1 & delete) and (v2 & read)):
        return "hazard"
    if (
        ((v1 & supply) and (v2 & (supply | delete)))
        or ((v1 & delete) and (v2 & (supply | delete)))
    ):
        return "conflict"
    return None


def check_replace_ownership(
    family: StepFamily,
    port_name: str,
    *,
    extra_constraints: Iterable[Constraint] = (),
    include_assumes: bool = True,
) -> ReplaceOwnershipReport:
    """Prove or refuse ``replace`` ownership for ``port_name`` of ``family``.

    Checks:
    1. Self-disjointness across distinct keys: ``forall S, K1 != K2, O1, O2. disjoint(P(K1,O1), P(K2,O2))``.
    2. Non-overlap with every other port ``Q != P`` of ``family`` (any run, same or different key).
    """
    if port_name not in family.step.paths:
        raise ValueError(f"{family.name} has no port {port_name!r}")
    e = family.step.paths[port_name]
    assumes = family.assumes if include_assumes else ()
    cs: list[Constraint] = list(family.apart()) + list(extra_constraints)
    self_rel = quantify_relation(e, e, constraints=cs, assumes=assumes)
    self_d = self_rel.disjoint

    sibs: list[tuple[str, DisjointAnswer]] = []
    for other, oe in sorted(family.step.paths.items()):
        if other == port_name:
            continue
        sib_cs: list[Constraint] = []
        if family.shared:
            sib_cs.append(Same(*sorted(family.shared)))
        sib_cs.extend(extra_constraints)
        rel = quantify_relation(e, oe, constraints=sib_cs, assumes=assumes)
        if rel.disjoint.disjoint is not True:
            sibs.append((other, rel.disjoint))

    if self_d.kind == "witnessed" or any(d.kind == "witnessed" for _, d in sibs):
        w = (
            self_d.witness
            if self_d.kind == "witnessed"
            else next(d.witness for _, d in sibs if d.kind == "witnessed")
        )
        return ReplaceOwnershipReport(
            family=family.name,
            port=port_name,
            status="refused",
            kind="witnessed",
            assumptions=frozenset(),
            self_disjoint=self_d,
            sibling_conflicts=tuple(sibs),
            reason=f"collision witnessed: {w}",
        )

    if self_d.disjoint is True and not sibs:
        all_a = self_d.assumptions
        kind: AnswerKind = "conditional" if all_a else "proved"
        return ReplaceOwnershipReport(
            family=family.name,
            port=port_name,
            status="safe",
            kind=kind,
            assumptions=all_a,
            self_disjoint=self_d,
            sibling_conflicts=(),
            reason=f"key-owned across distinct keys ({self_d.reason})",
        )

    return ReplaceOwnershipReport(
        family=family.name,
        port=port_name,
        status="unverified",
        kind="unknown",
        assumptions=self_d.assumptions,
        self_disjoint=self_d,
        sibling_conflicts=tuple(sibs),
        reason="ownership neither proved nor refuted",
    )


def check_open_temps(
    family: StepFamily,
    *,
    temp_ports: Iterable[str] | None = None,
    extra_constraints: Iterable[Constraint] = (),
) -> list[TempCheck]:
    """Check non-interference of open/passing temporary ports across runs."""
    if temp_ports is None:
        selected = [
            k
            for k in sorted(family.step.paths)
            if k.endswith(("_tmp", "_rowgroups")) or "tmp" in k
        ]
    else:
        selected = sorted(temp_ports)
    out: list[TempCheck] = []
    cs = list(family.apart()) + list(extra_constraints)
    for k in selected:
        e = family.step.paths[k]
        cross = quantify_disjoint(e, e, constraints=cs, assumes=family.assumes)
        sibs: list[tuple[str, DisjointAnswer]] = []
        for other, oe in sorted(family.step.paths.items()):
            if other == k:
                continue
            sib_cs: list[Constraint] = []
            if family.shared:
                sib_cs.append(Same(*sorted(family.shared)))
            sib_cs.extend(extra_constraints)
            d = quantify_disjoint(e, oe, constraints=sib_cs, assumes=family.assumes)
            if d.disjoint is not True:
                sibs.append((other, d))
        out.append(
            TempCheck(port=k, cross_run=cross, sibling_conflicts=tuple(sibs))
        )
    return out


def analyze_family_self(
    family: StepFamily,
    *,
    extra_constraints: Iterable[Constraint] = (),
    include_assumes: bool = True,
) -> FamilyCrossingReport:
    """Analyze all pairs of ports across two distinct runs ``K1 != K2`` of ``family``."""
    verbs = _port_verbs(family.step)
    assumes = family.assumes if include_assumes else ()
    cs = list(family.apart()) + list(extra_constraints)
    names = sorted(family.step.paths)
    interactions: list[PortInteraction] = []
    queries = 0
    for i, p1 in enumerate(names):
        for p2 in names[i:]:
            ek = _effect_kind(verbs[p1], verbs[p2])
            if ek is None:
                continue
            rel = quantify_relation(
                family.step.paths[p1],
                family.step.paths[p2],
                constraints=cs,
                assumes=assumes,
            )
            queries += rel.query_count
            if rel.disjoint.disjoint is not True:
                interactions.append(
                    PortInteraction(
                        producer_port=p1,
                        consumer_port=p2,
                        relation=rel,
                        effect_kind=ek,
                        assumptions=rel.disjoint.assumptions,
                    )
                )
    return FamilyCrossingReport(
        family=family.name,
        interactions=tuple(interactions),
        symbolic_queries=queries,
    )


def cross_stage_fanin(
    producer: StepFamily,
    consumer: StepFamily,
    *,
    extra_constraints: Iterable[Constraint] = (),
    include_assumes: bool = True,
    candidate_coupling_keys: Iterable[str] | None = None,
) -> FanInReport:
    """O(1) symbolic cross-stage fan-in analysis between two families.

    Relates every interacting ``(producer_port, consumer_port)`` pair under
    shared parameters + ``extra_constraints``, and probes each candidate key
    ``k`` in ``(producer.key & consumer.key)`` for ``Differ(k)`` vs ``Same(k)``
    to derive the exact minimal symbolic fan-in condition.
    """
    p_verbs = _port_verbs(producer.step)
    c_verbs = _port_verbs(consumer.step)
    shared = producer.shared & consumer.shared
    assumes = tuple(dict.fromkeys([*(producer.assumes), *(consumer.assumes)]))
    if not include_assumes:
        assumes = ()

    base_cs: list[Constraint] = []
    if shared:
        base_cs.append(Same(*sorted(shared)))
    base_cs.extend(extra_constraints)

    interactions: list[PortInteraction] = []
    queries = 0
    interacting_pairs: list[tuple[str, str, Literal["dependency", "hazard", "conflict"]]] = []
    for p1 in sorted(producer.step.paths):
        for p2 in sorted(consumer.step.paths):
            ek = _effect_kind(p_verbs[p1], c_verbs[p2])
            if ek is None:
                continue
            interacting_pairs.append((p1, p2, ek))
            rel = quantify_relation(
                producer.step.paths[p1],
                consumer.step.paths[p2],
                constraints=base_cs,
                assumes=assumes,
            )
            queries += rel.query_count
            if rel.disjoint.disjoint is not True:
                interactions.append(
                    PortInteraction(
                        producer_port=p1,
                        consumer_port=p2,
                        relation=rel,
                        effect_kind=ek,
                        assumptions=rel.disjoint.assumptions,
                    )
                )

    # Probe selective key coupling on shared key names.
    cand_keys = (
        sorted(candidate_coupling_keys)
        if candidate_coupling_keys is not None
        else sorted(producer.key & consumer.key)
    )
    couplings: list[KeyCoupling] = []
    for k in cand_keys:
        diff_verdicts: list[DisjointAnswer] = []
        same_verdicts: list[DisjointAnswer] = []
        for p1, p2, _ek in interacting_pairs:
            rd = quantify_relation(
                producer.step.paths[p1],
                consumer.step.paths[p2],
                constraints=[*base_cs, Differ(k)],
                assumes=assumes,
            )
            rs = quantify_relation(
                producer.step.paths[p1],
                consumer.step.paths[p2],
                constraints=[*base_cs, Same(k)],
                assumes=assumes,
            )
            queries += rd.query_count + rs.query_count
            diff_verdicts.append(rd.disjoint)
            same_verdicts.append(rs.disjoint)
        decouples = bool(diff_verdicts) and all(
            d.disjoint is True for d in diff_verdicts
        )
        # Summarize worst-case across interacting pairs.
        def summarize(ds: list[DisjointAnswer]) -> DisjointAnswer:
            for d in ds:
                if d.kind == "witnessed":
                    return d
            if ds and all(d.disjoint is True for d in ds):
                aa = frozenset().union(*(d.assumptions for d in ds))
                return DisjointAnswer(
                    kind="conditional" if aa else "proved",
                    disjoint=True,
                    assumptions=aa,
                    reason="all interacting pairs disjoint",
                )
            return DisjointAnswer(
                kind="unknown",
                disjoint=None,
                reason="not all pairs settled",
            )

        couplings.append(
            KeyCoupling(
                key=k,
                when_differ=summarize(diff_verdicts),
                when_same=summarize(same_verdicts),
                decouples=decouples,
            )
        )

    return FanInReport(
        producer=producer.name,
        consumer=consumer.name,
        interactions=tuple(interactions),
        key_couplings=tuple(couplings),
        symbolic_queries=queries,
    )


__all__ = [
    "ASSUMPTION_BUILTIN",
    "ASSUMPTION_CLOSED_WORLD",
    "ASSUMPTION_DECLARED_EFFECTS",
    "ASSUMPTION_EXACT_BUILTIN",
    "ASSUMPTION_LEXICAL",
    "AnswerKind",
    "Assume",
    "CanonEq",
    "Constraint",
    "DifferCanonical",
    "DisjointAnswer",
    "FamilyCrossingReport",
    "FanInReport",
    "Formula",
    "Functional",
    "IdentEq",
    "Implies",
    "KeyCoupling",
    "PortInteraction",
    "QuantifiedRelation",
    "RenderSite",
    "ReplaceOwnershipReport",
    "StepFamily",
    "TempCheck",
    "TextEq",
    "ValEq",
    "Verdict",
    "VerifiedWitness",
    "analyze_family_self",
    "check_open_temps",
    "check_replace_ownership",
    "check_value_to_text_congruence",
    "cross_stage_fanin",
    "differ_canonical",
    "formula_holds",
    "holds_under",
    "quantify_disjoint",
    "quantify_relation",
    "site_of",
]

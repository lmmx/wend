"""Extended multi-run collision relations (research prototype).

Prototype extending ``wend._runs`` / ``relate_runs`` semantics without touching
``wend._runs`` or core modules. Adds:

1. Exact format-spec injectivity classification and cross-format decoder
   equivalence classes (same base integer encoders: decimal, hex, octal,
   binary; grouping; sign; safe padding; ``Enum``/``StrEnum``/``IntEnum``/
   ``bool`` choices with numeric-twin auditing).
2. Prefix-aligned ``inside``/``contains`` reasoning across ``SubPath``s, plus
   explicit ``DifferCanonical`` for canonical POSIX path/subpath keys (leaving
   raw ``Differ`` semantics unchanged).
3. Sound deferred-operation expansion (``with_name``, ``with_suffix``,
   ``with_stem``, ``parent``) via case splitting with dot-stem language
   narrowing.
4. Automaton-guided witness extraction for ``inside``/``contains`` as well as
   ``same``, plus targeted non-injective/dot-stem/cross-base/canonical
   collision synthesis.
5. Relational constraints ``Implies(premise, conclusion)`` and
   ``Functional(src, dst)`` with exact formal semantics over run pairs and
   sound fixed-point closure propagation.

All ``"never"`` answers preserve soundness under ``builtin_values=True``; every
``"sometimes"`` witness is rendered by ``wend`` and verified against every
constraint and ``lexically``.
"""

from __future__ import annotations

import dataclasses
import enum
import itertools
import os
from collections import deque
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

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
    Text,
    _norm,
    _Rel,
)
from wend._overlap import _alternatives
from wend._params import Kind as ParamKind
from wend._params import Param
from wend._relate import (
    _HOWS,
    Certainty,
    Example,
    How,
    Memo,
    Relation,
    _fresh_key,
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


# -- constraints and pair predicates ------------------------------------------


def differ_canonical(v: Any, w: Any) -> bool:
    """Whether two values tell two runs apart after POSIX path canonicalization.

    For ``str`` and ``os.PathLike`` values returning ``str``, compares
    ``str(PurePosixPath(os.fspath(v)))`` against
    ``str(PurePosixPath(os.fspath(w)))``. Falls back to ``differ`` otherwise.
    """
    if isinstance(v, (str, os.PathLike)) and isinstance(w, (str, os.PathLike)):
        try:
            pv = os.fspath(v)
            pw = os.fspath(w)
            if isinstance(pv, str) and isinstance(pw, str):
                return str(PurePosixPath(pv)) != str(PurePosixPath(pw))
        except TypeError, ValueError:
            pass
    return differ(v, w)


class DifferCanonical:
    """At least one of these names differs after POSIX path canonicalization.

    Unlike raw ``Differ``, ``""`` and ``"."`` (or ``"a/b"`` and ``"a//b"``,
    ``"a/./b"`` and ``"a/b"``) name one run under ``DifferCanonical``. Raw
    ``Differ`` semantics remain unchanged.
    """

    def __init__(self, *names: str) -> None:
        for n in names:
            if not isinstance(n, str):
                raise TypeError(f"{type(self).__name__} takes names, not {n!r}")
        if not names:
            raise ValueError("DifferCanonical() of no names holds of no two runs")
        self.names = frozenset(names)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, DifferCanonical) and self.names == other.names

    def __hash__(self) -> int:
        return hash((type(self), self.names))

    def __repr__(self) -> str:
        return f"DifferCanonical({', '.join(map(repr, sorted(self.names)))})"


AtomicConstraint = Same | Differ | DifferCanonical


class Implies:
    """Relational constraint ``premise -> conclusion`` over a pair of runs.

    Holds of ``(ea, eb)`` iff ``premise`` does not hold of ``(ea, eb)`` or
    ``conclusion`` holds of ``(ea, eb)``.
    """

    def __init__(
        self, premise: AtomicConstraint, conclusion: AtomicConstraint
    ) -> None:
        if not isinstance(premise, (Same, Differ, DifferCanonical)):
            raise TypeError(
                f"Implies premise must be Same, Differ or DifferCanonical, not {premise!r}"
            )
        if not isinstance(conclusion, (Same, Differ, DifferCanonical)):
            raise TypeError(
                "Implies conclusion must be Same, Differ or DifferCanonical, "
                f"not {conclusion!r}"
            )
        self.premise = premise
        self.conclusion = conclusion

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Implies) and (self.premise, self.conclusion) == (
            other.premise,
            other.conclusion,
        )

    def __hash__(self) -> int:
        return hash((type(self), self.premise, self.conclusion))

    def __repr__(self) -> str:
        return f"Implies({self.premise!r}, {self.conclusion!r})"


def Functional(
    src_names: str | Iterable[str], dst_names: str | Iterable[str]
) -> Implies:
    """Functional dependency ``Same(src_names) -> Same(dst_names)``.

    For example, ``Functional("day", "yesterday")`` states that two runs with
    the same ``day`` must have the same ``yesterday`` (and contrapositively,
    runs with different ``yesterday`` must have different ``day``).
    """
    srcs = (src_names,) if isinstance(src_names, str) else tuple(src_names)
    dsts = (dst_names,) if isinstance(dst_names, str) else tuple(dst_names)
    if not srcs:
        raise ValueError("Functional requires at least one source name")
    if not dsts:
        raise ValueError("Functional requires at least one destination name")
    return Implies(Same(*srcs), Same(*dsts))


Constraint = Same | Differ | DifferCanonical | Implies


def _atomic_holds(
    c: AtomicConstraint, ea: Mapping[str, Any], eb: Mapping[str, Any]
) -> bool:
    if isinstance(c, Same):
        return all(n in ea and n in eb and ea[n] == eb[n] for n in c.names)
    if isinstance(c, Differ):
        return any(n in ea and n in eb and differ(ea[n], eb[n]) for n in c.names)
    return any(n in ea and n in eb and differ_canonical(ea[n], eb[n]) for n in c.names)


def _constraint_holds(
    c: Constraint, ea: Mapping[str, Any], eb: Mapping[str, Any]
) -> bool:
    if isinstance(c, Implies):
        return (not _atomic_holds(c.premise, ea, eb)) or _atomic_holds(
            c.conclusion, ea, eb
        )
    return _atomic_holds(c, ea, eb)


def _constraint_names(c: Constraint) -> frozenset[str]:
    if isinstance(c, Implies):
        return c.premise.names | c.conclusion.names
    return c.names


# -- constraint closure state -------------------------------------------------


@dataclass
class _Closure:
    """Sound relational knowledge derived from constraints and key reading.

    Maintains three distinct equivalence sets to remain sound across ``differ``,
    ``differ_canonical``, and strict ``==`` (required by ``Same``):

    - ``exact_eq``: names proved to satisfy ``ea[n] == eb[n]``
    - ``not_differ``: names proved to satisfy ``not differ(ea[n], eb[n])``
    - ``not_differ_canon``: names proved to satisfy ``not differ_canonical(ea[n], eb[n])``
    """

    shared: frozenset[str]
    differs: list[frozenset[str]]
    differs_canon: list[frozenset[str]]
    implications: tuple[Implies, ...]
    exact_eq: set[str]
    not_differ: set[str]
    not_differ_canon: set[str]
    not_same: set[frozenset[str]]
    contradiction: bool = False

    @classmethod
    def from_constraints(
        cls,
        shared: frozenset[str],
        differs: tuple[frozenset[str], ...],
        differs_canon: tuple[frozenset[str], ...],
        implications: tuple[Implies, ...],
    ) -> _Closure:
        state = cls(
            shared=shared,
            differs=list(differs),
            differs_canon=list(differs_canon),
            implications=implications,
            exact_eq=set(shared),
            not_differ=set(shared),
            not_differ_canon=set(shared),
            not_same=set(),
        )
        state.propagate()
        return state

    def copy(self) -> _Closure:
        return _Closure(
            shared=self.shared,
            differs=list(self.differs),
            differs_canon=list(self.differs_canon),
            implications=self.implications,
            exact_eq=set(self.exact_eq),
            not_differ=set(self.not_differ),
            not_differ_canon=set(self.not_differ_canon),
            not_same=set(self.not_same),
            contradiction=self.contradiction,
        )

    def _add_exact(self, name: str) -> bool:
        changed = False
        if name not in self.exact_eq:
            self.exact_eq.add(name)
            changed = True
        if name not in self.not_differ:
            self.not_differ.add(name)
            changed = True
        if name not in self.not_differ_canon:
            self.not_differ_canon.add(name)
            changed = True
        return changed

    def _add_not_differ(self, name: str) -> bool:
        changed = False
        if name not in self.not_differ:
            self.not_differ.add(name)
            changed = True
        if name not in self.not_differ_canon:
            self.not_differ_canon.add(name)
            changed = True
        return changed

    def _add_not_differ_canon(self, name: str) -> bool:
        if name not in self.not_differ_canon:
            self.not_differ_canon.add(name)
            return True
        return False

    def _assert_atomic(self, c: AtomicConstraint) -> bool:
        changed = False
        if isinstance(c, Same):
            for n in c.names:
                if self._add_exact(n):
                    changed = True
        elif isinstance(c, Differ):
            left = c.names - self.not_differ
            if not left:
                self.contradiction = True
                return True
            if left not in self.differs:
                self.differs.append(left)
                changed = True
        else:
            left = c.names - self.not_differ_canon
            if not left:
                self.contradiction = True
                return True
            if left not in self.differs_canon:
                self.differs_canon.append(left)
                changed = True
        return changed

    def _refute_atomic(self, c: AtomicConstraint) -> bool:
        changed = False
        if isinstance(c, Same):
            if c.names not in self.not_same:
                self.not_same.add(c.names)
                changed = True
        elif isinstance(c, Differ):
            for n in c.names:
                if self._add_not_differ(n):
                    changed = True
        else:
            for n in c.names:
                if self._add_not_differ_canon(n):
                    changed = True
        return changed

    def _known_true(self, c: AtomicConstraint) -> bool:
        if isinstance(c, Same):
            return c.names <= self.exact_eq
        if isinstance(c, Differ):
            return any(d <= c.names for d in self.differs)
        return any(d <= c.names for d in self.differs_canon)

    def _known_false(self, c: AtomicConstraint) -> bool:
        if isinstance(c, Same):
            # differ(v, w) => v != w; differ_canonical(v, w) => v != w
            return any(d <= c.names for d in self.differs) or any(
                d <= c.names for d in self.differs_canon
            )
        if isinstance(c, Differ):
            return c.names <= self.not_differ
        return c.names <= self.not_differ_canon

    def _check_contradiction(self) -> bool:
        for d in self.differs:
            if d <= self.not_differ:
                self.contradiction = True
                return True
        for d in self.differs_canon:
            if d <= self.not_differ_canon:
                self.contradiction = True
                return True
        for s in self.not_same:
            if s <= self.exact_eq:
                self.contradiction = True
                return True
        return False

    def propagate(self) -> bool:
        """Close under modus ponens, modus tollens, and clause narrowing."""
        ever = False
        while True:
            if self._check_contradiction():
                return True
            changed = False
            # Narrow active Differ / DifferCanonical clauses by settled names
            new_differs: list[frozenset[str]] = []
            for d in self.differs:
                left = d - self.not_differ
                if not left:
                    self.contradiction = True
                    return True
                if left != d:
                    changed = True
                if left not in new_differs:
                    new_differs.append(left)
            self.differs = new_differs

            new_canon: list[frozenset[str]] = []
            for d in self.differs_canon:
                left = d - self.not_differ_canon
                if not left:
                    self.contradiction = True
                    return True
                if left != d:
                    changed = True
                if left not in new_canon:
                    new_canon.append(left)
            self.differs_canon = new_canon

            # Apply implications
            for imp in self.implications:
                if self._known_true(imp.premise):
                    if self._assert_atomic(imp.conclusion):
                        changed = True
                if self._known_false(imp.conclusion):
                    if self._refute_atomic(imp.premise):
                        changed = True
            if not changed:
                break
            ever = True
        return ever

    def settled_clause(self) -> bool:
        """Whether current facts contradict at least one required constraint."""
        self.propagate()
        return self.contradiction


def _parted(
    constraints: Iterable[Constraint],
) -> tuple[
    frozenset[str],
    tuple[frozenset[str], ...],
    tuple[frozenset[str], ...],
    tuple[Implies, ...],
]:
    constraints = tuple(constraints)
    for c in constraints:
        if not isinstance(c, (Same, Differ, DifferCanonical, Implies)):
            raise TypeError(
                "a constraint is Same(...), Differ(...), DifferCanonical(...) "
                f"or Implies(...), not {c!r}"
            )
    shared = frozenset(n for c in constraints if isinstance(c, Same) for n in c.names)
    apart: list[frozenset[str]] = []
    apart_canon: list[frozenset[str]] = []
    implications: list[Implies] = []
    for c in constraints:
        if isinstance(c, Differ):
            left = c.names - shared
            if not left:
                raise ValueError(f"no two runs meet {c}: Same ties all its names")
            apart.append(left)
        elif isinstance(c, DifferCanonical):
            left = c.names - shared
            if not left:
                raise ValueError(f"no two runs meet {c}: Same ties all its names")
            apart_canon.append(left)
        elif isinstance(c, Implies):
            implications.append(c)
    return (
        shared,
        tuple(dict.fromkeys(apart)),
        tuple(dict.fromkeys(apart_canon)),
        tuple(dict.fromkeys(implications)),
    )


# -- format-spec injectivity & decoder equivalence classes --------------------

# A DecoderKey uniquely identifies the decoding semantics for a field so two
# sides using different format specs of the SAME base (e.g. {n:04d} vs {n:d},
# {n:x} vs {n:04x} vs {n:#06x}, {n:,d} vs {n:_d}) settle the same value!
DecoderKey = tuple[Any, ...]

_BASE_OF_TYPE: dict[str, int] = {
    "b": 2,
    "o": 8,
    "d": 10,
    "x": 16,
    "X": 16,
}
_DIGITS_OF_BASE: dict[int, str] = {
    2: "01",
    8: "01234567",
    10: "0123456789",
    16: "0123456789abcdefABCDEF",
}
_PREFIX_CHARS_OF_BASE: dict[int, str] = {
    2: "bB",
    8: "oO",
    16: "xX",
}

_INT = L.concat(
    L.union(L.text(""), L.text("-")), L.plus(L.word([L.chars("0123456789")]))
)
_ANY = L.star(L.word([L.SEGCHAR]))
_BOOLS = L.union(L.text("True"), L.text("False"))
_DOTS = L.star(L.word([L.DOT]))


def _numeric_twins(v: Any) -> tuple[Any, ...]:
    """Builtin values that compare equal to ``v`` (possibly rendering apart).

    Includes ``bool``/``int``/``float``/``complex`` signed-zero twins such as
    ``0.0``/``-0.0`` and ``complex(1, 0.0)``/``complex(1, -0.0)``.
    """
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
    # Deduplicate by (type, repr) so 0.0 and -0.0 and complex(1, ±0.0) stay distinct
    seen: set[tuple[type, str]] = set()
    uniq: list[Any] = []
    for x in out:
        k = (type(x), repr(x))
        if k not in seen:
            seen.add(k)
            uniq.append(x)
    return tuple(uniq)


def _has_numeric_twin_risk(p: Param) -> bool:
    """Whether ``p.choices`` contains numeric types (float, complex, untyped int)
    where a distinct builtin value comparing equal may render differently."""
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


def _is_plain_shape(f: Field) -> bool:
    return f.role == "segment" or (f.conversion in (None, "s") and f.static_spec == "")


def _is_int_domain(p: Param, info: _spec.Spec) -> int | None:
    """Base in {2, 8, 10, 16} when Python only accepts int/bool values here,
    else None. (Locale ``n`` and float/char types return None.)"""
    if info.type in _BASE_OF_TYPE:
        return _BASE_OF_TYPE[info.type]
    if info.type is None and p.type is int and info.precision is None and not info.z:
        return 10
    return None


def _int_decoder_key(f: Field) -> DecoderKey | None:
    """Canonical decoder equivalence key for an injective integer field, or None.

    Theorem (Cross-Format Base Equivalence): for every standard integer format
    spec with base B in {2, 8, 10, 16}, fill in {' ', '0'} (with align='=' when
    fill='0', or width=None), sign in {None, '+', '-', ' '}, grouping in
    {None, ',', '_'}, and alt in {False, True}, the canonical base-B decoder
    D_B satisfies D_B(format(n, spec)) == n for every int n (and bool).

    Hence two fields with the same key ("int", B) settle the exact same int
    value on any shared rendered text — regardless of padding, width, grouping,
    sign flag, case (x vs X), or # prefix.
    """
    if not isinstance(f.source, Param) or f.conversion is not None:
        return None
    if f.static_spec is None:
        return None
    p = f.source
    spec = f.static_spec
    if spec == "":
        # Only type=int has unambiguous int/bool domain under empty spec;
        # untyped "" accepts str "0010" which collides with int 10 under :04d!
        if p.type is int:
            return ("int", 10)
        return None
    info = _spec.parse_spec(spec)
    if info is None or info.precision is not None or info.z:
        return None
    base = _is_int_domain(p, info)
    if base is None:
        return None
    fill, align = info.padding(numeric=True)
    if info.width is None:
        return ("int", base)
    if fill == " ":
        return ("int", base)
    if fill == "0" and align == "=":
        return ("int", base)
    # Non-conflicting custom fill (e.g. 'a<4d', '*>6d'): injective against its
    # own spec class, NOT merged into the universal ("int", base) class.
    digits = _DIGITS_OF_BASE[base]
    forbidden = set(digits) | {"-", "+", " ", "#", "_", ","}
    if info.alt:
        forbidden |= set(_PREFIX_CHARS_OF_BASE.get(base, ""))
    if fill not in forbidden:
        return ("int-custom", base, fill, align, info.width, info.sign, info.alt, info.grouping)
    # All other padding (0<4d, 0^4d, ->4d, +>4d, 0>4#x, ...) is non-injective
    # or conservatively excluded.
    return None


def _decoder(f: Any) -> DecoderKey | None:
    """Decoder equivalence key of a field, or None if not readable/static."""
    if not isinstance(f, Field) or not isinstance(f.source, Param):
        return None
    if f.static_spec is None:
        return None
    # Int cross-format decoder takes precedence when applicable so {n:04d} and
    # {n:d} (and {n} with type=int) share ("int", 10)!
    int_key = _int_decoder_key(f)
    if int_key is not None:
        return int_key
    if _is_plain_shape(f):
        return ("plain",)
    return ("format", f.conversion, f.static_spec)


def _words(f: Field) -> dict[Any, str] | None:
    """Exact rendered text of every admissible value of ``choices``, when no
    hidden builtin value (such as ``True`` for ``int``, ``-0.0`` for ``0.0``,
    or ``complex(1, -0.0)`` for ``complex(1, 0.0)``) can render differently.

    Handles ``str``, ``StrEnum``, ``type=bool``, ``type=int`` (including
    ``IntEnum``) with a non-empty spec or integer presentation type, and plain
    ``Enum``.
    """
    p = f.source
    assert isinstance(p, Param)
    if not p.choices or f.conversion is not None or f.static_spec is None:
        return None
    if _has_numeric_twin_risk(p):
        return None
    spec = f.static_spec
    info = _spec.parse_spec(spec)
    strings = all(type(c) is str or isinstance(c, enum.StrEnum) for c in p.choices)
    # Note: StrEnum.__format__(s, ".3") returns the enum un-truncated in 3.14;
    # keep strings safe only when every choice is exact str, or spec is ""
    # (plain str rendering).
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
            rendered = format(c, spec)
            # Match wend obligation: rendered text is plain str
            out[c] = str.__str__(rendered)
        except TypeError, ValueError, ArithmeticError:
            pass
    return out


def _reads_back(f: Field) -> tuple[bool, bool]:
    """Return ``(not_differ_settled, exact_eq_settled)`` for a single field.

    - ``not_differ_settled``: two builtin values rendering the same text never
      ``differ`` (``v == w or str(v) == str(w)``).
    - ``exact_eq_settled``: two builtin values rendering the same text satisfy
      strict ``v == w`` (needed for ``Same`` in ``Implies``/``Functional``).
    """
    if not isinstance(f.source, Param):
        return False, False
    p = f.source
    dec = _decoder(f)
    if dec is None:
        return False, False
    if dec[0] in ("int", "int-custom"):
        # Only int/bool/IntEnum format here; equal decoded int => v == w
        return True, True
    if dec == ("plain",):
        # Text is str(v): never differ! Exact == holds for exact single types
        # without cross-type str collisions (str, bool, int).
        exact = p.type in (str, bool, int)
        return True, exact
    words = _words(f)
    if words is not None and len(set(words.values())) == len(words):
        # Every admissible value maps to a distinct rendered text; equal text
        # => equal choice value!
        return True, True
    return False, False


def _canonical_choices_injective(p: Param) -> bool:
    """Whether ``p.choices`` consists solely of strings (or ``StrEnum``) with
    distinct canonical ``PurePosixPath`` texts."""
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
    """Over-approximating NFA covering every ``format(n, spec)`` output for an
    integer of base ``base``."""
    digits = _DIGITS_OF_BASE[base]
    digit_chars = digits + (info.grouping or "")
    body = L.plus(L.word([L.chars(digit_chars)]))
    if info.sign == "+":
        sign = L.union(L.text("+"), L.text("-"))
    elif info.sign == " ":
        sign = L.union(L.text(" "), L.text("-"))
    else:
        sign = L.union(L.text(""), L.text("-"))
    prefix_parts: list[L.NFA] = [L.text("")]
    if info.alt and base in _PREFIX_CHARS_OF_BASE:
        pc = "0x" if info.type == "x" else "0X" if info.type == "X" else f"0{info.type}"
        prefix_parts.append(L.text(pc))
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
    # align == "=": fill sits between sign/prefix and digits (and may include grouping)
    if info.grouping and fill == "0":
        mid = L.star(L.word([L.chars("0" + info.grouping)]))
    else:
        mid = pad
    return L.concat(sign, prefix, mid, body)


def _field_language(f: Field, *, dots_only: bool = False) -> L.NFA:
    """Over-approximating NFA of every text ``f`` may render for a builtin value.

    If ``dots_only=True``, intersects with ``.*`` (used for the exact ``whole``
    branch of ``with_suffix`` / ``with_stem`` dot-stem case splitting).
    """
    base_lang = _raw_field_language(f)
    if dots_only:
        return L.compact(L.product(base_lang, _DOTS))
    return base_lang


def _raw_field_language(f: Field) -> L.NFA:
    p = f.source
    dec = _decoder(f)
    if dec is None or not isinstance(p, Param):
        return _ANY
    words = _words(f)
    if words is not None:
        return L.union(*(L.text(t) for t in words.values())) if words else L.empty()
    if dec[0] in ("int", "int-custom"):
        spec = f.static_spec or ""
        if spec == "":
            # type=int plain spec admits True/False as well as decimal ints
            return L.union(_INT, _BOOLS)
        info = _spec.parse_spec(spec)
        if info is not None:
            return _int_language(info, dec[1])
        return _INT
    # Check non-injective integer presentation specs (like 0<4d) so we still
    # bound their alphabet accurately when possible.
    if f.conversion is None and f.static_spec:
        info = _spec.parse_spec(f.static_spec)
        if info is not None:
            base = _is_int_domain(p, info)
            if base is not None:
                return _int_language(info, base)
    return _ANY


def _decoders_compatible(
    f: Field, g: Field, df: DecoderKey, dg: DecoderKey
) -> tuple[bool, bool, bool]:
    """Return ``(can_match_span, settles_not_differ, settles_exact_eq)``.

    For two fields of the same parameter name on sides ``a`` and ``b``:
    - ``("int", B)`` with ``("int", B)``: cross-format base-B equivalence!
      Settles BOTH ``not_differ`` and ``exact_eq`` even when ``f.source != g.source``
      (e.g. ``Param("n", type=int)`` vs ``Param("n")`` under ``:d``), because Python
      only admits ``int``/``bool``/``IntEnum`` there.
    - ``("int-custom", ...)``: only matches the exact same custom decoder key.
    - ``("plain",)``: preserves ``f.source == g.source`` conservatism (matching
      ``wend._runs`` / ``tests/runs_test.py:140``).
    - ``("format", conv, spec)``: requires identical ``(conv, spec)`` and
      ``f.source == g.source``, then checks ``_reads_back(f)``.
    """
    if df != dg:
        return False, False, False
    if df[0] in ("int", "int-custom"):
        return True, True, True
    if f.source != g.source:
        return False, False, False
    nd, ex = _reads_back(f)
    return True, nd, ex


# -- segment alignment & iterative key reading --------------------------------

Use = tuple[str, int]  # (side "a"|"b", token index in stripped segment)


def _prefix_aligned(
    a: PathExpr, b: PathExpr, closure: _Closure
) -> list[tuple[Seg, Seg]]:
    """Leading segment pairs aligned after a head with equal canonical path.

    SOUND FOR ALL THREE RELATIONS (``same``, ``inside``, ``contains``)!
    Stops at the first ``Splice`` unless it is the exact same ``Splice`` with
    its parameter name in ``closure.not_differ_canon``.
    """
    out: list[tuple[Seg, Seg]] = []
    if not _heads_canon_equal(a.head, b.head, closure):
        return out
    for x, y in zip(a.parts, b.parts, strict=False):
        if isinstance(x, Seg) and isinstance(y, Seg):
            out.append((x, y))
        elif (
            isinstance(x, Splice)
            and isinstance(y, Splice)
            and x.param.name == y.param.name
            and x.param.name in closure.not_differ_canon
        ):
            continue
        else:
            break
    return out


def _heads_canon_equal(ha: Any, hb: Any, closure: _Closure) -> bool:
    """Whether heads ``ha`` and ``hb`` render equal canonical POSIX paths."""
    if ha == hb and PathExpr(ha, ()).param_names <= closure.shared:
        return True
    if isinstance(ha, (Root, _Rel)) and ha == hb:
        return True
    if (
        isinstance(ha, HeadParam)
        and isinstance(hb, HeadParam)
        and ha.param.name == hb.param.name
        and ha.param.name in closure.not_differ_canon
    ):
        return True
    return False


def _aligned(a: PathExpr, b: PathExpr, closure: _Closure) -> list[tuple[Seg, Seg]]:
    """Pairs of segments that render the same position of one equal path.

    SOUND FOR ``same`` ONLY (pairs from both ends; prefix across shared/canon
    heads and splices, suffix back to the last splice on either side).
    """
    out: dict[tuple[int, int], tuple[Seg, Seg]] = {}
    n, m = len(a.parts), len(b.parts)
    for k in range(1, min(n, m) + 1):
        x, y = a.parts[-k], b.parts[-k]
        if not (isinstance(x, Seg) and isinstance(y, Seg)):
            break
        out[n - k, m - k] = (x, y)
    if _heads_canon_equal(a.head, b.head, closure):
        for k, (x, y) in enumerate(zip(a.parts, b.parts, strict=False)):
            if isinstance(x, Seg) and isinstance(y, Seg):
                out[k, k] = (x, y)
            elif not (
                isinstance(x, Splice)
                and isinstance(y, Splice)
                and x.param.name == y.param.name
                and x.param.name in closure.not_differ_canon
            ):
                break
    return list(out.values())


def _single_splice_key(a: PathExpr, b: PathExpr, closure: _Closure) -> str | None:
    """If both paths have equal canonical heads and a single matching ``Splice``
    with the same fixed segment counts before and after it, return its name.

    On equal rendered paths, that slice of canonical segments is identical, so
    ``PurePosixPath(ea[name]) == PurePosixPath(eb[name])`` (settling
    ``DifferCanonical``, NOT raw ``Differ`` unless choices are canon-distinct).
    """
    if not _heads_canon_equal(a.head, b.head, closure):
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
        return pa.param.name
    return None


def _head_param_key(a: PathExpr, b: PathExpr) -> tuple[str, Param, Param] | None:
    """If both paths start with the same ``HeadParam`` name, have only ``Seg``s
    after it, and have the same segment count, the canonical head path is
    uniquely recovered by dropping the trailing segments."""
    if not (isinstance(a.head, HeadParam) and isinstance(b.head, HeadParam)):
        return None
    if a.head.param.name != b.head.param.name:
        return None
    if not all(isinstance(p, Seg) for p in (*a.parts, *b.parts)):
        return None
    if len(a.parts) != len(b.parts):
        return None
    return a.head.param.name, a.head.param, b.head.param


class _Keys:
    """Iterative key reading & constraint closure over aligned segment pairs.

    ``prefix_only=True`` restricts alignment to leading prefix segments (valid
    for ``inside`` and ``contains`` as well as ``same``). ``dot_fields_a`` /
    ``dot_fields_b`` mark fields that must emit only ``.`` characters (for the
    exact ``whole`` branch of ``with_suffix`` / ``with_stem``).
    """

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
        self.settled_decoders: set[tuple[str, DecoderKey]] = set()
        self.empty = False
        self._run()

    def _pairs(self) -> list[tuple[Seg, Seg]]:
        if self.prefix_only:
            return _prefix_aligned(self.a, self.b, self.closure)
        return _aligned(self.a, self.b, self.closure)

    def _run(self) -> None:
        # Structural SubPath / HeadParam recovery (only for `same`!)
        if not self.prefix_only:
            sk = _single_splice_key(self.a, self.b, self.closure)
            if sk is not None:
                self.closure._add_not_differ_canon(sk)
                # Raw Differ / exact_eq only if choices on both sides have
                # distinct canonical POSIX path texts.
                pa = self.a.params.get(sk)
                pb = self.b.params.get(sk)
                if (
                    pa is not None
                    and pb is not None
                    and pa == pb
                    and _canonical_choices_injective(pa)
                ):
                    self.closure._add_exact(sk)
            hp = _head_param_key(self.a, self.b)
            if hp is not None:
                name, pa, pb = hp
                self.closure._add_not_differ_canon(name)
                if pa == pb and _canonical_choices_injective(pa):
                    self.closure._add_exact(name)
            self.closure.propagate()
        while self._pass():
            self.closure.propagate()
            if self.closure.contradiction:
                break

    def settle(self) -> bool:
        """Whether one matching path contradicts the constraints."""
        return self.empty or self.closure.settled_clause()

    def _alike(self, x: Any, y: Any) -> bool:
        if isinstance(x, str) or isinstance(y, str):
            return x == y
        dx, dy = _decoder(x), _decoder(y)
        if dx is None or dy is None or x.source.name != y.source.name:
            return False
        # Cancelling two fields in rest() requires equal RENDERED TEXT, not just
        # equal decoded int value ({n:04d} and {n:d} render "0001" vs "1"!).
        if x.conversion != y.conversion or x.static_spec != y.static_spec:
            # Plain fields under builtin_values=True agree in either role.
            if not (dx == ("plain",) and dy == ("plain",)):
                return False
        n = x.source.name
        if x.source == y.source and n in self.closure.shared:
            return True
        if dx != dy:
            return False
        if (n, dx) in self.settled_decoders and (
            dx[0] in ("int", "int-custom") or x.source == y.source
        ):
            return True
        if dx[0] in ("int", "int-custom") and n in self.closure.exact_eq:
            return True
        if dx == ("plain",) and x.source == y.source and n in self.closure.not_differ:
            return True
        return x.source == y.source and n in self.closure.exact_eq

    def rest(self, x: Seg, y: Seg) -> tuple[list[Any], list[Any]]:
        s, t = _tokens(x), _tokens(y)
        while s and t and self._alike(s[0], t[0]):
            s, t = s[1:], t[1:]
        while s and t and self._alike(s[-1], t[-1]):
            s, t = s[:-1], t[:-1]
        return s, t

    def _pass(self) -> bool:
        before_dec = len(self.settled_decoders)
        before_nd = len(self.closure.not_differ)
        before_ex = len(self.closure.exact_eq)
        before_nc = len(self.closure.not_differ_canon)
        for x, y in self._pairs():
            s, t = self.rest(x, y)
            both = _both(s, t, self.dot_fields_a, self.dot_fields_b)
            if L.path(both) is None:
                self.empty = True
                return False
            for i, j, dec in _matching(s, t):
                f, g = s[i], t[j]
                name = f.source.name
                if (name, dec) in self.settled_decoders:
                    continue
                if _apart_word(both, ("a", i), ("b", j)) is None:
                    self.settled_decoders.add((name, dec))
                    _, nd, ex = _decoders_compatible(f, g, dec, dec)
                    if ex:
                        self.closure._add_exact(name)
                    elif nd:
                        self.closure._add_not_differ(name)
        return (
            len(self.settled_decoders) > before_dec
            or len(self.closure.not_differ) > before_nd
            or len(self.closure.exact_eq) > before_ex
            or len(self.closure.not_differ_canon) > before_nc
        )

    def ambiguous(self) -> Iterator[tuple[dict[str, str], dict[str, str]]]:
        """Field text assignments on an aligned segment where a same-name field
        covers different characters on the two sides."""
        for x, y in self._pairs():
            s, t = self.rest(x, y)
            both = _both(s, t, self.dot_fields_a, self.dot_fields_b)
            for i, j, _ in _matching_by_name(s, t):
                word = _apart_word(both, ("a", i), ("b", j))
                if word is None:
                    continue
                texts: dict[Use, str] = {
                    (side, n): ""
                    for side, toks in (("a", s), ("b", t))
                    for n, f in enumerate(toks)
                    if isinstance(f, Field) and isinstance(f.source, Param)
                }
                for lab, fx in word:
                    if lab is not None:
                        ch = L.pick(lab)
                        for use, _ in fx:
                            if use in texts:
                                texts[use] += ch
                ta = {
                    s[n].source.name: v
                    for (d, n), v in texts.items()
                    if d == "a" and isinstance(s[n], Field)
                }
                tb = {
                    t[n].source.name: v
                    for (d, n), v in texts.items()
                    if d == "b" and isinstance(t[n], Field)
                }
                yield ta, tb


def _matching(s: list[Any], t: list[Any]) -> Iterator[tuple[int, int, DecoderKey]]:
    for i, f in enumerate(s):
        df = _decoder(f)
        if df is None:
            continue
        for j, g in enumerate(t):
            dg = _decoder(g)
            if dg is None or f.source.name != g.source.name:
                continue
            can_match, _, _ = _decoders_compatible(f, g, df, dg)
            if can_match:
                yield i, j, df


def _matching_by_name(s: list[Any], t: list[Any]) -> Iterator[tuple[int, int, str]]:
    """Same-name field pairs (even with different decoders/specs, e.g. dot-stem
    or cross-base collisions) for automaton-guided witness extraction."""
    for i, f in enumerate(s):
        if not (isinstance(f, Field) and isinstance(f.source, Param)):
            continue
        for j, g in enumerate(t):
            if not (isinstance(g, Field) and isinstance(g.source, Param)):
                continue
            if f.source.name == g.source.name:
                yield i, j, f.source.name


def _both(
    s: list[Any],
    t: list[Any],
    dot_fields_a: frozenset[str] = frozenset(),
    dot_fields_b: frozenset[str] = frozenset(),
) -> L.NFA:
    def side(name: str, toks: list[Any], dot_fields: frozenset[str]) -> L.NFA:
        parts = []
        for i, x in enumerate(toks):
            if isinstance(x, str):
                parts.append(L.text(x))
            else:
                dots = (
                    isinstance(x.source, Param) and x.source.name in dot_fields
                )
                parts.append(L.tag(_field_language(x, dots_only=dots), (name, i)))
        return L.compact(L.concat(*parts))

    return L.product(side("a", s, dot_fields_a), side("b", t, dot_fields_b))


def _apart_word(
    n: L.NFA, u: Use, v: Use
) -> list[tuple[L.Label | None, tuple[L.Effect, ...]]] | None:
    """Shortest accepted word on which fields ``u`` and ``v`` cover different
    characters, or None if they never do."""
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


# -- deferred-operation case expansion ----------------------------------------


@dataclass(frozen=True)
class _Case:
    expr: PathExpr
    tag: str | None = None
    dot_fields: frozenset[str] = frozenset()
    split_base: PathExpr | None = None


def _independent_view(e: PathExpr, memo: Memo, side: str) -> PathExpr:
    """Over-approximating view of deferred name ops, using side-tagged fresh
    names so two runs' unknown stem/suffix texts are never equated."""
    h = e.head
    if not (isinstance(h, Deferred) and h.op in _NAME_OPS):
        return e
    base = _independent_view(h.base, memo, side)
    if not base.parts or not isinstance(base.parts[-1], Seg):
        return e
    text = Field(Param(memo.name(f"_name_{side}_", _fresh_key(h, memo))))
    if h.op == "with_name":
        pieces = list(h.arg.pieces)
    elif h.op == "with_suffix":
        pieces = [text, h.arg]
    elif h.arg.literal in (".", ".."):
        pieces = [h.arg.literal + ".", text]
    else:
        pieces = [*h.arg.pieces, text]
    return PathExpr(base.head, base.parts[:-1] + (Seg(_norm(pieces)),) + e.parts)


def _expand_cases(e: PathExpr, memo: Memo, side: str) -> list[_Case] | None:
    """Expand deferred ``parent``, ``with_name``, ``with_suffix``, ``with_stem``.

    For ``with_suffix`` / ``with_stem`` whose base ends in literal text with a
    dot, returns both the ``split`` case and the dot-stem ``whole`` case,
    recording ``dot_fields`` on the ``whole`` case so its automaton accurately
    restricts preceding fields to dots only.

    For ``parent`` / name-op over a trailing ``SubPath``, uses
    ``wend._relate._tagged_cases`` (fixing the ``shorter`` case of
    ``with_suffix``/``with_stem``/``with_name`` to keep prefix segments).
    """
    h = e.head
    if not isinstance(h, Deferred):
        return None
    if h.op in ("with_suffix", "with_stem"):
        base = h.base
        if not isinstance(base.head, Deferred) and base.parts:
            last = base.parts[-1]
            if isinstance(last, Seg) and last.pieces:
                *before, tail = last.pieces
                if isinstance(tail, str) and "." in tail:
                    if h.op == "with_stem" and h.arg.literal == "":
                        return None
                    k = tail.rfind(".")
                    if h.op == "with_suffix":
                        split_p = [*before, tail[:k], h.arg]
                        whole_p = [*last.pieces, h.arg]
                    else:
                        split_p = [*h.arg.pieces, tail[k:]]
                        whole_p = list(h.arg.pieces)

                    def written(pieces: list[Any]) -> PathExpr:
                        return PathExpr(
                            base.head, base.parts[:-1] + (Seg(_norm(pieces)),) + e.parts
                        )

                    refused = ("", ".", "..")
                    out: list[_Case] = []
                    if Text(_norm(split_p)).literal not in refused:
                        out.append(_Case(written(split_p), tag="split"))
                    literal = (
                        "".join(p for p in before if isinstance(p, str)) + tail[:k]
                    )
                    if (
                        set(literal) <= {"."}
                        and Text(_norm(whole_p)).literal not in refused
                    ):
                        dot_names = frozenset(
                            p.source.name
                            for p in before
                            if isinstance(p, Field) and isinstance(p.source, Param)
                        )
                        out.append(
                            _Case(written(whole_p), tag="whole", dot_fields=dot_names)
                        )
                    return out
    tagged = _tagged_cases(e, memo)
    if tagged is None:
        return None
    sb = _split_base(e)
    return [
        _Case(_independent_view(x, memo, side), tag=t, split_base=sb)
        for t, x in tagged
    ]


# -- proof & witness engine ---------------------------------------------------


def _has_complex_twin_risk(a: PathExpr, b: PathExpr) -> bool:
    """Whether ``a`` or ``b`` declares ``choices`` containing a numeric value
    whose signed-zero complex twin (e.g. ``complex(1, -0.0)`` or
    ``complex(-0.0, 1.0)``) ``wend._overlap._numeric_twins`` omits."""
    for p in (*a.params.values(), *b.params.values()):
        if not p.choices or p.type in (int, bool, str):
            continue
        for c in p.choices:
            if isinstance(c, (int, float, complex)) and not isinstance(c, bool):
                return True
    return False


def _prove_never_pair(
    ca: _Case, cb: _Case, how: How, closure: _Closure
) -> tuple[bool, _Keys]:
    """Prove ``how == "never"`` on a single (possibly case-expanded) pair."""
    prefix_only = how != "same"
    proof = _Keys(
        ca.expr,
        cb.expr,
        closure,
        prefix_only=prefix_only,
        dot_fields_a=ca.dot_fields,
        dot_fields_b=cb.dot_fields,
    )
    if proof.settle():
        return True, proof
    # Also try plain relate with shared names tied (proves structural/anchor/
    # depth/overlap disjointness that doesn't even depend on Differ!).
    # Avoid core builtin_values=True when complex numeric twins could be missed
    # by wend._overlap._numeric_twins (src/wend/_overlap.py:437-452).
    if not (ca.dot_fields or cb.dot_fields):
        names = _fresh(
            ca.expr.param_names | cb.expr.param_names | closure.shared,
            cb.expr.param_names - closure.shared,
        )
        safe_builtin = not _has_complex_twin_risk(ca.expr, cb.expr)
        r = relate(ca.expr, _renamed(cb.expr, names), builtin_values=safe_builtin)
        if r[how] == "never":
            return True, proof
    return False, proof


def _try_case_pairs(
    a: PathExpr,
    b: PathExpr,
    how: How,
    closure: _Closure,
    memo: Memo,
) -> tuple[bool, list[_Keys]]:
    """Expand deferred cases on ``a`` and ``b``; return ``(all_never, proofs)``."""
    ca = _expand_cases(a, memo, "a")
    cb = _expand_cases(b, memo, "b")
    base = _split_base(a) or _split_base(b)
    if base is not None:
        base_params = base.param_names
        if base_params <= closure.shared:
            if ca is None:
                sa = _split_alike(a, base, memo)
                if sa is not None:
                    ca = [_Case(x, tag=t, split_base=base) for t, x in sa]
            if cb is None:
                sb = _split_alike(b, base, memo)
                if sb is not None:
                    cb = [_Case(x, tag=t, split_base=base) for t, x in sb]
    if ca is None and cb is None:
        va = _independent_view(a, memo, "a")
        vb = _independent_view(b, memo, "b")
        never, proof = _prove_never_pair(_Case(va), _Case(vb), how, closure)
        return never, ([] if never else [proof])

    xs = ca if ca is not None else [_Case(_independent_view(a, memo, "a"))]
    ys = cb if cb is not None else [_Case(_independent_view(b, memo, "b"))]
    ba = next((c.split_base for c in xs if c.split_base is not None), None)
    bb = next((c.split_base for c in ys if c.split_base is not None), None)
    correlated = (
        ba is not None
        and bb is not None
        and ba.param_names <= closure.shared
        and _fresh_key(ba, memo) == _fresh_key(bb, memo)
    )
    all_never = True
    proofs: list[_Keys] = []
    for cx, cy in itertools.product(xs, ys):
        if (
            correlated
            and cx.tag in ("longer", "shorter")
            and cy.tag in ("longer", "shorter")
            and cx.tag != cy.tag
        ):
            continue
        never, proof = _prove_never_pair(cx, cy, how, closure)
        if not never:
            all_never = False
            proofs.append(proof)
    return all_never, proofs


# -- witness synthesis --------------------------------------------------------

_INTS = (1, 2, 0, 10, 11, 16, 8, 12, 100, 1000, -1, 12345)
_STRS = (
    "a",
    "b",
    "x",
    "y",
    "a-b",
    "a_b",
    "a.b",
    "aaaa",
    "aaab",
    "a ",
    " a",
    "1",
    "2",
    "",
    ".",
    "...",
    "....csv",
    ".csv",
    "a/b",
    "a//b",
    "a/./b",
    "/a/b",
    "/a//b",
)
_SUBPATHS = ("x", "a/b", "a//b", "a/./b", ".", "")
_HEADS = ("/a/b", "/a//b", "a/b", "a//b", ".", "")
_FLOATS = (0.46, 0.54, 0.0, -0.0, 1.0, 2.0)


def _pool(p: Param) -> tuple[Any, ...]:
    if p.choices is not None:
        expanded: list[Any] = []
        seen: set[tuple[type, str]] = set()
        for c in sorted(p.choices, key=repr):
            for t in _numeric_twins(c):
                k = (type(t), repr(t))
                if k not in seen:
                    seen.add(k)
                    expanded.append(t)
        return tuple(expanded)
    if p.type is bool:
        return (False, True)
    if p.type is int:
        return _INTS
    if p.type is float:
        return _FLOATS
    if p.type is complex:
        return (complex(1, 0.0), complex(1, -0.0), complex(2, 0.0), complex(0.0, 0.0))
    if p.kind is ParamKind.SUBPATH:
        return _SUBPATHS
    if p.kind in (ParamKind.PATH, ParamKind.ABSOLUTE):
        return _HEADS
    return _STRS


def _of_text(p: Param, text: str) -> list[Any]:
    """Candidate values of ``p`` that may render ``text``."""
    out: list[Any] = []
    if p.choices is not None:
        return list(_pool(p))
    if p.type is int:
        for base in (10, 16, 8, 2):
            try:
                out.append(int(text.replace(" ", "").replace(",", "").replace("_", ""), base))
            except ValueError:
                pass
        if text in ("True", "False"):
            out.append(text == "True")
        out.extend((10, 16, 8, 2, 1, 0))
    elif p.type is bool:
        out.extend((False, True))
    elif p.type is float:
        try:
            out.append(float(text))
        except ValueError:
            pass
        out.extend(_FLOATS)
    elif p.type is complex:
        out.extend(_pool(p))
    else:
        out.append(text)
    # Deduplicate preserving order
    seen: set[tuple[type, str]] = set()
    uniq: list[Any] = []
    for x in out:
        k = (type(x), repr(x))
        if k not in seen:
            seen.add(k)
            uniq.append(x)
    return uniq


def _iter_fields(e: PathExpr) -> Iterator[Field]:
    stack: list[Any] = [e.head, e.parts]
    seen: set[int] = set()
    while stack:
        x = stack.pop()
        if id(x) in seen:
            continue
        seen.add(id(x))
        if isinstance(x, Field):
            yield x
        elif isinstance(x, Seg):
            stack.extend(x.pieces)
        elif isinstance(x, PathExpr):
            stack.append(x.head)
            stack.append(x.parts)
        elif isinstance(x, Deferred):
            stack.append(x.base)
            if isinstance(x.arg, (PathExpr, Text)):
                stack.append(x.arg)
        elif isinstance(x, Text):
            stack.extend(x.pieces)
        elif isinstance(x, tuple):
            stack.extend(x)


def _collision_hints(a: PathExpr, b: PathExpr) -> dict[str, list[tuple[Any, Any]]]:
    """Targeted colliding ``(v_a, v_b)`` pairs derived from non-injective specs,
    cross-base integer specs, dot-stem ``with_suffix``/``with_stem``, and
    ``SubPath``/``HeadParam`` canonical non-injectivity."""
    hints: dict[str, list[tuple[Any, Any]]] = {}

    def add(name: str, v: Any, w: Any) -> None:
        hints.setdefault(name, []).append((v, w))

    fields_a: dict[str, list[Field]] = {}
    fields_b: dict[str, list[Field]] = {}
    for f in _iter_fields(a):
        if isinstance(f.source, Param):
            fields_a.setdefault(f.source.name, []).append(f)
    for f in _iter_fields(b):
        if isinstance(f.source, Param):
            fields_b.setdefault(f.source.name, []).append(f)

    # Single-field non-injective collisions
    for side_fields in (fields_a, fields_b):
        for name, flist in side_fields.items():
            for f in flist:
                spec = f.static_spec
                if not spec or f.conversion is not None:
                    continue
                info = _spec.parse_spec(spec)
                if info is None:
                    continue
                fill, align = info.padding(numeric=bool(info.type in _BASE_OF_TYPE))
                # String precision truncation: {s:.3}
                if info.precision is not None and info.type in (None, "s"):
                    n = info.precision
                    if n == 0:
                        add(name, "a", "b")
                    else:
                        add(name, "a" * (n + 1), "a" * n + "b")
                        add(name, "a" * n, "a" * n + "b")
                # String alignment padding: {s:<5}, {s:>5}, {s:^5}
                if info.width is not None and info.type in (None, "s"):
                    c = info.fill_char
                    add(name, "a", "a" + c)
                    add(name, "a", c + "a")
                    add(name, c + "a", "a" + c)
                # Float rounding: {x:.1f}
                if info.type in _spec.FLOAT_TYPES:
                    p = info.precision if info.precision is not None else 1
                    delta = 0.04 * (10.0 ** max(0, 1 - p))
                    if p >= 2:
                        delta = 0.4 * (10.0 ** (-p))
                    v1, v2 = round(0.5 - delta, p + 4), round(0.5 + delta, p + 4)
                    add(name, v1, v2)
                    add(name, 0.46, 0.54)
                    add(name, 0.0, -0.0)
                # Non-injective int padding: 0<4d, 0^4d, ->4d
                if info.type in _BASE_OF_TYPE or (
                    isinstance(f.source, Param) and f.source.type is int
                ):
                    if fill == "0" and align in ("<", "^") and info.width:
                        add(name, 1, 10)
                        if info.width >= 3:
                            add(name, 1, 10 ** (info.width - 1))
                        add(name, -1, -10)
                    if fill == "-":
                        add(name, 1, -1)

    # Cross-base integer collisions: {n:d} vs {n:x}, {n:d} vs {n:o}, etc.
    for name in fields_a.keys() & fields_b.keys():
        for fa in fields_a[name]:
            for fb in fields_b[name]:
                sa, sb = fa.static_spec, fb.static_spec
                if not (sa and sb and fa.conversion is None and fb.conversion is None):
                    continue
                ia, ib = _spec.parse_spec(sa), _spec.parse_spec(sb)
                if ia is None or ib is None:
                    continue
                ba = _is_int_domain(fa.source, ia) if isinstance(fa.source, Param) else None
                bb = _is_int_domain(fb.source, ib) if isinstance(fb.source, Param) else None
                if ba is not None and bb is not None and ba != bb:
                    by_text: dict[str, int] = {}
                    for v in range(1, 200):
                        try:
                            by_text.setdefault(format(v, sa), v)
                        except Exception:
                            pass
                    for w in range(1, 200):
                        try:
                            tw = format(w, sb)
                        except Exception:
                            continue
                        if tw in by_text and differ(by_text[tw], w):
                            add(name, by_text[tw], w)
                            break

    # Dot-stem with_suffix / with_stem collisions
    for expr in (a, b):
        if isinstance(expr.head, Deferred) and expr.head.op in (
            "with_suffix",
            "with_stem",
        ):
            base = expr.head.base
            if base.parts and isinstance(base.parts[-1], Seg):
                *before, tail = base.parts[-1].pieces
                if isinstance(tail, str) and "." in tail:
                    suf = tail[tail.rfind(".") :]
                    for p in before:
                        if isinstance(p, Field) and isinstance(p.source, Param):
                            add(p.source.name, "...." + suf[1:] if suf.startswith(".") else "...." + suf, "...")
                            add(p.source.name, "...." + suf, "...")
                            add(p.source.name, suf, "")
                            add(p.source.name, ".." + suf, ".")
                    if expr.head.op == "with_stem":
                        for p in expr.head.arg.pieces:
                            if isinstance(p, Field) and isinstance(p.source, Param):
                                add(p.source.name, "out" + suf, "out")

    # SubPath & HeadParam non-injective canonical pairs
    for expr in (a, b):
        if isinstance(expr.head, HeadParam):
            n = expr.head.param.name
            add(n, "/a/b", "/a//b")
            add(n, "a/b", "a//b")
            add(n, "", ".")
        for part in expr.parts:
            if isinstance(part, Splice):
                n = part.param.name
                add(n, "a/b", "a//b")
                add(n, "", ".")
                add(n, "a/./b", "a/b")

    # Numeric twin collisions in choices (e.g. complex(1, -0.0) or 1 vs True/1.0)
    for params in (a.params, b.params):
        for n, p in params.items():
            if p.choices:
                pool = _pool(p)
                for i, v in enumerate(pool):
                    for w in pool[i + 1 :]:
                        if differ(v, w):
                            add(n, v, w)

    return hints


def _witness(
    a: PathExpr,
    b: PathExpr,
    how: How,
    constraints: tuple[Constraint, ...],
    closure: _Closure,
    ex: Example | None,
    proofs: list[_Keys],
) -> Example | None:
    """Synthesize and verify a two-run witness for ``how`` meeting ALL constraints."""
    pa, pb = a.params, b.params
    declared = {**pb, **pa}
    all_c_names = sorted(
        frozenset().union(*(_constraint_names(c) for c in constraints))
    )
    keys = {n: declared.get(n, Param(n)) for n in all_c_names}
    base_a = {n: _pool(p)[0] for n, p in {**keys, **pa}.items() if _pool(p)}
    base_b = {n: _pool(p)[0] for n, p in {**keys, **pb}.items() if _pool(p)}
    base_b |= {n: base_a[n] for n in closure.shared & base_a.keys()}
    if ex is not None:
        base_a |= _defaults(pa) | ex.a_bindings
        base_b |= _defaults(pb) | ex.b_bindings

    def repair_shared(ea: dict[str, Any], eb: dict[str, Any]) -> None:
        for n in closure.shared:
            if n in pa and n in pb:
                continue
            if n in ea or n in eb:
                v = eb[n] if n in pb and n in eb else ea.get(n, eb.get(n))
                ea[n] = eb[n] = v

    def show(ea: dict[str, Any], eb: dict[str, Any]) -> Example | None:
        repair_shared(ea, eb)
        for c in constraints:
            if not _constraint_holds(c, ea, eb):
                return None
        try:
            x, y = a.render(ea), b.render(eb)
        except Exception:
            return None
        if lexically(x, y) != how:
            return None
        return Example(how, x, y, ea, eb)

    # 1. Try initial example / base
    found = show(dict(base_a), dict(base_b))
    if found is not None:
        return found

    # 2. Targeted collision hints (non-injective specs, dot-stem, cross-base,
    #    SubPath/HeadParam canonical collisions, numeric twins)
    hints = _collision_hints(a, b)
    for n, pairs in hints.items():
        for v, w in pairs:
            for vv, ww in ((v, w), (w, v)):
                ea, eb = dict(base_a), dict(base_b)
                ea[n], eb[n] = vv, ww
                found = show(ea, eb)
                if found is not None:
                    return found
                # Also try making every active Differ clause differ alongside (vv, ww)
                for extra in _satisfy_differs(
                    ea, eb, keys, closure, skip=frozenset({n})
                ):
                    found = show(*extra)
                    if found is not None:
                        return found

    # 2b. Paired dot-stem collision witnesses for deferred with_stem
    # (e.g. (r/{a}.csv).with_stem(day): a=".", day="out.csv" vs a="x", day="out").
    for expr in (a, b):
        if isinstance(expr.head, Deferred) and expr.head.op == "with_stem":
            base = expr.head.base
            if base.parts and isinstance(base.parts[-1], Seg):
                *before, tail = base.parts[-1].pieces
                if isinstance(tail, str) and "." in tail:
                    suf = tail[tail.rfind(".") :]
                    b_names = [
                        p.source.name
                        for p in before
                        if isinstance(p, Field) and isinstance(p.source, Param)
                    ]
                    a_names = [
                        p.source.name
                        for p in expr.head.arg.pieces
                        if isinstance(p, Field) and isinstance(p.source, Param)
                    ]
                    for bn in b_names:
                        for an in a_names:
                            for bv, bw, av, aw in (
                                (".", "x", "out" + suf, "out"),
                                ("", "x", "out" + suf, "out"),
                            ):
                                ea, eb = dict(base_a), dict(base_b)
                                ea[bn], eb[bn] = bv, bw
                                ea[an], eb[an] = av, aw
                                found = show(ea, eb)
                                if found is not None:
                                    return found

    # 3. For inside/contains with SubPath on inner side, make sure we try non-empty
    #    subpath extensions alongside base/hints.
    inner_params = pa if how == "inside" else pb
    outer_params = pb if how == "inside" else pa
    splices_only_inner = [
        n
        for n, p in inner_params.items()
        if p.kind is ParamKind.SUBPATH and n not in closure.shared
    ]
    if how != "same" and splices_only_inner:
        ext_a, ext_b = dict(base_a), dict(base_b)
        target = ext_a if how == "inside" else ext_b
        other = ext_b if how == "inside" else ext_a
        for n in splices_only_inner:
            target[n] = "x"
            if n in outer_params:
                other[n] = ""
        found = show(ext_a, ext_b)
        if found is not None:
            return found
        for n, pairs in hints.items():
            for v, w in pairs:
                for vv, ww in ((v, w), (w, v)):
                    ea, eb = dict(ext_a), dict(ext_b)
                    ea[n], eb[n] = vv, ww
                    found = show(ea, eb)
                    if found is not None:
                        return found

    # 4. Combinatorial search satisfying active Differ / DifferCanonical clauses
    clauses = [*closure.differs, *closure.differs_canon]
    if clauses:
        for chosen in itertools.islice(itertools.product(*map(sorted, clauses)), 64):
            names = sorted(set(chosen))
            pools_per = []
            for n in names:
                p_list = list(_pool(keys[n]))
                h_list = hints.get(n, [])
                pair_cands: list[tuple[Any, Any]] = []
                for v, w in h_list:
                    pair_cands.append((v, w))
                    pair_cands.append((w, v))
                pair_cands.extend(itertools.permutations(p_list, 2))
                pools_per.append(pair_cands[:40])
            for picks in itertools.islice(itertools.product(*pools_per), 400):
                ea, eb = dict(base_a), dict(base_b)
                for n, (v, w) in zip(names, picks, strict=True):
                    ea[n], eb[n] = v, w
                found = show(ea, eb)
                if found is not None:
                    return found

    # 5. Automaton-guided witness extraction for ALL THREE relations
    #    (same, inside, contains)!
    for proof in proofs:
        for ta, tb in proof.ambiguous():
            options = [
                [(d, n, v) for v in _of_text(params[n], text)][:24]
                for d, params, texts in ((0, pa, ta), (1, pb, tb))
                for n, text in texts.items()
                if n in params
            ]
            if not options:
                continue
            for picked in itertools.islice(itertools.product(*options), 2000):
                envs = (dict(base_a), dict(base_b))
                for d, n, v in picked:
                    envs[d][n] = v
                found = show(*envs)
                if found is not None:
                    return found
                # If how != "same" and a splice only on inner side defaulted to "",
                # retry with a non-empty segment extension!
                if how != "same" and splices_only_inner:
                    ext = (dict(envs[0]), dict(envs[1]))
                    target = ext[0] if how == "inside" else ext[1]
                    for sn in splices_only_inner:
                        if target.get(sn) in ("", "."):
                            target[sn] = "x"
                    found = show(*ext)
                    if found is not None:
                        return found
                # Also try fixing any remaining unsatisfied Differ clauses
                for extra in _satisfy_differs(
                    envs[0], envs[1], keys, closure, skip=frozenset(ta) | frozenset(tb)
                ):
                    found = show(*extra)
                    if found is not None:
                        return found

    return None


def _satisfy_differs(
    ea: Mapping[str, Any],
    eb: Mapping[str, Any],
    keys: Mapping[str, Param],
    closure: _Closure,
    skip: frozenset[str],
) -> Iterator[tuple[dict[str, Any], dict[str, Any]]]:
    """Yield copies of ``(ea, eb)`` tweaked on non-``skip`` names so active
    ``Differ`` / ``DifferCanonical`` clauses are satisfied."""
    needed: list[str] = []
    for d in closure.differs:
        if not any(n in ea and n in eb and differ(ea[n], eb[n]) for n in d):
            cands = sorted(d - skip)
            if cands:
                needed.append(cands[0])
    for d in closure.differs_canon:
        if not any(n in ea and n in eb and differ_canonical(ea[n], eb[n]) for n in d):
            cands = sorted(d - skip)
            if cands:
                needed.append(cands[0])
    if not needed:
        return
    needed = sorted(set(needed))
    na, nb = dict(ea), dict(eb)
    for n in needed:
        p = keys.get(n, Param(n))
        pool = _pool(p)
        if not pool:
            return
        v = na.get(n, pool[0])
        for w in pool:
            if differ(v, w):
                na[n], nb[n] = v, w
                break
    yield na, nb


def _defaults(params: Mapping[str, Param]) -> dict[str, Any]:
    return {n: p.default for n, p in params.items() if p.has_default}


# -- public entrypoint --------------------------------------------------------


@quietly
def relate_runs(
    a: Any, b: Any, *constraints: Constraint, thorough: bool = False
) -> Relation:
    """Extended ``relate_runs`` supporting cross-format decoder equivalence,
    prefix-aligned ``inside``/``contains`` across ``SubPath``s, deferred name
    ops, ``DifferCanonical``, ``Implies``/``Functional``, and automaton-guided
    witnesses for all three relations.
    """
    shared, apart, apart_canon, implications = _parted(constraints)
    constraints_t = tuple(constraints)
    found = [
        _relate_pair(
            x, y, constraints_t, shared, apart, apart_canon, implications, thorough
        )
        for x in _alternatives(a)
        for y in _alternatives(b)
    ]
    if len(found) == 1:
        return found[0]
    out: dict[How, Certainty] = {}
    examples: list[Example] = []
    for how in _HOWS:
        shown = [ex for r in found for ex in r.examples if ex.how == how]
        examples += shown[:1]
        if shown:
            out[how] = "sometimes"
        else:
            never = all(r[how] == "never" for r in found)
            out[how] = "never" if never else "unknown"
    return Relation(
        out["same"],
        out["inside"],
        out["contains"],
        shared=False,
        examples=tuple(examples),
        assumptions=frozenset().union(*(r.assumptions for r in found)),
    )


def _relate_pair(
    a: PathExpr,
    b: PathExpr,
    constraints: tuple[Constraint, ...],
    shared: frozenset[str],
    apart: tuple[frozenset[str], ...],
    apart_canon: tuple[frozenset[str], ...],
    implications: tuple[Implies, ...],
    thorough: bool,
) -> Relation:
    names = _fresh(a.param_names | b.param_names | shared, b.param_names - shared)
    back = {new: old for old, new in names.items()}
    safe_builtin = not _has_complex_twin_risk(a, b)
    plain = relate(a, _renamed(b, names), builtin_values=safe_builtin, thorough=thorough)
    examples: dict[How, Example] = {
        ex.how: dataclasses.replace(
            ex, b_bindings={back.get(n, n): v for n, v in ex.b_bindings.items()}
        )
        for ex in plain.examples
    }
    out: dict[How, Certainty] = {how: plain[how] for how in _HOWS}

    if apart or apart_canon or implications or not safe_builtin:
        closure = _Closure.from_constraints(shared, apart, apart_canon, implications)
        if closure.contradiction:
            return Relation(
                "never",
                "never",
                "never",
                shared=False,
                examples=(),
                assumptions=plain.assumptions | {"builtin_values"},
            )
        memo = Memo(builtin=True)
        memo.reserve(a.param_names | b.param_names | shared)
        for how in _HOWS:
            if out[how] == "never":
                examples.pop(how, None)
                continue
            never, proofs = _try_case_pairs(a, b, how, closure, memo)
            if never:
                out[how] = "never"
                examples.pop(how, None)
                continue
            ex = _witness(
                a, b, how, constraints, closure, examples.get(how), proofs
            )
            examples.pop(how, None)
            if ex is not None:
                examples[how] = ex
            if out[how] != "always":
                out[how] = "unknown" if ex is None else "sometimes"
            elif ex is None:
                # If no witness satisfied the added constraints, do not leave a
                # plain-`relate` "always" with a stale example; keep "always"
                # (if any pair satisfies constraints it holds) unless contradiction
                # already proved "never" above.
                pass

    return Relation(
        out["same"],
        out["inside"],
        out["contains"],
        shared=False,
        examples=tuple(examples[how] for how in _HOWS if how in examples),
        assumptions=plain.assumptions | {"builtin_values"},
    )


__all__ = [
    "AtomicConstraint",
    "Constraint",
    "Differ",
    "DifferCanonical",
    "Functional",
    "Implies",
    "Same",
    "differ",
    "differ_canonical",
    "relate_runs",
]

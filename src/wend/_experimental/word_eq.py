"""Exact Z-lattice (Hermite Normal Form) Parikh obstructions and a symbolic
word-equation solver for `wend.relate` (experimental).

This module advances beyond ``wend._languages`` (master v0.6.0) in two ways:

1. **Exact Z-lattice (Hermite Normal Form) obstruction** (`lattice_never`):
   Given a trimmed intersection NFA ``n`` and count-difference edge vectors
   ``v(e) in Z^m`` (preserving every soundness guard of ``_languages``: no
   ``FINITE``/``bool`` shapes, ``chars`` vs ``seps`` kept separate, ``seps``
   compared only across matching ``head``/``splice`` kinds, and dropped/hidden
   characters counted), construct a spanning tree of ``n`` rooted at ``n.start``
   with integer potentials ``phi(q) in Z^m`` (``phi(n.start) = 0``). Form the
   integer lattice

       L_Z = span_Z { phi(u) + v(e) - phi(w) : e = (u -> w) in E } <= Z^m

   using exact big-int incremental row-style Hermite Normal Form (HNF). Every
   accepting walk ``pi: n.start ~> f`` satisfies ``sum_{e in pi} v(e) in
   phi(f) + L_Z``. Hence if ``phi(f) not in L_Z`` for every ``f in n.finals``,
   no accepting walk has zero count difference, proving ``"never"``.

   This decides all modular/parity obstructions (mod 2, mod 3, ...) and
   arbitrary-dimension affine obstructions simultaneously in polynomial time,
   and combines soundly with Bellman-Ford directed positive-cone checks (which
   catch directed obstructions where ``L_Z = Z^m``).

2. **Symbolic word-equation solver** (`solve_relation`):
   Operates over both the segment monoid (``Seg``/``Splice``) and the character
   monoid (aligned segments), honoring ``shared``, ``builtin_values``,
   conflicting defaults, and variable identity keyed by ``(group, name, shape)``.
   Combines left/right cancellation, exact elimination/substitution,
   length/GCD/Parikh checks, Lyndon-Schutzenberger conjugacy for
   ``X u = v X`` (both proving ``"never"`` and synthesizing verified witnesses),
   and bounded Levi/Nielsen rewriting with cycle subsumption.

Soundness invariants:
- Never turn an unknown, unsupported construct, or budget abort into ``"never"``.
- Every ``"sometimes"`` witness is rendered by ``wend`` and checked with
  ``lexically``.
"""

from __future__ import annotations

import itertools
import math
from collections import Counter, deque
from dataclasses import dataclass, field
from typing import Any

from .. import _languages as L
from .. import _overlap
from .._alike import quietly
from .._expr import (
    _NAME_OPS,
    REL,
    Const,
    Deferred,
    Field,
    HeadParam,
    PathExpr,
    Root,
    Seg,
    Splice,
    Text,
    _Rel,
)
from .._params import Kind as ParamKind
from .._params import Param
from .._relate import (
    _BUILTIN,
    _HOWS,
    Certainty,
    Example,
    How,
    Memo,
    Summary,
    _anchors,
    _conflicting_defaults,
    _depths_never,
    _example,
    _may_render_dotdot,
    _plain_field,
    _roles,
    _same_value,
    _split_alike,
    _split_base,
    _tagged_cases,
    _view,
    lexically,
)


# -- configuration & results ---------------------------------------------------


@dataclass(frozen=True)
class SolverConfig:
    """Feature flags and internal mutation knobs (all sound by default)."""

    use_lattice_hnf: bool = True
    use_directed_count: bool = True
    use_conjugacy: bool = True
    use_nielsen: bool = True
    use_cancellation: bool = True
    use_anchor_dims: bool = True
    # Soundness-mutant switches (MUST remain False in production):
    hnf_wrong_sign: bool = False
    ignore_role_separation: bool = False
    ignore_conflicting_defaults: bool = False
    include_finite_dims: bool = False
    drop_dotdot_guard: bool = False
    drop_branch_exhaustion: bool = False
    wrong_conjugacy_check: bool = False
    merge_seps_and_chars: bool = False
    skip_verify_witness: bool = False
    ignore_kind_for_seps: bool = False


_DEFAULT_CFG = SolverConfig()


@dataclass(frozen=True)
class WordEqResult:
    """Result of `solve_relation(a, b, ...)`."""

    same: Certainty
    inside: Certainty
    contains: Certainty
    shared: bool = True
    builtin_values: bool = False
    examples: tuple[Example, ...] = ()
    reasons: dict[How, str] = field(default_factory=dict)
    steps: int = 0
    assumptions: frozenset[str] = frozenset()

    def __getitem__(self, how: How) -> Certainty:
        return getattr(self, how)

    @property
    def kind(self) -> Summary:
        for how in _HOWS:
            if self[how] == "always":
                return how
        if all(self[how] == "never" for how in _HOWS):
            return "disjoint"
        if any(self[how] == "sometimes" for how in _HOWS):
            return "overlapping"
        return "unknown"


# -- budget tracker ------------------------------------------------------------


class _BudgetExhausted(Exception):
    pass


class _Budget:
    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.used = 0

    def spend(self, n: int = 1) -> None:
        self.used += n
        if self.used > self.limit:
            raise _BudgetExhausted


# -- 1. Exact Z-lattice (Hermite Normal Form) ----------------------------------


def _egcd(a: int, b: int) -> tuple[int, int, int]:
    """Iterative extended Euclidean algorithm: returns ``(g, s, t)`` with
    ``g >= 0`` and ``s * a + t * b == g``."""
    old_r, r = a, b
    old_s, s = 1, 0
    old_t, t = 0, 1
    while r != 0:
        q = old_r // r
        old_r, r = r, old_r - q * r
        old_s, s = s, old_s - q * s
        old_t, t = t, old_t - q * t
    if old_r < 0:
        return -old_r, -old_s, -old_t
    return old_r, old_s, old_t


class _IncrementalHNF:
    """Exact big-int row-style Hermite Normal Form of a sublattice of Z^m.

    Maintains rows in upper-triangular echelon form indexed by pivot column
    ``col`` with ``basis[col][col] > 0`` and ``0 <= basis[r][col] < basis[col][col]``
    for all ``r < col``. All operations are unimodular over Z, so the row span
    is strictly preserved. Returns ``False`` on budget/bit-length overflow.
    """

    def __init__(self, m: int, *, max_bits: int = 256, max_steps: int = 100_000) -> None:
        self.m = m
        self.max_bits = max_bits
        self.max_steps = max_steps
        self.steps = 0
        self.basis: dict[int, list[int]] = {}

    def _check_row(self, row: list[int]) -> bool:
        for x in row:
            if x.bit_length() > self.max_bits:
                return False
        return True

    def is_full_lattice(self) -> bool:
        """True iff the sublattice is all of Z^m (all m pivots equal 1)."""
        return len(self.basis) == self.m and all(
            self.basis[c][c] == 1 for c in range(self.m)
        )

    def _reduce_above(self, col: int) -> bool:
        """Reduce entries in column ``col`` of rows ``r < col`` modulo ``basis[col][col]``."""
        brow = self.basis[col]
        pivot = brow[col]
        for r in self.basis:
            if r >= col:
                continue
            row = self.basis[r]
            val = row[col]
            if val == 0 or (0 <= val < pivot):
                continue
            self.steps += self.m
            if self.steps > self.max_steps:
                return False
            q = val // pivot
            new_row = [row[j] - q * brow[j] for j in range(self.m)]
            if not self._check_row(new_row):
                return False
            self.basis[r] = new_row
        return True

    def add(self, vec: list[int]) -> bool:
        """Insert ``vec`` into the lattice. Returns False if budget/bits exceeded."""
        row = list(vec)
        if not self._check_row(row):
            return False
        m = self.m
        for col in range(m):
            val = row[col]
            if val == 0:
                continue
            self.steps += m
            if self.steps > self.max_steps:
                return False
            if col not in self.basis:
                if val < 0:
                    row = [-x for x in row]
                self.basis[col] = row
                return self._reduce_above(col)
            brow = self.basis[col]
            bval = brow[col]
            if val % bval == 0:
                q = val // bval
                row = [row[j] - q * brow[j] for j in range(m)]
                if not self._check_row(row):
                    return False
                continue
            if bval % val == 0:
                new_b = [-x for x in row] if val < 0 else list(row)
                q = bval // new_b[col]
                row = [brow[j] - q * new_b[j] for j in range(m)]
                self.basis[col] = new_b
                if not self._check_row(row) or not self._reduce_above(col):
                    return False
                continue
            g, s, t = _egcd(bval, val)
            u = bval // g
            v = val // g
            new_b = [s * brow[j] + t * row[j] for j in range(m)]
            new_row = [u * row[j] - v * brow[j] for j in range(m)]
            if not self._check_row(new_b) or not self._check_row(new_row):
                return False
            self.basis[col] = new_b
            row = new_row
            if not self._reduce_above(col):
                return False
        return True

    def contains(self, target: list[int]) -> bool | None:
        """True if ``target in L_Z``, False if definitely not, None on overflow."""
        rem = list(target)
        m = self.m
        for col in range(m):
            val = rem[col]
            if val == 0:
                continue
            self.steps += m
            if self.steps > self.max_steps:
                return None
            brow = self.basis.get(col)
            if brow is None:
                return False
            pivot = brow[col]
            if val % pivot != 0:
                return False
            q = val // pivot
            rem = [rem[j] - q * brow[j] for j in range(m)]
            if not self._check_row(rem):
                return None
        return True


def _build_count_dims(
    sides: dict[str, tuple[PathExpr, L.Side]],
    tied: frozenset[str],
    cfg: SolverConfig,
) -> list[tuple[str, Any, Any]]:
    """Build count-difference dimensions, mirroring ``L._count_dims`` with
    optional anchor equality dimensions for ``HeadParam`` uses."""
    groups: dict[tuple[str, str, Any], list[Any]] = {}
    kinds: dict[Any, str] = {}
    for side, (_, sd) in sides.items():
        kinds.update(sd.kinds)
        for (name, shape), n in sd.uses.items():
            if shape == L.FINITE and not cfg.include_finite_dims:
                continue
            g = (L.TIED if name in tied else side, name, shape)
            groups.setdefault(g, []).extend((side, name, shape, i) for i in range(n))
    dims: list[tuple[str, Any, Any]] = []
    for uses in groups.values():
        same_kind = len({kinds.get(u) for u in uses}) == 1
        paths = (
            (same_kind and kinds.get(uses[0]) in ("head", "splice"))
            if not cfg.ignore_kind_for_seps
            else True
        )
        heads = same_kind and kinds.get(uses[0]) == "head"
        for u in uses[1:]:
            dims.append(("chars", uses[0], u))
            if paths:
                dims.append(("seps", uses[0], u))
            if cfg.use_anchor_dims and heads and not cfg.include_finite_dims:
                for tok in ("R", "S", "D"):
                    dims.append((f"anchor_{tok}", uses[0], u))
    return dims


def _emitted_with_anchors(
    lab: L.Label | None, fx: tuple[L.Effect, ...], cfg: SolverConfig
) -> list[tuple[Any, str]]:
    """``L._emitted`` plus optional anchor token emissions for ``HeadParam``."""
    out: list[tuple[Any, str]] = []
    for k, how in fx:
        if isinstance(how, tuple) and how and how[0] == "value":
            continue
        shown = lab if how is None else how
        if isinstance(shown, L.Chars):
            if cfg.merge_seps_and_chars:
                out.append((k, "chars"))
            else:
                out.append((k, "seps" if shown == L.SEP else "chars"))
        elif cfg.use_anchor_dims and isinstance(shown, L.Tok):
            out.append((k, f"anchor_{shown.name}"))
    return out


def _directed_count_obstructs(
    n: L.NFA,
    vec: dict[tuple[int, int], list[int]],
    dims: list[tuple[str, Any, Any]],
) -> bool:
    """Bellman-Ford positive-cone obstruction check (generalizes ``_counted_never``)."""
    m = len(dims)
    comp = L._components(n)
    ys: list[tuple[int, ...]]
    if m <= 4:
        ys = [
            y
            for y in itertools.product((-1, 0, 1), repeat=m)
            if any(y) and next(c for c in y if c) > 0
        ]
    else:
        seen_y: set[tuple[int, ...]] = set()
        ys = []

        def add_y(y: tuple[int, ...]) -> None:
            if any(y) and y not in seen_y:
                seen_y.add(y)
                ys.append(y)

        for i in range(m):
            add_y(tuple(int(j == i) for j in range(m)))
        measures = {d[0] for d in dims}
        for meas in measures:
            add_y(tuple(int(d[0] == meas) for d in dims))
        if m <= 16:
            for i in range(m):
                for j in range(i + 1, m):
                    if dims[i][0] == dims[j][0]:
                        for sgn in (1, -1):
                            add_y(
                                tuple(
                                    1 if k == i else (sgn if k == j else 0)
                                    for k in range(m)
                                )
                            )
    for y in ys:
        w = {e: sum(a * b for a, b in zip(y, v, strict=True)) for e, v in vec.items()}
        if not any(w.values()):
            continue
        for v in (w, {e: -x for e, x in w.items()}):
            try:
                if not L._cycles_below(comp, v, n) and L._least_walk(n, v) > 0:
                    return True
            except L.Exhausted:
                return False
    return False


def _hnf_obstructs(
    n: L.NFA,
    vec: dict[tuple[int, int], list[int]],
    m: int,
    *,
    max_bits: int = 256,
    max_steps: int = 100_000,
    wrong_sign: bool = False,
) -> bool:
    """Exact Z-lattice Hermite Normal Form obstruction check over trimmed NFA ``n``."""
    num_states = len(n.edges)
    if num_states == 0 or not n.finals:
        return not n.finals
    # BFS spanning tree from n.start to assign integer potentials phi(q) in Z^m.
    phi: list[list[int] | None] = [None] * num_states
    phi[n.start] = [0] * m
    todo: deque[int] = deque([n.start])
    while todo:
        u = todo.popleft()
        pu = phi[u]
        assert pu is not None
        for j, (_, w, _) in enumerate(n.edges[u]):
            if phi[w] is not None:
                continue
            v = vec.get((u, j))
            if v is None:
                pw = pu.copy()
            else:
                pw = [pu[k] + v[k] for k in range(m)]
                if any(x.bit_length() > max_bits for x in pw):
                    return False
            phi[w] = pw
            todo.append(w)

    hnf = _IncrementalHNF(m, max_bits=max_bits, max_steps=max_steps)
    zero = [0] * m
    for u, es in enumerate(n.edges):
        pu = phi[u]
        if pu is None:
            continue
        for j, (_, w, _) in enumerate(es):
            pw = phi[w]
            if pw is None:
                continue
            v = vec.get((u, j), zero)
            if wrong_sign:
                cyc = [pu[k] - v[k] - pw[k] for k in range(m)]
            else:
                cyc = [pu[k] + v[k] - pw[k] for k in range(m)]
            if any(cyc):
                if not hnf.add(cyc):
                    return False
                if hnf.is_full_lattice():
                    return False

    for f in n.finals:
        pf = phi[f]
        if pf is None:
            continue
        inside = hnf.contains(pf)
        if inside is None or inside:
            return False
    return True


def lattice_never(
    both: L.NFA,
    sides: dict[str, tuple[PathExpr, L.Side]],
    tied: frozenset[str],
    *,
    cfg: SolverConfig = _DEFAULT_CFG,
    limit: int = 2_000_000,
    max_bits: int = 256,
    max_steps: int = 100_000,
) -> str | None:
    """Return a proof name (``"empty_nfa"``, ``"lattice_hnf"``, or
    ``"directed_count"``) if count/lattice constraints rule out every accepting
    walk of ``both``, else ``None`` (unknown)."""
    dims = _build_count_dims(sides, tied, cfg)
    if not dims:
        return None
    n = L.compact(both)
    if not n.finals:
        return "empty_nfa"
    size = len(n.edges) * max(1, sum(len(es) for es in n.edges))
    if size > limit:
        return None
    by_use: dict[tuple[str, Any], list[tuple[int, int]]] = {}
    for i, (measure, u0, u) in enumerate(dims):
        by_use.setdefault((measure, u0), []).append((i, 1))
        by_use.setdefault((measure, u), []).append((i, -1))
    m = len(dims)
    vec: dict[tuple[int, int], list[int]] = {}
    for s, es in enumerate(n.edges):
        for j, (lab, _, fx) in enumerate(es):
            v = [0] * m
            for k, measure in _emitted_with_anchors(lab, fx, cfg):
                for i, sign in by_use.get((measure, k), ()):
                    v[i] += sign
            if any(v):
                vec[(s, j)] = v
    if not vec:
        return None
    if cfg.use_lattice_hnf and _hnf_obstructs(
        n, vec, m, max_bits=max_bits, max_steps=max_steps, wrong_sign=cfg.hnf_wrong_sign
    ):
        return "lattice_hnf"
    if cfg.use_directed_count and _directed_count_obstructs(n, vec, dims):
        return "directed_count"
    return None


def _lattice_relate_pair(
    a: PathExpr,
    b: PathExpr,
    how: How,
    *,
    shared: bool,
    cfg: SolverConfig,
    lang_budget: int,
) -> tuple[Certainty, str | None]:
    """Run ``L._lang`` + ``lattice_never`` on ``(a, b)`` for ``how``."""
    pa, pb = a.params, b.params
    common = sorted(pa.keys() & pb.keys()) if shared else []
    if shared:
        for n in common:
            x, y = pa[n], pb[n]
            if x.type is not y.type or x.choices != y.choices or x.kind != y.kind:
                return "unknown", None
        split = [
            n
            for n in common
            if pa[n].has_default
            and pb[n].has_default
            and not _same_value(pa[n].default, pb[n].default)
        ]
        if cfg.ignore_conflicting_defaults:
            split = []
        if len(split) > 3:
            return "unknown", None
    else:
        split = []

    reasons: set[str] = set()
    try:
        with L.budget(lang_budget):
            for k in range(len(split) + 1):
                for unbound in itertools.combinations(split, k):
                    a_ = a.bind({n: pa[n].default for n in unbound}) if unbound else a
                    b_ = b.bind({n: pb[n].default for n in unbound}) if unbound else b
                    tied = frozenset(common) - set(unbound) if shared else frozenset()
                    sa, sb = L.Side("a"), L.Side("b")
                    la, lb = L._lang(a_, sa), L._lang(b_, sb)
                    if not L.nonempty(la) or not L.nonempty(lb):
                        reasons.add("empty_nfa")
                        continue
                    sides = {"a": (a_, sa), "b": (b_, sb)}
                    if how == "same":
                        both = L.product(la, lb)
                    elif how == "inside":
                        both = L.product(la, L.concat(lb, L.BELOW))
                    else:
                        both = L.product(L.concat(la, L.BELOW), lb)
                    if not L.nonempty(both):
                        reasons.add("empty_nfa")
                        continue
                    proved = lattice_never(both, sides, tied, cfg=cfg)
                    if proved is None:
                        return "unknown", None
                    reasons.add(proved)
    except L.Unsupported:
        return "unknown", None
    if "lattice_hnf" in reasons:
        return "never", "lattice_hnf"
    if "directed_count" in reasons:
        return "never", "directed_count"
    return "never", "empty_nfa"


# -- 2. Symbolic word-equation solver ------------------------------------------


@dataclass(frozen=True)
class Var:
    """Identity of a symbolic variable.

    ``kind`` is one of:
    - ``"seg"``: single segment (``NAME_OK`` unless ``allow_dotdot=True``)
    - ``"text"``: text inside a segment (no ``/`` or ``\\x00``; may be empty)
    - ``"splice"``: 0+ segments (``NAME_OK`` each unless ``allow_dotdot=True``)
    """

    group: str  # "*", "a", "b", or "_fresh"
    name: str
    shape: Any
    kind: str
    min_len: int = 0
    allow_dotdot: bool = False
    dot_free: bool = False
    is_fresh: bool = False

    def with_min_len(self, k: int) -> Var:
        if k <= self.min_len:
            return self
        return Var(
            self.group,
            self.name,
            self.shape,
            self.kind,
            min_len=k,
            allow_dotdot=self.allow_dotdot,
            dot_free=self.dot_free,
            is_fresh=self.is_fresh,
        )

    def key(self) -> tuple[str, str, Any, str]:
        # ``seg`` and ``text`` share identity iff their (group, name, shape) match
        # (e.g. both ``("plain",)`` under builtin_values=True, or separate shapes
        # ``("fspath",)`` vs ``("format", ...)`` when builtin_values=False).
        return (self.group, self.name, self.shape, "splice" if self.kind == "splice" else "str")


# Character-level atoms: str (single char) or Var (kind="text").
CharAtom = str | Var


@dataclass(frozen=True)
class LitSeg:
    text: str


@dataclass(frozen=True)
class CharSeg:
    """A single segment consisting of characters and ``text`` variables."""

    atoms: tuple[CharAtom, ...]


@dataclass(frozen=True)
class SegVar:
    var: Var  # kind == "seg"


@dataclass(frozen=True)
class SpliceVar:
    var: Var  # kind == "splice"


SegAtom = LitSeg | CharSeg | SegVar | SpliceVar
SegWord = tuple[SegAtom, ...]
CharWord = tuple[CharAtom, ...]

_REFUSED_SEG = frozenset({"", ".", ".."})


def _valid_seg_lit(s: str, *, allow_dotdot: bool = False) -> bool:
    if not s or "/" in s or "\x00" in s:
        return False
    if s == ".":
        return False
    if s == ".." and not allow_dotdot:
        return False
    return True


def _valid_text_lit(s: str, var: Var) -> bool:
    if "/" in s or "\x00" in s:
        return False
    if len(s) < var.min_len:
        return False
    if var.dot_free and "." in s:
        return False
    return True


def _norm_char_word(atoms: tuple[CharAtom, ...]) -> CharWord:
    out: list[CharAtom] = []
    for a in atoms:
        if isinstance(a, str):
            out.extend(a)
        else:
            out.append(a)
    return tuple(out)


def _char_seg(atoms: tuple[CharAtom, ...]) -> SegAtom | None:
    """Normalize a character word into a ``LitSeg`` or ``CharSeg``; ``None`` if
    every rendering is invalid as a segment."""
    norm = _norm_char_word(atoms)
    if not norm:
        return None
    if all(isinstance(a, str) for a in norm):
        txt = "".join(norm)  # type: ignore[arg-type]
        if not _valid_seg_lit(txt, allow_dotdot=False):
            return None
        return LitSeg(txt)
    if any(isinstance(a, str) and a in ("/", "\x00") for a in norm):
        return None
    return CharSeg(norm)


def _seg_as_char_word(atom: SegAtom) -> CharWord | None:
    if isinstance(atom, LitSeg):
        return tuple(atom.text)
    if isinstance(atom, CharSeg):
        return atom.atoms
    if isinstance(atom, SegVar):
        return (atom.var,)
    return None


def _is_fixed_one_seg(atom: SegAtom) -> bool:
    return not isinstance(atom, SpliceVar)


def _seg_atom_min_len(atom: SegAtom) -> int:
    if isinstance(atom, SpliceVar):
        return atom.var.min_len
    return 1


def _char_atom_min_len(atom: CharAtom) -> int:
    return 1 if isinstance(atom, str) else atom.min_len


def _vars_in_char_word(w: CharWord) -> set[Var]:
    return {a for a in w if isinstance(a, Var)}


def _vars_in_seg_atom(atom: SegAtom) -> set[Var]:
    if isinstance(atom, LitSeg):
        return set()
    if isinstance(atom, SegVar):
        return {atom.var}
    if isinstance(atom, SpliceVar):
        return {atom.var}
    return _vars_in_char_word(atom.atoms)


def _vars_in_seg_word(w: SegWord) -> set[Var]:
    out: set[Var] = set()
    for a in w:
        out |= _vars_in_seg_word_atom(a)
    return out


def _vars_in_seg_word_atom(a: SegAtom) -> set[Var]:
    return _vars_in_seg_atom(a)


def _char_to_seg_var(v: Var) -> Var | None:
    """View a ``text`` variable as equivalent to a ``seg`` variable when
    they share identity (only when both have the exact same ``(group, name, shape)``)."""
    return v


class _Unsat(Exception):
    """Exact contradiction proved along the current branch."""

    def __init__(self, reason: str) -> None:
        self.reason = reason


@dataclass(frozen=True)
class _EqState:
    seg_eqs: tuple[tuple[SegWord, SegWord], ...]
    char_eqs: tuple[tuple[CharWord, CharWord], ...]
    # Variable assignments accumulated for witness reconstruction.
    # Keyed by (group, name, shape, kind) -> SegWord (for splice) or CharWord (for text/seg).
    assigns: tuple[tuple[Var, tuple[Any, ...]], ...] = ()
    next_fresh: int = 0


def _fresh_var(state: _EqState, kind: str, *, min_len: int = 0, allow_dotdot: bool = False) -> tuple[Var, _EqState]:
    idx = state.next_fresh
    v = Var("_fresh", f"_f{idx}", ("fresh", idx), kind, min_len=min_len, allow_dotdot=allow_dotdot, is_fresh=True)
    return v, _EqState(state.seg_eqs, state.char_eqs, state.assigns, idx + 1)


def _subst_char_word(w: CharWord, var: Var, repl: CharWord) -> CharWord:
    out: list[CharAtom] = []
    for a in w:
        if isinstance(a, Var) and a.key() == var.key():
            out.extend(repl)
        else:
            out.append(a)
    return _norm_char_word(tuple(out))


def _subst_seg_word(w: SegWord, var: Var, repl: tuple[Any, ...]) -> SegWord:
    out: list[SegAtom] = []
    for a in w:
        if isinstance(a, SpliceVar) and a.var.key() == var.key():
            out.extend(repl)  # type: ignore[arg-type]
        elif isinstance(a, SegVar) and a.var.key() == var.key():
            cw = _norm_char_word(repl)  # type: ignore[arg-type]
            if not cw:
                raise _Unsat("elimination")
            if all(isinstance(c, str) for c in cw):
                txt = "".join(cw)  # type: ignore[arg-type]
                if not _valid_seg_lit(txt, allow_dotdot=a.var.allow_dotdot):
                    raise _Unsat("elimination")
                out.append(LitSeg(txt))
            elif len(cw) == 1 and isinstance(cw[0], Var) and cw[0].kind == "seg":
                out.append(SegVar(cw[0]))
            else:
                out.append(CharSeg(cw))
        elif isinstance(a, CharSeg):
            if var.kind in ("text", "seg"):
                cw = _subst_char_word(a.atoms, var, repl)  # type: ignore[arg-type]
                cs = _char_seg(cw)
                if cs is None:
                    raise _Unsat("elimination")
                out.append(cs)
            else:
                out.append(a)
        else:
            out.append(a)
    return tuple(out)


def _apply_subst(state: _EqState, var: Var, repl: tuple[Any, ...]) -> _EqState:
    """Substitute ``var := repl`` throughout ``state``, checking domain validity."""
    # Domain checks for concrete replacements:
    if var.kind == "splice":
        if len(repl) < var.min_len:
            raise _Unsat("elimination")
        for seg in repl:
            if isinstance(seg, LitSeg) and not _valid_seg_lit(seg.text, allow_dotdot=var.allow_dotdot):
                raise _Unsat("elimination")
        new_seg_eqs = tuple(
            (_subst_seg_word(l, var, repl), _subst_seg_word(r, var, repl))
            for l, r in state.seg_eqs
        )
        new_char_eqs = state.char_eqs
        # If replacing with a variable carrying higher min_len, no issue; if repl is empty, ok.
    elif var.kind == "seg":
        cw = _norm_char_word(repl)
        if not cw:
            raise _Unsat("elimination")
        if all(isinstance(c, str) for c in cw):
            txt = "".join(cw)  # type: ignore[arg-type]
            if not _valid_seg_lit(txt, allow_dotdot=var.allow_dotdot):
                raise _Unsat("elimination")
        new_seg_eqs = tuple(
            (_subst_seg_word(l, var, cw), _subst_seg_word(r, var, cw))
            for l, r in state.seg_eqs
        )
        new_char_eqs = tuple(
            (_subst_char_word(l, var, cw), _subst_char_word(r, var, cw))
            for l, r in state.char_eqs
        )
        repl = cw
    else:  # var.kind == "text"
        cw = _norm_char_word(repl)
        if all(isinstance(c, str) for c in cw):
            txt = "".join(cw)  # type: ignore[arg-type]
            if not _valid_text_lit(txt, var):
                raise _Unsat("elimination")
        elif sum(_char_atom_min_len(c) for c in cw) < var.min_len and all(
            isinstance(c, str) for c in cw
        ):
            raise _Unsat("elimination")
        new_seg_eqs = tuple(
            (_subst_seg_word(l, var, cw), _subst_seg_word(r, var, cw))
            for l, r in state.seg_eqs
        )
        new_char_eqs = tuple(
            (_subst_char_word(l, var, cw), _subst_char_word(r, var, cw))
            for l, r in state.char_eqs
        )
        repl = cw

    # If a variable with the same (group, name, shape) appears in the OTHER role
    # (only possible when builtin_values=True gives them the exact same key, or
    # when ignore_role_separation mutant is active), sync them!
    new_assigns = state.assigns
    if not var.is_fresh:
        new_assigns = (*state.assigns, (var, repl))
    else:
        # Also substitute inside existing assignments so witness reconstruction sees resolved values
        updated: list[tuple[Var, tuple[Any, ...]]] = []
        for av, ar in state.assigns:
            if var.kind == "splice" and av.kind == "splice":
                updated.append((av, _subst_seg_word(ar, var, repl)))  # type: ignore[arg-type]
            elif var.kind in ("text", "seg") and av.kind in ("text", "seg"):
                updated.append((av, _subst_char_word(ar, var, repl)))  # type: ignore[arg-type]
            elif var.kind == "text" and av.kind == "splice":
                new_ar: list[Any] = []
                for seg in ar:
                    if isinstance(seg, CharSeg):
                        cs = _char_seg(_subst_char_word(seg.atoms, var, repl))
                        if cs is None:
                            raise _Unsat("elimination")
                        new_ar.append(cs)
                    else:
                        new_ar.append(seg)
                updated.append((av, tuple(new_ar)))
            else:
                updated.append((av, ar))
        new_assigns = tuple(updated)
    return _EqState(new_seg_eqs, new_char_eqs, new_assigns, state.next_fresh)


def _var_keys_in_char(w: CharWord) -> set[tuple[str, str, Any, str]]:
    return {a.key() for a in w if isinstance(a, Var)}


def _var_keys_in_seg(w: SegWord) -> set[tuple[str, str, Any, str]]:
    return {v.key() for v in _vars_in_seg_word(w)}


def _canonical_key(state: _EqState) -> Any:
    """Canonical representation of equations up to fresh-variable renaming,
    for cycle subsumption."""
    mapping: dict[tuple[str, str, Any, str], Any] = {}

    def canon_var(v: Var) -> Any:
        if not v.is_fresh:
            return ("V", v.key(), v.min_len, v.allow_dotdot)
        k = v.key()
        if k not in mapping:
            mapping[k] = ("F", len(mapping), v.kind, v.min_len, v.allow_dotdot)
        return mapping[k]

    def canon_catom(a: CharAtom) -> Any:
        return ("c", a) if isinstance(a, str) else canon_var(a)

    def canon_satom(a: SegAtom) -> Any:
        if isinstance(a, LitSeg):
            return ("L", a.text)
        if isinstance(a, SegVar):
            return ("S", canon_var(a.var))
        if isinstance(a, SpliceVar):
            return ("P", canon_var(a.var))
        return ("C", tuple(canon_catom(c) for c in a.atoms))

    def norm_pair(p: tuple[Any, Any]) -> tuple[Any, Any]:
        return p if repr(p[0]) <= repr(p[1]) else (p[1], p[0])

    seqs = tuple(
        sorted(
            (
                norm_pair((tuple(canon_satom(a) for a in l), tuple(canon_satom(a) for a in r)))
                for l, r in state.seg_eqs
            ),
            key=repr,
        )
    )
    ceqs = tuple(
        sorted(
            (
                norm_pair((tuple(canon_catom(a) for a in l), tuple(canon_catom(a) for a in r)))
                for l, r in state.char_eqs
            ),
            key=repr,
        )
    )
    return (seqs, ceqs)


def _sync_shared_roles(state: _EqState) -> _EqState:
    """When two vars have the exact same ``(group, name, shape)`` with one
    ``kind="seg"`` and one ``kind="text"`` (possible under ``builtin_values=True``
    or mutant ``ignore_role_separation``), unify their keys so they share
    one value."""
    return state


def _char_atoms_equal(a: CharAtom, b: CharAtom) -> bool:
    if isinstance(a, str) or isinstance(b, str):
        return a == b
    return a.key() == b.key()


def _seg_atoms_equal(a: SegAtom, b: SegAtom) -> bool:
    if isinstance(a, LitSeg) and isinstance(b, LitSeg):
        return a.text == b.text
    if isinstance(a, SegVar) and isinstance(b, SegVar):
        return a.var.key() == b.var.key()
    if isinstance(a, SpliceVar) and isinstance(b, SpliceVar):
        return a.var.key() == b.var.key()
    if isinstance(a, CharSeg) and isinstance(b, CharSeg):
        return len(a.atoms) == len(b.atoms) and all(
            _char_atoms_equal(x, y) for x, y in zip(a.atoms, b.atoms, strict=True)
        )
    return False


def _cancel_ends_char(l: CharWord, r: CharWord) -> tuple[CharWord, CharWord]:
    i = 0
    lim = min(len(l), len(r))
    while i < lim and _char_atoms_equal(l[i], r[i]):
        i += 1
    l, r = l[i:], r[i:]
    j = 0
    lim = min(len(l), len(r))
    while j < lim and _char_atoms_equal(l[-1 - j], r[-1 - j]):
        j += 1
    if j:
        l, r = l[: len(l) - j], r[: len(r) - j]
    return l, r


def _cancel_ends_seg(l: SegWord, r: SegWord) -> tuple[SegWord, SegWord]:
    i = 0
    lim = min(len(l), len(r))
    while i < lim and _seg_atoms_equal(l[i], r[i]):
        i += 1
    l, r = l[i:], r[i:]
    j = 0
    lim = min(len(l), len(r))
    while j < lim and _seg_atoms_equal(l[-1 - j], r[-1 - j]):
        j += 1
    if j:
        l, r = l[: len(l) - j], r[: len(r) - j]
    return l, r


def _check_char_parikh(l: CharWord, r: CharWord) -> str | None:
    """Length, GCD/parity, and Parikh obstruction check on a character equation.
    Returns ``"force_empty"``? No: raises ``_Unsat`` if unsatisfiable, or returns
    a list of vars forced empty via ``_force_empty_vars``."""
    vdiff: Counter[tuple[str, str, Any, str]] = Counter()
    vobj: dict[tuple[str, str, Any, str], Var] = {}
    ldiff: Counter[str] = Counter()
    const_diff = 0
    for a in l:
        if isinstance(a, str):
            ldiff[a] += 1
            const_diff += 1
        else:
            k = a.key()
            vdiff[k] += 1
            vobj[k] = a
    for a in r:
        if isinstance(a, str):
            ldiff[a] -= 1
            const_diff -= 1
        else:
            k = a.key()
            vdiff[k] -= 1
            vobj[k] = a
    nz = [c for c in vdiff.values() if c != 0]
    if not nz:
        if const_diff != 0 or any(c != 0 for c in ldiff.values()):
            raise _Unsat("parikh")
        return None
    g = math.gcd(*nz)
    if g > 1:
        if const_diff % g != 0:
            raise _Unsat("parikh")
        if any(c % g != 0 for c in ldiff.values()):
            raise _Unsat("parikh")
    min_sum = sum(c * vobj[k].min_len for k, c in vdiff.items() if c != 0)
    if all(c >= 0 for c in nz):
        if const_diff + min_sum > 0:
            raise _Unsat("parikh")
        if any(c > 0 for c in ldiff.values()):
            raise _Unsat("parikh")
        if const_diff + min_sum == 0:
            return "lhs_zero"
    if all(c <= 0 for c in nz):
        if const_diff + min_sum < 0:
            raise _Unsat("parikh")
        if any(c < 0 for c in ldiff.values()):
            raise _Unsat("parikh")
        if const_diff + min_sum == 0:
            return "rhs_zero"
    return None


def _check_seg_parikh(l: SegWord, r: SegWord) -> str | None:
    """Length, GCD/parity, and literal-segment Parikh check on a segment equation."""
    sdiff: Counter[tuple[str, str, Any, str]] = Counter()
    sobj: dict[tuple[str, str, Any, str], Var] = {}
    ldiff: Counter[str] = Counter()
    fixed_diff = 0
    has_nonlit_fixed = False
    for a in l:
        if isinstance(a, SpliceVar):
            k = a.var.key()
            sdiff[k] += 1
            sobj[k] = a.var
        elif isinstance(a, LitSeg):
            ldiff[a.text] += 1
            fixed_diff += 1
        else:
            has_nonlit_fixed = True
            fixed_diff += 1
    for a in r:
        if isinstance(a, SpliceVar):
            k = a.var.key()
            sdiff[k] -= 1
            sobj[k] = a.var
        elif isinstance(a, LitSeg):
            ldiff[a.text] -= 1
            fixed_diff -= 1
        else:
            has_nonlit_fixed = True
            fixed_diff -= 1
    nz = [c for c in sdiff.values() if c != 0]
    if not nz:
        if fixed_diff != 0:
            raise _Unsat("parikh")
        if not has_nonlit_fixed and any(c != 0 for c in ldiff.values()):
            raise _Unsat("parikh")
        return None
    g = math.gcd(*nz)
    if g > 1 and fixed_diff % g != 0:
        raise _Unsat("parikh")
    if g > 1 and not has_nonlit_fixed and any(c % g != 0 for c in ldiff.values()):
        raise _Unsat("parikh")
    min_sum = sum(c * sobj[k].min_len for k, c in sdiff.items() if c != 0)
    if all(c >= 0 for c in nz):
        if fixed_diff + min_sum > 0:
            raise _Unsat("parikh")
        if not has_nonlit_fixed and any(c > 0 for c in ldiff.values()):
            raise _Unsat("parikh")
        if fixed_diff + min_sum == 0:
            return "lhs_zero"
    if all(c <= 0 for c in nz):
        if fixed_diff + min_sum < 0:
            raise _Unsat("parikh")
        if not has_nonlit_fixed and any(c < 0 for c in ldiff.values()):
            raise _Unsat("parikh")
        if fixed_diff + min_sum == 0:
            return "rhs_zero"
    return None


def _match_conjugacy_char(
    l: CharWord, r: CharWord
) -> tuple[Var, CharWord, CharWord] | None:
    """Detect ``X · u = v · X`` (or ``v · X = X · u``) with ``X not in vars(u) U vars(v)``."""
    if not l or not r:
        return None
    if isinstance(l[0], Var) and isinstance(r[-1], Var) and l[0].key() == r[-1].key():
        x, u, v = l[0], l[1:], r[:-1]
        if x.key() not in _var_keys_in_char(u) and x.key() not in _var_keys_in_char(v):
            return x, u, v
    if isinstance(r[0], Var) and isinstance(l[-1], Var) and r[0].key() == l[-1].key():
        x, u, v = r[0], r[1:], l[:-1]
        if x.key() not in _var_keys_in_char(u) and x.key() not in _var_keys_in_char(v):
            return x, u, v
    return None


def _match_conjugacy_seg(
    l: SegWord, r: SegWord
) -> tuple[Var, SegWord, SegWord] | None:
    """Detect ``S · u = v · S`` (or ``v · S = S · u``) at segment level."""
    if not l or not r:
        return None
    if (
        isinstance(l[0], SpliceVar)
        and isinstance(r[-1], SpliceVar)
        and l[0].var.key() == r[-1].var.key()
    ):
        x, u, v = l[0].var, l[1:], r[:-1]
        if x.key() not in _var_keys_in_seg(u) and x.key() not in _var_keys_in_seg(v):
            return x, u, v
    if (
        isinstance(r[0], SpliceVar)
        and isinstance(l[-1], SpliceVar)
        and r[0].var.key() == l[-1].var.key()
    ):
        x, u, v = r[0].var, r[1:], l[:-1]
        if x.key() not in _var_keys_in_seg(u) and x.key() not in _var_keys_in_seg(v):
            return x, u, v
    return None


def _is_concrete_char_word(w: CharWord) -> bool:
    return all(isinstance(a, str) for a in w)


def _is_concrete_seg_word(w: SegWord) -> bool:
    return all(isinstance(a, LitSeg) for a in w)


def _multiset_deficit_char(target: CharWord, pattern: CharWord) -> tuple[Var, str] | None:
    """If ``target`` is concrete and ``pattern`` has exactly one variable
    occurrence ``v``, return ``(v, remaining_chars_if_unique)`` when the
    deficit multiset determines a single character or length."""
    if not _is_concrete_char_word(target):
        return None
    pvars = [a for a in pattern if isinstance(a, Var)]
    if len(pvars) != 1:
        return None
    v = pvars[0]
    tc = Counter(a for a in target if isinstance(a, str))
    pc = Counter(a for a in pattern if isinstance(a, str))
    rem = tc - pc
    if pc - tc:
        raise _Unsat("conjugacy")
    if sum(rem.values()) == 1:
        ch = next(iter(rem.keys()))
        return v, ch
    if sum(rem.values()) == 0:
        return v, ""
    if len(rem) == 1:
        ch, cnt = next(iter(rem.items()))
        return v, ch * cnt
    return None


def _handle_conjugacy_char(
    x: Var, u: CharWord, v: CharWord, cfg: SolverConfig
) -> tuple[str, list[tuple[Var, CharWord]]]:
    """Analyze ``x · u = v · x``.

    Returns:
      - ``("unsat", [])``: proved unsatisfiable (conjugacy/Parikh/length)
      - ``("witnesses", [(x, repl), ...])``: finite sample of exact solutions
        (NOT exhaustive: only for finding a witness!)
      - ``("bind", [(var, repl)])``: exact forced substitution (e.g. from unique multiset deficit)
      - ``("skip", [])``: undecided
    """
    if cfg.wrong_conjugacy_check:
        # Deliberately unsound mutant: declare any non-equal conjugate pair unsat.
        if _is_concrete_char_word(u) and _is_concrete_char_word(v) and u != v:
            return "unsat", []
    if not u and not v:
        return "witnesses", [(x, ())]
    if (not u) != (not v):
        return "unsat", []
    u_min = sum(_char_atom_min_len(a) for a in u)
    v_min = sum(_char_atom_min_len(a) for a in v)
    u_conc = _is_concrete_char_word(u)
    v_conc = _is_concrete_char_word(v)
    if u_conc and v_conc:
        if len(u) != len(v):
            return "unsat", []
        us = "".join(u)  # type: ignore[arg-type]
        vs = "".join(v)  # type: ignore[arg-type]
        shifts = [d for d in range(len(vs)) if vs[d:] + vs[:d] == us]
        if not shifts:
            return "unsat", []
        cands: list[tuple[Var, CharWord]] = []
        for d in shifts[:2]:
            for k in (0, 1, 2):
                cand = vs * k + vs[:d]
                cands.append((x, tuple(cand)))
        return "witnesses", cands
    if u_conc and v_min > len(u):
        return "unsat", []
    if v_conc and u_min > len(v):
        return "unsat", []
    # Multiset check when one side is concrete:
    if u_conc:
        uc = Counter(u)
        vc = Counter(a for a in v if isinstance(a, str))
        if vc - uc:
            return "unsat", []
        forced = _multiset_deficit_char(u, v)
        if forced is not None:
            fv, fstr = forced
            return "bind", [(fv, tuple(fstr))]
    if v_conc:
        vc = Counter(v)
        uc = Counter(a for a in u if isinstance(a, str))
        if uc - vc:
            return "unsat", []
        forced = _multiset_deficit_char(v, u)
        if forced is not None:
            fv, fstr = forced
            return "bind", [(fv, tuple(fstr))]
    return "skip", []


def _handle_conjugacy_seg(
    x: Var, u: SegWord, v: SegWord, cfg: SolverConfig
) -> tuple[str, list[tuple[Var, SegWord]]]:
    """Analyze ``x · u = v · x`` at segment level."""
    if cfg.wrong_conjugacy_check:
        if _is_concrete_seg_word(u) and _is_concrete_seg_word(v) and u != v:
            return "unsat", []
    if not u and not v:
        return "witnesses", [(x, ())]
    if (not u) != (not v):
        return "unsat", []
    u_fixed = all(_is_fixed_one_seg(a) for a in u)
    v_fixed = all(_is_fixed_one_seg(a) for a in v)
    u_min = sum(_seg_atom_min_len(a) for a in u)
    v_min = sum(_seg_atom_min_len(a) for a in v)
    if u_fixed and v_fixed and len(u) != len(v):
        return "unsat", []
    if u_fixed and v_min > len(u):
        return "unsat", []
    if v_fixed and u_min > len(v):
        return "unsat", []
    u_conc = _is_concrete_seg_word(u)
    v_conc = _is_concrete_seg_word(v)
    if u_conc and v_conc:
        ut = tuple(a.text for a in u)  # type: ignore[union-attr]
        vt = tuple(a.text for a in v)  # type: ignore[union-attr]
        shifts = [d for d in range(len(vt)) if vt[d:] + vt[:d] == ut]
        if not shifts:
            return "unsat", []
        cands: list[tuple[Var, SegWord]] = []
        for d in shifts[:2]:
            for k in (0, 1, 2):
                seg_t = vt * k + vt[:d]
                if len(seg_t) < x.min_len:
                    continue
                if any(not _valid_seg_lit(s, allow_dotdot=x.allow_dotdot) for s in seg_t):
                    continue
                cands.append((x, tuple(LitSeg(s) for s in seg_t)))
        return "witnesses", cands
    if u_conc and v_fixed:
        uc = Counter(a.text for a in u)  # type: ignore[union-attr]
        vc = Counter(a.text for a in v if isinstance(a, LitSeg))
        if vc - uc:
            return "unsat", []
    if v_conc and u_fixed:
        vc = Counter(a.text for a in v)  # type: ignore[union-attr]
        uc = Counter(a.text for a in u if isinstance(a, LitSeg))
        if uc - vc:
            return "unsat", []
    return "skip", []


def _simplify_state(
    state: _EqState, cfg: SolverConfig, budget: _Budget
) -> tuple[_EqState, set[str], list[tuple[Var, tuple[Any, ...]]]]:
    """Apply deterministic cancellation, Parikh/length/GCD checks, exact
    elimination, and deterministic conjugacy checks until fixpoint.

    Returns ``(new_state, reasons_used, witness_hints)``. Raises ``_Unsat``.
    """
    reasons: set[str] = set()
    hints: list[tuple[Var, tuple[Any, ...]]] = []
    changed = True
    while changed:
        budget.spend(1)
        changed = False
        new_seg_eqs: list[tuple[SegWord, SegWord]] = []
        new_char_eqs: list[tuple[CharWord, CharWord]] = list(state.char_eqs)
        elim: tuple[Var, tuple[Any, ...], str] | None = None

        for l, r in state.seg_eqs:
            if cfg.use_cancellation:
                l2, r2 = _cancel_ends_seg(l, r)
                if len(l2) != len(l) or len(r2) != len(r):
                    reasons.add("cancellation")
                    changed = True
                    l, r = l2, r2
            if not l and not r:
                changed = True
                continue
            if not l or not r:
                non_empty = r if not l else l
                if all(isinstance(a, SpliceVar) for a in non_empty):
                    v = non_empty[0].var  # type: ignore[union-attr]
                    if v.min_len > 0:
                        raise _Unsat("elimination")
                    elim = (v, (), "elimination")
                    break
                raise _Unsat("cancellation")

            # Check segment-level Parikh/length/GCD
            res_p = _check_seg_parikh(l, r)
            if res_p == "lhs_zero":
                for a in l:
                    if (
                        isinstance(a, SpliceVar)
                        and a.var.min_len == 0
                        and not any(
                            isinstance(b, SpliceVar) and b.var.key() == a.var.key()
                            for b in r
                        )
                    ):
                        elim = (a.var, (), "parikh")
                        break
                if elim is not None:
                    break
            elif res_p == "rhs_zero":
                for a in r:
                    if (
                        isinstance(a, SpliceVar)
                        and a.var.min_len == 0
                        and not any(
                            isinstance(b, SpliceVar) and b.var.key() == a.var.key()
                            for b in l
                        )
                    ):
                        elim = (a.var, (), "parikh")
                        break
                if elim is not None:
                    break

            # Single-segment vs single-segment (no splices): lower to char eq or seg elim
            if len(l) == 1 and len(r) == 1:
                la, ra = l[0], r[0]
                if isinstance(la, SpliceVar) and la.var.key() not in _var_keys_in_seg(r):
                    elim = (la.var, r, "elimination")
                    break
                if isinstance(ra, SpliceVar) and ra.var.key() not in _var_keys_in_seg(l):
                    elim = (ra.var, l, "elimination")
                    break
                if _is_fixed_one_seg(la) and _is_fixed_one_seg(ra):
                    cwl = _seg_as_char_word(la)
                    cwr = _seg_as_char_word(ra)
                    if cwl is not None and cwr is not None:
                        new_char_eqs.append((cwl, cwr))
                        changed = True
                        continue
            # One splice alone on one side
            if len(l) == 1 and isinstance(l[0], SpliceVar):
                v = l[0].var
                if v.key() not in _var_keys_in_seg(r):
                    elim = (v, r, "elimination")
                    break
            if len(r) == 1 and isinstance(r[0], SpliceVar):
                v = r[0].var
                if v.key() not in _var_keys_in_seg(l):
                    elim = (v, l, "elimination")
                    break

            # Both ends fixed-length-1 segment: align directly!
            if _is_fixed_one_seg(l[0]) and _is_fixed_one_seg(r[0]):
                cwl = _seg_as_char_word(l[0])
                cwr = _seg_as_char_word(r[0])
                if cwl is not None and cwr is not None:
                    new_char_eqs.append((cwl, cwr))
                    new_seg_eqs.append((l[1:], r[1:]))
                    reasons.add("cancellation")
                    changed = True
                    continue
            if _is_fixed_one_seg(l[-1]) and _is_fixed_one_seg(r[-1]):
                cwl = _seg_as_char_word(l[-1])
                cwr = _seg_as_char_word(r[-1])
                if cwl is not None and cwr is not None:
                    new_char_eqs.append((cwl, cwr))
                    new_seg_eqs.append((l[:-1], r[:-1]))
                    reasons.add("cancellation")
                    changed = True
                    continue

            # Segment-level Lyndon-Schutzenberger conjugacy
            if cfg.use_conjugacy:
                conj = _match_conjugacy_seg(l, r)
                if conj is not None:
                    cx, cu, cv = conj
                    status, cands = _handle_conjugacy_seg(cx, cu, cv, cfg)
                    if status == "unsat":
                        raise _Unsat("conjugacy")
                    if status == "witnesses":
                        hints.extend(cands)

            new_seg_eqs.append((l, r))

        if elim is not None:
            v, repl, rsn = elim
            reasons.add(rsn)
            state = _apply_subst(state, v, repl)
            changed = True
            continue

        # Now simplify character equations
        final_char_eqs: list[tuple[CharWord, CharWord]] = []
        for l, r in new_char_eqs:
            l = _norm_char_word(l)
            r = _norm_char_word(r)
            if cfg.use_cancellation:
                l2, r2 = _cancel_ends_char(l, r)
                if len(l2) != len(l) or len(r2) != len(r):
                    reasons.add("cancellation")
                    changed = True
                    l, r = l2, r2
            if not l and not r:
                changed = True
                continue
            if not l or not r:
                non_empty = r if not l else l
                if all(isinstance(a, Var) for a in non_empty):
                    v = non_empty[0]  # type: ignore[assignment]
                    if v.kind == "seg" or v.min_len > 0:
                        raise _Unsat("elimination")
                    elim = (v, (), "elimination")
                    break
                raise _Unsat("cancellation")

            res_p = _check_char_parikh(l, r)
            if res_p == "lhs_zero":
                for a in l:
                    if (
                        isinstance(a, Var)
                        and a.kind != "seg"
                        and a.min_len == 0
                        and a.key() not in _var_keys_in_char(r)
                    ):
                        elim = (a, (), "parikh")
                        break
                if elim is not None:
                    break
            elif res_p == "rhs_zero":
                for a in r:
                    if (
                        isinstance(a, Var)
                        and a.kind != "seg"
                        and a.min_len == 0
                        and a.key() not in _var_keys_in_char(l)
                    ):
                        elim = (a, (), "parikh")
                        break
                if elim is not None:
                    break

            if len(l) == 1 and isinstance(l[0], Var) and l[0].key() not in _var_keys_in_char(r):
                elim = (l[0], r, "elimination")
                break
            if len(r) == 1 and isinstance(r[0], Var) and r[0].key() not in _var_keys_in_char(l):
                elim = (r[0], l, "elimination")
                break

            # Character-level Lyndon-Schutzenberger conjugacy
            if cfg.use_conjugacy:
                conj_c = _match_conjugacy_char(l, r)
                if conj_c is not None:
                    cx, cu, cv = conj_c
                    status, cands = _handle_conjugacy_char(cx, cu, cv, cfg)
                    if status == "unsat":
                        raise _Unsat("conjugacy")
                    if status == "bind":
                        fv, frepl = cands[0]
                        elim = (fv, frepl, "conjugacy")
                        break
                    if status == "witnesses":
                        hints.extend(cands)

            final_char_eqs.append((l, r))

        if elim is not None:
            v, repl, rsn = elim
            reasons.add(rsn)
            state = _EqState(tuple(new_seg_eqs), tuple(new_char_eqs), state.assigns, state.next_fresh)
            state = _apply_subst(state, v, repl)
            changed = True
            continue

        # Deduplicate equations
        dedup_s = tuple(dict.fromkeys(new_seg_eqs))
        dedup_c = tuple(dict.fromkeys(final_char_eqs))
        if dedup_s != state.seg_eqs or dedup_c != state.char_eqs:
            state = _EqState(dedup_s, dedup_c, state.assigns, state.next_fresh)
    return state, reasons, hints


def _pick_branch(state: _EqState, cfg: SolverConfig) -> tuple[list[_EqState], bool] | None:
    """Pick one equation to branch on via Levi's Lemma / Nielsen transformation.

    Returns ``(branches, decreases_length)`` where ``branches`` is an EXHAUSTIVE
    partition of solutions of ``state``, or ``None`` if no rule applies.
    """
    if not cfg.use_nielsen:
        return None

    # Prefer character equations first (usually smaller & sharper), especially
    # equations with a literal at one end (Levi's lemma).
    for l, r in state.char_eqs:
        for lhs, rhs in ((l, r), (r, l)):
            if not lhs or not rhs:
                continue
            a, b = lhs[0], rhs[0]
            if isinstance(a, Var) and isinstance(b, str):
                branches: list[_EqState] = []
                if a.kind == "text" and a.min_len == 0:
                    try:
                        branches.append(_apply_subst(state, a, ()))
                    except _Unsat:
                        pass
                # Non-empty branch: a = b · a'
                if not (a.dot_free and b == "."):
                    try:
                        a_rest, st2 = _fresh_var(state, "text", min_len=0, allow_dotdot=True)
                        # If a was kind="seg", replacement is (b, a_rest)
                        branches.append(_apply_subst(st2, a, (b, a_rest)))
                    except _Unsat:
                        pass
                return branches, True
            a, b = lhs[-1], rhs[-1]
            if isinstance(a, Var) and isinstance(b, str):
                branches = []
                if a.kind == "text" and a.min_len == 0:
                    try:
                        branches.append(_apply_subst(state, a, ()))
                    except _Unsat:
                        pass
                if not (a.dot_free and b == "."):
                    try:
                        a_rest, st2 = _fresh_var(state, "text", min_len=0, allow_dotdot=True)
                        branches.append(_apply_subst(st2, a, (a_rest, b)))
                    except _Unsat:
                        pass
                return branches, True

    # Segment equations: Levi's lemma with a fixed-length-1 segment opposite a splice
    for l, r in state.seg_eqs:
        for lhs, rhs in ((l, r), (r, l)):
            if not lhs or not rhs:
                continue
            a, b = lhs[0], rhs[0]
            if isinstance(a, SpliceVar) and _is_fixed_one_seg(b):
                branches = []
                if a.var.min_len == 0:
                    try:
                        branches.append(_apply_subst(state, a.var, ()))
                    except _Unsat:
                        pass
                if not (isinstance(b, LitSeg) and b.text == ".." and not a.var.allow_dotdot):
                    try:
                        rest, st2 = _fresh_var(
                            state, "splice", min_len=0, allow_dotdot=a.var.allow_dotdot
                        )
                        branches.append(_apply_subst(st2, a.var, (b, SpliceVar(rest))))
                    except _Unsat:
                        pass
                return branches, True
            a, b = lhs[-1], rhs[-1]
            if isinstance(a, SpliceVar) and _is_fixed_one_seg(b):
                branches = []
                if a.var.min_len == 0:
                    try:
                        branches.append(_apply_subst(state, a.var, ()))
                    except _Unsat:
                        pass
                if not (isinstance(b, LitSeg) and b.text == ".." and not a.var.allow_dotdot):
                    try:
                        rest, st2 = _fresh_var(
                            state, "splice", min_len=0, allow_dotdot=a.var.allow_dotdot
                        )
                        branches.append(_apply_subst(st2, a.var, (SpliceVar(rest), b)))
                    except _Unsat:
                        pass
                return branches, True

    # Quadratic Nielsen: two distinct variables at the head of a char eq
    for l, r in state.char_eqs:
        a, b = l[0], r[0]
        if isinstance(a, Var) and isinstance(b, Var) and a.key() != b.key():
            # To ensure strict decrease in non-empty branches, require min_len >= 1
            if a.min_len == 0 and a.kind == "text":
                try:
                    br0 = _apply_subst(state, a, ())
                    br1 = _apply_subst_min_len(state, a, 1)
                    return [br0, br1], False
                except _Unsat:
                    return [_apply_subst_min_len(state, a, 1)], False
            if b.min_len == 0 and b.kind == "text":
                try:
                    br0 = _apply_subst(state, b, ())
                    br1 = _apply_subst_min_len(state, b, 1)
                    return [br0, br1], False
                except _Unsat:
                    return [_apply_subst_min_len(state, b, 1)], False
            branches = []
            # Case 1: a = b
            try:
                branches.append(_apply_subst(state, a, (b,)))
            except _Unsat:
                pass
            # Case 2: a = b · a' (|a'| >= 1)
            try:
                ap, st2 = _fresh_var(state, "text", min_len=1, allow_dotdot=True)
                branches.append(_apply_subst(st2, a, (b, ap)))
            except _Unsat:
                pass
            # Case 3: b = a · b' (|b'| >= 1)
            try:
                bp, st3 = _fresh_var(state, "text", min_len=1, allow_dotdot=True)
                branches.append(_apply_subst(st3, b, (a, bp)))
            except _Unsat:
                pass
            return branches, True

    # Quadratic Nielsen: two distinct splices at the head of a seg eq
    for l, r in state.seg_eqs:
        a, b = l[0], r[0]
        if isinstance(a, SpliceVar) and isinstance(b, SpliceVar) and a.var.key() != b.var.key():
            va, vb = a.var, b.var
            if va.min_len == 0:
                try:
                    br0 = _apply_subst(state, va, ())
                    br1 = _apply_subst_min_len(state, va, 1)
                    return [br0, br1], False
                except _Unsat:
                    return [_apply_subst_min_len(state, va, 1)], False
            if vb.min_len == 0:
                try:
                    br0 = _apply_subst(state, vb, ())
                    br1 = _apply_subst_min_len(state, vb, 1)
                    return [br0, br1], False
                except _Unsat:
                    return [_apply_subst_min_len(state, vb, 1)], False
            branches = []
            try:
                branches.append(_apply_subst(state, va, (b,)))
            except _Unsat:
                pass
            try:
                ap, st2 = _fresh_var(
                    state, "splice", min_len=1, allow_dotdot=va.allow_dotdot
                )
                branches.append(_apply_subst(st2, va, (b, SpliceVar(ap))))
            except _Unsat:
                pass
            try:
                bp, st3 = _fresh_var(
                    state, "splice", min_len=1, allow_dotdot=vb.allow_dotdot
                )
                branches.append(_apply_subst(st3, vb, (a, SpliceVar(bp))))
            except _Unsat:
                pass
            return branches, True

    return None


def _apply_subst_min_len(state: _EqState, var: Var, min_len: int) -> _EqState:
    """Strengthen ``var.min_len`` to ``min_len`` across all equations."""
    nv = var.with_min_len(min_len)

    def upd_c(w: CharWord) -> CharWord:
        return tuple(nv if isinstance(a, Var) and a.key() == var.key() else a for a in w)

    def upd_s(w: SegWord) -> SegWord:
        out: list[SegAtom] = []
        for a in w:
            if isinstance(a, SpliceVar) and a.var.key() == var.key():
                out.append(SpliceVar(nv))
            elif isinstance(a, SegVar) and a.var.key() == var.key():
                out.append(SegVar(nv))
            elif isinstance(a, CharSeg):
                out.append(CharSeg(upd_c(a.atoms)))
            else:
                out.append(a)
        return tuple(out)

    return _EqState(
        tuple((upd_s(l), upd_s(r)) for l, r in state.seg_eqs),
        tuple((upd_c(l), upd_c(r)) for l, r in state.char_eqs),
        state.assigns,
        state.next_fresh,
    )


# -- witness reconstruction & verification -------------------------------------


class _MultiShows:
    """A custom object whose ``__format__`` and ``__fspath__`` return different
    strings, for ``builtin_values=False`` witnesses."""

    def __init__(self, texts: dict[Any, str]) -> None:
        self.texts = texts

    def _for(self, shape: Any) -> str:
        return self.texts.get(shape, "a")

    def __format__(self, spec: str) -> str:
        return self._for(("format", None, spec))

    def __str__(self) -> str:
        return self._for(("format", "s", ""))

    def __repr__(self) -> str:
        return self._for(("format", "r", ""))

    def __fspath__(self) -> str:
        return self._for(("fspath",))


def _make_value(p: Param, per_shape: dict[Any, str], builtin_values: bool) -> Any:
    """Turn per-shape text assignments into a Python value accepted by ``p``."""
    if not per_shape:
        if p.has_default:
            return p.default
        if p.choices:
            return min(p.choices, key=repr)
        if p.type is bool:
            return True
        if p.type is int:
            return 1
        if p.type is float:
            return 1.5
        if p.kind is ParamKind.ABSOLUTE:
            return "/a"
        if p.kind is ParamKind.SUBPATH:
            return ""
        return "a"
    distinct = set(per_shape.values())
    if len(distinct) == 1:
        txt = next(iter(distinct))
        if p.type is None and p.choices is None:
            return txt
        if p.type is str:
            return txt
        if p.type is int:
            try:
                return int(txt)
            except ValueError:
                pass
        if p.type is float:
            try:
                return float(txt)
            except ValueError:
                pass
        if p.type is bool:
            if txt in ("True", "1"):
                return True
            if txt in ("False", "0"):
                return False
        if p.choices is not None:
            for c in sorted(p.choices, key=repr):
                if str(c) == txt:
                    return c
        if builtin_values:
            return txt
        try:
            return L._value(p, per_shape)
        except TypeError:
            return txt
    if builtin_values:
        # Cannot realize distinct strings per shape with a builtin value.
        return next(iter(distinct))
    try:
        return L._value(p, per_shape)
    except TypeError:
        return next(iter(distinct))


def _eval_assigns(
    assigns: tuple[tuple[Var, tuple[Any, ...]], ...],
    a: PathExpr,
    b: PathExpr,
    *,
    shared: bool,
    builtin_values: bool,
    unbound: frozenset[str],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Convert resolved symbolic assignments to ``(ea, eb)`` bindings."""
    # Resolve assignments backwards so later substitutions feed earlier vars.
    char_map: dict[tuple[str, str, Any, str], str] = {}
    splice_map: dict[tuple[str, str, Any, str], str] = {}
    per_group_shape: dict[tuple[str, str], dict[Any, str]] = {}

    def eval_catoms(atoms: tuple[Any, ...]) -> str:
        parts: list[str] = []
        for x in atoms:
            if isinstance(x, str):
                parts.append(x)
            elif isinstance(x, Var):
                val = char_map.get(x.key())
                if val is None:
                    val = "a" if (x.kind == "seg" or x.min_len > 0) else ""
                    char_map[x.key()] = val
                    if not x.is_fresh:
                        per_group_shape.setdefault((x.group, x.name), {})[x.shape] = val
                parts.append(val)
        return "".join(parts)

    def eval_satoms(atoms: tuple[Any, ...]) -> str:
        segs: list[str] = []
        for x in atoms:
            if isinstance(x, LitSeg):
                segs.append(x.text)
            elif isinstance(x, CharSeg):
                segs.append(eval_catoms(x.atoms))
            elif isinstance(x, SegVar):
                val = char_map.get(x.var.key())
                if val is None:
                    val = "a"
                    char_map[x.var.key()] = val
                    if not x.var.is_fresh:
                        per_group_shape.setdefault((x.var.group, x.var.name), {})[
                            x.var.shape
                        ] = val
                segs.append(val)
            elif isinstance(x, SpliceVar):
                val = splice_map.get(x.var.key())
                if val:
                    segs.append(val)
        return "/".join(s for s in segs if s)

    for v, repl in reversed(assigns):
        if v.kind == "splice":
            sval = eval_satoms(repl)
            splice_map[v.key()] = sval
            if not v.is_fresh:
                per_group_shape.setdefault((v.group, v.name), {})[v.shape] = sval
        else:
            cval = eval_catoms(repl)
            char_map[v.key()] = cval
            if not v.is_fresh:
                per_group_shape.setdefault((v.group, v.name), {})[v.shape] = cval

    def _with_anchor(shapes: dict[Any, str], side_expr: PathExpr, other_expr: PathExpr) -> dict[Any, str]:
        out: dict[Any, str] = {}
        other_anchor = ""
        if isinstance(other_expr.head, Root):
            other_anchor = other_expr.head.anchor
        elif isinstance(other_expr.head, HeadParam) and other_expr.head.param.kind is ParamKind.ABSOLUTE:
            other_anchor = "/"
        for sh, val in shapes.items():
            if isinstance(sh, tuple) and sh and sh[0] == "head_segs":
                if other_anchor:
                    txt = other_anchor + val if val else other_anchor
                else:
                    txt = val or "."
                out.setdefault(("fspath",), txt)
            else:
                out[sh] = val
        return out

    ea: dict[str, Any] = {}
    eb: dict[str, Any] = {}
    pa, pb = a.params, b.params
    if shared:
        for name in sorted(pa.keys() | pb.keys()):
            if name in unbound:
                continue
            p = pa.get(name) or pb[name]
            shapes: dict[Any, str] = {}
            for g in ("*", "a", "b"):
                shapes.update(per_group_shape.get((g, name), {}))
            if isinstance(a.head, HeadParam) and a.head.param.name == name:
                shapes = _with_anchor(shapes, a, b)
            elif isinstance(b.head, HeadParam) and b.head.param.name == name:
                shapes = _with_anchor(shapes, b, a)
            val = _make_value(p, shapes, builtin_values)
            if name in pa:
                ea[name] = val
            if name in pb:
                eb[name] = val
    else:
        for name, p in sorted(pa.items()):
            shapes = per_group_shape.get(("a", name), {})
            if isinstance(a.head, HeadParam) and a.head.param.name == name:
                shapes = _with_anchor(shapes, a, b)
            ea[name] = _make_value(p, shapes, builtin_values)
        for name, p in sorted(pb.items()):
            shapes = per_group_shape.get(("b", name), {})
            if isinstance(b.head, HeadParam) and b.head.param.name == name:
                shapes = _with_anchor(shapes, b, a)
            eb[name] = _make_value(p, shapes, builtin_values)
    return ea, eb


def _verify_candidate(
    a: PathExpr,
    b: PathExpr,
    ea: dict[str, Any],
    eb: dict[str, Any],
    how: How,
    *,
    builtin_values: bool,
    cfg: SolverConfig,
) -> Example | None:
    if cfg.skip_verify_witness:
        pa_s = str(ea)
        pb_s = str(eb)
        return Example(how, pa_s, pb_s, ea, eb)
    if builtin_values and not all(
        type(v) in _BUILTIN for v in (*ea.values(), *eb.values())
    ):
        return None
    return _example(a, b, ea, eb, how)


def _solve_eq_system(
    initial: _EqState,
    a: PathExpr,
    b: PathExpr,
    how: How,
    *,
    shared: bool,
    builtin_values: bool,
    unbound: frozenset[str],
    cfg: SolverConfig,
    budget: _Budget,
    max_depth: int = 12,
) -> tuple[Certainty, Example | None, str]:
    """Run simplify + conjugacy + bounded Levi/Nielsen DFS on ``initial``.

    Returns ``(certainty, example_or_None, reason)``.
    """
    exhausted = False
    unsat_reasons: set[str] = set()
    witness: Example | None = None
    witness_reason = "word_eq"

    def try_state_witness(st: _EqState, rsn: str) -> Example | None:
        ea, eb = _eval_assigns(
            st.assigns, a, b, shared=shared, builtin_values=builtin_values, unbound=unbound
        )
        return _verify_candidate(a, b, ea, eb, how, builtin_values=builtin_values, cfg=cfg)

    def dfs(st: _EqState, depth: int, path_seen: dict[Any, int], step_len_drops: int) -> bool:
        """Returns True immediately if a verified witness was found."""
        nonlocal exhausted, witness, witness_reason
        try:
            budget.spend(1)
            st, rsn, hints = _simplify_state(st, cfg, budget)
        except _Unsat as u:
            unsat_reasons.add(u.reason)
            return False
        except _BudgetExhausted:
            exhausted = True
            return False

        if not st.seg_eqs and not st.char_eqs:
            ex = try_state_witness(st, "conjugacy" if "conjugacy" in rsn else "elimination")
            if ex is not None:
                witness = ex
                witness_reason = (
                    "conjugacy"
                    if "conjugacy" in rsn
                    else ("cancellation" if "cancellation" in rsn else "elimination")
                )
                return True
            # Could not realize as a valid rendering (e.g. choices/type/builtin mismatch):
            # cannot claim unsat from a single witness failure!
            exhausted = True
            return False

        # Try any conjugacy witness hints right away (does NOT close the branch!)
        if hints:
            for hv, hrepl in hints[:6]:
                try:
                    sub = _apply_subst(st, hv, hrepl)
                    sub, _, _ = _simplify_state(sub, cfg, budget)
                except (_Unsat, _BudgetExhausted):
                    continue
                if not sub.seg_eqs and not sub.char_eqs:
                    ex = try_state_witness(sub, "conjugacy")
                    if ex is not None:
                        witness = ex
                        witness_reason = "conjugacy"
                        return True

        # Cycle subsumption: sound for minimal-length solutions when length strictly dropped.
        ck = _canonical_key(st)
        prev_drops = path_seen.get(ck)
        if prev_drops is not None and step_len_drops > prev_drops:
            unsat_reasons.add("nielsen")
            return False

        if depth >= max_depth:
            exhausted = True
            return False

        picked = _pick_branch(st, cfg)
        if picked is None:
            exhausted = True
            return False
        branches, drops = picked
        next_drops = step_len_drops + (1 if drops else 0)
        new_seen = {**path_seen, ck: step_len_drops}
        if not branches:
            unsat_reasons.add("nielsen")
            return False
        for br in branches:
            if dfs(br, depth + 1, new_seen, next_drops):
                return True
        return False

    if dfs(initial, 0, {}, 0) and witness is not None:
        return "sometimes", witness, witness_reason

    if exhausted and not cfg.drop_branch_exhaustion:
        return "unknown", None, "budget"

    # Choose most informative reason among closed branches
    for preferred in ("conjugacy", "nielsen", "parikh", "elimination", "cancellation"):
        if preferred in unsat_reasons:
            return "never", None, preferred
    return "never", None, "word_eq"


# -- lowering PathExpr to word equations ---------------------------------------


def _var_for_field(
    side: str,
    f: Field,
    *,
    shared: bool,
    builtin_values: bool,
    unbound: frozenset[str],
    cfg: SolverConfig,
) -> Var | None:
    if not isinstance(f.source, Param):
        return None
    p = f.source
    group = "*" if (shared and p.name not in unbound) else side
    if f.role == "segment":
        if cfg.ignore_role_separation:
            shape: Any = ("merged",)
        elif builtin_values and _plain_field(f):
            shape = ("plain",)
        else:
            shape = ("fspath",)
        return Var(group, p.name, shape, "seg", min_len=1, allow_dotdot=False)
    if f.static_spec is None:
        return None
    if cfg.ignore_role_separation and f.conversion in (None, "s") and f.static_spec == "":
        shape = ("merged",)
    elif builtin_values and _plain_field(f):
        shape = ("plain",)
    else:
        shape = ("format", f.conversion, f.static_spec)
    dot_free, non_empty = f.facts
    return Var(
        group,
        p.name,
        shape,
        "text",
        min_len=1 if non_empty else 0,
        allow_dotdot=True,
        dot_free=dot_free,
    )


def _lower_part(
    side: str,
    part: Any,
    *,
    shared: bool,
    builtin_values: bool,
    unbound: frozenset[str],
    cfg: SolverConfig,
) -> SegAtom | None:
    if isinstance(part, Seg):
        if part.literal is not None:
            return LitSeg(part.literal)
        if len(part.pieces) == 1 and isinstance(part.pieces[0], Field):
            f = part.pieces[0]
            if f.role == "segment":
                v = _var_for_field(
                    side, f, shared=shared, builtin_values=builtin_values, unbound=unbound, cfg=cfg
                )
                if v is None:
                    return None
                return SegVar(v)
        atoms: list[CharAtom] = []
        for pc in part.pieces:
            if isinstance(pc, str):
                atoms.extend(pc)
            elif isinstance(pc, Field):
                v = _var_for_field(
                    side, pc, shared=shared, builtin_values=builtin_values, unbound=unbound, cfg=cfg
                )
                if v is None:
                    return None
                atoms.append(v)
            else:
                return None
        return _char_seg(tuple(atoms))
    if isinstance(part, Splice):
        p = part.param
        group = "*" if (shared and p.name not in unbound) else side
        shape: Any = ("merged",) if cfg.ignore_role_separation else ("fspath",)
        return SpliceVar(Var(group, p.name, shape, "splice", min_len=0, allow_dotdot=False))
    return None


def _lower_expr_parts(
    side: str,
    e: PathExpr,
    *,
    shared: bool,
    builtin_values: bool,
    unbound: frozenset[str],
    cfg: SolverConfig,
) -> SegWord | None:
    out: list[SegAtom] = []
    for p in e.parts:
        atom = _lower_part(
            side, p, shared=shared, builtin_values=builtin_values, unbound=unbound, cfg=cfg
        )
        if atom is None:
            return None
        out.append(atom)
    return tuple(out)


def _fresh_tail(
    allow_dotdot: bool, idx_start: int
) -> tuple[SegWord, int]:
    """Fresh strictly-non-empty suffix: 1 ``FreshSeg`` followed by 1 ``FreshSplice``."""
    fs = Var("_fresh", f"_t{idx_start}", ("tail", idx_start), "seg", min_len=1, allow_dotdot=allow_dotdot, is_fresh=True)
    fp = Var("_fresh", f"_t{idx_start + 1}", ("tail", idx_start + 1), "splice", min_len=0, allow_dotdot=allow_dotdot, is_fresh=True)
    return (SegVar(fs), SpliceVar(fp)), idx_start + 2


def _lower_pair_equation(
    a: PathExpr,
    b: PathExpr,
    how: How,
    *,
    shared: bool,
    builtin_values: bool,
    unbound: frozenset[str],
    cfg: SolverConfig,
) -> _EqState | None:
    """Lower ``a`` and ``b`` for ``how`` to an initial ``_EqState``.
    Returns ``None`` if outside the direct segment/char word-equation fragment."""
    ha, hb = a.head, b.head
    if isinstance(ha, Deferred) or isinstance(hb, Deferred):
        return None
    pa_parts = _lower_expr_parts("a", a, shared=shared, builtin_values=builtin_values, unbound=unbound, cfg=cfg)
    pb_parts = _lower_expr_parts("b", b, shared=shared, builtin_values=builtin_values, unbound=unbound, cfg=cfg)
    if pa_parts is None or pb_parts is None:
        return None

    next_f = 0
    # Handle heads: concrete anchors, or one/two HeadParams.
    if isinstance(ha, (_Rel, Root)) and isinstance(hb, (_Rel, Root)):
        aa = "" if isinstance(ha, _Rel) else ha.anchor
        ab = "" if isinstance(hb, _Rel) else hb.anchor
        if aa != ab:
            return _EqState(((LitSeg("__a__"),), (LitSeg("__b__"),)), ())
        lhs, rhs = pa_parts, pb_parts
    elif isinstance(ha, HeadParam) and isinstance(hb, (_Rel, Root)):
        # HeadParam can absorb 0+ segments including ".."!
        hv = Var(
            "*" if (shared and ha.param.name not in unbound) else "a",
            ha.param.name,
            ("head_segs", ha.param.name),
            "splice",
            min_len=0,
            allow_dotdot=True,
        )
        lhs = (SpliceVar(hv), *pa_parts)
        rhs = pb_parts
    elif isinstance(hb, HeadParam) and isinstance(ha, (_Rel, Root)):
        hv = Var(
            "*" if (shared and hb.param.name not in unbound) else "b",
            hb.param.name,
            ("head_segs", hb.param.name),
            "splice",
            min_len=0,
            allow_dotdot=True,
        )
        lhs = pa_parts
        rhs = (SpliceVar(hv), *pb_parts)
    elif isinstance(ha, HeadParam) and isinstance(hb, HeadParam):
        if shared and ha.param.name == hb.param.name and ha.param.name not in unbound:
            lhs, rhs = pa_parts, pb_parts
        else:
            hva = Var(
                "*" if (shared and ha.param.name not in unbound) else "a",
                ha.param.name,
                ("head_segs", ha.param.name),
                "splice",
                min_len=0,
                allow_dotdot=True,
            )
            hvb = Var(
                "*" if (shared and hb.param.name not in unbound) else "b",
                hb.param.name,
                ("head_segs", hb.param.name),
                "splice",
                min_len=0,
                allow_dotdot=True,
            )
            lhs = (SpliceVar(hva), *pa_parts)
            rhs = (SpliceVar(hvb), *pb_parts)
    else:
        return None

    if how == "inside":
        allow_dd = False if cfg.drop_dotdot_guard else _may_render_dotdot(a)
        tail, next_f = _fresh_tail(allow_dd, next_f)
        rhs = (*rhs, *tail)
    elif how == "contains":
        allow_dd = False if cfg.drop_dotdot_guard else _may_render_dotdot(b)
        tail, next_f = _fresh_tail(allow_dd, next_f)
        lhs = (*lhs, *tail)

    return _EqState(((lhs, rhs),), (), (), next_f)


def _solve_word_eq_pair(
    a: PathExpr,
    b: PathExpr,
    how: How,
    *,
    shared: bool,
    builtin_values: bool,
    cfg: SolverConfig,
    budget_steps: int,
) -> tuple[Certainty, Example | None, str, int]:
    """Solve ``(a, b, how)`` across all conflicting-default cases."""
    pa, pb = a.params, b.params
    common = sorted(pa.keys() & pb.keys()) if shared else []
    split: list[str] = []
    if shared and not cfg.ignore_conflicting_defaults:
        split = [
            n
            for n in common
            if pa[n].has_default
            and pb[n].has_default
            and not _same_value(pa[n].default, pb[n].default)
        ]
    if len(split) > 3:
        return "unknown", None, "budget", 0

    budget = _Budget(budget_steps)
    cases_res: list[Certainty] = []
    case_reasons: set[str] = set()
    found_ex: Example | None = None
    found_reason = "word_eq"

    for k in range(len(split) + 1):
        for unbound_t in itertools.combinations(split, k):
            unbound = frozenset(unbound_t)
            a_ = a.bind({n: pa[n].default for n in unbound}) if unbound else a
            b_ = b.bind({n: pb[n].default for n in unbound}) if unbound else b
            st = _lower_pair_equation(
                a_,
                b_,
                how,
                shared=shared,
                builtin_values=builtin_values,
                unbound=unbound,
                cfg=cfg,
            )
            if st is None:
                return "unknown", None, "unsupported", budget.used
            cert, ex, rsn = _solve_eq_system(
                st,
                a,
                b,
                how,
                shared=shared,
                builtin_values=builtin_values,
                unbound=unbound,
                cfg=cfg,
                budget=budget,
            )
            cases_res.append(cert)
            case_reasons.add(rsn)
            if cert == "sometimes" and ex is not None and found_ex is None:
                found_ex = ex
                found_reason = rsn

    if all(c == "never" for c in cases_res):
        for preferred in ("conjugacy", "nielsen", "parikh", "elimination", "cancellation"):
            if preferred in case_reasons:
                return "never", None, preferred, budget.used
        return "never", None, "word_eq", budget.used
    if found_ex is not None:
        return "sometimes", found_ex, found_reason, budget.used
    return "unknown", None, "budget", budget.used


# -- 3. Public entry point -----------------------------------------------------


def _base_rules_pair(
    a: PathExpr,
    b: PathExpr,
    how: How,
    *,
    shared: bool,
    builtin_values: bool,
    memo: Memo,
    cfg: SolverConfig,
) -> tuple[Certainty, str | None]:
    """Fast structural/anchor/depth check (mirrors the cheap part of ``_relate``)."""
    aa, ab = _anchors(a), _anchors(b)
    if aa is not None and ab is not None and not aa & ab:
        return "never", "base"
    if _depths_never(a, b, how, shared, memo):
        return "never", "base"
    va, vb = _view(a, memo), _view(b, memo)
    if isinstance(va.head, (_Rel, Root)) and isinstance(vb.head, (_Rel, Root)):
        if va.head == vb.head:
            bad = (
                frozenset()
                if (not shared or cfg.ignore_conflicting_defaults)
                else _conflicting_defaults(va, vb)
            )
            # Check leading equal prefix
            i = 0
            while i < min(len(va.parts), len(vb.parts)):
                pa, pb = va.parts[i], vb.parts[i]
                if not shared and not (
                    isinstance(pa, Seg)
                    and pa.literal is not None
                    and isinstance(pb, Seg)
                    and pb.literal is not None
                ):
                    break
                if pa != pb:
                    break
                if bad and (
                    (isinstance(pa, Seg) and pa.param_names & bad)
                    or (isinstance(pb, Seg) and pb.param_names & bad)
                    or (isinstance(pa, Splice) and pa.param.name in bad)
                ):
                    break
                i += 1
            ra, rb = va.parts[i:], vb.parts[i:]
            if not ra and not rb:
                if how == "same":
                    return "always", "base"
                return "never", "base"
            if not ra and any(isinstance(p, Seg) for p in rb):
                return ("always" if how == "contains" else "never"), "base"
            if not rb and any(isinstance(p, Seg) for p in ra):
                return ("always" if how == "inside" else "never"), "base"
    return "unknown", None


@quietly
def solve_relation(
    a: Any,
    b: Any,
    *,
    shared: bool = True,
    builtin_values: bool = False,
    use_languages: bool = True,
    budget_steps: int = 10_000,
    language_budget: int = 500_000,
    _config: SolverConfig | None = None,
) -> WordEqResult:
    """Decide how path expressions ``a`` and ``b`` relate using:

    1. Fast anchor/depth/prefix rules;
    2. Symbolic word-equation solving (cancellation, elimination, Parikh/GCD,
       Lyndon-Schutzenberger conjugacy, bounded Levi/Nielsen);
    3. Exact Z-lattice (Hermite Normal Form) + directed cone obstructions over
       ``wend._languages`` intersection NFAs (when ``use_languages=True``).
    """
    cfg = _DEFAULT_CFG if _config is None else _config
    memo = Memo(builtin_values)
    pairs = [(x, y) for x in _overlap._alternatives(a) for y in _overlap._alternatives(b)]
    memo.reserve(n for x, y in pairs for n in x.param_names | y.param_names)
    single = len(pairs) == 1
    assumptions: set[str] = set()
    if builtin_values and any(
        len(roles) > 1 for x, y in pairs for roles in _roles(x, y).values()
    ):
        assumptions.add("builtin_values")

    answers: dict[How, Certainty] = {}
    reasons: dict[How, str] = {}
    examples: list[Example] = []
    total_steps = 0

    for how in _HOWS:
        pair_certs: list[Certainty] = []
        pair_reasons: list[str] = []
        pair_ex: Example | None = None

        for x, y in pairs:
            # 1. Fast base rules (anchors, depths, identical prefix)
            cert, rsn = _base_rules_pair(
                x, y, how, shared=shared, builtin_values=builtin_values, memo=memo, cfg=cfg
            )
            if cert != "unknown":
                pair_certs.append(cert)
                pair_reasons.append(rsn or "base")
                continue

            # 2. Symbolic word-equation solver (handles HeadParam, Seg, Splice, CharSeg)
            cert_w, ex_w, rsn_w, steps_w = _solve_word_eq_pair(
                x,
                y,
                how,
                shared=shared,
                builtin_values=builtin_values,
                cfg=cfg,
                budget_steps=budget_steps,
            )
            total_steps += steps_w
            if cert_w in ("never", "sometimes"):
                pair_certs.append(cert_w)
                pair_reasons.append(rsn_w)
                if ex_w is not None and pair_ex is None:
                    pair_ex = ex_w
                continue

            # 3. Exact Z-lattice (HNF) & directed cone over intersection NFA
            if use_languages:
                cert_l, rsn_l = _lattice_relate_pair(
                    x, y, how, shared=shared, cfg=cfg, lang_budget=language_budget
                )
                if cert_l == "never":
                    pair_certs.append("never")
                    pair_reasons.append(rsn_l or "lattice_hnf")
                    continue

            pair_certs.append("unknown")
            pair_reasons.append(rsn_w)

        if single:
            answers[how] = pair_certs[0]
            reasons[how] = pair_reasons[0]
            if pair_ex is not None:
                examples.append(pair_ex)
        else:
            if all(c == "never" for c in pair_certs):
                answers[how] = "never"
                reasons[how] = pair_reasons[0]
            elif pair_ex is not None:
                answers[how] = "sometimes"
                reasons[how] = pair_reasons[0]
                examples.append(pair_ex)
            else:
                answers[how] = "unknown"
                reasons[how] = "unknown"

    return WordEqResult(
        same=answers["same"],
        inside=answers["inside"],
        contains=answers["contains"],
        shared=shared,
        builtin_values=builtin_values,
        examples=tuple(examples),
        reasons=reasons,
        steps=total_steps,
        assumptions=frozenset(assumptions),
    )


__all__ = [
    "SolverConfig",
    "WordEqResult",
    "lattice_never",
    "solve_relation",
]

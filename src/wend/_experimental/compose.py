"""Compositional summaries of nested and parameterised pipelines, before any
binding (research prototype; the model, its lemmas and their proofs are in
docs/journal/2026-12-24-compositional-effects.md).

`wend.effects.EffectGraph` relates a flat set of steps under one set of
bindings. Here a pipeline is a term::

    block ::= Step                 one step
            | Seq(name=block, ..)  one after another; a failure stops it
            | Par(name=block, ..)  at once, in any interleaving
            | Each(index, block)   one instance per key of an `Index`, at once
            | Bound(block, {..})   the block with some parameters substituted

and each term has a `Summary`, computed from its parts' summaries alone:

- its *uses*: every declared path, with what is done to it (the footprint).
  A requirement met inside a block leaves its needs, never its footprint;
- its *needs*: what each required atom relies on (`Need.status`);
- its *facts*: what is known once the block completes;
- its *clashes*: pairs of ports that may run at once and interfere. Some are
  *conditional*: they vanish if a directory exists, and are discharged, like
  a requirement, by whatever establishes it.

Every answer rests on `ASSUMPTIONS`, and on those `Summary.assumptions` adds.
What is claimed (each checked by `wend._experimental.small_world`, which
shares no code with this module):

1. a ``"discharged"`` need holds whenever its step starts, and a
   ``"refuted"`` one fails, in every interleaving;
2. an ``"entry"`` need holds when its step starts if it held when the whole
   block did;
3. every fact holds once the block completes;
4. a block with no clash has one outcome and one final tree per start,
   whatever the interleaving;
5. `relax` and `fuse` name reorderings that reach the same final tree
   whenever either order completes;
6. all of this survives `Summary.bind`, which refuses a substitution that
   *widens* what a parameter may be.

Paths are related by `wend.relate`'s analysis alone; the one rule added is
`_separated`, for two instances whose keys differ, which no relation of two
expressions can say.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from .._expr import Field, PathExpr, Root, Seg, Splice, Template, Text, _Rel
from .._params import NO_DEFAULT, Kind, Param
from .._relate import (
    Analysis,
    Certainty,
    How,
    Memo,
    _alike,
    _apart_segments,
    _common,
    _conflicting_defaults,
    _plain_field,
    _view,
    either,
)
from ..conditions import Step


__all__ = [
    "ASSUMPTIONS",
    "Bound",
    "Clash",
    "Each",
    "Fact",
    "Index",
    "Need",
    "Par",
    "Seq",
    "Summary",
    "Use",
    "WideningError",
    "each",
    "fuse",
    "par",
    "relax",
    "seq",
    "summarise",
]

ASSUMPTIONS = frozenset(
    {"closed world", "declared effects", "lexical identity", "one user"}
)
"""What every answer rests on. The first three are `wend.effects.ASSUMPTIONS`.
*One user*: every step's checks see the same permissions, and no step changes
those of a path that exists."""

Status = Literal["discharged", "refuted", "entry", "at risk", "local"]

_HOWS: tuple[How, ...] = ("same", "inside", "contains")
_KEPT = frozenset({"exists", "absent", "file", "dir", "read", "list"})
_PRESENT = frozenset({"exists", "read", "list"})
_IMPLIES = {"read": ("exists",), "list": ("exists", "dir")}
_EXCLUSIVE = (
    ("exists", "absent"),
    ("absent", "read"),
    ("absent", "list"),
    ("file", "list"),
)
_PRIME = "′"
_OF = "∈"


# -- terms ---------------------------------------------------------------------


@dataclass(frozen=True)
class Index:
    """A finite set of keys, fixed for the whole run: one value, or tuple of
    values, of ``params`` for each instance of an `Each` over it. Two `Each`
    over one index have the same keys. No two keys are the same: some
    component differs, both by ``!=`` and by ``str``. ``nonempty=True``
    promises there is at least one, without which an `Each` establishes
    nothing outside itself."""

    name: str
    params: tuple[str, ...]
    nonempty: bool = False

    def __init__(self, name: str, *params: Param | str, nonempty: bool = False):
        names = tuple(p if isinstance(p, str) else p.name for p in params)
        if not names or len(set(names)) != len(names):
            raise ValueError("an index names one or more different parameters")
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "params", names)
        object.__setattr__(self, "nonempty", nonempty)

    def key(self, param: str) -> str:
        """The name ``param`` has in a summary: one no pipeline's own
        parameter has, so a key never captures one nor is captured."""
        return f"{param}{_OF}{self.name}"

    @property
    def keys(self) -> frozenset[str]:
        return frozenset(map(self.key, self.params))


class _Block:
    def bind(self, mapping: Mapping[str, Any] | None = None, /, **kw: Any) -> Bound:
        """This block with some free parameters substituted, all at once. An
        `Each`'s keys are bound by it, so they are neither replaced nor
        captured."""
        return Bound(self, {**(mapping or {}), **kw})


class _Named(_Block):
    parts: dict[str, Any]

    def __init__(self, parts: Mapping[str, Any] | None = None, /, **named: Any):
        self.parts = {**(parts or {}), **named}

    def __repr__(self) -> str:
        return f"{type(self).__name__}({', '.join(self.parts)})"


class Seq(_Named):
    """Blocks run one after another: each starts once the one before it has
    completed, and none does after a failure."""


class Par(_Named):
    """Blocks run at once, in any interleaving. A failure stops the block it is
    in, not its siblings."""


@dataclass(frozen=True, repr=False)
class Each(_Block):
    """One instance of ``body`` per key of ``index``, at once. Every parameter
    that is not a key has one value across the instances."""

    index: Index
    body: Any

    def __repr__(self) -> str:
        return f"Each({self.index.name}, {self.body!r})"


@dataclass(frozen=True, repr=False)
class Bound(_Block):
    block: Any
    values: Mapping[str, Any]

    def __repr__(self) -> str:
        return f"Bound({self.block!r}, {', '.join(self.values)})"


# -- what a summary holds ----------------------------------------------------------

Keys = tuple[tuple[str, Index], ...]


@dataclass(frozen=True)
class Use:
    """One declared path of one step. ``keys`` are those of the `Each`es around
    it, over which it ranges."""

    where: str
    port: str
    expr: PathExpr
    verbs: frozenset[str]
    requires: frozenset[str]
    ensures: frozenset[str]
    # the paths the same step requires present: it does nothing without them
    present: tuple[PathExpr, ...] = field(default=(), repr=False)
    keys: Keys = field(default=(), repr=False)

    @property
    def supplies(self) -> bool:
        return bool(self.verbs & {"create", "write"})

    @property
    def deletes(self) -> bool:
        return "delete" in self.verbs

    @property
    def observes(self) -> bool:
        return "exists" in self.requires

    @property
    def changes(self) -> bool:
        """Whether it may change its path: a port that declares neither a verb
        nor that its path exists has an unknown effect, so it may."""
        return self.supplies or self.deletes or not (self.verbs or self.observes)

    @property
    def makes(self) -> bool:
        """Whether it may make its path, and so need the directories above."""
        return self.supplies or (self.changes and not self.deletes)

    @property
    def watches(self) -> bool:
        """Whether it only requires its path to exist."""
        return self.observes and not self.verbs

    def __str__(self) -> str:
        return f"{self.where}.{self.port}"


@dataclass(frozen=True)
class Fact:
    """An atom true of ``expr``'s path, for every key of ``keys``."""

    expr: PathExpr
    atom: str
    by: str
    keys: Keys = field(default=(), repr=False)

    def __str__(self) -> str:
        return f"{self.atom} {self.expr.pattern} (by {self.by})"


@dataclass(frozen=True)
class Need:
    """What one required atom relies on, for every key of ``keys``.

    ``status``:

    - ``"discharged"``: ``by`` makes it true whenever the step starts;
    - ``"refuted"``: ``by`` makes it false: the step never runs;
    - ``"entry"``: the world must provide it, and it is enough that it does so
      when the block starts: no change in the block may end it before the
      step;
    - ``"at risk"``: ``by`` may end it, so nothing is promised;
    - ``"local"``: whether a path may be created or written depends on the
      directories above it at the moment, so it is only known then.
    """

    expr: PathExpr
    atom: str
    where: str
    port: str
    status: Status = "entry"
    by: str | None = None
    keys: Keys = field(default=(), repr=False)
    # The atoms that, true of the path when the block starts, last to the step.
    lasting: frozenset[str] = field(default=_KEPT, repr=False)
    # What the answer rests on, which a sibling must not end.
    rely: tuple[Fact, ...] = field(default=(), repr=False)

    def __str__(self) -> str:
        text = f"{self.where}.{self.port} requires {self.atom} of {self.expr.pattern}"
        by = f" by {self.by}" if self.by else ""
        return f"{text}: {self.status}{by}"


@dataclass(frozen=True)
class Clash:
    """Two ports that may run at once and interfere.

    ``via`` is ``"path"`` (one may change what the other touches), ``"parent"``
    (both may make one missing directory, with different permissions) or
    ``"watch"`` (one requires a directory the other may make). ``needs`` is
    the existence that would remove it, for the last two."""

    x: Use
    y: Use
    via: Literal["path", "parent", "watch"]
    certainty: Certainty
    needs: Need | None = None
    distinct: frozenset[str] = field(default=frozenset(), repr=False)

    @property
    def cleared(self) -> bool:
        return self.needs is not None and self.needs.status == "discharged"

    def __str__(self) -> str:
        paths = f"{self.x.expr.pattern} and {self.y.expr.pattern}"
        text = f"{self.x} x {self.y}: {paths} ({self.certainty}, {self.via})"
        if self.needs is not None:
            text += f", unless {self.needs.expr.pattern} exists"
        return text


class WideningError(ValueError):
    """A substitution lets a parameter be what its declaration did not, so
    what was proved of the block need not hold of the instance."""


@dataclass(frozen=True)
class Options:
    builtin_values: bool = True
    thorough: bool = False
    open_parents: bool = False


@dataclass(frozen=True)
class Summary:
    """What a block does to its paths, and what it relies on (see the module
    docstring). `Summary`s compose: `seq`, `par` and `each` build the summary
    of a block from its parts'."""

    uses: tuple[Use, ...]
    needs: tuple[Need, ...]
    facts: tuple[Fact, ...]
    all_clashes: tuple[Clash, ...] = ()
    # Facts a later change may have ended, with every change since they were
    # known: what one implied may still hold (that a directory exists, say, once
    # a file in it is deleted).
    ended: tuple[tuple[Fact, tuple[Use, ...]], ...] = field(default=(), repr=False)
    options: Options = Options()
    indexes: tuple[Index, ...] = ()
    # Whether an answer may rest on two keys being different (`_separated`).
    distinct: bool = False
    # What was said to exist when the block starts, and so is not composed.
    start: tuple[PathExpr, ...] = ()

    @property
    def clashes(self) -> tuple[Clash, ...]:
        """The clashes nothing in the block removes."""
        return tuple(c for c in self.all_clashes if not c.cleared)

    @property
    def deterministic(self) -> bool:
        """Whether no interleaving can be told from another (claim 4)."""
        return not self.clashes

    @property
    def conditions(self) -> tuple[PathExpr, ...] | None:
        """The directories that must exist when the block starts for it to have
        no clash, for every key of those one names (see `given`), or None if
        that is not enough."""
        needs = [c.needs for c in self.clashes]
        if any(n is None or n.status != "entry" for n in needs):
            return None
        paths = _Paths(self.options)
        out: list[Need] = []
        for n in filter(None, needs):
            # One that is there wherever another is adds nothing.
            if any(
                paths.holds(self._present(m.expr), "exists", n.expr, n.keys)
                for m in out
            ):
                continue
            there = self._present(n.expr)
            out = [m for m in out if not paths.holds(there, "exists", m.expr, m.keys)]
            out.append(n)
        return tuple(n.expr for n in out)

    def _keys(self, e: PathExpr) -> Keys:
        """The keys ``e`` names, each with its index."""
        return tuple(
            (k, i)
            for i in self.indexes
            for k in map(i.key, i.params)
            if k in e.param_names
        )

    def _present(self, e: PathExpr) -> Fact:
        return Fact(_plain(e), "exists", "given", self._keys(e))

    @property
    def assumptions(self) -> frozenset[str]:
        out = set(ASSUMPTIONS)
        if self.options.builtin_values:
            out.add("builtin values")
        if self.options.open_parents:
            out.add("open parents")
        if self.distinct:
            out.add("distinct keys")
        out |= {f"{i.name} is not empty" for i in self.indexes if i.nonempty}
        out |= {f"{e.pattern} exists at the start" for e in self.start}
        return frozenset(out)

    def given(self, *exprs: PathExpr) -> Summary:
        """This block, started where ``exprs`` exist: for every key, where one
        names a key as `Index.key` does. A path some key does not render exists
        nowhere, so of a run with such a key nothing is then promised. The
        outermost block's alone: a part of another block is told what exists by
        what runs before it."""
        known = tuple(map(self._present, exprs))
        start = Summary((), (), known, options=self.options)
        out = seq({"": start, " ": self}, _label=False)
        return replace(out, start=(*self.start, *exprs))

    def bind(self, mapping: Mapping[str, Any] | None = None, /, **kw: Any) -> Summary:
        """The summary of the block with some parameters substituted, without
        analysing it again: a relation proved on every binding holds on those
        the substitution reaches (Lemma 1), so every proof is kept, and only
        the clashes are asked again. Raises `WideningError` for a value that
        may be what the parameter's declaration does not allow."""
        values = {**(mapping or {}), **kw}

        def expr(e: PathExpr) -> PathExpr:
            for n in e.param_names & values.keys():
                _narrows(e.params[n], values[n])
            return e.bind(values)

        def fact(f: Fact) -> Fact:
            return replace(f, expr=expr(f.expr))

        def use(u: Use) -> Use:
            return replace(u, expr=expr(u.expr), present=tuple(map(expr, u.present)))

        def need(n: Need) -> Need:
            return replace(n, expr=expr(n.expr), rely=tuple(map(fact, n.rely)))

        out = _map(self, use, need, fact)
        paths = _Paths(self.options)
        clashes = []
        for c in out.all_clashes:
            again = paths.clash(c.x, c.y, c.distinct)
            if again is None:
                continue
            # A condition that would remove it was proved, so it is kept. One
            # found only now is not: what the block does to that directory was
            # never asked.
            if c.needs is None and c.via == again.via:
                c = replace(c, certainty=again.certainty)
            clashes.append(c)
        start = tuple(map(expr, self.start))
        return replace(out, all_clashes=tuple(clashes), start=start)

    def with_status(self, *statuses: Status) -> tuple[Need, ...]:
        return tuple(n for n in self.needs if n.status in statuses)

    def report(self) -> str:
        """The summary in sentences."""
        lines = []
        for title, items in (
            ("needs when it starts", self.with_status("entry")),
            ("at risk", self.with_status("at risk")),
            ("refuted", self.with_status("refuted")),
            ("discharged inside", self.with_status("discharged")),
            ("clashes", self.clashes),
            ("clashes removed", [c for c in self.all_clashes if c.cleared]),
        ):
            if items:
                lines += [f"{title}:", *(f"  - {i}" for i in items)]
        lines.append("assuming: " + ", ".join(sorted(self.assumptions)))
        return "\n".join(lines)


# -- relations -------------------------------------------------------------------


def _plain(e: PathExpr) -> PathExpr:
    return PathExpr(e.head, e.parts)


def _rename(e: PathExpr, names: Mapping[str, str]) -> PathExpr:
    """``e`` with parameters renamed, each keeping its declaration. A key is
    always bound, so its default goes."""
    env = {
        n: replace(e.params[n], name=names[n], default=NO_DEFAULT)
        for n in e.param_names & names.keys()
    }
    return e.bind(env) if env else e


class _Paths:
    """The relations one composition asks, each once."""

    def __init__(self, options: Options) -> None:
        self.options = options
        self._analyses: dict[tuple[int, int], tuple[Any, Any, Analysis]] = {}
        self._primes: dict[int, tuple[Use, Use]] = {}
        self._apart: dict[tuple[int, int, frozenset[str]], Any] = {}

    def rel(self, a: PathExpr, b: PathExpr, how: How) -> Certainty:
        hit = self._analyses.get((id(a), id(b)))
        if hit is None:
            o = self.options
            analysis = Analysis(
                a, b, builtin_values=o.builtin_values, thorough=o.thorough
            )
            hit = self._analyses[(id(a), id(b))] = (a, b, analysis)
        return hit[2](how)

    def prime(self, u: Use) -> Use:
        """``u`` for other keys: those it ranges over, renamed apart."""
        if not u.keys:
            return u
        hit = self._primes.get(id(u))
        if hit is None:
            names = {k: k + _PRIME for k, _ in u.keys}
            v = replace(
                u,
                expr=_rename(u.expr, names),
                present=tuple(_rename(e, names) for e in u.present),
            )
            hit = self._primes[id(u)] = (u, v)
        return hit[1]

    def apart_by_keys(
        self, a: PathExpr, b: PathExpr, distinct: frozenset[str]
    ) -> PathExpr | None:
        """`_separated`, where values are of builtin types."""
        if not distinct or not self.options.builtin_values:
            return None
        key = (id(a), id(b), distinct)
        if key not in self._apart:
            # Either side may be the primed one.
            parent = _separated(a, b, distinct) or _separated(b, a, distinct)
            self._apart[key] = (a, b, parent)
        return self._apart[key][2]

    def touches(
        self, a: PathExpr, b: PathExpr, distinct: frozenset[str] = frozenset()
    ) -> bool:
        """Whether the paths may be one, or one inside the other."""
        if self.apart_by_keys(a, b, distinct) is not None:
            return False
        return any(self.rel(a, b, how) != "never" for how in _HOWS)

    def strictly_inside(self, a: PathExpr, b: PathExpr) -> bool:
        """Whether, wherever they touch, ``a`` is strictly inside ``b``."""
        return self.rel(a, b, "same") == "never" == self.rel(a, b, "contains")

    def preserves(
        self, m: Use, atom: str, e: PathExpr, distinct: frozenset[str] = frozenset()
    ) -> bool:
        """Whether ``atom``, true of ``e``'s path, stays so through ``m``
        (Lemma 3)."""
        if not self.touches(m.expr, e, distinct):
            return True
        if atom in ("exists", "dir", "read", "list"):
            # What is made, written or deleted below a directory leaves it there.
            if self.strictly_inside(m.expr, e):
                return True
        # Deleting makes nothing, and File and Dir hold of a missing path (§10).
        return m.deletes and not m.supplies and atom in ("absent", "file", "dir")

    def holds(self, f: Fact, atom: str, e: PathExpr, keys: Keys) -> bool:
        """Whether ``f`` makes ``atom`` true of ``e``'s path, for every key it
        ranges over."""
        within = {k for k, _ in keys}
        if not all(k in within or index.nonempty for k, index in f.keys):
            return False  # a fact of every key of an empty index says nothing
        if atom in (f.atom, *_IMPLIES.get(f.atom, ())):
            if self.rel(e, f.expr, "same") == "always":
                return True
        if atom in ("exists", "dir") and f.atom in _PRESENT:
            if self.rel(e, f.expr, "contains") == "always":
                return True
        if atom == "absent" == f.atom:
            return self.rel(e, f.expr, "inside") == "always"
        return False

    def clash(
        self, x: Use, y: Use, distinct: frozenset[str] = frozenset()
    ) -> Clash | None:
        """Whether two ports that may run at once interfere (Lemma 4). ``y`` is
        renamed apart already."""
        if not (x.changes or y.changes):
            return None
        if self.touches(x.expr, y.expr, distinct):
            for w, m in ((x, y), (y, x)):
                if (
                    w.watches
                    and m.supplies
                    and not m.deletes
                    and self.strictly_inside(m.expr, w.expr)
                ):
                    if _anchor(w.expr):
                        return None  # an anchor exists, whatever is made there
                    return self._unless(w.expr, x, y, "watch", distinct)
            found = [self.rel(x.expr, y.expr, how) for how in _HOWS]
            certainty = either(*found)
            if certainty == "sometimes" and distinct:
                certainty = "unknown"  # shown, perhaps, by equal keys alone
            return Clash(x, y, "path", certainty, None, distinct)
        if not (x.makes and y.makes):
            return None
        if self.options.open_parents and x.supplies and y.supplies:
            return None  # each makes what it misses, and leaves it open
        parent = self._shared_parent(x.expr, y.expr, distinct)
        if parent is None:
            return Clash(x, y, "parent", "unknown", None, distinct)
        if _anchor(parent):
            return None
        # A step that requires something inside the directory makes nothing
        # there: without the directory its check fails (SEMANTICS §15.4).
        if any(
            self.rel(parent, e, "contains") == "always"
            for e in (*x.present, *y.present)
        ):
            return None
        return self._unless(parent, x, y, "parent", distinct)

    def _unless(
        self,
        d: PathExpr,
        x: Use,
        y: Use,
        via: Literal["parent", "watch"],
        distinct: frozenset[str],
    ) -> Clash:
        # The directory is either side's, for every key.
        keys = dict((*x.keys, *y.keys))
        d = _rename(d, {k + _PRIME: k for k in keys})
        need = Need(d, "exists", "", via, keys=tuple(keys.items()))
        return Clash(x, y, via, "unknown", need, distinct)

    def _shared_parent(
        self, a: PathExpr, b: PathExpr, distinct: frozenset[str]
    ) -> PathExpr | None:
        """A directory whose existence means neither path's creation makes a
        directory above the other: one at or below every directory they
        share, wherever they do not touch."""
        parent = self.apart_by_keys(a, b, distinct)
        if parent is not None:
            return parent
        memo = Memo(self.options.builtin_values)
        memo.reserve(a.param_names | b.param_names)
        va, vb = _view(a, memo), _view(b, memo)
        k = _common(va, vb, True, memo)
        if k is not None:
            ra, rb = va.parts[k:], vb.parts[k:]
            bad = _conflicting_defaults(va, vb)
            if (
                ra
                and rb
                and isinstance(ra[0], Seg)
                and isinstance(rb[0], Seg)
                and _apart_segments(ra[0], rb[0], True, bad, memo)
            ):
                return PathExpr(va.head, va.parts[:k])
        # Where ``a``'s own parent exists, making ``a`` makes no directory, and
        # every directory above both is there.
        for v in (va, vb):
            if v.parts and isinstance(v.parts[-1], Seg):
                return PathExpr(v.head, v.parts[:-1])
        return None


def _anchor(e: PathExpr) -> bool:
    return not e.parts and isinstance(e.head, (Root, _Rel))


# -- two instances whose keys differ (Lemma 2) --------------------------------------

_DECIMAL = re.compile(r"(0\d+)?d")
_PADDED = re.compile(r"\d*d")


def _source(f: Any) -> str | None:
    return (
        f.source.name if isinstance(f, Field) and isinstance(f.source, Param) else None
    )


def _integer(f: Field) -> bool:
    """Whether ``f`` renders ``-?[0-9]+`` alone, for builtin values."""
    spec = f.static_spec
    if f.conversion is not None or spec is None:
        return False
    if _DECIMAL.fullmatch(spec):
        return True
    typed = isinstance(f.source, Param) and f.source.type is int
    return typed and re.fullmatch(r"0\d+", spec) is not None


def _injective(f: Field) -> bool:
    """Whether two values of builtin types that differ by ``!=`` and by
    ``str`` render differently, wherever both render."""
    if _plain_field(f) or _integer(f):
        return True
    spec = f.static_spec
    return f.conversion is None and spec is not None and bool(_PADDED.fullmatch(spec))


def _bounds(f: Field, literal: str, leading: bool) -> bool:
    """Whether some character of ``literal`` shows where ``f``'s text stops,
    reading towards the literal from the text's far end: one the text cannot
    hold or, when the text leads and is an integer, one it can only start
    with (its sign)."""
    if _integer(f):
        held = set("0123456789" if leading else "-0123456789")
        return any(c not in held for c in literal)
    choices = f.source.choices if isinstance(f.source, Param) else None
    if not _plain_field(f) or not choices or not all(type(c) is str for c in choices):
        return False
    held = set("".join(choices))
    return any(c not in held for c in literal)


def _told_apart(a: Seg, b: Seg, distinct: frozenset[str], memo: Memo) -> set[str]:
    """The keys whose difference makes two aligned segments differ. ``b`` is
    built as ``a`` is, with some fields' parameters primed: these vary from one
    instance to the other, and all else renders alike. Read from the left, each
    varying field's text must end where a character it cannot hold does, or be
    the last."""
    if len(a.pieces) != len(b.pieces):
        return set()
    varying: list[int] = []
    for i, (p, q) in enumerate(zip(a.pieces, b.pieces, strict=True)):
        n = _source(p)
        if n is not None and _source(q) == n + _PRIME:
            same = (
                p.conversion == q.conversion
                and p.role == q.role
                and p.static_spec is not None
                and p.static_spec == q.static_spec
            )
            if not same:
                return set()
            varying.append(i)
        elif isinstance(p, str) or isinstance(q, str):
            if p != q:
                return set()
        elif not _alike(p, q, frozenset(), memo):
            return set()

    def read(at: int, step: int) -> bool:
        """Whether the varying field ``at`` stops before the next one."""
        i, j = sorted((varying[at], varying[at + step]))
        between = [p for p in a.pieces[i + 1 : j] if isinstance(p, str)]
        f, g = a.pieces[varying[at]], b.pieces[varying[at]]
        return any(
            _bounds(f, s, step == 1) and _bounds(g, s, step == 1) for s in between
        )

    # Equal segments have equal texts in every field read off from the left,
    # in every one read off from the right, and in one left between them.
    n = len(varying)
    left = next((k for k in range(n - 1) if not read(k, 1)), max(n - 1, 0))
    right = next((k for k in range(n - 1) if not read(n - 1 - k, -1)), max(n - 1, 0))
    known = varying if left + right >= n - 1 else varying[:left] + varying[n - right :]
    return {
        _source(a.pieces[i])
        for i in known
        if _injective(a.pieces[i]) and _injective(b.pieces[i])
    } & distinct


def _separated(a: PathExpr, b: PathExpr, distinct: frozenset[str]) -> PathExpr | None:
    """Lemma 2. ``a`` for one key and ``b`` for another: if every component of
    the key is told apart by some segment, at a position both paths have, the
    paths are never one nor nested. Returns the deepest directory they may
    share, or None where that is not shown."""
    if _conflicting_defaults(a, b):
        return None
    memo = Memo(True)
    if not _alike(a.head, b.head, frozenset(), memo):
        return None
    told: set[str] = set()
    for i, (p, q) in enumerate(zip(a.parts, b.parts, strict=False)):
        if isinstance(p, Seg) and isinstance(q, Seg):
            told |= _told_apart(p, q, distinct, memo)
            if told >= distinct:
                return PathExpr(a.head, a.parts[:i])
        elif not (isinstance(p, Splice) and _alike(p, q, frozenset(), memo)):
            return None  # what follows is not aligned
    return None


# -- composition ---------------------------------------------------------------------


def _leaf(step: Step, where: str, env: Mapping[str, Any], options: Options) -> Summary:
    exprs = {port: _substitute(_plain(e), env) for port, e in step.paths.items()}
    declared = {port: e.declares for port, e in step.paths.items()}
    present = tuple(e for p, e in exprs.items() if declared[p].requires & _PRESENT)
    uses = tuple(
        Use(where, p, e, declared[p].verbs, d.requires, d.ensures, present)
        for p, e in exprs.items()
        for d in (declared[p],)
    )
    needs = tuple(
        Need(u.expr, a, where, u.port, "entry" if a in _KEPT else "local")
        for u in uses
        for a in sorted(u.requires)
    )
    paths = _Paths(options)
    before = [Fact(u.expr, a, str(u)) for u in uses for a in sorted(u.requires & _KEPT)]
    kept = [
        f
        for f in before
        if all(paths.preserves(m, f.atom, f.expr) for m in uses if m.changes)
    ]
    after = [Fact(u.expr, a, str(u)) for u in uses for a in sorted(u.ensures & _KEPT)]
    return Summary(uses, needs, tuple(kept + after), options=options)


def _under(s: Summary, name: str) -> Summary:
    """``s`` as the part ``name`` of a block."""

    def label(w: str) -> str:
        return f"{name}/{w}" if w else name

    def by(b: str | None) -> str | None:
        return b if b is None or b == "given" else _relabel(b)

    def _relabel(b: str) -> str:
        return f"{name}{b}" if b.startswith(".") else f"{name}/{b}"

    def use(u: Use) -> Use:
        return replace(u, where=label(u.where))

    def fact(f: Fact) -> Fact:
        return replace(f, by=by(f.by))

    def need(n: Need) -> Need:
        rely = tuple(map(fact, n.rely))
        return replace(n, where=label(n.where), by=by(n.by), rely=rely)

    return _map(s, use, need, fact)


def _map(
    s: Summary,
    use: Callable[[Use], Use],
    need: Callable[[Need], Need],
    fact: Callable[[Fact], Fact],
) -> Summary:
    """``s`` with every use, need and fact in it replaced."""
    return replace(
        s,
        uses=tuple(map(use, s.uses)),
        needs=tuple(map(need, s.needs)),
        facts=tuple(map(fact, s.facts)),
        ended=tuple((fact(f), tuple(map(use, since))) for f, since in s.ended),
        all_clashes=tuple(
            replace(c, x=use(c.x), y=use(c.y), needs=c.needs and need(c.needs))
            for c in s.all_clashes
        ),
    )


def _after(paths: _Paths, n: Need, left: Summary, changes: list[Use]) -> Need:
    """``n``, of a block that now runs after ``left``."""
    if n.status in ("discharged", "refuted", "local"):
        return n
    ended = [(f, list(map(paths.prime, since))) for f, since in left.ended]

    def known(atom: str) -> tuple[Fact, ...] | None:
        """What makes ``atom`` true of the path when the step starts: a fact
        from before, after which nothing may end it."""
        if atom not in n.lasting:
            return None
        for f in left.facts:
            if paths.holds(f, atom, n.expr, n.keys):
                return f, Fact(n.expr, atom, f.by, n.keys)
        for f, since in ended:
            if paths.holds(f, atom, n.expr, n.keys) and all(
                paths.preserves(m, atom, n.expr) for m in since
            ):
                return f, Fact(n.expr, atom, f.by, n.keys)
        return None

    if (fs := known(n.atom)) is not None:
        return replace(n, status="discharged", by=fs[0].by, rely=fs)
    for a, b in _EXCLUSIVE:
        if n.atom in (a, b) and (fs := known(b if n.atom == a else a)) is not None:
            return replace(n, status="refuted", by=fs[0].by, rely=fs)
    if n.atom in ("file", "dir"):
        # Both hold of a missing path, so the other refutes one that exists.
        there, other = known("exists"), known("dir" if n.atom == "file" else "file")
        if there is not None and other is not None:
            return replace(n, status="refuted", by=other[0].by, rely=there + other)
    return _disturbed(paths, n, changes, frozenset())


def _disturbed(
    paths: _Paths, n: Need, changes: list[Use], distinct: frozenset[str]
) -> Need:
    """``n``, where ``changes`` may happen before its step."""
    for m in changes:
        kept = {a for a in n.lasting if paths.preserves(m, a, n.expr, distinct)}
        if n.status == "entry" and n.atom not in kept:
            n = replace(n, status="at risk", by=str(m))
        n = replace(n, lasting=frozenset(kept))
    return n


def _beside(
    paths: _Paths, n: Need, changes: list[Use], distinct: frozenset[str]
) -> Need:
    """``n``, where ``changes`` may happen at any time while its block runs: an
    answer stands only if they end nothing it rests on."""
    if n.status in ("discharged", "refuted"):
        for m in changes:
            if not all(paths.preserves(m, f.atom, f.expr, distinct) for f in n.rely):
                return replace(
                    n, status="at risk", by=str(m), rely=(), lasting=frozenset()
                )
        return n
    return n if n.status == "local" else _disturbed(paths, n, changes, distinct)


def _merge(parts: Mapping[str, Summary], label: bool) -> list[Summary]:
    out = [_under(s, name) if label else s for name, s in parts.items()]
    if any(s.start for s in out):
        raise ValueError("what exists at the start is given to the outermost block")
    if len({s.options for s in out}) > 1:
        raise ValueError("summaries made under different options do not compose")
    known: dict[str, Index] = {}
    for s in out:
        for i in s.indexes:
            if known.setdefault(i.name, i) != i:
                raise ValueError(f"two indexes are named {i.name!r}")
    return out


def _join(parts: list[Summary], **new: Any) -> Summary:
    return Summary(
        tuple(u for s in parts for u in s.uses),
        options=parts[0].options if parts else Options(),
        indexes=tuple(dict.fromkeys(i for s in parts for i in s.indexes)),
        distinct=any(s.distinct for s in parts),
        **new,
    )


def _changes(paths: _Paths, s: Summary) -> list[Use]:
    return [paths.prime(u) for u in s.uses if u.changes]


def seq(parts: Mapping[str, Summary], *, _label: bool = True) -> Summary:
    """The summary of a `Seq` of blocks, from theirs."""
    summaries = _merge(parts, _label)
    if not summaries:
        return Summary((), (), ())
    done = summaries[0]
    for right in summaries[1:]:
        paths = _Paths(done.options)
        before, later = _changes(paths, done), _changes(paths, right)

        def moved(n: Need, left: Summary = done) -> Need:
            return _after(paths, n, left, before)  # noqa: B023 (used in this turn)

        changed = tuple(u for u in right.uses if u.changes)
        kept, ended = [], []
        for f in done.facts:
            if all(paths.preserves(m, f.atom, f.expr) for m in later):
                kept.append(f)
            else:
                ended.append((f, changed))
        done = _join(
            [done, right],
            needs=done.needs + tuple(map(moved, right.needs)),
            facts=(*kept, *right.facts),
            ended=(
                *((f, since + changed) for f, since in done.ended),
                *ended,
                *right.ended,
            ),
            all_clashes=done.all_clashes
            + tuple(
                replace(c, needs=moved(c.needs)) if c.needs is not None else c
                for c in right.all_clashes
            ),
        )
    return done


def _concurrently(
    paths: _Paths, s: Summary, others: tuple[Use, ...], distinct: frozenset[str]
) -> Summary:
    """``s``, run beside ``others``."""
    changes = [paths.prime(u) for u in others if u.changes]

    def moved(n: Need) -> Need:
        return _beside(paths, n, changes, distinct)

    def lasts(f: Fact) -> bool:
        return all(paths.preserves(m, f.atom, f.expr, distinct) for m in changes)

    return replace(
        s,
        needs=tuple(map(moved, s.needs)),
        facts=tuple(filter(lasts, s.facts)),
        # What keeps a fact keeps all it implies (Lemma 3), so no change of
        # ``others`` need be remembered with it.
        ended=tuple((f, since) for f, since in s.ended if lasts(f)),
        all_clashes=tuple(
            replace(c, needs=moved(c.needs)) if c.needs is not None else c
            for c in s.all_clashes
        ),
    )


def par(parts: Mapping[str, Summary]) -> Summary:
    """The summary of a `Par` of blocks, from theirs."""
    summaries = _merge(parts, True)
    if not summaries:
        return Summary((), (), ())
    paths = _Paths(summaries[0].options)
    beside = [
        _concurrently(
            paths,
            s,
            tuple(u for o in summaries if o is not s for u in o.uses),
            frozenset(),
        )
        for s in summaries
    ]
    clashes = [
        c
        for i, s in enumerate(summaries)
        for t in summaries[i + 1 :]
        for x in s.uses
        for y in t.uses
        if (c := paths.clash(x, paths.prime(y))) is not None
    ]
    return _join(
        beside,
        needs=tuple(n for s in beside for n in s.needs),
        facts=tuple(f for s in beside for f in s.facts),
        ended=tuple(e for s in beside for e in s.ended),
        all_clashes=tuple(c for s in beside for c in s.all_clashes) + tuple(clashes),
    )


def each(index: Index, body: Summary) -> Summary:
    """The summary of an `Each` over ``index``, from its body's, whose keys are
    named as `Index.key` names them."""
    if any(i.name == index.name for i in body.indexes):
        raise ValueError(f"an Each over {index.name!r} inside another over it")
    added: Keys = tuple((index.key(p), index) for p in index.params)

    def close(x: Any) -> Any:
        return replace(x, keys=x.keys + added)

    closed = _map(body, close, close, close)
    paths = _Paths(body.options)
    out = _concurrently(paths, closed, closed.uses, index.keys)
    clashes = [
        c
        for i, x in enumerate(closed.uses)
        for y in closed.uses[i:]
        if (c := paths.clash(x, paths.prime(y), index.keys)) is not None
    ]
    return replace(
        out,
        all_clashes=out.all_clashes + tuple(clashes),
        indexes=(*body.indexes, index),
        distinct=True,
    )


# -- substitution (Lemma 1) ----------------------------------------------------------


@dataclass(frozen=True)
class _KeyOf:
    """What a key is replaced with: its name in a summary, whatever its
    declaration."""

    name: str


def _value(v: Any, env: Mapping[str, Any]) -> Any:
    """A substituted value, itself read under ``env``."""
    if isinstance(v, Param):
        w = env.get(v.name, v)
        if isinstance(w, _KeyOf):
            return replace(v, name=w.name, default=NO_DEFAULT)
        return w
    if isinstance(v, Template):
        from .._expr import T

        return _value(T(v), env)
    if isinstance(v, PathExpr):
        return _substitute(v, env)
    if isinstance(v, Text):
        params = {p.name: p for p in v._params()}
        return v.bind(_given(params, env))
    return v


def _given(params: Mapping[str, Param], env: Mapping[str, Any]) -> dict[str, Any]:
    out = {}
    for n in params.keys() & env.keys():
        v = env[n]
        if isinstance(v, _KeyOf):
            v = replace(params[n], name=v.name, default=NO_DEFAULT)
        out[n] = v
    return out


def _substitute(e: PathExpr, env: Mapping[str, Any]) -> PathExpr:
    for n in e.param_names:
        if _OF in n or n.endswith(_PRIME):
            raise ValueError(f"{n!r} is kept for an index's keys")
    env_ = _given(e.params, env)
    return e.bind(env_) if env_ else e


def _narrows(p: Param, v: Any) -> None:
    """Raise `WideningError` unless every value ``v`` stands for is one ``p``
    allows. A concrete value is checked by `bind` itself; a symbolic one is
    not: a new name brings its own declaration."""

    def refuse(why: str) -> WideningError:
        return WideningError(f"{p.name!r} bound to {v!r}: {why}")

    if isinstance(v, Param):
        if p.kind not in (Kind.AUTO, Kind.PATH) and v.kind is not p.kind:
            raise refuse(f"its kind is not {p.kind}")
        if p.type is not None and v.type is not p.type:
            raise refuse("its type is not declared the same")
        if p.choices is not None and (v.choices is None or not v.choices <= p.choices):
            raise refuse("its choices are not among the old ones")
        return
    if not isinstance(v, (PathExpr, Text, Template)):
        return
    if p.choices is not None:
        raise refuse("it need not be one of the choices")
    if p.type not in (None, str):
        raise refuse(f"it is text, not {p.type!r}")
    if isinstance(v, Template):
        from .._expr import T

        v = T(v)
    if isinstance(v, PathExpr):
        if p.kind is Kind.ABSOLUTE and v.is_absolute() is not True:
            raise refuse("it need not be absolute")
        if p.kind is Kind.SUBPATH and (
            not isinstance(v.head, _Rel)
            or any(isinstance(s, Seg) and s.literal == ".." for s in v.parts)
        ):
            raise refuse("it may climb with '..'")


# -- the summary of a term -------------------------------------------------------------


def summarise(
    block: Any,
    *,
    given: Iterable[PathExpr] = (),
    builtin_values: bool = True,
    thorough: bool = False,
    open_parents: bool = False,
) -> Summary:
    """The `Summary` of a block, from its parts'.

    ``given`` names directories that exist when it starts. ``builtin_values``
    assumes bound values are of builtin types, without which no two keys are
    ever known to render apart. ``open_parents`` assumes a directory any step
    makes is one every step may create in, which removes every ``"parent"``
    clash. ``thorough`` is `wend.relate`'s."""
    options = Options(builtin_values, thorough, open_parents)
    out = _summary(block, {}, options)
    given = tuple(given)
    return out.given(*given) if given else out


def _summary(block: Any, env: Mapping[str, Any], options: Options) -> Summary:
    if isinstance(block, Step):
        return _leaf(block, "", env, options)
    if isinstance(block, Bound):
        new = {n: _value(v, env) for n, v in block.values.items()}
        return _summary(block.block, {**env, **new}, options)
    if isinstance(block, Each):
        keys = {p: _KeyOf(block.index.key(p)) for p in block.index.params}
        body = _summary(block.body, {**env, **keys}, options)
        return each(block.index, body)
    if isinstance(block, (Seq, Par)):
        parts = {n: _summary(b, env, options) for n, b in block.parts.items()}
        return replace(
            seq(parts) if isinstance(block, Seq) else par(parts), options=options
        )
    raise TypeError(f"not a block: {block!r}")


# -- reorderings -----------------------------------------------------------------------


def _between(
    a: Summary, b: Summary, given: tuple[PathExpr, ...], distinct: frozenset[str]
) -> list[Clash]:
    """What stops a block's events from passing another's, where ``given``
    exist throughout."""
    paths = _Paths(a.options)
    known = Summary((), (), tuple(Fact(_plain(e), "exists", "given") for e in given))
    out = []
    for x in a.uses:
        for y in b.uses:
            c = paths.clash(x, paths.prime(y), distinct)
            if c is not None and c.needs is not None:
                c = replace(c, needs=_after(paths, c.needs, known, []))
            if c is not None and not c.cleared:
                out.append(c)
    return out


def relax(
    block: Seq, *, given: Iterable[PathExpr] = (), **options: Any
) -> list[list[str]]:
    """The parts of a `Seq` in the fewest layers whose parts may run at once:
    each part follows those before it that it may interfere with (the Foata
    normal form of the sequence). Running the layers in order, each as a `Par`,
    completes on the same starts as the `Seq` and leaves the same tree. Where
    a part fails, what the others did may differ.

    ``given`` names directories that exist when it starts; one that a part may
    remove is not relied on."""
    parts = {n: summarise(b, **options) for n, b in block.parts.items()}
    paths = _Paths(next(iter(parts.values())).options) if parts else _Paths(Options())
    changes = [m for s in parts.values() for m in _changes(paths, s)]
    lasting = tuple(
        e
        for e in given
        if all(paths.preserves(m, "exists", _plain(e)) for m in changes)
    )
    layer: dict[str, int] = {}
    for n, s in parts.items():
        after = [layer[m] for m in layer if _between(parts[m], s, lasting, frozenset())]
        layer[n] = 1 + max(after, default=-1)
    out: list[list[str]] = [[] for _ in range(1 + max(layer.values(), default=-1))]
    for n, k in layer.items():
        out[k].append(n)
    return out


def fuse(
    first: Each, second: Each, *, given: Iterable[PathExpr] = (), **options: Any
) -> list[Clash]:
    """What stops ``Seq(first, second)`` from running as one ``Each`` of
    ``Seq(first.body, second.body)``, each key going on without waiting for
    the rest: the clashes between one key's ``second`` and another key's
    ``first``. With none, the two complete on the same starts, with the same
    final trees.

    ``given`` names directories that exist when they start. Nothing need be
    asked of what removes one: it clashes with whatever the other block makes
    inside."""
    if first.index != second.index:
        raise ValueError("two Eaches fuse only over one index")
    a, b = summarise(first, **options), summarise(second, **options)
    return _between(a, b, tuple(given), first.index.keys)

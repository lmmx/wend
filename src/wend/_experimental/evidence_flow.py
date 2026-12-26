"""Sound evidence entailment and assumption-scoped belief propagation.

This experimental module keeps two kinds of objects strictly apart:

1. **Historical evidence** (`wend.Checked`, `wend.Confirmed`): immutable
   records of what one check found of one rendered path on one filesystem at
   one moment. `entail_exists` and `entail_dir` weaken historical evidence
   within the *same* phase, moment, and filesystem with no mutation assumed.
2. **Assumption-scoped beliefs** (`Believed`): immutable values minted by an
   `EvidenceLedger` that carry exact provenance (`origin`), target expression
   and concrete path, `epoch`, `fs`, `platform`, physical `Under` bases, and
   the explicit `assumptions` under which the belief holds until invalidated.

A `Believed` value is never a `Checked`, never a `Confirmed`, and never a path.
Its validity is queried against the `EvidenceLedger` that minted it, and once
invalidated by a mutation it never becomes valid again even if a later step
recreates the same path.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Literal, cast
from weakref import WeakKeyDictionary

from .._expr import PathExpr, _elsewhere
from .._kinds import Checked, Confirmed
from .._relate import relate
from ..conditions import Step


type PlatformModel = Literal["posix_cs", "posix_ci", "windows", "fsspec"]

PLATFORMS: frozenset[str] = frozenset({"posix_cs", "posix_ci", "windows", "fsspec"})
CASE_INSENSITIVE_PLATFORMS: frozenset[str] = frozenset({"posix_ci", "windows"})
SYMLINK_CAPABLE_PLATFORMS: frozenset[str] = frozenset(
    {"posix_cs", "posix_ci", "windows"}
)

ASSUMPTION_CLOSED_WORLD = "closed world"
ASSUMPTION_DECLARED_EFFECTS = "declared effects"
ASSUMPTION_LEXICAL_IDENTITY = "lexical identity"
ASSUMPTION_CASE_SENSITIVE = "case_sensitive"
ASSUMPTION_CASE_INSENSITIVE = "case_insensitive_folding"
ASSUMPTION_NO_SYMLINK_REDIRECTION = "no_symlink_redirection"

MUTATING_VERBS: frozenset[str] = frozenset({"write", "create", "delete"})
EXISTENCE_IMPLYING_ATOMS: frozenset[str] = frozenset({"exists", "read", "list"})
NON_EPOCH_TRANSPORTABLE_ATOMS: frozenset[str] = frozenset({"create", "write"})

_DRIVE_RE = re.compile(r"^([A-Za-z]:)(/|$)")
_UNSET: Any = object()

__all__ = [
    "ASSUMPTION_CASE_INSENSITIVE",
    "ASSUMPTION_CASE_SENSITIVE",
    "ASSUMPTION_CLOSED_WORLD",
    "ASSUMPTION_DECLARED_EFFECTS",
    "ASSUMPTION_LEXICAL_IDENTITY",
    "ASSUMPTION_NO_SYMLINK_REDIRECTION",
    "Believed",
    "EvidenceLedger",
    "PlatformModel",
    "StepEvidence",
    "affected",
    "canonical_path",
    "entail_dir",
    "entail_exists",
    "may_redirect",
    "strictly_below",
]


# ---------------------------------------------------------------------------
# Filesystem identity & platform-aware path relations
# ---------------------------------------------------------------------------


def _validate_platform(platform: str) -> PlatformModel:
    if platform not in PLATFORMS:
        raise ValueError(
            f"Unknown platform model {platform!r}; expected one of {sorted(PLATFORMS)}"
        )
    return cast("PlatformModel", platform)


def _same_fs(fs1: Any, fs2: Any) -> bool:
    """True only when both name the local disk (`None`) or the exact same fs object."""
    if fs1 is None and fs2 is None:
        return True
    if fs1 is None or fs2 is None:
        return False
    return fs1 is fs2


def _split_anchor_and_parts(
    path: str | Path, platform: PlatformModel
) -> tuple[str, tuple[str, ...]]:
    """Split a path into `(anchor, parts)` under `platform`.

    Normalizes redundant separators and `.` segments, normalizes `\\` to `/`
    and lowercases drive letters on `"windows"`, and case-folds segments on
    `"posix_ci"` and `"windows"`. Preserves `..` segments explicitly so lexical
    checks never silently collapse symlink-sensitive parent traversal.
    """
    _validate_platform(platform)
    raw = str(path)
    if platform == "windows":
        raw = raw.replace("\\", "/")

    anchor = ""
    rest = raw
    if platform == "windows":
        m = _DRIVE_RE.match(raw)
        if m:
            drive = m.group(1).casefold()
            if m.group(2) == "/":
                anchor = drive + "/"
                rest = raw[3:]
            else:
                anchor = drive
                rest = raw[2:]
        elif raw.startswith("//") and not raw.startswith("///"):
            anchor = "//"
            rest = raw[2:]
        elif raw.startswith("/"):
            anchor = "/"
            rest = raw[1:]
    else:
        if raw.startswith("//") and not raw.startswith("///"):
            anchor = "//"
            rest = raw[2:]
        elif raw.startswith("/"):
            anchor = "/"
            rest = raw[1:]

    parts: list[str] = []
    fold = platform in CASE_INSENSITIVE_PLATFORMS
    for seg in rest.split("/"):
        if not seg or seg == ".":
            continue
        parts.append(seg.casefold() if fold else seg)
    return anchor, tuple(parts)


def canonical_path(path: str | Path, platform: PlatformModel = "posix_cs") -> str:
    """Canonical lexical spelling under `platform` (preserving `..` segments)."""
    anchor, parts = _split_anchor_and_parts(path, platform)
    if not parts:
        return anchor if anchor else "."
    if not anchor:
        return "/".join(parts)
    if anchor.endswith("/"):
        return anchor + "/".join(parts)
    return anchor + "/" + "/".join(parts)


def _has_dotdot(parts: tuple[str, ...]) -> bool:
    return ".." in parts


def _contained_parts(
    a_parts: tuple[str, ...], b_parts: tuple[str, ...]
) -> bool:
    """True when `a_parts` is equal to or strictly below `b_parts` with no `..`."""
    if len(a_parts) < len(b_parts):
        return False
    if a_parts[: len(b_parts)] != b_parts:
        return False
    return not _has_dotdot(a_parts[len(b_parts) :])


def _contained_path(
    child: str | Path,
    parent: str | Path,
    platform: PlatformModel = "posix_cs",
) -> bool:
    """True when `child` equals or lies below `parent` lexically with no `..`."""
    c_anchor, c_parts = _split_anchor_and_parts(child, platform)
    p_anchor, p_parts = _split_anchor_and_parts(parent, platform)
    if c_anchor != p_anchor or _has_dotdot(p_parts):
        return False
    return _contained_parts(c_parts, p_parts)


def strictly_below(
    child: str | Path,
    parent: str | Path,
    platform: PlatformModel = "posix_cs",
) -> bool:
    """True when `child` is strictly below `parent` lexically with no `..` traversal.

    Rejects paths containing `..` in `parent` or in `child` below `parent`,
    because `/a/b/../c` existing does not prove `/a/b` exists across symlinks
    or alternative spellings.
    """
    c_anchor, c_parts = _split_anchor_and_parts(child, platform)
    p_anchor, p_parts = _split_anchor_and_parts(parent, platform)
    if c_anchor != p_anchor:
        return False
    if _has_dotdot(p_parts):
        return False
    if len(c_parts) <= len(p_parts):
        return False
    if c_parts[: len(p_parts)] != p_parts:
        return False
    return not _has_dotdot(c_parts[len(p_parts) :])


def affected(
    mutated: str | Path,
    target: str | Path,
    platform: PlatformModel = "posix_cs",
) -> bool:
    """Conservative invalidation relation: can mutating `mutated` affect `target`?

    Returns True when `mutated` and `target` share an anchor and either:
    - either path contains `..` (conservative: `..` may alias across symlinks
      or cancel a differing segment), or
    - one is equal to, below, or above the other under `platform`.
    """
    m_anchor, m_parts = _split_anchor_and_parts(mutated, platform)
    t_anchor, t_parts = _split_anchor_and_parts(target, platform)
    if m_anchor != t_anchor:
        return False
    if _has_dotdot(m_parts) or _has_dotdot(t_parts):
        return True
    return _contained_parts(t_parts, m_parts) or _contained_parts(m_parts, t_parts)


def may_redirect(
    mutated: str | Path,
    base: str | Path,
    platform: PlatformModel = "posix_cs",
) -> bool:
    """True when mutating `mutated` could redirect `base` (e.g., via symlink swap).

    A mutation at `base` itself or any ancestor of `base` (or sharing an anchor
    with a `..` segment) can change what `realpath(base)` resolves to.
    """
    m_anchor, m_parts = _split_anchor_and_parts(mutated, platform)
    b_anchor, b_parts = _split_anchor_and_parts(base, platform)
    if m_anchor != b_anchor:
        return False
    if _has_dotdot(m_parts) or _has_dotdot(b_parts):
        return True
    return _contained_parts(b_parts, m_parts)


def _ancestors(
    path: str | Path, platform: PlatformModel
) -> list[str]:
    """Canonical strict ancestors of `path` from deepest to shallowest."""
    anchor, parts = _split_anchor_and_parts(path, platform)
    if _has_dotdot(parts):
        return []
    out: list[str] = []
    for n in range(len(parts) - 1, -1, -1):
        prefix = parts[:n]
        if not prefix:
            if anchor:
                out.append(anchor)
            elif parts:
                out.append(".")
        elif not anchor:
            out.append("/".join(prefix))
        elif anchor.endswith("/"):
            out.append(anchor + "/".join(prefix))
        else:
            out.append(anchor + "/" + "/".join(prefix))
    return out


def _base_assumptions(
    platform: PlatformModel,
    *,
    needs_no_symlink_redirection: bool = False,
    case_folded: bool = False,
) -> frozenset[str]:
    items = {
        ASSUMPTION_CLOSED_WORLD,
        ASSUMPTION_DECLARED_EFFECTS,
        ASSUMPTION_LEXICAL_IDENTITY,
    }
    if platform in CASE_INSENSITIVE_PLATFORMS:
        if case_folded:
            items.add(ASSUMPTION_CASE_INSENSITIVE)
    else:
        items.add(ASSUMPTION_CASE_SENSITIVE)
    if needs_no_symlink_redirection and platform in SYMLINK_CAPABLE_PLATFORMS:
        items.add(ASSUMPTION_NO_SYMLINK_REDIRECTION)
    return frozenset(items)


def _phases(e: PathExpr[Any, Any, Any]) -> tuple[frozenset[Any], frozenset[Any]]:
    """What `e` declares in each phase, matching `wend._experimental.steps`."""
    c = e.conditions
    if c is None:
        return frozenset(), frozenset()
    return frozenset(c.requires), frozenset(c.ensures)


def _render_target(
    target: Path | str | PathExpr[Any, Any, Any],
    env: Mapping[str, Any] | None,
) -> tuple[Path, PathExpr[Any, Any, Any] | None]:
    if isinstance(target, PathExpr):
        return Path(target.render(env or {})), target
    return Path(target), None


# ---------------------------------------------------------------------------
# Same-phase, same-moment, assumption-free historical evidence entailment
# ---------------------------------------------------------------------------


def entail_exists(ev: Checked[Any, Any] | Confirmed[Any, Any]) -> Any:
    """Weaken `read` evidence to `exists` evidence in the *same* phase.

    Preserves `path`, `epoch`, `bases`, and `fs`. Always drops `IsFile`
    (`Unspecified`). Never converts `Checked` to `Confirmed` or vice versa.
    Verifies `'read' in ev.atoms` at runtime so a forged/cast object cannot
    fabricate `'exists'`.
    """
    if not isinstance(ev, (Checked, Confirmed)):
        raise TypeError(
            f"entail_exists expects Checked or Confirmed evidence, not {type(ev).__name__}"
        )
    if "read" not in ev.atoms:
        raise ValueError(
            f"{ev!r} does not carry the 'read' atom; cannot entail 'exists'"
        )
    cls = Checked if isinstance(ev, Checked) else Confirmed
    return cls(ev.path, frozenset({"exists"}), epoch=ev.epoch, bases=ev.bases, fs=ev.fs)


def entail_dir(ev: Checked[Any, Any] | Confirmed[Any, Any]) -> Any:
    """Weaken `list` evidence to `exists` + `dir` evidence in the *same* phase.

    Preserves `path`, `epoch`, `bases`, and `fs`. Always drops `IsFile`
    (`Unspecified`). Never converts `Checked` to `Confirmed` or vice versa.
    Verifies `'list' in ev.atoms` at runtime so a forged/cast object cannot
    fabricate `'exists'` or `'dir'`.
    """
    if not isinstance(ev, (Checked, Confirmed)):
        raise TypeError(
            f"entail_dir expects Checked or Confirmed evidence, not {type(ev).__name__}"
        )
    if "list" not in ev.atoms:
        raise ValueError(
            f"{ev!r} does not carry the 'list' atom; cannot entail 'exists' and 'dir'"
        )
    cls = Checked if isinstance(ev, Checked) else Confirmed
    return cls(
        ev.path,
        frozenset({"exists", "dir"}),
        epoch=ev.epoch,
        bases=ev.bases,
        fs=ev.fs,
    )


# ---------------------------------------------------------------------------
# Assumption-scoped beliefs
# ---------------------------------------------------------------------------


class Believed:
    """An immutable belief scoped to an `EvidenceLedger`'s assumptions.

    Distinct from `Checked` and `Confirmed`: historical evidence records what a
    check found at one moment; `Believed` records a derived or retained claim
    that holds only while the ledger's explicit assumptions hold and no
    invalidating mutation has occurred.

    Constructed directly, it carries no authority in any ledger and its static
    type is `Believed[Never, Unspecified]`. It is not a path and exposes no
    path operations or `__fspath__`.
    """

    __slots__ = (
        "__weakref__",
        "_assumptions",
        "_atoms",
        "_bases",
        "_epoch",
        "_fs",
        "_origin",
        "_path",
        "_platform",
        "_rule",
        "_target",
    )

    def __init__(
        self,
        path: Path,
        atoms: frozenset[str] = frozenset(),
        *,
        origin: Checked[Any, Any] | Confirmed[Any, Any] | None = None,
        target: PathExpr[Any, Any, Any] | None = None,
        epoch: int | None = None,
        fs: Any = None,
        platform: PlatformModel = "posix_cs",
        bases: tuple[Path, ...] = (),
        assumptions: frozenset[str] = frozenset(),
        rule: str = "forged",
    ) -> None:
        _validate_platform(platform)
        object.__setattr__(self, "_path", Path(path))
        object.__setattr__(self, "_atoms", frozenset(atoms))
        object.__setattr__(self, "_origin", origin)
        object.__setattr__(self, "_target", target)
        object.__setattr__(self, "_epoch", epoch)
        object.__setattr__(self, "_fs", fs)
        object.__setattr__(self, "_platform", platform)
        object.__setattr__(self, "_bases", tuple(Path(b) for b in bases))
        object.__setattr__(self, "_assumptions", frozenset(assumptions))
        object.__setattr__(self, "_rule", rule)

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError(f"{type(self).__name__} cannot be altered")

    def __delattr__(self, name: str) -> None:
        raise AttributeError(f"{type(self).__name__} cannot be altered")

    @property
    def path(self) -> Path:
        return self._path

    @property
    def atoms(self) -> frozenset[str]:
        return self._atoms

    @property
    def origin(self) -> Checked[Any, Any] | Confirmed[Any, Any] | None:
        return self._origin

    @property
    def target(self) -> PathExpr[Any, Any, Any] | None:
        return self._target

    @property
    def epoch(self) -> int | None:
        return self._epoch

    @property
    def fs(self) -> Any:
        return self._fs

    @property
    def platform(self) -> PlatformModel:
        return self._platform

    @property
    def bases(self) -> tuple[Path, ...]:
        return self._bases

    @property
    def assumptions(self) -> frozenset[str]:
        return self._assumptions

    @property
    def rule(self) -> str:
        return self._rule

    def __repr__(self) -> str:
        on = "" if self._fs is None else f" on {self._fs!r}"
        return (
            f"Believed({str(self._path)!r}, {sorted(self._atoms)}, "
            f"platform={self._platform!r}, epoch={self._epoch!r}, "
            f"rule={self._rule!r}{on})"
        )


# ---------------------------------------------------------------------------
# Step evidence wrapper (strict phase separation)
# ---------------------------------------------------------------------------


class StepEvidence:
    """Entry and exit evidence/beliefs for one step run through `EvidenceLedger`."""

    __slots__ = (
        "believed",
        "checked",
        "confirmed",
        "confirmed_believed",
        "entry_epoch",
        "exit_epoch",
        "step",
    )

    def __init__(
        self,
        step: Step,
        entry_epoch: int,
        checked: dict[str, Checked[Any, Any]],
        believed: dict[str, Believed],
    ) -> None:
        self.step = step
        self.entry_epoch = entry_epoch
        self.exit_epoch: int | None = None
        self.checked = checked
        self.believed = believed
        self.confirmed: dict[str, Confirmed[Any, Any]] = {}
        self.confirmed_believed: dict[str, Believed] = {}

    def _port_name(self, port: PathExpr[Any, Any, Any]) -> str:
        for name, e in self.step.paths.items():
            if e == port and _phases(e) == _phases(port):
                return name
        raise KeyError(
            f"{port.pattern!r}, declaring what it does here, is not a port of"
            f" {self.step!r}"
        )

    def entry_checked(self, port: PathExpr[Any, Any, Any]) -> Checked[Any, Any]:
        return self.checked[self._port_name(port)]

    def exit_confirmed(self, port: PathExpr[Any, Any, Any]) -> Confirmed[Any, Any]:
        if self.exit_epoch is None:
            raise LookupError("step has not completed its exit confirmation")
        return self.confirmed[self._port_name(port)]


# ---------------------------------------------------------------------------
# EvidenceLedger
# ---------------------------------------------------------------------------


class EvidenceLedger:
    """Tracks assumption-scoped beliefs, provenance, epochs, and invalidation.

    Every belief minted by a ledger is scoped to one exact filesystem (`self.fs`)
    and one platform model (`self.platform`). Mutations strictly advance
    `self.epoch` and tombstone every affected belief permanently: later
    recreation of the same path never revives an earlier belief.
    """

    def __init__(
        self,
        *,
        fs: Any = None,
        platform: PlatformModel = "posix_cs",
    ) -> None:
        self.platform: PlatformModel = _validate_platform(platform)
        self.fs: Any = _elsewhere(fs)
        self.epoch: int = 0
        self._active: set[Believed] = set()
        self._invalidated: WeakKeyDictionary[Believed, str] = WeakKeyDictionary()
        self._mutations: list[tuple[int, str, frozenset[str]]] = []

    # -- lifecycle & queries ------------------------------------------------

    def advance_epoch(self) -> int:
        self.epoch += 1
        return self.epoch

    def is_valid(self, belief: Believed) -> bool:
        """True iff `belief` was minted by this ledger and never invalidated."""
        return belief in self._active

    def invalidation_reason(self, belief: Believed) -> str | None:
        """Human-readable invalidation reason, or None if currently valid."""
        if belief in self._active:
            return None
        reason = self._invalidated.get(belief)
        if reason is not None:
            return reason
        return "belief was not recorded by this ledger"

    def active_beliefs(self) -> tuple[Believed, ...]:
        """Snapshot of beliefs currently valid in this ledger."""
        return tuple(self._active)

    def _check_fs(self, fs: Any, what: str) -> None:
        if not _same_fs(fs, self.fs):
            raise ValueError(
                f"filesystem mismatch for {what}: ledger is bound to {self.fs!r}, "
                f"got {fs!r}"
            )

    def _check_not_stale(
        self,
        path: Path,
        epoch: int | None,
        bases: tuple[Path, ...],
    ) -> None:
        if epoch is None:
            return
        for m_epoch, m_path, _ in self._mutations:
            if m_epoch > epoch:
                if affected(m_path, path, self.platform):
                    raise ValueError(
                        f"stale evidence for {str(path)!r} from epoch {epoch}: "
                        f"invalidated by mutation of {m_path!r} at epoch {m_epoch}"
                    )
                for b in bases:
                    if may_redirect(m_path, b, self.platform):
                        raise ValueError(
                            f"stale evidence for {str(path)!r} from epoch {epoch}: "
                            f"base {str(b)!r} may have been redirected by mutation "
                            f"of {m_path!r} at epoch {m_epoch}"
                        )

    def _mint(
        self,
        *,
        path: Path,
        atoms: frozenset[str],
        origin: Checked[Any, Any] | Confirmed[Any, Any],
        target: PathExpr[Any, Any, Any] | None,
        epoch: int,
        bases: tuple[Path, ...],
        assumptions: frozenset[str],
        rule: str,
    ) -> Believed:
        b = Believed(
            path,
            atoms,
            origin=origin,
            target=target,
            epoch=epoch,
            fs=self.fs,
            platform=self.platform,
            bases=bases,
            assumptions=assumptions,
            rule=rule,
        )
        self._active.add(b)
        return b

    def _resolve_source(
        self, source: Believed | Checked[Any, Any] | Confirmed[Any, Any]
    ) -> Believed:
        if isinstance(source, Believed):
            self._check_fs(source.fs, repr(source))
            if source.platform != self.platform:
                raise ValueError(
                    f"platform mismatch: ledger uses {self.platform!r}, "
                    f"belief uses {source.platform!r}"
                )
            if not self.is_valid(source):
                raise ValueError(
                    f"belief is not valid in this ledger: "
                    f"{self.invalidation_reason(source)}"
                )
            return source
        if isinstance(source, (Checked, Confirmed)):
            return self.record(source)
        raise TypeError(
            f"Expected Believed, Checked, or Confirmed, not {type(source).__name__}"
        )

    def _knows_exists(self, canonical: str) -> bool:
        for b in self._active:
            if (b.atoms & EXISTENCE_IMPLYING_ATOMS) and canonical_path(
                b.path, self.platform
            ) == canonical:
                return True
        return False

    def _may_create_parents(self, mutated: str) -> list[str]:
        """Ancestors of `mutated` that creating it may create (below deepest known existing)."""
        out: list[str] = []
        for anc in _ancestors(mutated, self.platform):
            if self._knows_exists(anc):
                break
            out.append(anc)
        return out

    # -- recording historical evidence -------------------------------------

    def record(
        self,
        ev: Checked[Any, Any] | Confirmed[Any, Any],
        *,
        target: PathExpr[Any, Any, Any] | None = None,
        atoms: frozenset[str] | None = None,
    ) -> Believed:
        """Record historical `Checked` or `Confirmed` evidence as an assumption-scoped belief."""
        if not isinstance(ev, (Checked, Confirmed)):
            raise TypeError(
                f"record expects Checked or Confirmed evidence, not {type(ev).__name__}"
            )
        self._check_fs(ev.fs, repr(ev))
        self._check_not_stale(ev.path, ev.epoch, ev.bases)
        if atoms is None:
            selected = ev.atoms
        else:
            missing = atoms - ev.atoms
            if missing:
                raise ValueError(
                    f"cannot record atoms {sorted(missing)} not present in {ev!r}"
                )
            selected = frozenset(atoms)
        epoch = self.epoch if ev.epoch is None else ev.epoch
        assumptions = _base_assumptions(
            self.platform,
            needs_no_symlink_redirection=bool(ev.bases),
        )
        return self._mint(
            path=ev.path,
            atoms=selected,
            origin=ev,
            target=target,
            epoch=epoch,
            bases=ev.bases,
            assumptions=assumptions,
            rule="direct",
        )

    # -- structural derivation (returns Believed, never Checked/Confirmed) -

    def derive_ancestor_dir(
        self,
        source: Believed | Checked[Any, Any] | Confirmed[Any, Any],
        ancestor: Path | str | PathExpr[Any, Any, Any],
        *,
        env: Mapping[str, Any] | None = None,
    ) -> Believed:
        """Derive `Believed({'exists', 'dir'})` for a strict lexical ancestor.

        Refuses when `source` carries no existence-implying atom (`exists`,
        `read`, `list`), when `ancestor` is not strictly above `source.path`,
        or when any `..` segment appears in `ancestor` or below it in
        `source.path`. Never derives `create`, `write`, `read`, or `list`.
        """
        src = self._resolve_source(source)
        if not (src.atoms & EXISTENCE_IMPLYING_ATOMS):
            raise ValueError(
                f"cannot derive ancestor directory from atoms {sorted(src.atoms)}; "
                f"need one of {sorted(EXISTENCE_IMPLYING_ATOMS)}"
            )
        anc_path, anc_expr = _render_target(ancestor, env)
        if not strictly_below(src.path, anc_path, self.platform):
            raise ValueError(
                f"{str(src.path)!r} is not strictly below {str(anc_path)!r} "
                f"without '..' traversal on platform {self.platform!r}"
            )
        origin = src.origin
        assert origin is not None
        assumptions = src.assumptions | _base_assumptions(
            self.platform,
            needs_no_symlink_redirection=True,
        )
        return self._mint(
            path=anc_path,
            atoms=frozenset({"exists", "dir"}),
            origin=origin,
            target=anc_expr,
            epoch=src.epoch if src.epoch is not None else self.epoch,
            bases=src.bases,
            assumptions=assumptions,
            rule="ancestor_dir",
        )

    def derive_absent_descendant(
        self,
        source: Believed | Checked[Any, Any] | Confirmed[Any, Any],
        descendant: Path | str | PathExpr[Any, Any, Any],
        *,
        env: Mapping[str, Any] | None = None,
    ) -> Believed:
        """Derive `Believed({'absent'})` for a strict lexical descendant of an absent path.

        Refuses when `source` lacks `'absent'`, when `descendant` is not
        strictly below `source.path`, or when either path contains `..`.
        """
        src = self._resolve_source(source)
        if "absent" not in src.atoms:
            raise ValueError(
                f"cannot derive absent descendant from atoms {sorted(src.atoms)}; "
                "need 'absent'"
            )
        desc_path, desc_expr = _render_target(descendant, env)
        if not strictly_below(desc_path, src.path, self.platform):
            raise ValueError(
                f"{str(desc_path)!r} is not strictly below {str(src.path)!r} "
                f"without '..' traversal on platform {self.platform!r}"
            )
        _, desc_parts = _split_anchor_and_parts(desc_path, self.platform)
        if _has_dotdot(desc_parts):
            raise ValueError(
                f"cannot derive absent descendant for path with '..': {str(desc_path)!r}"
            )
        origin = src.origin
        assert origin is not None
        assumptions = src.assumptions | _base_assumptions(
            self.platform,
            needs_no_symlink_redirection=True,
        )
        return self._mint(
            path=desc_path,
            atoms=frozenset({"absent"}),
            origin=origin,
            target=desc_expr,
            epoch=src.epoch if src.epoch is not None else self.epoch,
            bases=src.bases,
            assumptions=assumptions,
            rule="absent_descendant",
        )

    # -- identity transport ------------------------------------------------

    def transport(
        self,
        source: Believed | Checked[Any, Any] | Confirmed[Any, Any],
        target: PathExpr[Any, Any, Any],
        *,
        env: Mapping[str, Any] | None = None,
        require_symbolic_same: bool = False,
    ) -> Believed:
        """Transfer a valid belief to `target` when filesystem, platform, and path match.

        Refuses to transport `'create'` or `'write'` across epochs. When
        `require_symbolic_same=True`, additionally requires
        `relate(source.target, target).same == "always"`.
        """
        src = self._resolve_source(source)
        if not isinstance(target, PathExpr):
            raise TypeError(
                f"transport target must be a PathExpr, not {type(target).__name__}"
            )
        if src.epoch != self.epoch and (src.atoms & NON_EPOCH_TRANSPORTABLE_ATOMS):
            blocked = sorted(src.atoms & NON_EPOCH_TRANSPORTABLE_ATOMS)
            raise ValueError(
                f"cannot transport {blocked} across epochs "
                f"(source epoch {src.epoch}, current epoch {self.epoch})"
            )
        if require_symbolic_same:
            if src.target is None:
                raise ValueError(
                    "require_symbolic_same=True needs a source belief with a PathExpr target"
                )
            rel = relate(src.target, target)
            if rel.same != "always":
                raise ValueError(
                    f"symbolic identity not proved: relate({src.target.pattern!r}, "
                    f"{target.pattern!r}).same == {rel.same!r}"
                )
        tgt_path = Path(target.render(env or {}))
        src_canon = canonical_path(src.path, self.platform)
        tgt_canon = canonical_path(tgt_path, self.platform)
        if src_canon != tgt_canon:
            raise ValueError(
                f"path identity mismatch on {self.platform!r}: "
                f"{str(src.path)!r} ({src_canon!r}) != {str(tgt_path)!r} ({tgt_canon!r})"
            )
        case_folded = (
            self.platform in CASE_INSENSITIVE_PLATFORMS
            and str(src.path) != str(tgt_path)
        )
        origin = src.origin
        assert origin is not None
        assumptions = src.assumptions | _base_assumptions(
            self.platform,
            needs_no_symlink_redirection=bool(src.bases),
            case_folded=case_folded,
        )
        return self._mint(
            path=tgt_path,
            atoms=src.atoms,
            origin=origin,
            target=target,
            epoch=src.epoch if src.epoch is not None else self.epoch,
            bases=src.bases,
            assumptions=assumptions,
            rule="identity_transport",
        )

    # -- invalidation ------------------------------------------------------

    def mutate(
        self,
        path: Path | str,
        verbs: Iterable[str] = ("write",),
        *,
        fs: Any = _UNSET,
    ) -> int:
        """Record a mutation of `path` and permanently invalidate affected beliefs.

        Returns the number of beliefs invalidated by this mutation.
        """
        if fs is not _UNSET:
            self._check_fs(_elsewhere(fs), f"mutation of {str(path)!r}")
        vset = frozenset(verbs)
        if not (vset & MUTATING_VERBS):
            return 0
        self.epoch += 1
        mut_str = canonical_path(path, self.platform)
        may_create = self._may_create_parents(mut_str)
        self._mutations.append((self.epoch, mut_str, vset))

        to_drop: list[tuple[Believed, str]] = []
        for b in self._active:
            reason: str | None = None
            if affected(mut_str, b.path, self.platform):
                reason = (
                    f"invalidated at epoch {self.epoch} by "
                    f"{sorted(vset)} of {mut_str!r}"
                )
            elif b.bases and any(
                may_redirect(mut_str, base, self.platform) for base in b.bases
            ):
                redirected = [
                    str(base)
                    for base in b.bases
                    if may_redirect(mut_str, base, self.platform)
                ]
                reason = (
                    f"invalidated at epoch {self.epoch}: base(s) {redirected} "
                    f"may be redirected by {sorted(vset)} of {mut_str!r}"
                )
            elif (
                (b.atoms & NON_EPOCH_TRANSPORTABLE_ATOMS)
                and not self._knows_exists(canonical_path(b.path, self.platform))
                and may_create
                and any(_contained_path(b.path, r, self.platform) for r in may_create)
            ):
                reason = (
                    f"invalidated at epoch {self.epoch}: creating {mut_str!r} may "
                    f"create missing ancestor affecting {str(b.path)!r}"
                )
            if reason is not None:
                to_drop.append((b, reason))

        for b, reason in to_drop:
            self._active.discard(b)
            self._invalidated[b] = reason
        return len(to_drop)

    # -- step execution (strict phase and epoch separation) ----------------

    @contextmanager
    def run_step(
        self,
        step: Step,
        env: Mapping[str, Any] | None = None,
    ) -> Iterator[StepEvidence]:
        """Run a `wend.Step` with strictly ordered entry, mutation, and exit epochs.

        - Entry phase (`entry_epoch`): checks only `requires`, mints `Checked`
          stamped with `entry_epoch` (never `ensures` atoms or `ensures` `IsFile`),
          and records entry beliefs.
        - Body / `finally`: invalidates every port whose declared verbs include
          `write`, `create`, or `delete` (even if the body raises).
        - Exit phase (`exit_epoch > mut_epoch`): checks only `ensures`, mints
          `Confirmed` stamped with `exit_epoch`, and records exit beliefs.
        """
        bindings = env or {}
        entry_epoch = self.advance_epoch()
        checked_map: dict[str, Checked[Any, Any]] = {}
        believed_map: dict[str, Believed] = {}
        rendered: dict[str, str] = {}

        for name, expr in step.paths.items():
            raw_ev = expr.checked(bindings, fs=self.fs)
            ev = Checked(
                raw_ev.path,
                raw_ev.atoms,
                epoch=entry_epoch,
                bases=raw_ev.bases,
                fs=raw_ev.fs,
            )
            checked_map[name] = ev
            rendered[name] = str(ev.path)

        for name, expr in step.paths.items():
            believed_map[name] = self.record(checked_map[name], target=expr)

        step_ev = StepEvidence(step, entry_epoch, checked_map, believed_map)
        try:
            yield step_ev
        finally:
            for name, expr in step.paths.items():
                verbs = expr.declares.verbs
                if verbs & MUTATING_VERBS:
                    self.mutate(rendered[name], verbs)

        exit_epoch = self.advance_epoch()
        step_ev.exit_epoch = exit_epoch
        for name, expr in step.paths.items():
            raw_ev = expr.confirmed(bindings, fs=self.fs)
            ev = Confirmed(
                raw_ev.path,
                raw_ev.atoms,
                epoch=exit_epoch,
                bases=raw_ev.bases,
                fs=raw_ev.fs,
            )
            step_ev.confirmed[name] = ev
            step_ev.confirmed_believed[name] = self.record(ev, target=expr)

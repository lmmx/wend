"""Transactional whole-step evidence receipts with typestate, exhaustive
sum-outcome endings, explicit temp-file ports, sound ``may_delete`` /
directory-absence effects, and snapshot-based write-attribution reporting.

Research prototype building on PR #145 (`wend._experimental.steps`) without
editing core `src/wend/*.py`. See `docs/journal/2026-12-26-whole-step-evidence.md`.

Key design separations (preserving PR #165's 4-answer discipline):
- Static declarations (`PortSpec`, `EffectProfile`) make zero filesystem claims.
- Point-in-time check events (`wend.Checked`, `wend.Confirmed`) state only what
  held at one instant for one path.
- In-flight handles (`InFlight`, `InFlightCheck`, `TempHandle`) are revoked on
  abort or seal and cannot satisfy exit-receipt positions.
- Sealed receipts (`StepReceipt`, `ExitReceipt`, `MadeOutcome | GoneOutcome |
  FallbackOutcome`) exist only after all fixed ports, touched open outputs,
  branching-port endings, and temp cleanups pass exit verification.
- Pre/post snapshots detect stale-file masquerades (`StaleOutputError`), while
  honestly labeling observed mutations ``conditional`` rather than unconditional
  write provenance (user-space snapshots cannot defeat identical-byte external
  races or inode reuse).
"""

from __future__ import annotations

import hashlib
import os
import stat
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, NoReturn

from .._expr import PathExpr
from .._kinds import Confirmed
from ..conditions import Absent, Step
from ..errors import (
    ConditionError,
    IndeterminateError,
    MissingBindingError,
)


__all__ = [
    "AbortedStepError",
    "AnswerKind",
    "AttributionError",
    "AttributionReport",
    "BranchOutcome",
    "BranchingPort",
    "DescendantInvalidation",
    "EffectProfile",
    "ExitReceipt",
    "FallbackOutcome",
    "FallbackPort",
    "FixedPort",
    "GoneOutcome",
    "InFlight",
    "InFlightCheck",
    "InvalidEndingError",
    "LifecycleError",
    "MadeOutcome",
    "MissingEndingError",
    "OpenPort",
    "OptionalPort",
    "PortSpec",
    "PreSnapshot",
    "StaleOutputError",
    "StepReceipt",
    "StepSpec",
    "TempHandle",
    "TempPort",
    "UncleanTempError",
    "UnlistedReport",
    "begin_step",
    "branching_port",
    "fallback_port",
    "fixed_port",
    "open_port",
    "optional_port",
    "temp_port",
]

type AnswerKind = Literal["proved", "conditional", "witnessed", "unknown"]
type _At = tuple[str, str]

_DEFAULT_ATTRIBUTION_ASSUMPTIONS: tuple[str, ...] = (
    "no_external_writer",
    "declared_effects",
    "lexical_identity",
    "no_inode_reuse_race",
)
_LISTING_ASSUMPTIONS: tuple[str, ...] = (
    "closed_listing",
    "no_external_writer",
    "lexical_identity",
)
_NEXT_ATTEMPT_ID = 0


def _alloc_attempt_id() -> int:
    global _NEXT_ATTEMPT_ID
    _NEXT_ATTEMPT_ID += 1
    return _NEXT_ATTEMPT_ID


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class LifecycleError(RuntimeError):
    """Raised when a step handle is used outside its valid typestate."""


class AbortedStepError(LifecycleError):
    """Raised when reading or finishing evidence from an aborted step."""


class MissingEndingError(LifecycleError):
    """Raised when `finish()` is called without resolving a branching port."""


class InvalidEndingError(ValueError):
    """Raised when a port ending violates refinement or uniqueness rules."""


class StaleOutputError(ConditionError):
    """Raised when a materialized ending matches its pre-write snapshot."""

    def __init__(self, message: str, *, path: str = "", condition: str = "write_attributed") -> None:
        super().__init__(path, condition, message)


class UncleanTempError(ConditionError):
    """Raised when a temp port file still exists at `finish()`."""

    def __init__(self, message: str, *, path: str = "", condition: str = "temp_absent") -> None:
        super().__init__(path, condition, message)


class AttributionError(ConditionError):
    """Raised when strict attribution rejects a symlink target swap."""

    def __init__(self, message: str, *, path: str = "", condition: str = "attribution") -> None:
        super().__init__(path, condition, message)


# ---------------------------------------------------------------------------
# Phase & effect helpers
# ---------------------------------------------------------------------------


def _phase_atoms(e: PathExpr[Any, Any, Any]) -> tuple[frozenset[str], frozenset[str]]:
    d = e.declares
    return d.requires, d.ensures


def _phase_under(
    e: PathExpr[Any, Any, Any],
) -> tuple[tuple[PathExpr[Any, Any, Any], ...], tuple[PathExpr[Any, Any, Any], ...]]:
    c = e.conditions
    if c is None:
        return (), ()
    req_u = tuple(getattr(x, "base") for x in c.requires if hasattr(x, "base"))
    ens_u = tuple(getattr(x, "base") for x in c.ensures if hasattr(x, "base"))
    return req_u, ens_u


def _same_expr_and_phases(
    a: PathExpr[Any, Any, Any], b: PathExpr[Any, Any, Any]
) -> bool:
    return (
        a == b
        and _phase_atoms(a) == _phase_atoms(b)
        and _phase_under(a) == _phase_under(b)
    )


def _refines(ending: PathExpr[Any, Any, Any], base: PathExpr[Any, Any, Any]) -> bool:
    """True iff `ending` is `base` with identical `requires` and `ensures >=`."""
    if ending != base:
        return False
    (e_req, e_ens), (b_req, b_ens) = _phase_atoms(ending), _phase_atoms(base)
    if e_req != b_req or not (e_ens >= b_ens):
        return False
    (eu_req, eu_ens), (bu_req, bu_ens) = _phase_under(ending), _phase_under(base)
    if eu_req != bu_req:
        return False
    return all(u in eu_ens for u in bu_ens)


def _is_lexically_at_or_below(candidate: Path, base: Path) -> bool:
    cand_parts = candidate.parts
    base_parts = base.parts
    if candidate.anchor != base.anchor:
        return False
    if len(cand_parts) < len(base_parts):
        return False
    if cand_parts[: len(base_parts)] != base_parts:
        return False
    return ".." not in cand_parts[len(base_parts) :]


# ---------------------------------------------------------------------------
# Snapshots & attribution reports
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PreSnapshot:
    """Point-in-time filesystem metadata (and optional SHA-256) before writing."""

    path: Path
    exists: bool
    lstat_exists: bool
    is_symlink: bool
    is_dir: bool
    realpath: str | None
    dev: int | None
    ino: int | None
    size: int | None
    mtime_ns: int | None
    ctime_ns: int | None
    sha256: str | None
    indeterminate: bool = False
    fs_kind: str = "local"


def _hash_file(path: Path) -> str | None:
    h = hashlib.sha256()
    try:
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                h.update(chunk)
    except OSError:
        return None
    return h.hexdigest()


def _capture_snapshot(
    path: Path, *, fs: Any = None, hash_contents: bool = True
) -> PreSnapshot:
    if fs is not None:
        from ..fs import LocalFS

        if not isinstance(fs, LocalFS):
            return _capture_fs_snapshot(path, fs)

    p_str = str(path)
    lstat_res: os.stat_result | None = None
    stat_res: os.stat_result | None = None
    lstat_exists = False
    exists = False
    is_symlink = False
    is_dir = False
    indeterminate = False

    try:
        lstat_res = os.lstat(p_str)
        lstat_exists = True
        is_symlink = stat.S_ISLNK(lstat_res.st_mode)
    except FileNotFoundError:
        pass
    except NotADirectoryError:
        pass
    except OSError:
        indeterminate = True

    if lstat_exists:
        try:
            stat_res = os.stat(p_str)
            exists = True
            is_dir = stat.S_ISDIR(stat_res.st_mode)
        except FileNotFoundError:
            exists = False
        except NotADirectoryError:
            exists = False
        except OSError:
            indeterminate = True

    realpath: str | None = None
    if lstat_exists:
        try:
            realpath = os.path.realpath(p_str)
        except OSError:
            realpath = None

    sha256: str | None = None
    if hash_contents and exists and stat_res is not None and stat.S_ISREG(stat_res.st_mode):
        sha256 = _hash_file(path)

    return PreSnapshot(
        path=path,
        exists=exists,
        lstat_exists=lstat_exists,
        is_symlink=is_symlink,
        is_dir=is_dir,
        realpath=realpath,
        dev=stat_res.st_dev if stat_res is not None else None,
        ino=stat_res.st_ino if stat_res is not None else None,
        size=stat_res.st_size if stat_res is not None else None,
        mtime_ns=stat_res.st_mtime_ns if stat_res is not None else None,
        ctime_ns=stat_res.st_ctime_ns if stat_res is not None else None,
        sha256=sha256,
        indeterminate=indeterminate,
        fs_kind="local",
    )


def _capture_fs_snapshot(path: Path, fs: Any) -> PreSnapshot:
    p_str = str(path)
    raw = getattr(fs, "fs", fs)
    try:
        info = raw.info(p_str)
    except FileNotFoundError:
        return PreSnapshot(
            path=path,
            exists=False,
            lstat_exists=False,
            is_symlink=False,
            is_dir=False,
            realpath=p_str,
            dev=None,
            ino=None,
            size=None,
            mtime_ns=None,
            ctime_ns=None,
            sha256=None,
            fs_kind=type(fs).__name__,
        )
    except OSError:
        return PreSnapshot(
            path=path,
            exists=False,
            lstat_exists=False,
            is_symlink=False,
            is_dir=False,
            realpath=None,
            dev=None,
            ino=None,
            size=None,
            mtime_ns=None,
            ctime_ns=None,
            sha256=None,
            indeterminate=True,
            fs_kind=type(fs).__name__,
        )
    kind = info.get("type", "file")
    size = info.get("size")
    mtime = info.get("mtime")
    mtime_ns = int(mtime * 1_000_000_000) if isinstance(mtime, (int, float)) else None
    digest = info.get("etag") or info.get("md5") or info.get("sha256")
    return PreSnapshot(
        path=path,
        exists=True,
        lstat_exists=True,
        is_symlink=False,
        is_dir=(kind == "directory"),
        realpath=p_str,
        dev=None,
        ino=None,
        size=int(size) if isinstance(size, int) else None,
        mtime_ns=mtime_ns,
        ctime_ns=None,
        sha256=str(digest) if digest is not None else None,
        fs_kind=type(fs).__name__,
    )


def _snapshots_indistinguishable(pre: PreSnapshot, post: PreSnapshot) -> bool:
    if pre.fs_kind == "local" and post.fs_kind == "local":
        base_eq = (
            pre.exists == post.exists
            and pre.lstat_exists == post.lstat_exists
            and pre.is_symlink == post.is_symlink
            and pre.is_dir == post.is_dir
            and pre.dev == post.dev
            and pre.ino == post.ino
            and pre.size == post.size
            and pre.mtime_ns == post.mtime_ns
            and pre.ctime_ns == post.ctime_ns
        )
        if not base_eq:
            return False
        if pre.sha256 is not None and post.sha256 is not None:
            return pre.sha256 == post.sha256
        return True
    return (
        pre.exists == post.exists
        and pre.is_dir == post.is_dir
        and pre.size == post.size
        and pre.mtime_ns == post.mtime_ns
        and pre.sha256 == post.sha256
    )


@dataclass(frozen=True, slots=True)
class AttributionReport:
    """Honest classification of whether a port's exit state changed between
    `pre` and `post` snapshots.

    Snapshot deltas NEVER prove unconditional write provenance without kernel
    support (identical-byte external races and inode reuse are
    indistinguishable in user space); observed mutations therefore always carry
    ``answer_kind="conditional"``.
    """

    path: Path
    status: str
    answer_kind: AnswerKind
    reason: str
    assumptions: tuple[str, ...]
    pre: PreSnapshot | None
    post: PreSnapshot | None


@dataclass(frozen=True, slots=True)
class UnlistedReport:
    """Result of an explicit `glob` scan for unlisted files or orphan temps."""

    port_name: str
    scanned: bool
    found: tuple[Path, ...]
    answer_kind: AnswerKind
    assumptions: tuple[str, ...]
    reason: str


@dataclass(frozen=True, slots=True)
class DescendantInvalidation:
    """Obligation to drop beliefs for every path lexically below `dir_path`."""

    dir_path: Path
    port_name: str
    reason: str


@dataclass(frozen=True, slots=True)
class EffectProfile:
    """Sound effect summary derived as the join across all declared endings."""

    verbs: frozenset[str]
    may_create: bool
    may_write: bool
    may_delete: bool
    may_delete_dir: bool
    affects_descendants: bool
    is_temp: bool
    is_directory: bool
    assumptions: tuple[str, ...] = ("declared_effects",)


# ---------------------------------------------------------------------------
# Port declarations
# ---------------------------------------------------------------------------


def _effect_profile_for_exprs(
    base: PathExpr[Any, Any, Any],
    endings: Iterable[PathExpr[Any, Any, Any]],
    *,
    is_dir: bool = False,
    is_temp: bool = False,
) -> EffectProfile:
    verbs = set(base.declares.verbs)
    base_req, base_ens = _phase_atoms(base)
    may_create = "create" in verbs
    may_write = "write" in verbs
    may_delete = "delete" in verbs
    explicit_dir = is_dir or ("dir" in base_req) or ("dir" in base_ens)
    explicit_file_req = "file" in base_req and not explicit_dir

    for e in endings:
        ev = e.declares.verbs
        verbs |= ev
        _, e_ens = _phase_atoms(e)
        if "dir" in e_ens:
            explicit_dir = True
        if "create" in ev:
            may_create = True
        if "write" in ev:
            may_write = True
        if "delete" in ev or ("absent" in e_ens and "absent" not in base_req):
            may_delete = True
            verbs.add("delete")

    # Whoever may write/create a port with an Absent ending may delete it.
    if is_temp:
        verbs |= {"create", "write", "delete"}
        may_create = may_write = may_delete = True

    may_delete_dir = may_delete and (explicit_dir or not explicit_file_req)
    affects_descendants = may_delete_dir

    return EffectProfile(
        verbs=frozenset(verbs),
        may_create=may_create,
        may_write=may_write,
        may_delete=may_delete,
        may_delete_dir=may_delete_dir,
        affects_descendants=affects_descendants,
        is_temp=is_temp,
        is_directory=explicit_dir,
    )


def _ending_signature(e: PathExpr[Any, Any, Any]) -> tuple[Any, ...]:
    req_a, ens_a = _phase_atoms(e)
    req_u, ens_u = _phase_under(e)
    return (e.pattern, req_a, ens_a, frozenset(req_u), frozenset(ens_u))


class PortSpec:
    """Base static declaration for a step port."""

    __slots__ = ("base", "effects", "is_dir", "is_temp", "name")

    def __init__(
        self,
        base: PathExpr[Any, Any, Any],
        *,
        effects: EffectProfile,
        is_dir: bool = False,
        is_temp: bool = False,
    ) -> None:
        self.base = base
        self.effects = effects
        self.is_dir = is_dir
        self.is_temp = is_temp
        self.name: str = ""

    @property
    def param_names(self) -> frozenset[str]:
        return frozenset(self.base.param_names)

    def _bind(self, env: Mapping[str, Any], open_names: frozenset[str]) -> PathExpr[Any, Any, Any]:
        e = self.base.bind(env)
        defaults = {
            n: p.default
            for n, p in e.params.items()
            if p.has_default and n not in open_names
        }
        return e.bind(defaults) if defaults else e

    def all_exprs(self) -> tuple[PathExpr[Any, Any, Any], ...]:
        return (self.base,)


class FixedPort(PortSpec):
    """Port whose parameters are all bound when entering the step."""

    __slots__ = ("expect_materialized",)

    def __init__(
        self,
        expr: PathExpr[Any, Any, Any],
        *,
        is_dir: bool = False,
        expect_materialized: bool | None = None,
    ) -> None:
        eff = _effect_profile_for_exprs(expr, (), is_dir=is_dir)
        super().__init__(expr, effects=eff, is_dir=eff.is_directory)
        _, ens = _phase_atoms(expr)
        if expect_materialized is None:
            expect_materialized = "exists" in ens and ("create" in eff.verbs or "write" in eff.verbs)
        self.expect_materialized = expect_materialized


class OpenPort(PortSpec):
    """Port with open parameters discovered dynamically during the body."""

    __slots__ = ("expect_materialized",)

    def __init__(
        self,
        expr: PathExpr[Any, Any, Any],
        *,
        is_dir: bool = False,
        expect_materialized: bool | None = None,
    ) -> None:
        eff = _effect_profile_for_exprs(expr, (), is_dir=is_dir)
        super().__init__(expr, effects=eff, is_dir=eff.is_directory)
        _, ens = _phase_atoms(expr)
        if expect_materialized is None:
            expect_materialized = "exists" in ens and ("create" in eff.verbs or "write" in eff.verbs)
        self.expect_materialized = expect_materialized


class TempPort(PortSpec):
    """Explicit transient scratch port; every touched temp must be Absent at finish."""

    __slots__ = ()

    def __init__(self, expr: PathExpr[Any, Any, Any]) -> None:
        eff = _effect_profile_for_exprs(expr, (expr.ensures(Absent),), is_temp=True)
        super().__init__(expr, effects=eff, is_dir=False, is_temp=True)


class BranchingPort(PortSpec):
    """Port with mutually exclusive named endings; every instance must resolve."""

    __slots__ = ("endings", "variant_paths")

    def __init__(
        self,
        base: PathExpr[Any, Any, Any],
        endings: Mapping[str, PathExpr[Any, Any, Any]],
        *,
        is_dir: bool = False,
        allow_variant_tags: frozenset[str] = frozenset(),
    ) -> None:
        if len(endings) < 2:
            raise InvalidEndingError("a branching port requires at least two endings")
        sigs: set[tuple[Any, ...]] = set()
        variant_paths: dict[str, PathExpr[Any, Any, Any]] = {}
        for tag, expr in endings.items():
            if not tag:
                raise InvalidEndingError("ending tag must be non-empty")
            if tag in allow_variant_tags and expr != base:
                e_req, _ = _phase_atoms(expr)
                b_req, _ = _phase_atoms(base)
                if e_req != b_req:
                    raise InvalidEndingError(
                        f"variant ending {tag!r} must declare the same requires as base"
                    )
                if not expr.param_names <= base.param_names:
                    raise InvalidEndingError(
                        f"variant ending {tag!r} introduces parameters not in base"
                    )
                variant_paths[tag] = expr
            elif not _refines(expr, base):
                raise InvalidEndingError(
                    f"ending {tag!r} must have the same path and requires as base, "
                    "and ensure at least what base ensures"
                )
            sig = _ending_signature(expr)
            if sig in sigs:
                raise InvalidEndingError(
                    f"duplicate ending declaration for tag {tag!r}"
                )
            sigs.add(sig)

        eff = _effect_profile_for_exprs(base, endings.values(), is_dir=is_dir)
        super().__init__(base, effects=eff, is_dir=eff.is_directory)
        self.endings = dict(endings)
        self.variant_paths = variant_paths

    @property
    def param_names(self) -> frozenset[str]:
        names = set(self.base.param_names)
        for e in self.endings.values():
            names |= e.param_names
        return frozenset(names)

    def all_exprs(self) -> tuple[PathExpr[Any, Any, Any], ...]:
        return (self.base, *self.endings.values())


class OptionalPort(BranchingPort):
    """2-way branching port: ``made`` | ``gone``."""

    __slots__ = ("gone", "made")

    def __init__(
        self,
        base: PathExpr[Any, Any, Any],
        *,
        made: PathExpr[Any, Any, Any],
        gone: PathExpr[Any, Any, Any],
        is_dir: bool = False,
    ) -> None:
        _, g_ens = _phase_atoms(gone)
        if "absent" not in g_ens:
            raise InvalidEndingError("OptionalPort.gone must ensure Absent")
        super().__init__(base, {"made": made, "gone": gone}, is_dir=is_dir)
        self.made = made
        self.gone = gone


class FallbackPort(BranchingPort):
    """3-way branching port: ``made`` | ``gone`` | ``fallback`` (variant path allowed)."""

    __slots__ = ("fallback", "gone", "made")

    def __init__(
        self,
        base: PathExpr[Any, Any, Any],
        *,
        made: PathExpr[Any, Any, Any],
        gone: PathExpr[Any, Any, Any],
        fallback: PathExpr[Any, Any, Any],
        is_dir: bool = False,
    ) -> None:
        _, g_ens = _phase_atoms(gone)
        if "absent" not in g_ens:
            raise InvalidEndingError("FallbackPort.gone must ensure Absent")
        super().__init__(
            base,
            {"made": made, "gone": gone, "fallback": fallback},
            is_dir=is_dir,
            allow_variant_tags=frozenset({"fallback"}),
        )
        self.made = made
        self.gone = gone
        self.fallback = fallback


def fixed_port(
    expr: PathExpr[Any, Any, Any],
    *,
    is_dir: bool = False,
    expect_materialized: bool | None = None,
) -> FixedPort:
    return FixedPort(expr, is_dir=is_dir, expect_materialized=expect_materialized)


def open_port(
    expr: PathExpr[Any, Any, Any],
    *,
    is_dir: bool = False,
    expect_materialized: bool | None = None,
) -> OpenPort:
    return OpenPort(expr, is_dir=is_dir, expect_materialized=expect_materialized)


def temp_port(expr: PathExpr[Any, Any, Any]) -> TempPort:
    return TempPort(expr)


def optional_port(
    base: PathExpr[Any, Any, Any],
    *,
    made: PathExpr[Any, Any, Any],
    gone: PathExpr[Any, Any, Any],
    is_dir: bool = False,
) -> OptionalPort:
    return OptionalPort(base, made=made, gone=gone, is_dir=is_dir)


def fallback_port(
    base: PathExpr[Any, Any, Any],
    *,
    made: PathExpr[Any, Any, Any],
    gone: PathExpr[Any, Any, Any],
    fallback: PathExpr[Any, Any, Any],
    is_dir: bool = False,
) -> FallbackPort:
    return FallbackPort(base, made=made, gone=gone, fallback=fallback, is_dir=is_dir)


def branching_port(
    base: PathExpr[Any, Any, Any],
    endings: Mapping[str, PathExpr[Any, Any, Any]],
    *,
    is_dir: bool = False,
) -> BranchingPort:
    return BranchingPort(base, endings, is_dir=is_dir)


# ---------------------------------------------------------------------------
# Step specification
# ---------------------------------------------------------------------------


class StepSpec:
    """Named collection of typed ports defining a single transactional step."""

    __slots__ = ("_by_port", "_ports", "effects")

    def __init__(self, ports: Mapping[str, PortSpec] | None = None, /, **kw: PortSpec) -> None:
        merged: dict[str, PortSpec] = {}
        if ports is not None:
            merged.update(ports)
        for k, v in kw.items():
            if k in merged:
                raise ValueError(f"duplicate port name: {k!r}")
            merged[k] = v
        if not merged:
            raise ValueError("StepSpec requires at least one port")

        self._ports: dict[str, PortSpec] = merged
        self._by_port: dict[PortSpec, str] = {}
        for name, spec in merged.items():
            if spec in self._by_port:
                raise ValueError(
                    f"port object reused under {self._by_port[spec]!r} and {name!r}; "
                    "declare distinct port instances per role"
                )
            spec.name = name
            self._by_port[spec] = name

        self.effects: dict[str, EffectProfile] = {
            name: spec.effects for name, spec in merged.items()
        }

    @property
    def ports(self) -> Mapping[str, PortSpec]:
        return dict(self._ports)

    @property
    def param_names(self) -> frozenset[str]:
        out: set[str] = set()
        for spec in self._ports.values():
            out |= spec.param_names
        return frozenset(out)

    def name_of(self, port: PortSpec) -> str:
        try:
            return self._by_port[port]
        except KeyError as exc:
            raise KeyError(f"port {port!r} is not declared on this StepSpec") from exc

    def as_wend_step(self) -> Step:
        """Project base expressions to a core `wend.Step` (note: loses sum endings
        and sound `may_delete` on branching ports, which live in `.effects`)."""
        return Step({name: spec.base for name, spec in self._ports.items()})

    def __repr__(self) -> str:
        names = ", ".join(self._ports)
        return f"StepSpec({names})"


# ---------------------------------------------------------------------------
# Runtime evidence & outcome types
# ---------------------------------------------------------------------------


class InFlightCheck:
    """In-flight precondition evidence scoped to one active attempt.

    Strictly distinct from `wend.Checked`, `wend.Confirmed`, `ExitReceipt`, and
    `Path`. Revoked automatically when the step aborts or finishes.
    """

    __slots__ = ("_atoms", "_attempt_id", "_bases", "_fs", "_path", "_port_name", "_state_ref")

    def __init__(
        self,
        path: Path,
        atoms: frozenset[str] = frozenset(),
        bases: tuple[Path, ...] = (),
        *,
        attempt_id: int = -1,
        port_name: str = "",
        fs: Any = None,
        _state_ref: _AttemptState | None = None,
    ) -> None:
        object.__setattr__(self, "_path", path)
        object.__setattr__(self, "_atoms", frozenset(atoms))
        object.__setattr__(self, "_bases", tuple(bases))
        object.__setattr__(self, "_attempt_id", attempt_id)
        object.__setattr__(self, "_port_name", port_name)
        object.__setattr__(self, "_fs", fs)
        object.__setattr__(self, "_state_ref", _state_ref)

    def __setattr__(self, name: str, value: object) -> NoReturn:
        raise AttributeError("InFlightCheck cannot be altered")

    def __delattr__(self, name: str) -> NoReturn:
        raise AttributeError("InFlightCheck cannot be altered")

    @property
    def path(self) -> Path:
        """Plain path carrying no evidence."""
        return self._path

    @property
    def attempt_id(self) -> int:
        return self._attempt_id

    @property
    def port_name(self) -> str:
        return self._port_name

    @property
    def valid(self) -> bool:
        return self._state_ref is not None and self._state_ref.status == "active"

    def require_active(self) -> None:
        if self._state_ref is None:
            raise AbortedStepError("hand-forged InFlightCheck is never active")
        if self._state_ref.status == "aborted":
            raise AbortedStepError(
                f"in-flight check for {self._port_name!r} ({self._path}) was revoked: "
                f"attempt {self._attempt_id} aborted ({self._state_ref.abort_reason})"
            )
        if self._state_ref.status == "finished":
            raise LifecycleError(
                f"in-flight check for {self._port_name!r} ({self._path}) expired: "
                f"attempt {self._attempt_id} already sealed a StepReceipt"
            )

    @property
    def atoms(self) -> frozenset[str]:
        self.require_active()
        return self._atoms

    @property
    def bases(self) -> tuple[Path, ...]:
        self.require_active()
        return self._bases

    def __repr__(self) -> str:
        st = self._state_ref.status if self._state_ref is not None else "forged"
        return (
            f"InFlightCheck({str(self._path)!r}, {sorted(self._atoms)}, "
            f"attempt={self._attempt_id}, state={st!r})"
        )


class TempHandle:
    """Handle for one transient scratch file registered during an active step."""

    __slots__ = ("_attempt_id", "_path", "_port_name", "_pre", "_state_ref")

    def __init__(
        self,
        path: Path,
        port_name: str,
        attempt_id: int,
        pre: PreSnapshot,
        state_ref: _AttemptState,
    ) -> None:
        self._path = path
        self._port_name = port_name
        self._attempt_id = attempt_id
        self._pre = pre
        self._state_ref = state_ref

    @property
    def path(self) -> Path:
        return self._path

    @property
    def port_name(self) -> str:
        return self._port_name

    @property
    def attempt_id(self) -> int:
        return self._attempt_id

    @property
    def valid(self) -> bool:
        return self._state_ref.status == "active"

    def require_active(self) -> None:
        if self._state_ref.status != "active":
            raise AbortedStepError(
                f"temp handle {self._port_name!r} ({self._path}) is {self._state_ref.status}"
            )


class ExitReceipt:
    """Sealed post-exit evidence for one path of a successfully finished step."""

    __slots__ = (
        "_attempt_id",
        "_attribution",
        "_confirmed",
        "_port_name",
    )

    def __init__(
        self,
        path: Path,
        atoms: frozenset[str] = frozenset(),
        *,
        attempt_id: int = -1,
        port_name: str = "",
        bases: tuple[Path, ...] = (),
        fs: Any = None,
        attribution: AttributionReport | None = None,
        _confirmed: Confirmed | None = None,
    ) -> None:
        conf = _confirmed if _confirmed is not None else Confirmed(path, atoms, bases=bases, fs=fs)
        attr = (
            attribution
            if attribution is not None
            else AttributionReport(
                path=path,
                status="unverified_forged",
                answer_kind="unknown",
                reason="constructed directly without step verification",
                assumptions=(),
                pre=None,
                post=None,
            )
        )
        object.__setattr__(self, "_confirmed", conf)
        object.__setattr__(self, "_attempt_id", attempt_id)
        object.__setattr__(self, "_port_name", port_name)
        object.__setattr__(self, "_attribution", attr)

    def __setattr__(self, name: str, value: object) -> NoReturn:
        raise AttributeError("ExitReceipt cannot be altered")

    def __delattr__(self, name: str) -> NoReturn:
        raise AttributeError("ExitReceipt cannot be altered")

    @property
    def path(self) -> Path:
        return self._confirmed.path

    @property
    def atoms(self) -> frozenset[str]:
        return self._confirmed.atoms

    @property
    def bases(self) -> tuple[Path, ...]:
        return self._confirmed.bases

    @property
    def fs(self) -> Any:
        return self._confirmed.fs

    @property
    def attempt_id(self) -> int:
        return self._attempt_id

    @property
    def port_name(self) -> str:
        return self._port_name

    @property
    def attribution(self) -> AttributionReport:
        return self._attribution

    def to_confirmed(self) -> Confirmed:
        """Project out the point-in-time `wend.Confirmed` check event."""
        return self._confirmed

    def __repr__(self) -> str:
        return (
            f"ExitReceipt({str(self.path)!r}, {sorted(self.atoms)}, "
            f"attempt={self._attempt_id}, attr={self._attribution.answer_kind!r})"
        )


@dataclass(frozen=True, slots=True)
class TempCleanupReceipt:
    """Confirmed absence of one transient scratch file at `finish()`."""

    port_name: str
    path: Path
    bindings: dict[str, Any]
    attribution: AttributionReport
    confirmed: Confirmed


@dataclass(frozen=True, slots=True)
class BranchOutcome:
    """Base for discriminated sum-outcome values on sealed receipts."""

    receipt: ExitReceipt
    tag: str = ""
    descendant_invalidations: tuple[DescendantInvalidation, ...] = ()

    @property
    def path(self) -> Path:
        return self.receipt.path

    @property
    def attribution(self) -> AttributionReport:
        return self.receipt.attribution


@dataclass(frozen=True, slots=True)
class MadeOutcome(BranchOutcome):
    """Port ended materialized via its primary ``made`` ending."""

    tag: Literal["made"] = "made"


@dataclass(frozen=True, slots=True)
class GoneOutcome(BranchOutcome):
    """Port ended ``Absent`` via its ``gone`` ending."""

    tag: Literal["gone"] = "gone"


@dataclass(frozen=True, slots=True)
class FallbackOutcome(BranchOutcome):
    """Port ended via its ``fallback`` ending (e.g. JSON when Parquet fails)."""

    tag: Literal["fallback"] = "fallback"
    cleared_primary: Confirmed | None = None


class _AttemptState:
    __slots__ = ("abort_reason", "status")

    def __init__(self) -> None:
        self.status: Literal["active", "finished", "aborted"] = "active"
        self.abort_reason: str = ""


# ---------------------------------------------------------------------------
# Attribution logic
# ---------------------------------------------------------------------------


def _evaluate_attribution(
    path: Path,
    pre: PreSnapshot,
    post: PreSnapshot,
    *,
    expect_materialized: bool,
    expect_absent: bool,
    strict_attribution: bool,
    allow_noop: bool,
) -> AttributionReport:
    if pre.indeterminate or post.indeterminate:
        return AttributionReport(
            path=path,
            status="indeterminate_snapshot",
            answer_kind="unknown",
            reason="stat/lstat failed with non-ENOENT error during snapshot",
            assumptions=(),
            pre=pre,
            post=post,
        )

    # Detect symlink target swap mid-flight.
    if pre.exists and post.is_symlink and pre.realpath != post.realpath:
        report = AttributionReport(
            path=path,
            status="symlink_swapped",
            answer_kind="unknown",
            reason=f"realpath drifted from {pre.realpath!r} to {post.realpath!r}",
            assumptions=("no_external_writer", "lexical_identity"),
            pre=pre,
            post=post,
        )
        if strict_attribution:
            raise AttributionError(
                f"{path}: symlink target drifted from {pre.realpath!r} to {post.realpath!r}"
            )
        return report

    if expect_absent:
        if post.lstat_exists:
            raise ConditionError(
                str(path), Absent, f"{path}: expected Absent at finish, still exists"
            )
        if pre.lstat_exists:
            return AttributionReport(
                path=path,
                status="removed_between_snapshots",
                answer_kind="conditional",
                reason="existed before step, absent at finish",
                assumptions=_DEFAULT_ATTRIBUTION_ASSUMPTIONS,
                pre=pre,
                post=post,
            )
        return AttributionReport(
            path=path,
            status="remained_absent",
            answer_kind="witnessed",
            reason="absent before step and absent at finish",
            assumptions=("point_in_time_check",),
            pre=pre,
            post=post,
        )

    if not expect_materialized:
        return AttributionReport(
            path=path,
            status="checked_only",
            answer_kind="witnessed",
            reason="point-in-time exit confirmation without write expectation",
            assumptions=("point_in_time_check",),
            pre=pre,
            post=post,
        )

    if not pre.exists and post.exists:
        return AttributionReport(
            path=path,
            status="created_between_snapshots",
            answer_kind="conditional",
            reason="absent before step entry/at, present at finish",
            assumptions=_DEFAULT_ATTRIBUTION_ASSUMPTIONS,
            pre=pre,
            post=post,
        )

    if pre.exists and post.exists:
        if _snapshots_indistinguishable(pre, post):
            if allow_noop:
                return AttributionReport(
                    path=path,
                    status="unchanged_noop_allowed",
                    answer_kind="unknown",
                    reason="pre and post snapshots identical; allow_noop=True",
                    assumptions=("declared_effects",),
                    pre=pre,
                    post=post,
                )
            if strict_attribution:
                raise StaleOutputError(
                    f"{path}: stale file masquerade — pre and post snapshots are "
                    "identical (step reported materialized ending without observable change)"
                )
            return AttributionReport(
                path=path,
                status="unchanged_stale_unrejected",
                answer_kind="unknown",
                reason="pre and post snapshots identical (strict_attribution=False)",
                assumptions=(),
                pre=pre,
                post=post,
            )

        if pre.fs_kind != "local" or post.fs_kind != "local":
            return AttributionReport(
                path=path,
                status="fs_metadata_changed",
                answer_kind="conditional",
                reason="remote/fsspec metadata changed between snapshots",
                assumptions=_DEFAULT_ATTRIBUTION_ASSUMPTIONS,
                pre=pre,
                post=post,
            )

        if (pre.dev, pre.ino) != (post.dev, post.ino):
            return AttributionReport(
                path=path,
                status="replaced_inode",
                answer_kind="conditional",
                reason="inode changed between pre and post snapshots",
                assumptions=_DEFAULT_ATTRIBUTION_ASSUMPTIONS,
                pre=pre,
                post=post,
            )
        if pre.size != post.size or (
            pre.sha256 is not None and post.sha256 is not None and pre.sha256 != post.sha256
        ):
            return AttributionReport(
                path=path,
                status="rewritten_bytes",
                answer_kind="conditional",
                reason="file size or SHA-256 digest changed between snapshots",
                assumptions=_DEFAULT_ATTRIBUTION_ASSUMPTIONS,
                pre=pre,
                post=post,
            )
        return AttributionReport(
            path=path,
            status="touched_metadata_same_bytes",
            answer_kind="conditional",
            reason="mtime_ns/ctime_ns changed while size/digest remained equal",
            assumptions=_DEFAULT_ATTRIBUTION_ASSUMPTIONS,
            pre=pre,
            post=post,
        )

    return AttributionReport(
        path=path,
        status="post_missing",
        answer_kind="unknown",
        reason="output not present at finish",
        assumptions=(),
        pre=pre,
        post=post,
    )


# ---------------------------------------------------------------------------
# InFlight & StepReceipt
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class _TrackedInstance:
    port_name: str
    rendered: Path
    bindings: dict[str, Any]
    pre: PreSnapshot
    ending_tag: str | None = None
    ending_expr: PathExpr[Any, Any, Any] | None = None
    variant_pre: dict[str, PreSnapshot] = field(default_factory=dict)
    allow_noop: bool = False


class InFlight:
    """Active step execution handle; yields `StepReceipt` only via `finish()`."""

    __slots__ = (
        "_attempt_id",
        "_bound_ports",
        "_checks",
        "_env",
        "_fs",
        "_hash_contents",
        "_instances",
        "_open",
        "_scan_temps",
        "_scan_unlisted",
        "_state",
        "_strict_attribution",
        "_temps",
        "spec",
    )

    def __init__(
        self,
        spec: StepSpec,
        env: Mapping[str, Any],
        open_names: frozenset[str],
        bound_ports: dict[str, PathExpr[Any, Any, Any]],
        checks: dict[_At, InFlightCheck],
        instances: dict[_At, _TrackedInstance],
        *,
        attempt_id: int,
        state: _AttemptState,
        fs: Any,
        strict_attribution: bool,
        hash_contents: bool,
        scan_temps: bool,
        scan_unlisted: bool,
    ) -> None:
        self.spec = spec
        self._env = dict(env)
        self._open = open_names
        self._bound_ports = bound_ports
        self._checks = checks
        self._instances = instances
        self._attempt_id = attempt_id
        self._state = state
        self._fs = fs
        self._strict_attribution = strict_attribution
        self._hash_contents = hash_contents
        self._scan_temps = scan_temps
        self._scan_unlisted = scan_unlisted
        self._temps: dict[_At, TempHandle] = {}

    @property
    def attempt_id(self) -> int:
        return self._attempt_id

    @property
    def status(self) -> Literal["active", "finished", "aborted"]:
        return self._state.status

    @property
    def open(self) -> frozenset[str]:
        return self._open

    def _require_active(self) -> None:
        if self._state.status == "aborted":
            raise AbortedStepError(
                f"step attempt {self._attempt_id} aborted ({self._state.abort_reason})"
            )
        if self._state.status == "finished":
            raise LifecycleError(
                f"step attempt {self._attempt_id} already finished and sealed"
            )

    def _key_for(self, port: PortSpec, bindings: Mapping[str, Any]) -> _At:
        name = self.spec.name_of(port)
        mine = port.param_names & self._open
        if extra := bindings.keys() - mine:
            raise TypeError(f"{name}: unexpected open parameter(s) {sorted(extra)}")
        if missing := mine - bindings.keys():
            raise MissingBindingError(set(missing))
        rendered = self._bound_ports[name].render(bindings)
        return name, rendered

    def __getitem__(self, port: FixedPort | BranchingPort) -> InFlightCheck:
        self._require_active()
        name = self.spec.name_of(port)
        if isinstance(port, (OpenPort, TempPort)):
            raise TypeError(f"{name}: use at() for OpenPort or begin_temp() for TempPort")
        if port.param_names & self._open:
            raise TypeError(f"{name} has open parameters: use at()")
        rendered = self._bound_ports[name].render()
        return self._checks[(name, rendered)]

    def at(self, port: OpenPort | BranchingPort, /, **open: Any) -> InFlightCheck:
        """Check `port`'s preconditions at one dynamic binding and register it."""
        self._require_active()
        name = self.spec.name_of(port)
        if isinstance(port, TempPort):
            raise TypeError(f"{name}: use begin_temp() for TempPort")
        if not open:
            raise TypeError(f"{name}: at() requires at least one open parameter binding")
        key = self._key_for(port, open)
        if key in self._checks:
            raise FileExistsError(f"{name}: attempt {self._attempt_id} already checked {key[1]}")
        bound = self._bound_ports[name]
        ev = bound.checked(open, fs=self._fs)
        pre = _capture_snapshot(ev.path, fs=self._fs, hash_contents=self._hash_contents)
        tok = InFlightCheck(
            ev.path,
            ev.atoms,
            ev.bases,
            attempt_id=self._attempt_id,
            port_name=name,
            fs=self._fs,
            _state_ref=self._state,
        )
        vpre: dict[str, PreSnapshot] = {}
        if isinstance(port, BranchingPort):
            for tag, vexpr in port.variant_paths.items():
                vp = Path(vexpr.bind(self._env).render(open))
                vpre[tag] = _capture_snapshot(vp, fs=self._fs, hash_contents=self._hash_contents)
        self._checks[key] = tok
        self._instances[key] = _TrackedInstance(
            port_name=name,
            rendered=ev.path,
            bindings=dict(open),
            pre=pre,
            variant_pre=vpre,
        )
        return tok

    def begin_temp(self, port: TempPort, /, **open: Any) -> TempHandle:
        """Register one transient scratch file that MUST be Absent at `finish()`."""
        self._require_active()
        name = self.spec.name_of(port)
        if not isinstance(port, TempPort):
            raise TypeError(f"{name}: begin_temp() requires a TempPort")
        key = self._key_for(port, open)
        if key in self._temps:
            raise FileExistsError(f"{name}: temp {key[1]} already registered")
        path = Path(key[1])
        pre = _capture_snapshot(path, fs=self._fs, hash_contents=self._hash_contents)
        handle = TempHandle(path, name, self._attempt_id, pre, self._state)
        self._temps[key] = handle
        return handle

    def resolve(
        self,
        port: BranchingPort,
        tag: str,
        /,
        *,
        allow_noop: bool = False,
        **open: Any,
    ) -> None:
        """Commit which branch ending `port` took (checked at `finish()`)."""
        self._require_active()
        name = self.spec.name_of(port)
        if not isinstance(port, BranchingPort):
            raise InvalidEndingError(f"{name}: resolve() requires a BranchingPort")
        if tag not in port.endings:
            raise InvalidEndingError(
                f"{name}: unknown ending tag {tag!r}; expected one of {sorted(port.endings)}"
            )
        key = self._key_for(port, open)
        if key not in self._instances:
            raise KeyError(f"{name} at {open}: call at() before resolve()")
        inst = self._instances[key]
        inst.ending_tag = tag
        inst.ending_expr = port.endings[tag]
        inst.allow_noop = allow_noop

    def _glob_unlisted(self, port: PortSpec) -> UnlistedReport:
        name = self.spec.name_of(port)
        bound = self._bound_ports[name]
        if not bound.param_names:
            if isinstance(port, TempPort):
                p = Path(bound.render())
                snap = _capture_snapshot(p, fs=self._fs, hash_contents=False)
                found = (p,) if snap.lstat_exists else ()
                return UnlistedReport(
                    port_name=name,
                    scanned=True,
                    found=found,
                    answer_kind="conditional" if not snap.indeterminate else "unknown",
                    assumptions=_LISTING_ASSUMPTIONS if not snap.indeterminate else (),
                    reason=f"checked fixed temp port ({len(found)} present)",
                )
            return UnlistedReport(
                port_name=name,
                scanned=False,
                found=(),
                answer_kind="witnessed",
                assumptions=("point_in_time_check",),
                reason="fixed port has no open parameters",
            )
        if isinstance(port, TempPort):
            mine = {h.path for (n, _), h in self._temps.items() if n == name}
            found = sorted(Path(m.path) for m in bound.glob(fs=self._fs))
            return UnlistedReport(
                port_name=name,
                scanned=True,
                found=tuple(found),
                answer_kind="conditional",
                assumptions=_LISTING_ASSUMPTIONS,
                reason=f"scanned temp port ({len(found)} present, {len(mine)} registered)",
            )
        mine = {inst.rendered for (n, _), inst in self._instances.items() if n == name}
        found_paths = {Path(m.path) for m in bound.glob(fs=self._fs)}
        if isinstance(port, BranchingPort):
            for vexpr in port.variant_paths.values():
                vbound = vexpr.bind(self._env)
                vdefaults = {
                    n: p.default
                    for n, p in vbound.params.items()
                    if p.has_default and n not in self._open
                }
                if vdefaults:
                    vbound = vbound.bind(vdefaults)
                for m in vbound.glob(fs=self._fs):
                    found_paths.add(Path(m.path))
        extras = sorted(found_paths - mine)
        return UnlistedReport(
            port_name=name,
            scanned=True,
            found=tuple(extras),
            answer_kind="conditional",
            assumptions=_LISTING_ASSUMPTIONS,
            reason=f"glob scan found {len(extras)} unlisted path(s)",
        )

    def unlisted(self, port: PortSpec, /) -> UnlistedReport:
        """Explicitly scan for unlisted files or leftover temps matching `port`."""
        self._require_active()
        return self._glob_unlisted(port)

    def abort(self, reason: str = "aborted") -> None:
        """Irrevocably abort this attempt and revoke all in-flight handles."""
        if self._state.status == "finished":
            raise LifecycleError(f"attempt {self._attempt_id} already finished")
        self._state.status = "aborted"
        self._state.abort_reason = reason

    def _fail_and_abort(self, exc: BaseException) -> NoReturn:
        self._state.status = "aborted"
        self._state.abort_reason = f"{type(exc).__name__}: {exc}"
        raise exc

    def finish(self) -> StepReceipt:
        """Verify all ports, endings, write attributions, and temp cleanups.

        Transitions atomically to sealed `StepReceipt`, or aborts on first error
        so no partial receipt or active in-flight check ever escapes.
        """
        self._require_active()

        # 1. Every branching port instance must have an explicit ending (no quiet None!).
        for key, inst in self._instances.items():
            port = self.spec.ports[inst.port_name]
            if isinstance(port, BranchingPort) and inst.ending_tag is None:
                self._fail_and_abort(
                    MissingEndingError(
                        f"port {inst.port_name!r} at {inst.rendered} has no resolved ending "
                        f"(expected one of {sorted(port.endings)})"
                    )
                )

        # 2. Check every tracked port instance & compute attribution + invalidations.
        fixed_receipts: dict[str, ExitReceipt] = {}
        open_receipts: dict[str, list[tuple[dict[str, Any], ExitReceipt]]] = {}
        branch_outcomes: dict[str, list[tuple[dict[str, Any], BranchOutcome]]] = {}
        desc_invalidations: list[DescendantInvalidation] = []
        attributions: dict[str, list[AttributionReport]] = {}

        try:
            for key, inst in self._instances.items():
                port = self.spec.ports[inst.port_name]
                if isinstance(port, BranchingPort):
                    assert inst.ending_tag is not None and inst.ending_expr is not None
                    tag = inst.ending_tag
                    ending_expr = inst.ending_expr
                    bound_ending = ending_expr.bind(self._env)
                    conf = bound_ending.confirmed(inst.bindings, fs=self._fs)
                    target_path = conf.path
                    pre = inst.variant_pre.get(tag, inst.pre)
                    post = _capture_snapshot(
                        target_path, fs=self._fs, hash_contents=self._hash_contents
                    )
                    _, e_ens = _phase_atoms(ending_expr)
                    is_absent = "absent" in e_ens
                    expect_mat = not is_absent and (
                        "exists" in e_ens
                        and (port.effects.may_create or port.effects.may_write)
                    )
                    attr = _evaluate_attribution(
                        target_path,
                        pre,
                        post,
                        expect_materialized=expect_mat,
                        expect_absent=is_absent,
                        strict_attribution=self._strict_attribution,
                        allow_noop=inst.allow_noop,
                    )
                    attributions.setdefault(inst.port_name, []).append(attr)

                    # Variant-path mutual exclusion: unselected variant paths must be Absent!
                    cleared_primary: Confirmed | None = None
                    if port.variant_paths:
                        from .._expr import P

                        if tag in port.variant_paths:
                            # Primary base path must now be Absent (no stale parquet on JSON fallback!)
                            cleared_primary = (
                                P(inst.rendered).ensures(Absent).confirmed(fs=self._fs)
                            )
                        else:
                            for vtag, vexpr in port.variant_paths.items():
                                vp = vexpr.bind(self._env).render(inst.bindings)
                                P(vp).ensures(Absent).confirmed(fs=self._fs)

                    local_invs: list[DescendantInvalidation] = []
                    if is_absent and port.effects.affects_descendants:
                        inv = DescendantInvalidation(
                            dir_path=target_path,
                            port_name=inst.port_name,
                            reason=(
                                f"port {inst.port_name!r} ended {tag!r} (Absent) on a "
                                "directory or non-File-restricted path"
                            ),
                        )
                        local_invs.append(inv)
                        desc_invalidations.append(inv)

                    receipt = ExitReceipt(
                        target_path,
                        conf.atoms,
                        attempt_id=self._attempt_id,
                        port_name=inst.port_name,
                        bases=conf.bases,
                        fs=conf.fs,
                        attribution=attr,
                        _confirmed=conf,
                    )
                    outcome: BranchOutcome
                    if tag == "made":
                        outcome = MadeOutcome(
                            tag="made",
                            receipt=receipt,
                            descendant_invalidations=tuple(local_invs),
                        )
                    elif tag == "gone":
                        outcome = GoneOutcome(
                            tag="gone",
                            receipt=receipt,
                            descendant_invalidations=tuple(local_invs),
                        )
                    elif tag == "fallback":
                        outcome = FallbackOutcome(
                            tag="fallback",
                            receipt=receipt,
                            descendant_invalidations=tuple(local_invs),
                            cleared_primary=cleared_primary,
                        )
                    else:
                        outcome = BranchOutcome(
                            tag=tag,
                            receipt=receipt,
                            descendant_invalidations=tuple(local_invs),
                        )
                    branch_outcomes.setdefault(inst.port_name, []).append(
                        (dict(inst.bindings), outcome)
                    )
                elif isinstance(port, (FixedPort, OpenPort)):
                    conf = port.base.bind(self._env).confirmed(inst.bindings, fs=self._fs)
                    post = _capture_snapshot(
                        conf.path, fs=self._fs, hash_contents=self._hash_contents
                    )
                    _, ens = _phase_atoms(port.base)
                    is_absent = "absent" in ens
                    attr = _evaluate_attribution(
                        conf.path,
                        inst.pre,
                        post,
                        expect_materialized=port.expect_materialized,
                        expect_absent=is_absent,
                        strict_attribution=self._strict_attribution,
                        allow_noop=inst.allow_noop,
                    )
                    attributions.setdefault(inst.port_name, []).append(attr)
                    receipt = ExitReceipt(
                        conf.path,
                        conf.atoms,
                        attempt_id=self._attempt_id,
                        port_name=inst.port_name,
                        bases=conf.bases,
                        fs=conf.fs,
                        attribution=attr,
                        _confirmed=conf,
                    )
                    if isinstance(port, FixedPort):
                        fixed_receipts[inst.port_name] = receipt
                    else:
                        open_receipts.setdefault(inst.port_name, []).append(
                            (dict(inst.bindings), receipt)
                        )

            # 3. Verify every registered TempHandle is Absent at finish.
            temp_cleanups: list[TempCleanupReceipt] = []
            for key, handle in self._temps.items():
                port = self.spec.ports[handle.port_name]
                post = _capture_snapshot(
                    handle.path, fs=self._fs, hash_contents=False
                )
                if post.lstat_exists:
                    raise UncleanTempError(
                        f"temp port {handle.port_name!r}: {handle.path} still exists at finish"
                    )
                if post.indeterminate:
                    raise IndeterminateError(
                        str(handle.path),
                        Absent,
                        f"temp port {handle.port_name!r}: cannot confirm {handle.path} absent",
                    )
                conf = Confirmed(handle.path, frozenset({"absent"}), fs=self._fs)
                attr = _evaluate_attribution(
                    handle.path,
                    handle._pre,
                    post,
                    expect_materialized=False,
                    expect_absent=True,
                    strict_attribution=self._strict_attribution,
                    allow_noop=False,
                )
                temp_cleanups.append(
                    TempCleanupReceipt(
                        port_name=handle.port_name,
                        path=handle.path,
                        bindings={},
                        attribution=attr,
                        confirmed=conf,
                    )
                )

            # 4. Optional closed-listing scans for temps & unlisted outputs.
            temp_scan_reports: dict[str, UnlistedReport] = {}
            unlisted_reports: dict[str, UnlistedReport] = {}
            for name, port in self.spec.ports.items():
                if isinstance(port, TempPort):
                    if self._scan_temps:
                        rep = self._glob_unlisted(port)
                        temp_scan_reports[name] = rep
                        if rep.found:
                            raise UncleanTempError(
                                f"temp port {name!r}: orphan temp file(s) left on disk: "
                                f"{[str(p) for p in rep.found]}"
                            )
                    else:
                        temp_scan_reports[name] = UnlistedReport(
                            port_name=name,
                            scanned=False,
                            found=(),
                            answer_kind="unknown",
                            assumptions=(),
                            reason="scan_temps=False (unregistered orphan temps not checked)",
                        )
                elif self._scan_unlisted and (
                    isinstance(port, OpenPort) or (port.param_names & self._open)
                ):
                    unlisted_reports[name] = self._glob_unlisted(port)
        except BaseException as exc:
            self._fail_and_abort(exc)

        self._state.status = "finished"
        return StepReceipt(
            spec=self.spec,
            attempt_id=self._attempt_id,
            fixed_receipts=fixed_receipts,
            open_receipts=open_receipts,
            branch_outcomes=branch_outcomes,
            temps_cleaned=tuple(temp_cleanups),
            temp_scan_reports=temp_scan_reports,
            unlisted_reports=unlisted_reports,
            descendant_invalidations=tuple(desc_invalidations),
            attributions={k: tuple(v) for k, v in attributions.items()},
        )

    def __enter__(self) -> InFlight:
        self._require_active()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._state.status == "active":
            if exc is not None:
                self.abort(f"{type(exc).__name__}: {exc}")
            else:
                self.abort("exited context manager without calling finish()")


class StepReceipt:
    """Immutable, sealed receipt produced ONLY by a successful `InFlight.finish()`."""

    __slots__ = (
        "_attempt_id",
        "_attributions",
        "_branch_outcomes",
        "_descendant_invalidations",
        "_fixed",
        "_open",
        "_temp_scan_reports",
        "_temps_cleaned",
        "_unlisted_reports",
        "spec",
    )

    def __init__(
        self,
        *,
        spec: StepSpec,
        attempt_id: int,
        fixed_receipts: Mapping[str, ExitReceipt],
        open_receipts: Mapping[str, list[tuple[dict[str, Any], ExitReceipt]]],
        branch_outcomes: Mapping[str, list[tuple[dict[str, Any], BranchOutcome]]],
        temps_cleaned: tuple[TempCleanupReceipt, ...],
        temp_scan_reports: Mapping[str, UnlistedReport],
        unlisted_reports: Mapping[str, UnlistedReport],
        descendant_invalidations: tuple[DescendantInvalidation, ...],
        attributions: Mapping[str, tuple[AttributionReport, ...]],
    ) -> None:
        self.spec = spec
        self._attempt_id = attempt_id
        self._fixed = dict(fixed_receipts)
        self._open = {k: tuple(v) for k, v in open_receipts.items()}
        self._branch_outcomes = {k: tuple(v) for k, v in branch_outcomes.items()}
        self._temps_cleaned = temps_cleaned
        self._temp_scan_reports = dict(temp_scan_reports)
        self._unlisted_reports = dict(unlisted_reports)
        self._descendant_invalidations = descendant_invalidations
        self._attributions = dict(attributions)

    @property
    def attempt_id(self) -> int:
        return self._attempt_id

    @property
    def temps_cleaned(self) -> tuple[TempCleanupReceipt, ...]:
        return self._temps_cleaned

    @property
    def temp_scan_reports(self) -> Mapping[str, UnlistedReport]:
        return dict(self._temp_scan_reports)

    @property
    def unlisted_reports(self) -> Mapping[str, UnlistedReport]:
        return dict(self._unlisted_reports)

    @property
    def descendant_invalidations(self) -> tuple[DescendantInvalidation, ...]:
        return self._descendant_invalidations

    @property
    def attributions(self) -> Mapping[str, tuple[AttributionReport, ...]]:
        return dict(self._attributions)

    def __getitem__(self, port: FixedPort) -> ExitReceipt:
        name = self.spec.name_of(port)
        if not isinstance(port, FixedPort):
            raise TypeError(f"{name}: use outcome()/outcomes() for branching or all() for open ports")
        return self._fixed[name]

    def all(self, port: OpenPort) -> tuple[tuple[dict[str, Any], ExitReceipt], ...]:
        name = self.spec.name_of(port)
        if not isinstance(port, OpenPort):
            raise TypeError(f"{name}: all() requires an OpenPort")
        return self._open.get(name, ())

    def outcome(self, port: BranchingPort) -> BranchOutcome:
        name = self.spec.name_of(port)
        if not isinstance(port, BranchingPort):
            raise TypeError(f"{name}: outcome() requires a BranchingPort")
        items = self._branch_outcomes.get(name, ())
        if len(items) != 1:
            raise KeyError(
                f"{name}: expected 1 branching outcome, found {len(items)} (use outcomes() for open ports)"
            )
        return items[0][1]

    def outcomes(self, port: BranchingPort) -> tuple[tuple[dict[str, Any], BranchOutcome], ...]:
        name = self.spec.name_of(port)
        if not isinstance(port, BranchingPort):
            raise TypeError(f"{name}: outcomes() requires a BranchingPort")
        return self._branch_outcomes.get(name, ())

    def may_invalidate_descendant(self, target: Path) -> tuple[AnswerKind, bool, tuple[str, ...]]:
        """Check whether an Absent optional directory / non-File ending covers `target`.

        Returns ``(answer_kind, affected, assumptions)``.
        """
        for inv in self._descendant_invalidations:
            if _is_lexically_at_or_below(target, inv.dir_path):
                return (
                    "conditional",
                    True,
                    ("declared_effects", "lexical_identity"),
                )
        return (
            "conditional",
            False,
            ("closed_world", "declared_effects", "lexical_identity"),
        )

    def __iter__(self) -> Iterator[str]:
        return iter(self.spec.ports)

    def __repr__(self) -> str:
        return (
            f"StepReceipt(attempt={self._attempt_id}, fixed={list(self._fixed)}, "
            f"open={list(self._open)}, branches={list(self._branch_outcomes)}, "
            f"temps_cleaned={len(self._temps_cleaned)}, "
            f"desc_invalidations={len(self._descendant_invalidations)})"
        )


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def begin_step(
    spec: StepSpec,
    env: Mapping[str, Any],
    *,
    open: Iterable[str] = (),
    fs: Any = None,
    strict_attribution: bool = True,
    hash_contents: bool = True,
    scan_temps: bool = True,
    scan_unlisted: bool = False,
) -> InFlight:
    """Check all fixed/non-open ports and capture pre-write snapshots.

    On any entry check failure, no `InFlight` handle is returned.
    """
    open_names = frozenset(open)
    if unknown := open_names - spec.param_names:
        raise ValueError(f"open: {spec!r} has no parameter(s) {sorted(unknown)}")
    if early := open_names & env.keys():
        raise ValueError(f"{sorted(early)} are open: bind them dynamically in the body")

    attempt_id = _alloc_attempt_id()
    state = _AttemptState()
    bound_ports: dict[str, PathExpr[Any, Any, Any]] = {}
    checks: dict[_At, InFlightCheck] = {}
    instances: dict[_At, _TrackedInstance] = {}

    for name, port in spec.ports.items():
        bound = port._bind(env, open_names)
        if left := bound.param_names - open_names:
            raise MissingBindingError(set(left))
        bound_ports[name] = bound
        if isinstance(port, TempPort):
            continue
        if isinstance(port, OpenPort):
            if not (bound.param_names & open_names):
                raise ValueError(
                    f"OpenPort {name!r} has no remaining open parameters; use FixedPort"
                )
            continue
        if bound.param_names & open_names:
            if isinstance(port, FixedPort):
                raise ValueError(
                    f"FixedPort {name!r} references open parameter(s) "
                    f"{sorted(bound.param_names & open_names)}; use OpenPort"
                )
            # Open BranchingPort: checked via at() during body.
            continue

        ev = bound.checked(fs=fs)
        pre = _capture_snapshot(ev.path, fs=fs, hash_contents=hash_contents)
        key = (name, str(ev.path))
        checks[key] = InFlightCheck(
            ev.path,
            ev.atoms,
            ev.bases,
            attempt_id=attempt_id,
            port_name=name,
            fs=fs,
            _state_ref=state,
        )
        vpre: dict[str, PreSnapshot] = {}
        if isinstance(port, BranchingPort):
            for tag, vexpr in port.variant_paths.items():
                vp = Path(vexpr.bind(env).render())
                vpre[tag] = _capture_snapshot(vp, fs=fs, hash_contents=hash_contents)
        instances[key] = _TrackedInstance(
            port_name=name,
            rendered=ev.path,
            bindings={},
            pre=pre,
            variant_pre=vpre,
        )

    return InFlight(
        spec,
        env,
        open_names,
        bound_ports,
        checks,
        instances,
        attempt_id=attempt_id,
        state=state,
        fs=fs,
        strict_attribution=strict_attribution,
        hash_contents=hash_contents,
        scan_temps=scan_temps,
        scan_unlisted=scan_unlisted,
    )

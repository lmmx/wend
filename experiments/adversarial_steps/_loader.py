"""Load the frozen baseline ``target_data_steps.py`` without touching ``src/wend/``.

``target_data_steps.py`` is kept byte-identical to
``origin/claude/data-steps-model@7cbd42d8:src/wend/_experimental/data_steps.py``
so diffs stay clean. This loader rewrites only its relative imports at load
time, binding them to the repository's ``wend`` package.
"""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path
from typing import Any


HERE = Path(__file__).resolve().parent
TARGET_PATH = HERE / "target_data_steps.py"


def load_data_steps(
    source: str | None = None,
    *,
    module_name: str = "_wend_target_data_steps",
) -> types.ModuleType:
    """Load ``target_data_steps.py`` (or mutated ``source``) as a fresh module."""
    code = TARGET_PATH.read_text(encoding="utf-8") if source is None else source
    code = code.replace(
        "from ..", "from wend."
    ).replace(
        "from .runs import", "from wend._experimental.runs import"
    )
    mod = types.ModuleType(module_name)
    mod.__file__ = str(TARGET_PATH)
    mod.__package__ = "experiments.adversarial_steps"
    sys.modules[module_name] = mod
    exec(compile(code, str(TARGET_PATH), "exec"), mod.__dict__)
    return mod


def load_ref_model(
    source: str | None = None,
    *,
    module_name: str = "_wend_ref_model",
) -> types.ModuleType:
    """Load ``ref_model.py`` (or mutated ``source``) as a fresh module."""
    path = HERE / "ref_model.py"
    code = path.read_text(encoding="utf-8") if source is None else source
    mod = types.ModuleType(module_name)
    mod.__file__ = str(path)
    spec = importlib.util.spec_from_loader(module_name, loader=None)
    mod.__spec__ = spec
    sys.modules[module_name] = mod
    exec(compile(code, str(path), "exec"), mod.__dict__)
    return mod


def load_patched_data_steps(
    patches: list[tuple[str, str]],
    *,
    module_name: str = "_wend_patched_data_steps",
) -> types.ModuleType:
    """Apply exact substring patches to ``target_data_steps.py`` and load."""
    code = TARGET_PATH.read_text(encoding="utf-8")
    for old, new in patches:
        count = code.count(old)
        if count != 1:
            raise ValueError(f"Expected 1 occurrence of patch target, found {count}: {old!r}")
        code = code.replace(old, new, 1)
    return load_data_steps(code, module_name=module_name)


def default_ds() -> Any:
    """Cached default module instance."""
    mod = sys.modules.get("_wend_target_data_steps")
    if mod is None:
        mod = load_data_steps()
    return mod


def load_successor_m2(
    source: str | None = None,
    *,
    module_name: str = "_wend_successor_m2",
    rev: str = "972a4089",
) -> types.ModuleType:
    """Load converged M2 ``successor.py`` (or mutated ``source``).

    Uses ``src/wend/_experimental/successor.py`` when it already carries the M2
    ``Doubt.by_port`` surface and scoped ``Whole.port`` (post-merge); otherwise
    reads ``rev`` via ``git show`` so this branch stays strictly scoped to
    ``experiments/adversarial_steps/``.
    """
    import subprocess

    live_path = HERE.parent.parent / "src" / "wend" / "_experimental" / "successor.py"
    live_text = live_path.read_text(encoding="utf-8") if live_path.exists() else ""
    if source is not None:
        code = source
        origin = str(live_path)
    elif "by_port: str" in live_text and "port: str | None = None" in live_text:
        code = live_text
        origin = str(live_path)
    else:
        code = subprocess.check_output(
            ["git", "show", f"{rev}:src/wend/_experimental/successor.py"], text=True
        )
        origin = f"{rev}:src/wend/_experimental/successor.py"
    code = code.replace("from ..", "from wend.").replace(
        "from .runs import", "from wend._experimental.runs import"
    )
    mod = types.ModuleType(module_name)
    mod.__file__ = origin
    mod.__package__ = "wend._experimental"
    sys.modules[module_name] = mod
    exec(compile(code, origin, "exec"), mod.__dict__)
    return mod


def successor_m2_source(rev: str = "972a4089") -> str:
    """Return raw source text of converged M2 ``successor.py``."""
    import subprocess

    live_path = HERE.parent.parent / "src" / "wend" / "_experimental" / "successor.py"
    live_text = live_path.read_text(encoding="utf-8") if live_path.exists() else ""
    if "by_port: str" in live_text and "port: str | None = None" in live_text:
        return live_text
    return subprocess.check_output(
        ["git", "show", f"{rev}:src/wend/_experimental/successor.py"], text=True
    )


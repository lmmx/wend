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

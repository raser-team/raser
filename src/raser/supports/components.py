"""Load JSON definitions from the active component search path, and the
components that are Python files, as the g4setups."""

from __future__ import annotations

import copy
import hashlib
import json
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from types import ModuleType
from typing import Any

from raser.supports.paths import component_file_path
from raser.supports.paths import component_path
from raser.supports.paths import component_roots


_EXPERIMENT = ContextVar[Path | None]("component_directory", default=None)


@contextmanager
def component_directory(root: Path):
    """Resolve explicit paths for a config and its nested readers in its experiment."""
    token = _EXPERIMENT.set(Path(root).absolute())
    try:
        yield
    finally:
        _EXPERIMENT.reset(token)


def _read_json(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as stream:
        value = json.load(stream)
    if not isinstance(value, dict):
        raise TypeError(f"Component definition must be a JSON object: {path}")
    return value


def _explicit(selector: str | Path) -> bool:
    """Whether `selector` is a path rather than a name."""
    candidate = Path(selector)
    return bool(
        hasattr(selector, "__fspath__")
        or candidate.is_absolute()
        or (candidate.parts and candidate.parts[0] in {".", ".."})
        or candidate.suffix
    )


def config_path(selector: str | Path) -> Path:
    """An explicit file path, leaving the original selector in the run record."""
    root = _EXPERIMENT.get()
    path = Path(selector).expanduser()
    return root / path if root is not None else path


def _file(kind: str, selector: str | Path, suffix: str) -> Path:
    if _explicit(selector):
        return component_file_path(kind, config_path(selector), suffix)
    return component_path(kind, f"{selector}{suffix}")


def load_component(kind: str, selector: str | Path) -> tuple[Path, dict[str, Any]]:
    path = _file(kind, selector, ".json")
    return path, _read_json(path)


# A Python component is run once for a path and its content: (path, sha256) -> module.
_LOADED: dict[tuple[str, str], ModuleType] = {}


def load_python_component(kind: str, selector: str | Path) -> tuple[Path, ModuleType]:
    """The component of `kind` that is a Python file: <kind>/<selector>.py
    among the component roots, or the path given. It is loaded from its path
    under a name of its own and is not put into sys.modules, so two
    experiments' scripts of one name do not take each other's place."""
    path = _file(kind, selector, ".py")
    # The bytes are read once: what runs is what the digest is of, never a
    # cached bytecode of the file as it was before.
    source = path.read_bytes()
    digest = hashlib.sha256(source).hexdigest()
    key = (str(path.resolve()), digest)
    if key not in _LOADED:
        module = ModuleType(f"raser_{kind}_{digest[:16]}")
        module.__file__ = str(path)
        exec(compile(source, str(path), "exec"), module.__dict__)
        setattr(module, "SHA256", digest)
        _LOADED[key] = module
    return path, _LOADED[key]


def read_g4setup(selector: str | Path) -> dict[str, Any]:
    """The g4setup `selector` names, as run.json records it: the G4SETUP of
    <name>.py, with "file", the name or the path as it was given, and
    "sha256", of the file: a change of the script makes the runs that took
    it out of date even when G4SETUP stays. Its build() is not touched here;
    the deposits slice takes it when it runs. A g4setup that is a json file
    is refused: g4setups are scripts."""
    stale = None
    if _explicit(selector):
        if Path(selector).suffix == ".json":
            stale = config_path(selector)
    else:
        # the first root that has the g4setup decides, as for any component
        for root in component_roots():
            script, data = root / "g4setup" / f"{selector}.py", root / "g4setup" / f"{selector}.json"
            if data.is_file():
                stale = data  # alone, or left beside the script in the same root
                break
            if script.is_file():
                break
    if stale is not None:
        raise ValueError(
            f"{stale}: a g4setup is a script now; write it as {stale.with_suffix('.py').name} "
            "with its keys in G4SETUP"
        )
    path, module = load_python_component("g4setup", selector)
    return {**copy.deepcopy(module.G4SETUP), "file": str(selector), "sha256": module.SHA256}

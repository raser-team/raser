"""Gmsh meshes RASER makes itself, from the keys of the device that describe
them, and the check of what the generators write. The generator of <name>.msh,
the bare name a device's mesh.gmsh_mesh.file gives, is <name>.py beside the
device files of the library.

Nothing here knows where a mesh is kept, nor locks, nor node.json: the field
stage does. The generator reads only the keys it declares, so the inputs of a
mesh are those keys, its mesh.gmsh_mesh and the code that makes and checks it.
"""

import functools
import hashlib
import importlib
import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePath
from types import ModuleType

from raser.supports.paths import DEFAULT_COMPONENT_ROOT, optional_component_path

from . import validator


@dataclass(frozen=True)
class MeshGenerator:
    """A generator: the bare name of the file it makes, the device keys
    it reads, the version of what it writes, the dimension, unit and axes of
    the mesh, whether it lies in the lateral x-y plane, and the function that
    writes it, generate(geometry, gmsh_mesh, output_path)."""

    filename: str
    geometry_keys: tuple[str, ...]
    spec_version: int
    dimension: int
    unit: str
    axes: tuple[str, ...]
    plugin: bool
    generate: Callable[[dict, dict, Path], None]
    source: Path
    shared_sources: tuple[tuple[str, Path], ...] = ()

    @classmethod
    def of(cls, filename: str, module: ModuleType) -> "MeshGenerator":
        raw_shared = getattr(module, "shared_sources", ())
        shared = tuple((str(name), Path(path)) for name, path in raw_shared)
        return cls(
            filename=filename,
            geometry_keys=tuple(module.geometry_keys),
            spec_version=module.spec_version,
            dimension=module.dimension,
            unit=module.unit,
            axes=tuple(module.axes),
            plugin=module.plugin,
            generate=module.generate,
            source=Path(module.__file__ or ""),
            shared_sources=shared,
        )


@functools.cache
def _generator(filename: str) -> MeshGenerator | None:
    """The generator of <name>.msh, <name>.py beside the device files of the
    library; None without one. A script there that declares no geometry_keys
    is run by hand: it is no generator, and is not run to find that out."""
    name = filename.removesuffix(".msh")
    if name in (filename, "") or PurePath(name).name != name:
        return None
    script = optional_component_path(
        "device", f"{name}.py", roots=[DEFAULT_COMPONENT_ROOT]
    )
    if script is None or not re.search(
        r"^geometry_keys\b", script.read_text(encoding="utf-8"), re.MULTILINE
    ):
        return None
    return MeshGenerator.of(
        filename, importlib.import_module(f"raser.components.device.{name}")
    )


def is_registered(filename) -> bool:
    return _generator(str(filename)) is not None


def registered_generator(filename) -> MeshGenerator:
    generator = _generator(str(filename))
    if generator is None:
        raise KeyError(f"{filename}: no Gmsh mesh generator of this name")
    return generator


def project_geometry(generator: MeshGenerator, device_dict) -> dict:
    """The keys of `device_dict` the generator reads, and no other."""
    missing = [key for key in generator.geometry_keys if key not in device_dict]
    if missing:
        raise KeyError(
            f"the mesh {generator.filename} is made from {', '.join(missing)}, which the device does not give"
        )
    return {
        key: json.loads(json.dumps(device_dict[key])) for key in generator.geometry_keys
    }


def _gmsh_mesh(device_dict) -> dict:
    return json.loads(json.dumps(device_dict["mesh"]["gmsh_mesh"]))


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def mesh_fingerprint_inputs(filename, device_dict) -> dict:
    """What the mesh `filename` of this device is made from: the inputs whose
    fingerprint names it. Its bias, flux and mode are not among them."""
    generator = registered_generator(filename)
    return {
        "spec_version": generator.spec_version,
        "generator": generator.filename,
        "code_hashes": {
            "generator": _digest(generator.source),
            "validator": _digest(Path(validator.__file__ or "")),
            **{name: _digest(path) for name, path in generator.shared_sources},
        },
        "dimension": generator.dimension,
        "unit": generator.unit,
        "axes": list(generator.axes),
        "plugin": generator.plugin,
        "geometry": project_geometry(generator, device_dict),
        "gmsh_mesh": _gmsh_mesh(device_dict),
    }


def generate_mesh(filename, device_dict, output_path) -> dict:
    """Write the mesh `filename` of this device into `output_path` and check
    it; ValueError when the check fails. Returns what validator.validate_msh
    returns, with "elapsed_s", the seconds the two took."""
    generator = registered_generator(filename)
    geometry = project_geometry(generator, device_dict)
    gmsh_mesh = _gmsh_mesh(device_dict)
    validator.validate_gmsh_groups(output_path, gmsh_mesh, generator.dimension)
    begun = time.perf_counter()
    generator.generate(geometry, gmsh_mesh, Path(output_path))
    summary = validator.validate_msh(output_path, gmsh_mesh, generator.dimension)
    return {**summary, "elapsed_s": time.perf_counter() - begun}

"""Source placement in world coordinates, independent of particle transport."""

import math
import sys
from collections.abc import Mapping

from raser.supports.components import load_component

SOURCE_PLACEMENT_KEYS = ("at", "towards")


def vector3(value, label):
    if not isinstance(value, (list, tuple)) or len(value) != 3 or any(
        type(c) not in (int, float) or not -sys.float_info.max <= c <= sys.float_info.max for c in value
    ):
        raise ValueError(f"{label} must be a point of three finite numbers in um")
    return [float(c) for c in value]


def source_points(setup):
    """The launch and aim points of the setup, or None for the default axis."""
    block = setup.get("source", {})
    if not isinstance(block, Mapping):
        raise ValueError("the g4setup source must be an object")
    if "angle" in block:
        raise ValueError(
            "source.angle has been removed: omit it for the default axis or "
            "give source.at and source.towards as world coordinates in um"
        )
    if not block.keys() & set(SOURCE_PLACEMENT_KEYS) and (
        setup.get("geant4_model") != "gdml_import" or "along_beam" in setup
    ):
        return None
    if not all(key in block for key in SOURCE_PLACEMENT_KEYS):
        raise ValueError("give both source.at and source.towards as world coordinates in um")
    at, towards = (vector3(block[key], f"source.{key}") for key in SOURCE_PLACEMENT_KEYS)
    distance = math.dist(at, towards)
    if distance == 0 or not math.isfinite(distance):
        raise ValueError("source.at and source.towards must define a finite nonzero direction")
    return at, towards


def axis_and_plane(at, towards):
    """The source's unit +z, +x and +y axes in the world."""
    distance = math.dist(at, towards)
    axis = [(b - a) / distance for a, b in zip(at, towards)]
    helper = 0 if abs(axis[0]) < 0.9 else 1
    first = [float(i == helper) - axis[helper] * c for i, c in enumerate(axis)]
    norm = math.hypot(*first)
    first = [c / norm for c in first]
    x, y, z = axis
    a, b, c = first
    return axis, first, [y * c - z * b, z * a - x * c, x * b - y * a]


def source_of(g4setup: dict) -> dict:
    """The source the g4setup names: the file of its source component, whose
    keys the source block of the g4setup replaces except for name and world
    placement."""
    source_points(g4setup)
    block = g4setup.get("source", {})
    if "name" not in block:
        raise ValueError(
            f"the g4setup {g4setup.get('name')!r} has no source.name: it names the source component"
        )
    keys = {
        key: value
        for key, value in block.items()
        if key not in ("name", *SOURCE_PLACEMENT_KEYS)
    }
    return {**load_component("source", block["name"])[1], **keys}

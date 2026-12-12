"""The gradient of a quantity that is known between the ends of its mesh."""

import math

STEP = 1.0e-5  # cm, the distance the difference is taken over
# The least step the difference falls back to at the point itself: a step
# shorter than this divides rounding, not the quantity.
MIN_STEP = 1.0e-3 * STEP


class OutOfMeshError(ValueError):
    """A point that the mesh does not cover."""


def gradient(function, point, ranges, *, cell_gradient=None):
    """The gradient of `function` at `point`, per unit of its coordinates.

    `ranges` gives for every coordinate the two ends between which the
    function is known. The difference is taken over STEP centred on the
    point; where that would reach beyond an end of the range it stops at the
    end, which makes it one-sided there. The ends are those of the box of
    the mesh: a mesh that is not a box, or whose edge is not straight to the
    last bit, has no value just inside an end. Where one side of the
    difference has no value, NaN, the difference stops at the point, which
    makes it one-sided there too; a step shorter than MIN_STEP is not taken,
    the side stays NaN. A range without span raises `ValueError`, and a point
    outside the ranges raises `OutOfMeshError`, so callers can distinguish it
    from a failed read inside the mesh.

    Every axis is checked before `function` is called at all: a function
    that is only known inside the mesh would otherwise raise its own error
    for a point that another axis already puts outside it.
    """
    point = list(map(float, point))
    ranges = tuple(ranges)
    if len(ranges) != len(point):
        raise ValueError(f"point has {len(point)} coordinates, ranges has {len(ranges)}")
    for axis, (low, high) in enumerate(ranges):
        if not low < high:
            raise ValueError(
                f"the mesh has no span along axis {axis}: {low} to {high}"
            )
        value = point[axis]
        if not math.isfinite(value):
            raise OutOfMeshError(
                f"{value} is outside the mesh, which runs from {low} to {high}"
            )
        if not low <= value <= high:
            tolerance = 1e-12 * max(high - low, abs(low), abs(high), 1e-12)
            if value < low - tolerance or value > high + tolerance:
                raise OutOfMeshError(
                    f"{value} is outside the mesh, which runs from {low} to {high}"
                )
            point[axis] = low if value < low else high
    interior = cell_gradient(*point, half_step=STEP / 2) if cell_gradient is not None else None
    if interior is not None and None not in interior:
        return interior

    components = []
    for axis, (low, high) in enumerate(ranges):
        if interior is not None and interior[axis] is not None:
            components.append(interior[axis])
            continue
        below, above = point[axis] - STEP / 2, point[axis] + STEP / 2
        width = STEP
        if below < low or above > high:
            below, above = max(below, low), min(above, high)
            width = above - below
        original = point[axis]
        point[axis] = below
        below_value = float(function(*point))
        point[axis] = above
        above_value = float(function(*point))
        point[axis] = original
        if (
            math.isnan(below_value)
            and not math.isnan(above_value)
            and above - point[axis] >= MIN_STEP
        ):
            below_value, width = float(function(*point)), above - point[axis]
        elif (
            math.isnan(above_value)
            and not math.isnan(below_value)
            and point[axis] - below >= MIN_STEP
        ):
            above_value, width = float(function(*point)), point[axis] - below
        components.append((above_value - below_value) / width)
    return tuple(components)

"""The gradient of a quantity that is known between the ends of its mesh."""

import math

STEP = 1.0e-5  # cm, the distance the difference is taken over


def gradient(function, point, ranges):
    """The gradient of `function` at `point`, per unit of its coordinates.

    `ranges` gives for every coordinate the two ends between which the
    function is known. The difference is taken over STEP centred on the
    point; where that would reach beyond an end of the range it stops at the
    end, which makes it one-sided there. The ends are those of the box of
    the mesh: a mesh that is not a box, or whose edge is not straight to the
    last bit, has no value just inside an end. Where one side of the
    difference has no value, NaN, the difference stops at the point, which
    makes it one-sided there too. A point outside the ranges is an error.
    """
    point = [float(value) for value in point]
    components = []
    for axis, (low, high) in enumerate(ranges):
        if not low <= point[axis] <= high:
            raise ValueError(
                f"{point[axis]} is outside the mesh, which runs from {low} to {high}"
            )
        below, above = point[axis] - STEP / 2, point[axis] + STEP / 2
        width = STEP
        if below < low or above > high:
            below, above = max(below, low), min(above, high)
            width = above - below
        lower, upper = list(point), list(point)
        lower[axis], upper[axis] = below, above
        below_value, above_value = float(function(*lower)), float(function(*upper))
        if math.isnan(below_value) and not math.isnan(above_value) and above > point[axis]:
            below_value, width = float(function(*point)), above - point[axis]
        elif math.isnan(above_value) and not math.isnan(below_value) and below < point[axis]:
            above_value, width = float(function(*point)), point[axis] - below
        components.append((above_value - below_value) / width)
    return tuple(components)

"""Interpolation and potential-gradient calculations for Field data."""

from __future__ import annotations

from fractions import Fraction
from numbers import Integral
from typing import Any, Callable, Mapping, Sequence

import numpy as np
from scipy.interpolate import LinearNDInterpolator
from scipy.interpolate import RegularGridInterpolator
from scipy.interpolate import interp1d
from scipy.spatial import ConvexHull, Delaunay, cKDTree


def interpolate_1d(data: Mapping[str, Any]):
    return interp1d(data["points"], data["values"])


def interpolate_2d(data: Mapping[str, Any], *, triangles: Delaunay | None = None):
    points = (
        np.asarray(data["points"], dtype=np.float64) if triangles is None else triangles
    )
    values = np.asarray(data["values"], dtype=np.float64)
    # 只做一次 Delaunay 三角剖分；griddata 每次调用都会重建
    interpolator = LinearNDInterpolator(points, values)
    return lambda x, y: float(interpolator(x, y))


def _exact_squared_distance(start, end, point) -> Fraction:
    """Exact squared distance from `point` to the segment `start`-`end`."""
    a, b, p = (
        tuple(Fraction(float(value)) for value in node) for node in (start, end, point)
    )
    edge = tuple(finish - origin for origin, finish in zip(a, b))
    offset = tuple(coordinate - origin for coordinate, origin in zip(p, a))
    length = sum((component * component for component in edge), Fraction(0))
    along = sum((o * e for o, e in zip(offset, edge)), Fraction(0)) / length
    if along < 0:
        along = Fraction(0)
    elif along > 1:
        along = Fraction(1)
    return sum(((o - along * e) ** 2 for o, e in zip(offset, edge)), Fraction(0))


def interpolate_2d_on_hull(data: Mapping[str, Any]):
    """`interpolate_2d` that also reads a position rounded just off the hull.

    A node given in um and divided by 1e4 can round just outside the convex
    hull, where `LinearNDInterpolator` gives NaN. A finite position in no
    triangle and within 1e-12 of the mesh scale of the hull takes the linear
    value on the nearest hull edge, when every node of the triangle of each
    nearest edge is finite; every other position keeps the value of
    `interpolate_2d`, NaN included.
    """
    points = np.asarray(data["points"], dtype=np.float64)
    values = np.asarray(data["values"], dtype=np.float64)
    interpolator = LinearNDInterpolator(points, values)
    tri = interpolator.tri
    # each hull edge is the side of one triangle, opposite its missing neighbour
    simplex, opposite = np.nonzero(tri.neighbors == -1)
    corners = tri.simplices[simplex]
    rows = np.arange(len(simplex))
    a = corners[rows, (opposite + 1) % 3]
    b = corners[rows, (opposite + 2) % 3]
    finite = np.all(np.isfinite(values[corners]), axis=1)
    ab = points[b] - points[a]
    length2 = np.einsum("ij,ij->i", ab, ab)
    tolerance = 1e-12 * max(np.ptp(points, axis=0).max(), np.abs(points).max(), 1e-12)

    def at(x, y):
        value = float(interpolator(x, y))
        if not (np.isfinite(x) and np.isfinite(y)) or tri.find_simplex((x, y)) >= 0:
            return value
        # measure from the nearer end of each edge, so that an end is exact
        # and swapping the ends of an edge changes nothing
        from_a = np.array([x, y]) - points[a]
        from_b = np.array([x, y]) - points[b]
        s = np.clip(np.einsum("ij,ij->i", from_a, ab) / length2, 0.0, 1.0)
        u = np.clip(-np.einsum("ij,ij->i", from_b, ab) / length2, 0.0, 1.0)
        off_a = np.hypot(*(from_a - s[:, np.newaxis] * ab).T)
        off_b = np.hypot(*(from_b + u[:, np.newaxis] * ab).T)
        tied = np.minimum(off_a, off_b)
        distance = np.where(s < u, off_a, np.where(u < s, off_b, tied))
        valid = np.isfinite(distance)
        if not np.any(valid):
            return value
        min_dist = float(distance[valid].min())
        if min_dist > tolerance:
            return value
        nearest = [int(i) for i in np.flatnonzero(valid & (distance == min_dist))]
        if len(nearest) > 1:
            # the distances are equal only after float64 rounding: keep the
            # edges of the exactly smallest distance, in rational arithmetic
            squared = [
                _exact_squared_distance(points[a[i]], points[b[i]], (x, y))
                for i in nearest
            ]
            exact = min(squared)
            nearest = [i for i, d2 in zip(nearest, squared) if d2 == exact]
        if not finite[nearest].all():
            return value
        # equally near edges meet at a node; take the same one whatever their
        # order and whatever the node numbering
        edge = min(
            nearest,
            key=lambda i: tuple(sorted((tuple(points[a[i]]), tuple(points[b[i]])))),
        )
        va, vb, se, ue = values[a[edge]], values[b[edge]], s[edge], u[edge]
        if se < ue:
            mixed = (1.0 - se) * va + se * vb
        elif ue < se:
            mixed = ue * va + (1.0 - ue) * vb
        else:
            mixed = 0.5 * va + 0.5 * vb
        # rounding must not carry the value past either node
        return float(np.clip(mixed, min(va, vb), max(va, vb)))

    return at


class SimplexField:
    """Piecewise-constant negative gradient on a triangulated potential mesh."""

    def __init__(self, mesh: Delaunay, values: np.ndarray):
        self.mesh = mesh
        self.hull: np.ndarray | None = None
        vertices = values[mesh.simplices]
        self.field = np.einsum(
            "mi,mij->mj", vertices[:, -1:] - vertices[:, :-1], mesh.transform[:, :-1]
        )

    @staticmethod
    def _clip(offset, rate, low, high):
        # Intersect offset + rate * t >= 0 for every half-space.
        increasing = rate > 0
        decreasing = rate < 0
        if np.any((rate == 0) & (offset < 0)):
            return high, low
        low = max(low, np.max(-offset[increasing] / rate[increasing], initial=-np.inf))
        high = min(high, np.min(-offset[decreasing] / rate[decreasing], initial=np.inf))
        return float(low), float(high)

    def segments(self, start, end):
        """Yield (first fraction, last fraction, field) in path order, in mesh axes."""
        delta = end - start
        low, high = 0.0, 1.0
        if np.any(self.mesh.find_simplex([start, end], tol=1e-10) < 0):
            if self.hull is None:
                self.hull = ConvexHull(self.mesh.points).equations
            normals, offsets = self.hull[:, :-1], self.hull[:, -1]
            low, high = self._clip(
                -offsets - normals @ start, -normals @ delta, low, high
            )

        # Locate the cell containing the middle of each uncovered interval.
        # Its barycentric coordinates are affine in the segment fraction.
        pending: list[tuple[float, float, int | None]] = [(low, high, None)]
        while pending:
            low, high, resolved = pending.pop()
            if high - low <= 1e-12:
                continue
            if resolved is not None:
                yield low, high, self.field[resolved]
                continue
            middle = (low + high) / 2
            place = start + middle * delta
            cell = int(self.mesh.find_simplex(place, tol=1e-10))
            if cell < 0:
                raise ValueError(f"could not locate a potential cell at {place} cm")
            gradients = self.mesh.transform[cell, :-1]
            weights = gradients @ (place - self.mesh.transform[cell, -1])
            rates = gradients @ delta
            weights = np.append(weights, 1 - weights.sum())
            rates = np.append(rates, -rates.sum())
            # A midpoint on an edge or vertex may select a cell it only touches.
            # Clamp tiny negative barycentric roundoff at that midpoint to zero.
            first, last = self._clip(
                np.maximum(0.0, weights), rates, low - middle, high - middle
            )
            first, last = middle + first, middle + last
            if high - last > 1e-12:
                pending.append((last, high, None))
            if last - first > 1e-12:
                pending.append((first, last, cell))
            if first - low > 1e-12:
                pending.append((low, first, None))


def _interpolation_bins_3d(
    bins: Mapping[str, int] | None,
    axes: Sequence[str],
) -> tuple[int, int, int]:
    values = {"x": 30, "y": 30, "z": 30}
    if bins is not None:
        if not isinstance(bins, Mapping):
            raise ValueError("3D interpolation bins must be a mapping by axis name")
        unknown = set(bins) - set(values)
        if unknown:
            raise ValueError(
                f"Unknown interpolation axes: {', '.join(sorted(map(str, unknown)))}"
            )
        if any(
            isinstance(count, bool) or not isinstance(count, Integral)
            for count in bins.values()
        ):
            raise ValueError("3D interpolation bin counts must be integers")
        values.update({axis: int(count) for axis, count in bins.items()})
    if any(count < 2 for count in values.values()):
        raise ValueError("3D interpolation requires at least two bins per axis")
    first, second, third = axes
    return values[first], values[second], values[third]


def resampled_axes_3d(
    points: np.ndarray,
    bins: Mapping[str, int] | None,
    *,
    axes: Sequence[str] = ("x", "y", "z"),
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return equally spaced resampling nodes in the order of the point columns."""
    points = np.asarray(points, dtype=np.float64)
    counts = _interpolation_bins_3d(bins, axes)
    first, second, third = (
        np.linspace(np.min(points[:, axis]), np.max(points[:, axis]), counts[axis])
        for axis in range(3)
    )
    if any(axis_values[0] == axis_values[-1] for axis_values in (first, second, third)):
        raise ValueError("3D interpolation point cloud must span every axis")
    return first, second, third


def _idw_grid_3d(
    points: np.ndarray,
    values: np.ndarray,
    axes: tuple[np.ndarray, np.ndarray, np.ndarray],
) -> np.ndarray:
    mesh = np.meshgrid(*axes, indexing="ij")
    queries = np.column_stack([coordinate.ravel() for coordinate in mesh])
    neighbors = min(8, len(points))
    distances, indices = cKDTree(points).query(queries, k=neighbors)
    distances = np.asarray(distances, dtype=np.float64)
    indices = np.asarray(indices)
    if distances.ndim == 1:
        distances = distances[:, np.newaxis]
        indices = indices[:, np.newaxis]
    weights = 1.0 / np.square(np.maximum(distances, 1.0e-15))
    interpolated = np.sum(weights * values[indices], axis=1) / np.sum(weights, axis=1)
    exact = distances[:, 0] <= 1.0e-15
    interpolated[exact] = values[indices[exact, 0]]
    return interpolated.reshape(tuple(len(axis) for axis in axes))


def interpolate_3d(
    data: Mapping[str, Any],
    *,
    bins: Mapping[str, int] | None = None,
    axes: Sequence[str] = ("x", "y", "z"),
):
    """Interpolate a 3D field with points and queries in the given axis order."""
    if (
        not isinstance(axes, Sequence)
        or isinstance(axes, str)
        or len(axes) != 3
        or any(axis not in axes for axis in ("x", "y", "z"))
    ):
        raise ValueError("3D interpolation axes must contain x, y and z exactly once")
    points = np.asarray(data["points"], dtype=np.float64)
    values = np.asarray(data["values"], dtype=np.float64)
    if points.ndim != 2 or points.shape[1] != 3:
        raise ValueError("3D interpolation points must have shape N x 3")
    if values.ndim != 1 or len(values) != len(points):
        raise ValueError("3D interpolation values must match the point count")
    if (
        len(points) < 2
        or not np.all(np.isfinite(points))
        or not np.all(np.isfinite(values))
    ):
        raise ValueError("3D interpolation requires finite points and values")
    if np.all(values == values[0]):
        constant = float(values[0])
        return lambda x, y, z: constant
    grid_axes = tuple(np.unique(points[:, axis]) for axis in range(3))
    expected = np.prod([len(axis) for axis in grid_axes])
    if len(points) == expected and len(np.unique(points, axis=0)) == len(points):
        indices = tuple(
            np.searchsorted(grid_axes[axis], points[:, axis]) for axis in range(3)
        )
        grid = np.empty(tuple(len(axis) for axis in grid_axes), dtype=np.float64)
        grid[indices] = values
    else:
        grid_axes = resampled_axes_3d(points, bins, axes=axes)
        grid = _idw_grid_3d(points, values, grid_axes)
    interpolator = RegularGridInterpolator(
        grid_axes,
        grid,
        method="linear",
        bounds_error=True,
    )
    return lambda x, y, z: float(interpolator((x, y, z)))


def calculate_gradient(
    function: Callable[..., float],
    coordinates: Sequence[float],
    *,
    step: float = 1.0e-5,
) -> tuple[float, ...]:
    if step <= 0:
        raise ValueError("Gradient step must be positive")
    point = tuple(map(float, coordinates))
    gradient = []
    for axis in range(len(point)):
        upper = list(point)
        lower = list(point)
        upper[axis] += step / 2.0
        lower[axis] -= step / 2.0
        gradient.append((float(function(*upper)) - float(function(*lower))) / step)
    return tuple(gradient)

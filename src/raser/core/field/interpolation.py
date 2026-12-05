"""Interpolation and potential-gradient calculations for Field data."""

from __future__ import annotations

from numbers import Integral
from typing import Any, Callable, Mapping, Sequence

import numpy as np
from scipy.interpolate import LinearNDInterpolator
from scipy.interpolate import RegularGridInterpolator
from scipy.interpolate import interp1d
from scipy.spatial import ConvexHull, Delaunay, cKDTree


def interpolate_1d(data: Mapping[str, Any]):
    return interp1d(data["points"], data["values"])


class _Linear2D:
    """A linear 2D interpolation that keeps the triangulation it was built on:
    the triangulation tells whether a position is in the mesh at all, the
    interpolation being NaN outside its convex hull."""

    def __init__(self, points: np.ndarray | Delaunay, values: np.ndarray):
        self._interpolator = LinearNDInterpolator(points, values)
        self.triangulation = self._interpolator.tri

    def __call__(self, x: float, y: float) -> float:
        return float(self._interpolator(x, y))


def interpolate_2d(data: Mapping[str, Any], *, triangles: Delaunay | None = None):
    points = (
        np.asarray(data["points"], dtype=np.float64) if triangles is None else triangles
    )
    values = np.asarray(data["values"], dtype=np.float64)
    # 只做一次 Delaunay 三角剖分；griddata 每次调用都会重建
    return _Linear2D(points, values)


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


class _Linear3D:
    """A 3D interpolation that keeps the tetrahedra of its point cloud: the
    tetrahedralization tells whether a position is inside a mesh that does not
    fill its bounding box. It is built only when a caller asks for it, since a
    regular grid already fills its box and a constant field has no mesh."""

    def __init__(self, interpolator, points: np.ndarray | None = None):
        self._interpolator = interpolator
        self._points = points
        self._triangulation = None

    @property
    def triangulation(self):
        if self._triangulation is None and self._points is not None:
            self._triangulation = Delaunay(self._points)
        return self._triangulation

    def __call__(self, x: float, y: float, z: float) -> float:
        return float(self._interpolator((x, y, z)))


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
        return _Linear3D(lambda point: constant)
    grid_axes = tuple(np.unique(points[:, axis]) for axis in range(3))
    expected = np.prod([len(axis) for axis in grid_axes])
    scattered = not (
        len(points) == expected and len(np.unique(points, axis=0)) == len(points)
    )
    if not scattered:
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
    # The grid fills the box of its axes; only the scattered cloud needs the
    # tetrahedra of its own points to tell inside from outside.
    return _Linear3D(interpolator, points if scattered else None)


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

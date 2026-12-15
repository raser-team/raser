"""Interpolation and potential-gradient calculations for Field data."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from fractions import Fraction
from math import isfinite
from numbers import Integral, Real
from typing import Any, Mapping, Sequence

import numpy as np
from matplotlib.tri import LinearTriInterpolator, Triangulation
from scipy.interpolate import LinearNDInterpolator
from scipy.interpolate import RegularGridInterpolator
from scipy.interpolate import interp1d
from scipy.spatial import ConvexHull, Delaunay, cKDTree

_DELAUNAY_TYPE = Delaunay


class _Linear1D(interp1d):
    def __init__(self, points, values):
        super().__init__(points, values)
        self._xs = self.x.tolist()
        self._ys = self.y.tolist()
        self._slopes = None
        widths = np.diff(self.x)
        if self.y.ndim == 1 and np.all(widths > 0) and np.all(np.isfinite(self.y)):
            self._slopes = (np.diff(self.y) / widths).tolist()

    def __call__(self, x):
        xs, ys, slopes = self._xs, self._ys, self._slopes
        if (
            slopes is not None
            and (type(x) is float or isinstance(x, Real))
            and xs[0] <= x <= xs[-1]
        ):
            if x == xs[-1]:
                return ys[-1]
            i = bisect_right(xs, x) - 1
            return ys[i] + (x - xs[i]) * slopes[i]
        return super().__call__(x)

    def _slope(self, i):
        if self._slopes is not None:
            return self._slopes[i]
        return (self._ys[i + 1] - self._ys[i]) / (self._xs[i + 1] - self._xs[i])

    def cell_gradient(self, x):
        xs = self._xs
        i = bisect_left(xs, x) - 1 if x == xs[-1] else bisect_right(xs, x) - 1
        return (self._slope(i),)

    def segments(self, start, end):
        """Clip a path in cm to its intersected intervals, in path order."""
        a, b = start[0], end[0]
        xs = self._xs
        if a == b:
            if xs[0] <= a <= xs[-1]:
                yield 0.0, 1.0, (-self.cell_gradient(a)[0],)
            return
        low, high = sorted((a, b))
        cells = range(max(0, bisect_right(xs, low) - 1), min(len(xs) - 1, bisect_left(xs, high)))
        for i in cells if a < b else reversed(cells):
            left, right = max(low, xs[i]), min(high, xs[i + 1])
            if left < right:
                first, last = sorted(((left - a) / (b - a), (right - a) / (b - a)))
                yield first, last, (-self._slope(i),)


def interpolate_1d(data: Mapping[str, Any]):
    points = np.asarray(data["points"])
    if points.ndim == 2 and points.shape[1] == 1:
        points = points[:, 0]
    return _Linear1D(points, data["values"])


def _grid_data(points, values):
    """Return the axes and ordered values of a complete Cartesian grid."""
    axes = tuple(np.unique(column) for column in points.T)
    shape = tuple(map(len, axes))
    if len(points) != np.prod(shape) or len(np.unique(points, axis=0)) != len(points):
        return axes, None
    indices = tuple(np.searchsorted(axis, col) for axis, col in zip(axes, points.T))
    grid = np.empty(shape, dtype=np.float64)
    grid[indices] = values
    return axes, grid


def _rectangular_lookup(points, values):
    axes, grid = _grid_data(points, values)
    if grid is None or not np.isfinite(grid).all():
        return None

    # Bilinear and triangle interpolation agree on a coplanar rectangle.
    # A nonzero mixed difference needs the original Delaunay diagonal.
    coplanar = (np.diff(np.diff(grid, axis=0), axis=1) == 0).ravel().tolist()
    if not any(coplanar):
        return None
    xs, ys = (axis.tolist() for axis in axes)
    nx, ny = len(xs) - 1, len(ys) - 1
    flat = grid.ravel().tolist()

    def at(x, y):
        if not (xs[0] <= x <= xs[-1] and ys[0] <= y <= ys[-1]):
            return None
        i = bisect_right(xs, x, 0, nx) - 1
        j = bisect_right(ys, y, 0, ny) - 1
        if not coplanar[i * ny + j]:
            return None
        tx = (x - xs[i]) / (xs[i + 1] - xs[i])
        ty = (y - ys[j]) / (ys[j + 1] - ys[j])
        k = i * (ny + 1) + j
        a = flat[k] * (1 - ty) + flat[k + 1] * ty
        b = flat[k + ny + 1] * (1 - ty) + flat[k + ny + 2] * ty
        return a * (1 - tx) + b * tx

    return at


def _simplex_gradients(mesh, values):
    vertices = values[mesh.simplices]
    return np.einsum(
        "mi,mij->mj", vertices[:, :-1] - vertices[:, -1:], mesh.transform[:, :-1]
    )


def strip_triangles(points, copies=1):
    """Two triangles per rectangle, reflecting the diagonal at each pitch midline."""
    z, x = points.T
    depths, columns = np.unique(z), np.unique(x)
    steps, remainder = divmod(len(columns) - 1, copies)
    if (remainder or steps % 2 or steps < 2 or len(depths) < 2
            or len(z) != len(depths) * len(columns)):
        raise ValueError("symmetric triangles require a full grid with a pitch midline")
    order = np.lexsort((x, z)).reshape(len(depths), len(columns))
    if not (np.all(x[order] == columns) and np.all(z[order] == depths[:, None])):
        raise ValueError("symmetric triangles require paired nodes at every depth")
    for i in range(copies):
        cell = columns[i * steps:(i + 1) * steps + 1]
        if not np.allclose(cell + cell[::-1], cell[0] + cell[-1], rtol=0, atol=1e-14):
            raise ValueError("symmetric triangles require reflected transverse coordinates")
    reflected = np.arange(len(columns) - 1) % steps >= steps // 2
    left = np.where(reflected, order[:, 1:], order[:, :-1])
    right = np.where(reflected, order[:, :-1], order[:, 1:])
    vertices = np.stack((left[1:], right[:-1], left[:-1], right[1:]), axis=-1)
    return vertices.reshape(-1, 4)[:, [[0, 1, 2], [0, 1, 3]]].reshape(-1, 3)


class SolverTriangles:
    """Use the solver's diagonals for barycentric reads and segment clipping."""

    def __init__(self, points, triangles):
        nodes = np.asarray(triangles)
        if (nodes.ndim != 2 or nodes.shape[1] != 3 or not len(nodes)
                or nodes.dtype.kind not in "iu" or nodes.min() < 0 or nodes.max() >= len(points)
                or len(np.unique(nodes)) != len(points)):
            raise ValueError("solver triangles require three integer indices per cell covering all nodes")
        self.points = points
        self.nodes = nodes
        # Matplotlib may reverse clockwise triangles in place.
        self.grid = Triangulation(points[:, 0], points[:, 1], triangles=nodes.copy())
        self._locate = self.grid.get_trifinder()
        self.simplices = self.grid.triangles
        # The walker uses the neighbour opposite vertex i. Matplotlib indexes
        # neighbours by the initial vertex of the shared edge.
        self.neighbors = np.roll(self.grid.neighbors, -1, axis=1)
        vertices = points[self.simplices]
        origin = vertices[:, -1:]
        inverse = np.linalg.inv((vertices[:, :2] - origin).transpose(0, 2, 1))
        self.transform = np.concatenate((inverse, origin), axis=1)
        self.low, self.high = points.min(axis=0), points.max(axis=0)

    def find_simplex(self, point, tol=0.0):
        position = np.asarray(point)
        clipped = np.clip(position, self.low, self.high)
        close = np.all(abs(position - clipped) <= tol * (self.high - self.low), axis=-1)
        return np.where(close, self._locate(clipped[..., 0], clipped[..., 1]), -1)


def _walk_2d(tri, values, hint):
    transforms = tri.transform.reshape(-1, 6).tolist()
    vertex_values = values[tri.simplices].tolist()
    neighbors = tri.neighbors.tolist()
    tolerance = 100 * np.finfo(float).eps.item()

    def weights(simplex, x, y):
        a, b, c, d, x0, y0 = transforms[simplex]
        dx, dy = x - x0, y - y0
        u, v = a * dx + b * dy, c * dx + d * dy
        return u, v, 1.0 - u - v

    def at(x, y, *, cell=False):
        simplex = hint[0]
        for _ in range(12):
            a, b, c, d, x0, y0 = transforms[simplex]
            dx, dy = x - x0, y - y0
            u, v = a * dx + b * dy, c * dx + d * dy
            w = 1.0 - u - v
            # Leave points within floating-point tolerance of an edge to
            # SciPy, which also decides which triangle owns an exact tie.
            if u > tolerance and v > tolerance and w > tolerance:
                break
            if u >= -tolerance and v >= -tolerance and w >= -tolerance:
                simplex = -1
                break
            if u < v and u < w:
                simplex = neighbors[simplex][0]
            elif v < w:
                simplex = neighbors[simplex][1]
            else:
                simplex = neighbors[simplex][2]
            if simplex < 0:
                break
        else:
            simplex = -1
        if simplex < 0:
            if not (isfinite(x) and isfinite(y)):
                return None
            simplex = int(tri.find_simplex((x, y)))
            if simplex < 0:
                return None
            u, v, w = weights(simplex, x, y)
        hint[0] = simplex
        if cell:
            return simplex
        a, b, c = vertex_values[simplex]
        return u * a + v * b + w * c

    return at


def interpolate_2d(
    data: Mapping[str, Any], *, triangles: Delaunay | SolverTriangles | None = None, simplex_hint=None
):
    return _interpolate_2d(data, triangles=triangles, simplex_hint=simplex_hint)


def _has_well_conditioned_2d_area(tri: Delaunay) -> bool:
    if tri.ndim != 2 or len(tri.simplices) == 0:
        return False
    pts = tri.points
    scale = float(np.max(np.abs(pts)))
    if not (1e-100 < scale < 1e100):
        return False
    # Scale by absolute coordinate magnitude (matching Qhull's coordinate
    # roundoff scale) so both near-collinear and heavily translated QJ
    # triangulations fall back to SciPy's eager Qhull check.
    scaled = (pts - pts[0]) / scale
    a = scaled[tri.simplices[:, 0]]
    b = scaled[tri.simplices[:, 1]] - a
    c = scaled[tri.simplices[:, 2]] - a
    areas = np.abs(b[:, 0] * c[:, 1] - b[:, 1] * c[:, 0])
    return bool(np.any(np.isfinite(areas) & (areas > 1e-8)))


def _interpolate_2d(data, *, triangles=None, on_hull=False, simplex_hint=None):
    points = np.asarray(data["points"], dtype=np.float64)
    values = np.asarray(data["values"], dtype=np.float64)
    tri = Delaunay(points) if triangles is None else triangles
    if isinstance(tri, SolverTriangles):
        native = LinearTriInterpolator(tri.grid, values)

        def array(x, y):
            return native(*np.broadcast_arrays(x, y)).filled(np.nan)
    elif (
        values.ndim != 1
        or not isinstance(tri, _DELAUNAY_TYPE)
        or getattr(tri, "_qhull", None) is not None
        or getattr(tri, "furthest_site", False)
        or (triangles is not None and not _has_well_conditioned_2d_area(tri))
    ):
        array = LinearNDInterpolator(tri, values)
    else:
        if len(values) != len(tri.points):
            raise ValueError("different number of values and points")
        array_values = np.ascontiguousarray(values).view()
        cached = None

        def array(x, y):
            nonlocal cached
            if cached is None:
                cached = LinearNDInterpolator(tri, array_values)
            return cached(x, y)

    def read_array(x, y):
        result = array(x, y)
        return float(result.item()) if result.size == 1 else result

    if values.ndim != 1:
        return read_array
    walk = _walk_2d(tri, values, [0] if simplex_hint is None else simplex_hint)
    rectangle = None
    if not isinstance(tri, SolverTriangles) and len(tri.coplanar) == 0:
        rectangle = _rectangular_lookup(points, values)
    hull = _hull_reader(tri, points, values) if on_hull else None

    def at(x, y):
        if not type(x) is type(y) is float:
            if not (isinstance(x, Real) and isinstance(y, Real)):
                return read_array(x, y)
            x, y = float(x), float(y)
        if rectangle is not None:
            value = rectangle(x, y)
            if value is not None:
                return value
        value = walk(x, y)
        if value is not None:
            return value
        if on_hull and hull is not None:
            return hull(x, y)
        return float("nan")

    gradients = _simplex_gradients(tri, values).tolist()

    def cell_gradient(x, y):
        nonlocal hull
        cell = walk(x, y, cell=True)
        if cell is None:
            if hull is None:
                hull = _hull_reader(tri, points, values)
            cell = hull(x, y, cell=True)
            if cell is None:
                return (float("nan"), float("nan"))
        return gradients[cell]

    setattr(at, "cell_gradient", cell_gradient)
    return at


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


def interpolate_2d_on_hull(
    data: Mapping[str, Any], *, triangles: Delaunay | SolverTriangles | None = None, simplex_hint=None
):
    """`interpolate_2d` that also reads a position rounded just off the hull.

    A node given in um and divided by 1e4 can round just outside the convex
    hull, where `LinearNDInterpolator` gives NaN. A finite position in no
    triangle and within 1e-12 of the mesh scale of the hull takes the linear
    value on the nearest hull edge, when every node of the triangle of each
    nearest edge is finite; every other position keeps the value of
    `interpolate_2d`, NaN included.
    """
    return _interpolate_2d(
        data, triangles=triangles, on_hull=True, simplex_hint=simplex_hint
    )


def _hull_reader(tri, points, values):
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

    def at(x, y, *, cell=False):
        value = None if cell else float("nan")
        if not (np.isfinite(x) and np.isfinite(y)):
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
        if cell:
            return simplex[edge]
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

    def __init__(self, mesh: Delaunay | SolverTriangles, values: np.ndarray):
        self.mesh = mesh
        self.hull: np.ndarray | None = None
        self.field = -_simplex_gradients(mesh, values)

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
            cell = int(self.mesh.find_simplex(place))
            if cell < 0:
                # A clipped midpoint on the hull may lie just outside by roundoff.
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
    locator: _GridLocator | None = None,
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

        def at_constant(x, y, z):
            return constant

        setattr(at_constant, "cell_gradient", lambda x, y, z: (0.0, 0.0, 0.0))
        setattr(at_constant, "locator", None)
        return at_constant
    grid_axes, grid = _grid_data(points, values)
    if grid is None:
        grid_axes = resampled_axes_3d(points, bins, axes=axes)
        grid = _idw_grid_3d(points, values, grid_axes)
    interpolator = RegularGridInterpolator(
        grid_axes,
        grid,
        method="linear",
        bounds_error=True,
    )
    if min(grid.shape) < 2:
        # SciPy also supports a singleton axis.
        def at_array(x, y, z):
            return _read_rgi(interpolator, x, y, z)

        setattr(at_array, "cell_gradient", None)
        setattr(at_array, "locator", None)
        return at_array
    if locator is None or any(
        not np.array_equal(old, new) for old, new in zip(locator.axes, grid_axes)
    ):
        locator = _GridLocator(grid_axes)
    return _trilinear(locator, grid, interpolator)


def _read_rgi(interpolator, x, y, z):
    result = interpolator((x, y, z))
    return float(result.item()) if result.size == 1 else result


def _axis_position(nodes):
    coordinates = nodes.tolist()
    widths = np.diff(nodes)
    inverse = (1.0 / widths).tolist()
    count = len(coordinates) - 1
    start = coordinates[0]
    width = (coordinates[-1] - start) / count
    if np.all(np.abs(widths - width) <= abs(width) * 1e-12):
        inverse_width = 1 / width

        def locate(x):
            i = int((x - start) * inverse_width)
            if i >= count:
                i = count - 1
            elif x < coordinates[i]:
                i -= 1
            elif i + 1 < count and x >= coordinates[i + 1]:
                i += 1
            inv = inverse[i]
            if x == coordinates[i]:
                return i, 0.0, inv
            if x == coordinates[i + 1]:
                return i, 1.0, inv
            return i, (x - coordinates[i]) * inv, inv

    else:

        def locate(x):
            i = bisect_right(coordinates, x, 0, count) - 1
            inv = inverse[i]
            if x == coordinates[i]:
                return i, 0.0, inv
            if x == coordinates[i + 1]:
                return i, 1.0, inv
            return i, (x - coordinates[i]) * inv, inv

    return locate


class _GridLocator:
    """Share the last exact cell coordinates across fields on the same grid."""

    def __init__(self, axes):
        self.axes = axes
        self.x_at, self.y_at, self.z_at = map(_axis_position, axes)
        self._last: (
            tuple[tuple[float, float, float], tuple[tuple[int, float, float], ...]]
            | None
        ) = None

    def __call__(self, x, y, z):
        last = self._last
        point = (x, y, z)
        if last is not None and last[0] == point:
            return last[1]
        locations = self.x_at(x), self.y_at(y), self.z_at(z)
        self._last = (point, locations)
        return locations


def _trilinear(locator, grid, interpolator):
    x_nodes, y_nodes, z_nodes = (axis.tolist() for axis in locator.axes)
    _, ny, nz = grid.shape
    yz = ny * nz
    values = grid.ravel().tolist()

    def at(x, y, z):
        if (
            (
                type(x) is type(y) is type(z) is float
                or isinstance(x, Real)
                and isinstance(y, Real)
                and isinstance(z, Real)
            )
            and x_nodes[0] <= x <= x_nodes[-1]
            and y_nodes[0] <= y <= y_nodes[-1]
            and z_nodes[0] <= z <= z_nodes[-1]
        ):
            (i, u, _), (j, v, _), (k, w, _) = locator(x, y, z)
            a = i * yz + j * nz + k
            b = a + yz
            rv, rw = 1 - v, 1 - w
            a0 = values[a] * rw + values[a + 1] * w
            a1 = values[a + nz] * rw + values[a + nz + 1] * w
            b0 = values[b] * rw + values[b + 1] * w
            b1 = values[b + nz] * rw + values[b + nz + 1] * w
            return (a0 * rv + a1 * v) * (1 - u) + (b0 * rv + b1 * v) * u
        return _read_rgi(interpolator, x, y, z)

    def cell_gradient(x, y, z):
        (i, u, dx), (j, v, dy), (k, w, dz) = locator(x, y, z)
        # Each component blends the four parallel edge slopes of this box.
        a = i * yz + j * nz + k
        b = a + yz
        a00, a01 = values[a], values[a + 1]
        a10, a11 = values[a + nz], values[a + nz + 1]
        b00, b01 = values[b], values[b + 1]
        b10, b11 = values[b + nz], values[b + nz + 1]
        ru, rv, rw = 1 - u, 1 - v, 1 - w
        gx = ((b00 - a00) * rw + (b01 - a01) * w) * rv
        gx += ((b10 - a10) * rw + (b11 - a11) * w) * v
        gy = ((a10 - a00) * rw + (a11 - a01) * w) * ru
        gy += ((b10 - b00) * rw + (b11 - b01) * w) * u
        gz = ((a01 - a00) * rv + (a11 - a10) * v) * ru
        gz += ((b01 - b00) * rv + (b11 - b10) * v) * u
        return gx * dx, gy * dy, gz * dz

    setattr(at, "cell_gradient", cell_gradient)
    setattr(at, "locator", locator)
    varying = [axis for axis in range(3) if np.any(np.diff(grid, axis=axis) != 0)]
    if len(varying) == 1:
        axis = varying[0]
        locate_axis = (locator.x_at, locator.y_at, locator.z_at)[axis]
        line = np.moveaxis(grid, axis, 0)[:, 0, 0].tolist()

        def at_profile(x, y, z):
            if (
                (
                    type(x) is type(y) is type(z) is float
                    or isinstance(x, Real)
                    and isinstance(y, Real)
                    and isinstance(z, Real)
                )
                and x_nodes[0] <= x <= x_nodes[-1]
                and y_nodes[0] <= y <= y_nodes[-1]
                and z_nodes[0] <= z <= z_nodes[-1]
            ):
                i, fraction, _ = locate_axis((x, y, z)[axis])
                return line[i] * (1 - fraction) + line[i + 1] * fraction
            return _read_rgi(interpolator, x, y, z)

        setattr(at_profile, "cell_gradient", cell_gradient)
        setattr(at_profile, "locator", locator)
        return at_profile
    return at

"""Interpolation and potential-gradient calculations for Field data."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from fractions import Fraction
import math
from functools import cached_property
from math import isfinite
from numbers import Real
from typing import Any, Mapping, Sequence

import numpy as np
from matplotlib.tri import LinearTriInterpolator, Triangulation
from scipy.interpolate import LinearNDInterpolator
from scipy.interpolate import RegularGridInterpolator
from scipy.interpolate import interp1d
from scipy.spatial import ConvexHull, Delaunay

from .tetrahedra import _WEIGHT_TOL, Tetrahedra, tetrahedra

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
        """Clip a path in cm to its intersected intervals, in path order,
        with the field at the first and the last end of each."""
        a, b = start[0], end[0]
        xs = self._xs
        if a == b:
            if xs[0] <= a <= xs[-1]:
                field = (-self.cell_gradient(a)[0],)
                yield 0.0, 1.0, field, field
            return
        low, high = sorted((a, b))
        cells = range(max(0, bisect_right(xs, low) - 1), min(len(xs) - 1, bisect_left(xs, high)))
        for i in cells if a < b else reversed(cells):
            left, right = max(low, xs[i]), min(high, xs[i + 1])
            if left < right:
                first, last = sorted(((left - a) / (b - a), (right - a) / (b - a)))
                field = (-self._slope(i),)
                yield first, last, field, field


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

    def __init__(self, mesh: Delaunay | SolverTriangles | Tetrahedra, values: np.ndarray):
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
        """Yield (first fraction, last fraction, field at the first, field at
        the last) in path order, in mesh axes: one constant field per cell."""
        assert isinstance(self.mesh, (Delaunay, SolverTriangles))  # _TetrahedralField has its own segments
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
                field = self.field[resolved]
                yield low, high, field, field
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


_FLOAT64_EPS = float(np.finfo(np.float64).eps)
_FLOAT64_TINY = float(np.finfo(np.float64).tiny)
_UNDERFLOW_GUARD = _FLOAT64_TINY / (_FLOAT64_EPS * _FLOAT64_EPS)
_TINY_SCALE_GUARD = 1e-90
_CANCEL_REL_GUARD = 1e-10
_OVERFLOW_GUARD = 0.5 * float(np.finfo(np.float64).max)


def _dyadic_node_fields_for_subset(points, values, simplices, suspect_nodes):
    """Exact volume-weighted nodal electric field for suspect nodes via dyadic
    power-of-two integer scaling. Coordinates share one power 2**kp and
    potentials share one power 2**ku, so every tetrahedral 3x3 determinant and
    node sum is computed in exact Python integer arithmetic without GCD cost,
    and a single exact int/int division removes the common power at the end."""
    suspect_set = {int(v) for v in suspect_nodes}
    incident_cells = np.flatnonzero(np.isin(simplices, suspect_nodes).any(axis=1))
    active_nodes = np.unique(simplices[incident_cells])

    pts_list = points.tolist()
    val_list = values.tolist()
    raw_p: dict[int, tuple[tuple[int, int], tuple[int, int], tuple[int, int]]] = {}
    raw_u: dict[int, tuple[int, int]] = {}
    kp = 0
    ku = 0
    for v in active_nodes.tolist():
        px, py, pz = pts_list[v]
        uv = val_list[v]
        if not (
            math.isfinite(px)
            and math.isfinite(py)
            and math.isfinite(pz)
            and math.isfinite(uv)
        ):
            raise ValueError(
                "the recovered 3D field is not finite at a node of the mesh"
            )
        rx = px.as_integer_ratio()
        ry = py.as_integer_ratio()
        rz = pz.as_integer_ratio()
        ru = uv.as_integer_ratio()
        raw_p[v] = (rx, ry, rz)
        raw_u[v] = ru
        kp = max(
            kp,
            rx[1].bit_length() - 1,
            ry[1].bit_length() - 1,
            rz[1].bit_length() - 1,
        )
        ku = max(ku, ru[1].bit_length() - 1)

    scaled_p: dict[int, tuple[int, int, int]] = {
        v: (
            rx[0] << (kp - (rx[1].bit_length() - 1)),
            ry[0] << (kp - (ry[1].bit_length() - 1)),
            rz[0] << (kp - (rz[1].bit_length() - 1)),
        )
        for v, (rx, ry, rz) in raw_p.items()
    }
    scaled_u: dict[int, int] = {
        v: ru[0] << (ku - (ru[1].bit_length() - 1)) for v, ru in raw_u.items()
    }

    sums: dict[int, list[int]] = {v: [0, 0, 0, 0] for v in suspect_set}
    for cid in incident_cells.tolist():
        i0, i1, i2, i3 = (int(x) for x in simplices[cid])
        x0, y0, z0 = scaled_p[i0]
        x1, y1, z1 = scaled_p[i1]
        x2, y2, z2 = scaled_p[i2]
        x3, y3, z3 = scaled_p[i3]
        u0 = scaled_u[i0]

        dx1, dy1, dz1 = x1 - x0, y1 - y0, z1 - z0
        dx2, dy2, dz2 = x2 - x0, y2 - y0, z2 - z0
        dx3, dy3, dz3 = x3 - x0, y3 - y0, z3 - z0
        du1 = scaled_u[i1] - u0
        du2 = scaled_u[i2] - u0
        du3 = scaled_u[i3] - u0

        n1x = dy2 * dz3 - dz2 * dy3
        n1y = dz2 * dx3 - dx2 * dz3
        n1z = dx2 * dy3 - dy2 * dx3
        det = dx1 * n1x + dy1 * n1y + dz1 * n1z
        vol6 = abs(det)
        try:
            vol_f = vol6 / (1 << (3 * kp)) if kp > 0 else float(vol6)
        except OverflowError as exc:
            raise ValueError(
                "a tetrahedron of the 3D mesh has no finite, nonzero volume"
            ) from exc
        if vol6 == 0 or vol_f == 0.0 or not math.isfinite(vol_f):
            raise ValueError(
                "a tetrahedron of the 3D mesh has no finite, nonzero volume"
            )

        n2x = dy3 * dz1 - dz3 * dy1
        n2y = dz3 * dx1 - dx3 * dz1
        n2z = dx3 * dy1 - dy3 * dx1
        n3x = dy1 * dz2 - dz1 * dy2
        n3y = dz1 * dx2 - dx1 * dz2
        n3z = dx1 * dy2 - dy1 * dx2

        sign = -1 if det > 0 else 1
        num_x = sign * (du1 * n1x + du2 * n2x + du3 * n3x)
        num_y = sign * (du1 * n1y + du2 * n2y + du3 * n3y)
        num_z = sign * (du1 * n1z + du2 * n2z + du3 * n3z)
        for v in (i0, i1, i2, i3):
            row = sums.get(v)
            if row is not None:
                row[0] += num_x
                row[1] += num_y
                row[2] += num_z
                row[3] += vol6

    shift = kp - ku
    out: dict[int, tuple[float, float, float]] = {}
    for v, (sx, sy, sz, w) in sums.items():
        try:
            if shift > 0:
                ex = (sx << shift) / w
                ey = (sy << shift) / w
                ez = (sz << shift) / w
            elif shift < 0:
                denom = w << (-shift)
                ex = sx / denom
                ey = sy / denom
                ez = sz / denom
            else:
                ex = sx / w
                ey = sy / w
                ez = sz / w
        except OverflowError as exc:
            raise ValueError(
                "the recovered 3D field is not finite at a node of the mesh"
            ) from exc
        if not (math.isfinite(ex) and math.isfinite(ey) and math.isfinite(ez)):
            raise ValueError(
                "the recovered 3D field is not finite at a node of the mesh"
            )
        out[v] = (ex, ey, ez)
    return out


def _node_fields(mesh, values, _field=None):
    """Volume-weighted nodal electric field recovered from linear potentials
    on 3D tetrahedra: fast vectorized float64 direct cross-products with
    per-component forward rounding bounds, escalating only suspect nodes to
    exact dyadic integer determinants."""
    points = np.asarray(mesh.points, dtype=float)
    vals = np.asarray(values, dtype=float)
    simplices = np.asarray(mesh.simplices, dtype=np.intp)
    n_nodes = len(points)
    if len(simplices) == 0:
        return np.full((n_nodes, 3), np.nan, dtype=float)

    p0 = points[simplices[:, 0]]
    p1 = points[simplices[:, 1]]
    p2 = points[simplices[:, 2]]
    p3 = points[simplices[:, 3]]

    u0 = vals[simplices[:, 0]]
    u1 = vals[simplices[:, 1]]
    u2 = vals[simplices[:, 2]]
    u3 = vals[simplices[:, 3]]

    if not np.all(
        np.isfinite(p0) & np.isfinite(p1) & np.isfinite(p2) & np.isfinite(p3)
    ):
        raise ValueError("a tetrahedron of the 3D mesh has no finite, nonzero volume")
    if not np.all(
        np.isfinite(u0) & np.isfinite(u1) & np.isfinite(u2) & np.isfinite(u3)
    ):
        raise ValueError("the recovered 3D field is not finite at a node of the mesh")

    with np.errstate(over="ignore", under="ignore", invalid="ignore"):
        d1 = p1 - p0
        d2 = p2 - p0
        d3 = p3 - p0

        n1 = np.cross(d2, d3)
        n2 = np.cross(d3, d1)
        n3 = np.cross(d1, d2)

        det = np.einsum("ij,ij->i", d1, n1)
        volumes = np.abs(det)

    du1 = u1 - u0
    du2 = u2 - u0
    du3 = u3 - u0

    sign = np.where(det > 0.0, 1.0, -1.0)[:, None]
    with np.errstate(over="ignore", under="ignore", invalid="ignore"):
        cell_num = -sign * (du1[:, None] * n1 + du2[:, None] * n2 + du3[:, None] * n3)

    du1_a = np.abs(du1)
    du2_a = np.abs(du2)
    du3_a = np.abs(du3)
    d1_a = np.abs(d1)
    d2_a = np.abs(d2)
    d3_a = np.abs(d3)

    cell_bound = np.empty_like(cell_num)
    with np.errstate(over="ignore", under="ignore", invalid="ignore"):
        for c in range(3):
            a = (c + 1) % 3
            b = (c + 2) % 3
            nb1 = d2_a[:, a] * d3_a[:, b] + d2_a[:, b] * d3_a[:, a]
            nb2 = d3_a[:, a] * d1_a[:, b] + d3_a[:, b] * d1_a[:, a]
            nb3 = d1_a[:, a] * d2_a[:, b] + d1_a[:, b] * d2_a[:, a]
            cell_bound[:, c] = du1_a * nb1 + du2_a * nb2 + du3_a * nb3
        det_bound = (
            d1_a[:, 0] * (d2_a[:, 1] * d3_a[:, 2] + d2_a[:, 2] * d3_a[:, 1])
            + d1_a[:, 1] * (d2_a[:, 2] * d3_a[:, 0] + d2_a[:, 0] * d3_a[:, 2])
            + d1_a[:, 2] * (d2_a[:, 0] * d3_a[:, 1] + d2_a[:, 1] * d3_a[:, 0])
        )

    tiny_u = (
        ((du1_a > 0.0) & (du1_a < _TINY_SCALE_GUARD))
        | ((du2_a > 0.0) & (du2_a < _TINY_SCALE_GUARD))
        | ((du3_a > 0.0) & (du3_a < _TINY_SCALE_GUARD))
    )
    tiny_d = (
        ((d1_a > 0.0) & (d1_a < _TINY_SCALE_GUARD))
        | ((d2_a > 0.0) & (d2_a < _TINY_SCALE_GUARD))
        | ((d3_a > 0.0) & (d3_a < _TINY_SCALE_GUARD))
    ).any(axis=1)

    cell_cancel = (cell_bound > 0.0) & (
        np.abs(cell_num) <= _CANCEL_REL_GUARD * cell_bound
    )
    det_cancel = (
        (~np.isfinite(volumes))
        | (volumes == 0.0)
        | ((det_bound > 0.0) & (volumes <= _CANCEL_REL_GUARD * det_bound))
    )
    suspect_cell = (
        cell_cancel.any(axis=1)
        | det_cancel
        | (~np.isfinite(cell_num).all(axis=1))
        | (~np.isfinite(cell_bound).all(axis=1))
        | (volumes < _UNDERFLOW_GUARD)
        | tiny_u
        | tiny_d
        | ((cell_bound > 0.0) & (cell_bound < _UNDERFLOW_GUARD)).any(axis=1)
    )

    flat_nodes = simplices.ravel()
    node_degree = np.bincount(flat_nodes, minlength=n_nodes)
    referenced = node_degree > 0
    node_weights = np.bincount(
        flat_nodes, weights=np.repeat(volumes, 4), minlength=n_nodes
    )

    node_num = np.zeros((n_nodes, 3), dtype=float)
    node_err = np.zeros((n_nodes, 3), dtype=float)
    err_scale = _CANCEL_REL_GUARD * np.maximum(1.0, node_degree.astype(float))
    with np.errstate(over="ignore", under="ignore", invalid="ignore"):
        for c in range(3):
            node_num[:, c] = np.bincount(
                flat_nodes, weights=np.repeat(cell_num[:, c], 4), minlength=n_nodes
            )
            node_err[:, c] = err_scale * np.bincount(
                flat_nodes,
                weights=np.repeat(cell_bound[:, c] + np.abs(cell_num[:, c]), 4),
                minlength=n_nodes,
            )

    suspect_node_mask = np.zeros(n_nodes, dtype=bool)
    if np.any(suspect_cell):
        suspect_node_mask[simplices[suspect_cell].ravel()] = True
    suspect_node_mask |= ((node_err > 0.0) & (np.abs(node_num) <= node_err)).any(axis=1)
    suspect_node_mask |= (~np.isfinite(node_num).all(axis=1)) | (
        ~np.isfinite(node_weights)
    )

    result = np.full((n_nodes, 3), np.nan, dtype=float)
    safe_ref = referenced & (~suspect_node_mask)
    if np.any(safe_ref):
        with np.errstate(over="ignore", under="ignore", invalid="ignore"):
            quotient = node_num[safe_ref] / node_weights[safe_ref, None]
        bad_q = (~np.isfinite(quotient).all(axis=1)) | (
            np.abs(quotient) >= _OVERFLOW_GUARD
        ).any(axis=1)
        if np.any(bad_q):
            bad_ids = np.flatnonzero(safe_ref)[bad_q]
            suspect_node_mask[bad_ids] = True
            safe_ref[bad_ids] = False
        result[safe_ref] = node_num[safe_ref] / node_weights[safe_ref, None]

    suspect_nodes = np.flatnonzero(referenced & suspect_node_mask)
    if len(suspect_nodes) > 0:
        exact_map = _dyadic_node_fields_for_subset(
            points, vals, simplices, suspect_nodes
        )
        for v, vec in exact_map.items():
            result[v] = vec

    return result


_ROUNDOFF = Fraction(8 * float(np.finfo(float).eps))


def _fraction_on(vertex, origin, span, lead):
    """The exact fraction along the segment from `origin` by `span` at which
    `vertex` lies on it, or None when it lies off the segment."""
    r = [Fraction(x) - o for x, o in zip(vertex, origin)]
    d = span
    if (
        r[1] * d[2] != r[2] * d[1]
        or r[2] * d[0] != r[0] * d[2]
        or r[0] * d[1] != r[1] * d[0]
    ):
        return None
    t = r[lead] / d[lead]
    return t if 0 <= t <= 1 else None


def _vertex_at(fraction, corners, candidates, fraction_of):
    """The one candidate vertex that lies exactly on the path at the fraction
    nearest `fraction`, within roundoff of it, with that exact fraction;
    None when there is no such vertex or two are equally near. `fraction_of`
    gives the exact fraction of a vertex on the path, None off it."""
    errors = {}
    for j in candidates:
        t = fraction_of(corners[j])
        if t is None:
            continue
        error = abs(fraction - t)
        if error <= _ROUNDOFF * max(Fraction(1), abs(t)):
            errors[int(j)] = error, t
    if not errors:
        return None
    best = min(error for error, _ in errors.values())
    picks = [j for j, (error, _) in errors.items() if error == best]
    return (picks[0], errors[picks[0]][1]) if len(picks) == 1 else None


class _TetrahedralField(SimplexField):
    """Linear potential and recovered linear field on each tetrahedron."""

    mesh: Tetrahedra

    def __init__(self, mesh: Tetrahedra, values):
        if not np.array_equal(values, values[mesh.alias]):
            raise ValueError("conflicting 3D field values at the same node")
        super().__init__(mesh, values)
        if not np.isfinite(self.field).all():
            raise ValueError("non-finite tetrahedral gradient")
        self.locator = mesh
        self.values = values
        self.constant = bool(np.all(values == values[0]))

    @cached_property
    def node_field(self):
        """The recovered field of every node, made at the first field read:
        a doping or a weighting potential read only as a scalar never needs it."""
        return _node_fields(self.mesh, self.values)

    def _field(self, cell, weights):
        return weights @ self.node_field[self.locator.simplices[cell]]

    def cell_gradient(self, x, y, z):
        """The negative of the recovered field at a point, NaN outside every cell."""
        cell, weights = self.locator.locate((x, y, z))
        if cell < 0:
            return (float("nan"),) * 3
        return tuple(-self._field(cell, weights))

    def segments(self, start, end, *, place_at=None, vertex_fraction=None):
        """Yield the pieces of a segment in each cell with the recovered field
        at both ends of the piece: it is linear along the piece, so its mean
        over the piece is the mean of the two.

        `place_at`, when given, maps a fraction of this segment to the point
        a point query at that fraction of the caller's own path reads: the
        caller's path may be this segment only after rounding.
        `vertex_fraction`, given with it, maps a vertex to its exact fraction
        of this segment on the caller's own path, None when that path misses
        it: two lines through one vertex may meet it at fractions one ulp
        apart, and only the caller's own fraction places it there again."""
        pieces = list(self.mesh.intervals(start, end))
        if not pieces:
            return
        first, last, cells = (np.array(column) for column in zip(*pieces))
        transform = self.mesh.transform[cells]
        nodes = self.node_field[self.mesh.simplices[cells]]
        corners = self.mesh.points[self.mesh.simplices[cells]]
        rows = np.arange(len(cells))
        # An end on a vertex of its own cell reads that node, as a point query
        # does: a roundoff weight on a far node would add a false field at a
        # node whose recovered field is exactly zero. start + at * delta is
        # rounded three times and can land one ulp beside the point of that
        # fraction, on a vertex beside the path or off a vertex on it. So an
        # end near a vertex is placed again, rounded once from the exact
        # fraction: by `place_at`, or on this segment. It reads a vertex it
        # equals; else a vertex that lies exactly on the segment, tested in
        # exact rational arithmetic, at a fraction within roundoff of that
        # end; else the field at that place. A vertex off the line by any
        # amount is never read, and when two vertices match equally well
        # neither is.
        start, end = np.asarray(start, float), np.asarray(end, float)
        delta = end - start
        moving = bool(np.any(delta != 0.0))
        if moving:
            # a still segment has no fraction to match: it reads exact vertices
            lead = int(np.argmax(np.abs(delta)))
            still = np.where(delta != 0.0, True, corners == start).all(axis=2)
            with np.errstate(over="ignore", invalid="ignore"):
                vertex = (corners[:, :, lead] - start[lead]) / delta[lead]
            origin = [Fraction(x) for x in start.tolist()]
            span = [Fraction(x) - o for x, o in zip(end.tolist(), origin)]
            on_line: dict[tuple[float, float, float], Fraction | None] = {}

            def fraction_of(corner):
                if corner not in on_line:
                    on_line[corner] = (
                        _fraction_on(corner, origin, span, lead)
                        if vertex_fraction is None
                        else vertex_fraction(corner)
                    )
                return on_line[corner]

        ends = []
        for fraction in (first, last):
            at = fraction[:, None]
            place = np.where(
                at == 1.0, end, np.where(at == 0.0, start, start + at * delta)
            )
            weights = np.einsum(
                "kij,kj->ki", transform[:, :-1], place - transform[:, -1]
            )
            weights = np.column_stack((weights, 1 - weights.sum(axis=1)))
            # weights @ nodes of each cell, as a point query reads it: a batched
            # einsum may round differently on another platform
            field = np.array([w @ n for w, n in zip(weights, nodes)])
            exact = (corners == place[:, None, :]).all(axis=2)
            if not moving:
                hit = exact.any(axis=1)
                field[hit] = nodes[rows[hit], exact[hit].argmax(axis=1)]
                ends.append(field)
                continue
            # a coarse filter only: the exact tests below decide
            with np.errstate(over="ignore", invalid="ignore"):
                near = exact | (
                    still
                    & np.isfinite(vertex)
                    & (np.abs(at - vertex) <= 1e-12 * np.maximum(1.0, np.abs(vertex)))
                )
            for k in np.flatnonzero(near.any(axis=1)):
                value = float(fraction[k])
                if place_at is not None:
                    refined = np.asarray(place_at(value), float)
                elif value in (0.0, 1.0):
                    refined = place[k]
                else:
                    at_k = Fraction(value)
                    refined = np.array(
                        [float(o + at_k * d) for o, d in zip(origin, span)]
                    )
                on = (corners[k] == refined).all(axis=1)
                if on.any():
                    field[k] = nodes[k, on.argmax()]
                    continue
                pick = _vertex_at(
                    Fraction(value),
                    [tuple(corners[k, j].tolist()) for j in range(4)],
                    np.flatnonzero(near[k]),
                    fraction_of,
                )
                # a vertex is read only where a point query there reads it
                if pick is not None and (
                    place_at is None
                    or np.array_equal(
                        np.asarray(place_at(pick[1]), float), corners[k, pick[0]]
                    )
                ):
                    field[k] = nodes[k, pick[0]]
                elif not np.array_equal(refined, place[k]):
                    weight = transform[k, :-1] @ (refined - transform[k, -1])
                    weight = np.append(weight, 1 - weight.sum())
                    if weight.min() >= -_WEIGHT_TOL:
                        field[k] = weight @ nodes[k]
                        continue
                    # placed again outside its cell: never extrapolate it,
                    # read the cell a point query there finds, when that
                    # cell shares a node with this one (the same material)
                    other, other_weight = self.mesh.locate(refined)
                    if (
                        other >= 0
                        and np.intersect1d(
                            self.mesh.simplices[cells[k]], self.mesh.simplices[other]
                        ).size
                    ):
                        field[k] = self._field(other, other_weight)
            ends.append(field)
        # A cell whose four nodes recover one field has that field throughout:
        # both ends of its piece are that one object.
        constant = np.all(nodes == nodes[:, :1], axis=(1, 2))
        for k, (low, high) in enumerate(zip(first.tolist(), last.tolist())):
            if constant[k]:
                field = nodes[k, 0]
                yield low, high, field, field
            else:
                yield low, high, ends[0][k], ends[1][k]

    def _value(self, point):
        low, high = self.locator.bounds
        if not (np.all(low <= point) and np.all(point <= high)):
            raise ValueError("3D interpolation point outside mesh bounds")
        cell, weights = self.locator.locate(point)
        if cell < 0:
            # Old point clouds defined scalar reads throughout their box.
            # Never fill a hole in an explicitly connected mesh.
            if self.locator.nodes is None:
                return float("nan")
            return float(self.values[self.locator.nodes.query(point)[1]])
        nodes = self.locator.simplices[cell]
        return float(weights @ self.values[nodes])

    def __call__(self, x, y, z):
        if self.constant:
            return float(self.values[0])
        if isinstance(x, Real) and isinstance(y, Real) and isinstance(z, Real):
            return self._value((x, y, z))
        points = np.stack(np.broadcast_arrays(x, y, z), axis=-1)
        result = np.array([self._value(tuple(p)) for p in points.reshape(-1, 3)])
        return (
            float(result.item())
            if result.size == 1
            else result.reshape(points.shape[:-1])
        )


def interpolate_3d(
    data: Mapping[str, Any],
    *,
    axes: Sequence[str] = ("x", "y", "z"),
    locator: _GridLocator | Tetrahedra | None = None,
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
    grid_axes, grid = _grid_data(points, values)
    if grid is None:
        return _TetrahedralField(tetrahedra(data, points, locator), values)
    if np.all(values == values[0]):
        constant = float(values[0])

        def at_constant(x, y, z):
            return constant

        setattr(at_constant, "cell_gradient", lambda x, y, z: (0.0, 0.0, 0.0))
        setattr(at_constant, "locator", None)
        return at_constant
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
    if not isinstance(locator, _GridLocator) or any(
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

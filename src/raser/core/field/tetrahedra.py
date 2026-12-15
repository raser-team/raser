"""Locate positions and intersect lines on the tetrahedra of a solved field."""

import numpy as np
from scipy.spatial import Delaunay, QhullError, cKDTree


_WEIGHT_TOL = 1e-10
_FRACTION_TOL = 1e-14
_FACES = np.array([[1, 2, 3], [0, 2, 3], [0, 1, 3], [0, 1, 2]])


class Tetrahedra:
    """Barycentric transforms in the same vertex order as SimplexField."""

    def __init__(self, points, elements):
        self.points = points
        self.elements = elements
        self.bounds = points.min(axis=0), points.max(axis=0)
        self.nodes = cKDTree(points) if elements is None else None
        unique, first, inverse = np.unique(
            points, axis=0, return_index=True, return_inverse=True
        )
        self.alias = first[inverse.ravel()]
        if elements is None:
            try:
                tri = Delaunay(points)
            except QhullError as error:
                raise ValueError("3D nodes do not form a tetrahedral mesh") from error
            # Coplanar facets of a cospherical point set may give zero-volume
            # simplices. Only the full-dimensional cells have a transform.
            valid = np.isfinite(tri.transform).all(axis=(1, 2))
            cells = tri.simplices[valid]
            self.transform = tri.transform[valid]
        else:
            cells = elements
            if cells.min() < 0 or cells.max() >= len(points):
                raise ValueError("tetrahedron node index out of bounds")
            canonical = np.sort(self.alias[cells], axis=1)
            if len(np.unique(canonical, axis=0)) != len(cells):
                raise ValueError("duplicate tetrahedron")
            vertices = points[cells]
            origin = vertices[:, -1:]
            edges = vertices[:, :-1] - origin
            try:
                gradients = np.linalg.inv(edges.transpose(0, 2, 1))
            except np.linalg.LinAlgError as error:
                raise ValueError("degenerate tetrahedron") from error
            condition = np.max(abs(edges), axis=(1, 2)) * np.max(
                abs(gradients), axis=(1, 2)
            )
            if not np.all(condition * np.finfo(float).eps < 1):
                raise ValueError("degenerate tetrahedron")
            self.transform = np.concatenate((gradients, origin), axis=1)
        if len(np.unique(self.alias[cells])) != len(unique):
            raise ValueError("3D mesh has nodes outside all tetrahedra")
        self.simplices = cells
        vertices = points[cells]
        low, high = vertices.min(axis=1), vertices.max(axis=1)
        # Up to three negative weights can each extend a coordinate by
        # one tolerance times the cell span. Pad before indexing so both
        # the tree radius and the final box test include that margin.
        pad = 3 * _WEIGHT_TOL * (high - low)
        self.low, self.high = low - pad, high + pad
        self.indices = {}
        self.last = None

    def _index(self, axes):
        # Index boxes by size so a few large cells do not set the search
        # radius for the entire mesh. A depth column uses projected boxes.
        low, high = self.low[:, axes], self.high[:, axes]
        centers = (low + high) / 2
        radii = np.max(np.maximum(high - centers, centers - low), axis=1)
        sizes = np.frexp(radii)[1]
        for size in np.unique(sizes):
            ids = np.flatnonzero(sizes == size)
            yield ids, cKDTree(centers[ids]), radii[ids].max()

    def _candidates(self, start, end):
        axes = tuple(np.flatnonzero(start == end))
        if len(axes) < 2:
            axes = (0, 1, 2)
        if axes not in self.indices:
            self.indices[axes] = list(self._index(axes))
        low, high = np.minimum(start, end), np.maximum(start, end)
        center = ((low + high) / 2)[list(axes)]
        half = (high - low)[list(axes)].max() / 2
        ids = np.concatenate(
            [
                group[
                    tree.query_ball_point(
                        center, (radius + half) * (1 + 1e-10), p=np.inf
                    )
                ]
                for group, tree, radius in self.indices[axes]
            ]
        )
        return ids[((self.low[ids] <= high) & (low <= self.high[ids])).all(axis=1)]

    def locate(self, point):
        point = tuple(point)
        if self.last is not None and point == self.last[0]:
            return self.last[1]
        p = np.asarray(point)
        if not np.isfinite(p).all():
            return -1, None
        ids = self._candidates(p, p)
        # Check every candidate before applying the tolerance. At a vertex
        # even a tiny residual weight can swamp the stored value.
        exact = (self.points[self.simplices[ids]] == p).all(axis=2)
        inside = np.flatnonzero(exact.any(axis=1))
        if len(inside):
            weights = exact.astype(float)
        else:
            t = self.transform[ids]
            w = np.einsum("mij,mj->mi", t[:, :-1], p - t[:, -1])
            weights = np.column_stack((w, 1 - w.sum(axis=1)))
            minimum = weights.min(axis=1)
            inside = np.flatnonzero(minimum >= 0)
            if not len(inside):
                inside = np.flatnonzero(minimum >= -_WEIGHT_TOL)
        if not len(inside):
            return -1, None
        row = inside[ids[inside].argmin()]
        result = int(ids[row]), weights[row]
        self.last = point, result
        return result

    def intervals(self, start, end):
        """Clip against all four affine half spaces, including disjoint pieces."""
        ids = self._candidates(start, end)
        # Use the same plane on both sides of a shared face. Computing a
        # grazing intersection from two inverse matrices can leave a gap.
        vertices = self.points[np.sort(self.alias[self.simplices[ids]])]
        a, b, c = vertices[:, _FACES].transpose(2, 0, 1, 3)
        normal = np.cross(b - a, c - a)
        height = np.einsum("mij,mij->mi", normal, vertices - a)
        offset = np.einsum("mij,mij->mi", normal, start - a)
        slope = normal @ (end - start)
        rates = slope / height
        # Each weight stays in [0, 1] inside the cell, so even a long
        # segment can span at most 1 / max(abs(rates)) of its parameter.
        scale = np.maximum(1, np.max(abs(rates), axis=1, keepdims=True))
        parallel = abs(rates) <= _WEIGHT_TOL * scale
        cuts = np.divide(-offset, slope, where=~parallel, out=np.zeros_like(slope))
        lo = np.max(cuts, axis=1, where=(rates > 0) & ~parallel, initial=0.0)
        hi = np.min(cuts, axis=1, where=(rates < 0) & ~parallel, initial=1.0)
        # On nearly parallel faces test the smaller endpoint weight instead
        # of dividing two roundoff errors. Never shift a crossing into a hole.
        endpoint = np.where(rates > 0, lo[:, None], hi[:, None])
        minimum = offset / height + rates * endpoint
        valid = ~np.any(parallel & (minimum < -_WEIGHT_TOL), axis=1)
        rows = np.flatnonzero(valid & (hi - lo > _FRACTION_TOL))
        covered = _ordered_intervals(ids, rows, lo, hi)
        # A grazing crossing can satisfy the tolerance in just one cell.
        # Resolve ownership at the common plane root on both sides. Keep
        # the tolerance along edges only where no cell contains the line.
        if len(rows) < 2 or not np.any(parallel[rows] & (minimum[rows] < 0)):
            yield from covered
            return
        i, j = np.nonzero(parallel[rows] & (slope[rows] != 0))
        i = rows[i]
        root = -offset[i, j] / slope[i, j]
        entering = rates[i, j] > 0
        left, right = lo.copy(), hi.copy()
        np.maximum.at(left, i[entering], root[entering])
        np.minimum.at(right, i[~entering], root[~entering])
        inside = rows[~np.any((slope[rows] == 0) & (minimum[rows] < 0), axis=1)]
        strict = _ordered_intervals(ids, inside, left, right)
        yield from _prefer_inside(strict, covered)


def _ordered_intervals(ids, rows, lo, hi):
    # A line on a shared face belongs to both cells. Count it only once.
    previous = 0.0
    for i in rows[np.lexsort((ids[rows], lo[rows]))]:
        first = max(previous, lo[i])
        if hi[i] - first > _FRACTION_TOL:
            yield first, hi[i], ids[i]
            previous = hi[i]


def _prefer_inside(strict, covered):
    """Overlay disjoint in-cell intervals on the tolerance-qualified union."""
    piece = next(strict, None)
    previous = 0.0
    for lo, hi, cell in covered:
        lo = max(lo, previous)
        while piece is not None and piece[0] < hi:
            if piece[0] - lo > _FRACTION_TOL:
                yield lo, piece[0], cell
            yield piece
            previous = lo = piece[1]
            piece = next(strict, None)
        if hi - lo > _FRACTION_TOL:
            yield lo, hi, cell


def tetrahedra(data, points, locator):
    elements = None
    if "elements" in data:
        elements = np.asarray(data["elements"])
        if (
            elements.ndim != 2
            or elements.shape[1] != 4
            or not len(elements)
            or elements.dtype.kind not in "iu"
        ):
            raise ValueError("3D elements must be a nonempty M x 4 integer array")
    if (
        isinstance(locator, Tetrahedra)
        and np.array_equal(locator.points, points)
        and (
            locator.elements is elements
            or (elements is not None and np.array_equal(locator.elements, elements))
        )
    ):
        return locator
    return Tetrahedra(points, elements)

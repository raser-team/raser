"""Body-fitted Gmsh mesh of the square 3D-LGAD pixel (dimensions in um)."""

import argparse
import json
import math
from pathlib import Path

import gmsh
import numpy as np

# Radial spacing in the diffusion layer and depth spacing around the tip [um].
FINE = 0.1
TRANSITION = 0.75  # from the shell to the surrounding square [um]
SIDE_STEPS = 5  # from the mid-point to a corner of that square


def sector(radius: float, shell: float, wall: float, half: float):
    """Mesh one eighth of the pixel, between a centre line and a diagonal."""
    geo, mesh = gmsh.model.geo, gmsh.model.mesh
    origin = geo.addPoint(0, 0, 0, FINE)
    lower = upper = origin
    previous = 0
    inner = 0.0
    # Each arc spans 45 degrees. Keep the same angles on successive circles.
    for outer in (radius, shell, shell + 2 * FINE):
        x = geo.addPoint(outer, 0, 0, FINE)
        d = outer / math.sqrt(2)
        y = geo.addPoint(d, d, 0, FINE)
        arc = geo.addCircleArc(x, origin, y)
        geo.mesh.setTransfiniteCurve(arc, 5)
        a, b = geo.addLine(lower, x), geo.addLine(upper, y)
        edges = [a, arc, -b] + ([-previous] if previous else [])
        face = geo.addPlaneSurface([geo.addCurveLoop(edges)])
        if previous:
            steps = math.ceil((outer - inner) / FINE - 1e-9)
            for edge in (a, b):
                geo.mesh.setTransfiniteCurve(edge, steps + 1)
            geo.mesh.setTransfiniteSurface(face)
        lower, upper, previous, inner = x, y, arc, outer

    # Join the rings to a square. Outside it the field varies slowly.
    square = shell + TRANSITION
    x = geo.addPoint(square, 0, 0, 0.4)
    y = geo.addPoint(square, square, 0, 0.4)
    edge = geo.addLine(x, y)
    geo.mesh.setTransfiniteCurve(edge, SIDE_STEPS + 1)
    loop = geo.addCurveLoop(
        [geo.addLine(lower, x), edge, -geo.addLine(upper, y), -previous]
    )
    geo.addPlaneSurface([loop])
    geo.synchronize()
    gmsh.option.setNumber("Mesh.Algorithm", 6)
    mesh.generate(2)
    tags, coords, _ = mesh.getNodes()
    points = coords.reshape(-1, 3)[:, :2]
    _, vertices = mesh.getElementsByType(2)
    indices = np.empty(int(tags.max()) + 1, dtype=int)
    indices[tags] = np.arange(len(tags))
    faces = indices[vertices.reshape(-1, 3)]

    # Grade the square out to the trench. A separate corner triangle keeps
    # the very thin wall cells perpendicular to the sides of the pixel.
    axis = np.r_[
        np.linspace(0, square, SIDE_STEPS + 1),
        square + (wall - square) * np.array([0.04, 0.14, 0.35, 0.65, 0.9, 1]),
        half,
    ]
    i, j = np.tril_indices(len(axis) - 1)
    keep = i >= SIDE_STEPS
    i, j = i[keep], j[keep]
    quads = np.stack(
        [axis[i[:, None] + [0, 1, 1, 0]], axis[j[:, None] + [0, 0, 1, 1]]], axis=2
    )
    outside = np.vstack([quads[:, [0, 1, 2]], quads[i > j][:, [0, 2, 3]]])
    triangles = np.vstack([points[faces], outside])
    return triangles.reshape(-1, 2)


def layers(length: float, radius: float, shell: float, epi: float, bottom: float):
    """Include both ends of the column and the shell, and grade into the bulk."""
    equator = length - radius
    tip = equator + shell
    mid = (equator - shell) / 2
    levels = list(np.linspace(0, mid, 4)) + [epi, bottom, (epi + bottom) / 2]
    for start, end in ((equator - shell, equator), (equator, length), (length, tip)):
        levels.extend(np.linspace(start, end, math.ceil((end - start) / FINE) + 1))
    for start, stop, sign in ((equator - shell, mid, -1), (tip, epi, 1)):
        step = FINE
        while abs(stop - start) > 1.5 * step:
            start += sign * step
            levels.append(start)
            step = min(1.6 * step, 4.0)
    return np.unique(np.round(levels, 10))


def pixel(device: dict):
    half = device["l_x"] / 2
    wall = half - device["trench_width_um"] / 2
    radius = device["column_width_um"] / 2
    shell = radius + device["column_diffusion_um"]
    length = device["column_depth_um"]
    epi, bottom = device["l_z"], device["trench_depth_um"]
    if not all(
        math.isfinite(v) for v in (half, wall, radius, shell, length, epi, bottom)
    ):
        raise ValueError("pixel dimensions must be finite")
    if (
        device["l_y"] != 2 * half
        or not 0 < radius < shell < shell + TRANSITION < wall < half
    ):
        raise ValueError(
            "the column, diffusion shell and trench must fit a square pixel"
        )
    if not radius + shell < length < epi - device["column_diffusion_um"]:
        raise ValueError(
            "column_depth_um must leave the tip and shell inside the epitaxy"
        )
    if not bottom > epi:
        raise ValueError("trench_depth_um must exceed l_z")

    gmsh.model.add("sector")
    xy = sector(radius, shell, wall, half)
    # Reflect in the diagonal and both axes. Merge only coincident seam nodes.
    copies = np.vstack([xy, xy[:, ::-1]])
    copies = np.vstack([copies, copies * [-1, 1]])
    copies = np.vstack([copies, copies * [1, -1]])
    plane, index = np.unique(np.round(copies, 10), axis=0, return_inverse=True)
    triangles = index.reshape(-1, 3)
    depth = layers(length, radius, shell, epi, bottom)
    n = len(plane)
    nodes = np.column_stack([depth.repeat(n), np.tile(plane + half, (len(depth), 1))])

    # Split shared faces along the same diagonal in adjacent prisms. Rank
    # by radius, breaking ties from the sector diagonal towards its axis,
    # so reflecting a sector also reflects the tetrahedra.
    order = np.lexsort(
        (-np.min(abs(plane), axis=1), np.round(np.linalg.norm(plane, axis=1), 8))
    )
    i, j, k = order[np.sort(np.argsort(order)[triangles], axis=1)].T
    prism = np.vstack(
        [
            np.column_stack([i, j, k, k + n]),
            np.column_stack([i, j, j + n, k + n]),
            np.column_stack([i, i + n, j + n, k + n]),
        ]
    )
    corners = nodes[prism]
    negative = np.linalg.det(corners[:, 1:] - corners[:, :1]) < 0
    prism[negative] = prism[negative][:, [1, 0, 2, 3]]
    cells = np.vstack([prism + layer * n for layer in range(len(depth) - 1)])
    center = np.all(np.linalg.norm(plane[triangles], axis=2) <= radius + 1e-9, axis=1)
    corners = plane[triangles]
    trench = np.any(
        np.all(corners >= wall - 1e-9, axis=1)
        | np.all(corners <= -wall + 1e-9, axis=1),
        axis=1,
    )
    back = triangles + (len(depth) - 1) * n
    return nodes, cells, triangles[center], np.vstack([triangles[trench], back])


def write(device: dict, output: Path) -> None:
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        nodes, cells, center, trench = pixel(device)
        gmsh.model.add("pixel")
        volume = gmsh.model.addDiscreteEntity(3)
        mesh = gmsh.model.mesh
        # DEVSIM coordinates are (depth, pixel x, pixel y) in cm.
        mesh.addNodes(3, volume, np.arange(1, len(nodes) + 1), nodes.ravel() / 1e4)
        mesh.addElementsByType(volume, 4, [], cells.ravel() + 1)
        gmsh.model.addPhysicalGroup(3, [volume], name="bulk")
        for name, faces in (("center", center), ("trench", trench)):
            surface = gmsh.model.addDiscreteEntity(2)
            mesh.addElementsByType(surface, 2, [], faces.ravel() + 1)
            gmsh.model.addPhysicalGroup(2, [surface], name=name)
        gmsh.option.setNumber("Mesh.MshFileVersion", 2.2)
        output.parent.mkdir(parents=True, exist_ok=True)
        gmsh.write(str(output))
        print(len(nodes), "nodes,", len(cells), "tetrahedra,", output)
    finally:
        gmsh.finalize()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", type=Path, default=Path(__file__).with_suffix(".msh")
    )
    write(
        json.loads(Path(__file__).with_suffix(".json").read_text()),
        parser.parse_args().output,
    )

"""
@Date       : 2025/06/05
@Author     : Tao Yang, Sen Zhao, Chenxi Fu
@version    : 2.0
"""

import itertools
import json
import math
import os
import re
from pathlib import Path

import devsim
import numpy as np
from scipy.sparse import coo_matrix, csr_matrix

from ..device.build_device import Detector
from ..device.build_device import HEMT_DOPING_REGIONS as _HEMT_DOPING_REGIONS
from ..device.cross_section import coupled_electrodes, front_heights, front_layers
from ..device.outer_edge import audit_msh
from ..model.material import LAYER_MATERIALS
from ..model.material import OXIDE_RELATIVE_PERMITTIVITY
from ..model.material import RELATIVE_PERMITTIVITY
from raser.supports.output import create_path
from raser.supports.output import output
from . import mesh_draw
from . import model_create
from .interpolation import strip_triangles
from .weighting import LAYER_PERMITTIVITY, METAL


# The keys each built-in mesh block of a device json needs.
_MESH_KEYS = {
    "1D_mesh": ("mesh_line", "region", "contact"),
    "2D_mesh": ("mesh_line", "region", "contact"),
    "gmsh_mesh": ("file", "region", "contact"),
}


# The bounds of a declared interface (cm) and how far devsim grows them.
_INTERFACE_BOUNDS = ("xl", "xh", "yl", "yh", "bloat")
_INTERFACE_BLOAT = 1e-10


def _solved_regions(mesh, region):
    """The regions a weighting field solves: the semiconductor and every oxide region."""
    return {
        entry["region"]
        for entry in mesh["region"]
        if entry["material"] in OXIDE_RELATIVE_PERMITTIVITY
    } | {region}


def check_weighting_interfaces(mesh, region, det_name):
    """The interface declarations a weighting field mesh must satisfy before
    devsim registers anything.

    Each entry needs `name`, `region0` and `region1`, each a non-empty
    string, and may give `xl`, `xh`, `yl`, `yh` and `bloat`, each a finite
    number of cm that is not a boolean; every end must name a region of the
    mesh and no interface may join a region to itself. Anything else is a
    `ValueError` that names the entry by its index, the field and its value,
    or the interface and the regions it names. The checks that need the
    final mesh -- that every pair of regions with shared edges is fully
    covered and tied, and that every oxide is reached -- run in
    `check_weighting_mesh` once devsim has built it. Here nothing is
    registered with devsim yet, so an error leaves no mesh to collide with a
    retry.
    """
    regions = {entry["region"] for entry in mesh["region"]}
    for number, interface in enumerate(mesh.get("interface", [])):
        entry = f"{det_name}: mesh.2D_mesh.interface[{number}]"
        missing = [key for key in ("name", "region0", "region1") if key not in interface]
        if missing:
            raise ValueError(f"{entry} lacks {', '.join(missing)}")
        for key in ("name", "region0", "region1"):
            if not isinstance(interface[key], str) or not interface[key]:
                raise ValueError(
                    f"{entry} has {key} = {interface[key]!r}, which is not a non-empty string"
                )
        for key in _INTERFACE_BOUNDS:
            value = interface.get(key, 0.0)
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
            ):
                raise ValueError(
                    f"{entry} ({interface['name']}) has {key} = {value!r}, "
                    "which is not a finite number of cm"
                )
        unknown = [
            end
            for end in (interface["region0"], interface["region1"])
            if end not in regions
        ]
        if unknown:
            raise ValueError(
                f"{det_name}: the interface {interface['name']} names "
                f"{', '.join(unknown)}, which the mesh does not have; "
                f"its regions are {', '.join(sorted(regions))}"
            )
        if interface["region0"] == interface["region1"]:
            raise ValueError(
                f"{det_name}: the interface {interface['name']} joins the region "
                f"{interface['region0']} to itself"
            )


def _coordinate_index(device, region):
    """The device-wide coordinate index of each node of a region."""
    return np.asarray(
        devsim.get_node_model_values(device=device, region=region, name="coordinate_index")
    ).astype(int)


def check_weighting_contacts(device, region, det_name, mesh):
    """Refuse an electrode whose nodes lie on the interface between solved regions.

    The built-in weighting field reads each contact charge from the one region it
    is registered on, so neither the two sides of an interface electrode nor a
    conductive path crossing the interface can be seen. Checking the device-wide
    `coordinate_index` keeps outer-surface pads valid regardless of oxide thickness.
    """
    solved = _solved_regions(mesh, region)
    if len(solved) <= 1:
        return
    index = {name: _coordinate_index(device, name) for name in solved}
    places = {name: set(index[name].tolist()) for name in solved}
    for contact in devsim.get_contact_list(device=device):
        owners = devsim.get_region_list(device=device, contact=contact)
        if not owners or owners[0] not in solved:
            continue
        owner = owners[0]
        elements = devsim.get_element_node_list(
            device=device, region=owner, contact=contact
        )
        contact_at = {int(index[owner][node]) for element in elements for node in element}
        across = sorted(other for other in solved - {owner} if contact_at & places[other])
        if across:
            raise ValueError(
                f"{det_name}: the electrode {contact} lies on the interface between "
                f"{owner} and {', '.join(across)}; the built-in weighting field reads an "
                "electrode's charge from the one region it is registered on and cannot "
                "integrate both sides of an electrode on a material interface; put it on "
                "the outer surface of one region"
            )


def _interface_box(interface):
    """The rectangle (xl, xh, yl, yh) in cm whose nodes devsim puts on a
    declared interface, or None when it holds none: on each axis the two
    bounds in order, unbounded where it omits one, grown by its `bloat`; a
    negative `bloat` that shrinks an axis past empty leaves no rectangle."""
    bloat = interface.get("bloat", _INTERFACE_BLOAT)
    box = []
    for low, high in (("xl", "xh"), ("yl", "yh")):
        ends = (interface.get(low, -math.inf), interface.get(high, math.inf))
        box += [min(ends) - bloat, max(ends) + bloat]
    if box[0] > box[1] or box[2] > box[3]:
        return None
    return tuple(box)


def _inside(start, end, box):
    """The part (t0, t1) of the segment start + t (end - start), 0 <= t <= 1,
    that lies in `box`, or None."""
    low, high = 0.0, 1.0
    for axis, (lower, upper) in enumerate((box[:2], box[2:])):
        step = end[axis] - start[axis]
        if step == 0:
            if not lower <= start[axis] <= upper:
                return None
            continue
        one, other = sorted(((lower - start[axis]) / step, (upper - start[axis]) / step))
        low, high = max(low, one), min(high, other)
    return (low, high) if low <= high else None


def _covered(start, end, boxes):
    """Whether the declared boxes together cover the segment from start to end."""
    reach = 0.0
    for low, high in sorted(filter(None, (_inside(start, end, box) for box in boxes))):
        if low > reach:
            return False
        reach = max(reach, high)
    return reach >= 1.0


class _Joined:
    """Union-find over (region, coordinate index) nodes."""

    def __init__(self):
        self.parent = {}

    def find(self, node):
        self.parent.setdefault(node, node)
        while self.parent[node] != node:
            self.parent[node] = self.parent[self.parent[node]]
            node = self.parent[node]
        return node

    def join(self, one, other):
        self.parent[self.find(one)] = self.find(other)


def _interface_pairs(device, interface):
    """The coordinate indices of the node pairs devsim ties by the equations of
    an interface, read from the interface itself: the nodes of its elements
    are not always all of them."""
    devsim.interface_model(
        device=device, interface=interface, name="weighting_check_coordinate",
        equation="coordinate_index@r0",
    )  # fmt: skip
    try:
        pairs = devsim.get_interface_model_values(
            device=device, interface=interface, name="weighting_check_coordinate"
        )
    except devsim.error:
        # devsim refuses to read a model of an interface that got no node
        # pair, every one of its nodes being held by an earlier interface
        pairs = []
    devsim.delete_interface_model(
        device=device, interface=interface, name="weighting_check_coordinate"
    )
    return {int(node) for node in pairs}


def check_weighting_mesh(device, region, det_name, mesh):
    """Check the built weighting-field mesh against the edges it really shares
    and the node pairs devsim really ties.

    devsim lets a later declared region take precedence over an earlier one,
    so the rectangles of the device json do not say which regions end up
    sharing an edge: a background semiconductor, an `air` slot, and an
    interface limited to part of an edge all read differently on the final
    mesh. Two solved regions share an edge when both hold its two coordinate
    indices as an edge of their triangles. Three checks follow, each a
    `ValueError`:

    - every shared edge lies in the boxes (bounds grown by `bloat`) of the
      interfaces declared for that pair of regions, one or several that meet;
      the error names the pairs and the first edge left out;
    - at both ends of every shared edge, the equations devsim built tie the
      nodes of the two regions, through one interface or through others at the
      same place. Where only the two meet, the node is on no interface devsim
      built -- it builds the first declaration of a name only, and of it the
      nodes inside its grown bounds -- and the error names the place and the
      two regions. devsim puts a node where three solved regions meet on one
      interface only, so the third region keeps a potential of its own there:
      the error names the place and the regions apart; oxides of one
      permittivity that meet there are one region;
    - every node of every oxide is reached from `region` along the edges of
      the regions and the pairs devsim ties, so no part of an oxide floats:
      the error names the oxide and a place of the part left out.
    """
    solved = _solved_regions(mesh, region)
    if len(solved) == 1:
        return
    joined, tied = _Joined(), _Joined()
    edges: dict[str, set[tuple[int, int]]] = {}
    places: dict[int, tuple[float, float]] = {}
    holders: dict[int, set[str]] = {}
    for name in solved:
        index = _coordinate_index(device, name)
        x, y = (
            devsim.get_node_model_values(device=device, region=name, name=axis)
            for axis in ("x", "y")
        )
        places.update({int(node): (x[k], y[k]) for k, node in enumerate(index)})
        for node in index.tolist():
            holders.setdefault(node, set()).add(name)
        edges[name] = set()
        for element in devsim.get_element_node_list(device=device, region=name):
            for one, other in zip(element, element[1:] + element[:1]):
                ends = sorted((int(index[one]), int(index[other])))
                edges[name].add((ends[0], ends[1]))
                joined.join((name, ends[0]), (name, ends[1]))
    boxes: dict[frozenset, list] = {}
    # every declaration counts, two of one name too: devsim is given them all
    for entry in mesh.get("interface", []):
        box = _interface_box(entry)
        if box is not None:
            pair = frozenset((entry["region0"], entry["region1"]))
            boxes.setdefault(pair, []).append(box)
    for name in devsim.get_interface_list(device=device):
        first, second = devsim.get_region_list(device=device, interface=name)
        if not {first, second} <= solved:
            continue
        for node in _interface_pairs(device, name):
            joined.join((first, node), (second, node))
            tied.join((first, node), (second, node))

    def where(node):
        return "({:.6g}, {:.6g}) cm".format(*places[node])

    names = sorted(solved)
    pairs = [
        (one, other, sorted(edges[one] & edges[other]))
        for number, one in enumerate(names)
        for other in names[number + 1 :]
        if edges[one] & edges[other]
    ]
    uncovered = [
        (one, other, gaps[0])
        for one, other, shared in pairs
        if (
            gaps := [
                edge
                for edge in shared
                if not _covered(
                    places[edge[0]], places[edge[1]], boxes.get(frozenset((one, other)), [])
                )
            ]
        )
    ]
    if uncovered:
        listed = ", ".join(f"({one}, {other})" for one, other, _ in uncovered)
        one, other, edge = uncovered[0]
        raise ValueError(
            f"{det_name}: the solved regions {listed} share mesh edges that no interface "
            "covers, or that an interface covers only in part (the first from "
            f"{where(edge[0])} to {where(edge[1])} between {one} and {other}); write the "
            "interfaces of each pair into mesh.2D_mesh.interface, spanning every shared edge"
        )
    for one, other, shared in pairs:
        for node in sorted({end for edge in shared for end in edge}):
            if tied.find((one, node)) == tied.find((other, node)):
                continue
            meeting = sorted(holders[node])
            if len(meeting) == 2:
                raise ValueError(
                    f"{det_name}: at {where(node)} the solved regions {one} and {other} "
                    "meet, but no interface devsim built ties their nodes there, so the "
                    "potential is not continuous there: devsim builds only the first "
                    "declaration of a name, and of it only the nodes inside its bounds "
                    "grown by bloat; give each declaration a name of its own and let one "
                    "reach that node"
                )
            groups: dict = {}
            for name in meeting:
                groups.setdefault(tied.find((name, node)), []).append(name)
            apart = " apart from ".join(", ".join(group) for group in groups.values())
            raise ValueError(
                f"{det_name}: at {where(node)} the solved regions {', '.join(meeting)} meet, "
                f"but the interfaces devsim built there leave {apart}: devsim puts a node "
                "where three solved regions meet on one interface only, so the potential "
                "is not continuous there; make oxides of one permittivity that meet there "
                "one region, or keep three solved regions from meeting at a node"
            )
    roots = {joined.find(node) for node in joined.parent if node[0] == region}
    for name in names:
        if name == region:
            continue
        for node in sorted(node for (owner, node) in joined.parent if owner == name):
            if joined.find((name, node)) not in roots:
                raise ValueError(
                    f"{det_name}: no interface joins the part of {name} at {where(node)} "
                    f"to {region}; write every interface between the regions the "
                    "weighting field solves into mesh.2D_mesh.interface, and keep no part "
                    "of an oxide apart from them"
                )


def _front_of_row(points, layers, heights, pitch, contacts):
    """Add the front layers to the stitched silicon surface. A metal can
    cross the join between pitches. Its faces bound the solved region,
    never the cut through the metal at that join."""
    depth, across = points.T
    surface = np.flatnonzero(depth == 0)
    surface = surface[np.argsort(across[surface])]
    columns, rows = across[surface], np.asarray(heights) * 1e-4
    middle = (columns[1:] + columns[:-1]) / 2 * 1e4
    owner = np.zeros((len(rows) - 1, len(middle)), dtype=int)
    for layer in layers:
        if layer.electrode is None:
            continue
        within = (layer.bottom < heights[1:]) & (heights[:-1] < layer.top)
        covered = layer.material_at(middle % pitch) == layer.material
        # The strip number follows the centre of the metal, including the
        # part that continues at the other end of the repeated interval.
        names = contacts[layer.electrode]
        strip = np.floor((middle[covered] - math.remainder(layer.centre, pitch)) / pitch).astype(int)
        owner[np.ix_(within, covered)] = names[strip % len(names)]
    nodes = np.arange(owner.size + len(rows) + len(middle)).reshape(len(rows), len(columns))
    corners = np.stack([nodes[:-1, :-1], nodes[:-1, 1:], nodes[1:, 1:], nodes[1:, :-1]], axis=-1)
    triangles = corners[owner == 0][:, [[0, 1, 2], [0, 2, 3]]].reshape(-1, 3)
    metals = {}
    for electrode in np.unique(owner[owner != 0]):
        around = corners[owner == electrode][:, [[0, 1], [1, 2], [2, 3], [3, 0]]].reshape(-1, 2)
        faces, count = np.unique(np.sort(around, axis=1), axis=0, return_counts=True)
        faces = faces[count == 1]
        # At a row end the outside of a metal has no adjacent triangle.
        column = faces % len(columns)
        outside = (column == 0).all(axis=1) | (column == len(columns) - 1).all(axis=1)
        metals[electrode] = faces[~outside]
    # the first row is the surface of the silicon itself; the inside of a
    # metal has no node
    kept = np.unique(triangles)
    kept = kept[kept >= len(columns)]
    number = np.full(nodes.size, -1)
    number[: len(columns)] = surface
    number[kept] = len(depth) + np.arange(len(kept))
    places = np.column_stack([-rows[kept // len(columns)], columns[kept % len(columns)]])
    for name, faces in metals.items():
        metals[name] = number[faces]
        if (metals[name] < 0).any():
            raise ValueError("a metal contact has a face inside another conductor")
    return places, number[triangles], metals


def _set_layer_permittivity(device, region, layers, pitch):
    """Give every edge of `region` the permittivity of the triangles on its
    two sides, each weighted with the length it adds to the face the edge
    crosses, as the flux through that face asks for."""
    places = np.column_stack(
        [devsim.get_node_model_values(device=device, region=region, name=axis) for axis in "xy"]
    )
    triangles = np.array(devsim.get_element_node_list(device=device, region=region))
    centre = places[triangles].mean(axis=1) * 1e4
    relative = np.where(centre[:, 0] < 0, 1.0, RELATIVE_PERMITTIVITY["Si"])
    for layer in layers:
        within = (-layer.top < centre[:, 0]) & (centre[:, 0] < -layer.bottom)
        # a metal has no triangle
        relative[within] = [LAYER_MATERIALS[m].permittivity for m in layer.material_at(centre[within, 1] % pitch)]
    faces: list[np.ndarray] = []
    ends: list[np.ndarray] = []
    for corner in range(3):
        apex, one, other = (triangles[:, (corner + k) % 3] for k in range(3))
        a, b = places[one] - places[apex], places[other] - places[apex]
        faces.append((a * b).sum(axis=1) / np.abs(a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0]))
        ends.append(np.sort(np.column_stack([one, other]), axis=1))
    face, edge, shape = np.concatenate(faces), np.concatenate(ends).T, (len(places),) * 2
    total = coo_matrix((face, edge), shape).tocsr()
    weighted = coo_matrix((face * np.tile(relative, 3), edge), shape).tocsr()
    devsim.edge_from_node_model(device=device, region=region, node_model="node_index")
    low, high = np.sort([
        np.array(devsim.get_edge_model_values(device=device, region=region, name=f"node_index@n{end}")).astype(int)
        for end in (0, 1)
    ], axis=0)
    crossed, flux = np.asarray(total[low, high]).ravel(), np.asarray(weighted[low, high]).ravel()
    # the diagonal of a rectangle has no face and carries no flux
    has_face = crossed > 1e-9 * crossed.max()
    values = np.ones(len(low))
    values[has_face] = flux[has_face] / crossed[has_face] / RELATIVE_PERMITTIVITY["Si"]
    devsim.edge_solution(device=device, region=region, name=LAYER_PERMITTIVITY)
    devsim.set_edge_values(device=device, region=region, name=LAYER_PERMITTIVITY, values=values.tolist())


def _delete_device_and_mesh(name, devices=()):
    """Delete the devsim device and mesh `name`, ignoring each one that was not
    registered; a device of that name in `devices`, there before this build,
    is kept."""
    for delete, named in (
        (devsim.delete_device, {"device": name}),
        (devsim.delete_mesh, {"mesh": name}),
    ):
        if named.get("device") in devices:
            continue
        try:
            delete(**named)
        except devsim.error:
            pass


def _name_lost_regions(device, regions, interfaces, det_name, error=None):
    """Raise a `ValueError` naming each of `regions` that the final mesh of
    `device` no longer has -- a region declared after it, an `air` slot say,
    covers all of it -- with the declared `interfaces` that name it."""
    lost = sorted(set(regions) - set(devsim.get_region_list(device=device)))
    if not lost:
        return
    named = [
        interface["name"]
        for interface in interfaces
        if {interface["region0"], interface["region1"]} & set(lost)
    ]
    on = f" (the interfaces {', '.join(named)} name it)" if named else ""
    raise ValueError(
        f"{det_name}: the final mesh has no region {', '.join(lost)} left{on}: a "
        "region declared after it covers all of it; shrink or move the region that "
        "covers it, or remove the covered region from mesh.2D_mesh.region together "
        "with its interfaces"
    ) from error


def _declared(mesh):
    """What a mesh block that devsim cannot build from holds, said in its keys."""
    said = []
    for key, value in mesh.items():
        inside = value.items() if isinstance(value, dict) else [(None, value)]
        for below, leaf in inside:
            name = f"mesh.{key}" + (f".{below}" if below is not None else "")
            plain = leaf is None or isinstance(leaf, (str, int, float, bool))
            said.append(f"{name} = {json.dumps(leaf)}" if plain else name)
    return ", ".join(said)


_HEMT_DOPING_KEYS = ("Acceptors", "Donors", "Acceptors_ir", "Donors_ir")


def _require_doping_value(value, name):
    """A HEMT doping value is an expression; null and a boolean are not."""
    if value is None or isinstance(value, bool):
        raise TypeError(f"{name} must be a doping expression, not {value!r}")


def _require_zero_ir(value, name):
    """drift_diffusion_v1 has no bound charge from irradiation doping."""
    if value is None or isinstance(value, bool):
        raise TypeError(f"{name} must be a doping expression, not {value!r}")
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = None
    if number is None or not math.isfinite(number) or number != 0.0:
        raise NotImplementedError(
            "HEMT drift_diffusion_v1 does not support non-zero irradiation doping (*_ir)"
        )


def validate_hemt_doping(doping):
    """Check the doping a HEMT drift_diffusion_v1 solve accepts.

    Pure Python, so that the transport entry point and the mesh share it
    without building anything in DEVSIM.  A null or boolean doping value is a
    `TypeError`, an unknown key or region a `ValueError`, and non-zero
    irradiation doping (*_ir) is unsupported by this model.
    """
    if not isinstance(doping, dict):
        raise TypeError("doping must be a mapping")
    unknown_top = set(doping) - set(_HEMT_DOPING_KEYS) - {"by_region"}
    if unknown_top:
        raise ValueError(f"Unknown keys in HEMT doping: {sorted(unknown_top)}")
    for name in _HEMT_DOPING_KEYS:
        if name in doping:
            _require_doping_value(doping[name], name)
    by_region = doping.get("by_region", {})
    if not isinstance(by_region, dict):
        raise TypeError("doping.by_region must be a mapping")
    unknown_regions = set(by_region) - set(_HEMT_DOPING_REGIONS)
    if unknown_regions:
        raise ValueError(f"Unknown HEMT doping regions: {sorted(unknown_regions)}")
    for region, local in by_region.items():
        if not isinstance(local, dict):
            raise TypeError(f"doping.by_region[{region}] must be a mapping")
        stray = set(local) - set(_HEMT_DOPING_KEYS)
        if stray:
            raise ValueError(
                f"Unknown keys in doping.by_region[{region}]: {sorted(stray)}"
            )
        for name in _HEMT_DOPING_KEYS:
            if name in local:
                _require_doping_value(local[name], f"doping.by_region[{region}].{name}")
    for name in ("Acceptors_ir", "Donors_ir"):
        if name in doping:
            _require_zero_ir(doping[name], name)
        for region, local in by_region.items():
            if name in local:
                _require_zero_ir(local[name], f"doping.by_region[{region}].{name}")


def _voronoi_couple(mesh, points, cells, vertices, volume):
    """Give every edge the area of its Voronoi face, in cm².

    DEVSIM's EdgeCouple adds the absolute area of each tetrahedron's part, which
    is too large where a circumcentre lies outside its tetrahedron or face.
    """
    local = vertices - vertices[:, :1]
    inner = np.linalg.inv(local[:, 1:]).transpose(0, 2, 1)
    gradients = np.concatenate([-inner.sum(axis=1, keepdims=True), inner], axis=1)
    # Height of the circumcentre above the face opposite each vertex, negative beyond
    # it, over the length of that vertex's gradient.
    centre = np.einsum("ei,eia->ea", (local**2).sum(axis=2) / 2, gradients)
    height = np.einsum("eia,ea->ei", gradients, centre) + [1, 0, 0, 0]
    height /= (gradients**2).sum(axis=2)
    # In face ijk: length / 2 * cot(angle at k) * height / 2, here over the length.
    part = np.zeros((len(cells), 4, 4))
    for i, j, k, m in itertools.permutations(range(4)):
        sides = local[:, i] - local[:, k], local[:, j] - local[:, k]
        part[:, i, j] += (sides[0] * sides[1]).sum(axis=1) * height[:, m]
    part /= 24 * volume[:, None, None]
    rows, columns = np.repeat(cells, 4, axis=1), np.tile(cells, (1, 4))
    matrix = csr_matrix((part.ravel(), (rows.ravel(), columns.ravel())), (len(points),) * 2)
    devsim.edge_from_node_model(**mesh, node_model="node_index")
    start, end = (
        np.asarray(
            devsim.get_edge_model_values(**mesh, name=f"node_index@n{i}"), dtype=np.intp
        )
        for i in range(2)
    )
    length = np.linalg.norm(points[start] - points[end], axis=1)
    couple = np.asarray(matrix[start, end]).ravel() * length
    # Compare with the length of the same edge, as the cells of a mesh differ in size.
    # Rounding grows with the cube of a cell's aspect ratio: 2e-9 of the squared
    # length at 200, 1e-7 at 2000.
    negative = np.sum(couple < -1e-7 * length**2)
    if negative:
        raise ValueError(
            f"{negative} edges have a negative Voronoi face, which makes carrier "
            "densities negative: the mesh must be Delaunay, with the circumcentres "
            "of its outer cells and faces inside the region"
        )
    couple = np.maximum(couple, 0)
    matrix = csr_matrix((np.repeat(volume / 12, 16), (rows.ravel(), columns.ravel())), matrix.shape)
    devsim.edge_solution(**mesh, name="TetrahedronEdgeVolume")
    devsim.set_edge_values(
        **mesh, name="TetrahedronEdgeVolume", values=np.asarray(matrix[start, end]).ravel().tolist()
    )
    for i in range(2):
        devsim.set_parameter(
            **mesh, name=f"edge_node{i}_volume_model", value="TetrahedronEdgeVolume"
        )
    devsim.edge_solution(**mesh, name="VoronoiCouple")
    devsim.set_edge_values(**mesh, name="VoronoiCouple", values=couple.tolist())
    devsim.set_parameter(**mesh, name="edge_couple_model", value="VoronoiCouple")


def _tetrahedral_quadrature(device, region, doping):
    """Lump each linear tetrahedron's volume onto its four nodes, in cm³."""
    mesh = dict(device=device, region=region)
    points = np.column_stack([
        devsim.get_node_model_values(**mesh, name=axis) for axis in "xyz"
    ])
    cells = np.asarray(devsim.get_element_node_list(**mesh), dtype=np.intp)
    vertices = points[cells]
    share = np.abs(np.linalg.det(vertices[:, 1:] - vertices[:, :1])) / 24
    volume = np.bincount(cells.ravel(), np.repeat(share, 4), minlength=len(points))
    if not np.all(np.isfinite(volume)) or np.any(volume <= 0) or np.any(share <= 0):
        raise ValueError("tetrahedra and nodes must have finite positive volumes")
    devsim.node_solution(**mesh, name="TetrahedronVolume")
    devsim.set_node_values(**mesh, name="TetrahedronVolume", values=volume.tolist())
    devsim.set_parameter(**mesh, name="node_volume_model", value="TetrahedronVolume")
    # The mean of a cell model at a node takes the same shares. DEVSIM lists each
    # tetrahedron at its six edges, and three of them meet in each corner.
    devsim.element_solution(**mesh, name="TetrahedronShare")
    devsim.set_element_values(
        **mesh, name="TetrahedronShare", values=np.repeat(share / 3, 6).tolist()
    )
    for end in "01":
        devsim.set_parameter(
            **mesh, name=f"element_node{end}_volume_model", value="TetrahedronShare"
        )
    _voronoi_couple(mesh, points, cells, vertices, 4 * share)
    if doping is None:
        return
    if set(doping) != {"Donors", "Acceptors"}:
        raise ValueError("tetrahedral quadrature requires only Donors and Acceptors")

    for axis in "xyz":
        devsim.element_from_node_model(**mesh, node_model=axis)
        terms = "+".join(f"{axis}@en{i}" for i in range(4))
        devsim.element_model(**mesh, name=f"Centre_{axis}", equation=f"0.25*({terms})")
    for name in ("Donors", "Acceptors"):
        expr = re.sub(r"\b([xyz])\b", r"Centre_\1", str(doping[name]))
        devsim.element_model(**mesh, name=f"Cell_{name}", equation=expr)
        # DEVSIM lists each tetrahedron at its six edges. The centroid is common.
        density = np.asarray(devsim.get_element_model_values(
            **mesh, name=f"Cell_{name}"
        )).reshape(len(cells), 6)[:, 0]
        if np.any(density < 0) or not np.all(np.isfinite(density)):
            raise ValueError(f"invalid cell concentration for {name}")
        amount = np.bincount(cells.ravel(), np.repeat(share * density, 4))
        devsim.node_solution(**mesh, name=f"Integrated{name}")
        devsim.set_node_values(**mesh, name=f"Integrated{name}", values=(amount / volume).tolist())
    model_create.CreateNodeModel(device, region, "IntegratedDoping", "IntegratedDonors-IntegratedAcceptors")


class DevsimMesh:
    def __init__(self, my_d: Detector, devsim_solve_paras, output_directory=None, cells_either_side=0):
        # The mesh of the device is one cell of a row of equal electrodes:
        # copies of it are laid side by side, this many on either side.
        self.my_d = my_d
        self.cells_either_side = cells_either_side
        self.pitch = my_d.p_x
        self.device_dict = my_d.device_dict
        self.det_name = my_d.det_name
        self.dimension = my_d.dimension
        self.device = my_d.device
        self.region = my_d.region
        self.solve_paras = devsim_solve_paras
        self.output_directory = output_directory
        self.file = my_d.file

    def mesh_define(self, write=True):
        """Build the mesh and its doping in devsim; with `write`, draw the
        doping and write the mesh into the output directory."""
        self._check_mesh()
        if self.cells_either_side or self._front_layers():
            self.createRowOfCells()
        elif self.dimension == 1:
            self.create1DMesh()
        elif self.dimension == 2:
            if self.device_dict["mesh"].get("gmsh_mesh"):
                self.createGmshMesh()
            elif self.device_dict["mesh"]["2D_mesh"].get("symmetric_triangles", False) is not False:
                self.createRowOfCells()
            else:
                self.create2DMesh()
        elif self.dimension == 3:
            self.createGmshMesh()
        else:
            raise ValueError(self.dimension)

        self.setDoping()
        if self.dimension == 3 and self.device_dict["mesh"]["gmsh_mesh"].get("tetrahedral_quadrature"):
            doping = None if self.solve_paras["weightfield"] else self.device_dict["doping"]
            _tetrahedral_quadrature(self.device, self.region, doping)
        if self._is_outer_edge() and not self.solve_paras["weightfield"]:
            self._outer_surfaces()
        if not write:
            return
        if self.output_directory is None:
            path = output(__file__, "default")
        else:
            path = str(create_path(Path(self.output_directory)))
        if self.solve_paras["weightfield"]:
            # its regions are dielectric: not written over the mesh of the field
            path = str(create_path(Path(path) / "weightingfield"))
        else:
            self.drawDoping(path)

        devsim.write_devices(file=os.path.join(path, self.det_name+".dat"),type="tecplot")

    def _front_layers(self):
        """The layers a weighting field is solved in besides the silicon. Asked
        of the detector itself, not of its `Reading`: a device without them
        keeps its field nodes."""
        raw = getattr(self.my_d, "_d", self.my_d)
        if not self.solve_paras["weightfield"] or "cross_section" not in raw.device_dict:
            return ()
        return front_layers(self.device_dict)

    def _is_outer_edge(self) -> bool:
        """Outer-edge sections are validated as single-cell 2D Gmsh meshes; check
        `mesh.gmsh_mesh` before probing `outer_edge_section` so `2D_mesh` solves
        such as HEMT do not record an extraneous `keys.outer_edge_section` read."""
        return bool(
            not self.cells_either_side
            and self.dimension == 2
            and self.device_dict["mesh"].get("gmsh_mesh")
            and "outer_edge_section" in self.device_dict
        )

    def _outer_surfaces(self):
        """Lump exposed line segments onto their two silicon control volumes."""
        bc = self.device_dict["boundary_conditions"]
        density = bc["front_passivation"]["fixed_interface_charge_cm2"]
        speed = bc["cut_edge"].get("surface_recombination_velocity_cm_s", 0.0)
        self.solve_paras["front_sheet"] = bool(density)
        self.solve_paras["cut_recombination"] = bool(speed)
        if not density and not speed:
            return
        region = dict(device=self.device, region=self.region)
        depth, lateral, area = (
            np.array(devsim.get_node_model_values(**region, name=name))
            for name in ("x", "y", "NodeVolume")
        )

        def install(name, select, coordinate, value, exclude=()):
            ids = np.flatnonzero(select)
            ids = ids[np.argsort(coordinate[ids])]
            length = np.zeros_like(area)
            mid = (coordinate[ids[:-1]] + coordinate[ids[1:]]) / 2
            half = np.diff(coordinate[ids]) / 2
            for low, high in exclude:
                half[(low * 1e-4 < mid) & (mid < high * 1e-4)] = 0
            length[ids[:-1]] += half
            length[ids[1:]] += half
            devsim.node_solution(**region, name=name)
            devsim.set_node_values(**region, name=name, values=(value * length / area).tolist())

        if density:
            section = self.device_dict["outer_edge_section"]
            covered = [
                section[f"{port}_contact_um"]
                for port in ("bias_ring", "guard_ring", "channel_stop")
                if bc["ports"][port]["dc"] != "unconnected"
            ]
            install("FrontSheetDensity", depth == 0, lateral, density, covered)
        if speed:
            install("CutSurfaceRate", lateral == lateral.max(), depth, speed)

    def _check_mesh(self):
        """A ValueError, before devsim is called, when the device json has not
        the block its mesh is built from or the block lacks a key: mesh.1D_mesh
        in one dimension, mesh.gmsh_mesh in three, and in two mesh.gmsh_mesh
        when it is given, else mesh.2D_mesh. Likewise when a Gmsh mesh asks for
        tetrahedral_quadrature with a value that is not a boolean, in two
        dimensions, or with several regions."""
        mesh = self.device_dict.get("mesh")
        # Only the keys the build reads: what a solve reads names its field.
        if self.dimension == 1:
            name = "1D_mesh"
        elif self.dimension == 2:
            name = "gmsh_mesh" if (mesh or {}).get("gmsh_mesh") else "2D_mesh"
        elif self.dimension == 3:
            name = "gmsh_mesh"
        else:
            raise ValueError(self.dimension)
        block = (mesh or {}).get(name)
        if not block:
            if "mesh" not in self.device_dict:
                declared = "the device json has no mesh"
            elif not mesh:
                declared = f"its mesh is {json.dumps(mesh)}"
            else:
                declared = f"its mesh gives {_declared(mesh)}"
            raise ValueError(
                f"{self.det_name}: no mesh.{name} to build its {self.dimension}D mesh in devsim; {declared}. "
                f"Write mesh.{name} with {', '.join(_MESH_KEYS[name])} into the device json, "
                f"or import a TCAD field: raser field {self.det_name} -ext=<TCAD_FILE>"
            )
        if missing := [f"mesh.{name}.{key}" for key in _MESH_KEYS[name] if key not in block]:
            raise ValueError(f"{self.det_name}: the device json has no {', '.join(missing)}")
        if name == "gmsh_mesh":
            option = f"{self.det_name}: mesh.gmsh_mesh.tetrahedral_quadrature"
            quadrature = block.get("tetrahedral_quadrature", False)
            if not isinstance(quadrature, bool):
                raise ValueError(f"{option} must be true or false")
            if quadrature and (self.dimension != 3 or len(block["region"]) != 1):
                raise ValueError(f"{option} needs a 3D mesh of a single region")

    def _regions(self, mesh, keep_air=True):
        """The regions of a mesh block as devsim is given them. For a weighting
        field the material of each is replaced by "gas", a dielectric; an oxide
        keeps its own, which gives its permittivity; "air", the space left for
        an electrode, stays unless `keep_air` is False."""
        if not self.solve_paras["weightfield"]:
            return mesh["region"]
        return [
            region
            if region["material"] in OXIDE_RELATIVE_PERMITTIVITY or (keep_air and region["material"] == "air")
            else {**region, "material": "gas"}
            for region in mesh["region"]
        ]

    def create1DMesh(self):
        mesh_name = self.device
        devsim.create_1d_mesh(mesh=mesh_name)
        mesh = self.device_dict["mesh"]["1D_mesh"]
        for mesh_line in mesh["mesh_line"]:
            devsim.add_1d_mesh_line(mesh=mesh_name, **mesh_line)
        for region in self._regions(mesh):
            devsim.add_1d_region   (mesh=mesh_name, **region)
        for contact in mesh["contact"]:
            devsim.add_1d_contact  (mesh=mesh_name, **contact)
        devsim.finalize_mesh(mesh=mesh_name)
        devsim.create_device(mesh=mesh_name, device=mesh_name)
        if self.solve_paras["weightfield"]:
            try:
                check_weighting_contacts(mesh_name, self.region, self.det_name, mesh)
            except Exception:
                _delete_device_and_mesh(mesh_name)
                raise

    def create2DMesh(self, mesh_name=None):
        mesh_name = mesh_name or self.device
        mesh = self.device_dict["mesh"]["2D_mesh"]
        if self.solve_paras["weightfield"]:
            # Pure declarations before devsim registers the mesh: an error
            # here leaves no mesh to collide with a retry.
            check_weighting_interfaces(mesh, self.region, self.det_name)
        devices = set(devsim.get_device_list())
        devsim.create_2d_mesh(mesh=mesh_name)
        # From here on a failure deletes what this build registered, so that
        # the same name can be built again after the input is fixed.
        registered = []
        try:
            for mesh_line in mesh["mesh_line"]:
                devsim.add_2d_mesh_line(mesh=mesh_name, **mesh_line)
            for region in self._regions(mesh):
                # Must define material regions before air regions when material borders not clarified!
                devsim.add_2d_region(mesh=mesh_name, **region)
            for contact in mesh["contact"]:
                devsim.add_2d_contact(mesh=mesh_name, **contact)
            if self.solve_paras["weightfield"]:
                # the interfaces that join the oxides to the semiconductor and to
                # each other, all of them checked before devsim is given any
                solved = _solved_regions(mesh, self.region)
                registered = [
                    interface
                    for interface in mesh.get("interface", [])
                    if {interface["region0"], interface["region1"]} <= solved
                ]
            # HEMT_TRANSPORT_V1_INTERFACE
            if (
                self.device_dict.get("hemt_physics", {}).get("transport_model")
                == "drift_diffusion_v1"
            ):
                registered = mesh.get("interface", [])
                if not registered:
                    raise ValueError("HEMT transport requires a configured mesh interface")
            for interface in registered:
                devsim.add_2d_interface(mesh=mesh_name, **interface)
            devsim.finalize_mesh(mesh=mesh_name)
            try:
                devsim.create_device(mesh=mesh_name, device=mesh_name)
            except devsim.error as error:
                # devsim refuses an interface or a contact whose region is gone;
                # the device it leaves half made says which
                if mesh_name not in devices and mesh_name in devsim.get_device_list():
                    ends = {i[e] for i in registered for e in ("region0", "region1")}
                    if self.solve_paras["weightfield"]:
                        ends |= _solved_regions(mesh, self.region)
                    _name_lost_regions(
                        mesh_name, ends, mesh.get("interface", []), self.det_name, error
                    )
                raise
            if self.solve_paras["weightfield"]:
                # a solved region covered entirely, with no interface naming it
                _name_lost_regions(
                    mesh_name,
                    _solved_regions(mesh, self.region),
                    mesh.get("interface", []),
                    self.det_name,
                )
                check_weighting_contacts(mesh_name, self.region, self.det_name, mesh)
                # What the final mesh shares and ties, not what its rectangles say.
                check_weighting_mesh(mesh_name, self.region, self.det_name, mesh)
        except Exception:
            _delete_device_and_mesh(mesh_name, devices)
            raise

    def createGmshMesh(self, mesh_name=None):
        mesh_name = mesh_name or self.device
        mesh = self.device_dict["mesh"]["gmsh_mesh"]
        mesh_file = self.file(mesh["file"])
        if "outer_edge_section" in self.device_dict:
            audit_msh(mesh_file, self.device_dict)
        devsim.create_gmsh_mesh (mesh=mesh_name, file=str(mesh_file))
        for region in self._regions(mesh, keep_air=False):
            devsim.add_gmsh_region   (mesh=mesh_name ,**region)
        for contact in mesh["contact"]:
            devsim.add_gmsh_contact  (mesh=mesh_name, **contact)
        devsim.finalize_mesh(mesh=mesh_name)
        devsim.create_device(mesh=mesh_name, device=mesh_name)
        if self.solve_paras["weightfield"]:
            try:
                check_weighting_contacts(mesh_name, self.region, self.det_name, mesh)
            except Exception:
                _delete_device_and_mesh(mesh_name)
                raise

    def createRowOfCells(self):
        """The mesh of the device laid side by side: its own cell in the
        middle and `cells_either_side` copies on either side, one region.

        The electrodes of the middle cell keep their names, and so do the
        electrodes that are not read out, which become one over all the cells.
        The read-out electrodes of the two cells that are as many cells
        from the middle one are one electrode, "neighbour1" for the nearest.
        The cell has to be one pitch wide, with the same nodes on its two
        faces.
        """
        if self.dimension != 2 or self.device_dict.get("mesh", {}).get("plugin", False):
            raise ValueError(
                "{}: cells are laid side by side only along x on a mesh of depth and x so far".format(
                    self.det_name
                )
            )
        mesh = (
            self.device_dict["mesh"].get("gmsh_mesh")
            or self.device_dict["mesh"]["2D_mesh"]
        )
        symmetric = mesh.get("symmetric_triangles", False)
        if not isinstance(symmetric, bool):
            raise ValueError("symmetric_triangles must be a boolean")
        material = "gas"
        if symmetric:
            regions = [r for r in mesh["region"] if r["material"] != "air"]
            if (len(regions) != 1 or regions[0]["region"] != self.region
                    or any(c["material"] != "metal" or c["region"] != self.region for c in mesh["contact"])):
                raise ValueError("symmetric triangles require one solved region with metal contacts")
            if not self.solve_paras["weightfield"]:
                material = regions[0]["material"]
        oxides = [
            entry["region"]
            for entry in mesh["region"]
            if entry["material"] in OXIDE_RELATIVE_PERMITTIVITY
        ]
        if oxides:
            raise ValueError(
                f"{self.det_name}: a row of cells keeps the {self.region} region of one "
                f"cell alone and would drop the oxide regions {', '.join(oxides)}: "
                "solve its weighting field on a mesh that holds the row of cells itself, "
                "one read-out electrode per cell"
            )
        cell = self.device + "_cell"
        if self.device_dict["mesh"].get("gmsh_mesh"):
            self.createGmshMesh(cell)
        else:
            self.create2DMesh(cell)
        depth, across = (
            np.array(devsim.get_node_model_values(device=cell, region=self.region, name=axis))
            for axis in "xy"
        )
        width, pitch = float(np.ptp(across)), float(self.pitch) * 1e-4
        if abs(width - pitch) > 1e-6 * pitch:
            raise ValueError(
                "the mesh of {} is {:g} um wide, not one pitch of {:g} um: one listed electrode "
                "that is read out over its neighbours needs the mesh of one cell".format(
                    self.det_name, width * 1e4, pitch * 1e4
                )
            )
        triangles = np.array(devsim.get_element_node_list(device=cell, region=self.region))
        read_out = [electrode["name"] for electrode in self.device_dict["read_out_contact"]]
        edges = {
            contact: np.array(devsim.get_element_node_list(device=cell, region=self.region, contact=contact))
            for contact in devsim.get_contact_list(device=cell)
            if devsim.get_region_list(device=cell, contact=contact) == (self.region,)
        }
        devsim.delete_device(device=cell)
        devsim.delete_mesh(mesh=cell)
        layers = self._front_layers()

        # Nodes of two cells at one place are one node of the row.
        copies = 2 * self.cells_either_side + 1
        places = np.concatenate(
            [np.column_stack([depth, across + number * width]) for number in range(copies)]
        )
        grain = 1e-9 * width
        row, first, node = np.unique(
            np.round(places / grain).astype(np.int64), axis=0, return_index=True, return_inverse=True
        )
        node = node.reshape(copies, -1)
        on_a_face = int(np.sum(np.abs(across - across.min()) < grain))
        if len(row) != copies * len(depth) - (copies - 1) * on_a_face:
            raise ValueError(
                "the cells of {} do not fit side by side: its two faces, one pitch apart, "
                "must hold the same nodes".format(self.det_name)
            )
        # an electrode of the middle cell keeps its name, that of a neighbour
        # is called by its distance; its metal goes with it
        of_neighbour = {name: "neighbour{}" for name in read_out}
        coupled = coupled_electrodes(self.device_dict) if layers else set()
        of_neighbour.update({name + METAL: "neighbour{}" + METAL for name in read_out if name in coupled})
        names = [self.region] + list(edges) + [name + METAL for name in read_out if name in coupled] + [
            name.format(apart)
            for name in dict.fromkeys(of_neighbour.values())
            for apart in range(1, self.cells_either_side + 1)
        ]
        # Split the joined grid so each weighting pitch uses the same
        # reflected diagonals as the DC cell, including the shared faces.
        points = places[first]
        cells = strip_triangles(points, copies) if symmetric else node[:, triangles].reshape(-1, 3)

        def contact_number(contact, number):
            apart = abs(number - self.cells_either_side)
            if apart and contact in of_neighbour:
                contact = of_neighbour[contact].format(apart)
            return names.index(contact)

        metals = {}
        if layers:
            contacts = {}
            for layer in layers:
                name = layer.electrode
                if name is not None:
                    contact = name + METAL if name in coupled else name
                    contacts[name] = np.array([contact_number(contact, k) for k in range(copies)])
            added, above, metals = _front_of_row(
                points, layers, np.array(front_heights(self.device_dict)), float(self.pitch), contacts
            )
            points = np.concatenate([points, added])
            cells = np.concatenate([cells, above])
        elements = []
        for triangle in cells:
            elements += [2, 0, *triangle]
        for number in range(copies):
            for contact, of_contact in edges.items():
                name = contact_number(contact, number)
                for edge in node[number][of_contact]:
                    elements += [1, name, *edge]
        for name, faces in metals.items():
            for edge in faces:
                elements += [1, name, *edge]
        coordinates = np.column_stack([points, np.zeros(len(points))]).ravel()
        devsim.create_gmsh_mesh(
            mesh=self.device,
            coordinates=coordinates.tolist(),
            elements=[int(entry) for entry in elements],
            physical_names=names,
        )
        devsim.add_gmsh_region(mesh=self.device, gmsh_name=self.region, region=self.region, material=material)
        for contact in names[1:]:
            devsim.add_gmsh_contact(
                mesh=self.device, gmsh_name=contact, name=contact, region=self.region, material="metal"
            )
        devsim.finalize_mesh(mesh=self.device)
        devsim.create_device(mesh=self.device, device=self.device)
        if layers:
            _set_layer_permittivity(self.device, self.region, layers, float(self.pitch))

    def setDoping(self):
        """Install dopant models; honor region-specific HEMT doping."""
        if (
            self.device_dict.get("hemt_physics", {}).get("transport_model")
            == "drift_diffusion_v1"
            and not self.solve_paras.get("weightfield", False)
        ):
            doping = self.device_dict["doping"]
            validate_hemt_doping(doping)
            by_region = doping.get("by_region", {})
            present = set(devsim.get_region_list(device=self.device))
            if not set(_HEMT_DOPING_REGIONS).issubset(present):
                raise ValueError(f"HEMT semiconductor regions missing: {present}")
            for region in _HEMT_DOPING_REGIONS:
                local = by_region.get(region, {})
                for name in ("Acceptors", "Donors"):
                    expr = str(local.get(name, doping.get(name, "0")))
                    # Preserve optional radiation-induced additions if defined.
                    ir_key = name + "_ir"
                    if ir_key in local or ir_key in doping:
                        radiation = str(local.get(ir_key, doping.get(ir_key, "0")))
                        expr = f"({expr})+({radiation})"
                    model_create.CreateNodeModel(self.device, region, name, expr)
                model_create.CreateNodeModel(
                    self.device, region, "NetDoping", "Donors-Acceptors"
                )
                for name in ("Acceptors", "Donors", "NetDoping"):
                    devsim.edge_from_node_model(
                        device=self.device, region=region, node_model=name
                    )
            return

        '''
        Doping
        '''
        doping = self.device_dict["doping"]
        if self.solve_paras["weightfield"]:
            # The weighting field is solved without the doping of the device.
            doping = {**doping, "Acceptors": "0", "Donors": "1"}
        elif self._is_outer_edge():
            for term, expression in doping["profiles_cm3"].items():
                name = f"Activated_{term}"
                model_create.CreateNodeModel(self.device, self.region, name, expression)
                values = np.asarray(devsim.get_node_model_values(
                    device=self.device, region=self.region, name=name
                ))
                if not np.isfinite(values).all() or np.any(values < 0):
                    raise ValueError(f"profiles_cm3.{term} must be finite and nonnegative")
        if 'Acceptors_ir' in doping:
            model_create.CreateNodeModel(self.device, self.region, "Acceptors", doping['Acceptors']+"+"+doping['Acceptors_ir'],)
        else:
            model_create.CreateNodeModel(self.device, self.region, "Acceptors", doping['Acceptors'],)
        if 'Donors_ir' in doping:
            model_create.CreateNodeModel(self.device, self.region, "Donors",    doping['Donors']+"+"+doping['Donors_ir'],)
        else:
            model_create.CreateNodeModel(self.device, self.region, "Donors",    doping['Donors'])
        model_create.CreateNodeModel(self.device, self.region, "NetDoping", "Donors-Acceptors")
        devsim.edge_from_node_model(device=self.device, region=self.region, node_model="Acceptors")
        devsim.edge_from_node_model(device=self.device, region=self.region, node_model="NetDoping")
        devsim.edge_from_node_model(device=self.device, region=self.region, node_model="Donors")

    def drawDoping(self, path):
        raw = self.my_d
        while hasattr(raw, "_d"):
            raw = raw._d
        if (raw.device_dict.get("mesh") or {}).get("mesher") == "sde":
            return
        data = mesh_draw.mesh_data_from_devsim(raw)
        if self.dimension == 1:
            data["profile"] = tuple(
                np.asarray(devsim.get_node_model_values(device=self.device, region=self.region, name=field))
                for field in ("x", "Donors", "Acceptors")
            )
        mesh_draw.save_and_draw(data, raw.det_name, Path(path) / "plots")

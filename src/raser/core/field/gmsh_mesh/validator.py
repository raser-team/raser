"""What a Gmsh mesh is checked for before a field reads it: MSH 2.2, finite
coordinates, elements that are not degenerate, and the physical groups the
device names with the dimension of their role."""

from pathlib import Path

import numpy as np


def _format(msh_path):
    """The version of the MSH format in the header of `msh_path`, as text."""
    with open(msh_path, "rb") as handle:
        head = handle.readline().strip(), handle.readline().split()
    if head[0] != b"$MeshFormat" or not head[1]:
        raise ValueError(f"{msh_path}: not a Gmsh mesh, it has no $MeshFormat header")
    return head[1][0].decode(errors="replace")


def _sizes(corners, dim):
    """The length, area or volume of each element of dimension `dim` whose
    corners are `corners`, shape (elements, dim + 1, 3)."""
    edges = corners[:, 1:] - corners[:, :1]
    if dim == 1:
        return np.linalg.norm(edges[:, 0], axis=1)
    if dim == 2:
        return 0.5 * np.linalg.norm(np.cross(edges[:, 0], edges[:, 1]), axis=1)
    return (
        np.abs(np.einsum("ij,ij->i", edges[:, 0], np.cross(edges[:, 1], edges[:, 2])))
        / 6
    )


def initialize(gmsh):
    """Start Gmsh without the options of the user (~/.gmsh-options,
    ~/.gmshrc), which would make or read another mesh; RuntimeError when Gmsh
    is already started in this process, as it then keeps the options it was
    started with and finalizing it would end the session of its caller."""
    if gmsh.isInitialized():
        raise RuntimeError(
            "Gmsh is already initialized in this process: a mesh is made and checked only in a Gmsh "
            "this process starts without the options of the user; finalize it first"
        )
    gmsh.initialize(readConfigFiles=False)


def validate_gmsh_groups(msh_path, gmsh_mesh, dimension) -> list[tuple[str, int]]:
    """Validate that `gmsh_mesh` declares non-empty `region` and `contact`
    lists whose entries each carry a `gmsh_name`; return `(gmsh_name, dim)`."""
    msh_path = Path(msh_path)
    roles: list[tuple[str, int]] = []
    for role, dim in (("region", dimension), ("contact", dimension - 1)):
        entries = gmsh_mesh.get(role)
        if not isinstance(entries, list) or not entries:
            raise ValueError(f"{msh_path}: the device gives no mesh.gmsh_mesh.{role}")
        for number, entry in enumerate(entries):
            if not isinstance(entry, dict) or not entry.get("gmsh_name"):
                raise ValueError(
                    f"{msh_path}: the device gives no mesh.gmsh_mesh.{role}[{number}].gmsh_name"
                )
            roles.append((entry["gmsh_name"], dim))
    return roles


def validate_msh(msh_path, gmsh_mesh, dimension):
    """Check the mesh in `msh_path` against `gmsh_mesh`, the mesh.gmsh_mesh of
    its device, for a solve in `dimension`; ValueError naming what is wrong.
    Returns {"nodes", "elements", "physical_groups": {name: {"dim",
    "elements"}}, "gmsh_version"}: the nodes, the elements of every
    dimension, and per physical group its dimension and its elements."""
    # gmsh is an optional dependency: it is loaded when a mesh is read.
    import gmsh

    msh_path = Path(msh_path)
    roles = validate_gmsh_groups(msh_path, gmsh_mesh, dimension)
    if (version := _format(msh_path)) != "2.2":
        raise ValueError(f"{msh_path}: MSH {version}, not MSH 2.2 as DEVSIM reads it")
    initialize(gmsh)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        try:
            gmsh.open(str(msh_path))
        except Exception as error:
            raise ValueError(f"{msh_path}: Gmsh cannot read it: {error}") from error
        tags, coordinates, _ = gmsh.model.mesh.getNodes()
        if len(tags) == 0:
            raise ValueError(f"{msh_path}: the mesh has no nodes")
        points = np.asarray(coordinates, dtype=float).reshape(-1, 3)
        if not np.isfinite(points).all():
            raise ValueError(f"{msh_path}: a node has a coordinate that is not finite")
        index = np.full(int(max(tags)) + 1, -1)
        index[np.asarray(tags, dtype=int)] = np.arange(len(tags))
        elements = 0
        for kind, element_tags, node_tags in zip(*gmsh.model.mesh.getElements()):
            _, dim, _, count, _, corners = gmsh.model.mesh.getElementProperties(kind)
            elements += len(element_tags)
            if dim == 0:
                continue
            nodes_of = np.asarray(node_tags, dtype=int).reshape(-1, count)[:, :corners]
            sizes = _sizes(points[index[nodes_of]], dim)
            if not (sizes > 0).all():
                raise ValueError(
                    f"{msh_path}: {int((sizes <= 0).sum())} elements of dimension {dim} are degenerate"
                )
        if elements == 0:
            raise ValueError(f"{msh_path}: the mesh has no elements")
        groups = {}
        for dim, tag in gmsh.model.getPhysicalGroups():
            count = sum(
                len(element_tags)
                for entity in gmsh.model.getEntitiesForPhysicalGroup(dim, tag)
                for element_tags in gmsh.model.mesh.getElements(dim, entity)[1]
            )
            groups[gmsh.model.getPhysicalName(dim, tag)] = {
                "dim": int(dim),
                "elements": count,
            }
        for name, dim in roles:
            group = groups.get(name)
            if group is None:
                raise ValueError(
                    f"{msh_path}: no physical group {name!r}; it has {sorted(groups)}"
                )
            if group["dim"] != dim or group["elements"] == 0:
                raise ValueError(
                    f"{msh_path}: the physical group {name!r} has {group['elements']} elements of dimension "
                    f"{group['dim']}; a solve in {dimension} dimensions takes it with elements of dimension {dim}"
                )
        return {
            "nodes": len(tags),
            "elements": elements,
            "physical_groups": groups,
            "gmsh_version": gmsh.__version__,
        }
    finally:
        gmsh.finalize()

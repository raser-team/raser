"""
@Date       : 2025/06/05
@Author     : Tao Yang, Sen Zhao, Chenxi Fu
@version    : 2.0
"""

import json
import math
import os
from pathlib import Path

import devsim
import numpy as np

from ..device.build_device import Detector
from ..model.material import OXIDE_RELATIVE_PERMITTIVITY
from raser.supports import figures
from raser.supports.output import create_path
from raser.supports.output import output
from . import devsim_draw
from . import model_create


def mesh_axes(my_d):
    """The device axis that each coordinate of the device's mesh runs along."""
    if my_d.dimension == 1:
        return ("z",)
    if my_d.dimension == 2:
        plugin = (my_d.device_dict.get("mesh") or {}).get("plugin", False)
        return ("x", "y") if plugin else ("z", "x")
    return ("x", "y", "z") if my_d.mesher == "sde" else ("z", "x", "y")


# The keys each built-in mesh block of a device json needs.
_MESH_KEYS = {
    "1D_mesh": ("mesh_line", "region", "contact"),
    "2D_mesh": ("mesh_line", "region", "contact"),
    "gmsh_mesh": ("file", "region", "contact"),
}


def _solved_regions(mesh, region):
    """The regions a weighting field solves: the semiconductor and every oxide region."""
    return {
        entry["region"]
        for entry in mesh["region"]
        if entry["material"] in OXIDE_RELATIVE_PERMITTIVITY
    } | {region}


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


def _delete_device_and_mesh(name):
    """Delete the devsim device and mesh `name`, ignoring each one that was not registered."""
    for delete, named in (
        (devsim.delete_device, {"device": name}),
        (devsim.delete_mesh, {"mesh": name}),
    ):
        try:
            delete(**named)
        except devsim.error:
            pass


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
_HEMT_DOPING_REGIONS = ("AlGaN_barrier", "GaN_buffer")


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


class DevsimMesh:
    def __init__(self, my_d: Detector, devsim_solve_paras, output_directory=None, cells_either_side=0):
        # The mesh of the device is one cell of a row of equal electrodes:
        # copies of it are laid side by side, this many on either side.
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
        if self.cells_either_side:
            self.createRowOfCells()
        elif self.dimension == 1:
            self.create1DMesh()
        elif self.dimension == 2:
            if self.device_dict.get("mesh", {}).get("gmsh_mesh", {}):
                self.createGmshMesh()
            else:
                self.create2DMesh()
        elif self.dimension == 3:
            self.createGmshMesh()
        else:
            raise ValueError(self.dimension)

        self.setDoping()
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

    def _check_mesh(self):
        """A ValueError, before devsim is called, when the device json has not
        the block its mesh is built from or the block lacks a key: mesh.1D_mesh
        in one dimension, mesh.gmsh_mesh in three, and in two mesh.gmsh_mesh
        when it is given, else mesh.2D_mesh."""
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
        oxide_interfaces = []
        if self.solve_paras["weightfield"]:
            # the interfaces that join the oxides to the semiconductor and to each other
            oxides = {r["region"] for r in mesh["region"] if r["material"] in OXIDE_RELATIVE_PERMITTIVITY}
            solved = oxides | {self.region}
            oxide_interfaces = [
                interface
                for interface in mesh.get("interface", [])
                if (ends := {interface["region0"], interface["region1"]}) & oxides and ends <= solved
            ]
            if oxides and not oxide_interfaces:
                raise ValueError(
                    f"{mesh_name}: the mesh has the oxide regions {', '.join(sorted(oxides))} but no interface "
                    f"joins them to {self.region}: write it into mesh.2D_mesh.interface of the device json"
                )
        devsim.create_2d_mesh(mesh=mesh_name)
        for mesh_line in mesh["mesh_line"]:
            devsim.add_2d_mesh_line(mesh=mesh_name, **mesh_line)
        for region in self._regions(mesh):
            # Must define material regions before air regions when material borders not clarified!
            devsim.add_2d_region   (mesh=mesh_name, **region)
        
        for contact in mesh["contact"] :
            devsim.add_2d_contact  (mesh=mesh_name, **contact)
        for interface in oxide_interfaces:
            devsim.add_2d_interface(mesh=mesh_name, **interface)
        # HEMT_TRANSPORT_V1_INTERFACE
        if (
            self.device_dict.get("hemt_physics", {}).get("transport_model")
            == "drift_diffusion_v1"
        ):
            interfaces = mesh.get("interface", [])
            if not interfaces:
                raise ValueError("HEMT transport requires a configured mesh interface")
            for interface in interfaces:
                devsim.add_2d_interface(mesh=mesh_name, **interface)

        devsim.finalize_mesh(mesh=mesh_name)
        devsim.create_device(mesh=mesh_name, device=mesh_name)
        if self.solve_paras["weightfield"]:
            try:
                check_weighting_contacts(mesh_name, self.region, self.det_name, mesh)
            except Exception:
                _delete_device_and_mesh(mesh_name)
                raise

    def createGmshMesh(self, mesh_name=None):
        mesh_name = mesh_name or self.device
        mesh = self.device_dict["mesh"]["gmsh_mesh"]
        mesh_file = self.file(mesh["file"])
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
        mesh = self.device_dict["mesh"].get("gmsh_mesh") or self.device_dict["mesh"]["2D_mesh"]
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
        if self.device_dict["mesh"].get("gmsh_mesh", {}):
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
        names = [self.region] + list(edges) + [
            "neighbour{}".format(apart) for apart in range(1, self.cells_either_side + 1)
        ]
        elements = []
        for number in range(copies):
            for triangle in node[number][triangles]:
                elements += [2, 0, *triangle]
            for contact, of_contact in edges.items():
                apart = abs(number - self.cells_either_side) if contact in read_out else 0
                name = names.index("neighbour{}".format(apart) if apart else contact)
                for edge in node[number][of_contact]:
                    elements += [1, name, *edge]
        # rounding tells the nodes apart; a node stays where it is, so the faces
        # of the row stay on those of the device
        coordinates = np.column_stack([places[first], np.zeros(len(row))]).ravel()
        devsim.create_gmsh_mesh(
            mesh=self.device,
            coordinates=coordinates.tolist(),
            elements=[int(entry) for entry in elements],
            physical_names=names,
        )
        # the row is for the weighting field, whose regions are dielectric
        devsim.add_gmsh_region(mesh=self.device, gmsh_name=self.region, region=self.region, material="gas")
        for contact in names[1:]:
            devsim.add_gmsh_contact(
                mesh=self.device, gmsh_name=contact, name=contact, region=self.region, material="metal"
            )
        devsim.finalize_mesh(mesh=self.device)
        devsim.create_device(mesh=self.device, device=self.device)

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
        if self.dimension == 1:
            x = np.array(devsim.get_node_model_values(device=self.device, region=self.region, name="x"))
            depth = x * 1e-2 / figures.UNIT["um"]  # cm to um
            figure, axis = figures.new()
            colors = figures.series(2, False)
            values = {}
            for field, text, color in zip(("Donors", "Acceptors"), ("donors", "acceptors"), colors):
                y = devsim.get_node_model_values(device=self.device, region=self.region, name=field)
                values[field] = np.array(y)
                axis.plot(depth, values[field] * 1e6 / figures.UNIT["cm-3"], color=color, label=text)
            for boundary in devsim_draw.doping_boundaries(depth, values["Donors"] - values["Acceptors"]):
                axis.axvline(boundary, color="0.5", linestyle="--", linewidth=0.8)
            axis.set_yscale("log")
            axis.set_xlabel(figures.label("Depth", "um"))
            axis.set_ylabel(figures.label("Doping", "cm-3"))
            axis.legend()
            figures.save(figure, os.path.join(path, "plots"), "doping")
        elif self.dimension == 2:
            pass
        elif self.dimension == 3:
            pass

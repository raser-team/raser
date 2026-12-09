"""Gmsh mesh of the cross-section of a cell of column electrodes: a
rectangle with the read-out column in it and the ground columns on its
corners, cut out as circles, from the keys of 3d_column_series.json beside
it; the mesh is written beside it too. Lengths in the file are cm, as DEVSIM
takes them.
"""
import json
from pathlib import Path

import gmsh

device = json.load(open(Path(__file__).with_suffix(".json")))
um = 1e-4
width = device["column_cell_x_um"] * um
height = device["column_cell_y_um"] * um
radius = device["column_radius_um"] * um
readout = (device["readout_column_x_um"] * um, device["readout_column_y_um"] * um)
ground = [(x * um, y * um) for x, y in device["ground_columns_um"]]
fine, coarse = radius / 6, 1.0 * um

gmsh.initialize()
gmsh.option.setNumber("General.Terminal", 0)
gmsh.model.add("cell")
occ = gmsh.model.occ
cell = occ.addRectangle(0, 0, 0, width, height)
discs = [(2, occ.addDisk(x, y, 0, radius, radius)) for x, y in [readout, *ground]]
occ.cut([(2, cell)], discs)
occ.synchronize()
(surface,) = [tag for _, tag in gmsh.model.getEntities(2)]
on_readout, on_ground = [], []
for _, curve in gmsh.model.getBoundary([(2, surface)], oriented=False):
    x, y, _ = occ.getCenterOfMass(1, curve)
    kind = gmsh.model.getType(1, curve)
    if kind in ("Line",):
        continue  # the sides of the cell
    near = min([readout, *ground], key=lambda c: (c[0] - x) ** 2 + (c[1] - y) ** 2)
    (on_readout if near == readout else on_ground).append(curve)
gmsh.model.addPhysicalGroup(1, on_readout, name="readout")
gmsh.model.addPhysicalGroup(1, on_ground, name="ground")
gmsh.model.addPhysicalGroup(2, [surface], name="bulk")
gmsh.model.mesh.field.add("Distance", 1)
gmsh.model.mesh.field.setNumbers(1, "CurvesList", on_readout + on_ground)
gmsh.model.mesh.field.setNumber(1, "Sampling", 60)
gmsh.model.mesh.field.add("Threshold", 2)
gmsh.model.mesh.field.setNumber(2, "InField", 1)
gmsh.model.mesh.field.setNumber(2, "SizeMin", fine)
gmsh.model.mesh.field.setNumber(2, "SizeMax", coarse)
gmsh.model.mesh.field.setNumber(2, "DistMin", 0.5 * radius)
gmsh.model.mesh.field.setNumber(2, "DistMax", 4 * radius)
gmsh.model.mesh.field.setAsBackgroundMesh(2)
gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 0)
gmsh.option.setNumber("Mesh.MeshSizeFromPoints", 0)
gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", 0)
gmsh.model.mesh.generate(2)
gmsh.option.setNumber("Mesh.MshFileVersion", 2.2)
gmsh.write(str(Path(__file__).with_suffix(".msh")))
print(len(gmsh.model.mesh.getNodes()[0]), "nodes;", len(on_readout), "read-out curves;", len(on_ground), "ground curves")
gmsh.finalize()

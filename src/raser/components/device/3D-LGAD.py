"""Body-fitted Gmsh mesh of the square 3D-LGAD pixel (dimensions in um)."""

import argparse
import json
import math
from pathlib import Path

import gmsh

FINE = 0.1  # cell size on the column, the shell and the tip [um]
COARSE = 4.0  # cell size far from them [um]
GRADING = 5.0  # distance over which the size grows from FINE to COARSE [um]
RIM = 0.05  # chord on the front rim of the column [um]
BOUNDARY = 0.8  # trench and substrate [um]
GAP = 0.3  # axis between the column end and substrate [um]


def write(device: dict, output: Path) -> None:
    side = device["l_x"]
    half = side / 2
    width = device["trench_width_um"] / 2  # the pixel holds half the trench
    radius = device["column_width_um"] / 2
    shell = radius + device["column_diffusion_um"]
    length = device["column_depth_um"]
    epi, bottom = device["l_z"], device["trench_depth_um"]
    equator = length - radius  # centre of the sphere closing the shell
    if not all(math.isfinite(v) for v in (side, width, radius, shell, length, epi)):
        raise ValueError("pixel dimensions must be finite")
    if device["l_y"] != side or not 0 < radius < shell < half - width:
        raise ValueError(
            "the column, diffusion shell and trench must fit a square pixel"
        )
    if not (shell < equator and equator + shell < epi):
        raise ValueError(
            "column_depth_um must leave the tip and shell inside the epitaxy"
        )
    if not bottom > epi:
        raise ValueError("trench_depth_um must exceed l_z")

    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("pixel")
        occ = gmsh.model.occ
        # Gmsh coordinates are DEVSIM's: (depth, pixel x, pixel y).
        pixel = occ.addBox(0, 0, 0, bottom, side, side)
        inside = occ.addBox(0, width, width, epi, side - 2 * width, side - 2 * width)
        column = occ.addCylinder(0, half, half, length, 0, 0, radius)
        wall = occ.addCylinder(0, half, half, equator, 0, 0, shell)
        tip = occ.addSphere(equator, half, half, shell)
        occ.rotate([(3, tip)], equator, half, half, 0, 1, 0, math.pi / 2)
        occ.fragment([(3, pixel)], [(3, v) for v in (inside, column, wall, tip)])
        occ.synchronize()

        model = gmsh.model
        volumes = [tag for _, tag in model.getEntities(3)]
        model.addPhysicalGroup(3, volumes, name="bulk")
        center, trench, near = [], [], []
        for _, tag in model.getEntities(2):
            low, y0, z0, high, y1, z1 = model.getBoundingBox(2, tag)
            reach = max(abs(v - half) for v in (y0, z0, y1, z1))  # from the axis
            if reach < shell + 1e-6:
                near.append(tag)
            if high < 1e-6 and reach < radius + 1e-6:
                center.append(tag)
            elif low > bottom - 1e-6 or (high < 1e-6 and reach > half - 1e-6):
                trench.append(tag)
        for _, tag in model.getEntities(1):  # the front rim of the column
            *_, high, y1, z1 = model.getBoundingBox(1, tag)
            if high < 1e-6 and abs(max(y1, z1) - half - radius) < 1e-6:
                segments = math.ceil(occ.getMass(1, tag) / RIM)
                model.mesh.setTransfiniteCurve(tag, segments + 1)
        model.addPhysicalGroup(2, center, name="center")
        model.addPhysicalGroup(2, trench, name="trench")

        field = model.mesh.field
        field.add("Distance", 1)
        field.setNumbers(1, "SurfacesList", near)
        field.setNumber(1, "Sampling", 400)
        field.add("Threshold", 2)
        field.setNumber(2, "InField", 1)
        field.setNumber(2, "SizeMin", FINE)
        field.setNumber(2, "SizeMax", COARSE)
        field.setNumber(2, "DistMin", FINE)
        field.setNumber(2, "DistMax", GRADING)
        # Here x is depth. Limit the size on both sides of the p+ boundary
        # and along the short path from the tip to the substrate.
        field.add("MathEval", 3)
        wall_distance = f"{half - width}-Max(Abs(y-{half}),Abs(z-{half}))"
        field.setString(3, "F", f"{BOUNDARY}+0.5*Max(0,Min({epi}-x,{wall_distance}))")
        field.add("MathEval", 4)
        field.setString(
            4,
            "F",
            f"{GAP}+0.5*Sqrt((y-{half})^2+(z-{half})^2+Max(0,Max({length}-x,x-{epi}))^2)",
        )
        field.add("Min", 5)
        field.setNumbers(5, "FieldsList", [2, 3, 4])
        field.setAsBackgroundMesh(5)
        for option, value in (
            ("MeshSizeExtendFromBoundary", 0),
            ("MeshSizeFromPoints", 0),
            ("MeshSizeFromCurvature", 0),
            ("Algorithm3D", 1),
            ("Optimize", 1),
            ("ScalingFactor", 1e-4),  # um to cm
            ("MshFileVersion", 2.2),
        ):
            gmsh.option.setNumber(f"Mesh.{option}", value)
        model.mesh.generate(3)
        output.parent.mkdir(parents=True, exist_ok=True)
        gmsh.write(str(output))
        nodes = len(model.mesh.getNodes()[0])
        print(nodes, "nodes,", output)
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

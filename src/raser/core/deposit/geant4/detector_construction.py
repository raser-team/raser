"""
Description:  detector_construction.py
@Date       : 2025
@Author     : Yuhang Tan, Chenxi Fu (Original: Geant4)
@version    : 2.0
"""

import math
from typing import Any

from raser.core.deposit.geant4.g4ppyy_runtime import g4b, volumes_to_geant4_on_error

from ..along_beam import (
    BUILTIN_DEVICE_MATERIALS,
    check_materials,
    check_objects,
    objects_of,
)
from ..simulate_deposits import world_half_side
from ..vis_focus import geant4_volumes

g4b.include("G4VUserDetectorConstruction.hh")
g4b.include("G4UserLimits.hh")
g4b.include("G4Ellipsoid.hh")
g4b.include("G4PVReplica.hh")
g4b.include("G4GeometryTolerance.hh")

# Colour of an object that gives none: a steel blue that reads against the
# white background of the off-screen picture.
OBJECT_COLOUR = (0.15, 0.45, 0.75)
STRIP_COLOUR = (0.75, 0.45, 0.15)
# The material of a SiC device: shares of atoms, density [g/cm3] of 4H-SiC at
# 300 K (Ioffe NSM archive, after Gomes de Mesquita 1967).
SIC = {"density": 3.211, "elements": {"Si": 50, "C": 50}}
_builtin_materials: dict = {}


def _prepare_material(nist, name, definition):
    """Resolve and normalize the composition before registering a G4Material."""
    nist_names = set(map(str, nist.GetNistMaterialNames()))
    if name in nist_names:
        raise ValueError(f"material {name!r} conflicts with a NIST material name")
    if g4b.G4Material.GetMaterial(name, False):
        raise ValueError(f"material {name!r} is already registered in Geant4")

    density = float(definition["density"]) * (g4b.g / g4b.cm3)
    if not 0.0 < density < math.inf:
        raise ValueError(
            f"density of material {name!r} is out of range in Geant4 units"
        )
    excitation = None
    if "I_eV" in definition:
        excitation = float(definition["I_eV"]) * g4b.eV
        if not 0.0 < excitation < math.inf:
            raise ValueError(
                f"I_eV of material {name!r} is out of range in Geant4 units"
            )

    base = definition.get("nist")
    if base is not None:
        if base not in nist_names:
            raise ValueError(
                f"material {name!r}: {base!r} is not a Geant4 NIST material"
            )
        return density, base, [], excitation

    atomic = "elements" in definition
    shares = definition["elements" if atomic else "mass_fractions"]
    elements = []
    for symbol in shares:
        element = nist.FindOrBuildElement(symbol, False)
        if not element:
            raise ValueError(f"unknown Geant4 element {symbol!r} in material {name!r}")
        elements.append(element)
    fractions = list(map(float, shares.values()))
    if atomic:
        scale = max(fractions)
        masses = [
            (share / scale) * element.GetA()
            for share, element in zip(fractions, elements)
        ]
        total = math.fsum(masses)
        fractions = [mass / total for mass in masses]
        if not all(0.0 < fraction <= 1.0 for fraction in fractions):
            raise ValueError(f"mass normalization failed for material {name!r}")
    return density, base, list(zip(elements, fractions)), excitation


def _build_material(nist, name, density, base, composition, excitation):
    if base is None:
        material = g4b.G4Material(name, density, len(composition))
        material.__python_owns__ = False  # The Geant4 material table owns it.
        for element, fraction in composition:
            material.AddElement(element, fraction)
    else:
        material = nist.BuildMaterialWithNewDensity(name, base, density)
        if not material:
            raise ValueError(
                f"could not clone Geant4 NIST material {base!r} as {name!r}"
            )
    if excitation is not None:
        material.GetIonisation().SetMeanExcitationEnergy(excitation)
    return material


def material_of(nist, name, density, elements):
    """The material `name` of `density` [g/cm3] from `elements`, the
    shares of atoms by symbol; Geant4 takes the shares of the mass, which
    are n_i A_i / sum_j n_j A_j (equation (25))."""
    definition = {"density": density, "elements": elements}
    if name == "SiC" and definition == SIC:
        return _builtin_material_of(nist, name, definition)
    return _build_material(nist, name, *_prepare_material(nist, name, definition))


def _builtin_material_of(nist, name, definition):
    material = g4b.G4Material.GetMaterial(name, False)
    if material:
        if material is not _builtin_materials.get(name):
            raise ValueError(
                f"built-in device material {name!r} is already registered in Geant4"
            )
        return material
    material = _build_material(nist, name, *_prepare_material(nist, name, definition))
    _builtin_materials[name] = material
    return material


class GeneralDetectorConstruction(g4b.G4VUserDetectorConstruction):
    "My Detector Construction"

    @volumes_to_geant4_on_error
    def __init__(self, devices, layout, g4_dic, maxStep=0.5, *, check_overlaps: bool = True):
        """The world, the objects and one logical volume for each slot, laid
        out as `layout` says (raser.core.deposit.along_beam): the slot is
        named as its logical volume and holds the active layer of its device,
        whose step is limited to maxStep [um]. check_overlaps is what every
        placement made here passes to Geant4."""
        super().__init__()
        self.solid: dict[str, Any] = {}
        self.logical: dict[str, Any] = {}
        self.physical: dict[str, Any] = {}
        # the G4Material of every material built here, by name
        self.materials: dict = {}
        # a placement keeps a pointer to its rotation
        self.rotations: list[Any] = []
        # Geant4 keeps only a pointer to each G4VisAttributes; they live as
        # long as the geometry does.
        self.visuals: list[Any] = []
        self.checkOverlaps = check_overlaps
        check_materials(g4_dic)
        check_objects(g4_dic)
        self.nist = g4b.G4NistManager.Instance()
        definitions = g4_dic.get("materials") or {}
        prepared = {
            name: _prepare_material(self.nist, name, material)
            for name, material in definitions.items()
        }
        table = objects_of(g4_dic)
        # every volume name, checked before any volume is built
        volumes = geant4_volumes(layout, table)
        for name, body in table.items():
            ellipsoids = body["shape"] == "ellipsoids"
            if ellipsoids:
                tolerance = g4b.G4GeometryTolerance.GetInstance().GetSurfaceTolerance()
            for index, volume in enumerate(body["shells"] if ellipsoids else (body,)):
                label = (
                    f"shell {index} of object {name!r}"
                    if ellipsoids
                    else f"object {name!r}"
                )
                if (
                    ellipsoids
                    and min(map(float, volume["semi_axes"])) * g4b.um < 2 * tolerance
                ):
                    raise ValueError(
                        f"semi_axes of {label} must be at least {2 * tolerance / g4b.um:g} um "
                        "for Geant4"
                    )
                if volume["material"] not in definitions:
                    self.object_material(volume["material"], label)

        self._build_world(layout, g4_dic)
        self.geant4_model = g4_dic["geant4_model"]
        self.maxStep = maxStep * g4b.um
        self.fStepLimit = g4b.G4UserLimits(self.maxStep)
        for name, parameters in prepared.items():
            self.materials[name] = _build_material(self.nist, name, *parameters)

        for slot in layout.slots:
            self.create_slot(slot, devices[slot.name])
            self.logical[slot.name].SetUserLimits(self.fStepLimit)

        for placed in layout.objects:
            object_volumes = [
                volume for volume, owner in volumes.items() if owner == placed.name
            ]
            self.create_object(
                object_volumes,
                table[placed.name],
                (placed.offset[0], placed.offset[1], placed.z + placed.thickness / 2.0),
            )

    def _build_world(self, layout, g4_dic):
        """The world the slots and objects are placed in."""
        self.create_world(g4_dic["world"], world_half_side(layout, g4_dic))

    def create_material(self, name, density, elements, *, I_eV=None):
        """The material `name` of `density` [g/cm3] from `elements`, the
        shares of atoms by symbol; Geant4 takes the shares of the mass, which
        are n_i A_i / sum_j n_j A_j (equation (25))."""
        definition = {"density": density, "elements": elements}
        if I_eV is not None:
            definition["I_eV"] = I_eV
        check_materials({"materials": {name: definition}})
        parameters = _prepare_material(self.nist, name, definition)
        material = _build_material(self.nist, name, *parameters)
        self.materials[name] = material
        return material

    def create_slot(self, slot, my_d):
        """The active layer of the device of `slot`: a box l_x x l_y x l_z
        of the material of the device, its front face z = 0 at the front
        point of the slot, turned as the slot is (equation (18))."""
        # the centre of the layer in the world: half a thickness behind the
        # front face along the +z of the device, which faces downstream or
        # upstream
        centre = slot.to_world(slot.l_x / 2.0, slot.l_y / 2.0, slot.l_z / 2.0)
        # the active rotation of the device is Rz(rotation_z) Ry(rotation_y)
        # Rx(rotation_x) Ry(180 deg if downstream), as `pose`; a placement
        # takes the rotation of the frame, its inverse
        rotation = g4b.G4RotationMatrix()
        if slot.facing == "downstream":
            rotation.rotateY(180 * g4b.deg)
        rotation.rotateX(slot.rotation_x * g4b.deg)
        rotation.rotateY(slot.rotation_y * g4b.deg)
        rotation.rotateZ(slot.rotation_z * g4b.deg)
        rotation.invert()
        self.rotations.append(rotation)
        self.create_box(
            slot.name,
            self.device_material(my_d.material, slot.name, direct_edep=my_d.direct_edep),
            (slot.l_x, slot.l_y, slot.l_z),
            centre,
            slot.colour,
            rotation,
        )
        for name, layer in slot.metal_volumes():
            material = self.layer_material(layer.material, name)
            self.create_box(name, material, layer.size, slot.to_world(*layer.centre),
                            OBJECT_COLOUR, rotation)
            if layer.strips is not None:
                self.create_strips(name, layer, material)

    def layer_material(self, name, volume):
        material = self.materials.get(name)
        if material is None:
            material = self.nist.FindOrBuildMaterial(name, False)
        if not material:
            raise ValueError(f"unknown Geant4 material {name!r} for {volume!r}")
        return material

    def create_strips(self, name, layer, beside):
        """The strips inside the box `name` of `layer`: one cell of a pitch,
        repeated along x, with a box in it for each of the spans. `beside` is
        the material of the layer between them."""
        strips, (_, length, thickness) = layer.strips, layer.size
        self.create_box(f"{name}.row", beside, (strips.count * strips.pitch, length, thickness),
                        (0, 0, 0), OBJECT_COLOUR, mother=self.physical[name])
        cell = f"{name}.cell"
        self.solid[cell] = g4b.G4Box(cell, *(side / 2 * g4b.um for side in (strips.pitch, length, thickness)))
        self.logical[cell] = g4b.G4LogicalVolume(self.solid[cell], beside, cell)
        self.physical[cell] = g4b.G4PVReplica(
            cell, self.logical[cell], self.logical[f"{name}.row"], g4b.kXAxis, strips.count, strips.pitch * g4b.um
        )
        for index, (low, high) in enumerate(strips.spans):
            self.create_box(f"{name}.strip{index or ''}", self.layer_material(strips.material, name),
                            (high - low, length, thickness), ((low + high - strips.pitch) / 2, 0, 0),
                            STRIP_COLOUR, mother=self.physical[cell])

    def device_material(self, material, slot_name="Device", direct_edep=False):
        """The Geant4 material of the active layer of a device whose
        material is "Si", "Diamond", "SiC" or, for a direct_edep device,
        the name of a NIST material, "G4_...".

        A material whose name starts with "G4_" is the NIST material of that
        name (only for a direct_edep device); Geant4 has none of it: ValueError
        naming the material and the slot."""
        if isinstance(material, str) and material.startswith("G4_"):
            if not direct_edep:
                raise ValueError(
                    f"device material {material!r} for slot {slot_name!r} requires direct_edep"
                )
            if material not in set(map(str, self.nist.GetNistMaterialNames())):
                raise ValueError(
                    f"no Geant4 material {material!r} for the device of slot {slot_name!r}"
                )
            found = self.nist.FindOrBuildMaterial(material, False)
            if not found:
                raise ValueError(
                    f"no Geant4 material {material!r} for the device of slot {slot_name!r}"
                )
            self.materials[material] = found
            return found
        if material == "Si":
            return self.nist.FindOrBuildMaterial("G4_Si", False)
        if material in BUILTIN_DEVICE_MATERIALS:
            if material == "SiC":
                existing = material_of(
                    self.nist, material, SIC["density"], SIC["elements"]
                )
            else:
                # Diamond is carbon at 3.52 g/cm3; NIST's G4_C is graphite.
                existing = _builtin_material_of(
                    self.nist, material, {"density": 3.52, "nist": "G4_C"}
                )
            self.materials[material] = existing
            return existing
        raise ValueError(
            f"no Geant4 material for the device of slot {slot_name!r}: "
            f"its material is {material!r}; known: ['Diamond', 'Si', 'SiC']"
        )

    def create_world(self, world_type, half_side):
        """The world: a cube of world_type, half_side [um] from the centre."""

        material = self.nist.FindOrBuildMaterial(world_type)
        self.solid["world"] = g4b.G4Box(
            "world", half_side * g4b.um, half_side * g4b.um, half_side * g4b.um
        )
        self.logical["world"] = g4b.G4LogicalVolume(
            self.solid["world"], material, "world"
        )
        self.physical["world"] = g4b.G4PVPlacement(
            g4b.cppyy.nullptr,
            g4b.G4ThreeVector(0, 0, 0),
            self.logical["world"],
            "world",
            g4b.cppyy.nullptr,
            False,
            0,
            self.checkOverlaps,
        )

        self.logical["world"].SetVisAttributes(g4b.G4VisAttributes.GetInvisible())

    def create_object(self, volume_names, body, position):
        """The object of the g4setup, described by `body` (shape, sizes [um],
        material, colour), its centre at `position` [um], using the logical
        volume names from `geant4_volumes`."""
        name = volume_names[0]
        colour = body.get("colour", OBJECT_COLOUR)
        if body["shape"] == "ellipsoids":
            self.create_ellipsoids(volume_names, body["shells"], position, colour)
            return
        material = self.object_material(body["material"], f"object {name!r}")
        if body["shape"] == "box":
            size = body["size"]
            self.create_box(
                name, material, size, position, colour, hole=body.get("hole")
            )
        else:
            solid = g4b.G4Tubs(
                name,
                body.get("inner_radius", 0) * g4b.um,
                body["outer_radius"] * g4b.um,
                body["length"] / 2.0 * g4b.um,
                0,
                360 * g4b.deg,
            )
            self.place(name, solid, material, position, colour)

    def create_ellipsoids(self, volume_names, shells, position, colour):
        """Place concentric ellipsoids, each inside the preceding shell."""
        mother = self.physical["world"]
        for index, (volume, shell) in enumerate(zip(volume_names, shells, strict=True)):
            material = self.object_material(
                shell["material"], f"shell {index} of object {volume_names[0]!r}"
            )
            axes = [float(axis) * g4b.um for axis in shell["semi_axes"]]
            solid = g4b.G4Ellipsoid(volume, *axes)
            self.place(volume, solid, material, position, colour, mother=mother)
            mother = self.physical[volume]
            position = (0, 0, 0)

    def object_material(self, name, label):
        if name in self.materials:
            return self.materials[name]
        if name in set(map(str, self.nist.GetNistMaterialNames())):
            material = self.nist.FindOrBuildMaterial(name, False)
            if material:
                return material
        raise ValueError(f"no Geant4 material {name!r} for {label}")

    def create_box(
        self, name, material, size, position, colour, rotation=None, hole=None, *, mother=None
    ):
        """A box of the full `size` [um] along x, y and z, of `material`, its
        centre at `position` in the `mother` volume, the world by default. With a `hole` [um], a cylinder of that radius
        along z through the middle and the whole thickness is cut out."""
        half = [side / 2.0 * g4b.um for side in size]
        solid = g4b.G4Box(name, *half)
        if hole:
            # the cylinder is twice as long as the box, so that it goes through
            self.solid[name + "box"] = solid
            self.solid[name + "hole"] = g4b.G4Tubs(
                name + "hole", 0, hole * g4b.um, size[2] * g4b.um, 0, 360 * g4b.deg
            )
            solid = g4b.G4SubtractionSolid(
                name, self.solid[name + "box"], self.solid[name + "hole"]
            )
        self.place(name, solid, material, position, colour, rotation, mother=mother)

    def place(
        self, name, solid, material, position, colour, rotation=None, *, mother=None
    ):
        """Place a solid with its centre at `position` [um] in the mother
        volume, which defaults to the world."""
        self.solid[name] = solid
        self.logical[name] = g4b.G4LogicalVolume(solid, material, name)
        self.physical[name] = g4b.G4PVPlacement(
            g4b.cppyy.nullptr if rotation is None else rotation,
            g4b.G4ThreeVector(*(c * g4b.um for c in position)),
            name,
            self.logical[name],
            self.physical["world"] if mother is None else mother,
            False,
            0,
            self.checkOverlaps,
        )
        visual = g4b.G4VisAttributes(g4b.G4Color(colour[0], colour[1], colour[2]))
        self.visuals.append(visual)
        self.logical[name].SetVisAttributes(visual)

    def Construct(self):  # return the world volume
        self.fStepLimit.SetMaxAllowedStep(self.maxStep)
        return self.physical["world"]

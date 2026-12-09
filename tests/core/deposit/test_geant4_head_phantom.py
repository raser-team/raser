from ctypes import c_double

import pytest

from raser.components.loader import read_g4setup
from raser.core.deposit.simulate_deposits import layout_of, world_half_side
from raser.core.device.build_device import Detector

TRACKER_SLOTS = ("front1", "front2", "front3", "rear1", "rear2", "rear3")


def centerline_volumes(g4b, world, half_side_um: float) -> list[str]:
    navigator = g4b.G4Navigator()
    navigator.SetWorldVolume(world)
    direction = g4b.G4ThreeVector(0, 0, 1)
    safety = c_double()
    z = 0.0
    names: list[str] = []
    # Move just past each native boundary before locating the next volume.
    for _ in range(32):
        point = g4b.G4ThreeVector(0, 0, z)
        volume = navigator.LocateGlobalPointAndSetup(point, direction, False, False)
        if not volume:
            return names
        name = str(volume.GetName())
        if name != "world":
            names.append(name)
        step = navigator.ComputeStep(point, direction, half_side_um * g4b.um, safety)
        assert 0 < step <= half_side_um * g4b.um
        z += step + 0.01 * g4b.um
    pytest.fail("The Geant4 navigator did not leave the head phantom world")


@pytest.mark.geant4
def test_native_head_phantom_materials_overlaps_and_centerline() -> None:
    from raser.core.deposit.geant4.detector_construction import (
        GeneralDetectorConstruction,
    )
    from raser.core.deposit.geant4.g4ppyy_runtime import g4b

    setup = read_g4setup("head_phantom")
    tracker = Detector("pCT_tracker")
    devices = dict.fromkeys(TRACKER_SLOTS, tracker)
    devices["calorimeter"] = Detector("general_pixel")
    layout = layout_of(devices, setup)
    construction = GeneralDetectorConstruction(devices, layout, setup, setup["maxstep"])
    world = construction.Construct()

    assert str(world.GetLogicalVolume().GetMaterial().GetName()) == "G4_Galactic"
    half_side_um = world_half_side(layout, setup)
    assert construction.solid["world"].GetZHalfLength() / g4b.um == pytest.approx(
        half_side_um
    )
    for volume_name, material_name, density in (
        ("head", "skull_water", 1.80),
        ("head.shell1", "brain_water", 1.05),
    ):
        material = construction.logical[volume_name].GetMaterial()
        assert str(material.GetName()) == material_name
        assert str(material.GetBaseMaterial().GetName()) == "G4_WATER"
        assert material.GetDensity() / (g4b.g / g4b.cm3) == pytest.approx(density)
        excitation = material.GetIonisation().GetMeanExcitationEnergy()
        assert excitation / g4b.eV == pytest.approx(78.0)

    for name in (*devices, "head", "head.shell1"):
        assert construction.physical[name].CheckOverlaps(10000, 0, False, 1) is False, (
            name
        )
    assert centerline_volumes(g4b, world, half_side_um) == [
        "front1",
        "front2",
        "front3",
        "head",
        "head.shell1",
        "head",
        "rear1",
        "rear2",
        "rear3",
        "calorimeter",
    ]

from types import SimpleNamespace

import pytest

from raser.core.deposit.along_beam import parse_along_beam

pytestmark = pytest.mark.geant4


def _construct(inner_material, materials=None, inner_axes=(50, 60, 100)):
    from raser.core.deposit.geant4.detector_construction import (
        GeneralDetectorConstruction,
    )

    devices = {
        "sensor": SimpleNamespace(
            l_x=1000, l_y=1000, l_z=100, material="Si", direct_edep=False
        )
    }
    setup = {
        "geant4_model": "device",
        "world": "G4_Galactic",
        "materials": materials or {},
        "objects": {
            "head": {
                "shape": "ellipsoids",
                "shells": [
                    {"semi_axes": [100, 120, 300], "material": "G4_Al"},
                    {"semi_axes": [80, 90, 200], "material": "G4_WATER"},
                    {"semi_axes": inner_axes, "material": inner_material},
                ],
            },
        },
        "along_beam": [
            "source",
            {"gap": 1000},
            {"object": "head", "offset": [10, -20]},
            {"gap": 100},
            {"slot": "sensor"},
        ],
    }
    layout = parse_along_beam(setup, devices)
    return layout, GeneralDetectorConstruction(devices, layout, setup)


def test_nested_shells_have_the_right_mothers_and_no_native_overlaps(capfd) -> None:
    from raser.core.deposit.geant4.g4ppyy_runtime import g4b

    layout, built = _construct(
        "DenseCore", {"DenseCore": {"density": 1.8, "nist": "G4_WATER"}}
    )
    head = layout.objects[0]
    assert head.thickness == 600
    assert built.checkOverlaps is True
    names = ("head", "head.shell1", "head.shell2")
    for name, mother in zip(names, ("world", *names)):
        physical = built.physical[name]
        assert physical.GetMotherLogical().GetName() == mother
        assert physical.CheckOverlaps(1000, 0, False, 1) is False
    assert "overlap is detected" not in "".join(capfd.readouterr()).lower()

    navigator = g4b.G4Navigator()
    navigator.SetWorldVolume(built.physical["world"])
    locations = [
        navigator.LocateGlobalPointAndSetup(
            g4b.G4ThreeVector(10 * g4b.um, -20 * g4b.um, z * g4b.um)
        )
        for z in (999, 1001, 1101, 1201, 1300, 1399, 1499, 1599, 1601, 1750)
    ]
    assert [str(volume.GetName()) for volume in locations] == [
        "world",
        "head",
        "head.shell1",
        "head.shell2",
        "head.shell2",
        "head.shell2",
        "head.shell1",
        "head",
        "world",
        "sensor",
    ]
    assert [str(built.logical[name].GetMaterial().GetName()) for name in names] == [
        "G4_Al",
        "G4_WATER",
        "DenseCore",
    ]


def test_a_shell_reports_its_unknown_nist_reference() -> None:
    with pytest.raises(ValueError, match="G4_WATR.*shell 2 of object 'head'"):
        _construct("G4_WATR")


def test_a_shell_below_the_native_surface_tolerance_is_rejected() -> None:
    with pytest.raises(
        ValueError,
        match="semi_axes of shell 2 of object 'head' must be at least .* um for Geant4",
    ):
        _construct("G4_WATER", inner_axes=(50, 60, 1e-12))

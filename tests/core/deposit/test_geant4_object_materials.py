from types import SimpleNamespace

import pytest

from raser.core.deposit.along_beam import parse_along_beam

pytestmark = pytest.mark.geant4


@pytest.mark.parametrize(
    "material", ["unconfigured", "G4_WATR", ["G4_WATER"], "G4_WATER"]
)
def test_object_material_must_be_defined_or_known_to_nist(material) -> None:
    from raser.core.deposit.geant4.detector_construction import (
        GeneralDetectorConstruction,
    )

    devices = {
        "sensor": SimpleNamespace(
            l_x=100, l_y=100, l_z=50, material="Si", direct_edep=False
        )
    }
    setup = {
        "world": "G4_Galactic",
        "geant4_model": "device",
        "objects": {
            "target": {"shape": "box", "size": [100, 100, 100], "material": material}
        },
        "along_beam": ["source", {"gap": 100}, "target", {"slot": "sensor"}],
    }

    def build():
        return GeneralDetectorConstruction(
            devices, parse_along_beam(setup, devices), setup
        )

    if material == "G4_WATER":
        assert build().logical["target"].GetMaterial().GetName() == "G4_WATER"
    else:
        with pytest.raises(ValueError, match="material.*for object 'target'"):
            build()

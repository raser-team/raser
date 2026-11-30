"""The silicon carbide of the cflm pads is SiC, not a half-and-half mixture by mass."""

from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.geant4


# Deliberate mistake that turns this red: pad_material back to AddElement(el, 50 * perCent).
def test_the_silicon_carbide_of_the_cflm_pads_has_one_carbon_atom_per_silicon_atom() -> None:
    from raser.core.deposit.geant4.g4ppyy_runtime import g4b
    from raser_app.cflm.cflm_p1 import cflmDetectorConstruction

    stand_in = SimpleNamespace(nist=g4b.G4NistManager.Instance())
    cflmDetectorConstruction.pad_material(stand_in, "SiC")
    material = stand_in.compound

    atoms = material.GetVecNbOfAtomsPerVolume()
    assert atoms[1] / atoms[0] == pytest.approx(1.0, rel=1e-6)
    assert material.GetFractionVector()[0] == pytest.approx(28.086 / (28.086 + 12.011), abs=2e-4)

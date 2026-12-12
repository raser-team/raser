"""The silicon carbide of the cflm pads is SiC, not a half-and-half mixture by mass."""

import gc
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


# Deliberate mistake that turns this red: SIC["density"] back to 3.2.
def test_the_silicon_carbide_of_the_cflm_pads_has_the_density_of_silicon_carbide() -> None:
    from raser.core.deposit.geant4.g4ppyy_runtime import g4b
    from raser_app.cflm.cflm_p1 import cflmDetectorConstruction

    stand_in = SimpleNamespace(nist=g4b.G4NistManager.Instance())
    cflmDetectorConstruction.pad_material(stand_in, "SiC")

    assert stand_in.compound.GetDensity() / (g4b.g / g4b.cm3) == pytest.approx(3.211, rel=1e-9)


# Deliberate mistake that turns this red: material.__python_owns__ = False dropped from material_of.
def test_the_material_table_keeps_the_silicon_carbide_after_python_lets_it_go() -> None:
    from raser.core.deposit.geant4.g4ppyy_runtime import g4b
    from raser_app.cflm.cflm_p1 import cflmDetectorConstruction

    stand_in = SimpleNamespace(nist=g4b.G4NistManager.Instance())
    cflmDetectorConstruction.pad_material(stand_in, "SiC")
    # Geant4's material table keeps the material; Python deleting it would leave the table a dangling entry.
    assert stand_in.compound.__python_owns__ is False

    del stand_in
    gc.collect()

    # the next pad build must not crash on what the table still holds
    built_again = SimpleNamespace(nist=g4b.G4NistManager.Instance())
    cflmDetectorConstruction.pad_material(built_again, "SiC")
    assert built_again.compound.GetDensity() / (g4b.g / g4b.cm3) == pytest.approx(3.211, rel=1e-9)

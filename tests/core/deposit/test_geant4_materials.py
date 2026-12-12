import gc
import weakref
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.geant4


def _construction(configuration, column):
    from raser.core.deposit.along_beam import parse_along_beam
    from raser.core.deposit.geant4.detector_construction import (
        GeneralDetectorConstruction,
    )

    device = SimpleNamespace(
        l_x=100, l_y=100, l_z=50, material="SiC", direct_edep=False
    )
    devices = {"Device": device}
    configuration = {
        "world": "G4_Galactic",
        "geant4_model": "device",
        "along_beam": ["source", {"gap": 100}, *column, {"slot": "Device"}],
        **configuration,
    }
    return GeneralDetectorConstruction(
        devices, parse_along_beam(configuration, devices), configuration, 2
    )


def test_silicon_carbide_has_as_many_carbon_atoms_as_silicon_atoms() -> None:
    construction = _construction({"materials": {}, "objects": {}}, [])
    silicon_carbide = construction.materials["SiC"]
    atoms = silicon_carbide.GetVecNbOfAtomsPerVolume()

    assert atoms[1] / atoms[0] == pytest.approx(1.0, rel=1e-6)
    # and about 70.0 % of its mass is silicon (28.086 / (28.086 + 12.011))
    assert silicon_carbide.GetFractionVector()[0] == pytest.approx(0.7005, abs=2e-4)


def test_shares_of_atoms_become_shares_of_mass_by_the_atomic_mass() -> None:
    construction = _construction(
        {
            "materials": {
                "SiO2": {"density": 2.2, "elements": {"Si": 5e307, "O": 1e308}}
            },
            "objects": {
                "pcb": {
                    "shape": "box",
                    "size": [10, 10, 10],
                    "hole": 2,
                    "material": "SiO2",
                }
            },
        },
        ["pcb"],
    )
    silica = construction.materials["SiO2"]

    # 28.086 / (28.086 + 2 * 15.999) = 0.4674 of the mass is silicon
    mass = silica.GetFractionVector()
    assert mass[0] == pytest.approx(0.4674, abs=1e-3)
    assert mass[1] == pytest.approx(0.5326, abs=1e-3)
    atoms = silica.GetVecNbOfAtomsPerVolume()
    assert atoms[1] / atoms[0] == pytest.approx(2.0, rel=1e-6)
    assert construction.logical["pcb"].GetMaterial().GetName() == "SiO2"


def test_a_material_with_three_elements_takes_all_of_them() -> None:
    construction = _construction(
        {
            "materials": {
                "FR4": {"density": 1.85, "elements": {"Si": 1, "O": 2, "H": 4}}
            }
        },
        [],
    )
    material = construction.materials["FR4"]
    fractions = material.GetFractionVector()
    mass = [fractions[i] for i in range(material.GetNumberOfElements())]

    assert len(mass) == 3
    assert sum(mass) == pytest.approx(1.0, abs=1e-9)
    assert mass[2] == pytest.approx(
        4 * 1.008 / (28.086 + 2 * 15.999 + 4 * 1.008), abs=1e-3
    )


@pytest.mark.parametrize(
    ("materials", "message"),
    [
        (
            {"G4_Al": {"density": 1, "elements": {"Si": 1}}},
            "conflicts with a NIST material name",
        ),
        ({"X": {"density": 1, "elements": {"Xx": 1}}}, "unknown Geant4 element 'Xx'"),
        (
            {"G4_Al": {"density": 1, "mass_fractions": {"Si": 1}}},
            "conflicts with a NIST material name",
        ),
        (
            {"X": {"density": 1, "mass_fractions": {"Xx": 1}}},
            "unknown Geant4 element 'Xx'",
        ),
        (
            {"X": {"density": 1, "nist": "G4_NOPE"}},
            "'G4_NOPE' is not a Geant4 NIST material",
        ),
    ],
)
def test_a_material_geant4_cannot_build_is_refused(materials, message) -> None:
    with pytest.raises(ValueError, match=message):
        _construction({"materials": materials, "objects": {}}, [])


def test_a_tube_has_its_length_along_z_and_a_box_its_hole_through_all_of_it() -> None:
    construction = _construction(
        {
            "objects": {
                "pipe": {
                    "shape": "tube",
                    "inner_radius": 100,
                    "outer_radius": 200,
                    "length": 1000,
                    "material": "G4_Al",
                },
                "plate": {
                    "shape": "box",
                    "size": [1000, 1000, 40],
                    "hole": 100,
                    "material": "G4_Al",
                },
            }
        },
        ["pipe", "plate"],
    )
    from raser.core.deposit.geant4.g4ppyy_runtime import g4b

    pipe = construction.solid["pipe"]
    assert pipe.GetZHalfLength() == pytest.approx(500 * g4b.um, abs=0)
    assert pipe.GetOuterRadius() == pytest.approx(200 * g4b.um, abs=0)
    assert pipe.GetInnerRadius() == pytest.approx(100 * g4b.um, abs=0)
    # the plate follows the pipe: its centre is a length of the pipe plus half its thickness
    assert construction.physical["plate"].GetTranslation().z() == pytest.approx(
        (100 + 1000 + 20) * g4b.um, abs=1e-6
    )
    # the hole goes through the whole thickness: the middle of the plate is empty down to both faces (40 um thick)
    plate = construction.solid["plate"]
    for z in (-19, 0, 19):
        assert plate.Inside(g4b.G4ThreeVector(0, 0, z * g4b.um)) == g4b.kOutside
    assert plate.Inside(g4b.G4ThreeVector(300 * g4b.um, 0, 0)) == g4b.kInside


def test_mass_fractions_and_excitation_in_native_units() -> None:
    from raser.core.deposit.geant4.g4ppyy_runtime import g4b

    definition = {"density": 1.0, "mass_fractions": {"H": 0.25, "O": 0.75}}
    materials = _construction(
        {
            "materials": {
                "HO_default": definition,
                "HO_override": {**definition, "I_eV": 75.0},
            }
        },
        [],
    ).materials
    for name in ("HO_default", "HO_override"):
        fractions = materials[name].GetFractionVector()
        assert [fractions[0], fractions[1]] == [0.25, 0.75]
    default = materials["HO_default"].GetIonisation().GetMeanExcitationEnergy() / g4b.eV
    explicit = materials["HO_override"].GetIonisation().GetMeanExcitationEnergy()
    assert 19 < default < 95
    assert default != 75.0
    assert explicit == 75.0 * g4b.eV
    assert explicit / g4b.eV == 75.0


def test_nist_clone_uses_new_density_and_can_override_excitation() -> None:
    from raser.core.deposit.geant4.g4ppyy_runtime import g4b

    definition = {"density": 1.8, "nist": "G4_WATER"}
    construction = _construction(
        {
            "materials": {
                "DenseWater": definition,
                "ExcitedWater": {**definition, "I_eV": 81.5},
            }
        },
        [],
    )
    water = construction.nist.FindOrBuildMaterial("G4_WATER")
    clone = construction.materials["DenseWater"]
    override = construction.materials["ExcitedWater"]
    assert clone.GetDensity() / (g4b.g / g4b.cm3) == pytest.approx(1.8)
    assert clone.GetNumberOfElements() == water.GetNumberOfElements() == 2
    for index in range(water.GetNumberOfElements()):
        assert clone.GetFractionVector()[index] == water.GetFractionVector()[index]
    assert clone.GetIonisation().GetMeanExcitationEnergy() == 78.0 * g4b.eV
    assert override.GetIonisation().GetMeanExcitationEnergy() == 81.5 * g4b.eV
    assert water.GetIonisation().GetMeanExcitationEnergy() == 78.0 * g4b.eV


def test_global_table_owns_custom_material_and_reuses_builtin_devices() -> None:
    from raser.core.deposit.geant4.g4ppyy_runtime import g4b

    configuration = {
        "materials": {"KeepInGeant4": {"density": 1, "elements": {"O": 1}}}
    }
    first = _construction(configuration, [])
    diamond = first.device_material("Diamond")
    material = first.materials.pop("KeepInGeant4")
    assert material.__python_owns__ is False
    original_index = material.GetIndex()
    proxy = weakref.ref(material)
    del material
    gc.collect()
    assert proxy() is None
    table_material = g4b.G4Material.GetMaterial("KeepInGeant4", False)
    assert table_material.GetIndex() == original_index
    assert table_material.GetFractionVector()[0] == 1.0

    second = _construction({}, [])
    assert second.materials["SiC"].GetIndex() == first.materials["SiC"].GetIndex()
    assert second.device_material("Diamond").GetIndex() == diamond.GetIndex()
    assert diamond.GetDensity() / (g4b.g / g4b.cm3) == pytest.approx(3.52)
    with pytest.raises(ValueError, match="KeepInGeant4.*already registered in Geant4"):
        _construction(configuration, [])


def test_invalid_batch_does_not_register_its_earlier_custom_materials() -> None:
    from raser.core.deposit.geant4.g4ppyy_runtime import g4b

    definitions = {
        "RetryOxygen": {"density": 1, "elements": {"O": 1}},
        "UnknownElement": {"density": 1, "elements": {"Xx": 1}},
    }
    with pytest.raises(ValueError, match="unknown Geant4 element 'Xx'"):
        _construction({"materials": definitions}, [])
    assert not g4b.G4Material.GetMaterial("RetryOxygen", False)
    del definitions["UnknownElement"]
    assert _construction({"materials": definitions}, []).materials["RetryOxygen"]

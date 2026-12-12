import importlib.util
import sys
from types import SimpleNamespace

import pytest


@pytest.fixture
def bridge(monkeypatch):
    class Material:
        table: dict = {}

        def __init__(self, name, density, count):
            self.density = density
            self.count = count
            self.added: list[tuple[str, float]] = []
            self.excitation = None
            self.__python_owns__ = True
            self.table[name] = self

        @classmethod
        def GetMaterial(cls, name, warn):
            assert warn is False
            return cls.table.get(name)

        def AddElement(self, element, fraction):
            assert self.__python_owns__ is False
            self.added.append((element.symbol, fraction))

        def GetIonisation(self):
            return self

        def SetMeanExcitationEnergy(self, energy):
            assert len(self.added) == self.count
            self.excitation = energy

    def find_element(symbol, _):
        mass = {"H": 1, "O": 16, "C": 12, "Si": 28}.get(symbol)
        return (
            None if mass is None else SimpleNamespace(symbol=symbol, GetA=lambda: mass)
        )

    def clone(name, base, density):
        assert base == "G4_WATER"
        cloned = Material(name, density, 0)
        cloned.__python_owns__ = False
        return cloned

    def find_material(name, warn):
        assert warn is False
        existing = Material.table.get(name)
        if existing is not None:
            return existing
        if name in {"G4_WATER", "G4_POLYSTYRENE"}:
            return Material(name, 1, 0)
        return None

    nist = SimpleNamespace(
        GetNistMaterialNames=lambda: ["G4_WATER", "G4_POLYSTYRENE"],
        FindOrBuildElement=find_element,
        FindOrBuildMaterial=find_material,
        BuildMaterialWithNewDensity=clone,
    )
    fake = SimpleNamespace(
        g4b=SimpleNamespace(
            include=lambda _: None,
            G4VUserDetectorConstruction=object,
            G4Material=Material,
            eV=0.125,
            g=2,
            cm3=1,
        ),
        volumes_to_geant4_on_error=lambda method: method,
    )
    package = "raser.core.deposit.geant4"
    monkeypatch.setitem(sys.modules, f"{package}.g4ppyy_runtime", fake)
    spec = importlib.util.find_spec(f"{package}.detector_construction")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module, nist


def test_binding_receives_original_mass_fractions_and_excitation_units(bridge) -> None:
    module, nist = bridge
    definition = {
        "density": 1,
        "mass_fractions": {"H": 0.25, "O": 0.75 + 5e-13},
        "I_eV": 75,
    }
    module.check_materials({"materials": {"mix": definition}})
    prepared = module._prepare_material(nist, "mix", definition)
    material = module._build_material(nist, "mix", *prepared)
    assert material.added == [("H", 0.25), ("O", 0.75 + 5e-13)]
    assert material.density == 2
    assert material.excitation == 9.375


def test_binding_rejects_global_conflicts_and_reuses_its_own_builtins(bridge) -> None:
    module, nist = bridge
    first = module.GeneralDetectorConstruction.__new__(
        module.GeneralDetectorConstruction
    )
    second = module.GeneralDetectorConstruction.__new__(
        module.GeneralDetectorConstruction
    )
    for construction in (first, second):
        construction.materials = {}
        construction.nist = nist

    first.create_material("custom", 1, {"H": 1e308, "O": 1e308})
    assert first.materials["custom"].added == [("H", 1 / 17), ("O", 16 / 17)]
    for definition in (
        {"density": 1, "elements": {"O": 1}},
        {"density": 1, "mass_fractions": {"O": 1}},
        {"density": 1, "nist": "G4_WATER"},
    ):
        with pytest.raises(ValueError, match="already registered in Geant4"):
            module._prepare_material(nist, "custom", definition)

    assert first.device_material("SiC") is second.device_material("SiC")
    module.g4b.G4Material("Diamond", 1, 0)
    with pytest.raises(
        ValueError, match="built-in device material 'Diamond' is already registered"
    ):
        second.device_material("Diamond")


def test_direct_edep_device_resolves_nist_material_and_refuses_unknown_or_non_direct_edep(
    bridge, monkeypatch
) -> None:
    from unittest.mock import Mock

    module, nist = bridge
    construction = module.GeneralDetectorConstruction.__new__(
        module.GeneralDetectorConstruction
    )
    construction.materials = {}
    construction.nist = nist

    polystyrene = construction.device_material(
        "G4_POLYSTYRENE", "calorimeter", direct_edep=True
    )
    assert construction.materials["G4_POLYSTYRENE"] is polystyrene
    with pytest.raises(ValueError, match="requires direct_edep"):
        construction.device_material("G4_POLYSTYRENE", "calorimeter", direct_edep=False)
    with pytest.raises(ValueError, match="no Geant4 material 'G4_NO_SUCH'"):
        construction.device_material("G4_NO_SUCH", "calorimeter", direct_edep=True)

    # Custom material registered in Geant4's global table with a G4_ prefix must not bypass NIST lookup.
    construction.create_material("G4_CUSTOM_ONLY", 1, {"C": 1})
    with pytest.raises(ValueError, match="no Geant4 material 'G4_CUSTOM_ONLY'"):
        construction.device_material("G4_CUSTOM_ONLY", "calorimeter", direct_edep=True)

    # GDML import forwards my_d.direct_edep to device_material (isolated without polluting sys.modules).
    monkeypatch.setitem(sys.modules, module.__name__, module)
    gdml_spec = importlib.util.find_spec("raser.core.deposit.geant4.g4_gdml_import")
    assert gdml_spec is not None and gdml_spec.loader is not None
    gdml_module = importlib.util.module_from_spec(gdml_spec)
    gdml_spec.loader.exec_module(gdml_module)

    gdml = gdml_module.GDMLDetectorConstruction.__new__(
        gdml_module.GDMLDetectorConstruction
    )
    gdml.materials = {}
    gdml.nist = nist
    gdml.create_box = Mock()
    direct_dev = SimpleNamespace(l_x=1, l_y=1, l_z=1, direct_edep=True)
    gdml._build_raser_detector_and_objects(direct_dev, {}, "G4_POLYSTYRENE")
    assert gdml.create_box.call_args[0][1] is polystyrene
    ordinary_dev = SimpleNamespace(l_x=1, l_y=1, l_z=1, direct_edep=False)
    with pytest.raises(ValueError, match="requires direct_edep"):
        gdml._build_raser_detector_and_objects(ordinary_dev, {}, "G4_POLYSTYRENE")

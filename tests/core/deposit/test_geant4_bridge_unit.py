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

    nist = SimpleNamespace(
        GetNistMaterialNames=lambda: ["G4_WATER"],
        FindOrBuildElement=find_element,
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

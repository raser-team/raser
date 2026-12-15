"""GDML imports with the slots and objects of along_beam, built by the real
GeneralDetectorConstruction and GDMLDetectorConstruction on recorded Geant4
calls; the GDML files are small samples written here, no readout board."""

import hashlib
import importlib.util
import math
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest.mock import Mock

import numpy as np
import pytest

from raser.core.deposit.along_beam import object_volume_name
from raser.core.deposit.simulate_deposits import (
    g4_configuration,
    layout_of,
    world_half_side,
)
from raser.core.deposit.source_pose import source_points

_PACKAGE = "raser.core.deposit.geant4"
_WRAPPER = "RASER_GDML_WRAPPER_WORLD"
UM = 0.001  # Geant4 lengths are in mm
DEG = math.pi / 180


class Vector(tuple):
    def __new__(cls, x=0.0, y=0.0, z=0.0):
        return super().__new__(cls, (float(x), float(y), float(z)))

    def x(self):
        return self[0]

    def y(self):
        return self[1]

    def z(self):
        return self[2]


class Rotation:
    """A CLHEP HepRotation: rotateX(a) turns the rotation already there."""

    def __init__(self):
        self.m = np.eye(3)

    def _turn(self, axis, angle):
        c, s = math.cos(angle), math.sin(angle)
        i, j = [(1, 2), (2, 0), (0, 1)][axis]
        r = np.eye(3)
        r[i, i], r[i, j], r[j, i], r[j, j] = c, -s, s, c
        self.m = r @ self.m

    def rotateX(self, angle):
        self._turn(0, angle)

    def rotateY(self, angle):
        self._turn(1, angle)

    def rotateZ(self, angle):
        self._turn(2, angle)

    def invert(self):
        self.m = self.m.T


class Logical:
    def __init__(self, solid, material, name):
        self.solid, self.material, self.name = solid, material, name
        self.daughters = []
        self.vis = None
        self.limits = None

    def GetName(self):
        return self.name

    def GetNoDaughters(self):
        return len(self.daughters)

    def GetDaughter(self, i):
        return self.daughters[i]

    def SetVisAttributes(self, vis):
        self.vis = vis

    def SetUserLimits(self, limits):
        self.limits = limits

    def GetSolid(self):
        return self.solid


class Physical:
    def __init__(self, name, logical, rotation, position, mother, check):
        self.name, self.logical = name, logical
        self.rotation, self.position, self.check = rotation, position, check
        if mother is not None:
            mother.logical.daughters.append(self)

    def GetLogicalVolume(self):
        return self.logical


class Geant4:
    """The Geant4 calls the constructions make, recorded."""

    module: Any
    general: Any

    def __init__(self):
        self.nullptr = object()
        self.invisible = object()
        self.placements: list[Physical] = []
        self.parser = Mock()
        self.gdml_world = Physical(
            _WRAPPER, Logical("solid", "G4_AIR", _WRAPPER), None, None, None, False
        )
        for name in ("Board", "Holder"):
            Physical(
                name,
                Logical("solid", "FR4", name),
                None,
                Vector(),
                self.gdml_world,
                False,
            )
        self.parser.GetWorldVolume.return_value = self.gdml_world
        self.parser.GetVolume.side_effect = lambda name: Logical("solid", "FR4", name)
        nist = SimpleNamespace(
            FindOrBuildMaterial=lambda name, warn=True: f"material {name}",
            GetNistMaterialNames=lambda: ["G4_Galactic", "G4_Al", "G4_Si", "G4_AIR"],
        )

        def placement(rotation, position, a, b, mother, many, copy, check):
            name, logical = (a, b) if isinstance(a, str) else (b, a)
            pv = Physical(
                name,
                logical,
                rotation,
                position,
                None if mother is self.nullptr else mother,
                check,
            )
            self.placements.append(pv)
            return pv

        invisible = self.invisible

        class vis(SimpleNamespace):
            def __init__(self, colour=None):
                super().__init__(
                    colour=colour,
                    SetVisibility=Mock(),
                    SetForceWireframe=Mock(),
                    SetForceSolid=Mock(),
                )

            @staticmethod
            def GetInvisible():
                return invisible

        self.bindings = SimpleNamespace(
            include=Mock(),
            cppyy=SimpleNamespace(nullptr=self.nullptr),
            G4VUserDetectorConstruction=object,
            G4NistManager=SimpleNamespace(Instance=lambda: nist),
            G4UserLimits=lambda step: SimpleNamespace(step=step),
            G4VisAttributes=vis,
            G4Colour=lambda *rgba: rgba,
            G4Color=lambda *rgb: rgb,
            G4GDMLParser=lambda: self.parser,
            G4ThreeVector=Vector,
            G4RotationMatrix=Rotation,
            G4PVPlacement=placement,
            G4Box=lambda name, *half: SimpleNamespace(name=name, half=half),
            G4LogicalVolume=Logical,
            um=UM,
            deg=DEG,
            degree=DEG,
        )

    def placed(self, name):
        (pv,) = [pv for pv in self.placements if pv.name == name]
        return pv


@pytest.fixture
def g4(monkeypatch: pytest.MonkeyPatch):
    """The real detector_construction and g4_gdml_import on recorded Geant4."""
    fake = Geant4()
    runtime = ModuleType(f"{_PACKAGE}.g4ppyy_runtime")
    setattr(runtime, "g4b", fake.bindings)
    setattr(runtime, "volumes_to_geant4_on_error", lambda function: function)
    monkeypatch.setitem(sys.modules, runtime.__name__, runtime)
    modules = {}
    for name in ("detector_construction", "g4_gdml_import"):
        spec = importlib.util.find_spec(f"{_PACKAGE}.{name}")
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, spec.name, module)
        spec.loader.exec_module(module)
        modules[name] = module
    fake.module = modules["g4_gdml_import"]
    fake.general = modules["detector_construction"]
    return fake


def _device(l_x=1000.0, l_y=800.0, l_z=50.0, metal_layers=None):
    return SimpleNamespace(
        l_x=l_x,
        l_y=l_y,
        l_z=l_z,
        material="Si",
        direct_edep=False,
        metal_layers=metal_layers,
    )


def _gdml(path: Path, world: str = "Board", volumes=("Board", "Holder")) -> Path:
    body = "".join(
        f'<volume name="{name}"/>' for name in dict.fromkeys((*volumes, world))
    )
    path.write_text(
        f"<gdml><structure>{body}</structure>"
        f'<setup name="Default"><world ref="{world}"/></setup></gdml>'
    )
    return path


# pcb_readout_gdml.py, with a sample GDML file in place of the board
PCB: dict[str, Any] = {
    "geant4_model": "gdml_import",
    "materials": {},
    "objects": {},
    "world": "G4_Galactic",
    "world_half_size_um": 2000000,
    "maxstep": 2,
    "source": {"name": "decay/Sr90", "at": [0, 0, -60000], "towards": [0, 0, 10000]},
    "gdml": {
        "top_volume": "World_Wrapper",
        "auto_center": False,
        "position_um": [0, 0, 0],
        "rotation_xyz": [0, 0, 0],
        "placement_name": "PCB_Readout",
    },
}


def _two(path: Path, **gdml):
    """ref, a gap, dut turned and moved, and a box object, with a GDML file."""
    return {
        "geant4_model": "gdml_import",
        "materials": {},
        "objects": {
            "Al": {"shape": "box", "size": [3000, 3000, 10], "material": "G4_Al"}
        },
        "world": "G4_Galactic",
        "maxstep": 2,
        "source": {"name": "decay/Sr90"},
        "along_beam": [
            "source",
            {"gap": 2000},
            "Al",
            {"gap": 0},
            {"slot": "ref"},
            {"gap": 3000},
            {
                "slot": "dut",
                "offset": [200, -100],
                "facing": "downstream",
                "rotation_y": 15,
            },
        ],
        "gdml": {
            "file": str(path),
            "top_volume": "Board",
            "auto_center": False,
            "position_um": [0, 0, 1000],
            "placement_name": "Board_PV",
            **gdml,
        },
    }


DEVICES = {"ref": _device(), "dut": _device(600.0, 600.0, 100.0)}


def _configuration(setup):
    """The configuration Geant4 runs with, as the deposit stage makes it."""
    layout = layout_of(DEVICES, setup)
    return layout, g4_configuration(
        {"par_type": "e-", "par_energy": 1},
        setup,
        layout,
        1,
        {},
        "any",
        None,
        generated_limit=10,
    )


# 1. the slot Device with and without along_beam


def test_explicit_along_beam_places_device_as_the_implicit_slot(tmp_path, g4):
    path = _gdml(
        tmp_path / "board.gdml", volumes=("World_Wrapper",), world="World_Wrapper"
    )
    implicit = {**PCB, "gdml": {**PCB["gdml"], "file": str(path)}}
    explicit = {**implicit, "along_beam": ["source", {"slot": "Device"}]}
    device = _device()
    old, new = (
        layout_of({"Device": device}, implicit),
        layout_of({"Device": device}, explicit),
    )

    assert old.slots == new.slots
    assert old.objects == new.objects == ()
    (slot,) = new.slots
    assert (
        slot.name,
        slot.z,
        slot.offset,
        slot.facing,
        slot.rotation_x,
        slot.rotation_y,
        slot.rotation_z,
    ) == ("Device", 0.0, (0.0, 0.0), "upstream", 0.0, 0.0, 0)
    assert slot.to_world(500, 400, 25) == (0.0, 0.0, 25.0)
    assert np.array_equal(np.array(slot.matrix, dtype=float), np.eye(3))
    # the length of the column: none without along_beam, the slot with it
    assert (old.length, new.length) == (0.0, 50.0)

    built = []
    for setup, layout in ((implicit, old), (explicit, new)):
        g4.placements.clear()
        construction = g4.module.GDMLDetectorConstruction(
            {"Device": device}, layout, setup, 2
        )
        pv = g4.placed("Device")
        built.append(
            (
                pv.position,
                pv.rotation.m.tolist(),
                pv.logical.solid.half,
                pv.logical.limits.step,
                construction.solid["world"].half,
            )
        )
    assert built[0] == built[1]
    assert built[0][0] == (0.0, 0.0, 25 * UM)
    assert built[0][2] == (500 * UM, 400 * UM, 25 * UM)
    assert built[0][3] == 2 * UM
    assert built[0][4] == (2000000 * UM,) * 3


def test_the_slot_device_is_where_the_single_device_form_builds_it(tmp_path, g4):
    path = _gdml(
        tmp_path / "board.gdml", volumes=("World_Wrapper",), world="World_Wrapper"
    )
    setup = {**PCB, "gdml": {**PCB["gdml"], "file": str(path)}}
    device = _device()
    single = g4.module.GDMLDetectorConstruction(device, setup, "Si", 2)
    single_pv = g4.placed("Device")
    g4.placements.clear()
    slots = g4.module.GDMLDetectorConstruction(
        {"Device": device}, layout_of({"Device": device}, setup), setup, 2
    )
    slot_pv = g4.placed("Device")

    assert single_pv.position == slot_pv.position == (0.0, 0.0, 25 * UM)
    assert single_pv.logical.solid.half == slot_pv.logical.solid.half
    assert single_pv.logical.limits.step == slot_pv.logical.limits.step == 2 * UM
    assert single.solid["world"].half == slots.solid["world"].half
    # the single form places Device unturned, the slot with the identity
    assert single_pv.rotation is g4.nullptr
    assert np.array_equal(slot_pv.rotation.m, np.eye(3))


def test_world_without_its_half_size_covers_the_old_world_and_the_column(tmp_path, g4):
    path = _gdml(tmp_path / "board.gdml")
    setup = {key: value for key, value in PCB.items() if key != "world_half_size_um"}
    setup = {**setup, "gdml": {"file": str(path), "auto_center": False}}
    device = _device(l_z=30000.0)
    layout = layout_of({"Device": device}, setup)
    configuration = g4_configuration(
        {"par_type": "e-"}, setup, layout, 1, {}, "any", None, generated_limit=10
    )
    construction = g4.module.GDMLDetectorConstruction(
        {"Device": device}, layout, configuration, 2
    )
    old = g4.module.gdml_world_half_side(device, configuration)
    assert (
        old == 2 * 60000
    )  # the source at z = -60000 um reaches farther than the device
    assert construction.solid["world"].half == (old * UM,) * 3

    long = _two(path)
    long["along_beam"].insert(5, {"gap": 900000})
    layout, configuration = _configuration(long)
    construction = g4.module.GDMLDetectorConstruction(DEVICES, layout, configuration, 2)
    expected = world_half_side(layout, configuration)
    assert expected > layout.length
    assert construction.solid["world"].half == (expected * UM,) * 3


# 2. two slots and an object with a GDML volume or world


@pytest.mark.parametrize("mode", ["placement", "wrapper-world"])
def test_two_slots_are_built_where_the_layout_has_them(tmp_path, g4, mode):
    world = _WRAPPER if mode == "wrapper-world" else "Board"
    path = _gdml(tmp_path / "board.gdml", world=world)
    layout, configuration = _configuration(_two(path))
    construction = g4.module.GDMLDetectorConstruction(DEVICES, layout, configuration, 2)

    assert [slot.name for slot in layout.slots] == ["ref", "dut"]
    world_pv = construction.physical["world"]
    if mode == "wrapper-world":
        assert world_pv is g4.gdml_world
        g4.parser.GetVolume.assert_not_called()
    else:
        assert g4.placed("Board_PV").position == (0.0, 0.0, 1000 * UM)
        assert g4.placed("Board_PV").rotation is g4.nullptr
    for slot in layout.slots:
        pv = g4.placed(slot.name)
        # in the world, and turned as the slot: the placement takes the
        # inverse of the turn of the device
        assert pv in world_pv.logical.daughters
        centre = slot.to_world(slot.l_x / 2, slot.l_y / 2, slot.l_z / 2)
        assert pv.position == pytest.approx(tuple(c * UM for c in centre))
        assert np.allclose(pv.rotation.m.T, np.array(slot.matrix, dtype=float))
        assert pv.logical.limits is construction.fStepLimit
        assert pv.logical.limits.step == 2 * UM
        point = (123.0, 456.0, slot.l_z / 3)
        assert slot.to_device(*slot.to_world(*point)) == pytest.approx(point)
    dut = layout.slot("dut")
    assert (dut.offset, dut.facing, dut.rotation_y) == (
        (200.0, -100.0),
        "downstream",
        15.0,
    )
    assert dut.z == pytest.approx(2000 + 10 + 50 + 3000)
    assert g4.placed("ref").position == pytest.approx((0.0, 0.0, (2000 + 10 + 25) * UM))
    assert g4.placed(object_volume_name("Al")).position == pytest.approx(
        (0.0, 0.0, (2000 + 5) * UM)
    )


def test_steps_go_to_the_slot_their_volume_is_named_for(tmp_path, g4):
    path = _gdml(tmp_path / "board.gdml")
    layout, configuration = _configuration(_two(path))
    g4.module.GDMLDetectorConstruction(DEVICES, layout, configuration, 2)
    # the stepping action keeps a step in a volume named as a slot; every
    # volume built has a name of its own, GDML volumes none of the slots'
    names = [pv.logical.GetName() for pv in g4.placements]
    gdml_names = {"Board", "Holder"}
    assert sorted(names) == sorted(
        ["world", "Board", object_volume_name("Al"), "ref", "dut"]
    )
    slots = {slot.name for slot in layout.slots}
    owned = [name for name in [*names, *gdml_names] if name in slots]
    assert sorted(owned) == ["dut", "ref"]


@pytest.mark.parametrize("mode", ["placement", "wrapper-world"])
def test_imported_style_reaches_only_imported_volumes(tmp_path, g4, mode):
    world = _WRAPPER if mode == "wrapper-world" else "Board"
    path = _gdml(tmp_path / "board.gdml", world=world)
    setup = _two(path)
    setup["visualization"] = {
        "imported_colour_rgba": [0, 1, 0, 1],
        "device_colour_rgba": [1, 0, 0, 0.5],
    }
    layout, configuration = _configuration(setup)
    construction = g4.module.GDMLDetectorConstruction(DEVICES, layout, configuration, 2)
    logical = construction.logical

    for name in ("ref", "dut"):
        assert logical[name].vis.colour == (1.0, 0.0, 0.0, 0.5)
    assert logical[object_volume_name("Al")].vis.colour == (0.15, 0.45, 0.75)
    imported = [
        pv.logical
        for pv in g4.gdml_world.logical.daughters
        if pv.logical.GetName() in ("Board", "Holder")
    ]
    if mode == "placement":
        imported = [logical["Board_PV"]]
        assert logical["world"].vis is g4.invisible
    for volume in imported:
        assert volume.vis.colour == (0.0, 1.0, 0.0, 1.0)


def test_hidden_devices_hide_every_slot(tmp_path, g4):
    path = _gdml(tmp_path / "board.gdml")
    setup = _two(path)
    setup["visualization"] = {"hide_device": True}
    layout, configuration = _configuration(setup)
    construction = g4.module.GDMLDetectorConstruction(DEVICES, layout, configuration, 2)
    assert construction.logical["ref"].vis is g4.invisible
    assert construction.logical["dut"].vis is g4.invisible


# 3. overlaps and names


def test_side_by_side_items_that_overlap_are_refused_before_geant4(tmp_path):
    setup = _two(_gdml(tmp_path / "board.gdml"))
    setup["along_beam"][4] = [{"slot": "ref"}, {"slot": "dut", "offset": [500, 0]}]
    del setup["along_beam"][5:]
    with pytest.raises(ValueError, match="side-by-side items overlap: 'ref' and 'dut'"):
        layout_of(DEVICES, setup)
    setup["along_beam"][4] = [{"slot": "ref"}, {"slot": "dut", "offset": [900, 0]}]
    assert [slot.offset for slot in layout_of(DEVICES, setup).slots] == [
        (0.0, 0.0),
        (900.0, 0.0),
    ]


@pytest.mark.parametrize(
    ("volumes", "gdml", "message"),
    [
        (("Board", "dut"), {}, r"has the volumes \['dut'\], which are also slots"),
        (("Board", "Al"), {}, r"has the volumes \['Al'\], which are also slots"),
        (
            ("Board",),
            {"placement_name": "ref"},
            r"gdml.placement_name 'ref' is also a slot",
        ),
    ],
)
def test_gdml_named_as_a_slot_or_object_is_refused_before_reading(
    tmp_path, g4, volumes, gdml, message
):
    path = _gdml(tmp_path / "board.gdml", volumes=volumes)
    layout, configuration = _configuration(_two(path, **gdml))
    with pytest.raises(ValueError, match=message):
        g4.module.GDMLDetectorConstruction(DEVICES, layout, configuration, 2)
    g4.parser.Read.assert_not_called()
    assert [pv.name for pv in g4.placements] == []


@pytest.mark.parametrize("mode", ["placement", "wrapper-world"])
def test_no_placement_checks_for_overlaps(tmp_path, g4, mode):
    path = _gdml(
        tmp_path / "board.gdml", world=_WRAPPER if mode == "wrapper-world" else "Board"
    )
    layout, configuration = _configuration(_two(path))
    g4.module.GDMLDetectorConstruction(DEVICES, layout, configuration, 2)
    g4.parser.SetOverlapCheck.assert_called_once_with(False)
    assert g4.placements and all(pv.check is False for pv in g4.placements)
    # the construction without a GDML file checks every placement
    g4.placements.clear()
    plain = {key: value for key, value in configuration.items() if key != "gdml"}
    g4.general.GeneralDetectorConstruction(
        DEVICES, layout, {**plain, "geant4_model": "device"}, 2
    )
    assert g4.placements and all(pv.check is True for pv in g4.placements)


def test_every_slot_is_refused_with_metal_layers(tmp_path):
    setup = _two(_gdml(tmp_path / "board.gdml"))
    devices = {"ref": _device(), "dut": _device(metal_layers={"front": ()})}
    with pytest.raises(ValueError, match="GDML imports take no device metal_layers"):
        layout_of(devices, setup)


# the source and the construction the run takes


def test_default_source_axis_needs_along_beam_and_a_first_slot_past_the_origin(
    tmp_path,
):
    setup = _two(_gdml(tmp_path / "board.gdml"))
    assert source_points(setup) is None
    layout, configuration = _configuration(setup)
    assert configuration["par_in"] == [0.0, 0.0, 0.0]
    assert configuration["par_out"] == [0.0, 0.0, layout.slots[0].z]
    with pytest.raises(ValueError, match="give both source.at and source.towards"):
        source_points(
            {key: value for key, value in setup.items() if key != "along_beam"}
        )
    setup["along_beam"] = ["source", {"slot": "ref"}, {"slot": "dut"}]
    layout = layout_of(DEVICES, setup)
    with pytest.raises(
        ValueError, match="the first slot 'ref' of the g4setup is at z = 0.0 um"
    ):
        g4_configuration(
            {"par_type": "e-"}, setup, layout, 1, {}, "any", None, generated_limit=10
        )


def test_the_run_gives_the_gdml_construction_its_devices_and_layout(monkeypatch):
    runtime = ModuleType(f"{_PACKAGE}.g4ppyy_runtime")
    g4b = Mock()
    g4b.G4RunManager.GetRunManager.side_effect = RuntimeError(
        "stop after the construction"
    )
    for name, value in (
        ("g4b", g4b),
        ("claim_run", Mock()),
        ("hand_to_geant4", Mock()),
        ("reseed_clhep", Mock()),
        ("volumes_to_geant4_on_error", lambda f: f),
    ):
        setattr(runtime, name, value)
    monkeypatch.setitem(sys.modules, runtime.__name__, runtime)
    construction = Mock()
    fake_gdml = ModuleType(f"{_PACKAGE}.g4_gdml_import")
    setattr(fake_gdml, "GDMLDetectorConstruction", construction)
    monkeypatch.setitem(sys.modules, fake_gdml.__name__, fake_gdml)
    for name in (
        "detector_construction",
        "action_initialization",
        "drivers",
        "interaction",
    ):
        spec = importlib.util.find_spec(f"{_PACKAGE}.{name}")
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, spec.name, module)
        spec.loader.exec_module(module)
    interaction = sys.modules[f"{_PACKAGE}.interaction"]
    run = SimpleNamespace(
        devices=DEVICES,
        layout="the layout",
        geant4_model="gdml_import",
        seed=None,
        event_seed=None,
    )
    with pytest.raises(RuntimeError, match="stop after the construction"):
        interaction.GeneralG4Interaction._set_up(
            run,
            {"maxstep": 2},
            None,
            sys.modules[
                f"{_PACKAGE}.detector_construction"
            ].GeneralDetectorConstruction,
            None,
        )
    construction.assert_called_once_with(DEVICES, "the layout", {"maxstep": 2}, 2)


def test_gdml_digest_is_still_checked_with_slots(tmp_path, g4):
    path = _gdml(tmp_path / "board.gdml")
    setup = _two(path, sha256=hashlib.sha256(b"other").hexdigest())
    layout, configuration = _configuration(setup)
    with pytest.raises(ValueError, match=hashlib.sha256(path.read_bytes()).hexdigest()):
        g4.module.GDMLDetectorConstruction(DEVICES, layout, configuration, 2)
    g4.parser.Read.assert_not_called()


# review: objects without along_beam, the placement named world, the keywords
# of the single-device form


def test_objects_without_along_beam_are_refused_and_listed_ones_are_built(
    tmp_path, g4, monkeypatch
):
    path = _gdml(tmp_path / "board.gdml")
    aluminium = {"Al": {"shape": "box", "size": [3000, 3000, 10], "material": "G4_Al"}}
    implicit = {
        **PCB,
        "objects": aluminium,
        "gdml": {**PCB["gdml"], "file": str(path), "top_volume": "Board"},
    }
    devices = {"Device": _device()}
    with pytest.raises(ValueError, match="without along_beam have no place"):
        layout_of(devices, implicit)

    # the run refuses it before Geant4 is set up
    interaction = ModuleType(f"{_PACKAGE}.interaction")
    setattr(interaction, "GeneralG4Interaction", Mock())
    monkeypatch.setitem(sys.modules, interaction.__name__, interaction)
    deposits = sys.modules["raser.core.deposit.simulate_deposits"]._energy_deposits
    with pytest.raises(ValueError, match="without along_beam have no place"):
        deposits(
            devices,
            {"kind": "decay_source", "par_type": "e-"},
            implicit,
            1,
            None,
            None,
            {},
            "any",
            None,
            None,
            10,
        )
    interaction.GeneralG4Interaction.assert_not_called()

    explicit = {
        **implicit,
        "along_beam": ["source", {"gap": 2000}, "Al", {"slot": "Device"}],
    }
    layout = layout_of(devices, explicit)
    assert [one.name for one in layout.objects] == ["Al"]
    g4.module.GDMLDetectorConstruction(devices, layout, explicit, 2)
    al = g4.placed(object_volume_name("Al"))
    assert al.position == (0.0, 0.0, 2005 * UM)
    assert al.logical.solid.half == (1500 * UM, 1500 * UM, 5 * UM)
    assert g4.placed("Device").position == (0.0, 0.0, 2035 * UM)


@pytest.mark.parametrize("name", ["world", "", "   "])
def test_the_placement_is_not_named_world_or_blank(tmp_path, g4, name):
    path = _gdml(tmp_path / "board.gdml")
    layout, configuration = _configuration(_two(path, placement_name=name))
    with pytest.raises(ValueError, match="gdml.placement_name"):
        g4.module.GDMLDetectorConstruction(DEVICES, layout, configuration, 2)
    assert g4.parser.Read.call_count == 0
    assert [pv.name for pv in g4.placements] == []


@pytest.mark.parametrize("name", ["world", "dut"])
def test_wrapper_world_does_not_use_the_placement_name(tmp_path, g4, name):
    path = _gdml(tmp_path / "board.gdml", world=_WRAPPER)
    layout, configuration = _configuration(_two(path, placement_name=name))
    construction = g4.module.GDMLDetectorConstruction(DEVICES, layout, configuration, 2)
    assert g4.parser.Read.call_count == 1
    assert construction.physical["world"] is g4.gdml_world
    assert g4.placed("dut").logical.limits.step == 2 * UM


def test_a_gdml_volume_named_world_is_still_read(tmp_path, g4):
    path = _gdml(tmp_path / "board.gdml", volumes=("Board", "world"))
    layout, configuration = _configuration(_two(path))
    construction = g4.module.GDMLDetectorConstruction(DEVICES, layout, configuration, 2)
    assert g4.parser.Read.call_count == 1
    assert construction.physical["world"].name == "world"
    assert construction.physical["world"].logical.name == "world"
    # the world RASER builds holds the placement, the slots and the object
    world = construction.logical["world"]
    assert construction.physical["world"] is g4.placements[0]
    assert [pv.name for pv in world.daughters] == ["Board_PV", "ref", "dut", "Al"]
    assert g4.placed("Board_PV").logical.name == "Board"


def _single_world_half(g4, *arguments, **keywords):
    g4.placements.clear()
    construction = g4.module.GDMLDetectorConstruction(*arguments, **keywords)
    pv = g4.placed("Device")
    return pv.position, pv.logical.limits.step, construction.solid["world"].half


def test_both_forms_take_positions_and_keywords(tmp_path, g4):
    path = _gdml(tmp_path / "board.gdml")
    setup = {**PCB, "gdml": {**PCB["gdml"], "file": str(path), "top_volume": "Board"}}
    device = _device()
    single = [
        _single_world_half(g4, device, setup, "Si", 2),
        _single_world_half(
            g4, my_d=device, g4_dic=setup, detector_material="Si", maxStep=2
        ),
        _single_world_half(g4, device, setup, detector_material="Si", maxStep=2),
        _single_world_half(g4, device, g4_dic=setup, detector_material="Si", maxStep=2),
    ]
    assert single == [((0.0, 0.0, 25 * UM), 2 * UM, (2000000 * UM,) * 3)] * 4
    assert _single_world_half(g4, device, setup, "Si")[1] == 0.5 * UM

    devices = {"Device": device}
    layout = layout_of(devices, setup)
    slots = [
        _single_world_half(g4, devices, layout, setup, 2),
        _single_world_half(g4, devices=devices, layout=layout, g4_dic=setup, maxStep=2),
        _single_world_half(g4, devices, layout, g4_dic=setup, maxStep=2),
    ]
    assert slots == single[:3]


@pytest.mark.parametrize(
    "arguments, keywords, message",
    [
        (
            (),
            {"devices": "D", "my_d": "d", "g4_dic": {}, "layout": "L"},
            "not arguments of both",
        ),
        (
            (),
            {"layout": "L", "detector_material": "Si", "g4_dic": {}},
            "not arguments of both",
        ),
        (
            ("d",),
            {"my_d": "d", "g4_dic": {}, "detector_material": "Si"},
            "multiple values",
        ),
        (({},), {"devices": {}, "layout": "L", "g4_dic": {}}, "multiple values"),
        (({}, {}), {"detector_material": "Si"}, "got dict for my_d"),
        (("d",), {"layout": "L", "g4_dic": {}}, "got str for devices"),
        (("d", {}, "Si", 2), {"maxStep": 2}, "multiple values"),
        (("d", {}, "Si"), {"colour": 1}, "unexpected keyword"),
        ((), {}, "missing"),
    ],
)
def test_arguments_of_both_forms_or_twice_are_refused(g4, arguments, keywords, message):
    with pytest.raises(TypeError, match=message):
        g4.module.GDMLDetectorConstruction(*arguments, **keywords)
    assert g4.placements == []


# the names Geant4 gives the volumes it reads: G4GDMLParser.Read strips the
# 0x... suffix of every GDML name


_SUFFIX = re.compile(r"0x[0-9a-fA-F]+$")


def _nested(path: Path, world: str, tree: dict[str, list[str]]) -> Path:
    """A GDML file of the volumes of `tree`, each holding the volumes it
    lists, the volumes they hold written first."""
    written: list[str] = []

    def write(name):
        for child in tree.get(name, ()):
            write(child)
        if name not in written:
            written.append(name)

    write(world)
    body = "".join(
        f'<volume name="{name}">'
        + "".join(
            f'<physvol name="{child}_PV"><volumeref ref="{child}"/></physvol>'
            for child in tree.get(name, ())
        )
        + "</volume>"
        for name in written
    )
    path.write_text(
        f"<gdml><structure>{body}</structure>"
        f'<setup name="Default"><world ref="{world}"/></setup></gdml>'
    )
    return path


def _read_as_geant4(g4):
    """The parser reads the file it is given into logical volumes named as
    Geant4 names them; GetVolume finds them by their GDML name."""

    def read(path, validate):
        root = ET.parse(path).getroot()
        logical = {
            volume.attrib["name"]: Logical(
                "solid", "FR4", _SUFFIX.sub("", volume.attrib["name"])
            )
            for volume in root.iter("volume")
        }
        for volume in root.iter("volume"):
            mother = SimpleNamespace(logical=logical[volume.attrib["name"]])
            for physvol in volume.iter("physvol"):
                child = logical[physvol.findall("volumeref")[0].attrib["ref"]]
                Physical(physvol.get("name"), child, None, Vector(), mother, False)
        world = logical[root.findall("setup/world")[0].attrib["ref"]]
        g4.parser.GetWorldVolume.return_value = Physical(
            world.name, world, None, None, None, False
        )
        g4.parser.GetVolume.side_effect = logical.get

    g4.parser.Read.side_effect = read


def _board(mode: str, tree: dict[str, list[str]], top: str = "Board"):
    """The file of `tree` with `top` in the world: the wrapper world, or the
    volume Outer around it, `top` placed (placement mode)."""
    world = _WRAPPER if mode == "wrapper-world" else "Outer"
    return world, {world: [top], **tree}


@pytest.mark.parametrize("mode", ["placement", "wrapper-world"])
@pytest.mark.parametrize(
    "tree, clash",
    [
        ({"Board": ["ref0x71aa"]}, "ref"),
        ({"Board": ["Al0x71aa"]}, object_volume_name("Al")),
        ({"Board": ["Mid"], "Mid": ["Deep"], "Deep": ["dut0x1F"]}, "dut"),
    ],
)
def test_a_volume_geant4_names_as_a_slot_or_object_is_refused(
    tmp_path, g4, mode, tree, clash
):
    world, tree = _board(mode, tree)
    path = _nested(tmp_path / "board.gdml", world, tree)
    _read_as_geant4(g4)
    layout, configuration = _configuration(_two(path))
    with pytest.raises(
        ValueError, match=rf"once Geant4 has read it, the volumes \['{clash}'\]"
    ):
        g4.module.GDMLDetectorConstruction(DEVICES, layout, configuration, 2)
    assert g4.parser.Read.call_count == 1
    # nothing placed in the world RASER builds, the imported world not taken
    assert [pv.name for pv in g4.placements] == (
        ["world"] if mode == "placement" else []
    )


@pytest.mark.parametrize("mode", ["placement", "wrapper-world"])
@pytest.mark.parametrize(
    "tree, read",
    [
        ({"Board": ["Device"]}, 0),
        ({"Board": ["Device0x71aa"]}, 1),
        ({"Board": ["Mid"], "Mid": ["Device0x2a"]}, 1),
    ],
)
@pytest.mark.parametrize("form", ["slots", "single device"])
def test_a_volume_named_device_is_refused_without_along_beam(
    tmp_path, g4, mode, tree, read, form
):
    world, tree = _board(mode, tree)
    path = _nested(tmp_path / "board.gdml", world, tree)
    _read_as_geant4(g4)
    setup = {
        **PCB,
        "gdml": {**PCB["gdml"], "file": str(path), "top_volume": "Board"},
    }
    device = _device()
    with pytest.raises(ValueError, match=r"\['Device'\]"):
        if form == "slots":
            layout = layout_of({"Device": device}, setup)
            g4.module.GDMLDetectorConstruction({"Device": device}, layout, setup, 2)
        else:
            g4.module.GDMLDetectorConstruction(device, setup, "Si", 2)
    assert g4.parser.Read.call_count == read
    assert "Device" not in [pv.name for pv in g4.placements]


@pytest.mark.parametrize(
    "tree, top",
    [
        ({"Board": ["world0x71aa"]}, "Board"),
        ({"Board": ["Mid"], "Mid": ["world"]}, "Board"),
        ({}, "world0x71aa"),
        ({}, "world"),
    ],
)
def test_the_placed_volumes_are_not_named_world(tmp_path, g4, tree, top):
    world, tree = _board("placement", tree, top)
    path = _nested(tmp_path / "board.gdml", world, tree)
    _read_as_geant4(g4)
    layout, configuration = _configuration(_two(path, top_volume=top))
    with pytest.raises(ValueError, match=r"\['world'\]"):
        g4.module.GDMLDetectorConstruction(DEVICES, layout, configuration, 2)
    assert [pv.name for pv in g4.placements] == ["world"]


def test_an_unplaced_gdml_world_named_world_is_read_as_geant4_names_it(tmp_path, g4):
    path = _nested(
        tmp_path / "board.gdml", "world", {"world": ["Board"], "Board": ["Insert"]}
    )
    _read_as_geant4(g4)
    layout, configuration = _configuration(_two(path))
    construction = g4.module.GDMLDetectorConstruction(DEVICES, layout, configuration, 2)
    assert construction.physical["world"] is g4.placements[0]
    assert [pv.name for pv in construction.logical["world"].daughters] == [
        "Board_PV",
        "ref",
        "dut",
        "Al",
    ]


@pytest.mark.parametrize("mode", ["placement", "wrapper-world"])
def test_volumes_named_with_a_suffix_that_clash_with_nothing_are_built(
    tmp_path, g4, mode
):
    world, tree = _board(mode, {"Board0x71aa": ["Insert0x71aa"]}, top="Board0x71aa")
    path = _nested(tmp_path / "board.gdml", world, tree)
    _read_as_geant4(g4)
    setup = _two(path, top_volume="Board0x71aa")
    setup["visualization"] = {
        "imported_colour_rgba": [0, 1, 0, 1],
        "device_colour_rgba": [1, 0, 0, 0.5],
    }
    layout, configuration = _configuration(setup)
    construction = g4.module.GDMLDetectorConstruction(DEVICES, layout, configuration, 2)
    logical = construction.logical

    if mode == "placement":
        board = g4.placed("Board_PV").logical
    else:
        (board,) = [
            pv.logical
            for pv in construction.logical["world"].daughters
            if pv.logical.GetName() == "Board"
        ]
    (insert,) = [pv.logical for pv in board.daughters]
    assert (board.GetName(), insert.GetName()) == ("Board", "Insert")
    assert board.vis.colour == insert.vis.colour == (0.0, 1.0, 0.0, 1.0)
    for name in ("ref", "dut"):
        assert logical[name].vis.colour == (1.0, 0.0, 0.0, 0.5)
        assert logical[name].limits.step == 2 * UM
    assert logical[object_volume_name("Al")].vis.colour == (0.15, 0.45, 0.75)


# cppyy makes a new proxy for each pointer a call returns; a proxy no longer
# referenced is freed and its id comes back for the next one


class _Proxy:
    """A logical volume of `tree` as cppyy hands it out: made anew on each
    GetDaughter(i).GetLogicalVolume(), named as Geant4 names it."""

    def __init__(self, tree, name):
        self.tree, self.name = tree, name
        self.daughters: list = []  # the volumes RASER places in it

    def GetName(self):
        return _SUFFIX.sub("", self.name)

    def GetNoDaughters(self):
        return len(self.tree.get(self.name, ()))

    def GetDaughter(self, i):
        child = self.tree[self.name][i]
        return SimpleNamespace(GetLogicalVolume=lambda: _Proxy(self.tree, child))

    def GetSolid(self):
        return "solid"

    def SetVisAttributes(self, vis):
        self.vis = vis


def _chain(depth: int, leaf: str) -> dict[str, list[str]]:
    """Board, then `depth` volumes each in the one before, then `leaf`."""
    names = ["Board", *(f"L{i}" for i in range(depth)), leaf]
    return {mother: [child] for mother, child in zip(names, names[1:])}


def _read_as_proxies(g4, mode: str, tree: dict[str, list[str]]):
    """The parser gives proxies of `tree`: Board in the wrapper world, or
    Board itself as the volume asked for (placement mode)."""
    if mode == "wrapper-world":
        tree = {_WRAPPER: ["Board"], **tree}
        world = _Proxy(tree, _WRAPPER)
        g4.parser.GetWorldVolume.return_value = Physical(
            _WRAPPER, world, None, None, None, False
        )
    else:
        g4.parser.GetVolume.side_effect = lambda name: _Proxy(tree, name)


@pytest.mark.parametrize("mode", ["placement", "wrapper-world"])
@pytest.mark.parametrize("depth", [3, 8, 40])
def test_a_deep_volume_named_as_a_slot_is_refused_through_new_proxies(
    tmp_path, g4, mode, depth
):
    path = _gdml(
        tmp_path / "board.gdml", world=_WRAPPER if mode == "wrapper-world" else "Board"
    )
    _read_as_proxies(g4, mode, _chain(depth, "ref0x71aa"))
    layout, configuration = _configuration(_two(path))
    for _ in range(5):
        with pytest.raises(ValueError, match=r"the volumes \['ref'\]"):
            g4.module.GDMLDetectorConstruction(DEVICES, layout, configuration, 2)
    assert [pv.name for pv in g4.placements] == (
        ["world"] * 5 if mode == "placement" else []
    )


@pytest.mark.parametrize("mode", ["placement", "wrapper-world"])
def test_a_deep_chain_that_clashes_with_nothing_is_built(tmp_path, g4, mode):
    path = _gdml(
        tmp_path / "board.gdml", world=_WRAPPER if mode == "wrapper-world" else "Board"
    )
    tree = _chain(40, "Insert0x71aa")
    _read_as_proxies(g4, mode, tree)
    assert g4.module._logical_names(_Proxy(tree, "Board")) == [
        "Board",
        *(f"L{i}" for i in range(40)),
        "Insert",
    ]
    layout, configuration = _configuration(_two(path))
    construction = g4.module.GDMLDetectorConstruction(DEVICES, layout, configuration, 2)
    for name in ("ref", "dut"):
        assert g4.placed(name).logical.limits.step == 2 * UM
    if mode == "placement":
        assert g4.placed("Board_PV").logical.GetName() == "Board"
    else:
        assert construction.physical["world"] is g4.parser.GetWorldVolume.return_value


def test_a_shared_volume_is_named_once_and_its_daughters_still_seen(g4):
    shared = Logical("solid", "FR4", "Shared")
    Physical(
        "ref_PV",
        Logical("solid", "FR4", "ref"),
        None,
        Vector(),
        SimpleNamespace(logical=shared),
        False,
    )
    board = Logical("solid", "FR4", "Board")
    for name in ("A", "B"):
        mother = Logical("solid", "FR4", name)
        Physical(
            f"{name}_PV", mother, None, Vector(), SimpleNamespace(logical=board), False
        )
        Physical(
            "Shared_PV", shared, None, Vector(), SimpleNamespace(logical=mother), False
        )
    names = g4.module._logical_names(board)
    assert sorted(names) == ["A", "B", "Board", "Shared", "ref"]
    # the same through proxies made anew: the shared volume may be met twice
    tree = {"Board": ["A", "B"], "A": ["Shared"], "B": ["Shared"], "Shared": ["ref0x1"]}
    assert set(g4.module._logical_names(_Proxy(tree, "Board"))) == {
        "Board",
        "A",
        "B",
        "Shared",
        "ref",
    }


class _Odd:
    """A volume whose count of daughters is `count`, with one daughter ref."""

    def __init__(self, count, name="Board"):
        self.count, self.name = count, name

    def GetName(self):
        return self.name

    def GetNoDaughters(self):
        return self.count

    def GetDaughter(self, i):
        assert i == 0
        return SimpleNamespace(GetLogicalVolume=lambda: _Odd(0, "ref"))


@pytest.mark.parametrize(
    "volume, error",
    [
        (SimpleNamespace(GetNoDaughters=lambda: 0), AttributeError),
        (_Odd(True), TypeError),
        (_Odd(1.0), TypeError),
        (_Odd("1"), TypeError),
        (_Odd(Mock()), TypeError),
    ],
)
def test_a_volume_without_a_name_or_an_integer_count_is_an_error(g4, volume, error):
    with pytest.raises(error):
        g4.module._logical_names(volume)


def test_an_integer_count_of_numpy_is_followed(g4):
    assert g4.module._logical_names(_Odd(np.int64(1))) == ["Board", "ref"]

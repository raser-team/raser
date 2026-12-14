import subprocess
import sys

from raser.supports.components import load_component, read_g4setup
from raser.core.deposit.along_beam import (
    check_materials,
    check_objects,
    ellipsoid_path_lengths,
)
from raser.core.deposit.simulate_deposits import (
    g4_configuration,
    layout_of,
    world_half_side,
)
from raser.core.device.build_device import Detector


def test_head_phantom_loads_without_geant4() -> None:
    subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys\n"
            "sys.modules['g4ppyy'] = None\n"
            "sys.modules['raser.core.deposit.geant4.g4ppyy_runtime'] = None\n"
            "from raser.supports.components import read_g4setup\n"
            "assert read_g4setup('head_phantom')['world'] == 'G4_Galactic'\n",
        ],
        check=True,
    )


def test_head_phantom_component_layout_and_beams() -> None:
    setup = read_g4setup("head_phantom")
    tracker = Detector("pCT_tracker")
    _, protons = load_component("source", "beam/proton_field")
    _, electrons = load_component("source", "beam/electron_5GeV_spread")

    assert tracker.material == "Si" and tracker.is_pixel
    assert (tracker.l_x, tracker.l_y, tracker.l_z) == (88008, 349980, 400)
    assert (tracker.x_ele_num, tracker.y_ele_num) == (386, 1535)
    assert (tracker.p_x, tracker.p_y) == (228, 228)
    assert tracker.l_x - tracker.x_ele_num * tracker.p_x == 0
    assert tracker.l_y - tracker.y_ele_num * tracker.p_y == 0

    check_materials(setup)
    check_objects(setup)
    assert setup["materials"] == {
        "skull_water": {"density": 1.80, "nist": "G4_WATER"},
        "brain_water": {"density": 1.05, "nist": "G4_WATER"},
    }
    head = setup["objects"]["head"]
    assert head["shells"] == [
        {"semi_axes": [120000, 125000, 96000], "material": "skull_water"},
        {"semi_axes": [114000, 119000, 90000], "material": "brain_water"},
    ]
    assert ellipsoid_path_lengths(head, 0, 0).tolist() == [12000.0, 180000.0]

    tracker_slots = ("front1", "front2", "front3", "rear1", "rear2", "rear3")
    devices = {name: tracker for name in tracker_slots}
    devices["calorimeter"] = Detector("TAICHU3")
    layout = layout_of(devices, setup)
    assert tuple(slot.name for slot in layout.slots) == (*tracker_slots, "calorimeter")
    assert tuple(slot.z for slot in layout.slots) == (
        5000000,
        5050000,
        5100000,
        5332400,
        5382400,
        5432400,
        5452800,
    )
    (placed_head,) = layout.objects
    assert (placed_head.name, placed_head.z, placed_head.thickness) == (
        "head",
        5120400,
        192000,
    )
    assert world_half_side(layout, setup) == 8179230

    assert setup["source"] == {"name": "beam/proton_field"}
    assert (protons["kind"], protons["par_type"], protons["par_energy"]) == (
        "beam",
        "proton",
        200.0,
    )
    assert (protons["par_randx"], protons["par_randy"]) == (40498, 161049)
    beam = g4_configuration(
        protons,
        setup,
        layout,
        events=None,
        windows={},
        require="",
        coincidence_window_ns=None,
        generated=1, generated_limit=10_000_000,
    )
    assert beam["par_in"] == [0.0, 0.0, 0.0]
    assert beam["par_out"] == [0.0, 0.0, 5000000.0]
    rear_exit = layout.slot("rear3").active_z[1]
    scale = rear_exit / beam["par_out"][2]
    assert scale * beam["par_randx"] <= tracker.l_x / 2
    assert scale * beam["par_randy"] <= tracker.l_y / 2

    assert (electrons["kind"], electrons["par_type"], electrons["par_energy"]) == (
        "beam",
        "e-",
        5000,
    )
    assert electrons["par_randx"] == electrons["par_randy"] == 390

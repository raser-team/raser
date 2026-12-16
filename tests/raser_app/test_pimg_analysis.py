"""The WEPL map of the pure-reference pimg app, from deposits and cluster
tables written as its jobs leave them.

Each proton is given an E_in, an E_out and a straight track: E_in = 200 MeV
minus the deposits of front1 to front3, E_out = the deposits of rear1 to
rear3 and the calorimeter, and the clusters of the six layers lie on the
track. The setup is a small stand-in for head_phantom: six pixel layers, a
"head" object between them and a calorimeter behind.
"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path

import h5py
import numpy as np
import pytest
from scipy.optimize import brentq

from raser.core.analysis.wepl import ENERGY_MAX
from raser.core.analysis.wepl import ENERGY_MIN
from raser.core.analysis.wepl import wepl
from raser.core.deposit.along_beam import PlacedObject
from raser.core.deposit.along_beam import ellipsoid_path_lengths
from raser.core.deposit.along_beam import parse_along_beam
from raser.core.deposit.deposits import Deposits
from raser.core.deposit.deposits import EventDeposits
from raser.core.deposit.deposits import write_deposits
from raser.core.device import build_device as bdv
from raser.core.reconstruction.event_table import EventTable
from raser.core.reconstruction.event_table import write_event_table
from raser.lifecycle import nodes
from raser.lifecycle import workflow
from raser.lifecycle.experiment import REFERENCE
from raser.stages import chain as chain_stage
from raser_app.pimg import CALORIMETER
from raser_app.pimg import POSITIONS
from raser_app.pimg import SLOTS
from raser_app.pimg import Pimg
from raser_app.pimg import proton_beam_energy
from raser_app.pimg import validate_require
import raser_app.pimg.analysis as analysis

BEAM_MEV = 200.0
BIN_MM = 2.0
REAR = (1.0, 1.5, 2.0)  # deposits of rear1 to rear3 [MeV]

TRACKER = {
    "det_name": "pimg_test_tracker",
    "det_model": "pixel",
    "electrodes": "pixel",
    "material": "Si",
    "l_x": 40000,
    "l_y": 40000,
    "l_z": 300,
    "p_x": 100.0,
    "p_y": 100.0,
    "x_ele_num": 400,
    "y_ele_num": 400,
    "doping": {"Acceptors": "1e12", "Donors": "0"},
    "bias": {"electrode": "top", "voltage": -200},
    "temperature": 300.0,
    "default_dimension": 3,
    "read_out_contact": [{"x_span": 1, "y_span": 1, "name": "top"}],
}
CALORIMETER_DEVICE = {
    "det_name": "pimg_test_calorimeter",
    "det_model": "pad",
    "electrodes": "pad",
    "material": "G4_POLYSTYRENE",
    "l_x": 50000,
    "l_y": 50000,
    "l_z": 100000,
    "direct_edep": True,
}
# The head: a water tube 100 mm long; its centre is 50 mm behind its front face.
G4SETUP = {
    "name": "pimg_test_setup",
    "geant4_model": "device",
    "objects": {
        "head": {
            "shape": "tube",
            "outer_radius": 15000,
            "length": 100000,
            "material": "G4_WATER",
        }
    },
    "along_beam": [
        "source",
        {"gap": 10000},
        {"slot": "front1"},
        {"gap": 49700},
        {"slot": "front2"},
        {"gap": 49700},
        {"slot": "front3"},
        {"gap": 20000},
        {"object": "head"},
        {"gap": 20000},
        {"slot": "rear1"},
        {"gap": 49700},
        {"slot": "rear2"},
        {"gap": 49700},
        {"slot": "rear3"},
        {"gap": 20000},
        {"slot": "calorimeter"},
    ],
    "world": "G4_Galactic",
}
SOURCE = {
    "name": "proton_test",
    "kind": "beam",
    "par_type": "proton",
    "par_energy": BEAM_MEV,
}


def _components() -> dict:
    return {
        "tracker": {"device": copy.deepcopy(TRACKER)},
        "calorimeter": {"device": copy.deepcopy(CALORIMETER_DEVICE)},
        "g4setup": copy.deepcopy(G4SETUP),
        "source": copy.deepcopy(SOURCE),
    }


def _layout(components):
    devices = analysis.devices_of(components, "node.json")
    return parse_along_beam(components["g4setup"], devices)


def _head_z(components) -> float:
    head = next(item for item in _layout(components).objects if item.name == "head")
    return head.z + head.thickness / 2.0


def _e_out_for(e_in: float, target_mm: float) -> float:
    """The E_out [MeV] after `target_mm` of water from E_in, by inverting wepl."""
    return brentq(
        lambda e_out: float(wepl(e_in, e_out)) - target_mm, ENERGY_MIN, e_in, xtol=1e-12
    )


class Point:
    """An experiment folder and the jobs of its one point, as lifecycle
    hands a job out: the experiment folder and the node of each slice."""

    def __init__(self, root: Path):
        self.root = root
        self.root.mkdir(parents=True)
        self.components = _components()
        self.jobs: list[tuple[Path, dict]] = []

    def add_job(self, protons, missing=(), tables=True, rear_shift_um=0.0) -> None:
        """A job of `protons`, each (event, E_in, E_out) or (event, E_in,
        E_out, (x0, y0, kx, ky)): a straight track through (x0, y0) [mm] at
        the z of the head centre with slopes kx, ky; on the beam axis when
        not given. `missing` slots get no deposit; without `tables` the job
        leaves no reconstruction file, as a job that recorded no event;
        `rear_shift_um` moves the clusters of rear1 to rear3 along local x."""
        index = len(self.jobs)
        deposit = f"deposit{index}"
        chain = {"deposit": deposit}
        folder = self.root / "nodes" / "deposit" / deposit
        folder.mkdir(parents=True)
        (folder / "node.json").write_text(
            json.dumps({"inputs": {"components": self.components}}) + "\n"
        )
        records = []
        for proton in protons:
            event, e_in, e_out = proton[:3]
            front = (BEAM_MEV - e_in) / 3.0
            energies = (front, front, front, *REAR, e_out - sum(REAR))
            detector = [
                (slot, e) for slot, e in zip(SLOTS, energies) if slot not in missing
            ]
            n = len(detector)
            records.append(
                EventDeposits(
                    int(event),
                    [slot for slot, _ in detector],
                    [0.0] * n,
                    [0.0] * n,
                    [0.0] * n,
                    [0.0] * n,
                    [e for _, e in detector],
                    [1.0] * n,
                )
            )
        write_deposits(
            str(folder / "deposit.h5"), Deposits(len(protons), {}, "all", None, records)
        )
        layout = _layout(self.components)
        head_z = _head_z(self.components)
        for position in POSITIONS:
            node = f"layer{index}_{position}"
            chain[f"reconstruction.{position}"] = node
            if not tables:
                continue
            placed = layout.slot(position)
            z = sum(placed.active_z) / 2.0
            local = []
            for proton in protons:
                x0, y0, kx, ky = proton[3] if len(proton) > 3 else (0.0, 0.0, 0.0, 0.0)
                gx = x0 * 1000.0 + kx * (z - head_z)
                gy = y0 * 1000.0 + ky * (z - head_z)
                lx, ly = placed.to_device(gx, gy, z)[:2]
                shift = rear_shift_um if position.startswith("rear") else 0.0
                local.append((lx + shift, ly))
            n = len(protons)
            place = self.root / "nodes" / "reconstruction" / node
            place.mkdir(parents=True)
            write_event_table(
                str(place / f"reconstruction.{position}.h5"),
                EventTable(
                    ["top"],
                    0.0,
                    0.0,
                    (),
                    ["rising"],
                    {
                        "event": np.array([p[0] for p in protons], dtype="int64"),
                        "selected": np.ones(n, dtype=bool),
                        "clusters": np.ones(n, dtype="int64"),
                        "cluster_x": np.array([xy[0] for xy in local], dtype="float64"),
                        "cluster_y": np.array([xy[1] for xy in local], dtype="float64"),
                    },
                    hits="deposit",
                ),
            )
        self.jobs.append((self.root, chain))


def _events(folder: Path) -> dict:
    with h5py.File(folder / "events.h5", "r") as file:
        return {name: file[name][()] for name in file}


def _result(folder: Path) -> dict:
    return json.loads((folder / "result.json").read_text())["wepl"]


@pytest.fixture
def point(tmp_path) -> Point:
    return Point(tmp_path / "experiment")


# Deliberate mistake that turns this red: take E_in as the beam energy, not
# minus the front deposits.
def test_wepl_of_each_proton_is_the_water_it_crossed(point, tmp_path) -> None:
    # Three regions as concentric rings: 0, 100 and 180 mm of water.
    rings = ((0.0, 180.0), (6.0, 100.0), (12.0, 0.0))
    protons = []
    for event, (radius, water_mm) in enumerate(rings):
        e_in = 197.0
        protons.append(
            (event, e_in, _e_out_for(e_in, water_mm), (radius, 0.0, 0.0, 0.0))
        )
    point.add_job(protons)
    folder = tmp_path / "out"
    analysis.write_point(point.jobs, point.components, BIN_MM, 0, folder)

    events = _events(folder)
    assert events["wepl_mm"] == pytest.approx([180.0, 100.0, 0.0], rel=1e-9, abs=1e-6)
    assert events["e_in"] == pytest.approx([197.0] * 3, rel=1e-12)
    assert _result(folder)["center_mm"] == pytest.approx(180.0, rel=1e-9)


# Deliberate mistake that turns this red: leave a calorimeter or rear layer
# out of E_out.
def test_e_out_is_the_sum_of_rear_layers_and_calorimeter(point, tmp_path) -> None:
    point.add_job([(1, 194.0, 78.0)])
    folder = tmp_path / "out"
    analysis.write_point(point.jobs, point.components, BIN_MM, 0, folder)
    events = _events(folder)
    assert events["e_out"][0] == pytest.approx(78.0, rel=1e-12)
    assert events["delta_e"][0] == pytest.approx(194.0 - 78.0, rel=1e-12)


# Deliberate mistake that turns this red: extrapolate to the front face of the
# head instead of its centre, or forget the um -> mm conversion.
def test_track_is_extrapolated_to_the_head_centre(point, tmp_path) -> None:
    x0, y0, kx, ky = 6.3, -9.1, 0.05, -0.03
    point.add_job([(1, 194.0, 78.0, (x0, y0, kx, ky))])
    folder = tmp_path / "out"
    analysis.write_point(point.jobs, point.components, BIN_MM, 0, folder)
    events = _events(folder)
    assert events["x_mm"][0] == pytest.approx(x0, abs=1e-9)
    assert events["y_mm"][0] == pytest.approx(y0, abs=1e-9)


# Deliberate mistake that turns this red: floor(x / bin) in place of rounding
# to the nearest bin centre.
def test_bins_are_centred_on_multiples_of_the_bin_width(point, tmp_path) -> None:
    # 0.9 mm is in bin 0 (centre 0, edges +-1 mm); 1.1 mm in bin 1.
    assert analysis._bin_indices(
        np.array([0.9, 1.1, -0.9, -1.1]), BIN_MM, "x"
    ).tolist() == [
        0,
        1,
        0,
        -1,
    ]
    e_centre = _e_out_for(194.0, 150.0)
    e_side = _e_out_for(194.0, 50.0)
    point.add_job(
        [
            (1, 194.0, e_centre, (0.9, 0.0, 0.0, 0.0)),
            (2, 194.0, e_centre, (-0.9, 0.5, 0.0, 0.0)),
            (3, 194.0, e_side, (1.1, 0.0, 0.0, 0.0)),
        ]
    )
    folder = tmp_path / "out"
    analysis.write_point(point.jobs, point.components, BIN_MM, 0, folder)
    result = _result(folder)
    # the centre bin holds only the 150 mm protons
    assert result["center_mm"] == pytest.approx(150.0, rel=1e-9)
    assert result["protons_per_bin"] == {"min": 1, "median": 1.5}


# Deliberate mistake that turns this red: take the MAD per job instead of over
# all jobs of the point.
def test_the_mad_is_taken_over_all_jobs_of_the_point(point, tmp_path) -> None:
    point.add_job([(1, 194.0, 78.0), (2, 194.0, 78.1), (3, 194.0, 77.9)])
    point.add_job([(1, 194.0, 78.0), (2, 194.0, 60.0)])
    folder = tmp_path / "out"
    analysis.write_point(point.jobs, point.components, BIN_MM, 0, folder)

    events = _events(folder)
    assert list(events["job"]) == [0, 0, 0, 1, 1]
    assert list(events["kept"]) == [True, True, True, True, False]
    # the centre: median of the four kept WEPLs
    expected = float(np.median(wepl(194.0, np.array([78.0, 78.1, 77.9, 78.0]))))
    assert _result(folder)["center_mm"] == pytest.approx(expected, rel=1e-12)


# Deliberate mistake that turns this red: let a proton without a WEPL join the
# median and MAD of its bin.
def test_out_of_range_protons_are_counted_apart(point, tmp_path) -> None:
    point.add_job(
        [
            (1, 194.0, 78.0),
            (2, 194.0, 78.2),
            (3, 194.0, 77.8),
            (4, 194.0, 5.0),  # E_out below ENERGY_MIN
            (5, 194.0, 6.0),
            (6, 194.0, 7.0),
            (7, 78.3, 78.4),  # E_out above E_in
        ]
    )
    folder = tmp_path / "out"
    analysis.write_point(point.jobs, point.components, BIN_MM, 0, folder)

    events = _events(folder)
    assert events["kept"][:3].all()
    assert not events["kept"][3:].any()
    assert np.isnan(events["wepl_mm"][3:]).all()
    result = _result(folder)
    assert result["invalid"] == 4
    assert result["protons_per_bin"] == {"min": 3, "median": 3.0}
    expected = float(np.median(wepl(194.0, np.array([78.0, 78.2, 77.8]))))
    assert result["center_mm"] == pytest.approx(expected, rel=1e-12)


# Deliberate mistake that turns this red: drop the rounding allowance, or the
# check that the clamped E_out is at least ENERGY_MIN.
def test_energy_boundaries(point, tmp_path) -> None:
    point.add_job(
        [
            (1, 197.0, 197.0),  # loses nothing: WEPL 0
            (2, 197.0, 197.0 + 1e-12),  # above E_in by rounding: counts as E_in
            (3, 197.0, 197.001),  # above E_in beyond rounding: no WEPL
            (4, ENERGY_MIN - 5e-10, ENERGY_MIN),  # E_in below ENERGY_MIN: no WEPL
            (5, ENERGY_MIN, ENERGY_MIN + 5e-10),  # clamps to ENERGY_MIN: WEPL 0
        ]
    )
    folder = tmp_path / "out"
    analysis.write_point(point.jobs, point.components, BIN_MM, 0, folder)
    w = _events(folder)["wepl_mm"]
    assert w[0] == pytest.approx(0.0, abs=1e-9)
    assert w[1] == pytest.approx(0.0, abs=1e-6)
    assert np.isnan(w[2]) and np.isnan(w[3])
    assert w[4] == pytest.approx(0.0, abs=1e-6)
    assert _result(folder)["invalid"] == 2


# Deliberate mistake that turns this red: check only the lower energy bound,
# so wepl() refuses E_in above ENERGY_MAX and the whole point fails.
def test_an_entrance_energy_above_the_wepl_range_drops_only_that_proton(
    point, tmp_path
) -> None:
    beam = 270.0
    point.components["source"] = {**SOURCE, "par_energy": beam}
    # add_job takes the front deposits as (BEAM_MEV - e_in) / 3: shift e_in so
    # that the beam of 270 MeV minus them is the E_in wanted.
    offset = beam - BEAM_MEV
    point.add_job([(1, 248.0 - offset, 70.0), (2, 260.0 - offset, 70.0)])
    folder = tmp_path / "out"
    analysis.write_point(point.jobs, point.components, BIN_MM, 0, folder)

    events = _events(folder)
    assert events["e_in"] == pytest.approx([248.0, 260.0], rel=1e-12)
    assert events["wepl_mm"][0] == pytest.approx(float(wepl(248.0, 70.0)), rel=1e-12)
    assert np.isnan(events["wepl_mm"][1])
    assert _result(folder)["invalid"] == 1


# Deliberate mistake that turns this red: fit the line through all six layers,
# so moving the rear clusters moves the projected position.
def test_the_position_comes_from_the_front_arm_only(point, tmp_path) -> None:
    point.add_job([(1, 194.0, 78.0, (1.0, 2.0, 0.0, 0.0))], rear_shift_um=2000.0)
    folder = tmp_path / "out"
    analysis.write_point(point.jobs, point.components, BIN_MM, 0, folder)
    events = _events(folder)
    assert events["x_mm"][0] == pytest.approx(1.0, abs=1e-9)
    assert events["y_mm"][0] == pytest.approx(2.0, abs=1e-9)


# Deliberate mistake that turns this red: look the devices up by name in the
# current project instead of building them from the node snapshot.
def test_a_moved_node_is_analysed_without_the_device_files(
    point, tmp_path, monkeypatch
) -> None:
    def no_files(name):
        if not str(name).endswith("node.json"):
            raise FileNotFoundError(f"no device file for {name}")
        return Path(name)

    monkeypatch.setattr(bdv, "device_file", no_files)
    point.add_job([(1, 194.0, 78.0)])
    folder = tmp_path / "out"
    analysis.write_point(point.jobs, point.components, BIN_MM, 0, folder)
    assert _events(folder)["e_out"][0] == pytest.approx(78.0, rel=1e-12)


# Deliberate mistake that turns this red: draw only from the first job with
# selected protons.
def test_track_pictures_are_taken_over_all_jobs(point, tmp_path) -> None:
    point.add_job([(1, 194.0, 78.0)])
    point.add_job([(1, 194.0, 78.0), (2, 194.0, 78.0)])
    folder = tmp_path / "out"
    analysis.write_point(point.jobs, point.components, BIN_MM, 3, folder)
    drawn = sorted(path.name for path in (folder / "plots").glob("track_*.png"))
    assert drawn == ["track_job0_1.png", "track_job1_1.png", "track_job1_2.png"]


def test_projection_maps_carry_titles_and_skull_boundary_legend(
    point, tmp_path, monkeypatch
) -> None:
    point.add_job([(1, 194.0, 78.0)])
    captured = {}
    original = analysis.figures.save

    def capture(figure, folder, name, *suffixes):
        if name in ("wepl", "energy_loss"):
            captured[name] = figure.get_suptitle()
        return original(figure, folder, name, *suffixes)

    monkeypatch.setattr(analysis.figures, "save", capture)
    analysis.write_point(point.jobs, point.components, BIN_MM, 0, tmp_path / "out")

    assert captured["wepl"] == "Proton CT: Water-Equivalent Path Length (WEPL)"
    assert captured["energy_loss"] == "Proton CT: Energy Loss in Head Phantom"

    head = {
        "shape": "ellipsoids",
        "shells": [
            {"semi_axes": [120000, 125000, 96000]},
            {"semi_axes": [114000, 119000, 90000]},
        ],
    }
    legends = {}

    def capture_legend(figure, folder, name, *suffixes):
        legends[name] = [
            text.get_text() for text in figure.axes[0].get_legend().get_texts()
        ]
        return original(figure, folder, name, *suffixes)

    monkeypatch.setattr(analysis.figures, "save", capture_legend)
    analysis.draw_map(
        {(0, 0): 100.0},
        BIN_MM,
        44.0,
        175.0,
        "WEPL [mm]",
        head,
        (0.0, 0.0),
        tmp_path / "out2",
        "wepl",
        title="Proton CT: Water-Equivalent Path Length (WEPL)",
    )
    assert legends == {"wepl": ["Skull boundary"]}


def test_track_pictures_name_front_rear_head_band_and_title(
    point, tmp_path, monkeypatch
) -> None:
    # the second proton goes 16 mm from the axis of the head, a tube of 15 mm
    point.add_job([(1, 194.0, 78.0), (2, 194.0, 78.0, (16.0, 0.0, 0.0, 0.0))])
    calls = []
    original = analysis.draw_track

    def spy(tracks, event, path, **kwargs):
        calls.append((int(event), kwargs))
        return original(tracks, event, path, **kwargs)

    monkeypatch.setattr(analysis, "draw_track", spy)
    analysis.write_point(point.jobs, point.components, BIN_MM, 2, tmp_path / "out")

    assert len(calls) == 2
    (event, kwargs), (outside_event, outside) = calls
    head = next(
        item for item in _layout(point.components).objects if item.name == "head"
    )
    assert event == 1
    assert kwargs["ref_label"] == "Front tracker"
    assert kwargs["dut_label"] == "Rear tracker"
    assert kwargs["fit_label"] == "Incoming track (front fit)"
    low, high, label = kwargs["highlight_z_mm"]
    assert (low, high) == pytest.approx(
        (head.z / 1000.0, (head.z + head.thickness) / 1000.0)
    )
    assert label == "Head phantom on this track"
    assert kwargs["title"] == "pimg event 1: incoming track crosses the head phantom"
    assert outside_event == 2
    assert outside["highlight_z_mm"] is None
    assert (
        outside["title"]
        == "pimg event 2: incoming track passes outside the head phantom"
    )


def test_head_passage_is_the_chord_of_the_line_in_the_outer_surface() -> None:
    skull = {
        "shape": "ellipsoids",
        "shells": [
            {"semi_axes": [120000, 125000, 96000]},
            {"semi_axes": [114000, 119000, 90000]},
        ],
    }
    head = PlacedObject("head", 5120000.0, (0.0, 0.0), 192000.0, (240000.0, 250000.0))
    centre = 5216000.0

    # along z through (x, y): the material lengths of all the shells together
    for x, y in ((0.0, 0.0), (30000.0, -60000.0), (-32700.0, 110000.0)):
        z_in, z_out = analysis.head_passage(skull, head, 0.0, x, 0.0, y)
        assert z_out - z_in == pytest.approx(ellipsoid_path_lengths(skull, x, y).sum())
        assert (z_in + z_out) / 2 == pytest.approx(centre)
    # 135 mm from the axis, above the 125 mm semi-axis: no head on the line
    assert analysis.head_passage(skull, head, 0.0, -32700.0, 0.0, 135000.0) is None

    # a line through the centre with slope 0.5 leaves a tube of 15 mm radius
    # 30 mm from the centre, and a box 10 mm wide along y with slope 0.2 at 25 mm
    tube = {"shape": "tube", "outer_radius": 15000, "length": 100000}
    placed = PlacedObject("head", 0.0, (0.0, 0.0), 100000.0, (30000.0, 30000.0))
    assert analysis.head_passage(
        tube, placed, 0.5, -25000.0, 0.0, 0.0
    ) == pytest.approx((20000.0, 80000.0))
    assert analysis.head_passage(tube, placed, 0.0, 14000.0, 0.0, 0.0) == (
        0.0,
        100000.0,
    )
    assert analysis.head_passage(tube, placed, 0.0, 16000.0, 0.0, 0.0) is None
    box = {"shape": "box", "size": [20000, 10000, 100000]}
    slab = PlacedObject("head", 0.0, (0.0, 0.0), 100000.0, (20000.0, 10000.0))
    assert analysis.head_passage(box, slab, 0.0, 0.0, 0.2, -10000.0) == pytest.approx(
        (25000.0, 75000.0)
    )
    assert analysis.head_passage(box, slab, 0.0, 11000.0, 0.0, 0.0) is None


def test_template_pimg_uses_five_mm_bins_and_five_thousand_events() -> None:
    config = json.loads(
        (
            Path(__file__).parents[2]
            / "src"
            / "raser"
            / "templates"
            / "pimg"
            / "config.json"
        ).read_text()
    )
    assert config["analysis"]["wepl_bin"] == 5.0
    assert config["deposit"]["events_per_job"] == 5000


# Deliberate mistake that turns this red: take the histogram range from every
# finite E_out, so two extreme invalid values overflow its width.
def test_the_residual_histogram_skips_energies_outside_the_wepl_range(
    tmp_path,
) -> None:
    e_out = np.array([-1e308, 1e308, 70.0, 71.0, 72.0])
    kept = np.array([False, False, True, True, False])
    with np.errstate(all="raise"):
        analysis.draw_residual(e_out, kept, tmp_path)
    assert (tmp_path / "residual_energy.png").is_file()


def test_jobs_without_events_give_an_empty_map(point, tmp_path) -> None:
    point.add_job([], tables=False)  # recorded no event: no reconstruction file
    point.add_job([])  # tables without rows
    folder = tmp_path / "out"
    analysis.write_point(point.jobs, point.components, BIN_MM, 0, folder)
    assert len(_events(folder)["event"]) == 0
    assert _result(folder) == {
        "center_mm": None,
        "invalid": 0,
        "protons_per_bin": {"min": 0, "median": 0.0},
    }
    assert (folder / "plots" / "wepl.png").is_file()


def test_a_job_without_a_table_for_some_layers_is_refused(point, tmp_path) -> None:
    point.add_job([(1, 194.0, 78.0)])
    _, chain = point.jobs[0]
    (
        point.root
        / "nodes"
        / "reconstruction"
        / chain["reconstruction.rear2"]
        / "reconstruction.rear2.h5"
    ).unlink()
    with pytest.raises(FileNotFoundError, match="reconstruction.rear2"):
        analysis.write_point(point.jobs, point.components, BIN_MM, 0, tmp_path / "out")


def test_an_event_missing_a_slot_deposit_is_refused(point, tmp_path) -> None:
    point.add_job([(1, 194.0, 78.0)], missing=("rear2",))
    with pytest.raises(ValueError, match="event 1.*rear2"):
        analysis.write_point(point.jobs, point.components, BIN_MM, 0, tmp_path / "out")


def _generation(root, view=False):
    """The generation of the views of a run of the experiment `root`, made
    the first time; with `view`, its folder."""
    pointer = root / ".views" / ".seed_1"
    if not pointer.is_symlink():
        with workflow.views_lock(root):
            workflow._new_generation(root, "seed_1")
    return root / ".views" / os.readlink(pointer) if view else os.readlink(pointer)


def test_collect_writes_one_node_for_the_jobs_of_a_point(point, monkeypatch) -> None:
    point.add_job([(1, 194.0, 78.0), (2, 194.0, 78.0)])
    point.add_job([(1, 194.0, 78.0)])
    config = {"workflow": "pimg", "analysis": {"wepl_bin": BIN_MM, "plots": 1}}
    (point.root / "config.json").write_text(json.dumps(config) + "\n")
    monkeypatch.setattr(
        analysis, "complete_points", lambda root, generation: ["default"]
    )
    monkeypatch.setattr(
        analysis,
        "jobs_of_points",
        lambda root, generation: [("default", {}, point.jobs, [])],
    )

    analysis.collect(point.root, _generation(point.root))

    view = _generation(point.root, view=True) / "analysis"
    assert view.is_symlink()
    assert view.resolve().parent == (point.root / "nodes" / "analysis").resolve()
    events = _events(view)
    assert list(events["job"]) == [0, 0, 1]
    assert list(events["event"]) == [1, 2, 1]
    assert (view / "plots" / "track_job0_1.png").is_file()

    # another bin width is another node
    config = {"workflow": "pimg", "analysis": {"wepl_bin": 4.0, "plots": 1}}
    (point.root / "config.json").write_text(json.dumps(config) + "\n")
    analysis.collect(point.root, _generation(point.root))
    made = [
        n
        for n in (point.root / "nodes" / "analysis").iterdir()
        if not n.name.startswith(".")
    ]
    assert len(made) == 2


def _publishable(root: Path, jobs: list[tuple[Path, dict]], config: dict) -> str:
    """A generation of `root` whose table lists the point default with the
    finished nodes of `jobs`, as a run of the chain leaves it before analysis."""
    (root / "config.json").write_text(json.dumps(config) + "\n")
    for _, chain in jobs:
        for piece, node in chain.items():
            place = root / "nodes" / piece.split(".")[0] / node
            place.mkdir(parents=True, exist_ok=True)
            record = place / "node.json"
            written = json.loads(record.read_text()) if record.is_file() else {}
            record.write_text(json.dumps({**written, "state": "done"}) + "\n")
    pieces = sorted({piece for _, chain in jobs for piece in chain})
    rows = {"default": {"values": {}, "nodes": {piece: [chain[piece] for _, chain in jobs] for piece in pieces}}}
    generation = _generation(root)
    table = workflow._table_node(root, rows) / "points.json"
    assert workflow.show(root, generation, [(("points.json",), table)])
    return generation


def test_collect_publishes_the_generation_once_its_point_is_analysed(point, monkeypatch) -> None:
    point.add_job([(1, 194.0, 78.0), (2, 194.0, 78.0)])
    config = json.loads((Path(__file__).parents[2] / "src" / "raser" / "templates" / "pimg" / "config.json").read_text())
    config["analysis"] = {"wepl_bin": BIN_MM, "plots": 0}
    monkeypatch.setitem(workflow.WORKFLOWS, "pimg", Pimg.workflow())
    generation = _publishable(point.root, point.jobs, config)
    monkeypatch.setattr(
        analysis,
        "jobs_of_points",
        lambda root, generation: [("default", {}, point.jobs, [])],
    )
    assert workflow.complete_points(point.root, generation) == ["default"]
    assert not (point.root / ".views" / "current").is_symlink()

    analysis.collect(point.root, generation)

    latest = point.root / ".views" / "current"
    assert os.readlink(latest) == generation
    assert (point.root / "points.json").resolve() == (latest / "points.json").resolve()
    assert (latest / "analysis").resolve().parent == (
        point.root / "nodes" / "analysis"
    ).resolve()
    assert (point.root / "analysis" / "result.json").is_file()
    assert not (
        point.root / "analysis" / "points.json"
    ).exists()  # no cross-point summary


@pytest.mark.parametrize(
    ("section", "match"),
    [
        ({"plots": 0}, "wepl_bin is not set"),
        ({"wepl_bin": 0.0, "plots": 0}, "positive finite"),
        ({"wepl_bin": float("inf"), "plots": 0}, "positive finite"),
        ({"wepl_bin": True, "plots": 0}, "positive finite"),
        ({"wepl_bin": 2.0}, "plots is not set"),
        ({"wepl_bin": 2.0, "plots": -1}, "non-negative"),
        ({"wepl_bin": 2.0, "plots": 1.5}, "non-negative"),
    ],
)
def test_settings_are_refused_when_not_a_bin_width_or_count(
    tmp_path, section, match
) -> None:
    (tmp_path / "config.json").write_text(json.dumps({"analysis": section}))
    with pytest.raises(ValueError, match=match):
        analysis.settings_of(tmp_path)


def test_map_budget_and_bin_overflow_are_refused(tmp_path) -> None:
    medians = {(-40000, -160000): 100.0, (40000, 160000): 110.0}
    with pytest.raises(ValueError, match=r"\(320001, 80001\).*analysis\.wepl_bin"):
        analysis.draw_map(
            medians,
            0.001,
            44.0,
            175.0,
            "WEPL [mm]",
            None,
            (0.0, 0.0),
            str(tmp_path),
            "wepl",
        )
    with pytest.raises(ValueError, match="overflow safe integer range"):
        analysis._bin_indices(np.array([100.0]), 1e-20, "x")


@pytest.mark.parametrize(
    "require",
    [
        "all",
        "calorimeter AND rear3 AND (front1 AND front2) AND (front3 AND rear1 AND rear2)",
    ],
)
def test_require_taking_all_seven_slots_is_accepted(require) -> None:
    validate_require(require)


# Deliberate mistake that turns this red: test only the expression with every
# slot hit, not each slot missing in turn.
@pytest.mark.parametrize(
    "require",
    [
        "any",
        "front1 AND front2 AND front3 AND rear1 AND rear2 AND rear3 OR calorimeter",
        "front1 AND front2 AND front3 AND rear1 AND rear2 AND rear3 AND (calorimeter OR rear3)",
        "front1 AND front2 AND front3 AND rear1 AND rear2 AND rear3",
        "",
        None,
    ],
)
def test_require_allowing_a_missing_slot_is_refused(require) -> None:
    with pytest.raises(ValueError):
        validate_require(require)


def test_the_build_refuses_such_a_require_before_jobs_start() -> None:
    built = Pimg.build()
    assert built.reslice is not None
    good = {"reconstruction.hits": "deposit", "deposit.require": "all"}
    assert [piece.name for piece in built.reslice(good)][0] == "deposit"
    with pytest.raises(ValueError, match="does not require all seven"):
        built.reslice(
            {
                **good,
                "deposit.require": "front1 AND front2 AND front3 AND rear1 AND rear2 AND rear3 OR calorimeter",
            }
        )


def test_pimg_declares_seven_reference_slots() -> None:
    assert issubclass(Pimg, chain_stage.Chain)
    assert Pimg.application is True
    assert Pimg.devices["tracker"].role == REFERENCE
    assert Pimg.devices["tracker"].positions == POSITIONS
    assert Pimg.devices[CALORIMETER].role == REFERENCE
    assert SLOTS == (*POSITIONS, CALORIMETER)


BEAM = {"kind": "beam"}


@pytest.mark.parametrize(
    "source",
    [
        {**BEAM, "par_type": "proton", "par_energy": 200.0},
        {**BEAM, "par_type": ["proton"], "par_energy": [200.0]},
        {**BEAM, "par_type": "proton", "par_energy": 200},
        {**BEAM, "particles": [{"par_type": "proton", "par_energy": 200.0}]},
    ],
)
def test_a_single_proton_beam_gives_its_energy(source) -> None:
    assert proton_beam_energy(source) == 200.0


# Deliberate mistake that turns this red: drop the kind check, or let
# float(10**400) raise OverflowError instead of the pimg refusal.
@pytest.mark.parametrize(
    "source",
    [
        {**BEAM, "par_type": "e-", "par_energy": 200.0},
        {**BEAM, "par_type": ["proton", "proton"], "par_energy": [200.0, 200.0]},
        {**BEAM, "par_type": [], "par_energy": []},
        {**BEAM, "par_type": "proton", "par_energy": 0.0},
        {**BEAM, "par_type": "proton", "par_energy": -200.0},
        {**BEAM, "par_type": "proton", "par_energy": float("nan")},
        {**BEAM, "par_type": "proton", "par_energy": float("inf")},
        {**BEAM, "par_type": "proton", "par_energy": 10**400},
        {**BEAM, "par_type": "proton", "par_energy": True},
        {**BEAM, "par_type": "proton"},
        {**BEAM, "particles": [{"par_type": "proton", "par_energy": 200.0}] * 2},
        {**BEAM, "nuclides": [[38, 90]]},
        {"kind": "toy_mip", "par_type": "proton", "par_energy": 200.0},
        {"kind": "decay_source", "par_type": "proton", "par_energy": 200.0},
        {"par_type": "proton", "par_energy": 200.0},
        ["proton", 200.0],
    ],
)
def test_other_sources_are_refused(source) -> None:
    with pytest.raises(ValueError, match="pimg"):
        proton_beam_energy(source)


def test_write_point_refuses_a_source_that_is_not_one_proton(point, tmp_path) -> None:
    point.add_job([(1, 194.0, 78.0)])
    point.components["source"] = {**SOURCE, "par_type": "e-"}
    with pytest.raises(ValueError, match="pimg requires a proton beam"):
        analysis.write_point(point.jobs, point.components, BIN_MM, 0, tmp_path / "out")


@pytest.mark.parametrize("energy_mev", [ENERGY_MIN, ENERGY_MAX])
def test_draw_residual_keeps_single_endpoint_bins_within_wepl_bounds(
    tmp_path, monkeypatch, energy_mev
) -> None:
    captured: list[tuple[float, float]] = []
    from matplotlib.axes import Axes

    orig_hist = Axes.hist

    def spy_hist(self, x, *args, **kwargs):
        if "range" in kwargs and kwargs["range"] is not None:
            captured.append(tuple(kwargs["range"]))
        return orig_hist(self, x, *args, **kwargs)

    monkeypatch.setattr(Axes, "hist", spy_hist)
    e_out = np.array([energy_mev, energy_mev], dtype="float64")
    kept = np.array([True, True])
    analysis.draw_residual(e_out, kept, tmp_path)
    assert captured
    for low, high in captured:
        assert low >= ENERGY_MIN
        assert high <= ENERGY_MAX
        assert high > low


def test_pimg_workflow_expands_seven_deposit_slots_and_six_tracking_reconstructions() -> None:
    workflow = Pimg.workflow()
    assert workflow.validate is not None
    assert workflow.direct_edep == frozenset({CALORIMETER})
    assert workflow.reslice is not None
    deposit_plan = workflow.reslice({"reconstruction.hits": "deposit", "deposit.require": "all"})
    assert [piece.name for piece in deposit_plan] == [
        "deposit",
        *(f"reconstruction.{pos}" for pos in POSITIONS),
    ]
    assert deposit_plan[0].run.keywords["slots"] == SLOTS
    assert deposit_plan[0].run.keywords["slot_to_device"] == {
        **dict.fromkeys(POSITIONS, "tracker"),
        CALORIMETER: CALORIMETER,
    }
    mixed_plan = workflow.reslice(
        {
            "reconstruction.hits": "deposit",
            "reconstruction.front1.hits": "charge",
            "reconstruction.charge_threshold_fC": 0.5,
            "reconstruction.seed_charge_threshold_fC": 1.0,
            "deposit.require": "all",
        }
    )
    names = [piece.name for piece in mixed_plan]
    assert "field.tracker" in names
    assert "current.front1" in names
    assert "field.calorimeter" not in names
    assert "reconstruction.calorimeter" not in names


def test_pimg_cli_dry_run_accepts_example_and_refuses_non_proton_source(
    tmp_path, monkeypatch
) -> None:
    import json
    from raser.cli.raser import main as raser_main

    project = tmp_path / "pimg"
    project.mkdir()
    example = Path(__file__).resolve().parents[2] / "src" / "raser" / "templates" / "pimg" / "config.json"
    cfg = json.loads(example.read_text(encoding="utf-8"))
    (project / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    monkeypatch.chdir(project)
    assert raser_main(["pimg", "--dry-run", "--seed", "7"]) == 0

    bad = json.loads(example.read_text(encoding="utf-8"))
    bad["deposit"]["g4setup"] = {"name": "head_phantom", "source": "beam/electron_5GeV_spread"}
    (project / "config.json").write_text(json.dumps(bad), encoding="utf-8")
    with pytest.raises(ValueError, match="pimg requires a proton beam"):
        raser_main(["pimg", "--dry-run", "--seed", "7"])


def test_pimg_second_collect_failing_midway_keeps_published_views_consistent(
    point, monkeypatch
) -> None:
    root = point.root
    config = json.loads((Path(__file__).parents[2] / "src" / "raser" / "templates" / "pimg" / "config.json").read_text())
    config["analysis"] = {"wepl_bin": BIN_MM, "plots": 0}
    (root / "config.json").write_text(json.dumps(config) + "\n")

    for _ in range(4):
        point.add_job([(1, 194.0, 78.0), (2, 194.0, 78.0)])
    for _, chain in point.jobs:
        for piece, node in chain.items():
            place = root / "nodes" / piece.split(".")[0] / node
            record = place / "node.json"
            written = json.loads(record.read_text()) if record.is_file() else {}
            record.write_text(json.dumps({**written, "state": "done"}) + "\n")

    point_jobs = {"p1": point.jobs[:2], "p2": point.jobs[2:4]}
    names = ("p1", "p2")
    pieces = sorted({piece for _, chain in point.jobs for piece in chain})
    rows = {
        name: {
            "values": {"x": idx},
            "nodes": {piece: [chain[piece] for _, chain in point_jobs[name][:1]] for piece in pieces},
        }
        for idx, name in enumerate(names)
    }
    generation = _generation(root)
    table = workflow._table_node(root, rows) / "points.json"
    assert workflow.show(root, generation, [(("points.json",), table)])

    def snapshot(count: int):
        return [(name, {"x": idx}, point_jobs[name][:count], []) for idx, name in enumerate(names)]

    monkeypatch.setitem(workflow.WORKFLOWS, "pimg", Pimg.workflow())
    monkeypatch.setattr(analysis, "complete_points", lambda r, g: list(names))
    monkeypatch.setattr(workflow, "complete_points", lambda r, g, pieces=None: list(names))
    monkeypatch.setattr(analysis, "jobs_of_points", lambda r, g: snapshot(1))

    analysis.collect(root, generation)

    view = _generation(root, view=True)
    assert os.readlink(root / ".views" / "current") == generation
    first_ids = [(view / "points" / name / "analysis").resolve().name for name in names]
    assert [
        len(nodes.read(view / "points" / name / "analysis")["inputs"]["jobs"])
        for name in names
    ] == [1, 1]

    monkeypatch.setattr(analysis, "jobs_of_points", lambda r, g: snapshot(2))
    orig_write = analysis.write_point

    def fail_second(jobs, comps, bin_mm, drawn, folder):
        if jobs == point_jobs["p2"]:
            raise RuntimeError("injected pimg point failure")
        return orig_write(jobs, comps, bin_mm, drawn, folder)

    monkeypatch.setattr(analysis, "write_point", fail_second)
    with pytest.raises(RuntimeError, match="injected pimg point failure"):
        analysis.collect(root, generation)

    assert os.readlink(root / ".views" / "current") == generation
    assert [
        (view / "points" / name / "analysis").resolve().name for name in names
    ] == first_ids
    assert [
        len(nodes.read(root / "points" / name / "analysis")["inputs"]["jobs"])
        for name in names
    ] == [1, 1]
    assert workflow.publish_latest(root, generation, analysed=True, side_by_side=False)

    monkeypatch.setattr(analysis, "write_point", orig_write)
    analysis.collect(root, generation)

    second_ids = [
        (view / "points" / name / "analysis").resolve().name for name in names
    ]
    assert second_ids != first_ids
    assert [
        len(nodes.read(root / "points" / name / "analysis")["inputs"]["jobs"])
        for name in names
    ] == [2, 2]
    assert workflow.publish_latest(root, generation, analysed=True, side_by_side=False)

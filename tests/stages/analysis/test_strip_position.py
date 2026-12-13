import hashlib
import json
import math
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from raser.core.analysis.waveform_stats import WaveformStatistics
from raser.core.current.currents import EventCurrents
from raser.core.current.currents import append_currents
from raser.core.deposit.deposits import Deposits
from raser.core.deposit.deposits import EventDeposits
from raser.core.deposit.deposits import write_deposits
from raser.core.device.build_device import device_json
from raser.core.reconstruction.event_table import EventTable
from raser.core.reconstruction.event_table import cluster
from raser.core.reconstruction.event_table import write_event_table
from raser.stages.analysis.point import write_point
from raser.stages.analysis.strip_position import write_strip_position

E = 1.602176634e-19
THRESHOLD = 3.0e-3
AMPLITUDE_THRESHOLD = 5.0e-3
METHODS = ("gravity_center_fill", "gravity_center_error_fit", "ita_calibration")
SOURCE_ROOT = Path(__file__).resolve().parents[3] / "src"
# SCIPP-DJ-LGAD-3-strip: three strips of 20 um, the first centred at 10 um
ORIGIN_UM = 10.0
PITCH_UM = 20.0
STRIPS = ("strip1", "strip2", "strip3")


def _nodes(folder):
    """The node of each slice of a job: a different name for each file."""
    return {
        name: hashlib.sha1(f"{folder}/{name}".encode()).hexdigest()[:12]
        for name in ("deposit", "current", "reconstruction")
    }


def _slice(folder, nodes, name):
    path = folder / "nodes" / name.split(".", 1)[0] / nodes[name] / f"{name}.h5"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _node(folder, nodes, name, inputs):
    """The node.json of the slice `name`: what the chain records of its
    inputs."""
    path = folder / "nodes" / name.split(".", 1)[0] / nodes[name] / "node.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"inputs": inputs}))


def _offsets(count, generator):
    """The centre of each event [electrode]: in the two middle cells, off the
    strip edges, so that an amplitude-weighted centre is the offset it was
    built with."""
    cells = np.arange(count) % 2
    return cells + 0.2 + 0.6 * generator.uniform(0.0, 1.0, count)


def _strip_columns(offsets, generator, electrodes=STRIPS):
    """The table columns of the events: two neighbouring strips share the
    charge of a uniform beam, by the fraction of the pitch it lands at."""
    events = len(offsets)
    width = len(electrodes)
    amplitude = np.zeros((events, width))
    for k, offset in enumerate(offsets):
        strip = math.floor(offset)
        part = offset - strip
        scale = 20.0e-3 * (1.0 + 0.02 * generator.normal())
        amplitude[k, strip] = (1.0 - part) * scale
        if strip + 1 < width:
            amplitude[k, strip + 1] = part * scale
    above = amplitude >= THRESHOLD
    area = np.where(above, amplitude * 1.0e-9, np.nan)
    tot = np.where(above, 10.0e-9, np.nan)
    # a few events have a member without a ToT: their ToT centre has no value
    tot[::7] = np.nan
    arrival = 1.0e-9 + generator.normal(0.0, 20.0e-12, events)
    clusters = [cluster(amplitude[k], THRESHOLD, AMPLITUDE_THRESHOLD) for k in range(events)]
    columns = {
        "event": np.arange(events),
        "selected": np.array([size > 0 for size, _, _ in clusters]),
        "cluster_size": np.array([size for size, _, _ in clusters]),
        "cluster_center": np.array([centre for _, centre, _ in clusters]),
        "cluster_seed": np.array([seed for _, _, seed in clusters]),
        "traced": np.ones((events, width), dtype=bool),
        "baseline": np.zeros((events, width)),
        "noise": np.zeros((events, width)),
        "amplitude": amplitude,
        "above": above,
        "area": area,
        "ToT": tot,
        "ToA": np.repeat(arrival[:, None], width, axis=1),
        "CoG": np.repeat(arrival[:, None], width, axis=1),
        "CFD": np.repeat(arrival[:, None, None], width, axis=1),
    }
    return list(electrodes), columns


def _pad_columns(events, generator):
    amplitude = np.full((events, 1), 10.0e-3)
    arrival = 1.0e-9 + generator.normal(0.0, 20.0e-12, events)
    clusters = [cluster(amplitude[k], THRESHOLD, AMPLITUDE_THRESHOLD) for k in range(events)]
    columns = {
        "event": np.arange(events),
        "selected": np.array([size > 0 for size, _, _ in clusters]),
        "cluster_size": np.array([size for size, _, _ in clusters]),
        "cluster_center": np.array([centre for _, centre, _ in clusters]),
        "cluster_seed": np.array([seed for _, _, seed in clusters]),
        "traced": np.ones((events, 1), dtype=bool),
        "baseline": np.zeros((events, 1)),
        "noise": np.zeros((events, 1)),
        "amplitude": amplitude,
        "above": amplitude >= THRESHOLD,
        "area": amplitude * 1.0e-9,
        "ToT": np.full((events, 1), 10.0e-9),
        "ToA": arrival[:, None],
        "CoG": arrival[:, None],
        "CFD": arrival[:, None, None],
    }
    return ["pad"], columns


def _job(folder, definition, events=60, strip=True, seed=3, focus=None):
    """A job of `events` events of the device `definition`: its deposits one
    step in x, its currents, its node records, and a reconstruction table of
    the strip centres or of the pad.

    Returns (folder, nodes, expected): the centre [electrode] and the true x
    [um] the stage must hand WaveformStatistics. The truth of an event is the
    centre of strip 0 plus its offset, so that the residual at the right
    origin is -jitter [pitch]; `focus` puts every true x at one place, as a
    fixed laser spot does."""
    folder.mkdir(parents=True, exist_ok=True)
    nodes = _nodes(folder)
    generator = np.random.default_rng(seed)
    jitter = generator.normal(0.0, 0.1, events)
    if strip:
        offsets = _offsets(events, generator)
        electrodes, columns = _strip_columns(offsets, generator)
    else:
        offsets = np.full(events, 0.5)
        electrodes, columns = _pad_columns(events, generator)
    truth = ORIGIN_UM + (offsets + jitter) * PITCH_UM
    if focus is not None:
        truth = np.full(events, float(focus))
    deposits = [
        EventDeposits(number, ["Device"], [truth[number]], [0.0], [0.0], [0.0], [0.1], pairs=[100.0])
        for number in range(events)
    ]
    deposit = _slice(folder, nodes, "deposit")
    write_deposits(str(deposit), Deposits(events, {}, "any", None, deposits))
    _node(folder, nodes, "deposit", {"components": {"device": definition}})
    _node(folder, nodes, "current", {"upstream": {"deposit": nodes["deposit"], "field": "0" * 12}})
    for number in range(events):
        append_currents(
            _slice(folder, nodes, "current"),
            ["top"],
            1.0e-11,
            EventCurrents(
                number,
                0.0,
                np.zeros((1, 2)),
                np.array([-900 * E]),
                1000.0 + 10.0 * (number % 5),
                sensitive_pairs=1000.0 + 10.0 * (number % 5),
            ),
        )
    table = EventTable(
        electrodes,
        THRESHOLD,
        AMPLITUDE_THRESHOLD,
        (0.5,),
        ["rising"] * len(electrodes),
        columns,
    )
    write_event_table(_slice(folder, nodes, "reconstruction"), table)
    return (folder, nodes), {"centres": offsets, "truth": truth, "jitter": jitter}


def _recorded(monkeypatch, calls):
    """Note the input and the keywords of every call of the three figures of
    `WaveformStatistics`, and run the method itself."""
    for name in METHODS:
        original = getattr(WaveformStatistics, name)

        def wrapper(self, *arguments, _name=name, _original=original, **keywords):
            calls.append({"name": _name, "data": arguments[0], "arguments": arguments, "keywords": keywords})
            return _original(self, *arguments, **keywords)

        monkeypatch.setattr(WaveformStatistics, name, wrapper)


@pytest.mark.root
def test_a_strip_point_takes_its_figures_and_its_fits_from_waveform_statistics(tmp_path, monkeypatch) -> None:
    job, expected = _job(tmp_path / "seed_1", device_json("SCIPP-DJ-LGAD-3-strip"))
    calls: list[dict] = []
    _recorded(monkeypatch, calls)

    error = write_point([job], tmp_path / "out")

    assert error is None
    result = json.loads((tmp_path / "out" / "result.json").read_text())
    assert set(result["spatial_resolution"]) == {"amplitude", "area", "ToT"}
    amplitude = result["spatial_resolution"]["amplitude"]
    assert amplitude["events"] == 60
    assert amplitude["pitch_um"] == pytest.approx(PITCH_UM)
    assert amplitude["sigma_um"] == pytest.approx(PITCH_UM * amplitude["sigma"])
    assert amplitude["eta_corrected"]["events"] == 60
    assert amplitude["eta_corrected"]["in_sample"] is True
    assert amplitude["eta_corrected"]["sigma_um"] == pytest.approx(PITCH_UM * amplitude["eta_corrected"]["sigma"])
    # the area centre is the same because the area follows the amplitude here
    assert result["spatial_resolution"]["area"]["events"] == 60
    # the events without a ToT member keep no ToT centre; the remaining equal-weight
    # ToT clusters all sit halfway between two strips and get no eta calibration
    tot_entry = result["spatial_resolution"]["ToT"]
    assert tot_entry["events"] < 60
    assert tot_entry["eta_corrected"] == {
        "events": tot_entry["events"],
        "error": "the reconstructed centroids share one intra-cell offset: no eta calibration",
    }
    # the centre and the residual handed to the class are the hand-computed
    # ones: the centre the cluster was built with, and the truth of the
    # deposits measured from the centre of strip 0
    assert calls[0]["name"] == "gravity_center_fill"
    assert np.allclose(calls[0]["data"], expected["centres"])
    assert calls[1]["name"] == "gravity_center_error_fit"
    assert np.allclose(calls[1]["data"], -expected["jitter"], atol=1e-12)
    calibration = [call for call in calls if call["name"] == "ita_calibration"][0]
    assert np.allclose(calibration["arguments"][1], expected["truth"])
    assert calibration["arguments"][2] == pytest.approx(PITCH_UM)
    assert calibration["keywords"]["origin_x"] == pytest.approx(ORIGIN_UM)
    # amplitude and area take all four figures; equal-weight ToT omits its
    # eta-corrected residual plot
    taken = {(call["name"], call["keywords"]["filename"], tuple(call["keywords"]["save_formats"])) for call in calls}
    assert {name for name, _, _ in taken} == set(METHODS)
    assert {formats for _, _, formats in taken} == {("png", "pdf", "root")}
    plots = tmp_path / "out" / "plots"
    expected_names = {
        ("gravity_center_error_fit", f"gravity_center_error_{weight}")
        for weight in ("amplitude", "area", "tot")
    } | {
        ("gravity_center_error_fit", f"eta_corrected_error_{weight}")
        for weight in ("amplitude", "area")
    } | {
        (name, f"{stem}_{weight}")
        for weight in ("amplitude", "area", "tot")
        for name, stem in (("gravity_center_fill", "gravity_center"), ("ita_calibration", "eta_calibration"))
    }
    assert {(name, filename) for name, filename, _ in taken} == expected_names
    for _, filename in expected_names:
        for suffix in ("png", "pdf", "root"):
            assert (plots / f"{filename}.{suffix}").is_file()
    assert not (plots / "eta_corrected_error_tot.png").exists()
    assert not (plots / "eta_corrected_error_tot.pdf").exists()


@pytest.mark.root
def test_a_pad_point_is_left_alone(tmp_path, monkeypatch) -> None:
    job, _ = _job(tmp_path / "seed_1", device_json("HPK-Si-PiN"), strip=False)
    calls: list[dict] = []
    _recorded(monkeypatch, calls)

    error = write_point([job], tmp_path / "out")

    assert error is None
    assert not calls
    result = json.loads((tmp_path / "out" / "result.json").read_text())
    assert "spatial_resolution" not in result
    assert not list((tmp_path / "out" / "plots").glob("gravity_center*"))
    assert not list((tmp_path / "out" / "plots").glob("eta_calibration*"))


def test_a_pad_point_needs_no_root(tmp_path) -> None:
    """Importing the analysis and analysing a pad point imports no PyROOT."""
    script = """
import json
import sys

sys.modules["ROOT"] = None

import raser.stages.analysis.point
from raser.core.device.build_device import device_json
from raser.stages.analysis import strip_position


class PadTable:
    hits = "signal"


root = __import__("pathlib").Path(sys.argv[1])
deposit = root / "nodes" / "deposit" / "d"
deposit.mkdir(parents=True)
(deposit / "node.json").write_text(
    json.dumps({"inputs": {"components": {"device": device_json("HPK-Si-PiN")}}})
)
current = root / "nodes" / "current" / "c"
current.mkdir(parents=True)
(current / "node.json").write_text(
    json.dumps({"inputs": {"upstream": {"deposit": "d", "field": "0" * 12}}})
)
result = {}
strip_position.write_strip_position(
    result, [(0, root, {"deposit": "d", "current": "c"}, PadTable())], root / "plots"
)
assert "spatial_resolution" not in result
assert sys.modules["ROOT"] is None, "a pad point loaded PyROOT"
"""
    completed = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)],
        env={**os.environ, "PYTHONPATH": str(SOURCE_ROOT)},
        capture_output=True,
        text=True,
    )

    assert completed.returncode == 0, completed.stderr


def _placed(folder, devices, positions, geometry, events=60, seed=5):
    """A job read out at each of `positions`, each with the device of its slot:
    the deposit and current node records, one deposit file, and one
    reconstruction table per position.

    devices   : slot -> device definition
    positions : position -> slot
    geometry  : position -> (electrodes, the x of electrode 0 [um], pitch [um])

    Returns (nodes, {position: table}) and, for each position, the centre and
    the true x the analysis must hand WaveformStatistics."""
    folder.mkdir(parents=True, exist_ok=True)
    nodes = _nodes(folder)
    generator = np.random.default_rng(seed)
    tables, expected, truths = {}, {}, {}
    for position, (electrodes, origin, pitch) in geometry.items():
        offsets = _offsets(events, generator)
        jitter = generator.normal(0.0, 0.1, events)
        names, columns = _strip_columns(offsets, generator, electrodes)
        tables[position] = EventTable(
            names, THRESHOLD, AMPLITUDE_THRESHOLD, (0.5,), ["rising"] * len(names), columns
        )
        expected[position] = {"centres": offsets, "truth": origin + (offsets + jitter) * pitch}
        truths[position] = expected[position]["truth"]
        nodes[f"current.{position}"] = hashlib.sha1(f"{folder}/current.{position}".encode()).hexdigest()[:12]
        nodes[f"reconstruction.{position}"] = hashlib.sha1(
            f"{folder}/reconstruction.{position}".encode()
        ).hexdigest()[:12]
    deposits = [
        EventDeposits(
            number,
            list(positions),
            [truths[position][number] for position in positions],
            [0.0] * len(positions),
            [0.0] * len(positions),
            [0.0] * len(positions),
            [0.1] * len(positions),
            pairs=[100.0] * len(positions),
        )
        for number in range(events)
    ]
    write_deposits(str(_slice(folder, nodes, "deposit")), Deposits(events, {}, "any", None, deposits))
    _node(folder, nodes, "deposit", {"components": {slot: {"device": device} for slot, device in devices.items()}})
    for position, slot in positions.items():
        _node(
            folder,
            nodes,
            f"current.{position}",
            {"upstream": {"deposit": nodes["deposit"], f"field.{slot}": "0" * 12}},
        )
        write_event_table(_slice(folder, nodes, f"reconstruction.{position}"), tables[position])
    return (folder, nodes), tables, expected


@pytest.mark.root
def test_a_slot_at_two_positions_reads_them_out_with_the_same_device_and_another_slot_its_own(tmp_path) -> None:
    # "dut" is placed in front and rear; the reference is another geometry,
    # read out at different strips: the position names are no slot names
    scyp = device_json("SCIPP-DJ-LGAD-3-strip")
    resistive = device_json("Virtual-HEPHY-SiC-AC-LGAD")
    resistive["resistive_layer"]["strips"] = {"zLeft": [1, 3], "aMiddle": [6, 8], "bRight": [11, 13]}
    job, tables, _ = _placed(
        tmp_path / "seed_1",
        {"dut": json.loads(json.dumps(scyp, sort_keys=True)), "ref": json.loads(json.dumps(resistive, sort_keys=True))},
        {"front": "dut", "rear": "dut", "reference": "ref"},
        {
            "front": (STRIPS, ORIGIN_UM, PITCH_UM),
            "rear": (STRIPS, ORIGIN_UM, PITCH_UM),
            "reference": (("zLeft", "aMiddle", "bRight"), 50.0, 100.0),
        },
    )

    found = {}
    for position, table in tables.items():
        result: dict = {}
        write_strip_position(result, [(0, job[0], job[1], table)], tmp_path / position, position)
        found[position] = result["spatial_resolution"]["amplitude"]

    for position in ("front", "rear"):
        assert found[position]["pitch_um"] == pytest.approx(PITCH_UM)
        assert found[position]["events"] == 60
        assert found[position]["eta_corrected"]["in_sample"] is True
    # the reference is read out on 100 um strips, from its own device file
    assert found["reference"]["pitch_um"] == pytest.approx(100.0)
    assert found["reference"]["events"] == 60
    assert (tmp_path / "front" / "gravity_center_amplitude.png").is_file()
    assert (tmp_path / "reference" / "gravity_center_amplitude.png").is_file()


def test_a_position_whose_slot_is_not_one_of_the_device_files_is_an_error(tmp_path) -> None:
    # a current node that reads a field the deposit node has no device for
    folder = tmp_path / "seed_1"
    nodes = _nodes(folder)
    nodes["current.front"] = hashlib.sha1(f"{folder}/current.front".encode()).hexdigest()[:12]
    write_deposits(
        str(_slice(folder, nodes, "deposit")), Deposits(1, {}, "any", None, [])
    )
    _node(
        folder,
        nodes,
        "deposit",
        {
            "components": {
                "dut": {"device": device_json("SCIPP-DJ-LGAD-3-strip")},
                "ref": {"device": device_json("HPK-Si-PiN")},
            }
        },
    )
    _node(folder, nodes, "current.front", {"upstream": {"deposit": nodes["deposit"], "field.ghost": "0" * 12}})
    table = EventTable(STRIPS, THRESHOLD, AMPLITUDE_THRESHOLD, (0.5,), ["rising"] * 3, {"event": np.arange(0)})

    with pytest.raises(ValueError, match="ghost"):
        write_strip_position({}, [(0, folder, nodes, table)], tmp_path / "plots", "front")


def test_a_single_remaining_device_does_not_bypass_a_missing_slot(tmp_path) -> None:
    folder = tmp_path / "seed_1"
    nodes = _nodes(folder)
    nodes["current.front"] = hashlib.sha1(f"{folder}/current.front".encode()).hexdigest()[:12]
    write_deposits(str(_slice(folder, nodes, "deposit")), Deposits(1, {}, "any", None, []))
    _node(
        folder,
        nodes,
        "deposit",
        {"components": {"ref": {"device": device_json("SCIPP-DJ-LGAD-3-strip")}}},
    )
    _node(folder, nodes, "current.front", {"upstream": {"deposit": nodes["deposit"], "field.dut": "0" * 12}})
    table = EventTable(STRIPS, THRESHOLD, AMPLITUDE_THRESHOLD, (0.5,), ["rising"] * 3, {"event": np.arange(0)})

    with pytest.raises(ValueError, match=r"front.*dut.*ref"):
        write_strip_position({}, [(0, folder, nodes, table)], tmp_path / "plots", "front")


@pytest.mark.root
def test_a_fixed_focus_is_not_given_an_eta_correction(tmp_path, monkeypatch, check_root_figure) -> None:
    # every event hits the same place, as a focused laser of a TCT does: the
    # truth does not fill the cell, and the CDF inversion must not run
    job, _ = _job(tmp_path / "seed_1", device_json("SCIPP-DJ-LGAD-3-strip"), focus=30.0)

    error = write_point([job], tmp_path / "out")

    assert error is None
    result = json.loads((tmp_path / "out" / "result.json").read_text())
    entry = result["spatial_resolution"]["amplitude"]
    assert entry["events"] == 60
    assert entry["eta_corrected"] == {
        "events": 60,
        "error": "truth positions do not span the intra-cell pitch for uniform-illumination eta inversion",
    }
    assert not (tmp_path / "out" / "plots" / "eta_corrected_error_amplitude.png").exists()
    # the raw residual and the calibration map stay, for a non-uniform beam
    for stem in ("gravity_center_amplitude", "gravity_center_error_amplitude", "eta_calibration_amplitude"):
        check_root_figure(tmp_path / "out" / "plots", stem)


@pytest.mark.root
def test_a_narrow_beam_across_a_strip_edge_is_not_given_an_eta_correction(tmp_path) -> None:
    # five positions in [19.8, 20.2] um around the strip edge at 10 + 0.5 * 20 = 20 um:
    # linear span of cell_offset is 0.99, but periodic coverage is 0.02 < 0.5
    job, _ = _job(tmp_path / "seed_1", device_json("SCIPP-DJ-LGAD-3-strip"))
    folder, nodes = job
    narrow = np.tile([19.8, 19.9, 20.0, 20.1, 20.2], 12)
    write_deposits(
        str(_slice(folder, nodes, "deposit")),
        Deposits(
            60,
            {},
            "any",
            None,
            [
                EventDeposits(number, ["Device"], [float(narrow[number])], [0.0], [0.0], [0.0], [0.1], pairs=[100.0])
                for number in range(60)
            ],
        ),
    )

    error = write_point([job], tmp_path / "out")

    assert error is None
    result = json.loads((tmp_path / "out" / "result.json").read_text())
    entry = result["spatial_resolution"]["amplitude"]
    assert entry["eta_corrected"] == {
        "events": 60,
        "error": "truth positions do not span the intra-cell pitch for uniform-illumination eta inversion",
    }
    assert not (tmp_path / "out" / "plots" / "eta_corrected_error_amplitude.png").exists()


@pytest.mark.root
def test_unpaired_events_without_truth_do_not_shift_paired_eta_ranks(tmp_path, monkeypatch) -> None:
    from raser.core.analysis.eta_position import eta_correct_positions

    job, expected = _job(tmp_path / "seed_1", device_json("SCIPP-DJ-LGAD-3-strip"), events=60, seed=9)
    folder, nodes = job
    # drop the truth of the last 20 events while keeping their reconstructed centres
    deposits = [
        EventDeposits(
            number,
            ["Device"],
            [float(expected["truth"][number])],
            [0.0],
            [0.0],
            [0.0],
            [0.1] if number < 40 else [0.0],
            pairs=[100.0] if number < 40 else [0.0],
        )
        for number in range(60)
    ]
    write_deposits(str(_slice(folder, nodes, "deposit")), Deposits(60, {}, "any", None, deposits))
    calls: list[dict] = []
    _recorded(monkeypatch, calls)

    error = write_point([job], tmp_path / "out")

    assert error is None
    result = json.loads((tmp_path / "out" / "result.json").read_text())
    eta_entry = result["spatial_resolution"]["amplitude"]["eta_corrected"]
    assert eta_entry["events"] == 40
    assert eta_entry["in_sample"] is True
    paired_centres = expected["centres"][:40]
    paired_truth_axis = (expected["truth"][:40] - ORIGIN_UM) / PITCH_UM
    expected_residuals = eta_correct_positions(paired_centres) - paired_truth_axis
    eta_calls = [c for c in calls if c["keywords"].get("filename") == "eta_corrected_error_amplitude"]
    assert len(eta_calls) == 1
    assert np.allclose(eta_calls[0]["data"], expected_residuals)

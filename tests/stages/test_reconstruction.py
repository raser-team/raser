import json

import h5py
import matplotlib.colors
import numpy as np
import pytest

from raser.core.current.currents import EventCurrents, append_currents
from raser.core.device.build_device import device_json
from raser.core.deposit.deposits import Deposits, EventDeposits, write_deposits
from raser.core.digitizer.digital_waveforms import DigitizerFileSettings
from raser.core.digitizer.digital_waveforms import EventDigitized
from raser.core.digitizer.digital_waveforms import append_digitized
from raser.core.digitizer.digital_waveforms import create_digitized
from raser.core.digitizer.job import write_digitized
from raser.core.digitizer.settings import DigitizerSettings
from raser.core.readout.waveforms import EventWaveforms
from raser.core.trigger.conditions import TriggerConditions
from raser.core.trigger.job import write_triggered
from raser.core.readout.waveforms import append_waveforms
from raser.core.readout.waveforms import read_waveforms
from raser.core.reconstruction import event_table
from raser.core.reconstruction.event_table import read_event_table
from raser.stages import reconstruction
from raser.supports import figures

# a negative triangle [V]: 2 mV per bin up to 10 mV in bin 6, then down again
TRIANGLE = 1.0e-3 * np.array([0.0, 0, -2, -4, -6, -8, -10, -8, -6, -4, -2, 0, 0])
DT = 1.0e-9
BEFORE = 200  # bins before the triangle
FRACTIONS = (0.2, 0.5)


def _job(folder, scales, count, seed):
    """The readout of job 0 of `count` events in a seed folder; the
    electrodes carry the triangle times `scales`, whose sign gives the edge
    the readout derives for each. Returns the start of the triangle of each
    event."""
    node = folder / "node"
    node.mkdir(parents=True, exist_ok=True)
    names = [f"strip_{k}" for k in range(len(scales[0]))]
    starts = np.random.default_rng(seed).normal(0.0, 1.0e-9, count)
    for number in range(count):
        samples = [
            np.concatenate([np.zeros(BEFORE), scale * TRIANGLE])
            for scale in scales[number % len(scales)]
        ]
        append_waveforms(
            node / "readout.h5",
            names,
            DT,
            BEFORE * DT,
            EventWaveforms(number, starts[number] - BEFORE * DT, np.array(samples)),
            pulse_edge=["falling" if scale > 0 else "rising" for scale in scales[0]],
        )
    return starts


def _run(folder, threshold, amplitude_threshold, edge="falling", fractions=FRACTIONS):
    """The table of the waveforms of the node, as the slice writes it of the
    digitized ones."""
    node = folder / "node"
    event_table.tabulate(
        read_waveforms(node / "readout.h5"), node / "readout.h5", node / "reconstruction.h5",
        threshold, amplitude_threshold, fractions, edge,
    )
    return read_event_table(node / "reconstruction.h5")


BITS = 12
LSB = 1.0e-4  # V
PERIOD = 0.5e-9  # s


def _digitized(path, events, names=("left", "right"), *, offset=0.0):
    """A digitizer file of the electrodes left and right: for each event
    number the start [s] and the scale of the triangle of each electrode it
    stored, sampled every PERIOD and quantized as the digitizer does."""
    settings = DigitizerFileSettings(
        PERIOD, LSB, offset, BITS, 4, "toy", BEFORE * PERIOD, "config"
    )
    volts = np.concatenate([np.zeros(BEFORE), TRIANGLE])
    for number, traces in events.items():
        codes = [np.floor((scale * volts - offset) / LSB).astype(int) + 2 ** (BITS - 1) for _, scale in traces.values()]
        record = EventDigitized(
            number, np.array(codes).reshape(len(traces), volts.size), np.zeros(len(traces), dtype=int),
            np.array([start for start, _ in traces.values()]),
            list(traces), np.zeros(len(traces), dtype=bool),
        )
        append_digitized(path, names, settings, record, ["falling"] * len(names))


def _triggered(path, events, seen):
    with h5py.File(path, "w") as file:
        file["event"] = np.array(events, dtype="int64")
        file["trigger_time"] = np.zeros(len(events), dtype="float64")
        file.attrs["events_seen"] = seen


# Deliberate changes: every digitized event given a row, the codes taken as
# volts without the lsb, one start taken for all the electrodes of an event,
# the samples placed half a period late.
def test_the_slice_tabulates_the_digitized_waveforms_of_the_events_the_trigger_recorded(tmp_path) -> None:
    node = tmp_path / "node"
    node.mkdir()
    # the right electrode is of another device, whose clock starts 0.2 ns later
    _digitized(node / "digitizer.h5", {
        3: {"left": (1.0e-9, 1.0), "right": (1.2e-9, 0.5)},
        5: {"left": (0.0, 1.0)},
        8: {"left": (2.0e-9, 1.0), "right": (2.2e-9, 0.5)},
    })
    _triggered(node / "trigger.h5", [3, 8], 3)
    kwargs = {
        "_node_paths": {name: str(node) for name in ("digitizer", "trigger", "reconstruction")},
        "threshold": 3, "amplitude_threshold": 5, "fractions": FRACTIONS, "edge": None,
    }

    assert reconstruction.run(kwargs) is None

    rows = read_event_table(node / "reconstruction.h5").columns
    assert list(rows["event"]) == [3, 8]
    # codes back to volts: the baseline and the peak are both half an lsb
    # above the floor of their step, 10 mV and 5 mV apart
    assert rows["amplitude"] == pytest.approx(np.tile([10.0e-3, 5.0e-3], (2, 1)), rel=1e-9, abs=0)
    # the triangle is symmetric about its sample 6: at t0 + (BEFORE + 6) periods of each electrode
    peak = (BEFORE + 6) * PERIOD
    assert rows["CoG"] == pytest.approx(np.array([[1.0e-9, 1.2e-9], [2.0e-9, 2.2e-9]]) + peak, rel=1e-9, abs=0)


def test_an_ideal_digitizer_and_the_all_trigger_reconstruct_exactly(tmp_path) -> None:
    node = tmp_path / "node"
    node.mkdir()
    samples = np.concatenate([np.zeros(BEFORE), TRIANGLE])
    start = 2.0e-9
    append_waveforms(
        node / "readout.h5",
        ["top"],
        DT,
        BEFORE * DT,
        EventWaveforms(0, start, np.array([samples])),
        pulse_edge=["falling"],
    )
    settings = DigitizerSettings.from_component("ideal", {"ideal": True}, None, None, None)
    write_digitized(
        node / "readout.h5",
        node / "digitizer.h5",
        settings,
        "ideal",
        0,
        0,
        node / "plots",
    )
    write_triggered(
        node / "digitizer.h5",
        node / "trigger.h5",
        TriggerConditions.from_settings(
            {
                "mode": "all",
                "source": None,
                "slope": None,
                "level_V": None,
                "channels": None,
            }
        ),
        node / "plots",
    )

    kwargs = {
        "_node_paths": {
            name: str(node) for name in ("digitizer", "trigger", "reconstruction")
        },
        "threshold": 3,
        "amplitude_threshold": 5,
        "fractions": FRACTIONS,
        "edge": None,
    }
    assert reconstruction.run(kwargs) is None

    rows = read_event_table(node / "reconstruction.h5").columns
    assert list(rows["event"]) == [0]
    # the ideal file keeps 1e-9 V of the smallest sample and 10 mV of the peak
    assert rows["amplitude"][0, 0] == pytest.approx(10.0e-3, rel=1e-12)
    assert rows["ToA"][0, 0] == pytest.approx(start + (BEFORE + 3.0) * DT, rel=1e-12)
    assert rows["CoG"][0, 0] == pytest.approx(start + (BEFORE + 6.5) * DT, rel=1e-12)


def test_every_event_has_a_row_and_the_large_ones_are_selected(tmp_path) -> None:
    # 10 mV and 4 mV in turn; 5 mV selects the first ones
    starts = _job(tmp_path, [[1.0], [0.4]], 60, seed=4)

    table = _run(tmp_path, 3, 5)

    rows = table.columns
    assert (len(table), table.edges) == (60, ["falling"])
    assert list(rows["event"]) == list(range(60))
    assert list(np.flatnonzero(rows["selected"])) == list(range(0, 60, 2))
    assert rows["amplitude"][:, 0] == pytest.approx(np.tile([10.0e-3, 4.0e-3], 30))
    # bin i of the triangle is centred (i + 0.5) ns after its start; 3 mV is
    # crossed midway from bin 2 to 3 and from 9 to 10 on the 10 mV ones, and
    # three quarters of the way from bin 4 (2.4 mV) to 5 (3.2 mV) on the 4 mV ones
    assert rows["ToA"][:, 0] == pytest.approx(starts + np.tile([3.0e-9, 5.25e-9], 30))
    assert rows["ToT"][0::2, 0] == pytest.approx(np.full(30, 7.0e-9))
    # symmetric about bin 6; 20 % of 10 mV is bin 2 itself, 50 % midway from bin 3 to 4
    assert rows["CoG"][:, 0] == pytest.approx(starts + 6.5e-9)
    assert rows["CFD"][0::2, 0, 0] == pytest.approx(starts[0::2] + 2.5e-9)
    assert rows["CFD"][:, 0, 1] == pytest.approx(starts + 4.0e-9)
    assert rows["area"][0::2, 0] == pytest.approx(np.full(30, 50.0e-3 * DT))


def test_cluster_of_three_strips_weighs_the_strips_above_the_threshold(tmp_path) -> None:
    # strip 0 has 1 mV, below the 3 mV threshold; strips 1 and 2 have 10 and 5
    _job(tmp_path, [[0.1, 1.0, 0.5]], 4, seed=5)

    rows = _run(tmp_path, 3, 4).columns

    assert list(rows["cluster_size"]) == [2] * 4
    assert rows["cluster_center"] == pytest.approx(np.full(4, (1 * 10 + 2 * 5) / 15))
    assert not rows["above"][:, 0].any() and rows["above"][:, 1:].all()
    assert np.isnan(rows["ToA"][:, 0]).all() and np.isnan(rows["CFD"][:, 0]).all()
    # the half of 10 mV and of 5 mV lie at the same time of the triangle
    assert rows["CFD"][:, 1, 1] == pytest.approx(rows["CFD"][:, 2, 1])


def test_event_below_both_thresholds_has_no_cluster(tmp_path) -> None:
    _job(tmp_path, [[0.2]], 3, seed=6)  # 2 mV

    rows = _run(tmp_path, 3, 5).columns

    assert not rows["selected"].any()
    assert list(rows["cluster_size"]) == [0] * 3
    assert np.isnan(rows["cluster_center"]).all()
    assert rows["amplitude"][:, 0] == pytest.approx(np.full(3, 2.0e-3))


def test_thresholds_on_the_other_edge_see_no_pulse(tmp_path) -> None:
    _job(tmp_path, [[1.0]], 3, seed=7)  # 10 mV, falling

    rising = _run(tmp_path, 3, 5, "rising").columns

    assert not rising["above"].any() and not rising["selected"].any()
    # turned over the falling pulse is a dip: nothing rises above the baseline
    assert rising["amplitude"][:, 0] == pytest.approx(np.zeros(3))
    with pytest.raises(ValueError, match="edge 'down': .* rising .* or a falling"):
        _run(tmp_path, 3, 5, "down")


def test_position_reads_and_writes_the_files_of_its_own_slices(tmp_path) -> None:
    node = tmp_path / "node"
    node.mkdir()
    names = {
        f"{name}.{position}": str(node)
        for name in ("digitizer", "trigger", "reconstruction") for position in ("left", "right")
    }
    _digitized(node / "digitizer.left.h5", {7: {"left": (0.0, 1.0)}})
    _triggered(node / "trigger.left.h5", [7], 1)
    kwargs = {"_node_paths": names, "threshold": 3, "amplitude_threshold": 5, "fractions": FRACTIONS, "edge": "falling"}

    assert reconstruction.run(kwargs, "left") is None
    assert reconstruction.run(kwargs, "right") == {"events": 0}  # no currents, nothing digitized or triggered there

    assert list(read_event_table(node / "reconstruction.left.h5").columns["event"]) == [7]
    assert not (node / "reconstruction.right.h5").exists()


# Deliberate change: a position whose trigger recorded nothing read the
# digitizer file it lacks, or that holds no event, and raised.
@pytest.mark.parametrize("digitizer", ["absent file", "no event"])
def test_a_position_with_no_input_and_no_record_counts_zero_events(tmp_path, digitizer) -> None:
    node = tmp_path / "node"
    node.mkdir()
    names = {f"{name}.dut": str(node) for name in ("digitizer", "trigger", "reconstruction")}
    if digitizer == "no event":
        settings = DigitizerFileSettings(PERIOD, LSB, 0.0, BITS, 4, "toy", BEFORE * PERIOD, "config")
        create_digitized(node / "digitizer.dut.h5", ["left"], settings, ["falling"])
    _triggered(node / "trigger.dut.h5", [], 0)
    kwargs = {"_node_paths": names, "threshold": 3, "amplitude_threshold": 5, "fractions": FRACTIONS, "edge": "falling"}

    assert reconstruction.run(kwargs, "dut") == {"events": 0}
    assert not (node / "reconstruction.dut.h5").exists()


def test_a_position_that_recorded_events_without_their_waveforms_is_refused(tmp_path) -> None:
    node = tmp_path / "node"
    node.mkdir()
    names = {f"{name}.dut": str(node) for name in ("digitizer", "trigger", "reconstruction")}
    _triggered(node / "trigger.dut.h5", [1], 1)
    kwargs = {"_node_paths": names, "threshold": 3, "amplitude_threshold": 5, "fractions": FRACTIONS, "edge": "falling"}

    with pytest.raises(ValueError, match=r"digitizer\.dut\.h5: triggered events \[1\] have no digitized waveforms"):
        reconstruction.run(kwargs, "dut")


@pytest.mark.parametrize("failure", ["absent file", "absent event", "no traces", "no samples"])
def test_triggered_event_requires_digitized_waveforms(tmp_path, failure):
    digitizer = tmp_path / "digitizer.h5"
    trigger = tmp_path / "trigger.h5"
    result = tmp_path / "reconstruction.h5"
    events = {1: {"left": (0.0, 1.0)}}
    if failure not in ("absent file", "absent event"):
        events[7] = {} if failure == "no traces" else events[1]
    if failure != "absent file":
        _digitized(digitizer, events)
    if failure == "no samples":
        with h5py.File(digitizer, "r+") as file:
            file["count"][1] = 0
            file["code"].resize((BEFORE + TRIANGLE.size,))
    _triggered(trigger, [1, 7], 2)

    with pytest.raises(ValueError, match=r"digitizer\.h5: triggered events \[.*7\].*no digitized waveforms"):
        event_table.reconstruct(digitizer, trigger, result, 3, 5, FRACTIONS, None)
    assert not result.exists()


@pytest.mark.parametrize("layout", ["strip", "pad"])
def test_geometry_and_empty_trigger_use_the_same_event_table_schema(tmp_path, layout):
    geometry = {
        "l_x": 120, "l_y": 80, "l_z": 10, "default_dimension": 1, "bias": {"voltage": 0},
    }
    traces = {"left": (0.0, 1.0)}
    names = ["left"]
    if layout == "strip":
        geometry.update(electrodes="strip", read_ele_num=2, p_x=40)
        traces["right"] = (0.0, 0.5)
        names.append("right")
    digitizer = tmp_path / "digitizer.h5"
    trigger = tmp_path / "trigger.h5"
    result = tmp_path / "reconstruction.h5"
    # Make the ADC midpoint of the zero waveform exactly zero.
    _digitized(digitizer, {1: traces, 7: {"left": (0.0, 0.0)}}, names, offset=-0.5 * LSB)
    _triggered(trigger, [1, 7], 2)
    kwargs = {
        "_node_paths": dict.fromkeys(("digitizer", "trigger", "reconstruction"), str(tmp_path)),
        "det_name": str(tmp_path / "device.json"), "_files": {"device": geometry},
        "threshold": 0, "amplitude_threshold": 0, "fractions": FRACTIONS,
    }

    reconstruction.run(kwargs)
    hits = read_event_table(result)
    assert hits.columns["selected"].tolist() == [True, False]
    assert hits.columns["cluster_seed"].tolist() == [0, -1]
    assert not hits.columns["above"][1].any()
    np.testing.assert_allclose(hits.columns["cluster_x"], [40 + 40 / 3 if layout == "strip" else 60, np.nan])
    np.testing.assert_allclose(hits.columns["cluster_y"], [np.nan if layout == "strip" else 40, np.nan])

    _triggered(trigger, [], 2)
    reconstruction.run(kwargs)
    empty = read_event_table(result)
    assert len(empty) == 0
    assert (empty.hits, empty.threshold, empty.amplitude_threshold, empty.fractions) == ("signal", 0, 0, FRACTIONS)
    assert empty.electrodes == names and empty.edges == ["falling"] * len(names)
    assert set(empty.columns) == set(hits.columns)
    for name, values in hits.columns.items():
        assert empty.columns[name].shape == (0, *values.shape[1:])
        assert empty.columns[name].dtype == values.dtype


def test_event_at_the_amplitude_threshold_is_selected_with_its_cluster(tmp_path) -> None:
    # 10 mV exactly at the amplitude threshold
    _job(tmp_path, [[1.0]], 2, seed=8)

    rows = _run(tmp_path, 3, 10).columns

    assert rows["selected"].all()
    assert list(rows["cluster_size"]) == [1, 1]
    assert rows["cluster_center"] == pytest.approx(np.zeros(2))


def test_event_above_the_amplitude_cut_but_below_the_timing_threshold_is_selected_without_times(tmp_path) -> None:
    # 10 mV: no amplitude cut, a timing threshold of 15 mV
    _job(tmp_path, [[1.0]], 2, seed=9)

    rows = _run(tmp_path, 15, 0).columns

    assert rows["selected"].all()
    assert rows["amplitude"][:, 0] == pytest.approx(np.full(2, 10.0e-3))
    assert not rows["above"].any() and np.isnan(rows["ToA"]).all()


def test_area_is_of_the_lobe_that_holds_the_peak(tmp_path) -> None:
    # -120 mV for one ns, then an undershoot of +120 mV for one ns, on noise
    # far below them; the undershoot of a falling pulse is not its area
    node = tmp_path / "node"
    node.mkdir()
    rng = np.random.default_rng(10)
    samples = np.concatenate(
        [
            rng.normal(0.0, 1.0e-4, BEFORE),
            [0.0, -120.0e-3, 120.0e-3, 0.0],
            rng.normal(0.0, 1.0e-4, 50),
        ]
    )
    samples[BEFORE] = samples[BEFORE + 3] = (
        1.0e-3  # above the baseline on the far sides
    )
    append_waveforms(
        node / "readout.h5",
        ["top"],
        DT,
        BEFORE * DT,
        EventWaveforms(0, 0.0, np.array([samples])),
        pulse_edge=["falling"],
    )

    rows = _run(tmp_path, 50, 100).columns

    assert rows["area"][0, 0] == pytest.approx(120.0e-3 * DT, rel=0.01)


def test_fraction_outside_zero_to_one_is_refused(tmp_path) -> None:
    _job(tmp_path, [[1.0]], 1, seed=11)

    with pytest.raises(ValueError, match=r"fractions \[1.2\]: a constant fraction lies between 0 and 1"):
        _run(tmp_path, 3, 5, fractions=(0.5, 1.2))
    assert not (tmp_path / "node" / "reconstruction.h5").exists()


def test_rising_edge_takes_a_positive_pulse(tmp_path) -> None:
    starts = _job(tmp_path, [[-1.0]], 3, seed=12)  # the triangle upside up: +10 mV

    rows = _run(tmp_path, 3, 5, "rising").columns

    assert rows["selected"].all()
    assert rows["amplitude"][:, 0] == pytest.approx(np.full(3, 10.0e-3))
    assert rows["ToA"][:, 0] == pytest.approx(starts + 3.0e-9)


def test_centre_of_gravity_of_a_lopsided_pulse_is_not_its_peak(tmp_path) -> None:
    node = tmp_path / "node"
    node.mkdir()
    # 4, 10, 6, 4 mV above the 3 mV threshold in bins 1 ... 4 after the 200 before
    samples = np.concatenate(
        [np.zeros(BEFORE), -1.0e-3 * np.array([0.0, 4, 10, 6, 4, 2, 0, 0])]
    )
    append_waveforms(
        node / "readout.h5",
        ["top"],
        DT,
        BEFORE * DT,
        EventWaveforms(0, 0.0, np.array([samples])),
        pulse_edge=["falling"],
    )

    rows = _run(tmp_path, 3, 5).columns

    centres = (BEFORE + np.arange(1, 5) + 0.5) * DT
    assert rows["CoG"][0, 0] == pytest.approx(np.dot(centres, [4, 10, 6, 4]) / 24)
    assert rows["CoG"][0, 0] > (BEFORE + 2.5) * DT  # later than the peak


def test_without_an_edge_each_electrode_takes_the_one_the_readout_derives(tmp_path, capsys) -> None:
    # strip 0 falls by 10 mV, strip 1 rises by 5 mV
    _job(tmp_path, [[1.0, -0.5]], 2, seed=13)

    rows = _run(tmp_path, 3, 4, None).columns

    assert rows["amplitude"] == pytest.approx(np.tile([10.0e-3, 5.0e-3], (2, 1)))
    assert list(rows["cluster_size"]) == [2, 2]
    assert capsys.readouterr().out == ""


def test_given_edge_that_is_not_the_pulse_is_told_and_taken(tmp_path, capsys) -> None:
    _job(tmp_path, [[1.0, -0.5]], 2, seed=13)

    rows = _run(tmp_path, 3, 4, "falling").columns

    assert rows["amplitude"][:, 0] == pytest.approx(np.full(2, 10.0e-3))
    assert not rows["above"][:, 1].any()
    told = capsys.readouterr().out
    assert "edge falling given for strip_1, whose pulse is rising" in told and "strip_0" not in told


def test_event_holds_only_the_strips_it_has_a_signal_on(tmp_path) -> None:
    node = tmp_path / "node"
    node.mkdir()
    names = ["strip_0", "strip_1", "strip_2"]
    samples = np.concatenate([np.zeros(BEFORE), TRIANGLE])
    events = [
        EventWaveforms(0, 0.0, np.array([samples, 0.5 * samples]), ["strip_1", "strip_2"]),
        EventWaveforms(1, 0.0, np.zeros((0, len(samples))), []),  # no current, no waveform
    ]
    for event in events:
        append_waveforms(
            node / "readout.h5",
            names,
            DT,
            BEFORE * DT,
            event,
            pulse_edge=["falling"] * 3,
        )

    rows = _run(tmp_path, 3, 4, None).columns

    assert list(rows["event"]) == [0, 1]
    assert rows["traced"].tolist() == [[False, True, True], [False, False, False]]
    assert rows["amplitude"][0, 1:] == pytest.approx([10.0e-3, 5.0e-3])
    assert np.isnan(rows["amplitude"][0, 0]) and np.isnan(rows["amplitude"][1]).all()
    assert rows["selected"].tolist() == [True, False]
    assert list(rows["cluster_size"]) == [2, 0]
    assert rows["cluster_center"][0] == pytest.approx((1 * 10 + 2 * 5) / 15)


# Deliberate changes: the note removed, the electrode columns left
# one-dimensional, the check of an empty digitizer file removed.
def test_events_the_trigger_records_none_of_give_an_empty_table_and_a_note(tmp_path, capsys) -> None:
    node = tmp_path / "node"
    node.mkdir()
    _digitized(node / "digitizer.h5", {
        0: {"left": (0.0, 1.0), "right": (0.0, 0.5)},
        1: {"left": (0.5e-9, 1.0), "right": (0.5e-9, 0.5)},
        2: {"left": (1.0e-9, 1.0), "right": (1.0e-9, 0.5)},
    })
    _triggered(node / "trigger.h5", [], 3)

    event_table.reconstruct(
        node / "digitizer.h5", node / "trigger.h5", node / "reconstruction.h5",
        3.0, 5.0, FRACTIONS, None,
    )

    rows = read_event_table(node / "reconstruction.h5").columns
    assert rows["event"].shape == (0,)
    assert rows["amplitude"].shape == (0, 2)
    assert rows["CFD"].shape == (0, 2, len(FRACTIONS))
    assert (
        f"{node / 'trigger.h5'}: the trigger recorded 0 of 3 events: the event table is empty"
        in capsys.readouterr().out
    )


def test_a_digitizer_file_without_events_is_an_error(tmp_path) -> None:
    digitizer = tmp_path / "digitizer.h5"
    create_digitized(
        digitizer, ["left", "right"],
        DigitizerFileSettings(PERIOD, LSB, 0.0, BITS, 4, "toy", BEFORE * PERIOD, "config"),
        ["falling", "falling"],
    )
    _triggered(tmp_path / "trigger.h5", [], 0)

    with pytest.raises(ValueError) as error:
        event_table.reconstruct(
            digitizer, tmp_path / "trigger.h5", tmp_path / "reconstruction.h5",
            3.0, 5.0, FRACTIONS, None,
        )

    assert str(error.value) == f"{digitizer} holds no event"


# deliberate changes: 0 written for a ToT not measured, the print removed,
# the events counted that are not above threshold.
def test_events_whose_pulse_does_not_fall_have_no_ToT_and_are_counted(tmp_path, capsys) -> None:
    node = tmp_path / "node"
    node.mkdir()
    step = 1.0e-3 * np.array([0.0, 0, -2, -4, -6, -8, -10, -10, -10, -10, -10, -10, -10])
    for number, pulse in enumerate([TRIANGLE, step, 0.1 * TRIANGLE]):
        samples = np.concatenate([np.zeros(BEFORE), pulse])
        append_waveforms(
            node / "readout.h5",
            ["strip_0"],
            DT,
            BEFORE * DT,
            EventWaveforms(number, -BEFORE * DT, np.array([samples])),
            pulse_edge=["falling"],
        )

    rows = _run(tmp_path, 3, 5).columns

    assert rows["above"][:, 0].tolist() == [True, True, False]
    # 3 mV is crossed midway from bin 2 to 3 and from 9 to 10
    assert rows["ToT"][0, 0] == pytest.approx(7.0e-9, rel=1e-9, abs=0)
    assert np.isnan(rows["ToT"][1, 0]) and np.isnan(rows["ToT"][2, 0])
    assert (
        f"{tmp_path / 'node' / 'readout.h5'}: electrode strip_0: 1 of 2 "
        "events above threshold have no ToT: the pulse is above threshold at the "
        "start or the end of the record"
    ) in capsys.readouterr().out


def _pixel_geometry() -> dict:
    return {
        "det_name": "Pixel",
        "det_model": "pixel",
        "electrodes": "pixel",
        "x_ele_num": 2,
        "y_ele_num": 2,
        "p_x": 25.0,
        "p_y": 50.0,
        "l_x": 50.0,
        "l_y": 100.0,
        "l_z": 50.0,
        "default_dimension": 2,
        "bias": {"voltage": 100.0},
    }


def _setup_pixel_device(tmp_path, monkeypatch: pytest.MonkeyPatch, device: dict) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.chdir(tmp_path)
    project = tmp_path / device.get("det_name", "Pixel")
    project.mkdir(exist_ok=True)
    (project / "device.json").write_text(json.dumps(device), encoding="utf-8")


def _deposit_event(event: int, steps: list[tuple[str, float, float, float, float]]) -> EventDeposits:
    names, x, y, z, pairs = zip(*steps)
    return EventDeposits(
        event,
        list(names),
        list(x),
        list(y),
        list(z),
        [0.0] * len(steps),
        [1.0] * len(steps),
        list(pairs),
    )


def _spy_linear_hitmaps(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, type]]:
    captured: list[tuple[str, str, type]] = []
    real_save = figures.save

    def spy_save(figure, folder, name, *suffixes):
        if name == "hitmap":
            axis = figure.axes[0]
            mesh = axis.collections[0]
            captured.append((axis.get_xscale(), axis.get_yscale(), type(mesh.norm)))
        return real_save(figure, folder, name, *suffixes)

    monkeypatch.setattr(figures, "save", spy_save)
    return captured


@pytest.mark.parametrize("hits", ["deposit", "charge", "signal"])
def test_pixel_reconstruction_writes_linear_hitmap_for_single_and_multi_slot(
    tmp_path, monkeypatch: pytest.MonkeyPatch, hits: str
) -> None:
    captured = _spy_linear_hitmaps(monkeypatch)
    device = _pixel_geometry()
    _setup_pixel_device(tmp_path, monkeypatch, device)
    node = tmp_path / "node"
    node.mkdir()
    names = ["p0", "p1", "p2", "p3"]

    if hits == "deposit":
        write_deposits(
            node / "deposit.h5",
            Deposits(
                2,
                {},
                "any",
                None,
                [
                    _deposit_event(1, [("Device", 10.0, 20.0, 5.0, 50.0)]),
                    _deposit_event(2, [("dut1", 30.0, 70.0, 5.0, 50.0)]),
                ],
            ),
        )
    elif hits == "charge":
        charge = np.array([0.0, 0.0, -3.0e-15, 0.0])
        for suffix in ("", ".dut1"):
            append_currents(
                node / f"current{suffix}.h5",
                names,
                1e-10,
                EventCurrents(1, 0.0, np.zeros((4, 1)), charge, 1.0),
            )
    else:
        for suffix in ("", ".dut1"):
            _digitized(
                node / f"digitizer{suffix}.h5",
                {1: {"p0": (0.0, 1.0), "p1": (0.0, 0.0), "p2": (0.0, 0.0), "p3": (0.0, 0.0)}},
                names,
                offset=-0.5 * LSB,
            )
            _triggered(node / f"trigger{suffix}.h5", [1], 1)

    single_kwargs = {
        "_node_paths": dict.fromkeys(("deposit", "current", "digitizer", "trigger", "reconstruction"), str(node)),
        "det_name": "Pixel",
        "_files": {"device": device},
        "charge_threshold_fC": 0.5,
        "seed_charge_threshold_fC": 2.0,
        "threshold": 3.0,
        "amplitude_threshold": 5.0,
        "fractions": FRACTIONS,
        "edge": None,
    }
    assert reconstruction.run(single_kwargs, hits=hits) is None
    assert (node / "plots" / "hitmap.png").is_file() and (node / "plots" / "hitmap.png").stat().st_size > 0
    assert (node / "plots" / "hitmap.pdf").is_file() and (node / "plots" / "hitmap.pdf").stat().st_size > 0

    multi_kwargs = {
        **single_kwargs,
        "_node_paths": {
            "deposit": str(node),
            "current.dut1": str(node),
            "digitizer.dut1": str(node),
            "trigger.dut1": str(node),
            "reconstruction.dut1": str(node),
        },
    }
    assert reconstruction.run(multi_kwargs, position="dut1", slot="dut1", hits=hits) is None
    assert (node / "plots" / "hitmap_dut1.png").is_file() and (node / "plots" / "hitmap_dut1.png").stat().st_size > 0
    assert (node / "plots" / "hitmap_dut1.pdf").is_file() and (node / "plots" / "hitmap_dut1.pdf").stat().st_size > 0

    assert captured == [("linear", "linear", matplotlib.colors.Normalize)] * 2


def test_pixel_reconstruction_skips_hitmap_without_single_cluster_events(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    device = _pixel_geometry()
    # Zero clusters (pairs == 0) and two separate clusters: use 3x1 pixels so (0,0) and (2,0) are separated.
    separated = {**device, "x_ele_num": 3, "y_ele_num": 1, "l_x": 75.0, "l_y": 50.0}
    _setup_pixel_device(tmp_path, monkeypatch, separated)
    node = tmp_path / "node"
    node.mkdir()
    write_deposits(
        node / "deposit.h5",
        Deposits(
            2,
            {},
            "any",
            None,
            [
                _deposit_event(1, [("Device", 10.0, 20.0, 5.0, 0.0)]),
                _deposit_event(2, [("Device", 10.0, 20.0, 5.0, 50.0), ("Device", 60.0, 20.0, 5.0, 50.0)]),
            ],
        ),
    )
    kwargs = {
        "_node_paths": {"deposit": str(node), "reconstruction": str(node)},
        "det_name": "Pixel",
        "_files": {"device": separated},
    }
    assert reconstruction.run(kwargs, hits="deposit") is None
    assert read_event_table(node / "reconstruction.h5").columns["clusters"].tolist() == [0, 2]
    assert not (node / "plots").exists()


def test_non_pixel_resistive_and_plain_signal_skip_hitmap(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    resistive = device_json("LBNL-SiC-AC-LGAD")
    for label, device, hits, names in (
        ("resistive", resistive, "signal", list(resistive["resistive_layer"]["pads"])),
        ("plain_signal", _pixel_geometry(), None, ["p0", "p1", "p2", "p3"]),
    ):
        _setup_pixel_device(tmp_path, monkeypatch, device)
        node = tmp_path / label
        node.mkdir()
        _digitized(
            node / "digitizer.h5",
            {1: {name: (0.0, float(i == 0)) for i, name in enumerate(names)}},
            names,
            offset=-0.5 * LSB,
        )
        _triggered(node / "trigger.h5", [1], 1)
        kwargs = {
            "_node_paths": dict.fromkeys(("digitizer", "trigger", "reconstruction"), str(node)),
            "det_name": device["det_name"],
            "_files": {"device": device},
            "threshold": 3.0,
            "amplitude_threshold": 5.0,
            "fractions": FRACTIONS,
            "edge": None,
        }
        assert reconstruction.run(kwargs, hits=hits) is None
        assert not (node / "plots").exists()


def test_pixel_hitmap_normalizes_uppercase_and_hyphen_positions_without_collision(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    device = _pixel_geometry()
    _setup_pixel_device(tmp_path, monkeypatch, device)
    node = tmp_path / "node"
    node.mkdir()
    write_deposits(
        node / "deposit.h5",
        Deposits(
            1,
            {},
            "any",
            None,
            [
                _deposit_event(
                    1,
                    [
                        ("DUT", 10.0, 20.0, 5.0, 100.0),
                        ("dut", 10.0, 20.0, 5.0, 100.0),
                        ("dut-1", 10.0, 20.0, 5.0, 100.0),
                    ],
                )
            ],
        ),
    )
    for pos in ("dut", "DUT", "dut-1"):
        kwargs = {
            "_node_paths": {"deposit": str(node), f"reconstruction.{pos}": str(node)},
            "det_name": "Pixel",
            "_files": {"device": device},
        }
        assert reconstruction.run(kwargs, position=pos, slot=pos, hits="deposit") is None
    pngs = sorted(p.name for p in (node / "plots").glob("hitmap_*.png"))
    assert len(pngs) == 3
    assert "hitmap_dut.png" in pngs
    assert any(name.startswith("hitmap_dut_") and name != "hitmap_dut.png" for name in pngs)
    assert any(name.startswith("hitmap_dut_1_") for name in pngs)


def test_strip_device_skips_hitmap(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    strip = {
        "det_name": "Strip",
        "l_x": 120.0,
        "l_y": 80.0,
        "l_z": 10.0,
        "default_dimension": 1,
        "bias": {"voltage": 0.0},
        "electrodes": "strip",
        "read_ele_num": 2,
        "p_x": 40.0,
    }
    _setup_pixel_device(tmp_path, monkeypatch, strip)
    node = tmp_path / "strip_node"
    node.mkdir()
    _digitized(
        node / "digitizer.h5",
        {1: {"left": (0.0, 1.0), "right": (0.0, 0.5)}},
        ["left", "right"],
        offset=-0.5 * LSB,
    )
    _triggered(node / "trigger.h5", [1], 1)
    kwargs = {
        "_node_paths": dict.fromkeys(("digitizer", "trigger", "reconstruction"), str(node)),
        "det_name": "Strip",
        "_files": {"device": strip},
        "threshold": 0.0,
        "amplitude_threshold": 0.0,
        "fractions": FRACTIONS,
        "edge": None,
    }
    assert reconstruction.run(kwargs) is None
    assert not (node / "plots").exists()

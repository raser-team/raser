import json

import numpy as np
import pytest

from raser.core.current.currents import CurrentsWriter, EventCurrents, append_currents
from raser.core.device.build_device import Detector, device_file
from raser.core.field.circuit_parameters import device_circuit
from raser.core.field.circuit_parameters import device_grid
from raser.core.field.circuit_parameters import device_row
from raser.core.field.circuit_parameters import part_of_row
from raser.core.field.device_circuit import planar_circuit, side_by_side
from raser.core.readout import job
from raser.core.readout.circuit import named_chain
from raser.core.readout.job import LOWEST_NOISE_HZ, noise_spectra, write_waveforms
from raser.core.readout.waveforms import read_circuit_values, read_noise_spectra, read_waveforms

pytestmark = pytest.mark.ngspice

DT_S = 5e-12
# a wire on a 50 Ohm load: the 10 pF device sees the load
CHAIN = {
    "stages": {
        "wire": {
            "ports": {"in": "a", "out": "b"},
            "elements": {"R1": {"between": ["a", "b"], "ohm": 1e-6}},
        }
    },
    "load": {
        "ports": {"in": "a"},
        "elements": {"R1": {"between": ["a", "0"], "ohm": 50.0}},
    },
}


def _step_event(event, t0, bins, current_a):
    """A current that starts at t = 0 and stays, on bins that start at t0."""
    times = t0 + (np.arange(bins) + 0.5) * DT_S
    current = np.where(times > 0, current_a, 0.0)[None, :]
    return times, EventCurrents(event, t0, current, np.zeros(1), 0.0)


# a 50 Ohm resistor of a device at 254 K beside the 50 Ohm termination at the
# circuit temperature, 300.15 K, both across the output: at 1 kHz, where no
# capacitance matters, sqrt(k 50 Ohm (254 K + 300.15 K))
COLD_50_OHM_V = 0.61850076e-9


def _at_254_k(name, **keys):
    """A device of the library at 254 K, with some keys of its file replaced."""
    content = json.loads(device_file(name).read_text(encoding="utf-8"))
    if keys.get("electrodes") == "pixel":
        content.pop("read_ele_num")
    return Detector(name, {**content, "temperature": 254.0, **keys})


def _noise_at_1_khz(circuit):
    _, density = noise_spectra(named_chain("Termination50"), circuit, 1e3, 1e4)
    return density[0, 0]


def test_noise_of_a_bias_resistor_is_at_the_device_temperature():
    my_d = _at_254_k("HPK-Si-PiN", capacitance_pF=10.0, bias_resistance_ohm=50.0)

    circuit, _ = device_circuit(my_d, ["top"])

    assert _noise_at_1_khz(circuit) == pytest.approx(COLD_50_OHM_V, rel=1e-6, abs=0)


# from the ground contact on RC node 0 to the strip on the RC nodes 2 to 4 the
# layer has the width of one RC node, 0.01 squares, when the strip touches it,
# and of one and a half when it is coupled through a dielectric, here of so
# large a permittivity that it is a short at 1 kHz
@pytest.mark.parametrize(
    "layer",
    [
        {"sheet_resistance": 5000.0},
        {
            "sheet_resistance": 10000.0 / 3,
            "coupling": {"thickness": 1.0, "permittivity": 1e13},
        },
    ],
    ids=["in contact", "coupled"],
)
def test_noise_of_a_resistive_row_is_at_the_device_temperature(layer):
    my_d = _at_254_k(
        "SiC_DC-RSD_strip",
        p_x=10,
        l_y=1000,
        capacitance_pF=0.0123,
        resistive_layer={"strips": {"pad": [2, 4]}, "grounded": {"end": [0, 0]}, **layer},
    )

    circuit, _ = device_row(my_d, [f"n{k}" for k in range(8)])

    assert _noise_at_1_khz(circuit) == pytest.approx(COLD_50_OHM_V, rel=1e-6, abs=0)


def test_noise_of_a_resistive_grid_is_at_the_device_temperature():
    # from the pad to the ground contact on the opposite corner there are two
    # ways, each half a square along x and half a square along y: 50 Ohm in all
    # at 100 Ohm a square
    my_d = _at_254_k(
        "SiC_DC-RSD_strip",
        electrodes="pixel",
        p_x=100,
        p_y=100,
        x_ele_num=2,
        y_ele_num=2,
        capacitance_pF=0.1,
        resistive_layer={
            "sheet_resistance": 100.0,
            "pads": {"pad": [0, 0, 0, 0]},
            "grounded": {"corner": [[1, 1, 1, 1]]},
        },
    )

    circuit, _ = device_grid(my_d, ["a", "b", "c", "d"])

    assert _noise_at_1_khz(circuit) == pytest.approx(COLD_50_OHM_V, rel=1e-6, abs=0)


def test_noise_of_an_undepleted_layer_is_at_the_device_temperature():
    # a depleted layer of 1 F is a short at 1 kHz: the output sees the
    # resistance of the undepleted layer
    my_d = _at_254_k("HPK-Si-PiN", capacitance_pF=1e12)

    circuit, _ = device_circuit(my_d, ["top"], solved_undepleted=(50.0, 1e-12))

    assert _noise_at_1_khz(circuit) == pytest.approx(COLD_50_OHM_V, rel=1e-6, abs=0)


def test_device_at_the_circuit_temperature_has_the_noise_of_one_without_a_temperature():
    spectra = [
        noise_spectra(
            named_chain("Termination50"),
            planar_circuit(
                "top", 10e-12, bias_resistance_ohm=50, temperature_k=temperature_k
            ),
            1e3,
            1e10,
        )[1]
        for temperature_k in (300.15, None)
    ]

    assert np.array_equal(*spectra)


def test_each_event_of_the_currents_file_gets_its_waveform(tmp_path):
    currents_path = tmp_path / "currents_0.h5"
    waveforms_path = tmp_path / "waveforms_0.h5"
    first_times, first = _step_event(4, -1.0e-9, 1000, 1e-6)
    second_times, second = _step_event(9, -0.5e-9, 600, -3e-6)
    append_currents(currents_path, ["top"], DT_S, first)
    append_currents(currents_path, ["top"], DT_S, second)
    circuit = planar_circuit("top", 10e-12)

    values = {
        "junction_capacitance": {
            "farad": {"top": 10e-12},
            "from": "device file",
        }
    }

    write_waveforms(
        currents_path, waveforms_path, CHAIN, circuit, None, None, pulse_edge=["rising"],
        pre_window_s=0.0,
        post_window_s=0.0,
    )
    assert read_circuit_values(waveforms_path) is None
    # a second start of the job replaces the file instead of adding to it
    write_waveforms(
        currents_path, waveforms_path, CHAIN, circuit, None, None, values, ["rising"],
        pre_window_s=0.0,
        post_window_s=0.0,
    )
    waveforms = read_waveforms(waveforms_path)

    assert read_circuit_values(waveforms_path) == values

    assert waveforms.electrodes == ["top"]
    assert waveforms.dt == DT_S
    assert [record.event for record in waveforms.events] == [4, 9]
    assert [record.t0 for record in waveforms.events] == [-1.0e-9, -0.5e-9]
    for record, times, current_a in (
        (waveforms.events[0], first_times, 1e-6),
        (waveforms.events[1], second_times, -3e-6),
    ):
        after = np.clip(times, 0, None)
        expected = current_a * 50.0 * (1 - np.exp(-after / (50.0 * 10e-12)))
        off_the_jump = (times < 0) | (times > DT_S)
        assert record.voltage.shape == (1, 1000)
        assert record.voltage[0, : times.size][off_the_jump] == pytest.approx(
            expected[off_the_jump], abs=2e-7
        )


def _pulsed_events(path, electrodes, events, bins):
    """Events with 1 fC on every electrode in the first bins, so that every
    output is stored."""
    count = len(electrodes)
    current = np.zeros((count, bins))
    current[:, :4] = 1e-15 / (4 * DT_S)
    for event in range(events):
        append_currents(
            path,
            electrodes,
            DT_S,
            EventCurrents(event, 0.0, current, current.sum(axis=1) * DT_S, 0.0),
        )


def _noise(tmp_path, currents_path, circuit, seed, edges):
    """The noise of every event, shape (events, outputs, bins): what the seed
    adds to the waveforms without noise."""

    def voltages(seed):
        path = tmp_path / f"waveforms_{seed}.h5"
        write_waveforms(currents_path, path, CHAIN, circuit, seed, None, pulse_edge=edges, pre_window_s=0.0, post_window_s=0.0)
        return np.array([record.voltage for record in read_waveforms(path).events])

    return voltages(seed) - voltages(None)


def test_noise_of_the_circuit_is_added_to_every_event(tmp_path):
    # the noise of the 50 Ohm load on the 10 pF device, whose rms is
    # sqrt(k T / C) at 300.15 K
    currents_path = tmp_path / "currents_0.h5"
    _pulsed_events(currents_path, ["top"], 10, 2000)
    circuit = planar_circuit("top", 10e-12)

    def noise(seed):
        return _noise(tmp_path, currents_path, circuit, seed, ["rising"])[:, 0]

    first = noise(3)

    assert first.std() == pytest.approx(
        np.sqrt(1.380649e-23 * 300.15 / 10e-12), rel=0.15
    )
    # each event has its own noise, the seed fixes all of it; that the
    # noise of events and outputs has nothing in common is tested on a row
    assert not np.array_equal(first[0], first[1])
    np.testing.assert_array_equal(noise(3), first)
    assert not np.array_equal(noise(4), first)


# Deliberate changes, each red: the file created only with the first event;
# the spectra written only when there are events.
def test_a_currents_file_without_events_gets_the_outputs_and_noise_spectra_of_its_circuit(tmp_path):
    currents_path = tmp_path / "currents_0.h5"
    with CurrentsWriter(currents_path, ["top"], DT_S) as writer:
        writer.create()
    waveforms_path = tmp_path / "waveforms_0.h5"

    write_waveforms(
        currents_path, waveforms_path, CHAIN, planar_circuit("top", 10e-12), 3, None,
        pulse_edge=["rising"], pre_window_s=0.0, post_window_s=0.0,
    )

    waveforms = read_waveforms(waveforms_path)
    assert waveforms.electrodes == ["top"] and waveforms.events == []
    frequencies, density = read_noise_spectra(waveforms_path)
    # the 50 Ohm load at 300.15 K, at 1 kHz where the 10 pF is open
    assert (frequencies[0], density[0, 0]) == pytest.approx((LOWEST_NOISE_HZ, np.sqrt(4 * 1.380649e-23 * 300.15 * 50.0)), rel=0.01)


def test_outputs_that_differ_each_have_the_noise_of_their_own_circuit(tmp_path):
    currents_path = tmp_path / "currents_0.h5"
    _pulsed_events(currents_path, ["small", "large"], 10, 2000)
    circuit = side_by_side(
        [planar_circuit("small", 10e-12), planar_circuit("large", 40e-12)]
    )

    voltage = _noise(tmp_path, currents_path, circuit, 5, ["rising"] * 2)

    k_t = 1.380649e-23 * 300.15
    assert voltage[:, 0].std() == pytest.approx(np.sqrt(k_t / 10e-12), rel=0.15)
    assert voltage[:, 1].std() == pytest.approx(np.sqrt(k_t / 40e-12), rel=0.15)


def _row_of_six():
    """Six strips 1 cm long of ITk-Si-strip, coupled to the strips two
    places away: 1 pF in all, 0.6 pF to the nearest two, 0.2 pF to the next
    two, per cm. The circuit of each strip, and the groups of alike ones."""
    content = json.loads(device_file("ITk-Si-strip").read_text(encoding="utf-8"))
    my_d = Detector("ITk-Si-strip", {**content, "read_ele_num": 6, "l_y": 10000})
    row = {
        "unit": "F/cm",
        "of": "top",
        "total": 1.0e-12,
        "to": {"neighbour1": 0.6e-12, "neighbour2": 0.2e-12, "bot": 0.2e-12},
        "neighbours_coupled": 2,
    }
    names = [f"top{k}" for k in range(1, 7)]
    circuit, _ = device_circuit(my_d, names, row=row)
    return names, circuit


@pytest.mark.parametrize(
    "chain", [CHAIN, named_chain("SantaCruz+Gali52+Termination50")]
)
def test_each_strip_of_a_row_has_the_noise_of_its_own_place(chain, monkeypatch):
    # the strips at the ends and next to them lack neighbours: three
    # spectra, each that of every strip of its group
    names, circuit = _row_of_six()
    analysed = []
    spectrum = job.output_noise_spectrum

    def counted(chain, circuit, lowest_hz, highest_hz, outputs=None):
        analysed.append(outputs)
        return spectrum(chain, circuit, lowest_hz, highest_hz, outputs)

    monkeypatch.setattr(job, "output_noise_spectrum", counted)

    frequencies, shared = noise_spectra(chain, circuit, 1e3, 1e11)
    _, own = spectrum(chain, circuit, 1e3, 1e11)

    assert circuit.alike == (("top1", "top6"), ("top2", "top5"), ("top3", "top4"))
    assert len(analysed[0]) == 3
    np.testing.assert_allclose(shared, own, rtol=1e-6)
    # the ends do differ from the middle
    assert not np.allclose(own[0], own[2], rtol=1e-3, atol=0)


def test_every_strip_draws_noise_of_its_own(tmp_path):
    names, circuit = _row_of_six()
    currents_path = tmp_path / "currents_0.h5"
    _pulsed_events(currents_path, names, 40, 400)

    voltage = _noise(tmp_path, currents_path, circuit, 5, ["rising"] * 6)

    # at one time, across the 40 events: no two strips alike
    at_once = voltage[:, :, 200]
    correlation = np.corrcoef(at_once.T)
    assert np.max(np.abs(correlation - np.eye(6))) < 0.5
    frequencies, densities = noise_spectra(CHAIN, circuit, LOWEST_NOISE_HZ, 0.5 / DT_S)
    power = np.sum(
        (densities[:, 1:] ** 2 + densities[:, :-1] ** 2) / 2 * np.diff(frequencies),
        axis=1,
    )
    assert voltage.std(axis=(0, 2)) == pytest.approx(np.sqrt(power), rel=0.2)


def _row_of(count):
    """A row of `count` strips 1 cm long of ITk-Si-strip, coupled one place
    away: 1 pF in all, 0.6 pF to the nearest two, per cm."""
    content = json.loads(device_file("ITk-Si-strip").read_text(encoding="utf-8"))
    my_d = Detector("ITk-Si-strip", {**content, "read_ele_num": count, "l_y": 10000})
    row = {
        "unit": "F/cm",
        "of": "top",
        "total": 1.0e-12,
        "to": {"neighbour1": 0.6e-12, "bot": 0.4e-12},
        "neighbours_coupled": 1,
    }
    return my_d, [f"top{k}" for k in range(1, count + 1)], row


def test_part_of_a_row_is_the_strips_hit_and_its_margin_as_far_as_the_row_goes():
    my_d, names, row = _row_of(15)

    assert list(part_of_row(my_d, names, ["top8"], 2, row=row).outputs) == names[5:10]
    # two strips hit, one near an end, named in any order: up to the end,
    # and all between
    assert (
        list(part_of_row(my_d, names, ["top10", "top2"], 2, row=row).outputs)
        == (names[0:12])
    )


def test_row_holds_in_each_event_only_the_strips_the_charge_reaches(tmp_path):
    # 1 fC on the middle one of 41 strips, then an event without current;
    # the part grows from one strip on each side until what reaches its ends
    # is below a thousandth
    my_d, names, row = _row_of(41)
    circuit, _ = device_circuit(my_d, names, row=row)
    current = np.zeros((41, 600))
    current[20, 20:40] = 1e-15 / (20 * DT_S)
    currents_path = tmp_path / "currents_0.h5"
    for number, event_current in ((0, current), (1, np.zeros_like(current))):
        append_currents(
            currents_path,
            names,
            DT_S,
            EventCurrents(
                number, 0.0, event_current, event_current.sum(axis=1) * DT_S, 0.0
            ),
        )

    def read(path, seed=None, **part):
        write_waveforms(
            currents_path,
            path,
            CHAIN,
            circuit,
            seed,
            None,
            pulse_edge=["rising"] * 41,
            **part,
            pre_window_s=0.0,
            post_window_s=0.0,
        )
        return read_waveforms(path).events

    def part_of(hit, margin):
        return part_of_row(my_d, names, hit, margin, row=row)

    whole = read(tmp_path / "whole.h5")[0]
    hit, quiet = read(tmp_path / "part.h5", part_of=part_of)

    # solved whole or in a part, the strips stored are the same: those the
    # charge reaches by a thousandth of the strip hit, not the whole row
    assert hit.electrodes == whole.electrodes
    first, last = names.index(hit.electrodes[0]), names.index(hit.electrodes[-1])
    assert hit.electrodes == names[first : last + 1]
    assert first < 19 and last > 21 and last - first + 1 < 41
    # each strip of it as in the whole row
    peak = np.abs(whole.voltage).max()
    assert np.abs(hit.voltage - whole.voltage).max() < 1e-3 * peak
    linear, empty = read(tmp_path / "linear.h5", part_of=part_of, small_signal=True)
    assert linear.electrodes == hit.electrodes
    assert np.abs(linear.voltage - hit.voltage).max() < 1e-3 * peak
    assert empty.electrodes == [] and empty.voltage.shape == (0, 800)
    # the event without current has no waveforms, not even noise
    assert quiet.electrodes == [] and quiet.voltage.shape == (0, 800)
    noisy, quiet = read(tmp_path / "noisy.h5", seed=3, part_of=part_of)
    assert noisy.electrodes == hit.electrodes and quiet.electrodes == []
    # every strip stored has its noise
    assert np.all((noisy.voltage - hit.voltage).std(axis=1) > 0.1 * peak / 50)


def test_currents_in_another_order_than_the_row_are_solved_where_they_are(tmp_path):
    # the file names the strips from the last to the first; 1 fC on top25,
    # the 17th in the file
    my_d, names, row = _row_of(41)
    circuit, _ = device_circuit(my_d, names, row=row)
    in_file = names[::-1]
    current = np.zeros((41, 400))
    current[in_file.index("top25"), 20:40] = 1e-15 / (20 * DT_S)
    currents_path = tmp_path / "currents_0.h5"
    append_currents(
        currents_path,
        in_file,
        DT_S,
        EventCurrents(0, 0.0, current, current.sum(axis=1) * DT_S, 0.0),
    )

    asked = []

    def part_of(hit, margin):
        asked.append(list(hit))
        return part_of_row(my_d, names, hit, margin, row=row)

    path = tmp_path / "readout_0.h5"
    write_waveforms(
        currents_path,
        path,
        CHAIN,
        circuit,
        None,
        None,
        pulse_edge=["rising"] * 41,
        part_of=part_of,
        pre_window_s=0.0,
        post_window_s=0.0,
    )
    event = read_waveforms(path).events[0]

    # the part is asked around the strip by its name, wherever the file has it
    assert asked[0] == ["top25"]
    assert "top25" in event.electrodes and len(event.electrodes) < 41
    place = np.argmax(np.abs(event.voltage).max(axis=1))
    assert event.electrodes[place] == "top25"


def _stored(tmp_path, my_d, names, row, current, part=True):
    """The strips stored of one event with `current`, solved in parts or
    whole, the widest part solved, and their voltages."""
    circuit, _ = device_circuit(my_d, names, row=row)
    currents_path = tmp_path / "currents_0.h5"
    currents_path.unlink(missing_ok=True)
    append_currents(
        currents_path,
        names,
        DT_S,
        EventCurrents(0, 0.0, current, current.sum(axis=1) * DT_S, 0.0),
    )
    widest = []

    def part_of(hit, margin):
        circuit = part_of_row(my_d, names, hit, margin, row=row)
        widest.append(len(circuit.outputs))
        return circuit

    path = tmp_path / "readout_0.h5"
    path.unlink(missing_ok=True)
    write_waveforms(
        currents_path,
        path,
        CHAIN,
        circuit,
        None,
        None,
        pulse_edge=["rising"] * len(names),
        part_of=part_of if part else None,
        pre_window_s=0.0,
        post_window_s=0.0,
    )
    event = read_waveforms(path).events[0]
    return event.electrodes, max(widest, default=len(names)), event.voltage


def test_strips_coupled_two_places_away_are_reached_though_the_next_are_not(tmp_path):
    # the nearest strips barely coupled, those two places away strongly: the
    # charge skips a strip, which a part judged by its ends would miss
    content = json.loads(device_file("ITk-Si-strip").read_text(encoding="utf-8"))
    my_d = Detector("ITk-Si-strip", {**content, "read_ele_num": 21, "l_y": 10000})
    names = [f"top{k}" for k in range(1, 22)]
    row = {
        "unit": "F/cm",
        "of": "top",
        "total": 1.0e-12,
        "to": {"neighbour1": 1e-17, "neighbour2": 0.8e-12, "bot": 0.2e-12},
        "neighbours_coupled": 2,
    }
    current = np.zeros((21, 400))
    current[10, 20:40] = 1e-15 / (20 * DT_S)

    in_part, _, part = _stored(tmp_path, my_d, names, row, current)
    whole_names, _, whole = _stored(tmp_path, my_d, names, row, current, part=False)

    assert {"top9", "top13"} <= set(in_part)
    assert in_part == whole_names
    assert np.abs(part - whole).max() < 1e-3 * np.abs(whole).max()


def test_part_at_the_end_of_a_row_grows_only_inwards(tmp_path):
    # 1 fC on the first of 41 strips: the end of the row is no reason to
    # widen, and the part stays well short of the row
    my_d, names, row = _row_of(41)
    current = np.zeros((41, 400))
    current[0, 20:40] = 1e-15 / (20 * DT_S)

    in_part, widest, part = _stored(tmp_path, my_d, names, row, current)
    whole_names, _, whole = _stored(tmp_path, my_d, names, row, current, part=False)

    assert widest < 41
    assert in_part == whole_names and in_part[0] == "top1"
    assert np.abs(part - whole).max() < 1e-3 * np.abs(whole).max()


def test_quiet_strips_between_two_hits_are_not_stored(tmp_path):
    my_d, names, row = _row_of(41)
    current = np.zeros((41, 400))
    current[[5, 35], 20:40] = 1e-15 / (20 * DT_S)

    in_part, _, _ = _stored(tmp_path, my_d, names, row, current)

    assert {"top6", "top36"} <= set(in_part)
    assert "top21" not in in_part


def test_noise_of_a_strip_is_its_own_whatever_else_the_file_holds(tmp_path):
    # 1 fC on top10 alone, or on top9 too, after an event or not: the noise
    # of top12 in the event 7 is the same
    my_d, names, row = _row_of(21)
    circuit, _ = device_circuit(my_d, names, row=row)
    alone = np.zeros((21, 400))
    alone[9, 20:40] = 1e-15 / (20 * DT_S)
    both = alone.copy()
    both[8, 20:40] = 1e-15 / (20 * DT_S)

    def noise_of_top12(name, events):
        currents_path = tmp_path / f"currents_{name}.h5"
        for number, current in events:
            append_currents(
                currents_path,
                names,
                DT_S,
                EventCurrents(number, 0.0, current, current.sum(axis=1) * DT_S, 0.0),
            )

        def voltage(seed):
            path = tmp_path / f"readout_{name}_{seed}.h5"
            write_waveforms(
                currents_path,
                path,
                CHAIN,
                circuit,
                seed,
                None,
                pulse_edge=["rising"] * 21,
                part_of=lambda hit, margin: part_of_row(
                    my_d, names, hit, margin, row=row
                ),
                pre_window_s=0.0,
                post_window_s=0.0,
            )
            event = read_waveforms(path).events[-1]
            return event.voltage[event.electrodes.index("top12")]

        return voltage(3) - voltage(None)

    first = noise_of_top12("alone", [(7, alone)])

    assert np.std(first) > 0
    # the same draws; what differs is the rounding of the signal taken off
    np.testing.assert_allclose(
        noise_of_top12("both", [(7, both)]), first, rtol=1e-9, atol=1e-18
    )
    np.testing.assert_allclose(
        noise_of_top12("after", [(6, both), (7, alone)]), first, rtol=1e-9, atol=1e-18
    )

import h5py
import numpy as np
import pytest

from raser.core.current.currents import CurrentsWriter, EventCurrents
from raser.core.field.device_circuit import DeviceCircuit, planar_circuit
from raser.core.readout import job
from raser.core.readout.circuit import named_chain
from raser.core.readout.network import write_network_file
from raser.core.readout.waveforms import EventWaveforms
from raser.core.readout.waveforms import append_waveforms
from raser.core.readout.waveforms import create_waveforms
from raser.core.readout.waveforms import read_circuit_values
from raser.core.readout.waveforms import read_waveforms
from raser.core.readout.waveforms import write_noise_spectra


@pytest.mark.parametrize("via_job", [False, True])
def test_large_electrode_list_keeps_the_sparse_trace_on_its_channel(tmp_path, via_job):
    path = tmp_path / "readout.h5"
    names = [f"top{i}" for i in range(5120)]
    edges = ["falling", "rising"] * (len(names) // 2)
    values = {"junction_capacitance": {"farad": dict.fromkeys(names, 1e-12)}}
    dt = 5e-12
    if via_job:
        source = tmp_path / "current.h5"
        with CurrentsWriter(source, names, dt) as writer:
            writer.create()
        circuit = DeviceCircuit((), {n: ("0", n) for n in names}, {n: n for n in names})
        job.write_waveforms(
            source,
            path,
            named_chain("Termination50"),
            circuit,
            None,
            None,
            circuit_values=values,
            pulse_edge=edges,
            pre_window_s=0.0,
            post_window_s=0.0,
        )
        assert read_waveforms(path).events == []

    trace = EventWaveforms(7, 0.0, np.array([[0.0, 5e-5]]), names[-1:])
    append_waveforms(path, names, dt, 0.0, trace, values, edges)
    result = read_waveforms(path)
    assert result.electrodes == names and result.pulse_edge == edges
    assert read_circuit_values(path) == values
    (stored,) = result.events
    assert stored.electrodes == names[-1:]
    np.testing.assert_array_equal(stored.voltage, trace.voltage)


def test_large_network_keeps_the_output_order(tmp_path):
    path = tmp_path / "network.h5"
    names = [f"out{i}" for i in range(5120)]
    voltage = np.arange(len(names), dtype=float).reshape(1, -1, 1) * 1e-6
    write_network_file(path, [[0.0, 0.0]], voltage, names, {})
    with h5py.File(path) as file:
        assert file.attrs["electrodes"].tolist() == names
        np.testing.assert_array_equal(file["voltage"][()], voltage)


def test_public_writers_require_paths_and_leave_open_files_untouched(tmp_path):
    record = EventWaveforms(7, 0.0, np.array([[5e-5]]))
    with h5py.File(tmp_path / "readout.h5", "w") as file:
        with pytest.raises(TypeError):
            create_waveforms(file, ["top"], 5e-12, 0.0)
        with pytest.raises(TypeError):
            append_waveforms(file, ["top"], 5e-12, 0.0, record)
        with pytest.raises(TypeError):
            write_noise_spectra(file, [1e3], [[1e-10]])
        assert file.id.valid and len(file) == len(file.attrs) == 0


def test_job_opens_output_once_and_matches_individual_appends(tmp_path, monkeypatch):
    path = tmp_path / "readout.h5"
    source = tmp_path / "current.h5"
    reference = tmp_path / "reference.h5"
    dt = 5e-12
    pulses = [np.array([[1e-6, 0.0]]), np.zeros((1, 3)), np.array([[-1e-6]])]
    with CurrentsWriter(source, ["top"], dt) as writer:
        for n, current in enumerate(pulses):
            writer.append(EventCurrents(n, 0.0, current, current.sum(axis=1) * dt, 0))

    spectra = (np.array([1e3, 0.5 / dt]), np.zeros((1, 2)))
    monkeypatch.setattr(job, "noise_spectra", lambda *args: spectra)
    monkeypatch.setattr(job, "solve", lambda *args, **kwargs: 50 * args[3])
    opens = []
    original = h5py.File.__init__

    def counted(self, name, *args, **kwargs):
        if str(name) == str(path):
            opens.append(name)
        original(self, name, *args, **kwargs)

    monkeypatch.setattr(h5py.File, "__init__", counted)
    job.write_waveforms(
        source,
        path,
        named_chain("Termination50"),
        planar_circuit("top", 1e-12),
        3,
        None,
        pulse_edge=["falling"],
        pre_window_s=0.0,
        post_window_s=0.0,
    )
    assert len(opens) == 1
    for n, pulse in enumerate(pulses):
        # The longest input is 15 ps, so even the miss uses a 20 ps record.
        voltage = np.zeros((int(pulse.any()), 4))
        if pulse.any():
            voltage[:, : pulse.shape[1]] = 50 * pulse
        record = EventWaveforms(n, 0.0, voltage, ["top"] if pulse.any() else [])
        append_waveforms(reference, ["top"], dt, 0.0, record, pulse_edge=["falling"])
    write_noise_spectra(reference, *spectra)
    with h5py.File(path) as got, h5py.File(reference) as expected:
        assert set(got.attrs) == set(expected.attrs)
        for key in expected.attrs:
            np.testing.assert_array_equal(got.attrs[key], expected.attrs[key])
        # the ENC is written by the job alone
        assert set(got) == set(expected) | {"enc", "enc_index", "enc_injection"}
        for key in expected:
            assert got[key].dtype == expected[key].dtype
            assert got[key].compression == expected[key].compression
            assert got[key][()].tobytes() == expected[key][()].tobytes()


def test_waveforms_file_returns_each_event_with_its_own_bins(tmp_path):
    electrodes = ["left", "right"]
    first = EventWaveforms(
        event=3,
        t0=-1.25e-9,
        voltage=np.array([[0.0, 1.0e-3, 2.0e-3], [0.0, -1.0e-3, -2.0e-3]]),
    )
    second = EventWaveforms(
        event=7,
        t0=-1.0e-9,
        voltage=np.array(
            [[3.0e-3, 4.0e-3, 5.0e-3, 6.0e-3], [7.0e-3, 8.0e-3, 9.0e-3, 1.0e-2]]
        ),
    )
    path = tmp_path / "waveforms.h5"

    append_waveforms(
        path, electrodes, 5.0e-12, 2.0e-11, first, pulse_edge=["falling"] * 2
    )
    append_waveforms(
        path, electrodes, 5.0e-12, 2.0e-11, second, pulse_edge=["falling"] * 2
    )
    waveforms = read_waveforms(path)

    assert waveforms.electrodes == electrodes
    assert waveforms.dt == 5.0e-12
    assert [record.event for record in waveforms.events] == [3, 7]
    assert [record.t0 for record in waveforms.events] == [-1.25e-9, -1.0e-9]
    for read, written in zip(waveforms.events, (first, second), strict=True):
        np.testing.assert_array_equal(read.voltage, written.voltage)


def test_waveforms_file_refuses_an_event_of_other_electrodes(tmp_path):
    record = EventWaveforms(1, 0.0, np.zeros((2, 3)))
    path = tmp_path / "waveforms.h5"
    append_waveforms(path, ["left", "right"], 5.0e-12, 2.0e-11, record)

    with pytest.raises(ValueError, match="holds waveforms of electrodes"):
        append_waveforms(path, ["right", "left"], 5.0e-12, 2.0e-11, record)


def test_each_event_keeps_the_electrodes_it_has_a_signal_on(tmp_path):
    electrodes = ["s1", "s2", "s3", "s4", "s5"]
    events = [
        EventWaveforms(
            0, 0.0, np.array([[1.0, 2.0, 3.0], [4.0, 5.0, 6.0]]), ["s4", "s2"]
        ),
        EventWaveforms(1, 1e-9, np.zeros((0, 2)), []),
        EventWaveforms(2, 2e-9, np.array([[7.0, 8.0]]), ["s5"]),
    ]
    path = tmp_path / "waveforms.h5"
    for record in events:
        append_waveforms(
            path, electrodes, 5.0e-12, 2.0e-11, record, pulse_edge=["rising"] * 5
        )

    read = read_waveforms(path).events

    assert [record.electrodes for record in read] == [["s4", "s2"], [], ["s5"]]
    assert [record.t0 for record in read] == [0.0, 1e-9, 2e-9]
    for got, written in zip(read, events, strict=True):
        np.testing.assert_array_equal(got.voltage, written.voltage)
    with pytest.raises(ValueError, match="not each once of the electrodes"):
        append_waveforms(
            path,
            electrodes,
            5.0e-12,
            2.0e-11,
            EventWaveforms(3, 0.0, np.zeros((1, 2)), ["s9"]),
        )


@pytest.mark.parametrize(
    ("column", "values", "reason"),
    [
        ("index", [-1, 0], "distinct indices"),
        ("index", [2, 0], "distinct indices"),
        ("index", [0, 0], "distinct indices"),
        ("index", [1], "event 7 needs 2 distinct indices"),
        ("index", [1, 0, 1], "trailing"),
        ("voltage", [1.0, 2.0, 3.0], "event 7 has truncated voltage"),
        ("voltage", [1.0, 2.0, 3.0, 4.0, 5.0], "trailing"),
        ("stored", [-1], "invalid stored=-1"),
        ("stored", [3], "invalid stored=3"),
        ("count", [-1], "invalid stored=2 or count=-1"),
        ("stored", [], None),
    ],
)
def test_read_waveforms_refuses_corrupt_or_unfinished_events(
    tmp_path, column, values, reason
):
    path = tmp_path / "readout.h5"
    record = EventWaveforms(7, 0.0, np.array([[1.0, 2.0], [3.0, 4.0]]), ["b", "a"])
    append_waveforms(path, ["a", "b"], 5e-12, 0.0, record, pulse_edge=["rising"] * 2)
    with h5py.File(path, "r+") as file:
        file[column].resize(len(values), axis=0)
        file[column][:] = values

    with pytest.raises(ValueError, match=reason):
        read_waveforms(path)


def test_file_of_an_older_layout_is_refused_and_left_as_it_is(tmp_path):
    # the layout before the stored electrodes: a column of voltage for each
    path = tmp_path / "readout_0.h5"
    with h5py.File(path, "w") as file:
        file.attrs.create("electrodes", ["top"], dtype=h5py.string_dtype())
        file.attrs["dt"] = 5.0e-12
        file.attrs.create("pulse_edge", ["falling"], dtype=h5py.string_dtype())
        for name in ("event", "t0", "count"):
            file.create_dataset(name, data=np.zeros(1), maxshape=(None,))
        file.create_dataset("voltage", data=np.zeros((3, 1)), maxshape=(None, 1))
    record = EventWaveforms(1, 0.0, np.zeros((1, 3)))

    with pytest.raises(ValueError, match="older layout.*run the readout again"):
        append_waveforms(
            path, ["top"], 5.0e-12, 2.0e-11, record, pulse_edge=["falling"]
        )
    with pytest.raises(ValueError, match="older layout.*run the readout again"):
        read_waveforms(path)
    with h5py.File(path) as file:
        assert file["event"].shape == (1,)


def test_waveforms_file_returns_the_length_of_its_part_before_the_currents(tmp_path):
    path = tmp_path / "waveforms.h5"
    record = EventWaveforms(1, 0.0, np.zeros((1, 3)))
    append_waveforms(path, ["top"], 5.0e-12, 6.0e-11, record, pulse_edge=["falling"])

    assert read_waveforms(path).pre_window == 6.0e-11


def test_waveforms_file_refuses_an_event_of_another_pre_window(tmp_path):
    path = tmp_path / "waveforms.h5"
    record = EventWaveforms(1, 0.0, np.zeros((1, 3)))
    append_waveforms(path, ["top"], 5.0e-12, 6.0e-11, record, pulse_edge=["falling"])

    with pytest.raises(
        ValueError, match="with dt 5e-12 s and pre_window 6e-11 s, not of"
    ):
        append_waveforms(path, ["top"], 5.0e-12, 7.0e-11, record)


def test_waveforms_file_without_pre_window_is_not_read(tmp_path):
    path = tmp_path / "waveforms.h5"
    record = EventWaveforms(1, 0.0, np.zeros((1, 3)))
    append_waveforms(path, ["top"], 5.0e-12, 6.0e-11, record, pulse_edge=["falling"])
    with h5py.File(path, "a") as file:
        del file.attrs["pre_window"]

    with pytest.raises(ValueError) as error:
        read_waveforms(path)
    assert str(error.value) == (
        f"{path} has no pre_window: the readout of this version did not write "
        "it; run the readout again"
    )

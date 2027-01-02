"""Output waveforms of a batch of events, and their file.

The file is HDF5 and grows event by event. An event holds the waveforms of
the electrodes it has a signal on, its traces, which may be some of the
electrodes of the file only: the strips of a row the charge of the event
reaches; the others are not stored. As the currents file: ``stored`` cuts
``index`` into events, and every stored electrode has the ``count`` bins
of its event in ``voltage``, one stored electrode after another.

Attributes of the file:
    electrodes  names of all the electrodes it may hold traces of
    dt          width of a time bin [s]
    pre_window  length of the part before the current window, n_pre * dt
                [s]: no induced current there, only noise; the
                reconstruction takes the baseline from it
    pulse_edge  for each electrode, in their order, "rising" or "falling":
                which way its pulse goes, as the device and the chain make
                it; the readout writes it, and a file without it is not read
    device_circuit
                values the circuit of the device is made of and where each
                is from, as JSON; not there when none were given
Datasets, one row per event:
    event       Geant4 event number
    t0          left edge of the first time bin of the event [s]
    count       number of time bins of each trace of the event
    stored      number of electrodes of the event that are stored; 0 for an
                event with no signal
Dataset, one value per stored electrode:
    index       its place among the electrodes, from 0
Dataset, one value per time bin of a stored electrode:
    voltage     output voltage at the centre of the bin [V]
Datasets of the noise, there when the waveforms have noise:
    noise_frequency  frequencies of the spectra [Hz]
    noise_density    (electrodes, frequencies): amplitude spectral density
                [V/sqrt(Hz)] of the noise of each electrode, cable included
Datasets of the equivalent noise charge, there when the waveforms have noise
and every electrode of the file is one of the currents:
    enc         per event, that of the electrode with the most net charge, for
                the currents of the event [electrons]; NaN when it has none
    enc_index   per event, the place of that electrode, from 0; -1 for none
    enc_injection  per electrode, for a charge put on it within one time bin
                [electrons]
"""

import json
import os
from dataclasses import dataclass

import h5py
import numpy as np


@dataclass
class EventWaveforms:
    event: int
    t0: float
    voltage: np.ndarray  # (electrodes of the event, bins) [V]
    # names of the electrodes of the rows of voltage; None, in writing, for
    # all the electrodes of the file
    electrodes: list[str] | None = None


@dataclass
class Waveforms:
    electrodes: list[str]
    dt: float
    events: list[EventWaveforms]
    pulse_edge: list[str]
    pre_window: float  # [s]


# the datasets of a file of this layout
DATASETS = ("event", "t0", "count", "stored", "index", "voltage")


def _check_layout(file, path):
    """Refuse a file of another layout, before anything is read or added."""
    missing = [name for name in DATASETS if name not in file]
    if missing or file["voltage"].ndim != 1:
        raise ValueError(
            f"{path} is a readout file of an older layout (no {missing or ['one-row voltage']}): "
            "run the readout again"
        )


def create_waveforms(path, electrodes, dt, pre_window, circuit_values=None, pulse_edge=None):
    """Write a new file of no event yet: its electrodes, dt [s], pre_window
    [s], and what append_waveforms writes as circuit values and pulse_edge."""
    with h5py.File(os.fspath(path), "w", track_order=True) as file:
        _create_waveforms_in_file(file, electrodes, dt, pre_window, circuit_values, pulse_edge)


def _create_waveforms_in_file(file, electrodes, dt, pre_window, circuit_values, pulse_edge):
    file.attrs.create("electrodes", list(electrodes), dtype=h5py.string_dtype())
    file.attrs["dt"] = float(dt)
    file.attrs["pre_window"] = float(pre_window)
    if circuit_values is not None:
        file.attrs["device_circuit"] = json.dumps(circuit_values)
    if pulse_edge is not None:
        file.attrs.create("pulse_edge", list(pulse_edge), dtype=h5py.string_dtype())
    for name, kind in (
        ("event", "int64"),
        ("t0", "float64"),
        ("count", "int64"),
        ("stored", "int64"),
        ("index", "int64"),
    ):
        file.create_dataset(name, shape=(0,), maxshape=(None,), dtype=kind)
    file.create_dataset(
        "voltage",
        shape=(0,),
        maxshape=(None,),
        dtype="float64",
        compression="gzip",
    )


def append_waveforms(
    path, electrodes, dt, pre_window, record, circuit_values=None, pulse_edge=None
):
    """Add one event to the file, which create_waveforms writes when it is not there.

    electrodes : all the electrodes the file may hold traces of.
    pre_window : length of the part before the current window [s].
    record : EventWaveforms; its electrodes, some of electrodes or None for
        all of them, name the rows of its voltage.
    pulse_edge : what is written as ``pulse_edge`` when the file is created,
        one of "rising" and "falling" for each electrode; None writes none.
    circuit_values : what is written as ``device_circuit`` when the file is
        created; None writes none.
    """
    path = os.fspath(path)
    electrodes = list(electrodes)
    traces = _validated_traces(electrodes, record, pulse_edge)
    if not os.path.exists(path):
        create_waveforms(path, electrodes, dt, pre_window, circuit_values, pulse_edge)
    with h5py.File(path, "a") as file:
        _append_waveforms_to_file(file, electrodes, dt, pre_window, record, traces)


def _validated_traces(electrodes, record, pulse_edge):
    names = electrodes if record.electrodes is None else list(record.electrodes)
    unknown = sorted(set(names) - set(electrodes))
    if unknown or len(set(names)) != len(names):
        raise ValueError(
            f"the event {record.event} has traces of {names}, not each once of "
            f"the electrodes {electrodes}"
        )
    voltage = np.asarray(record.voltage, dtype="float64")
    if voltage.ndim != 2 or voltage.shape[0] != len(names):
        raise ValueError(
            f"voltage has shape {voltage.shape}, expected ({len(names)}, bins)"
        )

    if pulse_edge is not None and (
        len(pulse_edge) != len(electrodes)
        or not set(pulse_edge) <= {"rising", "falling"}
    ):
        raise ValueError(
            f"pulse_edge {list(pulse_edge)} is not one of rising and falling "
            f"for each of the electrodes {electrodes}"
        )
    return names, voltage


def _append_waveforms_to_file(file, electrodes, dt, pre_window, record, traces):
    names, voltage = traces
    path = file.filename
    _check_layout(file, path)
    in_file = file.attrs["electrodes"].tolist()
    if (
        in_file != electrodes
        or float(file.attrs["dt"]) != float(dt)
        or "pre_window" not in file.attrs
        or float(file.attrs["pre_window"]) != float(pre_window)
    ):
        raise ValueError(
            f"{path} holds waveforms of electrodes {in_file} with dt "
            f"{float(file.attrs['dt'])} s and pre_window "
            f"{float(file.attrs.get('pre_window', float('nan')))} s, not of "
            f"{electrodes} with dt {dt} s and pre_window {pre_window} s"
        )
    rows = {
        "event": np.array([int(record.event)]),
        "t0": np.array([float(record.t0)]),
        "count": np.array([voltage.shape[1]]),
        "stored": np.array([len(names)]),
        "index": np.array(
            [electrodes.index(name) for name in names], dtype="int64"
        ),
        "voltage": voltage.reshape(-1),
    }
    for name, values in rows.items():
        dataset = file[name]
        first = dataset.shape[0]
        dataset.resize(first + len(values), axis=0)
        dataset[first:] = values


def read_waveforms(path):
    """Waveforms of the file, each event with the names of its traces."""
    with h5py.File(str(path), "r") as file:
        _check_layout(file, path)
        electrodes = file.attrs["electrodes"].tolist()
        dt = float(file.attrs["dt"])
        if "pulse_edge" not in file.attrs:
            raise ValueError(
                f"{path} has no pulse_edge: the readout of this version did "
                "not write it; run the readout again"
            )
        pulse_edge = file.attrs["pulse_edge"].tolist()
        if "pre_window" not in file.attrs:
            raise ValueError(
                f"{path} has no pre_window: the readout of this version did "
                "not write it; run the readout again"
            )
        pre_window = float(file.attrs["pre_window"])
        numbers = file["event"][()]
        if numbers.ndim != 1 or numbers.dtype.kind not in "iu":
            raise ValueError(
                f"{path}: event is {numbers.dtype} of shape {numbers.shape}, "
                "not a column of integers"
            )
        starts = file["t0"][()]
        counts = file["count"][()]
        stored = file["stored"][()]
        index = file["index"][()]
        voltage = file["voltage"][()]
    events = []
    trace, sample = 0, 0
    for number, start, count, many in zip(numbers, starts, counts, stored, strict=True):
        many, count = int(many), int(count)
        if not 0 <= many <= len(electrodes) or count < 0:
            raise ValueError(
                f"{path}: event {number}: invalid stored={many} or count={count}"
            )
        stop_trace, stop_sample = trace + many, sample + many * count
        indices = index[trace:stop_trace].tolist()
        if len(set(indices)) != many or any(
            not 0 <= k < len(electrodes) for k in indices
        ):
            raise ValueError(
                f"{path}: event {number} needs {many} distinct indices in "
                f"[0, {len(electrodes)}), got {indices}"
            )
        if stop_sample > len(voltage):
            raise ValueError(f"{path}: event {number} has truncated voltage data")
        events.append(
            EventWaveforms(
                int(number),
                float(start),
                voltage[sample:stop_sample].reshape(many, count),
                [electrodes[k] for k in indices],
            )
        )
        trace, sample = stop_trace, stop_sample
    if trace != len(index) or sample != len(voltage):
        raise ValueError(f"{path}: trailing electrode indices or voltage samples")
    return Waveforms(electrodes, dt, events, pulse_edge, pre_window)


def read_windows(path):
    """The dt [s] of the file and, per event, its number, t0 [s] and bins,
    read without the voltages. The columns and ``index`` must be
    one-dimensional, the columns one row per event, the event numbers, bins
    and stored traces integers, and the bins and traces must add up to the
    lengths of ``index`` and ``voltage``."""
    with h5py.File(str(path), "r") as file:
        _check_layout(file, path)
        columns = ("event", "t0", "count", "stored")
        for name in ("event", "count", "stored"):
            if file[name].dtype.kind not in "iu":
                raise ValueError(
                    f"{path}: the column {name} holds {file[name].dtype}, not integers"
                )
        for name in (*columns, "index"):
            shape = file[name].shape
            if shape is None or len(shape) != 1:
                held = "empty, of no shape" if shape is None else f"of the shape {shape}"
                raise ValueError(f"{path}: the column {name} is {held}, not one-dimensional")
        shapes = {name: file[name].shape for name in columns}
        if len(set(shapes.values())) != 1:
            raise ValueError(
                f"{path}: the columns event, t0, count, stored have the shapes {shapes}, not one row per event"
            )
        dt = float(file.attrs["dt"])
        numbers, starts, counts, stored = (file[name][()] for name in columns)
        traces, samples = file["index"].shape[0], file["voltage"].shape[0]
    for name, values in (("count", counts), ("stored", stored)):
        if (values < 0).any():
            raise ValueError(f"{path}: the column {name} holds negative values")
        if (values > np.iinfo(np.int64).max).any():
            raise ValueError(
                f"{path}: the column {name} holds values beyond {np.iinfo(np.int64).max}, the largest int64"
            )
    # Python integers: in int64 the products and sums wrap around
    many, bins = stored.tolist(), counts.tolist()
    if sum(many) != traces:
        raise ValueError(f"{path}: the column stored adds up to {sum(many)} traces, index has {traces}")
    total = sum(m * n for m, n in zip(many, bins))
    if total != samples:
        raise ValueError(
            f"{path}: the columns stored and count give {total} samples, voltage has {samples}"
        )
    return dt, numbers, starts, counts.astype(np.int64)


def read_circuit_values(path):
    """``device_circuit`` of the file; None when it has none."""
    with h5py.File(str(path), "r") as file:
        if "device_circuit" not in file.attrs:
            return None
        return json.loads(file.attrs["device_circuit"])


def write_noise_spectra(path, frequencies, densities):
    """Write the noise spectra of the electrodes to the waveforms file."""
    with h5py.File(os.fspath(path), "a") as file:
        _write_noise_spectra_to_file(file, frequencies, densities)


def _write_noise_spectra_to_file(file, frequencies, densities):
    file["noise_frequency"] = np.asarray(frequencies, dtype=np.float64)
    file["noise_density"] = np.asarray(densities, dtype=np.float64)


def read_noise_spectra(path):
    """(frequencies [Hz], densities [V/sqrt(Hz)] per electrode) of the file."""
    with h5py.File(str(path), "r") as file:
        return file["noise_frequency"][()], file["noise_density"][()]


def _write_enc_to_file(file, events, injection):
    file["enc"] = np.array([value for value, _ in events], dtype=np.float64)
    file["enc_index"] = np.array([index for _, index in events], dtype=np.int64)
    file["enc_injection"] = np.asarray(injection, dtype=np.float64)


def read_enc(path):
    """The equivalent noise charge of the file: enc and enc_index per event
    and enc_injection per electrode; None when it has none."""
    with h5py.File(str(path), "r") as file:
        if "enc" not in file:
            return None
        return file["enc"][()], file["enc_index"][()], file["enc_injection"][()]

"""Sparse, append-only HDF5 files of digitised waveforms."""

import math
import numbers
import os
from dataclasses import asdict, dataclass

import h5py
import numpy as np

from .quantize import to_volts


_DATASETS = (
    "event",
    "count",
    "stored",
    "index",
    "t0",
    "clipped",
    "noise_only",
    "code",
)

def _same_number(left, right):
    """Equal numbers, with two unset (NaN) values equal to each other."""
    return (math.isnan(left) and math.isnan(right)) or left == right


@dataclass
class EventDigitized:
    event: int
    code: np.ndarray | None
    clipped: np.ndarray
    t0: np.ndarray
    electrodes: list[str]
    noise_only: np.ndarray
    voltage: np.ndarray | None = None


@dataclass(frozen=True)
class DigitizerFileSettings:
    """Attributes stored in a digitizer waveform file."""

    sampling_period: float
    lsb_V: float
    offset_V: float
    bits: int
    channels: int
    device: str
    pre_window: float  # [s], as the readout file
    range_from: str  # "config", "waveforms", "ideal" or "none"
    range_beyond: int = 0  # events left out of the range set from the waveforms
    ideal: bool = False

    @classmethod
    def from_settings(
        cls,
        settings,
        device,
        pre_window,
        range_from,
        range_beyond,
        sampling_period=None,
    ):
        if settings.ideal:
            return cls(
                float(sampling_period)
                if sampling_period is not None
                else float(settings.period_s),
                float("nan"),
                float("nan"),
                0,
                0,
                str(device),
                float(pre_window),
                "ideal",
                0,
                ideal=True,
            )
        return cls(
            float(settings.period_s),
            math.nan if range_from == "none" else float(settings.lsb_V),
            math.nan if range_from == "none" else float(settings.offset_V),
            int(settings.bits),
            int(settings.channels),
            str(device),
            float(pre_window),
            str(range_from),
            int(range_beyond),
            ideal=False,
        )

    @classmethod
    def from_digitizer_settings(
        cls, settings, device, pre_window, range_from, range_beyond=0
    ):
        return cls.from_settings(
            settings, device, pre_window, range_from, range_beyond
        )

    @classmethod
    def from_waveforms(cls, waveforms):
        return cls(
            float(waveforms.sampling_period),
            float(waveforms.lsb_V),
            float(waveforms.offset_V),
            int(waveforms.bits),
            int(waveforms.channels),
            str(waveforms.device),
            float(waveforms.pre_window),
            str(waveforms.range_from),
            int(waveforms.range_beyond),
            bool(waveforms.ideal),
        )


@dataclass
class DigitizedWaveforms:
    electrodes: list[str]
    sampling_period: float
    lsb_V: float
    offset_V: float
    bits: int
    pulse_edge: list[str]
    device: str
    channels: int
    events: list[EventDigitized]
    pre_window: float  # [s]
    range_from: str  # "config", "waveforms", "ideal" or "none"
    range_beyond: int  # events left out of the range set from the waveforms
    ideal: bool = False

    @property
    def file_settings(self):
        return DigitizerFileSettings.from_waveforms(self)

    @property
    def rails_V(self) -> tuple[float, float]:
        """The interval the ADC of the file represents [V]: offset_V plus and
        minus half of full_scale_V = lsb_V * 2**bits, as
        DigitizerSettings.rails_V gives it."""
        if self.ideal:
            raise ValueError("an ideal digitizer has no finite range")
        if self.bits <= 0 or not (
            math.isfinite(self.lsb_V) and math.isfinite(self.offset_V)
        ):
            raise ValueError("the range of the digitizer is not set yet")
        half_range = float(self.lsb_V) * (1 << int(self.bits)) / 2
        return self.offset_V - half_range, self.offset_V + half_range


def _ideal_flag(file, path) -> bool:
    """The ideal flag of a digitizer file: False when it is not written (a
    file of a quantizing digitizer), else a boolean scalar."""
    if "ideal" not in file.attrs:
        return False
    raw = file.attrs["ideal"]
    if not isinstance(raw, (bool, np.bool_)):
        raise ValueError(
            f"{path} has digitizer attribute 'ideal' {raw!r}, not a boolean"
        )
    return bool(raw)


def _real_number(raw):
    if isinstance(raw, (bool, np.bool_)) or not isinstance(raw, numbers.Real):
        return None
    return float(raw)


def _check_layout(file, path, event=None) -> bool:
    """Check the datasets (and, of an ideal file, the settings) of a digitizer
    file and return its ideal flag."""
    ideal = _ideal_flag(file, path)
    trace, other = ("voltage", "code") if ideal else ("code", "voltage")
    names = tuple(name for name in _DATASETS if name != "code") + (trace,)
    missing = [name for name in names if not isinstance(file.get(name), h5py.Dataset)]
    if event is None:
        event_rows = file.get("event")
        if isinstance(event_rows, h5py.Dataset) and event_rows.ndim == 1 and len(event_rows):
            event = event_rows[0]
    context = f"{path}: event {event if event is not None else 'ID unavailable'}"
    if missing:
        raise ValueError(
            f"{context}: the digitizer file is of an older layout or is missing {missing}"
        )
    for name in names:
        if file[name].ndim != 1:
            raise ValueError(f"{context}: {name} must be one-dimensional")
    if other in file:
        raise ValueError(
            f"{path} has both {trace} and {other}: a digitizer file with "
            f"ideal={ideal} holds only {trace}"
        )
    kind, size, expected = ("f", 8, "float64") if ideal else ("i", 2, "int16")
    dtype = file[trace].dtype
    if dtype.kind != kind or dtype.itemsize != size:
        raise ValueError(f"{path} has {trace} of type {dtype}, not {expected}")
    if "channels" not in file.attrs:
        raise ValueError(f"{path} is missing digitizer attribute 'channels'")
    if ideal:
        _check_ideal_settings(file.attrs, path)
    return ideal


def _text(raw):
    """A string attribute as str (fixed-length HDF5 strings come as bytes),
    None unless it is valid UTF-8."""
    if isinstance(raw, bytes):
        try:
            return raw.decode()
        except UnicodeDecodeError:
            return None
    return raw if isinstance(raw, str) else None


def _check_ideal_settings(attrs, path):
    """Refuse the settings `attrs` (a mapping) of an ideal digitizer file
    unless they are those of an ideal digitizer."""
    lsb = _real_number(attrs.get("lsb_V"))
    offset = _real_number(attrs.get("offset_V"))
    if not (
        _text(attrs.get("range_from")) == "ideal"
        and _real_number(attrs.get("range_beyond")) == 0
        and _real_number(attrs.get("bits")) == 0
        and _real_number(attrs.get("channels")) == 0
        and lsb is not None
        and math.isnan(lsb)
        and offset is not None
        and math.isnan(offset)
    ):
        raise ValueError(
            f"{path} is an ideal digitizer file whose settings are not those of "
            "an ideal digitizer (range_from 'ideal', range_beyond, bits and "
            "channels 0, lsb_V and offset_V NaN)"
        )


def finite_starts(values, context):
    """Read real sample starts as float64, without coercing non-real values."""
    error = f"{context}: t0 values must be finite real numbers"
    try:
        starts = np.asarray(values)
    except (TypeError, ValueError) as exc:
        raise ValueError(error) from exc
    if starts.dtype.kind not in "iuf":
        raise ValueError(error)
    with np.errstate(over="ignore"):
        starts = starts.astype(np.float64, copy=False)
    if not np.isfinite(starts).all():
        raise ValueError(error)
    return starts


def _check_row_lengths(rows, trace_name, traces, samples, context, *, exact=False):
    for name in ("t0", "index", "clipped", "noise_only", trace_name):
        required = samples if name == trace_name else traces
        actual = len(rows[name])
        if actual < required or (exact and actual != required):
            detail = (
                f"holds {actual} {trace_name} samples for the {samples} samples of its stored traces"
                if name == trace_name
                else f"stores {traces} traces in stored but holds {actual} {name} values"
            )
            raise ValueError(f"{context}: the file {detail}; run the digitizer again")


def _at(path, slot):
    """Where an error of a digitized file points: its path, and the slot it
    belongs to when the caller knows it."""
    return f"{path}: slot {slot}" if slot is not None else str(path)


def _texts(raw, name, path, slot):
    """The texts of one attribute, one per electrode.

    The attribute has to be a one-dimensional sequence of text: a scalar
    string or number is a ValueError, as is an item that is not text after
    decoding bytes, so that a damaged file never surfaces as an
    AttributeError or a TypeError."""
    at = _at(path, slot)
    if isinstance(raw, (str, bytes)):
        raise ValueError(
            f"{at} has attribute {name} {raw!r}, not one text for each electrode"
        )
    values = np.asarray(raw)
    if values.ndim != 1:
        raise ValueError(
            f"{at} has attribute {name} of shape {values.shape}, "
            "not one text for each electrode"
        )
    texts = []
    for item in values.tolist():
        if isinstance(item, bytes):
            try:
                item = item.decode()
            except UnicodeDecodeError as error:
                raise ValueError(
                    f"{at} has attribute {name} with text that is not UTF-8"
                ) from error
        if not isinstance(item, str):
            raise ValueError(
                f"{at} has attribute {name} item {item!r}, not text"
            )
        texts.append(item)
    return texts


def _check_pulse_edge(pulse_edge, electrodes, context=""):
    """Refuse a pulse direction that is not rising or falling, and one that
    does not give every electrode exactly one of them. A direction is never
    defaulted to falling."""
    where = f"{context}: " if context else ""
    if len(pulse_edge) != len(electrodes):
        raise ValueError(
            f"{where}pulse_edge {list(pulse_edge)} needs one 'rising' or 'falling' "
            f"for each of the {len(electrodes)} electrodes"
        )
    for name, edge in zip(electrodes, pulse_edge, strict=True):
        if edge not in ("rising", "falling"):
            raise ValueError(
                f"{where}electrode {name} has pulse_edge {edge!r}, "
                "not 'rising' or 'falling'"
            )


def _legacy_attr_error(path, attr_name: str) -> ValueError:
    return ValueError(
        f"{path} is missing digitizer attribute 'range_from' and has invalid {attr_name}"
    )


def _unwrap_scalar(raw, attr_name: str, path):
    if isinstance(raw, np.ndarray):
        if raw.ndim != 0:
            raise _legacy_attr_error(path, attr_name)
        return raw.item()
    return raw


def _decode_legacy_text_sequence(raw, attr_name: str, path) -> list[str]:
    arr = np.asarray(raw)
    if arr.ndim != 1:
        raise _legacy_attr_error(path, attr_name)
    items: list[str] = []
    for item in arr.tolist():
        if isinstance(item, bytes):
            try:
                item = item.decode()
            except UnicodeDecodeError as error:
                raise _legacy_attr_error(path, attr_name) from error
        if not isinstance(item, str):
            raise _legacy_attr_error(path, attr_name)
        items.append(_strict_text(item, attr_name, path))
    return items


def _legacy_finite_float(raw, attr_name: str, path) -> float:
    raw = _unwrap_scalar(raw, attr_name, path)
    if isinstance(raw, (bool, np.bool_, np.timedelta64)) or not isinstance(
        raw, numbers.Real
    ):
        raise _legacy_attr_error(path, attr_name)
    try:
        value = float(raw)
    except (TypeError, ValueError, OverflowError) as error:
        raise _legacy_attr_error(path, attr_name) from error
    if not math.isfinite(value):
        raise _legacy_attr_error(path, attr_name)
    return value


def _legacy_positive_int(raw, attr_name: str, path) -> int:
    raw = _unwrap_scalar(raw, attr_name, path)
    if isinstance(raw, (bool, np.bool_, np.timedelta64)) or not isinstance(
        raw, numbers.Integral
    ):
        raise _legacy_attr_error(path, attr_name)
    value = int(raw)
    if value <= 0:
        raise _legacy_attr_error(path, attr_name)
    return value


def _legacy_device_name(raw, path) -> str:
    raw = _unwrap_scalar(raw, "device", path)
    if isinstance(raw, (bytes, np.bytes_)):
        try:
            raw = bytes(raw).decode()
        except UnicodeDecodeError as error:
            raise _legacy_attr_error(path, "device") from error
    if not isinstance(raw, (str, np.str_)) or not str(raw).strip():
        raise _legacy_attr_error(path, "device")
    return _strict_text(str(raw), "device", path)


def _strict_text(text: str, attr_name: str, path) -> str:
    """Text that is valid UTF-8: h5py hands invalid bytes of a variable-length
    string back as surrogate code points."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError as error:
        raise _legacy_attr_error(path, attr_name) from error
    return text


def _clip_counts(values):
    """The clipped sample counts of an event as int64, refused unless each is
    a whole number from 0 to the int64 maximum; each item is checked before
    any conversion, so neither booleans nor out-of-range values slip through;
    a NumPy array must hold integers, floats or objects, since an object
    conversion turns nanosecond dates and durations into plain integers."""
    if isinstance(values, np.ndarray) and values.dtype.kind not in "iufO":
        raise ValueError(
            f"clipped must hold whole sample counts from 0 to 2**63 - 1, not {values!r}"
        )
    items = np.asarray(values, dtype=object)
    for item in items.ravel():
        if isinstance(item, (bool, np.bool_)) or not isinstance(item, numbers.Real):
            count = -1
        elif isinstance(item, numbers.Integral):
            count = int(item)
        else:
            value = float(item)
            count = int(value) if math.isfinite(value) and value.is_integer() else -1
        if not 0 <= count <= np.iinfo(np.int64).max:
            raise ValueError(
                f"clipped must hold whole sample counts from 0 to 2**63 - 1, not {values!r}"
            )
    return items.astype(np.int64)


def create_digitized(path, electrodes, attributes: DigitizerFileSettings, pulse_edge):
    """Create a digitizer file with all attributes and empty datasets."""
    if not isinstance(attributes, DigitizerFileSettings):
        raise TypeError("attributes must be DigitizerFileSettings")
    electrodes = list(electrodes)
    pulse_edge = list(pulse_edge)
    _check_pulse_edge(pulse_edge, electrodes, str(path))
    if attributes.ideal:
        _check_ideal_settings(asdict(attributes), path)
    with h5py.File(str(path), "w") as file:
        file.attrs.create("electrodes", electrodes, dtype=h5py.string_dtype())
        file.attrs["sampling_period"] = attributes.sampling_period
        file.attrs["lsb_V"] = attributes.lsb_V
        file.attrs["offset_V"] = attributes.offset_V
        file.attrs["range_from"] = attributes.range_from
        file.attrs["range_beyond"] = attributes.range_beyond
        file.attrs["bits"] = attributes.bits
        file.attrs.create("pulse_edge", pulse_edge, dtype=h5py.string_dtype())
        file.attrs["device"] = attributes.device
        file.attrs["channels"] = attributes.channels
        file.attrs["pre_window"] = attributes.pre_window
        file.attrs["ideal"] = bool(attributes.ideal)
        for name, kind in (
            ("event", "int64"),
            ("count", "int64"),
            ("stored", "int64"),
            ("index", "int64"),
            ("t0", "float64"),
            ("clipped", "int64"),
            ("noise_only", "bool"),
        ):
            file.create_dataset(name, shape=(0,), maxshape=(None,), dtype=kind)
        file.create_dataset(
            "voltage" if attributes.ideal else "code",
            shape=(0,),
            maxshape=(None,),
            dtype="float64" if attributes.ideal else "int16",
            compression="gzip",
        )


def append_digitized(
    path,
    electrodes,
    attributes: DigitizerFileSettings,
    record: EventDigitized,
    pulse_edge,
):
    """Append one sparse event; the file is created with the first event."""
    if not isinstance(attributes, DigitizerFileSettings):
        raise TypeError("attributes must be DigitizerFileSettings")
    context = f"{path}: event {record.event}"
    electrodes = list(electrodes)
    names = list(record.electrodes)
    if len(set(names)) != len(names) or not set(names) <= set(electrodes):
        raise ValueError(
            f"{context} has traces of {names}, not each once of the electrodes {electrodes}"
        )
    clipped = _clip_counts(record.clipped)
    starts = finite_starts(record.t0, context)
    noise_only = np.asarray(record.noise_only, dtype=bool)
    if attributes.ideal:
        if record.code is not None:
            raise ValueError("an ideal digitizer event has no code")
        if record.voltage is None:
            raise ValueError("an ideal digitizer event needs voltage")
        trace = np.asarray(record.voltage, dtype=np.float64)
        if trace.ndim != 2 or trace.shape[0] != len(names):
            raise ValueError(
                f"{context}: voltage has shape {trace.shape}, expected ({len(names)}, count)"
            )
        if not np.all(np.isfinite(trace)):
            raise ValueError("the voltage of an ideal digitizer event must be finite")
        if np.any(clipped):
            raise ValueError("an ideal digitizer event cannot clip")
    else:
        if record.voltage is not None:
            raise ValueError("a quantized digitizer event carries no voltage")
        trace = np.asarray(record.code, dtype=np.int16)
        if trace.ndim != 2 or trace.shape[0] != len(names):
            raise ValueError(
                f"{context}: code has shape {trace.shape}, expected ({len(names)}, count)"
            )
    if (
        clipped.shape != (len(names),)
        or starts.shape != (len(names),)
        or noise_only.shape != (len(names),)
    ):
        raise ValueError(
            f"{context}: clipped, t0, and noise_only must have one value per stored electrode"
        )
    pulse_edge = list(pulse_edge)
    _check_pulse_edge(pulse_edge, electrodes, str(path))
    if not os.path.exists(path):
        create_digitized(path, electrodes, attributes, pulse_edge)
    with h5py.File(str(path), "a") as file:
        ideal = _check_layout(file, path, record.event)
        if "electrodes" not in file.attrs:
            raise ValueError(f"{path} is missing digitizer attribute 'electrodes'")
        if file.attrs["electrodes"].tolist() != electrodes:
            raise ValueError(
                f"{path} holds waveforms of electrodes {file.attrs['electrodes'].tolist()}, not {electrodes}"
            )
        if (
            ideal != attributes.ideal
            or float(file.attrs["sampling_period"]) != attributes.sampling_period
            or not _same_number(float(file.attrs["lsb_V"]), attributes.lsb_V)
            or not _same_number(float(file.attrs["offset_V"]), attributes.offset_V)
            or _text(file.attrs.get("range_from")) != attributes.range_from
            or "range_beyond" not in file.attrs
            or int(file.attrs["range_beyond"]) != attributes.range_beyond
            or int(file.attrs["bits"]) != attributes.bits
            or int(file.attrs["channels"]) != attributes.channels
            or str(file.attrs["device"]) != attributes.device
            or "pre_window" not in file.attrs
            or float(file.attrs["pre_window"]) != attributes.pre_window
            or file.attrs["pulse_edge"].tolist() != pulse_edge
        ):
            raise ValueError(
                f"{path} has digitizer settings different from the requested settings"
            )
        rows = {
            "event": np.array([int(record.event)], dtype="int64"),
            "count": np.array([trace.shape[1]], dtype="int64"),
            "stored": np.array([len(names)], dtype="int64"),
            "index": np.array(
                [electrodes.index(name) for name in names], dtype="int64"
            ),
            "t0": starts,
            "clipped": clipped,
            "noise_only": noise_only,
            "voltage" if attributes.ideal else "code": trace.reshape(-1),
        }
        for name, values in rows.items():
            dataset = file[name]
            first = dataset.shape[0]
            dataset.resize(first + len(values), axis=0)
            dataset[first:] = values


def read_digitized(path, slot=None):
    """Read a complete digitizer file and reconstruct every sparse event.

    A code beyond the bit depth and a pulse direction that is not rising or
    falling are a ValueError, never a code that turns into a voltage beyond
    the rails or a direction taken for falling. ``slot`` names the slot of
    the file in those errors; without it they name the path."""
    with h5py.File(str(path), "r") as file:
        ideal = _check_layout(file, path)
        if "electrodes" not in file.attrs:
            raise ValueError(f"{path} is missing digitizer attribute 'electrodes'")
        if "pulse_edge" not in file.attrs:
            raise ValueError(f"{path} is missing digitizer attribute 'pulse_edge'")
        required_attrs = (
            "sampling_period",
            "lsb_V",
            "offset_V",
            "bits",
            "device",
            "channels",
        )
        missing = [name for name in required_attrs if name not in file.attrs]
        if missing:
            raise ValueError(f"{path} is missing digitizer attribute {missing[0]!r}")
        if "pre_window" not in file.attrs:
            raise ValueError(
                f"{path} has no pre_window: the digitizer of this version did "
                "not write it; run the digitizer again"
            )
        has_range_from = "range_from" in file.attrs
        has_range_beyond = "range_beyond" in file.attrs
        if has_range_from != has_range_beyond:
            missing_attr = "range_beyond" if has_range_from else "range_from"
            raise ValueError(f"{path} is missing digitizer attribute {missing_attr!r}")
        if has_range_from:
            electrodes = file.attrs["electrodes"].tolist()
            pulse_edge = _texts(file.attrs["pulse_edge"], "pulse_edge", path, slot)
            pre_window = float(file.attrs["pre_window"])
            period = float(file.attrs["sampling_period"])
            lsb = float(file.attrs["lsb_V"])
            offset = float(file.attrs["offset_V"])
            range_from = file.attrs["range_from"]
            if isinstance(range_from, bytes):
                range_from = range_from.decode()
            range_beyond = int(file.attrs["range_beyond"])
            bits = int(file.attrs["bits"])
            device = file.attrs["device"]
            if isinstance(device, bytes):
                device = device.decode()
            channels = int(file.attrs["channels"])
        else:
            electrodes = _decode_legacy_text_sequence(
                file.attrs["electrodes"], "electrodes", path
            )
            pulse_edge = _decode_legacy_text_sequence(
                file.attrs["pulse_edge"], "pulse_edge", path
            )
            pre_window = _legacy_finite_float(
                file.attrs["pre_window"], "pre_window", path
            )
            if pre_window < 0.0:
                raise _legacy_attr_error(path, "pre_window")
            period = _legacy_finite_float(
                file.attrs["sampling_period"], "sampling_period", path
            )
            if period <= 0.0:
                raise _legacy_attr_error(path, "sampling_period")
            lsb = _legacy_finite_float(file.attrs["lsb_V"], "lsb_V", path)
            if lsb <= 0.0:
                raise _legacy_attr_error(path, "lsb_V")
            offset = _legacy_finite_float(file.attrs["offset_V"], "offset_V", path)
            bits = _legacy_positive_int(file.attrs["bits"], "bits", path)
            if bits > 15:
                raise _legacy_attr_error(path, "bits")
            channels = _legacy_positive_int(file.attrs["channels"], "channels", path)
            device = _legacy_device_name(file.attrs["device"], path)
            range_from = "config"
            range_beyond = 0
        _check_pulse_edge(pulse_edge, electrodes, _at(path, slot))
        trace_name = "voltage" if ideal else "code"
        names = tuple(name for name in _DATASETS if name != "code") + (trace_name,)
        rows = {name: np.asarray(file[name][()]) for name in names}
    at = _at(path, slot)
    numbers, counts, stored = (rows[name] for name in ("event", "count", "stored"))
    first = numbers.flat[0] if numbers.size else "ID unavailable"
    context = f"{at}: event {first}"
    if not ideal and range_from == "none" and rows[trace_name].size:
        raise ValueError(
            f"{at} holds {rows[trace_name].size} code samples but its range is not "
            "set (range_from 'none'): run the digitizer again"
        )
    if ideal and not (np.all(np.isfinite(rows[trace_name])) and np.all(rows["clipped"] == 0)):
        raise ValueError(
            f"{context}: an ideal digitizer file with a voltage that is not finite "
            "or a clipped count that is not 0"
        )
    for name in ("event", "count", "stored", "index"):
        dtype = rows[name].dtype
        if dtype.kind not in "iu":
            raise ValueError(f"{context}: {name} must contain integers, got {dtype}")
    if not len(numbers) == len(counts) == len(stored):
        row = min(len(numbers), len(counts), len(stored))
        number = numbers[row] if row < len(numbers) else f"ID unavailable at row {row}"
        raise ValueError(
            f"{path}: event {number}: the file has {len(numbers)} event, {len(counts)} count "
            f"and {len(stored)} stored rows; each event needs one of each, run the digitizer again"
        )
    events: list[EventDigitized] = []
    trace = sample = 0
    for number, count_value, many_value in zip(numbers, counts, stored, strict=True):
        context = f"{at}: event {number}"
        many, count = int(many_value), int(count_value)
        if not 0 <= many <= len(electrodes) or count < 0:
            raise ValueError(f"{context}: invalid stored={many} or count={count}")
        stop_trace, stop_sample = trace + many, sample + many * count
        _check_row_lengths(rows, trace_name, stop_trace, stop_sample, context)
        indices = rows["index"][trace:stop_trace].tolist()
        if (
            any(not 0 <= k < len(electrodes) for k in indices)
            or len(set(indices)) != many
        ):
            raise ValueError(
                f"{context}: index {indices} must be distinct and within [0, {len(electrodes)})"
            )
        try:
            values = rows[trace_name][sample:stop_sample].reshape(many, count).astype(
                np.float64 if ideal else np.int16, copy=False
            )
        except (OverflowError, ValueError) as exc:
            raise ValueError(
                f"{context}: invalid waveform dimensions stored={many}, count={count}"
            ) from exc
        if not ideal:
            codes: np.ndarray = values
            maximum = (1 << bits) - 1
            outside = (codes < 0) | (codes > maximum)
            if outside.any():
                row, column = np.argwhere(outside)[0]
                raise ValueError(
                    f"{context}: electrode {electrodes[indices[row]]} has code "
                    f"{int(codes[row, column])}, outside the 0 to {maximum} of the "
                    f"{bits} bits of this ADC"
                )
        events.append(
            EventDigitized(
                int(number),
                None if ideal else values,
                rows["clipped"][trace:stop_trace],
                finite_starts(rows["t0"][trace:stop_trace], context),
                [electrodes[k] for k in indices],
                rows["noise_only"][trace:stop_trace],
                values if ideal else None,
            )
        )
        trace, sample = stop_trace, stop_sample
    _check_row_lengths(rows, trace_name, trace, sample, context, exact=True)
    return DigitizedWaveforms(
        electrodes,
        period,
        lsb,
        offset,
        bits,
        pulse_edge,
        str(device),
        channels,
        events,
        pre_window,
        str(range_from),
        range_beyond,
        ideal,
    )


def trace_volts(digitized, event, row=None):
    """The voltages [V] of one stored electrode (``row``) or all of them of an
    event: the ideal file's stored voltage, or the codes converted back."""
    if digitized.ideal:
        if event.voltage is None:
            raise ValueError("an ideal digitizer event has no voltage")
        trace = event.voltage if row is None else event.voltage[row]
        return np.asarray(trace, dtype=np.float64)
    code = event.code if row is None else event.code[row]
    return to_volts(code, digitized.bits, digitized.lsb_V, digitized.offset_V)


def require_reachable_amplitude(digitized, threshold_V, path, what, slot, capacities, edges):
    """Refuse a threshold [V] above the amplitude the slot's ADC can give.

    The amplitude of an event is measured above the baseline of its own
    trace, after a falling pulse is turned positive (see core/reconstruction),
    and a sample is a code centre: a rising pulse reaches at most the centre
    of the highest code less that baseline, a falling one at most the
    baseline less the centre of code 0. ``capacities`` are the
    ``(edge, baseline)`` pairs of the traces the table is built with, each
    edge being the one of the electrode whose trace it is, so a baseline is
    never paired with another electrode's edge; the threshold has to lie in
    0 to the largest reach those pairs give. With no stored trace there is
    no baseline to measure: the reach is then the span of the code centres,
    (2**bits - 1) * lsb_V, the largest amplitude any pair of code centres
    gives, and a threshold above that span is refused. A threshold inside
    the interval is not an error when an event stays below it; that event is
    not selected, which is the result. ``what`` names the setting, ``slot``
    the slot of the digitized file, ``edges`` the edges of its electrodes,
    named in the error when no trace is stored.

    The threshold has to be finite for every digitizer, an ideal one
    included: a NaN is reserved for a trigger level that no waveform set,
    which no reconstruction threshold is."""
    threshold = float(threshold_V)
    if not math.isfinite(threshold):
        raise ValueError(
            f"{path}: slot {slot}: {what} = {threshold!r} V must be finite"
        )
    if digitized.ideal or digitized.range_from == "none" or not edges:
        return
    half_span = float(digitized.lsb_V) * ((1 << int(digitized.bits)) - 1) / 2
    highest = float(digitized.offset_V) + half_span  # centre of the highest code
    lowest = float(digitized.offset_V) - half_span  # centre of code 0
    if capacities:
        reachable = max(
            highest - baseline if edge == "rising" else baseline - lowest
            for edge, baseline in capacities
        )
        going = " and ".join(sorted({edge for edge, _ in capacities}))
        above = "the baseline"
    else:
        reachable = 2 * half_span
        going = " and ".join(sorted(set(edges)))
        above = "any baseline"
    if not 0.0 <= threshold <= reachable:
        raise ValueError(
            f"{path}: slot {slot}: {what} = {threshold:g} V is outside the "
            f"0 V to {reachable:g} V of amplitude above {above} the {going} "
            "pulses of this slot can reach"
        )


def require_representable(digitized, level_V, path, what, slot):
    """Refuse a level [V] whose slot's ADC cannot represent it.

    The interval is ``digitized.rails_V``; a level beyond it can never be
    crossed by any sample the file holds, so a trigger or a threshold set
    there would silently record or select nothing while the noise crosses
    the level at a rate the Rice formula gives as nonzero. ``what`` names
    the setting the level comes from, ``slot`` the slot of the digitized
    file. An ideal digitizer has no finite range, and a file whose range is
    not set holds no waveform whose level could be set: neither has an
    interval to compare the level with."""
    if digitized.ideal or digitized.range_from == "none":
        return
    level = float(level_V)
    if not math.isfinite(level):
        return
    lower, upper = digitized.rails_V
    if not lower <= level <= upper:
        raise ValueError(
            f"{path}: slot {slot}: {what} = {level:g} V is outside the "
            f"{lower:g} V to {upper:g} V the ADC of the slot represents"
        )

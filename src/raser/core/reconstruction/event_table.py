"""Event rows from waveforms or deposits and their HDF5 file.

The file is HDF5, one per job, and is written at once.

Attributes of the file:
    electrodes           names of the electrodes, in the order of the columns
    threshold            of the times and the area [V], above the baseline
    amplitude_threshold  of the selected events [V], above the baseline
    fractions            of the constant-fraction times, (fractions,)
    edge                 for each electrode, "rising" or "falling": the edge
                         the thresholds are set on, as on a scope; a falling
                         pulse is turned positive before its quantities are
                         taken
    hits                 where the hits come from: "signal" (the digitized
                         waveforms the trigger recorded), "charge" (the net
                         charges of the pixels in the current file) or
                         "deposit" (the pixels the deposits lie in)
    charge_threshold     "charge" only: net charge a pixel reaches to fire [C];
                         NaN for the other two
    seed_charge_threshold  "charge" only: net charge the seed pixel of a
                         cluster reaches [C]; NaN for the other two
Datasets, one row per event:
    event           Geant4 event number
    selected        the event has a cluster (cluster_size > 0 for waveforms;
                    clusters > 0 for deposits)
    cluster_size    electrodes of its cluster, 0 when it has none
    cluster_center  amplitude-weighted place of the cluster, in electrodes
                    from the first one; NaN when it has none
    cluster_seed    electrode index of the largest-weight member of the
                    unique cluster; smallest index on ties, -1 when the
                    event has no unique cluster
    clusters        pixel devices only: clusters of the event on the 2D array
    cluster_x, cluster_y
                    position in the device [um] for pixels, strips and pads;
                    NaN along a strip or where there is no position
    cluster_pixels  pixel devices only: pixels of the cluster; 0 unless the
                    event has one cluster
Datasets, one row per event and one column per electrode:
    traced          the readout holds a waveform of the electrode in the
                    event; one without has NaN in the columns below and is
                    not above
    baseline        mean of the samples before the pulse [V]
    noise           their standard deviation [V]
    amplitude       largest sample above the baseline [V]
    above           amplitude is positive and at least threshold
    ToA             where the rising edge crosses threshold [s]
    ToT             from there to where the falling edge crosses it [s];
                    NaN when there is no ToA or it does not fall below it
                    before the record ends
    CoG             centre of gravity in time of the part above threshold [s]
    area            integral of the lobe of the pulse that holds its peak:
                    the bins on either side of the peak down to where the
                    pulse returns to the baseline [V s]
Dataset, one row per event, one column per electrode and one per fraction:
    CFD             where the rising edge crosses the fraction of the
                    amplitude [s]
The times, CoG and area are NaN where `above` is false, and a time is NaN
where its crossing is not found.
"""

from __future__ import annotations

import math
import sys
from collections.abc import Iterable
from collections.abc import Sequence
from dataclasses import dataclass
from numbers import Real

import h5py
import numpy as np

from raser.core.device.geometry import physical_electrodes
from raser.core.digitizer.digital_waveforms import finite_starts
from raser.core.digitizer.digital_waveforms import read_digitized
from raser.core.digitizer.digital_waveforms import require_reachable_amplitude
from raser.core.digitizer.digital_waveforms import trace_volts
from raser.core.readout.waveforms import EventWaveforms
from raser.core.readout.waveforms import Waveforms
from raser.core.trigger.job import read_triggered

from .event import cfd_labels
from .event import baseline_points
from .event import get_amplitude
from .event import get_CFD50
from .event import get_CoG
from .event import get_ToA
from .event import get_ToT
from .event import net_pulse

MILLIVOLT = 1.0e-3  # V
COORDINATE_TOLERANCE_UM = 1.0e-9  # um, grouping tolerance for 2D pad rows/columns
ELECTRODE_COLUMNS = ("traced", "baseline", "noise", "amplitude", "above", "ToA", "ToT", "CoG", "area")
EVENT_COLUMNS = ("event", "selected", "cluster_size", "cluster_center", "cluster_seed")
EDGE_SIGN = {"rising": 1.0, "falling": -1.0}
KINDS = {
    "event": "int64",
    "selected": "bool",
    "traced": "bool",
    "above": "bool",
    "cluster_size": "int64",
    "clusters": "int64",
    "cluster_pixels": "int64",
    "cluster_seed": "int64",
}


def constant_fractions(fractions: Iterable[object]) -> tuple[tuple[float, ...], tuple[str, ...]]:
    """Return finite fractions in (0, 1) and their distinct CFD column names."""
    values = []
    wrong = []
    for part in fractions:
        if isinstance(part, Real) and not isinstance(part, (bool, np.bool_)):
            try:
                value = float(part)
            except OverflowError:
                value = math.inf
            if 0.0 < value < 1.0:
                values.append(value)
                continue
        wrong.append(part)
    if wrong:
        raise ValueError(f"fractions {wrong}: a constant fraction lies between 0 and 1")
    return tuple(values), tuple(cfd_labels(values))


@dataclass
class EventTable:
    electrodes: list[str]
    threshold: float  # [V]
    amplitude_threshold: float  # [V]
    fractions: tuple[float, ...]
    edges: list[str]  # of each electrode
    # Dataset names to arrays, with one row per event.
    columns: dict[str, np.ndarray]
    hits: str = "signal"
    charge_threshold: float = math.nan  # [C], "charge" only
    seed_charge_threshold: float = math.nan  # [C], "charge" only

    def __len__(self) -> int:
        return len(self.columns["event"])


def _validate_edges(electrodes, edges) -> None:
    if len(edges) != len(electrodes) or any(edge not in EDGE_SIGN for edge in edges):
        raise ValueError(f"edges {edges}: one of rising or falling for each of {electrodes}")


def empty_signal_event_table(
    *,
    threshold: float = 0.0,
    amplitude_threshold: float = 0.0,
    fractions: Iterable[object] = (),
    electrodes: Sequence[str] = (),
    edges: Sequence[str] = (),
) -> EventTable:
    """A zero-row signal table with the same waveform columns as event_table."""
    values, _ = constant_fractions(fractions)
    names, pulse_edges = list(electrodes), list(edges)
    if pulse_edges:
        _validate_edges(names, pulse_edges)
    width = len(names)
    columns = {name: np.empty(0, dtype=KINDS.get(name, "float64")) for name in EVENT_COLUMNS}
    columns.update(
        {name: np.empty((0, width), dtype=KINDS.get(name, "float64")) for name in ELECTRODE_COLUMNS}
    )
    columns["CFD"] = np.empty((0, width, len(values)), dtype="float64")
    return EventTable(names, float(threshold), float(amplitude_threshold), values, pulse_edges, columns)


def lobe_area(samples, peak, dt):
    """Integral of the positive lobe that holds the bin `peak`: from the bin
    after the last one not above zero before it, to the bin before the
    first one not above zero after it [unit of the samples times s]."""
    first = peak
    while first > 0 and samples[first - 1] > 0:
        first -= 1
    last = peak
    while last < len(samples) - 1 and samples[last + 1] > 0:
        last += 1
    return float(np.sum(samples[first:last + 1]) * dt)


def electrode_row(times, dt, net, threshold, fractions):
    """What one positive waveform without its baseline gives, as the
    columns of one electrode of ELECTRODE_COLUMNS from amplitude to area
    and the times of the fractions."""
    amplitude, peak = get_amplitude(net)
    nothing = float("nan")
    if not (amplitude > 0 and amplitude >= threshold):
        return {"amplitude": amplitude, "above": False, "ToA": nothing, "ToT": nothing,
                "CoG": nothing, "area": nothing}, [nothing] * len(fractions)
    arrival = get_ToA(times, net, threshold, peak)
    duration = get_ToT(times, net, threshold, peak)
    row = {
        "amplitude": amplitude,
        "above": True,
        "ToA": nothing if arrival is None else arrival,
        "ToT": nothing if duration is None else duration,
        "CoG": get_CoG(times, net, threshold, peak),
        "area": lobe_area(net, peak, dt),
    }
    constant = [get_CFD50(times, net, part, peak) for part in fractions]
    return row, [nothing if time is None else time for time in constant]


def _finite_real(value: object, label: str) -> float:
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, Real):
        raise ValueError(f"{label} must be a finite real number, got {value!r}")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{label} must be a finite real number, got {value!r}")
    return number


def _weighted_average(values: np.ndarray, weights: np.ndarray) -> float:
    """Amplitude-weighted mean of finite positive ``weights`` over ``values``,
    pre-scaling by the maximum weight whenever unscaled summation or dot
    product could overflow float64."""
    count = int(weights.size)
    if count == 0:
        return float("nan")
    max_w = float(np.max(weights))
    if not (math.isfinite(max_w) and max_w > 0.0):
        raise ValueError("cluster weights must be finite and positive")
    max_v = float(np.max(np.abs(values)))
    if not math.isfinite(max_v):
        raise ValueError("cluster coordinates must be finite")
    safe_limit = sys.float_info.max / 4.0
    need_scale = (max_w > safe_limit / count) or (
        max_v > 0.0 and max_w > safe_limit / (count * max_v)
    )
    if need_scale:
        scaled = weights / max_w
        result = float(np.dot(values, scaled) / float(scaled.sum()))
    else:
        result = float(np.dot(values, weights) / float(weights.sum()))
    if not math.isfinite(result):
        raise ValueError("weighted cluster centroid overflowed float64")
    return result


def _validated_electrode_names(electrodes: Sequence[object], context: str) -> list[str]:
    raw_names = list(electrodes)
    if not raw_names:
        raise ValueError(f"{context}: requires at least one readout electrode")
    names: list[str] = []
    for name in raw_names:
        if not isinstance(name, str) or not name.strip():
            raise ValueError(
                f"{context}: electrode name must be a non-empty non-blank string, got {name!r}"
            )
        names.append(name)
    if len(set(names)) != len(names):
        raise ValueError(f"{context}: readout electrodes {names} repeat a name")
    return names


def _real_1d_coordinates(values: object, n: int, label: str) -> np.ndarray:
    raw = np.asarray(values)
    if raw.ndim != 1 or raw.shape != (n,):
        raise ValueError(f"{label} must be a 1D array of length {n}, got shape {raw.shape}")
    if raw.dtype.kind == "c" or raw.dtype.kind == "b":
        raise ValueError(f"{label} must contain real numbers, not dtype {raw.dtype}")
    if raw.dtype.kind in ("O", "U", "S", "V", "M", "m"):
        checked = [_finite_real(item, label) for item in raw.tolist()]
        return np.asarray(checked, dtype="float64")
    arr = np.asarray(raw, dtype="float64")
    if not np.all(np.isfinite(arr)):
        raise ValueError(f"{label} must contain only finite coordinates")
    return arr


def _group_sorted_indices(
    values: np.ndarray, names: Sequence[str], tol: float = COORDINATE_TOLERANCE_UM
) -> list[list[int]]:
    """Group electrode indices whose coordinate in ``values`` lies within
    ``tol`` [um] of the group's minimum coordinate, independent of input
    column order. Refuses chained tolerances where adjacent values fall within
    ``tol`` while the group span would exceed ``tol``."""
    order = sorted(range(len(names)), key=lambda k: (float(values[k]), str(names[k])))
    if not order:
        return []
    groups: list[list[int]] = [[order[0]]]
    anchor = float(values[order[0]])
    for idx in order[1:]:
        current = float(values[idx])
        previous = float(values[groups[-1][-1]])
        if abs(current - anchor) <= tol:
            groups[-1].append(idx)
        elif abs(current - previous) <= tol:
            raise ValueError(
                f"ambiguous coordinate grouping within {tol:g} um: "
                f"{anchor!r}, {previous!r}, {current!r}"
            )
        else:
            groups.append([idx])
            anchor = current
    return groups


def resistive_layer_centers(
    device, electrodes: Sequence[str]
) -> tuple[np.ndarray, np.ndarray | None]:
    """Physical centres [um] of ``electrodes`` bound by name from
    ``device``'s validated ``resistive_layer`` geometry via
    ``physical_electrodes(device)``.

    1D ``strips`` returns ``(xs, None)``; 2D ``pads`` returns ``(xs, ys)``.
    Validates integer RC-node indices, bounds, non-overlap, positive finite
    pitches, and exact header electrode completeness; does not require at least
    two strips, uniform spacing, or sorted column order (those remain
    prerequisites of ``eta_position`` alone).
    """
    names = _validated_electrode_names(electrodes, f"{device.det_name}: resistive_layer")
    layer = device.device_dict.get("resistive_layer")
    if not isinstance(layer, dict):
        raise ValueError(f"{device.det_name}: resistive_layer definition must be a mapping")
    if getattr(device, "resistive_layer", None) != layer:
        raise ValueError(
            f"{device.det_name}: device.resistive_layer does not match device_dict['resistive_layer']; "
            "construct a new Detector with the updated configuration"
        )
    has_strips = "strips" in layer
    has_pads = "pads" in layer
    if has_strips == has_pads:
        raise ValueError(
            f"{device.det_name}: resistive_layer must define exactly one of 'strips' or 'pads'"
        )
    pitch_x = _finite_real(device.p_x, f"{device.det_name}: p_x")
    if pitch_x <= 0.0:
        raise ValueError(f"{device.det_name}: p_x must be positive, got {pitch_x!r}")
    _finite_real(device.l_x, f"{device.det_name}: l_x")
    count_x = _finite_real(device.x_ele_num, f"{device.det_name}: x_ele_num")
    if count_x < 1.0 or not float(count_x).is_integer():
        raise ValueError(f"{device.det_name}: x_ele_num must be a positive integer, got {device.x_ele_num!r}")
    if has_pads:
        pitch_y = _finite_real(device.p_y, f"{device.det_name}: p_y")
        if pitch_y <= 0.0:
            raise ValueError(f"{device.det_name}: p_y must be positive, got {pitch_y!r}")
        _finite_real(device.l_y, f"{device.det_name}: l_y")
        count_y = _finite_real(device.y_ele_num, f"{device.det_name}: y_ele_num")
        if count_y < 1.0 or not float(count_y).is_integer():
            raise ValueError(f"{device.det_name}: y_ele_num must be a positive integer, got {device.y_ele_num!r}")

    defined = physical_electrodes(device)
    by_name = {elec.name: elec for elec in defined}
    expected_set = set(by_name)
    given_set = set(names)
    if given_set != expected_set:
        unknown = sorted(given_set - expected_set)
        missing = sorted(expected_set - given_set)
        kind = "pads" if has_pads else "strips"
        parts = []
        if unknown:
            parts.append(f"unknown {unknown}")
        if missing:
            parts.append(f"missing {missing}")
        raise ValueError(
            f"{device.det_name}: readout electrodes {names} do not match "
            f"resistive_layer.{kind} {list(by_name)} ({'; '.join(parts)})"
        )

    xs = np.empty(len(names), dtype="float64")
    ys = np.empty(len(names), dtype="float64") if has_pads else None
    for idx, name in enumerate(names):
        elec = by_name[name]
        if elec.extent_x is None:
            raise ValueError(f"{device.det_name}: electrode {name!r} has no x extent")
        cx = 0.5 * (float(elec.extent_x[0]) + float(elec.extent_x[1]))
        if not math.isfinite(cx):
            raise ValueError(f"{device.det_name}: electrode {name!r} has non-finite x centre {cx!r}")
        xs[idx] = cx
        if ys is not None:
            if elec.extent_y is None:
                raise ValueError(f"{device.det_name}: electrode {name!r} has no y extent")
            cy = 0.5 * (float(elec.extent_y[0]) + float(elec.extent_y[1]))
            if not math.isfinite(cy):
                raise ValueError(f"{device.det_name}: electrode {name!r} has non-finite y centre {cy!r}")
            ys[idx] = cy
    return xs, ys


def resistive_layer_neighbors(
    xs: np.ndarray, ys: np.ndarray | None, electrodes: Sequence[str]
) -> tuple[tuple[int, ...], ...]:
    """Physical neighbor graph of resistive-layer readout electrodes,
    independent of column order.

    1D (``ys is None``): immediate neighbors along ascending physical ``x``.
    2D (``ys is not None``): axial 4-neighbor topology — immediate neighbors
    along ascending ``x`` within each constant-``y`` row and along ascending
    ``y`` within each constant-``x`` column (tolerance ``COORDINATE_TOLERANCE_UM``).
    Validates non-empty unique electrode names, finite 1D coordinate arrays,
    and distinct electrode centres.
    """
    names = _validated_electrode_names(electrodes, "resistive_layer_neighbors")
    n = len(names)
    xs_arr = _real_1d_coordinates(xs, n, "xs")
    ys_arr = None if ys is None else _real_1d_coordinates(ys, n, "ys")

    adj: list[set[int]] = [set() for _ in range(n)]
    if ys_arr is None:
        order = sorted(range(n), key=lambda k: (float(xs_arr[k]), str(names[k])))
        for a, b in zip(order, order[1:]):
            if abs(float(xs_arr[b]) - float(xs_arr[a])) <= COORDINATE_TOLERANCE_UM:
                raise ValueError(
                    f"electrodes {names[a]!r} and {names[b]!r} coincide at x={xs_arr[a]!r} um"
                )
            adj[a].add(b)
            adj[b].add(a)
        return tuple(tuple(sorted(nbrs)) for nbrs in adj)

    for row in _group_sorted_indices(ys_arr, names):
        row_ordered = sorted(row, key=lambda k: (float(xs_arr[k]), str(names[k])))
        for a, b in zip(row_ordered, row_ordered[1:]):
            if abs(float(xs_arr[b]) - float(xs_arr[a])) <= COORDINATE_TOLERANCE_UM:
                raise ValueError(
                    f"electrodes {names[a]!r} and {names[b]!r} coincide at "
                    f"({xs_arr[a]!r}, {ys_arr[a]!r}) um"
                )
            adj[a].add(b)
            adj[b].add(a)
    for col in _group_sorted_indices(xs_arr, names):
        col_ordered = sorted(col, key=lambda k: (float(ys_arr[k]), str(names[k])))
        for a, b in zip(col_ordered, col_ordered[1:]):
            if abs(float(ys_arr[b]) - float(ys_arr[a])) <= COORDINATE_TOLERANCE_UM:
                raise ValueError(
                    f"electrodes {names[a]!r} and {names[b]!r} coincide at "
                    f"({xs_arr[a]!r}, {ys_arr[a]!r}) um"
                )
            adj[a].add(b)
            adj[b].add(a)
    return tuple(tuple(sorted(nbrs)) for nbrs in adj)


def resistive_layer_geometry(
    device, electrodes: Sequence[str]
) -> tuple[np.ndarray, np.ndarray | None, tuple[tuple[int, ...], ...]]:
    """Name-bound physical centres ``(xs, ys)`` [um] and physical neighbor
    adjacency ``neighbors`` for a resistive-layer device."""
    xs, ys = resistive_layer_centers(device, electrodes)
    neighbors = resistive_layer_neighbors(xs, ys, electrodes)
    return xs, ys, neighbors


def _validated_neighbors(
    neighbors: Sequence[Sequence[int | np.integer]], n: int
) -> tuple[tuple[int, ...], ...]:
    if len(neighbors) != n:
        raise ValueError(f"neighbors length {len(neighbors)} does not match {n} electrodes")
    sets: list[set[int]] = []
    for k, nbrs in enumerate(neighbors):
        seen: set[int] = set()
        for j in nbrs:
            is_py_int = isinstance(j, int) and not isinstance(j, bool)
            is_np_int = isinstance(j, np.generic) and j.dtype.kind in ("i", "u")
            if not (is_py_int or is_np_int):
                raise ValueError(
                    f"neighbor index {j!r} of electrode {k} must be an integer, not {type(j).__name__}"
                )
            idx = int(j)
            if not (0 <= idx < n):
                raise ValueError(
                    f"neighbor index {idx} of electrode {k} is out of range [0, {n})"
                )
            if idx == k:
                raise ValueError(f"electrode {k} cannot list itself as a neighbor")
            if idx in seen:
                raise ValueError(f"electrode {k} repeats neighbor index {idx}")
            seen.add(idx)
        sets.append(seen)
    for k, nbrs_k in enumerate(sets):
        for j in nbrs_k:
            if k not in sets[j]:
                raise ValueError(
                    f"neighbors must be symmetric: electrode {k} lists {j}, "
                    f"but electrode {j} does not list {k}"
                )
    return tuple(tuple(sorted(s)) for s in sets)


def cluster_members(
    amplitudes,
    threshold,
    amplitude_threshold,
    *,
    neighbors: Sequence[Sequence[int | np.integer]] | None = None,
) -> list[int]:
    """Sorted electrode indices of the event's cluster.

    Positive finite amplitudes that reach ``amplitude_threshold`` define
    candidate seeds; each seed merges its immediate neighbours whose positive
    finite amplitude reaches ``threshold``. With ``neighbors=None``, neighbours
    are adjacent column indices ``k - 1`` and ``k + 1``; with ``neighbors``,
    each electrode ``k`` uses its explicit symmetric physical neighbour indices
    ``neighbors[k]``.
    """
    n = len(amplitudes)
    validated = None if neighbors is None else _validated_neighbors(neighbors, n)
    seeds = [
        k
        for k, amplitude in enumerate(amplitudes)
        if math.isfinite(amplitude) and amplitude > 0 and amplitude >= amplitude_threshold
    ]
    members: set[int] = set()
    for k in seeds:
        members.add(k)
        candidates = (
            (j for j in (k - 1, k + 1) if 0 <= j < n)
            if validated is None
            else validated[k]
        )
        for j in candidates:
            amp = amplitudes[j]
            if math.isfinite(amp) and amp > 0 and amp >= threshold:
                members.add(j)
    return sorted(members)


def cluster(
    amplitudes,
    threshold,
    amplitude_threshold,
    *,
    neighbors: Sequence[Sequence[int | np.integer]] | None = None,
) -> tuple[int, float, int]:
    """Size, amplitude-weighted centre and seed index of the event's cluster.

    Positive amplitudes that reach the corresponding thresholds define
    candidate seeds and their immediate neighbours. The member with the
    largest amplitude is the seed, with ties going to the smallest index.
    """
    members = cluster_members(
        amplitudes, threshold, amplitude_threshold, neighbors=neighbors
    )
    if not members:
        return 0, float("nan"), -1
    weights = np.array([amplitudes[j] for j in members], dtype="float64")
    seed = members[int(np.argmax(weights))]
    return len(members), _weighted_average(np.asarray(members, dtype="float64"), weights), seed


def chosen_edges(given, derived, electrodes):
    """The edge the thresholds are set on for each electrode, and a line for
    each electrode whose given edge is not the one its pulse has.

    given : "rising", "falling" or None
    derived : the edge of the pulse of each electrode, as the readout
        derives it from the device and the chain
    None takes the derived edges; a given edge holds for every electrode.
    """
    if given is None:
        return list(derived), []
    if not isinstance(given, str) or given not in EDGE_SIGN:
        raise ValueError(
            f"edge {given!r}: the thresholds are set on a rising (positive pulses) "
            "or a falling (negative pulses) edge"
        )
    notes = [
        f"edge {given} given for {name}, whose pulse is {edge}: its pulses are not seen as the readout makes them"
        for name, edge in zip(electrodes, derived)
        if edge != given
    ]
    return [given] * len(electrodes), notes


def event_table(
    waveforms,
    threshold,
    amplitude_threshold,
    fractions,
    edges,
    *,
    source=None,
    neighbors: Sequence[Sequence[int | np.integer]] | None = None,
):
    """The rows of the events of one job.

    waveforms : the waveforms of the job, as `read_waveforms` gives them; an
        event may hold the waveforms of some of its electrodes only, and its
        t0 [s] may be one for each of them
    threshold, amplitude_threshold : in the unit of the waveforms [V]
    edges : "rising" or "falling" for each electrode, as `chosen_edges`
        gives them
    source : optional path of the input waveform file for diagnostics
    """
    _validate_edges(waveforms.electrodes, edges)
    polarity = [EDGE_SIGN[edge] for edge in edges]
    place = {name: k for k, name in enumerate(waveforms.electrodes)}
    fractions, _ = constant_fractions(fractions)
    if not waveforms.events:
        raise ValueError("the readout holds no event")
    n_base = baseline_points(waveforms.pre_window, waveforms.dt)
    if n_base < 2:
        raise ValueError(
            f"the baseline before the pulse holds {n_base} samples of "
            f"{waveforms.dt:g} s in pre_window {waveforms.pre_window:g} s: "
            "lengthen readout.pre_window_ns"
        )
    width = len(waveforms.electrodes)
    nothing = float("nan")
    columns: dict[str, list] = {name: [] for name in (*EVENT_COLUMNS, *ELECTRODE_COLUMNS, "CFD")}
    for record in waveforms.events:
        context = f"{source}: event {record.event}" if source is not None else f"event {record.event}"
        names = record.electrodes
        if names is None or len(set(names)) != len(names) or not set(names) <= place.keys():
            raise ValueError(f"{context}: waveform electrodes must be known and distinct, got {names}")
        if record.voltage.ndim != 2 or record.voltage.shape[0] != len(names):
            raise ValueError(f"{context}: voltage must have one row per waveform electrode")
        # one start for the event, or one for each of its traces, as of a
        # digitizer whose devices sample on clocks of their own
        starts = finite_starts(record.t0, context)
        if starts.ndim == 0:
            starts = np.broadcast_to(starts, (len(names),))
        elif starts.shape != (len(names),):
            raise ValueError(f"{context} holds {starts.size} t0 values for {len(names)} waveforms: give one start per trace")
        middles = (np.arange(record.voltage.shape[1]) + 0.5) * waveforms.dt
        untraced = {"traced": False, "baseline": nothing, "noise": nothing, "amplitude": nothing, "above": False,
                    "ToA": nothing, "ToT": nothing, "CoG": nothing, "area": nothing}
        rows = [dict(untraced) for _ in range(width)]
        constant = [[nothing] * len(fractions) for _ in range(width)]
        for name, samples, start in zip(names, record.voltage, starts, strict=True):
            k = place[name]
            net, baseline, noise = net_pulse(samples, n_base)
            row, constant[k] = electrode_row(start + middles, waveforms.dt, polarity[k] * net, threshold, fractions)
            rows[k] = {**row, "traced": True, "baseline": baseline, "noise": noise}
        size, center, seed = cluster(
            [row["amplitude"] for row in rows],
            threshold,
            amplitude_threshold,
            neighbors=neighbors,
        )
        columns["event"].append(record.event)
        columns["selected"].append(size > 0)
        columns["cluster_size"].append(size)
        columns["cluster_center"].append(center)
        columns["cluster_seed"].append(seed)
        for name in ELECTRODE_COLUMNS:
            columns[name].append([row[name] for row in rows])
        columns["CFD"].append(constant)
    arrays = {name: np.array(values, dtype=KINDS.get(name, "float64")) for name, values in columns.items()}
    arrays["CFD"] = arrays["CFD"].reshape(len(waveforms.events), width, len(fractions))
    return EventTable(
        list(waveforms.electrodes), float(threshold), float(amplitude_threshold),
        fractions, list(edges), arrays,
    )


HITS = ("deposit", "charge", "signal")


def write_event_table(path, table):
    if table.hits not in HITS:
        raise ValueError(f"hits = {table.hits!r}: one of {', '.join(HITS)}")
    with h5py.File(str(path), "w", track_order=True) as file:
        file.attrs.create("electrodes", table.electrodes, dtype=h5py.string_dtype())
        file.attrs["threshold"] = table.threshold
        file.attrs["amplitude_threshold"] = table.amplitude_threshold
        file.attrs["fractions"] = np.array(table.fractions, dtype="float64")
        file.attrs.create("edge", table.edges, dtype=h5py.string_dtype())
        file.attrs["hits"] = table.hits
        file.attrs["charge_threshold"] = float(table.charge_threshold)
        file.attrs["seed_charge_threshold"] = float(table.seed_charge_threshold)
        for name, values in table.columns.items():
            file[name] = values


def read_event_table(path):
    with h5py.File(str(path), "r") as file:
        legacy_deposit = "clusters" in file and "traced" not in file and "amplitude" not in file
        raw_hits = file.attrs.get("hits", "deposit" if legacy_deposit else "signal")
        hits = raw_hits.decode("utf-8") if isinstance(raw_hits, bytes) else str(raw_hits)
        return EventTable(
            file.attrs["electrodes"].tolist(),
            float(file.attrs["threshold"]),
            float(file.attrs["amplitude_threshold"]),
            tuple(float(part) for part in file.attrs["fractions"]),
            file.attrs["edge"].tolist(),
            {name: file[name][()] for name in file},
            hits=hits,
            charge_threshold=float(file.attrs.get("charge_threshold", math.nan)),
            seed_charge_threshold=float(file.attrs.get("seed_charge_threshold", math.nan)),
        )


def _capacities(digitized, edges):
    """(edge, baseline [V]) of every stored trace of a digitized file.

    A baseline is what `net_pulse` subtracts from that trace, over the
    ``baseline_points`` of the pre-window, the count `event_table` takes; the
    edge is the one its own electrode is read with, ``edges`` mapping an
    electrode to it, so a baseline is never paired with another electrode's
    edge. A trace shorter than that count contributes nothing; event_table is
    what refuses it."""
    count = baseline_points(digitized.pre_window, digitized.sampling_period)
    pairs: list[tuple[str, float]] = []
    if count < 2:
        return pairs
    for event in digitized.events:
        for row, name in enumerate(event.electrodes):
            samples = trace_volts(digitized, event, row)
            if samples.size > count:
                pairs.append((edges[name], net_pulse(samples, count)[1]))
    return pairs


def recorded_waveforms(digitizer_path, trigger_path, amplitudes=(), slot="digitizer", edge=None):
    """The digitized waveforms of the events the trigger recorded, their
    voltages [V], decoded for a real digitizer or read directly for an ideal one,
    and whether an amplitude can reach every threshold of ``amplitudes``.
    The k-th sample of an electrode, from 0, is at its t0 + k sampling_period [s].
    A digitizer file without events is a ValueError.

    ``amplitudes`` are the ``(what, threshold_V)`` settings of the table: a
    threshold has to be finite and no larger than the amplitude the slot's
    ADC can give above its baseline on the edges ``edge`` chooses, as
    ``chosen_edges`` takes it; ``slot`` names the slot of the digitized file
    in their error. A threshold above that amplitude of a range the
    waveforms set, with no sample clipped at the rail of those edges, is no
    error but unreachable (require_reachable_amplitude)."""
    recorded = set(read_triggered(trigger_path).event.tolist())
    try:
        digitized = read_digitized(digitizer_path, slot)
    except FileNotFoundError as error:
        if recorded:
            raise ValueError(f"{digitizer_path}: triggered events {sorted(recorded)} have no digitized waveforms") from error
        raise
    chosen = chosen_edges(edge, digitized.pulse_edge, digitized.electrodes)[0]
    capacities = (
        []
        if not amplitudes
        or digitized.ideal
        or digitized.range_from == "none"
        or not chosen
        else _capacities(digitized, dict(zip(digitized.electrodes, chosen)))
    )
    reached = [
        require_reachable_amplitude(
            digitized, threshold_V, digitizer_path, what, slot, capacities, chosen
        )
        for what, threshold_V in amplitudes
    ]
    if not digitized.events:
        raise ValueError(f"{digitizer_path} holds no event")
    missing = recorded.difference(record.event for record in digitized.events)
    empty = set()
    for record in digitized.events:
        if record.event not in recorded:
            continue
        samples = record.voltage if digitized.ideal else record.code
        if samples is None or not samples.size:
            empty.add(record.event)
    if missing or empty:
        raise ValueError(f"{digitizer_path}: triggered events {sorted(missing | empty)} have no digitized waveforms")
    period = digitized.sampling_period
    events = [
        EventWaveforms(
            record.event,
            # the times of a row are those of the middles of its bins
            record.t0 - 0.5 * period,
            trace_volts(digitized, record),
            list(record.electrodes),
        )
        for record in digitized.events
        if record.event in recorded
    ]
    waveforms = Waveforms(list(digitized.electrodes), period, events, list(digitized.pulse_edge), digitized.pre_window)
    return waveforms, all(reached)


# The value of each cluster column of an event without a cluster.
_NO_CLUSTER = {
    "cluster_size": 0,
    "cluster_center": np.nan,
    "cluster_seed": -1,
    "cluster_x": np.nan,
    "cluster_y": np.nan,
    "clusters": 0,
    "cluster_pixels": 0,
}


def tabulate(
    waveforms,
    source,
    path,
    threshold,
    amplitude_threshold,
    fractions,
    edge,
    *,
    device=None,
    pixels=False,
    reached=True,
):
    """Write the table of the events of `waveforms`, read from `source`, into `path`.
    `reached` False, a threshold no amplitude of the slot reaches (see
    `recorded_waveforms`), keeps every row and selects none of them, whatever
    the other threshold selects.
    With `pixels`, the device is a pixel device whose hits an experiment
    declared: the fired pixels are joined into clusters on the 2D array, as
    the other two sources of hits join them, and an event is selected when
    it has a cluster.

    threshold, amplitude_threshold : [mV]
    edge : "rising", "falling" or None, as `chosen_edges` takes it; each
        electrode whose pulse goes the other way than a given edge is told

    A pulse that is above the threshold at the start or at the end of the
    record has no ToT: the number of such events of each electrode is printed.
    """
    edges, notes = chosen_edges(edge, waveforms.pulse_edge, waveforms.electrodes)
    for note in notes:
        print(f"{source}: {note}")
    threshold *= MILLIVOLT
    amplitude_threshold *= MILLIVOLT
    resistive_geom: tuple[np.ndarray, np.ndarray | None, tuple[tuple[int, ...], ...]] | None = None
    if device is not None and "resistive_layer" in device.device_dict:
        resistive_geom = resistive_layer_geometry(device, waveforms.electrodes)
    neighbors = None if resistive_geom is None else resistive_geom[2]
    if waveforms.events:
        table = event_table(
            waveforms,
            threshold,
            amplitude_threshold,
            fractions,
            edges,
            source=source,
            neighbors=neighbors,
        )
    else:
        table = empty_signal_event_table(
            threshold=threshold,
            amplitude_threshold=amplitude_threshold,
            fractions=fractions,
            electrodes=waveforms.electrodes,
            edges=edges,
        )
    if resistive_geom is not None:
        xs, ys, rl_neighbors = resistive_geom
        n_rows = len(table)
        cluster_x = np.full(n_rows, np.nan, dtype="float64")
        cluster_y = np.full(n_rows, np.nan, dtype="float64")
        if n_rows:
            amplitudes_all = np.asarray(table.columns["amplitude"], dtype="float64")
            for row_i in range(n_rows):
                members = cluster_members(
                    amplitudes_all[row_i],
                    threshold,
                    amplitude_threshold,
                    neighbors=rl_neighbors,
                )
                if not members:
                    continue
                weights = amplitudes_all[row_i, members]
                cluster_x[row_i] = _weighted_average(xs[members], weights)
                if ys is not None:
                    cluster_y[row_i] = _weighted_average(ys[members], weights)
        table.columns["cluster_x"] = cluster_x
        table.columns["cluster_y"] = cluster_y
    elif device is not None:
        if device.is_strip:
            first_x = (device.l_x - device.x_ele_num * device.p_x) / 2
            table.columns["cluster_x"] = first_x + (table.columns["cluster_center"] + 0.5) * device.p_x
            table.columns["cluster_y"] = np.full(len(table), np.nan)
        elif device.electrodes == "pad":
            selected = table.columns["selected"]
            table.columns["cluster_x"] = np.where(selected, device.l_x / 2, np.nan)
            table.columns["cluster_y"] = np.where(selected, device.l_y / 2, np.nan)
        elif pixels and device.is_pixel:
            # Deferred to break the circular import with pixel_clusters.EventTable.
            from .pixel_clusters import fired_from_table
            from .pixel_clusters import pixel_cluster_columns
            from .pixel_clusters import pixel_origin

            fired, weight, seed_threshold = fired_from_table(table, device.x_ele_num, device.y_ele_num)
            first_x, first_y = pixel_origin(device)
            clusters = pixel_cluster_columns(
                fired, weight, seed_threshold, device.p_x, device.p_y, first_x, first_y
            )
            table.columns.update(clusters)
            table.columns["selected"] = clusters["clusters"] > 0
    if not reached:
        print(f"{source}: a threshold no amplitude reaches: none of the {len(table)} events is selected")
        table.columns["selected"] = np.zeros(len(table), dtype=bool)
        for name, value in _NO_CLUSTER.items():
            if name in table.columns:
                table.columns[name] = np.full_like(table.columns[name], value)
    write_event_table(path, table)
    for k, name in enumerate(table.electrodes):
        above = table.columns["above"][:, k]
        missing = int(np.sum(above & np.isnan(table.columns["ToT"][:, k])))
        if missing:
            print(
                f"{source}: electrode {name}: {missing} of {int(np.sum(above))} events "
                "above threshold have no ToT: the pulse is above threshold at the "
                "start or the end of the record"
            )
    return table


def reconstruct(digitizer_path, trigger_path, path, threshold, amplitude_threshold, fractions, edge, *, device=None, pixels=False, slot="digitizer"):
    """Write the table of the events of one job the trigger recorded into
    `path`, as `tabulate` does of their digitized waveforms.
    A trigger that recorded none of the events leaves an empty table and a note.
    A threshold that is not finite, or above the amplitude the slot's ADC can
    give, is a ValueError, as `recorded_waveforms` takes it; above that
    amplitude of a range the waveforms set, with no sample clipped toward the
    pulses, the table keeps the recorded events and selects none."""
    waveforms, reached = recorded_waveforms(
        digitizer_path,
        trigger_path,
        amplitudes=(
            ("reconstruction.threshold", threshold * MILLIVOLT),
            ("reconstruction.amplitude_threshold", amplitude_threshold * MILLIVOLT),
        ),
        slot=slot,
        edge=edge,
    )
    if not waveforms.events:
        seen = read_triggered(trigger_path).events_seen
        print(f"{trigger_path}: the trigger recorded 0 of {seen} events: the event table is empty")
    return tabulate(
        waveforms, digitizer_path, path, threshold, amplitude_threshold, fractions, edge, device=device, pixels=pixels, reached=reached
    )

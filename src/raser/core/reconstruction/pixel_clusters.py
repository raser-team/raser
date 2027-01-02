"""Clusters of a pixel device: fired pixels joined over the 2D array.

A pixel is (i_x, i_y) with i_x < n_x along x and i_y < n_y along y; its
electrode index is k = i_x * n_y + i_y. Its centre is
(first_x + (i_x + 0.5) * p_x, first_y + (i_y + 0.5) * p_y) [um].
For deposits and charges each axis of the array starts at (L - n * p) / 2,
where the currents put it too.

Arrays of a job, one row per event:
    fired   (events, n_x, n_y), bool: the pixel is above threshold
    weight  (events, n_x, n_y), float: what the seed of a cluster is looked
            for in; the amplitude [V] of a pixel, the pairs of a deposit,
            or the net charge [C] of a pixel turned to the sign of the
            net charge of the whole array

Columns `pixel_cluster_columns` gives, each of length events:
    clusters         number of clusters of the event
    cluster_x, cluster_y
                     position of the cluster in the device [um]; NaN unless
                     the event has one cluster
    cluster_pixels   pixels of the cluster; 0 unless the event has one cluster
    cluster_seed     electrode index of the pixel of the cluster with the
                     largest weight; -1 unless the event has one cluster
"""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Iterable
from pathlib import Path

import numpy as np

from raser.core.current.currents import Currents
from raser.core.deposit.deposits import Deposits
from raser.core.deposit.deposits import EventDeposits
from raser.core.deposit.deposits import hits_slot
from raser.core.device.geometry import channel_names, current_channels, sites_per_electrode
from raser.supports import figures

from .event_table import EventTable

CLUSTER_COLUMNS = (
    "clusters",
    "cluster_x",
    "cluster_y",
    "cluster_pixels",
    "cluster_seed",
)
EIGHT_NEIGHBOURS = (
    (-1, -1),
    (-1, 0),
    (-1, 1),
    (0, -1),
    (0, 1),
    (1, -1),
    (1, 0),
    (1, 1),
)


def pixel_origin(device) -> tuple[float, float]:
    """Lower edges [um] of the pixel array in device coordinates."""
    return (
        (device.l_x - device.x_ele_num * device.p_x) / 2,
        (device.l_y - device.y_ele_num * device.p_y) / 2,
    )


def _connected_clusters(
    weights: dict[tuple[int, int], float],
    seed_threshold: float,
    n_y: int,
    p_x: float,
    p_y: float,
    first_x: float = 0.0,
    first_y: float = 0.0,
) -> list[tuple[float, float, int, int]]:
    """Eight-neighbour components using storage proportional to hit pixels."""
    remaining = {pixel for pixel, weight in weights.items() if weight > 0}
    found = []
    while remaining:
        stack = [remaining.pop()]
        component = []
        while stack:
            x, y = stack.pop()
            component.append((x, y))
            for dx, dy in EIGHT_NEIGHBOURS:
                neighbour = (x + dx, y + dy)
                if neighbour in remaining:
                    remaining.remove(neighbour)
                    stack.append(neighbour)

        seed = max(
            (
                (weights[x, y], -(x * n_y + y))
                for x, y in component
                if weights[x, y] >= seed_threshold
            ),
            default=None,
        )
        if seed is None:
            continue
        count = len(component)
        x_c = first_x + (sum(x for x, _ in component) / count + 0.5) * p_x
        y_c = first_y + (sum(y for _, y in component) / count + 0.5) * p_y
        found.append((float(x_c), float(y_c), count, -seed[1]))
    return sorted(found, key=lambda cluster: cluster[3])


def pixel_clusters(
    fired_event: np.ndarray,
    weight_event: np.ndarray,
    seed_threshold: float,
    p_x: float,
    p_y: float,
    first_x: float = 0.0,
    first_y: float = 0.0,
) -> list[tuple[float, float, int, int]]:
    """Clusters (x_c, y_c, n_c, seed_k) of one event, ascending in seed_k.

    fired_event, weight_event : (n_x, n_y); only fired pixels of positive
        weight can join a cluster. A connected set needs at least one pixel
        with weight >= seed_threshold. The
        position [um] is the mean of the centres of its n_c pixels, the seed
        its pixel of the largest weight, the lower k among equal ones.
    """
    if fired_event.shape != weight_event.shape:
        raise ValueError(
            f"fired has shape {fired_event.shape}, weight {weight_event.shape}"
        )
    weights = {
        (int(x), int(y)): float(weight_event[x, y])
        for x, y in zip(*np.nonzero(fired_event), strict=True)
    }
    return _connected_clusters(
        weights, seed_threshold, fired_event.shape[1], p_x, p_y, first_x, first_y
    )


def pixel_cluster_columns(
    fired: np.ndarray,
    weight: np.ndarray,
    seed_threshold: float,
    p_x: float,
    p_y: float,
    first_x: float = 0.0,
    first_y: float = 0.0,
) -> dict[str, np.ndarray]:
    """The columns of CLUSTER_COLUMNS of the events of a job.

    fired, weight : (events, n_x, n_y)
    """
    if fired.ndim != 3 or fired.shape != weight.shape:
        raise ValueError(
            f"fired has shape {fired.shape}, weight {weight.shape}, expected (events, n_x, n_y) for both"
        )
    return _cluster_columns(
        len(fired),
        (
            pixel_clusters(mask, weights, seed_threshold, p_x, p_y, first_x, first_y)
            for mask, weights in zip(fired, weight, strict=True)
        ),
    )


def _cluster_columns(
    events: int, clusters: Iterable[list[tuple[float, float, int, int]]]
) -> dict[str, np.ndarray]:
    columns = {
        "clusters": np.zeros(events, dtype="int64"),
        "cluster_x": np.full(events, np.nan),
        "cluster_y": np.full(events, np.nan),
        "cluster_pixels": np.zeros(events, dtype="int64"),
        "cluster_seed": np.full(events, -1, dtype="int64"),
    }
    for row, found in enumerate(clusters):
        columns["clusters"][row] = len(found)
        if len(found) == 1:
            x_c, y_c, n_c, seed = found[0]
            columns["cluster_x"][row] = x_c
            columns["cluster_y"][row] = y_c
            columns["cluster_pixels"][row] = n_c
            columns["cluster_seed"][row] = seed
    return columns


def fired_from_table(
    table: EventTable, n_x: int, n_y: int
) -> tuple[np.ndarray, np.ndarray, float]:
    """(fired, weight, seed_threshold) of the pixels of an event table: the
    columns above and amplitude [V] by electrode index k = i_x * n_y + i_y,
    and its amplitude_threshold."""
    if len(table.electrodes) != n_x * n_y:
        raise ValueError(
            f"the table has {len(table.electrodes)} electrodes, a {n_x} x {n_y} array has {n_x * n_y}"
        )
    events = len(table)
    fired = table.columns["above"].reshape(events, n_x, n_y)
    weight = table.columns["amplitude"].reshape(events, n_x, n_y)
    return fired, weight, table.amplitude_threshold


def _require_independent_pixels(device, hits: str = "deposit") -> None:
    if not device.is_pixel or "resistive_layer" in device.device_dict:
        raise ValueError(f"{hits} clustering requires independent readout pixels")


def _deposit_weights(
    record: EventDeposits, slot: str, device, first_x: float, first_y: float
) -> dict[tuple[int, int], float]:
    if record.pairs is None:
        raise ValueError(
            f"event {record.event} has no pairs: the ionization is not drawn"
        )
    n_x, n_y = device.x_ele_num, device.y_ele_num
    last_x = first_x + n_x * device.p_x
    last_y = first_y + n_y * device.p_y
    names = np.asarray(record.detector, dtype=str)
    x, y, z = (
        np.asarray(values, dtype="float64") for values in (record.x, record.y, record.z)
    )
    pairs = np.asarray(record.pairs, dtype="float64")
    inside = (
        (names == slot)
        & (pairs > 0)
        & (x >= max(0, first_x))
        & (x <= min(device.l_x, last_x))
        & (y >= max(0, first_y))
        & (y <= min(device.l_y, last_y))
        & (z >= 0)
        & (z <= device.l_z)
    )
    # The far edge of the array is included in the last pixel.
    i_x = np.minimum(np.floor((x[inside] - first_x) / device.p_x), n_x - 1).astype(int)
    i_y = np.minimum(np.floor((y[inside] - first_y) / device.p_y), n_y - 1).astype(int)
    weights: dict[tuple[int, int], float] = {}
    for x_index, y_index, val in zip(i_x, i_y, pairs[inside], strict=True):
        pixel = (int(x_index), int(y_index))
        weights[pixel] = weights.get(pixel, 0.0) + float(val)
    return weights


def table_from_deposits(deposits: Deposits, slot: str, device) -> EventTable:
    """Cluster events in the saved slot energy window.

    Keep the row of each recorded event when the slot is hit at least once.
    """
    _require_independent_pixels(device)
    first_x, first_y = pixel_origin(device)
    records = [(record, hits_slot(deposits, record, slot)) for record in deposits.events]
    if not any(hit for _, hit in records):
        records = []
    events = np.array([record.event for record, _ in records], dtype="int64")
    columns = _cluster_columns(
        len(events),
        (
            _connected_clusters(
                _deposit_weights(record, slot, device, first_x, first_y),
                0.0,
                device.y_ele_num,
                device.p_x,
                device.p_y,
                first_x,
                first_y,
            )
            if hit
            else []
            for record, hit in records
        ),
    )
    return EventTable(
        electrodes=[],
        threshold=0.0,
        amplitude_threshold=0.0,
        fractions=(),
        edges=[],
        columns={"event": events, "selected": columns["clusters"] > 0, **columns},
        hits="deposit",
    )


def fired_from_charges(
    currents: Currents, device, threshold: float, seed_threshold: float
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(events, fired, weight) of the net charges of the pixels in a current
    file. The weight of a pixel is its net charge [C] turned to the sign of
    the net charge of all of them in the event, as the carriers the pixels
    collect have that sign; a pixel fires where it reaches `threshold` [C].
    An event whose net charge is zero fires no pixel; a net charge that is
    not finite is refused, naming its event and electrode."""
    events, fired, weight, _, _ = _charge_hits(currents, device, threshold, seed_threshold)
    return events, fired, weight


def _charge_hits(currents, device, threshold, seed_threshold):
    _require_independent_pixels(device, "charge")
    _check_charge_thresholds(threshold, seed_threshold)
    n_x, n_y = device.x_ele_num, device.y_ele_num
    names = list(currents.electrodes)
    if "electrode_rc" in device.device_dict:
        if names != current_channels(device):
            raise ValueError("Current file sources do not match the ordered pixel sites")
        names = channel_names(device)
    elif len(names) != n_x * n_y:
        raise ValueError(
            f"the currents have {len(currents.electrodes)} electrodes, a {n_x} x {n_y} array has {n_x * n_y}"
        )
    events = np.array([record.event for record in currents.events], dtype="int64")
    charge = np.array([event.charge for event in currents.events], dtype="float64").reshape(
        len(events), n_x * n_y, sites_per_electrode(device)
    ).sum(axis=2)
    for row, record in zip(charge, currents.events):
        bad = np.flatnonzero(~np.isfinite(row))
        if bad.size:
            raise ValueError(
                f"event {record.event}: electrode {names[bad[0]]} has net charge {row[bad[0]]!r} C; "
                "a net charge is finite"
            )
    # math.fsum: the sign of a net charge near zero does not hang on the order of the pixels.
    sign = np.array([np.sign(math.fsum(row)) for row in charge]).reshape(len(events), 1, 1)
    weight = sign * charge.reshape(len(events), n_x, n_y)
    return events, weight >= threshold, weight, names, charge


def _check_charge_thresholds(threshold: float, seed_threshold: float) -> None:
    if not (np.isfinite(threshold) and threshold > 0):
        raise ValueError(f"charge threshold {threshold!r} C: a finite charge above 0")
    if not (np.isfinite(seed_threshold) and seed_threshold >= threshold):
        raise ValueError(
            f"seed charge threshold {seed_threshold!r} C: a finite charge not below the charge threshold {threshold!r} C"
        )


def table_from_charges(
    currents: Currents, device, threshold: float, seed_threshold: float
) -> EventTable:
    """Cluster the pixels that fired on their net charge, event by event, as
    `fired_from_charges` finds them; a cluster needs a pixel that reaches
    `seed_threshold` [C]. Each event of the current file is a row; `charge`
    holds the net charge [C] of each electrode as the file has it."""
    events, fired, weight, names, charge = _charge_hits(currents, device, threshold, seed_threshold)
    first_x, first_y = pixel_origin(device)
    columns = pixel_cluster_columns(
        fired, weight, seed_threshold, device.p_x, device.p_y, first_x, first_y
    )
    return EventTable(
        electrodes=names,
        threshold=0.0,
        amplitude_threshold=0.0,
        fractions=(),
        edges=[],
        columns={
            "event": events,
            "selected": columns["clusters"] > 0,
            **columns,
            "charge": charge,
        },
        hits="charge",
        charge_threshold=float(threshold),
        seed_charge_threshold=float(seed_threshold),
    )


_LOWER_WORDS = re.compile(r"[a-z0-9]+(?:_[a-z0-9]+)*")
# A hitmap is in mm when a side of the device is this long [um] or longer.
HITMAP_MM_SIDE = 10_000.0
# With more pixels than this along an axis, a hitmap marks each pixel that has
# clusters by a dot: the pixel itself is too small to see.
HITMAP_MARKED_PIXELS = 300
# The room of a hitmap for its axis labels and colour bar [inches].
HITMAP_MARGIN_INCHES = 2.0


def _hitmap_suffix(slot: str) -> str:
    """Return a `figures.save`-compatible suffix for `slot`, keeping lowercase
    `word_word` names unchanged and appending a 6-hex hash when normalizing."""
    if _LOWER_WORDS.fullmatch(slot):
        return slot
    stem = re.sub(r"[^a-z0-9]+", "_", slot.lower()).strip("_") or "slot"
    digest = hashlib.sha256(slot.encode("utf-8")).hexdigest()[:6]
    return f"{stem}_{digest}"


def draw_hitmap(table: EventTable, device, path, slot: str | None = None) -> Path:
    """Draw the positions of the events with one cluster, a bin per pixel,
    as `hitmap` or `hitmap_<slot>` in the folder `path`; returns the png.

    The device keeps its proportions (equal scales of x and y), in mm when a
    side is HITMAP_MM_SIDE or longer and in um otherwise. A pixel without a
    cluster stays white. With more than HITMAP_MARKED_PIXELS pixels along an
    axis a pixel is too small to see: each pixel with clusters is then a dot
    of fixed size at its centre, in the colour of its count. The title is
    the slot and the number of clusters drawn."""
    one = table.columns["clusters"] == 1
    counts, edges_x, edges_y = np.histogram2d(
        table.columns["cluster_x"][one],
        table.columns["cluster_y"][one],
        bins=[device.x_ele_num, device.y_ele_num],
        range=[[0, device.l_x], [0, device.l_y]],
    )
    unit = "mm" if max(device.l_x, device.l_y) >= HITMAP_MM_SIDE else "um"
    to_unit = figures.UNIT["um"] / figures.UNIT[unit]
    width, height = device.l_x * to_unit, device.l_y * to_unit
    figure, axes = figures.new()
    # the long side of the device takes the long side of the panel
    side = figures.WIDTH_INCHES
    figure.set_size_inches(
        side * min(1.0, width / height) + HITMAP_MARGIN_INCHES,
        side * min(1.0, height / width) + HITMAP_MARGIN_INCHES / 2,
    )
    limits = {"cmap": "viridis", "vmin": 1, "vmax": max(counts.max(), 2)}
    if max(counts.shape) > HITMAP_MARKED_PIXELS:
        i_x, i_y = np.nonzero(counts)
        image = axes.scatter(
            (edges_x[i_x] + edges_x[i_x + 1]) / 2 * to_unit,
            (edges_y[i_y] + edges_y[i_y + 1]) / 2 * to_unit,
            c=counts[i_x, i_y],
            s=6,
            linewidths=0,
            **limits,
        )
    else:
        image = axes.pcolormesh(
            edges_x * to_unit,
            edges_y * to_unit,
            np.ma.masked_equal(counts, 0).T,
            **limits,
        )
    axes.set_xlim(0, width)
    axes.set_ylim(0, height)
    axes.set_aspect("equal")
    figures.integers(
        figure.colorbar(image, ax=axes, label="Clusters per pixel").ax, "y"
    )
    axes.set_xlabel(figures.label("x", unit))
    axes.set_ylabel(figures.label("y", unit))
    drawn = f"{int(counts.sum())} single-cluster events"
    axes.set_title(drawn if slot is None else f"{slot}: {drawn}")
    if slot is None:
        return figures.save(figure, path, "hitmap")
    return figures.save(figure, path, "hitmap", _hitmap_suffix(slot))

"""The result of one point of hbf: the pad each alpha hits, its time of
arrival, the energy of its time of flight and the flux on each pad."""

from __future__ import annotations

import json
import math
import numbers
from functools import partial
from pathlib import Path

import h5py
import numpy as np

from raser.core.analysis.collection import efficiency_spread
from raser.core.analysis.collection import energy_resolution
from raser.core.analysis.collection import event_collection
from raser.core.analysis.resolution import TooFewValues
from raser.core.analysis.signals import energy_spread
from raser.core.analysis.signals import event_energies
from raser.core.deposit.deposits import read_deposits
from raser.lifecycle.nodes import node_dir
from raser.stages.analysis import collect
from raser.stages.analysis import job_currents
from raser.stages.analysis import point_tables
from raser.stages.analysis import slice_file
from raser.supports import figures

from .tof import tof_energy


def hit_rows(table):
    """One row per selected event of a reconstruction table: the pad with the
    largest amplitude, and its quantities.

    Amplitudes of untraced electrodes are NaN and do not take part in the
    choice. table.columns["selected"] picks the events. Returns a dict of
    arrays, one value per selected event, each at the hit pad:
        event      Geant4 event number
        pad        index into table.electrodes
        ToA        time of arrival [s]
        CFD50      time of the constant fraction 0.5 [s]
        amplitude  [V]
    """
    try:
        k = table.fractions.index(0.5)
    except ValueError:
        raise ValueError("reconstruction.fractions holds no 0.5: the hits need CFD50") from None
    selected = table.columns["selected"]
    amplitudes = table.columns["amplitude"][selected]
    pads = np.nanargmax(amplitudes, axis=1)
    rows = np.arange(len(pads))
    return {
        "event": table.columns["event"][selected].astype("int64"),
        "pad": pads.astype("int64"),
        "ToA": table.columns["ToA"][selected][rows, pads],
        "CFD50": table.columns["CFD"][selected][:, :, k][rows, pads],
        "amplitude": amplitudes[rows, pads],
    }


def flight_distance(experiment, nodes):
    """The distance [m] from the source to the device of a job.

    experiment, nodes : a job as lifecycle hands it out, the experiment folder
        and the node of each of its slices.

    Only axial setups whose source has no explicit ``at``/``towards`` placement
    and whose ``along_beam`` holds only ``gap`` items between ``"source"`` and
    the first ``slot`` are supported; those gaps are summed [um] and converted
    to m.
    """
    path = node_dir(experiment, "deposit", nodes["deposit"]) / "node.json"
    g4setup = json.loads(path.read_text())["inputs"]["components"]["g4setup"]
    source = g4setup.get("source")
    if isinstance(source, dict) and ("at" in source or "towards" in source):
        raise ValueError(
            f"{path}: hbf flight_distance does not support custom source.at/towards placement"
        )
    along_beam = g4setup["along_beam"]
    if "source" not in along_beam:
        raise ValueError(f"{path}: the along_beam of the g4setup holds no source followed by a slot: {along_beam}")
    distance = 0.0
    slot_item = None
    for item in along_beam[along_beam.index("source") + 1:]:
        if isinstance(item, dict) and "slot" in item:
            slot_item = item
            break
        if isinstance(item, dict) and "gap" in item and len(item) == 1:
            distance += item["gap"]
        else:
            raise ValueError(
                f"{path}: hbf flight_distance supports only gaps between source and the first slot, got {item!r}"
            )
    if slot_item is None:
        raise ValueError(f"{path}: the along_beam of the g4setup holds no source followed by a slot: {along_beam}")
    slot_name = slot_item["slot"]
    slot_overrides = g4setup.get("slots") or {}
    override = slot_overrides.get(slot_name, {}) if isinstance(slot_overrides, dict) else {}
    for axis in ("rotation_x", "rotation_y"):
        angle = override.get(axis, slot_item.get(axis, 0.0)) if isinstance(override, dict) else slot_item.get(axis, 0.0)
        if angle:
            raise ValueError(
                f"{path}: hbf flight_distance does not support tilted slot {slot_name!r} ({axis}={angle})"
            )
    if distance <= 0.0:
        raise ValueError(f"{path}: hbf flight_distance must be positive, got {distance} um")
    return distance * 1.0e-6


def pad_areas(experiment, nodes):
    """The area [cm^2] of each pad of the device of a job.

    experiment, nodes : a job as lifecycle hands it out, the experiment folder
        and the node of each of its slices.

    A pad of resistive_layer["pads"] holds its RC nodes from i0 to i1 along x
    and j0 to j1 along y, both ends included, each p_x by p_y um. Returns a
    dict, pad name -> area.
    """
    path = node_dir(experiment, "deposit", nodes["deposit"]) / "node.json"
    device = json.loads(path.read_text())["inputs"]["components"]["device"]
    p_x, p_y = device["p_x"], device["p_y"]
    return {
        name: (i1 - i0 + 1) * p_x * (j1 - j0 + 1) * p_y * 1.0e-8
        for name, (i0, i1, j0, j1) in device["resistive_layer"]["pads"].items()
    }


def _check_time_bin(
    value, name: str = "analysis.time_bin_ns", *, scale: float = 1.0
) -> float:
    """Validate that a time-bin width is a finite positive real number (not a bool)."""
    if isinstance(value, (bool, np.bool_, np.timedelta64)) or not isinstance(
        value, numbers.Real
    ):
        raise ValueError(f"{name} = {value!r} must be a finite positive number")
    try:
        width = float(value)
    except (TypeError, ValueError, OverflowError) as error:
        raise ValueError(
            f"{name} = {value!r} must be a finite positive number"
        ) from error
    with np.errstate(over="ignore", under="ignore"):
        scaled = width * scale
    if not (
        math.isfinite(width)
        and width > 0.0
        and math.isfinite(scaled)
        and scaled > 0.0
    ):
        raise ValueError(f"{name} = {value!r} must be a finite positive number")
    return width


def flux(times, pads, names, areas, time_bin):
    """Counts and flux of the hits on each pad in time bins.

    times     : time of arrival [s] of every hit
    pads      : index into `names` of the pad of every hit
    names     : pad names
    areas     : pad name -> area [cm^2]
    time_bin  : width of a bin [s]

    Bins start at the bin edge at or below the earliest hit and end at the
    first edge above the latest one. Returns the edges [s] and a dict,
    pad name -> (counts, flux), where counts is the histogram of the hits of
    that pad [int64] and flux = counts / (area * time_bin) [cm^-2 s^-1].
    """
    time_bin = _check_time_bin(time_bin)
    times = np.asarray(times, dtype="float64")
    pads = np.asarray(pads)
    if pads.size and not np.issubdtype(pads.dtype, np.integer):
        raise ValueError(f"pads has dtype {pads.dtype}: pad indices are integers")
    pads = pads.astype("int64")
    if times.shape != pads.shape:
        raise ValueError(f"times and pads have different shapes: {times.shape} and {pads.shape}")
    outside = pads[(pads < 0) | (pads >= len(names))]
    if outside.size:
        raise ValueError(f"pad index {int(outside[0])} is not one of the {len(names)} pads")
    if times.size == 0:
        raise ValueError("no hit: the flux needs at least one")
    if not np.all(np.isfinite(times)):
        raise ValueError("times must contain only finite values")
    with np.errstate(over="ignore", invalid="ignore"):
        scaled = np.floor(times / time_bin)
    if not np.all(np.isfinite(scaled)) or float(np.max(np.abs(scaled))) >= float(1 << 53):
        raise ValueError("times / analysis.time_bin_ns exceeds exact integer bin range")
    indices = scaled.astype("int64")
    with np.errstate(over="ignore", under="ignore"):
        lower_edges = indices * time_bin
        upper_edges = (indices + 1) * time_bin
    if not (np.all(np.isfinite(lower_edges)) and np.all(np.isfinite(upper_edges))):
        raise ValueError("time bin edges overflow float64")
    indices = np.where(times < lower_edges, indices - 1, indices)
    indices = np.where(times >= upper_edges, indices + 1, indices)
    first = int(indices.min())
    last = int(indices.max())
    n = last - first + 1
    max_flux_cells = 10_000_000
    cells = n * max(len(names), 1)
    if cells > max_flux_cells:
        raise ValueError(
            f"analysis.time_bin_ns requires {n} time bins across {len(names)} pads "
            f"({cells} cells), exceeding limit {max_flux_cells}"
        )
    with np.errstate(over="ignore", under="ignore"):
        edges = np.arange(first, last + 2, dtype="int64") * time_bin
    # np.spacing of the largest finite float64 is inf; its predecessor has the
    # same exponent and the exact finite ULP, so use that instead.
    max_float = np.finfo(np.float64).max
    safe_edges = np.where(np.abs(edges) == max_float, np.nextafter(edges, 0.0), edges)
    if (
        not np.all(np.isfinite(edges))
        or not np.all(np.diff(edges) > 0.0)
        or bool(np.any(np.spacing(safe_edges) > time_bin))
    ):
        raise ValueError(
            "time bin edges are not strictly increasing finite float64 values"
        )
    bin_ids = indices - first
    if not np.all((edges[bin_ids] <= times) & (times < edges[bin_ids + 1])):
        raise ValueError(
            "hit times cannot be placed in strictly half-open float64 time bins"
        )
    result = {}
    for index, name in enumerate(names):
        area = float(areas[name])
        with np.errstate(over="ignore", under="ignore"):
            denom = area * time_bin
        if not (
            math.isfinite(area)
            and area > 0.0
            and math.isfinite(denom)
            and denom > 0.0
        ):
            raise ValueError(
                f"flux normalization area * time_bin for {name!r} must be finite and positive"
            )
        counts = np.bincount(bin_ids[pads == index], minlength=n).astype("int64")
        with np.errstate(over="ignore", divide="ignore", invalid="ignore"):
            rate = counts / denom
        if not np.all(np.isfinite(rate)):
            raise ValueError(f"flux values for {name!r} overflow float64")
        result[name] = (counts, rate)
    return edges, result


def write_hbf_point(jobs, folder, time_bin):
    """Write the result of one point of hbf into `folder`.

    jobs     : (experiment folder, slice -> node) pairs, as lifecycle hands them out
    folder   : where result.json, hits.h5 and the plots go; the plots in plots/
    time_bin : width of a bin of the flux [s]

    result.json holds `collection`, `energy_resolution`, `deposited_energy`,
    `timing`, `pads` and `tof`; hits.h5 holds one row per hit, with the pad
    names in its `pads` attribute. Returns what the point has no result of
    for too few events or no hits, items separated by "; ", or None.
    """
    time_bin = _check_time_bin(time_bin)
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    tables = point_tables(jobs)
    if not tables:
        raise ValueError("the jobs recorded no event")
    names = tables[0][3].electrodes

    collected: dict[str, list] = {name: [] for name in ("job", "event", "pad", "ToA", "CFD50", "truth", "amplitude", "energy_tof")}
    distance = None
    areas = None
    for place, experiment, nodes, table in tables:
        rows = hit_rows(table)
        earliest = {
            event.event: min(event.t)
            for event in read_deposits(str(slice_file(experiment, nodes, "deposit"))).events
        }
        here = flight_distance(experiment, nodes)
        if distance is None:
            distance = here
        elif here != distance:
            raise ValueError(f"the jobs of the point fly {distance} m and {here} m: the time of flight needs one distance")
        these = pad_areas(experiment, nodes)
        if areas is None:
            areas = these
        elif these != areas:
            raise ValueError(f"the jobs of the point have pad areas {areas} and {these}: the flux needs one set")
        collected["job"].append(np.full(len(rows["event"]), place, dtype="int64"))
        collected["event"].append(rows["event"])
        collected["pad"].append(rows["pad"])
        collected["ToA"].append(rows["ToA"])
        collected["CFD50"].append(rows["CFD50"])
        collected["truth"].append(np.array([earliest[number] for number in rows["event"]], dtype="float64"))
        collected["amplitude"].append(rows["amplitude"])
        collected["energy_tof"].append(np.array([
            tof_energy(here, time) if np.isfinite(time) else np.nan
            for time in rows["ToA"]
        ], dtype="float64"))
    hits = {name: np.concatenate(values) for name, values in collected.items()}

    missing = []
    result = {}
    no_drift: list[int] = []
    # every job's currents, also of one whose trigger recorded no event
    efficiencies, charges = event_collection(job_currents(jobs, tables)[0], no_drift=no_drift)
    try:
        result["collection"] = efficiency_spread(efficiencies)
    except TooFewValues as too_few:
        result["collection"] = {"events": len(efficiencies), "error": str(too_few)}
        missing.append(f"no efficiency: {too_few}")
    if no_drift:
        result["collection"]["left_out"] = len(no_drift)
    result["energy_resolution"] = {
        "charge": energy_resolution(charges),
        "amplitude": energy_resolution(hits["amplitude"]),
    }
    deposit_paths = [slice_file(experiment, nodes, "deposit") for experiment, nodes in jobs]
    result["deposited_energy"] = energy_spread(event_energies(deposit_paths))
    result["timing"] = {"events": sum(len(table) for *_, table in tables), "selected": len(hits["amplitude"])}
    pads = {}
    for index, name in enumerate(names):
        count = int(np.sum(hits["pad"] == index))
        if not count:
            continue
        times = hits["ToA"][hits["pad"] == index]
        times = times[np.isfinite(times)]
        pads[name] = {
            "hits": count,
            "timed": int(times.size),
            "toa_mean_s": float(np.mean(times)) if times.size else None,
            "toa_std_s": float(np.std(times, ddof=1)) if times.size >= 2 else None,
        }
    result["pads"] = pads
    result["tof"] = {"distance_m": distance, "time_bin_s": time_bin}

    finite = np.isfinite(hits["ToA"])
    flux_data = (
        flux(hits["ToA"][finite], hits["pad"][finite], names, areas, time_bin)
        if np.any(finite)
        else None
    )

    (folder / "result.json").write_text(json.dumps(result, indent=2) + "\n")

    with h5py.File(folder / "hits.h5", "w") as file:
        for name in ("job", "event", "pad"):
            file[name] = hits[name].astype("int64")
        for name in ("ToA", "CFD50", "truth", "amplitude", "energy_tof"):
            file[name] = hits[name]
        file.attrs.create("pads", names, dtype=h5py.string_dtype())

    pictures = folder / "plots"
    nanosecond = 1.0e-9
    if flux_data is not None:
        edges, per_pad = flux_data

        figure, axes = figures.new(rows=len(names))
        axes = np.atleast_1d(axes)
        for index, name in enumerate(names):
            counts, _ = per_pad[name]
            if np.any(counts):
                axes[index].stairs(
                    counts, edges / nanosecond, fill=True, color=figures.HISTOGRAM,
                )
            axes[index].set_ylim(bottom=0)
            hit_count = int(counts.sum())
            hit_word = "hit" if hit_count == 1 else "hits"
            axes[index].set_title(f"{name} ({hit_count} {hit_word})")
            axes[index].set_ylabel("Events")
            axes[index].set_xlim(edges[0] / nanosecond, edges[-1] / nanosecond)
            figures.integers(axes[index], "y")
        axes[-1].set_xlabel("Time of arrival [ns]")
        figures.save(figure, pictures, "hit_time")

        figure, axes = figures.new(rows=len(names))
        axes = np.atleast_1d(axes)
        for index, name in enumerate(names):
            _, rate = per_pad[name]
            axes[index].stairs(rate, edges / nanosecond, fill=True, color=figures.HISTOGRAM)
            axes[index].set_ylim(bottom=0)
            axes[index].set_title(f"{name}, time bin {time_bin / nanosecond:g} ns")
            axes[index].set_ylabel("Flux [cm$^{-2}$ s$^{-1}$]")
            axes[index].set_xlim(edges[0] / nanosecond, edges[-1] / nanosecond)
        axes[-1].set_xlabel("Time [ns]")
        figures.save(figure, pictures, "flux")

    if np.any(np.isfinite(hits["energy_tof"])):
        figure, axis = figures.new()
        axis.hist(hits["energy_tof"][np.isfinite(hits["energy_tof"])], bins=60,
                  histtype="stepfilled", color=figures.HISTOGRAM)
        axis.set_xlabel("Energy from time of flight [MeV]")
        axis.set_ylabel("Events")
        figures.integers(axis, "y")
        figures.save(figure, pictures, "energy_tof")

    if not len(hits["ToA"]):
        missing.append("no hit: no flux")
    return "; ".join(missing) or None


def analyse(root, generation):
    """The last stage of hbf: the result of every point of the run of the
    experiment in `root` whose views are in `generation`, with the time bin of the flux from analysis.time_bin_ns [ns]."""
    config = json.loads((Path(root) / "config.json").read_text())
    if "analysis" not in config or "time_bin_ns" not in config["analysis"]:
        raise KeyError("analysis.time_bin_ns: the time bin of the flux [ns]")
    time_bin_ns = _check_time_bin(config["analysis"]["time_bin_ns"], scale=1.0e-9)
    return collect(
        root,
        generation,
        write=partial(write_hbf_point, time_bin=time_bin_ns * 1.0e-9),
        settings={"time_bin_ns": time_bin_ns},
    )

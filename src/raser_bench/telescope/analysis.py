"""Spatial resolution analysis of a beam telescope point and across scan points.

Reads each slot's `reconstruction.<slot>.h5` across all jobs of a point, maps
Experiment slot roles (`"reference"` -> `"reference"`, `"tested"` -> `"dut"`),
places the layers via `layout_of(devices, g4setup)`, fits straight reference
tracks and computes DUT residuals via `raser.core.analysis.tracking`.

Writes into each point's analysis node:
  - `events.h5`: one row per selected event across all jobs of the point, with
    global cluster coordinates, track parameters, chi2 and residuals [um];
  - `result.json`: total/selected event counts, selection rate, slot list and
    roles, and per-DUT truncated-Gaussian residual fit widths [um];
  - `plots/track_job<job>_<event>.{png,pdf}` for up to `analysis.plots` selected
    events collected across jobs in order;
  - `plots/residual_<slot>.{png,pdf}` for each DUT slot when selected > 0.

The events of a job are those any slot's table records. A slot whose
reconstruction node finished with zero events has no table and takes part
with no event, so the events of the other slots count and are not selected;
a job where no slot recorded an event adds nothing, whatever it deposited.

Across multiple completed scan points, writes `<root>/analysis/points.json`,
with the fit, or the reason there is none, of each DUT axis of each point,
and, for a single numeric scan axis, `<root>/analysis/trend.{png,pdf}` of
the axes fitted with a finite error, when there is at least one.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from functools import partial
from pathlib import Path
from typing import Any

import h5py
import numpy as np

from raser.core.analysis.tracking import FACINGS
from raser.core.analysis.tracking import Placement
from raser.core.analysis.tracking import SlotHits
from raser.core.analysis.tracking import TrackEvents
from raser.core.analysis.tracking import draw_residual
from raser.core.analysis.tracking import draw_track
from raser.core.analysis.tracking import residual_widths
from raser.core.analysis.tracking import track_events
from raser.core.deposit.along_beam import slot_names
from raser.core.deposit.simulate_deposits import layout_of
from raser.core.device import build_device as bdv
from raser.core.reconstruction.event_table import read_event_table
from raser.lifecycle import nodes
from raser.lifecycle import workflow
from raser.lifecycle.experiment import REFERENCE
from raser.lifecycle.experiment import TESTED
from raser.lifecycle.workflow import batches
from raser.lifecycle.workflow import complete_points
from raser.lifecycle.workflow import jobs_of_points
from raser.lifecycle.workflow import set_apart
from raser.stages.analysis import link_across
from raser.stages.analysis.across_points import scanned_options
from raser.stages.analysis.files import job_file
from raser.stages.analysis.files import slice_file
from raser.supports import figures

ROLE_MAP: dict[str, str] = {
    REFERENCE: "reference",
    TESTED: "dut",
}

_REQUIRED_CLUSTER_COLUMNS = ("clusters", "cluster_x", "cluster_y")
# what points.json keeps of each residual axis of a point, fitted or not
_POINT_KEYS = ("events", "sigma", "sigma_error", "sigma68", "degenerate", "error")


def _fitted(fit: Mapping[str, Any]) -> bool:
    """A residual axis the trend draws: a fit with a finite sigma and
    sigma_error (an axis with an error carries no sigma_error)."""
    return bool(
        np.isfinite(fit.get("sigma", np.nan))
        and np.isfinite(fit.get("sigma_error", np.nan))
    )


def _validate_plots(value: Any) -> int:
    if value is None:
        raise ValueError(
            "analysis.plots is not set in config.json: it is the number of track pictures"
        )
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"analysis.plots is {value!r}: it is a non-negative integer")
    return value


def settings_of(root: str | Path) -> int:
    """Read and validate `analysis.plots` from `<root>/config.json`."""
    config_path = Path(root) / "config.json"
    raw = json.loads(config_path.read_text(encoding="utf-8"))
    section = raw.get("analysis", {})
    if not isinstance(section, dict):
        raise ValueError(f"{config_path}: analysis must be an object")
    return _validate_plots(section.get("plots"))


def components_of(jobs, name: str) -> dict[str, Any]:
    """The component files every job of the point read, from the deposit node."""
    if not jobs:
        raise ValueError(f"{name}: no jobs to analyse")
    found = None
    first = None
    for experiment, chain in jobs:
        folder = nodes.node_dir(experiment, "deposit", chain["deposit"])
        components = nodes.read(folder)["inputs"]["components"]
        if found is None:
            found, first = components, folder
        elif components != found:
            raise ValueError(
                f"{first} and {folder}: the jobs of {name} read different components; "
                "an analysis takes the jobs of one setup"
            )
    assert found is not None
    return found


def roles_of(slots: list[str], slot_specs: Mapping | None = None) -> dict[str, str]:
    """Map Experiment slot roles (`reference`/`tested`) to tracking roles (`reference`/`dut`)."""
    if slot_specs is None:
        from . import Telescope

        slot_specs = Telescope.devices
    roles: dict[str, str] = {}
    for slot in slots:
        if slot not in slot_specs:
            raise ValueError(
                f"slot {slot!r} is not declared in telescope devices {list(slot_specs)}"
            )
        experiment_role = slot_specs[slot].role
        if experiment_role not in ROLE_MAP:
            raise ValueError(
                f"unsupported experiment role {experiment_role!r} for slot {slot!r}"
            )
        roles[slot] = ROLE_MAP[experiment_role]
    return roles


def _ordered_slots(components: Mapping[str, Any], slot_specs: Mapping) -> list[str]:
    g4setup = components.get("g4setup")
    if isinstance(g4setup, Mapping) and "along_beam" in g4setup:
        return slot_names(g4setup)
    return [slot for slot in slot_specs if slot in components]


def devices_of(components: Mapping[str, Any], slots: list[str]) -> dict[str, Any]:
    """Build Detector objects for each placed slot from the deposit node components."""
    devices: dict[str, Any] = {}
    for slot in slots:
        entry = components.get(slot)
        if not isinstance(entry, Mapping) or "device" not in entry:
            raise ValueError(
                f"deposit components have no device definition for slot {slot!r}"
            )
        dev_dict = entry["device"]
        devices[slot] = bdv.Detector(dev_dict["det_name"], dev_dict)
    return devices


def slot_file(experiment, chain: Mapping[str, str], slot: str) -> Path | None:
    """The reconstruction table of `slot` in one job, or None when the slot
    has no table to read: its reconstruction node finished with zero events
    (no deposit or no trigger in that slot), or the whole job recorded no
    event. A file missing otherwise is an error (FileNotFoundError)."""
    name = f"reconstruction.{slot}"
    path = slice_file(experiment, chain, name)
    if path.exists():
        return path
    node = chain.get(name)
    if node is not None:
        folder = nodes.node_dir(experiment, "reconstruction", node)
        if (folder / "node.json").is_file() and nodes.read(folder).get("notes", {}).get(
            "events"
        ) == 0:
            return None
    return job_file(experiment, chain, name)


def tracks_of(
    paths: Mapping[str, Path | None],
    devices: Mapping[str, Any],
    layout,
    roles: Mapping[str, str],
) -> TrackEvents:
    """Build SlotHits and Placements from one job's reconstruction tables and fit tracks.

    A slot whose path is None has no table: it takes part with no event, so
    the events of the other slots count and are not selected."""
    slots = [placed.name for placed in layout.slots]
    hits: dict[str, SlotHits] = {}
    placements: dict[str, Placement] = {}
    for placed in layout.slots:
        slot = placed.name
        if paths[slot] is None:
            hits[slot] = SlotHits(
                np.empty(0, dtype="int64"),
                np.empty(0, dtype="int64"),
                np.empty(0, dtype="float64"),
                np.empty(0, dtype="float64"),
            )
        else:
            table = read_event_table(str(paths[slot]))
            missing_cols = [
                col for col in _REQUIRED_CLUSTER_COLUMNS if col not in table.columns
            ]
            if missing_cols:
                raise ValueError(
                    f"{paths[slot]}: slot {slot!r} reconstruction table lacks pixel cluster columns {missing_cols}"
                )
            hits[slot] = SlotHits(
                table.columns["event"],
                table.columns["clusters"],
                table.columns["cluster_x"],
                table.columns["cluster_y"],
            )
        device = devices[slot]
        placements[slot] = Placement(
            [placed.front[0], placed.front[1], placed.front[2]],
            placed.facing,
            placed.rotation_z,
            placed.l_x,
            placed.l_y,
            placed.l_z,
            float(device.p_x),
            float(device.p_y),
        )
    return track_events(hits, placements, {slot: roles[slot] for slot in slots})


def _write_events_h5(
    path: Path,
    slots: list[str],
    roles: list[str],
    z: np.ndarray,
    job_tracks: list[tuple[int, TrackEvents]],
) -> None:
    n_slots = len(slots)
    job_parts: list[np.ndarray] = []
    event_parts: list[np.ndarray] = []
    scalar_parts: dict[str, list[np.ndarray]] = {
        name: [] for name in ("kx", "bx", "ky", "by", "chi2")
    }
    matrix_parts: dict[str, list[np.ndarray]] = {
        name: [] for name in ("x", "y", "residual_x", "residual_y")
    }
    for job_index, tracks in job_tracks:
        mask = tracks.columns["selected"]
        count = int(mask.sum())
        if count == 0:
            continue
        job_parts.append(np.full(count, job_index, dtype="int64"))
        event_parts.append(tracks.columns["event"][mask].astype("int64"))
        for name in scalar_parts:
            scalar_parts[name].append(tracks.columns[name][mask].astype("float64"))
        for name in matrix_parts:
            matrix_parts[name].append(tracks.columns[name][mask].astype("float64"))

    with h5py.File(path, "w") as file:
        file.attrs["slots"] = slots
        file.attrs["roles"] = roles
        file.attrs["z"] = np.asarray(z, dtype="float64")
        file["job"] = (
            np.concatenate(job_parts) if job_parts else np.empty((0,), dtype="int64")
        )
        file["event"] = (
            np.concatenate(event_parts)
            if event_parts
            else np.empty((0,), dtype="int64")
        )
        for name, parts in scalar_parts.items():
            file[name] = (
                np.concatenate(parts) if parts else np.empty((0,), dtype="float64")
            )
        for name, parts in matrix_parts.items():
            file[name] = (
                np.concatenate(parts, axis=0)
                if parts
                else np.empty((0, n_slots), dtype="float64")
            )


def write_point(
    jobs,
    components: Mapping[str, Any],
    drawn: int,
    folder: str | Path,
    *,
    slot_specs: Mapping | None = None,
) -> str | None:
    """Write `events.h5`, `result.json` and `plots/` for one scan point into `folder`.

    Returns a summary string of DUT residual axes that lacked enough selected
    events to fit, or None when all DUT fits succeeded.
    """
    drawn = _validate_plots(drawn)
    if slot_specs is None:
        from . import Telescope

        slot_specs = Telescope.devices

    slots_order = _ordered_slots(components, slot_specs)
    devices = devices_of(components, slots_order)
    g4setup = components.get("g4setup")
    layout = layout_of(devices, g4setup)
    slots = [placed.name for placed in layout.slots]
    roles = roles_of(slots, slot_specs)
    role_list = [roles[slot] for slot in slots]
    z = np.array(
        [
            placed.front[2] + FACINGS[placed.facing] * placed.l_z / 2
            for placed in layout.slots
        ],
        dtype="float64",
    )

    job_tracks: list[tuple[int, TrackEvents]] = []
    for index, (experiment, chain) in enumerate(jobs):
        paths = {slot: slot_file(experiment, chain, slot) for slot in slots}
        if all(path is None for path in paths.values()):
            # no slot recorded an event: the job adds nothing to the events
            continue
        tracks = tracks_of(paths, devices, layout, roles)
        job_tracks.append((index, tracks))

    total_events = sum(len(tracks.columns["event"]) for _, tracks in job_tracks)
    selected_events = sum(
        int(tracks.columns["selected"].sum()) for _, tracks in job_tracks
    )
    selection_rate = (selected_events / total_events) if total_events > 0 else None

    out_dir = Path(folder)
    out_dir.mkdir(parents=True, exist_ok=True)
    _write_events_h5(out_dir / "events.h5", slots, role_list, z, job_tracks)

    track_list = [tracks for _, tracks in job_tracks]
    if track_list:
        widths = residual_widths(track_list)
    else:
        widths = {
            slot: {
                axis: {"events": 0, "error": "the jobs recorded no event"}
                for axis in ("x", "y")
            }
            for slot in slots
            if roles[slot] == "dut"
        }

    missing_fits: list[str] = []
    for slot, axes_fit in widths.items():
        for axis in ("x", "y"):
            fit = axes_fit[axis]
            if "error" in fit:
                missing_fits.append(f"{slot}.{axis}: {fit['error']}")

    result = {
        "events": total_events,
        "selected": selected_events,
        "selection_rate": selection_rate,
        "slots": slots,
        "roles": role_list,
        "residual": widths,
    }
    (out_dir / "result.json").write_text(
        json.dumps(result, indent=2) + "\n", encoding="utf-8"
    )

    pictures = out_dir / "plots"
    if drawn > 0:
        remaining = drawn
        for job_index, tracks in job_tracks:
            if remaining <= 0:
                break
            chosen = tracks.columns["event"][tracks.columns["selected"]]
            for event in chosen[:remaining]:
                draw_track(tracks, int(event), pictures, job=job_index)
                remaining -= 1
    if selected_events > 0:
        for slot in widths:
            draw_residual(track_list, slot, widths[slot], pictures)

    return "; ".join(missing_fits) or None


def write_points(points, results: list[dict[str, Any]], folder: str | Path) -> None:
    """Write `points.json` across scan points and `trend.{png,pdf}` for a 1D numeric scan."""
    out_dir = Path(folder)
    out_dir.mkdir(parents=True, exist_ok=True)
    scanned = scanned_options(points)
    rows: list[dict[str, Any]] = []
    dut_slots: list[str] = []
    for (name, options), result in zip(points, results):
        row_residual: dict[str, dict[str, dict[str, Any]]] = {}
        for slot, axes_fit in result.get("residual", {}).items():
            if slot not in dut_slots:
                dut_slots.append(slot)
            row_residual[slot] = {
                axis: {
                    key: axes_fit[axis][key]
                    for key in _POINT_KEYS
                    if key in axes_fit[axis]
                }
                for axis in ("x", "y")
                if axis in axes_fit
            }
        rows.append(
            {
                "point": name,
                **{key: options.get(key) for key in scanned},
                "events": result["events"],
                "selected": result["selected"],
                "selection_rate": result["selection_rate"],
                "residual": row_residual,
            }
        )
    (out_dir / "points.json").write_text(
        json.dumps(rows, indent=2) + "\n", encoding="utf-8"
    )

    numbers = len(scanned) == 1 and all(
        isinstance(row[scanned[0]], (int, float))
        and not isinstance(row[scanned[0]], bool)
        for row in rows
    )
    if not numbers or not dut_slots:
        return
    key = scanned[0]
    rows = sorted(rows, key=lambda row: row[key])
    figure, axes = figures.new(1, 2)
    colors = figures.series(len(dut_slots), False)
    any_plotted = False
    for ax, axis_name in zip(axes, ("x", "y")):
        axis_plotted = False
        for slot, color in zip(dut_slots, colors):
            measured = [
                row
                for row in rows
                if _fitted(row["residual"].get(slot, {}).get(axis_name, {}))
            ]
            if not measured:
                continue
            axis_plotted = True
            ax.errorbar(
                [row[key] for row in measured],
                [row["residual"][slot][axis_name]["sigma"] for row in measured],
                [row["residual"][slot][axis_name]["sigma_error"] for row in measured],
                fmt="o-",
                color=color,
                capsize=3,
                label=slot,
            )
        ax.set_xlabel(key)
        ax.set_ylabel(figures.label(f"Residual σ_{axis_name}", "um"))
        ax.set_ylim(bottom=0)
        if axis_plotted:
            ax.legend()
            any_plotted = True
    if any_plotted:
        figures.save(figure, out_dir, "trend")
    else:
        import matplotlib.pyplot as plt

        plt.close(figure)


def collect(root: str | Path, generation: str) -> None:
    """The last stage of telescope: the spatial resolution of every point of
    the run whose views are in the generation `generation` and whose jobs
    are all done, in the analysis node of the point, nodes/analysis/<node>/,
    which the view of the point in the generation links to; and of several
    points side by side, points.json and the trend, in nodes/across/<node>/,
    which points/<generation>/analysis links to. When every point of the run
    has its result, the generation is published: points/latest links to it."""
    root = Path(root)
    drawn = settings_of(root)
    whole = complete_points(root, generation)
    done: list[tuple[str, dict[str, Any]]] = []
    results: list[dict[str, Any]] = []
    analysed: list[str] = []
    for name, values, jobs, others in jobs_of_points(root, generation):
        if name not in whole:
            print(f"{root}: {name}: no analysis yet, its jobs are not all done")
            continue
        for line in set_apart(others):
            print(f"{root}: {name}: {line}")
        components = components_of(jobs, name)
        inputs = {
            "slice": "analysis",
            "jobs": sorted(sorted(chain.items()) for _, chain in jobs),
            "settings": {"plots": drawn},
        }
        place = nodes.node_dir(root, "analysis", nodes.node_of(inputs))
        written = nodes.found(place, inputs)
        if written is None:
            # another job that ended at the same time analyses the point: wait for its node
            held: Any = nodes.lock(place, wait=True)
            try:
                written = nodes.found(place, inputs)
                if written is None:
                    part = nodes.start(
                        place, "analysis", inputs, {"code": workflow._commit()}, held
                    )
                    error = write_point(jobs, components, drawn, part)
                    nodes.finish(part, notes={"error": error})
            finally:
                if held is not None:
                    held.close()
        if written is not None:
            error = written["notes"].get("error")
        if not workflow.show(root, generation, [((name, "analysis"), place)]):
            print(
                f"{root}: {generation} is no longer the run of its seed label: "
                "its views are left as they are"
            )
            return
        result = json.loads((place / "result.json").read_text(encoding="utf-8"))
        print(
            f"{root}: {name}: {result['selected']}/{result['events']} selected events "
            f"of {batches(jobs)}"
        )
        if error is not None:
            print(f"{place}: {error}")
        print(f"{place / 'result.json'}")
        done.append((name, values))
        results.append(result)
        analysed.append(place.name)
    if len(done) > 1:
        link_across(
            root, generation, done, analysed, partial(write_points, done, results)
        )
    workflow.publish_latest(root, generation, analysed=True)

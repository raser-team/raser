"""The analysis of a pimg point: the WEPL map of the head phantom, from the
deposits and reconstruction tables of all the jobs of the point.

An event takes part when each of the six layers has exactly one cluster. Its
position (x, y) [mm] is the line through the three front clusters at the z of
the centre of the head, and its energies are E_in = the beam energy minus the
deposits of front1 to front3, E_out = the deposits of rear1 to rear3 and the
calorimeter; the water-equivalent path length is wepl(e_in, e_out) [mm].

A proton whose energies are outside ENERGY_MIN <= E_out <= E_in + ROUNDING_MEV
and E_in <= ENERGY_MAX (core/analysis/wepl.py: 10 and 250 MeV) has no WEPL:
it is counted apart (result.json wepl.invalid) and takes no part in any bin,
and the other protons of its job keep theirs; an E_out above E_in within
ROUNDING_MEV counts as E_in. In
each bin of the point, of the protons of all its jobs, a proton is kept when
its E_out is within 5 sigma_MAD of the median of the bin
(core/analysis/resolution.py); the colour of a bin is the median of its kept
protons. The files of the point are events.h5,
result.json and the plots wepl, energy_loss, residual_energy and
track_job<job>_<event>
in the analysis node of the point.
"""

from __future__ import annotations

from collections.abc import Mapping
import json
import math
import os
from pathlib import Path
from typing import IO
from typing import Any
from typing import cast

import h5py
import numpy as np

from raser.core.analysis.resolution import CORE_SIGMAS
from raser.core.analysis.resolution import MAD_TO_SIGMA
from raser.core.analysis.tracking import Placement
from raser.core.analysis.tracking import SlotHits
from raser.core.analysis.tracking import draw_track
from raser.core.analysis.tracking import track_events
from raser.core.analysis.wepl import ENERGY_MAX
from raser.core.analysis.wepl import ENERGY_MIN
from raser.core.analysis.wepl import ROUNDING_MEV
from raser.core.analysis.wepl import wepl
from raser.core.deposit.deposits import read_deposits
from raser.core.deposit.simulate_deposits import layout_of
from raser.core.device import build_device as bdv
from raser.core.reconstruction.event_table import read_event_table
from raser.lifecycle import nodes
from raser.lifecycle import workflow
from raser.lifecycle.workflow import complete_points
from raser.lifecycle.workflow import jobs_of_points
from raser.lifecycle.workflow import set_apart
from raser.stages.analysis import components_of
from raser.stages.analysis import job_file
from raser.stages.analysis import slice_file
from raser.supports import figures

from . import CALORIMETER
from . import POSITIONS
from . import SLOTS
from . import proton_beam_energy

FRONT = POSITIONS[:3]
REAR = POSITIONS[3:]
DEVICE_OF = {
    **{position: "tracker" for position in POSITIONS},
    CALORIMETER: "calorimeter",
}
HISTOGRAM_BINS = 80
# The room of a map for its axis labels and colour bar [inches].
MAP_MARGIN_INCHES = 2.5
MAX_MAP_CELLS = 20_000_000
_MAX_BIN_INDEX = 2**52


def settings_of(root: str | Path) -> tuple[float, int]:
    """The bin width [mm] of the maps and the number of track pictures, from
    the analysis section of the config.json of the experiment in `root`."""
    config_path = Path(root) / "config.json"
    raw = json.loads(config_path.read_text(encoding="utf-8"))
    section = raw.get("analysis", {})
    if not isinstance(section, dict):
        raise ValueError(f"{config_path}: analysis must be an object")
    bin_mm = section.get("wepl_bin")
    if bin_mm is None:
        raise ValueError(
            f"{config_path}: analysis.wepl_bin is not set: it is the bin width of the "
            "WEPL and energy-loss maps [mm]"
        )
    if (
        isinstance(bin_mm, bool)
        or not isinstance(bin_mm, (int, float))
        or not math.isfinite(bin_mm)
        or float(bin_mm) <= 0
    ):
        raise ValueError(
            f"analysis.wepl_bin is {bin_mm!r}: a bin width is a positive finite number"
        )
    drawn = section.get("plots")
    if drawn is None:
        raise ValueError(
            f"{config_path}: analysis.plots is not set: it is the number of track pictures"
        )
    if isinstance(drawn, bool) or not isinstance(drawn, int) or drawn < 0:
        raise ValueError(
            f"analysis.plots is {drawn!r}: it is a non-negative whole number of track pictures"
        )
    return float(bin_mm), drawn


def devices_of(components, source: str | Path) -> dict[str, Any]:
    """The device of every slot of the g4setup, from the component files a
    deposit node recorded; `source` is that node.json, the definition the
    devices name, so no device file of the current project is looked up."""
    return {
        slot: bdv.Detector(str(source), components[DEVICE_OF[slot]]["device"])
        for slot in SLOTS
    }


def tracks_of(paths, devices, layout):
    """The tracks through the six layers: global cluster positions, the line
    through the front three and the residuals of all six.

    paths : position -> the reconstruction table of the job.
    """
    hits = {}
    for position in POSITIONS:
        table = read_event_table(str(paths[position]))
        hits[position] = SlotHits(
            table.columns["event"],
            table.columns["clusters"],
            table.columns["cluster_x"],
            table.columns["cluster_y"],
        )
    placements = {}
    for position in POSITIONS:
        placed = layout.slot(position)
        device = devices[position]
        placements[position] = Placement(
            [placed.front[0], placed.front[1], placed.front[2]],
            placed.facing,
            placed.rotation_z,
            placed.l_x,
            placed.l_y,
            placed.l_z,
            device.p_x,
            device.p_y,
        )
    roles = {
        position: "reference" if position in FRONT else "dut" for position in POSITIONS
    }
    return track_events(hits, placements, roles)


def head_of(layout, g4setup):
    """The placed head object and its body in the g4setup."""
    for placed in layout.objects:
        if placed.name == "head":
            return placed, g4setup["objects"]["head"]
    raise ValueError("the g4setup has no object 'head' at the z of the map")


def head_passage(body, head, kx, bx, ky, by):
    """The z [um] over which the line x = kx z + bx, y = ky z + by [um] is
    inside the outer surface of the head, (z_in, z_out), or None when the
    line passes outside it. The surface is the box, the outer radius of the
    tube or the outermost ellipsoid that `head` was placed with."""
    low, high = head.z, head.z + head.thickness
    z_0 = (low + high) / 2.0
    half_x, half_y = head.side[0] / 2.0, head.side[1] / 2.0
    d_x = kx * z_0 + bx - head.offset[0]
    d_y = ky * z_0 + by - head.offset[1]
    if body["shape"] == "box":
        for slope, at_centre, half in ((kx, d_x, half_x), (ky, d_y, half_y)):
            if slope == 0:
                if abs(at_centre) > half:
                    return None
                continue
            ends = sorted(((-half - at_centre) / slope, (half - at_centre) / slope))
            low, high = max(low, z_0 + ends[0]), min(high, z_0 + ends[1])
    else:
        # ((kx u + d_x) / half_x)^2 + ((ky u + d_y) / half_y)^2 + curved u^2 = 1,
        # u = z - z_0; a tube does not close along z
        curved = (2.0 / head.thickness) ** 2 if body["shape"] == "ellipsoids" else 0.0
        square = (kx / half_x) ** 2 + (ky / half_y) ** 2 + curved
        linear = 2.0 * (kx * d_x / half_x**2 + ky * d_y / half_y**2)
        constant = (d_x / half_x) ** 2 + (d_y / half_y) ** 2 - 1.0
        if square == 0:
            if constant > 0:
                return None
        else:
            root = linear**2 - 4.0 * square * constant
            if root <= 0:
                return None
            middle = z_0 - linear / (2.0 * square)
            half = math.sqrt(root) / (2.0 * square)
            low, high = max(low, middle - half), min(high, middle + half)
    return (low, high) if low < high else None


def head_band(body, head, tracks, event):
    """The band and the title of the track picture of `event`: the z [mm]
    over which its incoming line is inside the head (`head_passage`),
    labelled, or no band when the line passes outside the head."""
    row = int(np.flatnonzero(tracks.columns["event"] == event)[0])
    passage = head_passage(
        body,
        head,
        *(float(tracks.columns[name][row]) for name in ("kx", "bx", "ky", "by")),
    )
    if passage is None:
        return (
            None,
            f"pimg event {event}: incoming track passes outside the head phantom",
        )
    return (
        (passage[0] / 1000.0, passage[1] / 1000.0, "Head phantom on this track"),
        f"pimg event {event}: incoming track crosses the head phantom",
    )


def summed_energies(deposits):
    """The energy [MeV] deposited in each slot of each event: event -> slot -> sum."""
    sums: dict = {}
    for record in deposits.events:
        of = sums.setdefault(record.event, {})
        for slot, energy in zip(record.detector, record.e):
            of[slot] = of.get(slot, 0.0) + energy
    return sums


def _required_deposit(summed, event, slot):
    """Return a slot's deposit or report the missing pimg requirement."""
    deposits = summed.get(int(event), {})
    if slot not in deposits:
        required = " AND ".join((*FRONT, *REAR, CALORIMETER))
        raise ValueError(
            f"event {int(event)} is missing deposit slot {slot!r}; "
            f"deposit.require of pimg must take all seven layers ({required})"
        )
    return deposits[slot]


def groups_of(bins_x, bins_y):
    """The events of each bin of the maps: (i_x, i_y) -> their indices."""
    groups: dict = {}
    for index, key in enumerate(zip(bins_x.tolist(), bins_y.tolist())):
        groups.setdefault(key, []).append(index)
    return groups


def kept_in(groups, e_out):
    """Whether each event is within 5 sigma_MAD of the median E_out of its bin,
    sigma_MAD = 1.4826 median|E_out - median|."""
    kept = np.zeros(len(e_out), dtype=bool)
    for index in groups.values():
        values = e_out[index]
        median = float(np.median(values))
        sigma = MAD_TO_SIGMA * float(np.median(np.abs(values - median)))
        kept[index] = np.abs(values - median) <= CORE_SIGMAS * sigma
    return kept


def medians_of(groups, values, kept):
    """The median of the kept `values` of each bin that has one."""
    medians = {}
    for key, index in groups.items():
        inside = [i for i in index if kept[i] and np.isfinite(values[i])]
        if inside:
            medians[key] = float(np.median(values[inside]))
    return medians


def _bin_indices(coords_mm: np.ndarray, bin_mm: float, axis_name: str) -> np.ndarray:
    """Integer bin indices for `coords_mm` at width `bin_mm`, refusing int64 overflow."""
    with np.errstate(over="ignore", invalid="ignore"):
        scaled = np.floor(coords_mm / bin_mm + 0.5)
    if not np.all(np.isfinite(scaled)) or np.any(np.abs(scaled) > _MAX_BIN_INDEX):
        raise ValueError(
            f"{axis_name} bin indices overflow safe integer range for "
            f"analysis.wepl_bin={bin_mm} mm; increase analysis.wepl_bin"
        )
    return scaled.astype("int64")


def _map_bounds(
    medians: Mapping[tuple[int, int], float], bin_mm: float, name: str
) -> tuple[int, int, int, int, int, int]:
    """Check the 2D raster grid size against MAX_MAP_CELLS before allocation."""
    first_x = int(min(key[0] for key in medians))
    first_y = int(min(key[1] for key in medians))
    last_x = int(max(key[0] for key in medians))
    last_y = int(max(key[1] for key in medians))
    n_x = last_x - first_x + 1
    n_y = last_y - first_y + 1
    cells = n_y * n_x
    if cells > MAX_MAP_CELLS:
        raise ValueError(
            f"map {name!r} requires a ({n_y}, {n_x}) grid ({cells} cells), exceeding "
            f"the {MAX_MAP_CELLS}-cell budget for analysis.wepl_bin={bin_mm} mm; "
            "increase analysis.wepl_bin"
        )
    return first_x, last_x, first_y, last_y, n_x, n_y


def draw_map(
    medians,
    bin_mm,
    half_x,
    half_y,
    label,
    head,
    offset,
    folder,
    name,
    *,
    title: str | None = None,
):
    """A map of the medians of each bin: x and y [mm], equal aspect, the two
    outlines of the head at the z of its centre with the outer one labelled
    ``Skull boundary``; ``title`` is the figure's top title. The long side of
    the map takes the long side of a panel, and the colour bar stays next to
    the map."""
    bounds = _map_bounds(medians, bin_mm, name) if medians else None
    figure, axis = figures.new()
    figure.set_layout_engine("compressed")
    side = figures.WIDTH_INCHES
    figure.set_size_inches(
        side * min(1.0, half_x / half_y) + MAP_MARGIN_INCHES,
        side * min(1.0, half_y / half_x) + MAP_MARGIN_INCHES / 2,
    )
    if bounds is not None:
        first_x, last_x, first_y, last_y, n_x, n_y = bounds
        colours = np.full((n_y, n_x), np.nan)
        for (i_x, i_y), value in medians.items():
            colours[i_y - first_y, i_x - first_x] = value
        edges_x = (np.arange(first_x, last_x + 2) - 0.5) * bin_mm
        edges_y = (np.arange(first_y, last_y + 2) - 0.5) * bin_mm
        image = axis.pcolormesh(edges_x, edges_y, colours, cmap="viridis")
        figure.colorbar(image, ax=axis, label=label)
    if isinstance(head, Mapping) and head.get("shape") == "ellipsoids":
        theta = np.linspace(0.0, 2.0 * np.pi, 361)
        for idx, shell in enumerate(head["shells"]):
            a, b = shell["semi_axes"][0], shell["semi_axes"][1]
            axis.plot(
                offset[0] / 1000.0 + a / 1000.0 * np.cos(theta),
                offset[1] / 1000.0 + b / 1000.0 * np.sin(theta),
                color="black",
                linewidth=1,
                label="Skull boundary" if idx == 0 else None,
            )
        if head["shells"]:
            axis.legend(
                loc="lower center",
                bbox_to_anchor=(0.5, 1.01),
                fontsize="small",
                frameon=False,
            )
    axis.set_xlim(-half_x, half_x)
    axis.set_ylim(-half_y, half_y)
    axis.set_aspect("equal")
    axis.set_xlabel(figures.label("x", "mm"))
    axis.set_ylabel(figures.label("y", "mm"))
    if title:
        figure.suptitle(title)
    figures.save(figure, folder, name)


def draw_residual(e_out, kept, folder):
    """The histogram of E_out of the protons with E_out in [ENERGY_MIN,
    ENERGY_MAX], the kept and the cut ones in two colours; the others are
    counted in the legend only."""
    figure, axis = figures.new()
    finite = np.isfinite(e_out) & (e_out >= ENERGY_MIN) & (e_out <= ENERGY_MAX)
    if finite.any():
        low, high = float(e_out[finite].min()), float(e_out[finite].max())
        if low == high:
            low = max(ENERGY_MIN, low - 1.0)
            high = min(ENERGY_MAX, high + 1.0)
        kept_counts, _, _ = axis.hist(
            e_out[kept & finite],
            bins=HISTOGRAM_BINS,
            range=(low, high),
            color=figures.HISTOGRAM,
            label=f"kept {int((kept & finite).sum())} of {len(e_out)}",
        )
        cut_counts, _, _ = axis.hist(
            e_out[~kept & finite],
            bins=HISTOGRAM_BINS,
            range=(low, high),
            color=figures.HOLE,
            alpha=0.7,
            label=f"cut {int((~kept & finite).sum())}, "
            f"outside [{ENERGY_MIN:g}, {ENERGY_MAX:g}] MeV {int((~finite).sum())}",
        )
        figures.events(axis, counts=np.add(kept_counts, cut_counts))
        axis.legend()
    axis.set_xlabel("E_out [MeV]")
    axis.set_title("Calorimeter residual proton energy")
    figures.save(figure, folder, "residual_energy")


def write_point(jobs, components, bin_mm, drawn, folder):
    """events.h5, result.json and the plots of the point, in `folder`.

    jobs : (experiment folder, slice -> node) pairs, as lifecycle hands them out.
    components : the component files the deposit nodes of the jobs read.
    """
    if not jobs:
        raise ValueError("no jobs to analyse")
    experiment, chain = jobs[0]
    snapshot = nodes.node_dir(experiment, "deposit", chain["deposit"]) / "node.json"
    devices = devices_of(components, snapshot)
    g4setup = components["g4setup"]
    layout = layout_of(devices, g4setup)
    head, body = head_of(layout, g4setup)
    beam = proton_beam_energy(components["source"])
    head_z = head.z + head.thickness / 2.0

    columns: dict = {
        name: []
        for name in (
            "job",
            "event",
            "x_mm",
            "y_mm",
            "e_in",
            "e_out",
            "delta_e",
            "wepl_mm",
            "bins_x",
            "bins_y",
        )
    }
    drawable = []  # (job, tracks) of the jobs with selected protons, in order
    for index, (experiment, chain) in enumerate(jobs):
        paths = {
            position: job_file(experiment, chain, f"reconstruction.{position}")
            for position in POSITIONS
        }
        missing = sorted(position for position, path in paths.items() if path is None)
        if len(missing) == len(paths):
            continue  # the job recorded no event: it adds no proton
        if missing:
            raise ValueError(
                f"job {index} of {experiment} {sorted(chain.items())} has no "
                f"reconstruction for {missing}: it has the other positions"
            )
        tracks = tracks_of(paths, devices, layout)
        selected = tracks.columns["selected"]
        events = tracks.columns["event"][selected]
        x_mm = (
            tracks.columns["kx"][selected] * head_z + tracks.columns["bx"][selected]
        ) / 1000.0
        y_mm = (
            tracks.columns["ky"][selected] * head_z + tracks.columns["by"][selected]
        ) / 1000.0

        summed = summed_energies(
            read_deposits(str(slice_file(experiment, chain, "deposit")))
        )
        e_in = np.array(
            [
                beam - sum(_required_deposit(summed, event, slot) for slot in FRONT)
                for event in events
            ],
            dtype="float64",
        )
        e_out = np.array(
            [
                sum(
                    _required_deposit(summed, event, slot)
                    for slot in (*REAR, CALORIMETER)
                )
                for event in events
            ],
            dtype="float64",
        )
        delta_e = e_in - e_out
        wepl_mm = np.full(len(events), np.nan)
        e_out_clamped = np.minimum(e_out, e_in)
        valid = (
            np.isfinite(x_mm)
            & np.isfinite(y_mm)
            & np.isfinite(e_in)
            & np.isfinite(e_out)
            & (e_in >= ENERGY_MIN)
            & (e_in <= ENERGY_MAX)
            & (e_out >= ENERGY_MIN)
            & (e_out <= e_in + ROUNDING_MEV)
            & (e_out_clamped >= ENERGY_MIN)
            & (e_out_clamped <= e_in)
        )
        if valid.any():
            wepl_mm[valid] = wepl(e_in[valid], e_out_clamped[valid])

        bins_x = np.zeros(len(events), dtype="int64")
        bins_y = np.zeros(len(events), dtype="int64")
        if valid.any():
            bins_x[valid] = _bin_indices(x_mm[valid], bin_mm, "x")
            bins_y[valid] = _bin_indices(y_mm[valid], bin_mm, "y")

        for name, values in (
            ("job", np.full(len(events), index, dtype="int64")),
            ("event", events.astype("int64")),
            ("x_mm", x_mm),
            ("y_mm", y_mm),
            ("e_in", e_in),
            ("e_out", e_out),
            ("delta_e", delta_e),
            ("wepl_mm", wepl_mm),
            ("bins_x", bins_x),
            ("bins_y", bins_y),
        ):
            columns[name].append(values)
        if len(events):
            drawable.append((index, tracks))

    def column(name, dtype):
        return (
            np.concatenate(columns[name])
            if columns[name]
            else np.array([], dtype=dtype)
        )

    job = column("job", "int64")
    events = column("event", "int64")
    x_mm = column("x_mm", "float64")
    y_mm = column("y_mm", "float64")
    e_in = column("e_in", "float64")
    e_out = column("e_out", "float64")
    delta_e = column("delta_e", "float64")
    wepl_mm = column("wepl_mm", "float64")
    # A proton whose E_out is outside ENERGY_MIN <= E_out <= E_in + ROUNDING_MEV
    # has no WEPL (NaN): it is counted apart and takes no part in the median
    # and MAD of its bin, nor in the protons of a bin.
    valid = np.isfinite(wepl_mm)
    kept = np.zeros(len(wepl_mm), dtype=bool)
    every = groups_of(
        column("bins_x", "int64")[valid], column("bins_y", "int64")[valid]
    )
    where = np.flatnonzero(valid)
    groups = {key: where[index] for key, index in every.items()}
    kept[where] = kept_in(every, e_out[valid])
    counts = [int(kept[index].sum()) for index in groups.values()]
    wepl_medians = medians_of(groups, wepl_mm, kept)
    loss_medians = medians_of(groups, delta_e, kept)

    os.makedirs(folder, exist_ok=True)
    with h5py.File(os.path.join(folder, "events.h5"), "w") as file:
        file["job"] = job
        file["event"] = events
        for name, values in (
            ("x_mm", x_mm),
            ("y_mm", y_mm),
            ("e_in", e_in),
            ("e_out", e_out),
            ("delta_e", delta_e),
            ("wepl_mm", wepl_mm),
        ):
            file[name] = np.asarray(values, dtype="float64")
        file["kept"] = kept

    result = {
        "wepl": {
            "center_mm": wepl_medians.get((0, 0)),
            "invalid": int((~valid).sum()),
            "protons_per_bin": {
                "min": min(counts) if counts else 0,
                "median": float(np.median(counts)) if counts else 0.0,
            },
        }
    }
    with open(os.path.join(folder, "result.json"), "w", encoding="utf-8") as stream:
        stream.write(json.dumps(result, indent=2) + "\n")

    pictures = os.path.join(folder, "plots")
    tracker = devices[POSITIONS[0]]
    half_x, half_y = tracker.l_x / 2000.0, tracker.l_y / 2000.0
    draw_map(
        wepl_medians,
        bin_mm,
        half_x,
        half_y,
        "WEPL [mm]",
        body,
        head.offset,
        pictures,
        "wepl",
        title="Proton CT: Water-Equivalent Path Length (WEPL)",
    )
    draw_map(
        loss_medians,
        bin_mm,
        half_x,
        half_y,
        "Energy loss [MeV]",
        body,
        head.offset,
        pictures,
        "energy_loss",
        title="Proton CT: Energy Loss in Head Phantom",
    )
    draw_residual(e_out, kept, pictures)
    left = drawn
    for index, tracks in drawable:
        if left <= 0:
            break
        chosen = tracks.columns["event"][tracks.columns["selected"]][:left]
        for event in chosen:
            band, title = head_band(body, head, tracks, int(event))
            draw_track(
                tracks,
                int(event),
                pictures,
                job=index,
                ref_label="Front tracker",
                dut_label="Rear tracker",
                fit_label="Incoming track (front fit)",
                highlight_z_mm=band,
                title=title,
            )
        left -= len(chosen)


def collect(root: str | Path, generation: str) -> None:
    """The last stage of pimg: the WEPL map of every point of the run whose
    views are in the generation `generation` and whose jobs are all done,
    from the deposits and reconstruction tables of its jobs, in the analysis
    node of the point, nodes/analysis/<node>/, which the view of the point
    in the generation links to. When every point of the run has its map, the
    generation is published: points/latest links to it. The points are not
    put side by side.

    The node of a point is named by the jobs it takes together and by the
    analysis settings: other jobs are another node, and another bin width or
    number of pictures is another node. One that is there is used as it is."""
    root = Path(root)
    bin_mm, drawn = settings_of(root)
    whole = complete_points(root, generation)
    if not whole:
        return
    point_nodes: list[tuple[str, Path]] = []
    for name, _, jobs, others in jobs_of_points(root, generation):
        if name not in whole:
            print(f"{root}: {name}: no analysis yet, its jobs are not all done")
            continue
        for line in set_apart(others):
            print(f"{root}: {name}: {line}")
        components = components_of(jobs, name)
        inputs = {
            "slice": "analysis",
            "jobs": sorted(sorted(chain.items()) for _, chain in jobs),
            "settings": {"wepl_bin": bin_mm, "plots": drawn},
        }
        place = nodes.node_dir(root, "analysis", nodes.node_of(inputs))
        if nodes.found(place, inputs) is None:
            # another job that ended at the same time analyses the point: wait for its node
            held = cast("IO[str] | None", nodes.lock(place, wait=True))
            try:
                if nodes.found(place, inputs) is None:
                    part = nodes.start(
                        place, "analysis", inputs, {"code": workflow._commit()}, held
                    )
                    write_point(jobs, components, bin_mm, drawn, part)
                    nodes.finish(part)
            finally:
                if held is not None:
                    held.close()
        print(f"{place / 'result.json'}")
        point_nodes.append((name, place))
    if point_nodes and not workflow.link_analyses(root, generation, point_nodes):
        return
    workflow.publish_latest(root, generation, analysed=True, side_by_side=False)

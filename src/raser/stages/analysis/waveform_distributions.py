"""Waveform Landau fits, binned Gaussian timing fits and cluster-size plots for analysis."""

from __future__ import annotations

import itertools
import json
import math
from collections import deque
from pathlib import Path

import numpy as np

from raser.core.analysis.resolution import MINIMUM_EVENTS
from raser.core.analysis.waveform_stats import WaveformStatistics
from raser.core.device.build_device import Detector
from raser.core.reconstruction.event_table import cluster_members
from raser.supports import figures

from .files import device_of

_CANVAS_COUNTER = itertools.count()
_EIGHT_NEIGHBOURS = (
    (-1, -1), (-1, 0), (-1, 1),
    (0, -1),           (0, 1),
    (1, -1),  (1, 0),  (1, 1),
)


def _resolve_device(tables, position: str | None) -> Detector:
    found: tuple[str, Detector] | None = None
    for _, experiment, nodes, _ in tables:
        device = device_of(experiment, nodes, position)
        encoded = json.dumps(device.device_dict, sort_keys=True)
        if found is not None and encoded != found[0]:
            raise ValueError("the jobs of the point have different detector definitions")
        found = (encoded, device)

    assert found is not None
    return found[1]


def _pixel_cluster_mask(
    above_rows: np.ndarray,
    amp_rows: np.ndarray,
    seed: np.ndarray,
    n_x: int,
    n_y: int,
) -> np.ndarray:
    n_events, n_ele = above_rows.shape
    mask = np.zeros((n_events, n_ele), dtype=bool)
    for row in range(n_events):
        seed_idx = int(seed[row])
        grid_fired = (above_rows[row] & (amp_rows[row] > 0)).reshape(n_x, n_y)
        start = (seed_idx // n_y, seed_idx % n_y)
        visited = {start}
        queue = deque([start])
        while queue:
            ix, iy = queue.popleft()
            mask[row, ix * n_y + iy] = True
            for dx, dy in _EIGHT_NEIGHBOURS:
                nx, ny = ix + dx, iy + dy
                if 0 <= nx < n_x and 0 <= ny < n_y and (nx, ny) not in visited and grid_fired[nx, ny]:
                    visited.add((nx, ny))
                    queue.append((nx, ny))
    return mask


def _strip_cluster_mask(
    amp_rows: np.ndarray, threshold: float, amplitude_threshold: float
) -> np.ndarray:
    n_events, n_ele = amp_rows.shape
    mask = np.zeros((n_events, n_ele), dtype=bool)
    for row in range(n_events):
        members = cluster_members(amp_rows[row], threshold, amplitude_threshold)
        if members:
            mask[row, members] = True
    return mask


def _cluster_quantities(
    tables,
    position: str | None,
    device,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    amp_parts: list[np.ndarray] = []
    area_parts: list[np.ndarray] = []
    tot_parts: list[np.ndarray] = []
    size_parts: list[np.ndarray] = []

    for _, _experiment, _job_nodes, table in tables:
        if not len(table):
            continue
        rows = table.columns
        chosen = (rows["clusters"] == 1) if "clusters" in rows else rows["selected"]
        idx = np.flatnonzero(chosen)
        if not idx.size:
            continue
        # a pixel table without a "clusters" column has no declared pixel hits:
        # its cluster sums are skipped, the charge and timing fits stay
        if getattr(device, "is_pixel", False) and "clusters" not in rows:
            continue

        amp_rows = rows["amplitude"][idx]
        area_rows = rows["area"][idx] if "area" in rows else np.full_like(amp_rows, np.nan)
        tot_rows = rows["ToT"][idx]
        above_rows = rows["above"][idx]
        seed = rows["cluster_seed"][idx] if "cluster_seed" in rows else np.nanargmax(amp_rows, axis=1)

        n_ele = len(table.electrodes)
        if n_ele == 1:
            in_cluster = np.ones((len(idx), 1), dtype=bool)
        elif getattr(device, "is_pixel", False):
            if n_ele != int(device.x_ele_num) * int(device.y_ele_num):
                raise ValueError(
                    f"pixel table has {n_ele} electrodes, expected {int(device.x_ele_num) * int(device.y_ele_num)}"
                )
            in_cluster = _pixel_cluster_mask(
                above_rows, amp_rows, seed, int(device.x_ele_num), int(device.y_ele_num)
            )
        else:
            in_cluster = _strip_cluster_mask(amp_rows, table.threshold, table.amplitude_threshold)

        amp_parts.append(np.where(in_cluster, amp_rows, 0.0).sum(axis=1))
        area_parts.append(np.where(in_cluster, area_rows, 0.0).sum(axis=1))
        tot_parts.append(np.where(in_cluster, tot_rows, 0.0).sum(axis=1))
        if "cluster_pixels" in rows:
            size_parts.append(rows["cluster_pixels"][idx].astype("int64"))
        elif "cluster_size" in rows:
            size_parts.append(rows["cluster_size"][idx].astype("int64"))
        else:
            size_parts.append(in_cluster.sum(axis=1).astype("int64"))

    if not amp_parts:
        empty_f = np.empty(0, dtype="float64")
        return empty_f, empty_f, empty_f, np.empty(0, dtype="int64")
    return (
        np.concatenate(amp_parts),
        np.concatenate(area_parts),
        np.concatenate(tot_parts),
        np.concatenate(size_parts),
    )


def _time_names(times: dict[str, np.ndarray]) -> list[str]:
    return [name for name in times if name in ("ToA", "CoG") or name.startswith("CFD")]


def _fit_binned_times(stats: WaveformStatistics, timed: dict[str, np.ndarray], pictures: Path) -> dict[str, dict]:
    channels = _time_names(timed)
    differences = {ch: timed[ch] - timed["truth"] for ch in channels}
    binned_times: dict[str, dict] = {}
    drawings: dict[str, tuple] = {}
    for channel in channels:
        kept: list = []
        binned_times[channel] = stats.time_resolution_fit(
            differences[channel],
            channel,
            "binned",
            x_scale=1.0 / figures.UNIT["ps"],
            x_title=f"{channel} - truth [ps]",
            save_formats=(),
            keep=kept,
        )
        if kept:
            drawings[channel] = kept[0]
    drawn = [channel for channel in channels if channel in drawings][:12]
    if not drawn:
        return binned_times

    import ROOT

    ROOT.gROOT.SetBatch(True)
    ROOT.gStyle.SetOptStat(0)
    cols = min(4, len(drawn))
    rows = math.ceil(len(drawn) / cols)
    canvas = ROOT.TCanvas(
        f"binned_time_diff_{next(_CANVAS_COUNTER)}",
        "",
        figures.CANVAS_WIDTH * cols,
        figures.CANVAS_HEIGHT * rows,
    )

    try:
        canvas.SetCanvasSize(figures.CANVAS_WIDTH * cols, figures.CANVAS_HEIGHT * rows)
        if cols > 1 or rows > 1:
            canvas.Divide(cols, rows)
        for idx, channel in enumerate(drawn):
            stats.draw_time_resolution_fit(drawings[channel], canvas.cd(idx + 1))
        canvas.SaveAs(str(pictures / "binned_time_difference.png"))
        canvas.SaveAs(str(pictures / "binned_time_difference.pdf"))
    finally:
        canvas.Close()
        stats._kept.clear()
    return binned_times


def write_waveform_distributions(result, jobs, position, tables, charges, timed, pictures) -> None:
    """Run WaveformStatistics Landau fits, binned timing fits and cluster-size
    histograms from the reconstruction/current tables and write them into
    `result` and `pictures`."""
    del jobs  # tables already hold each job's experiment folder and slice nodes
    if not tables:
        return

    pictures = Path(pictures)
    pictures.mkdir(parents=True, exist_ok=True)
    device = _resolve_device(tables, position)
    first_table = tables[0][3]
    stats = WaveformStatistics(device, first_table.threshold, first_table.amplitude_threshold)
    stats.output_path = str(pictures)

    cluster_amplitudes, cluster_areas, cluster_tots, cluster_sizes = _cluster_quantities(
        tables, position, device
    )

    result["landau"] = {
        "charge": stats.amplitude_fit(
            charges,
            "charge",
            "landau",
            scale=1.0 / figures.UNIT["fC"],
            unit="fC",
            x_title="Collected charge [fC]",
            filename="landau_charge",
            save_formats=("png", "pdf"),
        ),
        "area": stats.amplitude_fit(
            cluster_areas,
            "area",
            "landau",
            scale=1.0e12,
            unit="mV ns",
            x_title="Pulse area [mV ns]",
            filename="landau_area",
            save_formats=("png", "pdf"),
        ),
        "amplitude": stats.amplitude_fit(
            cluster_amplitudes,
            "amplitude",
            "landau",
            scale=1.0 / figures.UNIT["mV"],
            unit="mV",
            x_title="Amplitude [mV]",
            filename="landau_amplitude",
            save_formats=("png", "pdf"),
        ),
        "ToT": stats.amplitude_fit(
            cluster_tots,
            "ToT",
            "landau",
            scale=1.0 / figures.UNIT["ns"],
            unit="ns",
            x_title="ToT [ns]",
            filename="landau_ToT",
            save_formats=("png", "pdf"),
        ),
    }

    binned_times = _fit_binned_times(stats, timed, pictures)
    enough = any(
        np.count_nonzero(np.isfinite(timed[channel] - timed["truth"])) >= MINIMUM_EVENTS
        for channel in _time_names(timed)
    )
    if enough or "error" not in result["timing"]:
        result["timing"]["binned_times"] = binned_times

    if len(first_table.electrodes) > 1 and len(cluster_sizes) >= 1:
        result["clusters"] = stats.cluster_size_fill(
            cluster_sizes,
            "cluster_size",
            "cluster",
            filename="cluster_size",
            save_formats=("png", "pdf"),
            x_title="Cluster size",
        )

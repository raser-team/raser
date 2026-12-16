"""Analysis of the CEPC Fast Luminosity Monitor (cflm): per-pad deposition and
signal summaries across all 24 pads, bunch-by-bunch 24-pad OR threshold scans
with Poisson-corrected effective counts and relative luminosity statistical
precision (Eq. (1)), and raw-sample-sum TSC vs. integrated/collected charge
(Eq. (2)).

Reference:
    Yanpeng Li et al., "A simulation-based design of the CEPC fast luminosity
    monitor detector using 4H-SiC", JINST 21 (2026) T02009,
    doi:10.1088/1748-0221/21/02/T02009 (arXiv:2507.23368).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from collections.abc import Mapping
from collections.abc import Sequence
from decimal import Decimal
from functools import partial
import json
import math
import numbers
from pathlib import Path
from typing import Any

import h5py
import numpy as np

from raser.core.analysis.across_points import scan_axis_label
from raser.core.analysis.across_points import scanned_options
from raser.core.analysis.timing import noise_only
from raser.core.current.currents import read_currents
from raser.core.deposit.deposits import Deposits
from raser.core.deposit.deposits import drifted
from raser.core.deposit.deposits import read_deposits
from raser.core.readout.waveforms import read_waveforms
from raser.core.reconstruction.event_table import read_event_table
from raser.core.trigger.job import read_triggered
from raser.lifecycle import nodes
from raser.lifecycle.workflow import read_config
from raser.stages.analysis import collect
from raser.stages.analysis import job_file
from raser.stages.analysis import slice_file
from raser.supports import figures

RESULT_FORM = 4
# Li et al., JINST 21 (2026) T02009, Table 1, Position 1 and Eq. (1).
MEAN_PRIMARIES = 3.4
MEAN_SOURCE = "Li et al., JINST 21 (2026) T02009, Table 1, Position 1"
PAPER_DT_S = 1.0e-10
SIDES = ("I", "II")
ROWS = (-3, -2, -1, 0, 1, 2)
COLS = (0, 1)
PADS = tuple(f"{side}_{i}_{j}" for side in SIDES for i in ROWS for j in COLS)
SIDE_I_SLICE = slice(0, len(ROWS) * len(COLS))
SIDE_II_SLICE = slice(len(ROWS) * len(COLS), len(PADS))

# the power of ten from the config unit of a threshold to its SI unit
SI_EXPONENT = {"threshold_uA": -6, "threshold_mV": -3}
REFERENCE = (
    "Yanpeng Li et al., JINST 21 (2026) T02009, "
    "doi:10.1088/1748-0221/21/02/T02009 (arXiv:2507.23368)"
)


def _thresholds(raw: Any, key: str) -> list[float]:
    """A non-empty list of distinct finite non-negative numbers."""
    if raw is None:
        raise ValueError(f"{key} is not set in config.json")
    if not isinstance(raw, list) or not raw:
        raise ValueError(
            f"{key} must be a non-empty list of finite non-negative numbers"
        )
    values: list[float] = []
    for item in raw:
        if isinstance(item, (bool, np.bool_)) or not isinstance(item, numbers.Real):
            raise ValueError(
                f"{key} contains {item!r}: expected a finite non-negative number"
            )
        value = float(item)
        if not math.isfinite(value) or value < 0.0:
            raise ValueError(
                f"{key} contains {item!r}: expected a finite non-negative number"
            )
        if value in values:
            raise ValueError(f"{key} contains duplicate threshold {value:g}")
        values.append(value)
    return values


def settings(current: Any, voltage: Any, where: str = "") -> dict[str, Any]:
    """The settings of a point: the checked thresholds and the fixed mean with
    its source. They name the analysis node and are written to result.json.
    An omitted and a null voltage scan are the same settings."""
    return {
        "current_thresholds_uA": _thresholds(
            current, f"{where}analysis.current_thresholds_uA"
        ),
        "voltage_thresholds_mV": None
        if voltage is None
        else _thresholds(voltage, f"{where}analysis.voltage_thresholds_mV"),
        "mean_primaries_per_bunch": MEAN_PRIMARIES,
        "mean_primaries_per_bunch_source": MEAN_SOURCE,
    }


def settings_of(root: str | Path) -> dict[str, Any]:
    """The settings of the analysis section of the config.json of `root`."""
    # The package builds WORKFLOW with analyse from this module.
    from . import WORKFLOW

    values = read_config(WORKFLOW, root).get("set", {})
    return settings(
        values.get("analysis.current_thresholds_uA"),
        values.get("analysis.voltage_thresholds_mV"),
        f"{Path(root) / 'config.json'}: ",
    )


def to_si(value: float, unit_key: str) -> float:
    """The threshold `value` [μA or mV] in A or V, rounded once from its decimal
    form: 1.9 μA is the float of the decimal 1.9e-6, as float("1.9e-6") is."""
    return float(Decimal(str(value)).scaleb(SI_EXPONENT[unit_key]))


def _trigger_counts(
    triggered_bunches: int, total_bunches: int
) -> dict[str, int | float | None]:
    return {
        "triggered_bunches": triggered_bunches,
        "trigger_rate": triggered_bunches / total_bunches if total_bunches else None,
    }


def poisson_precision(
    triggered_bunches: int,
    total_bunches: int,
) -> dict[str, Any]:
    """Li et al. Eq. (1) uses the OR count N_b in the simulated window."""
    if total_bunches < 0 or not 0 <= triggered_bunches <= total_bunches:
        raise ValueError(
            f"triggered_bunches ({triggered_bunches}) must lie in [0, {total_bunches}]"
        )
    mean = MEAN_PRIMARIES
    effective = (
        triggered_bunches * (mean / -math.expm1(-mean)) if triggered_bunches else None
    )
    return {
        **_trigger_counts(triggered_bunches, total_bunches),
        "zero_probability": math.exp(-mean),
        "effective_counts": effective,
        "relative_precision": 1.0 / math.sqrt(effective)
        if effective is not None
        else None,
        "status": "ok"
        if triggered_bunches
        else ("no_triggers" if total_bunches else "no_bunches"),
    }


def _job_bunch_ids(deposits: Deposits, path: Path) -> range:
    """One row per generated bunch, including empty bunches."""
    generated = deposits.generated_events
    if generated < 0:
        raise ValueError(
            f"{path}: generated_events must be non-negative, got {generated}"
        )
    seen: set[int] = set()
    for record in deposits.events:
        if not 0 <= record.event < generated:
            raise ValueError(f"{path}: event {record.event} outside [0, {generated})")
        if record.event in seen:
            raise ValueError(f"{path}: duplicate event {record.event}")
        seen.add(record.event)
    return range(generated)


def _scan_thresholds(
    peak_matrix: np.ndarray,
    thresholds: Sequence[float],
    *,
    unit_key: str,
    si_key: str,
) -> tuple[list[dict[str, Any]], np.ndarray]:
    """Perform 24-pad OR (plus side I / side II) threshold scan over bunches."""
    n_bunches = int(peak_matrix.shape[0])
    or_flags = np.zeros((n_bunches, len(thresholds)), dtype=bool)
    entries: list[dict[str, Any]] = []
    for idx, threshold in enumerate(thresholds):
        th_si = to_si(threshold, unit_key)
        side_i_hit = np.any(peak_matrix[:, SIDE_I_SLICE] > th_si, axis=1)
        side_ii_hit = np.any(peak_matrix[:, SIDE_II_SLICE] > th_si, axis=1)
        or_flags[:, idx] = side_i_hit | side_ii_hit
        n_i = int(side_i_hit.sum())
        n_ii = int(side_ii_hit.sum())
        overall = poisson_precision(int(or_flags[:, idx].sum()), n_bunches)
        entries.append(
            {
                unit_key: float(threshold),
                si_key: float(th_si),
                **overall,
                "side_I_triggered_bunches": n_i,
                "side_II_triggered_bunches": n_ii,
                "side_I": _trigger_counts(n_i, n_bunches),
                "side_II": _trigger_counts(n_ii, n_bunches),
            }
        )
    return entries, or_flags


def _draw_pad_heatmap(
    values: np.ndarray, colorbar_label: str, folder: Path, name: str
) -> None:
    """Draw one value per pad, in the order of PADS, as the 6x2 grids of
    Side I (-x) and Side II (+x) on one color scale."""
    grids = np.asarray(values, dtype="float64").reshape(
        len(SIDES), len(ROWS), len(COLS)
    )
    color_max = float(grids.max()) if grids.max() > 0.0 else 1.0
    figure, axes = figures.new(1, 2)
    image = None
    for axis, side, grid in zip(axes, SIDES, grids, strict=True):
        image = axis.imshow(
            grid,
            origin="lower",
            aspect="auto",
            cmap="viridis",
            vmin=0.0,
            vmax=color_max,
        )
        axis.set_title(f"Side {side} ({'-' if side == 'I' else '+'}x)")
        axis.set_xticks(range(len(COLS)), [str(col) for col in COLS])
        axis.set_yticks(range(len(ROWS)), [str(row) for row in ROWS])
        axis.set_xlabel("Column index j (along z)")
        axis.set_ylabel("Row index i (along y)")
        for (r_idx, c_idx), val in np.ndenumerate(grid):
            axis.text(
                c_idx,
                r_idx,
                f"{val:.3g}",
                ha="center",
                va="center",
                color="black" if val > 0.6 * color_max else "white",
                fontsize=8,
            )
    assert image is not None
    figure.colorbar(image, ax=list(axes), label=colorbar_label)
    figures.save(figure, folder, name)


# color and marker of the OR or total curve and of the curves of side I and side II
STYLES = (
    (figures.OKABE_ITO[0], "o-"),
    (figures.OKABE_ITO[5], "s--"),
    (figures.OKABE_ITO[6], "^:"),
)
NU_LABEL = r"Relative precision $\nu = 1/\sqrt{N_d}$"


def _draw_threshold_scan(
    current_scan: Sequence[Mapping[str, Any]],
    voltage_scan: Sequence[Mapping[str, Any]],
    total_bunches: int,
    folder: Path,
) -> None:
    """Draw one row per enabled scan."""
    scans = [(current_scan, "threshold_uA", figures.label("Current threshold", "uA"))]
    if voltage_scan:
        scans.append(
            (voltage_scan, "threshold_mV", figures.label("Voltage threshold", "mV"))
        )
    figure, axes = figures.new(len(scans), 2)
    counts = (
        "triggered_bunches",
        "side_I_triggered_bunches",
        "side_II_triggered_bunches",
    )
    for (ax_trig, ax_nu), (scan, x_key, x_label) in zip(
        np.atleast_2d(axes), scans, strict=True
    ):
        items = sorted(scan, key=lambda item: item[x_key])
        xs = [item[x_key] for item in items]
        for text, count_key, (color, fmt) in zip(
            ("OR (24 pads)", "Side I", "Side II"), counts, STYLES, strict=True
        ):
            ax_trig.plot(
                xs, [item[count_key] for item in items], fmt, color=color, label=text
            )
        ax_trig.set_xlabel(x_label)
        ax_trig.set_ylabel("Triggered bunches")
        ax_trig.set_ylim(bottom=0, top=max(total_bunches, 1) * 1.1)
        figures.integers(ax_trig, "y")
        ax_trig.legend()

        finite = [
            (item[x_key], item["relative_precision"])
            for item in items
            if item["relative_precision"] is not None
        ]
        if finite:
            color, fmt = STYLES[0]
            ax_nu.plot(
                *zip(*finite, strict=True), fmt, color=color, label="OR (24 pads)"
            )
            ax_nu.legend()
        else:
            figures.in_frame_note(ax_nu, "No triggered bunches")
        ax_nu.set_xlabel(x_label)
        ax_nu.set_ylabel(NU_LABEL)
        ax_nu.set_ylim(bottom=0)
    figures.save(figure, folder, "threshold_scan")


# the per-bunch, per-pad quantities of events.h5, in the order of PADS
FIELDS = ("edep_MeV", "peak_current_A", "charge_C", "tsc_A", "peak_voltage_V")
# the attributes of events.h5 with the thresholds of the scans, as in the settings
THRESHOLD_ATTRS = ("current_thresholds_uA", "voltage_thresholds_mV")


def _once(numbers: Iterable[int], path: Path | None, where: str) -> set[int]:
    """The event numbers of one file of a pad, each of which appears once."""
    counts = Counter(numbers)
    for number, count in sorted(counts.items()):
        if count > 1:
            raise ValueError(f"{where}: {path}: event {number} appears {count} times")
    return set(counts)


def _rows_of(table: Any, path: Path, where: str) -> tuple[set[int], np.ndarray]:
    """The event numbers, each once, and the `selected` flags of a
    reconstruction table: a one-dimensional integer column and one boolean
    for each of its rows."""
    missing = sorted({"event", "selected"} - set(table.columns))
    if missing:
        raise ValueError(f"{where}: {path}: no column {', '.join(missing)}")
    numbers = np.asarray(table.columns["event"])
    if numbers.ndim != 1 or numbers.dtype.kind not in "iu":
        raise ValueError(
            f"{where}: {path}: event is {numbers.dtype} of shape {numbers.shape}, "
            "not a column of integers"
        )
    flags = np.asarray(table.columns["selected"])
    if flags.dtype != np.bool_ or flags.shape != numbers.shape:
        raise ValueError(
            f"{where}: {path}: selected is {flags.dtype} of shape "
            f"{flags.shape}, not one boolean for each of its {len(numbers)} rows"
        )
    return _once(numbers.tolist(), path, where), flags


def _job_rows(
    job: int,
    experiment: Path,
    chain: Mapping[str, str],
    reconstructed: dict[str, int],
    selected: dict[str, int],
    steps: dict[float, Path],
) -> tuple[dict[str, np.ndarray], int]:
    """One row per generated bunch of a job, empty bunches included, and the
    number of bunches it recorded. Adds the rows of each reconstruction table
    to `reconstructed` and `selected`, and each current time step to `steps`
    with the first file of that step.

    The events of the files of each pad are checked against the deposits
    before any value of a file is placed or its time step taken: the
    currents hold each event the current slice drifts for the pad
    (`drifted`) once and no other, the readout the events of the currents,
    and the reconstruction a subset of the events any pad of the job read
    out (the digitizer gives a pad a noise window for the events it
    missed), each once, possibly none, with one boolean `selected` per row.
    A pad the current slice drifts no event for has a current file without
    events, or none; only a file with events gives a time step. The order of the rows of a file is not
    checked: the files may hold their rows in any order. The readers refuse
    an event column that is not of integers, and a seeded current file
    whose event_seed is not that of the event of its row."""
    dep_path = slice_file(experiment, chain, "deposit")
    deposits = read_deposits(str(dep_path))
    bunches = _job_bunch_ids(deposits, dep_path)
    block = {
        "job": np.full(len(bunches), job, dtype="int64"),
        "event": np.asarray(bunches, dtype="int64"),
        **{key: np.zeros((len(bunches), len(PADS))) for key in FIELDS},
    }
    for record in deposits.events:
        for pad, energy in zip(record.detector, record.e, strict=True):
            if pad not in PADS:
                raise ValueError(
                    f"{dep_path}: event {record.event}: unknown pad {pad!r}"
                )
            block["edep_MeV"][record.event, PADS.index(pad)] += energy

    read_out: set[int] = set()
    tables: list[tuple[str, str, Path]] = []
    missing: list[tuple[str, str, Path, bool]] = []
    for column, pad in enumerate(PADS):
        where = f"job {job}, pad {pad}"
        expected = {record.event for record in drifted(deposits, pad)}
        cur_path = job_file(experiment, chain, f"current.{pad}", deposits=deposits)
        written = None if cur_path is None else read_currents(cur_path)
        currents = [] if written is None else written.events
        found = _once((event.event for event in currents), cur_path, where)
        if found != expected:
            raise ValueError(
                f"{where}: {cur_path or slice_file(experiment, chain, f'current.{pad}')}: "
                f"events {sorted(found ^ expected)} differ from the events "
                f"{sorted(expected)} the current slice drifts for the pad in {dep_path}"
            )
        if written is not None and currents:
            if not math.isfinite(written.dt) or written.dt <= 0:
                raise ValueError(
                    f"{cur_path}: invalid current time step {written.dt} s"
                )
            steps.setdefault(written.dt, cur_path)
            if len(steps) > 1:
                other = next(step for step in steps if step != written.dt)
                raise ValueError(
                    f"{cur_path}: time bins of {written.dt} s, "
                    f"those of the other pads/jobs are {other} s wide"
                )
        ro_path = job_file(experiment, chain, f"readout.{pad}", deposits=deposits)
        waveforms = [] if ro_path is None else read_waveforms(ro_path).events
        waves = _once((wave.event for wave in waveforms), ro_path, where)
        if waves != found:
            raise ValueError(
                f"{where}: {ro_path or slice_file(experiment, chain, f'readout.{pad}')}: "
                f"events {sorted(waves ^ found)} differ from those of the currents {cur_path}"
            )
        for event in currents:
            # the electrodes of a pad are summed before the absolute peak
            wave = event.current.sum(axis=0)
            if wave.size:
                block["peak_current_A"][event.event, column] = np.max(np.abs(wave))
                block["tsc_A"][event.event, column] = np.sum(wave)
            block["charge_C"][event.event, column] = abs(np.sum(event.charge))
        for trace in waveforms:
            if trace.voltage.size:
                block["peak_voltage_V"][trace.event, column] = np.max(
                    np.abs(trace.voltage)
                )

        read_out |= waves
        rec_path = slice_file(experiment, chain, f"reconstruction.{pad}")
        if rec_path.is_file():
            tables.append((pad, where, rec_path))
        else:
            missing.append((pad, where, rec_path, ro_path is not None))
    # checked once every pad is read: a pad with a readout file needs a table
    # as soon as any pad of the job read out an event
    for pad, where, rec_path, has_readout in missing:
        _check_no_table(
            experiment, chain, pad, where, rec_path, has_readout and bool(read_out)
        )
    # the digitizer gives a pad a noise window for each event another pad of
    # the job read out, so its reconstruction may hold those events too
    for pad, where, rec_path in tables:
        rows, flags = _rows_of(read_event_table(rec_path), rec_path, where)
        if rows - read_out:
            raise ValueError(
                f"{where}: {rec_path}: events {sorted(rows - read_out)} are not "
                f"among the waveforms of the job"
            )
        reconstructed[pad] += len(flags)
        selected[pad] += int(flags.sum())
    return block, len(deposits.events)


def _check_no_table(
    experiment: Path,
    chain: Mapping[str, str],
    pad: str,
    where: str,
    rec_path: Path,
    read_out: bool,
) -> None:
    """Refuse a pad without a reconstruction table that should have one: its
    trigger file records an event, its digitizer file holds an event, the
    node of its reconstruction, trigger or digitizer records events, or the
    pad left a readout file in a job that read out an event (`read_out`).
    Without any of these, a node.json that is not an object or whose notes
    are not an object is refused rather than read as no events.
    No waveform is decoded."""
    # A shared trigger writes a file per pad, even for an empty slot, and
    # its node records the events of all of them.
    name = f"trigger.{pad}"
    keys = {
        "reconstruction": f"reconstruction.{pad}",
        "trigger": name,
        "digitizer": f"digitizer.{pad}",
    }
    if name not in chain and "trigger" in chain:
        keys["trigger"] = "trigger"
    trigger = slice_file(experiment, chain, keys["trigger"]).with_name(f"{name}.h5")
    digitizer = slice_file(experiment, chain, f"digitizer.{pad}")
    readout = slice_file(experiment, chain, f"readout.{pad}")
    recorded: list[str] = []
    broken: list[Path] = []
    for stage, key in keys.items():
        record = slice_file(experiment, chain, key).with_name("node.json")
        events = _notes_events(record)
        if events is None:
            broken.append(record)
        elif events > 0:
            recorded.append(stage)
    # The keys of noise_only include every digitized event, without samples.
    if (
        (trigger.is_file() and read_triggered(trigger).event.size > 0)
        or (digitizer.is_file() and bool(noise_only(digitizer)))
        or recorded
        or read_out
    ):
        raise FileNotFoundError(
            f"{where}: no reconstruction table {rec_path}, but the trigger "
            f"{trigger}, the digitizer {digitizer}, the readout {readout} "
            f"or the nodes {recorded} give it events"
        )
    if broken:
        raise ValueError(
            f"{where}: no reconstruction table {rec_path}, and the node records "
            f'{[str(path) for path in broken]} or their "notes" are not objects'
        )


def _notes_events(record: Path) -> int | None:
    """The positive integer notes.events of the node.json `record`, else 0
    (also without the file or its notes); None when the record or its notes
    are not an object."""
    if not record.is_file():
        return 0
    content = nodes.read(record.parent)
    notes = content.get("notes", {}) if isinstance(content, dict) else None
    if not isinstance(notes, dict):
        return None
    events = notes.get("events")
    if isinstance(events, int) and not isinstance(events, bool) and events > 0:
        return events
    return 0


def _result(
    data: Mapping[str, np.ndarray],
    current_dt: float | None,
    setting: Mapping[str, Any],
    *,
    recorded: int,
    reconstructed: Mapping[str, int],
    selected: Mapping[str, int],
    jobs: int,
) -> tuple[dict[str, Any], np.ndarray, np.ndarray]:
    """result.json and the per-bunch OR flags of the current and voltage
    scans, from the per-bunch rows `data` of events.h5 and its time step
    `current_dt` [s] (None without currents), and from what events.h5 does
    not hold: the bunches recorded, the rows reconstructed and selected per
    pad and the number of jobs."""
    total = len(data["event"])
    current_scan, current_or = _scan_thresholds(
        data["peak_current_A"],
        setting["current_thresholds_uA"],
        unit_key="threshold_uA",
        si_key="threshold_A",
    )
    voltage_scan, voltage_or = _scan_thresholds(
        data["peak_voltage_V"],
        setting["voltage_thresholds_mV"] or [],
        unit_key="threshold_mV",
        si_key="threshold_V",
    )

    edep = data["edep_MeV"]
    hits = np.count_nonzero(edep > 0.0, axis=0)
    edep_sum = edep.sum(axis=0)
    peak_i, peak_v = data["peak_current_A"], data["peak_voltage_V"]
    max_i = peak_i.max(axis=0, initial=0.0)
    max_v = peak_v.max(axis=0, initial=0.0)
    per_bunch = max(total, 1)
    pads_summary = {
        pad: {
            "side": pad.split("_")[0],
            "row": int(pad.split("_")[1]),
            "col": int(pad.split("_")[2]),
            "hit_bunches": int(hits[i]),
            "edep_sum_MeV": float(edep_sum[i]),
            "edep_mean_MeV": float(edep_sum[i] / hits[i]) if hits[i] else 0.0,
            "edep_mean_per_bunch_MeV": float(edep_sum[i] / per_bunch),
            "max_current_A": float(max_i[i]),
            "mean_peak_current_A": float(peak_i[:, i].sum() / per_bunch),
            "total_charge_C": float(data["charge_C"][:, i].sum()),
            "tsc_A": float(data["tsc_A"][:, i].sum()),
            "max_voltage_V": float(max_v[i]),
            "mean_peak_voltage_V": float(peak_v[:, i].sum() / per_bunch),
            "reconstructed_events": reconstructed[pad],
            "selected_events": selected[pad],
        }
        for i, pad in enumerate(PADS)
    }

    def sides(key: str) -> tuple[float, float]:
        return (
            float(data[key][:, SIDE_I_SLICE].sum()),
            float(data[key][:, SIDE_II_SLICE].sum()),
        )

    tsc_i, tsc_ii = sides("tsc_A")
    q_i, q_ii = sides("charge_C")
    dt_scale = current_dt if current_dt is not None else 0.0
    result = {
        "reference": REFERENCE,
        "bunches": {
            "total_bunches": total,
            "recorded": recorded,
            "empty": total - recorded,
        },
        "window": {
            "scope": "simulated_bunches",
            "normalized_to_1ms": False,
            "paper_duration_s": 1e-3,
            "jobs": jobs,
        },
        "settings": dict(setting),
        "pads": pads_summary,
        "current_threshold_scan": current_scan,
        "voltage_threshold_scan": voltage_scan,
        "tsc": {
            "formula": "sum_signed_current",
            "matches_paper_10GHz": current_dt == PAPER_DT_S,
            "paper_sampling_rate_Hz": 1.0 / PAPER_DT_S,
            "dt_s": current_dt,
            "sampling_rate_Hz": (1.0 / current_dt) if current_dt is not None else None,
            "total_A": tsc_i + tsc_ii,
            "side_I_A": tsc_i,
            "side_II_A": tsc_ii,
            "integrated_charge_C": {
                "total": (tsc_i + tsc_ii) * dt_scale,
                "side_I": tsc_i * dt_scale,
                "side_II": tsc_ii * dt_scale,
            },
            "collected_charge_C": {"total": q_i + q_ii, "side_I": q_i, "side_II": q_ii},
        },
    }
    return result, current_or, voltage_or


def write_cflm_point(
    jobs: Sequence[tuple[Path, Mapping[str, str]]],
    folder: str | Path,
    current_thresholds_uA: Sequence[float],
    voltage_thresholds_mV: Sequence[float] | None = None,
) -> str | None:
    """Write the point in the actual simulation window, without rescaling to 1 ms."""
    setting = settings(
        list(current_thresholds_uA),
        None if voltage_thresholds_mV is None else list(voltage_thresholds_mV),
    )
    reconstructed = dict.fromkeys(PADS, 0)
    selected = dict.fromkeys(PADS, 0)
    steps: dict[float, Path] = {}
    blocks, recorded = [], 0
    for job, (experiment, chain) in enumerate(jobs):
        block, hit = _job_rows(job, experiment, chain, reconstructed, selected, steps)
        blocks.append(block)
        recorded += hit
    empty = {
        "job": np.empty(0, dtype="int64"),
        "event": np.empty(0, dtype="int64"),
        **{key: np.empty((0, len(PADS))) for key in FIELDS},
    }
    data = {
        key: np.concatenate([value, *(block[key] for block in blocks)])
        for key, value in empty.items()
    }
    del blocks
    current_dt = next(iter(steps), None)
    result, current_or, voltage_or = _result(
        data,
        current_dt,
        setting,
        recorded=recorded,
        reconstructed=reconstructed,
        selected=selected,
        jobs=len(jobs),
    )

    out_dir = Path(folder)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "result.json").write_text(
        json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )
    with h5py.File(out_dir / "events.h5", "w") as file:
        file.attrs.create("pads", list(PADS), dtype=h5py.string_dtype())
        for key in THRESHOLD_ATTRS:
            file.attrs[key] = np.asarray(setting[key] or [], dtype="float64")
        file.attrs["dt_s"] = float("nan") if current_dt is None else current_dt
        for key, values in data.items():
            file[key] = values
        file["current_or"] = current_or
        file["voltage_or"] = voltage_or

    pictures = out_dir / "plots"
    pads = result["pads"]
    _draw_pad_heatmap(
        np.array([pads[pad]["edep_sum_MeV"] for pad in PADS]),
        "Deposited energy [MeV]",
        pictures,
        "pad_edep",
    )
    _draw_pad_heatmap(
        np.array([pads[pad]["max_current_A"] for pad in PADS]) / figures.UNIT["uA"],
        figures.label("Max peak current", "uA"),
        pictures,
        "pad_max_current",
    )
    _draw_pad_heatmap(
        np.array([pads[pad]["max_voltage_V"] for pad in PADS]) / figures.UNIT["mV"],
        figures.label("Max peak voltage", "mV"),
        pictures,
        "pad_max_voltage",
    )
    total = result["bunches"]["total_bunches"]
    _draw_threshold_scan(
        result["current_threshold_scan"],
        result["voltage_threshold_scan"],
        total,
        pictures,
    )
    if total == 0:
        return "no generated bunches"
    if recorded == 0:
        return "no bunch deposited energy in any pad"
    return None


def write_cflm_points(
    points: Sequence[tuple[str, Mapping[str, Any]]],
    results: Sequence[Mapping[str, Any]],
    folder: str | Path,
) -> None:
    """Write cross-point points.json and plots/trend.{png,pdf} for a 1D numeric scan."""
    out_dir = Path(folder)
    out_dir.mkdir(parents=True, exist_ok=True)
    scanned = scanned_options(points)
    rows = [
        {
            "point": name,
            **{key: options.get(key) for key in scanned},
            "total_bunches": result["bunches"]["total_bunches"],
            "recorded_bunches": result["bunches"]["recorded"],
            "tsc": result["tsc"],
            "window": result["window"],
            "settings": result["settings"],
            "current_threshold_scan": result["current_threshold_scan"],
            "voltage_threshold_scan": result["voltage_threshold_scan"],
        }
        for (name, options), result in zip(points, results, strict=True)
    ]
    (out_dir / "points.json").write_text(
        json.dumps(rows, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )

    if len(scanned) != 1 or not all(
        isinstance(row[scanned[0]], (int, float))
        and not isinstance(row[scanned[0]], bool)
        for row in rows
    ):
        return
    key = scanned[0]
    axis_label = scan_axis_label(key)
    ordered = sorted(rows, key=lambda row: float(row[key]))
    xs = [float(row[key]) for row in ordered]
    figure, (ax_trig, ax_tsc, ax_nu) = figures.new(1, 3)

    # _check_result holds every point to the same thresholds, in the same order
    thresholds = [
        entry["threshold_uA"] for entry in ordered[0]["current_threshold_scan"]
    ]
    columns = sorted(range(len(thresholds)), key=thresholds.__getitem__)
    for column, color in zip(columns, figures.series(len(columns), True), strict=True):
        text = f"{thresholds[column]:g} μA"
        entries = [row["current_threshold_scan"][column] for row in ordered]
        ax_trig.plot(
            xs,
            [entry["triggered_bunches"] for entry in entries],
            "o-",
            color=color,
            label=text,
        )
        finite = [
            (x, entry["relative_precision"])
            for x, entry in zip(xs, entries, strict=True)
            if entry["relative_precision"] is not None
        ]
        if finite:
            ax_nu.plot(*zip(*finite, strict=True), "o-", color=color, label=text)
    ax_trig.set_xlabel(axis_label)
    ax_trig.set_ylabel("Triggered bunches (OR)")
    ax_trig.set_ylim(bottom=0)
    figures.integers(ax_trig, "y")
    ax_trig.legend(fontsize=8)

    for tsc_key, text, (color, fmt) in zip(
        ("total_A", "side_I_A", "side_II_A"),
        ("Total", "Side I", "Side II"),
        STYLES,
        strict=True,
    ):
        ax_tsc.plot(
            xs,
            [row["tsc"][tsc_key] / figures.UNIT["uA"] for row in ordered],
            fmt,
            color=color,
            label=text,
        )
    ax_tsc.set_xlabel(axis_label)
    ax_tsc.set_ylabel(figures.label("TSC raw sum", "uA"))
    ax_tsc.legend()

    ax_nu.set_xlabel(axis_label)
    ax_nu.set_ylabel(NU_LABEL)
    ax_nu.set_ylim(bottom=0)
    if ax_nu.lines:
        ax_nu.legend(fontsize=8)
    else:
        figures.in_frame_note(ax_nu, "No finite ν across scan points")
    figures.save(figure, out_dir / "plots", "trend")


def _difference(found: Any, expected: Any, where: str) -> str | None:
    """Where the decoded JSON `found` first differs from `expected`, in keys,
    their order, types or values (NaN differs from everything); None if
    they are the same."""
    if isinstance(expected, dict) and isinstance(found, dict):
        if list(found) != list(expected):
            return f"{where} has the keys {list(found)}, not {list(expected)}"
        pairs: Iterable[tuple[Any, Any, str]] = (
            (found[key], expected[key], f"{where}.{key}") for key in expected
        )
    elif (
        isinstance(expected, list)
        and isinstance(found, list)
        and len(found) == len(expected)
    ):
        pairs = (
            (one, other, f"{where}[{i}]")
            for i, (one, other) in enumerate(zip(found, expected, strict=True))
        )
    else:
        if json.dumps(found) == json.dumps(expected):
            return None
        return f"{where} is {found!r}, not {expected!r}"
    for one, other, there in pairs:
        differs = _difference(one, other, there)
        if differs is not None:
            return differs
    return None


def _count(value: Any, where: str) -> int:
    if type(value) is not int or value < 0:
        raise ValueError(f"{where} is {value!r}, not a non-negative integer")
    return value


def _read_events(
    path: Path, setting: Mapping[str, Any]
) -> tuple[dict[str, np.ndarray], float | None, dict[str, np.ndarray]]:
    """The per-bunch rows of events.h5, its time step [s] (None for the NaN
    of a point without currents) and its OR flags, checked: the datasets and
    attributes written and no other, the bunches of each job numbered 0, 1,
    ... in order, finite per-pad values."""
    if not path.is_file():
        raise ValueError("events.h5 is missing")
    names = {"job", "event", *FIELDS, "current_or", "voltage_or"}
    attrs = {"pads", *THRESHOLD_ATTRS, "dt_s"}
    with h5py.File(path, "r") as file:
        if set(file) != names or set(file.attrs) != attrs:
            raise ValueError(
                f"events.h5: datasets {sorted(file)} and attributes "
                f"{sorted(file.attrs)} are not {sorted(names)} and {sorted(attrs)}"
            )
        if [str(pad) for pad in file.attrs["pads"]] != list(PADS):
            raise ValueError(f"events.h5: pads are not {list(PADS)}")
        for key in THRESHOLD_ATTRS:
            if file.attrs[key].tolist() != (setting[key] or []):
                raise ValueError(f"events.h5: {key} differ from the settings")
        values = {name: file[name][()] for name in names}
        step = np.asarray(file.attrs["dt_s"])
    job, event = values["job"], values["event"]
    for name in ("job", "event"):
        array = values[name]
        if array.ndim != 1 or array.dtype.kind not in "iu":
            raise ValueError(
                f"events.h5: {name} is {array.dtype} of shape {array.shape}, "
                "not a column of integers"
            )
    total = len(event)
    if job.shape != (total,):
        raise ValueError(f"events.h5: job has shape {job.shape}, not ({total},)")
    previous, following = None, 0
    for one_job, one_event in zip(job.tolist(), event.tolist(), strict=True):
        if one_job != previous:
            if previous is not None and one_job < previous:
                raise ValueError(f"events.h5: job {one_job} follows job {previous}")
            previous, following = one_job, 0
        if one_event != following:
            raise ValueError(
                f"events.h5: job {one_job} has event {one_event} where the "
                f"bunch {following} is: each job holds its bunches 0, 1, ... in order"
            )
        following += 1
    for name in FIELDS:
        array = values[name]
        if array.shape != (total, len(PADS)) or array.dtype.kind != "f":
            raise ValueError(
                f"events.h5: {name} is {array.dtype} of shape {array.shape}, "
                f"not ({total}, {len(PADS)}) floats"
            )
        if not np.all(np.isfinite(array)):
            raise ValueError(f"events.h5: {name} is not finite")
    if (
        step.ndim != 0
        or step.dtype.kind != "f"
        or not (np.isnan(step) or (np.isfinite(step) and step > 0))
    ):
        raise ValueError(
            f"events.h5: dt_s is {step!r}, not a positive time step or NaN"
        )
    current_dt = None if np.isnan(step) else float(step)
    if current_dt is None and any(
        np.any(values[name]) for name in ("peak_current_A", "charge_C", "tsc_A")
    ):
        raise ValueError("events.h5: dt_s is NaN, yet it holds currents")
    flags = {name: values.pop(name) for name in ("current_or", "voltage_or")}
    return values, current_dt, flags


def _check_result(
    result: dict[str, Any], folder: Path, *, settings: dict[str, Any]
) -> None:
    """Check both newly written and reused results before linking their views:
    result.json must be, key for key, in order, type for type and value for
    value, what `_result` gives from the rows of events.h5 with the requested
    settings, and its OR flags those of events.h5. Of result.json only what
    events.h5 does not hold is taken: the bunches recorded, the rows
    reconstructed and selected per pad and the number of jobs, each a
    non-negative integer that fits the rows."""
    _check_finite_json(folder, "result.json")
    try:
        data, current_dt, flags = _read_events(Path(folder) / "events.h5", settings)
        total = len(data["event"])
        recorded = _count(result["bunches"]["recorded"], "bunches.recorded")
        hit = int(np.count_nonzero(np.any(data["edep_MeV"] > 0.0, axis=1)))
        if not hit <= recorded <= total:
            raise ValueError(
                f"bunches.recorded is {recorded}, not in [{hit}, {total}]: "
                f"{hit} of the {total} bunches of events.h5 deposited energy"
            )
        jobs = _count(result["window"]["jobs"], "window.jobs")
        if total and not 0 <= int(data["job"].min()) <= int(data["job"].max()) < jobs:
            raise ValueError(
                f"events.h5 holds jobs {data['job'].min()} to {data['job'].max()}, "
                f"not all in [0, {jobs}) of window.jobs"
            )
        pads = result["pads"]
        reconstructed, selected = {}, {}
        for pad in PADS:
            reconstructed[pad] = _count(
                pads[pad]["reconstructed_events"], f"pads.{pad}.reconstructed_events"
            )
            selected[pad] = _count(
                pads[pad]["selected_events"], f"pads.{pad}.selected_events"
            )
            if not selected[pad] <= reconstructed[pad] <= total:
                raise ValueError(
                    f"pads.{pad}: {selected[pad]} selected of "
                    f"{reconstructed[pad]} reconstructed rows and {total} bunches"
                )
        expected, current_or, voltage_or = _result(
            data,
            current_dt,
            settings,
            recorded=recorded,
            reconstructed=reconstructed,
            selected=selected,
            jobs=jobs,
        )
        for name, computed in (("current_or", current_or), ("voltage_or", voltage_or)):
            stored = flags[name]
            if stored.dtype != np.bool_ or not np.array_equal(stored, computed):
                raise ValueError(
                    f"events.h5: {name} is not what the peaks give against the thresholds"
                )
        differs = _difference(result, expected, "result.json")
        if differs is not None:
            raise ValueError(f"{differs}, as events.h5 gives")
    except KeyError as error:
        raise ValueError(f"{folder}: result.json: missing {error}") from error
    except (TypeError, ValueError) as error:
        raise ValueError(f"{folder}: {error}") from error


def _summary(result: dict[str, Any]) -> str:
    bunches = result["bunches"]
    return (
        f"{bunches['recorded']}/{bunches['total_bunches']} bunches hit, "
        f"TSC = {result['tsc']['total_A']:.4g} A"
    )


def _check_across(folder: Path) -> None:
    _check_finite_json(folder, "points.json")


def _check_finite_json(folder: Path, name: str) -> None:
    """Check each number before a later key can overwrite it."""
    table = folder / name

    def _refuse_constant(token: str) -> float:
        raise ValueError(f"{table}: {token} is not a finite number")

    def _finite_float(token: str) -> float:
        value = float(token)
        if not math.isfinite(value):
            raise ValueError(f"{table}: {token} is not a finite number")
        return value

    try:
        json.loads(
            table.read_text(encoding="utf-8"),
            parse_constant=_refuse_constant,
            parse_float=_finite_float,
        )
    except json.JSONDecodeError as error:
        raise ValueError(f"{table}: {error}") from error


def analyse(root: str | Path, generation: str) -> None:
    """Collect the Cflm results with the shared node and publication lifecycle."""
    setting = settings_of(root)
    collect(
        root,
        generation,
        write=partial(
            write_cflm_point,
            current_thresholds_uA=setting["current_thresholds_uA"],
            voltage_thresholds_mV=setting["voltage_thresholds_mV"],
        ),
        settings=setting,
        form=RESULT_FORM,
        check_result=partial(_check_result, settings=setting),
        summary=_summary,
        write_across=write_cflm_points,
        check_across=_check_across,
    )

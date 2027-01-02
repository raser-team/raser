"""The results of the points of an experiment side by side."""

import json
import math
from pathlib import Path

import numpy as np

from raser.supports import figures

from .plots import collection_label
from .signals import event_energies
from .signals import mean_current

KEV_PER_MEV = 1.0e3
# electrodes whose equivalent noise charge differs by no more than this
# fraction at every point share one line of its figure
ENC_ALIKE = 1.0e-3

_SCAN_LABELS: dict[str, tuple[str, str | None]] = {
    "field.voltage": ("Reverse bias", "V"),
    "field.irradiation_flux": ("Irradiation fluence", "cm⁻²"),
    "readout.sheet_resistance": ("Sheet resistance", "Ω"),
    "readout.amplifier_temperature_K": ("Amplifier temperature", "K"),
    "digitizer.sampling_rate_GSps": ("Sampling rate", "GS/s"),
    "digitizer.full_scale_V": ("Full scale", "V"),
    "digitizer.offset_V": ("Offset", "V"),
    "trigger.level_V": ("Trigger level", "V"),
    "reconstruction.threshold": ("Threshold", "mV"),
    "reconstruction.amplitude_threshold": ("Amplitude threshold", "mV"),
    "analysis.time_bin_ns": ("Time bin", "ns"),
}


def scan_axis_label(key: str) -> str:
    """Return a `Quantity [unit]` axis title for a known numeric scan key, or
    the key itself when no physical label is registered."""
    entry = _SCAN_LABELS.get(key)
    if entry is None:
        return key
    quantity, unit = entry
    if unit is None:
        return figures.label(quantity)
    if unit in figures.UNIT:
        return figures.label(quantity, unit)
    return f"{quantity} [{unit}]"


def scanned_options(points):
    """The options that do not have the same value in all points.

    points : (folder name, options) of each point
    """
    keys = sorted({key for _, options in points for key in options})
    return [key for key in keys if len({json.dumps(options.get(key)) for _, options in points}) > 1]


def write_points(points, results, folder, *, position=None):
    """Write points.json into `folder`: one row per point with its scanned
    options and, from its result.json, the number of events of the efficiency
    and of those left out of it (`left_out`), the efficiency
    and its error, the number of selected events and for every time its
    sigma68, sigma and sigma_error [s]; and `energy_resolution`: of the charge
    and of the amplitude that have one, the FWHM / mean of all values
    (`resolution`) and of their core (`core_resolution`); and the
    `equivalent_noise_charge` [electrons] and `strip_capacitance_pF` [pF]
    wherever available. A point without a time resolution has
    no times in its row, one without an efficiency None for it and its error.

    With one scanned option that is a number, also plots/trend.png and plots/trend.pdf: the
    efficiency and the sigma of each CFD fraction against it; energy_resolution
    and, when a point has one, equivalent_noise_charge likewise.

    points  : (folder name, options) of each point
    results : the content of result.json of each point
    """
    folder = Path(folder)
    pictures = folder / "plots"
    if position is not None:
        folder = folder / position
        pictures = pictures / position
    folder.mkdir(parents=True, exist_ok=True)
    scanned = scanned_options(points)
    rows = []
    for (name, options), result in zip(points, results):
        row = {
            "point": name,
            **{key: options.get(key) for key in scanned},
            "events": result["collection"]["events"],
            "left_out": result["collection"].get("left_out", 0),
            "efficiency": result["collection"].get("mean"),
            "efficiency_error": result["collection"].get("mean_error"),
            "selected": result["timing"]["selected"],
        }
        row["energy_resolution"] = {
            name: {key: entry[key] for key in ("resolution", "core_resolution")}
            for name, entry in result["energy_resolution"].items()
            if "error" not in entry
        }
        for field in ("equivalent_noise_charge", "strip_capacitance_pF"):
            if field in result:
                row[field] = result[field]
        for time, width in result["timing"].get("times", {}).items():
            row[time] = {key: width[key] for key in ("sigma68", "sigma", "sigma_error")}
        rows.append(row)
    (folder / "points.json").write_text(json.dumps(rows, indent=2) + "\n")

    numbers = len(scanned) == 1 and all(
        isinstance(row[scanned[0]], (int, float)) and not isinstance(row[scanned[0]], bool) for row in rows
    )
    if not numbers:
        return
    key = scanned[0]
    axis_label = scan_axis_label(key)
    rows = sorted(rows, key=lambda row: row[key])
    figure, (left, right) = figures.new(1, 2)
    collected = [row for row in rows if row["efficiency"] is not None]
    left_xs = np.array([row[key] for row in collected], dtype=float)
    left.errorbar(
        left_xs,
        [row["efficiency"] for row in collected],
        [row["efficiency_error"] for row in collected],
        fmt="o-", color="black", capsize=3,
    )
    left.set_xlabel(axis_label)
    left.set_ylabel(collection_label([row["efficiency"] for row in collected]))
    if 2 <= len(left_xs) <= 8:
        left_gap = float(np.min(np.diff(np.unique(left_xs)))) if len(np.unique(left_xs)) >= 2 else 0.0
        if left_gap > 0.0:
            left.set_xlim(left_xs[0] - 0.25 * left_gap, left_xs[-1] + 0.25 * left_gap)
        left.set_xticks(np.unique(left_xs))
    timed = [row for row in rows if "ToA" in row]
    names = [name for name in timed[0] if name.startswith("CFD")] if timed else []
    right_xs = np.array([row[key] for row in timed], dtype=float)
    unique_right = np.unique(right_xs)
    right_gap = float(np.min(np.diff(unique_right))) if len(unique_right) >= 2 else 0.0
    if len(names) > 1 and right_gap > 0.0:
        half_span = 0.14 * right_gap
        offsets = np.linspace(-half_span, half_span, len(names))
        for x_val in unique_right:
            right.axvline(float(x_val), color="0.85", linestyle=":", linewidth=0.8, zorder=0)
    else:
        offsets = np.zeros(len(names), dtype=float)
    upper = 0.0
    for name, color, dx in zip(names, figures.series(len(names), True), offsets):
        sigmas = np.array([row[name]["sigma"] / figures.UNIT["ps"] for row in timed], dtype=float)
        errors = np.array([row[name]["sigma_error"] / figures.UNIT["ps"] for row in timed], dtype=float)
        finite_s = np.isfinite(sigmas)
        if np.any(finite_s):
            upper = max(upper, float(np.max(sigmas[finite_s])))
        finite_both = finite_s & np.isfinite(errors)
        if np.any(finite_both):
            upper = max(upper, float(np.max(sigmas[finite_both] + np.abs(errors[finite_both]))))
        right.errorbar(
            right_xs + dx,
            sigmas,
            errors,
            fmt="o-", color=color, markersize=4, linewidth=1.1, capsize=2, label=name,
        )
    right.set_xlabel(axis_label)
    right.set_ylabel(figures.label("Time resolution", "ps"))
    if right_gap > 0.0:
        right.set_xlim(unique_right[0] - 0.25 * right_gap, unique_right[-1] + 0.25 * right_gap)
    if 2 <= len(unique_right) <= 8:
        right.set_xticks(unique_right)
    if len(names) > 9:
        ncol = 4
        legend_rows = math.ceil(len(names) / ncol)
        figure.set_size_inches(
            2 * figures.WIDTH_INCHES,
            figures.HEIGHT_INCHES + 0.28 * legend_rows,
        )
        if upper > 0.0:
            right.set_ylim(0.0, upper * 1.08)
        else:
            right.set_ylim(bottom=0)
        right.legend(loc="lower center", bbox_to_anchor=(0.5, 1.02), ncol=ncol)
    else:
        if upper > 0.0:
            right.set_ylim(0.0, upper * 1.38)
        else:
            right.set_ylim(bottom=0)
        if names:
            right.legend(loc="upper center", ncol=min(len(names), 3))
    figures.save(figure, pictures, "trend")

    figure, axes = figures.new(1, 2)
    for axis, name in zip(axes, ("charge", "amplitude")):
        measured = [row for row in rows if name in row["energy_resolution"]]
        for field, marker, text in (("resolution", "o-", "FWHM / mean"), ("core_resolution", "s--", "FWHM / mean of the core")):
            axis.plot(
                [row[key] for row in measured],
                [row["energy_resolution"][name][field] for row in measured],
                marker, color="black" if field == "resolution" else figures.HISTOGRAM, label=text,
            )
        axis.set_xlabel(axis_label)
        axis.set_ylabel(figures.label(f"Energy resolution of the {name}"))
        axis.set_ylim(bottom=0)
        axis.legend()
    figures.save(figure, pictures, "energy_resolution")

    noisy = [row for row in rows if "equivalent_noise_charge" in row]
    if noisy:
        _draw_enc([row[key] for row in noisy], [row["equivalent_noise_charge"] for row in noisy], axis_label, pictures)


def _draw_enc(xs, charges, axis_label, pictures):
    """Draw equivalent_noise_charge: one line per group of electrodes that are
    alike (`ENC_ALIKE`) at every point, with the values of its first. More
    groups than there are colours have no legend: it would not tell them apart.

    charges : electrode -> electrons, or None, at each of `xs`
    """
    groups: list[tuple[np.ndarray, list[str]]] = []
    for name in dict.fromkeys(name for charge in charges for name in charge):
        curve = np.array([charge.get(name) for charge in charges], dtype=float)
        for first, names in groups:
            if np.allclose(curve, first, rtol=ENC_ALIKE, atol=0.0, equal_nan=True):
                names.append(name)
                break
        else:
            groups.append((curve, [name]))
    figure, axis = figures.new()
    for (curve, names), color in zip(groups, figures.series(len(groups), False)):
        text = ", ".join(names) if len(names) <= 3 else f"{names[0]} and {len(names) - 1} alike"
        axis.plot(xs, curve, "o-", color=color, label=text)
    axis.set_xlabel(axis_label)
    axis.set_ylabel("Equivalent noise charge [electrons]")
    axis.set_ylim(bottom=0)
    if len(groups) <= len(figures.OKABE_ITO):
        axis.legend()
    figures.save(figure, pictures, "equivalent_noise_charge")


def write_signals(points, point_files, folder, position=None):
    """Write currents.png and deposited_energy.png (and .pdf) into `folder`,
    one curve per point: the induced current averaged over the recorded events
    of the point against time, and the distribution of the energy the events
    deposited in the sensitive layers, in the same 60 bins for all points.

    A point whose jobs recorded no event has no curve; a figure that would
    have no curve is not drawn. The curves are labelled with the scanned
    options of the point, in ascending order of the option when there is one
    and it is a number.

    points      : (folder name, options) of each point
    point_files : (current_paths, deposit_paths) of each point
    position    : of a chain of several, the position whose deposits give
                  the deposited energy; None sums all detectors
    """
    folder = Path(folder)
    scanned = scanned_options(points)
    entries = [
        (", ".join(f"{key} = {options.get(key)}" for key in scanned) or name, options, files)
        for (name, options), files in zip(points, point_files)
    ]
    numbers = len(scanned) == 1 and all(
        isinstance(options[scanned[0]], (int, float)) and not isinstance(options[scanned[0]], bool)
        for _, options, _ in entries
    )
    if numbers:
        entries.sort(key=lambda entry: entry[1][scanned[0]])
    colors = figures.series(len(entries), numbers)

    means = [
        (text, mean_current(current_paths), color)
        for (text, _, (current_paths, _)), color in zip(entries, colors)
    ]
    means = [entry for entry in means if entry[1] is not None]
    if means:
        figure, axis = figures.new()
        for text, (times, current, _), color in means:
            axis.plot(times / figures.UNIT["ns"], current / figures.UNIT["uA"], color=color, label=text)
        axis.set_xlabel(figures.label("Time", "ns"))
        axis.set_ylabel(figures.label("Mean induced current", "uA"))
        axis.legend()
        figures.save(figure, folder, "currents")

    energies = [
        (text, event_energies(deposit_paths, position=position) * KEV_PER_MEV, color)
        for (text, _, (_, deposit_paths)), color in zip(entries, colors)
    ]
    energies = [entry for entry in energies if len(entry[1])]
    if not energies:
        return
    edges = np.histogram_bin_edges(np.concatenate([values for _, values, _ in energies]), bins=60)
    figure, axis = figures.new()
    for text, values, color in energies:
        axis.hist(values, bins=edges, histtype="step", color=color, label=f"{text}: {len(values)} events")
    axis.set_xlabel(figures.label("Deposited energy", "keV"))
    axis.set_ylabel("Events")
    axis.legend()
    figures.save(figure, folder, "deposited_energy")

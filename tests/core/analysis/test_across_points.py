import json
import math
import warnings

import matplotlib
from matplotlib.container import ErrorbarContainer
import numpy as np
import pytest

from raser.core.analysis.across_points import scan_axis_label
from raser.core.analysis.across_points import write_points
from raser.core.analysis.collection import energy_resolution
from raser.core.analysis.plots import collection_label
from raser.supports import figures


def _result(rng, width):
    charge = rng.normal(100.0, width, 500)
    values = np.concatenate([charge, np.full(5, 1000.0)])
    return {
        "collection": {"events": 505, "mean": 0.9, "mean_error": 0.01},
        "timing": {"selected": 3},
        "energy_resolution": {"charge": energy_resolution(values), "amplitude": energy_resolution(values[:1])},
    }


# No point has a time resolution: the trend has no channel to put in a legend.
@pytest.mark.filterwarnings("error:No artists with labels:UserWarning")
def test_points_hold_both_resolutions_of_each_quantity_that_has_one(tmp_path) -> None:
    rng = np.random.default_rng(5)
    results = [_result(rng, 2.0), _result(rng, 4.0)]
    results[0]["collection"]["left_out"] = 3
    points = [("voltage_100", {"field.voltage": 100}), ("voltage_200", {"field.voltage": 200})]

    write_points(points, results, tmp_path)

    rows = json.loads((tmp_path / "points.json").read_text())
    assert [row["left_out"] for row in rows] == [3, 0]
    for row, result in zip(rows, results):
        assert set(row["energy_resolution"]) == {"charge"}  # one value has no width
        assert row["energy_resolution"]["charge"] == {
            key: result["energy_resolution"]["charge"][key] for key in ("resolution", "core_resolution")
        }
    # the outliers are in the plain resolution only, and a wider core is a worse resolution
    first, second = (row["energy_resolution"]["charge"] for row in rows)
    assert second["core_resolution"] > 1.5 * first["core_resolution"]
    assert first["resolution"] > 3 * first["core_resolution"]
    assert (tmp_path / "plots" / "energy_resolution.png").exists()
    assert (tmp_path / "plots" / "energy_resolution.pdf").exists()


# Deliberate changes, each red: every electrode a line of its own; electrodes
# alike at one point only in one line; the rows left in the order of the
# folders; the point without noise drawn at 0.
def test_the_noise_charge_of_each_electrode_is_in_the_rows_and_drawn_against_the_scan(tmp_path, monkeypatch) -> None:
    rng = np.random.default_rng(5)
    charges = {
        300: {"s1": 610.0, "s2": 700.0, "s3": 700.1, "s4": 699.9, "s5": 700.0, "s6": 612.0, "off": None},
        100: {"s1": 800.0, "s2": 900.0, "s3": 900.2, "s4": 900.0, "s5": 900.1, "s6": 800.0, "off": None},
    }
    points = [(f"voltage_{voltage}", {"field.voltage": voltage}) for voltage in (300, 100, 200)]
    results = [_result(rng, 2.0) for _ in points]
    capacitance = {
        "total": {name: 0.5 for name in charges[300]},
        "nearest_neighbour": 0.125,
        "ac_coupling": 5.0,
    }
    results[0]["strip_capacitance_pF"] = capacitance
    results[2]["strip_capacitance_pF"] = {**capacitance, "ac_coupling": None}
    for (_, options), result in zip(points, results):
        if options["field.voltage"] in charges:
            result["equivalent_noise_charge"] = charges[options["field.voltage"]]
    drawn: dict = {}
    real_save = figures.save

    def spy_save(figure, folder, name, *suffixes):
        if name == "equivalent_noise_charge":
            (axis,) = figure.axes
            drawn["labels"] = (axis.get_xlabel(), axis.get_ylabel())
            drawn["bottom"] = axis.get_ylim()[0]
            drawn["lines"] = {line.get_label(): np.column_stack(line.get_data()).tolist() for line in axis.lines}
        return real_save(figure, folder, name, *suffixes)

    monkeypatch.setattr(figures, "save", spy_save)

    write_points(points, results, tmp_path)

    rows = json.loads((tmp_path / "points.json").read_text())
    assert [row.get("equivalent_noise_charge") for row in rows] == [charges[300], charges[100], None]
    assert "equivalent_noise_charge" not in rows[2]
    assert rows[0]["strip_capacitance_pF"] == capacitance
    assert "strip_capacitance_pF" not in rows[1]
    assert rows[2]["strip_capacitance_pF"] == results[2]["strip_capacitance_pF"]
    assert drawn["labels"] == ("Reverse bias [V]", "Equivalent noise charge [electrons]")
    assert drawn["bottom"] == 0
    dead = drawn["lines"].pop("off")
    assert drawn["lines"] == {
        "s1": [[100.0, 800.0], [300.0, 610.0]],
        "s2 and 3 alike": [[100.0, 900.0], [300.0, 700.0]],
        "s6": [[100.0, 800.0], [300.0, 612.0]],
    }
    assert all(math.isnan(value) for _, value in dead)
    assert (tmp_path / "plots" / "equivalent_noise_charge.pdf").exists()


# Deliberate change: the legend always drawn; that of 64 lines leaves no room for the axes.
@pytest.mark.filterwarnings("error:constrained_layout not applied:UserWarning")
@pytest.mark.parametrize("electrodes, legend", [(8, True), (9, False), (64, False)])
def test_more_different_electrodes_than_colours_are_drawn_without_a_legend(tmp_path, monkeypatch, electrodes, legend) -> None:
    rng = np.random.default_rng(5)
    points = [("voltage_100", {"field.voltage": 100}), ("voltage_200", {"field.voltage": 200})]
    results = [_result(rng, 2.0), _result(rng, 4.0)]
    for result in results:
        result["equivalent_noise_charge"] = {f"s{number}": 500.0 + 10.0 * number for number in range(electrodes)}
    drawn: dict = {}
    real_save = figures.save

    def spy_save(figure, folder, name, *suffixes):
        if name == "equivalent_noise_charge":
            drawn["lines"], drawn["legend"] = len(figure.axes[0].lines), figure.axes[0].get_legend() is not None
        return real_save(figure, folder, name, *suffixes)

    monkeypatch.setattr(figures, "save", spy_save)

    write_points(points, results, tmp_path)

    assert drawn == {"lines": electrodes, "legend": legend}


def test_points_without_noise_have_no_figure_of_the_noise_charge(tmp_path) -> None:
    rng = np.random.default_rng(5)
    points = [("voltage_100", {"field.voltage": 100}), ("voltage_200", {"field.voltage": 200})]

    write_points(points, [_result(rng, 2.0), _result(rng, 4.0)], tmp_path)

    assert (tmp_path / "plots" / "trend.png").exists()
    assert not (tmp_path / "plots" / "equivalent_noise_charge.png").exists()


def test_scan_axis_label_and_gain_collection_label() -> None:
    assert scan_axis_label("field.voltage") == "Reverse bias [V]"
    assert scan_axis_label("readout.sheet_resistance") == "Sheet resistance [Ω]"
    assert (
        scan_axis_label("readout.amplifier_temperature_K")
        == "Amplifier temperature [K]"
    )
    assert scan_axis_label("custom.option") == "custom.option"
    assert collection_label([0.91, 0.94]) == "Charge collection efficiency"
    assert collection_label([4.68, 6.665]) == "Collected charge per pair"


def test_trend_plot_uses_physical_axis_labels_and_dodges_cfd_curves(
    tmp_path, monkeypatch
) -> None:
    matplotlib.use("Agg")
    captured = {}

    real_save = figures.save

    def spy_save(figure, folder, name, *suffixes):
        if name == "trend":
            left, right = figure.axes
            captured["left_xlabel"] = left.get_xlabel()
            captured["left_ylabel"] = left.get_ylabel()
            captured["right_xlabel"] = right.get_xlabel()
            captured["right_ylim"] = right.get_ylim()
            captured["right_xs"] = [
                np.asarray(container.lines[0].get_xdata(), dtype=float).tolist()
                for container in right.containers
                if isinstance(container, ErrorbarContainer)
                and str(container.get_label()).startswith("CFD")
            ]
        return real_save(figure, folder, name, *suffixes)

    monkeypatch.setattr(figures, "save", spy_save)

    def timed_result(mean_eff: float, base_ps: float) -> dict:
        times = {
            "ToA": {"sigma68": 9.0e-11, "sigma": 9.5e-11, "sigma_error": 1.0e-11},
        }
        for pct in range(10, 100, 10):
            val = (base_ps + 0.5 * pct) * 1.0e-12
            times[f"CFD{pct}"] = {"sigma68": val, "sigma": val, "sigma_error": 5.0e-12}
        return {
            "collection": {"events": 100, "mean": mean_eff, "mean_error": 0.01},
            "timing": {"selected": 80, "times": times},
            "energy_resolution": {},
        }

    points = [("voltage_100", {"field.voltage": 100}), ("voltage_200", {"field.voltage": 200})]
    results = [timed_result(6.665, 50.0), timed_result(6.665, 35.0)]
    write_points(points, results, tmp_path)

    assert captured["left_xlabel"] == "Reverse bias [V]"
    assert captured["right_xlabel"] == "Reverse bias [V]"
    assert captured["left_ylabel"] == "Collected charge per pair"
    # All 9 CFD curves have strictly distinct horizontal positions at each bias point.
    at_100 = [xs[0] for xs in captured["right_xs"]]
    at_200 = [xs[1] for xs in captured["right_xs"]]
    assert len(at_100) == 9
    assert at_100 == sorted(at_100) and len(set(at_100)) == 9
    assert at_200 == sorted(at_200) and len(set(at_200)) == 9
    assert min(at_200) > max(at_100)
    # Top ylim leaves headroom above the tallest error bar (50 + 45 + 5 = 100 ps).
    assert captured["right_ylim"][1] > 125.0


def test_trend_plot_handles_nonfinite_errors_and_many_channels_without_overlap(
    tmp_path, monkeypatch
) -> None:
    matplotlib.use("Agg")
    seen: list[tuple[float, int, float]] = []
    real_save = figures.save

    def spy_save(figure, folder, name, *suffixes):
        if name == "trend":
            right = figure.axes[1]
            figure.canvas.draw()
            renderer = figure.canvas.get_renderer()
            axis_height = float(right.get_window_extent(renderer).height)
            legend = right.get_legend()
            overlaps = 0
            if legend is not None:
                leg_box = legend.get_window_extent(renderer)
                for container in right.containers:
                    if isinstance(container, ErrorbarContainer):
                        for bar_coll in container.lines[2]:
                            for seg in bar_coll.get_segments():
                                arr = np.asarray(seg, dtype=float)
                                if arr.ndim != 2 or arr.shape[0] == 0 or not np.all(np.isfinite(arr)):
                                    continue
                                pts = right.transData.transform(arr)
                                x0, x1 = float(pts[:, 0].min()), float(pts[:, 0].max())
                                y0, y1 = float(pts[:, 1].min()), float(pts[:, 1].max())
                                if (
                                    x1 >= leg_box.x0
                                    and x0 <= leg_box.x1
                                    and y1 >= leg_box.y0
                                    and y0 <= leg_box.y1
                                ):
                                    overlaps += 1
            seen.append((float(right.get_ylim()[1]), overlaps, axis_height))
        return real_save(figure, folder, name, *suffixes)

    monkeypatch.setattr(figures, "save", spy_save)

    def _pair(a: tuple[float, float], b: tuple[float, float]) -> list[dict]:
        rows = []
        for s, e in (a, b):
            w = {"sigma68": s * 1e-12, "sigma": s * 1e-12, "sigma_error": e * 1e-12}
            rows.append(
                {
                    "collection": {"events": 100, "mean": 0.94, "mean_error": 0.01},
                    "timing": {"selected": 80, "times": {"ToA": w, "CFD30": w}},
                    "energy_resolution": {},
                }
            )
        return rows

    points = [("voltage_100", {"field.voltage": 100}), ("voltage_200", {"field.voltage": 200})]
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        write_points(points, _pair((100.0, math.nan), (20.0, 1.0)), tmp_path / "nan_err")
        write_points(points, _pair((math.nan, math.nan), (math.nan, math.nan)), tmp_path / "all_nan")
        write_points(points, _pair((100.0, math.inf), (20.0, 1.0)), tmp_path / "inf_err")
    assert not [w for w in caught if "All-NaN slice" in str(w.message)]
    # 100 ps finite point with NaN or +Inf error must remain inside y-axis limits.
    assert seen[0][0] > 100.0
    assert seen[2][0] > 100.0

    # 20 and 70 CFD channels must keep full data area height with zero overlap or layout warning.
    for n_channels in (20, 70):
        many_times = {
            "ToA": {"sigma68": 70e-12, "sigma": 70e-12, "sigma_error": 20e-12},
            **{
                f"CFD{pct}": {"sigma68": 70e-12, "sigma": 70e-12, "sigma_error": 20e-12}
                for pct in range(1, n_channels + 1)
            },
        }
        many_rows = [
            {
                "collection": {"events": 100, "mean": 0.94, "mean_error": 0.01},
                "timing": {"selected": 80, "times": many_times},
                "energy_resolution": {},
            }
            for _ in range(2)
        ]
        with warnings.catch_warnings(record=True) as layout_warnings:
            warnings.simplefilter("always")
            write_points(points, many_rows, tmp_path / f"many_{n_channels}")
        assert not [w for w in layout_warnings if "constrained_layout" in str(w.message)]
        assert seen[-1][0] > 90.0
        assert seen[-1][1] == 0
        assert seen[-1][2] >= 300.0

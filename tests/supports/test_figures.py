from __future__ import annotations

from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import pytest
from matplotlib import colors

from raser.supports import figures


def test_file_name_writes_numbers_in_shortest_form_with_units() -> None:
    assert figures.file_name("electric_field", (200.0, "V")) == "electric_field_200V"
    assert figures.file_name("electric_field", (-200, "V")) == "electric_field_-200V"
    assert figures.file_name("cfd", 0.5) == "cfd_0.5"


def test_file_name_joins_event_and_electrode_suffixes() -> None:
    assert figures.file_name("current", 17, "electrode", 2) == "current_17_electrode_2"


@pytest.mark.parametrize(
    ("name", "suffixes"),
    [
        ("Electric Field", ()),
        ("a__b", ()),
        ("current", (True,)),
        ("field", ((1, "kV/cm"),)),
    ],
)
def test_file_name_rejects_names_that_are_not_lowercase_words(name, suffixes) -> None:
    with pytest.raises(
        ValueError, match="figure name must be lowercase words joined by _: "
    ):
        figures.file_name(name, *suffixes)


def test_label_shows_micro_and_exponents() -> None:
    assert figures.label("Depth", "um") == "Depth [μm]"
    assert figures.label("Depth", "um", root=True) == "Depth [#mum]"
    assert figures.label("Doping", "cm-3") == "Doping [cm⁻³]"


def test_label_without_unit_is_the_quantity() -> None:
    assert figures.label("Weighting potential") == "Weighting potential"


def test_label_rejects_unknown_unit() -> None:
    with pytest.raises(ValueError, match="unknown unit: furlong"):
        figures.label("Length", "furlong")


def test_unit_converts_si_values_to_plot_units() -> None:
    assert 4.2e6 / figures.UNIT["kV/cm"] == pytest.approx(42, rel=1e-12)
    assert 3e-9 / figures.UNIT["ns"] == pytest.approx(3, rel=1e-12)
    joules = 100 * 1e3 * 1.602176634e-19
    assert joules / figures.UNIT["keV"] == pytest.approx(100, rel=1e-12)


def test_save_creates_folder_and_writes_png_and_pdf(tmp_path: Path) -> None:
    figure, axis = figures.new()
    axis.plot([0, 1], [0, 1])
    png = figures.save(figure, tmp_path / "plots" / "field", "current", 17)
    assert png == tmp_path / "plots" / "field" / "current_17.png"
    assert png.is_file()
    assert png.with_suffix(".pdf").is_file()


def test_events_axis_has_integer_ticks_and_title() -> None:
    figure, axis = figures.new()
    axis.set_ylim(0, 7.5)
    figures.events(axis)
    ticks = axis.get_yticks()
    assert all(float(t).is_integer() for t in ticks)
    assert axis.get_ylabel() == "Events"


@pytest.mark.parametrize(
    ("counts", "expected"),
    [
        ([14, 7, 4, 1], False),
        ([500, 40, 2, 1], True),
        ([0, 0, 31, 1], True),
        ([5, 5, 5], False),
        ([], False),
        ([0, 0], False),
        ([30, 1], False),
        ([0, 20, 10], False),
    ],
)
def test_log_counts_needs_the_tallest_bin_over_30_times_the_lowest_filled_one(
    counts, expected
) -> None:
    assert figures.log_counts(counts) is expected


@pytest.mark.parametrize(
    ("counts", "scale"), [([600, 30, 1], "log"), ([14, 7, 1], "linear")]
)
def test_events_axis_follows_the_counts_of_its_histogram(counts, scale) -> None:
    figure, axis = figures.new()
    heights, _, _ = axis.hist(range(len(counts)), bins=len(counts), weights=counts)
    figures.events(axis, counts=heights)
    assert axis.get_yscale() == scale
    if scale == "linear":
        assert all(float(t).is_integer() for t in axis.get_yticks())


def _pulse(centre: float, half: float, height: float, time):
    return height * np.clip(1 - np.abs(time - centre) / half, 0, None)


def test_signal_window_is_the_pulse_with_a_fifth_of_its_length_on_each_side() -> None:
    time = np.arange(0, 50.05, 0.05)
    values = _pulse(0.7, 0.5, 1.0, time)
    amplitude = np.abs(values)
    above = np.flatnonzero(amplitude > 0.01)
    t1, t2 = time[above[0]], time[above[-1]]
    start, stop = figures.signal_window(time, values)
    assert start == pytest.approx(t1 - 0.2 * (t2 - t1), abs=1e-9)
    assert stop == pytest.approx(t2 + 0.2 * (t2 - t1), abs=1e-9)
    assert start == pytest.approx(0.0, abs=0.1)
    assert stop == pytest.approx(1.4, abs=0.1)


def test_signal_window_of_a_zero_waveform_is_the_whole_range() -> None:
    time = np.linspace(0, 50, 11)
    assert figures.signal_window(time, np.zeros(11)) == (0.0, 50.0)


def test_signal_window_takes_the_pointwise_largest_amplitude_of_the_curves() -> None:
    time = np.arange(0, 10.05, 0.05)
    curves = np.array([_pulse(1.0, 0.3, 1.0, time), _pulse(3.0, 0.3, 0.5, time)])
    start, stop = figures.signal_window(time, curves)
    assert start < 0.75
    assert stop > 3.25
    assert start == pytest.approx(0.7 - 0.2 * 2.6, abs=0.1)
    assert stop == pytest.approx(3.3 + 0.2 * 2.6, abs=0.1)


def test_signal_window_treats_a_negative_pulse_like_a_positive_one() -> None:
    time = np.arange(0, 50.05, 0.05)
    values = _pulse(0.7, 0.5, 1.0, time)
    assert figures.signal_window(time, -values) == figures.signal_window(time, values)


def test_signal_window_ignores_samples_below_one_percent_of_the_peak() -> None:
    time = np.arange(0, 10.05, 0.05)
    values = _pulse(1.0, 0.3, 1.0, time) + 0.005 * (time > 5)
    start, stop = figures.signal_window(time, values)
    assert stop < 2.0


def test_signal_window_stays_inside_the_time_range() -> None:
    time = np.arange(0, 10.05, 0.05)
    values = _pulse(0.1, 0.3, 1.0, time) + _pulse(9.9, 0.3, 1.0, time)
    assert figures.signal_window(time, values) == (0.0, 10.0)


def test_integers_gives_a_matplotlib_axis_integer_ticks() -> None:
    figure, axis = figures.new()
    axis.set_xlim(0.5, 2.5)
    figures.integers(axis)
    assert all(float(t).is_integer() for t in axis.get_xticks())


@pytest.mark.parametrize("three_dimensional", [False, True])
def test_in_frame_note_sits_on_a_translucent_white_background(three_dimensional) -> None:
    if three_dimensional:
        figure = plt.figure()
        axis = figure.add_subplot(projection="3d")
    else:
        figure, axis = figures.new()

    figures.in_frame_note(axis, "12 nodes", three_dimensional=three_dimensional)

    patch = axis.texts[-1].get_bbox_patch()
    assert patch is not None
    assert patch.get_facecolor() == pytest.approx(colors.to_rgba("white", alpha=0.8))
    assert patch.get_alpha() == pytest.approx(0.8)
    assert patch.get_edgecolor() == colors.to_rgba("none")
    plt.close(figure)

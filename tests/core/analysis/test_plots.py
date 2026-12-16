import matplotlib.pyplot as plt
import numpy as np
import pytest

from raser.core.analysis import plots


@pytest.fixture
def drawn(monkeypatch):
    """The figure a drawing function of `plots` hands to `figures.save`, laid
    out and kept open for the test, under the key "figure"."""
    kept: dict = {}

    def keep(figure, folder, name, *suffixes):
        figure.canvas.draw()
        kept["figure"] = figure

    monkeypatch.setattr(plots.figures, "save", keep)
    yield kept
    plt.close(kept["figure"])


def _bars(axis):
    """The bin edges and the counts of the one filled histogram of `axis`."""
    (polygon,) = axis.patches
    corners = polygon.get_xy()
    edges = np.unique(corners[:, 0])
    counts = [corners[np.isclose(corners[:, 0], edge), 1].max() for edge in edges[:-1]]
    return edges, np.array(counts)


def _legend_in_data(axis):
    """(x0, y0, x1, y1) of the legend of `axis` in the coordinates of its data."""
    box = axis.get_legend().get_window_extent()
    (x0, y0), (x1, y1) = axis.transData.inverted().transform(
        [(box.x0, box.y0), (box.x1, box.y1)]
    )
    return x0, y0, x1, y1


# Deliberate change: `bins=60` over the amplitudes alone in draw_amplitudes
# back: the bar of amplitudes 0.1 mV apart is then 1/600 mV wide on an axis
# that reaches down to the threshold 310 mV below them, thinner than a pixel.
def test_an_amplitude_bar_is_a_sixtieth_of_the_axis_it_shares_with_the_threshold(
    tmp_path, drawn
) -> None:
    plots.draw_amplitudes([0.3200, 0.3201], 0.010, 2, tmp_path)

    (axis,) = drawn["figure"].axes
    edges, counts = _bars(axis)
    low, high = axis.get_xlim()
    assert len(edges) == 61
    assert edges[0] == pytest.approx(10.0) and edges[-1] == pytest.approx(320.1)
    assert counts.sum() == 2 and counts[-1] == 2
    assert low < 10.0 and 320.1 < high
    assert np.diff(edges).min() / (high - low) > 1 / 70
    (threshold,) = axis.lines
    assert list(threshold.get_xdata()) == [10.0, 10.0]


# Deliberate change: `_room_above` not called in draw_amplitudes or in
# draw_efficiencies: bars as tall as the tallest stand all along the axis,
# and the legend, wherever it goes, then lies on some of them.
@pytest.mark.parametrize(
    "quantity", ["amplitude", "efficiency", "efficiency on a log axis"]
)
def test_the_legend_of_a_count_histogram_lies_above_its_bars(
    tmp_path, drawn, quantity
) -> None:
    flat = np.repeat(np.linspace(0.70, 1.00, 60), 5)
    if quantity == "amplitude":
        plots.draw_amplitudes(flat, 0.70, len(flat), tmp_path)
        line = 700.0
    else:
        values = (
            np.concatenate([flat, np.full(400, 1.00)]) if "log" in quantity else flat
        )
        plots.draw_efficiencies(values, tmp_path)
        line = float(np.mean(values))

    (axis,) = drawn["figure"].axes
    assert (axis.get_yscale() == "log") == ("log" in quantity)
    _, counts = _bars(axis)
    left, bottom, right, _ = _legend_in_data(axis)
    assert bottom > counts.max()
    assert not left <= line <= right

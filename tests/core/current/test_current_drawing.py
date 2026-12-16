"""Which electrodes the current pictures are drawn for."""

import re
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import matplotlib.pyplot as plt
import numpy as np
import pytest
from matplotlib.collections import LineCollection
from matplotlib.colors import to_rgba
from mpl_toolkits.mplot3d import proj3d

from raser.core.current.cal_current import write_induced_currents
from raser.core.current.draw import ELECTRON_CHARGE
from raser.core.current.draw import draw_currents
from raser.core.current.draw_drift_path import draw_drift_path
from raser.core.deposit.deposits import Deposits, EventDeposits, write_deposits
from raser.core.model.constants import ELEMENTARY_CHARGE_C
from raser.supports import figures

sys.path.insert(0, str(Path(__file__).parent))
from test_current_gain_time_axis import _lgad, _NoFieldBelow10um, _UniformField  # noqa: E402


def test_only_the_electrodes_with_current_are_drawn_those_whose_parts_cancel_included(
    tmp_path,
) -> None:
    # electrode 1 has no current; on electrode 2 the holes and the electrons
    # cancel, as on a strip beside the one hit; electrode 3 has current
    holes = np.zeros((4, 10))
    electrons = np.zeros((4, 10))
    holes[1, 2:5], electrons[1, 2:5] = 1e-6, -1e-6
    holes[2, 2:5], electrons[2, 2:5] = 1e-6, 2e-6
    # electrode 4: a bipolar hole current whose integral is zero
    holes[3, 2:4], holes[3, 4:6] = 1e-6, -1e-6

    draw_currents(str(tmp_path), 4, 0.0, 5e-12, holes + electrons, holes, electrons)

    assert sorted(path.name for path in tmp_path.glob("*.pdf")) == [
        "current_4_electrode_2.pdf",
        "current_4_electrode_3.pdf",
        "current_4_electrode_4.pdf",
    ]


def test_the_pictures_drawn_again_are_those_of_this_run_only(tmp_path) -> None:
    # a picture an earlier run left for an electrode this run does not hit goes
    deposits = tmp_path / "deposit.h5"
    write_deposits(
        str(deposits),
        Deposits(
            1,
            {},
            "any",
            None,
            [
                EventDeposits(
                    4, ["d"], [50.0], [50.0], [25.0], [0.0], [0.01], pairs=[100.0]
                )
            ],
        ),
    )
    stale = tmp_path / "plots" / "current_4_electrode_7.pdf"
    stale.parent.mkdir(parents=True)
    stale.write_text("from an earlier run")
    device = SimpleNamespace(
        **{
            **vars(_lgad()),
            "has_avalanche": False,
            "is_strip": False,
            "is_pixel": False,
        }
    )

    write_induced_currents(
        str(deposits),
        str(tmp_path / "current.h5"),
        device,
        _UniformField(),
        1,
        str(tmp_path / "plots"),
    )

    assert not stale.exists()
    assert (stale.parent / "current_4.pdf").exists()


def test_the_current_figures_of_a_node_share_one_time_axis(
    tmp_path, monkeypatch
) -> None:
    # one deposit near the surface at t = 0 and one deep, 3 ns later: their
    # currents end at different times, yet both figures have the same axis
    # from zero to the later end, so the axis does not slide between events
    from raser.core.current import draw

    deposits = tmp_path / "deposit.h5"
    write_deposits(
        str(deposits),
        Deposits(
            2,
            {},
            "any",
            None,
            [
                EventDeposits(
                    1, ["d"], [50.0], [50.0], [5.0], [0.0], [0.01], pairs=[100.0]
                ),
                EventDeposits(
                    2, ["d"], [50.0], [50.0], [45.0], [3e-9], [0.01], pairs=[100.0]
                ),
            ],
        ),
    )
    device = SimpleNamespace(
        **{
            **vars(_lgad()),
            "has_avalanche": False,
            "is_strip": False,
            "is_pixel": False,
        }
    )
    seen = {}
    real = draw.draw_currents

    def spy(path, event, t0, dt, current, *rest, window=None, **kwargs):
        seen[event] = (window, t0, t0 + current.shape[1] * dt)
        return real(path, event, t0, dt, current, *rest, window=window, **kwargs)

    monkeypatch.setattr(draw, "draw_currents", spy)

    write_induced_currents(
        str(deposits),
        str(tmp_path / "current.h5"),
        device,
        _UniformField(),
        2,
        str(tmp_path / "plots"),
        seed=1,
    )

    assert seen[1][0] == seen[2][0]
    start, stop = seen[1][0]
    assert start <= 0.0
    assert stop == max(seen[1][2], seen[2][2])
    assert seen[1][2] < seen[2][1] < seen[2][2]


def test_a_job_warns_of_the_carriers_that_found_no_field_with_where(
    tmp_path, caplog
) -> None:
    deposits = tmp_path / "deposit.h5"
    write_deposits(
        str(deposits),
        Deposits(
            1,
            {},
            "any",
            None,
            [
                EventDeposits(
                    4, ["d"], [50.0], [50.0], [25.0], [0.0], [0.01], pairs=[100.0]
                )
            ],
        ),
    )
    device = SimpleNamespace(
        **{
            **vars(_lgad()),
            "has_avalanche": False,
            "is_strip": False,
            "is_pixel": False,
        }
    )

    write_induced_currents(
        str(deposits),
        str(tmp_path / "current.h5"),
        device,
        _NoFieldBelow10um(),
        0,
        None,
    )

    warnings = [
        record.getMessage()
        for record in caplog.records
        if record.levelname == "WARNING"
    ]
    assert len(warnings) == 1
    # the electrons diffuse a little on their way down to 10 um
    assert re.search(
        r"^1 clusters \(100 carriers\) .* event 4 at x, y, z = [\d.]+, [\d.]+, 9\.\d+ um",
        warnings[0],
    )


def test_electrode_edges_and_centers_are_centred_in_the_length() -> None:
    from raser.core.current.draw import electrode_centers, electrode_edges

    assert electrode_edges(58, 3, 20) == [-1, 19, 39, 59]
    assert electrode_centers(58, 3, 20) == [9, 29, 49]


def test_pixel_cells_split_the_electrode_number_with_y_running_fastest() -> None:
    from raser.core.current.draw import pixel_cells

    cells = pixel_cells([1, 2, 3, 4, 5, 6], 2, 3)

    assert cells == [(0, 0, 1), (0, 1, 2), (0, 2, 3), (1, 0, 4), (1, 1, 5), (1, 2, 6)]


def test_pixel_map_puts_each_charge_at_its_x_and_y_position() -> None:
    from raser.core.current.draw import pixel_map

    fc = 1e-15
    charge = [(i + 1) * fc for i in range(6)]
    cells = pixel_map(charge, 40, 90, 2, 3, 20, 30)

    np.testing.assert_allclose(
        cells,
        [
            [0, 20, 0, 30, 1],
            [0, 20, 30, 60, 2],
            [0, 20, 60, 90, 3],
            [20, 40, 0, 30, 4],
            [20, 40, 30, 60, 5],
            [20, 40, 60, 90, 6],
        ],
    )


def test_the_current_curves_keep_their_bins_and_the_axis_runs_from_zero_to_their_end(
    tmp_path, monkeypatch
) -> None:
    drawn: dict[str, Any] = {}

    def keep(figure, folder, name, *suffixes):
        axis = figure.axes[0]
        drawn["curves"] = [
            (patch.get_label(), patch.get_linewidth(), *patch.get_data()[:2])
            for patch in axis.patches
        ]
        drawn["legend"] = [text.get_text() for text in axis.get_legend().get_texts()]
        drawn["limits"] = axis.get_xlim(), axis.get_ylim()
        plt.close(figure)

    monkeypatch.setattr(figures, "save", keep)
    holes = np.zeros((1, 100))
    holes[0, 40:50] = 2e-6
    electrons = np.zeros((1, 100))
    electrons[0, 40:45] = 1e-6
    gain = np.zeros((1, 100))
    gain[0, 45:50] = -1e-6

    draw_currents(
        str(tmp_path),
        3,
        1e-9,
        10e-12,
        holes + electrons + gain,
        holes,
        electrons,
        gain,
        gain,
    )

    widths = [width for _, width, _, _ in drawn["curves"]]
    assert widths[0] == 1.5 and widths[1:] == [3, 3, 3, 3]
    _, _, total, edges = drawn["curves"][0]
    # zero from time zero to the record at 1 ns, then every bin of 10 ps, in μA
    np.testing.assert_allclose(
        edges, np.concatenate(([0.0], 1.0 + 0.01 * np.arange(101)))
    )
    assert total[0] == 0.0
    np.testing.assert_allclose(total[41:46], 3.0)
    np.testing.assert_allclose(total[46:51], 1.0)
    assert drawn["legend"] == [
        "electrons",
        "holes",
        "gain electrons",
        "gain holes",
        "total",
    ]
    (start, stop), (low, high) = drawn["limits"]
    # from the zero of time to the end of the currents, 1 ns + 100 bins of 10 ps
    assert (start, stop) == pytest.approx((0.0, 2.0))
    assert low == pytest.approx(-1 - 0.2) and high == pytest.approx(3 + 0.2)


def _current_limits(tmp_path, monkeypatch, values):
    limits = []

    def keep(figure, folder, name, *suffixes):
        limits.append(figure.axes[0].get_xlim())
        plt.close(figure)

    monkeypatch.setattr(figures, "save", keep)
    current = np.array([values])
    draw_currents(str(tmp_path), 3, 0.0, 10e-12, current, current, 0 * current)
    (window,) = limits
    return window


def test_one_bin_of_current_is_drawn_across_the_bin(tmp_path, monkeypatch) -> None:
    limits = _current_limits(tmp_path, monkeypatch, [1e-6])
    assert limits == pytest.approx((0.0, 0.01))


def test_current_at_both_ends_shows_the_full_first_and_last_bins(
    tmp_path, monkeypatch
) -> None:
    limits = _current_limits(tmp_path, monkeypatch, [1e-6] * 10)
    assert limits == pytest.approx((0.0, 0.1))


def test_two_bins_show_the_whole_pulse_and_its_falling_edge(
    tmp_path, monkeypatch
) -> None:
    start, stop = _current_limits(tmp_path, monkeypatch, [1e-6, 0.0])
    assert start == pytest.approx(0.0)
    assert 0.01 < stop <= 0.02


def _electrode_limits(tmp_path, monkeypatch, **window):
    limits = {}

    def keep(figure, folder, name, *suffixes):
        limits[suffixes[-1]] = figure.axes[0].get_xlim()
        plt.close(figure)

    monkeypatch.setattr(figures, "save", keep)
    # electrode 1 ends its pulse at 0.3 ns, electrode 2 at 0.7 ns
    current = np.zeros((2, 60))
    current[0, :20] = 2e-6
    current[1, :60] = 1e-6
    draw_currents(
        str(tmp_path), 67, 0.1e-9, 10e-12, current, current, 0 * current, **window
    )
    return limits


def test_the_electrodes_of_an_event_share_the_time_axis_from_zero(
    tmp_path, monkeypatch
) -> None:
    limits = _electrode_limits(tmp_path, monkeypatch)
    # both from the zero of time to the end of the currents at 0.1 + 0.6 ns,
    # which holds the peak of each at 0.1 ns
    assert limits[1] == limits[2] == pytest.approx((0.0, 0.7))


def test_a_given_window_is_the_time_axis_of_every_electrode(
    tmp_path, monkeypatch
) -> None:
    limits = _electrode_limits(tmp_path, monkeypatch, window=(0.0, 1.2e-9))
    assert limits[1] == limits[2] == pytest.approx((0.0, 1.2))
    with pytest.raises(ValueError, match="window must be"):
        _electrode_limits(tmp_path, monkeypatch, window=(1e-9, 1e-9))


def test_the_electron_charge_is_the_codata_2018_value() -> None:
    assert ELECTRON_CHARGE == ELEMENTARY_CHARGE_C


@pytest.mark.parametrize("with_gain", [False, True])
@pytest.mark.parametrize(
    "lengths", [(50,), (1, 2, 5, 28, 50)], ids=["equal", "unequal"]
)
def test_the_legend_of_the_drift_paths_lies_above_the_frames_the_paths_fill(
    monkeypatch, tmp_path, with_gain, lengths
) -> None:
    my_d = SimpleNamespace(l_x=100.0, l_y=100.0, l_z=50.0)
    deposits = [(50.0, 50.0, 25.0 + 0.1 * k) for k in range(5)]
    hole_paths = []
    electron_paths = []
    for i, x in enumerate(np.linspace(0.0, 100.0, 41)):
        n = lengths[i % len(lengths)]
        hole_paths.append(
            [(x, 50.0, z, index) for index, z in enumerate(np.linspace(25.0, 50.0, n))]
        )
        electron_paths.append(
            [(x, 50.0, z, index) for index, z in enumerate(np.linspace(25.0, 0.0, n))]
        )
    my_current = SimpleNamespace(
        hole_system=SimpleNamespace(paths=hole_paths),
        electron_system=SimpleNamespace(paths=electron_paths),
    )
    entries = ["deposits", "holes", "electrons"]
    if with_gain:
        my_current.gain_current = SimpleNamespace(
            hole_system=SimpleNamespace(paths=hole_paths[::2]),
            electron_system=SimpleNamespace(paths=electron_paths[::2]),
        )
        entries += ["gain holes", "gain electrons", "gain starts"]
    recorded: dict[str, Any] = {}
    save = figures.save

    def record(figure, folder, name, *suffixes):
        figure.canvas.draw()
        projection, space, plan = figure.axes
        groups = [hole_paths, electron_paths]
        if with_gain:
            groups.extend([hole_paths[::2], electron_paths[::2]])
        # Skip the device box in 3D and the final deposit scatter in both views.
        matrix = space.get_proj()
        for paths, lines, planar in zip(
            groups, space.collections[1:-1], projection.collections[:-1], strict=True
        ):
            for path, xy, xz in zip(
                paths, lines.get_segments(), planar.get_segments(), strict=True
            ):
                xyz = np.asarray(path)[:, :3]
                u, v, _ = proj3d.proj_transform(*xyz.T, matrix)
                np.testing.assert_allclose(xy, np.column_stack((u, v)), atol=1e-12)
                np.testing.assert_array_equal(xz, xyz[:, [0, 2]])
        (legend,) = figure.subfigs[1].legends
        left, right = projection.get_window_extent(), plan.get_window_extent()
        box = legend.get_window_extent()
        recorded["above"] = box.y0 >= max(left.y1, right.y1) - 1
        recorded["inside"] = left.x0 - 1 <= box.x0 and box.x1 <= right.x1 + 1
        recorded["entries"] = [text.get_text() for text in legend.get_texts()]
        recorded["rows"] = len(
            {round(text.get_window_extent().y0) for text in legend.get_texts()}
        )
        recorded["paths"] = [
            len(collection.get_segments()) for collection in projection.collections[:-1]
        ]
        return save(figure, folder, name, *suffixes)

    monkeypatch.setattr(figures, "save", record)

    draw_drift_path(my_d, deposits, None, my_current, tmp_path, 1)

    assert recorded["above"] and recorded["inside"]
    assert recorded["entries"] == entries
    assert recorded["rows"] == (2 if with_gain else 1)
    assert recorded["paths"] == ([41, 41, 21, 21] if with_gain else [41, 41])
    assert sorted(path.name for path in tmp_path.iterdir()) == [
        "drift_path_1.pdf",
        "drift_path_1.png",
    ]
    assert all(path.stat().st_size > 0 for path in tmp_path.iterdir())
    plt.close("all")


def _look_at_the_saved_drift_path(monkeypatch, look) -> None:
    """Call `look(projection, space, pixels)` on the drift-path figure as it
    is saved (the x-y top view is `projection.get_figure(root=True).axes[2]`), drawn at the saved resolution; `pixels(axes)` are the RGB of
    the frame of `axes`, 0 to 1, and `pixels(axes, point)` those at a point
    of its data."""
    save = figures.save

    def record(figure, folder, name, *suffixes):
        if name == "drift_path":
            figure.set_dpi(figures.DPI)
            figure.canvas.draw()
            image = np.asarray(figure.canvas.buffer_rgba())[::-1, :, :3] / 255

            def pixels(axes, point=None):
                if point is None:
                    frame = axes.get_window_extent()
                    return image[
                        int(frame.y0) + 1 : int(frame.y1),
                        int(frame.x0) + 1 : int(frame.x1),
                    ]
                column, row = axes.transData.transform(point)
                return image[int(row), int(column)]

            projection, space, _ = figure.axes
            look(projection, space, pixels)
        return save(figure, folder, name, *suffixes)

    monkeypatch.setattr(figures, "save", record)


def _deposit_lines(axes) -> list:
    """The collections of lines `axes` draws in the colour of the deposits."""
    return [
        collection
        for collection in axes.collections
        if isinstance(collection, LineCollection)
        and np.allclose(collection.get_edgecolor()[0], to_rgba(figures.DEPOSIT))
    ]


def _deposit_points(axes) -> list:
    """The collections of markers `axes` draws in the colour of the deposits."""
    return [
        collection
        for collection in axes.collections
        if not isinstance(collection, LineCollection)
        and np.allclose(collection.get_facecolor()[0], to_rgba(figures.DEPOSIT))
    ]


def _on_screen(space, points) -> np.ndarray:
    """Where the 3D view draws the points (x, y, z), in its 2D data."""
    u, v, _ = proj3d.proj_transform(
        *np.asarray(points, dtype=float).T, space.get_proj()
    )
    return np.column_stack((u, v))


def _carriers(paths, gain=None) -> SimpleNamespace:
    """A current of the electron paths given, with their holes at rest."""
    current = SimpleNamespace(
        hole_system=SimpleNamespace(paths=[path[:1] for path in paths]),
        electron_system=SimpleNamespace(paths=paths),
    )
    if gain is not None:
        current.gain_current = SimpleNamespace(
            hole_system=SimpleNamespace(paths=[path[:1] for path in gain]),
            electron_system=SimpleNamespace(paths=gain),
        )
    return current


def test_the_deposits_of_a_track_are_joined_in_the_order_of_its_steps_and_tracks_stay_apart(
    monkeypatch, tmp_path
) -> None:
    my_d = SimpleNamespace(l_x=100.0, l_y=100.0, l_z=50.0)
    # The primary turns back in depth, so the order of its steps is the order
    # of no coordinate. A secondary starts beside it and is recorded before
    # the primary ends. A third track leaves one deposit only.
    primary = np.array([(20.0, 50.0, 5.0), (30.0, 52.0, 40.0), (60.0, 54.0, 20.0)])
    secondary = np.array([(32.0, 50.0, 38.0), (45.0, 40.0, 30.0)])
    alone = np.array([(80.0, 20.0, 10.0)])
    deposits = [*primary[:2], *secondary, primary[2], *alone]
    track_ids = [1, 1, 2, 2, 1, 3]
    drifting = [[(x, y, z, 0.0), (x, y, 0.0, 1.0)] for x, y, z in deposits]
    seen: dict[str, Any] = {}

    def look(projection, space, pixels):
        (lines,) = _deposit_lines(projection)
        seen["projected"] = lines.get_segments()
        (lines,) = _deposit_lines(space)
        seen["in space"] = lines.get_segments()
        seen["expected in space"] = [
            _on_screen(space, track) for track in (primary, secondary)
        ]
        (points,) = _deposit_points(projection)
        seen["points"] = np.asarray(points.get_offsets())
        handle = projection.figure.legends[0].legend_handles[0]
        seen["handle"] = (handle.get_linestyle(), handle.get_marker())
        seen["depth"] = projection.get_ylim()
        seen["notes"] = [text.get_text() for text in projection.texts]

    _look_at_the_saved_drift_path(monkeypatch, look)

    draw_drift_path(
        my_d, deposits, None, _carriers(drifting), tmp_path, 1, track_ids=track_ids
    )

    # one line for each track with two deposits or more, through its deposits
    # in the order of its steps; no line joins the deposits of two tracks
    assert len(seen["projected"]) == len(seen["in space"]) == 2
    np.testing.assert_array_equal(seen["projected"][0], primary[:, [0, 2]])
    np.testing.assert_array_equal(seen["projected"][1], secondary[:, [0, 2]])
    for drawn, expected in zip(
        seen["in space"], seen["expected in space"], strict=True
    ):
        np.testing.assert_allclose(drawn, expected)
    # every deposit keeps its point, the one of the single-deposit track too
    np.testing.assert_array_equal(seen["points"], np.asarray(deposits)[:, [0, 2]])
    assert seen["handle"] == ("-", "o")
    # both surfaces of the device are in the frame, and nothing says no drift
    assert seen["depth"][0] <= 0.0 and seen["depth"][1] >= my_d.l_z
    assert seen["notes"] == []
    plt.close("all")


def test_deposits_without_the_track_of_each_stay_points(monkeypatch, tmp_path) -> None:
    my_d = SimpleNamespace(l_x=100.0, l_y=100.0, l_z=50.0)
    deposits = [(20.0, 50.0, 5.0), (30.0, 52.0, 40.0), (60.0, 54.0, 20.0)]
    drifting = [[(x, y, z, 0.0), (x, y, 0.0, 1.0)] for x, y, z in deposits]
    seen: dict[str, Any] = {}

    def look(projection, space, pixels):
        seen["lines"] = _deposit_lines(projection) + _deposit_lines(space)
        (points,) = _deposit_points(projection)
        seen["points"] = np.asarray(points.get_offsets())
        seen["in space"] = len(_deposit_points(space))
        handle = projection.figure.legends[0].legend_handles[0]
        seen["handle"] = (handle.get_linestyle(), handle.get_marker())

    _look_at_the_saved_drift_path(monkeypatch, look)

    draw_drift_path(my_d, deposits, None, _carriers(drifting), tmp_path, 1)

    # nothing tells which particle made each deposit: no line joins them
    assert seen["lines"] == []
    np.testing.assert_array_equal(seen["points"], np.asarray(deposits)[:, [0, 2]])
    assert seen["in space"] == 1
    assert seen["handle"] == ("None", "o")
    plt.close("all")


def test_the_deposits_lie_above_the_carriers_and_those_above_the_gain_carriers(
    monkeypatch, tmp_path
) -> None:
    my_d = SimpleNamespace(l_x=100.0, l_y=100.0, l_z=50.0)
    # gain electrons a tenth of a micron apart: a sheet over the whole track
    sheet = [
        [(x, 50.0, 1.0, 0.0), (x, 50.0, 49.0, 1.0)] for x in np.arange(10.0, 90.05, 0.1)
    ]
    deposits = [(30.0, 50.0, 10.0), (50.0, 50.0, 25.0), (70.0, 50.0, 40.0)]
    between = [(40.0, 50.0, 17.5), (60.0, 50.0, 32.5)]
    electrons = [[(x, y, z, 0.0), (x, y, 49.0, 1.0)] for x, y, z in deposits]
    seen: dict[str, Any] = {}

    def close_to(colour):
        return lambda rgb: np.abs(rgb - to_rgba(colour)[:3]).max(axis=-1) < 0.02

    def through(colour):
        # the half-transparent colour over white, once or many times over
        ink = 1 - np.asarray(to_rgba(colour)[:3])
        # the channels the colour darkens enough to tell how much it covers
        strong = ink > 0.2

        def test(rgb):
            cover = (1 - rgb[..., strong]) / ink[strong]
            return (np.ptp(cover, axis=-1) < 0.08) & (cover.mean(axis=-1) > 0.3)

        return test

    def look(projection, space, pixels):
        on_track = [*deposits, *between]
        seen["projected"] = [pixels(projection, (x, z)) for x, _, z in on_track]
        seen["in space"] = [
            pixels(space, point) for point in _on_screen(space, on_track)
        ]
        for name, axes in (("projection", projection), ("space", space)):
            frame = pixels(axes)
            seen[name] = {
                figures.ELECTRON: int(
                    np.count_nonzero(close_to(figures.ELECTRON)(frame))
                ),
                figures.GAIN_ELECTRON: int(
                    np.count_nonzero(through(figures.GAIN_ELECTRON)(frame))
                ),
            }

    _look_at_the_saved_drift_path(monkeypatch, look)

    draw_drift_path(
        my_d,
        deposits,
        None,
        _carriers(electrons, gain=sheet),
        tmp_path,
        1,
        track_ids=[1, 1, 1],
    )

    # at every deposit and midway between two, the picture has the colour of
    # the deposits and not that of the gain electrons under them
    is_deposit = close_to(figures.DEPOSIT)
    assert all(is_deposit(rgb) for rgb in seen["projected"])
    assert all(is_deposit(rgb) for rgb in seen["in space"])
    # the electrons that start at the deposits show on the sheet of the gain
    # electrons, which stays the larger part of both views
    for view in ("projection", "space"):
        assert seen[view][figures.ELECTRON] > 100
        assert seen[view][figures.GAIN_ELECTRON] > 10 * seen[view][figures.ELECTRON]
    plt.close("all")


@pytest.mark.parametrize(
    "x, expected",
    [(500.0, (442.25, 562.25)), (5.0, (0.0, 120.0)), (995.0, (880.0, 1000.0))],
    ids=["middle", "left edge", "right edge"],
)
def test_the_drift_paths_are_drawn_to_true_scale_in_a_slice_around_the_event(
    monkeypatch, tmp_path, x, expected
) -> None:
    # a device far wider than it is thick, and an event 10 um across
    my_d = SimpleNamespace(l_x=1000.0, l_y=1000.0, l_z=120.0)
    deposits = [(x, 500.0, 30.0), (x + 0.5, 500.5, 60.0)]
    electrons = [
        [(dx, dy, dz, 0.0), (dx + 4.0, dy - 4.0, 0.0, 1.0)] for dx, dy, dz in deposits
    ]
    electrons = [
        [(min(max(a, 0.0), 1000.0), b, c, t) for a, b, c, t in p] for p in electrons
    ]
    # the gain carriers start where the electrons cross the gain layer
    gain = [
        [(*path[-1][:2], 1.0, 0.0), (path[-1][0], path[-1][1], 120.0, 1.0)]
        for path in electrons
    ]
    seen: dict[str, Any] = {}
    save = figures.save

    def record(figure, folder, name, *suffixes):
        figure.canvas.draw()
        projection, space, plan = figure.axes
        seen["limits"] = (space.get_xlim3d(), space.get_ylim3d(), space.get_zlim3d())
        seen["box"] = space.get_box_aspect()
        seen["aspects"] = (projection.get_aspect(), plan.get_aspect())
        seen["projection"] = (projection.get_xlim(), projection.get_ylim())
        seen["plan"] = (plan.get_xlim(), plan.get_ylim())
        seen["note"] = [text.get_text() for text in space.texts]
        lines = [c for c in projection.collections if isinstance(c, LineCollection)]
        seen["widths"] = {
            tuple(np.round(np.asarray(c.get_edgecolor())[0, :3], 3)): (
                np.asarray(c.get_linewidth())[0],
                c.get_alpha(),
            )
            for c in lines
        }
        dots = [
            c
            for c in plan.collections
            if not isinstance(c, LineCollection)
            and np.allclose(c.get_facecolor()[0], to_rgba("black"))
        ]
        seen["starts"] = np.asarray(dots[0].get_offsets()) if dots else None
        return save(figure, folder, name, *suffixes)

    monkeypatch.setattr(figures, "save", record)
    draw_drift_path(my_d, deposits, None, _carriers(electrons, gain=gain), tmp_path, 1)

    (x0, x1), (y0, y1), (z0, z1) = seen["limits"]
    # the slice is as wide as the device is thick, around the event and
    # inside the device, over the whole depth
    np.testing.assert_allclose((x0, x1), expected)
    assert 0.0 <= y0 < 500.0 - 4.0 and 500.5 < y1 <= 1000.0
    assert (z0, z1) == (0.0, 120.0)
    everything = np.concatenate([np.asarray(p)[:, :3] for p in electrons + gain])
    assert np.all((everything[:, 0] >= x0) & (everything[:, 0] <= x1))
    # true scale: the box has the proportions of the slice
    box = np.asarray(seen["box"])
    np.testing.assert_allclose(
        box / box[2], np.array([x1 - x0, y1 - y0, 120.0]) / 120.0
    )
    assert seen["note"] and seen["note"][0].startswith("Slice x")
    # both lower panels are to scale; x-z spans the slice and the depth, and
    # x-y the lateral envelope of the event only
    assert seen["aspects"] == (1.0, 1.0)
    np.testing.assert_allclose(seen["projection"], ((x0, x1), (0.0, 120.0)))
    (u0, u1), (v0, v1) = seen["plan"]
    assert u1 - u0 == pytest.approx(v1 - v0) and u1 - u0 < 20.0
    # one dot at the start of every gain path, where its electron ended
    np.testing.assert_allclose(
        sorted(map(tuple, seen["starts"])), sorted(tuple(p[-1][:2]) for p in electrons)
    )
    # the primary carriers are drawn wider than the gain carriers, which are
    # half transparent
    primary = seen["widths"][tuple(np.round(to_rgba(figures.ELECTRON)[:3], 3))]
    multiplied = seen["widths"][tuple(np.round(to_rgba(figures.GAIN_ELECTRON)[:3], 3))]
    assert primary[0] > multiplied[0] and multiplied[1] == 0.5 and primary[1] is None
    plt.close("all")


def test_an_event_whose_carriers_all_stay_where_they_start_shows_the_depth_and_says_so(
    monkeypatch, tmp_path
) -> None:
    my_d = SimpleNamespace(l_x=100.0, l_y=100.0, l_z=50.0)
    # a particle that grazes the surface: every cluster is collected at once
    deposits = [(40.0 + 0.01 * k, 50.0, 0.01 * (k + 1)) for k in range(9)]
    at_rest = [[(x, y, z, 0.0)] for x, y, z in deposits]
    seen: dict[str, Any] = {}

    def look(projection, space, pixels):
        seen["depth"] = projection.get_ylim()
        seen["notes"] = [text.get_text() for text in projection.texts]

    _look_at_the_saved_drift_path(monkeypatch, look)

    draw_drift_path(
        my_d,
        deposits,
        None,
        SimpleNamespace(
            hole_system=SimpleNamespace(paths=at_rest),
            electron_system=SimpleNamespace(paths=at_rest),
        ),
        tmp_path,
        1,
        track_ids=[1] * 9,
    )

    # the frame is the depth of the device, not the 0.1 um of the deposits
    assert seen["depth"][0] <= 0.0 and seen["depth"][1] >= my_d.l_z
    assert seen["notes"] == ["No drifting carriers"]
    plt.close("all")


def test_a_job_joins_the_deposits_by_the_tracks_of_the_deposit_file(
    monkeypatch, tmp_path
) -> None:
    deposits = tmp_path / "deposit.h5"
    write_deposits(
        str(deposits),
        Deposits(
            1,
            {},
            "any",
            None,
            [
                EventDeposits(
                    4,
                    ["d"] * 3,
                    [40.0, 50.0, 60.0],
                    [50.0] * 3,
                    [20.0, 25.0, 30.0],
                    [0.0] * 3,
                    [0.01] * 3,
                    pairs=[100.0] * 3,
                    track_id=[1, 1, 2],
                    parent_id=[0, 0, 1],
                    pdg=[11, 11, 11],
                )
            ],
        ),
    )
    device = SimpleNamespace(
        **{
            **vars(_lgad()),
            "has_avalanche": False,
            "is_strip": False,
            "is_pixel": False,
        }
    )
    seen: dict[str, Any] = {}

    def look(projection, space, pixels):
        (lines,) = _deposit_lines(projection)
        seen["projected"] = lines.get_segments()

    _look_at_the_saved_drift_path(monkeypatch, look)

    write_induced_currents(
        str(deposits),
        str(tmp_path / "current.h5"),
        device,
        _UniformField(),
        1,
        str(tmp_path / "plots"),
    )

    # the two steps of track 1 are joined; the step of track 2 is joined to neither
    assert len(seen["projected"]) == 1
    np.testing.assert_array_equal(seen["projected"][0], [(40.0, 20.0), (50.0, 25.0)])
    plt.close("all")

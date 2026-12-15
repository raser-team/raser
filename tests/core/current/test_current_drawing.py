"""Which electrodes the current pictures are drawn for."""

import re
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import matplotlib.pyplot as plt
import numpy as np
import pytest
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


def test_the_current_curves_keep_their_bins_and_the_axis_shows_the_signal(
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
    assert widths[0] == 3 and widths[1:] == [2, 2, 2, 2]
    _, _, total, edges = drawn["curves"][0]
    # every bin is drawn, 1 ns + 10 ps each, in μA
    np.testing.assert_allclose(edges, 1.0 + 0.01 * np.arange(101))
    np.testing.assert_allclose(total[40:45], 3.0)
    np.testing.assert_allclose(total[45:50], 1.0)
    assert drawn["legend"] == [
        "electrons",
        "holes",
        "gain electrons",
        "gain holes",
        "total",
    ]
    (start, stop), (low, high) = drawn["limits"]
    # the signal lies in bins 40 to 49, centred 1.405 to 1.495 ns
    assert 1.38 < start < 1.405 and 1.495 < stop < 1.52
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


def test_the_electron_charge_is_the_codata_2018_value() -> None:
    assert ELECTRON_CHARGE == ELEMENTARY_CHARGE_C


@pytest.mark.parametrize("with_gain", [False, True])
@pytest.mark.parametrize(
    "lengths", [(50,), (1, 2, 5, 28, 50)], ids=["equal", "unequal"]
)
def test_the_legend_of_the_drift_paths_lies_above_a_frame_the_paths_fill(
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
        entries += ["gain holes", "gain electrons"]
    recorded: dict[str, Any] = {}
    save = figures.save

    def record(figure, folder, name, *suffixes):
        figure.canvas.draw()
        projection, space = figure.axes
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
                np.testing.assert_allclose(xy, np.column_stack((u, v)))
                np.testing.assert_array_equal(xz, xyz[:, [0, 2]])
        legend = projection.get_legend()
        frame = projection.get_window_extent()
        box = legend.get_window_extent()
        recorded["above"] = box.y0 >= frame.y1 - 1
        recorded["inside"] = frame.x0 - 1 <= box.x0 and box.x1 <= frame.x1 + 1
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

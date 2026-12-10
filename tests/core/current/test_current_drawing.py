"""Which electrodes the current pictures are drawn for."""

import re
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from raser.core.current.cal_current import write_induced_currents
from raser.core.current.draw import ELECTRON_CHARGE
from raser.core.current.draw import draw_currents
from raser.core.current.draw_drift_path import draw_drift_path
from raser.core.deposit.deposits import Deposits, EventDeposits, write_deposits
from raser.core.model.constants import ELEMENTARY_CHARGE_C

sys.path.insert(0, str(Path(__file__).parent))
from test_current_gain_time_axis import _lgad, _NoFieldBelow10um, _UniformField  # noqa: E402


def test_only_the_electrodes_with_current_are_drawn_those_whose_parts_cancel_included(tmp_path) -> None:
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
        Deposits(1, {}, "any", None, [EventDeposits(4, ["d"], [50.0], [50.0], [25.0], [0.0], [0.01], pairs=[100.0])]),
    )
    stale = tmp_path / "plots" / "current_4_electrode_7.pdf"
    stale.parent.mkdir(parents=True)
    stale.write_text("from an earlier run")
    device = SimpleNamespace(**{**vars(_lgad()), "has_avalanche": False, "is_strip": False, "is_pixel": False})

    write_induced_currents(str(deposits), str(tmp_path / "current.h5"), device, _UniformField(), 1, str(tmp_path / "plots"))

    assert not stale.exists()
    assert (stale.parent / "current_4.pdf").exists()



def test_a_job_warns_of_the_carriers_that_found_no_field_with_where(tmp_path, caplog) -> None:
    deposits = tmp_path / "deposit.h5"
    write_deposits(
        str(deposits),
        Deposits(1, {}, "any", None, [EventDeposits(4, ["d"], [50.0], [50.0], [25.0], [0.0], [0.01], pairs=[100.0])]),
    )
    device = SimpleNamespace(**{**vars(_lgad()), "has_avalanche": False, "is_strip": False, "is_pixel": False})

    write_induced_currents(str(deposits), str(tmp_path / "current.h5"), device, _NoFieldBelow10um(), 0, None)

    warnings = [record.getMessage() for record in caplog.records if record.levelname == "WARNING"]
    assert len(warnings) == 1
    # the electrons diffuse a little on their way down to 10 um
    assert re.search(r"^1 clusters \(100 carriers\) .* event 4 at x, y, z = [\d.]+, [\d.]+, 9\.\d+ um", warnings[0])


def test_electrode_edges_and_centers_are_centred_in_the_length() -> None:
    from raser.core.current.draw import electrode_centers, electrode_edges

    assert electrode_edges(58, 3, 20) == [-1, 19, 39, 59]
    assert electrode_centers(58, 3, 20) == [9, 29, 49]


def test_pixel_cells_split_the_electrode_number_with_y_running_fastest() -> None:
    from raser.core.current.draw import pixel_cells

    cells = pixel_cells([1, 2, 3, 4, 5, 6], 2, 3)

    assert cells == [(0, 0, 1), (0, 1, 2), (0, 2, 3), (1, 0, 4), (1, 1, 5), (1, 2, 6)]


@pytest.mark.root
def test_pixel_map_puts_each_charge_at_its_x_and_y_position() -> None:
    from raser.core.current.draw import pixel_histogram

    fc = 1e-15
    charge = [(i + 1) * fc for i in range(6)]
    histogram = pixel_histogram(charge, 40, 90, 2, 3, 20, 30)

    for ix in range(2):
        for jy in range(3):
            assert histogram.GetBinContent(ix + 1, jy + 1) == pytest.approx(ix * 3 + jy + 1, rel=1e-9)
    # electrode 5 sits at x = 30, y = 45 (ix = 1, jy = 1)
    assert histogram.GetBinContent(histogram.FindBin(30, 45)) == pytest.approx(5, rel=1e-9)


def test_the_legend_goes_where_the_curve_is_not_and_stays_in_the_plot_frame() -> None:
    import ROOT

    from raser.core.current.draw import _place_legend

    canvas = ROOT.TCanvas("legend_canvas", "legend_canvas", 600, 400)
    canvas.SetMargin(0.15, 0.1, 0.15, 0.05)
    hist = ROOT.TH1D("legend_hist", "", 20, 0.0, 20.0)
    for i in range(1, 11):  # the left half, near the top
        hist.SetBinContent(i, 9.0)
    hist.SetMinimum(0.0)
    hist.SetMaximum(10.0)
    hist.Draw("HIST")
    canvas.Update()

    legend = _place_legend(canvas, [hist], 0.22, 0.2)

    left, right = legend.GetX1(), legend.GetX2()
    bottom, top = legend.GetY1(), legend.GetY2()
    assert left > 0.5
    assert 0.15 <= left and right <= 0.9 and 0.15 <= bottom and top <= 0.95


def test_the_legend_leaves_the_top_to_a_curve_that_runs_along_it() -> None:
    import ROOT

    from raser.core.current.draw import _place_legend

    canvas = ROOT.TCanvas("legend_canvas_top", "legend_canvas_top", 600, 400)
    canvas.SetMargin(0.15, 0.1, 0.15, 0.05)
    hist = ROOT.TH1D("legend_hist_top", "", 20, 0.0, 20.0)
    for i in range(1, 21):
        hist.SetBinContent(i, 9.0)
    hist.SetMinimum(0.0)
    hist.SetMaximum(10.0)
    hist.Draw("HIST")
    canvas.Update()

    legend = _place_legend(canvas, [hist], 0.22, 0.2)

    assert legend.GetY2() < 0.5


def test_the_electron_charge_is_the_codata_2018_value() -> None:
    assert ELECTRON_CHARGE == ELEMENTARY_CHARGE_C


def test_the_legend_of_the_drift_paths_lies_above_a_frame_the_paths_fill(monkeypatch, tmp_path) -> None:
    pytest.importorskip("ROOT")
    import ROOT

    my_d = SimpleNamespace(l_x=100.0, l_y=100.0, l_z=50.0)
    deposits = [(50.0, 50.0, 25.0 + 0.1 * k) for k in range(5)]
    hole_paths = []
    electron_paths = []
    for x in np.linspace(0.0, 100.0, 41):
        hole_paths.append([(x, 50.0, z, index) for index, z in enumerate(np.linspace(25.0, 50.0, 50))])
        electron_paths.append([(x, 50.0, z, index) for index, z in enumerate(np.linspace(25.0, 0.0, 50))])
    my_current = SimpleNamespace(
        hole_system=SimpleNamespace(paths=hole_paths),
        electron_system=SimpleNamespace(paths=electron_paths),
    )
    recorded: dict[str, Any] = {}

    def record(canvas, folder, name, *suffixes):
        pad = canvas.GetPad(2)
        legends = [item for item in pad.GetListOfPrimitives() if isinstance(item, ROOT.TLegend)]
        recorded["legends"] = len(legends)
        recorded["margins"] = (pad.GetLeftMargin(), pad.GetRightMargin(), pad.GetTopMargin())
        if legends:
            legend = legends[0]
            recorded["box"] = (legend.GetX1NDC(), legend.GetY1NDC(), legend.GetX2NDC(), legend.GetY2NDC())
            recorded["entries"] = legend.GetListOfPrimitives().GetSize()
        return tmp_path / "x.png"

    monkeypatch.setattr("raser.supports.figures.save_canvas", record)

    draw_drift_path(my_d, deposits, None, my_current, tmp_path, 1)

    left, right, top = recorded["margins"]
    x1, y1, x2, y2 = recorded["box"]
    assert recorded["legends"] == 1
    assert y1 >= 1 - top
    assert left <= x1 and x2 <= 1 - right
    assert recorded["entries"] == 3

"""Field figures from solved samples, including the solver-free CLI route."""

import json
import pickle
import subprocess
import sys
from itertools import product

import matplotlib.pyplot as plt
import numpy as np
import pytest
from scipy.spatial import Delaunay

from raser.cli.raser import main
from raser.core.field import devsim_draw, field_plots
from raser.core.field.assets import field_pickle_path
from raser.supports import figures


@pytest.fixture
def saved(monkeypatch):
    plots = {}

    def capture(fig, folder, name, *suffixes):
        plots[name] = fig.axes
        plt.close(fig)

    monkeypatch.setattr(figures, "save", capture)
    return plots


def _write(folder, name, bias, points, values, **metadata):
    dimension = 1 if points.ndim == 1 else points.shape[1]
    data = {
        "points": points,
        "values": values,
        "metadata": {"dimension": dimension, "voltage": bias, **metadata},
    }
    if dimension == 3:
        data["elements"] = Delaunay(points).simplices
    field_pickle_path(folder, name, bias).write_bytes(pickle.dumps(data))


def _line_node(folder, *, irradiated=True):
    # A 50 µm active layer, followed by 50 µm of neutral material.
    depth = np.array([0, 0.005, 0.01])
    _write(folder, "NetDoping", 0, depth, np.full(3, -1e12))
    record = {"axes": ["z"], "solved": {"potential": [10, 0, -5]}}
    for bias in (10, 0, -5):
        profile = {
            "points_cm": [0.0025, 0.0075],
            "field": [-bias / 0.005, 0],
            "undepleted_um": [[50, 100]],
        }
        _write(folder, "Potential", bias, depth, [0, bias, bias], profile=profile)
        for carrier, rate in [("n", 1e4), ("p", 2e4)]:
            values = np.full(3, rate if irradiated else 0)
            _write(folder, "TrappingRate_" + carrier, bias, depth, values)
    (folder / "node.json").write_text(json.dumps(record))
    return record


def test_overlays_preserve_signed_edge_field_rate_units_bias_order_and_shading(
    tmp_path, saved
):
    record = _line_node(tmp_path)
    field_plots.draw_bias(tmp_path, 10, ("z",), tmp_path)
    (band,) = saved["electric_field"][0].patches
    assert band.get_label() == "Undepleted"
    assert (band.get_x(), band.get_width()) == (50, 50)
    field_plots.draw_by_bias(tmp_path, tmp_path, record)
    (potential,) = saved["potential_by_bias"]
    (field,) = saved["electric_field_by_bias"]
    n, p = saved["trapping_rate_by_bias"]
    labels = ["0 V", "-5 V", "10 V"]
    for axis in (potential, field, n, p):
        assert [line.get_label() for line in axis.lines] == labels
        assert len({tuple(line.get_color()) for line in axis.lines}) == 3
        np.testing.assert_equal(axis.lines[1].get_color(), field.lines[1].get_color())
    assert [t.get_text() for t in field.get_legend().get_texts()] == labels
    np.testing.assert_allclose(potential.lines[1].get_ydata(), [0, -5, -5])
    np.testing.assert_allclose(field.lines[2].get_xdata(), [25, 75])
    np.testing.assert_allclose(field.lines[2].get_ydata(), [-2, 0])
    np.testing.assert_allclose(n.lines[0].get_ydata(), 1e4)
    np.testing.assert_allclose(p.lines[0].get_ydata(), 2e4)


def test_no_single_bias_overlay_or_zero_rate_plot(tmp_path, saved):
    record = _line_node(tmp_path, irradiated=False)
    field_plots.draw_by_bias(tmp_path, tmp_path, {"solved": {"potential": [0]}})
    assert not saved
    field_plots.draw_by_bias(tmp_path, tmp_path, record)
    assert set(saved) == {"electric_field_by_bias", "potential_by_bias"}


def test_legacy_signed_field_uses_nonzero_edges_and_never_guesses_imported_data():
    points = np.array([0, 0.001, 0.001, 0.004])
    voltage = np.array([0, -2, -2, 1])
    x, field, intervals = field_plots._line_field(points, voltage, {}, False)
    np.testing.assert_allclose(x, [0.0005, 0.0025])
    np.testing.assert_allclose(field, [2000, -1000])
    assert not intervals
    with pytest.raises(ValueError, match="TCAD electric field"):
        field_plots._line_field(points, voltage, {}, True)


@pytest.mark.devsim
def test_solver_and_redraw_use_same_saved_profiles_and_circuit(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert main(["field", "HPK-Si-PiN", "--threads", "2"]) == 0
    node = next(tmp_path.glob("HPK-Si-PiN/field/nodes/*/node.json")).parent
    plots = node / "plots"
    original = {f.name: f.read_bytes() for f in plots.glob("*.png")}
    assert {
        "electric_field_by_bias.png",
        "potential_by_bias.png",
        "mesh_doping.png",
        "device_circuit_200V.png",
        "weighting_field_top_200V.png",
    } <= original.keys()
    assert "trapping_rate_by_bias.png" not in original
    for file in plots.iterdir():
        if file.suffix in (".pdf", ".png"):
            file.unlink()
    assert main(["field", "--draw", str(node)]) == 0
    assert original == {f.name: f.read_bytes() for f in plots.glob("*.png")}
    assert (plots / "device_circuit_200V.pdf").is_symlink()


@pytest.mark.parametrize("axes", [("z", "x"), ("x", "z"), ("y", "z", "x")])
def test_multidimensional_overlay_uses_central_depth_line_and_gradient(
    tmp_path, saved, axes
):
    # 3 kV/cm laterally and ±4 kV/cm vertically give |E| = 5 kV/cm.
    points = np.array(list(product([0.0, 0.01], repeat=len(axes))))
    extra = {"triangles": Delaunay(points).simplices} if len(axes) == 2 else {}
    for bias in (-40, 40):
        v = 3000 * points[:, axes.index("x")] + bias * 100 * points[:, axes.index("z")]
        _write(tmp_path, "Potential", bias, points, v, **extra)
    record = {"axes": axes, "solved": {"potential": [40, -40]}}
    field_plots.draw_by_bias(tmp_path, tmp_path, record)
    for line, bias in zip(saved["potential_by_bias"][0].lines, [-40, 40], strict=True):
        np.testing.assert_allclose(line.get_xdata()[[0, -1]], [0, 100])
        np.testing.assert_allclose(
            line.get_ydata(), 15 + bias * line.get_xdata() / 100, atol=1e-12
        )
    for line in saved["electric_field_by_bias"][0].lines:
        np.testing.assert_allclose(line.get_ydata(), 5)
    assert saved["electric_field_by_bias"][0].get_ylim() == pytest.approx((0, 5.25))


def test_peak_on_back_surface_keeps_entire_lateral_profile_finite(tmp_path, saved):
    # 52 µm is one ULP beyond the back of this mesh after a cm → µm → cm round trip.
    points = np.array(list(product([0.0, 0.0052], [0.0, 0.002])))
    cells = Delaunay(points).simplices
    field = 5 * points[:, 0] / 0.0052
    devsim_draw.draw_field_map(
        points, cells, field, ("z", "x"), "kV/cm", tmp_path, "electric_field"
    )
    lateral = saved["electric_field"][2].lines[0].get_ydata()
    assert np.isfinite(lateral).sum() == devsim_draw.PROFILE_POINTS
    np.testing.assert_allclose(lateral, 5)


@pytest.mark.parametrize("axes", [("z", "x"), ("x", "z"), ("x", "y", "z")])
def test_low_bias_lateral_cut_shares_peak_depth_and_avoids_zero_field_bulk(
    tmp_path, saved, axes
):
    points = np.array(
        list(
            product(
                *[[0, 0.0005, 0.001, 0.01] if a == "z" else [0, 0.002] for a in axes]
            )
        )
    )
    cells = Delaunay(points).simplices
    potential = 5000 * np.minimum(points[:, axes.index("z")], 0.0005)
    field = devsim_draw.field_strength_at_nodes(points, cells, potential)
    assert devsim_draw.peak_depth_cm(points, cells, np.ones_like(field), axes) is None
    for name, values in (("potential", potential), ("electric_field", field / 1000)):
        devsim_draw.draw_field_map(points, cells, values, axes, name, tmp_path, name)
        right = saved[name][2]
        assert "Depth = 0.0" in right.get_title()
        np.testing.assert_allclose(
            right.lines[0].get_ydata(), 0 if name == "potential" else 5, atol=1e-14
        )
    centre = saved["electric_field"][1].lines[-1]
    assert centre.get_ydata()[len(centre.get_ydata()) // 2] == pytest.approx(0)


def test_redraw_cli_needs_only_saved_assets_and_does_not_import_devsim(tmp_path):
    node = tmp_path / "node"
    node.mkdir()
    _line_node(node)
    point = tmp_path / "field" / "points" / "voltage_10"
    point.parent.mkdir(parents=True)
    point.symlink_to(node, target_is_directory=True)
    (node / "iv.csv").write_text("voltage_V,current_A\n0,0\n10,1e-9\n")
    (node / "cv.csv").write_text("voltage_V,capacitance_pF\n0,4\n10,2\n")
    before = {f.name: f.read_bytes() for f in node.iterdir()}
    destination = tmp_path / "figures"
    subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; from raser.cli.raser import main; "
            "assert main(sys.argv[1:]) == 0; assert 'devsim' not in sys.modules",
            "field",
            "--draw",
            str(point.relative_to(tmp_path)),
            "--plot-dir",
            destination.name,
        ],
        cwd=tmp_path,
        check=True,
    )
    assert before == {f.name: f.read_bytes() for f in node.iterdir()}
    for stem in (
        "potential_-5V",
        "electric_field_10V",
        "trapping_rate_0V",
        "electric_field_by_bias",
        "potential_by_bias",
        "trapping_rate_by_bias",
        "iv",
        "cv",
        "mesh_doping",
    ):
        for suffix in ("png", "pdf"):
            assert (destination / f"{stem}.{suffix}").stat().st_size > 0
    assert not (destination / "mesh.png").exists()


def test_redraw_of_a_one_dimensional_node_drops_an_earlier_mesh_figure(tmp_path):
    _line_node(tmp_path)
    plots = tmp_path / "plots"
    plots.mkdir()
    for suffix in ("png", "pdf"):
        (plots / f"mesh.{suffix}").write_bytes(b"earlier")
    assert main(["field", "--draw", str(tmp_path)]) == 0
    assert (plots / "mesh_doping.png").stat().st_size > 0
    assert not (plots / "mesh.png").exists()
    assert not (plots / "mesh.pdf").exists()


def test_missing_recorded_bias_does_not_replace_existing_figures(tmp_path):
    _line_node(tmp_path)
    (tmp_path / "Potential_0V.pkl").unlink()
    plots = tmp_path / "plots"
    plots.mkdir()
    original = plots / "potential_10V.png"
    original.write_bytes(b"previous")
    with pytest.raises(FileNotFoundError, match="Potential_0V.pkl"):
        main(["field", "--draw", str(tmp_path)])
    assert list(plots.iterdir()) == [original]
    assert original.read_bytes() == b"previous"


@pytest.mark.parametrize(
    "options", [["-iv"], ["-bias", "50"], ["-b"], ["--dry-run"], ["HPK-Si-PiN"]]
)
def test_redraw_does_not_launch_a_solve_or_mesh_check(tmp_path, options):
    _line_node(tmp_path)
    original = set(tmp_path.iterdir())
    with pytest.raises(SystemExit):
        main(["field", "--draw", str(tmp_path), *options])
    assert set(tmp_path.iterdir()) == original


@pytest.mark.parametrize("args", [[], ["--draw", "HPK-Si-PiN"]])
def test_plot_dir_requires_saved_fields(tmp_path, monkeypatch, args):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit, match="--plot-dir.*saved field"):
        main(["field", *args, "--plot-dir", "figures"])
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("only", ["record", "pickle", "transfer"])
def test_incomplete_field_directory_reports_missing_input_not_mesh_error(
    tmp_path, only
):
    if only == "record":
        record = {"stage": "field", "axes": ["z"], "solved": {"potential": [10]}}
        (tmp_path / "node.json").write_text(json.dumps(record))
        missing = "Potential_10V.pkl"
    elif only == "pickle":
        _write(tmp_path, "Potential", 10, np.array([0, 0.005]), [0, 10])
        missing = "node.json"
    else:
        (tmp_path / "HEMT_TRANSPORT_IdVg.csv").write_text("Vg_V,Id_mA_per_mm\n0,1\n")
        missing = "HEMT_TRANSPORT_final_profile.csv"
    original = set(tmp_path.iterdir())
    with pytest.raises(FileNotFoundError, match=missing):
        main(["field", "--draw", str(tmp_path)])
    assert set(tmp_path.iterdir()) == original


def test_partial_weighting_bias_names_the_missing_electrode(tmp_path):
    record = _line_node(tmp_path)
    record["solved"]["weighting"] = [10]
    (tmp_path / "node.json").write_text(json.dumps(record))
    top = tmp_path / "weightingfield" / "top"
    top.mkdir(parents=True)
    _write(top, "Potential", 10, np.array([0, 0.005, 0.01]), [1, 0.5, 0])
    (top.parent / "bottom").mkdir()
    with pytest.raises(FileNotFoundError, match="bottom/Potential_10V.pkl"):
        field_plots.redraw(tmp_path)
    assert not (tmp_path / "plots").exists()


@pytest.mark.parametrize("marker", ["read", "inputs", "csv"])
def test_missing_hemt_csv_does_not_create_output(tmp_path, marker):
    record = {"stage": "field", "axes": ["z", "x"], "solved": {"potential": [0]}}
    if marker == "csv":
        (tmp_path / "HEMT_TRANSPORT_IdVg.csv").write_text("Vg_V,Id_mA_per_mm\n0,1\n")
    else:
        reading = {"keys": {"hemt_physics": {"transport_model": "drift_diffusion_v1"}}}
        if marker == "inputs":
            record["inputs"] = {"read": reading}
        else:
            record["read"] = reading
    (tmp_path / "node.json").write_text(json.dumps(record))
    name = "final_profile" if marker == "csv" else "IdVg"
    for destination in (None, tmp_path / "new" / "figures"):
        with pytest.raises(FileNotFoundError, match=f"HEMT_TRANSPORT_{name}.csv"):
            field_plots.redraw(tmp_path, destination)
    assert not (tmp_path / "plots").exists()
    assert not (tmp_path / "new").exists()


def test_missing_doping_triangles_reports_the_doping_file(tmp_path):
    points = np.array(list(product([0.0, 0.0052], [0.0, 0.002])))
    _write(tmp_path, "NetDoping", 0, points, np.full(4, -1e12))
    _write(
        tmp_path,
        "Potential",
        0,
        points,
        points[:, 0] * 1000,
        triangles=Delaunay(points).simplices,
    )
    for carrier in ("n", "p"):
        _write(tmp_path, "TrappingRate_" + carrier, 0, points, np.zeros(4))
    (tmp_path / "node.json").write_text(
        json.dumps({"axes": ["z", "x"], "solved": {"potential": [0]}})
    )
    with pytest.raises(ValueError, match="NetDoping_0V.pkl.*triangles"):
        field_plots.redraw(tmp_path, tmp_path / "figures")
    assert not (tmp_path / "figures").exists()

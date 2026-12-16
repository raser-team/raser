"""Behavioral tests for static deposit layout drawing (no Geant4 required)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import matplotlib.axes
import matplotlib.figure
import numpy as np
import pytest

from raser.cli.raser import main
from raser.core.deposit import static_draw
from raser.core.device.build_device import Detector
from raser.core.device.build_device import device_file
from raser.supports.components import load_component
from raser.supports.paths import component_path
from raser.supports.paths import project_root_context
from raser_app.cflm import Cflm


def _capture_axes(monkeypatch: pytest.MonkeyPatch):
    captured: dict[str, object] = {}
    orig_savefig = matplotlib.figure.Figure.savefig

    def spy_savefig(self, fname, *args, **kwargs):
        by_label = {ax.get_label(): ax for ax in self.axes}
        side = by_label["side"]
        zoom = by_label.get("zoom")
        captured["axes"] = [side, zoom, by_label["notes"], by_label["main"]]
        captured["legends"] = [
            [text.get_text() for text in leg.get_texts()] for leg in self.legends
        ]
        captured["side_texts"] = [text.get_text() for text in side.texts]
        captured["main_texts"] = [text.get_text() for text in by_label["main"].texts]
        captured["notes"] = "\n".join(
            text.get_text() for text in by_label["notes"].texts
        )
        captured["side_xlim"] = side.get_xlim()
        captured["side_ylim"] = side.get_ylim()
        captured["zoom_ylim"] = zoom.get_ylim() if zoom is not None else None
        captured["side_lines"] = [
            {
                "xdata": list(line.get_xdata()),
                "ydata": list(line.get_ydata()),
                "marker": line.get_marker(),
                "ls": line.get_linestyle(),
            }
            for line in side.get_lines()
        ]
        captured["main_lines"] = [
            {"marker": line.get_marker()} for line in by_label["main"].get_lines()
        ]
        return orig_savefig(self, fname, *args, **kwargs)

    annotations: list[tuple[object, dict]] = []
    orig_annotate = matplotlib.axes.Axes.annotate

    def spy_annotate(self, text, xy, *args, **kwargs):
        annotations.append((self, {"text": text, "xy": xy, **kwargs}))
        return orig_annotate(self, text, xy, *args, **kwargs)

    monkeypatch.setattr(matplotlib.figure.Figure, "savefig", spy_savefig)
    monkeypatch.setattr(matplotlib.axes.Axes, "annotate", spy_annotate)
    return captured, annotations


def test_cflm_source_lines_use_gev_and_mm_and_omit_fictional_center_beam(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with project_root_context(tmp_path, Cflm.components):
        _, cflm_source = load_component("source", "cflm_p1")

    lines = static_draw._source_lines(cflm_source)
    joined = "\n".join(lines)
    assert "e-, 21.9–26 GeV, 3 particles per event" in joined
    assert "MeV" not in joined
    assert "21.906 GeV" in joined
    assert "25.9726 GeV" in joined
    assert "24.7832 GeV" in joined
    assert "mm" in joined

    # A custom source without energy_unit must never be mislabeled as MeV.
    unlabelled = static_draw._source_lines(
        {"par_type": "e-", "par_energy": [21.906, 25.9726]}
    )
    assert "MeV" not in "\n".join(unlabelled)

    # Exercise the generic renderer independently of the custom CFLM layout.
    captured, annotations = _capture_axes(monkeypatch)
    static_draw.draw_layout(
        {"Device": Detector("HPK-Si-PiN")}, cflm_source, None, str(tmp_path / "layout")
    )

    assert "21.9–26 GeV" in captured["notes"]
    assert "MeV" not in captured["notes"]
    assert not any(line["marker"] == "*" for line in captured["side_lines"])
    assert not any(line["marker"] == "*" for line in captured["main_lines"])
    ax_side = captured["axes"][0]
    assert not any(
        item.get("arrowprops", {}).get("arrowstyle") == "-|>"
        and item["arrowprops"].get("color") == static_draw.DIRECTION_COLOR
        for ax, item in annotations
        if ax is ax_side or ax is captured["axes"][3]
    )
    legend_labels = [label for group in captured["legends"] for label in group]
    assert "source" not in legend_labels
    assert "emission direction" not in legend_labels


def test_cflm_layout_shows_the_three_actual_starts_and_energies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with project_root_context(tmp_path, Cflm.components):
        _, source = load_component("source", "cflm_p1")
    monkeypatch.chdir(tmp_path)
    savefig = matplotlib.figure.Figure.savefig
    figures: list[matplotlib.figure.Figure] = []

    def record(figure, *args, **kwargs):
        figures.append(figure)
        return savefig(figure, *args, **kwargs)

    monkeypatch.setattr(matplotlib.figure.Figure, "savefig", record)
    assert main(["deposit", "--draw", "cflm"]) == 0
    figure = figures[0]
    labels = [text.get_text() for legend in figure.legends for text in legend.get_texts()]
    assert "21.906, 25.9726, 24.7832 GeV" in " ".join(labels)
    assert "MeV" not in " ".join(labels)
    assert "source" not in labels
    assert "emission direction" not in labels
    assert all(line.get_marker() != "*" for ax in figure.axes for line in ax.lines)
    side, _, zoom = figure.axes
    for axis in (side, zoom):
        tracks = [np.asarray(line.get_xydata()) for line in axis.lines]
        np.testing.assert_array_equal(
            np.array([track[0] for track in tracks if len(track) == 2]),
            np.asarray(source["par_in"])[:, [2, 0]],
        )


def test_cflm_cli_draw_needs_no_g4ppyy_and_reports_gev(tmp_path: Path) -> None:
    script = (
        "import sys; sys.modules['g4ppyy'] = None\n"
        "from raser.cli.raser import main\n"
        "raise SystemExit(main(['deposit', '--draw', 'cflm']))\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        env={
            **os.environ,
            "PYTHONPATH": str(Path(__file__).resolve().parents[3] / "src"),
            "MPLBACKEND": "Agg",
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr


@pytest.mark.parametrize(
    ("source_block", "towards_y_um"),
    [
        ({"name": "beam/muon", "at": [0, 2000, 0], "towards": [0, 0, 17000]}, 0.0),
        ({"name": "decay/Sr90", "at": [0, 2000, 0], "towards": [0, 0, 17000]}, 0.0),
        ({"name": "decay/Sr90", "at": [0, 2000, 0], "towards": [0, 500, 17000]}, 500.0),
    ],
    ids=["muon_tilted_origin", "collimator_tilted_origin", "collimator_tilted_offset"],
)
def test_cropped_tilted_beam_projects_into_viewport_with_true_slope(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    source_block: dict,
    towards_y_um: float,
) -> None:
    monkeypatch.chdir(tmp_path)
    assert main(["new", "--from", "HPK-Si-PiN", "HPK-Si-PiN"]) == 0
    signal_dir = tmp_path / "HPK-Si-PiN" / "signal"

    setup_text = component_path("g4setup", "device_alone.py").read_text(
        encoding="utf-8"
    )
    setup_text = setup_text.replace(
        '"source": {"name": "decay/Sr90"}',
        f'"source": {json.dumps(source_block)}',
    )
    (signal_dir / "device_alone.py").write_text(setup_text, encoding="utf-8")
    cfg_path = signal_dir / "config.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    cfg["deposit"]["g4setup"] = "./device_alone.py"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")

    captured, annotations = _capture_axes(monkeypatch)
    assert main(["deposit", "--draw", str(signal_dir)]) == 0

    ax_side = captured["axes"][0]
    z0, z1 = captured["side_xlim"]
    y0, y1 = captured["side_ylim"]
    expected_slope = (towards_y_um * 1e-3 - 2.0) / 17.0

    # Star marker is inside the visible side-view box and lies on the true ray.
    stars = [line for line in captured["side_lines"] if line["marker"] == "*"]
    assert len(stars) == 1
    star_z = stars[0]["xdata"][0]
    star_y = stars[0]["ydata"][0]
    assert z0 < star_z < z1
    assert y0 < star_y < y1
    assert star_y == pytest.approx(2.0 + expected_slope * star_z, abs=1e-9)

    # Beam direction arrow is inside the viewport and matches the exact dy/dz slope.
    beam_arrows = [
        item
        for ax, item in annotations
        if ax is ax_side and item.get("arrowprops", {}).get("arrowstyle") == "-|>"
    ]
    assert len(beam_arrows) == 1
    z_end, y_end = beam_arrows[0]["xy"]
    z_start, y_start = beam_arrows[0]["xytext"]
    assert z0 < z_start < z_end < z1
    assert y0 < y_start < y1 and y0 < y_end < y1
    assert (y_end - y_start) / (z_end - z_start) == pytest.approx(
        expected_slope, rel=1e-6
    )
    assert y_start == pytest.approx(2.0 + expected_slope * z_start, abs=1e-9)

    # The equal-scale zoom stays on the 1.3 mm device instead of stretching to y=2 mm.
    assert captured["zoom_ylim"] is not None
    assert captured["zoom_ylim"][1] < 1.2


def test_cropped_beam_missing_viewport_draws_no_fake_arrow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    device = Detector(
        "HPK-Si-PiN",
        json.loads(device_file("HPK-Si-PiN").read_text(encoding="utf-8")),
    )
    setup = {
        "name": "off_axis",
        "geant4_model": "device",
        "materials": {},
        "objects": {},
        "source": {
            "name": "beam/muon",
            "at": [0, 5000, 0],
            "towards": [0, 5000, 17000],
        },
        "along_beam": ["source", {"gap": 17000}, {"slot": "Device"}],
        "world": "G4_Galactic",
        "maxstep": 2,
    }
    _, source = load_component("source", "beam/muon")
    captured, annotations = _capture_axes(monkeypatch)
    static_draw.draw_layout({"Device": device}, source, setup, str(tmp_path / "miss"))

    # The side view shows the source where it is (y = 5 mm) and its true,
    # parallel direction: no arrow is bent towards the device it misses.
    ax_side = captured["axes"][0]
    stars = [line for line in captured["side_lines"] if line["marker"] == "*"]
    assert len(stars) == 1
    assert stars[0]["ydata"][0] == pytest.approx(5.0)
    arrows = [
        item
        for ax, item in annotations
        if ax is ax_side and item.get("arrowprops", {}).get("arrowstyle") == "-|>"
    ]
    assert len(arrows) == 1
    assert arrows[0]["xy"][1] == pytest.approx(5.0)
    assert arrows[0]["xytext"][1] == pytest.approx(5.0)
    assert any("misses this view" in text for text in captured["main_texts"])

"""Static layout drawing of an experiment from its configuration alone."""

import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from raser.cli.raser import main
from raser.core.deposit.simulate_deposits import layout_of
from raser.lifecycle import nodes
from raser.stages import deposit
from raser.supports.paths import named_project


@pytest.fixture
def viewer(monkeypatch):
    def render(devices, source, setup, output, *, laser=None):
        if setup is not None:
            layout_of(devices, setup)
        if output is not None:
            Path(output + ".png").write_bytes(b"preview")

    viewer = Mock(side_effect=render)
    monkeypatch.setattr(deposit, "draw_layout", viewer)
    return viewer


@pytest.fixture
def signal():
    return named_project("HPK-Si-PiN") / "signal"


def _settings(folder, section, **values):
    path = folder / "config.json"
    config = json.loads(path.read_text())
    config[section].update(values)
    path.write_text(json.dumps(config))


def _node(folder):
    (node,) = (folder / "nodes/deposit_vis").glob("*/node.json")
    return node.parent


def test_device_template_then_folder_then_current_directory_reuse(
    viewer, monkeypatch, capsys
):
    assert main(["deposit", "--draw", "HPK-Si-PiN"]) == 0
    folder = Path.cwd() / "HPK-Si-PiN/signal"
    node = _node(folder)
    record = nodes.read(node)
    placed, source, setup = viewer.call_args.args[:3]
    assert source["name"] == "Sr90"
    assert source["collimator"]["material"] == "G4_Cu" and "par_cone" not in source
    assert not (Path.cwd() / "Sr90").exists()
    assert placed["Device"].l_z == 50
    assert record["inputs"] == {
        "slice": "deposit_vis",
        "version": 3,
        "components": {
            "devices": {"Device": placed["Device"].device_dict},
            "g4setup": setup,
            "source": source,
        },
    }
    assert record["state"] == "done"
    assert record["fingerprint"] == nodes.fingerprint(record["inputs"])
    assert record["node"] == node.name == record["fingerprint"][:12]
    png = node / "plots/g4_geometry.png"
    assert png.read_bytes() == b"preview"
    before = png.stat()
    view = folder / "deposit_vis" / "plots"
    assert view.is_symlink() and view.resolve(strict=True) == node / "plots"
    public = view / png.name
    assert str(public) in capsys.readouterr().out
    view.unlink()
    monkeypatch.setattr(
        nodes, "lock", Mock(side_effect=AssertionError("locked reusable node"))
    )
    assert main(["dep", str(folder), "--draw"]) == 0
    monkeypatch.chdir(folder)
    assert main(["deposit", "--draw"]) == 0
    assert capsys.readouterr().out.splitlines() == [str(public), str(public)]
    assert public.samefile(png)
    assert (png.stat().st_ino, png.stat().st_mtime_ns) == (
        before.st_ino,
        before.st_mtime_ns,
    )
    viewer.assert_called_once()
    assert not list(folder.rglob("*.part"))
    for extra in ("runs", "points", "nodes/deposit"):
        assert not (folder / extra).exists()


def test_changes_follow_resolved_source_setup_detector_and_ignore_plots(signal, viewer):
    def draw(*args):
        assert main(["deposit", "--draw", str(signal), *args]) == 0

    draw()
    _settings(signal, "deposit", plots=-1)
    draw()
    assert viewer.call_count == 1
    _settings(signal, "deposit", plots=[1, 2])
    draw()
    assert viewer.call_count == 1
    _settings(signal, "deposit", g4setup={"name": "device_alone", "maxstep": 1})
    draw()
    assert viewer.call_args.args[2]["maxstep"] == 1
    _settings(signal, "field", device={"l_z": 60})
    draw()
    assert viewer.call_args.args[0]["Device"].l_z == 60
    _settings(
        signal,
        "deposit",
        g4setup={
            "name": "device_alone",
            "source": {"name": "beam/muon", "par_energy": 2000},
        },
    )
    draw()
    assert viewer.call_args.args[1]["par_energy"] == 2000
    assert viewer.call_args.args[1]["par_type"] == "mu-"
    _settings(signal, "current", plots=[1, 3])
    _settings(signal, "deposit", events_per_job=[5, 20])
    draw()
    assert (
        len(list((signal / "nodes/deposit_vis").glob("*/node.json")))
        == viewer.call_count
        == 4
    )


def test_all_reference_positions_of_application_are_fingerprinted(viewer):
    assert main(["deposit", "--draw", "pimg"]) == 0
    devices = nodes.read(_node(Path("pimg")))["inputs"]["components"]["devices"]
    assert set(devices) == {
        "front1",
        "front2",
        "front3",
        "rear1",
        "rear2",
        "rear3",
        "calorimeter",
    }
    assert devices["calorimeter"]["direct_edep"]
    assert {devices[k]["det_name"] for k in devices if k != "calorimeter"} == {
        "pCT_tracker"
    }
    placed, source, setup = viewer.call_args.args[:3]
    assert setup["name"] == "head_phantom"
    assert source["par_type"] == "proton" and source["par_energy"] == 200.0
    assert [placed[k].l_z for k in ("front1", "calorimeter")] == [400, 255000]


def test_reference_device_override_changes_the_node(signal, viewer):
    folder = signal.parent / "timeres"
    argv = ["deposit", "--draw", str(folder)]
    assert main(argv) == 0
    first = _node(folder)
    devices = nodes.read(first)["inputs"]["components"]["devices"]
    assert devices["ref"]["det_name"] == "HPK-Si-LGAD"
    assert devices["dut"]["det_name"] == "HPK-Si-PiN"
    _settings(folder, "field", **{"ref.voltage": 123})
    assert main(argv) == 0
    assert viewer.call_args.args[0]["ref"].voltage == 123
    assert len(list(first.parent.glob("*/node.json"))) == 2


def test_toy_mip_source_draws_a_layout(signal, viewer):
    _settings(
        signal,
        "deposit",
        g4setup={"name": "device_alone", "source": "toy/MIP"},
    )
    assert main(["deposit", "--draw", str(signal)]) == 0
    assert viewer.call_args.args[1]["kind"] == "toy_mip"


@pytest.mark.parametrize(
    ("template", "sub"),
    [
        ("bmos", None),
        ("hbf", None),
        ("NJU-PiN", "tct"),
        ("telescope", "TAICHU3"),
    ],
)
def test_builtin_templates_draw_layouts(template, sub, viewer):
    project = named_project(template)
    folder = project / sub if sub else project
    assert main(["deposit", "--draw", str(folder)]) == 0
    viewer.assert_called_once()


def test_cflm_draws_its_own_whole_apparatus(viewer):
    """cflm builds its own Geant4 world: its own layout draws the pipe and
    the 24 pads in place of the general layout of a g4setup."""
    folder = named_project("cflm")
    assert main(["deposit", "--draw", str(folder)]) == 0
    viewer.assert_not_called()
    (picture,) = (folder / "nodes" / "deposit_vis").glob("*/plots/g4_geometry.png")
    assert picture.stat().st_size > 10_000


def test_workflow_without_a_deposit_slice_is_refused(viewer):
    with pytest.raises(SystemExit, match="no deposit slice"):
        main(["deposit", "--draw", "hemt"])
    viewer.assert_not_called()
    assert not (Path("hemt") / "nodes").exists()


@pytest.mark.parametrize(
    ("section", "setting", "reason"),
    [
        ("deposit", {"g4setup": ["device_alone"]}, "single value for deposit.g4setup"),
        (
            "deposit",
            {
                "g4setup": {
                    "name": "device_alone",
                    "source": ["beam/muon", "decay/Sr90"],
                }
            },
            "single value for deposit.g4setup.source",
        ),
        (
            "deposit",
            {
                "g4setup": {
                    "name": "device_alone",
                    "source": {"par_radius": [1000, 2500]},
                }
            },
            "single value for deposit.g4setup.source.par_radius",
        ),
        ("field", {"device": {"l_z": [50, 60]}}, "single value for field.device.l_z"),
        ("field", {"voltage": [120, 200]}, "single value for field.voltage"),
    ],
)
def test_invalid_source_scan_fails_before_rendering(
    signal, viewer, section, setting, reason
):
    _settings(signal, section, **setting)
    with pytest.raises(SystemExit, match=reason):
        main(["deposit", "--draw", str(signal)])
    viewer.assert_not_called()
    assert not (signal / "nodes").exists()


@pytest.mark.parametrize(
    "options",
    [
        ["--seed", "0"],
        ["--seed", "1"],
        ["-s", "2"],
        ["--dry-run"],
        ["-mem", "2"],
        ["--driver", "TSG_QT_GLES"],
    ],
)
def test_seed_run_or_driver_options_leave_nothing(signal, viewer, capsys, options):
    code = 2 if options[0] == "--driver" else None
    if code == 2:
        with pytest.raises(SystemExit) as stopped:
            main(["deposit", "--draw", str(signal), *options])
        assert stopped.value.code == 2
        assert "unrecognized arguments: --driver" in capsys.readouterr().err
    else:
        with pytest.raises(SystemExit, match="does not support|--seed"):
            main(["deposit", "--draw", str(signal), *options])
    viewer.assert_not_called()
    assert not (signal / "nodes").exists()


@pytest.mark.parametrize("damage", ["missing", "empty"])
def test_damaged_picture_is_regenerated(signal, viewer, damage):
    argv = ["deposit", "--draw", str(signal)]
    assert main(argv) == 0
    png = _node(signal) / "plots/g4_geometry.png"
    if damage == "empty":
        png.write_bytes(b"")
    else:
        png.unlink()
    assert main(argv) == 0
    assert viewer.call_count == 2
    assert png.read_bytes() == b"preview"
    assert not list(signal.rglob("*.part"))


def test_checked_again_under_lock(signal, viewer, monkeypatch):
    argv = ["deposit", "--draw", str(signal)]
    assert main(argv) == 0
    record = nodes.read(_node(signal))
    monkeypatch.setattr(nodes, "found", Mock(side_effect=[None, record]))
    lock = Mock(wraps=nodes.lock)
    monkeypatch.setattr(nodes, "lock", lock)
    assert main(argv) == 0
    lock.assert_called_once_with(_node(signal), wait=True)
    viewer.assert_called_once()


@pytest.mark.parametrize("failure", ["empty", "missing", "interrupt", "exception"])
def test_failure_cleans_part_and_releases_lock(signal, monkeypatch, failure):
    def render(devices, source, setup, output, *, laser=None):
        if failure == "empty":
            Path(output + ".png").touch()
        if failure == "interrupt":
            raise KeyboardInterrupt
        if failure == "exception":
            raise RuntimeError("render failed")

    monkeypatch.setattr(deposit, "draw_layout", render)
    with pytest.raises(KeyboardInterrupt if failure == "interrupt" else RuntimeError):
        main(["deposit", "--draw", str(signal)])
    assert not list(signal.rglob("*.part"))
    assert not list(signal.rglob("node.json"))
    (lock,) = (signal / "nodes/deposit_vis").glob(".*.lock")
    held = nodes.lock(lock.with_name(lock.stem[1:]))
    assert held is not None
    held.close()


def test_real_static_draw_needs_no_g4ppyy_and_writes_a_png(tmp_path):
    script = (
        "import sys; sys.modules['g4ppyy'] = None\n"
        "from raser.cli.raser import main\n"
        "raise SystemExit(main(['deposit', '--draw', 'HPK-Si-PiN']))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        env={
            **os.environ,
            "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src"),
            "MPLBACKEND": "Agg",
        },
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout[-2000:] + result.stderr[-2000:]
    node = _node(tmp_path / "HPK-Si-PiN/signal")
    image = node / "plots/g4_geometry.png"
    assert image.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    record = nodes.read(node)
    assert record["inputs"]["version"] == 3
    assert "seed" not in record["inputs"] and "settings" not in record["inputs"]
    public = tmp_path / "HPK-Si-PiN/signal/deposit_vis/plots/g4_geometry.png"
    assert public.samefile(image)
    assert str(public) in result.stdout
    assert not list(tmp_path.rglob("*.part"))

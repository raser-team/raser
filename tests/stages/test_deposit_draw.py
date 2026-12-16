"""Preview the actual experiment components, replacing only the Geant4 viewer."""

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
from raser.supports.seeding import MAX_ROOT_SEED


@pytest.fixture
def viewer(monkeypatch):
    def render(placed, source, setup, events, seed, driver, *, output):
        layout_of(placed, setup)
        if output is not None:
            Path(output + ".png").write_bytes(b"preview")

    viewer = Mock(side_effect=render)
    monkeypatch.setattr(deposit, "view_geometry", viewer)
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
    placed, source, setup, events, seed, driver = viewer.call_args.args
    assert (events, seed, driver) == (100, 1, "TSG_OFFSCREEN")
    assert source["name"] == "Sr90"
    assert source["collimator"]["material"] == "G4_Cu" and "par_cone" not in source
    assert not (Path.cwd() / "Sr90").exists()
    assert placed["Device"].l_z == 50
    assert record["inputs"] == {
        "slice": "deposit_vis",
        "version": 1,
        "settings": {"events": events, "driver": driver},
        "components": {
            "devices": {"Device": placed["Device"].device_dict},
            "g4setup": setup,
            "source": source,
        },
        "seed": seed,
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
    assert (
        main(["dep", str(folder), "--draw", "--driver", "tsg_offscreen", "--seed", "1"])
        == 0
    )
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


def test_changes_follow_resolved_source_setup_detector_and_preview_settings(
    signal, viewer
):
    def draw(*args):
        assert main(["deposit", "--draw", str(signal), *args]) == 0

    draw()
    _settings(signal, "deposit", plots=0)
    draw()
    assert viewer.call_args.args[3] == 1
    draw("--seed", str(MAX_ROOT_SEED))
    assert viewer.call_args.args[4] == MAX_ROOT_SEED
    for driver in ("TSG", "TSG_FILE"):
        draw("--driver", driver)
        assert viewer.call_args.args[5] == driver
    _settings(signal, "field", device={"l_z": 60})
    draw()
    assert viewer.call_args.args[0]["Device"].l_z == 60
    _settings(signal, "deposit", g4setup={"name": "device_alone", "maxstep": 1})
    draw()
    assert viewer.call_args.args[2]["maxstep"] == 1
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
        == 8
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
    assert viewer.call_args.args[3] == 1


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


@pytest.mark.parametrize("driver", ["TSG_QT_GLES", "OGL"])
def test_window_closes_normally_without_either_node(signal, viewer, driver):
    assert (
        main(["deposit", "--draw", str(signal), "--driver", driver, "--seed", "2"]) == 0
    )
    assert viewer.call_args.args[3:] == (100, 2, driver)
    assert viewer.call_args.kwargs == {"output": None}
    assert not (signal / "nodes").exists()
    assert not list(signal.rglob("*.part"))


@pytest.mark.parametrize(
    "target,reason",
    [("hemt", "no deposit slice"), ("cflm", "no Geant4"), ("NJU-PiN/tct", "no Geant4")],
)
def test_workflow_must_use_a_geant4_setup(viewer, target, reason):
    if "/" in target:
        named_project("NJU-PiN")
    with pytest.raises(SystemExit, match=reason):
        main(["deposit", "--draw", target])
    viewer.assert_not_called()
    assert not (Path(target) / "nodes").exists()


@pytest.mark.parametrize(
    ("section", "setting", "reason"),
    [
        (
            "deposit",
            {"g4setup": {"name": "device_alone", "source": "toy/MIP"}},
            "toy_mip",
        ),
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
        ("deposit", {"plots": [1, 2]}, "single value for deposit.plots"),
        *(
            ("deposit", {"plots": value}, "deposit.plots")
            for value in (-1, True, 1.0, "1", None)
        ),
    ],
)
def test_invalid_source_scan_or_count_fails_before_rendering(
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
        ["--driver", "DAWNFILE"],
        ["--driver", "VRML2FILE"],
        ["--driver", "HEPREPFILE"],
        ["--seed", "0"],
        ["--seed", str(MAX_ROOT_SEED + 1)],
    ],
)
def test_unsupported_output_or_invalid_seed_leaves_nothing(signal, viewer, options):
    with pytest.raises(SystemExit, match="writes no picture|--seed"):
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
    def render(*args, output):
        if failure == "empty":
            Path(output + ".png").touch()
        if failure == "interrupt":
            raise KeyboardInterrupt
        if failure == "exception":
            raise RuntimeError("render failed")

    monkeypatch.setattr(deposit, "view_geometry", render)
    with pytest.raises(KeyboardInterrupt if failure == "interrupt" else RuntimeError):
        main(["deposit", "--draw", str(signal)])
    assert not list(signal.rglob("*.part"))
    assert not list(signal.rglob("node.json"))
    (lock,) = (signal / "nodes/deposit_vis").glob(".*.lock")
    held = nodes.lock(lock.with_name(lock.stem[1:]))
    assert held is not None
    held.close()


@pytest.mark.geant4
@pytest.mark.slow
def test_tsg_file_writes_inside_a_project_with_spaces(tmp_path):
    # Each real preview needs its own Geant4 process.
    parent = tmp_path / "my experiments"
    parent.mkdir()
    run = subprocess.run(
        [
            sys.executable,
            "-c",
            "from raser.cli.raser import main; raise SystemExit(main())",
            "deposit",
            "--draw",
            "HPK-Si-PiN",
            "--driver",
            "TSG_FILE",
        ],
        cwd=parent,
        env={
            **os.environ,
            "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src"),
        },
        capture_output=True,
        text=True,
    )
    assert run.returncode == 0, run.stdout[-2000:] + run.stderr[-2000:]
    node = _node(parent / "HPK-Si-PiN/signal")
    image = node / "plots/g4_geometry.png"
    assert image.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    assert nodes.read(node)["inputs"]["settings"]["driver"] == "TSG_FILE"
    public = parent / "HPK-Si-PiN/signal/deposit_vis/plots/g4_geometry.png"
    assert public.samefile(image)
    assert str(public) in run.stdout
    assert not list(parent.rglob("*.part"))
    assert not (tmp_path / "my").exists()

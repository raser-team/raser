"""The GDML file used by the deposit node, from config.json to job execution."""

import json
import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from raser.cli.raser import main
from raser.lifecycle import nodes, workflow
from raser.stages import chain, deposit
from raser.supports.components import component_directory
from raser.supports.paths import project_root_context

_ROOT = Path(__file__).resolve().parents[2]
_GDML = b"""<gdml>
  <materials/>
  <solids><box name="board" x="1" y="1" z="1" lunit="mm"/></solids>
  <structure>
    <volume name="World_Wrapper">
      <materialref ref="G4_Si"/><solidref ref="board"/>
    </volume>
  </structure>
  <setup name="Default" version="1.0"><world ref="World_Wrapper"/></setup>
</gdml>
"""


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)
    monkeypatch.delenv("RASER_COMPONENT_PATH", raising=False)
    project = tmp_path / "HPK-Si-PiN"
    shutil.copytree(_ROOT / "src/raser/templates/HPK-Si-PiN/signal", project / "signal")
    shutil.copyfile(
        _ROOT / "src/raser/components/device/HPK-Si-PiN.json", project / "device.json"
    )
    return project


@pytest.fixture
def board(project: Path) -> Path:
    config = project / "signal/config.json"
    settings = json.loads(config.read_text())
    settings["deposit"]["g4setup"] = "pcb_readout_gdml"
    config.write_text(json.dumps(settings))
    path = project / "components/g4setup/pcb_readout.gdml"
    path.parent.mkdir(parents=True)
    path.write_bytes(_GDML)
    return path


def _plan(project: Path) -> tuple[dict, str]:
    # Inspect the real dry-run record before it is discarded.
    stamp = Mock(wraps=workflow._stamp)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(workflow, "_stamp", stamp)
        assert main(["signal", str(project), "--seed", "1", "--dry-run"]) == 0
    flow, record = stamp.call_args.args[:2]
    inputs, node = workflow.job_nodes(flow, record, 0)["deposit"]
    assert inputs["components"]["g4setup"] == record["files"]["g4setup"]
    return inputs, node


@pytest.mark.parametrize("override", [False, True])
def test_deposit_follows_the_selected_board(
    project: Path, board: Path, override: bool
) -> None:
    if override:
        config = project / "signal/config.json"
        settings = json.loads(config.read_text())
        settings["deposit"]["g4setup"] = {
            "name": "pcb_readout_gdml",
            "gdml": {"file": "selected.gdml"},
        }
        config.write_text(json.dumps(settings))
        board = board.rename(board.with_name("selected.gdml"))

    silicon, first = _plan(project)
    assert silicon["components"]["g4setup"]["gdml"]["sha256"] == nodes.file_digest(
        board
    )
    board.write_bytes(_GDML.replace(b"G4_Si", b"G4_AIR"))
    air, second = _plan(project)
    assert first != second
    assert air["components"]["g4setup"]["gdml"]["sha256"] == nodes.file_digest(board)
    board.unlink()
    with pytest.raises(FileNotFoundError, match=board.name):
        _plan(project)


def test_device_alone_keeps_the_script_snapshot_and_fingerprint(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inputs, node = _plan(project)
    # Compare against planning with only the original source derivation.
    monkeypatch.delitem(chain.DERIVED, "g4setup")
    original, old_node = _plan(project)
    assert json.dumps(inputs["components"]["g4setup"]) == json.dumps(
        original["components"]["g4setup"]
    )
    assert node == old_node
    assert nodes.fingerprint(inputs) == nodes.fingerprint(original)


def test_planning_rejects_missing_file_setting_and_unreadable_board(
    project: Path, board: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    read = chain.READERS["g4setup"]

    def without_file(name):
        setup = read(name)
        del setup["gdml"]["file"]
        return setup

    with monkeypatch.context() as patch:
        patch.setitem(chain.READERS, "g4setup", without_file)
        with pytest.raises(ValueError, match=r"gdml\.file"):
            _plan(project)

    board.unlink()
    board.mkdir()
    with pytest.raises(ValueError, match=board.name):
        _plan(project)


@pytest.mark.parametrize("remove", [False, True])
def test_changed_board_cannot_publish_deposits(
    project: Path, board: Path, remove: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Seeding runs after planning, immediately before the deposit slice.
    expected = nodes.file_digest(board)

    def change_board(seed):
        if remove:
            board.unlink()
        else:
            board.write_bytes(_GDML.replace(b"G4_Si", b"G4_AIR"))

    monkeypatch.setattr("raser.supports.seeding.seed_generators", change_board)
    writer = Mock(side_effect=AssertionError("started transport with stale geometry"))
    monkeypatch.setattr(deposit, "write_simulated_deposits", writer)
    root = project / "signal"
    with pytest.raises(FileNotFoundError if remove else ValueError) as error:
        main(["deposit", str(root), "--seed", "1"])
    assert board.name in str(error.value)
    if not remove:
        assert expected in str(error.value)
        assert nodes.file_digest(board) in str(error.value)
    writer.assert_not_called()
    record = json.loads((root / "runs/default/seed_1/run.json").read_text())
    assert record["files"]["g4setup"]["gdml"]["sha256"] == expected
    assert not list((root / "nodes/deposit").glob("????????????/node.json"))
    assert not list(root.rglob("deposit.h5"))
    assert not (root / ".views" / "current").is_symlink()


def test_gdml_dry_run_never_imports_transport_or_root(
    project: Path, board: Path
) -> None:
    script = """
import sys
class BlockRuntimes:
    def find_spec(self, fullname, *args):
        if fullname.split('.')[0] in ('g4ppyy', 'ROOT'):
            raise AssertionError(fullname)

sys.meta_path.insert(0, BlockRuntimes())
from raser.cli.raser import main
from raser.lifecycle.workflow import read_config
from raser_bench.signal import WORKFLOW
from pathlib import Path

config = read_config(WORKFLOW, Path(sys.argv[1]) / 'signal')
assert config['set']['deposit.g4setup'] == 'pcb_readout_gdml'
assert main(['signal', sys.argv[1], '--seed', '1', '--dry-run']) == 0
assert not {'g4ppyy', 'ROOT'} & sys.modules.keys()
"""
    result = subprocess.run(
        [sys.executable, "-c", script, str(project)],
        env={**os.environ, "PYTHONPATH": str(_ROOT / "src")},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert "deposit" in result.stdout


@pytest.mark.parametrize("kind", ["name", "relative", "absolute"])
def test_selected_path_and_node_fingerprint(
    project: Path, board: Path, kind: str
) -> None:
    settings_path = project / "signal/config.json"
    settings = json.loads(settings_path.read_text())
    if kind == "name":
        shadow = project / "components/pcb_readout.gdml"
        selector = "pcb_readout.gdml"
    elif kind == "relative":
        shadow = project / "components/board/pcb_readout.gdml"
        selector = "board/pcb_readout.gdml"
        target = project / "signal" / selector
        target.parent.mkdir(parents=True)
        board.rename(target)
        board = target
    else:
        shadow = project / "components/pcb_readout.gdml"
        board = board.rename(project / "absolute.gdml")
        selector = str(board)
    shadow.parent.mkdir(parents=True, exist_ok=True)
    shadow.write_bytes(b"incorrect shadow")
    settings["deposit"]["g4setup"] = {
        "name": "pcb_readout_gdml",
        "gdml": {"file": selector},
    }
    settings_path.write_text(json.dumps(settings))
    first_inputs, first = _plan(project)
    assert first_inputs["components"]["g4setup"]["gdml"]["sha256"] == nodes.file_digest(
        board
    )
    shadow.write_bytes(b"changed shadow")
    assert _plan(project)[1] == first
    board.write_bytes(_GDML.replace(b"G4_Si", b"G4_AIR"))
    second_inputs, second = _plan(project)
    assert first != second
    assert second_inputs["components"]["g4setup"]["gdml"][
        "sha256"
    ] == nodes.file_digest(board)
    print(
        f"{kind} path={board} before={first} after={second} digest={nodes.file_digest(board)}"
    )
    board.unlink()
    with pytest.raises(FileNotFoundError):
        _plan(project)


@pytest.mark.parametrize("kind", ["name", "relative", "absolute"])
@pytest.mark.parametrize("visual", [False, True])
def test_stage_reaches_checked_constructor(project, board, kind, visual, monkeypatch):
    settings_path = project / "signal/config.json"
    settings = json.loads(settings_path.read_text())
    if kind == "relative":
        selector = "board/pcb_readout.gdml"
        target = project / "signal" / selector
        target.parent.mkdir(parents=True)
        board.rename(target)
        board = target
    elif kind == "absolute":
        selector = str(board)
    else:
        selector = board.name
    settings["deposit"]["g4setup"] = {
        "name": "pcb_readout_gdml",
        "gdml": {"file": selector},
    }
    settings_path.write_text(json.dumps(settings))
    inputs, node = _plan(project)
    setup = inputs["components"]["g4setup"]
    spec = importlib.util.spec_from_file_location(
        "gdml_fake_fixture", _ROOT / "tests/core/deposit/test_gdml_import.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    fake = module.importer.__wrapped__(monkeypatch)
    seen = []
    fake.parser.Read.side_effect = lambda path, validate: seen.append(
        Path(path).read_bytes()
    )

    def construct(*args, **kwargs):
        if visual:
            assert args[2] == setup
            assert kwargs["output"] is None
        detector = fake.construct(board, setup={"gdml": setup["gdml"]})
        assert Path(detector.gdml_path) == board
        return True

    monkeypatch.setattr(deposit, "output", lambda *args: "unused")
    monkeypatch.setattr(deposit, "write_simulated_deposits", construct)
    monkeypatch.setattr(deposit, "view_geometry", construct)
    options = {
        "det_name": "HPK-Si-PiN",
        "_files": {
            "g4setup": setup,
            "source": {},
            "device": json.loads((project / "device.json").read_text()),
        },
        "require": "any",
        "events_per_job": 1,
        "generated_per_job": None,
        "generated_limit": 10,
        "fano": False,
        "seed": 1,
        "plots": 0,
    }
    with project_root_context(project), component_directory(project / "signal"):
        if visual:
            assert main(["deposit", "--draw", str(project / "signal"), "--driver", "TSG_QT_GLES"]) == 0
            assert not (project / "signal/nodes/deposit_vis").exists()
        else:
            deposit.deposits(options)
        assert seen == [board.read_bytes()]
        print(
            f"stage visual={visual} kind={kind} path={board} node={node} digest={nodes.file_digest(board)}"
        )
        board.write_bytes(_GDML.replace(b"G4_Si", b"G4_AIR"))
        with pytest.raises(ValueError):
            deposit.deposits(options)
        board.unlink()
        with pytest.raises(FileNotFoundError):
            deposit.deposits(options)
        assert len(seen) == 1


def _two_slot_plan(project: Path, setup: dict) -> tuple[str, dict]:
    """The deposit node of the timeres run of `setup`, and the settings of
    the field of each slot, which name its node."""
    (project / "components/g4setup/two_gdml.py").write_text(f"G4SETUP = {setup!r}\n")
    stamp = Mock(wraps=workflow._stamp)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(workflow, "_stamp", stamp)
        assert main(["timeres", str(project), "--seed", "1", "--dry-run"]) == 0
    flow, record = stamp.call_args.args[:2]
    fields = {}
    for name in ("field.ref", "field.dut"):
        reads = record["slices"][name]
        seen = chain._of(
            {**reads["options"], "_files": reads["files"]}, name.split(".")[1]
        )
        fields[name] = (
            seen["_files"]["device"],
            seen.get("field.mode"),
            seen.get("voltage"),
        )
    return workflow.job_nodes(flow, record, 0)["deposit"][1], fields


def test_two_slots_with_gdml_have_a_deposit_node_of_their_geometry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)
    monkeypatch.delenv("RASER_COMPONENT_PATH", raising=False)
    project = tmp_path / "HPK-Si-PiN"
    shutil.copytree(
        _ROOT / "src/raser/templates/HPK-Si-PiN/timeres", project / "timeres"
    )
    shutil.copyfile(
        _ROOT / "src/raser/components/device/HPK-Si-PiN.json", project / "device.json"
    )
    board = project / "components/g4setup/pcb_readout.gdml"
    board.parent.mkdir(parents=True)
    board.write_bytes(_GDML)
    config = project / "timeres/config.json"
    settings = json.loads(config.read_text())
    settings["deposit"]["g4setup"] = "two_gdml"
    config.write_text(json.dumps(settings))
    setup = {
        "geant4_model": "gdml_import",
        "objects": {
            "Al": {"shape": "box", "size": [5000, 5000, 10], "material": "G4_Al"}
        },
        "source": {"name": "decay/Sr90"},
        "world_half_size_um": 200000,
        "along_beam": [
            "source",
            {"gap": 2000},
            "Al",
            {"gap": 0},
            {"slot": "ref"},
            {"gap": 3000},
            {
                "slot": "dut",
                "offset": [100, 0],
                "facing": "downstream",
                "rotation_y": 15,
            },
        ],
        "gdml": {
            "file": "pcb_readout.gdml",
            "top_volume": "World_Wrapper",
            "auto_center": False,
            "position_um": [0, 0, 1000],
        },
    }
    node, fields = _two_slot_plan(project, setup)
    assert _two_slot_plan(project, setup) == (node, fields)
    changes = {
        "gap": lambda s: s["along_beam"].__setitem__(5, {"gap": 4000}),
        "rotation_y": lambda s: s["along_beam"][6].__setitem__("rotation_y", 20),
        "position_um": lambda s: s["gdml"].__setitem__("position_um", [0, 0, 2000]),
    }
    seen = {node}
    for change in changes.values():
        changed = json.loads(json.dumps(setup))
        change(changed)
        other, other_fields = _two_slot_plan(project, changed)
        assert other_fields == fields
        seen.add(other)
    board.write_bytes(_GDML.replace(b"G4_Si", b"G4_AIR"))
    other, other_fields = _two_slot_plan(project, setup)
    assert other_fields == fields
    seen.add(other)
    assert len(seen) == 1 + len(changes) + 1


def test_preview_follows_the_board_and_rechecks_it_before_rendering(
    project: Path, board: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = project / "signal"
    argv = ["deposit", "--draw", str(root)]

    def render(*args, output):
        assert args[2]["gdml"]["sha256"] == nodes.file_digest(board)
        Path(output + ".png").write_bytes(b"image")

    viewer = Mock(side_effect=render)
    monkeypatch.setattr(deposit, "view_geometry", viewer)
    for material in (b"G4_Si", b"G4_AIR"):
        board.write_bytes(_GDML.replace(b"G4_Si", material))
        assert main(argv) == 0
    records = list((root / "nodes/deposit_vis").glob("*/node.json"))
    assert len(records) == viewer.call_count == 2
    assert {nodes.read(path.parent)["inputs"]["components"]["g4setup"]["gdml"]["sha256"] for path in records} == {
        call.args[2]["gdml"]["sha256"] for call in viewer.call_args_list
    }

    detectors = deposit.detectors

    def change_after_snapshot(*args, **kwargs):
        board.write_bytes(_GDML)
        return detectors(*args, **kwargs)

    monkeypatch.setattr(deposit, "detectors", change_after_snapshot)
    for extra in ([], ["--driver", "TSG_QT_GLES"]):
        board.write_bytes(_GDML.replace(b"G4_Si", b"G4_AIR"))
        with pytest.raises(ValueError, match="GDML SHA-256 mismatch"):
            main([*argv, "--seed", "2", *extra])
    assert viewer.call_count == 2
    assert not list(root.rglob("*.part"))

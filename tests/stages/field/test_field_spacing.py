"""Single-device mesh selection, including the inputs of downstream jobs."""

import copy
import json
from pathlib import Path

import pytest

from raser.cli.raser import main
from raser.core.device.build_device import device_json
from raser.lifecycle import nodes, workflow
from raser.stages import field

DEVICE = "NJU-PiN"


@pytest.fixture
def project(monkeypatch):
    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)
    root = Path(DEVICE)
    folder = root / "components/mesh"
    folder.mkdir(parents=True)
    lines = device_json(DEVICE)["mesh"]["1D_mesh"]["mesh_line"]
    for name, scale in (("coarse", 1), ("alias", 1), ("fine", 2)):
        ps = {line["tag"]: line["ps"] / scale for line in lines}
        (folder / f"{name}.json").write_text(json.dumps({"ps": ps}))
    return root


@pytest.fixture
def plan(project, signal_config, monkeypatch):
    stamp = workflow._stamp
    observed = {}

    def observe(flow, record, options, files, **kwargs):
        stamp(flow, record, options, files, **kwargs)
        if record["view"] is not None:
            observed[record["view"]] = (record, workflow.job_nodes(flow, record, 0))

    monkeypatch.setattr(workflow, "_stamp", observe)

    def run(**settings):
        observed.clear()
        signal_config(project / "signal", DEVICE, **settings)
        assert main(["signal", DEVICE, "--seed", "1", "--dry-run"]) == 0
        return observed.copy()

    return run


def test_fixed_null_keeps_every_slice_and_seed(plan):
    omitted, jobs = plan()["default"]
    explicit, same = plan(**{"field.mesh": None})["default"]
    assert explicit["slices"] == omitted["slices"]
    assert jobs == same
    for inputs, _ in jobs.values():
        assert "field.mesh" not in inputs["settings"]
        assert "mesh" not in inputs["components"]


def test_mesh_axis_changes_only_field_spacings_and_downstream_jobs(plan):
    points = plan(scan={"field.mesh": [None, "fine"]})
    assert set(points) == {"mesh_None", "mesh_fine"}
    device = device_json(DEVICE)
    expected = copy.deepcopy(device)
    for line in expected["mesh"]["1D_mesh"]["mesh_line"]:
        line["ps"] /= 2
    for view, selector in (("mesh_None", None), ("mesh_fine", "fine")):
        record, jobs = points[view]
        chosen = field._selected_device(record["options"], record["files"])
        assert chosen == (device if selector is None else expected)
        assert record["files"]["device"] == device
        assert jobs["deposit"][0]["components"]["device"] == device
        assert "mesh" not in jobs["deposit"][0]["components"]
        assert record["slices"]["deposit"]["axes"] == {}
        axis = {"field.mesh": selector}
        assert record["slices"]["field"]["axes"] == axis
        assert record["slices"]["current"]["axes"] == axis
        assert jobs["current"][0]["seed"] == nodes.slice_seed(1, 0, "current", axis)
    first, second = points["mesh_None"][1], points["mesh_fine"][1]
    assert first["deposit"] == second["deposit"]
    assert first["current"][0]["seed"] != second["current"][0]["seed"]


def test_reference_strings_distinguish_current_but_share_the_device(plan):
    current = set()
    shared = []
    for name in ("coarse", "alias", "../components/mesh/coarse.json"):
        record, jobs = plan(**{"field.mesh": name})["default"]
        device = field._selected_device(record["options"], record["files"])
        assert device == device_json(DEVICE)
        inputs, node = jobs["current"]
        assert inputs["settings"].pop("field.mesh") == name
        current.add(node)
        shared.append((jobs["deposit"], inputs))
    assert len(current) == 3
    assert shared[0] == shared[1] == shared[2]
    scan = plan(scan={"field.mesh": ["coarse", "alias"]})
    original, alias = scan["mesh_coarse"][1], scan["mesh_alias"][1]
    assert original["deposit"] == alias["deposit"]
    assert original["current"][0]["seed"] != alias["current"][0]["seed"]


def test_standalone_scan_and_reuse_publish_the_same_views(
    project, write_config, monkeypatch
):
    root = project / "field"
    config = {
        "workflow": "field",
        "device": DEVICE,
        "field": {"mode": "full", "mesh": [None, "fine"]},
    }
    write_config(root, config)
    original = (root / "config.json").read_bytes()

    # Stop at the solver boundary. Exercise the actual field planner and view writer.
    def start(flow, kwargs, folder, left, alone):
        record = json.loads((folder / "run.json").read_text())
        options = workflow.flat(flow, record["options"], "field")
        device = record["files"]["device"]
        settings = field._settings(options, device)
        node = root.resolve() / "nodes" / nodes.node_of(device)
        node.mkdir(parents=True)
        field._view(settings, device, node, options)

    monkeypatch.setattr(workflow, "_start", start)
    assert main(["field", DEVICE]) == 0
    assert (root / "config.json").read_bytes() == original
    table = json.loads((root / "points.json").read_text())
    mesh = json.loads((project / "components/mesh/fine.json").read_text())
    name = f"mesh_{nodes.node_of(mesh)}_voltage_-500"
    assert set(table) == {"voltage_-500", name}
    assert table[name]["values"]["mesh_id"] == nodes.node_of(mesh)
    assert table[name]["node"] != table["voltage_-500"]["node"]
    for view, row in table.items():
        assert (root / "points" / view).samefile(root / "nodes" / row["node"])
    reused = root / "nodes" / table[name]["node"]
    (root / "points" / name).unlink()
    monkeypatch.setattr(field, "_note_code_differs", lambda *args, **kwargs: None)
    monkeypatch.setenv("RASER_PROJECT_PATH", str(project.resolve()))
    field.view(
        {"mode": "full", "field.mesh": "fine"},
        {"device": device_json(DEVICE), "mesh": mesh},
        folder=reused.resolve(),
    )
    assert (root / "points" / name).samefile(reused)
    assert json.loads((root / "points.json").read_text()) == table


@pytest.mark.parametrize(
    "device",
    [
        "ATLAS18LS",
        "3d_column_series",
        "SCIPP-DJ-LGAD-3x3-pixel",
        "3D-LGAD",
        "pCT_calorimeter",
    ],
)
def test_unsupported_devices_fail_before_a_solve(project, device, write_config):
    name = str((project / "components/mesh/fine.json").resolve())
    write_config(
        Path(device) / "field",
        {
            "workflow": "field",
            "device": device,
            "field": {"mode": "full", "mesh": name},
        },
    )
    with pytest.raises(ValueError, match="direct_edep|field.mesh requires a 1D"):
        main(["field", device, "--dry-run"])


@pytest.mark.parametrize(
    "bad", [0, -1, True, "1e-6", None, float("nan"), float("inf"), 10**400]
)
def test_invalid_spacing_is_rejected(project, bad, plan):
    path = project / "components/mesh/fine.json"
    mesh = json.loads(path.read_text())
    mesh["ps"]["top"] = bad
    path.write_text(json.dumps(mesh))
    with pytest.raises(ValueError, match="positive finite ps"):
        plan(**{"field.mesh": "fine"})


@pytest.mark.parametrize("error", ["missing", "extra", "geometry", "list", "not-table"])
def test_table_must_match_the_device_exactly(project, error, plan):
    path = project / "components/mesh/fine.json"
    mesh = json.loads(path.read_text())
    if error == "missing":
        del mesh["ps"]["bot"]
    elif error == "extra":
        mesh["ps"]["unused"] = 1e-5
    elif error == "geometry":
        mesh["mesh_line"] = device_json(DEVICE)["mesh"]["1D_mesh"]["mesh_line"]
    elif error == "list":
        mesh = [mesh]
    else:
        mesh = {"ps": 1e-6}
    path.write_text(json.dumps(mesh))
    with pytest.raises(ValueError, match=r"field\.mesh"):
        plan(scan={"field.mesh": [None, "fine"]})

from __future__ import annotations

import hashlib
import json
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from raser.lifecycle import nodes
from raser.lifecycle import workflow
from raser.lifecycle.slices import Shared
from raser.lifecycle.workflow import execute
from raser.stages import chain
from raser.supports.paths import project_root_context
from raser_app.cflm import Cflm
from raser_app.cflm import WORKFLOW as CFLM
from raser_bench.signal import WORKFLOW as SIGNAL
from raser_bench.tct import WORKFLOW as TCT


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_afe(root: Path) -> dict[str, Path]:
    afe = root / "components" / "afe"
    afe.mkdir(parents=True, exist_ok=True)
    files = {
        "amp1": afe / "amp1.cir",
        "amp2": afe / "amp2.cir",
        "load": afe / "load.cir",
    }
    files["amp1"].write_text(
        ".subckt amp1 in out\nR1 in out 100\n.ends amp1\n", encoding="utf-8"
    )
    files["amp2"].write_text(
        ".subckt amp2 in out\nRin in 0 50\nE1 out 0 in 0 -2\n.ends amp2\n",
        encoding="utf-8",
    )
    files["load"].write_text(
        ".subckt load in\nR1 in 0 50\n.ends load\n", encoding="utf-8"
    )
    return files


def _write_cable(root: Path, name: str = "BeldenX") -> Path:
    afe = root / "components" / "afe"
    afe.mkdir(parents=True, exist_ok=True)
    path = afe / f"{name}.json"
    path.write_text(
        json.dumps(
            {
                "impedance_ohm": 50,
                "velocity_factor": 0.66,
                "attenuation_db_per_m": {"100": 0.177, "1000": 0.748},
                "source": "test data sheet",
            }
        ),
        encoding="utf-8",
    )
    return path


def _setup_signal_workflow(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    signal_config,
    amplifier: str,
    settings: dict | None = None,
) -> tuple[Any, Path, list[str]]:
    project = tmp_path / "dev"
    project.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("RASER_PROJECT_PATH", str(project))
    monkeypatch.delenv("RASER_COMPONENT_PATH", raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(workflow, "_commit", lambda: "abc")
    monkeypatch.setattr(
        workflow,
        "device_json",
        lambda name: {"det_name": name, "bias": {"electrode": "top", "voltage": 200.0}},
    )
    monkeypatch.setattr("raser.supports.seeding.seed_generators", lambda seed: None)
    monkeypatch.setattr(
        workflow,
        "_own_process",
        lambda flow, kwargs, words: workflow._run_job(
            flow,
            {
                **kwargs,
                "job_dir": words[-1],
                "generation": words[words.index("--generation") + 1],
            },
        ),
    )

    field_node = tmp_path / "fields" / "field" / "nodes" / "aaaaaaaaaaaa"
    field_node.mkdir(parents=True, exist_ok=True)
    shared = Shared(
        ready=lambda options, files: field_node,
        start=lambda kwargs, options, files: None,
        stamp=lambda options, files: "field-stamp-1",
    )
    ran: list[str] = []
    pieces = tuple(
        replace(
            piece,
            run=lambda options, name=piece.name: ran.append(name),
            shared=shared if piece.shared else None,
        )
        for piece in chain.SLICES
    )
    flow = replace(SIGNAL, slices=pieces, analysis=None)
    exp_root = project / "signal"
    signal_config(
        exp_root, "dev", **{"readout.amplifier": amplifier, **(settings or {})}
    )
    return flow, exp_root, ran


def _readout_node(flow: Any, exp_root: Path) -> tuple[str, dict[str, Any]]:
    record = json.loads(
        (exp_root / "runs" / "default" / "seed_1" / "run.json").read_text(
            encoding="utf-8"
        )
    )
    node_id = workflow.job_nodes(flow, record, 0)["readout"][1]
    node_json = nodes.read(nodes.node_dir(exp_root, "readout", node_id))
    return node_id, node_json


def _run_signal(flow: Any) -> None:
    execute(
        flow,
        {
            "det_name": "dev",
            "jobs": None,
            "batch": False,
            "mem": 1,
            "seed": 1,
            "dry_run": False,
            "_entry_command_prefix": ("signal",),
        },
    )


@pytest.mark.parametrize(
    ("name", "first", "second"),
    [("small_signal", False, True), ("amplifier_temperature_K", 300.15, 243.15)],
)
def test_optional_setting_only_invalidates_readout_and_below(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, signal_config, name, first, second
) -> None:
    key = f"readout.{name}"
    for wf in (SIGNAL, TCT, CFLM):
        assert key in wf.keys and key in wf.optional
        for piece in wf.slices:
            assert (key in piece.keys) == (piece.name.split(".")[0] == "readout")
    flow, exp_root, ran = _setup_signal_workflow(
        tmp_path, monkeypatch, signal_config, "Termination50"
    )
    path = exp_root / "config.json"
    cfg = json.loads(path.read_text())
    _run_signal(flow)
    original, record = _readout_node(flow, exp_root)
    assert key not in record["inputs"]["settings"]
    modes: dict[float, str] = {}
    for mode in (first, second, first, second):
        cfg["readout"][name] = mode
        path.write_text(json.dumps(cfg))
        ran.clear()
        _run_signal(flow)
        node, record = _readout_node(flow, exp_root)
        value = record["inputs"]["settings"][key]
        assert type(value) is type(mode) and value == mode
        if mode in modes:
            assert not ran and node == modes[mode]
        else:
            assert ran == ["readout", "digitizer", "trigger", "reconstruction"]
            modes[mode] = node
    assert len({original, *modes.values()}) == 3


def test_single_stage_cir_content_change_invalidates_and_revert_reuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, signal_config
) -> None:
    files = _write_afe(tmp_path / "dev")
    flow, exp_root, ran = _setup_signal_workflow(
        tmp_path, monkeypatch, signal_config, "load"
    )

    _run_signal(flow)
    assert ran == [
        "deposit",
        "field",
        "current",
        "readout",
        "digitizer",
        "trigger",
        "reconstruction",
    ]
    node_orig, nj_orig = _readout_node(flow, exp_root)
    assert nj_orig["inputs"]["components"]["afe"]["sha256"] == {
        "load": _sha256(files["load"])
    }

    # Unchanged .cir reuses every node deterministically.
    ran.clear()
    _run_signal(flow)
    assert ran == []
    node_same, _ = _readout_node(flow, exp_root)
    assert node_same == node_orig

    # Editing element value in same-name .cir invalidates readout and downstream, keeping deposit/current.
    ran.clear()
    orig_text = files["load"].read_text(encoding="utf-8")
    files["load"].write_text(
        orig_text.replace("R1 in 0 50", "R1 in 0 75"), encoding="utf-8"
    )
    _run_signal(flow)
    assert ran == ["readout", "digitizer", "trigger", "reconstruction"]
    node_edited, nj_edited = _readout_node(flow, exp_root)
    assert node_edited != node_orig
    assert nj_edited["inputs"]["components"]["afe"]["sha256"] == {
        "load": _sha256(files["load"])
    }
    assert (
        nj_edited["inputs"]["components"]["afe"]["load"]["elements"]["R1"]["ohm"] == 75
    )

    # Editing comment/whitespace alone also changes sha256 and produces a new node.
    ran.clear()
    files["load"].write_text(
        files["load"].read_text(encoding="utf-8") + "* comment edit\n",
        encoding="utf-8",
    )
    _run_signal(flow)
    assert ran == ["readout", "digitizer", "trigger", "reconstruction"]
    node_comment, _ = _readout_node(flow, exp_root)
    assert node_comment not in (node_orig, node_edited)

    # Reverting .cir back to original content reuses the original node without rerunning.
    ran.clear()
    files["load"].write_text(orig_text, encoding="utf-8")
    _run_signal(flow)
    assert ran == []
    node_reverted, _ = _readout_node(flow, exp_root)
    assert node_reverted == node_orig


def test_cascaded_and_repeated_cir_stages_each_enter_readout_fingerprint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, signal_config
) -> None:
    files = _write_afe(tmp_path / "dev")
    flow, exp_root, ran = _setup_signal_workflow(
        tmp_path, monkeypatch, signal_config, "amp1+amp2+amp2+load"
    )

    _run_signal(flow)
    node_1, nj_1 = _readout_node(flow, exp_root)
    afe_1 = nj_1["inputs"]["components"]["afe"]
    assert list(afe_1["stages"]) == ["amp1", "amp2", "amp2_2"]
    assert afe_1["sha256"] == {
        "amp1": _sha256(files["amp1"]),
        "amp2": _sha256(files["amp2"]),
        "load": _sha256(files["load"]),
    }

    # Edit first stage.
    ran.clear()
    files["amp1"].write_text(
        ".subckt amp1 in out\nR1 in out 200\n.ends amp1\n", encoding="utf-8"
    )
    _run_signal(flow)
    assert ran == ["readout", "digitizer", "trigger", "reconstruction"]
    node_2, _ = _readout_node(flow, exp_root)
    assert node_2 != node_1

    # Edit repeated second stage.
    ran.clear()
    files["amp2"].write_text(
        ".subckt amp2 in out\nRin in 0 50\nE1 out 0 in 0 -5\n.ends amp2\n",
        encoding="utf-8",
    )
    _run_signal(flow)
    assert ran == ["readout", "digitizer", "trigger", "reconstruction"]
    node_3, _ = _readout_node(flow, exp_root)
    assert node_3 not in (node_1, node_2)

    # Edit final load.
    ran.clear()
    files["load"].write_text(
        ".subckt load in\nR1 in 0 100\n.ends load\n", encoding="utf-8"
    )
    _run_signal(flow)
    assert ran == ["readout", "digitizer", "trigger", "reconstruction"]
    node_4, _ = _readout_node(flow, exp_root)
    assert node_4 not in (node_1, node_2, node_3)


def test_component_path_override_changes_node_only_when_content_differs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, signal_config
) -> None:
    files = _write_afe(tmp_path / "dev")
    flow, exp_root, ran = _setup_signal_workflow(
        tmp_path, monkeypatch, signal_config, "amp1+load"
    )
    _run_signal(flow)
    node_project, _ = _readout_node(flow, exp_root)

    # Move amp1.cir out of project into a custom RASER_COMPONENT_PATH with identical content:
    # path must not enter fingerprint, so the same node is reused.
    ext = tmp_path / "custom_components"
    (ext / "afe").mkdir(parents=True)
    (ext / "afe" / "amp1.cir").write_text(
        files["amp1"].read_text(encoding="utf-8"), encoding="utf-8"
    )
    files["amp1"].unlink()
    monkeypatch.setenv("RASER_COMPONENT_PATH", str(ext))

    ran.clear()
    _run_signal(flow)
    assert ran == []
    node_identical_ext, _ = _readout_node(flow, exp_root)
    assert node_identical_ext == node_project

    # Modify the external RASER_COMPONENT_PATH .cir file: readout invalidates.
    (ext / "afe" / "amp1.cir").write_text(
        ".subckt amp1 in out\nR1 in out 333\n.ends amp1\n", encoding="utf-8"
    )
    ran.clear()
    _run_signal(flow)
    assert ran == ["readout", "digitizer", "trigger", "reconstruction"]
    node_changed_ext, _ = _readout_node(flow, exp_root)
    assert node_changed_ext != node_project


def test_tct_and_cflm_also_register_afe_reader() -> None:
    for wf in (TCT, CFLM):
        assert wf.components["afe"] == "readout.amplifier"
        assert "afe" in wf.readers
        assert wf.components["cable"] == "readout.cable"
        assert "cable" in wf.readers


def test_waveforms_uses_recorded_afe_snapshot_when_present(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raser.core.current.currents import EventCurrents
    from raser.core.current.currents import append_currents
    from raser.core.device.build_device import device_file
    from raser.stages import readout
    import numpy as np

    append_currents(
        tmp_path / "current.h5",
        ["top"],
        1e-11,
        EventCurrents(0, 0.0, np.zeros((1, 4)), np.zeros(1), 0.0),
    )
    device = json.loads(device_file("HPK-Si-PiN").read_text(encoding="utf-8"))
    afe_snapshot: dict[str, Any] = {
        "name": "load",
        "sha256": {"load": "0" * 64},
        "stages": {},
        "load": {
            "ports": {"in": "in"},
            "elements": {"R1": {"between": ["in", "0"], "ohm": 50.0}},
        },
    }
    monkeypatch.setattr(readout, "folder_of", lambda kwargs: tmp_path)
    monkeypatch.setattr(readout, "field_circuit", lambda *_: (None, None, None))
    monkeypatch.setattr(
        readout,
        "named_chain",
        lambda name: (_ for _ in ()).throw(
            AssertionError("should not read disk when _files['afe'] is present")
        ),
    )
    seen: list[dict[str, Any]] = []
    monkeypatch.setattr(readout, "post_window", lambda chain_arg, *_: 1e-8)
    monkeypatch.setattr(readout, "pulse_edges", lambda *_: ["falling"])
    monkeypatch.setattr(
        readout,
        "write_waveforms",
        lambda _in, _out, chain_arg, *args, **kwargs: seen.append(chain_arg),
    )
    monkeypatch.setattr(
        readout, "_draw_runtime_circuit_plots", lambda *args, **kwargs: None
    )

    readout.waveforms(
        {
            "det_name": "HPK-Si-PiN",
            "_files": {"device": device, "afe": afe_snapshot},
            "_node_paths": {"current": str(tmp_path), "readout": str(tmp_path)},
            "amplifier": "load",
            "pre_window_ns": 0.0,
            "max_post_window_ns": 100.0,
        }
    )

    assert "dtemp" not in afe_snapshot["load"]["elements"]["R1"]
    expected = {"stages": afe_snapshot["stages"], "load": afe_snapshot["load"]}
    assert seen == [readout.chain_at(expected, device["temperature"])]


def test_cable_json_content_change_invalidates_and_revert_reuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, signal_config
) -> None:
    _write_afe(tmp_path / "dev")
    cable = _write_cable(tmp_path / "dev")
    flow, exp_root, ran = _setup_signal_workflow(
        tmp_path,
        monkeypatch,
        signal_config,
        "load",
        settings={"readout.cable": {"name": "BeldenX", "length_m": {"top": 1.5}}},
    )

    _run_signal(flow)
    assert ran == [
        "deposit",
        "field",
        "current",
        "readout",
        "digitizer",
        "trigger",
        "reconstruction",
    ]
    node_orig, nj_orig = _readout_node(flow, exp_root)
    cable_orig = nj_orig["inputs"]["components"]["cable"]
    assert cable_orig["name"] == "BeldenX"
    assert cable_orig["sha256"] == _sha256(cable)
    assert cable_orig["velocity_factor"] == 0.66
    assert cable_orig["attenuation_db_per_m"] == {"100": 0.177, "1000": 0.748}

    # Unchanged JSON reuses every node deterministically.
    ran.clear()
    _run_signal(flow)
    assert ran == []
    node_same, _ = _readout_node(flow, exp_root)
    assert node_same == node_orig

    # Editing a value in the same-name JSON invalidates readout and downstream,
    # keeping deposit/current.
    ran.clear()
    orig_text = cable.read_text(encoding="utf-8")
    cable.write_text(
        orig_text.replace('"velocity_factor": 0.66', '"velocity_factor": 0.70'),
        encoding="utf-8",
    )
    _run_signal(flow)
    assert ran == ["readout", "digitizer", "trigger", "reconstruction"]
    node_edited, nj_edited = _readout_node(flow, exp_root)
    assert node_edited != node_orig
    cable_edited = nj_edited["inputs"]["components"]["cable"]
    assert cable_edited["sha256"] == _sha256(cable)
    assert cable_edited["velocity_factor"] == 0.70

    # Reverting the JSON back to its original content reuses the original node.
    ran.clear()
    cable.write_text(orig_text, encoding="utf-8")
    _run_signal(flow)
    assert ran == []
    node_reverted, _ = _readout_node(flow, exp_root)
    assert node_reverted == node_orig


def test_run_without_cable_has_no_cable_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, signal_config
) -> None:
    _write_afe(tmp_path / "dev")
    # The cable JSON is there, but readout.cable stays null: it must not enter
    # the node inputs.
    _write_cable(tmp_path / "dev")
    flow, exp_root, ran = _setup_signal_workflow(
        tmp_path, monkeypatch, signal_config, "load"
    )

    _run_signal(flow)
    assert ran == [
        "deposit",
        "field",
        "current",
        "readout",
        "digitizer",
        "trigger",
        "reconstruction",
    ]
    _, node_json = _readout_node(flow, exp_root)
    assert "cable" not in node_json["inputs"]["components"]


def test_signal_tct_and_cflm_override_and_scan_amplifier_elements(
    tmp_path: Path,
) -> None:
    from raser.lifecycle import workflow
    from raser_bench.signal import WORKFLOW as SIGNAL

    repo_root = Path(__file__).resolve().parents[2]
    cases = [
        (
            SIGNAL,
            repo_root / "src/raser/templates/HPK-Si-PiN/signal/config.json",
            "HPK-Si-PiN",
            (),
        ),
        (TCT, repo_root / "src/raser/templates/NJU-PiN/tct/config.json", "NJU-PiN", ()),
        (
            CFLM,
            repo_root / "src/raser/templates/cflm/config.json",
            "NJU-PiN",
            Cflm.components,
        ),
    ]
    for wf, cfg_path, det_name, extra_components in cases:
        assert wf.slots["readout.amplifier"] == "afe"
        assert "afe" in wf.accessors
        base = json.loads(cfg_path.read_text(encoding="utf-8"))
        exp = tmp_path / wf.name
        exp.mkdir()
        context = (
            project_root_context(exp, extra_components)
            if extra_components
            else nullcontext()
        )
        with context:
            # 1. Object override on stage + load (by load stem and by "load")
            cfg = json.loads(json.dumps(base))
            cfg["readout"]["amplifier"] = {
                "name": "ChargeSensitiveCremat+Termination50",
                "ChargeSensitiveCremat": {"Cf": 2e-12},
                "Termination50": {"R1": 75.0},
            }
            (exp / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
            loaded = workflow.read_config(wf, exp)
            _, points, asked = workflow._points(wf, {"det_name": det_name}, loaded, {})
            afe = points[asked[0]][1]["afe"]
            assert afe["stages"]["ChargeSensitiveCremat"]["elements"]["Cf"][
                "farad"
            ] == pytest.approx(2e-12)
            assert afe["load"]["elements"]["R1"]["ohm"] == pytest.approx(75.0)
            roundtrip = workflow.written_config(wf, loaded)
            assert roundtrip["readout"]["amplifier"] == cfg["readout"]["amplifier"]

            # 2. Object scan over an element inside a stage
            cfg_scan = json.loads(json.dumps(base))
            cfg_scan["readout"]["amplifier"] = {
                "name": "ChargeSensitiveCremat+Termination50",
                "ChargeSensitiveCremat": {"Cf": [1.4e-12, 2e-12]},
            }
            (exp / "config.json").write_text(json.dumps(cfg_scan), encoding="utf-8")
            loaded_scan = workflow.read_config(wf, exp)
            _, pts_scan, asked_scan = workflow._points(
                wf, {"det_name": det_name}, loaded_scan, {}
            )
            assert asked_scan == [
                "ChargeSensitiveCremat.Cf_1.4e-12",
                "ChargeSensitiveCremat.Cf_2e-12",
            ]
            assert [
                pts_scan[name][1]["afe"]["stages"]["ChargeSensitiveCremat"]["elements"][
                    "Cf"
                ]["farad"]
                for name in asked_scan
            ] == [pytest.approx(1.4e-12), pytest.approx(2e-12)]

            # 3. Repeated stage suffix Gali52_2 + load alias "load" + null keeps file default
            cfg_rep = json.loads(json.dumps(base))
            cfg_rep["readout"]["amplifier"] = {
                "name": "SantaCruz+Gali52+Gali52+Termination50",
                "Gali52_2": {"E1": -12.0},
                "load": {"R1": None},
            }
            (exp / "config.json").write_text(json.dumps(cfg_rep), encoding="utf-8")
            loaded_rep = workflow.read_config(wf, exp)
            _, pts_rep, asked_rep = workflow._points(
                wf, {"det_name": det_name}, loaded_rep, {}
            )
            opts_rep, files_rep = pts_rep[asked_rep[0]][:2]
            assert files_rep["afe"]["stages"]["Gali52"]["elements"]["E1"][
                "gain"
            ] == pytest.approx(-27.17)
            assert files_rep["afe"]["stages"]["Gali52_2"]["elements"]["E1"][
                "gain"
            ] == pytest.approx(-12.0)
            assert files_rep["afe"]["load"]["elements"]["R1"]["ohm"] == pytest.approx(
                50.0
            )
            assert opts_rep["readout.amplifier.load.R1"] == pytest.approx(50.0)

            # 4. Replacing readout.amplifier via given drops old config element overrides
            cfg_old = json.loads(json.dumps(base))
            cfg_old["readout"]["amplifier"] = {
                "name": "ChargeSensitiveCremat+Termination50",
                "ChargeSensitiveCremat": {"Cf": 2e-12},
            }
            (exp / "config.json").write_text(json.dumps(cfg_old), encoding="utf-8")
            loaded_old = workflow.read_config(wf, exp)
            _, pts_sw, asked_sw = workflow._points(
                wf,
                {"det_name": det_name},
                loaded_old,
                {"readout.amplifier": "BroadBandCividec+Termination50"},
            )
            assert (
                pts_sw[asked_sw[0]][1]["afe"]["name"]
                == "BroadBandCividec+Termination50"
            )


def test_amplifier_element_override_invalidates_readout_and_reuses_upstream(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, signal_config
) -> None:
    _write_afe(tmp_path / "dev")
    flow, exp_root, ran = _setup_signal_workflow(
        tmp_path, monkeypatch, signal_config, "amp1+load"
    )

    _run_signal(flow)
    assert ran == [
        "deposit",
        "field",
        "current",
        "readout",
        "digitizer",
        "trigger",
        "reconstruction",
    ]
    node_orig, nj_orig = _readout_node(flow, exp_root)
    assert nj_orig["inputs"]["components"]["afe"]["stages"]["amp1"]["elements"]["R1"][
        "ohm"
    ] == pytest.approx(100.0)

    # Override amp1.R1 via config.json object: only readout and downstream recompute.
    ran.clear()
    cfg = json.loads((exp_root / "config.json").read_text(encoding="utf-8"))
    cfg["readout"]["amplifier"] = {"name": "amp1+load", "amp1": {"R1": 250.0}}
    (exp_root / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    _run_signal(flow)
    assert ran == ["readout", "digitizer", "trigger", "reconstruction"]
    node_overridden, nj_overridden = _readout_node(flow, exp_root)
    assert node_overridden != node_orig
    assert nj_overridden["inputs"]["components"]["afe"]["stages"]["amp1"]["elements"][
        "R1"
    ]["ohm"] == pytest.approx(250.0)

    # Reverting to the plain amplifier chain reuses the original readout node.
    ran.clear()
    cfg["readout"]["amplifier"] = "amp1+load"
    (exp_root / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    _run_signal(flow)
    assert ran == []
    node_reverted, _ = _readout_node(flow, exp_root)
    assert node_reverted == node_orig

    # Re-applying the same element override reuses the overridden readout node.
    ran.clear()
    cfg["readout"]["amplifier"] = {"name": "amp1+load", "amp1": {"R1": 250.0}}
    (exp_root / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    _run_signal(flow)
    assert ran == []
    node_reused_override, _ = _readout_node(flow, exp_root)
    assert node_reused_override == node_overridden


def test_amplifier_element_override_rejects_invalid_inputs(tmp_path: Path) -> None:
    from raser.core.readout.circuit import set_afe_element_value
    from raser.lifecycle import workflow
    from raser_bench.signal import WORKFLOW as SIGNAL

    repo_root = Path(__file__).resolve().parents[2]
    base = json.loads(
        (repo_root / "src/raser/templates/HPK-Si-PiN/signal/config.json").read_text(
            encoding="utf-8"
        )
    )
    exp = tmp_path / "invalid"
    exp.mkdir()

    # Scanning chain names while also overriding elements inside the same object is refused.
    cfg_both = json.loads(json.dumps(base))
    cfg_both["readout"]["amplifier"] = {
        "name": [
            "ChargeSensitiveCremat+Termination50",
            "BroadBandCividec+Termination50",
        ],
        "ChargeSensitiveCremat": {"Cf": 2e-12},
    }
    (exp / "config.json").write_text(json.dumps(cfg_both), encoding="utf-8")
    with pytest.raises(ValueError, match="cannot scan component names"):
        workflow.read_config(SIGNAL, exp)

    # Bad stage, bad element, bad depth, and non-finite / bool values are refused.
    bad_cases: list[tuple[dict[str, Any], str]] = [
        ({"NoStage": {"Cf": 2e-12}}, "the chain has the stages"),
        ({"ChargeSensitiveCremat": {"NoElem": 2e-12}}, "has no element NoElem"),
        (
            {"ChargeSensitiveCremat": {"Cf": {"extra": 2e-12}}},
            "readout.amplifier.<stage>.<element>",
        ),
        ({"ChargeSensitiveCremat": {"Cf": True}}, "not a finite number"),
        ({"ChargeSensitiveCremat": {"Cf": "2p"}}, "not a finite number"),
    ]
    for override, pattern in bad_cases:
        cfg_bad = json.loads(json.dumps(base))
        cfg_bad["readout"]["amplifier"] = {
            "name": "ChargeSensitiveCremat+Termination50",
            **override,
        }
        (exp / "config.json").write_text(json.dumps(cfg_bad), encoding="utf-8")
        loaded = workflow.read_config(SIGNAL, exp)
        with pytest.raises(ValueError, match=pattern):
            workflow._points(SIGNAL, {"det_name": "HPK-Si-PiN"}, loaded, {})

    # Subcircuit model instance without a single numeric quantity is refused.
    afe_with_model = {
        "name": "amp+load",
        "stages": {
            "amp": {
                "ports": {"in": "in", "out": "out"},
                "elements": {"X1": {"model": "SUB", "nodes": ["in", "out"]}},
            }
        },
        "load": {
            "ports": {"in": "in"},
            "elements": {"R1": {"between": ["in", "0"], "ohm": 50.0}},
        },
    }
    with pytest.raises(ValueError, match="carries no single value to change"):
        set_afe_element_value(
            afe_with_model, ["amp", "X1"], 1.0, "readout.amplifier.amp.X1"
        )


def _setup_timeres_workflow(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    readout_cfg: dict[str, Any],
) -> tuple[Any, Path, list[str], dict[str, dict[str, Any]]]:
    from raser_bench.timeres import WORKFLOW as TIMERES

    project = tmp_path / "dut_proj"
    exp_root = project / "timeres"
    exp_root.mkdir(parents=True, exist_ok=True)
    _write_afe(project)
    _write_cable(project, "BeldenX")

    repo_root = Path(__file__).resolve().parents[2]
    base = json.loads(
        (repo_root / "src/raser/templates/HPK-Si-PiN/timeres/config.json").read_text(
            encoding="utf-8"
        )
    )
    # Use a 2-position non-prescreened trigger (require="ref") to test pure
    # per-position fingerprint isolation without timeres's dut->ref prescreen dependency.
    base["trigger"] = {
        "device": {
            "name": "coincidence",
            "require": "ref",
            "slope": {"ref": "falling", "dut": "falling"},
            "level_V": {"ref": -0.01, "dut": -0.01},
        },
        "mode": None,
        "source": None,
        "slope": None,
        "level_V": None,
        "channels": None,
    }
    base["readout"] = {
        "pre_window_ns": 15.0,
        "max_post_window_ns": 200.0,
        "sheet_resistance": None,
        "cable": None,
        **readout_cfg,
    }
    (exp_root / "config.json").write_text(json.dumps(base), encoding="utf-8")

    monkeypatch.setenv("RASER_PROJECT_PATH", str(project))
    monkeypatch.delenv("RASER_COMPONENT_PATH", raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(workflow, "_commit", lambda: "abc")
    monkeypatch.setattr(
        workflow,
        "device_json",
        lambda name: {
            "det_name": name,
            "bias": {"electrode": "top", "voltage": 200.0},
            "read_out_contact": [{"name": "top"}],
            "read_ele_num": 1,
        },
    )
    monkeypatch.setattr("raser.supports.seeding.seed_generators", lambda seed: None)
    monkeypatch.setattr(
        workflow,
        "_own_process",
        lambda flow, kwargs, words: workflow._run_job(
            flow,
            {
                **kwargs,
                "job_dir": words[-1],
                "generation": words[words.index("--generation") + 1],
            },
        ),
    )
    field_node = tmp_path / "fields" / "field" / "nodes" / "aaaaaaaaaaaa"
    field_node.mkdir(parents=True, exist_ok=True)
    shared = Shared(
        ready=lambda options, files: field_node,
        start=lambda kwargs, options, files: None,
        stamp=lambda options, files: "field-stamp-1",
    )
    ran: list[str] = []
    seen_kwargs: dict[str, dict[str, Any]] = {}

    def stub_pieces(pieces):
        out = []
        for piece in pieces:
            if piece.shared:
                out.append(replace(piece, run=lambda options: None, shared=shared))
            elif piece.name.startswith("readout."):
                pos = piece.name.split(".", 1)[1]

                def _run_readout(options, name=piece.name, pos=pos):
                    ran.append(name)
                    amp, afe, addr = chain.resolve_readout_amplifier(options, pos)
                    seen_kwargs[name] = {"amplifier": amp, "afe": afe, "address": addr}

                out.append(replace(piece, run=_run_readout))
            else:
                out.append(
                    replace(
                        piece,
                        run=lambda options, name=piece.name: ran.append(name),
                    )
                )
        return tuple(out)

    base_reslice = TIMERES.reslice

    def reslice(options):
        pieces = base_reslice(options) if base_reslice is not None else None
        return stub_pieces(TIMERES.slices if pieces is None else pieces)

    flow = replace(
        TIMERES,
        slices=stub_pieces(TIMERES.slices),
        reslice=reslice,
        analysis=None,
    )
    monkeypatch.setitem(workflow.WORKFLOWS, "timeres", flow)
    return flow, exp_root, ran, seen_kwargs


def _run_timeres(flow: Any, project: Path) -> None:
    from raser_bench.timeres import Timeres

    with project_root_context(project, Timeres.components):
        execute(
            flow,
            {
                "det_name": "dut_proj",
                "jobs": None,
                "batch": False,
                "mem": 1,
                "seed": 1,
                "dry_run": False,
                "_entry_command_prefix": ("timeres",),
            },
        )


def test_per_position_amplifier_isolation_inline_cable_and_omitting_common(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1) Legacy config (only common readout.amplifier) and explicit null per-position
    # produce byte-identical readout.ref and readout.dut node IDs.
    flow, exp_root, ran, seen = _setup_timeres_workflow(
        tmp_path, monkeypatch, {"amplifier": "amp1+load"}
    )
    _run_timeres(flow, exp_root.parent)
    rec_legacy = json.loads(
        (exp_root / "runs" / "default" / "seed_1" / "run.json").read_text(
            encoding="utf-8"
        )
    )
    legacy_nodes = workflow.job_nodes(
        workflow.of_run(flow, rec_legacy["options"]), rec_legacy, 0
    )
    ref_legacy_id = legacy_nodes["readout.ref"][1]
    dut_legacy_id = legacy_nodes["readout.dut"][1]
    ref_legacy_json = nodes.read(nodes.node_dir(exp_root, "readout", ref_legacy_id))
    assert "readout.ref.amplifier" not in ref_legacy_json["inputs"]["settings"]
    assert "afe__ref" not in ref_legacy_json["inputs"]["components"]
    assert seen["readout.ref"]["amplifier"] == "amp1+load"

    # Adding explicit null ref.amplifier keeps ref's fingerprint identical, while
    # setting dut.amplifier with an inline cable updates only readout.dut and its downstream.
    cfg = json.loads((exp_root / "config.json").read_text(encoding="utf-8"))
    cfg["readout"]["ref.amplifier"] = None
    cfg["readout"]["dut.amplifier"] = {
        "name": "amp1+cable+amp2+load",
        "cable": {"name": "BeldenX", "length_m": 1.0},
    }
    (exp_root / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    ran.clear()
    _run_timeres(flow, exp_root.parent)
    rec_mixed = json.loads(
        (exp_root / "runs" / "default" / "seed_1" / "run.json").read_text(
            encoding="utf-8"
        )
    )
    mixed_nodes = workflow.job_nodes(
        workflow.of_run(flow, rec_mixed["options"]), rec_mixed, 0
    )
    assert mixed_nodes["readout.ref"][1] == ref_legacy_id
    assert "readout.ref" not in ran
    assert "readout.dut" in ran
    dut_mixed_id = mixed_nodes["readout.dut"][1]
    assert dut_mixed_id != dut_legacy_id
    dut_mixed_json = nodes.read(nodes.node_dir(exp_root, "readout", dut_mixed_id))
    assert "readout.amplifier" not in dut_mixed_json["inputs"]["settings"]
    assert "afe" not in dut_mixed_json["inputs"]["components"]
    assert "afe__dut" in dut_mixed_json["inputs"]["components"]
    cable_stage = dut_mixed_json["inputs"]["components"]["afe__dut"]["stages"]["cable"]
    assert cable_stage["component"]["name"] == "BeldenX"
    assert len(cable_stage["component"]["sha256"]) == 64
    assert cable_stage["length_m"] == 1.0

    # Changing common readout.amplifier does NOT invalidate readout.dut (which uses dut.amplifier),
    # and omitting common readout.amplifier when both ref.amplifier and dut.amplifier are set succeeds.
    cfg["readout"].pop("amplifier")
    cfg["readout"]["ref.amplifier"] = "amp2+load"
    (exp_root / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    ran.clear()
    _run_timeres(flow, exp_root.parent)
    rec_both = json.loads(
        (exp_root / "runs" / "default" / "seed_1" / "run.json").read_text(
            encoding="utf-8"
        )
    )
    both_nodes = workflow.job_nodes(
        workflow.of_run(flow, rec_both["options"]), rec_both, 0
    )
    assert both_nodes["readout.dut"][1] == dut_mixed_id
    assert "readout.dut" not in ran
    assert "readout.ref" in ran
    assert seen["readout.ref"]["amplifier"] == "amp2+load"

    # Scanning dut.amplifier.cable.length_m reuses readout.ref in a single shared node
    # while branching readout.dut across cable lengths, and jobs_of_points finds all jobs.
    cfg["readout"]["dut.amplifier"] = {
        "name": "amp1+cable+amp2+load",
        "cable": {"name": "BeldenX", "length_m": [0.5, 1.0]},
    }
    (exp_root / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    ran.clear()
    _run_timeres(flow, exp_root.parent)
    assert ran.count("readout.ref") == 0
    assert ran.count("readout.dut") == 2
    from raser_bench.timeres import Timeres

    with project_root_context(exp_root.parent, Timeres.components):
        found = workflow.jobs_of_points(exp_root)
    assert len(found) == 2
    assert all(len(jobs) == 1 for _, _, jobs, _ in found)

    # Extending the scan to [0.5, 1.0, 2.0] reuses both existing readout.dut nodes and readout.ref.
    cfg["readout"]["dut.amplifier"]["cable"]["length_m"] = [0.5, 1.0, 2.0]
    (exp_root / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    ran.clear()
    _run_timeres(flow, exp_root.parent)
    assert ran.count("readout.ref") == 0
    assert ran.count("readout.dut") == 1

    # Scanning dut.amplifier component names keeps slice signatures consistent across jobs_of_points.
    cfg["readout"]["dut.amplifier"] = ["amp1+load", "amp2+load"]
    (exp_root / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    ran.clear()
    _run_timeres(flow, exp_root.parent)
    assert ran.count("readout.ref") == 0
    assert ran.count("readout.dut") == 2
    with project_root_context(exp_root.parent, Timeres.components):
        found_chains = workflow.jobs_of_points(exp_root)
    assert len(found_chains) == 2
    assert all(len(jobs) == 1 for _, _, jobs, _ in found_chains)


def test_per_position_amplifier_validation_errors_before_jobs_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Missing amplifier for dut reports position name 'dut' before any job runs.
    flow, exp_root, ran, _ = _setup_timeres_workflow(
        tmp_path / "missing", monkeypatch, {"ref.amplifier": "amp1+load"}
    )
    with pytest.raises(ValueError, match=r"readout\.dut\.amplifier is missing.*dut"):
        _run_timeres(flow, exp_root.parent)
    assert ran == []

    # Combining non-null terminal readout.cable with inline cable is refused before jobs start.
    flow2, exp_root2, ran2, _ = _setup_timeres_workflow(
        tmp_path / "conflict",
        monkeypatch,
        {
            "ref.amplifier": "amp1+load",
            "dut.amplifier": {
                "name": "amp1+cable+load",
                "cable": {"name": "BeldenX", "length_m": 1.0},
            },
            "cable": {"name": "BeldenX", "length_m": {"top": 1.0}},
        },
    )
    with pytest.raises(ValueError, match="Cannot combine terminal readout.cable"):
        _run_timeres(flow2, exp_root2.parent)
    assert ran2 == []

    # Inline cable missing length_m is refused before jobs start.
    flow3, exp_root3, ran3, _ = _setup_timeres_workflow(
        tmp_path / "nolength",
        monkeypatch,
        {
            "ref.amplifier": "amp1+load",
            "dut.amplifier": {
                "name": "amp1+cable+load",
                "cable": {"name": "BeldenX"},
            },
        },
    )
    with pytest.raises(
        ValueError, match=r"readout\.dut\.amplifier\.cable\.length_m is missing"
    ):
        _run_timeres(flow3, exp_root3.parent)
    assert ran3 == []


def test_readout_draw_supports_inline_cable_chain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raser.stages import readout as readout_stage

    exp = tmp_path / "exp"
    exp.mkdir()
    (exp / "config.json").write_text(
        json.dumps(
            {
                "workflow": "signal",
                "readout": {
                    "amplifier": {
                        "name": "Gali52+cable+Termination50",
                        "cable": {"name": "Belden8259", "length_m": 1.0},
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(readout_stage, "_commit", lambda: "abc")
    node_schem = readout_stage.draw(exp, None, {"draw": "schematic"})
    assert (node_schem / "plots" / "schematic.png").is_file()
    node_ir = readout_stage.draw(exp, None, {"draw": "impulse_response"})
    assert (node_ir / "plots" / "impulse_response.png").is_file()


def test_donor_duration_includes_inline_cable_delay() -> None:
    from raser.core.readout.circuit import named_chain
    from raser.stages.readout import donor_duration

    chain_10m = named_chain(
        {
            "name": "Gali52+cable+Termination50",
            "cable": {"name": "Belden8259", "length_m": 10.0},
        },
        outputs=["top"],
    )
    bare_dur, _ = donor_duration(5e-12, 15.0, 10e-9, None, ["top"], 2e-9)
    cable_dur, cable_bins = donor_duration(
        5e-12, 15.0, 10e-9, None, ["top"], 2e-9, chain=chain_10m
    )
    # 15 + 10 + 2 = 27 ns -> 40 ns bare; + ~50.5 ns inline delay -> 77.5 ns -> 80 ns
    assert bare_dur == pytest.approx(40e-9)
    assert cable_dur == pytest.approx(80e-9)
    assert cable_bins == 16000


def test_timeres_prescreening_tracks_ref_amplifier_for_digitizer_dut_and_reuses_readout_dut(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    flow, exp_root, ran, _ = _setup_timeres_workflow(
        tmp_path, monkeypatch, {"amplifier": "amp1+load"}
    )
    # Switch to default prescreened require="all" (no trigger.device).
    cfg = json.loads((exp_root / "config.json").read_text(encoding="utf-8"))
    cfg["trigger"] = {
        "device": None,
        "mode": "edge",
        "source": "signal",
        "slope": "falling",
        "level_V": -0.01,
        "channels": None,
    }
    (exp_root / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    _run_timeres(flow, exp_root.parent)
    rec1 = json.loads(
        (exp_root / "runs" / "default" / "seed_1" / "run.json").read_text(
            encoding="utf-8"
        )
    )
    nodes1 = workflow.job_nodes(workflow.of_run(flow, rec1["options"]), rec1, 0)

    # Changing ref.amplifier must keep readout.dut reused while invalidating digitizer.dut
    # (which computes ref donor windows) and readout.ref.
    cfg["readout"]["ref.amplifier"] = {
        "name": "amp1+cable+load",
        "cable": {"name": "BeldenX", "length_m": 2.0},
    }
    (exp_root / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    ran.clear()
    _run_timeres(flow, exp_root.parent)
    rec2 = json.loads(
        (exp_root / "runs" / "default" / "seed_1" / "run.json").read_text(
            encoding="utf-8"
        )
    )
    nodes2 = workflow.job_nodes(workflow.of_run(flow, rec2["options"]), rec2, 0)
    assert nodes2["readout.dut"][1] == nodes1["readout.dut"][1]
    assert "readout.dut" not in ran
    assert nodes2["digitizer.dut"][1] != nodes1["digitizer.dut"][1]
    assert "digitizer.dut" in ran
    assert "readout.ref" in ran


def test_cflm_registers_per_pad_amplifier_slots_and_accessors() -> None:
    from raser_app.cflm.analysis import PADS

    pad = PADS[0]
    assert f"readout.{pad}.amplifier" in CFLM.keys
    assert CFLM.slots[f"readout.{pad}.amplifier"] == f"afe__{pad}"
    assert CFLM.components[f"afe__{pad}"] == f"readout.{pad}.amplifier"
    assert f"afe__{pad}" in CFLM.readers
    assert f"afe__{pad}" in CFLM.accessors
    assert "readout.amplifier" in CFLM.optional
    assert "readout.amplifier" in CFLM.nullable


# Deliberate change: iterating resistive_layer strips/pads as lists of dicts
# instead of dict keys raises TypeError on real resistive-layer devices.
@pytest.mark.parametrize(
    ("device_name", "expected_outputs"),
    [
        ("SiC_DC-RSD_strip", ["top1", "top2", "top3"]),
        ("LBNL-SiC-AC-LGAD", ["pad1", "pad2", "pad3", "pad4"]),
    ],
)
def test_validate_readout_amplifiers_supports_real_resistive_layer_devices(
    device_name: str, expected_outputs: list[str]
) -> None:
    from raser.core.device.build_device import device_json
    from raser.core.readout.circuit import read_afe, set_afe_element_value
    from raser.stages import chain as chain_stage

    dev = device_json(device_name)
    afe = read_afe("cable+Termination50")
    set_afe_element_value(afe, ["cable", "name"], "Belden8259", "readout.amplifier.cable.name")
    for ch in expected_outputs:
        set_afe_element_value(
            afe,
            ["cable", "length_m", ch],
            1.0,
            f"readout.amplifier.cable.length_m.{ch}",
        )
    options = {"readout.amplifier": "cable+Termination50", "readout.cable": None}
    files = {"device": dev, "afe": afe}
    chain_stage.validate_readout_amplifiers({}, (), options, files, set())

    bad_afe = read_afe("cable+Termination50")
    set_afe_element_value(
        bad_afe, ["cable", "name"], "Belden8259", "readout.amplifier.cable.name"
    )
    for ch in expected_outputs[:-1]:
        set_afe_element_value(
            bad_afe,
            ["cable", "length_m", ch],
            1.0,
            f"readout.amplifier.cable.length_m.{ch}",
        )
    with pytest.raises(ValueError, match=expected_outputs[-1]):
        chain_stage.validate_readout_amplifiers(
            {}, (), options, {"device": dev, "afe": bad_afe}, set()
        )


# Deliberate change: resolving subkeys of an idle per-position amplifier slot
# after skipping its component load raises "no 'afe__<pos>' in the files".
def test_idle_per_position_amplifier_object_overrides_are_ignored_in_telescope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import importlib
    from dataclasses import replace

    # Imported by name: mypy run on tests/ takes tests/raser_bench/telescope for the package.
    TELESCOPE = importlib.import_module("raser_bench.telescope").WORKFLOW

    cfg = {
        "workflow": "telescope",
        "field": {
            "mode": "1d",
            "dut1.voltage": None,
            "dut1.irradiation_flux": None,
            "dut2.voltage": None,
            "dut2.irradiation_flux": None,
        },
        "deposit": {
            "g4setup": "telescope",
            "events_per_job": 1,
            "generated_per_job": None,
            "generated_limit": 10,
            "edep_min": None,
            "edep_max": None,
            "require": "any",
            "coincidence_window_ns": None,
            "fano": False,
            "plots": 0,
        },
        "current": {"plots": 0},
        "readout": {
            "amplifier": None,
            "dut1.amplifier": "Termination50",
            "ref1.amplifier": {
                "name": "cable+Termination50",
                "cable": {"name": "Belden8259", "length_m": 1.0},
            },
            "sheet_resistance": None,
            "pre_window_ns": 15,
            "max_post_window_ns": 100,
            "cable": None,
        },
        "digitizer": {
            "device": "toy",
            "sampling_rate_GSps": 20,
            "full_scale_V": 1.0,
            "offset_V": 0.0,
            "plots": 0,
        },
        "trigger": {
            "device": None,
            "mode": "edge",
            "source": "CH1",
            "slope": "falling",
            "level_V": -0.002,
            "channels": None,
        },
        "reconstruction": {
            "hits": "deposit",
            "dut1.hits": "signal",
            "charge_threshold_fC": 0.0,
            "seed_charge_threshold_fC": 0.0,
            "threshold": 5.0,
            "amplitude_threshold": 5.0,
            "fractions": [0.5],
            "edge": None,
        },
        "analysis": {"plots": 0},
    }
    exp = tmp_path / "telescope"
    exp.mkdir()
    (exp / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    wf = replace(
        TELESCOPE,
        components={
            k: v for k, v in TELESCOPE.components.items() if k != "g4setup"
        },
        derived={},
    )
    monkeypatch.setattr(
        workflow,
        "device_json",
        lambda name: {
            "det_name": name,
            "bias": {"electrode": "top", "voltage": 100.0},
            "read_out_contact": [{"name": "top"}],
            "read_ele_num": 1,
        },
    )
    parsed = workflow.read_config(wf, exp)
    active = workflow.of_run(wf, parsed["set"])
    idle = workflow._idle(active)
    assert workflow._is_idle("readout.ref1.amplifier.cable.name", idle)
    assert not workflow._is_idle("readout.dut1.amplifier.cable.name", idle)
    assert not workflow._is_idle("readout.ref10.amplifier.cable.name", idle)
    assert (
        workflow.slices.owners(
            active.slices,
            "readout.ref1.amplifier.cable.name",
            idle,
            options=parsed["set"],
        )
        == set()
    )
    assert (
        workflow.slices.owners(
            active.slices,
            "readout.ref1.amplifier.cable.length_m",
            idle,
            options=parsed["set"],
        )
        == set()
    )
    assert (
        workflow.slices.owners(
            active.slices,
            "readout.ref10.amplifier.cable.name",
            idle,
            options=parsed["set"],
        )
        == {0, 1}
    )
    options, files = workflow._point(active, {"det_name": "TAICHU3"}, parsed["set"])
    assert "afe__dut1" in files
    assert "afe__ref1" not in files
    for k in range(len(active.slices)):
        slice_view = workflow._read_by(active, {"det_name": "TAICHU3"}, parsed["set"], k)
        assert "afe__ref1" not in slice_view["files"]
        assert "readout.ref1.amplifier.cable.name" not in slice_view["options"]
    for validator in active.stage_validate:
        validator(options, files, set())

    # Full dry_run against the real TAICHU3 telescope template config.
    monkeypatch.undo()
    from raser.supports.paths import project_root_context

    telescope_mod = importlib.import_module("raser_bench.telescope")
    real_tpl = (
        Path(__file__).resolve().parents[2]
        / "src"
        / "raser"
        / "templates"
        / "telescope"
        / "TAICHU3"
        / "config.json"
    )
    real_proj = tmp_path / "real_taichu3"
    real_exp = real_proj / "telescope"
    real_exp.mkdir(parents=True)
    real_cfg = json.loads(real_tpl.read_text(encoding="utf-8"))
    real_cfg["reconstruction"]["hits"] = "deposit"
    real_cfg["reconstruction"]["dut1.hits"] = "signal"
    real_cfg["readout"]["amplifier"] = None
    real_cfg["readout"]["dut1.amplifier"] = "Termination50"
    real_cfg["readout"]["ref1.amplifier"] = {
        "name": "cable+Termination50",
        "cable": {"name": "Belden8259", "length_m": 1.0},
    }
    (real_exp / "config.json").write_text(json.dumps(real_cfg), encoding="utf-8")
    with project_root_context(real_proj, telescope_mod.Telescope.components):
        workflow.execute(
            TELESCOPE,
            {
                "folder": str(real_proj),
                "det_name": "TAICHU3",
                "dry_run": True,
                "jobs": 1,
                "seed": 1,
                "batch": False,
                "mem": None,
            },
        )


# Deliberate change: calling read_afe() inside _afe_node_snapshot() reads .cir
# files a second time so sha256 and parsed element values can diverge.
def test_afe_node_snapshot_reads_inline_cable_cir_files_only_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import hashlib

    from raser.stages import readout as readout_stage
    from raser.supports.paths import project_root_context

    afe_dir = tmp_path / "components" / "afe"
    afe_dir.mkdir(parents=True)
    load_path = afe_dir / "LoadMut.cir"
    v1 = b".subckt LoadMut in\nR1 in 0 50\n.ends\n"
    v2 = b".subckt LoadMut in\nR1 in 0 75\n.ends\n"
    load_path.write_bytes(v1)
    expected_sha = hashlib.sha256(v1).hexdigest()

    real_read_bytes = Path.read_bytes
    reads = 0

    def mutate_after_first_read(self: Path) -> bytes:
        nonlocal reads
        data = real_read_bytes(self)
        if self.resolve() == load_path.resolve():
            reads += 1
            if reads == 1:
                load_path.write_bytes(v2)
        return data

    monkeypatch.setattr(Path, "read_bytes", mutate_after_first_read)
    with project_root_context(tmp_path):
        snap, chain, _, _ = readout_stage._afe_node_snapshot(
            "cable+LoadMut",
            {
                "readout.amplifier.cable.name": "Belden8259",
                "readout.amplifier.cable.length_m": 1.0,
            },
            "schematic",
        )
    assert reads == 1
    assert snap["sha256"]["LoadMut"] == expected_sha
    assert snap["load"]["elements"]["R1"]["ohm"] == pytest.approx(50.0)
    assert chain is not None and chain["load"]["elements"]["R1"]["ohm"] == pytest.approx(50.0)

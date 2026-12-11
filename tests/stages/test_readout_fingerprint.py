from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from raser.lifecycle import nodes
from raser.lifecycle import workflow
from raser.lifecycle.slices import Shared
from raser.lifecycle.workflow import execute
from raser.stages import chain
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


def _setup_signal_workflow(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    signal_config,
    amplifier: str,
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
    monkeypatch.setattr("raser.core.seeding.seed_generators", lambda seed: None)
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
    signal_config(exp_root, "dev", **{"readout.amplifier": amplifier})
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
    assert nj_edited["inputs"]["components"]["afe"]["load"]["elements"]["R1"]["ohm"] == 75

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
    afe_snapshot = {
        "name": "load",
        "sha256": {"load": "0" * 64},
        "stages": {},
        "load": {"ports": {"in": "in"}, "elements": {"R1": {"between": ["in", "0"], "ohm": 50.0}}},
    }
    monkeypatch.setattr(readout, "folder_of", lambda kwargs: tmp_path)
    monkeypatch.setattr(readout, "field_circuit", lambda *_: (None, None, None))
    monkeypatch.setattr(
        readout,
        "named_chain",
        lambda name: (_ for _ in ()).throw(AssertionError("should not read disk when _files['afe'] is present")),
    )
    seen: list[dict[str, Any]] = []
    monkeypatch.setattr(readout, "post_window", lambda chain_arg, *_: 1e-8)
    monkeypatch.setattr(readout, "pulse_edges", lambda *_: ["falling"])
    monkeypatch.setattr(
        readout,
        "write_waveforms",
        lambda _in, _out, chain_arg, *args, **kwargs: seen.append(chain_arg),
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

    assert seen == [{"stages": afe_snapshot["stages"], "load": afe_snapshot["load"]}]

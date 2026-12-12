from __future__ import annotations

import json
from pathlib import Path

import pytest

from raser.cli.raser import main
from raser.core.device.build_device import device_file
from raser.lifecycle import new as new_command
from raser.supports import paths


def _example(examples: Path) -> Path:
    """An example project that has been run in place: its settings and what the run wrote."""
    project = examples / "HPK-Si-PiN"
    (project / "signal").mkdir(parents=True)
    (project / "signal" / "config.json").write_text(
        json.dumps(
            {"workflow": "signal", "device": "HPK-Si-PiN", "field": {"voltage": 100}}
        )
    )
    (project / "device.json").write_text(
        json.dumps({"det_name": "HPK-Si-PiN", "bias": {"voltage": -200}})
    )
    node = project / "signal" / "nodes" / "deposit" / "ab12"
    node.mkdir(parents=True)
    (node / "node.json").write_text("{}")
    (project / "signal" / "points" / "default").mkdir(parents=True)
    (project / "signal" / "points" / "default" / "deposit").symlink_to(
        node, target_is_directory=True
    )
    (project / "field" / "runs" / "default").mkdir(parents=True)
    (project / "field" / "runs" / "default" / "run.json").write_text("{}")
    return project


def test_a_new_project_holds_the_settings_of_its_example_and_none_of_its_results(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Red if `new` copies the whole example (results with it) or links to it
    # in place of copying (a change of one then changes the other).
    source = _example(tmp_path / "examples")
    monkeypatch.setattr(new_command, "examples_root", lambda: tmp_path / "examples")

    assert main(["new", "--from", "HPK-Si-PiN", str(tmp_path / "work" / "my-PiN")]) == 0

    target = tmp_path / "work" / "my-PiN"
    copied = sorted(
        str(path.relative_to(target))
        for path in target.rglob("*")
        if path.is_file() or path.is_symlink()
    )
    assert copied == ["device.json", "signal/config.json"]
    assert (target / "signal" / "config.json").read_text() == (
        source / "signal" / "config.json"
    ).read_text()
    assert (target / "device.json").read_text() == (source / "device.json").read_text()

    (target / "signal" / "config.json").write_text(
        json.dumps(
            {"workflow": "signal", "device": "HPK-Si-PiN", "field": {"voltage": 300}}
        )
    )
    assert (
        json.loads((source / "signal" / "config.json").read_text())["field"]["voltage"]
        == 100
    )

    with pytest.raises(SystemExit, match="is there already"):
        new_command.new("HPK-Si-PiN", target)


def test_a_renamed_copy_of_an_example_reads_its_own_device_file_else_the_device_its_experiments_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Red if the device of a project is looked up in work/<name> or in the
    # components by the name of the project alone.
    work = tmp_path / "work"
    monkeypatch.setenv("RASER_WORK_PATH", str(work))
    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)
    monkeypatch.setattr(paths, "examples_root", lambda: tmp_path / "examples")
    monkeypatch.chdir(tmp_path)
    _example(tmp_path / "examples")
    monkeypatch.setattr(new_command, "examples_root", lambda: tmp_path / "examples")
    new_command.new("HPK-Si-PiN", work / "my-PiN")

    assert (
        device_file("HPK-Si-PiN")
        == tmp_path / "examples" / "HPK-Si-PiN" / "device.json"
    )
    assert device_file("my-PiN") == work / "my-PiN" / "device.json"
    assert json.loads(device_file("my-PiN").read_text())["bias"]["voltage"] == -200

    (work / "my-PiN" / "device.json").unlink()
    assert (
        device_file("my-PiN")
        == paths.DEFAULT_COMPONENT_ROOT / "device" / "HPK-Si-PiN.json"
    )

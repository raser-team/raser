from __future__ import annotations

import json
from pathlib import Path

import pytest

from raser.cli.raser import main
from raser.lifecycle.workflow import read_config
from raser.lifecycle.workflow import written_config
from raser_bench.tct import WORKFLOW as TCT

EXAMPLES = Path(__file__).resolve().parents[2] / "src" / "raser" / "templates"


@pytest.mark.parametrize("config", sorted(EXAMPLES.glob("*/timeres/config.json")))
def test_timeres_template_previews_both_positions_without_changing_the_config(
    config: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = config.parents[1].name
    assert main(["timeres", project, "-s", "3", "--seed", "1", "--dry-run"]) == 0
    lines = [" ".join(line.split()) for line in capsys.readouterr().out.splitlines()]
    assert any(line.endswith("seed_1: jobs [0, 1, 2]") for line in lines)
    for position in ("dut", "ref"):
        assert f"reconstruction.{position} jobs [0, 1, 2]" in lines
    assert (Path(project) / "timeres/config.json").read_bytes() == config.read_bytes()


def test_dry_run_names_the_seed_folder_of_every_point_and_writes_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    signal_config,
) -> None:
    work_root = tmp_path / "work"
    work_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(work_root)
    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)
    experiment = work_root / "HPK-Si-PiN" / "signal"
    signal_config(experiment, "HPK-Si-PiN", scan={"field.voltage": [200, 300]})
    before = (experiment / "config.json").read_bytes()
    command = "signal HPK-Si-PiN -s 2 --seed 42 --dry-run"

    assert main(command.split()) == 0
    lines = capsys.readouterr().out.splitlines()

    slices = [f"  {name:<15}jobs [0, 1]" for name in ("field", "current", "readout", "digitizer", "trigger", "reconstruction")]
    assert lines == [
        f"{experiment / 'runs' / 'default' / 'seed_42'}: jobs [0, 1]",
        f"  {'deposit':<12}jobs [0, 1]",
        f"{experiment / 'runs' / 'voltage_200' / 'seed_42'}: jobs [0, 1]",
        *slices,
        f"{experiment / 'runs' / 'voltage_300' / 'seed_42'}: jobs [0, 1]",
        *slices,
    ]
    assert sorted(path.name for path in experiment.iterdir()) == ["config.json"]
    assert (experiment / "config.json").read_bytes() == before


def test_tct_dry_run_names_the_point_folders_under_the_tct_experiment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    work_root = tmp_path / "work"
    work_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(work_root)
    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)
    experiment = work_root / "HPK-Si-PiN" / "tct"
    experiment.mkdir(parents=True)
    config = read_config(TCT, EXAMPLES / "NJU-PiN" / "tct")
    (experiment / "config.json").write_text(
        json.dumps(written_config(TCT, {**config, "device": "HPK-Si-PiN", "scan": {**config.get("scan", {}), "field.voltage": [200, 300]}}))
    )
    before = (experiment / "config.json").read_bytes()
    command = "tct HPK-Si-PiN --seed 42"

    assert main([*command.split(), "--dry-run"]) == 0
    lines = capsys.readouterr().out.splitlines()

    # the laser pulse reads no field: one deposit for both voltages
    slices = [f"  {name:<15}jobs [0]" for name in ("field", "current", "readout", "digitizer", "trigger", "reconstruction")]
    assert lines == [
        f"{experiment / 'runs' / 'default' / 'seed_42'}: jobs [0]",
        f"  {'deposit':<12}jobs [0]",
        f"{experiment / 'runs' / 'voltage_200' / 'seed_42'}: jobs [0]",
        *slices,
        f"{experiment / 'runs' / 'voltage_300' / 'seed_42'}: jobs [0]",
        *slices,
    ]
    assert sorted(path.name for path in experiment.iterdir()) == ["config.json"]
    assert (experiment / "config.json").read_bytes() == before


def test_a_tct_run_with_a_trigger_device_is_refused_before_any_job(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # a pulse that ends its job before the trigger would hide a trigger device
    # the chain does not run: the run is refused while its plan is read
    work_root = tmp_path / "work"
    work_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(work_root)
    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)
    experiment = work_root / "HPK-Si-PiN" / "tct"
    experiment.mkdir(parents=True)
    config = read_config(TCT, EXAMPLES / "NJU-PiN" / "tct")
    config = {**config, "device": "HPK-Si-PiN", "set": {**config["set"], "trigger.device": "coincidence"}}
    (experiment / "config.json").write_text(json.dumps(written_config(TCT, config)))

    with pytest.raises(ValueError, match="trigger.device coincidence"):
        main(["tct", "HPK-Si-PiN", "--seed", "42", "--dry-run"])
    assert sorted(path.name for path in experiment.iterdir()) == ["config.json"]

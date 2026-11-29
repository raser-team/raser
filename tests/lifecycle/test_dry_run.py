from __future__ import annotations

import json
from pathlib import Path

import pytest

from raser.cli.raser import main
from raser.lifecycle.workflow import read_config
from raser.lifecycle.workflow import written_config
from raser_bench.tct import WORKFLOW as TCT

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"


def test_dry_run_names_the_seed_folder_of_every_point_and_writes_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    signal_config,
) -> None:
    work_root = tmp_path / "work"
    monkeypatch.setenv("RASER_WORK_PATH", str(work_root))
    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)
    experiment = work_root / "HPK-Si-PiN" / "signal"
    signal_config(experiment, "HPK-Si-PiN")
    command = "signal HPK-Si-PiN -s 2 --scan field.voltage=200,300 --seed 42 --dry-run"

    assert main(command.split()) == 0
    lines = capsys.readouterr().out.splitlines()

    slices = [f"  {name:<15}jobs [0, 1]" for name in ("deposit", "field", "current", "readout", "digitizer", "trigger", "reconstruction")]
    assert lines == [
        f"{experiment / 'voltage_200' / 'seed_42'}: jobs [0, 1]",
        *slices,
        f"{experiment / 'voltage_300' / 'seed_42'}: jobs [0, 1]",
        *slices,
    ]
    assert sorted(path.name for path in experiment.iterdir()) == ["config.json"]


def test_tct_dry_run_names_the_point_folders_under_the_tct_experiment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    work_root = tmp_path / "work"
    monkeypatch.setenv("RASER_WORK_PATH", str(work_root))
    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)
    experiment = work_root / "HPK-Si-PiN" / "tct"
    experiment.mkdir(parents=True)
    config = read_config(TCT, EXAMPLES / "NJU-PiN" / "tct")
    (experiment / "config.json").write_text(
        json.dumps(written_config(TCT, {**config, "device": "HPK-Si-PiN"}))
    )
    command = "tct HPK-Si-PiN LA01IR_top_Si --scan voltage=200,300"

    assert main([*command.split(), "--dry-run"]) == 0
    lines = capsys.readouterr().out.splitlines()

    slices = [f"  {name:<12}jobs [0]" for name in ("current", "readout")]
    assert lines == [
        f"{experiment / 'voltage_200'}: jobs [0]",
        *slices,
        f"{experiment / 'voltage_300'}: jobs [0]",
        *slices,
    ]
    assert sorted(path.name for path in experiment.iterdir()) == ["config.json"]

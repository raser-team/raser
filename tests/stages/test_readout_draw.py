import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from raser.cli.raser import main


def _experiment(tmp_path: Path, config: dict) -> Path:
    folder = tmp_path / "HPK-Si-PiN" / "signal"
    folder.mkdir(parents=True)
    (folder / "config.json").write_text(json.dumps(config), encoding="utf-8")
    return folder


def test_draw_schematic_writes_the_parts_of_the_chain_of_the_experiment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("RASER_WORK_PATH", str(tmp_path))
    folder = _experiment(
        tmp_path,
        {
            "workflow": "signal",
            "device": "HPK-Si-PiN",
            "readout": {"amplifier": "Termination50"},
        },
    )

    assert main(["readout", "--draw", "schematic", str(folder)]) == 0

    path = tmp_path / "afe" / "Termination50" / "plots" / "schematic.png"
    assert path.is_file()
    assert f"raser: wrote {path}" in capsys.readouterr().out


def test_draw_without_an_amplifier_names_the_key_it_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RASER_WORK_PATH", str(tmp_path))
    folder = _experiment(tmp_path, {"workflow": "signal", "device": "HPK-Si-PiN"})

    with pytest.raises(SystemExit, match="readout.amplifier"):
        main(["readout", "--draw", "schematic", str(folder)])


def test_draw_impulse_response_handles_experiment_without_device(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raser.core.readout import draw_chain

    monkeypatch.setenv("RASER_WORK_PATH", str(tmp_path))
    folder = _experiment(
        tmp_path,
        {"workflow": "signal", "readout": {"amplifier": "Termination50"}},
    )
    recorded: list[tuple[str, object, object]] = []

    def fake_impulse_responses(chain_name, out, device=None, capacitance_pf=None):
        recorded.append((chain_name, device, capacitance_pf))
        return [out / "impulse_response.png"]

    monkeypatch.setattr(draw_chain, "impulse_responses", fake_impulse_responses)

    assert main(["readout", "--draw", "impulse_response", str(folder)]) == 0
    assert recorded == [("Termination50", None, None)]


def test_draw_impulse_response_reads_the_device_of_the_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raser.core.device.build_device import device_file
    from raser.core.readout import draw_chain

    monkeypatch.setenv("RASER_WORK_PATH", str(tmp_path))
    project = tmp_path / "proj"
    folder = project / "signal"
    folder.mkdir(parents=True)
    (folder / "config.json").write_text(
        json.dumps(
            {
                "workflow": "signal",
                "device": "HPK-Si-PiN",
                "readout": {"amplifier": "Termination50"},
            }
        ),
        encoding="utf-8",
    )
    content = json.loads(device_file("HPK-Si-PiN").read_text(encoding="utf-8"))
    content["capacitance_pF"] = 12.34
    device = project / "components" / "device" / "HPK-Si-PiN.json"
    device.parent.mkdir(parents=True)
    device.write_text(json.dumps(content), encoding="utf-8")
    recorded: list[float | None] = []

    def fake_impulse_responses(chain_name, out, device=None, capacitance_pf=None):
        recorded.append(capacitance_pf)
        return [out / "impulse_response.png"]

    monkeypatch.setattr(draw_chain, "impulse_responses", fake_impulse_responses)

    assert main(["readout", "--draw", "impulse_response", str(folder)]) == 0

    assert recorded == [pytest.approx(12.34)]


def test_draw_schematic_needs_no_root(tmp_path: Path) -> None:
    folder = _experiment(
        tmp_path,
        {
            "workflow": "signal",
            "device": "HPK-Si-PiN",
            "readout": {"amplifier": "Termination50"},
        },
    )
    env = {
        **os.environ,
        "RASER_WORK_PATH": str(tmp_path),
        "MPLBACKEND": "Agg",
    }
    script = (
        "import sys; "
        "sys.modules['ROOT'] = None; "
        "from raser.cli.raser import main; "
        f"raise SystemExit(main(['readout', '--draw', 'schematic', {str(folder)!r}]))"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "afe" / "Termination50" / "plots" / "schematic.png").is_file()


def test_draw_in_an_experiment_folder_takes_that_folder_without_a_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RASER_WORK_PATH", str(tmp_path))
    monkeypatch.setenv("MPLBACKEND", "Agg")
    folder = _experiment(
        tmp_path,
        {
            "workflow": "signal",
            "device": "HPK-Si-PiN",
            "readout": {"amplifier": "Termination50"},
        },
    )
    monkeypatch.chdir(folder)

    assert main(["readout", "--draw", "schematic"]) == 0

    assert (tmp_path / "afe" / "Termination50" / "plots" / "schematic.png").is_file()


def test_draw_without_a_target_outside_an_experiment_names_the_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RASER_WORK_PATH", str(tmp_path))
    monkeypatch.chdir(tmp_path)

    with pytest.raises(SystemExit, match="give an experiment folder or a device"):
        main(["readout", "--draw", "schematic"])

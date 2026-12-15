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
    monkeypatch.chdir(tmp_path)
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
    monkeypatch.chdir(tmp_path)
    folder = _experiment(tmp_path, {"workflow": "signal", "device": "HPK-Si-PiN"})

    with pytest.raises(SystemExit, match="readout.amplifier"):
        main(["readout", "--draw", "schematic", str(folder)])


def test_draw_impulse_response_handles_experiment_without_device(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raser.core.readout import draw_chain

    monkeypatch.chdir(tmp_path)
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

    monkeypatch.chdir(tmp_path)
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
        "RASER_CALL_PATH": str(tmp_path),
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
    monkeypatch.chdir(tmp_path)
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

    # The drawing goes under the folder run in.
    assert (folder / "afe" / "Termination50" / "plots" / "schematic.png").is_file()


def test_draw_without_a_target_outside_an_experiment_names_the_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)

    with pytest.raises(SystemExit, match="give an experiment folder or a device"):
        main(["readout", "--draw", "schematic"])


def _override_experiment(tmp_path: Path) -> tuple[str, Path]:
    chain_name = "ChargeSensitiveCremat+Termination50"
    folder = _experiment(
        tmp_path,
        {
            "workflow": "signal",
            "device": "HPK-Si-PiN",
            "readout": {
                "amplifier": {
                    "name": chain_name,
                    "ChargeSensitiveCremat": {"Cf": 2e-12},
                    "Termination50": {"R1": 75.0},
                }
            },
        },
    )
    return chain_name, folder


def test_draw_object_override_updates_schematic_labels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import matplotlib.axes

    monkeypatch.chdir(tmp_path)
    _, folder = _override_experiment(tmp_path)
    texts: list[str] = []
    orig_text = matplotlib.axes.Axes.text

    def spy_text(self, *args, **kwargs):
        if len(args) >= 3 and isinstance(args[2], str):
            texts.append(args[2])
        return orig_text(self, *args, **kwargs)

    monkeypatch.setattr(matplotlib.axes.Axes, "text", spy_text)
    assert main(["readout", "--draw", "schematic", str(folder)]) == 0
    assert "Cf\n2 pF" in texts
    assert "R1\n75 Ω" in texts


@pytest.mark.ngspice
def test_draw_object_override_updates_impulse_response(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import numpy as np

    from raser.core.readout import draw_chain

    monkeypatch.chdir(tmp_path)
    chain_name, folder = _override_experiment(tmp_path)
    captured_chains: list[dict] = []
    orig_ir = draw_chain.impulse_responses

    def spy_ir(name, out, device=None, capacitance_pf=None, *, chain=None):
        assert chain is not None
        captured_chains.append(chain)
        return orig_ir(name, out, device, capacitance_pf, chain=chain)

    monkeypatch.setattr(draw_chain, "impulse_responses", spy_ir)
    assert main(["readout", "--draw", "impulse_response", str(folder)]) == 0
    assert len(captured_chains) == 1
    assert captured_chains[0]["stages"]["ChargeSensitiveCremat"]["elements"]["Cf"][
        "farad"
    ] == pytest.approx(2e-12)
    assert captured_chains[0]["load"]["elements"]["R1"]["ohm"] == pytest.approx(75.0)

    v_default = draw_chain.impulse_response(chain_name, draw_chain.BARE_PF)
    v_override = draw_chain.impulse_response(
        chain_name, draw_chain.BARE_PF, chain=captured_chains[0]
    )
    assert not np.allclose(v_default, v_override)
    assert float(np.max(np.abs(v_override))) < float(np.max(np.abs(v_default)))


def test_draw_repeated_stage_and_null_load_keeps_default_and_refuses_bad_address(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import matplotlib.axes

    from raser.core.readout import draw_chain

    monkeypatch.chdir(tmp_path)
    chain_name = "SantaCruz+Gali52+Gali52+Termination50"
    folder = _experiment(
        tmp_path,
        {
            "workflow": "signal",
            "device": "HPK-Si-PiN",
            "readout": {
                "amplifier": {
                    "name": chain_name,
                    "Gali52_2": {"E1": -12.0},
                    "load": {"R1": None},
                }
            },
        },
    )
    texts: list[str] = []
    orig_text = matplotlib.axes.Axes.text

    def spy_text(self, *args, **kwargs):
        if len(args) >= 3 and isinstance(args[2], str):
            texts.append(args[2])
        return orig_text(self, *args, **kwargs)

    monkeypatch.setattr(matplotlib.axes.Axes, "text", spy_text)
    assert main(["readout", "--draw", "schematic", str(folder)]) == 0
    assert "E1\n× -27.17" in texts
    assert "E1\n× -12" in texts
    assert "R1\n50 Ω" in texts

    recorded: list[dict] = []

    def fake_ir(name, out, device=None, capacitance_pf=None, *, chain=None):
        assert chain is not None
        recorded.append(chain)
        return [out / "impulse_response.png"]

    monkeypatch.setattr(draw_chain, "impulse_responses", fake_ir)
    assert main(["readout", "--draw", "impulse_response", str(folder)]) == 0
    assert recorded[0]["stages"]["Gali52"]["elements"]["E1"]["gain"] == pytest.approx(
        -27.17
    )
    assert recorded[0]["stages"]["Gali52_2"]["elements"]["E1"]["gain"] == pytest.approx(
        -12.0
    )
    assert recorded[0]["load"]["elements"]["R1"]["ohm"] == pytest.approx(50.0)


@pytest.mark.parametrize(
    ("bad_amp", "pattern"),
    [
        (["SantaCruz+Gali52+Termination50", "BroadBandCividec+Termination50"], "scan"),
        (
            {
                "name": "ChargeSensitiveCremat+Termination50",
                "ChargeSensitiveCremat": {"Cf": [1.4e-12, 2e-12]},
            },
            "scan",
        ),
        (
            {
                "name": "SantaCruz+Gali52+Gali52+Termination50",
                "load": {"NoSuch": None},
            },
            "no element NoSuch",
        ),
        (
            {
                "name": "SantaCruz+Gali52+Gali52+Termination50",
                "NoStage": {"R1": None},
            },
            "not NoStage",
        ),
        (
            {
                "name": "ChargeSensitiveCremat+Termination50",
                "ChargeSensitiveCremat": {"Cf": "not-a-number"},
            },
            "not a finite number",
        ),
    ],
)
def test_draw_failures_refuse_clearly_without_touching_existing_plots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad_amp, pattern: str
) -> None:
    monkeypatch.chdir(tmp_path)
    chain_name = (
        bad_amp["name"]
        if isinstance(bad_amp, dict)
        else "SantaCruz+Gali52+Termination50"
    )
    existing_dir = tmp_path / "afe" / chain_name / "plots"
    existing_dir.mkdir(parents=True)
    sentinel_schem = existing_dir / "schematic.png"
    sentinel_ir = existing_dir / "impulse_response.png"
    sentinel_schem.write_bytes(b"SENTINEL_SCHEMATIC_BYTES")
    sentinel_ir.write_bytes(b"SENTINEL_IMPULSE_BYTES")

    folder = _experiment(
        tmp_path,
        {
            "workflow": "signal",
            "device": "HPK-Si-PiN",
            "readout": {"amplifier": bad_amp},
        },
    )
    for mode in ("schematic", "impulse_response"):
        with pytest.raises(SystemExit, match=pattern):
            main(["readout", "--draw", mode, str(folder)])
    assert sentinel_schem.read_bytes() == b"SENTINEL_SCHEMATIC_BYTES"
    assert sentinel_ir.read_bytes() == b"SENTINEL_IMPULSE_BYTES"

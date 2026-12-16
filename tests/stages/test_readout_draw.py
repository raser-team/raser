import json
import os
import subprocess
import sys
from pathlib import Path

import matplotlib.axes
import numpy as np
import pytest

from raser.cli.raser import main
from raser.core.device.build_device import device_file
from raser.core.readout import draw_chain
from raser.lifecycle import nodes
from raser.supports.paths import component_path


def _experiment(tmp_path: Path, config: dict) -> Path:
    folder = tmp_path / "HPK-Si-PiN" / "signal"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "config.json").write_text(json.dumps(config), encoding="utf-8")
    return folder


def _afe_nodes(root: Path, chain_name: str) -> list[Path]:
    nodes_root = root / "afe" / chain_name / "nodes"
    if not nodes_root.is_dir():
        return []
    return sorted(
        path
        for path in nodes_root.iterdir()
        if path.is_dir() and (path / "node.json").is_file()
    )


def _write_fake_ir(out: Path, device: str | None = None) -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for name in draw_chain.chain_figures("impulse_response", device):
        target = out / name
        target.write_bytes(b"FAKE_FIGURE_BYTES")
        if name.endswith(".png"):
            written.append(target)
    return written


def _check_public_figures(public: Path, node: Path) -> None:
    assert public.is_dir() and not public.is_symlink()
    for figure in (node / "plots").iterdir():
        link = public / figure.name
        assert link.is_symlink() and not link.readlink().is_absolute()
        assert link.samefile(figure) and link.stat().st_size > 0


def test_schematic_and_impulse_response_stay_readable_together(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    chain = "SantaCruz+Gali52+Termination50"
    public = tmp_path / "afe" / chain / "plots"

    def response(chain_name, out, device, capacitance_pf, *, chain):
        return _write_fake_ir(Path(out), device)

    monkeypatch.setattr(draw_chain, "impulse_responses", response)
    assert main(["readout", "--draw", "schematic", "HPK-Si-PiN"]) == 0
    (schematic,) = _afe_nodes(tmp_path, chain)
    assert main(["readout", "--draw", "impulse_response", "HPK-Si-PiN"]) == 0
    (impulse,) = set(_afe_nodes(tmp_path, chain)) - {schematic}
    expected = {
        f"{stem}.{ext}"
        for stem in ("schematic", "impulse_response", "impulse_response_HPK-Si-PiN")
        for ext in ("png", "pdf")
    }
    assert {path.name for path in public.iterdir()} == expected
    assert main(["readout", "--draw", "schematic", "HPK-Si-PiN"]) == 0
    assert set(_afe_nodes(tmp_path, chain)) == {schematic, impulse}
    _check_public_figures(public, schematic)
    _check_public_figures(public, impulse)


def test_draw_schematic_links_public_plots_to_fingerprinted_node(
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

    found = _afe_nodes(tmp_path, "Termination50")
    assert len(found) == 1
    node_dir = found[0]
    assert len(node_dir.name) == 12
    path = node_dir / "plots" / "schematic.png"
    assert path.is_file()
    assert (node_dir / "plots" / "schematic.pdf").is_file()
    record = json.loads((node_dir / "node.json").read_text(encoding="utf-8"))
    assert record["stage"] == "afe"
    assert record["state"] == "done"
    assert record["inputs"]["mode"] == "schematic"
    assert record["inputs"]["amplifier"]["name"] == "Termination50"
    public = tmp_path / "afe" / "Termination50" / "plots" / path.name
    _check_public_figures(public.parent, node_dir)
    assert public.samefile(path)
    out = capsys.readouterr().out
    assert f"raser: wrote {public}" in out and node_dir.name not in out


def test_draw_schematic_supports_single_loadless_stage_as_node(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    folder = _experiment(
        tmp_path,
        {
            "workflow": "signal",
            "device": "HPK-Si-PiN",
            "readout": {"amplifier": "SantaCruz"},
        },
    )

    assert main(["readout", "--draw", "schematic", str(folder)]) == 0

    found = _afe_nodes(tmp_path, "SantaCruz")
    assert len(found) == 1
    _check_public_figures(tmp_path / "afe" / "SantaCruz" / "plots", found[0])
    assert (found[0] / "plots" / "schematic.png").is_file()
    assert (found[0] / "plots" / "schematic.pdf").is_file()
    record = json.loads((found[0] / "node.json").read_text(encoding="utf-8"))
    assert "SantaCruz" in record["inputs"]["amplifier"]["sha256"]


def test_draw_reuses_identical_node_and_recovers_missing_figure(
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
    calls: list[Path] = []
    orig_schem = draw_chain.schematic

    def spy_schem(chain_name, out, *, chain=None, stages=None, hints_by_part=None):
        calls.append(Path(out))
        return orig_schem(
            chain_name,
            out,
            chain=chain,
            stages=stages,
            hints_by_part=hints_by_part,
        )

    monkeypatch.setattr(draw_chain, "schematic", spy_schem)

    assert main(["readout", "--draw", "schematic", str(folder)]) == 0
    assert len(calls) == 1
    node_dir = _afe_nodes(tmp_path, "Termination50")[0]

    # A cached drawing repairs the public link without exposing the node ID.
    public = node_dir.parent.parent / "plots"
    (public / "schematic.png").unlink()
    monkeypatch.setattr("raser.stages.readout._commit", lambda: "different version")
    capsys.readouterr()
    assert main(["readout", "--draw", "schematic", str(folder)]) == 0
    assert len(calls) == 1
    out_reuse = capsys.readouterr().out
    assert "reusing its node" in out_reuse and node_dir.name not in out_reuse
    assert "another version" in out_reuse
    _check_public_figures(public, node_dir)
    assert f"raser: wrote {public / 'schematic.png'}" in out_reuse

    # Deleting schematic.pdf triggers atomic redraw into the same node
    (node_dir / "plots" / "schematic.pdf").unlink()
    assert main(["readout", "--draw", "schematic", str(folder)]) == 0
    assert len(calls) == 2
    _check_public_figures(public, node_dir)
    assert (node_dir / "plots" / "schematic.png").is_file()
    assert (node_dir / "plots" / "schematic.pdf").is_file()
    assert len(_afe_nodes(tmp_path, "Termination50")) == 1


def test_draw_without_a_mode_defaults_to_schematic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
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
    assert main(["readout", "--draw", str(folder)]) == 0
    found = _afe_nodes(tmp_path, "Termination50")
    assert len(found) == 1
    record = json.loads((found[0] / "node.json").read_text(encoding="utf-8"))
    assert record["inputs"]["mode"] == "schematic"
    assert (found[0] / "plots" / "schematic.png").is_file()
    assert (found[0] / "plots" / "schematic.pdf").is_file()


def test_draw_impulse_is_an_alias_of_impulse_response(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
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
    recorded: list[tuple[str, object, object]] = []

    def fake_impulse_responses(
        chain_name, out, device=None, capacitance_pf=None, *, chain=None
    ):
        assert chain is not None
        recorded.append((chain_name, device, capacitance_pf))
        return _write_fake_ir(Path(out), device)

    monkeypatch.setattr(draw_chain, "impulse_responses", fake_impulse_responses)
    assert main(["readout", "--draw", "impulse", str(folder)]) == 0
    assert len(recorded) == 1
    assert recorded[0][:2] == ("Termination50", "HPK-Si-PiN")
    found = _afe_nodes(tmp_path, "Termination50")
    assert len(found) == 1
    record = json.loads((found[0] / "node.json").read_text(encoding="utf-8"))
    assert record["inputs"]["mode"] == "impulse_response"
    assert (found[0] / "plots" / "impulse_response.png").is_file()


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
    monkeypatch.chdir(tmp_path)
    folder = _experiment(
        tmp_path,
        {"workflow": "signal", "readout": {"amplifier": "Termination50"}},
    )
    recorded: list[tuple[str, object, object]] = []

    def fake_impulse_responses(
        chain_name, out, device=None, capacitance_pf=None, *, chain=None
    ):
        assert chain is not None
        recorded.append((chain_name, device, capacitance_pf))
        return _write_fake_ir(Path(out), device)

    monkeypatch.setattr(draw_chain, "impulse_responses", fake_impulse_responses)

    assert main(["readout", "--draw", "impulse_response", str(folder)]) == 0
    assert recorded == [("Termination50", None, None)]
    found = _afe_nodes(tmp_path, "Termination50")
    assert len(found) == 1
    assert (found[0] / "plots" / "impulse_response.png").is_file()
    _check_public_figures(tmp_path / "afe" / "Termination50" / "plots", found[0])


def test_draw_impulse_response_reads_project_device_and_forks_on_capacitance_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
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

    def fake_impulse_responses(
        chain_name, out, device=None, capacitance_pf=None, *, chain=None
    ):
        assert chain is not None
        recorded.append(capacitance_pf)
        return _write_fake_ir(Path(out), device)

    monkeypatch.setattr(draw_chain, "impulse_responses", fake_impulse_responses)

    assert main(["readout", "--draw", "impulse_response", str(folder)]) == 0
    assert recorded == [pytest.approx(12.34)]
    nodes_first = _afe_nodes(tmp_path, "Termination50")
    assert len(nodes_first) == 1

    # Rerunning with identical capacitance reuses the node (no extra call)
    assert main(["readout", "--draw", "impulse_response", str(folder)]) == 0
    assert len(recorded) == 1

    # Changing device capacitance forks a second node without overwriting the first
    content["capacitance_pF"] = 25.0
    device.write_text(json.dumps(content), encoding="utf-8")
    assert main(["readout", "--draw", "impulse_response", str(folder)]) == 0
    assert recorded == [pytest.approx(12.34), pytest.approx(25.0)]
    nodes_after = _afe_nodes(tmp_path, "Termination50")
    assert len(nodes_after) == 2
    assert nodes_first[0] in nodes_after
    (second,) = set(nodes_after) - set(nodes_first)
    _check_public_figures(tmp_path / "afe" / "Termination50" / "plots", second)
    assert (nodes_first[0] / "plots" / "impulse_response_HPK-Si-PiN.png").is_file()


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
    found = _afe_nodes(tmp_path, "Termination50")
    assert len(found) == 1
    assert (found[0] / "plots" / "schematic.png").is_file()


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

    # The drawing goes into a fingerprinted node under the folder run in.
    found = _afe_nodes(folder, "Termination50")
    assert len(found) == 1
    assert (found[0] / "plots" / "schematic.png").is_file()
    public = folder / "afe" / "Termination50" / "plots"
    _check_public_figures(public, found[0])


def test_draw_without_a_target_outside_an_experiment_names_the_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)

    with pytest.raises(SystemExit, match="give an experiment folder or a device"):
        main(["readout", "--draw", "schematic"])


def _override_experiment(tmp_path: Path, cf_farad: float = 2e-12) -> tuple[str, Path]:
    chain_name = "ChargeSensitiveCremat+Termination50"
    folder = _experiment(
        tmp_path,
        {
            "workflow": "signal",
            "device": "HPK-Si-PiN",
            "readout": {
                "amplifier": {
                    "name": chain_name,
                    "ChargeSensitiveCremat": {"Cf": cf_farad},
                    "Termination50": {"R1": 75.0},
                }
            },
        },
    )
    return chain_name, folder


def test_draw_object_override_updates_schematic_labels_and_forks_distinct_nodes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    chain_name, folder = _override_experiment(tmp_path, cf_farad=2e-12)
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
    nodes_2pf = _afe_nodes(tmp_path, chain_name)
    assert len(nodes_2pf) == 1
    bytes_2pf = (nodes_2pf[0] / "plots" / "schematic.png").read_bytes()

    # Overriding Cf to 3 pF forks a second node without overwriting the 2 pF node
    _, folder_3pf = _override_experiment(tmp_path, cf_farad=3e-12)
    texts.clear()
    assert main(["readout", "--draw", "schematic", str(folder_3pf)]) == 0
    assert "Cf\n3 pF" in texts
    nodes_both = _afe_nodes(tmp_path, chain_name)
    assert len(nodes_both) == 2
    (second,) = set(nodes_both) - set(nodes_2pf)
    _check_public_figures(tmp_path / "afe" / chain_name / "plots", second)
    assert (nodes_2pf[0] / "plots" / "schematic.png").read_bytes() == bytes_2pf


@pytest.mark.ngspice
def test_draw_object_override_updates_impulse_response(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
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
    nodes_ir = _afe_nodes(tmp_path, chain_name)
    assert len(nodes_ir) == 1
    assert (nodes_ir[0] / "plots" / "impulse_response.png").is_file()
    assert (nodes_ir[0] / "plots" / "impulse_response_HPK-Si-PiN.png").is_file()

    v_default = draw_chain.impulse_response(chain_name, draw_chain.BARE_PF)
    v_override = draw_chain.impulse_response(
        chain_name, draw_chain.BARE_PF, chain=captured_chains[0]
    )
    assert not np.allclose(v_default, v_override)
    assert float(np.max(np.abs(v_override))) < float(np.max(np.abs(v_default)))


def test_draw_repeated_stage_and_null_load_keeps_default_and_refuses_bad_address(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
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
        return _write_fake_ir(Path(out), device)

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
def test_draw_failures_refuse_clearly_without_touching_existing_nodes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad_amp, pattern: str
) -> None:
    monkeypatch.chdir(tmp_path)
    chain_name = (
        bad_amp["name"]
        if isinstance(bad_amp, dict)
        else "SantaCruz+Gali52+Termination50"
    )
    # First create a valid fingerprinted node and capture its exact contents
    good_folder = _experiment(
        tmp_path,
        {
            "workflow": "signal",
            "device": "HPK-Si-PiN",
            "readout": {"amplifier": chain_name},
        },
    )
    assert main(["readout", "--draw", "schematic", str(good_folder)]) == 0
    existing_nodes = _afe_nodes(tmp_path, chain_name)
    assert len(existing_nodes) == 1
    existing_png = existing_nodes[0] / "plots" / "schematic.png"
    sentinel_bytes = existing_png.read_bytes()

    bad_folder = _experiment(
        tmp_path,
        {
            "workflow": "signal",
            "device": "HPK-Si-PiN",
            "readout": {"amplifier": bad_amp},
        },
    )
    for mode in ("schematic", "impulse_response"):
        with pytest.raises(SystemExit, match=pattern):
            main(["readout", "--draw", mode, str(bad_folder)])
    assert existing_png.read_bytes() == sentinel_bytes
    assert _afe_nodes(tmp_path, chain_name) == existing_nodes
    assert not list((tmp_path / "afe" / chain_name / "nodes").glob("*.part"))


def test_draw_schematic_single_loadless_stage_overrides_and_rejects_bad_multistage_topology(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    bare_folder = _experiment(
        tmp_path,
        {
            "workflow": "signal",
            "device": "HPK-Si-PiN",
            "readout": {"amplifier": "SantaCruz"},
        },
    )
    assert main(["readout", "--draw", "schematic", str(bare_folder)]) == 0
    bare_nodes = _afe_nodes(tmp_path, "SantaCruz")
    assert len(bare_nodes) == 1

    # Valid null override on a single loadless stage matches the bare node ID
    null_folder = _experiment(
        tmp_path,
        {
            "workflow": "signal",
            "device": "HPK-Si-PiN",
            "readout": {"amplifier": {"name": "SantaCruz", "SantaCruz": {"R1": None}}},
        },
    )
    assert main(["readout", "--draw", "schematic", str(null_folder)]) == 0
    assert _afe_nodes(tmp_path, "SantaCruz") == bare_nodes

    # Numeric override on a single loadless stage renders updated label and forks a new node
    texts: list[str] = []
    orig_text = matplotlib.axes.Axes.text

    def spy_text(self, *args, **kwargs):
        if len(args) >= 3 and isinstance(args[2], str):
            texts.append(args[2])
        return orig_text(self, *args, **kwargs)

    monkeypatch.setattr(matplotlib.axes.Axes, "text", spy_text)
    override_folder = _experiment(
        tmp_path,
        {
            "workflow": "signal",
            "device": "HPK-Si-PiN",
            "readout": {"amplifier": {"name": "SantaCruz", "SantaCruz": {"R1": 500.0}}},
        },
    )
    assert main(["readout", "--draw", "schematic", str(override_folder)]) == 0
    assert "R1\n500 Ω" in texts
    assert len(_afe_nodes(tmp_path, "SantaCruz")) == 2

    # Invalid multi-part topology (load before stage) must still be refused
    bad_chain_folder = _experiment(
        tmp_path,
        {
            "workflow": "signal",
            "device": "HPK-Si-PiN",
            "readout": {"amplifier": "Termination50+SantaCruz"},
        },
    )
    with pytest.raises(SystemExit, match="load"):
        main(["readout", "--draw", "schematic", str(bad_chain_folder)])
    assert not (tmp_path / "afe" / "Termination50+SantaCruz").exists()


def test_draw_schematic_bad_layout_hint_fails_before_lock_leaving_no_lock_or_part(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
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
    cir_path = project / "components" / "afe" / "Termination50.cir"
    cir_path.parent.mkdir(parents=True)
    orig_cir = component_path("afe", "Termination50.cir").read_text(encoding="utf-8")
    cir_path.write_text(
        orig_cir.replace("R1 in 0 50", "R1 in 0 66 ; typo"), encoding="utf-8"
    )

    with pytest.raises(SystemExit, match="typo"):
        main(["readout", "--draw", "schematic", str(folder)])

    nodes_root = tmp_path / "afe" / "Termination50" / "nodes"
    assert not nodes_root.exists()


def test_draw_schematic_uses_single_read_snapshot_when_cir_changes_before_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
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
    cir_path = project / "components" / "afe" / "Termination50.cir"
    cir_path.parent.mkdir(parents=True)
    orig_cir = component_path("afe", "Termination50.cir").read_text(encoding="utf-8")
    cir_path.write_text(orig_cir.replace("R1 in 0 50", "R1 in 0 67"), encoding="utf-8")

    orig_lock = nodes.lock

    def mutating_lock(node_dir, wait=False):
        cir_path.write_text(
            orig_cir.replace("R1 in 0 50", "R1 in 0 68"), encoding="utf-8"
        )
        return orig_lock(node_dir, wait=wait)

    texts: list[str] = []
    orig_text = matplotlib.axes.Axes.text

    def spy_text(self, *args, **kwargs):
        if len(args) >= 3 and isinstance(args[2], str):
            texts.append(args[2])
        return orig_text(self, *args, **kwargs)

    monkeypatch.setattr(nodes, "lock", mutating_lock)
    monkeypatch.setattr(matplotlib.axes.Axes, "text", spy_text)

    assert main(["readout", "--draw", "schematic", str(folder)]) == 0
    found = _afe_nodes(tmp_path, "Termination50")
    assert len(found) == 1
    record = json.loads((found[0] / "node.json").read_text(encoding="utf-8"))
    assert record["inputs"]["amplifier"]["load"]["elements"]["R1"][
        "ohm"
    ] == pytest.approx(67.0)
    assert "R1\n67 Ω" in texts
    assert "R1\n68 Ω" not in texts


@pytest.mark.ngspice
def test_draw_impulse_response_uses_single_read_snapshot_when_cir_changes_before_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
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
    cir_path = project / "components" / "afe" / "Termination50.cir"
    cir_path.parent.mkdir(parents=True)
    orig_cir = component_path("afe", "Termination50.cir").read_text(encoding="utf-8")
    cir_path.write_text(orig_cir.replace("R1 in 0 50", "R1 in 0 67"), encoding="utf-8")

    orig_lock = nodes.lock
    solved_ohms: list[float] = []
    solved_peaks: list[float] = []
    orig_ir = draw_chain.impulse_response

    def mutating_lock(node_dir, wait=False):
        cir_path.write_text(
            orig_cir.replace("R1 in 0 50", "R1 in 0 68"), encoding="utf-8"
        )
        return orig_lock(node_dir, wait=wait)

    def spy_ir(chain_name, capacitance_pf, *args, chain=None, **kwargs):
        assert chain is not None
        solved_ohms.append(float(chain["load"]["elements"]["R1"]["ohm"]))
        waveform = orig_ir(chain_name, capacitance_pf, *args, chain=chain, **kwargs)
        solved_peaks.append(float(np.max(np.abs(waveform))))
        return waveform

    monkeypatch.setattr(nodes, "lock", mutating_lock)
    monkeypatch.setattr(draw_chain, "impulse_response", spy_ir)

    assert main(["readout", "--draw", "impulse_response", str(folder)]) == 0
    found = _afe_nodes(tmp_path, "Termination50")
    assert len(found) == 1
    record = json.loads((found[0] / "node.json").read_text(encoding="utf-8"))
    assert record["inputs"]["amplifier"]["load"]["elements"]["R1"][
        "ohm"
    ] == pytest.approx(67.0)
    assert solved_ohms == [pytest.approx(67.0), pytest.approx(67.0)]
    # Peak on 67 Ohm bare load matches 67/50 * peak(50 Ohm) and differs from 68 Ohm
    peak_50 = float(np.max(np.abs(orig_ir("Termination50", draw_chain.BARE_PF))))
    assert solved_peaks[0] == pytest.approx(peak_50 * (67.0 / 50.0), rel=1e-2)
    assert abs(solved_peaks[0] - peak_50 * (68.0 / 50.0)) > 0.005 * peak_50


def test_draw_impulse_response_sanitizes_device_name_with_slash_in_filename_and_stdout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    project = tmp_path / "proj"
    folder = project / "signal"
    folder.mkdir(parents=True)
    (folder / "config.json").write_text(
        json.dumps(
            {
                "workflow": "signal",
                "device": "HPK-Slash",
                "readout": {"amplifier": "Termination50"},
            }
        ),
        encoding="utf-8",
    )
    content = json.loads(device_file("HPK-Si-PiN").read_text(encoding="utf-8"))
    content["det_name"] = "HPK/Si-PiN"
    dev_file = project / "components" / "device" / "HPK-Slash.json"
    dev_file.parent.mkdir(parents=True)
    dev_file.write_text(json.dumps(content), encoding="utf-8")

    def fake_ir(chain_name, out, device=None, capacitance_pf=None, *, chain=None):
        assert device == "HPK/Si-PiN"
        return _write_fake_ir(Path(out), device)

    monkeypatch.setattr(draw_chain, "impulse_responses", fake_ir)
    assert main(["readout", "--draw", "impulse_response", str(folder)]) == 0
    found = _afe_nodes(tmp_path, "Termination50")
    assert len(found) == 1
    plots_dir = found[0] / "plots"
    flat_png = plots_dir / "impulse_response_HPK_Si-PiN.png"
    assert flat_png.is_file()
    assert not any(p.is_dir() for p in plots_dir.iterdir())
    out_text = capsys.readouterr().out
    assert (
        f"raser: wrote {found[0].parent.parent / 'plots' / flat_png.name}" in out_text
    )


def test_draw_impulse_response_handles_device_without_capacitance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    folder = _experiment(
        tmp_path,
        {
            "workflow": "signal",
            "device": "3d_column_series",
            "readout": {"amplifier": "Termination50"},
        },
    )
    recorded: list[tuple[object, object]] = []

    def fake_ir(chain_name, out, device=None, capacitance_pf=None, *, chain=None):
        recorded.append((device, capacitance_pf))
        return _write_fake_ir(Path(out), device)

    monkeypatch.setattr(draw_chain, "impulse_responses", fake_ir)
    assert main(["readout", "--draw", "impulse_response", str(folder)]) == 0
    assert recorded == [("3d_column_series", None)]
    found = _afe_nodes(tmp_path, "Termination50")
    assert len(found) == 1
    assert (found[0] / "plots" / "impulse_response_3d_column_series.png").is_file()


@pytest.mark.parametrize(
    ("hint", "pattern"),
    [
        ("down 0", "non-zero"),
        ("down nan", "finite"),
        ("down inf", "finite"),
    ],
)
def test_draw_schematic_numeric_bad_layout_hints_fail_before_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hint: str, pattern: str
) -> None:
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
    cir_path = project / "components" / "afe" / "Termination50.cir"
    cir_path.parent.mkdir(parents=True)
    orig_cir = component_path("afe", "Termination50.cir").read_text(encoding="utf-8")
    cir_path.write_text(
        orig_cir.replace("R1 in 0 50", f"R1 in 0 66 ; {hint}"), encoding="utf-8"
    )

    lock_calls = 0
    orig_lock = nodes.lock

    def spy_lock(node_dir, wait=False):
        nonlocal lock_calls
        lock_calls += 1
        return orig_lock(node_dir, wait=wait)

    monkeypatch.setattr(nodes, "lock", spy_lock)
    with pytest.raises(SystemExit, match=pattern):
        main(["readout", "--draw", "schematic", str(folder)])

    assert lock_calls == 0
    assert not (tmp_path / "afe" / "Termination50").exists()


def test_draw_schematic_allows_zero_shift_hint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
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
    cir_path = project / "components" / "afe" / "Termination50.cir"
    cir_path.parent.mkdir(parents=True)
    orig_cir = component_path("afe", "Termination50.cir").read_text(encoding="utf-8")
    cir_path.write_text(
        orig_cir.replace("R1 in 0 50", "R1 in 0 66 ; down 2, shift right 0"),
        encoding="utf-8",
    )
    assert main(["readout", "--draw", "schematic", str(folder)]) == 0
    found = _afe_nodes(tmp_path, "Termination50")
    assert len(found) == 1
    assert (found[0] / "plots" / "schematic.png").is_file()


@pytest.mark.ngspice
def test_draw_impulse_response_truncates_overlong_device_name_without_enametoolong(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    project = tmp_path / "proj"
    folder = project / "signal"
    folder.mkdir(parents=True)
    (folder / "config.json").write_text(
        json.dumps(
            {
                "workflow": "signal",
                "device": "HPK-Long",
                "readout": {"amplifier": "Termination50"},
            }
        ),
        encoding="utf-8",
    )
    long_name = "HPK-" + "A" * 235
    content = json.loads(device_file("HPK-Si-PiN").read_text(encoding="utf-8"))
    content["det_name"] = long_name
    dev_file = project / "components" / "device" / "HPK-Long.json"
    dev_file.parent.mkdir(parents=True)
    dev_file.write_text(json.dumps(content), encoding="utf-8")

    assert main(["readout", "--draw", "impulse_response", str(folder)]) == 0
    found = _afe_nodes(tmp_path, "Termination50")
    assert len(found) == 1
    stem = draw_chain.device_figure_stem(long_name)
    assert len(f"{stem}.png".encode("utf-8")) <= draw_chain.MAX_DEVICE_STEM_BYTES + 4
    png_path = found[0] / "plots" / f"{stem}.png"
    pdf_path = found[0] / "plots" / f"{stem}.pdf"
    assert png_path.is_file()
    assert pdf_path.is_file()
    assert not list((tmp_path / "afe" / "Termination50" / "nodes").glob("*.part"))
    assert (
        f"raser: wrote {found[0].parent.parent / 'plots' / png_path.name}"
        in capsys.readouterr().out
    )


@pytest.mark.parametrize(
    "extra",
    [
        ["--seed", "3"],
        ["-s", "2"],
        ["-mem", "2"],
    ],
)
def test_default_draw_matches_explicit_schematic_with_separated_options(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra: list[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    assert main(["readout", "--draw", "schematic", "HPK-Si-PiN", *extra]) == 0
    explicit_nodes = _afe_nodes(tmp_path, "SantaCruz+Gali52+Termination50")
    assert len(explicit_nodes) == 1

    assert main(["readout", "--draw", "HPK-Si-PiN", *extra]) == 0
    assert _afe_nodes(tmp_path, "SantaCruz+Gali52+Termination50") == explicit_nodes

    assert main(["readout", "--draw=HPK-Si-PiN", *extra]) == 0
    assert _afe_nodes(tmp_path, "SantaCruz+Gali52+Termination50") == explicit_nodes


def test_readout_draw_rejects_invalid_mode_before_target_and_documents_optional_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as stopped:
        main(["readout", "--draw", "unsupported", "HPK-Si-PiN"])
    assert stopped.value.code == 2
    assert "invalid choice: 'unsupported'" in capsys.readouterr().err

    with pytest.raises(SystemExit) as helped:
        main(["readout", "--help"])
    assert helped.value.code == 0
    help_text = capsys.readouterr().out
    assert "--draw [MODE]" in help_text
    assert "raser readout --draw HPK-Si-PiN" in help_text


def test_schematic_connects_sensor_and_amplifier_ports(tmp_path, monkeypatch):
    """Follow the wires from the detector to the actual in/out nodes."""
    monkeypatch.chdir(tmp_path)
    chain = "SantaCruz+Gali52+Termination50"
    folder = _experiment(
        tmp_path,
        {
            "workflow": "signal",
            "device": "HPK-Si-PiN",
            "readout": {"amplifier": chain},
        },
    )
    save = draw_chain.figures.save
    figures = []

    def capture(figure, *args):
        figures.append(figure)
        return save(figure, *args)

    monkeypatch.setattr(draw_chain.figures, "save", capture)
    assert main(["readout", "--draw", "schematic", str(folder)]) == 0
    (axis,) = figures[0].axes
    assert not axis.images
    assert not axis.tables
    wires = [line.get_xydata() for line in axis.lines if line.get_gid() == "interstage"]
    assert len(wires) == 3
    # SantaCruz rises one grid step. Gali52 has level input and output.
    np.testing.assert_allclose(wires[1][0] - wires[0][-1], [8, 1])
    np.testing.assert_allclose(wires[2][0] - wires[1][-1], [8, 0])
    for wire in wires:
        assert wire[0, 0] < wire[-1, 0]
        assert wire[0, 1] == wire[-1, 1]
    labels = {text.get_text() for text in axis.texts}
    assert {"I_ind", "C_det", "SantaCruz", "Gali52", "Termination50"} <= labels

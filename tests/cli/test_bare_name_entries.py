"""Every command that takes a bare name finds its project the same way before
it reads anything: ./<name>, copied from the built-in template of that name
when it is not there, and an error naming the templates when the name is
neither."""

from __future__ import annotations

from pathlib import Path

import pytest

from raser.cli.raser import main
from raser.stages.readout import _network_settings
from raser.supports import paths


def test_a_stage_command_on_an_application_template_copies_and_runs_it(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Red if the stage command checks the name as a device first and so
    # never reaches the template of an application.
    here = Path.cwd()
    assert main(["current", "bmos", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert out.startswith(f"{here / 'bmos'}: a new project, from the built-in template bmos: config.json\n")
    assert (here / "bmos" / "config.json").read_bytes() == (paths.TEMPLATES / "bmos" / "config.json").read_bytes()
    assert not (here / "bmos" / "signal").exists()


def test_a_stage_command_on_a_name_of_no_project_and_no_template_names_the_templates() -> None:
    # Red if the stage command tells of devices and not of the templates.
    with pytest.raises(SystemExit) as raised:
        main(["current", "NoSuchDevice", "--dry-run"])
    message = str(raised.value)
    assert f"{Path.cwd() / 'NoSuchDevice'}: no such project, and NoSuchDevice is no built-in template" in message
    assert ", ".join(paths.template_names()) in message
    assert not (Path.cwd() / "NoSuchDevice").exists()


def test_a_stage_command_runs_the_signal_of_a_project_that_has_only_its_own_device() -> None:
    # Red if the stage command looks the name up as a device before it
    # takes the project ./<name>, whose device is its own.
    here = Path.cwd()
    own = here / "own"
    (own / "components" / "device").mkdir(parents=True)
    (own / "components" / "device" / "own.json").write_text(
        (paths.PACKAGE_ROOT / "components" / "device" / "HPK-Si-PiN.json").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (own / "signal").mkdir()
    (own / "signal" / "config.json").write_bytes((paths.TEMPLATES / "HPK-Si-PiN" / "signal" / "config.json").read_bytes())
    assert main(["current", "own", "--dry-run"]) == 0


def test_the_network_of_a_template_name_reads_the_amplifier_of_the_template() -> None:
    # Red if the network drawing reads the signal of ./<name> before the
    # template is copied there, and finds no amplifier.
    name = "Virtual-HEPHY-SiC-AC-LGAD"
    settings = _network_settings(name, {})
    assert settings["amplifier"] == "SantaCruz+Gali52+Termination50"
    assert settings["project"] == Path.cwd() / name
    assert (Path.cwd() / name / "signal" / "config.json").is_file()


@pytest.mark.devsim
def test_drawing_the_mesh_of_a_template_name_copies_the_template_first(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Red if the drawing makes ./<name>/plots without the template, so that
    # a later run of the name finds ./<name> and never copies it.
    monkeypatch.setenv("MPLBACKEND", "Agg")
    here = Path.cwd()
    assert main(["field", "--draw", "HPK-Si-PiN"]) == 0
    assert (
        f"{here / 'HPK-Si-PiN'}: a new project, from the built-in template HPK-Si-PiN: "
        "field/config.json, signal/config.json, timeres/config.json, "
        "timeres-coincidence/config.json, timeres-ref/config.json\n"
    ) in capsys.readouterr().out
    (mesh_check_json,) = (here / "HPK-Si-PiN" / "field" / "mesh_check").glob(
        "*/node.json"
    )
    assert (mesh_check_json.parent / "plots" / "mesh_doping.png").is_file()
    assert not (mesh_check_json.parent / "plots" / "mesh.png").exists()
    assert not (here / "HPK-Si-PiN" / "plots").exists()
    assert (here / "HPK-Si-PiN" / "signal" / "config.json").is_file()


def test_drawing_the_device_of_a_template_name_copies_the_template_first(monkeypatch: pytest.MonkeyPatch) -> None:
    # Red if the drawing makes ./<name>/device_draw without the template.
    monkeypatch.setenv("MPLBACKEND", "Agg")
    here = Path.cwd()
    assert main(["device", "--draw", "HPK-Si-PiN"]) == 0
    (device_draw_json,) = (here / "HPK-Si-PiN" / "device_draw").glob("*/node.json")
    assert (device_draw_json.parent / "plots" / "doping.png").is_file()
    assert not (here / "HPK-Si-PiN" / "plots").exists()
    assert (here / "HPK-Si-PiN" / "signal" / "config.json").is_file()


def test_drawing_a_library_device_of_no_template_makes_only_its_plots(monkeypatch: pytest.MonkeyPatch) -> None:
    # Red if a device of the library with no template is refused, or given
    # a project it has no template for.
    monkeypatch.setenv("MPLBACKEND", "Agg")
    here = Path.cwd()
    assert main(["device", "--draw", "Su2020-Diamond"]) == 0
    assert sorted(path.name for path in (here / "Su2020-Diamond").iterdir()) == [
        "device_draw"
    ]

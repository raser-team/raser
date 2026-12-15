from __future__ import annotations

import json
from pathlib import Path

import pytest

from raser.cli.raser import main
from raser.core.device.build_device import device_file
from raser.lifecycle import new as new_command
from raser.supports import paths

TEMPLATES_ROOT = Path(__file__).resolve().parents[2] / "src" / "raser" / "templates"


@pytest.fixture
def templates(monkeypatch: pytest.MonkeyPatch) -> Path:
    """The built-in templates of the source tree, which tests/conftest.py hides."""
    monkeypatch.setattr(paths, "TEMPLATES", TEMPLATES_ROOT)
    return TEMPLATES_ROOT


def test_a_new_project_is_a_copy_of_its_template_that_changes_on_its_own(
    tmp_path: Path, templates: Path
) -> None:
    # Red if `new` links to the template in place of copying it (a change of
    # one then changes the other), or leaves out one of its files.
    source = templates / "HPK-Si-PiN"
    target = tmp_path / "work" / "my-PiN"

    assert main(["new", "--from", "HPK-Si-PiN", str(target)]) == 0

    copied = sorted(str(path.relative_to(target)) for path in target.rglob("*") if path.is_file())
    assert copied == sorted(str(path.relative_to(source)) for path in source.rglob("*") if path.is_file())
    assert not any(path.is_symlink() for path in target.rglob("*"))
    text = (source / "signal" / "config.json").read_text()
    assert (target / "signal" / "config.json").read_text() == text

    (target / "signal" / "config.json").write_text("{}")
    assert (source / "signal" / "config.json").read_text() == text

    with pytest.raises(SystemExit, match="is there already"):
        new_command.new("HPK-Si-PiN", target)


def test_an_unknown_template_is_refused_with_the_list_of_templates(
    tmp_path: Path, templates: Path
) -> None:
    with pytest.raises(SystemExit) as caught:
        main(["new", "--from", "HPK-Si-PIN", str(tmp_path / "p")])

    assert str(caught.value) == (
        "raser new --from HPK-Si-PIN: no such built-in template; the templates are "
        + ", ".join(sorted(path.name for path in templates.iterdir() if path.is_dir()))
    )
    assert not (tmp_path / "p").exists()


def test_a_renamed_copy_of_a_template_reads_its_own_device_file_else_the_device_its_experiments_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, templates: Path
) -> None:
    # Red if the device of a project is looked up in the components by the
    # name of the project alone.
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)
    new_command.new("HPK-Si-PiN", tmp_path / "my-PiN")

    assert device_file("my-PiN") == paths.DEFAULT_COMPONENT_ROOT / "device" / "HPK-Si-PiN.json"

    (tmp_path / "my-PiN" / "device.json").write_text(
        json.dumps({"det_name": "HPK-Si-PiN", "bias": {"voltage": -200}})
    )
    assert device_file("my-PiN") == tmp_path / "my-PiN" / "device.json"
    assert json.loads(device_file("my-PiN").read_text())["bias"]["voltage"] == -200


def test_new_onto_a_dangling_link_behind_a_missing_folder(templates, tmp_path, monkeypatch):
    # Red if missing/../dangling resolves through the link and the project
    # is made where it points.
    monkeypatch.chdir(tmp_path)
    Path("outside").mkdir()
    Path("dangling").symlink_to(tmp_path / "outside" / "new")
    with pytest.raises(SystemExit, match="is there already"):
        main(["new", "--from", "bmos", "missing/../dangling"])
    assert not Path("outside/new").exists()

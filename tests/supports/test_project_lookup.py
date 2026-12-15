from __future__ import annotations

from pathlib import Path

import pytest

from raser.supports import paths
from raser.supports.components import load_component


def test_a_project_named_by_its_name_is_taken_from_work_then_examples_then_the_current_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Red if the name is looked up in work/ alone, or in another order.
    work, examples, here = tmp_path / "work", tmp_path / "examples", tmp_path / "here"
    monkeypatch.setenv("RASER_WORK_PATH", str(work))
    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)
    monkeypatch.setattr(paths, "examples_root", lambda: examples)
    here.mkdir()
    monkeypatch.chdir(here)

    (here / "HPK-Si-PiN").mkdir()
    assert paths.infer_project_root("HPK-Si-PiN") == here / "HPK-Si-PiN"
    (examples / "HPK-Si-PiN").mkdir(parents=True)
    assert paths.infer_project_root("HPK-Si-PiN") == examples / "HPK-Si-PiN"
    (work / "HPK-Si-PiN").mkdir(parents=True)
    assert paths.infer_project_root("HPK-Si-PiN") == work / "HPK-Si-PiN"
    # A name that no project has: work/<name>, where its first run makes it.
    assert paths.infer_project_root("NJU-PiN") == work / "NJU-PiN"


@pytest.mark.parametrize(
    ("written", "is_path"),
    [
        ("HPK-Si-PiN", False),
        ("./HPK-Si-PiN", True),
        ("../HPK-Si-PiN", True),
        ("HPK-Si-PiN/", True),
        ("/tmp/HPK-Si-PiN", True),
        ("HPK-Si-PiN.json", True),
        ("..", True),
        (".", True),
        # a dot that is no extension, and a / inside: names
        ("SICAR-1.4-PiN", False),
        ("./SICAR-1.4-PiN.json", True),
        ("SICAR-1.4-PiN.JSON", True),
        ("decay/Sr90", False),
        ("work/HPK-Si-PiN", False),
        # the home folder, written with ~: paths
        ("~/x", True),
        ("~", True),
        # what is not a string is a path
        (Path("x"), True),
    ],
)
def test_a_name_written_as_a_path_is_told_from_a_bare_name(written: str | Path, is_path: bool) -> None:
    # Red if ./ or a closing / is dropped, as Path drops them, before the
    # test; red if any suffix, .4-PiN, makes a path, or if a / inside does.
    assert paths.is_path_input(written) is is_path


@pytest.fixture
def package(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The components of the package, holding the device SICAR-1.4-PiN, and
    a current folder with a project outside the repository."""
    root = tmp_path / "package"
    (root / "device").mkdir(parents=True)
    (root / "device" / "SICAR-1.4-PiN.json").write_text('{"det_name": "package"}', encoding="utf-8")
    monkeypatch.setattr(paths, "DEFAULT_COMPONENT_ROOT", root)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path / "project"))
    monkeypatch.delenv("RASER_COMPONENT_PATH", raising=False)
    monkeypatch.delenv("RASER_CALL_PATH", raising=False)
    return root


# Red before: SICAR-1.4-PiN was taken for a path, ./SICAR-1.4-PiN, not found.
def test_a_name_with_a_dot_is_found_among_the_components(package: Path) -> None:
    path, device = load_component("device", "SICAR-1.4-PiN")

    assert path == package / "device" / "SICAR-1.4-PiN.json"
    assert device["det_name"] == "package"


# Red if the project's components/ come after the package's.
def test_a_component_of_the_project_takes_the_place_of_that_of_the_package(
    package: Path, tmp_path: Path
) -> None:
    own = tmp_path / "project" / "components" / "device" / "SICAR-1.4-PiN.json"
    own.parent.mkdir(parents=True)
    own.write_text('{"det_name": "project"}', encoding="utf-8")

    path, device = load_component("device", "SICAR-1.4-PiN")

    assert path == own
    assert device["det_name"] == "project"


# Red before: some/dir was a path, the folder some/dir of the current folder
# even when work/ has a project of that name.
def test_a_project_written_with_a_slash_inside_is_a_name_and_with_dot_slash_a_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work, here = tmp_path / "work", tmp_path / "here"
    monkeypatch.setenv("RASER_WORK_PATH", str(work))
    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)
    monkeypatch.delenv("RASER_CALL_PATH", raising=False)
    monkeypatch.setattr(paths, "examples_root", lambda: tmp_path / "examples")
    (here / "some" / "dir").mkdir(parents=True)
    monkeypatch.chdir(here)

    assert paths.infer_project_root("some/dir") == here / "some" / "dir"
    (work / "some" / "dir").mkdir(parents=True)
    assert paths.infer_project_root("some/dir") == work / "some" / "dir"
    assert paths.infer_project_root("./some/dir") == here / "some" / "dir"

from __future__ import annotations

import hashlib
import os
import shutil
import threading
import zipfile
from pathlib import Path

import pytest

from raser.cli.raser import main
from raser.supports import paths
from raser.supports.components import load_component


TEMPLATES = Path(__file__).resolve().parents[2] / "src" / "raser" / "templates"


def _read_only_templates(root: Path) -> Path:
    """A copy of the built-in templates that cannot be written, as in an
    installed package owned by another user."""
    shutil.copytree(TEMPLATES, root)
    for folder, _, names in os.walk(root):
        for name in names:
            os.chmod(Path(folder, name), 0o444)
    for folder, _, _ in os.walk(root, topdown=False):
        os.chmod(folder, 0o555)
    return root


def _digests(root: Path) -> dict[str, str]:
    return {
        str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_a_bare_name_is_the_project_in_the_current_folder_and_nowhere_else(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Red if the name is looked up anywhere but ./<name>.
    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)
    monkeypatch.setattr(paths, "TEMPLATES", TEMPLATES)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "mine").mkdir()
    assert paths.infer_project_root("mine") == tmp_path / "mine"
    assert paths.project_of("HPK-Si-PiN") == tmp_path / "HPK-Si-PiN"
    assert not (tmp_path / "HPK-Si-PiN").exists()  # project_of only looks


def test_the_first_run_of_a_template_name_copies_the_template_byte_for_byte(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Red if the template is not copied, copied in part, or changed on the way.
    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)
    monkeypatch.setattr(paths, "TEMPLATES", TEMPLATES)
    here = tmp_path / "here"
    here.mkdir()
    monkeypatch.chdir(here)

    assert paths.infer_project_root("HPK-Si-PiN") == here / "HPK-Si-PiN"
    assert _digests(here / "HPK-Si-PiN") == _digests(TEMPLATES / "HPK-Si-PiN")
    assert set(_digests(here / "HPK-Si-PiN")) == {
        "field/config.json",
        "signal/config.json",
        "timeres/config.json",
        "timeres-coincidence/config.json",
        "timeres-ref/config.json",
    }
    out = capsys.readouterr().out
    assert out == (
        f"{here / 'HPK-Si-PiN'}: a new project, from the built-in template HPK-Si-PiN: "
        "field/config.json, signal/config.json, timeres/config.json, "
        "timeres-coincidence/config.json, timeres-ref/config.json\n"
    )


def test_an_existing_project_of_a_template_name_is_not_overwritten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Red if a project that is there gets the template copied over it.
    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)
    monkeypatch.setattr(paths, "TEMPLATES", TEMPLATES)
    monkeypatch.chdir(tmp_path)
    edited = tmp_path / "HPK-Si-PiN" / "signal" / "config.json"
    edited.parent.mkdir(parents=True)
    edited.write_text('{"edited": true}\n')

    assert paths.infer_project_root("HPK-Si-PiN") == tmp_path / "HPK-Si-PiN"
    assert edited.read_text() == '{"edited": true}\n'
    assert sorted(_digests(tmp_path / "HPK-Si-PiN")) == ["signal/config.json"]
    assert capsys.readouterr().out == ""


def test_running_a_template_name_writes_nothing_where_the_templates_are_installed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Red if the copy writes into, or beside, the template it reads.
    templates = _read_only_templates(tmp_path / "site-packages" / "raser" / "templates")
    before = _digests(templates.parent)
    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)
    monkeypatch.setattr(paths, "TEMPLATES", templates)
    here = tmp_path / "here"
    here.mkdir()
    monkeypatch.chdir(here)
    try:
        assert main(["signal", "HPK-Si-PiN", "--dry-run"]) == 0
        assert main(["bmos", "--dry-run"]) == 0
    finally:
        for folder, _, _ in os.walk(templates):
            os.chmod(folder, 0o755)
    assert _digests(templates.parent) == before
    assert sorted(path.name for path in (tmp_path / "site-packages" / "raser").iterdir()) == ["templates"]
    assert (here / "HPK-Si-PiN" / "signal" / "config.json").is_file()
    assert (here / "bmos" / "config.json").is_file()


def test_a_name_that_is_neither_a_project_nor_a_template_names_the_templates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Red if an unknown name is made a project silently or the error hides the templates.
    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)
    monkeypatch.setattr(paths, "TEMPLATES", TEMPLATES)
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as raised:
        paths.infer_project_root("NoSuchDevice")
    message = str(raised.value)
    assert f"{tmp_path / 'NoSuchDevice'}: no such project" in message
    for name in paths.template_names():
        assert name in message
    assert "raser new --from <template> NoSuchDevice" in message
    assert not (tmp_path / "NoSuchDevice").exists()


def test_new_from_copies_a_template_read_from_a_package_without_a_source_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Red if raser new --from reads the templates through the file system of
    # a source tree instead of the resources of the installed package (here a
    # zip, as a zipped package is read).
    archive = tmp_path / "raser.zip"
    with zipfile.ZipFile(archive, "w") as zipped:
        for path in sorted(TEMPLATES.rglob("*")):
            if path.is_file():
                zipped.write(path, "raser/templates/" + path.relative_to(TEMPLATES).as_posix())
    monkeypatch.setattr(paths, "TEMPLATES", zipfile.Path(archive, "raser/templates/"))
    monkeypatch.setattr(paths, "REPO_ROOT", None)
    monkeypatch.chdir(tmp_path)

    assert main(["new", "--from", "HPK-Si-PiN", "p1"]) == 0
    assert _digests(tmp_path / "p1") == _digests(TEMPLATES / "HPK-Si-PiN")
    with pytest.raises(SystemExit, match="the templates are HPK-Si-PiN, NJU-PiN, .*telescope"):
        main(["new", "--from", "nope", "p2"])
    assert not (tmp_path / "p2").exists()


@pytest.mark.parametrize(
    ("written", "is_path"),
    [
        ("HPK-Si-PiN", False),
        ("./HPK-Si-PiN", True),
        ("../HPK-Si-PiN", True),
        ("HPK-Si-PiN/", True),
        ("/tmp/HPK-Si-PiN", True),
        ("HPK-Si-PiN.json", True),
        ("SICAR-1.4-PiN", False),
        ("./SICAR-1.4-PiN", True),
        ("SICAR-1.4-PiN.json", True),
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


def test_a_copy_broken_off_leaves_no_project_and_the_next_run_copies_it_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Red if a copy broken off between two files leaves ./<name> with part
    # of the template, which every later run takes as the project.
    monkeypatch.chdir(tmp_path)
    written = []
    write_bytes = Path.write_bytes

    def breaks_at_the_second_file(self: Path, data: bytes) -> int:
        written.append(self)
        if len(written) == 2:
            raise OSError("the disk is full")
        return write_bytes(self, data)

    monkeypatch.setattr(Path, "write_bytes", breaks_at_the_second_file)
    with pytest.raises(OSError, match="the disk is full"):
        paths.named_project("HPK-Si-PiN")
    assert sorted(path.name for path in tmp_path.iterdir()) == []

    monkeypatch.setattr(Path, "write_bytes", write_bytes)
    assert paths.named_project("HPK-Si-PiN") == tmp_path / "HPK-Si-PiN"
    assert _digests(tmp_path / "HPK-Si-PiN") == _digests(TEMPLATES / "HPK-Si-PiN")


def test_two_first_runs_at_once_copy_the_template_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Red if two runs that both find no ./<name> both copy into it and both
    # tell of a new project.
    monkeypatch.chdir(tmp_path)
    both_looked = threading.Barrier(2)
    first = threading.local()
    write_bytes = Path.write_bytes

    def waits_for_the_other(self: Path, data: bytes) -> int:
        if not getattr(first, "passed", False):
            first.passed = True
            both_looked.wait(timeout=10)
        return write_bytes(self, data)

    monkeypatch.setattr(Path, "write_bytes", waits_for_the_other)
    found, failed = [], []

    def run() -> None:
        try:
            found.append(paths.named_project("HPK-Si-PiN"))
        except BaseException as error:  # noqa: BLE001 - reported below
            failed.append(error)

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert failed == []
    assert found == [tmp_path / "HPK-Si-PiN"] * 2
    assert capsys.readouterr().out.count("a new project") == 1
    assert _digests(tmp_path / "HPK-Si-PiN") == _digests(TEMPLATES / "HPK-Si-PiN")
    assert sorted(path.name for path in tmp_path.iterdir()) == ["HPK-Si-PiN"]


def test_new_refuses_a_project_inside_the_templates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Red if raser new --from writes a project where the templates are
    # installed, which then lists it as one more template.
    templates = tmp_path / "site-packages" / "raser" / "templates"
    shutil.copytree(TEMPLATES, templates)
    monkeypatch.setattr(paths, "TEMPLATES", templates)
    names = paths.template_names()
    with pytest.raises(SystemExit, match="is in the built-in templates"):
        main(["new", "--from", "bmos", str(templates / "another")])
    assert paths.template_names() == names
    assert not (templates / "another").exists()


def test_a_bare_name_whose_folder_links_into_the_templates_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Red if ./<name>, a link to a template, is taken as the project and its
    # runs write their locks and results into the installed template.
    templates = tmp_path / "site-packages" / "raser" / "templates"
    shutil.copytree(TEMPLATES, templates)
    monkeypatch.setattr(paths, "TEMPLATES", templates)
    here = tmp_path / "here"
    here.mkdir()
    monkeypatch.chdir(here)
    (here / "bmos").symlink_to(templates / "bmos")
    before = _digests(templates)
    with pytest.raises(SystemExit, match="is in the built-in templates"):
        main(["bmos", "--dry-run"])
    assert _digests(templates) == before
    assert sorted(path.name for path in (templates / "bmos").iterdir()) == ["config.json"]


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


# Under D12 + #147: `some/dir` is classified as a name (`is_path_input` False) and
# resolved relative to the calling folder via `named_project`; `./some/dir` is a path.
def test_a_project_written_with_a_slash_inside_is_a_name_and_with_dot_slash_a_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    here = tmp_path / "here"
    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)
    monkeypatch.delenv("RASER_CALL_PATH", raising=False)
    (here / "some" / "dir").mkdir(parents=True)
    monkeypatch.chdir(here)

    assert not paths.is_path_input("some/dir")
    assert paths.is_path_input("./some/dir")
    assert paths.infer_project_root("some/dir") == here / "some" / "dir"
    assert paths.infer_project_root("./some/dir") == (here / "some" / "dir").resolve()

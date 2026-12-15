"""The built-in templates are only read: raser checks where it writes, not
where it chose the project, so no way of reaching a template writes into it."""

from __future__ import annotations

import os
import shutil
import stat
from pathlib import Path

import pytest

from raser.cli.raser import main
from raser.lifecycle import nodes
from raser.lifecycle import status
from raser.lifecycle import workflow
from raser.lifecycle.new import new
from raser.supports import paths


@pytest.fixture(autouse=True)
def templates(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for key in ("RASER_PROJECT_PATH", "RASER_CALL_PATH"):
        monkeypatch.delenv(key, raising=False)
    copy = shutil.copytree(paths.TEMPLATES, tmp_path / "pkg" / "templates")
    monkeypatch.setattr(paths, "TEMPLATES", copy)
    return copy


def files(root):
    return sorted(str(p.relative_to(root)) for p in root.rglob("*"))


def test_current_on_a_link_into_the_templates(templates):
    # Red if a stage command takes ./bmos, a link to the template, for its
    # experiment and plans its runs and lock in the installed template.
    Path("bmos").symlink_to(templates / "bmos")
    before = files(templates)
    with pytest.raises(SystemExit, match="built-in templates"):
        main(["current", "bmos", "--dry-run"])
    assert files(templates) == before


def test_device_draw_with_plots_linked_into_the_templates(templates):
    # Red if the drawing checks only the project and writes its figures
    # through a device_draw link into the template.
    Path("HPK-Si-PiN").mkdir()
    Path("HPK-Si-PiN/device_draw").symlink_to(templates / "HPK-Si-PiN")
    before = files(templates)
    with pytest.raises(SystemExit, match="built-in templates"):
        main(["device", "--draw", "HPK-Si-PiN"])
    assert files(templates) == before


def test_an_application_run_inside_the_templates(templates, monkeypatch):
    # Red if an application run in the template folder itself, its current
    # experiment, takes it and writes there.
    monkeypatch.chdir(templates / "bmos")
    before = files(templates)
    with pytest.raises(SystemExit, match="built-in templates"):
        main(["bmos", "--dry-run"])
    assert files(templates) == before


def test_a_copy_has_the_mode_of_a_folder_made_with_mkdir():
    # Red if the copy keeps the 0700 of a mkdtemp folder.
    Path("made").mkdir()
    new("bmos", "copied")
    assert stat.S_IMODE(os.stat("copied").st_mode) == stat.S_IMODE(
        os.stat("made").st_mode
    )


def test_a_link_that_wins_the_race_into_the_templates_is_refused(
    templates, monkeypatch
):
    # Red if a target that appears before the rename is taken as it is,
    # though it is a link into the templates.
    rename = os.rename

    def race(src, dst):
        Path(dst).symlink_to(templates / "bmos")
        rename(src, dst)

    monkeypatch.setattr(os, "rename", race)
    with pytest.raises(SystemExit, match="built-in templates"):
        paths.named_project("bmos")


def test_a_job_folder_in_the_templates(templates):
    # Red if the job of a run takes its lock before anything checks where
    # the job folder is: bmos links to the template.
    Path("bmos").symlink_to(templates / "bmos")
    before = files(templates)
    with pytest.raises(SystemExit, match="built-in templates"):
        main(["bmos", "--job-dir", "bmos/runs/default"])
    assert files(templates) == before


@pytest.mark.parametrize(
    "command",
    [
        ["readout", "--draw", "schematic", "HPK-Si-PiN"],
        ["model", "--draw", "Si"],
    ],
)
def test_a_drawing_run_inside_the_templates(templates, monkeypatch, command):
    # Red if a drawing that goes past execute saves its figures under the
    # current folder, the templates themselves.
    monkeypatch.chdir(templates)
    before = files(templates)
    with pytest.raises(SystemExit, match="built-in templates"):
        main(command)
    assert files(templates) == before


def test_runs_linked_into_the_templates(templates, monkeypatch):
    # Red if a run folder under a runs link into the template gets its lock:
    # the experiment itself is a folder of its own.
    monkeypatch.setattr(
        workflow, "_new_generation", lambda *a: pytest.fail("no run intended")
    )
    shutil.copytree(templates / "bmos", "bmos")
    Path("bmos/runs").symlink_to(templates / "bmos")
    before = files(templates)
    with pytest.raises(SystemExit, match="built-in templates"):
        main(["current", "bmos"])
    assert files(templates) == before


def test_locks_linked_into_the_templates(templates, monkeypatch):
    # Red if a node, config or view lock is opened through a link into the
    # template, though the folder it locks is not there.
    monkeypatch.setattr(
        workflow, "_execute", lambda *a, **k: pytest.fail("no run intended")
    )
    before = files(templates)
    Path(".node.lock").symlink_to(templates / "bmos" / "node.lock")
    with pytest.raises(SystemExit, match="built-in templates"):
        nodes.lock("node")
    shutil.copytree(templates / "bmos", "bmos")
    Path(".bmos.config.lock").symlink_to(templates / "bmos" / "config.lock")
    with pytest.raises(SystemExit, match="built-in templates"):
        main(["bmos"])
    Path("view.lock").symlink_to(templates / "bmos" / "view.lock")
    with pytest.raises(SystemExit, match="built-in templates"):
        workflow._lock(Path("view.lock"), "the view")
    assert files(templates) == before


def test_a_figure_linked_into_the_templates(templates):
    # Red if only the plots folder is checked and a figure that is a link
    # into the template is written through.
    from raser.core.device.build_device import Detector
    from raser.core.device.draw import geometry

    Path("HPK-Si-PiN/plots").mkdir(parents=True)
    Path("HPK-Si-PiN/plots/geometry.png").symlink_to(
        templates / "bmos" / "geometry.png"
    )
    before = files(templates)
    with pytest.raises(SystemExit, match="built-in templates"):
        geometry(Detector("HPK-Si-PiN"), Path("HPK-Si-PiN/plots"))
    assert files(templates) == before


def test_new_makes_no_folder_on_the_way_through_the_templates(templates):
    # Red if the parents of the target are made as it is written, with
    # bmos/missing/.. in the template, not as it resolves.
    before = files(templates)
    main(["new", "--from", "bmos", "pkg/templates/bmos/missing/../../../out"])
    assert Path("pkg/out/config.json").is_file()
    assert files(templates) == before


def test_the_views_lock_linked_into_the_templates(templates, monkeypatch):
    # Red if runs/latest.lock, the lock of the views, is opened through a
    # link into the template.
    monkeypatch.setattr(workflow, "_new_generation", lambda *a: pytest.fail("no run intended"))
    shutil.copytree(templates / "bmos", "bmos")
    Path("bmos/runs").mkdir()
    Path("bmos/runs/latest.lock").symlink_to(templates / "bmos" / "latest.lock")
    before = files(templates)
    with pytest.raises(SystemExit, match="built-in templates"):
        workflow.views_lock(Path("bmos"))
    with pytest.raises(SystemExit, match="built-in templates"):
        main(["current", "bmos"])
    assert files(templates) == before


def test_looking_at_a_job_lock_makes_no_file(templates):
    # Red if a job lock that is a dangling link into the template is opened
    # to append, which makes the file it points to.
    Path("seed/batch").mkdir(parents=True)
    Path("seed/batch/job_0.lock").symlink_to(templates / "bmos" / "job_0.lock")
    with pytest.raises(SystemExit, match="built-in templates"):
        workflow._running_jobs(Path("seed"))
    with pytest.raises(SystemExit, match="built-in templates"):
        status._held(Path("seed/batch/job_0.lock"))
    assert not (templates / "bmos" / "job_0.lock").exists()
    Path("seed/batch/job_0.lock").unlink()
    Path("seed/batch/job_0.lock").symlink_to(Path.cwd() / "nowhere.lock")
    assert workflow._running_jobs(Path("seed")) == []
    assert not Path("nowhere.lock").exists()


def test_a_job_folder_through_a_missing_folder_in_the_templates(templates):
    # Red if the folders above the job lock are made along missing/.. as
    # written, in the template, though the job folder resolves outside.
    before = files(templates)
    main(["bmos", "--job-dir", "pkg/templates/bmos/missing/../../../out"])
    assert files(templates) == before


def test_new_through_a_file_is_no_folder(templates):
    # Red if a file in the path is dropped by a .. after it and the empty
    # folder the path then resolves to is replaced.
    Path("existing").mkdir(mode=0o700)
    inode = os.stat("existing").st_ino
    with pytest.raises(NotADirectoryError):
        main(["new", "--from", "bmos", "pkg/templates/bmos/config.json/../../../../existing"])
    assert os.stat("existing").st_ino == inode
    assert stat.S_IMODE(os.stat("existing").st_mode) == 0o700
    assert not Path("existing/config.json").exists()


def test_new_onto_an_empty_folder_through_a_missing_one():
    # Red if missing/../existing, an empty folder, is replaced by the copy.
    Path("existing").mkdir(mode=0o700)
    inode = os.stat("existing").st_ino
    with pytest.raises(SystemExit, match="is there already"):
        main(["new", "--from", "bmos", "missing/../existing"])
    assert os.stat("existing").st_ino == inode
    assert stat.S_IMODE(os.stat("existing").st_mode) == 0o700


def test_new_onto_a_dangling_link():
    # Red if the copy is made where a dangling link points.
    Path("outside").mkdir()
    Path("new").symlink_to(Path.cwd() / "outside" / "new")
    with pytest.raises(SystemExit, match="is there already"):
        main(["new", "--from", "bmos", "new"])
    assert not Path("outside/new").exists()


def test_a_copy_onto_a_dangling_link():
    # Red if the dangling link is followed and the copy made where it points.
    Path("outside").mkdir()
    Path("dangling").symlink_to(Path.cwd() / "outside" / "new")
    with pytest.raises(FileExistsError):
        paths.copy_template("bmos", Path("dangling"))
    assert not Path("outside/new").exists()


def test_a_bare_name_that_is_a_dangling_link():
    # Red if ./bmos, a dangling link, is taken for no project and the
    # template copied where it points.
    Path("outside").mkdir()
    Path("bmos").symlink_to(Path.cwd() / "outside" / "new")
    with pytest.raises(FileExistsError):
        main(["current", "bmos", "--dry-run"])
    assert not Path("outside/new").exists()

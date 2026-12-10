from __future__ import annotations

import json
import os
from pathlib import Path
import shutil

import pytest

from raser.cli.raser import main

from raser.supports.output import create_path
from raser.supports.output import delete_file
from raser.supports.output import owned_path
from raser.supports.memory_decorator import memory_decorator
from raser.supports.paths import component_file_path
from raser.supports.paths import infer_project_root
from raser.supports.paths import project_root
from raser.supports.paths import project_root_context


def test_project_context_and_component_lookup_use_the_active_project(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    work_root = tmp_path / "work"
    application = work_root / "measurement"
    component = application / "components" / "afe" / "selected.json"
    component.parent.mkdir(parents=True)
    component.write_text("{}\n", encoding="utf-8")
    monkeypatch.setenv("RASER_WORK_PATH", str(work_root))
    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)

    assert infer_project_root("measurement") == application
    with project_root_context(application):
        assert project_root() == application
        assert component_file_path("afe", "selected") == component
    assert "RASER_PROJECT_PATH" not in __import__("os").environ


def test_output_paths_remain_under_the_declared_owner(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path))
    artifact = owned_path("signal", "run-1", "batch")
    assert artifact == tmp_path / "signal" / "run-1" / "batch"
    assert create_path(artifact).is_dir()

    marker = artifact / "marker"
    marker.write_text("value", encoding="utf-8")
    delete_file(marker)
    assert not marker.exists()

    with pytest.raises(ValueError, match="inside the project"):
        owned_path("signal", "../outside")
    with pytest.raises(ValueError, match="inside the project"):
        owned_path("signal", "/outside")
    with pytest.raises(ValueError, match="removal must remain inside"):
        delete_file(tmp_path.parent / "outside")


def test_memory_diagnostic_preserves_the_wrapped_result(
    capsys: pytest.CaptureFixture[str],
) -> None:
    @memory_decorator
    def measured(value: int) -> int:
        return value + 1

    assert measured(2) == 3
    diagnostic = capsys.readouterr().out
    assert "Memory usage before calling measured" in diagnostic
    assert "Memory usage after calling measured" in diagnostic


def test_work_is_in_the_source_tree_or_in_the_current_folder_never_where_the_package_is_installed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raser.supports import paths

    tree = tmp_path / "checkout"
    (tree / "src" / "raser").mkdir(parents=True)
    (tree / "pyproject.toml").write_text("")
    installed = tmp_path / "venv" / "lib" / "python3.11" / "site-packages" / "raser"
    installed.mkdir(parents=True)
    here = tmp_path / "here"

    assert paths.source_tree(tree / "src" / "raser") == tree
    assert paths.source_tree(installed) is None
    assert paths.default_work_root(tree, here) == tree / "work"
    assert paths.default_work_root(None, here) == here / "work"
    # this checkout, run as it is or after pip install -e
    assert (
        paths.REPO_ROOT is not None
        and paths.default_work_root() == paths.REPO_ROOT / "work"
    )
    monkeypatch.setenv("RASER_WORK_PATH", str(tmp_path / "given"))
    assert paths.work_root() == tmp_path / "given"


def test_the_files_of_a_bench_or_an_app_are_found_beside_the_library() -> None:
    from raser.supports.paths import (
        app_component_root,
        app_file_path,
        module_work_name,
        PACKAGES_ROOT,
    )

    assert (app_component_root("raser_bench/signal") / "g4setup").is_dir()
    assert app_file_path("raser_app/cflm", "cflm_p1.json").is_file()
    assert (
        module_work_name(
            PACKAGES_ROOT / "raser_bench" / "telescope" / "telescope_signal.py"
        )
        == "telescope"
    )
    assert (
        module_work_name(PACKAGES_ROOT / "raser" / "core" / "readout" / "spice.py")
        == "readout"
    )


def test_explicit_relative_path_resolves_against_cwd_while_project_env_wins(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo_root = Path(__file__).resolve().parents[2]
    project_p = tmp_path / "P"
    project_q = tmp_path / "Q"
    (project_p / "field").mkdir(parents=True)
    (project_q / "field").mkdir(parents=True)
    shutil.copyfile(
        repo_root / "src" / "raser" / "components" / "device" / "HPK-Si-PiN.json",
        project_q / "device.json",
    )
    for folder in (project_p / "field", project_q / "field"):
        (folder / "config.json").write_text(
            json.dumps(
                {
                    "workflow": "field",
                    "device": "HPK-Si-PiN",
                    "set": {"mode": "full", "irradiation_flux": None},
                    "scan": {},
                }
            ),
            encoding="utf-8",
        )

    monkeypatch.chdir(project_p)
    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)
    assert infer_project_root("../Q/device.json") == project_q.resolve()
    assert main(["field", "../Q/device.json", "--dry-run"]) == 0
    assert str(project_q.resolve() / "field") in capsys.readouterr().out

    under_components = tmp_path / "edge" / "components" / "proj"
    under_components.mkdir(parents=True)
    monkeypatch.chdir(under_components)
    assert infer_project_root("device.json") == under_components.resolve()

    monkeypatch.chdir(project_p)
    monkeypatch.setenv("RASER_PROJECT_PATH", str(project_p))
    assert infer_project_root("../Q/device.json") == project_p
    assert main(["field", "../Q/device.json", "--dry-run"]) == 0
    assert str(project_p / "field") in capsys.readouterr().out
    assert os.environ.get("RASER_PROJECT_PATH") == str(project_p)

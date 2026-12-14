"""The bunch of cflm, source/cflm_p1, is a component of the app: it is found
from a folder outside the repository, and a project's own file of that name
takes its place."""

import json
from pathlib import Path

import pytest

from raser.supports.components import load_component
from raser.supports.paths import PACKAGES_ROOT
from raser.supports.paths import project_root_context
from raser_app.cflm import Cflm


@pytest.fixture
def elsewhere(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("RASER_COMPONENT_PATH", raising=False)
    monkeypatch.delenv("RASER_CALL_PATH", raising=False)
    return tmp_path


# Deliberate mistake that turns this red: Cflm.components left out, or
# cflm_p1.json put back beside cflm_p1.py.
def test_the_bunch_of_cflm_is_found_from_a_folder_outside_the_repository(
    elsewhere: Path,
) -> None:
    with project_root_context(elsewhere / "project", Cflm.components):
        path, bunch = load_component("source", "cflm_p1")

    assert (
        path
        == PACKAGES_ROOT
        / "raser_app"
        / "cflm"
        / "components"
        / "source"
        / "cflm_p1.json"
    )
    # the three lost electrons of the bunch, each with its energy
    assert bunch["par_type"] == "e-"
    assert bunch["NumofGun"] == len(bunch["par_energy"]) == 3


# Deliberate mistake that turns this red: the project's components/ after
# the roots of the app in component_roots.
def test_a_project_file_of_the_name_replaces_the_bunch_of_cflm(elsewhere: Path) -> None:
    project = elsewhere / "project"
    own = project / "components" / "source" / "cflm_p1.json"
    own.parent.mkdir(parents=True)
    own.write_text(
        json.dumps({"par_type": "e+", "NumofGun": 1, "par_energy": [5.0]}),
        encoding="utf-8",
    )

    with project_root_context(project, Cflm.components):
        path, bunch = load_component("source", "cflm_p1")

    assert path == own
    assert bunch["par_type"] == "e+"

"""raser field <device>, through the command line: which project a bare
device name runs in, and the config.json a first run writes there."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import sys
import types
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from raser.cli.raser import build_parser
from raser.cli.raser import main
from raser.lifecycle import scheduler
from raser.lifecycle import workflow

TEMPLATES_ROOT = Path(__file__).resolve().parents[3] / "src" / "raser" / "templates"
COMPONENTS = Path(__file__).resolve().parents[3] / "src" / "raser" / "components"
DEVICE = "HPK-Si-LGAD"
# What the first run writes: the field config.json of the template
# HPK-Si-PiN, of this device.
FIRST = {
    **json.loads((TEMPLATES_ROOT / "HPK-Si-PiN" / "field" / "config.json").read_text()),
    "device": DEVICE,
}


def _copy(name: str, into: Path) -> Path:
    """A copy of the built-in template of that name, in into/<name>."""
    return Path(shutil.copytree(TEMPLATES_ROOT / name, into / name))


def _field(**given: Any) -> dict[str, Any]:
    """FIRST with these settings in its field section."""
    return {**FIRST, "field": {**FIRST["field"], **given}}


@pytest.fixture
def work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The folder run in, where a bare device name is ./<device>/, and no
    RASER_PROJECT_PATH: the command finds the project itself."""
    here = tmp_path / "here"
    here.mkdir()
    monkeypatch.chdir(here)
    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)
    monkeypatch.delenv("RASER_COMPONENT_PATH", raising=False)
    monkeypatch.setattr(workflow, "_commit", lambda: "abc")
    return here


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """The jobs the command starts: the point folder of each and the
    settings its run.json gives its job."""
    seen: list[dict[str, Any]] = []

    def start(flow, kwargs, folder, left, alone) -> None:
        record = json.loads((Path(folder) / "run.json").read_text())
        options = record["options"]
        seen.append(
            {
                "folder": Path(folder),
                # where the job finds the device and writes the nodes of the field
                "project": os.environ.get("RASER_PROJECT_PATH"),
                "mode": options["field.mode"],
                "irradiation_flux": options["field.irradiation_flux"],
                # the device the job solves, as its run.json hands it
                "voltage": record["files"]["device"]["bias"]["voltage"],
            }
        )

    monkeypatch.setattr(workflow, "_start", start)
    return seen


def _device(voltage: float) -> dict[str, Any]:
    """HPK-Si-LGAD of the components, biased at `voltage`."""
    device = json.loads((COMPONENTS / "device" / f"{DEVICE}.json").read_text())
    device["bias"]["voltage"] = voltage
    return device


def _config(folder: Path) -> dict[str, Any]:
    return json.loads((folder / "config.json").read_text())


def _write(folder: Path, config: dict[str, Any]) -> str:
    folder.mkdir(parents=True, exist_ok=True)
    text = json.dumps(config, indent=2) + "\n"
    (folder / "config.json").write_text(text)
    return text


def test_electron_and_hole_lifetimes_scan_independently_on_a_builtin_device(
    work: Path, started: list[dict[str, Any]]
) -> None:
    axes = {"tau_n": [0.001, 0.007], "tau_p": [0.001, 0.007]}
    root = work / DEVICE / "field"
    original = _write(root, _field(device={"srh_lifetime": axes}))
    assert main(["field", DEVICE, "-bias", "200", "-iv"]) == 0
    pairs = [
        json.loads((run["folder"] / "run.json").read_text())["files"]["device"][
            "srh_lifetime"
        ]
        for run in started
    ]
    assert len(pairs) == 4
    assert {(p["tau_n"], p["tau_p"]) for p in pairs} == {
        (n, p) for n in axes["tau_n"] for p in axes["tau_p"]
    }
    assert (root / "config.json").read_text() == original


@pytest.mark.parametrize(
    "axes",
    [
        {"tau_n": [0.001, None]},
        {"tau_p": None},
        {"bad": None},
        {"tau_n": []},
        {},
        {"tau_n": {}},
        {"comment": "x"},
        {"tau_p": 0.001, "comment": ["a", "b"]},
    ],
)
def test_invalid_srh_lifetime_never_starts_a_partial_scan(
    work: Path, started: list[dict[str, Any]], axes: dict
) -> None:
    _write(work / DEVICE / "field", _field(device={"srh_lifetime": axes}))
    with pytest.raises(ValueError, match="srh_lifetime"):
        main(["field", DEVICE, "-iv"])
    assert not started


@pytest.mark.parametrize("value", [[0.001, 0], [0.001, None], [], None])
def test_invalid_parameter_lifetime_starts_no_jobs(
    work: Path, started: list[dict[str, Any]], value
) -> None:
    root = work / DEVICE
    content = {**_device(200), "parameter": {"name": "taup", "value": 0.001}}
    _write(root / "field", _field(device={"parameter": {"value": value}}))
    (root / "device.json").write_text(json.dumps(content))
    with pytest.raises(ValueError, match="parameter.value"):
        main(["field", DEVICE, "-iv"])
    assert not started


def test_srh_scan_errors_start_no_jobs(
    work: Path, started: list[dict[str, Any]]
) -> None:
    root = work / DEVICE / "field"
    _write(root, _field(device={"srh_lifetime": {"tau_n": [0.001, 0]}}))
    with pytest.raises(ValueError, match=r"srh_lifetime\.tau_n"):
        main(["field", DEVICE, "-iv"])
    for value in (0.001, [0.001, 0.002]):
        _write(root, _field(device={"srh_lifetime": {"tau_p": value}}))
        with pytest.raises(ValueError, match="cannot change a TCAD import"):
            main(["field", DEVICE, "-ext", "unused.tdr"])
    invalid: float | dict
    for invalid in (0.001, {}, {"tau_n": {}}):
        _write(root, _field(device={"srh_lifetime": invalid}))
        with pytest.raises(ValueError, match="srh_lifetime"):
            main(["field", DEVICE, "-ext", "unused.tdr"])
    assert not started


def test_a_first_field_of_a_device_writes_its_config_and_solves_it(
    work: Path, started: list[dict[str, Any]]
) -> None:
    # Red before the fix: FileNotFoundError, config.json is not there.
    assert main(["field", DEVICE]) == 0

    project = work / DEVICE
    assert _config(project / "field") == FIRST
    assert len(started) == 1
    assert started[0]["folder"].is_relative_to(project / "field")
    assert started[0]["mode"] == "full"


def test_a_dry_run_and_a_test_submission_make_nothing(
    work: Path, started: list[dict[str, Any]], tmp_path: Path
) -> None:
    before = sorted(tmp_path.rglob("*"))

    assert main(["field", DEVICE, "--dry-run"]) == 0
    assert main(["-b", "-t", "field", DEVICE]) == 0

    assert sorted(tmp_path.rglob("*")) == before
    assert not (work / DEVICE).exists()
    assert started == []


def test_the_second_run_reads_the_config_the_first_wrote(
    work: Path, started: list[dict[str, Any]]
) -> None:
    main(["field", DEVICE])
    written = (work / DEVICE / "field" / "config.json").read_text()

    main(["field", DEVICE])

    assert (work / DEVICE / "field" / "config.json").read_text() == written
    assert [job["folder"] for job in started] == [started[0]["folder"]] * 2


def test_a_field_folder_run_in_is_the_project_of_its_device(
    work: Path,
    started: list[dict[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A project named otherwise than its device: ./<device> before the fix.
    mine = tmp_path / "mine"
    text = _write(mine / "field", FIRST)
    monkeypatch.chdir(mine / "field")

    assert main(["field", DEVICE]) == 0
    assert main([]) == 0  # the command words and the device from its config.json

    assert [job["folder"].is_relative_to(mine / "field") for job in started] == [
        True,
        True,
    ]
    # Red before the fix: the nodes of the field went to ./<device>.
    assert [job["project"] for job in started] == [str(mine)] * 2
    assert (mine / "field" / "config.json").read_text() == text
    assert not (work / DEVICE).exists()


@pytest.mark.parametrize("given", ["absolute", "../../custom"])
def test_raser_project_path_comes_before_the_field_folder_run_in(
    work: Path,
    started: list[dict[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    given: str,
) -> None:
    # The folder run in is the field of the device, and RASER_PROJECT_PATH
    # chooses another project, as an absolute path or relative to the folder
    # run in: the chosen one holds the config, the nodes and the jobs, as
    # active_project_root of the lifecycle takes it.
    mine = tmp_path / "mine"
    _write(mine / "field", FIRST)
    before = {
        path: path.read_bytes() if path.is_file() else None for path in mine.rglob("*")
    }
    custom = (tmp_path / "custom").resolve()
    monkeypatch.setenv(
        "RASER_PROJECT_PATH", str(custom) if given == "absolute" else given
    )
    monkeypatch.chdir(mine / "field")

    assert main(["field", DEVICE]) == 0

    assert _config(custom / "field") == FIRST
    # Red with the folder run in first: the job ran in mine/field. Red with
    # the relative path kept: a job on a node that starts elsewhere would
    # read its run.json and nodes from another folder.
    assert [job["project"] for job in started] == [str(custom)]
    assert started[0]["folder"].is_absolute()
    assert started[0]["folder"].is_relative_to(custom / "field")
    assert {
        path: path.read_bytes() if path.is_file() else None for path in mine.rglob("*")
    } == before
    assert not (work / DEVICE).exists()


def test_a_field_folder_of_another_device_is_not_its_project(
    work: Path,
    started: list[dict[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    other = tmp_path / "other"
    _write(other / "field", {**FIRST, "device": "HPK-Si-PiN"})
    monkeypatch.chdir(other / "field")

    assert main(["field", DEVICE]) == 0

    # The bare name is ./<device> of the folder run in, as anywhere else.
    project = other / "field" / DEVICE
    assert _config(project / "field") == FIRST
    assert started[0]["folder"].is_relative_to(project / "field")
    assert _config(other / "field") == {**FIRST, "device": "HPK-Si-PiN"}


def test_the_project_raser_project_path_gives_is_kept(
    work: Path,
    started: list[dict[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    custom = tmp_path / "custom"
    monkeypatch.setenv("RASER_PROJECT_PATH", str(custom))

    assert main(["field", DEVICE]) == 0

    assert _config(custom / "field") == FIRST
    assert started[0]["folder"].is_relative_to(custom / "field")
    assert not (work / DEVICE).exists()


def test_the_device_of_the_project_raser_project_path_gives_is_the_one_solved(
    work: Path,
    started: list[dict[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # ./<device> has a device of that name too, at another bias.
    (work / DEVICE).mkdir(parents=True)
    (work / DEVICE / "device.json").write_text(json.dumps(_device(100.0)))
    custom = tmp_path / "custom"
    (custom / "components" / "device").mkdir(parents=True)
    (custom / "components" / "device" / f"{DEVICE}.json").write_text(
        json.dumps(_device(150.0))
    )
    monkeypatch.setenv("RASER_PROJECT_PATH", str(custom))

    assert main(["field", DEVICE]) == 0

    assert _config(custom / "field") == FIRST
    # Red before the fix: 100.0, the device of ./<device>.
    assert [job["voltage"] for job in started] == [150.0]
    # the nodes of the job: <project>/field/nodes
    assert started[0]["project"] == str(custom)
    assert started[0]["folder"].is_relative_to(custom / "field")
    assert not (work / DEVICE / "field").exists()


@pytest.mark.parametrize("own", [True, False])
def test_a_folder_of_the_device_name_here_does_not_take_the_place_of_the_chosen_project(
    work: Path,
    started: list[dict[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    own: bool,
) -> None:
    # ./<device>/ in the folder run in, with a device of its own at 100 V
    # or with none, and the chosen project with that device at 150 V.
    here = Path.cwd()
    (here / DEVICE).mkdir()
    if own:
        (here / DEVICE / "device.json").write_text(json.dumps(_device(100.0)))
    custom = tmp_path / "custom"
    (custom / "components" / "device").mkdir(parents=True)
    (custom / "components" / "device" / f"{DEVICE}.json").write_text(
        json.dumps(_device(150.0))
    )
    monkeypatch.setenv("RASER_PROJECT_PATH", str(custom))

    # Red before the fix: the job solved 100.0, or FileNotFoundError for
    # ./<device>/device.json.
    assert main(["field", DEVICE]) == 0

    assert [job["voltage"] for job in started] == [150.0]
    assert started[0]["project"] == str(custom)
    assert _config(custom / "field") == FIRST
    assert sorted(path.name for path in (here / DEVICE).iterdir()) == (
        ["device.json"] if own else []
    )


@pytest.mark.parametrize("chosen", [False, True])
def test_a_config_of_a_folder_not_named_field_is_not_read(
    work: Path,
    started: list[dict[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    chosen: bool,
) -> None:
    # The config of a saved field, valid but at another flux: the command
    # runs in the field of its project, its config, points and nodes in one
    # folder, and leaves this one as it is.
    saved = tmp_path / "saved-field"
    text = _write(saved, _field(irradiation_flux=1e14))
    monkeypatch.chdir(saved)
    project = tmp_path / "custom" if chosen else saved / DEVICE
    if chosen:
        monkeypatch.setenv("RASER_PROJECT_PATH", str(project))

    assert main(["field", DEVICE]) == 0

    field = project / "field"
    assert _config(field) == FIRST
    # Red before the fix: the point (and its points.json) in saved-field
    # at 1e14, the nodes in <project>/field/nodes.
    assert [job["irradiation_flux"] for job in started] == [None]
    assert started[0]["project"] == str(project)
    assert started[0]["folder"] == field / "runs" / "default"
    assert sorted(path.name for path in saved.iterdir()) == (
        ["config.json"] if chosen else [DEVICE, "config.json"]
    )
    assert (saved / "config.json").read_text() == text
    assert os.environ.get("RASER_PROJECT_PATH") == (str(project) if chosen else None)


# The field config.json raser 5db1b2bd3 wrote, before config.json was in sections.
OLD_FIELD = {"workflow": "field", "device": DEVICE, "set": {"irradiation_flux": None, "mode": "full"}, "scan": {}}


@pytest.mark.parametrize("written", ["{}\n", None, json.dumps(OLD_FIELD), '{"workflow":'])
def test_a_shared_field_reads_no_config_of_the_field_and_leaves_it_as_it_is(
    work: Path,
    started: list[dict[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    written: str | None,
) -> None:
    from raser.core.device.build_device import device_json
    from raser.stages import field

    # The field another experiment of the project solves first; the
    # field's own config.json is empty, a link to nothing, of an older
    # raser, or cut off in the middle: none of them is read.
    custom = tmp_path / "custom"
    folder = custom / "field"
    folder.mkdir(parents=True)
    if written is None:
        (folder / "config.json").symlink_to(tmp_path / "gone.json")
    else:
        (folder / "config.json").write_text(written)
    monkeypatch.setenv("RASER_PROJECT_PATH", str(custom))

    # Red before the fix: FileNotFoundError, "no scan, set in a config.json",
    # or JSONDecodeError on the cut-off file.
    field.start(
        {"batch": False, "mem": 0},
        {"mode": "full", "irradiation_flux": None},
        {"device": device_json(DEVICE)},
    )

    assert [(job["folder"].parent, job["mode"], job["voltage"]) for job in started] == [(folder / "runs", "full", 200.0)]
    if written is None:
        assert (folder / "config.json").is_symlink()
        assert not (tmp_path / "gone.json").exists()
    else:
        assert (folder / "config.json").read_text() == written


def test_a_shared_field_without_a_config_writes_the_first_one_and_status_reads_it(
    work: Path,
    started: list[dict[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from raser.core.device.build_device import device_json
    from raser.stages import field

    custom = tmp_path / "custom"
    monkeypatch.setenv("RASER_PROJECT_PATH", str(custom))
    field.start(
        {"batch": False, "mem": 0},
        {"mode": "full", "irradiation_flux": None},
        {"device": device_json(DEVICE)},
    )
    capsys.readouterr()

    # Red before the fix: field.mode null, and raser status stopped on it.
    assert _config(custom / "field") == FIRST
    assert main(["status", str(custom)]) == 0
    out = capsys.readouterr().out
    assert f"{started[0]['folder']}: asked for by another experiment, not in this config" in out


def test_a_template_name_runs_the_field_of_its_copy_in_the_folder_run_in(
    work: Path, started: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    # The first run copies the template to ./<name>/ and solves the field
    # config.json of the copy; the templates are only read.
    from raser.supports import paths

    monkeypatch.setattr(paths, "TEMPLATES", TEMPLATES_ROOT)
    name = "Virtual-HEPHY-SiC-AC-LGAD"
    before = {path: path.read_bytes() for path in (TEMPLATES_ROOT / name).rglob("*") if path.is_file()}

    assert main(["field", name]) == 0

    for path, text in before.items():
        assert (work / name / path.relative_to(TEMPLATES_ROOT / name)).read_bytes() == text
    assert [job["folder"].is_relative_to(work / name / "field") for job in started] == [True]
    assert started[0]["project"] == str(work / name)
    assert {path: path.read_bytes() for path in (TEMPLATES_ROOT / name).rglob("*") if path.is_file()} == before


@pytest.mark.parametrize("written", [f"./{DEVICE}", f"{DEVICE}/", f"../here/{DEVICE}"])
def test_a_path_that_is_not_there_is_refused_before_anything_is_made(
    work: Path, started: list[dict[str, Any]], tmp_path: Path, written: str
) -> None:
    before = sorted(tmp_path.rglob("*"))

    with pytest.raises(
        FileNotFoundError, match=rf"^{written}: no such file or directory$"
    ):
        main(["field", written])

    assert sorted(tmp_path.rglob("*")) == before
    assert started == []


# Red before: some/dir was a path, refused as a folder that is not there,
# and the error did not say how to give a path.
def test_a_device_written_with_a_slash_inside_is_a_name_and_with_dot_slash_a_path(
    work: Path, started: list[dict[str, Any]]
) -> None:
    with pytest.raises(
        FileNotFoundError,
        match=r"device/some/dir\.json \(looked up as a name; to give a path, begin it with \./\)",
    ):
        main(["field", "some/dir"])
    with pytest.raises(FileNotFoundError, match=r"^\./some/dir: no such file or directory$"):
        main(["field", "./some/dir"])

    assert started == []


def test_an_absolute_path_that_is_not_there_is_refused(
    work: Path, started: list[dict[str, Any]], tmp_path: Path
) -> None:
    written = str(tmp_path / "nowhere" / DEVICE)

    with pytest.raises(FileNotFoundError, match="no such file or directory"):
        main(["field", written])

    assert not (tmp_path / "nowhere").exists()


def test_an_empty_config_is_an_error_and_is_left_as_it_is(
    work: Path, started: list[dict[str, Any]]
) -> None:
    folder = work / DEVICE / "field"
    folder.mkdir(parents=True)
    (folder / "config.json").write_text("{}\n")

    with pytest.raises(
        FileNotFoundError,
        match="the settings of an experiment are those of its config.json",
    ):
        main(["field", DEVICE])

    assert (folder / "config.json").read_text() == "{}\n"
    assert started == []


def test_a_broken_link_of_a_config_is_an_error_and_is_left_as_it_is(
    work: Path, started: list[dict[str, Any]], tmp_path: Path
) -> None:
    folder = work / DEVICE / "field"
    folder.mkdir(parents=True)
    (folder / "config.json").symlink_to(tmp_path / "gone.json")

    with pytest.raises(
        FileNotFoundError,
        match="the settings of an experiment are those of its config.json",
    ):
        main(["field", DEVICE])

    assert (folder / "config.json").is_symlink()
    assert not (tmp_path / "gone.json").exists()
    assert started == []


def test_a_config_another_command_wrote_while_this_one_waited_is_the_one_read(
    work: Path, started: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    # Another command writes config.json after this one looked and before it
    # holds the lock of the config: that config is run, and kept.
    folder = work / DEVICE / "field"
    theirs = _field(voltage=-100.0)
    lock = workflow._lock
    texts: list[str] = []

    def write_then_lock(path, what, wait=False):
        if Path(path).name == ".field.config.lock" and not texts:
            texts.append(_write(folder, theirs))
        return lock(path, what, wait)

    monkeypatch.setattr(workflow, "_lock", write_then_lock)

    assert main(["field", DEVICE]) == 0

    assert (folder / "config.json").read_text() == texts[0]
    assert len(started) == 1


def test_a_held_point_stops_the_command_before_the_config_is_written(
    work: Path, started: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    lock = workflow._lock

    def held(path, what, wait=False):
        if Path(path).name != ".field.config.lock":
            raise workflow.Running(f"{what} is run by another process now")
        return lock(path, what, wait)

    monkeypatch.setattr(workflow, "_lock", held)

    with pytest.raises(workflow.Running):
        main(["field", DEVICE])

    assert not (work / DEVICE / "field" / "config.json").exists()
    assert started == []


def test_an_explicit_null_bandgap_narrowing_is_kept_beside_settings_left_out(
    work: Path, started: list[dict[str, Any]]
) -> None:
    from raser.stages import field

    # ITk-md8 has the Schwandt model, whose bandgap narrowing is Slotboom.
    folder = work / "ITk-md8" / "field"
    _write(folder, {**FIRST, "device": "ITk-md8", "field": {"bandgap_narrowing": None}})

    assert main(["field", "ITk-md8", "--mode", "full"]) == 0

    record = json.loads((folder / "runs" / "default" / "run.json").read_text())
    options = workflow.flat(field.WORKFLOW, record["options"], "field")
    # Red before the fix: the null was dropped and the device's Slotboom solved.
    assert "bandgap_narrowing" in options and options["bandgap_narrowing"] is None
    with pytest.raises(ValueError, match="requires bandgap_narrowing='Slotboom'"):
        field.signal_device(field._effective_device(options, record["files"]["device"]))


@pytest.mark.parametrize(
    ("key", "value"), [("own", {"drain_bias": 0.05}), ("mesh_id", "75ff977644f1")]
)
def test_the_field_settings_of_an_experiment_are_not_in_the_config_of_a_field(
    work: Path, started: list[dict[str, Any]], key: str, value: Any
) -> None:
    folder = work / DEVICE / "field"
    text = _write(folder, _field(**{key: value}))

    with pytest.raises(
        ValueError,
        match=rf"no field\.{key}; the settings of field are voltage, irradiation_flux, mode, bandgap_narrowing, mesh$",
    ):
        main(["field", DEVICE])

    assert (folder / "config.json").read_text() == text
    assert started == []


def test_another_bias_makes_the_field_of_a_folder_out_of_date(
    work: Path, started: list[dict[str, Any]], capsys: pytest.CaptureFixture[str]
) -> None:
    folder = work / DEVICE / "field"
    assert main(["field", DEVICE]) == 0
    run = folder / "runs" / "default"
    workflow._done(run, 0).touch()
    capsys.readouterr()
    assert main(["status", str(work / DEVICE)]) == 0
    assert "1/1 done" in capsys.readouterr().out

    _write(folder, _field(voltage=150.0))

    # Red before the fix: still 1/1 done, as the solve at 200 V.
    assert main(["status", str(work / DEVICE)]) == 0
    out = capsys.readouterr().out
    assert f"{run}: out of date (another voltage)" in out


def test_a_scan_of_a_shared_field_config_is_not_given_a_setting_too(
    work: Path, started: list[dict[str, Any]]
) -> None:
    # A config that scans takes no first settings: its mode is the one the
    # command gives, and none is an error before anything is made.
    folder = work / DEVICE / "field"
    text = _write(folder, _field(irradiation_flux=[0.0, 1e14], mode=None))

    for words in (["field", DEVICE], ["field", DEVICE, "--dry-run"]):
        with pytest.raises(ValueError, match=r"^config.json has no field.mode$"):
            main(words)

    assert sorted(path.name for path in folder.iterdir()) == ["config.json"]
    assert (folder / "config.json").read_text() == text
    assert started == []
    assert main(["field", DEVICE, "--mode", "full"]) == 0
    assert sorted(job["irradiation_flux"] for job in started) == [0.0, 1e14]
    assert {job["mode"] for job in started} == {"full"}


def test_a_bias_of_the_command_is_the_one_point_whatever_field_voltage_scans(
    work: Path, started: list[dict[str, Any]]
) -> None:
    _write(work / DEVICE / "field", _field(voltage=[100.0, 200.0]))

    assert main(["field", DEVICE, "-bias", "150"]) == 0

    assert [(job["folder"], job["voltage"]) for job in started] == [
        (work / DEVICE / "field" / "runs" / "default", 150.0)
    ]


def test_a_bias_given_twice_is_refused_before_anything_is_made(
    work: Path, started: list[dict[str, Any]]
) -> None:
    # field.device.bias.voltage is the bias field.voltage, here -bias, gives.
    folder = work / DEVICE / "field"
    _write(folder, _field(device={"bias": {"voltage": [100.0, 200.0]}}))

    with pytest.raises(ValueError, match="are both the bias of the device"):
        main(["field", DEVICE, "-bias", "150"])

    assert sorted(path.name for path in folder.iterdir()) == ["config.json"]
    assert started == []
    # Without -bias, each value is the bias of its point.
    assert main(["field", DEVICE]) == 0
    assert sorted(job["voltage"] for job in started) == [100.0, 200.0]


def test_signal_refuses_conflicting_field_voltage_and_device_bias(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj = tmp_path / "HPK-Si-PiN"
    sig = proj / "signal"
    base = json.loads(
        (TEMPLATES_ROOT / "HPK-Si-PiN" / "signal" / "config.json").read_text()
    )
    base["field"]["voltage"] = 200.0
    base["field"]["device"] = {"bias": {"voltage": 100.0}}
    _write(sig, base)
    monkeypatch.setenv("RASER_PROJECT_PATH", str(proj))

    with pytest.raises(ValueError, match="are both the bias of the device"):
        main(["signal", "HPK-Si-PiN", "--dry-run"])

    base["field"]["device"]["bias"]["voltage"] = 200.0
    _write(sig, base)
    assert main(["signal", "HPK-Si-PiN", "--dry-run"]) == 0


@pytest.mark.devsim
def test_a_tcad_file_is_planned_on_the_electrode_config_json_biases(
    work: Path, started: list[dict[str, Any]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raser.core.field import tcad

    # HPK-Si-PiN has the electrodes top and bot; its file biases top.
    custom = tmp_path / "custom"
    _write(custom / "field", {**FIRST, "device": "HPK-Si-PiN", "field": {**FIRST["field"], "device": {"bias": {"electrode": "bot"}}}})
    monkeypatch.setenv("RASER_PROJECT_PATH", str(custom))
    # The TCAD file holds these contact voltages; its bytes are only hashed.
    monkeypatch.setattr(tcad, "electrode_voltages", lambda path: {"top": 100.0, "bot": 150.0})
    solution = COMPONENTS / "device" / "HPK-Si-PiN.json"

    # Red before the fix: planned at 100 V, the bias of top.
    assert main(["field", "HPK-Si-PiN", "-ext", str(solution)]) == 0
    assert [(job["folder"], job["voltage"]) for job in started] == [(custom / "field" / "runs" / "default", 150.0)]


@pytest.mark.parametrize("options", [
    ("-iv",), ("-cv",), ("-cv", "0"), ("-cv", "200"), ("-wf",),
    ("-umf",), ("-bias", "0"), ("-irr", "0"), ("--mode", "full"),
])
def test_real_experiment_rejects_direct_field_options(options: tuple[str, ...], tmp_path: Path) -> None:
    project = _copy("HPK-Si-PiN", tmp_path)
    with pytest.raises(ValueError, match=options[0]) as error:
        main(["field", str(project / "signal"), *options])
    assert "raser field <device>" in str(error.value)


@pytest.mark.parametrize(
    ("in_folder", "argv"),
    [
        (False, ["field", "HPK-Si-PiN/field", "-cv"]),
        (True, ["field", "-bias", "200"]),
    ],
)
def test_field_folder_is_identified_before_rejecting_options(
    in_folder: bool, argv: list[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    project = _copy("HPK-Si-PiN", tmp_path)
    monkeypatch.chdir(project / "field" if in_folder else tmp_path)
    with pytest.raises(SystemExit, match="this is the field itself; give its device, raser field HPK-Si-PiN"):
        main(argv)


def test_application_advice_names_its_target(tmp_path: Path) -> None:
    target = tmp_path / "work" / "my-hemt"
    target.mkdir(parents=True)
    (target / "config.json").write_text((TEMPLATES_ROOT / "hemt" / "config.json").read_text())
    with pytest.raises(ValueError) as error:
        main(["field", str(target), "-cv", "--dry-run"])
    message = str(error.value)
    assert "raser hemt" in message
    assert str(target.resolve()) in message
    assert "raser field" not in message


def test_broken_configuration_is_read_before_options(tmp_path: Path) -> None:
    target = tmp_path / "signal"
    target.mkdir()
    config = target / "config.json"
    config.write_text((TEMPLATES_ROOT / "HPK-Si-PiN" / "signal" / "config.json").read_text() + "{")
    for options in ([], ["-bias", "200"]):
        with pytest.raises(json.JSONDecodeError):
            main(["field", str(target), *options])


def test_field_configuration_needs_a_device(tmp_path: Path) -> None:
    target = tmp_path / "field"
    target.mkdir()
    config = json.loads((TEMPLATES_ROOT / "HPK-Si-PiN" / "field" / "config.json").read_text())
    config["device"] = None
    (target / "config.json").write_text(json.dumps(config))
    with pytest.raises(ValueError, match="field has no valid device"):
        main(["field", str(target), "-bias", "200"])


@pytest.mark.parametrize("value", ["", " "])
def test_empty_workflow_keeps_the_same_error_with_or_without_options(tmp_path: Path, value: str) -> None:
    target = tmp_path / "signal"
    target.mkdir()
    config = json.loads((TEMPLATES_ROOT / "HPK-Si-PiN" / "signal" / "config.json").read_text())
    config["workflow"] = value
    (target / "config.json").write_text(json.dumps(config))
    for options in ([], ["-bias", "200"]):
        with pytest.raises(KeyError, match=value):
            main(["field", str(target), *options])


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        (["-mem", "2"], "-mem"),
        (["--threads", "2"], "--threads"),
        (["-iv"], "-iv"),
        (["-cv"], "-cv"),
        (["-cv", "0"], "-cv"),
        (["-cv", "200"], "-cv"),
        (["-wf"], "-wf"),
        (["-umf"], "-umf"),
        (["-bias", "0"], "-bias"),
        (["-bias", "100"], "-bias"),
        (["-irr", "0"], "-irr/--irradiation_flux"),
        (["--irradiation_flux", "1e15"], "-irr/--irradiation_flux"),
        (["--mode", "full"], "--mode"),
        (["-ext", "device.tdr"], "-ext/--extract"),
        (["-flip"], "-flip"),
        (["--tcad-trapping", "lifetime"], "--tcad-trapping"),
        (["--generation", "g1"], "--generation"),
        (["--run-id", "r1"], "--run-id"),
        (["--job-dir", "run_0"], "--job-dir"),
        (["--job-index", "0"], "--job-index"),
        (["-cv", "-bias", "0", "-umf"], "-cv, -umf, -bias"),
    ],
)
def test_field_draw_rejects_solve_import_and_mem_options(
    work: Path, monkeypatch: pytest.MonkeyPatch, options: list[str], expected: str
) -> None:
    monkeypatch.setitem(
        sys.modules,
        "raser.core.field.mesh_draw",
        types.SimpleNamespace(draw=lambda *_args, **_kwargs: pytest.fail("draw() ran")),
    )

    with pytest.raises(SystemExit) as caught:
        main(["field", "--draw", "HPK-Si-PiN", *options])

    assert str(caught.value) == f"raser field --draw: does not support {expected}"
    assert not (work / "HPK-Si-PiN").exists()


@pytest.mark.parametrize("legacy", [False, True])
def test_queued_field_job_stops_when_another_bias_is_submitted(
    work: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], legacy: bool
) -> None:
    from raser.stages import field

    name = "HPK-Si-PiN"
    submitted: list[list[str]] = []
    solved: list[tuple[float, float, float, bool, bool]] = []

    def fake_main(destination: Any, command: Any, mem: Any, is_test: bool = False) -> SimpleNamespace:
        submitted.append(list(command))
        return SimpleNamespace(job_id=str(100 + len(submitted)))

    def fake_solve(options: dict[str, Any]) -> None:
        solved.append(
            (options["bias"], options["voltage"], options["_files"]["device"]["bias"]["voltage"], options["iv"], options["wf"])
        )

    monkeypatch.setattr(scheduler, "main", fake_main)
    monkeypatch.setattr(
        scheduler,
        "alive_jobs",
        lambda: scheduler.LiveJobs(clusters=frozenset({"101", "102"}), procs=frozenset()),
    )
    monkeypatch.setattr(field, "WORKFLOW", replace(field.WORKFLOW, job=fake_solve))

    assert main(["-b", "field", name, "-bias", "100", "-iv"]) == 0
    folder = work / name / "field" / "runs" / "default"
    first = (folder / "run.json").resolve()
    assert main(["-b", "field", name, "-bias", "200", "-wf"]) == 0
    assert len(submitted) == 2
    assert json.loads(first.read_text())["options"]["field.voltage"] == 100
    new_id = json.loads((folder / "run.json").read_text())["run_id"]
    old = submitted[0].copy()
    if legacy:
        start = old.index("--run-id")
        del old[start : start + 2]
    capsys.readouterr()
    assert main(old) == 0
    assert solved == []
    assert "the job does nothing" in capsys.readouterr().out
    assert not (folder / "batch" / "job_0.done").exists()
    assert workflow._submitted(folder, 0, "job", new_id).is_file()
    assert main(["status", str(work / name / "field")]) == 0
    assert "1/1 done" not in capsys.readouterr().out

    assert main(submitted[1]) == 0
    assert solved == [(200.0, 200.0, 200.0, False, True)]
    assert (folder / "batch" / "job_0.done").is_file()
    capsys.readouterr()
    assert main(["status", str(work / name / "field")]) == 0
    assert "1/1 done" in capsys.readouterr().out


def test_sif_host_queued_field_job_without_submitted_record_skips_an_old_bias(
    work: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raser.stages import field

    queue = tmp_path / "submit_queue.txt"
    solved: list[tuple[float, float]] = []

    def fake_main(destination: Any, command: Any, mem: Any, is_test: bool = False) -> SimpleNamespace:
        existing = queue.read_text() if queue.exists() else ""
        queue.write_text(existing + shlex.join(["raser", *command]) + "\n")
        return SimpleNamespace(job_id=None)

    def fake_solve(options: dict[str, Any]) -> None:
        solved.append((float(options["voltage"]), float(options["_files"]["device"]["bias"]["voltage"])))

    monkeypatch.setenv("RASER_SUBMIT_QUEUE", str(queue))
    monkeypatch.setattr(scheduler, "main", fake_main)
    monkeypatch.setattr(field, "WORKFLOW", replace(field.WORKFLOW, job=fake_solve))

    assert main(["-b", "field", DEVICE, "-bias", "100"]) == 0
    folder = work / DEVICE / "field" / "runs" / "default"
    assert list((folder / "batch").glob("*.submitted")) == []

    # Simulate the first job taking its job lock right after the second run checks _running_jobs.
    real_running = workflow._running_jobs
    seen: list[Path] = []
    held: list[Any] = []

    def running_then_lock(path: Path) -> list[int]:
        seen.append(path)
        result = real_running(path)
        if len(seen) == 1:
            record = json.loads((folder / "run.json").read_text())
            tag = record.get("generation") or record.get("run_id")
            lock_name = f"job_0.{tag.lstrip('.')}.lock" if tag else "job_0.lock"
            held.append(workflow._lock(folder / "batch" / lock_name, "job 0"))
        return result

    monkeypatch.setattr(workflow, "_running_jobs", running_then_lock)
    try:
        assert main(["-b", "field", DEVICE, "-bias", "200"]) == 0
    finally:
        for handle in held:
            if handle is not None:
                handle.close()

    assert list((folder / "batch").glob("*.submitted")) == []
    old, new = queue.read_text().splitlines()
    assert main(shlex.split(old)[1:]) == 0
    assert solved == []
    assert not workflow._done(folder, 0).exists()
    assert main(shlex.split(new)[1:]) == 0
    assert solved == [(200.0, 200.0)]
    assert workflow._done(folder, 0).is_file()


def test_concurrent_field_jobs_of_different_runs_do_not_collide_on_job_lock(
    work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raser.stages import field

    submitted: list[list[str]] = []
    solved: list[float] = []

    def fake_main(destination: Any, command: Any, mem: Any, is_test: bool = False) -> SimpleNamespace:
        submitted.append(list(command))
        return SimpleNamespace(job_id=str(100 + len(submitted)))

    monkeypatch.setattr(scheduler, "main", fake_main)
    assert main(["-b", "field", DEVICE, "-bias", "100"]) == 0

    def solve_second(options: dict[str, Any]) -> None:
        solved.append(float(options["voltage"]))

    def solve_first(options: dict[str, Any]) -> None:
        solved.append(float(options["voltage"]))
        # The new command checked for running jobs just before the first job started.
        monkeypatch.setattr(workflow, "_running_jobs", lambda path: [])
        assert main(["-b", "field", DEVICE, "-bias", "200"]) == 0
        # While job 1 still holds its lock, job 2 runs concurrently without Running collision.
        monkeypatch.setattr(field, "WORKFLOW", replace(field.WORKFLOW, job=solve_second))
        assert main(submitted[1]) == 0

    monkeypatch.setattr(field, "WORKFLOW", replace(field.WORKFLOW, job=solve_first))
    assert main(submitted[0]) == 0
    assert solved == [100.0, 200.0]


def test_field_job_finishing_before_record_switch_cannot_complete_the_next_bias(
    work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raser.lifecycle import status
    from raser.stages import field

    name = "HPK-Si-PiN"
    folder = work / name / "field" / "runs" / "default"
    submitted: list[list[str]] = []
    solved: list[float] = []

    def submit(destination, command, mem, is_test=False):
        submitted.append(list(command))
        return SimpleNamespace(job_id=str(100 + len(submitted)))

    monkeypatch.setattr(scheduler, "main", submit)
    monkeypatch.setattr(
        scheduler,
        "alive_jobs",
        lambda: scheduler.LiveJobs(clusters=frozenset({"101", "102"}), procs=frozenset()),
    )
    monkeypatch.setattr(field, "WORKFLOW", replace(field.WORKFLOW, job=lambda opts: solved.append(opts["voltage"])))
    assert main(["-b", "field", name, "-bias", "100", "-iv"]) == 0
    write_record = workflow._write_record
    touch = Path.touch
    protected: list[float] = []

    def touch_while_current(path: Path, *args: Any, **kwargs: Any) -> None:
        if path == workflow._done(folder, 0):
            # A switch cannot enter between the final identity check and this write.
            try:
                handle = workflow._lock(workflow._waiting_lock(folder), "switch")
            except workflow.Running:
                protected.append(solved[-1])
            else:
                if handle is not None:
                    handle.close()
        touch(path, *args, **kwargs)

    def finish_first(*args: Any, **kwargs: Any) -> bool:
        # The second command has checked the job locks, but run.json still belongs to the first.
        assert main(submitted[0]) == 0
        assert workflow._done(folder, 0).is_file()
        return write_record(*args, **kwargs)

    monkeypatch.setattr(Path, "touch", touch_while_current)
    monkeypatch.setattr(workflow, "_write_record", finish_first)
    assert main(["-b", "field", name, "-bias", "200", "-wf"]) == 0
    current = json.loads((folder / "run.json").read_text())
    assert len(submitted) == 2 and solved == [100.0]
    assert current["options"]["field.voltage"] == 200
    assert workflow._submitted(folder, 0, "job", current["run_id"]).is_file()
    states = status.folder_states(field.WORKFLOW, folder, current)["job"]
    assert (states["done"], states["submitted"]) == ([], [0])
    assert not workflow._done(folder, 0).exists()
    assert main(submitted[1]) == 0
    assert solved == [100.0, 200.0]
    assert protected == solved
    assert status.folder_states(field.WORKFLOW, folder, current)["job"]["done"] == [0]


@pytest.mark.parametrize("when", ["solving", "resuming", "removing"])
def test_superseded_sliceless_field_job_leaves_the_new_waiting_list_alone(
    work: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], when: str
) -> None:
    from raser.stages import field

    submitted: list[list[str]] = []
    started_again: list[list[str]] = []

    def fake_main(destination: Any, command: Any, mem: Any, is_test: bool = False) -> SimpleNamespace:
        submitted.append(list(command))
        return SimpleNamespace(job_id=str(200 + len(submitted)))

    def fake_run_again(words, *_args, **_kwargs) -> bool:
        started_again.append(list(words))
        if when == "removing":
            switch_bias()
        return True

    monkeypatch.setenv("RASER_CLUSTER_JOB", "1")
    monkeypatch.setattr(scheduler, "main", fake_main)
    monkeypatch.setattr(workflow, "_run_again", fake_run_again)
    assert main(["-b", "field", DEVICE, "-bias", "100"]) == 0
    folder = work / DEVICE / "field" / "runs" / "default"
    waiter = {"command": ["signal", DEVICE], "cwd": str(work), "seed_folder": "seed_1", "generation": ".seed_1.A"}

    def switch_bias() -> None:
        monkeypatch.setattr(workflow, "_running_jobs", lambda path: [])
        assert main(["-b", "field", DEVICE, "-bias", "200"]) == 0
        run_b_path = (folder / "run.json").resolve()
        run_b = json.loads(run_b_path.read_text())
        run_b["waiting"] = [waiter]
        run_b_path.write_text(json.dumps(run_b))

    if when == "removing":
        # The same command still needs to wait on the new bias while its first resume returns.
        workflow._write_record(folder, json.loads((folder / "run.json").read_text()), waiter)

    def solve_first(options: dict[str, Any]) -> None:
        assert options["voltage"] == 100
        if when == "solving":
            switch_bias()

    start_again = workflow._start_again

    def resume(*args: Any, **kwargs: Any) -> None:
        if when == "resuming":
            switch_bias()
        start_again(*args, **kwargs)

    monkeypatch.setattr(workflow, "_start_again", resume)
    monkeypatch.setattr(field, "WORKFLOW", replace(field.WORKFLOW, job=solve_first))
    capsys.readouterr()
    assert main(submitted[0]) == 0
    out = capsys.readouterr().out
    assert "is no longer the run there" in out
    if when == "removing":
        assert started_again == [["signal", DEVICE, "--seed-folder", "seed_1", "--generation", ".seed_1.A"]]
    else:
        assert started_again == []
    current = json.loads((folder / "run.json").read_text())
    assert current["waiting"] == [waiter]
    assert workflow._submitted(folder, 0, "job", current["run_id"]).is_file()
    assert not (folder / "batch" / "job_0.done").exists()


@pytest.mark.parametrize("threads", [1, 8, 16])
def test_field_parser_accepts_positive_thread_counts(threads: int) -> None:
    parsed = build_parser().parse_args(["field", "HPK-Si-PiN", "--threads", str(threads)])
    assert parsed.threads == threads


@pytest.mark.parametrize("threads", ["0", "-2", "1.5", "abc"])
def test_field_parser_rejects_invalid_thread_counts(
    threads: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as error:
        main(["field", "HPK-Si-PiN", "--threads", threads])

    assert error.value.code == 2
    assert "argument --threads: must be a positive integer" in capsys.readouterr().err


@pytest.mark.parametrize("shared", [False, True], ids=["device", "experiment-folder"])
@pytest.mark.parametrize("threads", [None, 16], ids=["default", "explicit"])
def test_field_batch_forwards_only_an_explicit_thread_count(
    work: Path, monkeypatch: pytest.MonkeyPatch, signal_config, shared: bool, threads: int | None
) -> None:
    from raser.stages import field

    name = "HPK-Si-PiN"
    project = work / name
    if shared:
        signal_config(project / "signal", name)
    target = str(project / "signal") if shared else name
    submitted: list[list[str]] = []
    handed: list[int | None] = []

    def submit(_destination, command, _mem, is_test=False):
        submitted.append(list(command))
        return types.SimpleNamespace(job_id="100")

    def record_job(options: dict[str, Any]) -> None:
        handed.append(options.get("threads"))

    monkeypatch.setattr(scheduler, "main", submit)
    monkeypatch.setattr(field, "WORKFLOW", replace(field.WORKFLOW, job=record_job))

    flag = [] if threads is None else ["--threads", str(threads)]
    assert main(["field", target, "-b", *flag]) == 0
    (child,) = submitted
    assert vars(build_parser().parse_args(child)).get("threads") == threads
    assert any(word.startswith("--threads") for word in child) == (threads is not None)
    record = Path(child[child.index("--job-dir") + 1]) / "run.json"
    assert "threads" not in record.read_text()
    assert main(child) == 0
    assert handed == [threads]


def test_field_shared_batch_reuses_same_folder_when_only_threads_changes(
    work: Path, monkeypatch: pytest.MonkeyPatch, signal_config
) -> None:
    name = "HPK-Si-PiN"
    project = work / name
    signal_config(project / "signal", name)
    submitted: list[list[str]] = []

    def submit(_destination, command, _mem, is_test=False):
        submitted.append(list(command))
        return types.SimpleNamespace(job_id=str(100 + len(submitted)))

    monkeypatch.setattr(scheduler, "main", submit)
    monkeypatch.setattr(
        scheduler,
        "alive_jobs",
        lambda: scheduler.LiveJobs(clusters=frozenset({"101", "102"}), procs=frozenset()),
    )

    assert main(["field", str(project / "signal"), "-b", "--threads", "16"]) == 0
    assert len(submitted) == 1
    assert "--threads" in submitted[0]
    shared_folders = sorted((project / "field" / "runs").glob("shared_*"))
    assert len(shared_folders) == 1
    record = shared_folders[0] / "run.json"
    assert "threads" not in record.read_text()

    # Rerunning without --threads or with another --threads reuses the same
    # shared_<id> run folder and does not submit a duplicate cluster job.
    assert main(["field", str(project / "signal"), "-b"]) == 0
    assert main(["field", str(project / "signal"), "-b", "--threads", "4"]) == 0
    assert len(submitted) == 1
    assert sorted((project / "field" / "runs").glob("shared_*")) == shared_folders
    assert "threads" not in record.read_text()


@pytest.mark.devsim
def test_thread_override_is_used_for_solve_and_cv_without_changing_the_field_node(
    work: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import devsim

    from raser.core.field import solver_section

    monkeypatch.setenv("SLURM_CPUS_PER_TASK", "1")
    monkeypatch.setenv("RASER_LOCAL_WORKERS", "8")
    seen_threads: list[int] = []
    real_solve = devsim.solve

    def record_solve(*args: Any, **kwargs: Any) -> Any:
        seen_threads.append(int(devsim.get_parameter(name="threads_available")))
        return real_solve(*args, **kwargs)

    monkeypatch.setattr(devsim, "solve", record_solve)
    name = "HPK-Si-PiN"
    folder = work / name / "field"
    command = ["field", name, "-bias", "10"]
    solver_section._empty_devsim()
    try:
        assert main([*command, "-iv", "--threads", "8"]) == 0
        assert seen_threads
        assert set(seen_threads) == {8}
        assert list(devsim.get_device_list()) == []
        assert list(devsim.get_mesh_list()) == []
        (node_file,) = (folder / "nodes").glob("*/node.json")
        saved = node_file.with_name("10.0V.parameters.json")
        before = node_file.read_bytes()
        parameters = saved.read_bytes()
        config = (folder / "config.json").read_bytes()
        for content in (before, parameters, config):
            assert b"threads" not in content

        seen_threads.clear()
        capsys.readouterr()
        assert main([*command, "-iv", "--threads", "1"]) == 0
        assert "already solved" in capsys.readouterr().out
        assert seen_threads == []
        assert list((folder / "nodes").glob("*/node.json")) == [node_file]
        assert node_file.read_bytes() == before
        assert saved.read_bytes() == parameters
        assert (folder / "config.json").read_bytes() == config

        assert main([*command, "-cv", "--threads", "16"]) == 0
        assert seen_threads
        assert set(seen_threads) == {16}
        assert list(devsim.get_device_list()) == []
        assert list(devsim.get_mesh_list()) == []
        assert node_file.with_name("10.0V.cv.json").is_file()
        assert list((folder / "nodes").glob("*/node.json")) == [node_file]
        assert b"threads" not in node_file.read_bytes()
    finally:
        solver_section._empty_devsim()

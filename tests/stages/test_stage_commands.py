from __future__ import annotations

import json
import os
import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from raser_app.cflm import PADS
from raser_app.cflm import WORKFLOW as CFLM
from raser_bench.signal import WORKFLOW
from raser.cli.raser import build_parser
from raser.cli.raser import main
from raser.lifecycle import jobs
from raser.lifecycle import workflow as workflow_mod
from raser.lifecycle.workflow import read_config
from raser.lifecycle.workflow import written_config
from raser.stages import chain
from raser.stages import field
from raser.stages import stage_commands
from raser.supports import paths
from raser.supports.paths import app_component_root


EXAMPLES = Path(__file__).resolve().parents[2] / "examples"


@pytest.fixture
def work_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fields_ready: None) -> Path:
    root = tmp_path / "work"
    monkeypatch.setenv("RASER_WORK_PATH", str(root))
    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)
    monkeypatch.delenv("RASER_COMPONENT_PATH", raising=False)
    monkeypatch.chdir(tmp_path)
    return root


def _config(workflow, scan: dict | None = None) -> dict:
    """config.json of the example of `workflow`, on HPK-Si-PiN, with `scan`."""
    example = EXAMPLES / ("cflm" if workflow is CFLM else "HPK-Si-PiN/signal")
    held = read_config(workflow, example)
    return written_config(
        workflow, {**held, "device": "HPK-Si-PiN", "scan": {**held.get("scan", {}), **(scan or {})}}
    )


def _field_config(folder: Path) -> None:
    """config.json of the field of HPK-Si-PiN, all of its settings."""
    folder.mkdir(parents=True)
    (folder / "config.json").write_text(
        json.dumps(
            {"workflow": "field", "device": "HPK-Si-PiN", "set": {"irradiation_flux": None, "mode": "full"}, "scan": {}}
        )
    )


def _slices(out: str) -> list[str]:
    return [line.split()[0] for line in out.splitlines() if line.startswith("  ")]


def test_a_stage_command_on_a_device_runs_its_signal_up_to_that_stage(
    work_root: Path, capsys: pytest.CaptureFixture[str], signal_config
) -> None:
    signal_config(work_root / "HPK-Si-PiN" / "signal", "HPK-Si-PiN")

    assert main(["current", "HPK-Si-PiN", "--seed", "1", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0].startswith(f"{work_root / 'HPK-Si-PiN' / 'signal' / 'seed_1'}: ")
    assert _slices(out) == ["deposit", "field", "current"]

    assert main(["dep", "HPK-Si-PiN", "--seed", "1", "--dry-run"]) == 0  # the short command
    assert _slices(capsys.readouterr().out) == ["deposit"]


def test_a_stage_command_on_an_experiment_folder_runs_that_experiment_and_records_full_names(
    work_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], signal_config
) -> None:
    submitted: list[tuple[str, ...]] = []
    monkeypatch.setattr(jobs, "run_indexed_jobs", lambda prefix, tail, *a, **k: submitted.append((*prefix, *tail[:3])))
    experiment = work_root / "HPK-Si-PiN" / "signal"
    signal_config(experiment, "HPK-Si-PiN")

    assert main(["rdo", "HPK-Si-PiN", "--seed", "1", "-s", "2"]) == 0  # makes work/HPK-Si-PiN/signal
    assert main(["signal", "HPK-Si-PiN", "--seed", "1", "-s", "2"]) == 0
    submitted.clear()
    capsys.readouterr()
    assert main(["cur", str(experiment), "--seed", "2", "-s", "2"]) == 0

    assert _slices(capsys.readouterr().out) == ["deposit", "field", "current"]
    assert submitted == [("signal", "HPK-Si-PiN", "--job-slices", "deposit,field,current")]
    signal = json.loads((work_root / "HPK-Si-PiN" / "signal" / "config.json").read_text())
    assert signal["workflow"] == "signal"


def test_a_target_that_is_neither_an_experiment_nor_a_device_says_both_ways(work_root: Path) -> None:
    with pytest.raises(SystemExit, match="neither an experiment folder .* nor a device"):
        main(["readout", "no-such-thing", "--dry-run"])


# Deliberate mistake that turns this red: make the signal folder and its config when there is none.
def test_a_stage_command_on_a_device_without_a_signal_config_is_refused(work_root: Path) -> None:
    with pytest.raises(FileNotFoundError) as refused:
        main(["current", "HPK-Si-PiN", "--seed", "1", "--dry-run"])

    assert "HPK-Si-PiN/signal/config.json" in str(refused.value)
    assert not (work_root / "HPK-Si-PiN" / "signal").exists()


def test_a_short_command_hands_its_jobs_the_full_name(
    work_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    submitted: list[tuple[str, ...]] = []
    monkeypatch.setattr(jobs, "run_indexed_jobs", lambda prefix, tail, *a, **k: submitted.append(tuple(prefix)))
    _field_config(work_root / "HPK-Si-PiN" / "field")

    assert main(["-b", "fld", "HPK-Si-PiN"]) == 0

    assert submitted == [("field",)]


def test_raser_field_on_an_experiment_solves_the_fields_its_points_need_and_runs_none_of_its_jobs(
    work_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raser.stages import field

    started: list[float] = []
    monkeypatch.setattr(field.SHARED, "ready", lambda options, files: None)
    monkeypatch.setattr(field.SHARED, "start", lambda kwargs, options, files: started.append(options["field.voltage"]))
    monkeypatch.setattr(jobs, "run_indexed_jobs", lambda *a, **k: pytest.fail("submitted"))
    experiment = work_root / "HPK-Si-PiN" / "signal"
    experiment.mkdir(parents=True)
    config = _config(WORKFLOW, {"field.voltage": [100, 300]})
    (experiment / "config.json").write_text(json.dumps(config))

    assert main(["-b", "fld", str(experiment)]) == 0

    assert sorted(started) == [100, 300]
    assert sorted(path.name for path in experiment.iterdir()) == ["config.json"]


def test_raser_field_in_an_experiment_folder_takes_that_folder_without_a_target(
    work_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raser.stages import field

    started: list[float] = []
    monkeypatch.setattr(field.SHARED, "ready", lambda options, files: None)
    monkeypatch.setattr(field.SHARED, "start", lambda kwargs, options, files: started.append(options["field.voltage"]))
    monkeypatch.setattr(jobs, "run_indexed_jobs", lambda *a, **k: pytest.fail("submitted"))
    experiment = work_root / "HPK-Si-PiN" / "signal"
    experiment.mkdir(parents=True)
    (experiment / "config.json").write_text(json.dumps(_config(WORKFLOW, {"field.voltage": [100, 300]})))
    monkeypatch.chdir(experiment)

    assert main(["-b", "fld"]) == 0

    assert sorted(started) == [100, 300]
    assert sorted(path.name for path in experiment.iterdir()) == ["config.json"]


def test_a_stage_command_in_an_experiment_folder_takes_that_folder_without_a_target(
    work_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], signal_config
) -> None:
    monkeypatch.setattr(jobs, "run_indexed_jobs", lambda *a, **k: None)
    experiment = work_root / "HPK-Si-PiN" / "signal"
    signal_config(experiment, "HPK-Si-PiN")
    monkeypatch.chdir(experiment)

    assert main(["rdo", "--dry-run"]) == 0

    assert _slices(capsys.readouterr().out) == ["deposit", "field", "current", "readout"]

    assert main(["digi", "--dry-run"]) == 0

    assert _slices(capsys.readouterr().out) == [
        "deposit",
        "field",
        "current",
        "readout",
        "digitizer",
    ]


def test_a_stage_command_without_a_target_outside_an_experiment_names_both_ways(work_root: Path) -> None:
    with pytest.raises(SystemExit, match="give an experiment folder or a device"):
        main(["rdo", "--dry-run"])


def test_raser_field_on_the_field_itself_names_its_device(work_root: Path) -> None:
    folder = work_root / "HPK-Si-PiN" / "field"
    folder.mkdir(parents=True)
    (folder / "config.json").write_text(json.dumps({"workflow": "field", "device": "HPK-Si-PiN"}))

    with pytest.raises(SystemExit, match="raser field HPK-Si-PiN"):
        main(["field", str(folder)])


def test_a_stage_command_on_an_experiment_with_a_slice_per_position_runs_all_of_them_up_to_that_stage(
    work_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    experiment = work_root / "HPK-Si-PiN" / "cflm"
    experiment.mkdir(parents=True)
    (experiment / "config.json").write_text(json.dumps(_config(CFLM)))

    assert main(["current", str(experiment), "--seed", "1", "--dry-run"]) == 0

    ran = _slices(capsys.readouterr().out)
    assert ran[:2] == ["deposit", "field"]
    assert ran[2:] == [f"current.{pad}" for pad in PADS]


def test_a_batch_stage_command_given_a_relative_folder_records_where_it_is(
    work_root: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, signal_config
) -> None:
    monkeypatch.setattr(jobs, "run_indexed_jobs", lambda *a, **k: None)
    signal_config(work_root / "HPK-Si-PiN" / "signal", "HPK-Si-PiN")
    assert main(["rdo", "HPK-Si-PiN", "--seed", "1", "--dry-run"]) == 0
    experiment = work_root / "HPK-Si-PiN" / "signal"
    experiment.mkdir(parents=True, exist_ok=True)
    (experiment / "config.json").write_text(json.dumps(_config(WORKFLOW)))

    assert main(["-b", "cur", "work/HPK-Si-PiN/signal", "--seed", "1"]) == 0

    record = json.loads((experiment / "seed_1" / "run.json").read_text())
    target = record["command"][record["command"].index("cur") + 1]
    assert Path(record["cwd"], target).resolve() == experiment.resolve()


def test_raser_field_on_an_experiment_solves_only_the_points_from_config_json(
    work_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raser.stages import field

    started: list[float] = []
    monkeypatch.setattr(field.SHARED, "ready", lambda options, files: None)
    monkeypatch.setattr(field.SHARED, "start", lambda kwargs, options, files: started.append(options["field.voltage"]))
    experiment = work_root / "HPK-Si-PiN" / "signal"
    experiment.mkdir(parents=True)
    config = _config(WORKFLOW, {"field.voltage": [200]})
    (experiment / "config.json").write_text(json.dumps(config))
    before = (experiment / "config.json").read_bytes()

    assert main(["-b", "fld", str(experiment)]) == 0

    assert started == [200]
    assert (experiment / "config.json").read_bytes() == before
    with pytest.raises(SystemExit) as stopped:
        main(["-b", "fld", str(experiment), "--scan", "field.voltage=200"])
    assert stopped.value.code == 2


def test_reco_runs_the_chain_up_to_the_reconstruction_of_the_waveforms(
    work_root: Path, capsys: pytest.CaptureFixture[str], signal_config
) -> None:
    signal_config(work_root / "HPK-Si-PiN" / "signal", "HPK-Si-PiN", **{"reconstruction.edge": "rising"})

    assert main(["reco", "HPK-Si-PiN", "--seed", "1", "--dry-run"]) == 0

    assert _slices(capsys.readouterr().out) == ["deposit", "field", "current", "readout", "digitizer", "trigger", "reconstruction"]


def test_ana_is_the_last_stage_of_the_chain_and_the_whole_chain_ends_in_it(
    work_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], signal_config
) -> None:
    from raser.stages import analysis

    analysed: list[tuple[Path, str]] = []
    monkeypatch.setattr(analysis, "collect", lambda root: analysed.append((root, os.environ["RASER_COMPONENT_PATH"])))
    monkeypatch.setattr(jobs, "run_indexed_jobs", lambda *a, **k: None)
    experiment = work_root / "HPK-Si-PiN" / "signal"
    signal_config(experiment, "HPK-Si-PiN")

    assert main(["ana", "HPK-Si-PiN", "--seed", "1", "-s", "2"]) == 0  # every slice before it, then the analysis
    assert _slices(capsys.readouterr().out) == ["deposit", "field", "current", "readout", "digitizer", "trigger", "reconstruction"]
    assert main(["signal", "HPK-Si-PiN", "--seed", "1", "-s", "2"]) == 0  # the command of the experiment too
    assert main(["rdo", str(experiment), "--seed", "1", "-s", "2"]) == 0  # a stage before it stops there

    assert [root for root, _ in analysed] == [experiment, experiment]
    # the components are found as the command of the experiment finds them
    assert analysed[0][1].split(os.pathsep)[0] == str(app_component_root("raser_bench/signal"))


def test_ana_on_an_experiment_whose_chain_has_no_analysis_says_so(work_root: Path) -> None:
    experiment = work_root / "cflm"
    experiment.mkdir(parents=True)
    (experiment / "config.json").write_text(json.dumps({"workflow": "cflm", "device": "HPK-Si-PiN"}))

    with pytest.raises(SystemExit, match="has no analysis slice"):
        main(["ana", str(experiment)])


def test_gen_takes_the_place_of_the_events_a_job_records_and_both_at_once_are_refused(
    work_root: Path, monkeypatch: pytest.MonkeyPatch, signal_config
) -> None:
    monkeypatch.setattr(jobs, "run_indexed_jobs", lambda *a, **k: None)
    experiment = work_root / "HPK-Si-PiN" / "signal"
    signal_config(experiment, "HPK-Si-PiN", **{"deposit.generated_per_job": 30, "deposit.events_per_job": None})

    assert main(["dep", "HPK-Si-PiN", "--seed", "1", "-s", "2"]) == 0

    options = json.loads((experiment / "seed_1" / "run.json").read_text())["options"]
    assert options["deposit.generated_per_job"] == 30 and "deposit.events_per_job" not in options
    signal_config(experiment, "HPK-Si-PiN", **{"deposit.generated_per_job": 30, "deposit.events_per_job": 5})
    with pytest.raises(ValueError, match="deposit.events_per_job and deposit.generated_per_job are given at once"):
        main(["dep", "HPK-Si-PiN", "--seed", "2", "-s", "2"])


@pytest.mark.parametrize(
    ("app", "stage_cmd"),
    [
        ("bmos", "deposit"),
        ("bmos", "current"),
        ("cflm", "current"),
        ("hbf", "current"),
    ],
)
def test_a_stage_command_on_an_application_with_a_device_omits_the_device_from_job_commands(
    work_root: Path, monkeypatch: pytest.MonkeyPatch, app: str, stage_cmd: str
) -> None:
    submitted: list[tuple[tuple[str, ...], list[str], str]] = []

    def capture(prefix, tail, count, *, destination, **kwargs):
        submitted.append((tuple(prefix), list(tail), destination))

    monkeypatch.setattr(jobs, "run_indexed_jobs", capture)
    experiment = work_root / app
    experiment.mkdir(parents=True)
    shutil.copyfile(EXAMPLES / app / "config.json", experiment / "config.json")
    device = json.loads((experiment / "config.json").read_text())["device"]

    assert main([stage_cmd, str(experiment), "--seed", "1", "-s", "2"]) == 0

    assert len(submitted) == 1
    prefix, tail, destination = submitted[0]
    assert prefix == (app,)
    assert destination == "."
    assert device not in tail
    assert tail[0] == "--job-slices"
    parsed = vars(build_parser().parse_args([*prefix, *tail, "--job-index", "0"]))
    assert parsed["_command"] == app
    assert parsed["_application"] is True

    if app == "bmos" and stage_cmd == "current":
        submitted.clear()
        monkeypatch.chdir(experiment)
        assert main(["cur", "--seed", "2", "-s", "2"]) == 0
        assert len(submitted) == 1
        assert submitted[0][0] == ("bmos",)
        assert submitted[0][2] == "."
        assert device not in submitted[0][1]


def _application_with_its_device_field(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, app: str, device_project: Path
) -> tuple[list[Path], list[str | None]]:
    """work/<app> from the example's config.json, with the field of its device
    ready in `device_project`; what the field and current slices are given."""
    experiment = tmp_path / "work" / app
    experiment.mkdir(parents=True)
    shutil.copyfile(EXAMPLES / app / "config.json", experiment / "config.json")
    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)
    monkeypatch.delenv("RASER_COMPONENT_PATH", raising=False)
    monkeypatch.delenv("RASER_CALL_PATH", raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(workflow_mod, "_commit", lambda: "abc")
    monkeypatch.setattr("raser.core.seeding.seed_generators", lambda seed: None)

    node = device_project / "field" / "nodes" / "aaaaaaaaaaaa"
    node.mkdir(parents=True)
    seen_field_projects: list[Path] = []
    seen_current_field_projects: list[str | None] = []

    def ready(options, files):
        seen_field_projects.append(paths.project_root().resolve())
        return node

    monkeypatch.setattr(field.SHARED, "ready", ready)
    monkeypatch.setattr(field.SHARED, "stamp", lambda options, files: "aaaaaaaaaaaa")

    build_parser()  # the commands' parsers register their workflows
    base_flow = workflow_mod.WORKFLOWS[app]
    stubbed_slices = tuple(
        piece
        if piece.name == "field"
        else replace(
            piece,
            run=(lambda opts: seen_current_field_projects.append(chain._of(opts, None).get("_field_project")))
            if piece.name.startswith("current")
            else (lambda opts: None),
        )
        for piece in base_flow.slices
    )
    patched_workflows = {**workflow_mod.WORKFLOWS, app: replace(base_flow, slices=stubbed_slices)}
    monkeypatch.setattr(stage_commands, "WORKFLOWS", patched_workflows)
    monkeypatch.setattr(field, "WORKFLOWS", patched_workflows)
    return seen_field_projects, seen_current_field_projects


@pytest.mark.parametrize("relative", [False, True], ids=["absolute-work", "relative-work"])
@pytest.mark.parametrize("app", ["bmos", "cflm"])
def test_a_stage_command_on_an_application_looks_for_its_field_in_its_device_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, app: str, relative: bool
) -> None:
    # A relative RASER_WORK_PATH names the work/ of the folder the command is
    # given in, also after the command moves into the experiment folder.
    work = tmp_path / "work"
    examples = tmp_path / "examples"
    (examples / "NJU-PiN").mkdir(parents=True)
    monkeypatch.setattr(paths, "examples_root", lambda: examples)
    monkeypatch.setattr(chain, "examples_root", lambda: examples)
    monkeypatch.setenv("RASER_WORK_PATH", "work" if relative else str(work))
    target = f"work/{app}" if relative else str(work / app)
    expected_device_project = (work / "NJU-PiN").resolve()
    seen_field_projects, seen_current_field_projects = _application_with_its_device_field(
        tmp_path, monkeypatch, app, expected_device_project
    )

    assert main(["current", target, "--seed", "1"]) == 0

    assert seen_field_projects
    assert set(seen_field_projects) == {expected_device_project}
    assert len(seen_current_field_projects) == (24 if app == "cflm" else 1)
    assert set(seen_current_field_projects) == {str(expected_device_project)}

    seen_field_projects.clear()
    assert main(["field", target]) == 0
    assert seen_field_projects == [expected_device_project]


def test_installed_as_a_package_a_stage_command_finds_a_device_in_the_folder_it_is_given_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Installed as a package: work/ and ./NJU-PiN are those of the folder the
    # command is given in, not of the experiment folder it moves into.
    installed = paths.default_work_root
    monkeypatch.setattr(paths, "default_work_root", lambda tree=None, cwd=None: installed(None, cwd))
    monkeypatch.delenv("RASER_WORK_PATH", raising=False)
    examples = tmp_path / "examples"
    examples.mkdir()
    monkeypatch.setattr(paths, "examples_root", lambda: examples)
    monkeypatch.setattr(chain, "examples_root", lambda: examples)
    expected_device_project = (tmp_path / "NJU-PiN").resolve()
    seen_field_projects, seen_current_field_projects = _application_with_its_device_field(
        tmp_path, monkeypatch, "bmos", expected_device_project
    )

    assert main(["current", "work/bmos", "--seed", "1"]) == 0

    assert set(seen_field_projects) == {expected_device_project}
    assert seen_current_field_projects == [str(expected_device_project)]
    seen_field_projects.clear()
    assert main(["field", "work/bmos"]) == 0
    assert seen_field_projects == [expected_device_project]


def test_a_job_script_queued_for_the_host_carries_the_folders_the_command_was_planned_with(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The host runs the queued job later, from elsewhere, without
    # RASER_WORK_PATH: the script itself says where work/ is.
    examples = tmp_path / "examples"
    (examples / "NJU-PiN").mkdir(parents=True)
    monkeypatch.setattr(paths, "examples_root", lambda: examples)
    monkeypatch.setattr(chain, "examples_root", lambda: examples)
    monkeypatch.setenv("RASER_WORK_PATH", "work")
    monkeypatch.setenv("RASER_SCHEDULER", "condor")
    monkeypatch.setenv("RASER_SUBMIT_QUEUE", str(tmp_path / "queue.txt"))
    monkeypatch.delenv("RASER_CLUSTER_JOB", raising=False)
    _application_with_its_device_field(tmp_path, monkeypatch, "bmos", tmp_path / "work" / "NJU-PiN")

    assert main(["-b", "current", "work/bmos", "--seed", "1"]) == 0

    scripts = sorted((tmp_path / "work" / "bmos" / "jobs").glob("*.job"))
    assert scripts
    assert len((tmp_path / "queue.txt").read_text().splitlines()) == len(scripts)
    for script in scripts:
        lines = script.read_text().splitlines()
        assert f"export RASER_CALL_PATH={tmp_path}" in lines
        assert f"export RASER_WORK_PATH={tmp_path / 'work'}" in lines

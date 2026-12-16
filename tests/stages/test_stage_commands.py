from __future__ import annotations

import json
import os
import shlex
import shutil
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from raser_app.cflm import PADS
from raser_app.cflm import WORKFLOW as CFLM
from raser_bench.signal import WORKFLOW
from raser.cli.raser import build_parser
from raser.cli.raser import main
from raser.supports.components import load_component
from raser.lifecycle import jobs
from raser.lifecycle import workflow as workflow_mod
from raser.lifecycle.workflow import read_config
from raser.lifecycle.new import new as new_project
from raser.lifecycle.workflow import written_config
from raser.stages import chain
from raser.stages import field
from raser.stages import stage_commands
from raser.supports import paths
from raser.supports.paths import app_component_root


EXAMPLES = Path(__file__).resolve().parents[2] / "src" / "raser" / "templates"


@pytest.mark.parametrize(
    ("args", "flag"),
    [
        (["--batch"], "-b/--batch"),
        (["--test"], "-t/--test"),
        (["--dry-run"], "--dry-run"),
        (["-s", "2"], "-s/--jobs"),
        (["--jobs", "1"], "-s/--jobs"),
        (["-mem", "1"], "-mem"),
        (["-mem", "3"], "-mem"),
        (["--run-job", "2"], "--run-job"),
        (["--run-job"], "--run-job"),
    ],
)
def test_preview_rejects_job_options_before_copying_a_template(args, flag):
    with pytest.raises(SystemExit) as stopped:
        main(["dep", "--draw", "HPK-Si-PiN", *args])
    assert str(stopped.value) == f"raser deposit --draw: does not support {flag}"
    assert not Path("HPK-Si-PiN").exists()


def test_deposit_draw_rejects_seed_and_no_driver_option(capsys):
    with pytest.raises(SystemExit) as stopped:
        main(["deposit", "--draw", "HPK-Si-PiN", "--seed", "3"])
    assert str(stopped.value) == "raser deposit --draw: does not support --seed"
    with pytest.raises(SystemExit) as driver:
        main(["deposit", "--driver", "OGL", "HPK-Si-PiN"])
    assert driver.value.code == 2
    assert "unrecognized arguments: --driver" in capsys.readouterr().err
    assert not Path("HPK-Si-PiN").exists()


def test_field_and_network_draw_report_their_own_run_options() -> None:
    flags = ["--dry-run", "--generation", "1"]
    with pytest.raises(SystemExit) as field_error:
        main(["-b", "-t", "field", "--draw", "HPK-Si-PiN", *flags])
    assert (
        str(field_error.value)
        == "raser field --draw: does not support -b/--batch, -t/--test, --dry-run, --generation"
    )

    with pytest.raises(SystemExit) as network_error:
        main(["-b", "-t", "readout", "HEPHY-SiC-AC-LGAD", "--draw", "network", *flags])
    assert (
        str(network_error.value)
        == "--draw network does not take -b/--batch, --dry-run, -t/--test; pass only [path], --at and --set"
    )


@pytest.fixture
def work_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fields_ready: None
) -> Path:
    root = tmp_path / "work"
    root.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(root)
    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)
    monkeypatch.delenv("RASER_COMPONENT_PATH", raising=False)
    return root


def _config(workflow, scan: dict | None = None) -> dict:
    """config.json of the example of `workflow`, on HPK-Si-PiN, with `scan`."""
    example = EXAMPLES / ("cflm" if workflow is CFLM else "HPK-Si-PiN/signal")
    held = read_config(workflow, example)
    return written_config(
        workflow,
        {
            **held,
            "device": "HPK-Si-PiN",
            "scan": {**held.get("scan", {}), **(scan or {})},
        },
    )


def _field_config(folder: Path) -> None:
    """config.json of the field of HPK-Si-PiN, all of its settings."""
    folder.mkdir(parents=True)
    (folder / "config.json").write_text(
        (EXAMPLES / "HPK-Si-PiN" / "field" / "config.json").read_text()
    )


def _slices(out: str) -> list[str]:
    return [line.split()[0] for line in out.splitlines() if line.startswith("  ")]


def test_a_stage_command_on_a_device_runs_its_signal_up_to_that_stage(
    work_root: Path, capsys: pytest.CaptureFixture[str], signal_config
) -> None:
    signal_config(work_root / "HPK-Si-PiN" / "signal", "HPK-Si-PiN")

    assert main(["current", "HPK-Si-PiN", "--seed", "1", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0].startswith(
        f"{work_root / 'HPK-Si-PiN' / 'signal' / 'runs' / 'default' / 'seed_1'}: "
    )
    assert _slices(out) == ["deposit", "field", "current"]

    assert (
        main(["dep", "HPK-Si-PiN", "--seed", "1", "--dry-run"]) == 0
    )  # the short command
    assert _slices(capsys.readouterr().out) == ["deposit"]


def test_a_stage_command_on_an_experiment_folder_runs_that_experiment_and_records_full_names(
    work_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    signal_config,
) -> None:
    submitted: list[tuple[str, ...]] = []
    monkeypatch.setattr(
        jobs,
        "run_indexed_jobs",
        lambda prefix, tail, *a, **k: submitted.append((*prefix, *tail[:3])),
    )
    experiment = work_root / "HPK-Si-PiN" / "signal"
    signal_config(experiment, "HPK-Si-PiN")

    assert (
        main(["rdo", "HPK-Si-PiN", "--seed", "1", "-s", "2"]) == 0
    )  # makes work/HPK-Si-PiN/signal
    assert main(["signal", "HPK-Si-PiN", "--seed", "1", "-s", "2"]) == 0
    submitted.clear()
    capsys.readouterr()
    assert main(["cur", str(experiment), "--seed", "2", "-s", "2"]) == 0

    assert _slices(capsys.readouterr().out) == ["deposit", "field", "current"]
    assert submitted == [
        ("signal", "HPK-Si-PiN", "--job-slices", "deposit,field,current")
    ]
    signal = json.loads(
        (work_root / "HPK-Si-PiN" / "signal" / "config.json").read_text()
    )
    assert signal["workflow"] == "signal"


# Deliberate mistake that turns this red: make the signal folder and its config when there is none.
def test_a_stage_command_on_a_device_without_a_signal_config_is_refused(
    work_root: Path,
) -> None:
    (work_root / "HPK-Si-PiN" / "field").mkdir(parents=True)
    with pytest.raises(FileNotFoundError) as refused:
        main(["current", "HPK-Si-PiN", "--seed", "1", "--dry-run"])

    assert "HPK-Si-PiN/signal/config.json" in str(refused.value)
    assert not (work_root / "HPK-Si-PiN" / "signal").exists()


def test_a_short_command_hands_its_jobs_the_full_name(
    work_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    submitted: list[tuple[str, ...]] = []
    monkeypatch.setattr(
        jobs,
        "run_indexed_jobs",
        lambda prefix, tail, *a, **k: submitted.append(tuple(prefix)),
    )
    _field_config(work_root / "HPK-Si-PiN" / "field")

    assert main(["-b", "fld", "HPK-Si-PiN"]) == 0

    assert submitted == [("field",)]


def test_raser_field_on_an_experiment_solves_the_fields_its_points_need_and_runs_none_of_its_jobs(
    work_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raser.stages import field

    started: list[float] = []
    monkeypatch.setattr(field.SHARED, "ready", lambda options, files: None)
    monkeypatch.setattr(field.SHARED, "snapshot_of", None)
    monkeypatch.setattr(
        field.SHARED,
        "start",
        lambda kwargs, options, files: started.append(options["field.voltage"]),
    )
    monkeypatch.setattr(
        jobs, "run_indexed_jobs", lambda *a, **k: pytest.fail("submitted")
    )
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
    monkeypatch.setattr(field.SHARED, "snapshot_of", None)
    monkeypatch.setattr(
        field.SHARED,
        "start",
        lambda kwargs, options, files: started.append(options["field.voltage"]),
    )
    monkeypatch.setattr(
        jobs, "run_indexed_jobs", lambda *a, **k: pytest.fail("submitted")
    )
    experiment = work_root / "HPK-Si-PiN" / "signal"
    experiment.mkdir(parents=True)
    (experiment / "config.json").write_text(
        json.dumps(_config(WORKFLOW, {"field.voltage": [100, 300]}))
    )
    monkeypatch.chdir(experiment)

    assert main(["-b", "fld"]) == 0

    assert sorted(started) == [100, 300]
    assert sorted(path.name for path in experiment.iterdir()) == ["config.json"]


def test_a_stage_command_in_an_experiment_folder_takes_that_folder_without_a_target(
    work_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    signal_config,
) -> None:
    monkeypatch.setattr(jobs, "run_indexed_jobs", lambda *a, **k: None)
    experiment = work_root / "HPK-Si-PiN" / "signal"
    signal_config(experiment, "HPK-Si-PiN")
    monkeypatch.chdir(experiment)

    assert main(["rdo", "--dry-run"]) == 0

    assert _slices(capsys.readouterr().out) == [
        "deposit",
        "field",
        "current",
        "readout",
    ]

    assert main(["digi", "--dry-run"]) == 0

    assert _slices(capsys.readouterr().out) == [
        "deposit",
        "field",
        "current",
        "readout",
        "digitizer",
    ]


def test_a_stage_command_without_a_target_outside_an_experiment_names_both_ways(
    work_root: Path,
) -> None:
    with pytest.raises(SystemExit, match="give an experiment folder or a device"):
        main(["rdo", "--dry-run"])


def test_raser_field_on_the_field_itself_names_its_device(work_root: Path) -> None:
    folder = work_root / "HPK-Si-PiN" / "field"
    folder.mkdir(parents=True)
    (folder / "config.json").write_text(
        json.dumps({"workflow": "field", "device": "HPK-Si-PiN"})
    )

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

    # Independent single point with ready field: no dependent point, so no own `command`
    # and a cluster job finishing it does not restart the CLI.
    assert main(["-b", "cur", "HPK-Si-PiN/signal", "--seed", "1"]) == 0
    default_dir = experiment / "runs" / "default" / "seed_1"
    single_record = json.loads((default_dir / "run.json").read_text())
    assert "command" not in single_record
    restarted: list[tuple[list[str], str]] = []

    def _record_restart(words: list[str], **kw: Any) -> Any:
        restarted.append((words[3:], kw["cwd"]))
        return type("R", (), {"returncode": 0})()

    with monkeypatch.context() as mp:
        mp.setenv("RASER_CLUSTER_JOB", "1")
        mp.setattr(workflow_mod.subprocess, "run", _record_restart)
        assert (
            workflow_mod._start_again(WORKFLOW, single_record, default_dir, progress=True)
            is False
        )
    assert restarted == []

    # When its shared field is not ready, `_waiting["command"]` records the resolved folder.
    field_starts: list[dict] = []
    with monkeypatch.context() as mp:
        mp.setattr(field.SHARED, "ready", lambda o, f: None)
        mp.setattr(field.SHARED, "snapshot_of", None)
        mp.setattr(field.SHARED, "start", lambda kwargs, o, f: field_starts.append(kwargs))
        assert main(["-b", "cur", "HPK-Si-PiN/signal", "--seed", "1"]) == 0
    assert len(field_starts) == 1
    waiting = field_starts[0]["_waiting"]
    waiting_target = waiting["command"][waiting["command"].index("cur") + 1]
    assert Path(waiting_target).is_absolute()
    assert Path(waiting["cwd"], waiting_target).resolve() == experiment.resolve()

    # Cross-point scan sharing `deposit`: the upstream holder (`default`) records `command`
    # with the resolved folder so a cluster job restarts it for waiting points; leaves do not.
    (experiment / "config.json").write_text(
        json.dumps(_config(WORKFLOW, {"field.voltage": [100, 200]}))
    )
    assert main(["-b", "cur", "HPK-Si-PiN/signal", "--seed", "1"]) == 0

    upstream = json.loads((default_dir / "run.json").read_text())
    target = upstream["command"][upstream["command"].index("cur") + 1]
    assert Path(target).is_absolute()
    assert Path(upstream["cwd"], target).resolve() == experiment.resolve()
    for leaf in ("voltage_100", "voltage_200"):
        leaf_record = json.loads(
            (experiment / "runs" / leaf / "seed_1" / "run.json").read_text()
        )
        assert "command" not in leaf_record

    # Completing the upstream job on the cluster restarts the recorded command.
    with monkeypatch.context() as mp:
        mp.setenv("RASER_CLUSTER_JOB", "1")
        mp.setattr(workflow_mod.subprocess, "run", _record_restart)
        assert workflow_mod._start_again(WORKFLOW, upstream, default_dir, progress=True) is True
    assert len(restarted) == 1
    restarted_words, restarted_cwd = restarted[0]
    restarted_target = restarted_words[restarted_words.index("cur") + 1]
    assert Path(restarted_cwd, restarted_target).resolve() == experiment.resolve()


def test_raser_field_on_an_experiment_solves_only_the_points_from_config_json(
    work_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raser.stages import field

    started: list[float] = []
    monkeypatch.setattr(field.SHARED, "ready", lambda options, files: None)
    monkeypatch.setattr(field.SHARED, "snapshot_of", None)
    monkeypatch.setattr(
        field.SHARED,
        "start",
        lambda kwargs, options, files: started.append(options["field.voltage"]),
    )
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
    signal_config(
        work_root / "HPK-Si-PiN" / "signal",
        "HPK-Si-PiN",
        **{"reconstruction.edge": "rising"},
    )

    assert main(["reco", "HPK-Si-PiN", "--seed", "1", "--dry-run"]) == 0

    assert _slices(capsys.readouterr().out) == [
        "deposit",
        "field",
        "current",
        "readout",
        "digitizer",
        "trigger",
        "reconstruction",
    ]


def test_ana_is_the_last_stage_of_the_chain_and_the_whole_chain_ends_in_it(
    work_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    signal_config,
) -> None:
    from raser.stages import analysis

    analysed: list[tuple[Path, str]] = []
    monkeypatch.setattr(
        analysis,
        "collect",
        lambda root, generation: analysed.append(
            (root, os.environ["RASER_COMPONENT_PATH"])
        ),
    )
    monkeypatch.setattr(jobs, "run_indexed_jobs", lambda *a, **k: None)
    experiment = work_root / "HPK-Si-PiN" / "signal"
    signal_config(experiment, "HPK-Si-PiN")

    assert (
        main(["ana", "HPK-Si-PiN", "--seed", "1", "-s", "2"]) == 0
    )  # every slice before it, then the analysis
    assert _slices(capsys.readouterr().out) == [
        "deposit",
        "field",
        "current",
        "readout",
        "digitizer",
        "trigger",
        "reconstruction",
    ]
    assert (
        main(["signal", "HPK-Si-PiN", "--seed", "1", "-s", "2"]) == 0
    )  # the command of the experiment too
    assert (
        main(["rdo", str(experiment), "--seed", "1", "-s", "2"]) == 0
    )  # a stage before it stops there

    assert [root for root, _ in analysed] == [experiment, experiment]
    # the components are found as the command of the experiment finds them
    assert analysed[0][1].split(os.pathsep)[0] == str(
        app_component_root("raser_bench/signal")
    )


def test_ana_on_an_experiment_whose_chain_has_no_analysis_says_so(
    work_root: Path,
) -> None:
    experiment = work_root / "hemt"
    experiment.mkdir(parents=True)
    shutil.copyfile(EXAMPLES / "hemt" / "config.json", experiment / "config.json")

    with pytest.raises(SystemExit, match="has no analysis slice"):
        main(["ana", str(experiment)])


def test_gen_takes_the_place_of_the_events_a_job_records_and_both_at_once_are_refused(
    work_root: Path, monkeypatch: pytest.MonkeyPatch, signal_config
) -> None:
    monkeypatch.setattr(jobs, "run_indexed_jobs", lambda *a, **k: None)
    experiment = work_root / "HPK-Si-PiN" / "signal"
    signal_config(
        experiment,
        "HPK-Si-PiN",
        **{"deposit.generated_per_job": 30, "deposit.events_per_job": None},
    )

    assert main(["dep", "HPK-Si-PiN", "--seed", "1", "-s", "2"]) == 0

    options = json.loads(
        (experiment / "runs" / "default" / "seed_1" / "run.json").read_text()
    )["options"]
    assert (
        options["deposit.generated_per_job"] == 30
        and "deposit.events_per_job" not in options
    )
    signal_config(
        experiment,
        "HPK-Si-PiN",
        **{"deposit.generated_per_job": 30, "deposit.events_per_job": 5},
    )
    with pytest.raises(
        ValueError,
        match="deposit.events_per_job and deposit.generated_per_job are given at once",
    ):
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
    monkeypatch.setattr("raser.supports.seeding.seed_generators", lambda seed: None)

    node = device_project / "field" / "nodes" / "aaaaaaaaaaaa"
    node.mkdir(parents=True)
    seen_field_projects: list[Path] = []
    seen_current_field_projects: list[str | None] = []

    def ready(options, files):
        seen_field_projects.append(paths.project_root().resolve())
        return node

    monkeypatch.setattr(field.SHARED, "ready", ready)

    monkeypatch.setattr(field.SHARED, "snapshot_of", None)
    monkeypatch.setattr(field.SHARED, "stamp", lambda options, files: "aaaaaaaaaaaa")

    build_parser()  # the commands' parsers register their workflows
    base_flow = workflow_mod.WORKFLOWS[app]
    stubbed_slices = tuple(
        piece
        if piece.name == "field"
        else replace(
            piece,
            run=(
                lambda opts: seen_current_field_projects.append(
                    chain._of(opts, None).get("_field_project")
                )
            )
            if piece.name.startswith("current")
            else (lambda opts: None),
        )
        for piece in base_flow.slices
    )
    patched_workflows = {
        **workflow_mod.WORKFLOWS,
        app: replace(base_flow, slices=stubbed_slices),
    }
    monkeypatch.setattr(stage_commands, "WORKFLOWS", patched_workflows)
    monkeypatch.setattr(field, "WORKFLOWS", patched_workflows)
    return seen_field_projects, seen_current_field_projects


@pytest.mark.parametrize("relative", [False, True], ids=["absolute", "relative"])
@pytest.mark.parametrize("app", ["bmos", "cflm"])
def test_a_stage_command_on_an_application_looks_for_its_field_in_the_device_project_of_the_folder_it_is_given_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, app: str, relative: bool
) -> None:
    # The device project is ./<device> of the folder the command is given
    # in, also after the command moves into the experiment folder.
    target = f"work/{app}" if relative else str(tmp_path / "work" / app)
    expected_device_project = (tmp_path / "NJU-PiN").resolve()
    seen_field_projects, seen_current_field_projects = (
        _application_with_its_device_field(
            tmp_path, monkeypatch, app, expected_device_project
        )
    )

    assert main(["current", target, "--seed", "1"]) == 0

    assert seen_field_projects
    assert set(seen_field_projects) == {expected_device_project}
    assert len(seen_current_field_projects) == (24 if app == "cflm" else 1)
    assert set(seen_current_field_projects) == {str(expected_device_project)}

    seen_field_projects.clear()
    assert main(["field", target]) == 0
    assert seen_field_projects == [expected_device_project]


def test_a_job_script_queued_for_the_host_carries_the_folders_the_command_was_planned_with(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The host runs the queued job later, from elsewhere: the script itself
    # says which folder the command was given in.
    monkeypatch.setenv("RASER_SCHEDULER", "condor")
    monkeypatch.setenv("RASER_SUBMIT_QUEUE", str(tmp_path / "queue.txt"))
    monkeypatch.delenv("RASER_CLUSTER_JOB", raising=False)
    _application_with_its_device_field(
        tmp_path, monkeypatch, "bmos", tmp_path / "NJU-PiN"
    )

    assert main(["-b", "current", "work/bmos", "--seed", "1"]) == 0

    scripts = sorted((tmp_path / "work" / "bmos" / "jobs").glob("*.job"))
    assert scripts
    assert len((tmp_path / "queue.txt").read_text().splitlines()) == len(scripts)
    for script in scripts:
        lines = script.read_text().splitlines()
        assert f"export RASER_CALL_PATH={shlex.quote(str(tmp_path))}" in lines


def test_relative_project_path_survives_host_submit_queue_and_worker_script(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RASER_PROJECT_PATH", "override")
    monkeypatch.setenv("RASER_SCHEDULER", "condor")
    monkeypatch.setenv("RASER_SUBMIT_QUEUE", str(tmp_path / "queue.txt"))
    monkeypatch.delenv("RASER_CLUSTER_JOB", raising=False)
    monkeypatch.delenv("RASER_COMPONENT_PATH", raising=False)
    monkeypatch.delenv("RASER_CALL_PATH", raising=False)
    monkeypatch.chdir(tmp_path)

    experiment = tmp_path / "work" / "bmos"
    experiment.mkdir(parents=True)
    shutil.copyfile(EXAMPLES / "bmos" / "config.json", experiment / "config.json")
    (tmp_path / "override").mkdir()
    node = tmp_path / "work" / "NJU-PiN" / "field" / "nodes" / "aaaaaaaaaaaa"
    node.mkdir(parents=True)
    monkeypatch.setattr(workflow_mod, "_commit", lambda: "abc")
    monkeypatch.setattr(field.SHARED, "ready", lambda o, f: node)
    monkeypatch.setattr(field.SHARED, "snapshot_of", None)
    monkeypatch.setattr(field.SHARED, "stamp", lambda o, f: "aaaaaaaaaaaa")

    assert main(["-b", "current", "work/bmos", "--seed", "1"]) == 0

    scripts = sorted((tmp_path / "override" / "jobs").glob("*.job"))
    assert scripts
    lines = scripts[0].read_text().splitlines()
    assert (
        f"export RASER_PROJECT_PATH={shlex.quote(str(tmp_path / 'override'))}" in lines
    )


def test_relative_component_path_from_calling_folder_and_config_path_from_experiment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raser.supports import components as loader

    _application_with_its_device_field(
        tmp_path, monkeypatch, "bmos", tmp_path / "NJU-PiN"
    )

    extras = tmp_path / "extras" / "g4setup"
    extras.mkdir(parents=True)
    builtin = (
        Path(__file__).resolve().parents[2]
        / "src"
        / "raser"
        / "components"
        / "g4setup"
        / "device_alone.py"
    )
    custom = extras / "device_alone.py"
    custom.write_text(
        builtin.read_text().replace("G4SETUP = {", "G4SETUP = {'_custom': True, ")
    )

    loaded_paths: list[Path] = []
    real_load = loader.load_python_component

    def spy_load(kind: str, selector: str | Path):
        path, module = real_load(kind, selector)
        loaded_paths.append(path.resolve())
        return path, module

    monkeypatch.setattr(loader, "load_python_component", spy_load)

    # RASER_COMPONENT_PATH relative entry resolves from calling_folder() even after stage chdir
    monkeypatch.setenv("RASER_COMPONENT_PATH", "extras")
    assert main(["deposit", "work/bmos", "--dry-run"]) == 0
    assert loaded_paths and set(loaded_paths) == {custom.resolve()}

    # Explicit relative component path written in config.json stays relative to the experiment folder
    loaded_paths.clear()
    monkeypatch.delenv("RASER_COMPONENT_PATH", raising=False)
    exp_local = tmp_path / "work" / "bmos" / "local_g4" / "device_alone.py"
    exp_local.parent.mkdir(parents=True)
    exp_local.write_text(
        builtin.read_text().replace("G4SETUP = {", "G4SETUP = {'_from_exp': True, ")
    )
    # Put a decoy with the same relative path under calling_folder() to ensure config.json reads the experiment's own file
    caller_decoy = tmp_path / "local_g4" / "device_alone.py"
    caller_decoy.parent.mkdir(parents=True)
    caller_decoy.write_text(
        builtin.read_text().replace("G4SETUP = {", "G4SETUP = {'_from_caller': True, ")
    )
    config_path = tmp_path / "work" / "bmos" / "config.json"
    config = json.loads(config_path.read_text())
    config["deposit"]["g4setup"] = "local_g4/device_alone.py"
    config_path.write_text(json.dumps(config))
    assert main(["deposit", "work/bmos", "--dry-run"]) == 0
    assert loaded_paths and set(loaded_paths) == {exp_local.resolve()}


@pytest.mark.parametrize(
    "argv",
    [
        ["deposit", "bmos", "--dry-run"],
        ["bmos", "--dry-run"],
        ["status", "bmos"],
        ["field", "bmos", "--dry-run"],
    ],
)
@pytest.mark.parametrize("decoys", [False, True], ids=["experiment-only", "same-name"])
def test_config_component_paths_are_relative_to_the_experiment_for_every_command(
    work_root: Path, monkeypatch: pytest.MonkeyPatch, argv: list[str], decoys: bool
) -> None:
    experiment = work_root / "bmos"
    inputs = experiment / "inputs"
    inputs.mkdir(parents=True)
    monkeypatch.chdir(work_root)
    monkeypatch.delenv("RASER_CALL_PATH", raising=False)
    components = paths.DEFAULT_COMPONENT_ROOT
    config = json.loads((EXAMPLES / "bmos" / "config.json").read_text())
    config["deposit"]["g4setup"] = {
        "name": "inputs/setup.py",
        "source": "inputs/source.json",
    }
    config["digitizer"]["device"] = "inputs/digitizer.json"
    files = {
        "setup.py": components / "g4setup" / "device_alone.py",
        "source.json": app_component_root("raser_app/bmos") / "source" / "bunch.json",
        "digitizer.json": components / "digitizer" / "MXR608A.json",
    }
    if decoys:
        monkeypatch.setenv("RASER_PROJECT_PATH", str(work_root))
        config["device"] = "inputs/detector.json"
        files["detector.json"] = components / "device" / "NJU-PiN.json"
        caller = work_root / "inputs"
        caller.mkdir()
        (caller / "setup.py").write_text(files["setup.py"].read_text() + "\n# caller\n")
        shutil.copyfile(
            components / "source" / "decay" / "Am241.json", caller / "source.json"
        )
        shutil.copyfile(
            components / "digitizer" / "ideal.json", caller / "digitizer.json"
        )
        shutil.copyfile(
            components / "device" / "HPK-Si-PiN.json", caller / "detector.json"
        )
    for name, source in files.items():
        shutil.copyfile(source, inputs / name)
    (experiment / "config.json").write_text(json.dumps(config))
    opened: set[Path] = set()
    original = open

    def observe(path, *args, **kwargs):
        if isinstance(path, Path) and path.name in files:
            opened.add(path.resolve())
        return original(path, *args, **kwargs)

    monkeypatch.setattr("builtins.open", observe)
    monkeypatch.setattr("io.open", observe)
    assert main(argv) == 0
    assert opened == {inputs / name for name in files}
    assert Path.cwd() == work_root
    if decoys:
        assert (
            load_component("digitizer", "inputs/digitizer.json")[0].resolve()
            == caller / "digitizer.json"
        )


def test_relative_submit_queue_writes_to_calling_folder_not_experiment_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RASER_SCHEDULER", "condor")
    monkeypatch.setenv("RASER_SUBMIT_QUEUE", "queue.txt")
    monkeypatch.delenv("RASER_CLUSTER_JOB", raising=False)
    _application_with_its_device_field(
        tmp_path, monkeypatch, "bmos", tmp_path / "NJU-PiN"
    )

    assert main(["-b", "current", "work/bmos", "--seed", "1"]) == 0

    assert (tmp_path / "queue.txt").is_file()
    assert not (tmp_path / "work" / "bmos" / "queue.txt").exists()


def test_numeric_experiment_directory_rewrites_only_target_not_same_valued_seed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace
    from raser.lifecycle import scheduler

    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)
    monkeypatch.delenv("RASER_COMPONENT_PATH", raising=False)
    monkeypatch.delenv("RASER_CALL_PATH", raising=False)
    monkeypatch.delenv("RASER_SUBMIT_QUEUE", raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(workflow_mod, "_commit", lambda: "abc")
    monkeypatch.setattr(scheduler, "main", lambda *a, **k: SimpleNamespace(job_id="42"))
    node = tmp_path / "NJU-PiN" / "field" / "nodes" / "aaaaaaaaaaaa"
    node.mkdir(parents=True)
    monkeypatch.setattr(field.SHARED, "ready", lambda o, f: node)
    monkeypatch.setattr(field.SHARED, "snapshot_of", None)
    monkeypatch.setattr(field.SHARED, "stamp", lambda o, f: "aaaaaaaaaaaa")

    num_dir = tmp_path / "1"
    num_dir.mkdir()
    shutil.copyfile(EXAMPLES / "bmos" / "config.json", num_dir / "config.json")

    # Independent single point with ready field omits `command` from its own run.json.
    assert main(["-b", "current", "1", "--seed", "1"]) == 0
    assert "command" not in json.loads(
        (num_dir / "runs" / "default" / "seed_1" / "run.json").read_text()
    )

    # Shared field `_waiting["command"]` rewrites only the target "1" for both arg orders.
    field_starts: list[dict] = []
    with monkeypatch.context() as mp:
        mp.setattr(field.SHARED, "ready", lambda o, f: None)
        mp.setattr(field.SHARED, "start", lambda kwargs, o, f: field_starts.append(kwargs))
        assert main(["-b", "current", "1", "--seed", "1"]) == 0
        assert main(["-b", "current", "--seed", "1", "1"]) == 0
    assert [call["_waiting"]["command"] for call in field_starts] == [
        ["-b", "current", str(num_dir.resolve()), "--seed", "1"],
        ["-b", "current", "--seed", "1", str(num_dir.resolve())],
    ]

    # Multi-point scan sharing `deposit`: upstream holder (`default`) records `command`
    # rewriting only the numeric target (not `--seed 1`) for both argument orders and replays cleanly.
    cfg = json.loads((num_dir / "config.json").read_text())
    cfg["field"]["voltage"] = [100, 200]
    (num_dir / "config.json").write_text(json.dumps(cfg))

    assert main(["-b", "current", "1", "--seed", "1"]) == 0
    recorded = json.loads(
        (num_dir / "runs" / "default" / "seed_1" / "run.json").read_text()
    )["command"]
    assert recorded == ["-b", "current", str(num_dir.resolve()), "--seed", "1"]
    for leaf in ("voltage_100", "voltage_200"):
        assert "command" not in json.loads(
            (num_dir / "runs" / leaf / "seed_1" / "run.json").read_text()
        )
    assert main(recorded) == 0

    assert main(["-b", "current", "--seed", "1", "1"]) == 0
    recorded_after = json.loads(
        (num_dir / "runs" / "default" / "seed_1" / "run.json").read_text()
    )["command"]
    assert recorded_after == ["-b", "current", "--seed", "1", str(num_dir.resolve())]
    assert main(recorded_after) == 0

    for argv, expected in (
        (["current", "-bs", "3", "1"], ["current", "-bs", "3", str(num_dir.resolve())]),
        (["current", "-bs", "1", "1"], ["current", "-bs", "1", str(num_dir.resolve())]),
        (["current", "-m", "2", "1"], ["current", "-m", "2", str(num_dir.resolve())]),
        (["current", "-me", "2", "1"], ["current", "-me", "2", str(num_dir.resolve())]),
        (["current", "--dr", "1"], ["current", "--dr", str(num_dir.resolve())]),
    ):
        assert (
            stage_commands._replace_stage_target(
                argv, "current", "1", num_dir.resolve()
            )
            == expected
        )


def test_a_bare_name_is_the_project_of_the_calling_folder(monkeypatch):
    # Red if a stage command reads ./bmos of the process before the project
    # named_project gives, ./bmos of the folder the command was given in.
    new_project("bmos", "bmos")
    new_project("cflm", "caller/bmos")
    monkeypatch.setenv("RASER_CALL_PATH", str(Path.cwd() / "caller"))
    folder, words, _ = stage_commands._experiment("bmos")
    assert (folder, words) == (Path.cwd() / "caller" / "bmos", ["cflm"])


def test_a_bare_name_with_a_relative_calling_folder(tmp_path, monkeypatch):
    # Red if the project a bare name picks is taken again as a bare name:
    # with RASER_CALL_PATH=. it is ./bmos, one part, and recurses.
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)
    shutil.copytree(EXAMPLES / "bmos", "bmos")
    monkeypatch.setenv("RASER_CALL_PATH", ".")
    assert main(["current", "bmos", "--dry-run"]) in (None, 0)


def test_an_explicit_relative_path_is_of_the_calling_folder(monkeypatch):
    # Red if ./bmos is taken in the folder of the process, not in the one
    # the command was given in, as a bare name is.
    new_project("bmos", "bmos")
    new_project("cflm", "caller/bmos")
    monkeypatch.setenv("RASER_CALL_PATH", str(Path.cwd() / "caller"))
    folder, words, _ = stage_commands._experiment("./bmos")
    assert (folder, words) == (Path.cwd() / "caller" / "bmos", ["cflm"])

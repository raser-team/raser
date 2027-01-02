from __future__ import annotations

import os
import shutil
import subprocess
import sys
import json
from pathlib import Path

import pytest

from raser.cli.raser import main
from raser.stages import field
from raser.lifecycle import jobs
from raser.lifecycle import scheduler
from raser.lifecycle import workflow
from raser.supports import process


SOURCE_ROOT = Path(__file__).resolve().parents[2] / "src"
EXAMPLES_ROOT = Path(__file__).resolve().parents[2] / "src" / "raser" / "templates"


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


def test_help_does_not_load_scientific_runtimes() -> None:
    script = (
        "import sys\n"
        "from raser.cli.raser import APPLICATIONS, main\n"
        "for argv in [['--help'], *[[app, '--help'] for app in APPLICATIONS]]:\n"
        "    try:\n"
        "        main(argv)\n"
        "    except SystemExit as stop:\n"
        "        assert stop.code == 0, argv\n"
        "loaded = [m for m in ('ROOT', 'g4ppyy', 'devsim') if m in sys.modules]\n"
        "assert not loaded, loaded\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", script],
        env={**os.environ, "PYTHONPATH": str(SOURCE_ROOT)},
        capture_output=True,
        text=True,
    )

    assert completed.returncode == 0, completed.stderr


def test_application_runs_inside_the_project_named_by_its_device(
    work_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str | None] = []
    monkeypatch.setattr(
        field, "run", lambda kwargs: seen.append(os.environ.get("RASER_PROJECT_PATH"))
    )

    main(["field", "HPK-Si-PiN", "-iv"])

    assert seen == [str(work_root / "HPK-Si-PiN")]
    assert "RASER_PROJECT_PATH" not in os.environ


def test_failing_application_is_cleaned_up_before_its_error_propagates(
    work_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    released: list[str] = []

    def run(kwargs):
        process.at_process_end(lambda: released.append("runtime"))
        raise RuntimeError("field failed")

    monkeypatch.setattr(field, "run", run)

    with pytest.raises(RuntimeError, match="field failed"):
        main(["field", "HPK-Si-PiN"])
    assert released == ["runtime"]
    assert "RASER_PROJECT_PATH" not in os.environ


def test_what_an_application_returns_does_not_become_the_exit_status(
    work_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(field, "run", lambda kwargs: {"plan": "field"})

    assert main(["field", "HPK-Si-PiN"]) == 0


@pytest.mark.parametrize("app", ["bmos", "cflm"])
# Deliberate mistake that turns this red: `application = True` removed from the class.
def test_an_application_runs_in_its_own_project_with_the_device_its_config_names(
    app: str, work_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    experiment = work_root / app
    experiment.mkdir(parents=True)
    shutil.copyfile(EXAMPLES_ROOT / app / "config.json", experiment / "config.json")
    named: list[str] = []
    reads = workflow.device_json
    def reading(name):
        named.append(name)
        return reads(name)

    monkeypatch.setattr(workflow, "device_json", reading)

    assert main([app, "--dry-run"]) == 0

    printed = Path(capsys.readouterr().out.splitlines()[0].split(":")[0])
    assert printed.parents[2].resolve() == experiment.resolve()
    assert set(named) == {"NJU-PiN"}


# Deliberate mistake that turns this red: pass workflow.words[0] as the application job destination.
def test_an_application_cluster_jobs_use_its_project_jobs(
    work_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    experiment = work_root / "bmos"
    experiment.mkdir(parents=True)
    shutil.copyfile(EXAMPLES_ROOT / "bmos" / "config.json", experiment / "config.json")
    seen: list[scheduler.ClusterJobPlan] = []

    def submit(plan: scheduler.ClusterJobPlan) -> None:
        seen.append(plan)

    monkeypatch.setattr(scheduler, "submit_job", submit)
    monkeypatch.setenv("RASER_SCHEDULER", "hep_sub")

    assert main(["-b", "bmos", "-s", "1", "--seed", "1"]) == 0

    assert len(seen) == 1
    plan = seen[0]
    jobs = str(experiment / "jobs")
    assert str(plan.job_file.parent) == jobs
    assert plan.job_file.is_file()
    output = plan.submit_command[plan.submit_command.index("-o") + 1]
    error = plan.submit_command[plan.submit_command.index("-e") + 1]
    assert output == jobs
    assert error == jobs
    assert all("/./" not in value for value in (str(plan.job_file), output, error))


# Deliberate mistake that turns this red: config["device"] taken as it is, None, instead of the check.
def test_an_application_whose_config_names_no_device_is_told(work_root: Path) -> None:
    experiment = work_root / "bmos"
    experiment.mkdir(parents=True)
    config = json.loads((EXAMPLES_ROOT / "bmos" / "config.json").read_text())
    config.pop("device")
    (experiment / "config.json").write_text(json.dumps(config))

    with pytest.raises(ValueError, match=r"config\.json has no device"):
        main(["bmos", "--dry-run"])

    assert [path.name for path in work_root.iterdir()] == ["bmos"]


def test_global_batch_before_a_command_with_jobs_submits_each_job_itself(
    work_root: Path, monkeypatch: pytest.MonkeyPatch, signal_config
) -> None:
    submitted: list[tuple[bool, int]] = []
    monkeypatch.setattr(
        jobs,
        "run_indexed_jobs",
        lambda *args, use_cluster, mem, **kwargs: submitted.append((use_cluster, mem)),
    )
    signal_config(work_root / "HPK-Si-PiN" / "signal", "HPK-Si-PiN")

    assert main(["-bb", "signal", "HPK-Si-PiN", "-s", "2", "--seed", "1"]) == 0
    assert main(["-b", "signal", "HPK-Si-PiN", "-s", "2", "--seed", "2", "-mem", "3"]) == 0

    assert submitted == [(True, 2), (True, 3)]


def test_global_test_before_a_command_with_jobs_is_its_dry_run(
    work_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture, signal_config
) -> None:
    monkeypatch.setattr(
        jobs, "run_indexed_jobs", lambda *args, **kwargs: pytest.fail("submitted")
    )
    experiment = work_root / "HPK-Si-PiN" / "signal"
    signal_config(experiment, "HPK-Si-PiN")

    assert main(["-t", "-b", "signal", "HPK-Si-PiN", "-s", "2", "--seed", "1"]) == 0

    folder = experiment / "runs" / "default" / "seed_1"
    slices = [
        f"  {name:<15}jobs [0, 1]"
        for name in ("deposit", "field", "current", "readout", "digitizer", "trigger", "reconstruction")
    ]
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert lines[: 1 + len(slices)] == [f"{folder}: jobs [0, 1]", *slices]
    # what -t adds: the jobs it would submit, their scripts and submit commands,
    # given the slices a submission hands them
    assert out.count("#!/bin/bash") == 1
    assert out.count("hep_sub ") == 1
    assert " -n 2 -argu '%{ProcId}'" in out
    commands = [line for line in lines if line.startswith("raser ")]
    assert len(commands) == 1
    assert " --job-slices " in commands[0]
    assert ' --job-index "$raser_job_index"' in commands[0]
    assert sorted(path.name for path in experiment.iterdir()) == ["config.json"]


def test_a_test_run_of_a_finished_point_previews_no_job(
    work_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture, signal_config
) -> None:
    def run_jobs(prefix, tail, count, *, use_cluster, mem, **kwargs):
        names = tail[tail.index("--job-slices") + 1].split(",") if "--job-slices" in tail else ["job"]
        folder = Path(tail[-1])
        for name in names:
            for index in range(count):
                mark = folder / "batch" / f"{name}_{index}.done"
                mark.parent.mkdir(parents=True, exist_ok=True)
                mark.write_text("{}")

    monkeypatch.setattr(jobs, "run_indexed_jobs", run_jobs)
    experiment = work_root / "HPK-Si-PiN" / "signal"
    signal_config(experiment, "HPK-Si-PiN")
    run = ["signal", "HPK-Si-PiN", "-s", "2", "--seed", "1"]
    assert main(["-b", *run]) == 0
    capsys.readouterr()

    assert main(["-t", "-b", *run]) == 0

    out = capsys.readouterr().out
    assert f"{experiment / 'runs' / 'default' / 'seed_1'}: jobs []" in out
    assert "#!/bin/bash" not in out
    assert "hep_sub " not in out


def test_a_test_run_after_the_command_with_its_own_batch_previews_the_submission(
    work_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture, signal_config
) -> None:
    monkeypatch.setattr(jobs, "run_indexed_jobs", lambda *args, **kwargs: pytest.fail("submitted"))
    experiment = work_root / "HPK-Si-PiN" / "signal"
    signal_config(experiment, "HPK-Si-PiN")

    assert main(["-t", "signal", "HPK-Si-PiN", "-s", "2", "--seed", "1", "-b"]) == 0

    out = capsys.readouterr().out
    assert out.count("#!/bin/bash") == 1
    assert out.count("hep_sub ") == 1
    assert " -n 2 -argu '%{ProcId}'" in out
    assert sorted(path.name for path in experiment.iterdir()) == ["config.json"]


@pytest.mark.parametrize("mem", ["0", "-1"])
@pytest.mark.parametrize("override", [None, "4000"])
def test_global_batch_still_rejects_non_positive_mem_even_with_memory_override(
    work_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    signal_config,
    mem: str,
    override: str | None,
) -> None:
    if override is None:
        monkeypatch.delenv("RASER_CLUSTER_MEMORY_MB", raising=False)
    else:
        monkeypatch.setenv("RASER_CLUSTER_MEMORY_MB", override)
    experiment = work_root / "HPK-Si-PiN" / "signal"
    signal_config(experiment, "HPK-Si-PiN")

    with pytest.raises(ValueError, match="Indexed job memory level must be positive"):
        main(["-t", "-bb", "signal", "HPK-Si-PiN", "-s", "2", "--seed", "1", "-mem", mem])


@pytest.mark.parametrize(
    ("argv", "expected_command"),
    [
        (["-t", "field", "HPK-Si-PiN"], "field"),
        (["-t", "fld", "HPK-Si-PiN"], "field"),
        (["-t", "signal", "HPK-Si-PiN", "-s", "2", "--seed", "1"], "signal"),
        (["-t", "field", "--draw", "HPK-Si-PiN"], "field"),
    ],
)
def test_test_flag_without_batch_is_refused_before_running(
    work_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    signal_config,
    argv: list[str],
    expected_command: str,
) -> None:
    monkeypatch.setattr(field, "run", lambda *_args, **_kwargs: pytest.fail("field.run called"))
    monkeypatch.setattr(jobs, "run_indexed_jobs", lambda *_args, **_kwargs: pytest.fail("jobs ran"))
    experiment = work_root / "HPK-Si-PiN" / "signal"
    signal_config(experiment, "HPK-Si-PiN")

    with pytest.raises(SystemExit) as caught:
        main(argv)

    assert str(caught.value) == f"raser {expected_command}: -t/--test requires -b/--batch"
    assert sorted(path.name for path in experiment.iterdir()) == ["config.json"]
    assert not (work_root / "HPK-Si-PiN" / "field").exists()


def test_test_flag_without_batch_inside_experiment_folder_is_refused(
    work_root: Path, monkeypatch: pytest.MonkeyPatch, signal_config
) -> None:
    monkeypatch.setattr(jobs, "run_indexed_jobs", lambda *_args, **_kwargs: pytest.fail("jobs ran"))
    experiment = work_root / "HPK-Si-PiN" / "signal"
    signal_config(experiment, "HPK-Si-PiN")
    monkeypatch.chdir(experiment)

    with pytest.raises(SystemExit) as caught:
        main(["-t"])

    assert str(caught.value) == "raser signal: -t/--test requires -b/--batch"
    assert sorted(path.name for path in experiment.iterdir()) == ["config.json"]


def test_relative_job_dir_uses_the_calling_folder_after_chdir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    signal = tmp_path / "examples" / "HPK-Si-PiN" / "signal"
    signal.mkdir(parents=True)
    shutil.copyfile(EXAMPLES_ROOT / "HPK-Si-PiN" / "signal" / "config.json", signal / "config.json")
    monkeypatch.setenv("RASER_CALL_PATH", str(tmp_path))
    monkeypatch.setenv("RASER_PROJECT_PATH", "examples/HPK-Si-PiN")
    monkeypatch.chdir(signal)
    relative = "examples/HPK-Si-PiN/field/runs/default"
    args = ["field", "HPK-Si-PiN", "--job-dir", relative, "--run-id", "R", "--job-index", "0"]

    assert main([*args, "--dry-run"]) == 0
    preview = capsys.readouterr().out
    assert not (tmp_path / relative).exists()
    assert main(args) == 0
    assert (tmp_path / relative / "batch" / "job_0.R.lock").is_file()
    assert not (signal / "examples").exists()
    assert str(tmp_path / relative) in preview
    assert "the job does nothing" in capsys.readouterr().out


@pytest.mark.parametrize(
    "flags",
    [
        ["-t", "signal", "HPK-Si-PiN", "-b"],
        ["-t", "-b", "signal", "HPK-Si-PiN"],
        ["signal", "HPK-Si-PiN", "--dry-run"],
    ],
)
def test_a_dry_run_with_job_dir_writes_nothing_and_runs_no_job(
    work_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
    signal_config,
    flags: list[str],
) -> None:
    monkeypatch.setattr(jobs, "run_indexed_jobs", lambda *args, **kwargs: pytest.fail("submitted"))
    experiment = work_root / "HPK-Si-PiN" / "signal"
    signal_config(experiment, "HPK-Si-PiN")
    job_dir = experiment / "runs" / "default" / "seed_1"

    assert main([*flags, "--job-dir", str(job_dir)]) == 0

    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1
    assert str(job_dir) in lines[0] and "dry run" in lines[0]
    assert [path.relative_to(experiment).as_posix() for path in experiment.rglob("*")] == ["config.json"]


def test_inside_an_experiment_folder_the_command_and_device_come_from_its_config(
    work_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture, signal_config
) -> None:
    submitted: list[tuple[list[str], bool, int]] = []
    generations: list[tuple[str, str]] = []

    def fake_run_indexed_jobs(prefix, tail, count, *, use_cluster, mem, **kwargs):
        words = tail[:-2]
        at = words.index("--generation")
        submitted.append(([*prefix, *words[:at], *words[at + 2 :]], use_cluster, mem))
        job_dir = Path(tail[-1])
        generations.append((words[at + 1], json.loads((job_dir / "run.json").read_text())["generation"]))
        slices_arg = tail[tail.index("--job-slices") + 1] if "--job-slices" in tail else ""
        if slices_arg == "deposit":
            for idx in range(count):
                mark = job_dir / "batch" / f"deposit_{idx}.done"
                mark.parent.mkdir(parents=True, exist_ok=True)
                mark.write_text("{}")

    monkeypatch.setattr(jobs, "run_indexed_jobs", fake_run_indexed_jobs)
    first = ["signal", "HPK-Si-PiN", "-s", "1", "--seed", "1"]
    experiment = work_root / "HPK-Si-PiN" / "signal"
    signal_config(experiment, "HPK-Si-PiN", scan={"field.voltage": [200, 300]})
    before = (experiment / "config.json").read_bytes()
    assert main(first) == 0
    assert (experiment / "config.json").read_bytes() == before
    monkeypatch.chdir(experiment)
    capsys.readouterr()

    assert main(["-s", "2", "--seed", "2", "--dry-run"]) == 0
    slices = [
        f"  {name:<15}jobs [0, 1]"
        for name in ("field", "current", "readout", "digitizer", "trigger", "reconstruction")
    ]
    assert capsys.readouterr().out.splitlines() == [
        f"{experiment / 'runs' / 'default' / 'seed_2'}: jobs [0, 1]",
        f"  {'deposit':<12}jobs [0, 1]",
        f"{experiment / 'runs' / 'voltage_200' / 'seed_2'}: jobs [0, 1]",
        *slices,
        f"{experiment / 'runs' / 'voltage_300' / 'seed_2'}: jobs [0, 1]",
        *slices,
    ]
    submitted.clear()
    assert main(["-bb", "-s", "2", "--seed", "3"]) == 0
    downstream = [
        "--job-slices",
        "field,current,readout,digitizer,trigger,reconstruction",
    ]
    assert submitted == [
        (["signal", "HPK-Si-PiN", "--job-slices", "deposit"], True, 2),
        (["signal", "HPK-Si-PiN", *downstream], True, 2),
        (["signal", "HPK-Si-PiN", *downstream], True, 2),
    ]
    # every job is sent with the generation of the run that starts it
    assert [given for given, _ in generations[-3:]] == [recorded for _, recorded in generations[-3:]]
    assert len({given for given, _ in generations[-3:]}) == 1
    assert (experiment / "config.json").read_bytes() == before


# Deliberate mistake that turns this red: the shortcut adds the device word for an application too.
def test_the_shortcut_inside_an_application_runs_it_in_its_own_project(
    work_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    experiment = work_root / "bmos"
    experiment.mkdir(parents=True)
    shutil.copyfile(EXAMPLES_ROOT / "bmos" / "config.json", experiment / "config.json")
    seen: list[str | None] = []
    reads = workflow.device_json

    def device(name: str) -> dict:
        seen.append(os.environ.get("RASER_PROJECT_PATH"))
        return reads(name)

    monkeypatch.setattr(workflow, "device_json", device)
    monkeypatch.chdir(experiment)

    assert main(["--dry-run"]) == 0

    assert seen and set(seen) == {str(experiment)}
    printed = Path(capsys.readouterr().out.splitlines()[0].split(":")[0])
    assert printed.parents[2].resolve() == experiment.resolve()


@pytest.mark.parametrize("command", ["reconstruction", "reco"])
def test_a_stage_command_given_inside_an_experiment_folder_is_not_taken_for_its_options(
    work_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
    command: str,
) -> None:
    experiment = work_root / "HPK-Si-PiN" / "signal"
    experiment.mkdir(parents=True)
    (experiment / "config.json").write_text(
        json.dumps(
            {
                "workflow": "signal",
                "device": "HPK-Si-PiN",
                "field": {"voltage": None, "irradiation_flux": None, "mode": "full"},
                "deposit": {
                    "g4setup": {"name": "device_alone", "source": "decay/Sr90"},
                    "events_per_job": 1,
                    "generated_per_job": None,
                    "generated_limit": 10000000,
                    "edep_min": None,
                    "edep_max": None,
                    "require": "any",
                    "coincidence_window_ns": None,
                    "fano": True,
                    "plots": 100,
                },
                "current": {"plots": 100},
                "readout": {
                    "amplifier": "SantaCruz+Gali52+Termination50",
                    "sheet_resistance": None,
                    "pre_window_ns": 15.0,
                    "max_post_window_ns": 1000.0,
                    "cable": None,
                },
                "digitizer": {
                    "device": "MXR608A",
                    "sampling_rate_GSps": 16,
                    "full_scale_V": 0.04,
                    "offset_V": -0.01,
                    "plots": 100,
                },
                "trigger": {"device": None},
                "reconstruction": {
                    "threshold": 10.0,
                    "amplitude_threshold": 10.0,
                    "fractions": [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9],
                    "edge": None,
                },
                "analysis": {},
                "names": {},
            }
        )
    )
    monkeypatch.chdir(experiment)

    assert main([command, str(experiment), "--seed", "1", "--dry-run"]) == 0

    assert (
        capsys.readouterr().out.splitlines()[0].startswith(f"{experiment / 'runs' / 'default' / 'seed_1'}: ")
    )


def test_the_version_is_the_one_of_the_package(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    import raser

    monkeypatch.setattr(raser, "__version__", "9.9")

    with pytest.raises(SystemExit):
        main(["--version"])

    assert capsys.readouterr().out.strip() == "raser 9.9"


@pytest.mark.parametrize(
    ("raised", "said"),
    [
        (
            "missing",
            "raser: devsim is not installed. Install it with pip install devsim",
        ),
        (
            "root",
            "raser: ROOT's Python bindings are not available in this Python. "
            "Install them with conda install -c conda-forge root_base",
        ),
    ],
)
def test_a_missing_dependency_is_one_sentence_and_no_traceback(
    work_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
    raised: str,
    said: str,
) -> None:
    from raser.stages import field
    from raser.supports.dependency import MissingDependency

    def execute(*args, **kwargs):
        if raised == "missing":
            raise MissingDependency(
                "devsim is not installed", "Install it with pip install devsim"
            )
        raise ModuleNotFoundError("No module named 'ROOT'", name="ROOT")

    monkeypatch.setattr(field, "execute", execute)

    assert main(["field", "HPK-Si-PiN"]) == 1

    out = capsys.readouterr()
    assert out.err.strip() == said and "Traceback" not in out.err + out.out


def test_another_module_not_found_is_raised_as_it_is(
    work_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raser.stages import field

    def execute(*args, **kwargs):
        raise ModuleNotFoundError("No module named 'numpyy'", name="numpyy")

    monkeypatch.setattr(field, "execute", execute)

    with pytest.raises(ModuleNotFoundError, match="numpyy"):
        main(["field", "HPK-Si-PiN"])


class _Point:
    def __init__(self, name: str, value: str, dist: str) -> None:
        self.name, self.value = name, value
        self.dist = type("Dist", (), {"name": dist})()


def _registered(monkeypatch: pytest.MonkeyPatch, points: list[_Point]) -> None:
    from raser.cli import raser as cli

    monkeypatch.setattr(
        cli.importlib.metadata,
        "entry_points",
        lambda group: points if group == cli.GROUP else [],
    )


def test_the_experiments_of_the_source_tree_and_of_other_packages_are_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raser.cli.raser import experiments

    (tmp_path / "pyproject.toml").write_text(
        '[project.entry-points."raser.experiments"]\nsignal = "raser_bench.signal:Signal"\n',
        encoding="utf-8",
    )
    # raser installed from this tree as well: its own entry points are those of the tree
    _registered(
        monkeypatch,
        [
            _Point("signal", "raser_bench.signal:Signal", "raser"),
            _Point("mine", "my_lab.mine", "my-lab"),
        ],
    )

    assert experiments(tmp_path) == {
        "signal": "raser_bench.signal:Signal",
        "mine": "my_lab.mine",
    }
    assert experiments(None) == {"signal": "raser_bench.signal:Signal", "mine": "my_lab.mine"}


@pytest.mark.parametrize(
    ("points", "message"),
    [
        (
            [_Point("mine", "a.mine", "lab-a"), _Point("mine", "b.mine", "lab-b")],
            "mine is registered by lab-a and by lab-b",
        ),
        ([_Point("readout", "a.readout", "lab-a")], "readout is a command of raser"),
        ([_Point("rdo", "a.rdo", "lab-a")], "rdo is a command of raser"),
    ],
)
def test_an_experiment_takes_a_name_no_other_command_has(
    monkeypatch: pytest.MonkeyPatch, points: list[_Point], message: str
) -> None:
    from raser.cli.raser import experiments

    _registered(monkeypatch, points)

    with pytest.raises(SystemExit, match=message):
        experiments(None)


@pytest.mark.parametrize(
    "args",
    [
        ["--set", "field.voltage=200"],
        ["--scan", "field.voltage=200,300"],
        ["--same-seeds"],
    ],
)
def test_removed_cli_flags_exit_with_argparse_error_and_leave_config_unchanged(
    work_root: Path, signal_config, args: list[str]
) -> None:
    experiment = work_root / "HPK-Si-PiN" / "signal"
    signal_config(experiment, "HPK-Si-PiN", scan={"field.voltage": [200, 300]})
    before = (experiment / "config.json").read_bytes()

    with pytest.raises(SystemExit) as stopped:
        main(["signal", "HPK-Si-PiN", *args, "--dry-run"])

    assert stopped.value.code == 2
    assert (experiment / "config.json").read_bytes() == before


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["-t", "deposit", "--draw"], "raser deposit --draw: does not support -t/--test"),
        (["dep", "--draw", "-b"], "raser deposit --draw: does not support -b/--batch"),
        (["-b", "deposit", "--draw"], "raser deposit --draw: does not support -b/--batch"),
        (["-b", "model", "--draw", "Si"], "raser model: does not support -b/--batch"),
        (["-t", "model", "--draw", "Si"], "raser model: does not support -t/--test"),
        (
            ["-b", "device", "--draw", "HPK-Si-PiN"],
            "raser device: does not support -b/--batch",
        ),
        (
            ["-b", "-t", "device", "--draw", "HPK-Si-PiN"],
            "raser device: does not support -b/--batch, -t/--test",
        ),
        (
            ["-b", "field", "--draw", "HPK-Si-PiN"],
            "raser field --draw: does not support -b/--batch",
        ),
        (
            ["field", "--draw", "HPK-Si-PiN", "--dry-run"],
            "raser field --draw: does not support --dry-run",
        ),
        (
            ["-b", "-t", "field", "--draw", "HPK-Si-PiN"],
            "raser field --draw: does not support -b/--batch, -t/--test, --dry-run",
        ),
        (
            ["-b", "-t", "readout", "--draw", "schematic"],
            "raser readout --draw: does not support -b/--batch, -t/--test, --dry-run",
        ),
        (
            ["readout", "--draw", "schematic", "--dry-run"],
            "raser readout --draw: does not support --dry-run",
        ),
        (
            ["rdo", "--draw", "impulse_response", "-b"],
            "raser readout --draw: does not support -b/--batch",
        ),
    ],
)
def test_draw_commands_reject_batch_and_dry_run_options(
    work_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    argv: list[str],
    expected: str,
) -> None:
    work_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(work_root)

    with pytest.raises(SystemExit) as caught:
        main(argv)

    assert str(caught.value) == expected
    assert not list(work_root.rglob("*.png"))


@pytest.mark.parametrize(
    "raw_seed",
    [
        "-1",
        str(2**63),
        "1" + "0" * 199,
        "1" + "0" * 209,
        "1" + "0" * 4999,
        "1.5",
        "abc",
    ],
)
def test_out_of_range_seed_is_rejected_at_argument_parsing(
    work_root: Path,
    signal_config,
    capsys: pytest.CaptureFixture,
    raw_seed: str,
) -> None:
    experiment = work_root / "HPK-Si-PiN" / "signal"
    signal_config(experiment, "HPK-Si-PiN")

    for argv in (
        ["signal", "HPK-Si-PiN", "--seed", raw_seed, "--dry-run"],
        ["deposit", str(experiment), "--seed", raw_seed, "--dry-run"],
    ):
        with pytest.raises(SystemExit) as stopped:
            main(argv)
        assert stopped.value.code == 2
        err = capsys.readouterr().err
        assert "argument --seed" in err
        assert f"[0, {2**63 - 1}]" in err
    assert sorted(path.name for path in experiment.iterdir()) == ["config.json"]


@pytest.mark.parametrize("raw_seed", ["0", str(2**31 - 1), str(2**63 - 1)])
def test_valid_boundary_seeds_are_accepted_by_cli(
    work_root: Path,
    signal_config,
    raw_seed: str,
) -> None:
    experiment = work_root / "HPK-Si-PiN" / "signal"
    signal_config(experiment, "HPK-Si-PiN")

    assert main(["signal", "HPK-Si-PiN", "--seed", raw_seed, "--dry-run"]) == 0
    assert main(["deposit", str(experiment), "--seed", raw_seed, "--dry-run"]) == 0

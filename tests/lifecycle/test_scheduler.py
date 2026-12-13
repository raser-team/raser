from __future__ import annotations

import shlex
from pathlib import Path
from types import SimpleNamespace

import pytest

from raser.lifecycle import scheduler


COMMAND = ["signal", "run"]


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A project given by a relative path, as a user running in place has it."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RASER_PROJECT_PATH", "project")
    monkeypatch.delenv("RASER_SCHEDULER", raising=False)
    monkeypatch.delenv("RASER_CONDOR_JOB_FLAVOUR", raising=False)
    monkeypatch.delenv("RASER_SUBMIT_QUEUE", raising=False)
    monkeypatch.delenv("RASER_ENV_ROUTE", raising=False)
    return tmp_path / "project"


@pytest.fixture
def submitted(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, ...]]:
    commands: list[tuple[str, ...]] = []

    def run(command, **kwargs):
        commands.append(tuple(command))
        return SimpleNamespace(stdout="1 job(s) submitted to cluster 7.\n")

    monkeypatch.setattr(scheduler.subprocess, "run", run)
    return commands


def _description(plan: scheduler.ClusterJobPlan) -> dict[str, str]:
    assert plan.submit_description is not None
    pairs = (line.split(" = ", 1) for line in plan.submit_description.splitlines())
    return {pair[0]: pair[1] for pair in pairs if len(pair) == 2}


def test_condor_memory_request_scales_with_the_batch_level(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RASER_SCHEDULER", "condor")

    requests = [
        _description(scheduler.plan_job("signal", COMMAND, level))["request_memory"]
        for level in (1, 3)
    ]

    assert requests == ["8000", "24000"]


def test_condor_flavour_is_the_requested_one_and_unknown_ones_stop_before_writing(
    project: Path, monkeypatch: pytest.MonkeyPatch, submitted: list
) -> None:
    monkeypatch.setenv("RASER_SCHEDULER", "condor")

    default = _description(scheduler.plan_job("signal", COMMAND, 1))
    monkeypatch.setenv("RASER_CONDOR_JOB_FLAVOUR", "espresso")
    chosen = _description(scheduler.plan_job("signal", COMMAND, 1))
    monkeypatch.setenv("RASER_CONDOR_JOB_FLAVOUR", "bananas")
    with pytest.raises(ValueError, match="bananas"):
        scheduler.main("signal", COMMAND, 1)

    assert default["+JobFlavour"] == '"workday"'
    assert chosen["+JobFlavour"] == '"espresso"'
    assert not project.exists()
    assert submitted == []


@pytest.mark.parametrize(
    ("setting", "program"),
    [(None, "hep_sub"), ("hep_sub", "hep_sub"), ("condor", "condor_submit")],
)
def test_scheduler_setting_selects_the_submit_program(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    setting: str | None,
    program: str,
) -> None:
    if setting is not None:
        monkeypatch.setenv("RASER_SCHEDULER", setting)

    plan = scheduler.plan_job("signal", COMMAND, 1, group="physics")

    assert plan.submit_command[0] == program
    assert (plan.submit_file is not None) == (program == "condor_submit")


def test_unknown_scheduler_stops_before_writing(
    project: Path, monkeypatch: pytest.MonkeyPatch, submitted: list
) -> None:
    monkeypatch.setenv("RASER_SCHEDULER", "not-a-scheduler")

    with pytest.raises(ValueError, match="not-a-scheduler"):
        scheduler.main("signal", COMMAND, 1)

    assert not project.exists()
    assert submitted == []


def test_condor_submission_hands_over_a_description_with_absolute_paths(
    project: Path, monkeypatch: pytest.MonkeyPatch, submitted: list
) -> None:
    monkeypatch.setenv("RASER_SCHEDULER", "condor")

    plan = scheduler.main("signal", COMMAND, 1)

    assert plan.submit_file is not None
    assert submitted == [("condor_submit", str(plan.submit_file))]
    written = plan.submit_file.read_text(encoding="utf-8")
    assert written == plan.submit_description + "\n"
    description = _description(plan)
    jobs = project / "signal" / "jobs"
    assert Path(description["executable"]) == jobs / plan.job_file.name
    assert Path(description["executable"]).is_file()
    for key in ("output", "error", "log"):
        assert Path(description[key]).parent == jobs


def test_condor_test_mode_writes_and_submits_nothing(
    project: Path, monkeypatch: pytest.MonkeyPatch, submitted: list
) -> None:
    monkeypatch.setenv("RASER_SCHEDULER", "condor")

    scheduler.main("signal", COMMAND, 1, is_test=True)

    assert not project.exists()
    assert submitted == []


def test_a_source_tree_records_its_commit_dirty_when_changed_and_its_version_where_git_has_none(
    tmp_path, monkeypatch
) -> None:
    from raser.lifecycle import workflow

    answers: dict = {}

    def run(command, **options):
        ok = answers.get(command[3]) is not None
        return SimpleNamespace(returncode=0 if ok else 128, stdout=(answers.get(command[3]) or "") + "\n")

    monkeypatch.setattr(workflow, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(workflow.raser, "__version__", "9.9")
    monkeypatch.setattr(workflow.subprocess, "run", run)

    answers.update({"rev-parse": "abc123", "status": ""})
    assert workflow._commit() == "abc123"
    answers["status"] = " M src/raser/x.py"
    assert workflow._commit() == "abc123+dirty"
    answers.update({"rev-parse": None, "status": None})  # unpacked from an archive: no repository
    assert workflow._commit() == "raser 9.9"


def test_an_installed_raser_records_its_version_and_runs_its_workers_in_the_folder_of_the_command(
    tmp_path, monkeypatch
) -> None:
    from raser.lifecycle import workflow

    monkeypatch.setattr(workflow, "REPO_ROOT", None)
    monkeypatch.setattr(workflow.raser, "__version__", "9.9")
    assert workflow._commit() == "raser 9.9"

    monkeypatch.setattr(scheduler, "REPO_ROOT", None)
    monkeypatch.chdir(tmp_path)
    script = scheduler.worker_script(("raser", "signal", "dev"), None)
    assert f"cd {shlex.quote(str(tmp_path))} || exit 1" in script and "env/setup" not in script


@pytest.mark.parametrize("scheduler_name", ["hep_sub", "condor"])
def test_a_job_the_scheduler_lists_with_leading_spaces_is_alive_and_another_is_not(
    monkeypatch: pytest.MonkeyPatch, scheduler_name: str
) -> None:
    monkeypatch.setenv("RASER_SCHEDULER", scheduler_name)
    listing = "JOBID   OWNER  ST\n  123.0 user R\n  1234.0 user I\n"
    monkeypatch.setattr(scheduler.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0, stdout=listing))

    assert scheduler.job_alive("123") is True
    assert scheduler.job_alive("12") is False


def test_a_long_command_gets_a_job_name_a_folder_allows_and_two_of_them_stay_apart(project: Path) -> None:
    slices = ",".join(f"current.I_{pad},readout.I_{pad}" for pad in range(24))
    long = ["cflm", "/exp/seed_1", "--job-slices", slices, "--job", "0"]
    other = [*long[:-1], "1"]

    names = [scheduler.plan_job("cflm", command, 1).job_file.name for command in (long, other)]
    short = scheduler.plan_job("signal", COMMAND, 1).job_file.name

    assert all(len(name.encode()) <= 255 for name in names)
    assert names[0] != names[1]
    assert short == "signal_run.job"


def test_source_tree_worker_script_returns_to_submission_cwd_after_setup_before_running_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    caller_cwd = tmp_path / "work" / "P"
    caller_cwd.mkdir(parents=True)
    monkeypatch.setattr(scheduler, "REPO_ROOT", repo)
    monkeypatch.chdir(caller_cwd)

    script_lines = scheduler.worker_script(
        ("raser", "signal", "../Q", "-s", "1", "--job-index", "0"), None
    ).splitlines()

    assert script_lines[-4:] == [
        f"cd {shlex.quote(str(repo))} || exit 1",
        ". env/setup.sh || exit $?",
        f"cd {shlex.quote(str(caller_cwd))} || exit 1",
        "raser signal ../Q -s 1 --job-index 0",
    ]


def test_source_tree_sif_raser_exec_returns_to_submission_cwd_and_keeps_component_path(
    tmp_path: Path,
) -> None:
    import os
    import shlex
    import shutil
    import subprocess
    import sys

    repo = tmp_path / "repo"
    (repo / "env").mkdir(parents=True)
    shutil.copy2(Path(__file__).parents[2] / "env" / "setup.sh", repo / "env" / "setup.sh")
    submission = tmp_path / "work" / "alternate"
    submission.mkdir(parents=True)
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    apptainer = fake_bin / "apptainer"
    apptainer.write_text('#!/bin/bash\nshift 2\nexec "$@"\n', encoding="utf-8")
    apptainer.chmod(0o755)
    sif = tmp_path / "dummy.sif"
    sif.write_text("", encoding="utf-8")
    custom_components = str(tmp_path / "extras")

    py_probe = (
        "import os; "
        "print('CWD=' + os.getcwd()); "
        "print('COMP=' + os.environ.get('RASER_COMPONENT_PATH', ''))"
    )
    shell_cmd = (
        f"export RASER_ENV_ROUTE=el9 RASER_SIF_IMAGE={shlex.quote(str(sif))} && "
        f"cd {shlex.quote(str(repo))} && . env/setup.sh >/dev/null && "
        f"export RASER_COMPONENT_PATH={shlex.quote(custom_components)} && "
        f"cd {shlex.quote(str(submission))} && "
        f"raser-exec {shlex.quote(sys.executable)} -c {shlex.quote(py_probe)}"
    )
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("RASER_", "APPTAINER", "SINGULARITY"))
    }
    env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"
    result = subprocess.run(
        ["/bin/bash", "--noprofile", "--norc", "-c", shell_cmd],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )

    lines = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
    assert Path(lines["CWD"]) == submission
    assert lines["COMP"] == custom_components

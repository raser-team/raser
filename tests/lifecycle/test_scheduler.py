from __future__ import annotations

import builtins
import json
import os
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
    monkeypatch.delenv("RASER_CLUSTER_CPUS", raising=False)
    monkeypatch.delenv("RASER_CLUSTER_MEMORY_MB", raising=False)
    monkeypatch.delenv("RASER_CLUSTER_WALLTIME", raising=False)
    monkeypatch.delenv("RASER_CONDOR_JOB_FLAVOUR", raising=False)
    monkeypatch.delenv("RASER_CONDOR_EXTRA", raising=False)
    monkeypatch.delenv("RASER_SLURM_PARTITION", raising=False)
    monkeypatch.delenv("RASER_SLURM_ACCOUNT", raising=False)
    monkeypatch.delenv("RASER_SLURM_QOS", raising=False)
    monkeypatch.delenv("RASER_SLURM_EXTRA", raising=False)
    for var in (
        "SBATCH_ARRAY_INX",
        "SBATCH_CLUSTERS",
        "SBATCH_WAIT",
        "SBATCH_QUIET",
        "SBATCH_TEST_ONLY",
        "SLURM_CLUSTERS",
        "SQUEUE_STATES",
        "SQUEUE_PARTITION",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.delenv("RASER_EMISSION_CACHE", raising=False)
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
    [
        (None, "hep_sub"),
        ("hep_sub", "hep_sub"),
        ("condor", "condor_submit"),
        ("slurm", "sbatch"),
    ],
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


def test_resolve_scheduler_auto_priority_and_errors(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert scheduler.resolve_scheduler() == "hep_sub"
    monkeypatch.setenv("RASER_SCHEDULER", "   ")
    assert scheduler.resolve_scheduler() == "hep_sub"
    monkeypatch.setenv("RASER_SCHEDULER", " condor ")
    assert scheduler.resolve_scheduler() == "condor"

    monkeypatch.setenv("RASER_SCHEDULER", " slurm ")
    assert scheduler.resolve_scheduler() == "slurm"

    monkeypatch.setenv("RASER_SCHEDULER", "auto")
    monkeypatch.setattr(
        scheduler.shutil,
        "which",
        lambda name: (
            f"/usr/bin/{name}"
            if name in {"hep_sub", "condor_submit", "sbatch"}
            else None
        ),
    )
    assert scheduler.resolve_scheduler() == "hep_sub"

    monkeypatch.setattr(
        scheduler.shutil,
        "which",
        lambda name: (
            f"/usr/bin/{name}" if name in {"condor_submit", "sbatch"} else None
        ),
    )
    assert scheduler.resolve_scheduler() == "condor"

    monkeypatch.setattr(
        scheduler.shutil,
        "which",
        lambda name: "/usr/bin/sbatch" if name == "sbatch" else None,
    )
    assert scheduler.resolve_scheduler() == "slurm"

    monkeypatch.setattr(scheduler.shutil, "which", lambda name: None)
    with pytest.raises(
        ValueError,
        match="Cannot auto-detect a cluster scheduler: none of hep_sub, condor_submit, sbatch found in PATH",
    ):
        scheduler.resolve_scheduler()

    monkeypatch.setenv("RASER_SCHEDULER", "CONDOR")
    with pytest.raises(ValueError, match="Unknown scheduler: CONDOR"):
        scheduler.resolve_scheduler()


def test_cluster_resources_parsing_and_validation(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert scheduler.cluster_resources(2) == scheduler.ClusterResources(
        cpus=1, memory_mb=16000, walltime_s=None, walltime_raw=None
    )

    monkeypatch.setenv("RASER_CLUSTER_CPUS", " 4 ")
    monkeypatch.setenv("RASER_CLUSTER_MEMORY_MB", " 12000 ")
    monkeypatch.setenv("RASER_CLUSTER_WALLTIME", " 1-02:30:15 ")
    assert scheduler.cluster_resources(1) == scheduler.ClusterResources(
        cpus=4, memory_mb=12000, walltime_s=95415, walltime_raw="1-02:30:15"
    )
    # batch_level validation still applies even when RASER_CLUSTER_MEMORY_MB overrides memory
    for bad_level in (0, -1, True):
        with pytest.raises(ValueError, match="Batch memory level must be positive"):
            scheduler.cluster_resources(bad_level)  # type: ignore[arg-type]

    monkeypatch.delenv("RASER_CLUSTER_MEMORY_MB", raising=False)
    monkeypatch.delenv("RASER_CLUSTER_CPUS", raising=False)
    for raw, expected_s in (
        ("45s", 45),
        ("30m", 1800),
        ("2H", 7200),
        ("3d", 259200),
        ("00:05:30", 330),
        ("100:00:00", 360000),
        ("0-00:01:00", 60),
    ):
        monkeypatch.setenv("RASER_CLUSTER_WALLTIME", raw)
        res = scheduler.cluster_resources(1)
        assert res.walltime_s == expected_s
        assert res.walltime_raw == raw

    for bad_cpus in ("0", "-2", "+4", "1.5", "abc", "\u0662"):
        monkeypatch.setenv("RASER_CLUSTER_CPUS", bad_cpus)
        with pytest.raises(ValueError, match="Invalid RASER_CLUSTER_CPUS"):
            scheduler.cluster_resources(1)
    monkeypatch.delenv("RASER_CLUSTER_CPUS", raising=False)

    for bad_mem in ("0", "-100", "+8000", "8G"):
        monkeypatch.setenv("RASER_CLUSTER_MEMORY_MB", bad_mem)
        with pytest.raises(ValueError, match="Invalid RASER_CLUSTER_MEMORY_MB"):
            scheduler.cluster_resources(1)
    monkeypatch.delenv("RASER_CLUSTER_MEMORY_MB", raising=False)

    for bad_wt in ("0s", "00:00:00", "0-00:00:00", "01:60:00", "1-24:00:00", "1.5h", "-5m", "soon"):
        monkeypatch.setenv("RASER_CLUSTER_WALLTIME", bad_wt)
        with pytest.raises(ValueError, match="Invalid RASER_CLUSTER_WALLTIME"):
            scheduler.cluster_resources(1)


@pytest.mark.parametrize(
    ("walltime", "expected_tier"),
    [
        ("300s", "test"),
        ("301s", "short"),
        ("1800s", "short"),
        ("1801s", "mid"),
        ("360000s", "mid"),
        ("360001s", "long"),
        ("2592000s", "long"),
    ],
)
def test_hep_sub_plan_job_and_batch_argument_order_and_walltime_tiers(
    project: Path, monkeypatch: pytest.MonkeyPatch, walltime: str, expected_tier: str
) -> None:
    monkeypatch.setenv("RASER_SCHEDULER", "hep_sub")
    monkeypatch.setenv("RASER_CLUSTER_CPUS", "4")
    monkeypatch.setenv("RASER_CLUSTER_MEMORY_MB", "12000")
    monkeypatch.setenv("RASER_CLUSTER_WALLTIME", walltime)

    single = scheduler.plan_job("signal", COMMAND, 1, group="atlas")
    jobs_dir = str(project / "signal" / "jobs")
    assert single.submit_command == (
        "hep_sub",
        "-o",
        jobs_dir,
        "-e",
        jobs_dir,
        str(single.job_file),
        "-mem",
        "12000",
        "-g",
        "atlas",
        "-cpu",
        "4",
        "-wt",
        expected_tier,
    )

    batch = scheduler.plan_batch("signal", COMMAND, [2, 5, 9], 1, group="atlas")
    assert batch.index_mode == "proc_id"
    assert batch.indices == (2, 5, 9)
    assert batch.submit_file is None and batch.submit_description is None
    assert batch.submit_command == (
        "hep_sub",
        "-o",
        jobs_dir,
        "-e",
        jobs_dir,
        str(batch.job_file),
        "-mem",
        "12000",
        "-g",
        "atlas",
        "-cpu",
        "4",
        "-wt",
        expected_tier,
        "-n",
        "3",
        "-argu",
        "%{ProcId}",
    )
    assert batch.as_dict() == {
        "job_file": str(batch.job_file),
        "shared_worker_command": ["raser", *COMMAND],
        "indices": [2, 5, 9],
        "index_mode": "proc_id",
        "submit_command": list(batch.submit_command),
    }


def test_hep_sub_walltime_exceeded_and_default_cpus_omitted(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RASER_SCHEDULER", "hep_sub")
    plan = scheduler.plan_job("signal", COMMAND, 1, group="atlas")
    assert "-cpu" not in plan.submit_command
    assert "-wt" not in plan.submit_command

    monkeypatch.setenv("RASER_CLUSTER_WALLTIME", "2592001s")
    with pytest.raises(
        ValueError,
        match=r"RASER_CLUSTER_WALLTIME exceeds hep_sub maximum \(2592000 s / 30 d\): '2592001s'",
    ):
        scheduler.plan_job("signal", COMMAND, 1, group="atlas")


def test_condor_resources_walltime_flavour_omission_and_extra_directives(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RASER_SCHEDULER", "condor")
    monkeypatch.setenv("RASER_CLUSTER_CPUS", "4")
    monkeypatch.setenv("RASER_CLUSTER_MEMORY_MB", "10000")

    # Walltime maps upward to JobFlavour when RASER_CONDOR_JOB_FLAVOUR is unset.
    for raw, flavour in (
        ("1200s", "espresso"),
        ("1201s", "microcentury"),
        ("7200s", "longlunch"),
        ("28800s", "workday"),
        ("86400s", "tomorrow"),
        ("259200s", "testmatch"),
        ("604800s", "nextweek"),
    ):
        monkeypatch.setenv("RASER_CLUSTER_WALLTIME", raw)
        desc = _description(scheduler.plan_job("signal", COMMAND, 1))
        assert desc["request_cpus"] == "4"
        assert desc["request_memory"] == "10000"
        assert desc["getenv"] == "True"
        assert desc["+JobFlavour"] == f'"{flavour}"'

    monkeypatch.setenv("RASER_CLUSTER_WALLTIME", "604801s")
    with pytest.raises(
        ValueError,
        match=r"RASER_CLUSTER_WALLTIME exceeds HTCondor JobFlavour maximum \(604800 s / 7 d\): '604801s'",
    ):
        scheduler.plan_job("signal", COMMAND, 1)

    # Explicit empty RASER_CONDOR_JOB_FLAVOUR omits +JobFlavour (non-CERN HTCondor)
    # and skips the JobFlavour cap check while still checking walltime format.
    monkeypatch.setenv("RASER_CONDOR_JOB_FLAVOUR", "")
    monkeypatch.setenv(
        "RASER_CONDOR_EXTRA",
        "# site classads\r\n  +RequestRuntime = 3600  \r\n\r\nGetEnv = False\n+Project = \"raser\"",
    )
    batch = scheduler.plan_batch("signal", COMMAND, [2, 5, 9], 1)
    assert batch.index_mode == "direct"
    assert batch.submit_description is not None
    lines = batch.submit_description.splitlines()
    assert "+JobFlavour" not in batch.submit_description
    assert "getenv = True" not in lines
    assert "GetEnv = False" in lines
    assert "+RequestRuntime = 3600" in lines
    assert '+Project = "raser"' in lines
    assert "arguments = $(job_index)" in lines
    assert any(line.startswith("output = ") and ".job_$(job_index).$(ClusterId).out" in line for line in lines)
    assert any(line.startswith("error = ") and ".job_$(job_index).$(ClusterId).err" in line for line in lines)
    assert any(line.startswith("log = ") and ".$(ClusterId).log" in line for line in lines)
    assert lines[-5:] == ["queue job_index from (", "2", "5", "9", ")"]

    # Reject queue directive in RASER_CONDOR_EXTRA
    monkeypatch.setenv("RASER_CONDOR_EXTRA", "+A = 1\nQUEUE 2\n")
    with pytest.raises(ValueError, match="must not contain a queue directive"):
        scheduler.plan_job("signal", COMMAND, 1)


def test_plan_batch_validation_and_long_name_clipping(project: Path) -> None:
    with pytest.raises(ValueError, match="Batch worker command must contain tokens"):
        scheduler.plan_batch("signal", [], [0, 1], 1)
    for bad_cmd in (["signal", "--job-index", "0"], ["signal", "--job-index=0"]):
        with pytest.raises(ValueError, match="must not contain --job-index"):
            scheduler.plan_batch("signal", bad_cmd, [0, 1], 1)
    for bad_indices in ([], [-1, 0], [0, 0], [True, 2]):
        with pytest.raises(ValueError, match="unique non-negative integers"):
            scheduler.plan_batch("signal", COMMAND, bad_indices, 1)  # type: ignore[arg-type]

    slices = ",".join(f"current.I_{pad},readout.I_{pad}" for pad in range(24))
    long_cmd = ["cflm", "/exp/seed_1", "--job-slices", slices]
    a = scheduler.plan_batch("cflm", long_cmd, [0, 1, 2], 1, group="atlas")
    b = scheduler.plan_batch("cflm", long_cmd, [0, 2, 3], 1, group="atlas")
    assert len(a.job_file.stem.encode("utf-8")) <= 200
    assert len(a.job_file.name.encode("utf-8")) <= 255
    assert a.job_file != b.job_file


def test_batch_worker_script_execution_protects_setup_args_maps_indices_and_exports_emission_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    import subprocess

    repo = tmp_path / "repo"
    (repo / "env").mkdir(parents=True)
    # Fail loudly if $1 leaks into `. env/setup.sh`!
    (repo / "env" / "setup.sh").write_text(
        'if [ "$#" -ne 0 ]; then echo "LEAKED_ARGS=$*" >&2; exit 99; fi\n',
        encoding="utf-8",
    )
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_raser = fake_bin / "raser"
    fake_raser.write_text(
        '#!/bin/bash\n'
        'echo "ARGS=$*"\n'
        'echo "CACHE=$RASER_EMISSION_CACHE"\n'
        'echo "CLUSTER=$RASER_CLUSTER_JOB"\n',
        encoding="utf-8",
    )
    fake_raser.chmod(0o755)

    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    monkeypatch.setattr(scheduler, "REPO_ROOT", repo)
    monkeypatch.setenv("RASER_PROJECT_PATH", "proj")
    monkeypatch.setenv("RASER_EMISSION_CACHE", "shared/emission_cache")
    monkeypatch.delenv("RASER_CALL_PATH", raising=False)

    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("RASER_", "APPTAINER", "SINGULARITY"))
    }
    env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"

    def run_script(script: str, *args: str) -> subprocess.CompletedProcess[str]:
        path = tmp_path / "run.job"
        path.write_text(script + "\n", encoding="utf-8")
        path.chmod(0o755)
        return subprocess.run(
            ["/bin/bash", str(path), *args],
            env=env,
            capture_output=True,
            text=True,
        )

    expected_cache = str((work / "shared" / "emission_cache").absolute())

    # 1. condor direct mode
    monkeypatch.setenv("RASER_SCHEDULER", "condor")
    direct_plan = scheduler.plan_batch("signal", COMMAND, [2, 7], 1)
    direct_script = scheduler.batch_worker_script(direct_plan, None)
    ok = run_script(direct_script, "7")
    assert ok.returncode == 0, ok.stderr
    assert "ARGS=signal run --job-index 7" in ok.stdout
    assert f"CACHE={expected_cache}" in ok.stdout
    assert "CLUSTER=1" in ok.stdout
    assert run_script(direct_script).returncode != 0
    assert run_script(direct_script, "abc").returncode == 2
    assert run_script(direct_script, "-1").returncode == 2

    # 2. hep_sub proc_id contiguous mode (including base-10 check for leading-zero "08")
    monkeypatch.setenv("RASER_SCHEDULER", "hep_sub")
    contig_plan = scheduler.plan_batch("signal", COMMAND, list(range(5, 15)), 1, group="atlas")
    contig_script = scheduler.batch_worker_script(contig_plan, None)
    for proc_arg, expected_idx in (("0", 5), ("2", 7), ("08", 13)):
        res = run_script(contig_script, proc_arg)
        assert res.returncode == 0, res.stderr
        assert f"ARGS=signal run --job-index {expected_idx}" in res.stdout
    assert run_script(contig_script, "10").returncode == 2
    assert run_script(contig_script, "bad").returncode == 2

    # 3. hep_sub proc_id sparse mode
    sparse_indices = [2, 5, 9, 10, 14]
    sparse_plan = scheduler.plan_batch("signal", COMMAND, sparse_indices, 1, group="atlas")
    sparse_script = scheduler.batch_worker_script(sparse_plan, None)
    for pos, expected_idx in enumerate(sparse_indices):
        res = run_script(sparse_script, str(pos))
        assert res.returncode == 0, res.stderr
        assert f"ARGS=signal run --job-index {expected_idx}" in res.stdout
    assert run_script(sparse_script, str(len(sparse_indices))).returncode == 2

    # 4. unknown index_mode rejected
    bad_plan = scheduler.ClusterBatchPlan(
        job_file=tmp_path / "x.job",
        shared_worker_command=("raser", "signal"),
        indices=(0, 1),
        index_mode="bogus",
        submit_command=("echo",),
    )
    with pytest.raises(ValueError, match="Unknown batch index mode: 'bogus'"):
        scheduler.batch_worker_script(bad_plan, None)


def test_main_batch_submission_test_mode_and_host_queue(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("RASER_SCHEDULER", "condor")
    commands: list[tuple[str, ...]] = []

    def fake_run(command, **kwargs):
        commands.append(tuple(command))
        return SimpleNamespace(stdout="3 job(s) submitted to cluster 90123.\n")

    monkeypatch.setattr(scheduler.subprocess, "run", fake_run)

    # Preview mode writes nothing and calls nothing.
    preview = scheduler.main_batch("signal", COMMAND, [1, 4, 7], 1, is_test=True)
    out = capsys.readouterr().out
    assert not project.exists()
    assert commands == []
    assert preview.job_ids == {}
    assert f"# {preview.job_file}" in out
    assert f"# {preview.submit_file}" in out
    assert "condor_submit " in out

    # Real submission writes executable .job and .sub and maps ClusterId.ProcId in index order.
    plan = scheduler.main_batch("signal", COMMAND, [1, 4, 7], 1, is_test=False)
    assert plan.job_file.is_file()
    assert (plan.job_file.stat().st_mode & 0o111) != 0
    assert plan.submit_file is not None and plan.submit_file.is_file()
    assert commands == [("condor_submit", str(plan.submit_file))]
    assert plan.job_ids == {1: "90123.0", 4: "90123.1", 7: "90123.2"}

    # Host submit queue appends one batch command and returns None job IDs.
    queue_file = project / "submit.queue"
    monkeypatch.setenv("RASER_SUBMIT_QUEUE", str(queue_file))
    commands.clear()
    queued = scheduler.main_batch("signal", COMMAND, [1, 4, 7], 1, is_test=False)
    assert commands == []
    assert queued.job_ids == {1: None, 4: None, 7: None}
    assert queue_file.read_text(encoding="utf-8").splitlines() == [
        shlex.join(queued.submit_command)
    ]


def test_alive_jobs_parses_hep_q_and_condor_q_formats_and_handles_failures(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Real hep_q -u output with trailing summary line and malformed lines.
    hep_q_out = (
        "-- Schedd: schedd06.ihep.ac.cn : <10.0.0.1:9618>\n"
        " ID        OWNER   SUBMITTED     RUN_TIME ST PRI SIZE CMD\n"
        "  85284262.0 fucx  12/31 01:00 0+00:00:05 R  0   12.0 job.sh 0\n"
        "  85284262.2 fucx  12/31 01:00 0+00:00:00 I  0   0.0  job.sh 2\n"
        "  123.0.1    fucx  malformed\n"
        "  123abc     fucx  malformed\n"
        "19 jobs; 0 completed, 0 removed, 18 idle, 1 running, 0 held, 0 suspended\n"
    )
    seen_cmd: list[list[str]] = []

    def run_hep_q(cmd, **kwargs):
        seen_cmd.append(list(cmd))
        assert kwargs.get("timeout") == 120
        return SimpleNamespace(returncode=0, stdout=hep_q_out)

    monkeypatch.setenv("RASER_SCHEDULER", "hep_sub")
    monkeypatch.setattr(scheduler.subprocess, "run", run_hep_q)
    live = scheduler.alive_jobs()
    assert live is not None
    assert seen_cmd[0][:2] == ["hep_q", "-u"]
    assert live.contains("85284262") is True
    assert live.contains("85284262.0") is True
    assert live.contains("85284262.1") is False
    assert live.contains("85284262.2") is True
    assert live.contains("19") is False
    assert live.contains("123") is False

    # Passing live snapshot into job_alive does not invoke subprocess again.
    monkeypatch.setattr(
        scheduler.subprocess, "run", lambda *a, **k: pytest.fail("should reuse live snapshot")
    )
    assert scheduler.job_alive("85284262.0", live=live) is True
    assert scheduler.job_alive("85284262.1", live=live) is False

    # Real condor_q -af ClusterId ProcId output plus single-column cluster ID compatibility.
    condor_q_out = "987654 0\n987654 2\n555555\n"
    seen_cmd.clear()

    def run_condor_q(cmd, **kwargs):
        seen_cmd.append(list(cmd))
        return SimpleNamespace(returncode=0, stdout=condor_q_out)

    monkeypatch.setenv("RASER_SCHEDULER", "condor")
    monkeypatch.setattr(scheduler.subprocess, "run", run_condor_q)
    condor_live = scheduler.alive_jobs()
    assert condor_live is not None
    assert seen_cmd == [["condor_q", "-af", "ClusterId", "ProcId"]]
    assert condor_live.contains("987654") is True
    assert condor_live.contains("987654.0") is True
    assert condor_live.contains("987654.1") is False
    assert condor_live.contains("987654.2") is True
    assert condor_live.contains("555555") is True
    assert condor_live.contains("555555.0") is False

    # Failure cases return None.
    monkeypatch.setattr(
        scheduler.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=1, stdout="")
    )
    assert scheduler.alive_jobs() is None
    assert scheduler.job_alive("987654") is None

    def raise_timeout(*a, **k):
        raise scheduler.subprocess.TimeoutExpired(cmd="condor_q", timeout=120)

    monkeypatch.setattr(scheduler.subprocess, "run", raise_timeout)
    assert scheduler.alive_jobs() is None

    monkeypatch.setenv("RASER_SCHEDULER", "auto")
    monkeypatch.setattr(scheduler.shutil, "which", lambda name: None)
    assert scheduler.alive_jobs() is None

    # getpass.getuser failure returns None cleanly; non-ASCII digits are ignored.
    monkeypatch.setenv("RASER_SCHEDULER", "hep_sub")
    monkeypatch.setattr(
        scheduler.getpass,
        "getuser",
        lambda: (_ for _ in ()).throw(OSError("no user")),
    )
    assert scheduler.alive_jobs() is None

    parsed = scheduler._parse_live_jobs("١٢ ٣\n00 01\n85284262.0 user R\n")
    assert parsed.contains("85284262.0") is True
    assert parsed.contains("00.01") is True
    assert parsed.contains("١٢") is False
    assert parsed.contains("١٢.٣") is False


def test_real_bad_utf8_scheduler_output_returns_none_on_query_and_raises_unknown_status_on_submit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raser.lifecycle import jobs

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    for cmd_name, payload in (
        ("condor_q", r"100 0\377\n100 1\n"),
        ("condor_submit", r"\377"),
    ):
        exe = fake_bin / cmd_name
        exe.write_text(f"#!/bin/bash\nprintf '{payload}'\n", encoding="utf-8")
        exe.chmod(0o755)

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path / "proj"))
    monkeypatch.setenv("RASER_SCHEDULER", "condor")
    monkeypatch.delenv("RASER_SUBMIT_QUEUE", raising=False)
    monkeypatch.setenv("PATH", f"{fake_bin}:/usr/bin:/bin")

    # Corrupt UTF-8 bytes from condor_q must yield None (uncertain), never an empty LiveJobs.
    assert scheduler.alive_jobs() is None

    # Corrupt UTF-8 bytes from condor_submit (exit 0) must surface an unknown-status RuntimeError.
    for count in (1, 2):
        with pytest.raises(
            RuntimeError,
            match=r"Cluster submission status unknown.*check the cluster queue",
        ):
            jobs.run_indexed_jobs(
                ["signal"], [], count, use_cluster=True, mem=1, destination="signal"
            )

    # Unexpected ValueError inside subprocess.run wraps as RuntimeError, not config ValueError.
    monkeypatch.setattr(
        scheduler.subprocess,
        "run",
        lambda *a, **k: (_ for _ in ()).throw(ValueError("bad submit")),
    )
    for count in (1, 2):
        with pytest.raises(RuntimeError, match="Cluster accepted indices"):
            jobs.run_indexed_jobs(
                ["signal"], [], count, use_cluster=True, mem=1, destination="signal"
            )


def test_worker_scripts_preserve_non_cern_scheduler_env_and_depth_under_getenv_false(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json
    import subprocess
    import sys

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_raser = fake_bin / "raser"
    fake_raser.write_text(
        f"#!{sys.executable}\n"
        "import json, os\n"
        "keys = ('RASER_SCHEDULER', 'RASER_CLUSTER_CPUS', 'RASER_CLUSTER_MEMORY_MB', "
        "'RASER_CLUSTER_WALLTIME', 'RASER_CONDOR_JOB_FLAVOUR', 'RASER_CONDOR_EXTRA', "
        "'RASER_RESUBMIT_DEPTH', 'RASER_EMISSION_CACHE')\n"
        "print(json.dumps({k: os.environ.get(k) for k in keys}))\n",
        encoding="utf-8",
    )
    fake_raser.chmod(0o755)

    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    monkeypatch.setattr(scheduler, "REPO_ROOT", None)
    monkeypatch.setenv("RASER_PROJECT_PATH", "proj")
    monkeypatch.delenv("RASER_CALL_PATH", raising=False)
    monkeypatch.setenv("RASER_SCHEDULER", "condor")
    monkeypatch.setenv("RASER_CLUSTER_CPUS", "2")
    monkeypatch.setenv("RASER_CLUSTER_MEMORY_MB", "4000")
    monkeypatch.setenv("RASER_CLUSTER_WALLTIME", "10m")
    monkeypatch.setenv("RASER_CONDOR_JOB_FLAVOUR", "")
    monkeypatch.setenv("RASER_CONDOR_EXTRA", "+MaxRuntime = 600\ngetenv = False")
    monkeypatch.setenv("RASER_RESUBMIT_DEPTH", "1")
    monkeypatch.setenv("RASER_EMISSION_CACHE", "em_cache")

    minimal_env = {"PATH": f"{fake_bin}:/usr/bin:/bin", "HOME": str(tmp_path)}
    expected = {
        "RASER_SCHEDULER": "condor",
        "RASER_CLUSTER_CPUS": "2",
        "RASER_CLUSTER_MEMORY_MB": "4000",
        "RASER_CLUSTER_WALLTIME": "10m",
        "RASER_CONDOR_JOB_FLAVOUR": "",
        "RASER_CONDOR_EXTRA": "+MaxRuntime = 600\ngetenv = False",
        "RASER_RESUBMIT_DEPTH": "1",
        "RASER_EMISSION_CACHE": str((work / "em_cache").absolute()),
    }

    single_plan = scheduler.plan_job("signal", COMMAND, 1)
    single_path = scheduler.gen_job(
        tmp_path / "single.job", scheduler.worker_script(single_plan.worker_command, None)
    )
    single_res = subprocess.run(
        ["/bin/bash", str(single_path)], env=minimal_env, capture_output=True, text=True, check=True
    )
    assert json.loads(single_res.stdout) == expected

    batch_plan = scheduler.plan_batch("signal", COMMAND, [2, 5, 9], 1)
    batch_path = scheduler.gen_job(
        tmp_path / "batch.job", scheduler.batch_worker_script(batch_plan, None)
    )
    batch_res = subprocess.run(
        ["/bin/bash", str(batch_path), "5"], env=minimal_env, capture_output=True, text=True, check=True
    )
    assert json.loads(batch_res.stdout) == expected


def test_batch_worker_script_large_64bit_contiguous_indices_avoid_bash_overflow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_raser = fake_bin / "raser"
    fake_raser.write_text('#!/bin/bash\necho "ARGS=$*"\n', encoding="utf-8")
    fake_raser.chmod(0o755)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(scheduler, "REPO_ROOT", None)
    monkeypatch.setenv("RASER_PROJECT_PATH", "proj")
    monkeypatch.setenv("RASER_SCHEDULER", "hep_sub")

    huge = [2**63 - 1, 2**63]
    plan = scheduler.plan_batch("signal", COMMAND, huge, 1, group="atlas")
    script = scheduler.batch_worker_script(plan, None)
    assert "raser_job_indices=" in script
    path = scheduler.gen_job(tmp_path / "huge.job", script)
    res = subprocess.run(
        ["/bin/bash", str(path), "1"],
        env={"PATH": f"{fake_bin}:/usr/bin:/bin", "HOME": str(tmp_path)},
        capture_output=True,
        text=True,
        check=True,
    )
    assert f"ARGS=signal run --job-index {2**63}" in res.stdout


def test_slurm_plan_job_and_batch_options_walltime_array_and_validation(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RASER_SCHEDULER", "slurm")
    monkeypatch.setattr(
        scheduler.grp,
        "getgrgid",
        lambda _gid: (_ for _ in ()).throw(AssertionError("slurm must not call grp.getgrgid")),
    )
    monkeypatch.setenv("RASER_CLUSTER_CPUS", "4")
    monkeypatch.setenv("RASER_CLUSTER_MEMORY_MB", "12000")
    monkeypatch.setenv("RASER_SLURM_PARTITION", " cpu ")
    monkeypatch.setenv("RASER_SLURM_ACCOUNT", " ihepai ")
    monkeypatch.setenv("RASER_SLURM_QOS", " cpudebug ")
    monkeypatch.setenv(
        "RASER_SLURM_EXTRA",
        '-A altacct --constraint="el9" --export=NONE # inline comment',
    )

    jobs_dir = (project / "signal" / "jobs").resolve()

    for raw_wt, expected_time in (
        ("45s", "00:00:45"),
        ("2h", "02:00:00"),
        ("23:59:59", "23:59:59"),
        ("1d", "1-00:00:00"),
        ("36h", "1-12:00:00"),
        ("10d", "10-00:00:00"),
    ):
        monkeypatch.setenv("RASER_CLUSTER_WALLTIME", raw_wt)
        single = scheduler.plan_job("signal", COMMAND, 1, group="ignored")
        assert single.submit_file is None
        assert single.submit_description is None
        stem = single.job_file.stem
        assert single.submit_command == (
            "sbatch",
            "--parsable",
            f"--job-name={stem}",
            f"--output={jobs_dir / f'{stem}.%j.out'}",
            f"--error={jobs_dir / f'{stem}.%j.err'}",
            "--cpus-per-task=4",
            "--mem=12000M",
            f"--time={expected_time}",
            "--partition=cpu",
            "--account=ihepai",
            "--qos=cpudebug",
            "-A",
            "altacct",
            "--constraint=el9",
            "--export=NONE",
            str(single.job_file.resolve()),
        )

    for indices, expected_spec in (
        ([0, 1], "0-1"),
        ([9, 4, 5, 6, 1], "1,4-6,9"),
        ([4], "4"),
        ([0, 2, 4], "0,2,4"),
    ):
        batch = scheduler.plan_batch("signal", COMMAND, indices, 1, group="ignored")
        assert batch.index_mode == "slurm_array"
        assert batch.submit_file is None
        assert batch.submit_description is None
        stem = batch.job_file.stem
        assert batch.submit_command == (
            "sbatch",
            "--parsable",
            f"--job-name={stem}",
            f"--output={jobs_dir / f'{stem}.job_%a.%A.out'}",
            f"--error={jobs_dir / f'{stem}.job_%a.%A.err'}",
            "--cpus-per-task=4",
            "--mem=12000M",
            "--time=10-00:00:00",
            "--partition=cpu",
            "--account=ihepai",
            "--qos=cpudebug",
            f"--array={expected_spec}",
            "-A",
            "altacct",
            "--constraint=el9",
            "--export=NONE",
            str(batch.job_file.resolve()),
        )

    # Whitespace inside partition/account/qos is rejected with stripped value in message.
    for var_name in ("RASER_SLURM_PARTITION", "RASER_SLURM_ACCOUNT", "RASER_SLURM_QOS"):
        monkeypatch.setenv(var_name, " cpu debug ")
        with pytest.raises(
            ValueError,
            match=rf"Invalid {var_name}: 'cpu debug'; must not contain whitespace",
        ):
            scheduler.plan_job("signal", COMMAND, 1)
        monkeypatch.delenv(var_name, raising=False)

    # Unmatched quotes and --array/-a in RASER_SLURM_EXTRA are rejected.
    monkeypatch.setenv("RASER_SLURM_EXTRA", '--constraint="unclosed')
    with pytest.raises(ValueError, match="Invalid RASER_SLURM_EXTRA:"):
        scheduler.plan_job("signal", COMMAND, 1)

    for bad_extra in (
        "--array=0-3",
        "--array 0-3",
        "--arra=2-3",
        "--ar=0-1",
        "-a 0-3",
        "--gres=gpu:1 -a0-3",
        "-va2-3",
        "--nice --array=4",
        "--nice -a4",
    ):
        monkeypatch.setenv("RASER_SLURM_EXTRA", bad_extra)
        with pytest.raises(ValueError, match="RASER_SLURM_EXTRA must not contain --array/-a"):
            scheduler.plan_batch("signal", COMMAND, [0, 1], 1)

    for bad_cluster_extra in (
        "--clusters=other",
        "--clusters other",
        "--cluster=other",
        "--clu=other",
        "-M other",
        "-Mother",
        "-vMremote",
        "--nice --clusters=else",
        "--nice -Melse",
    ):
        monkeypatch.setenv("RASER_SLURM_EXTRA", bad_cluster_extra)
        with pytest.raises(ValueError, match="RASER_SLURM_EXTRA must not contain --clusters/-M"):
            scheduler.plan_job("signal", COMMAND, 1)

    for bad_mode_extra in (
        "--quiet",
        "--qui",
        "-Q",
        "-vQ",
        "--nice --quiet",
        "--comment -- --quiet",
        "--wait",
        "--wa",
        "-W",
        "-vW",
        "--nice --wait",
        "--comment -- --wait",
        "--test-only",
        "--tes",
        "--nice --test-only",
        "--comment -- --test-only",
        "--help",
        "-h",
        "--usage",
        "--version",
        "--vers",
        "-V",
        "--json",
    ):
        monkeypatch.setenv("RASER_SLURM_EXTRA", bad_mode_extra)
        with pytest.raises(
            ValueError,
            match="must not contain --quiet/-Q, --wait/-W, --test-only",
        ):
            scheduler.plan_job("signal", COMMAND, 1)

    for bad_after_dd in (
        "--comment -- --array=1",
        "--commen -- -a4",
        "-- --array=1",
        "--comment -- --clusters=else",
        "--commen -- -Melse",
    ):
        monkeypatch.setenv("RASER_SLURM_EXTRA", bad_after_dd)
        with pytest.raises(ValueError, match="RASER_SLURM_EXTRA must not contain"):
            scheduler.plan_job("signal", COMMAND, 1)
        with pytest.raises(ValueError, match="RASER_SLURM_EXTRA must not contain"):
            scheduler.plan_batch("signal", COMMAND, [0, 1, 2], 1)

    # Legitimate flags (including --nice, --comment=-analysis, --comment=--, --comment a-b, --cluster-constraint, --verbose) pass.
    monkeypatch.setenv(
        "RASER_SLURM_EXTRA",
        "--nice --nice=100 --comment=-analysis --commen=-analysis --comment=-- --comment a-b --cluster-constraint=el9 --verbose -A myacct",
    )
    ok_extra = scheduler.plan_job("signal", COMMAND, 1)
    assert "--nice" in ok_extra.submit_command
    assert "--comment=-analysis" in ok_extra.submit_command
    assert "--comment=--" in ok_extra.submit_command
    assert "--cluster-constraint=el9" in ok_extra.submit_command
    assert "--verbose" in ok_extra.submit_command
    monkeypatch.setenv("RASER_SLURM_EXTRA", "--comment --")
    assert "--" in scheduler.plan_job("signal", COMMAND, 1).submit_command
    monkeypatch.delenv("RASER_SLURM_EXTRA", raising=False)

    # Conflicting native Slurm environment variables are rejected cleanly (including empty string presence).
    for slurm_var, val in (
        ("SBATCH_ARRAY_INX", "1"),
        ("SBATCH_CLUSTERS", "other"),
        ("SBATCH_WAIT", ""),
        ("SBATCH_WAIT", "1"),
        ("SBATCH_QUIET", ""),
        ("SBATCH_TEST_ONLY", ""),
        ("SLURM_CLUSTERS", "else"),
    ):
        monkeypatch.setenv(slurm_var, val)
        with pytest.raises(
            ValueError,
            match=rf"Unsupported Slurm environment variable {slurm_var} is set",
        ):
            scheduler.plan_job("signal", COMMAND, 1)
        monkeypatch.delenv(slurm_var, raising=False)

    # Literal '%' in user project path is escaped as '%%' in --output/--error only.
    monkeypatch.setenv("RASER_PROJECT_PATH", "proj_%j")
    pct_plan = scheduler.plan_batch("signal", COMMAND, [1, 4], 1)
    assert "proj_%%j" in pct_plan.submit_command[3]
    assert pct_plan.submit_command[3].endswith(".job_%a.%A.out")
    assert "proj_%%j" in pct_plan.submit_command[4]
    assert pct_plan.submit_command[4].endswith(".job_%a.%A.err")
    assert "proj_%j" in pct_plan.submit_command[-1]
    assert "proj_%%j" not in pct_plan.submit_command[-1]


def test_slurm_batch_worker_script_execution_and_export_none_resume_env(
    tmp_path: Path, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json
    import subprocess
    import sys

    repo = tmp_path / "repo"
    (repo / "env").mkdir(parents=True)
    (repo / "env" / "setup.sh").write_text(
        'if [ "$#" -ne 0 ]; then echo "LEAKED_ARGS=$*" >&2; exit 99; fi\n',
        encoding="utf-8",
    )
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_raser = fake_bin / "raser"
    fake_raser.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "keys = ('RASER_SCHEDULER', 'RASER_CLUSTER_CPUS', 'RASER_CLUSTER_MEMORY_MB', "
        "'RASER_CLUSTER_WALLTIME', 'RASER_SLURM_PARTITION', 'RASER_SLURM_ACCOUNT', "
        "'RASER_SLURM_QOS', 'RASER_SLURM_EXTRA', 'RASER_RESUBMIT_DEPTH', "
        "'RASER_EMISSION_CACHE', 'RASER_CLUSTER_JOB')\n"
        "print(json.dumps({'argv': sys.argv[1:], 'env': {k: os.environ.get(k) for k in keys}}))\n",
        encoding="utf-8",
    )
    fake_raser.chmod(0o755)

    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    monkeypatch.setattr(scheduler, "REPO_ROOT", repo)
    monkeypatch.setenv("RASER_PROJECT_PATH", "proj")
    monkeypatch.delenv("RASER_CALL_PATH", raising=False)
    monkeypatch.setenv("RASER_SCHEDULER", "slurm")
    monkeypatch.setenv("RASER_CLUSTER_CPUS", "2")
    monkeypatch.setenv("RASER_CLUSTER_MEMORY_MB", "4000")
    monkeypatch.setenv("RASER_CLUSTER_WALLTIME", "30m")
    monkeypatch.setenv("RASER_SLURM_PARTITION", " cpu ")
    monkeypatch.setenv("RASER_SLURM_ACCOUNT", "ihepai")
    monkeypatch.setenv("RASER_SLURM_QOS", "cpudebug")
    monkeypatch.setenv("RASER_SLURM_EXTRA", "--export=NONE --constraint=el9")
    monkeypatch.setenv("RASER_RESUBMIT_DEPTH", "2")
    monkeypatch.setenv("RASER_EMISSION_CACHE", "em_cache")

    plan = scheduler.plan_batch("signal", COMMAND, [1, 4, 9], 1)
    script = scheduler.batch_worker_script(plan, None)
    script_path = scheduler.gen_job(tmp_path / "slurm_batch.job", script)

    base_env = {"PATH": f"{fake_bin}:/usr/bin:/bin", "HOME": str(tmp_path)}

    # Valid SLURM_ARRAY_TASK_ID (even with stray positional arg cleared by set --)
    ok = subprocess.run(
        ["/bin/bash", str(script_path), "stray_arg"],
        env={**base_env, "SLURM_ARRAY_TASK_ID": "4"},
        capture_output=True,
        text=True,
    )
    assert ok.returncode == 0, ok.stderr
    payload = json.loads(ok.stdout)
    assert payload["argv"] == ["signal", "run", "--job-index", "4"]
    assert payload["env"] == {
        "RASER_SCHEDULER": "slurm",
        "RASER_CLUSTER_CPUS": "2",
        "RASER_CLUSTER_MEMORY_MB": "4000",
        "RASER_CLUSTER_WALLTIME": "30m",
        "RASER_SLURM_PARTITION": "cpu",
        "RASER_SLURM_ACCOUNT": "ihepai",
        "RASER_SLURM_QOS": "cpudebug",
        "RASER_SLURM_EXTRA": "--export=NONE --constraint=el9",
        "RASER_RESUBMIT_DEPTH": "2",
        "RASER_EMISSION_CACHE": str((work / "em_cache").absolute()),
        "RASER_CLUSTER_JOB": "1",
    }

    # Missing or non-numeric SLURM_ARRAY_TASK_ID rejected before setup.sh
    missing = subprocess.run(
        ["/bin/bash", str(script_path)],
        env=base_env,
        capture_output=True,
        text=True,
    )
    assert missing.returncode != 0
    assert "missing SLURM_ARRAY_TASK_ID" in missing.stderr

    for bad_tid in ("abc", "-1", "4_1"):
        bad = subprocess.run(
            ["/bin/bash", str(script_path)],
            env={**base_env, "SLURM_ARRAY_TASK_ID": bad_tid},
            capture_output=True,
            text=True,
        )
        assert bad.returncode == 2
        assert f"invalid SLURM_ARRAY_TASK_ID: {bad_tid}" in bad.stderr

    # Numeric but unplanned task ID is rejected before running raser.
    unplanned = subprocess.run(
        ["/bin/bash", str(script_path)],
        env={**base_env, "SLURM_ARRAY_TASK_ID": "2"},
        capture_output=True,
        text=True,
    )
    assert unplanned.returncode == 2
    assert "unexpected SLURM_ARRAY_TASK_ID: 2" in unplanned.stderr

    # Contiguous range check rejects out-of-range task IDs and unsets stale login env.
    monkeypatch.delenv("RASER_SLURM_ACCOUNT", raising=False)
    monkeypatch.delenv("RASER_SLURM_QOS", raising=False)
    monkeypatch.delenv("RASER_CLUSTER_MEMORY_MB", raising=False)
    monkeypatch.delenv("RASER_RESUBMIT_DEPTH", raising=False)
    contig_plan = scheduler.plan_batch("signal", COMMAND, [5, 6, 7], 1)
    contig_path = scheduler.gen_job(
        tmp_path / "slurm_contig.job", scheduler.batch_worker_script(contig_plan, None)
    )
    clean_res = subprocess.run(
        ["/bin/bash", str(contig_path)],
        env={
            **base_env,
            "SLURM_ARRAY_TASK_ID": "6",
            "RASER_SLURM_ACCOUNT": "stale_login",
            "RASER_SLURM_QOS": "stale_qos",
            "RASER_CLUSTER_MEMORY_MB": "111",
            "RASER_RESUBMIT_DEPTH": "8",
        },
        capture_output=True,
        text=True,
    )
    assert clean_res.returncode == 0, clean_res.stderr
    clean_env = json.loads(clean_res.stdout)["env"]
    assert clean_env["RASER_SLURM_ACCOUNT"] is None
    assert clean_env["RASER_SLURM_QOS"] is None
    assert clean_env["RASER_CLUSTER_MEMORY_MB"] is None
    assert clean_env["RASER_RESUBMIT_DEPTH"] is None
    for out_of_range in ("4", "8"):
        rej = subprocess.run(
            ["/bin/bash", str(contig_path)],
            env={**base_env, "SLURM_ARRAY_TASK_ID": out_of_range},
            capture_output=True,
            text=True,
        )
        assert rej.returncode == 2
        assert f"unexpected SLURM_ARRAY_TASK_ID: {out_of_range}" in rej.stderr


def test_slurm_main_submission_parsable_formats_preview_and_host_queue(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from raser.lifecycle import jobs

    monkeypatch.setenv("RASER_SCHEDULER", "slurm")
    commands: list[tuple[str, ...]] = []
    outputs = iter(
        [
            "4800102\n",
            "info: qos applied\n4800103;hpc_cluster\n",
            "plugin notice\n4800104;hpc_cluster\n",
            "unexpected text without id\n",
        ]
    )

    def fake_run(command, **kwargs):
        commands.append(tuple(command))
        return SimpleNamespace(stdout=next(outputs))

    monkeypatch.setattr(scheduler.subprocess, "run", fake_run)

    preview = scheduler.main_batch("signal", COMMAND, [9, 4, 1], 1, is_test=True)
    out = capsys.readouterr().out
    assert not project.exists()
    assert commands == []
    assert preview.job_ids == {}
    assert f"# {preview.job_file}" in out
    assert "sbatch --parsable" in out
    assert "--array=1,4,9" in out

    single_plain = scheduler.main("signal", COMMAND, 1)
    assert single_plain.job_id == "4800102"
    assert single_plain.submit_file is None

    single_cluster = scheduler.main("signal", COMMAND, 1)
    assert single_cluster.job_id == "4800103"

    batch = scheduler.main_batch("signal", COMMAND, [9, 4, 1], 1)
    assert batch.job_ids == {9: "4800104_9", 4: "4800104_4", 1: "4800104_1"}
    assert batch.job_file.is_file()
    assert (batch.job_file.stat().st_mode & 0o111) != 0

    # Unmatched stdout from sbatch raises SubmissionStatusUnknownError rather than returning None.
    with pytest.raises(
        scheduler.SubmissionStatusUnknownError, match="did not return a parsable job ID"
    ):
        scheduler.main_batch("signal", COMMAND, [0, 1], 1)

    # Non-zero sbatch exit AFTER reporting a job ID also surfaces unknown status through jobs.
    def fail_after_id(command, **kwargs):
        raise scheduler.subprocess.CalledProcessError(3, command, output="910\n", stderr="err")

    monkeypatch.setattr(scheduler.subprocess, "run", fail_after_id)
    with pytest.raises(scheduler.SubmissionStatusUnknownError) as exc_info:
        jobs.run_indexed_jobs(
            ["signal"], [], 2, use_cluster=True, mem=1, destination="signal"
        )
    msg = str(exc_info.value)
    assert "Cluster submission status unknown" in msg
    assert "job ID 910" in msg
    assert msg.count("check the cluster queue before retrying") == 1

    queue_file = project / "slurm.queue"
    monkeypatch.setenv("RASER_SUBMIT_QUEUE", str(queue_file))
    commands.clear()
    queued = scheduler.main_batch("signal", COMMAND, [1, 4, 9], 1)
    assert commands == []
    assert queued.job_ids == {1: None, 4: None, 9: None}
    assert queue_file.read_text(encoding="utf-8").splitlines() == [
        shlex.join(queued.submit_command)
    ]

    # Embedded newlines in submit args are rejected when queuing for host execution.
    monkeypatch.setenv("RASER_SLURM_EXTRA", '--comment="line1\nline2"')
    with pytest.raises(ValueError, match="must not contain newlines"):
        scheduler.main_batch("signal", COMMAND, [1, 4], 1)


def test_slurm_alive_jobs_squeue_parsing_errors_and_env_snapshot(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    squeue_out = "4800102_1\n4800102_4\n4800103\n4800102_1_2\n٤٨_١\n\n"
    seen: list[tuple[list[str], dict[str, str] | None]] = []

    def run_squeue(cmd, **kwargs):
        seen.append((list(cmd), kwargs.get("env")))
        assert kwargs.get("timeout") == 120
        assert kwargs.get("encoding") == "utf-8"
        return SimpleNamespace(returncode=0, stdout=squeue_out)

    monkeypatch.setenv("RASER_SCHEDULER", "slurm")
    monkeypatch.setenv("SQUEUE_STATES", "running")
    monkeypatch.setenv("SQUEUE_PARTITION", "gpu")
    monkeypatch.setattr(scheduler.getpass, "getuser", lambda: "fucx")
    monkeypatch.setattr(scheduler.subprocess, "run", run_squeue)

    live = scheduler.alive_jobs()
    assert live is not None
    assert live.scheduler == "slurm"
    assert seen[0][0] == ["squeue", "-u", "fucx", "-a", "-h", "-r", "-o", "%i"]
    assert seen[0][1] is not None
    assert "SQUEUE_STATES" not in seen[0][1]
    assert "SQUEUE_PARTITION" not in seen[0][1]
    assert live.contains("4800102_1") is True
    assert live.contains("4800102_4") is True
    assert live.contains("4800102_2") is False
    assert live.contains("4800102") is True
    assert live.contains("4800103") is True
    assert live.contains("4800103_0") is False
    assert live.contains("٤٨_١") is False
    assert scheduler.job_alive("4800102_4", live=live, recorded_scheduler="slurm") is True
    assert scheduler.job_alive("4800102_9", live=live, recorded_scheduler="slurm") is False
    # Cross-scheduler queries return None (uncertain) instead of False.
    assert scheduler.job_alive("123456.0", live=live) is None
    assert scheduler.job_alive("123456", live=live, recorded_scheduler="condor") is None
    condor_snap = scheduler.LiveJobs(frozenset(), frozenset(), scheduler="condor")
    assert scheduler.job_alive("4800102_4", live=condor_snap) is None
    assert scheduler.job_alive("4800103", live=condor_snap, recorded_scheduler="slurm") is None

    # Unexpanded array syntax under slurm (even with trailing tokens or spaces) yields None.
    for unexpanded in ("4800102_[1,4-6]\n", "4800102_[1,4-6] other\n", "4800102_[0, 1, 2]\n"):
        monkeypatch.setattr(
            scheduler.subprocess,
            "run",
            lambda *a, _out=unexpanded, **k: SimpleNamespace(returncode=0, stdout=_out),
        )
        assert scheduler.alive_jobs() is None

    # Non-empty SLURM_CLUSTERS makes alive_jobs return None (uncertain) instead of cross-cluster delete.
    monkeypatch.setenv("SLURM_CLUSTERS", "else")
    assert scheduler.alive_jobs() is None
    monkeypatch.delenv("SLURM_CLUSTERS", raising=False)

    # Non-zero exit and timeout return None.
    monkeypatch.setattr(
        scheduler.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=1, stdout="")
    )
    assert scheduler.alive_jobs() is None

    monkeypatch.setattr(
        scheduler.subprocess,
        "run",
        lambda *a, **k: (_ for _ in ()).throw(
            scheduler.subprocess.TimeoutExpired(cmd="squeue", timeout=120)
        ),
    )
    assert scheduler.alive_jobs() is None

    # scheduler_env_snapshot always returns all 11 keys cleanly.
    monkeypatch.setenv("RASER_SCHEDULER", "auto")
    monkeypatch.setattr(scheduler.shutil, "which", lambda _name: None)
    monkeypatch.setenv("RASER_SLURM_PARTITION", "   ")
    monkeypatch.setenv("RASER_SLURM_ACCOUNT", " ihepai ")
    monkeypatch.delenv("RASER_SLURM_QOS", raising=False)
    monkeypatch.setenv("RASER_SLURM_EXTRA", "  --gres=gpu:1  ")
    snap = scheduler.scheduler_env_snapshot()
    assert len(snap) == 11
    assert snap["RASER_SCHEDULER"] == "auto"
    assert snap["RASER_SLURM_PARTITION"] is None
    assert snap["RASER_SLURM_ACCOUNT"] == "ihepai"
    assert snap["RASER_SLURM_QOS"] is None
    assert snap["RASER_SLURM_EXTRA"] == "  --gres=gpu:1  "


def test_slurm_corrupt_utf8_and_cross_scheduler_status_protection(
    tmp_path: Path, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    from raser.lifecycle import status
    from raser.lifecycle import workflow
    from raser.lifecycle.slices import Slice
    from raser.supports import seeding

    # Isolated fake binaries: corrupt UTF-8 from squeue -> None; from sbatch -> unknown status.
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    for exe_name, payload in (("squeue", r"4800102_1\377\n"), ("sbatch", r"\377")):
        exe = fake_bin / exe_name
        exe.write_text(f"#!/bin/bash\nprintf '{payload}'\n", encoding="utf-8")
        exe.chmod(0o755)
    monkeypatch.setenv("RASER_SCHEDULER", "slurm")
    monkeypatch.setenv("PATH", f"{fake_bin}:/usr/bin:/bin")

    assert scheduler.alive_jobs() is None
    with pytest.raises(scheduler.SubmissionStatusUnknownError, match="could not be decoded"):
        scheduler.main_batch("signal", COMMAND, [0, 1], 1)

    # End-to-end: SQUEUE_STATES / SQUEUE_PARTITION and switching to condor preserve Slurm records.
    trace_dir = tmp_path / "trace"
    trace_dir.mkdir()
    (trace_dir / "live").write_text("800_0\n800_1\n800_2\n", encoding="utf-8")
    (fake_bin / "sbatch").write_text(
        "#!/bin/bash\nprintf 'site notice\\n800;hpc\\n'\n", encoding="utf-8"
    )
    (fake_bin / "sbatch").chmod(0o755)
    (fake_bin / "squeue").write_text(
        "#!/bin/bash\n"
        'if [ -n "$SQUEUE_STATES" ] || [ -n "$SQUEUE_PARTITION" ]; then exit 0; fi\n'
        f'cat "{trace_dir / "live"}"\n',
        encoding="utf-8",
    )
    (fake_bin / "squeue").chmod(0o755)
    (fake_bin / "condor_q").write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
    (fake_bin / "condor_q").chmod(0o755)

    exp = project / "toy_slurm"
    exp.mkdir(parents=True)
    (exp / "config.json").write_text(
        json.dumps({"workflow": "toy_slurm", "set": {}, "scan": {}}), encoding="utf-8"
    )
    flow = workflow.Workflow(
        name="toy_slurm",
        slices=(Slice("first", lambda options: None),),
        device=False,
    )
    monkeypatch.setitem(workflow.WORKFLOWS, "toy_slurm", flow)
    monkeypatch.setattr(workflow, "_commit", lambda: "abc")
    monkeypatch.setattr(seeding, "seed_generators", lambda *a, **k: None)

    kw = dict(
        jobs=3,
        batch=True,
        mem=1,
        seed=1,
        dry_run=False,
        _entry_command_prefix=("toy_slurm",),
        _argv=["-b", "toy_slurm", "-s", "3", "--seed", "1"],
    )
    workflow.execute(flow, kw)
    folder = exp / "runs" / "default" / "seed_1"
    saved_records = sorted((folder / "batch").glob("*.submitted"))
    assert len(saved_records) == 3
    for rec in saved_records:
        data = json.loads(rec.read_text(encoding="utf-8"))
        assert data["scheduler"] == "slurm"

    # Terminal SQUEUE_* filter variables must not hide live jobs or delete records.
    monkeypatch.setenv("SQUEUE_STATES", "running")
    monkeypatch.setenv("SQUEUE_PARTITION", "gpu")
    lines_filtered = status._lines(flow, exp, {})
    assert any("submitted [0, 1, 2]" in line for line in lines_filtered)
    assert len(list((folder / "batch").glob("*.submitted"))) == 3
    monkeypatch.delenv("SQUEUE_STATES", raising=False)
    monkeypatch.delenv("SQUEUE_PARTITION", raising=False)

    # Switching RASER_SCHEDULER to condor must report uncertain and keep all 3 Slurm records.
    monkeypatch.setenv("RASER_SCHEDULER", "condor")
    lines_condor = status._lines(flow, exp, {})
    assert any("uncertain [0, 1, 2]" in line for line in lines_condor)
    assert len(list((folder / "batch").glob("*.submitted"))) == 3

    # Setting SLURM_CLUSTERS (non-empty or empty) must report uncertain and keep all 3 Slurm records.
    monkeypatch.setenv("RASER_SCHEDULER", "slurm")
    for cluster_val in ("else", ""):
        monkeypatch.setenv("SLURM_CLUSTERS", cluster_val)
        lines_other_cluster = status._lines(flow, exp, {})
        assert any("uncertain [0, 1, 2]" in line for line in lines_other_cluster)
        assert len(list((folder / "batch").glob("*.submitted"))) == 3
    monkeypatch.delenv("SLURM_CLUSTERS", raising=False)

    # Concurrent replacement under folder lock with SAME job ID but DIFFERENT scheduler keeps new record.
    race_folder = tmp_path / "race_same_id"
    (race_folder / "batch").mkdir(parents=True)
    workflow._note_submitted(race_folder, 0, ["first"], "800", "g")
    rec_file = next((race_folder / "batch").glob("*.submitted"))
    assert json.loads(rec_file.read_text(encoding="utf-8"))["scheduler"] == "slurm"
    query_calls: list[int] = []

    def switch_to_condor_same_id():
        if not query_calls:
            with workflow._lock(workflow._folder_lock(race_folder), race_folder):
                monkeypatch.setenv("RASER_SCHEDULER", "condor")
                workflow._note_submitted(race_folder, 0, ["first"], "800", "g")
                monkeypatch.setenv("RASER_SCHEDULER", "slurm")
        query_calls.append(1)
        return scheduler.LiveJobs(frozenset(), frozenset(), scheduler="slurm")

    monkeypatch.setattr(scheduler, "alive_jobs", switch_to_condor_same_id)
    verdict = status._on_cluster(race_folder, 0, "first", "g", {})
    assert verdict == "uncertain"
    assert rec_file.exists()
    assert json.loads(rec_file.read_text(encoding="utf-8"))["scheduler"] == "condor"
    assert len(query_calls) == 2

    # Automatic cluster resume stops immediately (1 call, not 4) on SubmissionStatusUnknownError exit 86.
    calls_seen: list[list[str]] = []

    def fake_resume_run(cmd, **kwargs):
        calls_seen.append(list(cmd))
        return SimpleNamespace(returncode=scheduler.SUBMISSION_STATUS_UNKNOWN_EXIT)

    monkeypatch.setattr(workflow.subprocess, "run", fake_resume_run)
    monkeypatch.setattr(workflow, "_PAUSE", 0)
    assert workflow._run_again(["-b", "signal", "dev"], str(tmp_path), 0, str(project)) is False
    assert len(calls_seen) == 1


def test_slurm_cli_exits_86_and_auto_resume_does_not_retry_unknown_receipt(
    tmp_path: Path, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import shutil
    import subprocess
    import sys

    from raser.lifecycle import workflow

    exp = project / "signal"
    exp.mkdir(parents=True)
    template = Path(__file__).parents[2] / "src" / "raser" / "templates" / "HPK-Si-PiN" / "signal" / "config.json"
    shutil.copyfile(template, exp / "config.json")

    fake_bin = tmp_path / "fake_bin"
    fake_bin.mkdir()
    trace = tmp_path / "sbatch_calls.log"
    fake_sbatch = fake_bin / "sbatch"
    fake_sbatch.write_text(
        f'#!/bin/bash\necho "$*" >> "{trace}"\nprintf "901;site\\n"\nexit 3\n',
        encoding="utf-8",
    )
    fake_sbatch.chmod(0o755)
    fake_squeue = fake_bin / "squeue"
    fake_squeue.write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
    fake_squeue.chmod(0o755)

    # Pre-seed a ready field node stub via sitecustomize so CLI reaches sbatch directly.
    stub_dir = tmp_path / "stub_py"
    stub_dir.mkdir()
    ready_node = tmp_path / "fake_field_node"
    ready_node.mkdir()
    (stub_dir / "sitecustomize.py").write_text(
        "from pathlib import Path\n"
        "from raser.stages import field\n"
        f"field.SHARED.ready = lambda options, files: Path({str(ready_node)!r})\n"
        "field.SHARED.snapshot_of = None\n",
        encoding="utf-8",
    )

    src_dir = str(Path(__file__).parents[2] / "src")
    monkeypatch.setenv("RASER_SCHEDULER", "slurm")
    monkeypatch.setenv("RASER_PROJECT_PATH", str(project))
    monkeypatch.setenv("PATH", f"{fake_bin}:/usr/bin:/bin")
    monkeypatch.setenv("PYTHONPATH", f"{stub_dir}:{src_dir}")
    monkeypatch.setattr(workflow, "_PAUSE", 0)

    # 1. Direct CLI exits with code 86 on unknown sbatch receipt.
    cli_res = subprocess.run(
        [sys.executable, "-m", "raser.cli.raser", "-b", "signal", "HPK-Si-PiN", "-s", "2", "--seed", "1"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert cli_res.returncode == scheduler.SUBMISSION_STATUS_UNKNOWN_EXIT
    assert "Cluster submission status unknown" in cli_res.stderr
    assert cli_res.stderr.count("check the cluster queue before retrying") == 1
    assert len(trace.read_text(encoding="utf-8").splitlines()) == 1

    # 2. Automatic cluster resume (_run_again) stops after 1 attempt (not 4).
    trace.unlink()
    ok = workflow._run_again(
        ["-b", "signal", "HPK-Si-PiN", "-s", "2", "--seed", "1"],
        str(tmp_path),
        0,
        str(project),
    )
    assert ok is False
    assert len(trace.read_text(encoding="utf-8").splitlines()) == 1


@pytest.mark.parametrize("mode", ["unknown_with_id", "missing_id"])
def test_slurm_unknown_receipt_blocks_sibling_upstream_resubmit_and_recovers(
    mode: str,
    tmp_path: Path,
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json
    import os
    import shlex
    import subprocess
    import sys

    from raser.lifecycle import status

    exp = project / "HPK-Si-PiN" / "signal"
    exp.mkdir(parents=True)
    template = (
        Path(__file__).parents[2]
        / "src"
        / "raser"
        / "templates"
        / "HPK-Si-PiN"
        / "signal"
        / "config.json"
    )
    cfg = json.loads(template.read_text(encoding="utf-8"))
    cfg["field"]["voltage"] = [100, 200]
    (exp / "config.json").write_text(json.dumps(cfg), encoding="utf-8")

    fake_bin = tmp_path / "fake_bin"
    fake_bin.mkdir()
    trace = tmp_path / "sbatch_calls.log"
    fake_sbatch = fake_bin / "sbatch"
    fake_sbatch.write_text(
        "#!/bin/bash\n"
        f'echo "$*" >> "{trace}"\n'
        f'n=$(wc -l < "{trace}" | tr -d " ")\n'
        'if [ "$n" = "2" ]; then\n'
        '  if [ "$UNKNOWN_MODE" = "missing_id" ]; then exit 0; fi\n'
        '  printf "902;site\\n"\n'
        "  exit 3\n"
        "fi\n"
        'printf "%s;site\\n" "$((900 + n))"\n',
        encoding="utf-8",
    )
    fake_sbatch.chmod(0o755)
    fake_squeue = fake_bin / "squeue"
    fake_squeue.write_text("#!/bin/bash\nprintf '903\\n904\\n905\\n'\n", encoding="utf-8")
    fake_squeue.chmod(0o755)

    stub_dir = tmp_path / "stub_py"
    stub_dir.mkdir()
    ready_node = tmp_path / "fake_field_node"
    ready_node.mkdir()
    (stub_dir / "sitecustomize.py").write_text(
        "from dataclasses import replace\n"
        "from pathlib import Path\n"
        "from raser.lifecycle import workflow\n"
        "from raser.stages import field\n"
        "from raser.supports import seeding\n"
        f"field.SHARED.ready = lambda options, files: Path({str(ready_node)!r})\n"
        "field.SHARED.snapshot_of = None\n"
        "field.SHARED.stamp = lambda options, files: 'a'\n"
        "field.SHARED.view_at_of = lambda *a: None\n"
        "seeding.seed_generators = lambda *a: None\n"
        "_old_of_run = workflow.of_run\n"
        "def _stub_of_run(*a, **kw):\n"
        "    wf = _old_of_run(*a, **kw)\n"
        "    return replace(wf, slices=tuple(replace(p, run=lambda opts: None) for p in wf.slices), analysis=None)\n"
        "workflow.of_run = _stub_of_run\n"
        "workflow._PAUSE = 0\n",
        encoding="utf-8",
    )

    src_dir = str(Path(__file__).parents[2] / "src")
    base_env = {
        **os.environ,
        "RASER_SCHEDULER": "slurm",
        "RASER_PROJECT_PATH": str(exp.parent),
        "PATH": f"{fake_bin}:/usr/bin:/bin",
        "PYTHONPATH": f"{stub_dir}:{src_dir}",
        "UNKNOWN_MODE": mode,
    }
    for key in list(base_env):
        if key.startswith(("SLURM_", "SBATCH_", "SQUEUE_")) or key == "RASER_CLUSTER_JOB":
            base_env.pop(key, None)

    def run_cli(words: list[str], *, on_cluster: bool = False) -> subprocess.CompletedProcess[str]:
        env = dict(base_env)
        if on_cluster:
            env["RASER_CLUSTER_JOB"] = "1"
        return subprocess.run(
            [sys.executable, "-m", "raser.cli.raser", *words],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )

    # 1. Initial submission submits shared upstream deposit as --array=0-1.
    init_res = run_cli(["-b", "current", str(exp), "-s", "2", "--seed", "1"])
    assert init_res.returncode == 0, init_res.stderr
    calls = trace.read_text(encoding="utf-8").splitlines()
    assert len(calls) == 1
    assert "--array=0-1" in calls[0]
    deposit_script = Path(calls[0].split()[-1])
    worker_tokens = shlex.split(deposit_script.read_text(encoding="utf-8").splitlines()[-1])
    gen = worker_tokens[worker_tokens.index("--generation") + 1]

    # 2. Upstream deposit index 0 completes: voltage_100 index 0 gets unknown receipt
    #    (exit 86, stops after 1 try, persists status="unknown" record); voltage_200 gets 903.
    res0 = run_cli([*worker_tokens[1:-1], "0"], on_cluster=True)
    assert res0.returncode == 0, res0.stderr
    assert res0.stdout.count("cluster submission status is unknown") == 1
    v100_batch = exp / "runs" / "voltage_100" / "seed_1" / "batch"
    v100_rec0 = v100_batch / f"field_0.{gen}.submitted"
    assert v100_rec0.is_file()
    saved0 = json.loads(v100_rec0.read_text(encoding="utf-8"))
    assert saved0["status"] == "unknown"
    assert saved0["job"] == ("902" if mode == "unknown_with_id" else None)
    assert saved0["scheduler"] == "slurm"
    assert "current" in saved0["slices"]

    # 3. Upstream deposit index 1 completes: voltage_100 MUST submit ONLY index 1 (NOT --array=0-1!).
    res1 = run_cli([*worker_tokens[1:-1], "1"], on_cluster=True)
    assert res1.returncode == 0, res1.stderr
    calls = trace.read_text(encoding="utf-8").splitlines()
    assert len(calls) == 5
    # Call #4 is voltage_100 after deposit 1; it must NOT contain --array=0-1 and must target index 1 only.
    assert "--array=" not in calls[3]
    v100_script1 = Path(calls[3].split()[-1])
    v100_cmd1 = shlex.split(v100_script1.read_text(encoding="utf-8").splitlines()[-1])
    assert v100_cmd1[-2:] == ["--job-index", "1"]
    assert v100_rec0.is_file()
    assert json.loads(v100_rec0.read_text(encoding="utf-8"))["status"] == "unknown"

    # 4. raser status reports uncertain for voltage_100 index 0 and preserves the unknown record.
    monkeypatch.setenv("RASER_SCHEDULER", "slurm")
    monkeypatch.setenv("RASER_PROJECT_PATH", str(exp.parent))
    monkeypatch.setenv("PATH", f"{fake_bin}:/usr/bin:/bin")
    verdict0 = status._on_cluster(v100_batch.parent, 0, "current", gen, {})
    assert verdict0 == "uncertain"
    assert v100_rec0.is_file()

    # 5. Same-generation login-node rerun skips index 0 and leaves unknown record intact.
    before_calls = len(trace.read_text(encoding="utf-8").splitlines())
    rerun_locked = run_cli(
        ["-b", "current", str(exp), "-s", "2", "--seed", "1", "--seed-folder", "seed_1", "--generation", gen],
        on_cluster=False,
    )
    assert rerun_locked.returncode == 0, rerun_locked.stderr
    assert "previous submission status is unknown" in rerun_locked.stdout
    assert v100_rec0.is_file()
    assert len(trace.read_text(encoding="utf-8").splitlines()) == before_calls

    # 6. Manual recovery: removing the unknown record lets same-gen rerun submit ONLY index 0.
    v100_rec0.unlink()
    rerun_recovered = run_cli(
        ["-b", "current", str(exp), "-s", "2", "--seed", "1", "--seed-folder", "seed_1", "--generation", gen],
        on_cluster=False,
    )
    assert rerun_recovered.returncode == 0, rerun_recovered.stderr
    calls_after = trace.read_text(encoding="utf-8").splitlines()
    assert len(calls_after) == before_calls + 1
    assert "--array=" not in calls_after[-1]
    rec_after = json.loads(v100_rec0.read_text(encoding="utf-8"))
    assert "status" not in rec_after
    assert rec_after["job"] == "906"


def test_slurm_corrupt_stderr_or_extra_stdout_line_preserves_valid_job_id(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raser.lifecycle import jobs

    monkeypatch.setenv("RASER_SCHEDULER", "slurm")
    cases = [
        (b"812;site\n", b"\xff\n", 3, "812"),
        (b"812;site\n", b"\xff\n", 0, "812"),
        (b"812;site\n\xff\n", b"", 3, "812"),
        (b"812\xff;site\n", b"", 3, None),
    ]
    for raw_out, raw_err, rc, expected_id in cases:
        monkeypatch.setattr(
            scheduler.subprocess,
            "run",
            lambda *a, _out=raw_out, _err=raw_err, _rc=rc, **k: SimpleNamespace(
                returncode=_rc, stdout=_out, stderr=_err
            ),
        )
        with pytest.raises(scheduler.SubmissionStatusUnknownError) as single_exc:
            jobs.run_indexed_jobs(
                ["signal"], [], 1, use_cluster=True, mem=1, destination="signal"
            )
        assert single_exc.value.partial_job_id == expected_id
        assert single_exc.value.job_ids == {0: expected_id}
        if expected_id is not None:
            assert expected_id in str(single_exc.value)

        with pytest.raises(scheduler.SubmissionStatusUnknownError) as batch_exc:
            jobs.run_indexed_jobs(
                ["signal"], [], 2, use_cluster=True, mem=1, destination="signal"
            )
        assert batch_exc.value.partial_job_id == expected_id
        expected_batch = (
            {0: f"{expected_id}_0", 1: f"{expected_id}_1"}
            if expected_id is not None
            else {0: None, 1: None}
        )
        assert batch_exc.value.job_ids == expected_batch


def test_slurm_write_ahead_intent_blocks_submit_on_io_error_and_survives_upgrade_failure(
    tmp_path: Path, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json
    import os

    from raser.lifecycle import workflow
    from raser.lifecycle.slices import Slice

    monkeypatch.setenv("RASER_SCHEDULER", "slurm")
    flow = workflow.Workflow(
        name="toy_wal",
        slices=(Slice("first", lambda options: None),),
        device=False,
    )
    gen = ".seed_1.20261231_060000_aaaaaa"

    # 1. Pre-submit I/O failure aborts BEFORE calling sbatch and leaves no .submitted / .part files.
    folder_pre = tmp_path / "pre_fail"
    (folder_pre / "batch").mkdir(parents=True)
    calls_pre: list[tuple[str, ...]] = []

    def fake_pre_run(cmd, **k):
        calls_pre.append(tuple(cmd))
        return SimpleNamespace(returncode=0, stdout=b"901\n", stderr=b"")

    monkeypatch.setattr(scheduler.subprocess, "run", fake_pre_run)
    real_replace = os.replace

    def fail_on_index_1(src, dst):
        if Path(dst).name.startswith("first_1.") and str(dst).endswith(".submitted"):
            raise OSError(28, "disk full")
        return real_replace(src, dst)

    monkeypatch.setattr(os, "replace", fail_on_index_1)
    with pytest.raises(OSError, match="disk full"):
        workflow._start(
            flow,
            {
                "jobs": 2,
                "batch": True,
                "mem": 1,
                "job_slices": "first",
                "_entry_command_prefix": ("toy_wal",),
                "_generation": gen,
                "_run_id": None,
            },
            folder_pre,
            [0, 1],
            alone=True,
        )
    assert calls_pre == []
    assert list((folder_pre / "batch").glob("*.submitted")) == []
    assert list((folder_pre / "batch").glob("*.part")) == []

    # 2. Post-submit upgrade I/O failure after sbatch reports 902 + exit 3:
    #    pre-written status="unknown" record stays intact on disk, blocking sibling resubmission.
    monkeypatch.setattr(os, "replace", real_replace)
    folder_upg = tmp_path / "upgrade_fail"
    (folder_upg / "batch").mkdir(parents=True)

    def fail_upgrade_with_902(src, dst):
        if str(dst).endswith(".submitted") and '"902"' in Path(src).read_text(encoding="utf-8"):
            raise OSError(5, "rename error")
        return real_replace(src, dst)

    monkeypatch.setattr(os, "replace", fail_upgrade_with_902)
    monkeypatch.setattr(
        scheduler.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(returncode=3, stdout=b"902;site\n", stderr=b""),
    )
    with pytest.raises(scheduler.SubmissionStatusUnknownError):
        workflow._start(
            flow,
            {
                "jobs": 1,
                "batch": True,
                "mem": 1,
                "job_slices": "first",
                "_entry_command_prefix": ("toy_wal",),
                "_generation": gen,
                "_run_id": None,
            },
            folder_upg,
            [0],
            alone=True,
        )
    rec_upg = folder_upg / "batch" / f"first_0.{gen}.submitted"
    assert rec_upg.is_file()
    assert json.loads(rec_upg.read_text(encoding="utf-8"))["status"] == "unknown"
    assert list((folder_upg / "batch").glob("*.part")) == []
    monkeypatch.setenv("RASER_CLUSTER_JOB", "1")
    assert workflow._not_submitted(folder_upg, [0, 1], ["first"], gen, True) == [1]
    monkeypatch.delenv("RASER_CLUSTER_JOB", raising=False)

    # 3. Fast-finishing job clears its pre-written record before sbatch returns:
    #    neither SubmissionStatusUnknownError nor normal success resurrects it.
    monkeypatch.setattr(os, "replace", real_replace)
    folder_fast = tmp_path / "fast_finish"
    (folder_fast / "batch").mkdir(parents=True)
    rec_fast = folder_fast / "batch" / f"first_0.{gen}.submitted"

    def sbatch_after_fast_finish(*a, **k):
        assert rec_fast.is_file()
        rec_fast.unlink()
        return SimpleNamespace(returncode=3, stdout=b"905;site\n", stderr=b"")

    monkeypatch.setattr(scheduler.subprocess, "run", sbatch_after_fast_finish)
    with pytest.raises(scheduler.SubmissionStatusUnknownError):
        workflow._start(
            flow,
            {
                "jobs": 1,
                "batch": True,
                "mem": 1,
                "job_slices": "first",
                "_entry_command_prefix": ("toy_wal",),
                "_generation": gen,
                "_run_id": None,
            },
            folder_fast,
            [0],
            alone=True,
        )
    assert not rec_fast.exists()

    # Normal success after fast finish also does not resurrect stale .submitted.
    def sbatch_ok_after_fast_finish(*a, **k):
        assert rec_fast.is_file()
        rec_fast.unlink()
        return SimpleNamespace(returncode=0, stdout=b"906;site\n", stderr=b"")

    monkeypatch.setattr(scheduler.subprocess, "run", sbatch_ok_after_fast_finish)
    workflow._start(
        flow,
        {
            "jobs": 1,
            "batch": True,
            "mem": 1,
            "job_slices": "first",
            "_entry_command_prefix": ("toy_wal",),
            "_generation": gen,
            "_run_id": None,
        },
        folder_fast,
        [0],
        alone=True,
    )
    assert not rec_fast.exists()


def test_slurm_transient_read_error_preserves_intent_and_interleaved_finish_cleans_record(
    tmp_path: Path,
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import json
    import os

    from raser.lifecycle import workflow
    from raser.lifecycle.slices import Slice

    monkeypatch.setenv("RASER_SCHEDULER", "slurm")
    flow = workflow.Workflow(
        name="toy_r6",
        slices=(Slice("first", lambda options: None),),
        device=False,
    )
    gen = ".seed_1.20261231_063000_bbbbbb"
    real_read_text = Path.read_text
    real_replace = os.replace

    # 1. Transient OSError/ValueError on first read during confirmed submission (single & 3-job array):
    #    callback fails cleanly, pre-written status="unknown" record stays on disk (never deleted!),
    #    other accepted indices are confirmed, and cluster resume does not resubmit index 0.
    for count in (1, 3):
        for err_kind in ("oserror", "valueerror"):
            folder = tmp_path / f"flaky_{err_kind}_{count}"
            (folder / "batch").mkdir(parents=True)
            rec0 = folder / "batch" / f"first_0.{gen}.submitted"
            reads = 0

            def flaky_read(self, *a, _target=rec0, _kind=err_kind, **k):
                nonlocal reads
                if self == _target:
                    reads += 1
                    if reads == 1:
                        if _kind == "valueerror":
                            raise ValueError("corrupt transient read")
                        raise OSError(5, "transient read I/O error")
                return real_read_text(self, *a, **k)

            monkeypatch.setattr(Path, "read_text", flaky_read)
            monkeypatch.setattr(
                scheduler.subprocess,
                "run",
                lambda *a, **k: SimpleNamespace(returncode=0, stdout=b"902;site\n", stderr=b""),
            )
            with pytest.raises(RuntimeError, match="failed to record indices"):
                workflow._start(
                    flow,
                    {
                        "jobs": count,
                        "batch": True,
                        "mem": 1,
                        "job_slices": "first",
                        "_entry_command_prefix": ("toy_r6",),
                        "_generation": gen,
                        "_run_id": None,
                    },
                    folder,
                    list(range(count)),
                    alone=True,
                )
            monkeypatch.setattr(Path, "read_text", real_read_text)
            assert rec0.is_file()
            saved0 = json.loads(rec0.read_text(encoding="utf-8"))
            assert saved0["status"] == "unknown"
            assert saved0["job"] is None
            assert "attempt" in saved0
            for idx in range(1, count):
                rec_i = folder / "batch" / f"first_{idx}.{gen}.submitted"
                saved_i = json.loads(rec_i.read_text(encoding="utf-8"))
                assert saved_i["job"] == f"902_{idx}"
                assert "status" not in saved_i
            monkeypatch.setenv("RASER_CLUSTER_JOB", "1")
            assert workflow._not_submitted(folder, list(range(count)), ["first"], gen, True) == []
            monkeypatch.delenv("RASER_CLUSTER_JOB", raising=False)

    # 2. Transient read error on partial-ID SubmissionStatusUnknownError logs stderr warning,
    #    retains pre-written unknown record for index 0, upgrades remaining indices, and keeps exit 86 exception.
    folder_part = tmp_path / "flaky_partial"
    (folder_part / "batch").mkdir(parents=True)
    rec0_p = folder_part / "batch" / f"first_0.{gen}.submitted"
    reads_p = 0

    def flaky_read_partial(self, *a, **k):
        nonlocal reads_p
        if self == rec0_p:
            reads_p += 1
            if reads_p == 1:
                raise OSError(5, "transient read error")
        return real_read_text(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", flaky_read_partial)
    monkeypatch.setattr(
        scheduler.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(returncode=3, stdout=b"903;site\n", stderr=b""),
    )
    capsys.readouterr()
    with pytest.raises(scheduler.SubmissionStatusUnknownError):
        workflow._start(
            flow,
            {
                "jobs": 2,
                "batch": True,
                "mem": 1,
                "job_slices": "first",
                "_entry_command_prefix": ("toy_r6",),
                "_generation": gen,
                "_run_id": None,
            },
            folder_part,
            [0, 1],
            alone=True,
        )
    monkeypatch.setattr(Path, "read_text", real_read_text)
    err_out = capsys.readouterr().err
    assert "failed to update unknown submission record with job ID 903_0" in err_out
    assert json.loads(rec0_p.read_text(encoding="utf-8"))["status"] == "unknown"
    assert json.loads((folder_part / "batch" / f"first_1.{gen}.submitted").read_text(encoding="utf-8"))["job"] == "903_1"

    # 3. Submitter replacement and finishing worker deletion serialize via _submitted_lock(folder, tag):
    #    even when a worker begins cleanup while the submitter is about to call os.replace(),
    #    the worker waits for _submitted_lock and unlinks the replaced record cleanly (both sliced & unsliced).
    import threading

    for rc in (0, 3):
        folder_win = tmp_path / f"record_lock_serialized_{rc}"
        (folder_win / "batch").mkdir(parents=True)
        rec_win = folder_win / "batch" / f"first_0.{gen}.submitted"
        worker_started = threading.Event()
        worker_done = threading.Event()

        def worker_cleanup(_folder=folder_win, _rec=rec_win):
            worker_started.set()
            with workflow._submitted_lock(_folder, gen):
                _rec.unlink(missing_ok=True)
            worker_done.set()

        worker_thread: list[threading.Thread] = []

        def launch_worker_inside_replace(src, dst, _rec=rec_win):
            if Path(dst) == _rec and '"904"' in real_read_text(Path(src), encoding="utf-8"):
                t = threading.Thread(target=worker_cleanup)
                worker_thread.append(t)
                t.start()
                assert worker_started.wait(timeout=5)
                # While we hold _submitted_lock, worker cannot finish unlinking yet.
                assert not worker_done.wait(timeout=0.05)
            return real_replace(src, dst)

        monkeypatch.setattr(os, "replace", launch_worker_inside_replace)
        monkeypatch.setattr(
            scheduler.subprocess,
            "run",
            lambda *a, _rc=rc, **k: SimpleNamespace(returncode=_rc, stdout=b"904;site\n", stderr=b""),
        )
        if rc == 3:
            with pytest.raises(scheduler.SubmissionStatusUnknownError):
                workflow._start(
                    flow,
                    {
                        "jobs": 1,
                        "batch": True,
                        "mem": 1,
                        "job_slices": "first",
                        "_entry_command_prefix": ("toy_r6",),
                        "_generation": gen,
                        "_run_id": None,
                    },
                    folder_win,
                    [0],
                    alone=True,
                )
        else:
            workflow._start(
                flow,
                {
                    "jobs": 1,
                    "batch": True,
                    "mem": 1,
                    "job_slices": "first",
                    "_entry_command_prefix": ("toy_r6",),
                    "_generation": gen,
                    "_run_id": None,
                },
                folder_win,
                [0],
                alone=True,
            )
        monkeypatch.setattr(os, "replace", real_replace)
        assert len(worker_thread) == 1
        worker_thread[0].join(timeout=5)
        assert worker_done.is_set()
        assert not rec_win.exists()


@pytest.mark.parametrize("mode", ["normal", "partial", "missing"])
def test_slurm_field_reused_run_id_with_old_done_mark_keeps_new_submission_record(
    mode: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json
    import os
    import shlex
    from dataclasses import replace

    from raser.cli.raser import main as cli_main
    from raser.stages import field

    work = tmp_path / f"field_{mode}"
    work.mkdir()
    monkeypatch.chdir(work)
    for key in list(os.environ):
        if key.startswith(("RASER_", "SLURM_", "SBATCH_", "SQUEUE_")):
            monkeypatch.delenv(key, raising=False)

    fake_bin = work / "bin"
    fake_bin.mkdir()
    trace = work / "sbatch.trace"
    fake_sbatch = fake_bin / "sbatch"
    fake_sbatch.write_text(
        "#!/bin/bash\n"
        f'echo "$*" >> "{trace}"\n'
        f'n=$(wc -l < "{trace}" | tr -d " ")\n'
        'if [ "$TEST_MODE" = "missing" ]; then exit 0; fi\n'
        'printf "%s;site\\n" "$((900 + n))"\n'
        'if [ "$TEST_MODE" = "partial" ]; then exit 3; fi\n'
        "exit 0\n",
        encoding="utf-8",
    )
    fake_sbatch.chmod(0o755)
    fake_squeue = fake_bin / "squeue"
    fake_squeue.write_text("#!/bin/bash\nprintf '901\\n902\\n903\\n'\n", encoding="utf-8")
    fake_squeue.chmod(0o755)

    ran: list[object] = []
    monkeypatch.setattr(
        field,
        "WORKFLOW",
        replace(field.WORKFLOW, job=lambda opts: ran.append(opts["voltage"])),
    )
    monkeypatch.setenv("PATH", f"{fake_bin}:/usr/bin:/bin")
    monkeypatch.setenv("RASER_SCHEDULER", "slurm")
    monkeypatch.setenv("TEST_MODE", "normal")

    def run_cli(argv: list[str]) -> int:
        try:
            return int(cli_main(argv))
        except SystemExit as exc:
            return exc.code if isinstance(exc.code, int) else 1

    args = ["field", "HPK-Si-PiN", "-bias", "100", "-iv"]
    # 1. Submit field job once and run the worker command so job_0.done exists.
    assert run_cli(["-b", *args]) == 0
    first_rec = next(work.rglob("*.submitted"))
    assert json.loads(first_rec.read_text(encoding="utf-8"))["job"] == "901"
    script = Path(trace.read_text(encoding="utf-8").splitlines()[-1].split()[-1])
    worker_cmd = shlex.split(script.read_text(encoding="utf-8").splitlines()[-1])
    monkeypatch.setenv("RASER_CLUSTER_JOB", "1")
    assert run_cli(worker_cmd[1:]) == 0
    assert len(ran) == 1
    assert not first_rec.exists()
    monkeypatch.delenv("RASER_CLUSTER_JOB", raising=False)

    done_mark = next(work.rglob("job_0.done"))
    run_file = done_mark.parent.parent / "run.json"
    rid = json.loads(run_file.read_text(encoding="utf-8"))["run_id"]
    monkeypatch.setenv("TEST_MODE", mode)

    # 2. Resubmit with identical inputs (same run_id, old job_0.done present):
    #    new submission record MUST be preserved on disk (never pruned by old job_0.done).
    rc2 = run_cli(["-b", *args])
    assert rc2 == (0 if mode == "normal" else scheduler.SUBMISSION_STATUS_UNKNOWN_EXIT)
    assert json.loads(run_file.read_text(encoding="utf-8"))["run_id"] == rid
    recs = list(done_mark.parent.glob("*.submitted"))
    assert len(recs) == 1
    saved = json.loads(recs[0].read_text(encoding="utf-8"))
    if mode == "normal":
        assert saved["job"] == "902" and "status" not in saved
    elif mode == "partial":
        assert saved["job"] == "902" and saved["status"] == "unknown"
    else:
        assert saved["job"] is None and saved["status"] == "unknown"
    assert len(trace.read_text(encoding="utf-8").splitlines()) == 2

    # 3. Third identical -b call MUST NOT submit a duplicate job (total sbatch calls stays 2).
    rc3 = run_cli(["-b", *args])
    assert rc3 == 0
    assert len(trace.read_text(encoding="utf-8").splitlines()) == 2
    assert len(list(done_mark.parent.glob("*.submitted"))) == 1


@pytest.mark.parametrize("backend", ["slurm", "condor"])
def test_concurrent_completion_before_filter_skips_finished_sliced_index(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    backend: str,
) -> None:
    """A sliced job finishing between planning and _not_submitted (writing its
    slice `.done` marks and unlinking `.submitted`) must not be resubmitted."""
    from raser.lifecycle import workflow
    from raser.lifecycle.slices import Slice
    from raser.supports import seeding

    for key in list(os.environ):
        if key.startswith(("RASER_", "SLURM_", "SQUEUE_", "SBATCH_")):
            monkeypatch.delenv(key, raising=False)

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    trace = tmp_path / "trace"
    if backend == "slurm":
        sbatch = fake_bin / "sbatch"
        sbatch.write_text(
            '#!/bin/bash\n'
            f'echo "$*" >> "{trace}"\n'
            f'n=$(wc -l < "{trace}" | tr -d " ")\n'
            'printf "%s;site\\n" "$((900 + n))"\n',
            encoding="utf-8",
        )
        sbatch.chmod(0o755)
        squeue = fake_bin / "squeue"
        squeue.write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
        squeue.chmod(0o755)
    else:
        condor_submit = fake_bin / "condor_submit"
        condor_submit.write_text(
            '#!/bin/bash\n'
            f'echo "$*" >> "{trace}"\n'
            f'n=$(wc -l < "{trace}" | tr -d " ")\n'
            'printf "1 job(s) submitted to cluster %s.\\n" "$((900 + n))"\n',
            encoding="utf-8",
        )
        condor_submit.chmod(0o755)
        condor_q = fake_bin / "condor_q"
        condor_q.write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
        condor_q.chmod(0o755)

    exp = tmp_path / "toy"
    exp.mkdir()
    (exp / "config.json").write_text(json.dumps({"workflow": "toy", "set": {}, "scan": {}}), encoding="utf-8")
    folder = exp / "runs" / "default" / "seed_1"
    flow = workflow.Workflow(
        name="toy",
        slices=(Slice("first", lambda opts: None), Slice("second", lambda opts: None)),
        device=False,
    )

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", f"{fake_bin}:/usr/bin:/bin")
    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path))
    monkeypatch.setenv("RASER_SCHEDULER", backend)
    monkeypatch.setattr(workflow, "_commit", lambda: "abc")
    monkeypatch.setattr(seeding, "seed_generators", lambda *a: None)

    cfg = {
        "jobs": 2,
        "batch": True,
        "mem": 1,
        "seed": 1,
        "dry_run": False,
        "_entry_command_prefix": ("toy",),
        "_argv": ["-b", "toy", "-s", "2", "--seed", "1"],
    }
    # Initial submit writes run.json, generation, and submitted records for indices 0 and 1.
    workflow.execute(flow, dict(cfg))
    gen = json.loads((folder / "run.json").read_text(encoding="utf-8"))["generation"]
    assert len(trace.read_text(encoding="utf-8").splitlines()) == 1

    # Remove index 1's submitted record so a same-generation resume plans left=[0, 1]
    # while job 0 finishes right before _not_submitted (writing both slice marks and
    # unlinking its own .submitted record).
    (folder / "batch" / f"first_1.{gen}.submitted").unlink()
    real_not_submitted = workflow._not_submitted
    injected = False

    def finish_job0_before_filter(f, left, names, tag, *a, **kw):
        nonlocal injected
        if not injected:
            injected = True
            workflow._run_job(
                flow,
                {"job_dir": str(f), "job_index": 0, "job_slices": "first,second", "generation": gen},
            )
            assert (f / "batch" / "first_0.done").is_file()
            assert (f / "batch" / "second_0.done").is_file()
            assert not (f / "batch" / f"first_0.{gen}.submitted").exists()
        return real_not_submitted(f, left, names, tag, *a, **kw)

    monkeypatch.setattr(workflow, "_not_submitted", finish_job0_before_filter)
    monkeypatch.setenv("RASER_CLUSTER_JOB", "1")
    capsys.readouterr()
    workflow.execute(flow, {**cfg, "seed_folder": "seed_1", "generation": gen})
    out = capsys.readouterr().out

    assert injected
    assert "jobs [0] are done already" in out
    calls = trace.read_text(encoding="utf-8").splitlines()
    assert len(calls) == 2
    if backend == "slurm":
        assert "--array=" not in calls[1]
        second_script = Path(calls[1].split()[-1])
        assert second_script.read_text(encoding="utf-8").splitlines()[-1].endswith("--job-index 1")
    else:
        sub_path = Path(calls[1].split()[-1])
        assert "queue job_index from" not in sub_path.read_text(encoding="utf-8")
        second_script = sub_path.with_suffix(".job")
        assert second_script.read_text(encoding="utf-8").splitlines()[-1].endswith("--job-index 1")
    assert not (folder / "batch" / f"first_0.{gen}.submitted").exists()
    assert (folder / "batch" / f"first_1.{gen}.submitted").is_file()

    # If the remaining job 1 also finishes right before _not_submitted, zero new jobs are submitted.
    (folder / "batch" / f"first_1.{gen}.submitted").unlink()
    injected2 = False

    def finish_job1_before_filter(f, left, names, tag, *a, **kw):
        nonlocal injected2
        if not injected2:
            injected2 = True
            workflow._run_job(
                flow,
                {"job_dir": str(f), "job_index": 1, "job_slices": "first,second", "generation": gen},
            )
        return real_not_submitted(f, left, names, tag, *a, **kw)

    monkeypatch.setattr(workflow, "_not_submitted", finish_job1_before_filter)
    workflow.execute(flow, {**cfg, "seed_folder": "seed_1", "generation": gen})
    assert injected2
    assert len(trace.read_text(encoding="utf-8").splitlines()) == 2


def test_unfinished_indices_guards_partial_stale_and_unsliced_modes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_unfinished_indices keeps partial/stale sliced marks and unsliced
    seeds=False runs, while skipping completed unsliced seeds=True runs; and
    unsliced workers write job_<i>.done before unlinking .submitted."""
    from raser.lifecycle import slices as slices_mod
    from raser.lifecycle import workflow
    from raser.lifecycle.slices import Slice
    from raser.supports import seeding

    for key in list(os.environ):
        if key.startswith(("RASER_", "SLURM_", "SQUEUE_", "SBATCH_")):
            monkeypatch.delenv(key, raising=False)

    # 1. Sliced workflow: partial completion & stale node ID must NOT be dropped.
    folder = tmp_path / "sliced" / "runs" / "default" / "seed_1"
    (folder / "batch").mkdir(parents=True)
    sliced_flow = workflow.Workflow(
        name="toy",
        slices=(Slice("first", lambda opts: None), Slice("second", lambda opts: None)),
        device=False,
    )
    record = {
        "seed": 1,
        "point": "default",
        "commit": "abc",
        "options": {},
        "files": {},
        "held_in": {"first": "default", "second": "default"},
        "slices": {
            "first": {"options": {}, "files": {}, "axes": {}},
            "second": {"options": {}, "files": {}, "axes": {}},
        },
    }
    planned0 = workflow.job_nodes(sliced_flow, record, 0)
    planned1 = workflow.job_nodes(sliced_flow, record, 1)
    # Job 0: both slices match planned nodes -> skipped.
    slices_mod.mark(folder, 0, "first").write_text(json.dumps({"node": planned0["first"][1]}), encoding="utf-8")
    slices_mod.mark(folder, 0, "second").write_text(json.dumps({"node": planned0["second"][1]}), encoding="utf-8")
    # Job 1: first matches, second has a stale node ID -> kept.
    slices_mod.mark(folder, 1, "first").write_text(json.dumps({"node": planned1["first"][1]}), encoding="utf-8")
    slices_mod.mark(folder, 1, "second").write_text(json.dumps({"node": "deadbeef"}), encoding="utf-8")
    # Job 2: only first slice done (partial completion) -> kept.
    slices_mod.mark(folder, 2, "first").write_text("{}", encoding="utf-8")
    assert workflow._unfinished_indices(sliced_flow, record, folder, [0, 1, 2], "first,second") == [1, 2]

    # 2. Unsliced seeds=False (e.g. raser field): existing job_0.done is NEVER skipped.
    field_folder = tmp_path / "field" / "runs" / "default"
    (field_folder / "batch").mkdir(parents=True)
    workflow._done(field_folder, 0).touch()
    seedless_flow = workflow.Workflow(name="fieldlike", job=lambda opts: None, device=False, seeds=False)
    assert workflow._unfinished_indices(seedless_flow, {}, field_folder, [0], "") == [0]

    # 3. Unsliced seeds=True: job_0.done skips index 0, AND worker creates job_0.done
    #    before unlinking its .submitted record (zero gap between unlink and done mark).
    seeded_exp = tmp_path / "seeded"
    seeded_folder = seeded_exp / "runs" / "default" / "seed_1"
    (seeded_folder / "batch").mkdir(parents=True)
    seeded_flow = workflow.Workflow(name="seeded", job=lambda opts: None, device=False, seeds=True)
    run_id = "run_seeded_1"
    run_rec = {
        "seed": 1,
        "point": "default",
        "axes": {},
        "commit": "abc",
        "options": {},
        "files": {},
        "jobs": 1,
        "run_id": run_id,
    }
    (seeded_folder / "run.json").write_text(json.dumps(run_rec), encoding="utf-8")
    workflow._record_path(seeded_folder, run_id=run_id).write_text(json.dumps(run_rec), encoding="utf-8")
    sub_rec = workflow._submitted(seeded_folder, 0, "job", run_id)
    sub_rec.write_text(json.dumps({"job": "901", "slices": ["job"], "run_id": run_id}), encoding="utf-8")

    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path))
    monkeypatch.setattr(seeding, "seed_generators", lambda *a: None)

    done_existed_at_unlink: list[bool] = []
    real_unlink = Path.unlink

    def check_done_before_unlink(self: Path, *a, **kw):
        if self == sub_rec:
            done_existed_at_unlink.append(workflow._done(seeded_folder, 0).exists())
        return real_unlink(self, *a, **kw)

    monkeypatch.setattr(Path, "unlink", check_done_before_unlink)
    workflow._run_job(seeded_flow, {"job_dir": str(seeded_folder), "job_index": 0, "run_id": run_id})
    assert done_existed_at_unlink == [True]
    assert not sub_rec.exists()
    assert workflow._done(seeded_folder, 0).is_file()
    assert workflow._unfinished_indices(seeded_flow, run_rec, seeded_folder, [0, 1], "") == [1]


@pytest.mark.parametrize("backend", ["slurm", "condor"])
@pytest.mark.parametrize("count", [1, 3])
def test_stdout_broken_pipe_after_acceptance_preserves_job_ids_and_records(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    backend: str,
    count: int,
) -> None:
    """BrokenPipeError while echoing scheduler stdout after exit 0 must not
    discard parsed job IDs, clear intent records, or cause duplicate submits."""
    from raser.lifecycle import workflow
    from raser.lifecycle.slices import Slice
    from raser.supports import seeding

    for key in list(os.environ):
        if key.startswith(("RASER_", "SLURM_", "SQUEUE_", "SBATCH_")):
            monkeypatch.delenv(key, raising=False)

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    trace = tmp_path / "trace"
    if backend == "slurm":
        exe = fake_bin / "sbatch"
        exe.write_text(f'#!/bin/bash\necho "$*" >> "{trace}"\nprintf "800;site\\n"\n', encoding="utf-8")
    else:
        exe = fake_bin / "condor_submit"
        exe.write_text(
            f'#!/bin/bash\necho "$*" >> "{trace}"\nprintf "1 job(s) submitted to cluster 800.\\n"\n',
            encoding="utf-8",
        )
    exe.chmod(0o755)

    exp = tmp_path / "toy"
    exp.mkdir()
    (exp / "config.json").write_text(json.dumps({"workflow": "toy", "set": {}, "scan": {}}), encoding="utf-8")
    folder = exp / "runs" / "default" / "seed_1"
    flow = workflow.Workflow(
        name="toy",
        slices=(Slice("first", lambda opts: None), Slice("second", lambda opts: None)),
        device=False,
    )

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", f"{fake_bin}:/usr/bin:/bin")
    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path))
    monkeypatch.setenv("RASER_SCHEDULER", backend)
    monkeypatch.setattr(workflow, "_commit", lambda: "abc")
    monkeypatch.setattr(seeding, "seed_generators", lambda *a: None)

    real_print = builtins.print
    fault_injected = False

    def broken_pipe_on_receipt(*args, **kwargs):
        nonlocal fault_injected
        if (
            not fault_injected
            and args
            and ("800;site" in str(args[0]) or "submitted to cluster 800" in str(args[0]))
        ):
            fault_injected = True
            raise BrokenPipeError(32, "simulated closed stdout")
        return real_print(*args, **kwargs)

    monkeypatch.setattr(builtins, "print", broken_pipe_on_receipt)

    cfg = {
        "jobs": count,
        "batch": True,
        "mem": 1,
        "seed": 1,
        "dry_run": False,
        "_entry_command_prefix": ("toy",),
        "_argv": ["-b", "toy", "-s", str(count), "--seed", "1"],
    }
    workflow.execute(flow, dict(cfg))

    assert fault_injected
    assert len(trace.read_text(encoding="utf-8").splitlines()) == 1
    records = sorted((folder / "batch").glob("*.submitted"))
    assert len(records) == count
    payloads = [json.loads(p.read_text(encoding="utf-8")) for p in records]
    assert all("status" not in item and "attempt" not in item for item in payloads)
    if count == 1:
        assert [item["job"] for item in payloads] == ["800"]
    elif backend == "slurm":
        assert [item["job"] for item in payloads] == [f"800_{i}" for i in range(count)]
    else:
        assert [item["job"] for item in payloads] == [f"800.{i}" for i in range(count)]

    # Same-generation cluster resume must see all confirmed records and submit 0 duplicates.
    gen = json.loads((folder / "run.json").read_text(encoding="utf-8"))["generation"]
    monkeypatch.setenv("RASER_CLUSTER_JOB", "1")
    workflow.execute(flow, {**cfg, "seed_folder": "seed_1", "generation": gen})
    assert len(trace.read_text(encoding="utf-8").splitlines()) == 1


def test_stdout_broken_pipe_preserves_sbatch_unknown_status_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When sbatch exits 0 without a parsable job ID and stdout echo raises
    BrokenPipeError, SubmissionStatusUnknownError and the pre-written unknown
    record must both be preserved."""
    from raser.lifecycle import workflow
    from raser.lifecycle.slices import Slice
    from raser.supports import seeding

    for key in list(os.environ):
        if key.startswith(("RASER_", "SLURM_", "SQUEUE_", "SBATCH_")):
            monkeypatch.delenv(key, raising=False)

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    sbatch = fake_bin / "sbatch"
    sbatch.write_text("#!/bin/bash\nprintf 'site notice without id\\n'\n", encoding="utf-8")
    sbatch.chmod(0o755)

    exp = tmp_path / "toy"
    exp.mkdir()
    (exp / "config.json").write_text(json.dumps({"workflow": "toy", "set": {}, "scan": {}}), encoding="utf-8")
    folder = exp / "runs" / "default" / "seed_1"
    flow = workflow.Workflow(name="toy", slices=(Slice("first", lambda opts: None),), device=False)

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", f"{fake_bin}:/usr/bin:/bin")
    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path))
    monkeypatch.setenv("RASER_SCHEDULER", "slurm")
    monkeypatch.setattr(workflow, "_commit", lambda: "abc")
    monkeypatch.setattr(seeding, "seed_generators", lambda *a: None)

    real_print = builtins.print
    fault_injected = False

    def broken_pipe_on_notice(*args, **kwargs):
        nonlocal fault_injected
        if not fault_injected and args and "site notice without id" in str(args[0]):
            fault_injected = True
            raise BrokenPipeError(32, "simulated closed stdout")
        return real_print(*args, **kwargs)

    monkeypatch.setattr(builtins, "print", broken_pipe_on_notice)

    cfg = {
        "jobs": 1,
        "batch": True,
        "mem": 1,
        "seed": 1,
        "dry_run": False,
        "_entry_command_prefix": ("toy",),
        "_argv": ["-b", "toy", "-s", "1", "--seed", "1"],
    }
    with pytest.raises(scheduler.SubmissionStatusUnknownError):
        workflow.execute(flow, cfg)
    assert fault_injected
    recs = list((folder / "batch").glob("*.submitted"))
    assert len(recs) == 1
    saved = json.loads(recs[0].read_text(encoding="utf-8"))
    assert saved["status"] == "unknown" and saved["job"] is None


@pytest.mark.parametrize("sliced", [True, False])
def test_login_node_job_finishing_during_alive_jobs_prints_done_not_failed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    sliced: bool,
) -> None:
    """When a job finishes while the login node is querying alive_jobs(),
    _run_points must report `are done already` and submit only remaining
    indices—never falsely printing `is no more on the cluster: it failed and
    is submitted again`."""
    from raser.lifecycle import workflow
    from raser.lifecycle.slices import Slice
    from raser.supports import seeding

    for key in list(os.environ):
        if key.startswith(("RASER_", "SLURM_", "SQUEUE_", "SBATCH_")):
            monkeypatch.delenv(key, raising=False)

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    trace = tmp_path / "trace"
    sbatch = fake_bin / "sbatch"
    sbatch.write_text(
        '#!/bin/bash\n'
        f'echo "$*" >> "{trace}"\n'
        f'n=$(wc -l < "{trace}" | tr -d " ")\n'
        'printf "%s;site\\n" "$((900 + n))"\n',
        encoding="utf-8",
    )
    sbatch.chmod(0o755)

    exp = tmp_path / "toy"
    exp.mkdir()
    (exp / "config.json").write_text(json.dumps({"workflow": "toy", "set": {}, "scan": {}}), encoding="utf-8")
    folder = exp / "runs" / "default" / "seed_1"
    if sliced:
        flow = workflow.Workflow(
            name="toy",
            slices=(Slice("first", lambda opts: None), Slice("second", lambda opts: None)),
            device=False,
        )
    else:
        flow = workflow.Workflow(name="toy", job=lambda opts: None, device=False, seeds=True)

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", f"{fake_bin}:/usr/bin:/bin")
    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path))
    monkeypatch.setenv("RASER_SCHEDULER", "slurm")
    monkeypatch.setattr(workflow, "_commit", lambda: "abc")
    monkeypatch.setattr(seeding, "seed_generators", lambda *a: None)

    cfg = {
        "jobs": 2,
        "batch": True,
        "mem": 1,
        "seed": 1,
        "dry_run": False,
        "_entry_command_prefix": ("toy",),
        "_argv": ["-b", "toy", "-s", "2", "--seed", "1"],
    }
    workflow.execute(flow, dict(cfg))
    run_rec = json.loads((folder / "run.json").read_text(encoding="utf-8"))
    gen = run_rec.get("generation")
    run_id = run_rec.get("run_id")
    tag = gen or run_id
    prefix = "first" if sliced else "job"
    assert len(trace.read_text(encoding="utf-8").splitlines()) == 1

    # Remove job 1's submitted record; job 0 still has its .submitted record when
    # _not_submitted eagerly reads it, then finishes DURING alive_jobs().
    (folder / "batch" / f"{prefix}_1.{tag}.submitted").unlink()

    def finish_job0_during_query() -> scheduler.LiveJobs:
        job_kw: dict[str, object] = {"job_dir": str(folder), "job_index": 0}
        if sliced:
            job_kw["job_slices"] = "first,second"
            job_kw["generation"] = gen
        else:
            job_kw["run_id"] = run_id
        workflow._run_job(flow, job_kw)
        return scheduler.LiveJobs(clusters=frozenset(), procs=frozenset(), scheduler="slurm")

    monkeypatch.setattr(scheduler, "alive_jobs", finish_job0_during_query)
    capsys.readouterr()
    resume_kw = {**cfg, "seed_folder": "seed_1"}
    if gen:
        resume_kw["generation"] = gen
    workflow.execute(flow, resume_kw)
    out = capsys.readouterr().out

    assert "is no more on the cluster: it failed and is submitted again" not in out
    assert "are submitted already" not in out
    assert "jobs [0] are done already" in out
    calls = trace.read_text(encoding="utf-8").splitlines()
    assert len(calls) == 2
    assert "--array=" not in calls[1]
    second_script = Path(calls[1].split()[-1])
    assert second_script.read_text(encoding="utf-8").splitlines()[-1].endswith("--job-index 1")
    assert not (folder / "batch" / f"{prefix}_0.{tag}.submitted").exists()
    assert (folder / "batch" / f"{prefix}_1.{tag}.submitted").is_file()

    # Control: if job 1 genuinely vanished from the cluster WITHOUT finishing,
    # login-node resume DOES print the failure notice and resubmits job 1.
    monkeypatch.setattr(
        scheduler,
        "alive_jobs",
        lambda: scheduler.LiveJobs(clusters=frozenset(), procs=frozenset(), scheduler="slurm"),
    )
    capsys.readouterr()
    workflow.execute(flow, resume_kw)
    out_failed = capsys.readouterr().out
    assert "is no more on the cluster: it failed and is submitted again" in out_failed
    assert "are done already" not in out_failed
    assert len(trace.read_text(encoding="utf-8").splitlines()) == 3

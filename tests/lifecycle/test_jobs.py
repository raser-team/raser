from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from raser.lifecycle import jobs
from raser.lifecycle import scheduler


def test_task_command_drops_the_listed_options_together_with_their_values() -> None:
    argv = [
        "signal",
        "Device A",
        "-s",
        "2",
        "--jobs=3",
        "--seed=4",
        "-b",
        "--dry-run",
        "-vol",
        "200",
    ]

    tail = jobs.command_tail(argv, ["signal"], {"-s", "--jobs"})

    assert tail == ["Device A", "--seed=4", "-vol", "200"]


@pytest.mark.parametrize("workers", [1, 4])
def test_child_priority_and_blas_environment(
    monkeypatch: pytest.MonkeyPatch, workers: int
) -> None:
    def run(command, *, env, **kwargs):
        assert env["RASER_WORKER_NICE"] == "10"
        assert env["RASER_LOCAL_WORKERS"] == str(2 * workers)
        assert env["OPENBLAS_NUM_THREADS"] == ("1" if workers > 1 else "8")
        assert "preexec_fn" not in kwargs

    monkeypatch.setenv("OPENBLAS_NUM_THREADS", "8")
    monkeypatch.setenv("RASER_LOCAL_WORKERS", "2")
    monkeypatch.setattr(jobs.subprocess, "run", run)
    jobs._run_local_job(("signal",), workers=workers)
    assert os.environ["OPENBLAS_NUM_THREADS"] == "8"


def test_each_task_runs_the_shared_command_with_its_own_index() -> None:
    plan = jobs.plan_indexed_jobs(
        ["signal"],
        ["Device A", "--seed=4"],
        3,
        use_cluster=False,
        mem=1,
        destination="signal",
    )

    assert plan.commands == (
        ("signal", "Device A", "--seed=4", "--job-index", "0"),
        ("signal", "Device A", "--seed=4", "--job-index", "1"),
        ("signal", "Device A", "--seed=4", "--job-index", "2"),
    )


def test_cluster_run_submits_every_task_once_with_the_requested_memory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    submitted: list[tuple] = []
    monkeypatch.setattr(
        scheduler,
        "main",
        lambda destination, command, level, is_test=False: submitted.append(
            (destination, command[-1], level, is_test)
        ),
    )

    jobs.run_indexed_jobs(
        ["signal"], ["HPK-Si-PiN"], 3, use_cluster=True, mem=2, destination="signal"
    )

    assert submitted == [
        ("signal", "0", 2, False),
        ("signal", "1", 2, False),
        ("signal", "2", 2, False),
    ]


def test_failed_cluster_submission_does_not_stop_the_remaining_tasks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def submit(destination, command, level, is_test=False):
        calls.append(command[-1])
        if command[-1] == "1":
            raise RuntimeError("scheduler rejected job")

    monkeypatch.setattr(scheduler, "main", submit)

    with pytest.raises(
        RuntimeError, match=r"accepted indices \[0, 2\]; failed indices \[1\]"
    ):
        jobs.run_indexed_jobs(
            ["signal"], ["HPK-Si-PiN"], 3, use_cluster=True, mem=1, destination="signal"
        )
    assert calls == ["0", "1", "2"]


def test_failed_local_task_does_not_stop_the_remaining_tasks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started: list[tuple[str, ...]] = []

    def run(command, **kwargs):
        started.append(tuple(command))
        if command[-1] == "1":
            raise subprocess.CalledProcessError(2, command)

    # Threads share the replaced subprocess.run; spawned processes would not.
    monkeypatch.setattr(jobs, "ProcessPoolExecutor", ThreadPoolExecutor)
    monkeypatch.setattr(jobs.subprocess, "run", run)

    with pytest.raises(RuntimeError, match=r"failed for indices \[1\]$"):
        jobs.run_indexed_jobs(
            ["signal"],
            ["HPK-Si-PiN"],
            3,
            use_cluster=False,
            mem=1,
            destination="signal",
        )

    worker = (sys.executable, "-m", "raser.cli.raser", "signal", "HPK-Si-PiN")
    assert sorted(started) == [(*worker, "--job-index", str(i)) for i in range(3)]


@pytest.mark.parametrize(("parent", "expected"), [(None, "3"), ("2", "6"), ("0", "3")])
def test_local_pool_passes_its_concurrency_in_the_child_environment(
    monkeypatch: pytest.MonkeyPatch, parent: str | None, expected: str
) -> None:
    key = "RASER_LOCAL_WORKERS"
    if parent is None:
        monkeypatch.delenv(key, raising=False)
    else:
        monkeypatch.setenv(key, parent)
    seen: list[tuple[str, str | None]] = []

    def run(command: list[str], *, env: Mapping[str, str] | None = None, **_kwargs) -> None:
        seen.append((command[-1], (os.environ if env is None else env).get(key)))

    for var in ("PYTHON_CPU_COUNT", "SLURM_CPUS_PER_TASK", "PBS_NP", "NSLOTS", "_CONDOR_JOB_AD"):
        monkeypatch.delenv(var, raising=False)
    # Keep the worker callable and subprocess boundary under test.
    monkeypatch.setattr(jobs, "ProcessPoolExecutor", ThreadPoolExecutor)
    monkeypatch.delattr(jobs.os, "sched_getaffinity", raising=False)
    monkeypatch.setattr(jobs.os, "cpu_count", lambda: 3)
    monkeypatch.setattr(jobs.subprocess, "run", run)

    jobs.run_indexed_jobs(
        ["signal"],
        ["HPK-Si-PiN"],
        4,
        use_cluster=False,
        mem=1,
        destination="signal",
    )

    assert sorted(seen) == [(str(i), expected) for i in range(4)]
    assert os.environ.get(key) == parent


def test_single_local_job_runs_directly_without_process_pool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started: list[list[str]] = []

    def forbid_pool(*args, **kwargs):
        raise AssertionError("ProcessPoolExecutor should not be created for one local job")

    def run(command, **kwargs):
        started.append(list(command))

    monkeypatch.setattr(jobs, "ProcessPoolExecutor", forbid_pool)
    monkeypatch.setattr(jobs.subprocess, "run", run)

    jobs.run_indexed_jobs(
        ["signal"], ["HPK-Si-PiN"], 1, use_cluster=False, mem=1, destination="signal"
    )
    assert started == [[sys.executable, "-m", "raser.cli.raser", "signal", "HPK-Si-PiN", "--job-index", "0"]]

    def fail(command, **kwargs):
        raise subprocess.CalledProcessError(2, command)

    monkeypatch.setattr(jobs.subprocess, "run", fail)
    with pytest.raises(RuntimeError, match=r"Local jobs failed for indices \[0\]"):
        jobs.run_indexed_jobs(
            ["signal"], ["HPK-Si-PiN"], 1, use_cluster=False, mem=1, destination="signal"
        )


def test_chosen_indices_run_alone_and_failures_name_the_task_index(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    submitted: list[str] = []
    started: list[str] = []

    def submit(destination, command, level, is_test=False):
        submitted.append(command[-1])
        if command[-1] == "3":
            raise RuntimeError("scheduler rejected job")

    def run(command, **kwargs):
        started.append(command[-1])
        if command[-1] == "3":
            raise subprocess.CalledProcessError(2, command)

    monkeypatch.setattr(scheduler, "main", submit)
    monkeypatch.setattr(jobs, "ProcessPoolExecutor", ThreadPoolExecutor)
    monkeypatch.setattr(jobs.subprocess, "run", run)

    def rerun(use_cluster: bool) -> None:
        jobs.run_indexed_jobs(
            ["signal"],
            ["HPK-Si-PiN"],
            2,
            use_cluster=use_cluster,
            mem=1,
            destination="signal",
            indices=[2, 3],
        )

    with pytest.raises(
        RuntimeError, match=r"accepted indices \[2\]; failed indices \[3\]"
    ):
        rerun(use_cluster=True)
    with pytest.raises(RuntimeError, match=r"failed for indices \[3\]$"):
        rerun(use_cluster=False)
    assert submitted == ["2", "3"]
    assert sorted(started) == ["2", "3"]


def test_a_local_job_with_a_log_prints_to_the_terminal_and_the_log_and_a_failure_names_both(
    tmp_path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(jobs, "ProcessPoolExecutor", ThreadPoolExecutor)

    with pytest.raises(RuntimeError) as failure:
        jobs.run_indexed_jobs(
            ["no-such-command"], [], 1, use_cluster=False, mem=1, destination="x", log_folder=tmp_path
        )

    log = tmp_path / "job_0.log"
    printed = capsys.readouterr().out
    assert "invalid choice: 'no-such-command'" in log.read_text()
    assert printed == log.read_text()
    assert f"job 0: {jobs.last_line(log)} ({log})" in str(failure.value)


def test_why_a_job_failed_is_its_last_exception_not_what_was_printed_after_it(tmp_path) -> None:
    log = tmp_path / "job_1.log"
    log.write_text("Traceback (most recent call last):\n  File x\nRuntimeError: injected\n[G4PPYY] : Imported all definitions.\n")
    assert jobs.last_line(log) == "RuntimeError: injected"
    (tmp_path / "plain.log").write_text("first\nlast\n\n")
    assert jobs.last_line(tmp_path / "plain.log") == "last"


def test_local_pool_caps_max_workers_by_slurm_affinity_condor_and_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """run_indexed_jobs must respect Slurm/batch CPU limits and process
    affinity without pulling in devsim or letting library thread limits
    override process concurrency."""
    batch_vars = ("PYTHON_CPU_COUNT", "SLURM_CPUS_PER_TASK", "PBS_NP", "NSLOTS", "_CONDOR_JOB_AD")

    def clear_env() -> None:
        for var in (*batch_vars, "RASER_LOCAL_WORKERS", "OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
            monkeypatch.delenv(var, raising=False)

    seen_workers: list[int] = []

    class RecordingPool(ThreadPoolExecutor):
        def __init__(self, max_workers: int | None = None) -> None:
            assert max_workers is not None
            seen_workers.append(max_workers)
            super().__init__(max_workers=1)

    monkeypatch.setattr(jobs, "ProcessPoolExecutor", RecordingPool)
    monkeypatch.setattr(jobs.subprocess, "run", lambda command, **kwargs: None)

    def run(count: int) -> int:
        seen_workers.clear()
        jobs.run_indexed_jobs(["signal"], ["HPK-Si-PiN"], count, use_cluster=False, mem=1, destination="signal")
        assert len(seen_workers) == 1
        return seen_workers[0]

    # 1. SLURM_CPUS_PER_TASK=4 on a simulated 64-core node with thread caps=1 -> 4 (not 40)
    clear_env()
    monkeypatch.setattr(jobs.os, "sched_getaffinity", lambda _: set(range(64)), raising=False)
    monkeypatch.setattr(jobs.os, "cpu_count", lambda: 64)
    monkeypatch.setenv("SLURM_CPUS_PER_TASK", "4")
    monkeypatch.setenv("OMP_NUM_THREADS", "1")
    monkeypatch.setenv("OPENBLAS_NUM_THREADS", "1")
    monkeypatch.setenv("MKL_NUM_THREADS", "1")
    assert run(40) == 4
    # Fewer jobs than allocation -> count
    assert run(2) == 2

    # 2. Tighter CPU affinity (2 cores) wins over larger SLURM_CPUS_PER_TASK=8
    monkeypatch.setattr(jobs.os, "sched_getaffinity", lambda _: {0, 1}, raising=False)
    monkeypatch.setenv("SLURM_CPUS_PER_TASK", "8")
    assert run(40) == 2

    # 3. HTCondor _CONDOR_JOB_AD caps concurrency on a 64-core node
    clear_env()
    monkeypatch.setattr(jobs.os, "sched_getaffinity", lambda _: set(range(64)), raising=False)
    ad = tmp_path / "job.ad"
    ad.write_text("RequestCpus = 3\n")
    monkeypatch.setenv("_CONDOR_JOB_AD", str(ad))
    assert run(40) == 3

    # 4. Plain non-Slurm host without sched_getaffinity falls back to os.cpu_count()
    clear_env()
    monkeypatch.delattr(jobs.os, "sched_getaffinity", raising=False)
    monkeypatch.setattr(jobs.os, "cpu_count", lambda: 10)
    assert run(40) == 10
    # And still respects SLURM_CPUS_PER_TASK on hosts without sched_getaffinity (e.g. macOS)
    monkeypatch.setenv("SLURM_CPUS_PER_TASK", "4")
    assert run(40) == 4

    # 5. Missing sched_getaffinity and os.cpu_count()=None falls back to 4 (still capped by batch)
    clear_env()
    monkeypatch.delattr(jobs.os, "sched_getaffinity", raising=False)
    monkeypatch.setattr(jobs.os, "cpu_count", lambda: None)
    assert run(40) == 4
    monkeypatch.setenv("SLURM_CPUS_PER_TASK", "2")
    assert run(40) == 2

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from raser.supports import process


@pytest.fixture
def resources(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        *process._BATCH_CPU_ENV_VARS,
        "_CONDOR_JOB_AD",
        process.LOCAL_WORKERS_ENV,
        "SLURM_MEM_PER_NODE",
        "SLURM_MEM_PER_CPU",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(
        os, "sched_getaffinity", lambda _: set(range(24)), raising=False
    )


@pytest.mark.usefixtures("resources")
def test_memory_takes_smallest_batch_host_and_cgroup_headroom(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    files: dict[str, str] = {}
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(process, "_read", lambda path: files.get(str(path), ""))
    assert process.available_memory_bytes() is None
    mib = 2**20
    monkeypatch.setenv("SLURM_MEM_PER_NODE", "8192")
    monkeypatch.setenv("SLURM_MEM_PER_CPU", "1024")
    monkeypatch.setenv("SLURM_CPUS_PER_TASK", "4")
    assert process.available_memory_bytes() == 4096 * mib
    monkeypatch.setenv("SLURM_MEM_PER_NODE", "3072")
    assert process.available_memory_bytes() == 3072 * mib
    files["/proc/meminfo"] = "MemTotal: 9000000 kB\nMemAvailable:  2097152 kB\n"
    assert process.available_memory_bytes() == 2048 * mib
    root = "/sys/fs/cgroup"
    files["/proc/self/cgroup"] = "0::/job/step"
    files[root + "/memory.max"] = "max"
    files[root + "/job/memory.max"] = str(4 * mib)
    files[root + "/job/memory.current"] = str(3 * mib)
    assert process.available_memory_bytes() == mib
    files[root + "/memory/memory.limit_in_bytes"] = "2000"
    files[root + "/memory/memory.usage_in_bytes"] = "1500"
    assert process.available_memory_bytes() == 500
    files[root + "/memory/memory.usage_in_bytes"] = "2001"
    assert process.available_memory_bytes() == 0


@pytest.mark.usefixtures("resources")
def test_cgroup_path_preserves_utf8_ancestor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    group = tmp_path / "sys/fs/cgroup/作业"
    group.mkdir(parents=True)
    (group / "memory.max").write_text("4096")
    (group / "memory.current").write_text("1024")
    membership = tmp_path / "proc/self/cgroup"
    membership.parent.mkdir(parents=True)
    membership.write_bytes(b"1:cpu:/other\xff\n" + "0::/作业/step".encode())

    def local_path(path: str) -> Path:
        if path in ("/proc/self/cgroup", "/sys/fs/cgroup"):
            return tmp_path / path.lstrip("/")
        return Path(path)

    monkeypatch.setattr(process, "Path", local_path)
    assert process._cgroup_memory() == [3072]


@pytest.mark.usefixtures("resources")
def test_darwin_memory_estimate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(
        os, "sysconf", {"SC_PAGE_SIZE": 4096, "SC_PHYS_PAGES": 1024}.__getitem__
    )
    assert process.available_memory_bytes() == 3 * 2**20


@pytest.mark.usefixtures("resources")
def test_budget_shares_allocation_and_memory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    budget = process.worker_budget
    assert [budget(n) for n in (-1, 0, 1, 2, 50)] == [0, 0, 1, 2, 24]
    assert budget(50, cap=3) == 3
    monkeypatch.setenv("SLURM_CPUS_PER_TASK", "18")
    monkeypatch.setenv("PBS_NP", "20")
    monkeypatch.setenv("NSLOTS", "21")
    assert budget(50) == 18
    ad = tmp_path / "job.ad"
    ad.write_text("RequestCpus = 16\n")
    monkeypatch.setenv("_CONDOR_JOB_AD", str(ad))
    assert budget(50) == 16
    monkeypatch.setenv("PYTHON_CPU_COUNT", "13")
    monkeypatch.setenv("RASER_LOCAL_WORKERS", "2")
    assert budget(50) == 6
    for available, expected in [(None, 6), (1000, 4), (0, 1)]:
        monkeypatch.setattr(process, "available_memory_bytes", lambda: available)
        assert budget(50, mem_per_worker_bytes=100) == expected
    monkeypatch.setenv("PYTHON_CPU_COUNT", "1")
    assert budget(50) == 1


def test_worker_environment_does_not_change_parent() -> None:
    base = {"RASER_LOCAL_WORKERS": "3", "OMP_NUM_THREADS": "8"}
    env = process.worker_env(2, base)
    assert env["RASER_LOCAL_WORKERS"] == "6"
    assert env["RASER_WORKER_NICE"] == "10"
    for key in (
        "OMP_NUM_THREADS",
        "OPENBLAS_NUM_THREADS",
        "MKL_NUM_THREADS",
        "NUMEXPR_NUM_THREADS",
        "VECLIB_MAXIMUM_THREADS",
    ):
        assert env[key] == "1"
    assert process.worker_env(1, base)["OMP_NUM_THREADS"] == "8"
    assert base == {"RASER_LOCAL_WORKERS": "3", "OMP_NUM_THREADS": "8"}


@pytest.mark.parametrize("workers", [0, -1])
def test_worker_environment_rejects_nonpositive_count(workers: int) -> None:
    with pytest.raises(ValueError, match="workers"):
        process.worker_env(workers)


def test_worker_lowers_only_its_own_priority_once(tmp_path: Path) -> None:
    before = os.nice(0)
    env = process.worker_env(2)
    env["PYTHONPATH"] = str(Path(process.__file__).resolve().parents[2])
    script = tmp_path / "worker.py"
    script.write_text(
        """import os, subprocess, sys
from raser.supports import process

print(os.nice(0), os.environ.get("RASER_WORKER_NICE"), flush=True)
if sys.argv[1] == "job":
    subprocess.run([sys.executable, __file__, "transport"], check=True)
elif sys.argv[1] == "transport":
    subprocess.run([sys.executable, __file__, "collimator"], env=process.worker_env(3), check=True)
"""
    )
    output = subprocess.check_output(
        [sys.executable, script, "job"], env=env, text=True
    )
    job, transport, collimator = output.splitlines()
    assert int(job.split()[0]) >= before + 10
    assert job == transport == collimator
    assert job.split()[1] == "applied"
    assert os.nice(0) == before


def test_invalid_priority_marker_is_discarded() -> None:
    env = dict(os.environ, RASER_WORKER_NICE="-10")
    env["PYTHONPATH"] = str(Path(process.__file__).resolve().parents[2])
    command = "import os; from raser.supports import process; print(os.nice(0), 'RASER_WORKER_NICE' in os.environ)"
    output = subprocess.check_output(
        [sys.executable, "-c", command], env=env, text=True
    )
    assert output.split() == [str(os.nice(0)), "False"]


def test_priority_adjustment_is_best_effort(monkeypatch: pytest.MonkeyPatch) -> None:
    def denied(increment: int) -> None:
        raise PermissionError

    monkeypatch.setattr(os, "nice", denied)
    process.lower_worker_priority()
    monkeypatch.delattr(os, "nice")
    process.lower_worker_priority()


@pytest.fixture(autouse=True)
def callbacks_of_the_test(monkeypatch: pytest.MonkeyPatch) -> None:
    """An empty list of callbacks: what the runtimes of other tests
    registered stays for the end of the session."""
    monkeypatch.setattr(process, "_callbacks", [])


def test_close_runs_every_callback_once_latest_first() -> None:
    ran: list[str] = []
    process.at_process_end(lambda: ran.append("first"))
    process.at_process_end(lambda: ran.append("second"))

    process.close()
    process.close()

    assert ran == ["second", "first"]


def test_a_callback_that_closes_runs_the_others_and_nothing_twice() -> None:
    ran: list[str] = []

    def closing() -> None:
        ran.append("second")
        process.close()
        ran.append("second is back")

    process.at_process_end(lambda: ran.append("first"))
    process.at_process_end(closing)

    process.close()

    assert ran == ["second", "first", "second is back"]


def test_a_callback_that_fails_is_not_run_again_and_the_earlier_ones_wait() -> None:
    ran: list[str] = []

    def interrupted() -> None:
        ran.append("second")
        raise KeyboardInterrupt

    process.at_process_end(lambda: ran.append("first"))
    process.at_process_end(interrupted)

    with pytest.raises(KeyboardInterrupt):
        process.close()
    assert ran == ["second"]

    process.close()
    assert ran == ["second", "first"]


def test_closes_of_several_threads_run_a_callback_once() -> None:
    ran: list[int] = []
    failed: list[BaseException] = []
    together = threading.Barrier(4)

    def slow() -> None:
        ran.append(threading.get_ident())
        time.sleep(0.05)  # the other threads close meanwhile

    def close() -> None:
        together.wait()
        try:
            process.close()
        except BaseException as error:
            failed.append(error)

    process.at_process_end(slow)
    threads = [threading.Thread(target=close) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(ran) == 1
    assert failed == []

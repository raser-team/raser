"""Process resources and cleanup for RASER."""

from __future__ import annotations

import os
import re
import stat
import sys
from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Callable

LOCAL_WORKERS_ENV = "RASER_LOCAL_WORKERS"
_WORKER_NICE_ENV = "RASER_WORKER_NICE"
_POSITIVE_INT = re.compile(r"[0-9]+")
_BATCH_CPU_ENV_VARS = (
    "PYTHON_CPU_COUNT",
    "SLURM_CPUS_PER_TASK",
    "PBS_NP",
    "NSLOTS",
)
_CONDOR_CPU_RE = re.compile(
    r"^\s*(?:CpusProvisioned|RequestCpus)\s*=\s*"
    r"([+]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)\s*$",
    re.IGNORECASE,
)
_MAX_JOB_AD_BYTES = 64 * 1024
_callbacks: list[Callable[[], None]] = []


def positive_env_int(text: str | None, *, cap: int) -> int | None:
    """Read a positive decimal integer, saturating at cap before conversion."""
    if not text:
        return None
    stripped = text.strip()
    if not _POSITIVE_INT.fullmatch(stripped):
        return None
    digits = stripped.lstrip("0")
    if not digits:
        return None
    if len(digits) > len(str(cap)):
        return cap
    return min(cap, int(digits))


def _condor_cpu_cap(text: str, cap: int) -> int | None:
    try:
        value = Decimal(text)
    except InvalidOperation:
        return None
    if not value.is_finite() or value <= 0:
        return None
    if value >= cap:
        return cap
    # A fractional positive CPU share still needs at least one worker/thread;
    # whole allocations below the cap truncate downward.
    return max(1, int(value))


def _read_regular_file_bounded(path: str, max_bytes: int) -> str | None:
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > max_bytes:
            return None
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, max_bytes - total + 1)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                return None
            chunks.append(chunk)
        return b"".join(chunks).decode("utf-8", errors="ignore")
    except OSError:
        return None
    finally:
        os.close(fd)


def _batch_cpu_limit(current_cap: int) -> int:
    """Limit the available CPU count by any batch environment or HTCondor hint."""
    caps = [current_cap]
    for var in _BATCH_CPU_ENV_VARS:
        cap = positive_env_int(os.environ.get(var), cap=current_cap)
        if cap is not None:
            caps.append(cap)
    known_min = min(caps)
    job_ad = os.environ.get("_CONDOR_JOB_AD")
    if job_ad and known_min > 1:
        content = _read_regular_file_bounded(job_ad, _MAX_JOB_AD_BYTES)
        if content is not None:
            for line in content.splitlines():
                match = _CONDOR_CPU_RE.match(line)
                if match:
                    cap = _condor_cpu_cap(match.group(1), known_min)
                    if cap is not None:
                        caps.append(cap)
    return min(caps)


def available_cpus(*, fallback: int = 1) -> int:
    """CPUs this process may use: the minimum of its CPU affinity (falling
    back to os.cpu_count() or `fallback`) and any positive batch CPU allocation
    hint (PYTHON_CPU_COUNT, SLURM_CPUS_PER_TASK, PBS_NP, NSLOTS, or
    _CONDOR_JOB_AD)."""
    cpus = 0
    if hasattr(os, "sched_getaffinity"):
        try:
            cpus = len(os.sched_getaffinity(0))
        except OSError:
            cpus = 0
    if cpus < 1:
        cpus = os.cpu_count() or fallback
    return _batch_cpu_limit(max(1, cpus))


def _read(path: Path) -> str:
    try:
        if path == Path("/proc/self/cgroup"):
            return path.read_text(encoding="utf-8", errors="ignore").strip()
        return path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        return ""


def _cgroup_memory() -> list[int]:
    """Include finite ancestor limits as well as a container's mounted root."""
    root = Path("/sys/fs/cgroup")
    groups = {
        (root, "memory.max", "memory.current"),
        (root / "memory", "memory.limit_in_bytes", "memory.usage_in_bytes"),
    }
    for line in _read(Path("/proc/self/cgroup")).splitlines():
        fields = line.split(":", 2)
        if len(fields) != 3 or ".." in Path(fields[2]).parts:
            continue
        _, controllers, path = fields
        if controllers == "":
            group, limit, usage = root, "memory.max", "memory.current"
        elif "memory" in controllers.split(","):
            group = root / "memory"
            limit, usage = "memory.limit_in_bytes", "memory.usage_in_bytes"
        else:
            continue
        for part in Path(path.lstrip("/")).parts:
            group /= part
            groups.add((group, limit, usage))
    bounds = []
    for group, limit, usage in groups:
        total, used = _read(group / limit), _read(group / usage)
        if total.isdecimal() and used.isdecimal() and int(total) < 2**60:
            bounds.append(max(0, int(total) - int(used)))
    return bounds


def available_memory_bytes() -> int | None:
    """Smallest known remaining host, cgroup or batch memory bound in bytes."""
    bounds = []
    node = positive_env_int(os.environ.get("SLURM_MEM_PER_NODE"), cap=sys.maxsize)
    cpu = positive_env_int(os.environ.get("SLURM_MEM_PER_CPU"), cap=sys.maxsize)
    if node:
        bounds.append(node * 2**20)
    if cpu:
        allocated = positive_env_int(
            os.environ.get("SLURM_CPUS_PER_TASK"), cap=sys.maxsize
        )
        bounds.append(cpu * (allocated or available_cpus()) * 2**20)
    if sys.platform == "linux":
        bounds.extend(_cgroup_memory())
        info = _read(Path("/proc/meminfo"))
        match = re.search(r"^MemAvailable:\s*(\d+)\s+kB$", info, re.MULTILINE)
        if match:
            bounds.append(int(match[1]) * 1024)
    elif sys.platform == "darwin":
        try:
            pages = os.sysconf("SC_PHYS_PAGES")
            size = os.sysconf("SC_PAGE_SIZE")
            if pages > 0 and size > 0:
                bounds.append(pages * size * 3 // 4)
        except (OSError, ValueError):
            pass
    return min(bounds, default=None)


def _inherited(env: Mapping[str, str]) -> int:
    return positive_env_int(env.get(LOCAL_WORKERS_ENV), cap=sys.maxsize) or 1


def worker_budget(
    tasks: int,
    *,
    mem_per_worker_bytes: int | None = None,
    cap: int | None = None,
    fallback_cpus: int = 1,
) -> int:
    """Share CPU and memory across outer jobs, keeping 20% memory in reserve."""
    if tasks <= 1:
        return max(0, tasks)
    inherited = _inherited(os.environ)
    budget = min(tasks, available_cpus(fallback=fallback_cpus) // inherited)
    if cap is not None:
        budget = min(budget, cap)
    if budget > 1 and mem_per_worker_bytes and mem_per_worker_bytes > 0:
        available = available_memory_bytes()
        if available is not None:
            budget = min(
                budget, available * 4 // (5 * inherited * mem_per_worker_bytes)
            )
    return max(1, budget)


def worker_env(
    workers: int, base_env: Mapping[str, str] | None = None
) -> dict[str, str]:
    """Build the child environment before it imports any numerical libraries."""
    if workers < 1:
        raise ValueError("workers must be at least 1")
    env = dict(os.environ if base_env is None else base_env)
    env[LOCAL_WORKERS_ENV] = str(_inherited(env) * workers)
    if env.get(_WORKER_NICE_ENV) != "applied":
        env[_WORKER_NICE_ENV] = "10"
    if workers > 1:
        for key in (
            "OMP_NUM_THREADS",
            "OPENBLAS_NUM_THREADS",
            "MKL_NUM_THREADS",
            "NUMEXPR_NUM_THREADS",
            "VECLIB_MAXIMUM_THREADS",
        ):
            env[key] = "1"
    return env


def lower_worker_priority(increment: int = 10) -> None:
    try:
        os.nice(increment)
    except (AttributeError, OSError):
        pass


# Descendants inherit both the nice value and the record of the first attempt.
if os.environ.get(_WORKER_NICE_ENV) == "10":
    lower_worker_priority()
    os.environ[_WORKER_NICE_ENV] = "applied"
elif os.environ.get(_WORKER_NICE_ENV) != "applied":
    os.environ.pop(_WORKER_NICE_ENV, None)


def at_process_end(callback: Callable[[], None]) -> None:
    if callback not in _callbacks:
        _callbacks.append(callback)


def close() -> None:
    """Run the registered callbacks, latest registration first. A callback
    is taken off the list before it runs, so each runs once however many
    calls of close(), nested or from other threads, are under way."""
    while True:
        try:
            callback = _callbacks.pop()
        except IndexError:
            return
        callback()

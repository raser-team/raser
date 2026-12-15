"""Process resources and cleanup for RASER."""

from __future__ import annotations

import os
import re
import stat
from decimal import Decimal, InvalidOperation
from typing import Callable

LOCAL_WORKERS_ENV = "RASER_LOCAL_WORKERS"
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

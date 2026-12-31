"""Cluster job planning, batch submission, and liveness querying."""

from __future__ import annotations

import getpass
import grp
import hashlib
import os
import re
import shlex
import shutil
import subprocess
from dataclasses import dataclass
from dataclasses import field
from dataclasses import replace
from pathlib import Path
from typing import Sequence

from raser.supports.paths import REPO_ROOT
from raser.supports.paths import calling_folder
from raser.supports.paths import project_path
from raser.supports.paths import project_root
from raser.supports.paths import resolved_component_path_env


# hep_sub copies the login environment to the worker, which has no display.
_WORKER_UNSET = (
    "DISPLAY",
    "XAUTHORITY",
    "XDG_RUNTIME_DIR",
    "APPTAINERENV_DISPLAY",
    "APPTAINERENV_XAUTHORITY",
    "SINGULARITYENV_DISPLAY",
    "SINGULARITYENV_XAUTHORITY",
)
_WORKER_BIND_VARIABLES = (
    "APPTAINER_BIND",
    "APPTAINER_BINDPATH",
    "SINGULARITY_BIND",
    "SINGULARITY_BINDPATH",
    "BINDPATH",
    "RASER_SIF_BIND",
    "RASER_SIF_EXTRA_BINDS",
)

# The most bytes of a job's name, with room for ".job", ".sub", ".out" and the
# ".<process>" condor and hep_sub add.
_NAME_BYTES = 200
_MEMORY_MB_PER_TIER = 8000
_QUERY_TIMEOUT_S = 120

_AUTO_DETECT_ORDER: tuple[tuple[str, str], ...] = (
    ("hep_sub", "hep_sub"),
    ("condor_submit", "condor"),
    ("sbatch", "slurm"),
)
_ALLOWED_CONDOR_FLAVOURS = frozenset(
    {
        "espresso",
        "microcentury",
        "longlunch",
        "workday",
        "tomorrow",
        "testmatch",
        "nextweek",
    }
)
# Guaranteed common walltime limits across IHEP site groups (seconds).
_HEP_SUB_WALLTIME_CAPS: tuple[tuple[str, int], ...] = (
    ("test", 300),
    ("short", 1800),
    ("mid", 360000),
    ("long", 2592000),
)
# Standard HTCondor JobFlavour upper bounds (seconds).
_CONDOR_FLAVOUR_WALLTIME_CAPS: tuple[tuple[str, int], ...] = (
    ("espresso", 1200),
    ("microcentury", 3600),
    ("longlunch", 7200),
    ("workday", 28800),
    ("tomorrow", 86400),
    ("testmatch", 259200),
    ("nextweek", 604800),
)

_POSITIVE_INT_RE = re.compile(r"^[1-9][0-9]*$")
_WALLTIME_UNIT_RE = re.compile(r"^([1-9][0-9]*)([smhdSMHD])$")
_WALLTIME_HMS_RE = re.compile(r"^([0-9]+):([0-5][0-9]):([0-5][0-9])$")
_WALLTIME_DHMS_RE = re.compile(r"^([0-9]+)-([0-1]?[0-9]|2[0-3]):([0-5][0-9]):([0-5][0-9])$")
_QUEUE_DIRECTIVE_RE = re.compile(r"^queue\b", re.IGNORECASE)
_GETENV_DIRECTIVE_RE = re.compile(r"^getenv\s*=", re.IGNORECASE)
_SLURM_JOB_ID_RE = re.compile(r"^([0-9]+)(?:;[^\s;]+)?$")
_SLURM_UNEXPANDED_ARRAY_RE = re.compile(r"^[0-9]+_\[")
_PROC_TOKEN_RE = re.compile(r"^[0-9]+\.[0-9]+$")
_SLURM_TASK_TOKEN_RE = re.compile(r"^[0-9]+_[0-9]+$")
_DIGITS_RE = re.compile(r"^[0-9]+$")
_WALLTIME_UNITS_S = {"s": 1, "m": 60, "h": 3600, "d": 86400}

# Native Slurm env vars that alter array membership, target cluster, or
# synchronous/quiet submission behavior without matching RASER's tracking.
_CONFLICTING_SLURM_ENV: tuple[str, ...] = (
    "SBATCH_ARRAY_INX",
    "SBATCH_CLUSTERS",
    "SBATCH_WAIT",
    "SBATCH_QUIET",
    "SBATCH_TEST_ONLY",
    "SLURM_CLUSTERS",
)
# Standard Slurm sbatch short options that consume a required argument.
_SLURM_SHORT_ARG_OPTS = frozenset("AbBcCdDeFGiJLmnNopqtwx")

# Dedicated CLI exit code when a cluster submission may have been accepted but
# its receipt was unusable; prevents automatic cluster resume from retrying.
SUBMISSION_STATUS_UNKNOWN_EXIT = 86


class SubmissionStatusUnknownError(RuntimeError):
    """Raised when a scheduler call may have accepted jobs but returned unusable output."""

    def __init__(
        self,
        message: str,
        *,
        partial_job_id: str | None = None,
        job_ids: dict[int, str | None] | None = None,
    ) -> None:
        super().__init__(message)
        self.partial_job_id = partial_job_id
        self.job_ids = dict(job_ids) if job_ids is not None else None


@dataclass(frozen=True)
class ClusterResources:
    cpus: int
    memory_mb: int
    walltime_s: int | None = None
    walltime_raw: str | None = None


@dataclass(frozen=True)
class ClusterJobPlan:
    job_file: Path
    worker_command: tuple[str, ...]
    submit_command: tuple[str, ...]
    submit_file: Path | None = None
    submit_description: str | None = None
    job_id: str | None = None  # what the scheduler named the job, once submitted

    def as_dict(self) -> dict:
        result: dict[str, object] = {
            "job_file": str(self.job_file),
            "worker_command": list(self.worker_command),
            "submit_command": list(self.submit_command),
        }
        if self.submit_file is not None:
            result["submit_file"] = str(self.submit_file)
        if self.submit_description is not None:
            result["submit_description"] = self.submit_description
        return result


@dataclass(frozen=True)
class ClusterBatchPlan:
    job_file: Path
    shared_worker_command: tuple[str, ...]
    indices: tuple[int, ...]
    index_mode: str
    submit_command: tuple[str, ...]
    submit_file: Path | None = None
    submit_description: str | None = None
    job_ids: dict[int, str | None] = field(default_factory=dict)

    def as_dict(self) -> dict:
        result: dict[str, object] = {
            "job_file": str(self.job_file),
            "shared_worker_command": list(self.shared_worker_command),
            "indices": list(self.indices),
            "index_mode": self.index_mode,
            "submit_command": list(self.submit_command),
        }
        if self.submit_file is not None:
            result["submit_file"] = str(self.submit_file)
        if self.submit_description is not None:
            result["submit_description"] = self.submit_description
        return result


@dataclass(frozen=True)
class LiveJobs:
    clusters: frozenset[str]
    procs: frozenset[str]
    scheduler: str | None = None

    def contains(self, job_id: str) -> bool:
        text = str(job_id)
        return (
            text in self.procs
            if ("." in text or "_" in text)
            else text in self.clusters
        )

    def status(
        self, job_id: str, *, recorded_scheduler: str | None = None
    ) -> bool | None:
        """Return True if alive, False if confirmed gone, or None if scheduler mismatched."""
        text = str(job_id)
        if self.scheduler is not None:
            if recorded_scheduler is not None and recorded_scheduler != self.scheduler:
                return None
            if "_" in text and self.scheduler != "slurm":
                return None
            if "." in text and self.scheduler == "slurm":
                return None
        return self.contains(text)


def job_dir(destination_subfolder):
    return project_path(destination_subfolder, "jobs")


def _tokens(command: str | Sequence[str]) -> tuple[str, ...]:
    return tuple(
        shlex.split(command) if isinstance(command, str) else map(str, command)
    )


def _clip_name(name: str) -> str:
    encoded = name.encode("utf-8")
    if len(encoded) <= _NAME_BYTES:
        return name
    # A folder allows 255 bytes in a name: the start of the command and a
    # digest of all of it, which keeps two long commands apart.
    digest = hashlib.sha256(encoded).hexdigest()[:16]
    prefix = encoded[: _NAME_BYTES - 17].decode("utf-8", errors="ignore")
    return f"{prefix}_{digest}"


def resolve_scheduler() -> str:
    """Resolve the active cluster scheduler backend from RASER_SCHEDULER."""
    raw = os.environ.get("RASER_SCHEDULER")
    scheduler = raw.strip() if raw is not None else ""
    if not scheduler:
        return "hep_sub"
    if scheduler in ("hep_sub", "condor", "slurm"):
        return scheduler
    if scheduler == "auto":
        for executable, backend in _AUTO_DETECT_ORDER:
            if shutil.which(executable) is not None:
                return backend
        programs = ", ".join(executable for executable, _ in _AUTO_DETECT_ORDER)
        raise ValueError(
            f"Cannot auto-detect a cluster scheduler: none of {programs} found in PATH; "
            "set RASER_SCHEDULER explicitly"
        )
    raise ValueError(f"Unknown scheduler: {scheduler}")


def _parse_walltime_seconds(raw: str) -> int:
    if match := _WALLTIME_UNIT_RE.fullmatch(raw):
        seconds = int(match.group(1)) * _WALLTIME_UNITS_S[match.group(2).lower()]
    elif match := _WALLTIME_HMS_RE.fullmatch(raw):
        seconds = (
            int(match.group(1)) * 3600
            + int(match.group(2)) * 60
            + int(match.group(3))
        )
    elif match := _WALLTIME_DHMS_RE.fullmatch(raw):
        seconds = (
            int(match.group(1)) * 86400
            + int(match.group(2)) * 3600
            + int(match.group(3)) * 60
            + int(match.group(4))
        )
    else:
        seconds = 0
    if seconds <= 0:
        raise ValueError(
            f"Invalid RASER_CLUSTER_WALLTIME: {raw!r}; "
            "expected duration like 30m, 2h, 1d, or HH:MM:SS"
        )
    return seconds


def cluster_resources(batch_level: int) -> ClusterResources:
    """Parse per-job CPU, memory, and walltime requests from batch_level and env."""
    if type(batch_level) is not int or batch_level <= 0:
        raise ValueError("Batch memory level must be positive")

    cpus_raw = os.environ.get("RASER_CLUSTER_CPUS", "").strip()
    if not cpus_raw:
        cpus = 1
    elif _POSITIVE_INT_RE.fullmatch(cpus_raw):
        cpus = int(cpus_raw)
    else:
        raise ValueError(
            f"Invalid RASER_CLUSTER_CPUS: {cpus_raw!r}; expected a positive integer"
        )

    mem_raw = os.environ.get("RASER_CLUSTER_MEMORY_MB", "").strip()
    if not mem_raw:
        memory_mb = _MEMORY_MB_PER_TIER * batch_level
    elif _POSITIVE_INT_RE.fullmatch(mem_raw):
        memory_mb = int(mem_raw)
    else:
        raise ValueError(
            f"Invalid RASER_CLUSTER_MEMORY_MB: {mem_raw!r}; "
            "expected a positive integer (MB)"
        )

    wt_raw = os.environ.get("RASER_CLUSTER_WALLTIME", "").strip()
    if not wt_raw:
        return ClusterResources(cpus=cpus, memory_mb=memory_mb)
    return ClusterResources(
        cpus=cpus,
        memory_mb=memory_mb,
        walltime_s=_parse_walltime_seconds(wt_raw),
        walltime_raw=wt_raw,
    )


def _map_walltime_tier(
    walltime_s: int,
    walltime_raw: str | None,
    caps: tuple[tuple[str, int], ...],
    exceed_label: str,
) -> str:
    for tier, limit_s in caps:
        if walltime_s <= limit_s:
            return tier
    display = walltime_raw if walltime_raw is not None else str(walltime_s)
    raise ValueError(f"RASER_CLUSTER_WALLTIME exceeds {exceed_label}: {display!r}")


def _condor_flavour(resources: ClusterResources) -> str | None:
    if "RASER_CONDOR_JOB_FLAVOUR" in os.environ:
        flavour = os.environ["RASER_CONDOR_JOB_FLAVOUR"].strip()
        if not flavour:
            return None
        if flavour not in _ALLOWED_CONDOR_FLAVOURS:
            raise ValueError(f"Unknown HTCondor job flavour: {flavour}")
        return flavour
    if resources.walltime_s is not None:
        return _map_walltime_tier(
            resources.walltime_s,
            resources.walltime_raw,
            _CONDOR_FLAVOUR_WALLTIME_CAPS,
            "HTCondor JobFlavour maximum (604800 s / 7 d)",
        )
    return "workday"


def _condor_extra_lines() -> tuple[tuple[str, ...], bool]:
    raw = os.environ.get("RASER_CONDOR_EXTRA", "")
    if not raw.strip():
        return (), False
    lines: list[str] = []
    sets_getenv = False
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if _QUEUE_DIRECTIVE_RE.match(stripped):
            raise ValueError("RASER_CONDOR_EXTRA must not contain a queue directive")
        if _GETENV_DIRECTIVE_RE.match(stripped):
            sets_getenv = True
        lines.append(stripped)
    return tuple(lines), sets_getenv


def _format_slurm_walltime(seconds: int) -> str:
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    if days:
        return f"{days}-{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def _format_slurm_array(indices: Sequence[int]) -> str:
    ordered = sorted(indices)
    ranges: list[str] = []
    start = end = ordered[0]
    for index in ordered[1:]:
        if index == end + 1:
            end = index
        else:
            ranges.append(f"{start}" if start == end else f"{start}-{end}")
            start = end = index
    ranges.append(f"{start}" if start == end else f"{start}-{end}")
    return ",".join(ranges)


def _slurm_option(env_name: str) -> str | None:
    val = os.environ.get(env_name, "").strip()
    if not val:
        return None
    if any(ch.isspace() for ch in val):
        raise ValueError(f"Invalid {env_name}: {val!r}; must not contain whitespace")
    return val


def _escape_slurm_filename(text: str) -> str:
    return text.replace("%", "%%")


def _check_slurm_env_conflicts() -> None:
    for var in _CONFLICTING_SLURM_ENV:
        if var in os.environ:
            raise ValueError(
                f"Unsupported Slurm environment variable {var} is set; "
                "unset it before submitting with RASER"
            )


def _slurm_extra_tokens() -> tuple[str, ...]:
    raw = os.environ.get("RASER_SLURM_EXTRA", "")
    if not raw.strip():
        return ()
    try:
        tokens = shlex.split(raw, comments=True)
    except ValueError as exc:
        raise ValueError(f"Invalid RASER_SLURM_EXTRA: {exc}") from exc

    for token in tokens:
        if token.startswith("--") and len(token) > 2:
            opt_name = token[2:].partition("=")[0]
            if len(opt_name) >= 2 and "array".startswith(opt_name):
                raise ValueError("RASER_SLURM_EXTRA must not contain --array/-a")
            if len(opt_name) >= 2 and "clusters".startswith(opt_name):
                raise ValueError("RASER_SLURM_EXTRA must not contain --clusters/-M")
            if len(opt_name) >= 2 and (
                "quiet".startswith(opt_name)
                or "test-only".startswith(opt_name)
                or "wait".startswith(opt_name)
                or "help".startswith(opt_name)
                or "usage".startswith(opt_name)
                or "json".startswith(opt_name)
                or (len(opt_name) >= 4 and "version".startswith(opt_name))
            ):
                raise ValueError(
                    "RASER_SLURM_EXTRA must not contain --quiet/-Q, --wait/-W, "
                    "--test-only, --help/-h, --usage, --version/-V, or --json"
                )
        elif token.startswith("-") and not token.startswith("--") and len(token) > 1:
            for ch in token[1:]:
                if ch == "a":
                    raise ValueError("RASER_SLURM_EXTRA must not contain --array/-a")
                if ch == "M":
                    raise ValueError("RASER_SLURM_EXTRA must not contain --clusters/-M")
                if ch in ("Q", "W", "h", "V"):
                    raise ValueError(
                        "RASER_SLURM_EXTRA must not contain --quiet/-Q, --wait/-W, "
                        "--test-only, --help/-h, --usage, --version/-V, or --json"
                    )
                if ch in _SLURM_SHORT_ARG_OPTS:
                    break
    return tuple(tokens)


def scheduler_env_snapshot() -> dict[str, str | None]:
    """Capture scheduler, resource, and emission-cache env vars for cluster resume.

    Returns explicit None for unset keys so callers restoring an external waiting
    command can clear inherited settings from a different job, while preserving
    explicit empty RASER_CONDOR_JOB_FLAVOUR="".
    """
    raw_sched = os.environ.get("RASER_SCHEDULER", "").strip()
    if raw_sched:
        try:
            sched_val: str | None = resolve_scheduler()
        except ValueError:
            sched_val = raw_sched
    else:
        sched_val = None

    cpus_raw = os.environ.get("RASER_CLUSTER_CPUS", "").strip()
    mem_raw = os.environ.get("RASER_CLUSTER_MEMORY_MB", "").strip()
    wt_raw = os.environ.get("RASER_CLUSTER_WALLTIME", "").strip()
    flavour_val = (
        os.environ["RASER_CONDOR_JOB_FLAVOUR"].strip()
        if "RASER_CONDOR_JOB_FLAVOUR" in os.environ
        else None
    )
    extra_raw = os.environ.get("RASER_CONDOR_EXTRA", "")
    extra_val = extra_raw if extra_raw.strip() else None
    slurm_partition = os.environ.get("RASER_SLURM_PARTITION", "").strip() or None
    slurm_account = os.environ.get("RASER_SLURM_ACCOUNT", "").strip() or None
    slurm_qos = os.environ.get("RASER_SLURM_QOS", "").strip() or None
    slurm_extra_raw = os.environ.get("RASER_SLURM_EXTRA", "")
    slurm_extra = slurm_extra_raw if slurm_extra_raw.strip() else None
    emission_cache = os.environ.get("RASER_EMISSION_CACHE", "").strip()
    emission_cache_abs = (
        str((calling_folder() / Path(emission_cache).expanduser()).absolute())
        if emission_cache
        else None
    )
    return {
        "RASER_SCHEDULER": sched_val,
        "RASER_CLUSTER_CPUS": cpus_raw or None,
        "RASER_CLUSTER_MEMORY_MB": mem_raw or None,
        "RASER_CLUSTER_WALLTIME": wt_raw or None,
        "RASER_CONDOR_JOB_FLAVOUR": flavour_val,
        "RASER_CONDOR_EXTRA": extra_val,
        "RASER_SLURM_PARTITION": slurm_partition,
        "RASER_SLURM_ACCOUNT": slurm_account,
        "RASER_SLURM_QOS": slurm_qos,
        "RASER_SLURM_EXTRA": slurm_extra,
        "RASER_EMISSION_CACHE": emission_cache_abs,
    }


def _worker_preamble_lines(route: str | None) -> list[str]:
    setup = f"env/setup_cvmfs.sh {shlex.quote(route)}" if route else "env/setup.sh"
    project = os.environ.get("RASER_PROJECT_PATH")
    components = resolved_component_path_env(os.environ.get("RASER_COMPONENT_PATH"))
    sched_env = scheduler_env_snapshot()
    resubmit_depth = os.environ.get("RASER_RESUBMIT_DEPTH", "").strip()
    sched_unsets = [key for key, value in sched_env.items() if value is None]
    if not resubmit_depth:
        sched_unsets.append("RASER_RESUBMIT_DEPTH")
    sched_exports = [
        f"export {key}={shlex.quote(value)}"
        for key, value in sched_env.items()
        if value is not None
    ]
    if resubmit_depth:
        sched_exports.append(f"export RASER_RESUBMIT_DEPTH={shlex.quote(resubmit_depth)}")
    return [
        "# Generated by raser for a cluster worker, which runs without X11.",
        'raser_x11_sources=(/tmp/.X11-unix /tmp/.X11-unix/ "$HOME/.Xauthority"',
        '    "${XDG_RUNTIME_DIR:-}"',
        '    "${XAUTHORITY:-}" "${APPTAINERENV_XAUTHORITY:-}" "${SINGULARITYENV_XAUTHORITY:-}")',
        "unset " + " ".join(_WORKER_UNSET),
        # A job on the cluster may start the command again when it is done (lifecycle).
        "export RASER_CLUSTER_JOB=1",
        # The folders the command was planned with: the host may run the job
        # later, from elsewhere, with none or relative values of them set.
        f"export RASER_CALL_PATH={shlex.quote(str(calling_folder().absolute()))}",
        *(
            [f"export RASER_PROJECT_PATH={shlex.quote(str(project_root().absolute()))}"]
            if project
            else []
        ),
        *(
            [f"export RASER_COMPONENT_PATH={shlex.quote(components)}"]
            if components
            else []
        ),
        *(["unset " + " ".join(sched_unsets)] if sched_unsets else []),
        *sched_exports,
        "for raser_bind_name in " + " ".join(_WORKER_BIND_VARIABLES) + "; do",
        '    [ -n "${!raser_bind_name}" ] || continue',
        '    IFS=, read -r -a raser_binds <<< "${!raser_bind_name}"',
        "    raser_filtered_binds=",
        '    for raser_bind in "${raser_binds[@]}"; do',
        '        for raser_x11_source in "${raser_x11_sources[@]}"; do',
        '            [ "${raser_bind%%:*}" = "$raser_x11_source" ] && continue 2',
        "        done",
        "        raser_filtered_binds=${raser_filtered_binds:+$raser_filtered_binds,}$raser_bind",
        "    done",
        '    export "$raser_bind_name=$raser_filtered_binds"',
        "done",
        # From a source tree the worker sets up its environment there before
        # returning to the submission folder; installed as a package it starts
        # in that folder directly, in the environment the scheduler hands on.
        *(
            [f"cd {shlex.quote(str(REPO_ROOT))} || exit 1", f". {setup} || exit $?"]
            if REPO_ROOT is not None
            else []
        ),
        f"cd {shlex.quote(os.getcwd())} || exit 1",
    ]


def worker_script(worker_command: Sequence[str], route: str | None) -> str:
    """Return a job script that activates the route again on the worker."""
    return "\n".join(
        [
            "#!/bin/bash",
            *_worker_preamble_lines(route),
            shlex.join(worker_command),
        ]
    )


def batch_worker_script(plan: ClusterBatchPlan, route: str | None) -> str:
    """Return a shared parameterized script that resolves the job index before setup."""
    if plan.index_mode == "direct":
        capture_lines = [
            "raser_job_index=${1:?missing job index}",
            '[[ "$raser_job_index" =~ ^[0-9]+$ ]] || { echo "invalid job index: $raser_job_index" >&2; exit 2; }',
            "set --",
        ]
    elif plan.index_mode == "proc_id":
        count = len(plan.indices)
        contiguous = (
            all(b - a == 1 for a, b in zip(plan.indices, plan.indices[1:]))
            and plan.indices[-1] <= (1 << 62)
        )
        capture_lines = [
            "raser_proc_id=${1:?missing ProcId}",
            f'[[ "$raser_proc_id" =~ ^[0-9]+$ ]] && [ "$raser_proc_id" -lt {count} ] '
            '|| { echo "invalid ProcId: $raser_proc_id" >&2; exit 2; }',
        ]
        if contiguous:
            capture_lines.append(
                f"raser_job_index=$(({plan.indices[0]} + 10#$raser_proc_id))"
            )
        else:
            joined = " ".join(str(index) for index in plan.indices)
            capture_lines.extend(
                [
                    f"raser_job_indices=({joined})",
                    "raser_job_index=${raser_job_indices[10#$raser_proc_id]}",
                ]
            )
        capture_lines.append("set --")
    elif plan.index_mode == "slurm_array":
        sorted_indices = sorted(plan.indices)
        contiguous = (
            all(b - a == 1 for a, b in zip(sorted_indices, sorted_indices[1:]))
            and sorted_indices[-1] <= (1 << 62)
        )
        if contiguous:
            membership_check = (
                f'[ "$raser_job_index" -ge {sorted_indices[0]} ] '
                f'&& [ "$raser_job_index" -le {sorted_indices[-1]} ] '
                '|| { echo "unexpected SLURM_ARRAY_TASK_ID: $raser_job_index" >&2; exit 2; }'
            )
        else:
            patterns = "|".join(str(index) for index in sorted_indices)
            membership_check = (
                f'case "$raser_job_index" in {patterns}) ;; '
                '*) echo "unexpected SLURM_ARRAY_TASK_ID: $raser_job_index" >&2; exit 2 ;; esac'
            )
        capture_lines = [
            "raser_job_index=${SLURM_ARRAY_TASK_ID:?missing SLURM_ARRAY_TASK_ID}",
            '[[ "$raser_job_index" =~ ^[0-9]+$ ]] '
            '|| { echo "invalid SLURM_ARRAY_TASK_ID: $raser_job_index" >&2; exit 2; }',
            membership_check,
            "set --",
        ]
    else:
        raise ValueError(f"Unknown batch index mode: {plan.index_mode!r}")

    return "\n".join(
        [
            "#!/bin/bash",
            *capture_lines,
            *_worker_preamble_lines(route),
            shlex.join(plan.shared_worker_command) + ' --job-index "$raser_job_index"',
        ]
    )


def _hep_sub_command(
    directory: Path,
    job_file: Path,
    resources: ClusterResources,
    *,
    group: str | None = None,
    batch_count: int | None = None,
) -> tuple[str, ...]:
    group_name = group or grp.getgrgid(os.stat(".").st_gid)[0]
    parts: list[str] = [
        "hep_sub",
        "-o",
        str(directory),
        "-e",
        str(directory),
        str(job_file),
        "-mem",
        str(resources.memory_mb),
        "-g",
        group_name,
    ]
    if resources.cpus > 1:
        parts.extend(["-cpu", str(resources.cpus)])
    if resources.walltime_s is not None:
        tier = _map_walltime_tier(
            resources.walltime_s,
            resources.walltime_raw,
            _HEP_SUB_WALLTIME_CAPS,
            "hep_sub maximum (2592000 s / 30 d)",
        )
        parts.extend(["-wt", tier])
    if batch_count is not None:
        parts.extend(["-n", str(batch_count), "-argu", "%{ProcId}"])
    return tuple(parts)


def _condor_submit_lines(
    *,
    directory: Path,
    job_file: Path,
    base_name: str,
    resources: ClusterResources,
    indices: tuple[int, ...] | None = None,
) -> str:
    flavour = _condor_flavour(resources)
    extra_lines, sets_getenv = _condor_extra_lines()
    abs_dir = directory.resolve()
    abs_job = job_file.resolve()
    lines = [f"executable = {abs_job}"]
    if indices is None:
        lines.extend(
            [
                f"output = {abs_dir / f'{base_name}.out'}",
                f"error = {abs_dir / f'{base_name}.err'}",
                f"log = {abs_dir / f'{base_name}.log'}",
            ]
        )
    else:
        lines.extend(
            [
                "arguments = $(job_index)",
                f"output = {abs_dir / f'{base_name}.job_$(job_index).$(ClusterId).out'}",
                f"error = {abs_dir / f'{base_name}.job_$(job_index).$(ClusterId).err'}",
                f"log = {abs_dir / f'{base_name}.$(ClusterId).log'}",
            ]
        )
    lines.extend(
        [
            f"request_cpus = {resources.cpus}",
            f"request_memory = {resources.memory_mb}",
        ]
    )
    if not sets_getenv:
        lines.append("getenv = True")
    if flavour is not None:
        lines.append(f'+JobFlavour = "{flavour}"')
    lines.extend(extra_lines)
    if indices is None:
        lines.append("queue")
    else:
        lines.append("queue job_index from (")
        lines.extend(str(index) for index in indices)
        lines.append(")")
    return "\n".join(lines)


def _sbatch_command(
    *,
    directory: Path,
    job_file: Path,
    base_name: str,
    resources: ClusterResources,
    indices: tuple[int, ...] | None = None,
) -> tuple[str, ...]:
    _check_slurm_env_conflicts()
    partition = _slurm_option("RASER_SLURM_PARTITION")
    account = _slurm_option("RASER_SLURM_ACCOUNT")
    qos = _slurm_option("RASER_SLURM_QOS")
    extra = _slurm_extra_tokens()
    abs_dir = directory.resolve()
    abs_job = job_file.resolve()
    escaped_dir = _escape_slurm_filename(str(abs_dir))
    escaped_base = _escape_slurm_filename(base_name)
    if indices is None:
        out_spec = f"{escaped_dir}/{escaped_base}.%j.out"
        err_spec = f"{escaped_dir}/{escaped_base}.%j.err"
    else:
        out_spec = f"{escaped_dir}/{escaped_base}.job_%a.%A.out"
        err_spec = f"{escaped_dir}/{escaped_base}.job_%a.%A.err"
    parts: list[str] = [
        "sbatch",
        "--parsable",
        f"--job-name={base_name}",
        f"--output={out_spec}",
        f"--error={err_spec}",
        f"--cpus-per-task={resources.cpus}",
        f"--mem={resources.memory_mb}M",
    ]
    if resources.walltime_s is not None:
        parts.append(f"--time={_format_slurm_walltime(resources.walltime_s)}")
    if partition is not None:
        parts.append(f"--partition={partition}")
    if account is not None:
        parts.append(f"--account={account}")
    if qos is not None:
        parts.append(f"--qos={qos}")
    if indices is not None:
        parts.append(f"--array={_format_slurm_array(indices)}")
    parts.extend(extra)
    parts.append(str(abs_job))
    return tuple(parts)


def plan_job(destination_subfolder, command, batch_level, *, group=None) -> ClusterJobPlan:
    resources = cluster_resources(batch_level)
    command_tokens = _tokens(command)
    if not command_tokens:
        raise ValueError("Batch worker command must contain tokens")
    scheduler = resolve_scheduler()
    directory = job_dir(destination_subfolder)
    command_name = _clip_name("_".join(command_tokens).replace("/", "_"))
    job_file = directory / f"{command_name}.job"
    worker = ("raser", *command_tokens)
    if scheduler == "hep_sub":
        submit = _hep_sub_command(directory, job_file, resources, group=group)
        return ClusterJobPlan(job_file, worker, submit)
    if scheduler == "slurm":
        submit = _sbatch_command(
            directory=directory,
            job_file=job_file,
            base_name=command_name,
            resources=resources,
        )
        return ClusterJobPlan(job_file, worker, submit)

    submit_file = directory / f"{command_name}.sub"
    submit_description = _condor_submit_lines(
        directory=directory,
        job_file=job_file,
        base_name=command_name,
        resources=resources,
    )
    submit = ("condor_submit", str(submit_file))
    return ClusterJobPlan(
        job_file,
        worker,
        submit,
        submit_file,
        submit_description,
    )


def plan_batch(
    destination_subfolder,
    shared_command,
    indices: Sequence[int],
    batch_level: int,
    *,
    group=None,
) -> ClusterBatchPlan:
    resources = cluster_resources(batch_level)
    shared_tokens = _tokens(shared_command)
    if not shared_tokens:
        raise ValueError("Batch worker command must contain tokens")
    if any(
        token == "--job-index" or token.startswith("--job-index=")
        for token in shared_tokens
    ):
        raise ValueError("Batch shared command must not contain --job-index")
    ordered = tuple(indices)
    if (
        not ordered
        or any(type(index) is not int or index < 0 for index in ordered)
        or len(set(ordered)) != len(ordered)
    ):
        raise ValueError("Batch job indices must be unique non-negative integers")

    scheduler = resolve_scheduler()
    directory = job_dir(destination_subfolder)
    base = "_".join(shared_tokens).replace("/", "_")
    idx_digest = hashlib.sha256(
        ",".join(str(index) for index in ordered).encode("utf-8")
    ).hexdigest()[:12]
    batch_name = _clip_name(f"{base}_batch_{idx_digest}")
    job_file = directory / f"{batch_name}.job"
    shared_worker = ("raser", *shared_tokens)
    if scheduler == "hep_sub":
        submit = _hep_sub_command(
            directory,
            job_file,
            resources,
            group=group,
            batch_count=len(ordered),
        )
        return ClusterBatchPlan(
            job_file=job_file,
            shared_worker_command=shared_worker,
            indices=ordered,
            index_mode="proc_id",
            submit_command=submit,
        )
    if scheduler == "slurm":
        submit = _sbatch_command(
            directory=directory,
            job_file=job_file,
            base_name=batch_name,
            resources=resources,
            indices=ordered,
        )
        return ClusterBatchPlan(
            job_file=job_file,
            shared_worker_command=shared_worker,
            indices=ordered,
            index_mode="slurm_array",
            submit_command=submit,
        )

    submit_file = directory / f"{batch_name}.sub"
    submit_description = _condor_submit_lines(
        directory=directory,
        job_file=job_file,
        base_name=batch_name,
        resources=resources,
        indices=ordered,
    )
    submit = ("condor_submit", str(submit_file))
    return ClusterBatchPlan(
        job_file=job_file,
        shared_worker_command=shared_worker,
        indices=ordered,
        index_mode="direct",
        submit_command=submit,
        submit_file=submit_file,
        submit_description=submit_description,
    )


def _preview_plan(
    job_file: Path,
    script: str,
    submit_command: tuple[str, ...],
    submit_file: Path | None,
    submit_description: str | None,
) -> None:
    print(f"# {job_file}")
    print(script)
    if submit_file is not None and submit_description is not None:
        print(f"# {submit_file}")
        print(submit_description)
    print(shlex.join(submit_command))


def main(destination_subfolder, command, batch_level, is_test=False) -> ClusterJobPlan:
    plan = plan_job(destination_subfolder, command, batch_level)
    script = worker_script(
        plan.worker_command, os.environ.get("RASER_ENV_ROUTE") or None
    )
    if is_test:
        _preview_plan(
            plan.job_file,
            script,
            plan.submit_command,
            plan.submit_file,
            plan.submit_description,
        )
        return plan
    gen_job(plan.job_file, script)
    if plan.submit_file is not None and plan.submit_description is not None:
        plan.submit_file.parent.mkdir(parents=True, exist_ok=True)
        plan.submit_file.write_text(plan.submit_description + "\n", encoding="utf-8")
    return replace(plan, job_id=submit_job(plan))


def main_batch(
    destination_subfolder,
    shared_command,
    indices: Sequence[int],
    batch_level: int,
    is_test: bool = False,
) -> ClusterBatchPlan:
    plan = plan_batch(destination_subfolder, shared_command, indices, batch_level)
    script = batch_worker_script(plan, os.environ.get("RASER_ENV_ROUTE") or None)
    if is_test:
        _preview_plan(
            plan.job_file,
            script,
            plan.submit_command,
            plan.submit_file,
            plan.submit_description,
        )
        return plan
    gen_job(plan.job_file, script)
    if plan.submit_file is not None and plan.submit_description is not None:
        plan.submit_file.parent.mkdir(parents=True, exist_ok=True)
        plan.submit_file.write_text(plan.submit_description + "\n", encoding="utf-8")
    return replace(plan, job_ids=submit_batch(plan))


def gen_job(jobfile_name, run_code):
    path = Path(jobfile_name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(str(run_code) + "\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def _parse_sbatch_job_id(stdout: str) -> str | None:
    job_id: str | None = None
    for line in stdout.splitlines():
        match = _SLURM_JOB_ID_RE.fullmatch(line.strip())
        if match:
            job_id = match.group(1)
    return job_id


def _parse_sbatch_job_id_bytes(stdout: bytes) -> str | None:
    """Extract the last standalone valid sbatch JobId line from raw stdout bytes,
    skipping lines that cannot be decoded strictly as UTF-8."""
    job_id: str | None = None
    for raw_line in stdout.splitlines():
        try:
            text = raw_line.decode("utf-8")
        except UnicodeDecodeError:
            continue
        match = _SLURM_JOB_ID_RE.fullmatch(text.strip())
        if match:
            job_id = match.group(1)
    return job_id


def _submit_cluster_command(submit_command: tuple[str, ...]) -> str | None:
    is_sbatch = bool(submit_command and submit_command[0] == "sbatch")
    if is_sbatch:
        _check_slurm_env_conflicts()
    queue = os.environ.get("RASER_SUBMIT_QUEUE")
    if queue:
        if any("\n" in token or "\r" in token for token in submit_command):
            raise ValueError(
                "Cluster submit command arguments must not contain newlines "
                "when RASER_SUBMIT_QUEUE is set"
            )
        # The SIF has no scheduler client; raser() on the host submits the queue.
        queue_path = calling_folder() / Path(queue).expanduser()
        queue_path.parent.mkdir(parents=True, exist_ok=True)
        with open(queue_path, "a", encoding="utf-8") as stream:
            stream.write(shlex.join(submit_command) + "\n")
        return None
    try:
        result = subprocess.run(
            submit_command,
            shell=False,
            check=False,
            capture_output=True,
        )
    except subprocess.CalledProcessError as exc:
        if is_sbatch:
            if isinstance(exc.stdout, str):
                partial_id = _parse_sbatch_job_id(exc.stdout)
            elif isinstance(exc.stdout, bytes):
                partial_id = _parse_sbatch_job_id_bytes(exc.stdout)
            else:
                partial_id = None
            if partial_id is not None:
                raise SubmissionStatusUnknownError(
                    f"sbatch exited with status {exc.returncode} after reporting "
                    f"job ID {partial_id}",
                    partial_job_id=partial_id,
                ) from exc
        raise
    except UnicodeDecodeError as exc:
        raise SubmissionStatusUnknownError(
            "scheduler output could not be decoded"
        ) from exc
    except ValueError as exc:
        raise RuntimeError(f"Cluster submission failed: {exc}") from exc

    raw_out = getattr(result, "stdout", b"")
    raw_err = getattr(result, "stderr", b"")
    returncode = getattr(result, "returncode", 0)
    decode_err: UnicodeDecodeError | None = None
    stdout_text: str | None
    stderr_text: str | None
    if raw_out is None:
        stdout_text = ""
    elif isinstance(raw_out, bytes):
        try:
            stdout_text = raw_out.decode("utf-8")
        except UnicodeDecodeError as exc:
            stdout_text = None
            decode_err = exc
    else:
        stdout_text = str(raw_out)
    if raw_err is None:
        stderr_text = ""
    elif isinstance(raw_err, bytes):
        try:
            stderr_text = raw_err.decode("utf-8")
        except UnicodeDecodeError as exc:
            stderr_text = None
            if decode_err is None:
                decode_err = exc
    else:
        stderr_text = str(raw_err)

    if decode_err is not None:
        partial_id = None
        if is_sbatch:
            if stdout_text is not None:
                partial_id = _parse_sbatch_job_id(stdout_text)
            elif isinstance(raw_out, bytes):
                partial_id = _parse_sbatch_job_id_bytes(raw_out)
        if partial_id is not None:
            raise SubmissionStatusUnknownError(
                f"scheduler output could not be decoded after reporting job ID {partial_id}",
                partial_job_id=partial_id,
            ) from decode_err
        raise SubmissionStatusUnknownError(
            "scheduler output could not be decoded"
        ) from decode_err

    assert stdout_text is not None and stderr_text is not None
    if returncode != 0:
        err = subprocess.CalledProcessError(
            returncode, submit_command, output=stdout_text, stderr=stderr_text
        )
        if is_sbatch:
            partial_id = _parse_sbatch_job_id(stdout_text)
            if partial_id is not None:
                raise SubmissionStatusUnknownError(
                    f"sbatch exited with status {returncode} after reporting "
                    f"job ID {partial_id}",
                    partial_job_id=partial_id,
                ) from err
        raise err

    job_id: str | None
    if is_sbatch:
        job_id = _parse_sbatch_job_id(stdout_text)
    else:
        named = re.search(r"submitted to cluster (\d+)", stdout_text)
        job_id = named.group(1) if named else None

    try:
        print(stdout_text, end="")
    except OSError:
        pass

    if is_sbatch and job_id is None:
        raise SubmissionStatusUnknownError(
            "sbatch did not return a parsable job ID"
        )
    return job_id


def submit_job(plan: ClusterJobPlan) -> str | None:
    """Submit a single job; return its cluster ID or None if queued/unmatched."""
    return _submit_cluster_command(plan.submit_command)


def submit_batch(plan: ClusterBatchPlan) -> dict[int, str | None]:
    """Submit a batch of indexed jobs in one call; return index -> task/proc job ID."""
    try:
        cluster_id = _submit_cluster_command(plan.submit_command)
    except SubmissionStatusUnknownError as exc:
        if exc.partial_job_id is not None:
            if plan.index_mode == "slurm_array":
                unknown_ids: dict[int, str | None] = {
                    index: f"{exc.partial_job_id}_{index}" for index in plan.indices
                }
            else:
                unknown_ids = {
                    index: f"{exc.partial_job_id}.{pos}"
                    for pos, index in enumerate(plan.indices)
                }
        else:
            unknown_ids = {index: None for index in plan.indices}
        raise SubmissionStatusUnknownError(
            str(exc),
            partial_job_id=exc.partial_job_id,
            job_ids=unknown_ids,
        ) from exc.__cause__
    if cluster_id is None:
        return {index: None for index in plan.indices}
    if plan.index_mode == "slurm_array":
        return {index: f"{cluster_id}_{index}" for index in plan.indices}
    return {
        index: f"{cluster_id}.{proc_id}"
        for proc_id, index in enumerate(plan.indices)
    }


def _parse_live_jobs(stdout: str, *, scheduler: str | None = None) -> LiveJobs | None:
    clusters: set[str] = set()
    procs: set[str] = set()
    for line in stdout.splitlines():
        words = line.split()
        if not words:
            continue
        first = words[0]
        if scheduler == "slurm" and _SLURM_UNEXPANDED_ARRAY_RE.match(first):
            return None
        if _PROC_TOKEN_RE.fullmatch(first):
            procs.add(first)
            clusters.add(first.split(".", 1)[0])
        elif len(words) == 1 and _SLURM_TASK_TOKEN_RE.fullmatch(first):
            procs.add(first)
            clusters.add(first.split("_", 1)[0])
        elif len(words) == 2 and _DIGITS_RE.fullmatch(first) and _DIGITS_RE.fullmatch(words[1]):
            procs.add(f"{first}.{words[1]}")
            clusters.add(first)
        elif len(words) == 1 and _DIGITS_RE.fullmatch(first):
            clusters.add(first)
    return LiveJobs(
        clusters=frozenset(clusters), procs=frozenset(procs), scheduler=scheduler
    )


def alive_jobs() -> LiveJobs | None:
    """Return a snapshot of all live cluster jobs for the current user, or None on error."""
    try:
        scheduler = resolve_scheduler()
        run_env: dict[str, str] | None = None
        if scheduler == "hep_sub":
            command = ["hep_q", "-u", getpass.getuser()]
        elif scheduler == "slurm":
            if "SLURM_CLUSTERS" in os.environ:
                return None
            command = ["squeue", "-u", getpass.getuser(), "-a", "-h", "-r", "-o", "%i"]
            run_env = {
                key: value
                for key, value in os.environ.items()
                if not key.startswith("SQUEUE_")
            }
        else:
            command = ["condor_q", "-af", "ClusterId", "ProcId"]
        run_kwargs: dict[str, object] = {
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "timeout": _QUERY_TIMEOUT_S,
        }
        if run_env is not None:
            run_kwargs["env"] = run_env
        result = subprocess.run(command, **run_kwargs)  # type: ignore[call-overload]
    except (OSError, KeyError, ValueError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    return _parse_live_jobs(result.stdout, scheduler=scheduler)


def job_alive(
    job_id,
    *,
    live: LiveJobs | None = None,
    recorded_scheduler: str | None = None,
) -> bool | None:
    """Whether the scheduler still holds the job `job_id`; None when it
    cannot be asked or the snapshot comes from a different scheduler."""
    snapshot = alive_jobs() if live is None else live
    if snapshot is None:
        return None
    return snapshot.status(str(job_id), recorded_scheduler=recorded_scheduler)


def run_cmd(command, is_test=False):
    command_tokens = _tokens(command)
    if is_test:
        print(shlex.join(command_tokens))
        return command_tokens
    subprocess.run(command_tokens, shell=False, check=True)
    return command_tokens

"""Plan and execute indexed local or cluster jobs."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from raser.supports import process


@dataclass(frozen=True)
class IndexedJobPlan:
    commands: tuple[tuple[str, ...], ...]
    backend: str
    destination: str
    memory_level: int

    def as_dict(self) -> dict:
        return {
            "backend": self.backend,
            "destination": self.destination,
            "memory_level": self.memory_level,
            "commands": [list(command) for command in self.commands],
        }


def command_tail(argv, command_prefix, remove_options):
    tail = list(argv)
    prefix = list(command_prefix)
    if tail[: len(prefix)] == prefix:
        tail = tail[len(prefix) :]

    cleaned = []
    skip_next = False
    for item in tail:
        if skip_next:
            skip_next = False
            continue
        if item in remove_options:
            skip_next = True
            continue
        if any(item.startswith(option + "=") for option in remove_options):
            continue
        if item in ("-b", "--batch", "--dry-run"):
            continue
        cleaned.append(item)
    return cleaned


def plan_indexed_jobs(
    command_prefix: Sequence[str],
    tail: Sequence[str],
    count: int,
    *,
    use_cluster: bool,
    mem: int,
    destination: str,
    indices: Sequence[int] | None = None,
) -> IndexedJobPlan:
    if count <= 0:
        raise ValueError("Indexed job count must be positive")
    if mem <= 0:
        raise ValueError("Indexed job memory level must be positive")
    commands = tuple(
        tuple([*command_prefix, *tail, "--job-index", str(index)])
        for index in (range(count) if indices is None else indices)
    )
    return IndexedJobPlan(
        commands=commands,
        backend="cluster" if use_cluster else "local",
        destination=destination,
        memory_level=mem,
    )


def _run_local_job(
    command: tuple[str, ...], log: Path | None = None, *, workers: int = 1
) -> None:
    """Run a job command here; with `log`, what it prints goes to the
    terminal and into that file both."""
    words = [sys.executable, "-m", "raser.cli.raser", *command]
    env = process.worker_env(workers)
    if log is None:
        subprocess.run(words, shell=False, check=True, env=env)
        return
    with (
        open(log, "w") as file,
        subprocess.Popen(
            words,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            env=env,
        ) as child,
    ):
        assert child.stdout is not None
        for line in child.stdout:
            sys.stdout.write(line)
            file.write(line)
    if child.returncode:
        raise subprocess.CalledProcessError(child.returncode, words)


# The last line of a Python traceback: the exception and its message.
_RAISED = re.compile(r"^[A-Za-z_][\w.]*(Error|Exception|Exit|Interrupt)\b")


def last_line(log: Path) -> str:
    """Why a job failed, from its log: the last exception it raised, else
    its last line. What Geant4 and ROOT print from C++ comes out of their
    buffers when the process ends, after the traceback."""
    lines = [line for line in (log.read_text().splitlines() if log.is_file() else ["no log"]) if line.strip()]
    return next((line for line in reversed(lines) if _RAISED.match(line)), lines[-1] if lines else "an empty log")


def run_indexed_jobs(
    command_prefix,
    tail,
    count,
    *,
    use_cluster,
    mem,
    destination,
    dry_run=False,
    indices=None,
    log_folder=None,
    submitted=None,
):
    plan = plan_indexed_jobs(
        command_prefix,
        tail,
        count,
        use_cluster=use_cluster,
        mem=mem,
        destination=destination,
        indices=indices,
    )
    if dry_run:
        return plan
    numbers = range(count) if indices is None else indices

    if use_cluster:
        from raser.lifecycle import scheduler

        numbers_list = list(numbers)
        submission_state = (
            "queued" if os.environ.get("RASER_SUBMIT_QUEUE") else "accepted"
        )
        if len(numbers_list) == 1:
            try:
                single_result = scheduler.main(
                    destination, plan.commands[0], mem, is_test=False
                )
            except scheduler.SubmissionStatusUnknownError as exc:
                unknown_single_ids: dict[int, str | None] = (
                    exc.job_ids
                    if exc.job_ids is not None
                    else {numbers_list[0]: exc.partial_job_id}
                )
                raise scheduler.SubmissionStatusUnknownError(
                    f"Cluster submission status unknown for indices {numbers_list} "
                    f"({exc}); check the cluster queue before retrying",
                    partial_job_id=exc.partial_job_id,
                    job_ids=unknown_single_ids,
                ) from exc
            except ValueError as exc:
                if isinstance(exc, UnicodeError):
                    raise scheduler.SubmissionStatusUnknownError(
                        f"Cluster submission status unknown for indices {numbers_list} "
                        "(scheduler output could not be decoded); check the cluster queue before retrying",
                        job_ids={numbers_list[0]: None},
                    ) from exc
                raise
            except Exception as exc:
                if isinstance(exc.__cause__, UnicodeError):
                    raise scheduler.SubmissionStatusUnknownError(
                        f"Cluster submission status unknown for indices {numbers_list} "
                        "(scheduler output could not be decoded); check the cluster queue before retrying",
                        job_ids={numbers_list[0]: None},
                    ) from exc
                raise RuntimeError(
                    f"Cluster {submission_state} indices []; "
                    f"failed indices {numbers_list}"
                ) from exc
            if submitted is not None:  # (job index, what the scheduler named it)
                job_id = getattr(single_result, "job_id", None)
                try:
                    submitted(numbers_list[0], job_id)
                except Exception as exc:
                    desc = f"{numbers_list[0]} ({job_id})" if job_id is not None else str(numbers_list[0])
                    raise RuntimeError(
                        f"Cluster {submission_state} indices {numbers_list}, "
                        f"recorded indices [], "
                        f"but failed to record indices [{desc}]"
                    ) from exc
            return single_result

        shared_command = (*command_prefix, *tail)
        try:
            batch_result = scheduler.main_batch(
                destination, shared_command, numbers_list, mem, is_test=False
            )
        except scheduler.SubmissionStatusUnknownError as exc:
            unknown_batch_ids: dict[int, str | None] = (
                exc.job_ids
                if exc.job_ids is not None
                else {index: None for index in numbers_list}
            )
            raise scheduler.SubmissionStatusUnknownError(
                f"Cluster submission status unknown for indices {numbers_list} "
                f"({exc}); check the cluster queue before retrying",
                partial_job_id=exc.partial_job_id,
                job_ids=unknown_batch_ids,
            ) from exc
        except ValueError as exc:
            if isinstance(exc, UnicodeError):
                raise scheduler.SubmissionStatusUnknownError(
                    f"Cluster submission status unknown for indices {numbers_list} "
                    "(scheduler output could not be decoded); check the cluster queue before retrying",
                    job_ids={index: None for index in numbers_list},
                ) from exc
            raise
        except Exception as exc:
            if isinstance(exc.__cause__, UnicodeError):
                raise scheduler.SubmissionStatusUnknownError(
                    f"Cluster submission status unknown for indices {numbers_list} "
                    "(scheduler output could not be decoded); check the cluster queue before retrying",
                    job_ids={index: None for index in numbers_list},
                ) from exc
            raise RuntimeError(
                f"Cluster {submission_state} indices []; "
                f"failed indices {numbers_list}"
            ) from exc
        if submitted is not None:
            job_ids = getattr(batch_result, "job_ids", None) or {}
            recorded: list[int] = []
            record_errors: list[tuple[int, str | None, Exception]] = []
            for index in numbers_list:
                job_id = job_ids.get(index)
                try:
                    submitted(index, job_id)
                except Exception as exc:
                    record_errors.append((index, job_id, exc))
                else:
                    recorded.append(index)
            if record_errors:
                failed_desc = ", ".join(
                    f"{idx} ({jid})" if jid is not None else str(idx)
                    for idx, jid, _ in record_errors
                )
                raise RuntimeError(
                    f"Cluster {submission_state} indices {numbers_list}, "
                    f"recorded indices {recorded}, "
                    f"but failed to record indices [{failed_desc}]"
                ) from record_errors[0][2]
        return batch_result

    # With log_folder, the log of job i is <log_folder>/job_<i>.log.
    logs = [None if log_folder is None else Path(log_folder) / f"job_{index}.log" for index in numbers]
    if len(plan.commands) == 1:
        try:
            _run_local_job(plan.commands[0], logs[0], workers=1)
        except Exception as exc:
            index = next(iter(numbers))
            detail = f"\n  job {index}: {last_line(logs[0])} ({logs[0]})" if logs[0] else ""
            raise RuntimeError(f"Local jobs failed for indices {[index]}" + detail) from exc
        return plan
    max_processes = min(len(plan.commands), process.available_cpus(fallback=4))
    with ProcessPoolExecutor(max_workers=max_processes) as executor:
        futures = [
            executor.submit(_run_local_job, command, log, workers=max_processes)
            for command, log in zip(plan.commands, logs)
        ]
    errors = {
        index: (error, log)
        for index, future, log in zip(numbers, futures, logs)
        if (error := future.exception()) is not None
    }
    if errors:
        why = [f"\n  job {index}: {last_line(log)} ({log})" for index, (_, log) in errors.items() if log]
        raise RuntimeError(
            f"Local jobs failed for indices {list(errors)}" + "".join(why)
        ) from next(iter(errors.values()))[0]
    return plan

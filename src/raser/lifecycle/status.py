"""raser status [path]: how far the jobs of every point are, from the marks,
logs and locks the runs left, for an experiment folder or for every
experiment of a project. It removes submission records when the scheduler
confirms that their jobs have left the cluster."""

from __future__ import annotations

import fcntl
import json
from pathlib import Path
from typing import Any
from typing import NamedTuple

from raser.supports.components import component_directory
from raser.lifecycle import scheduler
from raser.lifecycle import slices
from raser.lifecycle.workflow import JOB_ENDED
from raser.lifecycle.workflow import RUNS
from raser.lifecycle.workflow import WORKFLOWS
from raser.lifecycle.workflow import Running
from raser.lifecycle.workflow import _folder_lock
from raser.lifecycle.workflow import _lock
from raser.lifecycle.workflow import _device_of_run
from raser.lifecycle.workflow import _outdated
from raser.lifecycle.workflow import _points
from raser.lifecycle.workflow import _read
from raser.lifecycle.workflow import _submitted_from_index
from raser.lifecycle.workflow import _submitted_index
from raser.lifecycle.workflow import active_project_root
from raser.lifecycle.workflow import experiment_of
from raser.lifecycle.workflow import flat
from raser.lifecycle.workflow import job_nodes
from raser.lifecycle.workflow import of_run
from raser.lifecycle.workflow import read_config
from raser.lifecycle.workflow import run_folder
from raser.lifecycle.workflow import stage_of
from raser.lifecycle.workflow import waited_for_by
from raser.supports.paths import project_root_context
from raser.supports.paths import calling_folder
from raser.supports.paths import project_of
from raser.supports.paths import refuse_in_templates

STATES = ("done", "running", "submitted", "uncertain", "failed", "waiting", "not started")
# The most times a folder is read: again from its run.json while another
# command of its seed label switched the generation of the run meanwhile.
GENERATION_READS = 3


def _held(lock: Path) -> bool:
    """Whether another process holds the lock file `lock`."""
    refuse_in_templates(lock)
    if not lock.is_file():
        return False
    try:
        handle = open(lock, "r+")  # never create a lock in a replacement folder
    except FileNotFoundError:
        return False
    with handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        except OSError:
            return False  # a file system that cannot lock tells nothing
        fcntl.flock(handle, fcntl.LOCK_UN)
    return False


def job_state(done: bool, running: bool, logged: bool, upstream_done: bool) -> str:
    """The state of one slice of one job: done with its mark; running while
    its job holds its lock; failed when the job left a log and no mark and
    runs no more; waiting while a slice it reads is not done; else not started."""
    if done:
        return "done"
    if running:
        return "running"
    if logged:
        return "failed"
    if not upstream_done:
        return "waiting"
    return "not started"


def _remove_dead_submitted(
    folder: Path,
    record: Path,
    job: str,
    recorded_scheduler: str | None = None,
) -> bool:
    """Under the folder lock, remove `record` only if it still names `job`
    and `recorded_scheduler`. Leaves `record` untouched when the lock is busy,
    unsupported, or another command replaced the submission meanwhile."""
    try:
        handle = _lock(_folder_lock(folder), folder)
    except Running:
        return False
    if handle is None:
        return False
    try:
        try:
            current = json.loads(record.read_text())
        except FileNotFoundError:
            return True
        if (
            current.get("job") != job
            or current.get("scheduler") != recorded_scheduler
            or current.get("status") == "unknown"
        ):
            return False
        record.unlink(missing_ok=True)
        return True
    finally:
        handle.close()


def _preread_submitted(
    by_index: dict[int, list[tuple[str, Path]]],
    parsed_cache: dict[Path, dict | None],
) -> None:
    """Eagerly read all candidate `.submitted` files for a folder before querying
    the scheduler so any record read is guaranteed to predate the query snapshot."""
    for candidates in by_index.values():
        for _, path in candidates:
            if path in parsed_cache:
                continue
            if not path.is_file():
                parsed_cache[path] = None
                continue
            try:
                parsed_cache[path] = json.loads(path.read_text())
            except FileNotFoundError:
                parsed_cache[path] = None


def _on_cluster(
    folder: Path,
    index: int,
    name: str,
    generation,
    asked: dict,
    submitted_by_index: dict[int, list[tuple[str, Path]]] | None = None,
    parsed_cache: dict[Path, dict | None] | None = None,
    verdict_cache: dict[Path, str] | None = None,
    live_cache: dict[str, scheduler.LiveJobs | None] | None = None,
    snapshot_fresh: list[bool] | None = None,
) -> str | None:
    """A job submitted for slice `name` in `generation` that has not run it:
    "submitted" while the cluster holds it; when it no more does, "failed",
    and its record goes under the folder lock if still naming that job;
    "uncertain" when the scheduler cannot be asked. None: never submitted."""
    candidates = (
        _submitted_index(folder, generation).get(index, [])
        if submitted_by_index is None
        else submitted_by_index.get(index, [])
    )
    records, _ = _submitted_from_index(candidates, (name,), generation, parsed_cache=parsed_cache)
    if not records:
        return None
    cache = {} if live_cache is None else live_cache
    fresh_flag = [False] if snapshot_fresh is None else snapshot_fresh
    verdicts: list[str] = []
    for record, saved in records:
        if verdict_cache is not None and record in verdict_cache:
            verdicts.append(verdict_cache[record])
            continue
        if saved.get("status") == "unknown" or saved.get("job") is None:
            verdict = "uncertain"
            if verdict_cache is not None:
                verdict_cache[record] = verdict
            verdicts.append(verdict)
            continue
        job = saved["job"]
        recorded_scheduler = saved.get("scheduler")
        asked_key = (job, recorded_scheduler)
        if asked_key not in asked:
            if "live" not in cache:
                cache["live"] = scheduler.alive_jobs()
                fresh_flag[0] = True
            live = cache["live"]
            state = (
                None
                if live is None
                else live.status(job, recorded_scheduler=recorded_scheduler)
            )
            # Never declare a job dead from a snapshot taken before this folder's
            # records were read: refresh once so newly submitted live jobs survive.
            if state is False and not fresh_flag[0]:
                cache["live"] = scheduler.alive_jobs()
                fresh_flag[0] = True
                live = cache["live"]
                state = (
                    None
                    if live is None
                    else live.status(job, recorded_scheduler=recorded_scheduler)
                )
            asked[asked_key] = state
        if asked[asked_key] is None:
            verdict = "uncertain"
        elif asked[asked_key]:
            verdict = "submitted"
        else:
            verdict = "failed"
            if not _remove_dead_submitted(folder, record, job, recorded_scheduler):
                try:
                    latest = json.loads(record.read_text())
                    replacement = latest.get("job")
                    replacement_scheduler = latest.get("scheduler")
                    replacement_unknown = (
                        latest.get("status") == "unknown" or replacement is None
                    )
                except FileNotFoundError:
                    replacement = job
                    replacement_scheduler = recorded_scheduler
                    replacement_unknown = False
                if replacement_unknown:
                    verdict = "uncertain"
                elif replacement != job or replacement_scheduler != recorded_scheduler:
                    rep_key = (replacement, replacement_scheduler)
                    if rep_key not in asked:
                        fresh = scheduler.alive_jobs()
                        cache["live"] = fresh
                        fresh_flag[0] = True
                        asked[rep_key] = (
                            None
                            if fresh is None
                            else fresh.status(
                                replacement, recorded_scheduler=replacement_scheduler
                            )
                        )
                    if asked[rep_key] is None:
                        verdict = "uncertain"
                    elif asked[rep_key]:
                        verdict = "submitted"
        if verdict_cache is not None:
            verdict_cache[record] = verdict
        verdicts.append(verdict)
    if "submitted" in verdicts:
        return "submitted"
    if "uncertain" in verdicts:
        return "uncertain"
    return "failed"


class _Run(NamedTuple):
    """A run read in one generation: its workflow with the slices it chose,
    its record, why it is out of date, the `ready` of its shared slices and
    the states of its jobs (none when its slices have other names)."""

    workflow: Any
    record: dict
    why: str | None
    ready: Any
    states: dict[str, dict[str, list[int]]]


def _settled(
    workflow,
    folder: Path,
    record: dict,
    view,
    live_cache: dict[str, scheduler.LiveJobs | None] | None = None,
) -> _Run:
    """The run of `folder` from `record`; read again from the run.json there
    while another command switched its generation or run_id, at most
    GENERATION_READS reads in all. `view(record)` is why that run is out of
    date (None when it is not) and the `ready` of its shared slices."""
    cache = {} if live_cache is None else live_cache
    reads = 1
    while True:
        why, ready = view(record)
        run = of_run(workflow, record.get("options") or {}, record.get("files"))
        # A run of an older raser, whose slices had other names, has no states.
        named = not run.slices or set(record.get("held_in", {})) == {piece.name for piece in run.slices}
        states = _states(run, folder, record, ready, live_cache=cache) if named else {}
        if reads == GENERATION_READS:
            return _Run(run, record, why, ready, states)
        try:
            latest = _read(folder / "run.json")
        except FileNotFoundError:
            latest = {}
        tag = record.get("generation") or record.get("run_id")
        latest_tag = latest.get("generation") or latest.get("run_id")
        if not latest or latest_tag == tag:
            return _Run(run, record, why, ready, states)
        cache.pop("live", None)
        record, reads = latest, reads + 1


def folder_states(
    workflow,
    folder: Path,
    record: dict,
    ready=None,
    live_cache: dict[str, scheduler.LiveJobs | None] | None = None,
) -> dict[str, dict[str, list[int]]]:
    """Per slice (or "job" for a workflow without slices), the job indices in each state.

    `ready(piece)` is the node a shared slice takes for this point, None
    while it is not ready."""
    return _settled(workflow, folder, record, lambda _: (None, ready), live_cache=live_cache).states


def _states(
    workflow,
    folder: Path,
    record: dict,
    ready,
    live_cache: dict[str, scheduler.LiveJobs | None] | None = None,
) -> dict[str, dict[str, list[int]]]:
    """folder_states of `record` as it is."""
    root = experiment_of(folder, workflow.seeds)
    label = folder.name if workflow.seeds else ""
    count = record.get("jobs") or 1
    pieces = workflow.slices or (None,)
    states: dict[str, dict[str, list[int]]] = {}
    asked: dict = {}
    cache = {} if live_cache is None else live_cache
    tag = record.get("generation") or record.get("run_id")
    submitted_by_index: dict[int, list[tuple[str, Path]]] | None = None
    parsed_cache: dict[Path, dict | None] = {}
    verdict_cache: dict[Path, str] = {}
    snapshot_fresh = [False]
    lock_suffix = f".{tag.lstrip('.')}" if tag else ""
    for i in range(count):
        running = _held(folder / "batch" / f"job_{i}{lock_suffix}.lock") or _held(folder / "batch" / f"job_{i}.lock")
        log = folder / "batch" / f"job_{i}.log"
        # A job that ran all it was asked, as only the deposits, did not fail.
        try:
            logged = log.is_file() and (not workflow.slices or JOB_ENDED not in log.read_text(errors="replace"))
        except FileNotFoundError:  # the run folder moved after is_file()
            logged = False
        planned: dict[str, tuple[Any, str]] = {}
        if workflow.slices and record.get("slices"):
            try:
                planned = job_nodes(workflow, record, i, recorded_version=True)
            except (KeyError, TypeError, ValueError):
                planned = {}
        done_of: dict[int, bool] = {}
        for k, piece in enumerate(pieces):
            name = piece.name if piece else "job"
            if piece:
                holder = run_folder(root, record["held_in"][piece.name], label)
                done_path = slices.mark(holder, i, piece.name)
                done = done_path.exists()
                if done and piece.name in planned:
                    try:
                        recorded_node = json.loads(done_path.read_text() or "{}").get("node")
                    except (OSError, ValueError):
                        recorded_node = None
                    if recorded_node is not None and recorded_node != planned[piece.name][1]:
                        done = False
            else:
                done = slices.mark(folder, i).exists()
            upstream = piece is None or all(done_of[j] for j in slices.upstream(workflow.slices, k))
            if done and not upstream:
                done = False
            done_of[k] = done
            state = job_state(done, running, logged and not done, upstream)
            if not done and not running:
                if submitted_by_index is None:
                    submitted_by_index = _submitted_index(folder, tag)
                    _preread_submitted(submitted_by_index, parsed_cache)
                state = (
                    _on_cluster(
                        folder,
                        i,
                        name,
                        tag,
                        asked,
                        submitted_by_index=submitted_by_index,
                        parsed_cache=parsed_cache,
                        verdict_cache=verdict_cache,
                        live_cache=cache,
                        snapshot_fresh=snapshot_fresh,
                    )
                    or state
                )
            if (
                piece is not None
                and piece.shared
                and not done
                and ready is not None
                and ready(piece) is None
            ):
                state = "waiting"
            states.setdefault(name, {s: [] for s in STATES})[state].append(i)
    return states


def _nodes(workflow, record: dict, ready, why: str | None, states=None) -> dict[str, list[str]]:
    """Per slice, its node in each job of the run of `record`. A shared slice:
    the node the run recorded it read; for a run of the current config that
    recorded none, the node once it is ready, unless `states`, as
    folder_states gives them, has every job of it done: a field read to the
    end is not looked up with the device config.json names now. A run
    recorded before the parameter tree, without the axes of its slices, has
    no node to show."""
    count = record.get("jobs") or 1
    found: dict[str, list[str]] = {}
    reads = record.get("slices") or {}
    if workflow.seeds and any(not piece.shared and "axes" not in reads.get(piece.name, {}) for piece in workflow.slices):
        for piece in workflow.slices:
            if not piece.shared:
                found[piece.name] = ["unknown (legacy run)"]
    else:
        for index in range(count):
            for name, (_, node) in job_nodes(workflow, record, index, recorded_version=True).items():
                found.setdefault(name, []).append(node)
    for piece in workflow.slices:
        if not piece.shared:
            continue
        recorded = next((r["shared"][piece.name] for r in reads.values() if (r.get("shared") or {}).get(piece.name)), None)
        by_state = (states or {}).get(piece.name)
        finished = by_state is not None and all(state == "done" or not jobs for state, jobs in by_state.items())
        if recorded is not None:
            found[piece.name] = [recorded]
        elif not why and ready is not None and not finished and (place := ready(piece)) is not None:
            found[piece.name] = [Path(place).name]
    return found


def _folder_lines(
    workflow,
    folder: Path,
    record: dict,
    view,
    note: str = "",
    refused=None,
    live_cache: dict[str, scheduler.LiveJobs | None] | None = None,
) -> list[str]:
    """The lines of one seed or point folder: its slices, their jobs and their
    nodes. `view` as for _settled; `refused(piece)` is why a shared slice that
    is waited for cannot be made, None when it can."""
    workflow, record, why, ready, states = _settled(
        workflow, folder, record, view, live_cache=live_cache
    )
    if not states:
        return [f"{folder}: out of date (recorded with the slices {sorted(record.get('held_in', {}))})" + note]
    lines = [f"{folder}:" + (f" out of date ({why})" if why else "") + note, *waited_for_by(record)]
    node_of = _nodes(workflow, record, ready, why, states) if workflow.slices else {}
    width = max(map(len, states), default=0) + 1  # the names in one column, whatever their length
    for piece_name, by_state in states.items():
        count = sum(len(jobs) for jobs in by_state.values())
        done = len(by_state["done"])
        shown = f"{done}/{count} done" if not why else f"{done}/{count} done, out of date"
        rest = ", ".join(f"{state} {jobs}" for state, jobs in by_state.items() if state != "done" and jobs)
        for piece in workflow.slices if refused and by_state["waiting"] else ():
            if piece.name == piece_name and piece.shared and (never := refused(piece)) is not None:
                rest += f": {never}"
        held = node_of.get(piece_name)
        lines.append(
            f"  {piece_name:<{width}}{shown}" + (f"; {rest}" if rest else "") + (f"  node {', '.join(held)}" if held else "")
        )
    return lines


def _runs(workflow, root: Path, name: str) -> list[Path]:
    """The run.json of the seed folders (or the point folder) of the point `name`."""
    return sorted(run_folder(root, name).glob("*/run.json" if workflow.seeds else "run.json"))


def _ready(workflow, options, files):
    """piece -> the node a shared slice takes for `options` and `files`, None while not ready."""
    return lambda piece: piece.shared.ready(flat(workflow, options, stage_of(piece.name)), files)


def _refused(workflow, options, files):
    """piece -> why the shared slice of `options` and `files` cannot be made, None when it can."""
    return lambda piece: piece.shared.refused(flat(workflow, options, stage_of(piece.name)), files)


def _lines(
    workflow,
    root: Path,
    kwargs,
    live_cache: dict[str, scheduler.LiveJobs | None] | None = None,
) -> list[str]:
    config = read_config(workflow, root)
    # The points are read from what config.json asks now; each run folder is
    # read with the slices its own run.json chose.
    with component_directory(root):
        workflow = of_run(workflow, config.get("set", {}))
        _, points, asked = _points(workflow, kwargs, config, {})
    cache = {} if live_cache is None else live_cache
    lines: list[str] = []
    for name in asked:
        options, files = points[name][:2]
        now = json.loads(json.dumps({"options": options, "files": files}))
        ready = _ready(workflow, options, files)
        before = len(lines)
        for path in _runs(workflow, root, name):
            record, folder = _read(path), path.parent
            if not record:
                continue  # moved aside since the directory listing
            if workflow.seeds and folder.name.startswith("seed_") and folder.name != f"seed_{record['seed']}":
                continue  # kept aside by a rerun
            # the code a run was made with does not make it out of date here
            lines += _folder_lines(
                workflow,
                folder,
                record,
                lambda run: (_outdated(workflow, {**run, "commit": ""}, {**run, "commit": "", **now}), ready),
                refused=_refused(workflow, options, files),
                live_cache=cache,
            )
        if len(lines) == before:
            lines.append(f"{run_folder(root, name)}: not started")
    # Points on disk that the config does not ask for: those of a run with
    # another scan, as the point of a run that scanned nothing once the
    # config scans; and those made for another experiment, as a field one
    # of its points needs.
    pattern = "*/*/run.json" if workflow.seeds else "*/run.json"
    for path in sorted((root / RUNS).glob(pattern)):
        record = _read(path)
        if not record:
            continue
        if workflow.seeds and "seed" not in record:
            continue  # not a seed folder: an experiment inside this one, such as its analysis
        point = str(record.get("point"))
        point_folder = path.parent.parent if workflow.seeds else path.parent
        if record.get("point") in asked or point_folder != run_folder(root, record.get("point")):
            continue
        if workflow.seeds and path.parent.name.startswith("seed_") and path.parent.name != f"seed_{record['seed']}":
            continue  # kept aside by a rerun
        note = " not in this config" if point == "" else " asked for by another experiment, not in this config"
        # Its device may be another than the one config.json names now: no
        # field is looked up for it, its record shows the node it read.
        lines += _folder_lines(
            workflow, path.parent, record, lambda run: (None, None), note, live_cache=cache
        )
    return lines


def experiments(target) -> list[Path]:
    """The experiment folders `target` names: itself when it holds a
    config.json; else those of the project it is, a folder or the name of a
    project in the folder the command is given in, each a folder with a
    config.json, one or two folders down (<device>/signal, <device>/tct/<laser>)."""
    folder = Path(target).expanduser()
    if (folder / "config.json").is_file():
        return [folder.resolve()]
    for project in (folder, project_of(str(target))):
        if project.is_dir():
            found: set | list = {path.parent.resolve() for depth in ("*", "*/*") for path in project.glob(f"{depth}/config.json")}
            # a folder with a config.json inside an experiment is not one of the project
            found = sorted(folder for folder in found if folder.parent not in found)
            if found:
                return found
    raise SystemExit(
        f"{target}: neither an experiment folder (a folder with a config.json) nor a project that holds one; "
        f"give one of them, e.g. <device>/signal, <device> or a device that was run under {calling_folder()}"
    )


def run(kwargs):
    live_cache: dict[str, scheduler.LiveJobs | None] = {}
    for root in experiments(kwargs["experiment"]):
        config = json.loads((root / "config.json").read_text())
        words = config["workflow"].split()
        workflow = WORKFLOWS[config["workflow"]]
        project = active_project_root(workflow, root, kwargs)
        given = {"det_name": config.get("device"), "_device_of_config": True}
        with project_root_context(project, kwargs["_components_of"].get(words[0], ())), _device_of_run(workflow, given, root):
            for line in _lines(workflow, root, given, live_cache=live_cache):
                print(line)
    return 0


def register(subparsers):
    parser = subparsers.add_parser("status", help="how far the jobs of an experiment, or of every experiment of a project, are")
    parser.add_argument(
        "experiment",
        nargs="?",
        default=".",
        help="experiment folder, project folder or device (default: the folder the command is given in)",
    )
    parser.set_defaults(_run=run)

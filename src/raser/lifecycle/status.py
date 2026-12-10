"""raser status [path]: how far the jobs of every point are, from the marks,
logs and locks the runs left, for an experiment folder or for every
experiment of a project. It removes submission records when the scheduler
confirms that their jobs have left the cluster."""

from __future__ import annotations

import fcntl
import json
from pathlib import Path

from raser.lifecycle import scheduler
from raser.lifecycle import slices
from raser.lifecycle.workflow import JOB_ENDED
from raser.lifecycle.workflow import RUNS
from raser.lifecycle.workflow import WORKFLOWS
from raser.lifecycle.workflow import _outdated
from raser.lifecycle.workflow import _points
from raser.lifecycle.workflow import _submitted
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
from raser.supports.paths import named_projects
from raser.supports.paths import work_root

STATES = ("done", "running", "submitted", "uncertain", "failed", "waiting", "not started")


def _held(lock: Path) -> bool:
    """Whether another process holds the lock file `lock`."""
    if not lock.is_file():
        return False
    with open(lock, "a") as handle:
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


def _on_cluster(folder: Path, index: int, name: str, generation, asked: dict) -> str | None:
    """A job submitted for slice `name` in `generation` that has not run it:
    "submitted" while the cluster holds it; when it no more does, "failed",
    and its record goes; "uncertain" when the scheduler cannot be asked.
    None: never submitted."""
    record = _submitted(folder, index, name, generation)
    if not record.is_file():
        return None
    try:
        job = json.loads(record.read_text())["job"]
    except FileNotFoundError:  # another command switched the generation and cleared it
        return None
    if job not in asked:
        asked[job] = scheduler.job_alive(job)
    if asked[job] is None:
        return "uncertain"
    if asked[job]:
        return "submitted"
    record.unlink(missing_ok=True)
    return "failed"


def folder_states(workflow, folder: Path, record: dict, ready=None) -> dict[str, dict[str, list[int]]]:
    """Per slice (or "job" for a workflow without slices), the job indices in each state.

    `ready(piece)` is the node a shared slice takes for this point, None
    while it is not ready."""
    root = experiment_of(folder, workflow.seeds)
    label = folder.name if workflow.seeds else ""
    count = record.get("jobs") or 1
    pieces = workflow.slices or (None,)
    states: dict[str, dict[str, list[int]]] = {}
    asked: dict = {}
    for i in range(count):
        running = _held(folder / "batch" / f"job_{i}.lock")
        log = folder / "batch" / f"job_{i}.log"
        # A job that ran all it was asked, as only the deposits, did not fail.
        logged = log.is_file() and (not workflow.slices or JOB_ENDED not in log.read_text(errors="replace"))
        done_of: dict[int, bool] = {}
        for k, piece in enumerate(pieces):
            name = piece.name if piece else "job"
            if piece:
                holder = run_folder(root, record["held_in"][piece.name], label)
                done = slices.mark(holder, i, piece.name).exists()
            else:
                done = slices.mark(folder, i).exists()
            done_of[k] = done
            upstream = piece is None or all(done_of[j] for j in slices.upstream(workflow.slices, k))
            state = job_state(done, running, logged and not done, upstream)
            if not done and not running:
                state = _on_cluster(folder, i, name, record.get("generation"), asked) or state
            if piece is not None and piece.shared and ready is not None and ready(piece) is None:
                state = "waiting" if not done else state
            states.setdefault(name, {s: [] for s in STATES})[state].append(i)
    return states


def _nodes(workflow, record: dict, ready, why: str | None) -> dict[str, list[str]]:
    """Per slice, its node in each job of the run of `record`. A shared slice:
    the node the run recorded it read; for a run of the current config that
    recorded none, the node once it is ready. A run recorded before the
    parameter tree, without the axes of its slices, has no node to show."""
    count = record.get("jobs") or 1
    found: dict[str, list[str]] = {}
    reads = record.get("slices") or {}
    if workflow.seeds and any(not piece.shared and "axes" not in reads.get(piece.name, {}) for piece in workflow.slices):
        for piece in workflow.slices:
            if not piece.shared:
                found[piece.name] = ["unknown (legacy run)"]
    else:
        for index in range(count):
            for name, (_, node) in job_nodes(workflow, record, index).items():
                found.setdefault(name, []).append(node)
    for piece in workflow.slices:
        if not piece.shared:
            continue
        recorded = next((r["shared"][piece.name] for r in reads.values() if (r.get("shared") or {}).get(piece.name)), None)
        if recorded is not None:
            found[piece.name] = [recorded]
        elif not why and ready is not None and (place := ready(piece)) is not None:
            found[piece.name] = [Path(place).name]
    return found


def _folder_lines(workflow, folder: Path, record: dict, why: str | None, ready, note: str = "") -> list[str]:
    """The lines of one seed or point folder: its slices, their jobs and their nodes."""
    workflow = of_run(workflow, record.get("options") or {})
    held_in = record.get("held_in", {})
    if workflow.slices and set(held_in) != {piece.name for piece in workflow.slices}:
        # A run of an older raser, whose slices had other names.
        return [f"{folder}: out of date (recorded with the slices {sorted(held_in)})" + note]
    lines = [f"{folder}:" + (f" out of date ({why})" if why else "") + note, *waited_for_by(record)]
    states = folder_states(workflow, folder, record, ready)
    node_of = _nodes(workflow, record, ready, why) if workflow.slices else {}
    width = max(map(len, states), default=0) + 1  # the names in one column, whatever their length
    for piece_name, by_state in states.items():
        count = sum(len(jobs) for jobs in by_state.values())
        done = len(by_state["done"])
        shown = f"{done}/{count} done" if not why else f"{done}/{count} done, out of date"
        rest = ", ".join(f"{state} {jobs}" for state, jobs in by_state.items() if state != "done" and jobs)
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


def _lines(workflow, root: Path, kwargs) -> list[str]:
    config = read_config(workflow, root)
    # The points are read from what config.json asks now; each run folder is
    # read with the slices its own run.json chose.
    workflow = of_run(workflow, config.get("set", {}))
    _, points, asked = _points(workflow, kwargs, config, {})
    lines = []
    for name in asked:
        options, files = points[name][:2]
        now = json.loads(json.dumps({"options": options, "files": files}))
        runs = _runs(workflow, root, name)
        if not runs:
            lines.append(f"{run_folder(root, name)}: not started")
        for path in runs:
            record, folder = json.loads(path.read_text()), path.parent
            if workflow.seeds and folder.name.startswith("seed_") and folder.name != f"seed_{record['seed']}":
                continue  # kept aside by a rerun
            any_code = {**record, "commit": ""}
            why = _outdated(workflow, any_code, {**any_code, **now})
            lines += _folder_lines(workflow, folder, record, why, _ready(workflow, options, files))
    # Points on disk that the config does not ask for: those of a run with
    # another scan, as the point of a run that scanned nothing once the
    # config scans; and those made for another experiment, as a field one
    # of its points needs.
    pattern = "*/*/run.json" if workflow.seeds else "*/run.json"
    for path in sorted((root / RUNS).glob(pattern)):
        record = json.loads(path.read_text())
        if workflow.seeds and "seed" not in record:
            continue  # not a seed folder: an experiment inside this one, such as its analysis
        point = str(record.get("point"))
        point_folder = path.parent.parent if workflow.seeds else path.parent
        if record.get("point") in asked or point_folder != run_folder(root, record.get("point")):
            continue
        if workflow.seeds and path.parent.name.startswith("seed_") and path.parent.name != f"seed_{record['seed']}":
            continue  # kept aside by a rerun
        note = " not in this config" if point == "" else " asked for by another experiment, not in this config"
        ready = _ready(workflow, record["options"], record["files"]) if workflow.slices else None
        lines += _folder_lines(workflow, path.parent, record, None, ready, note)
    return lines


def experiments(target) -> list[Path]:
    """The experiment folders `target` names: itself when it holds a
    config.json; else those of the project it is, a folder or the name of a
    device under the work folder, each a folder with a config.json, one or
    two folders down (work/<device>/signal, work/<device>/tct/<laser>)."""
    folder = Path(target).expanduser()
    if (folder / "config.json").is_file():
        return [folder.resolve()]
    for project in (folder, *named_projects(str(target))):
        if project.is_dir():
            found: set | list = {path.parent.resolve() for depth in ("*", "*/*") for path in project.glob(f"{depth}/config.json")}
            # a folder with a config.json inside an experiment is not one of the project
            found = sorted(folder for folder in found if folder.parent not in found)
            if found:
                return found
    raise SystemExit(
        f"{target}: neither an experiment folder (a folder with a config.json) nor a project that holds one; "
        f"give one of them, e.g. work/<device>/signal, work/<device> or a device that was run under {work_root()}"
    )


def run(kwargs):
    for root in experiments(kwargs["experiment"]):
        config = json.loads((root / "config.json").read_text())
        words = config["workflow"].split()
        workflow = WORKFLOWS[config["workflow"]]
        project = active_project_root(workflow, root, kwargs)
        with project_root_context(project, kwargs["_components_of"].get(words[0], ())):
            for line in _lines(workflow, root, {"det_name": config.get("device")}):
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

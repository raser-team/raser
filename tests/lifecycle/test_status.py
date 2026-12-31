from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from raser.lifecycle import status
from raser.lifecycle import workflow as workflow_module
from raser.lifecycle.slices import Shared
from raser.lifecycle.slices import Slice
from raser.lifecycle.slices import mark
from raser.lifecycle.workflow import WORKFLOWS
from raser.lifecycle.workflow import Workflow

FIELD = Shared(ready=lambda options, files: None, start=lambda kwargs, options, files: None)
CHAIN = Workflow(
    name="toy",
    keys=("x",),
    slices=(Slice("deposit", print), Slice("field", print, shared=FIELD), Slice("current", print)),
    device=False,
)


def _folder(tmp_path: Path, jobs: int) -> tuple[Path, dict]:
    folder = tmp_path / "toy" / "runs" / "default" / "seed_1"
    (folder / "batch").mkdir(parents=True)
    record = {"seed": 1, "point": "", "jobs": jobs, "held_in": dict.fromkeys(("deposit", "field", "current"), "")}
    (folder / "run.json").write_text(json.dumps(record))
    return folder, record


def test_the_jobs_of_a_slice_are_done_running_failed_waiting_or_not_started(tmp_path: Path) -> None:
    folder, record = _folder(tmp_path, 4)
    for name in ("deposit", "field", "current"):
        mark(folder, 0, name).touch()  # job 0: all done
    for i in (1, 2):
        mark(folder, i, "deposit").touch()
        mark(folder, i, "field").touch()
    held = workflow_module._lock(folder / "batch" / "job_1.lock", "job 1")  # job 1 runs
    (folder / "batch" / "job_2.log").write_text("RuntimeError: x\n")  # job 2 failed
    # job 3: nothing yet

    states = status.folder_states(CHAIN, folder, record, ready=lambda piece: True)
    held.close()

    assert states["deposit"]["done"] == [0, 1, 2] and states["deposit"]["not started"] == [3]
    assert states["current"]["done"] == [0]
    assert states["current"]["running"] == [1]
    assert states["current"]["failed"] == [2]
    assert states["current"]["waiting"] == [3]


def test_a_shared_slice_that_is_not_ready_makes_its_jobs_wait(tmp_path: Path) -> None:
    folder, record = _folder(tmp_path, 1)
    mark(folder, 0, "deposit").touch()

    states = status.folder_states(CHAIN, folder, record, ready=lambda piece: None)

    assert states["field"]["waiting"] == [0]


def test_a_seed_folder_run_with_other_options_is_out_of_date_not_done(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path))
    plain = Workflow(name="toy", job=print, keys=("x",), device=False)
    (tmp_path / "toy").mkdir()
    (tmp_path / "toy" / "config.json").write_text(json.dumps({"workflow": "toy", "set": {"x": 2}}))
    folder = tmp_path / "toy" / "runs" / "default" / "seed_1"
    (folder / "batch").mkdir(parents=True)
    (folder / "run.json").write_text(json.dumps({"seed": 1, "point": "", "options": {"x": 1}, "files": {}, "jobs": 1}))
    mark(folder, 0).touch()

    lines = status._lines(plain, tmp_path / "toy", {})

    assert lines[0].startswith(f"{folder}: out of date")
    assert lines[1].split() == ["job", "1/1", "done,", "out", "of", "date"]


def test_a_point_without_runs_is_not_started(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path))
    plain = Workflow(name="toy", job=print, keys=("x",), device=False)
    root = tmp_path / "toy"
    root.mkdir()
    (root / "config.json").write_text(json.dumps({"workflow": "toy", "scan": {"x": [1, 2]}}))

    lines = status._lines(plain, root, {})

    assert lines == [f"{root / 'runs' / 'x_1'}: not started", f"{root / 'runs' / 'x_2'}: not started"]


def test_a_point_on_disk_that_the_config_does_not_ask_for_is_listed_as_another_experiments(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path))
    field = Workflow(name="toy", job=print, keys=("x",), device=False, seeds=False)
    root = tmp_path / "toy"
    (root / "runs" / "x_2" / "batch").mkdir(parents=True)
    (root / "runs" / "default").mkdir(parents=True)
    (root / "config.json").write_text(json.dumps({"workflow": "toy", "set": {"x": 1}, "scan": {}}))
    (root / "runs" / "default" / "run.json").write_text(json.dumps({"point": "", "options": {"x": 1}, "files": {}}))
    (root / "runs" / "x_2" / "run.json").write_text(json.dumps({"point": "x_2", "options": {"x": 2}, "files": {}}))
    mark(root / "runs" / "x_2", 0).touch()

    lines = status._lines(field, root, {})

    assert f"{root / 'runs' / 'x_2'}: asked for by another experiment, not in this config" in lines
    assert lines[lines.index(f"{root / 'runs' / 'x_2'}: asked for by another experiment, not in this config") + 1].split()[:2] == ["job", "1/1"]


def test_a_job_submitted_to_the_cluster_is_submitted_failed_or_uncertain_as_the_scheduler_says(
    tmp_path: Path, monkeypatch
) -> None:
    folder, record = _folder(tmp_path, 3)
    for i, job in enumerate(("100.0", "100.1", "102")):
        (folder / "batch" / f"deposit_{i}.submitted").write_text(json.dumps({"job": job}))
    # Same cluster 100 has proc 0 alive and proc 1 dead; cluster 102 is alive.
    monkeypatch.setattr(
        status.scheduler,
        "alive_jobs",
        lambda: status.scheduler.LiveJobs(
            clusters=frozenset({"100", "102"}), procs=frozenset({"100.0"})
        ),
    )

    states = status.folder_states(CHAIN, folder, record, ready=lambda piece: True)

    assert states["deposit"]["submitted"] == [0, 2]
    assert states["deposit"]["failed"] == [1] and not (folder / "batch" / "deposit_1.submitted").exists()
    assert (folder / "batch" / "deposit_0.submitted").exists()
    assert (folder / "batch" / "deposit_2.submitted").exists()

    # When the scheduler cannot be asked, surviving records become uncertain and stay on disk.
    monkeypatch.setattr(status.scheduler, "alive_jobs", lambda: None)
    uncertain_states = status.folder_states(CHAIN, folder, record, ready=lambda piece: True)

    assert uncertain_states["deposit"]["uncertain"] == [0, 2]
    assert (folder / "batch" / "deposit_0.submitted").exists()
    assert (folder / "batch" / "deposit_2.submitted").exists()


def test_status_does_not_delete_a_replacement_submission_written_during_scheduler_query(
    tmp_path: Path, monkeypatch
) -> None:
    folder, record = _folder(tmp_path, 1)
    sub = folder / "batch" / "deposit_0.submitted"
    sub.write_text(json.dumps({"job": "101"}))
    calls = 0

    def alive() -> status.scheduler.LiveJobs:
        nonlocal calls
        calls += 1
        if calls == 1:
            sub.write_text(json.dumps({"job": "202"}))
            return status.scheduler.LiveJobs(clusters=frozenset(), procs=frozenset())
        return status.scheduler.LiveJobs(clusters=frozenset({"202"}), procs=frozenset())

    monkeypatch.setattr(status.scheduler, "alive_jobs", alive)

    states = status.folder_states(CHAIN, folder, record, ready=lambda piece: True)

    assert calls == 2
    assert states["deposit"]["submitted"] == [0]
    assert sub.exists() and json.loads(sub.read_text())["job"] == "202"


def test_status_leaves_dead_submission_record_when_folder_lock_is_unavailable(
    tmp_path: Path, monkeypatch
) -> None:
    folder, record = _folder(tmp_path, 1)
    sub = folder / "batch" / "deposit_0.submitted"
    sub.write_text(json.dumps({"job": "101"}))
    monkeypatch.setattr(
        status.scheduler,
        "alive_jobs",
        lambda: status.scheduler.LiveJobs(clusters=frozenset(), procs=frozenset()),
    )
    monkeypatch.setattr(status, "_lock", lambda path, what, wait=False: None)

    states = status.folder_states(CHAIN, folder, record, ready=lambda piece: True)

    assert states["deposit"]["failed"] == [0]
    assert sub.exists() and json.loads(sub.read_text())["job"] == "101"


def test_status_reports_historical_node_ids_using_recorded_slice_versions() -> None:
    from dataclasses import replace

    old_chain = replace(
        CHAIN,
        slices=tuple(replace(p, version=2) if p.name == "current" else p for p in CHAIN.slices),
    )
    new_chain = replace(
        CHAIN,
        slices=tuple(replace(p, version=3) if p.name == "current" else p for p in CHAIN.slices),
    )
    record = _record(1, "", 1)
    record["slices"]["current"] = {**record["slices"]["current"], "version": 2}

    old_nodes = workflow_module.job_nodes(old_chain, record, 0)
    new_nodes = workflow_module.job_nodes(new_chain, record, 0)
    assert old_nodes["current"][1] != new_nodes["current"][1]

    shown = status._nodes(new_chain, record, ready=None, why=None)
    assert shown["current"] == [old_nodes["current"][1]]
    assert shown["deposit"] == [old_nodes["deposit"][1]]


def test_status_does_not_count_stale_done_mark_recording_older_node_id(tmp_path: Path) -> None:
    from dataclasses import replace

    chain_v2 = replace(
        CHAIN,
        slices=tuple(replace(p, version=2) if p.name == "current" else p for p in CHAIN.slices),
    )
    folder = tmp_path / "toy" / "runs" / "default" / "seed_1"
    (folder / "batch").mkdir(parents=True)
    record = _record(1, "", 1)
    record["slices"]["current"] = {**record["slices"]["current"], "version": 2}
    (folder / "run.json").write_text(json.dumps(record))
    mark(folder, 0, "deposit").touch()
    mark(folder, 0, "field").touch()
    mark(folder, 0, "current").write_text(json.dumps({"node": "000000000000"}))

    states = status.folder_states(chain_v2, folder, record, ready=lambda piece: True)
    assert states["deposit"]["done"] == [0]
    assert states["current"]["done"] == [] and states["current"]["not started"] == [0]


def test_a_submitted_record_that_goes_while_status_reads_it_leaves_its_job_in_its_own_state(
    tmp_path: Path, monkeypatch
) -> None:
    folder, record = _folder(tmp_path, 2)
    for i in (0, 1):
        (folder / "batch" / f"deposit_{i}.submitted").write_text(json.dumps({"job": str(100 + i)}))
    monkeypatch.setattr(
        status.scheduler,
        "alive_jobs",
        lambda: status.scheduler.LiveJobs(clusters=frozenset({"100", "101"}), procs=frozenset()),
    )
    read_text = Path.read_text
    gone: list[str] = []

    def removed_first(path: Path, *args, **kwargs) -> str:
        # the generation is switched and its records cleared between the check and the read
        if path.name == "deposit_0.submitted" and not gone:
            gone.append(path.name)
            path.unlink()
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", removed_first)

    states = status.folder_states(CHAIN, folder, record, ready=lambda piece: True)

    assert gone == ["deposit_0.submitted"]
    assert states["deposit"]["not started"] == [0]
    assert states["deposit"]["submitted"] == [1]
    assert states["deposit"]["failed"] == [] and states["deposit"]["uncertain"] == []


def test_a_job_that_ran_only_the_slices_it_was_asked_leaves_the_later_ones_not_started(tmp_path: Path) -> None:
    folder, record = _folder(tmp_path, 2)
    for i in (0, 1):
        mark(folder, i, "deposit").touch()
    (folder / "batch" / "job_0.log").write_text(f"{workflow_module.JOB_ENDED}: deposit\n")
    (folder / "batch" / "job_1.log").write_text("RuntimeError: x\n")

    states = status.folder_states(CHAIN, folder, record, ready=lambda piece: True)

    assert states["field"]["not started"] == [0] and states["field"]["failed"] == [1]


def test_a_run_recorded_with_the_slice_names_of_an_older_raser_is_out_of_date(tmp_path: Path, monkeypatch) -> None:
    folder, record = _folder(tmp_path, 1)
    record["held_in"] = dict.fromkeys(("deposits", "field", "currents"), "")

    lines = status._folder_lines(CHAIN, folder, record, lambda run: (None, lambda piece: True))

    assert lines == [f"{folder}: out of date (recorded with the slices ['currents', 'deposits', 'field'])"]


def _experiment(folder: Path, name: str = "toy") -> Path:
    folder.mkdir(parents=True)
    (folder / "config.json").write_text(json.dumps({"workflow": name}))
    return folder.resolve()


# Deliberate changes: a project folder taken as an experiment itself, only the
# first experiment of a project listed, the folder inside an experiment listed too.
def test_a_project_folder_or_a_device_names_every_experiment_of_the_project(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    signal = _experiment(tmp_path / "work" / "dev" / "signal")
    laser = _experiment(tmp_path / "work" / "dev" / "tct" / "top", "tct top")
    _experiment(signal / "analysis")  # a folder with a config.json inside an experiment

    assert status.experiments("work/dev/signal") == [signal]
    assert status.experiments("work/dev") == [signal, laser]
    monkeypatch.chdir(tmp_path / "work")
    assert status.experiments("dev") == [signal, laser]  # ./dev of the folder run in
    monkeypatch.chdir(signal)
    assert status.experiments(".") == [signal]


# Deliberate change: the missing config.json opened, a traceback of FileNotFoundError.
def test_a_path_that_names_no_experiment_is_told_in_one_line(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / "work").mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(tmp_path / "work")
    (tmp_path / "work" / "empty").mkdir(parents=True)

    for target in ("empty", "nowhere", str(tmp_path)):
        with pytest.raises(SystemExit, match="neither an experiment folder .* nor a project that holds one"):
            status.experiments(target)


# Deliberate change: the column twelve characters wide, so that a longer name runs into the count.
def test_the_names_of_the_slices_stand_in_one_column_whatever_their_length(tmp_path: Path) -> None:
    long = Workflow(
        name="toy",
        keys=(),
        slices=(Slice("deposit", print, needs=()), Slice("reconstruction.left", print, needs=("deposit",))),
        device=False,
    )
    folder = tmp_path / "toy" / "runs" / "default" / "seed_1"
    (folder / "batch").mkdir(parents=True)
    record = _record(1, "", 1)
    record["held_in"] = {"deposit": "", "reconstruction.left": ""}
    record["slices"] = {"deposit": record["slices"]["deposit"], "reconstruction.left": record["slices"]["deposit"]}
    found = workflow_module.job_nodes(long, record, 0)

    lines = status._folder_lines(long, folder, record, lambda run: (None, lambda piece: True))

    assert lines[1:] == [
        f"  deposit             0/1 done; not started [0]  node {found['deposit'][1]}",
        f"  reconstruction.left 0/1 done; waiting [0]  node {found['reconstruction.left'][1]}",
    ]


def _record(seed: int, point: str, jobs: int, x: int = 1) -> dict:
    """The run.json of a seed folder of CHAIN, as a run writes it."""
    reads = {"options": {"x": x}, "files": {}, "axes": {"x": x}}
    return {
        "seed": seed,
        "point": point,
        "jobs": jobs,
        "same_seeds": False,
        "measured": {},
        "options": {"x": x},
        "files": {},
        "held_in": dict.fromkeys(("deposit", "field", "current"), point),
        "slices": {"deposit": reads, "field": reads, "current": reads},
    }


def _run(folder: Path, record: dict) -> Path:
    (folder / "batch").mkdir(parents=True)
    (folder / "run.json").write_text(json.dumps(record))
    return folder


def _nodes_in(lines: list[str], folder: Path) -> dict[str, str]:
    """slice -> what its line under `folder` prints after "node"."""
    start = next(k for k, line in enumerate(lines) if line.startswith(f"{folder}:"))
    found = {}
    for line in lines[start + 1 :]:
        if not line.startswith("  "):
            break
        if "  node " in line:
            found[line.split()[0]] = line.split("  node ")[1]
    return found


def test_a_run_that_scanned_nothing_is_listed_with_its_nodes_after_the_config_scans(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path))
    root = tmp_path / "toy"
    root.mkdir()
    (root / "config.json").write_text(json.dumps({"workflow": "toy", "scan": {"x": [1]}}))
    plain = _run(root / "runs" / "default" / "2026_1129_202359", _record(11, "", 1))
    scanned = _run(root / "runs" / "x_1" / "2026_1129_204311", _record(22, "x_1", 1))

    lines = status._lines(CHAIN, root, {})

    assert f"{plain}: not in this config" in lines
    for folder, seed, point in ((plain, 11, ""), (scanned, 22, "x_1")):
        found = workflow_module.job_nodes(CHAIN, _record(seed, point, 1), 0)
        assert _nodes_in(lines, folder) == {"deposit": found["deposit"][1], "current": found["current"][1]}
    assert _nodes_in(lines, plain)["deposit"] != _nodes_in(lines, scanned)["deposit"]  # each its own run


def test_the_nodes_of_the_jobs_of_a_slice_stand_in_the_order_of_the_jobs(tmp_path: Path) -> None:
    record = _record(1, "", 2)
    folder = _run(tmp_path / "toy" / "seed_1", record)
    first, second = (workflow_module.job_nodes(CHAIN, record, i)["deposit"][1] for i in (0, 1))

    lines = status._folder_lines(CHAIN, folder, record, lambda run: (None, lambda piece: f"/fields/{piece.name}_node"))

    assert first != second
    assert _nodes_in(lines, folder) == {
        "deposit": f"{first}, {second}",
        "field": "field_node",
        "current": ", ".join(workflow_module.job_nodes(CHAIN, record, i)["current"][1] for i in (0, 1)),
    }


# Deliberate change: job_nodes called for every run, a run without axes stops the whole listing.
def test_a_run_recorded_before_the_parameter_tree_is_listed_with_unknown_nodes_beside_a_new_one(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path))
    root = tmp_path / "toy"
    root.mkdir()
    (root / "config.json").write_text(json.dumps({"workflow": "toy", "scan": {"x": [1, 2]}}))
    legacy = _record(11, "x_1", 2)
    legacy["slices"] = {name: {"options": {"x": 1}, "files": {}} for name in legacy["slices"]}
    old = _run(root / "runs" / "x_1" / "seed_11", legacy)
    new = _run(root / "runs" / "x_2" / "seed_22", _record(22, "x_2", 1, x=2))
    mark(old, 0, "deposit").touch()

    lines = status._lines(CHAIN, root, {})

    assert lines[lines.index(f"{old}:") + 1].split()[:6] == ["deposit", "1/2", "done;", "not", "started", "[1]"]
    assert _nodes_in(lines, old) == {"deposit": "unknown (legacy run)", "current": "unknown (legacy run)"}
    found = workflow_module.job_nodes(CHAIN, _record(22, "x_2", 1, x=2), 0)
    assert _nodes_in(lines, new) == {"deposit": found["deposit"][1], "current": found["current"][1]}


# Deliberate change: the field of an out-of-date run taken from the config as it is now.
def test_an_out_of_date_run_shows_the_field_it_recorded_not_the_one_ready_now(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path))
    solved = Shared(ready=lambda options, files: f"/fields/B_{options['x']}", start=lambda kwargs, options, files: None)
    chain = Workflow(
        name="toy",
        keys=("x",),
        slices=(Slice("deposit", print), Slice("field", print, shared=solved), Slice("current", print)),
        device=False,
    )
    root = tmp_path / "toy"
    root.mkdir()
    (root / "config.json").write_text(json.dumps({"workflow": "toy", "set": {"x": 2}}))
    record = _record(11, "", 1)
    record["slices"]["field"] = record["slices"]["current"] = {**record["slices"]["deposit"], "shared": {"field": "A"}}
    folder = _run(root / "runs" / "default" / "seed_11", record)

    lines = status._lines(chain, root, {})

    assert lines[0].startswith(f"{folder}: out of date")
    found = workflow_module.job_nodes(chain, record, 0)
    assert found["current"][0]["upstream"]["field"] == "A"
    assert _nodes_in(lines, folder) == {"deposit": found["deposit"][1], "field": "A", "current": found["current"][1]}


def _submitted_once(tmp_path: Path, monkeypatch, workflow: Workflow, config: dict) -> tuple[Path, Callable[[], None], list, list]:
    """An experiment of `workflow` whose seed 1 was submitted to a scheduler
    that holds every job it was given; and the same command again."""
    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path))
    for name in ("RASER_CLUSTER_JOB", "RASER_RESUBMIT_DEPTH", "RASER_SUBMIT_QUEUE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(workflow_module, "_commit", lambda: "abc")
    monkeypatch.setattr("raser.supports.seeding.seed_generators", lambda seed: None)
    root = tmp_path / workflow.name
    root.mkdir()
    (root / "config.json").write_text(json.dumps({"workflow": workflow.name, "scan": {}, **config}))
    queued: list[str] = []
    queried: list[tuple[str, ...]] = []

    def submit(*args: Any, **kwargs: Any) -> SimpleNamespace:
        queued.append(str(100 + len(queued)))
        return SimpleNamespace(job_id=queued[-1])

    def alive() -> status.scheduler.LiveJobs:
        queried.append(tuple(queued))
        return status.scheduler.LiveJobs(clusters=frozenset(queued), procs=frozenset())

    monkeypatch.setattr(status.scheduler, "main", submit)
    monkeypatch.setattr(status.scheduler, "alive_jobs", alive)
    argv = ["-b", workflow.name, "--seed", "1"]
    kwargs = {"jobs": 1, "batch": True, "mem": 1, "seed": 1, "dry_run": False, "_entry_command_prefix": (workflow.name,), "_argv": argv}

    def again() -> None:
        workflow_module.execute(workflow, dict(kwargs))

    again()
    return root, again, queued, queried


def _switched_on(monkeypatch, method: str, record: Path, again: Callable[[], None]) -> list[str]:
    """Path.`method` on `record` first runs the command `again`, which starts a new generation."""
    original = getattr(Path, method)
    switched: list[str] = []

    def hooked(path: Path, *args: Any, **kwargs: Any) -> Any:
        if path == record and not switched:
            switched.append(path.name)
            again()
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, method, hooked)
    return switched


def _slice_line(lines: list[str], name: str) -> str:
    return next(line for line in lines if line.strip().startswith(f"{name} ")).strip().split("  node ")[0]


@pytest.mark.parametrize("method", ["read_text", "is_file"])
def test_a_generation_switched_while_status_reads_shows_the_jobs_of_the_new_one(tmp_path: Path, monkeypatch, method) -> None:
    toy = Workflow(name="toy", slices=(Slice("first", print),), device=False)
    root, again, queued, queried = _submitted_once(tmp_path, monkeypatch, toy, {"set": {}})
    folder = root / "runs" / "default" / "seed_1"
    (record,) = (folder / "batch").glob("*.submitted")
    (folder / "batch" / "job_0.log").write_text("RuntimeError: an older job\n")  # read alone: failed

    with monkeypatch.context() as patched:
        switched = _switched_on(patched, method, record, again)
        lines = status._lines(toy, root, {})

    assert switched == [record.name] and not record.exists()
    assert _slice_line(lines, "first") == "first 0/1 done; submitted [0]"
    assert queried == [("100", "101")]  # the scheduler was asked once, after the new generation took over


def test_a_generation_that_keeps_switching_is_read_a_bounded_number_of_times(tmp_path: Path, monkeypatch) -> None:
    folder, record = _folder(tmp_path, 2)
    record["generation"] = "gen_0"
    for i in (0, 1):
        (folder / "batch" / f"deposit_{i}.gen_0.submitted").write_text(json.dumps({"job": str(100 + i)}))
    monkeypatch.setattr(
        status.scheduler,
        "alive_jobs",
        lambda: status.scheduler.LiveJobs(clusters=frozenset({"100", "101"}), procs=frozenset()),
    )
    reads: list[str] = []

    def switching(path: Path) -> dict:
        reads.append(f"gen_{len(reads) + 1}")
        return {**record, "generation": reads[-1]}

    monkeypatch.setattr(status, "_read", switching)

    states = status.folder_states(CHAIN, folder, record, ready=lambda piece: True)

    assert len(reads) == status.GENERATION_READS - 1
    assert states["deposit"]["not started"] == [0, 1]  # read last in gen_2, which submitted nothing
    assert sorted(path.name for path in (folder / "batch").glob("*.submitted")) == [
        "deposit_0.gen_0.submitted",
        "deposit_1.gen_0.submitted",
    ]


def test_a_run_json_switched_to_other_slices_is_out_of_date_by_them(tmp_path: Path) -> None:
    two = Workflow(name="toy", slices=(Slice("deposit", print), Slice("current", print)), device=False)
    folder = tmp_path / "toy" / "runs" / "default" / "seed_1"
    (folder / "batch").mkdir(parents=True)
    old = {"seed": 1, "point": "", "jobs": 1, "generation": "g0", "held_in": {"deposit": "", "current": ""}}
    (folder / "run.json").write_text(json.dumps({**old, "generation": "g1", "held_in": {"deposit": ""}}))

    lines = status._folder_lines(two, folder, old, lambda run: (None, None))

    assert lines == [f"{folder}: out of date (recorded with the slices ['deposit'])"]


def test_an_out_of_date_run_switched_to_one_of_the_config_is_read_as_the_new_one(tmp_path: Path, monkeypatch) -> None:
    first = Slice("first", print, keys=("mode",))
    second = Slice("second", print, keys=("mode",))
    toy = Workflow(
        name="toy",
        keys=("mode", "only_first"),
        slices=(first, second),
        reslice=lambda options: (first,) if options.get("only_first") else (first, second),
        device=False,
    )
    root, again, queued, queried = _submitted_once(tmp_path, monkeypatch, toy, {"set": {"only_first": False, "mode": "old"}})
    folder = root / "runs" / "default" / "seed_1"
    (record,) = (folder / "batch").glob("first_0.*.submitted")
    # The config now asks for one slice and another mode: the run on disk is out of date until run again.
    (root / "config.json").write_text(json.dumps({"workflow": "toy", "set": {"only_first": True, "mode": "new"}, "scan": {}}))

    with monkeypatch.context() as patched:
        switched = _switched_on(patched, "read_text", record, again)
        lines = status._lines(toy, root, {})

    assert switched == [record.name]
    assert not any("out of date" in line for line in lines), lines
    assert not any(line.strip().startswith("second ") for line in lines), lines
    assert _slice_line(lines, "first") == "first 0/1 done; submitted [0]"
    assert queried == [("100", "101")]


@pytest.mark.parametrize("filename", ["job_1.seed_1.A.lock", "job_1.lock", "job_1.log"])
def test_status_keeps_earlier_jobs_when_the_folder_moves_before_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, filename: str
) -> None:
    folder, record = _folder(tmp_path, 2)
    record["generation"] = ".seed_1.A"
    (folder / "run.json").write_text(json.dumps(record))
    mark(folder, 0, "deposit").touch()
    target = folder / "batch" / filename
    target.touch()
    is_file = Path.is_file
    aside = folder.with_name("seed_1_old")

    def checked(path: Path) -> bool:
        exists = is_file(path)
        if path == target and exists:
            folder.rename(aside)
        return exists

    monkeypatch.setattr(Path, "is_file", checked)
    states = status.folder_states(CHAIN, folder, record)

    assert (aside / "batch" / filename).exists()
    assert states["deposit"]["done"] == [0]
    assert states["deposit"]["not started"] == [1]


@pytest.mark.parametrize("point", ["default", "x_2", None])
def test_status_continues_when_a_listed_run_moves_before_the_first_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, point: str | None
) -> None:
    folder, record = _folder(tmp_path, 1)
    root = tmp_path / "toy"
    (root / "config.json").write_text(json.dumps({"workflow": "toy", "set": {"x": 1}}))
    (folder / "run.json").write_text(json.dumps({**record, "options": {"x": 1}, "files": {}}))
    mark(folder, 0, "deposit").touch()
    other = folder
    if point:
        other = root / "runs" / point / "seed_2"
        other.mkdir(parents=True)
        (other / "run.json").write_text(json.dumps({**record, "point": "x_2" if point == "x_2" else "", "seed": 2}))

    def move_aside() -> None:
        other.rename(other.with_name(other.name + "_old"))

    switched = _switched_on(monkeypatch, "read_text", other / "run.json", move_aside)

    lines = status._lines(CHAIN, root, {})

    assert switched == ["run.json"]
    if point:
        assert _slice_line(lines, "deposit") == "deposit 1/1 done"
        assert not any("seed_2" in line for line in lines)
    else:
        assert lines == [f"{folder.parent}: not started"]


def test_folder_moved_aside_during_status_reread_does_not_abort(tmp_path: Path, monkeypatch) -> None:
    """Moving a stale seed folder aside between is_file() and read_text() during
    status's post-scan run.json re-check must not abort raser status."""
    toy = Workflow(name="toy", slices=(Slice("first", print),), device=False)
    root, _again, _queued, _queried = _submitted_once(tmp_path, monkeypatch, toy, {"set": {}})
    folder = root / "runs" / "default" / "seed_1"
    run_json = folder / "run.json"
    aside = folder.with_name("seed_1.20261211_120000")
    original_read_text = Path.read_text
    seen_reread = 0

    def hooked_read_text(path: Path, *args: Any, **kwargs: Any) -> str:
        nonlocal seen_reread
        if path == run_json:
            seen_reread += 1
            if seen_reread == 2 and folder.exists():
                folder.rename(aside)
        return original_read_text(path, *args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(Path, "read_text", hooked_read_text)
        lines = status._lines(toy, root, {})

    assert seen_reread == 2
    assert aside.is_dir() and not folder.exists()
    assert _slice_line(lines, "first") == "first 0/1 done; submitted [0]"


@pytest.mark.parametrize(
    ("alive", "expected", "removed"),
    [(False, "failed", True), (True, "submitted", False), (None, "uncertain", False)],
)
def test_shared_submitted_record_reports_all_slices_consistently_in_one_query(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, alive: bool | None, expected: str, removed: bool
) -> None:
    """When one .submitted record covers multiple slices (first, second) and the
    job has left the cluster without a log, removing the dead record while checking
    `first` must not make `second` fall back to `waiting` in the same query."""
    two = Workflow(name="toy", slices=(Slice("first", print), Slice("second", print)), device=False)
    root, _again, queued, queried = _submitted_once(tmp_path, monkeypatch, two, {"set": {}})
    folder = root / "runs" / "default" / "seed_1"
    record = json.loads((folder / "run.json").read_text())
    submitted_files = list((folder / "batch").glob("*.submitted"))
    assert len(submitted_files) == 1
    assert not (folder / "batch" / "job_0.log").exists()

    asked: list[int] = []

    def fake_alive() -> status.scheduler.LiveJobs | None:
        asked.append(1)
        if alive is None:
            return None
        if alive:
            return status.scheduler.LiveJobs(clusters=frozenset(queued), procs=frozenset())
        return status.scheduler.LiveJobs(clusters=frozenset(), procs=frozenset())

    monkeypatch.setattr(status.scheduler, "alive_jobs", fake_alive)
    states = status.folder_states(two, folder, record, ready=lambda piece: True)

    assert states["first"][expected] == [0]
    assert states["second"][expected] == [0]
    assert states["second"]["waiting"] == []
    assert asked == [1]
    assert submitted_files[0].exists() is (not removed)


def test_submitted_scan_is_linear_in_batch_directory_for_status_and_resubmit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both status.folder_states and workflow._not_submitted must scan batch/
    at most once (O(N) entries) instead of re-globbing per job or per slice."""
    import os

    two = Workflow(name="toy", slices=(Slice("first", print), Slice("second", print)), device=False)
    n_jobs = 40
    folder = tmp_path / "toy" / "runs" / "default" / "seed_1"
    batch = folder / "batch"
    batch.mkdir(parents=True)
    generation = ".seed_1.gen0"
    record = {
        "point": "default",
        "seed": 1,
        "jobs": n_jobs,
        "generation": generation,
        "held_in": {"first": "default", "second": "default"},
        "slices": {"first": {}, "second": {}},
        "options": {},
    }
    (folder / "run.json").write_text(json.dumps(record))
    for i in range(n_jobs):
        workflow_module._note_submitted(folder, i, ["first", "second"], str(1000 + i), generation)

    alive_calls: list[int] = []
    live_snapshot = status.scheduler.LiveJobs(
        clusters=frozenset(str(1000 + i) for i in range(n_jobs)),
        procs=frozenset(),
    )

    def counting_alive() -> status.scheduler.LiveJobs:
        alive_calls.append(1)
        return live_snapshot

    monkeypatch.setattr(status.scheduler, "alive_jobs", counting_alive)
    monkeypatch.setattr(workflow_module.scheduler, "alive_jobs", counting_alive)

    real_scandir = os.scandir
    scans: list[int] = []

    class _CountingScandir:
        def __init__(self, inner: Any) -> None:
            self._inner = inner

        def __enter__(self) -> Any:
            entries = list(self._inner.__enter__())
            scans.append(len(entries))
            return iter(entries)

        def __exit__(self, *exc: Any) -> Any:
            return self._inner.__exit__(*exc)

    def counting_scandir(path: Any = ".") -> Any:
        inner = real_scandir(path)
        if Path(path) == batch:
            return _CountingScandir(inner)
        return inner

    monkeypatch.setattr(os, "scandir", counting_scandir)

    states = status.folder_states(two, folder, record, ready=lambda piece: True)
    assert len(states["first"]["submitted"]) == n_jobs
    assert len(states["second"]["submitted"]) == n_jobs
    assert scans == [n_jobs]
    assert len(alive_calls) == 1

    scans.clear()
    alive_calls.clear()
    left = workflow_module._not_submitted(folder, list(range(n_jobs)), ["first", "second"], generation)
    assert left == []
    assert scans == [n_jobs]
    assert len(alive_calls) == 1

    # When every slice is already done, folder_states does not scan batch/ or ask the scheduler at all.
    scans.clear()
    alive_calls.clear()
    for i in range(n_jobs):
        mark(folder, i, "first").touch()
        mark(folder, i, "second").touch()
    done_states = status.folder_states(two, folder, record, ready=lambda piece: True)
    assert len(done_states["first"]["done"]) == n_jobs
    assert len(done_states["second"]["done"]) == n_jobs
    assert scans == []
    assert alive_calls == []


def test_status_refreshes_live_snapshot_when_generation_switches_mid_scan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When a cached LiveJobs snapshot already exists from an earlier folder and a
    concurrent command switches this folder's generation during status inspection,
    _settled must invalidate the cached snapshot before re-reading so the newly
    submitted generation's job is not misclassified as failed."""
    toy = Workflow(name="toy", slices=(Slice("first", print),), device=False)
    root, again, queued, queried = _submitted_once(tmp_path, monkeypatch, toy, {"set": {}})
    folder = root / "runs" / "default" / "seed_1"
    (record,) = (folder / "batch").glob("*.submitted")
    stale_cache: dict[str, status.scheduler.LiveJobs | None] = {
        "live": status.scheduler.LiveJobs(clusters=frozenset(queued), procs=frozenset())
    }

    with monkeypatch.context() as patched:
        switched = _switched_on(patched, "read_text", record, again)
        lines = status._lines(toy, root, {}, live_cache=stale_cache)

    assert switched == [record.name]
    assert _slice_line(lines, "first") == "first 0/1 done; submitted [0]"
    assert queried == [("100", "101")]
    assert len(list((folder / "batch").glob("*.submitted"))) == 1


def test_status_cross_folder_does_not_delete_live_job_submitted_after_initial_query(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A job submitted to a later folder after an earlier folder's alive_jobs()
    query must trigger a refresh on cache miss instead of being deleted as dead."""
    toy = Workflow(name="toy", slices=(Slice("first", print),), device=False)
    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path))
    for var in ("RASER_CLUSTER_JOB", "RASER_RESUBMIT_DEPTH", "RASER_SUBMIT_QUEUE"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(workflow_module, "_commit", lambda: "abc")
    monkeypatch.setattr("raser.supports.seeding.seed_generators", lambda seed: None)
    root = tmp_path / "toy"
    root.mkdir()
    (root / "config.json").write_text(json.dumps({"workflow": "toy", "set": {}, "scan": {}}))

    alive_ids: set[str] = set()
    submitted: list[str] = []
    queries: list[tuple[str, ...]] = []

    def fake_main(*args: Any, **kwargs: Any) -> SimpleNamespace:
        cid = str(100 + len(submitted))
        submitted.append(cid)
        alive_ids.add(cid)
        return SimpleNamespace(job_id=cid)

    def fake_alive() -> status.scheduler.LiveJobs:
        queries.append(tuple(sorted(alive_ids)))
        return status.scheduler.LiveJobs(clusters=frozenset(alive_ids), procs=frozenset())

    monkeypatch.setattr(status.scheduler, "main", fake_main)
    monkeypatch.setattr(status.scheduler, "alive_jobs", fake_alive)

    def run_seed(seed: int) -> None:
        workflow_module.execute(
            toy,
            {
                "jobs": 1,
                "batch": True,
                "mem": 1,
                "seed": seed,
                "dry_run": False,
                "_entry_command_prefix": ("toy",),
                "_argv": ["-b", "toy", "--seed", str(seed)],
            },
        )

    run_seed(1)
    run_seed(2)
    folder2 = root / "runs" / "default" / "seed_2"

    # Steady-state scan across both folders queries the scheduler exactly once.
    queries.clear()
    steady_lines = status._lines(toy, root, {})
    assert len(queries) == 1
    assert steady_lines.count("  first 0/1 done; submitted [0]") == 0  # node suffix present
    assert sum("first 0/1 done; submitted [0]" in line for line in steady_lines) == 2

    # Concurrent new submission to seed_2 right after seed_1 finishes must not be deleted.
    queries.clear()
    original_folder_lines = status._folder_lines

    def submit_seed2_after_seed1(*args: Any, **kwargs: Any) -> list[str]:
        out = original_folder_lines(*args, **kwargs)
        if args[1].name == "seed_1":
            run_seed(2)
        return out

    monkeypatch.setattr(status, "_folder_lines", submit_seed2_after_seed1)
    lines = status._lines(toy, root, {})

    kept = [json.loads(p.read_text())["job"] for p in (folder2 / "batch").glob("*.submitted")]
    assert kept == ["102"]
    assert sum("first 0/1 done; submitted [0]" in line for line in lines) == 2
    assert len(queries) == 2


def test_status_same_folder_does_not_delete_live_replacement_written_after_first_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Replacing index 1's record under the folder lock after index 0 queried
    alive_jobs() must not delete the newly submitted live record."""
    toy = Workflow(name="toy", slices=(Slice("first", print),), device=False)
    folder = tmp_path / "toy" / "runs" / "default" / "seed_1"
    (folder / "batch").mkdir(parents=True)
    record = {"run_id": "r", "point": "", "jobs": 2, "seed": 1, "held_in": {"first": ""}}
    (folder / "run.json").write_text(json.dumps(record))
    workflow_module._note_submitted(folder, 0, ["first"], "200", None, "r")
    workflow_module._note_submitted(folder, 1, ["first"], "201", None, "r")

    alive_ids = {"200"}
    monkeypatch.setattr(
        status.scheduler,
        "alive_jobs",
        lambda: status.scheduler.LiveJobs(clusters=frozenset(alive_ids), procs=frozenset()),
    )
    original_on_cluster = status._on_cluster

    def replace_index1_after_index0(*args: Any, **kwargs: Any) -> str | None:
        result = original_on_cluster(*args, **kwargs)
        if args[1] == 0:
            with workflow_module._lock(workflow_module._folder_lock(folder), folder):
                workflow_module._note_submitted(folder, 1, ["first"], "202", None, "r")
                alive_ids.add("202")
        return result

    monkeypatch.setattr(status, "_on_cluster", replace_index1_after_index0)
    states = status.folder_states(toy, folder, record)

    assert states["first"]["submitted"] == [0, 1]
    assert sorted(
        json.loads(p.read_text())["job"] for p in (folder / "batch").glob("*.submitted")
    ) == ["200", "202"]


# Deliberate change: a run that config.json no longer asks for, or a field it
# finished reading, looked up with the device config.json names now, which
# may be another device that has not the files the old one named.
def test_runs_of_another_device_are_listed_with_the_field_they_recorded_and_no_field_is_looked_up(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    looked: list[dict] = []

    def ready(options, files):
        looked.append(options)
        raise FileNotFoundError(
            "Cannot find other/grids/3d_column_series.msh, named by other/device.json"
        )

    chain = Workflow(
        name="toy",
        keys=("x",),
        slices=(
            Slice("deposit", print),
            Slice("field", print, shared=Shared(ready=ready, start=lambda *a: None)),
            Slice("current", print),
        ),
        device=False,
    )
    monkeypatch.setitem(WORKFLOWS, "toy", chain)
    monkeypatch.chdir(tmp_path)
    experiments = []
    for name in ("a", "b"):
        root = _experiment(tmp_path / "dev" / name)
        (root / "config.json").write_text(
            json.dumps({"workflow": "toy", "scan": {"x": [2]}})
        )
        record = _record(74, "", 1)
        record["slices"]["field"] = record["slices"]["current"] = {
            **record["slices"]["deposit"],
            "shared": {"field": "A"},
        }
        old = _run(root / "runs" / "default" / "seed_74", record)
        for piece in ("deposit", "field", "current"):
            mark(old, 0, piece).touch()
        done = _record(22, "x_2", 1, x=2)
        done["slices"]["field"] = done["slices"]["current"] = {
            **done["slices"]["deposit"],
            "shared": {"field": "B"},
        }
        now = _run(root / "runs" / "x_2" / "seed_22", done)
        for piece in ("deposit", "field", "current"):
            mark(now, 0, piece).touch()
        experiments.append((old, now))

    for target in (tmp_path / "dev" / "a", tmp_path / "dev"):
        capsys.readouterr()
        assert status.run({"experiment": str(target), "_components_of": {}}) == 0
        lines = capsys.readouterr().out.splitlines()
        for old, now in experiments[: 1 if target.name == "a" else 2]:
            assert f"{old}: not in this config" in lines
            assert _nodes_in(lines, old)["field"] == "A"
            assert _nodes_in(lines, now)["field"] == "B"
            assert lines[lines.index(f"{old}: not in this config") + 2].split()[:2] == [
                "field",
                "1/1",
            ]
    assert looked == []


# Deliberate change: a run that read its field to the end without recording
# the node of it, as one of an older raser, looked the field up with the
# device config.json names now, which may be another json of the same
# content beside another mesh or beside none.
@pytest.mark.parametrize("legacy", ["no shared", "no axes and no shared"])
@pytest.mark.parametrize("now", ["another mesh", "no mesh"])
def test_a_finished_field_a_run_did_not_record_is_not_looked_up_with_the_device_of_now(
    tmp_path: Path, monkeypatch, capsys, legacy: str, now: str
) -> None:
    looked: list[dict] = []

    def ready(options, files):
        looked.append(options)
        if options["x"] == 3:
            return tmp_path / "nodes" / "C3"  # the field of the point not run to the end
        if now == "no mesh":
            raise FileNotFoundError("Cannot find other/grids/3d_column_series.msh, named by other/copy.json")
        return tmp_path / "nodes" / "N2"  # the field of the other mesh

    chain = Workflow(
        name="toy",
        keys=("x",),
        slices=(
            Slice("deposit", print),
            Slice("field", print, shared=Shared(ready=ready, start=lambda *a: None)),
            Slice("current", print),
        ),
        device=False,
    )
    monkeypatch.setitem(WORKFLOWS, "toy", chain)
    monkeypatch.chdir(tmp_path)
    experiments = []
    for name in ("a", "b"):
        root = _experiment(tmp_path / "dev" / name)
        (root / "config.json").write_text(json.dumps({"workflow": "toy", "scan": {"x": [2, 3]}}))
        record = _record(22, "x_2", 1, x=2)
        if legacy != "no shared":
            record["slices"] = dict.fromkeys(record["slices"], {"options": {"x": 2}, "files": {}})
        done = _run(root / "runs" / "x_2" / "seed_22", record)
        for piece in ("deposit", "field", "current"):
            mark(done, 0, piece).touch()
        going = _run(root / "runs" / "x_3" / "seed_33", _record(33, "x_3", 1, x=3))
        mark(going, 0, "deposit").touch()
        experiments.append((done, going))

    for target in (tmp_path / "dev" / "a", tmp_path / "dev"):
        looked.clear()
        capsys.readouterr()
        assert status.run({"experiment": str(target), "_components_of": {}}) == 0
        lines = capsys.readouterr().out.splitlines()
        shown = experiments[: 1 if target.name == "a" else 2]
        assert [line for line in lines if not line.startswith("  ")] == [
            f"{folder}:" for pair in shown for folder in pair
        ]
        for done, going in shown:
            assert "field" not in _nodes_in(lines, done)
            assert _nodes_in(lines, going)["field"] == "C3"
            assert lines[lines.index(f"{done}:") + 2].split()[:2] == ["field", "1/1"]
        assert looked and all(options["x"] == 3 for options in looked)

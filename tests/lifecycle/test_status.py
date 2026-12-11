from __future__ import annotations

import json
from pathlib import Path

import pytest

from raser.lifecycle import status
from raser.lifecycle import workflow as workflow_module
from raser.lifecycle.slices import Shared
from raser.lifecycle.slices import Slice
from raser.lifecycle.slices import mark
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
    for i, job in enumerate(("100", "101", "102")):
        (folder / "batch" / f"deposit_{i}.submitted").write_text(json.dumps({"job": job}))
    monkeypatch.setattr(status.scheduler, "job_alive", lambda job: {"100": True, "101": False, "102": None}[job])

    states = status.folder_states(CHAIN, folder, record, ready=lambda piece: True)

    assert states["deposit"]["submitted"] == [0]
    assert states["deposit"]["failed"] == [1] and not (folder / "batch" / "deposit_1.submitted").exists()
    assert states["deposit"]["uncertain"] == [2] and (folder / "batch" / "deposit_2.submitted").exists()


def test_a_submitted_record_that_goes_while_status_reads_it_leaves_its_job_in_its_own_state(
    tmp_path: Path, monkeypatch
) -> None:
    folder, record = _folder(tmp_path, 2)
    for i in (0, 1):
        (folder / "batch" / f"deposit_{i}.submitted").write_text(json.dumps({"job": str(100 + i)}))
    monkeypatch.setattr(status.scheduler, "job_alive", lambda job: True)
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

    lines = status._folder_lines(CHAIN, folder, record, None, lambda piece: True)

    assert lines == [f"{folder}: out of date (recorded with the slices ['currents', 'deposits', 'field'])"]


def _experiment(folder: Path, name: str = "toy") -> Path:
    folder.mkdir(parents=True)
    (folder / "config.json").write_text(json.dumps({"workflow": name}))
    return folder.resolve()


# Deliberate changes: a project folder taken as an experiment itself, only the
# first experiment of a project listed, the folder inside an experiment listed too.
def test_a_project_folder_or_a_device_names_every_experiment_of_the_project(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("RASER_WORK_PATH", str(tmp_path / "work"))
    monkeypatch.chdir(tmp_path)
    signal = _experiment(tmp_path / "work" / "dev" / "signal")
    laser = _experiment(tmp_path / "work" / "dev" / "tct" / "top", "tct top")
    _experiment(signal / "analysis")  # a folder with a config.json inside an experiment

    assert status.experiments("work/dev/signal") == [signal]
    assert status.experiments("work/dev") == [signal, laser]
    assert status.experiments("dev") == [signal, laser]  # a device under the work folder
    monkeypatch.chdir(signal)
    assert status.experiments(".") == [signal]


# Deliberate change: the missing config.json opened, a traceback of FileNotFoundError.
def test_a_path_that_names_no_experiment_is_told_in_one_line(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("RASER_WORK_PATH", str(tmp_path / "work"))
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

    lines = status._folder_lines(long, folder, record, None, lambda piece: True)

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

    lines = status._folder_lines(CHAIN, folder, record, None, lambda piece: f"/fields/{piece.name}_node")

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

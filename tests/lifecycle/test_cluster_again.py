from __future__ import annotations

import errno
import importlib
import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from raser.lifecycle import scheduler
from raser.lifecycle import slices
from raser.lifecycle import workflow
from raser.lifecycle.slices import Shared
from raser.lifecycle.slices import Slice
from raser.lifecycle.workflow import Workflow
from raser.lifecycle.workflow import execute

TOY = Workflow(
    name="toy",
    slices=(Slice("first", lambda options: None), Slice("second", lambda options: None)),
    device=False,
)


@pytest.fixture
def cluster(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Jobs submitted to a cluster that names them 100, 101, ...; nothing runs them."""
    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path))
    monkeypatch.delenv("RASER_CLUSTER_JOB", raising=False)
    monkeypatch.delenv("RASER_RESUBMIT_DEPTH", raising=False)
    monkeypatch.delenv("RASER_SUBMIT_QUEUE", raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(workflow, "_commit", lambda: "abc")
    monkeypatch.setattr("raser.supports.seeding.seed_generators", lambda seed: None)
    for name in ("toy", "shared"):  # the experiments of this file, every setting in config.json
        (tmp_path / name).mkdir(parents=True)
        (tmp_path / name / "config.json").write_text(
            json.dumps({"workflow": name, "set": {}, "scan": {}})
        )
    submitted: list[str] = []
    field_job: dict[str, Any] = {}
    live_clusters: set[str] = set()
    live_procs: set[str] = set()
    next_cluster = [100]

    def main(destination, command, mem, is_test=False):
        submitted.append(command[-1])
        if "--run-id" in command:
            field_job.update(
                job_dir=command[command.index("--job-dir") + 1],
                run_id=command[command.index("--run-id") + 1],
                job_index=int(command[-1]),
            )
        job_id = str(next_cluster[0])
        next_cluster[0] += 1
        live_clusters.add(job_id)
        return SimpleNamespace(job_id=job_id)

    def main_batch(destination, shared_command, indices, mem, is_test=False):
        cluster_id = str(next_cluster[0])
        next_cluster[0] += 1
        live_clusters.add(cluster_id)
        job_ids: dict[int, str] = {}
        for pos, idx in enumerate(indices):
            submitted.append(str(idx))
            proc_id = f"{cluster_id}.{pos}"
            live_procs.add(proc_id)
            job_ids[idx] = proc_id
        return SimpleNamespace(job_ids=job_ids)

    def live() -> scheduler.LiveJobs:
        return scheduler.LiveJobs(
            clusters=frozenset(live_clusters),
            procs=frozenset(live_procs),
        )

    monkeypatch.setattr(scheduler, "main", main)
    monkeypatch.setattr(scheduler, "main_batch", main_batch)
    return {
        "submitted": submitted,
        "folder": tmp_path / "toy" / "runs" / "default" / "seed_1",
        "field_job": field_job,
        "live": live,
        "live_clusters": live_clusters,
        "live_procs": live_procs,
    }


def _kwargs(**given: Any) -> dict[str, Any]:
    kwargs: dict[str, Any] = {"jobs": 2, "batch": True, "mem": 1, "seed": 1, "dry_run": False}
    kwargs.update(_entry_command_prefix=("toy",), _argv=["-b", "toy", "-s", "2", "--seed", "1"])
    return {**kwargs, **given}


def test_a_record_cut_short_by_a_kill_is_not_left_and_the_job_is_submitted_at_the_next_command(
    cluster: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    def killed(*args):
        raise KeyboardInterrupt

    with monkeypatch.context() as patched:
        patched.setattr(workflow.time, "strftime", killed)
        with pytest.raises(KeyboardInterrupt):
            execute(TOY, _kwargs(jobs=1, _argv=["-b", "toy", "--seed", "1"]))

    assert list((cluster["folder"] / "batch").glob("*.submitted*")) == []
    cluster["submitted"].clear()
    execute(TOY, _kwargs(jobs=1, _argv=["-b", "toy", "--seed", "1"]))
    assert cluster["submitted"] == ["0"]


def test_a_job_submitted_is_recorded_for_each_of_its_slices_with_its_name_on_the_cluster(cluster: dict[str, Any]) -> None:
    execute(TOY, _kwargs())

    batch = cluster["folder"] / "batch"
    generation = json.loads((cluster["folder"] / "run.json").read_text())["generation"]
    assert cluster["submitted"] == ["0", "1"]
    rec1 = json.loads((batch / f"first_1.{generation}.submitted").read_text())
    assert rec1["job"] == "100.1"
    assert rec1["slices"] == ["first", "second"]
    assert sorted(path.name for path in batch.glob("*.submitted")) == [
        f"first_{index}.{generation}.submitted" for index in (0, 1)
    ]


def test_disjoint_partial_submissions_keep_separate_records_and_cover_each_slice(
    cluster: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from raser.lifecycle import status

    folder = cluster["folder"]
    execute(TOY, _kwargs(until="first", jobs=1))
    generation = json.loads((folder / "run.json").read_text())["generation"]
    workflow._note_submitted(folder, 0, ["second"], "200", generation)

    batch = folder / "batch"
    assert sorted(path.name for path in batch.glob("*.submitted")) == [
        f"first_0.{generation}.submitted",
        f"second_0.{generation}.submitted",
    ]
    monkeypatch.setattr(
        scheduler,
        "alive_jobs",
        lambda: scheduler.LiveJobs(
            clusters=frozenset(cluster["live_clusters"] | {"200"}),
            procs=frozenset(cluster["live_procs"]),
        ),
    )
    assert status._on_cluster(folder, 0, "first", generation, {}) == "submitted"
    assert status._on_cluster(folder, 0, "second", generation, {}) == "submitted"
    assert workflow._not_submitted(folder, [0], ["second"], generation) == []


@pytest.mark.parametrize(("alive", "again"), [(True, []), (False, ["0", "1"]), (None, [])])
def test_a_job_submitted_already_is_submitted_again_only_when_the_cluster_no_more_holds_it(
    cluster: dict[str, Any], monkeypatch: pytest.MonkeyPatch, alive: bool | None, again: list[str]
) -> None:
    execute(TOY, _kwargs())
    generation = json.loads((cluster["folder"] / "run.json").read_text())["generation"]
    cluster["submitted"].clear()
    monkeypatch.setattr(
        scheduler,
        "alive_jobs",
        lambda: (
            cluster["live"]()
            if alive is True
            else (
                scheduler.LiveJobs(clusters=frozenset(), procs=frozenset())
                if alive is False
                else None
            )
        ),
    )

    execute(TOY, _kwargs(seed_folder="seed_1", generation=generation))  # the command again in its generation

    assert cluster["submitted"] == again
    assert workflow._submitted(cluster["folder"], 0, "first", generation).exists()  # recorded anew, or kept


def test_on_the_cluster_a_command_started_again_submits_only_what_was_never_submitted(
    cluster: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    execute(TOY, _kwargs())
    generation = json.loads((cluster["folder"] / "run.json").read_text())["generation"]
    workflow._submitted(cluster["folder"], 1, "first", generation).unlink()
    cluster["submitted"].clear()
    monkeypatch.setenv("RASER_CLUSTER_JOB", "1")
    monkeypatch.setattr(scheduler, "alive_jobs", lambda: pytest.fail("asked the scheduler"))

    execute(TOY, _kwargs(seed_folder="seed_1", generation=generation))  # as a job starts it again

    assert cluster["submitted"] == ["1"]


def _job(cluster: dict[str, Any], monkeypatch: pytest.MonkeyPatch, flow: Workflow = TOY) -> list[list[str]]:
    """Run job 0 of the seed folder here as the cluster would; the commands it starts again."""
    started: list[list[str]] = []
    monkeypatch.setattr(
        workflow.subprocess, "run", lambda words, **kwargs: started.append([*words[3:], kwargs["env"]["RASER_RESUBMIT_DEPTH"]])
    )
    generation = json.loads((cluster["folder"] / "run.json").read_text())["generation"]  # the one it was submitted for
    workflow._run_job(flow, {"job_dir": str(cluster["folder"]), "job_index": 0, "job_slices": "first,second", "generation": generation})
    return started


def test_a_job_on_the_cluster_that_made_progress_starts_the_command_again_in_its_seed_folder(
    cluster: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scanned = Workflow(
        name="toy",
        keys=("b",),
        slices=(
            Slice("first", lambda options: None),
            Slice("second", lambda options: None, keys=("b",), needs=("first",)),
        ),
        device=False,
    )
    (tmp_path / "toy" / "config.json").write_text(json.dumps({"workflow": "toy", "set": {}, "scan": {"b": [1, 2]}}))
    execute(scanned, _kwargs())
    monkeypatch.setenv("RASER_CLUSTER_JOB", "1")
    monkeypatch.setenv("RASER_RESUBMIT_DEPTH", "1")

    holder = tmp_path / "toy" / "runs" / "default" / "seed_1"
    generation = json.loads((holder / "run.json").read_text())["generation"]
    started: list[list[str]] = []
    monkeypatch.setattr(
        workflow.subprocess,
        "run",
        lambda words, **kwargs: started.append([*words[3:], kwargs["env"]["RASER_RESUBMIT_DEPTH"]]),
    )
    workflow._run_job(scanned, {"job_dir": str(holder), "job_index": 0, "job_slices": "first", "generation": generation})

    # in the seed folder and in the generation of the views of its run
    assert generation.startswith(".seed_1.")
    assert started == [["-b", "toy", "-s", "2", "--seed", "1", "--seed-folder", "seed_1", "--generation", generation, "2"]]
    assert not list((holder / "batch").glob(f"*_0.{generation}.submitted"))  # done: the record goes


def test_independent_point_jobs_do_not_restart_the_cli_or_scan_history_when_no_point_is_complete(
    cluster: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raser.stages import analysis as stage_analysis
    from raser_app.pimg import analysis as pimg_analysis

    # Imported by name: mypy run on tests/ takes tests/raser_bench/telescope for the package.
    tel_analysis = importlib.import_module("raser_bench.telescope.analysis")

    execute(TOY, _kwargs())
    record = json.loads((cluster["folder"] / "run.json").read_text())
    assert "command" not in record
    monkeypatch.setenv("RASER_CLUSTER_JOB", "1")
    assert _job(cluster, monkeypatch) == []

    # Returning before jobs_of_points when complete_points is empty avoids scanning history.
    for mod in (stage_analysis, tel_analysis, pimg_analysis):
        monkeypatch.setattr(mod, "complete_points", lambda root, gen: [])
        monkeypatch.setattr(
            mod,
            "jobs_of_points",
            lambda *a, **k: pytest.fail(f"{mod.__name__} called jobs_of_points with no complete points"),
        )
    monkeypatch.setattr(tel_analysis, "settings_of", lambda root: 0)
    monkeypatch.setattr(pimg_analysis, "settings_of", lambda root: (1.0, 0))
    stage_analysis.collect(tmp_path / "toy", record["generation"])
    tel_analysis.collect(tmp_path / "toy", record["generation"])
    pimg_analysis.collect(tmp_path / "toy", record["generation"])


def test_a_job_without_progress_or_too_deep_does_not_start_the_command_again(
    cluster: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    execute(TOY, _kwargs())
    monkeypatch.setenv("RASER_CLUSTER_JOB", "1")
    monkeypatch.setenv("RASER_RESUBMIT_DEPTH", "2")  # as many as the slices
    assert _job(cluster, monkeypatch) == []

    monkeypatch.setenv("RASER_RESUBMIT_DEPTH", "0")
    assert _job(cluster, monkeypatch) == []  # its marks are there already: no progress


def test_going_on_in_a_seed_folder_named_by_its_time_makes_no_new_one(
    cluster: dict[str, Any], tmp_path: Path
) -> None:
    argv = ["-b", "toy", "-s", "2"]
    execute(TOY, _kwargs(seed=None, _argv=argv))
    (label,) = [path.name for path in (tmp_path / "toy" / "runs" / "default").iterdir() if path.is_dir()]
    drawn = json.loads((tmp_path / "toy" / "runs" / "default" / label / "run.json").read_text())["seed"]

    execute(TOY, _kwargs(seed=None, seed_folder=label, _argv=[*argv, "--seed-folder", label]))

    assert [path.name for path in (tmp_path / "toy" / "runs" / "default").iterdir() if path.is_dir()] == [label]
    assert json.loads((tmp_path / "toy" / "runs" / "default" / label / "run.json").read_text())["seed"] == drawn


def test_through_the_queue_of_the_host_nothing_is_recorded_and_the_command_says_so(
    cluster: dict[str, Any], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("RASER_SUBMIT_QUEUE", "queue.txt")
    monkeypatch.setattr(
        scheduler,
        "main_batch",
        lambda destination, shared_command, indices, mem, is_test=False: SimpleNamespace(
            job_ids={idx: None for idx in indices}
        ),
    )

    execute(TOY, _kwargs())

    assert "is not started again by itself" in capsys.readouterr().out
    assert not list((cluster["folder"] / "batch").glob("*.submitted"))
    monkeypatch.setenv("RASER_CLUSTER_JOB", "1")
    assert _job(cluster, monkeypatch) == []  # its job, done, starts nothing


def test_a_command_started_again_that_finds_its_folders_held_is_tried_again(
    cluster: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scanned = Workflow(
        name="toy",
        keys=("b",),
        slices=(
            Slice("first", lambda options: None),
            Slice("second", lambda options: None, keys=("b",), needs=("first",)),
        ),
        device=False,
    )
    (tmp_path / "toy" / "config.json").write_text(json.dumps({"workflow": "toy", "set": {}, "scan": {"b": [1, 2]}}))
    execute(scanned, _kwargs())
    monkeypatch.setenv("RASER_CLUSTER_JOB", "1")
    monkeypatch.setattr(workflow, "_PAUSE", 0)
    codes = iter([1, 1, 0])
    tries: list[int] = []

    def run(words, **kwargs):
        tries.append(1)
        return SimpleNamespace(returncode=next(codes))

    monkeypatch.setattr(workflow.subprocess, "run", run)

    holder = tmp_path / "toy" / "runs" / "default" / "seed_1"
    generation = json.loads((holder / "run.json").read_text())["generation"]
    workflow._run_job(scanned, {"job_dir": str(holder), "job_index": 0, "job_slices": "first", "generation": generation})

    assert len(tries) == 3


def test_each_seed_folder_named_by_its_time_gives_back_the_seed_drawn_for_it(
    cluster: dict[str, Any], tmp_path: Path
) -> None:
    for _ in range(2):
        execute(TOY, _kwargs(seed=None, _argv=["-b", "toy", "-s", "2"]))
    runs = tmp_path / "toy" / "runs" / "default"
    drawn = {path.name: json.loads((path / "run.json").read_text())["seed"] for path in runs.iterdir() if path.is_dir()}

    assert len(drawn) == 2 and len(set(drawn.values())) == 2
    assert {label: workflow._seed_of(tmp_path / "toy", label) for label in drawn} == drawn


FIELD = Workflow(name="shared", job=lambda options: None, device=False, seeds=False)
WAITER = {
    "command": ["-b", "signal", "D", "-s", "2"],
    "cwd": "/work",
    "seed_folder": "2026_1118_120000",
    "generation": ".2026_1118_120000.20261118_120000_abcdef",
}
GOING_ON = ["--seed-folder", "2026_1118_120000", "--generation", ".2026_1118_120000.20261118_120000_abcdef"]


def _field_kwargs(**given: Any) -> dict[str, Any]:
    return {**_kwargs(jobs=None, seed=None, _argv=["-b", "shared"]), **given}


def test_the_commands_that_wait_for_a_shared_job_are_listed_once_each_in_its_run_json(
    cluster: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(scheduler, "alive_jobs", cluster["live"])
    other = {**WAITER, "seed_folder": "seed_3"}
    for waiting in (WAITER, WAITER, other):
        execute(FIELD, _field_kwargs(_waiting=waiting))

    assert json.loads((tmp_path / "shared" / "runs" / "default" / "run.json").read_text())["waiting"] == [WAITER, other]


@pytest.mark.parametrize("fails", [False, True])
def test_a_shared_job_done_starts_the_commands_that_wait_for_it_and_not_itself(
    cluster: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fails: bool
) -> None:
    execute(FIELD, _field_kwargs(_waiting=WAITER))
    monkeypatch.setenv("RASER_CLUSTER_JOB", "1")
    started: list[tuple[list[str], str]] = []
    monkeypatch.setattr(workflow.subprocess, "run", lambda words, **kwargs: started.append((words[3:], kwargs["cwd"])))

    def job(options: dict[str, Any]) -> None:
        if fails:
            raise RuntimeError("the solve did not converge")

    if fails:
        with pytest.raises(RuntimeError):
            workflow._run_job(replace(FIELD, job=job), cluster["field_job"])
    else:
        workflow._run_job(replace(FIELD, job=job), cluster["field_job"])

    waiting = json.loads((tmp_path / "shared" / "runs" / "default" / "run.json").read_text()).get("waiting", [])
    if fails:
        assert started == [] and waiting == [WAITER]  # the next solve still has them
    else:
        assert started == [([*WAITER["command"], *GOING_ON], "/work")]
        assert waiting == []


def test_status_names_the_commands_that_wait_for_a_shared_job(cluster: dict[str, Any], tmp_path: Path) -> None:
    from raser.lifecycle import status

    execute(FIELD, _field_kwargs(_waiting=WAITER))
    record = json.loads((tmp_path / "shared" / "runs" / "default" / "run.json").read_text())

    lines = status._folder_lines(FIELD, tmp_path / "shared" / "runs" / "default", record, lambda run: (None, None))

    assert "  waited for by: (in /work) raser -b signal D -s 2 " + " ".join(GOING_ON) in lines


def test_status_says_why_a_shared_slice_that_is_waited_for_cannot_be_made(cluster: dict[str, Any], tmp_path: Path) -> None:
    from raser.lifecycle import status

    shared = Shared(
        ready=lambda options, files: None,
        start=lambda kwargs, options, files: None,
        refused=lambda options, files: "it stopped at 48 V",
    )
    waits = replace(TOY, slices=(Slice("first", lambda options: None, shared=shared), TOY.slices[1]))
    execute(TOY, _kwargs(jobs=1))
    root = tmp_path / "toy"

    lines = status._lines(waits, root, {})

    assert [line.split("; ")[-1] for line in lines if line.startswith("  first")] == ["waiting [0]: it stopped at 48 V"]


def test_a_seed_folder_whose_jobs_all_wait_records_the_command_that_goes_on_in_it(
    cluster: dict[str, Any], tmp_path: Path
) -> None:
    unready = Shared(ready=lambda options, files: None, start=lambda kwargs, options, files: None)
    toy = Workflow(
        name="toy",
        slices=(Slice("first", lambda options: None, shared=unready), Slice("second", lambda options: None)),
        device=False,
    )

    # The jobs wait for a field this command starts: no point fails, the field starts them again.
    execute(toy, _kwargs(seed=None, _argv=["-b", "toy", "-s", "2"]))

    (record,) = [json.loads(path.read_text()) for path in (tmp_path / "toy" / "runs").glob("*/*/run.json")]
    assert record["jobs"] == 2 and record.get("generation") and "command" not in record and cluster["submitted"] == []


def _tree(place: Path) -> dict[str, str]:
    """Every path under `place` and where its link points, without following links."""
    found = {}
    for folder, folders, files in os.walk(place):
        for name in folders + files:
            path = os.path.join(folder, name)
            found[os.path.relpath(path, place)] = os.readlink(path) if os.path.islink(path) else ""
    return found


def test_a_late_job_of_a_run_a_newer_command_took_over_links_nothing_and_starts_nothing(
    cluster: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    folder, points = cluster["folder"], tmp_path / "toy" / ".views"
    execute(TOY, _kwargs(jobs=1, _argv=["-b", "toy", "-s", "1", "--seed", "1"]))
    old = (folder / "run.json").read_text()
    execute(TOY, _kwargs(jobs=2, _argv=["-b", "toy", "-s", "2", "--seed", "1"]))
    new = (folder / "run.json").read_text()
    older, newer = json.loads(old)["generation"], json.loads(new)["generation"]
    assert older != newer and os.readlink(points / ".seed_1") == newer
    trees = {older: _tree(points / older), newer: _tree(points / newer)}

    def first(options: dict[str, Any]) -> None:
        (folder / "run.json").write_text(new)  # the newer command takes the seed folder over meanwhile

    late = replace(TOY, slices=(replace(TOY.slices[0], run=first), TOY.slices[1]))
    (folder / "run.json").write_text(old)  # the run.json the late job read when it began
    monkeypatch.setenv("RASER_CLUSTER_JOB", "1")
    monkeypatch.setenv("RASER_RESUBMIT_DEPTH", "1")

    started = _job(cluster, monkeypatch, late)

    assert {name: _tree(points / name) for name in trees} == trees  # neither generation got a link of it
    assert not os.path.lexists(points / "current")
    assert started == []  # the jobs of the newer run start it again


def test_on_the_cluster_the_job_that_ends_last_publishes_the_run_and_an_earlier_one_does_not(
    cluster: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    folder, points = cluster["folder"], tmp_path / "toy" / ".views"
    execute(TOY, _kwargs())
    generation = json.loads((folder / "run.json").read_text())["generation"]
    monkeypatch.setenv("RASER_CLUSTER_JOB", "1")
    monkeypatch.setattr(workflow.subprocess, "run", lambda words, **kwargs: None)

    workflow._run_job(TOY, {"job_dir": str(folder), "job_index": 1, "job_slices": "first,second", "generation": generation})
    assert not os.path.lexists(
        points / "current"
    )  # job 0 still runs: nothing half done is shown
    workflow._run_job(TOY, {"job_dir": str(folder), "job_index": 0, "job_slices": "first,second", "generation": generation})

    assert os.readlink(points / "current") == generation
    assert sorted(json.loads((tmp_path / "toy" / "points.json").read_text())) == ["default"]
    assert sorted(os.listdir(points.parent / "second")) == ["0", "1"]


def test_two_jobs_on_the_cluster_that_end_together_publish_the_run_once_both_are_done(
    cluster: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    folder, points = cluster["folder"], tmp_path / "toy" / ".views"
    execute(TOY, _kwargs())
    generation = json.loads((folder / "run.json").read_text())["generation"]
    monkeypatch.setenv("RASER_CLUSTER_JOB", "1")
    monkeypatch.setattr(workflow.subprocess, "run", lambda words, **kwargs: None)
    # both jobs have written their marks before either looks whether the run is whole
    both = threading.Barrier(2, timeout=30)
    start_again = workflow._start_again

    def after_the_marks(*given: Any, **named: Any) -> None:
        both.wait()
        start_again(*given, **named)

    monkeypatch.setattr(workflow, "_start_again", after_the_marks)
    published: list[bool] = []
    publish = workflow.publish_latest

    def noted(*given: Any, **named: Any) -> bool:
        published.append(publish(*given, **named))
        return published[-1]

    monkeypatch.setattr(workflow, "publish_latest", noted)
    failures: list[BaseException] = []

    def job(index: int) -> None:
        try:
            workflow._run_job(
                TOY, {"job_dir": str(folder), "job_index": index, "job_slices": "first,second", "generation": generation}
            )
        except BaseException as error:  # noqa: BLE001 - told by the test below
            failures.append(error)

    threads = [threading.Thread(target=job, args=(index,)) for index in (0, 1)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert failures == []
    assert published == [True, True]  # neither gave up
    assert os.readlink(points / "current") == generation


def test_a_job_is_submitted_for_the_generation_of_its_run(cluster: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    batches: list[tuple[list[str], list[int]]] = []

    def main_batch(destination: Any, shared_command: Any, indices: Any, mem: Any, is_test: bool = False) -> SimpleNamespace:
        batches.append((list(shared_command), list(indices)))
        return SimpleNamespace(job_ids={idx: f"100.{pos}" for pos, idx in enumerate(indices)})

    monkeypatch.setattr(scheduler, "main_batch", main_batch)
    execute(TOY, _kwargs())
    generation = json.loads((cluster["folder"] / "run.json").read_text())["generation"]

    assert len(batches) == 1
    shared_command, indices = batches[0]
    assert indices == [0, 1]
    assert shared_command[shared_command.index("--generation") + 1] == generation


@pytest.mark.parametrize("jobs", [1, 2])
def test_a_queued_job_that_starts_after_a_newer_command_of_its_label_does_nothing(
    cluster: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str], jobs: int
) -> None:
    # job 1 of a run of two jobs waits in the queue; the same seed label runs
    # again with `jobs` jobs, and that run is published before job 1 starts
    folder, points = cluster["folder"], tmp_path / "toy" / ".views"
    execute(TOY, _kwargs())
    older = json.loads((folder / "run.json").read_text())["generation"]
    execute(TOY, _kwargs(jobs=jobs, _argv=["-b", "toy", "-s", str(jobs), "--seed", "1"]))
    newer = json.loads((folder / "run.json").read_text())["generation"]
    monkeypatch.setenv("RASER_CLUSTER_JOB", "1")
    started: list[Any] = []
    monkeypatch.setattr(workflow.subprocess, "run", lambda words, **kwargs: started.append(words))
    for index in range(jobs):
        workflow._run_job(TOY, {"job_dir": str(folder), "job_index": index, "job_slices": "first,second", "generation": newer})
    assert os.readlink(points / "current") == newer
    trees = {name: _tree(points / name) for name in (older, newer) if (points / name).is_dir()}
    started.clear()

    workflow._run_job(TOY, {"job_dir": str(folder), "job_index": 1, "job_slices": "first,second", "generation": older})

    assert "the job does nothing" in capsys.readouterr().out
    assert {name: _tree(points / name) for name in trees} == trees
    assert os.readlink(points / "current") == newer
    assert started == []
    if jobs == 1:
        assert (points.parent / "second" / "node.json").is_file()
        assert not (points.parent / "second" / "1").exists()
    else:
        assert sorted(os.listdir(points.parent / "second")) == [
            str(index) for index in range(jobs)
        ]


def test_a_job_the_table_of_its_generation_does_not_list_does_nothing(
    cluster: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    folder, points = cluster["folder"], tmp_path / "toy" / ".views"
    execute(TOY, _kwargs(jobs=1, _argv=["-b", "toy", "-s", "1", "--seed", "1"]))
    generation = json.loads((folder / "run.json").read_text())["generation"]
    monkeypatch.setenv("RASER_CLUSTER_JOB", "1")
    monkeypatch.setattr(workflow.subprocess, "run", lambda words, **kwargs: pytest.fail("started a command"))
    before = _tree(points / generation)

    workflow._run_job(TOY, {"job_dir": str(folder), "job_index": 1, "job_slices": "first,second", "generation": generation})

    assert _tree(points / generation) == before
    assert not workflow._done(folder, 1).exists()


def test_a_command_that_waits_from_before_the_generations_is_not_started(
    cluster: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    older = {key: value for key, value in WAITER.items() if key != "generation"}
    execute(FIELD, _field_kwargs(_waiting=older))
    monkeypatch.setenv("RASER_CLUSTER_JOB", "1")
    monkeypatch.setattr(workflow.subprocess, "run", lambda words, **kwargs: pytest.fail("started a command"))

    workflow._run_job(FIELD, cluster["field_job"])

    assert "it waits from before the generations of the views; run it again" in capsys.readouterr().out


def test_a_run_whose_field_is_made_meanwhile_lists_the_nodes_that_read_it_and_is_published(
    cluster: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    field = tmp_path / "work" / "field" / "nodes" / "abc"
    made: dict[str, Path | None] = {"field": None}
    shared = Shared(
        ready=lambda options, files: made["field"],
        start=lambda kwargs, options, files: None,  # on the cluster: the jobs wait for it
        stamp=lambda options, files: None if made["field"] is None else "abc",
    )
    toy = Workflow(
        name="toy",
        slices=(Slice("field", lambda options: None, shared=shared), Slice("second", lambda options: None)),
        device=False,
    )
    folder, points = cluster["folder"], tmp_path / "toy" / ".views"
    argv = ["-b", "toy", "--seed", "1"]
    execute(toy, _kwargs(jobs=1, _argv=argv))
    generation = json.loads((folder / "run.json").read_text())["generation"]
    before = json.loads((points / generation / "points.json").read_text())["default"]["nodes"]
    assert "field" not in before and cluster["submitted"] == []

    # the field is made; its job starts the command again in the generation
    field.mkdir(parents=True)
    made["field"] = field
    execute(toy, _kwargs(jobs=1, seed_folder="seed_1", generation=generation, _argv=argv))
    monkeypatch.setenv("RASER_CLUSTER_JOB", "1")
    monkeypatch.setattr(workflow.subprocess, "run", lambda words, **kwargs: None)
    workflow._run_job(toy, {"job_dir": str(folder), "job_index": 0, "generation": generation})

    table = json.loads((points / generation / "points.json").read_text())["default"]["nodes"]
    assert table["field"] == "abc"
    assert table["second"] != before["second"]  # it reads the field now
    assert os.readlink(points / generation / "second").endswith(table["second"][0])
    assert os.readlink(points / "current") == generation
    assert json.loads((tmp_path / "toy" / "points.json").read_text())["default"]["nodes"] == table


def _records(folder: Path) -> dict[str, dict[str, Any]]:
    """The submission records of the seed folder, by name."""
    return {path.name: json.loads(path.read_text()) for path in sorted((folder / "batch").glob("*.submitted"))}


def test_a_submission_is_recorded_with_its_generation_and_the_same_generation_does_not_submit_it_twice(
    cluster: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = cluster["folder"]
    execute(TOY, _kwargs())
    generation = json.loads((folder / "run.json").read_text())["generation"]
    assert {record["generation"] for record in _records(folder).values()} == {generation}
    cluster["submitted"].clear()
    monkeypatch.setattr(scheduler, "alive_jobs", cluster["live"])

    # the command started again in its generation, the jobs still queued
    execute(TOY, _kwargs(seed_folder="seed_1", generation=generation))

    assert cluster["submitted"] == []
    assert {record["generation"] for record in _records(folder).values()} == {generation}


def test_the_same_command_again_submits_the_jobs_of_its_new_generation_that_finish_and_publish_it(
    cluster: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    folder, points = cluster["folder"], tmp_path / "toy" / ".views"
    monkeypatch.setattr(scheduler, "alive_jobs", cluster["live"])  # the jobs of the first still wait in the queue
    execute(TOY, _kwargs())
    older = json.loads((folder / "run.json").read_text())["generation"]
    cluster["submitted"].clear()

    execute(TOY, _kwargs())
    newer = json.loads((folder / "run.json").read_text())["generation"]

    assert newer != older and cluster["submitted"] == ["0", "1"]
    assert {record["generation"] for record in _records(folder).values()} == {newer}
    monkeypatch.setenv("RASER_CLUSTER_JOB", "1")
    monkeypatch.setattr(workflow.subprocess, "run", lambda words, **kwargs: None)
    for index in (0, 1):
        workflow._run_job(TOY, {"job_dir": str(folder), "job_index": index, "job_slices": "first,second", "generation": newer})
    assert os.readlink(points / "current") == newer
    assert _records(folder) == {}


def test_a_job_of_the_older_generation_that_ends_after_the_newer_submitted_leaves_its_records(
    cluster: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = cluster["folder"]
    monkeypatch.setattr(scheduler, "alive_jobs", cluster["live"])
    execute(TOY, _kwargs())
    older = json.loads((folder / "run.json").read_text())["generation"]
    newer: dict[str, Any] = {}

    def first(options: dict[str, Any]) -> None:
        # the same command again while job 0 of the older generation runs
        execute(TOY, _kwargs())
        newer.update(generation=json.loads((folder / "run.json").read_text())["generation"], records=_records(folder))

    late = replace(TOY, slices=(replace(TOY.slices[0], run=first), TOY.slices[1]))
    workflow._run_job(late, {"job_dir": str(folder), "job_index": 0, "job_slices": "first,second", "generation": older})

    assert newer["generation"] != older
    assert _records(folder) == newer["records"]  # the records of the newer jobs stay as they were
    assert {record["generation"] for record in newer["records"].values()} == {newer["generation"]}


def test_a_submission_record_without_a_generation_is_of_no_generation_and_the_job_is_submitted_again(
    cluster: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = cluster["folder"]
    execute(TOY, _kwargs())
    generation = json.loads((folder / "run.json").read_text())["generation"]
    for path in (folder / "batch").glob("*.submitted"):  # as written before: no generation in the name or record
        path.rename(path.with_name(path.name.replace(f".{generation}", "")))
        path.with_name(path.name.replace(f".{generation}", "")).write_text(json.dumps({"job": "100", "time": "2026-11-22 04:30:00"}) + "\n")
    cluster["submitted"].clear()
    monkeypatch.setattr(scheduler, "alive_jobs", cluster["live"])

    execute(TOY, _kwargs(seed_folder="seed_1", generation=generation))

    assert cluster["submitted"] == ["0", "1"]
    assert {record["generation"] for record in _records(folder).values()} == {generation}


def test_on_the_cluster_a_record_of_another_generation_goes_and_the_job_is_submitted_again(
    cluster: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = cluster["folder"]
    execute(TOY, _kwargs())
    generation = json.loads((folder / "run.json").read_text())["generation"]
    other = ".seed_1.20261101_120000_abcdef"
    for path in (folder / "batch").glob("*.submitted"):
        record = json.loads(path.read_text())
        path.unlink()
        path.with_name(path.name.replace(generation, other)).write_text(json.dumps({**record, "generation": other}) + "\n")
    cluster["submitted"].clear()
    monkeypatch.setenv("RASER_CLUSTER_JOB", "1")
    monkeypatch.setattr(scheduler, "alive_jobs", lambda: pytest.fail("asked the scheduler"))

    execute(TOY, _kwargs(seed_folder="seed_1", generation=generation))

    assert cluster["submitted"] == ["0", "1"]
    assert {record["generation"] for record in _records(folder).values()} == {generation}


def test_an_app_of_a_field_is_published_once_its_field_is_made_and_not_before(
    cluster: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    made: dict[str, Path | None] = {"field": tmp_path / "work" / "field" / "nodes" / "old"}
    shared = Shared(
        ready=lambda options, files: made["field"],
        start=lambda kwargs, options, files: None,  # on the cluster: the job of the app waits for it
        stamp=lambda options, files: None if made["field"] is None else made["field"].name,
    )
    app = Workflow(name="toy", slices=(Slice("field", lambda options: None, shared=shared),), device=False, seeds=False)
    folder, points = tmp_path / "toy" / "runs" / "default", tmp_path / "toy" / ".views"
    argv = ["-b", "toy"]
    for place in ("old", "new"):
        (tmp_path / "work" / "field" / "nodes" / place).mkdir(parents=True)
    execute(app, _kwargs(jobs=None, seed=None, batch=False, _argv=["toy"]))  # an older run, published
    older = os.readlink(points / "current")

    # the field of the new settings is not there: it is solved on the cluster first
    made["field"] = None
    execute(app, _kwargs(jobs=None, seed=None, _argv=argv))
    generation = json.loads((folder / "run.json").read_text())["generation"]
    assert generation != older and cluster["submitted"] == []
    assert workflow.complete_points(tmp_path / "toy", generation, pieces=app.slices) == []
    assert os.readlink(points / "current") == older

    # the field is made; its job starts the command again in the generation
    made["field"] = tmp_path / "work" / "field" / "nodes" / "new"
    monkeypatch.setenv("RASER_CLUSTER_JOB", "1")
    monkeypatch.setattr(workflow.subprocess, "run", lambda words, **kwargs: None)
    execute(app, _kwargs(jobs=None, seed=None, generation=generation, _argv=argv))
    assert cluster["submitted"] == ["0"]
    workflow._run_job(app, {"job_dir": str(folder), "job_index": 0, "generation": generation})

    assert workflow._done(folder, 0).is_file()
    assert os.readlink(points / "current") == generation
    assert json.loads((tmp_path / "toy" / "points.json").read_text())["default"]["nodes"] == {"field": "new"}
    assert (points.parent / "field").resolve() == made["field"]


def test_a_queued_job_without_a_generation_does_nothing_in_a_run_of_generations(
    cluster: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder, points = cluster["folder"], tmp_path / "toy" / ".views"
    execute(TOY, _kwargs(jobs=1, _argv=["-b", "toy", "-s", "1", "--seed", "1"]))
    generation = json.loads((folder / "run.json").read_text())["generation"]
    monkeypatch.setenv("RASER_CLUSTER_JOB", "1")
    monkeypatch.setattr(workflow.subprocess, "run", lambda words, **kwargs: None)
    workflow._run_job(TOY, {"job_dir": str(folder), "job_index": 0, "job_slices": "first,second", "generation": generation})
    assert (points.parent / "second" / "node.json").is_file()
    assert not (points.parent / "second" / "1").exists()

    # a job queued by an older raser, before jobs carried --generation
    workflow._run_job(TOY, {"job_dir": str(folder), "job_index": 1, "job_slices": "first,second"})

    assert "the job does nothing" in capsys.readouterr().out
    assert (points.parent / "second" / "node.json").is_file()
    assert not (points.parent / "second" / "1").exists()
    assert not workflow._done(folder, 1).exists()


def test_a_job_is_of_a_generation_only_when_its_record_and_the_generation_agree(
    cluster: dict[str, Any], tmp_path: Path
) -> None:
    alone: dict[str, Any] = {"view": None, "options": {}}  # a run of a shared slice for others (register=False): no generation
    assert workflow._of_generation(alone, tmp_path / "toy", 0, ".seed_1.20261210_120000_abcdef", TOY.slices) is False
    assert workflow._of_generation(alone, tmp_path / "toy", 0, None, TOY.slices) is True

    # a record of a generation its seed label no longer runs
    execute(TOY, _kwargs(jobs=1, _argv=["-b", "toy", "-s", "1", "--seed", "1"]))
    record = json.loads((cluster["folder"] / "run.json").read_text())
    generation = record["generation"]
    assert workflow._of_generation(record, tmp_path / "toy", 0, generation, TOY.slices) is True
    assert workflow._of_generation(record, tmp_path / "toy", 0, None, TOY.slices) is False
    execute(TOY, _kwargs(jobs=1, _argv=["-b", "toy", "-s", "1", "--seed", "1"]))
    assert workflow._of_generation(record, tmp_path / "toy", 0, generation, TOY.slices) is False


def test_a_newer_generation_submitted_between_the_check_and_the_removal_of_an_older_job_keeps_its_records(
    cluster: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = cluster["folder"]
    monkeypatch.setattr(scheduler, "alive_jobs", cluster["live"])
    execute(TOY, _kwargs(until="first"))  # its jobs run the first slice only
    older = json.loads((folder / "run.json").read_text())["generation"]
    newer: dict[str, Any] = {}
    unlink = Path.unlink

    def switched_first(path: Path, *args: Any, **kwargs: Any) -> None:
        # the job of the older generation removes its first record: the same command again just before
        if path.name.endswith(".submitted") and not newer:
            newer["records"] = {}
            execute(TOY, _kwargs())
            newer.update(generation=json.loads((folder / "run.json").read_text())["generation"], records=_records(folder))
        unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", switched_first)
    workflow._run_job(TOY, {"job_dir": str(folder), "job_index": 0, "job_slices": "first", "generation": older})

    assert newer["generation"] != older and len(newer["records"]) == 2  # one record per job (jobs 0 and 1)
    assert _records(folder) == newer["records"]


def test_a_record_that_goes_while_the_command_reads_it_is_not_submitted_and_the_others_are_looked_at(
    cluster: dict[str, Any], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = cluster["folder"]
    execute(TOY, _kwargs())
    generation = json.loads((folder / "run.json").read_text())["generation"]
    for path in (folder / "batch").glob("*.submitted"):  # job 1 was never submitted
        if path.name.split(".")[0].endswith("_1"):
            path.unlink()
    cluster["submitted"].clear()
    monkeypatch.setenv("RASER_CLUSTER_JOB", "1")
    read_text = Path.read_text
    gone: list[str] = []

    def removed_first(path: Path, *args: Any, **kwargs: Any) -> str:
        # job 0 ends, or raser status finds it failed, between the listing and the reading
        if path.name.endswith(".submitted") and not gone:
            gone.append(path.name)
            path.unlink()
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", removed_first)
    execute(TOY, _kwargs(seed_folder="seed_1", generation=generation))

    assert gone == [f"first_0.{generation}.submitted"]
    assert "job 0: its record went while it was read; not submitted this time" in capsys.readouterr().out
    assert cluster["submitted"] == ["1"]  # job 1, never submitted, still is


def test_a_job_index_outside_the_jobs_of_its_point_or_holder_does_nothing(
    cluster: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder, points = cluster["folder"], tmp_path / "toy" / ".views"
    execute(TOY, _kwargs(jobs=1, _argv=["-b", "toy", "-s", "1", "--seed", "1"]))
    generation = json.loads((folder / "run.json").read_text())["generation"]
    monkeypatch.setenv("RASER_CLUSTER_JOB", "1")
    monkeypatch.setattr(workflow.subprocess, "run", lambda words, **kwargs: None)
    workflow._run_job(TOY, {"job_dir": str(folder), "job_index": 0, "job_slices": "first,second", "generation": generation})
    record = json.loads((folder / "run.json").read_text())

    for index in (-1, 1):
        workflow._run_job(TOY, {"job_dir": str(folder), "job_index": index, "job_slices": "first,second", "generation": generation})
        assert "the job does nothing" in capsys.readouterr().out
    assert (points.parent / "second" / "node.json").is_file()
    assert not (points.parent / "second" / "1").exists()
    # a run folder that holds upstream slices for other points only: the jobs the table lists for them
    holder = {**record, "view": None}
    assert [workflow._of_generation(holder, tmp_path / "toy", i, generation, TOY.slices) for i in (-1, 0, 1)] == [
        False, True, False
    ]


def test_a_resumed_run_that_cannot_lock_its_folder_stops_when_a_newer_generation_takes_over(
    cluster: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = cluster["folder"]
    monkeypatch.setattr(scheduler, "alive_jobs", cluster["live"])
    execute(TOY, _kwargs())
    older = json.loads((folder / "run.json").read_text())["generation"]
    real_lock, real_filter = workflow._lock, workflow._not_submitted
    state: dict[str, Any] = {}

    def lock_with_folder_failure(path: Any, what: Any, wait: bool = False) -> Any:
        if Path(path).resolve() == workflow._folder_lock(folder).resolve() and "failed" not in state:
            state["failed"] = True
            with monkeypatch.context() as patched:
                patched.setattr(
                    workflow.fcntl,
                    "flock",
                    lambda *a, **k: (_ for _ in ()).throw(OSError(errno.ENOLCK, os.strerror(errno.ENOLCK))),
                )
                return real_lock(path, what, wait)
        return real_lock(path, what, wait)

    def switch_before_filter(*args: Any, **kwargs: Any) -> list[int]:
        if "switched" not in state:
            state["switched"] = True
            cluster["submitted"].clear()
            execute(TOY, _kwargs())
            state["newer"] = json.loads((folder / "run.json").read_text())["generation"]
            state["newer_records"] = _records(folder)
            cluster["submitted"].clear()
        return real_filter(*args, **kwargs)

    monkeypatch.setattr(workflow, "_lock", lock_with_folder_failure)
    monkeypatch.setattr(workflow, "_not_submitted", switch_before_filter)

    execute(TOY, _kwargs(seed_folder="seed_1", generation=older))

    out = capsys.readouterr().out
    assert state["failed"] and state["newer"] != older
    assert "cannot be locked here" in out
    assert "is no longer the run of seed_1: a newer command took it over; nothing to go on with" in out
    assert _records(folder) == state["newer_records"]
    assert json.loads((folder / "run.json").read_text())["generation"] == state["newer"]
    assert workflow.generation_active(tmp_path / "toy", state["newer"])
    assert cluster["submitted"] == []


def test_unlocked_run_keeps_other_generations_records_while_locked_switch_clears_them(
    cluster: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = cluster["folder"]
    monkeypatch.setattr(scheduler, "alive_jobs", cluster["live"])
    execute(TOY, _kwargs())
    older = json.loads((folder / "run.json").read_text())["generation"]
    cluster["submitted"].clear()

    # Normal locked switch clears the older generation's records and submits the newer one.
    execute(TOY, _kwargs())
    newer = json.loads((folder / "run.json").read_text())["generation"]
    assert newer != older
    assert cluster["submitted"] == ["0", "1"]
    assert {record["generation"] for record in _records(folder).values()} == {newer}

    # Without the folder lock, an active run leaves records of other generations untouched.
    foreign = ".seed_1.20261101_120000_abcdef"
    foreign_record = folder / "batch" / f"first_0.{foreign}.submitted"
    foreign_record.write_text(json.dumps({"job": "99", "time": "2026-11-01 12:00:00", "generation": foreign}) + "\n")
    real_lock = workflow._lock

    def unlocked_folder(path: Any, what: Any, wait: bool = False) -> Any:
        if Path(path).resolve() == workflow._folder_lock(folder).resolve():
            with monkeypatch.context() as patched:
                patched.setattr(
                    workflow.fcntl,
                    "flock",
                    lambda *a, **k: (_ for _ in ()).throw(OSError(errno.ENOLCK, os.strerror(errno.ENOLCK))),
                )
                return real_lock(path, what, wait)
        return real_lock(path, what, wait)

    cluster["submitted"].clear()
    monkeypatch.setattr(workflow, "_lock", unlocked_folder)
    execute(TOY, _kwargs(seed_folder="seed_1", generation=newer))

    assert foreign_record.is_file()
    assert cluster["submitted"] == []
    assert {record["generation"] for record in _records(folder).values()} == {newer, foreign}


def test_changing_only_analysis_while_a_job_runs_keeps_the_running_jobs_record(
    cluster: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    folder = cluster["folder"]
    published: list[str] = []

    def analyse(root: Path, generation: str) -> None:
        if workflow.publish_latest(root, generation, analysed=False):
            published.append(generation)

    def first_in_g1(options: dict[str, Any]) -> None:
        # While G1 is running first, G2 changes only until="first" (analysis=False).
        execute(flow_g2, _kwargs(jobs=1, until="first", _argv=["-b", "toy", "-s", "1", "--seed", "1"]))

    flow_g1 = Workflow(
        name="toy",
        slices=(Slice("first", first_in_g1), Slice("second", lambda options: None)),
        device=False,
        analysis=analyse,
    )
    flow_g2 = Workflow(
        name="toy",
        slices=(Slice("first", lambda options: None), Slice("second", lambda options: None)),
        device=False,
        analysis=analyse,
    )
    monkeypatch.setitem(workflow.WORKFLOWS, "toy", flow_g1)
    execute(flow_g1, _kwargs(jobs=1, _argv=["-b", "toy", "-s", "1", "--seed", "1"]))
    gen_g1 = json.loads((folder / "run.json").read_text())["generation"]

    monkeypatch.setitem(workflow.WORKFLOWS, "toy", flow_g2)
    workflow._run_job(flow_g1, {"job_dir": str(folder), "job_index": 0, "job_slices": "first,second", "generation": gen_g1})

    gen_g2 = json.loads((folder / "run.json").read_text())["generation"]
    assert gen_g2 != gen_g1
    assert not workflow._done(folder, 0).exists()
    assert published == []
    assert not (folder / "batch" / "first_0.done").exists()
    assert sorted(path.name for path in (folder / "batch").glob("*.submitted")) == [f"first_0.{gen_g2}.submitted"]


def test_only_the_current_generation_publishes_a_concurrent_deposit_mark(
    cluster: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = cluster["folder"]
    done = folder / "batch" / "deposit_0.done"
    ran: list[int] = []
    flow = replace(TOY, slices=(Slice("deposit", lambda opts: ran.append(opts["seed"])),))

    def submit() -> dict[str, Any]:
        execute(flow, _kwargs(jobs=1, _argv=["-b", "toy", "--seed", "1"]))
        generation = json.loads((folder / "run.json").read_text())["generation"]
        return {"job_dir": str(folder), "generation": generation, "job_index": 0, "job_slices": "deposit"}

    # Both writers can reuse the same node without ever competing for its lock.
    workflow._run_job(flow, submit())
    notes = json.loads(done.read_text())
    done.unlink()
    workflow._done(folder, 0).unlink()
    older = submit()
    first_ready, both_ready = threading.Event(), threading.Event()
    parts: list[Path] = []
    published: list[Path] = []
    write, rename = Path.write_text, os.replace

    def pause_after_write(path: Path, *args: Any, **kwargs: Any) -> int:
        size = write(path, *args, **kwargs)
        if path.name.startswith("deposit_0.done.") and path.suffix == ".part":
            parts.append(path)
            if len(parts) == 1:
                first_ready.set()
                assert both_ready.wait(10)
            else:
                both_ready.set()
                first.result(timeout=10)  # the old writer gets to publish first
        return size

    def observe(source, target, *args, **kwargs):
        result = rename(source, target, *args, **kwargs)
        if target == done:
            published.append(source)
            if first.done():
                # Both paths that can transfer ownership must still be locked at replace.
                with pytest.raises(workflow.Running):
                    workflow._lock(workflow._waiting_lock(folder), "record")
                with pytest.raises(workflow.Running):
                    workflow._lock(folder.parents[1] / "latest.lock", "generation")
        return result

    monkeypatch.setattr(Path, "write_text", pause_after_write)
    monkeypatch.setattr(os, "replace", observe)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(workflow._run_job, flow, older)
        assert first_ready.wait(10)
        newer = submit()
        assert newer["generation"] != older["generation"]
        workflow._run_job(flow, newer)
        first.result(timeout=10)

    assert len(ran) == 1
    assert len(parts) == len(set(parts)) == 2
    assert published == [parts[1]]
    assert not any(path.exists() for path in parts)
    assert json.loads(done.read_text()) == notes
    assert workflow._done(folder, 0).is_file()
    assert _records(folder) == {}


def test_an_ended_upstream_slice_cannot_mark_the_next_generations_job(
    cluster: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = cluster["folder"]

    def no_events(options):
        raise slices.Ended

    flow = replace(TOY, slices=(replace(TOY.slices[0], run=no_events), TOY.slices[1]))
    execute(flow, _kwargs(jobs=1))
    older = json.loads((folder / "run.json").read_text())["generation"]
    notes = slices.notes

    def switch_after_read(*args):
        earlier = notes(*args)
        assert earlier["ended"]
        execute(flow, _kwargs(jobs=1))
        return earlier

    monkeypatch.setattr(slices, "notes", switch_after_read)
    workflow._run_job(flow, {"job_dir": str(folder), "generation": older})
    assert json.loads((folder / "run.json").read_text())["generation"] != older
    assert not slices.mark(folder, 0, "second").exists()
    assert not workflow._done(folder, 0).exists()


def test_a_stale_rename_between_lock_check_and_write_does_not_crash_or_mark_new_folder(
    cluster: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    flow = Workflow(
        name="toy",
        slices=(Slice("first", lambda options: None, keys=("x",)),),
        keys=("x",),
        device=False,
    )
    (tmp_path / "toy" / "config.json").write_text(json.dumps({"workflow": "toy", "set": {"x": "old"}, "scan": {}}))
    monkeypatch.setitem(workflow.WORKFLOWS, "toy", flow)
    execute(flow, _kwargs(jobs=1, x=None, _argv=["-b", "toy", "-s", "1", "--seed", "1"]))
    folder = cluster["folder"]
    gen_g1 = json.loads((folder / "run.json").read_text())["generation"]

    # G2 (stale=True) renames seed_1; simulate G1 arriving right before G2 writes its run.json.
    (tmp_path / "toy" / "config.json").write_text(json.dumps({"workflow": "toy", "set": {"x": "new"}, "scan": {}}))
    execute(flow, _kwargs(jobs=1, x=None, _argv=["-b", "toy", "-s", "1", "--seed", "1"]))
    removed = [path for path in folder.glob("run*.json") if not path.is_symlink()]
    for path in list(folder.glob("run*.json")):
        path.unlink()
    assert removed

    workflow._run_job(flow, {"job_dir": str(folder), "job_index": 0, "job_slices": "first", "generation": gen_g1})
    assert "the job does nothing" in capsys.readouterr().out


@pytest.mark.parametrize("fallback", [False, True], ids=["tagged", "run.json"])
def test_old_job_exits_when_the_folder_moves_before_opening_its_record(
    cluster: dict[str, Any], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], fallback: bool
) -> None:
    execute(TOY, _kwargs())
    folder = cluster["folder"]
    generation = json.loads((folder / "run.json").read_text())["generation"]
    target = workflow._record_path(folder, generation)
    if fallback:
        # An older run with only run.json in the folder.
        target.replace(folder / "run.json")
        target = folder / "run.json"
    aside = folder.with_name("seed_1_old")
    read_text = Path.read_text

    def move_before_read(path: Path, *args: Any, **kwargs: Any) -> str:
        if path == target and folder.exists():
            folder.rename(aside)
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", move_before_read)
    workflow._run_job(TOY, {"job_dir": str(folder), "job_index": 0, "generation": generation})

    assert aside.is_dir() and not folder.exists()
    assert "the job does nothing" in capsys.readouterr().out
    assert not list((aside / "batch").glob("*.done"))


def test_a_stale_rename_during_slice_execution_does_not_mark_the_new_folder(
    cluster: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def first_then_rename(options: dict[str, Any]) -> None:
        (tmp_path / "toy" / "config.json").write_text(json.dumps({"workflow": "toy", "set": {"x": "new"}, "scan": {}}))
        # Simulate G1 acquiring its job lock right after G2's _running_jobs check.
        monkeypatch.setattr(workflow, "_running_jobs", lambda path: [])
        execute(flow_g2, _kwargs(jobs=1, x=None, _argv=["-b", "toy", "-s", "1", "--seed", "1"]))

    flow_g1 = Workflow(
        name="toy",
        slices=(Slice("first", first_then_rename, keys=("x",)),),
        keys=("x",),
        device=False,
    )
    flow_g2 = Workflow(
        name="toy",
        slices=(Slice("first", lambda options: None, keys=("x",)),),
        keys=("x",),
        device=False,
    )
    (tmp_path / "toy" / "config.json").write_text(json.dumps({"workflow": "toy", "set": {"x": "old"}, "scan": {}}))
    monkeypatch.setitem(workflow.WORKFLOWS, "toy", flow_g1)
    execute(flow_g1, _kwargs(jobs=1, x=None, _argv=["-b", "toy", "-s", "1", "--seed", "1"]))
    folder = cluster["folder"]
    gen_g1 = json.loads((folder / "run.json").read_text())["generation"]

    monkeypatch.setitem(workflow.WORKFLOWS, "toy", flow_g2)
    with pytest.raises(RuntimeError, match="run.json changed"):
        workflow._run_job(flow_g1, {"job_dir": str(folder), "job_index": 0, "job_slices": "first", "generation": gen_g1})

    assert not (folder / "batch" / "first_0.done").exists()
    assert not (folder / "batch" / "job_0.done").exists()


def test_same_second_default_seed_runs_keep_separate_folders_and_immutable_records(
    cluster: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        workflow.time,
        "strftime",
        lambda fmt: "2026_1211_100000" if fmt == "%Y_%m%d_%H%M%S" else "20261211_100000",
    )
    for _ in range(2):
        execute(TOY, _kwargs(jobs=1, seed=None, _argv=["-b", "toy", "-s", "1"]))

    runs = sorted(path for path in (tmp_path / "toy" / "runs" / "default").iterdir() if path.is_dir())
    assert len(runs) == 2
    records = [json.loads((path / "run.json").read_text()) for path in runs]
    assert len({record["generation"] for record in records}) == 2
    assert len({record["seed"] for record in records}) == 2
    for path, record in zip(runs, records, strict=True):
        assert (path / f"run.{record['generation'].lstrip('.')}.json").is_file()


def test_cross_workspace_waiting_command_keeps_its_calling_folder_work_root_and_component_path(
    cluster: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raser.supports import paths

    outer = tmp_path / "outer"
    producer = tmp_path / "producer"
    exp = outer / "work" / "bmos"
    exp.mkdir(parents=True)
    producer.mkdir(parents=True)
    waiter_extras = outer / "extras"
    waiter_extras.mkdir()

    waiting_record: list[dict[str, Any]] = []
    unready = Shared(
        ready=lambda options, files: None,
        start=lambda kwargs, options, files: waiting_record.append(kwargs["_waiting"]),
    )
    waiter_flow = Workflow(
        name="waiter",
        slices=(Slice("field", lambda options: None, shared=unready), Slice("current", lambda options: None)),
        device=False,
    )
    (exp / "config.json").write_text(json.dumps({"workflow": "waiter", "set": {}, "scan": {}}))

    monkeypatch.chdir(exp)
    monkeypatch.setenv("RASER_PROJECT_PATH", str(exp))
    monkeypatch.setenv("RASER_COMPONENT_PATH", str(waiter_extras))
    monkeypatch.setenv("RASER_CALL_PATH", str(outer))
    execute(waiter_flow, _kwargs(jobs=1, seed=1, _argv=["-b", "current", str(exp), "--seed", "1"]))

    assert len(waiting_record) == 1
    entry = waiting_record[0]

    # Now producer's shared field job finishes in producer's exported environment.
    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    execute(FIELD, _field_kwargs(_waiting=entry))
    monkeypatch.setenv("RASER_CLUSTER_JOB", "1")
    monkeypatch.setenv("RASER_CALL_PATH", str(producer))
    monkeypatch.setenv("RASER_COMPONENT_PATH", str(producer / "extras"))
    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path / "shared_proj"))
    restarted_envs: list[dict[str, str]] = []

    def fake_run(words, **kwargs):
        restarted_envs.append(dict(kwargs["env"]))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(workflow.subprocess, "run", fake_run)
    workflow._run_job(FIELD, cluster["field_job"])

    assert len(restarted_envs) == 1
    env = restarted_envs[0]
    assert env["RASER_CALL_PATH"] == str(outer)
    assert env["RASER_PROJECT_PATH"] == str(exp)
    assert env["RASER_COMPONENT_PATH"] == str(waiter_extras)
    assert paths.Path(env["RASER_CALL_PATH"]) == outer


def test_a_job_on_its_own_takes_a_relative_path_of_the_experiment_in_the_experiment_folder(
    cluster: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Red before: a job run by itself, as on the cluster, held no experiment
    # folder, so geom/pcb.gdml was taken in the folder the job was started in.
    from raser.supports.components import config_path

    taken: list[Path] = []
    flow = replace(TOY, slices=(Slice("first", lambda options: taken.append(config_path("geom/pcb.gdml"))), TOY.slices[1]))
    execute(flow, _kwargs(jobs=1, _argv=["-b", "toy", "--seed", "1"]))
    generation = json.loads((cluster["folder"] / "run.json").read_text())["generation"]
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)

    workflow._run_job(flow, {"job_dir": str(cluster["folder"]), "job_index": 0, "job_slices": "first,second", "generation": generation})

    assert taken == [(tmp_path / "toy" / "geom" / "pcb.gdml").absolute()]


def test_partial_batch_proc_failure_resubmits_only_the_dead_job_with_one_alive_query(
    cluster: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    execute(TOY, _kwargs())
    generation = json.loads((cluster["folder"] / "run.json").read_text())["generation"]
    assert _records(cluster["folder"])[f"first_0.{generation}.submitted"]["job"] == "100.0"
    assert _records(cluster["folder"])[f"first_1.{generation}.submitted"]["job"] == "100.1"

    # Proc 100.0 is still alive on the cluster, while proc 100.1 has died.
    calls = 0

    def alive_once() -> scheduler.LiveJobs:
        nonlocal calls
        calls += 1
        return scheduler.LiveJobs(clusters=frozenset({"100"}), procs=frozenset({"100.0"}))

    cluster["submitted"].clear()
    monkeypatch.setattr(scheduler, "alive_jobs", alive_once)
    execute(TOY, _kwargs(seed_folder="seed_1", generation=generation))

    assert calls == 1
    assert cluster["submitted"] == ["1"]
    recs = _records(cluster["folder"])
    assert recs[f"first_0.{generation}.submitted"]["job"] == "100.0"
    assert recs[f"first_1.{generation}.submitted"]["job"] == "101"


def test_unlocked_not_submitted_refreshes_cross_point_and_preserves_mid_query_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("RASER_CLUSTER_JOB", raising=False)
    first = tmp_path / "a"
    second = tmp_path / "b"
    for p in (first, second):
        (p / "batch").mkdir(parents=True)
    workflow._note_submitted(first, 0, ["first"], "300", None, "r")
    workflow._note_submitted(second, 0, ["first"], "301", None, "r")

    alive_ids = {"300"}
    queries = 0

    def fake_alive() -> scheduler.LiveJobs:
        nonlocal queries
        queries += 1
        return scheduler.LiveJobs(clusters=frozenset(alive_ids), procs=frozenset())

    monkeypatch.setattr(scheduler, "alive_jobs", fake_alive)
    shared_cache: dict[str, scheduler.LiveJobs | None] = {}
    assert workflow._not_submitted(first, [0], ["first"], "r", False, live_cache=shared_cache) == []
    # Concurrent writer replaces second's record with a live job after first queried.
    workflow._note_submitted(second, 0, ["first"], "302", None, "r")
    alive_ids.add("302")
    assert workflow._not_submitted(second, [0], ["first"], "r", False, live_cache=shared_cache) == []
    assert queries == 2
    assert json.loads((second / "batch" / "first_0.r.submitted").read_text())["job"] == "302"

    # Replacement written while alive_jobs() runs under locked=False must not be unlinked.
    same = tmp_path / "c"
    (same / "batch").mkdir(parents=True)
    workflow._note_submitted(same, 0, ["first"], "500.0", None, "r")

    def replace_during_query() -> scheduler.LiveJobs:
        workflow._note_submitted(same, 0, ["first"], "501.1", None, "r")
        return scheduler.LiveJobs(clusters=frozenset(), procs=frozenset())

    monkeypatch.setattr(scheduler, "alive_jobs", replace_during_query)
    assert workflow._not_submitted(same, [0], ["first"], "r", False) == []
    assert json.loads((same / "batch" / "first_0.r.submitted").read_text())["job"] == "501.1"
    assert "folder is not locked; left as it is" in capsys.readouterr().out

    # Even without concurrent replacement, locked=False refuses to unlink or auto-resubmit dead records.
    dead_unlocked = tmp_path / "d_unlocked"
    (dead_unlocked / "batch").mkdir(parents=True)
    workflow._note_submitted(dead_unlocked, 0, ["first"], "600.0", None, "r")
    monkeypatch.setattr(
        scheduler,
        "alive_jobs",
        lambda: scheduler.LiveJobs(clusters=frozenset(), procs=frozenset()),
    )
    assert workflow._not_submitted(dead_unlocked, [0], ["first"], "r", False) == []
    assert json.loads((dead_unlocked / "batch" / "first_0.r.submitted").read_text())["job"] == "600.0"

    # _start does not read run.json when caller supplies both _generation and _run_id.
    corrupt = tmp_path / "corrupt_start"
    corrupt.mkdir()
    (corrupt / "run.json").write_text("{", encoding="utf-8")
    called_jobs: list[tuple[Any, ...]] = []
    monkeypatch.setattr(
        workflow.jobs,
        "run_indexed_jobs",
        lambda *args, **kwargs: called_jobs.append(args),
    )
    workflow._start(
        TOY,
        {
            "_generation": "g1",
            "_run_id": None,
            "_entry_command_prefix": ("toy",),
            "jobs": 1,
            "batch": True,
            "mem": 1,
        },
        corrupt,
        [0],
        True,
    )
    assert len(called_jobs) == 1


def test_cross_point_run_points_shares_one_alive_query_in_steady_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path))
    for var in ("RASER_CLUSTER_JOB", "RASER_RESUBMIT_DEPTH", "RASER_SUBMIT_QUEUE"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(workflow, "_commit", lambda: "abc")

    root = tmp_path / "flat"
    root.mkdir()
    (root / "config.json").write_text(json.dumps({"workflow": "flat", "set": {}, "scan": {"x": [1, 2]}}))
    flow = Workflow(name="flat", keys=("x",), job=print, seeds=False, device=False)
    cfg = {
        "jobs": 1,
        "batch": True,
        "mem": 1,
        "seed": None,
        "dry_run": False,
        "_entry_command_prefix": ("flat",),
        "_argv": ["-b", "flat"],
    }
    live_ids: set[str] = set()
    queries = 0

    def fake_main(*args: Any, **kwargs: Any) -> SimpleNamespace:
        cid = str(400 + len(live_ids))
        live_ids.add(cid)
        return SimpleNamespace(job_id=cid)

    def fake_alive() -> scheduler.LiveJobs:
        nonlocal queries
        queries += 1
        return scheduler.LiveJobs(clusters=frozenset(live_ids), procs=frozenset())

    monkeypatch.setattr(scheduler, "main", fake_main)
    monkeypatch.setattr(scheduler, "alive_jobs", fake_alive)

    execute(flow, dict(cfg))
    assert len(live_ids) == 2
    queries = 0
    execute(flow, dict(cfg))
    assert queries == 1
    assert len(live_ids) == 2


def test_disappear_before_is_file_and_multi_covering_records_messages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("RASER_CLUSTER_JOB", raising=False)
    folder = tmp_path / "d"
    (folder / "batch").mkdir(parents=True)
    workflow._note_submitted(folder, 0, ["job"], "100", None, "r")
    rec_path = workflow._submitted(folder, 0, "job", "r")
    real_index = workflow._submitted_index

    def vanish_after_list(*args: Any, **kwargs: Any):
        out = real_index(*args, **kwargs)
        rec_path.unlink()
        return out

    monkeypatch.setattr(workflow, "_submitted_index", vanish_after_list)
    assert workflow._not_submitted(folder, [0], ["job"], "r") == []
    assert "its record went while it was read; not submitted this time" in capsys.readouterr().out
    monkeypatch.setattr(workflow, "_submitted_index", real_index)

    both = tmp_path / "both"
    (both / "batch").mkdir(parents=True)
    workflow._note_submitted(both, 0, ["first"], "600.1", None, "r")
    workflow._note_submitted(both, 0, ["second"], "700", None, "r")
    monkeypatch.setattr(
        scheduler,
        "alive_jobs",
        lambda: scheduler.LiveJobs(clusters=frozenset({"600", "700"}), procs=frozenset({"600.0", "700.0"})),
    )
    assert workflow._not_submitted(both, [0], ["first", "second"], "r") == []
    out = capsys.readouterr().out
    assert "removing stale record" in out
    assert "it failed and is submitted again" not in out
    assert sorted(p.name for p in (both / "batch").glob("*.submitted")) == ["second_0.r.submitted"]


def test_waiting_command_restores_its_own_non_cern_scheduler_env(
    cluster: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    exp = tmp_path / "exp"
    exp.mkdir()
    waiting_records: list[dict[str, Any]] = []
    unready = Shared(
        ready=lambda options, files: None,
        start=lambda kwargs, options, files: waiting_records.append(kwargs["_waiting"]),
    )
    waiter_flow = Workflow(
        name="waiter",
        slices=(Slice("field", lambda options: None, shared=unready), Slice("current", lambda options: None)),
        device=False,
    )
    (exp / "config.json").write_text(json.dumps({"workflow": "waiter", "set": {}, "scan": {}}))

    monkeypatch.chdir(exp)
    monkeypatch.setenv("RASER_PROJECT_PATH", str(exp))
    monkeypatch.setenv("RASER_SCHEDULER", "condor")
    monkeypatch.setenv("RASER_CLUSTER_CPUS", "2")
    monkeypatch.setenv("RASER_CLUSTER_MEMORY_MB", "4000")
    monkeypatch.setenv("RASER_CLUSTER_WALLTIME", "10m")
    monkeypatch.setenv("RASER_CONDOR_JOB_FLAVOUR", "")
    monkeypatch.setenv("RASER_CONDOR_EXTRA", "+MaxRuntime = 600\ngetenv = False")
    monkeypatch.setenv("RASER_EMISSION_CACHE", "rel_cache")
    execute(waiter_flow, _kwargs(jobs=1, seed=1, _argv=["-b", "current", str(exp), "--seed", "1"]))

    assert len(waiting_records) == 1
    entry = waiting_records[0]

    # Shared field job runs later under completely different scheduler settings.
    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    execute(FIELD, _field_kwargs(_waiting=entry))
    monkeypatch.setenv("RASER_CLUSTER_JOB", "1")
    monkeypatch.setenv("RASER_SCHEDULER", "hep_sub")
    monkeypatch.setenv("RASER_CLUSTER_CPUS", "16")
    monkeypatch.delenv("RASER_CONDOR_JOB_FLAVOUR", raising=False)
    monkeypatch.delenv("RASER_CONDOR_EXTRA", raising=False)
    monkeypatch.delenv("RASER_EMISSION_CACHE", raising=False)

    restarted_envs: list[dict[str, str]] = []

    def fake_run(words, **kwargs):
        restarted_envs.append(dict(kwargs["env"]))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(workflow.subprocess, "run", fake_run)
    workflow._run_job(FIELD, cluster["field_job"])

    assert len(restarted_envs) == 1
    env = restarted_envs[0]
    assert env["RASER_SCHEDULER"] == "condor"
    assert env["RASER_CLUSTER_CPUS"] == "2"
    assert env["RASER_CLUSTER_MEMORY_MB"] == "4000"
    assert env["RASER_CLUSTER_WALLTIME"] == "10m"
    assert env["RASER_CONDOR_JOB_FLAVOUR"] == ""
    assert env["RASER_CONDOR_EXTRA"] == "+MaxRuntime = 600\ngetenv = False"
    assert env["RASER_EMISSION_CACHE"] == str((exp / "rel_cache").absolute())

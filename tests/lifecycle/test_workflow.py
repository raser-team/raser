from __future__ import annotations

import argparse
import errno
import json
import os
import shutil
import threading
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from raser.lifecycle import jobs
from raser.lifecycle import nodes
from raser.lifecycle import workflow as workflow_module
from raser.lifecycle.slices import Shared
from raser.lifecycle.slices import Slice
from raser.lifecycle.workflow import Workflow
from raser.lifecycle.workflow import execute
from raser_bench.signal import WORKFLOW as SIGNAL


@pytest.fixture
def started(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """The job commands handed to the local pool or the cluster; they finish."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)
    monkeypatch.chdir(tmp_path)
    calls: list[Any] = []

    def run_indexed_jobs(prefix, tail, count, *, indices, **options):
        calls.append((prefix, tail, list(indices), options["use_cluster"]))
        for index in indices:
            (Path(tail[-1]) / "batch" / f"job_{index}.done").touch()

    def own_process(workflow, kwargs, words):
        generation = words[words.index("--generation") + 1] if "--generation" in words else None
        run_id = words[words.index("--run-id") + 1] if "--run-id" in words else None
        workflow_module._run_job(
            workflow,
            {**kwargs, "job_dir": words[-1], "generation": generation, "run_id": run_id},
        )

    monkeypatch.setattr(jobs, "run_indexed_jobs", run_indexed_jobs)
    monkeypatch.setattr(workflow_module, "_own_process", own_process)
    monkeypatch.setattr(workflow_module, "_commit", lambda: "abc")
    return calls


@pytest.fixture
def seeded(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The seeds given to the generators, without loading ROOT."""
    seeds: list[int] = []
    monkeypatch.setattr("raser.supports.seeding.seed_generators", seeds.append)
    return seeds


def _kwargs(**given: Any) -> dict[str, Any]:
    kwargs: dict[str, Any]
    kwargs = {"jobs": None, "batch": False, "mem": 1, "seed": 42, "dry_run": False}
    kwargs.update(_entry_command_prefix=("toy",))
    return {**kwargs, **given}


def _submitted_run_id(started: list[Any], folder: str) -> str:
    """Replay the identity sent to the job pool when this folder was submitted."""
    (tail,) = [tail for _, tail, _, _ in started if tail[-1] == folder]
    return tail[tail.index("--run-id") + 1]


def _experiment_config(
    folder: Path, name: str = "toy", device: str | None = None, scan: dict | None = None, **values: Any
) -> Path:
    """Writes config.json of an experiment of `name` in `folder`: every setting
    in the "set", with the values the experiment's defaults gave before."""
    folder.mkdir(parents=True, exist_ok=True)
    config: dict[str, Any] = {"workflow": name, "set": values, "scan": scan or {}}
    if device is not None:
        config["device"] = device
    (folder / "config.json").write_text(json.dumps(config))
    return folder


def _gain_config(folder: Path, **values: Any) -> Path:
    """config.json of the toy experiment of GAIN, its settings as they were."""
    return _experiment_config(folder, **{**{"gain": 5, "width": 1.0}, **values})


def _chain_config(folder: Path, **values: Any) -> Path:
    """config.json of the toy chain of _chain, its settings as they were."""
    return _experiment_config(
        folder, **{**{"device": "dev", "source": "beta", "voltage": None, "amplifier": "standard"}, **values}
    )


TOY = Workflow(name="toy", job=lambda options: None, device=False)


def test_s_starts_that_many_jobs_of_the_same_command_in_the_seed_folder(
    started: list[Any], disk: dict[str, Any], tmp_path: Path
) -> None:
    workflow = Workflow(
        name="toy run", job=lambda options: None, command=lambda kwargs: ["--fast"]
    )
    _experiment_config(tmp_path / "toy" / "run", name="toy run", device="dev")

    execute(workflow, _kwargs(det_name="dev", jobs=3))

    folder = tmp_path / "toy" / "run" / "runs" / "default" / "seed_42"
    record = json.loads((folder / "run.json").read_text())
    tail = ["run", "dev", "--fast", "--run-id", record["run_id"], "--job-dir", str(folder)]
    assert started == [(("toy",), tail, [0, 1, 2], False)]
    assert record["seed"] == 42


def test_without_s_the_single_job_runs_in_this_process_without_a_job_index(
    started: list[Any], seeded: list[int], tmp_path: Path
) -> None:
    received: list[dict[str, Any]] = []
    workflow = Workflow(name="toy", job=received.append, device=False)
    _experiment_config(tmp_path / "toy")

    execute(workflow, _kwargs())
    execute(workflow, _kwargs())  # finished: nothing is left to run

    assert started == []
    assert len(received) == 1
    assert received[0].get("job_index") is None
    assert received[0]["_run_batch_path"] == str(tmp_path / "toy" / "runs" / "default" / "seed_42" / "batch")
    assert seeded == [received[0]["seed"]]


def test_b_without_s_submits_the_single_job_to_the_cluster(started: list[Any], tmp_path: Path) -> None:
    _experiment_config(tmp_path / "toy")
    execute(TOY, _kwargs(batch=True))

    assert [(indices, cluster) for _, _, indices, cluster in started] == [([0], True)]


def test_the_same_fixed_seed_again_starts_only_the_jobs_that_did_not_finish(
    started: list[Any], tmp_path: Path
) -> None:
    _experiment_config(tmp_path / "toy")
    execute(TOY, _kwargs(jobs=2))
    execute(TOY, _kwargs(jobs=2))
    execute(TOY, _kwargs(jobs=4))

    assert [indices for _, _, indices, _ in started] == [[0, 1], [2, 3]]


def test_without_a_seed_the_folder_is_a_timestamp_and_the_drawn_seed_is_recorded(
    started: list[Any], tmp_path: Path
) -> None:
    _experiment_config(tmp_path / "toy")
    execute(TOY, _kwargs(seed=None, jobs=2))

    (folder,) = (path for path in (tmp_path / "toy" / "runs" / "default").iterdir() if path.is_dir())
    assert not folder.name.startswith("seed_")
    assert isinstance(json.loads((folder / "run.json").read_text())["seed"], int)


def test_job_seeds_differ_within_a_run_repeat_exactly_and_do_not_overlap_between_runs(
    started: list[Any], seeded: list[int], tmp_path: Path
) -> None:
    _experiment_config(tmp_path / "toy")

    def seeds_of(run_seed: int) -> list[int]:
        execute(TOY, _kwargs(seed=run_seed, jobs=2))
        folder = str(tmp_path / "toy" / "runs" / "default" / f"seed_{run_seed}")
        seeded.clear()
        for index in (0, 1):
            execute(TOY, _kwargs(job_dir=folder, job_index=index, run_id=_submitted_run_id(started, folder)))
        return list(seeded)

    first, again, neighbour = seeds_of(42), seeds_of(42), seeds_of(43)

    assert first[0] != first[1]
    assert again == first
    assert not set(first) & set(neighbour)
    assert all(0 < seed < 2**31 for seed in first)


def test_dry_run_prints_the_seed_folder_and_its_jobs_and_writes_nothing(
    started: list[Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _experiment_config(tmp_path / "toy")
    execute(TOY, _kwargs(jobs=2, dry_run=True))

    assert capsys.readouterr().out == f"{tmp_path / 'toy' / 'runs' / 'default' / 'seed_42'}: jobs [0, 1]\n"
    assert started == []
    assert sorted(path.name for path in (tmp_path / "toy").iterdir()) == ["config.json"]


GAIN = Workflow(
    name="toy",
    job=lambda options: None,
    keys=("gain", "width"),
    device=False,
)


def _options(folder: Path) -> dict[str, Any]:
    return json.loads((folder / "run.json").read_text())["options"]


def test_options_are_the_config_then_the_command_line(
    started: list[Any], tmp_path: Path
) -> None:
    experiment = tmp_path / "toy"
    experiment.mkdir()
    config = {"workflow": "toy", "set": {"gain": 7, "width": 2.0}}
    (experiment / "config.json").write_text(json.dumps(config))

    execute(GAIN, _kwargs(gain=None, width=None, seed=1))
    execute(GAIN, _kwargs(gain=9, width=None, seed=2, jobs=2))

    assert _options(experiment / "runs" / "default" / "seed_1") == {"gain": 7, "width": 2.0}
    assert _options(experiment / "runs" / "default" / "seed_2") == {"gain": 9, "width": 2.0}


def test_a_run_without_a_seed_prints_the_master_seed_it_chose(
    started: list[Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _gain_config(tmp_path / "toy")
    execute(GAIN, _kwargs(gain=None, width=None, seed=None))

    out = capsys.readouterr().out
    (folder,) = [path.parent for path in (tmp_path / "toy" / "runs" / "default").glob("*/run.json")]
    seed = _record(folder)["seed"]
    assert f"the master seed of this run is {seed}; pass --seed {seed} to repeat it" in out


# Deliberate mistake that turns this red: write a config.json with empty set when there is none.
def test_an_experiment_without_a_config_is_refused_with_its_path_and_raser_new(
    started: list[Any], tmp_path: Path
) -> None:
    with pytest.raises(FileNotFoundError) as refused:
        execute(GAIN, _kwargs(gain=None, width=None))

    assert str(tmp_path / "toy" / "config.json") in str(refused.value)
    assert "raser new --from" in str(refused.value)
    assert not (tmp_path / "toy" / "config.json").exists()


# Deliberate mistake that turns this red: take a missing key as None.
def test_a_flat_set_that_lacks_a_key_is_refused_naming_it(
    started: list[Any], tmp_path: Path
) -> None:
    _experiment_config(tmp_path / "toy", gain=5)

    with pytest.raises(ValueError, match="has no width"):
        execute(GAIN, _kwargs(gain=None, width=None))


def test_a_job_receives_the_options_recorded_in_its_seed_folder(
    started: list[Any], seeded: list[int], tmp_path: Path
) -> None:
    received: list[dict[str, Any]] = []
    workflow = Workflow(
        name="toy",
        job=received.append,
        keys=("gain",),
        device=False,
    )
    _experiment_config(tmp_path / "toy", gain=5)
    execute(workflow, _kwargs(gain=9, jobs=2))

    folder = str(tmp_path / "toy" / "runs" / "default" / "seed_42")
    execute(workflow, _kwargs(gain=None, job_dir=folder, job_index=1, run_id=_submitted_run_id(started, folder)))

    assert received[0]["gain"] == 9


def test_a_config_here_for_this_command_makes_this_folder_the_experiment(
    started: list[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mine, other = tmp_path / "mine", tmp_path / "other"
    for folder, name in ((mine, "toy"), (other, "something else")):
        folder.mkdir()
        (folder / "config.json").write_text(json.dumps({"workflow": name}))
    _gain_config(mine)
    _gain_config(other / "toy")

    monkeypatch.chdir(mine)
    execute(GAIN, _kwargs(gain=None, width=None, jobs=2))
    monkeypatch.chdir(other)
    execute(GAIN, _kwargs(gain=None, width=None, jobs=2))

    assert (mine / "runs" / "default" / "seed_42" / "run.json").is_file()
    assert not (other / "runs").exists()
    assert (other / "toy" / "runs" / "default" / "seed_42" / "run.json").is_file()


@pytest.fixture
def disk(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The json files on disk: a device and components, named by kind and selector."""
    content: dict[str, Any] = {"marker": "first"}

    def load_component(kind: str, selector: str) -> tuple[Path, dict[str, Any]]:
        return Path(f"{selector}.json"), {"kind": kind, "selector": selector, **content}

    def device_json(selector: str) -> dict[str, Any]:
        bias = {"electrode": "top", "voltage": 200.0}
        return {"det_name": selector, "bias": bias, **content}

    monkeypatch.setattr(workflow_module, "load_component", load_component)
    monkeypatch.setattr(workflow_module, "device_json", device_json)
    return content


def test_run_json_holds_the_device_file_and_the_files_the_options_name(
    started: list[Any], disk: dict[str, Any], tmp_path: Path
) -> None:
    workflow = Workflow(
        name="toy",
        job=lambda options: None,
        keys=("amplifier",),
        components={"afe": "amplifier"},
    )
    _experiment_config(tmp_path / "toy", device="dev", amplifier="standard")

    execute(workflow, _kwargs(det_name="dev", amplifier="fast", jobs=2))

    files = json.loads((tmp_path / "toy" / "runs" / "default" / "seed_42" / "run.json").read_text())["files"]
    assert files == {
        "device": {
            "det_name": "dev",
            "bias": {"electrode": "top", "voltage": 200.0},
            "marker": "first",
        },
        "afe": {"kind": "afe", "selector": "fast", "marker": "first"},
    }


def test_a_job_reads_its_files_from_run_json_and_not_from_disk(
    started: list[Any], seeded: list[int], disk: dict[str, Any], tmp_path: Path
) -> None:
    received: list[dict[str, Any]] = []
    workflow = Workflow(
        name="toy",
        job=received.append,
        keys=("amplifier",),
        components={"afe": "amplifier"},
        device=False,
    )
    _experiment_config(tmp_path / "toy", amplifier="standard")
    execute(workflow, _kwargs(amplifier=None, jobs=2))
    disk["marker"] = "edited after the run was created"

    folder = str(tmp_path / "toy" / "runs" / "default" / "seed_42")
    execute(workflow, _kwargs(amplifier=None, job_dir=folder, job_index=0, run_id=_submitted_run_id(started, folder)))

    assert received[0]["_files"] == {
        "afe": {"kind": "afe", "selector": "standard", "marker": "first"}
    }


TOY_DEVICE = Workflow(name="toy", job=lambda options: None)

BIASED = Workflow(
    name="toy",
    job=lambda options: None,
    keys=("voltage",),
    in_file={"voltage": "device.bias.voltage"},
)


def _record(folder: Path) -> dict[str, Any]:
    return json.loads((folder / "run.json").read_text())


def test_an_option_that_sits_in_a_file_takes_the_value_of_the_file_when_not_given(
    started: list[Any], disk: dict[str, Any], tmp_path: Path
) -> None:
    _experiment_config(tmp_path / "toy", device="dev", voltage=None)
    execute(BIASED, _kwargs(det_name="dev", voltage=None, jobs=2))

    record = _record(tmp_path / "toy" / "runs" / "default" / "seed_42")
    assert record["options"]["voltage"] == 200.0
    assert record["files"]["device"]["bias"]["voltage"] == 200.0


def test_an_option_that_sits_in_a_file_is_written_into_the_recorded_file_when_given(
    started: list[Any], disk: dict[str, Any], tmp_path: Path
) -> None:
    _experiment_config(tmp_path / "toy", device="dev", voltage=None)
    execute(BIASED, _kwargs(det_name="dev", voltage=300.0, jobs=2))

    record = _record(tmp_path / "toy" / "runs" / "default" / "seed_42")
    assert record["options"]["voltage"] == 300.0
    assert record["files"]["device"]["bias"] == {"electrode": "top", "voltage": 300.0}


def _folders(started: list[Any], experiment: Path) -> list[str]:
    return [str(Path(tail[-1]).relative_to(experiment / "runs")) for _, tail, _, _ in started]


def test_a_scan_runs_every_value_and_every_value_gets_a_folder_named_by_the_scanned_key(
    started: list[Any], disk: dict[str, Any], tmp_path: Path
) -> None:
    _experiment_config(tmp_path / "toy", device="dev", scan={"voltage": [200, 300]}, voltage=None)

    execute(BIASED, _kwargs(det_name="dev", voltage=None, jobs=2))

    experiment = tmp_path / "toy"
    assert _folders(started, experiment) == ["voltage_200/seed_42", "voltage_300/seed_42"]
    assert _record(experiment / "runs" / "voltage_200" / "seed_42")["options"]["voltage"] == 200
    assert _record(experiment / "runs" / "voltage_300" / "seed_42")["options"]["voltage"] == 300


def test_a_scanned_address_is_written_into_the_file_of_each_point(
    started: list[Any], disk: dict[str, Any], tmp_path: Path
) -> None:
    _experiment_config(tmp_path / "toy", device="dev", scan={"device.bias.voltage": [200, 300]})

    execute(TOY_DEVICE, _kwargs(det_name="dev", jobs=2))

    experiment = tmp_path / "toy"
    assert _folders(started, experiment) == ["bias.voltage_200/seed_42", "bias.voltage_300/seed_42"]
    unscanned = _record(experiment / "runs" / "bias.voltage_200" / "seed_42")
    scanned = _record(experiment / "runs" / "bias.voltage_300" / "seed_42")
    assert unscanned["files"]["device"]["bias"] == {"electrode": "top", "voltage": 200.0}
    assert scanned["files"]["device"]["bias"] == {"electrode": "top", "voltage": 300}
    assert scanned["options"]["device.bias.voltage"] == 300


def test_a_name_the_config_gives_an_address_names_the_folders_and_may_be_scanned(
    started: list[Any], disk: dict[str, Any], tmp_path: Path
) -> None:
    experiment = tmp_path / "toy"
    experiment.mkdir()
    config = {
        "workflow": "toy",
        "device": "dev",
        "names": {"device.bias.voltage": "bias"},
        "scan": {"bias": [200, 300]},
    }
    (experiment / "config.json").write_text(json.dumps(config))

    execute(TOY_DEVICE, _kwargs(det_name="dev", jobs=2))

    assert _folders(started, experiment) == ["bias_200/seed_42", "bias_300/seed_42"]
    scanned = _record(experiment / "runs" / "bias_300" / "seed_42")
    assert scanned["files"]["device"]["bias"]["voltage"] == 300
    assert scanned["options"]["device.bias.voltage"] == 300


def test_two_scanned_addresses_that_end_alike_stop_the_command_until_one_is_named(
    started: list[Any], disk: dict[str, Any], tmp_path: Path
) -> None:
    disk["spare"] = {"bias": {"voltage": 1.0}}
    scan = {"device.bias.voltage": [200, 300], "device.spare.bias.voltage": [1, 2]}
    _experiment_config(tmp_path / "toy", device="dev", scan=scan)

    with pytest.raises(ValueError, match="would both be 'bias.voltage'"):
        execute(TOY_DEVICE, _kwargs(det_name="dev", jobs=2))
    assert started == []

    experiment = tmp_path / "toy"
    config = {"workflow": "toy", "device": "dev", "names": {"device.spare.bias.voltage": "spare"}, "scan": scan}
    (experiment / "config.json").write_text(json.dumps(config))
    execute(TOY_DEVICE, _kwargs(det_name="dev", jobs=2))

    assert _folders(started, experiment) == [
        "bias.voltage_200_spare_1/seed_42",
        "bias.voltage_200_spare_2/seed_42",
        "bias.voltage_300_spare_1/seed_42",
        "bias.voltage_300_spare_2/seed_42",
    ]


@pytest.mark.parametrize(
    ("address", "broken"),
    [
        ("afe.gain", "no 'afe' in the files of this run"),
        ("device.bais.voltage", "no 'bais' in device"),
        ("device.bias.volt", "no 'volt' in device.bias"),
        ("device.bias.voltage.unit", "no 'unit' in device.bias.voltage"),
        ("device.bias.voltage.unit.name", "no 'unit' in device.bias.voltage"),
    ],
)
def test_an_address_that_leads_nowhere_stops_the_command_and_says_where(
    started: list[Any], disk: dict[str, Any], tmp_path: Path, address: str, broken: str
) -> None:
    _experiment_config(tmp_path / "toy", device="dev", scan={address: [1, 2]})
    with pytest.raises(ValueError, match=broken):
        execute(TOY_DEVICE, _kwargs(det_name="dev", jobs=2))

    assert started == []
    assert sorted(path.name for path in (tmp_path / "toy").iterdir()) == ["config.json"]


def test_two_scanned_options_give_every_combination_named_by_both_keys(
    started: list[Any], tmp_path: Path
) -> None:
    _gain_config(tmp_path / "toy", scan={"gain": [5, 7], "width": [1.0, 2.0]})

    execute(GAIN, _kwargs(gain=None, width=None, jobs=2))

    assert _folders(started, tmp_path / "toy") == [
        "gain_5_width_1/seed_42",
        "gain_5_width_2/seed_42",
        "gain_7_width_1/seed_42",
        "gain_7_width_2/seed_42",
    ]


def test_two_combinations_that_would_name_one_folder_stop_the_command_before_any_job(
    started: list[Any], tmp_path: Path
) -> None:
    _gain_config(tmp_path / "toy", scan={"gain": ["5_width_1", 5], "width": [2, "1_width_2"]})

    with pytest.raises(ValueError, match="gain_5_width_1_width_2"):
        execute(GAIN, _kwargs(gain=None, width=None, jobs=2))

    assert started == []
    assert sorted(path.name for path in (tmp_path / "toy").iterdir()) == ["config.json"]


def test_a_value_given_for_an_option_the_config_scans_runs_only_that_value(
    started: list[Any], tmp_path: Path
) -> None:
    experiment = tmp_path / "toy"
    experiment.mkdir()
    config = {"workflow": "toy", "set": {"width": 1.0}, "scan": {"gain": [5, 7]}}
    (experiment / "config.json").write_text(json.dumps(config))

    execute(GAIN, _kwargs(gain=9, width=None, jobs=2))

    assert _folders(started, experiment) == ["default/seed_42"]
    assert _options(experiment / "runs" / "default" / "seed_42")["gain"] == 9


def test_runs_read_the_scan_from_config_json_and_ignore_stray_scan_or_set_kwargs(
    started: list[Any], tmp_path: Path
) -> None:
    _gain_config(tmp_path / "toy", scan={"gain": [5, 7]})
    config_path = tmp_path / "toy" / "config.json"
    before = config_path.read_bytes()

    execute(GAIN, _kwargs(gain=None, width=None, scan=["gain=9"], set=["width=2.5"], seed=1, jobs=2))
    execute(GAIN, _kwargs(gain=None, width=None, seed=2, jobs=2))

    assert config_path.read_bytes() == before
    assert _folders(started, tmp_path / "toy") == [
        "gain_5/seed_1",
        "gain_7/seed_1",
        "gain_5/seed_2",
        "gain_7/seed_2",
    ]
    assert _options(tmp_path / "toy" / "runs" / "gain_5" / "seed_1")["width"] == 1.0


def test_a_scan_by_short_name_in_config_names_the_folders_without_rewriting_config(
    started: list[Any], tmp_path: Path
) -> None:
    experiment = tmp_path / "toy"
    experiment.mkdir()
    config = {"workflow": "toy", "set": {"width": 1.0}, "scan": {"g": [6, 7]}, "names": {"gain": "g"}}
    (experiment / "config.json").write_text(json.dumps(config))
    before = (experiment / "config.json").read_bytes()

    execute(GAIN, _kwargs(gain=None, width=None, seed=3, jobs=2))

    assert (experiment / "config.json").read_bytes() == before
    assert _folders(started, experiment) == ["g_6/seed_3", "g_7/seed_3"]


def test_an_option_without_a_default_can_be_scanned_and_every_value_gets_a_folder(
    started: list[Any], tmp_path: Path
) -> None:
    workflow = GAIN
    _experiment_config(tmp_path / "toy", scan={"gain": [5, 7]}, width=1.0)

    execute(workflow, _kwargs(gain=None, width=None, jobs=2))

    assert _folders(started, tmp_path / "toy") == ["gain_5/seed_42", "gain_7/seed_42"]


def _kept(experiment: Path) -> list[Path]:
    return sorted((experiment / "runs" / "default").glob("seed_42_*"))


def test_a_fixed_seed_given_other_options_runs_again_and_keeps_the_old_run(
    started: list[Any], tmp_path: Path
) -> None:
    _gain_config(tmp_path / "toy")
    execute(GAIN, _kwargs(gain=5, width=None, jobs=2))
    execute(GAIN, _kwargs(gain=7, width=None, jobs=2))

    experiment = tmp_path / "toy"
    assert [indices for _, _, indices, _ in started] == [[0, 1], [0, 1]]
    (kept,) = _kept(experiment)
    assert _options(kept)["gain"] == 5
    assert (kept / "batch" / "job_0.done").is_file()
    assert _options(experiment / "runs" / "default" / "seed_42")["gain"] == 7


def test_a_fixed_seed_runs_again_when_a_file_it_uses_changed(
    started: list[Any], disk: dict[str, Any], tmp_path: Path
) -> None:
    _experiment_config(tmp_path / "toy", device="dev", voltage=None)
    execute(BIASED, _kwargs(det_name="dev", voltage=None, jobs=2))
    disk["marker"] = "edited"
    execute(BIASED, _kwargs(det_name="dev", voltage=None, jobs=2))

    assert [indices for _, _, indices, _ in started] == [[0, 1], [0, 1]]
    assert len(_kept(tmp_path / "toy")) == 1


@pytest.mark.parametrize(
    ("first", "second"), [("abc", "def"), ("abc+dirty", "abc+dirty")]
)
def test_a_fixed_seed_runs_again_under_another_commit_or_uncommitted_changes(
    started: list[Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    first: str,
    second: str,
) -> None:
    monkeypatch.setattr(workflow_module, "_commit", lambda: first)
    _gain_config(tmp_path / "toy")
    execute(GAIN, _kwargs(gain=None, width=None, jobs=2))
    monkeypatch.setattr(workflow_module, "_commit", lambda: second)
    execute(GAIN, _kwargs(gain=None, width=None, jobs=2))

    assert [indices for _, _, indices, _ in started] == [[0, 1], [0, 1]]
    assert len(_kept(tmp_path / "toy")) == 1


def test_the_finished_jobs_of_a_folder_come_from_the_workflow_and_device_its_config_names(
    started: list[Any], disk: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = Workflow(name="other", job=lambda options: None, keys=("gain",))
    monkeypatch.setattr(workflow_module, "WORKFLOWS", {})
    for workflow in (BIASED, other):
        workflow.attach(argparse.ArgumentParser())
    _experiment_config(tmp_path / "toy", device="dev", scan={"voltage": [200, 300]}, voltage=None)
    _experiment_config(tmp_path / "other", name="other", device="dev", gain=5)
    execute(BIASED, _kwargs(det_name="dev", voltage=None, jobs=2))
    execute(other, _kwargs(det_name="dev", gain=None, jobs=1))

    points = workflow_module.finished_in(tmp_path / "toy")

    assert [(name, options["voltage"], [index for _, index in done]) for name, options, done in points] == [
        ("voltage_200", 200, [0, 1]),
        ("voltage_300", 300, [0, 1]),
    ]
    assert [(name, options, len(done)) for name, options, done in workflow_module.finished_in(tmp_path / "other")] == [
        ("", {"gain": 5}, 1)
    ]


def test_a_folder_that_is_no_experiment_or_whose_workflow_has_no_command_is_refused(
    started: list[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(workflow_module, "WORKFLOWS", {})
    _gain_config(tmp_path / "toy")
    execute(GAIN, _kwargs(gain=None, width=None, jobs=2))

    with pytest.raises(ValueError, match="not an experiment folder"):
        workflow_module.finished_in(tmp_path / "toy" / "runs" / "default" / "seed_42")
    with pytest.raises(ValueError, match="no command runs its workflow 'toy'"):
        workflow_module.finished_in(tmp_path / "toy")


def _finished(experiment: Path) -> list[tuple[str, int, list[str]]]:
    """Per point: its folder name, its gain, and the seed folders of its finished jobs."""
    points = workflow_module.finished(GAIN, _kwargs(), experiment)
    return [
        (name, options["gain"], [f"{folder.name}:{index}" for folder, index in done])
        for name, options, done in points
    ]


def test_finished_lists_every_point_with_the_jobs_of_all_its_seed_folders(
    started: list[Any], tmp_path: Path
) -> None:
    _gain_config(tmp_path / "toy", scan={"gain": [5, 7]})
    execute(GAIN, _kwargs(gain=None, width=None, seed=1, jobs=2))
    execute(GAIN, _kwargs(gain=None, width=None, seed=2, jobs=1))

    assert _finished(tmp_path / "toy") == [
        ("gain_5", 5, ["seed_1:0", "seed_1:1", "seed_2:0"]),
        ("gain_7", 7, ["seed_1:0", "seed_1:1", "seed_2:0"]),
    ]


def test_finished_leaves_out_seed_folders_that_ran_with_other_options(
    started: list[Any], tmp_path: Path
) -> None:
    _gain_config(tmp_path / "toy")
    execute(GAIN, _kwargs(gain=None, width=None, seed=1, jobs=2))
    execute(GAIN, _kwargs(gain=None, width=2.0, seed=2, jobs=2))

    assert _finished(tmp_path / "toy") == [("", 5, ["seed_1:0", "seed_1:1"])]


def test_finished_leaves_out_a_folder_kept_aside_and_takes_any_commit(
    started: list[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(workflow_module, "_commit", lambda: "abc+dirty")
    _gain_config(tmp_path / "toy")
    execute(GAIN, _kwargs(gain=None, width=None, seed=1, jobs=2))
    execute(GAIN, _kwargs(gain=None, width=None, seed=1, jobs=1))
    monkeypatch.setattr(workflow_module, "_commit", lambda: "def")
    execute(GAIN, _kwargs(gain=None, width=None, seed=2, jobs=1))

    assert _finished(tmp_path / "toy") == [("", 5, ["seed_1:0", "seed_2:0"])]


def _point_seeds(started: list[Any], seeded: list[int], experiment: Path, **given: Any) -> list[list[int]]:
    """Job seeds of the two points of a gain scan, for job indices 0 and 1."""
    execute(GAIN, _kwargs(gain=None, width=None, jobs=2, **given))
    seeds = []
    for point in ("gain_5", "gain_7"):
        seeded.clear()
        folder = str(experiment / "runs" / point / "seed_42")
        run_id = _submitted_run_id(started, folder)
        for index in (0, 1):
            execute(GAIN, _kwargs(gain=None, width=None, job_dir=folder, job_index=index, run_id=run_id))
        seeds.append(list(seeded))
    return seeds


def test_points_draw_independent_deterministic_job_seeds_and_record_job_seeds(
    started: list[Any], seeded: list[int], tmp_path: Path
) -> None:
    _gain_config(tmp_path / "toy", scan={"gain": [5, 7]})
    five, seven = _point_seeds(started, seeded, tmp_path / "toy")
    assert not set(five) & set(seven)
    assert five[0] != five[1]
    assert five == [nodes.job_seed(42, 0, {"gain": 5}), nodes.job_seed(42, 1, {"gain": 5})]
    assert seven == [nodes.job_seed(42, 0, {"gain": 7}), nodes.job_seed(42, 1, {"gain": 7})]
    record = _record(tmp_path / "toy" / "runs" / "gain_5" / "seed_42")
    assert "same_seeds" not in record and "measured" not in record
    assert record["axes"] == {"gain": 5}
    assert record["job_seeds"] == {"0": five[0], "1": five[1]}


def test_same_seeds_in_config_json_is_refused(tmp_path: Path) -> None:
    flat = tmp_path / "flat"
    flat.mkdir()
    (flat / "config.json").write_text(
        json.dumps({"workflow": "toy", "set": {"gain": 5, "width": 1.0}, "scan": {}, "same_seeds": True})
    )
    with pytest.raises(ValueError, match="same_seeds is no longer a config.json key"):
        workflow_module.read_config(GAIN, flat)

    sectioned = tmp_path / "sectioned"
    sectioned.mkdir()
    (sectioned / "config.json").write_text(
        json.dumps(
            {
                "workflow": "toy",
                "device": "dev",
                "deposit": {"beam": "beta", "plots": 7, "limit": None},
                "current": {"plots": 3},
                "readout": {"amplifier": "standard"},
                "analysis": {"cuts": [1, 2]},
                "names": {},
                "same_seeds": False,
            }
        )
    )
    with pytest.raises(ValueError, match="no same_seeds in a config.json"):
        workflow_module.read_config(_in_sections([]), sectioned)


def _plain(**given: Any) -> dict[str, Any]:
    """The options of a command of a workflow without seeds."""
    kwargs: dict[str, Any] = {"batch": False, "mem": 1, "dry_run": False}
    return {**kwargs, "_entry_command_prefix": ("toy",), **given}


def test_without_seeds_the_job_of_every_point_runs_in_the_point_folder_at_every_command(
    started: list[Any], tmp_path: Path
) -> None:
    received: list[dict[str, Any]] = []
    workflow = Workflow(
        name="toy", job=received.append, keys=("x",),
        device=False, seeds=False,
    )
    _experiment_config(tmp_path / "toy", scan={"x": [1, 2]}, x=1)

    execute(workflow, _plain())
    execute(workflow, _plain())

    experiment = tmp_path / "toy"
    assert [options["_run_path"] for options in received] == [
        str(experiment / "runs" / "x_1"),
        str(experiment / "runs" / "x_2"),
    ] * 2
    assert "seed" not in received[0]
    record = _record(experiment / "runs" / "x_2")
    assert record["run_id"]
    assert {k: v for k, v in record.items() if k != "run_id"} == {
        "point": "x_2", "commit": "abc", "options": {"x": 2}, "files": {}, "jobs": 1,
    }
    assert [(name, len(done)) for name, _, done in
            workflow_module.finished(workflow, _plain(), experiment)] == [("x_1", 1), ("x_2", 1)]


def test_a_workflow_that_names_its_folder_has_its_experiment_there_wherever_the_command_is_run(
    started: list[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    received: list[dict[str, Any]] = []
    workflow = Workflow(
        name="toy", job=received.append, keys=("x",),
        device=False, seeds=False, folder=lambda kwargs: Path(kwargs["inside"]) / "toy",
    )
    here = tmp_path / "another toy"
    here.mkdir()
    (here / "config.json").write_text(json.dumps({"workflow": "toy", "set": {"x": 5}}))
    _experiment_config(tmp_path / "first" / "toy", x=1)
    _experiment_config(tmp_path / "second" / "toy", x=2)
    monkeypatch.chdir(here)

    execute(workflow, _plain(inside=str(tmp_path / "first")))
    execute(workflow, _plain(inside=str(tmp_path / "second"), x=2))

    assert [(options["_run_path"], options["x"]) for options in received] == [
        (str(tmp_path / "first" / "toy" / "runs" / "default"), 1),
        (str(tmp_path / "second" / "toy" / "runs" / "default"), 2),
    ]
    assert json.loads((tmp_path / "second" / "toy" / "config.json").read_text())["set"] == {"x": 2}


def test_without_seeds_a_point_run_with_another_record_is_run_again_in_its_place(
    started: list[Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def job(options: dict[str, Any]) -> None:
        if options["x"] == 5:
            raise RuntimeError("the second run fails")

    workflow = Workflow(
        name="toy", job=job, keys=("x",), device=False, seeds=False
    )
    _experiment_config(tmp_path / "toy", x=1)
    execute(workflow, _plain())

    with pytest.raises(RuntimeError):
        execute(workflow, _plain(x=5))

    experiment = tmp_path / "toy"
    assert "the old run is replaced" in capsys.readouterr().out
    assert _record(experiment / "runs" / "default")["options"] == {"x": 5}
    assert sorted(path.name for path in (experiment / "runs").iterdir() if not path.name.startswith(".")) == ["default"]
    assert not (experiment / "runs" / "default" / "batch" / "job_0.done").exists()


def _other_options(old: dict[str, Any], record: dict[str, Any]) -> str | None:
    """Only the options make a run out of date; the old record may hold more."""
    return None if old["options"] == record["options"] else "x changed"


def test_what_a_job_wrote_into_run_json_stays_until_the_workflow_says_the_run_is_out_of_date(
    started: list[Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    experiment = tmp_path / "toy"
    seen: list[Any] = []

    def job(options: dict[str, Any]) -> None:
        record = _record(experiment / "runs" / "default")
        seen.append(record.get("written by the job"))
        (experiment / "runs" / "default" / "run.json").write_text(
            json.dumps({**record, "written by the job": options["x"]})
        )

    workflow = Workflow(
        name="toy", job=job, keys=("x",), device=False, seeds=False
    )
    _experiment_config(tmp_path / "toy", x=1)
    execute(workflow, _plain())
    execute(workflow, _plain())  # the rule of the lifecycle: what the job wrote does not count
    assert seen == [None, 1]

    workflow = Workflow(
        name="toy", job=job, keys=("x",),
        device=False, seeds=False, outdated=_other_options,
    )
    monkeypatch.setattr(workflow_module, "_commit", lambda: "def+dirty")
    execute(workflow, _plain())
    assert seen == [None, 1, 1]
    assert _record(experiment / "runs" / "default")["commit"] == "def+dirty"
    assert [len(done) for _, _, done in
            workflow_module.finished(workflow, _plain(), experiment)] == [1]

    execute(workflow, _plain(x=5))
    assert seen == [None, 1, 1, None]
    assert "the old run is replaced: x changed" in capsys.readouterr().out


def test_without_seeds_a_point_whose_folder_begins_with_seed_counts_as_finished(
    started: list[Any], tmp_path: Path
) -> None:
    workflow = Workflow(
        name="toy", job=lambda options: None, keys=("seed_layer",),
        device=False, seeds=False,
    )
    _experiment_config(tmp_path / "toy", scan={"seed_layer": [1, 2]}, seed_layer=1)

    execute(workflow, _plain())

    points = workflow_module.finished(workflow, _plain(), tmp_path / "toy")
    assert [(name, len(done)) for name, _, done in points] == [("seed_layer_1", 1), ("seed_layer_2", 1)]


def test_each_of_several_points_runs_in_a_process_of_its_own_and_one_failing_leaves_the_rest(
    started: list[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran: list[int] = []
    commands: list[list[str]] = []

    def job(options: dict[str, Any]) -> None:
        ran.append(options["x"])
        if options["x"] == 2:
            raise RuntimeError("no field at this bias")

    workflow = Workflow(
        name="toy", job=job, keys=("x",), device=False, seeds=False
    )
    _experiment_config(tmp_path / "toy", scan={"x": [1, 2, 3]}, x=1)

    def own_process(workflow, kwargs, words: list[str]) -> None:
        """What the command `words` does in its process, and how it ends there."""
        commands.append(words)
        run_id = words[words.index("--run-id") + 1] if "--run-id" in words else None
        try:
            execute(workflow, _plain(job_dir=words[-1], run_id=run_id))
        except RuntimeError as error:
            raise workflow_module.subprocess.CalledProcessError(1, words) from error

    monkeypatch.setattr(workflow_module, "_own_process", own_process)
    experiment = tmp_path / "toy"

    with pytest.raises(SystemExit) as stopped:
        execute(workflow, _plain())

    assert ran == [1, 2, 3]
    assert commands == [
        [
            "toy",
            "--run-id",
            _record(experiment / "runs" / name)["run_id"],
            "--job-dir",
            str(experiment / "runs" / name),
        ]
        for name in ("x_1", "x_2", "x_3")
    ]
    assert "1 of 3 points failed" in str(stopped.value)
    assert str(experiment / "runs" / "x_2") in str(stopped.value)
    assert [len(done) for _, _, done in
            workflow_module.finished(workflow, _plain(), experiment)] == [1, 0, 1]

    commands.clear()
    with pytest.raises(RuntimeError, match="no field at this bias"):
        execute(workflow, _plain(x=2))
    assert commands == []


@pytest.fixture
def ran() -> list[tuple[str, Any]]:
    """What the slices of CHAIN ran: (slice, the value of its own option)."""
    return []


def _chain(ran: list[tuple[str, Any]], fail: str | None = None) -> Workflow:
    """A job of three slices: the source, then the bias written into the device, then the amplifier."""

    def piece(name: str, key: str) -> Slice:
        def run(options: dict[str, Any]) -> None:
            if name == fail:
                raise RuntimeError(name)
            ran.append((name, options[key]))

        last = key == "amplifier"  # the electronics: it reads its file, and measures nothing
        return Slice(name, run, keys=(key,), kinds=("afe",) if last else (), new_events=not last)

    return Workflow(
        name="toy",
        slices=(piece("deposits", "source"), piece("currents", "voltage"), piece("waveforms", "amplifier")),
        keys=("source", "voltage", "amplifier"),
        components={"afe": "amplifier"},
        in_file={"voltage": "device.bias.voltage"},
    )


def _chain_kwargs(**given: Any) -> dict[str, Any]:
    options = {"det_name": "dev", "source": None, "voltage": None, "amplifier": None, "until": None}
    return _kwargs(**{**options, **given})


def test_a_job_runs_its_slices_in_order_and_a_second_command_runs_none_again(
    started: list[Any], seeded: list[int], disk: dict[str, Any], ran: list[tuple[str, Any]], tmp_path: Path
) -> None:
    _chain_config(tmp_path / "toy")
    execute(_chain(ran), _chain_kwargs())
    execute(_chain(ran), _chain_kwargs())

    assert ran == [("deposits", "beta"), ("currents", 200.0), ("waveforms", "standard")]


@pytest.mark.parametrize(
    ("changed", "again"),
    [
        ({"amplifier": "fast"}, [("waveforms", "fast")]),
        ({"voltage": 300.0}, [("currents", 300.0), ("waveforms", "standard")]),
    ],
)
def test_an_option_of_a_later_slice_runs_that_slice_and_the_ones_after_it_again_in_place(
    started: list[Any],
    seeded: list[int],
    disk: dict[str, Any],
    ran: list[tuple[str, Any]],
    tmp_path: Path,
    changed: dict[str, Any],
    again: list[tuple[str, Any]],
) -> None:
    _chain_config(tmp_path / "toy")
    execute(_chain(ran), _chain_kwargs())
    del ran[:]

    execute(_chain(ran), _chain_kwargs(**changed))

    assert ran == again
    assert _kept(tmp_path / "toy") == []
    (key, value), = changed.items()
    assert _record(tmp_path / "toy" / "runs" / "default" / "seed_42")["options"][key] == value


@pytest.mark.parametrize("changed", [{"amplifier": "other"}, {"source": "alpha"}])
def test_a_change_to_a_seed_folder_whose_job_runs_is_refused_and_leaves_it_as_it_was(
    started: list[Any],
    seeded: list[int],
    disk: dict[str, Any],
    ran: list[tuple[str, Any]],
    tmp_path: Path,
    changed: dict[str, Any],
) -> None:
    _chain_config(tmp_path / "toy")
    execute(_chain(ran), _chain_kwargs())
    folder = tmp_path / "toy" / "runs" / "default" / "seed_42"
    before = (folder / "run.json").read_text()
    marks = sorted(path.name for path in (folder / "batch").glob("*.done"))
    del ran[:]
    held = workflow_module._lock(folder / "batch" / "job_0.lock", "job 0")  # job 0 runs

    with pytest.raises(SystemExit) as stopped:
        execute(_chain(ran), _chain_kwargs(**changed))
    held.close()

    assert stopped.value.code not in (0, None)
    assert f"{folder}" in str(stopped.value) and "did not take effect" in str(stopped.value)
    assert ran == [] and _kept(tmp_path / "toy") == []
    assert (folder / "run.json").read_text() == before
    assert sorted(path.name for path in (folder / "batch").glob("*.done")) == marks


def test_a_job_whose_run_json_changed_while_it_ran_has_no_mark_and_its_node_is_of_what_it_read(
    started: list[Any], seeded: list[int], disk: dict[str, Any], tmp_path: Path
) -> None:
    folder = tmp_path / "toy" / "runs" / "default" / "seed_42"

    def waveforms(options: dict[str, Any]) -> None:
        (Path(options["_node_paths"]["waveforms"]) / "waveforms.h5").write_text("made with the old amplifier")
        record = json.loads((folder / "run.json").read_text())
        record["options"]["amplifier"] = "other"  # another command, meanwhile
        (folder / "run.json").write_text(json.dumps(record))

    chain = _chain([])
    workflow = replace(chain, slices=(*chain.slices[:2], replace(chain.slices[2], run=waveforms)))
    _chain_config(tmp_path / "toy")

    with pytest.raises(RuntimeError, match="run.json changed"):
        execute(workflow, _chain_kwargs())

    assert not (folder / "batch" / "waveforms_0.done").exists()
    assert (folder / "batch" / "currents_0.done").exists()
    (node,) = (tmp_path / "toy" / "nodes" / "waveforms").glob("*/node.json")
    assert json.loads(node.read_text())["inputs"]["settings"]["amplifier"] == "standard"
    assert (node.parent / "waveforms.h5").read_text() == "made with the old amplifier"


def test_an_option_of_the_first_slice_runs_the_whole_job_again_and_keeps_the_old_run(
    started: list[Any], seeded: list[int], disk: dict[str, Any], ran: list[tuple[str, Any]], tmp_path: Path
) -> None:
    _chain_config(tmp_path / "toy")
    execute(_chain(ran), _chain_kwargs())
    del ran[:]

    execute(_chain(ran), _chain_kwargs(source="alpha"))

    assert ran == [("deposits", "alpha"), ("currents", 200.0), ("waveforms", "standard")]
    assert len(_kept(tmp_path / "toy")) == 1


def test_a_file_only_a_later_slice_reads_does_not_run_the_earlier_slices_again(
    started: list[Any],
    seeded: list[int],
    disk: dict[str, Any],
    ran: list[tuple[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _chain_config(tmp_path / "toy")
    execute(_chain(ran), _chain_kwargs())
    del ran[:]
    loaded = workflow_module.load_component
    monkeypatch.setattr(
        workflow_module, "load_component", lambda kind, name: (loaded(kind, name)[0], {"edited": kind})
    )

    execute(_chain(ran), _chain_kwargs())

    assert ran == [("waveforms", "standard")]


def test_until_stops_after_a_slice_and_the_next_command_goes_on_from_there(
    started: list[Any], seeded: list[int], disk: dict[str, Any], ran: list[tuple[str, Any]], tmp_path: Path
) -> None:
    _chain_config(tmp_path / "toy")
    execute(_chain(ran), _chain_kwargs(until="currents"))

    assert ran == [("deposits", "beta"), ("currents", 200.0)]
    assert not (tmp_path / "toy" / "runs" / "default" / "seed_42" / "batch" / "job_0.done").exists()

    execute(_chain(ran), _chain_kwargs())

    assert ran[2:] == [("waveforms", "standard")]
    assert (tmp_path / "toy" / "runs" / "default" / "seed_42" / "batch" / "job_0.done").exists()


def test_a_slice_that_fails_leaves_the_ones_before_it_done(
    started: list[Any], seeded: list[int], disk: dict[str, Any], ran: list[tuple[str, Any]], tmp_path: Path
) -> None:
    _chain_config(tmp_path / "toy")
    with pytest.raises(RuntimeError, match="currents"):
        execute(_chain(ran, fail="currents"), _chain_kwargs())

    execute(_chain(ran), _chain_kwargs())

    assert ran == [("deposits", "beta"), ("currents", 200.0), ("waveforms", "standard")]


def test_until_twice_leaves_no_job_to_start_and_does_not_list_the_later_slices(
    started: list[Any],
    seeded: list[int],
    disk: dict[str, Any],
    ran: list[tuple[str, Any]],
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    _chain_config(tmp_path / "toy")
    execute(_chain(ran), _chain_kwargs(until="currents"))
    capsys.readouterr()

    execute(_chain(ran), _chain_kwargs(until="currents"))

    lines = capsys.readouterr().out.splitlines()
    assert lines[0].endswith("seed_42: jobs []")
    assert [line.split() for line in lines[1:]] == [["deposits", "reused"], ["currents", "reused"]]


def test_under_another_commit_no_slice_runs_again_and_a_note_tells_it(
    started: list[Any],
    seeded: list[int],
    disk: dict[str, Any],
    ran: list[tuple[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _chain_config(tmp_path / "toy")
    execute(_chain(ran), _chain_kwargs())
    del ran[:]
    monkeypatch.setattr(workflow_module, "_commit", lambda: "def+dirty")

    execute(_chain(ran), _chain_kwargs())

    assert ran == [] and _kept(tmp_path / "toy") == []
    assert "was run by abc, the code is def+dirty now" in capsys.readouterr().out


def test_without_seeds_a_run_out_of_date_runs_every_slice_again_in_its_folder(
    started: list[Any], disk: dict[str, Any], ran: list[tuple[str, Any]], tmp_path: Path
) -> None:
    workflow = replace(_chain(ran), seeds=False)
    _chain_config(tmp_path / "toy")
    execute(workflow, _chain_kwargs())
    del ran[:]

    execute(workflow, _chain_kwargs(source="alpha"))

    assert ran == [("deposits", "alpha"), ("currents", 200.0), ("waveforms", "standard")]
    assert _record(tmp_path / "toy" / "runs" / "default")["options"]["source"] == "alpha"


def _marks(folder: Path) -> list[str]:
    return sorted(path.name for path in (folder / "batch").glob("*.done"))


def test_scanning_voltage_shares_upstream_deposits_and_branches_downstream_slices(
    started: list[Any], seeded: list[int], disk: dict[str, Any], ran: list[tuple[str, Any]], tmp_path: Path
) -> None:
    _chain_config(tmp_path / "toy", scan={"voltage": [200, 300]})
    execute(_chain(ran), _chain_kwargs())

    assert ran == [
        ("deposits", "beta"),
        ("currents", 200),
        ("waveforms", "standard"),
        ("currents", 300),
        ("waveforms", "standard"),
    ]
    experiment = tmp_path / "toy"
    assert "deposits_0.done" in _marks(experiment / "runs" / "default" / "seed_42")
    assert "currents_0.done" in _marks(experiment / "runs" / "voltage_300" / "seed_42")
    assert len(seeded) == 5
    # Upstream deposits ran once; branched currents & waveforms draw independent seeds per point.
    assert seeded[0] == nodes.slice_seed(42, 0, "deposits", {})
    assert seeded[1] != seeded[3]
    assert seeded[2] != seeded[4]
    assert seeded[1] == nodes.slice_seed(42, 0, "currents", {"voltage": 200})
    assert seeded[3] == nodes.slice_seed(42, 0, "currents", {"voltage": 300})

    record_200 = _record(experiment / "runs" / "voltage_200" / "seed_42")
    assert record_200["job_seeds"]["0"] == {
        "deposits": seeded[0],
        "currents": seeded[1],
        "waveforms": seeded[2],
    }
    dep_node = json.loads((experiment / "points.json").read_text())["voltage_200"]["nodes"]["deposits"][0]
    dep_record = nodes.read(experiment / "nodes" / "deposits" / dep_node)
    assert dep_record["inputs"]["seed"] == dep_record["job"]["seed"] == seeded[0]
    cur_node = json.loads((experiment / "points.json").read_text())["voltage_200"]["nodes"]["currents"][0]
    cur_record = nodes.read(experiment / "nodes" / "currents" / cur_node)
    assert cur_record["inputs"]["seed"] == cur_record["job"]["seed"] == seeded[1]

    # Different master --seed gives upstream deposits an independent seed and node as well.
    seeded.clear()
    execute(_chain(ran), _chain_kwargs(seed=43))
    assert seeded[0] == nodes.slice_seed(43, 0, "deposits", {})
    dep_node_43 = json.loads((experiment / "points.json").read_text())["voltage_200"]["nodes"]["deposits"][0]
    assert dep_node_43 != dep_node


def test_another_name_of_a_point_leaves_the_seeds_of_its_jobs_as_they_are(
    started: list[Any], seeded: list[int], disk: dict[str, Any], ran: list[tuple[str, Any]], tmp_path: Path
) -> None:
    _chain_config(tmp_path / "toy", scan={"voltage": [200, 300]})
    execute(_chain(ran), _chain_kwargs())
    named_by_voltage = list(seeded)
    shutil.rmtree(tmp_path / "toy")
    (tmp_path / "toy").mkdir()
    (tmp_path / "toy" / "config.json").write_text(
        json.dumps(
            {
                "workflow": "toy",
                "device": "dev",
                "set": {"source": "beta", "voltage": None, "amplifier": "standard"},
                "scan": {"bias": [200, 300]},
                "names": {"voltage": "bias"},
            }
        )
    )
    del seeded[:]

    execute(_chain(ran), _chain_kwargs())

    assert (tmp_path / "toy" / "runs" / "bias_300" / "seed_42").is_dir()
    assert seeded == named_by_voltage


def test_points_that_branch_at_the_electronics_share_upstream_and_draw_independent_child_seeds(
    started: list[Any], seeded: list[int], disk: dict[str, Any], ran: list[tuple[str, Any]], tmp_path: Path
) -> None:
    _chain_config(tmp_path / "toy", scan={"amplifier": ["standard", "fast"]})
    execute(_chain(ran), _chain_kwargs())

    assert [name for name, _ in ran] == ["deposits", "currents", "waveforms", "waveforms"]
    assert len(set(seeded)) == 4
    assert seeded == [
        nodes.slice_seed(42, 0, "deposits", {}),
        nodes.slice_seed(42, 0, "currents", {}),
        nodes.slice_seed(42, 0, "waveforms", {"amplifier": "standard"}),
        nodes.slice_seed(42, 0, "waveforms", {"amplifier": "fast"}),
    ]


def test_the_points_are_views_of_the_nodes_and_points_json_is_their_table(
    started: list[Any], seeded: list[int], disk: dict[str, Any], ran: list[tuple[str, Any]], tmp_path: Path
) -> None:
    _chain_config(tmp_path / "toy", scan={"amplifier": ["standard", "fast"]})
    execute(_chain(ran), _chain_kwargs())
    experiment = tmp_path / "toy"

    table = json.loads((experiment / "points.json").read_text())
    assert sorted(table) == ["amplifier_fast", "amplifier_standard"]  # each by its value, the usual one too
    assert table["amplifier_fast"]["values"] == {"amplifier": "fast"}
    fast, unscanned = table["amplifier_fast"]["nodes"], table["amplifier_standard"]["nodes"]
    assert fast["deposits"] == unscanned["deposits"] and fast["currents"] == unscanned["currents"]
    assert fast["waveforms"] != unscanned["waveforms"]
    latest = experiment / "points"
    assert not os.path.lexists(latest / "default")  # no point of a scan is the one without it
    # the table through the last whole run, itself a link into a node of its own
    assert os.readlink(experiment / "points.json") == ".views/current/points.json"
    assert os.readlink(experiment / ".views" / "current" / "points.json").startswith(
        "../../nodes/table/"
    )
    for point, nodes_of_point in (("amplifier_fast", fast), ("amplifier_standard", unscanned)):
        for piece, listed in nodes_of_point.items():
            (node,) = listed  # one job
            link = latest / point / piece
            assert os.readlink(link) == f"../../../../nodes/{piece}/{node}"
            assert json.loads((link / "node.json").read_text())["state"] == "done"


def test_flat_views_follow_job_count_and_reuse_the_same_node(
    started: list[Any],
    seeded: list[int],
    disk: dict[str, Any],
    ran: list[tuple[str, Any]],
    tmp_path: Path,
) -> None:
    root = _chain_config(tmp_path / "toy")
    execute(_chain(ran), _chain_kwargs())
    stage = root / "deposits"
    assert stage.is_symlink() and (stage / "node.json").is_file()
    first = stage.resolve(strict=True)
    assert first.parent == root / "nodes" / "deposits"
    assert not (root / "points").exists()
    assert not (stage / "0").exists()

    chain = _chain(ran)
    execute(chain, _chain_kwargs(jobs=2))
    # The fixture records pool submissions. Finish the submitted job and
    # publish only once its real slice nodes exist.
    ((_, tail, [index], _),) = started
    generation = tail[tail.index("--generation") + 1]
    assert stage.resolve(strict=True) == first
    workflow_module._run_job(
        chain, {"job_dir": tail[-1], "job_index": index, "generation": generation}
    )
    assert workflow_module.publish_latest(
        root, generation, analysed=False, pieces=chain.slices
    )
    assert sorted(path.name for path in stage.iterdir()) == ["0", "1"]
    assert (stage / "0").resolve(strict=True) == first
    other = (stage / "1").resolve(strict=True)
    assert first != other

    execute(_chain(ran), _chain_kwargs(jobs=1))
    assert stage.resolve(strict=True) == first
    assert (other / "node.json").is_file()
    assert not (first / "0").exists()


def test_switching_between_stages_and_scan_points_keeps_the_old_views_until_publication(
    started: list[Any],
    seeded: list[int],
    disk: dict[str, Any],
    ran: list[tuple[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = _chain_config(tmp_path / "toy")
    execute(_chain(ran), _chain_kwargs())
    current = root / ".views" / "current"
    stage = root / "deposits"
    scan = root / "points"
    table = root / "points.json"
    first = stage.resolve(strict=True)
    old = current.readlink(), table.read_bytes()
    config = root / "config.json"
    fixed = config.read_text()
    config.write_text(
        json.dumps({**json.loads(fixed), "scan": {"amplifier": ["standard", "fast"]}})
    )
    replace_link = os.replace

    def interrupt(source: Any, target: Any) -> None:
        if Path(target) == current:
            assert stage.resolve(strict=True) == first
            assert table.read_bytes() == old[1]
            raise OSError("interrupted publication")
        replace_link(source, target)

    with monkeypatch.context() as patched:
        patched.setattr(os, "replace", interrupt)
        with pytest.raises(OSError, match="interrupted publication"):
            execute(_chain(ran), _chain_kwargs())
    assert (current.readlink(), table.read_bytes()) == old
    assert stage.resolve(strict=True) == first
    assert not os.path.lexists(scan)
    assert _dangling(root) == []

    execute(_chain(ran), _chain_kwargs())
    assert not os.path.lexists(stage)
    assert set(path.name for path in scan.iterdir()) == set(
        json.loads(table.read_text())
    )
    assert (scan / "amplifier_standard" / "deposits").resolve(strict=True) == first
    config.write_text(fixed)
    execute(_chain(ran), _chain_kwargs())
    assert stage.resolve(strict=True) == first
    assert not os.path.lexists(scan)
    assert _dangling(root) == []


def test_the_table_of_a_published_run_names_the_analysis_node_of_its_points(tmp_path: Path) -> None:
    root = tmp_path / "toy"
    with workflow_module.views_lock(root):
        generation = workflow_module._new_generation(root, "seed_1")
    view = root / ".views" / generation
    table = workflow_module._table_node(root, {"default": {"values": {}, "nodes": {}, "measures": {}}})
    nodes.link(view / "points.json", table / "points.json")
    analysis = nodes.node_dir(root, "analysis", "0123456789ab")
    nodes.finish(nodes.start(analysis, "analysis", {"slice": "analysis"}, {}))
    nodes.link(view / "analysis", analysis)

    assert workflow_module.publish_latest(root, generation, analysed=True, pieces=[])

    rows = json.loads((root / "points.json").read_text())
    assert rows == {"default": {"values": {}, "nodes": {"analysis": "0123456789ab"}, "measures": {}}}
    assert (view / "points.json").resolve() == (workflow_module._table_node(root, rows) / "points.json").resolve()
    assert (view / "points.json").resolve() != (table / "points.json").resolve()


def test_a_command_that_runs_points_of_its_own_leaves_the_table_of_the_experiment(
    started: list[Any], seeded: list[int], disk: dict[str, Any], ran: list[tuple[str, Any]], tmp_path: Path
) -> None:
    _chain_config(tmp_path / "toy", scan={"amplifier": ["standard", "fast"]})
    execute(_chain(ran), _chain_kwargs())
    table = (tmp_path / "toy" / "points.json").read_text()

    execute(_chain(ran), _chain_kwargs(source="alpha", amplifier="standard"), register=False)

    assert (tmp_path / "toy" / "points.json").read_text() == table


def test_an_experiment_that_begins_to_scan_has_no_default_point_any_more(
    started: list[Any], seeded: list[int], disk: dict[str, Any], ran: list[tuple[str, Any]], tmp_path: Path
) -> None:
    points = tmp_path / "toy" / "points"
    _chain_config(tmp_path / "toy")
    execute(_chain(ran), _chain_kwargs())
    assert not os.path.lexists(points)
    assert (points.parent / "deposits" / "node.json").is_file()

    _chain_config(tmp_path / "toy", scan={"amplifier": ["standard", "fast"]})
    execute(_chain(ran), _chain_kwargs())
    assert _views(points) == ["amplifier_fast", "amplifier_standard"]
    assert not os.path.lexists(points.parent / "deposits")

    # The usual amplifier is no point of this scan: it has no view, though its
    # point still holds the deposits and the currents the two points read.
    _chain_config(tmp_path / "toy", scan={"amplifier": ["fast", "faster"]})
    execute(_chain(ran), _chain_kwargs())
    assert _views(points) == ["amplifier_fast", "amplifier_faster"]
    assert (points / "amplifier_faster" / "deposits" / "node.json").is_file()


def test_a_point_that_only_holds_slices_of_the_points_asked_has_no_view(
    started: list[Any], seeded: list[int], disk: dict[str, Any], ran: list[tuple[str, Any]], tmp_path: Path
) -> None:
    _chain_config(tmp_path / "toy", scan={"amplifier": ["fast", "faster"]})
    execute(_chain(ran), _chain_kwargs())

    assert ("deposits", "beta") in ran  # run once, by the point of the usual amplifier
    assert _views(tmp_path / "toy" / "points") == ["amplifier_fast", "amplifier_faster"]


def _views(generation: Path) -> list[str]:
    """The points a generation of views shows."""
    return sorted(path.name for path in generation.iterdir() if path.is_dir() and path.name != "analysis")


def _counting(ran: list[tuple[str, Any]], monkeypatch: pytest.MonkeyPatch) -> Workflow:
    """The chain with two options that say how much, not what: the events of
    the deposits and the pictures of the currents. Registered, as a command is."""
    chain = _chain(ran)
    deposits = replace(chain.slices[0], keys=("source", "events"), counts=("events",))
    currents = replace(chain.slices[1], keys=("voltage", "draw"), counts=("draw",))
    workflow = replace(
        chain,
        slices=(deposits, currents, chain.slices[2]),
        keys=(*chain.keys, "events", "draw"),
    )
    monkeypatch.setitem(workflow_module.WORKFLOWS, "toy", workflow)
    return workflow


def _counted(**given: Any) -> dict[str, Any]:
    return _chain_kwargs(**{"events": None, "draw": None, **given})


def _counting_config(tmp_path: Path) -> Path:
    """config.json of the toy experiment of _counting, its settings as they were."""
    return _chain_config(tmp_path / "toy", events=1, draw=0)


def test_runs_of_other_seeds_and_numbers_of_events_add_to_the_jobs_of_a_point(
    started: list[Any],
    seeded: list[int],
    disk: dict[str, Any],
    ran: list[tuple[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workflow = _counting(ran, monkeypatch)
    experiment = tmp_path / "toy"
    _counting_config(tmp_path)
    execute(workflow, _counted())
    # given on the command line, it is not written into config.json; its jobs count all the same
    execute(workflow, _counted(events=40, seed=7))
    assert json.loads((experiment / "config.json").read_text())["set"]["events"] == 1

    ((name, values, jobs, others),) = workflow_module.jobs_of_points(experiment)

    assert (name, values, len(jobs), others) == ("default", {}, 2, [])
    assert workflow_module.batches(jobs) == "seed 42: 1 job, seed 7: 1 job"
    events = {
        json.loads((experiment / "nodes" / "deposits" / mine["deposits"] / "node.json").read_text())["inputs"][
            "settings"
        ]["events"]
        for _, mine in jobs
    }
    assert events == {1, 40}


def test_a_run_that_measured_something_else_is_not_among_the_jobs_of_the_point(
    started: list[Any],
    seeded: list[int],
    disk: dict[str, Any],
    ran: list[tuple[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workflow = _counting(ran, monkeypatch)
    experiment = tmp_path / "toy"
    _counting_config(tmp_path)
    execute(workflow, _counted())
    execute(workflow, _counted(seed=7))

    execute(workflow, _counted(source="alpha", seed=8))  # the point is of this source now
    ((_, _, jobs, others),) = workflow_module.jobs_of_points(experiment)
    assert len(jobs) == 1 and others == [(2, {"source": "beta"})]
    assert workflow_module.set_apart(others) == ["2 jobs measured something else and are not counted: source=beta"]

    execute(workflow, _counted(voltage=300.0, seed=9))  # and of this bias, with the usual source
    assert [len(jobs) for _, _, jobs, _ in workflow_module.jobs_of_points(experiment)] == [1]

    execute(workflow, _counted())
    assert [len(jobs) for _, _, jobs, _ in workflow_module.jobs_of_points(experiment)] == [2]

    disk["marker"] = "second"  # the files of the device and of the components changed
    execute(workflow, _counted(seed=10))
    assert [len(jobs) for _, _, jobs, _ in workflow_module.jobs_of_points(experiment)] == [1]


def test_points_that_read_the_same_deposits_through_other_electronics_each_have_their_job(
    started: list[Any],
    seeded: list[int],
    disk: dict[str, Any],
    ran: list[tuple[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workflow = _counting(ran, monkeypatch)
    _experiment_config(
        tmp_path / "toy",
        device="dev",
        scan={"amplifier": ["standard", "fast"]},
        source="beta",
        voltage=None,
        amplifier="standard",
        events=1,
        draw=0,
    )
    execute(workflow, _counted())

    points = workflow_module.jobs_of_points(tmp_path / "toy")

    assert [(name, len(jobs), others) for name, _, jobs, others in points] == [
        ("amplifier_fast", 1, []),
        ("amplifier_standard", 1, []),
    ]  # the job of the other point is counted there: it is not set apart here
    (_, fast), (_, standard) = points[0][2][0], points[1][2][0]
    assert fast["deposits"] == standard["deposits"] and fast["waveforms"] != standard["waveforms"]


def test_a_run_without_a_seed_is_told_by_its_time(
    started: list[Any],
    seeded: list[int],
    disk: dict[str, Any],
    ran: list[tuple[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workflow = _counting(ran, monkeypatch)
    _counting_config(tmp_path)
    monkeypatch.setattr(workflow_module.time, "strftime", lambda form: "2026_1122_190512")
    monkeypatch.setattr(workflow_module.secrets, "token_hex", lambda size: "beef")
    execute(workflow, _counted(seed=None))
    execute(workflow, _counted(seed=3, jobs=None))

    ((_, _, jobs, _),) = workflow_module.jobs_of_points(tmp_path / "toy")

    assert workflow_module.batches(jobs) == "seed 3: 1 job, the run of 2026_1122_190512_beef, without --seed: 1 job"


def test_deposits_drawn_and_not_drawn_are_one_job_and_their_events_count_once(
    started: list[Any],
    seeded: list[int],
    disk: dict[str, Any],
    ran: list[tuple[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workflow = _counting(ran, monkeypatch)
    experiment = tmp_path / "toy"
    _counting_config(tmp_path)
    monkeypatch.setattr(workflow_module.time, "strftime", lambda form: "aside")
    execute(workflow, _counted())
    execute(workflow, _counted(draw=5))

    assert len(list((experiment / "nodes" / "currents").glob("*/node.json"))) == 2  # the same deposits, drifted twice
    assert [len(jobs) for _, _, jobs, _ in workflow_module.jobs_of_points(experiment)] == [1]


def test_a_job_counts_when_its_slices_have_their_nodes_or_one_of_them_ended_it(
    started: list[Any],
    seeded: list[int],
    disk: dict[str, Any],
    ran: list[tuple[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from raser.lifecycle import slices

    def nothing(options: dict[str, Any]) -> None:
        raise slices.Ended

    workflow = _counting(ran, monkeypatch)
    experiment = tmp_path / "toy"
    _counting_config(tmp_path)
    with pytest.raises(ValueError, match="no points.json"):
        workflow_module.jobs_of_points(experiment)
    failing = replace(workflow, slices=(workflow.slices[0], _chain(ran, fail="currents").slices[1], workflow.slices[2]))
    with pytest.raises(RuntimeError, match="currents"):
        execute(failing, _counted())
    assert not (experiment / "points.json").exists()  # a run that failed is not shown as the last whole one
    # no currents, no waveforms
    assert [len(jobs) for _, _, jobs, _ in workflow_module.jobs_of_points(experiment, _shown(experiment))] == [0]

    ending = replace(workflow, slices=(replace(workflow.slices[0], run=nothing), *workflow.slices[1:]))
    execute(ending, _counted(seed=7))
    ((_, _, jobs, _),) = workflow_module.jobs_of_points(experiment, _shown(experiment, "seed_7"))
    assert [sorted(mine) for _, mine in jobs] == [["deposits"]]  # it recorded no event


def test_a_node_still_being_written_is_no_node_of_a_job(
    started: list[Any],
    seeded: list[int],
    disk: dict[str, Any],
    ran: list[tuple[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workflow = _counting(ran, monkeypatch)
    experiment = tmp_path / "toy"
    _counting_config(tmp_path)
    failing = replace(workflow, slices=(*workflow.slices[:2], _chain(ran, fail="waveforms").slices[2]))
    with pytest.raises(RuntimeError, match="waveforms"):
        execute(failing, _counted())

    assert len(list((experiment / "nodes" / "waveforms").glob("*.part/node.json"))) == 1  # what the last slice left
    assert [len(jobs) for _, _, jobs, _ in workflow_module.jobs_of_points(experiment, _shown(experiment))] == [0]


def _shown(experiment: Path, label: str = "seed_42") -> str:
    """The generation of the views of the run of `label` now."""
    return os.readlink(experiment / ".views" / f".{label}")


def _events_of(experiment: Path, jobs: list[tuple[Path, dict[str, str]]]) -> dict[int, Any]:
    """The seed of the run of each job -> the number of events its deposits were asked for."""
    records = [nodes.read(experiment / "nodes" / "deposits" / chain["deposits"]) for _, chain in jobs]
    return {record["job"]["master_seed"]: record["inputs"]["settings"]["events"] for record in records}


def test_jobs_of_one_seed_hold_the_same_events_and_the_one_of_the_most_is_counted(
    started: list[Any],
    seeded: list[int],
    disk: dict[str, Any],
    ran: list[tuple[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    counting = _counting(ran, monkeypatch)
    # the deposits are drawn too: the number of their events comes before that of their pictures
    deposits = replace(counting.slices[0], keys=("source", "events", "draw"), counts=("events", "draw"))
    workflow = replace(counting, slices=(deposits, *counting.slices[1:]))
    monkeypatch.setitem(workflow_module.WORKFLOWS, "toy", workflow)
    experiment = tmp_path / "toy"
    _counting_config(tmp_path)
    monkeypatch.setattr(workflow_module.time, "strftime", lambda form: "aside")
    numbers = (  # a config gives a number as text as well: "10" is more than "2", and than 2
        (42, ((1, 0), (40, 0))),
        (7, ((40, 0), (1, 0))),
        (8, ((3, 0), (2, 5))),
        (9, (("2", 0), ("10", 0))),
        (10, ((10, 0), ("2", 0))),
    )
    for seed, runs in numbers:
        for events, draw in runs:  # the smaller number of events is the first of the larger one
            execute(workflow, _counted(events=events, draw=draw, seed=seed))

    ((_, _, jobs, others),) = workflow_module.jobs_of_points(experiment)

    assert _events_of(experiment, jobs) == {42: 40, 7: 40, 8: 3, 9: "10", 10: 10}
    assert len(jobs) == 5 and others == []


def test_jobs_of_one_seed_that_count_their_events_in_two_ways_are_refused(
    started: list[Any],
    seeded: list[int],
    disk: dict[str, Any],
    ran: list[tuple[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Events recorded and events generated are not the same number of
    events: the two jobs share events, and how many is not known."""
    counting = _counting(ran, monkeypatch)
    deposits = replace(counting.slices[0], keys=("source", "events", "generated"), counts=("events", "generated"))
    workflow = replace(
        counting,
        slices=(deposits, *counting.slices[1:]),
        keys=(*counting.keys, "generated"),
        exclusive=(("events", "generated"),),
    )
    monkeypatch.setitem(workflow_module.WORKFLOWS, "toy", workflow)
    _counting_config(tmp_path)
    monkeypatch.setattr(workflow_module.time, "strftime", lambda form: "aside")
    execute(workflow, _counted(generated=None))
    execute(workflow, _counted(generated=40))  # leaves out the events of the config

    with pytest.raises(ValueError, match="point default.*counted by (events and by generated|generated and by events).*nodes/deposits/"):
        workflow_module.jobs_of_points(tmp_path / "toy")


def test_a_position_that_ended_does_not_finish_the_job_for_the_other_position(
    started: list[Any],
    seeded: list[int],
    disk: dict[str, Any],
    ran: list[tuple[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from raser.lifecycle import slices

    def nothing(options: dict[str, Any]) -> None:
        raise slices.Ended

    def broken(options: dict[str, Any]) -> None:
        raise RuntimeError("currents.b")

    def with_runs(workflow: Workflow, **runs: Any) -> Workflow:
        pieces = tuple(replace(piece, run=runs.get(piece.name, piece.run)) for piece in workflow.slices)
        return replace(workflow, slices=pieces)

    workflow = _positions(ran)
    monkeypatch.setitem(workflow_module.WORKFLOWS, "toy", workflow)
    experiment = tmp_path / "toy"
    _positions_config(tmp_path)
    ending = with_runs(workflow, **{"currents.a": nothing})
    with pytest.raises(RuntimeError, match="currents.b"):
        execute(with_runs(ending, **{"currents.b": broken}), _chain_kwargs())

    failed = _shown(experiment)
    assert workflow_module.complete_points(experiment, failed) == []  # a ended, b has no currents
    assert [len(jobs) for _, _, jobs, _ in workflow_module.jobs_of_points(experiment, failed)] == [0]

    execute(ending, _chain_kwargs())

    assert workflow_module.complete_points(experiment) == ["default"]
    ((_, _, ((_, chain),), _),) = workflow_module.jobs_of_points(experiment)
    assert sorted(chain) == ["currents.a", "currents.b", "deposits", "reconstruction.b", "trigger.b"]


def test_an_experiment_whose_jobs_begin_at_several_slices_is_not_counted(
    started: list[Any],
    seeded: list[int],
    disk: dict[str, Any],
    ran: list[tuple[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A slice that names no slice it reads reads the one before it, here the
    shared field: the currents read no deposits, and a job begins twice."""
    chain = _chain(ran)
    shared = Shared(ready=lambda options, files: tmp_path, start=lambda kwargs, options, files: None)
    field = Slice("field", lambda options: None, shared=shared, needs=())
    workflow = replace(chain, slices=(chain.slices[0], field, *chain.slices[1:]))
    monkeypatch.setitem(workflow_module.WORKFLOWS, "toy", workflow)
    _chain_config(tmp_path / "toy")
    execute(workflow, _chain_kwargs())

    with pytest.raises(NotImplementedError, match="deposits, currents each read no other slice"):
        workflow_module.jobs_of_points(tmp_path / "toy")


def test_a_point_whose_settings_drop_slices_is_complete_by_the_slices_it_runs(
    started: list[Any],
    seeded: list[int],
    disk: dict[str, Any],
    ran: list[tuple[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reconstructing from the deposits runs no current and no trigger: the
    point is complete without their nodes, and the analysis may run."""
    full = _positions(ran)
    deposits, reconstruction = full.slices[0], replace(full.slices[5], needs=("deposits",))

    def by_hits(options: dict[str, Any]) -> tuple:
        return (deposits, reconstruction) if options.get("hits") == "deposit" else full.slices

    workflow = replace(full, keys=(*full.keys, "hits"), own_keys=("hits",), reslice=by_hits)
    monkeypatch.setitem(workflow_module.WORKFLOWS, "toy", workflow)
    _experiment_config(
        tmp_path / "toy", device="dev", source="beta", voltage=None, trigger=1.0, threshold=10.0, hits="deposit"
    )

    execute(workflow, _chain_kwargs())

    assert ran == [("deposits", "beta"), ("reconstruction.a", 10.0)]
    assert workflow_module.complete_points(tmp_path / "toy") == ["default"]


def _positions(ran: list[tuple[str, Any]]) -> Workflow:
    """Two positions over one deposit: a current, a trigger and a
    reconstruction of each, the positions meeting only at the deposit."""

    def piece(name: str, key: str, needs: tuple) -> Slice:
        def run(options: dict[str, Any]) -> None:
            ran.append((name, options[key]))

        return Slice(name, run, keys=(key,), needs=needs)

    return Workflow(
        name="toy",
        slices=(
            piece("deposits", "source", ()),
            piece("currents.a", "voltage", ("deposits",)),
            piece("currents.b", "voltage", ("deposits",)),
            piece("trigger.a", "trigger", ("currents.a",)),
            piece("trigger.b", "trigger", ("currents.b",)),
            piece("reconstruction.a", "threshold", ("trigger.a", "currents.a")),
            piece("reconstruction.b", "threshold", ("trigger.b", "currents.b")),
        ),
        keys=("source", "voltage", "trigger", "threshold"),
        in_file={"voltage": "device.bias.voltage"},
    )


def _positions_config(tmp_path: Path) -> Path:
    """config.json of the toy experiment of _positions, its settings as they were."""
    return _experiment_config(
        tmp_path / "toy", device="dev", source="beta", voltage=None, trigger=1.0, threshold=10.0
    )


def test_the_positions_over_one_deposit_are_one_job(
    started: list[Any],
    seeded: list[int],
    disk: dict[str, Any],
    ran: list[tuple[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workflow = _positions(ran)
    monkeypatch.setitem(workflow_module.WORKFLOWS, "toy", workflow)
    _positions_config(tmp_path)

    execute(workflow, _chain_kwargs())

    ((name, values, jobs, others),) = workflow_module.jobs_of_points(tmp_path / "toy")
    assert (name, values, len(jobs), others) == ("default", {}, 1, [])
    ((_, chain),) = jobs
    assert sorted(chain) == [
        "currents.a",
        "currents.b",
        "deposits",
        "reconstruction.a",
        "reconstruction.b",
        "trigger.a",
        "trigger.b",
    ]


def test_another_threshold_gives_the_point_the_new_reconstructions_of_its_one_job(
    started: list[Any],
    seeded: list[int],
    disk: dict[str, Any],
    ran: list[tuple[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workflow = _positions(ran)
    monkeypatch.setitem(workflow_module.WORKFLOWS, "toy", workflow)
    experiment = tmp_path / "toy"
    _positions_config(tmp_path)
    execute(workflow, _chain_kwargs())
    before = {
        name: {
            record["node"]
            for record in (
                nodes.read(path.parent)
                for path in (experiment / "nodes" / workflow_module.stage_of(name)).glob("*/node.json")
            )
            if record["inputs"]["slice"] == name
        }
        for name in ("reconstruction.a", "reconstruction.b")
    }

    execute(workflow, _chain_kwargs(threshold=20.0))

    ((_, _, jobs, others),) = workflow_module.jobs_of_points(experiment)
    assert len(jobs) == 1
    ((_, chain),) = jobs
    for name in ("reconstruction.a", "reconstruction.b"):
        node = nodes.node_dir(experiment, workflow_module.stage_of(name), chain[name]) / "node.json"
        assert json.loads(node.read_text())["inputs"]["settings"]["threshold"] == 20.0
        assert chain[name] not in before[name]
    assert others == [(1, {"threshold": 10.0})]


def test_the_positions_of_two_seeds_are_two_jobs(
    started: list[Any],
    seeded: list[int],
    disk: dict[str, Any],
    ran: list[tuple[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workflow = _positions(ran)
    monkeypatch.setitem(workflow_module.WORKFLOWS, "toy", workflow)
    experiment = tmp_path / "toy"
    _positions_config(tmp_path)
    execute(workflow, _chain_kwargs(seed=1))
    execute(workflow, _chain_kwargs(seed=2))

    ((_, _, jobs, others),) = workflow_module.jobs_of_points(experiment)
    assert (len(jobs), others) == (2, [])
    seven = [
        "currents.a",
        "currents.b",
        "deposits",
        "reconstruction.a",
        "reconstruction.b",
        "trigger.a",
        "trigger.b",
    ]
    assert [sorted(chain) for _, chain in jobs] == [seven, seven]
    (_, first), (_, second) = jobs
    assert first["deposits"] != second["deposits"]
    for _, chain in jobs:
        for name in ("currents.a", "currents.b"):
            node = nodes.node_dir(experiment, workflow_module.stage_of(name), chain[name]) / "node.json"
            assert json.loads(node.read_text())["inputs"]["upstream"]["deposits"] == chain["deposits"]


def test_each_job_of_a_point_has_nodes_of_its_own(
    started: list[Any], seeded: list[int], disk: dict[str, Any], ran: list[tuple[str, Any]], tmp_path: Path
) -> None:
    _chain_config(tmp_path / "toy")
    execute(_chain(ran), _chain_kwargs(jobs=3))

    # the jobs on the cluster have not run: the table is in the generation of the run, not yet shown as the last
    assert not (tmp_path / "toy" / "points.json").exists()
    generation = tmp_path / "toy" / ".views" / _shown(tmp_path / "toy")
    table = json.loads((generation / "points.json").read_text())["default"]["nodes"]

    assert {piece: len(set(listed)) for piece, listed in table.items()} == {
        "deposits": 3,
        "currents": 3,
        "waveforms": 3,
    }


def test_an_option_set_back_takes_the_nodes_written_before_and_runs_nothing(
    started: list[Any],
    seeded: list[int],
    disk: dict[str, Any],
    ran: list[tuple[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    times = iter(["first", "second"])  # the names of the runs kept aside
    monkeypatch.setattr(
        workflow_module.time, "strftime", lambda form: next(times) if form == "%Y_%m%d_%H%M%S" else "20261210_120000"
    )
    _chain_config(tmp_path / "toy")
    execute(_chain(ran), _chain_kwargs())
    execute(_chain(ran), _chain_kwargs(source="alpha"))
    del ran[:]

    execute(_chain(ran), _chain_kwargs(source="beta"))

    assert ran == []
    assert len(list((tmp_path / "toy" / "nodes" / "deposits").glob("*/node.json"))) == 2
    link = tmp_path / "toy" / "deposits"
    assert json.loads((link / "node.json").read_text())["inputs"]["settings"]["source"] == "beta"


def test_a_slice_that_failed_leaves_no_node_and_runs_again(
    started: list[Any], seeded: list[int], disk: dict[str, Any], ran: list[tuple[str, Any]], tmp_path: Path
) -> None:
    _chain_config(tmp_path / "toy")
    with pytest.raises(RuntimeError, match="currents"):
        execute(_chain(ran, fail="currents"), _chain_kwargs())

    half = [path for path in (tmp_path / "toy" / "nodes" / "currents").iterdir() if path.is_dir()]
    assert [path.name.endswith(".part") for path in half] == [True]
    del ran[:]
    execute(_chain(ran), _chain_kwargs())

    assert ran == [("currents", 200.0), ("waveforms", "standard")]
    whole = [path for path in (tmp_path / "toy" / "nodes" / "currents").iterdir() if path.is_dir()]
    assert [path.name.endswith(".part") for path in whole] == [False]


def test_a_slice_that_ends_the_job_leaves_a_node_that_says_so_and_none_after_it(
    started: list[Any], seeded: list[int], disk: dict[str, Any], ran: list[tuple[str, Any]], tmp_path: Path
) -> None:
    from raser.lifecycle import slices

    def nothing(options: dict[str, Any]) -> None:
        raise slices.Ended

    chain = _chain(ran)
    workflow = replace(chain, slices=(replace(chain.slices[0], run=nothing), *chain.slices[1:]))
    _chain_config(tmp_path / "toy")

    execute(workflow, _chain_kwargs())
    execute(workflow, _chain_kwargs())

    (node,) = (tmp_path / "toy" / "nodes" / "deposits").glob("*/node.json")
    assert json.loads(node.read_text())["state"] == "ended"
    assert ran == [] and not (tmp_path / "toy" / "nodes" / "currents").exists()
    assert (tmp_path / "toy" / "runs" / "default" / "seed_42" / "batch" / "job_0.done").exists()


def test_the_slices_before_the_scanned_one_stay_in_the_unscanned_point(
    started: list[Any], seeded: list[int], disk: dict[str, Any], ran: list[tuple[str, Any]], tmp_path: Path
) -> None:
    _chain_config(tmp_path / "toy", scan={"voltage": [200, 300]})
    execute(_chain(ran), _chain_kwargs())

    assert ran == [
        ("deposits", "beta"),
        ("currents", 200),
        ("waveforms", "standard"),
        ("currents", 300),
        ("waveforms", "standard"),
    ]
    experiment = tmp_path / "toy"
    assert _marks(experiment / "runs" / "default" / "seed_42") == ["deposits_0.done"]
    assert _marks(experiment / "runs" / "voltage_200" / "seed_42") == [
        "currents_0.done",
        "job_0.done",
        "waveforms_0.done",
    ]
    assert _marks(experiment / "runs" / "voltage_300" / "seed_42") == [
        "currents_0.done",
        "job_0.done",
        "waveforms_0.done",
    ]


def test_the_unscanned_point_runs_only_the_slices_other_points_have_in_it(
    started: list[Any], seeded: list[int], disk: dict[str, Any], ran: list[tuple[str, Any]], tmp_path: Path
) -> None:
    _chain_config(tmp_path / "toy", scan={"amplifier": ["fast", "slow"]})
    execute(_chain(ran), _chain_kwargs())

    assert ran == [
        ("deposits", "beta"),
        ("currents", 200.0),
        ("waveforms", "fast"),
        ("waveforms", "slow"),
    ]
    experiment = tmp_path / "toy"
    assert _marks(experiment / "runs" / "default" / "seed_42") == ["currents_0.done", "deposits_0.done"]
    assert _marks(experiment / "runs" / "amplifier_slow" / "seed_42") == ["job_0.done", "waveforms_0.done"]
    points = workflow_module.finished(_chain(ran), _chain_kwargs(), experiment)
    assert [(name, len(done)) for name, _, done in points] == [("amplifier_fast", 1), ("amplifier_slow", 1)]


def test_a_slice_is_told_the_node_of_every_slice_and_writes_into_its_own(
    started: list[Any], seeded: list[int], disk: dict[str, Any], tmp_path: Path
) -> None:
    told: list[tuple[str, Any, dict[str, str], int]] = []

    def piece(name: str, key: str) -> Slice:
        def run(options: dict[str, Any]) -> None:
            told.append((name, options[key], dict(options["_node_paths"]), options["seed"]))

        return Slice(name, run, keys=(key,))

    workflow = Workflow(
        name="toy",
        slices=(piece("deposits", "source"), piece("currents", "voltage")),
        keys=("source", "voltage"),
        in_file={"voltage": "device.bias.voltage"},
    )
    _experiment_config(tmp_path / "toy", device="dev", scan={"voltage": [300, 400]}, source="beta", voltage=None)
    execute(workflow, _chain_kwargs())
    alone = len(told)
    _experiment_config(tmp_path / "toy", device="dev", scan={"voltage": [300]}, source="beta", voltage=None)
    execute(workflow, _chain_kwargs())

    experiment = tmp_path / "toy"
    assert [(name, value) for name, value, _, _ in told[:alone]] == [
        ("deposits", "beta"),
        ("currents", 300),
        ("currents", 400),
    ]
    at_300, at_400 = told[1][2], told[2][2]
    # The deposits both points read are one node, whole; each writes currents of its own.
    assert Path(at_300["deposits"]).parent == experiment / "nodes" / "deposits"
    assert (Path(at_300["deposits"]) / "node.json").is_file()
    assert at_400["deposits"] == at_300["deposits"]
    assert Path(at_300["currents"]).parent == experiment / "nodes" / "currents"
    assert at_300["currents"].endswith(".part") and at_400["currents"].endswith(".part")
    assert at_300["currents"] != at_400["currents"]
    assert told[alone:] == []  # the second command finds everything done


def test_a_point_whose_earlier_slice_failed_elsewhere_is_not_started_and_is_reported(
    started: list[Any], seeded: list[int], disk: dict[str, Any], ran: list[tuple[str, Any]], tmp_path: Path
) -> None:
    _chain_config(tmp_path / "toy", scan={"voltage": [300, 400]})
    with pytest.raises(SystemExit, match="wait for deposits"):
        execute(_chain(ran, fail="deposits"), _chain_kwargs())

    assert ran == []


def _seeds_of_slices(name: str, scan: dict[str, Any]) -> dict[tuple[str, Any], int]:
    """(slice, the value of its own option) -> its seed, for one command of the workflow `name`."""
    told: dict[tuple[str, Any], int] = {}

    def piece(name: str, key: str) -> Slice:
        return Slice(name, lambda options: told.update({(name, options[key]): options["seed"]}), keys=(key,))

    workflow = Workflow(
        name=name,
        slices=(piece("deposits", "source"), piece("currents", "voltage")),
        keys=("source", "voltage"),
        in_file={"voltage": "device.bias.voltage"},
    )
    _experiment_config(Path.cwd() / name, device="dev", scan=scan, source="beta", voltage=None)
    execute(workflow, _chain_kwargs())
    return told


def test_each_slice_draws_independent_seeds_on_its_branch_and_shares_upstream_seed(
    started: list[Any], seeded: list[int], disk: dict[str, Any]
) -> None:
    unscanned = _seeds_of_slices("one", {})
    scanned = _seeds_of_slices("other", {"voltage": [300, 400]})

    assert unscanned["deposits", "beta"] != unscanned["currents", 200.0]
    assert scanned["deposits", "beta"] == unscanned["deposits", "beta"]
    assert scanned["currents", 300] != scanned["currents", 400]
    assert scanned["currents", 300] == nodes.slice_seed(42, 0, "currents", {"voltage": 300})
    assert scanned["currents", 400] == nodes.slice_seed(42, 0, "currents", {"voltage": 400})


def test_a_second_command_starts_no_job_in_a_point_that_only_holds_slices_of_others(
    started: list[Any],
    seeded: list[int],
    disk: dict[str, Any],
    ran: list[tuple[str, Any]],
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    _chain_config(tmp_path / "toy", scan={"amplifier": ["fast", "slow"]})
    execute(_chain(ran), _chain_kwargs())
    capsys.readouterr()

    execute(_chain(ran), _chain_kwargs())

    lines = capsys.readouterr().out.splitlines()
    assert lines[0].endswith("toy/runs/default/seed_42: jobs []")
    assert [line.split() for line in lines[1:3]] == [["deposits", "reused"], ["currents", "reused"]]
    assert lines[3].endswith("amplifier_fast/seed_42: jobs []")


def test_a_slice_does_not_start_while_one_before_it_is_not_done_where_it_is_held(tmp_path: Path) -> None:
    from raser.lifecycle import slices

    ran: list[str] = []
    chain = (Slice("deposits", lambda options: ran.append("deposits")), Slice("currents", lambda options: ran.append("currents")))
    folders = {"deposits": tmp_path / "upstream", "currents": tmp_path / "here"}
    for folder in folders.values():
        (folder / "batch").mkdir(parents=True)

    with pytest.raises(RuntimeError, match="currents of job 0 needs deposits"):
        slices.run(chain, folders, 0, {}, ["currents"], lambda piece: None)
    assert ran == []

    slices.mark(folders["deposits"], 0, "deposits").touch()
    assert slices.run(chain, folders, 0, {}, ["currents"], lambda piece: None)
    assert ran == ["currents"]


def test_a_slice_that_ends_the_job_leaves_it_done_and_the_later_slices_unrun_in_every_point(tmp_path: Path) -> None:
    from raser.lifecycle import slices

    ran: list[str] = []

    def no_event(options) -> None:
        ran.append("deposits")
        raise slices.Ended

    chain = (
        Slice("deposits", no_event),
        Slice("currents", lambda options: ran.append("currents")),
        Slice("waveforms", lambda options: ran.append("waveforms")),
    )
    here = {name: tmp_path / "here" for name in ("deposits", "currents", "waveforms")}
    other = {**here, "waveforms": tmp_path / "other"}  # a point that only has its own waveforms
    for folder in (tmp_path / "here", tmp_path / "other"):
        (folder / "batch").mkdir(parents=True)

    assert slices.run(chain, here, 0, {}, ["deposits", "currents", "waveforms"], lambda piece: None)
    assert slices.run(chain, other, 0, {}, ["waveforms"], lambda piece: None)
    assert ran == ["deposits"]

    # a job that did record events is not held back by the one that ended
    assert slices.run(chain[1:], here, 1, {}, ["currents", "waveforms"], lambda piece: None)
    assert ran == ["deposits", "currents", "waveforms"]


def test_a_mark_cut_short_by_a_kill_leaves_the_slice_to_run_again_and_does_not_lose_its_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raser.lifecycle import slices

    ran: list[str] = []

    def no_event(options) -> None:
        ran.append("deposits")
        raise slices.Ended

    chain = (Slice("deposits", no_event), Slice("currents", lambda options: ran.append("currents")))
    folders = {name: tmp_path for name in ("deposits", "currents")}
    (tmp_path / "batch").mkdir()

    def killed(self, text, *args, **kwargs):
        open(self, "w").close()  # the file is opened, then the process is killed
        raise KeyboardInterrupt

    with monkeypatch.context() as patched:
        patched.setattr(Path, "write_text", killed)
        with pytest.raises(KeyboardInterrupt):
            slices.run(chain, folders, 0, {}, ["deposits", "currents"], lambda piece: None)

    assert slices.run(chain, folders, 0, {}, ["deposits", "currents"], lambda piece: None)
    assert ran == ["deposits", "deposits"]


def test_a_job_killed_after_its_last_slice_mark_is_done_at_the_next_command(
    started: list[Any], seeded: list[int], disk: dict[str, Any], ran: list[tuple[str, Any]], tmp_path: Path
) -> None:
    _chain_config(tmp_path / "toy")
    execute(_chain(ran), _chain_kwargs())
    whole = tmp_path / "toy" / "runs" / "default" / "seed_42" / "batch" / "job_0.done"
    whole.unlink()
    ran.clear()

    execute(_chain(ran), _chain_kwargs())

    assert ran == []
    assert whole.exists()


def test_a_file_read_by_a_function_of_the_app_is_judged_and_handed_to_the_job_as_it_was_read(
    started: list[Any], seeded: list[int], disk: dict[str, Any], ran: list[tuple[str, Any]], tmp_path: Path
) -> None:
    circuit = {"R1": {"ohm": 470.0}}  # what the SPICE file of the amplifier holds
    handed: list[Any] = []

    def waveforms(options: dict[str, Any]) -> None:
        ran.append(("waveforms", options["amplifier"]))
        handed.append(options["_files"]["afe"])

    chain = _chain(ran)
    last = replace(chain.slices[2], run=waveforms)
    workflow = replace(
        chain, slices=(*chain.slices[:2], last), readers={"afe": lambda name: {"name": name, **circuit}}
    )
    _chain_config(tmp_path / "toy")

    execute(workflow, _chain_kwargs())
    execute(workflow, _chain_kwargs())
    circuit["R1"] = {"ohm": 499.0}  # the file is edited
    execute(workflow, _chain_kwargs())

    assert ran == [("deposits", "beta"), ("currents", 200.0), ("waveforms", "standard"), ("waveforms", "standard")]
    assert handed == [{"name": "standard", "R1": {"ohm": 470.0}}, {"name": "standard", "R1": {"ohm": 499.0}}]


def test_what_a_slice_returns_is_kept_with_its_mark_and_does_not_end_the_job(tmp_path: Path) -> None:
    from raser.lifecycle import slices

    ran: list[str] = []
    field = {"field": {"folder": "work/dev/field", "commit": "abc"}}
    chain = (
        Slice("currents", lambda options: field),
        Slice("waveforms", lambda options: ran.append("waveforms")),
    )
    folders = {name: tmp_path for name in ("currents", "waveforms")}
    (tmp_path / "batch").mkdir()

    assert slices.run(chain, folders, 0, {}, ["currents", "waveforms"], lambda piece: None)

    assert slices.notes(tmp_path, 0, "currents") == field
    assert slices.notes(tmp_path, 0, "waveforms") == {}
    assert ran == ["waveforms"]


def test_a_folder_or_a_job_that_another_process_holds_is_not_run_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path))
    monkeypatch.setattr(workflow_module, "_commit", lambda: "abc")
    ran: list[int] = []
    toy = Workflow(name="toy", job=lambda options: ran.append(1), device=False, seeds=False)
    _experiment_config(tmp_path / "toy")
    folder = tmp_path / "toy" / "runs" / "default"
    other = workflow_module._lock(workflow_module._folder_lock(folder), "toy")  # another command

    with pytest.raises(workflow_module.Running):
        execute(toy, _plain())
    assert not (folder / "run.json").exists()

    other.close()
    execute(toy, _plain())
    job = workflow_module._lock(folder / "batch" / "job_0.lock", "job 0")  # the job runs elsewhere
    with pytest.raises(workflow_module.Running):
        workflow_module._run_job(toy, {"job_dir": str(folder)})
    job.close()
    assert ran == [1]


def test_a_command_that_finds_a_folder_held_leaves_the_config_as_it_was(
    started: list[Any], tmp_path: Path
) -> None:
    _gain_config(tmp_path / "toy")
    execute(GAIN, _kwargs(gain=None, width=None, jobs=2))
    config = (tmp_path / "toy" / "config.json").read_text()
    other = workflow_module._lock(workflow_module._folder_lock(tmp_path / "toy" / "runs" / "default" / "seed_42"), "seed_42")

    with pytest.raises(workflow_module.Running):
        execute(GAIN, _kwargs(gain=7, width=None, jobs=2))
    other.close()

    assert (tmp_path / "toy" / "config.json").read_text() == config


def test_while_one_command_holds_the_config_another_waits_for_it_and_config_stays_unchanged(
    started: list[Any], tmp_path: Path
) -> None:
    _gain_config(tmp_path / "toy", scan={"gain": [7, 8]})
    config_path = tmp_path / "toy" / "config.json"
    before = config_path.read_bytes()
    execute(GAIN, _kwargs(gain=None, width=None, jobs=2))
    other = workflow_module._lock(tmp_path / ".toy.config.lock", "toy")  # another command reads the config

    with pytest.raises(workflow_module.Running, match="toy"):
        execute(GAIN, _kwargs(gain=None, width=None, jobs=2, seed=43))
    other.close()
    assert config_path.read_bytes() == before

    execute(GAIN, _kwargs(gain=None, width=None, jobs=2, seed=43))
    execute(GAIN, _kwargs(gain=None, width=None, jobs=2, seed=44))
    assert config_path.read_bytes() == before
    assert _folders(started, tmp_path / "toy")[-4:] == [
        "gain_7/seed_43",
        "gain_8/seed_43",
        "gain_7/seed_44",
        "gain_8/seed_44",
    ]


def test_a_file_system_that_cannot_lock_warns_and_lets_the_run_go_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refuse(handle, how):
        raise OSError(errno.ENOLCK, "No locks available")

    monkeypatch.setattr(workflow_module.fcntl, "flock", refuse)

    assert workflow_module._lock(tmp_path / "x.lock", "x") is None
    assert "cannot be locked here (No locks available)" in capsys.readouterr().out


def test_more_jobs_asked_of_a_seed_folder_add_to_it_and_do_not_make_it_out_of_date(
    started: list[Any], tmp_path: Path
) -> None:
    _experiment_config(tmp_path / "toy")
    execute(TOY, _kwargs(jobs=3))
    first_record = json.loads((tmp_path / "toy" / "runs" / "default" / "seed_42" / "run.json").read_text())
    first_seeds = first_record["job_seeds"]
    assert list(first_seeds) == ["0", "1", "2"]

    execute(TOY, _kwargs(jobs=5))
    second_record = json.loads((tmp_path / "toy" / "runs" / "default" / "seed_42" / "run.json").read_text())
    assert [jobs for _, _, jobs, _ in started] == [[0, 1, 2], [3, 4]]
    assert second_record["jobs"] == 5
    assert list(second_record["job_seeds"]) == ["0", "1", "2", "3", "4"]
    assert {k: second_record["job_seeds"][k] for k in ("0", "1", "2")} == first_seeds
    # _what_a_job_reads excludes job_seeds and jobs so in-flight jobs still publish cleanly.
    assert workflow_module._what_a_job_reads(first_record) == workflow_module._what_a_job_reads(second_record)

    (tmp_path / "toy" / "runs" / "default" / "seed_42" / "batch" / "job_1.done").unlink()  # a job to redo with fewer asked
    execute(TOY, _kwargs(jobs=3))
    assert json.loads((tmp_path / "toy" / "runs" / "default" / "seed_42" / "run.json").read_text())["jobs"] == 5


def test_switching_from_unscanned_to_scanned_with_same_seed_reuses_upstream_without_marking_stale(
    started: list[Any], seeded: list[int], disk: dict[str, Any], ran: list[tuple[str, Any]], tmp_path: Path
) -> None:
    experiment = tmp_path / "toy"
    _chain_config(experiment, voltage=200)
    execute(_chain(ran), _chain_kwargs())
    assert ran == [("deposits", "beta"), ("currents", 200), ("waveforms", "standard")]
    first_dep_nodes = sorted((experiment / "nodes" / "deposits").glob("*/node.json"))
    assert len(first_dep_nodes) == 1

    ran.clear()
    _chain_config(experiment, scan={"voltage": [200, 300]})
    execute(_chain(ran), _chain_kwargs())

    # Upstream deposits was reused in place (never re-run, root seed_42 not renamed aside).
    assert ran == [
        ("currents", 200),
        ("waveforms", "standard"),
        ("currents", 300),
        ("waveforms", "standard"),
    ]
    assert sorted(p.name for p in (experiment / "runs" / "default").glob("seed_42*")) == ["seed_42"]
    assert sorted((experiment / "nodes" / "deposits").glob("*/node.json")) == first_dep_nodes


def test_batch_scan_with_shared_upstream_submits_root_and_exits_cleanly_while_branches_wait(
    started: list[Any],
    seeded: list[int],
    disk: dict[str, Any],
    ran: list[tuple[str, Any]],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.delenv("RASER_SUBMIT_QUEUE", raising=False)
    submitted: list[tuple[str, str]] = []
    monkeypatch.setattr(
        workflow_module.jobs,
        "run_indexed_jobs",
        lambda prefix, tail, count, **kw: submitted.append(
            (tail[tail.index("--job-slices") + 1], Path(tail[-1]).parent.name)
        ),
    )
    _chain_config(tmp_path / "toy", scan={"voltage": [200, 300]})

    execute(_chain(ran), _chain_kwargs(batch=True, jobs=1, _argv=["-b", "toy", "-s", "1", "--seed", "42"]))

    out = capsys.readouterr().out
    assert submitted == [("deposits", "default")]
    assert "they start again by themselves when it is done" in out


def test_a_set_value_in_config_runs_one_point_and_leaves_config_unchanged(
    started: list[Any], tmp_path: Path
) -> None:
    _gain_config(tmp_path / "toy", width=2.5)
    before = (tmp_path / "toy" / "config.json").read_bytes()
    execute(GAIN, _kwargs(gain=None, width=None, jobs=2))

    assert (tmp_path / "toy" / "config.json").read_bytes() == before
    assert _options(tmp_path / "toy" / "runs" / "default" / "seed_42") == {"gain": 5, "width": 2.5}


def test_editing_config_runs_again_and_keeps_the_previous_run_aside(
    started: list[Any], tmp_path: Path
) -> None:
    experiment = tmp_path / "toy"
    _gain_config(experiment)
    execute(GAIN, _kwargs(gain=None, width=None, jobs=2))

    _gain_config(experiment, gain=7)
    execute(GAIN, _kwargs(gain=None, width=None, jobs=2))

    assert _options(experiment / "runs" / "default" / "seed_42")["gain"] == 7
    assert len(_kept(experiment)) == 1  # the run with gain 5 is kept aside


def test_one_address_given_to_overlay_set_and_scan_at_once_is_refused(started: list[Any], tmp_path: Path) -> None:
    _gain_config(tmp_path / "toy")
    with pytest.raises(ValueError, match=r"gain: given in both overlay\['set'\] and overlay\['scan'\]; give it in one of them"):
        execute(
            GAIN,
            _kwargs(gain=None, width=None, overlay={"set": {"gain": 7}, "scan": {"gain": [5, 9]}}, jobs=2),
            register=False,
        )


def test_a_point_run_unregistered_leaves_the_config_and_runs_none_of_its_scans(
    started: list[Any], tmp_path: Path
) -> None:
    experiment = tmp_path / "toy"
    experiment.mkdir()
    config = {"workflow": "toy", "set": {"gain": 5, "width": 1.0}, "scan": {"width": [1.0, 2.0]}}
    (experiment / "config.json").write_text(json.dumps(config))

    execute(GAIN, _kwargs(gain=None, width=None, overlay={"scan": {"gain": [7]}}, jobs=2), register=False)

    assert json.loads((experiment / "config.json").read_text()) == config
    assert _folders(started, experiment) == ["gain_7/seed_42"]


def test_a_new_experiment_made_for_an_unregistered_point_keeps_no_scan(
    started: list[Any], tmp_path: Path
) -> None:
    execute(
        GAIN,
        _kwargs(gain=None, width=None, overlay={"set": {"width": 1.0}, "scan": {"gain": [7]}}, jobs=2),
        register=False,
    )

    written = json.loads((tmp_path / "toy" / "config.json").read_text())
    assert written == {"workflow": "toy", "set": {}, "scan": {}}


def test_a_job_run_in_this_process_leaves_a_log_with_what_it_printed_and_why_it_failed(
    started: list[Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def job(options: dict[str, Any]) -> None:
        print("collected 3 points")
        raise RuntimeError("no event selected")

    _experiment_config(tmp_path / "toy")
    with pytest.raises(RuntimeError):
        execute(Workflow(name="toy", job=job, device=False), _kwargs())

    log = (tmp_path / "toy" / "runs" / "default" / "seed_42" / "batch" / "job_0.log").read_text()
    assert "collected 3 points" in capsys.readouterr().out and "collected 3 points" in log
    assert log.rstrip().endswith("RuntimeError: no event selected")


def test_a_job_of_slices_run_in_this_process_ends_its_log_with_the_slices_it_ran(
    started: list[Any], seeded: list[int], disk: dict[str, Any], ran: list[tuple[str, Any]], tmp_path: Path
) -> None:
    _chain_config(tmp_path / "toy")
    execute(_chain(ran), _chain_kwargs(until="deposits"))

    log = (tmp_path / "toy" / "runs" / "default" / "seed_42" / "batch" / "job_0.log").read_text()
    assert f"{workflow_module.JOB_ENDED}: deposits" in log


def test_a_scanned_value_that_cannot_name_a_folder_is_refused(
    started: list[Any], tmp_path: Path
) -> None:
    _gain_config(tmp_path / "toy", scan={"gain": ["5*(step(x)-1)"]})
    with pytest.raises(ValueError, match="holds more than letters, digits and"):
        execute(GAIN, _kwargs(gain=None, width=None, jobs=2))
    assert started == []


def test_a_value_of_overlay_set_names_no_folder_and_takes_an_expression(
    started: list[Any], tmp_path: Path
) -> None:
    # what a run of another experiment is told to hold, as deposit.require is
    _gain_config(tmp_path / "toy")
    execute(GAIN, _kwargs(gain=None, width=None, overlay={"set": {"gain": "5*(step(x)-1)"}}), register=False)

    assert _options(tmp_path / "toy" / "runs" / "default" / "seed_42")["gain"] == "5*(step(x)-1)"


def test_two_values_that_would_name_one_folder_are_refused(started: list[Any], tmp_path: Path) -> None:
    _gain_config(tmp_path / "toy", scan={"gain": ["beam/muon", "other/muon"]})
    with pytest.raises(ValueError, match="'beam/muon' and 'other/muon' would both be the folder 'muon'"):
        execute(GAIN, _kwargs(gain=None, width=None, jobs=2))


def _branches(ran: list[tuple[str, Any]]) -> Workflow:
    """A first slice that nothing here changes; two slices that read no other
    and share the option x; between them one of its own option y that reads
    none; last one that reads the two of x."""

    def piece(name: str, keys: tuple, needs: tuple) -> Slice:
        return Slice(name, lambda options: ran.append((name, options.get("x"))), keys=keys, needs=needs)

    return Workflow(
        name="toy",
        slices=(
            piece("r", ("z",), ()),
            piece("a", ("x",), ()),
            piece("d", ("y",), ()),
            piece("b", ("x",), ()),
            piece("c", (), ("a", "b")),
        ),
        keys=("x", "y", "z"),
        device=False,
    )


def test_an_option_two_slices_read_runs_both_again_and_what_reads_them_but_not_the_rest(
    started: list[Any], seeded: list[int], ran: list[tuple[str, Any]], tmp_path: Path
) -> None:
    _experiment_config(tmp_path / "toy", x=1, y=1, z=1)
    execute(_branches(ran), _kwargs())
    ran.clear()

    execute(_branches(ran), _kwargs(x=2))

    assert [name for name, _ in ran] == ["a", "b", "c"]


def test_an_option_of_a_slice_nothing_reads_runs_that_slice_alone_again(
    started: list[Any], seeded: list[int], ran: list[tuple[str, Any]], tmp_path: Path
) -> None:
    _experiment_config(tmp_path / "toy", x=1, y=1, z=1)
    execute(_branches(ran), _kwargs())
    ran.clear()

    execute(_branches(ran), _kwargs(y=2))

    assert [name for name, _ in ran] == ["d"]


def test_a_point_whose_two_roots_are_held_by_two_others_runs_each_root_once(
    started: list[Any], seeded: list[int], tmp_path: Path
) -> None:
    ran: list[tuple[str, Any]] = []

    def piece(name: str, key: str) -> Slice:
        return Slice(name, lambda options: ran.append((name, options[key])), keys=(key,), needs=())

    workflow = Workflow(
        name="toy", slices=(piece("a", "x"), piece("b", "y")), keys=("x", "y"), device=False
    )
    _experiment_config(tmp_path / "toy", scan={"x": [2], "y": [2]}, x=1, y=1)

    execute(workflow, _kwargs())

    assert sorted(ran) == [("a", 2), ("b", 2)]
    assert (tmp_path / "toy" / "runs" / "x_2" / "seed_42" / "run.json").exists()
    assert (tmp_path / "toy" / "runs" / "y_2" / "seed_42" / "run.json").exists()


def test_an_option_of_one_of_two_roots_runs_that_root_again_in_place_and_not_the_other(
    started: list[Any], seeded: list[int], tmp_path: Path
) -> None:
    ran: list[tuple[str, Any]] = []

    def piece(name: str, key: str) -> Slice:
        return Slice(name, lambda options: ran.append((name, options[key])), keys=(key,), needs=())

    workflow = Workflow(
        name="toy", slices=(piece("a", "x"), piece("b", "y")), keys=("x", "y"), device=False
    )
    _experiment_config(tmp_path / "toy", x=1, y=1)
    execute(workflow, _kwargs())
    ran.clear()

    execute(workflow, _kwargs(x=2))

    assert ran == [("a", 2)]
    assert _kept(tmp_path / "toy") == []


# a and b: one of them is given
EITHER = Workflow(
    name="toy", job=lambda options: None, keys=("a", "b"), device=False, exclusive=(("a", "b"),)
)


def test_a_key_of_a_group_given_on_the_command_line_leaves_out_the_other_of_the_config(
    started: list[Any], tmp_path: Path
) -> None:
    _experiment_config(tmp_path / "toy", a=1)

    execute(EITHER, _kwargs(b=5))

    options = _options(tmp_path / "toy" / "runs" / "default" / "seed_42")
    assert options["b"] == 5 and "a" not in options


def test_the_command_line_decides_a_group_over_the_set_of_the_config(started: list[Any], tmp_path: Path) -> None:
    experiment = tmp_path / "toy"
    experiment.mkdir()
    (experiment / "config.json").write_text(json.dumps({"workflow": "toy", "set": {"b": 5}, "scan": {}}))

    execute(EITHER, _kwargs())
    assert "a" not in _options(experiment / "runs" / "default" / "seed_42")  # the set's b leaves out a

    execute(EITHER, _kwargs(a=2, seed=43))
    options = _options(experiment / "runs" / "default" / "seed_43")
    assert options["a"] == 2 and "b" not in options


def test_a_key_of_a_group_scanned_leaves_out_a_null_or_overridden_other_and_refuses_conflict(
    started: list[Any], tmp_path: Path
) -> None:
    # Overlay scan overrides config set a=1 and leaves a out.
    _experiment_config(tmp_path / "toy", a=1)
    execute(EITHER, _kwargs(overlay={"scan": {"b": [2, 3]}}), register=False)
    points = [_options(tmp_path / "toy" / "runs" / name / "seed_42") for name in ("b_2", "b_3")]
    assert [(options["b"], "a" in options) for options in points] == [(2, False), (3, False)]

    # config.json with scalar null (None) + other key scanned is allowed.
    _experiment_config(tmp_path / "toy", a=None, scan={"b": [2, 3]})
    execute(EITHER, _kwargs(seed=43))
    points = [_options(tmp_path / "toy" / "runs" / name / "seed_43") for name in ("b_2", "b_3")]
    assert [(options["b"], "a" in options) for options in points] == [(2, False), (3, False)]

    # config.json with non-null scalar + other key scanned in same layer is refused.
    _experiment_config(tmp_path / "toy", a=1, scan={"b": [2, 3]})
    with pytest.raises(ValueError, match="b is scanned and a is set in config.json; give one of them"):
        execute(EITHER, _kwargs(seed=44))


def test_exclusive_groups_in_config_and_overlay_layers_are_enforced(
    started: list[Any], tmp_path: Path
) -> None:
    _experiment_config(tmp_path / "toy", a=1, b=2)
    with pytest.raises(ValueError, match='a and b are given at once in the "set" of config.json'):
        execute(EITHER, _kwargs())

    _experiment_config(tmp_path / "toy", a=1)
    with pytest.raises(ValueError, match="a and b are given at once in the overlay"):
        execute(EITHER, _kwargs(overlay={"set": {"a": 2, "b": 5}}), register=False)
    with pytest.raises(ValueError, match="b is scanned and another key of its group is given"):
        execute(EITHER, _kwargs(overlay={"set": {"a": 2}, "scan": {"b": [2, 3]}}), register=False)


def test_changing_config_back_to_scalar_ends_its_scan_for_the_next_commands(
    started: list[Any], tmp_path: Path
) -> None:
    experiment = tmp_path / "toy"
    _gain_config(experiment, scan={"gain": [5, 7]})
    execute(GAIN, _kwargs(gain=None, width=None, jobs=2))
    started.clear()

    _gain_config(experiment, gain=6)
    execute(GAIN, _kwargs(gain=None, width=None, jobs=2, seed=43))

    assert _folders(started, experiment) == ["default/seed_43"]
    assert _options(experiment / "runs" / "default" / "seed_43")["gain"] == 6


def test_two_keys_of_a_group_in_one_layer_are_refused(started: list[Any], tmp_path: Path) -> None:
    _experiment_config(tmp_path / "toy", a=1)
    with pytest.raises(ValueError, match="a and b are given at once in the command line"):
        execute(EITHER, _kwargs(a=2, b=5))


def test_a_setting_of_the_command_line_that_changed_makes_the_run_out_of_date_whatever_the_workflow_judges(
    started: list[Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ran: list[bool] = []
    solver = Workflow(
        name="toy",
        job=lambda options: ran.append(options["umf"]),
        device=False,
        seeds=False,
        outdated=lambda old, record: None,  # the field judges only its device and flux
        settings=lambda kwargs: {"umf": bool(kwargs.get("umf"))},
    )
    _experiment_config(tmp_path / "toy")
    execute(solver, _plain(umf=False))
    execute(solver, _plain(umf=False))
    assert "replaced" not in capsys.readouterr().out  # the same settings

    execute(solver, _plain(umf=True))

    assert ran[-1] is True
    assert "replaced: other settings of the command line" in capsys.readouterr().out
    assert _record(tmp_path / "toy" / "runs" / "default")["settings"] == {"umf": True}

    old = _record(tmp_path / "toy" / "runs" / "default")
    # written before the settings were recorded: made with the default ones
    for asked, replaced in ((False, False), (True, True)):
        old = {key: value for key, value in old.items() if key != "settings"}
        (tmp_path / "toy" / "runs" / "default" / "run.json").write_text(json.dumps(old))
        execute(solver, _plain(umf=asked))
        assert ("replaced: other settings of the command line" in capsys.readouterr().out) is replaced


def _in_sections(seen: list[tuple[str, Any, Any]]) -> Workflow:
    """A chain written in sections: the deposits and the currents each have
    plots, the readout an amplifier whose file is the slot readout.amplifier."""

    def piece(name: str, keys: tuple, **more: Any) -> Slice:
        def run(options: dict[str, Any]) -> None:
            seen.append((name, options["plots"], options["amplifier"]))

        return Slice(name, run, keys=keys, **more)

    return Workflow(
        name="toy",
        slices=(
            piece("deposit", ("deposit.plots", "deposit.beam", "deposit.limit")),
            piece("current", ("current.plots",)),
            piece("readout", ("readout.amplifier",), kinds=("readout.amplifier",), new_events=False),
        ),
        keys=("deposit.beam", "deposit.plots", "deposit.limit", "current.plots", "readout.amplifier", "analysis.cuts"),
        nullable=("deposit.limit",),  # the page of this toy gives null a meaning
        components={"afe": "readout.amplifier"},
        sections=("deposit", "current", "readout", "analysis"),
        scanned=("deposit", "current", "readout"),
        slots={"readout.amplifier": "afe"},
    )


def _sections_config(tmp_path: Path) -> None:
    """config.json of the toy experiment of _in_sections, every setting in its section."""
    (tmp_path / "toy").mkdir(parents=True, exist_ok=True)
    (tmp_path / "toy" / "config.json").write_text(
        json.dumps(
            {
                "workflow": "toy",
                "device": "dev",
                # deposit.limit is set by nothing: null in config.json
                "deposit": {"beam": "beta", "plots": 7, "limit": None},
                "current": {"plots": 3},
                "readout": {"amplifier": "standard"},
                "analysis": {"cuts": [1, 2]},  # a list that is one value: the analysis is not scanned
                "names": {},
            }
        )
    )


def _config(tmp_path: Path) -> dict[str, Any]:
    return json.loads((tmp_path / "toy" / "config.json").read_text())


def test_a_config_in_sections_is_written_whole_and_each_stage_reads_its_own_section(
    started: list[Any], seeded: list[int], disk: dict[str, Any], tmp_path: Path
) -> None:
    seen: list[tuple[str, Any, Any]] = []
    _sections_config(tmp_path)

    execute(_in_sections(seen), _chain_kwargs())

    assert _config(tmp_path) == {
        "workflow": "toy",
        "device": "dev",
        "deposit": {"beam": "beta", "plots": 7, "limit": None},
        "current": {"plots": 3},
        "readout": {"amplifier": "standard"},
        "analysis": {"cuts": [1, 2]},
        "names": {},
    }
    # plots is 7 to the deposits and 3 to the currents; the readout, which has none, sees one of them
    assert seen[:2] == [("deposit", 7, "standard"), ("current", 3, "standard")]

    del seen[:]
    execute(_in_sections(seen), _chain_kwargs())  # the same command reads the config it wrote: nothing runs again
    assert seen == []


# Deliberate change: _write leaving what it wrote beside the file when it
# fails (the unlink left out), or writing into the file itself.
@pytest.mark.parametrize("step", [(Path, "write_text"), (os, "replace")])
def test_a_write_that_fails_leaves_the_file_as_it_was_and_nothing_beside_it(
    step: tuple[Any, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "run.json"
    workflow_module._write(path, {"seed": 1})

    def full(written: Any, *rest: Any) -> None:
        Path(written).write_bytes(b"{")  # what a full disk leaves of the file being written
        raise OSError(errno.ENOSPC, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(*step, full)
        with pytest.raises(OSError):
            workflow_module._write(path, {"seed": 2})

    assert json.loads(path.read_text()) == {"seed": 1} and os.listdir(tmp_path) == ["run.json"]


def test_sections_config_drives_the_scan_and_returns_to_default_when_changed_back_to_scalar(
    started: list[Any], seeded: list[int], disk: dict[str, Any], tmp_path: Path
) -> None:
    seen: list[tuple[str, Any, Any]] = []
    workflow = _in_sections(seen)
    _sections_config(tmp_path)
    execute(workflow, _chain_kwargs())

    config = _config(tmp_path)
    config["current"] = {"plots": 0}
    config["readout"] = {"amplifier": ["standard", "fast"]}
    (tmp_path / "toy" / "config.json").write_text(json.dumps(config))
    before = (tmp_path / "toy" / "config.json").read_bytes()
    del seen[:]
    execute(workflow, _chain_kwargs(seed=7))

    assert (tmp_path / "toy" / "config.json").read_bytes() == before
    # the point that holds the deposits and the currents of the scan has no amplifier: they do not read it
    assert sorted(seen, key=str) == [("current", 0, None), ("deposit", 7, None), ("readout", 0, "fast"), ("readout", 0, "standard")]
    latest = tmp_path / "toy" / "points"
    assert (latest / "amplifier_fast").is_dir()  # named by the key without its section

    config["readout"] = {"amplifier": "fast"}
    (tmp_path / "toy" / "config.json").write_text(json.dumps(config))
    execute(workflow, _chain_kwargs(seed=8))
    assert not os.path.lexists(latest)
    assert (tmp_path / "toy" / "readout" / "node.json").is_file()


def test_a_setting_of_the_analysis_is_not_scanned_and_its_list_is_one_value(
    started: list[Any], seeded: list[int], disk: dict[str, Any], tmp_path: Path
) -> None:
    seen: list[tuple[str, Any, Any]] = []
    workflow = _in_sections(seen)
    _sections_config(tmp_path)

    with pytest.raises(ValueError, match="analysis.cuts is not scanned.*Scanned are the settings of deposit, current, readout"):
        execute(workflow, _chain_kwargs(overlay={"scan": {"analysis.cuts": [1, 2]}}), register=False)
    assert seen == []

    with pytest.raises(ValueError, match=r"current\.plots: a list of values is a scan; pass it in overlay\['scan'\], not overlay\['set'\]"):
        execute(workflow, _chain_kwargs(overlay={"set": {"current.plots": [0, 5]}}), register=False)

    config = _config(tmp_path)
    config["analysis"] = {"cuts": [3, 4, 5]}
    (tmp_path / "toy" / "config.json").write_text(json.dumps(config))
    execute(workflow, _chain_kwargs())

    assert _config(tmp_path)["analysis"] == {"cuts": [3, 4, 5]}
    assert not os.path.lexists(tmp_path / "toy" / "points")
    assert list(json.loads((tmp_path / "toy" / "points.json").read_text())) == [
        "default"
    ]


def test_a_key_set_inside_a_component_stays_in_the_object_of_its_slot_until_the_slot_takes_another(
    started: list[Any], seeded: list[int], disk: dict[str, Any], tmp_path: Path
) -> None:
    seen: list[tuple[str, Any, Any]] = []
    workflow = _in_sections(seen)
    _sections_config(tmp_path)
    config = _config(tmp_path)
    config["readout"] = {"amplifier": {"name": "standard", "marker": "second"}}
    (tmp_path / "toy" / "config.json").write_text(json.dumps(config))

    execute(workflow, _chain_kwargs(seed=7))
    record = json.loads((tmp_path / "toy" / "runs" / "default" / "seed_7" / "run.json").read_text())
    assert record["files"]["afe"]["marker"] == "second" and record["options"]["readout.amplifier"] == "standard"

    config["readout"] = {"amplifier": {"name": "standard", "marker": ["second", "third"]}}
    (tmp_path / "toy" / "config.json").write_text(json.dumps(config))
    execute(workflow, _chain_kwargs(seed=8))
    assert (tmp_path / "toy" / "points" / "amplifier.marker_third").is_dir()

    config["readout"] = {"amplifier": "fast"}
    (tmp_path / "toy" / "config.json").write_text(json.dumps(config))
    execute(workflow, _chain_kwargs(seed=9))
    record = json.loads((tmp_path / "toy" / "runs" / "default" / "seed_9" / "run.json").read_text())
    assert record["files"]["afe"] == {"kind": "afe", "selector": "fast", "marker": "first"}


def test_replacing_a_slot_drops_old_config_inside_keys_but_keeps_new_overlay_scan_keys(
    started: list[Any], seeded: list[int], disk: dict[str, Any], tmp_path: Path
) -> None:
    seen: list[tuple[str, Any, Any]] = []
    workflow = _in_sections(seen)
    _sections_config(tmp_path)
    config = _config(tmp_path)
    config["readout"] = {"amplifier": {"name": "standard", "marker": "second"}}
    (tmp_path / "toy" / "config.json").write_text(json.dumps(config))

    # Switching the slot in overlay['set'] drops config's old marker, yet keeps overlay['scan'] on the new slot.
    execute(
        workflow,
        _chain_kwargs(
            seed=7,
            overlay={"set": {"readout.amplifier": "fast"}, "scan": {"readout.amplifier.marker": ["third"]}},
        ),
        register=False,
    )

    record = json.loads((tmp_path / "toy" / "runs" / "amplifier.marker_third" / "seed_7" / "run.json").read_text())
    assert record["files"]["afe"] == {"kind": "afe", "selector": "fast", "marker": "third"}
    assert _config(tmp_path)["readout"] == {"amplifier": {"name": "standard", "marker": "second"}}


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda config: config["current"].update(plot=1), "no current.plot; the settings of current are plots"),
        (lambda config: config.update(set={"deposit.plots": 1}), "no set in a config.json"),
        (lambda config: config.update(readout="fast"), "readout is a section"),
    ],
)
def test_a_config_that_holds_what_no_stage_knows_is_refused(
    started: list[Any], seeded: list[int], disk: dict[str, Any], tmp_path: Path, change: Any, message: str
) -> None:
    seen: list[tuple[str, Any, Any]] = []
    workflow = _in_sections(seen)
    _sections_config(tmp_path)
    execute(workflow, _chain_kwargs())
    config = _config(tmp_path)
    change(config)
    (tmp_path / "toy" / "config.json").write_text(json.dumps(config))
    del seen[:]

    with pytest.raises(ValueError, match=message):
        execute(workflow, _chain_kwargs(seed=7))

    assert seen == []


# Deliberate mistake that turns this red: the point check of null settings removed.
def test_a_setting_that_config_json_does_not_write_is_told_before_a_slice_runs(
    started: list[Any], seeded: list[int], disk: dict[str, Any], tmp_path: Path
) -> None:
    seen: list[tuple[str, Any, Any]] = []
    workflow = _in_sections(seen)
    _sections_config(tmp_path)
    execute(workflow, _chain_kwargs())
    config = _config(tmp_path)
    del config["current"]["plots"]
    (tmp_path / "toy" / "config.json").write_text(json.dumps(config))
    del seen[:]

    with pytest.raises(ValueError, match=r"config\.json has no current\.plots"):
        execute(workflow, _chain_kwargs(seed=7))

    assert seen == []


def test_a_key_inside_a_component_is_given_through_its_slot_and_no_other_address_is_a_setting(
    started: list[Any], seeded: list[int], disk: dict[str, Any], tmp_path: Path
) -> None:
    seen: list[tuple[str, Any, Any]] = []
    workflow = _in_sections(seen)
    _sections_config(tmp_path)
    config = _config(tmp_path)
    config["readout"] = {"amplifier": {"name": "standard", "marker": "second"}}
    (tmp_path / "toy" / "config.json").write_text(json.dumps(config))

    execute(workflow, _chain_kwargs())

    record = json.loads((tmp_path / "toy" / "runs" / "default" / "seed_42" / "run.json").read_text())
    assert record["files"]["afe"]["marker"] == "second"
    with pytest.raises(ValueError, match="deposit.event: no such setting"):
        execute(workflow, _chain_kwargs(overlay={"set": {"deposit.event": 5}}, seed=7), register=False)
    with pytest.raises(ValueError, match="afe.marker: no such setting"):
        execute(workflow, _chain_kwargs(overlay={"set": {"afe.marker": "third"}}, seed=8), register=False)
    with pytest.raises(ValueError, match="plots: no such setting"):  # a key without its section
        execute(workflow, _chain_kwargs(overlay={"scan": {"plots": [0, 5]}}, seed=9), register=False)



# Deliberate change: the check dropped, so that the loader is given None and ends in a TypeError.
def test_a_component_that_no_setting_names_is_told_by_its_address() -> None:
    workflow = Workflow(name="toy", job=print, keys=("deposit.beam",), components={"source": "deposit.beam"}, device=False)

    with pytest.raises(ValueError, match="config.json has no deposit.beam: it names the source"):
        workflow_module._point(workflow, {}, {"deposit.beam": None})


# Deliberate change: the jobs of before set apart under every point of the scan,
# those measured at the other value of the scanned setting too.
def test_a_job_of_before_is_set_apart_under_the_point_of_its_own_scanned_values(
    started: list[Any],
    seeded: list[int],
    disk: dict[str, Any],
    ran: list[tuple[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workflow = _counting(ran, monkeypatch)
    _experiment_config(
        tmp_path / "toy",
        device="dev",
        scan={"amplifier": ["standard", "fast"]},
        source="beta",
        voltage=None,
        amplifier="standard",
        events=1,
        draw=0,
    )
    execute(workflow, _counted())

    execute(workflow, _counted(source="alpha", seed=8))  # both points are of this source now
    points = workflow_module.jobs_of_points(tmp_path / "toy")

    assert [(name, len(jobs), others) for name, _, jobs, others in points] == [
        ("amplifier_fast", 1, [(1, {"source": "beta"})]),
        ("amplifier_standard", 1, [(1, {"source": "beta"})]),
    ]


# Deliberate mistake that turns this red: a component named by a string is stepped into as it is.
@pytest.mark.parametrize(
    "order",
    [
        ("deposit.g4setup.source", "deposit.g4setup.source.par_radius"),
        ("deposit.g4setup.source.par_radius", "deposit.g4setup.source"),
    ],
)
def test_a_key_inside_a_component_named_by_a_string_goes_into_its_object(
    order: tuple[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    signal_config,
    write_config,
) -> None:
    base = workflow_module.read_config(SIGNAL, signal_config(tmp_path / "base" / "signal", "dev"))
    given = {"deposit.g4setup.source": "decay/Am241", "deposit.g4setup.source.par_radius": 1000}
    config = {
        "workflow": "signal",
        "device": "dev",
        "set": {
            **{key: value for key, value in base["set"].items() if key not in given},
            **{key: given[key] for key in order},
        },
        "scan": base["scan"],
    }

    written = workflow_module.written_config(SIGNAL, config)

    assert written["deposit"]["g4setup"] == {
        "name": "device_alone",
        "source": {"name": "decay/Am241", "par_radius": 1000},
    }

    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path / "dev"))
    monkeypatch.setattr(workflow_module, "device_json", lambda name: {"det_name": name, "bias": {"voltage": 200.0}})
    folder = write_config(tmp_path / "dev" / "signal", written)
    options, files = workflow_module._point(
        SIGNAL, _kwargs(det_name="dev"), workflow_module.read_config(SIGNAL, folder)["set"]
    )

    assert options["deposit.g4setup.source"] == "decay/Am241"
    assert files["g4setup"]["source"]["par_radius"] == pytest.approx(1000, abs=0)


def _fake_component(kind: str, selector: str) -> tuple[Path, dict[str, Any]]:
    """The files a run reads, as a component loader: the g4setup has an offset
    and a source block naming the source "src", which has a radius; the source
    "edge" has a start as well."""
    files: dict[str, dict[str, Any]] = {
        "g4setup": {"name": "g4", "offset": [0, 0], "source": {"name": "src"}},
        "src": {"name": "src", "par_radius": 500},
        "edge": {"name": "edge", "start": [0, 0, 0], "par_radius": 500},
    }
    return Path(f"{selector}.json"), {"kind": kind, "selector": selector, **files[selector if kind == "source" else kind]}


def _held_lists_workflow() -> Workflow:
    """A chain written in sections with a g4setup slot whose source block is
    open: a key below it is a key of the source file."""

    def source_of(g4setup: dict[str, Any]) -> dict[str, Any]:
        return _fake_component("source", g4setup["source"]["name"])[1]

    return Workflow(
        name="toy",
        job=lambda options: None,
        keys=("field.voltage", "deposit.g4setup"),
        sections=("field", "deposit"),
        scanned=("field", "deposit"),
        components={"g4setup": "deposit.g4setup"},
        slots={"deposit.g4setup": "g4setup"},
        open_blocks=("g4setup.source",),
        derived={"source": ("g4setup", source_of)},
        device=False,
        seeds=False,
    )


# Deliberate mistake that turns this red: the held-list check removed, so the run expands the two values into two points.
def test_a_list_given_to_a_key_that_holds_a_list_in_its_component_file_is_refused(
    started: list[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, write_config
) -> None:
    monkeypatch.setattr(workflow_module, "load_component", _fake_component)
    workflow = _held_lists_workflow()
    write_config(tmp_path, {"workflow": "toy", "deposit": {"g4setup": {"name": "g4", "offset": [-20, 0]}}})

    with pytest.raises(ValueError, match="deposit.g4setup.offset"):
        execute(workflow, _kwargs(dry_run=True))


# Deliberate mistake that turns this red: only the source block of the g4setup looked at, not the source file it
# derives, or the source of the g4setup's own block looked in instead of the one config.json names: the dry run
# passes with three points.
def test_a_list_given_to_a_key_the_source_block_does_not_hold_is_refused(
    started: list[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, write_config
) -> None:
    monkeypatch.setattr(workflow_module, "load_component", _fake_component)
    workflow = _held_lists_workflow()
    write_config(
        tmp_path,
        {"workflow": "toy", "deposit": {"g4setup": {"name": "g4", "source": {"name": "edge", "start": [210, 270, 0]}}}},
    )

    with pytest.raises(ValueError, match="deposit.g4setup.source.start"):
        execute(workflow, _kwargs(dry_run=True))


# Deliberate mistake that turns this red: every list inside a component refused, whether or not its file holds one.
def test_a_list_given_to_a_key_whose_file_holds_a_number_is_still_a_scan(
    started: list[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, write_config
) -> None:
    monkeypatch.setattr(workflow_module, "load_component", _fake_component)
    workflow = _held_lists_workflow()

    voltage = tmp_path / "voltage"
    write_config(voltage, {"workflow": "toy", "field": {"voltage": [100, 200]}, "deposit": {"g4setup": {"name": "g4"}}})
    monkeypatch.chdir(voltage)
    execute(workflow, _plain())
    assert sorted(path.name for path in (voltage / "runs").iterdir() if path.is_dir()) == ["voltage_100", "voltage_200"]

    radius = tmp_path / "radius"
    write_config(
        radius,
        {"workflow": "toy", "deposit": {"g4setup": {"name": "g4", "source": {"par_radius": [1000, 2000]}}}},
    )
    monkeypatch.chdir(radius)
    execute(workflow, _plain())
    assert sorted(path.name for path in (radius / "runs").iterdir() if path.is_dir()) == [
        "source.par_radius_1000",
        "source.par_radius_2000",
    ]


# Deliberate mistake that turns this red: the environment taken as `{**os.environ, ...}` with nothing removed.
def test_a_waiting_command_is_started_again_in_its_own_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    field_project = tmp_path / "work" / "dev"
    experiment = tmp_path / "work" / "b-PiN" / "toy"
    monkeypatch.setenv("RASER_PROJECT_PATH", str(field_project))
    monkeypatch.setenv("RASER_CLUSTER_JOB", "1")
    folder = tmp_path / "field"
    folder.mkdir()
    (folder / "run.json").write_text(
        json.dumps(
            {
                "waiting": [
                    {
                        "command": ["toy", "b-PiN"],
                        "cwd": str(experiment),
                        "seed_folder": "seed_1",
                        "generation": ".seed_1.20261210_120000_abcdef",
                        "project": str(experiment),
                    },
                    {
                        "command": ["toy", "b-PiN"],
                        "cwd": str(experiment),
                        "seed_folder": "seed_1",
                        "generation": ".seed_1.20261210_120000_abcdef",
                        "project": None,
                    },
                ]
            }
        )
    )
    seen: list[dict] = []

    def run(words, cwd, env, check):
        seen.append(env)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(workflow_module.subprocess, "run", run)

    workflow_module._start_again(Workflow(name="toy", device=False), {}, folder, progress=1)

    assert seen[0]["RASER_PROJECT_PATH"] == str(experiment)
    assert "RASER_PROJECT_PATH" not in seen[1]


def test_a_run_json_read_while_it_is_written_is_whole(tmp_path: Path) -> None:
    path = tmp_path / "run.json"
    content = {"rows": [{"i": i, "text": "x" * 100} for i in range(2000)]}
    workflow_module._write(path, content)
    done = threading.Event()
    failures: list[BaseException] = []
    reads = [0]

    def read() -> None:
        while not done.is_set():
            try:
                workflow_module._read(path)
            except BaseException as error:
                failures.append(error)
            reads[0] += 1

    reader = threading.Thread(target=read)
    reader.start()
    for n in range(300):
        workflow_module._write(path, {**content, "n": n})
    done.set()
    reader.join()

    assert failures == []
    assert reads[0] >= 10


# Deliberate mistake that turns this red: _start_again takes the entry off without the lock.
def test_a_command_added_while_a_job_takes_another_off_the_waiting_list_stays_on_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "field"
    folder.mkdir()
    done_one = {"command": ["toy", "a"], "cwd": str(tmp_path), "seed_folder": None, "generation": None, "project": None}
    new_one = {"command": ["toy", "b"], "cwd": str(tmp_path), "seed_folder": None, "generation": None, "project": None}
    workflow_module._write(folder / "run.json", {"waiting": [done_one]})
    monkeypatch.setenv("RASER_CLUSTER_JOB", "1")
    monkeypatch.delenv("RASER_RESUBMIT_DEPTH", raising=False)
    monkeypatch.setattr(workflow_module, "_run_again", lambda *args, **kwargs: True)

    # The job has read the list it takes done_one off; the command adds new_one now.
    job_read, command_wrote = threading.Event(), threading.Event()
    read = workflow_module._read
    reads_of_job: list[Path] = []

    def read_and_pause(path):
        content = read(path)
        if threading.current_thread() is job:
            reads_of_job.append(path)
            if len(reads_of_job) == 2:
                job_read.set()
                command_wrote.wait(timeout=1)
        return content

    monkeypatch.setattr(workflow_module, "_read", read_and_pause)
    job = threading.Thread(
        target=workflow_module._start_again, args=(Workflow(name="toy", device=False), {}, folder, True)
    )
    job.start()
    assert job_read.wait(timeout=5)

    def command() -> None:
        workflow_module._write_record(folder, {"seed": 1}, new_one)
        command_wrote.set()

    adding = threading.Thread(target=command)
    adding.start()
    job.join()
    adding.join()

    assert read(folder / "run.json")["waiting"] == [new_one]


# Deliberate mistake that turns this red: the elif that keeps the list on disk removed.
def test_a_run_that_waits_for_nobody_keeps_the_commands_waiting_for_the_folder(tmp_path: Path) -> None:
    folder = tmp_path / "field"
    folder.mkdir()
    waiter = {"command": ["toy", "a"], "cwd": str(tmp_path), "seed_folder": None, "project": None}
    workflow_module._write(folder / "run.json", {"seed": 0, "waiting": [waiter]})

    workflow_module._write_record(folder, {"seed": 1}, None)

    assert json.loads((folder / "run.json").read_text()) == {"seed": 1, "waiting": [waiter]}


# Deliberate mistake that turns this red: the entry added without "* (entry not in listed)".
def test_a_waiting_command_joins_those_listed_once(tmp_path: Path) -> None:
    folder = tmp_path / "field"
    folder.mkdir()
    first = {"command": ["toy", "a"], "cwd": str(tmp_path), "seed_folder": None, "project": None}
    second = {"command": ["toy", "b"], "cwd": str(tmp_path), "seed_folder": None, "project": None}
    workflow_module._write(folder / "run.json", {"waiting": [first]})

    workflow_module._write_record(folder, {"seed": 1}, second)
    workflow_module._write_record(folder, {"seed": 1}, second)

    assert json.loads((folder / "run.json").read_text())["waiting"] == [first, second]


# Deliberate mistake that turns this red: honoring `record["waiting"]` in `_write_record`
# instead of trusting the on-disk waiting list read under `_waiting_lock`.
def test_stale_rerun_record_does_not_revive_drained_waiter_or_drop_new_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "field"
    folder.mkdir()
    entry_a = {"command": ["wait-a"], "cwd": str(tmp_path), "seed_folder": None, "generation": None, "project": None}
    entry_b = {"command": ["wait-b"], "cwd": str(tmp_path), "seed_folder": None, "generation": None, "project": None}
    workflow_module._write_record(folder, {"jobs": 1}, entry_a)
    old_snapshot = workflow_module._read(folder / "run.json")

    monkeypatch.setenv("RASER_CLUSTER_JOB", "1")
    monkeypatch.setattr(workflow_module, "_run_again", lambda *args, **kwargs: True)
    workflow_module._start_again(Workflow(name="toy", device=False), old_snapshot, folder, progress=True)
    assert workflow_module._read(folder / "run.json")["waiting"] == []

    workflow_module._write_record(folder, {"jobs": 1}, entry_b)
    assert workflow_module._read(folder / "run.json")["waiting"] == [entry_b]

    # Writing a rerun record carrying the pre-drain snapshot must keep wait-b and never revive wait-a.
    workflow_module._write_record(folder, {**old_snapshot, "jobs": 2}, None)
    assert workflow_module._read(folder / "run.json")["waiting"] == [entry_b]

    # When the on-disk waiting list is already empty, a stale snapshot must also leave it empty.
    workflow_module._start_again(Workflow(name="toy", device=False), old_snapshot, folder, progress=True)
    assert workflow_module._read(folder / "run.json")["waiting"] == []
    workflow_module._write_record(folder, {**old_snapshot, "jobs": 3}, None)
    assert workflow_module._read(folder / "run.json").get("waiting", []) == []


def _reference_app(ran: list[tuple[str, Any]], checked: list[dict[str, Any]], refuse: str | None = None) -> Workflow:
    """An application of two reference slots, a tracker and a calorimeter that
    only records its deposits; its check refuses the source `refuse`."""

    def deposits(options: dict[str, Any]) -> None:
        files = options["_files"]
        ran.append(("deposits", (files["trk"]["device"]["det_name"], files["cal"]["device"]["det_name"])))

    def validate(options: Any, files: Any, left_out: Any) -> None:
        checked.append(dict(options))
        if options["source"] == refuse:
            raise ValueError(f"source {refuse} is refused by the experiment")

    return Workflow(
        name="toyref",
        slices=(Slice("deposits", deposits, keys=("source",)),),
        keys=("source",),
        device=False,
        devices={"trk": ("dev_trk", ["trk"]), "cal": ("dev_cal", ["cal"])},
        direct_edep=frozenset({"cal"}),
        validate=validate,
    )


def _reference_devices(monkeypatch: pytest.MonkeyPatch, cal_direct: bool = True) -> None:
    cal = {"det_name": "dev_cal", **({"direct_edep": True} if cal_direct else {})}
    files: dict[str, dict[str, Any]] = {"dev_trk": {"det_name": "dev_trk"}, "dev_cal": cal}
    monkeypatch.setattr(workflow_module, "device_json", lambda name: dict(files[name]))


def test_an_application_of_references_only_runs_each_slot_on_its_own_device_without_a_device_in_its_config(
    started: list[Any], seeded: list[int], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reference_devices(monkeypatch)
    _experiment_config(tmp_path, name="toyref", source="beta")  # no "device" in it
    ran: list[tuple[str, Any]] = []
    checked: list[dict[str, Any]] = []

    execute(_reference_app(ran, checked), _kwargs(_application=True, det_name=None, source=None))

    assert ran == [("deposits", ("dev_trk", "dev_cal"))]
    assert checked and checked[-1]["source"] == "beta"
    assert "device" not in json.loads((tmp_path / "config.json").read_text())


def test_the_check_of_the_experiment_refuses_a_point_before_any_job_starts(
    started: list[Any], seeded: list[int], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reference_devices(monkeypatch)
    _experiment_config(tmp_path, name="toyref", source="beta")
    ran: list[tuple[str, Any]] = []

    with pytest.raises(ValueError, match="source beta is refused by the experiment"):
        execute(_reference_app(ran, [], refuse="beta"), _kwargs(_application=True, det_name=None, source=None))

    assert ran == [] and started == []
    assert not list(tmp_path.glob("**/run.json"))


def test_a_slot_whose_device_file_disagrees_on_direct_edep_is_refused_before_any_job_starts(
    started: list[Any], seeded: list[int], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reference_devices(monkeypatch, cal_direct=False)
    _experiment_config(tmp_path, name="toyref", source="beta")
    ran: list[tuple[str, Any]] = []

    with pytest.raises(ValueError, match="slot cal is declared with direct_edep=True, its device dev_cal has direct_edep=False"):
        execute(_reference_app(ran, []), _kwargs(_application=True, det_name=None, source=None))

    assert ran == [] and started == []


# Deliberate mistake that turns this red: the check back in _point, which
# runs for each slice with the files that slice reads only.
def test_the_check_of_the_experiment_sees_each_point_once_whole_and_a_refused_point_starts_no_job(
    started: list[Any],
    seeded: list[int],
    disk: dict[str, Any],
    ran: list[tuple[str, Any]],
    tmp_path: Path,
) -> None:
    checked: list[tuple[Any, str]] = []

    def validate(options: dict[str, Any], files: dict[str, Any], left_out: Any) -> None:
        checked.append((options["source"], files["afe"]["selector"]))  # the file of the last slice
        if options["source"] == "gamma":
            raise ValueError("source gamma is refused by the experiment")

    workflow = replace(_chain(ran), validate=validate)
    _experiment_config(
        tmp_path / "toy", device="dev", scan={"source": ["beta", "gamma"]}, voltage=None, amplifier="standard"
    )

    with pytest.raises(ValueError, match="source gamma is refused"):
        execute(workflow, _chain_kwargs())

    assert checked == [("beta", "standard"), ("gamma", "standard")]
    assert ran == [] and started == []


@pytest.mark.parametrize("value", [1, "true", "false", False])
def test_a_device_whose_direct_edep_is_not_true_is_refused(
    started: list[Any], seeded: list[int], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: Any
) -> None:
    files = {"dev_trk": {"det_name": "dev_trk"}, "dev_cal": {"det_name": "dev_cal", "direct_edep": value}}
    monkeypatch.setattr(workflow_module, "device_json", lambda name: dict(files[name]))
    _experiment_config(tmp_path, name="toyref", source="beta")
    ran: list[tuple[str, Any]] = []

    with pytest.raises(ValueError, match=f"device dev_cal of the slot cal has direct_edep = {value!r}; when present"):
        execute(_reference_app(ran, []), _kwargs(_application=True, det_name=None, source=None))

    assert ran == [] and started == []


def test_direct_edep_is_checked_on_the_device_as_the_options_leave_it(
    started: list[Any], seeded: list[int], disk: dict[str, Any], ran: list[tuple[str, Any]], tmp_path: Path
) -> None:
    disk["direct_edep"] = True  # the file of the device records its deposits only
    workflow = replace(_chain(ran), devices={"Device": (None, ["Device"])}, direct_edep=frozenset({"Device"}))
    _chain_config(tmp_path / "toy", **{"device.direct_edep": "false"})

    with pytest.raises(ValueError, match="device dev of the slot Device has direct_edep = 'false'"):
        execute(workflow, _chain_kwargs())

    assert ran == [] and started == []


def test_a_device_that_records_its_deposits_only_is_refused_by_an_experiment_of_one_device_that_does_not_say_so(
    started: list[Any], seeded: list[int], disk: dict[str, Any], ran: list[tuple[str, Any]], tmp_path: Path
) -> None:
    disk["direct_edep"] = True
    _chain_config(tmp_path / "toy")

    with pytest.raises(ValueError, match="slot Device is declared with direct_edep=False, its device dev has direct_edep=True"):
        execute(_chain(ran), _chain_kwargs())

    assert ran == []


@pytest.mark.parametrize("version", [-1, 1.5, True])
def test_a_slice_version_that_is_not_a_whole_number_from_0_is_refused(version: Any) -> None:
    with pytest.raises(ValueError, match="a whole number from 0"):
        Slice("reconstruction", lambda options: None, version=version)


def test_project_of_experiment_unifies_bench_standalone_and_application_layouts(tmp_path: Path) -> None:
    bench = Workflow(name="telescope", keys=())
    nested = tmp_path / "TAICHU3-tilt15" / "telescope"
    nested.mkdir(parents=True)
    assert workflow_module.project_of_experiment(bench, nested) == (tmp_path / "TAICHU3-tilt15").resolve()

    standalone = tmp_path / "TAICHU3-tilt15-flat"
    standalone.mkdir()
    assert workflow_module.project_of_experiment(bench, standalone) == standalone.resolve()

    own_components = tmp_path / "custom" / "telescope"
    (own_components / "components").mkdir(parents=True)
    assert workflow_module.project_of_experiment(bench, own_components) == own_components.resolve()

    multi_word = Workflow(name="tct top", keys=())
    multi_root = tmp_path / "my-PiN" / "tct" / "top"
    multi_root.mkdir(parents=True)
    assert workflow_module.project_of_experiment(multi_word, multi_root) == (tmp_path / "my-PiN").resolve()

    app = Workflow(name="pimg", keys=(), application=True)
    app_root = tmp_path / "work" / "pimg-custom"
    app_root.mkdir(parents=True)
    assert workflow_module.project_of_experiment(app, app_root) == app_root.resolve()


@pytest.mark.parametrize("layout", ["nested", "flat"])
def test_running_in_a_custom_project_without_env_uses_its_project_components_in_every_slice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, layout: str
) -> None:
    """Running a command inside a custom experiment folder without RASER_PROJECT_PATH
    must read project-local components consistently across dry-run, planning, and jobs."""
    from raser.cli import raser as cli_raser

    repo = Path(__file__).resolve().parents[2]
    proj = tmp_path / f"TAICHU3-tilt15-{layout}"
    exp = proj / "telescope" if layout == "nested" else proj
    exp.mkdir(parents=True)
    cfg = json.loads((repo / "src/raser/templates/telescope/TAICHU3/config.json").read_text(encoding="utf-8"))
    cfg["deposit"]["events_per_job"] = 20
    (exp / "config.json").write_text(json.dumps(cfg), encoding="utf-8")

    g4dir = proj / "components" / "g4setup"
    g4dir.mkdir(parents=True)
    src = (repo / "src/raser_bench/telescope/components/g4setup/telescope.py").read_text(encoding="utf-8")
    tilted = src.replace('{"slot": slot}', '({"slot": slot, "rotation_x": 15} if slot == "dut1" else {"slot": slot})')
    (g4dir / "telescope.py").write_text(tilted, encoding="utf-8")

    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)
    monkeypatch.delenv("RASER_COMPONENT_PATH", raising=False)
    monkeypatch.setenv("PYTHONPATH", str(repo / "src"))
    monkeypatch.chdir(exp)
    monkeypatch.setattr(workflow_module, "_commit", lambda: "abc")

    assert cli_raser.main(["telescope", "TAICHU3", "-s", "1", "--seed", "7"]) == 0
    run_json = json.loads((exp / "runs" / "default" / "seed_7" / "run.json").read_text(encoding="utf-8"))
    dut1_entries = [
        item
        for item in run_json["files"]["g4setup"]["along_beam"]
        if isinstance(item, dict) and item.get("slot") == "dut1"
    ]
    assert dut1_entries == [{"slot": "dut1", "rotation_x": 15}]
    assert (exp / "analysis").is_symlink()


def test_explicit_project_path_is_respected_by_all_entries_and_app_callbacks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Explicit RASER_PROJECT_PATH must win across main, stage, status, field, and --job-dir,
    including application commands like pimg that have no device argument."""
    from raser.cli import raser as cli_raser
    from raser.supports.paths import project_root

    repo = Path(__file__).resolve().parents[2]
    explicit = (tmp_path / "explicit_proj").resolve()
    explicit.mkdir()
    app_dir = (tmp_path / "work" / "pimg-custom").resolve()
    app_dir.mkdir(parents=True)
    shutil.copyfile(repo / "src/raser/templates/pimg/config.json", app_dir / "config.json")
    outside = (tmp_path / "outside").resolve()
    outside.mkdir()

    seen: list[Path] = []
    real_execute = workflow_module._execute
    real_points = workflow_module._points

    def rec_execute(*args: Any, **kwargs: Any) -> Any:
        seen.append(project_root().resolve())
        return real_execute(*args, **kwargs)

    def rec_points(*args: Any, **kwargs: Any) -> Any:
        seen.append(project_root().resolve())
        return real_points(*args, **kwargs)

    (tmp_path / "work").mkdir(parents=True, exist_ok=True)

    monkeypatch.chdir(tmp_path / "work")
    monkeypatch.setenv("RASER_PROJECT_PATH", str(explicit))
    monkeypatch.delenv("RASER_COMPONENT_PATH", raising=False)
    monkeypatch.setattr(workflow_module, "_commit", lambda: "abc")
    monkeypatch.setattr(workflow_module, "_execute", rec_execute)
    monkeypatch.setattr(workflow_module, "_points", rec_points)

    monkeypatch.chdir(app_dir)
    assert cli_raser.main(["pimg", "--dry-run"]) == 0
    monkeypatch.chdir(outside)
    assert cli_raser.main(["deposit", str(app_dir), "--dry-run"]) == 0
    assert cli_raser.main(["status", str(app_dir)]) == 0
    assert cli_raser.main(["field", str(app_dir), "--dry-run"]) == 0
    assert seen and all(path == explicit for path in seen)

    # A relative RASER_PROJECT_PATH is resolved from the caller's cwd before stage commands chdir.
    seen.clear()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RASER_PROJECT_PATH", "explicit_proj")
    assert cli_raser.main(["deposit", str(app_dir), "--dry-run"]) == 0
    assert cli_raser.main(["analysis", str(app_dir), "--dry-run"]) == 0
    assert seen and all(path == explicit for path in seen)


@pytest.mark.parametrize(
    ("axis", "values", "expected_points"),
    [
        ("field.voltage", [200, 200.0000001], ["voltage_200", "voltage_200.0000001"]),
        ("readout.sheet_resistance", [0.05, 0.05000001], ["sheet_resistance_0.05", "sheet_resistance_0.05000001"]),
    ],
)
def test_scanning_close_float_values_with_real_experiment_config_keeps_separate_readable_views(
    started: list[Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    signal_config,
    axis: str,
    values: list[float],
    expected_points: list[str],
) -> None:
    """Scanning two floats that coincide under 6-digit %g on a real experiment config
    must create distinct views whose results remain independently readable."""
    from raser.stages import field
    from raser.supports.paths import project_root_context

    work = tmp_path / "work"
    work.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(work)
    monkeypatch.setattr("raser.supports.seeding.seed_generators", lambda seed: None)
    project = work / "HPK-Si-PiN"
    root = project / "signal"
    signal_config(root, "HPK-Si-PiN", scan={axis: values})

    with project_root_context(project):
        def fake_field_ready(options: dict[str, Any], files: dict[str, Any]) -> Path | None:
            dev = files["device"]
            settings = field._settings(options, dev)
            folder = project / "field" / "nodes" / nodes.node_of({"field": settings})
            if not (folder / "node.json").is_file():
                nodes.finish(nodes.start(folder, "field", settings, {}))
            field._view(settings, dev, folder, options)
            return folder

        shared = Shared(
            ready=fake_field_ready,
            start=lambda kwargs, options, files: None,
            stamp=lambda options, files: str(options.get("voltage")),
        )

        def run_slice(piece_name: str, is_shared: bool):
            def _run(options: dict[str, Any]) -> None:
                if is_shared:
                    return
                out = Path(options["_node_paths"][piece_name])
                (out / f"{piece_name}.json").write_text(
                    json.dumps(
                        {
                            "voltage": options.get("voltage"),
                            "sheet_resistance": options.get("sheet_resistance"),
                        }
                    ),
                    encoding="utf-8",
                )

            return _run

        pieces = tuple(
            replace(
                piece,
                run=run_slice(piece.name, piece.shared is not None),
                shared=shared if piece.shared else None,
            )
            for piece in SIGNAL.slices
        )

        def fake_analysis(exp_root: Path, generation: str) -> None:
            view = exp_root / ".views" / generation
            table = json.loads((view / "points.json").read_text(encoding="utf-8"))
            for point, row in table.items():
                node_dir = exp_root / "nodes" / "analysis" / f"ana_{nodes.node_of({'point': point, 'row': row['nodes']})}"
                if not (node_dir / "node.json").is_file():
                    part = nodes.start(node_dir, "analysis", {"point": point}, {})
                    (part / "result.json").write_text(
                        json.dumps({"point": point, axis: row["values"][axis]}),
                        encoding="utf-8",
                    )
                    nodes.finish(part)
                nodes.link(view / "points" / point / "analysis", node_dir)
            assert workflow_module.publish_latest(exp_root, generation, analysed=False, pieces=pieces)

        flow = replace(SIGNAL, slices=pieces, analysis=fake_analysis)
        kwargs: dict[str, Any] = {
            "det_name": "HPK-Si-PiN",
            "jobs": None,
            "batch": False,
            "mem": 1,
            "seed": 7,
            "dry_run": False,
            "_entry_command_prefix": ("signal",),
        }

        execute(flow, kwargs)

    table = json.loads((root / "points.json").read_text(encoding="utf-8"))
    assert sorted(table) == sorted(expected_points)
    field_key = axis.split(".")[-1]
    for point, value in zip(expected_points, values):
        assert table[point]["values"][axis] == value
        analysis_result = json.loads(
            (root / "points" / point / "analysis" / "result.json").read_text(
                encoding="utf-8"
            )
        )
        assert analysis_result == {"point": point, axis: value}
        readout_result = json.loads(
            (root / "points" / point / "readout" / "readout.json").read_text(
                encoding="utf-8"
            )
        )
        assert readout_result[field_key] == value
        field_link = root / "points" / point / "field"
        assert field_link.is_symlink()
        assert nodes.read(field_link.resolve())["inputs"]["voltage"] == (value if axis == "field.voltage" else 200)
    if axis == "field.voltage":
        field_points = json.loads((project / "field" / "points.json").read_text(encoding="utf-8"))
        assert sorted(field_points) == sorted(expected_points)
        for point, value in zip(expected_points, values):
            assert (project / "field" / "points" / point).is_symlink()
            assert field_points[point]["values"]["voltage"] == value


def test_hemt_close_drain_bias_sweeps_keep_separate_field_and_experiment_views(
    started: list[Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Scanning close HEMT field.drain_bias values on the hemt template config.json
    must produce distinct views in both hemt/points and field/points."""
    import importlib

    from raser.stages import field
    from raser.supports.paths import project_root_context

    HEMT = importlib.import_module("raser_app.hemt").WORKFLOW

    work = tmp_path / "work"
    work.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(work)
    repo = Path(__file__).resolve().parents[2]
    cfg = json.loads((repo / "src/raser/templates/hemt/config.json").read_text(encoding="utf-8"))
    cfg["field"]["drain_bias"] = [0.05, 0.05000001]
    app_root = work / "hemt"
    app_root.mkdir(parents=True)
    (app_root / "config.json").write_text(json.dumps(cfg, indent=2), encoding="utf-8")

    device_project = work / "AlGaN_GaN_HEMT_TRANSPORT_V1"

    def fake_field_ready(options: dict[str, Any], files: dict[str, Any]) -> Path | None:
        with project_root_context(device_project):
            dev = files["device"]
            settings = field._settings(options, dev)
            folder = device_project / "field" / "nodes" / nodes.node_of({"field": settings})
            if not (folder / "node.json").is_file():
                part = nodes.start(folder, "field", settings, {})
                (part / "HEMT_TRANSPORT_summary.json").write_text(
                    json.dumps({"drain_bias_V": settings["own"]["drain_bias"]}),
                    encoding="utf-8",
                )
                nodes.finish(part)
            field._view(settings, dev, folder, options)
            return folder

    own = HEMT.own_keys
    bare_own = tuple(key.split(".", 1)[1] for key in own)

    def mine(options: dict[str, Any]) -> dict[str, Any]:
        return {**options, "own": {key: options[key] for key in bare_own}}

    hemt_shared = Shared(
        ready=lambda options, files: fake_field_ready(mine(options), files),
        start=lambda kwargs, options, files: None,
        stamp=lambda options, files: str(mine(options)["own"]["drain_bias"]),
    )
    pieces = tuple(replace(piece, run=lambda options: None, shared=hemt_shared) for piece in HEMT.slices)
    flow = replace(HEMT, slices=pieces)

    with project_root_context(app_root):
        execute(
            flow,
            {
                "det_name": None,
                "jobs": None,
                "batch": False,
                "mem": 1,
                "dry_run": False,
                "_application": True,
                "_entry_command_prefix": ("hemt",),
            },
        )

    exp_table = json.loads((app_root / "points.json").read_text(encoding="utf-8"))
    assert sorted(exp_table) == ["drain_bias_0.05", "drain_bias_0.05000001"]
    field_table = json.loads((device_project / "field" / "points.json").read_text(encoding="utf-8"))
    expected_field_points = {
        "drain_bias_0.05_gate_start_-7_gate_step_0.25_gate_stop_1_voltage_0": 0.05,
        "drain_bias_0.05000001_gate_start_-7_gate_step_0.25_gate_stop_1_voltage_0": 0.05000001,
    }
    assert sorted(field_table) == sorted(expected_field_points)
    for drain, exp_point in ((0.05, "drain_bias_0.05"), (0.05000001, "drain_bias_0.05000001")):
        summary = json.loads(
            (
                app_root
                / "points"
                / exp_point
                / "field"
                / "HEMT_TRANSPORT_summary.json"
            ).read_text(encoding="utf-8")
        )
        assert summary["drain_bias_V"] == drain
    for field_point, drain in expected_field_points.items():
        summary = json.loads((device_project / "field" / "points" / field_point / "HEMT_TRANSPORT_summary.json").read_text(encoding="utf-8"))
        assert summary["drain_bias_V"] == drain


# Deliberate change: leaving the length of the assembled point name unchecked.
def test_a_point_name_too_long_for_a_file_system_is_refused_before_anything_is_written(
    started: list[Any], tmp_path: Path, signal_config
) -> None:
    from raser.supports.paths import project_root_context

    project = tmp_path / "Virtual-HEPHY-SiC-AC-LGAD"
    root = project / "signal"
    signal_config(root, "Virtual-HEPHY-SiC-AC-LGAD", scan={"readout.sheet_resistance": [10**199 + 1]})
    before = sorted(root.rglob("*"))
    kwargs: dict[str, Any] = {
        "det_name": "Virtual-HEPHY-SiC-AC-LGAD", "jobs": None, "batch": False, "mem": 1, "seed": 7,
        "dry_run": False, "_entry_command_prefix": ("signal",),
    }  # fmt: skip

    with project_root_context(project), pytest.raises(ValueError, match="bytes long, more than 200"):
        execute(SIGNAL, kwargs)

    assert sorted(root.rglob("*")) == before
    assert started == []


# Deliberate change: _make_shared, or the table of the points of a finished
# experiment, taking a field that is ready without updating field/points.
@pytest.mark.parametrize("entry", ["raser field <experiment>", "the finished experiment again"])
def test_a_reused_field_gets_back_the_views_that_two_close_values_had_shared(
    started: list[Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    entry: str,
) -> None:
    import importlib

    from raser.cli.raser import build_parser
    from raser.core.device.build_device import Detector
    from raser.core.device.build_device import device_json
    from raser.core.field.reading import Reading
    from raser.stages import field
    from raser.supports.paths import project_root_context

    hemt = importlib.import_module("raser_app.hemt").WORKFLOW
    name = "AlGaN_GaN_HEMT_TRANSPORT_V1"
    work = tmp_path / "work"
    work.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(work)
    repo = Path(__file__).resolve().parents[2]
    config = json.loads((repo / "src/raser/templates/hemt/config.json").read_text(encoding="utf-8"))
    config["field"]["drain_bias"] = [0.05, 0.05000001]
    app_root = work / "hemt"
    app_root.mkdir(parents=True)
    (app_root / "config.json").write_text(json.dumps(config), encoding="utf-8")

    # Two field nodes as `raser field` writes them; only devsim is left out.
    def read_of(kwargs: dict[str, Any]) -> dict[str, Any]:
        reading = Reading(Detector(name, kwargs["_files"]["device"]))
        reading.dimension
        reading.mobility_model
        reading.bandgap_narrowing
        reading.device_dict.get("field", {}).get("solver")
        return {"read": reading.read}

    def parts(kwargs: dict[str, Any]) -> None:
        path = Path(kwargs["_run_path"]) / "node.json"
        record = json.loads(path.read_text())
        path.write_text(json.dumps({**record, "solved": {"potential": [0.0]}}))

    monkeypatch.setattr(field, "_read_of", read_of)
    monkeypatch.setattr(field, "_parts", parts)
    device_project = work / name
    argv = ["field", name, "-bias", "0", "--mode", "full"]
    with project_root_context(device_project):
        for drain in (0.05, 0.05000001):
            own = {"drain_bias": drain, "gate_start": -7.0, "gate_stop": 1.0, "gate_step": 0.25}
            options = {**vars(build_parser().parse_args(argv)), "_argv": argv, "_run_path": "", "own": own}
            field.solve({**options, "_files": {"device": device_json(name)}})

    starts: list[Any] = []
    monkeypatch.setattr(field, "start", lambda *args, **kwargs: starts.append(args))
    kwargs: dict[str, Any] = {
        "det_name": name, "jobs": None, "batch": False, "mem": 1, "dry_run": False,
        "_application": True, "_entry_command_prefix": ("hemt",),
    }  # fmt: skip

    def run() -> None:
        with project_root_context(app_root):
            if entry == "raser field <experiment>":
                workflow_module.make_shared(hemt, kwargs, app_root)
            else:
                execute(hemt, {**kwargs, "det_name": None})

    if entry == "the finished experiment again":
        run()

    # field/ as six digits left it: one name for both, linked to the later one.
    root = device_project / "field"
    table = json.loads((root / "points.json").read_text())
    first, second = (
        f"drain_bias_{drain}_gate_start_-7_gate_step_0.25_gate_stop_1_voltage_0" for drain in ("0.05", "0.05000001")
    )
    nodes_of = {point: table[point]["node"] for point in (first, second)}
    later = root / "nodes" / nodes_of[second]
    shutil.rmtree(root / "points")
    nodes.link(root / "points" / first, later)
    nodes.write_points(root, {first: table[second]})

    run()

    assert starts == []
    assert sorted(path.name for path in (root / "points").iterdir()) == sorted([first, second])
    table = json.loads((root / "points.json").read_text())
    assert {point: row["node"] for point, row in table.items()} == nodes_of
    for point, node in nodes_of.items():
        assert (root / "points" / point).resolve() == (root / "nodes" / node).resolve()
    assert [table[point]["values"]["drain_bias"] for point in (first, second)] == [0.05, 0.05000001]

    # While another command writes field/points, a reused field is taken all the same.
    (root / "points" / first).unlink()
    capsys.readouterr()
    held = nodes.lock(root / "points")
    assert held is not None
    try:
        run()
    finally:
        held.close()
    assert "is not updated" in capsys.readouterr().out
    assert starts == []


def _setup_reused_hemt_field(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    entry: str,
) -> tuple[Path, list[Any], Callable[[], None]]:
    import importlib

    from raser.cli.raser import build_parser
    from raser.core.device.build_device import Detector
    from raser.core.device.build_device import device_json
    from raser.core.field.reading import Reading
    from raser.stages import field
    from raser.supports.paths import project_root_context

    hemt = importlib.import_module("raser_app.hemt").WORKFLOW
    name = "AlGaN_GaN_HEMT_TRANSPORT_V1"
    work = tmp_path / "work"
    work.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(work)
    repo = Path(__file__).resolve().parents[2]
    config = json.loads((repo / "src/raser/templates/hemt/config.json").read_text(encoding="utf-8"))
    config["field"]["drain_bias"] = [0.05]
    app_root = work / "hemt"
    app_root.mkdir(parents=True)
    (app_root / "config.json").write_text(json.dumps(config), encoding="utf-8")

    def read_of(kwargs: dict[str, Any]) -> dict[str, Any]:
        reading = Reading(Detector(name, kwargs["_files"]["device"]))
        reading.dimension
        reading.mobility_model
        reading.bandgap_narrowing
        reading.device_dict.get("field", {}).get("solver")
        return {"read": reading.read}

    def parts(kwargs: dict[str, Any]) -> None:
        path = Path(kwargs["_run_path"]) / "node.json"
        record = json.loads(path.read_text())
        path.write_text(json.dumps({**record, "solved": {"potential": [0.0]}}))

    monkeypatch.setattr(field, "_read_of", read_of)
    monkeypatch.setattr(field, "_parts", parts)
    device_project = work / name
    argv = ["field", name, "-bias", "0", "--mode", "full"]
    with project_root_context(device_project):
        own = {"drain_bias": 0.05, "gate_start": -7.0, "gate_stop": 1.0, "gate_step": 0.25}
        options = {**vars(build_parser().parse_args(argv)), "_argv": argv, "_run_path": "", "own": own}
        field.solve({**options, "_files": {"device": device_json(name)}})

    starts: list[Any] = []
    monkeypatch.setattr(field, "start", lambda *args, **kwargs: starts.append(args))
    kwargs: dict[str, Any] = {
        "det_name": name, "jobs": None, "batch": False, "mem": 1, "dry_run": False,
        "_application": True, "_entry_command_prefix": ("hemt",),
    }  # fmt: skip

    def run() -> None:
        with project_root_context(app_root):
            if entry == "_make_shared":
                workflow_module.make_shared(hemt, kwargs, app_root)
            else:
                execute(hemt, {**kwargs, "det_name": None})

    if entry == "_write_points":
        run()

    return device_project, starts, run


@pytest.mark.parametrize("entry", ["_make_shared", "_write_points"])
def test_a_reused_field_with_read_only_points_lock_is_reused_without_error(
    started: list[Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    entry: str,
) -> None:
    device_project, starts, run = _setup_reused_hemt_field(tmp_path, monkeypatch, entry)

    root = device_project / "field"
    lock_file = root / ".points.lock"
    point = "drain_bias_0.05_gate_start_-7_gate_step_0.25_gate_stop_1_voltage_0"
    assert lock_file.is_file()
    try:
        # Already matching view: skips the lock without even warning.
        lock_file.chmod(0o444)
        capsys.readouterr()
        run()
        assert capsys.readouterr().out.count("is not updated") == 0
        assert starts == []

        # Missing/stale view with read-only lock: prints note and still reuses.
        lock_file.chmod(0o644)
        (root / "points" / point).unlink()
        lock_file.chmod(0o444)
        capsys.readouterr()
        run()
        assert "is not updated" in capsys.readouterr().out
        assert starts == []
    finally:
        lock_file.chmod(0o644)


@pytest.mark.parametrize("entry", ["_make_shared", "_write_points"])
def test_a_reused_field_replaces_a_circular_points_symlink(
    started: list[Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    entry: str,
) -> None:
    device_project, starts, run = _setup_reused_hemt_field(tmp_path, monkeypatch, entry)

    root = device_project / "field"
    point = "drain_bias_0.05_gate_start_-7_gate_step_0.25_gate_stop_1_voltage_0"
    link = root / "points" / point
    expected_node = link.resolve()
    link.unlink()
    link.symlink_to(point)

    run()

    assert starts == []
    assert link.is_symlink()
    assert link.resolve() == expected_node
    table = json.loads((root / "points.json").read_text(encoding="utf-8"))
    assert table[point]["node"] == expected_node.name


def _dangling(experiment: Path) -> list[str]:
    """The links under `experiment` that point to nothing, without following any."""
    return sorted(
        os.path.relpath(os.path.join(folder, name), experiment)
        for folder, folders, files in os.walk(experiment)
        for name in folders + files
        if os.path.islink(os.path.join(folder, name)) and not os.path.exists(os.path.join(folder, name))
    )


def _older_layout(experiment: Path) -> tuple[Path, str]:
    """The views of the experiment as the older layout had them: points.json
    a file, points/seed_7/<point> folders of links, a pointer to seed_7
    and analysis a link to an across node of its own; the old view of job 0
    of the deposits, and the table."""
    deposits = (experiment / "deposits").resolve(strict=True)
    for link in ("deposits", "currents", "waveforms", "points.json"):
        (experiment / link).unlink()
    shutil.rmtree(experiment / ".views")
    old = experiment / "points" / "seed_7" / "default" / "deposits"
    old.mkdir(parents=True)
    (old / "0").symlink_to(os.path.relpath(deposits, old))
    (experiment / "points" / "latest").symlink_to("seed_7")
    table = json.dumps({"default": {"values": {}}})
    (experiment / "points.json").write_text(table)
    across = experiment / "nodes" / "across" / "older"
    across.mkdir(parents=True)
    (across / "points.json").write_text("the older across")
    (experiment / "analysis").symlink_to(os.path.join("nodes", "across", "older"))
    return old / "0", table


@pytest.mark.parametrize(
    "failing",
    [
        ".views/older_layout/points.json",
        "points.json",
        "analysis",
        "points",
        ".views/current",
        "switch",
    ],
)
def test_an_error_while_the_older_layout_is_taken_over_leaves_its_views_readable(
    started: list[Any],
    seeded: list[int],
    disk: dict[str, Any],
    ran: list[tuple[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failing: str,
) -> None:
    experiment = tmp_path / "toy"
    _chain_config(experiment)
    execute(_chain(ran), _chain_kwargs())
    old, table = _older_layout(experiment)
    replace_ = os.replace

    def broken(source: Any, target: Any) -> None:
        if Path(target) == experiment / failing or (
            failing == "switch"
            and Path(target) == experiment / ".views" / "current"
            and os.readlink(source) != "older_layout"
        ):
            raise OSError(errno.EIO, "Input/output error")
        replace_(source, target)

    with monkeypatch.context() as patched:
        patched.setattr(workflow_module.os, "replace", broken)
        with pytest.raises(OSError, match="Input/output error"):
            execute(_chain(ran), _chain_kwargs())

    # whichever step fails, the three entries read the older views as they were
    assert os.readlink(experiment / "points" / "latest") == "seed_7"
    assert (experiment / "points.json").read_text() == table
    assert (experiment / "analysis" / "points.json").read_text() == "the older across"
    assert (old / "node.json").is_file()
    assert _dangling(experiment) == []
    assert not list((experiment / ".views").rglob(".*.part"))

    execute(_chain(ran), _chain_kwargs())  # the next run takes it over

    assert os.readlink(experiment / "points.json") == ".views/current/points.json"
    assert json.loads((experiment / "points.json").read_text())["default"]["nodes"]
    assert not os.path.lexists(experiment / "analysis")  # one point: nothing side by side
    assert (experiment / "nodes" / "across" / "older" / "points.json").is_file()
    assert not os.path.lexists(experiment / "points" / "seed_7")
    assert (experiment / "deposits" / "node.json").is_file()
    assert _dangling(experiment) == []


@pytest.mark.parametrize("seed", [None, 2])
def test_an_error_while_the_old_generation_is_retired_never_brings_it_back(
    started: list[Any],
    seeded: list[int],
    disk: dict[str, Any],
    ran: list[tuple[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    seed: int | None,
) -> None:
    experiment = _chain_config(tmp_path / "toy")
    points, latest = experiment / ".views", experiment / ".views" / "current"
    execute(_chain(ran), _chain_kwargs(seed=1))
    first = os.readlink(latest)
    unlink, rmtree = Path.unlink, shutil.rmtree

    def broken_unlink(path: Path, missing_ok: bool = False) -> None:
        if path == points / ".seed_1":
            raise OSError(errno.EIO, "Input/output error")
        unlink(path, missing_ok=missing_ok)

    with monkeypatch.context() as patched:
        patched.setattr(Path, "unlink", broken_unlink)
        with pytest.raises(OSError, match="Input/output error"):
            execute(_chain(ran), _chain_kwargs(seed=seed))
    second = [path.name for path in points.iterdir() if path.name != first and path.is_dir() and not path.is_symlink()]

    # the first stays published as it was; nothing of the second is shown
    assert os.readlink(latest) == first
    assert workflow_module.publish_latest(experiment, second[0], analysed=False, pieces=_chain(ran).slices)
    assert os.readlink(latest) == second[0]

    # an error after the switch, while a generation without --seed is removed
    execute(_chain(ran), _chain_kwargs(seed=None))
    third = os.readlink(latest)

    def broken_rmtree(path: Any, *rest: Any, **named: Any) -> None:
        if Path(path).name == third:
            raise OSError(errno.EIO, "Input/output error")
        rmtree(path, *rest, **named)

    with monkeypatch.context() as patched:
        patched.setattr(workflow_module.shutil, "rmtree", broken_rmtree)
        with pytest.raises(OSError, match="Input/output error"):
            execute(_chain(ran), _chain_kwargs(seed=3))
    fourth = os.readlink(latest)

    assert fourth.startswith(".seed_3.") and (points / third).is_dir()
    assert workflow_module.publish_latest(experiment, third, analysed=False, pieces=_chain(ran).slices) is False
    assert os.readlink(latest) == fourth


def test_migration_reports_the_archived_points_once(
    started: list[Any],
    seeded: list[int],
    disk: dict[str, Any],
    ran: list[tuple[str, Any]],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    experiment = _chain_config(tmp_path / "toy")
    execute(_chain(ran), _chain_kwargs())
    _older_layout(experiment)
    (experiment / "points" / "notes").write_text("keep")
    capsys.readouterr()
    execute(_chain(ran), _chain_kwargs())
    (saved,) = experiment.glob(".points.*")
    assert capsys.readouterr().out.count(str(saved)) == 1
    assert (saved / "notes").read_text() == "keep"
    assert (experiment / ".views/older_layout/points").samefile(saved)
    execute(_chain(ran), _chain_kwargs())
    assert str(saved) not in capsys.readouterr().out


@pytest.mark.parametrize("entry", ["analysis", "currents", "waveforms", "field"])
def test_occupied_entries_stop_the_run_before_the_shared_slices(
    started: list[Any],
    seeded: list[int],
    disk: dict[str, Any],
    ran: list[tuple[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    entry: str,
) -> None:
    chain = _chain(ran)
    shared = Shared(ready=lambda options, files: None, start=lambda kwargs, options, files: None)
    field = Slice("field", lambda options: None, shared=shared, needs=())
    workflow = replace(chain, slices=(chain.slices[0], field, *chain.slices[1:]))
    monkeypatch.setitem(workflow_module.WORKFLOWS, "toy", workflow)
    made: list[Any] = []

    def make_shared(*given: Any) -> set[str]:
        made.append(given)
        return set()

    monkeypatch.setattr(workflow_module, "_make_shared", make_shared)
    experiment = _chain_config(tmp_path / "toy")
    occupied = experiment / entry
    if entry != "waveforms":
        occupied.mkdir()
        occupied = occupied / "points.json"
    occupied.write_text("[]")
    error = SystemExit if entry == "analysis" else FileExistsError
    message = "analysis is a folder" if entry == "analysis" else f"{entry} is not a link"
    with pytest.raises(error, match=message):
        execute(workflow, _chain_kwargs())
    with pytest.raises(error, match=message):
        workflow_module.make_shared(workflow, _chain_kwargs(), experiment)  # raser field <experiment>

    assert made == [] and ran == []
    assert not (experiment / "points").exists()
    assert occupied.read_text() == "[]"


def test_a_generation_without_a_seed_goes_when_another_is_published_and_is_not_made_again(
    started: list[Any], seeded: list[int], disk: dict[str, Any], ran: list[tuple[str, Any]], tmp_path: Path
) -> None:
    experiment = _chain_config(tmp_path / "toy")
    latest = experiment / ".views" / "current"
    execute(_chain(ran), _chain_kwargs(seed=None))
    first = os.readlink(latest)
    node = (experiment / "deposits").resolve()

    execute(_chain(ran), _chain_kwargs(seed=None))

    second = os.readlink(latest)
    assert second != first
    assert not os.path.lexists(experiment / ".views" / first)
    assert not os.path.lexists(
        experiment / ".views" / f".{workflow_module._tag_of(first)}"
    )
    # a job of the first run that ends late
    assert workflow_module.show(experiment, first, [(("deposits",), node)]) is False
    assert workflow_module.publish_latest(experiment, first, analysed=False) is False
    assert not os.path.lexists(experiment / ".views" / first)
    assert os.readlink(latest) == second


def test_a_run_that_stops_before_the_last_stage_leaves_the_published_view_and_keeps_its_generation(
    started: list[Any],
    seeded: list[int],
    disk: dict[str, Any],
    ran: list[tuple[str, Any]],
    tmp_path: Path,
) -> None:
    experiment = _chain_config(tmp_path / "toy")
    points, latest = experiment / ".views", experiment / ".views" / "current"
    execute(_chain(ran), _chain_kwargs())
    whole = os.readlink(latest)

    execute(_chain(ran), _chain_kwargs(seed=None, source="alpha", until="currents"))

    (partial,) = [path.name for path in points.iterdir() if not path.is_symlink() and path.name != whole]
    assert os.readlink(latest) == whole
    assert (points / partial / "currents" / "node.json").is_file()
    assert (experiment / "points.json").resolve() == (points / whole / "points.json").resolve()

    execute(_chain(ran), _chain_kwargs(seed=43))

    assert os.readlink(latest) not in (whole, partial)
    assert (points / whole).is_dir()  # of a seed: kept
    assert (points / partial / "currents").is_symlink()  # never shown as the last: kept


def test_a_run_that_stops_early_over_stages_done_before_still_leaves_the_published_view(
    started: list[Any],
    seeded: list[int],
    disk: dict[str, Any],
    ran: list[tuple[str, Any]],
    tmp_path: Path,
) -> None:
    experiment = _chain_config(tmp_path / "toy")
    latest = experiment / ".views" / "current"
    execute(_chain(ran), _chain_kwargs(seed=42))
    whole = os.readlink(latest)

    # every node it lists is done already, the waveforms of the run before too
    execute(_chain(ran), _chain_kwargs(seed=42, until="currents"))

    assert os.readlink(latest) == whole


def test_an_analysis_that_puts_no_points_side_by_side_publishes_a_run_of_several_points(
    started: list[Any], seeded: list[int], disk: dict[str, Any], ran: list[tuple[str, Any]], tmp_path: Path
) -> None:
    analysed: list[str] = []
    chain = replace(_chain(ran), analysis=lambda root, generation: analysed.append(generation))
    experiment = _chain_config(tmp_path / "toy", source=None)
    config = json.loads((experiment / "config.json").read_text())
    (experiment / "config.json").write_text(json.dumps({**config, "scan": {"source": ["alpha", "beta"]}}))
    execute(chain, _chain_kwargs())
    (generation,) = analysed
    for name in ("source_alpha", "source_beta"):
        inputs = {"slice": "analysis", "point": name}
        place = nodes.node_dir(experiment, "analysis", nodes.node_of(inputs))
        nodes.finish(nodes.start(place, "analysis", inputs, {"code": "abc"}))
        assert workflow_module.show(
            experiment, generation, [(("points", name, "analysis"), place)]
        )

    # each point has its analysis, but no node holds the two of them side by side
    assert workflow_module.publish_latest(experiment, generation, analysed=True, pieces=chain.slices) is False
    assert not os.path.lexists(experiment / ".views" / "current")
    assert workflow_module.publish_latest(
        experiment, generation, analysed=True, pieces=chain.slices, side_by_side=False
    )
    assert os.readlink(experiment / ".views" / "current") == generation
    assert not os.path.lexists(experiment / "analysis")

    # Updating one point must carry the other point into the new table and links.
    latest = experiment / "points"
    beta = (latest / "source_beta" / "analysis").resolve(strict=True)
    updated = {"slice": "analysis", "point": "source_alpha", "jobs": [0, 1]}
    alpha = nodes.node_dir(experiment, "analysis", nodes.node_of(updated))
    nodes.finish(nodes.start(alpha, "analysis", updated, {"code": "abc"}))
    assert workflow_module.link_analysis(experiment, generation, "source_alpha", alpha)
    rows = json.loads((experiment / "points.json").read_text())
    for name, node in (("source_alpha", alpha), ("source_beta", beta)):
        assert (latest / name / "analysis").resolve(strict=True) == node
        assert rows[name]["nodes"]["analysis"] == node.name
    assert not os.path.lexists(experiment / "analysis")


def test_a_run_whose_points_side_by_side_name_other_analyses_than_its_points_is_not_published(
    started: list[Any], seeded: list[int], disk: dict[str, Any], ran: list[tuple[str, Any]], tmp_path: Path
) -> None:
    analysed: list[str] = []
    chain = replace(_chain(ran), analysis=lambda root, generation: analysed.append(generation))
    experiment = _chain_config(tmp_path / "toy", source=None)
    config = json.loads((experiment / "config.json").read_text())
    (experiment / "config.json").write_text(json.dumps({**config, "scan": {"source": ["alpha", "beta"]}}))
    execute(chain, _chain_kwargs())
    (generation,) = analysed
    names = ("source_alpha", "source_beta")

    def analysis(name: str, jobs: int) -> Path:
        inputs = {"slice": "analysis", "point": name, "jobs": list(range(jobs))}
        place = nodes.node_dir(experiment, "analysis", nodes.node_of(inputs))
        nodes.finish(nodes.start(place, "analysis", inputs, {"code": "abc"}))
        return place

    def across(places: list[Path]) -> None:
        inputs = {"slice": "across", "points": [[name, {}, place.name] for name, place in zip(names, places)]}
        place = nodes.node_dir(experiment, "across", nodes.node_of(inputs))
        nodes.finish(nodes.start(place, "across", inputs, {"code": "abc"}))
        nodes.link(experiment / ".views" / generation / "analysis", place)

    one, two = [analysis(name, 1) for name in names], [analysis(name, 2) for name in names]
    for name, place in zip(names, two):
        assert workflow_module.link_analysis(experiment, generation, name, place)
    across([one[0], two[1]])  # a collector that found fewer jobs of the first point

    assert workflow_module.publish_latest(experiment, generation, analysed=True, pieces=chain.slices) is False
    assert not os.path.lexists(experiment / ".views" / "current")
    across(two)
    assert workflow_module.publish_latest(experiment, generation, analysed=True, pieces=chain.slices)
    assert [
        row[2]
        for row in nodes.read((experiment / "analysis").resolve())["inputs"]["points"]
    ] == [(experiment / "points" / name / "analysis").resolve().name for name in names]


def test_two_runs_in_the_same_second_drawing_the_same_random_part_get_generations_of_their_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(workflow_module.time, "strftime", lambda form: "20261210_120000")
    monkeypatch.setattr(workflow_module.secrets, "token_hex", lambda size: "a" * 2 * size)

    with workflow_module.views_lock(tmp_path):
        names = [workflow_module._new_generation(tmp_path, "seed_1") for _ in range(3)]

    base = ".seed_1.20261210_120000_aaaaaa"
    assert names == [base, f"{base}_2", f"{base}_3"]
    assert all((tmp_path / ".views" / name).is_dir() for name in names)
    assert os.readlink(tmp_path / ".views" / ".seed_1") == names[-1]
    assert not workflow_module.generation_active(tmp_path, names[0])


def test_a_file_system_that_cannot_lock_stops_every_writer_of_the_views(
    started: list[Any],
    seeded: list[int],
    disk: dict[str, Any],
    ran: list[tuple[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    experiment = _chain_config(tmp_path / "toy")
    execute(_chain(ran), _chain_kwargs())
    latest = os.readlink(experiment / ".views" / "current")
    node = (experiment / "deposits").resolve()
    flock = workflow_module.fcntl.flock

    def no_locks(handle: Any, operation: int) -> None:
        if str(handle.name).endswith("latest.lock"):
            raise OSError(errno.ENOLCK, "No locks available")
        flock(handle, operation)

    monkeypatch.setattr(workflow_module.fcntl, "flock", no_locks)
    del ran[:]

    with pytest.raises(RuntimeError, match="cannot be locked"):
        execute(_chain(ran), _chain_kwargs(seed=43))
    with pytest.raises(RuntimeError, match="cannot be locked"):
        workflow_module.show(experiment, latest, [(("deposits", "1"), node)])
    with pytest.raises(RuntimeError, match="cannot be locked"):
        workflow_module.publish_latest(experiment, latest, analysed=False)

    assert ran == []  # refused before any job
    assert os.readlink(experiment / ".views" / "current") == latest
    assert not os.path.lexists(experiment / ".views" / latest / "deposits" / "1")


def test_a_run_without_seed_never_takes_the_label_of_a_running_one(tmp_path, monkeypatch):
    monkeypatch.setattr(workflow_module.time, "strftime", lambda form, *rest: "2026_1210_120000")
    monkeypatch.setattr(workflow_module.secrets, "token_hex", lambda size=None: "ab" * (size or 2))
    first = workflow_module._new_label(tmp_path)
    generation = workflow_module._new_generation(tmp_path, first)

    second = workflow_module._new_label(tmp_path)
    workflow_module._new_generation(tmp_path, second)
    (tmp_path / "runs" / "p").mkdir(parents=True)
    (tmp_path / "runs" / "p" / f".{first}_3.lock").touch()
    third = workflow_module._new_label(tmp_path)

    assert first == "2026_1210_120000_abab"
    assert (second, third) == (f"{first}_2", f"{first}_4")
    assert workflow_module.generation_active(tmp_path, generation)


def test_an_error_while_the_analysis_of_the_old_points_goes_leaves_the_new_generation_published(
    started: list[Any],
    seeded: list[int],
    disk: dict[str, Any],
    ran: list[tuple[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    generations: list[str] = []
    chain = replace(_chain(ran), analysis=lambda root, generation: generations.append(generation))
    experiment = _chain_config(tmp_path / "toy", source=None)
    config = json.loads((experiment / "config.json").read_text())
    names = ("source_alpha", "source_beta")

    def analysis(generation: str, name: str) -> Path:
        inputs = {"slice": "analysis", "point": name, "generation": generation}
        place = nodes.node_dir(experiment, "analysis", nodes.node_of(inputs))
        nodes.finish(nodes.start(place, "analysis", inputs, {"code": "abc"}))
        assert workflow_module.link_analysis(experiment, generation, name, place)
        return place

    # two points side by side, published
    (experiment / "config.json").write_text(json.dumps({**config, "scan": {"source": ["alpha", "beta"]}}))
    execute(chain, _chain_kwargs(seed=1))
    places = [analysis(generations[0], name) for name in names]
    inputs = {"slice": "across", "points": [[name, {"source": name[7:]}, place.name] for name, place in zip(names, places)]}
    across = nodes.node_dir(experiment, "across", nodes.node_of(inputs))
    nodes.finish(nodes.start(across, "across", inputs, {"code": "abc"}))
    nodes.link(experiment / ".views" / generations[0] / "analysis", across)
    assert workflow_module.publish_latest(experiment, generations[0], analysed=True, pieces=chain.slices, side_by_side=False)
    assert (experiment / "analysis").resolve() == across

    # one point: the new generation has nothing side by side, and removing <root>/analysis fails
    (experiment / "config.json").write_text(json.dumps({**config, "scan": {"source": ["alpha"]}}))
    execute(chain, _chain_kwargs(seed=2))
    analysis(generations[1], names[0])
    unlink = Path.unlink

    def broken(path: Path, missing_ok: bool = False) -> None:
        if path == experiment / "analysis":
            raise OSError(errno.EIO, "Input/output error")
        unlink(path, missing_ok=missing_ok)

    with monkeypatch.context() as patched:
        patched.setattr(Path, "unlink", broken)
        with pytest.raises(OSError, match="Input/output error"):
            workflow_module.publish_latest(experiment, generations[1], analysed=True, pieces=chain.slices)

    # what is published: the new generation, the old one retired; nothing of the old points is read
    assert os.readlink(experiment / ".views" / "current") == generations[1]
    assert not workflow_module.generation_active(experiment, generations[0])
    assert list(json.loads((experiment / "points.json").read_text())) == [names[0]]
    # what failed: <root>/analysis is left a link to nothing
    assert (experiment / "analysis").is_symlink() and not (experiment / "analysis").exists()


def test_master_seed_range_rejects_out_of_bounds_and_keeps_submission_record_names_within_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raser.lifecycle import scheduler

    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("RASER_SUBMIT_QUEUE", raising=False)
    monkeypatch.delenv("RASER_CLUSTER_JOB", raising=False)
    monkeypatch.setattr(workflow_module, "_commit", lambda: "abc")
    monkeypatch.setattr(scheduler, "submit_job", lambda plan: "101")
    experiment = _experiment_config(tmp_path / "toy")
    monkeypatch.chdir(experiment)
    flow = Workflow(name="toy", device=False, slices=(Slice("reconstruction", lambda options: None),))

    for bad in (-1, True, 2**63, 10**199):
        with pytest.raises(ValueError, match=rf"0, {2**63 - 1}"):
            execute(flow, _kwargs(seed=bad, batch=True, _argv=["toy", "-b", "--seed", str(bad)]))
    assert not (experiment / "runs").exists()

    for good in (0, 2**31 - 1, 2**63 - 1):
        execute(flow, _kwargs(seed=good, batch=True, _argv=["toy", "-b", "--seed", str(good)]))
        folder = experiment / "runs" / "default" / f"seed_{good}"
        record = _record(folder)
        assert record["seed"] == good
        generation = record["generation"]
        assert generation.startswith(f".seed_{good}.")
        submitted = list((folder / "batch").glob("*.submitted"))
        assert len(submitted) == 1
        name_max = os.pathconf(folder / "batch", "PC_NAME_MAX")
        part_bytes = len(os.fsencode(f"{submitted[0].name}.{os.getpid()}.part"))
        assert part_bytes < min(255, name_max)


@pytest.mark.parametrize("standalone", [False, True])
def test_field_ready_between_stamp_and_write_points_matches_pre_ready_nodes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, standalone: bool
) -> None:
    """When a shared field becomes ready after _stamp and before _write_points,
    the table, physical stage read, node.json upstream stamp, and downstream node ID
    must all match the pre-ready run."""
    from raser.core.device.build_device import device_json
    from raser.stages import chain
    from raser.stages import field as field_stage
    from raser.stages.files import field_project

    project = tmp_path / "proj"
    exp = project if standalone else project / "signal"
    exp.mkdir(parents=True)
    device = device_json("HPK-Si-PiN")
    device["bias"]["voltage"] = 200.0
    monkeypatch.setenv("RASER_PROJECT_PATH", str(project))
    monkeypatch.setattr(workflow_module, "_commit", lambda: "abc")
    monkeypatch.setattr("raser.supports.seeding.seed_generators", lambda seed: None)

    field_node = project / "field" / "nodes" / "abcd"

    def make_field_node() -> None:
        (field_node / "plots").mkdir(parents=True, exist_ok=True)
        (field_node / "node.json").write_text(json.dumps({"state": "done"}))

    monkeypatch.setattr(field_stage, "ready", lambda options, files, iv_only=False: field_node if field_node.is_dir() else None)
    monkeypatch.setattr(field_stage, "stamp", lambda options, files, iv_only=False: "abcd" if field_node.is_dir() else None)
    monkeypatch.setattr(field_stage, "view", lambda options, files, iv_only=False, folder=None: None)

    used_fields: list[str] = []

    def run_current(options: dict[str, Any]) -> dict[str, Any]:
        seen = chain._of(options, None)
        with field_project(seen):
            fld = field_stage.folder_of(seen)
        used_fields.append(fld.name)
        (Path(options["_node_paths"]["current"]) / "used-field").write_text(fld.name)
        return {}

    field_slice = Slice("field", lambda options: None, shared=field_stage.SHARED, needs=())
    current_slice = Slice("current", run_current, needs=("field",))
    flow = Workflow(name="toy", slices=(field_slice, current_slice), device=False, seeds=False)

    # Pre-ready reference downstream node ID and measures
    make_field_node()
    workflow_module._check_layout(exp, flow)
    if standalone:
        occupied = exp / "field" / "plots"
        occupied.mkdir()
        with pytest.raises(FileExistsError, match="field/plots is not a link"):
            workflow_module._check_layout(exp, flow)
        occupied.rmdir()
    ref_record: dict[str, Any] = {
        "point": "default",
        "view": "default",
        "commit": "abc",
        "options": {"field.mode": "full"},
        "files": {"device": device},
        "held_in": {"field": "default", "current": "default"},
        "slices": {
            "field": {"options": {"field.mode": "full"}, "files": {"device": device}},
            "current": {"options": {"field.mode": "full"}, "files": {"device": device}},
        },
    }
    workflow_module._stamp(flow, ref_record, ref_record["options"], ref_record["files"])
    expected_inputs, expected_node = workflow_module.job_nodes(flow, ref_record, 0)["current"]
    expected_measure = workflow_module.measured_thing(flow, expected_inputs)
    shutil.rmtree(field_node)

    with workflow_module.views_lock(exp):
        generation = workflow_module._new_generation(exp, "run")
    folder = workflow_module.run_folder(exp, "default")
    record: dict[str, Any] = {
        "point": "default",
        "view": "default",
        "generation": generation,
        "publish": True,
        "commit": "abc",
        "options": {"field.mode": "full"},
        "files": {"device": device},
        "held_in": {"field": "default", "current": "default"},
        "slices": {
            "field": {"options": {"field.mode": "full"}, "files": {"device": device}},
            "current": {"options": {"field.mode": "full"}, "files": {"device": device}},
        },
    }
    workflow_module._stamp(flow, record, record["options"], record["files"])
    make_field_node()

    todo: list[tuple[Any, ...]] = [
        (folder, [0], False, record, [], [], "field,current", ([field_slice], record["options"], record["files"]))
    ]
    kwargs: dict[str, Any] = {"batch": True, "mem": 1, "_argv": [], "_entry_command_prefix": ("signal",)}
    monkeypatch.setattr(
        workflow_module,
        "_start",
        lambda _f, _kw, _folder, _left, alone: workflow_module._run_job(
            _f, {"job_dir": str(_folder), "job_index": 0, "job_slices": _kw["job_slices"], "generation": generation}
        ),
    )
    workflow_module._write_points(flow, kwargs, exp, [], ["default"], todo, generation)
    assert workflow_module._run_points(flow, kwargs, todo, "", set()) == []
    assert workflow_module.publish_latest(exp, generation, analysed=False, pieces=flow.slices)

    row = workflow_module._table(exp)["default"]
    current_dir = nodes.node_dir(exp, "current", row["nodes"]["current"][0])
    assert row["nodes"]["field"] == "abcd"
    assert used_fields == ["abcd"]
    assert (current_dir / "used-field").read_text() == "abcd"
    assert nodes.read(current_dir)["inputs"]["upstream"]["field"] == "abcd"
    assert row["nodes"]["current"] == [expected_node]
    assert row["measures"]["current"] == expected_measure
    if standalone:
        assert not (exp / "field").is_symlink()
        assert (exp / "field" / "plots").resolve(strict=True) == field_node / "plots"
    else:
        assert (exp / "field").resolve() == field_node
    assert (exp / "current").resolve() == current_dir


def test_field_ready_after_table_write_uses_same_snapshot_and_waits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When a shared field becomes ready after the command's readiness snapshot
    (and after _write_points), _run_points keeps the point waiting instead of
    starting a job with an empty field fingerprint."""
    project = tmp_path / "proj"
    exp = project / "signal"
    exp.mkdir(parents=True)
    field_node = project / "field" / "nodes" / "abcd"
    ran_current: list[str] = []

    shared = Shared(
        ready=lambda options, files: field_node if field_node.is_dir() else None,
        start=lambda kwargs, options, files: None,
        stamp=lambda options, files: "abcd" if field_node.is_dir() else None,
    )
    def run_current(options: dict[str, Any]) -> None:
        ran_current.append("ran")

    field_slice = Slice("field", lambda options: None, shared=shared, needs=())
    current_slice = Slice("current", run_current, needs=("field",))
    flow = Workflow(name="toy", slices=(field_slice, current_slice), device=False, seeds=False)

    monkeypatch.setattr(workflow_module, "_commit", lambda: "abc")
    with workflow_module.views_lock(exp):
        generation = workflow_module._new_generation(exp, "run")
    folder = workflow_module.run_folder(exp, "default")
    record: dict[str, Any] = {
        "point": "default",
        "view": "default",
        "generation": generation,
        "publish": True,
        "commit": "abc",
        "options": {},
        "files": {},
        "held_in": {"field": "default", "current": "default"},
        "slices": {"field": {"options": {}, "files": {}}, "current": {"options": {}, "files": {}}},
    }
    todo: list[tuple[Any, ...]] = [(folder, [0], False, record, [], [], "field,current", ([field_slice], {}, {}))]
    kwargs: dict[str, Any] = {"batch": False, "mem": 1, "_argv": [], "_entry_command_prefix": ("signal",)}

    workflow_module._stamp(flow, record, {}, {})
    workflow_module._write_points(flow, kwargs, exp, [], ["default"], todo, generation)
    # Field completes between _write_points and _run_points
    field_node.mkdir(parents=True)

    failed = workflow_module._run_points(flow, kwargs, todo, "", set())
    assert len(failed) == 1 and "wait for field" in failed[0]
    assert ran_current == []
    assert (
        "field"
        not in json.loads((exp / ".views" / generation / "points.json").read_text())[
            "default"
        ]["nodes"]
    )
    assert not (exp / ".views" / "current").exists()


def _across_node(root: Path, generation: str, points: list[tuple[str, Path]]) -> Path:
    table = json.loads((root / ".views" / generation / "points.json").read_text())
    inputs = {"slice": "across", "points": [[name, table[name]["values"], node.name] for name, node in points]}
    place = nodes.node_dir(root, "across", nodes.node_of(inputs))
    return nodes.finish(nodes.start(place, "across", inputs, {"code": "abc"}))


def test_link_analyses_leaves_every_point_untouched_when_any_point_already_has_more_jobs(
    started: list[Any],
    seeded: list[int],
    disk: dict[str, Any],
    ran: list[tuple[str, Any]],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    generations: list[str] = []
    chain = replace(_chain(ran), analysis=lambda root, generation: generations.append(generation))
    experiment = _chain_config(tmp_path / "toy", source=None)
    config = json.loads((experiment / "config.json").read_text())
    (experiment / "config.json").write_text(json.dumps({**config, "scan": {"source": ["alpha", "beta"]}}))
    execute(chain, _chain_kwargs())
    (generation,) = generations
    names = ("source_alpha", "source_beta")

    def analysis(name: str, jobs: int) -> Path:
        inputs = {"slice": "analysis", "point": name, "jobs": list(range(jobs))}
        place = nodes.node_dir(experiment, "analysis", nodes.node_of(inputs))
        nodes.finish(nodes.start(place, "analysis", inputs, {"code": "abc"}))
        return place

    one = [analysis(name, 1) for name in names]
    two = [analysis(name, 2) for name in names]
    assert workflow_module.link_analysis(experiment, generation, names[0], one[0])
    assert workflow_module.link_analysis(experiment, generation, names[1], two[1])
    fewer = [(names[0], two[0]), (names[1], one[1])]
    across = _across_node(experiment, generation, fewer)

    assert workflow_module.link_analyses(experiment, generation, fewer, across=across) is False
    both = list(zip(names, two))
    # No point would lose jobs, but the second row still names the smaller analysis.
    assert workflow_module.link_analyses(experiment, generation, both, across=across) is False
    view = experiment / ".views" / generation
    assert (view / "points" / names[0] / "analysis").resolve() == one[0].resolve()
    assert (view / "points" / names[1] / "analysis").resolve() == two[1].resolve()
    assert not os.path.lexists(view / "analysis")

    # Once an across node covering two points is linked, linking fewer points prints the reason and leaves links untouched.
    across = _across_node(experiment, generation, both)
    assert workflow_module.link_analyses(experiment, generation, both, across=across) is True
    assert [
        (row[0], row[2]) for row in nodes.read(view / "analysis")["inputs"]["points"]
    ] == [
        (name, (view / "points" / name / "analysis").resolve().name) for name in names
    ]
    capsys.readouterr()
    assert workflow_module.link_analyses(experiment, generation, [(names[0], two[0])]) is False
    assert f"the analysis of more points, {across.name}, stays" in capsys.readouterr().out
    assert (view / "analysis").resolve() == across.resolve()


@pytest.mark.parametrize("failure", ["second", "table", "route", "switch", None])
def test_link_analyses_switches_the_published_links_and_table_together(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str | None
) -> None:
    root = tmp_path / "toy"
    with workflow_module.views_lock(root):
        generation = workflow_module._new_generation(root, "seed_1")
    view = root / ".views" / generation
    latest = root / ".views" / "current"
    table = {f"voltage_{v}": {"values": {"voltage": v}, "nodes": {}} for v in (100, 300)}
    nodes.link(view / "points.json", workflow_module._table_node(root, table) / "points.json")

    def analyses(count: int) -> list[tuple[str, Path]]:
        result = []
        for name in table:
            inputs = {"slice": "analysis", "point": name, "jobs": list(range(count))}
            place = nodes.node_dir(root, "analysis", nodes.node_of(inputs))
            result.append((name, nodes.finish(nodes.start(place, "analysis", inputs, {"code": "abc"}))))
        return result

    one, two = analyses(1), analyses(2)
    first, second = (_across_node(root, generation, points) for points in (one, two))
    assert workflow_module.link_analyses(root, generation, one, first)
    assert workflow_module.publish_latest(root, generation, analysed=True, pieces=[])

    def snapshot() -> tuple:
        rows = json.loads((root / "points.json").read_text())
        return (
            [
                (root / "points" / name / "analysis").resolve(strict=True).name
                for name in table
            ],
            (root / "analysis").resolve(strict=True).name,
            [row[2] for row in nodes.read(root / "analysis")["inputs"]["points"]],
            [rows[name]["nodes"]["analysis"] for name in table],
        )

    old_ids, new_ids = [[node.name for _, node in points] for points in (one, two)]
    old = (old_ids, first.name, old_ids, old_ids)
    new = (new_ids, second.name, new_ids, new_ids)
    assert snapshot() == old
    observed: list[tuple] = []
    original = os.replace

    def replace_and_read(source: Path, target: Path) -> None:
        if (
            (failure == "second" and len(observed) == 1)
            or (
                failure == "table"
                and target.name == "points.json"
                and view in target.parents
            )
            or (
                failure == "route"
                and target == view / "points" / "voltage_300" / "analysis"
            )
            or (failure == "switch" and target == view / ".analyses")
        ):
            raise OSError(errno.EIO, f"{failure} replace", str(target))
        original(source, target)
        if view in target.parents:
            observed.append(snapshot())

    monkeypatch.setattr(os, "replace", replace_and_read)
    if failure:
        with pytest.raises(OSError, match=f"{failure} replace") as error:
            workflow_module.link_analyses(root, generation, two, second)
        assert error.value.errno == errno.EIO
        assert observed and observed == [old] * len(observed)
        assert snapshot() == old
        assert not _dangling(root)
        observed.clear()
        failure = None
    assert workflow_module.link_analyses(root, generation, two, second)
    assert observed == [old] * (len(observed) - 1) + [new]
    assert snapshot() == new
    assert os.readlink(latest) == generation


def test_shared_snapshot_skips_holder_point_that_does_not_read_shared_slice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An upstream holder point running only slices independent of a shared
    slice must not query that shared slice's readiness snapshot."""
    seen_voltages: list[int] = []
    fields = {
        v: tmp_path / "fields" / f"v{v}" / "field" / "nodes" / f"node{v:09d}"
        for v in (100, 300)
    }
    for path in fields.values():
        path.mkdir(parents=True)

    def ready(options: dict[str, Any], files: dict[str, Any]) -> Path:
        voltage = int(options["voltage"])
        seen_voltages.append(voltage)
        return fields[voltage]

    shared = Shared(
        ready=ready,
        start=lambda kwargs, options, files: None,
        stamp=lambda options, files: str(options["voltage"]),
    )
    flow = Workflow(
        name="toy",
        slices=(
            Slice("deposit", lambda options: None, keys=()),
            Slice("field", lambda options: None, keys=("voltage",), shared=shared),
            Slice("current", lambda options: None, needs=("deposit", "field"), keys=()),
        ),
        keys=("voltage",),
        device=False,
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(workflow_module, "_commit", lambda: "abc")
    monkeypatch.setattr("raser.supports.seeding.seed_generators", lambda seed: None)
    monkeypatch.setattr(
        workflow_module,
        "_own_process",
        lambda flow_arg, kwargs_arg, words: workflow_module._run_job(
            flow_arg, {**kwargs_arg, "job_dir": words[-1], "generation": words[words.index("--generation") + 1]}
        ),
    )
    root = tmp_path / "toy"
    root.mkdir()
    (root / "config.json").write_text(
        json.dumps({"workflow": "toy", "set": {"voltage": 200}, "scan": {"voltage": [100, 300]}})
    )

    execute(
        flow,
        {
            "jobs": None,
            "batch": False,
            "mem": 1,
            "seed": 1,
            "dry_run": False,
            "_argv": ["toy"],
            "_entry_command_prefix": ("toy",),
        },
    )

    assert set(seen_voltages) == {100, 300}
    assert 200 not in seen_voltages


def test_joined_merges_eight_plane_jobs_without_subset_blowup() -> None:
    chains = [
        {"deposit": f"d{job:03d}", f"reconstruction.{plane}": f"r{job:03d}_{plane}"}
        for job in range(100)
        for plane in range(8)
    ]
    joined = workflow_module._joined(chains)
    assert len(joined) == 100
    assert joined[0] == {"deposit": "d000", **{f"reconstruction.{p}": f"r000_{p}" for p in range(8)}}
    assert joined[-1] == {"deposit": "d099", **{f"reconstruction.{p}": f"r099_{p}" for p in range(8)}}


def test_joined_preserves_conflicts_ended_jobs_and_rootless_chains() -> None:
    chains = [
        {"deposit": "d0", "reconstruction.0": "r0a"},
        {"deposit": "d0", "reconstruction.0": "r0b"},
        {"deposit": "d0", "reconstruction.1": "r1"},
        {"deposit": "d1"},  # ended early before any reconstruction
        {"reconstruction.0": "r0a", "reconstruction.2": "r2"},  # rootless chain compatible with d0/r0a and d1
    ]
    joined = workflow_module._joined(chains)
    assert joined == [
        {"deposit": "d0", "reconstruction.0": "r0a", "reconstruction.1": "r1", "reconstruction.2": "r2"},
        {"deposit": "d0", "reconstruction.0": "r0b", "reconstruction.1": "r1"},
        {"deposit": "d1", "reconstruction.0": "r0a", "reconstruction.2": "r2"},
    ]


def test_regular_file_at_analysis_is_refused_without_overwriting_bytes(tmp_path: Path) -> None:
    root = tmp_path / "exp"
    root.mkdir()
    notes = root / "analysis"
    payload = b"lab notes that must survive\n"
    notes.write_bytes(payload)

    with pytest.raises(SystemExit, match="not a link"):
        workflow_module._check_layout(root, _chain([]))
    assert notes.read_bytes() == payload

    # Regular points.json (older layout migration) remains accepted.
    notes.unlink()
    (root / "points.json").write_text("{}")
    workflow_module._check_layout(root, _chain([]))

    # Under views_lock in publish_latest, a regular file appearing at root/analysis
    # before publication must also be refused with its bytes intact.
    gen = ".seed_1.20261214_120000_aaa111"
    points_dir = root / ".views"
    place = points_dir / gen
    place.mkdir(parents=True)
    (points_dir / ".seed_1").symlink_to(gen)
    rows = {"p1": {"values": {"v": 1}, "nodes": {}}, "p2": {"values": {"v": 2}, "nodes": {}}}
    table_node = root / "nodes" / "table" / "t1"
    table_node.mkdir(parents=True)
    (table_node / "points.json").write_text(json.dumps(rows))
    (place / "points.json").symlink_to(table_node / "points.json")
    across_node = root / "nodes" / "across" / "a1"
    across_node.mkdir(parents=True)
    (across_node / "node.json").write_text(json.dumps({"state": "done", "inputs": {"points": []}}))
    (place / "analysis").symlink_to(across_node)
    notes.write_bytes(payload)

    with pytest.raises(FileExistsError, match="not a link"):
        workflow_module.publish_latest(root, gen, analysed=False, pieces=())
    assert notes.is_file() and not notes.is_symlink()
    assert notes.read_bytes() == payload
    assert not (points_dir / "current").exists()


def test_scan_label_with_slash_is_refused_before_creating_run_directories(tmp_path: Path) -> None:
    flow = Workflow(name="toy", job=lambda o: None, keys=("voltage",), device=False)
    config = {"workflow": "toy", "set": {}, "scan": {"voltage": [100, 200]}, "names": {"voltage": "bias/V"}}
    with pytest.raises(ValueError, match="not a single folder name"):
        workflow_module._points(flow, {}, config, {})
    assert nodes.check_name("") == ""
    assert nodes.check_name("bias_100") == "bias_100"
    for bad in ("bias/V_100", "a\\b", ".", ".."):
        with pytest.raises(ValueError, match="not a single folder name"):
            nodes.check_name(bad)


def test_zero_or_negative_jobs_is_refused_before_any_files_or_submission(tmp_path: Path) -> None:
    import argparse

    parser = argparse.ArgumentParser()
    workflow_module.run_arguments(parser, seeds=True)
    assert parser.parse_args([]).jobs is None
    assert parser.parse_args(["-s", "2"]).jobs == 2
    for bad in ("0", "-1"):
        with pytest.raises(SystemExit):
            parser.parse_args(["-s", bad])

    flow = Workflow(name="toy", job=lambda o: None, keys=(), device=False)
    for bad_jobs in (0, -1):
        with pytest.raises(ValueError, match="positive integer"):
            execute(flow, {"jobs": bad_jobs, "batch": True, "mem": 1, "seed": 1, "dry_run": False})
    assert list(tmp_path.iterdir()) == []


def test_collection_reads_each_stage_directory_and_measures_each_node_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    planes = tuple(f"reco.p{i}" for i in range(4))
    flow = Workflow(
        name="toy_col",
        keys=("v",),
        slices=(
            Slice("deposit", lambda o: None),
            *(Slice(p, lambda o: None, keys=("v",), needs=("deposit",)) for p in planes),
        ),
        device=False,
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setitem(workflow_module.WORKFLOWS, "toy_col", flow)
    monkeypatch.setattr(
        workflow_module,
        "_start",
        lambda wf, kw, folder, indices, alone=False: [
            workflow_module._run_job(
                wf,
                {
                    **kw,
                    "job_dir": str(folder),
                    "job_index": i,
                    "generation": kw.get("_generation"),
                    "run_id": kw.get("_run_id"),
                },
            )
            for i in indices
        ],
    )
    root = tmp_path / "toy_col"
    root.mkdir()
    (root / "config.json").write_text(json.dumps({"workflow": "toy_col", "set": {}, "scan": {"v": [1, 2, 3]}}))
    execute(flow, {"jobs": 2, "batch": False, "mem": 1, "seed": 7, "dry_run": False})

    read_calls = 0
    real_read = nodes.read

    def counting_read(folder: Any) -> dict:
        nonlocal read_calls
        read_calls += 1
        return real_read(folder)

    measured_calls = 0
    real_measured = workflow_module.measured_thing

    def counting_measured(wf: Any, inputs: dict) -> Any:
        nonlocal measured_calls
        measured_calls += 1
        return real_measured(wf, inputs)

    monkeypatch.setattr(nodes, "read", counting_read)
    monkeypatch.setattr(workflow_module, "measured_thing", counting_measured)

    collected = workflow_module.jobs_of_points(root)
    assert len(collected) == 3
    assert all(len(jobs) == 2 for _, _, jobs, _ in collected)
    # 2 deposit nodes + 3*2*4 = 24 reco nodes = 26 node.json files; each read once (not 4x for 4 reco slices).
    assert read_calls == 26
    # Each distinct (slice, node) is fingerprinted at most once across all chains x points.
    assert measured_calls == 26


def test_joined_partitions_24_pad_readout_scan_sharing_deposit_without_2_to_n_hybrids() -> None:
    """Reproduces the 24-pad CFLM counterexample where two scan points
    (readout.pre_window_ns = 12.0 vs 15.0) share 1 deposit and 24 current nodes."""
    pads = [f"p{i}" for i in range(24)]
    written: dict[str, dict[str, dict]] = {"deposit": {"dep0": {"inputs": {"settings": {"deposit.events": 100}}}}}
    chains: list[dict[str, str]] = []
    for pad in pads:
        written[f"current.{pad}"] = {
            f"cur_{pad}": {"inputs": {"settings": {"deposit.events": 100}}}
        }
        written[f"readout.{pad}"] = {}
        written[f"reco.{pad}"] = {}
        for tag, pre_ns in (("12", 12.0), ("15", 15.0)):
            r_id = f"r_{pad}_{tag}"
            rec_id = f"rec_{pad}_{tag}"
            written[f"readout.{pad}"][r_id] = {
                "inputs": {"settings": {"deposit.events": 100, "readout.pre_window_ns": pre_ns}}
            }
            written[f"reco.{pad}"][rec_id] = {
                "inputs": {"settings": {"deposit.events": 100, "readout.pre_window_ns": pre_ns}}
            }
            chains.append(
                {
                    "deposit": "dep0",
                    f"current.{pad}": f"cur_{pad}",
                    f"readout.{pad}": r_id,
                    f"reco.{pad}": rec_id,
                }
            )

    joined = workflow_module._joined(chains, written)
    assert len(joined) == 2
    for tag in ("12", "15"):
        expected = {
            "deposit": "dep0",
            **{f"current.{pad}": f"cur_{pad}" for pad in pads},
            **{f"readout.{pad}": f"r_{pad}_{tag}" for pad in pads},
            **{f"reco.{pad}": f"rec_{pad}_{tag}" for pad in pads},
        }
        assert expected in joined


def test_joined_partitions_24_pad_multiversion_without_2_to_n_hybrids() -> None:
    """When 24 pads all carry both v2 and v3 readout nodes on disk with
    identical settings/components/upstream, _joined must produce 2 coherent
    jobs rather than 2^24 cross-version hybrids; a single-version sibling slice
    (e.g. mixed v0/v1 reconstruction) still joins cleanly with each version."""
    pads = [f"p{i}" for i in range(24)]
    written: dict[str, dict[str, dict]] = {"deposit": {"dep0": {"inputs": {"settings": {"e": 1}}}}}
    chains: list[dict[str, str]] = []
    for pad in pads:
        written[f"readout.{pad}"] = {}
        for ver in (2, 3):
            rid = f"r_{pad}_v{ver}"
            written[f"readout.{pad}"][rid] = {"inputs": {"settings": {"e": 1}, "version": ver}}
            chains.append({"deposit": "dep0", f"readout.{pad}": rid})
    joined = workflow_module._joined(chains, written)
    assert len(joined) == 2
    for ver in (2, 3):
        assert {"deposit": "dep0", **{f"readout.{pad}": f"r_{pad}_v{ver}" for pad in pads}} in joined

    # Mixed per-slice versions: front1 only has v0, while rear1..rear3 each have v0 and v1.
    mixed_written: dict[str, dict[str, dict]] = {
        "deposit": {"dep0": {"inputs": {"settings": {}}}},
        "reconstruction.front1": {"f1_v0": {"inputs": {"settings": {}, "version": 0}}},
    }
    mixed_chains: list[dict[str, str]] = [{"deposit": "dep0", "reconstruction.front1": "f1_v0"}]
    for pos in ("rear1", "rear2", "rear3"):
        mixed_written[f"reconstruction.{pos}"] = {}
        for ver in (0, 1):
            nid = f"{pos}_v{ver}"
            mixed_written[f"reconstruction.{pos}"][nid] = {"inputs": {"settings": {}, "version": ver}}
            mixed_chains.append({"deposit": "dep0", f"reconstruction.{pos}": nid})
    mixed_joined = workflow_module._joined(mixed_chains, mixed_written)
    assert len(mixed_joined) == 2
    for ver in (0, 1):
        expected = {
            "deposit": "dep0",
            "reconstruction.front1": "f1_v0",
            **{f"reconstruction.{pos}": f"{pos}_v{ver}" for pos in ("rear1", "rear2", "rear3")},
        }
        assert expected in mixed_joined


@pytest.mark.parametrize("n_pads", [6, 24])
def test_dual_point_readout_scan_end_to_end_collects_exact_jobs_without_hybrids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, n_pads: int
) -> None:
    """End-to-end dual-point readout scan (readout.pre_window_ns = [12.0, 15.0])
    sharing 1 deposit + K current.<pad> nodes and forking readout..reconstruction
    across K pads (1 + 5K slices; 121 for K=24): complete_points and
    jobs_of_points must return 2 exact jobs with zero cross-point mixing and
    no 2^K candidate blowup."""
    pads = tuple(f"p{i}" for i in range(n_pads))
    pieces = [Slice("deposit", lambda o: None)]
    for pad in pads:
        pieces.append(Slice(f"current.{pad}", lambda o: None, needs=("deposit",)))
        pieces.append(Slice(f"readout.{pad}", lambda o: None, keys=("pre_window_ns",), needs=(f"current.{pad}",)))
        pieces.append(Slice(f"digitizer.{pad}", lambda o: None, needs=(f"readout.{pad}",)))
        pieces.append(Slice(f"trigger.{pad}", lambda o: None, needs=(f"digitizer.{pad}",)))
        pieces.append(Slice(f"reconstruction.{pad}", lambda o: None, needs=(f"trigger.{pad}",)))
    flow = Workflow(name="toy_dual", keys=("pre_window_ns",), slices=tuple(pieces), device=False)

    monkeypatch.chdir(tmp_path)
    monkeypatch.setitem(workflow_module.WORKFLOWS, "toy_dual", flow)
    monkeypatch.setattr(workflow_module, "_commit", lambda: "abc")
    monkeypatch.setattr("raser.supports.seeding.seed_generators", lambda seed: None)
    monkeypatch.setattr(
        workflow_module,
        "_start",
        lambda wf, kw, folder, indices, alone=False: [
            workflow_module._run_job(
                wf,
                {
                    **kw,
                    "job_dir": str(folder),
                    "job_index": i,
                    "generation": kw.get("_generation"),
                    "run_id": kw.get("_run_id"),
                },
            )
            for i in indices
        ],
    )
    root = tmp_path / "toy_dual"
    root.mkdir()
    (root / "config.json").write_text(
        json.dumps({"workflow": "toy_dual", "set": {}, "scan": {"pre_window_ns": [12, 15]}})
    )
    execute(flow, {"jobs": 1, "batch": False, "mem": 1, "seed": 1, "dry_run": False})

    gen = os.readlink(root / ".views" / "current")
    assert workflow_module.complete_points(root, gen) == ["pre_window_ns_12", "pre_window_ns_15"]

    joined_sizes: list[tuple[int, int]] = []
    real_joined = workflow_module._joined

    def spy_joined(chains: Any, written: Any = None) -> list[dict]:
        out = real_joined(chains, written)
        joined_sizes.append((len(chains), len(out)))
        return out

    monkeypatch.setattr(workflow_module, "_joined", spy_joined)
    collected = workflow_module.jobs_of_points(root, gen)

    assert [name for name, _, _, _ in collected] == ["pre_window_ns_12", "pre_window_ns_15"]
    assert all(out_len == 1 for _, out_len in joined_sizes)
    by_point = {name: (jobs_list, apart) for name, _, jobs_list, apart in collected}
    table = json.loads((root / ".views" / gen / "points.json").read_text())
    for point_name in ("pre_window_ns_12", "pre_window_ns_15"):
        jobs_list, apart = by_point[point_name]
        assert len(jobs_list) == 1
        assert apart == []
        chain = jobs_list[0][1]
        assert len(chain) == 1 + 5 * n_pads
        for slice_name, node_id in chain.items():
            rec = nodes.read(nodes.node_dir(root, workflow_module.stage_of(slice_name), node_id))
            assert workflow_module.measured_thing(flow, rec["inputs"]) == table[point_name]["measures"][slice_name]

    job12 = by_point["pre_window_ns_12"][0][0][1]
    job15 = by_point["pre_window_ns_15"][0][0][1]
    assert job12["deposit"] == job15["deposit"]
    for pad in pads:
        assert job12[f"current.{pad}"] == job15[f"current.{pad}"]
        for stage in ("readout", "digitizer", "trigger", "reconstruction"):
            assert job12[f"{stage}.{pad}"] != job15[f"{stage}.{pad}"]


@pytest.mark.parametrize(
    ("extra_reco", "expected_slices"),
    [
        ({"hits": "deposit"}, 7),
        ({"hits": "charge", "charge_threshold_fC": 0.5, "seed_charge_threshold_fC": 1.0}, 13),
        ({"hits": "deposit", "front1.hits": "charge", "charge_threshold_fC": 0.5, "seed_charge_threshold_fC": 1.0}, 8),
        (
            {
                "hits": "deposit",
                "front1.hits": "charge",
                "front2.hits": "signal",
                "charge_threshold_fC": 0.5,
                "seed_charge_threshold_fC": 1.0,
            },
            12,
        ),
    ],
)
def test_pimg_mixed_reconstruction_versions_collects_one_complete_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra_reco: dict[str, Any], expected_slices: int
) -> None:
    """Pimg mixes reconstruction slices at version=0 (charge) and version=1
    (deposit/signal) within one experiment; both jobs_of_points and direct
    _joined(raw_chains, written) must keep all slices together as 1 job."""
    from raser.stages import field as field_stage
    from raser_app.pimg import WORKFLOW as PIMG

    root = tmp_path / "pimg"
    template_dir = Path(__file__).resolve().parents[2] / "src" / "raser" / "templates" / "pimg"
    shutil.copytree(template_dir, root)
    cfg = json.loads((root / "config.json").read_text())
    cfg["reconstruction"].update(extra_reco)
    (root / "config.json").write_text(json.dumps(cfg))

    field_dir = tmp_path / "field" / "nodes" / "fakefield"
    field_dir.mkdir(parents=True)
    (field_dir / "node.json").write_text(json.dumps({"state": "done"}))
    monkeypatch.setattr(field_stage, "ready", lambda *a, **kw: field_dir)
    monkeypatch.setattr(field_stage, "stamp", lambda *a, **kw: "fakefield")
    monkeypatch.setattr(field_stage, "view", lambda *a, **kw: None)
    monkeypatch.setattr(workflow_module, "_commit", lambda: "abc")
    monkeypatch.setattr("raser.supports.seeding.seed_generators", lambda seed: None)

    orig_reslice = PIMG.reslice
    assert orig_reslice is not None

    def stub_reslice(opts: dict[str, Any]) -> tuple[Slice, ...]:
        return tuple(replace(s, run=(lambda o: {})) if not s.shared else s for s in orig_reslice(opts))

    stub_wf = replace(
        PIMG,
        slices=tuple(replace(s, run=(lambda o: {})) if not s.shared else s for s in PIMG.slices),
        reslice=stub_reslice,
        analysis=None,
    )
    monkeypatch.setitem(workflow_module.WORKFLOWS, "pimg", stub_wf)
    monkeypatch.setattr(
        workflow_module,
        "_start",
        lambda wf, kw, folder, indices, alone=False: [
            workflow_module._run_job(
                wf,
                {
                    **kw,
                    "job_dir": str(folder),
                    "job_index": i,
                    "generation": kw.get("_generation"),
                    "run_id": kw.get("_run_id"),
                },
            )
            for i in indices
        ],
    )
    monkeypatch.chdir(root)
    execute(stub_wf, {"jobs": 1, "batch": False, "mem": 1, "seed": 7, "dry_run": False})

    gen = os.readlink(root / ".views" / "current")
    assert workflow_module.complete_points(root, gen) == ["default"]
    collected = workflow_module.jobs_of_points(root, gen)
    assert len(collected) == 1
    point_name, _vals, jobs_list, apart = collected[0]
    assert point_name == "default"
    assert apart == []
    assert len(jobs_list) == 1
    assert len(jobs_list[0][1]) == expected_slices

    # Also verify direct _joined(raw_chains, written) preserves 1 complete job.
    asked = workflow_module.read_config(stub_wf, root).get("set", {})
    active_flow = workflow_module.of_run(stub_wf, asked)
    own = [s for s in active_flow.slices if not s.shared]
    written: dict[str, dict[str, dict]] = {s.name: {} for s in own}
    for path in sorted((root / "nodes").rglob("node.json")):
        rec = nodes.read(path.parent)
        sname = (rec.get("inputs") or {}).get("slice")
        if sname in written:
            written[sname][rec["node"]] = rec
    raw_chains = workflow_module._chains(active_flow.slices, workflow_module._nodes_of(active_flow.slices, written))
    joined = workflow_module._joined(raw_chains, written)
    assert len(joined) == 1
    assert len(joined[0]) == expected_slices


def test_nodes_of_blocks_rootless_orphans_on_24_pad_9_job_legacy_metadata() -> None:
    """Legacy 9-job x 24-pad metadata whose digitizer/trigger upstream layout no
    longer matches the active workflow must not leak orphaned reconstruction
    tails into `_chains`/`_joined` (which otherwise causes 9^25 cross-job
    Cartesian blowup). Partial-match 4643089-like metadata (24-readout digitizer
    present, trigger excluded) must likewise exclude reconstruction and keep
    historical visibility unchanged (0 finished jobs)."""
    pads = tuple(f"p{i}" for i in range(24))
    readout_names = tuple(f"readout.{pad}" for pad in pads)
    digitizer_names = tuple(f"digitizer.{pad}" for pad in pads)
    pieces = (
        Slice("deposit", lambda _o: None, needs=()),
        *(Slice(f"current.{pad}", lambda _o: None, needs=("deposit",)) for pad in pads),
        *(Slice(f"readout.{pad}", lambda _o: None, needs=(f"current.{pad}",)) for pad in pads),
        *(Slice(f"digitizer.{pad}", lambda _o: None, needs=readout_names) for pad in pads),
        *(Slice(f"trigger.{pad}", lambda _o: None, needs=digitizer_names) for pad in pads),
        *(
            Slice(f"reconstruction.{pad}", lambda _o: None, needs=(f"trigger.{pad}", f"digitizer.{pad}"))
            for pad in pads
        ),
    )

    def build_written(n_jobs: int, *, multi_readout_digitizer: bool) -> dict[str, dict[str, dict[str, Any]]]:
        written: dict[str, dict[str, dict[str, Any]]] = {piece.name: {} for piece in pieces}
        for job in range(n_jobs):
            dep = f"dep_{job}"
            written["deposit"][dep] = {
                "node": dep,
                "state": "done",
                "inputs": {"slice": "deposit", "settings": {}, "upstream": {}},
            }
            ro_map: dict[str, str] = {}
            for pad in pads:
                cur = f"cur_{job}_{pad}"
                ro = f"ro_{job}_{pad}"
                ro_map[f"readout.{pad}"] = ro
                written[f"current.{pad}"][cur] = {
                    "node": cur,
                    "state": "done",
                    "inputs": {"slice": f"current.{pad}", "settings": {}, "upstream": {"deposit": dep}},
                }
                written[f"readout.{pad}"][ro] = {
                    "node": ro,
                    "state": "done",
                    "inputs": {"slice": f"readout.{pad}", "settings": {}, "upstream": {f"current.{pad}": cur}},
                }
            for pad in pads:
                digi = f"digi_{job}_{pad}"
                trig = f"trig_{job}_{pad}"
                rec = f"rec_{job}_{pad}"
                digi_up = dict(ro_map) if multi_readout_digitizer else {f"readout.{pad}": ro_map[f"readout.{pad}"]}
                written[f"digitizer.{pad}"][digi] = {
                    "node": digi,
                    "state": "done",
                    "inputs": {"slice": f"digitizer.{pad}", "settings": {}, "upstream": digi_up},
                }
                written[f"trigger.{pad}"][trig] = {
                    "node": trig,
                    "state": "done",
                    "inputs": {"slice": f"trigger.{pad}", "settings": {}, "upstream": {f"digitizer.{pad}": digi}},
                }
                written[f"reconstruction.{pad}"][rec] = {
                    "node": rec,
                    "state": "done",
                    "inputs": {
                        "slice": f"reconstruction.{pad}",
                        "settings": {},
                        "upstream": {f"trigger.{pad}": trig, f"digitizer.{pad}": digi},
                    },
                }
        return written

    # 9 jobs x 24 pads legacy 1-readout digitizer: all digitizer/trigger/reconstruction dropped.
    legacy = build_written(9, multi_readout_digitizer=False)
    same = workflow_module._nodes_of(pieces, legacy)
    assert len(same["deposit"]) == 9
    for pad in pads:
        assert len(same[f"current.{pad}"]) == 9
        assert len(same[f"readout.{pad}"]) == 9
        assert same[f"digitizer.{pad}"] == {}
        assert same[f"trigger.{pad}"] == {}
        assert same[f"reconstruction.{pad}"] == {}
    chains = workflow_module._chains(pieces, same)
    assert len(chains) == 9 * 24
    assert all("deposit" in chain for chain in chains)
    joined = workflow_module._joined(chains)
    assert len(joined) == 9
    assert joined == workflow_module._joined(chains, legacy)
    assert all(
        not workflow_module._finished(pieces, {name: legacy[name][node]["state"] for name, node in chain.items()})
        for chain in joined
    )

    # 2 jobs x 24 pads (4643089-like): 24-readout digitizer matches, 1-digitizer trigger excluded ->
    # reconstruction (partial upstream missing) is also excluded, finished stays 0.
    partial = build_written(2, multi_readout_digitizer=True)
    same_partial = workflow_module._nodes_of(pieces, partial)
    for pad in pads:
        assert len(same_partial[f"digitizer.{pad}"]) == 2
        assert same_partial[f"trigger.{pad}"] == {}
        assert same_partial[f"reconstruction.{pad}"] == {}
    chains_partial = workflow_module._chains(pieces, same_partial)
    assert len(chains_partial) == 2 * 24
    assert all("deposit" in chain and not any(k.startswith("reconstruction.") for k in chain) for chain in chains_partial)
    joined_partial = workflow_module._joined(chains_partial)
    assert len(joined_partial) == 2
    assert all(
        not workflow_module._finished(pieces, {name: partial[name][node]["state"] for name, node in chain.items()})
        for chain in joined_partial
    )


def test_nodes_of_blocks_partial_upstream_missing_from_cross_job_grafting() -> None:
    """A node declaring multiple own-slice upstreams must be rejected whenever
    even one upstream node is missing from `_nodes_of`, preventing `_joined`
    from grafting another job's same-named upstream onto it. Orphaned tails and
    rootless cycles must likewise be rejected."""
    pieces = (
        Slice("deposit", lambda _o: None, needs=()),
        Slice("digitizer", lambda _o: None, needs=("deposit",)),
        Slice("trigger", lambda _o: None, needs=("deposit",)),
        Slice("reconstruction", lambda _o: None, needs=("trigger", "digitizer")),
    )
    # Job A has intact deposit+digitizer_a+trigger_a+reco_a.
    # reco_partial shares deposit+digitizer_a with Job A, but its declared trigger_missing
    # is absent: without partial-upstream rejection, `_chains` would drop trigger from
    # reco_partial and `_joined` could fuse reco_partial with trigger_a or another job's trigger.
    written: dict[str, dict[str, dict[str, Any]]] = {
        "deposit": {
            "dep_0": {"node": "dep_0", "state": "done", "inputs": {"slice": "deposit", "settings": {}, "upstream": {}}},
            "dep_ended": {
                "node": "dep_ended",
                "state": "ended",
                "inputs": {"slice": "deposit", "settings": {}, "upstream": {}},
            },
        },
        "digitizer": {
            "digi_a": {
                "node": "digi_a",
                "state": "done",
                "inputs": {"slice": "digitizer", "settings": {}, "upstream": {"deposit": "dep_0"}},
            },
        },
        "trigger": {
            "trig_a": {
                "node": "trig_a",
                "state": "done",
                "inputs": {"slice": "trigger", "settings": {}, "upstream": {"deposit": "dep_0"}},
            },
            "trig_other": {
                "node": "trig_other",
                "state": "done",
                "inputs": {"slice": "trigger", "settings": {}, "upstream": {"deposit": "dep_0"}},
            },
        },
        "reconstruction": {
            "reco_a": {
                "node": "reco_a",
                "state": "done",
                "inputs": {
                    "slice": "reconstruction",
                    "settings": {},
                    "upstream": {"trigger": "trig_a", "digitizer": "digi_a"},
                },
            },
            "reco_partial": {
                "node": "reco_partial",
                "state": "done",
                "inputs": {
                    "slice": "reconstruction",
                    "settings": {},
                    "upstream": {"trigger": "trig_missing", "digitizer": "digi_a"},
                },
            },
            "reco_orphan": {
                "node": "reco_orphan",
                "state": "done",
                "inputs": {
                    "slice": "reconstruction",
                    "settings": {},
                    "upstream": {"trigger": "trig_missing", "digitizer": "digi_missing"},
                },
            },
        },
    }
    same = workflow_module._nodes_of(pieces, written)
    assert set(same["reconstruction"]) == {"reco_a"}
    chains = workflow_module._chains(pieces, same)
    joined = workflow_module._joined(chains, written)
    assert {"deposit": "dep_0", "digitizer": "digi_a", "trigger": "trig_a", "reconstruction": "reco_a"} in joined
    assert {"deposit": "dep_ended"} in joined
    assert all(chain.get("reconstruction") not in {"reco_partial", "reco_orphan"} for chain in joined)

    # Rootless cyclic metadata on disk cannot enter `_nodes_of`.
    cyc_pieces = (
        Slice("root", lambda _o: None, needs=()),
        Slice("a", lambda _o: None, needs=("b",)),
        Slice("b", lambda _o: None, needs=("a",)),
    )
    cyc_written: dict[str, dict[str, dict[str, Any]]] = {
        "root": {"r0": {"node": "r0", "state": "done", "inputs": {"slice": "root", "settings": {}, "upstream": {}}}},
        "a": {"a0": {"node": "a0", "state": "done", "inputs": {"slice": "a", "settings": {}, "upstream": {"b": "b0"}}}},
        "b": {"b0": {"node": "b0", "state": "done", "inputs": {"slice": "b", "settings": {}, "upstream": {"a": "a0"}}}},
    }
    cyc_same = workflow_module._nodes_of(cyc_pieces, cyc_written)
    assert set(cyc_same["root"]) == {"r0"}
    assert cyc_same["a"] == {}
    assert cyc_same["b"] == {}


def test_nodes_of_preserves_ended_history_multipoint_mixed_versions_set_apart_and_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Positive reachability filtering in `_nodes_of` must keep intact:
    early-ended jobs, complete historical jobs, multi-point scans, mixed
    per-slice versions, set-apart (`not counted`) jobs, and `status`."""
    from raser.lifecycle import slices as slices_mod
    from raser.lifecycle import status as status_mod

    def run_dep(options: dict[str, Any]) -> None:
        if options.get("end_early") == 1:
            raise slices_mod.Ended()

    def make_flow() -> Workflow:
        return Workflow(
            name="toy_preserve",
            keys=("opt", "end_early", "mode"),
            slices=(
                Slice("deposit", run_dep, keys=("end_early",), needs=()),
                Slice("reco.a", lambda _o: None, keys=("opt", "mode"), needs=("deposit",), version=0),
                Slice("reco.b", lambda _o: None, keys=("opt", "mode"), needs=("deposit",), version=1),
            ),
            device=False,
        )

    flow = make_flow()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setitem(workflow_module.WORKFLOWS, "toy_preserve", flow)
    monkeypatch.setattr(workflow_module, "_commit", lambda: "abc")
    monkeypatch.setattr("raser.supports.seeding.seed_generators", lambda _seed: None)
    monkeypatch.setattr(
        workflow_module,
        "_start",
        lambda wf, kw, folder, indices, alone=False: [
            workflow_module._run_job(
                wf,
                {
                    **kw,
                    "job_dir": str(folder),
                    "job_index": i,
                    "generation": kw.get("_generation"),
                    "run_id": kw.get("_run_id"),
                },
            )
            for i in indices
        ],
    )

    root = tmp_path / "toy_preserve"
    root.mkdir()

    # 1. Historical complete job with mode="old" (counted under its own generation,
    #    and becomes `not counted` under opt_1 after switching to mode="new").
    (root / "config.json").write_text(
        json.dumps({"workflow": "toy_preserve", "set": {"opt": 1, "end_early": 0, "mode": "old"}, "scan": {}})
    )
    execute(flow, {"jobs": 1, "batch": False, "mem": 1, "seed": 1, "dry_run": False})
    hist_gen = os.readlink(root / ".views" / "current")
    hist_collected = workflow_module.jobs_of_points(root, hist_gen)
    assert len(hist_collected) == 1
    assert len(hist_collected[0][2]) == 1
    assert set(hist_collected[0][2][0][1]) == {"deposit", "reco.a", "reco.b"}

    # 2. Early-ended job (deposit raises Ended -> no downstream reco nodes, still complete).
    (root / "config.json").write_text(
        json.dumps({"workflow": "toy_preserve", "set": {"opt": 1, "end_early": 1, "mode": "new"}, "scan": {}})
    )
    execute(flow, {"jobs": 1, "batch": False, "mem": 1, "seed": 2, "dry_run": False})
    ended_gen = os.readlink(root / ".views" / "current")
    ended_collected = workflow_module.jobs_of_points(root, ended_gen)
    assert len(ended_collected) == 1
    assert len(ended_collected[0][2]) == 1
    assert set(ended_collected[0][2][0][1]) == {"deposit"}

    # 3. Multi-point scan (opt=[1, 2]) with mixed per-slice versions (reco.a v0, reco.b v1)
    #    plus historical mode="old" job retained in `apart`.
    (root / "config.json").write_text(
        json.dumps({"workflow": "toy_preserve", "set": {"end_early": 0, "mode": "new"}, "scan": {"opt": [1, 2]}})
    )
    execute(flow, {"jobs": 1, "batch": False, "mem": 1, "seed": 3, "dry_run": False})
    gen = os.readlink(root / ".views" / "current")
    assert workflow_module.complete_points(root, gen) == ["opt_1", "opt_2"]

    collected = workflow_module.jobs_of_points(root, gen)
    by_point = {name: (jobs_list, apart) for name, _vals, jobs_list, apart in collected}
    assert set(by_point) == {"opt_1", "opt_2"}
    for pt in ("opt_1", "opt_2"):
        jobs_list, apart = by_point[pt]
        assert len(jobs_list) == 1
        assert set(jobs_list[0][1]) == {"deposit", "reco.a", "reco.b"}
    assert any(diff.get("mode") == "old" for _count, diff in by_point["opt_1"][1])
    assert not any(diff.get("mode") == "old" for _count, diff in by_point["opt_2"][1])

    # 4. Status reports all slices done for both scan points.
    for pt in ("opt_1", "opt_2"):
        folder = root / "runs" / pt / "seed_3"
        rec = json.loads((folder / "run.json").read_text())
        states = status_mod.folder_states(flow, folder, rec)
        nonempty = {name: {k: v for k, v in by_state.items() if v} for name, by_state in states.items()}
        assert nonempty == {name: {"done": [0]} for name in ("deposit", "reco.a", "reco.b")}


def test_collect_rejects_cross_job_119_plus_2_hybrid_when_partial_nodes_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With 3 jobs on a 24-pad (121-slice) workflow where job 0 is missing
    `digitizer.p0`, job 1 is missing `trigger.p0` and `reconstruction.p0`, and
    job 2 is complete, `stages.analysis.collect` must pass only complete job 2
    to `write` and never fuse job 1's 119 slices with job 0's orphaned 2 slices."""
    from raser.stages import analysis as stage_analysis

    pads = tuple(f"p{i}" for i in range(24))
    readout_names = tuple(f"readout.{pad}" for pad in pads)
    pieces = (
        Slice("deposit", lambda _o: None, needs=()),
        *(Slice(f"current.{pad}", lambda _o: None, needs=("deposit",)) for pad in pads),
        *(Slice(f"readout.{pad}", lambda _o: None, needs=(f"current.{pad}",)) for pad in pads),
        *(Slice(f"digitizer.{pad}", lambda _o: None, needs=readout_names) for pad in pads),
        *(Slice(f"trigger.{pad}", lambda _o: None, needs=(f"digitizer.{pad}",)) for pad in pads),
        *(
            Slice(f"reconstruction.{pad}", lambda _o: None, needs=(f"trigger.{pad}", f"digitizer.{pad}"))
            for pad in pads
        ),
    )
    flow = Workflow(name="toy_cflm_partial", keys=(), slices=pieces, device=False)
    monkeypatch.setitem(workflow_module.WORKFLOWS, "toy_cflm_partial", flow)
    monkeypatch.setattr(workflow_module, "_commit", lambda: "abc")

    root = tmp_path / "toy_cflm_partial"
    root.mkdir()
    (root / "config.json").write_text(json.dumps({"workflow": "toy_cflm_partial", "set": {}, "scan": {}}))

    hiding = {
        (0, "digitizer.p0"),
        (1, "trigger.p0"),
        (1, "reconstruction.p0"),
    }
    written_ids: dict[tuple[int, str], str] = {}
    measures: dict[str, str] = {}
    job2_nodes: dict[str, list[str]] = {}
    for job in range(3):
        dep_inputs: dict[str, Any] = {"slice": "deposit", "settings": {}, "components": {}, "upstream": {}, "seed": 100 + job}
        dep_id = nodes.node_of(dep_inputs)
        written_ids[(job, "deposit")] = dep_id
        part = nodes.start(nodes.node_dir(root, "deposit", dep_id), "deposit", dep_inputs, {"job": {"run": "seed_1", "index": job}})
        nodes.finish(part)
        measures.setdefault("deposit", workflow_module.measured_thing(flow, dep_inputs))
        if job == 2:
            job2_nodes["deposit"] = [dep_id]

        ro_map: dict[str, str] = {}
        for pad in pads:
            cur_name = f"current.{pad}"
            cur_inputs = {"slice": cur_name, "settings": {}, "components": {}, "upstream": {"deposit": dep_id}, "seed": 200 + job}
            cur_id = nodes.node_of(cur_inputs)
            written_ids[(job, cur_name)] = cur_id
            part = nodes.start(nodes.node_dir(root, "current", cur_id), "current", cur_inputs, {"job": {"run": "seed_1", "index": job}})
            nodes.finish(part)
            measures.setdefault(cur_name, workflow_module.measured_thing(flow, cur_inputs))
            if job == 2:
                job2_nodes[cur_name] = [cur_id]

            ro_name = f"readout.{pad}"
            ro_inputs = {"slice": ro_name, "settings": {}, "components": {}, "upstream": {cur_name: cur_id}, "seed": 300 + job}
            ro_id = nodes.node_of(ro_inputs)
            written_ids[(job, ro_name)] = ro_id
            ro_map[ro_name] = ro_id
            part = nodes.start(nodes.node_dir(root, "readout", ro_id), "readout", ro_inputs, {"job": {"run": "seed_1", "index": job}})
            nodes.finish(part)
            measures.setdefault(ro_name, workflow_module.measured_thing(flow, ro_inputs))
            if job == 2:
                job2_nodes[ro_name] = [ro_id]

        for pad in pads:
            digi_name = f"digitizer.{pad}"
            digi_inputs = {"slice": digi_name, "settings": {}, "components": {}, "upstream": dict(ro_map), "seed": 400 + job}
            digi_id = nodes.node_of(digi_inputs)
            written_ids[(job, digi_name)] = digi_id
            measures.setdefault(digi_name, workflow_module.measured_thing(flow, digi_inputs))
            if (job, digi_name) not in hiding:
                part = nodes.start(nodes.node_dir(root, "digitizer", digi_id), "digitizer", digi_inputs, {"job": {"run": "seed_1", "index": job}})
                nodes.finish(part)
            if job == 2:
                job2_nodes[digi_name] = [digi_id]

            trig_name = f"trigger.{pad}"
            trig_inputs = {"slice": trig_name, "settings": {}, "components": {}, "upstream": {digi_name: digi_id}, "seed": 500 + job}
            trig_id = nodes.node_of(trig_inputs)
            written_ids[(job, trig_name)] = trig_id
            measures.setdefault(trig_name, workflow_module.measured_thing(flow, trig_inputs))
            if (job, trig_name) not in hiding:
                part = nodes.start(nodes.node_dir(root, "trigger", trig_id), "trigger", trig_inputs, {"job": {"run": "seed_1", "index": job}})
                nodes.finish(part)
            if job == 2:
                job2_nodes[trig_name] = [trig_id]

            reco_name = f"reconstruction.{pad}"
            reco_inputs = {
                "slice": reco_name,
                "settings": {},
                "components": {},
                "upstream": {trig_name: trig_id, digi_name: digi_id},
                "seed": 600 + job,
            }
            reco_id = nodes.node_of(reco_inputs)
            written_ids[(job, reco_name)] = reco_id
            measures.setdefault(reco_name, workflow_module.measured_thing(flow, reco_inputs))
            if (job, reco_name) not in hiding:
                part = nodes.start(nodes.node_dir(root, "reconstruction", reco_id), "reconstruction", reco_inputs, {"job": {"run": "seed_1", "index": job}})
                nodes.finish(part)
            if job == 2:
                job2_nodes[reco_name] = [reco_id]

    gen = ".seed_1.20261215_000000_aaa111"
    view = root / ".views" / gen
    view.mkdir(parents=True)
    (view / "points.json").write_text(
        json.dumps({"default": {"values": {}, "nodes": job2_nodes, "measures": measures}})
    )

    received: list[list[dict[str, str]]] = []

    def fake_write(point_jobs: list[tuple[Path, dict[str, str]]], folder: Path) -> None:
        received.append([dict(chain) for _, chain in point_jobs])
        (folder / "result.json").write_text(json.dumps({"ok": True}))

    stage_analysis.collect(
        root,
        gen,
        write=fake_write,
        form=1,
        check_result=lambda _result, _folder: None,
        summary=lambda _result: "ok",
    )
    assert len(received) == 1
    assert len(received[0]) == 1
    only_chain = received[0][0]
    assert len(only_chain) == 121
    assert only_chain == {name: ids[0] for name, ids in job2_nodes.items()}

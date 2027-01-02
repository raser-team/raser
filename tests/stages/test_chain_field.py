from __future__ import annotations

import json
import shutil
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from raser.core.device.build_device import device_json
from raser.core.field.assets import field_pickle_path
from raser.core.field.reading import noted
from raser.core.model.recombination import SRH_LIFETIME
from raser.lifecycle import jobs
from raser.lifecycle import nodes
from raser.lifecycle import workflow
from raser.lifecycle.slices import Shared
from raser.lifecycle.workflow import execute
from raser.stages import chain
from raser.stages import field
from raser_bench.signal import WORKFLOW

EXAMPLES = Path(__file__).resolve().parents[2] / "src" / "raser" / "templates"


@pytest.fixture
def experiment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, signal_config) -> dict[str, Any]:
    """A device "dev" biased at 200 V in a project of its own; the slices
    of the chain only note that they ran, and no generator is seeded."""
    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path / "dev"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(workflow, "_commit", lambda: "abc")
    monkeypatch.setattr(workflow, "device_json", lambda name: {"det_name": name, "bias": {"voltage": 200.0}})
    monkeypatch.setattr("raser.supports.seeding.seed_generators", lambda seed: None)
    # the job of each point runs here, not in a process of its own
    monkeypatch.setattr(
        workflow,
        "_own_process",
        lambda flow, kwargs, words: workflow._run_job(
            flow, {**kwargs, "job_dir": words[-1], "generation": words[words.index("--generation") + 1]}
        ),
    )
    ran: list[str] = []
    seeds: list[tuple[str, str, int]] = []  # slice, point folder, the seed it ran with

    def note(options, name):
        ran.append(name)
        seeds.append((name, Path(options["_run_path"]).parent.name, options["seed"]))
    started: list[float] = []
    state = {"ready": True, "stamp": "first solve"}

    def shared_start(kwargs, options, files):
        started.append(options["voltage"])

    node = tmp_path / "fields" / "field" / "nodes" / "aaaaaaaaaaaa"
    node.mkdir(parents=True)
    shared = Shared(
        ready=lambda options, files: node if state["ready"] else None,
        start=shared_start,
        stamp=lambda options, files: state["stamp"] if state["ready"] else None,
    )
    pieces = tuple(
        replace(piece, run=lambda options, name=piece.name: note(options, name), shared=shared if piece.shared else None)
        for piece in chain.SLICES
    )
    toy = replace(WORKFLOW, slices=pieces, analysis=None)
    signal_config(tmp_path / "dev" / "signal", "dev")
    return {"workflow": toy, "ran": ran, "started": started, "state": state, "root": tmp_path / "dev" / "signal", "seeds": seeds}


def _kwargs(**given: Any) -> dict[str, Any]:
    kwargs: dict[str, Any] = {"det_name": "dev", "jobs": None, "batch": False, "mem": 1, "seed": 1}
    kwargs.update(dry_run=False, _entry_command_prefix=("signal",))
    return {**kwargs, **given}


def _held_in(root: Path, point: str) -> dict[str, str]:
    return json.loads((root / "runs" / point / "seed_1" / "run.json").read_text())["held_in"]


@pytest.mark.parametrize("stage", ["signal", "tct"])
def test_silicon_lifetime_is_checked_on_every_experiment_point(tmp_path, stage) -> None:
    from raser_bench import tct

    flow = WORKFLOW if stage == "signal" else tct.WORKFLOW
    template = "HPK-Si-PiN" if stage == "signal" else "NJU-PiN"
    config = json.loads((EXAMPLES / template / stage / "config.json").read_text())
    config["device"] = "HPK-Si-PiN"
    lifetime: dict[str, list[float | None]] = {"tau_p": [0.001, 0.007]}
    config["field"]["device"] = {"srh_lifetime": lifetime}

    def scan():
        (tmp_path / "config.json").write_text(json.dumps(config))
        return workflow._points(
            flow, {"det_name": "HPK-Si-PiN"}, workflow.read_config(flow, tmp_path), {}
        )

    assert len(scan()[2]) == 2
    for invalid in (None, -1):
        lifetime["tau_p"] = [0.001, invalid]
        with pytest.raises(ValueError, match=r"srh_lifetime\.tau_p"):
            scan()
    axes: dict
    for axes in ({}, {"tau_p": {}}, {"comment": ["a", "b"]}):
        config["field"]["device"]["srh_lifetime"] = axes
        with pytest.raises(ValueError, match="srh_lifetime"):
            scan()


def test_a_field_solved_again_runs_what_reads_it_again_and_keeps_the_deposits(experiment: dict[str, Any]) -> None:
    execute(experiment["workflow"], _kwargs())
    experiment["ran"].clear()
    execute(experiment["workflow"], _kwargs())
    assert experiment["ran"] == []  # the same field: nothing to run

    experiment["state"]["stamp"] = "solved again"
    execute(experiment["workflow"], _kwargs())
    assert experiment["ran"] == ["field", "current", "readout", "digitizer", "trigger", "reconstruction"]

    experiment["ran"].clear()
    execute(experiment["workflow"], _kwargs())
    assert experiment["ran"] == []


def test_a_field_made_by_the_command_is_recorded_as_made_and_the_next_command_runs_nothing(
    experiment: dict[str, Any],
) -> None:
    experiment["state"]["ready"] = False

    def solve(kwargs, options, files):
        experiment["state"]["ready"] = True

    pieces = tuple(
        replace(piece, shared=replace(piece.shared, start=solve)) if piece.shared else piece
        for piece in experiment["workflow"].slices
    )
    toy = replace(experiment["workflow"], slices=pieces)
    execute(toy, _kwargs())
    experiment["ran"].clear()

    execute(toy, _kwargs())

    assert experiment["ran"] == []


def test_a_threshold_is_not_scanned_and_another_one_reconstructs_the_same_waveforms(
    experiment: dict[str, Any], signal_config
) -> None:
    with pytest.raises(ValueError, match="reconstruction.threshold is not scanned"):
        execute(
            experiment["workflow"],
            _kwargs(overlay={"scan": {"reconstruction.threshold": [30, 60]}}),
            register=False,
        )
    assert experiment["ran"] == []

    signal_config(experiment["root"], "dev", **{"reconstruction.threshold": 30})
    execute(experiment["workflow"], _kwargs())
    experiment["ran"].clear()
    signal_config(experiment["root"], "dev", **{"reconstruction.threshold": 60})
    execute(experiment["workflow"], _kwargs())

    assert experiment["ran"] == ["reconstruction"]  # the events are those that were measured


# Deliberate changes: the digitizer slice reading no file of its device, so that
# another one runs nothing; the readout slice listed among those that read it.
def test_another_digitizer_runs_the_digitizer_and_what_follows_it_alone(
    experiment: dict[str, Any], signal_config
) -> None:
    execute(experiment["workflow"], _kwargs())
    experiment["ran"].clear()

    signal_config(experiment["root"], "dev", **{"digitizer.device": "toy"})
    execute(experiment["workflow"], _kwargs())

    assert experiment["ran"] == ["digitizer", "trigger", "reconstruction"]
    files = json.loads((experiment["root"] / "runs" / "default" / "seed_1" / "run.json").read_text())["files"]
    # the file of the digitizer is read for the run; trigger.device is null and names none
    assert files["digitizer"]["bits"] == 14 and "trigger" not in files


# Deliberate change: the check dropped, so that a single-position chain runs coincidence silently.
def test_a_trigger_device_of_its_own_needs_at_least_two_signal_positions() -> None:
    unset = dict.fromkeys(("mode", "source", "slope", "level_V", "channels"))
    with pytest.raises(ValueError, match="trigger.device coincidence: a coincidence trigger device needs at least two"):
        chain._triggered({"device": "coincidence", **unset, "_files": {}})


# T5. Deliberate change: the check dropped, so that one of the two triggers is ignored.
def test_a_trigger_device_and_a_level_of_the_oscilloscope_are_one_too_many() -> None:
    written = {**dict.fromkeys(("mode", "source", "slope", "channels")), "level_V": -0.002}
    with pytest.raises(ValueError, match="trigger.device coincidence and trigger.level_V.*choose one"):
        chain._triggered({"device": "coincidence", **written, "_files": {}})


# T4. Deliberate change: trigger.level_V among the keys of the digitizer slice.
def test_another_trigger_level_runs_the_trigger_and_what_follows_it_alone(
    experiment: dict[str, Any], signal_config
) -> None:
    execute(experiment["workflow"], _kwargs())
    experiment["ran"].clear()

    signal_config(experiment["root"], "dev", **{"trigger.level_V": -0.005})
    execute(experiment["workflow"], _kwargs())

    assert experiment["ran"] == ["trigger", "reconstruction"]


def test_another_sheet_resistance_runs_the_readout_and_what_follows_it_alone(
    experiment: dict[str, Any], signal_config
) -> None:
    execute(experiment["workflow"], _kwargs())
    experiment["ran"].clear()

    signal_config(experiment["root"], "dev", **{"readout.sheet_resistance": 1.0e5})
    execute(experiment["workflow"], _kwargs())

    assert experiment["ran"] == ["readout", "digitizer", "trigger", "reconstruction"]


def test_a_scanned_bias_shares_upstream_deposits_and_branches_downstream_slices_with_independent_seeds(
    experiment: dict[str, Any], signal_config
) -> None:
    signal_config(experiment["root"], "dev", scan={"field.voltage": [100, 300]})
    execute(experiment["workflow"], _kwargs())

    for point in ("voltage_100", "voltage_300"):
        held_in = _held_in(experiment["root"], point)
        assert held_in["deposit"] == ""
        assert [held_in[name] for name in ("field", "current", "readout", "digitizer", "trigger", "reconstruction")] == [point] * 6
    assert [experiment["ran"].count(name) for name in ("deposit", "field", "current")] == [1, 2, 2]
    # downstream points branch and derive independent seeds; upstream deposit runs once
    drawn_deposit = [seed for name, _, seed in experiment["seeds"] if name == "deposit"]
    drawn_current = {point: seed for name, point, seed in experiment["seeds"] if name == "current"}
    assert len(drawn_deposit) == 1
    assert drawn_current["voltage_100"] != drawn_current["voltage_300"]
    record_100 = json.loads((experiment["root"] / "runs" / "voltage_100" / "seed_1" / "run.json").read_text())
    assert "same_seeds" not in record_100 and "measured" not in record_100
    assert record_100["job_seeds"]["0"]["deposit"] == drawn_deposit[0] == nodes.slice_seed(1, 0, "deposit", {})
    assert record_100["job_seeds"]["0"]["current"] == drawn_current["voltage_100"] == nodes.slice_seed(
        1, 0, "current", {"field.voltage": 100}
    )

    execute(experiment["workflow"], _kwargs(seed=2))
    assert experiment["ran"].count("deposit") == 2
    assert len({seed for name, _, seed in experiment["seeds"] if name == "deposit"}) == 2


def test_another_bias_runs_the_field_and_what_follows_it_but_not_the_deposits(
    experiment: dict[str, Any], signal_config
) -> None:
    execute(experiment["workflow"], _kwargs())
    experiment["ran"].clear()

    signal_config(experiment["root"], "dev", **{"field.voltage": 100.0})
    execute(experiment["workflow"], _kwargs())

    assert experiment["ran"] == ["field", "current", "readout", "digitizer", "trigger", "reconstruction"]


def test_a_field_not_ready_is_started_once_for_the_points_that_share_it_and_their_jobs_wait(
    experiment: dict[str, Any], monkeypatch: pytest.MonkeyPatch, signal_config
) -> None:
    submitted: list[list[str]] = []
    monkeypatch.setattr(
        jobs,
        "run_indexed_jobs",
        lambda prefix, tail, count, **kwargs: submitted.append(list(tail)),
    )
    experiment["state"]["ready"] = False
    signal_config(
        experiment["root"],
        "dev",
        scan={
            "field.voltage": [100, 300],
            "readout.amplifier": ["Termination50", "SantaCruz+Gali52+Termination50"],
        },
    )

    with pytest.raises(SystemExit, match="wait for field, shared with other experiments"):
        execute(experiment["workflow"], _kwargs(batch=True, jobs=1))

    assert sorted(experiment["started"]) == [100.0, 300.0]
    # Upstream deposit does not read field, so only the root deposit slice is submitted;
    # every downstream point waits for field and is never submitted.
    assert len(submitted) == 1 and "--job-slices" in submitted[0]
    assert submitted[0][submitted[0].index("--job-slices") + 1] == "deposit"
    assert experiment["ran"] == []


def _solved_field(project: Path, device: dict[str, Any], solved: dict[str, list[float]] | None = None) -> Path:
    """The node of a field of `device` solved at 200 V, as `raser field` records it,
    in the nodes of the field of the project."""
    read = {
        "attributes": {
            "mobility_model": "Selberherr",
            "bandgap_narrowing": None,
            "srh_lifetime": noted(SRH_LIFETIME["Si"]),
        },
        "keys": {
            "doping": {"Acceptors": device["doping"]["Acceptors"]},
            "field": ["absent"],
            **({"defect": noted(device["defect"])} if "defect" in device else {}),
        },
        "files": {},
    }
    inputs = {"settings": field._settings({"mode": "full"}, device), "read": read}
    folder = project / "field" / "nodes" / nodes.node_of(inputs)
    part = nodes.start(folder, "field", inputs, {"code": "abc"})
    record = nodes.read(part)
    listed = solved if solved is not None else {"potential": [0.0, 200.0], "weighting": [200.0]}
    (part / "node.json").write_text(json.dumps({**record, "solved": listed}))
    for bias in listed.get("weighting", []):  # of its one read-out electrode
        (part / "weightingfield" / "top").mkdir(parents=True, exist_ok=True)
        field_pickle_path(part / "weightingfield" / "top", "Potential", bias).touch()
        field_pickle_path(
            part / "weightingfield" / "top", "Capacitance", bias
        ).with_suffix(".json").touch()
    return nodes.finish(part)


def test_the_field_is_ready_only_as_raser_field_would_leave_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path))
    device = device_json("HPK-Si-PiN")
    device["bias"]["voltage"] = 200.0
    folder = _solved_field(tmp_path, device)
    options = {"voltage": 200.0, "irradiation_flux": None, "mode": "full"}

    assert field.ready(options, {"device": device}) == folder

    doped = json.loads(json.dumps(device))
    doped["doping"]["Acceptors"] = "1e13"
    assert field.ready(options, {"device": doped}) is None  # another device
    settled = {**device, "field": {"solver": {"saved_voltage_interval": 50}}}
    assert field.ready(options, {"device": settled}) is None  # other "field" settings
    lower = json.loads(json.dumps(device))
    lower["bias"]["voltage"] = 100.0
    assert field.ready(options, {"device": lower}) is None  # not solved at this bias
    irradiated = {
        **device,
        "defect": {"irradiation_model": "Perugia", "irradiation_flux": 0.0},
    }
    # A previous solve did not record the defect block, even at zero fluence.
    assert field.ready(options, {"device": irradiated}) is None
    matching = _solved_field(tmp_path, irradiated)
    assert field.ready(options, {"device": irradiated}) == matching
    assert field.ready({**options, "irradiation_flux": 1e14}, {"device": irradiated}) is None  # another flux


def test_the_current_slice_finds_the_field_of_its_mode_beside_the_mode_of_the_trigger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path))
    device = device_json("HPK-Si-PiN")
    device["bias"]["voltage"] = 200.0
    folder = _solved_field(tmp_path, device)
    options = {**dict.fromkeys(chain.KEYS), "field.mode": "full", "trigger.mode": "edge"}
    seen = workflow.flat(WORKFLOW, options, "current")

    assert seen["mode"] == "edge"
    assert field.folder_of({**seen, "_files": {"device": device}}) == folder


def test_of_the_fields_at_a_flux_the_one_of_this_device_is_taken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path))
    device = device_json("HPK-Si-PiN")
    device["bias"]["voltage"] = 200.0
    doped = json.loads(json.dumps(device))
    doped["doping"]["Acceptors"] = "1e13"
    plain = _solved_field(tmp_path, device)
    other = _solved_field(tmp_path, doped)
    options = {"voltage": 200.0, "irradiation_flux": None, "mode": "full"}

    assert plain != other
    assert field.ready(options, {"device": device}) == plain
    assert field.ready(options, {"device": doped}) == other


def test_the_stamp_of_a_field_is_its_node_which_one_more_bias_leaves_and_another_solve_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path))
    device = device_json("HPK-Si-PiN")
    device["bias"]["voltage"] = 200.0
    folder = _solved_field(tmp_path, device)
    options = {"voltage": 200.0, "irradiation_flux": None, "mode": "full"}
    first = field.stamp(options, {"device": device})
    assert first == folder.name

    record = nodes.read(folder)
    record["solved"]["potential"].append(300.0)  # another experiment's bias
    (folder / "node.json").write_text(json.dumps(record))
    assert field.stamp(options, {"device": device}) == first

    doped = json.loads(json.dumps(device))
    doped["doping"]["Acceptors"] = "1e13"  # solved again, for another device
    other = _solved_field(tmp_path, doped)
    assert field.stamp(options, {"device": doped}) not in (first, None)
    assert field.stamp(options, {"device": doped}) == other.name
    irradiated = {
        **device,
        "defect": {"irradiation_model": "Perugia", "irradiation_flux": 0.0},
    }
    assert field.stamp({**options, "irradiation_flux": 1e14}, {"device": irradiated}) is None


def test_a_change_of_the_device_that_the_field_does_not_read_takes_the_field_there_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path))
    device = device_json("HPK-Si-PiN")
    device["bias"]["voltage"] = 200.0
    folder = _solved_field(tmp_path, device)

    longer = {**device, "l_y": 2 * device["l_y"]}  # not read by this field
    assert field.ready({"voltage": 200.0, "irradiation_flux": None, "mode": "full", "device.l_y": longer["l_y"]}, {"device": longer}) == folder


def test_a_node_that_has_the_field_at_a_bias_but_not_its_weighting_field_is_not_ready(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path))
    device = device_json("HPK-Si-PiN")
    device["bias"]["voltage"] = 200.0
    _solved_field(tmp_path, device, {"potential": [0.0, 200.0], "weighting": [100.0]})

    assert field.ready({"voltage": 200.0, "irradiation_flux": None, "mode": "full"}, {"device": device}) is None


def test_the_field_is_solved_for_the_device_as_the_point_changed_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    asked: list[dict[str, Any]] = []

    def execute(flow, kwargs, register) -> None:
        asked.append({"kwargs": kwargs, "register": register})

    monkeypatch.setattr(field, "execute", execute)
    device = device_json("HPK-Si-PiN")
    device["bias"]["voltage"] = 300.0
    device["temperature"] = 280.0
    options = {
        "voltage": 300.0,
        "irradiation_flux": None,
        "mode": "full",
        "device.temperature": 280.0,
        "device.bias.voltage": 300.0,
    }

    field.start({"batch": False, "mem": 1}, options, {"device": device})
    out = capsys.readouterr().out

    assert len(asked) == 1
    call = asked[0]
    assert call["register"] is False
    assert call["kwargs"]["bias"] == 300.0
    assert call["kwargs"]["field.voltage"] == 300.0
    assert call["kwargs"]["field.mode"] == "full"
    assert call["kwargs"]["jobs"] == 1
    # The device as the point changed it is handed whole, at the flux of the device.
    assert call["kwargs"]["overlay"] == {
        "set": {"field.irradiation_flux": None},
        "files": {"device": device},
    }
    assert call["kwargs"]["_argv"] == [
        "field",
        device["det_name"],
        "-bias",
        "300.0",
        "--mode",
        "full",
    ]
    assert "(" not in out

    # Another irradiation flux than the device's is handed as a value.
    asked.clear()
    irradiated = {
        **device,
        "defect": {"irradiation_model": "Perugia", "irradiation_flux": 0.0},
    }
    field.start(
        {"batch": True, "mem": 2},
        {
            "voltage": 300.0,
            "irradiation_flux": 1e13,
            "mode": "full",
            "device.temperature": 280.0,
        },
        {"device": irradiated},
    )
    out = capsys.readouterr().out
    call = asked[0]
    assert call["kwargs"]["batch"] is True and call["kwargs"]["mem"] == 2
    assert call["kwargs"]["_argv"] is None
    assert call["kwargs"]["overlay"] == {
        "set": {"field.irradiation_flux": 1e13},
        "files": {"device": irradiated},
    }
    assert f"(field.irradiation_flux={1e13!r})" in out


def test_a_field_solved_first_for_a_point_is_the_one_that_point_takes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The point changed the doping of HPK-Si-PiN by expressions; the field's
    # own config.json sets another temperature and bandgap narrowing.
    from raser.cli.raser import main

    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(workflow, "_commit", lambda: "abc")
    own = json.loads((EXAMPLES / "HPK-Si-PiN" / "field" / "config.json").read_text())
    own["field"] = {
        **own["field"],
        "device": {"temperature": 280.0},
        "bandgap_narrowing": "Slotboom",
    }
    (tmp_path / "field").mkdir()
    (tmp_path / "field" / "config.json").write_text(json.dumps(own))
    device = device_json("HPK-Si-PiN")
    device["bias"]["voltage"] = 200.0
    acceptors = "4e12*(step((50e-4)-x)-step(1e-4-x)) + 1.0e18*(step((151e-4)-x)-step((50e-4)-x))"
    device["doping"]["Acceptors"] = acceptors
    options = {
        "voltage": 200.0,
        "irradiation_flux": None,
        "mode": "full",
        "device.doping.Acceptors": acceptors,
        "device.doping.Donors": device["doping"]["Donors"],
    }
    files = {"device": device}

    def read_of(kwargs: dict[str, Any]) -> dict[str, Any]:
        solved = kwargs["_files"]["device"]
        return {
            "read": {
                "attributes": {
                    "mobility_model": "Selberherr",
                    "bandgap_narrowing": None,
                    "srh_lifetime": noted(SRH_LIFETIME["Si"]),
                },
                "keys": {
                    "doping": {"Acceptors": solved["doping"]["Acceptors"]},
                    "field": ["absent"],
                },
                "files": {},
            }
        }

    def parts(kwargs: dict[str, Any]) -> None:
        # the least of a solve that leaves the field ready at 200 V
        part = Path(kwargs["_run_path"])
        record = json.loads((part / "node.json").read_text())
        (part / "node.json").write_text(
            json.dumps(
                {**record, "solved": {"potential": [0.0, 200.0], "weighting": [200.0]}}
            )
        )
        (part / "weightingfield" / "top").mkdir(parents=True)
        field_pickle_path(part / "weightingfield" / "top", "Potential", 200.0).touch()
        field_pickle_path(
            part / "weightingfield" / "top", "Capacitance", 200.0
        ).with_suffix(".json").touch()

    def run_here(prefix, tail, count, **kwargs) -> None:
        # the job the command would start, in this process
        assert main([*prefix, *tail]) == 0

    monkeypatch.setattr(field, "_read_of", read_of)
    monkeypatch.setattr(field, "_parts", parts)
    monkeypatch.setattr(jobs, "run_indexed_jobs", run_here)
    assert field.ready(options, files) is None

    field.start({"batch": False, "mem": 1}, options, files)

    folder = field.ready(options, files)
    assert folder is not None
    # The run of the field is in a folder of its own, of the device of the point.
    (run,) = (tmp_path / "field" / "runs").glob("shared_*/run.json")
    record = json.loads(run.read_text())
    assert record["files"]["device"] == device
    assert record["files"]["device"]["temperature"] == 300.0
    assert (
        field.signal_device(
            field._effective_device(
                workflow.flat(field.WORKFLOW, record["options"], "field"), device
            )
        ).bandgap_narrowing
        is None
    )
    assert (
        field.ready(
            workflow.flat(field.WORKFLOW, record["options"], "field"), record["files"]
        )
        == folder
    )
    views = json.loads((tmp_path / "field" / "points.json").read_text())
    assert [view["node"] for view in views.values()] == [folder.name]
    assert json.loads((tmp_path / "field" / "config.json").read_text()) == own


def test_field_batch_run_without_slices_writes_no_command_or_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import argparse

    monkeypatch.setattr(workflow, "project_of", lambda name: tmp_path)
    monkeypatch.delenv("RASER_SUBMIT_QUEUE", raising=False)
    monkeypatch.setattr(workflow, "_commit", lambda: "abc")
    monkeypatch.setattr(jobs, "run_indexed_jobs", lambda *a, **k: None)
    device = device_json("HPK-Si-PiN")
    monkeypatch.setattr(workflow, "device_json", lambda name: device)
    monkeypatch.setattr(field, "_read_of", lambda kwargs: {"read": {}})
    monkeypatch.setattr(field, "_parts", lambda kwargs: None)
    (tmp_path / "field").mkdir()
    shutil.copyfile(
        EXAMPLES / "HPK-Si-PiN" / "field" / "config.json",
        tmp_path / "field" / "config.json",
    )
    monkeypatch.chdir(tmp_path / "field")
    # the project the command (or the experiment of the shared field) chose
    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path))
    parser = argparse.ArgumentParser(prog="raser")
    field.register(parser.add_subparsers(dest="_command"))
    field_kwargs = field._direct_settings(
        vars(
            parser.parse_args(
                ["field", "HPK-Si-PiN", "-bias", "200.0", "--mode", "full"]
            )
        )
    )
    field_kwargs.update(
        batch=True,
        mem=1,
        jobs=1,
        _argv=None,
        _entry_command_prefix=("field",),
        overlay={
            "scan": {},
            "set": {"field.irradiation_flux": None},
            "files": {"device": {**device, "temperature": 280.0}},
        },
    )

    execute(field.WORKFLOW, field_kwargs, register=False)

    (run,) = (tmp_path / "field" / "runs").glob("shared_*/run.json")
    record = json.loads(run.read_text())
    assert "command" not in record and "cwd" not in record


def test_a_shared_slice_made_here_that_is_still_not_ready_stops_the_command(
    experiment: dict[str, Any],
) -> None:
    experiment["state"]["ready"] = False

    with pytest.raises(RuntimeError, match="still not ready"):
        execute(experiment["workflow"], _kwargs())


def test_a_field_that_another_command_is_solving_makes_the_points_wait(
    experiment: dict[str, Any],
) -> None:
    experiment["state"]["ready"] = False

    def solving_elsewhere(kwargs, options, files):
        raise workflow.Running("work/dev/field is run by another process now")

    pieces = tuple(
        replace(piece, shared=Shared(ready=piece.shared.ready, start=solving_elsewhere)) if piece.shared else piece
        for piece in experiment["workflow"].slices
    )

    with pytest.raises(SystemExit, match="wait for field, shared with other experiments"):
        execute(replace(experiment["workflow"], slices=pieces), _kwargs())
    assert experiment["ran"] == []


@pytest.mark.parametrize("command", ["typed", "started again", "queued for the host", "field alone"])
def test_a_point_whose_field_cannot_be_made_fails_with_the_reason_and_the_others_run(
    experiment: dict[str, Any],
    signal_config,
    command: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The field of 300 V stops on the way, that of 100 V is solved. A command
    that a job started again does not fail for it: it would be started again.
    Nor does one whose jobs the host submits: it would submit none."""
    signal_config(experiment["root"], "dev", scan={"field.voltage": [300, 100]})
    solved: list[float] = []
    (node,) = (experiment["root"].parents[1] / "fields" / "field" / "nodes").iterdir()
    shared = Shared(
        ready=lambda options, files: node if options["voltage"] in solved and options["voltage"] == 100 else None,
        start=lambda kwargs, options, files: solved.append(options["voltage"]),
        refused=lambda options, files: "it stopped at 48 V" if 300 in solved and options["voltage"] == 300 else None,
    )
    toy = replace(
        experiment["workflow"],
        slices=tuple(replace(piece, shared=shared) if piece.shared else piece for piece in experiment["workflow"].slices),
    )

    if command == "field alone":
        with pytest.raises(SystemExit, match="^it stopped at 48 V$"):
            workflow.make_shared(toy, _kwargs(), experiment["root"])
        assert sorted(solved) == [100, 300]
        capsys.readouterr()
        workflow.make_shared(toy, _kwargs(dry_run=True), experiment["root"])
        assert "field ready for" in (said := capsys.readouterr().out) and "field it stopped at 48 V for" in said
        return
    with pytest.raises(SystemExit, match="1 of 3 points failed:\n.*voltage_300.*: it stopped at 48 V"):
        execute(toy, _kwargs())
    assert sorted(solved) == [100, 300]
    assert experiment["ran"].count("deposit") == experiment["ran"].count("current") == 1
    if command == "queued for the host":
        monkeypatch.setenv("RASER_SUBMIT_QUEUE", "queue")
        monkeypatch.setattr(jobs, "run_indexed_jobs", lambda *args, **options: None)
        workflow.make_shared(toy, _kwargs(batch=True), experiment["root"])
        execute(toy, _kwargs(batch=True))
        with pytest.raises(SystemExit, match="1 of 3 points failed"):  # no job is queued
            execute(toy, _kwargs())
    if command == "started again":
        generation = json.loads((experiment["root"] / "runs" / "voltage_100" / "seed_1" / "run.json").read_text())["generation"]
        capsys.readouterr()
        execute(toy, _kwargs(seed=None, seed_folder="seed_1", generation=generation))
        assert "field: it stopped at 48 V" in capsys.readouterr().out
        assert sorted(solved) == [100, 300]  # nothing is solved again


def test_a_field_started_for_an_experiment_hands_its_job_the_command_that_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    handed: list[Any] = []
    monkeypatch.setattr(field, "execute", lambda flow, kwargs, register: handed.append(kwargs["_waiting"]))
    device = device_json("HPK-Si-PiN")
    waiting = {"command": ["-b", "signal", "HPK-Si-PiN"], "cwd": "/work", "seed_folder": "seed_1"}

    field.start(
        {"batch": True, "mem": 1, "_waiting": waiting},
        {"voltage": None, "irradiation_flux": None, "mode": "full"},
        {"device": device},
    )

    assert handed == [waiting]


def test_the_settings_of_a_field_command_are_its_linear_solver_its_tcad_file_and_whether_that_is_flipped(
    tmp_path: Path,
) -> None:
    tdr = tmp_path / "device.tdr"
    tdr.write_bytes(b"one solution")
    plain = field.WORKFLOW.settings({"umf": False, "input": None, "flip": True})
    umf = field.WORKFLOW.settings({"umf": True, "input": None})
    first = field.WORKFLOW.settings({"umf": False, "input": str(tdr)})
    flipped = field.WORKFLOW.settings({"umf": False, "input": str(tdr), "flip": True})
    tdr.write_bytes(b"another one!")  # the same name and size
    second = field.WORKFLOW.settings({"umf": False, "input": str(tdr)})

    assert len({json.dumps(settings) for settings in (plain, umf, first, flipped, second)}) == 5
    assert plain == {"umf": False, "imported": None}  # -flip turns over a TCAD file only


def test_jobs_drifted_in_another_solve_of_the_field_are_not_among_the_jobs_of_the_point(
    experiment: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(workflow.WORKFLOWS, "signal", experiment["workflow"])
    execute(experiment["workflow"], _kwargs())
    experiment["state"]["stamp"] = "second solve"
    execute(experiment["workflow"], _kwargs(seed=2))
    assert [len(jobs) for _, _, jobs, _ in workflow.jobs_of_points(experiment["root"])] == [1]

    execute(experiment["workflow"], _kwargs(seed=3))
    ((_, _, jobs, others),) = workflow.jobs_of_points(experiment["root"])
    assert workflow.batches(jobs) == "seed 2: 1 job, seed 3: 1 job"
    assert workflow.set_apart(others) == ["1 job measured something else and is not counted: other files or another field"]



@pytest.mark.parametrize("host", [True, False], ids=["queue of the host", "scheduler"])
def test_two_fields_an_experiment_solves_first_are_run_in_folders_of_their_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], host: bool
) -> None:
    # The template hemt with two drain biases: two fields, neither solved yet,
    # at the same bias and flux of its device.
    from raser.cli.raser import main

    app, work = tmp_path / "hemt", tmp_path / "work"
    app.mkdir()
    config = json.loads((EXAMPLES / "hemt" / "config.json").read_text())
    config["field"]["drain_bias"] = [0.05, 0.10]
    (app / "config.json").write_text(json.dumps(config))
    monkeypatch.chdir(app)
    work.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(work)
    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)
    monkeypatch.setattr(workflow, "_commit", lambda: "abc")
    if host:
        # A job queued for the host has no name when the command ends.
        monkeypatch.setenv("RASER_SUBMIT_QUEUE", "1")
    else:
        monkeypatch.delenv("RASER_SUBMIT_QUEUE", raising=False)
    monkeypatch.setattr(
        workflow.scheduler,
        "alive_jobs",
        lambda: workflow.scheduler.LiveJobs(clusters=frozenset({"1", "2"}), procs=frozenset()),
    )
    sent: list[list[str]] = []

    def submit(prefix, tail, count, *, indices, submitted, **kwargs) -> None:
        for index in indices:
            sent.append([*prefix, *tail, "--job-index", str(index)])
            submitted(index, None if host else str(len(sent)))

    monkeypatch.setattr(jobs, "run_indexed_jobs", submit)

    # Red before the fix: one folder field/ for both, its run.json that of
    # the second; or, with the scheduler, the second refused as queued there.
    assert main(["-b", "field", str(app)]) == 0

    folders = [Path(words[words.index("--job-dir") + 1]) for words in sent]
    assert len(set(folders)) == 2
    field_root = work / config["device"] / "field"
    assert {folder.parent for folder in folders} == {field_root / "runs"}
    own = [
        workflow.flat(field.WORKFLOW, json.loads((folder / "run.json").read_text())["options"], "field")["own"]
        for folder in folders
    ]
    assert sorted(given["drain_bias"] for given in own) == [0.05, 0.10]

    # Each job, when it starts, solves the drain bias of its own run.json.
    solved: list[float] = []

    def parts(kwargs: dict[str, Any]) -> None:
        part = Path(kwargs["_run_path"])
        solved.append(kwargs["own"]["drain_bias"])
        record = json.loads((part / "node.json").read_text())
        (part / "node.json").write_text(json.dumps({**record, "solved": {"potential": [float(kwargs["bias"])]}}))

    read = {"attributes": {"mobility_model": "HEMT", "bandgap_narrowing": None}, "keys": {"field": ["absent"]}, "files": {}}
    monkeypatch.setattr(field, "_read_of", lambda kwargs: {"read": read})
    monkeypatch.setattr(field, "changed", lambda read, my_d: [])
    monkeypatch.setattr(field, "_parts", parts)
    for words in sent:
        assert main(words) == 0
    assert sorted(solved) == [0.05, 0.10]

    capsys.readouterr()
    assert main(["field", str(app), "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert out.count("field ready") == 2 and "to be made" not in out
    assert len(list((field_root / "nodes").glob("*/node.json"))) == 2


def test_folder_of_refuses_empty_or_mismatched_recorded_field_stamp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When the chain passes a recorded upstream field stamp via _of, folder_of
    must reject an empty stamp or a ready node whose ID differs."""
    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path))
    device = device_json("HPK-Si-PiN")
    device["bias"]["voltage"] = 200.0
    ready_dir = _solved_field(tmp_path, device)
    options = {"field.mode": "full", "mode": "edge", "_files": {"device": device}}

    empty = chain._of({**options, "_shared_nodes": {"field": None}}, None)
    with pytest.raises(FileNotFoundError, match="no field of HPK-Si-PiN was recorded"):
        field.folder_of(empty)

    mismatched = chain._of({**options, "_shared_nodes": {"field": "deadbeef0000"}}, None)
    with pytest.raises(FileNotFoundError, match="does not match the ready field"):
        field.folder_of(mismatched)

    matched = chain._of({**options, "_shared_nodes": {"field": ready_dir.name}}, None)
    assert field.folder_of(matched) == ready_dir

    from raser_bench import tct
    from raser_bench.tct import laser as tct_laser

    seen: list[dict] = []
    monkeypatch.setattr(tct_laser, "currents", lambda kw: seen.append(kw))
    tct._currents({**options, "_shared_nodes": {"field": ready_dir.name}})
    assert seen and seen[0].get("_field_node") == ready_dir.name

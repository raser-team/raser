from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from raser.cli.raser import build_parser
from raser.core.deposit.simulate_deposits import layout_of
from raser.core.device.build_device import device_json
from raser.lifecycle.workflow import WORKFLOWS, _points, flat, job_nodes, read_config
from raser.stages import chain
from raser.stages import deposit as stage
from raser.supports.paths import project_root_context
from raser_bench.signal import WORKFLOW
from raser_bench.timeres import WORKFLOW as TIMERES_WORKFLOW


class _Detector:
    def __init__(self, name: str, device: dict[str, Any]) -> None:
        self.name, self.device = name, device


def test_slots_are_built_from_the_device_table_in_its_order(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stage.bdv, "Detector", _Detector)
    files = {
        "dut": {"device": {"det_name": "PiN"}},
        "ref": {"device": {"det_name": "LGAD"}},
    }
    built = stage.detectors({"_files": files}, ("ref", "dut"))
    assert list(built) == ["ref", "dut"]
    assert [d.name for d in built.values()] == ["LGAD", "PiN"]


def test_a_single_device_keeps_its_one_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stage.bdv, "Detector", _Detector)
    built = stage.detectors({"det_name": "PiN", "_files": {"device": {"det_name": "PiN"}}})
    assert list(built) == ["Device"]


def test_saved_metal_layers_rebuild_the_slot_and_change_its_deposit_asset() -> None:
    workflow = replace(WORKFLOW, slices=chain.expand()[:1])
    raw = device_json("Su2020-Diamond")
    files = {"device": raw}
    record = {"seed": 7, "slices": {"deposit": {"files": files, "options": {}, "axes": {}}}}
    saved = json.loads(json.dumps(record))
    _, old_node = job_nodes(workflow, saved, 0)["deposit"]
    raw["metal_layers"]["back"][0]["size"][2] = 0.30
    _, new_node = job_nodes(workflow, record, 0)["deposit"]

    saved_files = saved["slices"]["deposit"]["files"]
    archived = stage.detectors({"_files": saved_files, "det_name": "Su2020-Diamond"})
    changed = stage.detectors({"_files": files, "det_name": "Su2020-Diamond"})
    assert layout_of(archived, None).slot("Device").thickness == pytest.approx(300.30)
    assert layout_of(changed, None).slot("Device").thickness == pytest.approx(300.45)
    assert old_node != new_node


def test_the_deposit_slice_of_several_devices_carries_their_names_in_table_order() -> None:
    table = {"ref": ("LGAD", ["ref"]), "dut": (None, ["dut"])}
    run = chain.expand(table)[0].run
    assert run.keywords["slots"] == ("ref", "dut")


def test_the_field_of_a_device_of_several_is_found_in_its_own_project(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    import os

    monkeypatch.setenv("RASER_WORK_PATH", str(tmp_path))
    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path / "PiN"))
    seen: list[str] = []

    def ready(options: dict[str, Any], files: dict[str, Any]) -> str:
        seen.append(os.environ["RASER_PROJECT_PATH"])
        return "folder"

    monkeypatch.setattr(chain.field, "ready", ready)
    kwargs = {"det_name": "PiN", "_files": {"ref": {"device": {"det_name": "LGAD"}}}}
    assert chain._field(kwargs, device="ref", name="LGAD") == {"field": "folder"}
    assert seen == [str(tmp_path / "LGAD")]


def test_only_the_field_lookup_of_a_device_of_several_leaves_the_project_of_the_experiment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    import os

    from raser.stages import current
    from raser.stages import files

    monkeypatch.setenv("RASER_WORK_PATH", str(tmp_path))
    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path / "PiN"))
    seen: dict[str, str] = {}

    def folder_of(kwargs: dict[str, Any]) -> str:
        seen["field"] = os.environ["RASER_PROJECT_PATH"]
        return "folder"

    def devsim_field(*args: Any, **kwargs: Any) -> str:
        seen["drift"] = os.environ["RASER_PROJECT_PATH"]
        return kwargs["field_directory"]

    monkeypatch.setattr(current, "folder_of", folder_of)
    monkeypatch.setattr(current.devfield, "DevsimField", devsim_field)
    kwargs = chain._of({"det_name": "PiN", "_files": {"ref": {"device": {"det_name": "LGAD"}}}}, "ref", "LGAD")

    class Device:
        irradiation_flux, voltage, device, bound, p_x, p_y = 0, -200, "LGAD", None, 0, 0
        x_ele_num, y_ele_num = 1, 1
        read_out_contact: list[dict[str, Any]] = []
        device_dict: dict[str, Any] = {}

    assert current.solved(Device(), kwargs) == "folder"
    assert seen == {"field": str(tmp_path / "LGAD"), "drift": str(tmp_path / "PiN")}
    with files.field_project({"det_name": "PiN"}):
        assert os.environ["RASER_PROJECT_PATH"] == str(tmp_path / "PiN")


def _recorded(monkeypatch: pytest.MonkeyPatch, kwargs: dict[str, Any], slots: tuple[str, ...]) -> tuple[tuple[Any, ...], dict[str, Any]]:
    """The arguments the deposits stage hands to write_simulated_deposits."""
    seen: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    monkeypatch.setattr(stage, "detectors", lambda kwargs, slots=None: dict.fromkeys(slots or ()))
    monkeypatch.setattr(stage, "output", lambda kwargs, name: "deposit.h5")

    def record(*args: Any, **given: Any) -> int:
        seen.append((args, given))
        return 1

    monkeypatch.setattr(stage, "write_simulated_deposits", record)
    base = {
        "_files": {"source": {}},
        "seed": 1,
        "fano": False,
        "events_per_job": 5,
        "generated_limit": 10000000,
        "plots": 0,
    }
    stage.deposits({**base, **kwargs}, slots)
    return seen[0]


# Deliberate change: `stages.deposit.deposits` hardcoding `"any"` and `None`
# instead of forwarding `kwargs["require"]` and `kwargs.get("coincidence_window_ns")`.
def test_the_logic_and_the_time_window_reach_the_recording(monkeypatch: pytest.MonkeyPatch) -> None:
    args, kwargs = _recorded(
        monkeypatch, {"require": "ref AND dut", "coincidence_window_ns": 2.5}, ("ref", "dut")
    )
    assert args[6:9] == (
        {"ref": (None, None), "dut": (None, None)},
        "ref AND dut",
        2.5,
    )
    assert kwargs["generated_limit"] == 10000000
    assert kwargs["picture"] is None and kwargs["drawn"] == 0


# Deliberate change: `stages.deposit._windows` ignoring `deposit.<slot>.edep_min`
# and `deposit.<slot>.edep_max` and using only `kwargs.get(bound)` for every slot.
def test_the_energy_window_of_a_slot_replaces_only_its_own_side(monkeypatch: pytest.MonkeyPatch) -> None:
    kwargs = {"require": "any", "edep_min": 0.01, "edep_max": 0.5, "dut.edep_min": 0.03, "ref.edep_max": 0.2}
    args, _ = _recorded(monkeypatch, kwargs, ("ref", "dut"))
    windows = args[6]
    assert windows == {"ref": (0.01, 0.2), "dut": (0.03, 0.5)}


def test_explicit_null_on_a_slot_clears_only_that_energy_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    kwargs = {
        "require": "any",
        "edep_min": 0.01,
        "edep_max": 0.5,
        "dut.edep_min": None,
        "ref.edep_max": None,
    }
    args, _ = _recorded(monkeypatch, kwargs, ("ref", "dut"))
    windows = args[6]
    assert windows == {"ref": (0.01, None), "dut": (None, 0.5)}


def test_config_reading_keeps_omitted_slot_bounds_inherited_and_explicit_null_cleared(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    config = {
        "workflow": "timeres",
        "device": "HPK-Si-PiN",
        "field": {
            "ref.voltage": -100,
            "ref.irradiation_flux": 0,
            "dut.voltage": -100,
            "dut.irradiation_flux": 0,
            "mode": "full",
        },
        "deposit": {
            "g4setup": "time_resolution",
            "events_per_job": 10,
            "generated_per_job": None,
            "generated_limit": 1000,
            "edep_min": 0.01,
            "edep_max": 0.5,
            "require": "any",
            "coincidence_window_ns": None,
            "fano": True,
            "plots": 0,
            "dut.edep_min": None,
            "ref.edep_max": None,
        },
        "current": {"plots": 0},
        "readout": {
            "amplifier": "SantaCruz+Gali52+Termination50",
            "sheet_resistance": None,
            "pre_window_ns": 15.0,
            "max_post_window_ns": 1000.0,
            "cable": None,
        },
        "digitizer": {
            "device": "MXR608A",
            "sampling_rate_GSps": 16,
            "full_scale_V": 0.04,
            "offset_V": -0.01,
            "plots": 0,
        },
        "trigger": {
            "device": None,
            "mode": "edge",
            "source": "CH1",
            "slope": "falling",
            "level_V": -0.002,
            "channels": None,
        },
        "reconstruction": {
            "threshold": 10.0,
            "amplitude_threshold": 10.0,
            "fractions": [0.5],
            "edge": None,
        },
        "analysis": {},
        "names": {},
    }
    (tmp_path / "config.json").write_text(json.dumps(config), encoding="utf-8")
    loaded = read_config(TIMERES_WORKFLOW, tmp_path)
    assert "deposit.ref.edep_min" not in loaded["set"]
    assert "deposit.dut.edep_max" not in loaded["set"]
    assert "deposit.dut.edep_min" in loaded["set"] and loaded["set"]["deposit.dut.edep_min"] is None
    assert "deposit.ref.edep_max" in loaded["set"] and loaded["set"]["deposit.ref.edep_max"] is None
    with project_root_context(tmp_path, component_apps=("raser_bench/timeres",)):
        _, points, order = _points(TIMERES_WORKFLOW, {"det_name": "HPK-Si-PiN"}, loaded, {})
    options = points[order[0]][0]
    deposit_kwargs = flat(TIMERES_WORKFLOW, options, "deposit")
    args, _ = _recorded(monkeypatch, deposit_kwargs, ("ref", "dut"))
    assert args[6] == {"ref": (0.01, None), "dut": (None, 0.5)}


@pytest.mark.parametrize(
    ("example_rel", "component_apps", "slots", "det_name"),
    [
        (
            "examples/HPK-Si-PiN/timeres/config.json",
            ("raser_bench/timeres",),
            ("ref", "dut"),
            "HPK-Si-PiN",
        ),
        (
            "examples/pimg/config.json",
            ("raser_app/pimg",),
            ("front1", "front2", "front3", "rear1", "rear2", "rear3", "calorimeter"),
            None,
        ),
        (
            "examples/telescope/TAICHU3/config.json",
            ("raser_bench/telescope",),
            ("ref1", "ref2", "ref3", "dut1", "dut2", "ref4", "ref5", "ref6"),
            "TAICHU3",
        ),
    ],
)
def test_shipped_multi_slot_examples_inherit_global_energy_bounds(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    example_rel: str,
    component_apps: tuple[str, ...],
    slots: tuple[str, ...],
    det_name: str | None,
) -> None:
    build_parser()
    repo_root = Path(__file__).resolve().parents[2]
    cfg = json.loads((repo_root / example_rel).read_text(encoding="utf-8"))
    workflow_ = WORKFLOWS[cfg["workflow"]]
    cfg["deposit"]["edep_min"] = 0.01
    cfg["deposit"]["edep_max"] = 0.5
    (tmp_path / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    loaded = read_config(workflow_, tmp_path)
    kwargs = {"det_name": det_name} if det_name is not None else {}
    with project_root_context(tmp_path, component_apps=component_apps):
        _, points, order = _points(workflow_, kwargs, loaded, {})
    deposit_kwargs = flat(workflow_, points[order[0]][0], "deposit")
    args, _ = _recorded(monkeypatch, deposit_kwargs, slots)
    assert args[6] == {slot: (0.01, 0.5) for slot in slots}

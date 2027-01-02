from __future__ import annotations

import json
import os
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from raser.cli.raser import build_parser
from raser.core.device.build_device import Detector
from raser.core.device.build_device import device_json
from raser.core.field import solver_section
from raser.core.field.reading import Reading
from raser.lifecycle import nodes
from raser.lifecycle import workflow
from raser.lifecycle.slices import Shared
from raser.lifecycle.workflow import execute
from raser.stages import chain
from raser.stages import field
from raser_bench.signal import WORKFLOW


def _part_of(path: str) -> str | None:
    """The node a writer's part <node>.<process>_<random>.part is of; None
    for a path that is no part."""
    if not path.endswith(".part"):
        return None
    return path.removesuffix(".part").rsplit(".", 1)[0]


def _device(acceptors: str | None = None) -> dict[str, Any]:
    device = device_json("HPK-Si-PiN")
    device["bias"]["voltage"] = 200.0
    if acceptors is not None:
        device["doping"]["Acceptors"] = acceptors
    return device


def _read(device: dict[str, Any]) -> dict[str, Any]:
    """What a solve of `device` reads from it: its dimension, its mobility
    model, its bandgap narrowing, its acceptors and its solver settings."""
    reading = Reading(Detector(device["det_name"], device))
    reading.dimension
    reading.mobility_model
    reading.bandgap_narrowing
    reading.srh_lifetime
    reading.device_dict["doping"]["Acceptors"]
    reading.device_dict.get("field", {}).get("solver")
    return reading.read


def _with_solver(device: dict[str, Any], interval: float) -> dict[str, Any]:
    return {**device, "field": {"solver": {"saved_voltage_interval": interval}}}


def _parsed(device: dict[str, Any], *words: str) -> dict[str, Any]:
    """The options a job of the field command receives for `device`."""
    argv = ["field", device["det_name"], *words]
    parsed = vars(build_parser().parse_args(argv))
    parsed["mode"] = parsed["mode"] or "full"
    return {**parsed, "_argv": argv, "_run_path": "/no such folder", "_files": {"device": device}}


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path))
    monkeypatch.setattr(workflow, "_commit", lambda: "abc")
    return tmp_path


@pytest.fixture
def solved(project: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, list[Any]]:
    """The biases read_of is called at (each call builds the device with devsim), and the folders the parts are solved in."""
    seen: dict[str, list[Any]] = {"reads": [], "parts": [], "had_node_json": []}

    def read_of(kwargs: dict[str, Any]) -> dict[str, Any]:
        seen["reads"].append(kwargs["bias"])
        return {"read": _read(kwargs["_files"]["device"])}

    def parts(kwargs: dict[str, Any]) -> None:
        seen["parts"].append(kwargs["_run_path"])
        seen["had_node_json"].append((Path(kwargs["_run_path"]) / "node.json").is_file())

    monkeypatch.setattr(field, "_read_of", read_of)
    monkeypatch.setattr(field, "_parts", parts)
    return seen


def _node(
    project: Path,
    device: dict[str, Any],
    *words: str,
    state: str = "done",
    solved: dict[str, list[float]] | None = None,
    read: dict[str, Any] | None = None,
) -> Path:
    """A node of the field of `device` as the command `words` leaves it."""
    inputs = {
        "settings": field._settings(_parsed(device, *words), device),
        "read": _read(device) if read is None else read,
    }
    folder = project / "field" / "nodes" / nodes.node_of(inputs)
    part = nodes.start(folder, "field", inputs, {"code": "abc"})
    record = nodes.read(part)
    (part / "node.json").write_text(json.dumps({**record, "solved": solved or {}}))
    if state == "done":
        return nodes.finish(part)
    os.replace(part, folder)  # a node that is still written: running
    return folder


def _settings(device: dict[str, Any], *words: str) -> dict[str, Any]:
    return field._settings(_parsed(device, *words), device)


# Deliberate change: find taking a node without comparing the recorded reading
# with the device (`if not changed(...)` left out).
def test_a_node_is_found_for_the_settings_when_what_it_read_from_the_device_is_still_there(
    project: Path,
) -> None:
    device = _device()
    folder = _node(project, device, "-bias", "200")

    assert field.find(_settings(device, "-bias", "200"), device) == folder
    assert field.find(_settings(_device("1e13"), "-bias", "200"), _device("1e13")) is None


# Deliberate change: find taking a node in any state (the `state != "done"` test left out).
def test_a_node_that_is_still_written_is_not_found(project: Path) -> None:
    device = _device()
    _node(project, device, "-bias", "200", state="running")

    assert field.find(_settings(device, "-bias", "200"), device) is None


# Deliberate change: find comparing only the voltage-free part of the settings
# (`inputs.settings` compared without the voltage).
def test_a_node_of_another_bias_is_not_found(project: Path) -> None:
    device = _device()
    _node(project, device, "-bias", "200")

    assert field.find(_settings(device, "-bias", "300"), device) is None


# Deliberate change: solve asking read_of again when the node is there
# (find skipped), or the node named without what was read.
def test_the_first_solve_builds_the_device_once_to_name_the_node_the_second_finds_the_node_by_its_reading(
    project: Path, solved: dict[str, list[Any]]
) -> None:
    """The first solve calls read_of once, which builds the device with devsim, and
    names the node by the settings and what the build read. The second solve does
    not call read_of: it still compares the reading kept in node.json with the
    device file (find), without devsim, and solves the parts in the node it found."""
    device = _device()
    parsed = _parsed(device, "-bias", "200")
    name = nodes.node_of({"settings": field._settings(parsed, device), "read": _read(device)})
    folder = project / "field" / "nodes" / name

    field.solve(parsed)

    assert solved["reads"] == [200.0]
    assert [_part_of(path) for path in solved["parts"]] == [str(folder)]
    assert solved["had_node_json"] == [True]
    assert nodes.read(folder)["state"] == "done"
    assert not list((project / "field" / "nodes").glob("*.part"))

    field.solve(parsed)

    assert solved["reads"] == [200.0]
    assert [_part_of(path) for path in solved["parts"]] == [str(folder), None]
    assert solved["parts"][1] == str(folder)


# Deliberate change: solve reusing an existing field node without calling
# nodes.code_differs to print the version mismatch notice.
def test_reusing_a_field_node_prints_a_notice_when_the_code_differs(
    project: Path,
    solved: dict[str, list[Any]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    device = _device()
    parsed = _parsed(device, "-bias", "200")
    folder = _node(project, device, "-bias", "200")

    field.solve(parsed)
    assert solved["parts"] == [str(folder)]
    assert "was written by" not in capsys.readouterr().out

    monkeypatch.setattr(workflow, "_commit", lambda: "new_commit")
    field.solve(parsed)
    out = capsys.readouterr().out
    assert f"note: field node {folder.name} was written by abc, the code is new_commit now" in out
    assert solved["reads"] == []
    assert solved["parts"] == [str(folder), str(folder)]
    assert nodes.read(folder)["code"] == "abc"

    tdr = project / "solved.tdr"
    tdr.write_bytes(b"a solution at 200 V")
    monkeypatch.setattr("raser.core.field.tcad.bias_of", lambda tdr, electrode, asked=None: 200.0)
    monkeypatch.setattr(workflow, "_commit", lambda: "abc")
    tdr_folder = _node(project, device, "-ext", str(tdr))
    (tdr_folder / "weightingfield" / "top").mkdir(parents=True)
    for name in ("Potential_200V.pkl", "Capacitance_200V.json"):
        (tdr_folder / "weightingfield" / "top" / name).touch()
    monkeypatch.setattr(workflow, "_commit", lambda: "newer_commit")
    field.solve(_parsed(device, "-ext", str(tdr)))
    tdr_out = capsys.readouterr().out
    assert f"note: field node {tdr_folder.name} was written by abc, the code is newer_commit now" in tdr_out
    assert f"{tdr_folder}: already solved" in tdr_out


def test_a_field_that_stopped_at_the_current_limit_is_not_solved_again_and_says_why(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The whole command ends with the reason; asking for the weighting field
    or the capacitance at a bias that was not reached is an error, and a
    point of the chain that needs the field there is told why it has none."""
    device = _device()
    folder = _node(project, device, "-bias", "200", solved={"potential": [0.0, 100.0]})
    record = nodes.read(folder)
    stop = {"voltage_V": 120.5, "current_A": 2e-4, "limit_A": 1e-4}
    (folder / "node.json").write_text(json.dumps({**record, "stopped": stop}))
    solved: list[str] = []
    monkeypatch.setattr(field, "_ramp_or_weighting", lambda kwargs, cv, wf: solved.append("wf" if wf else "iv"))
    monkeypatch.setattr(field, "_capacitance", lambda kwargs: solved.append("cv"))
    why = "stopped at 120.5 V, where the current 0.0002 A reaches field.solver.current_limit = 0.0001 A"

    field.solve(_parsed(device, "-bias", "200"))
    assert why in capsys.readouterr().out
    for word in ("-wf", "-cv", "-cv=150"):
        with pytest.raises(RuntimeError, match=why):
            field.solve(_parsed(device, "-bias", "200", word))
    assert solved == []

    field.solve(_parsed(device, "-bias", "200", "-cv=100"))  # saved on the way
    assert solved == ["cv"]

    point = {"mode": "full", "bias": 200.0}
    assert field.ready(point, {"device": device}) is None
    assert why in (field.SHARED.refused(point, {"device": device}) or "")


def test_a_ramp_that_stops_before_a_capacitance_asked_with_it_leaves_a_whole_node(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    device = _device()
    done: list[str] = []

    def ramp(kwargs, cv, wf):
        done.append("iv")
        record = Path(kwargs["_run_path"]) / "node.json"
        stop = {"voltage_V": 1.0, "current_A": 2e-4, "limit_A": 1e-4}
        record.write_text(json.dumps({**json.loads(record.read_text()), "solved": {"potential": [0.0]}, "stopped": stop}))

    monkeypatch.setattr(field, "_read_of", lambda kwargs: {"read": _read(device)})
    monkeypatch.setattr(field, "_ramp_or_weighting", ramp)
    monkeypatch.setattr(field, "_capacitance", lambda kwargs: done.append("cv"))

    for _ in range(2):  # the second command finds the node of the first
        with pytest.raises(RuntimeError, match="stopped at 1.0 V.*there is no field at 100.0 V"):
            field.solve(_parsed(device, "-bias", "200", "-iv", "-cv=100"))

    assert done == ["iv"]
    assert field.find(_settings(device, "-bias", "200"), device) is not None


# Deliberate change: view() reusing a ready shared field without calling
# nodes.code_differs (or printing once per point without deduplicating).
def test_make_shared_reusing_a_field_node_prints_the_code_differs_notice_once(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    signal_config,
) -> None:
    device = _device()
    folder = _node(
        project,
        device,
        "-bias",
        "200",
        solved={"potential": [0.0, 200.0], "weighting": [200.0]},
    )
    (folder / "weightingfield" / "top").mkdir(parents=True)
    for name in ("Potential_200V.pkl", "Capacitance_200V.json"):
        (folder / "weightingfield" / "top" / name).touch()

    root = project / "signal"
    signal_config(
        root,
        "HPK-Si-PiN",
        scan={"readout.amplifier": ["SantaCruz+Gali52+Termination50", "BroadBandCividec+Termination50"]},
    )
    monkeypatch.chdir(project)
    monkeypatch.setattr(
        field.SHARED,
        "start",
        lambda *args, **kwargs: pytest.fail("shared field should be reused, not started"),
    )

    workflow.make_shared(
        WORKFLOW,
        {"det_name": "HPK-Si-PiN", "dry_run": False, "batch": False, "mem": 1},
        root,
    )
    assert "was written by" not in capsys.readouterr().out

    monkeypatch.setattr(workflow, "_commit", lambda: "new_commit")
    workflow.make_shared(
        WORKFLOW,
        {"det_name": "HPK-Si-PiN", "dry_run": False, "batch": False, "mem": 1},
        root,
    )
    field.view({"voltage": 200.0, "irradiation_flux": None, "mode": "full"}, {"device": device})
    out = capsys.readouterr().out
    expected = f"note: field node {folder.name} was written by abc, the code is new_commit now"
    assert out.count(expected) == 1
    assert nodes.read(folder)["code"] == "abc"
    assert (project / "field" / "points" / "voltage_200").resolve() == folder.resolve()


# Deliberate change: find without the test of the name of the folder.
def test_a_node_that_is_finished_and_not_yet_named_is_not_found(project: Path) -> None:
    device = _device()
    folder = _node(project, device, "-bias", "200")
    os.replace(folder, folder.with_name(folder.name + ".part"))  # as nodes.finish leaves it before it names it

    assert field.find(_settings(device, "-bias", "200"), device) is None


# Deliberate change: find without the rule for the nodes that did not note
# the solver settings (the `"field" not in read["keys"]` test left out), or
# with it only for a device that gives solver settings; the reading without
# the solver settings is test_field_read_of's.
def test_a_node_is_the_field_of_the_solver_settings_it_was_solved_with(project: Path) -> None:
    device = _device()
    coarse, finer = _with_solver(device, 50.0), _with_solver(device, 25.0)
    folder = _node(project, coarse, "-bias", "200")

    assert field.find(_settings(coarse, "-bias", "200"), coarse) == folder
    assert field.find(_settings(finer, "-bias", "200"), finer) is None
    assert field.find(_settings(device, "-bias", "200"), device) is None

    # a node solved before the solver settings were noted does not say which it was solved with
    before = _read(device)
    del before["keys"]["field"]
    _node(project, device, "-bias", "200", read=before)
    assert field.find(_settings(device, "-bias", "200"), device) is None
    plain = _node(project, device, "-bias", "200")
    assert field.find(_settings(device, "-bias", "200"), device) == plain


# Deliberate change: find without the rule for the DEVSIM nodes that did not
# note the mobility model (the `"mobility_model" not in read["attributes"]`
# test left out), or with it for TCAD imports too.
def test_a_devsim_node_is_the_field_of_the_mobility_model_it_was_solved_with(project: Path) -> None:
    selberherr = _device()
    reggiani = {**selberherr, "mobility_model": "Reggiani"}
    before = _read(selberherr)
    del before["attributes"]["mobility_model"]  # as a solve before the Material mobility left it

    # an old node is the field of neither model, the default one included
    _node(project, selberherr, "-bias", "200", read=before)
    assert field.find(_settings(selberherr, "-bias", "200"), selberherr) is None
    assert field.find(_settings(reggiani, "-bias", "200"), reggiani) is None

    # a node that noted the model is the field of that model alone
    noted = _node(project, selberherr, "-bias", "200")
    assert field.find(_settings(selberherr, "-bias", "200"), selberherr) == noted
    assert field.find(_settings(reggiani, "-bias", "200"), reggiani) is None

    # an imported field does not take the mobility of the device
    imported = {**_settings(selberherr, "-bias", "300"), "imported": "sha256:tdr", "flip": False}
    inputs = {"settings": imported, "read": before}
    part = nodes.start(project / "field" / "nodes" / nodes.node_of(inputs), "field", inputs, {"code": "abc"})
    tcad = nodes.finish(part)
    assert field.find(imported, selberherr) == tcad

    # a HEMT transport node is no exception: one that did not note them is not taken
    hemt = device_json("AlGaN_GaN_HEMT_TRANSPORT_V1")
    reading = Reading(Detector(hemt["det_name"], hemt))
    reading.device_dict.get("hemt_physics", {}).get("transport_model")
    reading.device_dict.get("field", {}).get("solver")
    _node(project, hemt, read=json.loads(json.dumps(reading.read)))
    assert field.find(_settings(hemt), hemt) is None
    reading.mobility_model, reading.bandgap_narrowing
    hemt_node = _node(project, hemt, read=reading.read)
    assert field.find(_settings(hemt), hemt) == hemt_node


# Deliberate change: find or outdated without the impact_generation rule, or
# the rule applied to a device without gain or in one dimension.
@pytest.mark.parametrize(
    ("name", "gain", "refused"),
    [("SCIPP-DJ-LGAD-3-strip", True, True), ("SCIPP-DJ-LGAD-3-strip", False, False), ("HPK-Si-LGAD", True, False)],
)
def test_a_field_whose_avalanche_was_summed_over_edges_is_solved_again(
    project: Path, name: str, gain: bool, refused: bool
) -> None:
    device = {**device_json(name), "enable_gain": gain}
    before = _read(device)
    options: dict[str, Any] = {"options": {"mode": "full", "irradiation_flux": None}, "files": {"device": device}}
    old = _node(project, device, read=before)
    assert field.find(_settings(device), device) == (None if refused else old)
    assert (field.outdated({**options, "read": before}, options) is not None) == refused

    reading = Reading(Detector(name, device))
    solver_section._resolve_impact_model(reading)
    assert ("impact_generation" in reading.read["attributes"]) == refused
    if refused:
        before["attributes"] |= reading.read["attributes"]
        assert field.find(_settings(device), device) is None  # the old node on disk is as it was
        new = _node(project, device, read=before)
        assert new != old
        assert field.find(_settings(device), device) == new
        assert field.outdated({**options, "read": before}, options) is None


# Deliberate change: find or outdated without the srh_lifetime rule, the rule
# applied to silicon carbide too, or a solve that does not note the lifetimes.
@pytest.mark.parametrize(
    ("name", "refused"), [("HPK-Si-PiN", True), ("NJU-PiN", False)]
)
def test_a_silicon_field_that_does_not_say_its_lifetimes_is_solved_again(
    project: Path, name: str, refused: bool
) -> None:
    device = device_json(name)
    before = _read(device)
    noted = before["attributes"].pop("srh_lifetime")
    options: dict[str, Any] = {
        "options": {"mode": "full", "irradiation_flux": None},
        "files": {"device": device},
    }
    old = _node(project, device, read=before)
    assert field.find(_settings(device), device) == (None if refused else old)
    assert (field.outdated({**options, "read": before}, options) is not None) == refused

    before["attributes"]["srh_lifetime"] = noted
    new = _node(project, device, read=before)
    assert new != old
    assert field.outdated({**options, "read": before}, options) is None
    if refused:
        assert field.find(_settings(device), device) == new


def test_lifetime_pairs_select_distinct_fields_even_with_the_same_sum(
    project: Path, solved: dict[str, list[Any]]
) -> None:
    pairs = [(0.001, 0.007), (0.007, 0.001)]
    for n, p in pairs * 2:
        device = {**_device(), "srh_lifetime": {"tau_n": n, "tau_p": p}}
        field.solve(_parsed(device, "-bias", "200"))
    assert solved["reads"] == [200.0, 200.0]
    root = project / "field"
    table = json.loads((root / "points.json").read_text())
    assert len({row["node"] for row in table.values()}) == 2
    for n, p in pairs:
        name = f"tau_n_{n}_tau_p_{p}_voltage_200"
        assert table[name]["values"]["srh_lifetime"] == {"tau_n": n, "tau_p": p}
        assert (root / "points" / name).samefile(root / "nodes" / table[name]["node"])
    assert field.find(_settings(_device()), _device()) is None


# Deliberate change: find without the `"bandgap_narrowing" not in read["attributes"]`
# check, or solve/find ignoring the field/config.json bandgap_narrowing override.
def test_a_devsim_node_is_the_field_of_the_bandgap_narrowing_it_was_solved_with(
    project: Path, solved: dict[str, list[Any]]
) -> None:
    plain = _device()
    slotboom = {**plain, "bandgap_narrowing": "Slotboom"}
    before = _read(plain)
    del before["attributes"]["bandgap_narrowing"]

    # An old DEVSIM node without bandgap_narrowing is rejected for both settings.
    _node(project, plain, "-bias", "200", read=before)
    assert field.find(_settings(plain, "-bias", "200"), plain) is None
    assert field.find(_settings(slotboom, "-bias", "200"), slotboom) is None

    # A node noting bandgap_narrowing=None matches None alone, not Slotboom.
    plain_node = _node(project, plain, "-bias", "200")
    assert field.find(_settings(plain, "-bias", "200"), plain) == plain_node
    assert field.find(_settings(slotboom, "-bias", "200"), slotboom) is None

    # field/config.json override: same effective value reuses node, different builds a new node.
    same_override = {**_parsed(plain, "-bias", "200"), "bandgap_narrowing": None}
    field.solve(same_override)
    assert solved["reads"] == []
    assert solved["parts"] == [str(plain_node)]

    slotboom_override = {**_parsed(plain, "-bias", "200"), "bandgap_narrowing": "Slotboom"}
    field.solve(slotboom_override)
    assert solved["reads"] == [200.0]
    new_node = field.find(_settings(slotboom, "-bias", "200"), slotboom)
    assert new_node is not None and new_node != plain_node
    assert field.find(field._settings(slotboom_override, plain), slotboom) == new_node

    # TCAD import without bandgap_narrowing in attributes is still accepted.
    imported = {**_settings(plain, "-bias", "300"), "imported": "sha256:tdr-bgn", "flip": False}
    inputs = {"settings": imported, "read": before}
    part = nodes.start(project / "field" / "nodes" / nodes.node_of(inputs), "field", inputs, {"code": "abc"})
    tcad = nodes.finish(part)
    assert field.find(imported, plain) == tcad

    # Scanning bandgap_narrowing creates two distinct views in field/points.json (no clobber).
    table = json.loads((project / "field" / "points.json").read_text())
    assert "voltage_200" in table
    assert "bandgap_narrowing_Slotboom_voltage_200" in table
    assert table["voltage_200"]["node"] == plain_node.name
    assert table["bandgap_narrowing_Slotboom_voltage_200"]["node"] == new_node.name
    assert table["bandgap_narrowing_Slotboom_voltage_200"]["values"]["bandgap_narrowing"] == "Slotboom"

    # outdated() rejects legacy read missing bandgap_narrowing and treats omitted vs explicit None as equal.
    base_options: dict[str, Any] = {"mode": "full", "irradiation_flux": None}
    rec_base: dict[str, Any] = {"options": base_options, "files": {"device": plain}}
    assert field.outdated({**rec_base, "read": before}, rec_base) is not None
    assert (
        field.outdated(
            {**rec_base, "read": _read(plain)},
            {**rec_base, "options": {**base_options, "bandgap_narrowing": None}},
        )
        is None
    )


# Deliberate change: start() handing the device without the point's bandgap_narrowing.
def test_shared_field_start_passes_effective_bandgap_narrowing_over_standalone_config(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plain = _device()
    captured: list[dict[str, Any]] = []
    monkeypatch.setattr(
        field, "execute", lambda _wf, kw, register=True: captured.append(kw)
    )

    for parent_override, expected_bgn in (
        ({}, None),
        ({"bandgap_narrowing": "Slotboom"}, "Slotboom"),
    ):
        captured.clear()
        parent_options = {"mode": "full", "irradiation_flux": None, **parent_override}
        field.start({"batch": False, "mem": 1}, parent_options, {"device": plain})
        handed = captured[0]["overlay"]["files"]["device"]
        assert field.signal_device(handed).bandgap_narrowing == expected_bgn


def test_shared_field_point_records_the_loaded_device():
    name = "Su2020-Diamond"
    plain = device_json(name)
    device = device_json(name)
    device["field"]["solver"]["voltage_step"]["comment"] = "step note"
    kwargs = {"det_name": name, "overlay": {"files": {"device": device}}}
    _, files = workflow._point(field.WORKFLOW, kwargs, {})
    assert files["device"] == plain


def test_a_record_is_out_of_date_for_its_settings_as_the_solve_takes_them() -> None:
    # A record of before the sections, with the bias and the flux of the
    # device, and one of now that writes them out.
    device = _device()
    before = {
        "options": {"mode": "full", "irradiation_flux": None},
        "files": {"device": device},
    }
    now: dict[str, Any] = {
        "options": {
            "field.voltage": 200.0,
            "field.irradiation_flux": 0.0,
            "field.mode": "full",
        },
        "files": {"device": device},
    }
    assert field.outdated(before, now) is None
    assert (
        field.outdated(
            before, {**now, "options": {**now["options"], "field.mode": "fast"}}
        )
        == "another mode"
    )
    # The field settings of an experiment's own: none and an empty object are
    # the same; another value is another field.
    assert (
        field.outdated(before, {**now, "options": {**now["options"], "field.own": {}}})
        is None
    )
    assert (
        field.outdated(
            {**now, "options": {**now["options"], "field.own": {"drain_bias": 1.0}}},
            {**now, "options": {**now["options"], "field.own": {"drain_bias": 5.0}}},
        )
        == "another own"
    )
    # Slotboom is the bandgap narrowing of a device with the Schwandt model
    # whether config.json names it or not; null is not that device's.
    itk = device_json("ITk-md8")
    left_out = {
        "options": {
            "field.voltage": None,
            "field.irradiation_flux": None,
            "field.mode": "full",
        },
        "files": {"device": itk},
    }
    named = {
        "options": {**left_out["options"], "field.bandgap_narrowing": "Slotboom"},
        "files": {"device": itk},
    }
    assert field.outdated(left_out, named) is None
    with pytest.raises(ValueError, match="requires bandgap_narrowing='Slotboom'"):
        field.outdated(
            left_out,
            {
                "options": {**left_out["options"], "field.bandgap_narrowing": None},
                "files": {"device": itk},
            },
        )


# Deliberate change: point_name/_view validating raw device before applying override,
# or outdated() raising on a legacy record with invalid temperature string.
def test_field_view_and_outdated_handle_cold_bgn_disable_and_legacy_invalid_record(
    project: Path, solved: dict[str, list[Any]]
) -> None:
    cold_slotboom = {**_device(), "bandgap_narrowing": "Slotboom", "temperature": 240.0}
    disabled_cold = {**_parsed(cold_slotboom, "-bias", "200"), "bandgap_narrowing": None}
    field.solve(disabled_cold)
    table = json.loads((project / "field" / "points.json").read_text())
    assert "bandgap_narrowing_null_voltage_200" in table
    assert table["bandgap_narrowing_null_voltage_200"]["values"]["bandgap_narrowing"] is None
    eff_cold = field._effective_device(disabled_cold, cold_slotboom)
    found = field.find(field._settings(disabled_cold, eff_cold), eff_cold)
    assert found is not None
    assert table["bandgap_narrowing_null_voltage_200"]["node"] == found.name

    base_options: dict[str, Any] = {"mode": "full", "irradiation_flux": None}
    valid_now = {**_device(), "bandgap_narrowing": "Slotboom", "temperature": 300.0}
    legacy_bad = {**valid_now, "temperature": "300"}
    rec_now: dict[str, Any] = {"options": base_options, "files": {"device": valid_now}}
    rec_old: dict[str, Any] = {"options": base_options, "files": {"device": legacy_bad}}
    assert field.outdated(rec_old, rec_now) is not None
    assert field.outdated({**rec_old, "read": _read(valid_now)}, rec_now) is not None
    with pytest.raises(ValueError, match="finite numeric temperature"):
        field.outdated(rec_now, rec_old)


# Deliberate change: _flux_of_run giving the flux without asking for the model.
def test_a_flux_is_refused_for_a_device_without_an_irradiation_model(project: Path) -> None:
    device = _device()
    irradiated = {**_parsed(device, "-bias", "200"), "irradiation_flux": 1e15}

    with pytest.raises(ValueError, match="HPK-Si-PiN has no irradiation_model.*1e\\+15"):
        field._settings(irradiated, device)
    with pytest.raises(ValueError, match="no irradiation_model"):
        field.ready({"mode": "full", "irradiation_flux": 1e15}, {"device": device})
    assert not (project / "field").exists()
    assert field._settings({**irradiated, "irradiation_flux": 0.0}, device)["irradiation_flux"] == 0


# Deliberate change: solve importing into the node it found (the `already
# solved` branch left out), or _settings taking the bias of the device.
@pytest.mark.devsim
def test_an_imported_field_is_named_by_the_bias_of_its_file_and_is_imported_once(
    project: Path, solved: dict[str, list[Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    tdr = project / "solved.tdr"
    tdr.write_bytes(b"a solution at -210 V")
    monkeypatch.setattr("raser.core.field.tcad.bias_of", lambda tdr, electrode, asked=None: -210.0)
    device = _device()

    field.solve(_parsed(device, "-ext", str(tdr)))
    node = (project / "field" / "points" / "voltage_-210").resolve()
    (node / "weightingfield" / "top").mkdir(parents=True)
    for name in ("Potential_-210V.pkl", "Capacitance_-210V.json"):  # of its electrode, as an import writes them
        (node / "weightingfield" / "top" / name).touch()
    field.solve(_parsed(device, "-ext", str(tdr)))

    assert nodes.read(node)["inputs"]["settings"]["voltage"] == -210
    assert [_part_of(path) for path in solved["parts"]] == [str(node)]


def _slab_from_tdr(_tdr: str, converted: str) -> str:
    """In place of tdr_import.import_tdr: 10 um of silicon between the
    electrodes top and bottom, whose 4 um at the back conduct."""
    import devsim
    import numpy as np

    devsim.create_1d_mesh(mesh="slab")
    devsim.add_1d_mesh_line(mesh="slab", pos=0.0, ps=1.0, tag="top")
    devsim.add_1d_mesh_line(mesh="slab", pos=10.0, ps=1.0, tag="bottom")
    devsim.add_1d_contact(mesh="slab", name="top", tag="top", material="metal")
    devsim.add_1d_contact(mesh="slab", name="bottom", tag="bottom", material="metal")
    devsim.add_1d_region(mesh="slab", material="Silicon", region="bulk", tag1="top", tag2="bottom")
    devsim.finalize_mesh(mesh="slab")
    devsim.create_device(mesh="slab", device="slab")
    x = np.array(devsim.get_node_model_values(device="slab", region="bulk", name="x"))
    at_the_back = x >= 6.0
    for name, values in (
        ("eDensity", np.full(len(x), 1e2)),
        ("hDensity", np.where(at_the_back, 1e19, 1e2)),
        ("DopingConcentration", np.where(at_the_back, -1e19, -1e12)),
        ("eMobility", np.full(len(x), 1450.0)),
        ("hMobility", np.full(len(x), 500.0)),
    ):
        devsim.node_solution(device="slab", region="bulk", name=name)
        devsim.set_node_values(device="slab", region="bulk", name=name, values=[float(value) for value in values])
    Path(converted).write_text("the converted mesh")
    return "slab"


# Deliberate change: solve taking an imported node for whole by its name
# alone (the `_weighting_written` branch left out): `already solved`, and the
# readout then finds no Capacitance_200V.json.
@pytest.mark.devsim
def test_an_imported_field_without_the_capacitances_of_its_electrode_gets_them_from_the_same_file(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from raser.core.field import tcad
    from raser.core.field.circuit_parameters import VACUUM_PERMITTIVITY_F_CM

    tdr = project / "solved.tdr"
    tdr.write_bytes(b"a solution at 200 V")
    monkeypatch.setattr(tcad, "bias_of", lambda tdr, electrode, asked=None: 200.0)
    monkeypatch.setattr(tcad, "import_tdr", _slab_from_tdr)
    # the file is no TDR: its carrier datasets carry no unit:name, as _slab_from_tdr gives them
    monkeypatch.setattr(tcad, "read_dataset_metadata", lambda tdr, names, regions: {})
    device = _device()
    # as an import left it before the capacitances of an electrode were written
    folder = _node(project, device, "-ext", str(tdr), solved={"potential": [200.0], "weighting": [200.0]})
    potential = folder / "weightingfield" / "top" / "Potential_200V.pkl"
    potential.parent.mkdir(parents=True)
    potential.write_bytes(b"the potential of the earlier import")
    (folder / "converted.devsim").write_text("the mesh of the earlier import")

    field.solve(_parsed(device, "-ext", str(tdr)))

    stored = json.loads(potential.with_name("Capacitance_200V.json").read_text())
    assert (stored["of"], stored["unit"]) == ("top", "F/cm^2")
    # of the 6 um of silicon that do not conduct
    assert stored["total"] == pytest.approx(VACUUM_PERMITTIVITY_F_CM * 11.9 / 6e-4, rel=1e-6, abs=0)
    assert potential.read_bytes() == b"the potential of the earlier import"
    assert (folder / "converted.devsim").read_text() == "the mesh of the earlier import"
    assert "already solved" not in capsys.readouterr().out

    field.solve(_parsed(device, "-ext", str(tdr)))

    assert "already solved" in capsys.readouterr().out


# Deliberate change: _write_weighting opening Capacitance_200V.json itself
# (`written_whole` left out): what the write that fails leaves under that name
# makes the node ready, and the next import finds no file to write.
@pytest.mark.devsim
def test_an_import_that_fails_while_it_writes_the_capacitances_leaves_no_file_and_the_next_one_writes_them(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raser.core.field import tcad
    from raser.core.field.circuit_parameters import VACUUM_PERMITTIVITY_F_CM

    tdr = project / "solved.tdr"
    tdr.write_bytes(b"a solution at 200 V")
    monkeypatch.setattr(tcad, "bias_of", lambda tdr, electrode, asked=None: 200.0)
    monkeypatch.setattr(tcad, "import_tdr", _slab_from_tdr)
    # the file is no TDR: its carrier datasets carry no unit:name, as _slab_from_tdr gives them
    monkeypatch.setattr(tcad, "read_dataset_metadata", lambda tdr, names, regions: {})
    device = _device()
    parsed = _parsed(device, "-ext", str(tdr))
    # as an import left it before the capacitances of an electrode were written
    folder = _node(project, device, "-ext", str(tdr), solved={"potential": [200.0], "weighting": [200.0]})
    of_top = folder / "weightingfield" / "top"
    of_top.mkdir(parents=True)
    (of_top / "Potential_200V.pkl").write_bytes(b"the potential of the earlier import")

    def no_space_left(stored: dict[str, Any], stream: Any, **_: Any) -> None:
        stream.write('{"unit": "F/cm^2", "of": "top", "tot')
        raise OSError("No space left on device")

    with monkeypatch.context() as failing:
        failing.setattr(tcad, "json", SimpleNamespace(dump=no_space_left, dumps=json.dumps, loads=json.loads))
        with pytest.raises(OSError, match="No space left on device"):
            field.solve(parsed)

    assert [path.name for path in of_top.iterdir()] == ["Potential_200V.pkl"]
    assert field.ready(parsed, {"device": device}) is None

    field.solve(parsed)

    stored = json.loads((of_top / "Capacitance_200V.json").read_text())
    # of the 6 um of silicon that do not conduct
    assert stored["total"] == pytest.approx(VACUUM_PERMITTIVITY_F_CM * 11.9 / 6e-4, rel=1e-6, abs=0)
    assert field.ready(parsed, {"device": device}) == folder


# Deliberate change: point_name always writing the flux.
def test_the_point_of_a_field_is_named_by_its_bias_and_by_a_flux_that_is_not_the_one_of_the_device() -> None:
    device = {
        **_device(),
        "defect": {"irradiation_model": "Perugia", "irradiation_flux": 0.0},
    }

    assert field.point_name(_settings(device, "-bias", "200"), device) == "voltage_200"
    irradiated = field._settings({**_parsed(device, "-bias", "200"), "irradiation_flux": 1e15}, device)
    assert field.point_name(irradiated, device) == "irradiation_flux_1e+15_voltage_200"


# Deliberate change: _view linking an absolute path, or writing the node of the
# table row from the old node when a point is solved again.
def test_the_point_is_a_relative_link_to_its_node_and_follows_the_node_of_a_changed_device(
    project: Path, solved: dict[str, list[Any]]
) -> None:
    device = _device()
    field.solve(_parsed(device, "-bias", "200"))
    link = project / "field" / "points" / "voltage_200"
    first = link.resolve()

    assert link.is_symlink() and not os.path.isabs(os.readlink(link))
    assert first.parent == (project / "field" / "nodes").resolve() and first.is_dir()
    table = json.loads((project / "field" / "points.json").read_text())
    assert table == {
        "voltage_200": {
            "values": {
                "voltage": 200,
                "irradiation_flux": 0,
                "mode": "full",
                "srh_lifetime": {"tau_n": 0.001, "tau_p": 0.001},
            },
            "node": first.name,
        }
    }

    changed = _device("1e13")  # a value the solve read is another now
    field.solve(_parsed(changed, "-bias", "200"))

    assert link.resolve() != first and link.resolve().is_dir()
    assert first.is_dir()
    table = json.loads((project / "field" / "points.json").read_text())
    assert table["voltage_200"]["node"] == link.resolve().name


# Deliberate change: ready asking only for the potential at the bias
# (the weighting field left out of the test), or taking the weighting field
# from node.json alone (`_weighting_written` left out), or _weighting_written
# asking for the potential of the electrode alone.
def test_a_node_is_ready_when_it_has_the_field_and_the_weighting_field_of_its_electrode_at_the_bias(
    project: Path,
) -> None:
    device = _device()
    folder = _node(project, device, "-bias", "200", solved={"potential": [0.0, 200.0], "weighting": [100.0]})

    assert field.ready({"mode": "full"}, {"device": device}) is None

    record = nodes.read(folder)
    record["solved"]["weighting"].append(200.0)  # listed by a solve that stopped before its file
    (folder / "node.json").write_text(json.dumps(record))

    assert field.ready({"mode": "full"}, {"device": device}) is None

    (folder / "weightingfield" / "top").mkdir(parents=True)
    (folder / "weightingfield" / "top" / "Potential_200V.pkl").touch()

    # as a solve left it before the capacitances of an electrode were written
    assert field.ready({"mode": "full"}, {"device": device}) is None

    (folder / "weightingfield" / "top" / "Capacitance_200V.json").touch()

    assert field.ready({"mode": "full"}, {"device": device}) == folder


# Deliberate change: _write_points not linking the shared slices (the loop over
# the shared slices left out), or writing another node into points.json.
def test_the_view_of_an_experiment_links_the_field_node_of_each_point_and_names_it_in_points_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, signal_config
) -> None:
    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path / "dev"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(workflow, "_commit", lambda: "abc")
    monkeypatch.setattr(workflow, "device_json", lambda name: {"det_name": name, "bias": {"voltage": 200.0}})
    monkeypatch.setattr("raser.supports.seeding.seed_generators", lambda seed: None)
    monkeypatch.setattr(
        workflow,
        "_own_process",
        lambda flow, kwargs, words: workflow._run_job(
            flow, {**kwargs, "job_dir": words[-1], "generation": words[words.index("--generation") + 1]}
        ),
    )
    fields = {}
    for voltage in (100, 300):
        fields[voltage] = tmp_path / "fields" / f"{voltage}" / "field" / "nodes" / f"node{voltage:09d}"
        fields[voltage].mkdir(parents=True)
    shared = Shared(
        ready=lambda options, files: fields[int(options["voltage"])],
        start=lambda kwargs, options, files: None,
        stamp=lambda options, files: str(options["voltage"]),
    )
    pieces = tuple(
        replace(piece, run=lambda options: None, shared=shared if piece.shared else None) for piece in chain.SLICES
    )
    toy = replace(WORKFLOW, slices=pieces, analysis=None)
    kwargs: dict[str, Any] = {"det_name": "dev", "jobs": None, "batch": False, "mem": 1, "seed": 1}
    kwargs.update(dry_run=False, _entry_command_prefix=("signal",))
    root = tmp_path / "dev" / "signal"
    signal_config(root, "dev", scan={"field.voltage": [100, 300]})

    execute(toy, kwargs)
    table = json.loads((root / "points.json").read_text())
    for voltage in (100, 300):
        point = f"voltage_{voltage}"
        assert (root / "points" / point / "field").resolve() == fields[
            voltage
        ].resolve()
        assert table[point]["nodes"]["field"] == fields[voltage].name


# Deliberate change: _settings leaving the field settings of the experiment's
# own out of the node, or point_name and _view leaving them out of the point.
def test_the_field_settings_an_experiment_has_of_its_own_make_nodes_and_points_of_their_own(
    project: Path, solved: dict[str, list[Any]]
) -> None:
    device = _device()
    for drain in (1.0, 5.0):
        field.solve({**_parsed(device, "-bias", "200"), "own": {"drain_bias": drain}})
    field.solve(_parsed(device, "-bias", "200"))

    points = project / "field" / "points"
    names = sorted(path.name for path in points.iterdir())
    assert names == [
        "drain_bias_1_voltage_200",
        "drain_bias_5_voltage_200",
        "voltage_200",
    ]
    assert len({(points / name).resolve() for name in names}) == 3
    table = json.loads((project / "field" / "points.json").read_text())
    assert table["drain_bias_5_voltage_200"]["values"] == {
        "voltage": 200,
        "irradiation_flux": 0,
        "mode": "full",
        "drain_bias": 5,
        "srh_lifetime": {"tau_n": 0.001, "tau_p": 0.001},
    }
    assert table["voltage_200"]["values"] == {
        "voltage": 200,
        "irradiation_flux": 0,
        "mode": "full",
        "srh_lifetime": {"tau_n": 0.001, "tau_p": 0.001},
    }


# Deliberate change: the shared field of an experiment that takes the field
# and its IV alone asking for the weighting field too, or leaving its own
# settings out when it looks for the node.
def test_the_field_an_experiment_takes_alone_is_ready_with_the_potential_at_its_bias(
    project: Path, solved: dict[str, list[Any]]
) -> None:
    device = _device()
    for drain in (1.0, 5.0):
        field.solve({**_parsed(device, "-bias", "200"), "own": {"drain_bias": drain}})
    folder = (project / "field" / "points" / "drain_bias_5_voltage_200").resolve()
    record = nodes.read(folder)
    (folder / "node.json").write_text(
        json.dumps({**record, "solved": {"potential": [0.0, 200.0]}})
    )

    alone = field.shared(own=("drain_bias",), iv_only=True)
    assert (
        alone.ready({"mode": "full", "drain_bias": 5.0}, {"device": device}) == folder
    )
    assert alone.ready({"mode": "full", "drain_bias": 1.0}, {"device": device}) is None
    assert (
        field.shared(own=("drain_bias",)).ready(
            {"mode": "full", "drain_bias": 5.0}, {"device": device}
        )
        is None
    )


def test_close_field_voltages_keep_distinct_point_views_and_common_names(project: Path) -> None:
    device = {
        **_device(),
        "defect": {"irradiation_model": "Perugia", "irradiation_flux": 0.0},
    }

    assert field.point_name(_settings(device, "-bias", "200"), device) == "voltage_200"
    assert field.point_name(_settings(device, "-bias", "0.05"), device) == "voltage_0.05"
    assert field.point_name(_settings(device, "-bias", "-200"), device) == "voltage_-200"
    irradiated = field._settings({**_parsed(device, "-bias", "200"), "irradiation_flux": 1e15}, device)
    assert field.point_name(irradiated, device) == "irradiation_flux_1e+15_voltage_200"
    # The settings hold a whole float as its int, here one of 309 digits.
    largest = _settings(device, "-bias", "1.7976931348623157e308")
    assert field.point_name(largest, device) == "voltage_1.7976931348623157e+308"

    for voltage, tag in ((200, "a00000000001"), (200.0000001, "a00000000002"), (0.05, "b00000000001"), (0.05000001, "b00000000002")):
        folder = nodes.finish(nodes.start(project / "field" / "nodes" / tag, "field", {"voltage": voltage}, {}))
        field._view(field._settings({**_parsed(device, "-bias", str(voltage))}, device), device, folder)

    table = json.loads((project / "field" / "points.json").read_text())
    expected = {
        "voltage_200": 200,
        "voltage_200.0000001": 200.0000001,
        "voltage_0.05": 0.05,
        "voltage_0.05000001": 0.05000001,
    }
    assert sorted(table) == sorted(expected)
    for point, voltage in expected.items():
        link = project / "field" / "points" / point
        assert link.is_symlink()
        assert nodes.read(link.resolve())["inputs"]["voltage"] == voltage
        assert table[point]["values"]["voltage"] == voltage

    for drain, tag in ((0.05, "c00000000001"), (0.05000001, "c00000000002")):
        own = {"drain_bias": drain, "gate_start": -3.0, "gate_stop": 1.0, "gate_step": 0.25}
        folder = nodes.finish(nodes.start(project / "field" / "nodes" / tag, "field", {"voltage": 0.0, "own": own}, {}))
        field._view(field._settings({**_parsed(device, "-bias", "0"), "own": own}, device), device, folder)

    table = json.loads((project / "field" / "points.json").read_text())
    hemt_expected = {
        "drain_bias_0.05_gate_start_-3_gate_step_0.25_gate_stop_1_voltage_0": 0.05,
        "drain_bias_0.05000001_gate_start_-3_gate_step_0.25_gate_stop_1_voltage_0": 0.05000001,
    }
    for point, drain in hemt_expected.items():
        link = project / "field" / "points" / point
        assert link.is_symlink()
        assert nodes.read(link.resolve())["inputs"]["own"]["drain_bias"] == drain
        assert table[point]["values"]["drain_bias"] == drain


def test_a_point_stamps_and_links_the_one_field_it_found_when_another_appears_meanwhile(tmp_path, monkeypatch):
    """The stamp and the link of a point come from one look at the nodes: a
    second field that turns up after the first look is not the one recorded."""
    first, second = tmp_path / "aaaa00000001", tmp_path / "bbbb00000002"
    looks = iter([first, second, second])
    monkeypatch.setattr(field, "ready", lambda options, files, iv_only=False: next(looks))
    linked = []
    monkeypatch.setattr(field, "_note_code_differs", lambda folder, once=False: None)
    monkeypatch.setattr(field, "_settings", lambda options, device: {})
    monkeypatch.setattr(field, "_effective_device", lambda options, device: device)
    monkeypatch.setattr(field, "_view", lambda settings, device, folder, options=None: linked.append(folder))

    folder, stamped = field.SHARED.snapshot({}, {"device": {}})
    field.SHARED.view_at({}, {"device": {}}, folder)

    assert (folder, stamped) == (first, first.name)
    assert linked == [first]


def test_field_view_waits_for_points_lock_and_refuses_unlocked_filesystem(
    project: Path, monkeypatch
) -> None:
    import threading

    device = _device()
    f1 = nodes.finish(nodes.start(project / "field" / "nodes" / "c00000000001", "field", {"voltage": 100.0}, {}))
    f2 = nodes.finish(nodes.start(project / "field" / "nodes" / "c00000000002", "field", {"voltage": 200.0}, {}))
    s1 = field._settings({**_parsed(device, "-bias", "100")}, device)
    s2 = field._settings({**_parsed(device, "-bias", "200")}, device)

    # Hold the points lock briefly while a second bias finishes and calls _view.
    held = nodes.lock(project / "field" / "points", wait=True)
    assert held is not None
    errors: list[BaseException] = []

    def update_second() -> None:
        try:
            field._view(s2, device, f2, wait=True)
        except BaseException as exc:  # pragma: no cover - surfaced by assertion below
            errors.append(exc)

    thread = threading.Thread(target=update_second)
    thread.start()
    field._view_matches(project / "field" / "points" / "voltage_100", project / "field" / "points.json", "voltage_100", f1, {})
    held.close()
    thread.join(timeout=5)
    assert not thread.is_alive() and not errors
    field._view(s1, device, f1, wait=True)
    table = json.loads((project / "field" / "points.json").read_text())
    assert set(table) == {"voltage_100", "voltage_200"}

    # Reusing a field (field.view) stays non-blocking when another writer holds the lock.
    f3 = nodes.finish(nodes.start(project / "field" / "nodes" / "c00000000003", "field", {"voltage": 300.0}, {}))
    opts3 = {"voltage": 300.0, "irradiation_flux": 0.0, "mode": "full"}
    held = nodes.lock(project / "field" / "points", wait=True)
    assert held is not None
    try:
        field.view(opts3, {"device": device}, folder=f3)
    finally:
        held.close()
    assert set(json.loads((project / "field" / "points.json").read_text())) == {"voltage_100", "voltage_200"}

    # When locking is unavailable, solve path refuses to mutate points.json and reuse path notes and continues.
    s3 = field._settings({**_parsed(device, "-bias", "300")}, device)
    monkeypatch.setattr(nodes, "lock", lambda place, wait=False: None)
    with pytest.raises(OSError, match="cannot lock"):
        field._view(s3, device, f3, wait=True)
    field.view(opts3, {"device": device}, folder=f3)
    assert f3.is_dir() and set(json.loads((project / "field" / "points.json").read_text())) == {"voltage_100", "voltage_200"}


def test_planning_looks_up_each_field_once_per_bias_and_indexes_nodes_once(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raser.cli.raser import main

    device = _device()
    biases = [50.0, 100.0, 150.0, 200.0, 250.0]
    for v in biases:
        _node(project, device, "-bias", str(v), solved={"potential": [v], "weighting": [v]})

    sig = project / "signal"
    sig.mkdir(parents=True, exist_ok=True)
    cfg = json.loads((Path(__file__).resolve().parents[3] / "src/raser/templates/HPK-Si-PiN/signal/config.json").read_text())
    cfg["field"]["voltage"] = biases
    (sig / "config.json").write_text(json.dumps(cfg, indent=2))

    monkeypatch.setenv("RASER_PROJECT_PATH", str(project))
    stamp_calls = 0
    real_stamp = field.stamp

    def counting_stamp(options, files, iv_only=False):
        nonlocal stamp_calls
        stamp_calls += 1
        return real_stamp(options, files, iv_only)

    read_calls = 0
    real_read = nodes.read

    def counting_read(folder):
        nonlocal read_calls
        read_calls += 1
        return real_read(folder)

    monkeypatch.setattr(field, "stamp", counting_stamp)
    monkeypatch.setattr(nodes, "read", counting_read)

    assert main(["signal", "HPK-Si-PiN", "--dry-run"]) == 0
    # 1 stamp call per distinct bias point (not 6x across field/current/readout/digitizer/trigger/reconstruction).
    assert stamp_calls == len(biases)
    # 5 node.json reads to build the pass index + at most 5 reads in ready() for solved check (not 6*(1+..+5)=90).
    assert read_calls <= 2 * len(biases)

    # Cache is discarded after planning: a newly created field is found immediately.
    f_new = _node(project, device, "-bias", "300.0", solved={"potential": [300.0], "weighting": [300.0]})
    assert field.find(field._settings(_parsed(device, "-bias", "300.0"), device), device) == f_new

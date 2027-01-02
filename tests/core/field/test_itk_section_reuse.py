from __future__ import annotations

import json
import pickle
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import numpy as np
import pytest

from raser.cli.raser import build_parser
from raser.core.current.cal_current import CalCurrent
from raser.core.current.cal_current import sparse_event
from raser.core.current.cal_current import write_induced_currents
from raser.core.current.currents import CurrentsWriter
from raser.core.current.currents import read_sparse_charges
from raser.core.current.drift import drift
from raser.core.deposit.deposits import EventDeposits
from raser.core.deposit.ionization import pair_energy_ev
from raser.core.device.build_device import Detector
from raser.core.device.build_device import device_json
from raser.core.device.draw import doping_at
from raser.core.device.geometry import OutsideSection
from raser.core.device.geometry import Placement
from raser.core.device.geometry import central_section_depth_um
from raser.core.device.geometry import central_section_placements
from raser.core.device.geometry import channel_index
from raser.core.device.geometry import channel_names
from raser.core.device.geometry import electrode_under
from raser.core.device.geometry import inter_row_regions
from raser.core.device.geometry import layout_rows
from raser.core.device.geometry import physical_electrodes
from raser.core.device.geometry import section_solve_device
from raser.core.field.circuit_parameters import field_circuit, part_of_row
from raser.core.field.devsim_field import AssembledField
from raser.core.field.devsim_field import DevsimField
from raser.core.field.interpolation import strip_triangles
from raser.core.field.reading import Reading
from raser.lifecycle import nodes
from raser.lifecycle import workflow
from raser.stages import current as current_stage
from raser.stages import field as field_stage


def _parsed(device: dict[str, Any], *words: str) -> dict[str, Any]:
    argv = ["field", device["det_name"], *words]
    parsed = vars(build_parser().parse_args(argv))
    parsed["mode"] = parsed["mode"] or "full"
    return {
        **parsed,
        "_argv": argv,
        "_run_path": "/unused",
        "_files": {"device": device},
    }


def _fake_read(device: dict[str, Any], name_hint: str) -> dict[str, Any]:
    reading = Reading(Detector(name_hint, device))
    reading.det_name
    reading.temperature
    reading.region
    reading.dimension
    reading.p_x
    reading.l_z
    reading.read_ele_num
    reading.material
    reading.mobility_model
    reading.bandgap_narrowing
    reading.srh_lifetime
    reading.device_dict["doping"]["Acceptors"]
    reading.device_dict["doping"]["Donors"]
    reading.device_dict["bias"]["electrode"]
    reading.device_dict["read_out_contact"]
    "defect" in reading.device_dict
    reading.device_dict["mesh"]["2D_mesh"]
    reading.device_dict.get("field", {}).get("solver")
    return reading.read


def test_atlas18_ss_and_ls_layouts_channels_endpoints_and_legacy_entry() -> None:
    ss = Detector("ATLAS18SS")
    ls = Detector("ATLAS18LS")
    legacy = Detector("ITk-Si-strip")

    # Physical 320 um thickness vs. 305 um central field domain
    assert (ss.l_x, ss.l_y, ss.l_z) == (97950, 97621, 320)
    assert (ls.l_x, ls.l_y, ls.l_z) == (97950, 97621, 320)
    assert central_section_depth_um(ss) == 305.0
    assert central_section_depth_um(ls) == 305.0
    assert (ss.x_ele_num, ss.y_ele_num, ss.read_ele_num) == (1280, 4, 5120)
    assert (ls.x_ele_num, ls.y_ele_num, ls.read_ele_num) == (1280, 2, 2560)

    # Row partitions match Unno 2023 Fig. 2(a) / Table 1 (450 um margins, 96721 um active y)
    assert [row.y_um for row in layout_rows(ss)] == [
        (450.0, 24630.25),
        (24630.25, 48810.5),
        (48810.5, 72990.75),
        (72990.75, 97171.0),
    ]
    assert [row.y_um for row in layout_rows(ls)] == [
        (450.0, 48810.5),
        (48810.5, 97171.0),
    ]

    assert layout_rows(ss)[0].central_y_um == (1575.0, 23735.25)
    assert [r.central_y_um for r in layout_rows(ls)] == [
        r.y_um for r in layout_rows(ls)
    ]
    assert (ss.p_y, ls.p_y) == (24180.25, 48360.5)

    # Physical electrodes separate 1280 readout strips/row from 2 grounded field-shaping strips/row
    ss_ele = physical_electrodes(ss)
    ls_ele = physical_electrodes(ls)
    ss_readout = [e for e in ss_ele if e.output is not None]
    ss_fs = [e for e in ss_ele if e.output is None]
    ls_readout = [e for e in ls_ele if e.output is not None]
    ls_fs = [e for e in ls_ele if e.output is None]
    assert len(ss_readout) == 4 * 1280
    assert len(ss_fs) == 4 * 2
    assert len(ls_readout) == 2 * 1280
    assert len(ls_fs) == 2 * 2

    # Lateral endpoints: 1280 readout cells cover [655.0, 97295.0], field-shaping outside
    assert all(el.ac_pad == "GND" for el in ss_fs + ls_fs)
    assert all(el.ac_pad == el.output for el in ss_readout + ls_readout)
    assert ss_fs[0].name == "row1_fs_left"
    assert ss_fs[0].cell_x == pytest.approx((579.5, 655.0))
    assert ss_readout[0].name == "row1_top1"
    assert ss_readout[0].cell_x == pytest.approx((655.0, 730.5))
    assert ss_readout[0].extent_x == pytest.approx((684.75, 700.75))
    assert ss_readout[1279].name == "row1_top1280"
    assert ss_readout[1279].cell_x == pytest.approx((97219.5, 97295.0))
    assert ss_fs[1].name == "row1_fs_right"
    assert ss_fs[1].cell_x == pytest.approx((97295.0, 97370.5))

    # SS inter-row dimensions (Unno 2023 Fig. 2(a): 35 + 410 = 445, + 350 = 795 um)
    ss_inter = {r.name: r for r in inter_row_regions(ss)}
    assert set(ss_inter) == {"1B/2A", "2B/3A", "3B/4A"}
    assert (
        ss_inter["1B/2A"].implant_gap_um,
        ss_inter["1B/2A"].tip_to_near_ac_pad_um,
    ) == (70.0, 410.0)
    assert (
        ss_inter["1B/2A"].near_ac_pad_from_center_um,
        ss_inter["1B/2A"].far_ac_pad_from_center_um,
    ) == (
        445.0,
        795.0,
    )
    assert ss_inter["2B/3A"].has_bias_rail is True
    assert ss_inter["2B/3A"].has_resistors is True
    assert ss_inter["2B/3A"].standalone is True

    ls_inter = {r.name: r for r in inter_row_regions(ls)}
    assert set(ls_inter) == {"1B/2A"}
    assert ls_inter["1B/2A"].kind == "nominal_partition"
    assert ls_inter["1B/2A"].implant_gap_um is None
    assert ls_inter["1B/2A"].tip_to_near_ac_pad_um is None
    assert "allow_predecessor_inheritance" not in ls.device_dict["layout"]

    # Multi-row channel lookup: y = 72990.75 is Row 2 midpoint in LS and 3B/4A boundary in SS
    x_strip641 = 655.0 + 640 * 75.5 + 34.25
    assert electrode_under(x_strip641, 72990.75, ls) == [640, 1]
    assert channel_names(ls)[channel_index(640, 1, ls)] == "row2_top641"
    assert electrode_under(x_strip641, 60900.625, ss) == [640, 2]
    assert channel_names(ss)[channel_index(640, 2, ss)] == "row3_top641"
    # Field-shaping strips and outer margins are outside the readout channels
    assert electrode_under(617.25, 12540.125, ss)[0] == -1
    assert electrode_under(97332.75, 12540.125, ss)[0] == 1280
    assert electrode_under(x_strip641, 200.0, ss)[1] == -1

    # Central section placements enforce 305 um depth and readout-strip x span
    ss_row1 = central_section_placements(ss)["row1"]
    assert ss_row1.to_section(x_strip641, 12540.125, 305.0) == pytest.approx(
        (305e-4, 34.25e-4)
    )
    with pytest.raises(OutsideSection, match="along z"):
        ss_row1.to_section(x_strip641, 12540.125, 310.0)
    with pytest.raises(OutsideSection, match="along x"):
        ss_row1.to_section(617.25, 12540.125, 12.25)

    # The single-row mesh change preserves the physical dimensions and contacts.
    assert (legacy.l_x, legacy.l_y, legacy.l_z, legacy.read_ele_num) == (
        96791,
        48000,
        305,
        1282,
    )
    assert physical_electrodes(legacy)[640].cell_x == (48320.0, 48395.5)
    assert physical_electrodes(legacy)[640].extent_x == pytest.approx(
        (48349.75, 48365.75)
    )


@pytest.mark.parametrize("name", ["ATLAS18SS", "ATLAS18LS"])
def test_inherited_layout_requires_permission_before_assembly_or_solve(
    name: str,
) -> None:
    raw = device_json(name)
    layout = raw["layout"]
    layout["inter_row_regions"][0]["evidence"] = "predecessor_inheritance"
    for entry in ({}, {"allow_predecessor_inheritance": False}):
        layout.update(entry)
        with pytest.raises(ValueError, match="allow_predecessor_inheritance"):
            Detector(name, raw)
        with pytest.raises(ValueError, match="allow_predecessor_inheritance"):
            field_stage._solve_device(raw)
    layout["allow_predecessor_inheritance"] = True
    d = Detector(name, raw)
    assert layout_rows(d) == layout_rows(Detector(name))
    assert section_solve_device(raw) == section_solve_device(device_json(name))
    assert (
        electrode_under(49009.25, layout["inter_row_regions"][0]["center_y_um"], d)[1]
        == -1
    )
    layout["inter_row_regions"][0]["evidence"] = None
    with pytest.raises(ValueError, match="evidence"):
        field_stage._solve_device(raw)


@pytest.mark.parametrize("name", ["ATLAS18SS", "ATLAS18LS"])
def test_the_doping_of_a_section_means_the_dimensions_of_the_file(name: str) -> None:
    # The section is 305 um deep, the wafer of the file 320 um: a doping that
    # names l_z is drawn and solved alike, and tells wafers apart.
    raw = device_json(name)
    raw["doping"]["Donors"] = "1e13 + ifelse(1e4*x >= 0.9*l_z, 1e19, 0)"
    solved = field_stage._solve_device(raw)
    assert (raw["l_z"], solved["l_z"]) == (320.0, 305.0)
    for device in (Detector(name, raw), Detector(name, solved)):
        donors = doping_at(device.doping["Donors"], [287e-4, 289e-4])
        assert donors.tolist() == [1e13, 1e13 + 1e19]
    assert "l_z" in raw["doping"]["Donors"]

    raw["l_z"] = 310.0
    assert field_stage._solve_device(raw)["doping"] != solved["doping"]


@pytest.mark.parametrize("name", ["ATLAS18SS", "ATLAS18LS"])
def test_inter_row_evidence_is_required(name: str) -> None:
    raw = device_json(name)
    entry = raw["layout"]["inter_row_regions"][0]
    d = Detector(name, raw)
    first = inter_row_regions(d)[0]
    assert first.evidence == entry["evidence"]
    for invalid in (None, "predecessor_inheritanc", "", False, ["direct"]):
        raw = device_json(name)
        bad = raw["layout"]["inter_row_regions"][0]
        bad["evidence"] = invalid
        with pytest.raises(ValueError, match="evidence"):
            Detector(name, raw)
        with pytest.raises(ValueError, match="evidence"):
            replace(first, evidence=bad["evidence"])
        with pytest.raises(ValueError, match="evidence"):
            field_stage._solve_device(raw)
    del d.device_dict["layout"]["inter_row_regions"][0]["evidence"]
    with pytest.raises(ValueError, match="evidence"):
        inter_row_regions(d)
    with pytest.raises(ValueError, match="evidence"):
        section_solve_device(d.device_dict)
    with pytest.raises(ValueError, match="evidence"):
        Detector(name, d.device_dict)


def test_unproven_mirror_and_rail_regions_cannot_extend_the_central_field() -> None:
    for device, index, key, value in (
        ("ATLAS18SS", 0, "mirror_proven", False),
        ("ATLAS18SS", 1, "standalone", False),
        ("ATLAS18SS", 1, "mirror_proven", True),
        ("ATLAS18LS", 0, "mirror_proven", True),
    ):
        raw = device_json(device)
        raw["layout"]["inter_row_regions"][index][key] = value
        with pytest.raises(ValueError, match="symmetry|non-mirrored"):
            Detector(device, raw)
        with pytest.raises(ValueError, match="symmetry|non-mirrored"):
            field_stage._solve_device(raw)
    raw = device_json("ATLAS18LS")
    raw["layout"]["sections"]["central"]["mirrored"] = ["x"]
    with pytest.raises(ValueError, match="only translation"):
        field_stage._solve_device(raw)


def test_shaping_counts_and_connections_are_supplied_by_the_layout() -> None:
    raw = device_json("ATLAS18SS")
    shaping = raw["layout"]["rows"][0]["field_shaping_strips"]
    shaping.update(left=2, right=0, ac_pad="bot")
    d = Detector("ATLAS18SS", raw)
    a, b, c = physical_electrodes(d)[:3]
    assert a.name != b.name
    assert a.output is None and b.output is None
    assert a.ac_pad == b.ac_pad == "bot"
    assert c.output == "row1_top1"
    assert c.cell_x == (655, 730.5)
    shaping["left"] = -1
    with pytest.raises(ValueError, match="non-negative"):
        Detector("ATLAS18SS", raw)
    shaping["left"] = 1
    del shaping["ac_pad"]
    with pytest.raises(ValueError, match="ac_pad"):
        Detector("ATLAS18SS", raw)
    raw = device_json("ATLAS18LS")
    raw["layout"]["rows"][0]["y_um"][0] += 1
    with pytest.raises(ValueError, match="common span"):
        Detector("ATLAS18LS", raw)


@pytest.mark.parametrize("invalid", ["false", "true", 0, 1, None])
def test_non_boolean_reuse_flags_are_rejected(invalid: Any) -> None:
    for key in (
        "has_bias_rail",
        "has_resistors",
        "standalone",
        "staggered_ac_pads",
        "mirror_proven",
    ):
        raw = device_json("ATLAS18SS")
        raw["layout"]["inter_row_regions"][0][key] = invalid
        with pytest.raises(ValueError, match=key):
            Detector("ATLAS18SS", raw)
    raw = device_json("ATLAS18LS")
    raw["layout"]["allow_predecessor_inheritance"] = invalid
    with pytest.raises(ValueError, match="allow_predecessor_inheritance"):
        Detector("ATLAS18LS", raw)
    with pytest.raises(ValueError, match="allow_predecessor_inheritance"):
        field_stage._solve_device(raw)


def test_central_field_excludes_pads_rails_and_invalid_rows() -> None:
    for name in ("ATLAS18SS", "ATLAS18LS"):
        raw = device_json(name)
        if name == "ATLAS18LS":
            # Without an explicit approximation request, keep strict coverage.
            raw["layout"]["inter_row_regions"][0]["kind"] = "unresolved"
        d = Detector(name, raw)
        x = 49009.25
        sections = central_section_placements(d)
        for boundary in inter_row_regions(d):
            for shift in (
                [0, 675, 1124] if boundary.has_bias_rail else [0, 35, 445, 795, 894]
            ):
                for y in (boundary.center_y_um - shift, boundary.center_y_um + shift):
                    assert electrode_under(x, y, d)[1] == -1
                    for placement in sections.values():
                        with pytest.raises(OutsideSection):
                            placement.to_section(x, y, 12.25)
        channels = channel_names(d)
        assert channels == [
            el.output for el in physical_electrodes(d) if el.output is not None
        ]
        assert len(set(channels)) == d.read_ele_num
        for index, row in enumerate(layout_rows(d)):
            for strip in (0, 640, 1279):
                center = 655.0 + (strip + 0.5) * d.p_x
                assert electrode_under(center, sum(row.y_um) / 2, d) == [strip, index]
                assert (
                    channels[channel_index(strip, index, d)]
                    == f"row{index + 1}_top{strip + 1}"
                )
        with pytest.raises(IndexError):
            channel_index(1280, 0, d)
        bad = device_json(name)
        bad["layout"]["rows"][1]["name"] = "row1"
        with pytest.raises(ValueError, match="unique"):
            Detector(name, bad)
        bad = device_json(name)
        bad["layout"]["inter_row_regions"][0]["near_ac_pad_from_center_um"] = 410
        with pytest.raises(ValueError, match="pad offsets"):
            Detector(name, bad)


def test_canonical_section_reuses_node_across_ss_and_ls_and_resolves_on_bias_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ss_dict = device_json("ATLAS18SS")
    ls_dict = device_json("ATLAS18LS")

    assert section_solve_device(ss_dict) == section_solve_device(ls_dict)
    assert section_solve_device(ss_dict, voltage=-300.0) != section_solve_device(
        ls_dict, voltage=-500.0
    )

    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path))
    monkeypatch.setattr(workflow, "_commit", lambda: "test_commit")

    solve_calls: list[tuple[str, float, str]] = []

    def fake_read_of(kwargs: dict[str, Any]) -> dict[str, Any]:
        return {"read": _fake_read(kwargs["_files"]["device"], kwargs["det_name"])}

    def fake_parts(kwargs: dict[str, Any]) -> None:
        folder = Path(kwargs["_run_path"])
        record = nodes.read(folder)
        bias = float(
            kwargs["bias"]
            if kwargs["bias"] is not None
            else kwargs["_files"]["device"]["bias"]["voltage"]
        )
        already = bias in record.get("solved", {}).get("potential", [])
        if not already:
            solve_calls.append((kwargs["det_name"], bias, folder.name))
            record.setdefault("solved", {})["potential"] = [bias]
            (folder / "node.json").write_text(json.dumps(record), encoding="utf-8")

    monkeypatch.setattr(field_stage, "_read_of", fake_read_of)
    monkeypatch.setattr(field_stage, "_parts", fake_parts)

    # 1st solve: ATLAS18SS at -500 V -> 1 solve
    field_stage.solve(_parsed(ss_dict, "-bias", "-500", "-iv"))
    assert len(solve_calls) == 1
    node_ss_500 = (tmp_path / "field" / "points" / "voltage_-500").resolve()

    # 2nd solve: ATLAS18LS at -500 V -> 0 new solves, identical node
    field_stage.solve(_parsed(ls_dict, "-bias", "-500", "-iv"))
    assert len(solve_calls) == 1
    node_ls_500 = (tmp_path / "field" / "points" / "voltage_-500").resolve()
    assert node_ls_500 == node_ss_500

    # The legacy device has no shared-section declaration. Its own recorded
    # inputs and node are different, even though its transverse profile is
    # the basis for the ATLAS18 model.
    legacy = device_json("ITk-Si-strip")
    legacy_args = _parsed(legacy, "-bias", "-500", "-iv")
    legacy_settings = field_stage._settings(legacy_args, legacy)
    assert legacy_settings == field_stage._settings(
        _parsed(ss_dict, "-bias", "-500"), ss_dict
    )
    assert field_stage._nodes(legacy) == field_stage._nodes(ss_dict)
    assert field_stage.find(legacy_settings, legacy) is None
    field_stage.solve(legacy_args)
    assert len(solve_calls) == 2
    legacy_node = (tmp_path / "field" / "points" / "voltage_-500").resolve()
    assert legacy_node != node_ss_500
    legacy_record, ss_record = nodes.read(legacy_node), nodes.read(node_ss_500)
    assert legacy_record["fingerprint"] != ss_record["fingerprint"]
    assert field_stage.find(legacy_settings, legacy) == legacy_node
    assert field_stage.find(legacy_settings, ss_dict) == node_ss_500

    # 3rd solve: changing effective bias to -300 V -> triggers a new solve & new node
    field_stage.solve(_parsed(ls_dict, "-bias", "-300", "-iv"))
    assert len(solve_calls) == 3
    assert solve_calls[-1][1] == -300.0
    node_ls_300 = (tmp_path / "field" / "points" / "voltage_-300").resolve()
    assert node_ls_300 != node_ss_500

    # Identical effective overrides reuse the existing node, unlike a changed
    # temperature, fluence, contact window, implant profile or port definition.
    settings = field_stage._settings(_parsed(ls_dict, "-bias", "-500"), ls_dict)
    assert field_stage.find(settings, ls_dict) == node_ss_500
    for key, value in [
        ("temperature", 253.15),
        ("read_out_contact", [{"name": "bot"}]),
    ]:
        assert field_stage.find(settings, {**ls_dict, key: value}) is None
    narrower = device_json("ATLAS18LS")
    narrower["mesh"]["2D_mesh"]["contact"][0]["yh"] = 37.75e-4
    assert field_stage.find(settings, narrower) is None
    assert field_stage.find({**settings, "irradiation_flux": 1.6e15}, ls_dict) is None
    assert (
        field_stage.find(
            settings, {**ls_dict, "bias": {"electrode": "top", "voltage": -500}}
        )
        is None
    )


def _strip_field(
    d: Detector, electric_field: tuple[float, float, float]
) -> AssembledField:
    sections = []
    for name, placement in central_section_placements(d).items():
        section = Mock(placement=placement, voltage=d.voltage, axes=placement.axes)

        def conducts(x, y, z, placed=placement):
            placed.to_section(x, y, z)
            return False

        section.get_conductive.side_effect = conducts
        section.get_e_field.return_value = electric_field
        section.get_doping.return_value = 0.0
        section.get_trap_e.return_value = section.get_trap_h.return_value = 0.0
        section.cells_either_side = 0
        section.bounds = {"x": (0.0, d.l_x)}
        section.pitch = {"x": d.p_x}
        section.electrode_counts = {"x": d.x_ele_num}
        section.get_w_p.side_effect = lambda x, y, z, i, offset: 1 - z / 305
        sections.append((name, section))
    return AssembledField(d.det_name, sections, active_depth_um=305)


def test_strip_step_leaving_the_front_keeps_its_in_sensor_length() -> None:
    d = Detector("ATLAS18LS")
    field = _strip_field(d, (0.0, 0.0, 1e4))
    # 2.910 um in silicon, followed by 1.234 um outside the sensor.
    start, end = 2.91, -1.234
    current = CalCurrent(
        d,
        field,
        [4144.0],
        [(49009.25, 30000.0, (start + end) / 2, 0.0)],
        step_starts=[(49009.25, 30000.0, start)],
        diffusion=False,
    )
    assert current.sensitive_pairs == pytest.approx(2910.0)
    assert set(current.sparse_index) == {640}


def test_strip_event_keeps_uncovered_pairs_and_splits_a_step_between_rows(
    tmp_path: Path,
) -> None:
    ls = Detector("ATLAS18LS")
    field = _strip_field(ls, (0.0, 0.0, 1e4))
    x = 49009.25
    # A step straddles the nominal interface. A separate step is half over
    # a shaping strip and half over the first readout strip.
    current = CalCurrent(
        ls,
        field,
        [200.0, 40.0, 10.0],
        [(x, 48810.5, 50.0, 0.0), (655.0, 30000.0, 50.0, 0.0), (x, 450.0, 50.0, 0.0)],
        step_starts=[(x, 48809.5, 50.0), (654.0, 30000.0, 50.0), None],
        diffusion=False,
    )
    assert current.pairs == 250
    assert current.sensitive_pairs == 220
    assert current.carriers_without_field == 60
    assert current.electron_system.carriers == [-100, -100, -20]
    assert set(current.sparse_index) == {0, 640, 1920}
    assert current.charge[640] == pytest.approx(current.charge[1920], abs=1e-21)
    assert abs(current.charge[640]) > 0
    events = [
        EventDeposits(
            n,
            [ls.det_name],
            [x],
            [y],
            [50.0],
            [0.0],
            [100 * pair_energy_ev(ls.material) * 1e-6],
            [100.0],
        )
        for n, y in enumerate([48810.5, 60000.0])
    ]
    path = tmp_path / "crossing.h5"
    write_induced_currents(None, path, ls, field, events=events, seed=123)
    first, second = read_sparse_charges(path).events
    assert first.event == 0 and first.pairs == 100 and first.sensitive_pairs == 0
    assert first.carriers_without_field == 200 and first.index.size == 0
    assert second.event == 1 and second.index.tolist() == [1920]


@pytest.mark.parametrize(
    "device, start, direction, axis, limit",
    [
        ("ATLAS18LS", (656.0, 30000.0, 12.0), (-1e4, 0.0, 0.0), 0, 655.0),
        ("ATLAS18LS", (49009.25, 48809.5, 12.0), (0.0, 1e4, 0.0), 1, 48810.5),
        ("ATLAS18SS", (49009.25, 23734.25, 12.0), (0.0, 1e4, 0.0), 1, 23735.25),
    ],
)
def test_strip_drift_stops_in_its_own_section(
    device, start, direction, axis, limit
) -> None:
    d = Detector(device)
    field = _strip_field(d, direction)
    path, reason = drift(
        *start, 0.0, 100.0, d, field, lambda *_: 1000.0, 3e-11, 1e-10, diffusion=False
    )
    assert reason == "no_field"
    assert field.section_at(*path[-1, :3]) == "row1"
    assert path[-1, axis] == pytest.approx(limit)
    assert path[-1, 3] == pytest.approx(1e-11, abs=1e-15)


def test_ls_central_approximation_routes_nonmidpoints_and_excludes_ends() -> None:
    ls = Detector("ATLAS18LS")
    x = 49009.25
    sections = central_section_placements(ls)
    for row, y, center in [(0, 24631.25, 24630.25), (1, 60000.0, 72990.75)]:
        assert electrode_under(x, y, ls) == [640, row]
        placed = sections[f"row{row + 1}"]
        assert placed.to_section(x, y, 12.25) == placed.to_section(x, center, 12.25)
    for y in (450.0, 48810.5, 97171.0):
        assert electrode_under(x, y, ls)[1] == -1
        for placed in sections.values():
            with pytest.raises(OutsideSection):
                placed.to_section(x, y, 12.25)
            with pytest.raises(OutsideSection):
                placed.section_cm(x / 1e4, y / 1e4, 12.25 / 1e4)


def test_a_central_section_that_does_not_say_its_lifetimes_is_not_assembled(
    tmp_path: Path,
) -> None:
    ls = Detector("ATLAS18LS")
    read = _fake_read(section_solve_device(ls.device_dict), ls.definition_path)
    del read["attributes"]["srh_lifetime"]  # as a node solved with the former lifetimes
    settings = {"voltage": ls.voltage, "irradiation_flux": ls.irradiation_flux}
    (tmp_path / "node.json").write_text(
        json.dumps({"inputs": {"read": read, "settings": settings}})
    )

    with pytest.raises(
        ValueError, match="incompatible central field: models or lifetimes not recorded"
    ):
        AssembledField.from_central_section(ls, tmp_path)


@pytest.mark.parametrize("nominal", [True, False])
def test_ls_reports_the_missing_dimensions_on_the_queried_side(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, nominal: bool
) -> None:
    raw = device_json("ATLAS18LS")
    if not nominal:
        raw["layout"]["inter_row_regions"][0]["kind"] = "unresolved"
    ls = Detector("ATLAS18LS", raw)
    section = section_solve_device(ls.device_dict)
    inputs = {
        "read": _fake_read(section, ls.definition_path),
        "settings": {"voltage": ls.voltage, "irradiation_flux": ls.irradiation_flux},
    }
    (tmp_path / "node.json").write_text(json.dumps({"inputs": inputs}))
    base = Mock(axes=("z", "x"))
    base.with_placement.side_effect = lambda p: Mock(
        placement=p, axes=base.axes, voltage=ls.voltage
    )
    monkeypatch.setattr(
        "raser.core.field.devsim_field.DevsimField", Mock(return_value=base)
    )
    field = AssembledField.from_central_section(ls, tmp_path)
    missing = [(450.0, "1A"), (97171.0, "2B"), (48810.5, "1B/2A")]
    for y, end in [
        (12540.125, "1A"),
        (85000, "2B"),
        (30000, "1B/2A"),
        (60000, "1B/2A"),
    ]:
        if nominal:
            assert field.section_at(49009.25, y, 12.25) == (
                "row1" if y < 48810.5 else "row2"
            )
        else:
            missing.append((y, end))
    for y, end in missing:
        with pytest.raises(OutsideSection, match=end) as exc:
            field.section_at(49009.25, y, 12.25)
        reason = str(exc.value)
        assert "Unno 2023 Sec. 2.1" in reason and "ATLAS18LS layout" in reason
        if end == "1B/2A":
            assert "implant gap" in reason and "near and far AC pad" in reason
        else:
            assert "1B/2A" not in reason and "strip end to the nearest AC pad" in reason
    assert field.section_at(49009.25, 24630.25, 12.25) == "row1"
    assert field.section_at(49009.25, 72990.75, 12.25) == "row2"


def test_single_row_uses_the_saved_dc_and_weighting_diagonals(tmp_path: Path) -> None:
    # A cell inside the first pitch. Different diagonals produce different
    # piecewise-linear potentials even though every nodal value agrees.
    d = Detector("ITk-Si-strip")
    points = np.array([[0, 0], [0, 1], [1, 0], [1, 1]]) * 1e-4
    rising = [[0, 1, 3], [0, 2, 3]]
    falling = [[0, 1, 2], [1, 2, 3]]
    (tmp_path / "node.json").write_text(json.dumps({"axes": ["z", "x"]}))
    (tmp_path / "weightingfield/top").mkdir(parents=True)
    for dc, wf, v, w, field in [
        (rising, falling, 0.25, 0, (-1e4, 0, 0)),
        (falling, rising, 0, 0.25, (0, 0, 0)),
    ]:
        for filename in (
            "Potential_-500V",
            "TrappingRate_n_-500V",
            "TrappingRate_p_-500V",
            "Conductive_-500V",
            "NetDoping_0V",
            "weightingfield/top/Potential_-500V",
        ):
            data: dict[str, Any] = dict(
                points=points,
                values=[0, 0, 0, 1],
                metadata=dict(dimension=2, triangles=wf if "/" in filename else dc),
            )
            (tmp_path / f"{filename}.pkl").write_bytes(pickle.dumps(data))
        f = DevsimField(
            d.device, d.voltage, d.read_out_contact, field_directory=tmp_path
        )
        pt = (0.25, 0, 0.5)
        assert f.get_potential(*pt) == pytest.approx(v)
        assert f.get_doping(*pt) == pytest.approx(v)
        assert f.get_trap_e(*pt) == pytest.approx(v)
        assert f.get_trap_h(*pt) == pytest.approx(v)
        assert f.get_e_field(*pt) == pytest.approx(field)
        assert f.get_w_p(*pt, 0) == pytest.approx(w)
        (segment,) = f.field_segments(pt, (0.375, 0, 0.5))
        assert segment[2] == pytest.approx(field)
        assert f.conductive_cells is f._potential_triangles

    data["metadata"]["triangles"] = [[0, 1, -1]]
    (tmp_path / "Potential_-500V.pkl").write_bytes(pickle.dumps(data))
    with pytest.raises(ValueError, match="triangles"):
        DevsimField(d.device, d.voltage, d.read_out_contact, field_directory=tmp_path)


def _check_periodic_nodes(
    points_cm: np.ndarray, volts: np.ndarray, pitch_um: float
) -> None:
    # Compare the two boundary columns at every actual mesh depth before
    # interpolation. Agreement across two views of one node cannot test this.
    z, x = points_cm.T * 1e4
    grid = np.unique(x)
    np.testing.assert_allclose(grid[[0, -1]], [0, pitch_um], rtol=0, atol=1e-10)
    left, right = [np.flatnonzero(x == side) for side in (grid[0], grid[-1])]
    left, right = [side[np.argsort(z[side])] for side in (left, right)]
    np.testing.assert_array_equal(z[left], np.unique(z))
    np.testing.assert_array_equal(z[right], np.unique(z))
    assert np.all(np.isfinite(volts))
    np.testing.assert_allclose(volts[left], volts[right], rtol=0, atol=1e-6)
    np.testing.assert_allclose(grid, pitch_um - grid[::-1], rtol=0, atol=1e-10)


@pytest.mark.devsim
@pytest.mark.parametrize("name", ["ATLAS18SS", "ATLAS18LS", "ITk-Si-strip"])
def test_silicon_triangles_and_contacts_match_their_reflection(name: str) -> None:
    import devsim

    from raser.core.field.create_mesh import DevsimMesh

    d = Detector(name)
    mesh = DevsimMesh(d, {"weightfield": False})
    mesh.mesh_define(write=False)
    try:
        region = {"device": d.device, "region": d.region}
        assert devsim.get_material(**region) == "Silicon"
        z, x = [
            np.asarray(devsim.get_node_model_values(**region, name=axis)) * 1e4
            for axis in "xy"
        ]
        by_point = {(round(a, 7), round(b, 7)): i for i, (a, b) in enumerate(zip(z, x))}
        assert len(by_point) == len(x)
        mirror = np.array(
            [by_point[round(a, 7), round(d.p_x - b, 7)] for a, b in zip(z, x)]
        )
        triangles = np.array(devsim.get_element_node_list(**region))
        reader = strip_triangles(np.column_stack((z, x)) * 1e-4)
        assert set(map(tuple, np.sort(triangles))) == set(map(tuple, np.sort(reader)))
        assert set(map(tuple, np.sort(triangles))) == set(
            map(tuple, np.sort(mirror[triangles]))
        )
        for contact, span in [("top", (29.75, 45.75)), ("bot", (0.0, 75.5))]:
            nodes = np.unique(devsim.get_element_node_list(**region, contact=contact))
            assert set(nodes) == set(mirror[nodes])
            assert (x[nodes].min(), x[nodes].max()) == pytest.approx(span)
    finally:
        devsim.delete_device(device=d.device)
        devsim.delete_mesh(mesh=d.device)


@pytest.mark.devsim
def test_real_devsim_single_row_pitch_and_weighting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path))
    monkeypatch.setattr(workflow, "_commit", lambda: "devsim_strip_test")
    d = Detector("ITk-Si-strip")
    field_stage.solve(_parsed(d.device_dict, "-bias", "-500", "-iv", "-wf"))
    f = current_stage.solved(d, {**_parsed(d.device_dict), "field.mode": "full"})
    _check_periodic_nodes(f.potential_points, f.potential_values, d.p_x)
    node = tmp_path / "field/points/voltage_-500"
    for directory, read in (
        (node, f.Potential),
        (node / "weightingfield/top", f.WeightingPotential[0]),
    ):
        data = pickle.loads((directory / "Potential_-500V.pkl").read_bytes())
        cells = data["metadata"]["triangles"]
        centers = np.asarray(data["points"])[cells].mean(axis=1)
        expected = np.asarray(data["values"])[cells].mean(axis=1)
        np.testing.assert_allclose(read(*centers.T), expected, atol=1e-10, rtol=0)

    left, right = [
        (np.nextafter(48395.5, side), 24000, 12.25) for side in (-np.inf, np.inf)
    ]
    assert abs(f.get_potential(*left) - f.get_potential(*right)) < 1e-6
    ex, ey, ez = f.get_e_field(*left)
    assert ex > 100 and ey == 0 and ez > 0
    assert f.get_e_field(*right) == pytest.approx((-ex, ey, ez), abs=1e-5)
    offset = ((640 - f.cells_either_side) * d.p_x, 0)
    w = f.get_w_p(*left, 0, offset)
    assert 0 < w < 1
    assert abs(w - f.get_w_p(*right, 0, offset)) < 1e-9


@pytest.mark.devsim
def test_real_devsim_central_section_reuse_bias_resolve_and_multirow_channels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path))
    monkeypatch.setattr(workflow, "_commit", lambda: "devsim_reuse_test")

    real_ramp_or_wf = field_stage._ramp_or_weighting
    actual_solves: list[tuple[str, float, bool]] = []

    def counting_ramp_or_wf(kwargs: dict[str, Any], cv: bool, wf: bool) -> None:
        actual_solves.append(
            (kwargs["det_name"], float(field_stage._bias(kwargs)), bool(wf))
        )
        real_ramp_or_wf(kwargs, cv, wf)

    monkeypatch.setattr(field_stage, "_ramp_or_weighting", counting_ramp_or_wf)

    ss_dict = device_json("ATLAS18SS")
    ls_dict = device_json("ATLAS18LS")

    # 1. Solve ATLAS18SS central section at -500 V (DC + weighting field)
    field_stage.solve(_parsed(ss_dict, "-bias", "-500", "-iv", "-wf"))
    solves_after_ss = len(actual_solves)
    assert solves_after_ss == 2  # 1 DC ramp + 1 weighting field
    node_500 = (tmp_path / "field" / "points" / "voltage_-500").resolve()

    # 2. Request ATLAS18LS at the exact same -500 V conditions -> 0 new solves
    field_stage.solve(_parsed(ls_dict, "-bias", "-500", "-iv", "-wf"))
    assert len(actual_solves) == solves_after_ss
    assert (tmp_path / "field" / "points" / "voltage_-500").resolve() == node_500

    # 3. Change effective bias to -300 V -> real re-solve with measurable change
    field_stage.solve(_parsed(ls_dict, "-bias", "-300", "-iv", "-wf"))
    assert len(actual_solves) == solves_after_ss + 2
    node_300 = (tmp_path / "field" / "points" / "voltage_-300").resolve()
    assert node_300 != node_500

    # 4. Assemble SS (4 rows) and LS (2 rows) on the reused -500 V node and check interface + mirror
    ss = Detector("ATLAS18SS")
    ls = Detector("ATLAS18LS")
    field_ss_500 = current_stage.solved(ss, {**_parsed(ss_dict), "field.mode": "full"})
    assert isinstance(field_ss_500, AssembledField)
    with pytest.raises(ValueError, match="temperature"):
        AssembledField.from_central_section(
            Detector("ATLAS18LS", {**ls_dict, "temperature": 253.15}), node_500
        )
    field_ls_500 = AssembledField.from_central_section(ls, node_500, -500.0)
    field_ls_300 = AssembledField.from_central_section(ls, node_300, -300.0)

    x_p = 655.0 + 640 * 75.5 + 34.25
    sample_points = [
        (x_p, 12540.125, 12.25),
        (x_p, 12540.125, 150.0),
        (x_p + 75.5, 12540.125, 50.0),
    ]
    # Compare equal transverse positions at each layout's own row midpoint.
    ls_points = [(x, 24630.25, z) for x, _, z in sample_points]
    wp = []
    for ss_point, ls_point in zip(sample_points, ls_points, strict=True):
        assert field_ss_500.get_potential(*ss_point) == field_ls_500.get_potential(
            *ls_point
        )
        assert field_ss_500.get_e_field(*ss_point) == field_ls_500.get_e_field(
            *ls_point
        )
        wp.append(field_ss_500.get_w_p(*ss_point, 640))
        assert wp[-1] == field_ls_500.get_w_p(*ls_point, 640)
    assert abs(np.diff(wp).sum() * 1000) > 0
    assert wp[0] > 0.5
    assert field_ss_500.get_w_p(*sample_points[0], 1920) == 0.0
    with pytest.raises(OutsideSection) as rail:
        field_ss_500.get_potential(x_p, 48810.5, 12.25)
    assert "1B/2A" not in str(rail.value)
    boundary = inter_row_regions(ls)[0]
    for field in (field_ls_500, field_ls_300):
        with pytest.raises(OutsideSection, match="1B/2A") as missing:
            field.get_potential(x_p, 48810.5, 12.25)
        assert boundary.provenance in str(missing.value)
        assert "Unno 2023 Sec. 2.1 does not specify" in str(missing.value)
        with pytest.raises(OutsideSection, match="1A") as outer:
            field.get_potential(x_p, 450.0, 12.25)
        assert field.get_potential(*sample_points[0]) == field.get_potential(
            *ls_points[0]
        )
        assert ls.device_dict["layout"]["outer_pad_provenance"] in str(outer.value)
        with pytest.raises(OutsideSection) as depth:
            field.get_potential(x_p, 24630.25, 310.0)
        assert boundary.provenance not in str(depth.value)
    with pytest.raises(ValueError, match="mirror symmetry"):
        AssembledField(
            "ATLAS18SS",
            [
                (
                    "row1",
                    field_ss_500._base.with_placement(
                        Placement(("z", "x"), mirrored=("x",))
                    ),
                )
            ],
        )

    # Verify -300 V vs -500 V produces a genuine physical field change
    v_500 = float(field_ls_500.get_potential(x_p, 24630.25, 150.0))
    v_300 = float(field_ls_300.get_potential(x_p, 24630.25, 150.0))
    # Irradiated silicon has a weak midplane field. Compare the strong
    # front field at the actual injection point as well as the midplane.
    ez_500 = float(field_ls_500.get_e_field(*ls_points[0])[2])
    ez_300 = float(field_ls_300.get_e_field(*ls_points[0])[2])
    assert (
        field_ls_500.get_e_field(*ls_points[1])[2]
        > field_ls_300.get_e_field(*ls_points[1])[2]
        > 0
    )
    assert abs(v_500 - v_300) / (150.0e-4) > 1000.0
    assert abs(v_500 - v_300) > 50.0
    assert abs(ez_500) > abs(ez_300) + 1000.0

    edge = 655.0 + 641 * 75.5
    left = (np.nextafter(edge, -np.inf), 24630.25, 12.25)
    right = (np.nextafter(edge, np.inf), 24630.25, 12.25)
    for field in (field_ls_500, field_ls_300):
        _check_periodic_nodes(
            field._base.potential_points, field._base.potential_values, ls.p_x
        )
        assert abs(field.get_w_p(*left, 640) - field.get_w_p(*right, 640)) < 1e-9
        assert abs(field.get_potential(*left) - field.get_potential(*right)) < 1e-6
        assert field.get_e_field(*left)[1] == field.get_e_field(*right)[1] == 0
        ex_left, _, ez_left = field.get_e_field(*left)
        ex_right, _, ez_right = field.get_e_field(*right)
        assert ex_left > 100.0
        assert ex_left == pytest.approx(-ex_right, abs=1e-5)
        assert ez_left == pytest.approx(ez_right, abs=1e-5)
        start, end = ls_points[0], ls_points[2]
        delta_cm = np.subtract(end, start) * 1e-4
        integral = 0.0
        for a, b, start_field, end_field in field.field_segments(start, end):
            assert start_field == pytest.approx(end_field, abs=1e-12)
            integral += (b - a) * sum(start_field * delta_cm)
        drop = field.get_potential(*start) - field.get_potential(*end)
        assert integral == pytest.approx(drop, abs=1e-6)

    # Verify mirrored section flips normal E_x while keeping scalar V and tangential E_z
    unmirrored = field_ss_500._base.with_placement(
        Placement(("z", "x"), reference_um=(1000.0, 0.0, 0.0), origin_cm=(0.0, 0.0))
    )
    mirrored = field_ss_500._base.with_placement(
        Placement(
            ("z", "x"),
            reference_um=(1000.0, 0.0, 0.0),
            origin_cm=(0.0, 75.5e-4),
            mirrored=("x",),
        )
    )
    # 20.25 um into unmirrored section equals 55.25 um into mirrored section
    # (u_x = 75.5 - 55.25 = 20.25 um). The mesh has a node line at u_x = 20 um,
    # across which the cell E_x jumps; a point inside one cell compares one field.
    e_raw = unmirrored.get_e_field(1020.25, 12540.125, 12.25)
    e_mir = mirrored.get_e_field(1055.25, 12540.125, 12.25)
    assert abs(e_raw[0]) > 100.0
    assert float(mirrored.get_potential(1055.25, 12540.125, 12.25)) == pytest.approx(
        float(unmirrored.get_potential(1020.25, 12540.125, 12.25)), rel=1e-12
    )
    assert e_mir[0] == pytest.approx(-e_raw[0], rel=1e-12)
    assert e_mir[2] == pytest.approx(e_raw[2], rel=1e-12)

    # Verify 305 um central field boundary rejects z = 310 um inside 320 um physical die
    with pytest.raises(OutsideSection):
        field_ss_500.get_potential(x_p, 12540.125, 310.0)
    with pytest.raises(OutsideSection):
        field_ss_500.get_potential(617.25, 12540.125, 12.25)

    # 5. Real CalCurrent induced-charge channel ownership across SS rows & LS rows
    e_q = 1.602176634e-19
    cur_ss_r1 = CalCurrent(
        ss,
        field_ss_500,
        [1000.0],
        [[x_p, 12540.125, 12.25, 0.0]],
        diffusion=False,
    )
    cur_ss_r3 = CalCurrent(
        ss,
        field_ss_500,
        [1000.0],
        [[x_p, 60900.625, 12.25, 0.0]],
        diffusion=False,
    )
    cur_ls_r2 = CalCurrent(
        ls,
        field_ls_500,
        [1000.0],
        [[x_p, 72990.75, 12.25, 0.0]],
        diffusion=False,
    )
    cur_ls_r2_300 = CalCurrent(
        ls,
        field_ls_300,
        [1000.0],
        [[x_p, 72990.75, 12.25, 0.0]],
        diffusion=False,
    )

    q_ss_r1 = cur_ss_r1.charge[channel_index(640, 0, ss)] / e_q
    q_ss_r3 = cur_ss_r3.charge[channel_index(640, 2, ss)] / e_q
    q_ls_r2 = cur_ls_r2.charge[channel_index(640, 1, ls)] / e_q
    q_ls_r2_300 = cur_ls_r2_300.charge[channel_index(640, 1, ls)] / e_q

    assert cur_ss_r1.electrodes[channel_index(640, 0, ss)] == "row1_top641"
    assert cur_ss_r3.electrodes[channel_index(640, 2, ss)] == "row3_top641"
    assert cur_ls_r2.electrodes[channel_index(640, 1, ls)] == "row2_top641"
    # Reused central section gives identical induced charge across SS rows and LS rows
    assert q_ss_r1 == pytest.approx(q_ss_r3, rel=1e-12)
    assert q_ss_r1 == pytest.approx(q_ls_r2, rel=1e-12)
    # Other rows receive exactly 0 charge
    assert cur_ss_r1.charge[1280:].sum() == 0.0
    assert cur_ss_r3.charge[:2560].sum() == 0.0
    assert cur_ls_r2.charge[:1280].sum() == 0.0
    # Persist the same no-diffusion event instead of generating a new track.
    ls_h5 = tmp_path / "ls.h5"
    with CurrentsWriter(ls_h5, cur_ls_r2.electrodes, cur_ls_r2.t_bin) as writer:
        writer.append_sparse(sparse_event(0, cur_ls_r2))
    saved = read_sparse_charges(ls_h5)
    assert saved.electrodes == channel_names(ls)
    ls_event = saved.events[0]
    assert ls_event.index[np.argmax(abs(ls_event.charge))] == 1920
    assert np.all(ls_event.index // 1280 == 1)
    # Changing effective bias from -500 V to -300 V measurably changes collected charge (more trapping at lower field)
    assert abs(q_ls_r2_300) < abs(q_ls_r2) - 5.0

    # The stage writes exactly the same names. A deposition behind the field
    # is included in the event total but contributes no drift.
    h5 = tmp_path / "current.h5"
    event = EventDeposits(
        0,
        [ss.det_name] * 2,
        [x_p] * 2,
        [60900.625] * 2,
        [12.25, 310.0],
        [0.0] * 2,
        [1000.0 * pair_energy_ev(ss.material) * 1e-6] * 2,
        [1000.0] * 2,
    )
    write_induced_currents(None, h5, ss, field_ss_500, events=[event], seed=1)
    sparse = read_sparse_charges(h5)
    assert sparse.electrodes == channel_names(ss)
    assert sparse.events[0].pairs == 2000
    assert sparse.events[0].sensitive_pairs == 1000
    assert 3200 in sparse.events[0].index
    assert np.all(sparse.events[0].index // 1280 == 2)
    row, solved, layers = field_circuit(node_500, ss)
    names = channel_names(ss)
    part = part_of_row(ss, names, names[1279:1281], 1, solved, row, layers)
    assert any("Crow1_top1279_row1_top1280 " in line for line in part.lines)
    assert not any("row1_top1280_row2_top1" in line for line in part.lines)

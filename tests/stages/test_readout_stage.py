import json
import shutil
from pathlib import Path

import numpy as np
import pytest

from raser.cli.raser import main
from raser.core.current.currents import EventCurrents
from raser.core.current.currents import append_currents
from raser.core.device.build_device import device_file
from raser.core.field.assets import field_pickle_path
from raser.core.readout import draw_chain
from raser.core.readout.circuit import amplifier_overrides
from raser.core.readout.circuit import named_chain
from raser.core.readout.circuit import read_afe
from raser.core.readout.waveforms import read_circuit_values
from raser.core.readout.waveforms import read_waveforms
from raser.lifecycle import workflow as workflow_module
from raser.lifecycle.slices import Slice
from raser.lifecycle.workflow import Workflow
from raser.lifecycle.workflow import execute
from raser.stages import readout
from raser.stages.readout import waveforms, window_lengths
from raser.supports.paths import component_path
from raser.supports.paths import project_root_context

pytestmark = pytest.mark.ngspice


DT_S = 20e-12


def _resistive_strips(tmp_path):
    """Arguments of the slice for 20 RC nodes of 10 um under 1 kOhm a square,
    strips 1000 um long on the RC nodes 2 to 4 and 15 to 17 (from 0), and a
    currents file with 1 fC on the RC node 7, node8 by its name, 25 um from the
    edge of the left strip and 75 um from that of the right one."""
    device = json.loads(device_file("SiC_DC-RSD_strip").read_text(encoding="utf-8"))
    device.update(
        {
            "read_ele_num": 20,
            "read_out_contact": [{"x_span": 0, "y_span": 0, "name": "node"}],
            "p_x": 10,
            "l_y": 1000,
            "capacitance_pF": 0.0123,
            "resistive_layer": {
                "sheet_resistance": 1000.0,
                "strips": {"left": [2, 4], "right": [15, 17]},
            },
        }
    )
    current = np.zeros((20, 1000))
    current[7, :10] = 1e-15 / (10 * DT_S)
    append_currents(
        tmp_path / "current.h5",
        [f"node{k}" for k in range(1, 21)],
        DT_S,
        EventCurrents(0, 0.0, current, current.sum(axis=1) * DT_S, 0.0),
    )
    return {
        "det_name": "SiC_DC-RSD_strip",
        "_files": {"device": device},
        "_node_paths": {"current": tmp_path, "readout": tmp_path},
        "amplifier": "Termination50",
        "pre_window_ns": 0.0,
        "max_post_window_ns": 100.0,
    }


def _field_gives(monkeypatch, solved_f=None, undepleted=None):
    """The field of the device gives the capacitance solved_f [F] of the whole
    device and the undepleted layer (ohm, farad), None where it gives none."""
    monkeypatch.setattr(readout, "folder_of", lambda kwargs: Path("field-node"))
    monkeypatch.setattr(
        readout, "field_circuit", lambda *_: (None, solved_f, undepleted)
    )


def test_currents_on_the_rc_nodes_of_a_resistive_layer_come_out_on_its_strips(
    tmp_path, monkeypatch
):
    _field_gives(monkeypatch)
    # each strip on its 50 Ohm
    waveforms(_resistive_strips(tmp_path))

    record = read_waveforms(tmp_path / "readout.h5")
    assert record.electrodes == ["left", "right"]
    # the RC nodes lie below the electrode on 740 V: they collect holes
    assert record.pulse_edge == ["rising", "rising"]
    charge_fc = record.events[0].voltage.sum(axis=1) * DT_S / 50.0 * 1e15
    left_ohm, right_ohm = 25 + 50.0, 75 + 50.0
    assert charge_fc == pytest.approx(
        [right_ohm / (left_ohm + right_ohm), left_ohm / (left_ohm + right_ohm)],
        rel=0.01,
    )


def test_sheet_resistance_given_to_the_slice_takes_the_place_of_the_device_file(
    tmp_path, monkeypatch
):
    _field_gives(monkeypatch)
    # the same hit, the layer at 4 kOhm a square instead of the 1 kOhm of the
    # file: 100 and 300 Ohm of layer to the two strips
    kwargs = _resistive_strips(tmp_path)
    kwargs["sheet_resistance"] = 4000.0

    waveforms(kwargs)

    record = read_waveforms(tmp_path / "readout.h5")
    charge_fc = record.events[0].voltage.sum(axis=1) * DT_S / 50.0 * 1e15
    left_ohm, right_ohm = 100 + 50.0, 300 + 50.0
    assert charge_fc == pytest.approx(
        [right_ohm / (left_ohm + right_ohm), left_ohm / (left_ohm + right_ohm)],
        rel=0.01,
    )
    assert read_circuit_values(tmp_path / "readout.h5")["sheet_resistance"] == {
        "ohm": 4000.0,
        "from": "chosen",
    }


def test_sheet_resistance_for_a_device_without_a_resistive_layer_is_refused(
    tmp_path,
):
    kwargs = _resistive_strips(tmp_path)
    kwargs["_files"]["device"].pop("resistive_layer")
    kwargs["sheet_resistance"] = 4000.0

    with pytest.raises(ValueError, match="no resistive layer"):
        waveforms(kwargs)


def test_a_resistive_layer_device_is_read_out_through_the_undepleted_layer_of_its_field(
    tmp_path, monkeypatch
):
    # the field leaves 1 kOhm and 1 pF undepleted: they are recorded as of
    # the field. The undepleted layer holds charge back and gives it out
    # again, so the 1 fC the two strips collect is the same with and without
    # it (20 ns of currents against about 1.3 ns of 1 kOhm on 1.25 pF)
    charge_fc = {}
    for name, undepleted in {"bare": None, "layer": (1000.0, 1e-12)}.items():
        folder = tmp_path / name
        folder.mkdir()
        _field_gives(monkeypatch, undepleted=undepleted)
        waveforms(_resistive_strips(folder))
        voltage = read_waveforms(folder / "readout.h5").events[0].voltage
        charge_fc[name] = voltage.sum() * DT_S / 50.0 * 1e15
        if undepleted is not None:
            assert read_circuit_values(folder / "readout.h5")["undepleted_layer"] == {
                "ohm": 1000.0,
                "farad": pytest.approx(1e-12, rel=1e-12, abs=0),
                "from": "field",
            }

    assert charge_fc["bare"] == pytest.approx(1.0, rel=0.02)
    assert charge_fc["layer"] == pytest.approx(charge_fc["bare"], rel=0.02)


def test_a_resistive_layer_device_without_a_measured_capacitance_takes_its_share_of_the_field_one(
    tmp_path, monkeypatch
):
    # the field solved 2 pF for the whole device at its bias; an RC node is
    # p_x / l_x of it, 10 um of the 200 um the 20 nodes of 10 um make
    kwargs = _resistive_strips(tmp_path)
    kwargs["_files"]["device"].pop("capacitance_pF")
    kwargs["_files"]["device"]["l_x"] = 200
    _field_gives(monkeypatch, solved_f=2e-12)

    waveforms(kwargs)

    assert read_circuit_values(tmp_path / "readout.h5")["rc_node_capacitance"] == {
        "farad": pytest.approx(2e-12 * 10 / 200, rel=1e-12, abs=0),
        "from": "field",
    }


def test_a_planar_device_not_fully_depleted_is_read_out_through_its_undepleted_bulk(
    tmp_path, monkeypatch
):
    # HPK-Si-PiN at 100 V with 10 um undepleted, as its field gives it: the
    # circuit of the device gets the R and C of that bulk for its area, 556
    # Ohm and 4.4 pF. All of 1 fC still leaves through the 50 Ohm, but held
    # back: on average after 2.2 ns, where the depleted device alone, 3.56
    # pF on 50 Ohm, lets it out after 0.26 ns
    field = tmp_path / "field"
    field.mkdir()
    (field / "node.json").write_text(
        json.dumps(
            {
                "files": {"device": {"det_name": "HPK-Si-PiN", "area_factor": 0.0169}},
                "solved": {"undepleted": [100.0]},
            }
        )
    )
    (field / "100.0V.undepleted.json").write_text(
        json.dumps(
            {
                "undepleted_width_um": 10.0,
                "specific_resistance_ohm_cm2": 9.4,
                "specific_capacitance_pF": 262.0,
            }
        )
    )
    monkeypatch.setattr(readout, "folder_of", lambda kwargs: field)
    device = json.loads(device_file("HPK-Si-PiN").read_text(encoding="utf-8"))
    device["bias"] = {"electrode": "top", "voltage": 100.0}
    current = np.zeros((1, 2000))
    current[0, :10] = 1e-15 / (10 * DT_S)
    append_currents(
        tmp_path / "current.h5",
        ["top"],
        DT_S,
        EventCurrents(0, 0.0, current, current.sum(axis=1) * DT_S, 0.0),
    )

    waveforms(
        {
            "det_name": "HPK-Si-PiN",
            "_files": {"device": device},
            "_node_paths": {"current": tmp_path, "readout": tmp_path},
            "amplifier": "Termination50",
            "pre_window_ns": 0.0,
            "max_post_window_ns": 100.0,
        }
    )

    assert read_circuit_values(tmp_path / "readout.h5")["undepleted_layer"] == {
        "ohm": pytest.approx(9.4 / 0.0169, rel=1e-12),
        "farad": pytest.approx(262.0e-12 * 0.0169, rel=1e-12, abs=0),
        "from": "field",
    }
    voltage = read_waveforms(tmp_path / "readout.h5").events[0].voltage[0]
    times = (np.arange(voltage.size) + 0.5) * DT_S
    assert voltage.sum() * DT_S / 50.0 * 1e15 == pytest.approx(1.0, rel=0.01)
    assert np.sum(times * voltage) / np.sum(voltage) > 1.5e-9


def test_a_row_of_strips_is_read_out_through_the_capacitances_its_field_stored(
    tmp_path, monkeypatch
):
    # four strips 5 mm long of ITk-Si-strip, 1 pF per cm in all, 0.5 pF per cm
    # to the two nearest together: 0.125 pF between neighbours
    field = tmp_path / "field"
    device = json.loads(device_file("ITk-Si-strip").read_text(encoding="utf-8"))
    device.update({"read_ele_num": 4, "l_y": 5000})
    stored = field_pickle_path(
        field / "weightingfield" / "top", "Capacitance", device["bias"]["voltage"]
    ).with_suffix(".json")
    stored.parent.mkdir(parents=True)
    stored.write_text(
        json.dumps(
            {
                "unit": "F/cm",
                "of": "top",
                "total": 1.0e-12,
                "to": {"neighbour1": 0.5e-12, "bot": 0.5e-12},
                "neighbours_coupled": 1,
            }
        )
    )
    # fully depleted at its bias
    bias_v = float(device["bias"]["voltage"])
    (field / "node.json").write_text(
        json.dumps(
            {
                "files": {"device": {"det_name": "ITk-Si-strip"}},
                "solved": {"undepleted": [bias_v]},
            }
        )
    )
    (field / f"{bias_v}V.undepleted.json").write_text(
        json.dumps({"undepleted_width_um": 0.0})
    )
    monkeypatch.setattr(readout, "folder_of", lambda kwargs: field)
    # 1 fC on the second strip
    current = np.zeros((4, 200))
    current[1, :10] = 1e-15 / (10 * DT_S)
    append_currents(
        tmp_path / "current.h5",
        [f"top{k}" for k in range(1, 5)],
        DT_S,
        EventCurrents(0, 0.0, current, current.sum(axis=1) * DT_S, 0.0),
    )

    waveforms(
        {
            "det_name": "ITk-Si-strip",
            "_files": {"device": device},
            "_node_paths": {"current": tmp_path, "readout": tmp_path},
            "amplifier": "Termination50",
            "pre_window_ns": 0.0,
            "max_post_window_ns": 100.0,
        }
    )

    values = read_circuit_values(tmp_path / "readout.h5")
    assert values["between_electrodes"] == {
        "farad": [pytest.approx(0.125e-12, rel=1e-12, abs=0)],
        "from": "field",
    }
    assert values["junction_capacitance"] == {
        "farad": {
            f"top{k}": pytest.approx(0.5e-12, rel=1e-12, abs=0)
            for k in range(1, 5)
        },
        "from": "field",
    }
    # the neighbours see it through the capacitances between the strips
    voltage = read_waveforms(tmp_path / "readout.h5").events[0].voltage
    peaks = np.abs(voltage).max(axis=1)
    assert peaks[0] > 0.05 * peaks[1] and peaks[2] > 0.05 * peaks[1]


def test_a_device_without_a_measured_capacitance_takes_the_one_its_field_solved(
    tmp_path, monkeypatch
):
    # HPK-Si-PiN with its weighting field solved at
    # 200 V with 1000 pF per cm^2 on 0.0169 cm^2: 16.9 pF. 1 fC in 50 ps on 50 Ohm, far
    # quicker than the 0.85 ns of 50 Ohm on 16.9 pF: the peak is Q / C
    field = tmp_path / "field"
    field.mkdir()
    (field / "node.json").write_text(
        json.dumps(
            {
                "files": {"device": {"det_name": "HPK-Si-PiN", "area_factor": 0.0169}},
                "solved": {"undepleted": [200.0], "weighting": [200.0]},
            }
        )
    )
    (field / "200.0V.undepleted.json").write_text(
        json.dumps({"undepleted_width_um": 0.0})
    )
    (field / "weightingfield" / "top").mkdir(parents=True)
    (field / "weightingfield" / "top" / "Capacitance_200V.json").write_text(
        json.dumps(
            {
                "unit": "F/cm^2",
                "of": "top",
                "total": 1000.0e-12,
                "to": {"bot": 1000.0e-12},
            }
        )
    )
    monkeypatch.setattr(readout, "folder_of", lambda kwargs: field)
    device = json.loads(device_file("HPK-Si-PiN").read_text(encoding="utf-8"))
    assert "capacitance_pF" not in device
    dt = 5e-12
    current = np.zeros((1, 400))
    current[0, :10] = -1e-15 / (10 * dt)
    append_currents(
        tmp_path / "current.h5",
        ["top"],
        dt,
        EventCurrents(0, 0.0, current, current.sum(axis=1) * dt, 0.0),
    )

    waveforms(
        {
            "det_name": "HPK-Si-PiN",
            "_files": {"device": device},
            "_node_paths": {"current": tmp_path, "readout": tmp_path},
            "amplifier": "Termination50",
            "pre_window_ns": 0.0,
            "max_post_window_ns": 100.0,
        }
    )

    voltage = read_waveforms(tmp_path / "readout.h5").events[0].voltage[0]
    assert -voltage.min() == pytest.approx(1e-15 / 16.9e-12, rel=0.1)


@pytest.mark.parametrize(
    "key, value, message",
    [
        ("pre_window_ns", None, "readout.pre_window_ns is missing"),
        ("max_post_window_ns", None, "readout.max_post_window_ns is missing"),
        ("pre_window_ns", -1.0, "readout.pre_window_ns must be a finite non-negative number in ns, not -1.0"),
        ("pre_window_ns", float("nan"), "readout.pre_window_ns must be a finite non-negative number in ns, not nan"),
        ("pre_window_ns", "15", "readout.pre_window_ns must be a finite non-negative number in ns, not 15"),
        ("max_post_window_ns", 0.0, "readout.max_post_window_ns must be a positive finite number in ns, not 0.0"),
        ("max_post_window_ns", float("inf"), "readout.max_post_window_ns must be a positive finite number in ns, not inf"),
    ],
)
def test_window_keys_outside_their_range_are_refused(key, value, message):
    kwargs = {"pre_window_ns": 15.0, "max_post_window_ns": 1000.0, key: value}

    with pytest.raises(ValueError, match=message):
        window_lengths(kwargs)


def test_window_keys_in_their_range_are_taken_in_ns():
    assert window_lengths({"pre_window_ns": 0, "max_post_window_ns": 5}) == (0.0, 5.0)


def test_runtime_waveforms_writes_1to1_circuit_plots_for_planar_and_resistive_devices(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1) Resistive-layer device gets schematic, impulse_response (+ device),
    #    network_layout, and network_schematic in <readout_node>/plots/
    res_dir = tmp_path / "resistive"
    res_dir.mkdir()
    _field_gives(monkeypatch)
    waveforms(_resistive_strips(res_dir))
    res_plots = res_dir / "plots"
    for name in (
        "schematic.png",
        "schematic.pdf",
        "impulse_response.png",
        "impulse_response.pdf",
        "impulse_response_SiC_DC-RSD_strip.png",
        "impulse_response_SiC_DC-RSD_strip.pdf",
        "network_layout.png",
        "network_layout.pdf",
        "network_schematic.png",
    ):
        assert (res_plots / name).is_file()
        assert (res_plots / name).stat().st_size > 0

    # 2) Regular planar device gets schematic and impulse_response (+ device), no network_*
    pin_dir = tmp_path / "planar"
    pin_dir.mkdir()
    device = json.loads(device_file("HPK-Si-PiN").read_text(encoding="utf-8"))
    current = np.zeros((1, 200))
    current[0, :10] = 1e-15 / (10 * DT_S)
    append_currents(
        pin_dir / "current.h5",
        ["top"],
        DT_S,
        EventCurrents(0, 0.0, current, current.sum(axis=1) * DT_S, 0.0),
    )
    waveforms(
        {
            "det_name": "HPK-Si-PiN",
            "_files": {"device": device},
            "_node_paths": {"current": str(pin_dir), "readout": str(pin_dir)},
            "amplifier": "Termination50",
            "pre_window_ns": 0.0,
            "max_post_window_ns": 100.0,
        }
    )
    pin_plots = pin_dir / "plots"
    for name in (
        "schematic.png",
        "schematic.pdf",
        "impulse_response.png",
        "impulse_response.pdf",
        "impulse_response_HPK-Si-PiN.png",
        "impulse_response_HPK-Si-PiN.pdf",
    ):
        assert (pin_plots / name).is_file()
        assert (pin_plots / name).stat().st_size > 0
    assert not (pin_plots / "network_layout.png").exists()


def test_runtime_cflm_24_pads_reuses_single_impulse_response_via_job_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Across 24 pads sharing one amplifier chain and capacitance in a single job,
    _job_cache runs ngspice 1 fC impulse response and schematic rendering once
    (not 24 times) and writes byte-identical figures into every pad node."""
    _field_gives(monkeypatch)
    device = json.loads(device_file("NJU-PiN").read_text(encoding="utf-8"))
    pads = [f"pad_{i:02d}" for i in range(24)]
    current = np.zeros((1, 100))
    current[0, :5] = 1e-15 / (5 * DT_S)

    node_paths: dict[str, str] = {}
    for pad in pads:
        cur_dir = tmp_path / f"current.{pad}"
        rdo_dir = tmp_path / f"readout.{pad}"
        cur_dir.mkdir()
        rdo_dir.mkdir()
        append_currents(
            cur_dir / f"current.{pad}.h5",
            ["top"],
            DT_S,
            EventCurrents(0, 0.0, current, current.sum(axis=1) * DT_S, 0.0),
        )
        node_paths[f"current.{pad}"] = str(cur_dir)
        node_paths[f"readout.{pad}"] = str(rdo_dir)

    schem_calls = 0
    ir_calls = 0
    orig_schem = draw_chain.schematic
    orig_ir = draw_chain.impulse_responses

    def spy_schem(*args, **kwargs):
        nonlocal schem_calls
        schem_calls += 1
        return orig_schem(*args, **kwargs)

    def spy_ir(*args, **kwargs):
        nonlocal ir_calls
        ir_calls += 1
        return orig_ir(*args, **kwargs)

    monkeypatch.setattr(draw_chain, "schematic", spy_schem)
    monkeypatch.setattr(draw_chain, "impulse_responses", spy_ir)

    job_cache: dict[object, object] = {}
    for pad in pads:
        waveforms(
            {
                "det_name": "NJU-PiN",
                "_files": {"device": device},
                "_node_paths": node_paths,
                "_job_cache": job_cache,
                "amplifier": "Termination50",
                "pre_window_ns": 0.0,
                "max_post_window_ns": 100.0,
            },
            position=pad,
        )

    assert schem_calls == 1
    assert ir_calls == 1
    ref_schem = (tmp_path / "readout.pad_00" / "plots" / "schematic.png").read_bytes()
    ref_ir = (
        tmp_path / "readout.pad_00" / "plots" / "impulse_response_NJU-PiN.png"
    ).read_bytes()
    for pad in pads[1:]:
        pdir = tmp_path / f"readout.{pad}" / "plots"
        assert (pdir / "schematic.png").read_bytes() == ref_schem
        assert (pdir / "impulse_response_NJU-PiN.png").read_bytes() == ref_ir


def test_runtime_reuses_completed_afe_draw_node_read_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When matching ./afe/<chain>/nodes/<P[:12]>/ nodes already exist from --draw,
    runtime copies their figures read-only with zero extra draw_chain calls."""
    monkeypatch.chdir(tmp_path)
    _field_gives(monkeypatch)
    exp = tmp_path / "HPK-Si-PiN" / "signal"
    exp.mkdir(parents=True)
    (exp / "config.json").write_text(
        json.dumps(
            {
                "workflow": "signal",
                "device": "HPK-Si-PiN",
                "readout": {"amplifier": "Termination50"},
            }
        ),
        encoding="utf-8",
    )
    assert main(["readout", "--draw", "schematic", str(exp)]) == 0
    assert main(["readout", "--draw", "impulse_response", str(exp)]) == 0

    device = json.loads(device_file("HPK-Si-PiN").read_text(encoding="utf-8"))
    rdo_dir = tmp_path / "runtime_node"
    rdo_dir.mkdir()
    current = np.zeros((1, 100))
    current[0, :5] = 1e-15 / (5 * DT_S)
    append_currents(
        rdo_dir / "current.h5",
        ["top"],
        DT_S,
        EventCurrents(0, 0.0, current, current.sum(axis=1) * DT_S, 0.0),
    )
    monkeypatch.setattr(
        draw_chain,
        "schematic",
        lambda *a, **kw: pytest.fail("should reuse existing ./afe schematic node"),
    )
    monkeypatch.setattr(
        draw_chain,
        "impulse_responses",
        lambda *a, **kw: pytest.fail("should reuse existing ./afe impulse_response node"),
    )
    waveforms(
        {
            "det_name": "HPK-Si-PiN",
            "_files": {"device": device},
            "_node_paths": {"current": str(rdo_dir), "readout": str(rdo_dir)},
            "amplifier": "Termination50",
            "pre_window_ns": 0.0,
            "max_post_window_ns": 100.0,
        }
    )
    assert (rdo_dir / "plots" / "schematic.png").is_file()
    assert (rdo_dir / "plots" / "impulse_response.png").is_file()
    assert (rdo_dir / "plots" / "impulse_response_HPK-Si-PiN.png").is_file()


def test_runtime_job_cache_handles_device_name_with_slash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _field_gives(monkeypatch)
    device = json.loads(device_file("HPK-Si-PiN").read_text(encoding="utf-8"))
    device["det_name"] = "HPK/Si-PiN"
    current = np.zeros((1, 100))
    current[0, :5] = 1e-15 / (5 * DT_S)
    node_paths: dict[str, str] = {}
    for slot in ("slot0", "slot1"):
        cdir = tmp_path / f"current.{slot}"
        rdir = tmp_path / f"readout.{slot}"
        cdir.mkdir()
        rdir.mkdir()
        append_currents(
            cdir / f"current.{slot}.h5",
            ["top"],
            DT_S,
            EventCurrents(0, 0.0, current, current.sum(axis=1) * DT_S, 0.0),
        )
        node_paths[f"current.{slot}"] = str(cdir)
        node_paths[f"readout.{slot}"] = str(rdir)

    job_cache: dict[object, object] = {}
    for slot in ("slot0", "slot1"):
        waveforms(
            {
                "det_name": "HPK-Si-PiN",
                "_files": {"device": device},
                "_node_paths": node_paths,
                "_job_cache": job_cache,
                "amplifier": "Termination50",
                "pre_window_ns": 0.0,
                "max_post_window_ns": 100.0,
            },
            position=slot,
        )

    p0 = tmp_path / "readout.slot0" / "plots" / "impulse_response_HPK_Si-PiN.png"
    p1 = tmp_path / "readout.slot1" / "plots" / "impulse_response_HPK_Si-PiN.png"
    assert p0.is_file()
    assert p1.is_file()
    assert p0.read_bytes() == p1.read_bytes()
    assert not any(p.is_dir() for p in p0.parent.iterdir())


def test_runtime_circuit_plots_rejects_cir_drift_against_snapshot_sha256(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _field_gives(monkeypatch)
    project = tmp_path / "proj"
    cir_path = project / "components" / "afe" / "Termination50.cir"
    cir_path.parent.mkdir(parents=True)
    orig_cir = component_path("afe", "Termination50.cir").read_text(encoding="utf-8")
    cir_path.write_text(
        orig_cir.replace("R1 in 0 50", "R1 in 0 67"), encoding="utf-8"
    )

    with project_root_context(project):
        chain_67 = named_chain("Termination50")
    afe_snapshot = {
        "name": "Termination50",
        "sha256": {"Termination50": "0" * 64},
        "stages": chain_67["stages"],
        "load": chain_67["load"],
    }
    device = json.loads(device_file("HPK-Si-PiN").read_text(encoding="utf-8"))
    current = np.zeros((1, 100))
    current[0, :5] = 1e-15 / (5 * DT_S)
    append_currents(
        tmp_path / "current.h5",
        ["top"],
        DT_S,
        EventCurrents(0, 0.0, current, current.sum(axis=1) * DT_S, 0.0),
    )

    with project_root_context(project):
        with pytest.raises(ValueError, match="changed on disk"):
            waveforms(
                {
                    "det_name": "HPK-Si-PiN",
                    "_files": {"device": device, "afe": afe_snapshot},
                    "_node_paths": {"current": str(tmp_path), "readout": str(tmp_path)},
                    "amplifier": "Termination50",
                    "pre_window_ns": 0.0,
                    "max_post_window_ns": 100.0,
                }
            )


def test_runtime_afe_node_lookup_requires_done_afe_stage_and_falls_back_on_concurrent_vanish(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    _field_gives(monkeypatch)
    exp = tmp_path / "HPK-Si-PiN" / "signal"
    exp.mkdir(parents=True)
    (exp / "config.json").write_text(
        json.dumps(
            {
                "workflow": "signal",
                "device": "HPK-Si-PiN",
                "readout": {"amplifier": "Termination50"},
            }
        ),
        encoding="utf-8",
    )
    assert main(["readout", "--draw", "schematic", str(exp)]) == 0
    assert main(["readout", "--draw", "impulse_response", str(exp)]) == 0

    afe_nodes = sorted((tmp_path / "afe" / "Termination50" / "nodes").iterdir())
    schem_node = next(
        p
        for p in afe_nodes
        if p.is_dir()
        and json.loads((p / "node.json").read_text(encoding="utf-8"))["inputs"]["mode"]
        == "schematic"
    )
    ir_node = next(
        p
        for p in afe_nodes
        if p.is_dir()
        and json.loads((p / "node.json").read_text(encoding="utf-8"))["inputs"]["mode"]
        == "impulse_response"
    )
    # Mark schematic node as non-done ("ended") and ir node as wrong stage ("other")
    s_rec = json.loads((schem_node / "node.json").read_text(encoding="utf-8"))
    s_rec["state"] = "ended"
    (schem_node / "node.json").write_text(json.dumps(s_rec), encoding="utf-8")
    i_rec = json.loads((ir_node / "node.json").read_text(encoding="utf-8"))
    i_rec["stage"] = "other"
    (ir_node / "node.json").write_text(json.dumps(i_rec), encoding="utf-8")

    device = json.loads(device_file("HPK-Si-PiN").read_text(encoding="utf-8"))
    rdo_dir = tmp_path / "runtime_fallback"
    rdo_dir.mkdir()
    current = np.zeros((1, 100))
    current[0, :5] = 1e-15 / (5 * DT_S)
    append_currents(
        rdo_dir / "current.h5",
        ["top"],
        DT_S,
        EventCurrents(0, 0.0, current, current.sum(axis=1) * DT_S, 0.0),
    )

    schem_calls = 0
    ir_calls = 0
    orig_schem = draw_chain.schematic
    orig_ir = draw_chain.impulse_responses

    def spy_schem(*args, **kwargs):
        nonlocal schem_calls
        schem_calls += 1
        return orig_schem(*args, **kwargs)

    def spy_ir(*args, **kwargs):
        nonlocal ir_calls
        ir_calls += 1
        return orig_ir(*args, **kwargs)

    monkeypatch.setattr(draw_chain, "schematic", spy_schem)
    monkeypatch.setattr(draw_chain, "impulse_responses", spy_ir)

    waveforms(
        {
            "det_name": "HPK-Si-PiN",
            "_files": {"device": device},
            "_node_paths": {"current": str(rdo_dir), "readout": str(rdo_dir)},
            "amplifier": "Termination50",
            "pre_window_ns": 0.0,
            "max_post_window_ns": 100.0,
        }
    )
    assert schem_calls == 1
    assert ir_calls == 1

    # Restore schematic node to done + afe, then simulate concurrent file vanish on read_bytes
    s_rec["state"] = "done"
    (schem_node / "node.json").write_text(json.dumps(s_rec), encoding="utf-8")
    orig_read_bytes = Path.read_bytes

    def vanishing_read_bytes(self: Path) -> bytes:
        if self == schem_node / "plots" / "schematic.png":
            raise FileNotFoundError("concurrently replaced")
        return orig_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", vanishing_read_bytes)
    rdo_dir2 = tmp_path / "runtime_vanish"
    rdo_dir2.mkdir()
    append_currents(
        rdo_dir2 / "current.h5",
        ["top"],
        DT_S,
        EventCurrents(0, 0.0, current, current.sum(axis=1) * DT_S, 0.0),
    )
    waveforms(
        {
            "det_name": "HPK-Si-PiN",
            "_files": {"device": device},
            "_node_paths": {"current": str(rdo_dir2), "readout": str(rdo_dir2)},
            "amplifier": "Termination50",
            "pre_window_ns": 0.0,
            "max_post_window_ns": 100.0,
        }
    )
    assert schem_calls == 2
    assert (rdo_dir2 / "plots" / "schematic.png").is_file()

    # Simulate concurrent vanish when opening node.json itself: falls back cleanly
    def vanishing_node_json(self: Path, *args, **kwargs):
        if self == schem_node / "node.json":
            raise FileNotFoundError("node.json vanished")
        return orig_read_text(self, *args, **kwargs)

    orig_read_text = Path.read_text
    monkeypatch.setattr(Path, "read_bytes", orig_read_bytes)
    monkeypatch.setattr(Path, "read_text", vanishing_node_json)
    rdo_dir3 = tmp_path / "runtime_vanish_meta"
    rdo_dir3.mkdir()
    append_currents(
        rdo_dir3 / "current.h5",
        ["top"],
        DT_S,
        EventCurrents(0, 0.0, current, current.sum(axis=1) * DT_S, 0.0),
    )
    waveforms(
        {
            "det_name": "HPK-Si-PiN",
            "_files": {"device": device},
            "_node_paths": {"current": str(rdo_dir3), "readout": str(rdo_dir3)},
            "amplifier": "Termination50",
            "pre_window_ns": 0.0,
            "max_post_window_ns": 100.0,
        }
    )
    assert schem_calls == 3
    assert (rdo_dir3 / "plots" / "schematic.png").is_file()

    # Fingerprint collision (RuntimeError from nodes.found) must still propagate
    monkeypatch.setattr(Path, "read_text", orig_read_text)
    s_rec["fingerprint"] = "0" * 64
    (schem_node / "node.json").write_text(json.dumps(s_rec), encoding="utf-8")
    rdo_dir4 = tmp_path / "runtime_collision"
    rdo_dir4.mkdir()
    append_currents(
        rdo_dir4 / "current.h5",
        ["top"],
        DT_S,
        EventCurrents(0, 0.0, current, current.sum(axis=1) * DT_S, 0.0),
    )
    with pytest.raises(RuntimeError, match="read other inputs"):
        waveforms(
            {
                "det_name": "HPK-Si-PiN",
                "_files": {"device": device},
                "_node_paths": {"current": str(rdo_dir4), "readout": str(rdo_dir4)},
                "amplifier": "Termination50",
                "pre_window_ns": 0.0,
                "max_post_window_ns": 100.0,
            }
        )


def test_read_afe_reads_repeated_stage_once_and_keeps_overrides_isolated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "proj"
    cir_path = project / "components" / "afe" / "Gali52.cir"
    cir_path.parent.mkdir(parents=True)
    orig_gali = component_path("afe", "Gali52.cir").read_text(encoding="utf-8")
    cir_path.write_text(orig_gali, encoding="utf-8")

    read_count = 0
    orig_read_bytes = Path.read_bytes

    def spy_read_bytes(self: Path) -> bytes:
        nonlocal read_count
        data = orig_read_bytes(self)
        if self.resolve() == cir_path.resolve():
            read_count += 1
            if read_count == 1:
                cir_path.write_text(
                    orig_gali.replace("-27.17", "-12", 1), encoding="utf-8"
                )
        return data

    monkeypatch.setattr(Path, "read_bytes", spy_read_bytes)
    with project_root_context(project):
        snap = read_afe("Gali52+Gali52+Termination50")

    assert read_count == 1
    assert snap["stages"]["Gali52"]["elements"]["E1"]["gain"] == pytest.approx(-27.17)
    assert snap["stages"]["Gali52_2"]["elements"]["E1"]["gain"] == pytest.approx(-27.17)
    # Overriding Gali52_2 must not mutate Gali52
    amplifier_overrides(
        snap,
        "Gali52+Gali52+Termination50",
        {"readout.amplifier.Gali52_2.E1": -12.0},
    )
    assert snap["stages"]["Gali52"]["elements"]["E1"]["gain"] == pytest.approx(-27.17)
    assert snap["stages"]["Gali52_2"]["elements"]["E1"]["gain"] == pytest.approx(-12.0)


def test_runtime_circuit_plots_fails_when_cir_missing_with_recorded_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _field_gives(monkeypatch)
    afe_snap = read_afe("Termination50")
    device = json.loads(device_file("HPK-Si-PiN").read_text(encoding="utf-8"))
    current = np.zeros((1, 100))
    current[0, :5] = 1e-15 / (5 * DT_S)
    node_paths: dict[str, str] = {}
    for slot in ("p0", "p1"):
        cdir = tmp_path / f"current.{slot}"
        rdir = tmp_path / f"readout.{slot}"
        cdir.mkdir()
        rdir.mkdir()
        append_currents(
            cdir / f"current.{slot}.h5",
            ["top"],
            DT_S,
            EventCurrents(0, 0.0, current, current.sum(axis=1) * DT_S, 0.0),
        )
        node_paths[f"current.{slot}"] = str(cdir)
        node_paths[f"readout.{slot}"] = str(rdir)

    job_cache: dict[object, object] = {}
    # Warm up cache on slot p0
    waveforms(
        {
            "det_name": "HPK-Si-PiN",
            "_files": {"device": device, "afe": afe_snap},
            "_node_paths": node_paths,
            "_job_cache": job_cache,
            "amplifier": "Termination50",
            "pre_window_ns": 0.0,
            "max_post_window_ns": 100.0,
        },
        position="p0",
    )
    assert len(job_cache) == 1

    # On slot p1, inject missing .cir during snapshot verification: must fail, not bypass cache
    def missing_cir(chain_name: str):
        raise FileNotFoundError(f"missing {chain_name}.cir")

    monkeypatch.setattr(readout, "_read_cir_snapshots", missing_cir)
    with pytest.raises(FileNotFoundError, match="missing Termination50.cir"):
        waveforms(
            {
                "det_name": "HPK-Si-PiN",
                "_files": {"device": device, "afe": afe_snap},
                "_node_paths": node_paths,
                "_job_cache": job_cache,
                "amplifier": "Termination50",
                "pre_window_ns": 0.0,
                "max_post_window_ns": 100.0,
            },
            position="p1",
        )


def test_existing_done_readout_node_reuse_does_not_backfill_missing_plots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When workflow reuses a pre-existing completed readout node by fingerprint,
    it skips readout.waveforms and never backfills missing plots/."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)
    _field_gives(monkeypatch)
    monkeypatch.setattr(workflow_module, "_commit", lambda: "abc")
    monkeypatch.setattr("raser.supports.seeding.seed_generators", lambda *a, **kw: None)

    def own_process(wf, kwargs, words):
        generation = (
            words[words.index("--generation") + 1] if "--generation" in words else None
        )
        run_id = words[words.index("--run-id") + 1] if "--run-id" in words else None
        workflow_module._run_job(
            wf,
            {**kwargs, "job_dir": words[-1], "generation": generation, "run_id": run_id},
        )

    monkeypatch.setattr(workflow_module, "_own_process", own_process)

    device = json.loads(device_file("HPK-Si-PiN").read_text(encoding="utf-8"))
    current = np.zeros((1, 100))
    current[0, :5] = 1e-15 / (5 * DT_S)

    def write_cur(opts):
        cur_dir = Path(opts["_node_paths"]["current"])
        append_currents(
            cur_dir / "current.h5",
            ["top"],
            DT_S,
            EventCurrents(0, 0.0, current, current.sum(axis=1) * DT_S, 0.0),
        )

    wf_calls = 0

    def tracked_waveforms(opts):
        nonlocal wf_calls
        wf_calls += 1
        return waveforms(
            {
                **opts,
                "det_name": "HPK-Si-PiN",
                "_files": {"device": device},
                "amplifier": "Termination50",
                "pre_window_ns": 0.0,
                "max_post_window_ns": 100.0,
            }
        )

    mini_wf = Workflow(
        name="mini-readout",
        slices=(
            Slice("current", write_cur),
            Slice("readout", tracked_waveforms, needs=("current",)),
        ),
        device=False,
    )
    exp = tmp_path / "mini-readout"
    exp.mkdir()
    (exp / "config.json").write_text(
        json.dumps({"workflow": "mini-readout", "set": {}, "scan": {}}),
        encoding="utf-8",
    )
    run_kwargs = {
        "jobs": None,
        "batch": False,
        "mem": 1,
        "seed": 42,
        "dry_run": False,
        "_entry_command_prefix": ("mini-readout",),
    }
    execute(mini_wf, dict(run_kwargs))
    assert wf_calls == 1

    readout_nodes = [
        p
        for p in (exp / "nodes" / "readout").iterdir()
        if p.is_dir() and (p / "node.json").is_file()
    ]
    assert len(readout_nodes) == 1
    node_dir = readout_nodes[0]
    assert (node_dir / "plots" / "schematic.png").is_file()
    orig_h5 = (node_dir / "readout.h5").read_bytes()

    # Remove plots/ to simulate a pre-existing legacy completed readout node,
    # and clear runs/ + points/ so a second workflow execution must schedule the job
    shutil.rmtree(node_dir / "plots")
    shutil.rmtree(exp / "runs")
    if (exp / "points").exists():
        shutil.rmtree(exp / "points")

    execute(mini_wf, dict(run_kwargs))
    assert wf_calls == 1
    assert not (node_dir / "plots").exists()
    assert (node_dir / "readout.h5").read_bytes() == orig_h5

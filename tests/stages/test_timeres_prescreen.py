"""Lazy pre-screening (plan A) for timeres."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import h5py
import numpy as np
import pytest

from raser.core.analysis.across_points import write_points
from raser.core.current.currents import (
    EventCurrents,
    read_currents,
)
from raser.core.deposit.deposits import Deposits, EventDeposits, write_deposits
from raser.core.device.build_device import device_json
from raser.core.digitizer.digital_waveforms import read_digitized
from raser.core.model.constants import ELEMENTARY_CHARGE_C
from raser.core.readout.waveforms import read_waveforms, read_windows
from raser.core.reconstruction.event_table import read_event_table
from raser.core.trigger.job import read_trigger_stages, read_triggered
from raser.lifecycle import slices as slice_ops
from raser.lifecycle import workflow
from raser.lifecycle.nodes import node_dir, node_of
from raser.stages import current, digitizer, readout, reconstruction, trigger
from raser.stages.analysis import _check_result, field_slot, write_point
from raser.stages.files import output
from raser.supports.paths import component_path
from raser_bench.timeres import WORKFLOW as TIMERES

SLOTS = ("ref", "dut")
DT = 5e-12
EXAMPLE_DIR = Path(__file__).resolve().parents[2] / "src/raser/templates/HPK-Si-PiN"


def _timeres_options(
    tmp_path: Path, template: str, trigger_override: dict[str, Any] | None = None
) -> dict[str, Any]:
    cfg = json.loads(
        (EXAMPLE_DIR / template / "config.json").read_text(encoding="utf-8")
    )
    if trigger_override is not None:
        cfg["trigger"] = {**cfg["trigger"], **trigger_override}
    exp = tmp_path / template
    exp.mkdir(parents=True, exist_ok=True)
    (exp / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    return workflow.read_config(TIMERES, exp)["set"]


@pytest.mark.parametrize("mode", ["edge", "pattern", "all"])
def test_timeres_enables_prescreening_for_oscilloscope_modes(
    tmp_path: Path, mode: str
) -> None:
    override: dict[str, Any] = {"device": None, "mode": mode}
    if mode == "pattern":
        override.update(
            source=None,
            slope=None,
            level_V=None,
            channels={"CH1": {"level_V": -0.002, "state": "low"}},
        )
    elif mode == "all":
        override.update(source=None, slope=None, level_V=None, channels=None)
    opts = _timeres_options(tmp_path / mode, "timeres", override)
    flow = workflow.of_run(TIMERES, opts)
    names = [piece.name for piece in flow.slices]
    needs = {piece.name: piece.needs for piece in flow.slices}

    assert names.index("trigger.dut") < names.index("current.ref")
    assert names.index("digitizer.dut") < names.index("trigger.dut")
    assert needs["digitizer.dut"] == ("readout.dut", "deposit", "field.ref")
    assert needs["current.ref"] == ("deposit", "field.ref", "trigger.dut")
    assert needs["readout.ref"] == ("current.ref", "field.ref")
    assert needs["digitizer.ref"] == ("readout.ref", "readout.dut", "trigger.dut")
    # Every slice's upstream is acyclic and strictly earlier in tuple order.
    for k, piece in enumerate(flow.slices):
        assert all(j < k for j in slice_ops.upstream(flow.slices, k))


@pytest.mark.parametrize(
    "require", ["all", "ref AND dut", "dut", "AT_LEAST(2: ref, dut)"]
)
def test_timeres_enables_prescreening_when_coincidence_requires_dut(
    tmp_path: Path, require: str
) -> None:
    opts = _timeres_options(
        tmp_path / require.replace(" ", "_"),
        "timeres-coincidence",
        {
            "device": {
                "name": "coincidence",
                "require": require,
                "slope": None,
                "level_V": None,
            }
        },
    )
    flow = workflow.of_run(TIMERES, opts)
    names = [piece.name for piece in flow.slices]
    needs = {piece.name: piece.needs for piece in flow.slices}
    by_name = {piece.name: piece for piece in flow.slices}

    assert (
        "trigger" in names and "trigger.dut" not in names and "trigger.ref" not in names
    )
    assert (
        names.index("digitizer.dut")
        < names.index("current.ref")
        < names.index("trigger")
    )
    assert needs["digitizer.dut"] == ("readout.dut", "deposit", "field.ref")
    assert needs["current.ref"] == ("deposit", "field.ref", "digitizer.dut")
    assert "trigger.device" in by_name["current.ref"].keys
    assert "trigger.device" in by_name["current.ref"].kinds
    assert needs["readout.ref"] == ("current.ref", "field.ref")
    assert needs["digitizer.ref"] == ("readout.ref", "readout.dut", "digitizer.dut")
    assert needs["trigger"] == ("digitizer.ref", "digitizer.dut")
    for k in range(len(flow.slices)):
        assert all(j < k for j in slice_ops.upstream(flow.slices, k))


@pytest.mark.parametrize(
    "require", ["ref", "any", "ref OR dut", "AT_LEAST(1: ref, dut)"]
)
def test_timeres_disables_prescreening_when_dut_is_not_required(
    tmp_path: Path, require: str
) -> None:
    opts = _timeres_options(
        tmp_path / require.replace(" ", "_"),
        "timeres-ref",
        {
            "device": {
                "name": "coincidence",
                "require": require,
                "slope": None,
                "level_V": None,
            }
        },
    )
    flow = workflow.of_run(TIMERES, opts)
    needs = {piece.name: piece.needs for piece in flow.slices}

    assert needs["current.ref"] == ("deposit", "field.ref")
    assert needs["readout.ref"] == ("current.ref", "field.ref")
    assert (
        needs["digitizer.ref"]
        == needs["digitizer.dut"]
        == ("readout.ref", "readout.dut")
    )
    assert needs["trigger"] == ("digitizer.ref", "digitizer.dut")


def _synthetic_job(
    folder: Path,
    events: list[tuple[int, list[str], dict[str, float]]],
    *,
    coincidence: bool,
    seed: int = 17,
    dut_device_name: str = "HPK-Si-PiN",
    pre_window_ns: float = 10.0,
    max_post_window_ns: float = 20.0,
    full_scale_V: float | None = 0.08,
    offset_V: float | None = 0.0,
    level_V: float | dict[str, float] | None = -0.0025,
    trigger_mode: str = "edge",
    trigger_channels: dict[str, dict[str, Any]] | None = None,
    amplitude_threshold_mV: float = 2.0,
) -> tuple[tuple[Path, dict[str, str]], dict[str, Any]]:
    """Create a two-slot timeres job backed by linear Termination50 readout (no ngspice)."""
    names = ["deposit"]
    if coincidence:
        names.append("trigger")
    else:
        names.extend(["trigger.ref", "trigger.dut"])
    for stage in ("current", "readout", "digitizer", "reconstruction"):
        names.extend(f"{stage}.{slot}" for slot in SLOTS)
    node_map = {name: node_of({"slice": name, "folder": str(folder)}) for name in names}
    paths = {
        name: node_dir(folder, name.split(".")[0], node)
        for name, node in node_map.items()
    }
    for path in paths.values():
        path.mkdir(parents=True, exist_ok=True)

    deposits: list[EventDeposits] = []
    for ev_num, hit_slots, times_by_slot in events:
        n = len(hit_slots)
        deposits.append(
            EventDeposits(
                ev_num,
                list(hit_slots),
                [650.0] * n,
                [650.0] * n,
                [25.0] * n,
                [times_by_slot[s] for s in hit_slots],
                [0.036] * n,
                [10000.0] * n,
            )
        )
    write_deposits(
        str(paths["deposit"] / "deposit.h5"),
        Deposits(max(len(events) * 5, 10), {}, "any", None, deposits),
    )

    device = device_json(dut_device_name)
    ref_device = device_json("HPK-Si-LGAD")
    source = {
        "name": "Sr90",
        "kind": "decay_source",
        "nuclides": [[38, 90], [39, 90]],
        "par_radius": 0,
        "activity": 3.7e7,
    }
    (paths["deposit"] / "node.json").write_text(
        json.dumps(
            {
                "inputs": {
                    "components": {
                        "ref": {"device": ref_device},
                        "dut": {"device": device},
                        "source": source,
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    trig_component = {
        **json.loads(
            component_path("trigger", "coincidence.json").read_text(encoding="utf-8")
        ),
        "require": "all",
        "slope": None,
        "level_V": level_V,
    }
    files: dict[str, Any] = {
        "device": device,
        "ref": {"device": ref_device},
        "dut": {"device": device},
        "digitizer": json.loads(
            component_path("digitizer", "toy.json").read_text(encoding="utf-8")
        ),
        "trigger": trig_component,
    }
    kwargs: dict[str, Any] = {
        "_node_paths": {k: str(v) for k, v in paths.items()},
        "_files": files,
        "_job_cache": {},
        "det_name": dut_device_name,
        "seed": seed,
        "plots": 0,
        "field.mode": "full",
        "field.ref.voltage": None,
        "field.ref.irradiation_flux": None,
        "field.dut.voltage": None,
        "field.dut.irradiation_flux": None,
        "readout.amplifier": "Termination50",
        "readout.sheet_resistance": None,
        "readout.pre_window_ns": pre_window_ns,
        "readout.max_post_window_ns": max_post_window_ns,
        "readout.cable": None,
        "amplifier": "Termination50",
        "pre_window_ns": pre_window_ns,
        "max_post_window_ns": max_post_window_ns,
        "cable": None,
        "device": "toy",
        "sampling_rate_GSps": 10.0,
        "full_scale_V": full_scale_V,
        "offset_V": offset_V,
        "mode": trigger_mode,
        "source": "CH1" if trigger_mode == "edge" else None,
        "slope": None,
        "level_V": (
            level_V
            if trigger_mode == "edge" and not isinstance(level_V, dict)
            else None
        ),
        "channels": trigger_channels if trigger_mode == "pattern" else None,
        "threshold": amplitude_threshold_mV,
        "amplitude_threshold": amplitude_threshold_mV,
        "fractions": [0.5],
        "edge": None,
    }
    return (folder, node_map), kwargs


class _StubField:
    """Minimal uniform-field stub compatible with drift_window_margin_of."""

    axes = ("z",)

    def __init__(self, ez_v_per_cm: float = 4.0e4, doping: float = 5.0e12) -> None:
        self._ez = float(ez_v_per_cm)
        self._doping = float(doping)

    def get_e_field(self, x: float, y: float, z: float) -> tuple[float, float, float]:
        return (0.0, 0.0, self._ez)

    def get_doping(self, x: float, y: float, z: float) -> float:
        return self._doping


def _fake_currents_writer(
    pulses_by_slot: dict[str, dict[int, float]],
    *,
    drift_bins: int | dict[str, int] = 200,
    sign_by_slot: dict[str, float] | None = None,
):
    """Patch write_induced_currents so tests run fast with deterministic pulses and real screening."""

    def fake_write(
        deposits_path,
        currents_path,
        my_d,
        my_f,
        plots=0,
        plot_path=None,
        detector=None,
        *,
        seed=None,
        events=None,
        record_steps=False,
        extra_attrs=None,
        field_loader=None,
    ):
        from raser.core.current.currents import CurrentsWriter

        slot = str(detector)
        amplitudes = pulses_by_slot.get(slot, {})
        sign = (sign_by_slot or {}).get(slot, -1.0)
        n_bins = drift_bins[slot] if isinstance(drift_bins, dict) else int(drift_bins)
        triangle = np.maximum(0.0, 1.0 - np.abs(np.arange(n_bins) - 40) / 20.0)
        with CurrentsWriter(currents_path, ["top"], DT) as writer:
            writer.create()
            for rec in events or ():
                if slot not in rec.detector:
                    continue
                t_start = min(
                    float(t)
                    for det, t in zip(rec.detector, rec.t, strict=True)
                    if det == slot
                )
                peak_a = amplitudes.get(rec.event, 0.0)
                amps = sign * peak_a * triangle
                charge = float(np.sum(amps) * DT)
                # Ensure nonzero positive pairs for collection efficiency
                pairs = max(abs(charge) / ELEMENTARY_CHARGE_C, 10000.0)
                writer.append(
                    EventCurrents(
                        rec.event,
                        t_start,
                        amps[None, :],
                        np.array([charge]),
                        pairs,
                        sensitive_pairs=pairs,
                    )
                )
        if extra_attrs:
            with h5py.File(str(currents_path), "a") as file:
                for k, v in extra_attrs.items():
                    file.attrs[k] = v

    return fake_write


def _patch_field_and_currents(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    pulses_by_slot,
    *,
    drift_bins: int | dict[str, int] = 200,
    field_ez: float = 4.0e4,
    sign_by_slot: dict[str, float] | None = None,
):
    monkeypatch.setattr(
        current, "solved", lambda my_d, kwargs: _StubField(ez_v_per_cm=field_ez)
    )
    monkeypatch.setattr(
        current,
        "write_induced_currents",
        _fake_currents_writer(
            pulses_by_slot, drift_bins=drift_bins, sign_by_slot=sign_by_slot
        ),
    )
    monkeypatch.setattr(readout, "folder_of", lambda kwargs: tmp_path)
    monkeypatch.setattr(
        readout, "field_circuit", lambda folder, device: (None, None, None)
    )
    monkeypatch.setattr(
        readout, "_draw_runtime_circuit_plots", lambda *args, **kwargs: None
    )


def _write_current_node_json(
    folder: Path,
    node_map: dict[str, str],
    slot: str,
    *,
    upstream: dict[str, str],
    notes: dict[str, Any] | None = None,
) -> None:
    node_path = node_dir(folder, "current", node_map[f"current.{slot}"])
    (node_path / "node.json").write_text(
        json.dumps(
            {
                "stage": "current",
                "state": "done",
                "inputs": {"upstream": upstream},
                "notes": notes or {},
            }
        ),
        encoding="utf-8",
    )


def _run_pipeline(
    folder: Path,
    events: list[tuple[int, list[str], dict[str, float]]],
    pulses_by_slot: dict[str, dict[int, float]],
    monkeypatch: pytest.MonkeyPatch,
    *,
    prescreened: bool,
    coincidence: bool,
    seed: int = 17,
    dut_device_name: str = "HPK-Si-PiN",
    pre_window_ns: float = 10.0,
    max_post_window_ns: float = 20.0,
    drift_bins: int | dict[str, int] = 200,
    field_ez: float = 4.0e4,
    sign_by_slot: dict[str, float] | None = None,
    full_scale_V: float | None = 0.08,
    offset_V: float | None = 0.0,
    level_V: float | dict[str, float] | None = -0.0025,
    trigger_mode: str = "edge",
    trigger_channels: dict[str, dict[str, Any]] | None = None,
    amplitude_threshold_mV: float = 2.0,
    run_analysis: bool = True,
) -> tuple[Path, dict[str, str], dict[str, Any], dict[str, Any] | None]:
    _patch_field_and_currents(
        monkeypatch,
        folder,
        pulses_by_slot,
        drift_bins=drift_bins,
        field_ez=field_ez,
        sign_by_slot=sign_by_slot,
    )
    (exp, node_map), kwargs = _synthetic_job(
        folder,
        events,
        coincidence=coincidence,
        seed=seed,
        dut_device_name=dut_device_name,
        pre_window_ns=pre_window_ns,
        max_post_window_ns=max_post_window_ns,
        full_scale_V=full_scale_V,
        offset_V=offset_V,
        level_V=level_V,
        trigger_mode=trigger_mode,
        trigger_channels=trigger_channels,
        amplitude_threshold_mV=amplitude_threshold_mV,
    )
    dut_level = level_V["dut"] if isinstance(level_V, dict) else kwargs["level_V"]
    ref_level = level_V["ref"] if isinstance(level_V, dict) else kwargs["level_V"]
    dut_kwargs = {
        **kwargs,
        "_files": {**kwargs["_files"], "device": kwargs["_files"]["dut"]["device"]},
        "det_name": dut_device_name,
        "level_V": dut_level if trigger_mode == "edge" else None,
    }
    ref_kwargs = {
        **kwargs,
        "_files": {**kwargs["_files"], "device": kwargs["_files"]["ref"]["device"]},
        "det_name": "HPK-Si-LGAD",
        "level_V": ref_level if trigger_mode == "edge" else None,
    }

    if not prescreened:
        for slot, skw in (("ref", ref_kwargs), ("dut", dut_kwargs)):
            cur_note = current.currents(skw, slot)
            _write_current_node_json(
                exp,
                node_map,
                slot,
                upstream={
                    "deposit": node_map["deposit"],
                    f"field.{slot}": f"field_{slot}",
                },
                notes=cur_note,
            )
            readout.waveforms(skw, slot)
        for slot, skw in (("ref", ref_kwargs), ("dut", dut_kwargs)):
            digitizer.digitized(skw, slot, slot=slot)
        if coincidence:
            trigger.coincident(kwargs, SLOTS)
        else:
            for slot, skw in (("ref", ref_kwargs), ("dut", dut_kwargs)):
                trigger.triggered(skw, slot)
        ref_cur_note = None
    else:
        dut_note = current.currents(dut_kwargs, "dut")
        _write_current_node_json(
            exp,
            node_map,
            "dut",
            upstream={"deposit": node_map["deposit"], "field.dut": "field_dut"},
            notes=dut_note,
        )
        readout.waveforms(dut_kwargs, "dut")
        digitizer.digitized(
            dut_kwargs, "dut", slot="dut", donor_windows_of=(("ref", "HPK-Si-LGAD"),)
        )
        if not coincidence:
            trigger.triggered(dut_kwargs, "dut")
            ref_cur_note = current.currents(ref_kwargs, "ref", screen_by="dut")
            _write_current_node_json(
                exp,
                node_map,
                "ref",
                upstream={
                    "deposit": node_map["deposit"],
                    "field.ref": "field_ref",
                    "field.dut": "field_dut",
                    "trigger.dut": node_map["trigger.dut"],
                },
                notes=ref_cur_note,
            )
            readout.waveforms(ref_kwargs, "ref", pre_screened_window=True)
            digitizer.digitized(ref_kwargs, "ref", slot="ref", screen_by="dut")
            trigger.triggered(ref_kwargs, "ref")
        else:
            ref_cur_note = current.currents(
                ref_kwargs, "ref", screen_by="dut", coincidence_positions=SLOTS
            )
            _write_current_node_json(
                exp,
                node_map,
                "ref",
                upstream={
                    "deposit": node_map["deposit"],
                    "field.ref": "field_ref",
                    "field.dut": "field_dut",
                    "digitizer.dut": node_map["digitizer.dut"],
                },
                notes=ref_cur_note,
            )
            readout.waveforms(ref_kwargs, "ref", pre_screened_window=True)
            digitizer.digitized(
                ref_kwargs,
                "ref",
                slot="ref",
                screen_by="dut",
                coincidence_positions=SLOTS,
            )
            trigger.coincident(kwargs, SLOTS)

    for slot, skw in (("dut", dut_kwargs), ("ref", ref_kwargs)):
        rec_note = reconstruction.run(skw, slot)
        rec_dir = node_dir(exp, "reconstruction", node_map[f"reconstruction.{slot}"])
        (rec_dir / "node.json").write_text(
            json.dumps(
                {"stage": "reconstruction", "state": "done", "notes": rec_note or {}}
            ),
            encoding="utf-8",
        )

    if not run_analysis:
        return exp, node_map, {}, ref_cur_note
    out = folder / "analysis_out"
    write_point([(exp, node_map)], out)
    result = json.loads((out / "result.json").read_text(encoding="utf-8"))
    _check_result(result, out)
    return exp, node_map, result, ref_cur_note


def _rich_dataset():
    """Mixed dataset with S (both hit, triggered & untriggered), ref-only (many), and dut-only."""
    events: list[tuple[int, list[str], dict[str, float]]] = []
    ref_pulses: dict[int, float] = {}
    dut_pulses: dict[int, float] = {}
    # 1..25: both ref and dut hit, strong pulses on both (S)
    for i in range(1, 26):
        t0 = 1e-9 + i * 2e-11
        events.append((i, ["ref", "dut"], {"ref": t0, "dut": t0 + 15e-12}))
        ref_pulses[i] = 4.0e-4  # ~20 mV on 50 Ohm
        dut_pulses[i] = 3.0e-4  # ~15 mV on 50 Ohm
    # 26..35: both hit, dut sub-threshold (not triggered on dut -> skipped by ref!)
    for i in range(26, 36):
        events.append((i, ["ref", "dut"], {"ref": 1e-9, "dut": 1e-9}))
        ref_pulses[i] = 4.0e-4
        dut_pulses[i] = 1.0e-6  # ~0.05 mV, well below trigger
    # 36..135: 100 ref-only events (dut gets pure noise windows; some cross low threshold!)
    for i in range(36, 136):
        events.append((i, ["ref"], {"ref": 1.2e-9}))
        ref_pulses[i] = 4.0e-4
    # 136..137: dut-only events (ref misses): 136 triggers dut, 137 does not
    events.append((136, ["dut"], {"dut": 1.1e-9}))
    dut_pulses[136] = 3.0e-4
    events.append((137, ["dut"], {"dut": 1.1e-9}))
    dut_pulses[137] = 1.0e-6
    return events, {"ref": ref_pulses, "dut": dut_pulses}


def _find_false_trigger_level(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> float:
    """Choose a negative trigger level [V] where dut thermal noise on Termination50
    false-triggers on a few of the 100 ref-only windows (producing real B events)
    while leaving most ref-only windows untriggered."""
    events, pulses = _rich_dataset()
    _patch_field_and_currents(monkeypatch, tmp_path / "probe", pulses)
    (_, _), kw = _synthetic_job(tmp_path / "probe", events, coincidence=False, seed=17)
    dut_kw = {**kw, "_files": {**kw["_files"], "device": kw["_files"]["dut"]["device"]}}
    current.currents(dut_kw, "dut")
    readout.waveforms(dut_kw, "dut")
    digitizer.digitized(
        dut_kw, "dut", slot="dut", donor_windows_of=(("ref", "HPK-Si-LGAD"),)
    )
    dig = read_digitized(output(dut_kw, "digitizer.dut"), "digitizer.dut")
    minima = sorted(
        float(
            (
                (ev.code[0] - (1 << (dig.bits - 1)) + 0.5) * dig.lsb_V + dig.offset_V
            ).min()
        )
        for ev in dig.events
        if 36 <= ev.event <= 135
    )
    # Pick a level between the 3rd and 6th deepest pure-noise downward excursion so
    # 3..5 ref-only events genuinely false-trigger dut and enter B.
    return 0.5 * (minima[3] + minima[4])


@pytest.mark.parametrize(
    "coincidence", [False, True], ids=["oscilloscope", "coincidence_all"]
)
def test_prescreened_matches_full_baseline_zero_bias_with_false_triggers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, coincidence: bool
) -> None:
    events, pulses = _rich_dataset()
    level_V = _find_false_trigger_level(tmp_path, monkeypatch)
    amp_mV = (
        abs(level_V) * 1e3 * 0.8
    )  # low enough that false-triggered B windows are also selected

    full_exp, full_nodes, full_res, _ = _run_pipeline(
        tmp_path / "full",
        events,
        pulses,
        monkeypatch,
        prescreened=False,
        coincidence=coincidence,
        level_V=level_V,
        amplitude_threshold_mV=amp_mV,
    )
    pre_exp, pre_nodes, pre_res, ref_note = _run_pipeline(
        tmp_path / "pre",
        events,
        pulses,
        monkeypatch,
        prescreened=True,
        coincidence=coincidence,
        level_V=level_V,
        amplitude_threshold_mV=amp_mV,
    )

    # Confirm genuine B false triggers exist and most ref-only events were skipped.
    assert full_res["timing"]["dut"]["noise_only"] >= 3
    assert ref_note is not None
    assert ref_note["pre_screened_by"] == "dut"
    assert ref_note["pre_screened_skipped"] > 90
    ref_cur_path = (
        node_dir(pre_exp, "current", pre_nodes["current.ref"]) / "current.ref.h5"
    )
    with h5py.File(str(ref_cur_path), "r") as cur_file:
        assert str(cur_file.attrs["pre_screened_by"]) == "dut"
        assert (
            int(cur_file.attrs["pre_screened_skipped"])
            == ref_note["pre_screened_skipped"]
        )
    assert (
        len(read_currents(ref_cur_path).events)
        == 135 - ref_note["pre_screened_skipped"]
    )

    # field_slot resolves "ref" even with both field.dut and field.ref in current.ref upstream.
    assert field_slot(pre_exp, pre_nodes, "ref") == "ref"
    assert field_slot(pre_exp, pre_nodes, "dut") == "dut"

    # Donor window lengths and t0 match bit-for-bit between readout.ref and digitizer.dut.
    pre_dt_ref, _, _, pre_cnt_ref = read_windows(
        node_dir(pre_exp, "readout", pre_nodes["readout.ref"]) / "readout.ref.h5"
    )
    full_dt_ref, _, _, full_cnt_ref = read_windows(
        node_dir(full_exp, "readout", full_nodes["readout.ref"]) / "readout.ref.h5"
    )
    assert pre_dt_ref == full_dt_ref
    assert int(pre_cnt_ref[0]) == int(full_cnt_ref[0])

    # Coincidence timing, S/B/S+B widths, rates, trigger stages, and positions.dut match identically!
    assert pre_res["positions"]["dut"] == full_res["positions"]["dut"]
    assert pre_res["timing"]["dut"] == full_res["timing"]["dut"]
    assert pre_res["timing"]["ref"] == full_res["timing"]["ref"]
    assert pre_res["timing"]["differences"] == full_res["timing"]["differences"]
    assert pre_res["timing"]["event_rates"]["recorded_hz"] == pytest.approx(
        full_res["timing"]["event_rates"]["recorded_hz"], rel=0, abs=0
    )
    assert (
        pre_res["timing"]["event_rates"]["positions"]["dut"]
        == full_res["timing"]["event_rates"]["positions"]["dut"]
    )
    assert (
        pre_res["timing"]["event_rates"]["coincidence"]
        == full_res["timing"]["event_rates"]["coincidence"]
    )

    # Per-event paired CFD50 and ToA differences match bit-for-bit!
    for slot in SLOTS:
        with (
            h5py.File(
                tmp_path / "full" / "analysis_out" / f"events.{slot}.h5", "r"
            ) as f_full,
            h5py.File(
                tmp_path / "pre" / "analysis_out" / f"events.{slot}.h5", "r"
            ) as f_pre,
        ):
            if slot == "dut":
                assert np.array_equal(f_pre["event"][()], f_full["event"][()])
                assert np.array_equal(
                    f_pre["CFD50"][()], f_full["CFD50"][()], equal_nan=True
                )
                assert np.array_equal(f_pre["noise_only"][()], f_full["noise_only"][()])
            else:
                # For every paired event, ref timing is bit-for-bit identical.
                with h5py.File(
                    tmp_path / "full" / "analysis_out" / "events.dut.h5", "r"
                ) as fd:
                    dut_ev = set(fd["event"][()].tolist())
                full_map = {
                    int(e): float(t)
                    for e, t in zip(
                        f_full["event"][()], f_full["CFD50"][()], strict=True
                    )
                    if int(e) in dut_ev
                }
                pre_map = {
                    int(e): float(t)
                    for e, t in zip(f_pre["event"][()], f_pre["CFD50"][()], strict=True)
                    if int(e) in dut_ev
                }
                assert pre_map == full_map

    # Trigger stages: before_trigger, single_trigger.dut, coincidence_trigger, triggered match!
    for key in ("before_trigger", "coincidence_trigger", "triggered"):
        assert pre_res["trigger_stages"][key] == full_res["trigger_stages"][key]
    assert (
        pre_res["trigger_stages"]["single_trigger"]["dut"]
        == full_res["trigger_stages"]["single_trigger"]["dut"]
    )

    # Honest pre-screening annotations on ref single-channel metrics and false_hits.dut!
    skipped = ref_note["pre_screened_skipped"]
    assert pre_res["pre_screened"] == {"ref": {"by": "dut", "skipped": skipped}}
    assert pre_res["positions"]["ref"]["pre_screened_by"] == "dut"
    assert pre_res["positions"]["ref"]["pre_screened_skipped"] == skipped
    # Skipped ref-only events are NOT falsely counted into ref's windows/unselected!
    ref_win_s = pre_res["positions"]["ref"]["timing"]["windows"]["S"]
    assert ref_win_s["windows"] == 135 - skipped
    assert ref_win_s["selected"] + ref_win_s["unselected"] == ref_win_s["windows"]

    assert (
        pre_res["trigger_stages"]["single_trigger"]["ref"]["pre_screened_by"] == "dut"
    )
    assert (
        pre_res["trigger_stages"]["single_trigger"]["ref"]["pre_screened_skipped"]
        == skipped
    )
    with h5py.File(
        tmp_path / "pre" / "analysis_out" / "trigger_stages.h5", "r"
    ) as ts_file:
        assert str(ts_file["single_trigger/ref"].attrs["pre_screened_by"]) == "dut"
        assert (
            int(ts_file["single_trigger/ref"].attrs["pre_screened_skipped"]) == skipped
        )

    fh_dut = pre_res["timing"]["false_hits"]["dut"]
    fh_dut_full = full_res["timing"]["false_hits"]["dut"]
    assert fh_dut["level_V"] == fh_dut_full["level_V"]
    assert fh_dut["rate_hz"] == pytest.approx(fh_dut_full["rate_hz"], rel=0, abs=0)
    assert fh_dut["observed"] == fh_dut_full["observed"]
    # Never fabricate shrunk candidates / expected!
    assert fh_dut["candidates"] is None
    assert fh_dut["expected"] is None
    assert fh_dut["candidates_upper_bound"] == 100
    assert fh_dut["expected_upper_bound"] >= fh_dut_full["expected"] - 1e-12
    assert fh_dut["pre_screened_by"] == "dut"
    assert fh_dut["pre_screened_skipped"] == skipped

    er_ref = pre_res["timing"]["event_rates"]["positions"]["ref"]
    assert er_ref["S_hz"] is None
    assert er_ref["noise_share"] is None
    assert er_ref["pre_screened_by"] == "dut"
    assert er_ref["pre_screened_skipped"] == skipped

    # write_points compatibility check across two points
    across_dir = tmp_path / "across"
    for pos in SLOTS:
        write_points(
            [("p1", {"field.dut.voltage": -200}), ("p2", {"field.dut.voltage": -300})],
            [pre_res["positions"][pos], pre_res["positions"][pos]],
            across_dir,
            position=pos,
        )
        assert (across_dir / pos / "points.json").is_file()


@pytest.mark.parametrize(
    ("coincidence", "auto_range_and_level"),
    [
        (False, False),
        (False, True),
        (True, False),
        (True, True),
    ],
)
def test_empty_k_dut_boundary_completes_cleanly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    coincidence: bool,
    auto_range_and_level: bool,
) -> None:
    """When 0 events trigger dut (K_dut empty), the whole chain completes cleanly without errors."""
    events = [(i, ["ref", "dut"], {"ref": 1e-9, "dut": 1e-9}) for i in range(1, 6)]
    events.extend((i, ["ref"], {"ref": 1e-9}) for i in range(6, 16))
    # Tiny dut signal so 0 events cross trigger; huge negative level guarantees K_dut = empty
    pulses = {
        "ref": {i: 4e-4 for i in range(1, 16)},
        "dut": {i: 1e-6 for i in range(1, 6)},
    }
    level_V = -0.03 if not auto_range_and_level else None
    full_scale_V = None if auto_range_and_level else 0.08
    offset_V = None if auto_range_and_level else 0.0
    # For auto_range_and_level with 5-sigma level, ensure no random 5-sigma crossing on 15 events
    exp, node_map, result, ref_note = _run_pipeline(
        tmp_path,
        events,
        pulses,
        monkeypatch,
        prescreened=True,
        coincidence=coincidence,
        seed=42,
        full_scale_V=full_scale_V,
        offset_V=offset_V,
        level_V=level_V,
    )
    assert ref_note == {
        "pre_screened_by": "dut",
        "pre_screened_skipped": 15,
        "events": 0,
    }
    assert (
        read_currents(
            node_dir(exp, "current", node_map["current.ref"]) / "current.ref.h5"
        ).events
        == []
    )
    assert (
        read_waveforms(
            node_dir(exp, "readout", node_map["readout.ref"]) / "readout.ref.h5"
        ).events
        == []
    )
    assert (
        read_digitized(
            node_dir(exp, "digitizer", node_map["digitizer.ref"]) / "digitizer.ref.h5"
        ).events
        == []
    )
    assert (
        read_triggered(
            node_dir(
                exp, "trigger", node_map["trigger" if coincidence else "trigger.ref"]
            )
            / "trigger.ref.h5"
        ).event.size
        == 0
    )
    assert result["pre_screened"] == {"ref": {"by": "dut", "skipped": 15}}
    assert result["positions"]["ref"]["pre_screened_by"] == "dut"
    assert result["positions"]["ref"]["pre_screened_skipped"] == 15
    assert result["positions"]["ref"]["collection"]["events"] == 0
    assert result["trigger_stages"]["before_trigger"]["events"] == 15
    assert result["trigger_stages"]["triggered"]["events"] == 0


def test_dut_zero_deposits_still_builds_ref_donor_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When dut has 0 deposits (empty readout.dut with noise_spectra), digitizer.dut
    safely builds ref donor windows from ref's field + readout settings alone."""
    events = [(i, ["ref"], {"ref": 1e-9}) for i in range(1, 11)]
    pulses = {"ref": {i: 4e-4 for i in range(1, 11)}, "dut": {}}
    exp, node_map, result, ref_note = _run_pipeline(
        tmp_path,
        events,
        pulses,
        monkeypatch,
        prescreened=True,
        coincidence=False,
        level_V=-0.03,
    )
    dig_dut = read_digitized(
        node_dir(exp, "digitizer", node_map["digitizer.dut"]) / "digitizer.dut.h5",
        "digitizer.dut",
    )
    assert [ev.event for ev in dig_dut.events] == list(range(1, 11))
    assert all(bool(np.all(ev.noise_only)) for ev in dig_dut.events)
    assert ref_note is not None and ref_note["pre_screened_skipped"] == 10
    assert result["trigger_stages"]["before_trigger"]["events"] == 10


def test_oscilloscope_all_and_pattern_modes_prescreen_correctly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events = [
        (1, ["ref", "dut"], {"ref": 1e-9, "dut": 1e-9}),
        (2, ["ref", "dut"], {"ref": 1e-9, "dut": 1e-9}),
        (3, ["ref"], {"ref": 1e-9}),
        (4, ["ref"], {"ref": 1e-9}),
    ]
    pulses = {
        "ref": {1: 4e-4, 2: 4e-4, 3: 4e-4, 4: 4e-4},
        "dut": {1: 3e-4, 2: 1e-6},
    }
    # mode = "all": dut triggers on non-noise-only events (1, 2), skips ref-only (3, 4).
    exp_all, nodes_all, res_all, note_all = _run_pipeline(
        tmp_path / "all",
        events,
        pulses,
        monkeypatch,
        prescreened=True,
        coincidence=False,
        trigger_mode="all",
        level_V=None,
    )
    assert note_all == {"pre_screened_by": "dut", "pre_screened_skipped": 2}
    assert [
        e.event
        for e in read_currents(
            node_dir(exp_all, "current", nodes_all["current.ref"]) / "current.ref.h5"
        ).events
    ] == [1, 2]
    assert (
        res_all["timing"]["dut"]["signal"] == 1
    )  # only event 1 exceeds amplitude threshold

    # mode = "pattern": dut triggers on CH1 low at -5 mV -> only event 1!
    # (analysis.trigger_of refuses false_hits for pattern mode on noisy missed windows.)
    exp_pat, nodes_pat, _, note_pat = _run_pipeline(
        tmp_path / "pattern",
        events,
        pulses,
        monkeypatch,
        prescreened=True,
        coincidence=False,
        trigger_mode="pattern",
        trigger_channels={"CH1": {"level_V": -0.005, "state": "low"}},
        level_V=None,
        run_analysis=False,
    )
    assert note_pat == {"pre_screened_by": "dut", "pre_screened_skipped": 3}
    assert [
        e.event
        for e in read_currents(
            node_dir(exp_pat, "current", nodes_pat["current.ref"]) / "current.ref.h5"
        ).events
    ] == [1]
    assert read_triggered(
        node_dir(exp_pat, "trigger", nodes_pat["trigger.ref"]) / "trigger.ref.h5"
    ).event.tolist() == [1]
    assert read_event_table(
        node_dir(exp_pat, "reconstruction", nodes_pat["reconstruction.ref"])
        / "reconstruction.ref.h5"
    ).columns["event"].tolist() == [1]


@pytest.mark.parametrize(
    "coincidence", [False, True], ids=["oscilloscope", "coincidence_all"]
)
def test_auto_range_and_auto_level_prescreening_keeps_coincidence_events_consistent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, coincidence: bool
) -> None:
    """With full_scale_V=null and level_V=null, ref auto-range and 5-sigma level
    are resolved from K_dut waveforms and preserve all S coincidence events cleanly."""
    events, pulses = _rich_dataset()
    full_exp, _, full_res, _ = _run_pipeline(
        tmp_path / "full",
        events,
        pulses,
        monkeypatch,
        prescreened=False,
        coincidence=coincidence,
        full_scale_V=None,
        offset_V=None,
        level_V=None,
        amplitude_threshold_mV=2.0,
    )
    pre_exp, pre_nodes, pre_res, ref_note = _run_pipeline(
        tmp_path / "pre",
        events,
        pulses,
        monkeypatch,
        prescreened=True,
        coincidence=coincidence,
        full_scale_V=None,
        offset_V=None,
        level_V=None,
        amplitude_threshold_mV=2.0,
    )
    assert ref_note is not None and ref_note["pre_screened_skipped"] >= 100
    assert pre_res["positions"]["dut"] == full_res["positions"]["dut"]
    assert (
        pre_res["timing"]["dut"]["signal"] == full_res["timing"]["dut"]["signal"] == 25
    )
    assert pre_res["timing"]["ref"]["signal"] == full_res["timing"]["ref"]["signal"]
    assert (
        pre_res["trigger_stages"]["before_trigger"]
        == full_res["trigger_stages"]["before_trigger"]
    )
    assert (
        pre_res["trigger_stages"]["single_trigger"]["dut"]
        == full_res["trigger_stages"]["single_trigger"]["dut"]
    )
    assert pre_res["timing"]["false_hits"]["dut"]["candidates"] is None
    assert pre_res["timing"]["false_hits"]["dut"]["candidates_upper_bound"] == 100
    # Verify ref digitizer/trigger wrote valid waveform-derived range and level
    dig_ref = read_digitized(
        node_dir(pre_exp, "digitizer", pre_nodes["digitizer.ref"]) / "digitizer.ref.h5",
        "digitizer.ref",
    )
    assert dig_ref.range_from == "waveforms"
    trig_path = (
        node_dir(
            pre_exp,
            "trigger",
            pre_nodes["trigger" if coincidence else "trigger.ref"],
        )
        / "trigger.ref.h5"
    )
    assert read_trigger_stages(trig_path).level_V is not None
    # Paired S CFD50 matches within ADC quantization (sub-ps for 12-bit toy ADC)
    with (
        h5py.File(tmp_path / "full" / "analysis_out" / "events.ref.h5", "r") as f_full,
        h5py.File(tmp_path / "pre" / "analysis_out" / "events.ref.h5", "r") as f_pre,
    ):
        full_s = {
            int(e): float(t)
            for e, t in zip(f_full["event"][()], f_full["CFD50"][()], strict=True)
            if 1 <= int(e) <= 25
        }
        pre_s = {
            int(e): float(t)
            for e, t in zip(f_pre["event"][()], f_pre["CFD50"][()], strict=True)
            if 1 <= int(e) <= 25
        }
        assert set(pre_s) == set(full_s)
        for ev in full_s:
            assert pre_s[ev] == pytest.approx(full_s[ev], abs=5e-12)


def test_readout_ref_refuses_extreme_drift_exceeding_prescreened_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If an extreme current.ref drift exceeds the pre-screened donor window,
    readout.ref raises ValueError instead of silently truncating."""
    events = [(1, ["ref", "dut"], {"ref": 1e-9, "dut": 1e-9})]
    pulses = {"ref": {1: 4e-4}, "dut": {1: 3e-4}}
    _patch_field_and_currents(monkeypatch, tmp_path, pulses, drift_bins=200)
    (_, _), kw = _synthetic_job(tmp_path, events, coincidence=False)
    dut_kw = {**kw, "_files": {**kw["_files"], "device": kw["_files"]["dut"]["device"]}}
    ref_kw = {
        **kw,
        "_files": {**kw["_files"], "device": kw["_files"]["ref"]["device"]},
        "det_name": "HPK-Si-LGAD",
    }
    current.currents(dut_kw, "dut")
    readout.waveforms(dut_kw, "dut")
    digitizer.digitized(
        dut_kw, "dut", slot="dut", donor_windows_of=(("ref", "HPK-Si-LGAD"),)
    )
    trigger.triggered(dut_kw, "dut")
    # Now inject an extreme 200 ns drift on current.ref (exceeding the ~10-20 ns donor window).
    monkeypatch.setattr(
        current,
        "write_induced_currents",
        _fake_currents_writer(pulses, drift_bins=40000),
    )
    current.currents(ref_kw, "ref", screen_by="dut")
    with pytest.raises(ValueError, match="exceeding the pre-screened window"):
        readout.waveforms(ref_kw, "ref", pre_screened_window=True)


def test_analysis_refuses_mixing_prescreened_and_unscreened_jobs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events = [
        (1, ["ref", "dut"], {"ref": 1e-9, "dut": 1e-9}),
        (2, ["ref"], {"ref": 1e-9}),
    ]
    pulses = {"ref": {1: 4e-4, 2: 4e-4}, "dut": {1: 3e-4}}
    full_exp, full_nodes, _, _ = _run_pipeline(
        tmp_path / "j0",
        events,
        pulses,
        monkeypatch,
        prescreened=False,
        coincidence=False,
    )
    pre_exp, pre_nodes, _, _ = _run_pipeline(
        tmp_path / "j1",
        events,
        pulses,
        monkeypatch,
        prescreened=True,
        coincidence=False,
    )
    with pytest.raises(ValueError, match="mix pre-screened and unscreened"):
        write_point(
            [(full_exp, full_nodes), (pre_exp, pre_nodes)], tmp_path / "mixed_out"
        )


@pytest.mark.parametrize(
    ("template", "expected_screened"),
    [("timeres", True), ("timeres-coincidence", True), ("timeres-ref", False)],
)
def test_timeres_workflow_job_nodes_and_jobs_of_points_roundtrip(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    template: str,
    expected_screened: bool,
) -> None:
    """Verify Timeres reslice + job_nodes + _nodes_of + _chains + _joined on disk."""
    exp = tmp_path / "HPK-Si-PiN" / "timeres"
    exp.mkdir(parents=True)
    cfg = json.loads(
        (EXAMPLE_DIR / template / "config.json").read_text(encoding="utf-8")
    )
    (exp / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path / "HPK-Si-PiN"))

    opts = workflow.read_config(TIMERES, exp)["set"]
    flow = workflow.of_run(TIMERES, opts)
    record = {
        "seed": 1,
        "slices": {
            piece.name: {
                "options": {},
                "files": {},
                "shared": {
                    flow.slices[j].name: f"shared_{flow.slices[j].name}"
                    for j in sorted(slice_ops.upstream(flow.slices, k))
                    if flow.slices[j].shared
                },
                "axes": {},
                "version": piece.version,
            }
            for k, piece in enumerate(flow.slices)
            if not piece.shared
        },
    }
    planned = workflow.job_nodes(flow, record, 0)
    # Build synthetic done node records and verify _nodes_of + _chains + _joined
    # reconstruct one complete job containing every non-shared slice!
    written: dict[str, dict[str, dict[str, Any]]] = {}
    for slice_name, (inputs, node_id) in planned.items():
        written.setdefault(slice_name, {})[node_id] = {
            "stage": slice_name.split(".")[0],
            "state": "done",
            "inputs": inputs,
            "notes": {},
        }
    valid = workflow._nodes_of(flow.slices, written)
    raw_chains = workflow._chains(flow.slices, valid)
    joined = workflow._joined(raw_chains, written)
    assert len(joined) == 1
    assert set(joined[0]) == set(planned)
    ref_up = set(planned["current.ref"][0]["upstream"])
    if expected_screened:
        assert "field.dut" in ref_up and "field.ref" in ref_up
        assert ("trigger.dut" in ref_up) or ("digitizer.dut" in ref_up)
    else:
        assert ref_up == {"deposit", "field.ref"}


def test_noise_and_noise_rate_invariant_to_prescreened_window_count() -> None:
    """Uniform-length windows give 0-ULP identical noise_and_noise_hz regardless of
    how many ref windows were skipped by pre-screening."""
    from raser.core.analysis.pairs import pair_timing
    from raser.core.trigger.coincidence import parse_require

    p_dut = 0.029411764705882353
    p_ref = 0.018473628194628193
    period = 6.25e-11
    n_samples = 1600
    probs = {
        "dut": {0: ({n_samples: p_dut}, {n_samples: p_dut}, period)},
        "ref": {0: ({n_samples: p_ref}, {n_samples: p_ref}, period)},
    }
    levels = {"dut": {0: -0.005}, "ref": {0: -0.01}}
    req = (parse_require("all", ("ref", "dut")), None)
    times = {
        "dut": {
            "ToA": np.array([10e-9]),
            "CoG": np.array([10e-9]),
            "CFD50": np.array([10e-9]),
        },
        "ref": {
            "ToA": np.array([10e-9]),
            "CoG": np.array([10e-9]),
            "CFD50": np.array([10e-9]),
        },
    }
    selected = {"dut": {(0, 1): 0}, "ref": {(0, 1): 0}}
    noise_full = {
        "dut": {(0, i): (i > 40, n_samples) for i in range(1, 141)},
        "ref": {(0, i): (i <= 5, n_samples) for i in range(1, 141)},
    }
    noise_pre = {
        "dut": noise_full["dut"],
        "ref": {(0, i): (i <= 5, n_samples) for i in range(1, 44)},
    }
    res_full, _ = pair_timing(
        times,
        selected,
        noise_full,
        probs,
        levels,
        per_event=100.0,
        recorded=140,
        trigger=req,
    )
    res_pre, _ = pair_timing(
        times,
        selected,
        noise_pre,
        probs,
        levels,
        per_event=100.0,
        recorded=140,
        trigger=req,
        pre_screened={"ref": ("dut", 97)},
        deposit_hits={"ref": set(noise_full["ref"])},
    )
    assert (
        res_pre["event_rates"]["coincidence"]["noise_and_noise_hz"]
        == res_full["event_rates"]["coincidence"]["noise_and_noise_hz"]
    )
    assert (
        res_pre["false_hits"]["ref"]["rate_hz"]
        == res_full["false_hits"]["ref"]["rate_hz"]
    )


def test_readout_post_window_cache_only_written_by_donor_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Direct waveforms() does not add readout cache keys to _job_cache, while
    donor_windows_from_deposits populates both post_window and drift_margin and
    subsequent waveforms(..., pre_screened_window=True) reuses them."""
    events, pulses = _rich_dataset()
    _patch_field_and_currents(monkeypatch, tmp_path, pulses)
    post_calls = 0
    solved_calls = 0

    def spy_post_window(*args, **kwargs):
        nonlocal post_calls
        post_calls += 1
        return 5e-9

    def spy_solved(my_d, kwargs):
        nonlocal solved_calls
        solved_calls += 1
        return _StubField()

    monkeypatch.setattr(readout, "post_window", spy_post_window)
    monkeypatch.setattr(current, "solved", spy_solved)

    (_, _), kw = _synthetic_job(tmp_path / "exp", events, coincidence=False, seed=11)
    dut_kw = {
        **kw,
        "_job_cache": {},
        "_files": {**kw["_files"], "device": kw["_files"]["dut"]["device"]},
    }
    current.currents(dut_kw, "dut")
    readout.waveforms(dut_kw, "dut")
    assert post_calls == 1
    assert solved_calls == 1  # current.dut only
    assert dut_kw["_job_cache"] == {}

    ref_kw = {
        **kw,
        "_job_cache": dut_kw["_job_cache"],
        "_files": {**kw["_files"], "device": kw["_files"]["ref"]["device"]},
        "det_name": "HPK-Si-LGAD",
    }
    donor = readout.donor_windows_from_deposits(ref_kw, "ref", output(kw, "deposit"))
    assert donor is not None
    assert post_calls == 2
    assert solved_calls == 2  # drift_margin computed once from field.ref
    assert any(
        isinstance(k, tuple) and k[0] == "readout.post_window"
        for k in ref_kw["_job_cache"]
    )
    assert any(
        isinstance(k, tuple) and k[0] == "readout.drift_margin"
        for k in ref_kw["_job_cache"]
    )
    current.currents(ref_kw, "ref")
    assert solved_calls == 3  # current.ref
    readout.waveforms(ref_kw, "ref", pre_screened_window=True)
    assert post_calls == 2  # reused cached post_window
    assert solved_calls == 3  # reused cached drift_margin


def test_b1_near_boundary_pre_window_bumps_tier_and_default_lgad_stays_100ns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B1 regression: pre_window_ns near a ceil_step tier (18 ns + Termination50
    + 1.5 ns drift) automatically bumps to the 25 ns tier instead of failing
    strict_min_duration, while default HPK-Si-LGAD (93.705 ns base) stays at 100 ns."""
    from raser.core.current.drift import drift_window_margin_of
    from raser.core.model.material import Material

    # 1. Default HPK-Si-LGAD 200 V (~40 kV/cm, 50 um): 93.705 ns + margin <= 100 ns
    lgad = readout.signal_device(device_json("HPK-Si-LGAD"), "HPK-Si-LGAD")
    mobility = Material(lgad.material).cal_mobility
    margin_s = drift_window_margin_of(lgad, _StubField(ez_v_per_cm=4.0e4), mobility)
    assert 2.0e-9 < margin_s < 5.0e-9
    dur_lgad, bins_lgad = readout.donor_duration(
        DT, 10.0, 83.705e-9, None, ["v(out)"], drift_margin_s=margin_s
    )
    assert dur_lgad == pytest.approx(100.0e-9, rel=0, abs=1e-15)
    assert bins_lgad == 20000

    # 2. Near-boundary 18 ns pre_window + Termination50 (~1.24 ns post) + 1.5 ns drift
    #    (300 bins): without drift margin, donor_duration would pick 20 ns and fail
    #    strict_min_duration because 18 + 1.5 + 1.24 = 20.74 ns > 20 ns.
    events = [
        (1, ["ref", "dut"], {"ref": 1e-9, "dut": 1e-9}),
        (2, ["ref", "dut"], {"ref": 1.1e-9, "dut": 1.1e-9}),
        (3, ["ref"], {"ref": 1.2e-9}),
        (4, ["ref"], {"ref": 1.3e-9}),
    ]
    pulses = {
        "ref": {1: 4e-4, 2: 4e-4, 3: 4e-4, 4: 4e-4},
        "dut": {1: 3e-4, 2: 3e-4},
    }
    full_exp, full_nodes, full_res, _ = _run_pipeline(
        tmp_path / "full",
        events,
        pulses,
        monkeypatch,
        prescreened=False,
        coincidence=False,
        pre_window_ns=18.0,
        drift_bins=300,
    )
    pre_exp, pre_nodes, pre_res, ref_note = _run_pipeline(
        tmp_path / "pre",
        events,
        pulses,
        monkeypatch,
        prescreened=True,
        coincidence=False,
        pre_window_ns=18.0,
        drift_bins=300,
    )
    assert ref_note == {"pre_screened_by": "dut", "pre_screened_skipped": 2}
    _, _, _, full_cnt = read_windows(
        node_dir(full_exp, "readout", full_nodes["readout.ref"]) / "readout.ref.h5"
    )
    _, _, _, pre_cnt = read_windows(
        node_dir(pre_exp, "readout", pre_nodes["readout.ref"]) / "readout.ref.h5"
    )
    assert int(full_cnt[0]) == 5000  # 25 ns at 5 ps
    assert int(pre_cnt[0]) == 5000
    assert pre_res["timing"]["differences"] == full_res["timing"]["differences"]


def test_b2_long_dut_window_does_not_stretch_ref_or_donor_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B2 + suggestion 2 regression: when dut has a much longer window than ref
    (NJU-PiN + long drift -> 200 ns vs HPK-Si-LGAD -> 20 ns), ref and dut's
    ref-only donor noise windows stay at ref's 20 ns tier and match full mode
    sample-for-sample under fixed range and trigger level."""
    events, pulses = _rich_dataset()
    # NJU-PiN is biased negatively on top -> positive induced pulse (pulse_edge="rising").
    signs = {"dut": +1.0, "ref": -1.0}
    _patch_field_and_currents(
        monkeypatch,
        tmp_path / "probe",
        pulses,
        drift_bins={"dut": 24000, "ref": 200},
        sign_by_slot=signs,
    )
    (_, _), probe_kw = _synthetic_job(
        tmp_path / "probe",
        events,
        coincidence=False,
        seed=17,
        dut_device_name="NJU-PiN",
        pre_window_ns=15.0,
        max_post_window_ns=50.0,
    )
    dut_probe_kw = {
        **probe_kw,
        "_files": {**probe_kw["_files"], "device": probe_kw["_files"]["dut"]["device"]},
        "det_name": "NJU-PiN",
    }
    current.currents(dut_probe_kw, "dut")
    readout.waveforms(dut_probe_kw, "dut")
    digitizer.digitized(
        dut_probe_kw, "dut", slot="dut", donor_windows_of=(("ref", "HPK-Si-LGAD"),)
    )
    dig_probe = read_digitized(output(dut_probe_kw, "digitizer.dut"), "digitizer.dut")
    maxima = sorted(
        (
            float(
                (
                    (ev.code[0] - (1 << (dig_probe.bits - 1)) + 0.5) * dig_probe.lsb_V
                    + dig_probe.offset_V
                ).max()
            )
            for ev in dig_probe.events
            if 36 <= ev.event <= 135
        ),
        reverse=True,
    )
    dut_level_V = 0.5 * (maxima[3] + maxima[4])
    assert dut_level_V > 0
    level_V = {"dut": dut_level_V, "ref": -0.0025}
    amp_mV = abs(dut_level_V) * 1e3 * 0.8

    full_exp, full_nodes, full_res, _ = _run_pipeline(
        tmp_path / "full",
        events,
        pulses,
        monkeypatch,
        prescreened=False,
        coincidence=False,
        dut_device_name="NJU-PiN",
        pre_window_ns=15.0,
        max_post_window_ns=50.0,
        drift_bins={"dut": 24000, "ref": 200},
        sign_by_slot=signs,
        level_V=level_V,
        amplitude_threshold_mV=amp_mV,
    )
    pre_exp, pre_nodes, pre_res, ref_note = _run_pipeline(
        tmp_path / "pre",
        events,
        pulses,
        monkeypatch,
        prescreened=True,
        coincidence=False,
        dut_device_name="NJU-PiN",
        pre_window_ns=15.0,
        max_post_window_ns=50.0,
        drift_bins={"dut": 24000, "ref": 200},
        sign_by_slot=signs,
        level_V=level_V,
        amplitude_threshold_mV=amp_mV,
    )

    _, _, _, dut_cnt_full = read_windows(
        node_dir(full_exp, "readout", full_nodes["readout.dut"]) / "readout.dut.h5"
    )
    _, _, _, ref_cnt_full = read_windows(
        node_dir(full_exp, "readout", full_nodes["readout.ref"]) / "readout.ref.h5"
    )
    _, _, _, ref_cnt_pre = read_windows(
        node_dir(pre_exp, "readout", pre_nodes["readout.ref"]) / "readout.ref.h5"
    )
    # dut is 200 ns (40000 bins), ref stays 20 ns (4000 bins) — NOT stretched to 40000!
    assert int(dut_cnt_full[0]) == 40000
    assert int(ref_cnt_full[0]) == 4000
    assert int(ref_cnt_pre[0]) == 4000

    # Sample-for-sample identity on digitizer.dut (including ref-only donor noise windows)
    # and on digitizer.ref for all K_dut events!
    dig_dut_full = read_digitized(
        node_dir(full_exp, "digitizer", full_nodes["digitizer.dut"])
        / "digitizer.dut.h5",
        "digitizer.dut",
    )
    dig_dut_pre = read_digitized(
        node_dir(pre_exp, "digitizer", pre_nodes["digitizer.dut"]) / "digitizer.dut.h5",
        "digitizer.dut",
    )
    assert [ev.event for ev in dig_dut_pre.events] == [
        ev.event for ev in dig_dut_full.events
    ]
    for ev_pre, ev_full in zip(dig_dut_pre.events, dig_dut_full.events, strict=True):
        assert np.array_equal(ev_pre.code, ev_full.code)
        if 36 <= ev_pre.event <= 135:
            # ref-only donor noise window on dut has ref's 20 ns = 200 samples, not 2000!
            assert ev_pre.code.shape[-1] == 200

    dig_ref_full = {
        ev.event: ev
        for ev in read_digitized(
            node_dir(full_exp, "digitizer", full_nodes["digitizer.ref"])
            / "digitizer.ref.h5",
            "digitizer.ref",
        ).events
    }
    dig_ref_pre = read_digitized(
        node_dir(pre_exp, "digitizer", pre_nodes["digitizer.ref"]) / "digitizer.ref.h5",
        "digitizer.ref",
    )
    assert ref_note is not None and ref_note["pre_screened_skipped"] > 90
    for ev_pre in dig_ref_pre.events:
        assert np.array_equal(ev_pre.code, dig_ref_full[ev_pre.event].code)

    assert pre_res["timing"]["differences"] == full_res["timing"]["differences"]
    assert pre_res["timing"]["event_rates"]["coincidence"] == pytest.approx(
        full_res["timing"]["event_rates"]["coincidence"], rel=1e-12, abs=0.0
    )


def test_b3_relative_trigger_device_multijob_and_frozen_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B3 regression: relative trigger.device='./mytrig.json' with -s 2 from an
    unrelated cwd uses pre-screened slices identically across planner, workers,
    complete_points, jobs_of_points, and status — even if ./mytrig.json is edited
    or deleted after planning."""
    from dataclasses import replace

    from raser.lifecycle import jobs as job_pool
    from raser.lifecycle import status as lifecycle_status
    from raser.lifecycle.slices import Shared
    from raser.supports.paths import project_root_context
    from raser_bench.timeres import Timeres

    proj = tmp_path / "HPK-Si-PiN"
    root = proj / "timeres"
    root.mkdir(parents=True)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()

    trig_file = root / "mytrig.json"
    trig_file.write_text(
        json.dumps(
            {
                "name": "mytrig",
                "require": "all",
                "slope": None,
                "level_V": None,
                "window_ns": 20.0,
            }
        ),
        encoding="utf-8",
    )
    cfg = json.loads(
        (EXAMPLE_DIR / "timeres-coincidence" / "config.json").read_text(
            encoding="utf-8"
        )
    )
    cfg["trigger"] = {"device": "./mytrig.json"}
    (root / "config.json").write_text(json.dumps(cfg), encoding="utf-8")

    monkeypatch.setenv("RASER_PROJECT_PATH", str(proj))
    monkeypatch.chdir(elsewhere)
    monkeypatch.setattr(workflow, "_commit", lambda: "abc")
    monkeypatch.setattr("raser.supports.seeding.seed_generators", lambda seed: None)

    field_node = tmp_path / "shared_field" / "nodes" / "aaaaaaaaaaaa"
    field_node.mkdir(parents=True)
    ready_shared = Shared(
        ready=lambda options, files: field_node,
        start=lambda kwargs, options, files: None,
    )
    ran_by_job: dict[int, list[str]] = {}
    analysed_gens: list[tuple[Path, str | None]] = []

    def stub_pieces(pieces):
        return tuple(
            replace(
                piece,
                run=(
                    lambda options, name=piece.name: ran_by_job.setdefault(
                        int(options.get("job_index") or 0), []
                    ).append(name)
                ),
                shared=ready_shared if piece.shared else None,
            )
            for piece in pieces
        )

    orig_reslice = TIMERES.reslice
    assert orig_reslice is not None

    def stub_reslice(options):
        base = orig_reslice(options)
        return stub_pieces(base) if base is not None else None

    toy_timeres = replace(
        TIMERES,
        slices=stub_pieces(TIMERES.slices),
        reslice=stub_reslice,
        analysis=lambda exp_root, gen=None: analysed_gens.append((Path(exp_root), gen)),
    )
    monkeypatch.setitem(workflow.WORKFLOWS, TIMERES.name, toy_timeres)

    def run_indexed_jobs(prefix, tail, count, *, indices, **options):
        gen = tail[tail.index("--generation") + 1]
        job_dir = tail[-1]
        for idx in indices:
            workflow._run_job(
                toy_timeres,
                {
                    "det_name": "HPK-Si-PiN",
                    "jobs": count,
                    "batch": False,
                    "mem": 1,
                    "seed": 7,
                    "dry_run": False,
                    "job_dir": job_dir,
                    "job_index": idx,
                    "generation": gen,
                    "_entry_command_prefix": prefix,
                },
            )

    monkeypatch.setattr(job_pool, "run_indexed_jobs", run_indexed_jobs)

    with project_root_context(proj, Timeres.components):
        workflow.execute(
            toy_timeres,
            {
                "det_name": "HPK-Si-PiN",
                "jobs": 2,
                "batch": False,
                "mem": 1,
                "seed": 7,
                "dry_run": False,
                "_entry_command_prefix": ("timeres",),
            },
        )

    assert len(analysed_gens) == 1
    gen = analysed_gens[0][1]
    assert gen is not None
    # Both jobs ran the pre-screened order (digitizer.dut before current.ref before trigger)
    assert set(ran_by_job) == {0, 1}
    for idx in (0, 1):
        order = ran_by_job[idx]
        assert (
            order.index("digitizer.dut")
            < order.index("current.ref")
            < order.index("trigger")
        )

    assert workflow.complete_points(root, gen) == ["default"]
    collected = workflow.jobs_of_points(root, gen)
    assert len(collected) == 1 and len(collected[0][2]) == 2

    # Mutate ./mytrig.json to require="ref" and then delete it altogether:
    # the recorded snapshot in run.json keeps slice selection & generation queries intact!
    seed_folder = root / "runs" / "default" / "seed_7"
    record = json.loads((seed_folder / "run.json").read_text(encoding="utf-8"))
    assert record["files"]["trigger"]["require"] == "all"

    trig_file.write_text(
        json.dumps(
            {"name": "mytrig", "require": "ref", "slope": None, "level_V": None}
        ),
        encoding="utf-8",
    )
    frozen_flow = workflow.of_run(TIMERES, record["options"], record["files"])
    frozen_needs = {p.name: p.needs for p in frozen_flow.slices}
    assert frozen_needs["current.ref"] == ("deposit", "field.ref", "digitizer.dut")
    assert workflow.complete_points(root, gen) == ["default"]
    assert len(workflow.jobs_of_points(root, gen)[0][2]) == 2

    trig_file.unlink()
    frozen_flow_after_del = workflow.of_run(TIMERES, record["options"], record["files"])
    assert {p.name: p.needs for p in frozen_flow_after_del.slices} == frozen_needs
    assert workflow.complete_points(root, gen) == ["default"]
    assert len(workflow.jobs_of_points(root, gen)[0][2]) == 2
    states = lifecycle_status.folder_states(toy_timeres, seed_folder, record)
    assert set(states) >= {"digitizer.dut", "current.ref", "trigger"}


def test_b3_missing_or_invalid_trigger_component_raises(tmp_path: Path) -> None:
    """B3 regression: missing trigger file or malformed require expression raises
    explicitly instead of silently falling back to unscreened slices."""
    from raser.supports.components import component_directory

    base_opts = _timeres_options(tmp_path / "base", "timeres-coincidence")
    with component_directory(tmp_path):
        with pytest.raises(FileNotFoundError):
            workflow.of_run(
                TIMERES,
                {
                    **base_opts,
                    "trigger.device": "./does_not_exist.json",
                    "trigger.device.require": None,
                },
            )
        with pytest.raises(ValueError):
            workflow.of_run(
                TIMERES,
                {
                    **base_opts,
                    "trigger.device": "coincidence",
                    "trigger.device.require": "nonexistent_slot",
                },
            )
        bad_trig = tmp_path / "bad_trig.json"
        bad_trig.write_text(
            json.dumps({"name": "bad_trig", "require": 123}), encoding="utf-8"
        )
        with pytest.raises(ValueError, match="string 'require'"):
            workflow.of_run(
                TIMERES,
                {
                    **base_opts,
                    "trigger.device": "./bad_trig.json",
                    "trigger.device.require": None,
                },
            )


@pytest.mark.parametrize(
    "dut_only_triggers", [True, False], ids=["some_dut_only_trig", "zero_dut_only_trig"]
)
def test_b4_unequal_window_lengths_prescreened_noise_and_noise_hz_matches_full(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dut_only_triggers: bool
) -> None:
    """B4 regression: when dut (SICAR-1.4-PiN, 20 ns = 200 samples) and ref
    (HPK-Si-LGAD, 25 ns = 250 samples) have unequal window lengths under fixed
    digitizer range and ~3-sigma trigger levels (producing strictly positive
    noise rates), pre-screened noise_and_noise_hz, positions.ref.B_hz, and
    coincidence.B_hz match full mode strictly."""
    events: list[tuple[int, list[str], dict[str, float]]] = []
    ref_pulses: dict[int, float] = {}
    dut_pulses: dict[int, float] = {}
    # 1..20: both hit, strong S pulses (~1.5-1.75 mV into 50 Ohm, well inside 4 mV full scale)
    for i in range(1, 21):
        events.append((i, ["ref", "dut"], {"ref": 1e-9, "dut": 1e-9}))
        ref_pulses[i] = 3.5e-5
        dut_pulses[i] = 3.0e-5
    # 21..100: 80 ref-only events (most skipped by pre-screening)
    for i in range(21, 101):
        events.append((i, ["ref"], {"ref": 1.1e-9}))
        ref_pulses[i] = 3.5e-5
    # 101..120: 20 dut-only (ref-miss) events -> ref gets 200-sample donor windows
    for i in range(101, 121):
        events.append((i, ["dut"], {"dut": 1.1e-9}))
        dut_pulses[i] = 3.0e-5 if (dut_only_triggers and i <= 105) else 1.0e-7

    pulses = {"ref": ref_pulses, "dut": dut_pulses}
    # SICAR-1.4-PiN is biased negatively on top -> positive induced pulse (pulse_edge="rising").
    # With full_scale_V=4 mV and Termination50 noise RMS (SICAR-1.4-PiN has smaller C -> higher
    # noise RMS ~0.06 mV; HPK-Si-LGAD ~0.034 mV), thresholds at +0.22 mV / -0.14 mV (~3.5-4 sigma)
    # skip most ref-only windows while making analytical noise_and_noise_hz and false_hits.ref.rate_hz
    # strictly positive so unequal-window weight restoration is genuinely exercised.
    signs = {"dut": +1.0, "ref": -1.0}
    level_V = {"dut": +0.00022, "ref": -0.00014}
    # pre_window_ns=17.0, drift=2.0 ns (400 bins):
    # - SICAR-1.4-PiN post=0.462 ns -> 19.46 ns -> 20 ns (4000 bins -> 200 samples)
    # - HPK-Si-LGAD post=1.237 ns -> 20.24 ns (full) / 20.94 ns (donor) -> 25 ns (5000 bins -> 250 samples)
    full_exp, full_nodes, full_res, _ = _run_pipeline(
        tmp_path / "full",
        events,
        pulses,
        monkeypatch,
        prescreened=False,
        coincidence=False,
        dut_device_name="SICAR-1.4-PiN",
        pre_window_ns=17.0,
        drift_bins=400,
        sign_by_slot=signs,
        full_scale_V=0.004,
        level_V=level_V,
        amplitude_threshold_mV=0.3,
    )
    pre_exp, pre_nodes, pre_res, ref_note = _run_pipeline(
        tmp_path / "pre",
        events,
        pulses,
        monkeypatch,
        prescreened=True,
        coincidence=False,
        dut_device_name="SICAR-1.4-PiN",
        pre_window_ns=17.0,
        drift_bins=400,
        sign_by_slot=signs,
        full_scale_V=0.004,
        level_V=level_V,
        amplitude_threshold_mV=0.3,
    )
    assert ref_note is not None and ref_note["pre_screened_skipped"] >= 50

    _, _, _, dut_cnt = read_windows(
        node_dir(full_exp, "readout", full_nodes["readout.dut"]) / "readout.dut.h5"
    )
    _, _, _, ref_cnt_full = read_windows(
        node_dir(full_exp, "readout", full_nodes["readout.ref"]) / "readout.ref.h5"
    )
    _, _, _, ref_cnt_pre = read_windows(
        node_dir(pre_exp, "readout", pre_nodes["readout.ref"]) / "readout.ref.h5"
    )
    assert int(dut_cnt[0]) == 4000  # 20 ns -> 200 samples
    assert int(ref_cnt_full[0]) == 5000  # 25 ns -> 250 samples
    assert int(ref_cnt_pre[0]) == 5000  # 25 ns -> 250 samples

    # Even when 0 dut-only events triggered dut, digitizer.ref.h5 must carry both
    # window lengths [200, 250] in noise_count so analytical weighting matches full mode.
    dig_ref_pre_path = (
        node_dir(pre_exp, "digitizer", pre_nodes["digitizer.ref"]) / "digitizer.ref.h5"
    )
    with h5py.File(str(dig_ref_pre_path), "r") as dig_ref_file:
        assert sorted(np.asarray(dig_ref_file.attrs["noise_count"]).tolist()) == [
            200,
            250,
        ]

    # Guard against vacuous 0 == 0: noise rates must be strictly positive.
    full_nn = full_res["timing"]["event_rates"]["coincidence"]["noise_and_noise_hz"]
    full_ref_rate = full_res["timing"]["false_hits"]["ref"]["rate_hz"]
    full_ref_b_hz = full_res["timing"]["event_rates"]["positions"]["ref"]["B_hz"]
    assert full_nn > 0.0
    assert full_ref_rate > 0.0
    assert full_ref_b_hz > 0.0

    assert pre_res["timing"]["event_rates"]["coincidence"][
        "noise_and_noise_hz"
    ] == pytest.approx(full_nn, rel=1e-12, abs=0.0)
    assert pre_res["timing"]["false_hits"]["ref"]["rate_hz"] == pytest.approx(
        full_ref_rate, rel=1e-12, abs=0.0
    )
    assert pre_res["timing"]["event_rates"]["positions"]["ref"][
        "B_hz"
    ] == pytest.approx(full_ref_b_hz, rel=1e-12, abs=0.0)
    assert pre_res["timing"]["event_rates"]["coincidence"]["B_hz"] == pytest.approx(
        full_res["timing"]["event_rates"]["coincidence"]["B_hz"], rel=1e-12, abs=0.0
    )


def test_suggestion1_force_noise_stats_writes_ref_noise_attrs_when_all_k_dut_hit_ref(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Suggestion 1 regression: when every K_dut event hits ref (0 dut-only
    events written into digitizer.ref.h5) while deposit.h5 contains ref-miss
    events, force_noise_stats=True still writes noise_rms_V / noise_count /
    noise_correlation / noise_baseline_rms_V; setting force_noise_stats=False
    on the same inputs omits noise_rms_V."""
    from raser.core.digitizer.job import write_digitized
    from raser.core.digitizer.settings import DigitizerSettings

    events: list[tuple[int, list[str], dict[str, float]]] = []
    ref_pulses: dict[int, float] = {}
    dut_pulses: dict[int, float] = {}
    for i in range(1, 16):
        events.append((i, ["ref", "dut"], {"ref": 1e-9, "dut": 1e-9}))
        ref_pulses[i] = 4.0e-4
        dut_pulses[i] = 3.0e-4
    for i in range(16, 56):
        events.append((i, ["ref"], {"ref": 1.1e-9}))
        ref_pulses[i] = 4.0e-4
    # 15 dut-only (ref-miss) events that are strictly sub-threshold so NONE trigger dut
    for i in range(56, 71):
        events.append((i, ["dut"], {"dut": 1.1e-9}))
        dut_pulses[i] = 1.0e-6

    pulses = {"ref": ref_pulses, "dut": dut_pulses}
    full_exp, _, full_res, _ = _run_pipeline(
        tmp_path / "full",
        events,
        pulses,
        monkeypatch,
        prescreened=False,
        coincidence=False,
        level_V=-0.004,
    )
    pre_exp, pre_nodes, pre_res, _ = _run_pipeline(
        tmp_path / "pre",
        events,
        pulses,
        monkeypatch,
        prescreened=True,
        coincidence=False,
        level_V=-0.004,
    )
    dig_ref_path = (
        node_dir(pre_exp, "digitizer", pre_nodes["digitizer.ref"]) / "digitizer.ref.h5"
    )
    dig_ref = read_digitized(dig_ref_path, "digitizer.ref")
    # Every written event in digitizer.ref.h5 hit ref (zero noise_only events written).
    assert dig_ref.events
    assert all(not bool(np.any(ev.noise_only)) for ev in dig_ref.events)
    # Yet noise stats MUST be populated because deposit.h5 had ref-miss events.
    with h5py.File(str(dig_ref_path), "r") as dig_file:
        assert "noise_rms_V" in dig_file.attrs
        assert "noise_count" in dig_file.attrs
        assert np.asarray(dig_file.attrs["noise_count"]).size >= 1
        assert "noise_correlation" in dig_file.attrs
        assert "noise_baseline_rms_V" in dig_file.attrs
    assert pre_res["timing"]["event_rates"]["coincidence"][
        "noise_and_noise_hz"
    ] == pytest.approx(
        full_res["timing"]["event_rates"]["coincidence"]["noise_and_noise_hz"],
        rel=1e-12,
        abs=0.0,
    )

    # Guard: flipping force_noise_stats to False on the exact same readout.ref.h5
    # (with no others) omits noise_rms_V, proving this test catches regressions.
    readout_ref_path = (
        node_dir(pre_exp, "readout", pre_nodes["readout.ref"]) / "readout.ref.h5"
    )
    toy_json = json.loads(
        component_path("digitizer", "toy.json").read_text(encoding="utf-8")
    )
    settings = DigitizerSettings.from_component(
        "toy", toy_json, 10.0, 0.08, 0.0, "full_scale_V", "offset_V"
    )
    no_force_out = tmp_path / "no_force.h5"
    write_digitized(
        readout_ref_path,
        no_force_out,
        settings,
        "toy",
        17,
        0,
        tmp_path / "no_force_plots",
        others=(),
        force_noise_stats=False,
    )
    with h5py.File(str(no_force_out), "r") as no_force_file:
        assert "noise_rms_V" not in no_force_file.attrs

"""Zero-bias lazy pre-screening (plan A) for timeres."""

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
    assert needs["readout.ref"] == ("current.ref", "field.ref", "readout.dut")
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
    assert needs["readout.ref"] == ("current.ref", "field.ref", "readout.dut")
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
    full_scale_V: float | None = 0.08,
    offset_V: float | None = 0.0,
    level_V: float | None = -0.0025,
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

    device = device_json("HPK-Si-PiN")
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
        "det_name": "HPK-Si-PiN",
        "seed": seed,
        "plots": 0,
        "field.mode": "full",
        "field.ref.voltage": None,
        "field.ref.irradiation_flux": None,
        "field.dut.voltage": None,
        "field.dut.irradiation_flux": None,
        "readout.amplifier": "Termination50",
        "readout.sheet_resistance": None,
        "readout.pre_window_ns": 5.0,
        "readout.max_post_window_ns": 20.0,
        "readout.cable": None,
        "amplifier": "Termination50",
        "pre_window_ns": 5.0,
        "max_post_window_ns": 20.0,
        "cable": None,
        "device": "toy",
        "sampling_rate_GSps": 10.0,
        "full_scale_V": full_scale_V,
        "offset_V": offset_V,
        "mode": trigger_mode,
        "source": "CH1" if trigger_mode == "edge" else None,
        "slope": None,
        "level_V": level_V if trigger_mode == "edge" else None,
        "channels": trigger_channels if trigger_mode == "pattern" else None,
        "threshold": amplitude_threshold_mV,
        "amplitude_threshold": amplitude_threshold_mV,
        "fractions": [0.5],
        "edge": None,
    }
    return (folder, node_map), kwargs


def _fake_currents_writer(
    pulses_by_slot: dict[str, dict[int, float]],
    *,
    drift_bins: int = 200,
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
    ):
        from raser.core.current.currents import CurrentsWriter

        slot = str(detector)
        amplitudes = pulses_by_slot.get(slot, {})
        triangle = np.maximum(0.0, 1.0 - np.abs(np.arange(drift_bins) - 40) / 20.0)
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
                amps = -peak_a * triangle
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
    drift_bins: int = 200,
):
    monkeypatch.setattr(current, "solved", lambda my_d, kwargs: object())
    monkeypatch.setattr(
        current,
        "write_induced_currents",
        _fake_currents_writer(pulses_by_slot, drift_bins=drift_bins),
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
    full_scale_V: float | None = 0.08,
    offset_V: float | None = 0.0,
    level_V: float | None = -0.0025,
    trigger_mode: str = "edge",
    trigger_channels: dict[str, dict[str, Any]] | None = None,
    amplitude_threshold_mV: float = 2.0,
    run_analysis: bool = True,
) -> tuple[Path, dict[str, str], dict[str, Any], dict[str, Any] | None]:
    _patch_field_and_currents(monkeypatch, folder, pulses_by_slot)
    (exp, node_map), kwargs = _synthetic_job(
        folder,
        events,
        coincidence=coincidence,
        seed=seed,
        full_scale_V=full_scale_V,
        offset_V=offset_V,
        level_V=level_V,
        trigger_mode=trigger_mode,
        trigger_channels=trigger_channels,
        amplitude_threshold_mV=amplitude_threshold_mV,
    )
    dut_kwargs = {
        **kwargs,
        "_files": {**kwargs["_files"], "device": kwargs["_files"]["dut"]["device"]},
        "det_name": "HPK-Si-PiN",
    }
    ref_kwargs = {
        **kwargs,
        "_files": {**kwargs["_files"], "device": kwargs["_files"]["ref"]["device"]},
        "det_name": "HPK-Si-LGAD",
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
            readout.waveforms(ref_kwargs, "ref", min_duration_from="dut")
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
            readout.waveforms(ref_kwargs, "ref", min_duration_from="dut")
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
        readout.waveforms(ref_kw, "ref", min_duration_from="dut")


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
    """Direct waveforms() does not add readout.post_window to _job_cache, while
    donor_windows_from_deposits populates it and subsequent waveforms() reuses it."""
    events, pulses = _rich_dataset()
    _patch_field_and_currents(monkeypatch, tmp_path, pulses)
    post_calls = 0

    def spy_post_window(*args, **kwargs):
        nonlocal post_calls
        post_calls += 1
        return 5e-9

    monkeypatch.setattr(readout, "post_window", spy_post_window)

    (_, _), kw = _synthetic_job(tmp_path / "exp", events, coincidence=False, seed=11)
    dut_kw = {
        **kw,
        "_job_cache": {},
        "_files": {**kw["_files"], "device": kw["_files"]["dut"]["device"]},
    }
    current.currents(dut_kw, "dut")
    readout.waveforms(dut_kw, "dut")
    assert post_calls == 1
    assert dut_kw["_job_cache"] == {}

    ref_kw = {
        **kw,
        "_job_cache": dut_kw["_job_cache"],
        "_files": {**kw["_files"], "device": kw["_files"]["ref"]["device"]},
    }
    donor = readout.donor_windows_from_deposits(
        ref_kw, "ref", output(kw, "deposit"), output(kw, "readout.dut")
    )
    assert donor is not None
    assert post_calls == 2
    assert any(
        isinstance(k, tuple) and k[0] == "readout.post_window"
        for k in ref_kw["_job_cache"]
    )
    current.currents(ref_kw, "ref")
    readout.waveforms(ref_kw, "ref", min_duration_from="dut")
    assert post_calls == 2  # reused cached post_window from donor_windows_from_deposits

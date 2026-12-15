"""Tests for the 8th stage (analysis) of the cflm application."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any

import h5py
import matplotlib
import numpy as np
import pytest

from raser.core.current.currents import EventCurrents
from raser.core.current.currents import append_currents
from raser.core.deposit.deposits import Deposits
from raser.core.deposit.deposits import EventDeposits
from raser.core.deposit.deposits import write_deposits
from raser.core.digitizer.digital_waveforms import DigitizerFileSettings
from raser.core.digitizer.digital_waveforms import EventDigitized
from raser.core.digitizer.digital_waveforms import append_digitized
from raser.core.digitizer.digital_waveforms import create_digitized
from raser.core.trigger.job import _write_trigger_file
from raser.core.readout.waveforms import EventWaveforms
from raser.core.readout.waveforms import append_waveforms
from raser.core.readout.waveforms import create_waveforms
from raser.core.readout.waveforms import read_waveforms
from raser.supports.paths import project_root_context
from raser.supports.seeding import event_seed
from raser.lifecycle import nodes as nodes_mod
from raser.lifecycle import workflow as workflow_mod
from raser.lifecycle.workflow import execute
from raser.stages import analysis as shared_analysis
from raser.core.reconstruction.event_table import tabulate
from raser_app.cflm import Cflm
from raser_app.cflm import PADS
from raser_app.cflm import WORKFLOW as CFLM_WORKFLOW
from raser_app.cflm import analysis as cflm_analysis

matplotlib.use("Agg")

DT_CUR = 1.0e-10  # 10 GHz sampling (100 ps bins)
DT_WF = 5.0e-11
BEFORE = 40
TRIANGLE = -np.concatenate([np.linspace(0.0, 1.0, 20), np.linspace(1.0, 0.0, 20)[1:]])


def _node_id(tag: str) -> str:
    return hashlib.sha1(tag.encode("utf-8")).hexdigest()[:12]


def _make_cflm_job(
    experiment: Path,
    tag: str,
    *,
    generated_bunches: int,
    bunch_data: dict[int, dict[str, dict[str, Any]]],
    dt_cur: float = DT_CUR,
    write_node_json: bool = True,
    reverse: bool = False,
) -> tuple[Path, dict[str, str]]:
    """Build a synthetic 24-pad cflm job with optional empty pads and empty bunches.

    bunch_data maps bunch_id -> pad -> {
        "edep": float [MeV],
        "current_A": list[float] (1D waveform [A]),
        "charge_C": float [C],
        "voltage_V": float (peak negative pulse amplitude [V]),
    }
    Pads absent from all bunches of the job have no current/readout/reconstruction .h5
    files, matching real cflm execution. `reverse` writes the rows of every
    file, each whole, in descending order of the bunches.
    """
    chain: dict[str, str] = {"deposit": _node_id(f"{tag}/deposit")}
    dep_folder = nodes_mod.node_dir(experiment, "deposit", chain["deposit"])
    dep_folder.mkdir(parents=True, exist_ok=True)

    dep_events: list[EventDeposits] = []
    for bunch_id in sorted(bunch_data, reverse=reverse):
        det_names: list[str] = []
        xs: list[float] = []
        ys: list[float] = []
        zs: list[float] = []
        ts: list[float] = []
        es: list[float] = []
        pairs: list[float] = []
        for pad, info in bunch_data[bunch_id].items():
            det_names.append(pad)
            xs.append(50.0)
            ys.append(50.0)
            zs.append(10.0)
            ts.append(0.0)
            es.append(float(info["edep"]))
            pairs.append(1000.0)
        if es:
            dep_events.append(
                EventDeposits(bunch_id, det_names, xs, ys, zs, ts, es, pairs)
            )

    write_deposits(
        str(dep_folder / "deposit.h5"),
        Deposits(generated_bunches, {}, "any", None, dep_events),
    )
    if write_node_json:
        (dep_folder / "node.json").write_text(
            json.dumps({"state": "done", "slice": "deposit", "notes": {}}) + "\n",
            encoding="utf-8",
        )

    for pad in PADS:
        pad_bunches = [
            (bunch_id, bunch_data[bunch_id][pad])
            for bunch_id in sorted(bunch_data, reverse=reverse)
            if pad in bunch_data[bunch_id]
        ]
        for stage in ("current", "readout", "digitizer", "trigger", "reconstruction"):
            slice_name = f"{stage}.{pad}"
            nid = _node_id(f"{tag}/{slice_name}")
            chain[slice_name] = nid
            folder = nodes_mod.node_dir(experiment, stage, nid)
            folder.mkdir(parents=True, exist_ok=True)
            if write_node_json:
                notes = {"events": 0} if not pad_bunches else {}
                (folder / "node.json").write_text(
                    json.dumps({"state": "done", "slice": slice_name, "notes": notes})
                    + "\n",
                    encoding="utf-8",
                )
        if not pad_bunches:
            continue

        cur_path = (
            nodes_mod.node_dir(experiment, "current", chain[f"current.{pad}"])
            / f"current.{pad}.h5"
        )
        ro_path = (
            nodes_mod.node_dir(experiment, "readout", chain[f"readout.{pad}"])
            / f"readout.{pad}.h5"
        )
        rec_path = (
            nodes_mod.node_dir(
                experiment, "reconstruction", chain[f"reconstruction.{pad}"]
            )
            / f"reconstruction.{pad}.h5"
        )
        for bunch_id, info in pad_bunches:
            wave = np.asarray(info["current_A"], dtype="float64")
            append_currents(
                cur_path,
                ["top"],
                dt_cur,
                EventCurrents(
                    bunch_id,
                    0.0,
                    wave.reshape(1, -1),
                    np.array([float(info["charge_C"])], dtype="float64"),
                    1000.0,
                    sensitive_pairs=1000.0,
                ),
            )
            peak_v = float(info["voltage_V"])
            wf = np.concatenate([np.zeros(BEFORE), peak_v * TRIANGLE])
            append_waveforms(
                ro_path,
                ["top"],
                DT_WF,
                BEFORE * DT_WF,
                EventWaveforms(bunch_id, -BEFORE * DT_WF, np.array([wf])),
                pulse_edge=["falling"],
            )
        tabulate(
            read_waveforms(ro_path),
            ro_path,
            rec_path,
            threshold=10.0,
            amplitude_threshold=10.0,
            fractions=(0.2, 0.5, 0.8),
            edge="falling",
        )
    return experiment, chain


def _publishable(
    root: Path,
    point_specs: list[tuple[str, dict[str, Any], list[tuple[Path, dict[str, str]]]]],
    config: dict[str, Any],
    seed_label: str = "seed_1",
) -> str:
    """Create a real publishable generation with finished nodes and points.json."""
    (root / "config.json").write_text(
        json.dumps(config, indent=2) + "\n", encoding="utf-8"
    )
    field_dir = root.parent / "NJU-PiN" / "field" / "nodes" / "aaaaaaaaaaaa"
    field_dir.mkdir(parents=True, exist_ok=True)
    rows: dict[str, Any] = {}
    for point_name, values, jobs in point_specs:
        pieces = sorted({piece for _, chain in jobs for piece in chain})
        rows[point_name] = {
            "values": dict(values),
            "nodes": {
                "field": str(field_dir),
                **{piece: [chain[piece] for _, chain in jobs] for piece in pieces},
            },
        }
    with workflow_mod.views_lock(root):
        gen = workflow_mod._new_generation(root, seed_label)
    table = workflow_mod._table_node(root, rows) / "points.json"
    assert workflow_mod.show(root, gen, [(("points.json",), table)])
    return gen


def test_cflm_workflow_registers_eighth_analysis_stage_and_config_keys() -> None:
    assert Cflm.stages == (
        "field",
        "deposit",
        "current",
        "readout",
        "digitizer",
        "trigger",
        "reconstruction",
        "analysis",
    )
    assert CFLM_WORKFLOW.analysis is cflm_analysis.analyse
    example = (
        Path(__file__).resolve().parents[2] / "src" / "raser" / "templates" / "cflm"
    )
    config = workflow_mod.read_config(CFLM_WORKFLOW, example)
    assert workflow_mod.written_config(CFLM_WORKFLOW, config)["analysis"] == {
        "current_thresholds_uA": [0.0, 0.05, 0.5, 1.0, 3.0, 5.0]
    }


def test_poisson_precision_table_3_and_boundaries() -> None:
    # Li et al. Table 3, 3 cm and 1 uA. Only the trigger rate uses the generated count.
    for generated in (832, 738):
        res = cflm_analysis.poisson_precision(738, generated)
        assert res["effective_counts"] == pytest.approx(2595.8, abs=0.05)
        assert res["relative_precision"] == pytest.approx(0.0196, abs=0.00005)
        assert res["status"] == "ok"
        assert res["trigger_rate"] == pytest.approx(738 / generated)
        assert res["zero_probability"] == pytest.approx(0.03337327)

    zero = cflm_analysis.poisson_precision(0, 10)
    assert zero["status"] == "no_triggers"
    assert zero["trigger_rate"] == 0.0
    assert zero["effective_counts"] is None
    assert zero["relative_precision"] is None

    empty = cflm_analysis.poisson_precision(0, 0)
    assert empty["status"] == "no_bunches"
    assert empty["trigger_rate"] is None
    assert empty["effective_counts"] is None
    assert empty["relative_precision"] is None


@pytest.mark.parametrize(
    ("section", "match"),
    [
        ({}, "current_thresholds_uA is not set"),
        (
            {"current_thresholds_uA": [1.0], "voltage_thresholds_mV": []},
            "non-empty list",
        ),
        (
            {"current_thresholds_uA": [1.0], "voltage_thresholds_mV": [True]},
            "finite non-negative",
        ),
        (
            {"current_thresholds_uA": [1.0], "voltage_thresholds_mV": [1, 1.0]},
            "duplicate",
        ),
        (
            {"current_thresholds_uA": [], "voltage_thresholds_mV": [1.0]},
            "non-empty list",
        ),
        (
            {"current_thresholds_uA": [-0.5], "voltage_thresholds_mV": [1.0]},
            "finite non-negative",
        ),
        (
            {"current_thresholds_uA": [True], "voltage_thresholds_mV": [1.0]},
            "finite non-negative",
        ),
        (
            {"current_thresholds_uA": [1.0, 1.0], "voltage_thresholds_mV": [1.0]},
            "duplicate",
        ),
    ],
)
def test_settings_of_rejects_missing_or_invalid_thresholds(
    tmp_path: Path, section: dict[str, Any], match: str
) -> None:
    (tmp_path / "config.json").write_text(
        json.dumps({"workflow": "cflm", "analysis": section}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match=match):
        cflm_analysis.settings_of(tmp_path)


def test_write_cflm_point_empty_pads_or_thresholds_tsc_and_plots(
    tmp_path: Path,
) -> None:
    # Job 0: 5 generated bunches (bunches 0, 1, 2 hit pads; bunches 3, 4 are empty!)
    # Only 2 of 24 pads (I_0_0 on side I, II_1_1 on side II) ever see deposits -> 22 pads have no files.
    exp = tmp_path / "exp"
    job0 = _make_cflm_job(
        exp,
        "job0",
        generated_bunches=5,
        bunch_data={
            0: {
                "I_0_0": {
                    "edep": 0.2,
                    "current_A": [1.0e-6, -2.0e-6, 1.0e-6],  # peak 2 uA, sum(i) = 0
                    "charge_C": -4.0e-16,
                    "voltage_V": 0.015,  # 15 mV (selected >= 10 mV)
                }
            },
            1: {
                "II_1_1": {
                    "edep": 0.5,
                    "current_A": [0.0, -4.0e-6, -2.0e-6],  # peak 4 uA, sum(i) = -6 uA
                    "charge_C": -6.0e-16,
                    "voltage_V": 0.030,  # 30 mV (selected >= 10 mV)
                }
            },
            2: {
                "I_0_0": {
                    "edep": 0.1,
                    "current_A": [-0.3e-6, -0.2e-6],  # peak 0.3 uA, sum(i) = -0.5 uA
                    "charge_C": -0.5e-16,
                    "voltage_V": 0.004,  # 4 mV (below 10 mV reconstruction threshold)
                },
                "II_1_1": {
                    "edep": 0.3,
                    "current_A": [-0.8e-6, -0.2e-6],  # peak 0.8 uA, sum(i) = -1.0 uA
                    "charge_C": -1.0e-16,
                    "voltage_V": 0.012,  # 12 mV (selected >= 10 mV)
                },
            },
        },
    )
    # Job 1: 3 generated bunches, all empty (no deposit recorded at all)
    job1 = _make_cflm_job(exp, "job1", generated_bunches=3, bunch_data={})

    out_dir = tmp_path / "out"
    current_th = [0.0, 0.5, 1.5, 5.0]
    voltage_th = [1.0, 10.0, 25.0, 50.0]
    note = cflm_analysis.write_cflm_point([job0, job1], out_dir, current_th, voltage_th)
    assert note is None

    result = json.loads((out_dir / "result.json").read_text(encoding="utf-8"))
    # Denominator integrity: 5 + 3 = 8 total bunches (3 recorded, 5 empty)
    assert result["bunches"] == {"total_bunches": 8, "recorded": 3, "empty": 5}
    assert "JINST 21 (2026) T02009" in result["reference"]

    # Fixed 24 pads present; empty pads are strictly 0
    assert list(result["pads"].keys()) == list(PADS)
    assert result["pads"]["I_-3_0"]["hit_bunches"] == 0
    assert result["pads"]["I_-3_0"]["edep_sum_MeV"] == 0.0
    assert result["pads"]["I_-3_0"]["max_current_A"] == 0.0
    assert result["pads"]["I_-3_0"]["max_voltage_V"] == 0.0
    assert result["pads"]["I_-3_0"]["reconstructed_events"] == 0
    assert result["pads"]["I_-3_0"]["selected_events"] == 0

    # Per-pad stats for hit pads (no double counting across pads!)
    pad_i = result["pads"]["I_0_0"]
    assert pad_i["hit_bunches"] == 2
    assert pad_i["edep_sum_MeV"] == pytest.approx(0.3)
    assert pad_i["edep_mean_MeV"] == pytest.approx(0.15)
    assert pad_i["edep_mean_per_bunch_MeV"] == pytest.approx(0.3 / 8.0)
    assert pad_i["max_current_A"] == pytest.approx(2.0e-6)
    assert pad_i["total_charge_C"] == pytest.approx(4.5e-16, abs=1e-27)
    assert pad_i["max_voltage_V"] == pytest.approx(0.015)
    assert pad_i["reconstructed_events"] == 2
    assert pad_i["selected_events"] == 1

    pad_ii = result["pads"]["II_1_1"]
    assert pad_ii["hit_bunches"] == 2
    assert pad_ii["edep_sum_MeV"] == pytest.approx(0.8)
    assert pad_ii["max_current_A"] == pytest.approx(4.0e-6)
    assert pad_ii["total_charge_C"] == pytest.approx(7.0e-16, abs=1e-27)
    assert pad_ii["max_voltage_V"] == pytest.approx(0.030)
    assert pad_ii["selected_events"] == 2

    # Current OR threshold scan over 8 bunches:
    # Bunch 0: I=2 uA, II=0 -> OR peak 2 uA
    # Bunch 1: I=0, II=4 uA -> OR peak 4 uA
    # Bunch 2: I=0.3 uA, II=0.8 uA -> OR peak 0.8 uA
    # Bunches 3..7: 0
    cur_scan = {
        entry["threshold_uA"]: entry for entry in result["current_threshold_scan"]
    }
    assert cur_scan[0.0]["triggered_bunches"] == 3
    assert cur_scan[0.0]["side_I_triggered_bunches"] == 2
    assert cur_scan[0.0]["side_II_triggered_bunches"] == 2
    assert cur_scan[0.0]["effective_counts"] == pytest.approx(10.55216, rel=1e-5)
    assert cur_scan[0.0]["relative_precision"] == pytest.approx(0.30785, abs=0.00001)
    assert cur_scan[0.5]["triggered_bunches"] == 3
    assert cur_scan[0.5]["side_I_triggered_bunches"] == 1
    assert cur_scan[0.5]["side_II_triggered_bunches"] == 2
    assert cur_scan[1.5]["triggered_bunches"] == 2
    assert cur_scan[5.0]["triggered_bunches"] == 0
    assert cur_scan[5.0]["status"] == "no_triggers"
    assert cur_scan[5.0]["effective_counts"] is None
    assert cur_scan[5.0]["relative_precision"] is None

    # Voltage OR threshold scan over 8 bunches:
    # Bunch 0: I=15 mV; Bunch 1: II=30 mV; Bunch 2: I=4 mV, II=12 mV
    volt_scan = {
        entry["threshold_mV"]: entry for entry in result["voltage_threshold_scan"]
    }
    assert volt_scan[1.0]["triggered_bunches"] == 3
    assert volt_scan[10.0]["triggered_bunches"] == 3
    assert volt_scan[10.0]["side_I_triggered_bunches"] == 1
    assert volt_scan[10.0]["side_II_triggered_bunches"] == 2
    assert volt_scan[25.0]["triggered_bunches"] == 1
    assert volt_scan[50.0]["triggered_bunches"] == 0
    assert volt_scan[50.0]["status"] == "no_triggers"

    # TSC raw sample sum [A] vs. integrated charge [C] = TSC * dt vs. collected charge [C]
    tsc = result["tsc"]
    assert tsc["dt_s"] == pytest.approx(DT_CUR)
    assert tsc["sampling_rate_Hz"] == pytest.approx(1.0 / DT_CUR)
    assert tsc["matches_paper_10GHz"] is True
    assert tsc["side_I_A"] == pytest.approx(-0.5e-6)
    assert tsc["side_II_A"] == pytest.approx(-7.0e-6)
    assert tsc["total_A"] == pytest.approx(-7.5e-6)
    assert tsc["integrated_charge_C"] == pytest.approx(
        {"total": -7.5e-16, "side_I": -0.5e-16, "side_II": -7.0e-16}, abs=1e-27
    )
    assert tsc["collected_charge_C"]["total"] == pytest.approx(11.5e-16, abs=1e-27)
    assert result["window"]["normalized_to_1ms"] is False
    assert result["settings"]["mean_primaries_per_bunch"] == 3.4
    assert (
        "Table 1, Position 1" in result["settings"]["mean_primaries_per_bunch_source"]
    )

    # events.h5 holds all 8 bunches with per-pad peaks and OR flags
    with h5py.File(out_dir / "events.h5", "r") as h5:
        assert list(h5.attrs["pads"]) == list(PADS)
        assert h5["job"].shape == (8,)
        assert h5["event"][:].tolist() == [0, 1, 2, 3, 4, 0, 1, 2]
        assert h5["tsc_A"][:].sum(axis=1) == pytest.approx(
            [0, -6e-6, -1.5e-6, 0, 0, 0, 0, 0]
        )
        assert h5["edep_MeV"].shape == (8, 24)
        assert h5["peak_current_A"].shape == (8, 24)
        assert h5["peak_voltage_V"].shape == (8, 24)
        assert h5["current_or"].shape == (8, len(current_th))
        assert h5["voltage_or"].shape == (8, len(voltage_th))
        assert h5["current_or"][:, 0].tolist() == [
            True,
            True,
            True,
            False,
            False,
            False,
            False,
            False,
        ]
        assert h5["voltage_or"][:, 2].tolist() == [
            False,
            True,
            False,
            False,
            False,
            False,
            False,
            False,
        ]

    # All 4 single-point plots (.png and .pdf) generated and non-empty
    for stem in ("pad_edep", "pad_max_current", "pad_max_voltage", "threshold_scan"):
        for ext in (".png", ".pdf"):
            fig_path = out_dir / "plots" / f"{stem}{ext}"
            assert fig_path.is_file() and fig_path.stat().st_size > 0


def test_corrupted_missing_file_for_hit_pad_raises_file_not_found(
    tmp_path: Path,
) -> None:
    exp = tmp_path / "exp"
    job = _make_cflm_job(
        exp,
        "corrupt",
        generated_bunches=2,
        bunch_data={
            0: {
                "I_0_0": {
                    "edep": 0.2,
                    "current_A": [-1.0e-6],
                    "charge_C": -1.0e-16,
                    "voltage_V": 0.015,
                }
            }
        },
    )
    _, chain = job
    cur_file = (
        nodes_mod.node_dir(exp, "current", chain["current.I_0_0"]) / "current.I_0_0.h5"
    )
    cur_file.unlink()

    with pytest.raises(FileNotFoundError, match=r"current\.I_0_0"):
        cflm_analysis.write_cflm_point([job], tmp_path / "out", [0.0, 1.0], [1.0, 10.0])


def test_no_triggers_and_all_bunches_triggered(tmp_path: Path) -> None:
    exp = tmp_path / "exp"
    empty_job = _make_cflm_job(exp, "empty", generated_bunches=4, bunch_data={})
    note = cflm_analysis.write_cflm_point(
        [empty_job], tmp_path / "empty_out", [0.0, 1.0], [1.0]
    )
    assert note == "no bunch deposited energy in any pad"
    res = json.loads(
        (tmp_path / "empty_out" / "result.json").read_text(encoding="utf-8")
    )
    assert res["bunches"] == {"total_bunches": 4, "recorded": 0, "empty": 4}
    assert res["tsc"]["dt_s"] is None
    assert res["tsc"]["total_A"] == 0.0
    assert res["current_threshold_scan"][0]["status"] == "no_triggers"
    assert (tmp_path / "empty_out" / "plots" / "threshold_scan.png").is_file()

    sat_job = _make_cflm_job(
        exp,
        "sat",
        generated_bunches=2,
        bunch_data={
            0: {
                "I_0_0": {
                    "edep": 0.2,
                    "current_A": [-3.0e-6],
                    "charge_C": -3.0e-16,
                    "voltage_V": 0.02,
                }
            },
            1: {
                "II_0_0": {
                    "edep": 0.2,
                    "current_A": [-3.0e-6],
                    "charge_C": -3.0e-16,
                    "voltage_V": 0.02,
                }
            },
        },
    )
    cflm_analysis.write_cflm_point([sat_job], tmp_path / "sat_out", [0.0, 1.0], [5.0])
    sat_res = json.loads(
        (tmp_path / "sat_out" / "result.json").read_text(encoding="utf-8")
    )
    entry = sat_res["current_threshold_scan"][0]
    assert entry["status"] == "ok"
    assert entry["effective_counts"] == pytest.approx(7.03477, rel=1e-5)
    assert entry["relative_precision"] == pytest.approx(0.37702916, abs=1e-8)


@pytest.mark.parametrize(
    ("pad", "event", "reason"),
    [
        ("Device", 0, "Device"),
        ("I_0_0", -1, "event -1"),
        ("I_0_0", 2, "event 2"),
    ],
)
def test_reject_invalid_deposit(
    tmp_path: Path, pad: str, event: int, reason: str
) -> None:
    job = _make_cflm_job(
        tmp_path,
        "bad",
        generated_bunches=2,
        bunch_data={
            event: {
                pad: {
                    "edep": 0.1,
                    "current_A": [-1e-6],
                    "charge_C": -1e-16,
                    "voltage_V": 0.02,
                }
            }
        },
    )
    with pytest.raises(ValueError, match=reason):
        cflm_analysis.write_cflm_point([job], tmp_path / "out", [1.0], [5.0])
    assert not (tmp_path / "out/result.json").exists()


def test_signed_samples_and_non_paper_sampling(tmp_path: Path) -> None:
    job = _make_cflm_job(
        tmp_path,
        "signed",
        generated_bunches=1,
        dt_cur=2e-10,
        bunch_data={
            0: {
                "I_0_0": {
                    "edep": 0.2,
                    "current_A": [-1e-6, 2e-6, -3e-6],
                    "charge_C": -4e-16,
                    "voltage_V": 0.015,
                }
            }
        },
    )
    cflm_analysis.write_cflm_point([job], tmp_path, [1.0, 3.0], [5.0])
    result = json.loads((tmp_path / "result.json").read_text())
    tsc = result["tsc"]
    assert tsc["total_A"] == pytest.approx(-2e-6)
    assert tsc["sampling_rate_Hz"] == 5e9
    assert tsc["matches_paper_10GHz"] is False
    assert tsc["integrated_charge_C"]["total"] == pytest.approx(-4e-16, abs=1e-27)
    assert [
        entry["triggered_bunches"] for entry in result["current_threshold_scan"]
    ] == [1, 0]


def test_cflm_collect_single_point_and_multi_point_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "work" / "cflm"
    root.mkdir(parents=True)
    cfg = json.loads(
        (
            Path(__file__).resolve().parents[2]
            / "src"
            / "raser"
            / "templates"
            / "cflm"
            / "config.json"
        ).read_text(encoding="utf-8")
    )
    cfg["analysis"] = {
        "current_thresholds_uA": [0.0, 1.0, 3.0],
        "voltage_thresholds_mV": [5.0, 20.0],
    }

    job_v300 = _make_cflm_job(
        root,
        "v300",
        generated_bunches=4,
        bunch_data={
            0: {
                "I_0_0": {
                    "edep": 0.2,
                    "current_A": [-1.5e-6],
                    "charge_C": -1.5e-16,
                    "voltage_V": 0.012,
                }
            },
            1: {
                "II_1_0": {
                    "edep": 0.3,
                    "current_A": [-2.5e-6],
                    "charge_C": -2.5e-16,
                    "voltage_V": 0.022,
                }
            },
        },
    )
    job_v500 = _make_cflm_job(
        root,
        "v500",
        generated_bunches=4,
        bunch_data={
            0: {
                "I_0_0": {
                    "edep": 0.2,
                    "current_A": [-2.2e-6],
                    "charge_C": -2.2e-16,
                    "voltage_V": 0.018,
                }
            },
            1: {
                "II_1_0": {
                    "edep": 0.3,
                    "current_A": [-4.0e-6],
                    "charge_C": -4.0e-16,
                    "voltage_V": 0.035,
                }
            },
            2: {
                "I_1_1": {
                    "edep": 0.1,
                    "current_A": [-0.5e-6],
                    "charge_C": -0.5e-16,
                    "voltage_V": 0.008,
                }
            },
        },
    )

    monkeypatch.setitem(workflow_mod.WORKFLOWS, "cflm", CFLM_WORKFLOW)
    monkeypatch.setattr(workflow_mod, "_commit", lambda: "testcommit")
    points: list[
        tuple[str, dict[str, Any], list[tuple[Path, dict[str, str]]], list[Any]]
    ] = [
        ("voltage_-300", {"field.voltage": -300.0}, [job_v300], []),
        ("voltage_-500", {"field.voltage": -500.0}, [job_v500], []),
    ]
    monkeypatch.setattr(shared_analysis, "batches", lambda jobs: "seed 1: 1 jobs")
    monkeypatch.setattr(shared_analysis, "jobs_of_points", lambda folder, gen: points)

    gen = _publishable(
        root,
        [
            ("voltage_-300", {"field.voltage": -300.0}, [job_v300]),
            ("voltage_-500", {"field.voltage": -500.0}, [job_v500]),
        ],
        cfg,
        seed_label="seed_1",
    )
    assert workflow_mod.complete_points(root, gen) == ["voltage_-300", "voltage_-500"]
    cflm_analysis.analyse(root, gen)

    gen_dir = root / "points" / gen
    across = gen_dir / "analysis"
    assert across.is_symlink()
    assert (across / "points.json").is_file()
    assert (across / "trend.png").is_file() and (
        across / "trend.png"
    ).stat().st_size > 0
    assert (across / "trend.pdf").is_file() and (
        across / "trend.pdf"
    ).stat().st_size > 0

    rows = json.loads((across / "points.json").read_text(encoding="utf-8"))
    assert [row["point"] for row in rows] == ["voltage_-300", "voltage_-500"]
    assert [row["field.voltage"] for row in rows] == [-300.0, -500.0]
    assert [row["tsc"]["total_A"] for row in rows] == pytest.approx([-4e-6, -6.7e-6])
    assert [
        [e["triggered_bunches"] for e in row["current_threshold_scan"]] for row in rows
    ] == [[2, 2, 0], [3, 2, 1]]
    assert [
        [e["triggered_bunches"] for e in row["voltage_threshold_scan"]] for row in rows
    ] == [[2, 1], [3, 1]]

    # Published latest view and top-level <root>/analysis symlink work end to end
    assert os.readlink(root / "points" / "latest") == gen
    assert (root / "analysis" / "points.json").is_file()
    for point_name in ("voltage_-300", "voltage_-500"):
        pt_view = root / "points" / "latest" / point_name / "analysis"
        assert (pt_view / "result.json").is_file()
        assert (pt_view / "events.h5").is_file()
        assert (pt_view / "plots" / "pad_edep.png").is_file()

    # Re-running with same config reuses analysis nodes; changing threshold creates a new node
    old_node = (gen_dir / "voltage_-500" / "analysis").resolve()
    cflm_analysis.analyse(root, gen)
    assert (gen_dir / "voltage_-500" / "analysis").resolve() == old_node

    # a finished across node whose points.json holds a number that is not
    # finite is not reused, whether written as a constant or too large, and
    # also when a later duplicate key would overwrite it
    across = (gen_dir / "analysis").resolve()
    table = across / "points.json"
    kept = table.read_text()
    total = json.dumps(json.loads(kept)[0]["tsc"]["total_A"])
    assert kept.count(f'"total_A": {total}') == 1
    for written in ("NaN", "Infinity", "-Infinity", "1e999"):
        for text in (f"{written}", f'{written}, "total_A": -2e-06'):
            table.write_text(kept.replace(f'"total_A": {total}', f'"total_A": {text}'))
            with pytest.raises(
                ValueError, match=rf"points\.json: {written} is not a finite number"
            ):
                cflm_analysis.analyse(root, gen)
            assert os.readlink(root / "points" / "latest") == gen
            assert (gen_dir / "analysis").resolve() == across
    table.write_text(kept)

    cfg["analysis"]["current_thresholds_uA"] = [0.0, 2.0]
    gen2 = _publishable(
        root,
        [
            ("voltage_-300", {"field.voltage": -300.0}, [job_v300]),
            ("voltage_-500", {"field.voltage": -500.0}, [job_v500]),
        ],
        cfg,
        seed_label="seed_2",
    )
    cflm_analysis.analyse(root, gen2)
    new_node = (root / "points" / gen2 / "voltage_-500" / "analysis").resolve()
    assert new_node != old_node
    assert (
        json.loads((new_node / "result.json").read_text())["current_threshold_scan"][1][
            "triggered_bunches"
        ]
        == 2
    )
    result = json.loads((new_node / "result.json").read_text())
    assert result["current_threshold_scan"][0]["effective_counts"] == pytest.approx(
        10.55216009
    )
    for scan, counts in (
        (result["current_threshold_scan"][0], (2, 1)),
        (result["voltage_threshold_scan"][1], (0, 1)),
    ):
        for side, count in zip(("side_I", "side_II"), counts, strict=True):
            assert scan[side] == {"triggered_bunches": count, "trigger_rate": count / 4}
    assert result["voltage_threshold_scan"][1]["effective_counts"] == pytest.approx(
        3.51738670
    )
    del result["tsc"]["total_A"]
    (new_node / "result.json").write_text(json.dumps(result))
    with pytest.raises(ValueError, match="total_A"):
        cflm_analysis.analyse(root, gen2)


@pytest.mark.parametrize("written", ["NaN", "Infinity", "-Infinity", "1e999"])
@pytest.mark.parametrize("overwritten", [False, True])
def test_an_across_node_finished_while_waiting_for_its_lock_is_checked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, written: str, overwritten: bool
) -> None:
    """Another process holds the lock of the cross-point node and finishes it
    with a number that is not finite while this one waits, also behind a
    later duplicate key: the node is refused and the run is not published."""
    root = tmp_path / "work" / "cflm"
    root.mkdir(parents=True)
    cfg = json.loads(
        (
            Path(__file__).resolve().parents[2]
            / "src"
            / "raser"
            / "templates"
            / "cflm"
            / "config.json"
        ).read_text(encoding="utf-8")
    )
    hit = {"edep": 0.2, "current_A": [-2e-6], "charge_C": -2e-16, "voltage_V": 0.02}
    specs = [
        (
            f"voltage_{volts}",
            {"field.voltage": float(volts)},
            [
                _make_cflm_job(
                    root,
                    f"v{-volts}",
                    generated_bunches=2,
                    bunch_data={0: {"I_0_0": hit}},
                )
            ],
        )
        for volts in (-300, -500)
    ]
    monkeypatch.setitem(workflow_mod.WORKFLOWS, "cflm", CFLM_WORKFLOW)
    monkeypatch.setattr(workflow_mod, "_commit", lambda: "testcommit")
    monkeypatch.setattr(shared_analysis, "batches", lambda jobs: "seed 1: 1 jobs")
    monkeypatch.setattr(
        shared_analysis,
        "jobs_of_points",
        lambda folder, gen: [(*spec, []) for spec in specs],
    )
    gen = _publishable(root, specs, cfg)

    found, lock = nodes_mod.found, nodes_mod.lock
    inputs_of: dict[Path, Any] = {}
    other_holds = threading.Event()
    other: list[threading.Thread] = []

    def finish_with_nan(place: Path) -> None:
        held = lock(place, wait=True)
        other_holds.set()
        part = nodes_mod.start(place, "across", inputs_of[place], {"code": "x"}, held)
        later = ', "total_A": -2e-06' if overwritten else ""
        (part / "points.json").write_text(
            f'[{{"tsc": {{"total_A": {written}{later}}}}}]'
        )
        nodes_mod.finish(part)
        assert held is not None
        held.close()

    def recorded(place: Path, inputs: Any) -> Any:
        inputs_of[Path(place)] = inputs
        return found(place, inputs)

    def waits(place: Path, wait: bool = False) -> Any:
        if Path(place).parent.name == "across" and not other:
            other.append(threading.Thread(target=finish_with_nan, args=(Path(place),)))
            other[0].start()
            assert other_holds.wait(10)
        return lock(place, wait=wait)

    monkeypatch.setattr(nodes_mod, "found", recorded)
    monkeypatch.setattr(nodes_mod, "lock", waits)
    with pytest.raises(
        ValueError, match=rf"points\.json: {written} is not a finite number"
    ):
        cflm_analysis.analyse(root, gen)
    other[0].join(10)
    assert not other[0].is_alive()
    assert not (root / "points" / "latest").exists()
    assert not (root / "points" / gen / "analysis").exists()


def test_cflm_collect_single_point_links_point_without_across(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "work" / "cflm"
    root.mkdir(parents=True)
    cfg = json.loads(
        (
            Path(__file__).resolve().parents[2]
            / "src"
            / "raser"
            / "templates"
            / "cflm"
            / "config.json"
        ).read_text(encoding="utf-8")
    )
    job = _make_cflm_job(
        root,
        "single",
        generated_bunches=3,
        bunch_data={
            0: {
                "I_0_0": {
                    "edep": 0.2,
                    "current_A": [-2.0e-6],
                    "charge_C": -2.0e-16,
                    "voltage_V": 0.015,
                }
            }
        },
    )
    monkeypatch.setitem(workflow_mod.WORKFLOWS, "cflm", CFLM_WORKFLOW)
    monkeypatch.setattr(workflow_mod, "_commit", lambda: "testcommit")
    monkeypatch.setattr(shared_analysis, "batches", lambda jobs: "seed 1: 1 jobs")
    monkeypatch.setattr(
        shared_analysis,
        "jobs_of_points",
        lambda folder, gen: [("default", {}, [job], [])],
    )

    gen = _publishable(root, [("default", {}, [job])], cfg, seed_label="seed_1")
    cflm_analysis.analyse(root, gen)

    gen_dir = root / "points" / gen
    assert not (gen_dir / "analysis").exists()
    assert os.readlink(root / "points" / "latest") == gen
    analysis = (root / "points" / "latest" / "default" / "analysis").resolve()
    result = json.loads((analysis / "result.json").read_text())
    assert result["voltage_threshold_scan"] == []
    assert result["pads"]["I_0_0"]["max_voltage_V"] == pytest.approx(0.015)
    assert [e["triggered_bunches"] for e in result["current_threshold_scan"]] == [
        1,
        1,
        1,
        1,
        0,
        0,
    ]
    with h5py.File(analysis / "events.h5") as file:
        assert file["voltage_or"].shape == (3, 0)
        assert file.attrs["voltage_thresholds_mV"].size == 0
    cfg["analysis"]["voltage_thresholds_mV"] = None
    (root / "config.json").write_text(json.dumps(cfg))
    assert (
        workflow_mod.read_config(CFLM_WORKFLOW, root)["set"][
            "analysis.voltage_thresholds_mV"
        ]
        is None
    )
    cflm_analysis.analyse(root, gen)
    assert (gen_dir / "default" / "analysis").resolve() == analysis


def test_mismatched_current_dt_across_jobs_is_refused(tmp_path: Path) -> None:
    exp = tmp_path / "exp"
    j0 = _make_cflm_job(
        exp,
        "dt1",
        generated_bunches=1,
        bunch_data={
            0: {
                "I_0_0": {
                    "edep": 0.1,
                    "current_A": [-1.0e-6],
                    "charge_C": -1.0e-16,
                    "voltage_V": 0.01,
                }
            }
        },
        dt_cur=1.0e-10,
    )
    j1 = _make_cflm_job(
        exp,
        "dt2",
        generated_bunches=1,
        bunch_data={
            0: {
                "I_0_0": {
                    "edep": 0.1,
                    "current_A": [-1.0e-6],
                    "charge_C": -1.0e-16,
                    "voltage_V": 0.01,
                }
            }
        },
        dt_cur=2.0e-10,
    )
    with pytest.raises(ValueError, match="time bins"):
        cflm_analysis.write_cflm_point([j0, j1], tmp_path / "out", [0.0], [1.0])


def _two_hit_bunches(
    experiment: Path, *, reverse: bool = False
) -> tuple[Path, dict[str, str]]:
    """Bunches 0 and 1 hit I_0_0 with 4 and 1 uA, 15 mV each; bunch 2 is empty."""
    return _make_cflm_job(
        experiment,
        "pair",
        generated_bunches=3,
        reverse=reverse,
        bunch_data={
            bunch: {
                "I_0_0": {
                    "edep": 0.2,
                    "current_A": [-amplitude],
                    "charge_C": -1.0e-16,
                    "voltage_V": 0.015,
                }
            }
            for bunch, amplitude in ((0, 4.0e-6), (1, 1.0e-6))
        },
    )


def _pad_file(job: tuple[Path, dict[str, str]], stage: str, pad: str = "I_0_0") -> Path:
    experiment, chain = job
    return (
        nodes_mod.node_dir(experiment, stage, chain[f"{stage}.{pad}"])
        / f"{stage}.{pad}.h5"
    )


def _renumber(path: Path, events: list[int]) -> None:
    with h5py.File(path, "r+") as file:
        file["event"][...] = events


# Deliberate change: the current and readout files are checked only for events in range.
@pytest.mark.parametrize(
    ("stages", "events", "match"),
    [
        # a row moved to the empty bunch 2: its signal would make bunch 2 fire
        (
            ("current", "readout"),
            [0, 2],
            r"job 0, pad I_0_0: .*current\.I_0_0\.h5: events \[1, 2\]",
        ),
        # a bunch beyond the 3 generated ones: refused with the file, not an IndexError
        (
            ("current", "readout"),
            [0, 3],
            r"job 0, pad I_0_0: .*current\.I_0_0\.h5: events \[1, 3\]",
        ),
        (
            ("readout",),
            [0, 3],
            r"job 0, pad I_0_0: .*readout\.I_0_0\.h5: events \[1, 3\]",
        ),
        # a repeated row: bunch 1 would overwrite bunch 0
        (
            ("current", "readout"),
            [0, 0],
            r"job 0, pad I_0_0: .*current\.I_0_0\.h5: event 0 appears 2 times",
        ),
        # the readout of other events than the currents
        (
            ("readout",),
            [0, 2],
            r"job 0, pad I_0_0: .*readout\.I_0_0\.h5: events \[1, 2\]",
        ),
        (
            ("readout",),
            [1, 1],
            r"job 0, pad I_0_0: .*readout\.I_0_0\.h5: event 1 appears 2 times",
        ),
        # the reconstruction of an event without a waveform, or twice of one
        (
            ("reconstruction",),
            [0, 2],
            r"job 0, pad I_0_0: .*reconstruction\.I_0_0\.h5: events \[2\] are not among",
        ),
        (
            ("reconstruction",),
            [1, 1],
            r"job 0, pad I_0_0: .*reconstruction\.I_0_0\.h5: event 1 appears 2 times",
        ),
    ],
)
def test_misplaced_or_repeated_events_of_a_pad_are_refused(
    tmp_path: Path, stages: tuple[str, ...], events: list[int], match: str
) -> None:
    job = _two_hit_bunches(tmp_path / "exp")
    for stage in stages:
        _renumber(_pad_file(job, stage), events)

    with pytest.raises(ValueError, match=match):
        cflm_analysis.write_cflm_point([job], tmp_path / "out", [0.0], [5.0])
    assert not (tmp_path / "out" / "result.json").exists()


def test_a_reconstruction_may_hold_the_noise_windows_of_events_other_pads_read_out(
    tmp_path: Path,
) -> None:
    """The digitizer gives I_0_1 a noise window for each bunch I_0_0 read
    out, so its reconstruction rows of bunches 0 and 1 are counted; a row of
    bunch 2, which no pad read out, is refused."""
    job = _two_hit_bunches(tmp_path / "exp")
    target = _pad_file(job, "reconstruction", "I_0_1")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(_pad_file(job, "reconstruction").read_bytes())
    cflm_analysis.write_cflm_point([job], tmp_path / "out", [0.0], [5.0])
    result = json.loads((tmp_path / "out" / "result.json").read_text())
    assert result["pads"]["I_0_1"]["reconstructed_events"] == 2
    assert result["pads"]["I_0_0"]["reconstructed_events"] == 2
    _renumber(target, [0, 2])
    with pytest.raises(
        ValueError,
        match=r"job 0, pad I_0_1: .*reconstruction\.I_0_1\.h5: events \[2\] are not among",
    ):
        cflm_analysis.write_cflm_point([job], tmp_path / "bad", [0.0], [5.0])


def test_empty_trigger_needs_a_table_only_for_digitized_events(tmp_path: Path) -> None:
    job = _two_hit_bunches(tmp_path / "exp")
    pad = "I_0_1"
    trigger = _pad_file(job, "trigger", pad)
    digitizer = _pad_file(job, "digitizer", pad)
    _write_trigger_file(trigger, 0, [], [])
    settings = DigitizerFileSettings(
        1 / 16e9, 0.04 / 1024, -0.01, 10, 8, "MXR608A", 15e-9, "config"
    )
    create_digitized(digitizer, ["top"], settings, ["falling"])
    out = tmp_path / "empty"
    cflm_analysis.write_cflm_point([job], out, [1.9])
    assert (
        json.loads((out / "result.json").read_text())["pads"][pad][
            "reconstructed_events"
        ]
        == 0
    )

    # A noise window is an input even when the trigger records nothing.
    record = EventDigitized(
        0,
        np.full((1, 320), 768, dtype=np.int16),
        np.array([0]),
        np.array([-15e-9]),
        ["top"],
        np.array([True]),
    )
    append_digitized(digitizer, ["top"], settings, record, ["falling"])
    _write_trigger_file(trigger, 1, [], [])
    with pytest.raises(FileNotFoundError) as error:
        cflm_analysis.write_cflm_point([job], tmp_path / "bad", [1.9])
    assert str(digitizer) in str(error.value)
    assert not (tmp_path / "bad" / "result.json").exists()


def test_form_4_recounts_noise_triggers_after_a_lost_table_is_restored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "cflm"
    job = _two_hit_bunches(root)
    pad = "I_0_1"
    config = json.loads(
        (
            Path(__file__).resolve().parents[2] / "src/raser/templates/cflm/config.json"
        ).read_text()
    )
    config["analysis"]["current_thresholds_uA"] = [1.9]
    points: list[tuple[str, dict, list]] = [("default", {}, [job])]
    monkeypatch.setitem(workflow_mod.WORKFLOWS, "cflm", CFLM_WORKFLOW)
    monkeypatch.setattr(workflow_mod, "_commit", lambda: "testcommit")
    monkeypatch.setattr(shared_analysis, "batches", lambda jobs: "seed 1: 1 jobs")
    monkeypatch.setattr(
        shared_analysis, "jobs_of_points", lambda *args: [(*points[0], [])]
    )
    # Form 3 counted no rows for a pad without deposits or a table.
    with monkeypatch.context() as old:
        old.setattr(cflm_analysis, "RESULT_FORM", 3)
        gen = _publishable(root, points, config)
        cflm_analysis.analyse(root, gen)
    latest = root / "points/latest"
    previous = (latest / "default/analysis").resolve()
    original = (previous / "result.json").read_bytes()
    assert json.loads(original)["pads"][pad]["reconstructed_events"] == 0

    trigger = _pad_file(job, "trigger", pad)
    table = _pad_file(job, "reconstruction", pad)
    _write_trigger_file(trigger, 2, [0, 1], [0.0, 0.0])
    new = _publishable(root, points, config)
    with pytest.raises(FileNotFoundError) as error:
        cflm_analysis.analyse(root, new)
    for part in ("job 0", pad, str(trigger), str(table)):
        assert part in str(error.value)
    assert os.readlink(latest) == gen
    assert not os.path.lexists(root / "points" / new / "default/analysis")

    shutil.copyfile(_pad_file(job, "reconstruction"), table)
    cflm_analysis.analyse(root, new)
    current = (latest / "default/analysis").resolve()
    assert nodes_mod.read(current)["inputs"]["form"] == 4
    result = json.loads((current / "result.json").read_text())
    assert result["pads"][pad]["reconstructed_events"] == 2
    assert (root / "points" / gen / "default/analysis").resolve() == previous
    assert (previous / "result.json").read_bytes() == original

    hit = "I_0_0"
    _pad_file(job, "reconstruction", hit).unlink()
    _write_trigger_file(_pad_file(job, "trigger", hit), 2, [0, 1], [0.0, 0.0])
    with pytest.raises(FileNotFoundError) as error:
        cflm_analysis.write_cflm_point([job], tmp_path / "bad", [1.9])
    assert f"job 0, pad {hit}" in str(error.value)
    for stage in ("trigger", "reconstruction"):
        assert str(_pad_file(job, stage, hit)) in str(error.value)


@pytest.mark.parametrize("pad", ["I_-3_0", "I_0_0", "I_0_1"])
def test_a_pad_that_read_out_needs_a_table_without_trigger_or_digitizer_files(
    tmp_path: Path, pad: str
) -> None:
    # I_0_0 read out bunches 0 and 1; I_-3_0, checked before it, and I_0_1,
    # after it, have no deposit and, as in a real job, a readout file without
    # events, which the digitizer fills with the noise windows of bunches 0 and 1.
    job = _two_hit_bunches(tmp_path / "exp")
    readout = _pad_file(job, "readout", pad)
    if not readout.exists():
        create_waveforms(
            readout, ["top"], DT_WF, BEFORE * DT_WF, pulse_edge=["falling"]
        )
    for stage in ("digitizer", "trigger", "reconstruction"):
        node = _pad_file(job, stage, pad).with_name("node.json")
        record = json.loads(node.read_text())
        node.write_text(json.dumps({**record, "notes": {}}))
    table = _pad_file(job, "reconstruction", pad)
    if table.exists():
        cflm_analysis.write_cflm_point([job], tmp_path / "kept", [1.9])
        table.unlink()
    # The table, the trigger and the digitizer files of the pad are all lost:
    # form 4 before this check wrote 0 reconstructed events for it.
    for stage in ("digitizer", "trigger", "reconstruction"):
        assert not _pad_file(job, stage, pad).exists()
    with pytest.raises(FileNotFoundError) as error:
        cflm_analysis.write_cflm_point([job], tmp_path / "bad", [1.9])
    for part in (f"job 0, pad {pad}", str(readout), str(table)):
        assert part in str(error.value)
    assert not (tmp_path / "bad" / "result.json").exists()

    # Without its readout file, a pad needs a table only when a node of it
    # records events.
    readout.unlink()
    if pad == "I_0_0":
        return
    cflm_analysis.write_cflm_point([job], tmp_path / "none", [1.9])
    node = _pad_file(job, "trigger", pad).with_name("node.json")
    node.write_text(json.dumps({"state": "done", "notes": {"events": 2}}))
    with pytest.raises(FileNotFoundError, match=r"\['trigger'\]"):
        cflm_analysis.write_cflm_point([job], tmp_path / "noted", [1.9])


_NO_NOTES = object()


def _set_notes(
    job: tuple[Path, dict[str, str]], stage: str, pad: str, notes: Any
) -> Path:
    node = _pad_file(job, stage, pad).with_name("node.json")
    record = json.loads(node.read_text())
    if notes is _NO_NOTES:
        record.pop("notes", None)
    else:
        record["notes"] = notes
    node.write_text(json.dumps(record))
    return node


def test_a_trigger_file_with_events_is_not_hidden_by_notes_of_null(
    tmp_path: Path,
) -> None:
    job = _two_hit_bunches(tmp_path / "exp")
    pad = "I_0_1"
    trigger = _pad_file(job, "trigger", pad)
    _write_trigger_file(trigger, 2, [0, 1], [0.0, 0.0])
    _set_notes(job, "trigger", pad, None)
    with pytest.raises(FileNotFoundError) as error:
        cflm_analysis.write_cflm_point([job], tmp_path / "bad", [1.9])
    for part in (
        f"job 0, pad {pad}",
        str(trigger),
        str(_pad_file(job, "digitizer", pad)),
        str(_pad_file(job, "readout", pad)),
        str(_pad_file(job, "reconstruction", pad)),
    ):
        assert part in str(error.value)
    assert not (tmp_path / "bad" / "result.json").exists()


@pytest.mark.parametrize("notes", [None, [], "events"])
def test_notes_that_are_not_an_object_are_refused_not_counted_as_0(
    tmp_path: Path, notes: Any
) -> None:
    # I_0_1 has no deposit, no readout file and no downstream files: only its
    # node record could say whether a table is missing.
    job = _two_hit_bunches(tmp_path / "exp")
    pad = "I_0_1"
    node = _set_notes(job, "reconstruction", pad, notes)
    with pytest.raises(ValueError) as error:
        cflm_analysis.write_cflm_point([job], tmp_path / "bad", [1.9])
    for part in (f"job 0, pad {pad}", str(node), '"notes"'):
        assert part in str(error.value)
    assert not (tmp_path / "bad" / "result.json").exists()

    node.write_text(json.dumps([]))
    with pytest.raises(ValueError, match=re.escape(str(node))):
        cflm_analysis.write_cflm_point([job], tmp_path / "bad", [1.9])


def test_a_readout_needs_a_table_when_the_nodes_have_no_notes(tmp_path: Path) -> None:
    job = _two_hit_bunches(tmp_path / "exp")
    pad = "I_0_1"
    readout = _pad_file(job, "readout", pad)
    create_waveforms(readout, ["top"], DT_WF, BEFORE * DT_WF, pulse_edge=["falling"])
    for stage in ("digitizer", "trigger", "reconstruction"):
        _set_notes(job, stage, pad, _NO_NOTES)
    with pytest.raises(FileNotFoundError) as error:
        cflm_analysis.write_cflm_point([job], tmp_path / "bad", [1.9])
    for part in (f"job 0, pad {pad}", str(readout)):
        assert part in str(error.value)


def test_a_shared_trigger_decides_for_the_pad_it_wrote_a_file_for(
    tmp_path: Path,
) -> None:
    experiment, chain = _two_hit_bunches(tmp_path / "exp")
    pad = "I_0_1"
    del chain[f"trigger.{pad}"]
    chain["trigger"] = "sharedtrig00"
    shared = nodes_mod.node_dir(experiment, "trigger", "sharedtrig00")
    shared.mkdir(parents=True)
    trigger = shared / f"trigger.{pad}.h5"
    # A slot the coincidence saw but nothing read out: an empty file, no table.
    _write_trigger_file(trigger, 2, [], [])
    out = tmp_path / "empty"
    cflm_analysis.write_cflm_point([(experiment, chain)], out, [1.9])
    result = json.loads((out / "result.json").read_text())
    assert result["pads"][pad]["reconstructed_events"] == 0

    _write_trigger_file(trigger, 2, [0, 1], [0.0, 0.0])
    with pytest.raises(FileNotFoundError) as error:
        cflm_analysis.write_cflm_point([(experiment, chain)], tmp_path / "bad", [1.9])
    assert f"job 0, pad {pad}" in str(error.value)
    assert str(trigger) in str(error.value)

    # The shared node records the events of every slot: with all four files
    # of the pad lost, its notes still ask for a table.
    trigger.unlink()
    (shared / "node.json").write_text(
        json.dumps({"state": "done", "notes": {"events": 2}})
    )
    with pytest.raises(FileNotFoundError, match=r"\['trigger'\]") as error:
        cflm_analysis.write_cflm_point([(experiment, chain)], tmp_path / "lost", [1.9])
    assert f"job 0, pad {pad}" in str(error.value)
    assert not (tmp_path / "lost" / "result.json").exists()


def test_a_reconstruction_of_no_rows_and_bad_selected_flags(tmp_path: Path) -> None:
    from raser.core.reconstruction.event_table import read_event_table
    from raser.core.reconstruction.event_table import write_event_table

    job = _two_hit_bunches(tmp_path / "exp")
    path = _pad_file(job, "reconstruction")
    table = read_event_table(path)
    # no row: the trigger recorded none of the bunches, a valid result
    path.unlink()
    write_event_table(
        path,
        type(table)(
            table.electrodes,
            table.threshold,
            table.amplitude_threshold,
            table.fractions,
            table.edges,
            {key: value[:0] for key, value in table.columns.items()},
        ),
    )
    cflm_analysis.write_cflm_point([job], tmp_path / "out", [0.0], [5.0])
    result = json.loads((tmp_path / "out" / "result.json").read_text())
    assert result["pads"]["I_0_0"]["reconstructed_events"] == 0
    assert result["current_threshold_scan"][0]["triggered_bunches"] == 2

    with h5py.File(path, "r+") as file:
        del file["selected"]
        file["selected"] = np.zeros(0, dtype="int64")
    with pytest.raises(ValueError, match=r"job 0, pad I_0_0: .*selected"):
        cflm_analysis.write_cflm_point([job], tmp_path / "bad", [0.0], [5.0])
    with h5py.File(path, "r+") as file:
        del file["selected"]
    with pytest.raises(
        ValueError,
        match=r"job 0, pad I_0_0: .*reconstruction\.I_0_0\.h5: no column selected",
    ):
        cflm_analysis.write_cflm_point([job], tmp_path / "bad", [0.0], [5.0])


def test_rows_written_in_another_order_give_the_same_point(tmp_path: Path) -> None:
    """The files may hold their rows, each whole, in any order: written from
    the last bunch to the first, the point is the same."""
    forward = _two_hit_bunches(tmp_path / "forward")
    backward = _two_hit_bunches(tmp_path / "backward", reverse=True)
    with h5py.File(_pad_file(backward, "current"), "r") as file:
        assert file["event"][()].tolist() == [1, 0]
    cflm_analysis.write_cflm_point([forward], tmp_path / "a", [0.0, 3.0], [5.0])
    cflm_analysis.write_cflm_point([backward], tmp_path / "b", [0.0, 3.0], [5.0])
    first = json.loads((tmp_path / "a" / "result.json").read_text())
    assert first == json.loads((tmp_path / "b" / "result.json").read_text())
    # 3 uA: only bunch 0, of 4 uA, is above it
    assert first["current_threshold_scan"][1]["triggered_bunches"] == 1
    with (
        h5py.File(tmp_path / "a" / "events.h5", "r") as one,
        h5py.File(tmp_path / "b" / "events.h5", "r") as other,
    ):
        for name in one:
            assert np.array_equal(one[name][()], other[name][()])


def _seed_rows(path: Path, seed: int) -> None:
    """Give a current file the seed of its job and of each of its events."""
    with h5py.File(path, "r+") as file:
        file.attrs["seed"] = np.int64(seed)
        file["event_seed"] = np.array(
            [event_seed(seed, int(number)) for number in file["event"][()]],
            dtype="int64",
        )


def test_a_seeded_current_whose_event_labels_were_swapped_is_refused(
    tmp_path: Path,
) -> None:
    """Swapping the labels 0 and 1 of the currents would give bunch 1 the
    4 uA of bunch 0; the seed of each row is that of its event, so the
    swap is found."""
    job = _two_hit_bunches(tmp_path / "exp")
    path = _pad_file(job, "current")
    _seed_rows(path, 123)
    cflm_analysis.write_cflm_point([job], tmp_path / "out", [3.0], None)
    _renumber(path, [1, 0])
    with pytest.raises(
        ValueError, match=r"event 1 has event_seed \d+, not event_seed\(123, 1\)"
    ):
        cflm_analysis.write_cflm_point([job], tmp_path / "bad", [3.0], None)


@pytest.mark.parametrize("stage", ["deposit", "current", "readout", "reconstruction"])
@pytest.mark.parametrize("events", [[0.9, 1.9], [False, True]])
def test_an_event_column_not_of_integers_is_refused(
    tmp_path: Path, stage: str, events: list[Any]
) -> None:
    """0.9 or False is not bunch 0: the column is refused, not cast."""
    job = _two_hit_bunches(tmp_path / "exp")
    path = (
        nodes_mod.node_dir(job[0], "deposit", job[1]["deposit"]) / "deposit.h5"
        if stage == "deposit"
        else _pad_file(job, stage)
    )
    with h5py.File(path, "r+") as file:
        del file["event"]
        file["event"] = np.array(events)
    with pytest.raises(ValueError, match="integer"):
        cflm_analysis.write_cflm_point([job], tmp_path / "out", [0.0], [5.0])
    assert not (tmp_path / "out" / "result.json").exists()


@pytest.mark.parametrize("hits", [True, False])
def test_a_current_file_of_no_row_at_a_pad_without_drifted_events_gives_no_time_step(
    tmp_path: Path, hits: bool
) -> None:
    """The current slice writes a file of no row for a pad no event is
    drifted for; it is read as no current, and its time step is not taken:
    a job of no hit keeps dt_s NaN."""
    if hits:
        job = _two_hit_bunches(tmp_path / "exp")
        source = _pad_file(job, "current")
    else:
        job = _make_cflm_job(
            tmp_path / "exp", "none", generated_bunches=2, bunch_data={}
        )
        source = _pad_file(_two_hit_bunches(tmp_path / "other"), "current")
    target = _pad_file(job, "current", "I_0_1")
    target.write_bytes(source.read_bytes())
    with h5py.File(target, "r+") as file:
        file.attrs["dt"] = 7e-12
        for name in file:
            if name != "electrodes":
                file[name].resize((0,))
    cflm_analysis.write_cflm_point([job], tmp_path / "out", [0.0], None)
    with h5py.File(tmp_path / "out" / "events.h5", "r") as file:
        step = float(file.attrs["dt_s"])
        peaks = np.asarray(file["peak_current_A"])
    assert step != 7e-12
    assert math.isnan(step) != hits
    assert not peaks[:, PADS.index("I_0_1")].any()


@pytest.mark.parametrize(
    ("unit_key", "si_key", "threshold", "divisor"),
    [
        ("threshold_uA", "threshold_A", 5.0, 1e6),
        ("threshold_uA", "threshold_A", 0.3, 1e6),
        ("threshold_mV", "threshold_V", 0.9, 1e3),
        ("threshold_mV", "threshold_V", 10.0, 1e3),
        # 1.9 / 1e6, 4.1 / 1e3 and 0.05 / 1e6 are one float off the decimal
        ("threshold_uA", "threshold_A", 1.9, 1e6),
        ("threshold_uA", "threshold_A", 0.05, 1e6),
        ("threshold_mV", "threshold_V", 4.1, 1e3),
    ],
)
def test_a_peak_equal_to_the_threshold_does_not_trigger_and_its_neighbours_split(
    unit_key: str, si_key: str, threshold: float, divisor: float
) -> None:
    """The threshold in SI is the decimal config value times 1e-6 (μA) or 1e-3
    (mV), rounded once, so a peak written as that number is not above it; the
    next float up is and the next float down is not."""
    at = float(f"{threshold}e-{round(np.log10(divisor))}")
    peaks = np.zeros((3, len(PADS)))
    peaks[0, 0] = np.nextafter(at, 0.0)
    peaks[1, 0] = at
    peaks[2, 13] = np.nextafter(at, 1.0)
    entries, flags = cflm_analysis._scan_thresholds(
        peaks, [threshold], unit_key=unit_key, si_key=si_key
    )
    assert entries[0][si_key] == at
    assert flags[:, 0].tolist() == [False, False, True]
    assert entries[0]["side_I_triggered_bunches"] == 0
    assert entries[0]["side_II_triggered_bunches"] == 1


def test_a_threshold_in_si_is_its_decimal_value_rounded_once() -> None:
    """Every threshold of 0.001 to 1 in steps of 0.001 is, in A or V, the float
    of the decimal number written with e-6 or e-3; division by 1e6 or 1e3
    differs from it for many of them."""
    values = [i / 1000 for i in range(1, 1001)]
    for unit_key, exponent, divisor in (
        ("threshold_uA", 6, 1e6),
        ("threshold_mV", 3, 1e3),
    ):
        assert [cflm_analysis.to_si(value, unit_key) for value in values] == [
            float(f"{value}e-{exponent}") for value in values
        ]
        assert (
            sum(value / divisor != float(f"{value}e-{exponent}") for value in values)
            > 200
        )
    assert cflm_analysis.to_si(5.0, "threshold_uA") == 5e-6
    assert cflm_analysis.to_si(0.0, "threshold_mV") == 0.0


def _one_published_point(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, str, Path]:
    root = tmp_path / "work" / "cflm"
    root.mkdir(parents=True)
    cfg = json.loads(
        (
            Path(__file__).resolve().parents[2]
            / "src"
            / "raser"
            / "templates"
            / "cflm"
            / "config.json"
        ).read_text(encoding="utf-8")
    )
    cfg["analysis"]["voltage_thresholds_mV"] = [5.0]
    job = _make_cflm_job(
        root,
        "single",
        generated_bunches=3,
        bunch_data={
            0: {
                "I_0_0": {
                    "edep": 0.2,
                    "current_A": [-2.0e-6],
                    "charge_C": -2.0e-16,
                    "voltage_V": 0.015,
                }
            }
        },
    )
    monkeypatch.setitem(workflow_mod.WORKFLOWS, "cflm", CFLM_WORKFLOW)
    monkeypatch.setattr(workflow_mod, "_commit", lambda: "testcommit")
    monkeypatch.setattr(shared_analysis, "batches", lambda jobs: "seed 1: 1 jobs")
    monkeypatch.setattr(
        shared_analysis,
        "jobs_of_points",
        lambda folder, gen: [("default", {}, [job], [])],
    )
    gen = _publishable(root, [("default", {}, [job])], cfg, seed_label="seed_1")
    cflm_analysis.analyse(root, gen)
    node = (root / "points" / gen / "default" / "analysis").resolve()
    return root, gen, node


def test_a_later_key_cannot_hide_a_nonfinite_point_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, gen, node = _one_published_point(tmp_path, monkeypatch)
    path = node / "result.json"
    text = path.read_text()
    for token in ("NaN", "Infinity", "-Infinity", "1e999"):
        path.write_text(text.replace('"total_A":', f'"total_A": {token}, "total_A":'))
        assert json.loads(path.read_text()) == json.loads(text)
        with pytest.raises(
            ValueError, match=rf"result\.json: {token} is not a finite number"
        ):
            cflm_analysis.analyse(root, gen)


def _set(path: list[Any], value: Any) -> Any:
    def edit(result: dict[str, Any]) -> None:
        *head, last = path
        for key in head:
            result = result[key]
        result[last] = value

    return edit


def _drop(path: list[Any]) -> Any:
    def edit(result: dict[str, Any]) -> None:
        *head, last = path
        for key in head:
            result = result[key]
        del result[last]

    return edit


def _reorder_pads(result: dict[str, Any]) -> None:
    result["pads"] = dict(reversed(list(result["pads"].items())))


def _add(key: str, value: Any) -> Any:
    def edit(result: dict[str, Any]) -> None:
        result[key] = value

    return edit


def _half_bunch(result: dict[str, Any]) -> None:
    """4.5 bunches on side I at 0 uA, with the count, its ratio and the side."""
    row = result["current_threshold_scan"][0]
    row["side_I_triggered_bunches"] = 4.5
    row["side_I"] = {"triggered_bunches": 4.5, "trigger_rate": 1.5}


def _no_recorded(result: dict[str, Any]) -> None:
    result["bunches"].update(recorded=0, empty=3)


@pytest.mark.parametrize(
    ("edit", "message"),
    [
        (_set(["bunches", "empty"], 0), r"bunches\.empty is 0, not 2"),
        (_set(["bunches", "recorded"], 4), r"bunches\.recorded is 4, not in \[1, 3\]"),
        (_no_recorded, r"bunches\.recorded is 0, not in \[1, 3\]"),
        (_set(["bunches", "recorded"], 1.0), r"bunches\.recorded is 1\.0, not"),
        (
            _set(["current_threshold_scan", 0, "triggered_bunches"], 400),
            r"current_threshold_scan\[0\]\.triggered_bunches is 400, not 1",
        ),
        (
            _set(["current_threshold_scan", 0, "effective_counts"], -10),
            r"current_threshold_scan\[0\]\.effective_counts is -10",
        ),
        (
            _set(["current_threshold_scan", 0, "relative_precision"], float("nan")),
            r"result\.json: NaN is not a finite number",
        ),
        (
            _set(["current_threshold_scan", 0, "status"], "no_triggers"),
            r"current_threshold_scan\[0\]\.status",
        ),
        (
            _set(["current_threshold_scan", 0, "side_I_triggered_bunches"], 0),
            r"current_threshold_scan\[0\]\.side_I_triggered_bunches is 0, not 1",
        ),
        (_half_bunch, r"current_threshold_scan\[0\]\.side_I_triggered_bunches is 4\.5"),
        (
            _set(["voltage_threshold_scan", 0, "threshold_V"], 5.0),
            r"voltage_threshold_scan\[0\]\.threshold_V is 5\.0, not 0\.005",
        ),
        (
            _drop(["current_threshold_scan", 0, "side_I"]),
            r"current_threshold_scan\[0\] has the keys",
        ),
        (
            _set(["tsc", "total_A"], float("inf")),
            r"result\.json: Infinity is not a finite number",
        ),
        (_set(["tsc", "total_A"], 4.2), r"tsc\.total_A is 4\.2, not -2e-06"),
        (_set(["tsc", "dt_s"], None), r"tsc\.dt_s is None, not 1e-10"),
        (_reorder_pads, r"result\.json\.pads has the keys \['II_2_1'"),
        (_set(["pads", "I_0_0"], {}), r"missing 'reconstructed_events'"),
        (_set(["pads", "I_0_0", "selected_events"], -200), r"selected_events is -200"),
        (_set(["pads", "I_0_0", "selected_events"], True), r"selected_events is True"),
        (
            _set(["pads", "I_0_0", "edep_sum_MeV"], 0.3),
            r"pads\.I_0_0\.edep_sum_MeV is 0\.3",
        ),
        (_drop(["reference"]), r"result\.json has the keys \['bunches'"),
        (_add("extra", 1), r"result\.json has the keys \['reference', .*'extra'\]"),
        (
            _set(["settings", "current_thresholds_uA"], [0.0]),
            r"settings\.current_thresholds_uA",
        ),
        (_set(["window", "jobs"], 0), r"holds jobs 0 to 0, not all in \[0, 0\)"),
    ],
)
def test_a_corrupted_result_is_not_reused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, edit: Any, message: str
) -> None:
    """Every value of result.json is what events.h5 gives: a count, sum or
    key changed alone is found, even when the counts still fit each other."""
    root, gen, node = _one_published_point(tmp_path, monkeypatch)
    path = node / "result.json"
    result = json.loads(path.read_text())
    edit(result)
    path.write_text(json.dumps(result))
    with pytest.raises(ValueError, match=message):
        cflm_analysis.analyse(root, gen)


def _replace(name: str, values: Any) -> Any:
    def damage(file: h5py.File) -> None:
        del file[name]
        file[name] = values

    return damage


def _edit(name: str, change: Any) -> Any:
    def damage(file: h5py.File) -> None:
        values = file[name][()]
        change(values)
        del file[name]
        file[name] = values

    return damage


def _attr(name: str, value: Any) -> Any:
    def damage(file: h5py.File) -> None:
        if value is None:
            del file.attrs[name]
        else:
            file.attrs[name] = value

    return damage


def _set_first(value: float) -> Any:
    def change(values: np.ndarray) -> None:
        values[0, 0] = value

    return change


def _invert_first_column(values: np.ndarray) -> None:
    values[:, 0] = ~values[:, 0]


def _move_first_column(values: np.ndarray) -> None:
    # the one OR of bunch 0 moved to bunch 1: the column still sums to 1
    values[:, 0] = np.roll(values[:, 0], 1)


@pytest.mark.parametrize(
    ("damage", "message"),
    [
        (None, "events.h5 is missing"),
        (
            lambda file: file.attrs.create(
                "pads", list(reversed(PADS)), dtype=h5py.string_dtype()
            ),
            "pads",
        ),
        (_replace("event", np.arange(2)), r"job has shape \(3,\), not \(2,\)"),
        (
            _edit("current_or", _invert_first_column),
            "current_or is not what the peaks give",
        ),
        (
            _edit("current_or", _move_first_column),
            "current_or is not what the peaks give",
        ),
        (_replace("current_or", np.zeros((3, 6), dtype="int64")), "current_or is not"),
        (_replace("tsc_A", np.zeros((3, 24))), r"result\.json\.pads\.I_0_0\.tsc_A"),
        (lambda file: file.__delitem__("tsc_A"), "datasets"),
        (lambda file: file.create_dataset("extra", data=[1]), "datasets"),
        (
            _attr("dt_s", float("inf")),
            r"dt_s is .*inf.*, not a positive time step or NaN",
        ),
        (_attr("dt_s", None), "attributes"),
        (_attr("extra", 1), "attributes"),
        (_replace("job", np.zeros(3, dtype=bool)), "job is bool"),
        (_replace("event", np.arange(3, dtype="float64")), "event is float64"),
        (
            _replace("event", np.array([0, 0, 1])),
            "job 0 has event 0 where the bunch 1 is",
        ),
        (
            _edit("peak_current_A", _set_first(float("nan"))),
            "peak_current_A is not finite",
        ),
        (_edit("tsc_A", _set_first(float("inf"))), "tsc_A is not finite"),
        (
            _edit("edep_MeV", _set_first(0.3)),
            r"pads\.I_-3_0\.hit_bunches is 0, not 1",
        ),
    ],
)
def test_a_corrupted_events_file_is_not_reused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, damage: Any, message: str
) -> None:
    """events.h5 holds what was written and no other: its rows, flags and
    attributes are checked and result.json is recomputed from them."""
    root, gen, node = _one_published_point(tmp_path, monkeypatch)
    events = node / "events.h5"
    if damage is None:
        events.unlink()
    else:
        with h5py.File(events, "a") as file:
            damage(file)
    with pytest.raises(ValueError, match=message):
        cflm_analysis.analyse(root, gen)


def test_a_point_without_currents_keeps_nan_dt_and_refuses_currents(
    tmp_path: Path,
) -> None:
    """A point with no current file writes dt_s = NaN in events.h5 and null in
    result.json, which the check takes; a current value next to it is refused."""
    job = _make_cflm_job(tmp_path / "exp", "none", generated_bunches=2, bunch_data={})
    out = tmp_path / "out"
    cflm_analysis.write_cflm_point([job], out, [0.0], None)
    setting = cflm_analysis.settings([0.0], None)
    result = json.loads((out / "result.json").read_text())
    assert result["tsc"]["dt_s"] is None
    assert result["tsc"]["integrated_charge_C"]["total"] == 0.0
    with h5py.File(out / "events.h5", "r") as file:
        assert np.isnan(file.attrs["dt_s"])
    cflm_analysis._check_result(result, out, settings=setting)
    with h5py.File(out / "events.h5", "a") as file:
        _edit("charge_C", _set_first(1.0e-16))(file)
    with pytest.raises(ValueError, match="dt_s is NaN, yet it holds currents"):
        cflm_analysis._check_result(result, out, settings=setting)


@pytest.mark.parametrize(
    ("old_si", "column", "old_value", "new_value"),
    [
        # e9cdca7bf multiplied: 5 uA became 5.0 * 1e-6, one float below 5e-6
        (
            lambda value, exponent: value * 10.0**exponent,
            5,
            4.9999999999999996e-06,
            5e-06,
        ),
        # 3884a33a1 divided: 0.05 uA became 0.05 / 1e6, one float above 5e-8
        (
            lambda value, exponent: value / 10.0**-exponent,
            1,
            5.0000000000000004e-08,
            5e-08,
        ),
    ],
)
def test_a_form_2_node_is_left_and_a_form_3_node_is_published(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    old_si: Any,
    column: int,
    old_value: float,
    new_value: float,
) -> None:
    """A node of form 2 holds the thresholds of the conversion of its day, and
    its counts are right for them. Form 3 names another node: analysing the
    same generation again publishes a new node rather than refusing the old one."""
    decimal = cflm_analysis.to_si
    monkeypatch.setattr(cflm_analysis, "RESULT_FORM", 2)
    monkeypatch.setattr(
        cflm_analysis,
        "to_si",
        lambda value, unit_key: old_si(value, cflm_analysis.SI_EXPONENT[unit_key]),
    )
    root, gen, old = _one_published_point(tmp_path, monkeypatch)
    written = json.loads((old / "result.json").read_text())
    assert json.loads((old / "node.json").read_text())["inputs"]["form"] == 2
    assert written["current_threshold_scan"][column]["threshold_A"] == old_value

    monkeypatch.setattr(cflm_analysis, "RESULT_FORM", 3)
    monkeypatch.setattr(cflm_analysis, "to_si", decimal)
    # the old node is not what form 3 gives from its events.h5
    with pytest.raises(
        ValueError,
        match=rf"current_threshold_scan\[{column}\]\.threshold_A is {old_value!r}, not {new_value!r}",
    ):
        cflm_analysis._check_result(
            written, old, settings=cflm_analysis.settings_of(root)
        )
    cflm_analysis.analyse(root, gen)
    new = (root / "points" / gen / "default" / "analysis").resolve()
    assert new != old and (old / "result.json").is_file()
    assert json.loads((new / "node.json").read_text())["inputs"]["form"] == 3
    published = json.loads((new / "result.json").read_text())
    assert published["current_threshold_scan"][column]["threshold_A"] == new_value
    assert [
        row["triggered_bunches"] for row in published["current_threshold_scan"]
    ] == [row["triggered_bunches"] for row in written["current_threshold_scan"]]


def test_eight_jobs_of_24_pads_are_found_and_published_by_their_nodes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The jobs come from their node.json files through the real jobs_of_points:
    each job has 24 positions over one deposit, and the eight of them stay eight
    jobs of 121 slices (the join once enumerated 2^24 subsets per deposit)."""
    root = tmp_path / "work" / "cflm"
    root.mkdir(parents=True)
    cfg = json.loads(
        (
            Path(__file__).resolve().parents[2]
            / "src"
            / "raser"
            / "templates"
            / "cflm"
            / "config.json"
        ).read_text(encoding="utf-8")
    )
    record = {
        "seed": 1,
        "slices": {
            piece.name: {"options": {}, "files": {}, "axes": {}}
            for piece in CFLM_WORKFLOW.slices
        },
    }
    nodes_of: dict[str, list[str]] = {}
    for job in range(8):
        scratch, fake = _make_cflm_job(
            tmp_path / f"scratch{job}",
            "j",
            generated_bunches=2,
            bunch_data={
                1: {
                    PADS[3 * job]: {
                        "edep": 0.2,
                        "current_A": [(job + 1) * 1e-6],
                        "charge_C": 1e-16,
                        "voltage_V": 0.015,
                    }
                }
            },
        )
        for name, (inputs, node) in workflow_mod.job_nodes(
            CFLM_WORKFLOW, record, job
        ).items():
            stage = workflow_mod.stage_of(name)
            made = nodes_mod.node_dir(scratch, stage, fake[name])
            part = nodes_mod.start(
                nodes_mod.node_dir(root, stage, node),
                stage,
                inputs,
                {"job": {"run": "seed_1", "index": job}},
            )
            for file in made.glob("*.h5"):
                file.rename(part / file.name)
            nodes_mod.finish(part, notes=nodes_mod.read(made)["notes"])
            nodes_of.setdefault(name, []).append(node)
    field_dir = root.parent / "NJU-PiN" / "field" / "nodes" / "aaaaaaaaaaaa"
    field_dir.mkdir(parents=True)
    measures = {
        name: workflow_mod.measured_thing(CFLM_WORKFLOW, inputs)
        for name, (inputs, _) in workflow_mod.job_nodes(
            CFLM_WORKFLOW, record, 0
        ).items()
    }
    (root / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    rows = {
        "default": {
            "values": {},
            "nodes": {"field": str(field_dir), **nodes_of},
            "measures": measures,
        }
    }
    with workflow_mod.views_lock(root):
        gen = workflow_mod._new_generation(root, "seed_1")
    table = workflow_mod._table_node(root, rows) / "points.json"
    assert workflow_mod.show(root, gen, [(("points.json",), table)])
    monkeypatch.setitem(workflow_mod.WORKFLOWS, "cflm", CFLM_WORKFLOW)
    monkeypatch.setattr(workflow_mod, "_commit", lambda: "testcommit")

    joined: list[int] = []
    join = workflow_mod._joined

    def counted(chains: list[dict[str, str]]) -> list[dict[str, str]]:
        found = join(chains)
        joined.append(len(found))
        return found

    monkeypatch.setattr(workflow_mod, "_joined", counted)
    assert workflow_mod.complete_points(root, gen) == ["default"]
    ((_, _, jobs, apart),) = workflow_mod.jobs_of_points(root, gen)
    assert joined == [8]
    assert apart == []
    assert [len(chain) for _, chain in jobs] == [1 + 5 * len(PADS)] * 8

    cflm_analysis.analyse(root, gen)
    result = json.loads(
        (
            root / "points" / "latest" / "default" / "analysis" / "result.json"
        ).read_text()
    )
    assert result["bunches"] == {"total_bunches": 16, "recorded": 8, "empty": 8}
    assert [result["pads"][PADS[3 * job]]["hit_bunches"] for job in range(8)] == [1] * 8
    # the job j carries (j + 1) μA, so the 3 μA and 5 μA thresholds keep 5 and 3 bunches
    assert [e["triggered_bunches"] for e in result["current_threshold_scan"]] == [
        8,
        8,
        8,
        7,
        5,
        3,
    ]

    # a job number below 0 belongs to no job of the window, even as the first row
    events = (
        root / "points" / "latest" / "default" / "analysis"
    ).resolve() / "events.h5"
    with h5py.File(events, "a") as file:
        job = file["job"][()]
        assert job[:2].tolist() == [0, 0]
        job[:2] = -1
        del file["job"]
        file["job"] = job
    with pytest.raises(ValueError, match=r"holds jobs -1 to 7, not all in \[0, 8\)"):
        cflm_analysis.analyse(root, gen)


def test_a_readout_scan_of_24_pads_is_run_found_and_analysed_point_by_point(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """readout.pre_window_ns = [12.0, 15.0] runs one job per point through the
    real execute and jobs_of_points: both share the deposit and the 24 current
    nodes, and each point is analysed from its own 96 readout..reconstruction
    nodes. The readout of 12 ns peaks at 15 mV and that of 15 ns at 3 mV, so
    only the 12 ns point passes the 5 mV threshold: a mixed job would not."""
    from raser.stages import field as field_stage

    hit = {"edep": 0.2, "current_A": [-4.0e-6], "charge_C": -4.0e-16}
    scratch = {
        window: _make_cflm_job(
            tmp_path / f"scratch{window:g}",
            "s",
            generated_bunches=2,
            bunch_data={0: {"I_0_0": {**hit, "voltage_V": volts}}},
        )
        for window, volts in ((12.0, 0.015), (15.0, 0.003))
    }

    def made(name: str, window: float) -> Path:
        experiment, chain = scratch[window]
        stage = workflow_mod.stage_of(name)
        return nodes_mod.node_dir(experiment, stage, chain[name]) / f"{name}.h5"

    def stub(name: str):  # noqa: ANN202
        def run(kwargs: dict[str, Any]) -> dict[str, int] | None:
            # only the readout reads the window; the files of the others are equal
            window = (
                float(kwargs["pre_window_ns"]) if name.startswith("readout.") else 12.0
            )
            source = made(name, window)
            if not source.exists():
                return {"events": 0}
            shutil.copyfile(source, Path(kwargs["_node_paths"][name]) / f"{name}.h5")
            return None

        return run

    root = tmp_path / "cflm"
    template = Path(__file__).resolve().parents[2] / "src" / "raser" / "templates"
    shutil.copytree(template / "cflm", root)
    cfg = json.loads((root / "config.json").read_text(encoding="utf-8"))
    cfg["readout"]["pre_window_ns"] = [12.0, 15.0]
    cfg["analysis"]["voltage_thresholds_mV"] = [5.0]
    (root / "config.json").write_text(json.dumps(cfg), encoding="utf-8")

    field_dir = tmp_path / "field" / "nodes" / "fakefield"
    field_dir.mkdir(parents=True)
    (field_dir / "node.json").write_text(json.dumps({"state": "done"}))
    monkeypatch.setattr(field_stage, "ready", lambda *a, **kw: field_dir)
    monkeypatch.setattr(field_stage, "stamp", lambda *a, **kw: "fakefield")
    monkeypatch.setattr(field_stage, "view", lambda *a, **kw: None)
    monkeypatch.setattr(workflow_mod, "_commit", lambda: "abc")
    monkeypatch.setattr("raser.supports.seeding.seed_generators", lambda seed: None)
    flow = replace(
        CFLM_WORKFLOW,
        slices=tuple(
            piece if piece.shared else replace(piece, run=stub(piece.name))
            for piece in CFLM_WORKFLOW.slices
        ),
        analysis=None,
    )
    monkeypatch.setitem(workflow_mod.WORKFLOWS, "cflm", flow)
    monkeypatch.setattr(
        workflow_mod,
        "_start",
        lambda wf, kw, folder, indices, alone=False: [
            workflow_mod._run_job(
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
    with project_root_context(root, Cflm.components):
        execute(flow, {"jobs": 1, "batch": False, "mem": 1, "seed": 1, "dry_run": False})
    gen = os.readlink(root / "points" / "latest")
    names = workflow_mod.complete_points(root, gen)
    assert len(names) == 2

    sizes: list[tuple[int, int]] = []
    join = workflow_mod._joined

    def counted(chains: Any, written: Any = None) -> list[dict[str, str]]:
        found = join(chains, written)
        sizes.append((len(chains), len(found)))
        return found

    monkeypatch.setattr(workflow_mod, "_joined", counted)
    collected = workflow_mod.jobs_of_points(root, gen)
    assert [found for _, found in sizes] == [1, 1]
    jobs = {name: found for name, _, found, _ in collected}
    assert sorted(jobs) == sorted(names)
    (first,), (second,) = jobs.values()
    assert len(first[1]) == len(second[1]) == 1 + 5 * len(PADS)
    assert first[1]["deposit"] == second[1]["deposit"]
    for pad in PADS:
        assert first[1][f"current.{pad}"] == second[1][f"current.{pad}"]
        assert first[1][f"readout.{pad}"] != second[1][f"readout.{pad}"]

    cflm_analysis.analyse(root, gen)
    triggered = {}
    for name in names:
        result = json.loads(
            (root / "points" / "latest" / name / "analysis" / "result.json").read_text()
        )
        assert result["bunches"] == {"total_bunches": 2, "recorded": 1, "empty": 1}
        assert result["pads"]["I_0_0"]["max_current_A"] == 4.0e-6
        triggered[name] = result["voltage_threshold_scan"][0]["triggered_bunches"]
    window_of = {
        name: values["readout.pre_window_ns"] for name, values, _, _ in collected
    }
    assert {window_of[name]: count for name, count in triggered.items()} == {
        12.0: 1,
        15.0: 0,
    }

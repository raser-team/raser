"""Isolation checks for analysis statistics and plotting migrated into core/analysis."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from raser.core.analysis.collection import event_collection
from raser.core.analysis.strip_position import incident_place
from raser.core.analysis.timing import load_tables
from raser.core.analysis.timing import point_resolution
from raser.core.analysis.timing import summarize_deposits
from raser.core.current.currents import EventCurrents
from raser.core.current.currents import append_currents
from raser.core.deposit.deposits import Deposits
from raser.core.deposit.deposits import EventDeposits
from raser.core.deposit.deposits import write_deposits
from raser.core.reconstruction.event_table import EventTable
from raser.core.reconstruction.event_table import write_event_table

E = 1.602176634e-19
SOURCE_ROOT = Path(__file__).resolve().parents[3] / "src"


def test_core_analysis_modules_import_without_stages_lifecycle_or_root() -> None:
    script = """
import sys

for blocked in ("raser.stages", "raser.lifecycle", "ROOT"):
    sys.modules[blocked] = None

from raser.core.analysis import (
    across_points,
    collection,
    plots,
    signals,
    strip_position,
    timing,
    waveform_distributions,
)

assert across_points.scan_axis_label("field.voltage") == "Reverse bias [V]"
assert plots.collection_label([0.9, 0.95]) == "Charge collection efficiency"
assert signals.energy_spread([1.0, 3.0])["mean"] == 2.0
assert collection.efficiency_spread([0.8, 1.0])["mean"] == 0.9
assert sys.modules["ROOT"] is None
assert sys.modules["raser.stages"] is None
assert sys.modules["raser.lifecycle"] is None
"""
    completed = subprocess.run(
        [sys.executable, "-c", script],
        env={**os.environ, "PYTHONPATH": str(SOURCE_ROOT)},
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr


def test_core_analysis_collection_timing_and_strip_truth_work_on_plain_paths(
    tmp_path,
) -> None:
    rng = np.random.default_rng(11)
    n_events = 30
    truths = rng.normal(0.0, 1.0e-9, n_events)
    toa = truths + 3.0e-9 + rng.normal(0.0, 2.5e-11, n_events)
    cfd50 = truths + 4.0e-9 + rng.normal(0.0, 2.0e-11, n_events)

    deposit_path = tmp_path / "dep.h5"
    current_path = tmp_path / "cur.h5"
    reco_path = tmp_path / "rec.h5"

    dep_events = [
        EventDeposits(
            i,
            ["Device", "Device"],
            [10.0 + i, 30.0 + i],
            [0.0, 0.0],
            [1.0, 2.0],
            [float(truths[i]) + 5.0e-12, float(truths[i])],
            [0.2, 0.6],
            [200.0, 600.0],
        )
        for i in range(n_events)
    ]
    write_deposits(str(deposit_path), Deposits(n_events, {}, "any", None, dep_events))
    for i in range(n_events):
        append_currents(
            current_path,
            ["top"],
            1.0e-11,
            EventCurrents(
                i,
                0.0,
                np.zeros((1, 2)),
                np.array([-800.0 * E * 0.9]),
                800.0,
                sensitive_pairs=800.0,
            ),
        )
    table = EventTable(
        ["top"],
        3.0e-3,
        5.0e-3,
        (0.5,),
        ["falling"],
        {
            "event": np.arange(n_events, dtype="int64"),
            "selected": np.ones(n_events, dtype=bool),
            "cluster_seed": np.zeros(n_events, dtype="int64"),
            "ToA": toa[:, None],
            "ToT": np.full((n_events, 1), 7.0e-9),
            "CoG": (toa + 1.0e-9)[:, None],
            "amplitude": np.full((n_events, 1), 10.0e-3),
            "baseline": np.zeros((n_events, 1)),
            "noise": np.full((n_events, 1), 1.0e-4),
            "CFD": cfd50[:, None, None],
        },
    )
    write_event_table(reco_path, table)

    loaded = load_tables([("plain", reco_path), ("empty", None)])
    assert len(loaded) == 1
    _, loaded_table = loaded[0]

    efficiencies, charges = event_collection([(current_path, loaded_table)])
    assert efficiencies == pytest.approx(np.full(n_events, 0.9))
    assert charges == pytest.approx(np.full(n_events, 800.0 * E * 0.9))

    resolved = point_resolution([(0, "plain", lambda: summarize_deposits(deposit_path, [None]), loaded_table)])
    assert (resolved["events"], resolved["selected"], resolved["polarity"]) == (
        n_events,
        n_events,
        -1.0,
    )
    assert resolved["times"]["CFD50"]["mean"] == pytest.approx(4.0e-9, abs=1.0e-10)

    deposits = Deposits(n_events, {}, "any", None, dep_events)
    incident = incident_place(deposits)
    # Energy-weighted midpoint of (10 + i, w=0.2) and (30 + i, w=0.6) is 25 + i.
    assert incident[0] == pytest.approx(25.0)
    assert incident[5] == pytest.approx(30.0)

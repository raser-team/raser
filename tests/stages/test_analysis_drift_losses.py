"""The step record of the currents as the point analysis reads it."""

import json
import sys
from pathlib import Path

import h5py
import numpy as np
import pytest

from raser.core.analysis import plots
from raser.core.current.drift import Drifted
from raser.core.current.drift_steps import DriftStepsWriter
from raser.core.current.drift_steps import drift_steps_path
from raser.core.device.build_device import device_json
from raser.core.reconstruction.event_table import empty_signal_event_table
from raser.core.reconstruction.event_table import write_event_table
from raser.stages.analysis import point_tables
from raser.stages.analysis import slice_name
from raser.stages.analysis import write_drift_losses
from raser.stages.analysis import write_point

sys.path.insert(0, str(Path(__file__).parent))
import test_analysis_pixel_position as pixel  # noqa: E402
import test_analysis_point as point  # noqa: E402

DEVICE = "SCIPP-DJ-LGAD-3x3-pixel"  # 50 um thick: 50 bins of 1 um


def _job(folder, events=40, seed=3):
    return pixel._job(folder, device_json(DEVICE), pixel._events(events, np.random.default_rng(seed)))


def _record(job, loss="trapping", mode="deterministic", scale=1.0, position=None):
    """A step record in the current node of `job`: per event one electron
    cluster that loses 2 * scale at z 39.5 um and 3 * scale at z 38.5 um, and
    one hole cluster that loses 1 * scale at z 10.5 um."""
    folder, nodes = job
    currents = point._positioned_slice(folder, nodes, slice_name("current", position))
    path = Path(drift_steps_path(currents))

    def points(z):
        return np.column_stack([np.zeros(len(z)), np.zeros(len(z)), z, np.arange(len(z)) * 1.0e-10])

    with h5py.File(currents) as file, DriftStepsWriter(path, loss, mode) as writer:
        for number in file["event"][:2]:
            electrons = Drifted(
                [-10.0 * scale], [points([40.0, 39.0, 38.0])], ["electrode"], [None], [-5.0 * scale], None,
                [np.array([-8.0, -5.0]) * scale],
            )
            holes = Drifted(
                [10.0 * scale], [points([10.0, 11.0])], ["electrode"], [None], [9.0 * scale], None, [np.array([9.0]) * scale]
            )
            writer.append(number, [(electrons, False), (holes, False)])
    return path


def _zero_triggers(jobs, position=None):
    """Keep the currents and step records, but reconstruct no events."""
    for _, folder, nodes, table in point_tables(jobs, position):
        if position is not None:
            path = point._positioned_slice(folder, nodes, f"trigger.{position}")
            with h5py.File(path, "r+") as file:
                del file["event"], file["trigger_time"]
                file["event"] = np.empty(0, dtype=np.int64)
                file["trigger_time"] = np.empty(0)
        write_event_table(
            point._positioned_slice(folder, nodes, slice_name("reconstruction", position)),
            empty_signal_event_table(
                threshold=table.threshold,
                amplitude_threshold=table.amplitude_threshold,
                fractions=table.fractions,
                electrodes=table.electrodes,
                edges=table.edges,
            ),
        )


def _drawn(monkeypatch):
    calls = []
    original = plots.draw_loss_depth

    def noted(losses, edges, loss, folder):
        calls.append({"losses": losses, "edges": np.array(edges), "loss": loss})
        return original(losses, edges, loss, folder)

    monkeypatch.setattr(plots, "draw_loss_depth", noted)
    return calls


# Deliberate change: the key written, empty or with loss "none", for jobs
# that hold no record; or the form of result.json changed for them.
def test_a_point_whose_jobs_hold_no_record_is_analysed_as_before(tmp_path, monkeypatch) -> None:
    calls = _drawn(monkeypatch)

    error = write_point([_job(tmp_path / "seed_1")], tmp_path / "out")

    assert error is None
    result = json.loads((tmp_path / "out" / "result.json").read_text())
    assert "drift_losses" not in result
    assert calls == [] and not (tmp_path / "out" / "plots" / "drift_loss_depth.png").exists()


# Deliberate change: the losses of the jobs not added up; the label of the
# figure fixed to trapping whatever the record says.
@pytest.mark.parametrize(
    ("loss", "label"),
    [
        ("trapping", "Carriers lost to trapping"),
        ("lifetime", "Carriers lost to lifetime decay"),
        ("trapping_and_lifetime", "Carriers lost to trapping and lifetime decay"),
    ],
)
def test_the_point_entry_reads_the_records_and_names_the_loss_as_they_do(tmp_path, monkeypatch, loss, label) -> None:
    jobs = [_job(tmp_path / "seed_1"), _job(tmp_path / "seed_2", seed=4)]
    _record(jobs[0], loss)
    _record(jobs[1], loss, scale=2.0)
    calls = _drawn(monkeypatch)
    labels = []
    old_label = plots.figures.label

    def record_label(text, unit=None):
        labels.append(text)
        return old_label(text, unit)

    monkeypatch.setattr(plots.figures, "label", record_label)

    error = write_point(jobs, tmp_path / "out")

    assert error is None
    entry = json.loads((tmp_path / "out" / "result.json").read_text())["drift_losses"]
    assert (entry["loss"], entry["mode"], entry["clusters"]) == (loss, "deterministic", 8)
    # two events a job; the second job has twice the carriers
    assert entry["electron"] == {"clusters": 4, "set_off": 60.0, "lost": 30.0, "lost_outside": 0.0, "lost_fraction": 0.5}
    assert entry["hole"] == {"clusters": 4, "set_off": 60.0, "lost": 6.0, "lost_outside": 0.0, "lost_fraction": 0.1}
    assert "gain_electron" not in entry
    (call,) = calls
    assert call["loss"] == loss and label in labels
    assert np.allclose(call["edges"], np.arange(51.0))
    electron = call["losses"]["electron"]["profile"]
    assert (electron[39], electron[38], electron.sum()) == (12.0, 18.0, 30.0)
    assert call["losses"]["hole"]["profile"][10] == 6.0
    for suffix in ("png", "pdf"):
        assert (tmp_path / "out" / "plots" / f"drift_loss_depth.{suffix}").is_file()

    _zero_triggers(jobs)
    write_point(jobs, tmp_path / "no_triggers")
    empty = json.loads((tmp_path / "no_triggers" / "result.json").read_text())
    assert empty["timing"]["events"] == empty["timing"]["selected"] == 0
    assert empty["drift_losses"] == entry
    assert (tmp_path / "no_triggers" / "plots" / "drift_loss_depth.png").is_file()


def test_zero_triggers_keep_the_drift_losses_of_each_position(tmp_path) -> None:
    job = point._two_scopes(tmp_path / "timeres")
    _record(job, position="ref")
    _record(job, position="dut", scale=3.0)
    write_point([job], tmp_path / "triggered")
    full = json.loads((tmp_path / "triggered" / "result.json").read_text())

    for pos in ("ref", "dut"):
        _zero_triggers([job], pos)
    write_point([job], tmp_path / "no_triggers")
    empty = json.loads((tmp_path / "no_triggers" / "result.json").read_text())

    for pos, lost in (("ref", 5.0), ("dut", 15.0)):
        before, after = full["positions"][pos], empty["positions"][pos]
        assert before["timing"]["events"] == 1
        assert after["timing"]["events"] == 0
        assert after["drift_losses"] == before["drift_losses"]
        assert after["drift_losses"]["electron"]["lost"] == lost


@pytest.mark.parametrize(
    ("loss", "message"),
    [
        (None, r"1 of its 2 jobs hold a step record, .*drift_steps\.dut\.h5 is not there"),
        ("lifetime", "its step records differ in loss and mode"),
    ],
)
def test_zero_triggers_still_require_consistent_records_per_position(
    tmp_path, loss, message
) -> None:
    jobs = [point._two_scopes(tmp_path / seed) for seed in ("seed_1", "seed_2")]
    for job in jobs:
        _record(job, position="ref")
    _record(jobs[0], position="dut")
    if loss is not None:
        _record(jobs[1], position="dut", loss=loss)
    for pos in ("ref", "dut"):
        _zero_triggers(jobs, pos)

    with pytest.raises(ValueError, match=f"the point 'dut': {message}"):
        write_point(jobs, tmp_path / "no_triggers")


# Deliberate change: a record without loss drawn as a flat line named
# trapping, or left out of the result so that it reads as no record.
def test_a_record_without_loss_is_reported_and_not_drawn(tmp_path, monkeypatch) -> None:
    job = _job(tmp_path / "seed_1")
    folder, nodes = job
    with DriftStepsWriter(folder / "nodes" / "current" / nodes["current"] / "drift_steps.h5", "none", "deterministic") as writer:
        still = np.array([[0.0, 0.0, 20.0, 0.0], [0.0, 0.0, 10.0, 1.0e-10]])
        writer.append(0, [(Drifted([-7.0], [still], ["electrode"], [None], None), False)])
    calls = _drawn(monkeypatch)
    result: dict[str, dict] = {}

    write_drift_losses(result, point_tables([job]), tmp_path / "plots")

    assert result["drift_losses"] == {
        "loss": "none", "mode": "deterministic", "clusters": 1,
        "electron": {"clusters": 1, "set_off": 7.0, "lost": 0.0, "lost_outside": 0.0, "lost_fraction": 0.0},
    }
    assert calls == []


# Deliberate change: the jobs without a record skipped, so the loss of a
# part of the point is written as that of the point.
def test_a_point_of_jobs_with_and_without_a_record_is_refused(tmp_path) -> None:
    jobs = [_job(tmp_path / "seed_1"), _job(tmp_path / "seed_2", seed=4)]
    _record(jobs[0])

    with pytest.raises(ValueError, match=r"the point: 1 of its 2 jobs hold a step record, .*drift_steps\.h5 is not there"):
        write_drift_losses({}, point_tables(jobs), tmp_path / "plots")

    _zero_triggers(jobs)
    with pytest.raises(
        ValueError,
        match=r"1 of its 2 jobs hold a step record, .*drift_steps\.h5 is not there",
    ):
        write_point(jobs, tmp_path / "no_triggers")


# Deliberate change: the loss of the first record taken for all, so a
# lifetime decay is added to trapping under the name of trapping.
def test_records_of_different_losses_are_not_added(tmp_path) -> None:
    jobs = [_job(tmp_path / "seed_1"), _job(tmp_path / "seed_2", seed=4)]
    _record(jobs[0], "trapping")
    _record(jobs[1], "lifetime")

    with pytest.raises(ValueError, match="its step records differ in loss and mode"):
        write_drift_losses({}, point_tables(jobs), tmp_path / "plots")

    _zero_triggers(jobs)
    with pytest.raises(ValueError, match="its step records differ in loss and mode"):
        write_point(jobs, tmp_path / "no_triggers")

"""The optional step record of the currents: drift_steps.h5."""

import sys
from pathlib import Path
from types import SimpleNamespace

import h5py
import numpy as np
import pytest

from raser.core.current.cal_current import CalCurrent
from raser.core.current.cal_current import write_induced_currents
from raser.core.current.drift import Drifted
from raser.core.current.drift_steps import DriftStepsWriter
from raser.core.current.drift_steps import drift_steps_path
from raser.core.current.drift_steps import read_drift_steps
from raser.core.current.drift_steps import step_losses
from raser.core.deposit.deposits import Deposits, EventDeposits, write_deposits

sys.path.insert(0, str(Path(__file__).parent))
from test_current_gain_time_axis import _lgad, _UniformField  # noqa: E402

RATE_E = 2.0e8  # [1/s]
RATE_H = 5.0e7  # [1/s]
TAU = {"electron_lifetime": 4.0e-9, "hole_lifetime": 9.0e-9}


class _Trapping(_UniformField):
    """The uniform field, with electrons trapped at RATE_E and holes at RATE_H everywhere."""

    def get_trap_e(self, x, y, z):
        return RATE_E

    def get_trap_h(self, x, y, z):
        return RATE_H


def _device(avalanche=False, **keys):
    return SimpleNamespace(
        **{**vars(_lgad()), "has_avalanche": avalanche, "is_strip": False, "is_pixel": False, **keys}
    )


def _deposits(tmp_path):
    """Two events: one of two deposits, one of one."""
    path = tmp_path / "deposit.h5"
    events = [
        EventDeposits(4, ["d", "d"], [50.0, 50.0], [50.0, 50.0], [25.0, 40.0], [0.0, 0.0], [0.01, 0.01], pairs=[100.0, 60.0]),
        EventDeposits(9, ["d"], [50.0], [50.0], [10.0], [0.0], [0.01], pairs=[80.0]),
    ]
    write_deposits(str(path), Deposits(2, {}, "any", None, events))
    return str(path)


def _written(tmp_path, device, field=None, **keywords):
    currents = tmp_path / "current.h5"
    write_induced_currents(
        _deposits(tmp_path), str(currents), device, _Trapping() if field is None else field, 0, None, seed=3, **keywords
    )
    return currents


def _datasets(path):
    with h5py.File(path, "r") as file:
        return {name: file[name][()] for name in file}, dict(file.attrs)


# Deliberate change: the step ends kept by changing what `end_remaining` or
# the binned current is computed from; or the record written without being
# asked for.
def test_the_currents_are_the_same_with_and_without_the_step_record(tmp_path) -> None:
    device = _device(enable_trapping=True)
    (tmp_path / "off").mkdir()
    (tmp_path / "on").mkdir()

    off = _written(tmp_path / "off", device)
    on = _written(tmp_path / "on", device, record_steps=True)

    assert not Path(drift_steps_path(off)).exists()
    assert Path(drift_steps_path(on)).is_file()
    data_off, attrs_off = _datasets(off)
    data_on, attrs_on = _datasets(on)
    assert set(data_off) == set(data_on) and set(attrs_off) == set(attrs_on)
    for name, values in data_off.items():
        assert np.array_equal(values, data_on[name], equal_nan=values.dtype.kind == "f"), name
    for name, value in attrs_off.items():
        assert np.array_equal(value, attrs_on[name]), name
    # and nothing of the folder is left of the writing
    assert sorted(path.name for path in (tmp_path / "on").iterdir()) == ["current.h5", "deposit.h5", "drift_steps.h5"]


# Deliberate change: the carriers at the stop of a cluster taken from another
# array once the step ends are kept, or the step ends kept without the flag.
def test_keeping_the_step_ends_leaves_the_stop_counts_and_the_current_as_they_were() -> None:
    device = _device(enable_trapping=True)
    made = {
        flag: CalCurrent(
            device, _Trapping(), [100.0, 60.0], [[50.0, 50.0, 25.0, 0.0], [50.0, 50.0, 40.0, 0.0]],
            keep_drift_paths=False, seed=5, record_steps=flag,
        )
        for flag in (False, True)
    }
    for name in ("electron_system", "hole_system"):
        off, on = getattr(made[False], name), getattr(made[True], name)
        assert off.end_remaining == on.end_remaining
        assert off.step_ends is None and off.paths == []
        assert [float(end[-1]) for end in on.step_ends] == on.end_remaining
    assert np.array_equal(made[False].sparse_current, made[True].sparse_current)
    assert np.array_equal(made[False].sparse_charge, made[True].sparse_charge)
    assert made[False].ends == made[True].ends
    # the paths kept for the pictures do not bring the step ends with them
    drawn = CalCurrent(
        device, _Trapping(), [100.0], [[50.0, 50.0, 25.0, 0.0]], keep_drift_paths=True, seed=5
    )
    assert len(drawn.electron_system.paths) == 1 and drawn.electron_system.step_ends is None


# Deliberate change: the step ends written of the step averages (`remaining`);
# electrons and holes given one rate; the sign of the carriers dropped; the
# clusters of an event put under another event number.
def test_the_record_holds_the_exponential_loss_of_each_carrier_by_event_and_cluster(tmp_path) -> None:
    record = read_drift_steps(drift_steps_path(_written(tmp_path, _device(enable_trapping=True), record_steps=True)))

    assert (record.loss, record.mode) == ("trapping", "deterministic")
    assert record.event.tolist() == [4, 4, 4, 4, 9, 9]
    # of each event the electrons first, then the holes, in the order of its deposits
    assert record.carriers.tolist() == [-100.0, -60.0, 100.0, 60.0, -80.0, 80.0]
    assert not record.gain.any()
    lost_of = {}
    for k in range(len(record)):
        cluster = record.cluster(k)
        rate = RATE_E if cluster.carriers < 0 else RATE_H
        assert len(cluster.path) == record.points[k] > 2
        assert cluster.path[0].tolist() == [50.0, 50.0, {0: 25.0, 1: 40.0, 2: 25.0, 3: 40.0, 4: 10.0, 5: 10.0}[k], 0.0]
        elapsed = cluster.path[1:, 3] - cluster.path[0, 3]
        assert np.allclose(cluster.step_end, cluster.carriers * np.exp(-rate * elapsed), rtol=1e-12, atol=0)
        lost, middle = step_losses(cluster)
        assert np.all(lost > 0)
        # what the steps lost is what set off less what arrived
        assert lost.sum() == pytest.approx(abs(cluster.carriers) - abs(cluster.step_end[-1]), rel=1e-12, abs=0)
        assert np.allclose(middle, (cluster.path[:-1, :3] + cluster.path[1:, :3]) / 2, rtol=0, atol=0)
        lost_of[k] = lost.sum() / abs(cluster.carriers)
    # electrons drift down from 25 um in 10 kV/cm: at RATE_E they lose more of
    # themselves than the holes of the same deposit, which are trapped a quarter as fast
    assert lost_of[0] > lost_of[2] > 0


# Deliberate change: every loss named "trapping", so that a lifetime decay,
# alone or beside trapping, is read as trapped carriers.
@pytest.mark.parametrize(
    ("keys", "loss", "rates"),
    [
        ({"enable_trapping": False, "enable_lifetime_decay": True, **TAU}, "lifetime", (1 / 4.0e-9, 1 / 9.0e-9)),
        (
            {"enable_trapping": True, "enable_lifetime_decay": True, **TAU},
            "trapping_and_lifetime",
            (RATE_E + 1 / 4.0e-9, RATE_H + 1 / 9.0e-9),
        ),
    ],
)
def test_a_lifetime_decay_is_not_recorded_as_trapping(tmp_path, keys, loss, rates) -> None:
    record = read_drift_steps(drift_steps_path(_written(tmp_path, _device(**keys), record_steps=True)))

    assert record.loss == loss
    for k in range(len(record)):
        cluster = record.cluster(k)
        rate = rates[0] if cluster.carriers < 0 else rates[1]
        elapsed = cluster.path[1:, 3] - cluster.path[0, 3]
        assert np.allclose(cluster.step_end, cluster.carriers * np.exp(-rate * elapsed), rtol=1e-12, atol=0)


# Deliberate change: a record without loss left without step ends, or filled
# with zeros, which reads as every carrier lost in the first step.
def test_without_any_loss_every_step_ends_with_the_carriers_that_set_off(tmp_path) -> None:
    record = read_drift_steps(drift_steps_path(_written(tmp_path, _device(), _UniformField(), record_steps=True)))

    assert record.loss == "none"
    assert len(record) == 6
    for k in range(len(record)):
        cluster = record.cluster(k)
        assert np.all(cluster.step_end == cluster.carriers)
        assert np.all(step_losses(cluster)[0] == 0.0)


# Deliberate change: the gain clusters left out of the record, or written
# without their mark.
def test_the_clusters_of_the_gain_are_recorded_and_marked(tmp_path) -> None:
    record = read_drift_steps(
        drift_steps_path(_written(tmp_path, _device(avalanche=True, enable_trapping=True), record_steps=True))
    )

    assert record.gain.any() and not record.gain.all()
    for number in (4, 9):
        primary = record.carriers[(record.event == number) & ~record.gain]
        gained = record.carriers[(record.event == number) & record.gain]
        assert primary.sum() == 0.0  # as many electrons as holes
        assert len(gained) > 0 and gained.sum() == pytest.approx(0.0, abs=1e-9)
        # within an event the primary clusters come first
        marks = record.gain[record.event == number]
        assert marks.tolist() == sorted(marks.tolist())


# Deliberate change: the offsets of the paths counted in steps instead of
# points, which shifts every cluster after one without a step.
def test_a_cluster_that_stopped_where_it_set_off_has_no_step_and_shifts_no_other(tmp_path) -> None:
    still = np.array([[1.0, 2.0, 3.0, 0.0]])
    moved = np.array([[1.0, 2.0, 3.0, 0.0], [1.0, 2.0, 5.0, 1.0e-10], [1.0, 2.0, 9.0, 2.0e-10]])
    electrons = Drifted([-7.0, -5.0], [still, moved], ["no_field", "electrode"], [None, None], [-7.0, -3.0], None, [np.array([]), np.array([-4.0, -3.0])])
    path = tmp_path / "drift_steps.h5"
    with DriftStepsWriter(path, "trapping", "deterministic") as writer:
        writer.append(2, [(electrons, False), (None, False)])
        writer.append(3, [(None, False)])
        writer.append(6, [(Drifted([5.0], [moved], ["electrode"], [None], None), True)])

    record = read_drift_steps(path)

    assert record.event.tolist() == [2, 2, 6]
    assert record.points.tolist() == [1, 3, 3]
    first, second, third = (record.cluster(k) for k in range(3))
    assert (first.reason, len(first.step_end), first.path.tolist()) == ("no_field", 0, still.tolist())
    lost, middle = step_losses(first)
    assert lost.shape == (0,) and middle.shape == (0, 3)
    assert second.step_end.tolist() == [-4.0, -3.0]
    lost, middle = step_losses(second)
    assert lost.tolist() == [1.0, 1.0]
    assert middle.tolist() == [[1.0, 2.0, 4.0], [1.0, 2.0, 7.0]]
    assert (third.gain, third.step_end.tolist()) == (True, [5.0, 5.0])
    with pytest.raises(IndexError, match="cluster 3 of a record of 3 clusters"):
        record.cluster(3)


# Deliberate change: a missing record read as an empty one, so a node written
# before the setting looks like a device that lost nothing.
def test_a_node_written_without_the_setting_has_no_record_to_read(tmp_path) -> None:
    currents = _written(tmp_path, _device(enable_trapping=True))

    with pytest.raises(FileNotFoundError, match=r"drift_steps\.h5: no step record; .* without current\.record_steps"):
        read_drift_steps(drift_steps_path(currents))


def test_a_position_without_events_writes_a_record_without_clusters(tmp_path) -> None:
    currents = tmp_path / "current.ref.h5"

    write_induced_currents(
        _deposits(tmp_path), str(currents), _device(enable_trapping=True), None, detector="ref", record_steps=True
    )

    assert drift_steps_path(currents) == str(tmp_path / "drift_steps.ref.h5")
    record = read_drift_steps(drift_steps_path(currents))
    assert len(record) == 0 and record.path.shape == (0, 4) and record.loss == "trapping"


def test_the_record_is_named_after_a_currents_file_only() -> None:
    with pytest.raises(ValueError, match="is not a currents file"):
        drift_steps_path("/somewhere/readout.h5")


# Deliberate change: the record drawing from the trapping stream once more,
# which moves every draw of the current after it; or the step ends of a
# stochastic cluster written as its step averages, which are half counts.
@pytest.mark.parametrize("avalanche", [False, True])
def test_stochastic_trapping_draws_the_same_with_the_record_and_records_whole_carriers(tmp_path, avalanche) -> None:
    device = _device(avalanche=avalanche, enable_trapping=True, trapping_model={"mode": "stochastic"})
    (tmp_path / "off").mkdir()
    (tmp_path / "on").mkdir()

    off = _written(tmp_path / "off", device)
    on = _written(tmp_path / "on", device, record_steps=True)

    data_off, _ = _datasets(off)
    data_on, _ = _datasets(on)
    for name, values in data_off.items():
        assert np.array_equal(values, data_on[name], equal_nan=values.dtype.kind == "f"), name
    record = read_drift_steps(drift_steps_path(on))
    assert (record.loss, record.mode) == ("trapping", "stochastic")
    assert record.gain.any() == avalanche
    lost_any = False
    for k in range(len(record)):
        cluster = record.cluster(k)
        if not len(cluster.step_end):
            continue
        # one draw a step: whole carriers of the cluster, never more of them than before
        unit = cluster.carriers / max(int(round(abs(cluster.carriers))), 1)
        counts = cluster.step_end / unit
        assert np.allclose(counts, np.round(counts), rtol=0, atol=1e-9)
        assert np.all(np.diff(np.concatenate(([abs(cluster.carriers)], np.abs(cluster.step_end)))) <= 1e-9)
        lost_any = lost_any or step_losses(cluster)[0].sum() > 0
    assert lost_any


def test_disabling_record_steps_retires_stale_drift_steps_companion(tmp_path) -> None:
    currents = _written(tmp_path, _device(enable_trapping=True), record_steps=True)
    steps_file = Path(drift_steps_path(currents))
    assert steps_file.is_file()

    # Rewriting the same currents destination without record_steps must remove the old companion.
    _written(tmp_path, _device(enable_trapping=True), record_steps=False)
    assert Path(currents).is_file()
    assert not steps_file.exists()


def test_failed_second_rename_restores_previous_current_and_drift_steps_pair(tmp_path, monkeypatch) -> None:
    import os
    from raser.core.current import cal_current

    currents = Path(_written(tmp_path, _device(enable_trapping=True), record_steps=True))
    steps_file = Path(drift_steps_path(currents))
    old_currents = currents.read_bytes()
    old_steps = steps_file.read_bytes()

    real_replace = os.replace

    def fail_on_steps(src, dst):
        if os.path.abspath(dst) == os.path.abspath(steps_file):
            raise OSError("simulated rename failure on drift_steps.h5")
        return real_replace(src, dst)

    monkeypatch.setattr(cal_current.os, "replace", fail_on_steps)
    with pytest.raises(OSError, match="simulated rename failure"):
        _written(tmp_path, _device(enable_trapping=False), record_steps=True)

    assert currents.read_bytes() == old_currents
    assert steps_file.read_bytes() == old_steps


def test_cluster_offsets_handle_one_point_cluster_between_longer_paths(tmp_path) -> None:
    p0 = np.array([[0.0, 0.0, 1.0, 0.0], [0.0, 0.0, 4.0, 1e-10]])
    p1 = np.array([[1.0, 2.0, 3.0, 0.0]])
    p2 = np.array([[2.0, 0.0, 5.0, 0.0], [2.0, 0.0, 7.0, 1e-10], [2.0, 0.0, 9.0, 2e-10]])
    electrons = Drifted(
        [-10.0, -7.0, -5.0],
        [p0, p1, p2],
        ["electrode", "no_field", "electrode"],
        [None, None, None],
        [-8.0, -7.0, -2.0],
        None,
        [np.array([-8.0]), np.array([]), np.array([-4.0, -2.0])],
    )
    path = tmp_path / "drift_steps.h5"
    with DriftStepsWriter(path, "trapping", "deterministic") as writer:
        writer.append(1, [(electrons, False)])

    record = read_drift_steps(path)
    c0, c1, c2 = (record.cluster(k) for k in range(3))
    assert c0.path.tolist() == p0.tolist() and c0.step_end.tolist() == [-8.0]
    assert c1.path.tolist() == p1.tolist() and c1.step_end.tolist() == []
    assert c2.path.tolist() == p2.tolist() and c2.step_end.tolist() == [-4.0, -2.0]


def test_replacing_pair_refuses_existing_directory_and_preserves_contents(tmp_path) -> None:
    target_dir = tmp_path / "current.h5"
    target_dir.mkdir()
    notes = target_dir / "notes.txt"
    notes.write_text("keep me")

    with pytest.raises(IsADirectoryError):
        _written(tmp_path, _device(enable_trapping=True), record_steps=True)

    assert target_dir.is_dir() and not target_dir.is_symlink()
    assert notes.read_text() == "keep me"


def test_failed_stale_companion_unlink_restores_previous_currents(tmp_path, monkeypatch) -> None:
    import os
    from raser.core.current import cal_current

    currents = Path(_written(tmp_path, _device(enable_trapping=True), record_steps=True))
    steps_file = Path(drift_steps_path(currents))
    old_currents = currents.read_bytes()
    old_steps = steps_file.read_bytes()

    real_unlink = os.unlink

    def deny_steps_unlink(path, *args, **kwargs):
        if os.path.abspath(path) == os.path.abspath(steps_file):
            raise PermissionError("simulated unlink denial")
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(cal_current.os, "unlink", deny_steps_unlink)
    with pytest.raises(PermissionError, match="simulated unlink denial"):
        _written(tmp_path, _device(enable_trapping=False), record_steps=False)

    assert currents.read_bytes() == old_currents
    assert steps_file.read_bytes() == old_steps


def test_replacing_pair_restores_relative_symlink_and_keeps_backup_on_restore_failure(tmp_path, monkeypatch) -> None:
    import os
    from raser.core.current import cal_current

    old_file = tmp_path / "old.h5"
    old_file.write_bytes(b"old-target")
    currents = tmp_path / "current.h5"
    currents.symlink_to("old.h5")
    steps_file = tmp_path / "drift_steps.h5"

    real_replace = os.replace

    def fail_steps_publish(src, dst):
        if os.path.abspath(dst) == os.path.abspath(steps_file):
            raise OSError("second rename failed")
        return real_replace(src, dst)

    monkeypatch.setattr(cal_current.os, "replace", fail_steps_publish)
    with pytest.raises(OSError, match="second rename failed"):
        with cal_current._replacing_pair(currents, record_steps=True) as (written, steps_written):
            Path(written).write_bytes(b"new-current")
            assert steps_written is not None
            Path(steps_written).write_bytes(b"new-steps")

    assert currents.is_symlink() and os.readlink(currents) == "old.h5"
    assert currents.read_bytes() == b"old-target"

    # If restoration itself fails, keep the staging folder holding the backup and report its path.
    calls = {"count": 0}

    def fail_publish_and_restore(src, dst):
        calls["count"] += 1
        if os.path.abspath(dst) == os.path.abspath(steps_file):
            raise OSError("publish failed")
        if calls["count"] >= 4:
            raise OSError("restore failed")
        return real_replace(src, dst)

    monkeypatch.setattr(cal_current.os, "replace", fail_publish_and_restore)
    with pytest.raises(OSError, match="failed to restore .* from backup"):
        with cal_current._replacing_pair(currents, record_steps=True) as (written, steps_written):
            Path(written).write_bytes(b"new-current-2")
            assert steps_written is not None
            Path(steps_written).write_bytes(b"new-steps-2")

    backups = [
        p / ".prev.current.h5"
        for p in tmp_path.iterdir()
        if p.name.startswith(".current.h5.") and os.path.lexists(p / ".prev.current.h5")
    ]
    assert len(backups) == 1 and backups[0].is_symlink() and os.readlink(backups[0]) == "old.h5"

"""Check the saved vertex truth against observer launches and individual tracks."""

import json
import os
import subprocess
import sys
from pathlib import Path

import h5py
import numpy as np
import pytest

from raser.core.deposit.along_beam import project_primaries, single_primary_slope
from raser.core.deposit.deposits import read_deposits, write_deposits
from raser.core.deposit.simulate_deposits import (
    DEVICE_ALONE,
    PrimaryStart,
    layout_of,
    write_simulated_deposits,
)
from raser.core.deposit.source_pose import source_of
from raser.core.device.build_device import Detector
from raser.stages.deposit import deposits
from raser.supports import process
from raser.supports.seeding import event_seed

pytestmark = [pytest.mark.geant4, pytest.mark.slow]
SETUP = dict(
    DEVICE_ALONE,
    source={"at": [-100, 50, 0], "towards": [0, 0, 1000]},
    along_beam=[
        "source",
        {"gap": 1000},
        dict(
            slot="Device",
            rotation_x=-5,
            rotation_y=15,
            rotation_z=90,
            facing="downstream",
        ),
    ],
)


def _transport(case):
    device = Detector("HPK-Si-PiN")
    if case in ("muon", "electron"):
        source = source_of({"source": {"name": "beam/" + case}})
        deposits(
            dict(
                det_name=device.det_name,
                _files=dict(source=source, device=device.device_dict, g4setup=SETUP),
                _node_paths={"deposit": "."},
                seed=7,
                fano=True,
                require="any",
                generated_per_job=2,
                generated_limit=2,
                plots=0,
            )
        )
        return
    if case == "cflm":
        from raser.supports.components import load_component
        from raser.supports.paths import project_root_context
        from raser_app.cflm.deposits import bunch_deposits

        with project_root_context(None, ("raser_app/cflm",)):
            _, bunch = load_component("source", "cflm_p1")
        bunch["BeamOn"] = 10
        write_deposits("deposit.h5", bunch_deposits(Detector("NJU-PiN"), bunch, 1))
        return

    class Filter:
        def primary(self, event, particles):
            if case == "drop":
                return [p for p in particles if p[0] == 11]
            if case == "empty":
                return []
            return None

        def event(self, event, energies, first_times):
            return event != 8

    launches = PrimaryStart()
    observers = []
    if case in ("Am241", "Sr90"):
        source = source_of({"source": {"name": "decay/" + case}})
        source.pop("collimator", None)
        source["par_cone"] = 1
    else:
        source = source_of({"source": {"name": "beam/muon"}})
        electron = dict(par_type="e-", par_randx=50, par_randy=70)
        if case == "miss":
            electron["offset"] = [10000, 0, 0]
        source["particles"] = [{}, electron]
        observers = [launches, Filter()]
    write_simulated_deposits(
        "deposit.h5",
        {"Device": device},
        source,
        SETUP,
        None,
        7,
        {"Device": (None, None)},
        "any",
        None,
        generated=1 if case == "replay" else 3,
        generated_limit=3,
        observers=observers,
        start_event=9 if case == "replay" else 7,
        event_seed=event_seed(7, 9) if case == "replay" else None,
    )
    Path("starts.json").write_text(json.dumps(launches.starts))


def _run(case):
    path = Path(__file__).resolve()
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(
        [str(path.parents[3] / "src"), env.get("PYTHONPATH", "")]
    )
    subprocess.run([sys.executable, str(path), case], check=True, env=env)
    return read_deposits("deposit.h5")


def _slot():
    return layout_of({"Device": Detector("HPK-Si-PiN")}, SETUP).slot("Device")


def _world(record):
    return np.column_stack((record.primary_dx, record.primary_dy, record.primary_dz))


@pytest.mark.parametrize("case", ["muon", "electron"])
def test_oblique_beam_through_rotated_stage(case):
    batch = _run(case)
    slot = _slot()
    expected = np.array([100, -50, 1000]) / np.linalg.norm([100, -50, 1000])
    local = np.array(slot.matrix).T @ expected
    assert len(batch.events) == 2
    for record in batch.events:
        assert record.primary_count == 1 and record.primary_track_id == [1]
        assert (1, 0) in zip(record.track_id, record.parent_id)
        np.testing.assert_allclose(_world(record), [expected], rtol=0, atol=1e-15)
        x, y, forward, u = single_primary_slope(slot, record)
        assert not forward
        np.testing.assert_allclose(u, local, rtol=0, atol=1e-15)
        np.testing.assert_allclose([x, y], local[:2] / local[2], rtol=0, atol=1e-15)


@pytest.mark.parametrize("case", ["both", "drop", "miss", "empty"])
def test_post_filter_launches_and_actual_primary_step_ids(case):
    batch = _run(case)
    starts = json.loads(Path("starts.json").read_text())
    assert batch.generated_events == 3
    assert (
        batch.dropped_primaries == {"both": 0, "drop": 3, "miss": 0, "empty": 6}[case]
    )
    if case == "empty":
        assert batch.events == [] and not starts and batch.vetoed_events == 0
        assert batch.primary_schema == "tracked"
        with h5py.File("deposit.h5") as f:
            for name in ("count", "track_id", "dx", "dy", "dz"):
                assert f["primary_" + name].shape == (0,)
        return
    assert batch.vetoed_events == 1 and [e.event for e in batch.events] == [7, 9]
    assert set(starts) == {"7", "9"}
    slot = _slot()
    for record in batch.events:
        assert record.event_seed == event_seed(7, record.event)
        launched = starts[str(record.event)]
        assert record.primary_count == len(launched) == (1 if case == "drop" else 2)
        assert record.primary_track_id == ([1] if case == "drop" else [1, 2])
        expected = np.array([p[4:7] for p in launched])
        np.testing.assert_allclose(_world(record), expected, atol=1e-15, rtol=0)
        tracks = {
            (track, pdg)
            for track, parent, pdg in zip(
                record.track_id, record.parent_id, record.pdg, strict=True
            )
            if parent == 0
        }
        assert (
            tracks
            == {"drop": {(1, 11)}, "both": {(1, 13), (2, 11)}, "miss": {(1, 13)}}[case]
        )
        results = project_primaries(slot, record)
        assert results is not None
        assert [p.track_id for p in results] == record.primary_track_id
        for projection, local in zip(results, expected @ slot.matrix, strict=True):
            assert projection.status == "ok" and projection.local_direction is not None
            np.testing.assert_allclose(
                projection.local_direction, local, atol=1e-15, rtol=0
            )
        if case == "drop":
            assert single_primary_slope(slot, record)[2] is False
        else:
            assert len(results) == 2 and results[0].slope_x != results[1].slope_x
            with pytest.raises(ValueError, match="multi_primary"):
                single_primary_slope(slot, record)
    if case == "both":
        replay = _run("replay")
        assert replay.events == [e for e in batch.events if e.event == 9]


@pytest.mark.parametrize("case", ["Am241", "Sr90"])
def test_stationary_nuclide_has_no_launch_direction(case):
    batch = _run(case)
    assert batch.events
    for record in batch.events:
        assert record.primary_count == 1 and record.primary_track_id == [1]
        assert np.isnan(_world(record)).all()
        assert 0 not in record.parent_id and min(record.parent_id) > 0
        with pytest.raises(ValueError, match="directionless"):
            single_primary_slope(_slot(), record)


def test_native_cflm_has_no_primary_columns():
    batch = _run("cflm")
    assert batch.generated_events == 10 and batch.primary_schema is None
    assert batch.events and all(sum(r.e) > 0 for r in batch.events)
    write_deposits("copy.h5", batch)
    assert read_deposits("copy.h5") == batch
    for path in ("deposit.h5", "copy.h5"):
        with h5py.File(path) as file:
            assert not any(k.startswith("primary_") for k in file)


if __name__ == "__main__":
    try:
        _transport(sys.argv[1])
    finally:
        process.close()

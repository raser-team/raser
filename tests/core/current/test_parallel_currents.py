"""Seeded currents through real field loaders and spawn workers."""

import json
import multiprocessing
import os
import pickle
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import h5py
import numpy as np
import pytest

from raser.core.current import cal_current as current
from raser.core.deposit.deposits import Deposits, EventDeposits, write_deposits
from raser.core.device.build_device import device_json
from raser.stages import current as stage
from raser.stages.field import signal_device

_THREADS = (
    "OMP_NUM_THREADS",
    "OPENBLAS_NUM_THREADS",
    "MKL_NUM_THREADS",
    "NUMEXPR_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS",
)


def _field(directory, dimension, mesh=5):
    """A 50 um silicon pad with nonzero trapping and a thin 1D gain layer."""
    name = "HPK-Si-LGAD" if dimension == 1 else "HPK-Si-PiN"
    definition = device_json(name)
    definition.update(field_dimension=dimension, enable_trapping=True)
    device = signal_device(definition)
    z = np.linspace(0, 50e-4, 101 if dimension == 1 else mesh)
    if dimension == 1:
        points = z
        field = np.where((z[:-1] >= 1e-4) & (z[:-1] < 2e-4), 2.4e5, 2e4)
        potential = np.r_[0, -np.cumsum(field * np.diff(z))]
    else:
        points = np.array(
            [(depth, x) for depth in z for x in np.linspace(0, 1300e-4, mesh)]
        )
        z = points[:, 0]
        potential = -4e4 * z
    for filename, values in (
        ("Potential_200V", potential),
        ("NetDoping_0V", np.full_like(z, 1e12)),
        ("Conductive_200V", np.zeros_like(z)),
        ("TrappingRate_n_200V", np.full_like(z, 2e8)),
        ("TrappingRate_p_200V", np.full_like(z, 1e8)),
        ("weightingfield/top/Potential_200V", 1 - z / 50e-4),
    ):
        path = directory / (filename + ".pkl")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(
            pickle.dumps(
                dict(
                    points=points.tolist(),
                    values=values.tolist(),
                    metadata={"dimension": dimension},
                )
            )
        )
    (directory / "node.json").write_text(json.dumps({"axes": ["z", "x"][:dimension]}))
    loader = stage._SolvedFieldLoader(device, str(directory.resolve()), None, None)
    return device, loader


def _events(count):
    return [
        EventDeposits(
            10 + i,
            ["dut"],
            [640.0],
            [650.0],
            [3.0 + i % 3],
            [0.0],
            [0.01],
            [2500.5],
            [639.5],
            [650.0],
            [3.0 + i % 3],
        )
        for i in range(count)
    ]


def _with_missing_region(loader):
    field = loader()
    if len(field.axes) > 1:
        get_field = field.get_e_field

        def lookup(x, y, z):
            if x < 100:
                raise ValueError("outside field coverage")
            return get_field(x, y, z)

        field.get_e_field = lookup
    return field


@dataclass(frozen=True)
class _Probe:
    loader: stage._SolvedFieldLoader
    barrier: Any

    def __call__(self):
        # Record the first event inside each worker, not just initialization.
        drift = current._drift_event

        def first(*args):
            current._drift_event = drift
            path = Path(self.loader.directory) / f"worker-{os.getpid()}"
            path.write_text(
                json.dumps(
                    [
                        args[2].event,
                        os.getpriority(os.PRIO_PROCESS, 0),
                        os.environ["RASER_LOCAL_WORKERS"],
                        os.environ["RASER_WORKER_NICE"],
                        [os.environ[key] for key in _THREADS],
                    ]
                )
            )
            self.barrier.wait(timeout=30)
            return drift(*args)

        current._drift_event = first
        return _with_missing_region(self.loader)


@pytest.fixture(autouse=True)
def budget(monkeypatch):
    # Exercise the real CPU-count and outer-job limits even on small CI hosts.
    monkeypatch.setattr(os, "cpu_count", lambda: 4)
    monkeypatch.setattr(
        os, "sched_getaffinity", lambda pid: set(range(4)), raising=False
    )
    monkeypatch.setattr(current.process, "available_memory_bytes", lambda: 8 * 2**30)
    for key in (
        "SLURM_CPUS_PER_TASK",
        "NSLOTS",
        "PBS_NP",
        "_CONDOR_JOB_AD",
        "RASER_LOCAL_WORKERS",
        "RASER_WORKER_NICE",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("PYTHON_CPU_COUNT", "4")


@pytest.mark.parametrize("dimension,outer,count", [(1, 1, 65), (2, 2, 8)])
def test_bitwise_currents_and_process_environment(
    tmp_path, monkeypatch, dimension, outer, count
):
    device, loader = _field(tmp_path, dimension)
    events = _events(count)
    plots = int(dimension == 1)
    if dimension == 2:
        for i in (1, 3):
            events[i] = replace(events[i], x=[50.0], x_start=[50.0])
    if outer > 1:
        monkeypatch.setenv("RASER_WORKER_NICE", "applied")
        monkeypatch.setenv("RASER_LOCAL_WORKERS", str(outer))
    monkeypatch.setenv("OMP_NUM_THREADS", "7")
    monkeypatch.delenv("MKL_NUM_THREADS", raising=False)
    nice = os.getpriority(os.PRIO_PROCESS, 0)
    totals = []
    monkeypatch.setattr(current, "log_ends", lambda *args: totals.append(args))
    for cpus in (1, 4):
        monkeypatch.setenv("PYTHON_CPU_COUNT", str(cpus))
        env = dict(os.environ)
        current.write_induced_currents(
            None,
            tmp_path / f"{cpus}.h5",
            device,
            _with_missing_region(loader),
            plots,
            tmp_path / f"plots-{cpus}",
            events=events,
            seed=441,
            extra_attrs={"label": "test"},
            field_loader=_Probe(
                loader, multiprocessing.get_context("spawn").Barrier(2)
            ),
        )
        assert dict(os.environ) == env
        if cpus == 1:
            assert not list(tmp_path.glob("worker-*"))
    assert totals[0] == totals[1]
    if dimension == 2:
        assert totals[0][1] == (11, (50.0, 650.0, 4.0))
    assert sum(n for n, _ in totals[0][0].values()) == count * (
        4 if dimension == 1 else 2
    )
    if plots:
        for name in ("current_10.png", "drift_path_10.png"):
            assert (tmp_path / "plots-1" / name).read_bytes() == (
                tmp_path / "plots-4" / name
            ).read_bytes()
    with h5py.File(tmp_path / "1.h5") as a, h5py.File(tmp_path / "4.h5") as b:
        assert set(a) == set(b) and set(a.attrs) == set(b.attrs)
        for key in a:
            assert np.array_equal(a[key][()], b[key][()]), key
        for key in a.attrs:
            assert np.array_equal(a.attrs[key], b.attrs[key]), key
        assert np.any(a["current"][:]) and np.unique(a["charge"][:]).size > 1
    workers = list(tmp_path.glob("worker-*"))
    assert len(workers) == 2
    for p in workers:
        assert p.name != f"worker-{os.getpid()}"
        event, priority, local, marker, limits = json.loads(p.read_text())
        assert event >= 10 + plots
        assert priority == (min(19, nice + 10) if outer == 1 else nice)
        assert local == str(2 * outer) and marker == "applied"
        assert limits == ["1"] * 5


@pytest.mark.parametrize(
    "mode", ["no loader", "steps", "unseeded", "short", "saturated"]
)
def test_serial_boundaries(tmp_path, monkeypatch, mode):
    device, loader = _field(tmp_path, 2)
    monkeypatch.setattr(current, "current_seed", lambda: None)
    monkeypatch.setattr(
        current, "ProcessPoolExecutor", lambda **kw: pytest.fail("unexpected pool")
    )
    if mode == "saturated":
        monkeypatch.setenv("RASER_LOCAL_WORKERS", "4")
    events = _events(7 if mode == "short" else 8)
    current.write_induced_currents(
        None,
        tmp_path / "current.h5",
        device,
        loader(),
        events=events,
        field_loader=None if mode == "no loader" else loader,
        record_steps=mode == "steps",
        seed=None if mode == "unseeded" else 1,
    )
    with h5py.File(tmp_path / "current.h5") as f:
        assert np.array_equal(f["event"][:], [e.event for e in events])
        assert np.any(f["current"][:])


def test_chunk_failure_preserves_previous_file(tmp_path):
    device, loader = _field(tmp_path, 2)
    events = _events(8)
    for i in (2, 4):
        events[i] = replace(events[i], x_start=None)
    path = tmp_path / "current.h5"
    path.write_bytes(b"old currents")
    env = dict(os.environ)
    with pytest.raises(
        ValueError, match="event 12 has some step starts but not x_start"
    ):
        current.write_induced_currents(
            None, path, device, loader(), events=events, field_loader=loader, seed=1
        )
    assert path.read_bytes() == b"old currents"
    assert dict(os.environ) == env


@pytest.mark.parametrize(
    "dimension,method,count", [(1, "planar_gain", 64), (2, "check_breakdown", 8)]
)
def test_breakdown_precedes_spawn(tmp_path, monkeypatch, dimension, method, count):
    device, loader = _field(tmp_path, dimension)
    device.has_avalanche = True
    field = loader()

    def breakdown(_):
        raise ValueError("breakdown")

    monkeypatch.setattr(field, method, breakdown)
    monkeypatch.setattr(
        current, "ProcessPoolExecutor", lambda **kw: pytest.fail("unexpected pool")
    )
    with pytest.raises(ValueError, match="breakdown"):
        current.write_induced_currents(
            None,
            tmp_path / "current.h5",
            device,
            field,
            events=_events(count),
            field_loader=loader,
            seed=1,
        )


def test_stage_reloads_the_selected_field_after_changing_directory(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    device, _ = _field(tmp_path / "field", 2)
    write_deposits(
        str(tmp_path / "deposit.h5"), Deposits(1, {}, "any", None, _events(1))
    )
    monkeypatch.setattr(stage, "folder_of", lambda kwargs: "field")
    captured = []

    def capture(*args, field_loader, **kwargs):
        captured.append((args[3], pickle.dumps(field_loader)))

    monkeypatch.setattr(stage, "write_induced_currents", capture)
    stage.currents(
        {
            "_node_paths": {"deposit": tmp_path, "current": tmp_path},
            "_files": {"device": device.device_dict},
            "plots": 0,
            "seed": 37,
        }
    )
    monkeypatch.chdir(tmp_path.parent)
    field, payload = captured[0]
    reloaded = pickle.loads(payload)()
    assert field.axes == reloaded.axes == ("z", "x")
    assert np.array_equal(
        reloaded.get_e_field(650, 650, 10), field.get_e_field(650, 650, 10)
    )

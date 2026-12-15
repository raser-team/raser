"""A laser deposit event records and follows its current slice seed."""

import h5py
import numpy as np

from raser.supports import seeding
from raser.core.current import cal_current
from raser.core.current.cal_current import write_laser_deposit_currents
from raser.core.current.currents import read_currents, read_sparse_currents
from raser.core.deposit.deposits import Deposits, EventDeposits, write_deposits
from raser.core.device.build_device import Detector
from raser.core.device.geometry import Placement
from raser.core.field.simple import AnalyticPlanarField
from raser.supports.seeding import event_seed, subprocess_seed


class IrradiatedField(AnalyticPlanarField):
    """A controlled planar field with nonzero electron and hole trapping rates."""

    cells_either_side = 0
    placement = Placement(("z",))
    axes = ("z",)

    def get_conductive(self, x, y, z):
        return False

    def get_trap_e(self, x, y, z):
        return 1.0e9

    def get_trap_h(self, x, y, z):
        return 1.2e9


def test_laser_deposit_currents_follow_and_record_seed(tmp_path, monkeypatch):
    monkeypatch.setattr(seeding, "_job_seed", None)
    seeds = []
    charges = []
    original = cal_current.CalCurrentLaser

    def record_seeds(*args, **kwargs):
        seeds.append((kwargs["seed"], kwargs["spatial_seed"]))
        part = original(*args, **kwargs)
        charges.append(part.sparse_charge.copy())
        return part

    monkeypatch.setattr(cal_current, "CalCurrentLaser", record_seeds)
    device = Detector("ITk-md8")
    device.trapping_model = {"mode": "stochastic"}
    field = IrradiatedField(device.l_z, device.voltage, 100.0)
    deposit = tmp_path / "deposit.h5"
    write_deposits(
        deposit,
        Deposits(
            1,
            {},
            "any",
            None,
            [
                EventDeposits(
                    0,
                    ["ITk-md8", "ITk-md8"],
                    [4000.0, 4000.0],
                    [4000.0, 4000.0],
                    [160.0, 160.0],
                    [0.0, 0.0],
                    [0.0, 0.0],
                    pairs=[120.0, 120.0],
                    t_fwhm=[100e-12, 200e-12],
                )
            ],
        ),
    )

    def run(name, **options):
        path = tmp_path / name
        write_laser_deposit_currents(deposit, path, device, field, **options)
        return path, read_sparse_currents(path), read_currents(path)

    path, first, dense = run("first.h5", seed=17)
    assert not np.allclose(charges[0], charges[1], rtol=1e-6, atol=0.0)
    assert seeds == [(event_seed(17, 0), 17), (subprocess_seed(event_seed(17, 0), "width", 1), 17)]
    _, repeat, _ = run("repeat.h5", seed=17)
    _, other, _ = run("other.h5", seed=18)
    np.testing.assert_array_equal(first.events[0].current, repeat.events[0].current)
    assert not np.array_equal(first.events[0].current, other.events[0].current)
    assert first.seed == dense.seed == 17
    assert first.events[0].event_seed == dense.events[0].event_seed == event_seed(17, 0)
    with h5py.File(path) as h5:
        assert h5.attrs["seed"] == 17
        assert h5.attrs.get_id("seed").dtype == np.dtype("int64")
        assert h5["event_seed"].dtype == np.dtype("int64")
        np.testing.assert_array_equal(h5["event_seed"][:], [event_seed(17, 0)])

    _, unseeded, _ = run("unseeded.h5")
    assert unseeded.seed is None
    assert unseeded.events[0].event_seed is None

    seeding.seed_generators(17)
    _, fallback, _ = run("fallback.h5")
    assert fallback.seed == 17
    assert fallback.events[0].event_seed == event_seed(17, 0)
    np.testing.assert_array_equal(first.events[0].current, fallback.events[0].current)

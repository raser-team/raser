"""Equivalence and regression tests for vectorized 1D planar drift and binning."""

from __future__ import annotations

import json
import pickle
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from raser.core.current import cal_current as cal_current_module
from raser.core.current import drift as drift_module
from raser.core.current.cal_current import (
    CalCurrent,
    CalCurrentLaser,
    write_induced_currents,
)
from raser.core.current.currents import read_currents
from raser.core.current.drift import drift_planar_1d, induced_charges, planar_1d_field
from raser.core.current.drift_steps import drift_steps_path, read_drift_steps
from raser.core.deposit.deposits import Deposits, EventDeposits, write_deposits
from raser.core.device.geometry import Placement
from raser.core.field.devsim_field import DevsimField
from raser.core.model.material import Material
from raser.supports import seeding
from raser.supports.seeding import event_seed


def _write_1d_field(
    folder: Path,
    z_cm: np.ndarray,
    potential: np.ndarray,
    *,
    doping: np.ndarray | None = None,
    conductive: np.ndarray | None = None,
    weighting: dict[str, np.ndarray] | None = None,
    trap_e: np.ndarray | None = None,
    trap_h: np.ndarray | None = None,
    doping_z_cm: np.ndarray | None = None,
    conductive_z_cm: np.ndarray | None = None,
    voltage: float = 200.0,
    bounds: dict[str, tuple[float, float]] | None = None,
    has_trapping: bool = True,
) -> DevsimField:
    """Create a synthetic 1D `DevsimField` on disk and load it."""
    zero = np.zeros_like(z_cm)
    doping_z = z_cm if doping_z_cm is None else doping_z_cm
    cond_z = z_cm if conductive_z_cm is None else conductive_z_cm
    doping_vals = np.zeros_like(doping_z) if doping is None else doping
    cond_vals = np.zeros_like(cond_z) if conductive is None else conductive
    wp_map = {"top": 1.0 - z_cm / z_cm[-1]} if weighting is None else weighting

    def _dump(rel: str, pts: np.ndarray, vals: np.ndarray) -> None:
        out = folder / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(
            pickle.dumps(
                {
                    "points": pts.tolist(),
                    "values": vals.tolist(),
                    "metadata": {"dimension": 1, "voltage": voltage},
                }
            )
        )

    v_label = f"{voltage:g}"
    _dump(f"Potential_{v_label}V.pkl", z_cm, potential)
    _dump("NetDoping_0V.pkl", doping_z, doping_vals)
    _dump(f"Conductive_{v_label}V.pkl", cond_z, cond_vals)
    if has_trapping:
        _dump(
            f"TrappingRate_n_{v_label}V.pkl", z_cm, zero if trap_e is None else trap_e
        )
        _dump(
            f"TrappingRate_p_{v_label}V.pkl", z_cm, zero if trap_h is None else trap_h
        )
    for name, vals in wp_map.items():
        _dump(f"weightingfield/{name}/Potential_{v_label}V.pkl", z_cm, vals)

    node_record: dict[str, object] = {"axes": ["z"]}
    if not has_trapping:
        node_record["trapping"] = {
            "by_bias": {v_label: {"available": False, "source": "none"}}
        }
    (folder / "node.json").write_text(json.dumps(node_record))

    contacts = [{"x_span": 0, "y_span": 0, "name": name} for name in wp_map]
    return DevsimField(
        "syn-1d",
        voltage,
        contacts,
        bounds=bounds,
        field_directory=folder,
    )


def _device(
    *,
    material: str = "Si",
    mobility_model: str | None = None,
    avalanche_model: str | None = "vanOverstraeten",
    l_x: float = 1000.0,
    l_y: float = 1000.0,
    l_z: float = 50.0,
    voltage: float = 200.0,
    has_avalanche: bool = False,
    contacts: list[dict] | None = None,
    **extra,
) -> SimpleNamespace:
    read_out = (
        [{"x_span": 0, "y_span": 0, "name": "top"}] if contacts is None else contacts
    )
    attrs = {
        "dimension": 1,
        "is_plugin": lambda: False,
        "is_strip": False,
        "is_pixel": False,
        "det_name": "syn-1d",
        "det_model": "lgad" if has_avalanche else "planar",
        "material": material,
        "mobility_model": mobility_model,
        "avalanche_model": avalanche_model,
        "temperature": 300.0,
        "l_x": l_x,
        "l_y": l_y,
        "l_z": l_z,
        "p_x": l_x,
        "p_y": l_y,
        "x_ele_num": 1,
        "y_ele_num": 1,
        "read_ele_num": len(read_out),
        "read_out_contact": read_out,
        "irradiation_model": None,
        "voltage": voltage,
        "has_avalanche": has_avalanche,
        **extra,
    }
    return SimpleNamespace(**attrs)


def _run_scalar(monkeypatch: pytest.MonkeyPatch, fn):
    """Run `fn` with the 1D vectorized fast path disabled for exact scalar reference."""
    with monkeypatch.context() as patch:
        patch.setattr(cal_current_module, "planar_1d_field", lambda d, f: None)
        patch.setattr(drift_module, "_is_standard_planar_1d_devsim", lambda f: False)
        return fn()


def _assert_cal_current_close(
    fast: CalCurrent, ref: CalCurrent, *, tol: float = 1e-12
) -> None:
    assert fast.t_start == ref.t_start
    assert fast.t_end == ref.t_end
    assert fast.n_bin == ref.n_bin
    assert fast.pairs == ref.pairs
    assert fast.sensitive_pairs == ref.sensitive_pairs
    assert fast.ends == ref.ends
    assert fast.without_field == ref.without_field
    assert fast.carriers_without_field == pytest.approx(
        ref.carriers_without_field, rel=tol, abs=0.0
    )
    np.testing.assert_array_equal(fast.sparse_index, ref.sparse_index)

    scale_i = max(float(np.abs(ref.sparse_current).max(initial=0.0)), 1e-30)
    scale_q = max(float(np.abs(ref.sparse_charge).max(initial=0.0)), 1e-30)
    np.testing.assert_allclose(
        fast.sparse_current, ref.sparse_current, rtol=tol, atol=tol * scale_i
    )
    np.testing.assert_allclose(
        fast.sparse_charge, ref.sparse_charge, rtol=tol, atol=tol * scale_q
    )
    np.testing.assert_allclose(
        fast.hole_current, ref.hole_current, rtol=tol, atol=tol * scale_i
    )
    np.testing.assert_allclose(
        fast.electron_current, ref.electron_current, rtol=tol, atol=tol * scale_i
    )


@pytest.mark.parametrize(
    ("material", "mobility_model", "graded_doping", "mismatched_mesh"),
    [
        ("Si", "Selberherr", False, False),
        ("Si", "Reggiani", True, False),
        ("SiC", "Das", True, True),
        ("Diamond", "Pernegger", False, False),
    ],
)
def test_1d_vectorized_matches_scalar_across_materials_and_meshes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    material: str,
    mobility_model: str,
    graded_doping: bool,
    mismatched_mesh: bool,
) -> None:
    z_cm = np.linspace(0.0, 50e-4, 251)
    # Non-uniform field profile across depth
    ez = 1.5e4 + 8e3 * (1.0 - z_cm[:-1] / 50e-4)
    pot = np.zeros_like(z_cm)
    pot[1:] = -np.cumsum(ez * np.diff(z_cm))
    pot -= pot[-1]
    dop_z = np.linspace(0.0, 50e-4, 101) if mismatched_mesh else z_cm
    dop = (
        np.linspace(-2e16, 1e16, len(dop_z))
        if graded_doping
        else np.full_like(dop_z, -5e13)
    )
    cond_z = np.linspace(0.0, 50e-4, 126) if mismatched_mesh else z_cm
    cond = np.where(cond_z <= 0.5e-4, 1.0, 0.0)
    field = _write_1d_field(
        tmp_path,
        z_cm,
        pot,
        doping=dop,
        conductive=cond,
        doping_z_cm=dop_z,
        conductive_z_cm=cond_z,
    )
    dev = _device(
        material=material,
        mobility_model=mobility_model,
        avalanche_model=None,
        has_avalanche=False,
    )
    positions = [
        [500.0, 500.0, float(z), float(k * 1.3e-12)]
        for k, z in enumerate([0.2, 0.5, 5.0, 17.3, 33.7, 49.99, 50.0])
    ]
    pairs = [80.0, 40.0, 120.0, 95.0, 110.0, 60.0, 50.0]
    starts = [[500.0, 500.0, max(0.0, p[2] - 0.6)] for p in positions]

    fast = CalCurrent(dev, field, pairs, positions, diffusion=False, step_starts=starts)
    ref = _run_scalar(
        monkeypatch,
        lambda: CalCurrent(
            dev, field, pairs, positions, diffusion=False, step_starts=starts
        ),
    )

    assert fast._planar_1d is not None
    _assert_cal_current_close(fast, ref)
    for sys_fast, sys_ref in (
        (fast.electron_system, ref.electron_system),
        (fast.hole_system, ref.hole_system),
    ):
        assert sys_fast.reasons == sys_ref.reasons
        for p_fast, p_ref in zip(sys_fast.paths, sys_ref.paths, strict=True):
            assert p_fast.shape == p_ref.shape
            np.testing.assert_allclose(p_fast, p_ref, rtol=1e-13, atol=1e-15)


def test_all_five_stop_reasons_and_exact_face_clamping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Mesh covers [5, 45] um so clusters can leave the potential mesh (no_field),
    # hit a conducting layer at [5, 8] um (collected), enter a low-field slab at
    # [35, 45] um (low_field), or time out under short max_drift_time.
    z_cm = np.linspace(5e-4, 45e-4, 401)
    ez = np.where(z_cm[:-1] >= 35e-4, 0.5, 1.0e4)
    pot = np.zeros_like(z_cm)
    pot[1:] = -np.cumsum(ez * np.diff(z_cm))
    pot -= pot[-1]
    cond = np.where(z_cm <= 8e-4, 1.0, 0.0)
    field = _write_1d_field(tmp_path, z_cm, pot, conductive=cond)

    # First check collected, no_field, and low_field
    dev = _device(l_z=50.0, max_drift_time_ns=50.0)
    positions = [
        [
            500.0,
            500.0,
            2.0,
            0.0,
        ],  # outside [5, 45] um, non-conductive? cond_lo is True -> collected!
        [500.0, 500.0, 7.0, 0.0],  # conductive -> collected
        [
            500.0,
            500.0,
            20.0,
            0.0,
        ],  # electrons -> collected at 8 um; holes -> low_field at 35 um
        [
            500.0,
            500.0,
            48.0,
            0.0,
        ],  # outside potential mesh (cond_hi is False) -> no_field
    ]
    pairs = [10.0, 20.0, 100.0, 30.0]

    fast = CalCurrent(dev, field, pairs, positions, diffusion=False)
    ref = _run_scalar(
        monkeypatch, lambda: CalCurrent(dev, field, pairs, positions, diffusion=False)
    )

    _assert_cal_current_close(fast, ref)
    assert {"collected", "low_field", "no_field"} <= set(fast.ends)
    assert fast.without_field == (500.0, 500.0, 48.0)

    # Next check left_device (exact 0.0 and l_z faces) + time_out + ULP stall
    z_full = np.linspace(0.0, 50e-4, 101)
    pot_full = 200.0 * (1.0 - z_full / 50e-4)
    field_full = _write_1d_field(
        tmp_path / "full", z_full, pot_full, bounds={"z": (0.0, 50.0)}
    )
    dev_short = _device(l_z=50.0, max_drift_time_ns=0.05)
    pos_mix = [
        [500.0, 500.0, 0.01401, 0.0],
        [500.0, 500.0, 25.0, 0.0],
        [500.0, 500.0, 49.98, 0.0],
    ]
    fast_mix = CalCurrent(
        dev_short, field_full, [50.0, 80.0, 50.0], pos_mix, diffusion=False
    )
    ref_mix = _run_scalar(
        monkeypatch,
        lambda: CalCurrent(
            dev_short, field_full, [50.0, 80.0, 50.0], pos_mix, diffusion=False
        ),
    )
    _assert_cal_current_close(fast_mix, ref_mix)
    assert set(fast_mix.ends) == {"left_device", "time_out"}
    assert fast_mix.electron_system.paths[0][-1, 2] == 0.0
    assert fast_mix.hole_system.paths[2][-1, 2] == 50.0

    # ULP stall at t0 = 1.0 s with tiny delta_t = 1e-18 s
    planar = planar_1d_field(dev_short, field_full)
    assert planar is not None
    res = drift_planar_1d(
        [(500.0, 500.0, 25.0, 1.0)],
        [-10.0],
        dev_short,
        field_full,
        planar,
        Material("Si").cal_mobility,
        1.0e-18,
        1.0e-9,
        diffusion=False,
    )
    assert res is not None
    paths, reasons = res
    assert reasons == ["time_out"]
    assert len(paths[0]) == 1


@pytest.mark.parametrize(
    ("trapping_keys", "mode"),
    [
        ({}, "none"),
        ({"enable_trapping": True}, "deterministic"),
        (
            {
                "enable_trapping": True,
                "enable_lifetime_decay": True,
                "electron_lifetime": 5.0e-9,
                "hole_lifetime": 8.0e-9,
                "trapping_model": {
                    "mode": "deterministic",
                    "trapping_rate_scale": {"electron": 1.5, "hole": 0.7},
                },
            },
            "deterministic_lifetime",
        ),
        (
            {
                "enable_trapping": True,
                "trapping_model": {
                    "mode": "deterministic",
                    "spatial_variation": {
                        "enabled": True,
                        "seed": 9,
                        "cell_size_um": 10.0,
                        "lognormal_sigma": 0.25,
                        "interface": {
                            "enabled": True,
                            "depth_um": 3.0,
                            "profile_um": 1.0,
                            "factor": {"electron": 2.0, "hole": 1.5},
                        },
                    },
                },
            },
            "spatial",
        ),
        (
            {"enable_trapping": True, "trapping_model": {"mode": "stochastic"}},
            "stochastic",
        ),
    ],
)
def test_lgad_planar_gain_and_trapping_modes_match_scalar(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    trapping_keys: dict,
    mode: str,
) -> None:
    z_cm = np.linspace(0.0, 50e-4, 501)
    ez = np.where(z_cm[:-1] < 1e-4, 5e3, np.where(z_cm[:-1] < 2e-4, 2.4e5, 8e3))
    pot = np.zeros_like(z_cm)
    pot[1:] = -np.cumsum(ez * np.diff(z_cm))
    pot -= pot[-1]
    dop = np.where(z_cm < 1e-4, 1e19, np.where(z_cm < 2e-4, -1.9e16, -5e12))
    trap_e = 1.5e8 + 2.0e8 * (z_cm / 50e-4)
    trap_h = 0.8e8 + 1.0e8 * (1.0 - z_cm / 50e-4)
    field = _write_1d_field(
        tmp_path,
        z_cm,
        pot,
        doping=dop,
        trap_e=trap_e,
        trap_h=trap_h,
        bounds={"z": (0.0, 50.0)},
    )
    dev = _device(has_avalanche=True, **trapping_keys)
    z_gain = field.planar_gain_depth(dev)
    # Include deposits in front of, exactly on, and behind the gain layer
    positions = [
        [500.0, 500.0, 0.5, 0.0],
        [500.0, 500.0, z_gain, 1.0e-12],
        [500.0, 500.0, 10.0, 2.5e-12],
        [500.0, 500.0, 32.0, 4.0e-12],
        [500.0, 500.0, 49.0, 5.5e-12],
    ]
    pairs = [80.0, 60.0, 120.0, 90.0, 70.0]
    ev_seed = event_seed(31, 4)

    fast = CalCurrent(
        dev, field, pairs, positions, diffusion=False, seed=ev_seed, spatial_seed=31
    )
    ref = _run_scalar(
        monkeypatch,
        lambda: CalCurrent(
            dev, field, pairs, positions, diffusion=False, seed=ev_seed, spatial_seed=31
        ),
    )

    _assert_cal_current_close(fast, ref)
    assert hasattr(fast, "gain_current")
    np.testing.assert_allclose(
        fast.gain_current.hole_bins,
        ref.gain_current.hole_bins,
        rtol=1e-12,
        atol=1e-12 * max(float(np.abs(ref.gain_current.hole_bins).max()), 1e-30),
    )
    np.testing.assert_allclose(
        fast.gain_current.electron_bins,
        ref.gain_current.electron_bins,
        rtol=1e-12,
        atol=1e-12 * max(float(np.abs(ref.gain_current.electron_bins).max()), 1e-30),
    )
    if mode == "stochastic":
        # Same paths under diffusion=False => identical stochastic binomial draws bit-for-bit
        assert (
            fast.electron_system.planar_end_counts
            == ref.electron_system.planar_end_counts
        )
        np.testing.assert_array_equal(
            fast.gain_current.hole_system.carriers,
            ref.gain_current.hole_system.carriers,
        )


def test_record_steps_and_keep_drift_paths_match_scalar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    z_cm = np.linspace(0.0, 50e-4, 201)
    ez = np.where(z_cm[:-1] < 1e-4, 5e3, np.where(z_cm[:-1] < 2e-4, 2.3e5, 9e3))
    pot = np.zeros_like(z_cm)
    pot[1:] = -np.cumsum(ez * np.diff(z_cm))
    pot -= pot[-1]
    trap_e = np.full_like(z_cm, 2.0e8)
    trap_h = np.full_like(z_cm, 1.0e8)
    field = _write_1d_field(
        tmp_path / "f",
        z_cm,
        pot,
        trap_e=trap_e,
        trap_h=trap_h,
        bounds={"z": (0.0, 50.0)},
    )
    dev = _device(has_avalanche=True, enable_trapping=True)

    dep_path = tmp_path / "deposit.h5"
    events = [
        EventDeposits(
            0,
            ["syn-1d", "syn-1d"],
            [500.0, 500.0],
            [500.0, 500.0],
            [12.0, 35.0],
            [0.0, 1e-12],
            [0.01, 0.01],
            pairs=[100.0, 80.0],
        )
    ]
    write_deposits(str(dep_path), Deposits(1, {}, "all", None, events))

    fast_on = tmp_path / "fast_on" / "current.h5"
    fast_off = tmp_path / "fast_off" / "current.h5"
    ref_on = tmp_path / "ref_on" / "current.h5"
    for d in (fast_on.parent, fast_off.parent, ref_on.parent):
        d.mkdir()

    # Run with diffusion=True: record_steps=True vs False must write identical currents
    write_induced_currents(
        str(dep_path), str(fast_on), dev, field, seed=11, record_steps=True
    )
    write_induced_currents(
        str(dep_path), str(fast_off), dev, field, seed=11, record_steps=False
    )
    c_on = read_currents(str(fast_on)).events[0]
    c_off = read_currents(str(fast_off)).events[0]
    np.testing.assert_array_equal(c_on.current, c_off.current)
    np.testing.assert_array_equal(c_on.charge, c_off.charge)
    steps_on = read_drift_steps(drift_steps_path(str(fast_on)))
    assert steps_on.gain.any() and len(steps_on) > 4

    # With diffusion=False, drift_steps path and step_end must match scalar to <= 1e-12
    c_fast_keep = CalCurrent(
        dev,
        field,
        [100.0, 80.0],
        [[500.0, 500.0, 12.0, 0.0], [500.0, 500.0, 35.0, 1e-12]],
        keep_drift_paths=False,
        record_steps=True,
        diffusion=False,
    )
    c_fast_drop = CalCurrent(
        dev,
        field,
        [100.0, 80.0],
        [[500.0, 500.0, 12.0, 0.0], [500.0, 500.0, 35.0, 1e-12]],
        keep_drift_paths=False,
        record_steps=False,
        diffusion=False,
    )
    c_ref_keep = _run_scalar(
        monkeypatch,
        lambda: CalCurrent(
            dev,
            field,
            [100.0, 80.0],
            [[500.0, 500.0, 12.0, 0.0], [500.0, 500.0, 35.0, 1e-12]],
            keep_drift_paths=False,
            record_steps=True,
            diffusion=False,
        ),
    )
    assert (
        c_fast_drop.electron_system.paths == []
        and c_fast_drop.electron_system.step_ends is None
    )
    assert (
        len(c_fast_keep.electron_system.paths) == 2
        and c_fast_keep.electron_system.step_ends is not None
    )
    _assert_cal_current_close(c_fast_keep, c_fast_drop)
    _assert_cal_current_close(c_fast_keep, c_ref_keep)
    for se_fast, se_ref in zip(
        c_fast_keep.electron_system.step_ends,
        c_ref_keep.electron_system.step_ends,
        strict=True,
    ):
        np.testing.assert_allclose(se_fast, se_ref, rtol=1e-12, atol=0.0)


def test_multi_electrode_resistive_layer_and_laser_match_scalar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    z_cm = np.linspace(0.0, 50e-4, 101)
    pot = 200.0 * (1.0 - z_cm / 50e-4)
    wp_top = 1.0 - z_cm / 50e-4
    wp_bot = z_cm / 50e-4

    # 2 explicit electrodes
    f2 = _write_1d_field(
        tmp_path / "two", z_cm, pot, weighting={"top": wp_top, "bot": wp_bot}
    )
    dev2 = _device(contacts=[{"name": "top"}, {"name": "bot"}])
    pos = [[500.0, 500.0, 15.0, 0.0], [500.0, 500.0, 35.0, 1e-12]]
    fast2 = CalCurrent(dev2, f2, [100.0, 120.0], pos, diffusion=False)
    ref2 = _run_scalar(
        monkeypatch, lambda: CalCurrent(dev2, f2, [100.0, 120.0], pos, diffusion=False)
    )
    _assert_cal_current_close(fast2, ref2)

    # Resistive layer on 1D field
    f1 = _write_1d_field(tmp_path / "res", z_cm, pot)
    dev_res = _device(
        l_x=200.0,
        l_y=50.0,
        p_x=50.0,
        p_y=50.0,
        x_ele_num=4,
        y_ele_num=1,
        resistive_layer={"contact": "top"},
    )
    dev_res.read_ele_num = 4
    pos_res = [[37.5, 25.0, 20.0, 0.0], [112.5, 25.0, 35.0, 1e-12]]
    fast_r = CalCurrent(dev_res, f1, [90.0, 70.0], pos_res, diffusion=False)
    ref_r = _run_scalar(
        monkeypatch,
        lambda: CalCurrent(dev_res, f1, [90.0, 70.0], pos_res, diffusion=False),
    )
    _assert_cal_current_close(fast_r, ref_r)

    # CalCurrentLaser on 1D field
    laser = SimpleNamespace(
        ionized_pairs=[100.0, 80.0],
        track_position=pos,
        temporal_FWHM=50e-12,
        timePulse=lambda t: (
            np.exp(-0.5 * (t / (50e-12 / 2.35482)) ** 2)
            / ((50e-12 / 2.35482) * np.sqrt(2 * np.pi))
        ),
    )
    dev1 = _device()
    fast_l = CalCurrentLaser(dev1, f1, laser, diffusion=False)
    ref_l = _run_scalar(
        monkeypatch, lambda: CalCurrentLaser(dev1, f1, laser, diffusion=False)
    )
    _assert_cal_current_close(fast_l, ref_l)


def test_diffusion_reproducibility_seed_isolation_and_lateral_clipping(
    tmp_path: Path,
) -> None:
    z_cm = np.linspace(0.0, 50e-4, 201)
    ez = np.where(z_cm[:-1] < 1e-4, 5e3, np.where(z_cm[:-1] < 2e-4, 2.3e5, 9e3))
    pot = np.zeros_like(z_cm)
    pot[1:] = -np.cumsum(ez * np.diff(z_cm))
    pot -= pot[-1]
    trap = np.full_like(z_cm, 1.5e8)
    field = _write_1d_field(
        tmp_path, z_cm, pot, trap_e=trap, trap_h=trap, bounds={"z": (0.0, 50.0)}
    )
    positions = [[500.0, 500.0, 15.0, 0.0], [500.0, 500.0, 35.0, 2e-12]]
    pairs = [100.0, 80.0]
    ev_seed = event_seed(42, 7)

    # Bit-for-bit reproducible under same seed
    dev_full = _device(
        has_avalanche=True, enable_trapping=True, trapping_model={"mode": "stochastic"}
    )
    a = CalCurrent(dev_full, field, pairs, positions, diffusion=True, seed=ev_seed)
    b = CalCurrent(dev_full, field, pairs, positions, diffusion=True, seed=ev_seed)
    np.testing.assert_array_equal(a.current, b.current)
    np.testing.assert_array_equal(a.charge, b.charge)

    # Trapping off and avalanche off must leave primary drift paths bit-for-bit identical
    dev_plain = _device(has_avalanche=False, enable_trapping=False)
    plain = CalCurrent(dev_plain, field, pairs, positions, diffusion=True, seed=ev_seed)
    for attr in ("electron_system", "hole_system"):
        for p_a, p_p in zip(
            getattr(a, attr).paths, getattr(plain, attr).paths, strict=True
        ):
            np.testing.assert_array_equal(p_a, p_p)

    # Zero-pair deposit leaves seeded replay untouched
    mixed = CalCurrent(
        dev_plain,
        field,
        [0.0, *pairs],
        [[500.0, 500.0, 25.0, 0.0], *positions],
        diffusion=True,
        seed=ev_seed,
    )
    np.testing.assert_array_equal(mixed.sparse_current, plain.sparse_current)
    np.testing.assert_array_equal(mixed.sparse_charge, plain.sparse_charge)

    # Lateral boundary clipping under diffusion: clusters placed right on x=0 and y=l_y
    dev_narrow = _device(l_x=10.0, l_y=10.0, has_avalanche=False)
    edge_pos = [
        [0.01, 5.0, 25.0, 0.0],
        [9.99, 5.0, 25.0, 0.0],
        [5.0, 0.01, 25.0, 0.0],
        [5.0, 9.99, 25.0, 0.0],
    ]
    edge_cur = CalCurrent(
        dev_narrow, field, [10.0] * 4, edge_pos, diffusion=True, seed=event_seed(7, 1)
    )
    hit_lateral = False
    for sys in (edge_cur.electron_system, edge_cur.hole_system):
        for path, reason in zip(sys.paths, sys.reasons, strict=True):
            assert np.all((path[:, 0] >= 0.0) & (path[:, 0] <= 10.0))
            assert np.all((path[:, 1] >= 0.0) & (path[:, 1] <= 10.0))
            assert np.all((path[:, 2] >= 0.0) & (path[:, 2] <= 50.0))
            assert np.all(np.diff(path[:, 3]) > 0.0)
            if reason == "left_device" and (
                path[-1, 0] in (0.0, 10.0) or path[-1, 1] in (0.0, 10.0)
            ):
                hit_lateral = True
    assert hit_lateral


def test_diffusion_ensemble_statistics_match_scalar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Multi-event statistical equivalence with diffusion=True (charge, peak current, arrival time)."""
    z_cm = np.linspace(0.0, 50e-4, 251)
    ez = np.where(z_cm[:-1] < 1e-4, 5e3, np.where(z_cm[:-1] < 2e-4, 2.3e5, 8e3))
    pot = np.zeros_like(z_cm)
    pot[1:] = -np.cumsum(ez * np.diff(z_cm))
    pot -= pot[-1]
    field = _write_1d_field(tmp_path, z_cm, pot, bounds={"z": (0.0, 50.0)})
    dev = _device(has_avalanche=True)
    positions = [[500.0, 500.0, float(z), 0.0] for z in np.linspace(5.0, 45.0, 12)]
    pairs = [100.0] * len(positions)

    def _metrics(run_fn):
        charges, peaks, t50s = [], [], []
        for k in range(1, 51):
            cur = run_fn(event_seed(101, k))
            wf = np.abs(cur.current[0])
            charges.append(float(cur.charge[0]))
            peak = float(wf.max())
            peaks.append(peak)
            idx = int(np.flatnonzero(wf >= 0.5 * peak)[0])
            t50s.append(cur.t_start + (idx + 0.5) * cur.t_bin)
        return np.array(charges), np.array(peaks), np.array(t50s)

    q_f, p_f, t_f = _metrics(
        lambda s: CalCurrent(
            dev, field, pairs, positions, diffusion=True, seed=s, keep_drift_paths=False
        )
    )
    q_r, p_r, t_r = _run_scalar(
        monkeypatch,
        lambda: _metrics(
            lambda s: CalCurrent(
                dev,
                field,
                pairs,
                positions,
                diffusion=True,
                seed=s,
                keep_drift_paths=False,
            )
        ),
    )

    # Total charge is conserved up to tiny boundary-diffusion fluctuations
    assert q_f.mean() == pytest.approx(q_r.mean(), rel=1e-3)
    # Peak current and arrival time agree within 3 standard errors of the 50-trial mean
    for arr_f, arr_r in ((p_f, p_r), (t_f, t_r)):
        se = float(np.hypot(arr_f.std(ddof=1), arr_r.std(ddof=1)) / np.sqrt(len(arr_f)))
        assert abs(float(arr_f.mean() - arr_r.mean())) <= max(
            3.5 * se, 1e-3 * abs(float(arr_r.mean()))
        )


def test_nonfinite_field_trapping_errors_and_clean_fallbacks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    z_cm = np.linspace(0.0, 50e-4, 51)
    pot = 200.0 * (1.0 - z_cm / 50e-4)
    field = _write_1d_field(tmp_path / "base", z_cm, pot, bounds={"z": (0.0, 50.0)})
    dev = _device()

    # Non-finite field slope raises ValueError naming position
    bad_field = _write_1d_field(tmp_path / "nan", z_cm, pot, bounds={"z": (0.0, 50.0)})
    bad_field.Potential._slopes[10] = float("nan")
    with pytest.raises(ValueError, match=r"the field at x, y, z = .* is .* V/cm"):
        CalCurrent(dev, bad_field, [10.0], [[500.0, 500.0, 10.5, 0.0]], diffusion=False)

    # Missing trapping datasets still raise ValueError when trapping is enabled
    no_trap_field = _write_1d_field(tmp_path / "notrap", z_cm, pot, has_trapping=False)
    with pytest.raises(ValueError, match="has no .* trapping rate"):
        CalCurrent(
            _device(enable_trapping=True),
            no_trap_field,
            [10.0],
            [[500.0, 500.0, 25.0, 0.0]],
            diffusion=False,
        )

    # Negative trapping rate is rejected even when scale == 0
    neg_trap = _write_1d_field(
        tmp_path / "negtrap", z_cm, pot, trap_e=np.full_like(z_cm, -1.0)
    )
    with pytest.raises(
        ValueError, match="trapping rates must be finite and non-negative"
    ):
        CalCurrent(
            _device(
                enable_trapping=True,
                trapping_model={"trapping_rate_scale": {"electron": 0.0, "hole": 1.0}},
            ),
            neg_trap,
            [10.0],
            [[500.0, 500.0, 25.0, 0.0]],
            diffusion=False,
        )

    # diffusion=False never queries RNG
    with monkeypatch.context() as patch:

        def refuse(*args, **kwargs):
            raise AssertionError("RNG must not be called when diffusion=False")

        patch.setattr(cal_current_module, "generator_for_seed", refuse)
        patch.setattr(drift_module, "stream", refuse)
        cur = CalCurrent(
            dev,
            field,
            [100.0],
            [[500.0, 500.0, 25.0, 0.0]],
            diffusion=False,
            seed=event_seed(5, 1),
        )
        assert cur.charge[0] != 0.0

    # Clean fallback for subclassed DevsimField, monkeypatched method, mirrored Placement, custom mobility
    class _SubField(DevsimField):
        pass

    sub = object.__new__(_SubField)
    assert planar_1d_field(dev, sub) is None

    mirrored = field.with_placement(Placement(("z",), mirrored=("z",)))
    assert planar_1d_field(dev, mirrored) is None

    patched = _write_1d_field(tmp_path / "patched", z_cm, pot)
    calls = {"n": 0}
    orig_get_e = patched.get_e_field

    def spy_e(x, y, z):
        calls["n"] += 1
        return orig_get_e(x, y, z)

    patched.get_e_field = spy_e  # type: ignore[method-assign]
    assert planar_1d_field(dev, patched) is None
    CalCurrent(dev, patched, [10.0], [[500.0, 500.0, 25.0, 0.0]], diffusion=False)
    assert calls["n"] > 0

    # Standalone induced_charges matches scalar get_w_p on 1D DevsimField including out-of-bounds
    path = np.array(
        [
            [500.0, 500.0, -3.47e-18, 0.0],
            [500.0, 500.0, 25.0, 1e-10],
            [500.0, 500.0, 60.0, 2e-10],
        ]
    )
    q_fast = induced_charges(path, 100.0, field, 0)
    q_ref = _run_scalar(monkeypatch, lambda: induced_charges(path, 100.0, field, 0))
    np.testing.assert_allclose(q_fast, q_ref, rtol=1e-14, atol=0.0)
    seeding.seed_generators(1)

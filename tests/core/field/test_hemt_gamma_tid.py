"""Pure-gamma TID dosimetry, trapping kinetics, velocity-saturation, Id-Vd,
and radiation-trap physics verification tests (refs #176)."""

from __future__ import annotations

import copy
import csv
import math

import pytest

from raser.core.device.build_device import Detector
from raser.core.device.build_device import device_json
from raser.core.field.hemt_gamma_tid import apply_co60_absorption
from raser.core.field.hemt_gamma_tid import apply_radiation_kinetics
from raser.core.field.hemt_gamma_tid import apply_tid_dose
from raser.core.field.hemt_gamma_tid import apply_xray_10kev_absorption


def _base_rad_cfg():
    return {
        "mesh": {
            "2D_mesh": {
                "region": [
                    {"region": "AlGaN_barrier", "yl": 0.0, "yh": 2e-6},
                    {"region": "GaN_buffer", "yl": 2e-6, "yh": 2e-4},
                ]
            }
        },
        "hemt_physics": {
            "al_mole_fraction": 0.24,
            "tid_acceptor_v1": {
                "enabled": True,
                "initial_sheet_cm2": 2.0e12,
                "level_below_Ec_eV": 0.8,
            },
            "tid_radiation": {
                "enabled": True,
                "dose_source": "co60",
                "dose_rate_Si_Gy_s": 2000.0 * 0.01 / 60.0,
                "duration_s": 3600.0,
                "materials": {
                    "AlGaN": {"density_kg_cm3": 5.46e-3, "pair_energy_eV": 10.6, "active_depth_nm": 20.0},
                    "GaN": {"density_kg_cm3": 6.15e-3, "pair_energy_eV": 8.9, "active_depth_nm": 50.0},
                },
                "barrier_holes": {"capture_efficiency": 1e-4, "lifetime_s": 1e7, "capacity_cm2": 5e11},
                "acceptor_neutralization": {"capture_efficiency": 2e-4, "lifetime_s": 1e7, "max_fraction": 0.6},
                "acceptor_activation": {
                    "onset_Gy_GaN": 1.0e4,
                    "capture_efficiency": 5e-5,
                    "lifetime_s": 1e8,
                    "capacity_cm2": 1.0e12,
                },
            },
        },
    }


def test_co60_absorption_converts_si_reference_to_algan_and_gan():
    cfg = _base_rad_cfg()
    rate_al, rate_ga = apply_co60_absorption(cfg)
    si_rate = cfg["hemt_physics"]["tid_radiation"]["dose_rate_Si_Gy_s"]
    assert 0.85 * si_rate < rate_ga < rate_al < 1.05 * si_rate
    assert cfg["hemt_physics"]["tid_radiation"]["materials"]["GaN"]["dose_rate_Gy_s"] == pytest.approx(rate_ga)


def test_xray_10kev_absorption_validates_energy_and_attenuates_into_gan():
    cfg = _base_rad_cfg()
    rad = cfg["hemt_physics"]["tid_radiation"]
    rad["dose_source"] = "xray_10kev_flux"
    rad["photon_energy_keV"] = 10.0
    rad["photon_flux_cm2_s"] = 1.0e12
    rate_al, rate_ga = apply_xray_10kev_absorption(cfg)
    assert rate_al > 0.0 and rate_ga > 0.0

    rad["photon_energy_keV"] = 20.0
    with pytest.raises(ValueError, match="10 keV"):
        apply_xray_10kev_absorption(cfg)


def test_three_state_passivation_kinetics_conserves_population_and_activates_above_onset():
    cfg = _base_rad_cfg()
    rad = cfg["hemt_physics"]["tid_radiation"]
    rad["duration_s"] = 5.0e4
    rad["irradiation_bias_srh_v1"] = {
        "name": "off_bias",
        "kinetics_model": "stable_passivation_three_state_v1",
        "E_GaN_V_cm": 5.0e4,
        "n_GaN_cm3": 1.0e14,
        "mu_h_cm2_Vs": 10.0,
        "hole_lifetime_s": 1.0e-9,
        "hole_vsat_cm_s": 1.0e7,
        "electron_capture_cm3_s": 1.0e-15,
        "stabilization_rate_s": 1.0e-3,
    }
    info = apply_radiation_kinetics(cfg)
    assert info is not None
    assert info["dose_GaN_Gy"] > rad["acceptor_activation"]["onset_Gy_GaN"]
    assert 0.0 < info["barrier_holes_cm2"] <= 5e11
    assert 0.0 < info["neutralized_cm2"] <= 2.0e12 * 0.6
    assert 0.0 < info["activated_cm2"] <= 1.0e12
    assert cfg["hemt_physics"]["tid_acceptor_v1"]["radiation_override"] is True


def test_barrier_holes_saturation_model_is_monotonic_and_bounded():
    cfg = {
        "hemt_physics": {
            "tid": {
                "enabled": True,
                "model": "barrier_holes_saturation_v1",
                "dose_Mrad_SiO2": 3.5,
                "N_sat_cm2": 4.0e11,
                "D_char_Mrad_SiO2": 1.0,
            }
        }
    }
    res = apply_tid_dose(cfg)
    expected = 4.0e11 * (-math.expm1(-3.5))
    assert res["barrier_holes_cm2"] == pytest.approx(expected, rel=1e-12)
    assert cfg["hemt_physics"]["tid_barrier_holes"]["sheet_density_cm2"] == pytest.approx(expected, rel=1e-12)


def test_full_co60_gamma_tid_config_passes_device_schema_validation():
    cfg = copy.deepcopy(device_json("AlGaN_GaN_HEMT_TRANSPORT_V1"))
    rad_part = _base_rad_cfg()["hemt_physics"]
    cfg["hemt_physics"]["tid_acceptor_v1"] = rad_part["tid_acceptor_v1"]
    cfg["hemt_physics"]["tid_radiation"] = rad_part["tid_radiation"]
    cfg["hemt_physics"]["tid_radiation"]["irradiation_bias_srh_v1"] = {
        "name": "off_bias",
        "kinetics_model": "stable_passivation_three_state_v1",
        "E_GaN_V_cm": 5.0e4,
        "n_GaN_cm3": 1.0e14,
        "mu_h_cm2_Vs": 10.0,
        "hole_lifetime_s": 1.0e-9,
        "hole_vsat_cm_s": 1.0e7,
        "electron_capture_cm3_s": 1.0e-15,
        "stabilization_rate_s": 1.0e-3,
    }
    det = Detector(cfg["det_name"], cfg)
    assert det.device_dict["hemt_physics"]["tid_radiation"]["dose_source"] == "co60"


def _drop_devsim(device: str) -> None:
    import devsim

    if device in devsim.get_device_list():
        devsim.delete_device(device=device)
    if device in devsim.get_mesh_list():
        devsim.delete_mesh(mesh=device)


def _compact_hemt_config() -> dict:
    cfg = copy.deepcopy(device_json("AlGaN_GaN_HEMT_TRANSPORT_V1"))
    # Compact 2D mesh preserving exact physical geometry (5 um x 2 um, 20 nm barrier).
    cfg["mesh"]["2D_mesh"]["mesh_line"] = [
        {"dir": "x", "pos": -2e-6, "ps": 2e-6},
        {"dir": "x", "pos": 0.0, "ps": 4e-5},
        {"dir": "x", "pos": 2e-4, "ps": 1e-5},
        {"dir": "x", "pos": 3e-4, "ps": 1e-5},
        {"dir": "x", "pos": 5e-4, "ps": 4e-5},
        {"dir": "x", "pos": 5.02e-4, "ps": 2e-6},
        {"dir": "y", "pos": -1e-6, "ps": 5e-7},
        {"dir": "y", "pos": 0.0, "ps": 1e-7},
        {"dir": "y", "pos": 2e-6, "ps": 1e-7},
        {"dir": "y", "pos": 3e-6, "ps": 2e-7},
        {"dir": "y", "pos": 2e-4, "ps": 2e-5},
    ]
    t = cfg["hemt_physics"]["transport_v1"]
    t["gate_ramp_steps"] = 10
    t["polarization_ramp_steps"] = 10
    t["drain_ramp_steps"] = 4
    t["velocity_saturation"] = True
    t["current_discretization"] = "gsg"
    return cfg


def _run_compact(tmp_path, tag: str, mutator=None, idvd=False):
    from raser.core.field.hemt_solver_2d_transport_v1 import run_hemt_transport

    cfg = _compact_hemt_config()
    if idvd:
        cfg["hemt_physics"]["transport_v1"]["idvd_sweep"] = {
            "enabled": True,
            "gate_voltages_V": [-2.0, 0.0],
            "drain_stop_V": 0.2,
            "drain_step_V": 0.1,
            "gate_ramp_step_V": 0.5,
        }
    if mutator is not None:
        mutator(cfg)

    device = cfg["det_name"]
    _drop_devsim(device)
    out = tmp_path / tag
    try:
        detector = Detector(device, cfg)
        summary = run_hemt_transport(
            detector,
            {
                "bias": 0.0,
                "_field_directory": str(out),
                "own": {
                    "drain_bias": 0.05,
                    "gate_start": -7.0,
                    "gate_stop": 0.0,
                    "gate_step": 0.25,
                },
            },
            {"weightfield": False},
        )
    finally:
        _drop_devsim(device)

    with (out / "HEMT_TRANSPORT_IdVg.csv").open(encoding="utf-8") as fp:
        rows = list(csv.DictReader(fp))
    currents = {float(r["Vg_V"]): float(r["Id_mA_per_mm"]) for r in rows}
    return summary, currents, out


@pytest.mark.devsim
def test_gsg_kcl_conservation_and_radiation_trap_vth_shifts(tmp_path):
    # 1) Unirradiated GSG + velocity saturation + Id-Vd baseline across pinch-off.
    base_summary, base_id, base_dir = _run_compact(tmp_path, "baseline", idvd=True)
    assert base_summary["maximum_source_drain_current_mismatch_relative"] < 1e-12
    assert 0.0 < base_id[-7.0] < 1.0 < base_id[-3.0] < base_id[0.0]
    base_vth = base_summary["threshold_constant_current_1mA_per_mm_V"]
    assert base_vth is not None and -7.0 < base_vth < -3.0

    idvd_path = base_dir / "HEMT_TRANSPORT_IdVd.csv"
    assert idvd_path.is_file()
    with idvd_path.open(encoding="utf-8") as fp:
        idvd_rows = list(csv.DictReader(fp))
    vg0 = [float(r["Id_mA_per_mm"]) for r in idvd_rows if abs(float(r["Vg_V"])) < 1e-9]
    assert len(vg0) == 3 and vg0[0] < vg0[1] < vg0[2]
    assert all(
        float(r["source_drain_current_mismatch_relative"]) < 1e-12
        for r in idvd_rows
        if float(r["Vds_V"]) > 0
    )

    # 2) Positive AlGaN barrier trapped holes + interface donor traps -> negative Vth shift.
    def add_positive_gamma_charge(cfg):
        cfg["hemt_physics"]["tid"] = {
            "enabled": True,
            "model": "barrier_holes_saturation_v1",
            "dose_Mrad_SiO2": 3.5,
            "N_sat_cm2": 6.0e11,
            "D_char_Mrad_SiO2": 1.0,
        }
        cfg["hemt_physics"]["tid_interface"] = {
            "sheet_density_cm2": 4.0e11,
            "level_below_Ec_eV": 0.8,
            "smear_width_nm": 5.0,
            "degeneracy": 2.0,
            "ramp_steps": 6,
        }

    pos_summary, pos_id, _ = _run_compact(tmp_path, "pos_gamma", add_positive_gamma_charge)
    assert pos_summary["maximum_source_drain_current_mismatch_relative"] < 1e-12
    pos_vth = pos_summary["threshold_constant_current_1mA_per_mm_V"]
    assert pos_vth is not None and pos_vth < base_vth - 0.1

    # 3) Negative GaN near-interface (HT2) + buffer (HT1) acceptor traps -> positive Vth shift.
    def add_buffer_acceptors(cfg):
        cfg["hemt_physics"]["tid_acceptor_v1"] = {
            "enabled": True,
            "initial_sheet_cm2": 5.0e11,
            "level_below_Ec_eV": 0.8,
            "degeneracy": 2.0,
            "width_nm": 5.0,
            "ramp_steps": 8,
        }
        cfg["hemt_physics"]["buffer_acceptor_trap_v1"] = {
            "enabled": True,
            "density_cm3": 8.0e14,
            "depth_below_Ec_eV": 1.5,
            "degeneracy": 2.0,
            "start_depth_nm": 300.0,
            "ramp_steps": 10,
        }

    acc_summary, acc_id, _ = _run_compact(tmp_path, "buffer_acc", add_buffer_acceptors)
    assert acc_summary["maximum_source_drain_current_mismatch_relative"] < 1e-12
    acc_vth = acc_summary["threshold_constant_current_1mA_per_mm_V"]
    assert acc_vth is not None and acc_vth > base_vth + 0.05
    print(
        f"[VERIFY-VTH] base={base_vth:.4f} V | pos_gamma={pos_vth:.4f} V (dVth={pos_vth - base_vth:+.4f} V) "
        f"| buffer_acc={acc_vth:.4f} V (dVth={acc_vth - base_vth:+.4f} V)",
        flush=True,
    )

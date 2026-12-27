#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Exploratory 2D AlGaN/GaN HEMT drift-diffusion branch for RASER/DEVSIM.

This is an isolated electron-only DC transport branch. It preserves the existing
RASER material/mesh creation and HEMT polarization parameterization, with opt-in
extensions for pure-gamma TID dosimetry/radiation traps, Caughey-Thomas velocity
saturation, Scharfetter-Gummel / generalized Fermi-Dirac SG discretization, and
adaptive Id-Vd output sweeps.
"""

import copy
import csv
import json
import math
from pathlib import Path

import devsim

from raser.core.model.constants import BOLTZMANN_J_PER_K
from raser.core.model.constants import ELEMENTARY_CHARGE_C

from . import model_create
from .create_mesh import DevsimMesh
from .create_mesh import validate_hemt_doping
from .create_parameter import create_parameter
from .hemt_gamma_tid import HEMT_PHYSICS_KEYS
from .hemt_gamma_tid import apply_tid_dose
from .hemt_gamma_tid import install_electron_statistics
from .hemt_gamma_tid import install_gamma_traps
from .hemt_gamma_tid import install_velocity_saturation
from .hemt_gamma_tid import normalize_tid_interface_kernel
from .hemt_gamma_tid import ramp_gamma_traps
from .hemt_gamma_tid import restore_dd_state
from .hemt_gamma_tid import run_idvd_sweep
from .hemt_gamma_tid import save_dd_state
from .hemt_plots import interface_sheet_density
from .hemt_plots import plot_transport
from .hemt_sweep import gate_voltages
from .hemt_sweep import sweep_settings

Q = ELEMENTARY_CHARGE_C
KB = BOLTZMANN_J_PER_K
ALGAN = "AlGaN_barrier"
GAN = "GaN_buffer"
IFACE = "AlGaN_GaN_interface"


def _node(device, region, name, expression):
    model_create.CreateNodeModel(device, region, name, expression)


def _edge(device, region, name, expression):
    model_create.CreateEdgeModel(device, region, name, expression)


def _solve(device, cfg, stage):
    args = {"type": "dc", **cfg["solver"]}
    try:
        devsim.solve(**args)
    except Exception as exc:
        raise RuntimeError(
            f"HEMT_TRANSPORT_V1 solve failed during {stage} for {device}: "
            f"{exc} (solver options={args})"
        ) from exc


def _set_device_parameter(device, name, value):
    devsim.set_parameter(device=device, name=name, value=float(value))


def _create_potential_contact(device, contact, bias_parameter, ohmic_enabled=False):
    model = f"HT1_{contact}_PotentialBC"
    expr = (
        f"Potential-({bias_parameter}+HEMT_OhmicPhi*HEMT_OhmicScale)"
        if ohmic_enabled and contact in ("source", "drain")
        else f"Potential-{bias_parameter}"
    )
    model_create.CreateContactNodeModel(device, contact, model, expr)
    model_create.CreateContactNodeModel(device, contact, f"{model}:Potential", "1")
    devsim.contact_equation(
        device=device,
        contact=contact,
        name="PotentialEquation",
        node_model=model,
        edge_charge_model="PotentialEdgeFlux",
    )


def _create_fn_contact(device, contact, bias_parameter):
    model = f"HT1_{contact}_FnBC"
    model_create.CreateContactNodeModel(
        device, contact, model, f"HEMT_Fn-{bias_parameter}"
    )
    model_create.CreateContactNodeModel(device, contact, f"{model}:HEMT_Fn", "1")
    devsim.contact_equation(
        device=device,
        contact=contact,
        name="ElectronContinuityEquation",
        node_model=model,
        edge_current_model="ElectronCurrent",
    )


def _create_region_models(
    device,
    region,
    material,
    ef,
    mobility,
    cfg,
    interface_y_cm,
    *,
    fermi_model="devsim",
    use_vsat=False,
    vsat=None,
    beta=None,
    discretization="sg",
):
    """Create a coupled Potential / electron quasi-Fermi system for one region."""
    devsim.set_parameter(device=device, region=region, name="HEMT_mu_n", value=float(mobility))
    devsim.set_parameter(device=device, region=region, name="HEMT_Ef_initial", value=float(ef))

    model_create.CreateSolution(device, region, "Potential")
    model_create.CreateSolution(device, region, "HEMT_Fn")
    devsim.node_model(device=device, region=region, name="PotentialInitialZero", equation="0.0")
    devsim.set_node_values(device=device, region=region, name="Potential", init_from="PotentialInitialZero")
    devsim.node_model(device=device, region=region, name="HEMT_FnInitial", equation=f"{float(ef):.16g}")
    devsim.set_node_values(
        device=device, region=region, name="HEMT_Fn", init_from="HEMT_FnInitial"
    )

    install_electron_statistics(device, region, model=fermi_model)

    if material == "GaN":
        hp = cfg["hemt_physics"]
        spread_nm = float(hp.get("polarization_spread_nm", 5.0))
        if spread_nm < 1.0:
            raise ValueError("polarization_spread_nm must be >= 1 nm for this preliminary mesh model")
        pol_scale_factor = float(hp.get("polarization_scale_factor", 1.0))
        sigma_target = (
            float(devsim.get_parameter(device=device, region=region, name="SigmaPol_C_cm2"))
            * pol_scale_factor
        )
        sigma = sigma_target
        if bool(hp.get("normalize_polarization_fvm_v2", False)):
            xs_p = devsim.get_node_model_values(device=device, region=region, name="x")
            ys_p = devsim.get_node_model_values(device=device, region=region, name="y")
            vs_p = devsim.get_node_model_values(device=device, region=region, name="NodeVolume")
            lx_p = max(xs_p) - min(xs_p)
            w_p = spread_nm * 1e-7
            kern_int = sum(
                (0.7978845608028654 / w_p)
                * math.exp(-0.5 * ((yy - float(interface_y_cm)) / w_p) ** 2)
                * vv
                for yy, vv in zip(ys_p, vs_p)
            ) / lx_p
            if kern_int <= 0.0 or not math.isfinite(kern_int):
                raise RuntimeError(f"Invalid FVM polarization kernel integral: {kern_int}")
            sigma = sigma_target / kern_int
        devsim.set_parameter(device=device, region=region, name="HEMT_PolSigma", value=sigma)
        devsim.set_parameter(device=device, region=region, name="HEMT_PolWidth", value=spread_nm * 1e-7)
        devsim.set_parameter(device=device, region=region, name="HEMT_InterfaceY", value=float(interface_y_cm))
        devsim.set_parameter(device=device, region=region, name="HEMT_PolScale", value=0.0)
        pol = (
            "HEMT_PolScale*HEMT_PolSigma*0.7978845608028654/HEMT_PolWidth*"
            "exp(-0.5*((y-HEMT_InterfaceY)/HEMT_PolWidth)^2)"
        )
        _node(device, region, "PolarizationVolume", pol)
    else:
        _node(device, region, "PolarizationVolume", "0")

    poisson_charge_model = install_gamma_traps(
        device, region, material, ef, cfg, interface_y_cm
    )

    field = "(Potential@n0-Potential@n1)*EdgeInverseLength"
    _edge(device, region, "ElectricField", field)
    model_create.CreateEdgeModelDerivatives(device, region, "ElectricField", field, "Potential")
    flux = "Permittivity*ElectricField"
    _edge(device, region, "PotentialEdgeFlux", flux)
    model_create.CreateEdgeModelDerivatives(device, region, "PotentialEdgeFlux", flux, "Potential")

    if use_vsat:
        install_velocity_saturation(device, region, vsat, beta, discretization)
    else:
        avg_n = "0.5*(Electrons@n0+Electrons@n1)"
        grad_fn = "(HEMT_Fn@n1-HEMT_Fn@n0)*EdgeInverseLength"
        jn = f"ElectronCharge*HEMT_mu_n*{avg_n}*{grad_fn}"
        _edge(device, region, "ElectronCurrent", jn)

        _edge(
            device, region, "ElectronCurrent:HEMT_Fn@n0",
            "ElectronCharge*HEMT_mu_n*(0.5*HEMT_dndF@n0*"
            "(HEMT_Fn@n1-HEMT_Fn@n0)*EdgeInverseLength-"
            "0.5*(Electrons@n0+Electrons@n1)*EdgeInverseLength)",
        )
        _edge(
            device, region, "ElectronCurrent:HEMT_Fn@n1",
            "ElectronCharge*HEMT_mu_n*(0.5*HEMT_dndF@n1*"
            "(HEMT_Fn@n1-HEMT_Fn@n0)*EdgeInverseLength+"
            "0.5*(Electrons@n0+Electrons@n1)*EdgeInverseLength)",
        )
        _edge(
            device, region, "ElectronCurrent:Potential@n0",
            "ElectronCharge*HEMT_mu_n*0.5*HEMT_dndF@n0*"
            "(HEMT_Fn@n1-HEMT_Fn@n0)*EdgeInverseLength",
        )
        _edge(
            device, region, "ElectronCurrent:Potential@n1",
            "ElectronCharge*HEMT_mu_n*0.5*HEMT_dndF@n1*"
            "(HEMT_Fn@n1-HEMT_Fn@n0)*EdgeInverseLength",
        )

    _node(device, region, "ElectronGeneration", "-ElectronCharge*U_const")
    devsim.equation(
        device=device, region=region, name="PotentialEquation",
        variable_name="Potential", node_model=poisson_charge_model,
        edge_model="PotentialEdgeFlux", variable_update="log_damp",
    )
    devsim.equation(
        device=device, region=region, name="ElectronContinuityEquation",
        variable_name="HEMT_Fn", node_model="ElectronGeneration",
        edge_model="ElectronCurrent", variable_update="log_damp",
    )


def _contact_current(device, contact):
    return float(devsim.get_contact_current(
        device=device, contact=contact, equation="ElectronContinuityEquation"
    ))


def _current_balance(source_current, drain_current):
    a, b = abs(float(source_current)), abs(float(drain_current))
    if max(a, b) < 1e-18:
        return 0.0
    return abs(a - b) / max(a, b, 1e-30)


def _save_csv(path, rows, fieldnames=None):
    if not rows and fieldnames is None:
        return
    with Path(path).open("w", newline="", encoding="utf-8") as fp:
        writer = csv.DictWriter(fp, fieldnames=fieldnames if fieldnames is not None else list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def _snapshot(device):
    rows = []
    for region in (ALGAN, GAN):
        fields = ("x", "y", "Potential", "HEMT_Fn", "Electrons", "PolarizationVolume")
        values = {
            key: list(map(float, devsim.get_node_model_values(
                device=device, region=region, name=key
            ))) for key in fields
        }
        lengths = {len(v) for v in values.values()}
        if len(lengths) != 1:
            raise RuntimeError(f"Mismatched node-model lengths in {region}: {lengths}")
        for x, y, phi, fn, n, rho_pol in zip(*(values[k] for k in fields)):
            if not all(math.isfinite(v) for v in (x, y, phi, fn, n, rho_pol)):
                raise RuntimeError(f"Non-finite output value in {region}")
            if n < 0:
                raise RuntimeError(f"Negative electron density in {region}")
            rows.append({
                "region": region, "x_um": x * 1e4, "y_nm": y * 1e7,
                "potential_V": phi, "electron_quasi_fermi_V": fn,
                "electrons_cm3": n, "polarization_C_cm3": rho_pol,
            })
    return rows


def _extract_metrics(rows):
    rows = sorted(rows, key=lambda r: r["Vg_V"])
    if len(rows) < 2:
        return {"threshold_constant_current_1mA_per_mm_V": None,
                "peak_gm_mS_per_mm": None}
    vg = [r["Vg_V"] for r in rows]
    ids = [r["Id_mA_per_mm"] for r in rows]
    gm = []
    for i in range(len(rows)):
        if i == 0:
            slope = (ids[1] - ids[0]) / (vg[1] - vg[0])
        elif i == len(rows) - 1:
            slope = (ids[-1] - ids[-2]) / (vg[-1] - vg[-2])
        else:
            slope = (ids[i + 1] - ids[i - 1]) / (vg[i + 1] - vg[i - 1])
        gm.append(slope)
    vth = None
    target = 1.0  # constant-current criterion, 1 mA/mm
    for i in range(len(rows) - 1):
        y0, y1 = ids[i] - target, ids[i + 1] - target
        if y0 == 0:
            vth = vg[i]
            break
        if y0 * y1 < 0 or y1 == 0:
            if ids[i + 1] != ids[i]:
                vth = vg[i] + (target - ids[i]) * (vg[i + 1] - vg[i]) / (ids[i + 1] - ids[i])
            else:
                vth = vg[i]
            break
    return {
        "threshold_constant_current_1mA_per_mm_V": vth,
        "peak_gm_mS_per_mm": max(gm) if gm else None,
    }


def run_hemt_transport(detector, kwargs, paras):
    """Entry point selected only by hemt_physics.transport_model."""
    raw = detector.device_dict
    hp_src = raw.get("hemt_physics", {})
    hp = {}
    for key in HEMT_PHYSICS_KEYS:
        val = hp_src.get(key)
        if val is not None:
            hp[key] = copy.deepcopy(val)
    cfg = hp.get("transport_v1", {})
    device = detector.device

    if int(detector.dimension) != 2:
        raise ValueError("HEMT_TRANSPORT_V1 requires a 2D device")
    if any(bool(kwargs.get(k)) for k in ("cv", "wf")):
        raise NotImplementedError("HEMT_TRANSPORT_V1 supports DC transfer sweeps only")
    if "doping" not in raw:
        raise KeyError("doping")
    validate_hemt_doping(raw["doping"])
    if not hp["ga_face"] or not hp["pseudomorphic_barrier"]:
        raise NotImplementedError("HEMT_TRANSPORT_V1 currently assumes a Ga-face pseudomorphic barrier")
    if "2D_mesh" not in raw.get("mesh", {}):
        raise ValueError("HEMT_TRANSPORT_V1 requires mesh.2D_mesh")
    if hp.get("transport_model") != "drift_diffusion_v1":
        raise ValueError("Select hemt_physics.transport_model='drift_diffusion_v1'")
    if kwargs.get("bias") not in (None, 0, 0.0):
        raise ValueError("Use bias=0 for the RASER launcher; drain bias is set in the app field.drain_bias")

    allow_high_vds = bool(cfg.get("allow_high_vds", False))
    own = kwargs.get("own") or {}
    if allow_high_vds:
        vds_target = float(own.get("drain_bias", cfg.get("drain_bias_V", 0.05)))
        if not math.isfinite(vds_target) or not (0.0 <= vds_target <= 20.0):
            raise ValueError("High-Vds drain_bias must be finite and in [0, 20] V")
        vg_start = float(own.get("gate_start", cfg.get("gate_start_V", -3.0)))
        vg_stop = float(own.get("gate_stop", cfg.get("gate_stop_V", 1.0)))
        vg_step = float(own.get("gate_step", cfg.get("gate_step_V", 0.25)))
        vg_grid = gate_voltages(
            {"gate_start": vg_start, "gate_stop": vg_stop, "gate_step": vg_step}
        )
    else:
        sweep = sweep_settings(own)
        vds_target = sweep["drain_bias"]
        vg_start, vg_stop, vg_step = (sweep[key] for key in ("gate_start", "gate_stop", "gate_step"))
        vg_grid = gate_voltages(sweep)

    folder = kwargs.get("_field_directory")
    if not folder:
        raise RuntimeError("RASER did not provide _field_directory")
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)

    mesh_cfg = raw["mesh"]["2D_mesh"]
    regions_cfg = {r["region"]: r for r in mesh_cfg.get("region", [])}
    if ALGAN not in regions_cfg or GAN not in regions_cfg:
        raise ValueError("Transport config must contain AlGaN_barrier and GaN_buffer")
    contacts = {c["name"]: c for c in mesh_cfg.get("contact", [])}
    for name in ("source", "gate", "drain"):
        if name not in contacts:
            raise ValueError(f"Transport config is missing contact {name}")
    if contacts["source"].get("region") != GAN or contacts["drain"].get("region") != GAN:
        raise ValueError("For this simplified branch, source and drain must contact GaN_buffer")
    if contacts["gate"].get("region") != ALGAN:
        raise ValueError("Gate must contact AlGaN_barrier")

    work_raw = {
        "hemt_physics": hp,
        "mesh": {"2D_mesh": copy.deepcopy(mesh_cfg)},
    }
    # Apply pure-gamma TID dose/kinetics on the working copy before building region charge models.
    tid_kinetics_info = apply_tid_dose(work_raw)

    mesh = DevsimMesh(detector, devsim_solve_paras=paras, output_directory=str(folder))
    mesh.mesh_define()
    actual_regions = set(devsim.get_region_list(device=device))
    if not {ALGAN, GAN}.issubset(actual_regions):
        raise ValueError(f"Missing semiconductor regions; got {sorted(actual_regions)}")
    actual_contacts = set(devsim.get_contact_list(device=device))
    if not {"source", "gate", "drain"}.issubset(actual_contacts):
        raise ValueError(f"Missing required contacts after mesh generation: {sorted(actual_contacts)}")
    actual_interfaces = set(devsim.get_interface_list(device=device))
    if IFACE not in actual_interfaces:
        raise ValueError(f"Missing heterointerface {IFACE}; found {sorted(actual_interfaces)}")

    create_parameter(detector, device, detector.region)
    T = float(detector.temperature)
    vt = KB * T / Q
    nc_gan = float(devsim.get_parameter(device=device, region=GAN, name="N_c"))
    doping = raw.get("doping", {})
    local = doping.get("by_region", {}).get(GAN, {})
    nd = float(local.get("Donors", doping.get("Donors", 0.0)))
    na = float(local.get("Acceptors", doping.get("Acceptors", 0.0)))
    if nd <= na or nc_gan <= 0:
        raise ValueError("Initial model requires n-type GaN with Donors > Acceptors and Nc > 0")
    ef = vt * math.log((nd - na) / nc_gan)
    sigma_cm2 = float(devsim.get_parameter(device=device, region=GAN, name="SigmaPol_C_cm2"))
    delta_ec = float(devsim.get_parameter(device=device, region=ALGAN, name="EcOffset_eV"))
    phi_bn = float(devsim.get_parameter(device=device, region=ALGAN, name="SchottkyPhiBn_eV"))
    interface_y_cm = float(regions_cfg[ALGAN]["yh"])

    mu_gan = float(cfg.get("mu_n_gan_cm2_Vs", 1000.0))
    mu_algan = float(cfg.get("mu_n_algan_cm2_Vs", 300.0))
    if min(mu_gan, mu_algan) <= 0:
        raise ValueError("Electron mobilities must be positive")

    use_vsat = bool(
        cfg.get("velocity_saturation", False)
        or "current_discretization" in cfg
        or "vsat_gan_cm_s" in cfg
        or "vsat_algan_cm_s" in cfg
    )
    discretization = cfg.get("current_discretization", "sg")
    fermi_model = cfg.get("fermi_model", "bb" if (use_vsat and discretization == "gsg") else "devsim")
    if use_vsat and discretization == "gsg":
        fermi_model = "bb"
    vsat_gan = float(cfg.get("vsat_gan_cm_s", 2.0e7))
    vsat_algan = float(cfg.get("vsat_algan_cm_s", 1.1e7))
    beta_gan = float(cfg.get("caughey_beta_gan", 2.6))
    beta_algan = float(cfg.get("caughey_beta_algan", 2.6))

    ohmic_cfg = hp.get("ohmic_contact_v2", {})
    ohmic_enabled = bool(ohmic_cfg.get("enabled", False))
    if ohmic_enabled:
        _set_device_parameter(device, "HEMT_OhmicPhi", float(ohmic_cfg.get("phi_V", 0.36)))
        _set_device_parameter(device, "HEMT_OhmicScale", 0.0)

    _create_region_models(
        device, ALGAN, "AlGaN", ef, mu_algan, work_raw, interface_y_cm,
        fermi_model=fermi_model, use_vsat=use_vsat, vsat=vsat_algan,
        beta=beta_algan, discretization=discretization,
    )
    _create_region_models(
        device, GAN, "GaN", ef, mu_gan, work_raw, interface_y_cm,
        fermi_model=fermi_model, use_vsat=use_vsat, vsat=vsat_gan,
        beta=beta_gan, discretization=discretization,
    )

    continuity = model_create.CreateContinuousInterfaceModel(device, IFACE, "Potential")
    devsim.interface_equation(
        device=device, interface=IFACE, name="PotentialEquation",
        interface_model=continuity, type="continuous",
    )
    independent_fp = bool(hp.get("hole_equilibrium_baseline_v1", {}).get("independent_fp", False))
    if independent_fp:
        fp_continuity = model_create.CreateContinuousInterfaceModel(device, IFACE, "HEMT_Fp")
        devsim.interface_equation(
            device=device, interface=IFACE, name="HTB_HoleEquation",
            interface_model=fp_continuity, type="continuous",
        )
    fn_continuity = model_create.CreateContinuousInterfaceModel(device, IFACE, "HEMT_Fn")
    devsim.interface_equation(
        device=device, interface=IFACE, name="ElectronContinuityEquation",
        interface_model=fn_continuity, type="continuous",
    )

    for contact in ("source", "gate", "drain"):
        _set_device_parameter(device, f"HT1_{contact}_PotentialBias", 0.0)
    for contact in ("source", "drain"):
        _set_device_parameter(device, f"HT1_{contact}_FnBias", ef)
    for contact in ("source", "gate", "drain"):
        _create_potential_contact(device, contact, f"HT1_{contact}_PotentialBias", ohmic_enabled=ohmic_enabled)
    for contact in ("source", "drain"):
        _create_fn_contact(device, contact, f"HT1_{contact}_FnBias")
        if independent_fp:
            fp_bc = f"HTB_{contact}_FpBC"
            model_create.CreateContactNodeModel(device, contact, fp_bc, f"HEMT_Fp-HT1_{contact}_FnBias")
            model_create.CreateContactNodeModel(device, contact, f"{fp_bc}:HEMT_Fp", "1")
            devsim.contact_equation(
                device=device, contact=contact, name="HTB_HoleEquation",
                node_model=fp_bc, edge_current_model="HTB_HoleFluxScaled",
            )

    gate_base = delta_ec - ef - phi_bn
    _set_device_parameter(device, "HT1_gate_PotentialBias", 0.0)
    devsim.set_parameter(device=device, region=GAN, name="HEMT_PolScale", value=0.0)
    normalize_tid_interface_kernel(device, work_raw)

    solve_cfg = {
        "solver": {
            "absolute_error": float(cfg.get("absolute_error", 1e-12)),
            "relative_error": float(cfg.get("relative_error", 1e-7)),
            "maximum_iterations": int(cfg.get("maximum_iterations", 100)),
        }
    }
    print(f"[HEMT-TRANSPORT] branch=electron-only 2D DD; stats={fermi_model}; vsat={use_vsat}", flush=True)
    print(f"[HEMT-TRANSPORT] x_Al={float(hp['al_mole_fraction']):.4f}, T={T:.1f} K, "
          f"sigma_pol={sigma_cm2:.6e} C/cm^2, Ef_initial={ef:.6f} V", flush=True)
    print(f"[HEMT-TRANSPORT] mobility: GaN={mu_gan:g}, AlGaN={mu_algan:g} cm^2/(V s); "
          f"gate baseline={gate_base:.6f} V", flush=True)

    _set_device_parameter(device, "HT1_source_PotentialBias", 0.0)
    _set_device_parameter(device, "HT1_drain_PotentialBias", 0.0)
    _set_device_parameter(device, "HT1_source_FnBias", ef)
    _set_device_parameter(device, "HT1_drain_FnBias", ef)
    _set_device_parameter(device, "HT1_gate_PotentialBias", 0.0)
    _solve(device, solve_cfg, "initial equilibrium (gate=0, polarization=off)")

    gate_ramp_steps = max(1, int(cfg.get("gate_ramp_steps", 20)))
    for i in range(1, gate_ramp_steps + 1):
        val = gate_base * i / gate_ramp_steps
        _set_device_parameter(device, "HT1_gate_PotentialBias", val)
        _solve(device, solve_cfg, f"gate baseline ramp {i}/{gate_ramp_steps}")

    pol_steps = max(1, int(cfg.get("polarization_ramp_steps", 20)))
    for i in range(1, pol_steps + 1):
        devsim.set_parameter(device=device, region=GAN, name="HEMT_PolScale", value=i / pol_steps)
        if ohmic_enabled:
            _set_device_parameter(device, "HEMT_OhmicScale", i / pol_steps)
        _solve(device, solve_cfg, f"polarization ramp {i}/{pol_steps}")

    ramp_gamma_traps(device, work_raw, lambda stage: _solve(device, solve_cfg, stage))

    vds_steps = max(1, int(cfg.get("drain_ramp_steps", 5)))
    if allow_high_vds:
        cur_vd = 0.0
        max_dv = max(vds_target / vds_steps, 1e-4) if vds_target > 0 else 0.05
        dv = max_dv
        saved_vd = save_dd_state(device)
        while abs(vds_target - cur_vd) > 1e-12:
            nxt_vd = min(vds_target, cur_vd + dv)
            _set_device_parameter(device, "HT1_source_PotentialBias", 0.0)
            _set_device_parameter(device, "HT1_drain_PotentialBias", nxt_vd)
            _set_device_parameter(device, "HT1_source_FnBias", ef)
            _set_device_parameter(device, "HT1_drain_FnBias", ef - nxt_vd)
            try:
                _solve(device, solve_cfg, f"drain bias ramp Vds={nxt_vd:.6g} V")
                cur_vd = nxt_vd
                saved_vd = save_dd_state(device)
                dv = min(max_dv, dv * 1.5)
            except RuntimeError:
                restore_dd_state(device, saved_vd)
                _set_device_parameter(device, "HT1_drain_PotentialBias", cur_vd)
                _set_device_parameter(device, "HT1_drain_FnBias", ef - cur_vd)
                dv *= 0.5
                if dv < 1e-3:
                    raise
    else:
        for i in range(1, vds_steps + 1):
            vds = vds_target * i / vds_steps
            _set_device_parameter(device, "HT1_source_PotentialBias", 0.0)
            _set_device_parameter(device, "HT1_drain_PotentialBias", vds)
            _set_device_parameter(device, "HT1_source_FnBias", ef)
            _set_device_parameter(device, "HT1_drain_FnBias", ef - vds)
            _solve(device, solve_cfg, f"drain bias ramp {i}/{vds_steps}, Vds={vds:.6g} V")

    if allow_high_vds:
        vg0_state = save_dd_state(device)
        pos_seq = sorted(v for v in vg_grid if v >= 0.0)
        neg_seq = sorted((v for v in vg_grid if v < 0.0), reverse=True)
        sequence = pos_seq + neg_seq
        split_idx = len(pos_seq)
        cur_vg_sw = 0.0
        cur_vg_state = vg0_state
        pinchoff_stopped = False
    else:
        pre_steps = max(1, int(math.ceil(abs(vg_start) / vg_step)))
        for j in range(1, pre_steps + 1):
            vg_pre = vg_start * j / pre_steps
            _set_device_parameter(device, "HT1_gate_PotentialBias", gate_base + vg_pre)
            _solve(device, solve_cfg, f"gate pre-ramp {j}/{pre_steps}, Vg={vg_pre:.6g} V")
        sequence = sorted(vg_grid)
        split_idx = -1

    area_factor = float(raw.get("area_factor", 1.0))
    transfer_rows = []
    max_balance = 0.0
    for idx, vg in enumerate(sequence, 1):
        if allow_high_vds:
            if idx - 1 == split_idx:
                restore_dd_state(device, vg0_state)
                _set_device_parameter(device, "HT1_gate_PotentialBias", gate_base)
                cur_vg_sw = 0.0
                cur_vg_state = vg0_state
            if pinchoff_stopped:
                continue
            dvg_s = min(abs(vg - cur_vg_sw), max(vg_step, 0.05))
            ok_pt = True
            while abs(vg - cur_vg_sw) > 1e-12:
                dir_s = 1.0 if vg > cur_vg_sw else -1.0
                nxt_s = cur_vg_sw + dir_s * min(dvg_s, abs(vg - cur_vg_sw))
                _set_device_parameter(device, "HT1_gate_PotentialBias", gate_base + nxt_s)
                try:
                    _solve(device, solve_cfg, f"Id-Vg point {idx}/{len(sequence)}, Vg={nxt_s:.6g} V")
                    cur_vg_sw = nxt_s
                    cur_vg_state = save_dd_state(device)
                    dvg_s = min(max(vg_step, 0.05), dvg_s * 1.5)
                except RuntimeError:
                    restore_dd_state(device, cur_vg_state)
                    _set_device_parameter(device, "HT1_gate_PotentialBias", gate_base + cur_vg_sw)
                    dvg_s *= 0.5
                    if dvg_s < 2e-3:
                        if vg < 0.0:
                            pinchoff_stopped = True
                            ok_pt = False
                            break
                        raise
            if not ok_pt:
                continue
        else:
            _set_device_parameter(device, "HT1_gate_PotentialBias", gate_base + vg)
            _solve(device, solve_cfg, f"Id-Vg point {idx}/{len(sequence)}, Vg={vg:.6g} V")

        isrc = _contact_current(device, "source")
        idrn = _contact_current(device, "drain")
        balance = _current_balance(isrc, idrn)
        max_balance = max(max_balance, balance)
        row = {
            "Vg_V": float(vg),
            "Vds_V": float(vds_target),
            "Is_signed_A_per_cm": float(isrc),
            "Id_signed_A_per_cm": float(idrn),
            "Id_mA_per_mm": abs(float(idrn)) * 100.0 * area_factor,
            "source_drain_current_mismatch_relative": float(balance),
        }
        transfer_rows.append(row)
        print(f"[HEMT-TRANSPORT] Vg={vg:+.3f} V, Vds={vds_target:.3f} V, "
              f"|Id|={row['Id_mA_per_mm']:.6g} mA/mm, balance={balance:.3e}", flush=True)

    transfer_sorted = sorted(transfer_rows, key=lambda r: r["Vg_V"])
    _save_csv(folder / "HEMT_TRANSPORT_IdVg.csv", transfer_sorted)
    profiles = _snapshot(device)
    _save_csv(folder / "HEMT_TRANSPORT_final_profile.csv", profiles)
    devsim.write_devices(file=str(folder / "HEMT_TRANSPORT_final.devsim"), type="devsim")
    interface_nm = interface_y_cm * 1e7
    sheet = interface_sheet_density(profiles, interface_nm)
    _save_csv(
        folder / "HEMT_TRANSPORT_2DEG_sheet_density.csv",
        sheet,
        ("x_um", "background_cm3", "sheet_density_cm-2"),
    )

    idvd_rows = run_idvd_sweep(
        device,
        cfg,
        ef,
        gate_base,
        sequence,
        area_factor,
        folder,
        _solve,
        _set_device_parameter,
        _contact_current,
        _current_balance,
    )

    plot_transport(folder)
    metrics = _extract_metrics(transfer_sorted)

    limitations = [
        "Exploratory 2D electron-only drift-diffusion; no full SRH recombination or transient SET kinetics.",
        "No gate leakage, self-heating, or impact ionization.",
        "No Schrödinger-Poisson or density-gradient quantum confinement; 2DEG is not quantum-corrected in 2D.",
        "Polarization sheet is represented by a normalized half-Gaussian in GaN; width is a numerical regularization.",
        "Source/drain use simplified lateral GaN side contacts unless ohmic_contact_v2 is explicitly enabled.",
    ]
    max_id_mA_mm = max((r["Id_mA_per_mm"] for r in transfer_sorted), default=0.0)
    run_status = (
        "COMPLETED_EXPLORATORY_TRANSPORT_SWEEP"
        if max_balance <= 1e-3 and max_id_mA_mm >= 1e-12
        else "COMPLETED_WITH_NUMERICAL_WARNINGS"
    )
    summary = {
        "status": run_status,
        "device": device,
        "temperature_K": T,
        "al_mole_fraction": float(hp["al_mole_fraction"]),
        "polarization_sigma_C_cm2": sigma_cm2,
        "fermi_initial_V": ef,
        "gate_baseline_V": gate_base,
        "drain_bias_V": vds_target,
        "gate_sweep_V": [vg_start, vg_stop, vg_step],
        "mobility_GaN_cm2_Vs": mu_gan,
        "mobility_AlGaN_cm2_Vs": mu_algan,
        "number_of_gate_points": len(transfer_sorted),
        "maximum_source_drain_current_mismatch_relative": max_balance,
        **metrics,
        "limitations": limitations,
        "interpretation": "Successful numerical output is a transport-framework smoke test, not by itself a literature or experimental validation.",
    }
    if tid_kinetics_info is not None or idvd_rows:
        summary["gamma_tid"] = {
            "kinetics": tid_kinetics_info,
            "barrier_holes_sheet_cm2": float(hp.get("tid_barrier_holes", {}).get("sheet_density_cm2", 0.0)),
            "interface_donor_sheet_cm2": float(hp.get("tid_interface", {}).get("sheet_density_cm2", 0.0)),
            "idvd_points": len(idvd_rows),
        }
    with (folder / "HEMT_TRANSPORT_summary.json").open("w", encoding="utf-8") as fp:
        json.dump(summary, fp, indent=2, ensure_ascii=False, allow_nan=False)
    print("[HEMT-TRANSPORT] outputs saved to", folder, flush=True)
    print("[HEMT-TRANSPORT] summary:", json.dumps(summary, ensure_ascii=False), flush=True)
    if max_balance > 1e-3:
        print("[HEMT-TRANSPORT][WARNING] source/drain current mismatch exceeds 0.1%; inspect interface and boundary fluxes before using the curve.", flush=True)
    if max_id_mA_mm < 1e-12:
        print("[HEMT-TRANSPORT][WARNING] All drain currents are effectively zero; do not interpret this as a physical transfer curve.", flush=True)
    return summary

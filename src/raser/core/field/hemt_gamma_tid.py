#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Pure-gamma TID dosimetry, trapping kinetics, radiation traps, and DC
high-field / Id-Vd calibration helpers for the 2D AlGaN/GaN HEMT solver.

All features in this module are opt-in via ``hemt_physics`` configuration
blocks so the default exploratory baseline remains unchanged.
"""

from __future__ import annotations

import csv
import math
from pathlib import Path

import numpy as np

from raser.core.model.constants import BOLTZMANN_J_PER_K
from raser.core.model.constants import ELEMENTARY_CHARGE_C

Q = ELEMENTARY_CHARGE_C
KB = BOLTZMANN_J_PER_K
ALGAN = "AlGaN_barrier"
GAN = "GaN_buffer"

HEMT_PHYSICS_KEYS = (
    "transport_model",
    "transport_v1",
    "al_mole_fraction",
    "ga_face",
    "pseudomorphic_barrier",
    "polarization_parameter_set",
    "band_parameter_set",
    "polarization_spread_nm",
    "polarization_scale_factor",
    "normalize_polarization_fvm_v2",
    "tid",
    "tid_radiation",
    "tid_barrier_holes",
    "tid_interface",
    "tid_acceptor_v1",
    "buffer_acceptor_trap_v1",
    "ohmic_contact_v2",
    "hole_equilibrium_baseline_v1",
    "hole_transport_v1",
)


def _devsim():
    import devsim

    return devsim


def _model_create():
    from . import model_create

    return model_create


def _node(device, region, name, expression):
    _model_create().CreateNodeModel(device, region, name, expression)


def _edge(device, region, name, expression):
    _model_create().CreateEdgeModel(device, region, name, expression)


def save_dd_state(device):
    """Snapshot 2D Potential / electron quasi-Fermi nodal vectors."""
    return {
        (r, v): list(_devsim().get_node_model_values(device=device, region=r, name=v))
        for r in (ALGAN, GAN)
        for v in ("Potential", "HEMT_Fn")
    }


def restore_dd_state(device, state):
    """Restore a previously snapshotted 2D drift-diffusion state."""
    for (r, v), vals in state.items():
        _devsim().set_node_values(device=device, region=r, name=v, values=vals)


def apply_xray_10kev_absorption(cfg):
    """10-keV monoenergetic, normal-incidence slab approximation (NIST)."""
    hp = cfg["hemt_physics"]
    rad = hp["tid_radiation"]

    energy = float(rad["photon_energy_keV"])
    flux = float(rad["photon_flux_cm2_s"])

    if not math.isfinite(energy) or abs(energy - 10.0) > 1e-10:
        raise ValueError("NIST photon coefficients support exactly 10 keV")
    if not math.isfinite(flux) or flux < 0:
        raise ValueError("Invalid photon flux")

    x = float(hp["al_mole_fraction"])
    if not 0.0 <= x <= 1.0:
        raise ValueError("Invalid Al composition")

    atom = {
        "Ga": (69.723, 34.21, 32.50),
        "Al": (26.9815385, 26.23, 25.43),
        "N": (14.0067, 3.879, 3.545),
    }

    def mixture(formula):
        total = sum(atom[k][0] * n for k, n in formula.items())
        mu = sum(atom[k][0] * n * atom[k][1] / total for k, n in formula.items())
        mu_en = sum(atom[k][0] * n * atom[k][2] / total for k, n in formula.items())
        return mu, mu_en

    mu_al, en_al = mixture({"Al": x, "Ga": 1.0 - x, "N": 1.0})
    mu_ga, en_ga = mixture({"Ga": 1.0, "N": 1.0})

    regions = {r["region"]: r for r in cfg["mesh"]["2D_mesh"]["region"]}
    al = regions[ALGAN]
    ga = regions[GAN]
    thickness_al = float(al["yh"]) - float(al["yl"])
    thickness_ga = float(ga["yh"]) - float(ga["yl"])
    if thickness_al <= 0 or thickness_ga <= 0 or abs(float(al["yh"]) - float(ga["yl"])) > 1e-9:
        raise ValueError("Unexpected GaN/AlGaN vertical geometry")

    mats = rad["materials"]
    rho_al = float(mats["AlGaN"]["density_kg_cm3"]) * 1000.0
    rho_ga = float(mats["GaN"]["density_kg_cm3"]) * 1000.0
    if not all(math.isfinite(v) and v > 0 for v in (rho_al, rho_ga)):
        raise ValueError("Invalid material density")

    tau_al = mu_al * rho_al * thickness_al
    tau_ga = mu_ga * rho_ga * thickness_ga

    def average_factor(tau):
        return -math.expm1(-tau) / tau if tau > 0 else 1.0

    energy_flux = flux * (energy * 1e3 * Q)
    dose_rate_al = 1000.0 * energy_flux * en_al * average_factor(tau_al)
    dose_rate_ga = 1000.0 * energy_flux * math.exp(-tau_al) * en_ga * average_factor(tau_ga)

    mats["AlGaN"]["dose_rate_Gy_s"] = dose_rate_al
    mats["GaN"]["dose_rate_Gy_s"] = dose_rate_ga
    return dose_rate_al, dose_rate_ga


def apply_co60_absorption(cfg):
    """Two-line Co-60 (1.173 / 1.332 MeV) Si-reference dose-rate conversion."""
    hp = cfg["hemt_physics"]
    rad = hp["tid_radiation"]

    si_rate = float(rad["dose_rate_Si_Gy_s"])
    if not math.isfinite(si_rate) or si_rate < 0:
        raise ValueError("Invalid Co-60 Si reference dose rate")

    x = float(hp["al_mole_fraction"])
    if not 0.0 <= x <= 1.0:
        raise ValueError("Invalid Al composition")

    lines = ((1.173228, 0.9985), (1.332492, 0.999826))
    energies = (1.0, 1.25, 1.5)
    coef = {
        "Ga": (0.02506, 0.02371, 0.02260),
        "N": (0.02792, 0.02669, 0.02550),
        "Al": (0.02686, 0.02565, 0.02451),
        "Si": (0.02778, 0.02652, 0.02535),
    }
    mass = {"Ga": 69.723, "N": 14.007, "Al": 26.9815385, "Si": 28.085}
    mev_j = 1e6 * Q
    comp = {
        "Si": {"Si": 1.0},
        "GaN": {"Ga": 1.0, "N": 1.0},
        "AlGaN": {"Al": x, "Ga": 1.0 - x, "N": 1.0},
    }

    def mu_en(material, energy):
        lower = 0 if energy <= energies[1] else 1
        e0, e1 = energies[lower : lower + 2]
        frac = math.log(energy / e0) / math.log(e1 / e0)
        masses = {el: amt * mass[el] for el, amt in comp[material].items()}
        weighted = [
            m * coef[el][lower] * (coef[el][lower + 1] / coef[el][lower]) ** frac
            for el, m in masses.items()
        ]
        return math.fsum(weighted) / math.fsum(masses.values())

    weighted = {
        mat: [e * y * mu_en(mat, e) * mev_j * 1000.0 for e, y in lines]
        for mat in comp
    }
    equivalent = si_rate / math.fsum(weighted["Si"])
    rate_al = math.fsum(weighted["AlGaN"]) * equivalent
    rate_ga = math.fsum(weighted["GaN"]) * equivalent

    mats = rad["materials"]
    mats["AlGaN"]["dose_rate_Gy_s"] = rate_al
    mats["GaN"]["dose_rate_Gy_s"] = rate_ga
    return rate_al, rate_ga


def apply_radiation_kinetics(cfg):
    """Dose-rate-driven effective gamma TID trapping kinetics in GaN/AlGaN."""
    hp = cfg["hemt_physics"]
    rad = hp["tid_radiation"]
    if rad.get("_runtime_done", False):
        return None

    source_kind = rad.get("dose_source")
    if source_kind == "xray_10kev_flux":
        apply_xray_10kev_absorption(cfg)
    elif source_kind == "co60":
        apply_co60_absorption(cfg)

    duration = float(rad["duration_s"])
    if not math.isfinite(duration) or duration < 0:
        raise ValueError("Invalid radiation duration")

    def pair_source(material):
        p = rad["materials"][material]
        rate = float(p["dose_rate_Gy_s"])
        rho = float(p["density_kg_cm3"])
        w_pair = float(p["pair_energy_eV"])
        depth = float(p["active_depth_nm"]) * 1e-7
        vals = (rate, rho, w_pair, depth)
        if not all(math.isfinite(v) for v in vals) or rate < 0 or rho <= 0 or w_pair <= 0 or depth <= 0:
            raise ValueError(f"Invalid radiation material inputs: {material}")
        gen = rho * rate / (w_pair * Q)
        return rate * duration, gen, gen * depth

    def trapped(pair_rate, spec, capacity, exposure_time):
        eta = float(spec["capture_efficiency"])
        tau = float(spec["lifetime_s"])
        cap = float(capacity)
        vals = (eta, tau, cap, exposure_time)
        if (
            not all(math.isfinite(v) for v in vals)
            or not 0.0 <= eta <= 1.0
            or tau <= 0
            or cap < 0
            or exposure_time < 0
        ):
            raise ValueError("Invalid trapping kinetics")
        if cap == 0 or exposure_time == 0:
            return 0.0
        capture = eta * pair_rate
        lam = capture / cap + 1.0 / tau
        return capture * (-math.expm1(-lam * exposure_time)) / lam

    d_gan, g_gan, p_gan = pair_source("GaN")
    d_al, g_al, p_al = pair_source("AlGaN")

    holes = trapped(
        p_al,
        rad["barrier_holes"],
        rad["barrier_holes"]["capacity_cm2"],
        duration,
    )

    ac = hp.get("tid_acceptor_v1", {})
    if not ac.get("enabled", False):
        raise ValueError("Enable tid_acceptor_v1 when tid_radiation is enabled")

    n0 = float(ac["initial_sheet_cm2"])
    frac = float(rad["acceptor_neutralization"]["max_fraction"])
    if not math.isfinite(n0) or n0 < 0 or not math.isfinite(frac) or not 0.0 <= frac <= 1.0:
        raise ValueError("Invalid initial acceptors")

    bias = rad.get("irradiation_bias_srh_v1")
    if bias is None:
        neutral = trapped(p_gan, rad["acceptor_neutralization"], n0 * frac, duration)
    else:
        e_field = float(bias["E_GaN_V_cm"])
        n_conc = float(bias["n_GaN_cm3"])
        mu_h = float(bias["mu_h_cm2_Vs"])
        tau_h = float(bias["hole_lifetime_s"])
        vsat_h = float(bias["hole_vsat_cm_s"])
        cn = float(bias["electron_capture_cm3_s"])
        vals = (e_field, n_conc, mu_h, tau_h, vsat_h, cn)
        if not all(math.isfinite(v) for v in vals) or n_conc < 0 or mu_h <= 0 or tau_h <= 0 or vsat_h <= 0 or cn < 0:
            raise ValueError("Invalid irradiation bias kinetics")

        v0 = mu_h * e_field
        v = v0 / (1.0 + abs(v0) / vsat_h)
        dh = mu_h * 0.025852
        s = math.hypot(v, 2.0 * math.sqrt(dh / tau_h))
        kappa = (2.0 / tau_h) / (s - v) if v < 0 else (v + s) / (2.0 * dh)
        z = kappa * 5e-7
        p_col = -math.expm1(-z) / z if z > 1e-12 else 1.0

        susceptible = n0 * frac
        eta = float(rad["acceptor_neutralization"]["capture_efficiency"])
        lifetime = float(rad["acceptor_neutralization"]["lifetime_s"])
        if not 0.0 <= eta <= 1.0 or lifetime <= 0:
            raise ValueError("Invalid acceptor capture parameters")

        kh = eta * p_gan * p_col / susceptible if susceptible > 0 else 0.0
        ke = cn * n_conc + 1.0 / lifetime

        if bias.get("kinetics_model") == "stable_passivation_three_state_v1":
            ks = float(bias["stabilization_rate_s"])
            if not math.isfinite(ks) or ks <= 0:
                raise ValueError("Invalid passivation stabilization rate")
            rate_sum = kh + ke + ks
            disc = math.sqrt(max(0.0, rate_sum * rate_sum - 4.0 * kh * ks))
            fast = 0.5 * (rate_sum + disc)
            slow = 2.0 * kh * ks / (rate_sum + disc)
            gap = fast - slow
            if gap <= 0:
                raise ValueError("Degenerate passivation rates")

            def integrated_decay(rate, t):
                return t if rate == 0 else -math.expm1(-rate * t) / rate

            neutral = (
                susceptible
                * kh
                * ks
                / gap
                * (integrated_decay(slow, duration) - integrated_decay(fast, duration))
            )
            intermediate = (
                susceptible
                * kh
                / gap
                * (math.exp(-slow * duration) - math.exp(-fast * duration))
            )
            active_negative = susceptible - neutral - intermediate
            tol = max(1e-6, susceptible * 1e-8)
            if (
                not all(math.isfinite(v) for v in (neutral, intermediate, active_negative))
                or min(neutral, intermediate, active_negative) < -tol
                or neutral > susceptible + tol
            ):
                raise ValueError("Trap population conservation failed")
        else:
            total = kh + ke
            neutral = susceptible * kh / total * (-math.expm1(-total * duration)) if total > 0 else 0.0

    act = rad["acceptor_activation"]
    onset = float(act["onset_Gy_GaN"])
    rate_gan = float(rad["materials"]["GaN"]["dose_rate_Gy_s"])
    if not math.isfinite(onset) or onset < 0:
        raise ValueError("Invalid activation onset")
    active_time = max(0.0, duration - onset / rate_gan) if rate_gan > 0 else 0.0
    activated = trapped(p_gan, act, act["capacity_cm2"], active_time)

    hp.setdefault("tid_barrier_holes", {})["sheet_density_cm2"] = holes
    ac["radiation_override"] = True
    ac["radiation_neutralized_cm2"] = neutral
    ac["radiation_activated_cm2"] = activated
    ac["radiation_dose_Gy_GaN"] = d_gan
    rad["_runtime_done"] = True

    return {
        "dose_GaN_Gy": d_gan,
        "dose_AlGaN_Gy": d_al,
        "G_GaN_cm3_s": g_gan,
        "G_AlGaN_cm3_s": g_al,
        "barrier_holes_cm2": holes,
        "neutralized_cm2": neutral,
        "activated_cm2": activated,
    }


def apply_tid_dose(cfg):
    """Apply configured pure-gamma TID dose/kinetics model before solving."""
    hp = cfg.get("hemt_physics", {})
    if hp.get("tid_radiation", {}).get("enabled", False):
        return apply_radiation_kinetics(cfg)

    tid = hp.get("tid", {})
    if not isinstance(tid, dict) or not tid.get("enabled", False):
        return None
    if tid.get("model") != "barrier_holes_saturation_v1":
        raise ValueError("Unsupported TID dose model")

    dose = float(tid["dose_Mrad_SiO2"])
    nsat = float(tid["N_sat_cm2"])
    dc = float(tid["D_char_Mrad_SiO2"])
    if not all(math.isfinite(v) for v in (dose, nsat, dc)):
        raise ValueError("TID parameters must be finite")
    if dose < 0 or nsat < 0 or dc <= 0:
        raise ValueError("Invalid TID dose model parameters")

    sheet = nsat * (-math.expm1(-dose / dc))
    hp.setdefault("tid_barrier_holes", {})["sheet_density_cm2"] = sheet
    return {"dose_Mrad_SiO2": dose, "barrier_holes_cm2": sheet}


def install_electron_statistics(device, region, model="devsim"):
    """Install 3D Fermi-Dirac electron density and exact derivative."""
    if model == "bb":
        _node(device, region, "HEMT_Eta", "min((HEMT_Fn+Potential-EcOffset_eV)/Volt_thermal, 30.0)")
        _node(device, region, "HEMT_EtaSafe", "max(HEMT_Eta, -10)")
        _node(device, region, "HEMT_BB_g", "exp(-0.17*(HEMT_EtaSafe+1.0)^2)")
        _node(
            device,
            region,
            "HEMT_BB_nu",
            "HEMT_EtaSafe^4+50.0+33.6*HEMT_EtaSafe*(1.0-0.68*HEMT_BB_g)",
        )
        _node(device, region, "HEMT_BB_xi", "1.329340388179137*(HEMT_BB_nu^(-0.375))")
        _node(device, region, "HEMT_FermiVal", "1.0/(exp(-HEMT_EtaSafe)+HEMT_BB_xi)")
        _node(
            device,
            region,
            "HEMT_BB_dnu",
            "4.0*HEMT_EtaSafe^3+33.6*(1.0-0.68*HEMT_BB_g)"
            "+7.76832*HEMT_EtaSafe*(HEMT_EtaSafe+1.0)*HEMT_BB_g",
        )
        _node(device, region, "HEMT_BB_dxi", "-0.375*HEMT_BB_xi*HEMT_BB_dnu/HEMT_BB_nu")
        _node(
            device,
            region,
            "HEMT_dFermiVal",
            "HEMT_FermiVal*HEMT_FermiVal*(exp(-HEMT_EtaSafe)-HEMT_BB_dxi)",
        )
        _node(device, region, "Electrons", "N_c*HEMT_FermiVal*exp(HEMT_Eta-HEMT_EtaSafe)")
        _node(
            device,
            region,
            "HEMT_dndF",
            "N_c*ifelse(HEMT_Eta < -10, HEMT_FermiVal*exp(HEMT_Eta-HEMT_EtaSafe), "
            "HEMT_dFermiVal)/Volt_thermal",
        )
    elif model == "devsim":
        _node(device, region, "HEMT_Eta", "(HEMT_Fn+Potential-EcOffset_eV)/Volt_thermal")
        _node(device, region, "HEMT_EtaSafe", "max(HEMT_Eta, -10)")
        _node(device, region, "Electrons", "N_c*Fermi(HEMT_EtaSafe)*exp(HEMT_Eta-HEMT_EtaSafe)")
        _node(
            device,
            region,
            "HEMT_dndF",
            "N_c*ifelse(HEMT_Eta < -10, Fermi(HEMT_EtaSafe)*exp(HEMT_Eta-HEMT_EtaSafe), "
            "dFermidx(HEMT_EtaSafe))/Volt_thermal",
        )
    else:
        raise ValueError("fermi_model must be 'devsim' or 'bb'")

    _node(device, region, "Electrons:Potential", "HEMT_dndF")
    _node(device, region, "Electrons:HEMT_Fn", "HEMT_dndF")
    _devsim().edge_from_node_model(device=device, region=region, node_model="Electrons")
    _devsim().edge_from_node_model(device=device, region=region, node_model="HEMT_dndF")


def install_velocity_saturation(device, region, vsat, beta, discretization="sg"):
    """Install Caughey-Thomas field-dependent mobility and current discretization."""
    if float(vsat) <= 0 or float(beta) < 1:
        raise ValueError("Caughey-Thomas requires vsat > 0 and beta >= 1")
    if discretization not in ("arithmetic", "sg", "logmean", "gsg"):
        raise ValueError("discretization must be 'arithmetic', 'sg', 'logmean', or 'gsg'")
    if region == ALGAN and discretization == "logmean":
        discretization = "arithmetic"

    _devsim().set_parameter(device=device, region=region, name="HEMT_vsat", value=float(vsat))
    _devsim().set_parameter(device=device, region=region, name="HEMT_beta", value=float(beta))
    _devsim().set_parameter(device=device, region=region, name="HEMT_discretization", value=discretization)

    _edge(device, region, "HEMT_X", "(HEMT_mu_n^2*ElectricField^2/HEMT_vsat^2)^(HEMT_beta/2)")
    _edge(device, region, "HEMT_mu_eff", "HEMT_mu_n/(1+HEMT_X)^(1/HEMT_beta)")
    _edge(
        device,
        region,
        "HEMT_dmu_dE",
        "-HEMT_mu_n^3*ElectricField/HEMT_vsat^2"
        "*(1+HEMT_X)^(-1-1/HEMT_beta)"
        "*(HEMT_mu_n^2*ElectricField^2/HEMT_vsat^2)^(HEMT_beta/2-1)",
    )

    if discretization == "gsg":
        _node(device, region, "HEMT_U", "Potential/Volt_thermal+log(HEMT_FermiVal)-HEMT_EtaSafe")
        _node(
            device,
            region,
            "HEMT_dUdF",
            "ifelse(HEMT_Eta<-10,0.0,ifelse(HEMT_Eta<30,"
            "(HEMT_dFermiVal/HEMT_FermiVal-1.0)/Volt_thermal,0.0))",
        )
        _node(device, region, "HEMT_dUdP", "1.0/Volt_thermal+HEMT_dUdF")
        _devsim().edge_from_node_model(device=device, region=region, node_model="HEMT_U")
        _devsim().edge_from_node_model(device=device, region=region, node_model="HEMT_dUdF")
        _devsim().edge_from_node_model(device=device, region=region, node_model="HEMT_dUdP")
        _edge(device, region, "HEMT_u", "HEMT_U@n1-HEMT_U@n0")
        _edge(device, region, "HEMT_Bern1", "B(HEMT_u)")
        _edge(device, region, "HEMT_Bern0", "B(-HEMT_u)")
        _edge(device, region, "HEMT_flux", "Electrons@n1*HEMT_Bern1-Electrons@n0*HEMT_Bern0")
        _edge(device, region, "HEMT_dflux_du", "Electrons@n1*dBdx(HEMT_u)+Electrons@n0*dBdx(-HEMT_u)")
        _edge(
            device,
            region,
            "ElectronCurrent",
            "ElectronCharge*HEMT_mu_eff*EdgeInverseLength*Volt_thermal*HEMT_flux",
        )
        _edge(
            device,
            region,
            "ElectronCurrent:HEMT_Fn@n0",
            "ElectronCharge*HEMT_mu_eff*EdgeInverseLength*Volt_thermal*"
            "((-HEMT_Bern0)*HEMT_dndF@n0-HEMT_dflux_du*HEMT_dUdF@n0)",
        )
        _edge(
            device,
            region,
            "ElectronCurrent:HEMT_Fn@n1",
            "ElectronCharge*HEMT_mu_eff*EdgeInverseLength*Volt_thermal*"
            "(HEMT_Bern1*HEMT_dndF@n1+HEMT_dflux_du*HEMT_dUdF@n1)",
        )
        _edge(
            device,
            region,
            "ElectronCurrent:Potential@n0",
            "ElectronCharge*(HEMT_mu_eff*EdgeInverseLength*Volt_thermal*"
            "((-HEMT_Bern0)*HEMT_dndF@n0-HEMT_dflux_du*HEMT_dUdP@n0)"
            "+HEMT_dmu_dE*EdgeInverseLength^2*Volt_thermal*HEMT_flux)",
        )
        _edge(
            device,
            region,
            "ElectronCurrent:Potential@n1",
            "ElectronCharge*(HEMT_mu_eff*EdgeInverseLength*Volt_thermal*"
            "(HEMT_Bern1*HEMT_dndF@n1+HEMT_dflux_du*HEMT_dUdP@n1)"
            "-HEMT_dmu_dE*EdgeInverseLength^2*Volt_thermal*HEMT_flux)",
        )
    elif discretization == "sg":
        _edge(device, region, "HEMT_vdiff", "(HEMT_Fn@n0-HEMT_Fn@n1)/Volt_thermal")
        _edge(device, region, "HEMT_Bern1", "B(HEMT_vdiff)")
        _edge(device, region, "HEMT_Bern0", "HEMT_Bern1+HEMT_vdiff")
        _edge(device, region, "HEMT_dBdx", "dBdx(HEMT_vdiff)")
        _edge(device, region, "HEMT_flux", "Electrons@n1*HEMT_Bern1-Electrons@n0*HEMT_Bern0")
        _edge(device, region, "HEMT_fluxF", "Electrons@n0*(HEMT_dBdx+1)-Electrons@n1*HEMT_dBdx")
        _edge(
            device,
            region,
            "ElectronCurrent",
            "ElectronCharge*HEMT_mu_eff*EdgeInverseLength*Volt_thermal*HEMT_flux",
        )
        _edge(
            device,
            region,
            "ElectronCurrent:HEMT_Fn@n0",
            "ElectronCharge*(HEMT_mu_eff*EdgeInverseLength*Volt_thermal"
            "*(-HEMT_Bern0)*HEMT_dndF@n0-HEMT_mu_eff*EdgeInverseLength*HEMT_fluxF)",
        )
        _edge(
            device,
            region,
            "ElectronCurrent:HEMT_Fn@n1",
            "ElectronCharge*(HEMT_mu_eff*EdgeInverseLength*Volt_thermal"
            "*HEMT_Bern1*HEMT_dndF@n1+HEMT_mu_eff*EdgeInverseLength*HEMT_fluxF)",
        )
        _edge(
            device,
            region,
            "ElectronCurrent:Potential@n0",
            "ElectronCharge*(HEMT_mu_eff*EdgeInverseLength*Volt_thermal"
            "*(-HEMT_Bern0)*HEMT_dndF@n0"
            "+HEMT_dmu_dE*EdgeInverseLength^2*Volt_thermal*HEMT_flux)",
        )
        _edge(
            device,
            region,
            "ElectronCurrent:Potential@n1",
            "ElectronCharge*(HEMT_mu_eff*EdgeInverseLength*Volt_thermal"
            "*HEMT_Bern1*HEMT_dndF@n1"
            "-HEMT_dmu_dE*EdgeInverseLength^2*Volt_thermal*HEMT_flux)",
        )
    elif discretization == "logmean":
        _devsim().set_parameter(device=device, region=region, name="HEMT_nFloor", value=0.0)
        _edge(device, region, "HEMT_logr", "log(max(Electrons@n1,1e-30)/max(Electrons@n0,1e-30))")
        _edge(
            device,
            region,
            "HEMT_nAvg",
            "ifelse(abs(HEMT_logr) < 1e-6, 0.5*(Electrons@n0+Electrons@n1), "
            "(Electrons@n1-Electrons@n0)/(HEMT_logr+1e-30))+HEMT_nFloor",
        )
        _edge(
            device,
            region,
            "HEMT_dLdn0",
            "ifelse(abs(HEMT_logr) < 1e-6, 0.5, "
            "((Electrons@n1-Electrons@n0)/max(Electrons@n0,1e-30)-HEMT_logr)"
            "/(HEMT_logr^2+1e-60))",
        )
        _edge(
            device,
            region,
            "HEMT_dLdn1",
            "ifelse(abs(HEMT_logr) < 1e-6, 0.5, "
            "(HEMT_logr-(Electrons@n1-Electrons@n0)/max(Electrons@n1,1e-30))"
            "/(HEMT_logr^2+1e-60))",
        )
        _edge(
            device,
            region,
            "ElectronCurrent",
            "ElectronCharge*HEMT_mu_eff*HEMT_nAvg*(HEMT_Fn@n1-HEMT_Fn@n0)*EdgeInverseLength",
        )
        _edge(
            device,
            region,
            "ElectronCurrent:HEMT_Fn@n0",
            "ElectronCharge*HEMT_mu_eff*(HEMT_dLdn0*HEMT_dndF@n0*"
            "(HEMT_Fn@n1-HEMT_Fn@n0)*EdgeInverseLength-HEMT_nAvg*EdgeInverseLength)",
        )
        _edge(
            device,
            region,
            "ElectronCurrent:HEMT_Fn@n1",
            "ElectronCharge*HEMT_mu_eff*(HEMT_dLdn1*HEMT_dndF@n1*"
            "(HEMT_Fn@n1-HEMT_Fn@n0)*EdgeInverseLength+HEMT_nAvg*EdgeInverseLength)",
        )
        _edge(
            device,
            region,
            "ElectronCurrent:Potential@n0",
            "ElectronCharge*(HEMT_mu_eff*HEMT_dLdn0*HEMT_dndF@n0*"
            "(HEMT_Fn@n1-HEMT_Fn@n0)*EdgeInverseLength+"
            "HEMT_dmu_dE*EdgeInverseLength*HEMT_nAvg*(HEMT_Fn@n1-HEMT_Fn@n0)*EdgeInverseLength)",
        )
        _edge(
            device,
            region,
            "ElectronCurrent:Potential@n1",
            "ElectronCharge*(HEMT_mu_eff*HEMT_dLdn1*HEMT_dndF@n1*"
            "(HEMT_Fn@n1-HEMT_Fn@n0)*EdgeInverseLength-"
            "HEMT_dmu_dE*EdgeInverseLength*HEMT_nAvg*(HEMT_Fn@n1-HEMT_Fn@n0)*EdgeInverseLength)",
        )
    else:
        _devsim().set_parameter(device=device, region=region, name="HEMT_nFloor", value=0.0)
        _edge(device, region, "HEMT_nAvg", "0.5*(Electrons@n0+Electrons@n1)+HEMT_nFloor")
        _edge(
            device,
            region,
            "ElectronCurrent",
            "ElectronCharge*HEMT_mu_eff*HEMT_nAvg*(HEMT_Fn@n1-HEMT_Fn@n0)*EdgeInverseLength",
        )
        _edge(
            device,
            region,
            "ElectronCurrent:HEMT_Fn@n0",
            "ElectronCharge*HEMT_mu_eff*(0.5*HEMT_dndF@n0*"
            "(HEMT_Fn@n1-HEMT_Fn@n0)*EdgeInverseLength-HEMT_nAvg*EdgeInverseLength)",
        )
        _edge(
            device,
            region,
            "ElectronCurrent:HEMT_Fn@n1",
            "ElectronCharge*HEMT_mu_eff*(0.5*HEMT_dndF@n1*"
            "(HEMT_Fn@n1-HEMT_Fn@n0)*EdgeInverseLength+HEMT_nAvg*EdgeInverseLength)",
        )
        _edge(
            device,
            region,
            "ElectronCurrent:Potential@n0",
            "ElectronCharge*(HEMT_mu_eff*0.5*HEMT_dndF@n0*"
            "(HEMT_Fn@n1-HEMT_Fn@n0)*EdgeInverseLength+"
            "HEMT_dmu_dE*EdgeInverseLength*HEMT_nAvg*(HEMT_Fn@n1-HEMT_Fn@n0)*EdgeInverseLength)",
        )
        _edge(
            device,
            region,
            "ElectronCurrent:Potential@n1",
            "ElectronCharge*(HEMT_mu_eff*0.5*HEMT_dndF@n1*"
            "(HEMT_Fn@n1-HEMT_Fn@n0)*EdgeInverseLength-"
            "HEMT_dmu_dE*EdgeInverseLength*HEMT_nAvg*(HEMT_Fn@n1-HEMT_Fn@n0)*EdgeInverseLength)",
        )


def install_gamma_traps(device, region, material, ef, cfg, interface_y_cm):
    """Install optional pure-gamma radiation traps, ohmic contact profile, and
    minority-hole baseline. Returns the final Poisson charge node-model name."""
    hp = cfg.get("hemt_physics", {})
    mesh = cfg["mesh"]["2D_mesh"]
    regions_map = {r["region"]: r for r in mesh["region"]}
    contacts_map = {c["name"]: c for c in mesh["contact"]}

    # 1) Gate-localized donor-like interface traps (GaN side).
    tid_if = hp.get("tid_interface", {})
    tid_if_sheet = float(tid_if.get("sheet_density_cm2", 0.0))
    if material == "GaN" and tid_if_sheet > 0.0:
        depth = float(tid_if.get("level_below_Ec_eV", 0.8))
        width_nm = float(tid_if.get("smear_width_nm", 5.0))
        g = float(tid_if.get("degeneracy", 2.0))
        if not (0.0 <= tid_if_sheet <= 1e13 and 0.0 < depth < 3.4 and width_nm >= 1.0 and g > 0.0):
            raise ValueError("Invalid interface-trap sheet/depth/width/degeneracy")
        gate = contacts_map.get("gate")
        if gate is None or float(gate["xh"]) <= float(gate["xl"]):
            raise ValueError("Expected gate contact with a nonzero x-span")
        for name, value in (
            ("HEMT_TID_Nsheet", tid_if_sheet),
            ("HEMT_TID_Depth", depth),
            ("HEMT_TID_Width", width_nm * 1e-7),
            ("HEMT_TID_g", g),
            ("HEMT_TID_GateLeft", float(gate["xl"])),
            ("HEMT_TID_GateRight", float(gate["xh"])),
            ("HEMT_TID_Scale", 0.0),
            ("HEMT_TID_KernelNormFactor", 1.0),
        ):
            _devsim().set_parameter(device=device, region=region, name=name, value=value)
        _node(device, region, "HEMT_TID_Eta", "(HEMT_Fn+Potential-EcOffset_eV+HEMT_TID_Depth)/Volt_thermal")
        _node(device, region, "HEMT_TID_Ionized", "1/(1+exp(max(-60,min(60,HEMT_TID_Eta)))/HEMT_TID_g)")
        _node(
            device,
            region,
            "HEMT_TID_GateMask",
            "ifelse(x>=HEMT_TID_GateLeft,ifelse(x<=HEMT_TID_GateRight,1,0),0)",
        )
        _node(
            device,
            region,
            "HEMT_TID_Kernel",
            "HEMT_TID_KernelNormFactor*HEMT_TID_GateMask*0.7978845608028654/HEMT_TID_Width*"
            "exp(-0.5*((y-HEMT_InterfaceY)/HEMT_TID_Width)^2)",
        )
        _node(
            device,
            region,
            "HEMT_TID_Charge",
            "ElectronCharge*HEMT_TID_Nsheet*HEMT_TID_Scale*HEMT_TID_Kernel*HEMT_TID_Ionized",
        )
        _node(
            device,
            region,
            "HEMT_TID_dRho_dV",
            "ifelse(HEMT_TID_Eta>60,0,ifelse(HEMT_TID_Eta<-60,0,"
            "-HEMT_TID_Charge*(1-HEMT_TID_Ionized)/Volt_thermal))",
        )
    else:
        _node(device, region, "HEMT_TID_Charge", "0")
        _node(device, region, "HEMT_TID_dRho_dV", "0")

    # 2) Near-interface GaN acceptors (HT2) with dose/radiation neutralization & activation.
    ac = hp.get("tid_acceptor_v1", {})
    if region == GAN and ac.get("enabled", False):
        gate = contacts_map["gate"]
        lx_max = float(regions_map[GAN]["xh"])
        if ac.get("radiation_override", False):
            dose_mrad = float(ac["radiation_dose_Gy_GaN"]) / 1e4
            n0 = float(ac["initial_sheet_cm2"])
            neutral = float(ac["radiation_neutralized_cm2"])
            activated = float(ac["radiation_activated_cm2"])
        else:
            dc = hp.get("tid", {})
            dose_mrad = float(dc.get("dose_Mrad_SiO2", 0.0))
            n0 = float(ac["initial_sheet_cm2"])
            frac = float(ac.get("neutralized_max_fraction", 0.0))
            dn = float(ac.get("neutralization_Dc_Mrad_SiO2", 1.0))
            nnew = float(ac.get("new_acceptor_sat_sheet_cm2", 0.0))
            onset = float(ac.get("activation_onset_Mrad_SiO2", 0.0))
            da = float(ac.get("activation_Dc_Mrad_SiO2", 1.0))
            if (
                not all(math.isfinite(v) for v in (dose_mrad, n0, frac, dn, nnew, onset, da))
                or dose_mrad < 0
                or n0 < 0
                or not 0.0 <= frac <= 1.0
                or dn <= 0
                or nnew < 0
                or onset < 0
                or da <= 0
            ):
                raise ValueError("Invalid TID HT2 dose parameters")
            neutral = n0 * frac * (-math.expm1(-dose_mrad / dn))
            activated = nnew * (-math.expm1(-max(0.0, dose_mrad - onset) / da))

        level = float(ac["level_below_Ec_eV"])
        g = float(ac.get("degeneracy", 2.0))
        width = float(ac.get("width_nm", 5.0)) * 1e-7
        xl = float(ac.get("gate_x_left_um", float(gate["xl"]) * 1e4)) * 1e-4
        xr = float(ac.get("gate_x_right_um", float(gate["xh"]) * 1e4)) * 1e-4
        if (
            not all(math.isfinite(v) for v in (n0, neutral, activated, level, g, width, xl, xr))
            or not 0.0 < level < 3.42
            or g <= 0
            or width <= 0
            or not 0.0 <= xl < xr <= lx_max * (1.0 + 1e-9)
        ):
            raise ValueError("Invalid TID HT2 geometry/trap parameters")

        n_orig_eff = max(0.0, n0 - neutral)
        n_eff = n_orig_eff + activated
        for name, value in (
            ("HT2_Nsheet", n_eff),
            ("HT2_Noriginal_effective", n_orig_eff),
            ("HT2_Nactivated", activated),
            ("HT2_DeltaE", level),
            ("HT2_G", g),
            ("HT2_TrapScale", 0.0),
            ("HT2_KernelNorm", 1.0),
        ):
            _devsim().set_parameter(device=device, region=region, name=name, value=value)

        _node(device, region, "HT2_Argument", "-HEMT_Eta-HT2_DeltaE/Volt_thermal")
        _node(device, region, "HT2_Occ", "1/(1+HT2_G*exp(max(-80,min(80,HT2_Argument))))")
        _node(
            device,
            region,
            "HT2_dOcc",
            "ifelse(HT2_Argument>-80,ifelse(HT2_Argument<80,HT2_Occ*(1-HT2_Occ)/Volt_thermal,0),0)",
        )
        _node(
            device,
            region,
            "HT2_KernelRaw",
            f"ifelse(x>={xl:.16g},ifelse(x<={xr:.16g},1,0),0)*"
            f"0.7978845608028654/{width:.16g}*"
            f"exp(-0.5*((y-{interface_y_cm:.16g})/{width:.16g})^2)",
        )
        weights = _devsim().get_node_model_values(device=device, region=region, name="NodeVolume")
        kernel = _devsim().get_node_model_values(device=device, region=region, name="HT2_KernelRaw")
        integral = sum(float(w) * float(k) for w, k in zip(weights, kernel))
        if not math.isfinite(integral) or integral <= 0:
            raise ValueError("Invalid HT2 kernel integral")
        _devsim().set_parameter(device=device, region=region, name="HT2_KernelNorm", value=(xr - xl) / integral)

        _node(
            device,
            region,
            "HT2_TrapCharged",
            "(HT2_Noriginal_effective+HT2_Nactivated)*HT2_KernelNorm*HT2_KernelRaw*HT2_TrapScale*HT2_Occ",
        )
        _node(
            device,
            region,
            "HT2_TrapChargeDerivative",
            "(HT2_Noriginal_effective+HT2_Nactivated)*HT2_KernelNorm*HT2_KernelRaw*HT2_TrapScale*HT2_dOcc",
        )
    else:
        _node(device, region, "HT2_TrapCharged", "0")
        _node(device, region, "HT2_TrapChargeDerivative", "0")

    # 3) GaN buffer deep acceptor traps (HT1).
    bp = hp.get("buffer_acceptor_trap_v1", {})
    if region == GAN and bp.get("enabled", False):
        nt = float(bp["density_cm3"])
        delta = float(bp["depth_below_Ec_eV"])
        degeneracy = float(bp.get("degeneracy", 2.0))
        start_cm = float(bp["start_depth_nm"]) * 1e-7
        gan_yh = float(regions_map[GAN]["yh"])
        if not (
            math.isfinite(nt)
            and 0.0 < nt <= 1e18
            and math.isfinite(delta)
            and 0.0 < delta < 3.42
            and math.isfinite(degeneracy)
            and degeneracy > 0.0
            and interface_y_cm < start_cm < gan_yh
        ):
            raise ValueError("Invalid buffer acceptor trap parameters")

        _devsim().set_parameter(device=device, region=region, name="HT1_TrapDeltaE", value=delta)
        _devsim().set_parameter(device=device, region=region, name="HT1_TrapG", value=degeneracy)
        _devsim().set_parameter(device=device, region=region, name="HT1_TrapScale", value=0.0)

        _node(device, region, "HT1_TrapDensity", f"ifelse(y >= {start_cm:.16g}, {nt:.16e}, 0.0)")
        _node(device, region, "HT1_TrapArgument", "-HEMT_Eta-HT1_TrapDeltaE/Volt_thermal")
        _node(device, region, "HT1_TrapArgumentClip", "max(-80,min(80,HT1_TrapArgument))")
        _node(device, region, "HT1_TrapOccupancy", "1/(1+HT1_TrapG*exp(HT1_TrapArgumentClip))")
        _node(
            device,
            region,
            "HT1_TrapOccDerivative",
            "ifelse(HT1_TrapArgument > -80,ifelse(HT1_TrapArgument < 80,"
            "HT1_TrapOccupancy*(1-HT1_TrapOccupancy)/Volt_thermal,0),0)",
        )
        _node(device, region, "HT1_TrapCharged", "HT1_TrapScale*HT1_TrapDensity*HT1_TrapOccupancy")
        _node(device, region, "HT1_TrapChargeDerivative", "HT1_TrapScale*HT1_TrapDensity*HT1_TrapOccDerivative")
    else:
        _node(device, region, "HT1_TrapCharged", "0")
        _node(device, region, "HT1_TrapChargeDerivative", "0")

    # 4) Optional self-consistent n+ ohmic contact donor profile.
    ohmic_cfg = hp.get("ohmic_contact_v2", {})
    if material == "GaN" and ohmic_cfg.get("enabled", False):
        lc_cm = float(ohmic_cfg.get("lateral_width_um", 0.12)) * 1e-4
        yc_cm = float(ohmic_cfg.get("contact_yh_nm", 120.0)) * 1e-7
        wy_cm = float(ohmic_cfg.get("vertical_tail_nm", 20.0)) * 1e-7
        lx_cm = max(float(c["xh"]) for c in mesh["contact"])
        _node(
            device,
            region,
            "HEMT_OhmicEta",
            "min((HEMT_Ef_initial+HEMT_OhmicPhi*HEMT_OhmicScale)/Volt_thermal, 30.0)",
        )
        _node(device, region, "HEMT_OhmicEtaSafe", "max(HEMT_OhmicEta, -10)")
        _node(device, region, "HEMT_OhmicBB_g", "exp(-0.17*(HEMT_OhmicEtaSafe+1.0)^2)")
        _node(
            device,
            region,
            "HEMT_OhmicBB_nu",
            "HEMT_OhmicEtaSafe^4+50.0+33.6*HEMT_OhmicEtaSafe*(1.0-0.68*HEMT_OhmicBB_g)",
        )
        _node(
            device,
            region,
            "HEMT_OhmicFermi",
            "1.0/(exp(-HEMT_OhmicEtaSafe)+1.329340388179137*(HEMT_OhmicBB_nu^(-0.375)))",
        )
        _node(
            device,
            region,
            "HEMT_OhmicNeq",
            "max(0.0, N_c*HEMT_OhmicFermi*exp(HEMT_OhmicEta-HEMT_OhmicEtaSafe)-NetDoping)",
        )
        _node(
            device,
            region,
            "HEMT_OhmicDonor",
            f"HEMT_OhmicNeq*(exp(-min(50.0,(x/{lc_cm:.16g})^2))+exp(-min(50.0,((x-{lx_cm:.16g})/{lc_cm:.16g})^2)))*"
            f"ifelse(y<={yc_cm:.16g}, 1.0, exp(-min(50.0,((y-{yc_cm:.16g})/{wy_cm:.16g})^2)))",
        )
    else:
        _node(device, region, "HEMT_OhmicDonor", "0")

    has_trap_terms = any(
        (
            tid_if_sheet > 0.0 and material == "GaN",
            region == GAN and ac.get("enabled", False),
            region == GAN and bp.get("enabled", False),
            material == "GaN" and ohmic_cfg.get("enabled", False),
        )
    )
    if has_trap_terms:
        _node(
            device,
            region,
            "PotentialNodeCharge",
            "ElectronCharge*(Electrons-NetDoping-HEMT_OhmicDonor+HT1_TrapCharged+HT2_TrapCharged)"
            "-PolarizationVolume-HEMT_TID_Charge",
        )
        _node(
            device,
            region,
            "PotentialNodeCharge:Potential",
            "ElectronCharge*(HEMT_dndF+HT1_TrapChargeDerivative+HT2_TrapChargeDerivative)-HEMT_TID_dRho_dV",
        )
        _node(
            device,
            region,
            "PotentialNodeCharge:HEMT_Fn",
            "ElectronCharge*(HEMT_dndF+HT1_TrapChargeDerivative+HT2_TrapChargeDerivative)-HEMT_TID_dRho_dV",
        )
    else:
        _node(
            device,
            region,
            "PotentialNodeCharge",
            "ElectronCharge*(Electrons-NetDoping)-PolarizationVolume",
        )
        _node(device, region, "PotentialNodeCharge:Potential", "ElectronCharge*HEMT_dndF")
        _node(device, region, "PotentialNodeCharge:HEMT_Fn", "ElectronCharge*HEMT_dndF")

    poisson_charge_model = "PotentialNodeCharge"

    # 5) AlGaN gate-localized positive trapped barrier holes (TID_BARRIER_HOLES_V1).
    tid_holes = hp.get("tid_barrier_holes", {})
    tid_sheet = float(tid_holes.get("sheet_density_cm2", 0.0))
    if tid_sheet < 0:
        raise ValueError("TID barrier sheet density must be nonnegative")
    if region == ALGAN and tid_sheet > 0.0:
        barrier = regions_map[ALGAN]
        gate = contacts_map["gate"]
        y0, y1 = float(barrier["yl"]), float(barrier["yh"])
        x0, x1 = float(gate["xl"]), float(gate["xh"])
        if y1 <= y0 or x1 <= x0:
            raise ValueError("Invalid barrier or gate geometry")
        mask = f"ifelse(x > {x0:.16g}, ifelse(x < {x1:.16g}, 1.0, 0.0), 0.0)"
        _node(device, region, "TID_BarrierHoleRaw", f"ElectronCharge*{tid_sheet / (y1 - y0):.16e}*{mask}")

        vol = _devsim().get_node_model_values(device=device, region=region, name="NodeVolume")
        charge = _devsim().get_node_model_values(device=device, region=region, name="TID_BarrierHoleRaw")
        actual = sum(float(v) * float(c) for v, c in zip(vol, charge))
        expected = Q * tid_sheet * (x1 - x0)
        if actual <= 0 or not (0.5 < actual / expected < 1.5):
            raise ValueError("Invalid TID barrier discrete charge integral")
        _devsim().set_parameter(device=device, region=region, name="TID_BarrierNorm", value=expected / actual)
        _node(device, region, "TID_BarrierHoleCharge", "TID_BarrierNorm*TID_BarrierHoleRaw")
        _node(device, region, "PotentialNodeCharge_TID", "PotentialNodeCharge-TID_BarrierHoleCharge")
        _node(device, region, "PotentialNodeCharge_TID:Potential", "PotentialNodeCharge:Potential")
        _node(device, region, "PotentialNodeCharge_TID:HEMT_Fn", "PotentialNodeCharge:HEMT_Fn")
        poisson_charge_model = "PotentialNodeCharge_TID"

    # 6) Optional minority-hole equilibrium / independent-Fp baseline.
    hb = hp.get("hole_equilibrium_baseline_v1", {})
    if hb.get("enabled", False):
        independent = bool(hb.get("independent_fp", False))
        hfp = "HEMT_Fp" if independent else "HEMT_Fn"
        if independent:
            _model_create().CreateSolution(device, region, "HEMT_Fp")
            _node(device, region, "HTB_FpInitial", f"{float(ef):.16g}")
            _devsim().set_node_values(device=device, region=region, name="HEMT_Fp", init_from="HTB_FpInitial")
        x = float(hp["al_mole_fraction"])
        eg = 3.42 if material == "GaN" else ((1.0 - x) * 3.42 + x * 6.20 - 0.69 * x * (1.0 - x))
        nv = 4.6e19 if material == "GaN" else ((1.0 - x) * 4.6e19 + x * 4.8e20)
        _devsim().set_parameter(device=device, region=region, name="HTB_Eg_eV", value=eg)
        _devsim().set_parameter(device=device, region=region, name="HTB_Nv", value=nv)
        _node(
            device,
            region,
            "HTB_HolesEq",
            f"HTB_Nv*exp((EcOffset_eV-Potential-HTB_Eg_eV-{hfp})/Volt_thermal)",
        )
        previous = poisson_charge_model
        newcharge = "HTB_PotentialCharge"
        _node(device, region, newcharge, previous + "-ElectronCharge*HTB_HolesEq")
        for var in ("Potential", "HEMT_Fn"):
            rhs = previous + ":" + var
            if not independent or var == "Potential":
                rhs += "+ElectronCharge*HTB_HolesEq/Volt_thermal"
            _node(device, region, newcharge + ":" + var, rhs)
        if independent:
            _node(device, region, newcharge + ":HEMT_Fp", "ElectronCharge*HTB_HolesEq/Volt_thermal")
            hc = hp.get("hole_transport_v1", {})
            key = "mu_p_gan_cm2_Vs" if material == "GaN" else "mu_p_algan_cm2_Vs"
            mup = float(hc[key])
            if not math.isfinite(mup) or mup <= 0:
                raise ValueError("Invalid hole mobility")
            _devsim().set_parameter(device=device, region=region, name="HTB_mu_p", value=mup)
            pref = 4.6e19 * math.exp((-3.42 - float(ef)) / (KB * 300.0 / Q))
            _devsim().set_parameter(device=device, region=region, name="HTB_PRef", value=pref)
            _devsim().edge_from_node_model(device=device, region=region, node_model="HTB_HolesEq")
            grad = "(HEMT_Fp@n1-HEMT_Fp@n0)*EdgeInverseLength"
            avg = "0.5*(HTB_HolesEq@n0+HTB_HolesEq@n1)"
            _edge(device, region, "HTB_HoleFluxScaled", f"HTB_mu_p/HTB_PRef*{avg}*{grad}")
            for variable in ("Potential", "HEMT_Fp"):
                for side in ("n0", "n1"):
                    d_avg = f"-0.5*HTB_HolesEq@{side}/Volt_thermal"
                    d_grad = (
                        ("-EdgeInverseLength" if side == "n0" else "+EdgeInverseLength")
                        if variable == "HEMT_Fp"
                        else None
                    )
                    expr = f"HTB_mu_p/HTB_PRef*({d_avg}*{grad}"
                    if d_grad is not None:
                        expr += f"+{avg}*({d_grad})"
                    expr += ")"
                    _edge(device, region, f"HTB_HoleFluxScaled:{variable}@{side}", expr)
            _node(device, region, "HTB_HoleGeneration", "0")
            _devsim().equation(
                device=device,
                region=region,
                name="HTB_HoleEquation",
                variable_name="HEMT_Fp",
                node_model="HTB_HoleGeneration",
                edge_model="HTB_HoleFluxScaled",
                variable_update="default",
            )
        poisson_charge_model = newcharge

    return poisson_charge_model


def normalize_tid_interface_kernel(device, cfg):
    """Normalize the discrete FVM integral of the interface-trap kernel to 1."""
    tid_if = cfg.get("hemt_physics", {}).get("tid_interface", {})
    if float(tid_if.get("sheet_density_cm2", 0.0)) <= 0.0:
        return None
    vol = np.asarray(_devsim().get_node_model_values(device=device, region=GAN, name="NodeVolume"), dtype=float)
    kernel_raw = np.asarray(_devsim().get_node_model_values(device=device, region=GAN, name="HEMT_TID_Kernel"), dtype=float)
    left = float(_devsim().get_parameter(device=device, region=GAN, name="HEMT_TID_GateLeft"))
    right = float(_devsim().get_parameter(device=device, region=GAN, name="HEMT_TID_GateRight"))
    length = right - left
    if length <= 0 or len(vol) != len(kernel_raw) or len(vol) == 0:
        raise RuntimeError("TID interface kernel normalization: invalid mesh data")
    norm_before = float(np.sum(vol * kernel_raw) / length)
    if not math.isfinite(norm_before) or norm_before <= 0:
        raise RuntimeError("TID interface kernel normalization: invalid integral")
    _devsim().set_parameter(device=device, region=GAN, name="HEMT_TID_KernelNormFactor", value=1.0 / norm_before)
    kernel_fixed = np.asarray(_devsim().get_node_model_values(device=device, region=GAN, name="HEMT_TID_Kernel"), dtype=float)
    norm_after = float(np.sum(vol * kernel_fixed) / length)
    if not math.isfinite(norm_after) or abs(norm_after - 1.0) > 1e-8:
        raise RuntimeError(f"TID interface kernel normalization failed: {norm_after}")
    return norm_after


def ramp_gamma_traps(device, cfg, solve_fn):
    """Gradually ramp enabled pure-gamma interface and buffer traps into Poisson."""
    hp = cfg.get("hemt_physics", {})

    ac = hp.get("tid_acceptor_v1", {})
    if ac.get("enabled", False):
        steps = max(1, int(ac.get("ramp_steps", 10)))
        for j in range(1, steps + 1):
            _devsim().set_parameter(device=device, region=GAN, name="HT2_TrapScale", value=j / steps)
            solve_fn(f"HT2 near-interface acceptor ramp {j}/{steps}")

    tid_if = hp.get("tid_interface", {})
    if float(tid_if.get("sheet_density_cm2", 0.0)) > 0.0:
        steps = max(1, int(tid_if.get("ramp_steps", 20)))
        for j in range(1, steps + 1):
            _devsim().set_parameter(device=device, region=GAN, name="HEMT_TID_Scale", value=j / steps)
            solve_fn(f"TID donor interface trap ramp {j}/{steps}")

    bp = hp.get("buffer_acceptor_trap_v1", {})
    if bp.get("enabled", False):
        steps = int(bp.get("ramp_steps", 40))
        if not 1 <= steps <= 200:
            raise ValueError("Invalid buffer trap ramp_steps")
        for j in range(1, steps + 1):
            _devsim().set_parameter(device=device, region=GAN, name="HT1_TrapScale", value=j / steps)
            solve_fn(f"buffer acceptor trap ramp {j}/{steps}")


def _inclusive_range(start, stop, step):
    start, stop, step = float(start), float(stop), abs(float(step))
    if step <= 0 or stop < start:
        raise ValueError("Invalid sweep range/step")
    count = int(math.floor((stop - start) / step + 1e-10))
    values = [round(start + i * step, 10) for i in range(count + 1)]
    if not values or abs(values[-1] - stop) > 1e-8:
        values.append(stop)
    return values


def run_idvd_sweep(
    device,
    cfg,
    ef,
    gate_base,
    sequence,
    area_factor,
    folder,
    solve_fn,
    set_param_fn,
    contact_current_fn,
    current_balance_fn,
):
    """Run an optional adaptive DC Id-Vd output-characteristic sweep."""
    idvd_cfg = cfg.get("idvd_sweep", {})
    if not idvd_cfg.get("enabled", False):
        return []

    allow_high = bool(cfg.get("allow_high_vds", False)) or bool(idvd_cfg.get("allow_high_vds", False))
    idvd_gates = [float(v) for v in idvd_cfg.get("gate_voltages_V", [-2.0, 0.0])]
    idvd_max = float(idvd_cfg.get("drain_stop_V", 0.2))
    idvd_step = float(idvd_cfg.get("drain_step_V", 0.05))
    gate_step = float(idvd_cfg.get("gate_ramp_step_V", 0.25))
    vds_lim = 20.0 if allow_high else 0.5
    if not idvd_gates or not (0.0 < idvd_max <= vds_lim) or idvd_step <= 0 or gate_step <= 0:
        raise ValueError(f"Id-Vd requires 0 < drain_stop_V <= {vds_lim} V and positive steps")
    if any(v < min(sequence) - 1e-9 or v > max(sequence) + 1e-9 for v in idvd_gates):
        raise ValueError("Id-Vd gate voltages must lie within the gate sweep range")

    idvd_solve_cfg = {
        "solver": {
            "absolute_error": float(idvd_cfg.get("absolute_error", 1e-12)),
            "relative_error": float(idvd_cfg.get("relative_error", 1e-7)),
            "maximum_iterations": int(idvd_cfg.get("maximum_iterations", 80)),
        }
    }

    def set_vds(v):
        set_param_fn(device, "HT1_drain_PotentialBias", v)
        set_param_fn(device, "HT1_drain_FnBias", ef - v)

    def ramp_vds(old, target, max_step=None):
        cur = float(old)
        st = save_dd_state(device)
        dv_cap = float(max_step if max_step is not None else idvd_step)
        dv = min(abs(target - cur), max(dv_cap, 1e-3))
        while abs(target - cur) > 1e-12:
            sgn = 1.0 if target > cur else -1.0
            nxt = cur + sgn * min(dv, abs(target - cur))
            set_vds(nxt)
            try:
                solve_fn(device, idvd_solve_cfg, f"Id-Vd drain continuation Vds={nxt:.6g} V")
                cur = nxt
                st = save_dd_state(device)
                dv = min(dv_cap, dv * 1.5)
            except RuntimeError:
                restore_dd_state(device, st)
                set_vds(cur)
                dv *= 0.5
                if dv < 2e-3:
                    return cur, False
        return cur, True

    def ramp_gate(old, target):
        cur = float(old)
        st = save_dd_state(device)
        dvg = min(abs(target - cur), max(gate_step, 1e-3))
        while abs(target - cur) > 1e-12:
            sgn = 1.0 if target > cur else -1.0
            nxt = cur + sgn * min(dvg, abs(target - cur))
            set_param_fn(device, "HT1_gate_PotentialBias", gate_base + nxt)
            try:
                solve_fn(device, idvd_solve_cfg, f"Id-Vd gate continuation Vg={nxt:.6g} V")
                cur = nxt
                st = save_dd_state(device)
                dvg = min(gate_step, dvg * 1.5)
            except RuntimeError:
                restore_dd_state(device, st)
                set_param_fn(device, "HT1_gate_PotentialBias", gate_base + cur)
                dvg *= 0.5
                if dvg < 2e-3:
                    raise
        return cur

    end_state = save_dd_state(device)
    end_vg = float(_devsim().get_parameter(device=device, name="HT1_gate_PotentialBias")) - gate_base
    end_vds = float(_devsim().get_parameter(device=device, name="HT1_drain_PotentialBias"))
    current_vg = end_vg
    current_vds, ok0 = ramp_vds(end_vds, 0.0, max_step=0.05)
    if not ok0:
        raise RuntimeError("Id-Vd failed to ramp initial Vds down to 0 V")

    idvd_rows = []
    idvd_path = Path(folder) / "HEMT_TRANSPORT_IdVd.csv"
    for gate_target in idvd_gates:
        current_vg = ramp_gate(current_vg, gate_target)
        vg_vds0_state = save_dd_state(device)
        current_vds = 0.0
        for drain_target in _inclusive_range(0.0, idvd_max, idvd_step):
            current_vds, ok_vd = ramp_vds(current_vds, float(drain_target))
            if not ok_vd:
                break
            isrc = contact_current_fn(device, "source")
            idrn = contact_current_fn(device, "drain")
            mismatch = current_balance_fn(isrc, idrn)
            idvd_rows.append(
                {
                    "Vg_V": float(gate_target),
                    "Vds_V": float(drain_target),
                    "Is_signed_A_per_cm": float(isrc),
                    "Id_signed_A_per_cm": float(idrn),
                    "Id_mA_per_mm": abs(float(idrn)) * 100.0 * area_factor,
                    "source_drain_current_mismatch_relative": float(mismatch),
                }
            )
        restore_dd_state(device, vg_vds0_state)
        set_vds(0.0)
        set_param_fn(device, "HT1_gate_PotentialBias", gate_base + gate_target)
        current_vds = 0.0

    if idvd_rows:
        with idvd_path.open("w", newline="", encoding="utf-8") as fp:
            writer = csv.DictWriter(fp, fieldnames=list(idvd_rows[0]))
            writer.writeheader()
            writer.writerows(idvd_rows)

    restore_dd_state(device, end_state)
    set_vds(end_vds)
    set_param_fn(device, "HT1_gate_PotentialBias", gate_base + end_vg)
    return idvd_rows

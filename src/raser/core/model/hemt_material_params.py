"""Room-temperature AlGaN/GaN material parameters.

The Ambacher set uses O. Ambacher et al., J. Appl. Phys. 85, 3222–3233
(1999), doi:10.1063/1.369664 and 87, 334–344 (2000),
doi:10.1063/1.371866. The Lee set uses the constants in Table 1 of
Self-Consistent Subband Calculations of AlGaN/GaN Single Heterojunctions,
ETRI J. 24, 270–279 (2002), doi:10.4218/etrij.02.0102.0402.
"""

from __future__ import annotations

import math

from raser.core.model.constants import BOLTZMANN_J_PER_K
from raser.core.model.constants import ELECTRON_MASS_KG
from raser.core.model.constants import ELEMENTARY_CHARGE_C
from raser.core.model.constants import PLANCK_J_S
from raser.core.model.constants import VACUUM_PERMITTIVITY_F_PER_CM


def _require_number(value, name: str) -> float:
    """A finite number; a boolean and a numeric string are not numbers here."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be a number, not {value!r}")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite")
    return number


def _hemt_ambacher_values(x, pseudomorphic, ga_face):
    x = _require_number(x, "hemt_physics.al_mole_fraction")
    if not 0.0 <= x <= 1.0:
        raise ValueError("hemt_physics.al_mole_fraction must be between 0 and 1")
    # Ambacher (1999, 2000): linear alloy interpolation of the lattice,
    # elastic, piezoelectric and spontaneous-polarization constants.
    a_gan = 3.189
    a_algan = 3.189 - 0.077 * x
    strain = (a_gan - a_algan) / a_algan if pseudomorphic else 0.0
    e31 = -0.49 - 0.11 * x
    e33 = 0.73 + 0.73 * x
    c13 = 103.0 + 5.0 * x
    c33 = 405.0 - 32.0 * x
    psp_gan = -0.029
    psp_algan = -0.029 - 0.052 * x
    ppz_algan = 2 * strain * (e31 - e33 * c13 / c33)
    sigma = (psp_gan - psp_algan - ppz_algan) * (1 if ga_face else -1)
    # Ambacher: 1 eV band-gap bowing, 70% conduction-band offset, and
    # the Ni Schottky barrier 0.84 + 1.3x eV.
    eg_gan = 3.42
    eg_algan = (1 - x) * eg_gan + x * 6.13 - x * (1 - x)
    return {
        "x": x,
        "Psp_GaN_C_m2": psp_gan,
        "Psp_AlGaN_C_m2": psp_algan,
        "Ppz_AlGaN_C_m2": ppz_algan,
        "SigmaPol_C_m2": sigma,
        "SigmaPol_C_cm2": sigma / 1e4,
        "Eg_GaN_eV": eg_gan,
        "Eg_AlGaN_eV": eg_algan,
        "DeltaEc_eV": 0.7 * (eg_algan - eg_gan),
        # Effective static relative permittivity of the Ambacher set.
        "eps_GaN": 9.5,
        "eps_AlGaN": 9.5 - 0.5 * x,
        "PhiBn_eV": 0.84 + 1.3 * x,
    }


def _hemt_literature_values(v, cfg):
    """Literature-based material sets; never fit intrinsic P to Hall ns."""
    x = v["x"]
    pol = cfg["polarization_parameter_set"]
    band = cfg["band_parameter_set"]

    if pol not in ("ambacher_1999", "lee_2002"):
        raise ValueError("Unknown polarization model: " + str(pol))
    if band not in ("ambacher_1999", "lee_2002", "ibbetson_2000_x034"):
        raise ValueError("Unknown band model: " + str(band))

    if pol == "lee_2002":
        # Lee 2002, ETRI Journal 24(4), Table 1
        a0 = 3.189
        a1 = 3.189 - 0.077 * x
        strain = (a0 - a1) / a1 if cfg["pseudomorphic_barrier"] else 0.0

        e31 = -0.22 - 0.36 * x
        e33 = 0.44 + 1.11 * x
        c13 = 114.0 + 6.0 * x
        c33 = 209.0 + 186.0 * x

        ppz = 2 * strain * (e31 - e33 * c13 / c33)
        psp_ga = -0.029
        psp_al = -0.029 - 0.052 * x

        sigma = (psp_ga - psp_al - ppz) * (1 if cfg["ga_face"] else -1)

        v.update(
            Psp_GaN_C_m2=psp_ga,
            Psp_AlGaN_C_m2=psp_al,
            Ppz_AlGaN_C_m2=ppz,
            SigmaPol_C_m2=sigma,
            SigmaPol_C_cm2=sigma / 1e4,
            eps_GaN=10.0,
            eps_AlGaN=10.0 - 1.5 * x,
        )

    if band == "lee_2002":
        # Lee Table 1: DeltaEc = 0.7*(2.12*x+0.6*x*x)
        gap = 2.12 * x + 0.6 * x * x
        v["DeltaEc_eV"] = 0.7 * gap
        v["Eg_AlGaN_eV"] = v["Eg_GaN_eV"] + gap
        v["ElectronMassAlGaN_m0"] = 0.22 + 0.11 * x

    elif band == "ibbetson_2000_x034":
        # J. P. Ibbetson et al., Appl. Phys. Lett. 77, 250–252 (2000),
        # doi:10.1063/1.126940. Sample-specific values at x = 0.34.
        # The closed range |x-0.34| <= 0.002 takes its ends as written: the
        # subtraction leaves 0.002 plus a rounding error at 0.338 and 0.342.
        if abs(x - 0.34) > 0.002 * (1 + 1e-9):
            raise ValueError(
                "Ibbetson sample option requires 0.338 <= x <= 0.342 "
                f"(|x-0.34| <= 0.002), got x={x}"
            )
        v["DeltaEc_eV"] = 0.69
        v["Eg_AlGaN_eV"] = 4.3

    return v


def _hemt_nc(T):
    kb = BOLTZMANN_J_PER_K
    h = PLANCK_J_S
    me = ELECTRON_MASS_KG
    return 2.0 * (2.0 * math.pi * (0.22 * me) * kb * T / h**2) ** 1.5 / 1e6


def hemt_region_parameters(T, material, values):
    """Regional constants and material parameters in DEVSIM units."""
    x = values["x"]
    q = ELEMENTARY_CHARGE_C
    eps0 = VACUUM_PERMITTIVITY_F_PER_CM
    kb = BOLTZMANN_J_PER_K
    nc = _hemt_nc(T)
    if material == "AlGaN" and "ElectronMassAlGaN_m0" in values:
        nc *= (values["ElectronMassAlGaN_m0"] / 0.22) ** 1.5
    nv = 4.6e19  # GaN valence-band density of states used for both regions.
    is_algan = material == "AlGaN"
    eg_ev = values["Eg_AlGaN_eV"] if is_algan else values["Eg_GaN_eV"]
    epsr = values["eps_AlGaN"] if is_algan else values["eps_GaN"]
    eg_j = eg_ev * q
    ni = math.sqrt(nc * nv) * math.exp(-eg_j / (2 * kb * T))
    return {
        "N_c": nc,
        "N_v": nv,
        "E_g": eg_j,
        "eps": epsr,
        "Permittivity": epsr * eps0,
        "n_i": ni,
        "n1": ni,
        "p1": ni,
        "E_g_eV": eg_ev,
        "EcOffset_eV": values["DeltaEc_eV"] if is_algan else 0.0,
        "AlMoleFraction": x if is_algan else 0.0,
        "PolarizationSp_C_m2": values["Psp_AlGaN_C_m2"]
        if is_algan
        else values["Psp_GaN_C_m2"],
        "PolarizationPz_C_m2": values["Ppz_AlGaN_C_m2"] if is_algan else 0.0,
        "SigmaPol_C_m2": values["SigmaPol_C_m2"],
        "SigmaPol_C_cm2": values["SigmaPol_C_cm2"],
        "SchottkyPhiBn_eV": values["PhiBn_eV"],
        "ElectronCharge": q,
        "k": kb,
        "eps_0": eps0,
        "T": T,
        "k_T": kb * T,
        "Volt_thermal": kb * T / q,
    }


def resolve_hemt_material_values(device_dict):
    """The temperature and the material values of a HEMT drift_diffusion_v1 device.

    Pure Python, so that the solver can check its settings and compute its
    values before anything is built in DEVSIM.
    """
    hp = device_dict["hemt_physics"]
    if not isinstance(hp, dict):
        raise TypeError("hemt_physics must be a mapping")
    if hp.get("transport_model") != "drift_diffusion_v1":
        raise ValueError("HEMT material initialization requires drift_diffusion_v1")
    if "temperature" not in device_dict:
        raise KeyError("temperature")
    temperature = _require_number(device_dict["temperature"], "temperature")
    if abs(temperature - 300.0) > 1e-8:
        raise ValueError("Initial HEMT parameterization is restricted to 300 K")

    for key in ("pseudomorphic_barrier", "ga_face"):
        if key not in hp:
            raise KeyError(key)
        if not isinstance(hp[key], bool):
            raise TypeError(f"hemt_physics.{key} must be true or false")
    if "al_mole_fraction" not in hp:
        raise KeyError("al_mole_fraction")
    values = _hemt_ambacher_values(
        hp["al_mole_fraction"],
        pseudomorphic=hp["pseudomorphic_barrier"],
        ga_face=hp["ga_face"],
    )
    values = _hemt_literature_values(values, hp)
    if "parameter" in device_dict:
        raise NotImplementedError(
            "HEMT drift_diffusion_v1 does not support device-level 'parameter' overrides"
        )
    if not math.isfinite(values["SigmaPol_C_cm2"]):
        raise ValueError("Non-finite HEMT polarization charge")
    return temperature, values

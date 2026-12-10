"""Band gap, effective densities of states, intrinsic density and bandgap narrowing.

Formulas of the temperature T [K]: N_c, N_v and n_i in cm^-3, E_g in J
(from eV times the CODATA 2018 elementary charge).

Silicon uses:
- Intrinsic bandgap E_g0(T): Varshni, Physica 34 (1967) 149, Eq. (1) with
  silicon parameters from Thurmond, J. Electrochem. Soc. 122 (1975) 1133,
  Eq. [21], Tables I and III.
- Effective densities of states N_c(T), N_v(T) and thermal velocities
  v_th,n(T), v_th,p(T): M. A. Green, J. Appl. Phys. 67 (1990) 2944,
  doi:10.1063/1.345414, Eqs. (2)-(13), Tables I and III.
- Heavy-doping bandgap narrowing ("Slotboom"): Slotboom and de Graaff,
  Solid-State Electron. 19 (1976) 857, Eq. (18), paired with the intrinsic
  density baseline n_i0^2(T) of J. W. Slotboom, Solid-State Electron. 20
  (1977) 279, doi:10.1016/0038-1101(77)90108-3, Eqs. (1) and (13) (valid
  for T >= 250 K).
"""

import math

from .constants import BOLTZMANN_J_PER_K
from .constants import ELECTRON_MASS_KG
from .constants import ELEMENTARY_CHARGE_C
from .constants import PLANCK_J_S
from .formula import Formula

_K_J_PER_K = BOLTZMANN_J_PER_K
_INTRINSIC = "pow(N_c*N_v, 0.5)*exp(-E_g/(2*k*T))"

# 2 * (2 pi m_0 k / h^2)^(3/2) in cm^-3 K^(-3/2), CODATA 2018.
_DOS_PREFACTOR_CM3_PER_K15 = (
    2.0
    * (2.0 * math.pi * ELECTRON_MASS_KG * BOLTZMANN_J_PER_K / (PLANCK_J_S**2)) ** 1.5
    * 1e-6
)

# Varshni (1967) Eq. (1) with Thurmond (1975) Tables I & III silicon parameters [eV].
_SI_EG0_EV = 1.1700
_SI_VARSHNI_ALPHA_EV_PER_K = 4.73e-4
_SI_VARSHNI_BETA_K = 636.0
_SI_EG_EV = f"{_SI_EG0_EV} - {_SI_VARSHNI_ALPHA_EV_PER_K}*pow(T, 2)/(T + {_SI_VARSHNI_BETA_K})"

# Green (1990) Eqs. (5)-(6), (13) and Table I conduction-band effective masses (in m_0).
_SI_ML = 0.9163
_SI_MT0 = 0.1905
# (m_dc / m_0)^(3/2) = sqrt(36 * m_l) * (m_t / m_0), where m_t(T) = m_t0 * E_g0(0) / E_g0(T).
_SI_NC = (
    f"{_DOS_PREFACTOR_CM3_PER_K15:.17g}*pow(T, 1.5)"
    f"*{6.0 * math.sqrt(_SI_ML) * _SI_MT0 * _SI_EG0_EV:.17g}/({_SI_EG_EV})"
)

# Green (1990) Eq. (13) and Table III valence-band density-of-states effective mass ratio (m_dv / m_0)^(3/2).
_SI_MDV_32 = (
    "(0.4435870 + 0.3609528e-2*T + 0.1173515e-3*pow(T, 2) + 0.1263218e-5*pow(T, 3) + 0.3025581e-8*pow(T, 4))"
    "/(1.0 + 0.4683382e-2*T + 0.2286895e-3*pow(T, 2) + 0.7469271e-6*pow(T, 3) + 0.1727481e-8*pow(T, 4))"
)
_SI_NV = f"{_DOS_PREFACTOR_CM3_PER_K15:.17g}*pow(T, 1.5)*({_SI_MDV_32})"

# Green (1990) Table I hole conductivity/thermal effective mass near 200-300 K
# (Table I lists 0.42 at 150 K, 0.41 at 200-300 K, 0.40 at 400 K, 0.39 at 500 K;
# adopted as a constant 0.41*m_0 approximation around 300 K).
_SI_MTV = 0.41

# J. W. Slotboom (1977) Eq. (1): n_i0^2(T) = C_S * T^3 * exp(-q * V_g0 / (k * T)), valid for T >= 250 K.
SLOTBOOM_MIN_TEMPERATURE_K = 250.0
_SLOTBOOM_C_S_CM6_PER_K3 = 9.61e32
_SLOTBOOM_VG0_EV = 1.206


def _material(n_c, n_v, e_g):
    quantities = {"N_c": n_c, "N_v": n_v, "E_g": e_g}
    formulas = {name: Formula(text, ["T"]) for name, text in quantities.items()}
    formulas["n_i"] = Formula(_INTRINSIC, ["T"], **quantities, k=_K_J_PER_K)
    return formulas


BAND_STRUCTURE = {
    "Si": _material(
        _SI_NC,
        _SI_NV,
        f"({_SI_EG_EV})*{ELEMENTARY_CHARGE_C}",
    ),
    # 4H-SiC: N = 2 M_c (2 pi m k T / h^2)^(3/2) with M_c = 3 valleys of
    # 0.37 m0 and holes of 1.0 m0 (TCAD Parameters for 4H-SiC: A Review,
    # arXiv:2410.06798, section 6) gives 3.25e15 T^1.5 and 4.8e15 T^1.5,
    # 1.69e19 and 2.49e19 at 300 K.
    "SiC": _material(
        "3.25e15*pow(T, 1.5)",
        "4.8e15*pow(T, 1.5)",
        f"3.26*{ELEMENTARY_CHARGE_C}",
    ),
    "Diamond": _material(
        "1.8e19*pow(T/300, 1.5)",
        "1.5e19*pow(T/300, 1.5)",
        f"5.47*{ELEMENTARY_CHARGE_C}",
    ),
}

# Heavy-doping bandgap narrowing q * Delta V_g0(N) [J] as a function of total doping N [cm^-3].
BANDGAP_NARROWING = {
    "Si": {
        # Slotboom & de Graaff, Solid-State Electron. 19 (1976) 857, Eq. (18);
        # J. W. Slotboom, Solid-State Electron. 20 (1977) 279, Eq. (13).
        "Slotboom": Formula(
            "q*V1*(log(N/N0) + pow(pow(log(N/N0), 2) + C, 0.5))",
            ["N"],
            q=ELEMENTARY_CHARGE_C,
            V1=9.0e-3,
            N0=1.0e17,
            C=0.5,
        ),
    },
}


def slotboom_reference_shift_j(temperature: float) -> float:
    """Reference bandgap shift Delta E_g,ref(T) [J] mapping Green (1990) n_i0(T)
    onto J. W. Slotboom (1977) Eq. (1) n_i0,Slotboom(T), valid for T >= 250 K."""
    if temperature < SLOTBOOM_MIN_TEMPERATURE_K:
        raise ValueError(
            f"Slotboom bandgap narrowing requires temperature >= {SLOTBOOM_MIN_TEMPERATURE_K} K "
            f"(Slotboom 1977 Eq. (1) linear-bandgap region), got {temperature} K"
        )
    k_t = BOLTZMANN_J_PER_K * temperature
    n_i_green = BAND_STRUCTURE["Si"]["n_i"].value(T=temperature)
    log_ni_slotboom_sq = (
        math.log(_SLOTBOOM_C_S_CM6_PER_K3)
        + 3.0 * math.log(temperature)
        - _SLOTBOOM_VG0_EV * ELEMENTARY_CHARGE_C / k_t
    )
    return k_t * (log_ni_slotboom_sq - 2.0 * math.log(n_i_green))


def silicon_thermal_velocities(temperature: float) -> tuple[float, float]:
    """Silicon electron and hole thermal velocities [cm/s] from Green (1990) Eqs. (10)-(12) and Table I."""
    if temperature <= 0.0:
        raise ValueError(f"temperature must be positive, got {temperature} K")
    e_g_ev = BAND_STRUCTURE["Si"]["E_g"].value(T=temperature) / ELEMENTARY_CHARGE_C
    m_t = _SI_MT0 * (_SI_EG0_EV / e_g_ev)
    delta = math.sqrt((_SI_ML - m_t) / _SI_ML)
    m_tc = 4.0 * _SI_ML / (1.0 + math.sqrt(_SI_ML / m_t) * math.asin(delta) / delta) ** 2
    factor = 8.0 * BOLTZMANN_J_PER_K * temperature / (math.pi * ELECTRON_MASS_KG)
    v_th_n = math.sqrt(factor / m_tc) * 100.0
    v_th_p = math.sqrt(factor / _SI_MTV) * 100.0
    return v_th_n, v_th_p

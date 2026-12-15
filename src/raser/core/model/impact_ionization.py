"""Impact ionization coefficients in 1/cm, of the field E in V/cm and the temperature T in K."""

import functools
import math

from .constants import BOLTZMANN_EV_PER_K
from .formula import Formula

# van Overstraeten and de Man, Solid-State Electronics 13 (1970) 583: a
# Chynoweth law with a low- and a high-field set of a [1/cm] and b [V/cm],
# the two met at E0 = 4.0e5 V/cm (fitted from 1.75e5 V/cm up to 6.0e5 V/cm
# in the abstract p. 583 / 6.40e5 V/cm in the conclusion p. 605).
# Temperature scaling gamma(T): the optical-phonon mean free path ratio
# lambda/lambda0 = tanh(eps_r/(2 k T)) is from Crowell and Sze, Appl. Phys.
# Lett. 9 (1966) 242, Eq. (1) with eps_r = 0.063 eV from Table I; multiplying
# both a and b by gamma is derived from a, b proportional to 1/lambda and is
# not written explicitly in either paper. T0 = 293.0 K is not given in either
# paper (Crowell and Sze Table I uses 300 K).
# Below 1.75e5 V/cm the low-field Chynoweth law is extrapolated smoothly;
# only at E <= 1e3 V/cm (where exp(-b/E) underflows to 0 in float64) is the
# coefficient set to zero to avoid division by zero at E = 0.
_VAN_OVERSTRAETEN = (
    "ifelse(E > 1e3, "
    "ifelse(E > E0, gamma*a_high*exp(-(gamma*b_high)/E), gamma*a_low*exp(-(gamma*b_low)/E)), "
    "0)"
)
_VAN_OVERSTRAETEN_TEMPERATURE = {
    "gamma": "tanh(hbarOmega/(2*k*T0))/tanh(hbarOmega/(2*k*T))",
    "E0": 4.0e5,
    "hbarOmega": 0.063,
    "k": BOLTZMANN_EV_PER_K,
    "T0": 293.0,
}

VAN_OVERSTRAETEN = {
    "electron": Formula(
        _VAN_OVERSTRAETEN,
        ["E", "T"],
        **_VAN_OVERSTRAETEN_TEMPERATURE,
        a_low=7.03e5,
        a_high=7.03e5,
        b_low=1.231e6,
        b_high=1.231e6,
    ),
    "hole": Formula(
        _VAN_OVERSTRAETEN,
        ["E", "T"],
        **_VAN_OVERSTRAETEN_TEMPERATURE,
        a_low=1.582e6,
        a_high=6.71e5,
        b_low=2.036e6,
        b_high=1.693e6,
    ),
}


# Okuto and Crowell, Solid-State Electronics 18 (1975) 161, Eqs. (7)-(9) and
# Table 1 (p. 163): the pre-factor and critical field are linear in T - T0
# with field powers gamma = 1 and delta = 2 (silicon parameters). At a field
# not above 1e4 V/cm the coefficient is taken to be zero: at 1e5 V/cm the
# untouched law jumps by 3.8e-6 /cm from zero, while exp(-(4.81e5/1e4)^2)
# already underflows to 0.0 in float64 at 1e4 V/cm, so no step is introduced.
_OKUTO = "ifelse(E > 1e4, a*(1+c*(T-T0))*pow(E,gamma)*exp(-pow(b*(1+d*(T-T0))/E,delta)), 0)"

OKUTO = {
    "electron": Formula(_OKUTO, ["E", "T"], T0=300.0, gamma=1.0, delta=2.0, a=0.426, b=4.81e5, c=3.05e-4, d=6.86e-4),
    "hole": Formula(_OKUTO, ["E", "T"], T0=300.0, gamma=1.0, delta=2.0, a=0.243, b=6.53e5, c=5.35e-4, d=5.67e-4),
}


# Thornber, J. Appl. Phys. 52 (1981) 279: the ionization coefficient built on
# the ionization energy eps_i [eV], the mean free path mfp [cm] and E_R = 3 Ep
# [eV], with Ep the optical phonon energy. The physical form keeps E_R in the
# exponential; the high-field asymptote q E mfp >> E_R drops it. Energies are
# in eV and lengths in cm, so that E * mfp is the energy in eV a carrier gains
# over mfp in the field E in V/cm.
# At E = 0 both are 0, the limit of the expressions; the 1e-100 V/cm floor
# prevents float64 underflow in (E * mfp)^2 without altering any representable
# non-zero value.
_THORNBER = "ifelse(E > 1e-100, E / eps_i * exp(-eps_i * E_R / (E * mfp * (E_R + E * mfp))), 0)"
_THORNBER_HIGH_FIELD = "ifelse(E > 1e-100, E / eps_i * exp(-eps_i * E_R / pow(E * mfp, 2)), 0)"

# The 4H-SiC parameters of Konstantinov, Wahab, Nordell and Lindefelt, Appl.
# Phys. Lett. 71 (1997) 90, doi:10.1063/1.119478, checked against the original:
# the parameter sentence on p. 92 (below Fig. 3) gives ionization energies eps_i
# of 10 eV for electrons and 7 eV for holes, mean free paths 29.9 and 32.5
# Angstrom, and E_r = 0.12 eV; E_kT = 0. Electrons take only the high-field
# asymptote, Eq. (3) on p. 91, whose printed numerator is 3 eps_i E_r, so
# E_R = 3 x 0.12 eV. In the printed hole Eq. (2) the divisor after the division
# sign is missing, so no E_R can be read from it; Burin et al., arXiv:2410.06798,
# infer that the missing divisor is 3 E_r, and holes take E_R = 3 x 0.12 = 0.36 eV.
THORNBER_PARAMETERS = {
    "Konstantinov": {
        "electron": {"eps_i": 10.0, "mfp": 2.99e-7, "E_R": 0.36, "high_field_only": True},
        "hole": {"eps_i": 7.0, "mfp": 3.25e-7, "E_R": 0.36, "high_field_only": False},
    },
}


def thornber(parameter_set="Konstantinov"):
    """The Thornber coefficients of `parameter_set`: its electrons and its holes."""
    if parameter_set not in THORNBER_PARAMETERS:
        raise ValueError(f"Thornber parameter set {parameter_set!r} is not defined")
    parameters = THORNBER_PARAMETERS[parameter_set]
    return {
        carrier: Formula(
            _THORNBER_HIGH_FIELD if values["high_field_only"] else _THORNBER,
            ["E", "T"],
            eps_i=values["eps_i"],
            mfp=values["mfp"],
            E_R=values["E_R"],
        )
        for carrier, values in parameters.items()
    }


THORNBER = thornber("Konstantinov")


# Hatakeyama et al., Appl. Phys. Lett. 85 (2004) 1380: the coefficients of
# 4H-SiC along <0001> and <11-20>; Hatakeyama, Nishio, Ota and Shinohe,
# SISPAD 2005, "Physical modeling and scaling properties of 4H-SiC power
# devices", appendix: the law for a field `angle` off <0001> between them.
# The temperature dependence through the optical phonon energy hbarOmega
# [eV] at the reference temperature T0 has no source found yet. For a
# field at a fixed angle B and a are numbers; b depends on the field
# through its second term. Below 1e4 V/cm the coefficient is taken to be
# zero.
_HATAKEYAMA = "ifelse(E > 1e4, gamma*a*exp(-gamma*b/E), 0)"
_HATAKEYAMA_TEMPERATURE = {
    "gamma": "tanh(hbarOmega/(2*k*T0))/tanh(hbarOmega/(2*k*T))",
    "hbarOmega": 0.19,
    "k": BOLTZMANN_EV_PER_K,
    "T0": 300.0,
}
_HATAKEYAMA_COEFFICIENTS = {
    "electron": {"a_0001": 1.76e8, "a_1120": 2.10e7, "b_0001": 3.30e7, "b_1120": 1.70e7},
    "hole": {"a_0001": 3.41e8, "a_1120": 2.96e7, "b_0001": 2.50e7, "b_1120": 1.60e7},
}


# 4H-SiC is grown on substrates cut 4 degrees off (0001) towards <11-20>:
# in a planar device the field, normal to the surface, is 4 degrees off
# <0001>. The drift and the field solver both take this angle.
OFF_AXIS_DEG = 4.0


@functools.cache
def hatakeyama(carrier, angle_deg=OFF_AXIS_DEG):
    """The Hatakeyama coefficient of `carrier` for a field `angle_deg` off <0001>."""
    c = _HATAKEYAMA_COEFFICIENTS[carrier]
    along_0001 = math.cos(math.radians(angle_deg))
    along_1120 = math.sin(math.radians(angle_deg))
    # B, a and A of the paper, the field divided out of them
    big_b = 1 / math.pow(math.pow(along_1120 / c["b_1120"], 2) + math.pow(along_0001 / c["b_0001"], 2), 0.5)
    a = math.pow(c["a_1120"], math.pow(big_b * along_1120 / c["b_1120"], 2)) * math.pow(
        c["a_0001"], math.pow(big_b * along_0001 / c["b_0001"], 2)
    )
    big_a = math.log(c["a_0001"] / c["a_1120"])
    field_scale = big_a * big_b * along_1120 * along_0001 / (c["b_1120"] * c["b_0001"])
    scaled_field = "abs(field_scale*E)"
    radicand = "1 - pow(ifelse(scaled_field < 1, scaled_field, 1), 2)"
    # At the boundary b tends to zero. Keep the unused square root and its
    # derivative finite as the solver evaluates both branches of ifelse.
    b = "B*ifelse(radicand > 0, pow(ifelse(radicand > 0, radicand, 1), 0.5), 0)"
    return Formula(
        _HATAKEYAMA,
        ["E", "T"],
        **_HATAKEYAMA_TEMPERATURE,
        a=a,
        b=b,
        radicand=radicand,
        scaled_field=scaled_field,
        field_scale=field_scale,
        B=big_b,
    )

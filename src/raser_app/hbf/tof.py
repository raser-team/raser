"""The kinetic energy of an alpha from its time of flight."""

from __future__ import annotations

from decimal import Decimal
from decimal import localcontext
from fractions import Fraction
import math
import sys

from .spectrum import NUCLEAR_MASS_MEV

# Speed of light in vacuum [m/s] (CODATA 2018, exact by the SI definition).
SPEED_OF_LIGHT = 299792458.0
_SPEED_OF_LIGHT_INT = 299792458
_HIGH_BETA_THRESHOLD = 0.999


def tof_energy(distance_m: float, time_s: float) -> float:
    """The kinetic energy [MeV] of an alpha that flies distance_m [m] in
    time_s [s] from t0 = 0.

    beta = L / (c t), gamma = 1 / sqrt(1 - beta^2), T = m_alpha (gamma - 1).
    The light-speed boundary is evaluated on the exact rational values of the
    float inputs (c * time_s > distance_m). A distance_m or time_s that is not
    finite or not positive is a ValueError naming the argument, and so is
    c * time_s <= distance_m.
    """
    if not math.isfinite(distance_m) or distance_m <= 0.0:
        raise ValueError(f"distance_m = {distance_m} m is not a finite positive distance")
    if not math.isfinite(time_s) or time_s <= 0.0:
        raise ValueError(f"time_s = {time_s} s is not a finite positive time")
    light_time = distance_m / SPEED_OF_LIGHT
    beta_exact = Fraction(distance_m) / (Fraction(_SPEED_OF_LIGHT_INT) * Fraction(time_s))
    if beta_exact >= 1:
        raise ValueError(
            f"an alpha covers distance_m = {distance_m} m in time_s = {time_s} s: "
            f"time_s must exceed light time {light_time} s"
        )
    if light_time >= sys.float_info.min and math.isfinite(light_time):
        beta = light_time / time_s
        if math.isfinite(beta) and beta < _HIGH_BETA_THRESHOLD:
            x = (time_s - light_time) / time_s
            one_minus_beta2 = x * (2.0 - x)
            if math.isfinite(one_minus_beta2) and one_minus_beta2 > 0.0:
                root = math.sqrt(one_minus_beta2)
                return NUCLEAR_MASS_MEV["alpha"] * (beta * beta) / (root * (1.0 + root))
    one_minus_beta2_exact = (1 - beta_exact) * (1 + beta_exact)
    with localcontext() as ctx:
        ctx.prec = 50
        beta_d = Decimal(beta_exact.numerator) / Decimal(beta_exact.denominator)
        omb2_d = Decimal(one_minus_beta2_exact.numerator) / Decimal(
            one_minus_beta2_exact.denominator
        )
        root_d = omb2_d.sqrt()
        mass_d = Decimal.from_float(NUCLEAR_MASS_MEV["alpha"])
        energy = float(mass_d * (beta_d * beta_d) / (root_d * (Decimal(1) + root_d)))
    if not math.isfinite(energy) or energy < 0.0:
        raise ValueError(
            f"an alpha covers distance_m = {distance_m} m in time_s = {time_s} s: "
            f"energy {energy} MeV is not finite non-negative"
        )
    return energy

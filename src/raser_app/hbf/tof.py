"""The kinetic energy of an alpha from its time of flight."""

from __future__ import annotations

import math

from .spectrum import NUCLEAR_MASS_MEV

# Speed of light in vacuum [m/s] (CODATA 2018, exact by the SI definition).
SPEED_OF_LIGHT = 299792458.0


def tof_energy(distance_m: float, time_s: float) -> float:
    """The kinetic energy [MeV] of an alpha that flies distance_m [m] in
    time_s [s] from t0 = 0.

    beta = L / (c t), gamma = 1 / sqrt(1 - beta^2), T = m_alpha (gamma - 1).
    A distance_m or time_s that is not finite or not positive is a ValueError
    naming the argument, and so is time_s <= distance_m / c or a beta that is
    not finite or is 1 or more.
    """
    if not math.isfinite(distance_m) or distance_m <= 0.0:
        raise ValueError(f"distance_m = {distance_m} m is not a finite positive distance")
    if not math.isfinite(time_s) or time_s <= 0.0:
        raise ValueError(f"time_s = {time_s} s is not a finite positive time")
    light_time = distance_m / SPEED_OF_LIGHT
    if not math.isfinite(light_time) or time_s <= light_time:
        raise ValueError(
            f"an alpha covers distance_m = {distance_m} m in time_s = {time_s} s: "
            f"time_s must exceed light time {light_time} s"
        )
    if light_time == 0.0:
        beta = (distance_m / time_s) / SPEED_OF_LIGHT
        if not math.isfinite(beta) or beta >= 1.0:
            raise ValueError(
                f"an alpha covers distance_m = {distance_m} m in time_s = {time_s} s: "
                f"time_s must exceed light time {light_time} s"
            )
        one_minus_beta2 = (1.0 - beta) * (1.0 + beta)
    else:
        beta = light_time / time_s
        x = (time_s - light_time) / time_s
        one_minus_beta2 = x * (2.0 - x)
    if not math.isfinite(one_minus_beta2) or one_minus_beta2 <= 0.0:
        raise ValueError(
            f"an alpha covers distance_m = {distance_m} m in time_s = {time_s} s: "
            f"beta = {beta} is not below 1"
        )
    root = math.sqrt(one_minus_beta2)
    return NUCLEAR_MASS_MEV["alpha"] * (beta * beta) / (root * (1.0 + root))

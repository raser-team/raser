"""Proton water-equivalent path length using electronic Bethe stopping power.

Energies are in MeV, mass stopping power in MeV cm^2/g, and WEPL in mm.
"""

from __future__ import annotations

import numpy as np
from numpy.typing import ArrayLike
from numpy.typing import NDArray
from scipy.integrate import quad

# PDG Review of Particle Physics 2024, "Passage of particles through matter"
PROTON_MASS = 938.272  # MeV
ELECTRON_MASS = 0.510999  # MeV
BETHE_K = 0.307075  # MeV cm^2/mol
WATER_Z_OVER_A = 0.55509  # mol/g
WATER_I = 78e-6  # MeV, ICRU Report 90
WATER_DENSITY = 1.0  # g/cm^3
ENERGY_MIN = 10.0  # MeV
ENERGY_MAX = 250.0  # MeV
ROUNDING_MEV = 1e-9


def _energy_array(values: ArrayLike, name: str) -> NDArray[np.float64]:
    if np.ma.is_masked(values):
        raise ValueError(f"{name} contains masked energies")

    # Object conversion preserves types in mixed sequences, including booleans.
    raw = np.asarray(values, dtype=None if isinstance(values, np.ndarray) else object)
    if raw.dtype.kind == "O":
        real = all(
            isinstance(value, (int, float, np.integer, np.floating))
            and not isinstance(value, (bool, np.bool_))
            for value in raw.flat
        )
    else:
        real = raw.dtype.kind in "iuf"
    if not real:
        raise ValueError(f"{name} must contain real numbers in MeV, excluding booleans")

    try:
        with np.errstate(over="ignore"):
            energy = raw.astype(np.float64, copy=False)
    except OverflowError as exc:
        raise ValueError(f"{name} contains energies too large for float64") from exc
    invalid = ~np.isfinite(energy) | (energy < ENERGY_MIN) | (energy > ENERGY_MAX)
    if np.any(invalid):
        raise ValueError(
            f"{name} at indices {np.argwhere(invalid).tolist()} must be finite "
            f"and in [{ENERGY_MIN:g}, {ENERGY_MAX:g}] MeV"
        )
    return energy


def _water_stopping_power(energy: NDArray[np.float64]) -> NDArray[np.float64]:
    gamma = 1.0 + energy / PROTON_MASS
    beta2 = 1.0 - 1.0 / gamma**2
    bg2 = beta2 * gamma**2
    ratio = ELECTRON_MASS / PROTON_MASS
    t_max = 2 * ELECTRON_MASS * bg2 / (1 + 2 * gamma * ratio + ratio**2)
    power = (
        BETHE_K
        * WATER_Z_OVER_A
        / beta2
        * (0.5 * np.log(2 * ELECTRON_MASS * bg2 * t_max / WATER_I**2) - beta2)
    )
    return np.asarray(power, dtype=np.float64)


def water_stopping_power(energy: ArrayLike) -> NDArray[np.float64]:
    """Return electronic mass stopping power in MeV cm^2/g (Eq. 18).

    Accept real kinetic energies in [10, 250] MeV and preserve the input shape.
    """
    return _water_stopping_power(_energy_array(energy, "energy"))


def _reciprocal_stopping_power(energy: float) -> float:
    return 1.0 / float(_water_stopping_power(np.asarray(energy)))


def wepl(e_in: ArrayLike, e_out: ArrayLike) -> NDArray[np.float64]:
    """Return WEPL in mm (Eq. 19), with the broadcast shape of the energies.

    Both endpoints must be in [10, 250] MeV. An exit energy above the entrance
    energy by at most ROUNDING_MEV produces zero. Larger reversals raise.
    """
    entrance = _energy_array(e_in, "e_in")
    exit_energy = _energy_array(e_out, "e_out")
    try:
        entrance, exit_energy = np.broadcast_arrays(entrance, exit_energy)
    except ValueError as exc:
        raise ValueError(
            f"e_in shape {entrance.shape} and e_out shape {exit_energy.shape} "
            "cannot broadcast"
        ) from exc

    reversed_interval = exit_energy > entrance + ROUNDING_MEV
    if np.any(reversed_interval):
        raise ValueError(
            f"e_out exceeds e_in + {ROUNDING_MEV:g} MeV at broadcast indices "
            f"{np.argwhere(reversed_interval).tolist()}"
        )

    areal_density = [
        quad(
            _reciprocal_stopping_power, outgoing, incoming, epsabs=1e-12, epsrel=1e-10
        )[0]
        if outgoing < incoming
        else 0.0
        for incoming, outgoing in zip(entrance.flat, exit_energy.flat, strict=True)
    ]
    path_mm = np.asarray(areal_density, dtype=np.float64) * (10 / WATER_DENSITY)
    return path_mm.reshape(entrance.shape)

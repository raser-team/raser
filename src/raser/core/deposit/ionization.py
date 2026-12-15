"""Electron-hole pairs created by the energy deposits of one event."""

from __future__ import annotations

import math
from collections.abc import Mapping

from raser.supports.seeding import (
    MAX_INT64,
    as_positive_seed,
    current_seed,
    event_seed,
    generator_for_seed,
    stream,
    subprocess_seed,
)

from .deposits import EventDeposits

# Mean energy to create one electron-hole pair [eV].
PAIR_ENERGY_EV = {
    "Si": 3.6,
    # A. Gsponer et al., Nucl. Instrum. Methods Phys. Res. A 1064 (2024) 169412,
    # doi:10.1016/j.nima.2024.169412: 4H-SiC p-n diode, alpha particles of
    # 4.2-5.6 MeV against a silicon reference: (7.83 +- 0.02) eV.
    "SiC": 7.83,
    # T. Shimaoka et al., Phys. Status Solidi A 213 (2016) 2629,
    # doi:10.1002/pssa.201600195: CVD diamond, 5.486 MeV alpha of Am-241.
    "Diamond": 13.1,
}
# Variance of the number of pairs over its mean.
FANO_FACTOR = {
    "Si": 0.115,
    "SiC": 0.128,
    # Shimaoka et al. (above), measured: 0.382 +- 0.007.
    "Diamond": 0.382,
}


def pair_energy_ev(material: str) -> float:
    """Mean energy to create one electron-hole pair in material [eV]."""
    try:
        return PAIR_ENERGY_EV[material]
    except KeyError:
        raise ValueError(
            f"no pair energy for the material {material!r}; known: {sorted(PAIR_ENERGY_EV)}"
        ) from None


def ionized_pairs(
    event: EventDeposits,
    material: str | Mapping[str, str | None] | None,
    fano: bool = True,
    *,
    seed: int | None = None,
    rng=None,
) -> tuple[list[float], list[list[float]]]:
    """Number of pairs of every deposit and where and when they appear.

    material is the material of the deposits of the event, or, for deposits
    in several detectors, the material of each detector by its name; a
    deposit takes the material of the detector it lies in. None gives
    zero pairs and skips Fano sampling for that deposit.

    With fano, the number is drawn around the mean E / pair energy with the
    variance Fano factor * mean; without, it is the mean itself, and the
    material needs no Fano factor. The second list holds [x, y, z, t] of
    every deposit: position [um] in the coordinates of the detector and
    time [s].

    The generator is `rng` where given, else the one of `seed`, the plain
    integer seed of this event, which draws from
    subprocess_seed(seed, "ionization"); else the one of the job seed,
    subprocess_seed(event_seed(current_seed(), event.event), "ionization");
    else the unseeded stream of the event. Without fano no generator is
    touched.
    """
    positions = [list(point) for point in zip(event.x, event.y, event.z, event.t)]
    if material is None:
        return [0.0] * len(event.e), positions
    materials: list[str | None]
    if isinstance(material, str):
        materials = [material] * len(event.e)
        # an event without deposits still names its material, so the material
        # is checked before there is anything to convert
        pair_energy = {material: pair_energy_ev(material)}
    else:
        materials = [material[name] for name in event.detector]
        pair_energy = {one: pair_energy_ev(one) for one in set(materials) if one is not None}
        if not pair_energy:
            return [0.0] * len(materials), positions
    if not fano:
        pairs = [
            0.0 if one is None else energy / (pair_energy[one] * 1.0e-6)
            for energy, one in zip(event.e, materials)
        ]
        return pairs, positions
    for name in pair_energy:
        if name not in FANO_FACTOR:
            raise ValueError(
                f"no Fano factor for the material {name!r}; known: {sorted(FANO_FACTOR)}"
            )
    # each event draws from its own generator: the pairs of an event do not
    # depend on which other events were recorded before it
    if rng is not None:
        generator = rng
    elif seed is not None:
        generator = generator_for_seed(
            subprocess_seed(as_positive_seed(seed, max_value=MAX_INT64), "ionization")
        )
    elif (slice_seed := current_seed()) is not None:
        generator = generator_for_seed(
            subprocess_seed(event_seed(slice_seed, event.event), "ionization")
        )
    else:
        generator = stream(f"ionization/{event.event}")
    pairs = []
    for energy, one in zip(event.e, materials):
        if one is None:
            pairs.append(0.0)
            continue
        mean = energy / (pair_energy[one] * 1.0e-6)
        sigma = math.sqrt(FANO_FACTOR[one] * mean)
        pairs.append(max(0.0, generator.Gaus(mean, sigma)))
    return pairs, positions

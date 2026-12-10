"""Charge collection efficiency of events."""

import numpy as np

from raser.core.model.constants import ELEMENTARY_CHARGE_C

ELEMENTARY_CHARGE = ELEMENTARY_CHARGE_C  # C


def collection_efficiency(charge, pairs):
    """Net charge of all read-out electrodes together over the charge of the
    pairs of the event, without sign: the carrier the electrodes collect does
    not matter.

    charge : (events, electrodes) or (events,), finite signed net charge [C]
             per electrode or already summed over electrodes
    pairs  : (events,), finite positive electron-hole pairs before gain

    Returns (events,). Gain makes it larger than 1.
    """
    charge = np.asarray(charge, dtype="float64")
    pairs = np.asarray(pairs, dtype="float64")
    if charge.ndim not in (1, 2) or pairs.shape != charge.shape[:1]:
        raise ValueError(
            f"charge has shape {charge.shape} and pairs {pairs.shape}, "
            "expected charge (events, electrodes) or (events,), and pairs (events,)"
        )
    if not np.all(np.isfinite(charge)) or not np.all(np.isfinite(pairs)):
        raise ValueError("charge and pairs must be finite")
    if np.any(pairs <= 0):
        raise ValueError(f"events {np.flatnonzero(pairs <= 0).tolist()} have no pairs")
    net_charge = charge.sum(axis=1) if charge.ndim == 2 else charge
    return np.abs(net_charge) / (pairs * ELEMENTARY_CHARGE)

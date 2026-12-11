"""Proton imaging: the WEPL map of a head phantom from single protons.

Six pixel tracking layers, three before the head phantom and three behind it,
and a direct-edep calorimeter behind them: the deposits of a proton give its
energy in and out of the head, and the line through the front layers gives
where it crossed the head. Each tracking layer selects its pixel hit tier
("deposit", "charge", or "signal") via reconstruction.hits and per-layer
reconstruction.<layer>.hits overrides; the calorimeter records deposited
energy directly (direct_edep=True) with no field or signal chain.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
import math
from typing import Any

from raser.core.deposit.recording import parse_require
from raser.lifecycle.experiment import REFERENCE
from raser.lifecycle.experiment import Slot
from raser.stages import chain

# The slots of the tracking layers, front to back; the calorimeter is no tracking layer.
POSITIONS = ("front1", "front2", "front3", "rear1", "rear2", "rear3")
CALORIMETER = "calorimeter"
SLOTS = (*POSITIONS, CALORIMETER)


def _eval_require(tree, hit: Mapping[str, bool]) -> bool:
    if isinstance(tree, str):
        return hit[tree]
    values = (_eval_require(operand, hit) for operand in tree[1])
    return all(values) if tree[0] == "AND" else any(values)


def validate_require(require: object) -> None:
    """Ensure pimg's deposit.require implies all seven slots are hit."""
    if not isinstance(require, str) or not require.strip():
        raise ValueError(
            "pimg requires deposit.require to be a logic expression requiring all "
            f"seven slots ({' AND '.join(SLOTS)})"
        )
    tree = parse_require(require, SLOTS)
    allowed_missing = [
        slot
        for slot in SLOTS
        if _eval_require(tree, {name: name != slot for name in SLOTS})
    ]
    if allowed_missing:
        raise ValueError(
            f"pimg deposit.require={require!r} does not require all seven slots "
            f"(allows events missing {allowed_missing}); use 'all' or an equivalent "
            f"AND over {' AND '.join(SLOTS)}"
        )


def proton_beam_energy(source: Mapping[str, Any]) -> float:
    """Validate that `source` describes a single monoenergetic proton per event
    and return its kinetic energy [MeV].

    Accepts a `kind="beam"` source in scalar (`par_type="proton"`,
    `par_energy=200.0`) and equivalent single-element list forms
    (`par_type=["proton"]`, `par_energy=[200.0]`), refusing other kinds,
    non-proton species, multi-particle sources, and non-positive, non-finite
    or unrepresentable energies.
    """
    if not isinstance(source, Mapping):
        raise ValueError(f"pimg source must be a mapping, got {type(source).__name__}")
    if source.get("kind") != "beam":
        raise ValueError(
            f"pimg requires a beam source (kind='beam'), got kind={source.get('kind')!r}"
        )
    if source.get("nuclides") is not None:
        raise ValueError(
            "pimg requires a single monoenergetic proton beam, not a nuclide decay source"
        )
    effective: Mapping[str, Any] = source
    if "particles" in source and source["particles"] is not None:
        particles = source["particles"]
        if (
            not isinstance(particles, (list, tuple))
            or len(particles) != 1
            or not isinstance(particles[0], Mapping)
        ):
            raise ValueError(
                "pimg requires a single proton per event; multi-particle 'particles' "
                f"configuration is not supported (got {particles!r})"
            )
        effective = {**source, **particles[0]}

    if "par_type" not in effective or "par_energy" not in effective:
        raise ValueError(
            "pimg requires a proton beam source with 'par_type' and 'par_energy'"
        )
    raw_type = effective["par_type"]
    raw_energy = effective["par_energy"]
    types = list(raw_type) if isinstance(raw_type, (list, tuple)) else [raw_type]
    energies = (
        list(raw_energy) if isinstance(raw_energy, (list, tuple)) else [raw_energy]
    )
    if len(types) != 1 or len(energies) != 1:
        raise ValueError(
            "pimg requires a single-particle monoenergetic proton beam, got "
            f"par_type={raw_type!r}, par_energy={raw_energy!r}"
        )
    particle = types[0]
    energy = energies[0]
    if not isinstance(particle, str) or particle != "proton":
        raise ValueError(
            f"pimg requires a proton beam (par_type='proton'), got {particle!r}"
        )
    refused = ValueError(
        f"pimg requires a positive finite proton beam energy [MeV], got {energy!r}"
    )
    if isinstance(energy, bool) or not isinstance(energy, (int, float)):
        raise refused
    try:
        value = float(energy)
    except OverflowError:
        raise refused from None
    if not math.isfinite(value) or value <= 0.0:
        raise refused
    return value


def _validate(options, files, left_out) -> None:
    if "deposit.require" in options and "deposit.require" not in left_out:
        validate_require(options["deposit.require"])
    if "source" in files:
        proton_beam_energy(files["source"])


def _analysis(root, generation):
    from . import analysis

    analysis.collect(root, generation)


class Pimg(chain.Chain):
    name = "pimg"
    help = "Proton imaging: WEPL map of a head phantom"
    # Every slot names its reference device file directly: the command names no device.
    devices = {
        "tracker": Slot(REFERENCE, "pCT_tracker", positions=POSITIONS),
        "calorimeter": Slot(REFERENCE, "pCT_calorimeter", direct_edep=True),
    }
    application = True
    own_keys = ("reconstruction.hits", "analysis.wepl_bin", "analysis.plots")
    analysis = staticmethod(_analysis)
    validate = staticmethod(_validate)

    @classmethod
    def build(cls):
        built = super().build()
        base_reslice = built.reslice

        def reslice(options):
            if "deposit.require" in options and options["deposit.require"] is not None:
                validate_require(options["deposit.require"])
            return base_reslice(options) if base_reslice is not None else built.slices

        return replace(built, reslice=reslice)


WORKFLOW = Pimg.workflow()

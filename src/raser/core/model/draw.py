"""Figures of a material as its models describe it."""

from pathlib import Path
from typing import Any

import numpy as np

from raser.supports import figures

from .material import AVALANCHE_MODELS
from .material import Material

# The effective doping of the drift velocity figure [cm^-3], by material.
DOPING = {"Si": 1e12, "SiC": 1e14, "Diamond": 1e12}
# The temperatures of the drift velocity figure [K].
TEMPERATURES = (250, 300, 350)
# One line style per curve of a family.
STYLES = (":", "-", "--")


def drift_velocity(material, temperature_k, doping_cm3, field_v_cm):
    """The electron and hole drift velocities [cm/s] at a field [V/cm].

    material : "Si", "SiC" or "Diamond".
    temperature_k : temperature [K].
    doping_cm3 : effective doping [cm^-3].
    field_v_cm : electric field [V/cm], scalar or array.

    Returns {"electron": array, "hole": array}, each E times the mobility of
    the material's default mobility model.
    """
    field = np.asarray(field_v_cm, dtype=float)
    model = Material(material)
    return {
        name: np.array(
            [
                e * model.cal_mobility(temperature_k, doping_cm3, charge, float(e))
                for e in field.flat
            ],
            dtype=float,
        ).reshape(field.shape)
        for name, charge in (("electron", -1), ("hole", 1))
    }


def ionization_coefficients(material, temperature_k, field_v_cm):
    """The impact ionization coefficients [1/cm] of every model of a material.

    material : "Si", "SiC" or "Diamond".
    temperature_k : temperature [K].
    field_v_cm : electric field [V/cm], scalar or array.

    Returns {model: {"electron": array, "hole": array}}, one entry for every
    name in AVALANCHE_MODELS[material].
    """
    field = np.asarray(field_v_cm, dtype=float)
    coefficients = {}
    for name in AVALANCHE_MODELS[material]:
        model = Material(material, avalanche_model=name)
        coefficients[name] = {
            carrier: np.array(
                [
                    model.cal_coefficient(float(e), charge, temperature_k)
                    for e in field.flat
                ],
                dtype=float,
            ).reshape(field.shape)
            for carrier, charge in (("electron", -1), ("hole", 1))
        }
    return coefficients


def _drift_velocity_figure(material, folder):
    """Draw the drift velocity of a material into folder/drift_velocity.png."""
    field = np.logspace(2, 6, 300)
    figure, axis = figures.new()
    for temperature, style in zip(TEMPERATURES, STYLES):
        velocities = drift_velocity(material, temperature, DOPING[material], field)
        for carrier, color in (("electron", figures.ELECTRON), ("hole", figures.HOLE)):
            axis.plot(
                field,
                velocities[carrier],
                color=color,
                linestyle=style,
                label=f"{carrier} {temperature} K",
            )
    axis.set_xscale("log")
    axis.set_yscale("log")
    axis.set_xlabel(figures.label("Electric field [V/cm]"))
    axis.set_ylabel(figures.label("Drift velocity [cm/s]"))
    axis.set_title(
        f"{material}: drift velocity, {Material(material).mobility_model}, "
        f"N = {DOPING[material]:g} cm-3"
    )
    axis.legend()
    return figures.save(figure, folder, "drift_velocity")


def _ionization_figure(material, folder):
    """Draw the impact ionization coefficients of a material into
    folder/ionization_coefficient.png."""
    field = np.logspace(5, 6.5, 200)
    coefficients = ionization_coefficients(material, 300, field)
    figure, axis = figures.new()
    for number, name in enumerate(sorted(AVALANCHE_MODELS[material])):
        style = STYLES[number % len(STYLES)]
        for carrier, color in (("electron", figures.ELECTRON), ("hole", figures.HOLE)):
            axis.plot(
                field,
                np.maximum(coefficients[name][carrier], 1e-3),
                color=color,
                linestyle=style,
                label=f"{name} {carrier}",
            )
    axis.set_xscale("log")
    axis.set_yscale("log")
    axis.set_ylim(bottom=1e-1)
    axis.set_xlabel(figures.label("Electric field [V/cm]"))
    axis.set_ylabel(figures.label("Ionization coefficient", "cm-1"))
    axis.set_title(f"{material}: impact ionization, 300 K")
    axis.legend()
    return figures.save(figure, folder, "ionization_coefficient")


def draw_inputs(material: str) -> dict[str, Any]:
    """Canonical inputs that uniquely identify a `model --draw` node."""
    if material not in AVALANCHE_MODELS:
        raise ValueError(
            f"unknown material {material!r}: choose from {sorted(AVALANCHE_MODELS)}"
        )
    model = Material(material)
    return {
        "kind": "model_draw",
        "material": material,
        "mobility_model": model.mobility_model,
        "mobility_formulas": {
            carrier: formula.text for carrier, formula in sorted(model.mobility.items())
        },
        "doping_cm3": DOPING[material],
        "temperatures_k": list(TEMPERATURES),
        "avalanche_models": {
            name: {
                carrier: formula.text for carrier, formula in sorted(formulas.items())
            }
            for name, formulas in sorted(AVALANCHE_MODELS[material].items())
        },
    }


def draw(material: str, folder: str | Path) -> list[Path]:
    """Draw the drift velocity of a material, and its impact ionization
    coefficients when it has a model, into `folder`, returning the png paths."""
    if material not in AVALANCHE_MODELS:
        raise ValueError(
            f"unknown material {material!r}: choose from {sorted(AVALANCHE_MODELS)}"
        )
    destination = Path(folder)
    paths = [_drift_velocity_figure(material, destination)]
    if AVALANCHE_MODELS[material]:
        paths.append(_ionization_figure(material, destination))
    return paths

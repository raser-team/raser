"""Figures of an amplifier chain alone: the schematics of its parts and its
response to an impulse."""

import tempfile
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np

from raser.core.field.device_circuit import planar_circuit
from raser.supports import figures
from raser.supports.paths import component_path
from raser.supports.paths import refuse_in_templates

from . import schematic as schematic_module
from .circuit import named_chain
from .spice import solve

# the capacitance [pF] of an input without a device
BARE_PF = 0.001


def impulse_response(
    chain_name, capacitance_pf, dt=10e-12, bins=2000, charge=1e-15, *, chain=None
):
    """Output voltage [V] on the load of a chain for a charge put in at its
    input in the first time bin, shape (bins,).

    chain_name : the chain, as circuit.named_chain names it: the parts joined
        by "+", from the device to the load.
    capacitance_pf : capacitance [pF] from the input to ground, as that of
        the device the chain reads out.
    dt : width of a time bin [s].
    bins : number of time bins.
    charge : charge [C], injected via spice.solve as a symmetric triangular PWL
        current pulse peaking at charge / dt at the first bin centre (2 * dt
        base width, linearly rising from 0 at the preceding rest bin centre and
        falling to 0 at the second bin centre; total area = charge).
    """
    chain = named_chain(chain_name) if chain is None else chain
    circuit = planar_circuit("top", capacitance_pf * 1e-12)
    currents = np.zeros((1, bins))
    currents[0, 0] = charge / dt
    return solve(chain, ["top"], dt, currents, circuit)[0]


def schematic(chain_name, folder, *, chain=None):
    """Draw the schematics of the parts of a chain side by side, into
    folder/schematic.png, and return that path.

    chain_name : the chain, as circuit.named_chain names it: the parts joined
        by "+", from the device to the load.
    folder : where the figure is written.
    chain : optional pre-resolved chain dict returned by read_chain / named_chain
        (with element overrides applied).
    """
    parts = chain_name.split("+")
    resolved_stages: list[dict | None] = (
        [None] * len(parts)
        if chain is None
        else [*chain["stages"].values(), chain["load"]]
    )
    if len(resolved_stages) != len(parts):
        raise ValueError(
            f"chain {chain_name!r} has {len(parts)} parts, got {len(resolved_stages)}"
        )
    figure, column = figures.new(1, len(parts))
    axes = np.atleast_1d(column)
    with tempfile.TemporaryDirectory() as directory:
        for axis, part, stage in zip(axes, parts, resolved_stages):
            image = Path(directory) / f"{part}.png"
            schematic_module.draw(
                component_path("afe", f"{part}.cir"), image, stage=stage
            )
            axis.imshow(plt.imread(image))
            axis.axis("off")
    return figures.save(figure, folder, "schematic")


def impulse_responses(
    chain_name, folder, device=None, capacitance_pf=None, *, chain=None
):
    """Draw the response of a chain to a 1 fC impulse with its input bare and,
    with a device, on that device, and return the paths written.

    folder/impulse_response.png holds the bare input alone. With a device,
    folder/impulse_response_<device>.png holds the bare input and, with a
    capacitance, the input on the device.

    chain_name : the chain, as circuit.named_chain names it: the parts joined
        by "+", from the device to the load.
    folder : where the figures are written.
    device : name of the device the chain reads out.
    capacitance_pf : capacitance [pF] of the device; None for a device that
        has none, such as a three-dimensional one.
    """
    dt = 10e-12
    bare = impulse_response(chain_name, BARE_PF, dt, chain=chain)
    bare_label = f"no device ({BARE_PF} pF)"
    paths = [
        _write(
            [(bare_label, bare)],
            chain_name,
            Path(folder) / "impulse_response.png",
            dt,
        )
    ]
    if device is not None:
        curves = [(bare_label, bare)]
        if capacitance_pf is not None:
            curves.append(
                (
                    f"{device} ({capacitance_pf:.3g} pF)",
                    impulse_response(chain_name, capacitance_pf, dt, chain=chain),
                )
            )
        paths.append(
            _write(
                curves,
                chain_name,
                Path(folder) / f"impulse_response_{device}.png",
                dt,
            )
        )
    return paths


def _write(curves, chain_name, path, dt):
    """Draw curves, each its label and its voltage [V] on the bins, into path
    [png], and return path.

    The time axis reaches 1.5 times the last time a curve is above 1 % of the
    largest absolute voltage, at most the whole window; a window of zeros is
    drawn whole.
    """
    bins = curves[0][1].size
    time_ns = (np.arange(bins) + 0.5) * dt / figures.UNIT["ns"]
    figure, axis = figures.new()
    colors = figures.series(len(curves), ordered=False)
    for number, (label, voltage) in enumerate(curves):
        axis.plot(
            time_ns,
            voltage / figures.UNIT["mV"],
            color=colors[number],
            label=label,
        )
    peak = max(np.abs(voltage).max() for _, voltage in curves)
    limit_ns = time_ns[-1] + 0.5 * dt / figures.UNIT["ns"]
    if peak > 0:
        above = np.flatnonzero(
            (np.abs(np.stack([voltage for _, voltage in curves])) > 0.01 * peak).any(
                axis=0
            )
        )
        limit_ns = min(1.5 * time_ns[above[-1]], limit_ns)
    axis.set_xlim(0, limit_ns)
    axis.set_xlabel(figures.label("Time", "ns"))
    axis.set_ylabel(figures.label("Amplitude", "mV"))
    axis.set_title(f"{chain_name}: 1 fC impulse")
    axis.legend()
    for written in (path.parent, path, path.with_suffix(".pdf")):
        refuse_in_templates(written)
    path.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(path, dpi=figures.DPI, bbox_inches="tight")
    figure.savefig(path.with_suffix(".pdf"), bbox_inches="tight")
    plt.close(figure)
    return path

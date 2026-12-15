"""Figures of an amplifier chain alone: the schematics of its parts and its
response to an impulse."""

import hashlib
import os
import re
import shutil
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
from .draw_network import recover_plots
from .spice import solve

# the capacitance [pF] of an input without a device
BARE_PF = 0.001
# default 1 fC impulse response grid used by --draw impulse_response and readout runtime
IMPULSE_DT_S = 10e-12
IMPULSE_BINS = 2000
IMPULSE_CHARGE_C = 1e-15


def impulse_response(
    chain_name,
    capacitance_pf,
    dt=IMPULSE_DT_S,
    bins=IMPULSE_BINS,
    charge=IMPULSE_CHARGE_C,
    *,
    chain=None,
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


MAX_DEVICE_STEM_BYTES = 200


def device_figure_stem(device: str) -> str:
    """Single safe filename stem ``impulse_response_<token>`` inside ``plots/``.

    Normal device names (e.g. ``HPK-Si-PiN``, ``SiC_DC-RSD_strip``) stay
    verbatim; path separators, ``..``, or control characters are encoded into
    underscores, and overlong stems are truncated with a deterministic 12-hex
    SHA-256 suffix so ``<stem>.{png,pdf}`` always fits well within filesystem
    name-length limits while the plot legend keeps the original ``device``
    label."""
    text = str(device)
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
    token = re.sub(r"[^A-Za-z0-9._-]+", "_", text).strip("._")
    if not token or token in (".", "..") or ".." in token:
        token = digest
    stem = f"impulse_response_{token}"
    if len(stem.encode("utf-8")) > MAX_DEVICE_STEM_BYTES:
        prefix_budget = MAX_DEVICE_STEM_BYTES - len("impulse_response__") - len(digest)
        prefix = token[:prefix_budget].rstrip("._")
        stem = f"impulse_response_{prefix}_{digest}" if prefix else f"impulse_response_{digest}"
    if Path(stem).parts != (stem,):
        raise ValueError(f"cannot build safe filename stem for device {device!r}")
    return stem


def schematic(
    chain_name,
    folder,
    *,
    chain=None,
    stages=None,
    hints_by_part=None,
):
    """Draw the schematics of the parts of a chain side by side, into
    folder/schematic.png, and return that path.

    chain_name : the chain, as circuit.named_chain names it: the parts joined
        by "+", from the device to the load.
    folder : where the figure is written.
    chain : optional pre-resolved chain dict returned by read_chain / named_chain
        (with element overrides applied).
    stages : optional explicit sequence of pre-resolved stage dicts aligned
        with ``chain_name.split("+")`` (used for single loadless stages too).
    hints_by_part : optional sequence of pre-parsed layout hint dicts aligned
        with ``chain_name.split("+")`` so `.cir` files are never re-read from disk.
    """
    parts = chain_name.split("+")
    if stages is not None:
        resolved_stages: list[dict | None] = list(stages)
    elif chain is None:
        resolved_stages = [None] * len(parts)
    else:
        resolved_stages = [*chain["stages"].values(), chain["load"]]
    if len(resolved_stages) != len(parts):
        raise ValueError(
            f"chain {chain_name!r} has {len(parts)} parts, got {len(resolved_stages)}"
        )
    if hints_by_part is not None and len(hints_by_part) != len(parts):
        raise ValueError(
            f"chain {chain_name!r} has {len(parts)} parts, got {len(hints_by_part)} hint tables"
        )
    resolved_hints: list[dict | None] = (
        [None] * len(parts) if hints_by_part is None else list(hints_by_part)
    )
    figure, column = figures.new(1, len(parts))
    axes = np.atleast_1d(column)
    with tempfile.TemporaryDirectory() as directory:
        for axis, part, stage, hints in zip(
            axes, parts, resolved_stages, resolved_hints, strict=True
        ):
            image = Path(directory) / f"{part}.png"
            if stage is not None and hints is not None:
                schematic_module.draw(
                    None, image, stage=stage, hints=hints, title=part
                )
            else:
                schematic_module.draw(
                    component_path("afe", f"{part}.cir"),
                    image,
                    stage=stage,
                    hints=hints,
                    title=part,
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
    folder/<device_figure_stem(device)>.png holds the bare input and, with a
    capacitance, the input on the device.

    chain_name : the chain, as circuit.named_chain names it: the parts joined
        by "+", from the device to the load.
    folder : where the figures are written.
    device : name of the device the chain reads out.
    capacitance_pf : capacitance [pF] of the device; None for a device that
        has none, such as a three-dimensional one.
    """
    dt = IMPULSE_DT_S
    bare = impulse_response(
        chain_name,
        BARE_PF,
        dt,
        bins=IMPULSE_BINS,
        charge=IMPULSE_CHARGE_C,
        chain=chain,
    )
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
                    impulse_response(
                        chain_name,
                        capacitance_pf,
                        dt,
                        bins=IMPULSE_BINS,
                        charge=IMPULSE_CHARGE_C,
                        chain=chain,
                    ),
                )
            )
        paths.append(
            _write(
                curves,
                chain_name,
                Path(folder) / f"{device_figure_stem(device)}.png",
                dt,
            )
        )
    return paths


def chain_figures(mode: str, device: str | None = None) -> list[str]:
    """Expected filenames under ``plots/`` for a ``--draw`` amplifier-chain node."""
    if mode == "schematic":
        return ["schematic.png", "schematic.pdf"]
    if mode == "impulse_response":
        names = ["impulse_response.png", "impulse_response.pdf"]
        if device is not None:
            stem = device_figure_stem(device)
            names.extend([f"{stem}.png", f"{stem}.pdf"])
        return names
    raise ValueError(
        f"unsupported amplifier draw mode {mode!r}; expected 'schematic' or 'impulse_response'"
    )


def missing_figures(
    plots: str | Path, mode: str, device: str | None = None
) -> list[str]:
    """Expected filenames of ``chain_figures`` missing from ``plots``."""
    plots_dir = Path(plots)
    return [
        name
        for name in chain_figures(mode, device)
        if not (plots_dir / name).is_file()
    ]


def draw_chain_figures(
    mode: str,
    chain_name: str,
    folder: str | Path,
    device: str | None = None,
    capacitance_pf: float | None = None,
    *,
    chain=None,
    stages=None,
    hints_by_part=None,
) -> list[Path]:
    """Draw the figures for ``mode`` ('schematic' or 'impulse_response') into
    ``folder`` and return the written PNG paths."""
    out = Path(folder)
    if mode == "schematic":
        kwargs: dict[str, object] = {}
        if stages is not None:
            kwargs["stages"] = stages
        elif chain is not None:
            kwargs["chain"] = chain
        if hints_by_part is not None:
            kwargs["hints_by_part"] = hints_by_part
        return [schematic(chain_name, out, **kwargs)]
    if mode == "impulse_response":
        return (
            impulse_responses(chain_name, out, device, capacitance_pf)
            if chain is None
            else impulse_responses(
                chain_name, out, device, capacitance_pf, chain=chain
            )
        )
    raise ValueError(
        f"unsupported amplifier draw mode {mode!r}; expected 'schematic' or 'impulse_response'"
    )


def replace_plots(
    plots_dir: str | Path,
    mode: str,
    chain_name: str,
    device: str | None = None,
    capacitance_pf: float | None = None,
    *,
    chain=None,
    stages=None,
    hints_by_part=None,
) -> list[Path]:
    """Redraw all figures for ``mode`` into ``plots.part``, check completeness,
    and atomically swap it into ``plots_dir`` via ``plots.old``."""
    plots_path = Path(plots_dir)
    staging = plots_path.with_name(plots_path.name + ".part")
    retired = plots_path.with_name(plots_path.name + ".old")
    recover_plots(plots_path)
    written = draw_chain_figures(
        mode,
        chain_name,
        staging,
        device,
        capacitance_pf,
        chain=chain,
        stages=stages,
        hints_by_part=hints_by_part,
    )
    missing = missing_figures(staging, mode, device)
    if missing:
        raise RuntimeError(
            f"{staging}: {', '.join(missing)} not written; {plots_path} is kept"
        )
    moved = plots_path.exists()
    if moved:
        os.replace(plots_path, retired)
    try:
        os.replace(staging, plots_path)
    except BaseException:
        if moved:
            os.replace(retired, plots_path)
        raise
    if moved:
        shutil.rmtree(retired)
    return [plots_path / path.name for path in written]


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

"""CLI entry and 1:1 fingerprinted node management for `raser model --draw`."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import IO
from typing import cast

from raser.core.model import draw as model_draw
from raser.core.model.material import AVALANCHE_MODELS
from raser.lifecycle import nodes
from raser.supports.paths import calling_folder


def _expected_stems(material: str) -> tuple[str, ...]:
    if AVALANCHE_MODELS[material]:
        return ("drift_velocity", "ionization_coefficient")
    return ("drift_velocity",)


def _ready_model_draw(
    folder: Path, inputs: dict, stems: tuple[str, ...]
) -> list[Path] | None:
    if not folder.exists():
        return None
    if not (folder / "node.json").is_file():
        raise RuntimeError(
            f"{folder} has no node.json, it is not a complete model_draw node: "
            f"remove {folder} and run again"
        )
    record = nodes.found(folder, inputs)
    if record is None or record.get("state") != "done":
        raise RuntimeError(
            f"{folder} is not a completed model_draw node: remove {folder} and run again"
        )
    missing = [
        f"plots/{stem}{ext}"
        for stem in stems
        for ext in (".png", ".pdf")
        if not (folder / "plots" / f"{stem}{ext}").is_file()
    ]
    if missing:
        raise RuntimeError(
            f"{folder} is missing expected plot(s) {', '.join(missing)}: "
            f"remove {folder} and run again"
        )
    return [folder / "plots" / f"{stem}.png" for stem in stems]


def draw(material: str) -> list[Path]:
    """Draw the drift velocity and (when defined) impact ionization coefficients
    of `material` into `./model/<material>/plots/` via a link to its fingerprinted node."""
    from raser.lifecycle.workflow import _commit

    inputs = model_draw.draw_inputs(material)
    stems = _expected_stems(material)
    node_folder = calling_folder() / "model" / material / nodes.node_of(inputs)
    held = cast("IO[str] | None", nodes.lock(node_folder, wait=True))
    try:
        existing = _ready_model_draw(node_folder, inputs, stems)
        if existing is not None:
            plots = nodes.publish_plots(node_folder, node_folder.parent)
            return [plots / path.name for path in existing]
        part = nodes.start(node_folder, "model_draw", inputs, {"code": _commit()}, held)
        try:
            written = model_draw.draw(material, part / "plots")
        except BaseException:
            shutil.rmtree(part, ignore_errors=True)
            raise
        notes = {"plots": [path.name for path in written]}
        final = nodes.finish(part, notes=notes)
        verified = _ready_model_draw(final, inputs, stems)
        assert verified is not None
        plots = nodes.publish_plots(node_folder, node_folder.parent)
        return [plots / path.name for path in verified]
    finally:
        if held is not None:
            held.close()


def run(kwargs) -> None:
    for path in draw(kwargs["draw"]):
        print(f"raser: wrote {path}")


def register(subparsers) -> None:
    parser = subparsers.add_parser(
        "model",
        help="the material alone: --draw its drift velocity and impact ionization",
    )
    parser.add_argument(
        "--draw",
        metavar="MATERIAL",
        required=True,
        choices=sorted(AVALANCHE_MODELS),
        help="draw the drift velocity and the impact ionization coefficients of MATERIAL "
        "into ./model/<material>/plots/ of the current folder",
    )
    parser.set_defaults(_run=run)

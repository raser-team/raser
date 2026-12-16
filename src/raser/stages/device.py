"""CLI entry and 1:1 fingerprinted node management for `raser device --draw`."""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import IO
from typing import cast

from raser.core.device import draw as device_draw
from raser.core.device.build_device import Detector
from raser.core.device.build_device import device_file
from raser.lifecycle import nodes
from raser.supports import paths


def project_of(target: str) -> Path:
    """The project that holds `device_draw/<D[:12]>/` for `target`:
    for a path input, `infer_project_root(target)`; for a bare name,
    `RASER_PROJECT_PATH` if set, else `./<name>` (copying built-in template first)."""
    if paths.is_path_input(target):
        return paths.infer_project_root(target)
    if os.environ.get("RASER_PROJECT_PATH"):
        return paths.project_root().resolve()
    return paths.named_project(target, device=True)


def _ready_device_draw(folder: Path, inputs: dict) -> list[Path] | None:
    if not folder.exists():
        return None
    if not (folder / "node.json").is_file():
        raise RuntimeError(
            f"{folder} has no node.json, it is not a complete device_draw node: "
            f"remove {folder} and run again"
        )
    record = nodes.found(folder, inputs)
    if record is None or record.get("state") != "done":
        raise RuntimeError(
            f"{folder} is not a completed device_draw node: remove {folder} and run again"
        )
    stems = ("geometry", "doping")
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


def draw(device_name: str) -> list[Path]:
    """Draw the geometry and doping of `device_name` into
    `<project>/device_draw/plots/` via a link to its fingerprinted node."""
    from raser.lifecycle.workflow import _commit

    project = (
        paths.project_root().resolve()
        if os.environ.get("RASER_PROJECT_PATH")
        else project_of(device_name).resolve()
    )
    my_d = Detector(device_file(device_name).resolve())
    inputs = device_draw.draw_inputs(my_d)
    node_folder = project / "device_draw" / nodes.node_of(inputs)
    held = cast("IO[str] | None", nodes.lock(node_folder, wait=True))
    try:
        existing = _ready_device_draw(node_folder, inputs)
        if existing is not None:
            plots = nodes.publish_plots(node_folder, node_folder.parent)
            return [plots / path.name for path in existing]
        part = nodes.start(
            node_folder, "device_draw", inputs, {"code": _commit()}, held
        )
        try:
            written = device_draw.draw(my_d, part / "plots")
        except BaseException:
            shutil.rmtree(part, ignore_errors=True)
            raise
        notes = {"plots": [path.name for path in written]}
        final = nodes.finish(part, notes=notes)
        verified = _ready_device_draw(final, inputs)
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
        "device", help="the device alone: --draw its geometry and doping"
    )
    parser.add_argument(
        "--draw",
        metavar="DEVICE",
        required=True,
        help="draw the geometry, electrodes and doping of DEVICE into "
        "<project>/device_draw/plots/ (a built-in template is copied "
        "to ./<device>/ first for bare names)",
    )
    parser.set_defaults(_run=run, _project="draw", _project_of=project_of)

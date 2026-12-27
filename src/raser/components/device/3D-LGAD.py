"""Body-fitted 3D mesh CLI for the square 3D-LGAD pixel."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from raser.core.field.gmsh_mesh import generate_mesh, lgad_3d


def write(device: dict, output: Path) -> None:
    """Write and validate the 3D-LGAD MSH 2.2 mesh."""
    summary = generate_mesh(lgad_3d.filename, device, output)
    print(summary["nodes"], "nodes,", output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", type=Path, default=Path(__file__).with_suffix(".msh")
    )
    write(
        json.loads(Path(__file__).with_suffix(".json").read_text()),
        parser.parse_args().output,
    )

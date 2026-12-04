"""`raser new --from <example> <path>`: a new project, a copy of an example."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from raser.supports.paths import examples_root

# The files of a project that say what it runs; what a run writes stays behind.
SETTINGS = ("config.json", "device.json")


def settings_files(project: Path) -> list[Path]:
    """The config.json and device.json files of `project`, relative to it;
    the links of its points are not followed, the folders of its runs and
    nodes hold none of them."""
    found: list[Path] = []
    for folder, _, names in os.walk(project):
        found.extend(Path(folder, name).relative_to(project) for name in names if name in SETTINGS)
    return sorted(found)


def new(example: str, path: str | os.PathLike) -> Path:
    """Copy the settings files of examples/<example> to the new project `path`."""
    examples = examples_root()
    if examples is None:
        raise SystemExit("raser new --from: raser is installed as a package, which carries no examples/")
    source = examples / example
    if not source.is_dir():
        known = sorted(folder.name for folder in examples.iterdir() if folder.is_dir())
        raise SystemExit(f"raser new --from {example}: no {source}; the examples are {', '.join(known)}")
    target = Path(path).expanduser()
    if target.exists():
        raise SystemExit(f"raser new: {target} is there already; give the path of a new project")
    files = settings_files(source)
    if not files:
        raise SystemExit(f"raser new --from {example}: {source} holds no config.json")
    for relative in files:
        (target / relative).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / relative, target / relative)
    print(f"{target}: a new project, from {source}: {', '.join(str(relative) for relative in files)}")
    return target


def run(kwargs) -> int:
    new(kwargs["example"], kwargs["path"])
    return 0


def register(subparsers):
    parser = subparsers.add_parser("new", help="a new project, a copy of an example project")
    parser.add_argument("--from", dest="example", required=True, help="the example, a folder of examples/")
    parser.add_argument("path", help="the folder of the new project")
    parser.set_defaults(_run=run)

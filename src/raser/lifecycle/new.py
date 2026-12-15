"""`raser new --from <template> <path>`: a new project, a copy of a built-in template."""

from __future__ import annotations

import os
from pathlib import Path

from raser.supports.paths import copy_template
from raser.supports.paths import template_names


def new(template: str, path: str | os.PathLike) -> Path:
    """Copy every file of the built-in template `template` to the new project `path`."""
    known = template_names()
    if template not in known:
        raise SystemExit(f"raser new --from {template}: no such built-in template; the templates are {', '.join(known)}")
    target = Path(path).expanduser()
    try:
        copied = copy_template(template, target)
    except FileExistsError:
        copied = None
    if copied is None:
        raise SystemExit(f"raser new: {target} is there already; give the path of a new project")
    print(
        f"{target}: a new project, from the built-in template {template}: "
        f"{', '.join(str(relative) for relative in copied)}"
    )
    return target


def run(kwargs) -> int:
    new(kwargs["template"], kwargs["path"])
    return 0


def register(subparsers):
    parser = subparsers.add_parser("new", help="a new project, a copy of a built-in template")
    parser.add_argument("--from", dest="template", required=True, help="the built-in template")
    parser.add_argument("path", help="the folder of the new project")
    parser.set_defaults(_run=run)

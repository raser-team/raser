"""In-project output paths and directory creation."""

from __future__ import annotations

from pathlib import Path

from raser.supports.paths import module_work_path


def _relative_parts(parts) -> tuple[str, ...]:
    values = tuple(str(part) for part in parts)
    for value in values:
        path = Path(value)
        if path.is_absolute() or ".." in path.parts:
            raise ValueError(f"Output label must remain inside the project: {value}")
    return values


def output(current_file_path, *label):
    """Legacy module-owned output directory."""
    path = module_work_path(current_file_path, *_relative_parts(label))
    create_path(path)
    return str(path.resolve())


def create_path(path):
    destination = Path(path)
    destination.mkdir(parents=True, exist_ok=True)
    return destination

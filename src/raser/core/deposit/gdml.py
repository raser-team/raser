"""GDML inputs shared by planning and geometry construction, without Geant4."""

import hashlib
from pathlib import Path

from raser.supports.components import config_path
from raser.supports.paths import component_path


def _resolve_gdml_path(path_text: str) -> Path:
    if not isinstance(path_text, str) or not path_text.strip():
        raise ValueError("g4setup is missing gdml.file")
    path = Path(path_text)
    if path.is_absolute() or "/" in path_text:
        return config_path(path_text).absolute()
    return component_path("g4setup", path_text).absolute()


def read_gdml(gdml: dict) -> tuple[Path, bytes, str]:
    """Read the selected file once and check any planned digest against those bytes."""
    if not isinstance(gdml, dict):
        raise ValueError("g4setup is missing gdml.file")
    try:
        path = _resolve_gdml_path(gdml.get("file", ""))
        raw = path.read_bytes()
    except FileNotFoundError:
        raise
    except OSError as error:
        raise ValueError(
            f"Cannot read GDML file {gdml.get('file')!r}: {error}"
        ) from error
    digest = hashlib.sha256(raw).hexdigest()
    if "sha256" in gdml and gdml["sha256"] != digest:
        raise ValueError(
            f"GDML SHA-256 mismatch for {path}: expected {gdml['sha256']}, got {digest}"
        )
    return path, raw, digest

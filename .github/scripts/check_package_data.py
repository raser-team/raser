#!/usr/bin/env python3
"""Build wheel and sdist and verify all package data files and entry points."""

from __future__ import annotations

import argparse
import configparser
import importlib.util
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import zipfile
from pathlib import Path

IGNORED_DIRS = {"__pycache__"}
IGNORED_NAMES = {".DS_Store"}
IGNORED_SUFFIXES = (".py", ".pyc", ".pyo")


def _expected_data_files(root: Path) -> set[str]:
    src = root / "src"
    expected: set[str] = set()
    for package in ("raser", "raser_bench", "raser_app"):
        pkg_root = src / package
        if not pkg_root.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(pkg_root):
            dirnames[:] = [
                name
                for name in dirnames
                if name not in IGNORED_DIRS and not name.endswith(".egg-info")
            ]
            for filename in filenames:
                if filename in IGNORED_NAMES or filename.endswith(IGNORED_SUFFIXES):
                    continue
                rel = Path(dirpath, filename).relative_to(src).as_posix()
                expected.add(rel)
    return expected


def _build_distributions(root: Path, out_dir: Path, cache_dir: Path) -> tuple[Path, Path]:
    egg_info = root / "src" / "raser.egg-info"
    existed_before = egg_info.exists()

    cmd = [
        "uv",
        "build",
        "--python",
        sys.executable,
        "--wheel",
        "--sdist",
        "--out-dir",
        str(out_dir),
    ]
    has_build_deps = (
        importlib.util.find_spec("setuptools") is not None
        and importlib.util.find_spec("wheel") is not None
    )
    if has_build_deps:
        cmd.insert(2, "--no-build-isolation")

    env = dict(os.environ)
    env.setdefault("UV_CACHE_DIR", str(cache_dir))

    try:
        completed = subprocess.run(cmd, cwd=root, env=env, check=False)
        if completed.returncode != 0:
            raise SystemExit(f"uv build failed with exit code {completed.returncode}")
    finally:
        if not existed_before and egg_info.exists():
            shutil.rmtree(egg_info)

    wheels = sorted(out_dir.glob("*.whl"))
    sdists = sorted(out_dir.glob("*.tar.gz"))
    if len(wheels) != 1 or len(sdists) != 1:
        raise SystemExit(
            f"expected 1 wheel and 1 sdist in {out_dir}, got wheels={wheels}, sdists={sdists}"
        )
    return wheels[0], sdists[0]


def _check_wheel(wheel_path: Path, expected: set[str], pyproject: dict) -> list[str]:
    errors: list[str] = []
    with zipfile.ZipFile(wheel_path) as zf:
        names = set(zf.namelist())
        missing = sorted(expected - names)
        for path in missing:
            errors.append(f"wheel {wheel_path.name} missing data file: {path}")

        ep_files = [n for n in names if n.endswith(".dist-info/entry_points.txt")]
        if len(ep_files) != 1:
            errors.append(f"wheel {wheel_path.name} expected 1 entry_points.txt, got {ep_files}")
            return errors

        parser = configparser.ConfigParser()
        parser.optionxform = str  # type: ignore[assignment]
        parser.read_string(zf.read(ep_files[0]).decode("utf-8"))

        project = pyproject["project"]
        expected_groups: dict[str, dict[str, str]] = {}
        if project.get("scripts"):
            expected_groups["console_scripts"] = dict(project["scripts"])
        for group, entries in project.get("entry-points", {}).items():
            expected_groups[group] = dict(entries)

        actual_groups = {
            section: dict(parser.items(section)) for section in parser.sections()
        }
        for group in sorted(set(expected_groups) | set(actual_groups)):
            exp_map = expected_groups.get(group)
            act_map = actual_groups.get(group)
            if exp_map != act_map:
                errors.append(
                    f"wheel entry_points[{group!r}] mismatch: actual={act_map!r}, expected={exp_map!r}"
                )
    return errors


def _check_sdist(sdist_path: Path, expected: set[str]) -> list[str]:
    errors: list[str] = []
    with tarfile.open(sdist_path, "r:gz") as tf:
        members = {m.name for m in tf.getmembers() if m.isfile()}
    stripped = {name.split("/", 1)[1] for name in members if "/" in name}
    expected_sdist = {f"src/{rel}" for rel in expected}
    for path in sorted(expected_sdist - stripped):
        errors.append(f"sdist {sdist_path.name} missing data file: {path}")
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--wheel", type=Path, default=None)
    parser.add_argument("--sdist", type=Path, default=None)
    args = parser.parse_args(argv)

    root = args.root.resolve()
    pyproject = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    expected = _expected_data_files(root)
    if not expected:
        raise SystemExit("no package data files discovered under src/")
    templates = sorted(
        rel
        for rel in expected
        if rel.startswith("raser/templates/") and rel.endswith("/config.json")
    )
    if not templates:
        raise SystemExit("no raser/templates/**/config.json discovered under src/")

    with tempfile.TemporaryDirectory(prefix="raser-pkg-check-") as tmp:
        tmp_path = Path(tmp)
        if args.wheel is not None and args.sdist is not None:
            wheel_path, sdist_path = args.wheel, args.sdist
        else:
            wheel_path, sdist_path = _build_distributions(
                root, tmp_path / "dist", tmp_path / "uv-cache"
            )

        errors = _check_wheel(wheel_path, expected, pyproject)
        errors.extend(_check_sdist(sdist_path, expected))

    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        print(f"Package-data check failed with {len(errors)} error(s).", file=sys.stderr)
        return 1

    print(
        f"Package-data check passed ({len(expected)} data files verified in wheel and sdist, "
        f"{len(templates)} of them raser/templates/**/config.json; entry points OK)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

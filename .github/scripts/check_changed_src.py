#!/usr/bin/env python3
"""Run ruff or mypy incrementally on Python files changed under src/."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

ZERO_SHA = "0" * 40


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        capture_output=True,
        text=True,
        check=False,
    )


def _commit_exists(ref: str) -> bool:
    if not ref or ref == ZERO_SHA:
        return False
    return _git("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").returncode == 0


def _resolve_base(base: str | None) -> str | None:
    if base and _commit_exists(base):
        return base
    if _commit_exists("HEAD~1"):
        return "HEAD~1"
    return None


def _changed_src_python_files(base: str, head: str) -> list[str]:
    merge_base = _git("merge-base", base, head)
    diff_base = merge_base.stdout.strip() if merge_base.returncode == 0 else base
    diff = _git("diff", "--name-only", "--diff-filter=ACMR", diff_base, head, "--", "src/")
    if diff.returncode != 0:
        raise SystemExit(f"git diff failed: {diff.stderr.strip()}")
    return sorted(
        line.strip()
        for line in diff.stdout.splitlines()
        if line.strip().endswith(".py") and Path(line.strip()).is_file()
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tool", choices=("ruff", "mypy"))
    parser.add_argument("--base", default="")
    parser.add_argument("--head", default="HEAD")
    args = parser.parse_args(argv)

    base = _resolve_base(args.base.strip())
    if base is None:
        print("No base commit available; skipping incremental src/ check.")
        return 0

    files = _changed_src_python_files(base, args.head)
    if not files:
        print(f"No changed Python files under src/ ({base[:12]}..{args.head}).")
        return 0

    print(f"Running {args.tool} on {len(files)} changed src/ file(s):")
    for path in files:
        print(f"  {path}")

    env = dict(os.environ)
    if args.tool == "ruff":
        command = [sys.executable, "-m", "ruff", "check", *files]
    else:
        existing_mypypath = env.get("MYPYPATH", "")
        env["MYPYPATH"] = (
            f"src{os.pathsep}{existing_mypypath}" if existing_mypypath else "src"
        )
        command = [sys.executable, "-m", "mypy", "--follow-imports=silent", *files]

    completed = subprocess.run(command, env=env, check=False)
    return completed.returncode


if __name__ == "__main__":
    raise SystemExit(main())

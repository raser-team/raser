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
        env={
            **os.environ,
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
        },
        check=False,
    )


def _commit_exists(ref: str) -> bool:
    if not ref or ref == ZERO_SHA:
        return False
    return _git("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").returncode == 0


def _split_nul(text: str) -> list[str]:
    return [item for item in text.split("\0") if item]


def _all_src_python_files() -> list[str]:
    listed = _git("ls-files", "-z", "--", "src/")
    if listed.returncode != 0:
        raise SystemExit(f"git ls-files failed: {listed.stderr.strip()}")
    return sorted(
        path for path in _split_nul(listed.stdout) if path.endswith(".py") and Path(path).is_file()
    )


def _resolve_diff_base(base: str, head: str, event: str) -> str:
    if event != "pull_request":
        return base
    parents = _git("rev-list", "--parents", "-n", "1", head)
    if parents.returncode == 0:
        parts = parents.stdout.strip().split()
        if (
            len(parts) == 3
            and _git("merge-base", "--is-ancestor", base, parts[1]).returncode == 0
        ):
            return parts[1]
    merge_base = _git("merge-base", base, head)
    return merge_base.stdout.strip() if merge_base.returncode == 0 else base


def _changed_src_python_files(base: str, head: str, event: str) -> list[str]:
    diff_base = _resolve_diff_base(base, head, event)
    diff = _git(
        "diff",
        "-z",
        "--name-only",
        "--diff-filter=ACMR",
        diff_base,
        head,
        "--",
        "src/",
    )
    if diff.returncode != 0:
        raise SystemExit(f"git diff failed: {diff.stderr.strip()}")
    return sorted(
        path for path in _split_nul(diff.stdout) if path.endswith(".py") and Path(path).is_file()
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tool", choices=("ruff", "mypy"))
    parser.add_argument("--base", default="")
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--event", choices=("pull_request", "push"), default="pull_request")
    args = parser.parse_args(argv)

    raw_base = args.base.strip()
    if raw_base == ZERO_SHA:
        files = _all_src_python_files()
        range_label = f"all src/ at {args.head} (zero base SHA)"
    elif raw_base:
        if not _commit_exists(raw_base):
            raise SystemExit(f"base commit {raw_base!r} cannot be resolved")
        files = _changed_src_python_files(raw_base, args.head, args.event)
        range_label = f"{raw_base[:12]}..{args.head}"
    elif _commit_exists("HEAD~1"):
        files = _changed_src_python_files("HEAD~1", args.head, args.event)
        range_label = f"HEAD~1..{args.head}"
    else:
        files = _all_src_python_files()
        range_label = f"all src/ at {args.head} (no parent commit)"

    if not files:
        print(f"No changed Python files under src/ ({range_label}).")
        return 0

    print(f"Running {args.tool} on {len(files)} changed src/ file(s) ({range_label}):")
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

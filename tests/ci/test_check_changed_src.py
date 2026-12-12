from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT_PATH = Path(__file__).parents[2] / ".github" / "scripts" / "check_changed_src.py"
ZERO_SHA = "0" * 40


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_changed_src", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def _init_diverged_repo(tmp_path: Path) -> tuple[Path, str, str, str]:
    """Create M0 -> main(M1: broken unrelated src/) and M0 -> pr(P1: clean src/)."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "user.email", "test@example.com")

    src_dir = repo / "src" / "raser"
    src_dir.mkdir(parents=True)
    (src_dir / "base.py").write_text("BASE = 1\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial")
    m0 = _git(repo, "rev-parse", "HEAD")

    _git(repo, "checkout", "-b", "pr-branch")
    (src_dir / "pr_clean.py").write_text("VALUE: int = 1\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "pr change")
    p1 = _git(repo, "rev-parse", "HEAD")

    _git(repo, "checkout", "main")
    (src_dir / "unrelated_main.py").write_text(
        "import os\nOTHER = 2\n", encoding="utf-8"
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "unrelated main change")
    m1 = _git(repo, "rev-parse", "HEAD")
    return repo, m0, m1, p1


def test_pull_request_merge_preview_excludes_unrelated_main_commits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, m0, m1, p1 = _init_diverged_repo(tmp_path)
    _git(repo, "checkout", "--detach", m1)
    _git(repo, "merge", "--no-ff", "-m", "Merge pr-branch into main", p1)

    mod = _load_script()
    monkeypatch.chdir(repo)
    assert mod._changed_src_python_files(m0, "HEAD", "pull_request") == [
        "src/raser/pr_clean.py"
    ]

    result = subprocess.run(
        [
            sys.executable,
            str(SCRIPT_PATH),
            "ruff",
            "--event",
            "pull_request",
            "--base",
            m0,
        ],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "src/raser/pr_clean.py" in result.stdout
    assert "src/raser/unrelated_main.py" not in result.stdout


def test_pull_request_non_merge_branch_uses_merge_base(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, _m0, m1, p1 = _init_diverged_repo(tmp_path)
    _git(repo, "checkout", p1)

    mod = _load_script()
    monkeypatch.chdir(repo)
    assert mod._changed_src_python_files(m1, "HEAD", "pull_request") == [
        "src/raser/pr_clean.py"
    ]


def test_pull_request_branch_merging_main_falls_back_to_merge_base(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, _m0, m1, p1 = _init_diverged_repo(tmp_path)
    _git(repo, "checkout", p1)
    _git(repo, "merge", "--no-ff", "-m", "Merge main into pr-branch", m1)

    mod = _load_script()
    monkeypatch.chdir(repo)
    assert mod._changed_src_python_files(m1, "HEAD", "pull_request") == [
        "src/raser/pr_clean.py"
    ]


def test_push_event_preserves_explicit_base_range_on_merge_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, m0, m1, p1 = _init_diverged_repo(tmp_path)
    _git(repo, "checkout", "--detach", m1)
    _git(repo, "merge", "--no-ff", "-m", "Merge pr-branch into main", p1)

    mod = _load_script()
    monkeypatch.chdir(repo)
    assert mod._changed_src_python_files(m0, "HEAD", "push") == [
        "src/raser/pr_clean.py",
        "src/raser/unrelated_main.py",
    ]


def test_zero_sha_checks_all_src_python_files(tmp_path: Path) -> None:
    repo, _m0, _m1, p1 = _init_diverged_repo(tmp_path)
    _git(repo, "checkout", p1)

    result = subprocess.run(
        [
            sys.executable,
            str(SCRIPT_PATH),
            "ruff",
            "--event",
            "push",
            "--base",
            ZERO_SHA,
        ],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "src/raser/base.py" in result.stdout
    assert "src/raser/pr_clean.py" in result.stdout

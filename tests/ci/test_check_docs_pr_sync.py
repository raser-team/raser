from __future__ import annotations

import subprocess
import sys
from pathlib import Path

SCRIPT_PATH = Path(__file__).parents[2] / ".github" / "scripts" / "check_docs.py"


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def _init_repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "user.email", "test@example.com")
    (repo / "README.md").write_text("# demo\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial")
    return repo, _git(repo, "rev-parse", "HEAD")


def _run_pr_sync(
    repo: Path, base: str, pr_body: str = ""
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            str(SCRIPT_PATH),
            "--pr-sync-only",
            "--base",
            base,
            "--pr-body",
            pr_body,
        ],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )


def test_pr_sync_merge_preview_ignores_unrelated_main_src_changes(
    tmp_path: Path,
) -> None:
    repo, m0 = _init_repo(tmp_path)

    _git(repo, "checkout", "-b", "pr-tests")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_demo.py").write_text("assert True\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "pr: tests only")
    pr_tip = _git(repo, "rev-parse", "HEAD")

    _git(repo, "checkout", "main")
    (repo / "src" / "raser").mkdir(parents=True)
    (repo / "src" / "raser" / "main_only.py").write_text("X = 1\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "main: unrelated src")
    m1 = _git(repo, "rev-parse", "HEAD")

    _git(repo, "checkout", "--detach", m1)
    _git(repo, "merge", "--no-ff", "-m", "Merge pr-tests into main", pr_tip)

    result = _run_pr_sync(repo, m0)
    assert result.returncode == 0, result.stdout + result.stderr


def test_pr_sync_merge_preview_ignores_unrelated_main_docs_changes(
    tmp_path: Path,
) -> None:
    repo, m0 = _init_repo(tmp_path)

    _git(repo, "checkout", "-b", "pr-src")
    (repo / "src" / "raser").mkdir(parents=True)
    (repo / "src" / "raser" / "pr_feature.py").write_text("X = 1\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "pr: src without docs")
    pr_tip = _git(repo, "rev-parse", "HEAD")

    _git(repo, "checkout", "main")
    (repo / "docs" / "cn").mkdir(parents=True)
    (repo / "docs" / "cn" / "other.md").write_text("# other\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "main: unrelated docs")
    m1 = _git(repo, "rev-parse", "HEAD")

    _git(repo, "checkout", "--detach", m1)
    _git(repo, "merge", "--no-ff", "-m", "Merge pr-src into main", pr_tip)

    result = _run_pr_sync(repo, m0)
    assert result.returncode == 1
    assert "src/raser/pr_feature.py" in result.stderr


def test_pr_sync_non_merge_branch_still_detects_missing_docs(tmp_path: Path) -> None:
    repo, _m0 = _init_repo(tmp_path)

    _git(repo, "checkout", "-b", "pr-src")
    (repo / "src" / "raser").mkdir(parents=True)
    (repo / "src" / "raser" / "pr_feature.py").write_text("X = 1\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "pr: src without docs")
    pr_tip = _git(repo, "rev-parse", "HEAD")

    _git(repo, "checkout", "main")
    (repo / "docs" / "cn").mkdir(parents=True)
    (repo / "docs" / "cn" / "other.md").write_text("# other\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "main: unrelated docs")
    m1 = _git(repo, "rev-parse", "HEAD")

    _git(repo, "checkout", pr_tip)
    result = _run_pr_sync(repo, m1)
    assert result.returncode == 1
    assert "src/raser/pr_feature.py" in result.stderr

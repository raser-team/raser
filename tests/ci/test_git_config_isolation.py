from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

CI_TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = CI_TESTS_DIR.parents[1]
SCRIPTS_DIR = REPO_ROOT / ".github" / "scripts"


def _write_hostile_gitconfig(path: Path) -> Path:
    gitconfig = path / "hostile.gitconfig"
    gitconfig.write_text(
        "[commit]\n"
        "\tgpgsign = true\n"
        "[gpg]\n"
        "\tprogram = /nonexistent/gpg\n"
        "[core]\n"
        "\thooksPath = /nonexistent/hooks\n"
        "\tfsmonitor = /nonexistent/fsmonitor\n"
        "[diff]\n"
        "\talgorithm = bogus\n",
        encoding="utf-8",
    )
    return gitconfig


def _hostile_env(gitconfig: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["GIT_CONFIG_GLOBAL"] = str(gitconfig)
    env.pop("GIT_CONFIG_NOSYSTEM", None)
    return env


def test_ci_tests_ignore_hostile_global_git_config(tmp_path: Path) -> None:
    gitconfig = _write_hostile_gitconfig(tmp_path)
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            str(CI_TESTS_DIR / "test_check_changed_src.py"),
            str(CI_TESTS_DIR / "test_check_docs_pr_sync.py"),
            "-k",
            "test_zero_sha_checks_all_src_python_files or "
            "test_pr_sync_merge_preview_ignores_unrelated_main_src_changes",
        ],
        cwd=REPO_ROOT,
        env=_hostile_env(gitconfig),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_ci_scripts_ignore_hostile_global_git_config(tmp_path: Path) -> None:
    gitconfig = _write_hostile_gitconfig(tmp_path)
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args: str) -> str:
        completed = subprocess.run(
            ["git", *args],
            cwd=repo,
            check=True,
            capture_output=True,
            text=True,
        )
        return completed.stdout.strip()

    git("init", "-b", "main")
    git("config", "user.name", "Test User")
    git("config", "user.email", "test@example.com")
    src_dir = repo / "src" / "raser"
    src_dir.mkdir(parents=True)
    (src_dir / "base.py").write_text("BASE = 1\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "initial")
    base_sha = git("rev-parse", "HEAD")

    (src_dir / "feature.py").write_text("FEATURE = 1\n", encoding="utf-8")
    docs_dir = repo / "docs" / "cn"
    docs_dir.mkdir(parents=True)
    (docs_dir / "feature.md").write_text("# feature\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "feature and docs")

    hostile = _hostile_env(gitconfig)
    changed_src = subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "check_changed_src.py"),
            "ruff",
            "--event",
            "push",
            "--base",
            base_sha,
        ],
        cwd=repo,
        env=hostile,
        capture_output=True,
        text=True,
        check=False,
    )
    assert changed_src.returncode == 0, changed_src.stdout + changed_src.stderr
    assert "src/raser/feature.py" in changed_src.stdout

    docs_sync = subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "check_docs.py"),
            "--pr-sync-only",
            "--base",
            base_sha,
            "--pr-body",
            "",
        ],
        cwd=repo,
        env=hostile,
        capture_output=True,
        text=True,
        check=False,
    )
    assert docs_sync.returncode == 0, docs_sync.stdout + docs_sync.stderr

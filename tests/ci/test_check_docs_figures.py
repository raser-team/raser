from __future__ import annotations

import subprocess
import sys
from pathlib import Path

SCRIPT_PATH = Path(__file__).parents[2] / ".github" / "scripts" / "check_docs.py"
FIGURE_LINK = "![IV](../../images/field/iv.png)\n"


def _write_pages(root: Path) -> None:
    for lang in ("cn", "en"):
        page = root / "docs" / lang / "stages" / "field.md"
        page.parent.mkdir(parents=True)
        page.write_text(f"# field\n\n{FIGURE_LINK}", encoding="utf-8")


def _run(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT_PATH), "--root", str(root)],
        capture_output=True,
        text=True,
        check=False,
    )


def test_missing_figure_fails_without_images_folder(tmp_path: Path) -> None:
    _write_pages(tmp_path)

    result = _run(tmp_path)

    assert result.returncode == 1
    assert "missing figure in docs/cn/stages/field.md" in result.stderr
    assert "missing figure in docs/en/stages/field.md" in result.stderr


def test_missing_figure_fails_beside_other_figures(tmp_path: Path) -> None:
    _write_pages(tmp_path)
    other = tmp_path / "docs" / "images" / "field" / "cv.png"
    other.parent.mkdir(parents=True)
    other.write_bytes(b"png")

    result = _run(tmp_path)

    assert result.returncode == 1
    for lang in ("cn", "en"):
        diagnostic = f"missing figure in docs/{lang}/stages/field.md: ../../images/field/iv.png -> docs/images/field/iv.png"
        assert diagnostic in result.stderr


def test_present_figure_passes(tmp_path: Path) -> None:
    _write_pages(tmp_path)
    figure = tmp_path / "docs" / "images" / "field" / "iv.png"
    figure.parent.mkdir(parents=True)
    figure.write_bytes(b"png")

    result = _run(tmp_path)

    assert result.returncode == 0, result.stderr

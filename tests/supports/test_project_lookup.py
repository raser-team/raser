from __future__ import annotations

from pathlib import Path

import pytest

from raser.supports import paths


def test_a_project_named_by_its_name_is_taken_from_work_then_examples_then_the_current_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Red if the name is looked up in work/ alone, or in another order.
    work, examples, here = tmp_path / "work", tmp_path / "examples", tmp_path / "here"
    monkeypatch.setenv("RASER_WORK_PATH", str(work))
    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)
    monkeypatch.setattr(paths, "examples_root", lambda: examples)
    here.mkdir()
    monkeypatch.chdir(here)

    (here / "HPK-Si-PiN").mkdir()
    assert paths.infer_project_root("HPK-Si-PiN") == here / "HPK-Si-PiN"
    (examples / "HPK-Si-PiN").mkdir(parents=True)
    assert paths.infer_project_root("HPK-Si-PiN") == examples / "HPK-Si-PiN"
    (work / "HPK-Si-PiN").mkdir(parents=True)
    assert paths.infer_project_root("HPK-Si-PiN") == work / "HPK-Si-PiN"
    # A name that no project has: work/<name>, where its first run makes it.
    assert paths.infer_project_root("NJU-PiN") == work / "NJU-PiN"


@pytest.mark.parametrize(
    ("written", "is_path"),
    [
        ("HPK-Si-PiN", False),
        ("./HPK-Si-PiN", True),
        ("../HPK-Si-PiN", True),
        ("HPK-Si-PiN/", True),
        ("work/HPK-Si-PiN", True),
        ("/tmp/HPK-Si-PiN", True),
        ("HPK-Si-PiN.json", True),
        ("..", True),
        (".", True),
    ],
)
def test_a_name_written_as_a_path_is_told_from_a_bare_name(written: str, is_path: bool) -> None:
    # Red if ./ or a closing / is dropped, as Path drops them, before the test.
    assert paths.is_path_input(written) is is_path

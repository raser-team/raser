"""`raser field` takes no `-noise` option: the DEVSIM field solve has none."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from raser.cli.raser import main
from raser.lifecycle import workflow

DEVICE = "HPK-Si-PiN"


@pytest.fixture
def work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """work/ of raser, a folder to run in, and no RASER_PROJECT_PATH: the
    command finds the project itself."""
    root = tmp_path / "work"
    here = tmp_path / "here"
    here.mkdir()
    monkeypatch.chdir(here)
    root.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(root)
    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)
    monkeypatch.delenv("RASER_COMPONENT_PATH", raising=False)
    monkeypatch.setattr(workflow, "_commit", lambda: "abc")
    return root


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """The folders of the jobs the command starts, instead of running them."""
    seen: list[Path] = []

    def start(flow: Any, kwargs: Any, folder: Any, left: Any, alone: Any) -> None:
        seen.append(Path(folder))

    monkeypatch.setattr(workflow, "_start", start)
    return seen


def test_the_field_command_rejects_noise_and_still_takes_iv(
    work: Path, started: list[Path], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as caught:
        main(["field", DEVICE, "-noise"])
    assert caught.value.code == 2
    assert "unrecognized arguments: -noise" in capsys.readouterr().err
    assert started == []

    assert main(["field", DEVICE, "-iv"]) == 0
    assert len(started) == 1

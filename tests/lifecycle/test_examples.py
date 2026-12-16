from __future__ import annotations

import json
from pathlib import Path

import pytest

from raser.cli.raser import build_parser
from raser.core.analysis.resolution import MINIMUM_EVENTS
from raser.lifecycle.workflow import WORKFLOWS
from raser.lifecycle.workflow import read_config
from raser.lifecycle.workflow import written_config

EXAMPLES = Path(__file__).resolve().parents[2] / "src" / "raser" / "templates"


def _configs() -> list[Path]:
    return sorted(EXAMPLES.rglob("config.json"))


def _id(path: Path) -> str:
    return str(path.relative_to(EXAMPLES))


@pytest.fixture(scope="module")
def workflows() -> dict:
    """The workflows of every command, as the parser registers them."""
    build_parser()
    return WORKFLOWS


# Deliberate mistake that turns this red: delete one key from one example config.
@pytest.mark.parametrize("path", _configs(), ids=_id)
def test_every_example_config_reads_with_its_workflow(
    path: Path, workflows: dict
) -> None:
    raw = json.loads(path.read_text(encoding="utf-8"))
    workflow = workflows[raw["workflow"]]
    read = read_config(workflow, path.parent)

    if workflow.sections:
        assert written_config(workflow, read) == raw
    else:
        assert set(read.get("set", {})) | set(read.get("scan", {})) == set(
            workflow.keys
        )


def test_bmos_template_records_enough_events_and_draws_stage_samples() -> None:
    config = json.loads((EXAMPLES / "bmos" / "config.json").read_text(encoding="utf-8"))
    assert config["deposit"]["events_per_job"] >= MINIMUM_EVENTS
    assert config["deposit"]["plots"] >= 1
    assert config["current"]["plots"] >= 1
    assert config["digitizer"]["plots"] >= 1

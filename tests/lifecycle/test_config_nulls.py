"""A setting a slice reads that is null, where its page gives null no meaning.

Every command reads the settings of config.json before it makes a point: a
setting it needs and that its section lacks is told by its full address, and
no job is started. Those whose page gives null a meaning pass.
"""

from __future__ import annotations

import argparse
import importlib
import json
import re
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from raser.lifecycle import workflow
from raser.lifecycle.slices import Shared
from raser.lifecycle.workflow import execute
from raser.stages import field
from raser_bench.signal import WORKFLOW as SIGNAL

# The settings whose page gives null no meaning: null in config.json is a key
# the sections lack, told by its "section.key".
CHAIN_NULLS = (
    "field.mode",
    "readout.amplifier",
    "current.plots",
    "digitizer.plots",
    "reconstruction.threshold",
    "reconstruction.amplitude_threshold",
    "reconstruction.fractions",
    "deposit.fano",
    "deposit.plots",
    "deposit.generated_limit",
)


@pytest.fixture
def chain_experiment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, signal_config) -> dict[str, Any]:
    """A signal experiment in sections whose slices only note that they ran, and
    a field that is ready: a command that got its settings starts its jobs."""
    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path / "dev"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(workflow, "_commit", lambda: "abc")
    monkeypatch.setattr(workflow, "device_json", lambda name: {"det_name": name, "bias": {"voltage": 200.0}})
    monkeypatch.setitem(sys.modules, "raser.core.seeding", SimpleNamespace(seed_generators=lambda seed: None))
    node = tmp_path / "fields" / "field" / "nodes" / "aaaaaaaaaaaa"
    node.mkdir(parents=True)
    ready = Shared(ready=lambda options, files: node, start=lambda kwargs, options, files: None)
    pieces = tuple(
        replace(piece, run=lambda options, name=piece.name: None, shared=ready if piece.shared else None)
        for piece in SIGNAL.slices
    )
    flow = replace(SIGNAL, slices=pieces, analysis=None)
    signal_config(tmp_path / "dev" / "signal", "dev")
    return {"workflow": flow, "root": tmp_path / "dev" / "signal"}


@pytest.fixture
def telescope(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[workflow.Workflow, Path]:
    """The telescope of taichu_v1, an experiment without sections, in a folder
    of its own."""
    telescope_command = importlib.import_module("raser_bench.telescope")
    parser = argparse.ArgumentParser()
    telescope_command.register(parser.add_subparsers())
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(workflow, "_commit", lambda: "abc")
    return workflow.WORKFLOWS["telescope taichu_v1"], tmp_path


def _kwargs(**given: Any) -> dict[str, Any]:
    kwargs: dict[str, Any] = {"det_name": "dev", "jobs": None, "batch": False, "mem": 1, "seed": 1}
    kwargs.update(dry_run=False, set=[], scan=[], same_seeds=False, _entry_command_prefix=("signal",))
    return {**kwargs, **given}


def _no_job(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    started: list[Any] = []
    monkeypatch.setattr(workflow, "_start", lambda *args, **kwargs: started.append(args))
    return started


# Deliberate mistake that turns this red: current.plots put in the nullable list.
@pytest.mark.parametrize("key", CHAIN_NULLS)
def test_a_null_setting_whose_page_gives_null_no_meaning_is_told_before_a_job(
    key: str,
    chain_experiment: dict[str, Any],
    signal_config,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started = _no_job(monkeypatch)
    signal_config(chain_experiment["root"], "dev", **{key: None})

    with pytest.raises(ValueError, match=re.escape(f"config.json has no {key}")):
        execute(chain_experiment["workflow"], _kwargs())

    assert started == []


@pytest.mark.parametrize("key", ["events_per_job", "mode"])
def test_a_null_setting_of_a_workflow_without_sections_is_told_by_its_name(
    key: str,
    telescope: tuple[workflow.Workflow, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    flow, folder = telescope
    settings = {"events_per_job": 100, "mode": "full", key: None}
    (folder / "config.json").write_text(
        json.dumps({"workflow": "telescope taichu_v1", "set": settings, "scan": {}})
    )
    started = _no_job(monkeypatch)

    with pytest.raises(ValueError, match=re.escape(f"config.json has no {key}")):
        execute(flow, _kwargs())

    assert started == []


# Deliberate mistake that turns this red: the nullable list emptied.
@pytest.mark.parametrize("key", ["field.voltage", "deposit.edep_min", "trigger.device"])
def test_a_null_setting_whose_page_gives_null_a_meaning_passes(
    key: str,
    chain_experiment: dict[str, Any],
    signal_config,
) -> None:
    signal_config(chain_experiment["root"], "dev", **{key: None})

    execute(chain_experiment["workflow"], _kwargs(dry_run=True))


def test_a_null_voltage_takes_the_bias_of_the_device_file(
    chain_experiment: dict[str, Any],
    signal_config,
) -> None:
    signal_config(chain_experiment["root"], "dev", **{"field.voltage": None})
    settings = workflow.read_config(chain_experiment["workflow"], chain_experiment["root"])["set"]

    options, _ = workflow._point(chain_experiment["workflow"], _kwargs(), settings)

    assert options["field.voltage"] == pytest.approx(200.0, abs=0)


# Deliberate mistake that turns this red: the point check skips field.mode.
def test_a_null_mode_is_told_before_the_field_settings_are_fingerprinted(
    chain_experiment: dict[str, Any],
    signal_config,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fingerprinted: list[Any] = []

    def fingerprint(options: dict[str, Any], device: dict[str, Any]) -> dict[str, Any]:
        fingerprinted.append(options)
        return {}

    monkeypatch.setattr(field, "_settings", fingerprint)
    # The real field slice: a null mode let through would reach the fingerprint.
    flow = replace(
        chain_experiment["workflow"],
        slices=tuple(replace(piece, shared=SIGNAL.slices[k].shared) for k, piece in enumerate(chain_experiment["workflow"].slices)),
    )
    signal_config(chain_experiment["root"], "dev", **{"field.mode": None})

    with pytest.raises(ValueError, match=r"config\.json has no field\.mode"):
        execute(flow, _kwargs())

    assert fingerprinted == []

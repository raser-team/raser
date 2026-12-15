"""current.record_steps: an optional setting of the current node."""

import json
from pathlib import Path

import pytest

from raser.lifecycle.workflow import _read_by
from raser.lifecycle.workflow import job_nodes
from raser.lifecycle.workflow import read_config
from raser.lifecycle.workflow import written_config
from raser.stages import chain
from raser.stages.current import currents
from raser_app.cflm import Cflm
from raser_bench.signal import Signal
from raser_bench.tct import Tct


EXAMPLE = (
    Path(__file__).resolve().parents[2]
    / "src"
    / "raser"
    / "templates"
    / "HPK-Si-PiN"
    / "signal"
)


def _planned(workflow, options):
    reads = {
        piece.name: {**_read_by(workflow, {"det_name": "HPK-Si-PiN"}, options, k), "axes": {}}
        for k, piece in enumerate(workflow.slices)
    }
    return job_nodes(workflow, {"seed": 7, "slices": reads}, 0)


def _options(workflow, **given):
    """The settings of the signal example of the repository, and `given`."""
    return {**read_config(workflow, EXAMPLE)["set"], **given}


# Deliberate change: the key given a default (null or false) when config.json
# leaves it out, which puts it into the inputs of every current node there is.
def test_a_config_without_the_key_keeps_the_inputs_of_its_current_node() -> None:
    workflow = Signal.workflow()
    assert chain.RECORD_STEPS in workflow.keys and chain.RECORD_STEPS in workflow.optional

    without = _planned(workflow, _options(workflow))
    recorded = _planned(workflow, _options(workflow, **{chain.RECORD_STEPS: True}))

    assert "current.record_steps" not in _options(workflow)
    settings = without["current"][0]["settings"]
    assert settings["current.plots"] == 100 and "current.record_steps" not in settings
    assert recorded["current"][0]["settings"] == {**settings, "current.record_steps": True}
    assert without["deposit"][1] == recorded["deposit"][1]
    # null writes no record either, but it is a value of the node: a config.json
    # that names the key is not the config.json that leaves it out
    null = _planned(workflow, _options(workflow, **{chain.RECORD_STEPS: None}))
    assert null["current"][0]["settings"] == {**settings, "current.record_steps": None}
    # the record is a new current node, and so a new node of all that reads it
    changed = {name for name in without if without[name][1] != recorded[name][1]}
    assert changed == {"current", "readout", "digitizer", "trigger", "reconstruction"}


# Deliberate change: the key written into every config.json as null, which
# the check of the settings then asks a value for.
def test_config_json_holds_the_key_only_where_it_was_written(tmp_path) -> None:
    workflow = Signal.workflow()
    sections: dict[str, dict] = {section: {} for section in ("field", "deposit", "current", "readout", "digitizer", "trigger", "reconstruction", "analysis")}
    (tmp_path / "config.json").write_text(json.dumps({**sections, "current": {"plots": 3}}))

    plain = read_config(workflow, tmp_path)

    assert "current.record_steps" not in plain["set"]
    assert written_config(workflow, plain)["current"] == {"plots": 3}
    (tmp_path / "config.json").write_text(json.dumps({**sections, "current": {"plots": 3, "record_steps": True}}))
    assert read_config(workflow, tmp_path)["set"]["current.record_steps"] is True


# Deliberate change: the key added to the keys every chain shares, which
# makes it a null setting of the experiments that build their own workflow.
def test_the_experiments_that_do_not_record_have_no_such_key() -> None:
    assert chain.RECORD_STEPS not in chain.KEYS
    assert chain.RECORD_STEPS not in Tct.workflow().keys
    assert chain.RECORD_STEPS not in Cflm.workflow().keys


@pytest.mark.parametrize("value", [False, 1, "true", 0])
def test_only_true_is_taken_for_the_record(value) -> None:
    with pytest.raises(ValueError, match="current.record_steps is .*: write true for the step record, or leave the key out"):
        currents({"record_steps": value})

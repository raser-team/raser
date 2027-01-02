"""The slope and level of each slot of a trigger device, written in the
object of trigger.device in config.json, reach the coincidence whole: a
direction or level per slot, a null set from the waveforms of its slot, and
the slot set checked as the component checks it."""

import json
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from raser.core.digitizer.digital_waveforms import (
    DigitizerFileSettings,
    EventDigitized,
    append_digitized,
    read_digitized,
    trace_volts,
)
from raser.core.digitizer.quantize import quantize
from raser.core.digitizer.settings import DigitizerSettings
from raser.core.trigger.coincidence import CoincidenceSettings
from raser.core.trigger.job import read_trigger_stages, read_triggered, write_coincidence
from raser.lifecycle.workflow import _point, of_run, read_config, written_config
from raser_bench.timeres import WORKFLOW as TIMERES

# Only the trigger component is read: the g4setup of timeres is found in a
# project, which this test has none of.
WORKFLOW = replace(TIMERES, components={"trigger": "trigger.device"})
EXAMPLE = Path(__file__).resolve().parents[2] / "src/raser/templates/HPK-Si-PiN/timeres/config.json"


def _config(root, **device):
    raw = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    raw["trigger"] = {
        **raw["trigger"],
        "mode": None,
        "source": None,
        "slope": None,
        "level_V": None,
        "channels": None,
        "device": {"name": "coincidence", "require": "all", **device},
    }
    (root / "config.json").write_text(json.dumps(raw), encoding="utf-8")
    return raw["trigger"]["device"]


def _settings(root):
    config = read_config(WORKFLOW, root)
    options = dict(config["set"])
    _, files = _point(of_run(WORKFLOW, options), {"det_name": "HPK-Si-PiN"}, options)
    return config, CoincidenceSettings.from_component(files["trigger"], ["ref", "dut"])


def test_omitted_keys_use_the_fixed_coincidence_component(tmp_path):
    _config(tmp_path)
    _, settings = _settings(tmp_path)
    assert settings.slope == {"ref": "falling", "dut": "falling"}
    assert settings.level_V == {"ref": -0.002, "dut": -0.002}


def _noisy_slot(path, edge, pulses, seed):
    """A 12-bit, 0.4 V digitized file of one electrode whose pulses go
    ``edge``: ``pulses`` maps an event to its step [V] from sample 100 on,
    over a 1 mV rms noise; 10 GS/s, 5 ns before the pulse."""
    config = DigitizerSettings.from_component(
        "test",
        {
            "channels": 1,
            "bits": 12,
            "max_sampling_rate_GSps": 20,
            "response": "none",
            "aperture_jitter_ps": 0,
        },
        10,
        0.4,
        0,
    )
    generator = np.random.default_rng(seed)
    for number, step in pulses.items():
        volts = generator.normal(0.0, 1e-3, (1, 200))
        volts[0, 100:] += step
        codes, clipped = quantize(volts, config)
        append_digitized(
            path,
            ["a"],
            DigitizerFileSettings.from_settings(config, "test", 5e-9, "config", 0),
            EventDigitized(
                number, codes, clipped, np.zeros(1), ["a"], np.zeros(1, dtype=bool)
            ),
            [edge],
        )


# Deliberate changes: the object of a slope or level split into one key per
# slot (then looked for in the file, where the key is null), or its nulls
# dropped, or the slot set not checked.
@pytest.mark.parametrize(
    ("device", "slope", "level_V"),
    [
        (
            {"slope": {"ref": "falling", "dut": "rising"}},
            {"ref": ("falling", "config"), "dut": ("rising", "config")},
            {"ref": "waveforms", "dut": "waveforms"},
        ),
        (
            {"slope": {"ref": None, "dut": "rising"}},
            {"ref": ("falling", "pulse_edge"), "dut": ("rising", "config")},
            {"ref": "waveforms", "dut": "waveforms"},
        ),
        (
            {"slope": {"ref": None, "dut": None}, "level_V": {"ref": -0.002, "dut": None}},
            {"ref": ("falling", "pulse_edge"), "dut": ("rising", "pulse_edge")},
            {"ref": -0.002, "dut": "waveforms"},
        ),
        (
            {"level_V": {"ref": None, "dut": None}},
            {"ref": ("falling", "pulse_edge"), "dut": ("rising", "pulse_edge")},
            {"ref": "waveforms", "dut": "waveforms"},
        ),
        (
            {"level_V": {"ref": -0.005, "dut": 0.003}},
            {"ref": ("falling", "pulse_edge"), "dut": ("rising", "pulse_edge")},
            {"ref": -0.005, "dut": 0.003},
        ),
    ],
    ids=["slopes", "one-slope-null", "one-level-null", "levels-null", "levels"],
)
def test_the_slope_and_level_of_each_slot_reach_the_coincidence_from_config(
    tmp_path, device, slope, level_V
):
    written = _config(tmp_path, **{"level_V": None, "slope": None, **device})
    config, settings = _settings(tmp_path)
    assert written_config(WORKFLOW, config)["trigger"]["device"] == written
    paths = {"ref": tmp_path / "ref.h5", "dut": tmp_path / "dut.h5"}
    _noisy_slot(
        paths["ref"], "falling", {1: -0.05, 2: -0.05, 3: -0.05, 4: -0.05, 5: 0.0}, 1
    )
    _noisy_slot(paths["dut"], "rising", {1: 0.03, 2: 0.03, 3: 0.03, 4: 0.0, 5: 0.0}, 2)
    outputs = {slot: tmp_path / f"trigger_{slot}.h5" for slot in paths}
    used = write_coincidence(paths, outputs, settings, plot_path=tmp_path / "plots")
    for slot in paths:
        assert (used[slot]["slope"], used[slot]["slope_from"]) == slope[slot]
        if level_V[slot] == "waveforms":
            assert used[slot]["level_from"] == "waveforms"
            # 5 sigma of the 1 mV noise on the side the slot's pulses go to
            sign = -1 if used[slot]["slope"] == "falling" else 1
            assert 4e-3 < sign * used[slot]["level_V"] < 6e-3
        else:
            assert used[slot]["level_from"] == "config"
            assert used[slot]["level_V"] == level_V[slot]
        assert read_triggered(outputs[slot]).event.tolist() == [1, 2, 3]
        stages = read_trigger_stages(outputs[slot])
        assert stages.level_V == used[slot]["level_V"]
        assert stages.seen_event is not None
        assert stages.seen_event.tolist() == [1, 2, 3, 4, 5]
        assert stages.slot_event is not None
        # A fixed level can also be crossed by noise in a pulse-free event.
        record = read_digitized(paths[slot])
        direction = -1 if slope[slot][0] == "falling" else 1
        crossings = []
        for event in record.events:
            relative = direction * (trace_volts(record, event, 0) - stages.level_V)
            if np.any((relative[:-1] < 0) & (relative[1:] >= 0)):
                crossings.append(event.event)
        assert stages.slot_event.tolist() == crossings
        assert stages.coincidence_event is not None
        assert stages.coincidence_event.tolist() == [1, 2, 3]


@pytest.mark.parametrize(
    ("device", "match"),
    [
        ({"level_V": {"ref": -0.005}}, "key 'level_V' must have exactly the slots"),
        (
            {"level_V": {"ref": -0.005, "dut": 0.003, "extra": None}},
            "key 'level_V' must have exactly the slots",
        ),
        ({"level_V": {}}, "key 'level_V' must have exactly the slots"),
        ({"slope": {}}, "key 'slope' must have exactly the slots"),
        (
            {"slope": {"ref": None, "dut": None, "extra": None}},
            "key 'slope' must have exactly the slots",
        ),
        ({"slope": {"ref": None, "dut": []}}, r"key 'slope\.dut' must be null"),
        ({"cable_delay_ns": {}}, "key 'cable_delay_ns' must have exactly the slots"),
        (
            {"cable_delay_ns": {"ref": 5.0}},
            "key 'cable_delay_ns' must have exactly the slots",
        ),
        (
            {"cable_delay_ns": {"ref": -1.0, "dut": 0.0}},
            r"key 'cable_delay_ns\.ref' must not be negative",
        ),
        ({"cable_delay_s": 5.0}, r"trigger\.cable_delay_s: no 'cable_delay_s'"),
    ],
    ids=[
        "missing",
        "extra",
        "empty-level",
        "empty-slope",
        "extra-null",
        "list",
        "empty-delay",
        "missing-delay",
        "negative-delay",
        "typo-delay-key",
    ],
)
def test_a_slot_set_other_than_that_of_the_device_is_refused_from_config(
    tmp_path, device, match
):
    _config(tmp_path, **device)
    with pytest.raises(ValueError, match=match):
        _settings(tmp_path)


def test_omitting_cable_delay_ns_preserves_legacy_trigger_component_keys(tmp_path):
    _config(tmp_path)
    config = read_config(WORKFLOW, tmp_path)
    options = dict(config["set"])
    _, files = _point(of_run(WORKFLOW, options), {"det_name": "HPK-Si-PiN"}, options)
    assert "cable_delay_ns" not in files["trigger"]
    assert set(files["trigger"]) == {
        "level_V",
        "slope",
        "require",
        "coincidence_window_ns",
    }


@pytest.mark.parametrize(
    ("cable_delay_ns", "expected_s"),
    [
        (None, {"ref": 0.0, "dut": 0.0}),
        (2.5, {"ref": 2.5e-9, "dut": 2.5e-9}),
        ({"ref": 5.05, "dut": 0}, {"ref": 5.05e-9, "dut": 0.0}),
        ({"ref": 5.05, "dut": None}, {"ref": 5.05e-9, "dut": 0.0}),
    ],
    ids=["null", "scalar", "per-slot", "per-slot-null"],
)
def test_cable_delay_ns_roundtrips_through_config_and_reaches_coincidence(
    tmp_path, cable_delay_ns, expected_s
):
    written = _config(
        tmp_path,
        coincidence_window_ns=2.0,
        cable_delay_ns=cable_delay_ns,
    )
    config, settings = _settings(tmp_path)
    assert written_config(WORKFLOW, config)["trigger"]["device"] == written
    assert settings.cable_delay_s == {
        slot: pytest.approx(delay, rel=1e-12) for slot, delay in expected_s.items()
    }


# Deliberate change: checking `address in workflow.open_blocks` instead of a
# dedicated `open_keys` would silently allow missing required `trigger.level_V`.
def test_missing_required_level_v_in_trigger_component_is_still_refused(
    tmp_path, monkeypatch
):
    from raser.supports.paths import project_root_context

    trig_dir = tmp_path / "components" / "trigger"
    trig_dir.mkdir(parents=True)
    (trig_dir / "broken_coinc.json").write_text(
        json.dumps({"slope": "falling", "require": "all", "coincidence_window_ns": 2.0}),
        encoding="utf-8",
    )
    raw = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    raw["trigger"] = {
        **raw["trigger"],
        "mode": None,
        "source": None,
        "slope": None,
        "level_V": None,
        "channels": None,
        "device": {"name": "broken_coinc", "level_V": -0.001},
    }
    (tmp_path / "config.json").write_text(json.dumps(raw), encoding="utf-8")
    with project_root_context(tmp_path):
        with pytest.raises(ValueError, match=r"trigger\.level_V: no 'level_V'"):
            _settings(tmp_path)

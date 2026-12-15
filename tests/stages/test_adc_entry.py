"""The entries refuse what the slot's ADC cannot hold; the files below are 12-bit, 2 V full scale about 0 V."""

import math
from dataclasses import replace

import h5py
import numpy as np
import pytest

from raser.core.analysis.pairs import (
    code_level,
    crossing_probability,
    false_hit_probability,
)
from raser.core.digitizer.digital_waveforms import (
    DigitizerFileSettings, EventDigitized, append_digitized, create_digitized,
    read_digitized)
from raser.core.digitizer.quantize import quantize
from raser.core.digitizer.settings import DigitizerSettings
from raser.core.trigger.conditions import TriggerConditions
from raser.core.trigger.job import read_triggered, write_triggered
from raser.core.reconstruction.event_table import reconstruct

SETTINGS = DigitizerSettings.from_component(
    "test", {"channels": 1, "bits": 12, "max_sampling_rate_GSps": 20,
             "response": "none", "aperture_jitter_ps": 0}, 1, 2, 0)
PULSE = [0.1, 0.1, 0.1, 0.05, -0.2, -0.6, -0.1, 0.0]
PAIR = (([0.9, 0.9, 0.9, 0.95, 2.0], "rising"), ([-0.9, -0.9, -0.9, -0.95, -2.0], "falling"))


def _write(path, volts=PULSE, codes=None, edge="falling", settings=SETTINGS,
           noise_only=False, traces=1, pair=()):
    values = (np.array([row for row, _ in pair], dtype=float) if pair
              else np.asarray(volts, dtype=float)[None, :])
    made, clipped = (None, np.zeros(1, np.int64)) if settings.ideal else (
        quantize(values, settings) if codes is None else (codes, np.zeros(1, np.int64)))
    made = None if made is None else made[:traces]
    record = EventDigitized(1, made, clipped[:traces], np.zeros(traces), ["a", "b"][:traces],
                            np.full(traces, noise_only), values[:traces] if settings.ideal else None)
    append_digitized(path, ["a", "b"][: max(traces, 1)], DigitizerFileSettings.from_settings(
        settings, "test", 3e-9, "config", 0), record,
        [e for _, e in pair] if pair else [edge] * max(traces, 1))


def _trigger(path, **values):
    keys = {"mode": "edge", "source": "CH1", "slope": "falling", "level_V": None, "channels": None}
    trigger = path.with_suffix(".trigger.h5")
    condition = TriggerConditions.from_settings({**keys, **values})
    write_triggered(path, trigger, condition, trigger.with_suffix(".plots"))


def _reconstruct(path, threshold=10.0, amplitude_threshold=10.0, edge=None):
    return reconstruct(path, path.with_suffix(".trigger.h5"),
                       path.with_suffix(".reco.h5"), threshold,
                       amplitude_threshold, (0.5,), edge)


# Deliberate change: the interval of require_representable widened at an end.
@pytest.mark.parametrize("level, recorded",
                         [(-1.0, []), (-1.0005, None), (-0.999755859375, [1])])
def test_a_trigger_level_at_the_rail_outside_it_and_at_the_code_centre(
        tmp_path, level, recorded):
    path = tmp_path / "digitizer.h5"
    _write(path, [0.0, -2.0])  # the second sample clips to the code 0 centre
    if recorded is None:
        with pytest.raises(ValueError, match="outside the -1 V to 1 V"):
            _trigger(path, level_V=level)
        return
    _trigger(path, level_V=level)
    assert read_triggered(path.with_suffix(".trigger.h5")).event.tolist() == recorded


# Deliberate change: the code range check of read_digitized removed.
def test_a_code_beyond_the_bit_depth_is_refused(tmp_path):
    path = tmp_path / "digitizer.h5"
    _write(path, volts=[0.0], codes=np.array([[2048, 4600]], dtype=np.int16))
    with pytest.raises(ValueError, match="code 4600, outside the 0 to 4095"):
        read_digitized(path, "digitizer.dut")


# Deliberate change: the shape and text check of _texts removed (AttributeError).
@pytest.mark.parametrize("raw", [["sideways"], "sideways", 42])
def test_a_pulse_edge_that_is_not_one_text_per_electrode_is_refused(tmp_path, raw):
    path = tmp_path / "digitizer.h5"
    _write(path)
    with h5py.File(path, "a") as file:
        file.attrs["pulse_edge"] = raw
    with pytest.raises(ValueError, match="pulse_edge"):
        read_digitized(path, "digitizer.dut")


# Deliberate change: the range_from 'none' check of read_digitized removed.
def test_a_file_with_codes_but_no_range_is_refused(tmp_path):
    path = tmp_path / "digitizer.h5"
    _write(path)
    with h5py.File(path, "a") as file:
        file.attrs["range_from"] = "none"
    with pytest.raises(ValueError, match="range is not set"):
        read_digitized(path, "digitizer.dut")
    empty = tmp_path / "empty.h5"
    create_digitized(empty, ["a"], DigitizerFileSettings.from_settings(SETTINGS, "test", 3e-9, "none", 0), ["falling"])
    assert read_digitized(empty).range_from == "none"


# Deliberate change: the bound from a hard-coded 0 V baseline, without the
# edge, from the span when a baseline exists, or over the cross product.
@pytest.mark.parametrize("where, offset, volts, edge, threshold, selected, noise, traces, match, pair", [
    ("amp", 1.5, [1.5, 1.5, 1.5, 1.4, 1.0, 0.8, 1.4, 1.5], "falling", 300.0, True, False, 1, "", ()),
    ("amp", 0.0, [0.0, 0.0, 0.0, 0.5, 2.0], "rising", 999.7, None, False, 1, "0 V to", ()),
    ("amp", 0.0, [0.0, 0.0, 0.0, -2.0], "falling", 999.755859375, True, False, 1, "", ()),
    ("amp", 0.0, [0.0, 0.0, 0.0, -2.0], "falling", 1000.1, None, False, 1, "0 V to", ()),
    ("amp", -0.8, [0, 0, 0, -0.1, -0.5, -0.7, -0.1, 0], "rising", 500.0, None, False, 1, "0 V to", ()),
    ("amp", -0.8, [0, 0, 0, -0.1, -0.5, -0.7, -0.1, 0], "falling", 500.0, True, False, 1, "", ()),
    ("amp", 0.0, [0.005, -0.005] * 4, "falling", 5000.0, None, True, 1, "0 V to", ()),
    ("amp", 0.0, [0.005, -0.005] * 4, "falling", 1500.0, None, True, 1, "0 V to", ()),
    ("amp", 0.0, [], "falling", 5000.0, None, False, 0, "0 V to", ()),
    ("thr", 0.0, [0.0, 0.0, 0.0, -2.0], "falling", 5000.0, None, False, 1, "0 V to", ()),
    ("amp", 0.0, [], None, 1000.0, None, False, 2, "0 V to", PAIR),
    ("amp", 0.0, [], None, 90.0, True, False, 2, "", PAIR)])
def test_the_reachable_amplitude_follows_the_baseline_and_the_edge(
        tmp_path, where, offset, volts, edge, threshold, selected, noise, traces, match, pair):
    path = tmp_path / "digitizer.h5"
    _write(path, volts, settings=replace(SETTINGS, offset_V=offset), edge=edge,
           noise_only=noise, traces=traces, pair=pair)
    _trigger(path, **({"level_V": -0.0015} if noise else {"mode": "all", "source": None, "slope": None}))
    first, second = (threshold, 10.0) if where == "thr" else (10.0, threshold)
    if selected is None:
        with pytest.raises(ValueError, match=match):
            _reconstruct(path, first, second, edge=edge)
        return
    assert _reconstruct(path, first, second, edge=edge).columns["selected"].tolist() == [selected]


# Deliberate change: the finiteness check removed (NaN or Inf then selects nothing).
@pytest.mark.parametrize("settings", [SETTINGS, DigitizerSettings.from_component("test", {"ideal": True}, 1, None, None)])
@pytest.mark.parametrize("value", [math.nan, math.inf])
def test_a_reconstruction_threshold_that_is_not_finite_is_refused(
        tmp_path, settings, value):
    path = tmp_path / "digitizer.h5"
    _write(path, settings=settings)
    _trigger(path, mode="all", source=None, slope=None)
    with pytest.raises(ValueError, match="must be finite"):
        _reconstruct(path, 10.0, value)


# Deliberate change: false_hit_probability or crossing_probability returning 0
# for an unclipped level beyond the rails, or code_level allowing a real ADC
# trigger level outside +-0.02 V.
def test_the_expected_false_hits_of_a_level_beyond_the_rails_stays_nonzero():
    sigma, rho, level = 0.010, 0.5, 0.050  # rails +-0.02 V
    count, baseline = 160, 20
    crossed = float(crossing_probability(level, sigma, rho))
    assert crossed > 0
    untriggered = false_hit_probability(([sigma], [rho], [0.0]), count, baseline, level, trigger=None)
    assert untriggered > 0
    ideal_u = code_level(level, "rising", 0, None, None)
    assert ideal_u == pytest.approx(level)
    assert false_hit_probability(([sigma], [rho], [0.0]), count, baseline, level, ("edge", 0, ideal_u)) > 0
    real_u = code_level(level, "rising", 12, 0.04 / 4096, 0.0)
    assert real_u is None
    assert false_hit_probability(([sigma], [rho], [0.0]), count, baseline, level, ("edge", 0, real_u)) == 0.0

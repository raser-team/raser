"""Rejected values of DigitizerSettings."""

import json
from pathlib import Path

import pytest

from raser.core.digitizer.settings import DigitizerSettings

SOURCE = Path(__file__).resolve().parents[3] / "src" / "raser"

VALUES = {
    "channels": 4,
    "bits": 12,
    "max_sampling_rate_GSps": 20,
    "response": "brickwall",
    "aperture_jitter_ps": 1.0,
    "bandwidth_GHz": 2.0,
}
PANEL = {"sampling_rate_GSps": 10, "full_scale_V": 1.0, "offset_V": 0.0}
NUMERIC_KEYS = [
    "max_sampling_rate_GSps",
    "aperture_jitter_ps",
    "bandwidth_GHz",
    "sampling_rate_GSps",
    "full_scale_V",
    "offset_V",
]


def _settings(**changes):
    values = {**VALUES, **{key: value for key, value in changes.items() if key in VALUES}}
    panel = {**PANEL, **{key: value for key, value in changes.items() if key in PANEL}}
    return DigitizerSettings.from_component(
        "x",
        values,
        panel["sampling_rate_GSps"],
        panel["full_scale_V"],
        panel["offset_V"],
    )


def test_the_reference_values_are_accepted():
    settings = _settings()
    assert settings.period_s == pytest.approx(1e-10, rel=1e-12)


def test_a_sampling_rate_above_the_maximum_is_refused():
    with pytest.raises(ValueError, match="sampling_rate_GSps"):
        _settings(sampling_rate_GSps=25)
    # equal to the maximum is allowed
    _settings(sampling_rate_GSps=20)


@pytest.mark.parametrize("bits", [0, 16, -1, 2.5, "12", True])
def test_bits_must_be_an_integer_from_one_through_fifteen(bits):
    with pytest.raises(ValueError, match="bits"):
        _settings(bits=bits)


@pytest.mark.parametrize("bits", [1, 15])
def test_the_extreme_bit_counts_are_accepted(bits):
    assert _settings(bits=bits).bits == bits


@pytest.mark.parametrize("channels", [2.5, 0, -2, "4", True])
def test_channels_must_be_a_positive_integer(channels):
    with pytest.raises(ValueError, match="channels"):
        _settings(channels=channels)


# Deliberate change: number() accepting a bool (the exclusion of bool removed).
@pytest.mark.parametrize("key", NUMERIC_KEYS)
@pytest.mark.parametrize("wrong", ["5", True, False, None, float("nan")])
def test_numeric_keys_reject_strings_bools_and_non_finite_values(key, wrong):
    with pytest.raises(ValueError, match=key):
        _settings(**{key: wrong})


def _ideal(values=None, sampling_rate=None, full_scale=None, offset=None):
    return DigitizerSettings.from_component(
        "ideal",
        {"ideal": True} if values is None else values,
        sampling_rate,
        full_scale,
        offset,
    )


def test_the_ideal_component_loads_and_has_no_range_or_step():
    settings = _ideal()
    assert settings.ideal is True
    assert settings.channels is None and settings.bits is None
    assert settings.sampling_rate_GSps is None
    with pytest.raises(ValueError, match="readout dt"):
        settings.period_s
    with pytest.raises(ValueError, match="lsb_V"):
        settings.lsb_V


def test_the_ideal_component_may_be_given_a_sampling_rate():
    settings = _ideal(sampling_rate=16.0)
    assert settings.period_s == pytest.approx(1e-9 / 16.0, rel=1e-15)


@pytest.mark.parametrize("sampling_rate", [0, -1])
def test_the_ideal_component_refuses_a_non_positive_sampling_rate(sampling_rate):
    with pytest.raises(ValueError, match="sampling_rate_GSps"):
        _ideal(sampling_rate=sampling_rate)


@pytest.mark.parametrize(
    "values, message",
    [
        ({"ideal": True, "bits": 12}, "unknown key 'bits'"),
        ({"ideal": True, "response": "none"}, "unknown key 'response'"),
        ({"ideal": 1}, "must be a boolean"),
    ],
)
def test_the_ideal_component_refuses_extra_hardware_keys_and_non_booleans(
    values, message
):
    with pytest.raises(ValueError, match=message):
        _ideal(values)


def test_the_ideal_component_refuses_a_finite_range():
    with pytest.raises(ValueError, match="no finite range"):
        _ideal(full_scale=1.0, offset=0.0)


def test_a_real_component_may_write_ideal_false():
    values = {**VALUES, "ideal": False}
    settings = DigitizerSettings.from_component(
        "x",
        values,
        PANEL["sampling_rate_GSps"],
        PANEL["full_scale_V"],
        PANEL["offset_V"],
    )
    assert settings.ideal is False


def test_the_shipped_ideal_component_is_the_ideal_one():
    values = json.loads(
        (SOURCE / "components/digitizer/ideal.json").read_text(encoding="utf-8")
    )
    assert _ideal(values).ideal is True

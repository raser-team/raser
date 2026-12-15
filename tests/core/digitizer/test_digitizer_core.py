import warnings

import h5py
import numpy as np
import pytest

from raser.core.digitizer.digital_waveforms import (
    DigitizerFileSettings,
    EventDigitized,
    append_digitized,
    create_digitized,
    read_digitized,
)
from raser.core.digitizer.quantize import quantize, to_volts
from raser.core.digitizer.sampling import sample
from raser.core.digitizer.settings import DigitizerSettings
from raser.core.trigger.conditions import TriggerConditions
from raser.core.trigger.job import read_triggered, write_triggered
from raser.core.reconstruction.event_table import recorded_waveforms


def settings(response="brickwall"):
    values = {
        "channels": 2,
        "bits": 10,
        "max_sampling_rate_GSps": 20,
        "response": response,
        "aperture_jitter_ps": 0,
    }
    if response == "brickwall":
        values["bandwidth_GHz"] = 1
    return DigitizerSettings.from_component("test", values, 10, 1.0, 0.0)


def test_settings_require_response_dependent_bandwidth():
    values = {
        "channels": 2,
        "bits": 10,
        "max_sampling_rate_GSps": 20,
        "response": "brickwall",
        "aperture_jitter_ps": 0,
        "bandwidth_GHz": 1,
    }
    with pytest.raises(ValueError, match="offset_V"):
        DigitizerSettings.from_component("x", {**values, "offset_V": 0}, 10, 1, 0)
    with pytest.raises(ValueError, match="unknown"):
        DigitizerSettings.from_component("x", {**values, "extra": 1}, 10, 1, 0)
    with pytest.raises(ValueError, match="response"):
        DigitizerSettings.from_component(
            "x", {**values, "response": "gaussian"}, 10, 1, 0
        )
    with pytest.raises(ValueError, match="bandwidth_GHz"):
        DigitizerSettings.from_component(
            "x", {key: value for key, value in values.items() if key != "bandwidth_GHz"},
            10,
            1,
            0,
        )
    none_values = {
        key: value for key, value in values.items() if key != "bandwidth_GHz"
    }
    none_values["response"] = "none"
    with pytest.raises(ValueError, match="bandwidth_GHz"):
        DigitizerSettings.from_component(
            "x", {**none_values, "bandwidth_GHz": 1}, 10, 1, 0
        )
    assert (
        DigitizerSettings.from_component("x", none_values, 10, 1, 0).bandwidth_hz
        is None
    )


# T6. Deliberate change: the trigger block of the component filtered out silently.
def test_a_component_holding_a_trigger_points_to_the_trigger_section():
    values = {
        "channels": 2,
        "bits": 10,
        "max_sampling_rate_GSps": 20,
        "response": "none",
        "aperture_jitter_ps": 0,
        "trigger": {"mode": "edge", "source": "CH1", "level_V": -0.002, "slope": "falling"},
    }
    with pytest.raises(ValueError, match="config.json trigger.mode"):
        DigitizerSettings.from_component("x", values, 10, 1, 0)


def test_sampling_has_one_phase_per_device_and_repeats_for_the_same_generators():
    config = settings("none")
    voltage = np.vstack([np.arange(100.0), np.arange(100.0) + 10])
    first_phase, first_samples = sample(
        voltage, 1e-11, [0, 1], config, lambda _: np.random.default_rng(3), None
    )
    second_phase, second_samples = sample(
        voltage, 1e-11, [0, 1], config, lambda _: np.random.default_rng(3), None
    )
    np.testing.assert_array_equal(first_phase, second_phase)
    np.testing.assert_array_equal(first_samples, second_samples)
    assert first_phase[0] == first_phase[1]


def test_digitizer_file_round_trip_stores_per_electrode_t0_and_noise_flags(tmp_path):
    config = settings("none")
    codes, clipped = quantize(np.array([[0.1, -0.1], [0.2, -0.2]]), config)
    path = tmp_path / "digitizer.h5"
    append_digitized(
        path,
        ["a", "b"],
        DigitizerFileSettings.from_settings(config, "test", 1.0e-9, "config", 0),
        EventDigitized(
            7,
            codes,
            clipped,
            np.array([1.0e-9, 2.0e-9]),
            ["a", "b"],
            np.array([False, True]),
        ),
        ["rising", "falling"],
    )
    result = read_digitized(path)
    event = result.events[0]
    np.testing.assert_array_equal(event.t0, [1.0e-9, 2.0e-9])
    np.testing.assert_array_equal(event.noise_only, [False, True])
    with h5py.File(path, "r") as file:
        assert "phase" not in file
        assert "trigger_time" not in file
        assert "t0" in file


@pytest.mark.parametrize(
    ("dataset", "values", "message"),
    [
        ("index", [-1, 1], "index"),
        ("index", [0, 0], "index"),
        ("index", [0, 2], "index"),
        ("index", [0.0, 1.0], "must contain integers"),
        ("index", [False, True], "must contain integers"),
        ("t0", [0, np.nan], "finite real"),
        ("t0", [0, np.inf], "finite real"),
        ("t0", [0j, 1j], "finite real"),
        ("t0", [0.0], "2 traces in stored but holds 1 t0"),
        ("t0", [0.0, 0.0, 0.0], "2 traces in stored but holds 3 t0"),
        ("count", [], "one of each"),
        ("count", [-1], "count=-1"),
        ("count", [3], "code samples"),
        ("stored", [-1], "stored=-1"),
        ("stored", [1], "traces in stored"),
        ("clipped", [0], "clipped values"),
        ("noise_only", [False], "noise_only values"),
    ],
)
def test_digitizer_refuses_corrupt_event_rows(tmp_path, dataset, values, message):
    path = tmp_path / "digitizer.h5"
    attrs = DigitizerFileSettings.from_settings(settings("none"), "test", 1e-9, "config", 0)
    append_digitized(
        path,
        ["a", "b"],
        attrs,
        EventDigitized(
            7, np.zeros((2, 2)), np.zeros(2), np.zeros(2), ["a", "b"], np.zeros(2)
        ),
        ["falling", "rising"],
    )
    with h5py.File(path, "r+") as file:
        del file[dataset]
        file[dataset] = np.asarray(values, dtype=np.int64 if not values else None)

    with pytest.raises(ValueError, match=rf"digitizer\.h5: event 7: .*{message}"):
        read_digitized(path)


@pytest.mark.parametrize("starts", [[np.nan], [np.inf], [0j], [], [0.0, 1.0]])
def test_digitizer_refuses_invalid_starts_before_appending(tmp_path, starts):
    path = tmp_path / "digitizer.h5"
    _digitized_file(path, 1e-9)
    before = path.read_bytes()
    attrs = DigitizerFileSettings.from_settings(settings("none"), "test", 1e-9, "config", 0)
    with pytest.raises(ValueError, match=r"digitizer\.h5: event 7: .*t0"):
        append_digitized(
            path,
            ["a"],
            attrs,
            EventDigitized(
                7, np.zeros((1, 2)), np.zeros(1), np.array(starts), ["a"], np.zeros(1)
            ),
            ["falling"],
        )
    assert path.read_bytes() == before


def test_quantized_codes_round_trip_to_midpoints():
    config = settings("none")
    volts = np.array([[-0.49, -0.01, 0.01, 0.49]])
    codes, clipped = quantize(volts, config)
    assert clipped.tolist() == [0]
    decoded = to_volts(codes, config.bits, config.lsb_V, config.offset_V)
    assert np.abs(volts - decoded).max() <= config.lsb_V / 2


def _digitized_file(path, pre_window):
    config = settings("none")
    codes, clipped = quantize(np.array([[0.1, -0.1]]), config)
    append_digitized(
        path,
        ["a"],
        DigitizerFileSettings.from_settings(config, "test", pre_window, "config", 0),
        EventDigitized(1, codes, clipped, np.array([0.0]), ["a"], np.array([False])),
        ["falling"],
    )


def test_digitizer_file_returns_the_pre_window_it_was_given(tmp_path):
    path = tmp_path / "digitizer.h5"
    _digitized_file(path, 15.0e-9)

    assert read_digitized(path).pre_window == 15.0e-9


def test_digitizer_file_refuses_an_event_of_another_pre_window(tmp_path):
    path = tmp_path / "digitizer.h5"
    _digitized_file(path, 15.0e-9)

    with pytest.raises(ValueError, match="different from the requested settings"):
        _digitized_file(path, 20.0e-9)


def test_digitizer_file_without_pre_window_is_not_read(tmp_path):
    path = tmp_path / "digitizer.h5"
    _digitized_file(path, 15.0e-9)
    with h5py.File(path, "a") as file:
        del file.attrs["pre_window"]

    with pytest.raises(ValueError) as error:
        read_digitized(path)
    assert str(error.value) == (
        f"{path} has no pre_window: the digitizer of this version did not write "
        "it; run the digitizer again"
    )


def _baseline_sparse_file(path):
    """Write a sparse digitizer file matching the baseline fixed-range layout."""
    config = settings("none")
    codes, clipped = quantize(np.array([[-0.05, 0.25, 0.30]]), config)
    append_digitized(
        path,
        ["a"],
        DigitizerFileSettings.from_settings(config, "test", 15.0e-9, "config", 0),
        EventDigitized(7, codes, clipped, np.array([2.0e-9]), ["a"], np.array([False])),
        ["rising"],
    )
    with h5py.File(path, "a") as file:
        del file.attrs["range_from"]
        del file.attrs["range_beyond"]
    return config, codes


def test_baseline_sparse_digitizer_file_is_read_and_used_downstream(tmp_path):
    path = tmp_path / "baseline-digitizer.h5"
    config, codes = _baseline_sparse_file(path)

    result = read_digitized(path)
    assert result.range_from == "config"
    assert result.range_beyond == 0
    assert result.pre_window == 15.0e-9
    assert result.lsb_V == pytest.approx(config.lsb_V)
    assert result.offset_V == pytest.approx(config.offset_V)
    assert len(result.events) == 1
    assert result.events[0].event == 7
    np.testing.assert_array_equal(result.events[0].code, codes)
    np.testing.assert_array_equal(result.events[0].t0, [2.0e-9])

    trigger_path = tmp_path / "trigger.h5"
    conditions = TriggerConditions.from_settings(
        {
            "mode": "edge",
            "source": "CH1",
            "slope": "rising",
            "level_V": 0.1,
            "channels": None,
        }
    )
    write_triggered(path, trigger_path, conditions, tmp_path / "plots")
    triggered = read_triggered(trigger_path)
    assert triggered.event.tolist() == [7]

    waveforms, reached = recorded_waveforms(path, trigger_path)
    assert reached
    assert len(waveforms.events) == 1
    assert waveforms.events[0].event == 7
    expected_volts = to_volts(codes, config.bits, config.lsb_V, config.offset_V)
    np.testing.assert_allclose(waveforms.events[0].voltage, expected_volts)
    np.testing.assert_allclose(
        waveforms.events[0].t0, [2.0e-9 - 0.5 * config.period_s]
    )


@pytest.mark.parametrize("removed", ["range_from", "range_beyond"])
def test_digitizer_file_missing_only_one_range_attribute_is_refused(tmp_path, removed):
    path = tmp_path / "partial.h5"
    _digitized_file(path, 15.0e-9)
    with h5py.File(path, "a") as file:
        del file.attrs[removed]

    with pytest.raises(ValueError, match=f"missing digitizer attribute '{removed}'"):
        read_digitized(path)


def test_legacy_digitizer_file_with_non_finite_lsb_is_refused(tmp_path):
    path = tmp_path / "legacy-nan.h5"
    _baseline_sparse_file(path)
    with h5py.File(path, "a") as file:
        file.attrs["lsb_V"] = float("nan")

    with pytest.raises(ValueError, match="missing digitizer attribute 'range_from'"):
        read_digitized(path)


@pytest.mark.parametrize(
    ("attr", "bad_value"),
    [
        ("pre_window", float("nan")),
        ("pre_window", -1.0e-9),
        ("pre_window", float("inf")),
        ("pre_window", True),
        ("sampling_period", 0.0),
        ("sampling_period", -1.0e-10),
        ("sampling_period", float("nan")),
        ("sampling_period", float("inf")),
        ("lsb_V", 0.0),
        ("lsb_V", -1.0),
        ("lsb_V", float("inf")),
        ("offset_V", float("nan")),
        ("offset_V", float("inf")),
        ("bits", 0),
        ("bits", -1),
        ("bits", 16),
        ("bits", 8.5),
        ("bits", True),
        ("channels", 0),
        ("channels", -2),
        ("channels", 2.5),
        ("channels", True),
        ("device", ""),
        ("device", "   "),
        ("pulse_edge", ["sideways"]),
        ("pulse_edge", ["rising", "falling"]),
    ],
)
def test_legacy_digitizer_file_with_invalid_core_attribute_is_refused(
    tmp_path, attr, bad_value
):
    path = tmp_path / f"legacy-bad-{attr}.h5"
    _baseline_sparse_file(path)
    with h5py.File(path, "a") as file:
        if attr == "pulse_edge":
            del file.attrs[attr]
            file.attrs.create(attr, bad_value, dtype=h5py.string_dtype())
        else:
            file.attrs[attr] = bad_value

    with pytest.raises(ValueError):
        read_digitized(path)


def test_digitizer_file_missing_electrodes_attribute_raises_value_error(tmp_path):
    path = tmp_path / "no-electrodes.h5"
    _baseline_sparse_file(path)
    with h5py.File(path, "a") as file:
        del file.attrs["electrodes"]

    with pytest.raises(ValueError, match="missing digitizer attribute 'electrodes'"):
        read_digitized(path)


def test_legacy_digitizer_file_with_big_endian_code_reads_its_codes(tmp_path):
    path = tmp_path / "legacy-big-endian.h5"
    _, codes = _baseline_sparse_file(path)
    with h5py.File(path, "a") as file:
        del file.attrs["ideal"]
        del file["code"]
        file.create_dataset("code", data=codes.reshape(-1), dtype=">i2")

    event = read_digitized(path).events[0]
    np.testing.assert_array_equal(event.code, codes)
    assert event.code.dtype == np.dtype("int16")


@pytest.mark.parametrize(
    ("attr", "value"), [("electrodes", [b"\xff"]), ("device", b"\xff")]
)
def test_legacy_digitizer_file_with_invalid_utf8_text_is_refused(tmp_path, attr, value):
    path = tmp_path / f"legacy-utf8-{attr}.h5"
    _baseline_sparse_file(path)
    with h5py.File(path, "a") as file:
        file.attrs.create(attr, value, dtype=h5py.string_dtype())

    with pytest.raises(ValueError, match=f"has invalid {attr}"):
        read_digitized(path)


@pytest.mark.parametrize("bad", [np.nan, np.inf, -np.inf])
def test_quantize_refuses_non_finite_samples(bad):
    with pytest.raises(ValueError, match="finite voltages"):
        quantize(np.array([[0.0, bad]]), settings("none"))


def test_quantize_clips_extreme_outliers_to_correct_rails_without_overflow():
    narrow = DigitizerSettings.from_component(
        "test",
        {
            "channels": 2,
            "bits": 8,
            "max_sampling_rate_GSps": 20,
            "response": "none",
            "aperture_jitter_ps": 0,
        },
        20,
        2.0e-24 * 256 / 255,
        0.0,
    )
    volts = np.array([[-1.0e-24, 1.0e-24, 0.02, -0.02], [-0.02, 0.02, 0.02, -1.0e-24]])
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        codes, clipped = quantize(volts, narrow)
    assert not caught
    assert codes.tolist() == [[0, 255, 255, 0], [0, 255, 255, 0]]
    assert clipped.tolist() == [2, 3]


def test_create_digitized_supports_noise_attributes_over_64_kib_and_keeps_legacy_reads(
    tmp_path,
):
    n_channels = 1282
    counts = np.array([1524, 1526, 1527, 1528, 1529, 1530, 1532], dtype=np.int64)
    electrodes = [f"top{i}" for i in range(1, n_channels + 1)]
    pulse_edge = ["falling"] * n_channels
    attrs = DigitizerFileSettings(
        sampling_period=62.5e-12,
        lsb_V=3.90625e-5,
        offset_V=-0.01,
        bits=10,
        channels=8,
        pre_window=1.5e-8,
        device="MXR608A",
        ideal=False,
        range_from="config",
        range_beyond=0,
    )
    path = tmp_path / "digitizer.dut.h5"
    create_digitized(path, electrodes, attrs, pulse_edge)
    append_digitized(
        path,
        electrodes,
        attrs,
        EventDigitized(
            event=1,
            code=np.zeros((1, 4), dtype=np.int16),
            clipped=np.zeros(1, dtype=np.int64),
            t0=np.array([0.0], dtype=np.float64),
            electrodes=[electrodes[0]],
            noise_only=np.array([True], dtype=bool),
        ),
        pulse_edge,
    )

    sigma = np.linspace(2.5e-3, 2.7e-3, n_channels, dtype=np.float64)
    correlation = np.linspace(0.65, 0.70, counts.size * n_channels, dtype=np.float64).reshape(
        counts.size, n_channels
    )
    baseline_rms = np.linspace(2.4e-4, 2.8e-4, counts.size * n_channels, dtype=np.float64).reshape(
        counts.size, n_channels
    )
    assert correlation.nbytes == 71792 > 65536
    assert baseline_rms.nbytes == 71792 > 65536

    with h5py.File(path, "a") as file:
        file.attrs["noise_rms_V"] = sigma
        file.attrs["noise_count"] = counts
        file.attrs["noise_correlation"] = correlation
        file.attrs["noise_baseline_rms_V"] = baseline_rms

    reopened = read_digitized(path)
    assert reopened.electrodes == electrodes
    assert len(reopened.events) == 1
    with h5py.File(path, "r") as file:
        new_gcpl = file["/"].id.get_create_plist()
        assert (
            new_gcpl.get_attr_creation_order(),
            new_gcpl.get_link_creation_order(),
        ) == (3, 3)
        np.testing.assert_array_equal(file.attrs["noise_rms_V"][()], sigma)
        np.testing.assert_array_equal(file.attrs["noise_count"][()], counts)
        np.testing.assert_array_equal(file.attrs["noise_correlation"][()], correlation)
        np.testing.assert_array_equal(file.attrs["noise_baseline_rms_V"][()], baseline_rms)

    # Existing files created with track_order=False have root-group flags (0, 0)
    # and remain readable unchanged.
    legacy = tmp_path / "legacy-no-track-order.h5"
    legacy_codes = np.array([[460, 768, 819]], dtype=np.int16)
    with h5py.File(legacy, "w", track_order=False) as file:
        file.attrs.create("electrodes", ["a"], dtype=h5py.string_dtype())
        file.attrs["sampling_period"] = 50e-12
        file.attrs["lsb_V"] = 1.0 / 1024
        file.attrs["offset_V"] = 0.0
        file.attrs["range_from"] = "config"
        file.attrs["range_beyond"] = 0
        file.attrs["bits"] = 10
        file.attrs["channels"] = 2
        file.attrs.create("pulse_edge", ["rising"], dtype=h5py.string_dtype())
        file.attrs["device"] = "test"
        file.attrs["pre_window"] = 100e-12
        file.attrs["ideal"] = False
        file.create_dataset("event", data=np.array([1], dtype=np.int64))
        file.create_dataset("count", data=np.array([3], dtype=np.int64))
        file.create_dataset("stored", data=np.array([1], dtype=np.int64))
        file.create_dataset("index", data=np.array([0], dtype=np.int64))
        file.create_dataset("t0", data=np.array([0.0], dtype=np.float64))
        file.create_dataset("clipped", data=np.array([0], dtype=np.int64))
        file.create_dataset("noise_only", data=np.array([False], dtype=bool))
        file.create_dataset("code", data=legacy_codes.reshape(-1), dtype=np.int16)
    with h5py.File(legacy, "r") as file:
        old_gcpl = file["/"].id.get_create_plist()
        assert (
            old_gcpl.get_attr_creation_order(),
            old_gcpl.get_link_creation_order(),
        ) == (0, 0)
    legacy_read = read_digitized(legacy)
    assert legacy_read.events[0].code.tolist() == [[460, 768, 819]]

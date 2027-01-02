"""Event-at-a-time digitizer output, rollback and single-read automatic range."""

from dataclasses import replace
from unittest.mock import patch

import h5py
import numpy as np
import pytest

from raser.core.digitizer import job
from raser.core.digitizer.digital_waveforms import (
    DigitizedWriter,
    DigitizerFileSettings,
    EventDigitized,
    append_digitized,
    create_digitized,
    read_digitized,
)
from raser.core.digitizer.settings import DigitizerSettings
from raser.core.readout.waveforms import (
    EventWaveforms,
    append_waveforms,
    write_noise_spectra,
)

NAMES = ["a", "b"]
EDGES = ["rising", "falling"]
ADC = DigitizerFileSettings(62.5e-12, 0.04 / 256, 0.0, 8, 2, "adc", 1e-9, "config")
UNSET = replace(ADC, lsb_V=np.nan, offset_V=np.nan, range_from="none")
IDEAL = replace(UNSET, bits=0, channels=0, ideal=True, range_from="ideal")
ROW = EventDigitized(
    1,
    np.array([[0, 23, 255]], dtype=np.int16),
    np.array([1]),
    np.array([-1e-9]),
    ["b"],
    np.array([False]),
)
AUTO = DigitizerSettings(2, 8, 16, "none", None, 0.0, 16, None, None)


def _same_contents(left, right):
    with h5py.File(left) as a, h5py.File(right) as b:
        assert list(a) == list(b)
        for key in a:
            assert a[key].chunks == b[key].chunks
            assert a[key].compression == b[key].compression
            assert a[key].maxshape == b[key].maxshape
        for x, y in [(a, b), (a.attrs, b.attrs)]:
            assert list(x) == list(y)
            for key in x:
                u, v = np.asarray(x[key]), np.asarray(y[key])
                assert u.dtype == v.dtype and u.shape == v.shape
                if u.dtype.hasobject:
                    assert np.array_equal(u, v)
                else:
                    assert u.tobytes() == v.tobytes()


@pytest.mark.parametrize("settings", [ADC, IDEAL, UNSET])
def test_one_open_file_matches_single_appends(tmp_path, settings):
    once = tmp_path / "once.h5"
    batch = tmp_path / "batch.h5"
    row = ROW
    if settings.ideal:
        row = replace(
            ROW,
            code=None,
            clipped=np.array([0]),
            voltage=np.array([[-0.0, -0.02, 0.01]]),
        )
    rows = (
        []
        if settings == UNSET
        else [row, replace(row, event=2, electrodes=["a"], noise_only=np.array([True]))]
    )
    create_digitized(once, NAMES, settings, EDGES)
    for record in rows:
        append_digitized(once, NAMES, settings, record, EDGES)
    with patch.object(h5py, "File", wraps=h5py.File) as opened:
        with DigitizedWriter(batch, NAMES, settings, EDGES) as writer:
            assert not batch.exists()
            writer.create()
            for record in rows:
                writer.append(record)
            assert opened.call_count == 1
    _same_contents(once, batch)
    with h5py.File(batch) as file:
        assert file["voltage" if settings.ideal else "code"].compression == "gzip"
        assert file["index"][:].tolist() == ([1, 0] if rows else [])
        assert file["event"][:].tolist() == ([1, 2] if rows else [])


def test_validate_before_creation_and_reject_reuse_after_close(tmp_path):
    path = tmp_path / "new.h5"
    with pytest.raises(ValueError, match="pulse_edge"):
        DigitizedWriter(path, NAMES, ADC, ["rising"])
    with pytest.raises(ValueError, match="bits"):
        DigitizedWriter(path, NAMES, replace(ADC, bits=0), EDGES)
    with DigitizedWriter(path, NAMES, UNSET, EDGES) as writer:
        with pytest.raises(ValueError, match="range is not set"):
            writer.append(ROW)
    with DigitizedWriter(path, NAMES, ADC, EDGES) as writer:
        with pytest.raises(ValueError, match="t0"):
            writer.append(replace(ROW, t0=np.array([np.inf])))
    assert not path.exists()
    writer.close()
    for attempt in (writer.create, lambda: writer.append(ROW), writer.__enter__):
        with pytest.raises(ValueError) as caught:
            attempt()
        assert str(caught.value) == f"{path}: writer is closed"
    assert not path.exists()


def test_existing_header_is_checked_once_before_extending(tmp_path):
    path = tmp_path / "resume.h5"
    ref = tmp_path / "ref.h5"
    for target in (path, ref):
        append_digitized(target, NAMES, ADC, ROW, EDGES)
    for attrs, edges in [
        (replace(ADC, device="other"), EDGES),
        (ADC, EDGES[::-1]),
        (IDEAL, EDGES),
    ]:
        with DigitizedWriter(path, NAMES, attrs, edges) as writer:
            with pytest.raises(ValueError, match="settings different"):
                writer.create()
        _same_contents(ref, path)
    with DigitizedWriter(path, NAMES, ADC, EDGES) as writer:
        writer.create()
        writer.append(replace(ROW, event=2))
    assert [row.event for row in read_digitized(path).events] == [1, 2]
    create_digitized(path, NAMES, ADC, EDGES)
    assert not read_digitized(path).events


@pytest.mark.parametrize("column", ["t0", "code"])
def test_failed_column_write_rolls_back_even_after_assignment(
    tmp_path, monkeypatch, column
):
    ref = tmp_path / "ref.h5"
    path = tmp_path / "retry.h5"
    assign = h5py.Dataset.__setitem__

    def fail(dataset, key, values):
        assign(dataset, key, values)
        if dataset.name == f"/{column}":
            raise OSError("injected write failure")

    with DigitizedWriter(path, NAMES, ADC, EDGES) as writer:
        writer.append(ROW)
        with monkeypatch.context() as patcher:
            patcher.setattr(h5py.Dataset, "__setitem__", fail)
            with pytest.raises(OSError, match="injected"):
                writer.append(replace(ROW, event=2))
        writer.append(replace(ROW, event=3))
    for number in (1, 3):
        append_digitized(ref, NAMES, ADC, replace(ROW, event=number), EDGES)
    _same_contents(ref, path)


@pytest.fixture
def readout(tmp_path):
    path = tmp_path / "readout.h5"
    for n, value in [(2, 0.013), (1, -0.013)]:
        append_waveforms(
            path,
            ["a"],
            50e-12,
            1e-9,
            EventWaveforms(n, 0.0, np.full((1, 80), value)),
            pulse_edge=["rising"],
        )
    return path


@pytest.mark.parametrize("automatic", [False, True])
def test_job_matches_single_appends_with_known_codes_and_clock_phase(
    tmp_path, readout, automatic
):
    expected = tmp_path / "expected.h5"
    output = tmp_path / "job.h5"
    settings = AUTO if automatic else replace(AUTO, full_scale_V=0.02, offset_V=0.0)
    # The two plateaux span 26 mV, so auto selects 40 mV and fixed clips both.
    attrs = (
        replace(ADC, range_from="waveforms")
        if automatic
        else replace(ADC, lsb_V=0.02 / 256)
    )
    for n, code in enumerate([44, 211] if automatic else [0, 255], start=1):
        phase = np.random.default_rng([29, n, 0, 0]).uniform(0, settings.period_s)
        row = EventDigitized(
            n,
            np.full((1, 64), code, dtype=np.int16),
            np.array([0 if automatic else 64]),
            np.array([phase]),
            ["a"],
            np.array([False]),
        )
        append_digitized(expected, ["a"], attrs, row, ["rising"])
    for _ in range(2):
        job.write_digitized(readout, output, settings, "adc", 29, 0, None)
        _same_contents(expected, output)


def test_auto_reads_waveforms_donor_and_spectra_once(tmp_path, readout):
    donor = tmp_path / "donor.h5"
    append_waveforms(
        donor,
        ["a"],
        50e-12,
        1e-9,
        EventWaveforms(3, 0.0, np.zeros((1, 80))),
        pulse_edge=["rising"],
    )
    write_noise_spectra(readout, [1e3, 3e9, 10e9], np.array([[2e-8, 1e-8, 1e-9]]))
    expected = tmp_path / "two-pass.h5"
    output = tmp_path / "single-pass.h5"
    resolved = job.range_from_readout_files(
        [readout], AUTO, [29], others_per_file=[[donor]]
    )
    job.write_digitized(
        readout,
        expected,
        AUTO,
        "adc",
        29,
        0,
        None,
        resolved_range=resolved,
        others=[donor],
    )
    with (
        patch.object(job, "read_waveforms", wraps=job.read_waveforms) as waveforms,
        patch.object(job, "read_windows", wraps=job.read_windows) as windows,
        patch.object(
            job, "read_noise_spectra", wraps=job.read_noise_spectra
        ) as spectra,
    ):
        job.write_digitized(readout, output, AUTO, "adc", 29, 0, None, others=[donor])
        waveforms.assert_called_once_with(readout)
        windows.assert_called_once_with(donor)
        spectra.assert_called_once_with(readout)
    _same_contents(expected, output)
    assert read_digitized(output).events[-1].noise_only.tolist() == [True]


@pytest.mark.parametrize("failure", ["spool", "create", "append"])
def test_local_spool_closes_during_failure_with_live_traceback(
    tmp_path, readout, failure
):
    stream = job.tempfile.TemporaryFile()
    target, name = (
        (job, "_write_spool_row") if failure == "spool" else (DigitizedWriter, failure)
    )
    with (
        stream,
        patch.object(job.tempfile, "TemporaryFile", return_value=stream),
        patch.object(target, name, side_effect=OSError("injected")),
    ):
        with pytest.raises(OSError, match="injected") as caught:
            job.write_digitized(readout, tmp_path / "out.h5", AUTO, "adc", 29, 0, None)
        assert caught.value is not None and stream.closed

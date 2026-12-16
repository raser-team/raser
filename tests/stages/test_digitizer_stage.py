from pathlib import Path

import gc
import json
import re
import tracemalloc
from dataclasses import replace

import h5py
import numpy as np
import pytest

from raser.core.digitizer.bandwidth import bandlimited_interpolate
from raser.core.digitizer.job import write_digitized
from raser.core.digitizer.settings import DigitizerSettings
from raser.core.digitizer import job as digitizer_job
from raser.supports.components import load_component
from raser.core.digitizer.digital_waveforms import read_digitized
from raser.core.digitizer.quantize import to_volts
from raser.core.readout.waveforms import EventWaveforms
from raser.core.readout.waveforms import append_waveforms
from raser.core.readout.waveforms import write_noise_spectra
from raser.core.trigger.conditions import TriggerConditions
from raser.core.trigger.job import write_triggered
from raser.lifecycle.experiment import ONE, REFERENCE, Slot
from raser.lifecycle.workflow import (
    _read_by,
    flat,
    job_nodes,
    read_config,
    written_config,
)
from raser.stages.chain import Chain
from raser.stages.digitizer import digitized, digitized_point

SOURCE = Path(__file__).resolve().parents[2] / "src" / "raser"

DT_S = 50e-12
BINS = 200
# pulse of the traces, V: down from the bin 50 on
PULSE_V = -0.010
FLAT_V = 0.0


class DigitizerPositions(Chain):
    name = "digitizer_positions"
    devices = {ONE: Slot(positions=("ref", ONE))}


class SharedDetectorDigitizers(Chain):
    name = "shared_detector_digitizers"
    application = True
    devices = {
        "pCT_tracker": Slot(REFERENCE, "pCT_tracker", positions=("front1", "front2")),
        "reference": Slot(REFERENCE, "pCT_tracker", positions=("pCT_tracker",)),
    }


# white noise of 10 mV rms up to the Nyquist frequency of the toy digitizer
FREQUENCIES_HZ = np.linspace(0.0, 10e9, 101)
WHITE_V = np.full(101, 1e-7)


def _trace(amplitude_V: float) -> np.ndarray:
    volts = np.zeros((1, BINS))
    volts[0, 50:] = amplitude_V
    return volts


def write_readout(path: Path, amplitudes_V: dict[int, float]) -> None:
    """A readout file of the electrode "a", one event of the pulse of each amplitude [V],
    and the white noise spectrum."""
    for number, amplitude_V in amplitudes_V.items():
        append_waveforms(
            path,
            ["a"],
            DT_S,
            10 * DT_S,
            EventWaveforms(number, 0.0, _trace(amplitude_V)),
            pulse_edge=["falling"],
        )
    write_noise_spectra(path, FREQUENCIES_HZ, [WHITE_V])


def make_kwargs(tmp_path: Path, *names: str) -> dict:
    """The arguments of a slice whose nodes are the folders of tmp_path, one per name."""
    paths = {}
    for name in ("readout", "digitizer", "trigger", *names):
        folder = tmp_path / name
        folder.mkdir(exist_ok=True)
        paths[name] = str(folder)
    return {
        "_node_paths": paths,
        "_files": {
            "digitizer": json.loads(
                (SOURCE / "components/digitizer/toy.json").read_text(encoding="utf-8")
            )
        },
        "device": "toy",
        "sampling_rate_GSps": 20,
        "full_scale_V": 1.0,
        "offset_V": 0.0,
        # Tests that assert drawn pictures set plots > 0 themselves.
        "plots": 0,
        "seed": 7,
        "job_index": 0,
    }


# Deliberate changes: writing to the readout node, reading another file, the
# plots folder of another node, the plots count ignored.
def test_the_digitized_file_and_pictures_are_written_into_the_node_of_the_slice(
    tmp_path: Path,
) -> None:
    kwargs = make_kwargs(tmp_path)
    kwargs["plots"] = 2
    write_readout(
        tmp_path / "readout" / "readout.h5", {3: PULSE_V, 5: FLAT_V, 8: PULSE_V}
    )

    assert digitized(kwargs) is None

    assert (tmp_path / "digitizer" / "digitizer.h5").exists()
    pictures = sorted(
        path.name for path in (tmp_path / "digitizer" / "plots").glob("*.png")
    )
    assert pictures == ["adc_code.png", "samples_3.png", "samples_5.png"]
    assert not (tmp_path / "readout" / "digitizer.h5").exists()


# Deliberate changes: the codes made of the wrong file, the full scale or the
# period of another component, the lsb taken from the wrong bits.
def test_the_codes_are_the_sampled_pulse_of_the_readout_at_the_sampling_period_of_the_component(
    tmp_path: Path,
) -> None:
    kwargs = make_kwargs(tmp_path)
    write_readout(tmp_path / "readout" / "readout.h5", {3: PULSE_V, 5: FLAT_V})

    digitized(kwargs)

    record = read_digitized(tmp_path / "digitizer" / "digitizer.h5")
    # 50 ps of the readout, 20 GSps of toy: one sample for each bin
    assert record.sampling_period == pytest.approx(DT_S, rel=1e-12, abs=0)
    assert [event.event for event in record.events] == [3, 5]
    volts = to_volts(
        record.events[0].code[0], record.bits, record.lsb_V, record.offset_V
    )
    assert volts.shape == (BINS,)
    # the resampling rings for a few tens of bins on both sides of the step
    assert volts[:20] == pytest.approx(0.0, abs=record.lsb_V)
    assert volts[100:] == pytest.approx(PULSE_V, abs=record.lsb_V)


def test_the_ideal_component_passes_the_readout_through_without_codes(
    tmp_path: Path,
) -> None:
    kwargs = make_kwargs(tmp_path)
    kwargs["plots"] = 2
    kwargs["device"] = "ideal"
    kwargs["_files"]["digitizer"] = json.loads(
        (SOURCE / "components/digitizer/ideal.json").read_text(encoding="utf-8")
    )
    kwargs["sampling_rate_GSps"] = None
    kwargs["full_scale_V"] = None
    kwargs["offset_V"] = None
    volts = np.zeros((1, BINS))
    volts[0, 50:] = 1.0e3
    append_waveforms(
        tmp_path / "readout" / "readout.h5",
        ["a"],
        DT_S,
        10 * DT_S,
        EventWaveforms(3, 0.0, volts),
        pulse_edge=["falling"],
    )

    assert digitized(kwargs) is None

    record = read_digitized(tmp_path / "digitizer" / "digitizer.h5")
    assert record.ideal is True
    assert record.events[0].code is None
    np.testing.assert_array_equal(record.events[0].voltage, volts)
    assert record.range_from == "ideal"
    pictures = sorted(
        path.name for path in (tmp_path / "digitizer" / "plots").glob("*.png")
    )
    assert pictures == ["samples_3.png"]


# Deliberate change: the range of each job set on its own, so the jobs of one
# scan point disagree on lsb_V and offset_V.
def test_a_scan_point_digitizes_every_job_with_one_range(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    jobs = []
    for index, amplitude in enumerate((PULSE_V, 3 * PULSE_V)):
        root = tmp_path / f"job{index}"
        root.mkdir()
        kwargs = make_kwargs(root)
        kwargs["full_scale_V"] = None
        kwargs["offset_V"] = None
        write_readout(root / "readout" / "readout.h5", {1: amplitude, 2: FLAT_V})
        jobs.append(kwargs)

    resolved = digitized_point(jobs)
    assert "the scan point: range from the waveforms" in capsys.readouterr().out

    records = [
        read_digitized(tmp_path / f"job{index}" / "digitizer" / "digitizer.h5")
        for index in range(2)
    ]
    assert resolved.range_from == "waveforms"
    for record in records:
        assert record.range_from == "waveforms"
        assert record.lsb_V == records[0].lsb_V
        assert record.offset_V == records[0].offset_V
    assert records[0].lsb_V == pytest.approx(
        resolved.full_scale_V / (1 << _digitizer_bits()), rel=1e-12
    )


def test_digitized_point_preserves_per_job_plots_and_supports_ideal(
    tmp_path: Path,
) -> None:
    jobs = []
    for index, plot_count in enumerate((0, 1)):
        root = tmp_path / f"ideal_job{index}"
        root.mkdir()
        kwargs = make_kwargs(root)
        kwargs["_files"]["digitizer"] = {"ideal": True}
        kwargs["device"] = "ideal"
        kwargs["sampling_rate_GSps"] = None
        kwargs["full_scale_V"] = None
        kwargs["offset_V"] = None
        kwargs["plots"] = plot_count
        write_readout(root / "readout" / "readout.h5", {1: PULSE_V})
        jobs.append(kwargs)

    assert digitized_point(jobs) is None
    assert not (tmp_path / "ideal_job0" / "digitizer" / "plots").exists()
    assert (tmp_path / "ideal_job1" / "digitizer" / "plots" / "samples_1.png").exists()
    for index in range(2):
        assert (
            read_digitized(
                tmp_path / f"ideal_job{index}" / "digitizer" / "digitizer.h5"
            ).ideal
            is True
        )


def _digitizer_bits() -> int:
    return json.loads(
        (SOURCE / "components/digitizer/toy.json").read_text(encoding="utf-8")
    )["bits"]


# Deliberate change: the check of the position dropped, so that the missing
# file is opened or written.
def test_a_position_without_a_readout_returns_no_events_and_writes_nothing(
    tmp_path: Path,
) -> None:
    kwargs = make_kwargs(tmp_path, "readout.B", "digitizer.B")

    assert digitized(kwargs, "B") == {"events": 0}
    assert list((tmp_path / "digitizer.B").iterdir()) == []


# Deliberate change: the slice of the position reading readout.h5 or writing
# digitizer.h5.
def test_a_position_reads_and_writes_the_files_named_with_it(tmp_path: Path) -> None:
    kwargs = make_kwargs(tmp_path, "readout.A", "digitizer.A")
    kwargs["plots"] = 2
    write_readout(tmp_path / "readout.A" / "readout.A.h5", {1: PULSE_V})

    assert digitized(kwargs, "A") is None

    assert (tmp_path / "digitizer.A" / "digitizer.A.h5").exists()
    assert (tmp_path / "digitizer.A" / "plots" / "samples_1.png").exists()
    assert not (tmp_path / "digitizer" / "digitizer.h5").exists()


@pytest.mark.parametrize(
    "overrides",
    [{}, {f"{ONE}.full_scale_V": 0.012}],
    ids=("shared", "slot-override"),
)
@pytest.mark.parametrize("digitize_point", [False, True], ids=("job", "point"))
def test_full_scale_is_shared_or_overridden_by_slot(
    tmp_path: Path, overrides: dict, digitize_point: bool
) -> None:
    """Every position of the narrower slot clips the same 150 samples."""
    positions = ("ref", ONE)
    workflow = DigitizerPositions.workflow()
    kwargs = make_kwargs(
        tmp_path,
        *(f"{stage}.{at}" for at in positions for stage in ("readout", "digitizer")),
    )
    panel = {
        "device": kwargs["device"],
        "sampling_rate_GSps": kwargs["sampling_rate_GSps"],
        "offset_V": kwargs["offset_V"],
        "full_scale_V": 0.04,
        "plots": 0,
        **overrides,
    }
    (tmp_path / "config.json").write_text(json.dumps({"digitizer": panel}))
    config = read_config(workflow, tmp_path)
    assert written_config(workflow, config)["digitizer"] == panel
    pieces = {piece.name: piece for piece in workflow.slices}
    kwargs.update(flat(workflow, config["set"], "digitizer"))
    kwargs["_files"][ONE] = {"device": {"det_name": "HPK-Si-PiN"}}
    for position in positions:
        write_readout(
            tmp_path / f"readout.{position}" / f"readout.{position}.h5", {1: PULSE_V}
        )
        if digitize_point:
            assert digitized_point([kwargs], position, slot=ONE) is None
        else:
            assert pieces[f"digitizer.{position}"].run(kwargs) is None
        record = read_digitized(
            tmp_path / f"digitizer.{position}" / f"digitizer.{position}.h5"
        )
        assert record.events[0].clipped[0] == (150 if overrides else 0)
        full_scale = panel.get(f"{ONE}.full_scale_V", panel["full_scale_V"])
        assert record.lsb_V * (1 << record.bits) == pytest.approx(full_scale)


def test_full_scale_changes_nodes_only_in_its_slot() -> None:
    workflow = replace(SharedDetectorDigitizers.workflow(), components={}, in_file={})

    def node_ids(full_scale: float) -> dict[str, str]:
        options = {
            "digitizer.full_scale_V": 0.04,
            "digitizer.pCT_tracker.full_scale_V": full_scale,
        }
        reads = {
            piece.name: {**_read_by(workflow, {}, options, k), "axes": {}}
            for k, piece in enumerate(workflow.slices)
        }
        planned = job_nodes(workflow, {"seed": 7, "slices": reads}, 0)
        return {name: node for name, (_, node) in planned.items()}

    before, after = node_ids(0.02), node_ids(0.012)
    assert {name for name in before if before[name] != after[name]} == {
        f"{stage}.{at}"
        for stage in ("digitizer", "trigger", "reconstruction")
        for at in ("front1", "front2")
    }


def test_full_scale_does_not_follow_a_shared_detector_or_position_name(
    tmp_path: Path,
) -> None:
    workflow = SharedDetectorDigitizers.workflow()
    position = "pCT_tracker"
    kwargs = make_kwargs(tmp_path, f"readout.{position}", f"digitizer.{position}")
    detector = load_component("device", "pCT_tracker")[1]
    kwargs["_files"].update(
        {
            "pCT_tracker": {"device": detector},
            "reference": {"device": detector},
        }
    )
    options = {
        "digitizer.full_scale_V": 0.04,
        "digitizer.pCT_tracker.full_scale_V": 0.012,
    }
    kwargs.update(flat(workflow, options, "digitizer"))
    kwargs["plots"] = 0
    write_readout(
        tmp_path / f"readout.{position}" / f"readout.{position}.h5", {1: PULSE_V}
    )

    piece = next(
        piece for piece in workflow.slices if piece.name == f"digitizer.{position}"
    )
    assert piece.run(kwargs) is None

    record = read_digitized(
        tmp_path / f"digitizer.{position}" / f"digitizer.{position}.h5"
    )
    assert record.events[0].clipped[0] == 0
    assert record.lsb_V * (1 << record.bits) == pytest.approx(0.04)


@pytest.mark.parametrize(
    "slot",
    ["device", "digitizer", "plots", "offset_V", "full_scale_V", "sampling_rate_GSps"],
)
def test_full_scale_refuses_slot_names_that_collide_with_digitizer_keys(
    slot: str,
) -> None:
    class CollidingSlot(Chain):
        name = "colliding_digitizer_slot"
        devices = {slot: Slot(), "ref": Slot(REFERENCE, "HPK-Si-LGAD")}

    with pytest.raises(ValueError, match=rf"digitizer\.{slot}.*conflict"):
        CollidingSlot.workflow()


def test_a_missing_component_is_named_in_the_error(tmp_path: Path) -> None:
    kwargs = make_kwargs(tmp_path)
    write_readout(tmp_path / "readout" / "readout.h5", {1: -0.01})
    del kwargs["_files"]["digitizer"]

    with pytest.raises(ValueError, match="digitizer.device"):
        digitized(kwargs)


# Deliberate change: digitized_point(..., position=None) skips missing readout
# files instead of raising before writing any job.
def test_digitized_point_refuses_missing_readout_when_position_is_none(
    tmp_path: Path,
) -> None:
    present = tmp_path / "job_present"
    absent = tmp_path / "job_absent"
    present.mkdir()
    absent.mkdir()
    kw_present = make_kwargs(present)
    kw_absent = make_kwargs(absent)
    write_readout(present / "readout" / "readout.h5", {1: PULSE_V})

    with pytest.raises(FileNotFoundError, match="readout.h5"):
        digitized_point([kw_present, kw_absent])
    assert not (present / "digitizer" / "digitizer.h5").exists()


# Deliberate changes, each red: no window for the missed events; the window at
# the position itself; the 3 times louder spectrum of B; another band.
def test_the_events_a_position_missed_are_windows_of_its_noise_where_another_position_has_them(
    tmp_path: Path,
) -> None:
    kwargs = make_kwargs(
        tmp_path, "readout.A", "digitizer.A", "readout.B", "digitizer.B"
    )
    write_readout(tmp_path / "readout.A" / "readout.A.h5", {1: PULSE_V, 2: PULSE_V})
    for number, t0 in ((2, 0.0), (3, 7e-9), (4, 9e-9)):
        append_waveforms(
            tmp_path / "readout.B" / "readout.B.h5",
            ["a"],
            DT_S,
            10 * DT_S,
            EventWaveforms(number, t0, np.zeros((1, 2 * BINS))),
            pulse_edge=["falling"],
        )
    write_noise_spectra(
        tmp_path / "readout.B" / "readout.B.h5", FREQUENCIES_HZ, [3 * WHITE_V]
    )

    digitized({**kwargs, "plots": 0}, "A")

    file = read_digitized(tmp_path / "digitizer.A" / "digitizer.A.h5")
    events = {event.event: event for event in file.events}
    assert sorted(events) == [1, 2, 3, 4]
    assert not events[1].noise_only.any() and not events[2].noise_only.any()
    for number, t0 in ((3, 7e-9), (4, 9e-9)):
        assert events[number].noise_only.tolist() == [True]
        assert t0 <= events[number].t0[0] < t0 + 50e-12
        assert events[number].code.shape == (1, 2 * BINS)
    noise = np.concatenate(
        [
            to_volts(events[number].code[0], file.bits, file.lsb_V, file.offset_V)
            for number in (3, 4)
        ]
    )
    with h5py.File(tmp_path / "digitizer.A" / "digitizer.A.h5") as written:
        # the windows of the events stored there, and of those drawn
        assert written.attrs["noise_count"].tolist() == [BINS, 2 * BINS]
        sigma, correlation = (
            written.attrs["noise_rms_V"][0],
            written.attrs["noise_correlation"][1, 0],
        )
    assert sigma == pytest.approx(1e-7 * np.sqrt(10e9), rel=0.02)
    assert np.std(noise) == pytest.approx(sigma, rel=0.1)
    # white to the Nyquist frequency: neighbouring samples do not correlate
    assert correlation == pytest.approx(0.0, abs=0.01)


@pytest.mark.parametrize(
    ("device", "rate", "bins", "expected"),
    [
        ("toy", 16, 20_125, 1_610),
        ("ideal", 16, 20_125, 1_610),
        ("ideal", None, 20_125, 10_062),
        ("ideal", None, 20_127, 10_063),
    ],
)
def test_missed_window_uses_the_donor_duration_on_mixed_grids(
    tmp_path: Path, device: str, rate: int | None, bins: int, expected: int
) -> None:
    kwargs = make_kwargs(tmp_path, "readout.A", "digitizer.A", "readout.B")
    kwargs.update(device=device, sampling_rate_GSps=rate, plots=0)
    if device == "ideal":
        kwargs["_files"]["digitizer"] = load_component("digitizer", device)[1]
        kwargs.update(full_scale_V=None, offset_V=None)
    local = tmp_path / "readout.A" / "readout.A.h5"
    append_waveforms(
        local,
        ["a"],
        10e-12,
        1e-9,
        EventWaveforms(1, 0.0, _trace(PULSE_V)),
        pulse_edge=["falling"],
    )
    write_noise_spectra(local, FREQUENCIES_HZ, [WHITE_V])
    start = 7e-9
    append_waveforms(
        tmp_path / "readout.B" / "readout.B.h5",
        ["a"],
        5e-12,
        1e-9,
        EventWaveforms(2, start, np.zeros((1, bins))),
        pulse_edge=["falling"],
    )

    digitized(kwargs, "A")

    path = tmp_path / "digitizer.A" / "digitizer.A.h5"
    record = read_digitized(path)
    missed = record.events[1]
    assert missed.event == 2 and missed.noise_only.tolist() == [True]
    samples = missed.voltage if record.ideal else missed.code
    assert samples.shape == (1, expected)
    assert np.std(samples) > 0
    period = 10e-12 if rate is None else 62.5e-12
    phase = (
        period / 2
        if record.ideal
        else np.random.default_rng([7, 2, 0, 0]).uniform(0, period)
    )
    assert missed.t0[0] == pytest.approx(start + phase, abs=1e-21)
    with h5py.File(path) as written:
        assert expected in written.attrs["noise_count"]


def _donor(path, dt, event, start, bins):
    append_waveforms(
        path,
        ["a"],
        dt,
        100e-12,
        EventWaveforms(event, start, np.zeros((1, bins))),
        pulse_edge=["falling"],
    )


def _missed_windows(tmp_path, others):
    local = tmp_path / "readout.A.h5"
    append_waveforms(
        local,
        ["a"],
        10e-12,
        100e-12,
        EventWaveforms(1, 0.0, _trace(PULSE_V)),
        pulse_edge=["falling"],
    )
    write_noise_spectra(local, FREQUENCIES_HZ, [WHITE_V])
    settings = DigitizerSettings.from_component(
        "toy", load_component("digitizer", "toy")[1], 16, 1.0, 0.0
    )
    target = tmp_path / "digitizer.A.h5"
    write_digitized(local, target, settings, "toy", 7, 0, None, others=others)
    return {event.event: event for event in read_digitized(target).events}


@pytest.mark.parametrize("bins", [24, 25])
def test_missed_window_needs_two_complete_sampling_periods(tmp_path, bins) -> None:
    donor = tmp_path / "readout.B.h5"
    _donor(donor, 5e-12, 2, 7e-9, bins)

    # At 16 GS/s, 120 ps holds one complete period and 125 ps holds two.
    if bins == 24:
        with pytest.raises(ValueError, match="event 2 has 1 sampling points"):
            _missed_windows(tmp_path, [donor])
    else:
        missed = _missed_windows(tmp_path, [donor])[2]
        assert missed.noise_only.tolist() == [True]
        assert missed.code.shape == (1, 2)


@pytest.mark.parametrize(
    ("order", "start", "count"), [("BC", 7e-9, 320), ("CB", 9e-9, 960)]
)
def test_missed_window_uses_the_first_donor_with_the_event(
    tmp_path, order, start, count
) -> None:
    b, c = tmp_path / "readout.B.h5", tmp_path / "readout.C.h5"
    _donor(b, 5e-12, 2, 7e-9, 4000)
    _donor(c, 20e-12, 2, 9e-9, 3000)
    _donor(c, 20e-12, 3, 11e-9, 1500)

    events = _missed_windows(tmp_path, [b, c] if order == "BC" else [c, b])

    for number, t0, samples in ((2, start, count), (3, 11e-9, 480)):
        assert events[number].noise_only.tolist() == [True]
        assert events[number].code.shape == (1, samples)
        assert t0 <= events[number].t0[0] < t0 + 62.5e-12


# Deliberate changes, each red: the readout files of the other positions read
# whole (read_waveforms) to find the windows of the events this position
# missed; read_windows reading voltage besides, by indexing or read_direct.
def test_the_other_positions_give_their_windows_without_their_voltages(
    tmp_path: Path, monkeypatch
) -> None:
    kwargs = make_kwargs(
        tmp_path, "readout.A", "digitizer.A", "readout.B", "digitizer.B"
    )
    write_readout(tmp_path / "readout.A" / "readout.A.h5", {1: PULSE_V})
    append_waveforms(
        tmp_path / "readout.B" / "readout.B.h5",
        ["a"],
        DT_S,
        10 * DT_S,
        EventWaveforms(3, 7e-9, np.zeros((1, 2 * BINS))),
        pulse_edge=["falling"],
    )
    write_noise_spectra(
        tmp_path / "readout.B" / "readout.B.h5", FREQUENCIES_HZ, [WHITE_V]
    )
    voltages = []

    def watch(read):
        def watched(dataset, *args, **kwargs):
            if dataset.name == "/voltage":
                voltages.append(Path(dataset.file.filename).name)
            return read(dataset, *args, **kwargs)

        return watched

    for method in ("__getitem__", "read_direct"):
        monkeypatch.setattr(h5py.Dataset, method, watch(getattr(h5py.Dataset, method)))

    digitized({**kwargs, "plots": 0}, "A")

    # the samples of A are read, those of B are not; its shape may be
    assert voltages == ["readout.A.h5"]
    events = {
        event.event: event
        for event in read_digitized(tmp_path / "digitizer.A" / "digitizer.A.h5").events
    }
    assert events[3].noise_only.tolist() == [True]
    assert 7e-9 <= events[3].t0[0] < 7e-9 + 50e-12
    assert events[3].code.shape == (1, 2 * BINS)


def _float_event(file) -> None:
    del file["event"]
    file["event"] = [float("nan")]


def _long_count(file) -> None:
    file["count"][0] = 2 * BINS


def _short_stored(file) -> None:
    del file["stored"]
    file.create_dataset("stored", data=np.zeros(0, dtype="int64"))


def _short_index(file) -> None:
    file["index"].resize((0,))


def _wrapping_count(file) -> None:
    """Events 2 and 61 of 4 and 1 traces, 1000 samples; 4 * (2**62 + 150) + 400
    wraps to 1000 in int64."""
    for name, values in (
        ("event", [2, 61]),
        ("t0", [0.0, 0.0]),
        ("count", [2**62 + 150, 400]),
        ("stored", [4, 1]),
        ("index", [0] * 5),
        ("voltage", np.zeros(1000)),
    ):
        del file[name]
        file[name] = np.asarray(
            values, dtype="float64" if name in ("t0", "voltage") else "int64"
        )


def _uint64_count(file) -> None:
    """An event of no trace whose bins, 2**64 - 1 in uint64, are -1 in int64."""
    for name, values in (("count", [2**64 - 1]), ("stored", [0])):
        del file[name]
        file[name] = np.asarray(values, dtype="uint64")
    for name in ("index", "voltage"):
        file[name].resize((0,))


def _empty_2d_index(file) -> None:
    del file["index"]
    file["index"] = np.empty((1, 0), dtype="int64")


def _scalar_index(file) -> None:
    del file["index"]
    file["index"] = 0


def _null_stored(file) -> None:
    del file["stored"]
    file["stored"] = h5py.Empty("int64")


# Deliberate changes, each red: read_windows casting event and count with
# astype(int) and checking only that the datasets exist; not comparing the
# traces of stored with the length of index; multiplying stored and count in
# int64; reading the length of index of any shape; casting count to int64
# unchecked.
@pytest.mark.parametrize(
    "corrupt, column",
    [
        (_float_event, "column event holds float64"),
        (_long_count, "give 400 samples, voltage has 200"),
        (_short_stored, "not one row per event"),
        (_short_index, "adds up to 1 traces, index has 0"),
        (_wrapping_count, "give 18446744073709552616 samples, voltage has 1000"),
        (_uint64_count, "column count holds values beyond 9223372036854775807"),
        (
            _empty_2d_index,
            r"column index is of the shape \(1, 0\), not one-dimensional",
        ),
        (_scalar_index, r"column index is of the shape \(\), not one-dimensional"),
        (_null_stored, "column stored is empty, of no shape, not one-dimensional"),
    ],
)
def test_the_window_index_of_another_position_is_refused_when_broken(
    tmp_path: Path, corrupt, column
) -> None:
    kwargs = make_kwargs(
        tmp_path, "readout.A", "digitizer.A", "readout.B", "digitizer.B"
    )
    write_readout(tmp_path / "readout.A" / "readout.A.h5", {2: PULSE_V})
    other = tmp_path / "readout.B" / "readout.B.h5"
    write_readout(other, {61: PULSE_V})
    with h5py.File(other, "a") as file:
        corrupt(file)

    with pytest.raises(ValueError, match=column) as error:
        digitized({**kwargs, "plots": 0}, "A")

    assert str(other) in str(error.value)
    assert not (tmp_path / "digitizer.A" / "digitizer.A.h5").exists()


# Using the whole record or a fixed baseline for both windows breaks this check.
@pytest.mark.parametrize("points", [26, 240])
def test_baseline_rms_uses_the_pre_window_after_bandwidth_limiting(
    tmp_path: Path, points: int
) -> None:
    kwargs = make_kwargs(tmp_path)
    device = json.loads((SOURCE / "components/digitizer/MXR608A.json").read_text())
    kwargs["_files"]["digitizer"] = device
    kwargs.update(device="MXR608A", sampling_rate_GSps=16, plots=0)
    period = 1 / 16e9
    readout = tmp_path / "readout" / "readout.h5"
    append_waveforms(
        readout,
        ["top"],
        5e-12,
        points * period,
        EventWaveforms(1, 0.0, np.empty((0, 4000)), []),
        pulse_edge=["rising"],
    )
    write_noise_spectra(readout, FREQUENCIES_HZ, [WHITE_V])
    digitized(kwargs)

    # White input up to 10 GHz. The 6 GHz brick wall gives a sinc covariance.
    bandwidth = 6e9
    lag = np.arange(1, points)
    covariance = WHITE_V[0] ** 2 * bandwidth * np.sinc(2 * bandwidth * period * lag)
    variance = points * WHITE_V[0] ** 2 * bandwidth + 2 * np.dot(
        points - lag, covariance
    )
    with h5py.File(tmp_path / "digitizer" / "digitizer.h5") as file:
        sigma_b = file.attrs["noise_baseline_rms_V"][0, 0]
    assert sigma_b == pytest.approx(np.sqrt(variance) / points, rel=1e-7)


# Deliberate change: dropping slot full-scale override, skipping others noise
# windows, or dropping L79 trigger rail check breaks this combined test.
def test_slot_full_scale_override_combines_with_sb_noise_windows_and_adc_entry(
    tmp_path: Path,
) -> None:
    kwargs = make_kwargs(
        tmp_path, "readout.A", "digitizer.A", "readout.B", "digitizer.B"
    )
    kwargs.update(full_scale_V=0.08, offset_V=0.0, plots=0, **{"B.full_scale_V": 0.02})
    write_readout(tmp_path / "readout.A" / "readout.A.h5", {1: PULSE_V, 2: PULSE_V})
    write_readout(tmp_path / "readout.B" / "readout.B.h5", {1: PULSE_V})

    digitized(kwargs, "B", slot="B")

    digitizer_b = tmp_path / "digitizer.B" / "digitizer.B.h5"
    written = read_digitized(digitizer_b, "digitizer.B")
    assert [event.event for event in written.events] == [1, 2]
    assert written.events[0].noise_only.tolist() == [False]
    assert written.events[1].noise_only.tolist() == [True]
    assert written.lsb_V == pytest.approx(0.02 / (1 << written.bits))
    with h5py.File(digitizer_b) as file:
        for attr in (
            "noise_rms_V",
            "noise_count",
            "noise_correlation",
            "noise_baseline_rms_V",
        ):
            assert attr in file.attrs
    # -0.025 V fits common 0.08 V rails [-0.04, 0.04] but lies outside B's 0.02 V rails [-0.01, 0.01].
    cond = TriggerConditions.from_settings(
        {
            "mode": "edge",
            "source": "CH1",
            "slope": "falling",
            "level_V": -0.025,
            "channels": None,
        }
    )
    with pytest.raises(ValueError, match="outside the -0.01 V to 0.01 V"):
        write_triggered(
            digitizer_b,
            tmp_path / "trigger.B.h5",
            cond,
            tmp_path / "plots",
            slot="digitizer.B",
        )


@pytest.mark.parametrize("through_slice", [True, False], ids=("slice", "direct"))
def test_offset_is_overridden_by_slot_and_each_slot_centres_its_codes(
    tmp_path: Path, through_slice: bool
) -> None:
    """Two slots with different offset_V centre their codes on their own."""
    workflow = SharedDetectorDigitizers.workflow()
    offsets = {"pCT_tracker": 0.005, "reference": -0.005}
    panel = {
        "device": "toy",
        "sampling_rate_GSps": 20,
        "full_scale_V": 0.04,
        "offset_V": 0.0,
        "plots": 0,
        **{f"{slot}.offset_V": value for slot, value in offsets.items()},
    }
    (tmp_path / "config.json").write_text(json.dumps({"digitizer": panel}))
    config = read_config(workflow, tmp_path)
    assert written_config(workflow, config)["digitizer"] == panel
    pieces = {piece.name: piece for piece in workflow.slices}
    detector = load_component("device", "pCT_tracker")[1]
    for slot, position in (("pCT_tracker", "front1"), ("reference", "pCT_tracker")):
        kwargs = make_kwargs(tmp_path, f"readout.{position}", f"digitizer.{position}")
        kwargs["_files"].update(
            {"pCT_tracker": {"device": detector}, "reference": {"device": detector}}
        )
        kwargs.update(flat(workflow, config["set"], "digitizer"))
        write_readout(
            tmp_path / f"readout.{position}" / f"readout.{position}.h5",
            {1: offsets[slot]},
        )
        if through_slice:
            assert pieces[f"digitizer.{position}"].run(kwargs) is None
        else:
            assert digitized(kwargs, position, slot=slot) is None
        record = read_digitized(
            tmp_path / f"digitizer.{position}" / f"digitizer.{position}.h5"
        )
        assert record.offset_V == pytest.approx(offsets[slot], abs=0)
        volts = to_volts(
            record.events[0].code[0], record.bits, record.lsb_V, record.offset_V
        )
        # the flat input is read back at its own value, a few lsb of ringing aside
        assert np.median(volts[-50:]) == pytest.approx(
            offsets[slot], abs=10 * record.lsb_V
        )
        # and sits near the middle code: the range is centred on the slot's offset_V
        middle = 1 << (record.bits - 1)
        assert abs(np.median(record.events[0].code[0][-50:]) - middle) < 10


def test_offset_refuses_a_slot_that_does_not_exist(tmp_path: Path) -> None:
    workflow = SharedDetectorDigitizers.workflow()
    panel = {
        "device": "toy",
        "sampling_rate_GSps": 20,
        "full_scale_V": 0.04,
        "offset_V": 0.0,
        "plots": 0,
        "nowhere.offset_V": 0.01,
    }
    (tmp_path / "config.json").write_text(json.dumps({"digitizer": panel}))
    with pytest.raises(ValueError, match="nowhere.offset_V"):
        read_config(workflow, tmp_path)


def _slot_range(tmp_path: Path, common: tuple, slot_keys: dict, device="toy"):
    """The digitized file of one position whose slot overrides the common range."""
    kwargs = make_kwargs(tmp_path, "readout.front1", "digitizer.front1")
    kwargs["device"] = device
    kwargs["_files"]["digitizer"] = json.loads(
        (SOURCE / f"components/digitizer/{device}.json").read_text(encoding="utf-8")
    )
    kwargs["full_scale_V"], kwargs["offset_V"] = common
    kwargs.update({f"pCT_tracker.{key}": value for key, value in slot_keys.items()})
    write_readout(tmp_path / "readout.front1" / "readout.front1.h5", {1: PULSE_V})
    assert digitized(kwargs, "front1", slot="pCT_tracker") is None
    return read_digitized(tmp_path / "digitizer.front1" / "digitizer.front1.h5")


@pytest.mark.parametrize(
    ("common", "slot_keys", "range_from", "full_scale", "offset"),
    [
        # explicit null in both slot keys overrides a numeric common pair
        (
            (0.04, -0.01),
            {"full_scale_V": None, "offset_V": None},
            "waveforms",
            None,
            None,
        ),
        # numbers in both slot keys fix the range over a null common pair
        (
            (None, None),
            {"full_scale_V": 0.012, "offset_V": 0.005},
            "config",
            0.012,
            0.005,
        ),
        # each key is inherited on its own
        ((0.04, -0.01), {"offset_V": 0.005}, "config", 0.04, 0.005),
        ((0.04, -0.01), {"full_scale_V": 0.012}, "config", 0.012, -0.01),
        # an unpaired common key is completed by the slot
        ((0.04, None), {"offset_V": 0.005}, "config", 0.04, 0.005),
        ((None, -0.01), {"full_scale_V": 0.012}, "config", 0.012, -0.01),
    ],
)
def test_slot_range_keys_are_inherited_one_by_one(
    tmp_path: Path, common, slot_keys, range_from, full_scale, offset
) -> None:
    record = _slot_range(tmp_path, common, slot_keys)

    assert record.range_from == range_from
    if range_from == "config":
        assert record.lsb_V * (1 << record.bits) == pytest.approx(full_scale, rel=1e-12)
        assert record.offset_V == pytest.approx(offset, abs=0)
    else:
        # The sampled step needs just over 12 mV and is centred near -5 mV.
        assert record.offset_V == -0.005
        assert record.lsb_V * (1 << record.bits) == 0.02
        codes = record.events[0].code
        volts = to_volts(codes, record.bits, record.lsb_V, record.offset_V)
        times = record.events[0].t0[0] + np.arange(BINS) * DT_S
        expected = bandlimited_interpolate(_trace(PULSE_V), DT_S, "none", None, times)
        np.testing.assert_allclose(volts, expected, rtol=0, atol=record.lsb_V / 2)
        assert record.events[0].clipped.tolist() == [0]


@pytest.mark.parametrize(
    ("common", "slot_keys", "named"),
    [
        ((0.04, -0.01), {"offset_V": False}, "digitizer.pCT_tracker.offset_V"),
        (
            (0.04, -0.01),
            {"full_scale_V": "0.012"},
            "digitizer.pCT_tracker.full_scale_V",
        ),
        # one number and one null: both keys that gave them
        (
            (0.04, -0.01),
            {"full_scale_V": 0.012, "offset_V": None},
            "digitizer.pCT_tracker.full_scale_V and digitizer.pCT_tracker.offset_V",
        ),
        (
            (0.04, -0.01),
            {"offset_V": None},
            "digitizer.full_scale_V and digitizer.pCT_tracker.offset_V",
        ),
        (
            (None, None),
            {"full_scale_V": None, "offset_V": 0.005},
            "digitizer.pCT_tracker.full_scale_V and digitizer.pCT_tracker.offset_V",
        ),
        # a number out of range
        (
            (0.04, -0.01),
            {"full_scale_V": 0},
            "key 'digitizer.pCT_tracker.full_scale_V' must give a positive",
        ),
        (
            (0.04, -0.01),
            {"offset_V": 1e20},
            "keys 'digitizer.full_scale_V' and 'digitizer.pCT_tracker.offset_V' "
            "must give finite ADC rails",
        ),
    ],
)
def test_a_bad_slot_range_names_the_slot_key(
    tmp_path: Path, common, slot_keys, named: str
) -> None:
    with pytest.raises(ValueError, match=named.replace(".", r"\.")):
        _slot_range(tmp_path, common, slot_keys)


# Deliberate changes: the ideal check made on the common keys instead of the
# pair of the slot, or naming the common keys.
def test_an_ideal_slot_needs_its_own_pair_null(tmp_path: Path) -> None:
    (tmp_path / "null").mkdir()
    (tmp_path / "numbers").mkdir()
    record = _slot_range(
        tmp_path / "null",
        (0.04, -0.01),
        {"full_scale_V": None, "offset_V": None},
        device="ideal",
    )
    assert record.range_from == "ideal"
    assert record.events[0].code is None

    with pytest.raises(
        ValueError,
        match=r"leave digitizer\.pCT_tracker\.full_scale_V and "
        r"digitizer\.pCT_tracker\.offset_V null",
    ):
        _slot_range(
            tmp_path / "numbers",
            (None, None),
            {"full_scale_V": 0.012, "offset_V": 0.005},
            device="ideal",
        )


@pytest.mark.parametrize("key", ["full_scale_V", "offset_V"])
@pytest.mark.parametrize("by_slot", [False, True], ids=("common", "slot"))
def test_an_integer_too_large_for_a_float_names_its_key(
    tmp_path: Path, key: str, by_slot: bool
) -> None:
    kwargs = make_kwargs(tmp_path, "readout.front1", "digitizer.front1")
    kwargs["full_scale_V"], kwargs["offset_V"] = 0.04, -0.01
    if by_slot:
        kwargs[f"pCT_tracker.{key}"] = 10**309
        named = f"digitizer.pCT_tracker.{key}"
    else:
        kwargs[key] = 10**309
        named = f"digitizer.{key}"
    write_readout(tmp_path / "readout.front1" / "readout.front1.h5", {1: PULSE_V})
    with pytest.raises(ValueError, match=re.escape(f"key '{named}' must be finite")):
        digitized(kwargs, "front1", slot="pCT_tracker")


def test_a_flat_slot_waveform_names_the_slot_keys_not_the_common_ones(
    tmp_path: Path,
) -> None:
    kwargs = make_kwargs(tmp_path, "readout.front1", "digitizer.front1")
    kwargs["full_scale_V"], kwargs["offset_V"] = 0.04, -0.01
    kwargs.update({"pCT_tracker.full_scale_V": None, "pCT_tracker.offset_V": None})
    write_readout(tmp_path / "readout.front1" / "readout.front1.h5", {1: 0.0})
    with pytest.raises(
        ValueError,
        match=r"digitizer\.pCT_tracker\.full_scale_V and "
        r"digitizer\.pCT_tracker\.offset_V",
    ):
        digitized(kwargs, "front1", slot="pCT_tracker")


def test_plots_zero_memory_does_not_grow_with_event_count_and_plots_positive_draws_all_codes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    electrodes = ["a", "b", "c", "d"]
    n_events = 120
    trace = np.zeros((len(electrodes), BINS), dtype=np.float64)
    trace[:, 50:] = PULSE_V

    zero_dir = tmp_path / "zero"
    zero_dir.mkdir()
    kwargs_zero = make_kwargs(zero_dir)
    kwargs_zero["plots"] = 0
    for number in range(1, n_events + 1):
        append_waveforms(
            zero_dir / "readout" / "readout.h5",
            electrodes,
            DT_S,
            10 * DT_S,
            EventWaveforms(number, 0.0, trace),
            pulse_edge=["falling"] * len(electrodes),
        )

    live_bytes: list[int] = []
    real_append = digitizer_job.append_digitized

    def observe_live_memory(path, names, attributes, record, pulse_edge):
        if len(live_bytes) in (0, n_events - 1):
            gc.collect()
            live_bytes.append(tracemalloc.get_traced_memory()[0])
        else:
            live_bytes.append(-1)
        return real_append(path, names, attributes, record, pulse_edge)

    monkeypatch.setattr(digitizer_job, "append_digitized", observe_live_memory)
    was_tracing = tracemalloc.is_tracing()
    if not was_tracing:
        tracemalloc.start()
    try:
        digitized(kwargs_zero)
    finally:
        if not was_tracing:
            tracemalloc.stop()

    assert len(live_bytes) == n_events
    retained_if_buffered = (
        (n_events - 1) * len(electrodes) * BINS * np.dtype(np.int16).itemsize
    )
    assert live_bytes[-1] - live_bytes[0] < retained_if_buffered // 2
    assert list((zero_dir / "digitizer" / "plots").glob("*.png")) == []

    monkeypatch.undo()
    drawn: list[np.ndarray] = []
    real_draw_adc_code = digitizer_job.draw_adc_code

    def observe_draw_adc_code(plot_path, codes, names, bits):
        drawn.append(np.asarray(codes).copy())
        assert names == [f"CH{place + 1}" for place in range(len(codes))]
        return real_draw_adc_code(plot_path, codes, names, bits)

    monkeypatch.setattr(digitizer_job, "draw_adc_code", observe_draw_adc_code)
    positive_dir = tmp_path / "positive"
    positive_dir.mkdir()
    kwargs_pos = make_kwargs(positive_dir)
    kwargs_pos["plots"] = 2
    write_readout(
        positive_dir / "readout" / "readout.h5",
        {1: -0.01, 2: -0.02, 3: -0.015, 4: -0.012},
    )
    digitized(kwargs_pos)

    assert len(drawn) == 1
    # one row of codes per channel, the events one after the other
    file_codes = np.concatenate(
        [
            event.code
            for event in read_digitized(
                positive_dir / "digitizer" / "digitizer.h5"
            ).events
        ],
        axis=1,
    )
    assert np.array_equal(drawn[0], file_codes)
    pictures = sorted(
        path.name for path in (positive_dir / "digitizer" / "plots").glob("*.png")
    )
    assert pictures == ["adc_code.png", "samples_1.png", "samples_2.png"]


def test_together_spool_samples_once_includes_pure_noise_and_cleans_temp_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Shared auto-range includes pure-noise windows, samples once via spool,
    matches two-pass bit-for-bit, and leaves zero temp files on success or error."""
    import tempfile

    from raser.core.digitizer.job import (
        range_from_readout_files,
        write_digitized,
    )
    from raser.stages import digitizer as digitizer_stage

    spool_dir = tmp_path / "spool_tmp"
    spool_dir.mkdir()
    real_temp_file = tempfile.TemporaryFile

    class _ObservedStream:
        def __init__(self, inner) -> None:
            self._inner = inner
            self.written_bytes = 0

        def write(self, data: bytes) -> int:
            written = self._inner.write(data)
            self.written_bytes += written
            return written

        def __getattr__(self, name: str):
            return getattr(self._inner, name)

    observed_streams: list[_ObservedStream] = []

    def tracked_temp_file(*args, **kwargs_in):
        kwargs_in.setdefault("dir", spool_dir)
        wrapped = _ObservedStream(real_temp_file(*args, **kwargs_in))
        observed_streams.append(wrapped)
        return wrapped

    monkeypatch.setattr(digitizer_job.tempfile, "TemporaryFile", tracked_temp_file)

    # Two positions: A has weak pulse on event 1; B misses event 1 and draws stronger noise.
    kwargs = make_kwargs(
        tmp_path, "readout.A", "digitizer.A", "readout.B", "digitizer.B"
    )
    kwargs.update(full_scale_V=None, offset_V=None, plots=0)
    kwargs["_slice_seeds"] = {"digitizer.A": 101, "digitizer.B": 202}
    rdo_a = tmp_path / "readout.A" / "readout.A.h5"
    rdo_b = tmp_path / "readout.B" / "readout.B.h5"
    write_readout(rdo_a, {1: -0.002})
    # B has no stored event 1 (empty readout with spectra so it gets a pure-noise window from A)
    from raser.core.readout.waveforms import create_waveforms

    create_waveforms(rdo_b, ["top"], DT_S, 10 * DT_S, pulse_edge=["falling"])
    write_noise_spectra(rdo_b, FREQUENCIES_HZ, [WHITE_V * 20.0])

    sample_calls = 0
    noise_calls = 0
    real_sample = digitizer_job.sample
    real_noise = digitizer_job.noise_volts

    def count_sample(*args, **kwargs_in):
        nonlocal sample_calls
        sample_calls += 1
        return real_sample(*args, **kwargs_in)

    def count_noise(*args, **kwargs_in):
        nonlocal noise_calls
        noise_calls += 1
        return real_noise(*args, **kwargs_in)

    monkeypatch.setattr(digitizer_job, "sample", count_sample)
    monkeypatch.setattr(digitizer_job, "noise_volts", count_noise)

    for pos, seed in (("A", 101), ("B", 202)):
        digitized({**kwargs, "seed": seed}, pos, together=("A", "B"))

    # Single-pass reuse: A sampled once, B noise drawn once.
    assert sample_calls == 1
    assert noise_calls == 1
    assert len(observed_streams) == 2
    assert sum(stream.written_bytes for stream in observed_streams) > 0
    assert all(stream.closed for stream in observed_streams)
    assert all(spool == {} for _, spool in digitizer_stage._ranges_together.values())
    assert list(spool_dir.iterdir()) == []

    # Zero clipping on both signal and pure-noise windows, and bit-for-bit match vs two-pass.
    dig_a = read_digitized(tmp_path / "digitizer.A" / "digitizer.A.h5")
    dig_b = read_digitized(tmp_path / "digitizer.B" / "digitizer.B.h5")
    assert dig_a.lsb_V == dig_b.lsb_V and dig_a.offset_V == dig_b.offset_V
    assert int(dig_a.events[0].clipped[0]) == 0
    assert int(dig_b.events[0].clipped[0]) == 0 and bool(dig_b.events[0].noise_only[0])

    # Two-pass reference (spool=None) must match codes and calibration bit-for-bit.
    _, _, settings = digitizer_stage._settings(kwargs)
    ref_range = range_from_readout_files(
        [str(rdo_a), str(rdo_b)],
        settings,
        [101, 202],
        same_job=True,
        others_per_file=[[str(rdo_b)], [str(rdo_a)]],
        spool=None,
    )
    ref_b_path = tmp_path / "ref_B.h5"
    write_digitized(
        str(rdo_b),
        ref_b_path,
        settings,
        "toy",
        202,
        0,
        tmp_path / "ref_plots",
        resolved_range=ref_range,
        others=[str(rdo_a)],
        _spool=None,
    )
    ref_b = read_digitized(ref_b_path)
    assert ref_b.lsb_V == dig_b.lsb_V and ref_b.offset_V == dig_b.offset_V
    np.testing.assert_array_equal(ref_b.events[0].code, dig_b.events[0].code)
    np.testing.assert_array_equal(ref_b.events[0].t0, dig_b.events[0].t0)

    # Exception path: injected failure mid-write closes spool and leaves zero temp files.
    digitizer_stage._clear_ranges_together()
    err_dir = tmp_path / "err_run"
    err_dir.mkdir()
    err_kwargs = make_kwargs(
        err_dir, "readout.A", "digitizer.A", "readout.B", "digitizer.B"
    )
    err_kwargs.update(full_scale_V=None, offset_V=None, plots=0)
    err_kwargs["_slice_seeds"] = {"digitizer.A": 101, "digitizer.B": 202}
    write_readout(err_dir / "readout.A" / "readout.A.h5", {1: -0.002})
    create_waveforms(
        err_dir / "readout.B" / "readout.B.h5",
        ["top"],
        DT_S,
        10 * DT_S,
        pulse_edge=["falling"],
    )
    write_noise_spectra(
        err_dir / "readout.B" / "readout.B.h5", FREQUENCIES_HZ, [WHITE_V * 20.0]
    )

    def boom(*args, **kwargs_in):
        raise RuntimeError("injected write failure")

    monkeypatch.setattr(digitizer_job, "append_digitized", boom)
    with pytest.raises(RuntimeError, match="injected write failure") as exc_info:
        digitized({**err_kwargs, "seed": 101}, "A", together=("A", "B"))
    # Streams must be closed immediately even while the exception traceback is still alive.
    assert exc_info.value is not None
    assert len(observed_streams) == 4
    assert all(stream.closed for stream in observed_streams)
    assert digitizer_stage._ranges_together == {}
    assert list(spool_dir.iterdir()) == []


def test_together_subset_invalidates_cache_when_external_donor_changes(
    tmp_path: Path,
) -> None:
    """Changing an external readout outside `together` invalidates the cached spool."""
    from raser.core.readout.waveforms import (
        EventWaveforms,
        append_waveforms,
        create_waveforms,
    )
    from raser.stages import digitizer as digitizer_stage

    digitizer_stage._clear_ranges_together()
    kwargs = make_kwargs(
        tmp_path,
        "readout.A",
        "digitizer.A",
        "readout.B",
        "digitizer.B",
        "readout.C",
    )
    kwargs.update(full_scale_V=None, offset_V=None, plots=0)
    kwargs["_slice_seeds"] = {"digitizer.A": 11, "digitizer.B": 22}
    write_readout(tmp_path / "readout.A" / "readout.A.h5", {1: -0.01})
    create_waveforms(
        tmp_path / "readout.B" / "readout.B.h5",
        ["top"],
        DT_S,
        10 * DT_S,
        pulse_edge=["falling"],
    )
    write_noise_spectra(
        tmp_path / "readout.B" / "readout.B.h5", FREQUENCIES_HZ, [WHITE_V * 10.0]
    )

    c1 = tmp_path / "readout.C" / "readout.C.h5"
    create_waveforms(c1, ["top"], DT_S, 10 * DT_S, pulse_edge=["falling"])
    append_waveforms(
        c1,
        ["top"],
        DT_S,
        10 * DT_S,
        EventWaveforms(3, 7e-9, np.full((1, 100), -0.02), ["top"]),
        pulse_edge=["falling"],
    )
    digitized({**kwargs, "seed": 11}, "A", together=("A", "B"))

    # Point readout.C to another node providing event 3 with a different window length and t0.
    c2_dir = tmp_path / "readout.C2"
    c2_dir.mkdir()
    c2 = c2_dir / "readout.C.h5"
    create_waveforms(c2, ["top"], DT_S, 10 * DT_S, pulse_edge=["falling"])
    append_waveforms(
        c2,
        ["top"],
        DT_S,
        10 * DT_S,
        EventWaveforms(3, 9e-9, np.full((1, 200), -0.02), ["top"]),
        pulse_edge=["falling"],
    )
    kwargs_c2 = {
        **kwargs,
        "_node_paths": {**kwargs["_node_paths"], "readout.C": str(c2_dir)},
    }
    digitized({**kwargs_c2, "seed": 22}, "B", together=("A", "B"))

    dig_b = read_digitized(tmp_path / "digitizer.B" / "digitizer.B.h5")
    ev3 = next(ev for ev in dig_b.events if ev.event == 3)
    assert ev3.code.shape[1] == 200
    assert ev3.t0[0] >= 9e-9
    digitizer_stage._clear_ranges_together()


def test_digitized_point_includes_other_position_noise_windows(tmp_path: Path) -> None:
    """Point-level auto-range includes each job's other-position pure-noise windows."""
    from raser.core.readout.waveforms import create_waveforms

    job = make_kwargs(tmp_path, "readout.A", "digitizer.A", "readout.B")
    job.update(full_scale_V=None, offset_V=None, plots=0, seed=7)
    write_readout(tmp_path / "readout.A" / "readout.A.h5", {1: -0.002})
    write_readout(tmp_path / "readout.B" / "readout.B.h5", {2: -0.1})

    resolved = digitized_point([job], "A")
    assert resolved is not None and resolved.range_from == "waveforms"
    assert resolved.events_seen == 2 and resolved.beyond == 0
    dig_a = read_digitized(tmp_path / "digitizer.A" / "digitizer.A.h5")
    assert [ev.event for ev in dig_a.events] == [1, 2]
    assert [int(ev.clipped[0]) for ev in dig_a.events] == [0, 0]

    # Empty A with noise spectra + hit B must also resolve a range instead of raising.
    empty_dir = tmp_path / "empty_a"
    empty_dir.mkdir()
    job2 = make_kwargs(empty_dir, "readout.A", "digitizer.A", "readout.B")
    job2.update(full_scale_V=None, offset_V=None, plots=0, seed=7)
    create_waveforms(
        empty_dir / "readout.A" / "readout.A.h5",
        ["top"],
        DT_S,
        10 * DT_S,
        pulse_edge=["falling"],
    )
    write_noise_spectra(
        empty_dir / "readout.A" / "readout.A.h5", FREQUENCIES_HZ, [WHITE_V * 20.0]
    )
    write_readout(empty_dir / "readout.B" / "readout.B.h5", {2: -0.1})

    resolved2 = digitized_point([job2], "A")
    assert resolved2 is not None and resolved2.range_from == "waveforms"
    dig_a2 = read_digitized(empty_dir / "digitizer.A" / "digitizer.A.h5")
    assert [int(ev.clipped[0]) for ev in dig_a2.events] == [0]


def test_spool_closes_immediately_on_print_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An exception while printing the resolved range still closes all spool streams."""
    import builtins
    import tempfile

    from raser.stages import digitizer as digitizer_stage

    digitizer_stage._clear_ranges_together()
    real_temp_file = tempfile.TemporaryFile
    streams = []

    def track_temp(*args, **kwargs_in):
        s = real_temp_file(*args, **kwargs_in)
        streams.append(s)
        return s

    monkeypatch.setattr(digitizer_job.tempfile, "TemporaryFile", track_temp)
    kwargs = make_kwargs(
        tmp_path, "readout.A", "digitizer.A", "readout.B", "digitizer.B"
    )
    kwargs.update(full_scale_V=None, offset_V=None, plots=0)
    kwargs["_slice_seeds"] = {"digitizer.A": 101, "digitizer.B": 202}
    write_readout(tmp_path / "readout.A" / "readout.A.h5", {1: -0.01})
    write_readout(tmp_path / "readout.B" / "readout.B.h5", {1: -0.02})

    def fail_print(*args, **kwargs_in):
        raise OSError("broken stdout")

    monkeypatch.setattr(builtins, "print", fail_print)
    with pytest.raises(OSError, match="broken stdout") as exc_info:
        digitized({**kwargs, "seed": 101}, "A", together=("A", "B"))
    assert exc_info.value is not None
    assert len(streams) == 2
    assert all(s.closed for s in streams)
    assert digitizer_stage._ranges_together == {}


def test_digitized_point_shared_target_path_keeps_per_job_others_and_resolve_point_range_accepts_others_per_file(
    tmp_path: Path,
) -> None:
    """Two jobs sharing one target readout path keep distinct donor windows, and
    resolve_point_range accepts explicit per-file donor lists."""
    from raser.core.readout.waveforms import (
        EventWaveforms,
        append_waveforms,
        create_waveforms,
    )
    from raser.stages.digitizer import resolve_point_range

    def _write_donor(path: Path, event_number: int, t0: float, bins: int) -> None:
        create_waveforms(path, ["top"], DT_S, 10 * DT_S, pulse_edge=["falling"])
        append_waveforms(
            path,
            ["top"],
            DT_S,
            10 * DT_S,
            EventWaveforms(event_number, t0, np.full((1, bins), -0.02), ["top"]),
            pulse_edge=["falling"],
        )

    def _run_pair(shared_target: bool, sub: Path):
        sub.mkdir()
        j0_dir = sub / "j0"
        j1_dir = sub / "j1"
        j0_dir.mkdir()
        j1_dir.mkdir()
        job0 = make_kwargs(j0_dir, "readout.A", "digitizer.A", "readout.B")
        job1 = make_kwargs(j1_dir, "readout.A", "digitizer.A", "readout.B")
        job0.update(full_scale_V=None, offset_V=None, plots=0, seed=7)
        job1.update(full_scale_V=None, offset_V=None, plots=0, seed=11)
        rdo_a0 = j0_dir / "readout.A" / "readout.A.h5"
        write_readout(rdo_a0, {1: -0.002})
        if shared_target:
            job1["_node_paths"] = {
                **job1["_node_paths"],
                "readout.A": job0["_node_paths"]["readout.A"],
            }
        else:
            write_readout(j1_dir / "readout.A" / "readout.A.h5", {1: -0.002})
        _write_donor(j0_dir / "readout.B" / "readout.B.h5", 2, 7e-9, 4000)
        _write_donor(j1_dir / "readout.B" / "readout.B.h5", 9, 7e-9, 200)
        resolved = digitized_point([job0, job1], "A")
        dig0 = read_digitized(j0_dir / "digitizer.A" / "digitizer.A.h5")
        dig1 = read_digitized(j1_dir / "digitizer.A" / "digitizer.A.h5")
        return resolved, dig0, dig1, job0, rdo_a0, j0_dir / "readout.B" / "readout.B.h5"

    res_shared, dig0_s, dig1_s, job0_s, rdo_a0, rdo_b0 = _run_pair(
        True, tmp_path / "shared"
    )
    res_indep, dig0_i, dig1_i, _, _, _ = _run_pair(False, tmp_path / "indep")

    assert res_shared is not None and res_indep is not None
    assert res_shared.events_seen == 4 and res_shared.beyond == 0
    assert res_shared.full_scale_V == res_indep.full_scale_V
    assert res_shared.offset_V == res_indep.offset_V
    assert [int(ev.clipped[0]) for ev in dig0_s.events] == [0, 0]
    assert [int(ev.clipped[0]) for ev in dig1_s.events] == [0, 0]
    assert dig0_s.lsb_V == dig0_i.lsb_V and dig0_s.offset_V == dig0_i.offset_V
    for ev_s, ev_i in zip(dig0_s.events, dig0_i.events, strict=True):
        np.testing.assert_array_equal(ev_s.code, ev_i.code)
        np.testing.assert_array_equal(ev_s.t0, ev_i.t0)
    for ev_s, ev_i in zip(dig1_s.events, dig1_i.events, strict=True):
        np.testing.assert_array_equal(ev_s.code, ev_i.code)
        np.testing.assert_array_equal(ev_s.t0, ev_i.t0)

    # Low-level resolve_point_range: explicit others_per_file vs legacy omitted call & length check.
    r_explicit = resolve_point_range(
        [str(rdo_a0)], job0_s, others_per_file=[[str(rdo_b0)]]
    )
    assert (
        r_explicit is not None
        and r_explicit.events_seen == 2
        and r_explicit.beyond == 0
    )
    r_legacy = resolve_point_range([str(rdo_a0)], job0_s)
    assert r_legacy is not None and r_legacy.events_seen == 1
    with pytest.raises(ValueError, match="each readout file needs one others list"):
        resolve_point_range([str(rdo_a0)], job0_s, others_per_file=[])

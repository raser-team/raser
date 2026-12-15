from pathlib import Path

import json
from dataclasses import replace

import numpy as np
import pytest

from raser.supports.components import load_component
from raser.core.digitizer.digital_waveforms import read_digitized
from raser.core.digitizer.quantize import to_volts
from raser.core.readout.waveforms import EventWaveforms
from raser.core.readout.waveforms import append_waveforms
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


def _trace(amplitude_V: float) -> np.ndarray:
    volts = np.zeros((1, BINS))
    volts[0, 50:] = amplitude_V
    return volts


def write_readout(path: Path, amplitudes_V: dict[int, float]) -> None:
    """A readout file of the electrode "a", one event of the pulse of each amplitude [V]."""
    for number, amplitude_V in amplitudes_V.items():
        append_waveforms(
            path,
            ["a"],
            DT_S,
            10 * DT_S,
            EventWaveforms(number, 0.0, _trace(amplitude_V)),
            pulse_edge=["falling"],
        )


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
                Path("src/raser/components/digitizer/toy.json").read_text(
                    encoding="utf-8"
                )
            )
        },
        "device": "toy",
        "sampling_rate_GSps": 20,
        "full_scale_V": 1.0,
        "offset_V": 0.0,
        "plots": 2,
        "seed": 7,
        "job_index": 0,
    }


# Deliberate changes: writing to the readout node, reading another file, the
# plots folder of another node, the plots count ignored.
def test_the_digitized_file_and_pictures_are_written_into_the_node_of_the_slice(
    tmp_path: Path,
) -> None:
    kwargs = make_kwargs(tmp_path)
    write_readout(
        tmp_path / "readout" / "readout.h5", {3: PULSE_V, 5: FLAT_V, 8: PULSE_V}
    )

    assert digitized(kwargs) is None

    assert (tmp_path / "digitizer" / "digitizer.h5").exists()
    pictures = sorted(
        path.name for path in (tmp_path / "digitizer" / "plots").glob("*.png")
    )
    assert pictures == ["codes.png", "samples_3.png", "samples_5.png"]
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
    kwargs["device"] = "ideal"
    kwargs["_files"]["digitizer"] = json.loads(
        Path("src/raser/components/digitizer/ideal.json").read_text(encoding="utf-8")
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
        write_readout(
            root / "readout" / "readout.h5", {1: amplitude, 2: FLAT_V}
        )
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
    assert (
        tmp_path / "ideal_job1" / "digitizer" / "plots" / "samples_1.png"
    ).exists()
    for index in range(2):
        assert read_digitized(
            tmp_path / f"ideal_job{index}" / "digitizer" / "digitizer.h5"
        ).ideal is True


def _digitizer_bits() -> int:
    return json.loads(
        Path("src/raser/components/digitizer/toy.json").read_text(encoding="utf-8")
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

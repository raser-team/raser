"""The pads of one cflm job are one readout chain: with the range and the
trigger level left null, every pad is digitized with one range set from the
readouts of all of them and triggered at one 5-sigma level set from all
their digitized waveforms."""

import json
import re
from pathlib import Path

import numpy as np
import pytest

from raser.core.digitizer.digital_waveforms import read_digitized, trace_volts
from raser.core.digitizer.job import range_from_readout_files
from raser.core.digitizer.settings import DigitizerSettings
from raser.core.readout.waveforms import EventWaveforms, append_waveforms
import h5py
from raser.core.digitizer.quantize import to_volts
from raser.core.trigger.job import read_triggered
from raser.stages.digitizer import digitized
from raser.core.reconstruction.event_table import reconstruct
from raser.stages.trigger import triggered

DT_S = 50e-12
BINS = 2000  # 100 ns
PRE_WINDOW_S = 15e-9
NOISE_V = 2.5e-3  # rms of the white noise of every pad
STEP_V = 0.05  # the falling step of a pad a particle crossed
EVENTS = 8
PADS = [f"pad{number}" for number in range(24)]
HIT = PADS[:10]  # crossed in every event; the other 14 hold noise only
FAR = (PADS[0], 3)  # the pad and event of a particle that leaves three steps
MXR608A = json.loads(
    Path("src/raser/components/digitizer/MXR608A.json").read_text(encoding="utf-8")
)


def _kwargs(tmp_path):
    names = [
        f"{stage}.{pad}"
        for stage in ("readout", "digitizer", "trigger")
        for pad in PADS
    ]
    for name in names:
        (tmp_path / name).mkdir()
    return {
        "_node_paths": {name: str(tmp_path / name) for name in names},
        "_slice_seeds": {f"digitizer.{pad}": 100 + k for k, pad in enumerate(PADS)},
        "_files": {"digitizer": MXR608A},
        "device": "MXR608A",
        "sampling_rate_GSps": 16,
        "full_scale_V": None,
        "offset_V": None,
        "plots": 0,
        "mode": "edge",
        "source": "CH1",
        "slope": None,
        "level_V": None,
        "channels": None,
    }


def _readouts(tmp_path):
    generator = np.random.default_rng(5)
    for pad in PADS:
        for number in range(EVENTS):
            volts = generator.normal(0.0, NOISE_V, (1, BINS))
            if pad in HIT:
                volts[0, BINS // 2 :] -= 3 * STEP_V if (pad, number) == FAR else STEP_V
            append_waveforms(
                tmp_path / f"readout.{pad}" / f"readout.{pad}.h5",
                ["a"],
                DT_S,
                PRE_WINDOW_S,
                EventWaveforms(number, 0.0, volts),
                pulse_edge=["falling"],
            )


# Deliberate changes: each pad digitized with a range of its own (together
# dropped in digitized), the range sampled with the seed of this pad for every
# readout, the extremes of an event not merged over the pads (same_job
# False), each pad triggered at a level of its own (together dropped in
# triggered).
def test_the_24_pads_of_a_job_share_one_range_and_one_level(tmp_path, capsys):
    kwargs = _kwargs(tmp_path)
    _readouts(tmp_path)
    for pad in PADS:
        digitized(
            {**kwargs, "seed": kwargs["_slice_seeds"][f"digitizer.{pad}"]},
            pad,
            together=PADS,
        )
    for pad in PADS:
        triggered(kwargs, pad, together=PADS)

    files = {
        pad: read_digitized(tmp_path / f"digitizer.{pad}" / f"digitizer.{pad}.h5")
        for pad in PADS
    }
    settings = DigitizerSettings.from_component("MXR608A", MXR608A, 16, None, None)
    expected = range_from_readout_files(
        [tmp_path / f"readout.{pad}" / f"readout.{pad}.h5" for pad in PADS],
        settings,
        [kwargs["_slice_seeds"][f"digitizer.{pad}"] for pad in PADS],
        same_job=True,
    )
    for pad, record in files.items():
        assert record.range_from == "waveforms"
        assert record.lsb_V * 2**record.bits == expected.full_scale_V
        assert record.offset_V == expected.offset_V
        # full-sampled extrema hold every event (including FAR) inside the rails
        assert record.range_beyond == 0
        assert [event.event for event in record.events] == list(range(EVENTS))
        assert all(event.clipped.sum() == 0 for event in record.events)
    # lower rail accommodates the extreme 3 * STEP_V falling pulse without clipping
    assert files[PADS[-1]].rails_V[0] < -3 * STEP_V

    # FAR (pad0, event 3) is preserved unclipped with reconstructed amplitude
    # matching the injected 3 * STEP_V pulse and clearly distinct from normal STEP_V hits
    far_pad, far_number = FAR
    far_record = files[far_pad]
    far_event = next(ev for ev in far_record.events if ev.event == far_number)
    normal_event = next(ev for ev in far_record.events if ev.event == 0)
    far_volts = trace_volts(far_record, far_event)[0]
    normal_volts = trace_volts(far_record, normal_event)[0]
    pre_samples = int(PRE_WINDOW_S / far_record.sampling_period)
    far_amp = float(far_volts[:pre_samples].mean() - far_volts[pre_samples:].min())
    normal_amp = float(
        normal_volts[:pre_samples].mean() - normal_volts[pre_samples:].min()
    )
    assert far_amp == pytest.approx(3 * STEP_V, rel=0.15)
    assert normal_amp == pytest.approx(STEP_V, rel=0.25)
    assert far_amp > 2.2 * normal_amp

    stdout_lines = capsys.readouterr().out.splitlines()
    range_lines = [
        line
        for line in stdout_lines
        if f"range from the waveforms of {len(PADS)} positions:" in line
    ]
    assert len(range_lines) == len(PADS)
    assert all(f"0 of {EVENTS} events go beyond it" in line for line in range_lines)

    said = [line for line in stdout_lines if "trigger on CH1" in line]
    pattern = r"falling at (\S+) V .*baseline (\S+) V, noise (\S+) V"
    found = [re.search(pattern, line) for line in said]
    assert all(found)
    levels = {match.groups() for match in found if match}
    assert len(said) == 24 and len(levels) == 1
    level, baseline, noise = (float(value) for value in levels.pop())
    # the band of the digitizer narrows the white noise of the readout
    assert 0.5 * NOISE_V < noise < NOISE_V
    assert abs(baseline) < 0.1 * noise
    shared = files[PADS[0]]
    assert shared.bits is not None
    with h5py.File(
        tmp_path / f"trigger.{PADS[0]}" / f"trigger.{PADS[0]}.h5", "r"
    ) as h5f:
        level_exact = float(h5f.attrs["level_V"])
    raw_level = baseline - 5 * noise
    assert raw_level - shared.lsb_V - 1e-4 <= level_exact <= raw_level + 1e-4
    assert level == pytest.approx(level_exact, rel=1e-2)
    code_idx = round(
        (level_exact - shared.offset_V) / shared.lsb_V
        + (1 << (shared.bits - 1))
        - 0.5
    )
    assert level_exact == pytest.approx(
        float(to_volts(code_idx, shared.bits, shared.lsb_V, shared.offset_V)),
        abs=1e-15,
    )

    selected = {}
    for pad in PADS:
        table = reconstruct(
            tmp_path / f"digitizer.{pad}" / f"digitizer.{pad}.h5",
            tmp_path / f"trigger.{pad}" / f"trigger.{pad}.h5",
            tmp_path / f"reconstruction.{pad}.h5",
            20.0,
            20.0,
            (0.5,),
            None,
        )
        selected[pad] = int(np.sum(table.columns["selected"]))
    assert all(
        read_triggered(tmp_path / f"trigger.{pad}" / f"trigger.{pad}.h5").event.size
        == EVENTS
        for pad in HIT
    )
    assert [selected[pad] for pad in HIT] == [EVENTS] * len(HIT)
    assert sum(selected[pad] for pad in PADS if pad not in HIT) == 0

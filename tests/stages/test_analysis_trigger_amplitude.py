"""The analysis draws trigger_amplitude of a position over every job of the point."""

from types import SimpleNamespace

import h5py
import numpy as np
import pytest

from raser.stages import analysis


def _digitized(peaks_V):
    """An ideal digitizer file of one electrode: event i peaks at peaks_V[i] [V]."""
    events = [
        SimpleNamespace(
            event=i, electrodes=["top"], voltage=np.array([[0.0, peak, 0.0]])
        )
        for i, peak in enumerate(peaks_V)
    ]
    return SimpleNamespace(ideal=True, electrodes=["top"], events=events)


def _point(monkeypatch, tmp_path, jobs):
    """Point `jobs`, a list of (peaks [V], recorded events, level [V], source,
    slope), at fake trigger and digitizer files; return what is drawn."""
    for index, (_, recorded, level, source, slope) in enumerate(jobs):
        with h5py.File(tmp_path / f"trigger{index}.h5", "w") as file:
            file.attrs.update(mode="edge", source=source, slope=slope, level_V=level)
    monkeypatch.setattr(
        analysis,
        "trigger_file",
        lambda experiment, job_nodes, position: tmp_path / f"trigger{job_nodes}.h5",
    )
    monkeypatch.setattr(
        analysis, "slice_file", lambda experiment, job_nodes, name: job_nodes
    )
    monkeypatch.setattr(
        analysis,
        "read_triggered",
        lambda path: SimpleNamespace(
            event=np.array(jobs[int(path.stem[7:])][1], dtype="int64")
        ),
    )
    monkeypatch.setattr(
        analysis, "read_digitized", lambda index, name: _digitized(jobs[index][0])
    )
    drawn = []
    monkeypatch.setattr(
        analysis,
        "draw_trigger_amplitude",
        lambda folder, panels, bins: drawn.append((panels, bins)),
    )
    tables = [(None, None, index, None) for index in range(len(jobs))]
    analysis.draw_trigger_amplitudes(tables, "dut", tmp_path)
    return drawn


def test_the_windows_of_every_job_are_merged(monkeypatch, tmp_path):
    # two jobs: 3 + 2 windows; the triggered ones are recorded, the rest discarded
    drawn = _point(
        monkeypatch,
        tmp_path,
        [
            ([0.020, 0.008, 0.030], [0, 2], 0.0129, "CH1", "rising"),
            ([0.009, 0.050], [1], 0.0133, "CH1", "rising"),
        ],
    )
    ((panels, bins),) = drawn
    ((title, recorded, discarded, levels),) = panels
    assert title == "CH1" and bins == 60
    assert sorted(recorded) == pytest.approx([0.020, 0.030, 0.050])
    assert sorted(discarded) == pytest.approx([0.008, 0.009])
    assert levels == pytest.approx([0.0129, 0.0133])


def test_jobs_triggered_on_different_sources_are_refused(monkeypatch, tmp_path):
    with pytest.raises(ValueError, match="triggered on"):
        _point(
            monkeypatch,
            tmp_path,
            [
                ([0.020], [0], 0.013, "CH1", "rising"),
                ([0.020], [0], 0.013, "CH2", "rising"),
            ],
        )

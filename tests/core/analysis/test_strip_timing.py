"""Timing of the pulses across three strips."""

from types import SimpleNamespace

import numpy as np
import pytest

from raser.core.analysis.strip_angle import timing
from raser.core.reconstruction.event import get_CFD50
from raser.core.reconstruction.event_table import empty_signal_event_table, lobe_area

SIGMA_NS = 0.16
DT_NS = 0.005


def cfd_time(delay_ns, fraction=0.5, amplitude=1.0):
    """The CFD crossing [s] of one Gaussian pulse of the given delay, or NaN."""
    t_ns = np.arange(-4.0, 4.0, DT_NS)
    samples = amplitude * np.exp(-0.5 * ((t_ns - delay_ns) / SIGMA_NS) ** 2)
    peak = int(np.argmax(samples))
    value = get_CFD50(t_ns * 1e-9, samples, fraction, peak)
    return float("nan") if value is None else value


def test_hit_order_ranks_the_cfd_times() -> None:
    """The ranks order the CFD times, sharing equal times and flagging none."""
    forward = [cfd_time(d) for d in (0.0, 0.3, 0.6)]
    assert timing.ranks(forward) == [0, 1, 2]
    assert timing.ranks([cfd_time(d) for d in (0.6, 0.3, 0.0)]) == [2, 1, 0]
    assert timing.ranks([cfd_time(d) for d in (0.0, 0.0, 0.6)]) == [0, 0, 2]
    assert timing.ranks([cfd_time(d) for d in (1.0, 1.3, 1.6)]) == [0, 1, 2]
    early_last = [cfd_time(d) for d in (0.0, 0.3, -0.6)]
    assert timing.ranks(early_last)[2] == 0
    missing = [cfd_time(0.0), cfd_time(0.3), cfd_time(0.6, amplitude=0.0)]
    assert np.isnan(missing[2])
    assert timing.ranks(missing)[2] == -1
    for fraction in (0.2, 0.8):
        times = [cfd_time(d, fraction) for d in (0.0, 0.3, 0.6)]
        assert timing.ranks(times) == [0, 1, 2]


def test_opposite_area_integrates_the_negative_lobe() -> None:
    """The opposite lobe is the negative Gaussian, of its known area."""
    dt = 1e-13
    t = np.arange(0.3e-9, 1.7e-9, dt)
    sigma = 0.01e-9
    positive = np.exp(-0.5 * ((t - 0.5e-9) / sigma) ** 2)
    negative = -0.6 * np.exp(-0.5 * ((t - 1.5e-9) / sigma) ** 2)
    samples = positive + negative
    area = 0.6 * sigma * np.sqrt(2 * np.pi)
    assert timing.opposite_area(samples, dt) == pytest.approx(area, rel=1e-3, abs=0)
    peak = int(np.argmax(positive))
    assert lobe_area(samples, peak, dt) == pytest.approx(
        lobe_area(positive, peak, dt), rel=1e-12, abs=0
    )


def test_aligned_samples_read_every_pulse_on_the_anchor_times() -> None:
    """A common shift keeps the aligned samples; a shift of L alone moves them."""
    t = np.arange(-2e-9, 6e-9, 5e-12)
    sigma = 0.16e-9
    pulses = [
        amplitude * np.exp(-0.5 * ((t - delay) / sigma) ** 2)
        for amplitude, delay in [(1.0, 0.9e-9), (0.9, 1.0e-9), (0.8, 1.1e-9)]
    ]
    cfds = [get_CFD50(t, p, 0.5, int(np.argmax(p))) for p in pulses]
    anchor = cfds[int(np.argmax([p.max() for p in pulses]))]
    first = timing.aligned_samples([t, t, t], pulses, anchor)
    whole = timing.aligned_samples([t + 1e-9] * 3, pulses, anchor + 1e-9)
    assert np.max(np.abs(first - whole)) <= 1e-3 * first.max()
    shifted = [
        np.exp(-0.5 * ((t - 1.2e-9) / sigma) ** 2),
        pulses[1],
        pulses[2],
    ]
    moved = timing.aligned_samples([t, t, t], shifted, anchor)
    assert np.max(np.abs(moved[0] - first[0])) > 0.1 * first.max()
    assert np.array_equal(moved[1:], first[1:])


def test_strip_timing_reads_each_fraction_of_the_table_at_its_own_column() -> None:
    """Every fraction of the table gives the differences of its own CFD column;
    an event whose neighbour of C was not traced is left out."""
    fractions = [0.2, 0.5, 0.8]
    # two events, five strips, C = strip 2; at fraction k, L leads C by k+1 ns.
    # Event 8 is event 7 with its R strip not traced.
    cfd = np.full((2, 5, 3), np.nan)
    for k in range(3):
        cfd[:, 1, k] = 0.0
        cfd[:, 2, k] = (k + 1) * 1e-9
        cfd[:, 3, k] = (k + 1) * 3e-9
    table = SimpleNamespace(
        fractions=fractions,
        columns={
            "event": np.array([7, 8]),
            "above": np.array([[False, True, True, True, False]] * 2),
            "amplitude": np.array([[0.0, 0.4, 1.0, 0.5, 0.0]] * 2),
            "traced": np.array(
                [[False, True, True, True, False], [False, True, True, False, False]]
            ),
            "CFD": cfd,
        },
    )
    result = timing.strip_timing(table)
    assert list(result) == fractions
    for k, fraction in enumerate(fractions):
        assert result[fraction]["dt_CL"][0] == pytest.approx(
            (k + 1) * 1e-9, rel=1e-12, abs=0
        )
        assert result[fraction]["dt_RL"][0] == pytest.approx(
            (k + 1) * 3e-9, rel=1e-12, abs=0
        )
        assert list(result[fraction]["order"]) == ["LCR"]
        assert list(result[fraction]["events"]) == [7]


def test_order_of_needs_a_strict_rank_and_marks_ties_and_nan_as_other() -> None:
    """LCR and RCL need strict inequalities; a tie or a NaN is other."""
    assert list(timing.order_of([0.0], [1.0], [2.0])) == ["LCR"]
    assert list(timing.order_of([2.0], [1.0], [0.0])) == ["RCL"]
    assert list(timing.order_of([0.0], [0.0], [1.0])) == ["other"]
    assert list(timing.order_of([0.0], [np.nan], [1.0])) == ["other"]


def test_opposite_area_refuses_non_finite_samples_and_non_positive_dt() -> None:
    """A NaN sample, a zero or negative dt and a NaN dt are all errors."""
    samples = np.array([0.0, -1.0, -2.0])
    for bad in (np.array([0.0, np.nan, -2.0]),):
        with pytest.raises(ValueError, match="finite samples and positive finite dt"):
            timing.opposite_area(bad, 1e-13)
    for dt in (0.0, -1e-13, float("nan")):
        with pytest.raises(ValueError, match="finite samples and positive finite dt"):
            timing.opposite_area(samples, dt)


def test_aligned_samples_refuses_a_bad_anchor_axis_or_window() -> None:
    """A NaN anchor, unequal lengths, a non-increasing axis and a short window fail."""
    t = np.arange(-1e-9, 4e-9, 5e-12)
    pulse = np.exp(-0.5 * ((t - 1e-9) / 0.1e-9) ** 2)
    with pytest.raises(ValueError, match="finite anchor"):
        timing.aligned_samples([t], [pulse], float("nan"))
    with pytest.raises(ValueError):
        timing.aligned_samples([t, t], [pulse], 1e-9)
    broken = t.copy()
    broken[10] = broken[9]
    with pytest.raises(ValueError, match="strictly increasing"):
        timing.aligned_samples([broken], [pulse], 1e-9)
    with_nan = t.copy()
    with_nan[3] = np.nan
    with pytest.raises(ValueError, match="strictly increasing"):
        timing.aligned_samples([with_nan], [pulse], 1e-9)
    short = np.arange(-1e-9, 0.5e-9, 5e-12)
    with pytest.raises(ValueError, match="is not inside the pulse"):
        timing.aligned_samples([short], [np.zeros_like(short)], 0.0)


def test_triplets_ignore_an_above_channel_whose_amplitude_is_nan() -> None:
    """A NaN amplitude above threshold cannot win the argmax of the centre."""
    table = SimpleNamespace(
        columns={
            "above": np.array([[False, True, True, True, False]]),
            "amplitude": np.array([[0.0, 0.4, 1.0, np.nan, 0.0]]),
            "traced": np.array([[False, True, True, True, False]]),
        }
    )
    rows, left, centre, right = timing.triplets(table)
    assert rows.tolist() == [0]
    assert (left.tolist(), centre.tolist(), right.tolist()) == ([1], [2], [3])


def _job(dt_cl, orders):
    count = len(dt_cl)
    return {
        0.5: {
            "events": np.arange(count),
            "dt_CL": np.asarray(dt_cl, dtype=float),
            "dt_RC": np.zeros(count),
            "dt_RL": np.asarray(dt_cl, dtype=float),
            "order": np.asarray(orders, dtype=object),
        }
    }


def test_summary_uses_the_sample_standard_deviation() -> None:
    """[0, 1] ns has std 0.7071 ns at ddof 1, not the 0.5 ns of ddof 0."""
    job = _job([0.0, 1e-9], ["LCR", "RCL"])
    entry = timing.summary([(0.0, [job])])[0]
    part = entry["fractions"][0.5]
    assert part["dt_CL"]["std"] == pytest.approx(1e-9 / np.sqrt(2.0), rel=1e-12)
    assert part["dt_CL"]["std"] != pytest.approx(0.5e-9, rel=1e-3)
    assert part["order"] == {"LCR": 0.5, "RCL": 0.5, "other": 0.0}


def test_summary_refuses_no_point_no_job_no_fraction_or_mixed_fractions() -> None:
    """Empty points, an angle without jobs, a job without fractions and mixed
    jobs are errors."""
    with pytest.raises(ValueError, match="at least one point"):
        timing.summary([])
    with pytest.raises(ValueError, match="angle 3.0 has no timing jobs"):
        timing.summary([(3.0, [])])
    with pytest.raises(ValueError, match="angle 3.0 has no fractions"):
        timing.summary([(3.0, [{}])])
    job = _job([0.0], ["LCR"])
    other = {0.8: job[0.5]}
    with pytest.raises(ValueError, match="jobs with different fractions"):
        timing.summary([(3.0, [job, other])])
    with pytest.raises(ValueError, match="same fractions at every angle"):
        timing.summary([(0.0, [job]), (5.0, [other])])


def test_timing_plots_refuse_mixed_or_empty_fractions_across_angles(tmp_path) -> None:
    """Different fraction sets or an empty later entry raise ValueError."""
    first = timing.summary([(0.0, [_job([0.0, 1e-9], ["LCR", "RCL"])])])[0]
    other = timing.summary([(5.0, [{0.8: _job([0.0, 1e-9], ["LCR", "RCL"])[0.5]}])])[0]
    empty_later = {"angle": 5.0, "fractions": {}}
    for bad_entries in ([first, other], [first, empty_later]):
        with pytest.raises(ValueError, match="same fractions at every angle"):
            timing.draw_order_vs_angle(bad_entries, tmp_path)
        with pytest.raises(ValueError, match="same fractions at every angle"):
            timing.draw_dt_vs_angle(bad_entries, tmp_path)


@pytest.mark.root
def test_timing_plots_refuse_no_entry_and_write_a_png(tmp_path) -> None:
    """An empty summary cannot be drawn; a filled one writes both figures."""
    with pytest.raises(ValueError, match="at least one fraction"):
        timing.draw_order_vs_angle([], tmp_path)
    with pytest.raises(ValueError, match="at least one fraction"):
        timing.draw_dt_vs_angle([], tmp_path)
    entries = timing.summary([(0.0, [_job([0.0, 1e-9], ["LCR", "RCL"])])])
    order_png = timing.draw_order_vs_angle(entries, tmp_path)
    dt_png = timing.draw_dt_vs_angle(entries, tmp_path)
    assert order_png.stat().st_size > 0
    assert dt_png.stat().st_size > 0


def test_strip_timing_of_a_table_without_electrodes_is_empty_per_fraction() -> None:
    """A zero-row table with no electrode gives, for each fraction, no event."""
    result = timing.strip_timing(empty_signal_event_table(fractions=[0.2, 0.5]))
    assert set(result) == {0.2, 0.5}
    for quantities in result.values():
        assert all(len(v) == 0 for v in quantities.values())
        assert quantities["dt_RL"].dtype == np.float64
        assert np.issubdtype(quantities["events"].dtype, np.integer)

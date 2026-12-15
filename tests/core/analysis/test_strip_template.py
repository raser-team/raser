"""Joint two-readout template of slope and entrance."""

import numpy as np
import pytest

from functools import partial
from types import SimpleNamespace

from raser.core.analysis.strip_angle import metrics
from raser.core.analysis.strip_angle.joint_features import (
    JointFeatureConfig,
    joint_features,
)
from raser.core.analysis.strip_angle.joint_strip import JointStripResponse
from raser.core.analysis.strip_angle.response import (
    Sublevel,
    _sublevel_projection,
    conformal_quantile,
)

POSITIONS = [[-20.0, 0.0], [0.0, 0.0]]


def pulse_event(q, u, event_id, rng, *, shift=0.0, scale=1.0):
    """Two noised waveform channels whose relative delay and amplitude carry q and u."""
    t = np.linspace(-12, 8, 2001) * 1e-9
    common = scale * (1 + rng.normal(0, 0.04))
    waves = [
        -common
        * fraction
        * np.exp(-0.5 * ((t * 1e9 - 0.8 - shift - delay) / 0.10) ** 2)
        + rng.normal(0, 0.0005, len(t))
        for fraction, delay in [(0.5 + 0.1 * u, 0), (0.5 - 0.1 * u, 0.3 * q)]
    ]
    return {"event_id": event_id, "times_s": [t, t], "signals": waves}


def features_of(event, positions, config):
    """The joint features of one event, read as frontend voltages."""
    return joint_features(
        event["times_s"],
        event["signals"],
        positions,
        config=config,
        waveform_kind="frontend_mV",
    )


@pytest.fixture(scope="module")
def calibrated():
    """A joint model of two readouts, trained and interval-calibrated."""
    rng = np.random.default_rng(711)
    config = JointFeatureConfig(shape_samples=64)
    train_points = np.array(
        [
            (q, u)
            for q in np.linspace(-0.8, 0.8, 5)
            for u in [-2.0, 0.0, 2.0]
            for _ in range(12)
        ]
    )
    interval_points = rng.uniform([-0.7, -1.8], [0.7, 1.8], (160, 2))
    train_events = [
        pulse_event(q, u, f"train-{i}", rng) for i, (q, u) in enumerate(train_points)
    ]
    interval_events = [
        pulse_event(q, u, f"interval-{i}", rng)
        for i, (q, u) in enumerate(interval_points)
    ]
    train_features = [features_of(e, POSITIONS, config) for e in train_events]
    interval_features = [features_of(e, POSITIONS, config) for e in interval_events]
    model = JointStripResponse.fit(
        [f.values for f in train_features],
        train_points,
        floors=train_features[0].floors,
        metadata={
            "channels": ["1", "2"],
            "positions_um": POSITIONS,
            "waveform_kind": "frontend_mV",
            "feature_config": config.as_dict(),
            "training_event_ids": [e["event_id"] for e in train_events],
        },
        usable=[f.usable for f in train_features],
    )
    model.calibrate(
        [f.values for f in interval_features],
        interval_points,
        usable=[f.usable for f in interval_features],
        event_ids=[e["event_id"] for e in interval_events],
    )
    return model, config


def test_two_readouts_jointly_recover_off_grid_position_and_slope(calibrated) -> None:
    """The joint template finds (q, u) off its grid and gives 95% regions."""
    model, config = calibrated
    rng = np.random.default_rng(712)
    targets = [(-0.61, 0.7), (0.38, -1.1), (0.63, 1.2)]
    for index, (q, u) in enumerate(targets):
        f = features_of(pulse_event(q, u, f"new-{index}", rng), POSITIONS, config)
        row = model.predict(f.values, usable=f.usable, reason=f.reason)
        # the joint-model threshold
        assert row["best_fit"]["slope"] == pytest.approx(q, abs=0.04)
        # the joint-model threshold
        assert row["best_fit"]["entrance_um"] == pytest.approx(u, abs=0.15)
        assert row["confidence_sets"]["0.95"]["entrance_intervals_um"]
        assert row["confidence_sets"]["0.95"]["angle_intervals_deg"]


def test_common_amplitude_scaling_doubles_integrals_and_keeps_shapes() -> None:
    """Twice the amplitude doubles the integrals and leaves the shapes."""
    config = JointFeatureConfig()
    t = np.linspace(-12, 8, 2001) * 1e-9
    waves = [
        -np.exp(-0.5 * ((t * 1e9 - 0.7) / 0.1) ** 2),
        -0.5 * np.exp(-0.5 * ((t * 1e9 - 0.9) / 0.1) ** 2),
    ]
    first = joint_features(
        [t, t], waves, POSITIONS, config=config, waveform_kind="frontend_mV"
    )
    second = joint_features(
        [t, t],
        [2 * w for w in waves],
        POSITIONS,
        config=config,
        waveform_kind="frontend_mV",
    )
    np.testing.assert_allclose(
        second.diagnostics["signed_integrals"],
        2 * np.array(first.diagnostics["signed_integrals"]),
    )
    # the shapes are normalised to order one; their far tails underflow to subnormals
    np.testing.assert_allclose(
        first.values[18:], second.values[18:], rtol=1e-9, atol=1e-12
    )


def test_common_clock_shift_keeps_the_features() -> None:
    """A common clock shift keeps the integrals, delays and shapes."""
    config = JointFeatureConfig()
    t = np.linspace(-12, 8, 2001) * 1e-9
    waves = [-np.exp(-0.5 * ((t * 1e9 - 0.7 - d) / 0.1) ** 2) for d in [0, 0.2]]
    a = joint_features(
        [t, t], waves, POSITIONS, config=config, waveform_kind="frontend_mV"
    )
    b = joint_features(
        [t + 0.05e-9, t + 0.05e-9],
        waves,
        POSITIONS,
        config=config,
        waveform_kind="frontend_mV",
    )
    np.testing.assert_allclose(a.values, b.values, atol=1e-10)


def test_an_uninformative_feature_leaves_the_whole_grid_in_the_region() -> None:
    """Features without information give the whole grid and no acceptance."""
    y = np.array(
        [(q, u) for q in [-0.8, 0.0, 0.8] for u in [-2.0, 0.0, 2.0] for _ in range(12)]
    )
    x = np.zeros((len(y), 18 + 2 * 8))
    model = JointStripResponse.fit(
        x,
        y,
        floors=np.full(x.shape[1], 0.02),
        metadata={
            "channels": ["1", "2"],
            "feature_config": {"shape_samples": 8},
            "training_event_ids": [],
        },
        usable=np.ones(len(y), dtype=bool),
    )
    calibration = np.zeros((120, x.shape[1]))
    labels = np.random.default_rng(713).uniform([-0.79, -1.9], [0.79, 1.9], (120, 2))
    model.calibrate(
        calibration,
        labels,
        usable=[True] * 120,
        event_ids=[str(i) for i in range(120)],
    )
    row = model.predict(x[0])
    assert not row["accepted"]
    assert row["confidence_sets"]["0.95"]["entrance_intervals_um"] == [[-2.0, 2.0]]
    assert np.allclose(row["confidence_sets"]["0.95"]["slope_intervals"], [[-0.8, 0.8]])


def test_the_conformal_cut_is_the_finite_sample_order_statistic() -> None:
    """Of n scores the cut at level a is the ceil((n + 1) a)-th smallest one."""
    scores = np.random.default_rng(715).permutation(np.arange(1.0, 20.0))
    assert conformal_quantile(scores, 0.5) == 10.0
    assert conformal_quantile(scores, 0.9) == 18.0
    assert conformal_quantile(scores, 0.95) == 19.0
    with pytest.raises(ValueError, match="more independent"):
        conformal_quantile(scores, 0.99)


def test_a_two_channel_model_rejects_a_three_channel_input(calibrated) -> None:
    """A model calibrated on two readouts refuses a third one."""
    model, config = calibrated
    t = np.linspace(-12, 8, 2001) * 1e-9
    waves = [
        -0.5 * np.exp(-0.5 * ((t * 1e9 - 0.8 - 0.1 * k) / 0.1) ** 2) for k in range(3)
    ]
    f = joint_features(
        [t, t, t],
        waves,
        POSITIONS + [[20.0, 0.0]],
        config=config,
        waveform_kind="frontend_mV",
    )
    with pytest.raises(ValueError, match="contract differs"):
        model.predict(f.values, usable=f.usable, reason=f.reason)


def test_a_calibrated_model_round_trips_and_refuses_recalibration(
    calibrated, tmp_path
) -> None:
    """Save and load predict alike; saving twice and recalibrating fail."""
    model, config = calibrated
    rng = np.random.default_rng(714)
    f = features_of(pulse_event(0.33, 0.7, "roundtrip", rng), POSITIONS, config)
    first = model.predict(f.values, usable=f.usable, reason=f.reason)
    path = tmp_path / "joint.npz"
    model.save(path)
    restored = JointStripResponse.load(path)
    assert restored.predict(f.values, usable=f.usable, reason=f.reason) == first
    with pytest.raises(FileExistsError):
        model.save(path)
    with pytest.raises(ValueError, match="immutable"):
        model.calibrate([], [], usable=[], event_ids=[])


def test_a_coupled_training_locus_is_rejected() -> None:
    """A training set where q and u move together cannot be fitted."""
    y = np.repeat(np.array([[-0.5, -1.0], [0.0, 0.0], [0.5, 1.0]]), 12, axis=0)
    x = np.zeros((len(y), 18 + 2 * 8))
    with pytest.raises(ValueError, match="independently cross"):
        JointStripResponse.fit(
            x,
            y,
            floors=np.ones(x.shape[1]),
            usable=[True] * len(y),
            metadata={
                "channels": ["1", "2"],
                "feature_config": {"shape_samples": 8},
            },
        )


def test_the_conformal_cut_at_68_percent_of_74_scores_is_the_51st() -> None:
    """ceil((74 + 1) * 0.68) is 51: IEEE 754 upward drift would give 52."""
    scores = np.random.default_rng(716).permutation(np.arange(1.0, 75.0))

    assert conformal_quantile(scores, 0.68) == 51.0


def _strip_event(q, u, event_id, rng):
    """Three negative pulses whose delays carry q and amplitudes carry u."""
    t = np.linspace(-12.0, 8.0, 501) * 1e-9
    common = 0.5 * (1 + rng.normal(0, 0.01))
    signals = [
        -common
        * fraction
        * np.exp(-0.5 * ((t * 1e9 - 0.8 - 0.35 * q * index) / 0.08) ** 2)
        + rng.normal(0, 1e-4, len(t))
        for index, fraction in enumerate((0.5 + 0.15 * u, 0.5, 0.5 - 0.15 * u))
    ]
    return {"event_id": event_id, "times_s": [t, t, t], "signals": signals}


def test_a_joint_strip_response_fits_the_compact_prefix_and_predicts(tmp_path) -> None:
    """StripResponse(method=joint) on extract_features(mode=joint) predicts;
    without calibration it refuses to be saved and leaves no file."""
    from raser.core.analysis.strip_angle.features import (
        FeatureConfig,
        extract_features,
    )
    from raser.core.analysis.strip_angle.response import StripResponse

    config = FeatureConfig(shape_samples=32)
    positions = [[-20.0, 0.0], [0.0, 0.0], [20.0, 0.0]]
    rng = np.random.default_rng(717)
    labels: list[tuple[float, float]] = []
    values, floors, usable, ids = [], [], [], []
    for q in (-0.6, 0.0, 0.6):
        for u in (-1.0, 0.0, 1.0):
            for _ in range(8):
                event = _strip_event(q, u, f"train-{len(labels)}", rng)
                features = extract_features(
                    event["times_s"],
                    event["signals"],
                    positions,
                    mode="joint",
                    config=config,
                )
                labels.append((q, u))
                values.append(features.values)
                floors.append(features.floors)
                usable.append(features.usable)
                ids.append(event["event_id"])

    model = StripResponse.fit(
        values,
        np.asarray(labels),
        floors=floors[0],
        metadata={
            "method": "joint",
            "feature_config": config.as_dict(),
            "training_event_ids": ids,
        },
        usable=usable,
    )

    fresh = _strip_event(0.6, 1.0, "fresh", rng)
    features = extract_features(
        fresh["times_s"], fresh["signals"], positions, mode="joint", config=config
    )
    best = model.best_fit(features.values)
    assert best["slope"] == pytest.approx(0.6, abs=0.12)
    assert best["impact_um"] == pytest.approx(1.0, abs=0.35)
    path = tmp_path / "uncalibrated.npz"
    with pytest.raises(ValueError, match="calibrated"):
        model.save(path)
    assert not path.exists()


def _metric_row(event_id):
    return {
        "event_id": event_id,
        "candidate": {
            "angle_deg": np.degrees(np.arctan(0.2)) + 0.01,
            "entrance_um": 0.12,
        },
        "best_fit": {"slope": 0.2, "entrance_um": 0.12},
        "accepted": True,
        "status": "ok",
        "confidence_sets": {
            str(level): {
                "joint_loss_limit": 1.0,
                "total_angle_width_deg": 0.2,
                "total_entrance_width_um": 0.3,
            }
            for level in (0.68, 0.95)
        },
    }


class _ZeroLoss:
    """Every truth lies in every region."""

    def covers(self, values, region, truth):
        return True


def test_metrics_refuse_empty_rows_and_require_equal_lengths() -> None:
    """score and evaluate reject no event; evaluate also rejects a length drift."""
    with pytest.raises(ValueError, match="score requires at least one event row"):
        metrics.score([], {}, {})
    with pytest.raises(ValueError, match="evaluate requires at least one event row"):
        metrics.evaluate({}, [], [], {}, {}, _ZeroLoss())
    with pytest.raises(ValueError, match="rows and features of equal length"):
        metrics.evaluate({}, [_metric_row(0)], [], {}, {0: (0.2, 0.1)}, _ZeroLoss())


def test_metrics_score_and_evaluate_report_the_candidates_and_coverage() -> None:
    """Two correct candidates give a zero-ish rmse and full joint coverage."""
    rows = [_metric_row(0), _metric_row(1)]
    truth = {0: (0.2, 0.1), 1: (0.2, 0.1)}
    records = {
        0: {"projected_cell_crossings": ["a", "b"]},
        1: {"projected_cell_crossings": ["a", "b"]},
    }
    features = [SimpleNamespace(values=np.zeros(3)) for _ in rows]

    scored = metrics.score(rows, truth, records)
    assert scored["candidate_fraction"] == 1.0
    assert scored["angle_rmse_deg"] == pytest.approx(0.01, abs=1e-9)
    assert set(scored["by_geometric_hit_count"]) == {"2"}

    evaluated = metrics.evaluate({}, rows, features, records, truth, _ZeroLoss())
    assert evaluated["accepted_fraction"] == 1.0
    assert evaluated["joint_uncertainty"]["0.95"]["joint_covered"] == 2
    assert evaluated["joint_uncertainty"]["0.95"]["joint_coverage_on_inputs"] == 1.0


TRIANGLE = np.array([[0.0, 0.0], [1.0, 0.0], [0.0, 1.0]])


@pytest.mark.parametrize("scale", [1.0, 1e-3, 1e-6])
def test_the_sublevel_projection_is_the_disk_cut_by_the_triangle(scale) -> None:
    """With the loss scale^2 |p - c|^2, c = (0.25, 0.25), the sublevel at
    scale^2 rho^2 is a disk of radius rho: its x range inside the triangle is
    the point 0.25 at rho 0, [0.05, 0.45] at rho 0.2 and [0, 0.55] at rho 0.3,
    whatever the scale."""
    residual = (TRIANGLE - 0.25) * scale
    for rho, expected in [(0.0, [0.25, 0.25]), (0.2, [0.05, 0.45]), (0.3, [0.0, 0.55])]:
        projected = _sublevel_projection(
            TRIANGLE, residual, Sublevel(scale**2 * rho**2)
        )
        assert projected == pytest.approx(expected, rel=0, abs=1e-6)


def _uninformative_joint_model():
    y = np.array(
        [(q, u) for q in [-0.8, 0.0, 0.8] for u in [-2.0, 0.0, 2.0] for _ in range(12)]
    )
    x = np.zeros((len(y), 18 + 2 * 8))
    model = JointStripResponse.fit(
        x,
        y,
        floors=np.full(x.shape[1], 0.02),
        metadata={
            "channels": ["1", "2"],
            "feature_config": {"shape_samples": 8},
            "training_event_ids": [],
        },
        usable=np.ones(len(y), dtype=bool),
    )
    return model, x.shape[1]


def test_a_failed_joint_calibration_leaves_the_model_free_to_retry() -> None:
    """20 events give the 68% and 95% cuts but not the 99% response cut; the
    model keeps no cut and accepts a retry with 120 events."""
    model, width = _uninformative_joint_model()
    rng = np.random.default_rng(718)
    for n in (20, 120):
        labels = rng.uniform([-0.79, -1.9], [0.79, 1.9], (n, 2))
        calibrate = partial(
            model.calibrate,
            np.zeros((n, width)),
            labels,
            usable=[True] * n,
            event_ids=[f"{n}-{i}" for i in range(n)],
        )
        if n == 20:
            with pytest.raises(ValueError, match="level 0.99"):
                calibrate()
            assert model.cuts == {} and model.response_cut is None
        else:
            calibrate()
    assert set(model.cuts) == {"0.68", "0.95"}
    assert model.response_cut == 0.0


def _current_pulses(times_ns):
    """Two noiseless -10 uA Gaussian current pulses 0.2 ns apart [A]."""
    return [
        -10e-6 * np.exp(-0.5 * ((times_ns - 0.8 - delay) / 0.1) ** 2)
        for delay in (0.0, 0.2)
    ]


def test_a_microampere_current_pulse_is_timed_and_integrated_in_fc() -> None:
    """Two 10 uA pulses pass the default 1 pA floor: their CFD times differ by
    0.2 ns and each integral is 10 uA * 0.1 ns * sqrt(2 pi) = 2.5066 fC."""
    times_ns = np.linspace(-12, 8, 2001)
    f = joint_features(
        [times_ns * 1e-9] * 2,
        _current_pulses(times_ns),
        POSITIONS,
        config=JointFeatureConfig(),
        waveform_kind="current_A",
    )
    d = f.diagnostics
    assert f.usable
    assert d["baseline_noise"] == [1e-12, 1e-12]
    assert d["cfd_ns"][1] - d["cfd_ns"][0] == pytest.approx(0.2, rel=1e-6, abs=0)
    charge = 10e-6 * 0.1e-9 * np.sqrt(2 * np.pi) * 1e15
    assert d["negative_integrals"] == pytest.approx([charge] * 2, rel=1e-6, abs=0)
    with pytest.raises(ValueError, match="positive number of A"):
        JointFeatureConfig(current_noise_floor_A=0.0)


def test_both_extractors_refuse_a_waveform_short_of_its_windows() -> None:
    """A dense waveform over [-5, 4.85] ns misses the baseline start -10 ns and
    the signal end 5 ns, one over [-5, 8] ns the baseline start only; the same
    pulses over [-12, 8] ns are accepted."""
    from raser.core.analysis.strip_angle.features import (
        FeatureConfig,
        extract_features,
    )

    for start, stop in [(-5.0, 4.85), (-5.0, 8.0), (-12.0, 8.0)]:
        times_ns = np.linspace(start, stop, 2001)
        two = _current_pulses(times_ns)
        three = two + [two[0]]
        run_joint = partial(
            joint_features,
            [times_ns * 1e-9] * 2,
            two,
            POSITIONS,
            config=JointFeatureConfig(),
            waveform_kind="current_A",
        )
        run_single = partial(
            extract_features,
            [times_ns * 1e-9] * 3,
            [w * 1e5 for w in three],
            POSITIONS + [[20.0, 0.0]],
            mode="joint",
            config=FeatureConfig(),
        )
        if start == -5.0:  # short of the signal end, then of the baseline start
            for run in (run_joint, run_single):
                with pytest.raises(ValueError, match="does not cover the window"):
                    run()
        else:
            assert run_joint().usable and run_single().usable


def test_metrics_refuse_a_non_finite_truth_candidate_or_width() -> None:
    """A NaN candidate angle, a NaN truth or an infinite region width is an
    error naming the event and the field, not a sample of the statistics."""
    truth = {0: (0.2, 0.1), 1: (0.2, 0.1)}
    records: dict[int, dict] = {0: {}, 1: {}}
    features = [SimpleNamespace(values=np.zeros(3))] * 2
    bad = _metric_row(1)
    bad["candidate"]["angle_deg"] = float("nan")
    with pytest.raises(ValueError, match="event 1: candidate angle_deg"):
        metrics.score([_metric_row(0), bad], truth, records)
    with pytest.raises(ValueError, match="event 1: truth"):
        metrics.score(
            [_metric_row(0), _metric_row(1)], {**truth, 1: (np.nan, 0.1)}, records
        )
    wide = _metric_row(0)
    wide["confidence_sets"]["0.68"]["total_entrance_width_um"] = float("inf")
    with pytest.raises(ValueError, match="event 0: 0.68 region widths"):
        metrics.evaluate(
            {}, [wide, _metric_row(1)], features, records, truth, _ZeroLoss()
        )
    slipped = _metric_row(1)
    slipped["best_fit"]["slope"] = float("nan")
    slipped["confidence_sets"] = {}
    with pytest.raises(ValueError, match="event 1: best_fit"):
        metrics.evaluate(
            {}, [_metric_row(0), slipped], features, records, truth, _ZeroLoss()
        )


def test_the_signal_window_is_integrated_from_edge_to_edge() -> None:
    """A -1 mV step from -0.9 ns, sampled every 0.1 ns off the window edges,
    has the area 1 mV * (5 - (-0.5)) ns = 5.5 mV ns over the signal window."""
    times_ns = np.arange(-12.03, 8.0, 0.1)
    step = np.where(times_ns > -0.9, -1.0, 0.0)
    f = joint_features(
        [times_ns * 1e-9] * 2,
        [step, step],
        POSITIONS,
        config=JointFeatureConfig(),
        waveform_kind="frontend_mV",
    )
    assert f.diagnostics["negative_integrals"] == pytest.approx(
        [5.5, 5.5], rel=1e-12, abs=0
    )


def test_asymmetric_triangle_weak_edge_is_not_included_at_zero_limit() -> None:
    params = np.array([[0.0, 0.0], [1.0, 0.0], [0.0, 1.0]], dtype=float)
    r0 = np.array([-0.75e-6, 1.0e-6], dtype=float)
    ds = np.array([3.0e-6, 0.0], dtype=float)
    du = np.array([0.20, -1.0], dtype=float)
    residual = np.array(
        [r0 + s * ds + u * du for s, u in params],
        dtype=float,
    )
    # Exact zero-loss interior point is (0.18333333333333332, 1e-6).
    expected_s = (0.75e-6 - 0.20e-6) / 3.0e-6
    lo_s, hi_s = _sublevel_projection(params, residual, Sublevel(0.0))
    assert lo_s == pytest.approx(expected_s, rel=1e-9, abs=0)
    assert hi_s == pytest.approx(expected_s, rel=1e-9, abs=0)

    swapped = params[:, [1, 0]]
    lo_u, hi_u = _sublevel_projection(swapped, residual, Sublevel(0.0))
    assert lo_u == pytest.approx(1.0e-6, rel=1e-9, abs=0)
    assert hi_u == pytest.approx(1.0e-6, rel=1e-9, abs=0)


def test_exact_window_edge_under_seconds_to_ns_rounding_is_accepted() -> None:
    from raser.core.analysis.strip_angle.features import FeatureConfig, extract_features

    ts = np.linspace(-12e-9, 4.4e-9, 2001)
    pulse = -20.0 * np.exp(-0.5 * ((ts * 1e9 - 0.5) / 0.25) ** 2)
    pos3 = [[-20.0, 0.0], [0.0, 0.0], [20.0, 0.0]]
    f1 = extract_features(
        [ts, ts, ts],
        [pulse, pulse, pulse],
        pos3,
        mode="joint",
        config=FeatureConfig(baseline_ns=(-10.0, -1.0), signal_ns=(-0.5, 4.4)),
    )
    assert f1.usable is True
    f2 = joint_features(
        [ts, ts],
        [pulse, pulse],
        POSITIONS,
        config=JointFeatureConfig(
            baseline_ns=(-10.0, -1.0), signal_ns=(-0.5, 4.4), shape_ns=(-0.3, 3.0)
        ),
        waveform_kind="frontend_mV",
    )
    assert f2.usable is True

    short = np.linspace(-12e-9, 4.3e-9, 2001)
    with pytest.raises(ValueError, match="does not cover"):
        extract_features(
            [short, short, short],
            [pulse, pulse, pulse],
            pos3,
            mode="joint",
            config=FeatureConfig(baseline_ns=(-10.0, -1.0), signal_ns=(-0.5, 4.4)),
        )

    # Aligned pulse-shape window touching the exact rounded waveform end (4.4 ns).
    anchor = f2.diagnostics["alignment_ns"]
    hi = 4.4 - anchor
    assert joint_features(
        [ts, ts],
        [pulse, pulse],
        POSITIONS,
        config=JointFeatureConfig(
            baseline_ns=(-10.0, -1.0), signal_ns=(-0.5, 4.4), shape_ns=(-0.3, hi)
        ),
        waveform_kind="frontend_mV",
    ).usable is True
    assert extract_features(
        [ts, ts, ts],
        [pulse, pulse, pulse],
        pos3,
        mode="joint",
        config=FeatureConfig(
            baseline_ns=(-10.0, -1.0), signal_ns=(-0.5, 4.4), shape_ns=(-0.3, hi)
        ),
    ).usable is True
    with pytest.raises(ValueError, match="aligned pulse"):
        joint_features(
            [ts, ts],
            [pulse, pulse],
            POSITIONS,
            config=JointFeatureConfig(
                baseline_ns=(-10.0, -1.0), signal_ns=(-0.5, 4.4), shape_ns=(-0.3, hi + 0.05)
            ),
            waveform_kind="frontend_mV",
        )


def test_thin_full_rank_triangle_and_disconnected_shared_edge_at_zero_cut() -> None:
    from raser.core.analysis.strip_angle.response import StripResponse

    # Thin but full-rank residual triangles down to 2^-42 retain exact zero-cut interior point.
    p = np.array([[0.0, 0.0], [1.0, 0.0], [0.5, 1.0]])
    for exp in (22, 38, 40, 42):
        scale = 2.0**-exp
        r = np.array([[-1.0, -scale], [1.0, -scale], [-1.0, 3.0 * scale]])
        thin = StripResponse(p, r, np.array([[0, 1, 2]]), np.eye(2), {"estimator": "continuous"})
        assert thin.confidence_set(np.zeros(2), 0.95, cut=0.0)["slope_intervals"] == [
            [pytest.approx(0.625, rel=1e-12, abs=0), pytest.approx(0.625, rel=1e-12, abs=0)]
        ]

    # Two triangles sharing an edge whose minimum loss (1e-12) exceeds limit (~0).
    p2 = np.array([[0.0, 0.0], [1.0, 0.0], [0.0, 1.0], [0.0, -1.0]])
    r2 = np.array([[-1.0, 1e-6], [1.0, 1e-6], [0.0, -1.0], [0.0, -1.0]])
    model = JointStripResponse(
        StripResponse(p2, r2, np.array([[0, 1, 2], [0, 1, 3]]), np.eye(2), {"estimator": "continuous"}),
        np.eye(2),
        np.zeros(2),
        {},
        cuts={"0.95": 0.0},
    )
    out = model.confidence_set(np.zeros(2), 0.95)
    assert out["components"] == 2
    assert out["multimodal"] is True

from __future__ import annotations

import copy
import importlib
import json
from types import SimpleNamespace

import numpy as np
import pytest

from raser.core.analysis.strip_angle.joint_features import (
    JointFeatureConfig,
    joint_features,
)
from raser.core.analysis.strip_angle.joint_strip import JointStripResponse

# Imported by name: mypy, run on tests/ without src/ on its path, takes this
# test folder for the package raser_bench.telescope.
workflow = importlib.import_module("raser_bench.telescope.joint_strip")
strip_dataset = importlib.import_module("raser_bench.telescope.strip_dataset")


def pulse_event(q, u, event_id, rng, *, shift=0.0, scale=1.0):
    t = np.linspace(-12, 8, 2001) * 1e-9
    common = scale * (1 + rng.normal(0, 0.04))
    waves = [
        -common
        * fraction
        * np.exp(-0.5 * ((t * 1e9 - 0.8 - shift - delay) / 0.10) ** 2)
        + rng.normal(0, 0.0005, len(t))
        for fraction, delay in [(0.5 + 0.1 * u, 0), (0.5 - 0.1 * u, 0.3 * q)]
    ]
    return {
        "event_id": event_id,
        "times_s": [t, t],
        "signals": waves,
        "waveform_hash": strip_dataset._waveform_hash([t, t], waves),
    }


@pytest.fixture(scope="module")
def calibrated(tmp_path_factory):
    root = tmp_path_factory.mktemp("joint-strip")
    rng = np.random.default_rng(711)
    manifest = {
        "schema": "raser-joint-strip-dataset-v1",
        "kind": "strip",
        "channels": ["1", "2"],
        "positions_um": [[-20.0, 0.0], [0.0, 0.0]],
        "response_id": "a" * 64,
        "waveform_kind": "frontend_mV",
        "entrance_reference_um": 29.0,
        "entrance_z_um": 0.0,
        "manifest_sha256": "b" * 64,
    }
    config = JointFeatureConfig(shape_samples=64)
    targets = [
        np.array(
            [
                (q, u)
                for q in np.linspace(-0.8, 0.8, 5)
                for u in [-2.0, 0.0, 2.0]
                for _ in range(12)
            ]
        ),
        rng.uniform([-0.7, -1.8], [0.7, 1.8], (160, 2)),
    ]
    populations, paths = [], []
    for role, points in zip(["train", "interval"], targets):
        events = [
            pulse_event(q, u, f"{role}-{i}", rng) for i, (q, u) in enumerate(points)
        ]
        path = root / (role + "-labels.json")
        path.write_text(
            json.dumps(
                {
                    "events": {
                        e["event_id"]: {"slopes": [q], "entrance_um": [u]}
                        for e, (q, u) in zip(events, points)
                    }
                }
            )
        )
        populations.append(events)
        paths.append(path)
    model = workflow.calibrate(
        manifest, populations[0], paths[0], manifest, populations[1], paths[1], config
    )
    return manifest, model, populations, config


def test_two_readouts_jointly_recover_off_grid_position_and_slope(calibrated):
    m, model, _, _ = calibrated
    rng = np.random.default_rng(712)
    targets = [(-0.61, 0.7), (0.38, -1.1), (0.63, 1.2)]
    events = [pulse_event(q, u, f"new-{i}", rng) for i, (q, u) in enumerate(targets)]
    rows, _ = workflow.predict(m, events, model)
    for row, (q, u) in zip(rows, targets):
        assert row["best_fit"]["slope"] == pytest.approx(q, abs=0.04)
        assert row["best_fit"]["entrance_um"] == pytest.approx(u, abs=0.15)
        assert row["confidence_sets"]["0.95"]["entrance_intervals_um"]
        assert row["confidence_sets"]["0.95"]["angle_intervals_deg"]


def test_absolute_integrals_survive_common_amplitude_changes():
    config = JointFeatureConfig()
    t = np.linspace(-12, 8, 2001) * 1e-9
    waves = [
        -np.exp(-0.5 * ((t * 1e9 - 0.7) / 0.1) ** 2),
        -0.5 * np.exp(-0.5 * ((t * 1e9 - 0.9) / 0.1) ** 2),
    ]
    first = joint_features(
        [t, t], waves, [[-20, 0], [0, 0]], config=config, waveform_kind="frontend_mV"
    )
    second = joint_features(
        [t, t],
        [2 * w for w in waves],
        [[-20, 0], [0, 0]],
        config=config,
        waveform_kind="frontend_mV",
    )
    assert np.allclose(
        second.diagnostics["signed_integrals"],
        2 * np.array(first.diagnostics["signed_integrals"]),
    )
    assert not np.allclose(first.values[:8], second.values[:8])
    assert np.allclose(first.values[18:], second.values[18:])


def test_current_integral_has_physical_charge_units():
    t = np.linspace(-12, 8, 4001) * 1e-9
    pulse = -2e-6 * np.exp(-0.5 * ((t * 1e9 - 0.8) / 0.1) ** 2)
    f = joint_features(
        [t, t],
        [pulse, pulse],
        [[-20, 0], [0, 0]],
        config=JointFeatureConfig(),
        waveform_kind="current_A",
    )
    assert f.diagnostics["integral_units"] == "fC"
    assert f.diagnostics["signed_integrals"][0] == pytest.approx(
        -2 * np.sqrt(2 * np.pi) * 0.1, rel=1e-6
    )


def test_one_nanoampere_current_pulse_clears_the_default_noise_floor():
    # Two 1 nA peaks: above 5 x 1e-12 A, below 5 x 1e-8 A.
    t = np.linspace(-12, 8, 4001) * 1e-9
    pulse = -1e-9 * np.exp(-0.5 * ((t * 1e9 - 0.8) / 0.1) ** 2)
    for values in [{}, {"shape_samples": 256}]:
        f = joint_features(
            [t, t],
            [pulse, pulse],
            [[-20, 0], [0, 0]],
            config=workflow.feature_config(values, "current_A"),
            waveform_kind="current_A",
        )
        assert f.usable, f.reason
        assert f.diagnostics["baseline_noise"] == [1e-12, 1e-12]
    with pytest.raises(ValueError, match="current_noise_floor_A"):
        workflow.feature_config({"noise_floor": 1e-12}, "current_A")
    assert (
        workflow.feature_config({"noise_floor": 0.5}, "frontend_mV").noise_floor == 0.5
    )


def test_common_clock_shift_keeps_relative_shapes_and_charge():
    t = np.linspace(-12, 8, 2001) * 1e-9
    waves = [-np.exp(-0.5 * ((t * 1e9 - 0.7 - d) / 0.1) ** 2) for d in [0, 0.2]]
    cfg = JointFeatureConfig()
    a = joint_features(
        [t, t], waves, [[-20, 0], [0, 0]], config=cfg, waveform_kind="frontend_mV"
    )
    b = joint_features(
        [t + 0.05e-9, t + 0.05e-9],
        waves,
        [[-20, 0], [0, 0]],
        config=cfg,
        waveform_kind="frontend_mV",
    )
    assert np.allclose(a.values, b.values, atol=1e-10)


def test_unobserved_third_waveform_is_not_read_or_hashed(tmp_path):
    t = np.linspace(-12, 8, 1001) * 1e-9
    pulse = -np.exp(-0.5 * ((t * 1e9 - 0.8) / 0.1) ** 2)
    source = tmp_path / "event.npz"
    np.savez(
        source,
        frontend_time_s_1=t,
        frontend_time_s_2=t,
        frontend_mV_1=pulse,
        frontend_mV_2=pulse,
    )
    manifest = {
        "schema": "raser-joint-strip-dataset-v1",
        "kind": "strip",
        "channels": ["1", "2"],
        "positions_um": [[-20, 0], [0, 0]],
        "waveform_kind": "frontend_mV",
        "response_id": "a" * 64,
        "entrance_reference_um": 29.0,
        "entrance_z_um": 0.0,
        "events": [{"event_id": "one", "waveforms": "event.npz"}],
    }
    path = tmp_path / "dataset.json"
    path.write_text(json.dumps(manifest))
    _, first = workflow.load_dataset(path)
    np.savez(
        source,
        frontend_time_s_1=t,
        frontend_time_s_2=t,
        frontend_mV_1=pulse,
        frontend_mV_2=pulse,
        frontend_time_s_3=np.array([np.nan]),
        frontend_mV_3=np.array([object()]),
    )
    _, second = workflow.load_dataset(path)
    assert first[0]["waveform_hash"] == second[0]["waveform_hash"]
    assert len(second[0]["signals"]) == 2


def test_identical_observations_retain_joint_position_angle_ambiguity():
    y = np.array(
        [(q, u) for q in [-0.8, 0, 0.8] for u in [-2.0, 0.0, 2.0] for _ in range(12)]
    )
    x = np.zeros((len(y), 18 + 2 * 8))
    metadata = {
        "channels": ["1", "2"],
        "feature_config": {"shape_samples": 8},
        "training_event_ids": [],
    }
    model = JointStripResponse.fit(
        x,
        y,
        floors=np.full(x.shape[1], 0.02),
        metadata=metadata,
        usable=np.ones(len(x), dtype=bool),
    )
    calibration = np.zeros((120, x.shape[1]))
    labels = np.random.default_rng(713).uniform([-0.79, -1.9], [0.79, 1.9], (120, 2))
    model.calibrate(
        calibration, labels, usable=[True] * 120, event_ids=[str(i) for i in range(120)]
    )
    row = model.predict(x[0])
    assert not row["accepted"]
    assert row["confidence_sets"]["0.95"]["entrance_intervals_um"] == [[-2.0, 2.0]]
    assert np.allclose(row["confidence_sets"]["0.95"]["slope_intervals"], [[-0.8, 0.8]])


def test_truth_outside_a_small_loss_region_is_not_covered():
    # Losses of order 1e-11: the 95% region of an event at the origin is the
    # single slope 0, and the truth at slope 0.5 lies outside it.
    y = np.repeat([[q, u] for q in (-1, 0, 1) for u in (-1, 0, 1)], 8, axis=0)
    x = np.zeros((len(y), 18 + 2 * 32))
    x[:, :2] = y * 1e-5
    model = JointStripResponse.fit(
        x,
        y,
        floors=np.ones(x.shape[1]),
        metadata={"channels": ["1", "2"], "feature_config": {"shape_samples": 32}},
        usable=np.ones(len(y), dtype=bool),
    )
    model.calibrate(
        np.zeros((99, x.shape[1])),
        np.zeros((99, 2)),
        usable=[True] * 99,
        event_ids=[str(i) for i in range(99)],
    )
    event = np.zeros(x.shape[1])
    row = dict(model.predict(event), event_id="a")
    assert np.allclose(row["confidence_sets"]["0.95"]["slope_intervals"], [[0, 0]])
    scored = workflow.evaluate(
        {},
        [row],
        [SimpleNamespace(values=event)],
        {"a": {}},
        {"a": [0.5, 0.0]},
        model,
    )["joint_uncertainty"]["0.95"]
    assert scored["joint_covered"] == 0
    assert scored["accepted_joint_covered"] == 0


@pytest.mark.parametrize(("step", "base"), [(1e-5, 0.0), (2e-4, 10.0)])
def test_a_covered_truth_lies_in_both_projections(step, base):
    # Calibration and event share a residual `base` that no hypothesis
    # explains, so the 95% limit is the loss base**2 (0 or 100). Its region
    # is the hypothesis (0, 0) alone: a truth at slope 0.4 is 6.4e-9 above
    # the limit of 100 and lies outside the region and its projections. A
    # truth at (step, step) raises the loss by 2 * step**4 = 3.2e-15 for the
    # nonzero base, below half the float spacing at 100, so the summed loss
    # equals the limit; it lies outside both projections and is not covered.
    y = np.repeat([[q, u] for q in (-1, 0, 1) for u in (-1, 0, 1)], 8, axis=0)
    x = np.zeros((len(y), 18 + 2 * 32))
    x[:, :2] = y * step
    model = JointStripResponse.fit(
        x,
        y,
        floors=np.ones(x.shape[1]),
        metadata={"channels": ["1", "2"], "feature_config": {"shape_samples": 32}},
        usable=np.ones(len(y), dtype=bool),
    )
    calibration = np.zeros((99, x.shape[1]))
    calibration[:, 2] = base
    model.calibrate(
        calibration,
        np.zeros((99, 2)),
        usable=[True] * 99,
        event_ids=[str(i) for i in range(99)],
    )
    event = calibration[0]
    row = dict(model.predict(event), event_id="a")
    region = row["confidence_sets"]["0.95"]
    assert region["joint_loss_limit"] == pytest.approx(base**2, rel=1e-12, abs=1e-30)
    truths = [(q, u) for q in np.linspace(-1, 1, 21) for u in np.linspace(-1, 1, 21)]
    truths.append((step, step))
    covered = []
    for q, u in truths:
        scored = workflow.evaluate(
            {},
            [row],
            [SimpleNamespace(values=event)],
            {"a": {}},
            {"a": [q, u]},
            model,
        )["joint_uncertainty"]["0.95"]
        if (np.isclose(q, 0.4) and u == 0) or (q, u) == (step, step):
            assert scored["joint_covered"] == scored["accepted_joint_covered"] == 0
        if scored["joint_covered"]:
            covered.append((q, u))
    assert covered == [(0.0, 0.0)]
    for q, u in covered:
        assert any(lo <= q <= hi for lo, hi in region["slope_intervals"])
        assert any(lo <= u <= hi for lo, hi in region["entrance_intervals_um"])


def test_evaluation_counts_only_rejections_and_scores_each_crossing_group(
    calibrated,
):
    m, model, _, _ = calibrated
    rng = np.random.default_rng(716)
    targets = [(-0.61, 0.7), (0.38, -1.1), (0.63, 1.2), (0.0, 0.0), (0.79, 1.9)]
    events = [pulse_event(q, u, f"g-{i}", rng) for i, (q, u) in enumerate(targets)]
    rows, fs = workflow.predict(m, events, model)
    records = {
        e["event_id"]: {"projected_cell_crossings": ["1"] if q < 0.5 else ["1", "2"]}
        for e, (q, _) in zip(events, targets)
    }
    truth = {e["event_id"]: list(t) for e, t in zip(events, targets)}
    result = workflow.evaluate(m, rows, fs, records, truth, model)
    rejected = [r for r in rows if not r["accepted"]]
    assert 0 < result["accepted_events"] < len(rows)
    assert "ok" not in result["rejection_reasons"]
    assert sum(result["rejection_reasons"].values()) == len(rejected)
    groups = result["truth_only_evaluation_strata"]
    assert set(groups) == {"projected_cells_1", "projected_cells_12"}
    for level, total in result["joint_uncertainty"].items():
        parts = [g["joint_uncertainty"][level] for g in groups.values()]
        assert sum(p["joint_covered"] for p in parts) == total["joint_covered"]
        assert sum(p["input_events"] for p in parts) == total["input_events"]
    for key, group in groups.items():
        members = [
            r
            for r in rows
            if "projected_cells_"
            + "".join(records[r["event_id"]]["projected_cell_crossings"])
            == key
        ]
        assert sum(group["rejection_reasons"].values()) == sum(
            not r["accepted"] for r in members
        )


def test_workflow_evaluate_refuses_rows_without_features(calibrated):
    m, model, _, _ = calibrated
    event = pulse_event(0.2, 0.1, "lonely", np.random.default_rng(715))
    rows, _ = workflow.predict(m, [event], model)
    with pytest.raises(ValueError, match="equal length"):
        workflow.evaluate(m, rows, [], {"lonely": {}}, {"lonely": [0.2, 0.1]}, model)


def write_view(path, channels):
    """A frontend_mV dataset of one pulse read on `channels`."""
    t = np.linspace(-12, 8, 2001) * 1e-9
    pulse = -np.exp(-0.5 * ((t * 1e9 - 0.8) / 0.1) ** 2)
    np.savez(
        path / "event.npz",
        **{f"frontend_time_s_{c}": t for c in channels},
        **{f"frontend_mV_{c}": pulse for c in channels},
    )
    manifest = {
        "schema": "raser-joint-strip-dataset-v1",
        "kind": "strip",
        "channels": list(channels),
        "positions_um": [[20.0 * (int(c) - 2), 0.0] for c in channels],
        "waveform_kind": "frontend_mV",
        "response_id": "a" * 64,
        "entrance_reference_um": 29.0,
        "entrance_z_um": 0.0,
        "events": [{"event_id": "one", "waveforms": "event.npz"}],
    }
    (path / "data.json").write_text(json.dumps(manifest))
    return path / "data.json"


@pytest.mark.parametrize("channels", [["1", "3"], ["2"], ["1"]])
@pytest.mark.parametrize("action", ["features", "calibrate"])
def test_the_template_refuses_views_outside_the_adjacent_ones(
    channels, action, tmp_path
):
    data = write_view(tmp_path, channels)
    with pytest.raises(ValueError, match="template reads the adjacent readout views"):
        workflow.main(
            {
                "joint_action": action,
                "dataset": data,
                "labels": tmp_path / "labels.json",
                "interval_dataset": data,
                "interval_labels": tmp_path / "labels.json",
                "output": tmp_path / "out",
            }
        )
    assert not (tmp_path / "out").exists()


def test_the_template_refuses_an_interval_view_outside_the_adjacent_ones(tmp_path):
    train, interval = tmp_path / "train", tmp_path / "interval"
    train.mkdir()
    interval.mkdir()
    with pytest.raises(
        ValueError,
        match=r"template reads the adjacent readout views .*channels \['1', '3'\]",
    ):
        workflow.main(
            {
                "joint_action": "calibrate",
                "dataset": write_view(train, ["1", "2"]),
                "labels": tmp_path / "labels.json",
                "interval_dataset": write_view(interval, ["1", "3"]),
                "interval_labels": tmp_path / "labels.json",
                "output": tmp_path / "out",
            }
        )
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("channels", [["1", "2"], ["2", "3"], ["1", "2", "3"]])
def test_the_template_reads_each_adjacent_view(channels, tmp_path):
    data = write_view(tmp_path, channels)
    workflow.main(
        {"joint_action": "features", "dataset": data, "output": tmp_path / "f.json"}
    )
    table = json.loads((tmp_path / "f.json").read_text())
    assert [e["usable"] for e in table["events"]] == [True]


def test_a_model_is_refused_once_the_scoring_source_changes(calibrated, monkeypatch):
    m, model, _, _ = calibrated
    event = pulse_event(0.2, 0.1, "scored", np.random.default_rng(717))
    workflow.predict(m, [event], model)
    real = strip_dataset._hash
    monkeypatch.setattr(
        strip_dataset,
        "_hash",
        lambda path: (
            "edited" if str(path).endswith("strip_angle/metrics.py") else real(path)
        ),
    )
    with pytest.raises(ValueError, match="differs from calibrated source"):
        workflow.predict(m, [event], model)


@pytest.mark.parametrize("role", [0, 1])
def test_relabelled_training_and_interval_replays_are_rejected(calibrated, role):
    m, model, populations, _ = calibrated
    event = copy.deepcopy(populations[role][0])
    event["event_id"] = "relabeled"
    with pytest.raises(ValueError, match="leakage"):
        workflow.predict(m, [event], model)


def test_two_and_three_channel_contracts_are_distinct(calibrated):
    m, model, _, _ = calibrated
    changed = {
        **m,
        "channels": ["1", "2", "3"],
        "positions_um": [[-20.0, 0.0], [0.0, 0.0], [20.0, 0.0]],
    }
    with pytest.raises(ValueError, match="contract differs"):
        workflow.predict(changed, [], model)


def test_entrance_labels_are_explicit_and_not_midplane_impact(tmp_path):
    p = tmp_path / "labels.json"
    p.write_text(json.dumps({"events": {"x": {"slopes": [0.4], "impact_um": [1.0]}}}))
    with pytest.raises(ValueError, match="entrance_um"):
        workflow.labels(p, ["x"])


def test_joint_model_roundtrip_and_immutable_outputs(calibrated, tmp_path):
    m, model, _, _ = calibrated
    path = tmp_path / "joint.npz"
    model.save(path)
    restored = JointStripResponse.load(path)
    event = pulse_event(0.33, 0.7, "roundtrip", np.random.default_rng(714))
    a, _ = workflow.predict(m, [event], model)
    b, _ = workflow.predict(m, [event], restored)
    assert a == b
    with pytest.raises(FileExistsError):
        model.save(path)
    with pytest.raises(ValueError, match="immutable"):
        model.calibrate([], [], usable=[], event_ids=[])


def test_coupled_training_locus_is_rejected():
    y = np.repeat(np.array([[-0.5, -1], [0, 0], [0.5, 1]]), 12, axis=0)
    x = np.zeros((len(y), 18 + 2 * 8))
    with pytest.raises(ValueError, match="independently cross"):
        JointStripResponse.fit(
            x,
            y,
            floors=np.ones(x.shape[1]),
            usable=[True] * len(y),
            metadata={"channels": ["1", "2"], "feature_config": {"shape_samples": 8}},
        )


def test_joint_cli_predict_has_no_truth_input():
    from raser.cli.raser import build_parser

    args = build_parser().parse_args(
        [
            "telescope",
            "joint-strip",
            "predict",
            "--dataset",
            "signals.json",
            "--model",
            "model.npz",
            "--output",
            "prediction.json",
        ]
    )
    assert args.joint_action == "predict"
    assert not hasattr(args, "labels")


def test_public_cli_reloads_template_and_scores_one_new_particle(calibrated, tmp_path):
    from raser.cli.raser import main

    manifest, model, _, _ = calibrated
    model_path = tmp_path / "model.npz"
    model.save(model_path)
    event = pulse_event(0.33, 0.7, "cli-new", np.random.default_rng(716))
    np.savez_compressed(
        tmp_path / "wave.npz",
        frontend_time_s_1=event["times_s"][0],
        frontend_time_s_2=event["times_s"][1],
        frontend_mV_1=event["signals"][0],
        frontend_mV_2=event["signals"][1],
    )
    data_path = tmp_path / "dataset.json"
    data_path.write_text(
        json.dumps(
            {
                **manifest,
                "events": [{"event_id": "cli-new", "waveforms": "wave.npz"}],
            }
        )
    )
    labels_path = tmp_path / "labels.json"
    labels_path.write_text(
        json.dumps(
            {
                "events": {
                    "cli-new": {
                        "slopes": [0.33],
                        "entrance_um": [0.7],
                        "projected_cell_crossings": ["2"],
                    }
                }
            }
        )
    )
    output = tmp_path / "evaluation.json"
    assert (
        main(
            [
                "telescope",
                "joint-strip",
                "evaluate",
                "--dataset",
                str(data_path),
                "--labels",
                str(labels_path),
                "--model",
                str(model_path),
                "--output",
                str(output),
            ]
        )
        == 0
    )
    result = json.loads(output.read_text())
    assert result["events"][0]["best_fit"]["slope"] == pytest.approx(0.33, abs=0.04)
    assert result["evaluation"]["input_events"] == 1
    assert result["evaluation"]["all_candidates"]["events"] == 1

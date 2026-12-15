"""Explicit two/three-readout joint entrance-position and angle workflow."""

from __future__ import annotations

from pathlib import Path

from raser.core.analysis.strip_angle.joint_features import (
    JointFeatureConfig,
    joint_features,
)
from raser.core.analysis.strip_angle.joint_strip import JointStripResponse
from raser.core.analysis.strip_angle.metrics import evaluate

from . import strip_dataset
from .strip_dataset import CONTRACT, compatible, independent, labels, load_dataset


def algorithm_hashes():
    root = Path(__file__).resolve().parents[2]
    files = [
        "raser/core/analysis/strip_angle/joint_features.py",
        "raser/core/analysis/strip_angle/joint_strip.py",
        "raser/core/analysis/strip_angle/features.py",
        "raser/core/analysis/strip_angle/metrics.py",
        "raser/core/analysis/strip_angle/response.py",
        "raser_bench/telescope/joint_strip.py",
        "raser_bench/telescope/strip_dataset.py",
    ]
    return {name: strip_dataset._hash(root / name) for name in files}


def features(manifest, events, config):
    return [
        joint_features(
            e["times_s"],
            e["signals"],
            manifest["positions_um"],
            config=config,
            waveform_kind=manifest["waveform_kind"],
        )
        for e in events
    ]


def calibrate(
    manifest,
    events,
    labels_path,
    interval_manifest,
    interval_events,
    interval_labels,
    config,
):
    strip_dataset.check_view("template", manifest["channels"])
    strip_dataset.check_view("template", interval_manifest["channels"])
    compatible(manifest, interval_manifest)
    independent([events, interval_events])
    fs = features(manifest, events, config)
    truth = labels(labels_path, [e["event_id"] for e in events])
    metadata = {k: manifest[k] for k in CONTRACT}
    metadata.update(
        feature_config=config.as_dict(),
        algorithm_sha256=algorithm_hashes(),
        training_event_ids=[e["event_id"] for e in events],
        training_waveform_hashes=[e["waveform_hash"] for e in events],
        training_particle_ids=[e.get("particle_id", e["event_id"]) for e in events],
        interval_event_ids=[e["event_id"] for e in interval_events],
        interval_waveform_hashes=[e["waveform_hash"] for e in interval_events],
        interval_particle_ids=[
            e.get("particle_id", e["event_id"]) for e in interval_events
        ],
        training_manifest_sha256=manifest["manifest_sha256"],
        interval_manifest_sha256=interval_manifest["manifest_sha256"],
        training_labels_sha256=strip_dataset._hash(labels_path),
        interval_labels_sha256=strip_dataset._hash(interval_labels),
        position_scope="transverse entrance x relative to entrance_reference_um at entrance_z_um",
        integral_units="fC"
        if manifest["waveform_kind"] == "current_A"
        else "mV ns (frontend charge proxy)",
    )
    model = JointStripResponse.fit(
        [f.values for f in fs],
        [truth[e["event_id"]] for e in events],
        floors=fs[0].floors,
        metadata=metadata,
        usable=[f.usable for f in fs],
    )
    calibration = features(interval_manifest, interval_events, config)
    target = labels(interval_labels, [e["event_id"] for e in interval_events])
    model.calibrate(
        [f.values for f in calibration],
        [target[e["event_id"]] for e in interval_events],
        usable=[f.usable for f in calibration],
        event_ids=[e["event_id"] for e in interval_events],
    )
    return model


def predict(manifest, events, model):
    compatible(manifest, model.metadata)
    if model.metadata["algorithm_sha256"] != algorithm_hashes():
        raise ValueError("Joint algorithm differs from calibrated source")
    prior = [
        {"event_id": i, "waveform_hash": h, "particle_id": p}
        for role in ["training", "interval"]
        for i, h, p in zip(
            model.metadata[role + "_event_ids"],
            model.metadata[role + "_waveform_hashes"],
            model.metadata.get(
                role + "_particle_ids", model.metadata[role + "_event_ids"]
            ),
        )
    ]
    independent([prior, events])
    fs = features(
        manifest, events, JointFeatureConfig(**model.metadata["feature_config"])
    )
    rows = []
    for event, f in zip(events, fs):
        result = model.predict(f.values, usable=f.usable, reason=f.reason)
        rows.append(
            dict(
                event_id=event["event_id"],
                **result,
                waveform_hash=event["waveform_hash"],
                feature_diagnostics=f.diagnostics,
            )
        )
    return rows, fs


def feature_config(values, waveform_kind):
    """The feature config of the keys `values` of a --feature-config file."""
    if waveform_kind == "current_A" and "noise_floor" in values:
        raise ValueError(
            "noise_floor is the noise floor of frontend_mV input, in mV; give the "
            "noise floor of current_A input as current_noise_floor_A, in A"
        )
    return JointFeatureConfig(**values)


def main(kwargs):
    action = kwargs["joint_action"]
    manifest, events = load_dataset(kwargs["dataset"])
    if action in {"features", "calibrate"}:
        strip_dataset.check_view("template", manifest["channels"])
        config = feature_config(
            strip_dataset._json(kwargs["feature_config"])
            if kwargs.get("feature_config")
            else {},
            manifest["waveform_kind"],
        )
        if action == "features":
            fs = features(manifest, events, config)
            report = {
                "schema": "raser-joint-strip-features-v1",
                "channels": manifest["channels"],
                "events": [
                    {
                        "event_id": e["event_id"],
                        "values": f.values.tolist(),
                        "usable": f.usable,
                        "reason": f.reason,
                        "diagnostics": f.diagnostics,
                    }
                    for e, f in zip(events, fs)
                ],
            }
            strip_dataset._write(kwargs["output"], report)
        else:
            im, ie = load_dataset(kwargs["interval_dataset"])
            model = calibrate(
                manifest,
                events,
                kwargs["labels"],
                im,
                ie,
                kwargs["interval_labels"],
                config,
            )
            Path(kwargs["output"]).parent.mkdir(parents=True, exist_ok=True)
            model.save(kwargs["output"])
    else:
        model = JointStripResponse.load(kwargs["model"])
        rows, fs = predict(manifest, events, model)
        report = {
            "schema": "raser-joint-strip-prediction-v1",
            "channels": manifest["channels"],
            "waveform_kind": manifest["waveform_kind"],
            "events": rows,
            "model_sha256": strip_dataset._hash(kwargs["model"]),
            "dataset_sha256": manifest["manifest_sha256"],
            "algorithm_sha256": algorithm_hashes(),
            "uncertainty_scope": model.metadata["uncertainty_scope"],
        }
        if action == "evaluate":
            truth = labels(kwargs["labels"], [e["event_id"] for e in events])
            report["evaluation"] = evaluate(
                manifest,
                rows,
                fs,
                strip_dataset._json(kwargs["labels"])["events"],
                truth,
                model,
            )
        strip_dataset._write(kwargs["output"], report)
    print(Path(kwargs["output"]).resolve())

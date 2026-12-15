"""Scores of the estimators against the true slope and entrance."""

from __future__ import annotations

from collections import Counter

import numpy as np

from .joint_strip import JOINT_LEVELS


def _finite(event_id, name, value, shape=()):
    """`value` as a float array of `shape`; a wrong shape or a NaN or inf is an
    error that names the event and the field."""
    array = np.asarray(value, dtype=float)
    if array.shape != shape or not np.isfinite(array).all():
        raise ValueError(
            f"event {event_id}: {name} must be finite with shape {shape}, got {value!r}"
        )
    return array


def score(rows, truth, records):
    if not rows:
        raise ValueError("score requires at least one event row")
    for r in rows:
        if r["candidate"] is not None:
            _finite(r["event_id"], "truth", truth[r["event_id"]], (2,))
            _finite(r["event_id"], "candidate angle_deg", r["candidate"]["angle_deg"])
            if r["candidate"]["entrance_um"] is not None:
                _finite(
                    r["event_id"],
                    "candidate entrance_um",
                    r["candidate"]["entrance_um"],
                )

    def metrics(selected):
        available = [r for r in selected if r["candidate"] is not None]
        errors = np.asarray(
            [
                r["candidate"]["angle_deg"]
                - np.degrees(np.arctan(truth[r["event_id"]][0]))
                for r in available
            ]
        )
        positions = [
            r["candidate"]["entrance_um"] - truth[r["event_id"]][1]
            for r in available
            if r["candidate"]["entrance_um"] is not None
        ]
        return {
            "input_events": len(selected),
            "candidate_events": len(available),
            "candidate_fraction": len(available) / len(selected),
            "angle_rmse_deg": float(np.sqrt(np.mean(errors**2)))
            if len(errors)
            else None,
            "angle_bias_deg": float(errors.mean()) if len(errors) else None,
            "angle_std_deg": float(errors.std()) if len(errors) else None,
            "absolute_error_p90_deg": float(np.quantile(abs(errors), 0.9))
            if len(errors)
            else None,
            "entrance_rmse_um": float(np.sqrt(np.mean(np.square(positions))))
            if positions
            else None,
            "strict_accepted_events": None,
            "strict_accepted_fraction": None,
        }

    groups: dict[str, list[dict]] = {}
    for row in rows:
        cells = records[row["event_id"]].get("projected_cell_crossings")
        if cells is not None:
            groups.setdefault(str(len(cells)), []).append(row)
    return dict(
        **metrics(rows),
        statuses=dict(Counter(r["status"] for r in rows)),
        by_geometric_hit_count={
            key: metrics(selected) for key, selected in sorted(groups.items())
        },
        uncertainty_scope="Strict selection and confidence coverage require an independent calibration.",
    )


def _metrics(rows, truth, *, accepted_only=False):
    chosen = [
        r
        for r in rows
        if r.get("best_fit") is not None and (r["accepted"] or not accepted_only)
    ]
    if not chosen:
        return {
            "events": 0,
            "angle": None,
            "entrance": None,
            "wrong_sign": None,
            "angle_tail10": None,
        }
    predicted = np.array(
        [
            _finite(
                r["event_id"],
                "best_fit (slope, entrance_um)",
                [r["best_fit"]["slope"], r["best_fit"]["entrance_um"]],
                (2,),
            )
            for r in chosen
        ]
    )
    actual = np.array(
        [_finite(r["event_id"], "truth", truth[r["event_id"]], (2,)) for r in chosen]
    )
    error = predicted - actual
    error[:, 0] = np.degrees(np.arctan(predicted[:, 0]) - np.arctan(actual[:, 0]))

    def summary(v):
        return {
            "bias": float(v.mean()),
            "rms": float(np.sqrt(np.mean(v * v))),
            "median_absolute": float(np.median(abs(v))),
            "absolute_p95": float(np.quantile(abs(v), 0.95)),
        }

    directional = abs(actual[:, 0]) > 1e-10
    return {
        "events": len(chosen),
        "angle": summary(error[:, 0]),
        "entrance": summary(error[:, 1]),
        "wrong_sign": int(
            np.sum(directional & (np.sign(predicted[:, 0]) != np.sign(actual[:, 0])))
        ),
        "directional_events": int(directional.sum()),
        "angle_tail10": int(np.sum(abs(error[:, 0]) > 10)),
    }


def _regions(rows, fs, truth, model):
    """Joint coverage and mean widths of the regions of `rows` per level."""
    regions = {}
    for level in JOINT_LEVELS:
        available = covered = accepted_covered = 0
        widths = []
        for r, f in zip(rows, fs):
            region = r["confidence_sets"].get(str(level))
            if region is None:
                continue
            available += 1
            widths.append(
                _finite(
                    r["event_id"],
                    f"{level} region widths",
                    [
                        region["total_angle_width_deg"],
                        region["total_entrance_width_um"],
                    ],
                    (2,),
                )
            )
            ok = model.covers(
                f.values,
                region,
                _finite(r["event_id"], "truth", truth[r["event_id"]], (2,)),
            )
            covered += int(ok)
            accepted_covered += int(ok and r["accepted"])
        regions[str(level)] = {
            "input_events": len(rows),
            "with_region": available,
            "joint_covered": covered,
            "joint_coverage_on_inputs": covered / len(rows),
            "joint_coverage_with_region": covered / available if available else None,
            "accepted_joint_covered": accepted_covered,
            "mean_angle_width_deg": float(np.mean(np.array(widths)[:, 0]))
            if widths
            else None,
            "mean_entrance_width_um": float(np.mean(np.array(widths)[:, 1]))
            if widths
            else None,
        }
    return regions


def _rejections(rows):
    """The status counts of the events that were not accepted."""
    return dict(Counter(r["status"] for r in rows if not r["accepted"]))


def evaluate(manifest, rows, fs, truth_records, truth, model):
    if not rows:
        raise ValueError("evaluate requires at least one event row")
    if len(rows) != len(fs):
        raise ValueError("evaluate requires rows and features of equal length")
    strata = {}
    groups: dict[str, list[tuple[dict, object]]] = {}
    for r, f in zip(rows, fs):
        cells = truth_records[r["event_id"]].get("projected_cell_crossings")
        if cells is not None:
            key = "projected_cells_" + "".join(cells)
            groups.setdefault(key, []).append((r, f))
    for key, pairs in groups.items():
        subset = [r for r, _ in pairs]
        strata[key] = {
            "input_events": len(subset),
            "accepted_events": sum(r["accepted"] for r in subset),
            "rejection_reasons": _rejections(subset),
            "all_candidates": _metrics(subset, truth),
            "accepted": _metrics(subset, truth, accepted_only=True),
            "joint_uncertainty": _regions(subset, [f for _, f in pairs], truth, model),
        }
    return {
        "input_events": len(rows),
        "accepted_events": sum(r["accepted"] for r in rows),
        "accepted_fraction": sum(r["accepted"] for r in rows) / len(rows),
        "rejection_reasons": _rejections(rows),
        "all_candidates": _metrics(rows, truth),
        "accepted": _metrics(rows, truth, accepted_only=True),
        "joint_uncertainty": _regions(rows, fs, truth, model),
        "truth_only_evaluation_strata": strata,
        "units": {"angle": "deg", "entrance": "um at declared entrance plane"},
        "projected_cell_scope": "Straight-line crossings of pitch cells; distinct from collected charge and above-threshold signal counts.",
    }

"""Dispatch the single-layer strip workflow to its selected estimator."""

import argparse
import json

import numpy as np

from . import joint_strip, strip_regression


def parser():
    """The arguments of `raser telescope joint-strip`."""
    parser = argparse.ArgumentParser(prog="raser telescope joint-strip")
    actions = parser.add_subparsers(dest="joint_action", required=True)
    for action in ("features", "calibrate", "predict", "evaluate"):
        command = actions.add_parser(action)
        command.add_argument("--dataset", required=True, help="strip waveform manifest")
        command.add_argument("--output", required=True, help="new output file")
        if action in ("features", "calibrate"):
            command.add_argument(
                "--estimator",
                choices=(
                    "template",
                    "difference-peak",
                    "difference-waveform",
                    "ridge",
                    "mlp",
                ),
                default="template",
            )
            command.add_argument(
                "--feature-config", help="feature windows and numerical settings"
            )
        if action in ("calibrate", "evaluate"):
            command.add_argument(
                "--labels", required=True, help="separate slope and entrance labels"
            )
        if action == "calibrate":
            command.add_argument(
                "--interval-dataset", help="independent template interval calibration"
            )
            command.add_argument(
                "--interval-labels", help="independent interval labels"
            )
            command.add_argument(
                "--representation", choices=("summary", "waveform"), default="waveform"
            )
            command.add_argument("--seed", type=int, default=20261120)
            command.add_argument("--epochs", type=int, default=220)
        if action in ("predict", "evaluate"):
            command.add_argument("--model", required=True)
    return parser


def main(kwargs):
    estimator = kwargs.get("estimator", "template")
    if kwargs["joint_action"] in ("predict", "evaluate"):
        with np.load(kwargs["model"], allow_pickle=False) as model:
            schema = json.loads(str(model["metadata"]))["schema"]
        if schema not in ("raser-joint-strip-v1", "raser-strip-regressor-v1"):
            raise ValueError("Unsupported single-layer strip model schema")
        estimator = "template" if schema == "raser-joint-strip-v1" else "regression"
    if estimator == "template":
        if kwargs["joint_action"] == "calibrate" and (
            not kwargs.get("interval_dataset") or not kwargs.get("interval_labels")
        ):
            raise ValueError(
                "Template calibration requires independent interval data and labels"
            )
        return joint_strip.main(kwargs)
    return strip_regression.main(kwargs)

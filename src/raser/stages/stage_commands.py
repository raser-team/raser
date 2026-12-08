"""raser deposit|current|readout|digitizer|trigger|reconstruction|analysis <experiment folder or device>: the chain of
an experiment run up to that stage, with what it lacks before it, the field
among it. raser field is the stage command of the field.

The target is an experiment folder, which its config.json names the
workflow and the device of, or a device, whose experiment is the signal of
its project, <project>/signal, run with the config.json there."""

import json
import os
from functools import partial
from pathlib import Path

from raser.core.device.build_device import device_json
from raser.lifecycle.workflow import WORKFLOWS
from raser.lifecycle.workflow import execute
from raser.lifecycle.workflow import of_run
from raser.lifecycle.workflow import read_config
from raser.lifecycle.workflow import run_arguments
from raser.stages import chain
from raser.supports.paths import project_root_context
from raser.supports.paths import project_of

# stage -> its short command and what it does; its settings are in config.json
STAGES = {
    "deposit": ("dep", "the energy deposited by the source"),
    "current": ("cur", "the induced currents, after the deposits and the field"),
    "readout": ("rdo", "the waveforms of the electronics, after all before them"),
    "digitizer": ("digi", "the waveforms sampled and quantized by the digitizer, after all before them"),
    "trigger": ("trig", "the events the trigger records, after all before them"),
    "reconstruction": ("reco", "every event of the waveforms as a row of its table, after all before them"),
    "analysis": ("ana", "the results of the points, after all before them"),
}


def _experiment(target):
    """The folder, workflow words and device of the experiment `target` names."""
    folder = Path(target).expanduser()
    config = folder / "config.json"
    if config.is_file():
        record = json.loads(config.read_text())
        return folder.resolve(), record["workflow"].split(), record.get("device")
    try:
        device_json(target)
    except FileNotFoundError:
        raise SystemExit(
            f"{target}: neither an experiment folder (a folder with a config.json) "
            "nor a device; give one of them, e.g. work/<device>/signal or HPK-Si-PiN"
        ) from None
    return project_of(target) / "signal", ["signal"], target


def run(stage, kwargs):
    if stage == "readout" and kwargs.get("draw"):
        flags = [
            f
            for f, on in (("-b/--batch", kwargs.get("batch")), ("-t/--test", kwargs.get("test")), ("--dry-run", kwargs.get("dry_run")))
            if on
        ]
        if flags:
            raise SystemExit(f"raser readout --draw: does not support {', '.join(flags)}")
    target = kwargs["target"]
    if target is None:
        if not (Path.cwd() / "config.json").is_file():
            raise SystemExit(
                f"raser {stage}: give an experiment folder or a device, "
                "or run in an experiment folder with config.json"
            )
        target = "."
    folder, words, device = _experiment(target)
    project = folder.parents[len(words) - 1]
    components = kwargs["_components_of"][words[0]]
    if stage == "readout" and kwargs.get("draw"):
        from raser.stages import readout

        with project_root_context(project, components):
            return readout.draw(folder, device, kwargs)
    workflow = WORKFLOWS[" ".join(words)]
    # The stages this command runs: those its config.json chooses.
    config = read_config(workflow, folder)
    workflow = of_run(workflow, config.get("set", {}))
    names = [piece.name for piece in workflow.slices]
    stages = {name.split(".")[0] for name in names} | ({"analysis"} if workflow.analysis else set())
    if stage not in stages:
        raise SystemExit(
            f"{folder}: the experiment {' '.join(words)} has no {stage} slice; its slices: {names}"
        )
    # Its files are found as its own command finds them; the jobs are its own.
    options = {**kwargs, "det_name": device, "until": stage, "_entry_command_prefix": (words[0],)}
    if (folder / "config.json").is_file():
        # A job on the cluster starts the command again from the experiment
        # folder: the target is written as the whole path.
        argv = kwargs.get("_argv") or []
        if kwargs["target"] is not None:
            options["_argv"] = [str(folder) if word == kwargs["target"] else word for word in argv]
        else:
            commands = {stage, STAGES[stage][0]}
            at = next((index for index, word in enumerate(argv) if word in commands), None)
            options["_argv"] = (
                argv
                if at is None
                else [*argv[: at + 1], str(folder), *argv[at + 1 :]]
            )
    here = os.getcwd()
    with project_root_context(project, components):
        if folder.is_dir():
            os.chdir(folder)  # the experiment of this folder, wherever it is
        try:
            return execute(workflow, options)
        finally:
            os.chdir(here)


def register(subparsers):
    for stage, (short, does) in STAGES.items():
        parser = subparsers.add_parser(
            stage, aliases=[short], help=f"stage: {does}, in an experiment or a device's signal"
        )
        parser.add_argument(
            "target",
            nargs="?",
            help="experiment folder, or a device for work/<device>/signal; defaults to "
            "'.' when config.json is in the current folder",
        )
        if stage == "readout":
            parser.add_argument(
                "--draw",
                choices=("schematic", "impulse_response"),
                help="draw the schematics of the parts of the amplifier chain of "
                "the experiment, or its response to a 1 fC impulse, into "
                "work/afe/<chain>/plots/, and run nothing",
            )
        chain.run_arguments(parser)
        run_arguments(parser)
        parser.set_defaults(_run=partial(run, stage))

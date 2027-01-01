"""raser deposit|current|readout|digitizer|trigger|reconstruction|analysis <experiment folder or device>: the chain of
an experiment run up to that stage, with what it lacks before it, the field
among it. raser field is the stage command of the field.

The target is an experiment folder, which its config.json names the
workflow and the device of, or a device, whose experiment is the signal of
its project, <project>/signal, run with the config.json there."""

import argparse
import json
import os
from functools import partial
from pathlib import Path

from raser.core.device.build_device import device_json
from raser.lifecycle.workflow import WORKFLOWS
from raser.lifecycle.workflow import active_project_root
from raser.lifecycle.workflow import execute
from raser.lifecycle.workflow import of_run
from raser.lifecycle.workflow import read_config
from raser.lifecycle.workflow import run_arguments
from raser.supports.components import component_directory
from raser.supports.paths import calling_folder
from raser.supports.paths import fixed_calling_folder
from raser.supports.paths import is_path_input
from raser.supports.paths import named_project
from raser.supports.paths import project_root_context

# stage -> its short command and what it does; its settings are in config.json
STAGES = {
    "deposit": ("dep", "the energy deposited by the source"),
    "current": ("cur", "the induced currents, after the deposits and the field"),
    "readout": ("rdo", "the waveforms of the electronics, after all before them"),
    "digitizer": (
        "digi",
        "the waveforms sampled and quantized by the digitizer, after all before them",
    ),
    "trigger": ("trig", "the events the trigger records, after all before them"),
    "reconstruction": (
        "reco",
        "every event of the waveforms as a row of its table, after all before them",
    ),
    "analysis": ("ana", "the results of the points, after all before them"),
}

_BATCH = ("batch", "-b/--batch", bool)
_TEST = ("test", "-t/--test", bool)
_DRY_RUN = ("dry_run", "--dry-run", bool)
_MEM = ("mem", "-mem", lambda value: value is not None and value != 1)
_DISALLOWED_DRAW_OPTIONS = {
    "analysis": (
        _BATCH,
        _TEST,
        _DRY_RUN,
        ("jobs", "-s/--jobs", lambda v: v is not None),
        ("seed", "--seed", lambda v: v is not None),
        ("mem", "-mem", lambda v: v is not None),
        ("seed_folder", "--seed-folder", lambda v: v is not None),
        ("generation", "--generation", lambda v: v is not None),
        ("run_id", "--run-id", lambda v: v is not None),
    ),
    "field": (
        _BATCH,
        _TEST,
        _DRY_RUN,
        _MEM,
        ("threads", "--threads", lambda value: value is not None),
        ("iv", "-iv", bool),
        ("cv", "-cv", lambda value: value is not None),
        ("wf", "-wf", bool),
        ("umf", "-umf", bool),
        ("bias", "-bias", lambda value: value is not None),
        (
            "irradiation_flux",
            "-irr/--irradiation_flux",
            lambda value: value is not None,
        ),
        ("mode", "--mode", lambda value: value is not None),
        ("input", "-ext/--extract", lambda value: value is not None),
        ("flip", "-flip", bool),
        ("tcad_trapping", "--tcad-trapping", lambda value: value is not None),
        ("generation", "--generation", lambda value: value is not None),
        ("run_id", "--run-id", lambda value: value is not None),
        ("job_dir", "--job-dir", lambda value: value is not None),
        ("job_index", "--job-index", lambda value: value is not None),
    ),
    "deposit": (
        _BATCH,
        _TEST,
        _DRY_RUN,
        ("jobs", "-s/--jobs", lambda v: v is not None),
        ("seed", "--seed", lambda v: v is not None),
        ("mem", "-mem", lambda v: v is not None),
        ("run_job", "--run-job", lambda v: v is not None),
    ),
    "network": (
        _BATCH,
        _DRY_RUN,
        _TEST,
        ("jobs", "-s/--jobs", lambda v: v is not None),
        ("seed", "--seed", lambda v: v is not None),
        _MEM,
        ("run_job", "--run-job", lambda v: v is not None),
    ),
}


def disallowed_draw_flags(kwargs, draw):
    """Active options that this draw command refuses, in diagnostic order."""
    return [
        flag
        for key, flag, active in _DISALLOWED_DRAW_OPTIONS[draw]
        if active(kwargs.get(key))
    ]


READOUT_DRAW_MODES = ("schematic", "impulse_response", "impulse", "network")


def _readout_shape_parser() -> argparse.ArgumentParser:
    parser = _stage_parser("readout")
    parser.add_argument("-h", "--help", action="store_true")
    for action in parser._actions:
        if action.type is not None:
            action.type = str
    return parser


def normalize_readout_draw_args(argv: list[str]) -> list[str]:
    """Insert the default schematic mode when `--draw` is followed by a target or option.

    `raser readout --draw <exp>` means `--draw schematic <exp>`; explicit
    `--draw schematic|impulse_response|impulse|network` and invalid modes with
    a target stay as written so argparse rejects an unknown mode.
    """
    args = list(argv)
    command_at = None
    for index, token in enumerate(args):
        if token in ("-b", "--batch", "-t", "--test") or (
            token.startswith("-") and set(token[1:]) <= {"b"}
        ):
            continue
        if token in ("readout", "rdo"):
            command_at = index
        break
    if command_at is None:
        return args
    tail = args[command_at + 1 :]
    probe_parser = _readout_shape_parser()
    for offset, token in enumerate(tail):
        if token == "--":
            break
        if token.startswith("--draw="):
            value = token.split("=", 1)[1]
            if not value or value in READOUT_DRAW_MODES:
                break
            probe = [*tail[:offset], "--draw", "schematic", value, *tail[offset + 1 :]]
            try:
                probe_parser.parse_args(probe)
            except ValueError:
                break
            return [*args[: command_at + 1], *probe]
        if token != "--draw":
            continue
        if offset + 1 >= len(tail) or tail[offset + 1].startswith("-"):
            return [
                *args[: command_at + 1],
                *tail[: offset + 1],
                "schematic",
                *tail[offset + 1 :],
            ]
        value = tail[offset + 1]
        if value in READOUT_DRAW_MODES:
            break
        probe = [*tail[: offset + 1], "schematic", *tail[offset + 1 :]]
        try:
            probe_parser.parse_args(probe)
        except ValueError:
            break
        return [*args[: command_at + 1], *probe]
    return args


def _experiment(target):
    """The folder, workflow words and device of the experiment `target` names.
    A bare name is first its project, ./<name>, copied from its built-in
    template when it is not there: an application when the project holds a
    config.json, else a device whose experiment is <project>/signal."""
    bare = not is_path_input(target)
    folder = (
        named_project(target) if bare else calling_folder() / Path(target).expanduser()
    )
    config = folder / "config.json"
    if config.is_file():
        record = json.loads(config.read_text())
        return folder.resolve(), record["workflow"].split(), record.get("device")
    if bare:
        return folder / "signal", ["signal"], target
    try:
        device_json(target)
    except FileNotFoundError:
        raise SystemExit(
            f"{target}: neither an experiment folder (a folder with a config.json) "
            "nor a device; give one of them, e.g. HPK-Si-PiN/signal or HPK-Si-PiN"
        ) from None
    return named_project(target) / "signal", ["signal"], target


def _attach_stage_arguments(parser, stage: str) -> None:
    parser.add_argument(
        "target",
        nargs="?",
        help="experiment folder, or a device for ./<device>/signal; defaults to "
        "'.' when config.json is in the current folder",
    )
    run_arguments(parser)
    if stage == "analysis":
        parser.add_argument(
            "--draw",
            metavar="TARGET",
            help="redraw a saved DUT/reference fit and export CSV tables (CSV only for a threshold scan)",
        )
        parser.add_argument(
            "--plot-dir",
            metavar="DIR",
            help="output for a saved node (fit/) or --draw (plots/)",
        )
        parser.set_defaults(mem=None)
    if stage == "deposit":
        parser.add_argument(
            "--draw",
            action="store_true",
            help="draw the static layout of the setup and source from config.json",
        )
        parser.add_argument(
            "-t",
            "--test",
            action="store_true",
            default=argparse.SUPPRESS,
            help=argparse.SUPPRESS,
        )
        parser.add_argument("--run-job", nargs="?", const=True, help=argparse.SUPPRESS)
        parser.set_defaults(mem=None)  # distinguish an explicit -mem 1 from no option
    if stage == "readout":
        parser.add_argument(
            "--draw",
            nargs="?",
            const="schematic",
            metavar="MODE",
            choices=READOUT_DRAW_MODES,
            help="draw the amplifier chain's schematic (MODE may be omitted, default schematic; "
            "choices: schematic, impulse_response, impulse, network), its response to a 1 fC "
            "impulse, or the device's resistive-layer network (e.g. raser readout --draw HPK-Si-PiN)",
        )
        parser.add_argument(
            "--at",
            default=None,
            help="impulse point x,y [um] (or x [um] for strips) for --draw network",
        )
        parser.add_argument(
            "--set",
            action="append",
            metavar="ADDRESS=VALUE",
            help="override a setting for --draw network",
        )


class _SilentParser(argparse.ArgumentParser):
    def error(self, message: str):
        raise ValueError(message)


def _stage_parser(stage: str) -> argparse.ArgumentParser:
    parser = _SilentParser(add_help=False)
    _attach_stage_arguments(parser, stage)
    return parser


def _replace_stage_target(
    argv: list[str], stage: str, target: str | None, folder: Path
) -> list[str]:
    """Rewrite only the positional stage target token to `folder` without altering option values."""
    commands = {stage, STAGES[stage][0]}
    at = next((index for index, word in enumerate(argv) if word in commands), None)
    if at is None:
        return list(argv)
    if target is None:
        return [*argv[: at + 1], str(folder), *argv[at + 1 :]]
    parser = _stage_parser(stage)
    sentinel = "__raser_stage_target_sentinel__"
    while sentinel in argv:
        sentinel += "_"
    tail = list(argv[at + 1 :])
    for pos, word in enumerate(tail):
        if word != target:
            continue
        probe = list(tail)
        probe[pos] = sentinel
        try:
            parsed = parser.parse_args(probe)
        except ValueError:
            continue
        if parsed.target == sentinel:
            updated = list(argv)
            updated[at + 1 + pos] = str(folder)
            return updated
    return list(argv)


def _reject_chain_options(kwargs):
    """Refuse simulation-chain run options passed to `--draw network` instead
    of silently ignoring them."""
    given = disallowed_draw_flags(kwargs, "network")
    if given:
        joined = ", ".join(given)
        raise SystemExit(
            f"--draw network does not take {joined}; pass only [path], --at and --set"
        )


def run(stage, kwargs):
    target = kwargs["target"]
    draw = kwargs.get("draw")
    if stage == "analysis":
        saved = calling_folder() / Path(target).expanduser() if target else Path.cwd()
        if draw is not None or (saved / "node.json").is_file():
            if draw == "":
                raise SystemExit("raser analysis --draw: expected a target directory")
            flags = disallowed_draw_flags(kwargs, "analysis")
            if flags or (draw is not None and target is not None):
                mode = "--draw" if draw is not None else "NODE"
                raise SystemExit(
                    f"raser analysis {mode}: does not support {', '.join(flags or [target])}"
                )
            from raser.stages import analysis

            output = kwargs.get("plot_dir")
            if output == "":
                raise SystemExit(
                    "raser analysis --plot-dir: expected an output directory"
                )
            folder = (
                calling_folder() / Path(draw).expanduser()
                if draw is not None
                else saved
            )
            destination = (
                calling_folder() / Path(output).expanduser() if output else None
            )
            path = analysis.saved_analysis(folder, destination, fit=draw is None)
            print(f"raser: wrote analysis outputs in {path}")
            return
        if kwargs.get("plot_dir") is not None:
            raise SystemExit(
                "raser analysis: --plot-dir requires --draw or a saved analysis node"
            )
        if kwargs.get("mem") is None:
            kwargs["mem"] = 1
    if stage == "deposit":
        if draw:
            flags = disallowed_draw_flags(kwargs, "deposit")
            if flags:
                raise SystemExit(
                    f"raser deposit --draw: does not support {', '.join(flags)}"
                )
        elif kwargs.get("run_job") is not None:
            raise SystemExit("raser deposit: does not support --run-job")
        if kwargs.get("mem") is None:
            kwargs["mem"] = 1
    if stage == "readout":
        if draw == "impulse":
            draw = kwargs["draw"] = "impulse_response"
        if kwargs.get("at") is not None and draw != "network":
            raise SystemExit("--at can only be used with --draw network")
        if kwargs.get("set") and draw != "network":
            raise SystemExit("--set can only be used with --draw network")
        if draw == "network":
            _reject_chain_options(kwargs)
            from raser.stages import readout

            return readout.draw_network({**kwargs, "target": target or "."})
    if stage == "readout" and draw:
        flags = [
            f
            for f, on in (
                ("-b/--batch", kwargs.get("batch")),
                ("-t/--test", kwargs.get("test")),
                ("--dry-run", kwargs.get("dry_run")),
            )
            if on
        ]
        if flags:
            raise SystemExit(
                f"raser readout --draw: does not support {', '.join(flags)}"
            )
    if target is None:
        if not (Path.cwd() / "config.json").is_file():
            raise SystemExit(
                f"raser {stage}: give an experiment folder or a device, "
                "or run in an experiment folder with config.json"
            )
        target = "."
    folder, words, device = _experiment(target)
    workflow = WORKFLOWS[" ".join(words)]
    project = active_project_root(workflow, folder, kwargs)
    components = kwargs["_components_of"][words[0]]
    if draw:
        with project_root_context(project, components):
            if stage == "deposit":
                from raser.stages import deposit

                return deposit.draw(folder, workflow, device, kwargs)
            from raser.stages import readout

            return readout.draw(folder, device, kwargs)
    # The stages this command runs: those its config.json chooses.
    with project_root_context(project, components), component_directory(folder):
        config = read_config(workflow, folder)
        workflow = of_run(workflow, config.get("set", {}))
    names = [piece.name for piece in workflow.slices]
    stages = {name.split(".")[0] for name in names} | (
        {"analysis"} if workflow.analysis else set()
    )
    if stage not in stages:
        raise SystemExit(
            f"{folder}: the experiment {' '.join(words)} has no {stage} slice; its slices: {names}"
        )
    # Its files are found as its own command finds them; the jobs are its own.
    options = {
        **kwargs,
        "det_name": device,
        "until": stage,
        "_entry_command_prefix": (words[0],),
        "_application": workflow.application,
    }
    if (folder / "config.json").is_file():
        # A job on the cluster starts the command again from the experiment
        # folder: only the positional target is written as the whole path.
        argv = kwargs.get("_argv") or []
        options["_argv"] = _replace_stage_target(argv, stage, kwargs["target"], folder)
    here = os.getcwd()
    with project_root_context(project, components), fixed_calling_folder():
        if folder.is_dir():
            os.chdir(folder)  # the experiment of this folder, wherever it is
        try:
            return execute(workflow, options)
        finally:
            os.chdir(here)


def register(subparsers):
    for stage, (short, does) in STAGES.items():
        parser = subparsers.add_parser(
            stage,
            aliases=[short],
            help=f"stage: {does}, in an experiment or a device's signal",
        )
        _attach_stage_arguments(parser, stage)
        parser.set_defaults(_run=partial(run, stage))

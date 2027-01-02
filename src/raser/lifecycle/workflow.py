"""`raser <command> -s <n>`: an experiment, its points, a seed folder in each, n jobs."""

from __future__ import annotations

import argparse
import errno
import fcntl
import hashlib
import itertools
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
import traceback
from contextlib import ExitStack, contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
from dataclasses import field
from dataclasses import replace
from pathlib import Path
from typing import Callable, Collection, IO, Mapping

import raser
from raser.supports.components import load_component
from raser.supports.components import component_directory
from raser.supports.components import config_path
from raser.core.device.build_device import device_file, device_json, validate_device_keys
from raser.supports.seeding import MAX_INT64
from raser.lifecycle import jobs
from raser.lifecycle import nodes
from raser.lifecycle import scheduler
from raser.lifecycle import slices
from raser.supports.paths import REPO_ROOT
from raser.supports.paths import calling_folder
from raser.supports.paths import is_path_input
from raser.supports.paths import project_of
from raser.supports.paths import project_path
from raser.supports.paths import project_root
from raser.supports.paths import project_root_context
from raser.supports.paths import refuse_in_templates


WORKFLOWS: dict = {}  # the workflows that have a command, by name
# The sections of a config.json written in sections, in the order it holds them.
SECTIONS = ("field", "deposit", "current", "readout", "digitizer", "trigger", "reconstruction", "analysis")
# Upper bound of `--seed` (inclusive): matches signed 64-bit HDF5/CLHEP seed ceiling
# (`seeding.MAX_INT64`) and keeps `seed_<seed>` <= 24 B so submission records stay well under NAME_MAX.
MAX_SEED = MAX_INT64


def validate_seed(value: object) -> int:
    """Validate a master seed integer in [0, MAX_SEED]."""
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_SEED:
        preview = (
            f"<int ({value.bit_length()} bits)>"
            if isinstance(value, int) and not isinstance(value, bool) and abs(value) >= 10**40
            else repr(value)
        )
        raise ValueError(f"seed must be an integer in [0, {MAX_SEED}], not {preview}")
    return value


def _parse_seed(raw: str) -> int:
    """Parse and validate a CLI `--seed` integer in [0, MAX_SEED]."""
    preview = raw if len(raw) <= 40 else f"{raw[:20]}... ({len(raw)} chars)"
    try:
        value = int(raw)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"seed must be an integer in [0, {MAX_SEED}], got {preview!r}"
        ) from None
    try:
        return validate_seed(value)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"seed must be an integer in [0, {MAX_SEED}], got {preview}"
        ) from None


class Running(SystemExit):
    """Another process runs this already: a folder of a command, or a job.
    The command stops with the message alone."""


def _lock(path, what, wait=False) -> IO[str] | None:
    """Hold the lock on `path` until the handle it returns is closed or the
    process ends; Running when another process holds it. A file system that
    cannot lock, as some network ones, gets a warning, and the run goes on.
    With wait, it waits for the other process instead. A lock in the
    built-in templates, through any link, is refused before anything is made."""
    path = Path(path)
    resolved = refuse_in_templates(path)
    resolved.parent.mkdir(parents=True, exist_ok=True)
    handle = open(resolved, "a")
    try:
        if wait:
            fcntl.flock(handle, fcntl.LOCK_EX)
        else:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        raise Running(f"{what} is run by another process now; run the command again when it is done") from None
    except OSError as error:
        handle.close()
        if error.errno not in (errno.ENOLCK, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EINVAL):
            raise
        print(f"warning: {path} cannot be locked here ({error.strerror}): nothing keeps another command off it")
        return None
    return handle


def _running_jobs(folder) -> list[int]:
    """The jobs of a seed or point folder whose lock another process holds;
    a lock is only looked at, none is made."""
    running = []
    for path in sorted(Path(folder).glob("batch/job_*.lock")):
        refuse_in_templates(path)
        if not path.is_file():
            continue
        try:
            handle = open(path, "r+")
        except FileNotFoundError:
            continue
        with handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                running.append(int(path.stem.split("_")[1].split(".")[0]))
            except OSError:
                pass  # a file system that cannot lock tells nothing
    return sorted(set(running))


def _folder_lock(folder) -> Path:
    """The lock of a seed or point folder, beside it, so that it holds when the folder is put aside."""
    folder = Path(folder)
    return folder.parent / f".{folder.name}.lock"


def _waiting_lock(folder) -> Path:
    """The lock of the list of commands that wait for the jobs of a folder, beside it."""
    folder = Path(folder)
    return folder.parent / f".{folder.name}.waiting.lock"


@contextmanager
def _record_lock(folder, root=None):
    """Serialize run.json switches and mark publication. Lock the views
    second for runs whose generation can also change under .views/."""
    held = _lock(_waiting_lock(folder), f"the run record of {folder}", wait=True)
    with held or nullcontext(), views_lock(root) if root is not None else nullcontext():
        yield


@contextmanager
def _submitted_lock(folder, tag):
    """Serialize attempt checks/replacements against a finishing worker's
    `.submitted` unlink for the same generation or run_id."""
    digest = hashlib.sha256((tag or "").encode("utf-8")).hexdigest()[:12]
    lock_path = Path(folder) / "batch" / f".submitted.{digest}.lock"
    held = _lock(lock_path, f"the submission records of {folder}", wait=True)
    with held or nullcontext():
        yield


@dataclass(frozen=True)
class Workflow:
    """What an application hands in."""

    name: str  # command words, "signal" or "telescope"; folder ./<device>/<words>
    job: Callable | None = None  # runs one job; receives the options as a dict
    # Instead of `job`: the Slices of slices.py that a job runs one after
    # another. A slice is run again when what it or a slice it reads
    # (Slice.needs) reads changed; the slices it does not read stay as they are.
    slices: tuple = ()
    keys: tuple = ()  # the options an experiment may set; their values are those of config.json
    components: Mapping = field(default_factory=dict)  # kind of json file -> the option naming it
    # The options that may be null, each whose page gives null a meaning, as
    # trigger.device names no trigger device of its own. Any other option that
    # a slice of the run reads and that is null is an error.
    nullable: tuple = ()
    # kind of file -> the function that reads the file its option names into
    # a dict, for a file that is not json, such as the SPICE files of a chain
    readers: Mapping = field(default_factory=dict)
    # kind of file -> (get_value(file_dict, steps, address), set_value(file_dict, steps, value, address))
    # for component files whose addresses do not map directly onto nested dict keys
    accessors: Mapping = field(default_factory=dict)
    # kind of file -> (the kind of file it is read from, the function that
    # reads it from that file): a file that another one names, such as the
    # source a g4setup names. Made after the options are written into the files.
    derived: Mapping = field(default_factory=dict)
    in_file: Mapping = field(default_factory=dict)  # option -> where its value sits in a file
    # Addresses of blocks inside a file, "<kind>.<key>...", whose keys may be
    # new: a key given below one is added to the block, or replaces the key
    # there; a file without the block gets an empty one.
    open_blocks: tuple = ()
    # Exact addresses inside a component file, "<kind>.<key>", that may be
    # absent from the file itself and added when supplied by config.json.
    open_keys: tuple = ()
    # Addresses of keys inside the file of a slot, "<section>.<slot>.<key>",
    # whose value in the object of the slot in config.json is taken whole, as
    # a mapping with a value per slot of a trigger device, its nulls kept,
    # and not split into keys down into the file.
    whole_keys: tuple = ()
    device: bool = True  # the command names a device
    application: bool = False  # True when the experiment folder itself is the project root
    # False: nothing is drawn; a point holds one run, in its own folder, and its
    # job is started by every command: the job itself sees what is left to do.
    seeds: bool = True
    # (the run.json of an old run, the record of this one) -> what makes the old
    # run out of date, or None. Not given: any difference between the two does,
    # and so do uncommitted changes of the code.
    outdated: Callable | None = None
    # the options of a command -> the settings of its command line that change
    # what its jobs write and that no option of the experiment holds, such as
    # the linear solver of a field; recorded in run.json, other ones make the
    # run out of date whatever `outdated` judges. Given no options, the
    # default settings.
    settings: Callable | None = None
    command: Callable | None = None  # extra words of the job command
    # extra run-resource words appended to child job commands, excluded from shared folder hashes
    runtime_command: Callable | None = None
    # the options of a command -> its experiment folder, for an experiment that
    # is not at ./<device>/<words>, such as one inside another experiment
    folder: Callable | None = None
    # Groups of keys of which one is given: a key of a group given on the
    # command line or in an overlay leaves out the others of its group in the
    # config's "set"; two of a group in one layer are an error.
    exclusive: tuple = ()
    # More than one device: name -> (its device, None for the one the command
    # names; the positions it takes). Each device file is files[name]["device"],
    # its options at the addresses <name>.device.... One device is the one the
    # command names, in files["device"].
    devices: Mapping = field(default_factory=dict)
    # (the placed devices, the source snapshot, the picture path without
    # .png) -> draws the static layout of an experiment whose deposits are its
    # own Geant4 world, in place of the layout `raser deposit --draw` draws
    # from a g4setup.
    layout: Callable | None = None
    # The sections of config.json, for an experiment whose settings are
    # written whole in sections: its keys are then addresses <section>.<key>,
    # config.json holds every one of them, a key it lacks or does not know is
    # an error, and each slice reads those of its stage under their bare names.
    sections: tuple = ()
    # Those of the sections whose settings say what is measured: a list of
    # values for one of them is a scan, a run of the experiment for each
    # value. A setting of the other sections says how what was measured is
    # analysed: a list is its value, and it is not scanned.
    scanned: tuple = ()
    # <section>.<slot> -> the kind of file the slot names: a key inside that
    # file is given as <section>.<slot>.<keys down to it>.
    slots: Mapping = field(default_factory=dict)
    # The last stage of the chain, the analysis: (the experiment folder, the
    # generation of the views of the run) -> the results of its points whose
    # jobs are all done, and the run published when they all have one. It works on the jobs
    # of a point together, so it is no slice of a job: the command runs it
    # when its jobs are done, and so does the last job on the cluster.
    analysis: Callable | None = None
    # The settings of a run, the "set" of config.json, choose the slices this
    # run runs. An experiment whose stages follow a setting, such as
    # reconstruction.hits, chooses them so.
    reslice: Callable | None = None
    # The sections whose stages this run's settings dropped, and the settings
    # of the stages that no slice of this run reads, as the field of a slot
    # whose hits come from its deposits: they and the component files they
    # name are in no node.
    idle: tuple = ()
    # Settings only this experiment has, beside those of its stages: its
    # config.json writes them like the others, and one missing is told.
    own_keys: tuple = ()
    # Settings a config.json may leave out: one left out is not there at all,
    # which is not null, so that a page may give the two different meanings.
    # A written config.json holds one when it is there, null too.
    optional: tuple = ()
    # Settings a config.json does not hold: only a run made for a point of
    # another experiment (execute with register=False) is handed them.
    internal: tuple = ()
    # The slots that only record the energy deposited in them, Slot.direct_edep:
    # the device file of each says "direct_edep": true, and only theirs do.
    direct_edep: frozenset = frozenset()
    # A check of the experiment on each point, (options, files, left_out),
    # once its options and files are resolved and before any job starts.
    validate: Callable[[Mapping, Mapping, Collection[str]], None] | None = None
    # Stage-level point checks run before `validate` without replacing it.
    stage_validate: tuple[Callable[[Mapping, Mapping, Collection[str]], None], ...] = ()

    @property
    def words(self):
        return self.name.split()

    def attach(self, parser):
        run_arguments(parser, self.seeds)
        if self.slices:
            parser.add_argument("--job-slices", help=argparse.SUPPRESS)
        parser.add_argument("--job-dir", help=argparse.SUPPRESS)
        parser.add_argument("--job-index", type=int, help=argparse.SUPPRESS)
        parser.set_defaults(_run=lambda kwargs: execute(self, kwargs))
        WORKFLOWS[self.name] = self


def of_run(workflow, options, files=None):
    """The slices a run already made has, from the options it was made with:
    a workflow whose stages a setting chooses takes the slices that setting
    gives, and the sections of the stages it leaves out are idle; the others
    keep their own. A workflow already resliced keeps the stages it left out
    idle while the new slices do not have them. A setting of the stages that
    no new slice reads, though its section has slices, is idle too.

    When `files` (the component snapshots recorded in run.json) is given, it is
    handed to `workflow.reslice` under `_files` so slice selection reads the
    frozen component content instead of re-reading files from disk."""
    if workflow.reslice is None:
        return workflow
    reslice_options = {**options, "_files": files} if files is not None else options
    pieces = workflow.reslice(reslice_options)
    if pieces is None:
        return workflow
    kept = {piece.name.split(".", 1)[0] for piece in pieces}
    before = {piece.name.split(".", 1)[0] for piece in workflow.slices}
    sections = (set(workflow.sections) & {*workflow.idle}) | before
    idle = sections - kept
    unread = {
        key
        for key in set(workflow.keys) - set(workflow.own_keys)
        if key.split(".", 1)[0] in kept and not slices.owners(pieces, key, named_only=True)
    }
    return replace(workflow, slices=pieces, idle=tuple(sorted(idle | unread)))


def _idle(workflow) -> tuple:
    """The sections whose settings no slice of this run reads: those its
    settings dropped, and the analysis, whose settings belong to the final
    analysis and to no slice."""
    return ("analysis", *workflow.idle) if "analysis" in workflow.sections else workflow.idle


def options_of_run(workflow, folder) -> dict:
    """The options the run in `folder` was made with, from its run.json. A
    folder with no run.json is an experiment not run yet: the settings of its
    config.json, as the command that runs it reads them."""
    folder = Path(folder)
    record = _read(folder / "run.json")
    if record:
        return record.get("options", {})
    return read_config(workflow, folder).get("set", {})


def _parse_jobs(text: str) -> int:
    try:
        count = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a positive integer") from None
    if count < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return count


def run_arguments(parser, seeds=True):
    """The options of how a command runs: its jobs and their seeds, the
    cluster and a dry run. A command that runs a workflow of its own
    gets them from `Workflow.attach`."""
    if seeds:
        parser.add_argument("-s", "--jobs", type=_parse_jobs)
        parser.add_argument("--seed", type=_parse_seed)
        # A job on the cluster that starts the command again goes on in the seed
        # folder of the command, whatever names it, not in a new one.
        parser.add_argument("--seed-folder", help=argparse.SUPPRESS)
    # ... and in the generation of the views of that run, while it is the run of its label.
    parser.add_argument("--generation", help=argparse.SUPPRESS)
    parser.add_argument("--run-id", help=argparse.SUPPRESS)
    parser.add_argument("-b", "--batch", action="store_true")
    parser.add_argument("-mem", type=int, default=1)
    parser.add_argument("--dry-run", action="store_true")


def project_of_experiment(workflow, root: str | os.PathLike, *, application: bool | None = None) -> Path:
    """The project folder that owns the experiment in `root`.

    An application experiment IS its project folder (`root`). A bench/command
    experiment at `<project>/<workflow.words...>` (such as `./my-PiN/signal`
    or `./TAICHU3-tilt15/telescope`) belongs to `root.parents[len(words) - 1]`,
    unless `root` itself holds `components/` or does not end with `workflow.words`
    (as when copied standalone with `raser new`), in which case `root` itself is
    its project folder.
    """
    resolved = Path(root).resolve()
    is_app = workflow.application if application is None else application
    if is_app:
        return resolved
    words = tuple(workflow.words)
    if words and resolved.parts[-len(words):] == words and not (resolved / "components").is_dir():
        return resolved.parents[len(words) - 1]
    return resolved


def _is_application(workflow, kwargs: Mapping | None = None) -> bool:
    """Whether `workflow` or `kwargs` runs as an application experiment."""
    return workflow.application or bool((kwargs or {}).get("_application"))


# The json of the device the command of the run this process is in names,
# found once as _point finds it, in the project and experiment the run
# starts in: a run hands its slices the content of the json, and the files
# the json names are beside that json, not beside another of its name in a
# project the run switches into.
# A json not found is told when the run asks for it, not before.
_DEVICE: ContextVar[Path | FileNotFoundError | None] = ContextVar(
    "raser_device_of_run", default=None
)


def _device_target(workflow, kwargs):
    """The device the command names, as _point reads it: a path that
    config.json gives, for an application or as `_device_of_config` says,
    is from its experiment folder."""
    target = kwargs.get("det_name")
    from_config = _is_application(workflow, kwargs) or kwargs.get("_device_of_config")
    if target is not None and from_config and is_path_input(target):
        target = config_path(target)
    return target


@contextmanager
def _device_of_run(workflow, kwargs, root):
    """Run in `root` as a run of the device its command names: device_file_of_run."""
    one = workflow.device and not (len(workflow.devices) > 1 or (workflow.devices and not workflow.device))
    with component_directory(root):
        target = _device_target(workflow, kwargs) if one else None
        try:
            if target is None:
                path = None
            else:
                found = device_file(target)
                if not found.is_file():
                    raise FileNotFoundError(f"{target}: no such device file ({found})")
                path = found.resolve()
        except FileNotFoundError as error:
            path = error
    token = _DEVICE.set(path)
    try:
        yield
    finally:
        _DEVICE.reset(token)


def device_file_of_run() -> Path | None:
    """The absolute json of the device of the run this process is in, found
    when the run began: the files that the device a record holds names are
    beside it. None outside a run, or for a run of no device or of several;
    FileNotFoundError when the run began without finding it."""
    path = _DEVICE.get()
    if isinstance(path, FileNotFoundError):
        raise FileNotFoundError(*path.args)
    return path


def active_project_root(
    workflow,
    root: str | os.PathLike,
    kwargs: Mapping | None = None,
    *,
    application: bool | None = None,
) -> Path:
    """The project root for running `workflow` in `root`: an explicit external
    RASER_PROJECT_PATH wins; otherwise project_of_experiment(workflow, root)."""
    if not (kwargs or {}).get("_inferred_project_root"):
        if os.environ.get("RASER_PROJECT_PATH"):
            return project_root().resolve()
    is_app = _is_application(workflow, kwargs) if application is None else application
    return project_of_experiment(workflow, root, application=is_app)


def execute(workflow, kwargs, register=True):
    """Run the points of an experiment that a command asks for.

    register=False runs only the point the command itself gives, with the
    settings of its options and overlay and none of the scans of the config;
    a config made now names the experiment and sets nothing. One that the
    overlay hands its files whole under "files" takes nothing of config.json
    and does not read it: it writes the one of `_first_settings` only where
    there is none, and its folder is named by all it runs with, so that runs
    with other inputs never share one. The command line has no such
    switch: a shared slice that a point of another experiment needs, such
    as its field, is made so, and the experiment of the shared slice does
    not take that point for one of its own."""
    if workflow.application and not kwargs.get("_application"):
        kwargs = {**kwargs, "_application": True}
    # An application's command names no device: it is the one its config.json
    # names, from its experiment folder, here or at the default place. Told
    # before any job or file is made, for the command and for its jobs.
    jobs_arg = kwargs.get("jobs")
    if jobs_arg is not None and (isinstance(jobs_arg, bool) or not isinstance(jobs_arg, int) or jobs_arg < 1):
        raise ValueError(f"--jobs must be a positive integer, got {jobs_arg!r}")
    if workflow.device and _is_application(workflow, kwargs) and kwargs.get("det_name") is None:
        here = Path.cwd() / "config.json"
        folder = (
            Path.cwd()
            if _read(here).get("workflow") == workflow.name
            else project_of(workflow.words[0])
        )
        named = _read(Path(folder) / "config.json").get("device")
        if named is None:
            raise ValueError("config.json has no device")
        kwargs["det_name"] = named

    if kwargs.get("job_dir"):
        folder = calling_folder() / Path(kwargs["job_dir"]).expanduser()
        refuse_in_templates(folder)
        if kwargs.get("dry_run"):
            print(f"{folder}: job {kwargs.get('job_index') or 0} dry run; nothing is run")
            return None
        return _run_job(workflow, {**kwargs, "job_dir": str(folder)})  # one of the jobs started below

    # The experiment: a folder with a config.json, here or at the default place.
    # Its options are the config's "set".
    identity = {"workflow": workflow.name}
    if workflow.device:
        identity["device"] = kwargs["det_name"]
    root = Path(workflow.folder(kwargs)) if workflow.folder else Path.cwd()
    # A run handed its files whole takes nothing of the config.json of its
    # folder, not even to find the folder: it does not read it.
    handed = not register and bool((kwargs.get("overlay") or {}).get("files"))
    config = {} if handed else _read(root / "config.json")
    if not handed and not workflow.folder and any(config.get(key) != value for key, value in identity.items()):
        # An application is one experiment folder, ./<application>; any
        # other experiment is <project>/<command words>.
        root = (
            project_of(workflow.words[0])
            if _is_application(workflow, kwargs)
            else Path(project_path(*workflow.words))
        )
    # One command at a time reads and writes the config of an experiment: it
    # is read again under the lock, and the lock is let go once the command
    # holds the folders it writes and has written the config.
    refuse_in_templates(root)
    lock = None if kwargs["dry_run"] else _lock(root.parent / f".{root.name}.config.lock", f"the config of {root}")
    held = [lock]

    def release() -> None:
        if held[0] is not None:
            held[0].close()
            held[0] = None

    project_context = project_root_context(active_project_root(workflow, root, kwargs))
    try:
        with project_context, component_directory(root), _device_of_run(workflow, kwargs, root):
            config = {} if handed else read_config(workflow, root)
            return _execute(workflow, kwargs, register, root, config, identity, release)
    finally:
        release()


def _execute(workflow, kwargs, register, root, config, identity, release):
    """execute, from the config of the experiment in `root` on; `release`
    lets go of the lock of the config."""
    # The settings a command gives an experiment whose config.json is not
    # there: the config it writes below, once its folders are held.
    first = kwargs.get("_first_settings")
    made = False
    path = root / "config.json"
    if first is not None and not config and not path.exists() and not path.is_symlink():
        config, made = {**identity, "set": dict(first), "scan": {}}, True
    if not config and register:
        raise _no_config(root)
    # The settings and scans another command hands to a run it makes for
    # itself (register=False), as values; a command gives no overlay. Such a
    # run takes no scan from config.json, and one handed its files whole
    # nothing of it: the overlay and the options give all its settings.
    overlay = {} if register else (kwargs.get("overlay") or {})
    own = config if register else {"set": {}, **config, "scan": {}}
    given = {key: kwargs[key] for key in workflow.keys if kwargs.get(key) is not None}
    fixed_here = dict(overlay.get("set", {}))
    scanned_here = set(overlay.get("scan", {}))
    # Only a list is looked up in the files: any other value is told below as before.
    listed = {key for key, value in fixed_here.items() if isinstance(value, list)}
    held_here = _held_lists(workflow, kwargs, {**own.get("set", {}), **given}, listed)
    for key, value in fixed_here.items():
        if workflow.sections and key.split(".")[0] not in workflow.scanned:
            continue  # a setting of the analysis names no folder: any value
        if isinstance(value, list) and key in held_here:
            raise _held_list(key)
        if workflow.sections and isinstance(value, list):
            raise ValueError(f"{key}: a list of values is a scan; pass it in overlay['scan'], not overlay['set']")
    if workflow.sections:
        # what the overlay gives is a setting or a key under a slot; anything else is told now
        for key in sorted(scanned_here | set(fixed_here)):
            if key not in workflow.keys:
                in_file(workflow, key)
    if workflow.sections:
        for key in sorted(scanned_here):
            if key.split(".")[0] not in workflow.scanned:
                raise ValueError(
                    f"{key} is not scanned: a setting of {key.split('.')[0]} says how the events that were measured "
                    f"are analysed, not what is measured. Pass a single value in overlay['set'] instead of scanning it: "
                    f"the events are used as they are. Scanned are the settings of {', '.join(workflow.scanned)}"
                )
    if both := sorted(scanned_here & set(fixed_here)):
        raise ValueError(f"{', '.join(both)}: given in both overlay['set'] and overlay['scan']; give it in one of them")
    given = {**given, **fixed_here}
    # The stages of this run, chosen from the settings before any point is
    # made: all of them, or only those the settings name.
    base_workflow = WORKFLOWS.get(workflow.name, workflow)
    workflow = of_run(workflow, {**own.get("set", {}), **given})
    scan, points, asked = _points(
        workflow, kwargs, own, given, overlay_scan=None if register else overlay.get("scan", {})
    )
    if overlay.get("files"):
        # A run for a point of another experiment: its folder is named by all
        # its job reads, so that two runs with other inputs, asked by one
        # command or by two, never write one run.json.
        command = workflow.command(kwargs) if workflow.command else []
        renamed = {
            name: "shared_" + nodes.node_of({"options": points[name][0], "files": points[name][1], "command": command})
            for name in points
        }
        points = {
            renamed[name]: (options, files, given_here, [renamed[held] for held in held_in], values)
            for name, (options, files, given_here, held_in, values) in points.items()
        }
        asked = [renamed[name] for name in asked]

    if _seedless_analysis_eligible(workflow, kwargs, register):
        if _analyse_existing(workflow, base_workflow, kwargs, root, config, scan, points, asked, release):
            return None

    # The seed folder of this command in every point, and the jobs left in it.
    # Without seeds the point folder itself holds the run, and its one job.
    if not workflow.seeds:
        label, seed = "", None
    elif kwargs.get("seed_folder"):
        label, seed = kwargs["seed_folder"], _seed_of(root, kwargs["seed_folder"])
    elif kwargs["seed"] is None:
        label, seed = _new_label(root), secrets.randbits(31)
        if not kwargs["dry_run"]:
            # The seed is what makes the run repeatable: a label that only says
            # when it started does not give it back.
            print(f"{root}: no --seed, the master seed of this run is {seed}; pass --seed {seed} to repeat it", flush=True)
    else:
        seed = validate_seed(kwargs["seed"])
        label = f"seed_{seed}"
    # A command a job on the cluster started again goes on in the generation
    # of the views its run made, while that is the run of its label.
    resumed = kwargs.get("generation") if workflow.slices and register else None
    if resumed and not generation_active(root, resumed):
        print(f"{root}: {resumed} is no longer the run of {label}: a newer command took it over; nothing to go on with")
        return None
    # A seed folder that was run with another record is run again from the start,
    # and so is any when the code has uncommitted changes; the old one is kept.
    commit = _commit()
    todo = []
    plan_meta = []
    # The slices this command runs: all, or one and those it reads.
    runs = set(range(len(workflow.slices)))
    if kwargs.get("until"):
        # A stage whose slices are one per position, current.<position>: all of them.
        named = [piece.name for piece in workflow.slices]
        until = [k for k, name in enumerate(named) if kwargs["until"] in (name, name.split(".")[0])]
        if kwargs["until"] == "analysis" and workflow.analysis:
            until = list(range(len(named)))  # the last stage: every slice before it
        if not until:
            raise ValueError(f"no slice {kwargs['until']} in {named}")
        runs = set(until).union(*(slices.upstream(workflow.slices, k) for k in until))
    # A slice is held by the run of the point that differs from this one only
    # in what the slice reads: the points that hold slices of others come first.
    # A point that holds none of its slices, as one whose two roots are held by
    # two others, comes after them.
    def depth(name) -> int:
        holders = set(points[name][3]) - {name}
        return 1 + max(map(depth, holders)) if holders else 0

    wanted_by_holder: dict[str, set[int]] = {}
    for other in asked:
        for k, holder in enumerate(points[other][3]):
            if k in runs:
                wanted_by_holder.setdefault(holder, set()).add(k)

    order = sorted(points, key=lambda name: (depth(name), points[name][3].index(name) if name in points[name][3] else 0))
    stamp_cache: dict[tuple[str, str], object] = {}
    plan_stack = ExitStack()
    try:
        entered_caches: set[int] = set()
        for piece in workflow.slices:
            if piece.shared is not None and piece.shared.cache is not None and id(piece.shared.cache) not in entered_caches:
                entered_caches.add(id(piece.shared.cache))
                plan_stack.enter_context(piece.shared.cache())
        for name in order:
            options, files, given_here, held_in, values = points[name]
            folder = run_folder(root, name, label)
            # The slices to run in this folder: those that an asked point has here.
            held_k = wanted_by_holder.get(name, set())
            wanted = [piece for k, piece in enumerate(workflow.slices) if k in held_k]
            if not workflow.seeds:
                record = {"point": name}
            elif workflow.slices:
                record = {"seed": seed, "point": name}
            else:
                record = {"seed": seed, "point": name, "axes": {key: options[key] for key in values}}
            # Whether the chain goes on to its last stage when the jobs are done.
            analysed = bool(workflow.analysis) and kwargs.get("until") in (None, "analysis")
            if workflow.analysis:
                record["analysis"] = analysed
            if workflow.slices:
                # Its view: the scanned options with their values, every one of
                # them; DEFAULT for an experiment that scans nothing. A point that
                # only holds slices of the points asked has none.
                titles = config.get("names", {})
                view = nodes.check_name(
                    "_".join(
                        f"{_label(key, titles, workflow)}_{_text(options.get(key, given_here.get(key)))}" for key in scan
                    )
                    or DEFAULT
                )
                record["view"] = view if name in asked else None
            record.update(commit=commit, options=options, files=files)
            if workflow.settings:
                record["settings"] = workflow.settings(kwargs)
            left_out = set(scan) - set(values)  # scanned, and not in this point
            for k, piece in enumerate(workflow.slices):
                slice_read = _read_by(workflow, kwargs, given_here, k, left_out)
                if piece.version > 0:
                    slice_read["version"] = piece.version
                if piece.extra_inputs:
                    slice_read.update(piece.extra_inputs(slice_read["files"], record.get("seed"), None))
                if workflow.seeds:
                    slice_read["axes"] = {
                        key: options[key]
                        for key in values
                        if slices.reads(workflow.slices, key, k, _idle(workflow), options)
                    }
                record.setdefault("slices", {})[piece.name] = slice_read
                record.setdefault("held_in", {})[piece.name] = held_in[k]
            _stamp(workflow, record, options, files, stamp_cache=stamp_cache)
            record = json.loads(json.dumps(record))
            old = _read(folder / "run.json")
            why = _outdated(workflow, old, record) if old else None
            if workflow.slices and old and old.get("commit") != commit:
                print(f"note: {folder} was run by {old.get('commit')}, the code is {commit} now; what it wrote is used")
            # With slices: when some slice of the folder, a shared one aside, reads
            # what it read in the old run and nothing else of the record changed,
            # the old run is not out of date; the slices in `again`, those that read
            # something else, are run again in it.
            everything = set(range(len(workflow.slices)))
            again = slices.to_run_again(workflow.slices, old, record) if old else everything
            own = {k for k, piece in enumerate(workflow.slices) if not piece.shared}
            rest = {key: value for key, value in record.items() if key not in SLICED}
            if workflow.slices and not own <= again and _outdated(workflow, {key: old.get(key) for key in rest}, rest) is None:
                why = None
            stale = why is not None
            left = [
                i
                for i in range(kwargs.get("jobs") or 1)
                if stale or not workflow.seeds or not _done(folder, i).exists()
            ]
            stale_marks: dict[str, set[int]] = {}
            if workflow.slices:
                to_run = slices.left(
                    workflow.slices, folder, range(kwargs.get("jobs") or 1), everything if stale else again
                )
                if not stale:
                    stale_marks = _stale_done(workflow, record, folder, range(kwargs.get("jobs") or 1))
                    for piece_name, indices in stale_marks.items():
                        to_run[piece_name] = sorted(set(to_run[piece_name]) | indices)
                left = sorted(set().union(*(to_run[piece.name] for piece in wanted)))
            aside = "kept aside" if workflow.seeds else "replaced"
            print(f"{folder}: jobs {left}" + (f", the old run is {aside}: {why}" if stale else ""))
            width = max([12, *(len(piece.name) + 1 for piece in wanted)])  # a long name keeps a space after it
            for piece in wanted:
                print(f"  {piece.name:<{width}}" + (f"jobs {to_run[piece.name]}" if to_run[piece.name] else "reused"))
            again = again if old and not stale else set()  # nothing to run again in place
            # What the jobs wrote into run.json themselves stays while the run is not out of date.
            # `waiting` is managed exclusively under `_waiting_lock` in `_write_record` / `_start_again`.
            if not stale:
                record = {**{key: old[key] for key in old if key not in record and key != "waiting"}, **record}
            # The slices that those run here read and that do not run here, each
            # with the seed folder that holds it.
            here = {workflow.slices.index(piece) for piece in wanted}
            read = set().union(*(slices.upstream(workflow.slices, k) for k in here)) - here
            before = [(workflow.slices[k].name, run_folder(root, held_in[k], label)) for k in sorted(read)]
            names = ",".join(piece.name for piece in wanted)
            # The shared slices this point reads: those a slice it runs is or reads.
            shared = [
                piece
                for k, piece in enumerate(workflow.slices)
                if piece.shared
                and any(
                    to_run[later.name]
                    for later in wanted
                    if (j := workflow.slices.index(later)) == k or k in slices.upstream(workflow.slices, j)
                )
            ]
            run_again = [piece for k, piece in enumerate(workflow.slices) if k in again]
            todo.append((folder, left, stale, record, run_again, before, names, (shared, options, files)))
            plan_meta.append((old, wanted))
    finally:
        plan_stack.close()
    if kwargs["dry_run"]:
        # -t shows the jobs a cluster submission would start; --dry-run alone plans only.
        if kwargs["batch"] and kwargs.get("test"):
            for folder, left, _, _, _, _, names, _ in todo:
                if left:  # a point with nothing left to run has no job to show
                    _preview(workflow, {**kwargs, "job_slices": names}, folder, left)
        return None
    if commit.endswith("+dirty"):
        print("warning: the code has uncommitted changes; run.json records this")
    views = bool(workflow.slices and register)  # the points of the experiment, in a generation of views
    if views:
        _check_layout(root, workflow)

    # No other command writes these folders while this one does; one that
    # holds one of them stops this command before the config is written.
    held = []
    try:
        for folder, *_ in todo:
            held.append(_lock(_folder_lock(folder), folder))
    except BaseException:
        _close(held)
        raise
    # The generation of the views of this run: made anew, or the one a
    # command started again goes on in, if no newer one took over its label.
    generation = None
    try:
        if views:
            with views_lock(root):
                if not resumed or generation_active(root, resumed):
                    generation = resumed or _new_generation(root, label or "run")
        if views and generation is None:
            _close(held)
            print(f"{root}: {resumed} is no longer the run of {label}: a newer command took it over; nothing to go on with")
            return None
        if made:
            _write_config(workflow, root, config)
        elif not register and not config and not overlay.get("files"):
            _write_config(workflow, root, {**identity, "set": {}, "scan": {}})
    except BaseException:
        _close(held)
        raise
    release()
    # Only a run of the whole chain shows its points in the published view.
    whole = kwargs.get("until") in (None, "analysis")
    try:
        # On the cluster, a shared slice made for this command starts it again
        # in its seed folder when it is done.
        waiting = {
            "command": _without_seed_folder(kwargs.get("_argv") or []),
            "cwd": os.getcwd(),
            "seed_folder": label or None,
            "generation": generation,
            "project": os.environ.get("RASER_PROJECT_PATH"),
            "call_path": str(calling_folder().absolute()),
            "component_path": os.environ.get("RASER_COMPONENT_PATH"),
            "scheduler_env": scheduler.scheduler_env_snapshot(),
        }
        elsewhere, refused = _make_shared(
            workflow, {**kwargs, "_waiting": waiting} if kwargs["batch"] else kwargs, [need for *_, need in todo], root
        )
        snapshots = _shared_snapshot(workflow, todo)
        for idx, (folder, left, stale, record, run_again, before, names, (shared, options, files)) in enumerate(todo):
            before_slices = json.dumps(record.get("slices"), sort_keys=True)
            _stamp(workflow, record, options, files, snapshot=snapshots.get(id(record)))  # of what was made just now
            if json.dumps(record.get("slices"), sort_keys=True) != before_slices:
                old_rec, wanted_pieces = plan_meta[idx]
                if workflow.slices and old_rec and not stale:
                    again = slices.to_run_again(workflow.slices, old_rec, record)
                    to_run = slices.left(workflow.slices, folder, range(kwargs.get("jobs") or 1), again)
                    for piece_name, indices in _stale_done(
                        workflow, record, folder, range(kwargs.get("jobs") or 1)
                    ).items():
                        to_run[piece_name] = sorted(set(to_run[piece_name]) | indices)
                    left = sorted(set().union(*(to_run[piece.name] for piece in wanted_pieces)))
                    shared = [
                        piece
                        for k, piece in enumerate(workflow.slices)
                        if piece.shared
                        and any(
                            to_run[later.name]
                            for later in wanted_pieces
                            if (j := workflow.slices.index(later)) == k or k in slices.upstream(workflow.slices, j)
                        )
                    ]
                    run_again = [piece for k, piece in enumerate(workflow.slices) if k in again]
                    todo[idx] = (folder, left, stale, record, run_again, before, names, (shared, options, files))
            if generation:
                record.update(generation=generation, publish=whole)
                record.pop("run_id", None)
            else:
                record.pop("generation", None)
                record.pop("publish", None)
        # The table is of the points of the experiment: a command that runs
        # points of its own beside them (register=False) has no views.
        if generation:
            _write_points(workflow, kwargs, root, scan, asked, todo, generation, table=not resumed, snapshots=snapshots)
        unknown_status: list[bool] = []
        failed = _run_points(
            workflow,
            kwargs,
            todo,
            label,
            elsewhere,
            refused,
            root=root,
            held=held,
            snapshots=snapshots,
            unknown_status=unknown_status,
        )
    finally:
        _close(held)
    if failed:
        summary = "\n".join([f"{len(failed)} of {len(todo)} points failed:", *failed])
        if unknown_status:
            print(summary, file=sys.stderr)
            raise SystemExit(scheduler.SUBMISSION_STATUS_UNKNOWN_EXIT)
        raise SystemExit(summary)
    if generation and _active_generation(root, generation):
        if whole:
            if workflow.analysis:
                workflow.analysis(root, generation)
            else:
                publish_latest(root, generation, analysed=False, pieces=workflow.slices)
        else:
            show(root, generation, _table_links(root, generation))
    return None


def _seedless_analysis_eligible(workflow, kwargs, register: bool) -> bool:
    """Whether `raser analysis` may run stage 8 directly on finished upstream jobs
    without drawing a new master seed."""
    return (
        register
        and workflow.seeds
        and workflow.analysis is not None
        and any(not piece.shared for piece in workflow.slices)
        and kwargs.get("until") == "analysis"
        and all(
            kwargs.get(key) is None
            for key in ("jobs", "seed", "seed_folder", "generation", "run_id")
        )
        and not any(kwargs.get(key) for key in ("batch", "test", "_explicit_mem"))
    )


def _point_measures(workflow, record) -> dict[str, str]:
    """`measured_thing` of every non-shared slice of `record`, independent of seed."""
    found: dict[str, str] = {}
    for piece in workflow.slices:
        if piece.shared:
            continue
        reads = record["slices"][piece.name]
        inputs: dict = {
            "slice": piece.name,
            "settings": reads["options"],
            "components": reads["files"],
            "upstream": dict(reads.get("shared", {})),
        }
        if "settings" in record:
            inputs["command_line"] = record["settings"]
        if piece.version > 0:
            inputs["version"] = piece.version
        if piece.extra_inputs:
            inputs.update(piece.extra_inputs(reads["files"], None, None))
        found[piece.name] = measured_thing(workflow, inputs)
    return found


def _row_matches_point(row, expected_measure: dict[str, str], expected_shared: dict[str, str | None]) -> bool:
    return row.get("measures") == expected_measure and all(
        row.get("nodes", {}).get(piece_name) == node_id
        for piece_name, node_id in expected_shared.items()
    )


def _table_matches_plan(
    table,
    expected_order,
    expected_values,
    expected_measures,
    expected_shared,
) -> bool:
    return set(table) == set(expected_order) and all(
        _row_matches_point(table[view], expected_measures[view], expected_shared[view])
        and nodes.fingerprint(table[view].get("values")) == nodes.fingerprint(expected_values[view])
        for view in expected_order
    )


def _active_matching_generation(
    root: Path,
    expected_order: list[str],
    expected_values: dict[str, dict],
    expected_measures: dict[str, dict[str, str]],
    expected_shared: dict[str, dict[str, str | None]],
) -> tuple[str | None, dict | None, list[str], str | None]:
    """Inspect active generations against `config.json`.

    Returns `(source_gen, source_table, incomplete, starting_tag)`:
    - `starting_tag` is set when an active generation at or after the newest
      complete match has not written `points.json` yet;
    - `incomplete` lists requested views whose matching row in any active
      generation at or after the newest complete match (including a broader
      scan or a timestamp-tied run) still has unfinished upstream jobs;
    - `source_gen` and `source_table` give the newest complete active
      generation matching the full requested table and its already-read table.
    """
    views = root / VIEWS
    if not views.is_dir():
        return None, None, [], None
    seen: dict[str, tuple[int, str]] = {}
    for pointer in views.iterdir():
        if not (pointer.name.startswith(".") and pointer.name.count(".") == 1):
            continue
        try:
            if not pointer.is_symlink():
                continue
            target = os.readlink(pointer)
            mtime = pointer.lstat().st_mtime_ns
            if not generation_active(root, target):
                continue
        except FileNotFoundError:
            continue
        parts = target.split(".", 2)
        stamp = parts[2][:15] if len(parts) > 2 else ""
        time_key = (mtime, stamp)
        if target not in seen or time_key > seen[target]:
            seen[target] = time_key

    entries: list[tuple[tuple[int, str], str, dict, set[str]]] = []
    best_gen: str | None = None
    best_table: dict | None = None
    best_time: tuple[int, str] | None = None

    for generation in sorted(seen, key=lambda name: (seen[name], name), reverse=True):
        time_key = seen[generation]
        table = _table(root, generation)
        done = set(complete_points(root, generation)) if table else set()
        entries.append((time_key, generation, table, done))
        if not table:
            continue
        full_match = _table_matches_plan(
            table, expected_order, expected_values, expected_measures, expected_shared
        )
        if full_match and len(done) == len(expected_order) and best_gen is None:
            best_gen = generation
            best_table = table
            best_time = time_key

    incomplete: list[str] = []
    for time_key, generation, table, done in entries:
        if best_time is not None and time_key < best_time:
            continue
        if not table:
            return None, None, [], _tag_of(generation)
        for view in expected_order:
            if view in incomplete:
                continue
            for old_view, row in table.items():
                if (
                    _row_matches_point(row, expected_measures[view], expected_shared[view])
                    and old_view not in done
                ):
                    incomplete.append(view)
                    break

    if incomplete:
        return None, None, incomplete, None
    return best_gen, best_table, [], None


def _has_existing_work(root: Path, workflow: Workflow) -> bool:
    """Whether `root` already holds prior run records, active views, or stage/analysis nodes."""
    runs = root / RUNS
    if any(
        any(runs.glob(pattern))
        for pattern in ("*/run.json", "*/*/run.json", "*/run.*.json", "*/*/run.*.json")
    ):
        return True
    views = root / VIEWS
    if (views / CURRENT).is_symlink():
        return True
    if views.is_dir():
        for pointer in views.iterdir():
            if not (pointer.name.startswith(".") and pointer.name.count(".") == 1):
                continue
            try:
                if pointer.is_symlink() and generation_active(root, os.readlink(pointer)):
                    return True
            except FileNotFoundError:
                continue
    stages = {stage_of(piece.name) for piece in workflow.slices if not piece.shared} | {"analysis"}
    return any(
        True
        for stage in stages
        for _ in (root / "nodes" / stage).glob("*/node.json")
    )


def _create_analysis_generation(
    root: Path,
    links: list,
    rows: dict,
    files_by_view: dict[str, dict],
    expected_order: list[str],
    expected_measures: dict[str, dict[str, str]],
    expected_shared: dict[str, dict[str, str | None]],
) -> str:
    """Atomically populate a new `.analysis.<time>_<rand>` generation with its
    table and frozen component snapshot before switching `.views/.analysis` and
    fencing all earlier overlapping generations under `views_lock`."""
    table_file = _table_node(root, rows) / "points.json"
    points = Path(root) / VIEWS
    with views_lock(root):
        points.mkdir(parents=True, exist_ok=True)
        base = f".analysis.{time.strftime('%Y%m%d_%H%M%S')}_{secrets.token_hex(3)}"
        name, number = base, 1
        while True:
            try:
                os.mkdir(points / name)
                break
            except FileExistsError:
                number += 1
                name = f"{base}_{number}"
        place = points / name
        swapped = False
        try:
            _write(place / "files.json", files_by_view)
            for parts, target in [*links, (("points.json",), table_file)]:
                nodes.link(place.joinpath(*parts), target)
            _swap(points / ".analysis", name)
            swapped = True
            for pointer in points.iterdir():
                if not (pointer.name.startswith(".") and pointer.name.count(".") == 1):
                    continue
                if pointer.name == ".analysis":
                    continue
                try:
                    if not pointer.is_symlink():
                        continue
                    old_gen = os.readlink(pointer)
                    if old_gen == name or not generation_active(root, old_gen):
                        continue
                    old_table = _table(root, old_gen)
                except FileNotFoundError:
                    continue
                if old_table and any(
                    _row_matches_point(row, expected_measures[view], expected_shared[view])
                    for view in expected_order
                    for row in old_table.values()
                ):
                    try:
                        pointer.unlink()
                    except FileNotFoundError:
                        pass
        except BaseException:
            if not swapped:
                shutil.rmtree(place, ignore_errors=True)
            raise
    return name


def _analyse_existing(workflow, base_workflow, kwargs, root, config, scan, points, asked, release) -> bool:
    """Run stage 8 directly on finished upstream jobs when `raser analysis` is
    invoked without seed/job/batch flags; return False only for a fresh experiment."""
    titles = config.get("names", {})
    expected_order: list[str] = []
    expected_values: dict[str, dict] = {}
    expected_measures: dict[str, dict[str, str]] = {}
    expected_shared: dict[str, dict[str, str | None]] = {}
    point_snaps: dict[str, dict[str, tuple[Path | None, object]]] = {}
    point_meta: dict[str, tuple[dict, dict]] = {}
    seen_cache: dict[tuple[str, str], tuple[Path | None, object]] = {}
    shared_pieces = [piece for piece in workflow.slices if piece.shared is not None]
    shared_by_name = {piece.name: piece for piece in shared_pieces}
    with ExitStack() as stack:
        entered: set[int] = set()
        for piece in shared_pieces:
            if piece.shared is not None and piece.shared.cache is not None and id(piece.shared.cache) not in entered:
                entered.add(id(piece.shared.cache))
                stack.enter_context(piece.shared.cache())
        for name in asked:
            options, files, given_here, _, values = points[name]
            view = nodes.check_name(
                "_".join(
                    f"{_label(key, titles, workflow)}_{_text(options.get(key, given_here.get(key)))}"
                    for key in scan
                )
                or DEFAULT
            )
            record: dict = {"options": options, "files": files, "slices": {}}
            if workflow.settings:
                record["settings"] = workflow.settings(kwargs)
            left_out = set(scan) - set(values)
            for k, piece in enumerate(workflow.slices):
                slice_read = _read_by(workflow, kwargs, given_here, k, left_out)
                if piece.version > 0:
                    slice_read["version"] = piece.version
                if piece.extra_inputs:
                    slice_read.update(piece.extra_inputs(slice_read["files"], None, None))
                record["slices"][piece.name] = slice_read
            snap: dict[str, tuple[Path | None, object]] = {}
            for piece in shared_pieces:
                assert piece.shared is not None
                seen = flat(workflow, options, stage_of(piece.name))
                cache_key = (piece.name, json.dumps([seen, files], sort_keys=True, default=str))
                if cache_key not in seen_cache:
                    place, stamped = piece.shared.snapshot(seen, files)
                    seen_cache[cache_key] = (None if place is None else Path(place), stamped)
                snap[piece.name] = seen_cache[cache_key]
            _stamp(workflow, record, options, files, snapshot=snap)
            record = json.loads(json.dumps(record))
            expected_order.append(view)
            expected_values[view] = {key: record["options"].get(key) for key in scan}
            expected_measures[view] = _point_measures(workflow, record)
            expected_shared[view] = {
                piece.name: (None if (sp := snap[piece.name][0]) is None else sp.name)
                for piece in shared_pieces
            }
            point_snaps[view] = snap
            point_meta[view] = (record["options"], record["files"])

    source_gen, source_table, incomplete, starting = _active_matching_generation(
        root, expected_order, expected_values, expected_measures, expected_shared
    )
    if starting is not None:
        raise SystemExit(
            f"{root}: upstream run {starting!r} is still starting (points.json not written yet); "
            "wait for it to finish or re-run with --seed (and -s) to complete missing upstream stages"
        )
    if incomplete:
        raise SystemExit(
            f"{root}: upstream jobs are not all done for {', '.join(incomplete)}; "
            "wait for them to finish or re-run with --seed (and -s) to complete missing upstream stages"
        )
    files_by_view = {view: point_meta[view][1] for view in expected_order}
    if source_gen is not None and source_table is not None:
        if kwargs["dry_run"]:
            for point_name, _, jobs_found, others in _jobs_for_table(
                root, workflow, base_workflow, config.get("set", {}), source_table
            ):
                for line in set_apart(others):
                    print(f"{root}: {point_name}: {line}")
                count = len(jobs_found)
                print(
                    f"{root}: {point_name}: analysis of {count} finished "
                    f"{'job' if count == 1 else 'jobs'} (upstream reused, no new seed)"
                )
            return True
        _check_layout(root, workflow)
        rows: dict = {}
        links: list = []
        for view in expected_order:
            source_row = source_table[view]
            nodes_of = {
                piece: listed
                for piece, listed in source_row["nodes"].items()
                if piece != "analysis"
            }
            for piece, listed in nodes_of.items():
                if isinstance(listed, list):
                    for index, node in enumerate(listed):
                        place = nodes.node_dir(root, stage_of(piece), node)
                        if (place / "node.json").is_file():
                            links.append((_job_parts(view, piece, index, len(listed)), place))
                elif piece in shared_by_name:
                    place = point_snaps[view][piece][0]
                    if place is not None:
                        options, files = point_meta[view]
                        shared_piece = shared_by_name[piece]
                        assert shared_piece.shared is not None
                        shared_piece.shared.view_at(
                            flat(workflow, options, stage_of(piece)), files, place
                        )
                        links.append(((*_point_parts(view), piece), Path(place)))
            rows[view] = {
                "values": source_row["values"],
                "nodes": nodes_of,
                "measures": source_row["measures"],
            }
        new_gen = _create_analysis_generation(
            root, links, rows, files_by_view, expected_order, expected_measures, expected_shared
        )
        release()
        workflow.analysis(root, new_gen)
        return True

    missing_shared = {
        view
        for view in expected_order
        if any(point_snaps[view].get(piece.name, (None, None))[0] is None for piece in shared_pieces)
    }
    present_table = {
        view: {"values": expected_values[view], "measures": expected_measures[view]}
        for view in expected_order
        if view not in missing_shared
    }
    planned = (
        _jobs_for_table(root, workflow, base_workflow, config.get("set", {}), present_table)
        if present_table
        else []
    )
    by_view = {view: (jobs_found, others) for view, _, jobs_found, others in planned}
    missing = [
        view
        for view in expected_order
        if view in missing_shared or not by_view.get(view, ([], []))[0]
    ]
    if missing:
        if _has_existing_work(root, workflow):
            raise SystemExit(
                f"{root}: no finished upstream jobs matching config.json for {', '.join(missing)}; "
                "pass --seed (and -s) or run the experiment command to compute missing upstream stages"
            )
        return False
    if kwargs["dry_run"]:
        for view in expected_order:
            jobs_found, others = by_view[view]
            for line in set_apart(others):
                print(f"{root}: {view}: {line}")
            count = len(jobs_found)
            print(
                f"{root}: {view}: analysis of {count} finished "
                f"{'job' if count == 1 else 'jobs'} (upstream reused, no new seed)"
            )
        return True
    _check_layout(root, workflow)
    rows = {}
    links = []
    own = [piece for piece in workflow.slices if not piece.shared]
    for view in expected_order:
        jobs_found, _ = by_view[view]
        nodes_of = {}
        for piece in own:
            listed = [chain.get(piece.name, "none") for _, chain in jobs_found]
            nodes_of[piece.name] = listed
            for index, node in enumerate(listed):
                place = nodes.node_dir(root, stage_of(piece.name), node)
                if (place / "node.json").is_file():
                    links.append((_job_parts(view, piece.name, index, len(listed)), place))
        options, files = point_meta[view]
        for piece in shared_pieces:
            assert piece.shared is not None
            place = point_snaps[view][piece.name][0]
            assert place is not None
            piece.shared.view_at(flat(workflow, options, stage_of(piece.name)), files, place)
            links.append(((*_point_parts(view), piece.name), Path(place)))
            nodes_of[piece.name] = Path(place).name
        rows[view] = {
            "values": expected_values[view],
            "nodes": nodes_of,
            "measures": expected_measures[view],
        }
    new_gen = _create_analysis_generation(
        root, links, rows, files_by_view, expected_order, expected_measures, expected_shared
    )
    release()
    workflow.analysis(root, new_gen)
    return True


def _table(root, generation=None) -> dict:
    """points.json of the generation `generation` of the experiment in
    `root`, or that of the published view."""
    root = Path(root)
    return _read(
        root / VIEWS / generation / "points.json"
        if generation
        else root / "points.json"
    )


def _generation_files_by_view(root: Path, generation: str | None) -> dict[str, dict]:
    """Map view name to frozen component snapshot (`record["files"]`) recorded
    by `generation`, reading `.views/<generation>/files.json` or scanning `runs/`."""
    if not generation:
        return {}
    saved = _read(root / VIEWS / generation / "files.json")
    if isinstance(saved, dict) and saved:
        return {
            view: files
            for view, files in saved.items()
            if isinstance(view, str) and isinstance(files, dict)
        }
    by_view: dict[str, dict] = {}
    for depth in ("*/run.json", "*/*/run.json"):
        for path in sorted((root / RUNS).glob(depth)):
            record = _read(path)
            if record.get("generation") != generation:
                continue
            view = record.get("view")
            files = record.get("files")
            if isinstance(view, str) and isinstance(files, dict) and view not in by_view:
                by_view[view] = files
    return by_view


def _generation_files(root: Path, generation: str | None) -> dict | None:
    """First frozen component snapshot (`record["files"]`) recorded by `generation`."""
    if not generation:
        return None
    saved = _read(root / VIEWS / generation / "files.json")
    if isinstance(saved, dict):
        for files in saved.values():
            if isinstance(files, dict):
                return files
    for depth in ("*/run.json", "*/*/run.json"):
        for path in sorted((root / RUNS).glob(depth)):
            record = _read(path)
            if record.get("generation") != generation:
                continue
            files = record.get("files")
            if isinstance(files, dict):
                return files
    return None


def complete_points(root, generation=None, pieces=None) -> list[str]:
    """The points of points.json of `generation` (_table) whose jobs are all
    finished (_finished), by the nodes the table lists for them. `pieces`,
    the slices of the experiment, or those the workflow its config.json
    names takes for the settings of each point (of_run)."""
    root = Path(root)
    table = _table(root, generation)
    if not table:
        return []  # no command ran yet
    base = WORKFLOWS[_read(root / "config.json")["workflow"]] if pieces is None else None
    settings = read_config(base, root).get("set", {}) if base else {}
    reslices = base is not None and base.reslice is not None
    files_by_view = _generation_files_by_view(root, generation) if reslices else {}
    done = []
    for name, row in table.items():
        if base is None:
            mine = pieces
        elif reslices:
            with (
                project_root_context(active_project_root(base, root)),
                component_directory(root),
            ):
                mine = of_run(
                    base,
                    {**settings, **row["values"]},
                    files_by_view.get(name),
                ).slices
        else:
            mine = base.slices
        # a list over the jobs for the slices run job by job; one node, as of a field, is no job
        by_job = {piece: listed for piece, listed in row["nodes"].items() if isinstance(listed, list)}
        # a point of shared slices only, as of an app of a field, has no job: it is whole once they are;
        # a shared slice the table does not list was not made when the table was written
        ready = all(piece.name in row["nodes"] for piece in mine if piece.shared is not None)
        whole = ready and (bool(by_job) or _finished(mine, {}))
        for index in range(max(map(len, by_job.values()), default=0)):
            places = {piece: nodes.node_dir(root, stage_of(piece), listed[index]) for piece, listed in by_job.items()}
            states = {
                piece: nodes.read(place)["state"] for piece, place in places.items() if (place / "node.json").is_file()
            }
            whole = whole and _finished(mine, states)
        if whole:
            done.append(name)
    return done


def _finished(pieces, states) -> bool:
    """Whether a job is finished, `states` giving the state of the node of
    each of its slices that has one: every slice the experiment holds itself
    has its node, or one of the slices it reads ended the job. A slice that
    ended does not stand for the slices that do not read it, as those of
    another position."""
    return all(
        piece.shared
        or piece.name in states
        or any(states.get(pieces[j].name) == "ended" for j in slices.upstream(pieces, k))
        for k, piece in enumerate(pieces)
    )


def _write_points(workflow, kwargs, root, scan, asked, todo, generation, table=True, snapshots=None) -> None:
    """The views of the run in its generation: per point asked, a link to the
    node of each slice of each job that is there already, and with `table`
    points.json, the values of the scanned options and the nodes of each
    slice of each job, a link to a node of its own. A command started again
    in the generation adds the links of what was made meanwhile and, while
    the generation is not published, links the table again: a shared slice
    made meanwhile, as a field, changes the nodes of the slices that read it."""
    records = {record["point"]: record for _, _, _, record, *_ in todo}
    if snapshots is None:
        snapshots = _shared_snapshot(workflow, todo)
        for _, _, _, record, _, _, _, (_, options, files) in todo:
            _stamp(workflow, record, options, files, snapshot=snapshots.get(id(record)))
    rows: dict = {}
    links: list = []
    for name in asked:
        record = records[name]
        point_snap = snapshots.get(id(record), {})
        nodes_of: dict = {}
        for index in range(kwargs.get("jobs") or 1):
            for piece, (_, node) in job_nodes(workflow, record, index).items():
                nodes_of.setdefault(piece, []).append(node)
                place = nodes.node_dir(root, stage_of(piece), node)
                if (place / "node.json").is_file():
                    links.append(
                        (
                            _job_parts(
                                record["view"], piece, index, kwargs.get("jobs") or 1
                            ),
                            place,
                        )
                    )
        # The shared slices, a field, link the node the point takes, when it is there.
        for piece in workflow.slices:
            if piece.shared is None:
                continue
            seen = flat(workflow, record["options"], stage_of(piece.name))
            place = point_snap.get(piece.name, (None, None))[0]
            if place is not None:
                piece.shared.view_at(seen, record["files"], place)
                links.append(((*_point_parts(record["view"]), piece.name), Path(place)))
                nodes_of[piece.name] = Path(place).name
        measures = {
            piece: measured_thing(workflow, inputs) for piece, (inputs, _) in job_nodes(workflow, record, 0).items()
        }
        rows[record["view"]] = {
            "values": {key: record["options"].get(key) for key in scan},
            "nodes": nodes_of,
            "measures": measures,
        }
    table_link = (("points.json",), _table_node(root, rows) / "points.json")
    show(root, generation, [*links, table_link] if table else links, unpublished=[] if table else [table_link])


def _close(handles) -> None:
    for handle in handles:
        if handle is not None:
            handle.close()


def _write_config(workflow, root, config):
    """config.json of an experiment that has none: `config`, which the
    command made of the settings it gives, or, for a run of register=False
    that takes the settings of config.json, one that sets nothing."""
    path = root / "config.json"
    if path.exists() or path.is_symlink():
        # An empty config or a link to nothing is the user's: it is not
        # written over.
        raise _no_config(root)
    root.mkdir(parents=True, exist_ok=True)
    _write(path, written_config(workflow, config))


def _no_config(root):
    """The error of an experiment whose config.json holds no settings: not
    there, empty, or a link to nothing."""
    return FileNotFoundError(
        f"{root / 'config.json'}: no such file; the settings of an experiment are those of its config.json. "
        "Make a project with `raser new --from <example> <path>`"
    )


def _active_generation(root, generation) -> bool:
    """Whether `generation` is still the active run of its seed label under
    `views_lock`; None (runs without view generations) is always active."""
    if generation is None:
        return True
    with views_lock(root):
        return generation_active(root, generation)


def _check_active_generation(root, generation) -> bool:
    """Return True if `generation` is active, else print the takeover notice."""
    if _active_generation(root, generation):
        return True
    print(
        f"{root}: {generation} is no longer the run of {_tag_of(generation)}: "
        "a newer command took it over; nothing to go on with"
    )
    return False


def _refusal_fails(kwargs) -> bool:
    """Whether a point whose shared slice cannot be made fails the command.
    Not one that a job started again: it would be tried again. Nor one whose
    jobs the host submits: it submits none of a command that fails."""
    return not kwargs.get("generation") and not (kwargs["batch"] and os.environ.get("RASER_SUBMIT_QUEUE"))


def _run_points(
    workflow,
    kwargs,
    todo,
    label,
    elsewhere,
    refused=(),
    root=None,
    held=None,
    snapshots=None,
    unknown_status: list[bool] | None = None,
) -> list:
    """Start the jobs of every point of `todo`, in folders this command
    holds; what failed, a line each. `elsewhere` holds the keys of the shared
    slices another command is making: nothing starts this command again when
    one of them is done. `refused` says, by key, why a shared slice cannot be
    made: its points are left, the others run."""
    if snapshots is None:
        snapshots = _shared_snapshot(workflow, todo)
    failed: list = []
    submitted_folders: set[Path] = set()
    if root is None and todo:
        root = experiment_of(todo[0][0], workflow.seeds)
    waited_by_points = {
        place for _, _, _, _, _, pt_before, _, _ in todo for _, place in pt_before
    }
    locked_list = [handle is not None for handle in held] if held is not None else [True] * len(todo)
    live_cache: dict[str, scheduler.LiveJobs | None] = {}
    for (folder, left, stale, record, run_again, before, names, (shared, options, files)), folder_locked in zip(
        todo, locked_list, strict=True
    ):
        generation = record.get("generation")
        stale_marks = (
            _stale_done(workflow, record, folder, range(kwargs.get("jobs") or 1))
            if workflow.slices and not stale and (folder / "batch").is_dir()
            else {}
        )
        if (stale or run_again or stale_marks) and (running := _running_jobs(folder)):
            # A job that runs read the old settings: the folder stays as it is.
            said = (
                f"{folder}: jobs {running} run there now; the new settings did not take effect "
                "there; run the command again when they are done"
            )
            print(said)
            failed.append(f"  {said}")
            continue
        if not _check_active_generation(root, generation):
            return failed
        slices.forget(run_again, folder)
        for piece_name, indices in stale_marks.items():
            for i in indices:
                slices.mark(folder, i, piece_name).unlink(missing_ok=True)
                _done(folder, i).unlink(missing_ok=True)
        if workflow.slices and not stale and (folder / "batch").is_dir():
            # A job killed after the mark of its last slice and before its own.
            held_by = _slice_folders(workflow, record, folder)
            for i in range(kwargs.get("jobs") or 1):
                if all(slices.mark(held_by[piece.name], i, piece.name).exists() for piece in workflow.slices):
                    _done(folder, i).touch()
        point_snap = snapshots.get(id(record), {})
        unready = [
            piece
            for piece in shared
            if point_snap.get(piece.name, (None, None))[0] is None
            or _shared_stamp_diverged(piece, record, point_snap.get(piece.name, (None, None))[1])
        ]
        waiting = [
            i
            for i in left
            if unready or any(not slices.mark(place, i, piece).exists() for piece, place in before)
        ]
        if why := [refused[key] for piece in unready if (key := _shared_key(piece, options, files)) in refused]:
            if _refusal_fails(kwargs):
                failed.append(f"  {folder}: {why[0]}")
            continue
        if waiting:
            left = [i for i in left if i not in waiting]
            needed = ", ".join(
                [f"{piece.name}, shared with other experiments" for piece in unready]
                + [f"{piece} in {place}" for piece, place in before]
            )
            auto_shared = (
                kwargs["batch"]
                and not os.environ.get("RASER_SUBMIT_QUEUE")
                and all(_shared_key(piece, options, files) not in elsewhere for piece in unready)
            )
            auto_before = (
                kwargs["batch"]
                and not os.environ.get("RASER_SUBMIT_QUEUE")
                and all(place in submitted_folders for _, place in before)
            )
            if kwargs["batch"] and (unready or before) and (not unready or auto_shared) and (not before or auto_before):
                # The shared slice or upstream holder just submitted starts the command again when it is done.
                print(
                    f"{folder}: jobs {waiting} wait for {needed}; "
                    "they start again by themselves when it is done"
                )
            else:
                print(f"{folder}: jobs {waiting} wait for {needed}; run the command again when it is done")
                failed.append(f"  {folder}: jobs {waiting} wait for {needed}")
        if not _check_active_generation(root, generation):
            return failed
        if stale and workflow.seeds:
            kept = folder.with_name(f"{label}_{time.strftime('%Y_%m%d_%H%M%S')}")
            number = 1
            while kept.exists():
                number += 1
                kept = folder.with_name(f"{label}_{time.strftime('%Y_%m%d_%H%M%S')}_{number}")
            folder.rename(kept)
        elif stale:  # a point without seeds has no folder of its own to set aside
            slices.forget(workflow.slices, folder)
            for i in left:
                (folder / "batch" / f"job_{i}.log").unlink(missing_ok=True)
        # The command that waits for this job, kept over a new run of it.
        entry = kwargs.get("_waiting") if left else None
        if left or (waiting and kwargs["batch"]):  # a run whose jobs all wait goes on from its record
            (folder / "batch").mkdir(parents=True, exist_ok=True)
            # The most jobs the seed folder was asked for, for raser status;
            # it does not make a run out of date: -s 5 after -s 3 adds two.
            record["jobs"] = max(record.get("jobs", 0), kwargs.get("jobs") or 1)
            if workflow.seeds:
                record["job_seeds"] = _job_seeds(workflow, record, record["jobs"])
            if not record.get("generation"):
                old_on_disk = _read(folder / "run.json")
                reuse_id = (
                    old_on_disk.get("run_id")
                    if not stale and old_on_disk.get("run_id") and _what_a_job_reads(old_on_disk) == _what_a_job_reads(record)
                    else None
                )
                record["run_id"] = reuse_id or _new_run_id(folder)
            if kwargs["batch"] and os.environ.get("RASER_SUBMIT_QUEUE"):
                # Jobs the host submits are not recorded: a job that started the
                # command again would submit them all once more.
                record.pop("command", None)
            elif kwargs["batch"]:
                # What a job on the cluster starts again when it is done:
                # only when another point of this run waits on this folder.
                if workflow.slices and folder in waited_by_points:
                    record["command"] = _without_seed_folder(kwargs.get("_argv") or [])
                    record["cwd"] = os.getcwd()
                else:
                    record.pop("command", None)
                    record.pop("cwd", None)
                names_of = names.split(",") if workflow.slices else ["job"]
                left = _not_submitted(
                    folder,
                    left,
                    names_of,
                    generation or record.get("run_id"),
                    folder_locked,
                    live_cache=live_cache,
                    is_done=(
                        None
                        if stale
                        else (lambda idx: not _unfinished_indices(workflow, record, folder, [idx], names))
                    ),
                )
            if not stale and left:
                remaining = _unfinished_indices(workflow, record, folder, left, names)
                remaining_set = set(remaining)
                if done_now := [i for i in left if i not in remaining_set]:
                    print(f"{folder}: jobs {done_now} are done already")
                left = remaining
            if kwargs["batch"] and not os.environ.get("RASER_SUBMIT_QUEUE"):
                if not _check_active_generation(root, generation):
                    return failed
            active = (root, generation) if generation is not None else None
            if not _write_record(folder, record, entry, active=active):
                print(
                    f"{root}: {generation} is no longer the run of {_tag_of(generation)}: "
                    "a newer command took it over; nothing to go on with"
                )
                return failed
            if not left:
                continue
            if not _check_active_generation(root, generation):
                return failed
            try:
                _start(
                    workflow,
                    {**kwargs, "job_slices": names, "_generation": generation, "_run_id": record.get("run_id")},
                    folder,
                    left,
                    alone=len(todo) == 1,
                )
                if kwargs["batch"] and not os.environ.get("RASER_SUBMIT_QUEUE") and record.get("command"):
                    submitted_folders.add(folder)
            except Exception as error:
                if len(todo) == 1:
                    raise
                if unknown_status is not None and isinstance(
                    error, scheduler.SubmissionStatusUnknownError
                ):
                    unknown_status.append(True)
                # The points do not depend on each other: the rest still run.
                traceback.print_exc()
                failed.append(f"  {folder}: {error!r}")
    return failed


def _shared_snapshot(workflow, todo) -> dict[int, dict[str, tuple[Path | None, object]]]:
    """Read the readiness and stamp of each shared slice a point reads once
    per distinct input set so stamping, table writing, and job starting agree."""
    shared_pieces = [piece for piece in workflow.slices if piece.shared is not None]
    if not shared_pieces:
        return {}
    seen_cache: dict[tuple[str, str], tuple[Path | None, object]] = {}
    snapshot: dict[int, dict[str, tuple[Path | None, object]]] = {}
    with ExitStack() as snap_stack:
        entered: set[int] = set()
        for piece in shared_pieces:
            if piece.shared is not None and piece.shared.cache is not None and id(piece.shared.cache) not in entered:
                entered.add(id(piece.shared.cache))
                snap_stack.enter_context(piece.shared.cache())
        for _, _, _, record, _, _, names, (shared, _, _) in todo:
            if record.get("view") is not None:
                needed_names = {piece.name for piece in shared_pieces}
            else:
                wanted_names = {name for name in names.split(",") if name}
                needed_idx = {
                    j
                    for k, piece in enumerate(workflow.slices)
                    if piece.name in wanted_names
                    for j in slices.upstream(workflow.slices, k) | {k}
                }
                needed_names = {workflow.slices[j].name for j in needed_idx if workflow.slices[j].shared is not None}
                needed_names.update(piece.name for piece in shared)
            point_snap: dict[str, tuple[Path | None, object]] = {}
            for piece in shared_pieces:
                if piece.name not in needed_names:
                    continue
                assert piece.shared is not None
                seen = flat(workflow, record["options"], stage_of(piece.name))
                cache_key = (piece.name, json.dumps([seen, record["files"]], sort_keys=True, default=str))
                if cache_key not in seen_cache:
                    place, stamped = piece.shared.snapshot(seen, record["files"])
                    seen_cache[cache_key] = (None if place is None else Path(place), stamped)
                point_snap[piece.name] = seen_cache[cache_key]
            snapshot[id(record)] = point_snap
    return snapshot


def _shared_stamp_diverged(piece, record, stamped) -> bool:
    """Whether `record` recorded another stamp for `piece` than the snapshot."""
    reads = record.get("slices", {}).get(piece.name)
    if not isinstance(reads, dict) or "shared" not in reads:
        return False
    return reads["shared"].get(piece.name) != stamped


def _stamp(workflow, record, options, files, snapshot=None, stamp_cache=None) -> None:
    """Write into what each slice of `record` reads the stamps of the shared
    slices it reads, itself or through others: a shared slice made again
    runs it again."""
    local_cache: dict[tuple[str, str], object] = {} if stamp_cache is None else stamp_cache
    for k, piece in enumerate(workflow.slices):
        shared = [j for j in sorted(slices.upstream(workflow.slices, k) | {k}) if workflow.slices[j].shared]
        if shared:
            if snapshot is not None:
                if not any(workflow.slices[j].name in snapshot for j in shared):
                    continue
                existing = record["slices"][piece.name].get("shared", {})
                record["slices"][piece.name]["shared"] = {
                    workflow.slices[j].name: (
                        snapshot[workflow.slices[j].name][1]
                        if workflow.slices[j].name in snapshot
                        else existing.get(workflow.slices[j].name)
                    )
                    for j in shared
                }
            else:
                stamps: dict[str, object] = {}
                for j in shared:
                    shared_piece = workflow.slices[j]
                    seen = flat(workflow, options, stage_of(shared_piece.name))
                    key = (shared_piece.name, json.dumps([seen, files], sort_keys=True, default=str))
                    if key not in local_cache:
                        local_cache[key] = shared_piece.shared.stamp(seen, files)
                    stamps[shared_piece.name] = local_cache[key]
                record["slices"][piece.name]["shared"] = stamps


def _shared_key(piece, options, files) -> str:
    """The key of a shared slice: the points that read the same of it share one."""
    return json.dumps([piece.name, {key: options.get(key) for key in piece.keys}, files.get("device")])


def _make_shared(workflow, kwargs, needs, root) -> tuple[set[str], dict[str, str]]:
    """Make what the points share and is not ready, once for all the points
    that read the same of it; what is ready is taken as it is, and its owner
    brings its views up to date. `needs` holds, per point, (its shared slices,
    its options, its files). A shared slice that another command is making
    is left to it: the points wait. The keys of those are returned: nothing
    of this command starts it again when the other one is done; and, by key,
    why a shared slice cannot be made."""
    started = set()
    elsewhere: set[str] = set()
    refused: dict[str, str] = {}
    for shared, options, files in needs:
        for piece in shared:
            same = _shared_key(piece, options, files)
            seen = flat(workflow, options, stage_of(piece.name))
            place = piece.shared.ready(seen, files)
            if place is not None:
                piece.shared.view_at(seen, files, place)
            elif same not in started:
                started.add(same)
                why = piece.shared.refused(seen, files)
                if why is None:
                    try:
                        piece.shared.start(kwargs, seen, files)
                    except Running as running:  # another command makes it: the point waits
                        print(f"{piece.name}: {running}")
                        elsewhere.add(same)
                        continue
                    why = piece.shared.refused(seen, files)
                if why is not None:
                    print(f"{piece.name}: {why}")
                    refused[same] = why
                elif not kwargs["batch"] and not kwargs["dry_run"] and piece.shared.ready(seen, files) is None:
                    raise RuntimeError(
                        f"{piece.name} was made in this process and is still not ready for a point of "
                        f"{root}: waiting would not help"
                    )
    return elsewhere, refused


def make_shared(workflow, kwargs, root) -> None:
    """What every point of the experiment in `root` shares and is not ready,
    made as a command of the experiment makes it before its jobs start, as
    raser field <experiment> does; no job of the experiment runs. Its
    config.json chooses the points. A layout of the views that a
    command of the experiment refuses is refused here too, before anything
    is made."""
    _check_layout(root, workflow)
    if workflow.application and not kwargs.get("_application"):
        kwargs = {**kwargs, "_application": True}
    config = read_config(workflow, root)
    with component_directory(root):
        _, points, asked = _points(workflow, kwargs, config, {})
    shared = [piece for piece in workflow.slices if piece.shared]
    needs = [(shared, *points[name][:2]) for name in asked]
    with _device_of_run(workflow, kwargs, root):
        if kwargs["dry_run"]:
            for _, options, files in needs:
                for piece in shared:
                    seen = flat(workflow, options, stage_of(piece.name))
                    ready = piece.shared.ready(seen, files) is not None
                    state = "ready" if ready else piece.shared.refused(seen, files) or "to be made"
                    print(f"{root}: {piece.name} {state} for {options}")
            return
        _, refused = _make_shared(workflow, kwargs, needs, root)
    if refused and _refusal_fails(kwargs):
        raise SystemExit("\n".join(refused.values()))


def finished(workflow, kwargs, root) -> list[tuple[str, dict, list[tuple[Path, int]]]]:
    """The points of the experiment in `root`, each with its folder name, its
    options and the finished (seed folder, job index) pairs.

    A point's jobs come from all its seed folders that ran with the options and
    files the experiment has now, whatever their seed and commit. Folders kept
    aside by a rerun are left out: their name is not seed_<their seed>."""
    if workflow.application and not kwargs.get("_application"):
        kwargs = {**kwargs, "_application": True}
    config = read_config(workflow, root)
    with (
        project_root_context(active_project_root(workflow, root, kwargs)),
        component_directory(root),
    ):
        workflow = of_run(workflow, config.get("set", {}))
        _, points, asked = _points(workflow, kwargs, config, {})
        result = []
        for name in asked:
            options, files = points[name][:2]
            now = json.loads(json.dumps({"options": options, "files": files}))
            done = []
            for path in sorted(run_folder(root, name).glob("*/run.json" if workflow.seeds else "run.json")):
                old, label = _read(path), path.parent.name
                # Each run folder is read with the stages its own run.json chose.
                run = of_run(workflow, options_of_run(workflow, path.parent), old.get("files"))
                # A seed folder kept aside by a rerun is named seed_<n>_<time>.
                kept = workflow.seeds and label.startswith("seed_") and label != f"seed_{old['seed']}"
                any_code = {**old, "commit": ""}  # a finished run counts whatever its commit
                if not kept and _outdated(run, any_code, {**any_code, **now}) is None:
                    marks = sorted((path.parent / "batch").glob("job_*.done"))
                    done += [(path.parent, int(mark.stem.split("_")[1])) for mark in marks]
            result.append((name, options, done))
    return result


def finished_in(root) -> list[tuple[str, dict, list[tuple[Path, int]]]]:
    """`finished` for the experiment in the folder `root`, whichever command
    ran it: its config.json names the workflow and the device."""
    config = _read(Path(root) / "config.json")
    if "workflow" not in config:
        raise ValueError(f"{root}: not an experiment folder, no config.json that names a workflow")
    if config["workflow"] not in WORKFLOWS:
        raise ValueError(f"{root}: no command runs its workflow {config['workflow']!r}")
    kwargs = {"det_name": config.get("device"), "_device_of_config": True}
    workflow = WORKFLOWS[config["workflow"]]
    return finished(workflow, kwargs, Path(root))


def measured_thing(workflow, inputs) -> str:
    """The fingerprint of what a node measured, from its inputs: the same
    for nodes that differ only in how much was measured or drawn
    (Slice.counts), in their seed and in the nodes they read. The stamps of
    the shared slices they read, as a field, are part of it."""
    counts = {key for piece in workflow.slices for key in piece.counts}
    names = {piece.name for piece in workflow.slices if not piece.shared}
    extra = {}
    for piece in workflow.slices:
        if piece.name == inputs["slice"] and piece.extra_inputs:
            extra = piece.extra_inputs(inputs["components"], None, None, inputs)
    return nodes.fingerprint(
        {
            "slice": inputs["slice"],
            "settings": {key: value for key, value in inputs["settings"].items() if key not in counts},
            "components": inputs["components"],
            "shared": {key: value for key, value in inputs["upstream"].items() if key not in names},
            "command_line": inputs.get("command_line"),
            **extra,
            **({"version": inputs["version"]} if "version" in inputs else {}),
        }
    )


def jobs_of_points(root, generation=None) -> list[tuple[str, dict, list[tuple[Path, dict]], list[tuple[int, dict]]]]:
    """The points of the experiment in `root` as the run of `generation`, or
    that of the published view, left them in points.json (_table), each with its name, the values of its scanned options,
    the finished jobs that measured it and, for the screen, the finished
    jobs that measured something no point of the experiment measures now:
    (how many, the settings they have otherwise). A job is (the experiment
    folder, slice -> its node).

    Each run has the slices its own run.json chose, and a chain is read with
    those. The jobs of a point are all those whose run chose the slices
    config.json asks now and that measured what the point measures
    (points.json: "measures"), whichever run, seed or number of events they
    are of: running a point again with another seed adds to it. A finished
    job whose run chose other slices is set apart under the point by the
    settings that chose them. A job is finished (_finished) when every slice
    of its run has its node, or a slice it reads ended it, as a job that
    recorded no event; a node that is still <node>.part is none.

    The events of a job are those of its first slice, the one slice of the
    experiment that reads no other, as the deposits: the experiment is
    refused when it has several. They are counted once. Jobs hold the same
    events when their first slices measured the same thing with the same
    seed (the same job index, without seeds) and count their events by the
    same key of Workflow.exclusive, as events_per_job: of these the job
    whose first slice has the largest counts (Slice.counts, in their order,
    as whole numbers) is taken, which holds the events of the others, and of
    equal ones the first by the names of its nodes. Jobs of the same seed
    that count their events by different keys share events no one knows the
    number of: a point that has them is an error."""
    root = Path(root)
    table = _table(root, generation)
    if not table:
        raise ValueError(f"{root}: no points.json; run the experiment first")
    config = _read(root / "config.json")
    base = WORKFLOWS[config["workflow"]]
    # The stages config.json asks now (or the frozen snapshot of `generation`).
    with (
        project_root_context(active_project_root(base, root)),
        component_directory(root),
    ):
        asked = read_config(base, root).get("set", {})
        workflow = of_run(base, asked, _generation_files(root, generation)) if base.reslice is not None else base
    return _jobs_for_table(root, workflow, base, asked, table)


def _jobs_for_table(
    root: Path, workflow: Workflow, base_workflow: Workflow, asked: dict, table: dict
) -> list[tuple[str, dict, list[tuple[Path, dict]], list[tuple[int, dict]]]]:
    """Collect finished jobs for each point row in `table` using `workflow`'s slice plan."""

    def own_of(flow) -> list:
        """The slices a run of `flow` runs itself."""
        return [piece for piece in flow.slices if not piece.shared]

    def sign_of(flow) -> tuple:
        """What tells one set of slices from another: their names and what
        they read."""
        return tuple(
            (piece.name, piece.keys, piece.counts, piece.kinds, piece.new_events, piece.needs, piece.version)
            for piece in own_of(flow)
        )

    config_own = own_of(workflow)
    config_sign = sign_of(workflow)
    names = [piece.name for piece in config_own]
    counts = {key for piece in workflow.slices for key in piece.counts}
    firsts = [piece for piece in config_own if not _needs(workflow.slices, piece)]
    if len(firsts) != 1:
        raise NotImplementedError(
            f"{root}: the slices {', '.join(piece.name for piece in firsts)} each read no other slice of the "
            "experiment: its jobs are counted by the events of one first slice"
        )
    first = firsts[0]

    # The run folders of the experiment, each with the slices its run.json
    # chose: runs/<point>/<label>, or runs/<point> without seeds.
    runs = []
    with (
        project_root_context(active_project_root(base_workflow, root)),
        component_directory(root),
    ):
        for folder in sorted({path.parent for depth in ("*/run.json", "*/*/run.json") for path in (root / RUNS).glob(depth)}):
            record = _read(folder / "run.json")
            if not record or (workflow.seeds and "seed" not in record):
                continue
            options = record.get("options", {})
            flow = of_run(base_workflow, options, record.get("files"))
            runs.append((folder, record, options, flow, sign_of(flow)))

    for run in runs:
        names += [piece.name for piece in own_of(run[3]) if piece.name not in names]
    written: dict = {name: {} for name in names}  # slice -> node -> its node.json
    seen_stages: set[str] = set()
    for name in names:
        stage = stage_of(name)
        if stage in seen_stages:
            continue
        seen_stages.add(stage)
        for path in sorted((root / "nodes" / stage).glob("*/node.json")):
            if path.parent.name.endswith(".part"):
                continue  # being written, or left by a slice that failed
            record = nodes.read(path.parent)
            slice_name = record["inputs"].get("slice")
            if slice_name in written:
                written[slice_name][record["node"]] = record

    groups: dict = {config_sign: workflow}
    for run in runs:
        groups.setdefault(run[4], run[3])

    def finished(flow, chain) -> bool:
        return _finished(flow.slices, {name: written[name][node]["state"] for name, node in chain.items()})

    def roots(flow, chain) -> tuple:
        return tuple(
            chain[piece.name] for piece in own_of(flow) if not _needs(flow.slices, piece) and piece.name in chain
        )

    measured_cache: dict[tuple[str, str], str] = {}

    def measured_of(name: str, node: str):
        key = (name, node)
        if key not in measured_cache:
            measured_cache[key] = measured_thing(workflow, written[name][node]["inputs"])
        return measured_cache[key]

    def events(chain) -> tuple:
        """Which events the job holds: two jobs of the same hold the same events."""
        inputs = written[first.name][chain[first.name]]["inputs"]
        counted = [key for group in workflow.exclusive for key in group if inputs["settings"].get(key) is not None]
        return measured_of(first.name, chain[first.name]), inputs.get("seed"), inputs.get("job"), *counted

    def amount(chain) -> tuple:
        """How much the first slice of the job measured and drew."""
        given = written[first.name][chain[first.name]]["inputs"]["settings"]
        return tuple(int(given.get(key) or 0) for key in first.counts)

    def ends(chain) -> list[str]:
        """The slices of the chain that no other slice of the chain reads."""
        return [
            piece.name
            for piece in config_own
            if piece.name in chain
            and not any(
                piece.name in _needs(workflow.slices, other)
                for other in config_own
                if other.name in chain and other.name != piece.name
            )
        ]

    def settings(chain) -> dict:
        """What a job was set to, of what says what is measured: its last
        slice holds the settings of those it reads."""
        last = [name for name in names if name in chain][-1]
        given = written[last][chain[last]]["inputs"]["settings"]
        return {key: value for key, value in given.items() if key not in counts}

    run_expected: dict[tuple[Path, int], dict[str, tuple[dict, str]] | None] = {}

    def writer(chain):
        """The options, the workflow and the sign of the run whose job wrote
        the slices of `chain` it holds itself, or None when no run folder is
        left that reproduces them."""
        for folder, record, options, flow, sign in runs:
            held = record.get("held_in") or {}
            here = [name for name in chain if held.get(name) == record.get("point")]
            # The job that ran the chain wrote its ends; a run that holds only
            # slices the chain reads is the run of those, not of this job.
            if not any(name in ends(chain) for name in here):
                continue
            agrees = True
            for name in here:
                note = written[name][chain[name]].get("job") or {}
                if note.get("run") != folder.name:
                    agrees = False
                    break
                index = note.get("index", 0)
                cache_key = (folder, index)
                if cache_key not in run_expected:
                    try:
                        run_expected[cache_key] = job_nodes(flow, record, index, recorded_version=True)
                    except (KeyError, TypeError):
                        run_expected[cache_key] = None
                found = run_expected[cache_key]
                if found is not None and (name not in found or found[name][1] != chain[name]):
                    agrees = False
                    break
            if agrees:
                return options, flow, sign
        return None

    # Every finished chain once, under the slices of the run that wrote it; a
    # chain no run folder is left of keeps the slices it was found with.
    candidates: dict = {}
    seen_candidates: set[tuple[tuple[tuple[str, str], ...], tuple]] = set()

    def record_candidate(chain: dict, flow, sign) -> None:
        if not (roots(flow, chain) and finished(flow, chain)):
            return
        key = tuple(sorted(chain.items()))
        if (key, sign) in seen_candidates:
            return
        seen_candidates.add((key, sign))
        candidates.setdefault(key, []).append((chain, flow, sign))

    for sign, flow in groups.items():
        raw_chains = _chains(flow.slices, _nodes_of(flow.slices, written))
        if sign == config_sign:
            matched_indices: set[int] = set()
            for row in table.values():
                row_measures = row["measures"]
                point_chains = []
                for idx, ch in enumerate(raw_chains):
                    if all(measured_of(n, nd) == row_measures.get(n) for n, nd in ch.items()):
                        matched_indices.add(idx)
                        point_chains.append(ch)
                for chain in _joined(point_chains):
                    record_candidate(chain, flow, sign)
            if len(matched_indices) == len(raw_chains):
                continue
        for chain in _joined(raw_chains, written):
            record_candidate(chain, flow, sign)
    everything = []  # (chain, the workflow of its run, its sign, its options)
    for found in candidates.values():
        chain = found[0][0]
        run = writer(chain)
        if run is not None:
            options, flow, sign = run
            if finished(flow, chain):
                everything.append((chain, flow, sign, options))
            continue
        flow, sign = found[0][1], found[0][2]
        for item in found:
            if item[2] == config_sign:
                flow, sign = item[1], item[2]
                break
        everything.append((chain, flow, sign, None))

    def measures(chain, row) -> bool:
        return all(measured_of(name, node) == row["measures"][name] for name, node in chain.items())

    def apart_by(chain, options) -> dict:
        """What chose the slices of a chain of another set: the settings only
        its experiment has, from its run's options; its nodes tell them when
        no run folder is left."""
        if options is None:
            differ = {}
            for name, node in chain.items():
                given = written[name][node]["inputs"]["settings"]
                for key in workflow.own_keys:
                    if key in given and given[key] != asked.get(key):
                        differ[key] = given[key]
            return differ
        return {key: options.get(key) for key in workflow.own_keys if options.get(key) != asked.get(key)}

    # A job of another point of the experiment is counted there: it is not
    # set apart here. Set apart are the jobs that no point of now measures,
    # and those whose run chose other slices.
    of_config = [item[0] for item in everything if item[2] == config_sign]
    of_other = [item for item in everything if item[2] != config_sign]
    of_no_point = [chain for chain in of_config if not any(measures(chain, row) for row in table.values())]
    result = []
    for point, row in table.items():
        mine: dict = {}  # the events of a job -> the job that holds the most of them
        ways: dict = {}  # what was measured with which seed -> the key its events are counted by, and such a job
        for chain in of_config:
            if not measures(chain, row):
                continue
            held = events(chain)
            way, other = ways.setdefault(held[:3], (held[3:], chain))
            if way != held[3:]:
                folder = root / "nodes" / stage_of(first.name)
                raise ValueError(
                    f"{root}: the point {point} has jobs of one seed whose events are counted by {', '.join(way)} "
                    f"and by {', '.join(held[3:])}: they share events, and the point is not counted with both. "
                    f"Take one of {folder / other[first.name]} and {folder / chain[first.name]} away"
                )
            if held not in mine or amount(chain) > amount(mine[held]):
                mine[held] = chain
        here = settings(next(iter(mine.values()))) if mine else {}
        apart: dict = {}  # what they are set to otherwise -> their events
        for chain in of_no_point:
            differ: dict = {}
            for name in ends(chain):
                theirs = written[name][chain[name]]["inputs"]["settings"]
                for key in sorted(set(theirs) | set(here)):
                    if key not in counts and theirs.get(key) != here.get(key):
                        differ[key] = theirs.get(key)
            if mine and any(key in row["values"] for key in differ):
                continue  # measured at other values of the scan: set apart under the point of those values, if any
            apart.setdefault(json.dumps(differ if mine else {}, sort_keys=True, default=str), set()).add(events(chain))
        for chain, flow, sign, options in of_other:
            differ = apart_by(chain, options)
            if mine and any(key in row["values"] for key in differ):
                continue
            apart.setdefault(json.dumps(differ, sort_keys=True, default=str), set()).add(roots(flow, chain))
        jobs = [(root, chain) for chain in sorted(mine.values(), key=lambda chain: chain[first.name])]
        result.append((point, row["values"], jobs, [(len(found), json.loads(text)) for text, found in apart.items()]))
    return result


def _needs(pieces, piece) -> list[str]:
    """Of the slices the experiment holds itself, those that `piece` reads
    itself: Slice.needs or, where it gives none, the slice before it in
    `pieces`, all the slices of the workflow. A slice that a run left out is
    not read."""
    names = [other.name for other in pieces]
    k = names.index(piece.name)
    needs = piece.needs if piece.needs is not None else names[max(k - 1, 0) : k]
    return [name for name in needs if name in names and not pieces[names.index(name)].shared]


def _nodes_of(pieces, written) -> dict:
    """The nodes of `written` that a run of the slices `pieces` made: of each
    slice it holds itself, those whose upstream, kept to those slices, are
    the slices it reads and whose declared own-slice upstream nodes are also
    in that set (so every kept node traces intact to roots of `pieces`)."""
    own = [piece for piece in pieces if not piece.shared]
    names = {piece.name for piece in own}
    needs_of = {piece.name: _needs(pieces, piece) for piece in own}
    candidates = {
        piece.name: {
            node: record
            for node, record in written[piece.name].items()
            if set(record["inputs"]["upstream"]) & names == set(needs_of[piece.name])
        }
        for piece in own
    }
    valid: dict[str, dict[str, dict]] = {piece.name: {} for piece in own}
    while True:
        changed = False
        for piece in own:
            reqs = needs_of[piece.name]
            kept = valid[piece.name]
            for node, record in candidates[piece.name].items():
                if node in kept:
                    continue
                if all(record["inputs"]["upstream"].get(req) in valid[req] for req in reqs):
                    kept[node] = record
                    changed = True
        if not changed:
            break
    return valid


def _chains(pieces, same) -> list[dict]:
    """The jobs in the nodes `same` (slice -> node -> node.json): each a
    slice -> node, from a node of a slice that no other slice reads up to
    the nodes it reads. A slice whose node is not there is left out."""
    own = [piece for piece in pieces if not piece.shared]
    read = {name for piece in own for name in _needs(pieces, piece)}
    last = [piece for piece in own if piece.name not in read]
    chains = []

    def follow(piece, node, chain) -> None:
        chain[piece.name] = node
        for name in _needs(pieces, piece):
            above = same[piece.name][node]["inputs"]["upstream"].get(name)
            if above in same[name]:
                follow(next(other for other in own if other.name == name), above, chain)

    seen: set[tuple[str, str]] = set()
    for piece in last:
        for node in same[piece.name]:
            chain: dict = {}
            follow(piece, node, chain)
            chains.append(chain)
            seen.update(chain.items())
    # A job that an early slice ended has no node of a last slice.
    for piece in reversed(own):
        for node in same[piece.name]:
            if (piece.name, node) not in seen:
                chain = {}
                follow(piece, node, chain)
                chains.append(chain)
                seen.update(chain.items())
    return chains


def _chain_constraints(
    chain: dict[str, str],
    written: dict,
    node_cache: dict[tuple[str, str], dict[tuple[str, str], str]],
    multi_version_slices: set[str] | frozenset[str] = frozenset(),
) -> dict[tuple[str, str], str]:
    """Setting, component, command-line, shared-upstream and slice-version
    constraints recorded on the nodes of `chain`. Two chains from one job of
    one scan point must agree on every constraint key they both carry. Version
    is keyed by full slice name so mixed per-slice versions (e.g. pimg mixing
    charge v0 and deposit v1 reconstruction slices) stay compatible; when
    multiple sibling slices of one stage each carry several versions on disk,
    they also agree on `("stage_version", stage)` to avoid cross-version 2^n
    hybrids."""
    merged: dict[tuple[str, str], str] = {}
    for name, node in chain.items():
        key = (name, node)
        attrs = node_cache.get(key)
        if attrs is None:
            inputs = written[name][node]["inputs"]
            attrs = {}
            for opt, val in (inputs.get("settings") or {}).items():
                attrs[("setting", opt)] = json.dumps(val, sort_keys=True, default=str)
            for kind, val in (inputs.get("components") or {}).items():
                attrs[("component", kind)] = json.dumps(val, sort_keys=True, default=str)
            for up_name, up_node in (inputs.get("upstream") or {}).items():
                attrs[("upstream", up_name)] = str(up_node)
            if "command_line" in inputs:
                attrs[("command_line", "")] = json.dumps(inputs["command_line"], sort_keys=True, default=str)
            ver = str(inputs.get("version", 0))
            attrs[("version", name)] = ver
            if name in multi_version_slices:
                attrs[("stage_version", stage_of(name))] = ver
            node_cache[key] = attrs
        merged.update(attrs)
    return merged


def _joined(chains, written=None) -> list[dict]:
    """The chains of a job joined: the slices of several positions over one
    deposit are one job, not one job each.

    Two chains join into the items of both when they give the same node for
    every slice they both have and, when `written` node records are supplied,
    agree on every recorded setting, component, command-line and version
    constraint they both carry (preventing cross-point and cross-version
    hybrids across multi-position scans sharing an upstream deposit). Every
    maximal compatible union is returned, sorted by its sorted items."""

    unique = list({tuple(sorted(chain.items())): chain for chain in chains}.values())
    if not unique:
        return []

    multi_version_slices: set[str] = set()
    if written is not None:
        versions_by_slice: dict[str, set[int]] = {}
        for chain in unique:
            for name, node in chain.items():
                versions_by_slice.setdefault(name, set()).add(written[name][node]["inputs"].get("version", 0))
        by_stage: dict[str, list[str]] = {}
        for name, seen_versions in versions_by_slice.items():
            if len(seen_versions) > 1:
                by_stage.setdefault(stage_of(name), []).append(name)
        for slice_names in by_stage.values():
            if len(slice_names) > 1:
                multi_version_slices.update(slice_names)

    node_cache: dict[tuple[str, str], dict[tuple[str, str], str]] = {}
    items: list[tuple[dict[str, str], dict[tuple[str, str], str]]] = [
        (chain, _chain_constraints(chain, written, node_cache, multi_version_slices) if written is not None else {})
        for chain in unique
    ]

    def maximal(group: list[tuple[dict[str, str], dict[tuple[str, str], str]]]) -> list[dict]:
        values: dict[tuple[str, str, str], set[str]] = {}
        counts: dict[tuple[str, str, str], int] = {}
        for chain, attrs in group:
            for name, node in chain.items():
                k = ("slice", name, "")
                values.setdefault(k, set()).add(node)
                counts[k] = counts.get(k, 0) + 1
            for (kind, sub), val in attrs.items():
                k = ("attr", kind, sub)
                values.setdefault(k, set()).add(val)
                counts[k] = counts.get(k, 0) + 1
        conflicting = [k for k, seen in values.items() if len(seen) > 1]
        if not conflicting:
            merged: dict = {}
            for chain, _ in group:
                merged.update(chain)
            return [merged]
        pivot = max(conflicting, key=lambda k: (counts[k], len(values[k])))
        buckets: dict[str, list[tuple[dict[str, str], dict[tuple[str, str], str]]]] = {}
        omitting: list[tuple[dict[str, str], dict[tuple[str, str], str]]] = []
        is_slice = pivot[0] == "slice"
        attr_key = (pivot[1], pivot[2])
        for entry in group:
            chain, attrs = entry
            if is_slice:
                if pivot[1] in chain:
                    buckets.setdefault(chain[pivot[1]], []).append(entry)
                else:
                    omitting.append(entry)
            else:
                if attr_key in attrs:
                    buckets.setdefault(attrs[attr_key], []).append(entry)
                else:
                    omitting.append(entry)
        out: list[dict] = []
        for bucket in buckets.values():
            out.extend(maximal(bucket + omitting if omitting else bucket))
        if not omitting:
            return out
        dedup = list({tuple(sorted(chain.items())): chain for chain in out}.values())
        return [
            chain
            for chain in dedup
            if not any(
                len(other) > len(chain) and all(other.get(name) == node for name, node in chain.items())
                for other in dedup
            )
        ]

    return sorted(maximal(items), key=lambda chain: sorted(chain.items()))


def batches(jobs) -> str:
    """The jobs of a point by the run that wrote them, for the screen: its
    seed, or the time of a run that was given none."""
    count: dict = {}
    for root, chain in jobs:
        name, node = sorted(chain.items())[0]
        job = nodes.read(nodes.node_dir(root, stage_of(name), node))["job"]
        run = str(job.get("run") or f"seed_{job['master_seed']}")
        label = f"seed {run[5:]}" if run.startswith("seed_") else f"the run of {run}, without --seed"
        count[label] = count.get(label, 0) + 1
    return ", ".join(f"{label}: {number} job{'s' * (number != 1)}" for label, number in sorted(count.items()))


def set_apart(others) -> list[str]:
    """A line for each group of finished jobs a point does not count: how
    many, and what they were set to otherwise."""
    lines = []
    for number, differ in others:
        what = ", ".join(f"{key}={value}" for key, value in differ.items()) or "other files or another field"
        lines.append(f"{number} job{'s' * (number != 1)} measured something else and {'are' if number != 1 else 'is'} not counted: {what}")
    return lines


def _outdated(workflow, old, record) -> str | None:
    """What makes the run that wrote `old` out of date for `record`, or None."""
    # A run recorded without its settings was made with the default ones:
    # those of a command line that gives none.
    default = workflow.settings({}) if workflow.settings else None
    if old.get("settings", default) != record.get("settings"):
        return "other settings of the command line"
    if workflow.outdated:
        return workflow.outdated(old, record)
    # The nodes of a run in slices are named by what they read, not by the
    # code that wrote them: another version of the code uses them, with a note.
    if record["commit"].endswith("+dirty") and not workflow.slices:
        return "the code has uncommitted changes"
    # Nor does the name of the view of a point change what its jobs wrote.
    # Nor does whether the chain goes on to the analysis, nor the generation
    # of the views it shows its points in: the jobs are the same.
    changed = [
        key
        for key in record
        if old.get(key) != record[key]
        and key != "run_id"
        and not (workflow.slices and key in ("commit", "view", "analysis", "generation", "publish"))
    ]
    return "other " + ", ".join(changed) if changed else None


def _points(workflow, kwargs, config, given, overlay_scan=None) -> tuple[dict, dict, list[str]]:
    """The scanned options and the points of an experiment.

    One point for every combination of the scanned values. A point's folder is
    named by every scanned option and its value, as its view is."""
    # "names" in the config gives an address a short name: the scan may be
    # written with it, and the folders are named by it.
    names = config.get("names", {})
    address = {name: key for key, name in names.items()}
    over_scan = {address.get(key, key): values for key, values in (overlay_scan or {}).items()}
    # Another component in a slot is another file: what config.json set or
    # scanned inside the one before it is not read by this command.
    replaced = tuple(
        slot + "."
        for slot in workflow.slots
        if slot in given or slot in over_scan
    )
    if replaced:
        config = {
            **config,
            **{part: {key: v for key, v in config.get(part, {}).items() if not key.startswith(replaced)} for part in ("set", "scan")},
        }
    fixed = {**config.get("set", {}), **given}
    if workflow.sections:
        # every setting is there, None where nothing sets it, as config.json holds them:
        # the first command and the ones after it read the same
        fixed = {**dict.fromkeys(key for key in workflow.keys if key not in workflow.optional), **fixed}
    # Of a group of keys of which one is given, the highest layer that gives
    # one decides; the others of the group from the layers below are left out.
    top_layer = "the command line" if overlay_scan is None else "the overlay"
    layers = ((top_layer, given), ('the "set" of config.json', config.get("set", {})))
    for group in workflow.exclusive:
        top = next((layer for where, layer in layers if _one_of_each_group([group], layer, where)), None)
        for key in group:
            if top is not None and top.get(key) is None:
                fixed.pop(key, None)
    scan = {address.get(key, key): values for key, values in config.get("scan", {}).items()}
    scan.update(over_scan)
    scan = {key: values for key, values in scan.items() if key not in given}
    # A key of a group that is scanned is the one of its group: the others'
    # values from the layers below are left out; two of a group in one layer are an error.
    for group in workflow.exclusive:
        scanned = [key for key in group if key in scan]
        if any(key in given for key in group):
            for key in scanned:
                if key in over_scan:
                    raise ValueError(f"{key} is scanned and another key of its group is given; give one of them")
                del scan[key]
        elif len(scanned) > 1:
            raise ValueError(f"{scanned[0]} and {scanned[1]} are scanned at once; scan one of them")
        elif scanned:
            if scanned[0] not in over_scan:
                if other := [key for key in group if key != scanned[0] and config.get("set", {}).get(key) is not None]:
                    raise ValueError(f"{scanned[0]} is scanned and {other[0]} is set in config.json; give one of them")
            for key in group:
                if key != scanned[0]:
                    fixed.pop(key, None)
    if not workflow.sections:
        # Every setting is in the "set" of config.json, null where it takes none;
        # of a group of keys, one of them.
        there = {*config.get("set", {}), *given, *scan}
        groups = [next((group for group in workflow.exclusive if key in group), (key,)) for key in workflow.keys]
        if missing := [key for key, group in zip(workflow.keys, groups) if not there.intersection(group)]:
            raise ValueError(
                f'the "set" of the config.json of {workflow.name} has no {", ".join(missing)}: '
                f"it holds every setting of the experiment, {', '.join(workflow.keys)}; null where none is taken"
            )
    # A list given to a key whose component file holds a list would make the
    # values points of the file's list, not of the key: told before any point.
    held = _held_lists(workflow, kwargs, fixed, {*scan, *(key for key, value in fixed.items() if isinstance(value, list))})
    for key in sorted(held):
        if key in scan or isinstance(fixed.get(key), list):
            raise _held_list(key)
    for key, values in scan.items():
        _check_folder_names(key, values)
        if workflow.slices and _is_idle(key, _idle(workflow)):
            raise ValueError(f"{key} is scanned, and no slice of this run reads it")
    label = {key: _label(key, names, workflow) for key in scan}
    for key, other in itertools.combinations(scan, 2):
        if label[key] == label[other]:
            raise ValueError(
                f"{key} and {other} would both be {label[key]!r} in the names of folders: "
                'give one of them a name under "names" in config.json'
            )
    # A scanned address that no file of the run holds is told before any point is made.
    _, base_files = _point(
        workflow,
        kwargs,
        {**dict.fromkeys(key for key in scan if "." in key and key not in workflow.keys), **fixed},
        left_out=set(scan),
    )
    # Inspect the explicit values: _point resolves nulls to the device defaults.
    for key in fixed.keys() | scan.keys():
        if key == "field.device.parameter.value":
            device = base_files.get("device", {})
            parameter = device.get("parameter", {})
            names_here = scan.get(
                "field.device.parameter.name", [parameter.get("name")]
            )
            if device.get("material") != "Si" or not any(
                name in ("taun", "taup") for name in names_here
            ):
                continue
        elif key == "field.device.srh_lifetime" or key.startswith(
            "field.device.srh_lifetime."
        ):
            if key.removeprefix("field.device.srh_lifetime.") not in ("tau_n", "tau_p"):
                raise ValueError(f"{key}: expected tau_n or tau_p")
        else:
            continue
        values = scan[key] if key in scan else [fixed[key]]
        if not values or any(
            value is None or isinstance(value, dict) for value in values
        ):
            raise ValueError(f"{key} needs finite positive seconds for every point")
    # folder inside the experiment -> (options, files, the options given, per
    # slice the folder of the point whose run holds it)
    points: dict = {}

    def point(values) -> str:
        """The folder of the point where the scanned options have `values`.
        Each of its slices is held by the point that leaves out the scanned
        options the slice and the ones before it do not read."""
        given_here = {**fixed, **values}
        options, files = _point(workflow, kwargs, given_here, left_out=set(scan) - set(values))
        name = nodes.check_name("_".join(f"{label[key]}_{_text(options[key])}" for key in values))
        if name in points and any(points[name][0].get(key) != options.get(key) for key in scan):
            other = {key: points[name][0].get(key) for key in scan}
            raise ValueError(
                f"{other} and {({key: options.get(key) for key in scan})} would both be the folder {name!r}; "
                "scan values that do not hold the names of other scanned options"
            )
        if name not in points:
            points[name] = (options, files, given_here, held_in := [], dict(values))
            for k in range(len(workflow.slices)):
                read = {
                    key: v
                    for key, v in values.items()
                    if slices.reads(workflow.slices, key, k, _idle(workflow), options)
                }
                held_in.append(name if len(read) == len(values) else point(read))
        return name

    asked = list(dict.fromkeys(point(dict(zip(scan, combination))) for combination in itertools.product(*scan.values())))
    # Stage-level checks and the experiment's own check see every point asked,
    # whole, before any job starts.
    for check in workflow.stage_validate:
        for name in asked:
            check(*points[name][:2], set())
    if workflow.validate is not None:
        for name in asked:
            workflow.validate(*points[name][:2], set())
    for name in asked:
        opts, files = points[name][:2]
        device = files.get("device", {})
        if "srh_lifetime" in device or "parameter" in device:
            validate_device_keys(device, device.get("det_name", "device"))
        addrs = {key: in_file(workflow, key) for key in opts if "." in key and key not in workflow.keys}
        for key, address in workflow.in_file.items():
            val = opts.get(key)
            if val is None:
                continue
            for other, other_address in addrs.items():
                if other_address != address:
                    continue
                other_val = opts.get(other)
                if other_val is None:
                    continue
                differ = (
                    float(other_val) != float(val)
                    if isinstance(val, (int, float))
                    and not isinstance(val, bool)
                    and isinstance(other_val, (int, float))
                    and not isinstance(other_val, bool)
                    else other_val != val
                )
                if differ:
                    if address.endswith("device.bias.voltage"):
                        raise ValueError(
                            f"{key} {float(val):g} and {other} {float(other_val):g} "
                            "are both the bias of the device: give it once, as field.voltage or -bias"
                        )
                    raise ValueError(f"{key} {val!r} and {other} {other_val!r} both set {address}: give it once")
    return scan, points, asked


def _point(workflow, kwargs, options, left_out=()) -> tuple[dict, dict]:
    """The options and json files of one run, from the options that were set.
    A scanned setting that the point leaves out names no file of it: the
    slices it holds do not read that file."""
    options = dict(options)

    # The json files the run uses: the device, and the files its options name.
    files = {}
    # An application names its device in config.json, a benchmark on the command line.
    target = _device_target(workflow, kwargs)
    if len(workflow.devices) > 1 or (workflow.devices and not workflow.device):
        for name, (device, _) in workflow.devices.items():
            if device is None and not workflow.device:
                raise ValueError(
                    f"{workflow.name}: the slot {name} takes the device of the command, "
                    "and this command names none"
                )
            files[name] = {"device": device_json(target if device is None else device)}
    elif workflow.device:
        # The device a run for another experiment's point is handed, as that
        # point resolved it; else the one the command names.
        handed = (kwargs.get("overlay") or {}).get("files", {}).get("device")
        files["device"] = (
            device_json(target) if handed is None
            else validate_device_keys(handed, kwargs.get("det_name") or "recorded device")
        )
    idle = _idle(workflow)
    for kind, key in workflow.components.items():
        if _is_idle(key, idle):
            continue  # no slice of that stage in this run reads the file
        if (key in workflow.nullable or key in left_out) and options.get(key) is None:
            continue
        if options.get(key) is None:
            raise ValueError(f"config.json has no {key}: it names the {kind} of the experiment")
        read = workflow.readers.get(kind)
        files[kind] = read(options[key]) if read else load_component(kind, options[key])[1]

    # An option that is a value inside a file, such as the bias in the device:
    # given, it is written into the file; not given, it takes the file's value.
    # An option may also be named by its address, "afe.stages.first.R1.ohm":
    # the kind of file, then the keys down to a value the file has.
    addresses = {key: in_file(workflow, key) for key in options if "." in key and key not in workflow.keys}
    for key, address in {**addresses, **workflow.in_file}.items():
        *steps, last = address.split(".")
        owner = workflow.components.get(steps[0])
        if owner is not None and _is_idle(owner, idle):
            continue  # an idle component slot was not loaded, so its overrides stay idle too
        if key in workflow.in_file and steps[0] not in files and steps[0] not in ("device", *workflow.devices):
            continue  # a file that this run does not read, as a slice that does not read the g4setup
        if steps[0] in workflow.accessors:
            kind = steps[0]
            if kind not in files:
                raise ValueError(f"{address}: no {kind!r} in the files of this run")
            get_value, set_value = workflow.accessors[kind]
            rest = [*steps[1:], last]
            if options.get(key) is None:
                options[key] = get_value(files[kind], rest, key)
            else:
                set_value(files[kind], rest, options[key], key)
            continue
        place, walked = files, "the files of this run"
        block = next((block for block in workflow.open_blocks if address.startswith(block + ".")), None)
        if block is not None and steps[0] in files:
            inside = files[steps[0]]
            for step in block.split(".")[1:]:
                if not isinstance(inside.get(step), dict):
                    inside[step] = {}
                inside = inside[step]
        for step in steps:
            if not isinstance(place, dict) or step not in place:
                raise ValueError(f"{address}: no {step!r} in {walked}")
            place, walked = place[step], step if place is files else f"{walked}.{step}"
        new = block is not None or address in workflow.open_keys
        if key in addresses and not new and (not isinstance(place, dict) or last not in place):
            raise ValueError(f"{address}: no {last!r} in {walked}")
        if options.get(key) is None and key not in workflow.whole_keys:
            options[key] = place.get(last) if new else place[last]
        else:
            place[last] = options[key]

    # Every setting a slice of this run reads is given a value: a null one
    # whose page gives null no meaning is a config.json that lacks it. Told by
    # its full address, "section.key": "plots" names a setting of each section.
    read_keys = {key for piece in workflow.slices for key in piece.keys}
    for key in sorted(read_keys):
        if key in options and options[key] is None and key not in workflow.nullable and key not in left_out:
            raise ValueError(f"config.json has no {key}")

    # Each device as the options left it agrees with its slot on direct_edep.
    for name in workflow.devices or (("Device",) if "device" in files else ()):
        _check_direct_edep(workflow, name, files[name]["device"] if name in files else files["device"])

    for kind, (origin, read) in workflow.derived.items():
        if origin in files:
            files[kind] = read(files[origin])
    return options, files


def _is_idle(key, idle) -> bool:
    """Whether no slice of the run reads `key`: it, or a prefix of it
    (its section or an idle component slot), is idle."""
    return any(key == item or key.startswith(item + ".") for item in idle)


def _check_direct_edep(workflow, slot, device) -> None:
    """Refuse a slot whose device file and declaration disagree on
    direct_edep. As the device reads it, the file holds the key only as
    true: any other value of it is refused."""
    declared = slot in workflow.direct_edep
    name = device.get("det_name", slot)
    if "direct_edep" in device and device["direct_edep"] is not True:
        raise ValueError(
            f"{workflow.name}: the device {name} of the slot {slot} has direct_edep = "
            f"{device['direct_edep']!r}; when present, direct_edep must be written as true"
        )
    if declared != ("direct_edep" in device):
        raise ValueError(
            f"{workflow.name}: the slot {slot} is declared with direct_edep={declared}, "
            f"its device {name} has direct_edep={not declared}"
        )


SLICED = ("options", "files", "slices")  # the part of a record that the slices judge


def _read_by(workflow, kwargs, given, k, left_out=()) -> dict:
    """The options and files that the k-th slice reads, itself or through the
    slices it reads, when the options `given` were set. The options of the
    other slices are not given here: the files they name are left out, and a
    value they would write into a file stays as the file has it."""
    mine = {key for key in [*given, *workflow.keys] if slices.reads(workflow.slices, key, k, _idle(workflow), given)}
    named = {kind: key for kind, key in workflow.components.items() if key in mine}
    options, files = _point(
        replace(workflow, components=named),
        kwargs,
        {key: value for key, value in given.items() if key in mine},
        left_out=left_out,
    )
    return {"options": {key: options[key] for key in options if key in mine}, "files": files}


def _job_tail(workflow, kwargs, generation, run_id=None) -> list:
    """The words of the jobs of a seed folder, after the command: what each
    job runs, in a folder of its own."""
    tail = workflow.words[1:]
    if workflow.device and not _is_application(workflow, kwargs):
        tail.append(kwargs["det_name"])
    if workflow.command:
        tail += workflow.command(kwargs)
    if workflow.runtime_command:
        tail += workflow.runtime_command(kwargs)
    if kwargs.get("job_slices"):
        tail += ["--job-slices", kwargs["job_slices"]]
    if generation:
        tail += ["--generation", generation]
    elif run_id:
        tail += ["--run-id", run_id]
    return tail


def _preview(workflow, kwargs, folder, left) -> None:
    """What a test run (-t with -b) shows of the jobs `left` of a seed folder:
    the script, the description and the submit command, and submits
    none of them."""
    record = _read(Path(folder) / "run.json")
    generation, run_id = record.get("generation"), record.get("run_id")
    destination = "." if _is_application(workflow, kwargs) else workflow.words[0]
    shared_tail = [*_job_tail(workflow, kwargs, generation, run_id), "--job-dir", str(folder)]
    plan = jobs.plan_indexed_jobs(
        kwargs["_entry_command_prefix"],
        shared_tail,
        len(left),
        use_cluster=True,
        mem=kwargs["mem"],
        destination=destination,
        indices=left,
    )
    if len(left) == 1:
        scheduler.main(destination, plan.commands[0], kwargs["mem"], is_test=True)
    else:
        scheduler.main_batch(
            destination,
            (*kwargs["_entry_command_prefix"], *shared_tail),
            list(left),
            kwargs["mem"],
            is_test=True,
        )


def _start(workflow, kwargs, folder, left, alone) -> None:
    """Start the jobs `left` of a seed folder; `alone` when the command has no other point."""
    single = kwargs.get("jobs") is None and not kwargs["batch"]
    # A job is of the generation or run_id of the run that started it: run.json
    # may point to a newer run by the time a job waiting in the queue starts.
    current = (
        {}
        if ("_generation" in kwargs and "_run_id" in kwargs)
        else _read(Path(folder) / "run.json")
    )
    generation = kwargs["_generation"] if "_generation" in kwargs else current.get("generation")
    run_id = kwargs["_run_id"] if "_run_id" in kwargs else current.get("run_id")
    if single and alone:
        with _logged(Path(folder) / "batch" / "job_0.log"):
            _run_job(workflow, {**kwargs, "job_dir": str(folder), "generation": generation, "run_id": run_id})
        return
    tail = _job_tail(workflow, kwargs, generation, run_id)
    if single:  # one point among several: a process of its own, as on the cluster
        _own_process(workflow, kwargs, [*kwargs["_entry_command_prefix"], *tail, "--job-dir", str(folder)])
        return
    names = kwargs["job_slices"].split(",") if kwargs.get("job_slices") else ["job"]
    destination = "." if _is_application(workflow, kwargs) else workflow.words[0]
    if kwargs["batch"] and os.environ.get("RASER_SUBMIT_QUEUE"):
        print(
            "the jobs go to the queue the host submits: a job that waits for others is not "
            "started again by itself; run the command again when those are done"
        )
    direct_cluster = bool(kwargs["batch"] and not os.environ.get("RASER_SUBMIT_QUEUE"))
    tag = generation or run_id
    attempt_id = secrets.token_hex(8) if direct_cluster else None
    callback_entered = False
    if direct_cluster and attempt_id is not None:
        written_intent: list[int] = []
        try:
            for index in left:
                _note_submitted(
                    folder,
                    index,
                    names,
                    None,
                    generation,
                    run_id,
                    status="unknown",
                    attempt=attempt_id,
                )
                written_intent.append(index)
        except BaseException:
            for index in written_intent:
                _clear_submitted_attempt(folder, index, names[0], tag, attempt_id)
            raise

    def _record_submitted(index: int, job: str | None) -> None:
        nonlocal callback_entered
        callback_entered = True
        path = _submitted(folder, index, names[0], tag)
        if job is None:
            if attempt_id is not None:
                _clear_submitted_attempt(folder, index, names[0], tag, attempt_id)
            return
        if attempt_id is not None:
            with _submitted_lock(folder, tag):
                if not _has_submitted_attempt(path, attempt_id):
                    # A fast-finishing job already removed our pre-written record;
                    # do not recreate a stale .submitted file.
                    return
                _note_submitted(folder, index, names, job, generation, run_id)
            return
        _note_submitted(folder, index, names, job, generation, run_id)

    try:
        jobs.run_indexed_jobs(
            kwargs["_entry_command_prefix"],
            [*tail, "--job-dir", str(folder)],
            len(left),
            use_cluster=kwargs["batch"],
            mem=kwargs["mem"],
            destination=destination,
            indices=left,
            log_folder=None if kwargs["batch"] else Path(folder) / "batch",
            submitted=_record_submitted if kwargs["batch"] else None,
        )
    except scheduler.SubmissionStatusUnknownError as exc:
        if direct_cluster and attempt_id is not None:
            unknown_ids = exc.job_ids or {}
            for index in left:
                partial_job = unknown_ids.get(index)
                if partial_job is None:
                    continue
                path = _submitted(folder, index, names[0], tag)
                try:
                    with _submitted_lock(folder, tag):
                        if not _has_submitted_attempt(path, attempt_id):
                            # Already removed by a fast-finishing job (or replaced); do not resurrect.
                            continue
                        _note_submitted(
                            folder,
                            index,
                            names,
                            partial_job,
                            generation,
                            run_id,
                            status="unknown",
                        )
                except Exception as note_err:
                    print(
                        f"{folder}: job {index}: failed to update unknown submission "
                        f"record with job ID {partial_job}: {note_err} "
                        f"(existing unknown-status record {path} retained)",
                        file=sys.stderr,
                    )
        raise
    except BaseException:
        if direct_cluster and attempt_id is not None and not callback_entered:
            for index in left:
                _clear_submitted_attempt(folder, index, names[0], tag, attempt_id)
        raise
    else:
        if direct_cluster and attempt_id is not None and not callback_entered:
            for index in left:
                _clear_submitted_attempt(folder, index, names[0], tag, attempt_id)


class _Both:
    """A stream that writes to the terminal's stream and to a log."""

    def __init__(self, stream, log):
        self.stream, self.log = stream, log

    def write(self, text):
        self.log.write(text)
        return self.stream.write(text)

    def flush(self):
        self.log.flush()
        self.stream.flush()

    def __getattr__(self, name):
        return getattr(self.stream, name)


@contextmanager
def _logged(log):
    """What Python prints while a job runs in this process goes to the
    terminal and to `log`, as for a job in a process of its own; a failure
    leaves its traceback in the log. What Geant4 and ROOT print from C++
    goes to the terminal only."""
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "w") as file:
        out, err = sys.stdout, sys.stderr
        sys.stdout, sys.stderr = _Both(out, file), _Both(err, file)
        try:
            yield
        except BaseException:
            file.write(traceback.format_exc())
            raise
        finally:
            sys.stdout, sys.stderr = out, err


def _own_process(workflow, kwargs, words) -> None:
    """Run the command `words`, the single job of one point, in another
    process; what it prints goes to the terminal and to batch/job_0.log."""
    log = Path(words[-1]) / "batch" / "job_0.log"
    try:
        jobs._run_local_job(tuple(words), log)
    except subprocess.CalledProcessError as error:
        raise RuntimeError(f"the job failed: {jobs.last_line(log)} ({log})") from error


def _run_job(workflow, kwargs):
    """One job: its options, files and seed come from the record of its run.

    Each slice's seed is derived deterministically from the run's master seed,
    the job index, the slice name and the scanned options read up to that slice,
    so upstream slices that do not read a downstream scan share one node and
    branched slices draw independent child seeds."""
    folder, index = Path(kwargs["job_dir"]), kwargs.get("job_index") or 0
    tag = _record_tag(kwargs.get("generation"), kwargs.get("run_id"))
    lock_name = f"job_{index}.{tag}.lock" if tag else f"job_{index}.lock"
    # The same job run twice at once, as when it is submitted twice: the second stops.
    held = _lock(folder / "batch" / lock_name, f"job {index} of {folder}")
    try:
        _run_one_job(workflow, kwargs, folder, index)
    finally:
        if held is not None:
            held.close()


def _run_one_job(workflow, kwargs, folder, index):
    given, run_id = kwargs.get("generation"), kwargs.get("run_id")
    record = _read_record(folder, generation=given, run_id=run_id)
    current = _read(folder / "run.json")
    root = experiment_of(folder, workflow.seeds)
    belongs = bool(record) and _same_run(current, record)
    if not belongs:
        print(
            f"job {index} of {folder} was started for {given or run_id} and is no job of it there now "
            f"(run.json is of {current.get('generation') or current.get('run_id')}): "
            "another command of the seed label took it over; the job does nothing"
        )
        return
    # As in a command that runs its points itself: a relative path of the
    # experiment is taken in the experiment folder.
    with (
        project_root_context(active_project_root(workflow, root, kwargs)),
        component_directory(root),
        _device_of_run(workflow, kwargs, root),
    ):
        workflow = of_run(workflow, record["options"], record.get("files"))
        if not _of_generation(current, root, index, given, workflow.slices):
            print(
                f"job {index} of {folder} was started for {given or run_id} and is no job of it there now "
                f"(run.json is of {current.get('generation') or current.get('run_id')}): "
                "another command of the seed label took it over; the job does nothing"
            )
            return
        _run_one_job_in_project(workflow, kwargs, folder, index, record, root)


def _of_generation(record, root, index, generation, pieces=None) -> bool:
    """Whether job `index` of the run `record` is a job of `generation`, the
    one check of the jobs: a run without generations (register=False) has
    jobs of none, as many as its record; else the record is of that run,
    the generation is active and its table lists the job for the point of
    the record, job 0 for a point of shared slices only `pieces`."""
    if record.get("generation") is None:
        return generation is None and 0 <= index < (record.get("jobs") or 1)
    if not (generation and generation == record["generation"] and generation_active(root, generation)):
        return False
    # a run folder that holds upstream slices for other points only (view None): the jobs of the most of them
    table = _table(root, generation)
    rows = [table.get(record["view"], {})] if record.get("view") is not None else list(table.values())
    listed = [len(v) for row in rows for v in row.get("nodes", {}).values() if isinstance(v, list)]
    if listed:
        return 0 <= index < max(listed)
    return index == 0 and bool(pieces) and all(piece.shared is not None for piece in pieces)


def _run_one_job_in_project(workflow, kwargs, folder, index, record, root):
    for line in waited_for_by(record):
        print(line)
    options = {**kwargs, **record["options"]}
    options["_run_path"] = str(folder)
    options["_run_batch_path"] = str(folder / "batch")
    options["_files"] = record["files"]
    generation = record.get("generation")
    run_tag = generation or record.get("run_id")
    read = _what_a_job_reads(record) if workflow.slices else None

    @contextmanager
    def publish(piece=None):
        """Hold the record and the generation fixed through the final rename or touch."""
        with _record_lock(folder, root if generation else None):
            current = _read(folder / "run.json")
            valid = _same_run(current, record) and _of_generation(current, root, index, generation, workflow.slices)
            if read is not None:
                own = _read_record(folder, generation=generation, run_id=record.get("run_id"))
                changed = any(_what_a_job_reads(run) != read for run in (own, current) if run)
                if piece is not None and changed:
                    if not valid:
                        _taken_over(folder, record, current)
                    raise RuntimeError(
                        f"run.json changed while {piece.name} of job {index} ran: "
                        "the slice is not marked done; run the command again"
                    )
                valid = valid and bool(own) and not changed
            if piece is None and not valid:
                _taken_over(folder, record, current)
            yield valid

    def finish(whole) -> bool:
        with publish() as current:
            if whole and current:
                _done(folder, index).touch()
            return current

    def seed(piece=None) -> None:
        """Seed the generators for this job, or for one slice of it. A slice
        is run by the point that holds it, so the points that read what it
        wrote all have the numbers it drew there."""
        from raser.supports.seeding import seed_generators

        if piece is None:
            if "axes" not in record:
                raise ValueError(f"{folder / 'run.json'}: missing parameter-tree axes; run the command again")
            options["seed"] = nodes.job_seed(record["seed"], index, record["axes"])
        else:
            reads = record["slices"][piece]
            if "axes" not in reads:
                raise ValueError(
                    f"{folder / 'run.json'}: slice {piece!r} missing parameter-tree axes; run the command again"
                )
            options["seed"] = nodes.slice_seed(record["seed"], index, piece, reads["axes"])
        seed_generators(options["seed"])

    if not workflow.slices:
        if workflow.seeds:
            seed()
        workflow.job(flat(workflow, options, None))
        current = finish(True)
        with _submitted_lock(folder, run_tag):
            _submitted(folder, index, "job", run_tag).unlink(missing_ok=True)
        if current:
            _start_again(workflow, record, folder, progress=True)
        return
    folders = _slice_folders(workflow, record, folder)
    for piece in workflow.slices:
        if piece.shared or piece.name not in record.get("slices", {}):
            continue
        saved = record["slices"][piece.name]
        extra = piece.extra_inputs(saved["files"], record.get("seed"), None) if piece.extra_inputs else {}
        recorded_version = saved.get("version", 0)
        installed_version = piece.version
        if recorded_version != installed_version:
            raise RuntimeError(
                f"{folder}: slice {piece.name!r} was planned at version {recorded_version}, "
                f"installed code has version {installed_version}; re-run the command to re-plan"
            )
        if piece.extra_inputs and extra != piece.extra_inputs(saved["files"], record.get("seed"), None, saved):
            raise RuntimeError(f"{folder}: changed inputs for {piece.name}, re-run the command to re-plan")
    planned = job_nodes(workflow, record, index)
    # Where each slice of the job writes and the later ones read: its node,
    # <node>.part while the slice writes it.
    options["_node_paths"] = {
        name: str(nodes.node_dir(root, stage_of(name), node)) for name, (_, node) in planned.items()
    }
    # The seed of each slice of the job, for a slice that reads the files of
    # others as they sampled them (chain.expand with together).
    options["_slice_seeds"] = {
        name: inputs["seed"]
        for name, (inputs, _) in planned.items()
        if "seed" in inputs
    }
    # Per-job scratch space shared across slices of this job only; cleared on exit.
    job_cache: dict[object, object] = {}
    options["_job_cache"] = job_cache
    wanted = (kwargs.get("job_slices") or ",".join(folders)).split(",")
    view = record["view"]

    def call(piece, options):
        """Run a slice into its node, or take the node that is there: what a
        slice wrote for these inputs is not written twice, whichever point,
        run or version of the code wrote it."""
        if piece.name not in planned:
            return piece.run(flat(workflow, options, stage_of(piece.name)))  # shared: held outside the experiment
        inputs, node = planned[piece.name]
        stage = stage_of(piece.name)
        place = nodes.node_dir(root, stage, node)
        held = None
        try:
            written = nodes.found(place, inputs)
            if written is None:
                held = nodes.lock(place)
                written = nodes.found(place, inputs)  # written while this job waited for the lock
            if written is None:
                noted = {
                    "job": {
                        "index": index,
                        "master_seed": record.get("seed"),
                        **({"seed": inputs["seed"]} if "seed" in inputs else {}),
                        "run": folder.name,
                    },
                    "code": record["commit"],
                }
                part = nodes.start(place, stage, inputs, noted, held)
                options["_node_paths"][piece.name] = str(part)
                try:
                    shared_nodes = dict(record["slices"][piece.name].get("shared", {}))
                    run_options = {**options, "_shared_nodes": shared_nodes} if shared_nodes else options
                    left, state = piece.run(flat(workflow, run_options, stage_of(piece.name))) or {}, "done"
                except slices.Ended:
                    left, state = {}, "ended"
                finally:
                    options["_node_paths"][piece.name] = str(place)
                nodes.finish(part, state, left)
                written = nodes.read(place)
            elif note := nodes.code_differs(written, record["commit"]):
                print(note)
        finally:
            if held is not None:
                held.close()
        return {**written["notes"], "node": node, **({"ended": True} if written["state"] == "ended" else {})}

    def before(piece) -> None:
        if workflow.seeds:
            seed(piece.name)

    marked = {name for name in wanted if slices.mark(folders[name], index, name).exists()}
    try:
        whole = slices.run(workflow.slices, folders, index, options, wanted, before, publish, call, part_dir=folder.parent)
    finally:
        job_cache.clear()
        options.pop("_job_cache", None)
        # The view of this point holds the nodes of the slices another point
        # ran too, in the generation of its run while that is the active one.
        if view is not None and generation:
            # The table lists this request's jobs. The run record may retain
            # a larger count from an earlier request with the same seed.
            show(root, generation, _table_links(root, generation, job=(view, index)))
    now = {name for name in wanted if slices.mark(folders[name], index, name).exists()}
    print(f"{JOB_ENDED}: {','.join(wanted)}")
    with _submitted_lock(folder, run_tag):
        for name in now:  # its own legacy per-slice records: those of another generation have other names
            _submitted(folder, index, name, run_tag).unlink(missing_ok=True)
        if wanted and set(wanted) <= now:
            _submitted(folder, index, wanted[0], run_tag).unlink(missing_ok=True)
    # The run.json there is now: a newer command of the seed label may have
    # taken it over; its own jobs and their submission records are its own.
    if not finish(whole):
        return
    restarted = _start_again(workflow, record, folder, progress=bool(now - marked))
    if not restarted and generation and os.environ.get("RASER_CLUSTER_JOB"):
        # On the cluster no command waits for the jobs: the one that ends
        # last finds the points whole and publishes them.
        if not record.get("publish"):
            show(root, generation, _table_links(root, generation))
        elif workflow.analysis:
            workflow.analysis(root, generation)
        else:
            publish_latest(root, generation, analysed=False, pieces=workflow.slices)


DEFAULT = "default"  # the view of the point of an experiment that scans nothing
RUNS = "runs"  # the folder of the run records of an experiment


def stage_of(name) -> str:
    """The stage of a slice: current of current.<position>."""
    return name.split(".")[0]


def experiment_of(folder, seeds=True) -> Path:
    """The experiment folder of the run folder `folder`: <root>/runs/<point>/<label>,
    or <root>/runs/<point> without seeds."""
    return Path(folder).parents[2 if seeds else 1]


def run_folder(root, point, label="") -> Path:
    """The run record of the point `point` under the seed label `label`:
    <root>/runs/<point>/<label>; the point of an experiment that scans
    nothing, and the one that holds the slices that read no scanned option,
    is named DEFAULT there. Without seeds, <root>/runs/<point>."""
    folder = Path(root) / RUNS / (point or DEFAULT)
    return folder / label if label else folder


def _new_label(root) -> str:
    """The label of a run given no --seed: the time it starts and a random
    suffix, and a number after it when that is taken. A label is taken when
    a point of the experiment has a run folder of it or its lock, or the
    views have its pointer .views/.<label>: a command makes the lock and the
    pointer before it lets go of the lock of the config, under which this
    is called, so two commands never take the same label."""
    root = Path(root)
    base = f"{time.strftime('%Y_%m%d_%H%M%S')}_{secrets.token_hex(2)}"
    label, number = base, 1
    while (
        any((root / RUNS).glob(f"*/{label}"))
        or any((root / RUNS).glob(f"*/.{label}.lock"))
        or os.path.lexists(root / VIEWS / f".{label}")
    ):
        number += 1
        label = f"{base}_{number}"
    return label


VIEWS = ".views"
CURRENT = "current"  # The single switch for the table, stages and scan points.


def _point_parts(name) -> tuple[str, ...]:
    """The public tree and the generation have exactly the same shape."""
    return () if name == DEFAULT else ("points", name)


def _job_parts(name, piece, index, count) -> tuple[str, ...]:
    stage = (*_point_parts(name), piece)
    return stage if count == 1 else (*stage, str(index))


def _analysis_view(place, name) -> Path:
    return place.joinpath(*_point_parts(name), "analysis")


def views_lock(root) -> IO[str]:
    """The lock of the views of the experiment in `root`, runs/latest.lock,
    held until the handle is closed: what links into a generation, switches
    the public view or makes and retires generations holds it. A file system
    that cannot lock refuses: views written without it could be rolled back."""
    path = Path(root) / RUNS / "latest.lock"
    resolved = refuse_in_templates(path)
    resolved.parent.mkdir(parents=True, exist_ok=True)
    handle = open(resolved, "a")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX)
    except OSError as error:
        handle.close()
        raise RuntimeError(
            f"{path} cannot be locked here ({error.strerror}): the views of {root} are not written without it; "
            "run the experiment on a file system that can lock"
        ) from error
    return handle


def _tag_of(generation) -> str:
    """The seed label of the generation .<label>.<time>_<random>."""
    return generation[1:].split(".")[0]


def generation_active(root, generation) -> bool:
    """Whether `generation` is there and is the one its seed label runs now,
    the one .views/.<label> points to: a newer command of the label, or
    one that published another generation since, retires it."""
    points = Path(root) / VIEWS
    pointer = points / f".{_tag_of(generation)}"
    return pointer.is_symlink() and os.readlink(pointer) == generation and (points / generation).is_dir()


def _swap(link, target) -> None:
    """`link` -> `target` at once: the new link is made beside it and put in its place."""
    link = Path(link)
    part = link.with_name(f".{link.name}.{secrets.token_hex(4)}.part")
    part.symlink_to(target)
    try:
        os.replace(part, link)
    except BaseException:
        part.unlink(missing_ok=True)
        raise


def _across_matches(across, analyses) -> bool:
    """The cross-point rows name the point analyses in table order."""
    rows = _inputs(across).get("points", [])
    return [(row[0], row[2]) for row in rows] == list(analyses)


@contextmanager
def _analysis_links(place, targets):
    """Build one set of links off the public paths, discarding it on failure."""
    staged = place / f".analyses.{secrets.token_hex(8)}"
    staged.mkdir()
    try:
        for view, target in targets.items():
            nodes.link(staged / view.relative_to(place), target)
        yield staged
    except BaseException:
        shutil.rmtree(staged)
        raise


def _refresh_analyses(root, place, table, targets) -> None:
    """Switch the analyses of an already published generation and its table
    with one rename. Keep old directories until the generation is retired:
    a reader may have followed .analyses just before the switch."""
    current = place / ".analyses"
    with _analysis_links(place, targets) as staged:
        rows = _table_with_analysis(staged, table)
        nodes.link(staged / "points.json", _table_node(root, rows) / "points.json")

        # On the first refresh route the existing links through the common
        # pointer without changing what any of them reads, even on a retry.
        views = [*targets, place / "points.json"]
        if not current.is_symlink():
            old = {view: view.resolve(strict=True) for view in views if view.is_symlink()}
            with _analysis_links(place, old) as initial:
                current.symlink_to(initial.name)
        if place / "analysis" in targets and not (root / "analysis").is_symlink() and os.path.lexists(root / "analysis"):
            raise FileExistsError(
                f"{root / 'analysis'} is not a link: move it away before publishing analysis"
            )
        added: list[Path] = []
        try:
            for view in views:
                relative = os.path.relpath(current / view.relative_to(place), view.parent)
                if view.is_symlink() and os.readlink(view) == relative:
                    continue
                if not os.path.lexists(view):
                    view.parent.mkdir(parents=True, exist_ok=True)
                    added.append(view)
                _swap(view, relative)
            if place / "analysis" in added and not (root / "analysis").is_symlink():
                _swap(root / "analysis", os.path.join(VIEWS, CURRENT, "analysis"))
                added.append(root / "analysis")
            _swap(current, staged.name)
        except BaseException:
            for view in added:
                view.unlink(missing_ok=True)
            raise


def link_analyses(root, generation, point_nodes, across=None) -> bool:
    """Link the analysis node of every point in `point_nodes` (`(name, node)`)
    and, when given, the cross-point node `across` into `.views/<generation>`
    together under views_lock, so a published generation never shows a point
    and a cross-point summary from different sets of jobs. Leaves every link
    untouched when `generation` is inactive, any point already links an analysis
    of more jobs, or the cross-point rows disagree with the proposed links.
    Once published, the generation switches its table with these links."""
    root = Path(root)
    if not point_nodes and across is None:
        return True
    points = root / VIEWS / generation
    across_view = points / "analysis"
    with views_lock(root):
        if not generation_active(root, generation):
            print(f"{root}: {generation} is no longer the run of its seed label: its views are left as they are")
            return False
        for name, node in point_nodes:
            view = _analysis_view(points, name)
            there = view.resolve() if view.is_symlink() else None
            if there is not None and there.name != Path(node).name:
                if len(_inputs(there).get("jobs", [])) > len(_inputs(node).get("jobs", [])):
                    print(f"{view}: the analysis of more jobs, {there.name}, stays; {Path(node).name} goes no further")
                    return False
        # For an unscanned experiment this very path is the point analysis.
        table = _table(root, generation)
        single = DEFAULT in table or any(name == DEFAULT for name, _ in point_nodes)
        there_across = (
            across_view.resolve() if not single and across_view.is_symlink() else None
        )
        if there_across is not None and len(_inputs(there_across).get("points", [])) > len(point_nodes):
            other = Path(across).name if across is not None else f"{len(point_nodes)} points"
            print(f"{across_view}: the analysis of more points, {there_across.name}, stays; {other} goes no further")
            return False
        targets = {
            _analysis_view(points, name): Path(node) for name, node in point_nodes
        }
        if across is not None:
            targets[across_view] = Path(across)
        for view, target in targets.items():
            if not target.exists():
                raise FileNotFoundError(f"{target}: no node to link {view} to")
            if os.path.lexists(view) and not view.is_symlink():
                raise FileExistsError(f"{view} is not a link: a point view holds only links")
        proposed = {name: Path(node).name for name, node in point_nodes}
        names = [name for name in (table or proposed) if name in proposed]
        if len(names) != len(point_nodes):
            print(f"{points}: the analyses must name distinct points of this run; the views stay as they are")
            return False
        summary = across if across is not None else there_across
        if summary is not None and not _across_matches(summary, [(name, proposed[name]) for name in names]):
            print(f"{summary}: its rows do not name the point analyses in table order; the views stay as they are")
            return False
        latest = root / VIEWS / CURRENT
        if latest.is_symlink() and os.readlink(latest) == generation:
            if not table or (summary is not None and names != list(table)):
                print(f"{points}: the analyses do not cover the published table; the views stay as they are")
                return False
            # An analysis without a cross-point summary can update a subset.
            for name in table:
                view = _analysis_view(points, name)
                if view not in targets and view.is_symlink():
                    targets[view] = view.resolve(strict=True)
            if there_across is not None:
                targets.setdefault(across_view, there_across)
            if not all(_state(target) == "done" for target in targets.values()):
                print(f"{points}: the analyses are not all done; the views stay as they are")
                return False
            if any(view.resolve() != target.resolve() for view, target in targets.items()):
                _refresh_analyses(root, points, table, targets)
        else:
            for view, target in targets.items():
                nodes.link(view, target)
    if across is not None:
        print(f"{root}: cross-point analysis complete")
    return True


def link_analysis(root, generation, name, node) -> bool:
    """Link the analysis node `node` of
    the point `name`, under views_lock, while the generation is active and
    the analysis linked there is not of more jobs; whether the collector
    goes on with the point. Two collectors of the same generation may find
    different jobs done: the one that found fewer leaves the link of the
    other and goes no further."""
    return link_analyses(root, generation, [(name, node)])


def _analyses(root, generation, names) -> list:
    """The analysis node each point of `names` links to in `generation`, or None."""
    place = Path(root) / VIEWS / generation
    views = (_analysis_view(place, name) for name in names)
    return [view.resolve().name if view.is_symlink() else None for view in views]


def _new_generation(root, tag) -> str:
    """.views/.<tag>.<time>_<random>/, made anew for one run of the seed
    label `tag`, and .views/.<tag> pointing to it; the caller holds
    views_lock. Two runs in the same second that draw the same random part
    get a number after it."""
    points = Path(root) / VIEWS
    points.mkdir(parents=True, exist_ok=True)
    base = f".{tag}.{time.strftime('%Y%m%d_%H%M%S')}_{secrets.token_hex(3)}"
    name, number = base, 1
    while True:
        try:
            os.mkdir(points / name)
            break
        except FileExistsError:
            number += 1
            name = f"{base}_{number}"
    _swap(points / f".{tag}", name)
    return name


def show(root, generation, links, unpublished=()) -> bool:
    """Each (path inside the generation, node or file) of `links` linked
    there, while `generation` is active, and those of `unpublished` while
    it is not yet published; whether it is active. A generation that
    is gone or retired gets no link, and is not made again."""
    with views_lock(root):
        if not generation_active(root, generation):
            return False
        place = Path(root) / VIEWS / generation
        latest = Path(root) / VIEWS / CURRENT
        published = latest.is_symlink() and os.readlink(latest) == generation
        for parts, target in [*links, *(() if published else unpublished)]:
            nodes.link(place.joinpath(*parts), target)
    return True


def _table_node(root, rows) -> Path:
    """The node nodes/table/<node>/ that holds points.json, the table `rows`
    of the points of a run, named by the table."""
    inputs = {"slice": "table", "rows": rows}
    place = nodes.node_dir(root, "table", nodes.node_of(inputs))
    if nodes.found(place, inputs) is None:
        held = nodes.lock(place, wait=True)
        try:
            if nodes.found(place, inputs) is None:
                part = nodes.start(place, "table", inputs, {"code": _commit()}, held)
                nodes.write_points(part, rows)
                nodes.finish(part)
        finally:
            _close([held])
    return place


def _check_layout(root, workflow) -> None:
    """Refuse collisions before starting shared slices or jobs."""
    root = Path(root)
    views = root / VIEWS
    for piece in workflow.slices:
        path = root / piece.name
        if path.is_symlink() or not path.exists():
            continue
        # A standalone bench can also be the device project. The field
        # store can have just its configuration or mesh before the first solve.
        if (
            piece.name == "field"
            and piece.shared
            and project_of_experiment(workflow, root) == root.resolve()
            and any((path / name).exists() for name in ("nodes", "config.json", "mesh", "mesh_check"))
        ):
            path = path / "plots"
        if path.exists() and not path.is_symlink():
            raise FileExistsError(f"{path} is not a link: move it aside before running the command")
    wrong: list[str] = []
    analysis = root / "analysis"
    if os.path.lexists(analysis) and not analysis.is_symlink():
        wrong.append(f"{analysis} is {'a folder' if analysis.is_dir() else 'not a link'}")
    table = root / "points.json"
    if table.is_dir() and not table.is_symlink():
        wrong.append(f"{table} is a folder")
    scan = root / "points"
    if scan.is_symlink():
        if os.readlink(scan) != os.path.join(VIEWS, CURRENT, "points"):
            wrong.append(f"{scan} is not a scan view")
    elif scan.exists() and not scan.is_dir():
        wrong.append(f"{scan} is not a folder")
    if views.is_symlink() or (views.exists() and not views.is_dir()):
        wrong.append(f"{views} is not a folder")
    elif views.is_dir():
        wrong += [
            f"{path} is not a link"
            for path in views.iterdir()
            if (
                path.name == CURRENT
                or (path.name.startswith(".") and path.name.count(".") == 1)
            )
            and not path.is_symlink()
        ]
    if wrong:
        raise SystemExit(
            f"{root}: {'; '.join(wrong)}. Move these away and run the command again"
        )


def publish_latest(root, generation, analysed, pieces=None, side_by_side=True) -> bool:
    """Publish only a complete, active generation. A scan exposes points/
    and an optional summary. Without a scan the stages themselves are the
    top-level entries. All links pass through one atomic switch under lock."""
    root = Path(root)
    points = root / VIEWS
    place = points / generation
    with views_lock(root):
        if not generation_active(root, generation):
            print(
                f"{root}: {generation} is no longer the run of its seed label; {points / CURRENT} stays"
            )
            return False
        table = _read(place / "points.json")
        if not table or complete_points(root, generation, pieces) != list(table):
            return False
        across = place / "analysis"
        for parts, node in _table_links(root, generation):
            if not (place.joinpath(*parts).is_symlink() and place.joinpath(*parts).resolve() == node.resolve()):
                nodes.link(place.joinpath(*parts), node)
        if analysed:
            states = [_state(_analysis_view(place, name)) for name in table]
            # the points side by side are those the points link, analysis by analysis
            whole = (
                not side_by_side
                or len(table) == 1
                or _across_matches(across, zip(table, _analyses(root, generation, table)))
            )
            if states != ["done"] * len(table) or not whole:
                return False
        with_analysis = _table_with_analysis(place, table)
        if with_analysis != table:
            # The analysis nodes are there: the table of the generation names
            # them, a node of its own, as it is when a point is analysed.
            nodes.link(place / "points.json", _table_node(root, with_analysis) / "points.json")
        _publish_views(root, place, table)
    print(
        f"{root}: results published in {root / 'points' if DEFAULT not in table else root}"
    )
    return True


def _publish_views(root, place, table) -> None:
    """Prepare fixed links before the switch. Remove only links we own
    afterwards, including any left dangling by interrupted cleanup."""
    views = root / VIEWS
    current = views / CURRENT
    names = {"points.json"}
    field = root / "field"
    field_store = not field.is_symlink() and (field / "nodes").is_dir()
    if DEFAULT in table:
        names.update(
            piece for piece in table[DEFAULT]["nodes"] if (place / piece).is_dir()
        )
        # A standalone bench can own the shared field store. Its field/
        # directory must stay in place, including the independent field scan.
        if (
            "field" in names
            and field_store
            and (place / "field").resolve().parent == field.resolve() / "nodes"
        ):
            names.remove("field")
            if (place / "field" / "plots").is_dir():
                names.add("field/plots")
    else:
        for name in table:
            (place / "points" / name).mkdir(parents=True, exist_ok=True)
        names.add("points")
    if (place / "analysis").is_dir():
        names.add("analysis")

    for name in names | {"analysis"}:
        path = root / name
        if (
            name not in ("points", "points.json")
            and os.path.lexists(path)
            and not path.is_symlink()
        ):
            raise FileExistsError(
                f"{path} is not a link: move it away before publishing"
            )
    _hold_older_layout(root)
    before = os.readlink(current) if current.is_symlink() else None
    if before and (Path(before).name != before or before == ".."):
        raise ValueError(f"{current}: invalid generation {before!r}")
    added: list[Path] = []
    try:
        for name in sorted(names):
            link = root / name
            fixed = os.path.relpath(current / name, link.parent)
            if link.is_symlink() and os.readlink(link) == fixed:
                continue
            if os.path.lexists(link):
                raise FileExistsError(
                    f"{link} is not a result link: move it away before publishing"
                )
            _swap(link, fixed)
            added.append(link)
        if before != place.name:
            if before and before.startswith("."):
                pointer = views / f".{_tag_of(before)}"
                if pointer.is_symlink() and os.readlink(pointer) == before:
                    pointer.unlink()  # a late job can never republish this run
            _swap(current, place.name)
    except BaseException:
        for link in added:
            link.unlink(missing_ok=True)
        raise
    candidates = [link for link in root.iterdir() if not link.name.startswith(".")]
    if field_store:
        candidates.append(field / "plots")
    for link in candidates:
        relative = str(link.relative_to(root))
        if (
            relative not in names
            and link.is_symlink()
            and os.readlink(link) == os.path.relpath(current / relative, link.parent)
        ):
            link.unlink()
    if before and before != place.name and before.startswith("."):
        _retire(views, before)


def _table_with_analysis(place, table) -> dict:
    """`table`, the points.json of the view in `place`, with the
    analysis node of each point that has one: the table names the node of
    every stage, the analysis of a point too."""
    rows = {}
    for name, row in table.items():
        view = _analysis_view(place, name)
        if not view.is_symlink():
            rows[name] = row
        else:
            rows[name] = {**row, "nodes": {**row["nodes"], "analysis": view.resolve().name}}
    return rows


def _hold_older_layout(root) -> None:
    """Keep the old table and analysis readable until the first switch.
    Archive an old points directory at the same depth so its relative
    links, seed history and any user files survive the migration."""
    views = root / VIEWS
    current = views / CURRENT
    holder = views / "older_layout"
    if current.is_symlink() and os.readlink(current) != holder.name:
        return
    table, analysis, scan = root / "points.json", root / "analysis", root / "points"
    if not (table.is_file() or analysis.is_symlink() or scan.is_dir()):
        return
    holder.mkdir(exist_ok=True)
    if not current.is_symlink():
        if table.is_file():
            part = holder / f".points.json.{secrets.token_hex(4)}.part"
            try:
                shutil.copyfile(table, part)
                os.replace(part, holder / "points.json")
            finally:
                part.unlink(missing_ok=True)
        if analysis.is_symlink() and analysis.exists():
            nodes.link(holder / "analysis", analysis.resolve())
        _swap(current, holder.name)
    for link in (table, analysis):
        fixed = os.path.join(VIEWS, CURRENT, link.name)
        if os.path.lexists(link) and not (
            link.is_symlink() and os.readlink(link) == fixed
        ):
            _swap(link, fixed)
    if scan.is_dir() and not scan.is_symlink():
        saved = root / f".points.{secrets.token_hex(6)}"
        _swap(holder / "points", os.path.relpath(saved, holder))
        scan.rename(saved)
        try:
            _swap(scan, os.path.join(VIEWS, CURRENT, "points"))
        except BaseException:
            saved.rename(scan)
            (holder / "points").unlink()
            raise
        print(f"{scan}: archived the previous points directory at {saved}")


def _table_links(root, generation, job=None) -> list:
    """(path inside the generation, node) for each node of a job that the
    table of `generation` lists and that is there: a point whose slices
    other points of the run made, as a point of two devices whose slices
    are made by the points of each, gets them when they are done."""
    links = []
    for name, row in _table(root, generation).items():
        if job is not None and name != job[0]:
            continue
        for piece, listed in row["nodes"].items():
            if isinstance(listed, str):
                continue  # a shared slice: linked when the table is written
            for index, node in enumerate(listed):
                if job is not None and index != job[1]:
                    continue
                place = nodes.node_dir(root, stage_of(piece), node)
                if (place / "node.json").is_file():
                    links.append((_job_parts(name, piece, index, len(listed)), place))
    return links


def _state(node) -> str | None:
    return nodes.read(node).get("state") if (Path(node) / "node.json").is_file() else None


def _inputs(node) -> dict:
    return nodes.read(node).get("inputs", {}) if (Path(node) / "node.json").is_file() else {}


def _retire(points, generation) -> None:
    """The generation no longer published: its label's pointer
    to it goes, and so does the generation itself when it is of a run
    without --seed. Its links only go; the nodes stay."""
    tag = _tag_of(generation)
    pointer = points / f".{tag}"
    if pointer.is_symlink() and os.readlink(pointer) == generation:
        pointer.unlink()
    if not tag.startswith("seed_") and (points / generation).is_dir():
        shutil.rmtree(points / generation)


def _job_seeds(workflow, record, count) -> dict:
    """Plaintext deterministic integer seeds actually used by each job (and each
    non-shared slice for sliced workflows), recorded in run.json."""
    if not workflow.slices:
        if "axes" not in record:
            raise ValueError("run record missing parameter-tree axes")
        axes = record["axes"]
        return {str(i): nodes.job_seed(record["seed"], i, axes) for i in range(count)}
    return {
        str(i): {
            piece.name: nodes.slice_seed(
                record["seed"], i, piece.name, record["slices"][piece.name]["axes"]
            )
            for piece in workflow.slices
            if not piece.shared
        }
        for i in range(count)
    }


def _unfinished_indices(workflow, record, folder: Path, left: list[int], names: str) -> list[int]:
    """Re-check completion marks for `left` right before submission/start so
    jobs that finished after planning (and removed `.submitted`) are skipped.
    Unsliced `seeds=False` workflows (e.g. `raser field`) are never skipped on
    `job_<i>.done` because reruns intentionally reuse the same folder."""
    if not left:
        return left
    if workflow.slices:
        requested = [name for name in names.split(",") if name]
        if not requested:
            return left
        fresh_stale = _stale_done(workflow, record, folder, left)
        return [
            i
            for i in left
            if any(
                i in fresh_stale.get(piece_name, ())
                or not slices.mark(folder, i, piece_name).exists()
                for piece_name in requested
            )
        ]
    if workflow.seeds:
        return [i for i in left if not _done(folder, i).exists()]
    return left


def _stale_done(workflow, record, folder: Path, jobs) -> dict[str, set[int]]:
    """Slice marks in `folder` whose recorded node ID disagrees with the
    planned node of `record`, propagated to downstream slices."""
    if not workflow.slices or not (folder / "batch").is_dir():
        return {}
    stale: dict[str, set[int]] = {}
    for index in jobs:
        try:
            planned = job_nodes(workflow, record, index)
        except (KeyError, TypeError, ValueError):
            continue
        bad: set[int] = set()
        for k, piece in enumerate(workflow.slices):
            if piece.name not in planned:
                continue
            done_path = slices.mark(folder, index, piece.name)
            if not done_path.exists():
                continue
            try:
                recorded = json.loads(done_path.read_text() or "{}").get("node")
            except (OSError, ValueError):
                continue
            if recorded is not None and recorded != planned[piece.name][1]:
                bad.add(k)
        if not bad:
            continue
        for k, piece in enumerate(workflow.slices):
            if k in bad or bool(slices.upstream(workflow.slices, k) & bad):
                stale.setdefault(piece.name, set()).add(index)
    return stale


def job_nodes(workflow, record, index, *, recorded_version: bool = False) -> dict:
    """slice -> (its inputs, its node) for job `index` of the run of `record`,
    for the slices the experiment holds itself. The inputs of a slice: the
    options and files it reads, the stamps of the shared slices it reads, the
    nodes of the slices it reads, and its seed. With `recorded_version`, use
    the slice version saved in `record` rather than the installed code's."""
    names = [piece.name for piece in workflow.slices]
    found: dict = {}
    for k, piece in enumerate(workflow.slices):
        if piece.shared:
            continue
        reads = record["slices"][piece.name]
        needs = piece.needs if piece.needs is not None else names[max(k - 1, 0) : k]
        upstream = {name: found[name][1] for name in needs if name in found}
        inputs = {
            "slice": piece.name,
            "settings": reads["options"],
            "components": reads["files"],
            "upstream": {**reads.get("shared", {}), **upstream},
        }
        if "settings" in record:
            inputs["command_line"] = record["settings"]
        version = reads.get("version", 0) if recorded_version else piece.version
        if version > 0:
            inputs["version"] = version
        if not workflow.seeds:
            inputs["job"] = index
        else:
            if "axes" not in reads:
                raise ValueError(f"slice {piece.name!r} missing parameter-tree axes in run record")
            inputs["seed"] = nodes.slice_seed(record["seed"], index, piece.name, reads["axes"])
        if piece.extra_inputs:
            inputs.update(piece.extra_inputs(
                reads["files"], record.get("seed"), index, reads if recorded_version else None
            ))
        found[piece.name] = (inputs, nodes.node_of(inputs))
    return found


def _what_a_job_reads(record) -> str:
    """The part of a run.json that a job runs by, without what the command
    keeps there for itself: what the jobs asked for, and how to start it again."""
    return json.dumps(
        {
            key: value
            for key, value in record.items()
            if key not in ("jobs", "job_seeds", "command", "cwd", "generation", "publish", "run_id", "waiting", "analysis")
        },
        sort_keys=True,
    )


# The line a job of slices prints when it ran them all; a log without it is
# of a job that failed, or that runs.
JOB_ENDED = "raser: the job ran its slices"


def _slice_folders(workflow, record, folder) -> dict[str, Path]:
    """The seed folder of each slice: the one of this run in the point that holds it."""
    root = experiment_of(folder, workflow.seeds)
    label = folder.name if workflow.seeds else ""
    return {name: run_folder(root, point, label) for name, point in record["held_in"].items()}


def _submitted(folder, index, name, generation) -> Path:
    """The record that a job starting at slice `name` was submitted to the
    cluster for `generation`, a folder name in .views/, so one part of a path."""
    tail = "" if generation is None else f".{generation}"
    return Path(folder) / "batch" / f"{name}_{index}{tail}.submitted"


def _submitted_index(folder, generation, *, clean_foreign: bool = False) -> dict[int, list[tuple[str, Path]]]:
    """Scan `folder/batch` once for `.submitted` files matching `generation`,
    grouped by job index as `(slice_prefix, path)` pairs. With `clean_foreign`
    and a non-None `generation`, unlinks other-generation `.submitted` files
    in the same single directory pass."""
    batch = Path(folder) / "batch"
    by_index: dict[int, list[tuple[str, Path]]] = {}
    if not batch.is_dir():
        return by_index
    suffix = ".submitted" if generation is None else f".{generation}.submitted"
    with os.scandir(batch) as entries:
        names = sorted(entry.name for entry in entries if entry.name.endswith(".submitted"))
    for fname in names:
        if not fname.endswith(suffix):
            if clean_foreign and generation is not None:
                print(f"{folder}: {fname} was submitted for another run: its job is submitted again")
                (batch / fname).unlink(missing_ok=True)
            continue
        stem = fname[: -len(suffix)]
        prefix, sep, idx_text = stem.rpartition("_")
        if not sep or not prefix or not idx_text.isdigit():
            continue
        by_index.setdefault(int(idx_text), []).append((prefix, batch / fname))
    return by_index


def _submitted_from_index(
    candidates: list[tuple[str, Path]],
    names,
    generation,
    parsed_cache: dict[Path, dict | None] | None = None,
) -> tuple[list[tuple[Path, dict]], bool]:
    """Filter indexed `(prefix, path)` records for one job index to those
    covering any slice in `names`, reading each record at most once when
    `parsed_cache` is shared across slices."""
    wanted = set(names)
    found: list[tuple[Path, dict]] = []
    gone = False
    for prefix, path in candidates:
        if parsed_cache is not None and path in parsed_cache:
            saved = parsed_cache[path]
        else:
            if not path.is_file():
                gone = True
                if parsed_cache is not None:
                    parsed_cache[path] = None
                continue
            try:
                saved = json.loads(path.read_text())
            except FileNotFoundError:
                gone = True
                if parsed_cache is not None:
                    parsed_cache[path] = None
                continue
            if parsed_cache is not None:
                parsed_cache[path] = saved
        if saved is None:
            continue
        if generation is None and (saved.get("generation") is not None or saved.get("run_id") is not None):
            continue
        covered = saved.get("slices")
        if isinstance(covered, list):
            if wanted.isdisjoint(covered):
                continue
        elif prefix not in wanted:
            continue
        found.append((path, saved))
    return found, gone


def _submitted_records(folder, index, names, generation) -> tuple[list[tuple[Path, dict]], bool]:
    """The submission records of `folder` for job `index` in `generation`
    that cover any slice in `names`, paired with their parsed JSON; also
    whether a candidate record disappeared while being read."""
    return _submitted_from_index(_submitted_index(folder, generation).get(index, []), names, generation)


def _has_submitted_attempt(path: Path, attempt: str) -> bool:
    try:
        saved = json.loads(path.read_text())
    except FileNotFoundError:
        return False
    return isinstance(saved, dict) and saved.get("attempt") == attempt


def _clear_submitted_attempt(folder, index, first_slice, tag, attempt: str) -> None:
    path = _submitted(folder, index, first_slice, tag)
    try:
        with _submitted_lock(folder, tag):
            if _has_submitted_attempt(path, attempt):
                path.unlink(missing_ok=True)
    except (OSError, ValueError) as cleanup_err:
        print(
            f"{folder}: job {index}: failed to remove temporary submission intent "
            f"{path}: {cleanup_err}",
            file=sys.stderr,
        )


def _note_submitted(
    folder,
    index,
    names,
    job,
    generation,
    run_id=None,
    *,
    status: str | None = None,
    attempt: str | None = None,
) -> None:
    """Record once that a job was submitted for its slices `names`: what the
    scheduler named it, when, which slices it covers, and for which generation
    or run_id. A job queued for the host has no name yet: nothing is recorded,
    and nothing starts the command again for it. When `status == "unknown"`,
    an ambiguous or in-flight submission is persisted (with any partial job ID
    or None) so subsequent cluster resumes or reruns never silently duplicate-submit it."""
    if not names or (job is None and status != "unknown"):
        return
    payload: dict[str, object] = {
        "job": job,
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "generation": generation,
        "slices": list(names),
    }
    if status == "unknown":
        payload["status"] = "unknown"
    if attempt is not None:
        payload["attempt"] = attempt
    try:
        recorded_scheduler = scheduler.resolve_scheduler()
    except ValueError:
        recorded_scheduler = None
    if recorded_scheduler is not None:
        payload["scheduler"] = recorded_scheduler
    if run_id is not None:
        payload["run_id"] = run_id
    text = json.dumps(payload) + "\n"
    tag = generation or run_id
    # One file per submission (keyed by its first slice so disjoint partial
    # submissions keep separate records), written beside it and swapped whole.
    path = _submitted(folder, index, names[0], tag)
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(f"{path.name}.{os.getpid()}.part")
    try:
        part.write_text(text)
        os.replace(part, path)
    except BaseException:
        part.unlink(missing_ok=True)
        raise


def _not_submitted(
    folder,
    left,
    names,
    generation,
    locked=True,
    *,
    live_cache: dict[str, scheduler.LiveJobs | None] | None = None,
    is_done: Callable[[int], bool] | None = None,
) -> list[int]:
    """The jobs of `left` to submit: not those already submitted for a slice
    they would run in `generation`. The command of a generation, holding
    the folder, removes the records of the others and the old ones without
    one: their jobs are submitted again; when the folder lock could not be
    taken, other generations' records are left alone so a newer run's are
    never removed concurrently. A record that goes while it is
    read is of a job that ended: not submitted this time. On the login node the scheduler is asked once per pass:
    one it no more holds failed, its record goes and it is submitted
    again; one it cannot be asked about stays as it is. A job on the cluster
    that starts the command again does not ask it."""
    on_cluster = bool(os.environ.get("RASER_CLUSTER_JOB"))
    by_index = _submitted_index(folder, generation, clean_foreign=bool(generation is not None and locked))
    cache = {} if live_cache is None else live_cache
    # Eagerly read every candidate record in this folder before any scheduler query
    # so every record checked against a fresh snapshot existed before the query ran.
    entries = [
        (index, *_submitted_from_index(by_index.get(index, []), names, generation))
        for index in left
    ]
    snapshot_fresh = False
    kept, gone, unknown = [], [], []
    for index, records, disappeared in entries:
        if disappeared and not records:
            print(f"{folder}: job {index}: its record went while it was read; not submitted this time")
            gone.append(index)
            continue
        if not records:
            kept.append(index)
            continue
        unknown_records = [
            (path, saved)
            for path, saved in records
            if saved.get("status") == "unknown" or saved.get("job") is None
        ]
        if unknown_records:
            for path, saved in unknown_records:
                job = saved.get("job")
                label = f"job {index} ({job})" if job is not None else f"job {index}"
                print(
                    f"{folder}: {label}: previous submission status is unknown; "
                    f"left as it is (check the cluster queue and remove {path} "
                    "only if neither queued nor running and the slices are not done)"
                )
            unknown.append(index)
            continue
        if on_cluster:
            continue
        if "live" not in cache:
            cache["live"] = scheduler.alive_jobs()
            snapshot_fresh = True
        live = cache["live"]
        alive_any = False
        uncertain_any = False
        dead_records: list[tuple[Path, str]] = []
        for path, saved in records:
            job = saved["job"]
            recorded_scheduler = saved.get("scheduler")
            state = (
                None
                if live is None
                else live.status(job, recorded_scheduler=recorded_scheduler)
            )
            # Never declare a record dead from a snapshot taken before this folder's
            # records were read (protects lockless concurrent submissions across points).
            if state is False and not snapshot_fresh:
                cache["live"] = scheduler.alive_jobs()
                snapshot_fresh = True
                live = cache["live"]
                state = (
                    None
                    if live is None
                    else live.status(job, recorded_scheduler=recorded_scheduler)
                )
            if state is False:
                dead_records.append((path, job))
            elif state is None:
                print(f"{folder}: job {index} ({job}): the scheduler cannot be asked; left as it is")
                uncertain_any = True
            else:
                alive_any = True
        if dead_records and not locked:
            # Without the folder lock, another submitter can replace a record at any moment
            # before unlink(), so never delete or auto-resubmit on a negative query result.
            for path, job in dead_records:
                print(
                    f"{folder}: job {index} ({job}) is no more on the cluster, "
                    f"but the folder is not locked; left as it is "
                    f"(remove {path} manually after confirming no concurrent submission)"
                )
            uncertain_any = True
            dead_records = []
        will_resubmit = bool(dead_records) and not alive_any and not uncertain_any
        done_during_query = will_resubmit and is_done is not None and is_done(index)
        for path, job in dead_records:
            if done_during_query:
                path.unlink(missing_ok=True)
                continue
            if will_resubmit:
                print(f"{folder}: job {index} ({job}) is no more on the cluster: it failed and is submitted again")
            else:
                print(f"{folder}: job {index} ({job}) is no more on the cluster; removing stale record")
            path.unlink(missing_ok=True)
        if will_resubmit:
            kept.append(index)
    if already := sorted(set(left) - set(kept) - set(gone) - set(unknown)):
        print(f"{folder}: jobs {already} are submitted already")
    return kept


def _same_run(current, record) -> bool:
    return current.get("generation") == record.get("generation") and current.get("run_id") == record.get("run_id")


def _taken_over(folder, record, current) -> None:
    print(
        f"{folder}: {record.get('generation') or record.get('run_id')} is no longer the run there "
        f"({current.get('generation') or current.get('run_id')} is): the job starts no command"
    )


def _start_again(workflow, record, folder, progress) -> bool:
    """On the cluster, after a job that wrote a mark it had not: the command
    of the run again, in the same seed folder, so that the jobs that wait
    for this one are submitted. As many starts deep as the chain has slices,
    no more. Returns whether this experiment's own command restarted cleanly."""
    if not os.environ.get("RASER_CLUSTER_JOB") or not progress:
        return False
    depth = int(os.environ.get("RASER_RESUBMIT_DEPTH", "0"))
    # The commands that wait for this job, as for a field others share; what
    # they start counts its own depth from here.
    current = _read(folder / "run.json")
    if not _same_run(current, record):
        _taken_over(folder, record, current)
        return False
    for entry in current.get("waiting", []):
        words = _resume_words(entry["command"], entry["seed_folder"], entry.get("generation"))
        if "generation" not in entry:
            # written by an older version: started again, it would make a new generation
            print(f"not starting raser {' '.join(words)}: it waits from before the generations of the views; run it again")
        elif depth >= _WAITING_DEPTH:
            print(f"not starting raser {' '.join(words)}: {depth} starts deep")
        else:
            overrides = {
                key: entry[field]
                for field, key in (
                    ("call_path", "RASER_CALL_PATH"),
                    ("component_path", "RASER_COMPONENT_PATH"),
                )
                if field in entry
            }
            if isinstance(entry.get("scheduler_env"), dict):
                overrides.update(entry["scheduler_env"])
            if _run_again(words, entry["cwd"], depth, entry.get("project"), env_overrides=overrides or None):
                with _record_lock(folder):
                    link = folder / "run.json"
                    dest = link.resolve() if link.is_symlink() else link
                    done = _read(dest)
                    if not _same_run(done, record):
                        _taken_over(folder, record, done)
                        return False
                    done["waiting"] = [other for other in done.get("waiting", []) if other != entry]
                    _write(dest, done)
    # Its own command, for the jobs of the run that wait for this one; a job
    # of a workflow without slices or without dependent points leaves none waiting.
    if not workflow.slices or not record.get("command"):
        return False
    if depth >= len(workflow.slices):
        print(f"not starting the command again: {depth} starts deep, as many as the slices of the chain")
        return False
    return _run_again(
        _resume_words(record["command"], folder.name if workflow.seeds else None, record.get("generation")),
        record["cwd"],
        depth,
        os.environ.get("RASER_PROJECT_PATH"),
    )


def _resume_words(command, seed_folder, generation) -> list[str]:
    """The words that start `command` again in its seed folder and in the
    generation of the views of its run."""
    return [
        *command,
        *(["--seed-folder", seed_folder] if seed_folder else []),
        *(["--generation", generation] if generation else []),
    ]


def waited_for_by(record) -> list[str]:
    """A line for each command that waits for the jobs of `record`."""
    return [
        f"  waited for by: (in {entry['cwd']}) raser "
        + " ".join(_resume_words(entry["command"], entry["seed_folder"], entry.get("generation")))
        for entry in record.get("waiting", [])
    ]


def _run_again(words, cwd, depth, project, env_overrides=None) -> bool:
    """Start `raser <words>` in `cwd` one start deeper, in `project`; whether
    it started. The command runs in the project and workspace it was made in,
    not in those this job runs in; no project or component path, its
    environment holds none."""
    print("starting the command again: raser " + " ".join(words))
    environment = {**os.environ, "RASER_RESUBMIT_DEPTH": str(depth + 1)}
    if project is None:
        environment.pop("RASER_PROJECT_PATH", None)
    else:
        environment["RASER_PROJECT_PATH"] = str(project)
    for key, value in (env_overrides or {}).items():
        if value is None:
            environment.pop(key, None)
        else:
            environment[key] = str(value)
    # Another job that ended at the same time may hold the folders: try again a few times.
    for attempt in range(_STARTS):
        if attempt:
            time.sleep(_PAUSE)
        started = subprocess.run([sys.executable, "-m", "raser.cli.raser", *words], cwd=cwd, env=environment, check=False)
        code = getattr(started, "returncode", 0)
        if code == 0:
            return True
        if code == scheduler.SUBMISSION_STATUS_UNKNOWN_EXIT:
            print(
                "not starting the command again: cluster submission status is unknown; "
                "check the cluster queue before running the command again"
            )
            return False
    print(f"the command did not start again in {_STARTS} tries: give it again when the jobs it waits for are done")
    return False


_STARTS, _PAUSE = 4, 30  # tries to start a command again on the cluster, and seconds between
_WAITING_DEPTH = 8  # the most starts deep a job starts the commands that wait for it


def _without_seed_folder(argv) -> list[str]:
    """The words of a command without --seed-folder, --generation and --run-id and their values."""
    words, skip = [], False
    for word in argv:
        if skip:
            skip = False
        elif word in ("--seed-folder", "--generation", "--run-id"):
            skip = True
        elif not word.startswith(("--seed-folder=", "--generation=", "--run-id=")):
            words.append(word)
    return words


def _seed_of(root, label) -> int:
    """The seed of the seed folder `label` of the experiment in `root`, from
    the run.json of one of its points."""
    for path in sorted((Path(root) / RUNS).glob(f"*/{label}/run.json")):
        return int(json.loads(path.read_text())["seed"])
    raise ValueError(f"{root}: no seed folder {label} to go on in")


def _done(folder, index) -> Path:
    return slices.mark(folder, index)


def _label(key, names, workflow=None) -> str:
    """A scanned option in the name of a folder: the name the config gives it,
    else the key of a setting without its section, else the last two steps of
    an address into a file, else the option itself."""
    if workflow is not None and workflow.sections and key in workflow.keys:
        return names.get(key) or key.split(".", 1)[1]
    return names.get(key) or ".".join(key.split(".")[-2:])


def in_file(workflow, key) -> str:
    """Where the key `key`, no setting of the experiment, sits in the files
    of a run: <kind of file>.<keys down to it>. In an experiment written in
    sections the key is <section>.<slot>.<keys>, of a slot of Workflow.slots."""
    for slot, kind in workflow.slots.items():
        if key.startswith(slot + "."):
            return kind + key[len(slot) :]
    if workflow.sections:
        raise ValueError(
            f"{key}: no such setting. The settings are {', '.join(workflow.keys)}; "
            f"a key inside a component is <section>.<slot>.<key>, with the slots {', '.join(workflow.slots) or 'none'}"
        )
    return key


_NOT_IN_FILES = object()


def _value_at(held, steps):
    """The value at the keys `steps` in `held`, or _NOT_IN_FILES when a step
    is not there."""
    for step in steps:
        if not isinstance(held, dict) or step not in held:
            return _NOT_IN_FILES
        held = held[step]
    return held


def _value_in_files(files, workflow, address):
    """The value of an address in the files of a run, or _NOT_IN_FILES. An
    address under an open block is looked for in the block of its file first,
    then in the file the block derives."""
    steps = address.split(".")
    if steps[0] in workflow.accessors:
        kind = steps[0]
        if kind not in files:
            return _NOT_IN_FILES
        get_value, _ = workflow.accessors[kind]
        try:
            return get_value(files[kind], steps[1:], address)
        except (KeyError, ValueError):
            return _NOT_IN_FILES
    block = next((block for block in workflow.open_blocks if address.startswith(block + ".")), None)
    if block is None:
        return _value_at(files, steps)
    kind, *inside = block.split(".")
    rest = address[len(block) + 1 :].split(".")
    value = _value_at(files.get(kind), [*inside, *rest])
    if value is not _NOT_IN_FILES:
        return value
    return _value_at(files.get(inside[-1]), rest)


def _held_lists(workflow, kwargs, fixed, keys) -> set[str]:
    """The addresses in `keys`, keys inside a component, whose value in the
    files of the run is a list. The files are read with what is given into
    them but the lists, so that a source named in the source block of the
    g4setup is the file looked in."""
    inside = [key for key in keys if "." in key and key not in workflow.keys]
    if not inside:
        return set()
    options = {key: value for key, value in fixed.items() if not (key in inside and isinstance(value, list))}
    # A null option names no file of the run: the error for it is told where it
    # was told before, by the point itself.
    left_out = {key for key, value in options.items() if value is None}
    files = _point(workflow, kwargs, options, left_out=left_out)[1]
    return {key for key in inside if isinstance(_value_in_files(files, workflow, in_file(workflow, key)), list)}


def _held_list(key) -> ValueError:
    """The error of a list given to a key whose component file holds a list."""
    return ValueError(
        f"{key} holds a list in its component file: a list given to it in config.json "
        "is not taken; to change it, copy the component file into the project and change it there"
    )


def flat(workflow, options, stage) -> dict:
    """The options as a slice of `stage` reads them: the settings of the
    sections under their bare names, those of its own section over the
    others, so that deposit.plots and current.plots are each "plots" to
    their stage. Without sections, the options as they are."""
    if not workflow.sections:
        return options
    seen = dict(options)
    ordered = sorted((key for key in workflow.keys if key in options), key=lambda key: key.split(".")[0] == stage)
    for key in ordered:
        seen[key.split(".", 1)[1]] = options[key]
    return seen


def _leaves(held, path=()):
    """(keys down to it, value) of every value in the nested objects `held`."""
    for key, value in held.items():
        if isinstance(value, dict):
            yield from _leaves(value, (*path, key))
        else:
            yield ".".join((*path, key)), value


def read_config(workflow, root) -> dict:
    """config.json of the experiment in `root`, {} when there is none. For
    an experiment written in sections, its settings as "set": address ->
    value, and as "scan": address -> values those of the sections that are
    scanned (Workflow.scanned) whose value is a list. A setting that is not
    there is null, but for an optional one (Workflow.optional), which is
    then not there; nothing but its settings is in a section, and an
    internal one (Workflow.internal) is none of them. A section of
    SECTIONS in which the experiment has no setting, no key and no slot, is
    an empty object or left out. A slot may hold an object: its
    "name" is the component, its other keys are keys inside the file, each
    value of an object a key of its own but under Workflow.whole_keys."""
    raw = _read(Path(root) / "config.json")
    if not raw:
        return raw
    path = Path(root) / "config.json"
    if not workflow.sections:
        if "same_seeds" in raw:
            raise ValueError(
                f"{path}: same_seeds is no longer a config.json key (remove it from config.json); "
                "upstream stages that do not read a scan share their node automatically, and branched stages draw independent seeds"
            )
        return raw
    sections = tuple(dict.fromkeys((*SECTIONS, *workflow.sections)))
    known = {"workflow", "device", "names", *sections}
    if unknown := sorted(set(raw) - known):
        raise ValueError(
            f"{path}: no {', '.join(unknown)} in a config.json; it holds workflow, device, the sections "
            f"{', '.join(sections)} and names"
        )
    configured = {address.split(".", 1)[0] for address in (*workflow.keys, *workflow.slots)}
    for section in sections:
        if section not in configured and section in raw and raw[section] != {}:
            raise ValueError(
                f"{path}: {workflow.name} has no settings for {section}; "
                f"{section} in config.json must be an empty object {{}}"
            )
    settings: dict = {}
    scan: dict = {}

    def take(address, value, section) -> None:
        (scan if isinstance(value, list) and section in workflow.scanned else settings)[address] = value

    for section in workflow.sections:
        held = raw.get(section, {})
        if not isinstance(held, dict):
            raise ValueError(f"{path}: {section} is a section, an object of its settings")
        for key, value in held.items():
            address = f"{section}.{key}"
            if address in workflow.slots and isinstance(value, dict):
                inside = dict(value)
                # Empty objects disappear when the slot is flattened into leaves.
                if address == "field.device" and "srh_lifetime" in inside:
                    axes = inside["srh_lifetime"]
                    if (
                        not isinstance(axes, dict)
                        or not axes
                        or any(isinstance(v, dict) for v in axes.values())
                    ):
                        raise ValueError(
                            f"{path}: {address}.srh_lifetime requires tau_n or tau_p in seconds"
                        )
                if address in workflow.keys:
                    if "name" not in inside:
                        raise ValueError(f"{path}: {address} is an object without the name of its component")
                    component_name = inside.pop("name")
                    if isinstance(component_name, list) and inside:
                        raise ValueError(
                            f"{path}: {address} cannot scan component names while overriding keys inside the object"
                        )
                    take(address, component_name, section)
                for key_inside in [key_inside for key_inside in inside if f"{address}.{key_inside}" in workflow.whole_keys]:
                    take(f"{address}.{key_inside}", inside.pop(key_inside), section)
                for below, leaf in _leaves(inside):
                    take(f"{address}.{below}", leaf, section)
            elif address in workflow.keys and address not in workflow.internal:
                take(address, value, section)
            else:
                mine = [
                    name.split(".", 1)[1]
                    for name in workflow.keys
                    if name.startswith(section + ".") and name not in workflow.internal
                ]
                raise ValueError(f"{path}: no {address}; the settings of {section} are {', '.join(mine) or 'none'}")
    # A setting only this experiment has is written like the others: a
    # missing one is not a null that a stage may tell, but a config at fault.
    written = {*settings, *scan}
    if missing := [key for key in workflow.own_keys if key not in written]:
        raise ValueError(
            f"{path}: no {', '.join(missing)}: the settings only this experiment has are written in its "
            "config.json, like the settings of its stages"
        )
    # A setting that is not written is null: the stage that needs a value of it tells.
    settings = {**{key: None for key in workflow.keys if key not in scan and key not in workflow.optional}, **settings}
    return {**{key: raw[key] for key in raw if key not in sections}, "set": settings, "scan": scan}


def _inside_slot(workflow, key) -> bool:
    """Whether the setting `key` is a key inside the file of a slot, such as
    deposit.g4setup.source in the g4setup."""
    return key in workflow.keys and any(key.startswith(slot + ".") for slot in workflow.slots)


def written_config(workflow, config) -> dict:
    """`config` as config.json holds it: for an experiment written in
    sections, every section of SECTIONS in that order, each with every
    setting of it, null where none is set and the list of its values where
    it is scanned, an empty object where the experiment has none; an
    optional setting only when it is there. A key inside the file of a slot
    is in the object of the slot, beside its name."""
    if not workflow.sections:
        return config
    values = {**config.get("set", {}), **config.get("scan", {})}
    out = {key: config[key] for key in ("workflow", "device") if key in config}
    for section in dict.fromkeys((*SECTIONS, *workflow.sections)):
        out[section] = {
            key.split(".", 1)[1]: values.get(key)
            for key in workflow.keys
            if key.startswith(section + ".")
            and not _inside_slot(workflow, key)
            and (key in values or key not in workflow.optional)
        }
    for address, value in values.items():
        inside = _inside_slot(workflow, address)
        if address in workflow.keys and not (inside and value is not None):
            continue
        slot = next(slot for slot in workflow.slots if address.startswith(slot + "."))
        section, name = slot.split(".", 1)
        held = out[section].get(name)
        if not isinstance(held, dict):
            if isinstance(held, list):
                raise ValueError(f"{address}: {slot} is scanned; a key inside it belongs to one component")
            held = out[section][name] = {"name": held} if slot in workflow.keys else {}
        *steps, last = address[len(slot) + 1 :].split(".")
        for step in steps:
            below = held.setdefault(step, {})
            if isinstance(below, str):
                below = held[step] = {"name": below}
            held = below
        if isinstance(value, str) and isinstance(held.get(last), dict):
            held[last]["name"] = value
        else:
            held[last] = value
    out["names"] = config.get("names", {})
    return out


def _one_of_each_group(groups, layer, where) -> bool:
    """Whether `layer` gives a key of the one group in `groups`; two keys of
    a group in it are an error that names them and `where` they are."""
    gives = False
    for group in groups:
        present = [key for key in group if layer.get(key) is not None]
        if len(present) > 1:
            raise ValueError(f"{present[0]} and {present[1]} are given at once in {where}; give one of them")
        gives = gives or bool(present)
    return gives


# The text a value names a folder with may hold only these.
_FOLDER_TEXT = re.compile(r"[A-Za-z0-9._+-]+")


def _check_folder_names(key, values) -> None:
    """Refuse values of `key` that cannot name a folder, as an expression,
    and two values that would name the same folder, as beam/muon and
    other/muon. What is scanned is a number or a short name; an expression,
    as a doping profile, becomes a parameter with a name in its file, and
    that number is scanned."""
    seen: dict[str, object] = {}
    for value in values:
        text = _text(value)
        if not _FOLDER_TEXT.fullmatch(text):
            raise ValueError(
                f"{key} = {value!r}: the folder of this value would be named {text!r}, which "
                "holds more than letters, digits and ._+-; scan a number or a short name, "
                "and give an expression such as a doping profile a parameter with a name in its file"
            )
        if text in seen and seen[text] != value:
            raise ValueError(f"{key}: {seen[text]!r} and {value!r} would both be the folder {text!r}")
        seen[text] = value


def _text(value) -> str:
    number = isinstance(value, (int, float)) and not isinstance(value, bool)
    return nodes.number_text(value) if number else str(value).rstrip("/").split("/")[-1]


def _read(path) -> dict:
    try:
        return json.loads(path.read_text()) if path.is_file() else {}
    except FileNotFoundError:  # the run folder moved between the check and the read
        return {}


def _write(path, content) -> None:
    """The file whole: written beside itself and put in its place, so that
    no command reads half of it. A write that fails leaves the file as it
    was, and nothing beside it."""
    part = path.with_name(f"{path.name}.{secrets.token_hex(4)}.part")
    try:
        part.write_text(json.dumps(content, indent=2) + "\n")
        os.replace(part, path)
    except BaseException:
        part.unlink(missing_ok=True)
        raise


def _record_tag(generation=None, run_id=None) -> str | None:
    """Identifier of a per-run record: `generation` or `run_id`."""
    tag = generation or run_id
    return tag.lstrip(".") if tag else None


def _record_path(folder, generation=None, run_id=None) -> Path:
    """Per-run record file `run.<tag>.json`, or `run.json` when untagged."""
    folder = Path(folder)
    tag = _record_tag(generation, run_id)
    return folder / (f"run.{tag}.json" if tag else "run.json")


def _read_record(folder, generation=None, run_id=None) -> dict:
    """A job reads only its own submission. Untagged commands have no such record."""
    if not (generation or run_id):
        return {}
    found = _read(_record_path(folder, generation=generation, run_id=run_id))
    if found.get("generation") != generation or found.get("run_id") != run_id:
        return {}
    return found


def _new_run_id(folder) -> str:
    """Fresh record identifier for a run without a view generation."""
    base = f"{time.strftime('%Y%m%d_%H%M%S')}_{secrets.token_hex(3)}"
    name, number = base, 1
    while _record_path(folder, run_id=name).exists():
        number += 1
        name = f"{base}_{number}"
    return name


def _write_record(folder, record, entry, active=None) -> bool:
    """Write `run.<tag>.json` of `folder` holding `record`, with `run.json`
    pointing to it; `entry`, a command that waits for the jobs of the folder,
    joins the commands listed there now. The list is read again under its lock,
    so that a job taking a command off it and this command adding one do not
    write over each other. Any stale `waiting` field in `record` is ignored so
    the on-disk list under the lock is always authoritative. When `active` is
    `(root, generation)`, nothing is written and False is returned if that
    generation is no longer active."""
    with _record_lock(folder, active[0] if active else None):
        if active is not None and not generation_active(*active):
            return False
        previous = _read(folder / "run.json")
        listed = previous.get("waiting", [])
        payload = {key: value for key, value in record.items() if key != "waiting"}
        if entry is not None:
            payload["waiting"] = listed + [entry] * (entry not in listed)
        elif listed:
            # A run that no command waits for keeps those that wait for the folder.
            payload["waiting"] = listed
        target = _record_path(folder, generation=payload.get("generation"), run_id=payload.get("run_id"))
        _write(target, payload)
        if target != folder / "run.json":
            if payload.get("run_id") and previous.get("run_id") != payload["run_id"]:
                # An old job may have finished since the command checked its lock.
                for mark in (folder / "batch").glob("job_*.done"):
                    mark.unlink(missing_ok=True)
            _swap(folder / "run.json", target.name)
        return True


def _commit() -> str:
    """The commit of the code, +dirty when files differ from it. Where there
    is no commit to read, in a package that is installed or in a source tree
    that is not a git repository, the version of the package."""
    version = f"raser {raser.__version__}"
    if REPO_ROOT is None:
        return version

    def git(*words):
        command = ["git", "-C", str(REPO_ROOT), *words]
        result = subprocess.run(command, capture_output=True, text=True)
        return result.stdout.strip() if result.returncode == 0 else None

    commit, changes = git("rev-parse", "HEAD"), git("status", "--short")
    if commit is None:
        return version
    return commit + ("" if changes == "" else "+dirty")

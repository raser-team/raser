"""The digitized waveforms slice of a signal job."""

import os

from raser.core.digitizer.job import range_from_readout_files
from raser.core.digitizer.job import write_digitized
from raser.core.digitizer.settings import DigitizerSettings
from raser.stages.files import output
from raser.stages.files import plots


def _settings(kwargs, position=None):
    """The component name, its values, and the settings for one position."""
    for key in ("sampling_rate_GSps", "full_scale_V", "offset_V"):
        if key not in kwargs:
            raise ValueError(
                f"the digitizer slice needs the key 'digitizer.{key}' in its arguments"
            )
    if "digitizer" not in kwargs.get("_files", {}):
        raise ValueError("the digitizer slice needs the component digitizer.device")
    component = str(kwargs["device"])
    values = kwargs["_files"]["digitizer"]
    # The chain also flattens options named after the shared detector device.
    # A position's override must stay local even when it has that same name.
    full_scale = kwargs.get("digitizer.full_scale_V", kwargs["full_scale_V"])
    if position is not None:
        full_scale = kwargs.get(f"{position}.full_scale_V", full_scale)
    settings = DigitizerSettings.from_component(
        component,
        values,
        kwargs["sampling_rate_GSps"],
        full_scale,
        kwargs["offset_V"],
    )
    return component, values, settings


def digitized(kwargs, position=None):
    """The output voltages of the electronics sampled and quantized by the
    digitizer component of the slot digitizer.device, whose content lifecycle
    gives as kwargs["_files"]["digitizer"] and whose name is kwargs["device"]:
    digitizer.h5, and the pictures samples_<event> (the first kwargs["plots"]
    events) and codes in plots/ of its node. The clock phase and the aperture
    jitter are drawn from kwargs["seed"], an integer; no electrode is
    digitized as noise only.

    With a position, the slice digitizer.<position> on the file of
    readout.<position>; a position that left no readout leaves no file and
    {"events": 0} with its mark.

    A missing kwargs["sampling_rate_GSps"], ["full_scale_V"] or ["offset_V"],
    or a missing content of the component, is a ValueError naming it. The range
    may be null in both ["full_scale_V"] and ["offset_V"]: then the samples of
    the node set it, and a node without a waveform leaves it unset. The optional
    kwargs["_resolved_range"] is the one range of the scan point."""
    component, _, settings = _settings(kwargs, position)
    upstream = "readout" if position is None else f"readout.{position}"
    name = "digitizer" if position is None else f"digitizer.{position}"
    if position is not None and not os.path.exists(output(kwargs, upstream)):
        return {"events": 0}
    write_digitized(
        output(kwargs, upstream),
        output(kwargs, name),
        settings,
        component,
        int(kwargs["seed"]),
        int(kwargs["plots"]),
        plots(kwargs, name),
        lambda event: [],
        resolved_range=kwargs.get("_resolved_range"),
    )
    return None


def resolve_point_range(readout_paths, kwargs, position=None):
    """The range of a scan point's position, set from its readout files.

    ``kwargs`` gives the settings shared by the jobs of the point. Returns
    None for an ideal digitizer or when ``full_scale_V`` is given in config.
    The seeds are kwargs["_seeds"] when lifecycle supplies one per file,
    otherwise kwargs["seed"] for every file."""
    _, _, settings = _settings(kwargs, position)
    if settings.ideal or settings.full_scale_V is not None:
        return None
    paths = list(readout_paths)
    seeds = kwargs.get("_seeds")
    if seeds is None:
        seeds = [int(kwargs["seed"])] * len(paths)
    return range_from_readout_files(paths, settings, seeds)


def digitized_point(job_kwargs_list, position=None):
    """Write every job of one scan point with the same range.

    When the range is null on a real digitizer, it is set once from all the
    jobs' readout files, one line is printed, and every job writes the same
    lsb_V and offset_V while keeping its own plots count. A job without a
    readout file at the position is skipped. Returns the resolved
    DigitizerRange, or None when no range had to be resolved or no job has a
    readout file."""
    jobs = list(job_kwargs_list)
    if not jobs:
        raise ValueError("there is no job to digitize")
    component, _, settings = _settings(jobs[0], position)
    for job in jobs:
        other_component, _, other = _settings(job, position)
        if other_component != component or other != settings:
            raise ValueError(
                "the jobs of a scan point must use the same digitizer settings"
            )
    upstream = "readout" if position is None else f"readout.{position}"
    if position is None:
        missing = [output(job, upstream) for job in jobs if not os.path.exists(output(job, upstream))]
        if missing:
            raise FileNotFoundError(f"missing upstream readout file: {missing[0]}")
        selected = jobs
    else:
        selected = [job for job in jobs if os.path.exists(output(job, upstream))]
        if not selected:
            return None
    resolved = resolve_point_range(
        [output(job, upstream) for job in selected],
        {**jobs[0], "_seeds": [int(job["seed"]) for job in selected]},
        position,
    )
    if resolved is not None:
        if resolved.range_from == "none":
            print("the scan point has no waveform, the range stays unset")
        else:
            print(
                f"the scan point: range from the waveforms: {resolved.lower_V:.4g} V to "
                f"{resolved.upper_V:.4g} V; {resolved.beyond} of {resolved.events_seen} "
                "events go beyond it"
            )
    for job in selected:
        digitized({**job, "_resolved_range": resolved}, position)
    return resolved

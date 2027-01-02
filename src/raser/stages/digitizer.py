"""The digitized waveforms slice of a signal job."""

import atexit
import os
from typing import IO

import h5py
import numpy as np

from raser.core.deposit.deposits import drifted
from raser.core.deposit.deposits import read_deposits
from raser.core.digitizer.job import DigitizerRange
from raser.core.digitizer.job import DonorWindows
from raser.core.digitizer.job import _close_spool
from raser.core.digitizer.job import range_from_readout_files
from raser.core.digitizer.job import write_digitized
from raser.core.digitizer.sampling import sample_count
from raser.core.digitizer.settings import DigitizerSettings
from raser.core.digitizer.settings import number
from raser.core.readout.waveforms import read_windows
from raser.stages import chain as stages_chain
from raser.stages.files import output
from raser.stages.files import plots
from raser.stages.readout import donor_windows_from_deposits
from raser.stages.trigger import screened_events


def _settings(kwargs, slot=None):
    """The component name, its values, and the settings for a device slot."""
    for key in ("sampling_rate_GSps", "full_scale_V", "offset_V"):
        if key not in kwargs:
            raise ValueError(
                f"the digitizer slice needs the key 'digitizer.{key}' in its arguments"
            )
    if "digitizer" not in kwargs.get("_files", {}):
        raise ValueError("the digitizer slice needs the component digitizer.device")
    component = str(kwargs["device"])
    values = kwargs["_files"]["digitizer"]
    full_scale = kwargs["full_scale_V"]
    offset = kwargs["offset_V"]
    full_scale_key = "digitizer.full_scale_V"
    offset_key = "digitizer.offset_V"
    if slot is not None:
        if f"{slot}.full_scale_V" in kwargs:
            full_scale = kwargs[f"{slot}.full_scale_V"]
            full_scale_key = f"digitizer.{slot}.full_scale_V"
        if f"{slot}.offset_V" in kwargs:
            offset = kwargs[f"{slot}.offset_V"]
            offset_key = f"digitizer.{slot}.offset_V"
    for value, key in ((full_scale, full_scale_key), (offset, offset_key)):
        if value is not None:
            number(value, key)
    if (full_scale is None) != (offset is None):
        raise ValueError(
            f"config.json {full_scale_key} and {offset_key} must both be null "
            "or both be given"
        )
    settings = DigitizerSettings.from_component(
        component,
        values,
        kwargs["sampling_rate_GSps"],
        full_scale,
        offset,
        full_scale_key,
        offset_key,
    )
    return component, values, settings


# The range set from the readouts of the positions of one job, by the files
# and seeds it was set from: the digitizer of each position asks for it.
def _readout_paths(kwargs: dict) -> list[str]:
    return [
        output(kwargs, slice_name)
        for slice_name in sorted(kwargs["_node_paths"])
        if slice_name.startswith("readout.")
        and os.path.exists(output(kwargs, slice_name))
    ]


def _readout_others(kwargs: dict, upstream: str) -> list[str]:
    return [
        output(kwargs, slice_name)
        for slice_name in sorted(kwargs["_node_paths"])
        if slice_name.startswith("readout.")
        and slice_name != upstream
        and os.path.exists(output(kwargs, slice_name))
    ]


_ranges_together: dict[
    tuple[tuple[str, ...], tuple[str, ...], tuple[int, ...], str],
    tuple[DigitizerRange, dict[str, IO[bytes]]],
] = {}


def _clear_ranges_together() -> None:
    for _, spool in _ranges_together.values():
        _close_spool(spool)
    _ranges_together.clear()


atexit.register(_clear_ranges_together)


def _range_together(kwargs, positions, settings):
    """The one range of the positions `positions` of this job, set from all
    their readout files (including pure-noise windows), each sampled with the
    seed of its digitizer slice; None when none of them left a readout."""
    paths, seeds = [], []
    for position in positions:
        path = output(kwargs, f"readout.{position}")
        if os.path.exists(path):
            paths.append(path)
            seeds.append(int(kwargs["_slice_seeds"][f"digitizer.{position}"]))
    if not paths:
        return None, None
    ordered = _readout_paths(kwargs)
    key = (tuple(paths), tuple(ordered), tuple(seeds), repr(settings))
    if key not in _ranges_together:
        _clear_ranges_together()
        others_per_file = [
            [other for other in ordered if other != path] for path in paths
        ]
        spool: dict[str, IO[bytes]] = {}
        try:
            found = range_from_readout_files(
                paths,
                settings,
                seeds,
                same_job=True,
                others_per_file=others_per_file,
                spool=spool,
            )
        except BaseException:
            _close_spool(spool)
            raise
        _ranges_together[key] = (found, spool)
    return _ranges_together[key]


def _readout_kwargs_for_slot(
    kwargs: dict, slot_name: str, device_name: str | None
) -> dict:
    """Restore field/readout bare keys from dotted workflow options for ``slot_name``."""
    seen = dict(kwargs)
    for section in ("field", "readout"):
        prefix = f"{section}."
        for key, value in kwargs.items():
            if key.startswith(prefix):
                seen[key[len(prefix) :]] = value
    amp, afe, amp_address = stages_chain.resolve_readout_amplifier(seen, slot_name)
    scoped = stages_chain._of(seen, slot_name, device_name)
    scoped["amplifier"] = amp
    scoped["_amplifier_address"] = amp_address
    files = dict(scoped.get("_files", {}))
    if afe is not None:
        files["afe"] = afe
    else:
        files.pop("afe", None)
    scoped["_files"] = files
    return scoped


def _has_noise_spectra(readout_path: str | os.PathLike) -> bool:
    with h5py.File(str(readout_path), "r") as file:
        return "noise_frequency" in file and "noise_density" in file


def digitized(
    kwargs,
    position=None,
    *,
    slot=None,
    together=None,
    donor_windows_of=None,
    screen_by=None,
    coincidence_positions=None,
):
    """The output voltages of the electronics sampled and quantized by the
    digitizer component of the slot digitizer.device, whose content lifecycle
    gives as kwargs["_files"]["digitizer"] and whose name is kwargs["device"]:
    digitizer.h5, and the pictures samples_<event> (the first kwargs["plots"]
    events) and adc_code in plots/ of its node. The clock phase and the aperture
    jitter are drawn from kwargs["seed"], an integer.

    With a position, the slice digitizer.<position> reads readout.<position>,
    with the readout files of the other positions of the job as `others` of
    write_digitized: the events this position missed are windows of its noise.
    A position that left no readout leaves no file and {"events": 0} with its
    mark. Its device slot supplies optional overrides of the common full scale and range centre.

    With `donor_windows_of` (sequence of ``(slot_name, device_name)`` pairs),
    computes donor windows for deferred slots from ``deposit.h5``, their solved
    fields and readout settings instead of requiring their ``readout.<slot>``
    files up front. With `screen_by`, restricts donor windows from other
    positions to events that passed ``screen_by`` so pre-screened-out signal
    events of this position are never turned into synthetic pure-noise windows.

    A missing kwargs["sampling_rate_GSps"], ["full_scale_V"] or ["offset_V"],
    or a missing content of the component, is a ValueError naming it. The range
    may be null in both ["full_scale_V"] and ["offset_V"]: then the samples of
    the node set it, and a node without a waveform leaves it unset. The optional
    kwargs["_resolved_range"] is the one range of the scan point.

    `together` are the positions of this job read as one chain, this one
    among them: a range left null on a real digitizer is set once from the
    readouts of all of them, the extremes of an event taken over all its
    positions (kwargs["_slice_seeds"] gives the seed of each digitizer
    slice), and one line printed says what it is."""
    component, _, settings = _settings(kwargs, slot)
    upstream = "readout" if position is None else f"readout.{position}"
    name = "digitizer" if position is None else f"digitizer.{position}"
    others: list[object] = []
    force_noise_stats = False
    extra_noise_counts: set[int] = set()
    if position is not None:
        upstream_path = output(kwargs, upstream)
        if not os.path.exists(upstream_path):
            return {"events": 0}
        if donor_windows_of is not None:
            deposit_path = output(kwargs, "deposit")
            for donor_slot, donor_device in donor_windows_of:
                donor_kwargs = _readout_kwargs_for_slot(
                    kwargs, donor_slot, donor_device
                )
                donor = donor_windows_from_deposits(
                    donor_kwargs, donor_slot, deposit_path
                )
                if donor is not None:
                    others.append(donor)
        elif screen_by is not None:
            kept = screened_events(
                kwargs, screen_by, coincidence_positions=coincidence_positions
            )
            kept_arr = np.fromiter(kept, dtype=np.int64, count=len(kept))
            deposit_path = (
                output(kwargs, "deposit")
                if "deposit" in kwargs.get("_node_paths", {})
                else None
            )
            eligible_ids: set[int] | None = None
            if deposit_path is not None and os.path.exists(deposit_path):
                eligible_ids = {
                    record.event
                    for record in drifted(read_deposits(deposit_path), position)
                }
            had_missed_in_other = False
            period = (
                read_windows(upstream_path)[0]
                if settings.ideal and settings.sampling_rate_GSps is None
                else settings.period_s
            )
            for other_path in _readout_others(kwargs, upstream):
                other_dt, numbers, starts, counts = read_windows(other_path)
                if eligible_ids is not None and numbers.size:
                    missed_mask = np.array(
                        [int(ev) not in eligible_ids for ev in numbers], dtype=bool
                    )
                    if np.any(missed_mask):
                        had_missed_in_other = True
                        for bins in np.unique(counts[missed_mask]):
                            extra_noise_counts.add(
                                sample_count(int(bins), other_dt, period)
                            )
                if kept_arr.size and numbers.size:
                    mask = np.isin(numbers, kept_arr)
                    if np.any(mask):
                        others.append(
                            DonorWindows(
                                other_dt, numbers[mask], starts[mask], counts[mask]
                            )
                        )
            if had_missed_in_other and _has_noise_spectra(upstream_path):
                force_noise_stats = True
        else:
            others = list(_readout_others(kwargs, upstream))
    spool: dict[str, IO[bytes]] | None = None
    try:
        if together and not settings.ideal and settings.full_scale_V is None:
            found, spool = _range_together(kwargs, together, settings)
            if found is None:
                return {"events": 0}
            if found.range_from == "none":
                print(
                    f"{output(kwargs, name)}: no waveform in the positions together, the range stays unset"
                )
            else:
                print(
                    f"{output(kwargs, name)}: range from the waveforms of {len(together)} positions: "
                    f"{found.lower_V:.4g} V to {found.upper_V:.4g} V; {found.beyond} of "
                    f"{found.events_seen} events go beyond it"
                )
            kwargs = {**kwargs, "_resolved_range": found}
        write_digitized(
            output(kwargs, upstream),
            output(kwargs, name),
            settings,
            component,
            int(kwargs["seed"]),
            int(kwargs["plots"]),
            plots(kwargs, name),
            resolved_range=kwargs.get("_resolved_range"),
            others=others,
            _spool=spool,
            force_noise_stats=force_noise_stats,
            extra_noise_counts=tuple(sorted(extra_noise_counts)),
        )
    except BaseException:
        _close_spool(spool)
        if together:
            _clear_ranges_together()
        raise
    return None


def resolve_point_range(
    readout_paths,
    kwargs,
    slot=None,
    *,
    others_per_file=None,
):
    """The range of a scan point's position, set from its readout files.

    ``kwargs`` gives the settings shared by the jobs of the point. Returns
    None for an ideal digitizer or when ``full_scale_V`` is given in config.
    The seeds are kwargs["_seeds"] when lifecycle supplies one per file,
    otherwise kwargs["seed"] for every file. ``others_per_file``, when given,
    supplies each file's own other-position readout paths in the same order as
    ``readout_paths``; this low-level helper does not infer other jobs' donor
    windows from a single ``kwargs``."""
    _, _, settings = _settings(kwargs, slot)
    if settings.ideal or settings.full_scale_V is not None:
        return None
    paths = list(readout_paths)
    seeds = kwargs.get("_seeds")
    if seeds is None:
        seeds = [int(kwargs["seed"])] * len(paths)
    return range_from_readout_files(
        paths,
        settings,
        seeds,
        others_per_file=others_per_file,
    )


def digitized_point(job_kwargs_list, position=None, *, slot=None):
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
    component, _, settings = _settings(jobs[0], slot)
    for job in jobs:
        other_component, _, other = _settings(job, slot)
        if other_component != component or other != settings:
            raise ValueError(
                "the jobs of a scan point must use the same digitizer settings"
            )
    upstream = "readout" if position is None else f"readout.{position}"
    if position is None:
        missing = [
            output(job, upstream)
            for job in jobs
            if not os.path.exists(output(job, upstream))
        ]
        if missing:
            raise FileNotFoundError(f"missing upstream readout file: {missing[0]}")
        selected = jobs
    else:
        selected = [job for job in jobs if os.path.exists(output(job, upstream))]
        if not selected:
            return None
    others_per_file = (
        [_readout_others(job, upstream) for job in selected]
        if position is not None
        else None
    )
    resolved = resolve_point_range(
        [output(job, upstream) for job in selected],
        {
            **jobs[0],
            "_seeds": [int(job["seed"]) for job in selected],
        },
        slot,
        others_per_file=others_per_file,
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
        digitized({**job, "_resolved_range": resolved}, position, slot=slot)
    return resolved

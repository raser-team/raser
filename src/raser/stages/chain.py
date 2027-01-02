"""The slices of the chain, from the deposits to the reconstruction, put together for an experiment.

Building the command line imports this file: it loads nothing heavy. The
slices import their stage when they run.
"""

from collections.abc import Callable
from collections.abc import Collection
from collections.abc import Mapping
from dataclasses import replace
from functools import partial
import math

from raser.supports.components import read_g4setup
from raser.core.deposit.gdml import read_gdml
from raser.core.deposit.source_pose import source_of
from raser.core.readout.cable import read_cable_snapshot
from raser.core.readout.circuit import afe_element_value
from raser.core.readout.circuit import afe_has_inline_cable
from raser.core.readout.circuit import read_afe
from raser.core.readout.circuit import set_afe_element_value
from raser.core.readout.circuit import validate_afe_cables
from raser.lifecycle.experiment import ONE
from raser.lifecycle.experiment import Experiment
from raser.lifecycle.slices import Shared
from raser.lifecycle.slices import Slice
from raser.lifecycle.workflow import SECTIONS
from raser.lifecycle.workflow import Workflow
from raser.stages import field
from raser.stages.files import field_project
from raser.supports.paths import project_of
from raser.supports.paths import project_root

# What is measured is set up to the readout; from the digitizer on the events are analysed.
SCANNED = ("field", "deposit", "current", "readout")
SMALL_SIGNAL = "readout.small_signal"
AMPLIFIER_TEMPERATURE = "readout.amplifier_temperature_K"
KEYS = (
    "field.voltage",
    "field.irradiation_flux",
    "field.mode",
    "deposit.g4setup",
    "deposit.g4setup.source",
    "deposit.events_per_job",
    "deposit.generated_per_job",
    "deposit.generated_limit",
    "deposit.edep_min",
    "deposit.edep_max",
    "deposit.require",
    "deposit.coincidence_window_ns",
    "deposit.fano",
    "deposit.plots",
    "current.plots",
    "readout.amplifier",
    SMALL_SIGNAL,
    AMPLIFIER_TEMPERATURE,
    "readout.sheet_resistance",
    "readout.pre_window_ns",
    "readout.max_post_window_ns",
    "readout.cable",
    "digitizer.device",
    "digitizer.sampling_rate_GSps",
    "digitizer.full_scale_V",
    "digitizer.offset_V",
    "digitizer.plots",
    "trigger.device",
    "trigger.mode",
    "trigger.source",
    "trigger.slope",
    "trigger.level_V",
    "trigger.channels",
    "reconstruction.threshold",
    "reconstruction.amplitude_threshold",
    "reconstruction.fractions",
    "reconstruction.edge",
)
# Optional: left out of config.json it is no input of the current node; true writes the step record,
# null writes none.
RECORD_STEPS = "current.record_steps"
_DIGITIZER_RESERVED_SLOT_NAMES = {
    "digitizer",
    *(key.split(".")[1] for key in KEYS if key.startswith("digitizer.")),
}
_READOUT_RESERVED_POSITION_NAMES = {
    "readout",
    *(key.split(".")[1] for key in KEYS if key.startswith("readout.")),
}
# kind of file -> the setting naming it; a setting that is null names no file
COMPONENTS = {
    "g4setup": "deposit.g4setup",
    "afe": "readout.amplifier",
    "cable": "readout.cable",
    "digitizer": "digitizer.device",
    "trigger": "trigger.device",
}
# The settings whose page gives null a meaning: null is a value of theirs, not
# a key their section lacks.
NULLABLE = (
    "field.voltage",
    "field.irradiation_flux",
    "deposit.g4setup.source",
    "deposit.generated_per_job",
    "deposit.events_per_job",
    "deposit.edep_min",
    "deposit.edep_max",
    "deposit.coincidence_window_ns",
    "readout.sheet_resistance",
    "readout.cable",
    "digitizer.sampling_rate_GSps",
    "digitizer.full_scale_V",
    "digitizer.offset_V",
    "trigger.device",
    "trigger.mode",
    "trigger.source",
    "trigger.slope",
    "trigger.level_V",
    "trigger.channels",
    "reconstruction.edge",
)


def _read_cable(setting):
    """The snapshot of the cable component the setting names: the name, or the
    object with its "name" and the length of the cable of each output."""
    name = setting.get("name") if isinstance(setting, dict) else setting
    if not isinstance(name, str):
        raise ValueError("readout.cable needs the name of a cable component")
    return read_cable_snapshot(name)


# kind of file -> what reads the file its setting names
READERS = {"g4setup": read_g4setup, "afe": read_afe, "cable": _read_cable, "mesh": field.read_mesh}
ACCESSORS = {"afe": (afe_element_value, set_afe_element_value)}
# <section>.<slot> -> the kind of file: a key inside it is <section>.<slot>.<key>
SLOTS = {
    "field.device": "device",
    "deposit.g4setup": "g4setup",
    "readout.amplifier": "afe",
    "digitizer.device": "digitizer",
    "trigger.device": "trigger",
}
# setting -> where it sits in a file; the source is named in the g4setup
IN_FILE = {"field.voltage": "device.bias.voltage", "deposit.g4setup.source": "g4setup.source.name"}


def _setup_snapshot(g4setup: dict) -> dict:
    if g4setup.get("geant4_model") != "gdml_import":
        return g4setup
    gdml = g4setup.get("gdml", {})
    _, _, digest = read_gdml(gdml)
    return {**g4setup, "gdml": {**gdml, "sha256": digest}}


DERIVED = {"g4setup": ("g4setup", _setup_snapshot), "source": ("g4setup", source_of)}
OPEN_BLOCKS = ("g4setup.source", "trigger.level_V", "device.srh_lifetime")
# Optional keys inside component files that may be absent from the component
# file itself and written by config.json without widening open_blocks prefixes.
OPEN_KEYS = ("trigger.cable_delay_ns",)
# The slope, level and trigger cable delay of each slot of a trigger device,
# given as an object whole, its nulls kept.
WHOLE_KEYS = (
    "trigger.device.slope",
    "trigger.device.level_V",
    "trigger.device.cable_delay_ns",
)


def analyse(root, generation):
    """The last stage, for the experiments whose chain ends in an analysis,
    of the run whose views are in `generation`."""
    from . import analysis

    return analysis.collect(root, generation)


def _deposit_inputs(files, master, index, saved=None):
    """Add emission_version and its own seed stream only for collimated sources."""
    source = files.get("source", {})
    if "collimator" not in source:
        return {}
    from .emission import deposit_inputs

    return deposit_inputs(source, master, index, saved)


def _deposits(kwargs, slots=None, slot_to_device=None):
    from . import deposit

    if slot_to_device is not None:
        deposit.deposits(kwargs, slots, slot_to_device=slot_to_device)
    else:
        deposit.deposits(kwargs, slots)


def _field_project(name):
    """The project the field of a slot is solved and found in: ./<name>, that
    of the device `name` names, only looked up; no template is copied for it.
    Without a name the field stays in the active project."""
    if name is None:
        return project_root()
    return project_of(name)


def _of(kwargs, device, name=None, *, application=None):
    """Options and files as one slot sees them. A reference names its own
    project, an application's tested slot takes the resolved device's name,
    and a benchmark's tested slot uses the active device project."""
    if application is None:
        application = bool(kwargs.get("_application"))
    shared_nodes = kwargs.get("_shared_nodes")
    field_slice = "field" if device is None else f"field.{device}"
    extra = (
        {"_field_node": shared_nodes[field_slice]}
        if isinstance(shared_nodes, Mapping) and field_slice in shared_nodes
        else {}
    )
    if device is None:
        if not application:
            return {**kwargs, **extra} if extra else kwargs
        target = kwargs["_files"]["device"]["det_name"]
        return {**kwargs, **extra, "_field_project": str(_field_project(target))}
    prefix = device + "."
    seen = {**kwargs, **{key[len(prefix):]: value for key, value in kwargs.items() if key.startswith(prefix)}}
    device_file = kwargs["_files"][device]["device"]
    target = name if name is not None else (device_file["det_name"] if application else None)
    return {
        **seen,
        **extra,
        "_files": {**kwargs["_files"], "device": device_file},
        "det_name": kwargs.get("det_name") if name is None else name,
        "_field_project": str(_field_project(target)),
    }


def _field(kwargs, device=None, name=None, shared=None):
    """The field the currents take. The chain solves it before jobs start."""
    if shared is None:
        shared = _shared_field(device, name, application=bool(kwargs.get("_application")))
    files = kwargs["_files"]
    folder = shared.ready(kwargs, files)
    if folder is None:
        device_file = files["device"] if device is None else files[device]["device"]
        detector = name or kwargs.get("det_name") or device_file["det_name"]
        raise FileNotFoundError(
            f"no field of {detector} ready for this run: solve it with `raser field {detector}`"
        )
    return {"field": str(folder)}


def field_only(keys, own):
    """The one slice of an application that runs the field of its device
    alone: `keys` its settings, `own` those of them under field. that only
    it has, which go into the node of the field. The field is solved up to
    its bias with its IV, without the weighting field."""
    base = field.shared(own=tuple(key.split(".", 1)[1] for key in own), iv_only=True)
    shared = _shared_field(None, application=True, base=base)
    return Slice("field", partial(_field, shared=shared), keys=keys, shared=shared, needs=())


def _currents(
    kwargs,
    device=None,
    position=None,
    name=None,
    detector=None,
    *,
    screen_by=None,
    coincidence_positions=None,
):
    from . import current

    return current.currents(
        _of(kwargs, device, name),
        position,
        detector=detector,
        screen_by=screen_by,
        coincidence_positions=coincidence_positions,
    )


def _waveforms(
    kwargs, device=None, position=None, name=None, *, pre_screened_window=False
):
    from . import readout

    amp, afe, amp_address = resolve_readout_amplifier(kwargs, position)
    scoped = _of(kwargs, device, name)
    scoped["amplifier"] = amp
    scoped["_amplifier_address"] = amp_address
    files = dict(scoped.get("_files", {}))
    if afe is not None:
        files["afe"] = afe
    else:
        files.pop("afe", None)
    scoped["_files"] = files
    return readout.waveforms(
        scoped, position, pre_screened_window=pre_screened_window
    )


def _digitized(
    kwargs,
    device=None,
    position=None,
    name=None,
    *,
    slot=None,
    together=None,
    donor_windows_of=None,
    screen_by=None,
    coincidence_positions=None,
):
    from . import digitizer

    return digitizer.digitized(
        _of(kwargs, device, name),
        position,
        slot=slot,
        together=together,
        donor_windows_of=donor_windows_of,
        screen_by=screen_by,
        coincidence_positions=coincidence_positions,
    )


def _check_trigger_options(options, *, bare: bool = False) -> None:
    """Refuse mixing a standalone trigger device with oscilloscope trigger keys."""
    from . import trigger

    prefix = "" if bare else "trigger."
    device = options.get(f"{prefix}device")
    if device is None:
        return
    written = [key for key in trigger.SETTINGS if options.get(f"{prefix}{key}") is not None]
    if written:
        raise ValueError(
            f"trigger.device {device} and trigger.{written[0]}: the trigger is either a "
            "trigger device of its own or the oscilloscope's own, choose one"
        )


def _triggered(kwargs, device=None, position=None, name=None, *, together=None):
    """The oscilloscope's own trigger at each position."""
    from . import trigger

    _check_trigger_options(kwargs, bare=True)
    if kwargs["device"] is not None:
        raise ValueError(
            f"trigger.device {kwargs['device']}: a coincidence trigger device needs at least two signal positions"
        )
    return trigger.triggered(_of(kwargs, device, name), position, together=together)


def _coincident(kwargs, positions):
    """A standalone trigger device over all signal positions at once."""
    from . import trigger

    _check_trigger_options(kwargs, bare=True)
    return trigger.coincident(kwargs, positions)


def _reconstruction(kwargs, device=None, position=None, name=None, hits=None, detector=None):
    from . import reconstruction

    return reconstruction.run(
        _of(kwargs, device, name),
        position,
        slot=device if device is not None else ONE,
        hits=hits,
        detector=detector,
    )


def _shared_field(device, name=None, *, application=False, base=None):
    """Use the same slot options and project for every shared field operation."""
    if base is None:
        base = field.SHARED if device is None else field
    if device is None and not application:
        return base

    def seen(options, files):
        return _of({**options, "_files": files}, device, name, application=application)

    def ready(options, files):
        of = seen(options, files)
        with field_project(of):
            return base.ready(of, of["_files"])

    def start(kwargs, options, files):
        of = seen(options, files)
        with field_project(of):
            base.start(kwargs, of, of["_files"])

    def refused(options, files):
        of = seen(options, files)
        with field_project(of):
            return base.refused(of, of["_files"])

    def stamp(options, files):
        of = seen(options, files)
        with field_project(of):
            return base.stamp(of, of["_files"])

    def view(options, files):
        of = seen(options, files)
        with field_project(of):
            base.view(of, of["_files"])

    def snapshot(options, files):
        of = seen(options, files)
        with field_project(of):
            return base.snapshot(of, of["_files"])

    def view_at(options, files, folder):
        of = seen(options, files)
        with field_project(of):
            if hasattr(base, "view_at"):
                base.view_at(of, of["_files"], folder)
            else:
                base.view(of, of["_files"], folder=folder)

    return Shared(
        ready=ready,
        start=start,
        refused=refused,
        stamp=stamp,
        view=view,
        snapshot_of=snapshot,
        view_at_of=view_at,
        cache=getattr(base, "cache", None),
    )


DEPOSIT_KEYS = tuple(key for key in KEYS if key.startswith("deposit."))
EDEP_BOUNDS = ("edep_min", "edep_max")  # the keys a slot may set for itself: deposit.<slot>.<bound>
# A job records a number of events or generates one: one of the two is given.
EXCLUSIVE = (("deposit.events_per_job", "deposit.generated_per_job"),)
HITS = ("deposit", "charge", "signal")  # where the hits of the reconstruction come from
# What the "charge" hits read [fC]: the net charge a pixel reaches to fire, and
# its seed pixel to make a cluster.
CHARGE_KEYS = ("reconstruction.charge_threshold_fC", "reconstruction.seed_charge_threshold_fC")
# What the "signal" hits read; the others read no waveform.
SIGNAL_RECONSTRUCTION_KEYS = tuple(key for key in KEYS if key.startswith("reconstruction."))
TRIGGER_KEYS = tuple(key for key in KEYS if key.startswith("trigger."))
RECONSTRUCTION_THRESHOLDS = ("threshold", "amplitude_threshold")


def _positions(devices) -> tuple:
    """All placed g4setup position names in table order."""
    return tuple(position for _, positions in devices.values() for position in positions)


def _slot_to_device(devices) -> dict:
    """Mapping from placed g4setup position name to its device-table slot name."""
    return {position: device for device, (_, positions) in devices.items() for position in positions}


def _slot_bounds(devices) -> tuple:
    """The energy bounds each placed position of several may set for itself."""
    positions = _positions(devices)
    if len(positions) < 2:
        return ()
    return tuple(f"deposit.{position}.{bound}" for position in positions for bound in EDEP_BOUNDS)


def _signal(devices, direct_edep=()) -> dict:
    """The rows of the table whose slots record more than their deposits."""
    return {device: row for device, row in devices.items() if device not in direct_edep}


def _signal_positions(devices, direct_edep=()) -> tuple:
    """The positions of the slots that record more than their deposits."""
    return tuple(position for _, positions in _signal(devices, direct_edep).values() for position in positions)


def _digitizer_slot_keys(devices, direct_edep, name) -> tuple:
    """The optional digitizer.<slot>.<name> overrides of a multi-position run."""
    if len(_positions(devices)) < 2:
        return ()
    slots = _signal(devices, direct_edep)
    for slot in slots:
        if slot in _DIGITIZER_RESERVED_SLOT_NAMES:
            raise ValueError(
                f"digitizer.{slot}: detector slot {slot!r} conflicts with a reserved digitizer name"
            )
    return tuple(f"digitizer.{slot}.{name}" for slot in slots)


def digitizer_full_scale_keys(devices, direct_edep=()) -> tuple:
    """Optional full-scale overrides for device slots in a multi-position run."""
    return _digitizer_slot_keys(devices, direct_edep, "full_scale_V")


def digitizer_offset_keys(devices, direct_edep=()) -> tuple:
    """Optional range-centre overrides for device slots in a multi-position run."""
    return _digitizer_slot_keys(devices, direct_edep, "offset_V")


def readout_amplifier_keys(devices, direct_edep=()) -> tuple:
    """Optional readout.<position>.amplifier keys of a multi-position run."""
    positions = _signal_positions(devices or {}, direct_edep)
    if len(positions) < 2:
        return ()
    for pos in positions:
        if pos in _READOUT_RESERVED_POSITION_NAMES:
            raise ValueError(
                f"readout.{pos}: position {pos!r} conflicts with a reserved readout name"
            )
    return tuple(f"readout.{pos}.amplifier" for pos in positions)


def readout_amplifier_slots(devices, direct_edep=()) -> dict[str, str]:
    """Slot map ``readout.<position>.amplifier -> afe__<position>`` for multi-position runs."""
    positions = _signal_positions(devices or {}, direct_edep)
    if len(positions) < 2:
        return {}
    readout_amplifier_keys(devices, direct_edep)
    return {f"readout.{pos}.amplifier": f"afe__{pos}" for pos in positions}


def readout_amplifier_components(devices, direct_edep=()) -> dict[str, str]:
    """Component map ``afe__<position> -> readout.<position>.amplifier``."""
    return {kind: key for key, kind in readout_amplifier_slots(devices, direct_edep).items()}


def readout_amplifier_readers(devices, direct_edep=()) -> dict[str, Callable]:
    """Reader map ``afe__<position> -> read_afe``."""
    return {
        kind: read_afe for kind in readout_amplifier_components(devices, direct_edep)
    }


def readout_amplifier_accessors(devices, direct_edep=()) -> dict[str, tuple[Callable, Callable]]:
    """Accessor map ``afe__<position> -> (afe_element_value, set_afe_element_value)``."""
    return {
        kind: (afe_element_value, set_afe_element_value)
        for kind in readout_amplifier_components(devices, direct_edep)
    }


def resolve_readout_amplifier(kwargs: Mapping, position: str | None) -> tuple[object, object, str]:
    """Resolve ``(amplifier_setting, afe_snapshot, address)`` for ``position``,
    preferring ``readout.<position>.amplifier`` over common ``readout.amplifier``."""
    files = kwargs.get("_files", {})
    if position is not None:
        own_key = f"{position}.amplifier"
        if kwargs.get(own_key) is not None:
            return kwargs[own_key], files.get(f"afe__{position}"), f"readout.{position}.amplifier"
    if kwargs.get("amplifier") is not None:
        return kwargs["amplifier"], files.get("afe"), "readout.amplifier"
    if position is not None:
        raise ValueError(
            f"readout.{position}.amplifier is missing: give an amplifier chain "
            f"for position {position} or common readout.amplifier"
        )
    raise ValueError("config.json has no readout.amplifier: it names the afe of the experiment")


def _device_outputs_for_validation(device_dict) -> tuple[list[str] | None, str | None]:
    """Extract output channel names from a device dict when complete enough for
    pre-job inline cable validation; returns ``(None, det_name)`` on minimal test mocks."""
    if not isinstance(device_dict, Mapping):
        return None, None
    det_name = device_dict.get("det_name")
    layer = device_dict.get("resistive_layer")
    if isinstance(layer, Mapping):
        strips = layer.get("strips")
        if isinstance(strips, Mapping):
            return [str(name) for name in strips], det_name
        pads = layer.get("pads")
        if isinstance(pads, Mapping):
            return [str(name) for name in pads], det_name
    if "read_out_contact" not in device_dict:
        return None, det_name
    from raser.core.device.geometry import channel_names, electrode_names, layout_rows

    if "default_dimension" in device_dict or "field_dimension" in device_dict:
        from raser.core.device import build_device as bdv

        my_d = bdv.Detector(str(det_name or "device"), dict(device_dict))
        if layout_rows(my_d):
            return list(channel_names(my_d)), my_d.det_name
        return list(electrode_names(my_d.read_out_contact, my_d.read_ele_num)), my_d.det_name
    return list(
        electrode_names(
            device_dict["read_out_contact"], int(device_dict.get("read_ele_num", 1))
        )
    ), det_name


def validate_readout_amplifiers(devices, direct_edep, options, files, left_out) -> None:
    """Pre-job validation for per-position amplifiers and inline cable stages:
    ensures every active signal position resolves an amplifier (reporting the
    missing position name), refuses combining non-null ``readout.cable`` with
    inline ``cable`` stages on the same circuit, and validates inline cable
    components and lengths before any job starts."""
    if devices:
        sig_positions = _signal_positions(devices, direct_edep)
        slot_to_dev = _slot_to_device(devices)
        several_positions = len(sig_positions) >= 2
    else:
        sig_positions = (None,)
        slot_to_dev = {}
        several_positions = False
    if not sig_positions:
        return
    if "reconstruction.hits" in options:
        default_tier = options.get("reconstruction.hits")
        active_positions = []
        for pos in sig_positions:
            own_tier = options.get(f"reconstruction.{pos}.hits") if several_positions else None
            if (default_tier if own_tier is None else own_tier) == "signal":
                active_positions.append(pos)
    else:
        active_positions = list(sig_positions)

    terminal_cable = options.get("readout.cable")
    for pos in active_positions:
        own_key = f"readout.{pos}.amplifier" if several_positions and pos is not None else None
        if own_key is not None and options.get(own_key) is not None:
            amp_address = own_key
            afe = files.get(f"afe__{pos}")
        elif options.get("readout.amplifier") is not None:
            amp_address = "readout.amplifier"
            afe = files.get("afe")
        else:
            if own_key is not None:
                if own_key in left_out or "readout.amplifier" in left_out:
                    continue
                raise ValueError(
                    f"{own_key} is missing: give an amplifier chain for position "
                    f"{pos} or common readout.amplifier"
                )
            if "readout.amplifier" in left_out:
                continue
            raise ValueError(
                "config.json has no readout.amplifier: it names the afe of the experiment"
            )
        if afe is None or not afe_has_inline_cable(afe):
            continue
        if terminal_cable is not None:
            raise ValueError(
                f"Cannot combine terminal readout.cable with inline cable stages in {amp_address}"
            )
        dev_slot = slot_to_dev.get(pos)
        dev_entry = files.get(dev_slot) if dev_slot is not None else None
        device_dict = dev_entry["device"] if isinstance(dev_entry, Mapping) and "device" in dev_entry else files.get("device")
        outputs, det_name = _device_outputs_for_validation(device_dict)
        validate_afe_cables(afe, outputs, address=amp_address, det_name=det_name)


def digitizer_slot_keys(devices, direct_edep=()) -> tuple:
    """Every optional digitizer.<slot>.* override of a multi-position run."""
    return (
        *digitizer_full_scale_keys(devices, direct_edep),
        *digitizer_offset_keys(devices, direct_edep),
    )


def hits_keys_of(devices, direct_edep=()) -> tuple:
    """The settings of an experiment that declares `reconstruction.hits`:
    the charge thresholds, and with several positions the hits of each,
    reconstruction.<position>.hits, null to take reconstruction.hits."""
    positions = _signal_positions(devices or {}, direct_edep)
    own = tuple(f"reconstruction.{position}.hits" for position in positions) if len(positions) > 1 else ()
    return (*CHARGE_KEYS, *own)


def _slot_reconstruction_thresholds(devices, direct_edep=()) -> tuple:
    """The reconstruction thresholds each signal position of several may override."""
    positions = _signal_positions(devices or {}, direct_edep)
    if len(positions) < 2:
        return ()
    return tuple(
        f"reconstruction.{position}.{key}"
        for position in positions
        for key in RECONSTRUCTION_THRESHOLDS
    )


def nullable_of(devices, direct_edep=(), hits=False) -> tuple:
    """NULLABLE, and with several devices the field settings of each slot
    that has a field, the energy bounds and per-position reconstruction
    thresholds of each slot under its name, as keys_of builds those keys;
    with `hits` declared, hits_keys_of too."""
    declared = hits_keys_of(devices, direct_edep) if hits else ()
    bounds = _slot_bounds(devices)
    full_scales = digitizer_slot_keys(devices, direct_edep)
    thresholds = _slot_reconstruction_thresholds(devices, direct_edep)
    amp_keys = readout_amplifier_keys(devices, direct_edep)
    common_amp = ("readout.amplifier",) if amp_keys else ()
    if len(devices) < 2:
        return (*NULLABLE, *common_amp, *amp_keys, RECORD_STEPS, *bounds, *full_scales, *thresholds, *declared)
    own = ("voltage", "irradiation_flux")
    return (
        *NULLABLE,
        *common_amp,
        *amp_keys,
        RECORD_STEPS,
        *(f"field.{device}.{key}" for device in _signal(devices, direct_edep) for key in own),
        *bounds,
        *full_scales,
        *thresholds,
        *declared,
    )


def _hits_error(hits, key="reconstruction.hits") -> ValueError:
    """The refusal of a value of `reconstruction.hits`, or of a position's
    own, that is none of the three: null is refused where the experiment
    declared the setting, and inherits it in a position's own."""
    return ValueError(
        f"{key} = {hits!r}: it is \"deposit\" (the pixels the deposits lie in), \"charge\" "
        "(the pixels whose net charge in current.h5 reaches the threshold) or \"signal\" (the "
        "digitized waveforms the trigger recorded)"
    )


def expand(
    devices=None,
    deposit=None,
    hits=None,
    application=False,
    direct_edep=(),
    *,
    coincidence=False,
    deposit_keys=None,
    deposit_kinds=None,
    deposit_counts=None,
    currents=None,
    current_keys=None,
    current_counts=None,
    together=False,
) -> tuple:
    """The slices of the chain for the devices of an experiment, the table of
    Workflow.devices: name -> (device, positions). None is one device in one
    place, the chain as it always was: deposit, field, current, readout,
    reconstruction.

    One deposit slice; a field for each device, field.<device> when there are
    more than one; a current and a readout for each position, current.<position>
    and readout.<position> when there are more than one, and a
    digitizer.<position>, a trigger.<position> and a reconstruction.<position>
    of each readout. The digitizer reads the readout, the trigger the
    digitizer, and the reconstruction the events the trigger recorded of the
    digitizer. `deposit` lets an experiment put its
    own energy deposition in place of the stage's, until the Geant4 world
    scripts place its devices (a stopgap for cflm).

    `hits` is where the hits of the reconstruction come from: None, the
    slices above as they always were; one of HITS for every position, or
    position -> one of HITS. "signal", the same slices, the reconstruction
    reading `reconstruction.hits` too; "charge", the current only, which the
    reconstruction reads; "deposit", the reconstruction reading the deposit
    slice itself, with no current, readout, digitizer or trigger. A device
    none of whose positions reads more than the deposits has no field.

    `direct_edep` are the slots that only record the energy deposited in
    them: the deposit slice holds them, and no other slice is theirs.

    `application` says the one device is that of an application, whose field
    is solved and found in the project of its device, not of the application.
    A single slot that a reference device takes is named as its slot, as one
    of several is.

    An experiment that puts its own deposit or current in place of the
    stage's, as tct puts its laser pulse, gives with it the keys, kinds of
    file and counts its slice reads: `deposit_keys`, `deposit_kinds`,
    `deposit_counts`, and `currents` with `current_keys`, `current_counts`.
    Each that is None is the stage's own.

    `together` makes the signal positions of a device one readout chain of
    one job: a range left null is set once from the readouts of all of
    them, and a trigger level left null once from all their digitized
    waveforms. Each digitizer then reads every readout of its device and
    each trigger every digitizer, and the slices run stage by stage: all
    the readouts, then all the digitizers, then all the triggers."""
    devices = devices or {None: (None, [None])}
    several = len(devices) > 1
    slotted = several or any(named is not None for named, _ in devices.values())
    places = sum(len(positions) for _, positions in devices.values()) > 1
    full_scale_keys = digitizer_full_scale_keys(devices, direct_edep)
    tiers = _tiers(hits, _signal_positions(devices, direct_edep))
    # Of an experiment that declares the hits, each position's reconstruction
    # reads them, and with several positions its own.
    own_hits = len(tiers) > 1
    labelled = slotted or places
    if deposit is None:
        # With several devices, several positions, or one reference, each
        # placed g4setup position maps back to its device entry.
        if labelled:
            slot_to_device = _slot_to_device(devices)
            deposit = partial(_deposits, slots=tuple(slot_to_device), slot_to_device=slot_to_device)
        else:
            deposit = _deposits
    later: list[Slice] = []  # digitizers, triggers and reconstructions, after every readout
    coinc_positions: list[str] = []
    coinc_digitizers: list[str] = []
    pieces = [
        Slice(
            "deposit",
            deposit,
            keys=(
                DEPOSIT_KEYS + (_slot_bounds(devices) if places else ())
                if deposit_keys is None
                else tuple(deposit_keys)
            ),
            counts=(
                ("deposit.events_per_job", "deposit.generated_per_job", "deposit.plots")
                if deposit_counts is None
                else tuple(deposit_counts)
            ),
            kinds=("deposit.g4setup",) if deposit_kinds is None else tuple(deposit_kinds),
            extra_inputs=_deposit_inputs,
            needs=(),
        )
    ]
    for device, (named, positions) in _signal(devices, direct_edep).items():
        full_scale_key = f"digitizer.{device}.full_scale_V"
        offset_key = f"digitizer.{device}.offset_V"
        digitizer_slot = device if full_scale_key in full_scale_keys else None
        signal_at = tuple(
            position if places else None
            for position in positions
            if tiers[position] == "signal"
        )
        joined = together and len(signal_at) > 1
        digitizer_run = _digitized
        trigger_run = _triggered
        if digitizer_slot is not None or joined:
            digitizer_run = partial(
                _digitized, slot=digitizer_slot, together=signal_at if joined else None
            )
        if joined:
            trigger_run = partial(_triggered, together=signal_at)
        prefix = f"field.{device}." if several else "field."
        name = f"field.{device}" if several else "field"
        # The field is shared by the experiments of a device, in ./<device>/field;
        # it and the deposits do not read each other. The device of the slot is
        # the one its row of the table names, None for the one the command tests.
        # A device all of whose positions take their hits from the deposits has none.
        if any(tiers[position] != "deposit" for position in positions):
            slot = device if slotted else None
            shared = _shared_field(slot, named, application=application)
            pieces.append(
                Slice(
                    name,
                    partial(_field, device=slot, name=named, shared=shared),
                    keys=(
                        f"{prefix}voltage", f"{prefix}irradiation_flux", "field.mode",
                        *(("field.mesh",) if not several else ()),
                    ),
                    shared=shared,
                    needs=(),
                )
            )
        for position in positions:
            at = position if places else None
            deposit_label = (position if position is not None else device) if labelled else ONE
            tier = tiers[position]
            of = {
                "device": device if slotted else None,
                "position": at,
                "name": named if slotted else None,
            }

            def at_of(run, of=of, at=at):
                return partial(run, **of) if at or slotted else run

            last: tuple[str, ...] = ("deposit",)
            if tier != "deposit":
                current = f"current.{at}" if at else "current"
                current_run = _currents if currents is None else currents
                current_slice = (
                    partial(_currents, **of, detector=deposit_label)
                    if currents is None and labelled and at is None
                    else at_of(current_run)
                )
                pieces.append(
                    Slice(
                        current,
                        current_slice,
                        keys=("current.plots", RECORD_STEPS) if current_keys is None else tuple(current_keys),
                        counts=("current.plots",) if current_counts is None else tuple(current_counts),
                        needs=("deposit", name),
                        # 2: split deposit steps at conductive edges;
                        # 3: a position no event hit writes a file without events.
                        version=3 if currents is None else 0,
                    )
                )
                last = (current,)
            if tier == "signal":
                # The electronics works on what was measured: its points read the same
                # currents. It takes the circuit of the device from its field too.
                readout = f"readout.{at}" if at else "readout"
                own_amp_key = f"readout.{at}.amplifier" if at is not None and len(_signal_positions(devices, direct_edep)) >= 2 else None
                pieces.append(
                    Slice(
                        readout,
                        at_of(_waveforms),
                        keys=(
                            "readout.amplifier",
                            *((own_amp_key,) if own_amp_key is not None else ()),
                            SMALL_SIGNAL,
                            AMPLIFIER_TEMPERATURE,
                            "readout.sheet_resistance",
                            "readout.pre_window_ns",
                            "readout.max_post_window_ns",
                            "readout.cable",
                        ),
                        kinds=(
                            "readout.amplifier",
                            *((own_amp_key,) if own_amp_key is not None else ()),
                            "readout.cable",
                        ),
                        fallbacks=(
                            ((own_amp_key, "readout.amplifier"),)
                            if own_amp_key is not None
                            else ()
                        ),
                        new_events=False,
                        needs=(current, name),
                        # 2: noise with the temperature of the device resistors; 3: the
                        # noise spectra in the file, for the digitizer's noise windows;
                        # 4: event PWL current sources omit interior zero points
                        # (ngspice adaptive transient steps change).
                        # 5: one standard record length across events.
                        # 6: SciPy MNA for linear signals and thermal noise.
                        # 7: exact circulant/Chebyshev stationary Gaussian noise synthesis.
                        # 8: the equivalent noise charge in the file.
                        # 9: supported front ends default to the sensor temperature.
                        version=9,
                    )
                )
                # What the digitizer draws, its clock phase and its jitter, is of
                # its own seed: the seed of the slice, which holds its position.
                digitizer = f"digitizer.{at}" if at else "digitizer"
                later.append(
                    Slice(
                        digitizer,
                        at_of(digitizer_run),
                        keys=(
                            "digitizer.device",
                            "digitizer.sampling_rate_GSps",
                            "digitizer.full_scale_V",
                            *((full_scale_key,) if digitizer_slot is not None else ()),
                            "digitizer.offset_V",
                            *((offset_key,) if digitizer_slot is not None else ()),
                            "digitizer.plots",
                        ),
                        counts=("digitizer.plots",),
                        kinds=("digitizer.device",),
                        new_events=False,
                        needs=(readout,),
                        # 1: noise_rms_V and noise_correlation of the noise windows.
                        # 2: noise_correlation at the FFT frequencies, 1 without noise.
                        # 3: noise_correlation of each window length, noise_count.
                        # 4: noise_baseline_rms_V.
                        # 5: automatic range from all sampled waveforms (including pure-noise windows).
                        # 6: standard full scale and offset steps.
                        # 7: exact circulant/Chebyshev stationary Gaussian noise synthesis.
                        version=7,
                    )
                )
                if coincidence and at is not None:
                    coinc_positions.append(at)
                    coinc_digitizers.append(digitizer)
                    last = ("trigger", digitizer)
                else:
                    trigger = f"trigger.{at}" if at else "trigger"
                    later.append(
                        Slice(
                            trigger,
                            at_of(trigger_run),
                            keys=TRIGGER_KEYS,
                            kinds=("trigger.device",),
                            new_events=False,
                            needs=tuple(f"digitizer.{other}" for other in signal_at)
                            if joined
                            else (digitizer,),
                            # 1: the attributes mode and source.
                            # 2: automatic levels rounded away from baseline to three significant figures.
                            version=2,
                        )
                    )
                    last = (trigger, digitizer)
            read = {
                "deposit": (),
                "charge": CHARGE_KEYS,
                "signal": (
                    *SIGNAL_RECONSTRUCTION_KEYS,
                    *(
                        tuple(f"reconstruction.{at}.{key}" for key in RECONSTRUCTION_THRESHOLDS)
                        if at is not None
                        else ()
                    ),
                ),
            }[tier]
            reading_hits = (
                ("reconstruction.hits", *((f"reconstruction.{position}.hits",) if own_hits else ()))
                if hits is not None
                else ()
            )
            later.append(
                Slice(
                    f"reconstruction.{at}" if at else "reconstruction",
                    partial(_reconstruction, **of, hits=tier, detector=deposit_label)
                    if hits is not None
                    else (partial(_reconstruction, **of, detector=deposit_label) if (at or slotted) else _reconstruction),
                    keys=(*read, *reading_hits),
                    new_events=False,
                    needs=last,
                    # Version 1 counts clusters within the deposit window and
                    # stores 2D clusters for explicit signal hits.
                    # Version 2 adds resistive-layer physical-neighbor clustering
                    # and cluster_x/cluster_y centroids to signal tables.
                    version=2 if tier == "signal" else (1 if tier == "deposit" else 0),
                )
            )
    # The digitizer of each of several positions reads every readout: the events
    # its position missed it fills with noise, in the windows the others have.
    readouts = tuple(piece.name for piece in pieces if piece.name.startswith("readout."))
    later = [
        replace(piece, needs=readouts) if piece.name.startswith("digitizer.") else piece
        for piece in later
    ]
    if coincidence and coinc_positions:
        digitizers = [piece for piece in later if piece.name.startswith("digitizer.")]
        others = [piece for piece in later if not piece.name.startswith("digitizer.")]
        trigger_slice = Slice(
            "trigger",
            partial(_coincident, positions=tuple(coinc_positions)),
            keys=TRIGGER_KEYS,
            kinds=("trigger.device",),
            new_events=False,
            needs=tuple(coinc_digitizers),
            # 1: the attributes mode, require, slope, level_V, coincidence_window_s, slots, and stage datasets.
            # 2: automatic levels rounded as for single-channel edges.
            version=2,
        )
        return (*pieces, *digitizers, trigger_slice, *others)
    if together:
        return tuple(sorted((*pieces, *later), key=lambda piece: _STAGE_ORDER.index(piece.name.split(".")[0])))
    return (*pieces, *later)


# The order of the stages of the chain, in which `together` runs its slices.
_STAGE_ORDER = (
    "deposit",
    "field",
    "current",
    "readout",
    "digitizer",
    "trigger",
    "reconstruction",
)


def _tiers(hits, positions) -> dict:
    """Where the hits of each position come from: `hits` is None, an
    experiment that declares none, whose positions run the whole chain; one of
    HITS for all; or position -> one of HITS."""
    if hits is None:
        return dict.fromkeys(positions, "signal")
    if isinstance(hits, str):
        hits = dict.fromkeys(positions, hits)
    for position in positions:
        if hits.get(position) not in HITS:
            key = f"reconstruction.{position}.hits" if position is not None and len(positions) > 1 else "reconstruction.hits"
            raise _hits_error(hits.get(position), key)
    return dict(hits)


def keys_of(devices, direct_edep=()) -> tuple:
    """The options of the chain for the devices: those of each device under
    its name. With no slot that records more than its deposits, those of
    the deposits only."""
    signal = _signal(devices, direct_edep)
    bounds = _slot_bounds(devices)
    full_scales = digitizer_slot_keys(devices, direct_edep)
    thresholds = _slot_reconstruction_thresholds(devices, direct_edep)
    amp_keys = readout_amplifier_keys(devices, direct_edep)
    if devices and not signal:
        return (*DEPOSIT_KEYS, *bounds)
    if len(devices) < 2:
        return (*KEYS, *amp_keys, RECORD_STEPS, *bounds, *full_scales, *thresholds)
    own = ("field.voltage", "field.irradiation_flux")
    return (
        *(key for key in KEYS if key not in own),
        *amp_keys,
        RECORD_STEPS,
        *(f"field.{device}.{key.split('.', 1)[1]}" for device in signal for key in own),
        *bounds,
        *full_scales,
        *thresholds,
    )


def in_file_of(devices, direct_edep=()) -> dict:
    """Where the options of the devices sit in their files: the bias of each
    slot that has a field in the file of its slot, of a single tested
    device in files["device"]."""
    source = {"deposit.g4setup.source": IN_FILE["deposit.g4setup.source"]}
    signal = _signal(devices, direct_edep)
    if devices and not signal:
        return source
    if len(devices) < 2 and all(named is None for named, _ in devices.values()):
        return IN_FILE
    if len(devices) < 2:
        ((slot, _),) = devices.items()
        return {"field.voltage": f"{slot}.device.bias.voltage", **source}
    return {**{f"field.{device}.voltage": f"{device}.device.bias.voltage" for device in signal}, **source}


# A slice is named by the file it writes; its keys and kinds of file are what
# it reads and no slice before it does.
SLICES = expand()


def _use_coincidence(options, signal_count: int) -> bool:
    """Whether `options` selects a standalone trigger device over the signal positions."""
    device = options.get("trigger.device")
    if device is None:
        return False
    _check_trigger_options(options)
    if signal_count < 2:
        raise ValueError(
            f"trigger.device {device}: a coincidence trigger device needs at least two signal positions"
        )
    return True


def _by_trigger(devices, application=False, direct_edep=()):
    """Switch multi-position trigger slices to a single `trigger` slice when
    `trigger.device` is set; return None otherwise to keep the default slices."""
    count = len(_signal_positions(devices or {}, direct_edep))

    def reslice(options):
        if not _use_coincidence(options, count):
            return None
        return expand(devices, application=application, direct_edep=direct_edep, coincidence=True)

    return reslice


def _by_hits(devices, application=False, direct_edep=()):
    """The slices of a run of an experiment that says where its hits come
    from, `reconstruction.hits`, and with several positions
    `reconstruction.<position>.hits`, as the settings of the run have them."""
    positions = _signal_positions(devices or {None: (None, [None])}, direct_edep)

    def reslice(options):
        # An options dict that does not hold the setting is no run of this
        # experiment, as an older run.json: the chain as it always was. The
        # experiment that declares it writes it, and null there is a value of
        # none of the three; a position's own null takes it.
        if "reconstruction.hits" not in options:
            coinc = _use_coincidence(options, len(positions))
            return expand(devices, application=application, direct_edep=direct_edep, coincidence=coinc)
        default = options["reconstruction.hits"]
        if default not in HITS:
            raise _hits_error(default)
        tiers = {}
        for position in positions:
            own = options.get(f"reconstruction.{position}.hits") if len(positions) > 1 else None
            if own is not None and own not in HITS:
                raise _hits_error(own, f"reconstruction.{position}.hits")
            tiers[position] = default if own is None else own
        if "charge" in tiers.values():
            _check_charge_thresholds(options)
        signal_count = sum(tier == "signal" for tier in tiers.values())
        coinc = _use_coincidence(options, signal_count)
        return expand(
            devices, hits=tiers, application=application, direct_edep=direct_edep, coincidence=coinc
        )

    return reslice


def _check_charge_thresholds(options) -> None:
    """The thresholds a position whose hits are "charge" reads [fC]: finite,
    the first above zero, the seed's not below it."""
    for key in CHARGE_KEYS:
        value = options.get(key)
        if value is None:
            raise ValueError(f"config.json has no {key}: a position takes its hits from the charge")
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError(f"{key} = {value!r}: a finite number of fC")
    threshold, seed = (float(options[key]) for key in CHARGE_KEYS)
    if threshold <= 0:
        raise ValueError(f"reconstruction.charge_threshold_fC = {threshold!r}: above zero")
    if seed < threshold:
        raise ValueError(
            f"reconstruction.seed_charge_threshold_fC = {seed!r}: not below "
            f"reconstruction.charge_threshold_fC = {threshold!r}"
        )


def _with_mesh(flow):
    """A single field owns the mesh axis, except for a fixed null selector."""

    def reslice(options):
        pieces = flow.reslice(options) if flow.reslice else None
        # Scans have no fixed key here. Keep the axis even at their null point.
        if "field.mesh" not in options:
            return pieces
        if options["field.mesh"] is not None:
            if pieces is not None and not any(piece.name == "field" for piece in pieces):
                raise ValueError("field.mesh needs a run with a field")
            return pieces
        # A fixed null is unread: of_run marks it idle, keeping it out of all nodes.
        return tuple(
            replace(piece, keys=tuple(key for key in piece.keys if key != "field.mesh"))
            if piece.name == "field" else piece
            for piece in pieces or flow.slices
        )

    return replace(
        flow,
        keys=(*flow.keys, "field.mesh"),
        optional=(*flow.optional, "field.mesh"),
        nullable=(*flow.nullable, "field.mesh"),
        components={**flow.components, "mesh": "field.mesh"},
        reslice=reslice,
    )


class Chain(Experiment):
    """An experiment that runs the chain for its devices: a field for each
    slot, and a current, a readout, a digitizer, a trigger and a
    reconstruction for each position."""

    stages = SECTIONS
    # Settings only this experiment has, beside those of the chain, as
    # "section.key" addresses; its config.json holds them as the others.
    own_keys: tuple = ()
    # The last stage of the experiment; `analyse` unless the experiment gives
    # its own as a staticmethod.
    analysis = staticmethod(analyse)
    # A check of the experiment on each point, (options, files, left_out) ->
    # None, run before any job starts; it raises to refuse the point.
    validate: Callable[[Mapping, Mapping, Collection[str]], None] | None = None

    @classmethod
    def check(cls) -> None:
        """Refuse also an experiment that declares reconstruction.hits and
        keeps the analysis of the chain, which times the waveforms of one
        table per position and reads neither deposit nor charge hits."""
        super().check()
        if "reconstruction.hits" in cls.own_keys and cls.analysis is analyse:
            raise ValueError(
                f"{cls.name}: it declares reconstruction.hits and keeps the analysis of the chain, which times "
                "waveforms only; give it its own analysis, or analysis = None for none"
            )

    @classmethod
    def build(cls) -> Workflow:
        devices = cls.table()
        direct_edep = cls.direct_edep_slots()
        declared = "reconstruction.hits" in cls.own_keys
        if devices:
            pieces = expand(devices, application=cls.application, direct_edep=direct_edep)
        elif cls.application:
            # An application of one device takes it from its config.json.
            pieces = expand(None, application=True)
        else:
            pieces = SLICES
        stages = {piece.name.split(".", 1)[0] for piece in pieces}
        amp_keys = readout_amplifier_keys(devices, direct_edep)
        amp_slots = readout_amplifier_slots(devices, direct_edep) if "readout" in stages else {}
        amp_components = readout_amplifier_components(devices, direct_edep) if "readout" in stages else {}
        amp_readers = readout_amplifier_readers(devices, direct_edep) if "readout" in stages else {}
        amp_accessors = readout_amplifier_accessors(devices, direct_edep) if "readout" in stages else {}
        readout_validator = (
            partial(validate_readout_amplifiers, devices, direct_edep)
            if "readout" in stages
            else None
        )
        flow = Workflow(
            name=cls.name,
            keys=(
                *keys_of(devices, direct_edep),
                *(hits_keys_of(devices, direct_edep) if declared else ()),
                *cls.own_keys,
            ),
            sections=SECTIONS,
            scanned=SCANNED,
            slots={**SLOTS, **amp_slots} if amp_slots else SLOTS,
            # the files the slices of the experiment read: none of the digitizer without one
            components={
                **{kind: key for kind, key in COMPONENTS.items() if key.split(".", 1)[0] in stages},
                **amp_components,
            },
            nullable=nullable_of(devices, direct_edep, hits=declared),
            optional=(
                RECORD_STEPS,
                SMALL_SIGNAL,
                AMPLIFIER_TEMPERATURE,
                *(("readout.amplifier",) if amp_keys else ()),
                *amp_keys,
                *_slot_bounds(devices),
                *digitizer_slot_keys(devices, direct_edep),
                *_slot_reconstruction_thresholds(devices, direct_edep),
            ),
            readers={**READERS, **amp_readers} if amp_readers else READERS,
            accessors={**ACCESSORS, **amp_accessors} if amp_accessors else ACCESSORS,
            derived=DERIVED,
            open_blocks=OPEN_BLOCKS,
            open_keys=OPEN_KEYS,
            whole_keys=WHOLE_KEYS,
            in_file=in_file_of(devices, direct_edep),
            device=bool(cls.tested()),
            slices=pieces,
            exclusive=EXCLUSIVE,
            analysis=cls.analysis,
            reslice=(
                _by_hits(devices, cls.application, direct_edep)
                if declared
                else (
                    _by_trigger(devices, cls.application, direct_edep)
                    if len(_signal_positions(devices, direct_edep)) > 1
                    else None
                )
            ),
            own_keys=cls.own_keys,
            devices=devices,
            direct_edep=direct_edep,
            validate=cls.validate,
            stage_validate=(readout_validator,) if readout_validator is not None else (),
        )
        return _with_mesh(flow) if any(piece.name == "field" for piece in pieces) else flow

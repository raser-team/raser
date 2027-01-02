"""The currents slice of a signal job, and the solved field it drifts in."""

from dataclasses import dataclass
from pathlib import Path

from raser.core.current.cal_current import write_induced_currents
from raser.core.deposit.deposits import drifted
from raser.core.deposit.deposits import hits_slot
from raser.core.deposit.deposits import read_deposits
from raser.core.device.build_device import Detector
from raser.core.device.geometry import layout_rows
from raser.core.field import devsim_field as devfield
from raser.lifecycle.experiment import ONE
from raser.stages.field import folder_of
from raser.stages.field import signal_device
from raser.stages.files import field_project
from raser.stages.files import output
from raser.stages.files import plots
from raser.stages.trigger import screened_events


def solved(my_d, kwargs):
    """The solved field of the device at its bias."""
    with field_project(kwargs):
        directory = folder_of(kwargs)
    return _load_field(
        my_d, directory, kwargs.get("bias"), kwargs.get("irradiation_flux")
    )


@dataclass(frozen=True)
class _SolvedFieldLoader:
    """Reload the selected node without repeating the stage's field lookup."""

    detector: Detector
    directory: str
    bias: float | None
    irradiation_flux: float | None

    def __call__(self):
        return _load_field(
            self.detector, self.directory, self.bias, self.irradiation_flux
        )


def _load_field(my_d, directory, bias, irradiation_flux):
    if layout_rows(my_d):
        return devfield.AssembledField.from_central_section(
            my_d, directory, bias, irradiation_flux=irradiation_flux
        )
    electrodes = my_d.read_out_contact
    pitch = {"x": my_d.p_x, "y": my_d.p_y}
    electrode_counts = {"x": my_d.x_ele_num, "y": my_d.y_ele_num}
    if "resistive_layer" in my_d.device_dict:
        # the weighting potential of a resistive layer is that of its whole
        # contact, not of one cell of a row of electrodes
        electrodes = [{"name": my_d.device_dict["resistive_layer"]["contact"]}]
        # The field sees the whole resistive contact as one electrode.
        pitch = {"x": my_d.l_x, "y": my_d.l_y}
        electrode_counts = {"x": 1, "y": 1}
    return devfield.DevsimField(
        my_d.device,
        my_d.voltage,
        electrodes,
        bounds=my_d.bound,
        field_directory=directory,
        pitch=pitch,
        electrode_counts=electrode_counts,
    )


def currents(
    kwargs,
    position=None,
    *,
    detector=None,
    screen_by=None,
    coincidence_positions=None,
):
    """The deposits drifted in the solved field of the device: current_<job>.h5,
    and the pictures of the first `plots` events in plots/ of its node.

    With a position, the deposits of that position of the device: the slice
    current.<position>, its file and pictures named so. Use the slot's
    energy window before loading the field, even for a single device. A
    position no event hit writes a file without events, without loading the
    field, and {"events": 0}: its readout still writes the noise spectra.

    With `screen_by`, lazily pre-screens this position's eligible deposit
    events to those that triggered on `screen_by` (reading trigger.<screen_by>
    for oscilloscope triggers, or evaluating digitizer.<screen_by> against the
    coincidence trigger device when `coincidence_positions` is given), and
    records `pre_screened_by` and `pre_screened_skipped` on the HDF5 file and
    slice notes.

    With the setting record_steps (current.record_steps of config.json, true,
    or null or left out) the step record drift_steps.h5 is written beside it."""
    record_steps = kwargs.get("record_steps")
    if record_steps is not None and record_steps is not True:
        raise ValueError(
            f"current.record_steps is {record_steps!r}: write true for the step record, or leave the key out (null) for none"
        )
    name = "current" if position is None else f"current.{position}"
    label = position if detector is None else detector
    device = kwargs.get("_files", {}).get("device")
    my_d = signal_device(device, kwargs.get("det_name")) if device is not None else None
    deposits_path = output(kwargs, "deposit")
    deposits = read_deposits(deposits_path)
    events = deposits.events
    if label is None and not events:
        raise ValueError(
            f"{deposits_path} holds no event: there is no current to write"
        )
    if label is not None:
        events = drifted(deposits, label)
    elif ONE in deposits.windows:
        events = [record for record in events if hits_slot(deposits, record, ONE)]
    if not events and position is None:
        return {"events": 0, "ended": True}
    extra_attrs: dict[str, object] | None = None
    notes: dict[str, object] | None = None
    if screen_by is not None:
        total_before = len(events)
        kept = screened_events(
            kwargs, screen_by, coincidence_positions=coincidence_positions
        )
        events = [record for record in events if record.event in kept]
        skipped = total_before - len(events)
        extra_attrs = {
            "pre_screened_by": str(screen_by),
            "pre_screened_skipped": int(skipped),
        }
        notes = {
            "pre_screened_by": str(screen_by),
            "pre_screened_skipped": int(skipped),
            **({} if events else {"events": 0}),
        }
    if my_d is None:
        my_d = signal_device(kwargs["_files"]["device"], kwargs["det_name"])
    field = solved(my_d, kwargs) if events else None
    field_loader = None
    if events and isinstance(field, (devfield.DevsimField, devfield.AssembledField)):
        # Pin the node actually loaded, even if a newer one becomes ready.
        section = (
            field.sections[0][1]
            if isinstance(field, devfield.AssembledField)
            else field
        )
        directory = Path(section._doping_file).parent
        field_loader = _SolvedFieldLoader(
            my_d,
            str(directory.resolve()),
            kwargs.get("bias"),
            kwargs.get("irradiation_flux"),
        )
    write_induced_currents(
        deposits_path,
        output(kwargs, name),
        my_d,
        field,
        int(kwargs["plots"]),
        plots(kwargs, name),
        detector=label,
        seed=kwargs.get("seed"),
        events=events,
        record_steps=record_steps is True,
        extra_attrs=extra_attrs,
        field_loader=field_loader,
    )
    if notes is not None:
        return notes
    return None if events else {"events": 0}

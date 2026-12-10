"""The currents slice of a signal job, and the solved field it drifts in."""

from raser.core.current.cal_current import write_induced_currents
from raser.core.deposit.deposits import read_deposits
from raser.core.field import devsim_field as devfield
from raser.lifecycle.experiment import ONE
from raser.stages.field import folder_of
from raser.stages.field import signal_device
from raser.stages.files import field_project
from raser.stages.files import output
from raser.stages.files import plots


def solved(my_d, kwargs):
    """The solved field of the device at its bias; the flux is of the field
    the run takes, not of the device."""
    flux = my_d.irradiation_flux
    if kwargs.get("irradiation_flux") is not None:
        flux = float(kwargs["irradiation_flux"])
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
    with field_project(kwargs):
        directory = folder_of(kwargs)
    return devfield.DevsimField(
        my_d.device,
        my_d.voltage,
        electrodes,
        irradiation_flux=flux,
        bounds=my_d.bound,
        field_directory=directory,
        interpolation_bins=my_d.device_dict.get("field_interpolation_bins"),
        pitch=pitch,
        electrode_counts=electrode_counts,
    )


def currents(kwargs, position=None, *, detector=None):
    """The deposits drifted in the solved field of the device: current_<job>.h5,
    and the pictures of the first `plots` events in plots/ of its node.

    With a position, the deposits of that position of the device: the slice
    current.<position>, its file and pictures named so. Use the slot's
    energy window before loading the field, even for a single device."""
    name = "current" if position is None else f"current.{position}"
    label = position if detector is None else detector
    device = kwargs.get("_files", {}).get("device")
    my_d = signal_device(device, kwargs.get("det_name")) if device is not None else None
    deposits_path = output(kwargs, "deposit")
    deposits = read_deposits(deposits_path)
    events = deposits.events
    if label is None and not events:
        raise ValueError(f"{deposits_path} holds no event: there is no current to write")
    if label is not None:
        events = [record for record in events if label in record.detector]
    slot = ONE if label is None else label
    if slot in deposits.windows:
        low, high = deposits.windows[slot]
        events = [record for record in events if _in_window(record, slot, low, high)]
    if not events:
        return {"events": 0, "ended": True} if position is None else {"events": 0}
    if my_d is None:
        my_d = signal_device(kwargs["_files"]["device"], kwargs["det_name"])
    write_induced_currents(
        deposits_path,
        output(kwargs, name),
        my_d,
        solved(my_d, kwargs),
        int(kwargs["plots"]),
        plots(kwargs, name),
        detector=label,
        seed=kwargs.get("seed"),
        events=events,
    )
    return None


def _in_window(record, slot, low, high):
    energy = sum(
        energy for label, energy in zip(record.detector, record.e, strict=True) if label == slot
    )
    return energy > 0 and (low is None or low <= energy) and (high is None or energy <= high)

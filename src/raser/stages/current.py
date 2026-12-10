"""The currents slice of a signal job, and the solved field it drifts in."""

from raser.core.current.cal_current import write_induced_currents
from raser.core.deposit.deposits import read_deposits
from raser.core.field import devsim_field as devfield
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
    current.<position>, its file and pictures named so; a position with no
    deposit in the job leaves no file and {"events": 0} with its mark."""
    name = "current" if position is None else f"current.{position}"
    label = position if detector is None else detector
    device = kwargs.get("_files", {}).get("device")
    my_d = signal_device(device, kwargs.get("det_name")) if device is not None else None
    if label is not None and not any(label in record.detector for record in read_deposits(output(kwargs, "deposit")).events):
        return {"events": 0}
    if my_d is None:
        my_d = signal_device(kwargs["_files"]["device"], kwargs["det_name"])
    options = {} if label is None else {"detector": label}
    if "seed" in kwargs and kwargs["seed"] is not None:
        options["seed"] = kwargs["seed"]
    write_induced_currents(
        output(kwargs, "deposit"),
        output(kwargs, name),
        my_d,
        solved(my_d, kwargs),
        int(kwargs["plots"]),
        plots(kwargs, name),
        **options,
    )
    return None

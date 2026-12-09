"""The deposit and current slices of a TCT job: one laser pulse, event 0.

Written into the nodes of the job:
    deposit.h5   the carrier groups of the pulse, with the pictures of the pairs
    current.h5   the currents they induce, convolved with the time pulse
"""

from raser.core.current.cal_current import write_laser_deposit_currents
from raser.core.deposit.deposits import write_deposits
from raser.core.deposit.laser import LaserInjection
from raser.lifecycle.slices import Ended
from raser.stages.current import solved
from raser.stages.field import signal_device
from raser.stages.files import output
from raser.stages.files import plots


def deposits(kwargs):
    """The carrier groups of the laser pulse in the device: deposit.h5, and
    the pictures of the pairs in plots/ of its node. A pulse that makes no
    pair, such as one of no energy or one beside the device, records no
    event and ends the job here."""
    files = kwargs["_files"]
    my_d = signal_device(files["device"], kwargs.get("det_name"))
    my_l = LaserInjection(my_d, dict(files["laser"]), kwargs["laser"])
    print(
        f"laser {kwargs['laser']}: {my_l.direction}, {my_l.wavelength * 1e3:.0f} nm, "
        f"focus at x, y, z = {my_l.fx_abs:.6g}, {my_l.fy_abs:.6g}, {my_l.fz_abs:.6g} um "
        f"(fx_rel, fy_rel, fz_rel = {my_l.fx_rel:.6g}, {my_l.fy_rel:.6g}, {my_l.fz_rel:.6g})"
    )
    pulse = my_l.deposits()
    write_deposits(output(kwargs, "deposit"), pulse)
    if not pulse.events:
        raise Ended
    path = plots(kwargs, "deposit")
    my_l.draw_nocarrier3D(path)
    my_l.draw_nocarrier2D(path)


def currents(kwargs):
    """The groups of deposit.h5 drifted in the solved field of the device,
    without diffusion, and convolved with the time pulse of the laser:
    current.h5, and the picture of the currents in plots/ of its node."""
    files = kwargs["_files"]
    my_d = signal_device(files["device"], kwargs.get("det_name"))
    write_laser_deposit_currents(
        output(kwargs, "deposit"),
        output(kwargs, "current"),
        my_d,
        solved(my_d, kwargs),
        files["laser"]["temporal_FWHM"],
        plots(kwargs, "current"),
    )

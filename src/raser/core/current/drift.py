"""Drift of a cluster of charge carriers through a detector."""

import logging
import math
from dataclasses import dataclass

import numpy as np

from raser.core.device.geometry import OutsideSection, layout_rows
from raser.core.model.constants import BOLTZMANN_EV_PER_K
from raser.core.model.constants import ELEMENTARY_CHARGE_C
from raser.core.model.material import Material
from raser.supports.seeding import stream

from .trapping import Trapping, survivors, survivors_and_ends, survivors_at

kboltz = BOLTZMANN_EV_PER_K  # eV/K
e0 = ELEMENTARY_CHARGE_C  # C
min_intensity = 1  # V/cm, a carrier in a field not above this stops
depth_step = 0.1  # um, the spacing of the points along the depth the estimate of max_drift_time sums over
margin = 10  # the estimate of max_drift_time is this times the longer drift through the thickness

logger = logging.getLogger(__name__)


@dataclass
class Drifted:
    """Clusters of carriers of one sign after their drift, one entry each."""

    carriers: list  # number of carriers of each, with their sign
    paths: list  # what `drift` returns: arrays (points, 4) of x, y, z [um], t [s]
    reasons: list  # why each stopped
    # Signed step-average counts for each cluster, or None if loss is inactive.
    remaining: list
    # Signed counts at stop time, or None if loss is inactive.
    end_remaining: list | None = None
    # Sampled counts for planar gain crossings exactly at a step end.
    planar_end_counts: dict[int, float] | None = None
    # Signed counts at the end of every step of each cluster, kept only for
    # the step record; None when it is not asked for or loss is inactive.
    step_ends: list | None = None


@dataclass
class Cluster:
    """A cluster of carriers on its way through the detector."""

    carriers: float  # number of carriers, with their sign
    position: list  # x, y, z [um]
    t: float  # [s]
    start: float  # when it set off [s]
    path: list  # the points (x, y, z [um], t [s]) it has passed, the start first
    reason: str | None = None  # why it stopped; None while it drifts

    # Lateral limits of the original row, including the last in-row point
    # at an open boundary. A diffusing carrier cannot jump to another row.
    lateral_limits: tuple[tuple[int, float, float], ...] = ()

    @classmethod
    def starting(cls, x, y, z, t, carriers):
        """A cluster of `carriers` carriers at x, y, z [um] and time t [s]."""
        return cls(carriers, [x, y, z], t, t, [(x, y, z, t)])


def drift(x, y, z, t, carriers, my_d, my_f, mobility, delta_t, max_drift_time, diffusion=True, *, rng=None):
    """Path of one cluster of carriers and why it stopped.

    The cluster starts at x, y, z [um] and time t [s]; the sign of `carriers`,
    their number, tells holes from electrons. Each step of `delta_t` [s] moves it along
    the field of `my_f` [V/cm] with `mobility(temperature, doping, charge,
    field)` [cm^2/V/s]. With `diffusion` each step also moves it at random,
    by a Gaussian of variance 2 D delta_t on each axis, D = mobility kT/e,
    drawn from the random stream "drift"; the cluster diffuses as one
    carrier. Without it the stream is not asked.

    Returns the path, an array (points, 4) of x, y, z [um] and t [s], and
    one of
        left_device  the path ends where it crosses the surface of `my_d`,
                     at the time of the crossing
        collected    the cluster is where `my_f` says the device conducts
        low_field    the field is not above min_intensity
        no_field     the field has no value at the position
        time_out     `max_drift_time` [s] has passed since it set off

    A field that is not finite where the cluster is raises ValueError,
    which names the position.
    """
    cluster = Cluster.starting(x, y, z, t, carriers)
    while cluster.reason is None:
        advance(cluster, my_d, my_f, mobility, delta_t, max_drift_time, diffusion, rng=rng)
    return np.array(cluster.path), cluster.reason


def max_drift_time_of(my_d, my_f, mobility):
    """How long [s] a cluster may drift before it stops as "time_out".

    The key `max_drift_time_ns` [ns] of the device file if it has one, which
    must be a positive finite number. Otherwise `margin` times the longer of
    the times electrons and holes take to drift through the thickness along
    depth lines of the device: the sum over points `depth_step` [um] apart of
    dz / (mobility |E|), the points where |E| is above min_intensity only. A
    1D device has one line at its middle; a 2D device samples the middle and
    the quarter points of x, a 3D device those of x and y (up to 3 x 3), and
    the largest time of the lines is taken. Estimates for a field are keyed by
    mobility, temperature and device dimensions, and logged when calculated.
    """
    given = getattr(my_d, "max_drift_time_ns", None)
    if given is not None:
        if isinstance(given, bool) or not isinstance(given, (int, float)) or not math.isfinite(given) or given <= 0:
            raise ValueError(
                "max_drift_time_ns of {} must be a positive finite number in ns, not {}".format(
                    my_d.det_name, given
                )
            )
        return float(given) * 1e-9
    owner = getattr(mobility, "__self__", None)
    function = getattr(mobility, "__func__", None)
    if isinstance(owner, Material) and function is Material.cal_mobility:
        mobility_key = (owner.mat_name, owner.mobility_model)
        owner = None
    else:
        owner = mobility if function is None else owner
        mobility_key = (id(owner), function)
    depth = getattr(my_f, "active_depth_um", None) or my_d.l_z
    key = (mobility_key, my_d.temperature, my_d.l_x, my_d.l_y, depth)
    estimates = getattr(my_f, "_estimated_max_drift_times", None)
    if estimates is not None and key in estimates:
        return estimates[key][1]
    count = math.ceil(depth / depth_step)
    dz = depth / count
    axes = getattr(my_f, "axes", ("z",))
    xs = (my_d.l_x / 2,) if len(axes) == 1 else (my_d.l_x / 4, my_d.l_x / 2, 3 * my_d.l_x / 4)
    ys = (my_d.l_y / 2,) if len(axes) < 3 else (my_d.l_y / 4, my_d.l_y / 2, 3 * my_d.l_y / 4)
    if rows := layout_rows(my_d):
        ys = (sum(rows[0].central_y_um) / 2,)
    times = {"electrons": 0.0, "holes": 0.0}
    for x in xs:
        for y in ys:
            fields, dopings = [], []
            for k in range(count):
                z = (k + 0.5) * dz
                try:
                    field = math.hypot(*my_f.get_e_field(x, y, z))
                except ValueError:
                    continue
                if field > min_intensity:  # false for a field that is not a number
                    fields.append(field)
                    dopings.append(float(my_f.get_doping(x, y, z)))
            if not fields:
                continue
            for name, charge in (("electrons", -1), ("holes", 1)):
                times[name] = max(times[name], 1e-4 * dz * sum(
                    1.0 / (mobility(my_d.temperature, doping, charge, field) * field)
                    for field, doping in zip(fields, dopings)
                ))
    if not any(times.values()):
        raise ValueError(
            "{} has no field above {} V/cm along its depth at the bias {} V: "
            "give max_drift_time_ns in the device file".format(my_d.det_name, min_intensity, my_d.voltage)
        )
    estimate = margin * max(times.values())
    logger.info(
        "max_drift_time estimated: electrons %.4g s, holes %.4g s through the thickness, taken %.4g s",
        times["electrons"], times["holes"], estimate,
    )
    if estimates is None:
        estimates = {}
        try:
            my_f._estimated_max_drift_times = estimates
        except (AttributeError, TypeError):
            return estimate
    # Keep custom owners alive with their entries so their ids cannot be reused.
    estimates[key] = (owner, estimate)
    return estimate


def advance(cluster, my_d, my_f, mobility, delta_t, max_drift_time, diffusion=True, *, rng=None):
    """One step of `drift` for a cluster that has not stopped.

    Either the cluster moves by one step, of `delta_t` or less where it
    reaches `max_drift_time` or crosses the surface of `my_d`, and its path
    gains the point it reaches; or it stops where it is and `reason` says
    why. The arguments and the reasons are those of `drift`.
    """
    if isinstance(delta_t, bool) or not isinstance(delta_t, (int, float)) or not math.isfinite(delta_t) or delta_t <= 0:
        raise ValueError(f"delta_t must be a positive finite number in s, not {delta_t!r}")
    if isinstance(max_drift_time, bool) or not isinstance(max_drift_time, (int, float)) or not math.isfinite(max_drift_time):
        raise ValueError(f"max_drift_time must be a finite number in s, not {max_drift_time!r}")
    active_depth = getattr(my_f, "active_depth_um", None)
    size = (my_d.l_x, my_d.l_y, float(active_depth) if active_depth is not None else my_d.l_z)
    sign = 1 if cluster.carriers > 0 else -1
    position = cluster.position
    t_stop = cluster.start + max_drift_time
    remaining_time = t_stop - cluster.t
    if remaining_time <= 0:
        cluster.reason = "time_out"
        return
    if cluster.t == cluster.start and layout_rows(my_d) and getattr(my_f, "joined", None) is None:
        try:
            name = my_f.section_at(*position)
        except OutsideSection:
            cluster.reason = "no_field"
            return
        placement = dict(my_f.sections)[name].placement
        limits = []
        for axis, low, high in placement.valid_um:
            if axis == "z":
                continue  # the depth limit is already in size
            if axis in placement.open_axes:
                low, high = math.nextafter(low, high), math.nextafter(high, low)
            limits.append(("xy".index(axis), low, high))
        cluster.lateral_limits = tuple(limits)
    if my_f.get_conductive(*position):
        cluster.reason = "collected"
        return
    try:
        field = my_f.get_e_field(*position)
    except ValueError:
        cluster.reason = "no_field"
        return
    if not all(math.isfinite(component) for component in field):
        raise ValueError(
            "the field at x, y, z = {:.4f}, {:.4f}, {:.4f} um is {} V/cm: "
            "a carrier cannot drift in it".format(*position, field)
        )
    intensity = math.hypot(*field)
    if intensity <= min_intensity:
        cluster.reason = "low_field"
        return
    dt_eff = min(delta_t, remaining_time)
    doping = float(my_f.get_doping(*position))
    mu = mobility(my_d.temperature, doping, cluster.carriers, intensity)
    step = [sign * component * mu * dt_eff * 1e4 for component in field]  # um
    if diffusion:
        sigma = math.sqrt(2.0 * kboltz * my_d.temperature * mu * dt_eff) * 1e4  # um
        generator = stream("drift") if rng is None else rng
        step = [move + generator.Gaus(0.0, sigma) for move in step]

    # the share of the step that lies inside the device
    inside = 1.0
    crossings = []
    for axis, (here, move, length) in enumerate(zip(position, step, size)):
        if here + move < 0:
            face = 0.0
        elif here + move > length:
            face = length
        else:
            continue
        fraction = (face - here) / move
        crossings.append((axis, fraction, face))
        inside = min(inside, fraction)
    reason = "left_device"
    for axis, low, high in cluster.lateral_limits:
        here, move = position[axis], step[axis]
        if low <= here + move <= high or not move:
            continue
        face = low if move < 0 else high
        fraction = (face - here) / move
        if fraction < inside:
            crossings.append((axis, fraction, face))
            inside = fraction
            reason = "no_field"
    next_time = t_stop if inside == 1 and dt_eff == remaining_time else cluster.t + dt_eff * inside
    next_time = min(next_time, t_stop)
    if next_time > cluster.t:
        cluster.position = [
            min(max(here + move * inside, 0.0), length)
            if 0.0 <= here <= length
            else here + move * inside
            for here, move, length in zip(position, step, size)
        ]
        for axis, fraction, face in crossings:
            if fraction == inside:
                cluster.position[axis] = face
        cluster.t = next_time
        cluster.path.append((*cluster.position, cluster.t))
    elif inside == 1:
        cluster.reason = "time_out"
    if inside < 1:
        cluster.reason = reason
    elif cluster.t == t_stop:
        cluster.reason = "time_out"


def induced_charges(path, carriers, my_f, electrode, offset=(0.0, 0.0)):
    """Charge that each step of a path induces on one electrode [C].

    `path` is what `drift` returns, `carriers` the number of carriers of the
    cluster with their sign, one number or one for each step as `surviving`
    gives, `electrode` the number of the electrode in `my_f`. By the
    Shockley-Ramo theorem a step from a to b induces
    charge e0 (U_w(b) - U_w(a)), U_w the weighting potential of the
    electrode.

    Where equal electrodes repeat, `my_f` holds the weighting potential of
    one of them, and `offset` [um] gives the x and y of the electrode
    asked for minus those of that one: its weighting potential is the one
    of `my_f` moved by `offset`.
    """
    # the field is asked at the point itself, so that what it covers is judged there
    moved = (offset,) if any(offset) else ()
    potential = np.array([my_f.get_w_p(x, y, z, electrode, *moved) for x, y, z, _ in path])
    return carriers * e0 * np.diff(potential)


def surviving(path, carriers, my_f, trapping=None, *, rng=None, spatial_seed=None):
    """Step-average carriers of a cluster not yet lost.

    `trapping` is a `Trapping`; without it the carriers are trapped at the
    rate of `my_f` [1/s] for holes or electrons, by the sign of `carriers`,
    read at the start of each step and held over the step. See
    `trapping.survivors` for the other ways to lose them.
    """
    return survivors(path, carriers, my_f, Trapping() if trapping is None else trapping, rng=rng, spatial_seed=spatial_seed)


def surviving_and_ends(path, carriers, my_f, trapping=None, *, rng=None, spatial_seed=None):
    """Return the step averages and step-end counts for a cluster."""
    return survivors_and_ends(
        path,
        carriers,
        my_f,
        Trapping() if trapping is None else trapping,
        rng=rng,
        spatial_seed=spatial_seed,
    )


def surviving_at(path, carriers, my_f, step, fraction, trapping=None, *, spatial_seed=None):
    """Carriers of a cluster not yet lost `fraction` of the way through
    step `step` of its path, with the rates `surviving` takes."""
    return survivors_at(path, carriers, my_f, Trapping() if trapping is None else trapping, step, fraction, spatial_seed=spatial_seed)

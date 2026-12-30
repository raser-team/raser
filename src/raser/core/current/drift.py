"""Drift of a cluster of charge carriers through a detector."""

import ast
from bisect import bisect_left
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
import logging
import math
from types import CodeType
from typing import Any

import numpy as np

from raser.core.device.geometry import OutsideSection, layout_rows
from raser.core.field.devsim_field import DevsimField
from raser.core.field.interpolation import _Linear1D
from raser.core.model.constants import BOLTZMANN_EV_PER_K
from raser.core.model.constants import ELEMENTARY_CHARGE_C
from raser.core.model.material import Material
from raser.supports.seeding import SeededGenerator, stream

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


def _explicit_max_drift_time_s(my_d) -> float | None:
    """Validated device-file ``max_drift_time_ns`` in seconds, or ``None``."""
    given = getattr(my_d, "max_drift_time_ns", None)
    if given is None:
        return None
    if (
        isinstance(given, bool)
        or not isinstance(given, (int, float))
        or not math.isfinite(given)
        or given <= 0
    ):
        raise ValueError(
            "max_drift_time_ns of {} must be a positive finite number in ns, not {}".format(
                my_d.det_name, given
            )
        )
    return float(given) * 1e-9


def _transit_times(my_d, my_f, mobility) -> tuple[float, float]:
    """Zero-diffusion transit times ``(electrons_s, holes_s)`` across the active
    thickness along representative depth lines of ``my_f``."""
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
    estimates = getattr(my_f, "_estimated_transit_times", None)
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
    pair = (times["electrons"], times["holes"])
    if estimates is None:
        estimates = {}
        try:
            my_f._estimated_transit_times = estimates
        except (AttributeError, TypeError):
            return pair
    # Keep custom owners alive with their entries so their ids cannot be reused.
    estimates[key] = (owner, pair)
    return pair


def drift_window_margin_of(my_d, my_f, mobility) -> float:
    """Physical upper-bound drift duration [s] used to size a pre-screened
    readout window before currents are simulated.

    Returns the device file's ``max_drift_time_ns`` when given. Otherwise
    integrates zero-diffusion electron and hole transit times ``(t_e, t_h)``
    across the active thickness of ``my_f`` and applies a 2x diffusion safety
    factor: ``2 * (t_e + t_h)`` for avalanche devices (primary carrier plus
    secondary opposite-sign return drift) and ``2 * max(t_e, t_h)`` for
    non-avalanche devices.
    """
    explicit = _explicit_max_drift_time_s(my_d)
    if explicit is not None:
        return explicit
    t_e, t_h = _transit_times(my_d, my_f, mobility)
    if getattr(my_d, "has_avalanche", False):
        return 2.0 * (t_e + t_h)
    return 2.0 * max(t_e, t_h)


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
    explicit = _explicit_max_drift_time_s(my_d)
    if explicit is not None:
        return explicit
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
    t_e, t_h = _transit_times(my_d, my_f, mobility)
    estimate = margin * max(t_e, t_h)
    logger.info(
        "max_drift_time estimated: electrons %.4g s, holes %.4g s through the thickness, taken %.4g s",
        t_e, t_h, estimate,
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
    if cluster.t == cluster.start and layout_rows(my_d):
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


_Linear1DTable = tuple[np.ndarray, np.ndarray, np.ndarray, float, float, float]
_SCALAR_MOBILITY_FUNCS: dict[str, Any] = {
    "abs": abs, "exp": math.exp, "log": math.log, "pow": math.pow, "tanh": math.tanh,
}
_VEC_MOBILITY_GLOBALS: dict[str, Any] = {
    "__builtins__": {}, "abs": np.abs, "exp": np.exp, "log": np.log,
    "pow": np.power, "tanh": np.tanh, "ifelse": np.where,
}
_FIELD_METHODS = ("get_e_field", "get_doping", "get_conductive", "get_w_p")


@lru_cache(maxsize=64)
def _compile_vector_mobility(text: str, temperature: float) -> CodeType:
    """Compile a `Formula.text` mobility expression to NumPy bytecode with `T` folded."""
    tree = ast.parse(text.replace("^", "**"), mode="eval")

    class _FoldT(ast.NodeTransformer):
        def visit_Name(self, node: ast.Name) -> ast.AST:
            return ast.copy_location(ast.Constant(value=temperature), node) if node.id == "T" else node

        def generic_visit(self, node: ast.AST) -> ast.AST:
            node = super().generic_visit(node)
            try:
                if (
                    (isinstance(node, ast.UnaryOp) and isinstance(node.operand, ast.Constant))
                    or (
                        isinstance(node, ast.BinOp)
                        and isinstance(node.left, ast.Constant)
                        and isinstance(node.right, ast.Constant)
                    )
                ):
                    expr = ast.fix_missing_locations(ast.Expression(node))
                    val = eval(compile(expr, "<fold>", "eval"), {"__builtins__": {}})
                    return ast.copy_location(ast.Constant(value=val), node)
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id in _SCALAR_MOBILITY_FUNCS
                    and not node.keywords
                    and all(isinstance(arg, ast.Constant) for arg in node.args)
                ):
                    args = [arg.value for arg in node.args if isinstance(arg, ast.Constant)]
                    return ast.copy_location(ast.Constant(value=_SCALAR_MOBILITY_FUNCS[node.func.id](*args)), node)
            except (ArithmeticError, TypeError, ValueError):
                return node
            return node

    return compile(ast.fix_missing_locations(_FoldT().visit(tree)), "<vector_mobility>", "eval")


def _eval_vec_mobility(
    code: CodeType, formula: Any, temperature: float, doping: np.ndarray, electric_field: np.ndarray
) -> np.ndarray:
    with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
        result = np.asarray(eval(code, _VEC_MOBILITY_GLOBALS, {"N": doping, "E": electric_field}), dtype=np.float64)
    if result.ndim == 0:
        result = np.full(len(electric_field), float(result), dtype=np.float64)
    if not np.all(np.isfinite(result)):
        result = result.copy()
        for idx in np.flatnonzero(~np.isfinite(result)).tolist():
            result[idx] = float(formula.value(T=temperature, N=float(doping[idx]), E=float(electric_field[idx])))
    return result


def is_standard_material_mobility(mobility: Any, *, log_ineligible: bool = False) -> bool:
    """Whether `mobility` is the built-in bound `Material.cal_mobility` method."""
    owner = getattr(mobility, "__self__", None)
    function = getattr(mobility, "__func__", None)
    ok = isinstance(owner, Material) and function is Material.cal_mobility
    if not ok and log_ineligible:
        logger.debug("1D planar fast path not used: custom mobility callable %r", mobility)
    return ok


def _planar_1d_field_ineligible_reason(my_f: Any) -> str | None:
    if type(my_f) is not DevsimField:
        return f"field type is {type(my_f).__name__}, not DevsimField"
    if my_f.axes != ("z",):
        return f"field axes are {my_f.axes!r}, not ('z',)"
    placement = my_f.placement
    if placement.valid_um or placement._moves or placement._folds:
        return f"non-standard placement {placement!r}"
    overridden = [name for name in _FIELD_METHODS if name in my_f.__dict__]
    if overridden:
        return f"instance overrides {overridden} on {my_f.name}"
    return None


def _is_standard_planar_1d_devsim(my_f: Any) -> bool:
    return _planar_1d_field_ineligible_reason(my_f) is None


def _linear_1d_table(interp: Any, ranges: Any) -> _Linear1DTable | None:
    if not isinstance(interp, _Linear1D) or interp._slopes is None or len(interp.x) < 2:
        return None
    if ranges is None or len(ranges) != 1:
        return None
    lo, hi = float(ranges[0][0]), float(ranges[0][1])
    xs = np.asarray(interp.x, dtype=np.float64)
    if not (lo < hi and xs[0] == lo and xs[-1] == hi):
        return None
    tol = 1e-12 * max(hi - lo, abs(lo), abs(hi), 1e-12)
    return xs, np.asarray(interp.y, dtype=np.float64), np.asarray(interp._slopes, dtype=np.float64), lo, hi, tol


def _lookup_1d_linear(
    table: _Linear1DTable, u: np.ndarray, quantity: str, field: DevsimField, x: np.ndarray, y: np.ndarray, z: np.ndarray
) -> np.ndarray:
    xs, ys, slopes, lo, hi, tol = table
    finite = np.isfinite(x) & np.isfinite(y) & np.isfinite(z)
    out = (~finite) | (u < lo - tol) | (u > hi + tol)
    uc = np.clip(np.where(finite, u, lo), lo, hi)
    idx = np.minimum(np.searchsorted(xs, uc, side="right") - 1, len(xs) - 2)
    values = np.where(uc == xs[-1], ys[-1], ys[idx] + (uc - xs[idx]) * slopes[idx])
    bad = out | (~np.isfinite(values))
    if np.any(bad):
        for k in np.flatnonzero(bad).tolist():
            detail = (
                "coordinate is not finite"
                if not finite[k]
                else (
                    f"outside its mesh along z: from {lo * 1e4:g} to {hi * 1e4:g} um"
                    if out[k]
                    else f"interpolation result is not a finite number: {values[k]}"
                )
            )
            logger.warning(
                "the %s of %s at %s V cannot be read at x, y, z = %g, %g, %g um: %s",
                quantity, field.name, field.voltage, x[k], y[k], z[k], detail,
            )
        values = np.where(bad, 0.0, values)
    return values


def _eval_wp_1d(table: _Linear1DTable, path: np.ndarray) -> np.ndarray:
    if len(path) == 0:
        return np.empty(0, dtype=np.float64)
    xs, ys, slopes, lo, hi, tol = table
    finite = np.isfinite(path[:, 0]) & np.isfinite(path[:, 1]) & np.isfinite(path[:, 2])
    u = path[:, 2] / 1e4
    inside = finite & (u >= lo - tol) & (u <= hi + tol)
    uc = np.clip(np.where(inside, u, lo), lo, hi)
    idx = np.minimum(np.searchsorted(xs, uc, side="right") - 1, len(xs) - 2)
    uw = np.where(uc == xs[-1], ys[-1], ys[idx] + (uc - xs[idx]) * slopes[idx])
    return np.where(inside & np.isfinite(uw), np.clip(uw, 0.0, 1.0), 0.0)


class _Planar1DField:
    """Pre-extracted 1D z-axis mesh tables for a standard planar `DevsimField`."""

    def __init__(self, my_f: DevsimField, pot_table: _Linear1DTable, dop_table: _Linear1DTable):
        self.field = my_f
        self.pot_table = pot_table
        self.dop_table = dop_table
        self.ez_cells = -pot_table[2]
        self.same_dop_mesh = (
            len(dop_table[0]) == len(pot_table[0])
            and dop_table[3] == pot_table[3]
            and dop_table[4] == pot_table[4]
            and bool(np.array_equal(dop_table[0], pot_table[0]))
        )
        self.cond_line = np.asarray(my_f.conductive_line, dtype=np.float64)
        cond_sorted = np.asarray(my_f.conductive_values[my_f.conductive_order], dtype=bool)
        self.cond_interval = (
            cond_sorted[:-1] & cond_sorted[1:] if len(self.cond_line) >= 2 else np.empty(0, dtype=bool)
        )
        self.cond_lo = bool(my_f.conductive_values[my_f.conductive_nodes.query((float(self.cond_line[0]),))[1]])
        self.cond_hi = bool(my_f.conductive_values[my_f.conductive_nodes.query((float(self.cond_line[-1]),))[1]])
        self.cond_lookup = np.concatenate(([self.cond_lo], self.cond_interval, [self.cond_hi]))
        self.has_conductive = bool(self.cond_lookup.any())
        self._cond_line_list: list[float] = self.cond_line.tolist()
        self._cond_interval_list: list[bool] = self.cond_interval.tolist()
        self.same_cond_mesh = len(self.cond_line) == len(pot_table[0]) and bool(
            np.array_equal(self.cond_line, pot_table[0])
        )
        self._wp_tables: dict[int, _Linear1DTable | None] = {}
        self._trap_tables: dict[str, _Linear1DTable | None] = {}

    def is_conductive(self, x: float, y: float, z: float) -> bool:
        if not self.has_conductive:
            return False
        u = z / 1e4
        if not math.isfinite(u):
            return bool(self.field.get_conductive(x, y, z))
        after = bisect_left(self._cond_line_list, u)
        if 0 < after < len(self._cond_line_list):
            return self._cond_interval_list[after - 1]
        return self.cond_lo if after == 0 else self.cond_hi

    def weighting_potential(self, path: np.ndarray, electrode: int) -> np.ndarray | None:
        if electrode not in self._wp_tables:
            wps = self.field.WeightingPotential
            ranges = self.field._weighting_ranges_list
            if 0 <= electrode < min(len(wps), len(ranges)):
                self._wp_tables[electrode] = _linear_1d_table(wps[electrode], ranges[electrode])
            else:
                self._wp_tables[electrode] = None
        table = self._wp_tables[electrode]
        return None if table is None else _eval_wp_1d(table, path)

    def induced_charges(self, path: np.ndarray, carriers: Any, electrode: int) -> np.ndarray | None:
        potential = self.weighting_potential(path, electrode)
        return None if potential is None else carriers * e0 * np.diff(potential)

    def trap_rate_lookup(self, carriers: float) -> Callable[[np.ndarray, str], np.ndarray] | None:
        """Return a vectorized 1D trapping-rate lookup for `trapping.trap_rates`, or None."""
        carrier = "hole" if carriers > 0 else "electron"
        method = "get_trap_h" if carrier == "hole" else "get_trap_e"
        if not self.field.has_trapping:
            return None
        if method in self.field.__dict__:
            logger.debug("1D planar trapping lookup skipped: instance overrides %s on %s", method, self.field.name)
            return None
        if carrier not in self._trap_tables:
            interp = self.field.TrappingRate_p if carrier == "hole" else self.field.TrappingRate_n
            ranges = self.field.trap_p_ranges if carrier == "hole" else self.field.trap_n_ranges
            self._trap_tables[carrier] = _linear_1d_table(interp, ranges)
        table = self._trap_tables[carrier]
        if table is None:
            return None
        qty = "hole trapping rate" if carrier == "hole" else "electron trapping rate"

        def _lookup(starts: np.ndarray, _carrier: str) -> np.ndarray:
            return _lookup_1d_linear(
                table, starts[:, 2] / 1e4, qty, self.field, starts[:, 0], starts[:, 1], starts[:, 2]
            )

        return _lookup


def planar_1d_field(my_d: Any, my_f: Any) -> _Planar1DField | None:
    """Return a fast 1D z-axis table view for an eligible standard planar `DevsimField`, or None."""
    reason = _planar_1d_field_ineligible_reason(my_f)
    if reason is not None:
        logger.debug("1D planar fast path not used: %s", reason)
        return None
    if layout_rows(my_d):
        logger.debug("1D planar fast path not used: multi-row device %s", my_d.det_name)
        return None
    pot_table = _linear_1d_table(my_f.Potential, my_f.potential_ranges)
    dop_table = _linear_1d_table(my_f.Doping, my_f.doping_ranges)
    cond_line = my_f.conductive_line
    if pot_table is None or dop_table is None:
        logger.debug("1D planar fast path not used: non-strict 1D potential/doping table on %s", my_f.name)
        return None
    if len(cond_line) < 1 or (
        len(cond_line) >= 2 and not (cond_line[0] < cond_line[1] and cond_line[-2] < cond_line[-1])
    ):
        logger.debug("1D planar fast path not used: non-unique conductive boundary nodes on %s", my_f.name)
        return None
    return _Planar1DField(my_f, pot_table, dop_table)


def _clip_axis(
    pos: np.ndarray, move: np.ndarray, low: np.ndarray, high: np.ndarray, lim: float
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    hit = low | high
    face = np.where(low, 0.0, lim)
    frac = np.where(hit, (face - pos) / np.where(hit, move, 1.0), 1.0)
    return hit, face, frac


def drift_planar_1d(
    starts,
    carriers,
    my_d,
    my_f,
    planar: _Planar1DField,
    mobility,
    delta_t,
    max_drift_time,
    diffusion: bool = True,
    *,
    rng=None,
) -> tuple[list[np.ndarray], list[str]]:
    """Vectorized batch drift for a standard 1D planar `DevsimField`.

    Steps all active clusters synchronously in NumPy with the exact step size,
    cutoffs, boundary clipping, and stop reasons of `advance`. With `diffusion=True`,
    each step draws `(n_active, 3)` standard normals in ascending cluster-index order
    from the carrier subprocess generator. Returns `(paths, reasons)`.
    """
    if isinstance(delta_t, bool) or not isinstance(delta_t, (int, float)) or not math.isfinite(delta_t) or delta_t <= 0:
        raise ValueError(f"delta_t must be a positive finite number in s, not {delta_t!r}")
    if (
        isinstance(max_drift_time, bool)
        or not isinstance(max_drift_time, (int, float))
        or not math.isfinite(max_drift_time)
    ):
        raise ValueError(f"max_drift_time must be a finite number in s, not {max_drift_time!r}")
    if not is_standard_material_mobility(mobility):
        raise ValueError(f"drift_planar_1d requires built-in Material.cal_mobility, not {mobility!r}")
    owner: Material = mobility.__self__
    if carriers and all(c > 0 for c in carriers):
        sign, carrier_name = 1.0, "hole"
    elif carriers and all(c < 0 for c in carriers):
        sign, carrier_name = -1.0, "electron"
    else:
        raise ValueError("drift_planar_1d requires non-empty single-polarity carriers")

    lim_x, lim_y, lim_z = float(my_d.l_x), float(my_d.l_y), float(my_d.l_z)
    init_pts = np.asarray(starts, dtype=np.float64)
    if init_pts.ndim != 2 or init_pts.shape[1] != 4 or len(init_pts) != len(carriers) or not np.all(np.isfinite(init_pts)):
        raise ValueError("drift_planar_1d requires finite (n, 4) starts matching carriers")
    if (
        np.any((init_pts[:, 0] < 0.0) | (init_pts[:, 0] > lim_x))
        or np.any((init_pts[:, 1] < 0.0) | (init_pts[:, 1] > lim_y))
        or np.any((init_pts[:, 2] < 0.0) | (init_pts[:, 2] > lim_z))
    ):
        raise ValueError("drift_planar_1d requires starting positions inside device bounds")

    temp = float(my_d.temperature)
    formula = owner.mobility[carrier_name]
    mob_code = _compile_vector_mobility(formula.text, temp)
    pot_x, _, _, pot_lo, pot_hi, pot_tol = planar.pot_table
    dop_x, dop_y, dop_slopes, dop_lo, dop_hi, _ = planar.dop_table
    pot_last, ez_cells = len(pot_x) - 2, planar.ez_cells
    cond_line, cond_lookup, has_cond = planar.cond_line, planar.cond_lookup, planar.has_conductive
    same_cond_mesh, use_mu_cells = planar.same_cond_mesh, planar.same_dop_mesh

    # Hoist mesh-wide invariants once before the stepping loop.
    all_in_pot = (0.0 >= pot_lo - pot_tol) and (lim_z / 1e4 <= pot_hi + pot_tol)
    all_ge_pot_lo = 0.0 >= pot_lo
    all_lt_pot_hi = lim_z / 1e4 < pot_hi
    all_ez_finite = bool(np.isfinite(ez_cells).all())
    all_ez_high = all_ez_finite and bool((np.abs(ez_cells) > min_intensity).all())

    delta_t_f = float(delta_t)
    diff_scale = 2.0 * kboltz * temp
    const_cell = np.empty(0, dtype=bool)
    mu_cells = np.empty(0, dtype=np.float64)
    dz_cells = np.empty(0, dtype=np.float64)
    sigma_cells = np.empty(0, dtype=np.float64)
    all_const_mu = False
    if use_mu_cells:
        const_cell = (dop_slopes == 0.0) & np.isfinite(ez_cells) & (np.abs(ez_cells) > min_intensity)
        if has_cond:
            # Exclude conductive cells from eager mobility precomputation so
            # unreachable high-doping contact layers never trigger domain errors.
            if same_cond_mesh:
                const_cell &= ~planar.cond_interval
            else:
                cell_mids = 0.5 * (pot_x[:-1] + pot_x[1:])
                const_cell &= ~cond_lookup[cond_line.searchsorted(cell_mids, "left")]
        mu_cells = np.empty(len(ez_cells), dtype=np.float64)
        dz_cells = np.empty(len(ez_cells), dtype=np.float64)
        sigma_cells = np.empty(len(ez_cells), dtype=np.float64)
        if const_cell.any():
            mu_c = _eval_vec_mobility(mob_code, formula, temp, dop_y[:-1][const_cell], np.abs(ez_cells[const_cell]))
            mu_cells[const_cell] = mu_c
            dz_cells[const_cell] = sign * ez_cells[const_cell] * mu_c * delta_t_f * 1e4
            if diffusion:
                sigma_cells[const_cell] = np.sqrt(diff_scale * mu_c * delta_t_f) * 1e4
        all_const_mu = all_ez_high and bool(const_cell.all())

    n = len(init_pts)
    x, y, z, t = init_pts[:, 0].copy(), init_pts[:, 1].copy(), init_pts[:, 2].copy(), init_pts[:, 3].copy()
    t_stop = t + float(max_drift_time)
    min_reduce, max_reduce = np.minimum.reduce, np.maximum.reduce
    max_abs_t = max(float(max_reduce(np.abs(t))), float(max_reduce(np.abs(t_stop))))
    step_always_advances = (max_abs_t + delta_t_f > max_abs_t) and (-max_abs_t + delta_t_f > -max_abs_t)
    full_step_guard = 1.001 * delta_t_f
    min_rem0 = float(min_reduce(t_stop - t))
    safe_steps = max(0, int(min_rem0 / delta_t_f) - 2) if step_always_advances and min_rem0 > 2.0 * delta_t_f else 0
    if safe_steps * 1e-14 * max_abs_t >= 0.5 * delta_t_f:
        safe_steps = 0

    active = np.arange(n, dtype=np.int64)
    reasons: list[str] = [""] * n
    counts = np.ones(n, dtype=np.int64)
    step_records: list[tuple[Any, ...]] = []
    drift_gen: Any = None
    np_rng: np.random.Generator | None = None
    step_iter = 0

    while len(active):
        if step_iter < safe_steps:
            full_step = True
            remaining_time: Any = None
        else:
            remaining_time = t_stop - t
            rem_min = float(min_reduce(remaining_time))
            full_step = rem_min > full_step_guard
            if not full_step and rem_min <= 0.0:
                timed_out = remaining_time <= 0.0
                for cid in active[timed_out].tolist():
                    reasons[cid] = "time_out"
                keep = ~timed_out
                if not keep.any():
                    break
                active, x, y, z, t, t_stop, remaining_time = (
                    active[keep], x[keep], y[keep], z[keep], t[keep], t_stop[keep], remaining_time[keep],
                )
                full_step = float(min_reduce(remaining_time)) > full_step_guard

        u = z / 1e4
        r_idx = pot_x.searchsorted(u, "right")
        if has_cond:
            if same_cond_mesh:
                if all_ge_pot_lo:
                    after = r_idx - (u == pot_x[r_idx - 1])
                else:
                    after = r_idx - ((r_idx > 0) & (u == pot_x[np.maximum(r_idx - 1, 0)]))
            else:
                after = cond_line.searchsorted(u, "left")
            is_cond = cond_lookup[after]
            if is_cond.any():
                for cid in active[is_cond].tolist():
                    reasons[cid] = "collected"
                keep = ~is_cond
                if not keep.any():
                    break
                active, x, y, z, t, t_stop, u, r_idx = (
                    active[keep], x[keep], y[keep], z[keep], t[keep], t_stop[keep], u[keep], r_idx[keep],
                )
                if remaining_time is not None:
                    remaining_time = remaining_time[keep]

        if not all_in_pot:
            out_of_pot = (~np.isfinite(u)) | (u < pot_lo - pot_tol) | (u > pot_hi + pot_tol)
            if out_of_pot.any():
                for cid in active[out_of_pot].tolist():
                    reasons[cid] = "no_field"
                keep = ~out_of_pot
                if not keep.any():
                    break
                active, x, y, z, t, t_stop, u, r_idx = (
                    active[keep], x[keep], y[keep], z[keep], t[keep], t_stop[keep], u[keep], r_idx[keep],
                )
                if remaining_time is not None:
                    remaining_time = remaining_time[keep]

        if all_ge_pot_lo and all_lt_pot_hi:
            cell_idx = r_idx - 1
        elif all_ge_pot_lo:
            cell_idx = np.minimum(r_idx - 1, pot_last)
        else:
            cell_idx = np.maximum(0, np.minimum(r_idx - 1, pot_last))

        if not all_ez_finite:
            ez = ez_cells[cell_idx]
            if not np.isfinite(ez).all():
                bad = int(np.flatnonzero(~np.isfinite(ez))[0])
                raise ValueError(
                    "the field at x, y, z = {:.4f}, {:.4f}, {:.4f} um is {} V/cm: "
                    "a carrier cannot drift in it".format(float(x[bad]), float(y[bad]), float(z[bad]), (0.0, 0.0, float(ez[bad])))
                )
        if not all_ez_high:
            ez = ez_cells[cell_idx]
            intensity = np.abs(ez)
            low = intensity <= min_intensity
            if low.any():
                for cid in active[low].tolist():
                    reasons[cid] = "low_field"
                keep = ~low
                if not keep.any():
                    break
                active, x, y, z, t, t_stop, u, cell_idx, ez, intensity = (
                    active[keep], x[keep], y[keep], z[keep], t[keep], t_stop[keep],
                    u[keep], cell_idx[keep], ez[keep], intensity[keep],
                )
                if remaining_time is not None:
                    remaining_time = remaining_time[keep]

        if full_step and all_const_mu:
            step_z = dz_cells[cell_idx]
            sigma = sigma_cells[cell_idx] if diffusion else None
        elif full_step and use_mu_cells and const_cell[cell_idx].all():
            step_z = dz_cells[cell_idx]
            sigma = sigma_cells[cell_idx] if diffusion else None
        else:
            dt_eff_val: Any = delta_t_f if full_step else np.minimum(delta_t_f, remaining_time)
            ez = ez_cells[cell_idx]
            intensity = np.abs(ez)
            if use_mu_cells:
                is_const = const_cell[cell_idx]
                if is_const.all():
                    mu = mu_cells[cell_idx]
                else:
                    mu = np.empty(len(active), dtype=np.float64)
                    mu[is_const] = mu_cells[cell_idx[is_const]]
                    var_mask = ~is_const
                    u_var, v_idx = np.clip(u[var_mask], dop_lo, dop_hi), cell_idx[var_mask]
                    dop_var = np.where(
                        u_var == dop_x[-1], dop_y[-1], dop_y[v_idx] + (u_var - dop_x[v_idx]) * dop_slopes[v_idx]
                    )
                    mu[var_mask] = _eval_vec_mobility(mob_code, formula, temp, dop_var, intensity[var_mask])
            else:
                doping = _lookup_1d_linear(planar.dop_table, u, "doping", planar.field, x, y, z)
                mu = _eval_vec_mobility(mob_code, formula, temp, doping, intensity)
            step_z = sign * ez * mu * dt_eff_val * 1e4
            sigma = (np.sqrt(diff_scale * mu * dt_eff_val) * 1e4) if diffusion else None

        if diffusion:
            assert sigma is not None
            if drift_gen is None:
                drift_gen = stream("drift") if rng is None else rng
                if type(drift_gen) is SeededGenerator and "Gaus" not in drift_gen.__dict__:
                    np_rng = drift_gen.rng
            if np_rng is not None:
                noise = np_rng.standard_normal((len(active), 3))
                step_x, step_y, step_z = noise[:, 0] * sigma, noise[:, 1] * sigma, step_z + noise[:, 2] * sigma
            else:
                draws = np.array([[drift_gen.Gaus(0.0, float(s)) for _ in range(3)] for s in sigma], dtype=np.float64)
                step_x, step_y, step_z = draws[:, 0], draws[:, 1], step_z + draws[:, 2]
            nx_pos, ny_pos, nz_pos = x + step_x, y + step_y, z + step_z
            any_x = (float(min_reduce(nx_pos)) < 0.0) or (float(max_reduce(nx_pos)) > lim_x)
            any_y = (float(min_reduce(ny_pos)) < 0.0) or (float(max_reduce(ny_pos)) > lim_y)
            any_z = (float(min_reduce(nz_pos)) < 0.0) or (float(max_reduce(nz_pos)) > lim_z)
            any_hit = any_x or any_y or any_z
        else:
            nz_pos = z + step_z
            any_x = any_y = False
            any_z = any_hit = (float(min_reduce(nz_pos)) < 0.0) or (float(max_reduce(nz_pos)) > lim_z)

        step_iter += 1
        if not any_hit:
            if full_step and step_always_advances:
                z, t = nz_pos, t + delta_t_f
                counts[active] += 1
                if diffusion:
                    x, y = nx_pos, ny_pos
                    step_records.append((active, x, y, z, t))
                else:
                    step_records.append((active, z, t))
                continue
            inside = None
            dt_eff_t: Any = delta_t_f if full_step else np.minimum(delta_t_f, remaining_time)
            next_time = (
                t + delta_t_f
                if full_step
                else np.minimum(np.where(dt_eff_t == remaining_time, t_stop, t + dt_eff_t), t_stop)
            )
            moved = next_time > t
            new_z = nz_pos
            if diffusion:
                new_x, new_y = nx_pos, ny_pos
        else:
            inside = np.ones(len(active), dtype=np.float64)
            if any_x:
                x_hit, x_face, x_frac = _clip_axis(x, step_x, nx_pos < 0.0, nx_pos > lim_x, lim_x)
                inside = np.minimum(inside, x_frac)
            if any_y:
                y_hit, y_face, y_frac = _clip_axis(y, step_y, ny_pos < 0.0, ny_pos > lim_y, lim_y)
                inside = np.minimum(inside, y_frac)
            if any_z:
                z_hit, z_face, z_frac = _clip_axis(z, step_z, nz_pos < 0.0, nz_pos > lim_z, lim_z)
                inside = np.minimum(inside, z_frac)
            dt_eff_t = delta_t_f if full_step else np.minimum(delta_t_f, remaining_time)
            next_time = np.minimum(
                t + delta_t_f * inside
                if full_step
                else np.where((inside == 1.0) & (dt_eff_t == remaining_time), t_stop, t + dt_eff_t * inside),
                t_stop,
            )
            moved = next_time > t
            new_z = np.clip(z + step_z * inside, 0.0, lim_z)
            if any_z:
                new_z = np.where(z_hit & (z_frac == inside), z_face, new_z)
            if diffusion:
                new_x = np.clip(x + step_x * inside, 0.0, lim_x)
                if any_x:
                    new_x = np.where(x_hit & (x_frac == inside), x_face, new_x)
                new_y = np.clip(y + step_y * inside, 0.0, lim_y)
                if any_y:
                    new_y = np.where(y_hit & (y_frac == inside), y_face, new_y)

        if moved.all():
            z, t = new_z, next_time
            counts[active] += 1
            if diffusion:
                x, y = new_x, new_y
                step_records.append((active, x, y, z, t))
            else:
                step_records.append((active, z, t))
        elif moved.any():
            z, t = np.where(moved, new_z, z), np.where(moved, next_time, t)
            m_ids = active[moved]
            counts[m_ids] += 1
            if diffusion:
                x, y = np.where(moved, new_x, x), np.where(moved, new_y, y)
                step_records.append((m_ids, x[moved], y[moved], z[moved], t[moved]))
            else:
                step_records.append((m_ids, z[moved], t[moved]))

        left = (inside < 1.0) if inside is not None else None
        done_time = ((~moved) | (t == t_stop)) if left is None else ((~left) & ((~moved) | (t == t_stop)))
        stopped = False
        if left is not None and left.any():
            for cid in active[left].tolist():
                reasons[cid] = "left_device"
            stopped = True
        if done_time.any():
            for cid in active[done_time].tolist():
                reasons[cid] = "time_out"
            stopped = True
        if stopped:
            keep = (~done_time) if left is None else ~(left | done_time)
            if not keep.any():
                break
            active, x, y, z, t, t_stop = active[keep], x[keep], y[keep], z[keep], t[keep], t_stop[keep]

    offsets = np.empty(n + 1, dtype=np.int64)
    offsets[0] = 0
    np.cumsum(counts, out=offsets[1:])
    all_pts = np.empty((int(offsets[-1]), 4), dtype=np.float64)
    if diffusion:
        all_pts[offsets[:-1]] = init_pts
        for k, (ids, px, py, pz, pt) in enumerate(step_records, start=1):
            idx = offsets[ids] + k
            all_pts[idx, 0], all_pts[idx, 1], all_pts[idx, 2], all_pts[idx, 3] = px, py, pz, pt
    else:
        all_pts[:, 0] = np.repeat(init_pts[:, 0], counts)
        all_pts[:, 1] = np.repeat(init_pts[:, 1], counts)
        all_pts[offsets[:-1], 2], all_pts[offsets[:-1], 3] = init_pts[:, 2], init_pts[:, 3]
        for k, (ids, pz, pt) in enumerate(step_records, start=1):
            idx = offsets[ids] + k
            all_pts[idx, 2], all_pts[idx, 3] = pz, pt
    return [all_pts[int(offsets[i]) : int(offsets[i + 1])] for i in range(n)], reasons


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
    if _is_standard_planar_1d_devsim(my_f) and isinstance(path, np.ndarray) and path.ndim == 2 and path.shape[1] >= 3:
        wps = my_f.WeightingPotential
        ranges = my_f._weighting_ranges_list
        if 0 <= electrode < min(len(wps), len(ranges)):
            table = _linear_1d_table(wps[electrode], ranges[electrode])
            if table is not None:
                return carriers * e0 * np.diff(_eval_wp_1d(table, path))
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


def surviving_and_ends(path, carriers, my_f, trapping=None, *, rng=None, spatial_seed=None, rate_lookup=None):
    """Return the step averages and step-end counts for a cluster."""
    return survivors_and_ends(
        path,
        carriers,
        my_f,
        Trapping() if trapping is None else trapping,
        rng=rng,
        spatial_seed=spatial_seed,
        rate_lookup=rate_lookup,
    )


def surviving_at(path, carriers, my_f, step, fraction, trapping=None, *, spatial_seed=None, rate_lookup=None):
    """Carriers of a cluster not yet lost `fraction` of the way through
    step `step` of its path, with the rates `surviving` takes."""
    return survivors_at(
        path,
        carriers,
        my_f,
        Trapping() if trapping is None else trapping,
        step,
        fraction,
        spatial_seed=spatial_seed,
        rate_lookup=rate_lookup,
    )

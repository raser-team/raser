#!/usr/bin/env python3
# -*- encoding: utf-8 -*-

'''
@File    :   loop_section.py
@Time    :   2025/05
@Author  :   Sen Zhao
@Version :   1.0
'''

import math
import numbers
import os
from contextlib import contextmanager

import devsim
import numpy as np

from . import initial
from . import physics_drift_diffusion
from . import small_signal
from . import terminals
from .create_parameter import delete_init
from .physics_irradiation import irradiation_defects, project_hurkx_field, set_fluence
from raser.supports.memory_decorator import memory_decorator

# The smallest continuation step, as a fraction of the target.
SMALLEST_FLUX_STEP = 1e-7

# Time steps [s] for relaxing the carriers before retrying a failed DC solve.
TRANSIENT_TIMESTEPS_S = (1e-13, 1e-11, 1e-9, 1e-7, 1e-5, 1e-3)

# The smallest time step of a hold, as a fraction of the step that raised the bias there.
SMALLEST_HOLD_STEP = 1e-3

# A solved bias is kept only if the currents into the contacts sum to zero
# within BALANCE_TOLERANCE of the current through the device, plus
# BALANCE_FLOOR[dimension] for currents that are rounding noise.
# DEVSIM gives contact currents in A/cm^2 (1D), A/cm (2D), and A (3D).
BALANCE_TOLERANCE = 1e-4
BALANCE_FLOOR = {
    1: 1e-18,  # A/cm^2
    2: 1e-18,  # A/cm
    3: 1e-18,  # A
}
CURRENT_UNIT = {
    1: "A/cm^2",
    2: "A/cm",
    3: "A",
}


class Unbalanced(Exception):
    """A solve converged, but the currents into its contacts do not sum to zero."""


def contact_currents(device):
    """Per-contact DC currents (electron, hole, total) for every ohmic contact."""
    equations = ("ElectronContinuityEquation", "HoleContinuityEquation")
    result = {}
    for contact in devsim.get_contact_list(device=device):
        present = set(equations).intersection(devsim.get_contact_equation_list(device=device, contact=contact))
        if not present:  # e.g. a metal on oxide with only a potential equation
            continue
        if len(present) != 2:
            raise Unbalanced(f"{device}: incomplete carrier equations at {contact}")
        electron = float(devsim.get_contact_current(device=device, contact=contact, equation=equations[0]))
        hole = float(devsim.get_contact_current(device=device, contact=contact, equation=equations[1]))
        result[contact] = {
            "electron": electron,
            "hole": hole,
            "total": electron + hole,
        }
    return result


def contact_balance(device, v):
    """Evaluate per-contact DC currents and whole-device conservation at `v` [V]."""
    dimension = devsim.get_dimension(device=device)
    if dimension not in BALANCE_FLOOR:
        raise ValueError(f"{device}: unsupported mesh dimension {dimension!r} for current balance check")
    floor = BALANCE_FLOOR[dimension]
    unit = CURRENT_UNIT[dimension]
    per_contact = contact_currents(device)
    finite = bool(per_contact) and all(
        math.isfinite(entry[part])
        for entry in per_contact.values()
        for part in ("electron", "hole", "total")
    )
    totals = [entry["total"] for entry in per_contact.values()]
    total = math.fsum(totals) if finite else math.nan
    through = math.fsum(abs(value) for value in totals) / 2.0 if finite else math.nan
    limit = BALANCE_TOLERANCE * through + floor if math.isfinite(through) else math.nan
    balanced = bool(finite and math.isfinite(total) and math.isfinite(limit) and abs(total) <= limit)
    ratio = abs(total) / limit if (math.isfinite(total) and math.isfinite(limit) and limit > 0.0) else math.nan
    return {
        "voltage_V": float(v),
        "unit": unit,
        "contacts": per_contact,
        "sum": total,
        "through": through,
        "limit": limit,
        "ratio": ratio,
        "balanced": balanced,
    }


def check_balance(device, v, floating=()):
    """Raise Unbalanced if the currents into the contacts of `device` at `v` [V] do not sum to zero."""
    report = contact_balance(device, v)
    for contact in floating:
        if contact not in report["contacts"]:
            raise Unbalanced(f"{device}: missing floating terminal {contact} at {v} V")
        current = report["contacts"][contact]
        electron, hole = current["electron"], current["hole"]
        floor = BALANCE_FLOOR[devsim.get_dimension(device=device)]
        if abs(electron + hole) > BALANCE_TOLERANCE * (abs(electron) + abs(hole)) + floor:
            raise Unbalanced(f"{device}: floating terminal {contact} at {v} V has currents {electron:.3g}, {hole:.3g} {report['unit']}")
    if not report["balanced"]:
        listed = ", ".join(
            f"{contact} {entry['total']:.3e}" for contact, entry in report["contacts"].items()
        )
        floor = BALANCE_FLOOR[devsim.get_dimension(device=device)]
        raise Unbalanced(
            f"{device}: at {v} V the currents into the contacts ({listed}) sum to {report['sum']:.3e} {report['unit']}. "
            f"Expected finite currents and an absolute sum of at most "
            f"{BALANCE_TOLERANCE:g} of the {report['through']:.3e} {report['unit']} through the device plus {floor:g} {report['unit']}"
        )
    return report


def solve_uncut(device, **tolerances):
    """One more Newton step from a converged solve, in which the densities may become negative.

    A density that a step makes negative is cut by DEVSIM to a thousandth of its last value. Past breakdown
    every step does so, and DEVSIM, which judges by the change alone, reports convergence once the densities
    are close to zero. A solution stays where it is without the cut; anything else is a convergence failure."""
    carriers = [
        devsim.get_equation_command(device=device, region=region, name=name)
        for region in devsim.get_region_list(device=device)
        for name in devsim.get_equation_list(device=device, region=region)
        if name in (physics_drift_diffusion.ece_name, physics_drift_diffusion.hce_name)
    ]
    try:
        for equation in carriers:
            devsim.equation(**{**equation, "variable_update": "default"})
        devsim.solve(type="dc", **{**tolerances, "maximum_iterations": 1})
    finally:
        for equation in carriers:
            devsim.equation(**equation)
    for equation in carriers:
        # DEVSIM does not start from a density below zero; a list from Python would round all of them to doubles
        where, density = {"device": device, "region": equation["region"]}, equation["variable_name"]
        devsim.node_model(**where, name="AboveZero", equation=f"max({density}, {np.finfo(float).tiny})")
        devsim.set_node_values(**where, name=density, init_from="AboveZero")
        devsim.delete_node_model(**where, name="AboveZero")


def number(key, value):
    """`value` of the setting `key` as a float. A value that is not a real
    number (a bool, a string or bytes included, even one float would parse)
    or that float refuses is a ValueError naming `key`."""
    if isinstance(value, bool) or not isinstance(value, numbers.Real):
        raise ValueError(f"{key} must be a number, not {_shown(value)}")
    try:
        return float(value)
    except (TypeError, ValueError, OverflowError) as error:
        raise ValueError(f"{key} must be a number, not {_shown(value)}") from error


def _shown(value):
    """`value` as an error shows it: its repr, or its type alone when even
    that cannot be made, as for an int beyond the digits Python converts."""
    try:
        return repr(value)
    except ValueError:
        return f"an {type(value).__name__} too long to show"


def step_settings(name, initial, increase, decrease):
    """Refuse the settings of a stepped solve that would not end: `name`
    ("voltage_step" or "flux_step") of field.solver, its first step
    `initial`, a finite number above 0, the factor `increase` of a step that
    solves, finite and above 1, and the factor `decrease` of one that does
    not, strictly between 0 and 1. A value that is not a number, a bool
    included, raises ValueError with its key. Returns the three as floats."""
    initial, increase, decrease = (
        number(f"field.solver.{name}.{key}", value)
        for key, value in (("initial", initial), ("increase_factor", increase), ("decrease_factor", decrease))
    )
    if not (math.isfinite(initial) and initial > 0):
        raise ValueError(f"field.solver.{name}.initial must be a finite number above 0, not {initial}")
    if not (math.isfinite(increase) and increase > 1):
        raise ValueError(f"field.solver.{name}.increase_factor must be a finite number above 1, not {increase}")
    if not (0 < decrease < 1):
        raise ValueError(f"field.solver.{name}.decrease_factor must lie strictly between 0 and 1, not {decrease}")
    return initial, increase, decrease


def raise_fluence(target, first_share, increase, decrease, solve, restore, *, background=False):
    """Raise fluence [cm^-2], or the dimensionless defect scale, from 0 to `target`.

    The first step is `target * first_share`. A step that `solve(flux)` solves
    (returns True) is kept and the next step is `increase` times larger; the
    last step is cut to end at `target`. A step it does not solve (returns
    False) is undone by `restore()` and tried again with `decrease` times the
    failed step. A step below `SMALLEST_FLUX_STEP * target` raises RuntimeError,
    and so do a trial that does not go past what is reached and a retry that
    rounds to the failed trial or past it. The three settings are checked by
    step_settings before anything is solved.

    Returns the accepted fluences or scales, in order.
    """
    first_share, increase, decrease = step_settings("flux_step", first_share, increase, decrease)
    reached = 0.0
    step = target * first_share
    solved = []
    while reached < target:
        trial = min(reached + step, target)
        if not trial > reached:
            raise RuntimeError(f"a step of {step:.6g} from {reached:.6g} does not go towards the target {target:.6g}")
        if solve(trial):
            reached = trial
            step *= increase
            solved.append(trial)
        else:
            restore()
            step = (trial - reached) * decrease
            if step < SMALLEST_FLUX_STEP * target:
                if background:
                    raise RuntimeError(f"Defect scale step too small: stopped at {reached:.6g} of the target {target:.6g}")
                raise RuntimeError(
                    "Fluence step too small: stopped at {:.6g} cm^-2 of the target {:.6g} cm^-2".format(reached, target)
                )
            retry = min(reached + step, target)
            if not reached < retry < trial:
                raise RuntimeError(
                    f"the retry after the failed step to {trial!r} lands on {retry!r}, "
                    f"not strictly between {reached!r} and {trial!r}"
                )
    return solved



# An initial solve that fails is not retried: what its error says, and where to look.
NOT_RETRIED = "failed and is not retried"
LOOK_AT = "Look at the doping (its expressions and values) and at the mesh on either side of the heavily doped layers"

class loop_section:
    def __init__(self, paras, device, region, solve_model, irradiation, path):
        self.paras = paras
        self.path = path
        self.solve_model = solve_model
        if solve_model == "cv":  # checked before the first solve
            self.frequency_hz, self.excitation_v = small_signal.settings(
                paras["frequency"], paras["acreal"], paras["acimag"]
            )
        self.device = device
        self.region = region
        self.irradiation = irradiation
        self.hurkx = False
        self.has_avalanche = False
        self.voltage = []
        self.solved = []  # the last two solved biases: (bias, {solution name: node values})
        self.ramp: tuple[float, float] | None = None  # (seconds per volt, seconds held at a recorded bias); None solves DC at every bias
        self.current = []
        self.contact_currents = []
        self._circuit_voltages_and_currents = {}
        self.capacitance = []

        self.positions = []
        self.electrons = []
        self.holes = []

    def _raise_initial_fluence(self, defects, irradiation_flux, *, background):
        """Load trap concentrations from zero at 0 V using converged DC steps."""
        target = 1.0 if background else irradiation_flux
        quantity = "defect scale" if background else "fluence"
        unit = "" if background else " cm^-2"
        names = ("Potential", "Electrons", "Holes")
        kept = {}
        reached = 0.0

        def keep():
            for name in names:
                kept[name] = np.array(devsim.get_node_model_values(device=self.device, region=self.region, name=name))

        def apply(trial):
            if background:
                set_fluence(self.device, self.region, defects, irradiation_flux, scale=trial)
            else:
                set_fluence(self.device, self.region, defects, trial)

        def restore():
            apply(reached)
            for name in names:
                devsim.set_node_values(device=self.device, region=self.region, name=name, values=list(kept[name]))
            if self.hurkx:
                project_hurkx_field(self.device, self.region)

        def solve(trial):
            nonlocal reached
            try:
                apply(trial)
                devsim.solve(type="dc", absolute_error=self.paras['absolute_error_Initial'], relative_error=self.paras['relative_error_Initial'], maximum_iterations=self.paras['maximum_iterations_Initial'],)
            except devsim.error as error:
                if "Convergence failure" in str(error):
                    return False
                restore()
                raise RuntimeError(
                    f"the initial solve of the drift-diffusion equations at {quantity} {trial:.3g}{unit} "
                    f"{NOT_RETRIED}: {error}. {LOOK_AT}"
                ) from error
            keep()
            reached = trial
            print(f"{self.device}: the initial solution at {quantity} {trial:.3g}{unit} of {target:.3g}")
            return True

        keep()
        try:
            raise_fluence(target, self.paras["flux_step_initial"], self.paras["flux_step_increase"], self.paras["flux_step_decrease"], solve, restore, background=background)
        except RuntimeError as error:
            raise RuntimeError(f"{self.device}: {error}") from error

    def _initial_solve(self, solve):
        """A DC solve of the initial solution with the tolerances of `initial`;
        an error of devsim is raised as a RuntimeError that names the device
        and the solve, as it is not retried."""
        try:
            devsim.solve(type="dc", absolute_error=self.paras['absolute_error_Initial'], relative_error=self.paras['relative_error_Initial'], maximum_iterations=self.paras['maximum_iterations_Initial'],)
        except devsim.error as error:
            raise RuntimeError(f"{self.device}: {solve} {NOT_RETRIED}: {error}. {LOOK_AT}") from error

    def initial_solver(self, contact, set_contact_type, irradiation_model, irradiation_flux, impact_model, mobility_model, *, custom_defect=None):
        self.has_avalanche = impact_model is not None
        floating = self.paras.get("floating_contacts", {}) if self.solve_model != "wf" else {}
        terminals.add_floating_nodes(floating, pin_initial=True)
        initial.PotentialOnlyInitialSolution(device=self.device, region=self.region, circuit_contacts=contact, paras=self.paras, set_contact_type=set_contact_type,)
        self._initial_solve("the initial solve of the Poisson equation alone")
        print("======================\nFirst initialize successfully\n===============================")
        if self.solve_model == "wf":
            pass
        else:
            print("======RASER info ===========\nradiation\n================info=================")
            terminals.release_initial_pins(floating)
            defects = (
                irradiation_defects(self.device, self.region, irradiation_model, custom_defect)
                if irradiation_model is not None else []
            )
            background = any(defect.get("N_t0", 0.0) > 0 for defect in defects)
            raised = bool(defects) and (background or irradiation_flux > 0)
            initial.DriftDiffusionInitialSolution(device=self.device, region=self.region, circuit_contacts=contact,paras=self.paras,set_contact_type=set_contact_type,
                                                irradiation_model=irradiation_model,irradiation_flux=0 if raised else irradiation_flux,impact_model=impact_model,mobility_model=mobility_model,custom_defect=custom_defect)
            self.hurkx = irradiation_model == "Schwandt"
            if background:
                set_fluence(self.device, self.region, defects, irradiation_flux, scale=0.0)
            self._initial_solve("the initial solve of the drift-diffusion equations")
            if raised:
                self._raise_initial_fluence(defects, irradiation_flux, background=background)
            if self.hurkx:
                project_hurkx_field(self.device, self.region)

        # eliminate calculation fatals from intrinsic carrier concentration
        delete_init(device=self.device, region=self.region)

        print("=====================\nDriftDiffusion initialize successfully\n======================")
        print("=========RASER info =========\nAll initialization successfully\n=========info========== ")    

    def start_from_solved(self, v_trial):
        """Start the step to v_trial from the last solved bias, its potential carried on along the last two."""
        if not self.solved:
            return
        v_last, last = self.solved[-1]
        start = dict(last)
        if len(self.solved) == 2:
            v_before, before = self.solved[0]
            slope = (last["Potential"] - before["Potential"]) / (v_last - v_before)
            start["Potential"] = last["Potential"] + (v_trial - v_last) * slope
        for name, values in start.items():
            if name != "Potential":
                # a density that went down to zero would stop the next solve
                values = np.maximum(values, np.finfo(float).tiny)
            devsim.set_node_values(device=self.device, region=self.region, name=name, values=list(values))

        for node, value in self._circuit_voltages_and_currents.items():
            devsim.set_circuit_node_value(solution="dcop", node=node, value=value)

    def keep_solved(self, v_trial):
        state = {name: np.array(devsim.get_node_model_values(device=self.device, region=self.region, name=name))
                 for name in ("Potential", "Electrons", "Holes")}
        if self.solved and self.solved[-1][0] == v_trial:
            self.solved[-1] = (v_trial, state)
        else:
            self.solved = self.solved[-1:] + [(v_trial, state)]

        if self.paras.get("floating_contacts"):
            self._circuit_voltages_and_currents = {
                node: devsim.get_circuit_node_value(solution="dcop", node=node)
                for node in devsim.get_circuit_node_list()
            }

    @contextmanager
    def _undamped_potential(self):
        """Full Newton updates of the potential, as the steps in time take them."""
        poisson = devsim.get_equation_command(device=self.device, region=self.region, name="PotentialEquation")
        devsim.equation(**{**poisson, "variable_update": "default"})
        try:
            yield
        finally:
            devsim.equation(**poisson)

    def _transient_guess(self, bias_name, v_trial, tolerances):
        """Evolve the last accepted state at the new bias to seed a second DC solve."""
        previous_bias = self.solved[-1][0]
        self.start_from_solved(previous_bias)
        devsim.set_parameter(device=self.device, name=bias_name, value=previous_bias)
        devsim.solve(type="transient_dc", **tolerances)

        self.start_from_solved(v_trial)
        devsim.set_parameter(device=self.device, name=bias_name, value=v_trial)
        with self._undamped_potential():
            for dt in TRANSIENT_TIMESTEPS_S:
                devsim.solve(type="transient_bdf1", tdelta=dt, charge_error=1.0, **tolerances)

    def _tolerances(self):
        return {
            "absolute_error": self.paras["absolute_error_VoltageSteps"],
            "relative_error": self.paras["relative_error_VoltageSteps"],
            "maximum_iterations": self.paras["maximum_iterations_VoltageSteps"],
        }

    def start_ramp(self, seconds_per_volt, hold_s):
        """Raise the bias in time from the DC solution that is there: `seconds_per_volt`
        for each volt, and `hold_s` seconds at every bias that is recorded."""
        devsim.solve(type="transient_dc", **self._tolerances())
        self.ramp = seconds_per_volt, hold_s

    def _solve_in_time(self, v_trial, seconds_per_volt, hold_s):
        """One backward Euler step to v_trial, then the steps of a hold of `hold_s` seconds there."""
        step = {"type": "transient_bdf1", "charge_error": 1.0, **self._tolerances()}
        seconds = seconds_per_volt * abs(v_trial - self.solved[-1][0])
        devsim.solve(tdelta=seconds, **step)
        smallest = SMALLEST_HOLD_STEP * seconds
        seconds *= self.paras["increase_factor"]
        left = hold_s
        while left > 0.0:
            seconds = min(seconds, left)
            try:
                devsim.solve(tdelta=seconds, **step)
                left -= seconds
                seconds *= self.paras["increase_factor"]
            except devsim.error as error:
                seconds *= self.paras["decrease_factor"]
                if "Convergence failure" not in str(error) or seconds < smallest:
                    # not a devsim.error: the ramp has arrived at v_trial, which a smaller step of the bias does not undo
                    raise RuntimeError(
                        f"{self.device}: the hold at {v_trial} V failed {left:g} s before its end: {error}; "
                        f"the state is in {os.path.join(self.path, 'last_solvable.dd')}"
                    ) from error

    def _solve_dc(self, bias_name, v_trial):
        tolerances = self._tolerances()
        try:
            devsim.solve(type="dc", **tolerances)
        except devsim.error as error:
            if (
                self.solve_model == "wf"
                or self.has_avalanche
                or not self.solved
                or "Convergence failure" not in str(error)
            ):
                raise
            print(f"{self.device}: retrying DC at {v_trial:g} V with a transient initial guess")
            try:
                self._transient_guess(bias_name, v_trial, tolerances)
            except devsim.error as transient_error:
                raise error from transient_error
            devsim.solve(type="dc", **tolerances)
        if self.solve_model != "wf":
            solve_uncut(self.device, **tolerances)

    @memory_decorator
    def loop_solver(self, circuit_contact, v_trial, area_factor, on_curve=True, saved=False):
        if self.solve_model != "wf":
            self.start_from_solved(v_trial)
        bias_name = physics_drift_diffusion.GetContactBiasName(circuit_contact)
        devsim.set_parameter(device=self.device, name=bias_name, value=v_trial)
        balance = None
        recorded = on_curve or saved
        try:
            if self.ramp is None:
                self._solve_dc(bias_name, v_trial)
            else:
                seconds_per_volt, hold_s = self.ramp
                with self._undamped_potential():
                    self._solve_in_time(v_trial, seconds_per_volt, hold_s if recorded else 0.0)
                if not recorded:
                    self.keep_solved(v_trial)
                    return
            if self.solve_model != "wf":
                balance = check_balance(self.device, v_trial, self.paras.get("floating_contacts", {}))
                required = self.paras.get("current_contacts")
                if required is not None and required != set(balance["contacts"]):
                    raise Unbalanced(f"{self.device}: expected currents at {sorted(required)}, got {sorted(balance['contacts'])}")
        except (devsim.error, RuntimeError, Unbalanced):
            devsim.write_devices(file=os.path.join(self.path, "last_solvable.dd"), type="tecplot")
            raise
        if on_curve:
            self.voltage.append(v_trial)

        if balance is not None:
            self.keep_solved(v_trial)
            if self.hurkx:
                project_hurkx_field(self.device, self.region)
            if not on_curve:  # a step between two points of the IV and CV curves
                return
            physics_drift_diffusion.PrintCurrents(device=self.device, contact=circuit_contact)
            self.current.append(balance["contacts"][circuit_contact]["total"] * area_factor)
            scale = float(area_factor) if self.paras.get("has_current_scale", True) else None
            for entry in balance["contacts"].values():
                entry["scaled_total_A"] = None if scale is None else entry["total"] * scale
            for name in self.paras.get("floating_contacts", {}):
                balance["contacts"][name]["floating_voltage_V"] = self._circuit_voltages_and_currents[
                    terminals.floating_node(name)
                ]
            if "measurement_mode" in self.paras:
                balance["measurement_mode"] = self.paras["measurement_mode"]
            self.contact_currents.append({**balance, "area_factor": scale})
            if self.solve_model == "cv":
                devsim.circuit_alter(name="V1", value=v_trial)
                devsim.solve(type="ac", frequency=self.frequency_hz)
                current = complex(
                    devsim.get_circuit_node_value(node="V1.I", solution="ssac_real"),
                    devsim.get_circuit_node_value(node="V1.I", solution="ssac_imag"),
                )
                cap = 1e12 * small_signal.capacitance(current, self.excitation_v, self.frequency_hz) # pF/cm^dim
                self.capacitance.append(cap*area_factor)

    def get_voltage_values(self):
        return self.voltage
    def get_current_values(self):
        return self.current
    def get_contact_currents(self):
        return self.contact_currents
    def get_cap_values(self):
        return self.capacitance

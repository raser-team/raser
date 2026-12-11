#!/usr/bin/env python3
# -*- encoding: utf-8 -*-

'''
@File    :   loop_section.py
@Time    :   2025/05
@Author  :   Sen Zhao
@Version :   1.0
'''

import math
import os

import devsim
import numpy as np

from . import initial
from . import physics_drift_diffusion
from . import small_signal
from .create_parameter import delete_init
from .physics_irradiation import irradiation_defects, project_hurkx_field, set_fluence
from raser.supports.memory_decorator import memory_decorator

# The smallest continuation step, as a fraction of the target.
SMALLEST_FLUX_STEP = 1e-7

# Time steps [s] for relaxing the carriers before retrying a failed DC solve.
TRANSIENT_TIMESTEPS_S = (1e-13, 1e-11, 1e-9, 1e-7, 1e-5, 1e-3)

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


def check_balance(device, v):
    """Raise Unbalanced if the currents into the contacts of `device` at `v` [V] do not sum to zero."""
    dimension = devsim.get_dimension(device=device)
    if dimension not in BALANCE_FLOOR:
        raise ValueError(f"{device}: unsupported mesh dimension {dimension!r} for current balance check")
    floor = BALANCE_FLOOR[dimension]
    unit = CURRENT_UNIT[dimension]
    equations = ("ElectronContinuityEquation", "HoleContinuityEquation")
    currents = {
        contact: sum(devsim.get_contact_current(device=device, contact=contact, equation=equation) for equation in equations)
        for contact in devsim.get_contact_list(device=device)
        if set(equations) <= set(devsim.get_contact_equation_list(device=device, contact=contact))
    }
    total = sum(currents.values())
    through = sum(abs(current) for current in currents.values()) / 2
    if (
        not all(math.isfinite(current) for current in currents.values())
        or not (math.isfinite(total) and math.isfinite(through))
        or abs(total) > BALANCE_TOLERANCE * through + floor
    ):
        listed = ", ".join(f"{contact} {current:.3e}" for contact, current in currents.items())
        raise Unbalanced(
            f"{device}: at {v} V the currents into the contacts ({listed}) sum to {total:.3e} {unit}. "
            f"Expected finite currents and an absolute sum of at most "
            f"{BALANCE_TOLERANCE:g} of the {through:.3e} {unit} through the device plus {floor:g} {unit}"
        )


def raise_fluence(target, first_share, increase, decrease, solve, restore, *, background=False):
    """Raise fluence [cm^-2], or the dimensionless defect scale, from 0 to `target`.

    The first step is `target * first_share`. A step that `solve(flux)` solves
    (returns True) is kept and the next step is `increase` times larger; the
    last step is cut to end at `target`. A step it does not solve (returns
    False) is undone by `restore()` and tried again with `decrease` times the
    failed step. A step below `SMALLEST_FLUX_STEP * target` raises RuntimeError.

    Returns the accepted fluences or scales, in order.
    """
    reached = 0.0
    step = target * first_share
    solved = []
    while reached < target:
        trial = min(reached + step, target)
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
    return solved



# An initial solve that fails is not retried: what its error says, and where to look.
NOT_RETRIED = "failed and is not retried"
LOOK_AT = "Look at the doping (its expressions and values) and at the mesh on either side of the heavily doped layers"

class loop_section:
    def __init__(self, paras, device, region, solve_model, irradiation, path, with_noise=False):
        self.paras = paras
        self.path = path
        self.with_noise = with_noise
        self.step_model  = False
        self.solve_model = solve_model
        if solve_model == "cv":  # checked before the first solve
            self.frequency_hz, self.excitation_v = small_signal.settings(
                paras["frequency"], paras["acreal"], paras["acimag"]
            )
        elif with_noise and solve_model != "wf":  # "wf" runs no noise solve
            self.frequency_hz = small_signal.frequency(paras["frequency"])
        self.device = device
        self.region = region
        self.irradiation = irradiation
        self.hurkx = False
        self.has_avalanche = False
        self.voltage = []
        self.solved = []  # the last two solved biases: (bias, {solution name: node values})
        self.current = []
        self.capacitance = []
        self.noise = []
        self.voltage_milestone = []
        self.positions_mid = []
        self.intensities = []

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
        initial.PotentialOnlyInitialSolution(device=self.device, region=self.region, circuit_contacts=contact, paras=self.paras, set_contact_type=set_contact_type,)
        self._initial_solve("the initial solve of the Poisson equation alone")
        print("======================\nFirst initialize successfully\n===============================")
        if self.solve_model == "wf":
            pass
        else:
            print("======RASER info ===========\nradiation\n================info=================")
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

    def keep_solved(self, v_trial):
        state = {name: np.array(devsim.get_node_model_values(device=self.device, region=self.region, name=name))
                 for name in ("Potential", "Electrons", "Holes")}
        if self.solved and self.solved[-1][0] == v_trial:
            self.solved[-1] = (v_trial, state)
        else:
            self.solved = self.solved[-1:] + [(v_trial, state)]

    def _transient_guess(self, bias_name, v_trial, tolerances):
        """Evolve the last accepted state at the new bias to seed a second DC solve."""
        previous_bias = self.solved[-1][0]
        self.start_from_solved(previous_bias)
        devsim.set_parameter(device=self.device, name=bias_name, value=previous_bias)
        devsim.solve(type="transient_dc", **tolerances)

        self.start_from_solved(v_trial)
        devsim.set_parameter(device=self.device, name=bias_name, value=v_trial)
        poisson = devsim.get_equation_command(device=self.device, region=self.region, name="PotentialEquation")
        devsim.equation(**{**poisson, "variable_update": "default"})
        try:
            for dt in TRANSIENT_TIMESTEPS_S:
                devsim.solve(type="transient_bdf1", tdelta=dt, charge_error=1.0, **tolerances)
        finally:
            devsim.equation(**poisson)

    def _solve_dc(self, bias_name, v_trial):
        tolerances = {
            "absolute_error": self.paras["absolute_error_VoltageSteps"],
            "relative_error": self.paras["relative_error_VoltageSteps"],
            "maximum_iterations": self.paras["maximum_iterations_VoltageSteps"],
        }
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

    @memory_decorator
    def loop_solver(self, circuit_contact, v_trial, area_factor, on_curve=True):
        if self.solve_model != "wf":
            self.start_from_solved(v_trial)
        bias_name = physics_drift_diffusion.GetContactBiasName(circuit_contact)
        devsim.set_parameter(device=self.device, name=bias_name, value=v_trial)
        try:
            self._solve_dc(bias_name, v_trial)
            if self.solve_model != "wf":
                check_balance(self.device, v_trial)
        except (devsim.error, Unbalanced):
            devsim.write_devices(file=os.path.join(self.path, "last_solvable.dd"), type="tecplot")
            raise
        if on_curve:
            self.voltage.append(v_trial)

        if self.solve_model !="wf":     
            self.keep_solved(v_trial)
            if self.hurkx:
                project_hurkx_field(self.device, self.region)
            if not on_curve:  # a step between two points of the IV and CV curves
                return
            physics_drift_diffusion.PrintCurrents(device=self.device, contact=circuit_contact)
            electron_current = devsim.get_contact_current(device=self.device, contact=circuit_contact, equation="ElectronContinuityEquation",)
            hole_current     = devsim.get_contact_current(device=self.device, contact=circuit_contact, equation="HoleContinuityEquation",)
            total_current    = electron_current + hole_current
            self.current.append(total_current*area_factor)
            if self.solve_model == "cv":
                devsim.circuit_alter(name="V1", value=v_trial)
                devsim.solve(type="ac", frequency=self.frequency_hz)
                current = complex(
                    devsim.get_circuit_node_value(node="V1.I", solution="ssac_real"),
                    devsim.get_circuit_node_value(node="V1.I", solution="ssac_imag"),
                )
                cap = 1e12 * small_signal.capacitance(current, self.excitation_v, self.frequency_hz) # pF/cm^dim
                self.capacitance.append(cap*area_factor)
            if self.with_noise:
                devsim.solve(type="noise", frequency=self.frequency_hz, output_node="V1.I")
                noise=devsim.get_circuit_node_value(node="V1.I")
                self.noise.append(noise)

    def get_voltage_values(self):
        return self.voltage
    def get_current_values(self):
        return self.current
    def get_cap_values(self):
        return self.capacitance
    def get_noise_values(self):
        return self.noise

#!/usr/bin/env python3
# -*- encoding: utf-8 -*-

'''
@File    :   solver_section.py
@Time    :   2024
@Author  :   Sen Zhao
@Version :   1.0
'''

import json
import math
import os
import time
from types import SimpleNamespace
from typing import cast

import devsim 
import numpy as np

from ..device.build_device import Detector
from ..device.build_device import SOLVER
from .create_mesh import DevsimMesh
from . import circuit_draw
from . import field_plots
from . import saved_point
from . import terminals
from . import tcad
from ..device.geometry import mesh_axes
from .reading import Reading, generation_term
from .create_parameter import create_parameter
from . import save_milestone
from . import loop_section
from . import hemt_solver_2d_transport_v1
from .hemt_sweep import sweep_settings
from . import physics_drift_diffusion
from .physics_irradiation import custom_levels
from .assets import bias_file_name
from .assets import field_pickle_path
from .assets import weighting_contacts
from .assets import written_whole
from .weighting import METAL
from .weighting import take_conductors_into_electrodes
from raser.supports.output import create_path
from .devsim_draw import draw_cv
from .devsim_draw import draw_iv


os.environ["OMP_NUM_THREADS"] = "1"

ASSEMBLY_THREADS = saved_point.ASSEMBLY_THREADS
ASSEMBLY_TASK_SIZE = saved_point.ASSEMBLY_TASK_SIZE


def _resolve_impact_model(detector):
    if not detector.has_avalanche:
        return None
    if detector.dimension != 1:
        detector.impact_generation  # noted: a field solved edge by edge is not this one
    return detector.avalanche_model


def _voltage_milestones(v_goal, milestone_step):
    if v_goal == 0:
        return []
    if milestone_step == 0:
        raise ValueError("Field milestone step must be non-zero")
    direction = 1.0 if v_goal > 0 else -1.0
    interval = abs(float(milestone_step))
    milestones = [
        direction * index * interval
        for index in range(1, int(abs(v_goal) / interval) + 1)
    ]
    if not milestones or abs(milestones[-1]) < abs(v_goal):
        milestones.append(float(v_goal))
    return milestones


def _legacy_solver_parameters(configuration, *, weightfield):
    solver = configuration["solver"]
    initial = solver["initial"]
    voltage_step = solver["voltage_step"]
    flux_step = solver["flux_step"]
    ac = solver["ac"]
    voltage = loop_section.step_settings(
        "voltage_step", voltage_step["initial"], voltage_step["increase_factor"], voltage_step["decrease_factor"]
    )
    flux = loop_section.step_settings(
        "flux_step", flux_step["initial"], flux_step["increase_factor"], flux_step["decrease_factor"]
    )
    maximum = voltage_step.get("maximum")
    if maximum is not None:
        maximum = float(maximum)
        if not math.isfinite(maximum) or maximum <= 0:
            raise ValueError("voltage_step.maximum must be a finite positive voltage")
    limit = solver["current_limit"]
    if limit is not None:
        limit = loop_section.number("field.solver.current_limit", limit)
        if not math.isfinite(limit) or limit <= 0:
            raise ValueError(f"field.solver.current_limit must be a finite positive current [A] or null, not {limit!r}")
    return {
        "absolute_error_Initial": float(initial["absolute_error"]),
        "relative_error_Initial": float(initial["relative_error"]),
        "maximum_iterations_Initial": int(initial["maximum_iterations"]),
        "absolute_error_VoltageSteps": float(voltage_step["absolute_error"]),
        "relative_error_VoltageSteps": float(voltage_step["relative_error"]),
        "maximum_iterations_VoltageSteps": int(
            voltage_step["maximum_iterations"]
        ),
        "milestone_mode": True,
        "milestone_step": float(solver["saved_voltage_interval"]),
        "curve_step": float(solver["curve_voltage_interval"]),
        "current_limit": math.inf if limit is None else limit,
        "increase_factor": voltage[1],
        "decrease_factor": voltage[2],
        "voltage_step": voltage[0],
        "voltage_step_maximum": math.inf if maximum is None else maximum,
        "flux_step_initial": flux[0],
        "flux_step_increase": flux[1],
        "flux_step_decrease": flux[2],
        "acreal": float(ac["real"]),
        "acimag": float(ac["imaginary"]),
        "frequency": float(ac["frequency"]),
        "area_factor": float(configuration["area_factor"]),
        "weightfield": bool(weightfield),
    }

def cells_to_fall_off(depth, pitch, tolerance):
    """Cells on either side of an electrode for its weighting potential to
    fall to `tolerance` in a fully depleted device.

    Far from the electrode the potential falls as exp(-pi * distance / depth)
    between the plane of the electrodes and the back. A device that is not
    fully depleted is thinner than that. The end of the row reflects what
    reaches it, which doubles it there.
    """
    return math.ceil(depth / (math.pi * pitch) * math.log(2 / tolerance))


def left_at_the_ends(device, region, pitch):
    """The largest weighting potential in the two end cells of a row, whose
    cells are `pitch` cm wide."""
    across = np.array(devsim.get_node_model_values(device=device, region=region, name="y"))
    potential = np.array(devsim.get_node_model_values(device=device, region=region, name="Potential"))
    ends = (across < across.min() + pitch) | (across > across.max() - pitch)
    return float(np.abs(potential[ends]).max())


# The unit of the capacitances of a mesh of each dimension: per area of a
# one-dimensional mesh, per length of a two-dimensional one.
CAPACITANCE_UNIT = {1: "F/cm^2", 2: "F/cm", 3: "F"}


def capacitances(device, electrode):
    """Capacitance from `electrode` to every other one, in a solved weighting
    field, in CAPACITANCE_UNIT of the mesh: `electrode` is at 1 V, the others
    at 0 V and the charge on each is what it holds. Every region of the
    weighting field is solved with its own permittivity, so the charge is
    that of the device.
    """
    return {
        name: abs(devsim.get_contact_charge(device=device, contact=name, equation="PotentialEquation"))
        for name in devsim.get_contact_list(device=device)
        if name != electrode
    }


def joined_metals(charges):
    """`charges` by contact name, those of a metal and its implant added up."""
    joined: dict[str, float] = {}
    for name, charge in charges.items():
        electrode = name.removesuffix(METAL)
        joined[electrode] = joined.get(electrode, 0.0) + charge
    return joined


def metal_capacitances(loop, device, region, electrode, area_factor):
    """The capacitances of the metal of `electrode`, from a solve with it
    alone at 1 V: "coupling", to its own implant; "to", to the other metals
    and to the electrodes without one; "to_implants", to the implants of the
    neighbours. In CAPACITANCE_UNIT of the mesh."""
    devsim.set_parameter(device=device, name=physics_drift_diffusion.GetContactBiasName(electrode), value=0.0)
    # the equation is linear: its whole step is the solution
    poisson = devsim.get_equation_command(device=device, region=region, name="PotentialEquation")
    devsim.equation(**{**poisson, "variable_update": "default"})
    loop.loop_solver(electrode + METAL, 1, area_factor, on_curve=False)
    to_others = capacitances(device, electrode + METAL)
    metals = {name.removesuffix(METAL) for name in to_others if name.endswith(METAL)}
    return {
        "coupling": to_others.pop(electrode),
        "to": {name.removesuffix(METAL): farad for name, farad in to_others.items() if name not in metals},
        "to_implants": {name: to_others[name] for name in to_others if name in metals},
    }


def neighbours_coupled(to_others, tolerance):
    """How far along the row an electrode carries a signal over: the number
    of "neighbour<n>" electrodes, from the nearest, each of which holds at
    least `tolerance` of the capacitance `to_others` adds up to. The count
    stops at the first neighbour that is not there. A total that is not a
    finite number above 0 is refused."""
    total = sum(to_others.values())
    if not (math.isfinite(total) and total > 0):
        raise ValueError(f"the capacitances to the other electrodes add up to {total}, not to a finite number above 0")
    coupled = 0
    while (to_next := to_others.get(f"neighbour{coupled + 1}")) is not None and to_next >= tolerance * total:
        coupled += 1
    return coupled


def _empty_devsim():
    """devsim emptied for another solve, with the linear solver it chose when
    it was loaded, which emptying forgets."""
    kept = {
        name: devsim.get_parameter(name=name)
        for name in ("direct_solver", "solver_callback")
        if name in devsim.get_parameter_list()
    }
    devsim.reset_devsim()
    for name, value in kept.items():
        devsim.set_parameter(name=name, value=value)


def build(kwargs, write=True):
    """The device of a solve, built in devsim up to the solve at 0 V: the
    detector that notes what is read from it, the mesh, the doping, the
    parameters of the material and the source on the electrodes. Everything
    the solve takes from the device is read here. With `write` false no file
    is written. Returns what `main` goes on with."""
    simname = kwargs['target']
    is_cv = kwargs['cv']
    is_wf = kwargs["wf"]
    irradiation_flux = kwargs["irradiation_flux"]
    v_goal = kwargs["bias"]
    
    configuration = {"solver": kwargs.get("solver", SOLVER), "area_factor": 1.0}
    paras = _legacy_solver_parameters(configuration, weightfield=is_wf)

    # Everything the solve takes from the device goes through this, and is noted.
    MyDetector = Reading(Detector(simname, kwargs.get("_files", {}).get("device"), kwargs.get("_mesh_files")))
    # What the device file says about the solve is read here, so that it is noted:
    # the settings of the solver, which kwargs["solver"] holds laid over SOLVER.
    MyDetector.device_dict.get("field", {}).get("solver")
    paras["area_factor"] = float(MyDetector.device_dict.get("area_factor", 1.0))
    # HEMT_TRANSPORT_V1_DISPATCH
    if MyDetector.device_dict.get("hemt_physics", {}).get("transport_model") == "drift_diffusion_v1":
        # What the HEMT solve reads from the device is read here as well,
        # so that all of it is noted before the solve starts.
        # The transfer sweep is that of `raser hemt`: told before anything is built.
        sweep_settings(kwargs.get("own") or {})
        hp = MyDetector.device_dict["hemt_physics"]
        for key in ("transport_v1", "al_mole_fraction", "ga_face", "pseudomorphic_barrier",
                    "polarization_parameter_set", "band_parameter_set", "polarization_spread_nm"):
            hp.get(key)
        mesh = MyDetector.device_dict["mesh"]
        mesh["2D_mesh"], mesh.get("plugin"), mesh.get("gmsh_mesh")
        "doping" in MyDetector.device_dict
        doping = MyDetector.device_dict.get("doping", {})
        if isinstance(doping, dict):
            for key in ("by_region", "Donors", "Acceptors", "Donors_ir", "Acceptors_ir"):
                doping.get(key)
        MyDetector.device_dict.get("temperature")
        for material in MyDetector.material_values:
            generation_term(MyDetector, material)
        "parameter" in MyDetector.device_dict
        MyDetector.dimension, MyDetector.temperature, MyDetector.device, MyDetector.region
        MyDetector.p_x, MyDetector.det_name
        MyDetector.mobility_model, MyDetector.bandgap_narrowing
        mesh_axes(MyDetector)
        return SimpleNamespace(MyDetector=MyDetector, paras=paras, hemt=True)
    if kwargs.get("own"):
        raise ValueError(
            f"{simname}: its field is solved by DEVSIM, which takes no field settings of an experiment's own, "
            f"as {', '.join(sorted(kwargs['own']))}"
        )
    if "frequency" in MyDetector.device_dict:
        paras["frequency"] = float(MyDetector.device_dict["frequency"])
    device = MyDetector.device
    region = MyDetector.region
    field_directory = kwargs.get("_field_directory")
    # A device that lists one electrode for a row of them has the mesh of one
    # cell. Its electric field repeats from cell to cell. The weighting
    # potential of an electrode does not, but it is the same for every
    # electrode: it is solved once, on the cell with cells on either side.
    listed = MyDetector.device_dict["read_out_contact"]
    cells_either_side = 0
    weighting_tolerance = float(configuration["solver"]["weighting_tolerance"])
    if (
        is_wf
        and len(listed) == 1
        and MyDetector.read_ele_num > 1
        and "resistive_layer" not in MyDetector.device_dict
    ):
        cells_either_side = kwargs.get("_cells_either_side") or cells_to_fall_off(
            MyDetector.l_z, MyDetector.p_x, weighting_tolerance
        )
        # a tolerance so large that the cells, rounded up, are still negative: no row
        if cells_either_side < 0:
            raise ValueError(
                f"field.solver.weighting_tolerance = {weighting_tolerance} gives "
                f"s = {cells_either_side} cells on either side of {MyDetector.det_name}; "
                "it must leave s >= 0"
            )
    # read only for a row that is widened, s > 0: no other device counts its
    # neighbours; the row is widened until the coupling falls below it
    crosstalk_tolerance = None
    if cells_either_side:
        crosstalk_tolerance = loop_section.number(
            "field.solver.crosstalk_tolerance", configuration["solver"]["crosstalk_tolerance"]
        )
        if not (math.isfinite(crosstalk_tolerance) and crosstalk_tolerance > 0):
            raise ValueError(
                f"field.solver.crosstalk_tolerance must be a finite number above 0, not {crosstalk_tolerance}"
            )
    MyDevsimMesh = DevsimMesh(
        cast(Detector, MyDetector),
        devsim_solve_paras=paras,
        output_directory=field_directory,
        cells_either_side=cells_either_side,
    )
    MyDevsimMesh.mesh_define(write=write)

    default_dimension = MyDetector.dimension
    floating = terminals.outer_floating(MyDetector.device_dict)
    if floating:
        paras["floating_contacts"] = floating
    if "outer_edge_section" in MyDetector.device_dict:
        paras["measurement_mode"] = MyDetector.device_dict["boundary_conditions"]["measurement_mode"]
        paras["current_contacts"] = {
            c["name"] for c in MyDetector.device_dict["mesh"]["gmsh_mesh"]["contact"]
        }
        if v_goal is not None and (not math.isfinite(v_goal) or v_goal > 0):
            raise ValueError("outer-edge bias must be finite and nonpositive")
        if is_cv and paras["measurement_mode"] != "cv":
            raise ValueError("a CV sweep requires CV wiring")
    cv_per_cm_power = 0 if "area_factor" in MyDetector.device_dict else 3 - default_dimension
    paras["has_current_scale"] = cv_per_cm_power == 0
    if not paras["has_current_scale"]:  # its currents are per cm^2 or per cm: the limit is one in A
        if MyDetector.device_dict.get("field", {}).get("solver", {}).get("current_limit") is not None:
            raise ValueError(
                f"{MyDetector.det_name}: field.solver.current_limit is a current in A, and a "
                f"{default_dimension}D device without area_factor has none: give it an area_factor"
            )
        paras["current_limit"] = math.inf
    irradiation = "defect" in MyDetector.device_dict and not is_wf
    create_parameter(MyDetector, device, region)

    irradiation_model = MyDetector.irradiation_model
    if irradiation_flux is None:
        irradiation_flux = MyDetector.irradiation_flux
    custom_defect = None
    if irradiation and irradiation_model == "custom":
        custom_defect = custom_levels(
            device, region, MyDetector.device_dict["defect"], irradiation_flux
        )
    impact_model = _resolve_impact_model(MyDetector)
    mobility_model = MyDetector.mobility_model
    MyDetector.bandgap_narrowing, MyDetector.srh_lifetime  # noted
        
    if is_wf is True:
        readout_contacts = weighting_contacts(MyDetector.device_dict)
        for i,c in enumerate(readout_contacts):
            devsim.circuit_element(name="V{}".format(i+1), n1=physics_drift_diffusion.GetContactBiasName(c), n2=0,
                    value=0.0, acreal=paras['acreal'], acimag=paras['acimag'],)
    else:
        bias_contact = MyDetector.device_dict['bias']['electrode']
        devsim.circuit_element(name="V1", n1=physics_drift_diffusion.GetContactBiasName(bias_contact), n2=0,
                           value=0.0, acreal=paras['acreal'], acimag=paras['acimag'],)
    # What the solve reads from the device further on is read here as well,
    # so that all of it is noted before the solve starts.
    mesh_axes(MyDetector)
    if cells_either_side:
        MyDetector.p_x, MyDetector.l_z
    if not is_wf and v_goal is None:
        MyDetector.device_dict['bias']['voltage']
    return SimpleNamespace(**{name: value for name, value in locals().items() if name != "kwargs"}, hemt=False)


def _merged(read, more):
    """`read` with what `more` notes added to it."""
    read["attributes"].update(more["attributes"])
    read["files"].update(more["files"])
    for key, value in more["keys"].items():
        if isinstance(value, dict) and isinstance(read["keys"].get(key), dict):
            read["keys"][key].update(value)
        else:
            read["keys"][key] = value
    return read


def _forget_devices():
    """Empty devsim of its devices, meshes and circuit, keeping its settings.
    The global permittivity is not one of them: it is a property of each
    region, and restoring it would give it to every region without its own.
    Assembly thread counts are capped to the current process's available CPUs."""
    previous = devsim.get_parameter_list()
    had_threads = "threads_available" in previous
    settings = {
        name: devsim.get_parameter(name=name)
        for name in previous
        if name not in saved_point.SKIPPED_GLOBALS
    }
    devsim.reset_devsim()
    for name, value in settings.items():
        devsim.set_parameter(name=name, value=value)
    if had_threads:
        saved_point.configure_assembly()


def _check_read_all(MyDetector, read_when_built):
    """Raise when the solve read from the device what its build did not."""
    more = [
        f"{kind}.{name}"
        for kind in ("attributes", "keys", "files")
        for name, value in json.loads(json.dumps(MyDetector.read))[kind].items()
        if read_when_built[kind].get(name) != value
    ]
    if more:
        raise RuntimeError(
            f"{MyDetector.det_name}: the solve read {more} from the device after it was built; "
            "everything a solve reads has to be read in solver_section.build"
        )


def read_of(kwargs):
    """What a full solve of the field reads from the device, and the axes of
    its mesh: {"read": ..., "axes": [...]}, as node.json holds them. The
    device is built once for the electric field and, when it has one, once
    for the weighting field; nothing is solved and no file is written. A
    HEMT device (hemt_physics.transport_model "drift_diffusion_v1" in its
    file) is solved by its own transport solver, which has no weighting
    field; every other device has one, and an error in building it is
    raised. For a TCAD field to be imported, kwargs["input"], no device is
    built: what the import reads is that of tcad.read_of."""
    if kwargs.get("input") is not None:
        simname = kwargs["target"]
        MyDetector = Reading(Detector(simname, kwargs.get("_files", {}).get("device"), kwargs.get("_mesh_files")))
        return tcad.read_of(MyDetector)
    built = build({**kwargs, "wf": False}, write=False)
    read = _merged({"attributes": {}, "keys": {}, "files": {}}, built.MyDetector.read)
    axes = list(mesh_axes(built.MyDetector))
    _forget_devices()
    if not built.hemt:
        read = _merged(read, build({**kwargs, "wf": True}, write=False).MyDetector.read)
        _forget_devices()
    return json.loads(json.dumps({"read": read, "axes": axes}))


def _write_curves(loop, path, cv_per_cm_power=None):
    """The IV curve, the currents of every contact and, given the power of cm
    it is per, the CV curve of the points `loop` has kept, into `path`."""
    draw_iv(V=loop.get_voltage_values(), I=loop.get_current_values(), path=path)
    per_contact = loop.get_contact_currents()
    if per_contact:
        with written_whole(os.path.join(path, "contact_currents.json")) as stream:
            json.dump(per_contact, stream, indent=2, allow_nan=False)
    if cv_per_cm_power is not None:
        draw_cv(V=loop.get_voltage_values(), C=loop.get_cap_values(), path=path, per_cm_power=cv_per_cm_power)


def main(kwargs):
    built = build(kwargs)
    saved_point.configure_assembly(kwargs.get("threads"))
    MyDetector, paras = built.MyDetector, built.paras
    read_when_built = json.loads(json.dumps(MyDetector.read))
    if built.hemt:
        result = hemt_solver_2d_transport_v1.run_hemt_transport(MyDetector, kwargs, paras)
        _check_read_all(MyDetector, read_when_built)
        folder = kwargs.get("_field_directory")
        if folder:
            save_milestone.save_record(
                str(folder), axes=mesh_axes(MyDetector), read=MyDetector.read
            )
            save_milestone.save_solved(str(folder), "potential", kwargs["bias"])
        return result
    is_cv, is_wf = built.is_cv, built.is_wf
    v_goal, irradiation_flux = built.v_goal, built.irradiation_flux
    device, region = built.device, built.region
    field_directory, cells_either_side = built.field_directory, built.cells_either_side
    weighting_tolerance, crosstalk_tolerance = built.weighting_tolerance, built.crosstalk_tolerance
    default_dimension, irradiation = built.default_dimension, built.irradiation
    irradiation_model, impact_model = built.irradiation_model, built.impact_model
    mobility_model = built.mobility_model
    if is_wf:
        readout_contacts = built.readout_contacts
    else:
        bias_contact = built.bias_contact
        cv_per_cm_power = built.cv_per_cm_power if is_cv else None
    T1 = time.time()
    print("================RASER info============\nWelcome to RASER TCAD PART, mesh load successfully\n=============info===============")
    devsim.set_parameter(name = "debug_level", value="info")
    devsim.set_parameter(name = "extended_solver", value=True)
    devsim.set_parameter(name = "extended_model", value=True)
    devsim.set_parameter(name = "extended_equation", value=True)
    
    if is_wf is True: # top priority
        solve_model = "wf"
    elif is_cv is True:
        solve_model = "cv"
    else:
        solve_model = None

    if field_directory is None:
        raise ValueError("Field execution requires a configuration directory")
    path = str(create_path(field_directory))
    save_milestone.save_record(path, axes=mesh_axes(MyDetector))

    loop=loop_section.loop_section(paras=paras,device=device,region=region,solve_model=solve_model,irradiation=irradiation,path=path,)
   
    if is_wf is True:
        v_trial=1
        print("=======RASER info========\nBegin simulation WeightingField\n======================")
        conductive_file = field_pickle_path(path, "Conductive", v_goal)
        if not conductive_file.exists():
            raise FileNotFoundError(
                f"the weighting field at {v_goal} V needs the field solved at that bias: "
                f"{conductive_file} is missing; solve it with `raser field {built.simname} -bias {v_goal}`"
            )
        for contact in readout_contacts:
            print(path)
            folder_path = os.path.join(path, "weightingfield")
            print(folder_path)
            if not os.path.exists(folder_path):
                os.makedirs(folder_path)
            # A file of the electrode that the node holds is not written
            # again: an electrode with both is not solved, one that lacks
            # one of them gets that file alone. A row solved again with more
            # cells keeps none of them: they are of the narrower row.
            again = bool(kwargs.get("_cells_either_side"))
            potential_file = field_pickle_path(os.path.join(folder_path, contact), "Potential", float(v_goal))
            capacitance_file = field_pickle_path(
                os.path.join(folder_path, contact), "Capacitance", float(v_goal)
            ).with_suffix(".json")
            has_potential = potential_file.is_file() and not again
            has_capacitance = capacitance_file.is_file() and not again
            if has_potential and has_capacitance:
                continue

            loop.initial_solver(contact=contact,set_contact_type=None,impact_model=impact_model,irradiation_model=irradiation_model,irradiation_flux=irradiation_flux,mobility_model=mobility_model,)
            take_conductors_into_electrodes(
                device, region, conductive_file, bias=v_goal,
                cell_width=float(MyDetector.p_x) * 1e-4 if cells_either_side else None,
            )
            metal = contact + METAL if contact + METAL in devsim.get_contact_list(device=device) else None
            if metal:
                devsim.set_parameter(
                    device=device, name=physics_drift_diffusion.GetContactBiasName(metal), value=v_trial
                )
            terminal_charges = None
            aliases = paras.get("contact_aliases", {})
            floating = paras.get("floating_contacts", {})
            if aliases or floating:
                terminal_charges, floating_report = terminals.weighting_solution(
                    device, contact, aliases, floating,
                    lambda voltage: loop.loop_solver(contact, voltage, paras["area_factor"], on_curve=False),
                )
            else:
                loop.loop_solver(circuit_contact=contact,v_trial=v_trial,area_factor=paras["area_factor"],)

            if cells_either_side:
                left = left_at_the_ends(device, region, float(MyDetector.p_x) * 1e-4)
                to_others = capacitances(device, contact)
                if metal:
                    del to_others[metal]
                    to_others = joined_metals(to_others)
                # The neighbours at the ends of the row hold what would have
                # gone further: one that is still coupled is not the last.
                coupled = neighbours_coupled(to_others, crosstalk_tolerance)
                if left > weighting_tolerance or coupled == cells_either_side:
                    more = math.ceil(1.5 * cells_either_side)
                    if more > 2 * cells_to_fall_off(MyDetector.l_z, MyDetector.p_x, weighting_tolerance):
                        raise ValueError(
                            f"the weighting potential of {contact} of {built.simname} at {v_goal} V does not fall off "
                            f"along the row: {left:.3g} is left {cells_either_side} cells away, where "
                            f"{to_others['neighbour{}'.format(cells_either_side)] / sum(to_others.values()):.3g} "
                            "of its capacitance is. "
                            "A conductive part of the device that touches the electrodes of the row does this"
                        )
                    _empty_devsim()
                    return main({**kwargs, "_cells_either_side": more})

            # Stored as the weighting field of the bias, as Potential_<bias>V.pkl.
            if not has_potential:
                save_milestone.save_milestone(device=device, v=float(v_goal), path=folder_path,dimension=default_dimension,contact_name=contact,is_wf=is_wf,cells_either_side=cells_either_side or None,axes=mesh_axes(MyDetector),)
                devsim.write_devices(file=os.path.join(folder_path,"weightingfield.dat"), type="tecplot")
            if has_capacitance:
                continue
            if terminal_charges is not None:
                to_others = {
                    name: abs(charge) for name, charge in terminal_charges.items()
                    if name != contact and name not in floating
                }
            elif not cells_either_side:
                to_others = capacitances(device, contact)
            stored = {
                "unit": CAPACITANCE_UNIT[default_dimension],
                "of": contact,
                "total": sum(to_others.values()),
                "to": to_others,
            }
            if cells_either_side:
                stored["neighbours_coupled"] = neighbours_coupled(to_others, crosstalk_tolerance)
            if terminal_charges is not None:
                stored["total"] = abs(terminal_charges[contact])
                stored["floating"] = floating_report
            if metal:
                stored["metal"] = metal_capacitances(loop, device, region, contact, paras["area_factor"])
            with written_whole(capacitance_file) as stream:
                json.dump(stored, stream, indent=1)
            
    elif is_wf is False:
        loop.initial_solver(
            contact=bias_contact,
            set_contact_type=None,
            impact_model=impact_model,
            irradiation_model=irradiation_model,
            irradiation_flux=irradiation_flux,
            mobility_model=mobility_model,
            custom_defect=built.custom_defect,
        )
        v_current = 0
        try:
            at_limit = loop.loop_solver(
                circuit_contact=bias_contact, v_trial=0, area_factor=paras["area_factor"],
                current_limit=paras["current_limit"],
            )
        except (devsim.error, loop_section.Unbalanced) as error:
            raise RuntimeError(
                f"{MyDetector.det_name}: the solve at 0 V failed and is not retried: {error}; the state at "
                f"the error is in {os.path.join(path, 'last_solvable.dd')}"
            ) from error
        save_milestone.save_milestone(device=device, v=0, path=path, dimension=default_dimension, contact_name=bias_contact, is_wf=is_wf, axes=mesh_axes(MyDetector),)
        save_milestone.save_solved(path, "potential", 0.0)
        dd = os.path.join(path, bias_file_name(0.0, ".dd"))
        devsim_device = os.path.join(path, bias_file_name(0.0, ".devsim"))
        devsim.write_devices(file=dd, type="tecplot")
        saved_point.save_point(device, devsim_device)
        # solve and save at 0V
        if v_goal is None:
            v_goal = float(MyDetector.device_dict['bias']['voltage'])
        direction = 1 if v_goal > 0 else -1
        milestone_step = direction * paras["milestone_step"]
        maximum_step = paras["voltage_step_maximum"]
        voltage_step = direction * min(abs(paras["voltage_step"]), maximum_step)

        step_too_small = False
        unbalanced = None
        milestone_flag = False
        goal_flag = False
        voltage_milestones = _voltage_milestones(v_goal, milestone_step)
        curve_points = _voltage_milestones(v_goal, paras['curve_step'] if v_goal > 0 else -paras['curve_step'])
        # a goal of 0 V is reached by the solve above
        while v_goal != 0 and not at_limit and abs(v_current) <= abs(v_goal):
            v_trial = v_current + voltage_step
            # The step ends at the nearest bias it has to stop at, if it would pass it.
            next_stop = min([v_goal] + voltage_milestones[:1] + curve_points[:1], key=abs)
            if abs(v_trial) > abs(next_stop):
                v_trial = next_stop
            if v_trial == v_current != v_goal:
                raise RuntimeError(
                    f"{MyDetector.det_name}: a step of {voltage_step:.6g} V from {v_current} V does not go towards {v_goal} V"
                )
            goal_flag = v_trial == v_goal
            milestone_flag = bool(voltage_milestones) and v_trial == voltage_milestones[0]
            on_curve = bool(curve_points) and v_trial == curve_points[0]
            try:
                at_limit = loop.loop_solver(
                    circuit_contact=bias_contact, v_trial=v_trial, area_factor=paras["area_factor"],
                    on_curve=on_curve, current_limit=paras["current_limit"],
                )
                voltage_step = direction * min(abs(voltage_step) * paras["increase_factor"], maximum_step)
                if on_curve:
                    curve_points.pop(0)
                print("=========RASER info===========\nConvergence success, voltage = {}, increased voltage step = {}\n================".format(v_trial, voltage_step))
                if (paras['milestone_mode']) and (milestone_flag or goal_flag):
                    save_milestone.save_milestone(device=device, v=v_trial, path=path, dimension=default_dimension, contact_name=bias_contact, is_wf=is_wf, axes=mesh_axes(MyDetector),)
                    save_milestone.save_solved(path, "potential", float(v_trial))
                    dd = os.path.join(path, bias_file_name(v_trial, ".dd"))
                    devsim_device = os.path.join(path, bias_file_name(v_trial, ".devsim"))
                    devsim.write_devices(file=dd, type="tecplot")
                    saved_point.save_point(device, devsim_device)
                    if goal_flag:
                        break
                    if milestone_flag:
                        voltage_milestones.pop(0)
                        milestone_flag = False
                if at_limit:
                    break

            except (devsim.error, loop_section.Unbalanced) as msg:
                milestone_flag = False
                goal_flag = False
                if isinstance(msg, devsim.error) and "Convergence failure" not in str(msg) and "negative or zero value before update" not in str(msg):
                    raise
                unbalanced = msg if isinstance(msg, loop_section.Unbalanced) else None
                # of the step that was tried, which a stop may have cut short
                voltage_step = (v_trial - v_current) * paras['decrease_factor']

                print("=========RASER info===========\nConvergence failure, voltage = {}, decreased voltage step = {}\n================".format(v_trial, voltage_step))
  
                if abs(voltage_step) < 1e-7:
                    step_too_small = True
                    break  
                low, high = sorted((v_current, v_trial))
                if not low < v_current + voltage_step < high:
                    raise RuntimeError(
                        f"{MyDetector.det_name}: the retry after the failed step to {v_trial!r} V lands on "
                        f"{v_current + voltage_step!r} V, not strictly between {v_current!r} V and {v_trial!r} V"
                    )
                continue  

            v_current = v_trial 

        else:
            print("Loop completed successfully.")
        if step_too_small:
            last_kept = float(loop.get_voltage_values()[-1])
            why = "Step size too small (less than 1e-7). Exiting loop."
            if unbalanced is not None:
                why = (
                    f"{MyDetector.det_name}: the solve converges but its currents do not balance, however small "
                    f"the bias step, down to 1e-7 V: {unbalanced}; the state is in {os.path.join(path, 'last_solvable.dd')}."
                )
            try:
                _write_curves(loop, path, cv_per_cm_power)
                curve = f"The curve up to {last_kept} V is in {os.path.join(path, 'iv.csv')}"
            except Exception as failed:  # noqa: BLE001 - said beside why the ramp ended, not in its place
                curve = f"The curve up to {last_kept} V could not be written: {failed!r}"
            raise RuntimeError(f"{why} {curve}") from unbalanced
        if at_limit and (last_kept := float(loop.get_voltage_values()[-1])) != v_goal:
            save_milestone.save_record(path, stopped={
                "voltage_V": last_kept, "current_A": loop.get_current_values()[-1], "limit_A": paras["current_limit"],
            })
        print("Loop completed successfully.")

    # The number of the field node is computed from what the build read.
    _check_read_all(MyDetector, read_when_built)
    if is_wf is True:
        # listed when the potential of every electrode is written
        save_milestone.save_solved(path, "weighting", float(v_goal))
        circuit_draw.maybe_draw_device_circuit(MyDetector, path, bias=float(v_goal))
    else:
        save_milestone.save_record(path, read=MyDetector.read)

        field_plots.draw_by_bias(path, path, save_milestone.record_of(path))
        _write_curves(loop, path, cv_per_cm_power)
    T2 =time.time()
    print("=========RASER info===========\nSimulation finish ,total used time: {}s !^w^!\n================".format(T2-T1))

"""The field of a device taken from a TCAD solution: a TDR file of Sentaurus,
solved at one bias, put into the field folder as a field solved at that bias.

The weighting field is not taken from TCAD. It is solved here on the mesh of
the file, as for a field solved by devsim: what conducts in the solution is
one potential with the electrode it touches, the rest is dielectric.
"""

import json
import math
import os
import pickle
import shutil
import tempfile
import uuid
from pathlib import Path

import devsim
import h5py
import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

from .assets import field_pickle_path
from .assets import voltage_label
from .assets import weighting_contacts
from .assets import written_whole
from ..model.material import OXIDE_RELATIVE_PERMITTIVITY
from ..model.material import RELATIVE_PERMITTIVITY
from .circuit_parameters import VACUUM_PERMITTIVITY_F_CM
from .circuit_parameters import WEIGHTING_CAPACITANCE_UNIT
from .conductive import conductive
from ..device.geometry import mesh_axes
from .reading import Reading
from .saved_point import configure_assembly
from .save_milestone import save_milestone
from .save_milestone import save_solved
from .save_milestone import tcad_semiconductor_regions
from .solved import record_of
from .solved import trapping_by_bias
from .solved import trapping_records
from .tdr_import import import_tdr
from .tdr_reader import read_dataset_metadata
from .weighting import CONDUCTOR_PERMITTIVITY
from raser.supports import figures

MICROMETRE = 1e-4  # cm: a TDR file is in micrometres, a field folder in cm
# What the conductive part is judged from, as a TDR file names them.
CARRIERS = ("eDensity", "hDensity", "DopingConcentration", "eMobility", "hMobility")
METALS = ("Aluminum", "Tungsten")
TRAPPING_MODES = ("tdr", "lifetime")
TRAPPING_RATE_FIELDS = ("TrappingRate_n", "TrappingRate_p")
TRAPPING_RATE_UNITS = ("s^-1", "1/s")
LIFETIME_FIELDS = ("eLifetime", "hLifetime")
LIFETIME_UNITS = ("s",)
# Oxynitride, SiOxNy, lies between the oxide and the nitride, about linearly in
# its nitrogen: the middle, 3.9 + 0.5 * (7.5 - 3.9). SRO, a silicon-rich oxide,
# lies between the oxide and silicon: a linear mixture with about 14 % of
# silicon by volume in the oxide.
# Neither is a measured value of the device.
PERMITTIVITY = {
    "Silicon": RELATIVE_PERMITTIVITY["Si"],
    "SiliconCarbide": RELATIVE_PERMITTIVITY["SiC"],
    "Oxide": OXIDE_RELATIVE_PERMITTIVITY["Oxide"],
    "Nitride": 7.5,
    "Oxynitride": 5.7,
    "SRO": 5.0,
    "Air": 1.0,
    "air": 1.0,
}

# The global linear solver devsim chose when it was loaded. reset_devsim()
# forgets it, and a second TCAD import in the same process would otherwise
# solve its weighting field with an unusable "unknown". The solver of another
# platform is not in this build: a hard-coded one aborts the process instead
# of raising, so only a solver seen in this process is put back.
SOLVER_PARAMETERS = ("direct_solver", "solver_callback")


def _solver_parameters():
    """The global linear-solver parameters devsim holds now."""
    return {
        name: devsim.get_parameter(name=name)
        for name in SOLVER_PARAMETERS
        if name in devsim.get_parameter_list()
    }


def _usable_solver(parameters):
    """`parameters` when they name a solver that can solve, else None. A
    "custom" solver without its callback cannot be put back either."""
    direct = parameters.get("direct_solver")
    if direct is None or direct == "unknown":
        return None
    if direct == "custom" and "solver_callback" not in parameters:
        return None
    return parameters


def _solver_snapshot():
    """The solver to put back after reset_devsim(): the one devsim holds now
    when it is usable, else the one it loaded with."""
    return _usable_solver(_solver_parameters()) or _usable_solver(
        _INITIAL_SOLVER_PARAMETERS
    )


def _restore_solver(parameters):
    """Put `parameters` back as the global linear solver after reset_devsim(),
    in the order a fresh devsim sets them."""
    if parameters.get("direct_solver") == "custom":
        devsim.set_parameter(name="solver_callback", value=parameters["solver_callback"])
    devsim.set_parameter(name="direct_solver", value=parameters["direct_solver"])


# What devsim loaded on this platform, whichever solver that is: "mkl_pardiso"
# where it is built in, "custom" with its callback where it is not.
_INITIAL_SOLVER_PARAMETERS = _solver_parameters()


def electrode_voltages(tdr):
    """The voltage on each electrode of the solution in `tdr`, in V, by the
    name the electrode has in the file."""
    with h5py.File(tdr, "r") as source:
        geometry = source["collection"]["geometry_0"]
        return {
            geometry[f"region_{int(dataset.attrs['region'])}"].attrs["name"].decode(): float(
                dataset["values"][0]
            )
            for dataset in geometry["state_0"].values()
            if dataset.attrs["name"].decode() == "ContactExternalVoltage"
        }


def bias_of(tdr, electrode, asked=None):
    """The bias the solution in `tdr` was solved at: the voltage the file
    holds for `electrode`, the electrode the device is biased on. `asked` is
    the bias of the command, if it gave one: it has to be that of the file,
    and is taken for a file that holds no electrode voltages."""
    voltages = electrode_voltages(tdr)
    if not voltages:
        if asked is None:
            raise ValueError(f"{tdr} holds no electrode voltages: give its bias with -bias")
        return float(asked)
    if electrode not in voltages:
        raise ValueError(
            f"{tdr} has no electrode {electrode}, the one the device is biased on; "
            f"its electrodes are {voltages}"
        )
    if asked is not None and float(asked) != voltages[electrode]:
        raise ValueError(
            f"{tdr} was solved with {voltages[electrode]} V on {electrode}, not at {asked} V"
        )
    return voltages[electrode]


def _nodes(device, region, dimension):
    """The nodes of a region, one row each, in the unit of the mesh."""
    return np.column_stack(
        [
            devsim.get_node_model_values(device=device, region=region, name=axis)
            for axis in "xyz"[:dimension]
        ]
    )


def conductive_nodes(device, region):
    """Which nodes of a region of a TCAD solution are conductive, 1.0 or 0.0
    each: a semiconductor by its carriers, its doping and the mobilities of
    the solution, a metal everywhere, another material nowhere."""
    material = devsim.get_material(device=device, region=region)
    stored = devsim.get_node_model_list(device=device, region=region)
    if material in METALS:
        return np.ones(len(devsim.get_node_model_values(device=device, region=region, name="x")))
    if "eDensity" not in stored and "hDensity" not in stored:
        return np.zeros(len(devsim.get_node_model_values(device=device, region=region, name="x")))
    missing = [name for name in CARRIERS if name not in stored]
    if missing:
        raise ValueError(
            f"the region {region} of the TCAD file holds no {', '.join(missing)}: "
            "its conductive part cannot be judged; plot eDensity, hDensity, Doping, "
            "eMobility and hMobility in the TCAD solve"
        )
    values = [
        np.array(devsim.get_node_model_values(device=device, region=region, name=name))
        for name in CARRIERS
    ]
    return conductive(*values).astype(float)


def set_up_weighting(device, dimension, is_conductive):
    """The equation of the weighting potential on every region of `device`,
    with `is_conductive` giving the conductive nodes of each region as 1.0 or
    0.0. Regions are joined across their interfaces. Every node at the place
    of an electrode node is held at the potential of that electrode, in
    whichever region it is: an electrode that lies on an interface holds both
    sides of it, where a contact equation of devsim holds only the side of
    its own region."""
    on_electrode = {}
    for contact in devsim.get_contact_list(device=device):
        (region,) = devsim.get_region_list(device=device, contact=contact)
        nodes = _nodes(device, region, dimension)
        for element in devsim.get_element_node_list(device=device, region=region, contact=contact):
            for node in element:
                on_electrode[tuple(nodes[node])] = contact
    held_by = {}
    for region in devsim.get_region_list(device=device):
        material = devsim.get_material(device=device, region=region)
        if material not in PERMITTIVITY and material not in METALS:
            raise ValueError(
                f"the region {region} of the TCAD file is of {material}, whose permittivity "
                f"is not known here (known: {sorted(PERMITTIVITY)})"
            )
        devsim.set_parameter(
            device=device, region=region, name="Permittivity", value=PERMITTIVITY.get(material, 1.0)
        )
        held_by[region] = [on_electrode.get(tuple(node)) for node in _nodes(device, region, dimension)]
        for name, values in (
            ("Conductive", [float(value) for value in is_conductive[region]]),
            ("Held", [float(contact is not None) for contact in held_by[region]]),
            ("HeldAt", [0.0] * len(held_by[region])),
            ("Potential", [0.0] * len(held_by[region])),
        ):
            devsim.node_solution(device=device, region=region, name=name)
            devsim.set_node_values(device=device, region=region, name=name, values=values)
        for name in ("Conductive", "Potential", "node_index"):
            devsim.edge_from_node_model(device=device, region=region, node_model=name)
        stiffness = (
            f"Permittivity * (1 + {CONDUCTOR_PERMITTIVITY} * Conductive@n0 * Conductive@n1)"
            " * EdgeInverseLength"
        )
        for name, equation in (
            ("WeightingFlux", f"{stiffness} * (Potential@n0 - Potential@n1)"),
            ("WeightingFlux:Potential@n0", stiffness),
            ("WeightingFlux:Potential@n1", f"-{stiffness}"),
        ):
            devsim.edge_model(device=device, region=region, name=name, equation=equation)
        # A node on an electrode is held at its potential by a stiff spring.
        devsim.node_model(
            device=device, region=region, name="Hold", equation="1e20 * Held * (Potential - HeldAt)"
        )
        devsim.node_model(device=device, region=region, name="Hold:Potential", equation="1e20 * Held")
        devsim.equation(
            device=device,
            region=region,
            name="PotentialEquation",
            variable_name="Potential",
            edge_model="WeightingFlux",
            node_model="Hold",
            variable_update="default",
        )
    for interface in devsim.get_interface_list(device=device):
        for name, equation in (
            ("Continuous", "Potential@r0 - Potential@r1"),
            ("Continuous:Potential@r0", "1"),
            ("Continuous:Potential@r1", "-1"),
        ):
            devsim.interface_model(device=device, interface=interface, name=name, equation=equation)
        devsim.interface_equation(
            device=device,
            interface=interface,
            name="PotentialEquation",
            interface_model="Continuous",
            type="continuous",
        )
    return held_by


def solve_weighting(device, held_by, electrode):
    """The weighting potential of `electrode`, left in the node solution
    Potential of every region: 1 on that electrode, 0 on the others."""
    if electrode not in devsim.get_contact_list(device=device):
        raise ValueError(
            f"the TCAD file has no electrode {electrode} to read out; "
            f"its electrodes are {list(devsim.get_contact_list(device=device))}"
        )
    for region, contacts in held_by.items():
        devsim.set_node_values(
            device=device,
            region=region,
            name="HeldAt",
            values=[float(contact == electrode) for contact in contacts],
        )
    devsim.solve(type="dc", absolute_error=1e-6, relative_error=1e-6, maximum_iterations=20)


def capacitances(device, dimension, held_by, electrode):
    """Capacitance from `electrode` to every other contact in a solved TCAD
    weighting field, in WEIGHTING_CAPACITANCE_UNIT[dimension].

    Each electrode and the conductive nodes joined to it by edges whose two
    ends are both conductive form one equipotential conductor; integrating the
    outward displacement flux `EdgeCouple * WeightingFlux` across the boundary
    of that conductor avoids cancellation in high-stiffness conductor edges
    and in the `1e20` electrode spring. Coordinates in DEVSIM are in um, so
    multiplying by `eps_0 * MICROMETRE**(dimension - 2)` converts the 1 V
    flux to F/cm^2 (1D), F/cm (2D) or F (3D).
    """
    regions = list(devsim.get_region_list(device=device))
    if not regions:
        return {}
    contact_list = list(devsim.get_contact_list(device=device))
    contact_index = {name: idx for idx, name in enumerate(contact_list)}
    if electrode not in contact_index:
        raise ValueError(
            f"the TCAD file has no electrode {electrode} to read out; "
            f"its electrodes are {contact_list}"
        )

    point_id: dict[tuple[float, ...], int] = {}
    region_point_ids: dict[str, np.ndarray] = {}
    for region in regions:
        coords = _nodes(device, region, dimension)
        ids = np.empty(len(coords), dtype=int)
        for local_idx, coord in enumerate(coords):
            key = tuple(float(value) for value in coord)
            vid = point_id.get(key)
            if vid is None:
                vid = len(point_id)
                point_id[key] = vid
            ids[local_idx] = vid
        region_point_ids[region] = ids

    conductive_edges_u: list[np.ndarray] = []
    conductive_edges_v: list[np.ndarray] = []
    region_edges: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    electrode_seeds: dict[str, set[int]] = {name: set() for name in contact_list}
    for region in regions:
        if "node_index@n0" not in devsim.get_edge_model_list(device=device, region=region):
            devsim.edge_from_node_model(device=device, region=region, node_model="node_index")
        n0 = np.asarray(
            devsim.get_edge_model_values(device=device, region=region, name="node_index@n0"),
            dtype=int,
        )
        n1 = np.asarray(
            devsim.get_edge_model_values(device=device, region=region, name="node_index@n1"),
            dtype=int,
        )
        region_edges[region] = (n0, n1)
        cond = (
            np.asarray(
                devsim.get_node_model_values(device=device, region=region, name="Conductive"),
                dtype=float,
            )
            > 0.5
        )
        both_cond = cond[n0] & cond[n1]
        ids = region_point_ids[region]
        if both_cond.any():
            conductive_edges_u.append(ids[n0[both_cond]])
            conductive_edges_v.append(ids[n1[both_cond]])
        for local_idx, contact in enumerate(held_by[region]):
            if contact is not None:
                electrode_seeds.setdefault(contact, set()).add(int(ids[local_idx]))

    if not electrode_seeds[electrode]:
        raise ValueError(
            f"the contact {electrode} of the TCAD mesh has no nodes: "
            "its weighting capacitance cannot be computed"
        )

    n_vertices = len(point_id)
    if conductive_edges_u:
        u = np.concatenate(conductive_edges_u)
        v = np.concatenate(conductive_edges_v)
        graph = coo_matrix((np.ones(len(u)), (u, v)), shape=(n_vertices, n_vertices))
        _, labels = connected_components(graph, directed=False)
    else:
        labels = np.arange(n_vertices, dtype=int)

    component_contacts: dict[int, set[str]] = {}
    for contact, seeds in electrode_seeds.items():
        for vid in seeds:
            component_contacts.setdefault(int(labels[vid]), set()).add(contact)
    for comp, contacts in sorted(component_contacts.items()):
        if len(contacts) >= 2:
            names = sorted(contacts)
            joined = " and ".join(names) if len(names) == 2 else ", ".join(names)
            raise ValueError(
                f"a conductive piece of the TCAD field joins the electrodes {joined}: "
                "it makes them one conductor and their capacitance about "
                "CONDUCTOR_PERMITTIVITY times too large"
            )

    comp_owner = np.full(int(labels.max()) + 1 if n_vertices else 0, -1, dtype=int)
    for comp, contacts in component_contacts.items():
        (only_contact,) = contacts
        comp_owner[comp] = contact_index[only_contact]
    vertex_owner = comp_owner[labels]

    flux_out = np.zeros(len(contact_list), dtype=float)
    for region in regions:
        n0, n1 = region_edges[region]
        ids = region_point_ids[region]
        o0 = vertex_owner[ids[n0]]
        o1 = vertex_owner[ids[n1]]
        crossing = o0 != o1
        if not crossing.any():
            continue
        edge_flux = np.asarray(
            devsim.get_edge_model_values(device=device, region=region, name="EdgeCouple"),
            dtype=float,
        ) * np.asarray(
            devsim.get_edge_model_values(device=device, region=region, name="WeightingFlux"),
            dtype=float,
        )
        out_mask = crossing & (o0 >= 0)
        if out_mask.any():
            np.add.at(flux_out, o0[out_mask], edge_flux[out_mask])
        in_mask = crossing & (o1 >= 0)
        if in_mask.any():
            np.add.at(flux_out, o1[in_mask], -edge_flux[in_mask])

    scale = VACUUM_PERMITTIVITY_F_CM * (MICROMETRE ** (dimension - 2))
    return {
        name: float(abs(flux_out[contact_index[name]]) * scale)
        for name in contact_list
        if name != electrode
    }


def _store(path, values, points, bias, dimension):
    stored_points = np.concatenate(points)
    if dimension == 1:
        # a line has one coordinate per node, as save_milestone writes it
        stored_points = stored_points.reshape(-1)
    with written_whole(path, "wb") as file:
        pickle.dump(
            {
                "values": np.concatenate(values),
                "points": stored_points.tolist(),
                "metadata": {"voltage": bias, "dimension": dimension},
            },
            file,
        )


def _reads(my_d):
    """What an import takes from the device, read through `my_d`, a Reading:
    the electrode of the bias, the dimension, the weighting contacts and the
    axes. Returns them."""
    electrode = my_d.device_dict["bias"]["electrode"]
    dimension = my_d.dimension
    contacts = weighting_contacts(my_d.device_dict)
    return electrode, dimension, contacts, mesh_axes(my_d)


def read_of(my_d):
    """What an import of a TCAD field reads from the device `my_d`, a
    Detector or a Reading of one, and the axes of its files:
    {"read": ..., "axes": [...]}, as node.json holds them. The TCAD file is
    not read; devsim is not called."""
    my_d = my_d if isinstance(my_d, Reading) else Reading(my_d)
    axes = _reads(my_d)[3]
    return json.loads(json.dumps({"read": my_d.read, "axes": list(axes)}))


def _points(device, dimension, flip):
    """The nodes of every region of `device` in cm, as the files of a field
    hold them: with their coordinates in reversed order when `flip`."""
    return [
        MICROMETRE * _nodes(device, region, dimension)[:, ::-1 if flip else 1]
        for region in devsim.get_region_list(device=device)
    ]


def _weighting_files(folder, contact, bias):
    """Potential_<V>V.pkl and Capacitance_<V>V.json of `contact` at `bias` in
    the field folder."""
    wf_dir = os.path.join(folder, "weightingfield", contact)
    return (
        field_pickle_path(wf_dir, "Potential", bias),
        field_pickle_path(wf_dir, "Capacitance", bias).with_suffix(".json"),
    )


def _write_weighting(
    device, dimension, is_conductive, points, contacts, folder, bias, lacking=False
):
    """The weighting potential of each of `contacts`, solved on `device`, and
    its capacitances to the other electrodes, into `folder`. With `lacking`
    only the files that are not there are written, and an electrode that has
    both is not solved."""
    regions = devsim.get_region_list(device=device)
    held_by = set_up_weighting(device, dimension, is_conductive)
    for contact in contacts:
        potential, capacitance = _weighting_files(folder, contact, bias)
        written = [path for path in (potential, capacitance) if lacking and path.is_file()]
        if len(written) == 2:
            continue
        solve_weighting(device, held_by, contact)
        os.makedirs(potential.parent, exist_ok=True)
        if potential not in written:
            _store(
                potential,
                [
                    np.array(devsim.get_node_model_values(device=device, region=region, name="Potential"))
                    for region in regions
                ],
                points,
                bias,
                dimension,
            )
        if capacitance not in written:
            to_others = capacitances(device, dimension, held_by, contact)
            stored = {
                "unit": WEIGHTING_CAPACITANCE_UNIT[dimension],
                "of": contact,
                "total": sum(to_others.values()),
                "to": to_others,
            }
            with written_whole(capacitance) as stream:
                json.dump(stored, stream, indent=1)


def _validated_dataset(device, region, name, meta, allowed_units, *, strictly_positive):
    """Validate unit, conversion factor, finiteness and sign of one nodal dataset."""
    if meta["nrows"] != 1:
        raise ValueError(
            f"dataset {name} in region {region} has {meta['nrows']} rows: "
            "expected a scalar nodal dataset (1 row)"
        )
    unit = meta["unit"]
    if unit not in allowed_units:
        expected = " or ".join(repr(item) for item in allowed_units)
        raise ValueError(
            f"dataset {name} in region {region} has unit {unit!r}: expected {expected}"
        )
    factor = meta["conversion_factor"]
    if isinstance(factor, (bool, np.bool_)):
        raise ValueError(
            f"dataset {name} in region {region} has conversion factor {factor!r}: "
            "expected a number, not a boolean"
        )
    if not math.isfinite(factor) or factor <= 0.0:
        raise ValueError(
            f"dataset {name} in region {region} has invalid conversion factor {factor!r}: "
            "expected a finite positive number"
        )
    raw = np.asarray(devsim.get_node_model_values(device=device, region=region, name=name), dtype=float)
    if not np.all(np.isfinite(raw)):
        raise ValueError(f"dataset {name} in region {region} contains non-finite values")
    # The sign is judged on the raw values first: a tiny negative value times a
    # tiny positive factor can underflow to -0.0 and slip through >= 0.
    if strictly_positive:
        if not np.all(raw > 0.0):
            raise ValueError(
                f"dataset {name} in region {region} must be strictly positive "
                f"(min={float(np.min(raw)):.6g})"
            )
    elif not np.all(raw >= 0.0):
        raise ValueError(
            f"dataset {name} in region {region} must be non-negative "
            f"(min={float(np.min(raw)):.6g})"
        )
    values = raw * factor
    if not np.all(np.isfinite(values)):
        raise ValueError(f"dataset {name} in region {region} contains non-finite values")
    if strictly_positive:
        if not np.all(values > 0.0):
            raise ValueError(
                f"dataset {name} in region {region} must be strictly positive "
                f"(min={float(np.min(values)):.6g})"
            )
        reciprocal = 1.0 / values
        if not np.all(np.isfinite(reciprocal)):
            raise ValueError(
                f"dataset {name} in region {region} has a reciprocal that is not finite: "
                "the lifetime is too small for its trapping rate"
            )
    elif not np.all(values >= 0.0):
        raise ValueError(
            f"dataset {name} in region {region} must be non-negative "
            f"(min={float(np.min(values)):.6g})"
        )
    return values


def _resolve_tcad_trapping(tdr, device, trapping):
    """Extract and validate trapping rates for all semiconductor regions of an imported TDR.

    Returns (trapping_rates_by_region_or_None, node_record_trapping_dict).
    """
    if trapping not in TRAPPING_MODES:
        raise ValueError(
            f"unsupported TCAD trapping mode {trapping!r}: choose one of {TRAPPING_MODES}"
        )

    semiconductor_regions = tcad_semiconductor_regions(device)
    if trapping == "tdr":
        if not semiconductor_regions:
            return None, {"available": False, "source": "none"}
        metadata = read_dataset_metadata(
            tdr, names=TRAPPING_RATE_FIELDS, regions=semiconductor_regions
        )
        present = [
            (region, name)
            for region in semiconductor_regions
            for name in TRAPPING_RATE_FIELDS
            if (region, name) in metadata
        ]
        missing = [
            (region, name)
            for region in semiconductor_regions
            for name in TRAPPING_RATE_FIELDS
            if (region, name) not in metadata
        ]
        if not present:
            return None, {"available": False, "source": "none"}
        if missing:
            missing_desc = ", ".join(f"{region}:{name}" for region, name in missing)
            raise ValueError(
                f"{tdr} provides incomplete custom trapping rates (missing {missing_desc}): "
                "all semiconductor regions must provide both TrappingRate_n and TrappingRate_p in s^-1"
            )
        rates = {}
        for region in semiconductor_regions:
            rate_n = _validated_dataset(
                device,
                region,
                "TrappingRate_n",
                metadata[(region, "TrappingRate_n")],
                TRAPPING_RATE_UNITS,
                strictly_positive=False,
            )
            rate_p = _validated_dataset(
                device,
                region,
                "TrappingRate_p",
                metadata[(region, "TrappingRate_p")],
                TRAPPING_RATE_UNITS,
                strictly_positive=False,
            )
            rates[region] = (rate_n, rate_p)
        return rates, {"available": True, "source": "tdr"}

    if not semiconductor_regions:
        raise ValueError(
            f"{tdr} has no semiconductor region with DopingConcentration for lifetime trapping approximation"
        )
    metadata = read_dataset_metadata(
        tdr, names=LIFETIME_FIELDS, regions=semiconductor_regions
    )
    missing = [
        (region, name)
        for region in semiconductor_regions
        for name in LIFETIME_FIELDS
        if (region, name) not in metadata
    ]
    if missing:
        missing_desc = ", ".join(f"{region}:{name}" for region, name in missing)
        raise ValueError(
            f"{tdr} cannot use lifetime trapping approximation (missing {missing_desc}): "
            "all semiconductor regions must provide both eLifetime and hLifetime in s"
        )
    rates = {}
    for region in semiconductor_regions:
        tau_e = _validated_dataset(
            device,
            region,
            "eLifetime",
            metadata[(region, "eLifetime")],
            LIFETIME_UNITS,
            strictly_positive=True,
        )
        tau_h = _validated_dataset(
            device,
            region,
            "hLifetime",
            metadata[(region, "hLifetime")],
            LIFETIME_UNITS,
            strictly_positive=True,
        )
        rate_n = 1.0 / tau_e
        rate_p = 1.0 / tau_h
        if not np.all(np.isfinite(rate_n)) or not np.all(np.isfinite(rate_p)):
            raise ValueError(
                f"inverse lifetime overflowed to non-finite trapping rate in region {region}"
            )
        rates[region] = (rate_n, rate_p)
    return rates, {"available": True, "source": "lifetime"}


def _staged_files(staging):
    """Every file the import wrote in `staging`, with the place it goes."""
    for root, _, names in os.walk(staging):
        for name in names:
            source = Path(root) / name
            yield source, source.relative_to(staging)


def _trapping_files(folder, bias):
    """The trapping rates and the trapping-rate plot of `bias`: the files an
    earlier import may have left, which one without trapping rates drops."""
    files = [field_pickle_path(folder, prefix, bias) for prefix in TRAPPING_RATE_FIELDS]
    stem = figures.file_name("trapping_rate", (bias, "V"))
    files.extend(Path(folder) / "plots" / f"{stem}.{suffix}" for suffix in ("png", "pdf"))
    return files


def _publish(staging, folder, removals, record):
    """Move the files of `staging` into `folder`, drop `removals`, and write
    `record` as node.json, as one step.

    Every file that a replacement or a removal touches is first copied into
    .backup-<random> of the folder, so node.json stays readable until its own
    atomic replacement and nothing is moved out of the node before the last
    step. A failure at any point deletes the files published so far and puts
    all backups back. Only a complete rollback removes the backup; when the
    rollback itself fails the backup is kept and the error names it, since it
    may hold the only copy of the node."""
    stamp = uuid.uuid4().hex
    backup = Path(folder) / f".backup-{stamp}"
    backup.mkdir()
    published = []
    saved = []
    written = None
    keep_backup = False
    try:
        pairs = [(source, Path(folder) / relative) for source, relative in _staged_files(staging)]
        for target in [target for _, target in pairs] + list(removals) + [Path(folder) / "node.json"]:
            if target.exists():
                kept = backup / target.relative_to(folder)
                kept.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(target, kept)
                saved.append((kept, target))
        for source, target in pairs:
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(source, target)
            published.append(target)
        for target in removals:
            target.unlink(missing_ok=True)
        written = Path(folder) / f".node-{stamp}.json"
        written.write_text(json.dumps(record, indent=2))
        os.replace(written, Path(folder) / "node.json")
        published.append(Path(folder) / "node.json")
    except BaseException as error:
        try:
            for target in published:
                target.unlink(missing_ok=True)
            if written is not None:
                written.unlink(missing_ok=True)
            for kept, target in saved:
                target.parent.mkdir(parents=True, exist_ok=True)
                os.replace(kept, target)
        except BaseException as rollback_error:
            keep_backup = True
            raise RuntimeError(
                f"publishing the import in {folder} failed ({error!r}) and putting its "
                f"files back failed too ({rollback_error!r}): what they held before the "
                f"import is kept in {backup}"
            ) from error
        raise
    finally:
        if not keep_backup:
            shutil.rmtree(backup, ignore_errors=True)


def import_field(tdr, my_d, folder, asked=None, flip=False, trapping="tdr", *, threads: int | None = None):
    """Put the solution in `tdr` into `folder` as the field of `my_d` at the
    bias of the file, with its conductive part and the weighting potential and
    capacitances (Capacitance_<V>V.json) of each read-out electrode, and list
    them in node.json as solved. Returns that bias.

    Everything is written into a staging folder of the node first and moved
    in only when the whole import has succeeded: a solve that fails while the
    weighting field is made leaves the node as it was, without the trapping
    rates of the bias. The files already in the node are backed up while they
    are replaced, so an import that fails half way through the move leaves
    the node as it was instead of with a new .pkl and an old node.json. Each
    bias keeps its own trapping record in node.json, so importing one bias
    with trapping rates and another without leaves both readable."""
    if trapping not in TRAPPING_MODES:
        raise ValueError(
            f"unsupported TCAD trapping mode {trapping!r}: choose one of {TRAPPING_MODES}"
        )
    my_d = Reading(my_d)
    electrode, dimension, read_out, axes = _reads(my_d)
    read_first = json.loads(json.dumps(my_d.read))
    bias = bias_of(tdr, electrode, asked)
    folder = Path(folder)
    # The trapping record of the biases already imported, validated before
    # anything is written: a damaged record stops the import it would extend.
    record = record_of(folder)
    entries = trapping_records(record, folder / "node.json")
    kept_solver = _solver_snapshot()
    if kept_solver is None:
        raise RuntimeError(
            f"{my_d.det_name}: DEVSIM holds no usable linear solver to put back after "
            "reset_devsim(), and did not load one either; solve the weighting field on a "
            "build of DEVSIM that provides a direct solver"
        )
    _restore_solver(kept_solver)
    staging = folder / f".import-{uuid.uuid4().hex}"
    try:
        staging.mkdir(parents=True)
        try:
            device = import_tdr(tdr, str(staging / "converted.devsim"))
            trapping_rates, trapping_entry = _resolve_tcad_trapping(tdr, device, trapping)
            save_milestone(
                device,
                bias,
                str(staging),
                dimension,
                None,
                False,
                is_tcad=True,
                is_flip=flip,
                axes=axes,
                trapping_rates=trapping_rates,
            )
            regions = devsim.get_region_list(device=device)
            is_conductive = {region: conductive_nodes(device, region) for region in regions}
            points = _points(device, dimension, flip)
            _store(
                field_pickle_path(staging, "Conductive", bias),
                [is_conductive[region] for region in regions],
                points,
                bias,
                dimension,
            )
            configure_assembly(threads)
            _write_weighting(device, dimension, is_conductive, points, read_out, staging, bias)
        finally:
            devsim.reset_devsim()
            _restore_solver(kept_solver)
        # the node is named by what read_of reads
        more = [
            f"{kind}.{name}"
            for kind in ("attributes", "keys", "files")
            for name, value in json.loads(json.dumps(my_d.read))[kind].items()
            if read_first[kind].get(name) != value
        ]
        if more:
            raise RuntimeError(
                f"{my_d.det_name}: the import read {more} from the device besides what tcad.read_of reads"
            )
        # A record written under another spelling of the same bias, "57.0"
        # for an import at 57, is replaced instead of being kept beside it.
        for label in [label for label in entries if voltage_label(float(label)) == voltage_label(bias)]:
            del entries[label]
        entries[voltage_label(bias)] = trapping_entry
        record["axes"] = list(axes)
        record["read"] = my_d.read
        record["trapping"] = trapping_by_bias(entries)
        solved = record.setdefault("solved", {})
        for asset in ("potential", "weighting"):
            if bias not in solved.setdefault(asset, []):
                solved[asset].append(bias)
        removals = [] if trapping_entry["available"] else _trapping_files(folder, bias)
        _publish(staging, folder, removals, record)
        return bias
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def complete_weighting(tdr, my_d, folder, asked=None, flip=False, *, threads: int | None = None):
    """Add to `folder`, the field of `my_d` imported from `tdr`, the weighting
    potentials and capacitances (Capacitance_<V>V.json) of its read-out
    electrodes that it lacks, and list the weighting field in node.json as
    solved. A field imported before the capacitances were written has none.
    The files the folder holds are left as they are. Returns the bias."""
    electrode, dimension, read_out, _ = _reads(my_d)
    bias = bias_of(tdr, electrode, asked)
    try:
        with tempfile.TemporaryDirectory() as scratch:
            device = import_tdr(tdr, os.path.join(scratch, "converted.devsim"))
        is_conductive = {
            region: conductive_nodes(device, region)
            for region in devsim.get_region_list(device=device)
        }
        configure_assembly(threads)
        _write_weighting(
            device,
            dimension,
            is_conductive,
            _points(device, dimension, flip),
            read_out,
            folder,
            bias,
            lacking=True,
        )
    finally:
        devsim.reset_devsim()
    save_solved(str(folder), "weighting", bias)
    return bias

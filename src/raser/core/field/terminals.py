"""Circuit connections of mesh contacts and charge integrated by terminal."""

import math

import devsim
import numpy as np

from .physics_drift_diffusion import GetContactBiasName


def outer_floating(definition):
    """Isolated metal has no external shunt in this half-section."""
    if "outer_edge_section" not in definition:
        return {}
    ports = definition["boundary_conditions"]["ports"]
    return {name: 0.0 for name, port in ports.items() if port["dc"] == "floating"}


def add_floating_nodes(floating, *, pin_initial=False):
    for index, (contact, capacitance) in enumerate(floating.items()):
        node = floating_node(contact)
        devsim.add_circuit_node(name=node, value=0.0)
        if pin_initial:
            devsim.circuit_element(name=f"Rpin{index}", n1=node, n2=0, value=1.0)
        if capacitance:
            devsim.circuit_element(
                name=f"Cfloat{index}", n1=node, n2=0, value=capacitance
            )


def release_initial_pins(floating):
    for index in range(len(floating)):
        devsim.circuit_alter(name=f"Rpin{index}", value=math.inf)


def floating_node(contact):
    return f"{contact}_floating"


def charges(device, aliases):
    """Signed displacement charge per terminal in the mesh's specific units."""
    result: dict[str, float] = {}
    for contact in devsim.get_contact_list(device=device):
        terminal = aliases.get(contact, contact)
        charge = devsim.get_contact_charge(
            device=device, contact=contact, equation="PotentialEquation"
        )
        result[terminal] = result.get(terminal, 0.0) + charge
    return result


def weighting_solution(device, driven, aliases, floating, solve):
    """Set floating voltages by the Maxwell capacitance matrix and solve again."""
    names = tuple(floating)
    primary = set(devsim.get_contact_list(device=device)) - aliases.keys()

    def excite(voltages):
        for contact in sorted(primary):
            devsim.set_parameter(
                device=device,
                name=GetContactBiasName(contact),
                value=voltages.get(contact, 0.0),
            )
        solve(voltages.get(driven, 0.0))
        return charges(device, aliases)

    def at_floating(contact_charges):
        return np.asarray([contact_charges[name] for name in names])

    excited = excite({driven: 1.0})
    if not names:
        return excited, {}
    basis = [excite({name: 1.0}) for name in names]
    matrix = np.column_stack([at_floating(column) for column in basis])
    external = np.asarray(list(floating.values()))
    voltage = np.linalg.solve(matrix + np.diag(external), -at_floating(excited))
    voltages = {name: float(value) for name, value in zip(names, voltage, strict=True)}
    final = excite({**voltages, driven: 1.0})
    residuals = at_floating(final) + external * voltage
    if not np.isfinite(residuals).all() or np.max(np.abs(residuals)) > 1e-6 * abs(
        final[driven]
    ):
        raise RuntimeError(
            f"{device}: floating weighting charge is not conserved: {residuals}"
        )
    return final, {
        name: {
            "potential": voltages[name],
            "net_charge": float(residuals[index]),
            "external_charge": float(external[index] * voltage[index]),
            "self_capacitance": float(matrix[index, index]),
            "to_readout_capacitance": -excited[name],
            "reciprocity_error": basis[index][driven] - excited[name],
        }
        for index, name in enumerate(names)
    }

#!/usr/bin/env python3
# -*- encoding: utf-8 -*-

'''
Description:  physics_irradiation.py
@Date       : 2023/10/20
@Author     : XingChen Li, Chenxi Fu, Zhan Li
@version    : 3.0
'''

from itertools import chain

import devsim
import numpy as np

from raser.core.device.build_device import DEFECT_HOSTS
from raser.core.model.band_structure import silicon_thermal_velocities
from raser.core.model.constants import ELECTRON_MASS_KG, ELEMENTARY_CHARGE_C, PLANCK_J_S

from .model_create import (
    CreateEdgeModel,
    CreateEdgeModelDerivatives,
    CreateNodeModel,
    CreateNodeModelDerivative,
)

HURKX_FIELD_SQUARED = "HurkxFieldSquared"
HURKX_PROJECTION = "HurkxFieldProjection"
HPTM_TUNNEL_MASS = 0.25  # electron rest masses, Schwandt et al. (2018)
CARRIERS = ("Electrons", "Holes")
RASER_MATERIAL = {"Silicon": "Si", "SiliconCarbide": "SiC", "Diamond": "Diamond"}


def hptm_thermal_velocities(temperature: float) -> tuple[float, float]:
    """Electron and hole thermal velocities [cm/s] in silicon, Green (1990) Eqs. (10)-(12) and Table I."""
    return silicon_thermal_velocities(temperature)


def hurkx_field_scale(k_t: float, tunnel_mass: float) -> float:
    """Hurkx field scale E_0 = sqrt(8 m* (kT)^3)/(q hbar) [V/cm] for kT [J] and mass in m_0.

    Equivalence with Hurkx, Klaassen and Knuvers, IEEE Trans. Electron Devices
    39 (1992) 331, Eqs. (A2)-(A4): the paper defines
    F_Gamma = sqrt(24 m* (kT)^3)/(q hbar) = sqrt(3) * E_0.
    With x = |E| / E_0 = sqrt(3) * |E| / F_Gamma, the low-field saddle-point
    branch sqrt(pi) * x * exp(x^2 / 3) * (1 + erf((a / x - x) / 2)) reduces
    as a -> inf to 2 * sqrt(3 * pi) * (|E| / F_Gamma) * exp((|E| / F_Gamma)^2),
    matching Eq. (A2) identically, and the high-field endpoint branch matches
    Eq. (A4) identically.
    """
    hbar = PLANCK_J_S / (2 * np.pi)
    return (8 * ELECTRON_MASS_KG * tunnel_mass * k_t**3) ** 0.5 / (100 * ELEMENTARY_CHARGE_C * hbar)


def create_hurkx_field(device, region, k_t):
    """Create the field projection and its local potential derivatives."""
    mesh = {"device": device, "region": region}
    scale = hurkx_field_scale(k_t, HPTM_TUNNEL_MASS)
    dimension = devsim.get_dimension(device=device)
    # This stores a derived nodal field, with no corresponding equation.
    devsim.node_solution(**mesh, name=HURKX_FIELD_SQUARED)
    if dimension == 1:
        devsim.edge_from_node_model(**mesh, node_model="node_index")
        expression = f"(ElectricField / {scale:.17g})^2"
        CreateEdgeModel(device, region, HURKX_PROJECTION, expression)
        CreateEdgeModelDerivatives(device, region, HURKX_PROJECTION, expression, "Potential")
    else:
        devsim.element_from_node_model(**mesh, node_model="node_index")
        devsim.element_from_edge_model(**mesh, edge_model="ElectricField")
        devsim.element_from_edge_model(**mesh, edge_model="ElectricField", derivative="Potential")
        squares = " + ".join(f"ElectricField_{axis}^2" for axis in "xyz"[:dimension])
        expression = f"({squares}) / {scale**2:.17g}"
        devsim.element_model(**mesh, name=HURKX_PROJECTION, equation=expression)
        for node in range(dimension + 1):
            variable = f"Potential@en{node}"
            devsim.element_model(
                **mesh, name=f"{HURKX_PROJECTION}:{variable}",
                equation=f"diff({expression}, {variable})",
            )


def project_hurkx_field(device, region):
    """Update the nodal mean of |E/E_0|² using the Poisson control volumes."""
    mesh = {"device": device, "region": region}
    dimension = devsim.get_dimension(device=device)
    if dimension == 1:
        read, kind, suffix = devsim.get_edge_model_values, "edge", "n"
    else:
        read, kind, suffix = devsim.get_element_model_values, "element", "en"
    nodes = tuple(
        np.asarray(read(**mesh, name=f"node_index@{suffix}{i}"), dtype=np.intp)
        for i in range(dimension + 1)
    )
    volume = np.asarray(devsim.get_node_model_values(
        **mesh, name=devsim.get_parameter(**mesh, name="node_volume_model"),
    ))
    field_squared = np.asarray(read(**mesh, name=HURKX_PROJECTION))
    weights = tuple(
        np.asarray(read(**mesh, name=devsim.get_parameter(**mesh, name=f"{kind}_node{i}_volume_model"))) / volume[nodes[i]]
        for i in range(2)
    )
    field = np.zeros_like(volume)
    for index, weight in zip(nodes[:2], weights):
        field += np.bincount(index, weights=weight * field_squared, minlength=len(volume))
    devsim.set_node_values(**mesh, name=HURKX_FIELD_SQUARED, values=field.tolist())
    return nodes, weights, volume


def register_hurkx_assembly(device, region):
    """Assemble HPTM charge and generation in the existing three equations.

    The projection makes the nodal trap terms depend on off-node potentials.
    Apply its Jacobian by the chain rule in DEVSIM's bulk assembly callback.
    """
    mesh = {"device": device, "region": region}
    sources = (
        ("Potential", "HptmCharge", "-ElectronCharge * (TrappedHoles - TrappedElectrons)"),
        ("Electrons", "HptmElectronGeneration", "-ElectronCharge * U_r"),
        ("Holes", "HptmHoleGeneration", "ElectronCharge * U_r"),
    )
    for _, model, expression in sources:
        CreateNodeModel(device, region, model, expression)
        CreateNodeModelDerivative(device, region, model, expression, *CARRIERS, HURKX_FIELD_SQUARED)

    def assemble(what, time_mode):
        matrix: list[int | float] = []
        residual: list[int | float] = []
        # DEVSIM retains custom callbacks when individual devices are deleted.
        if time_mode != "DC" or device not in devsim.get_device_list():
            return matrix, residual, True
        if region not in devsim.get_region_list(device=device) or HURKX_FIELD_SQUARED not in devsim.get_node_model_list(**mesh):
            return matrix, residual, True

        nodes, weights, volume = project_hurkx_field(device, region)
        equations = {
            variable: np.asarray(devsim.get_equation_numbers(**mesh, variable=variable))
            for variable, _, _ in sources
        }
        if what != "MATRIXONLY":
            for variable, model, _ in sources:
                values = volume * devsim.get_node_model_values(**mesh, name=model)
                residual.extend(chain.from_iterable(zip(equations[variable].tolist(), values.tolist())))

        if what != "RHS":
            dimension = len(nodes) - 1
            read = devsim.get_edge_model_values if dimension == 1 else devsim.get_element_model_values
            suffix = "n" if dimension == 1 else "en"
            columns = tuple(equations["Potential"][neighbour].tolist() for neighbour in nodes)
            field_derivatives = tuple(
                np.asarray(read(**mesh, name=f"{HURKX_PROJECTION}:Potential@{suffix}{i}"))
                for i in range(len(nodes))
            )
            for variable, model, _ in sources:
                rows = equations[variable]
                for carrier in CARRIERS:
                    values = volume * devsim.get_node_model_values(**mesh, name=f"{model}:{carrier}")
                    matrix.extend(chain.from_iterable(
                        zip(rows.tolist(), equations[carrier].tolist(), values.tolist())
                    ))
                values = volume * devsim.get_node_model_values(**mesh, name=f"{model}:{HURKX_FIELD_SQUARED}")
                for index, weight in zip(nodes[:2], weights):
                    # DEVSIM takes flat (row, column, value) triples in assembly
                    # order. Only the column and derivative vary by neighbour.
                    block = [0.0] * (3 * len(index))
                    block[::3] = rows[index].tolist()
                    weighted = values[index] * weight
                    for column, derivative in zip(columns, field_derivatives):
                        block[1::3] = column
                        block[2::3] = (weighted * derivative).tolist()
                        matrix.extend(block)
        # DEVSIM applies its contact/interface row permutations to bulk entries.
        return matrix, residual, True

    devsim.custom_equation(name=f"Hptm:{device}:{region}", procedure=assemble)


def create_hurkx_gamma(device, region, name, carrier, level, dos=None):
    """Dimensionless Hurkx factor for one band, with smooth numerical junctions.

    `level` is the trap energy relative to midgap E_m [J] (positive toward the
    carrier's band edge: E_t_Ip for electrons, -E_t_Ip for holes). `dos` is
    the effective density of states of the carrier's band ("N_c" for electrons,
    "N_v" for holes), so both the trap depth (E_g/2 - level)/(kT) and the
    quasi-Fermi distance -log(carrier / dos) share the same band-edge energy
    reference (Hurkx, Klaassen & Knuvers 1992 Eqs. (7), (9a)-(9b)).
    """
    if dos is None:
        dos = "N_c" if carrier == "Electrons" else "N_v"

    def add(suffix, expression):
        model = name + suffix
        CreateNodeModel(device, region, model, expression)
        CreateNodeModelDerivative(device, region, model, expression, carrier, HURKX_FIELD_SQUARED)
        return model

    # On the physical domain the polynomial joins sqrt(S) at S=1e-10
    # with matching slope, and extends as zero to negative Newton iterates.
    s = add("SmallField", f"min(max({HURKX_FIELD_SQUARED} / 1e-10, 0), 1)")
    x = add("Field", f"ifelse({HURKX_FIELD_SQUARED} > 1e-10, "
            f"max({HURKX_FIELD_SQUARED}, 1e-10)^0.5, 1e-5 * {s}^2 * (2.5 - 1.5 * {s}))")
    # Hurkx, Klaassen & Knuvers (1992) Eqs. (7), (9a)-(9b): the tunneling barrier
    # in kT units is max(0, min((E_edge - E_t)/kT, ln(N_band / carrier))).
    # With trap_depth = (E_g/2 - level)/k_T and fermi_depth = -log(carrier / dos),
    # offset = trap_depth - fermi_depth; round max(offset, 0) over 1e-4 kT.
    trap_depth = f"(E_g/2 - ({level})) / k_T"
    offset = add("FermiOffset", f"{trap_depth} + log({carrier} / {dos})")
    part = f"ifelse({offset} > 1e-4, {offset}, max({offset} + 1e-4, 0)^2 / 4e-4)"
    depth = add("Depth", f"{trap_depth} - ({part})")
    a = add("SafeDepth", f"max({depth}, 1e-4)")
    cutoff = add("Cutoff", f"min(max({depth} / 1e-4, 0), 1)")
    b = add("Boundary", f"{a}^0.5")
    # The two saddle-point estimates agree at x=b but have different slopes.
    # Blend within 1% of b. Bound inactive arguments before evaluating models.
    left = add("LeftField", f"max(min({x}, 1.01 * {b}), 1e-15)")
    right = add("RightField", f"max({x}, 0.99 * {b})")
    weight = add("Branch", f"min(max(({x}/{b} - 0.99) / 0.02, 0), 1)")
    gamma_left = f"{np.pi**0.5:.17g} * {x} * exp({left}^2/3) * (1 + erf(({a}/{left} - {left})/2))"
    z = add("ErfcArg", f"({b} * {right})^0.5 - ({b}^3 / {right})^0.5")
    limited = f"min({z}, 20)"
    # Use the asymptotic erfcx smoothly above z=18 to avoid overflow in exp(z^2).
    tail = add("ErfcxTail", f"max({z}, 18)")
    tail_weight = add("ErfcxBlend", f"min(max(({z} - 18)/2, 0), 1)")
    asymptotic = f"(1 - 0.5/{tail}^2 + 0.75/{tail}^4) / ({np.pi**0.5:.17g} * {tail})"
    tail_blend = f"({tail_weight}^2 * (3 - 2 * {tail_weight}))"
    erfcx = add("Erfcx", f"(1 - {tail_blend}) * exp(({limited})^2) * erfc({limited}) + {tail_blend} * ({asymptotic})")
    gamma_right = f"({np.pi:.17g} * {b} * {right})^0.5 * exp({a} - 2*{b}^3/(3*{right})) * {erfcx}"
    blend = f"({weight}^2 * (3 - 2 * {weight}))"
    return add("", f"{cutoff}^2 * (3 - 2 * {cutoff}) * ((1 - {blend}) * ({gamma_left}) + {blend} * ({gamma_right}))")


def custom_levels(device, region, block, flux):
    """Convert validated device levels to the shared trap parameters."""
    mesh = {"device": device, "region": region}
    if "E_g" in devsim.get_node_model_list(**mesh):
        gap = min(devsim.get_node_model_values(**mesh, name="E_g"))
    else:
        gap = devsim.get_parameter(**mesh, name="E_g")
    scale = float(block.get("density_scale", 1))
    defects = []
    for index, level in enumerate(block["levels"]):
        depth = level["energy_from_band_ev"]
        if not 0 < depth * ELEMENTARY_CHARGE_C < gap:
            raise ValueError(
                f"defect.levels[{index}].energy_from_band_ev must be inside the "
                f"effective band gap (0, {gap / ELEMENTARY_CHARGE_C:g}) eV"
            )
        background = scale * level["density_cm3"]
        introduction = scale * level.get("g_int_cm1", 0)
        if not np.isfinite(background + introduction * flux):
            raise ValueError(
                f"defect.levels[{index}] concentration overflows at fluence {flux:g}"
            )
        defects.append(
            {
                "name": level["name"],
                "type": level["kind"],
                "band_edge": level["band_edge"],
                "depth_ev": depth,
                "N_t0": background,
                "g_int": introduction,
                "sigma_n_irr": level["sigma_n_cm2"],
                "sigma_p_irr": level["sigma_p_cm2"],
            }
        )
    return defects


def irradiation_defects(device, region, label, custom_defect=None):
    """The defects of the irradiation model `label`, as a list of dicts.

    A label that names no built-in model takes a non-empty `custom_defect`
    list; otherwise a ValueError is raised.
    """
    if label == "custom":
        material = devsim.get_material(device=device, region=region)
        if RASER_MATERIAL.get(material) not in DEFECT_HOSTS[label]:
            raise ValueError(f"{label} is not available for material {material!r}")
    if label == "CommonDefect":
        material = devsim.get_material(device=device, region=region)
        table = _COMMON_DEFECT_TABLES.get(material)
        if table is None:
            raise ValueError(
                f"CommonDefect defect table is not defined for material {material!r} "
                f"in region {region!r}"
            )
        return table(device, region)
    if isinstance(label, str) and label in _BUILTIN_DEFECT_TABLES:
        required, table = _BUILTIN_DEFECT_TABLES[label]
        material = devsim.get_material(device=device, region=region)
        if material != required:
            raise ValueError(
                f"irradiation_model {label!r} in region {region!r} with material {material!r} "
                f"requires {required!r}. Use a custom model name and pass custom_defect "
                "for a material-specific table."
            )
        return table(device, region)
    if custom_defect:
        return custom_defect
    raise ValueError(
        f"unknown irradiation_model {label!r}: expected 'Schwandt', 'Perugia', "
        "'CommonDefect', or a non-empty custom_defect list"
    )


def set_fluence(device, region, defects, flux, *, scale=1.0):
    """Set the trap concentration N_t_irr_<name> [cm^-3] of every defect to
    `scale` times (N_t0 [cm^-3] + g_int [cm^-1] * flux [cm^-2])."""
    for defect in defects:
        density = defect.get("N_t0", 0.0) + defect["g_int"] * flux
        devsim.set_parameter(device=device, region=region, name="N_t_irr_" + defect["name"], value=scale * density)


def set_defect_parameters(device, region, defects, flux):
    """Set the parameters the defect terms read: the capture cross sections
    sigma_n_irr_<name>, sigma_p_irr_<name> [cm^2], the trap concentration
    N_t_irr_<name> [cm^-3] at the fluence `flux` [cm^-2], the level E_t_<name>
    [J] (as a node model anchored to E_g for band-edge defects or a region
    parameter for midgap-referenced E_t_ev defects)."""
    for defect in defects:
        name = defect["name"]
        devsim.set_parameter(device=device, region=region, name="sigma_n_irr_"+name, value=defect["sigma_n_irr"])
        devsim.set_parameter(device=device, region=region, name="sigma_p_irr_"+name, value=defect["sigma_p_irr"])
        if "band_edge" in defect:
            band_edge = defect["band_edge"]
            depth_j = defect["depth_ev"] * ELEMENTARY_CHARGE_C
            if band_edge == "Ec":
                expr = f"E_g/2 - {depth_j:.17g}"
            elif band_edge == "Ev":
                expr = f"-E_g/2 + {depth_j:.17g}"
            else:
                raise ValueError(f"defect {name!r} has invalid band_edge {band_edge!r}; expected 'Ec' or 'Ev'")
            CreateNodeModel(device, region, f"E_t_{name}", expr)
        else:
            devsim.set_parameter(device=device, region=region, name="E_t_"+name, value=defect["E_t_ev"] * ELEMENTARY_CHARGE_C)
    set_fluence(device, region, defects, flux)


def CreateIrradiation(device, region, label="Schwandt", flux=1e15, custom_defect=None):

    # if not InEdgeModelList(device, region, "ElectricField"):
    #     CreateEdgeModel(device, region, "ElectricField", "(Potential@n0-Potential@n1)*EdgeInverseLength")
    #     CreateEdgeModelDerivatives(device, region, "ElectricField", "(Potential@n0-Potential@n1)*EdgeInverseLength", "Potential")

    # TODO: change labels into formal names
    defects = irradiation_defects(device, region, label, custom_defect)

    set_defect_parameters(device, region, defects, flux)

    v_n = v_p = "vel_mean"
    if label == "Schwandt":
        temperature = devsim.get_parameter(device=device, region=region, name="T")
        v_n, v_p = "HptmThermalVelocity_n", "HptmThermalVelocity_p"
        for name, velocity in zip((v_n, v_p), hptm_thermal_velocities(temperature)):
            devsim.set_parameter(device=device, region=region, name=name, value=velocity)
        k_t = devsim.get_parameter(device=device, region=region, name="k_T")
        create_hurkx_field(device, region, k_t)

    TrappedElectrons="0"
    TrappedHoles="0"
    TrappingRate_n="0"
    TrappingRate_p="0"
    U_r = "0"

    for defect in defects:
        name = defect["name"]
        r_n = f"({v_n} * sigma_n_irr_{name})"
        r_p = f"({v_p} * sigma_p_irr_{name})"
        if "band_edge" in defect:
            depth_j = defect["depth_ev"] * ELEMENTARY_CHARGE_C
            if defect["band_edge"] == "Ec":
                n_1 = f"(N_c * exp(-({depth_j:.17g})/k_T))"
                p_1 = f"(N_v * exp(-(E_g - ({depth_j:.17g}))/k_T))"
            else:
                n_1 = f"(N_c * exp(-(E_g - ({depth_j:.17g}))/k_T))"
                p_1 = f"(N_v * exp(-({depth_j:.17g})/k_T))"
        else:
            n_1 = "(N_c * exp(-(E_g/2 - E_t_{name})/k_T))".format(name=name)
            p_1 = "(N_v * exp(-(E_t_{name} - (-E_g/2))/k_T))".format(name=name)
        if label == "Schwandt" and name == "Ip":
            gamma_n = create_hurkx_gamma(device, region, "HurkxGamma_n", "Electrons", "E_t_Ip", dos="N_c")
            gamma_p = create_hurkx_gamma(device, region, "HurkxGamma_p", "Holes", "-E_t_Ip", dos="N_v")
            for coefficient, base, gamma, carrier in (
                ("HptmCapture_n_Ip", r_n, gamma_n, "Electrons"),
                ("HptmCapture_p_Ip", r_p, gamma_p, "Holes"),
            ):
                capture = f"{base} * (1 + {gamma})"
                CreateNodeModel(device, region, coefficient, capture)
                CreateNodeModelDerivative(device, region, coefficient, capture, carrier, HURKX_FIELD_SQUARED)
            r_n, r_p = "HptmCapture_n_Ip", "HptmCapture_p_Ip"
        n_t_irr_n = "+(N_t_irr_{name}*(Electrons*{r_n}+{p_1}*{r_p})/({r_n}*(Electrons+{n_1})+{r_p}*(Holes+{p_1})))".format(name=name,r_n=r_n,n_1=n_1,r_p=r_p,p_1=p_1)
        n_t_irr_p = "+(N_t_irr_{name}*(Holes*{r_p}+{n_1}*{r_n})/({r_n}*(Electrons+{n_1})+{r_p}*(Holes+{p_1})))".format(name=name,r_n=r_n,n_1=n_1,r_p=r_p,p_1=p_1)
        # An electron is captured by a defect that holds none, a hole by one that holds an electron.
        trap_n = f"+{r_n}*{n_t_irr_p[1:]}"
        trap_p = f"+{r_p}*{n_t_irr_n[1:]}"
        U_r_i="+(N_t_irr_{name}*{r_n}*{r_p}*(Electrons*Holes-n_i^2)/({r_n}*(Electrons+{n_1})+{r_p}*(Holes+{p_1})))".format(name=name,r_n=r_n,n_1=n_1,r_p=r_p,p_1=p_1)
        # The charge a defect carries: an acceptor is negative while it holds
        # an electron, a donor positive while it holds none.
        if defect.get("type") == "acceptor":
            TrappedElectrons=TrappedElectrons+n_t_irr_n
        elif defect.get("type") == "donor":
            TrappedHoles=TrappedHoles+n_t_irr_p
        else:
            raise ValueError('the defect {} must have "type": "donor" or "acceptor", it has {}'.format(name, defect.get("type")))
        TrappingRate_n=TrappingRate_n+trap_n
        TrappingRate_p=TrappingRate_p+trap_p
        U_r = U_r+U_r_i
    

    CreateNodeModel(device, region, "TrappedElectrons", TrappedElectrons)
    CreateNodeModel(device, region, "TrappedHoles", TrappedHoles)
    field_variables = (HURKX_FIELD_SQUARED,) if label == "Schwandt" else ()
    for i in (*CARRIERS, "Potential", *field_variables):
        CreateNodeModelDerivative(device, region, "TrappedElectrons", TrappedElectrons, i)
        CreateNodeModelDerivative(device, region, "TrappedHoles", TrappedHoles, i)
    
    CreateNodeModel(device, region, "U_r", U_r)
    for i in (*CARRIERS, *field_variables):
        CreateNodeModelDerivative(device, region, "U_r", U_r, i)

    CreateNodeModel(device, region, "TrappingRate_n", TrappingRate_n)
    CreateNodeModel(device, region, "TrappingRate_p", TrappingRate_p)


def CreateIrradiationModel_Perugia(device, region):
    """Perugia p-type FZ silicon three-trap bulk damage model.

    Source: F. Moscatelli et al., IEEE Trans. Nucl. Sci. 63(5), 2716-2723
    (2016), Table III (p. 2721), doi:10.1109/TNS.2016.2599560.
    Valid up to fluence <= 7e15 n/cm^2 (Tables IV and V for higher fluences
    modify the Ec - 0.46 eV cross sections and are not implemented here).
    """
    return [
        {"name": "DA1", "type": "acceptor", "band_edge": "Ec", "depth_ev": 0.42, "g_int": 1.613, "sigma_n_irr": 1e-15, "sigma_p_irr": 1e-14},
        {"name": "DA2", "type": "acceptor", "band_edge": "Ec", "depth_ev": 0.46, "g_int": 0.9, "sigma_n_irr": 7e-15, "sigma_p_irr": 7e-14},
        {"name": "DD", "type": "donor", "band_edge": "Ev", "depth_ev": 0.36, "g_int": 0.9, "sigma_n_irr": 3.23e-13, "sigma_p_irr": 3.23e-14},
    ]


def CreateIrradiationModel_Schwandt(device, region):
    """Hamburg Penta Trap Model (HPTM) for proton-irradiated silicon.

    Source: J. Schwandt et al., 2018 IEEE NSS/MIC,
    doi:10.1109/NSSMIC.2018.8824412, arXiv:1904.10234.
    """
    return [
        {"name": "E30K", "type": "donor", "band_edge": "Ec", "depth_ev": 0.100, "g_int": 0.0497, "sigma_n_irr": 2.300e-14, "sigma_p_irr": 2.920e-16},
        {"name": "V3", "type": "acceptor", "band_edge": "Ec", "depth_ev": 0.458, "g_int": 0.6447, "sigma_n_irr": 2.551e-14, "sigma_p_irr": 1.511e-13},
        {"name": "Ip", "type": "acceptor", "band_edge": "Ec", "depth_ev": 0.545, "g_int": 0.4335, "sigma_n_irr": 4.478e-15, "sigma_p_irr": 6.709e-15},
        {"name": "H220", "type": "donor", "band_edge": "Ev", "depth_ev": 0.480, "g_int": 0.5978, "sigma_n_irr": 4.166e-15, "sigma_p_irr": 1.965e-16},
        {"name": "CiOi", "type": "donor", "band_edge": "Ev", "depth_ev": 0.360, "g_int": 0.3780, "sigma_n_irr": 3.230e-17, "sigma_p_irr": 2.036e-14},
    ]

def CreateIntrinsicModel_SiCCommonDefect(device, region):
    """
    SiC Intrinsic Defect model
    """
    
    defects = []
    defects.append({"name" : "Z12", "type" : "acceptor",  "E_t_ev" : 1.63-0.67, "g_int" : 1, "sigma_n_irr" : 3e-16, "sigma_p_irr" : 2e-12,})
    defects.append({"name" : "EH67", "type" : "donor", "E_t_ev" : 1.63-1.65, "g_int" : 1, "sigma_n_irr" : 2e-17, "sigma_p_irr" : 3e-17,})

    return defects


_BUILTIN_DEFECT_TABLES = {
    "Perugia": ("Silicon", CreateIrradiationModel_Perugia),
    "Schwandt": ("Silicon", CreateIrradiationModel_Schwandt),
}

_COMMON_DEFECT_TABLES = {
    "SiliconCarbide": CreateIntrinsicModel_SiCCommonDefect,
    "Silicon": None,
    "Diamond": None,
    "GaN": None,
    "AlGaN": None,
}

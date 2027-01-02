#!/usr/bin/env python3
# -*- encoding: utf-8 -*-

'''
Description:  physics_drift_diffusion.py
@Date       : 2023/12/05 13:10:36
@Author     : Chenxi Fu
@Original   : DEVSIM LLC
@version    : 1.0
'''

from devsim import (
    contact_equation,
    edge_from_node_model,
    equation,
    get_contact_current,
    get_material,
    get_parameter,
    interface_equation,
)

from raser.core.model.material import Material
from raser.core.model.recombination import SRH

from .model_create import (
    CreateContactNodeModel,
    CreateContactNodeModelDerivative,
    CreateContinuousInterfaceModel,
    CreateEdgeModel,
    CreateEdgeModelDerivatives,
    CreateNodeModel,
    CreateNodeModelDerivative,
    CreateSolution,
    EnsureEdgeFromNodeModelExists,
    InEdgeModelList,
    InNodeModelList,
)
from .physics_avalanche import CreateImpactGeneration
from .physics_irradiation import (
    RASER_MATERIAL,
    CreateIrradiation,
    register_hurkx_assembly,
)

contactcharge_edge="contactcharge_edge"
ece_name="ElectronContinuityEquation"
hce_name="HoleContinuityEquation"

celec_model = "(1e-10 + 0.5*abs(NetDoping+(NetDoping^2 + 4 * n_i^2)^(0.5)))"
chole_model = "(1e-10 + 0.5*abs(-NetDoping+(NetDoping^2 + 4 * n_i^2)^(0.5)))"

OHMIC_BUILTIN_POTENTIAL = (
    f"ifelse(NetDoping > 0, Volt_thermal*log({celec_model}/n_i), -Volt_thermal*log({chole_model}/n_i))"
)

def GetContactBiasName(contact):
    return "{0}_bias".format(contact)

def GetContactNodeModelName(contact):
    return "{0}nodemodel".format(contact)

def _fixed_charge_doping(device, region):
    if InNodeModelList(device, region, "IntegratedDoping"):
        return "IntegratedDoping"
    return "NetDoping"


def CreateSiliconPotentialOnly(device, region, *, front_sheet=False):
    """
    Creates the physical models for a Silicon region
    """
    if not InNodeModelList(device, region, "Potential"):
        print("Creating Node Solution Potential")
        CreateSolution(device, region, "Potential")
    elec_i = "n_i*exp(Potential/Volt_thermal)"
    hole_i = "n_i^2/IntrinsicElectrons"
    charge_i = f"kahan3(IntrinsicHoles, -IntrinsicElectrons, {_fixed_charge_doping(device, region)})"
    pcharge_i = "-ElectronCharge * IntrinsicCharge"
    if front_sheet:
        pcharge_i += " - ElectronCharge * FrontSheetDensity"

    # require NetDoping
    for i in (
        ("IntrinsicElectrons", elec_i),
        ("IntrinsicHoles", hole_i),
        ("IntrinsicCharge", charge_i),
        ("PotentialIntrinsicCharge", pcharge_i),
    ):
        n = i[0]
        e = i[1]
        CreateNodeModel(device, region, n, e)
        CreateNodeModelDerivative(device, region, n, e, "Potential")

    ### TODO: Edge Average Model
    for i in (
        ("ElectricField",     "(Potential@n0-Potential@n1)*EdgeInverseLength"),
        ("PotentialEdgeFlux", "Permittivity * ElectricField"),
    ):
        n = i[0]
        e = i[1]
        CreateEdgeModel(device, region, n, e)
        CreateEdgeModelDerivatives(device, region, n, e, "Potential")

    equation(device=device, region=region, name="PotentialEquation", variable_name="Potential",
             node_model="PotentialIntrinsicCharge", edge_model="PotentialEdgeFlux", variable_update="log_damp",)



def CreateSiliconPotentialOnlyContact(device, region, contact, contact_type, is_circuit=False, *, circuit_node=None):
    """
    Creates the potential equation at the contact
    if is_circuit is true, than use node given by GetContactBiasName
    """
    # Means of determining contact charge
    # Same for all contacts
    #### TODO: This is the same as D-Field
    if not InEdgeModelList(device, region, "contactcharge_edge"):
        CreateEdgeModel(device, region, "contactcharge_edge", "Permittivity*ElectricField")
        CreateEdgeModelDerivatives(device, region, "contactcharge_edge", "Permittivity*ElectricField", "Potential",)

    bias_name = circuit_node or GetContactBiasName(contact)
    if contact_type["type"] == "Schottky":
        workfun = contact_type["workfun"]
        affinity = contact_type["affinity"]
        # gamma=1: Schottky, gamma=0: Bardeen, else: Sze
        if "gamma" in contact_type:
            gamma = contact_type["gamma"]
        else:
            if "delta" in contact_type and "D_s" in contact_type:
                gamma = "Permittivity / (Permittivity + ElectronCharge*ElectronCharge*{0}*{1})".format(contact_type["delta"], contact_type["D_s"])
            else:
                gamma = 1
        phi_0 = "E_g/(3*ElectronCharge)"
        contact_model = "Potential - {0} + {3}*({1} - {2}) - {3}*E_g/ElectronCharge + ({3}-1)*{4} + Volt_thermal*log(N_v/n_i)".format(bias_name, workfun, affinity, gamma, phi_0)
        # The units of affinity and workfun are eV, assume q=1e to get the V
    elif get_material(device=device, region=region) == "Diamond":
        # peiyao: the potential of an ohmic contact on diamond is its bias
        contact_model = "Potential - {0}".format(bias_name)
    else:
        contact_model = f"Potential - {bias_name} - ({OHMIC_BUILTIN_POTENTIAL})"

    contact_model_name = GetContactNodeModelName(contact)
    CreateContactNodeModel(device, contact, contact_model_name, contact_model)
    # Simplify it too complicated
    CreateContactNodeModel(device, contact, "{0}:{1}".format(contact_model_name,"Potential"), "1")
    if is_circuit:
       # add_circuit_node(name=str(GetContactBiasName(contact)),value=0)
        CreateContactNodeModel(device, contact, "{0}:{1}".format(contact_model_name,bias_name), "-1",)

    if is_circuit:
        contact_equation(device=device, contact=contact, name="PotentialEquation",
                         node_model=contact_model_name, edge_model="",
                         node_charge_model="", edge_charge_model="contactcharge_edge",
                         node_current_model="", edge_current_model="", circuit_node=bias_name,)
    else:
        contact_equation(device=device, contact=contact, name="PotentialEquation",
                         node_model=contact_model_name, edge_model="",
                         node_charge_model="", edge_charge_model="contactcharge_edge",
                         node_current_model="", edge_current_model="",)


def CreateBernoulli(device, region):
    """Creates the Bernoulli function(s) for Scharfetter-Gummel.

    When BandgapNarrowing [J] is present as a node model, symmetric band-edge
    shifts (Delta E_c = -Delta E_g / 2, Delta E_v = +Delta E_g / 2) enter the
    electron and hole driving terms with opposite signs so that J_n = J_p = 0
    holds identically at zero-bias thermal equilibrium.
    """
    EnsureEdgeFromNodeModelExists(device, region, "Potential")
    if InNodeModelList(device, region, "BandgapNarrowing"):
        EnsureEdgeFromNodeModelExists(device, region, "BandgapNarrowing")
        bgn_term = "0.5*(BandgapNarrowing@n0 - BandgapNarrowing@n1)/k_T"
        for suffix, sign in (("n", "+"), ("p", "-")):
            vdiff = f"vdiff_{suffix}"
            bern = f"Bern01_{suffix}"
            CreateEdgeModel(
                device,
                region,
                vdiff,
                f"(Potential@n0 - Potential@n1)/Volt_thermal {sign} {bgn_term}",
            )
            CreateEdgeModel(device, region, f"{vdiff}:Potential@n0", "Volt_thermal^(-1)")
            CreateEdgeModel(device, region, f"{vdiff}:Potential@n1", f"-{vdiff}:Potential@n0")
            CreateEdgeModel(device, region, bern, f"B({vdiff})")
            CreateEdgeModel(device, region, f"{bern}:Potential@n0", f"dBdx({vdiff}) * {vdiff}:Potential@n0")
            CreateEdgeModel(device, region, f"{bern}:Potential@n1", f"-{bern}:Potential@n0")
        return
    vdiffstr = "(Potential@n0 - Potential@n1)/Volt_thermal"
    CreateEdgeModel(device, region, "vdiff", vdiffstr)
    CreateEdgeModel(device, region, "vdiff:Potential@n0", "Volt_thermal^(-1)")
    CreateEdgeModel(device, region, "vdiff:Potential@n1", "-vdiff:Potential@n0")
    CreateEdgeModel(device, region, "Bern01", "B(vdiff)")
    CreateEdgeModel(device, region, "Bern01:Potential@n0", "dBdx(vdiff) * vdiff:Potential@n0")
    CreateEdgeModel(device, region, "Bern01:Potential@n1", "-Bern01:Potential@n0")


def CreateElectronCurrent(device, region, mu_n):
    """
    Electron current
    """
    EnsureEdgeFromNodeModelExists(device, region, "Potential")
    EnsureEdgeFromNodeModelExists(device, region, "Electrons")
    EnsureEdgeFromNodeModelExists(device, region, "Holes")
    has_bgn = InNodeModelList(device, region, "BandgapNarrowing")
    bern, vdiff = ("Bern01_n", "vdiff_n") if has_bgn else ("Bern01", "vdiff")
    if not InEdgeModelList(device, region, bern):
        CreateBernoulli(device, region)
    Jn = (
        f"ElectronCharge*{mu_n}*EdgeInverseLength*Volt_thermal*"
        f"kahan3(Electrons@n1*{bern}, Electrons@n1*{vdiff}, -Electrons@n0*{bern})"
    )

    CreateEdgeModel(device, region, "ElectronCurrent", Jn)
    for i in ("Electrons", "Potential", "Holes"):
        CreateEdgeModelDerivatives(device, region, "ElectronCurrent", Jn, i)


def CreateHoleCurrent(device, region, mu_p):
    """
    Hole current
    """
    EnsureEdgeFromNodeModelExists(device, region, "Potential")
    EnsureEdgeFromNodeModelExists(device, region, "Holes")
    has_bgn = InNodeModelList(device, region, "BandgapNarrowing")
    bern, vdiff = ("Bern01_p", "vdiff_p") if has_bgn else ("Bern01", "vdiff")
    if not InEdgeModelList(device, region, bern):
        CreateBernoulli(device, region)
    Jp = (
        f"-ElectronCharge*{mu_p}*EdgeInverseLength*Volt_thermal*"
        f"kahan3(Holes@n1*{bern}, -Holes@n0*{bern}, -Holes@n0*{vdiff})"
    )
    CreateEdgeModel(device, region, "HoleCurrent", Jp)
    for i in ("Holes", "Potential", "Electrons"):
        CreateEdgeModelDerivatives(device, region, "HoleCurrent", Jp, i)


def PrintCurrents(device, contact):
    """
    print out contact currents
    """
    # TODO add charge
    electron_current= get_contact_current(device=device, contact=contact, equation=ece_name)
    hole_current    = get_contact_current(device=device, contact=contact, equation=hce_name)
    total_current   = electron_current + hole_current                                        
    voltage         = get_parameter(device=device, name=GetContactBiasName(contact))
    print("{0}\t{1}\t{2}\t{3}\t{4}".format(contact, voltage, electron_current, hole_current, total_current))


def CreateSRH(device, region, irradiation_model, *, cut_recombination=False):
    USRH = SRH.devsim(n="Electrons", p="Holes", n_i="n_i", n1="n1", p1="p1", tau_n="taun", tau_p="taup")
    if cut_recombination:
        USRH = f"({USRH}) + CutSurfaceRate*(Electrons*Holes-n_i^2)/(Electrons+Holes+2*n_i)"
    Gn = "-ElectronCharge * (USRH+U_const)"
    Gp = "+ElectronCharge * (USRH+U_const)"

    if irradiation_model is not None:
        Gn = Gn + "-ElectronCharge * U_r"
        Gp = Gp + "+ElectronCharge * U_r"

    CreateNodeModel(device, region, "USRH", USRH)
    CreateNodeModel(device, region, "ElectronGeneration", Gn)
    CreateNodeModel(device, region, "HoleGeneration", Gp)
    for i in ("Electrons", "Holes"):
        CreateNodeModelDerivative(device, region, "USRH", USRH, i)
        CreateNodeModelDerivative(device, region, "ElectronGeneration", Gn, i)
        CreateNodeModelDerivative(device, region, "HoleGeneration", Gp, i)
    edge_from_node_model(device=device,region=region,node_model="USRH")
    edge_from_node_model(device=device,region=region,node_model="ElectronGeneration")
    edge_from_node_model(device=device,region=region,node_model="HoleGeneration")
    edge_from_node_model(device=device,region=region,node_model="U_const")
    #CreateEdgeModelDerivatives(device,region,)
    

def CreateECE(device, region, mu_n, impact_ionization):
    CreateElectronCurrent(device, region, mu_n)

    NCharge = "-ElectronCharge * Electrons"
    CreateNodeModel(device, region, "NCharge", NCharge)
    CreateNodeModelDerivative(device, region, "NCharge", NCharge, "Electrons")
    if impact_ionization is not None:
        volume_models = CreateImpactGeneration(device, region, impact_ionization)
        equation(device=device, region=region, name="ElectronContinuityEquation", variable_name="Electrons",
                time_node_model = "NCharge",
                edge_model="ElectronCurrent", variable_update="positive", node_model="ElectronGeneration",
                **dict.fromkeys(volume_models, "ImpactGen_n"),)
    else:
        equation(device=device, region=region, name="ElectronContinuityEquation", variable_name="Electrons",
                time_node_model = "NCharge",
                edge_model="ElectronCurrent", variable_update="positive", node_model="ElectronGeneration",)
    

def CreateHCE(device, region, mu_p, impact_ionization):
    CreateHoleCurrent(device, region, mu_p)
    PCharge = "ElectronCharge * Holes"
    CreateNodeModel(device, region, "PCharge", PCharge)
    CreateNodeModelDerivative(device, region, "PCharge", PCharge, "Holes")
    if impact_ionization is not None:
        volume_models = CreateImpactGeneration(device, region, impact_ionization)
        equation(device=device, region=region, name="HoleContinuityEquation", variable_name="Holes",
                time_node_model = "PCharge",
                edge_model="HoleCurrent", variable_update="positive", node_model="HoleGeneration",
                **dict.fromkeys(volume_models, "ImpactGen_p"),)
    else:
        equation(device=device, region=region, name="HoleContinuityEquation", variable_name="Holes",
                time_node_model = "PCharge",
                edge_model="HoleCurrent", variable_update="positive", node_model="HoleGeneration",)
    

def CreatePE(device, region, irradiation_model, *, front_sheet=False):
    doping = _fixed_charge_doping(device, region)
    pne = f"-ElectronCharge*kahan3(Holes, -Electrons, {doping})"
    if irradiation_model is not None:
        pne = f"-ElectronCharge*kahan3(Holes, -Electrons, kahan3({doping}, TrappedHoles, -TrappedElectrons))"

    if front_sheet:
        pne += " - ElectronCharge * FrontSheetDensity"
    CreateNodeModel(device, region, "PotentialNodeCharge", pne)
    CreateNodeModelDerivative(device, region, "PotentialNodeCharge", pne, "Electrons")
    CreateNodeModelDerivative(device, region, "PotentialNodeCharge", pne, "Holes")

    equation(device=device, region=region, name="PotentialEquation", variable_name="Potential",
             node_model="PotentialNodeCharge", edge_model="PotentialEdgeFlux",
             time_node_model="", variable_update="log_damp",)


def CreateSiliconDriftDiffusion(device, region, mobility_model=None, irradiation_model=None, irradiation_flux=1e15, impact_model=None, *, custom_defect=None, front_sheet=False, cut_recombination=False):
    material = Material(
        RASER_MATERIAL[get_material(device=device, region=region)],
        mobility_model=mobility_model,
        avalanche_model=impact_model,
    )
    if irradiation_model is not None:
        CreateIrradiation(device, region, label=irradiation_model, flux=irradiation_flux, custom_defect=custom_defect)
    else:
        CreateNodeModel(device, region, "TrappingRate_n", "0")
        CreateNodeModel(device, region, "TrappingRate_p", "0")
        # For carrier lifetime

    # HPTM contributes its trap charge and recombination through the bulk
    # callback, which can include the off-node derivatives of the projected field.
    node_irradiation = None if irradiation_model == "Schwandt" else irradiation_model
    CreatePE(device, region, node_irradiation, front_sheet=front_sheet)
    CreateMobility(device, region, material.mobility)
    CreateBernoulli(device, region)
    CreateSRH(device, region, node_irradiation, cut_recombination=cut_recombination)
    CreateECE(device, region, "ElectronMobility", material.impact_ionization if impact_model is not None else None)
    CreateHCE(device, region, "HoleMobility", material.impact_ionization if impact_model is not None else None)
    if irradiation_model == "Schwandt":
        register_hurkx_assembly(device, region)


def CreateSiliconDriftDiffusionAtContact(device, region, contact, contact_type, is_circuit=False, *, circuit_node=None):
    """
    Restrict electrons and holes to their equilibrium values
    Integrates current into circuit
    """
    if contact_type["type"] == "Schottky":
        workfun = contact_type["workfun"]
        affinity = contact_type["affinity"]
        # gamma=1: Schottky, gamma=0: Bardeen, else: Sze
        if "gamma" in contact_type:
            gamma = contact_type["gamma"]
        else:
            if "delta" in contact_type and "D_s" in contact_type:
                gamma = "Permittivity / (Permittivity + ElectronCharge*ElectronCharge*{0}*{1})".format(contact_type["delta"], contact_type["D_s"])
            else:
                gamma = 1
        phi_0 = "E_g/(3*ElectronCharge)"
        Phi_Bn = "{2}*({0}-{1})+(1-{2})*(E_g/ElectronCharge-{3})".format(workfun, affinity, gamma, phi_0)
        Equi_Electrons = "N_c * exp(-({0}) / Volt_thermal)".format(Phi_Bn)
        Equi_Holes = "N_v * exp((-E_g/ElectronCharge + {0}) / Volt_thermal)".format(Phi_Bn)
        # The units of affinity and workfun are eV, assume q=1e to get the V
        contact_electrons_model = "Electrons - {0}".format(Equi_Electrons)
        contact_holes_model = "Holes - {0}".format(Equi_Holes)
    elif get_material(device=device, region=region) == "Diamond":
        # peiyao: an undoped diamond node at an ohmic contact holds CarrierFloor electrons and holes
        contact_electrons_model = "Electrons - ifelse(abs(NetDoping) < 1, CarrierFloor, ifelse(NetDoping > 0, {0}, n_i^2/{1}))".format(celec_model, chole_model)
        contact_holes_model = "Holes - ifelse(abs(NetDoping) < 1, CarrierFloor, ifelse(NetDoping < 0, {1}, n_i^2/{0}))".format(celec_model, chole_model)
    else:
        contact_electrons_model = ( "Electrons - ifelse(NetDoping > 0, {0}, n_i^2/{1})".format(celec_model, chole_model
            ))
        contact_holes_model = "Holes - ifelse(NetDoping < 0, +{1}, +n_i^2/{0})".format(celec_model, chole_model)

    contact_electrons_name = "{0}nodeelectrons".format(contact)
    contact_holes_name = "{0}nodeholes".format(contact)

    CreateContactNodeModel(device, contact, contact_electrons_name, contact_electrons_model)
    #TODO: The simplification of the ifelse statement is time consuming
    # CreateContactNodeModelDerivative(device, contact, contact_electrons_name, contact_electrons_model, "Electrons")
    CreateContactNodeModel(device, contact, "{0}:{1}".format(contact_electrons_name, "Electrons"), "1")

    CreateContactNodeModel(device, contact, contact_holes_name, contact_holes_model)
    CreateContactNodeModel(device, contact, "{0}:{1}".format(contact_holes_name, "Holes"), "1")

    #TODO: keyword args
    if is_circuit:
        bias_name = circuit_node or GetContactBiasName(contact)
        contact_equation(device=device, contact=contact, name="ElectronContinuityEquation",
                         node_model=contact_electrons_name,
                         edge_current_model="ElectronCurrent", circuit_node=bias_name,)

        contact_equation(device=device, contact=contact, name="HoleContinuityEquation",
                         node_model=contact_holes_name,
                         edge_current_model="HoleCurrent", circuit_node=bias_name,)

    else:
        contact_equation(device=device, contact=contact, name="ElectronContinuityEquation",
                         node_model=contact_electrons_name,
                         edge_current_model="ElectronCurrent",)

        contact_equation(device=device, contact=contact, name="HoleContinuityEquation",
                         node_model=contact_holes_name,
                         edge_current_model="HoleCurrent",)


def CreateOxidePotentialOnly(device, region, update_type="default"):
    """
    Create electric field model in oxide
    Creates Potential solution variable if not available
    """
    if not InNodeModelList(device, region, "Potential"):
        print("Creating Node Solution Potential")
        CreateSolution(device, region, "Potential")

    # this needs to remove derivatives w.r.t. independents
    CreateEdgeModel(device, region, "ElectricField", "(Potential@n0 - Potential@n1)*EdgeInverseLength",)
    CreateEdgeModelDerivatives(device, region, "ElectricField", "(Potential@n0 - Potential@n1)*EdgeInverseLength", "Potential",)
    CreateEdgeModel(device, region, "PotentialEdgeFlux", "Permittivity * ElectricField")
    CreateEdgeModelDerivatives(device, region, "PotentialEdgeFlux", "Permittivity * ElectricField", "Potential")
    equation(device=device, region=region, name="PotentialEquation", variable_name="Potential",
             edge_model="PotentialEdgeFlux", variable_update=update_type,)


#in the future, worry about workfunction
def CreateWeightingContact(device, contact):
    """The contact holds the potential at its bias, without the built-in
    potential of the doping under it: what a weighting potential asks for."""
    contact_bias_name  = GetContactBiasName(contact)
    contact_model_name = GetContactNodeModelName(contact)
    eq = "Potential - {0}".format(contact_bias_name)
    CreateContactNodeModel(device, contact, contact_model_name, eq)
    CreateContactNodeModelDerivative(device, contact, contact_model_name, eq, "Potential")


def CreateOxideContact(device, region, contact):
    CreateWeightingContact(device, contact)
    contact_model_name = GetContactNodeModelName(contact)

    #TODO: make everyone use dfield
    if not InEdgeModelList(device, region, contactcharge_edge):
        CreateEdgeModel(device, region, contactcharge_edge, "Permittivity * ElectricField")
        CreateEdgeModelDerivatives(device, region, contactcharge_edge, "Permittivity * ElectricField", "Potential",)

    contact_equation(device=device, contact=contact, name="PotentialEquation",
                     node_model=contact_model_name, edge_charge_model= contactcharge_edge,)


def CreateSiliconOxideInterface(device, interface):
    """
    continuous potential at interface
    """
    model_name = CreateContinuousInterfaceModel(device, interface, "Potential")
    interface_equation(device=device, interface=interface, name="PotentialEquation", interface_model=model_name, type="continuous",)

#
##TODO: similar model for silicon/silicon interface
## should use quasi-fermi potential
def CreateSiliconSiliconInterface(device, interface):
    """
    Enforces potential, electron, and hole continuity across the interface
    """
    CreateSiliconOxideInterface(device, interface)
    ename = CreateContinuousInterfaceModel(device, interface, "Electrons")
    interface_equation(device=device, interface=interface, name="ElectronContinuityEquation", interface_model=ename, type="continuous",)
    hname = CreateContinuousInterfaceModel(device, interface, "Holes")
    interface_equation(device=device, interface=interface, name="HoleContinuityEquation", interface_model=hname, type="continuous",)

# The field the mobility takes on an edge, and the step of the forward
# difference that gives its slope in that field for the Jacobian [V/cm].
MOBILITY_FIELD = "abs(ElectricField)"
MOBILITY_FIELD_STEP = "(1e-5*abs(ElectricField)+0.01)"


def CreateMobility(device, region, mobility):
    """The mobilities of `mobility` of a Material: on the edges at the field
    there, the mean of the mobilities at the net doping of the two ends; at
    the nodes at zero field. The derivative of an edge mobility in the
    potential at an end is its slope in the field, a forward difference,
    times the derivative of the field."""
    ahead = "({0}+{1})".format(MOBILITY_FIELD, MOBILITY_FIELD_STEP)
    for name, carrier in (("Electron", "electron"), ("Hole", "hole")):
        formula = mobility[carrier]

        def at(field, end):
            return "({0})".format(formula.devsim(T="T", N="NetDoping@" + end, E=field))

        edge = "0.5*({0}+{1})".format(at(MOBILITY_FIELD, "n0"), at(MOBILITY_FIELD, "n1"))
        slope = "0.5*({0}+{1}-{2}-{3})/{4}".format(
            at(ahead, "n0"), at(ahead, "n1"), at(MOBILITY_FIELD, "n0"), at(MOBILITY_FIELD, "n1"), MOBILITY_FIELD_STEP)
        CreateEdgeModel(device, region, name + "Mobility", edge)
        CreateEdgeModel(device, region, name + "MobilityFieldSlope", slope)
        for end in ("n0", "n1"):
            CreateEdgeModel(device, region, "{0}Mobility:Potential@{1}".format(name, end),
                            "{0}MobilityFieldSlope*diff({1}, Potential@{2})".format(name, MOBILITY_FIELD, end))
        CreateNodeModel(device, region, name + "LowFieldMobility", formula.devsim(T="T", N="NetDoping", E="0"))

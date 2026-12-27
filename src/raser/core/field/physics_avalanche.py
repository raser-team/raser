#!/usr/bin/env python3
# -*- encoding: utf-8 -*-

'''
Description:  physics_avalanche.py
@Date       : 2022/10/25 16:40:46
@Author     : Tao Yang, Zaiyi Li
@version    : 2.0
'''

from devsim import element_from_edge_model, element_model, get_dimension, get_parameter

from .model_create import CreateEdgeModel, CreateEdgeModelDerivatives

# The field on an edge as the models of core/model take it: in the
# thresholds as it is, elsewhere kept 1 V/cm above zero so that b/E stays
# finite.
EDGE_FIELD = "abs(ElectricField)+1"
EDGE_FIELD_IN_THRESHOLDS = {"E": "abs(ElectricField)"}

def ImpactCoefficients(impact_ionization, field=EDGE_FIELD, in_thresholds=EDGE_FIELD_IN_THRESHOLDS):
    """The models of the impact ionization coefficients of electrons and holes, from `impact_ionization` of a Material."""
    return tuple(impact_ionization[carrier].devsim(in_thresholds, E=field, T="T") for carrier in ("electron", "hole"))


def _create_cell_impact_generation(device, region, impact_ionization, dimension):
    """alpha(|E|) J.E / |E| on the edges of every triangle or tetrahedron, |E| the potential gradient in it.

    An edge has one component of J and one of E. Their products, each over the
    edge's face times its length, add up to the integral of J.E. Only the
    positive ones are counted, so that a current opposite to the field generates
    nothing. In triangles without obtuse angles the sum is exact for a current
    along the field and between J.E and |J||E| at an angle; a tetrahedron alone
    can be off either way. As a sink of pairs, a carrier that flows against the
    field would give a solution, with reversed currents, above the breakdown
    voltage.
    """
    mesh = {"device": device, "region": region}

    def create(name, expression, *variables):
        element_model(**mesh, name=name, equation=expression)
        for variable in variables:
            for node in range(dimension + 1):
                element_model(**mesh, name=f"{name}:{variable}@en{node}",
                              equation=f"simplify(diff({expression}, {variable}@en{node}))")

    element_from_edge_model(**mesh, edge_model="ElectricField")
    element_from_edge_model(**mesh, edge_model="ElectricField", derivative="Potential")
    # 1 V/cm in quadrature keeps the slope finite at zero field
    squares = "+".join(f"ElectricField_{axis}^2" for axis in "xyz"[:dimension])
    create("CellField", f"pow({squares}+1, 0.5)", "Potential")
    # `equation` multiplies a cell model by the volumes of the edge's two nodes in the cell. CellVolumeFactor
    # makes these add up, over the cells of an edge, to its length times the face with which the currents are solved.
    couple, *volumes = (get_parameter(**mesh, name=name) for name in
                        ("edge_couple_model", "edge_node0_volume_model", "edge_node1_volume_model"))
    # 1e-40, less than any volume, is for the edges that have none
    CreateEdgeModel(device, region, "CellVolumeFactor", f"{couple}*EdgeLength/({'+'.join(volumes)}+1e-40)")
    coefficients = ImpactCoefficients(impact_ionization, "CellField+1", {"E": "CellField"})
    for carrier, suffix, coefficient in zip(("Electron", "Hole"), "np", coefficients):
        create(f"Ion_coeff_{suffix}", coefficient, "Potential")
        # The slope of the current in the density of the other carrier is zero and is left out:
        # DEVSIM 2.10 and 2.13 give a constant edge model the wrong length on tetrahedra.
        power = f"{carrier}Current*ElectricField*CellVolumeFactor"
        CreateEdgeModel(device, region, f"{carrier}Power", power)
        for variable in ("Potential", f"{carrier}s"):
            CreateEdgeModelDerivatives(device, region, f"{carrier}Power", power, variable)
    rate = "+".join(f"Ion_coeff_{s}*ifelse({c}Power > 0, {c}Power, 0)" for c, s in (("Electron", "n"), ("Hole", "p")))
    create("ImpactGen_n", f"({rate})/CellField", "Potential", "Electrons", "Holes")
    create("ImpactGen_p", "-ImpactGen_n", "Potential", "Electrons", "Holes")


def CreateImpactGeneration(device, region, impact_ionization):
    """Create ImpactGen_n and ImpactGen_p; returns the keywords under which `equation` takes them."""
    dimension = get_dimension(device=device)
    if dimension > 1:
        _create_cell_impact_generation(device, region, impact_ionization, dimension)
        return "volume_node0_model", "volume_node1_model"
    #create impact ionization model
    Ion_coeff_n, Ion_coeff_p = ImpactCoefficients(impact_ionization)

    CreateEdgeModel(device, region, "Ion_coeff_n", Ion_coeff_n)
    CreateEdgeModelDerivatives(device, region, "Ion_coeff_n", Ion_coeff_n, "Potential")
    #CreateEdgeModelDerivatives(device, region, "Ion_coeff_n", Ion_coeff_n, "Electrons")
    #CreateEdgeModelDerivatives(device, region, "Ion_coeff_n", Ion_coeff_n, "Holes")
    CreateEdgeModel(device, region, "Ion_coeff_p", Ion_coeff_p)
    CreateEdgeModelDerivatives(device, region, "Ion_coeff_p", Ion_coeff_p, "Potential")
    #CreateEdgeModelDerivatives(device, region, "Ion_coeff_p", Ion_coeff_p, "Electrons")
    #CreateEdgeModelDerivatives(device, region, "Ion_coeff_p", Ion_coeff_p, "Holes")
    #CreateEdgeModel(device, region, "Ion_coeff_rate", Ion_coeff_rate)
    #CreateEdgeModelDerivatives(device, region, "Ion_coeff_rate", Ion_coeff_rate, "Potential")

    Ion_coeff_rate = "(Ion_coeff_n*(abs(ElectronCurrent))+Ion_coeff_p*(abs(HoleCurrent)))/ElectronCharge"

    ImpactGen_n = "+ElectronCharge*(%s)"%(Ion_coeff_rate)
    ImpactGen_p = "-ElectronCharge*(%s)"%(Ion_coeff_rate)
    
    #for all material
    CreateEdgeModel(device, region, "ImpactGen_n", ImpactGen_n)
    CreateEdgeModelDerivatives(device, region, "ImpactGen_n", ImpactGen_n, "Potential")
    CreateEdgeModelDerivatives(device, region, "ImpactGen_n", ImpactGen_n, "Electrons")
    CreateEdgeModelDerivatives(device, region, "ImpactGen_n", ImpactGen_n, "Holes")
    
    CreateEdgeModel(device, region, "ImpactGen_p", ImpactGen_p)
    CreateEdgeModelDerivatives(device, region, "ImpactGen_p", ImpactGen_p, "Potential")
    CreateEdgeModelDerivatives(device, region, "ImpactGen_p", ImpactGen_p, "Electrons")
    CreateEdgeModelDerivatives(device, region, "ImpactGen_p", ImpactGen_p, "Holes")
    #devsim.edge_model(device=device,region=region,name="ImpactGen_p:Potential",equation="-ImpactGen_n:Potential")
    return ("edge_volume_model",)

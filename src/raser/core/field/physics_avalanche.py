#!/usr/bin/env python3
# -*- encoding: utf-8 -*-

'''
Description:  physics_avalanche.py
@Date       : 2022/10/25 16:40:46
@Author     : Tao Yang, Zaiyi Li
@version    : 2.0
'''

import devsim
from .model_create import CreateEdgeModel, CreateEdgeModelDerivatives

from raser.core.model.recombination import TAT_FIELD_ENHANCEMENT

# The field on an edge as the models of core/model take it: in the
# thresholds as it is, elsewhere kept 1 V/cm above zero so that b/E stays
# finite.
EDGE_FIELD = "abs(ElectricField)+1"
EDGE_FIELD_IN_THRESHOLDS = {"E": "abs(ElectricField)"}

def ImpactCoefficients(impact_ionization):
    """The edge models of the impact ionization coefficients of electrons and holes, from `impact_ionization` of a Material."""
    return tuple(impact_ionization[carrier].devsim(EDGE_FIELD_IN_THRESHOLDS, E=EDGE_FIELD, T="T") for carrier in ("electron", "hole"))


def CreateImpactGeneration(device, region, impact_ionization):

    material = devsim.get_material(device=device, region=region)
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

    #Create other field related models 
    if material=='SiliconCarbide':
        CreateFESRH(device,region)
        Ion_coeff_rate +="-R_TAT" #default create trap assisted tunneling in SiC
    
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

def CreateFESRH(device,region):
    enhancement = TAT_FIELD_ENHANCEMENT.devsim(E="abs(ElectricField)", F_sat="F_sat", T="T")
    R_TAT = f"({enhancement})*(U_const@n1)"
    CreateEdgeModel(device,region,"R_TAT",R_TAT)
    CreateEdgeModelDerivatives(device,region,"R_TAT",R_TAT,"Potential")
    CreateEdgeModelDerivatives(device,region,"R_TAT",R_TAT,"Electrons")
    CreateEdgeModelDerivatives(device,region,"R_TAT",R_TAT,"Holes")

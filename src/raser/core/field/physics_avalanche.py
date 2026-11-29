#!/usr/bin/env python3
# -*- encoding: utf-8 -*-

'''
Description:  physics_avalanche.py
@Date       : 2022/10/25 16:40:46
@Author     : Tao Yang, Zaiyi Li
@version    : 2.0
'''

import devsim
from .model_create import *

from raser.core.model.impact_ionization import VAN_OVERSTRAETEN
from raser.core.model.impact_ionization import hatakeyama
from raser.core.model.recombination import TAT_FIELD_ENHANCEMENT

# The field on an edge as the models of core/model take it: in the
# thresholds as it is, elsewhere kept 1 V/cm above zero so that b/E stays
# finite.
EDGE_FIELD = "abs(ElectricField)+1"
EDGE_FIELD_IN_THRESHOLDS = {"E": "abs(ElectricField)"}

def CreateImpactGeneration(device, region, impact_model,custom_ion_n='0', custom_ion_p='0' ):   
    
    material = devsim.get_material(device=device, region=region)
    #create impact ionization model
    if impact_model == "NoAvalanche":
        Ion_coeff_rate = '0'
    else:
        
        if material == 'Silicon' and impact_model != "CustomAvalanche":
            Ion_coeff_n, Ion_coeff_p = CreateImpactModel_vanOvenstraeten(device, region)
        elif ( material=='SiliconCarbide' and impact_model != "CustomAvalanche" and impact_model != "Fine_exponential_models"
        ):
            Ion_coeff_n, Ion_coeff_p = CreateImpactModel_Hatakeyama(device, region)#default SiC model
        elif material=='SiliconCarbide' and impact_model == "Fine_exponential_models":
            Ion_coeff_n, Ion_coeff_p = CreateImpactModel_Fine_exponential_models(device, region)
        else:
            Ion_coeff_n, Ion_coeff_p = custom_ion_n, custom_ion_p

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

def CreateImpactModel_vanOvenstraeten(device, region):
    """
    van Ovenstraeten Model
    """
    Ion_coeff_n = VAN_OVERSTRAETEN["electron"].devsim(EDGE_FIELD_IN_THRESHOLDS, E=EDGE_FIELD, T="T")
    Ion_coeff_p = VAN_OVERSTRAETEN["hole"].devsim(EDGE_FIELD_IN_THRESHOLDS, E=EDGE_FIELD, T="T")

    return Ion_coeff_n, Ion_coeff_p

def CreateImpactModel_Hatakeyama(device, region):
    """
    Hatakeyama Model at the off-axis angle of core/model
    """
    Ion_coeff_n = hatakeyama("electron").devsim(EDGE_FIELD_IN_THRESHOLDS, E=EDGE_FIELD, T="T")
    Ion_coeff_p = hatakeyama("hole").devsim(EDGE_FIELD_IN_THRESHOLDS, E=EDGE_FIELD, T="T")

    return Ion_coeff_n, Ion_coeff_p



def CreateImpactModel_Fine_exponential_models(device, region):
    
    Ion_coeff_n  = "(ElectronCharge*(ElectricField+1) / epsilon_model_in) * exp(-(epsilon_model_in*epsilon_model_0/pow(ElectronCharge*(ElectricField+1)*lambda_model_n,2)))"
    Ion_coeff_p  = "(ElectronCharge*(ElectricField+1) / epsilon_model_ip) * exp(-(epsilon_model_ip*epsilon_model_0/ElectronCharge*(ElectricField+1)*lambda_model_p*(epsilon_model_0+ElectronCharge*(ElectricField+1)*lambda_model_p)))"

    return Ion_coeff_n, Ion_coeff_p

def CreateFESRH(device,region):
    R_TAT="({0})*(U_const@n1)".format(TAT_FIELD_ENHANCEMENT.devsim(E="abs(ElectricField)", F_sat="F_sat"))
    CreateEdgeModel(device,region,"R_TAT",R_TAT)
    CreateEdgeModelDerivatives(device,region,"R_TAT",R_TAT,"Potential")
    CreateEdgeModelDerivatives(device,region,"R_TAT",R_TAT,"Electrons")
    CreateEdgeModelDerivatives(device,region,"R_TAT",R_TAT,"Holes")

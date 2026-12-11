'''
Description:  Initial.py
@Date       : 2022/10/25 16:40:46
@Author     : Tao Yang
@version    : 1.0
'''

import devsim

from .create_parameter import oxide_regions
from .model_create import CreateNodeModel, CreateSolution
from .physics_drift_diffusion import (
    CreateOxideContact,
    CreateOxidePotentialOnly,
    CreateSiliconDriftDiffusion,
    CreateSiliconDriftDiffusionAtContact,
    CreateSiliconOxideInterface,
    CreateSiliconPotentialOnly,
    CreateSiliconPotentialOnlyContact,
    CreateWeightingContact,
    GetContactBiasName,
)
from .physics_irradiation import CARRIER_FLOOR

def switch_cylindrical_coordinate(device, region):
    devsim.set_parameter(device=device, name="raxis_variable", value="x")
    devsim.set_parameter(device=device, name="raxis_zero",     value=0)
    devsim.cylindrical_node_volume(device=device, region=region)
    devsim.cylindrical_edge_couple(device=device, region=region)
    devsim.cylindrical_surface_area(device=device, region=region)
    devsim.set_parameter(name="node_volume_model",value="CylindricalNodeVolume")
    devsim.set_parameter(name="edge_couple_model",value="CylindricalEdgeCouple")
    devsim.set_parameter(name="edge_node0_volume_model",value="CylindricalEdgeNodeVolume@n0")
    devsim.set_parameter(name="edge_node1_volume_model",value="CylindricalEdgeNodeVolume@n1")
    devsim.set_parameter(name="element_edge_couple_model",value="ElementCylindricalEdgeCouple")
    devsim.set_parameter(name="element_node0_volume_model",value="ElementCylindricalNodeVolume@en0")
    devsim.set_parameter(name="element_node1_volume_model",value="ElementCylindricalNodeVolume@en1")


def PotentialOnlyInitialSolution(device, region, paras, circuit_contacts, set_contact_type=None):
    if paras["Cylindrical_coordinate"] is True:
        switch_cylindrical_coordinate(device,region)
    else:
        pass
    # Create Potential, Potential@n0, Potential@n1
    CreateSolution(device, region, "Potential")
    
    CreateNodeModel(device, region, "InitialElectron", "abs(NetDoping)")
    CreateNodeModel(device, region, "InitialHole", "abs(NetDoping)")
    devsim.edge_from_node_model(device=device,region=region,node_model="InitialElectron")
    devsim.edge_from_node_model(device=device,region=region,node_model="InitialHole")
    CreateSiliconPotentialOnly(device, region)
    # the weighting field of a mesh that has oxide regions is solved in them too
    oxides = oxide_regions(device) if paras["weightfield"] is True else []
    if oxides:
        if not devsim.get_interface_list(device=device):
            raise ValueError(
                f"{device}: the mesh has the oxide regions {', '.join(oxides)} but no interface "
                f"joins them to {region}: write it into mesh.2D_mesh.interface of the device json"
            )
        for oxide in oxides:
            CreateOxidePotentialOnly(device=device, region=oxide, update_type="default")
        for interface in devsim.get_interface_list(device=device):
            CreateSiliconOxideInterface(device=device, interface=interface)
    # Set up the contacts applying a bias
    for i in devsim.get_contact_list(device=device):
        if set_contact_type and i in set_contact_type:
            contact_type = set_contact_type[i]
        else:
            contact_type = {"type" : "Ohmic"}
        devsim.set_parameter(device=device, name=GetContactBiasName(i), value=0)
        if str(circuit_contacts) in i :
            CreateSiliconPotentialOnlyContact(device, region, i, contact_type, True)
        else:
            ###print "FIX THIS"
            ### it is more correct for the bias to be 0, and it looks like there is side effects
            devsim.set_parameter(device=device, name=GetContactBiasName(i), value="0.0")
            CreateSiliconPotentialOnlyContact(device, region, i, contact_type)
        if oxides:
            for oxide in oxides:
                CreateOxideContact(device=device, region=oxide, contact=i)
        elif paras["weightfield"] is True:
            CreateWeightingContact(device, i)

def DriftDiffusionInitialSolution(device, region, paras, irradiation_model=None, irradiation_flux=1e15, impact_model=None, mobility_model=None, circuit_contacts=None, set_contact_type=None,):
    if paras["Cylindrical_coordinate"] is True:
        switch_cylindrical_coordinate(device,region)
    else:
        pass
    ####
    #### drift diffusion solution variables
    ####
    CreateSolution(device, region, "Electrons")
    CreateSolution(device, region, "Holes")

    ####
    #### create initial guess from dc only solution
    ####
    if devsim.get_material(device=device, region=region) == "Diamond":
        # the intrinsic densities of diamond, near 1e-27 cm^-3, are no start for Newton
        devsim.set_parameter(device=device, region=region, name="CarrierFloor", value=CARRIER_FLOOR)
        CreateNodeModel(device, region, "InitElectronsDD", "ifelse(NetDoping > CarrierFloor, NetDoping, CarrierFloor)")
        CreateNodeModel(device, region, "InitHolesDD", "ifelse(NetDoping < -CarrierFloor, -NetDoping, CarrierFloor)")
        devsim.set_node_values(device=device, region=region, name="Electrons", init_from="InitElectronsDD")
        devsim.set_node_values(device=device, region=region, name="Holes",     init_from="InitHolesDD")
    else:
        devsim.set_node_values(device=device, region=region, name="Electrons", init_from="IntrinsicElectrons")
        devsim.set_node_values(device=device, region=region, name="Holes",     init_from="IntrinsicHoles")
    #devsim.set_node_values(device=device, region=region, name="Electrons", init_from="InitialElectron")
    #devsim.set_node_values(device=device, region=region, name="Holes",     init_from="InitialHole")

    ###
    ### Set up equations
    ###
    
    CreateSiliconDriftDiffusion(device, region, mobility_model=mobility_model, irradiation_model=irradiation_model, irradiation_flux=irradiation_flux, impact_model=impact_model,)
    for i in devsim.get_contact_list(device=device):
        if set_contact_type and i in set_contact_type:
            contact_type = set_contact_type[i]
        else:
            contact_type = {"type" : "Ohmic"}

        if str(circuit_contacts) in i:
            devsim.set_parameter(device=device, name=GetContactBiasName(i), value="0.0")
            CreateSiliconDriftDiffusionAtContact(device, region, i, contact_type, True)
        else:
            devsim.set_parameter(device=device, name=GetContactBiasName(i), value="0.0")
            CreateSiliconDriftDiffusionAtContact(device, region, i, contact_type)


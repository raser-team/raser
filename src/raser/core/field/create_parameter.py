import devsim

from raser.core.model.band_structure import BAND_STRUCTURE
from raser.core.model.constants import BOLTZMANN_J_PER_K
from raser.core.model.constants import ELEMENTARY_CHARGE_C
from raser.core.model.constants import VACUUM_PERMITTIVITY_F_PER_CM
from raser.core.model.material import RELATIVE_PERMITTIVITY, Material
from raser.core.model.recombination import SRH_LIFETIME, TAT_SATURATION_FIELD

from . import model_create
from .hemt_material_params import initialize_hemt_materials

'''  
Description:  This module creates various physical and material parameters.
@Date       : 2023
@Author     : Tao Yang, Xingchen Li, Zaiyi Li, Chenxi Fu (Copied and modified from devsim examples)
@version    : 2.0
'''

def CreateGlobalConstant(T, device, region):
    # define global constant
    q = ELEMENTARY_CHARGE_C  # C
    k = BOLTZMANN_J_PER_K    # J/K
    eps_0 = VACUUM_PERMITTIVITY_F_PER_CM  # F/cm
    T0 = 300.0         # K

    devsim.set_parameter(device=device, region=region, name="ElectronCharge", value=q)
    devsim.set_parameter(device=device, region=region, name="k", value=k)
    devsim.set_parameter(device=device, region=region, name="eps_0", value=eps_0)
    devsim.set_parameter(device=device, region=region, name="T0", value=T0)

    vel_mean = 1e7
    devsim.set_parameter(device=device, region=region, name="vel_mean", value=vel_mean)

    devsim.set_parameter(device=device, region=region, name="T", value=T)
    devsim.set_parameter(device=device, region=region, name="k_T", value=k * T)
    devsim.set_parameter(device=device, region=region, name="Volt_thermal", value=k * T / q)

def CreateGasConstant(T, device, region):
    # define gas parameters
    eps_0 = VACUUM_PERMITTIVITY_F_PER_CM
    devsim.set_parameter(device=device, region=region, name="n_i", value="1e-9")
    devsim.set_parameter(device=device, region=region, name="Permittivity", value=eps_0)

def CreateSiliconCarbideConstant(T, device, region):
    # define SiliconCarbide parameters
    band = {name: formula.value(T=T) for name, formula in BAND_STRUCTURE["SiC"].items()}
    devsim.set_parameter(device=device, region=region, name="N_c", value=band["N_c"])
    devsim.set_parameter(device=device, region=region, name="N_v", value=band["N_v"])

    E_g = band["E_g"]
    devsim.set_parameter(device=device, region=region, name="E_g", value=E_g)

    devsim.set_parameter(device=device, region=region, name="eps", value=RELATIVE_PERMITTIVITY["SiC"])
    eps_0 = VACUUM_PERMITTIVITY_F_PER_CM
    devsim.set_parameter(device=device, region=region, name="Permittivity", value=RELATIVE_PERMITTIVITY["SiC"] * eps_0)
    N_i = band["n_i"]
    devsim.set_parameter(device=device, region=region, name="n_i", value=N_i)

    devsim.set_parameter(device=device, region=region, name="mu_n", value=1100)
    devsim.set_parameter(device=device, region=region, name="mu_p", value=114)

    devsim.set_parameter(device=device, region=region, name="n1", value=N_i)
    devsim.set_parameter(device=device, region=region, name="p1", value=N_i)
    devsim.set_parameter(device=device, region=region, name="taun", value=SRH_LIFETIME["SiC"]["tau_n"])
    devsim.set_parameter(device=device, region=region, name="taup", value=SRH_LIFETIME["SiC"]["tau_p"])

def CreateDiamondConstant(T, device, region):
    # define Diamond parameters
    band = {name: formula.value(T=T) for name, formula in BAND_STRUCTURE["Diamond"].items()}
    devsim.set_parameter(device=device, region=region, name="N_c", value=band["N_c"])
    devsim.set_parameter(device=device, region=region, name="N_v", value=band["N_v"])

    E_g = band["E_g"]
    devsim.set_parameter(device=device, region=region, name="E_g", value=E_g)

    devsim.set_parameter(device=device, region=region, name="eps", value=RELATIVE_PERMITTIVITY["Diamond"])
    eps_0 = VACUUM_PERMITTIVITY_F_PER_CM
    devsim.set_parameter(device=device, region=region, name="Permittivity", value=RELATIVE_PERMITTIVITY["Diamond"] * eps_0)
    N_i = band["n_i"]
    devsim.set_parameter(device=device, region=region, name="n_i", value=N_i)

    # the low-field mobilities of the default mobility model of diamond
    diamond = Material("Diamond")
    devsim.set_parameter(device=device, region=region, name="mu_n", value=diamond.cal_mobility(T, 0.0, -1, 0.0))
    devsim.set_parameter(device=device, region=region, name="mu_p", value=diamond.cal_mobility(T, 0.0, 1, 0.0))

    devsim.set_parameter(device=device, region=region, name="n1", value=N_i)
    devsim.set_parameter(device=device, region=region, name="p1", value=N_i)
    devsim.set_parameter(device=device, region=region, name="taun", value=SRH_LIFETIME["Diamond"]["tau_n"])
    devsim.set_parameter(device=device, region=region, name="taup", value=SRH_LIFETIME["Diamond"]["tau_p"])

def CreateSiliconConstant(T, device, region):
    # define Silicon parameters
    band = {name: formula.value(T=T) for name, formula in BAND_STRUCTURE["Si"].items()}
    devsim.set_parameter(device=device, region=region, name="N_c", value=band["N_c"])
    devsim.set_parameter(device=device, region=region, name="N_v", value=band["N_v"])

    E_g = band["E_g"]
    devsim.set_parameter(device=device, region=region, name="E_g", value=E_g)

    devsim.set_parameter(device=device, region=region, name="eps", value=RELATIVE_PERMITTIVITY["Si"])
    eps_0 = VACUUM_PERMITTIVITY_F_PER_CM
    devsim.set_parameter(device=device, region=region, name="Permittivity", value=RELATIVE_PERMITTIVITY["Si"] * eps_0)
    N_i = band["n_i"]
    devsim.set_parameter(device=device, region=region, name="n_i", value=N_i)

    devsim.set_parameter(device=device, region=region, name="mu_n", value=1450)
    devsim.set_parameter(device=device, region=region, name="mu_p", value=500)

    devsim.set_parameter(device=device, region=region, name="n1", value=N_i)
    devsim.set_parameter(device=device, region=region, name="p1", value=N_i)
    devsim.set_parameter(device=device, region=region, name="taun", value=SRH_LIFETIME["Si"]["tau_n"])
    devsim.set_parameter(device=device, region=region, name="taup", value=SRH_LIFETIME["Si"]["tau_p"])

def CreateFineExponentialModels(T, device, region):
    epsilon_model_in = 10 * ELEMENTARY_CHARGE_C  # J
    epsilon_model_ip = 7 * ELEMENTARY_CHARGE_C
    epsilon_model_0 = 0.36 * ELEMENTARY_CHARGE_C
    lambda_model_n = 2.99 * 1e-7
    lambda_model_p = 3.25 * 1e-7
    devsim.set_parameter(device=device, region=region, name="epsilon_model_in", value=epsilon_model_in)
    devsim.set_parameter(device=device, region=region, name="epsilon_model_ip", value=epsilon_model_ip)
    devsim.set_parameter(device=device, region=region, name="epsilon_model_0", value=epsilon_model_0)
    devsim.set_parameter(device=device, region=region, name="lambda_model_n", value=lambda_model_n)
    devsim.set_parameter(device=device, region=region, name="lambda_model_p", value=lambda_model_p)

def CreateTAT(T, device, region):
    '''saturation field of the trap assisted tunneling in SiC; a device file may set another'''
    devsim.set_parameter(device=device, region=region, name="F_sat", value=TAT_SATURATION_FIELD)

def delete_init(device, region):
    devsim.delete_node_model(device=device, region=region, name="IntrinsicElectrons")
    devsim.delete_node_model(device=device, region=region, name="IntrinsicHoles")
    devsim.delete_node_model(device=device, region=region, name="IntrinsicElectrons:Potential")
    devsim.delete_node_model(device=device, region=region, name="IntrinsicHoles:Potential")
    devsim.delete_node_model(device=device, region=region, name="IntrinsicCharge")
    devsim.delete_node_model(device=device, region=region, name="IntrinsicCharge:Potential")

def create_parameter(MyDetector, device, region):
    if (
        MyDetector.device_dict.get("hemt_physics", {}).get("transport_model")
        == "drift_diffusion_v1"
    ):
        # Initialize real DEVSIM material regions (AlGaN_barrier/GaN_buffer),
        # not detector.region, which is merely the device name.
        return initialize_hemt_materials(
            MyDetector, device, CreateGlobalConstant, model_create.CreateNodeModel
        )

    T = MyDetector.device_dict['temperature']
    CreateGlobalConstant(T, device, region)
    if devsim.get_material(device=device, region=region) == "SiliconCarbide":
        CreateSiliconCarbideConstant(T, device, region)
        CreateFineExponentialModels(T, device, region)
        CreateTAT(T, device, region)
    elif devsim.get_material(device=device, region=region) == "Silicon":
        CreateSiliconConstant(T, device, region)
    elif devsim.get_material(device=device, region=region) == "Diamond":
        CreateDiamondConstant(T, device, region)
    elif devsim.get_material(device=device, region=region) == "gas":
        CreateGasConstant(T, device, region)

    if "parameter" in MyDetector.device_dict:
        devsim.set_parameter(device=device, region=region,
                             name=MyDetector.device_dict['parameter']['name'],
                             value=MyDetector.device_dict['parameter']['value'],)
        
    if "U_const" in MyDetector.device_dict:
        U_const = MyDetector.device_dict["U_const"]
        model_create.CreateNodeModel(device, region, "U_const", U_const)
    else:
        model_create.CreateNodeModel(device, region, "U_const", 0)

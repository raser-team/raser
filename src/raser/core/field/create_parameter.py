import devsim

from raser.core.model.band_structure import (
    BAND_STRUCTURE,
    BANDGAP_NARROWING,
    slotboom_reference_shift_j,
)
from raser.core.model.constants import BOLTZMANN_J_PER_K
from raser.core.model.constants import ELEMENTARY_CHARGE_C
from raser.core.model.constants import VACUUM_PERMITTIVITY_F_PER_CM
from raser.core.model.material import Material
from raser.core.model.material import OXIDE_RELATIVE_PERMITTIVITY
from raser.core.model.material import RELATIVE_PERMITTIVITY
from raser.core.model.recombination import SIC_SRH_LIFETIME, SRH_LIFETIME

from . import model_create
from .physics_drift_diffusion import RASER_MATERIAL
from .reading import generation_term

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

def CreateGasConstant(T, device, region, relative_permittivity):
    # a dielectric without carriers, of the permittivity of what it stands for
    eps_0 = VACUUM_PERMITTIVITY_F_PER_CM
    devsim.set_parameter(device=device, region=region, name="n_i", value="1e-9")
    devsim.set_parameter(device=device, region=region, name="Permittivity", value=relative_permittivity * eps_0)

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

    devsim.set_parameter(device=device, region=region, name="n1", value=N_i)
    devsim.set_parameter(device=device, region=region, name="p1", value=N_i)
    for name, carrier in (("taun", "tau_n"), ("taup", "tau_p")):
        lifetime = SIC_SRH_LIFETIME.devsim(
            tau0=SRH_LIFETIME["SiC"][carrier], T="T", N_dop="Donors+Acceptors"
        )
        model_create.CreateNodeModel(device, region, name, lifetime)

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

    devsim.set_parameter(device=device, region=region, name="n1", value=N_i)
    devsim.set_parameter(device=device, region=region, name="p1", value=N_i)
    devsim.set_parameter(device=device, region=region, name="taun", value=SRH_LIFETIME["Diamond"]["tau_n"])
    devsim.set_parameter(device=device, region=region, name="taup", value=SRH_LIFETIME["Diamond"]["tau_p"])

def CreateSiliconConstant(T, device, region, bandgap_narrowing=None, *, srh_lifetime=None):
    # define Silicon parameters
    band = {name: formula.value(T=T) for name, formula in BAND_STRUCTURE["Si"].items()}
    devsim.set_parameter(device=device, region=region, name="N_c", value=band["N_c"])
    devsim.set_parameter(device=device, region=region, name="N_v", value=band["N_v"])
    devsim.set_parameter(device=device, region=region, name="eps", value=RELATIVE_PERMITTIVITY["Si"])
    eps_0 = VACUUM_PERMITTIVITY_F_PER_CM
    devsim.set_parameter(device=device, region=region, name="Permittivity", value=RELATIVE_PERMITTIVITY["Si"] * eps_0)
    lifetimes = SRH_LIFETIME["Si"] if srh_lifetime is None else srh_lifetime
    devsim.set_parameter(device=device, region=region, name="taun", value=lifetimes["tau_n"])
    devsim.set_parameter(device=device, region=region, name="taup", value=lifetimes["tau_p"])

    if bandgap_narrowing is None:
        devsim.set_parameter(device=device, region=region, name="E_g", value=band["E_g"])
        n_i = band["n_i"]
        devsim.set_parameter(device=device, region=region, name="n_i", value=n_i)
        devsim.set_parameter(device=device, region=region, name="n1", value=n_i)
        devsim.set_parameter(device=device, region=region, name="p1", value=n_i)
        return

    if bandgap_narrowing != "Slotboom":
        raise ValueError(f"unsupported silicon bandgap_narrowing {bandgap_narrowing!r}")

    ref_shift_j = slotboom_reference_shift_j(T)
    devsim.set_parameter(device=device, region=region, name="E_g0", value=band["E_g"])
    devsim.set_parameter(device=device, region=region, name="n_i0", value=band["n_i"])
    model_create.CreateNodeModel(device, region, "TotalDoping", "max(abs(Donors) + abs(Acceptors), 1.0)")
    bgn_doping = BANDGAP_NARROWING["Si"]["Slotboom"].devsim(N="TotalDoping")
    model_create.CreateNodeModel(
        device,
        region,
        "BandgapNarrowing",
        f"{ref_shift_j:.17g} + ({bgn_doping})",
    )
    model_create.CreateNodeModel(device, region, "E_g", "E_g0 - BandgapNarrowing")
    model_create.CreateNodeModel(device, region, "n_i", "pow(N_c*N_v, 0.5)*exp(-E_g/(2*k_T))")
    model_create.CreateNodeModel(device, region, "n1", "n_i")
    model_create.CreateNodeModel(device, region, "p1", "n_i")
    devsim.edge_from_node_model(device=device, region=region, node_model="BandgapNarrowing")

def delete_init(device, region):
    devsim.delete_node_model(device=device, region=region, name="IntrinsicElectrons")
    devsim.delete_node_model(device=device, region=region, name="IntrinsicHoles")
    devsim.delete_node_model(device=device, region=region, name="IntrinsicElectrons:Potential")
    devsim.delete_node_model(device=device, region=region, name="IntrinsicHoles:Potential")
    devsim.delete_node_model(device=device, region=region, name="IntrinsicCharge")
    devsim.delete_node_model(device=device, region=region, name="IntrinsicCharge:Potential")

def _initialize_hemt_materials(detector, device):
    temperature = float(detector.device_dict["temperature"])
    materials = {
        region: devsim.get_material(device=device, region=region)
        for region in devsim.get_region_list(device=device)
    }
    expected = {"AlGaN_barrier": "AlGaN", "GaN_buffer": "GaN"}
    for region, material in expected.items():
        if materials.get(region) != material:
            raise ValueError(
                f"HEMT region {region!r} must use material {material!r}; got {materials.get(region)!r}"
            )

    for region, material in expected.items():
        CreateGlobalConstant(temperature, device, region)
        for name, value in detector.material_values[material].items():
            devsim.set_parameter(device=device, region=region, name=name, value=value)
        model_create.CreateNodeModel(
            device, region, "U_const", generation_term(detector, material)
        )


def oxide_regions(device):
    """The regions of `device` that are an oxide."""
    return [
        region
        for region in devsim.get_region_list(device=device)
        if devsim.get_material(device=device, region=region) in OXIDE_RELATIVE_PERMITTIVITY
    ]


def create_parameter(MyDetector, device, region):
    if (
        MyDetector.device_dict.get("hemt_physics", {}).get("transport_model")
        == "drift_diffusion_v1"
    ):
        # Initialize real DEVSIM material regions (AlGaN_barrier/GaN_buffer),
        # not detector.region, which is merely the device name.
        return _initialize_hemt_materials(MyDetector, device)

    T = MyDetector.device_dict['temperature']
    material = devsim.get_material(device=device, region=region)
    if material not in {"SiliconCarbide", "Silicon", "Diamond", "gas"}:
        raise ValueError(f"Unknown material {material!r} in region {region!r}")
    CreateGlobalConstant(T, device, region)
    if material == "SiliconCarbide":
        CreateSiliconCarbideConstant(T, device, region)
    elif material == "Silicon":
        CreateSiliconConstant(
            T, device, region,
            bandgap_narrowing=getattr(MyDetector, "bandgap_narrowing", None),
            srh_lifetime=getattr(MyDetector, "srh_lifetime", None),
        )
    elif material == "Diamond":
        CreateDiamondConstant(T, device, region)
    else:
        # the weighting field: the semiconductor and the oxides over it
        CreateGasConstant(T, device, region, Material(MyDetector.material).permittivity)
        for oxide in oxide_regions(device):
            relative = OXIDE_RELATIVE_PERMITTIVITY[devsim.get_material(device=device, region=oxide)]
            devsim.set_parameter(device=device, region=oxide, name="Permittivity",
                                 value=relative * VACUUM_PERMITTIVITY_F_PER_CM)

        return

    if "parameter" in MyDetector.device_dict:
        name = MyDetector.device_dict['parameter']['name']
        if material == "SiliconCarbide" and name in ("taun", "taup"):
            # An explicit lifetime in seconds replaces the local doping law.
            devsim.delete_node_model(device=device, region=region, name=name)
        elif name == "F_sat":
            raise ValueError("the device file sets parameter F_sat, the saturation field of the trap-assisted tunneling term, which was removed with that term")
        elif name not in devsim.get_parameter_list(device=device, region=region):
            raise ValueError(f"the device file sets parameter {name}, which region {region} does not have")
        devsim.set_parameter(device=device, region=region,
                             name=name,
                             value=MyDetector.device_dict['parameter']['value'],)

    term = generation_term(MyDetector, RASER_MATERIAL[material])
    model_create.CreateNodeModel(device, region, "U_const", term)

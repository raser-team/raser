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
from raser.core.model.recombination import SRH_LIFETIME, TAT_SATURATION_FIELD, tat_a2_upper_bound

from . import model_create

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

    devsim.set_parameter(device=device, region=region, name="n1", value=N_i)
    devsim.set_parameter(device=device, region=region, name="p1", value=N_i)
    devsim.set_parameter(device=device, region=region, name="taun", value=SRH_LIFETIME["Diamond"]["tau_n"])
    devsim.set_parameter(device=device, region=region, name="taup", value=SRH_LIFETIME["Diamond"]["tau_p"])

def CreateSiliconConstant(T, device, region, bandgap_narrowing=None):
    # define Silicon parameters
    band = {name: formula.value(T=T) for name, formula in BAND_STRUCTURE["Si"].items()}
    devsim.set_parameter(device=device, region=region, name="N_c", value=band["N_c"])
    devsim.set_parameter(device=device, region=region, name="N_v", value=band["N_v"])
    devsim.set_parameter(device=device, region=region, name="eps", value=RELATIVE_PERMITTIVITY["Si"])
    eps_0 = VACUUM_PERMITTIVITY_F_PER_CM
    devsim.set_parameter(device=device, region=region, name="Permittivity", value=RELATIVE_PERMITTIVITY["Si"] * eps_0)
    devsim.set_parameter(device=device, region=region, name="taun", value=SRH_LIFETIME["Si"]["tau_n"])
    devsim.set_parameter(device=device, region=region, name="taup", value=SRH_LIFETIME["Si"]["tau_p"])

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

def CreateTAT(T, device, region):
    """Empirical cutoff field for the 4H-SiC TAT approximation, overridable by the device."""
    devsim.set_parameter(device=device, region=region, name="F_sat", value=TAT_SATURATION_FIELD)


def _validate_sic_tat_saturation_field(f_sat: float, temperature: float) -> None:
    """Reject 4H-SiC F_sat outside the Hurkx Eq. (A2) saddle-point bound for Delta_E = E_g."""
    bandgap_j = BAND_STRUCTURE["SiC"]["E_g"].value(T=temperature)
    upper_bound = tat_a2_upper_bound(temperature, bandgap_j)
    if f_sat >= upper_bound:
        raise ValueError(
            f"4H-SiC F_sat={f_sat:g} V/cm ({f_sat / 1e6:.6g} MV/cm) exceeds the Hurkx Eq. (A2) "
            f"validity upper bound {upper_bound:.6g} V/cm ({upper_bound / 1e6:.5f} MV/cm) at "
            f"T={temperature:g} K (for Delta_E = E_g)"
        )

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
        model_create.CreateNodeModel(device, region, "U_const", detector.device_dict.get("U_const", 0))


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
        CreateTAT(T, device, region)
    elif material == "Silicon":
        CreateSiliconConstant(T, device, region, bandgap_narrowing=getattr(MyDetector, "bandgap_narrowing", None))
    elif material == "Diamond":
        CreateDiamondConstant(T, device, region)
    else:
        # the weighting field: the semiconductor and the oxides over it
        CreateGasConstant(T, device, region, Material(MyDetector.material).permittivity)
        for oxide in oxide_regions(device):
            relative = OXIDE_RELATIVE_PERMITTIVITY[devsim.get_material(device=device, region=oxide)]
            devsim.set_parameter(device=device, region=oxide, name="Permittivity",
                                 value=relative * VACUUM_PERMITTIVITY_F_PER_CM)

    # The weighting field replaces the material by gas, which has none of
    # the semiconductor's parameters: the device file's one is not set there.
    f_sat_overridden = False
    if "parameter" in MyDetector.device_dict and material != "gas":
        name = MyDetector.device_dict['parameter']['name']
        if name not in devsim.get_parameter_list(device=device, region=region):
            raise ValueError(f"the device file sets parameter {name}, which region {region} does not have")
        value = MyDetector.device_dict['parameter']['value']
        if material == "SiliconCarbide" and name == "F_sat":
            _validate_sic_tat_saturation_field(float(value), T)
            f_sat_overridden = True
        devsim.set_parameter(device=device, region=region,
                             name=name,
                             value=value,)
    if material == "SiliconCarbide" and not f_sat_overridden:
        _validate_sic_tat_saturation_field(TAT_SATURATION_FIELD, T)
        
    if "U_const" in MyDetector.device_dict:
        U_const = MyDetector.device_dict["U_const"]
        model_create.CreateNodeModel(device, region, "U_const", U_const)
    else:
        model_create.CreateNodeModel(device, region, "U_const", 0)

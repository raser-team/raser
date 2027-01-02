#!/usr/bin/env python3
# -*- encoding: utf-8 -*-

"""
Description:  The detector as its json describes it
@Date       : 2025/11/11
@Author     : Yuhang Tan, Tao Yang, Chenxi Fu
@version    : 3.0
"""

import hashlib
import json
import math
import os
import re
import sys
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Any

from .doping import EXPRESSIONS, write_out_doping
from .geometry import layout_rows
from .outer_edge import (
    LATERAL_SPACING_KEYS, PORT_KEYS, PORT_NAMES, PROFILE_TERMS, activated_profiles, validate_outer_edge,
)
from ..model.band_structure import (
    BAND_STRUCTURE,
    BANDGAP_NARROWING,
    SLOTBOOM_MIN_TEMPERATURE_K,
)
from ..model.constants import ELEMENTARY_CHARGE_C, VACUUM_PERMITTIVITY_F_PER_M
from ..model.hemt_material_params import hemt_region_parameters, resolve_hemt_material_values
from ..model.material import Material, RELATIVE_PERMITTIVITY
from ..model.recombination import SRH_LIFETIME
from raser.supports.paths import component_file_path
from raser.supports.paths import is_path_input
from raser.supports.paths import optional_component_path
from raser.supports.paths import project_of
from raser.supports.paths import project_root

EPSILON_0_F_PER_M = VACUUM_PERMITTIVITY_F_PER_M

# The keys of the json that describe each layout of the readout electrodes.
LAYOUT_KEYS = {
    'pad': (),
    'strip': ('read_ele_num', 'p_x'),
    'pixel': ('x_ele_num', 'y_ele_num', 'p_x', 'p_y'),
}

_DEVICE_FIELDS = frozenset(
    {
        "det_name",
        "det_model",
        "material",
        "l_x",
        "l_y",
        "l_z",
        "direct_edep",
        "electrodes",
        "read_ele_num",
        "x_ele_num",
        "y_ele_num",
        "p_x",
        "p_y",
        "e_width_x",
        "e_width_y",
        "default_dimension",
        "field_dimension",
        "temperature",
        "area_factor",
        "capacitance_pF",
        "depletion_depth",
        "depletion_voltage",
        "input_doping",
        "relative_permittivity",
        "frequency",
        "G_const",
        "mobility_model",
        "enable_gain",
        "avalanche_model",
        "bandgap_narrowing",
        "back_layer_depth_um",
        "gain_layer_depths_um",
        "gain_layer_sigma_um",
        "implant_depth_um",
        "p_stop_width_um",
        "window_um",
        "column_radius_um",
        "column_cell_x_um",
        "column_cell_y_um",
        "readout_column_x_um",
        "readout_column_y_um",
        "ground_columns_um",
        "column_width_um",
        "column_depth_um",
        "column_diffusion_um",
        "trench_width_um",
        "trench_depth_um",
        "weighting_series_terms",
        "max_drift_time_ns",
        "gain_max_carriers",
        "gain_pair_threshold",
        "local_gain_emit_slices",
        "enable_trapping",
        "enable_lifetime_decay",
        "electron_lifetime",
        "hole_lifetime",
        "bias_resistance_ohm",
        "coupling_capacitance_pF",
        "undepleted_resistance_ohm",
        "undepleted_capacitance_pF",
    }
)
HEMT_DOPING_REGIONS = ("AlGaN_barrier", "GaN_buffer")
# Default DEVSIM solver settings; field.solver overrides these keys recursively.
SOLVER: dict[str, Any] = {
    "initial": {"absolute_error": 1e10, "relative_error": 1e-4, "maximum_iterations": 100},
    "voltage_step": {
        "absolute_error": 1e20,
        "relative_error": 1e-4,
        "maximum_iterations": 100,
        "initial": 1.0,
        "maximum": None,
        "increase_factor": 2.0,
        "decrease_factor": 0.5,
    },
    "flux_step": {"initial": 0.01, "increase_factor": 2.0, "decrease_factor": 0.5},
    "saved_voltage_interval": 100.0,
    "curve_voltage_interval": 10.0,
    "current_limit": 1e-4,
    "ac": {"real": 1.0, "imaginary": 0.0, "frequency": 1000.0},
    "weighting_tolerance": 5e-2,
    "crosstalk_tolerance": 5e-2,
}


_CARRIER_KEYS: dict[str, Any] = {"electron": None, "hole": None}
_METAL_LAYER_KEYS = frozenset({"name", "material", "size", "offset"})
TRAPPING_MODEL_TREE: dict[str, Any] = {
    "enabled": None, "lifetime_enabled": None, "mode": None,
    "trapping_rate_scale": _CARRIER_KEYS,
    "spatial_variation": {
        "enabled": None, "seed": None, "cell_size_um": None, "lognormal_sigma": None,
        "interface": {"enabled": None, "depth_um": None, "profile_um": None, "factor": _CARRIER_KEYS},
    },
}


# A dictionary describes an object's keys, a list describes its entries.
# None leaves the value to its consumer (including maps keyed by electrode name).
_DOPING = dict.fromkeys(EXPRESSIONS)
# Only the top-level doping of an outer-edge device carries its activated profiles.
OUTER_EDGE_SECTIONS = ("outer_edge_section", "boundary_conditions")
_OUTER_EDGE_DOPING = {
    "profiles_cm3": dict.fromkeys(name for names in PROFILE_TERMS.values() for name in names),
    "provenance": None,
}
_LEVEL_FIELDS = (
    "name", "kind", "band_edge", "energy_from_band_ev", "density_cm3", "sigma_n_cm2", "sigma_p_cm2",
)
_DEFECT: dict[str, Any] = {
    "irradiation_model": None,
    "irradiation_flux": None,
    "density_scale": None,
    "levels": [dict.fromkeys((*_LEVEL_FIELDS, "g_int_cm1", "reference"))],
}
_BOUNDS_2D = dict.fromkeys(("xl", "xh", "yl", "yh", "bloat"))
_DEVICE_TREE: dict[str, Any] = {
    **dict.fromkeys(_DEVICE_FIELDS),
    "bias": dict.fromkeys(("electrode", "voltage")),
    "doping": _DOPING,
    "defect": _DEFECT,
    "field": {"solver": SOLVER},
    "layout": {
        **dict.fromkeys(("ac_pad_um", "outer_near_pad_um", "pad_spacing_um",
                         "outer_pad_provenance", "allow_predecessor_inheritance")),
        "sections": {"central": dict.fromkeys(("name", "depth_um", "translation_invariant_axis"))},
        "rows": [{
            **dict.fromkeys(("name", "ends", "y_um", "readout_strips")),
            "field_shaping_strips": dict.fromkeys(("left", "right", "ac_pad")),
        }],
        "inter_row_regions": [dict.fromkeys((
            "name", "kind", "center_y_um", "evidence", "provenance", "standalone", "mirror_proven",
            "has_bias_rail", "has_resistors", "staggered_ac_pads", "implant_gap_um",
            "tip_to_near_ac_pad_um", "near_ac_pad_from_center_um", "far_ac_pad_from_center_um",
        ))],
    },
    "mesh": {
        "1D_mesh": {
            "mesh_line": [dict.fromkeys(("pos", "ns", "ps", "tag"))],
            "region": [dict.fromkeys(("material", "region", "tag1", "tag2"))],
            "contact": [dict.fromkeys(("material", "name", "tag"))],
        },
        "2D_mesh": {
            "symmetric_triangles": None,
            "mesh_line": [dict.fromkeys(("dir", "pos", "ns", "ps"))],
            "region": [{**_BOUNDS_2D, **dict.fromkeys(("material", "region"))}],
            "contact": [{**_BOUNDS_2D, **dict.fromkeys(("material", "name", "region"))}],
            "interface": [{**_BOUNDS_2D, **dict.fromkeys(("name", "region0", "region1"))}],
        },
        "gmsh_mesh": {
            "tetrahedral_quadrature": None,
            "file": None,
            "region": [dict.fromkeys(("gmsh_name", "material", "region"))],
            "contact": [dict.fromkeys(("gmsh_name", "material", "name", "region"))],
        },
        "tcad_mesh": {"file": None}, "mesher": None, "plugin": None,
    },
    "outer_edge_section": {
        **dict.fromkeys((
            "active_thickness_um", "nominal_silicon_thickness_um", "buried_oxide_thickness_um",
            "support_wafer_thickness_um", "optical_opening_radius_um", "bias_ring_contact_um",
            "gain_half_width_um", "jte_outer_um", "active_half_width_um", "p_stop_center_um",
            "p_stop_width_um", "guard_ring_implant_um", "guard_ring_contact_um",
            "channel_stop_implant_um", "channel_stop_contact_um", "cut_edge_um",
            "mesh_depth_breaks_um", "mesh_depth_spacing_um",
        )),
        "mesh_lateral_spacing_um": dict.fromkeys(LATERAL_SPACING_KEYS),
    },
    "boundary_conditions": {
        **dict.fromkeys(("measurement_mode", "polarity_convention", "back_contact_model")),
        "cut_edge": dict.fromkeys((
            "potential_bc", "carrier_flux_bc", "conductor_justification", "model",
            "surface_recombination_velocity_cm_s",
        )),
        "front_passivation": dict.fromkeys(("model", "fixed_interface_charge_cm2")),
        "ports": dict.fromkeys(PORT_NAMES, dict.fromkeys(PORT_KEYS)),
    },
    "srh_lifetime": dict.fromkeys(("tau_n", "tau_p")),
    "parameter": dict.fromkeys(("name", "value")),
    "read_out_contact": [dict.fromkeys(("name", "x_span", "y_span"))],
    "resistive_layer": {
        **dict.fromkeys(("contact", "sheet_resistance", "implanted", "thickness", "anneal",
                         "grounded", "strips", "pads")),
        "coupling": dict.fromkeys(("thickness", "permittivity")),
    },
    "hemt_physics": {
        **dict.fromkeys(("al_mole_fraction", "ga_face", "pseudomorphic_barrier",
                         "polarization_parameter_set", "band_parameter_set",
                         "polarization_spread_nm", "polarization_scale_factor",
                         "normalize_polarization_fvm_v2", "transport_model")),
        "transport_v1": {
            **dict.fromkeys(("mu_n_gan_cm2_Vs", "mu_n_algan_cm2_Vs", "drain_ramp_steps",
                             "gate_ramp_steps", "polarization_ramp_steps", "absolute_error",
                             "relative_error", "maximum_iterations", "velocity_saturation",
                             "vsat_gan_cm_s", "vsat_algan_cm_s", "caughey_beta_gan",
                             "caughey_beta_algan", "current_discretization", "fermi_model",
                             "allow_high_vds", "drain_bias_V", "gate_start_V", "gate_stop_V",
                             "gate_step_V")),
            "idvd_sweep": dict.fromkeys(("enabled", "allow_high_vds", "gate_voltages_V",
                                         "drain_stop_V", "drain_step_V", "gate_ramp_step_V",
                                         "absolute_error", "relative_error", "maximum_iterations")),
        },
        "tid": dict.fromkeys(("enabled", "model", "dose_Mrad_SiO2", "N_sat_cm2", "D_char_Mrad_SiO2")),
        "tid_radiation": {
            **dict.fromkeys(("enabled", "dose_source", "photon_energy_keV", "photon_flux_cm2_s",
                             "dose_rate_Si_Gy_s", "duration_s")),
            "materials": dict.fromkeys(
                ("AlGaN", "GaN"),
                dict.fromkeys(("dose_rate_Gy_s", "density_kg_cm3", "pair_energy_eV", "active_depth_nm")),
            ),
            "barrier_holes": dict.fromkeys(("capture_efficiency", "lifetime_s", "capacity_cm2")),
            "acceptor_neutralization": dict.fromkeys(("capture_efficiency", "lifetime_s", "max_fraction")),
            "acceptor_activation": dict.fromkeys(("onset_Gy_GaN", "capture_efficiency", "lifetime_s", "capacity_cm2")),
            "irradiation_bias_srh_v1": dict.fromkeys(("name", "kinetics_model", "E_GaN_V_cm", "n_GaN_cm3",
                                                      "mu_h_cm2_Vs", "hole_lifetime_s", "hole_vsat_cm_s",
                                                      "electron_capture_cm3_s", "stabilization_rate_s")),
        },
        "tid_barrier_holes": dict.fromkeys(("sheet_density_cm2",)),
        "tid_interface": dict.fromkeys(("sheet_density_cm2", "level_below_Ec_eV", "smear_width_nm",
                                        "degeneracy", "ramp_steps")),
        "tid_acceptor_v1": dict.fromkeys(("enabled", "initial_sheet_cm2", "neutralized_max_fraction",
                                          "neutralization_Dc_Mrad_SiO2", "new_acceptor_sat_sheet_cm2",
                                          "activation_onset_Mrad_SiO2", "activation_Dc_Mrad_SiO2",
                                          "level_below_Ec_eV", "degeneracy", "width_nm",
                                          "gate_x_left_um", "gate_x_right_um", "ramp_steps")),
        "buffer_acceptor_trap_v1": dict.fromkeys(("enabled", "density_cm3", "depth_below_Ec_eV",
                                                  "degeneracy", "start_depth_nm", "ramp_steps")),
        "ohmic_contact_v2": dict.fromkeys(("enabled", "phi_V", "lateral_width_um",
                                           "contact_yh_nm", "vertical_tail_nm")),
        "hole_equilibrium_baseline_v1": dict.fromkeys(("enabled", "independent_fp")),
        "hole_transport_v1": dict.fromkeys(("mu_p_gan_cm2_Vs", "mu_p_algan_cm2_Vs")),
    },
    "metal_layers": dict.fromkeys(("front", "back"), [dict.fromkeys(_METAL_LAYER_KEYS)]),
    "trapping_model": TRAPPING_MODEL_TREE,
}


def validate_device_keys(device_dict: Any, source: Any) -> dict:
    """Return a fresh device configuration, omitting documentation and empty blocks."""
    if not isinstance(device_dict, dict):
        raise ValueError(f"{source}: device definition must be a JSON object")
    if "irradiation" in device_dict:
        raise ValueError(f"{source}: replace the top-level key 'irradiation' with 'defect'")

    def read(value: Any, schema: Any, path: str) -> Any:
        if isinstance(value, list):
            item_schema = schema[0] if isinstance(schema, list) else None
            return [read(item, item_schema, f"{path}[{i}]") for i, item in enumerate(value)]
        if not isinstance(value, dict):
            return value
        content = {key: item for key, item in value.items() if key != "comment"}
        if isinstance(schema, dict) and (unknown := sorted(content.keys() - schema)):
            where = f"{source}: {path}" if path else str(source)
            hint = " (front and/or back)" if path == "metal_layers" else ""
            raise ValueError(f"{where}: unknown key(s) {', '.join(unknown)}{hint}")
        result = {}
        for key, item in content.items():
            child = schema.get(key) if isinstance(schema, dict) else None
            item = read(item, child, f"{path}.{key}" if path else key)
            if item != {}:
                result[key] = item
        return result

    _validate_generation(device_dict)
    doping = dict(_DOPING)
    hemt = device_dict.get("hemt_physics")
    if isinstance(hemt, dict) and hemt.get("transport_model") == "drift_diffusion_v1":
        doping["by_region"] = dict.fromkeys(HEMT_DOPING_REGIONS, _DOPING)
    # The sections that make Detector run validate_outer_edge, judged as they will be loaded.
    if any(key in device_dict and read(device_dict[key], _DEVICE_TREE[key], key) != {}
           for key in OUTER_EDGE_SECTIONS):
        doping.update(_OUTER_EDGE_DOPING)
    # Names are for one pair of expressions, not for doping by region or by profile.
    if doping == _DOPING:
        doping["define"] = None
    device = read(device_dict, {**_DEVICE_TREE, "doping": doping}, "")
    if "srh_lifetime" in device and (
        device.get("material") != "Si" or not isinstance(device["srh_lifetime"], dict)
    ):
        raise ValueError(f"{source}: srh_lifetime must be an object for silicon")
    if device.get("material") == "Si" and (
        "srh_lifetime" in device or "parameter" in device
    ):
        silicon_lifetimes(device)
    _validate_defect(device, source)
    return device


@dataclass(frozen=True)
class MetalLayer:
    name: str
    material: str
    size: tuple[float, float, float]
    centre: tuple[float, float, float]


def _layer_vector(value, length, label):
    if not isinstance(value, (list, tuple)) or len(value) != length or any(
        type(v) not in (int, float) or not -sys.float_info.max <= v <= sys.float_info.max for v in value
    ):
        raise ValueError(f"{label} must have {length} finite numbers")
    return value


def _metal_layers(raw, lx, ly, lz, source=None) -> dict[str, tuple[MetalLayer, ...]]:
    prefix = f"{source}: " if source is not None else ""
    if not isinstance(raw, dict) or raw.keys() - {"front", "back"}:
        raise ValueError(f"{prefix}metal_layers must be an object with front and/or back lists")
    names = set()
    faces = {}
    for side, z, sign in (("front", 0.0, -1), ("back", lz, 1)):
        entries = raw.get(side, [])
        if not isinstance(entries, list):
            raise ValueError(f"{prefix}metal_layers.{side} must be a list")
        layers = []
        for index, entry in enumerate(entries):
            if not isinstance(entry, dict) or set(entry) != _METAL_LAYER_KEYS:
                raise ValueError(
                    f"{prefix}metal_layers.{side}[{index}] entries require name, material, size and offset"
                )
            name, material = entry["name"], entry["material"]
            if any(not isinstance(v, str) or not v.strip() for v in (name, material)):
                raise ValueError("metal layer name and material must be nonempty strings")
            if name in names:
                raise ValueError(f"duplicate metal layer {name!r}")
            names.add(name)
            label = f"metal layer {name!r}"
            x, y, thickness = _layer_vector(entry["size"], 3, f"{label} size")
            ox, oy = _layer_vector(entry["offset"], 2, f"{label} offset")
            if min(x, y, thickness) <= 0:
                raise ValueError(f"{label} size must be positive")
            if abs(ox) + x / 2 > lx / 2 or abs(oy) + y / 2 > ly / 2:
                raise ValueError(f"{label} projects outside the device face")
            layers.append(MetalLayer(name, material, (x, y, thickness),
                                     (lx / 2 + ox, ly / 2 + oy, z + sign * thickness / 2)))
            z += sign * thickness
            if not math.isfinite(z):
                raise ValueError(f"{label} outer surface must be finite")
        faces[side] = tuple(layers)
    return faces


def device_file(device_name, *, experiments=True):
    """The json of a device: a path (supports.paths.is_path_input), the file
    it names or the device.json of the folder it names, or a bare name.
    For a name, in the project RASER_PROJECT_PATH chooses first: its
    device.json when that is the device of the name, else its
    components/device/<name>.json. Then the device.json of the project of
    that name (supports.paths.project_of), else, with `experiments`, the
    device the experiments of that project name, else the device of that
    name in the components. A folder of the name in the current folder is
    not a path: it is the last place project_of looks."""
    if is_path_input(device_name):
        candidate = Path(device_name).expanduser()
        return candidate / "device.json" if candidate.is_dir() else candidate
    if os.environ.get("RASER_PROJECT_PATH"):
        chosen = project_root()
        own = chosen / "device.json"
        if own.is_file() and json.loads(own.read_text()).get("det_name") == str(device_name):
            return own
        named = optional_component_path("device", f"{device_name}.json", roots=[chosen / "components"])
        if named is not None:
            return named
    project = project_of(str(device_name))
    if (project / "device.json").is_file():
        return project / "device.json"
    # A project copied from an example under another name: the device its
    # experiments name, from the components.
    for config in sorted(project.glob("*/config.json")) if experiments else ():
        named = json.loads(config.read_text()).get("device")
        if named is not None and named != str(device_name):
            return component_file_path("device", named)
    return component_file_path("device", str(device_name))


def constant_generation(settings, material):
    """Return the field input G and the recombination expression U in cm^-3 s^-1."""
    rate = settings.get("G_const", {})
    if isinstance(rate, dict):
        rate = rate.get(material, 0.0)
    if isinstance(rate, str):
        rate = rate.strip()
    if isinstance(rate, bool) or not isinstance(rate, (int, float, str)) or rate == "":
        raise ValueError(
            f"G_const for {material} must be a number or a node expression"
        )
    try:
        rate = float(rate)
    except ValueError:
        pass  # DEVSIM parses nonnumeric node expressions.
    except OverflowError as exc:
        raise ValueError(f"G_const for {material} is out of range") from exc
    else:
        if not math.isfinite(rate):
            raise ValueError(f"G_const for {material} must be finite")
    return rate, f"-({rate})"


DEFECT_HOSTS = {
    "Perugia": ("Si",),
    "Schwandt": ("Si",),
    "CommonDefect": ("SiC",),
    "custom": ("Si", "SiC", "Diamond"),
}


def _nonnegative(value: Any, path: str) -> float:
    if type(value) not in (int, float) or not 0 <= value <= sys.float_info.max:
        raise ValueError(f"{path} must be a finite nonnegative number")
    return float(value)


def silicon_lifetimes(device: dict) -> dict[str, float]:
    """Region lifetimes in seconds, including the single-parameter override."""
    lifetimes = SRH_LIFETIME["Si"].copy()
    given = device.get("srh_lifetime", {})
    parameter = device.get("parameter", {})
    if not isinstance(parameter, dict):
        raise ValueError("parameter must be an object with name and value")
    for carrier, name in (("tau_n", "taun"), ("tau_p", "taup")):
        if parameter.get("name") == name:
            if carrier in given:
                raise ValueError(f"srh_lifetime.{carrier} and parameter {name} set the same lifetime")
            path, value = f"parameter.value ({name})", parameter.get("value")
        elif carrier in given:
            path, value = f"srh_lifetime.{carrier}", given[carrier]
        else:
            continue
        if value is None or type(value) not in (int, float) or not 0 < value <= sys.float_info.max:
            raise ValueError(f"{path} must be finite and positive in seconds")
        lifetimes[carrier] = float(value)
    return lifetimes


def _validate_levels(block: dict, gap_ev: float, path: str) -> None:
    levels = block.get("levels")
    if not isinstance(levels, list) or not levels:
        raise ValueError(f"{path}.levels must be a nonempty list for custom defects")
    scale = _nonnegative(block.get("density_scale", 1), f"{path}.density_scale")
    if scale == 0:
        raise ValueError(f"{path}.density_scale must be positive")
    names = set()
    for index, level in enumerate(levels):
        label = f"{path}.levels[{index}]"
        if not isinstance(level, dict):
            raise ValueError(f"{label} must be an object")
        unknown = level.keys() - _DEFECT["levels"][0].keys()
        if unknown:
            raise ValueError(f"{label} has unknown keys {sorted(unknown)}")
        missing = set(_LEVEL_FIELDS) - level.keys()
        if missing:
            raise ValueError(f"{label} requires {sorted(missing)}")
        name = level["name"]
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_]+", name):
            raise ValueError(
                f"{label}.name must contain only ASCII letters, digits or underscores"
            )
        if name in names:
            raise ValueError(f"{label}.name duplicates {name!r}")
        names.add(name)
        if level["kind"] not in ("donor", "acceptor"):
            raise ValueError(f"{label}.kind must be donor or acceptor")
        if level["band_edge"] not in ("Ec", "Ev"):
            raise ValueError(f"{label}.band_edge must be Ec or Ev")
        if not isinstance(level.get("reference", ""), str):
            raise ValueError(f"{label}.reference must be a string")
        depth = _nonnegative(
            level["energy_from_band_ev"], f"{label}.energy_from_band_ev"
        )
        if not 0 < depth < gap_ev:
            raise ValueError(
                f"{label}.energy_from_band_ev must be inside the band gap (0, {gap_ev:g}) eV"
            )
        for key in ("sigma_n_cm2", "sigma_p_cm2", "density_cm3", "g_int_cm1"):
            _nonnegative(level.get(key, 0), f"{label}.{key}")
        if level["sigma_n_cm2"] == level["sigma_p_cm2"] == 0:
            raise ValueError(f"{label} needs a positive sigma_n_cm2 or sigma_p_cm2")
        for key in ("density_cm3", "g_int_cm1"):
            if not math.isfinite(scale * level.get(key, 0)):
                raise ValueError(f"{label}.{key} overflows with density_scale")


def _validate_generation(settings):
    if "U_const" in settings:
        raise ValueError('Replace "U_const" with "G_const" using the opposite sign.')
    rates = settings.get("G_const", {})
    if isinstance(rates, dict):
        for material in rates:
            if material == "comment":
                continue
            if material not in {"Si", "SiC", "Diamond", "GaN", "AlGaN"}:
                raise ValueError(
                    f"unknown semiconductor material {material!r} in G_const"
                )
            constant_generation(settings, material)
    else:
        constant_generation(settings, settings.get("material"))


def _validate_defect(device_dict, source):
    if "defect" not in device_dict:
        return
    block = device_dict["defect"]
    path = f"{source}: defect"
    if not isinstance(block, dict):
        raise ValueError(f"{path} must be an object")
    unknown = block.keys() - _DEFECT.keys()
    if unknown:
        raise ValueError(f"{path} has unknown keys {sorted(unknown)}")
    model = block.get("irradiation_model")
    if not isinstance(model, str) or model not in DEFECT_HOSTS:
        raise ValueError(
            f"{path}.irradiation_model must be one of {list(DEFECT_HOSTS)}"
        )
    material = device_dict.get("material")
    if material not in DEFECT_HOSTS[model]:
        raise ValueError(
            f"{path}: {model} is not available for {material!r}, expected {DEFECT_HOSTS[model]}"
        )
    if model == "custom":
        temperature = _nonnegative(
            device_dict.get("temperature"), f"{source}: temperature"
        )
        if temperature == 0:
            raise ValueError(f"{source}: temperature must be positive")
        gap = BAND_STRUCTURE[material]["E_g"].value(T=temperature) / ELEMENTARY_CHARGE_C
        _validate_levels(block, gap, path)
    elif "levels" in block or "density_scale" in block:
        raise ValueError(
            f"{path}.levels and density_scale require irradiation_model='custom'"
        )
    elif "irradiation_flux" not in block:
        raise ValueError(f"{path}.irradiation_flux is required for {model}")
    _nonnegative(block.get("irradiation_flux", 0), f"{path}.irradiation_flux")


def device_json(device_name):
    """The content of the json of a device."""
    path = device_file(device_name)
    with open(path) as f:
        data = json.load(f)
    return validate_device_keys(data, path)


class Detector:
    """
    Description:
    ---------
        A detector: every key of its json is an attribute, with a few more
        that follow from them.
    Parameters:
    ---------
    device_name : string
        name of the device, or the path of its json
    device_dict : dict
        the content of the json as a run recorded it; read from the file
        when not given
    files : dict
        files the device names, made ready for this run, as {name the json
        gives: {"path": absolute path, "sha256": digest of its bytes}};
        file() takes them first
    Modify:
    ---------
        2026/11/13
    """
    # keys of the json read below, set by the update of __dict__
    l_x: float
    l_y: float
    l_z: float
    material: str
    det_model: str
    read_out_contact: list[dict[str, Any]]
    read_ele_num: int
    x_ele_num: int
    y_ele_num: int
    p_x: float
    p_y: float
    bandgap_narrowing: str | None

    def __init__(self, device_name, device_dict=None, files=None):
        path = device_file(device_name)
        # A run hands in the content it recorded; otherwise the file is read.
        # The device keeps a copy of its own: what it was handed stays apart.
        self.device_dict = (
            device_json(device_name) if device_dict is None else validate_device_keys(device_dict, path)
        )
        self.definition_path = path.resolve()
        if any(key in self.device_dict for key in OUTER_EDGE_SECTIONS):
            validate_outer_edge(self.device_dict)
            doping = self.device_dict["doping"]
            doping.update(activated_profiles(doping))
        # Here and not where the file is read: a run may have set a number since.
        write_out_doping(self.device_dict, path)

        # Every key of the json is an attribute of the same name.
        self.__dict__.update(self.device_dict)
        # Not a key of the json: where this run found the files it names.
        self.ready_files = dict(files or {})

        self.direct_edep = "direct_edep" in self.device_dict
        if self.direct_edep and self.device_dict["direct_edep"] is not True:
            raise ValueError(
                f"{path}: direct_edep is {self.device_dict['direct_edep']!r}; "
                "when present, direct_edep must be written as true"
            )
        # Values that sit deeper in the json and are in common use.
        self.voltage: float | None = (
            None if self.direct_edep else float(self.device_dict['bias']['voltage'])
        )
        defect = self.device_dict.get("defect", {})
        self.irradiation_model = defect.get("irradiation_model")
        self.irradiation_flux = defect.get("irradiation_flux", 0)
        self.mesher = (self.device_dict.get('mesh') or {}).get('mesher')

        # What follows from several keys.
        self.det_name = self.device_dict.get('det_name', path.stem)
        self.device = self.det_name
        self.region = self.det_name
        if self.direct_edep:
            self.dimension: int | None = None
        elif 'field_dimension' in self.device_dict:
            self.dimension = self.device_dict['field_dimension']
        else:
            self.dimension = self.device_dict['default_dimension']
        self.bound = {'x':(0, self.l_x), 'y':(0, self.l_y), 'z':(0, self.l_z)}
        self.metal_layers = (
            _metal_layers(
                self.device_dict["metal_layers"], self.l_x, self.l_y, self.l_z, source=path
            )
            if "metal_layers" in self.device_dict else None
        )

        # How the readout electrodes are laid out: one pad unless the json says.
        self.electrodes = self.device_dict.get('electrodes', 'pad')
        if self.direct_edep and self.electrodes != 'pad':
            raise ValueError(
                f"{path}: direct_edep requires electrodes='pad', got {self.electrodes!r}"
            )
        if self.electrodes not in ('pad', 'strip', 'pixel'):
            raise ValueError(
                "`electrodes` must be pad, strip or pixel, not {!r}".format(self.electrodes)
            )
        # Each layout has its own keys in the json, and none of the others.
        own = LAYOUT_KEYS[self.electrodes]
        missing = [key for key in own if key not in self.device_dict]
        foreign = [
            key for key in ('read_ele_num', 'x_ele_num', 'y_ele_num', 'p_x', 'p_y')
            if key in self.device_dict and key not in own
        ]
        if missing or foreign:
            raise ValueError(
                "{}: `electrodes` is {!r}, which takes the keys {}; missing {}, "
                "keys of another layout {}".format(
                    path, self.electrodes, list(own), missing, foreign
                )
            )

        if self.is_strip:
            layout = self.device_dict.get("layout")
            rows = layout.get("rows") if isinstance(layout, dict) else None
            if layout is not None and not rows:
                raise ValueError(f"{path}: multi-row strips require layout.rows")
            if isinstance(layout, dict) and rows:
                parsed_rows = layout_rows(self)
                if (len({row.name for row in parsed_rows}) != len(rows)
                        or any(not isinstance(row.name, str) or not row.name.strip() for row in parsed_rows)):
                    raise ValueError(f"{path}: rows require unique nonempty names")
                if len(self.read_out_contact) != 1 or self.read_out_contact[0].get("y_span", 0):
                    raise ValueError(f"{path}: central strips require one repeated contact within a row")
                counts = [row.readout_strips for row in parsed_rows]
                if any(type(count) is not int or count <= 0 for count in counts) or len(set(counts)) != 1:
                    raise ValueError(f"{path}: layout.rows must share a positive readout_strips count")
                if sum(counts) != self.read_ele_num:
                    raise ValueError(
                        f"{path}: sum of layout.rows readout_strips ({sum(counts)}) != read_ele_num ({self.read_ele_num})"
                    )
                span = (parsed_rows[-1].y_um[1] - parsed_rows[0].y_um[0]) / len(rows)
                for item in parsed_rows:
                    low, high = item.y_um
                    if not 0 <= low < high <= self.l_y or not math.isclose(high - low, span, abs_tol=1e-9, rel_tol=0):
                        raise ValueError(f"{path}: row {item.name!r} must have the common span within the die")
                    # The readout array is centred. Each side must fit independently.
                    width = item.readout_strips + 2 * max(item.field_shaping_left, item.field_shaping_right)
                    if width * self.device_dict["p_x"] > self.l_x:
                        raise ValueError(f"{path}: row {item.name!r} strips exceed l_x={self.l_x} um")
                self.p_y = span
                central = (layout.get("sections") or {}).get("central")
                if not isinstance(central, dict) or "depth_um" not in central or self.dimension != 2:
                    raise ValueError(f"{path}: multi-row strips require a 2D central section with depth_um")
                if not 0 < float(central["depth_um"]) <= self.l_z:
                    raise ValueError(f"{path}: invalid field depth")
                self.x_ele_num = counts[0]
                self.y_ele_num = len(rows)
            else:
                self.p_y = self.l_y
                self.x_ele_num = self.read_ele_num
                self.y_ele_num = 1
        elif self.is_pixel:
            self.read_ele_num = self.x_ele_num * self.y_ele_num
        else:
            self.x_ele_num = 1
            self.y_ele_num = 1
            self.read_ele_num = 1

        raw_mobility_model = self.device_dict.get('mobility_model')
        if self.device_dict.get('material') in RELATIVE_PERMITTIVITY:
            self.mobility_model = Material(
                self.material, mobility_model=raw_mobility_model
            ).mobility_model
        else:
            self.mobility_model = raw_mobility_model
        # The gain layer is on only when the json says so.
        self.has_avalanche = bool(self.device_dict.get('enable_gain', False))
        if self.has_avalanche:
            self.avalanche_model = Material(self.material, avalanche_model=self.device_dict.get('avalanche_model')).avalanche_model
            if self.avalanche_model is None:
                raise ValueError("gain is enabled but {} has no avalanche model".format(self.material))
        else:
            self.avalanche_model = self.device_dict.get('avalanche_model')
        # What a field solve sums the avalanche generation over, equation (7a) of docs/en/core/field.md.
        self.impact_generation = "edge" if self.dimension == 1 else "cell"
        material = self.device_dict.get("material", "")
        self.srh_lifetime = silicon_lifetimes(self.device_dict) if material == "Si" else SRH_LIFETIME.get(material)

        has_bgn_key = "bandgap_narrowing" in self.device_dict
        raw_bgn = self.device_dict.get("bandgap_narrowing")
        known_bgn = {name for models in BANDGAP_NARROWING.values() for name in models}
        if raw_bgn is not None and (not isinstance(raw_bgn, str) or raw_bgn not in known_bgn):
            raise ValueError(
                f"bandgap_narrowing must be null or one of {sorted(known_bgn)}, got {raw_bgn!r}"
            )
        if self.irradiation_model == "Schwandt":
            if has_bgn_key and raw_bgn != "Slotboom":
                raise ValueError(
                    "irradiation_model 'Schwandt' requires bandgap_narrowing='Slotboom' "
                    f"(explicit {raw_bgn!r} is not allowed)"
                )
            effective_bgn: str | None = "Slotboom"
        else:
            effective_bgn = raw_bgn
        if effective_bgn is not None and effective_bgn not in BANDGAP_NARROWING.get(self.material, {}):
            raise ValueError(
                f"bandgap_narrowing {effective_bgn!r} is not supported for material {self.material!r}"
            )
        if effective_bgn == "Slotboom":
            raw_temp = self.device_dict["temperature"]
            if (
                isinstance(raw_temp, bool)
                or not isinstance(raw_temp, (int, float))
                or not math.isfinite(raw_temp)
            ):
                raise ValueError(
                    f"bandgap_narrowing 'Slotboom' requires a finite numeric temperature, got {raw_temp!r}"
                )
            temperature = float(raw_temp)
            if temperature < SLOTBOOM_MIN_TEMPERATURE_K:
                raise ValueError(
                    f"bandgap_narrowing 'Slotboom' requires temperature >= {SLOTBOOM_MIN_TEMPERATURE_K} K "
                    f"(Slotboom 1977 Eq. (1)), got {temperature} K"
                )
        self.bandgap_narrowing = effective_bgn

        if self.electrodes == 'pad':
            self.p_x = self.device_dict['l_x']
            self.p_y = self.device_dict['l_y']

        if self.is_strip:
            self.p_x = self.device_dict['p_x']

        if self.is_pixel:
            self.p_x = self.device_dict["p_x"]
            self.p_y = self.device_dict["p_y"]

    @property
    def is_strip(self):
        return self.electrodes == 'strip'

    @property
    def is_pixel(self):
        return self.electrodes == 'pixel'

    def _readout_area_um2(self):
        if self.is_strip or self.is_pixel:
            return float(self.p_x) * float(self.p_y)
        return float(self.l_x) * float(self.l_y)

    @cached_property
    def capacitance(self):
        """Detector capacitance in pF: capacitance_pF of the json, otherwise
        the parallel-plate value of the readout area over the depletion depth."""
        if "capacitance_pF" in self.device_dict:
            return float(self.device_dict["capacitance_pF"])

        if "3d" in self.det_model.lower():
            return None

        depletion_depth = float(self.device_dict.get("depletion_depth", self.l_z))
        if depletion_depth <= 0:
            raise ValueError("depletion_depth must be positive")

        material = self.device_dict.get("material")
        permittivity = RELATIVE_PERMITTIVITY.get(material) if material is not None else None
        if permittivity is None:
            raise ValueError(
                f"Relative permittivity is unavailable for material {material!r}. "
                "Provide capacitance_pF in the device file."
            )
        area_um2 = self._readout_area_um2()
        capacitance_f = (
            EPSILON_0_F_PER_M
            * permittivity
            * area_um2
            * 1e-12
            / (depletion_depth * 1e-6)
        )
        return capacitance_f * 1e12

    @cached_property
    def material_values(self):
        """The values each material region of a HEMT drift_diffusion_v1
        solve takes from core/model for this device, by material, so that a
        field noting them is out of date when the model gives others."""
        temperature, values = resolve_hemt_material_values(self.device_dict)
        return {material: hemt_region_parameters(temperature, material, values) for material in ("AlGaN", "GaN")}

    def file(self, name):
        """A file the device json names: the one made ready for this run
        under that name, which still has the sha256 it was made ready with,
        else beside the json unless its path is absolute."""
        if (ready := self.ready_files.get(str(name))) is not None:
            path = Path(ready["path"])
            if not path.is_file():
                raise FileNotFoundError(f"Cannot find {path}, made ready for {name} of {self.definition_path}")
            if hashlib.sha256(path.read_bytes()).hexdigest() != ready["sha256"]:
                raise RuntimeError(
                    f"{path}, made ready for {name} of {self.definition_path}, is no longer the file "
                    "it was made ready as: nothing is read from it"
                )
            return path
        path = Path(name).expanduser()
        if not path.is_absolute():
            path = Path(self.definition_path).parent / path
        path = path.resolve()
        if not path.is_file():
            message = f"Cannot find {path}, named by {self.definition_path}"
            if path.suffix == ".msh" and Path(name).name == str(name):
                # A bare name of a mesh no generator makes: the two places it can come from.
                message += (
                    f"; put {name} in {project_root().resolve() / 'components' / 'device'}, "
                    "or give its path in mesh.gmsh_mesh.file"
                )
            raise FileNotFoundError(message)
        return path

    def is_plugin(self):
        """Whether the mesh lies in the lateral x-y plane, as the json's mesh block says."""
        return bool((self.device_dict.get('mesh') or {}).get('plugin', False))

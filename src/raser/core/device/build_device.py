#!/usr/bin/env python3
# -*- encoding: utf-8 -*-

"""
Description:  The detector as its json describes it
@Date       : 2025/11/11
@Author     : Yuhang Tan, Tao Yang, Chenxi Fu
@version    : 3.0
"""

import copy
import json
import math
import os
import shlex
import sys
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Any

from ..model.band_structure import BANDGAP_NARROWING, SLOTBOOM_MIN_TEMPERATURE_K
from ..model.constants import VACUUM_PERMITTIVITY_F_PER_M
from ..model.hemt_material_params import hemt_region_parameters, resolve_hemt_material_values
from ..model.material import Material, RELATIVE_PERMITTIVITY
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


def _metal_layers(raw, lx, ly, lz) -> dict[str, tuple[MetalLayer, ...]]:
    if not isinstance(raw, dict) or raw.keys() - {"front", "back"}:
        raise ValueError("metal_layers must be an object with front and/or back lists")
    names = set()
    faces = {}
    for side, z, sign in (("front", 0.0, -1), ("back", lz, 1)):
        entries = raw.get(side, [])
        if not isinstance(entries, list):
            raise ValueError(f"metal_layers.{side} must be a list")
        layers = []
        for entry in entries:
            if not isinstance(entry, dict) or set(entry) != {"name", "material", "size", "offset"}:
                raise ValueError(f"metal_layers.{side} entries require name, material, size and offset")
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


def device_file(device_name):
    """The json of a device: a path (supports.paths.is_path_input), the file
    it names or the device.json of the folder it names, or a bare name.
    For a name, in the project RASER_PROJECT_PATH chooses first: its
    device.json when that is the device of the name, else its
    components/device/<name>.json. Then the device.json of the project of
    that name (supports.paths.project_of), else the device the experiments
    of that project name, else the device of that name in the components.
    A folder of the name in the current folder is not a path: it is the
    last place project_of looks."""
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
    for config in sorted(project.glob("*/config.json")):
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


def validate_device_keys(settings):
    if "U_const" in settings:
        raise ValueError('Replace "U_const" with "G_const" using the opposite sign.')
    rates = settings.get("G_const", {})
    if isinstance(rates, dict):
        for material in rates:
            if material not in {"Si", "SiC", "Diamond", "GaN", "AlGaN"}:
                raise ValueError(
                    f"unknown semiconductor material {material!r} in G_const"
                )
            constant_generation(settings, material)
    else:
        constant_generation(settings, settings.get("material"))


def device_json(device_name):
    """The content of the json of a device."""
    with open(device_file(device_name)) as f:
        content = json.load(f)
    validate_device_keys(content)
    return content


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

    def __init__(self, device_name, device_dict=None):
        path = device_file(device_name)
        # A run hands in the content it recorded; otherwise the file is read.
        # The device keeps a copy of its own: what it was handed stays apart.
        if device_dict is None:
            device_dict = device_json(device_name)
        else:
            validate_device_keys(device_dict)
        self.device_dict = copy.deepcopy(device_dict)
        self.definition_path = path.resolve()

        # Every key of the json is an attribute of the same name.
        self.__dict__.update(self.device_dict)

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
        if "irradiation" in self.device_dict:
            self.irradiation_model = self.device_dict['irradiation']['irradiation_model']
            self.irradiation_flux = self.device_dict['irradiation']['irradiation_flux']
        else:
            self.irradiation_model = None
            self.irradiation_flux = 0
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
            _metal_layers(self.device_dict["metal_layers"], self.l_x, self.l_y, self.l_z)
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
            self.p_y = self.device_dict['l_y']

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
        permittivity = RELATIVE_PERMITTIVITY.get(material)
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
        """A file the device json names, beside the json unless its path is absolute."""
        path = Path(name).expanduser()
        if not path.is_absolute():
            path = Path(self.definition_path).parent / path
        path = path.resolve()
        if not path.is_file():
            message = f"Cannot find {path}, named by {self.definition_path}"
            # A Gmsh mesh is made by the script of the same name beside it, when there is one.
            script = path.with_suffix(".py") if path.suffix == ".msh" else None
            if script is not None and script.is_file():
                message += f"; it is made by {script}: run `python {shlex.quote(str(script))}` first"
            raise FileNotFoundError(message)
        return path

    def is_plugin(self):
        """Whether the mesh lies in the lateral x-y plane, as the json's mesh block says."""
        return bool((self.device_dict.get('mesh') or {}).get('plugin', False))

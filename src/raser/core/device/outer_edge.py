"""Single-pad outer-edge sections shared by the mesh writer and field reader."""

from __future__ import annotations

import math
from collections import Counter
from pathlib import Path
from typing import Any

MEASUREMENT_MODES = ("cv", "iv", "beam")
PORT_NAMES = ("bias_ring", "guard_ring", "back", "channel_stop")
PORT_KEYS = ("dc", "signal", "provenance")
LATERAL_SPACING_KEYS = ("core_um", "edge_fine_um", "guard_ring_um", "outer_um")
DC_STATES = ("bias", "ground", "ammeter_ground", "floating", "unconnected")
SIGNAL_STATES = ("readout", "ground", "floating", "unconnected")
PROFILE_TERMS = {
    "Donors": ("front", "jte", "guard_ring"),
    "Acceptors": ("bulk", "gain", "p_stop", "channel_stop", "back"),
}


def finite_number(value: Any, label: str, *, positive: bool = False, nonnegative: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a finite number, got {value!r}")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{label} must be finite, got {value!r}")
    if positive and number <= 0.0:
        raise ValueError(f"{label} must be positive, got {number}")
    if nonnegative and number < 0.0:
        raise ValueError(f"{label} must be non-negative, got {number}")
    return number


def _interval(value: Any, label: str) -> tuple[float, float]:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ValueError(f"{label} must be a [inner_um, outer_um] pair, got {value!r}")
    low = finite_number(value[0], f"{label}[0]", nonnegative=True)
    high = finite_number(value[1], f"{label}[1]", positive=True)
    if not low < high:
        raise ValueError(f"{label} must satisfy inner < outer, got [{low}, {high}]")
    return (low, high)


def _nonempty_str(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a non-empty string, got {value!r}")
    return value.strip()


def activated_profiles(doping: dict[str, Any]) -> dict[str, str]:
    """Sum the supplied concentrations [cm^-3] in DEVSIM coordinates [cm]."""
    profiles = doping.get("profiles_cm3")
    if not isinstance(profiles, dict):
        raise ValueError("doping.profiles_cm3 is required")
    _nonempty_str(doping.get("provenance"), "doping.provenance")
    totals = {}
    for species, names in PROFILE_TERMS.items():
        terms = [_nonempty_str(profiles.get(name), f"profiles_cm3.{name}") for name in names]
        totals[species] = " + ".join(f"({term})" for term in terms)
        if species in doping and doping[species] != totals[species]:
            raise ValueError(f"doping.{species} conflicts with the activated profiles")
    if set(profiles) != set().union(*PROFILE_TERMS.values()) or set(doping) - {
        "profiles_cm3", "provenance", *totals
    }:
        raise ValueError("unexpected outer-edge doping term")
    return totals


def mesh_geometry(definition: dict[str, Any]) -> dict[str, Any]:
    """Validate just the dimensions and divisions used to construct the mesh."""
    det_name = _nonempty_str(definition.get("det_name"), "det_name")
    section = definition.get("outer_edge_section")
    if not isinstance(section, dict):
        raise ValueError(f"{det_name}: outer_edge_section mapping is required")

    active_um = finite_number(section.get("active_thickness_um"), "outer_edge_section.active_thickness_um", positive=True)
    nominal_um = finite_number(section.get("nominal_silicon_thickness_um"), "outer_edge_section.nominal_silicon_thickness_um", positive=True)
    buried_ox_um = finite_number(section.get("buried_oxide_thickness_um"), "outer_edge_section.buried_oxide_thickness_um", positive=True)
    support_um = finite_number(section.get("support_wafer_thickness_um"), "outer_edge_section.support_wafer_thickness_um", positive=True)
    if active_um > nominal_um:
        raise ValueError(
            f"{det_name}: active_thickness_um ({active_um}) cannot exceed nominal_silicon_thickness_um ({nominal_um})"
        )

    l_z = finite_number(definition.get("l_z"), "l_z", positive=True)
    if not math.isclose(l_z, active_um, rel_tol=0.0, abs_tol=1e-9):
        raise ValueError(f"{det_name}: l_z ({l_z} um) must match outer_edge_section.active_thickness_um ({active_um} um)")

    r_open = finite_number(section.get("optical_opening_radius_um"), "outer_edge_section.optical_opening_radius_um", nonnegative=True)
    bias_in, bias_out = _interval(section.get("bias_ring_contact_um"), "outer_edge_section.bias_ring_contact_um")
    gain_hw = finite_number(section.get("gain_half_width_um"), "outer_edge_section.gain_half_width_um", positive=True)
    jte_out = finite_number(section.get("jte_outer_um"), "outer_edge_section.jte_outer_um", positive=True)
    active_hw = finite_number(section.get("active_half_width_um"), "outer_edge_section.active_half_width_um", positive=True)
    pstop_center = finite_number(section.get("p_stop_center_um"), "outer_edge_section.p_stop_center_um", positive=True)
    pstop_width = finite_number(section.get("p_stop_width_um"), "outer_edge_section.p_stop_width_um", positive=True)
    pstop_in = pstop_center - pstop_width / 2.0
    pstop_out = pstop_center + pstop_width / 2.0
    gr_imp_in, gr_imp_out = _interval(section.get("guard_ring_implant_um"), "outer_edge_section.guard_ring_implant_um")
    gr_cnt_in, gr_cnt_out = _interval(section.get("guard_ring_contact_um"), "outer_edge_section.guard_ring_contact_um")
    cs_imp_in, cs_imp_out = _interval(section.get("channel_stop_implant_um"), "outer_edge_section.channel_stop_implant_um")
    if "channel_stop_contact_um" not in section:
        raise ValueError("specify channel_stop_contact_um or null")
    raw_cs_cnt = section["channel_stop_contact_um"]
    cs_cnt = None if raw_cs_cnt is None else _interval(raw_cs_cnt, "outer_edge_section.channel_stop_contact_um")
    cut_edge_um = finite_number(section.get("cut_edge_um"), "outer_edge_section.cut_edge_um", positive=True)
    if active_hw >= cut_edge_um:
        raise ValueError(f"{det_name}: active_half_width_um ({active_hw}) must be less than cut_edge_um ({cut_edge_um})")

    l_x = finite_number(definition.get("l_x"), "l_x", positive=True)
    if not math.isclose(l_x, cut_edge_um, rel_tol=0.0, abs_tol=1e-9):
        raise ValueError(f"{det_name}: l_x ({l_x} um) must match outer_edge_section.cut_edge_um ({cut_edge_um} um)")

    # Radial ordering from pad center (0) to mechanical cut edge (cut_edge_um).
    if not (r_open <= bias_in < bias_out <= jte_out):
        raise ValueError(
            f"{det_name}: require optical_opening_radius_um ({r_open}) <= bias_ring_contact_um "
            f"([{bias_in}, {bias_out}]) <= jte_outer_um ({jte_out})"
        )
    if not (r_open < gain_hw < jte_out < pstop_in < pstop_center < pstop_out < gr_imp_in):
        raise ValueError(
            f"{det_name}: require ordered radial zones optical_opening ({r_open}) < gain ({gain_hw}) "
            f"< jte_outer ({jte_out}) < p_stop ([{pstop_in}, {pstop_out}]) < guard_ring_implant ({gr_imp_in})"
        )
    if not (gr_imp_in <= gr_cnt_in < gr_cnt_out <= gr_imp_out < cs_imp_in < cs_imp_out <= cut_edge_um):
        raise ValueError(
            f"{det_name}: require ordered outer zones guard_ring_contact ([{gr_cnt_in}, {gr_cnt_out}]) "
            f"inside guard_ring_implant ([{gr_imp_in}, {gr_imp_out}]) < channel_stop_implant "
            f"([{cs_imp_in}, {cs_imp_out}]) <= cut_edge_um ({cut_edge_um})"
        )
    if cs_cnt is not None and not (cs_imp_in <= cs_cnt[0] < cs_cnt[1] <= cs_imp_out):
        raise ValueError(
            f"{det_name}: channel_stop_contact_um ({list(cs_cnt)}) must lie within "
            f"channel_stop_implant_um ([{cs_imp_in}, {cs_imp_out}])"
        )

    raw_breaks = section.get("mesh_depth_breaks_um")
    raw_dspacing = section.get("mesh_depth_spacing_um")
    if not isinstance(raw_breaks, list) or not raw_breaks:
        raise ValueError(f"{det_name}: outer_edge_section.mesh_depth_breaks_um must be a non-empty list")
    if not isinstance(raw_dspacing, list):
        raise ValueError(f"{det_name}: outer_edge_section.mesh_depth_spacing_um must be a list")
    depth_breaks = [finite_number(v, f"mesh_depth_breaks_um[{i}]", positive=True) for i, v in enumerate(raw_breaks)]
    depths = [0.0, *depth_breaks, active_um]
    if any(a >= b for a, b in zip(depths[:-1], depths[1:], strict=True)):
        raise ValueError(f"{det_name}: mesh_depth_breaks_um must be strictly increasing inside (0, {active_um})")
    depth_spacing = [finite_number(v, f"mesh_depth_spacing_um[{i}]", positive=True) for i, v in enumerate(raw_dspacing)]
    if len(depth_spacing) != len(depths) - 1:
        raise ValueError(
            f"{det_name}: mesh_depth_spacing_um needs {len(depths) - 1} positive entries, got {len(depth_spacing)}"
        )

    raw_lspacing = section.get("mesh_lateral_spacing_um")
    if not isinstance(raw_lspacing, dict):
        raise ValueError(f"{det_name}: outer_edge_section.mesh_lateral_spacing_um mapping is required")
    lateral_spacing = {
        key: finite_number(raw_lspacing.get(key), f"mesh_lateral_spacing_um.{key}", positive=True)
        for key in LATERAL_SPACING_KEYS
    }

    return {
        "det_name": det_name,
        "active_thickness_um": active_um,
        "nominal_silicon_thickness_um": nominal_um,
        "buried_oxide_thickness_um": buried_ox_um,
        "support_wafer_thickness_um": support_um,
        "optical_opening_radius_um": r_open,
        "bias_ring_contact_um": (bias_in, bias_out),
        "gain_half_width_um": gain_hw,
        "jte_outer_um": jte_out,
        "active_half_width_um": active_hw,
        "p_stop_interval_um": (pstop_in, pstop_out),
        "p_stop_center_um": pstop_center,
        "guard_ring_implant_um": (gr_imp_in, gr_imp_out),
        "guard_ring_contact_um": (gr_cnt_in, gr_cnt_out),
        "channel_stop_implant_um": (cs_imp_in, cs_imp_out),
        "channel_stop_contact_um": cs_cnt,
        "cut_edge_um": cut_edge_um,
        "depths_um": depths,
        "depth_spacing_um": depth_spacing,
        "lateral_spacing_um": lateral_spacing,
    }


def validate_outer_edge(definition: dict[str, Any]) -> dict[str, Any]:
    """Validate explicit outer-edge geometry, process, and port wiring.

    Raises ValueError when any caller-supplied geometry, doping, contact, or
    measurement-mode boundary condition is missing, out of order, or
    inconsistent with ``mesh.gmsh_mesh``, ``bias``, or ``read_out_contact``.
    """
    det_name = _nonempty_str(definition.get("det_name"), "det_name")
    if definition.get("material") != "Si":
        raise ValueError(f"{det_name}: material must be 'Si', got {definition.get('material')!r}")
    dimension = definition.get("field_dimension", definition.get("default_dimension"))
    if dimension != 2:
        raise ValueError(f"{det_name}: outer-edge section requires 2D field_dimension, got {dimension!r}")
    if definition.get("mesh", {}).get("plugin"):
        raise ValueError("outer-edge mesh axes must be depth and lateral position")

    doping = definition.get("doping")
    if not isinstance(doping, dict):
        raise ValueError(f"{det_name}: explicit doping mapping is required")
    activated_profiles(doping)
    for key in ("temperature", "l_y", "area_factor"):
        finite_number(definition.get(key), key, positive=True)
    _nonempty_str(definition.get("mobility_model"), "mobility_model")
    if not isinstance(definition.get("enable_gain"), bool):
        raise ValueError("enable_gain must explicitly select the avalanche calculation")
    if definition["enable_gain"]:
        _nonempty_str(definition.get("avalanche_model"), "avalanche_model")

    geometry = mesh_geometry(definition)
    active_um = geometry["active_thickness_um"]
    cs_cnt = geometry["channel_stop_contact_um"]

    # Explicit boundary conditions and IV / CV / beam wiring checks.
    bc = definition.get("boundary_conditions")
    if not isinstance(bc, dict):
        raise ValueError(f"{det_name}: boundary_conditions mapping is required")
    mode = bc.get("measurement_mode")
    if mode not in MEASUREMENT_MODES:
        raise ValueError(f"{det_name}: measurement_mode must be one of {MEASUREMENT_MODES}, got {mode!r}")
    polarity = _nonempty_str(bc.get("polarity_convention"), "boundary_conditions.polarity_convention")
    back_model = _nonempty_str(bc.get("back_contact_model"), "boundary_conditions.back_contact_model")

    cut_edge_bc = bc.get("cut_edge")
    if not isinstance(cut_edge_bc, dict):
        raise ValueError(f"{det_name}: boundary_conditions.cut_edge mapping is required")
    if cut_edge_bc.get("potential_bc") == "dirichlet":
        _nonempty_str(cut_edge_bc.get("conductor_justification"), "cut_edge.conductor_justification")
    cut_keys = {"potential_bc", "carrier_flux_bc"}
    if cut_edge_bc.get("carrier_flux_bc") == "surface_recombination":
        cut_keys.update(("model", "surface_recombination_velocity_cm_s"))
        if cut_edge_bc.get("model") != "symmetric_midgap_srh":
            raise ValueError("select symmetric_midgap_srh or insulating carrier flux")
        finite_number(cut_edge_bc.get("surface_recombination_velocity_cm_s"),
                      "surface_recombination_velocity_cm_s", nonnegative=True)
    elif cut_edge_bc.get("carrier_flux_bc") != "insulating":
        raise ValueError("expected insulating or surface_recombination carrier flux")
    if cut_edge_bc.get("potential_bc") != "neumann" or set(cut_edge_bc) != cut_keys:
        raise ValueError("cut_edge requires neumann potential and explicit carrier flux")
    passiv_bc = bc.get("front_passivation")
    if not isinstance(passiv_bc, dict) or set(passiv_bc) != {"model", "fixed_interface_charge_cm2"}:
        raise ValueError("front_passivation requires model and fixed_interface_charge_cm2")
    density = finite_number(passiv_bc["fixed_interface_charge_cm2"], "fixed_interface_charge_cm2")
    if passiv_bc["model"] != "fixed_charge" and (
        passiv_bc["model"] != "insulating_neumann" or density != 0
    ):
        raise ValueError("select fixed_charge or insulating_neumann with zero fixed_interface_charge_cm2")
    if polarity != "back_negative_front_ground" or back_model != "planar_effective_active_45um" or active_um != 45:
        raise ValueError("expected a negative backside bias and planar_effective_active_45um")
    if not isinstance(definition.get("bias"), dict):
        raise ValueError("bias must be a mapping")
    if finite_number(definition["bias"].get("voltage"), "bias.voltage") > 0:
        raise ValueError("bias.voltage must be nonpositive")

    ports = bc.get("ports")
    if not isinstance(ports, dict) or set(ports) != set(PORT_NAMES):
        raise ValueError(f"{det_name}: boundary_conditions.ports must declare exactly {PORT_NAMES}")
    validated_ports: dict[str, dict[str, str]] = {}
    for pname in PORT_NAMES:
        entry = ports[pname]
        if not isinstance(entry, dict):
            raise ValueError(f"{det_name}: boundary_conditions.ports.{pname} must be a mapping")
        dc_state = entry.get("dc")
        sig_state = entry.get("signal")
        if dc_state not in DC_STATES:
            raise ValueError(f"{det_name}: ports.{pname}.dc must be one of {DC_STATES}, got {dc_state!r}")
        if sig_state not in SIGNAL_STATES:
            raise ValueError(f"{det_name}: ports.{pname}.signal must be one of {SIGNAL_STATES}, got {sig_state!r}")
        prov = _nonempty_str(entry.get("provenance"), f"boundary_conditions.ports.{pname}.provenance")
        if (dc_state == "unconnected") != (sig_state == "unconnected"):
            raise ValueError(
                f"{det_name}: ports.{pname} cannot mix 'unconnected' with active state (dc={dc_state!r}, signal={sig_state!r})"
            )
        validated_ports[pname] = {"dc": dc_state, "signal": sig_state, "provenance": prov}

    states = {name: (port["dc"], port["signal"]) for name, port in validated_ports.items()}
    passive = {(s, s) for s in ("unconnected", "floating", "ground")}
    if mode == "cv" and states["guard_ring"] != ("ground", "ground"):
        raise ValueError(f"{det_name}: CV mode requires a grounded guard_ring in DC and signal")
    if mode == "beam" and states["guard_ring"] not in passive:
        raise ValueError("beam mode guard_ring must be grounded, floating or unconnected")
    if states["back"] != ("bias", "ground"):
        raise ValueError("back requires DC bias and signal ground")
    if mode != "iv" and states["bias_ring"] != ("ground", "readout"):
        raise ValueError("bias_ring requires a DC reference and signal readout")
    if mode == "iv":
        for name, signal in (("guard_ring", "ground"), ("bias_ring", "readout")):
            if states[name] not in {(dc, signal) for dc in ("ground", "ammeter_ground")}:
                raise ValueError(f"IV mode requires an active DC channel on {name} and signal {signal}")
    if states["channel_stop"] not in passive:
        raise ValueError("channel_stop must be grounded, floating or unconnected")
    if "floating_contacts" in definition or "contact_aliases" in definition.get("mesh", {}):
        raise ValueError("outer-edge ports must be specified only in boundary_conditions.ports")

    # Verify consistency with mesh.gmsh_mesh, bias, and read_out_contact.
    mesh = definition.get("mesh", {}).get("gmsh_mesh")
    if not isinstance(mesh, dict):
        raise ValueError(f"{det_name}: mesh.gmsh_mesh block is required")
    regions = mesh.get("region", [])
    if regions != [{"region": det_name, "gmsh_name": "silicon", "material": "Silicon"}]:
        raise ValueError(f"{det_name}: mesh.gmsh_mesh.region must bind gmsh_name 'silicon' to region '{det_name}'")
    _nonempty_str(mesh.get("file"), "mesh.gmsh_mesh.file")
    contacts = mesh.get("contact", [])
    contact_map: dict[str, dict[str, Any]] = {}
    for contact in contacts:
        cname = _nonempty_str(contact.get("name"), "mesh.gmsh_mesh.contact.name")
        if cname in contact_map:
            raise ValueError(f"{det_name}: duplicate contact {cname!r} in mesh.gmsh_mesh.contact")
        if contact.get("material") != "metal":
            raise ValueError(f"{cname} requires a metal contact")
        if contact.get("region") != det_name:
            raise ValueError(f"{det_name}: contact {cname!r} must lie on region '{det_name}'")
        if contact.get("gmsh_name") != cname:
            raise ValueError(f"{det_name}: contact {cname!r} must match gmsh_name {cname!r}")
        contact_map[cname] = contact

    expected_contacts = {name for name, spec in validated_ports.items() if spec["dc"] != "unconnected"}
    actual_contacts = set(contact_map)
    if actual_contacts != expected_contacts:
        raise ValueError(
            f"{det_name}: mesh.gmsh_mesh.contact names {sorted(actual_contacts)} do not match "
            f"connected ports {sorted(expected_contacts)} for measurement_mode={mode!r}"
        )

    if validated_ports["channel_stop"]["dc"] != "unconnected" and cs_cnt is None:
        raise ValueError(f"{det_name}: connected channel_stop requires outer_edge_section.channel_stop_contact_um")
    if validated_ports["channel_stop"]["dc"] == "unconnected" and cs_cnt is not None:
        raise ValueError(
            f"{det_name}: unconnected channel_stop must set outer_edge_section.channel_stop_contact_um to null"
        )

    bias_ports = [name for name, spec in validated_ports.items() if spec["dc"] == "bias"]
    if len(bias_ports) != 1:
        raise ValueError(f"{det_name}: exactly one port must carry dc='bias', got {bias_ports}")
    bias_cfg = definition.get("bias")
    if not isinstance(bias_cfg, dict) or bias_cfg.get("electrode") != bias_ports[0]:
        raise ValueError(
            f"{det_name}: bias.electrode ({None if not isinstance(bias_cfg, dict) else bias_cfg.get('electrode')!r}) "
            f"must match the dc='bias' port {bias_ports[0]!r}"
        )

    readout_ports = sorted(name for name, spec in validated_ports.items() if spec["signal"] == "readout")
    declared_readout = sorted(
        _nonempty_str(entry.get("name"), "read_out_contact.name")
        for entry in definition.get("read_out_contact", [])
    )
    if declared_readout != readout_ports:
        raise ValueError(
            f"{det_name}: read_out_contact {declared_readout} must match signal='readout' ports {readout_ports}"
        )

    return {
        "measurement_mode": mode,
        "polarity_convention": polarity,
        "back_contact_model": back_model,
        **geometry,
        "ports": validated_ports,
        "connected_contacts": sorted(expected_contacts),
        "cut_edge_bc": cut_edge_bc,
        "front_passivation_bc": passiv_bc,
    }


def lateral_marks(spec: dict[str, Any]) -> list[float]:
    """Front subdivisions shared by mesh generation and import."""
    return sorted({
        0.0,
        spec["optical_opening_radius_um"],
        *spec["bias_ring_contact_um"],
        spec["gain_half_width_um"],
        spec["jte_outer_um"],
        *spec["p_stop_interval_um"],
        spec["p_stop_center_um"],
        spec["active_half_width_um"],
        *spec["guard_ring_implant_um"],
        *spec["guard_ring_contact_um"],
        *spec["channel_stop_implant_um"],
        *(spec["channel_stop_contact_um"] or ()),
        spec["cut_edge_um"],
    })


def classify_top_segment(mid_um: float, spec: dict[str, Any]) -> str:
    """Assign each top-surface sub-interval to its unique 1D physical group."""
    r_open = spec["optical_opening_radius_um"]
    bias_in, bias_out = spec["bias_ring_contact_um"]
    gr_in, gr_out = spec["guard_ring_contact_um"]
    cs_cnt = spec["channel_stop_contact_um"]
    cs_imp_in, cs_imp_out = spec["channel_stop_implant_um"]
    cs_in, cs_out = cs_cnt if cs_cnt is not None else (cs_imp_in, cs_imp_out)

    if bias_in < mid_um < bias_out:
        return "bias_ring"
    if gr_in < mid_um < gr_out:
        return "guard_ring"
    if cs_in < mid_um < cs_out:
        return "channel_stop"
    if mid_um < bias_in:
        return "optical_window" if mid_um < r_open else "passivation_core"
    if bias_out < mid_um < gr_in:
        return "passivation_inner"
    if gr_out < mid_um < cs_in:
        return "passivation_outer"
    return "passivation_edge"


def audit_msh(msh_path: str | Path, definition: dict[str, Any]) -> dict[str, Any]:
    """Independently parse a MSH 2.2 file and verify physical groups, area, and perimeter."""
    spec = validate_outer_edge(definition)
    lines = Path(msh_path).read_text(encoding="utf-8").splitlines()

    if lines[:2] != ["$MeshFormat", "2.2 0 8"]:
        raise ValueError("expected an ASCII MSH 2.2 mesh")
    physical_names: dict[tuple[int, int], str] = {}
    nodes: dict[int, tuple[float, float]] = {}
    edges_by_group: dict[str, list[tuple[int, int]]] = {}
    triangles_by_group: dict[str, list[tuple[int, int, int]]] = {}

    index = 0
    total_lines = len(lines)
    while index < total_lines:
        token = lines[index].strip()
        if token == "$PhysicalNames":
            count = int(lines[index + 1].strip())
            for offset in range(count):
                parts = lines[index + 2 + offset].strip().split(maxsplit=2)
                dim = int(parts[0])
                tag = int(parts[1])
                name = parts[2].strip('"')
                physical_names[dim, tag] = name
            index += count + 3
        elif token == "$Nodes":
            count = int(lines[index + 1].strip())
            for offset in range(count):
                parts = lines[index + 2 + offset].split()
                node = int(parts[0])
                if node in nodes or float(parts[3]) != 0 or not all(math.isfinite(float(v)) for v in parts[1:3]):
                    raise ValueError(f"invalid 2D node {node}")
                nodes[node] = (float(parts[1]), float(parts[2]))
            index += count + 3
        elif token == "$Elements":
            count = int(lines[index + 1].strip())
            for offset in range(count):
                values = [int(v) for v in lines[index + 2 + offset].split()]
                elem_type = values[1]
                n_tags = values[2]
                phys_tag = values[3]
                elem_nodes = values[3 + n_tags :]
                if elem_type not in (1, 2) or (elem_type, phys_tag) not in physical_names:
                    raise ValueError("expected labelled line or triangle")
                group_name = physical_names[elem_type, phys_tag]
                if elem_type == 1:
                    edges_by_group.setdefault(group_name, []).append((elem_nodes[0], elem_nodes[1]))
                elif elem_type == 2:
                    triangles_by_group.setdefault(group_name, []).append(
                        (elem_nodes[0], elem_nodes[1], elem_nodes[2])
                    )
            index += count + 3
        else:
            index += 1

    if not nodes or set(triangles_by_group) != {"silicon"}:
        raise ValueError(f"{msh_path}: missing nodes or 2D 'silicon' physical group")

    z_um = [coord[0] * 1e4 for coord in nodes.values()]
    r_um = [coord[1] * 1e4 for coord in nodes.values()]
    z_min, z_max = min(z_um), max(z_um)
    r_min, r_max = min(r_um), max(r_um)

    depth, cut = spec["active_thickness_um"], spec["cut_edge_um"]
    if any(abs(v - ref) > 1e-7 for v, ref in zip(
        (z_min, z_max, r_min, r_max), (0, depth, 0, cut), strict=True
    )):
        raise ValueError("mesh bounds differ from the half-section")
    incidence: Counter[tuple[int, int]] = Counter()
    total_area_um2 = 0.0
    min_tri_area_um2 = math.inf
    for n0, n1, n2 in triangles_by_group["silicon"]:
        for a, b in ((n0, n1), (n1, n2), (n2, n0)):
            incidence[min(a, b), max(a, b)] += 1
        x0, y0 = nodes[n0][0] * 1e4, nodes[n0][1] * 1e4
        x1, y1 = nodes[n1][0] * 1e4, nodes[n1][1] * 1e4
        x2, y2 = nodes[n2][0] * 1e4, nodes[n2][1] * 1e4
        area = 0.5 * abs((x1 - x0) * (y2 - y0) - (x2 - x0) * (y1 - y0))
        if area <= 0.0:
            raise ValueError(f"{msh_path}: degenerate triangle {(n0, n1, n2)}")
        total_area_um2 += area
        if area < min_tri_area_um2:
            min_tri_area_um2 = area

    expected_area_um2 = spec["active_thickness_um"] * spec["cut_edge_um"]
    if not math.isclose(total_area_um2, expected_area_um2, rel_tol=1e-9, abs_tol=1e-6):
        raise ValueError(
            f"{msh_path}: silicon area {total_area_um2:.6f} um^2 != expected {expected_area_um2:.6f} um^2"
        )

    seen_edges: set[tuple[int, int]] = set()
    boundary_summary: dict[str, dict[str, Any]] = {}
    total_perimeter_um = 0.0
    for name, segs in sorted(edges_by_group.items()):
        length_um = 0.0
        zs: list[float] = []
        rs: list[float] = []
        for a, b in segs:
            key = (a, b) if a < b else (b, a)
            if key in seen_edges:
                raise ValueError(f"{msh_path}: overlapping 1D boundary edge {key} in group '{name}'")
            seen_edges.add(key)
            za, ra = nodes[a][0] * 1e4, nodes[a][1] * 1e4
            zb, rb = nodes[b][0] * 1e4, nodes[b][1] * 1e4
            if abs(za) < 1e-7 and abs(zb) < 1e-7:
                expected = classify_top_segment((ra + rb) / 2, spec)
            elif abs(za - depth) < 1e-7 and abs(zb - depth) < 1e-7:
                expected = "back"
            elif abs(ra) < 1e-7 and abs(rb) < 1e-7:
                expected = "symmetry_axis"
            elif abs(ra - cut) < 1e-7 and abs(rb - cut) < 1e-7:
                expected = "cut_edge"
            else:
                raise ValueError(f"interior boundary segment {key}")
            if name != expected:
                raise ValueError(f"misplaced {name} segment {key}, expected {expected}")
            length_um += math.hypot(zb - za, rb - ra)
            zs.extend((za, zb))
            rs.extend((ra, rb))
        total_perimeter_um += length_um
        boundary_summary[name] = {
            "segments": len(segs),
            "length_um": length_um,
            "depth_range_um": [min(zs), max(zs)],
            "lateral_range_um": [min(rs), max(rs)],
        }

    if any(count > 2 for count in incidence.values()) or seen_edges != {
        pair for pair, count in incidence.items() if count == 1
    }:
        raise ValueError("triangle exterior differs from the marked boundary")
    exterior = {node for edge in seen_edges for node in edge}
    front = [nodes[n][1] * 1e4 for n in exterior if nodes[n][0] == 0]
    axis = [nodes[n][0] * 1e4 for n in exterior if nodes[n][1] == 0]
    for positions, marks, label in (
        (front, lateral_marks(spec), "front"),
        (axis, spec["depths_um"], "depth"),
    ):
        for mark in marks:
            if not any(abs(coord - mark) <= 1e-7 for coord in positions):
                raise ValueError(f"missing {label} mesh division at {mark} um")
    for name in ("bias_ring", "guard_ring", "channel_stop"):
        interval = spec[f"{name}_contact_um"]
        if interval is None:
            interval = spec["channel_stop_implant_um"]
        summary = boundary_summary.get(name)
        if summary is None or any(
            abs(a - b) > 1e-7 for a, b in zip(summary["lateral_range_um"], interval, strict=True)
        ) or abs(summary["length_um"] - (interval[1] - interval[0])) > 1e-7:
            raise ValueError(f"wrong contact interval for {name}")

    expected_perimeter_um = 2.0 * (spec["active_thickness_um"] + spec["cut_edge_um"])
    if not math.isclose(total_perimeter_um, expected_perimeter_um, rel_tol=1e-9, abs_tol=1e-6):
        raise ValueError(
            f"{msh_path}: boundary perimeter {total_perimeter_um:.6f} um != expected {expected_perimeter_um:.6f} um"
        )

    missing_contacts = [c for c in spec["connected_contacts"] if c not in boundary_summary]
    if missing_contacts:
        raise ValueError(f"{msh_path}: declared DEVSIM contacts missing from MSH 1D groups: {missing_contacts}")

    return {
        "msh_path": str(Path(msh_path).resolve()),
        "det_name": spec["det_name"],
        "measurement_mode": spec["measurement_mode"],
        "nodes": len(nodes),
        "triangles": len(triangles_by_group["silicon"]),
        "min_triangle_area_um2": min_tri_area_um2,
        "total_area_um2": total_area_um2,
        "expected_area_um2": expected_area_um2,
        "depth_bounds_um": [z_min, z_max],
        "lateral_bounds_um": [r_min, r_max],
        "total_perimeter_um": total_perimeter_um,
        "expected_perimeter_um": expected_perimeter_um,
        "connected_contacts": spec["connected_contacts"],
        "boundaries": boundary_summary,
    }

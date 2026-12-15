"""CNM Run 9088 S1M-2 (W5 LGA33) outer-edge cross-section, ports, and Gmsh mesh.

Generates a 2D radial half-section in DEVSIM ``(depth, lateral)`` coordinates
[cm], spanning active silicon depth ``[0, active_thickness_um]`` and lateral
position ``[0, cut_edge_um]`` from pad center to the mechanical cut edge.

Provenance of published W5 LGA33 quantities (C. Allaire et al.,
arXiv:1804.00622v3):
- Nominal SOI active silicon thickness: 50 um; buried oxide: 1 um; support
  wafer: 300 um (Sec. 2.1, p. 3, Fig. 1).
- Measured effective active thickness: 45 um, derived from C = 3.9 pF with
  epsilon_r = 11.7 and A = 1.3 x 1.3 mm^2 (Sec. 2.1, pp. 3-4; Table 1, p. 7).
- High-resistivity p-type bulk resistivity: 12 kOhm*cm (Sec. 2.1, p. 3).
- Gain-layer boron nominal implant dose: 1.9e13 cm^-2 ("M", Sec. 2.1, p. 4;
  Table 1, p. 7).
- Multiplication area: 1.0 x 1.0 mm^2 (half-width 500 um); active area:
  1.3 x 1.3 mm^2 (half-width 650 um, Sec. 2.1, p. 3).
- CV measurement: grounded guard ring, C = 3.9 pF, depletion < 50 V (Sec. 2.1,
  p. 4; Table 1, p. 7).
- IV measurement: separate Bias Ring and Guard Ring curves, knee 35 V, strong
  gain onset ~150 V, V_BD ~ 250 V (Sec. 2.1, p. 4, Fig. 2).
- Beam test: 120 GeV pions, ~25 C, UCSC board #1 (4700 Ohm +-10%, 2.2 mV
  noise), 220 V and 40 mV threshold plateau (98.6 +- 0.1)%, 99.9% width 898 um,
  50% width 958 um (Secs. 2.2, 2.4, 3, 4.1, 5.2; Tables 1-3; Fig. 13(c)).

The p-stop lies between the bias and guard rings (Fig. 1, upper right).
The paper does not specify its center or width. The caller supplies both.

Process profiles, CAD outer dimensions, passivation charge, cut-edge damage,
and beam-test guard-ring wiring are absent from Allaire et al. and must be
supplied explicitly by the caller in the input device JSON.
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from typing import Any

import gmsh
import numpy as np

from raser.core.analysis.efficiency_profile import (
    linear_transimpedance_peak,
    profile_half_width,
    threshold_efficiency_profile,
)
from raser.core.current.currents import read_currents
from raser.core.device import outer_edge

# Published literature constants for CNM Run 9088 S1M-2 (W5 LGA33),
# C. Allaire et al., arXiv:1804.00622v3.
NOMINAL_SILICON_THICKNESS_UM = 50.0  # Sec. 2.1, p. 3, Fig. 1 [um]
MEASURED_ACTIVE_THICKNESS_UM = 45.0  # Sec. 2.1, pp. 3-4, Table 1 [um]
BURIED_OXIDE_THICKNESS_UM = 1.0  # Sec. 2.1, p. 3, Fig. 1 [um]
SUPPORT_WAFER_THICKNESS_UM = 300.0  # Sec. 2.1, p. 3, Fig. 1 [um]
BULK_RESISTIVITY_KOHM_CM = 12.0  # Sec. 2.1, p. 3 [kOhm*cm]
GAIN_IMPLANT_DOSE_CM2 = 1.9e13  # Sec. 2.1, p. 4, Table 1 [cm^-2]
MULTIPLICATION_HALF_WIDTH_UM = 500.0  # Sec. 2.1, p. 3, Fig. 1 (1.0 mm / 2) [um]
ACTIVE_AREA_HALF_WIDTH_UM = 650.0  # Sec. 2.1, p. 3 (1.3 mm / 2) [um]
MEASURED_CAPACITANCE_PF = 3.9  # Sec. 2.1, p. 4, Table 1 [pF]
ALLAIRE_SILICON_EPSILON_R = 11.7  # Sec. 2.1, p. 4 [dimensionless]


def validate_outer_edge(definition: dict[str, Any]) -> dict[str, Any]:
    """Require the published dimensions as well as a valid half-section."""
    spec = outer_edge.validate_outer_edge(definition)
    for key, value in (
        ("active_thickness_um", MEASURED_ACTIVE_THICKNESS_UM),
        ("nominal_silicon_thickness_um", NOMINAL_SILICON_THICKNESS_UM),
        ("buried_oxide_thickness_um", BURIED_OXIDE_THICKNESS_UM),
        ("support_wafer_thickness_um", SUPPORT_WAFER_THICKNESS_UM),
        ("gain_half_width_um", MULTIPLICATION_HALF_WIDTH_UM),
        ("active_half_width_um", ACTIVE_AREA_HALF_WIDTH_UM),
    ):
        if spec[key] != value:
            raise ValueError(f"{key} must match Allaire Sec. 2.1: {value} um")
    return spec


def _lateral_spacing_for(mid_um: float, spec: dict[str, Any]) -> float:
    """Select target lateral mesh spacing [um] by radial zone."""
    sp = spec["lateral_spacing_um"]
    gain_hw = spec["gain_half_width_um"]
    gr_in, gr_out = spec["guard_ring_implant_um"]
    if mid_um < gain_hw - 30.0:
        return sp["core_um"]
    if mid_um < gr_in + 10.0:
        return sp["edge_fine_um"]
    if mid_um < gr_out + 40.0:
        return sp["guard_ring_um"]
    return sp["outer_um"]


def generate(
    definition: dict[str, Any],
    output: str | Path,
    refinement: float = 1.0,
) -> dict[str, Any]:
    """Build and write the CNM S1M-2 2D outer-edge Gmsh MSH 2.2 mesh."""
    scale = outer_edge.finite_number(refinement, "refinement", positive=True)
    spec = validate_outer_edge(definition)
    output_path = Path(output)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    lateral = outer_edge.lateral_marks(spec)
    depths = spec["depths_um"]
    depth_spacing = spec["depth_spacing_um"]

    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add(spec["det_name"])
        geo = gmsh.model.geo

        points: dict[tuple[int, int], int] = {}
        edges: dict[tuple[tuple[int, int], tuple[int, int]], int] = {}
        for row, z_um in enumerate(depths):
            for col, r_um in enumerate(lateral):
                points[row, col] = geo.addPoint(z_um * 1e-4, r_um * 1e-4, 0.0)

        def line_entity(start: tuple[int, int], end: tuple[int, int], spacing_um: float) -> int:
            if (start, end) not in edges:
                curve = geo.addLine(points[start], points[end])
                r0, c0 = start
                r1, c1 = end
                length_um = abs(depths[r1] - depths[r0]) + abs(lateral[c1] - lateral[c0])
                n_nodes = 1 + max(1, math.ceil(length_um * scale / spacing_um))
                geo.mesh.setTransfiniteCurve(curve, n_nodes)
                edges[start, end] = curve
            return edges[start, end]

        groups_2d: dict[str, list[int]] = {"silicon": []}
        groups_1d: dict[str, list[int]] = {}
        n_rows = len(depth_spacing)
        n_cols = len(lateral) - 1

        for col, (left_um, right_um) in enumerate(zip(lateral[:-1], lateral[1:], strict=True)):
            mid_um = 0.5 * (left_um + right_um)
            lat_step = _lateral_spacing_for(mid_um, spec)
            top_group = outer_edge.classify_top_segment(mid_um, spec)
            for row, z_step in enumerate(depth_spacing):
                top = line_entity((row, col), (row, col + 1), lat_step)
                right_e = line_entity((row, col + 1), (row + 1, col + 1), z_step)
                bottom = line_entity((row + 1, col), (row + 1, col + 1), lat_step)
                left_e = line_entity((row, col), (row + 1, col), z_step)
                loop = geo.addCurveLoop([top, right_e, -bottom, -left_e])
                surface = geo.addPlaneSurface([loop])
                geo.mesh.setTransfiniteSurface(surface)
                groups_2d["silicon"].append(surface)
                if row == 0:
                    groups_1d.setdefault(top_group, []).append(top)
                if row == n_rows - 1:
                    groups_1d.setdefault("back", []).append(bottom)
                if col == 0:
                    groups_1d.setdefault("symmetry_axis", []).append(left_e)
                if col == n_cols - 1:
                    groups_1d.setdefault("cut_edge", []).append(right_e)

        geo.synchronize()
        for name, entities in groups_2d.items():
            gmsh.model.addPhysicalGroup(2, entities, name=name)
        for name, entities in sorted(groups_1d.items()):
            gmsh.model.addPhysicalGroup(1, entities, name=name)

        gmsh.option.setNumber("Mesh.MshFileVersion", 2.2)
        gmsh.model.mesh.generate(2)
        gmsh.write(str(output_path))
    finally:
        gmsh.finalize()

    return audit_msh(output_path, definition)


def audit_msh(msh_path: str | Path, definition: dict[str, Any]) -> dict[str, Any]:
    validate_outer_edge(definition)
    return outer_edge.audit_msh(msh_path, definition)


def compare_ring_iv(
    record: dict[str, Any],
    *,
    bias_v: float,
    observed_na: dict[str, float],
    lengths_cm: dict[str, float],
) -> dict[str, dict[str, float]]:
    """Compare a balanced half-section IV point to Fig. 2 magnitudes."""
    if record.get("measurement_mode") != "iv" or record.get("unit") != "A/cm":
        raise ValueError("expected a 2D IV record in A/cm")
    voltage = outer_edge.finite_number(record.get("voltage_V"), "voltage_V")
    if -voltage != outer_edge.finite_number(bias_v, "bias_v", nonnegative=True):
        raise ValueError("Fig. 2 and the solved point require matching bias magnitudes")
    contacts = record["contacts"]
    rings = ("bias_ring", "guard_ring")
    if not {"back", *rings} <= set(contacts):
        raise ValueError("IV requires both rings and the back contact")
    limit = outer_edge.finite_number(record.get("limit"), "limit", positive=True)
    totals = {}
    for name, entry in contacts.items():
        total = outer_edge.finite_number(entry["total"], name)
        if total != entry["electron"] + entry["hole"]:
            raise ValueError(f"inconsistent carrier currents for {name}")
        totals[name] = total
    if record.get("balanced") is not True or abs(math.fsum(totals.values())) > limit:
        raise ValueError("IV record violates current conservation")
    result = {}
    for ring in rings:
        length = outer_edge.finite_number(lengths_cm.get(ring), f"{ring} length", positive=True)
        observed = outer_edge.finite_number(observed_na.get(ring), f"{ring} nA", nonnegative=True)
        current = abs(totals[ring]) * length * 1e9
        result[ring] = {"calculated_na": current, "observed_na": observed, "difference_na": current - observed}
    return result


def beam_profile(
    y_um: Any,
    peak_mv: Any,
    *,
    bias_v: float,
    bin_edges_um: Any,
    plateau_window_um: tuple[float, float],
) -> dict[str, Any]:
    """Allaire Fig. 13(c) y projection. Input amplitudes already include readout."""
    if outer_edge.finite_number(bias_v, "bias_v") != 220.0:
        raise ValueError("Fig. 13(c) requires a bias magnitude of 220 V")
    if np.any(np.asarray(peak_mv) < 0):
        raise ValueError("peak_mv must be nonnegative")
    profile = threshold_efficiency_profile(y_um, peak_mv, 40.0, bin_edges_um)
    width = profile_half_width(
        profile["bin_centers_um"], profile["efficiency"], plateau_window_um=plateau_window_um
    )
    return {
        "bias_v": bias_v,
        "profile": profile,
        "half_plateau": width,
        "difference_um": width["width_um"] - 958.0,
        "difference_percentage_points": 100 * width["plateau_mean"] - 98.6,
    }


def _peak(time_s: Any, current: Any, scope: float, rng: np.random.Generator) -> float:
    if scope not in (2e9, 3e9):
        raise ValueError("specify a scope bandwidth of 2 or 3 GHz")
    return linear_transimpedance_peak(
        time_s, current, transimpedance_ohm=4700, bandwidth_hz=1.6e9,
        scope_bandwidth_hz=scope, noise_rms_v=2.2e-3, rng=rng,
    )["peak_mv"]


def beam_from_current_file(
    path: str | Path,
    event_ids: Any,
    y_um: Any,
    *,
    bias_v: float,
    bin_edges_um: Any,
    plateau_window_um: tuple[float, float],
    window_bins: int,
    scope_bandwidth_hz: float,
    rng: np.random.Generator,
) -> dict[str, Any]:
    """Join complete reconstructed tracks to RASER currents by event, including quiet rows."""
    if not isinstance(window_bins, int) or window_bins < 2:
        raise ValueError("window_bins requires an integer of at least two")
    ids = np.asarray(event_ids)
    if ids.dtype.kind not in "iu" or ids.ndim != 1 or ids.shape != np.shape(y_um):
        raise ValueError("each reconstructed y needs one integer event ID")
    data = read_currents(path)
    if data.electrodes.count("bias_ring") != 1:
        raise ValueError("expected one bias_ring waveform per event")
    by_event = {row.event: row for row in data.events}
    if len(by_event) != len(data.events) or len(by_event) != ids.size or set(ids) != set(by_event):
        raise ValueError("current and track event IDs must match one-to-one")
    index = data.electrodes.index("bias_ring")
    peaks = []
    for event in ids:
        row = by_event[event]
        if row.carriers_without_field != 0:
            raise ValueError(f"event {event}: missing or nonzero carriers_without_field")
        samples = row.current[index]
        if samples.size > window_bins:
            raise ValueError(f"event {event}: window_bins would truncate the drift")
        current = np.pad(samples, (0, window_bins - samples.size))
        time = row.t0 + data.dt * np.arange(1, window_bins + 1)
        peaks.append(_peak(time, current, scope_bandwidth_hz, rng))
    return {
        "event_ids": ids,
        "window_bins": window_bins,
        "peak_mv": peaks,
        "scope_bandwidth_hz": scope_bandwidth_hz,
        **beam_profile(
            y_um, peaks, bias_v=bias_v, bin_edges_um=bin_edges_um, plateau_window_um=plateau_window_um
        ),
    }


def beam_from_currents(
    y_um: Any,
    time_s: Any,
    currents_a: Any,
    *,
    bias_v: float,
    bin_edges_um: Any,
    plateau_window_um: tuple[float, float],
    scope_bandwidth_hz: float,
    rng: np.random.Generator,
) -> dict[str, Any]:
    """Single-pole approximation to board #1 and the scope, with one noise injection."""
    current = np.asarray(currents_a, dtype=float)
    if current.ndim != 2 or np.shape(y_um) != (len(current),):
        raise ValueError("one current waveform per reconstructed track is required")
    peaks = [_peak(time_s, row, scope_bandwidth_hz, rng) for row in current]
    return {
        "peak_mv": peaks,
        "scope_bandwidth_hz": scope_bandwidth_hz,
        **beam_profile(
            y_um, peaks, bias_v=bias_v, bin_edges_um=bin_edges_um, plateau_window_um=plateau_window_um
        ),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--device", type=Path, required=True, help="Explicit caller-supplied CNM device JSON")
    parser.add_argument("--output", type=Path, help="Output Gmsh MSH 2.2 file path")
    parser.add_argument("--refinement", type=float, default=1.0, help="Positive mesh refinement factor")
    parser.add_argument("--audit-json", type=Path, help="Optional JSON path to write independent MSH audit summary")
    args = parser.parse_args()

    definition = json.loads(args.device.read_text(encoding="utf-8"))
    output = args.output or args.device.parent / definition["mesh"]["gmsh_mesh"]["file"]
    summary = generate(definition, output, refinement=args.refinement)
    if args.audit_json is not None:
        args.audit_json.parent.mkdir(parents=True, exist_ok=True)
        args.audit_json.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(
        f"{summary['det_name']} ({summary['measurement_mode']}): "
        f"{summary['nodes']} nodes, {summary['triangles']} triangles, "
        f"contacts={summary['connected_contacts']}, "
        f"boundaries={sorted(summary['boundaries'])}"
    )


if __name__ == "__main__":
    main()

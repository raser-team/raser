"""Idealized longitudinal and transverse strip terminations (lengths in um)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .geometry import (
    _distance,
    first_edge,
    inter_row_regions,
    layout_rows,
    section_solve_device,
)


def section_folder(central: Path, device: dict) -> Path:
    digest = hashlib.sha256(
        json.dumps(device, sort_keys=True, allow_nan=False).encode()
    ).hexdigest()
    return central.parent.parent / "sections" / central.name / digest[:12]


def local_devices(device: dict, settings: dict) -> dict[str, dict]:
    model = (device.get("layout") or {}).get("sections", {}).get("local")
    if not model:
        return {}
    central = section_solve_device(
        device,
        voltage=settings["voltage"],
        irradiation_flux=settings["irradiation_flux"],
    )
    pitch = central["p_x"]
    rows = layout_rows(device)
    if any(
        (row.field_shaping_left, row.field_shaping_right, row.field_shaping_ac_pad)
        != (1, 1, "GND")
        for row in rows
    ):
        raise ValueError(
            "the side cut requires one grounded shaping strip on each side"
        )
    edge = first_edge(device["l_x"], pitch, rows[0].readout_strips)
    end = rows[0].y_um[0]
    if edge <= pitch or end != device["l_y"] - rows[-1].y_um[1]:
        raise ValueError(
            "local cuts require equal end margins and room for the shaping strip"
        )
    overlap = _distance(model["overlap_um"])
    gap = _distance(model["gap_um"])
    rail_gap = _distance(model["rail_gap_um"])
    rail = _distance(model["rail_width_um"])
    if not rail < rail_gap < 2 * overlap or gap >= 2 * overlap:
        raise ValueError(
            "strip tips must enclose the rail and lie inside the local cut"
        )
    if any(high - low <= 4 * overlap for low, high in (row.y_um for row in rows)):
        raise ValueError("local end sections overlap")
    cuts = {}
    for boundary in inter_row_regions(device):
        if boundary.kind == "central_bias_rail":
            kind, width = "rail", rail_gap
        elif boundary.kind in ("no_bias_rail", "nominal_partition"):
            kind, width = "gap", gap
            if boundary.implant_gap_um is not None and boundary.implant_gap_um != gap:
                raise ValueError("local gap differs from the declared tip spacing")
        else:
            raise ValueError(f"{boundary.name}: unresolved local section")
        mid = 2 * overlap
        windows = [("lower", 0.0, mid - width / 2), ("upper", mid + width / 2, 2 * mid)]
        if kind == "rail":
            windows.append(("rail", mid - rail / 2, mid + rail / 2))
        cuts[kind] = _cut(central, kind, 2 * mid, windows, [])
    cuts["end"] = _cut(
        central, "end", end + 2 * overlap, [("tip", end, end + 2 * overlap)], []
    )
    windows = [
        (name, center - 8, center + 8)
        for name, center in (
            ("readout", edge + pitch / 2),
            ("shaping", edge - pitch / 2),
        )
    ]
    stops = [(x - 3, x + 3) for x in (edge - pitch, edge)] + [
        (edge + pitch - 3, edge + pitch)
    ]
    cuts["side"] = _cut(central, "side", edge + pitch, windows, stops)
    return cuts


def _cut(central, kind, width, windows, stops):
    """Reuse the vertical silicon mesh and back contact. Local x increases inwards."""
    name = f"{central['det_name']}-{kind}"
    mesh = central["mesh"]["2D_mesh"]
    top, back = mesh["contact"]
    readout = [label for label, _, _ in windows if label not in ("rail", "shaping")]
    contacts = [
        dict(top, name=label, region=name, yl=lo / 1e4, yh=hi / 1e4)
        for label, lo, hi in windows
    ]
    contacts.append(dict(back, region=name))
    marks = {0.0, width}
    for lo, hi in [*stops, *((a, b) for _, a, b in windows)]:
        marks.update((lo, hi))
    lines = [line for line in mesh["mesh_line"] if line["dir"] == "x"]
    for pos in sorted(marks):
        spacing = 12.0 if pos == 0 and kind in ("side", "end") else 4.0
        if kind == "side" and pos:
            spacing = 1.5
        lines.append(dict(dir="y", pos=pos / 1e4, ps=spacing / 1e4))

    def boxes(intervals):
        return "+".join(
            f"step(y-{lo / 1e4})*step({hi / 1e4}-y)" for lo, hi in intervals
        )

    acceptors = "3.2e12+1e15*step(x-304e-4)"
    if stops:
        acceptors += f"+4e16*step(1e-4-x)*({boxes(stops)})"
    donors = f"1e19*step(1e-4-x)*({boxes([(a, b) for _, a, b in windows])})"
    regions = [
        dict(r, region=name) if r["region"] == central["det_name"] else r
        for r in mesh["region"]
    ]
    return dict(
        central,
        det_name=name,
        l_x=width,
        p_x=width / len(readout),
        read_ele_num=len(readout),
        read_out_contact=[{"name": key} for key in readout],
        doping={"Acceptors": acceptors, "Donors": donors},
        mesh={"2D_mesh": dict(mesh_line=lines, region=regions, contact=contacts)},
    )

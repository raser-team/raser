"""Superpose finite strip cuts by blending potential, including its product rule."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from ..device.geometry import OutsideSection, first_edge, inter_row_regions, layout_rows


@dataclass(frozen=True)
class Cut:
    name: str
    field: Any
    axis: int
    direction: int
    coordinate: float
    weight: float
    slope: float  # signed derivative per cm along the global axis
    rows: tuple[int, ...]


def _ramp(distance, length):
    """Unit weight up to distance zero, then taper to zero over length [um]."""
    t = min(1.0, max(0.0, distance / length))
    return (1 - t) ** 2 * (1 + 2 * t), -6e4 * t * (1 - t) / length


class StripAssembly:
    def __init__(self, device, base, fields):
        self.base = base
        self.fields = fields
        self.rows = layout_rows(device)
        self.boundaries = inter_row_regions(device)
        self.width = device.l_x
        self.length = device.l_y
        self.depth = device.layout["sections"]["central"]["depth_um"]
        self.overlap = device.layout["sections"]["local"]["overlap_um"]
        self.pitch = device.p_x
        self.count = device.x_ele_num
        self.edge = first_edge(self.width, self.pitch, self.count)

    def cuts(self, x, y, z):
        if not (
            0 <= x <= self.width and 0 <= y <= self.length and 0 <= z <= self.depth
        ):
            raise OutsideSection(
                f"({x}, {y}, {z}) um lies outside the active strip assembly"
            )
        row = sum(y >= b.center_y_um for b in self.boundaries)
        cuts = []
        span = self.overlap
        end = self.rows[0].y_um[0]
        u = min(y, self.length - y)
        if u < end + 2 * span:
            sign = 1 if y < self.length / 2 else -1
            w, dw = _ramp(u - end - span, span)
            cuts.append(
                Cut("end", self.fields["end"], 1, sign, u, w, sign * dw, (row,))
            )
        for i, boundary in enumerate(self.boundaries):
            delta = y - boundary.center_y_um
            if abs(delta) < 2 * span:
                kind = "rail" if boundary.kind == "central_bias_rail" else "gap"
                w, dw = _ramp(abs(delta) - span, span)
                cuts.append(
                    Cut(
                        kind,
                        self.fields[kind],
                        1,
                        1,
                        delta + 2 * span,
                        w,
                        dw if delta > 0 else -dw,
                        (i, i + 1),
                    )
                )
        u = min(x, self.width - x)
        if u < self.edge + self.pitch:
            sign = 1 if x < self.width / 2 else -1
            w, dw = _ramp(u - self.edge, self.pitch)
            cuts.append(
                Cut("side", self.fields["side"], 0, sign, u, w, sign * dw, (row,))
            )
        return row, cuts

    def section_at(self, x, y, z):
        row, cuts = self.cuts(x, y, z)
        return cuts[-1].name if cuts else self.rows[row].name

    def scalar(self, method, x, y, z):
        _, cuts = self.cuts(x, y, z)
        value = getattr(self.base, method)(x, y, z)
        for cut in cuts:
            local = getattr(cut.field, method)(cut.coordinate, 0, z)
            if method == "get_conductive":
                if cut.weight >= 0.5:
                    value = local
            else:
                value += cut.weight * (local - value)
        return value

    def electric(self, x, y, z):
        _, cuts = self.cuts(x, y, z)
        field = self.base.get_e_field(x, y, z)
        if not cuts:
            return field
        vector = np.array(field, dtype=float)
        potential = self.base.get_potential(x, y, z)
        for cut in cuts:
            lateral, _, depth = cut.field.get_e_field(cut.coordinate, 0, z)
            local = cut.field.get_potential(cut.coordinate, 0, z)
            vector *= 1 - cut.weight
            vector[2] += cut.weight * depth
            vector[cut.axis] += cut.weight * cut.direction * lateral - cut.slope * (
                local - potential
            )
            potential += cut.weight * (local - potential)
        return tuple(vector)

    def weighting(self, x, y, z, row, strip):
        home, cuts = self.cuts(x, y, z)
        shift = self.edge + (strip - self.base.cells_either_side) * self.pitch
        value = self.base.get_w_p(x, y, z, 0, (shift, 0.0)) if home == row else 0.0
        # A longitudinal slice spans one implant. Share its response continuously
        # between transverse neighbors, with unity at the strip center.
        distance = abs((x - self.edge) / self.pitch - strip - 0.5)
        share = max(0.0, 1 - distance)
        row_share = float(home == row)
        for cut in cuts:
            if cut.axis == 1:
                local = 0.0
                if row in cut.rows:
                    port = cut.rows.index(row)
                    local = share * cut.field.get_w_p(cut.coordinate, 0, z, port)
                if len(cut.rows) == 2:
                    t = min(1.0, max(0.0, (cut.coordinate / self.overlap - 1) / 2))
                    row_share = {cut.rows[0]: 1 - t, cut.rows[1]: t}.get(row, 0.0)
            else:
                outer = 0 if cut.direction == 1 else self.count - 1
                local = (
                    row_share * cut.field.get_w_p(cut.coordinate, 0, z, 0)
                    if strip == outer
                    else 0.0
                )
            value += cut.weight * (local - value)
        return value

    def channels(self, x, y):
        """Include adjacent rows in the weighting support of a drifting cluster."""
        column = math.floor((x - self.edge) / self.pitch)
        span = max(1, self.base.cells_either_side)
        first = max(0, column - span)
        last = min(self.count, column + span + 1)
        home, cuts = self.cuts(x, y, 0)
        rows = cuts[0].rows if cuts else (home,)
        return [r * self.count + i for r in rows for i in range(first, last)]

    def field_segments(self, start, end):
        """Use the native partition in the periodic interior. Sample overlaps in um."""
        first, last = np.asarray(start[:3]), np.asarray(end[:3])
        a, b = self.cuts(*first), self.cuts(*last)
        if not a[1] and not b[1] and a[0] == b[0]:
            yield from self.base.field_segments(start, end)
            return
        steps = max(1, math.ceil(float(np.linalg.norm(last - first))))
        previous = self.electric(*first)
        for i in range(1, steps + 1):
            current = self.electric(*(first + (last - first) * (i / steps)))
            yield (i - 1) / steps, i / steps, previous, current
            previous = current

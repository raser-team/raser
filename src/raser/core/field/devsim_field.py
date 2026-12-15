#!/usr/bin/env python3
# -*- coding: utf-8 -*-
'''
@File    :   devsim_field.py
@Time    :   2025/11/11
@Author  :   Henry Stone, Sen Zhao, Dai Zhong
@Version :   3.0
'''

import copy
import itertools
import pickle
import os
import logging
import math
from pathlib import Path
from typing import NoReturn

import numpy as np
from scipy.spatial import Delaunay
from scipy.spatial import cKDTree
from ..device.build_device import Detector
from ..device.geometry import OutsideSection
from ..device.geometry import Placement
from ..device.geometry import Repeat
from ..device.geometry import StripRow
from ..device.geometry import central_section_depth_um
from ..device.geometry import central_section_placements
from ..device.geometry import electrode_names
from ..device.geometry import first_edge
from ..device.geometry import inter_row_regions
from ..device.geometry import layout_rows
from ..device.geometry import section_solve_device
from ..model.material import Material
from .reading import changed
from .assets import field_pickle_path
from .gradient import gradient
from .interpolation import SimplexField
from .interpolation import SolverTriangles
from .interpolation import strip_triangles
from .interpolation import interpolate_1d
from .interpolation import interpolate_2d
from .interpolation import interpolate_2d_on_hull
from .interpolation import interpolate_3d
from .interpolation import resampled_axes_3d
from .solved import load_json_record
from .solved import trapping_record_at

verbose = 0
logger = logging.getLogger(__name__)


def _breakdown_of_segment(field, width, alpha_n, alpha_p):
    """The breakdown integral of one run of intervals whose field has one
    sign [V/cm], with the coefficients at those intervals: log K at the
    nodes of the run and the integral, both counted from the face the
    electrons leave by within this run."""
    rate = alpha_n - alpha_p
    steps = rate * width
    if field[0] > 0:
        # electrons drift against the field, towards smaller depths
        log_growth = np.concatenate([[0.0], np.cumsum(steps)])
        nearer = log_growth[:-1]
    else:
        # electrons drift against the negative field, towards larger depths
        log_growth = np.concatenate([np.cumsum(steps[::-1])[::-1], [0.0]])
        nearer = log_growth[1:]
    # Evaluate each interval's contribution in log space when needed so an
    # interval with alpha_p == 0 behind a large accumulated log_growth never
    # produces 0 * inf = nan and lets breakdown pass undetected.
    det = 0.0
    for ap, r, w, s, n in zip(alpha_p, rate, width, steps, nearer):
        if ap <= 0.0:
            continue
        if s == 0.0:
            log_within = math.log(w)
        elif s > 50.0:
            log_within = s - math.log(r)
        else:
            within = math.expm1(s) / r
            if within <= 0.0:
                continue
            log_within = math.log(within)
        log_term = math.log(ap) + n + log_within
        if log_term > 709.0:
            det = math.inf
            break
        det += math.exp(log_term)
    return log_growth, float(det)


def _same_sign_segments(field):
    """The runs of intervals with one sign of a field [V/cm], as pairs
    (first, end): a zero-field interval separates the runs and closes the
    one it interrupts, and a change of sign starts a new run."""
    segments = []
    start = None
    sign = 0
    for index, value in enumerate(field):
        if value == 0.0:
            if start is not None:
                segments.append((start, index))
                start = None
            continue
        here = 1 if value > 0 else -1
        if start is None:
            start, sign = index, here
        elif here != sign:
            segments.append((start, index))
            start, sign = index, here
    if start is not None:
        segments.append((start, len(field)))
    return segments


def _breakdown_along(depths, potential, cal_coefficient, temperature):
    """The breakdown integral along one line of depth nodes [cm] with the
    potential [V] at them: the field in every interval [V/cm], log(1 + G)
    at the two ends of every interval, and the integral.

    The potential is linear between two nodes, so the field is constant in
    each interval, and both integrals are exact for it. Where the field
    changes sign or passes through zero, the column is split into runs of
    one sign, each is integrated with the direction of its own field, and
    the largest run integral is returned: a run's carriers drift within it
    and cannot multiply in the run on the other side of the zero field.
    The gain G of a pair made in a run is K / (1 - I) - 1 with K counted
    from the face its electrons leave by and I the integral of that run;
    a pair made where the field is zero does not drift and has no gain.
    An integral that is not a number makes the returned integral NaN.
    """
    if len(depths) < 2:
        raise ValueError(
            "at least two depth nodes are required for a breakdown integral"
        )
    width = np.diff(depths)
    field = -np.diff(potential) / width  # V/cm
    alpha_n = np.array([cal_coefficient(abs(E), -1, temperature) for E in field])
    alpha_p = np.array([cal_coefficient(abs(E), +1, temperature) for E in field])
    log_gain = np.zeros((len(field), 2))
    dets = [0.0]
    for start, end in _same_sign_segments(field):
        log_growth, det = _breakdown_of_segment(
            field[start:end], width[start:end], alpha_n[start:end], alpha_p[start:end]
        )
        dets.append(det)
        below = math.log1p(-det) if det < 1 else math.nan
        log_gain[start:end, 0] = log_growth[:-1] - below
        log_gain[start:end, 1] = log_growth[1:] - below
    det = math.nan if any(math.isnan(det) for det in dets) else max(dets)
    return field, log_gain, float(det)


def _doping_file_path(
    path: str, voltage: float, node_record: dict[str, object]
) -> Path:
    """Resolve the NetDoping pickle path from explicit node.json provenance.

    Uses only existing provenance fields (CLI `inputs.settings.imported`, or
    direct solve/import top-level `read` + `solved`) and `field_pickle_path`,
    never `os.listdir` order. Contradictory or malformed explicit provenance
    raises ValueError instead of falling back silently. Legacy nodes and
    synthetic fixtures lacking explicit provenance check exact bias then 0 V
    via `field_pickle_path` (never another non-zero bias).
    """
    cli_imported: bool | None = None
    if "inputs" in node_record:
        inputs = node_record["inputs"]
        if not isinstance(inputs, dict):
            raise ValueError("node.json 'inputs' must be a mapping")
        if "settings" in inputs:
            settings = inputs["settings"]
            if not isinstance(settings, dict):
                raise ValueError("node.json 'inputs.settings' must be a mapping")
            if "imported" in settings:
                imported = settings["imported"]
                if imported is None:
                    cli_imported = False
                elif isinstance(imported, str) and imported:
                    cli_imported = True
                else:
                    raise ValueError(
                        "node.json 'inputs.settings.imported' must be None or a non-empty string"
                    )

    top_imported: bool | None = None
    has_read = "read" in node_record
    has_solved = "solved" in node_record
    if has_read or has_solved:
        read = node_record.get("read")
        solved = node_record.get("solved")
        if has_read and not isinstance(read, dict):
            raise ValueError("node.json 'read' must be a mapping")
        if has_solved and not isinstance(solved, dict):
            raise ValueError("node.json 'solved' must be a mapping")
        if isinstance(read, dict):
            if "keys" in read and not isinstance(read["keys"], dict):
                raise ValueError("node.json 'read.keys' must be a mapping")
            if isinstance(solved, dict):
                read_keys = read.get("keys")
                keys_map = read_keys if isinstance(read_keys, dict) else {}
                top_imported = "doping" not in keys_map and "field" not in keys_map

    if cli_imported is not None and top_imported is not None:
        if cli_imported != top_imported:
            raise ValueError(
                "node.json records conflicting field provenance between "
                "'inputs.settings.imported' and top-level 'read'/'solved'"
            )
    explicit_imported = cli_imported if cli_imported is not None else top_imported
    if explicit_imported is not None:
        doping_bias = voltage if explicit_imported else 0.0
        return field_pickle_path(path, "NetDoping", doping_bias)

    exact = field_pickle_path(path, "NetDoping", voltage)
    if os.path.isfile(exact):
        return exact
    zero = field_pickle_path(path, "NetDoping", 0.0)
    if os.path.isfile(zero):
        return zero
    return exact


class DevsimField:
    placement: Placement

    def __init__(self, device_name, voltage, read_out_contact,
                 bounds=None, field_directory=None,
                 interpolation_bins=None, pitch=None, electrode_counts=None,
                 placement=None, symmetric_triangles=False):
        self.name = device_name
        # the pitch of the read-out electrodes along x and y [um], as {"x": p_x, "y": p_y}
        self.pitch = pitch or {}
        # how many read-out electrodes the row has along x and y, as {"x": n_x, "y": n_y}
        self.electrode_counts = electrode_counts or {}
        self.voltage = voltage
        self.read_out_contact = read_out_contact
        self.interpolation_bins = interpolation_bins
        self._explicit_placement = placement
        self._symmetric_triangles = symmetric_triangles

        self.bounds = bounds or {}

        if field_directory is None:
            raise ValueError("field_directory is required to load a solved field")
        path = str(Path(field_directory)) + os.sep

        # The weighting potential of each read-out electrode at the bias of the field.
        WeightingPotentialFiles = []
        for contact in read_out_contact:
            WeightingPotentialFiles.append(path + "weightingfield/{}/Potential_{}V.pkl".format(contact['name'], voltage))

        # The device axis along each coordinate of the stored points.
        record = os.path.join(path, "node.json")
        if not os.path.exists(record):
            raise FileNotFoundError(
                "{} is missing: solve the field again, or write the axes of its "
                'files there, for example {{"axes": ["z"]}}'.format(record)
            )
        node_record = load_json_record(record)
        self.axes = tuple(node_record["axes"])
        # The trapping record of this bias: whether the import found trapping
        # rates, and where they came from. A record that says they are absent
        # lets the field load without them; every other field needs them.
        self.trapping_info = trapping_record_at(node_record, self.voltage, record)
        self.has_trapping = not (
            self.trapping_info is not None and self.trapping_info["available"] is False
        )

        DopingFile = _doping_file_path(path, self.voltage, node_record)

        PotentialFile = field_pickle_path(path, "Potential", self.voltage)
        TrappingRate_pFile = field_pickle_path(path, "TrappingRate_p", self.voltage)
        TrappingRate_nFile = field_pickle_path(path, "TrappingRate_n", self.voltage)
        ConductiveFile = field_pickle_path(path, "Conductive", self.voltage)

        if not self.has_trapping:
            # The record says this bias holds no trapping rate: a file left by
            # an earlier import contradicts it.
            for carrier, carrier_file in (
                ("hole", TrappingRate_pFile),
                ("electron", TrappingRate_nFile),
            ):
                if os.path.exists(carrier_file):
                    raise ValueError(
                        f"{record} records no {carrier} trapping rate at {self.voltage} V, "
                        f"but {carrier_file} exists: the record and the files of the field disagree"
                    )

        self.set_potential(PotentialFile)
        self.set_doping(DopingFile)
        if self.has_trapping:
            self.set_trap_p(TrappingRate_pFile)
            self.set_trap_n(TrappingRate_nFile)
        else:
            self.TrappingRate_p = None
            self.TrappingRate_n = None
        self.set_w_p(WeightingPotentialFiles)
        self.set_conductive(ConductiveFile)
        
        logger.info("DevsimField initialization complete")

    def _stored(self, file, what):
        """What one file of the field holds. A file that is missing, or that
        has fewer dimensions than the field, is an error that names it."""
        if file is None or not os.path.exists(file):
            raise FileNotFoundError(
                "the {} of {} at {} V is not solved: {} is missing".format(
                    what, self.name, self.voltage, file or "its file"
                )
            )
        with open(file, 'rb') as stream:
            stored = pickle.load(stream)
        if stored["metadata"]["dimension"] != len(self.axes):
            raise ValueError(
                "the {} in {} has {} dimensions, the field has {}".format(
                    what, file, stored["metadata"]["dimension"], len(self.axes)
                )
            )
        try:
            points = np.asarray(stored["points"], dtype=float)
            values = np.asarray(stored["values"], dtype=float)
        except (KeyError, TypeError, ValueError, OverflowError) as error:
            raise ValueError(f"the {what} in {file} has invalid points or values") from error
        dimension = stored["metadata"]["dimension"]
        if (
            points.size == 0
            or values.size == 0
            or not np.isfinite(points).all()
            or not np.isfinite(values).all()
        ):
            raise ValueError(f"the {what} in {file} requires nonempty, finite points and values")
        if (
            (points.ndim != 2 or points.shape[1] != dimension)
            and not (dimension == 1 and points.ndim == 1)
        ) or values.shape != (len(points),):
            raise ValueError(f"the {what} in {file} requires one value per node in {dimension} dimensions")
        stored["points"] = points
        stored["values"] = values
        nodes = points.reshape(-1, dimension)
        ranges = list(zip(nodes.min(axis=0).tolist(), nodes.max(axis=0).tolist()))
        return stored, ranges

    def _triangles(self, stored, *, reuse=False):
        points, metadata = stored["points"], stored["metadata"]
        if "triangles" in metadata:
            cells = np.asarray(metadata["triangles"])
            if cells.dtype.kind not in "iu":
                raise ValueError("solver triangles require integer node indices")
        elif getattr(self, "_symmetric_triangles", False):
            cells = strip_triangles(points, 2 * metadata.get("cells_either_side", 0) + 1)
        else:
            cells = None
        if reuse and self._potential_triangles is not None and np.array_equal(points, self.potential_points):
            mesh = self._potential_triangles
            if isinstance(mesh, SolverTriangles):
                if cells is not None and np.array_equal(cells, mesh.nodes):
                    return mesh
            elif cells is None:
                return mesh
        return Delaunay(points) if cells is None else SolverTriangles(points, cells)

    def _interpolate(self, stored, *, on_hull=False, locator=None):
        dimension = stored["metadata"]["dimension"]
        if dimension == 1:
            return interpolate_1d(stored)
        if dimension == 2:
            interpolate = interpolate_2d_on_hull if on_hull else interpolate_2d
            triangles = self._triangles(stored, reuse=True)
            hint = self._potential_simplex_hint if triangles is self._potential_triangles else None
            return interpolate(stored, triangles=triangles, simplex_hint=hint)
        return interpolate_3d(
            stored, bins=self.interpolation_bins, axes=self.axes, locator=locator
        )

    def set_doping(self, file):
        what = "net doping"
        stored, ranges = self._stored(file, what)
        self._check_mesh_against_device(ranges, what, file)
        self.Doping = self._interpolate(stored, on_hull=True, locator=self._grid_locator)
        self.doping_ranges = ranges
        self._doping_file = file
        self._estimated_max_drift_times = {}

    def set_potential(self, file):
        stored, ranges = self._stored(file, "potential")
        for axis, (low, high) in zip(self.axes, ranges):
            if not low < high:
                raise ValueError(
                    f"the potential of {self.name} at {self.voltage} V has no span along {axis}: "
                    f"{low * 1e4:g} to {high * 1e4:g} um (in {file})"
                )
        try:
            folded = self._folded_axes(ranges)
        except ValueError as error:
            raise ValueError(f"{error} (potential in {file})") from error
        self._check_mesh_against_pitch(ranges, folded, file)
        self._check_mesh_against_device(ranges, "potential", file, folded=folded)
        for attr, file_attr, what, allow_low in (
            ("doping_ranges", "_doping_file", "net doping", False),
            ("trap_p_ranges", "_trap_p_file", "hole trapping rate", False),
            ("trap_n_ranges", "_trap_n_file", "electron trapping rate", False),
            ("conductive_ranges", "_conductive_file", "conductive part", True),
        ):
            existing = getattr(self, attr, None)
            if existing is not None:
                self._check_mesh_against_device(
                    existing,
                    what,
                    getattr(self, file_attr, "<loaded>"),
                    folded=folded,
                    allow_low_extension=allow_low,
                )

        dimension = stored["metadata"]["dimension"]
        triangles = None
        if dimension == 2:
            triangles = self._triangles(stored)
        simplex_hint = [0]
        if triangles is not None:
            potential = interpolate_2d(stored, triangles=triangles, simplex_hint=simplex_hint)
        else:
            potential = self._interpolate(stored)
        self.Potential = potential
        self._grid_locator = potential.locator if dimension == 3 else None
        self._potential_triangles = triangles
        self._potential_simplex_hint = simplex_hint
        self._simplex_field = None
        self.potential_ranges = ranges
        self.potential_points = stored["points"].reshape(-1, dimension)
        self.potential_values = stored["values"]
        self.placement = (
            self._explicit_placement
            if getattr(self, "_explicit_placement", None) is not None
            else self._placement(folded)
        )
        # Reloading the potential invalidates the derived results.
        self._estimated_max_drift_times = {}
        self._breakdown_cache = {}
        self._planar_gain = None

    def set_w_p(self, files):
        potentials, mesh_ranges = [], []
        cells_either_side = 0
        for i, contact in enumerate(self.read_out_contact):
            file = field_pickle_path(os.path.dirname(files[i]), "Potential", self.voltage)
            what = "weighting potential of {}".format(contact["name"])
            stored, ranges = self._stored(file, what)
            self._check_mesh_against_device(
                ranges, what, file, weighting=True, allow_low_extension=True
            )
            potentials.append(self._interpolate(stored, locator=self._grid_locator))
            mesh_ranges.append(ranges)
            if i == 0:
                cells_either_side = stored["metadata"].get("cells_either_side", contact.get("x_span", 0))
                self._check_weighting_pitch(ranges, cells_either_side, file)
        self.WeightingPotential = potentials
        self._weighting_ranges_list = mesh_ranges
        if mesh_ranges:
            self.weighting_ranges = mesh_ranges[0]
            self.cells_either_side = cells_either_side

    def set_trap_p(self, file):
        what = "hole trapping rate"
        stored, ranges = self._stored(file, what)
        self._check_mesh_against_device(ranges, what, file)
        self.TrappingRate_p = self._interpolate(stored, on_hull=True, locator=self._grid_locator)
        self.trap_p_ranges = ranges
        self._trap_p_file = file

    def set_trap_n(self, file):
        what = "electron trapping rate"
        stored, ranges = self._stored(file, what)
        self._check_mesh_against_device(ranges, what, file)
        self.TrappingRate_n = self._interpolate(stored, on_hull=True, locator=self._grid_locator)
        self.trap_n_ranges = ranges
        self._trap_n_file = file

    def set_conductive(self, file):
        what = "conductive part"
        stored, ranges = self._stored(file, what)
        self._check_mesh_against_device(ranges, what, file, allow_low_extension=True)
        points = stored["points"].reshape(len(stored["points"]), -1)
        self.conductive_nodes = cKDTree(points)
        self.conductive_values = stored["values"] > 0.5
        self.conductive_ranges = ranges
        self._conductive_file = file
        # Intervals in one dimension, simplices otherwise.
        if points.shape[1] == 1:
            self.conductive_order = np.argsort(points[:, 0])
            self.conductive_line = points[self.conductive_order, 0]
        elif points.shape[1] == 2:
            if getattr(self, "_symmetric_triangles", False) and not np.array_equal(points, self.potential_points):
                raise ValueError("symmetric strip conductivity and potential nodes differ")
            self.conductive_cells = self._triangles(stored, reuse=True)
        else:
            self.conductive_cells = Delaunay(points)

    def _folded_axes(self, ranges=None):
        """The axes along which the device is wider than the mesh of its
        electric field, each with the edges of that mesh [cm], the edge of
        the first read-out electrode the cells are counted from, (l - n p) / 2
        from the edge of the device as core/current places the electrodes
        [cm], and the pitch [cm].

        Only a device that lists one read-out electrode for a row of equal
        ones has such axes: its field repeats from one pitch to the next.
        """
        if len(getattr(self, "read_out_contact", ())) != 1:
            return []
        ranges = self.potential_ranges if ranges is None else ranges
        folded = []
        for axis, (low, high) in zip(self.axes, ranges):
            bounds = self.bounds.get(axis)
            if axis == "z" or bounds is None or len(bounds) == 0 or None in bounds:
                continue
            start, end = (float(edge) * 1e-4 for edge in bounds)
            if end - start > (high - low) * (1 + 1e-6):
                if axis not in self.pitch:
                    raise ValueError(
                        "the field of {} at {} V spans {:g} um along {}, less than the device, {:g} um: "
                        "a position is taken back by the pitch along {}, which is not given".format(
                            self.name, self.voltage, (high - low) * 1e4, axis, (end - start) * 1e4, axis
                        )
                    )
                if axis not in self.electrode_counts:
                    raise ValueError(
                        "the field of {} at {} V spans {:g} um along {}, less than the device, {:g} um: "
                        "a position is taken back from the first electrode along {}, whose number of "
                        "electrodes is not given".format(
                            self.name, self.voltage, (high - low) * 1e4, axis, (end - start) * 1e4, axis
                        )
                    )
                pitch = float(self.pitch[axis]) * 1e-4
                first = start + first_edge(end - start, pitch, int(self.electrode_counts[axis]))
                folded.append((axis, low, high, first, pitch))
        return folded

    def _placement(self, folded):
        """The section of the field placed in the device: its columns along
        `axes` from the corner of the device, repeating along the folded
        axes, where the middle cell of the mesh is used."""
        return Placement(
            self.axes,
            repeats=tuple(
                Repeat(axis, first, pitch, low + round((high - low) / pitch) // 2 * pitch)
                for axis, low, high, first, pitch in folded
            ),
        )

    def _check_mesh_against_pitch(self, ranges, folded, file):
        """The mesh of the electric field against the pitch of the read-out
        electrodes, when the field is loaded.

        Along x and y the potential mesh spans at least one pitch. Where
        the device is wider than the mesh, it spans a whole number of pitches.
        """
        pitches = getattr(self, "pitch", {})
        for axis, (low, high) in zip(self.axes, ranges):
            if axis == "z" or axis not in pitches:
                continue
            pitch = float(pitches[axis]) * 1e-4
            if high - low < pitch * (1 - 1e-6):
                raise ValueError(
                    "the mesh of the field of {} at {} V spans {:g} um along {}, less than the pitch, {:g} um: "
                    "the mesh has to hold a whole cell, the half electrodes at its edges with it (potential in {})".format(
                        self.name, self.voltage, (high - low) * 1e4, axis, pitch * 1e4, file
                    )
                )
        for axis, low, high, _, pitch in folded:
            cells = (high - low) / pitch
            if abs(cells - round(cells)) > 1e-6 * cells:
                raise ValueError(
                    "the mesh of the field of {} at {} V spans {:g} um along {}, which is {:g} pitches of {:g} um: "
                    "a mesh narrower than the device has to span a whole number of pitches (potential in {})".format(
                        self.name, self.voltage, (high - low) * 1e4, axis, cells, pitch * 1e4, file
                    )
                )

    def _check_weighting_pitch(self, ranges, cells_either_side, file):
        """A repeated electrode is queried in its own row starting from zero."""
        if len(self.read_out_contact) != 1:
            return
        for axis in self.axes:
            if axis == "z" or axis not in self.pitch:
                continue
            pitch = float(self.pitch[axis]) * 1e-4
            either_side = int(
                (cells_either_side if axis == "x" else self.read_out_contact[0].get("y_span", 0)) or 0
            )
            w_low, w_high = ranges[self.axes.index(axis)]
            should = (2 * either_side + 1) * pitch
            if abs((w_high - w_low) - should) > 1e-6 * should:
                raise ValueError(
                    "the weighting potential of {} at {} V spans {:g} um along {}, the pitch is {:g} um "
                    "with {} cells on either side: it should span {:g} um (in {})".format(
                        self.name, self.voltage, (w_high - w_low) * 1e4, axis, pitch * 1e4,
                        either_side, should * 1e4, file,
                    )
                )
            if abs(w_low) > 1e-6 * pitch:
                raise ValueError(
                    "the weighting potential of {} at {} V starts at {:g} um along {}, spans {:g} um and the pitch "
                    "is {:g} um: core/current moves each electrode onto a row of electrodes laid out at the pitch from 0 (in {})".format(
                        self.name, self.voltage, w_low * 1e4, axis, (w_high - w_low) * 1e4, pitch * 1e4, file
                    )
                )

    def _check_mesh_against_device(
        self,
        ranges,
        what,
        file,
        *,
        folded=None,
        weighting=False,
        allow_low_extension=False,
    ):
        """Check the ends of each quantity's mesh against the known device bounds."""
        bounds = getattr(self, "bounds", None)
        if not bounds:
            return
        folded_axes = self._folded_axes() if folded is None else folded
        folded_by_axis = {
            axis: (p_low, p_high, p_pitch)
            for axis, p_low, p_high, _, p_pitch in folded_axes
        }
        for axis, (low, high) in zip(self.axes, ranges):
            if weighting and len(self.read_out_contact) == 1 and axis != "z" and axis in self.pitch:
                # The weighting coordinate is relative to the electrode row.
                continue
            ends = bounds.get(axis)
            if ends is None or len(ends) == 0:
                continue
            raw_start, raw_end = ends
            start = float(raw_start) if raw_start is not None else None
            end = float(raw_end) if raw_end is not None else None
            start_cm = start / 1e4 if start is not None else None
            end_cm = end / 1e4 if end is not None else None
            # Use the exact same mesh-based endpoint tolerance and comparison as
            # runtime queries (_lookup, get_w_p, gradient) so every accepted face
            # reads consistently without boundary slivers.
            tolerance = 1e-12 * max(high - low, abs(low), abs(high), 1e-12)
            if start_cm is not None:
                low_outside = (
                    start_cm < low - tolerance
                    if allow_low_extension
                    else (start_cm < low - tolerance or start_cm > low + tolerance)
                )
                if low_outside:
                    raise ValueError(
                        f"the field of {self.name} at {self.voltage} V starts at {low * 1e4:g} um "
                        f"along {axis}, the device at {start:g} um ({what} in {file})"
                    )
            if (
                end_cm is not None
                and (weighting or axis not in folded_by_axis)
                and end_cm > high + tolerance
            ):
                raise ValueError(
                    f"the field of {self.name} at {self.voltage} V ends at {high * 1e4:g} um "
                    f"along {axis}, short of the device, which ends at {end:g} um ({what} in {file})"
                )
            if not weighting and axis in folded_by_axis:
                p_low, p_high, p_pitch = folded_by_axis[axis]
                middle = p_low + round((p_high - p_low) / p_pitch) // 2 * p_pitch
                if middle < low - tolerance or middle + p_pitch > high + tolerance:
                    raise ValueError(
                        f"the field of {self.name} at {self.voltage} V spans [{low * 1e4:g}, {high * 1e4:g}] um "
                        f"along {axis}, short of the folded middle cell [{middle * 1e4:g}, "
                        f"{(middle + p_pitch) * 1e4:g}] um ({what} in {file})"
                    )

    def _in_the_cell(self, x, y, z):
        """A position in cm, as the coordinates of the solved electric field.

        The electric field of a row of equal electrodes repeats from one to
        the next. Where the device is wider than the mesh the field was
        solved on, a position is taken back into one cell of that mesh, the
        middle one if it holds several. A cell is one pitch wide.
        """
        return self.placement.section_cm(x, y, z)

    def _lookup(self, quantity, interpolator, ranges, x, y, z):
        """Read a quantity at the given position in um, warning on an invalid read."""
        if math.isfinite(x) and math.isfinite(y) and math.isfinite(z):
            place = self.placement.to_section(x, y, z)
            for i, (low, high) in enumerate(ranges):
                value = place[i]
                if not low <= value <= high:
                    tolerance = 1e-12 * max(high - low, abs(low), abs(high), 1e-12)
                    if value < low - tolerance or value > high + tolerance:
                        detail = "outside its mesh along {}: from {:g} to {:g} um".format(
                            self.axes[i], low * 1e4, high * 1e4
                        )
                        break
                    place = (*place[:i], low if value < low else high, *place[i + 1:])
            else:
                try:
                    value = float(interpolator(*place))
                except Exception as error:
                    detail = str(error)
                else:
                    if math.isfinite(value):
                        return value
                    detail = f"interpolation result is not a finite number: {value}"
        else:
            detail = "coordinate is not finite"
        logger.warning(
            "the %s of %s at %s V cannot be read at x, y, z = %g, %g, %g um: %s",
            quantity, self.name, self.voltage, x, y, z, detail,
        )
        return 0.0

    def get_doping(self, x, y, z):
        """Read net doping in cm^-3 at x, y, z in um."""
        return self._lookup("doping", self.Doping, self.doping_ranges, x, y, z)

    def get_potential(self, x, y, z):
        """
        input: position in um
        output: potential in V
        """
        return self.Potential(*self.placement.to_section(x, y, z))
    
    def get_e_field(self, x, y, z):
        """
        input: position in um
        output: intensity in V/cm
        """ 
        nabla_U = gradient(
            self.Potential, self.placement.to_section(x, y, z), self.potential_ranges,
            cell_gradient=self.Potential.cell_gradient,
        )
        return self.placement.to_device_vector([-slope for slope in nabla_U])

    def field_segments(self, start, end):
        """Yield in-mesh fractions and cell fields for a segment in um."""
        if len(self.axes) == 1:
            segments = self.Potential.segments
        else:
            if self._simplex_field is None:
                mesh = self._potential_triangles
                if mesh is None:
                    mesh = Delaunay(self.potential_points)
                self._simplex_field = SimplexField(mesh, self.potential_values)
            segments = self._simplex_field.segments

        placement = self.placement
        start, stop = (
            np.array(placement.to_section(*point[:3], repeat=False))
            for point in (start, end)
        )
        delta = stop - start
        cuts = {0.0, 1.0}
        for repeat in placement.repeats:
            index = self.axes.index(repeat.axis)
            origin, pitch = repeat.first_cm, repeat.pitch_cm
            if delta[index] == 0:
                continue
            lo, hi = sorted((start[index], start[index] + delta[index]))
            for k in range(math.floor((lo - origin) / pitch) + 1, math.ceil((hi - origin) / pitch)):
                cuts.add((origin + k * pitch - start[index]) / delta[index])

        boundaries = sorted(cuts)
        for low, high in zip(boundaries, boundaries[1:]):
            first = start + low * delta
            last = start + high * delta
            for repeat in placement.repeats:
                index = self.axes.index(repeat.axis)
                origin, pitch = repeat.first_cm, repeat.pitch_cm
                copy = math.floor(((first[index] + last[index]) / 2 - origin) / pitch)
                shift = repeat.origin_cm - origin - copy * pitch
                first[index] += shift
                last[index] += shift
            for a, b, field in segments(first, last):
                vector = list(placement.to_device_vector(field))
                yield low + (high - low) * a, low + (high - low) * b, vector

    def _electrode_name(self, i, offset):
        """Name the physical electrode read with field index `i` and shift [um]."""
        if len(self.read_out_contact) != 1:
            return self.read_out_contact[i]["name"]
        spans = (self.cells_either_side, self.read_out_contact[0].get("y_span", 0))
        counts = [self.electrode_counts.get(axis, 1) for axis in "xy"]
        unnumbered = "{} moved by {} um".format(self.read_out_contact[0]["name"], offset)
        numbers = []
        for axis, count, span, moved in zip("xy", counts, spans, offset):
            number = 0
            if count > 1:
                low, high = self.bounds.get(axis) or (None, None)
                # without both ends of the device and the pitch the row is not placed
                if low is None or high is None or axis not in self.pitch:
                    return unnumbered
                pitch = float(self.pitch[axis])
                centre = self.placement.to_device_um(axis, (span + 0.5) * pitch) + moved
                number = math.floor((centre - low - first_edge(high - low, pitch, count)) / pitch)
            if not 0 <= number < count:
                return unnumbered
            numbers.append(number)
        return electrode_names(self.read_out_contact, counts[0] * counts[1])[numbers[0] * counts[1] + numbers[1]]

    def get_w_p(self, x, y, z, i, offset=(0.0, 0.0)): # used in cal current
        """The weighting potential of electrode `i` at x, y, z [um]. With
        `offset` [um], that of the electrode this far along x and y from it.
        A point the placement does not hold at is reported with the electrode."""
        if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(z)):
            return 0.0
        try:
            place = self.placement.to_section(x, y, z, repeat=False, offset=offset)
        except OutsideSection as error:
            name = self._electrode_name(i, offset)
            raise OutsideSection(f"weighting potential of {name}: {error}") from error
        for axis, (low, high) in enumerate(self._weighting_ranges_list[i]):
            value = place[axis]
            if not low <= value <= high:
                tolerance = 1e-12 * max(high - low, abs(low), abs(high), 1e-12)
                if value < low - tolerance or value > high + tolerance:
                    return 0.0
                place = (*place[:axis], low if value < low else high, *place[axis + 1:])
        U_w = self.WeightingPotential[i](*place)

        # exclude non-physical values
        if U_w < 0:
            if verbose > 0:
                print('U_w is negative at',x,y,z,i,'as',U_w)
            return 0
        elif U_w > 1:
            if verbose > 0:
                print('U_w is greater than 1 at',x,y,z,i,'as',U_w)
            return 1
        elif U_w != U_w:
            if verbose > 0:
                print('U_w is nan at',x,y,z,i)
            return 0
        else:
            return U_w

    
    def get_conductive(self, x, y, z):
        """
        input: position in um
        output: whether the device conducts there at the bias of the field:
        every node of the cell of the mesh that holds the position does, as
        in the weighting field, where an edge conducts when both its nodes
        do; a position outside the mesh is answered by the nearest node
        """
        place = self.placement.to_section(x, y, z)
        if len(place) == 1:
            after = int(np.searchsorted(self.conductive_line, place[0]))
            if 0 < after < len(self.conductive_line):
                ends = self.conductive_order[after - 1 : after + 1]
                return bool(self.conductive_values[ends].all())
        else:
            cell = int(self.conductive_cells.find_simplex(place))
            if cell >= 0:
                return bool(self.conductive_values[self.conductive_cells.simplices[cell]].all())
        return bool(self.conductive_values[self.conductive_nodes.query(place)[1]])

    def _require_trapping(self, carrier: str) -> NoReturn:
        source = self.trapping_info.get("source") if self.trapping_info else None
        raise ValueError(
            f"the field of {self.name} at {self.voltage} V has no {carrier} trapping rate "
            f"(trapping source={source!r}): disable trapping for this run, or re-import the TCAD "
            "field with custom TrappingRate_n/TrappingRate_p datasets in s^-1 or explicit "
            "`--tcad-trapping lifetime`"
        )

    def get_trap_e(self, x, y, z):
        """
        input: position in um
        output: electron trapping rate in s^-1
        """
        if self.TrappingRate_n is None:
            self._require_trapping("electron")
        return self._lookup("electron trapping rate", self.TrappingRate_n, self.trap_n_ranges, x, y, z)

    def get_trap_h(self, x, y, z):
        """
        input: position in um
        output: hole trapping rate in s^-1
        """
        if self.TrappingRate_p is None:
            self._require_trapping("hole")
        return self._lookup("hole trapping rate", self.TrappingRate_p, self.trap_p_ranges, x, y, z)

    # 缓存方法
    _planar_gain = None

    def planar_gain(self, my_d):
        """Gain of a planar device for the pairs made in its bulk: at the far
        end of the run of one field sign that holds the gain layer, on the
        side of the layer away from the face the layer lies at."""
        self._integrate_planar_gain(my_d)
        return self._planar_gain

    def planar_gain_at(self, my_d, z):
        """Gain of a planar device for a pair made at the depth z in um: how
        many more pairs it becomes. The pairs made in front of the gain layer
        send the other carrier through it, and have another gain."""
        self._integrate_planar_gain(my_d)
        nodes, log_gain = self._planar_gain_profile
        # the interval the depth lies in, with log(1 + G) linear across it
        depth = min(max(z * 1e-4, nodes[0]), nodes[-1])
        m = min(int(np.searchsorted(nodes, depth, side="right")) - 1, len(nodes) - 2)
        share = (depth - nodes[m]) / (nodes[m + 1] - nodes[m])
        return float(math.expm1(log_gain[m, 0] + share * (log_gain[m, 1] - log_gain[m, 0])))

    def _integrate_planar_gain(self, my_d):
        """One integration through the whole depth, along the line through the
        middle of the device."""
        # gain(z) = K(z) / {1 - int[alpha_p * K dz]} - 1
        # K(z) = exp{int_b^z[(alpha_n - alpha_p) dz]}
        # b is the electron-exiting end of a run; a pair made there sends its
        # hole across the run, a pair made at the other end its electron
        if self._planar_gain is not None:
            return
        if "z" not in self.axes:
            raise ValueError(
                "the field of {} is stored along {}, without the depth z: it has no planar gain".format(
                    self.name, self.axes
                )
            )
        cal_coefficient = Material(my_d.material, avalanche_model=my_d.avalanche_model).cal_coefficient

        # One field in every interval of the mesh, as the solve has it: the
        # potential is linear between two nodes.
        z = np.unique(self.potential_points[:, self.axes.index("z")])  # cm
        potential = np.array(
            [self.get_potential(0.5 * my_d.l_x, 0.5 * my_d.l_y, depth * 1e4) for depth in z], dtype=float
        )
        field, log_gain, det = _breakdown_along(z, potential, cal_coefficient, my_d.temperature)

        # The gain layer is where the field is strongest, and the multiplied
        # carriers start from the middle of that interval.
        strongest = int(np.argmax(np.abs(field)))
        self._planar_gain_depth = 0.5 * (z[strongest] + z[strongest + 1]) * 1e4  # um
        # Electrons drift against the field, holes along it.
        electrons_to_front = field[strongest] > 0
        # The carriers of the bulk that multiply drift through the gain layer
        # within the run of one field sign that holds it: a zero field or a
        # change of sign stops them, so neither the front nor the back of a
        # plain substrate beyond it takes part in the gain.
        segments = _same_sign_segments(field)
        run = next(((start, end) for start, end in segments if start <= strongest < end), None)
        # all intervals have zero field: no carrier drifts or multiplies, and
        # the polarity keeps the whole-column halves it had before
        seg_start, seg_end = (0, len(field)) if run is None else run
        layer_at_front = z[strongest] + z[strongest + 1] <= z[seg_start] + z[seg_end]
        self._planar_gain_carrier = -1 if electrons_to_front == layer_at_front else +1
        if math.isnan(det):
            raise ValueError(
                "the breakdown integral of {} at {} V is not a number".format(self.name, self.voltage)
            )
        if det >= 1:
            raise ValueError(
                "{} breaks down at {} V: the breakdown integral is {:.4g}, not below 1".format(
                    self.name, self.voltage, det
                )
            )

        # the gain at every depth comes with the one integration
        self._planar_gain_profile = (z, log_gain)
        if run is None:
            self._planar_gain = 0.0
        else:
            bulk = log_gain[seg_end - 1, 1] if layer_at_front else log_gain[seg_start, 0]
            self._planar_gain = float(math.expm1(bulk))

    def planar_gain_depth(self, my_d):
        """The depth in um that the carriers of the planar gain start from:
        the middle of the mesh interval where the field is strongest."""
        self.planar_gain(my_d)
        return self._planar_gain_depth

    def planar_gain_carrier(self, my_d):
        """The charge sign of the carriers that the planar gain multiplies:
        -1 for electrons, +1 for holes. They drift from the bulk into the gain layer."""
        self.planar_gain(my_d)
        return self._planar_gain_carrier

    def _raw_peak_field(self):
        """The largest axial field |dpsi/dz| [V/cm] estimated from local
        weighted linear least-squares gradient fits over neighbouring nodes
        of the stored potential cloud, before resampling onto a regular grid.
        For any uniform linear potential this recovers |dpsi/dz| exactly."""
        points = np.asarray(self.potential_points, dtype=float)
        values = np.asarray(self.potential_values, dtype=float)
        if len(points) < 2 or len(values) != len(points):
            return 0.0
        depth = self.axes.index("z")
        span = float(points[:, depth].max() - points[:, depth].min())
        if span <= 0.0:
            return 0.0

        n, dim = points.shape
        k0 = min(n, 16)
        tree = cKDTree(points)
        _, idx0 = tree.query(points, k=k0)
        nbrs = np.asarray(idx0, dtype=int).reshape(n, k0)

        # When lateral spacing is finer than depth spacing, the nearest k0
        # neighbours can all lie in one z-plane; supplement out-of-plane nodes.
        dz0 = np.abs(points[nbrs, depth] - points[:, depth, None])
        needs_z = np.max(dz0, axis=1) <= 1e-9 * span
        if np.any(needs_z):
            def supplement_out_of_plane():
                k_out = min(n, 8)
                idx_out = np.full((n, k_out), -1, dtype=int)
                z = points[:, depth]
                order = np.argsort(z, kind="mergesort")
                z_sorted = z[order]
                z_tol = 1e-12 * span
                plane_tol = 1e-9 * span

                breaks = np.flatnonzero(np.diff(z_sorted) > z_tol) + 1
                starts = np.concatenate(([0], breaks))
                ends = np.concatenate((breaks, [n]))
                if np.any(z_sorted[ends - 1] - z_sorted[starts] > z_tol):
                    refined_starts, refined_ends = [], []
                    for s, e in zip(starts, ends):
                        cur, end_i = int(s), int(e)
                        while cur < end_i:
                            if z_sorted[end_i - 1] - z_sorted[cur] <= z_tol:
                                refined_starts.append(cur)
                                refined_ends.append(end_i)
                                break
                            nxt = cur + int(
                                np.searchsorted(
                                    z_sorted[cur:end_i],
                                    z_sorted[cur] + z_tol,
                                    side="right",
                                )
                            )
                            refined_starts.append(cur)
                            refined_ends.append(nxt)
                            cur = nxt
                    starts = np.asarray(refined_starts, dtype=int)
                    ends = np.asarray(refined_ends, dtype=int)

                num_layers = len(starts)
                layer_z_min = z_sorted[starts]
                layer_z_max = z_sorted[ends - 1]
                layer_nodes = [order[s:e] for s, e in zip(starts, ends)]
                layer_trees: dict[int, cKDTree] = {}

                node_layer = np.empty(n, dtype=int)
                node_layer[order] = np.repeat(np.arange(num_layers), ends - starts)

                coplanar = np.flatnonzero(needs_z)
                coplanar_order = np.argsort(node_layer[coplanar], kind="mergesort")
                coplanar_sorted = coplanar[coplanar_order]
                coplanar_layers = node_layer[coplanar_sorted]
                group_breaks = np.flatnonzero(np.diff(coplanar_layers)) + 1
                group_starts = np.concatenate(([0], group_breaks))
                group_ends = np.concatenate((group_breaks, [len(coplanar_sorted)]))

                def query_layer(nb, query_pts):
                    nb_nodes = layer_nodes[nb]
                    m = len(query_pts)
                    if len(nb_nodes) <= k_out:
                        cand_d = np.linalg.norm(
                            query_pts[:, None, :] - points[nb_nodes][None, :, :],
                            axis=-1,
                        )
                        cand_idx = np.broadcast_to(
                            nb_nodes[None, :], (m, len(nb_nodes))
                        )
                        return cand_d, cand_idx
                    nb_tree = layer_trees.get(nb)
                    if nb_tree is None:
                        nb_tree = cKDTree(points[nb_nodes])
                        layer_trees[nb] = nb_tree
                    cand_d, q = nb_tree.query(query_pts, k=k_out)
                    cand_d = np.asarray(cand_d, dtype=float).reshape(m, k_out)
                    q = np.asarray(q, dtype=int).reshape(m, k_out)
                    return cand_d, nb_nodes[q]

                def query_critical_layer(nb, g, query_pts, query_z):
                    nb_nodes = layer_nodes[nb]
                    m = len(query_pts)
                    if len(nb_nodes) <= k_out or m * len(nb_nodes) <= 65536:
                        dz = np.abs(z[nb_nodes][None, :] - query_z[:, None])
                        valid_mask = dz > plane_tol
                        cand_d = np.linalg.norm(
                            query_pts[:, None, :] - points[nb_nodes][None, :, :],
                            axis=-1,
                        )
                        cand_d = np.where(valid_mask, cand_d, np.inf)
                        cand_idx = np.where(valid_mask, nb_nodes[None, :], -1)
                        return cand_d, cand_idx

                    cand_d = np.full((m, k_out), np.inf, dtype=float)
                    cand_idx = np.full((m, k_out), -1, dtype=int)
                    above = nb > g
                    if above:
                        all_valid = (layer_z_min[nb] - query_z) > plane_tol
                        none_valid = (layer_z_max[nb] - query_z) <= plane_tol
                    else:
                        all_valid = (query_z - layer_z_max[nb]) > plane_tol
                        none_valid = (query_z - layer_z_min[nb]) <= plane_tol

                    if np.any(all_valid):
                        d_all, idx_all = query_layer(nb, query_pts[all_valid])
                        cand_d[all_valid] = d_all
                        cand_idx[all_valid] = idx_all

                    some_rows = np.flatnonzero(~all_valid & ~none_valid)
                    if len(some_rows) == 0:
                        return cand_d, cand_idx

                    nb_z = z[nb_nodes]
                    nb_len = len(nb_nodes)
                    cuts: dict[int, list[int]] = {}
                    for row in some_rows:
                        q_z = float(query_z[row])
                        if above:
                            cut = int(np.searchsorted(nb_z, q_z + plane_tol, side="left"))
                            while cut > 0 and nb_z[cut - 1] - q_z > plane_tol:
                                cut -= 1
                            while cut < nb_len and nb_z[cut] - q_z <= plane_tol:
                                cut += 1
                        else:
                            cut = int(np.searchsorted(nb_z, q_z - plane_tol, side="right"))
                            while cut < nb_len and q_z - nb_z[cut] > plane_tol:
                                cut += 1
                            while cut > 0 and q_z - nb_z[cut - 1] <= plane_tol:
                                cut -= 1
                        cuts.setdefault(cut, []).append(int(row))

                    for cut, rows_list in cuts.items():
                        valid_nodes = nb_nodes[cut:] if above else nb_nodes[:cut]
                        if len(valid_nodes) == 0:
                            continue
                        rows_arr = np.asarray(rows_list, dtype=int)
                        sub_pts = query_pts[rows_arr]
                        if len(valid_nodes) <= k_out:
                            d_c = np.linalg.norm(
                                sub_pts[:, None, :] - points[valid_nodes][None, :, :],
                                axis=-1,
                            )
                            cand_d[rows_arr, : len(valid_nodes)] = d_c
                            cand_idx[rows_arr, : len(valid_nodes)] = valid_nodes
                        elif len(rows_arr) * len(valid_nodes) <= 65536:
                            d_c = np.linalg.norm(
                                sub_pts[:, None, :] - points[valid_nodes][None, :, :],
                                axis=-1,
                            )
                            pick = np.argpartition(d_c, k_out - 1, axis=1)[:, :k_out]
                            cand_d[rows_arr] = np.take_along_axis(d_c, pick, axis=1)
                            cand_idx[rows_arr] = valid_nodes[pick]
                        else:
                            sub_tree = cKDTree(points[valid_nodes])
                            d_c, q_c = sub_tree.query(sub_pts, k=k_out)
                            cand_d[rows_arr] = np.asarray(d_c, dtype=float).reshape(
                                len(rows_arr), k_out
                            )
                            q_c = np.asarray(q_c, dtype=int).reshape(len(rows_arr), k_out)
                            cand_idx[rows_arr] = valid_nodes[q_c]
                    return cand_d, cand_idx

                for gs, ge in zip(group_starts, group_ends):
                    g = int(coplanar_layers[gs])
                    group = coplanar_sorted[gs:ge]
                    m = len(group)
                    query_pts = points[group]
                    query_z = z[group]
                    best_d = np.full((m, k_out), np.inf, dtype=float)
                    best_idx = np.full((m, k_out), -1, dtype=int)

                    lo = g - 1
                    hi = g + 1
                    while True:
                        while lo >= 0 and layer_z_max[g] - layer_z_min[lo] <= plane_tol:
                            lo -= 1
                        while (
                            hi < num_layers
                            and layer_z_max[hi] - layer_z_min[g] <= plane_tol
                        ):
                            hi += 1

                        bound = float(np.max(best_d[:, -1]))
                        lo_min_gap = 0.0
                        if lo >= 0:
                            lo_min_gap = max(0.0, float(layer_z_min[g] - layer_z_max[lo]))
                            if lo_min_gap >= bound:
                                lo = -1
                        hi_min_gap = 0.0
                        if hi < num_layers:
                            hi_min_gap = max(0.0, float(layer_z_min[hi] - layer_z_max[g]))
                            if hi_min_gap >= bound:
                                hi = num_layers

                        if lo < 0 and hi >= num_layers:
                            break

                        if lo >= 0 and (hi >= num_layers or lo_min_gap <= hi_min_gap):
                            nb = lo
                            min_gap = lo_min_gap
                            lo -= 1
                        else:
                            nb = hi
                            min_gap = hi_min_gap
                            hi += 1

                        if min_gap > plane_tol:
                            cand_d, cand_idx = query_layer(nb, query_pts)
                        else:
                            cand_d, cand_idx = query_critical_layer(
                                nb, g, query_pts, query_z
                            )

                        merged_d = np.concatenate((best_d, cand_d), axis=1)
                        merged_idx = np.concatenate((best_idx, cand_idx), axis=1)
                        pick = np.argpartition(merged_d, k_out - 1, axis=1)[:, :k_out]
                        best_d = np.take_along_axis(merged_d, pick, axis=1)
                        best_idx = np.take_along_axis(merged_idx, pick, axis=1)

                    idx_out[group] = np.where(np.isfinite(best_d), best_idx, -1)

                return idx_out

            nbrs = np.concatenate([nbrs, supplement_out_of_plane()], axis=1)

        def fit_gradients(node_ids, node_nbrs):
            def fit_batch(batch_ids, batch_nbrs):
                valid = (batch_nbrs >= 0) & (batch_nbrs != batch_ids[:, None])
                safe_nbrs = np.where(valid, batch_nbrs, batch_ids[:, None])
                dr = points[safe_nbrs] - points[batch_ids, None, :]
                dist = np.sqrt(np.einsum("nmk,nmk->nm", dr, dr))
                valid &= dist > 1e-15 * span
                safe_dist = np.where(valid, dist, 1.0)
                unit_dr = dr / safe_dist[:, :, None]
                rhs = np.where(
                    valid, (values[safe_nbrs] - values[batch_ids, None]) / safe_dist, 0.0
                )

                in_plane = valid & (np.abs(dr[:, :, depth]) <= 1e-9 * span)
                out_plane = valid & ~in_plane
                d_in_min = np.min(np.where(in_plane, safe_dist, np.inf), axis=1)
                d_in_min = np.where(np.isfinite(d_in_min), d_in_min, 0.0)
                d_out_min = np.min(np.where(out_plane, safe_dist, np.inf), axis=1)
                d_out_min = np.where(np.isfinite(d_out_min), d_out_min, 0.0)
                d_ref = np.where(in_plane, d_in_min[:, None], d_out_min[:, None])
                weights = np.where(valid, np.square(d_ref / safe_dist), 0.0)

                matrix = unit_dr * weights[:, :, None]
                weighted_rhs = rhs * weights
                u, sv, vt = np.linalg.svd(matrix, full_matrices=False)
                batch_good = (sv.shape[1] == dim) & (sv[:, -1] > 1e-6 * sv[:, 0])
                batch_grad = np.zeros((len(batch_ids), dim), dtype=float)
                if np.any(batch_good):
                    ut_b = np.einsum("nmk,nm->nk", u[batch_good], weighted_rhs[batch_good])
                    batch_grad[batch_good] = np.einsum(
                        "nkj,nk->nj", vt[batch_good], ut_b / sv[batch_good]
                    )
                return batch_good, batch_grad

            batch_size = 8192
            total = len(node_ids)
            if total <= batch_size:
                return fit_batch(node_ids, node_nbrs)
            good = np.zeros(total, dtype=bool)
            gradients = np.zeros((total, dim), dtype=float)
            for start in range(0, total, batch_size):
                stop = min(start + batch_size, total)
                good[start:stop], gradients[start:stop] = fit_batch(
                    node_ids[start:stop], node_nbrs[start:stop]
                )
            return good, gradients

        all_nodes = np.arange(n)
        good, gradients = fit_gradients(all_nodes, nbrs)

        # If a node's nearest neighbours all lie along a narrow vertical column
        # (coarse lateral spacing with fine z layers), supplement lateral neighbours.
        if np.any(~good):
            poor = np.flatnonzero(~good)
            lat_axes = [axis for axis in range(dim) if axis != depth]
            lat_span = max(
                (float(points[:, axis].max() - points[:, axis].min()) for axis in lat_axes),
                default=0.0,
            )
            if lat_span > 0.0:
                scaled = points.copy()
                scaled[:, depth] *= 1e3 * max(1.0, lat_span / span)
                k_lat = min(n, 8)
                _, idx_lat = cKDTree(scaled).query(scaled[poor], k=k_lat)
                idx_lat = np.asarray(idx_lat, dtype=int).reshape(len(poor), k_lat)
                poor_nbrs = np.concatenate([nbrs[poor], idx_lat], axis=1)
                poor_good, poor_grad = fit_gradients(poor, poor_nbrs)
                good[poor] = poor_good
                gradients[poor] = poor_grad

        if not np.any(good):
            return 0.0
        return float(np.max(np.abs(gradients[good, depth])))

    def check_breakdown(self, my_d):
        """The largest breakdown integral of a field of more dimensions over
        its columns: one line of depth nodes at each lateral coordinate of
        the nodes of the potential mesh. A ValueError names the column where
        it is not below 1.

        The result, or the message of a failure, is cached under the material,
        avalanche model and temperature it was computed for: the same field
        asked again for the same device model is not integrated again.
        """
        cache = self.__dict__.setdefault("_breakdown_cache", {})
        key = (my_d.material, my_d.avalanche_model, float(my_d.temperature))
        if key in cache:
            message, value = cache[key]
            if message is not None:
                raise ValueError(message)
            return value
        if "z" not in self.axes:
            raise ValueError(
                "the field of {} is stored along {}, without the depth z: it has no breakdown integral".format(
                    self.name, self.axes
                )
            )
        cal_coefficient = Material(my_d.material, avalanche_model=my_d.avalanche_model).cal_coefficient
        depth = self.axes.index("z")
        depths = np.unique(self.potential_points[:, depth])  # cm
        lateral = [axis for axis in range(len(self.axes)) if axis != depth]
        coordinates = [np.unique(self.potential_points[:, axis]) for axis in range(len(self.axes))]
        regular = len(self.potential_points) == math.prod(
            len(values) for values in coordinates
        ) and len(np.unique(self.potential_points, axis=0)) == len(self.potential_points)
        if regular:
            # A regular mesh: every column is a line of nodes, with the
            # potential the solve stored at them.
            grid = np.empty(tuple(len(values) for values in coordinates))
            grid[tuple(np.searchsorted(coordinates[axis], self.potential_points[:, axis]) for axis in range(len(self.axes)))] = self.potential_values
            grid = np.moveaxis(grid, depth, -1)
            columns = (
                ([coordinates[axis][i] for axis, i in zip(lateral, index)], grid[index])
                for index in itertools.product(*(range(len(coordinates[axis])) for axis in lateral))
            )
        else:
            # Otherwise the columns are looked up in the interpolated
            # potential. In three dimensions it is linear between the nodes
            # of the grid it is resampled onto, so the depths are the nodes
            # of that grid; the columns are its lateral nodes and the
            # lateral places of the stored nodes, between which the grid
            # columns can mix into a stronger run.
            if len(self.axes) == 3:
                coordinates = list(
                    resampled_axes_3d(
                        self.potential_points, self.interpolation_bins, axes=self.axes
                    )
                )
                depths = coordinates[depth]
            places = dict.fromkeys(
                itertools.chain(
                    itertools.product(*(coordinates[axis] for axis in lateral)),
                    map(tuple, np.unique(self.potential_points[:, lateral], axis=0)),
                )
            )

            def looked_up(column):
                place = [0.0] * len(self.axes)
                for axis, value in zip(lateral, column):
                    place[axis] = value
                potential = []
                for z in depths:
                    place[depth] = z
                    potential.append(self.Potential(*place))
                return np.array(potential, dtype=float)

            columns = ((list(column), looked_up(column)) for column in places)

        # A non-regular field of three dimensions is resampled onto an
        # equally spaced grid: the peak of a thin gain layer may be flattened,
        # so the interpolated peak field is compared with the stored nodes.
        check_peak_field = not regular and len(self.axes) == 3
        interp_peak_field = 0.0
        largest, where = -np.inf, None
        for column, potential in columns:
            name = ", ".join(
                "{} = {:g} um".format(self.axes[axis], value * 1e4) for axis, value in zip(lateral, column)
            )
            if not np.all(np.isfinite(potential)):
                message = "the potential of {} at {} V is not defined along the column at {}".format(
                    self.name, self.voltage, name
                )
                cache[key] = (message, None)
                raise ValueError(message)
            field, _, det = _breakdown_along(depths, potential, cal_coefficient, my_d.temperature)
            if check_peak_field:
                interp_peak_field = max(interp_peak_field, float(np.max(np.abs(field))))
            if math.isnan(det):
                message = "the breakdown integral of {} at {} V is not a number at {}".format(
                    self.name, self.voltage, name
                )
                cache[key] = (message, None)
                raise ValueError(message)
            if det > largest:
                largest, where = det, name
        logger.info("%s at %s V: the largest breakdown integral is %.4g, at %s", self.name, self.voltage, largest, where)
        if check_peak_field:
            raw_peak_field = self._raw_peak_field()
            if raw_peak_field > 0.0 and interp_peak_field < 0.8 * raw_peak_field:
                bins = {"x": 30, "y": 30, "z": 30}
                for axis, count in (getattr(self, "interpolation_bins", None) or {}).items():
                    if axis in bins:
                        bins[axis] = int(count)
                logger.warning(
                    "%s at %s V: the non-regular 3D field is resampled onto an equally spaced "
                    "grid by inverse-distance interpolation (bin counts %s), which can flatten a "
                    "thin gain layer: the interpolated peak field is %.4g V/cm against %.4g V/cm "
                    "estimated from the stored nodes, so the breakdown integral may be underestimated",
                    self.name, self.voltage,
                    ", ".join("{}={}".format(axis, bins[axis]) for axis in self.axes),
                    interp_peak_field, raw_peak_field,
                )
        if largest >= 1:
            message = "{} breaks down at {} V: the breakdown integral is {:.4g} at {}, not below 1".format(
                self.name, self.voltage, largest, where
            )
            cache[key] = (message, None)
            raise ValueError(message)
        cache[key] = (None, float(largest))
        return float(largest)

    def with_placement(self, placement: Placement) -> "DevsimField":
        """Lightweight shallow view of this loaded field under another `Placement`."""
        view = copy.copy(self)
        view.placement = placement
        view._explicit_placement = placement
        return view


class AssembledField:
    """Multi-section field assembling placed `DevsimField` views for a device layout."""

    def __init__(self, name: str, sections, *, active_depth_um: float | None = None):
        items = tuple((str(section_name), section_field) for section_name, section_field in sections)
        if not items:
            raise ValueError(f"{name}: AssembledField requires at least one placed section")
        self.name = name
        self.sections = items
        self._end_notes: tuple[tuple[StripRow, str, str], ...] = ()
        if len(dict(items)) != len(items):
            raise ValueError(f"{name}: duplicate placed section")
        base = items[0][1]
        for label, placed in items:
            if placed.placement.mirrored:
                raise ValueError(f"{label}: mirror symmetry is unproven for central strip assembly")
            if not placed.placement.valid_um or placed.voltage != base.voltage or placed.axes != base.axes:
                raise ValueError(f"{label}: missing coverage or inconsistent section bias/axes")
        self._base = base
        self.active_depth_um = active_depth_um
        self.axes = base.axes
        self.voltage = base.voltage
        self.read_out_contact = base.read_out_contact
        self.has_trapping = base.has_trapping
        self.cells_either_side = base.cells_either_side
        self.bounds = base.bounds
        self.pitch = base.pitch
        self.electrode_counts = base.electrode_counts
        self.placement = base.placement
        self._estimated_max_drift_times: dict = {}

    @classmethod
    def from_central_section(cls, my_d, field_directory, voltage: float | None = None, *, irradiation_flux=None) -> "AssembledField":
        """Assemble a multi-row strip device from one shared central section node."""
        depth_um = central_section_depth_um(my_d) or float(my_d.l_z)
        bias = float(my_d.voltage if voltage is None else voltage)
        flux = my_d.irradiation_flux if irradiation_flux is None else irradiation_flux
        inputs = load_json_record(Path(field_directory) / "node.json")["inputs"]
        expected = section_solve_device(my_d.device_dict, voltage=bias, irradiation_flux=flux)
        differences = changed(inputs["read"], Detector(my_d.definition_path, expected))
        for key, value in (("voltage", bias), ("irradiation_flux", flux)):
            if inputs["settings"][key] != value:
                differences.append(key)
        if differences:
            raise ValueError(f"{my_d.det_name}: incompatible central field: {', '.join(differences)}")
        base = DevsimField(
            my_d.det_name,
            bias,
            my_d.read_out_contact,
            bounds={"x": (0.0, float(my_d.l_x)), "y": (0.0, float(my_d.l_y)), "z": (0.0, depth_um)},
            field_directory=field_directory,
            pitch={"x": float(my_d.p_x)},
            electrode_counts={"x": int(my_d.x_ele_num)},
            symmetric_triangles=expected["mesh"]["2D_mesh"].get("symmetric_triangles", False),
        )
        if base.axes != ("z", "x"):
            raise ValueError(f"{my_d.det_name}: expected central axes (z, x), got {base.axes}")
        placements = central_section_placements(my_d)
        sections = [(row_name, base.with_placement(placement)) for row_name, placement in placements.items()]
        assembled = cls(my_d.det_name, sections, active_depth_um=depth_um)
        rows = layout_rows(my_d)
        layout = my_d.device_dict["layout"]
        notes = [""] * (len(rows) + 1)
        if "outer_near_pad_um" not in layout and layout.get("outer_pad_provenance"):
            for i in (0, -1):
                end = layout["rows"][i]["ends"][i]
                notes[i] = f"{end}: {layout['outer_pad_provenance']}"
        for i, boundary in enumerate(inter_row_regions(my_d), 1):
            if boundary.kind in ("unresolved", "nominal_partition"):
                notes[i] = f"{boundary.name}: {boundary.provenance}"
        assembled._end_notes = tuple(zip(rows, notes[:-1], notes[1:], strict=True))
        return assembled

    def _select(self, x: float, y: float, z: float) -> tuple[str, DevsimField]:
        for section_name, section_field in self.sections:
            try:
                if section_field.placement.valid_um:
                    section_field.placement._check_valid((x, y, z), 1.0)
                return section_name, section_field
            except OutsideSection:
                continue
        names = ", ".join(section_name for section_name, _ in self.sections)
        reason = ""
        for row, lower, upper in self._end_notes:
            if y == row.y_um[0] or row.y_um[0] < y < row.central_y_um[0]:
                reason = lower
                break
            if y == row.y_um[1] or row.central_y_um[1] < y < row.y_um[1]:
                reason = upper
                break
        raise OutsideSection(
            f"{self.name}: x, y, z = {x:.17g}, {y:.17g}, {z:.17g} um is outside all assembled "
            f"sections ({names})" + (f". {reason}" if reason else "")
        )

    def section_at(self, x: float, y: float, z: float) -> str:
        """Name of the placed section covering device coordinate `(x, y, z)` [um]."""
        return self._select(x, y, z)[0]

    def get_potential(self, x: float, y: float, z: float):
        return self._select(x, y, z)[1].get_potential(x, y, z)

    def get_e_field(self, x: float, y: float, z: float):
        return self._select(x, y, z)[1].get_e_field(x, y, z)

    def get_doping(self, x: float, y: float, z: float):
        return self._select(x, y, z)[1].get_doping(x, y, z)

    def get_trap_e(self, x: float, y: float, z: float):
        return self._select(x, y, z)[1].get_trap_e(x, y, z)

    def get_trap_h(self, x: float, y: float, z: float):
        return self._select(x, y, z)[1].get_trap_h(x, y, z)

    def get_conductive(self, x: float, y: float, z: float):
        return self._select(x, y, z)[1].get_conductive(x, y, z)

    def get_w_p(self, x: float, y: float, z: float, i: int, offset=(0.0, 0.0)):
        """Weighting potential of global, zero-based channel i."""
        if any(offset):
            raise ValueError("a placed strip channel already determines its weighting offset")
        count = self.electrode_counts["x"]
        row, strip = divmod(i, count)
        if not 0 <= row < len(self.sections):
            raise IndexError(f"channel {i} outside the assembled field")
        name, section = self._select(x, y, z)
        if name != self.sections[row][0]:
            return 0.0  # independent central regions
        pitch = self.pitch["x"]
        start = first_edge(self.bounds["x"][1], pitch, count)
        shift = start + (strip - self.cells_either_side) * pitch
        return section.get_w_p(x, y, z, 0, (shift, 0.0))

    def field_segments(self, start, end):
        return self._select(*start[:3])[1].field_segments(start, end)

    def check_breakdown(self, my_d):
        return max(section_field.check_breakdown(my_d) for _, section_field in self.sections)

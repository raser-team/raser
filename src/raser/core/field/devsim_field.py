#!/usr/bin/env python3
# -*- coding: utf-8 -*-
'''
@File    :   devsim_field.py
@Time    :   2025/11/11
@Author  :   Henry Stone, Sen Zhao, Dai Zhong
@Version :   3.0
'''

import copy
import functools
import itertools
import pickle
import os
import logging
import math
from fractions import Fraction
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
from ..device.strip_sections import local_devices, section_folder
from ..model.material import Material
from .strip_assembly import StripAssembly
from .reading import changed
from .assets import field_pickle_path
from .gradient import gradient
from .interpolation import SimplexField
from .interpolation import SolverTriangles
from .interpolation import _TetrahedralField
from .interpolation import _fraction_on
from .interpolation import _grid_data
from .interpolation import strip_triangles
from .interpolation import interpolate_1d
from .interpolation import interpolate_2d
from .interpolation import interpolate_2d_on_hull
from .interpolation import interpolate_3d
from .tetrahedra import Tetrahedra, tetrahedra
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
    return _breakdown_intervals(field, width, cal_coefficient, temperature)


def _breakdown_intervals(field, width, cal_coefficient, temperature):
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
                 pitch=None, electrode_counts=None,
                 placement=None, symmetric_triangles=False):
        self.name = device_name
        # the pitch of the read-out electrodes along x and y [um], as {"x": p_x, "y": p_y}
        self.pitch = pitch or {}
        # how many read-out electrodes the row has along x and y, as {"x": n_x, "y": n_y}
        self.electrode_counts = electrode_counts or {}
        self.voltage = voltage
        self.read_out_contact = read_out_contact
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
        return interpolate_3d(stored, axes=self.axes, locator=locator)

    def _shared_locator(self):
        """The cells of the doping, which the other scalar fields of one
        mesh share; those of the potential before a doping is read."""
        return getattr(self, "_scalar_locator", None) or self._grid_locator

    def set_doping(self, file):
        what = "net doping"
        stored, ranges = self._stored(file, what)
        self._check_mesh_against_device(ranges, what, file)
        self.Doping = self._interpolate(stored, on_hull=True, locator=self._grid_locator)
        # The potential of a mesh with several regions of one material is
        # stored once per shared node, the other fields once per region:
        # those read the cells the doping has, not the potential's.
        self._scalar_locator = (
            getattr(self.Doping, "locator", None) or self._grid_locator
        )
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
        self._simplex_field = potential if isinstance(potential, SimplexField) else None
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
            potentials.append(self._interpolate(stored, locator=self._shared_locator()))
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
        self.TrappingRate_p = self._interpolate(
            stored, on_hull=True, locator=self._shared_locator()
        )
        self.trap_p_ranges = ranges
        self._trap_p_file = file

    def set_trap_n(self, file):
        what = "electron trapping rate"
        stored, ranges = self._stored(file, what)
        self._check_mesh_against_device(ranges, what, file)
        self.TrappingRate_n = self._interpolate(
            stored, on_hull=True, locator=self._shared_locator()
        )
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
        elif points.shape[1] == 3 and _grid_data(points, stored["values"])[1] is None:
            self.conductive_cells = tetrahedra(stored, points, self._shared_locator())
        else:
            self.conductive_cells = Delaunay(points)
        if points.shape[1] > 1:
            self._cell_conducts = self.conductive_values[self.conductive_cells.simplices].all(axis=1)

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
        """Yield in-mesh fractions of a segment in um and the field at the
        first and the last end of each piece: the same vector in a cell of
        constant field, the two ends of a recovered linear field otherwise."""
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
        given = [[float(x) for x in point[:3]] for point in (start, end)]
        start, stop = (
            np.array(placement.to_section(*point, repeat=False)) for point in given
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

        # A tetrahedral piece places an end near a vertex again, rounded once
        # from the exact fraction of the given path in um, as a point query
        # there would be: the path in cm may miss a vertex the path in um crosses.
        tetrahedral = isinstance(self._simplex_field, _TetrahedralField)

        def place_at(fraction, low, high, shifts):
            if fraction == 0:
                at = Fraction(low)
            elif fraction == 1:
                at = Fraction(high)
            else:
                at = Fraction(low) + (Fraction(high) - Fraction(low)) * Fraction(fraction)
            if at == 0 or at == 1:
                point = given[int(at)]
            else:
                point = [
                    float(Fraction(a) + at * (Fraction(b) - Fraction(a)))
                    for a, b in zip(*given)
                ]
            shifted = np.array(placement.to_section(*point, repeat=False)) + shifts
            if placement.repeats:
                # inside a pitch an end is folded as a point query folds it;
                # an end on the far side of a cut keeps its own piece's copy
                # an axis the path does not move along has no cut to keep a
                # side of: it is folded as a point query folds it
                folded = np.array(placement.to_section(*point, repeat=True))
                for repeat in placement.repeats:
                    index = self.axes.index(repeat.axis)
                    i = "xyz".index(repeat.axis)
                    if (
                        given[0][i] == given[1][i]
                        or abs(folded[index] - shifted[index]) < 0.5 * repeat.pitch_cm
                    ):
                        shifted[index] = folded[index]
            return shifted

        # A vertex in cm is on the given path where the exact inverse of the
        # placement puts it on that path in um, or, the inverse of a rounded
        # scale being inexact, where it lies on that path in cm unfolded; it
        # is read there only where an end placed at that fraction is it.
        # Along an axis the path does not move, it is on the path only where
        # it equals the end in cm.
        # Only tetrahedra use vertex_fraction. Keep Fraction's rejection of
        # non-finite endpoints even when there is no vertex to match.
        if tetrahedral or not all(map(math.isfinite, itertools.chain(*given))):
            origin_um = [Fraction(x) for x in given[0]]
            span_um = [Fraction(b) - a for a, b in zip(origin_um, given[1])]
            lead_um = max(range(3), key=lambda i: abs(span_um[i]))
            origin_cm = [Fraction(x) for x in start.tolist()]
            span_cm = [Fraction(b) - a for a, b in zip(origin_cm, stop.tolist())]
            lead_cm = max(range(len(span_cm)), key=lambda j: abs(span_cm[j]))
            repeated = {repeat.axis: repeat for repeat in placement.repeats}
            mirrored = set(placement.mirrored)
            moves = [
                (
                    Fraction(placement.reference_um["xyz".index(axis)] / 1e4),
                    -1 if axis in mirrored else 1,
                    Fraction(placement.origin_cm[j] if placement.origin_cm else 0.0),
                )
                for j, axis in enumerate(self.axes)
            ]

        def vertex_fraction(corner, low, high, first, copies, place):
            vertex = list(origin_um)
            unfolded = list(origin_cm)
            for j, axis in enumerate(self.axes):
                i = "xyz".index(axis)
                if span_um[i] == 0:
                    if corner[j] != first[j]:
                        return None
                    continue
                u = Fraction(corner[j])
                repeat = repeated.get(axis)
                if repeat is not None:
                    u = (
                        u
                        - Fraction(repeat.origin_cm)
                        + Fraction(repeat.first_cm)
                        + copies[j] * Fraction(repeat.pitch_cm)
                    )
                    r = u
                else:
                    r0, sign, u0 = moves[j]
                    r = r0 + sign * (u - u0)
                vertex[i] = r * 10000
                unfolded[j] = u
            for at in (
                _fraction_on(vertex, origin_um, span_um, lead_um),
                _fraction_on(unfolded, origin_cm, span_cm, lead_cm)
                if span_cm[lead_cm]
                else None,
            ):
                if at is None:
                    continue
                at = (at - Fraction(low)) / (Fraction(high) - Fraction(low))
                if 0 <= at <= 1 and np.array_equal(place(at), corner):
                    return at
            return None

        boundaries = sorted(cuts)
        for low, high in zip(boundaries, boundaries[1:]):
            first = start.copy() if low == 0.0 else start + low * delta
            last = stop.copy() if high == 1.0 else start + high * delta
            shifts = np.zeros(len(self.axes))
            copies = [0] * len(self.axes)
            for repeat in placement.repeats:
                index = self.axes.index(repeat.axis)
                origin, pitch = repeat.first_cm, repeat.pitch_cm
                copy = math.floor(((first[index] + last[index]) / 2 - origin) / pitch)
                shifts[index] = repeat.origin_cm - origin - copy * pitch
                copies[index] = copy
            if placement.repeats:
                # both ends in the copy of the cell a point query reads, before
                # the cells of the piece are found: inside a pitch, folded
                first = place_at(0.0, low, high, shifts)
                last = place_at(1.0, low, high, shifts)
            if tetrahedral:
                pieces = segments(
                    first,
                    last,
                    place_at=functools.partial(
                        place_at, low=low, high=high, shifts=shifts
                    ),
                    vertex_fraction=functools.partial(
                        vertex_fraction,
                        low=low,
                        high=high,
                        first=first,
                        copies=copies,
                        place=functools.partial(
                            place_at, low=low, high=high, shifts=shifts
                        ),
                    ),
                )
            else:
                pieces = segments(first, last)
            for a, b, at_first, at_last in pieces:
                vector = list(placement.to_device_vector(at_first))
                if at_last is not at_first:
                    yield (
                        low + (high - low) * a,
                        low + (high - low) * b,
                        vector,
                        list(placement.to_device_vector(at_last)),
                    )
                else:
                    yield low + (high - low) * a, low + (high - low) * b, vector, vector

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
            if isinstance(self.conductive_cells, Tetrahedra):
                cell, _ = self.conductive_cells.locate(place)
            else:
                cell = int(self.conductive_cells.find_simplex(place))
            if cell >= 0:
                return bool(self._cell_conducts[cell])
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

    def _tetrahedral_columns(self, depth, lateral, depths):
        """Yield axial fields and widths in cm at each distinct lateral node."""
        span = depths[-1] - depths[0]
        for column in np.unique(self.potential_points[:, lateral], axis=0):
            start = np.empty(3)
            start[lateral] = column
            start[depth] = depths[0]
            end = start.copy()
            end[depth] = depths[-1]
            fields = []
            widths: list[float] = []
            previous = 0.0
            for low, high, at_low, at_high in self.Potential.segments(start, end):
                if low - previous > 1e-12 and widths:
                    fields.append(0.0)
                    widths.append((low - previous) * span)
                # The recovered field is linear along a piece. Where its depth
                # component changes sign, split at the zero so each part keeps
                # its own direction instead of a middle value near zero.
                a, b = at_low[depth], at_high[depth]
                parts: tuple[tuple[float, float, float], ...]
                if a < 0 < b or b < 0 < a:
                    cut = low + a / (a - b) * (high - low)
                    parts = ((low, cut, a / 2), (cut, high, b / 2))
                else:
                    parts = ((low, high, (a + b) / 2),)
                # A zero field at an end of the piece separates the runs on
                # its two sides even when both have one sign: a zero-width
                # zero-field interval keeps that bound and adds no length;
                # a zero interval just before already keeps it.
                if a == 0.0 and widths and fields[-1] != 0.0:
                    fields.append(0.0)
                    widths.append(0.0)
                for first, last, value in parts:
                    fields.append(value)
                    widths.append((last - first) * span)
                if b == 0.0:
                    fields.append(0.0)
                    widths.append(0.0)
                previous = high
            # no run follows a zero mark at the end of the column
            if widths and (fields[-1], widths[-1]) == (0.0, 0.0):
                fields.pop()
                widths.pop()
            yield column, np.array(fields), np.array(widths)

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
        coordinates, grid = _grid_data(self.potential_points, self.potential_values)
        if grid is not None:
            # A regular mesh: every column is a line of nodes, with the
            # potential the solve stored at them.
            grid = np.moveaxis(grid, depth, -1)
            columns = (
                ([coordinates[axis][i] for axis, i in zip(lateral, index)], grid[index])
                for index in itertools.product(*(range(len(coordinates[axis])) for axis in lateral))
            )
        elif len(self.axes) == 2:
            places = itertools.product(*(coordinates[axis] for axis in lateral))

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

        if grid is None and len(self.axes) == 3:
            profiles = self._tetrahedral_columns(depth, lateral, depths)
        else:
            profiles = ((column, potential, None) for column, potential in columns)
        largest, where = -np.inf, None
        for column, values, widths in profiles:
            name = ", ".join(
                "{} = {:g} um".format(self.axes[axis], value * 1e4) for axis, value in zip(lateral, column)
            )
            if not np.all(np.isfinite(values)):
                message = "the potential of {} at {} V is not defined along the column at {}".format(
                    self.name, self.voltage, name
                )
                cache[key] = (message, None)
                raise ValueError(message)
            if widths is None:
                _, _, det = _breakdown_along(
                    depths, values, cal_coefficient, my_d.temperature
                )
            else:
                _, _, det = _breakdown_intervals(
                    values, widths, cal_coefficient, my_d.temperature
                )
            if math.isnan(det):
                message = "the breakdown integral of {} at {} V is not a number at {}".format(
                    self.name, self.voltage, name
                )
                cache[key] = (message, None)
                raise ValueError(message)
            if det > largest:
                largest, where = det, name
        logger.info("%s at %s V: the largest breakdown integral is %.4g, at %s", self.name, self.voltage, largest, where)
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
        self.joined: StripAssembly | None = None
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
        local_fields = {}
        for kind, local in local_devices(my_d.device_dict, inputs["settings"]).items():
            folder = section_folder(Path(field_directory).resolve(), local)
            record = load_json_record(folder / "node.json")
            if (record["state"] != "done" or record["inputs"]["section"] != local
                    or record["inputs"]["settings"] != inputs["settings"]):
                raise ValueError(f"{my_d.det_name}: incompatible {kind} field at {folder}")
            field = DevsimField(
                local["det_name"], bias, local["read_out_contact"],
                bounds={"x": (0.0, local["l_x"]), "z": (0.0, depth_um)},
                field_directory=folder,
            )
            if field.axes != base.axes or field.has_trapping != base.has_trapping:
                raise ValueError(f"{my_d.det_name}: inconsistent {kind} axes or trapping")
            local_fields[kind] = field
        if local_fields:
            assembled.joined = StripAssembly(my_d, base, local_fields)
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
        if self.joined is not None:
            return self.joined.section_at(x, y, z)
        return self._select(x, y, z)[0]

    def get_potential(self, x: float, y: float, z: float):
        if self.joined is not None:
            return self.joined.scalar("get_potential", x, y, z)
        return self._select(x, y, z)[1].get_potential(x, y, z)

    def get_e_field(self, x: float, y: float, z: float):
        if self.joined is not None:
            return self.joined.electric(x, y, z)
        return self._select(x, y, z)[1].get_e_field(x, y, z)

    def get_doping(self, x: float, y: float, z: float):
        if self.joined is not None:
            return self.joined.scalar("get_doping", x, y, z)
        return self._select(x, y, z)[1].get_doping(x, y, z)

    def get_trap_e(self, x: float, y: float, z: float):
        if self.joined is not None:
            return self.joined.scalar("get_trap_e", x, y, z)
        return self._select(x, y, z)[1].get_trap_e(x, y, z)

    def get_trap_h(self, x: float, y: float, z: float):
        if self.joined is not None:
            return self.joined.scalar("get_trap_h", x, y, z)
        return self._select(x, y, z)[1].get_trap_h(x, y, z)

    def get_conductive(self, x: float, y: float, z: float):
        if self.joined is not None:
            return self.joined.scalar("get_conductive", x, y, z)
        return self._select(x, y, z)[1].get_conductive(x, y, z)

    def get_w_p(self, x: float, y: float, z: float, i: int, offset=(0.0, 0.0)):
        """Weighting potential of global, zero-based channel i."""
        if any(offset):
            raise ValueError("a placed strip channel already determines its weighting offset")
        count = self.electrode_counts["x"]
        row, strip = divmod(i, count)
        if not 0 <= row < len(self.sections):
            raise IndexError(f"channel {i} outside the assembled field")
        if self.joined is not None:
            return self.joined.weighting(x, y, z, row, strip)
        name, section = self._select(x, y, z)
        if name != self.sections[row][0]:
            return 0.0  # independent central regions
        pitch = self.pitch["x"]
        start = first_edge(self.bounds["x"][1], pitch, count)
        shift = start + (strip - self.cells_either_side) * pitch
        return section.get_w_p(x, y, z, 0, (shift, 0.0))

    def field_segments(self, start, end):
        if self.joined is not None:
            return self.joined.field_segments(start, end)
        return self._select(*start[:3])[1].field_segments(start, end)

    def check_breakdown(self, my_d):
        fields = [self._base]
        if self.joined is not None:
            fields.extend(self.joined.fields.values())
        else:
            fields.extend(field for _, field in self.sections[1:])
        return max(field.check_breakdown(my_d) for field in fields)

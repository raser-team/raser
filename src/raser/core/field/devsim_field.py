#!/usr/bin/env python3
# -*- coding: utf-8 -*-
'''
@File    :   devsim_field.py
@Time    :   2025/11/11
@Author  :   Henry Stone, Sen Zhao, Dai Zhong
@Version :   3.0
'''

import itertools
import pickle
import os
import logging
import math
import re
from pathlib import Path
from typing import NoReturn

import numpy as np
import ROOT
from scipy.spatial import Delaunay
from scipy.spatial import cKDTree
from ..model.material import Material
from .assets import field_pickle_path
from .gradient import gradient
from .interpolation import SimplexField
from .interpolation import interpolate_1d
from .interpolation import interpolate_2d
from .interpolation import interpolate_3d
from .interpolation import resampled_axes_3d
from .solved import load_json_record
from .solved import trapping_record_at
from raser.supports.paths import project_path
ROOT.gROOT.SetBatch(True)

verbose = 0
logger = logging.getLogger(__name__)


# 缓存配置常量
max_size = 50000  # 50 mm
resolution_default_1d = {'z': 0.05, 'x': 10000.0, 'y': 10000.0} 
resolution_default_2d = {'z': 0.1, 'x': 0.5, 'y': 10000.0}
resolution_default_plugin_2d = {'x': 0.1, 'y': 0.1, 'z': 10000.0}
resolution_default_3d = {'z': 0.5, 'x': 1, 'y': 1}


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
        # electrons drift along the field, towards larger depths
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


class DevsimField:
    def __init__(self, device_name, voltage, read_out_contact, irradiation_flux=0,
                 bounds=None, resolution=None, field_set="default", field_directory=None,
                 interpolation_bins=None, pitch=None, electrode_counts=None):
        self.name = device_name
        # the pitch of the read-out electrodes along x and y [um], as {"x": p_x, "y": p_y}
        self.pitch = pitch or {}
        # how many read-out electrodes the row has along x and y, as {"x": n_x, "y": n_y}
        self.electrode_counts = electrode_counts or {}
        self.voltage = voltage
        self.irradiation_flux = irradiation_flux
        self.read_out_contact = read_out_contact
        self.interpolation_bins = interpolation_bins

        self.bounds = bounds or {}
        
        # 初始化缓存字典
        self.e_field_cache = {}
        self.doping_cache = {}
        self.w_p_cache = {}
        self.trap_h_cache = {}  # 空穴陷阱率缓存
        self.trap_e_cache = {}  # 电子陷阱率缓存
        
        # 缓存统计
        self._cache_stats = {
            'hits': 0, 'misses': 0, 'errors': 0, 'fallbacks': 0,
            'trap_h_hits': 0, 'trap_h_misses': 0,
            'trap_e_hits': 0, 'trap_e_misses': 0,
        }

        explicit_directory = field_directory is not None
        path = str(
            Path(field_directory)
            if explicit_directory
            else project_path("field", field_set)
        ) + os.sep

        # The weighting potential of each read-out electrode at the bias of the field.
        WeightingPotentialFiles = []
        for contact in read_out_contact:
            WeightingPotentialFiles.append(path + "weightingfield/{}/Potential_{}V.pkl".format(contact['name'], voltage))

        # TODO: Select assets only through an explicit field set.
        if irradiation_flux != 0 and field_set == "default" and not explicit_directory:
            path = str(project_path("field", str(irradiation_flux))) + os.sep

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

        # 初始化缓存相关属性
        if len(self.axes) == 1:
            resolution_default = resolution_default_1d
        elif self.axes == ("x", "y"):
            resolution_default = resolution_default_plugin_2d
        elif len(self.axes) == 2:
            resolution_default = resolution_default_2d
        else:
            resolution_default = resolution_default_3d

        try:
            self.resolution = resolution or resolution_default
            # 验证字典中的所有分辨率值
            for key, value in self.resolution.items():
                try:
                    float_value = float(value)
                    if float_value <= 0:
                        self.resolution[key] = resolution_default[key]
                    else:
                        self.resolution[key] = float_value
                except (TypeError, ValueError):
                    self.resolution[key] = resolution_default[key]
        except (TypeError, AttributeError):
            # 如果resolution不是字典，使用默认值
            logger.warning("Invalid resolution format, using default resolution: {}".format(resolution_default))
            self.resolution = resolution_default
        
        DopingFile = None
        doping_file_pattern = re.compile(r'^NetDoping_(-?\d+\.?\d*)V\.pkl$')
        for filename in os.listdir(path):
            if doping_file_pattern.match(filename):
                DopingFile = path + filename
                # example: DopingFile = path + "NetDoping_0V.pkl"
                break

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

        self.set_doping(DopingFile) #self.Doping
        self.set_potential(PotentialFile) #self.Potential, self.x_efield, self.y_efield, self.z_efield
        if self.has_trapping:
            self.set_trap_p(TrappingRate_pFile) # self.TrappingRate_p
            self.set_trap_n(TrappingRate_nFile) # self.TrappingRate_n
        else:
            self.TrappingRate_p = None
            self.TrappingRate_n = None
        self.set_w_p(WeightingPotentialFiles) #self.weighting_potential[]
        self.set_conductive(ConductiveFile) # self.conductive_nodes, self.conductive_values
        self._check_mesh_against_pitch()
        self._check_mesh_against_device()
        
        logger.info(f"DevsimField initialization complete, resolution: {self.resolution} um")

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
        if stored['metadata']['dimension'] < len(self.axes):
            raise ValueError(
                "the {} in {} has {} dimensions, the field has {}".format(
                    what, file, stored['metadata']['dimension'], len(self.axes)
                )
            )
        return stored

    def set_doping(self, DopingFile):
        DopingNotUniform = self._stored(DopingFile, "net doping")
        
        if DopingNotUniform['metadata']['dimension'] == 1:
            DopingUniform = interpolate_1d(DopingNotUniform)
        elif DopingNotUniform['metadata']['dimension'] == 2:
            DopingUniform = interpolate_2d(DopingNotUniform)
        elif DopingNotUniform['metadata']['dimension'] == 3:
            DopingUniform = interpolate_3d(
                DopingNotUniform, bins=self.interpolation_bins, axes=self.axes
            )

        self.Doping = DopingUniform

    def set_potential(self, PotentialFile):
        PotentialNotUniform = self._stored(PotentialFile, "potential")
        self._potential_triangles = None
        self._simplex_field = None
        
        if PotentialNotUniform['metadata']['dimension'] == 1:
            PotentialUniform = interpolate_1d(PotentialNotUniform)
        elif PotentialNotUniform['metadata']['dimension'] == 2:
            self._potential_triangles = Delaunay(PotentialNotUniform['points'])
            PotentialUniform = interpolate_2d(PotentialNotUniform, triangles=self._potential_triangles)
        elif PotentialNotUniform['metadata']['dimension'] == 3:
            PotentialUniform = interpolate_3d(
                PotentialNotUniform, bins=self.interpolation_bins, axes=self.axes
            )

        self.Potential = PotentialUniform
        # The ends of the mesh along each of its axes, in cm.
        points = np.asarray(PotentialNotUniform['points'], dtype=float).reshape(
            len(PotentialNotUniform['points']), -1
        )
        self.potential_ranges = list(zip(points.min(axis=0).tolist(), points.max(axis=0).tolist()))
        self.potential_points = points
        self.potential_values = np.asarray(PotentialNotUniform['values'], dtype=float)
        # what was derived from the potential before belongs to the old one
        self.e_field_cache = {}
        self._estimated_max_drift_times = {}
        self._breakdown_cache = {}
        self._planar_gain = None

    def set_w_p(self, WeightingPotentialFiles):
        self.WeightingPotential = []
        self._weighting_ranges_list = []
        for i in range(len(self.read_out_contact)):
            WeightingPotentialFile = field_pickle_path(
                os.path.dirname(WeightingPotentialFiles[i]), "Potential", self.voltage
            )
            WeightingPotentialNotUniform = self._stored(
                WeightingPotentialFile,
                "weighting potential of {}".format(self.read_out_contact[i]['name']),
            )
            
            if WeightingPotentialNotUniform['metadata']['dimension'] == 1:
                WeightingPotentialUniform = interpolate_1d(WeightingPotentialNotUniform)
            elif WeightingPotentialNotUniform['metadata']['dimension'] == 2:
                WeightingPotentialUniform = interpolate_2d(WeightingPotentialNotUniform)
            elif WeightingPotentialNotUniform['metadata']['dimension'] == 3:
                WeightingPotentialUniform = interpolate_3d(
                    WeightingPotentialNotUniform,
                    bins=self.interpolation_bins,
                    axes=self.axes,
                )

            self.WeightingPotential.append(WeightingPotentialUniform)
            points = np.asarray(WeightingPotentialNotUniform['points'], dtype=float).reshape(
                len(WeightingPotentialNotUniform['points']), -1
            )
            ranges = list(zip(points.min(axis=0).tolist(), points.max(axis=0).tolist()))
            self._weighting_ranges_list.append(ranges)
            if i == 0:  # the ends of its mesh along each axis, in cm
                self.weighting_ranges = ranges
                # Cells of the row on either side of the electrode's own: what
                # the solve stored, or what the device lists for a potential
                # that was not solved here.
                self.cells_either_side = WeightingPotentialNotUniform['metadata'].get(
                    'cells_either_side', self.read_out_contact[0].get('x_span', 0)
                )
    
    def set_trap_p(self, TrappingRate_pFile):
        TrappingRate_pNotUniform = self._stored(TrappingRate_pFile, "hole trapping rate")
        
        if TrappingRate_pNotUniform['metadata']['dimension'] == 1:
            TrappingRate_pUniform = interpolate_1d(TrappingRate_pNotUniform)
        elif TrappingRate_pNotUniform['metadata']['dimension'] == 2:
            TrappingRate_pUniform = interpolate_2d(TrappingRate_pNotUniform)
        elif TrappingRate_pNotUniform['metadata']['dimension'] == 3:
            TrappingRate_pUniform = interpolate_3d(
                TrappingRate_pNotUniform, bins=self.interpolation_bins, axes=self.axes
            )

        self.TrappingRate_p = TrappingRate_pUniform
    
    def set_trap_n(self, TrappingRate_nFile):
        TrappingRate_nNotUniform = self._stored(TrappingRate_nFile, "electron trapping rate")
        
        if TrappingRate_nNotUniform['metadata']['dimension'] == 1:
            TrappingRate_nUniform = interpolate_1d(TrappingRate_nNotUniform)
        elif TrappingRate_nNotUniform['metadata']['dimension'] == 2:
            TrappingRate_nUniform = interpolate_2d(TrappingRate_nNotUniform)
        elif TrappingRate_nNotUniform['metadata']['dimension'] == 3:
            TrappingRate_nUniform = interpolate_3d(
                TrappingRate_nNotUniform, bins=self.interpolation_bins, axes=self.axes
            )

        self.TrappingRate_n = TrappingRate_nUniform
        

    def set_conductive(self, ConductiveFile):
        stored = self._stored(ConductiveFile, "conductive part")
        points = np.asarray(stored['points'], dtype=float).reshape(len(stored['points']), -1)
        self.conductive_nodes = cKDTree(points)
        self.conductive_values = np.asarray(stored['values']) > 0.5
        # The cells of the mesh: the intervals between its nodes in one
        # dimension, the simplices that join its nodes otherwise.
        if points.shape[1] == 1:
            self.conductive_order = np.argsort(points[:, 0])
            self.conductive_line = points[self.conductive_order, 0]
        else:
            self.conductive_cells = Delaunay(points)

    def _along_axes(self, x, y, z):
        """A position, as the coordinates the field files are stored in."""
        position = {"x": x, "y": y, "z": z}
        return [position[axis] for axis in self.axes]

    def _folded_axes(self):
        """The axes along which the device is wider than the mesh of its
        electric field, each with the edges of that mesh [cm], the edge of
        the first read-out electrode the cells are counted from, (l - n p) / 2
        from the edge of the device as core/current places the electrodes
        [cm], and the pitch [cm].

        Only a device that lists one read-out electrode for a row of equal
        ones has such axes: its field repeats from one pitch to the next.
        """
        if len(self.read_out_contact) != 1:
            return []
        folded = []
        for axis, (low, high) in zip(self.axes, self.potential_ranges):
            bounds = self.bounds.get(axis)
            if axis == "z" or bounds is None or len(bounds) == 0 or None in bounds:
                continue
            start, end = (edge * 1e-4 for edge in bounds)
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
                first = start + ((end - start) - int(self.electrode_counts[axis]) * pitch) / 2
                folded.append((axis, low, high, first, pitch))
        return folded

    def _check_mesh_against_pitch(self):
        """The mesh of the electric field against the pitch of the read-out
        electrodes, when the field is loaded.

        Along x and y the mesh spans at least one pitch. Where the device is
        wider than the mesh, which then is of some cells of a row, the mesh
        spans a whole number of pitches. Where one read-out electrode stands
        for a row of equal ones, core/current moves each electrode of the
        row onto the weighting potential of that one, which is solved on
        the cell of the electrode and s cells on either side of it: along x
        and y its mesh spans 2 s + 1 pitches and starts at 0, whether or not
        the device is wider than the mesh. Otherwise a ValueError names the device, the
        axis, the span of the mesh and the pitch.
        """
        for axis, (low, high) in zip(self.axes, self.potential_ranges):
            if axis == "z" or axis not in self.pitch:
                continue
            pitch = float(self.pitch[axis]) * 1e-4
            if high - low < pitch * (1 - 1e-6):
                raise ValueError(
                    "the mesh of the field of {} at {} V spans {:g} um along {}, less than the pitch, {:g} um: "
                    "the mesh has to hold a whole cell, the half electrodes at its edges with it".format(
                        self.name, self.voltage, (high - low) * 1e4, axis, pitch * 1e4
                    )
                )
        for axis, low, high, _, pitch in self._folded_axes():
            cells = (high - low) / pitch
            if abs(cells - round(cells)) > 1e-6 * cells:
                raise ValueError(
                    "the mesh of the field of {} at {} V spans {:g} um along {}, which is {:g} pitches of {:g} um: "
                    "a mesh narrower than the device has to span a whole number of pitches".format(
                        self.name, self.voltage, (high - low) * 1e4, axis, cells, pitch * 1e4
                    )
                )
        if len(self.read_out_contact) != 1:
            return
        for axis in self.axes:
            if axis == "z" or axis not in self.pitch:
                continue
            pitch = float(self.pitch[axis]) * 1e-4
            either_side = int(
                (self.cells_either_side if axis == "x" else self.read_out_contact[0].get("y_span", 0)) or 0
            )
            w_low, w_high = self.weighting_ranges[self.axes.index(axis)]
            should = (2 * either_side + 1) * pitch
            if abs((w_high - w_low) - should) > 1e-6 * should:
                raise ValueError(
                    "the weighting potential of {} at {} V spans {:g} um along {}, the pitch is {:g} um "
                    "with {} cells on either side: it should span {:g} um".format(
                        self.name, self.voltage, (w_high - w_low) * 1e4, axis, pitch * 1e4,
                        either_side, should * 1e4,
                    )
                )
            if abs(w_low) > 1e-6 * pitch:
                raise ValueError(
                    "the weighting potential of {} at {} V starts at {:g} um along {}, spans {:g} um and the pitch "
                    "is {:g} um: core/current moves each electrode onto a row of electrodes laid out at the pitch from 0".format(
                        self.name, self.voltage, w_low * 1e4, axis, (w_high - w_low) * 1e4, pitch * 1e4
                    )
                )

    def _check_mesh_against_device(self):
        """The mesh of the electric field against the device, when the field
        is loaded.

        A position in the device is a position in the field: both are
        counted from a corner of the device. Along every axis of the mesh
        whose bounds are given, the mesh starts where the device does; where
        the field is not taken back by the pitch it reaches the far end of
        the device, and may go on beyond it, as into a substrate. An end that
        the bounds do not give is left unchecked. Otherwise a ValueError
        names the device, the axis, the end of the mesh and that of the
        device.
        """
        folded = {axis for axis, *_ in self._folded_axes()}
        for axis, (low, high) in zip(self.axes, self.potential_ranges):
            ends = self.bounds.get(axis)
            if ends is None or len(ends) == 0:
                continue
            raw_start, raw_end = ends
            start = float(raw_start) if raw_start is not None else None
            end = float(raw_end) if raw_end is not None else None
            if start is not None and end is not None:
                tolerance = 1e-6 * (end - start) * 1e-4
            else:
                # one end only: the check keeps to the span of the mesh
                tolerance = 1e-6 * (high - low)
            if start is not None and abs(low - start * 1e-4) > tolerance:
                raise ValueError(
                    "the field of {} at {} V starts at {:g} um along {}, the device at {:g} um: a position in the "
                    "device is a position in the field, both from a corner of the device".format(
                        self.name, self.voltage, low * 1e4, axis, start
                    )
                )
            if (
                end is not None
                and axis not in folded
                and high < end * 1e-4 - tolerance
            ):
                raise ValueError(
                    "the field of {} at {} V ends at {:g} um along {}, short of the device, which ends at {:g} um".format(
                        self.name, self.voltage, high * 1e4, axis, end
                    )
                )

    def _in_the_cell(self, x, y, z):
        """A position in cm, as the coordinates of the solved electric field.

        The electric field of a row of equal electrodes repeats from one to
        the next. Where the device is wider than the mesh the field was
        solved on, a position is taken back into one cell of that mesh, the
        middle one if it holds several. A cell is one pitch wide.
        """
        position = {"x": x, "y": y, "z": z}
        for axis, low, high, start, pitch in self._folded_axes():
            middle = round((high - low) / pitch) // 2
            position[axis] = low + middle * pitch + (position[axis] - start) % pitch
        return [position[axis] for axis in self.axes]

    def get_doping(self, x, y, z):
        """
        input: position in um
        output: doping in cm^-3
        """
        x, y, z = x/1e4, y/1e4, z/1e4 # um to cm
        return self.Doping(*self._in_the_cell(x, y, z))
    
    def get_potential(self, x, y, z):
        """
        input: position in um
        output: potential in V
        """
        x, y, z = x/1e4, y/1e4, z/1e4 # um to cm
        return self.Potential(*self._in_the_cell(x, y, z))
    
    def get_e_field(self, x, y, z):
        """
        input: position in um
        output: intensity in V/cm
        """ 
        x, y, z = x / 1e4, y / 1e4, z / 1e4  # um to cm

        nabla_U = gradient(self.Potential, self._in_the_cell(x, y, z), self.potential_ranges)
        E = {axis: -1 * component for axis, component in zip(self.axes, nabla_U)}
        return (E.get("x", 0), E.get("y", 0), E.get("z", 0))

    def field_segments(self, start, end):
        """Yield in-mesh fractions and cell fields for a 2D/3D segment in um."""
        if self._simplex_field is None:
            mesh = self._potential_triangles
            if mesh is None:
                mesh = Delaunay(self.potential_points)
            self._simplex_field = SimplexField(mesh, self.potential_values)

        indices = ["xyz".index(axis) for axis in self.axes]
        start = np.asarray(start)[indices] / 1e4
        delta = np.asarray(end)[indices] / 1e4 - start
        cuts = {0.0, 1.0}
        folded = self._folded_axes()
        for axis, _, _, origin, pitch in folded:
            index = self.axes.index(axis)
            if delta[index] == 0:
                continue
            lo, hi = sorted((start[index], start[index] + delta[index]))
            for k in range(math.floor((lo - origin) / pitch) + 1, math.ceil((hi - origin) / pitch)):
                cuts.add((origin + k * pitch - start[index]) / delta[index])

        boundaries = sorted(cuts)
        for low, high in zip(boundaries, boundaries[1:]):
            first = start + low * delta
            last = start + high * delta
            for axis, mesh_low, mesh_high, origin, pitch in folded:
                index = self.axes.index(axis)
                copy = math.floor(((first[index] + last[index]) / 2 - origin) / pitch)
                shift = mesh_low + round((mesh_high - mesh_low) / pitch) // 2 * pitch - origin - copy * pitch
                first[index] += shift
                last[index] += shift
            for a, b, field in self._simplex_field.segments(first, last):
                vector = [0.0, 0.0, 0.0]
                for index, component in zip(indices, field):
                    vector[index] = component
                yield low + (high - low) * a, low + (high - low) * b, vector

    def get_w_p(self, x, y, z, i): # used in cal current
        if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(z)):
            return 0.0
        x, y, z = x/1e4, y/1e4, z/1e4 # um to cm
        place = self._along_axes(x, y, z)
        ranges_list = getattr(self, "_weighting_ranges_list", None)
        if ranges_list is not None and i < len(ranges_list):
            ranges = ranges_list[i]
        else:
            ranges = getattr(self, "weighting_ranges", None)
        if ranges is not None:
            place = [min(max(value, low), high) for value, (low, high) in zip(place, ranges)]
        U_w = self.WeightingPotential[i](*place)

        # exclude non-physical values
        if U_w < 0:
            if verbose > 0:
                print('U_w is negative at',x*1e4,y*1e4,z*1e4,i,'as',U_w)
            return 0
        elif U_w > 1:
            if verbose > 0:
                print('U_w is greater than 1 at',x*1e4,y*1e4,z*1e4,i,'as',U_w)
            return 1
        elif U_w != U_w:
            if verbose > 0:
                print('U_w is nan at',x*1e4,y*1e4,z*1e4,i)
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
        x, y, z = x/1e4, y/1e4, z/1e4 # um to cm
        place = self._in_the_cell(x, y, z)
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
        x, y, z = x/1e4, y/1e4, z/1e4 # um to cm
        return self.TrappingRate_n(*self._in_the_cell(x, y, z))

    def get_trap_h(self, x, y, z):
        """
        input: position in um
        output: hole trapping rate in s^-1
        """
        if self.TrappingRate_p is None:
            self._require_trapping("hole")
        x, y, z = x/1e4, y/1e4, z/1e4 # um to cm
        return self.TrappingRate_p(*self._in_the_cell(x, y, z))

    # 缓存方法
    _planar_gain = None

    def planar_gain(self, my_d):
        """Gain of a planar device for the pairs made in its bulk: on the side
        of the gain layer that is away from the face the layer lies at."""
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
        # b is the face the electrons leave by; a pair made there sends its
        # hole through the device, a pair made at the other face its electron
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
        # The carriers of the bulk that multiply are the ones that drift
        # towards the face the layer lies at.
        layer_at_front = z[strongest] + z[strongest + 1] <= z[0] + z[-1]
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
        bulk = log_gain[-1, 1] if layer_at_front else log_gain[0, 0]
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

    def get_e_field_cached(self, x, y, z):
        try:
            if not self._is_position_valid(x, y, z):
                return self.get_e_field(x, y, z) # 不缓存异常位置的电场值，继承报错
                
            key_x, key_y, key_z = self._get_index_coords(x, y, z)
            key = (key_x, key_y, key_z)
            
            if key in self.e_field_cache:
                self._cache_stats['hits'] += 1
                return self.e_field_cache[key]
            else:
                self._cache_stats['misses'] += 1
                e_field = self.get_e_field(x, y, z)
                if e_field is not None and all(
                    math.isfinite(component) for component in e_field
                ):
                    self.e_field_cache[key] = e_field
                return e_field
                
        except Exception as e:
            self._cache_stats['errors'] += 1
            logger.warning(f"failed when getting field cache ({x:.1f}, {y:.1f}, {z:.1f}): {e}")
            return self.get_e_field(x, y, z) # 出错时不使用缓存，直接计算电场值，继承报错
    
    # TODO: Propagate invalid field data instead of returning physical zero values.
    def get_doping_cached(self, x, y, z):
        try:
            if not self._is_position_valid(x, y, z):
                return self.get_doping(x, y, z)
                
            key_x, key_y, key_z = self._get_index_coords(x, y, z)
            key = (key_x, key_y, key_z)
            
            if key in self.doping_cache:
                return self.doping_cache[key]
            else:
                doping = self.get_doping(x, y, z)
                if doping is not None:
                    self.doping_cache[key] = doping
                return doping
        except Exception as e:
            logger.warning(f"failed when getting doping cache ({x:.1f}, {y:.1f}, {z:.1f}): {e}")
            return 0.0  # 默认掺杂浓度
        
    def get_w_p_cached(self, x, y, z, n):
        try:
            if not self._is_position_valid(x, y, z):
                return self.get_w_p(x, y, z, n)
            key_x, key_y, key_z = self._get_index_coords(x, y, z)
            key = (key_x, key_y, key_z, n)
            if key in self.w_p_cache:
                return self.w_p_cache[key]
            else:
                w_p = self.get_w_p(x, y, z, n)
                if w_p is not None:
                    self.w_p_cache[key] = w_p
                return w_p
        except Exception as e:
            logger.warning(f"failed when getting w_p cache ({x:.1f}, {y:.1f}, {z:.1f}, {n}): {e}")
            raise RuntimeError(
                f"failed when getting w_p cache ({x:.1f}, {y:.1f}, {z:.1f}, {n})"
            ) from e
    
    def get_trap_h_cached(self, x, y, z):
        """获取空穴陷阱率 - 带缓存"""
        if self.TrappingRate_p is None:
            self._require_trapping("hole")
        try:
            if not self._is_position_valid(x, y, z):
                return self.get_trap_h(x, y, z)

            key_x, key_y, key_z = self._get_index_coords(x, y, z)
            key = (key_x, key_y, key_z)

            if key in self.trap_h_cache:
                self._cache_stats['trap_h_hits'] += 1
                return self.trap_h_cache[key]
            else:
                self._cache_stats['trap_h_misses'] += 1
                trap_rate = self.get_trap_h(x, y, z)
                if trap_rate is not None:
                    self.trap_h_cache[key] = trap_rate
                return trap_rate

        except Exception as e:
            logger.warning(f"failed when getting hole trap rate cache ({x:.1f}, {y:.1f}, {z:.1f}): {e}")
            return 0.0  # 默认陷阱率

    def get_trap_e_cached(self, x, y, z):
        """获取电子陷阱率 - 带缓存"""
        if self.TrappingRate_n is None:
            self._require_trapping("electron")
        try:
            if not self._is_position_valid(x, y, z):
                return self.get_trap_e(x, y, z)

            key_x, key_y, key_z = self._get_index_coords(x, y, z)
            key = (key_x, key_y, key_z)

            if key in self.trap_e_cache:
                self._cache_stats['trap_e_hits'] += 1
                return self.trap_e_cache[key]
            else:
                self._cache_stats['trap_e_misses'] += 1
                trap_rate = self.get_trap_e(x, y, z)
                if trap_rate is not None:
                    self.trap_e_cache[key] = trap_rate
                return trap_rate

        except Exception as e:
            logger.warning(f"failed when getting electron trap rate cache ({x:.1f}, {y:.1f}, {z:.1f}): {e}")
            return 0.0  # 默认陷阱率

    # 缓存辅助方法
    def _is_position_valid(self, x, y, z):
        if (abs(x) > max_size or abs(y) > max_size or abs(z) > max_size or
            math.isnan(x) or math.isnan(y) or math.isnan(z) or
            math.isinf(x) or math.isinf(y) or math.isinf(z)):
            return False
        return True
    
    def _get_index_coords(self, x, y, z):
        return (
            self._get_index_axis(x, 'x'),
            self._get_index_axis(y, 'y'),
            self._get_index_axis(z, 'z'),
        )
    
    def _get_index_axis(self, value, axis):
        tol = 1e-12
        bounds = self.bounds.get(axis)
        idx = int(math.floor(value / self.resolution[axis]))
        if bounds:
            lower, upper = bounds
            if lower is not None:
                lower_idx = int(math.floor(lower / self.resolution[axis]))
                idx = max(idx, lower_idx)
            if upper is not None:
                # 略微缩小上边界，避免刚好落在网格外
                adjusted_upper = upper - tol
                upper_idx = int(math.floor(adjusted_upper / self.resolution[axis]))
                idx = min(idx, upper_idx)
        return idx

    def get_cache_stats(self):
        total = ( self._cache_stats['hits'] + self._cache_stats['misses'] + self._cache_stats['errors']
        )
        hit_rate = self._cache_stats['hits'] / total if total > 0 else 0
        
        # 陷阱率缓存统计
        trap_h_total = ( self._cache_stats['trap_h_hits'] + self._cache_stats['trap_h_misses']
        )
        trap_h_hit_rate = ( self._cache_stats['trap_h_hits'] / trap_h_total if trap_h_total > 0 else 0
        )
        
        trap_e_total = ( self._cache_stats['trap_e_hits'] + self._cache_stats['trap_e_misses']
        )
        trap_e_hit_rate = ( self._cache_stats['trap_e_hits'] / trap_e_total if trap_e_total > 0 else 0
        )
        
        return {
            'hits': self._cache_stats['hits'],
            'misses': self._cache_stats['misses'],
            'errors': self._cache_stats['errors'],
            'fallbacks': self._cache_stats['fallbacks'],
            'hit_rate': hit_rate,
            'total_entries': len(self.e_field_cache),
            'trap_h_hits': self._cache_stats['trap_h_hits'],
            'trap_h_misses': self._cache_stats['trap_h_misses'],
            'trap_h_hit_rate': trap_h_hit_rate,
            'trap_h_entries': len(self.trap_h_cache),
            'trap_e_hits': self._cache_stats['trap_e_hits'],
            'trap_e_misses': self._cache_stats['trap_e_misses'],
            'trap_e_hit_rate': trap_e_hit_rate,
            'trap_e_entries': len(self.trap_e_cache),
        }
    
    def clear_cache(self):
        """清空所有缓存"""
        self.e_field_cache.clear()
        self._estimated_max_drift_times = {}
        self._breakdown_cache = {}
        self.doping_cache.clear()
        self.w_p_cache.clear()
        self.trap_h_cache.clear()
        self.trap_e_cache.clear()
        logger.info("所有缓存已清空")

if __name__ == "__main__":
    pass

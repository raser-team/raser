# -*- encoding: utf-8 -*-

'''
Description:  
    Simulate e-h pairs drifting and calculate induced current
@Date       : 2025/11/11
@Author     : Yuhang Tan, Chenxi Fu, Dai Zhong
@version    : 3.0
'''

import logging
import math
import os
import shutil
import tempfile
from contextlib import contextmanager
from functools import cached_property
from types import SimpleNamespace

import h5py
import numpy as np

from raser.core.seeding import (
    MAX_INT64,
    as_positive_seed,
    current_seed,
    event_seed,
    generator_for_seed,
    subprocess_seed,
)

from ..deposit.deposits import EventDeposits, read_deposits
from ..device.geometry import electrode_names, electrode_under, first_edge
from ..field.resistive_layer import shares
from ..model.material import Material
from .currents import CurrentsWriter, SparseEventCurrents, append_sparse_currents
from .drift import (
    Cluster,
    Drifted,
    advance,
    induced_charges,
    max_drift_time_of,
    surviving_and_ends,
    surviving_at,
)
from .trapping import Trapping


def _root():
    """Load PyROOT only when ROOT histograms are constructed."""
    import ROOT

    ROOT.gROOT.SetBatch(True)
    return ROOT

# smaller steps no longer change the waveforms: the CFD time moves by less
# than 1 ps and the rise time by less than 2 % behind a 2 GHz front end
t_bin = {
    1: 5e-12,
    2: 10e-12,
    3: 10e-12
}

delta_t = {
    1: 2e-12,  # simulation time step
    2: 5e-12,
    3: 5e-12
}

logger = logging.getLogger(__name__)
if not logging.getLogger().handlers:
    logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger.setLevel(logging.INFO)


def spread_over_bins(bins, value, t_from, t_to, t_first, bin_width):
    """Add what one drift step induces to the output bins its time covers.

    `bins` holds the underflow bin, the bins that start at `t_first`, and the
    overflow bin. Each bin receives the share of `value` that the step, lasting
    from `t_from` to `t_to`, spends inside it.
    """
    duration = t_to - t_from
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError(f"step end time {t_to} must be strictly greater than start time {t_from}")
    first = math.floor((t_from - t_first) / bin_width)
    last = math.floor((t_to - t_first) / bin_width)
    for index in range(first, last + 1):
        start = max(t_from, t_first + index * bin_width)
        end = min(t_to, t_first + (index + 1) * bin_width)
        share = max(end - start, 0.0) / duration
        bins[min(max(index + 1, 0), len(bins) - 1)] += value * share


def fill_histogram(histogram, bins):
    """Copy binned values, underflow and overflow included, into a TH1F.

    Histograms remain for the callers that still read them.
    """
    for index, value in enumerate(bins):
        histogram.SetBinContent(index, float(value))


# a step is sampled for conductor edges this often: a conducting layer
# thinner than this may be missed
edge_sampling = 0.05  # um
# and each edge found to this
edge_tolerance = 1e-4  # um


def split_at_conductor_edges(start, middle, pairs, conducts, spacing=edge_sampling, tolerance=edge_tolerance):
    """The pairs of one step of a particle, split where the step crosses the
    edge of a region where the device conducts.

    The step runs from `start` to 2 `middle` - `start` (x, y, z in um) and
    made `pairs` pairs evenly along it; `conducts(x, y, z)` says whether the
    device conducts at a point, as the drift asks. The step is sampled every
    `spacing` um or closer, so a layer thinner than that may be missed, and
    each change between two samples is found by halving to `tolerance` um.

    Returns (x, y, z, pairs) of each part between edges, at its middle, with
    the pairs of its share of the length; a step that crosses no edge is one
    part at `middle` with all its pairs.
    """
    end = [2 * m - s for s, m in zip(start, middle)]
    length = math.dist(start, end)

    def at(fraction):
        return [s + fraction * (e - s) for s, e in zip(start, end)]

    samples = max(1, math.ceil(length / spacing))
    fractions = [k / samples for k in range(samples + 1)]
    states = [conducts(*at(fraction)) for fraction in fractions]
    edges = []
    for low, high, state_low, state_high in zip(fractions, fractions[1:], states, states[1:]):
        if state_low == state_high:
            continue
        while (high - low) * length > tolerance:
            halfway = (low + high) / 2
            if conducts(*at(halfway)) == state_low:
                low = halfway
            else:
                high = halfway
        edges.append((low + high) / 2)
    if not edges:
        return [(*middle, pairs)]
    bounds = [0.0, *edges, 1.0]
    return [
        (*at((first + last) / 2), pairs * (last - first))
        for first, last in zip(bounds, bounds[1:])
    ]


def _material_of(my_d, *, avalanche_model=None):
    return Material(
        my_d.material, mobility_model=getattr(my_d, "mobility_model", None), avalanche_model=avalanche_model
    )


def _first_planar_crossing(path, depth):
    # Consecutive nonzero offsets must have opposite signs. If the path
    # passes through one or more zero offsets, it crosses at the first zero.
    if len(path) < 2:
        return None
    offsets = path[:, 2] - depth
    if offsets[0] == 0:
        return 0, 0.0
    before = 0
    for after, offset in enumerate(offsets[1:], 1):
        if offset == 0:
            continue
        previous = offsets[before]
        if (previous > 0) != (offset > 0):
            fraction = 1.0 if after > before + 1 else float(previous / (previous - offset))
            return before, fraction
        before = after
    return None


def gain_algorithm(my_f):
    """How the gain is calculated in a field.

    A field of one dimension is that of a planar device, whose gain is the
    planar integral; in fields of more dimensions carriers multiply along
    their drift paths.
    """
    return "planar_integral" if len(my_f.axes) == 1 else "local_path"


def _dense(rows_of, count, width):
    """An array (count, width) holding the rows of {electrode: row}, zero elsewhere."""
    dense = np.zeros((count, width), dtype=np.float64)
    for number, row in rows_of.items():
        dense[number] = row
    return dense


class CalCurrent:
    """
    Description:
        Calculate sum of the generated current by carriers drifting
    Parameters:
        my_d : Detector
        my_f : FieldCache
        ionized_pairs : float[]
            the generated carrier amount from ionizing radiation or laser
        track_position : float[]
            position of the generated carriers
    Attributes:
        electron_system, hole_system : Drifted
            the generated carriers after their drift
    Modify:
        2024/11/09
    """
    # the gain clusters other drifts of the same event made, held to gain_max_carriers with these
    gain_clusters_before = 0

    def __init__(
        self, my_d, my_f, ionized_pairs, track_position, keep_drift_paths=True, diffusion=True,
        *, build_histograms=True, seed=None, spatial_seed=None, step_starts=None,
    ):
        self.seed: int | None = (
            None if seed is None else as_positive_seed(seed, max_value=MAX_INT64)
        )
        self.spatial_seed: int | None
        if spatial_seed is not None:
            self.spatial_seed = as_positive_seed(spatial_seed, max_value=MAX_INT64)
        elif self.seed is not None:
            self.spatial_seed = self.seed
        else:
            self.spatial_seed = None
        self.keep_drift_paths = bool(keep_drift_paths)
        self.diffusion = bool(diffusion)
        self.build_histograms = bool(build_histograms)
        self.pairs = float(sum(ionized_pairs))  # electron-hole pairs given, before gain
        if step_starts is not None and len(step_starts) != len(track_position):
            raise ValueError(
                "{} step starts for {} track positions: give one start, or None, per position".format(
                    len(step_starts), len(track_position)
                )
            )
        if my_d.has_avalanche and gain_algorithm(my_f) == "local_path":
            self.keep_drift_paths = True
        self._run_current_calculation(my_d, my_f, ionized_pairs, track_position, step_starts)

    @cached_property
    def electrodes(self):
        return electrode_names(self.read_out_contact, self.read_ele_num)

    def _dense_rows(self, values):
        dense = np.zeros((self.read_ele_num, *values.shape[1:]), dtype=np.float64)
        dense[self.sparse_index] = values
        return dense

    @cached_property
    def hole_current(self):
        return self._dense_rows(self._hole_rows[:, 1:-1])

    @cached_property
    def electron_current(self):
        return self._dense_rows(self._electron_rows[:, 1:-1])

    @cached_property
    def current(self):
        return self._dense_rows(self.sparse_current)

    @cached_property
    def charge(self):
        return self._dense_rows(self.sparse_charge)

    def _run_current_calculation(self, my_d, my_f, ionized_pairs, track_position, step_starts=None):
        logger.info("current calculation start...")
        # A field of more dimensions is checked for breakdown before any
        # carrier drifts, so a broken-down device stops without a signal.
        # check_breakdown caches its result for the same device model.
        if my_d.has_avalanche and gain_algorithm(my_f) == "local_path":
            my_f.check_breakdown(my_d)
        self.t_bin = t_bin[1] if my_d.is_plugin() else t_bin[my_d.dimension]
        self.delta_t = delta_t[1] if my_d.is_plugin() else delta_t[my_d.dimension]
        self.max_drift_time = max_drift_time_of(my_d, my_f, _material_of(my_d).cal_mobility)
        creation_times = [float(position[3]) for position in track_position]
        # the window opens at the first creation; where it ends waits for the drift
        self.t_start = min(creation_times, default=0.0)

        self.read_ele_num = my_d.read_ele_num
        if hasattr(my_d, "x_ele_num") and hasattr(my_d, "y_ele_num"):
            self.x_ele_num = my_d.x_ele_num
            self.y_ele_num = my_d.y_ele_num
            self.l_x, self.l_y = my_d.l_x, my_d.l_y
            self.p_x, self.p_y = my_d.p_x, my_d.p_y
        self.read_out_contact = my_d.read_out_contact
        # Validate existing contact definitions at construction. For a repeated
        # contact, generate the names only if a caller asks for them.
        if len(self.read_out_contact) != 1 or "name" not in self.read_out_contact[0]:
            self.electrodes = electrode_names(self.read_out_contact, self.read_ele_num)
        
        # the carriers to drift: those created inside the detector, over an
        # electrode. A step with a known start is split where it crosses an
        # edge of the conducting region, so its parts keep their share of the
        # pairs instead of the whole step taking the state of its middle.
        starts = []
        pairs = []
        for index, (position, n_pairs) in enumerate(zip(track_position, ionized_pairs)):
            x, y, z, t = position
            start = None if step_starts is None else step_starts[index]
            if start is None:
                parts = [((x, y, z), n_pairs)]
            else:
                parts = [
                    ((part_x, part_y, part_z), part_pairs)
                    for part_x, part_y, part_z, part_pairs in split_at_conductor_edges(
                        start, (x, y, z), n_pairs, my_f.get_conductive
                    )
                ]
            for (part_x, part_y, part_z), part_pairs in parts:
                if self._is_in_sensor(part_x, part_y, part_z, my_d) and self._is_in_field_range(
                    part_x, part_y, my_d
                ):
                    starts.append((part_x, part_y, part_z, t))
                    pairs.append(part_pairs)

        # the pairs the drift moves: born where the device does not conduct, by
        # the test drift makes before the first step
        self.sensitive_pairs = float(
            sum(n_pairs for (x, y, z, _), n_pairs in zip(starts, pairs) if not my_f.get_conductive(x, y, z))
        )

        logger.info(f"carriers inside the detector: {len(starts)} electrons, {len(starts)} holes")
        self.electron_system = self.drift_all(
            my_d, my_f, starts, [-n_pairs for n_pairs in pairs], primary=True, carrier_tag="electron"
        )
        self.hole_system = self.drift_all(my_d, my_f, starts, pairs, primary=True, carrier_tag="hole")

        # for each reason, how many clusters stopped for it and their carriers;
        # those of the gain are added with the gain current
        self.ends = self.count_ends()
        self.without_field = self.first_without_field()

        # the clusters of the gain drift before the window is known
        self.det_model = my_d.det_model
        gain = CalCurrentGain(my_d, my_f, self) if my_d.has_avalanche else None
        if gain is not None:
            self.gain_current: CalCurrentGain = gain

        # the window reaches the stop of the last cluster, those of the gain included
        systems = [self.electron_system, self.hole_system]
        if gain is not None:
            systems.extend((gain.electron_system, gain.hole_system))
        self.set_window(systems, self.window_padding())

        hole_bins = self.binned_sparse(my_d, my_f, self.hole_system)
        electron_bins = self.binned_sparse(my_d, my_f, self.electron_system)
        active = hole_bins.keys() | electron_bins.keys()

        if gain is not None:
            gain.fill(my_d, my_f, self)
            for part in (gain.hole_bins_sparse, gain.electron_bins_sparse):
                active.update(number for number, row in part.items() if np.any(row))
            for reason, (clusters, carriers) in gain.count_ends().items():
                ends = self.ends.setdefault(reason, [0, 0.0])
                ends[0] += clusters
                ends[1] += carriers
            if self.without_field is None:
                self.without_field = gain.first_without_field()

        indices = sorted(active)
        self.sparse_index = np.array(indices, dtype=np.int64)
        shape = (len(indices), self.n_bin + 2)
        self._hole_rows = np.zeros(shape, dtype=np.float64)
        self._electron_rows = np.zeros(shape, dtype=np.float64)
        for row, number in enumerate(indices):
            if number in hole_bins:
                self._hole_rows[row] = hole_bins[number]
            if number in electron_bins:
                self._electron_rows[row] = electron_bins[number]
        self._sum_rows = self._hole_rows + self._electron_rows
        if gain is not None:
            zeros = np.zeros(self.n_bin + 2, dtype=np.float64)
            for row, number in enumerate(indices):
                self._sum_rows[row] += (
                    gain.hole_bins_sparse.get(number, zeros) + gain.electron_bins_sparse.get(number, zeros)
                )
        self.sparse_current = self._sum_rows[:, 1:-1]
        # Signed net charge in C. The window holds all the induced charge.
        self.sparse_charge = self._sum_rows.sum(axis=1) * self.t_bin
        # carriers of the clusters that stopped where the field has no value
        self.carriers_without_field = float(self.ends.get("no_field", [0, 0.0])[1])

        # fill the histograms for the callers that still read them
        if self.build_histograms:
            self.current_define(self.read_ele_num)
            if gain is not None:
                gain.current_define(self.read_ele_num)
            self.fill_histograms()

        if not self.keep_drift_paths:
            for carrier_system in systems:
                if carrier_system is not None:
                    carrier_system.paths = []
                    carrier_system.remaining = []

    def fill_histograms(self):
        """Fill the ROOT histograms, under- and overflow included, from the
        sparse rows; the electrodes without a row get zeros."""
        row_of = {int(number): row for row, number in enumerate(self.sparse_index)}
        zeros = np.zeros(self.n_bin + 2, dtype=np.float64)
        gain = getattr(self, "gain_current", None)
        for i in range(self.read_ele_num):
            row = row_of.get(i)
            for histograms, rows in (
                (self.positive_cu, self._hole_rows), (self.negative_cu, self._electron_rows),
                (self.sum_cu, self._sum_rows),
            ):
                fill_histogram(histograms[i], zeros if row is None else rows[row])
            if gain is not None:
                fill_histogram(gain.positive_cu[i], gain.hole_bins_sparse.get(i, zeros))
                fill_histogram(gain.negative_cu[i], gain.electron_bins_sparse.get(i, zeros))

    def window_padding(self):
        """Time [s] the window reaches before the first creation and beyond
        the stop of the last cluster."""
        return 0.0

    def set_window(self, systems, padding=0.0):
        """Set t_start, n_bin and t_end so that the window, in whole bins of
        t_bin, opens `padding` [s] before the first creation and reaches
        `padding` beyond the stop of the last cluster of `systems` (Drifted
        or None); one bin at least."""
        self.t_start -= padding
        t_stop = max(
            (path[-1][3] for system in systems if system is not None for path in system.paths),
            default=self.t_start,
        ) + padding
        self.n_bin = max(1, math.ceil((t_stop - self.t_start) / self.t_bin))
        while self.t_start + self.n_bin * self.t_bin < t_stop:
            self.n_bin += 1  # the quotient rounded down
        self.t_end = self.t_start + self.n_bin * self.t_bin

    def _is_in_sensor(self, x, y, z, my_d):
        """Whether the position is inside the detector."""
        return (0 <= x <= my_d.l_x and 
                0 <= y <= my_d.l_y and 
                0 <= z <= my_d.l_z)

    def _is_in_field_range(self, x, y, my_d):
        """Whether the position is over one of the electrodes."""
        x_num, y_num = electrode_under(x, y, my_d)
        return 0 <= x_num < my_d.x_ele_num and 0 <= y_num < my_d.y_ele_num

    def drift_all(
        self, my_d, my_f, starts, carriers, *, primary=False,
        drift_tag="drift", trap_tag="trap", carrier_tag=None,
    ):
        """Drift a cluster from each of `starts` (x, y, z [um], t [s]); None without any."""
        trapping = Trapping.from_device(my_d)
        if not starts:
            return None
        mobility = _material_of(my_d).cal_mobility
        clusters = [Cluster.starting(x, y, z, t, number) for (x, y, z, t), number in zip(starts, carriers)]
        if carrier_tag is None:
            carrier_tag = "electron" if carriers[0] < 0 else "hole"
        drift_rng = None if self.seed is None or not self.diffusion else generator_for_seed(subprocess_seed(self.seed, drift_tag, carrier_tag))
        # one cluster after another, each to its end
        for cluster in clusters:
            while cluster.reason is None:
                advance(cluster, my_d, my_f, mobility, self.delta_t, self.max_drift_time, self.diffusion, rng=drift_rng)
            # an array as soon as it stops: the list of points takes about
            # six times the memory, too much to keep for every cluster at once
            cluster.path = np.array(cluster.path)
        # Reuse the step means for current and gain, and retain the last count for stop tallies.
        trap_rng = None
        if self.seed is not None and trapping.active and trapping.mode == "stochastic":
            trap_rng = generator_for_seed(subprocess_seed(self.seed, trap_tag, carrier_tag))
        remaining: list[np.ndarray | None] = [None] * len(clusters)
        end_remaining: list[float] | None = [] if trapping.active else None
        planar_depth = None
        planar_end_counts: dict[int, float] | None = None
        if primary and trapping.active and trapping.mode == "stochastic" and my_d.has_avalanche:
            if gain_algorithm(my_f) == "planar_integral":
                planar_depth = my_f.planar_gain_depth(my_d)
                planar_end_counts = {}
        if end_remaining is not None:
            for i, cluster in enumerate(clusters):
                remaining[i], step_end = surviving_and_ends(
                    cluster.path,
                    cluster.carriers,
                    my_f,
                    trapping,
                    rng=trap_rng,
                    spatial_seed=self.spatial_seed,
                )
                end_remaining.append(float(step_end[-1]) if len(step_end) else cluster.carriers)
                if planar_end_counts is not None:
                    crossing = _first_planar_crossing(cluster.path, planar_depth)
                    if crossing is not None and crossing[1] == 1:
                        planar_end_counts[i] = float(step_end[crossing[0]])
        return Drifted(
            list(carriers),
            [cluster.path for cluster in clusters],
            [cluster.reason for cluster in clusters],
            remaining,
            end_remaining,
            planar_end_counts,
        )

    def count_ends(self):
        """For each reason the clusters stopped for, how many and their
        carriers when they stopped, without sign:
        {reason: [clusters, carriers]}."""
        ends: dict[str, list[float]] = {}
        for carrier_system in (self.electron_system, self.hole_system):
            if carrier_system is not None:
                stopped = carrier_system.end_remaining
                if stopped is None:
                    stopped = carrier_system.carriers
                for reason, carriers in zip(carrier_system.reasons, stopped, strict=True):
                    count = ends.setdefault(reason, [0, 0.0])
                    count[0] += 1
                    count[1] += abs(carriers)
        return ends

    def first_without_field(self):
        """Where the first cluster that found no field stopped, x, y, z [um]; None if none did."""
        for carrier_system in (self.electron_system, self.hole_system):
            if carrier_system is not None:
                for reason, path in zip(carrier_system.reasons, carrier_system.paths):
                    if reason == "no_field":
                        return tuple(float(value) for value in path[-1][:3])
        return None

    def electrodes_near(self, x, y, my_d, my_f):
        """The electrodes a cluster starting at x, y may induce charge on.

        For each: its number among the currents, its number in the field,
        and the offset `induced_charges` takes. A device that lists every
        electrode gives them all. Where one listed electrode repeats, its
        weighting potential is the same for every electrode: the field holds
        it once, on a row from 0 of its section with the electrode in the
        middle cell; the offset moves an electrode from where that one is placed.
        The electrodes of the cells the potential is on are given, counted
        from the one above the start: further away it is left out as nothing.
        """
        if len(self.read_out_contact) != 1:
            return [(number, number, (0.0, 0.0)) for number in range(len(self.read_out_contact))]
        x_num, y_num = electrode_under(x, y, my_d)
        x_span = my_f.cells_either_side
        y_span = self.read_out_contact[0].get('y_span', 0)
        x_first = first_edge(my_d.l_x, my_d.p_x, my_d.x_ele_num)
        y_first = first_edge(my_d.l_y, my_d.p_y, my_d.y_ele_num)
        # zero where the section sits at the zero of the device
        x_held, y_held = (x_span + 0.5) * my_d.p_x, (y_span + 0.5) * my_d.p_y
        x_first += x_held - my_f.placement.to_device_um("x", x_held)
        y_first += y_held - my_f.placement.to_device_um("y", y_held)
        near = []
        for i in range(max(x_num - x_span, 0), min(x_num + x_span, my_d.x_ele_num - 1) + 1):
            for j in range(max(y_num - y_span, 0), min(y_num + y_span, my_d.y_ele_num - 1) + 1):
                offset = (x_first + (i - x_span) * my_d.p_x, y_first + (j - y_span) * my_d.p_y)
                near.append((i * my_d.y_ele_num + j, 0, offset))
        return near

    def binned(self, my_d, my_f, carrier_system):
        """Binned current of the clusters of one sign.

        An array (read_ele_num, n_bin + 2) in A: per electrode the part
        before t_start, the n_bin bins of the time window, and the part
        after t_end.
        """
        return _dense(self.binned_sparse(my_d, my_f, carrier_system), self.read_ele_num, self.n_bin + 2)

    def binned_sparse(self, my_d, my_f, carrier_system):
        """Map touched electrode indices to their n_bin + 2 current bins in A."""
        sparse: dict[int, np.ndarray] = {}
        if carrier_system is None:
            return sparse

        def bins_for(number):
            row = sparse.get(number)
            if row is None:
                if not 0 <= number < self.read_ele_num:
                    raise IndexError(f"electrode index {number} outside [0, {self.read_ele_num})")
                row = np.zeros(self.n_bin + 2, dtype=np.float64)
                sparse[number] = row
            return row

        bin_width = (self.t_end - self.t_start) / self.n_bin
        for born, remaining, path in zip(carrier_system.carriers, carrier_system.remaining, carrier_system.paths):
            if len(path) < 2:
                continue
            carriers = born if remaining is None else remaining
            if getattr(my_d, "resistive_layer", None) is not None:
                induced = induced_charges(path, carriers, my_f, 0)
                for value, start, end in zip(induced, path[:-1], path[1:]):
                    middle = (0.5 * (start[0] + end[0]), 0.5 * (start[1] + end[1]))
                    for number, share in shares(my_d, middle).items():
                        charge = share * value
                        if charge != 0.0:
                            spread_over_bins(
                                bins_for(number), charge / self.t_bin, start[3], end[3], self.t_start, bin_width
                            )
                continue
            for number, in_field, offset in self.electrodes_near(path[0][0], path[0][1], my_d, my_f):
                induced = induced_charges(path, carriers, my_f, in_field, offset)
                if not np.any(induced):
                    continue
                bins = bins_for(number)
                for value, t_from, t_to in zip(induced, path[:-1, 3], path[1:, 3]):
                    spread_over_bins(
                        bins, value / self.t_bin, t_from, t_to, self.t_start, bin_width
                    )
        return sparse

    def current_define(self, read_ele_num):
        """Create the current histograms."""
        self.positive_cu = []
        self.negative_cu = []
        self.sum_cu = []
        root = _root()

        for i in range(read_ele_num):
            self.positive_cu.append(root.TH1F("charge+"+str(i+1), " No."+str(i+1)+"Positive Current",
                                        self.n_bin, self.t_start, self.t_end))
            self.negative_cu.append(root.TH1F("charge-"+str(i+1), " No."+str(i+1)+"Negative Current",
                                        self.n_bin, self.t_start, self.t_end))
            self.sum_cu.append(root.TH1F("charge"+str(i+1),"Total Current"+" No."+str(i+1)+"electrode",
                                    self.n_bin, self.t_start, self.t_end))
            
    def draw_currents(self, path, event):
        from . import draw

        gain = getattr(self, "gain_current", None)
        draw.draw_currents(
            path, event, self.t_start, (self.t_end - self.t_start) / self.n_bin,
            self.current, self.hole_current, self.electron_current,
            None if gain is None else gain.hole_bins[:, 1:-1],
            None if gain is None else gain.electron_bins[:, 1:-1],
        )

    def charge_collection_strip(self, path, event):
        from . import draw

        draw.charge_collection_strip(path, event, self.charge, self.l_x, self.x_ele_num, self.p_x)

    def charge_collection_pixel(self, path, event):
        from . import draw

        draw.charge_collection_pixel(
            path, event, self.charge, self.l_x, self.l_y, self.x_ele_num, self.y_ele_num, self.p_x, self.p_y
        )

class CalCurrentGain(CalCurrent):
    '''Calculation of gain carriers and gain current, simplified version'''
    def __init__(self, my_d, my_f, my_current):
        self.keep_drift_paths = getattr(my_current, "keep_drift_paths", True)
        self.diffusion = my_current.diffusion
        self.seed = my_current.seed
        self.spatial_seed = my_current.spatial_seed
        self.t_bin = my_current.t_bin
        self.delta_t = my_current.delta_t
        self.max_drift_time = my_current.max_drift_time

        self.read_ele_num = my_current.read_ele_num
        self.read_out_contact = my_current.read_out_contact

        # the gain carriers: where and when they start, and how many pairs
        gain_starts: list[tuple[float, float, float, float]] = []
        gain_pairs: list[float] = []
        if gain_algorithm(my_f) == "local_path":
            my_f.check_breakdown(my_d)
            self._build_local_gain_carriers(my_d, my_f, my_current, gain_starts, gain_pairs)
        else:
            self._build_planar_gain_carriers(my_d, my_f, my_current, gain_starts, gain_pairs)

        self.clusters = len(gain_starts)
        logger.info("Avalanche generated %.6g electron-hole pairs in %d clusters", sum(gain_pairs), self.clusters)

        self.electron_system = self.drift_all(
            my_d, my_f, gain_starts, [-pairs for pairs in gain_pairs],
            drift_tag="gain_drift", trap_tag="gain_trap", carrier_tag="electron",
        )
        self.hole_system = self.drift_all(
            my_d, my_f, gain_starts, gain_pairs,
            drift_tag="gain_drift", trap_tag="gain_trap", carrier_tag="hole",
        )

    def fill(self, my_d, my_f, my_current):
        """Bin the gain currents in the window of `my_current`, which is set
        once the clusters of the gain have stopped."""
        self.t_start = my_current.t_start
        self.t_end = my_current.t_end
        self.n_bin = my_current.n_bin
        self.hole_bins_sparse = self.binned_sparse(my_d, my_f, self.hole_system)
        self.electron_bins_sparse = self.binned_sparse(my_d, my_f, self.electron_system)

    @cached_property
    def hole_bins(self):
        """The gain holes' bins of every electrode, (read_ele_num, n_bin + 2) [A]."""
        return _dense(self.hole_bins_sparse, self.read_ele_num, self.n_bin + 2)

    @cached_property
    def electron_bins(self):
        """The gain electrons' bins of every electrode, (read_ele_num, n_bin + 2) [A]."""
        return _dense(self.electron_bins_sparse, self.read_ele_num, self.n_bin + 2)

    def _build_planar_gain_carriers(self, my_d, my_f, my_current, gain_starts, gain_pairs):
        logger.info("gain_rate=%s", my_f.planar_gain(my_d))

        preferred = (my_current.electron_system, my_current.hole_system)
        if my_f.planar_gain_carrier(my_d) > 0:
            preferred = preferred[::-1]
        systems = [system for system in preferred if system is not None]
        if not systems:
            logger.warning("No carrier system found for planar gain calculation.")
            return

        depth = my_f.planar_gain_depth(my_d)
        trapping = Trapping.from_device(my_d)
        # Consider both carriers of each pair, giving the bulk carrier priority
        # when they reach the plane at exactly the same time.
        for index, paths in enumerate(zip(*(system.paths for system in systems), strict=True)):
            first = None
            for system, path in zip(systems, paths, strict=True):
                crossing = _first_planar_crossing(path, depth)
                if crossing is None:
                    continue
                step, fraction = crossing
                if fraction == 1:
                    point = path[step + 1]
                else:
                    point = path[step] + fraction * (path[step + 1] - path[step])
                if first is None or point[3] < first[0][3]:
                    first = (point, system, path, step, fraction)
            if first is None:
                continue
            point, system, path, step, fraction = first
            carriers = system.carriers[index]
            if not trapping.active or fraction == 0:
                arriving = carriers
            elif trapping.mode == "stochastic":
                if fraction == 1:
                    arriving = system.planar_end_counts[index]
                else:
                    arriving = system.remaining[index][step]
            else:
                arriving = surviving_at(
                    path, carriers, my_f, step, fraction, trapping,
                    spatial_seed=self.spatial_seed,
                )
            emitted_pairs = abs(arriving) * my_f.planar_gain_at(my_d, path[0, 2])
            if emitted_pairs > 0:
                gain_starts.append((float(point[0]), float(point[1]), depth, float(point[3])))
                gain_pairs.append(emitted_pairs)

    def _build_local_gain_carriers(self, my_d, my_f, my_current, gain_starts, gain_pairs):
        material = _material_of(my_d, avalanche_model=my_d.avalanche_model)
        cal_coefficient = material.cal_coefficient
        min_pairs = max(float(getattr(my_d, "gain_pair_threshold", 0.05)), 0.0)
        max_carriers = int(getattr(my_d, "gain_max_carriers", 50000))
        emit_slices = max(1, int(getattr(my_d, "local_gain_emit_slices", 1)))
        num_starts = len(gain_starts)

        def where_grown(pending):
            """Where pairs that grew on several steps start: the one step
            itself, or the point at their pair-weighted middle, position and
            time, so that on average they start where they grew."""
            if len(pending) == 1:
                return pending[0][0]
            total = sum(pairs for _, pairs in pending)
            middle = tuple(
                sum(pairs * (segment[axis] + segment[axis + 4]) / 2 for segment, pairs in pending) / total
                for axis in range(4)
            )
            return (*middle, *middle)

        def emit(segment, pairs):
            """Start `pairs` gain pairs along the segment (x0, y0, z0, t0,
            x1, y1, z1, t1), in emit_slices clusters at the middles of its
            equal parts."""
            if max_carriers > 0 and my_current.gain_clusters_before + len(gain_starts) + emit_slices > max_carriers:
                raise ValueError(
                    "the gain of {} makes more than gain_max_carriers = {} clusters "
                    "of carriers: raise it in the device file".format(my_d.det_name, max_carriers)
                )
            x0, y0, z0, t0, x1, y1, z1, t1 = segment
            for slice_idx in range(emit_slices):
                fraction = (slice_idx + 0.5) / emit_slices
                gain_starts.append((
                    x0 + fraction * (x1 - x0), y0 + fraction * (y1 - y0), z0 + fraction * (z1 - z0),
                    t0 + fraction * (t1 - t0),
                ))
                gain_pairs.append(pairs / emit_slices)

        for carrier_system in (my_current.electron_system, my_current.hole_system):
            if carrier_system is None:
                continue
            for carrier_idx, path in enumerate(carrier_system.paths):
                if len(path) < 2:
                    continue

                initial_pairs = abs(carrier_system.carriers[carrier_idx])
                active_pairs = initial_pairs
                pending_pairs = 0.0
                pending_peak_alpha = 0.0
                # Completed groups on this path: (segment, pairs, tail_candidate).
                # Threshold flushes are never folded; zone-boundary and end-of-path
                # tails smaller than 1e-6 of the path total fold into a neighbor.
                path_groups: list[tuple[tuple[float, ...], float, bool]] = []
                # The steps the pending pairs grew on, with how many on each.
                pending: list[tuple[tuple[float, ...], float]] = []
                if active_pairs <= 0:
                    continue
                charge_sign = -1 if carrier_system.carriers[carrier_idx] < 0 else 1
                # the share of the cluster still mobile, averaged over each step
                remaining = carrier_system.remaining[carrier_idx]
                untrapped = np.ones(len(path) - 1) if remaining is None else remaining / carrier_system.carriers[carrier_idx]

                def close_pending(*, tail_candidate: bool) -> None:
                    nonlocal pending_pairs, pending, pending_peak_alpha
                    if pending_pairs <= 0:
                        return
                    path_groups.append((where_grown(pending), pending_pairs, tail_candidate))
                    pending_pairs = 0.0
                    pending = []
                    pending_peak_alpha = 0.0

                for point0, point1, share in zip(path[:-1], path[1:], untrapped):
                    move = point1 - point0
                    if not math.isfinite(move[3]):
                        raise ValueError(f"local gain step duration must be finite, got {move[3]} s")
                    if move[3] <= 0:
                        continue
                    for first, last, vector in my_f.field_segments(point0[:3], point1[:3]):
                        field = math.hypot(*vector)
                        if not math.isfinite(field):
                            raise ValueError(f"non-finite field on local gain step starting at {point0[:3]} um")
                        alpha = 0.0
                        exponent = 0.0
                        if field:
                            alpha = cal_coefficient(field, charge_sign, my_d.temperature)
                            if not math.isfinite(alpha) or alpha < 0:
                                raise ValueError(f"invalid impact ionization coefficient {alpha} at {point0[:3]} um")
                            distance = max(0.0, charge_sign * float(np.dot(vector, move[:3])) / field)
                            exponent = alpha * distance * (last - first) * 1e-4

                        growth = active_pairs * math.expm1(exponent)
                        new_pairs = growth * share
                        # Close a pending group when leaving a gain zone (zero growth or
                        # alpha drops by >= 1e3 from the group peak) or entering one from
                        # a low-field zone (alpha jumps >= 1e3) so separated layers never merge.
                        if pending_pairs > 0 and (
                            new_pairs <= 0
                            or alpha < 1e-3 * pending_peak_alpha
                            or (pending_peak_alpha > 0 and alpha > 1e3 * pending_peak_alpha)
                        ):
                            close_pending(tail_candidate=True)
                        if new_pairs > 0:
                            active_pairs += growth
                            pending_pairs += new_pairs
                            pending_peak_alpha = max(pending_peak_alpha, alpha)
                            segment = (*(point0 + first * move), *(point0 + last * move))
                            pending.append((segment, new_pairs))
                            if pending_pairs >= min_pairs:
                                close_pending(tail_candidate=False)

                close_pending(tail_candidate=True)
                path_total = sum(pairs for _, pairs, _ in path_groups)
                if path_total < 1e-6 * initial_pairs:
                    continue
                emitted: list[tuple[tuple[float, ...], float]] = []
                deferred_tail = 0.0
                for segment, pairs, tail_candidate in path_groups:
                    if tail_candidate and pairs < 1e-6 * path_total:
                        if emitted:
                            prev_seg, prev_pairs = emitted[-1]
                            emitted[-1] = (prev_seg, prev_pairs + pairs)
                        else:
                            deferred_tail += pairs
                    else:
                        emitted.append((segment, pairs + deferred_tail))
                        deferred_tail = 0.0
                if deferred_tail > 0:
                    if emitted:
                        prev_seg, prev_pairs = emitted[-1]
                        emitted[-1] = (prev_seg, prev_pairs + deferred_tail)
                    else:
                        emitted = [(segment, pairs) for segment, pairs, _ in path_groups]
                for segment, pairs in emitted:
                    emit(segment, pairs)

        logger.info("local gain emitted segments: %d", (len(gain_starts) - num_starts) // emit_slices)

    def current_define(self,read_ele_num):
        """
        @description: 
            Parameter current setting     
        @param:
            positive_cu -- Current from holes move
            negative_cu -- Current from electrons move
            sum_cu -- Current from e-h move
        @Returns:
            None
        @Modify:
            2021/08/31
        """
        self.positive_cu=[]
        self.negative_cu=[]
        root = _root()

        for i in range(read_ele_num):
            self.positive_cu.append(root.TH1F("gain_charge_tmp+"+str(i+1)," No."+str(i+1)+"Gain Positive Current",
                                        self.n_bin, self.t_start, self.t_end))
            self.negative_cu.append(root.TH1F("gain_charge_tmp-"+str(i+1)," No."+str(i+1)+"Gain Negative Current",
                                        self.n_bin, self.t_start, self.t_end))

# the window takes in all but this share of a laser pulse
PULSE_LEFT_OUT = 1e-9


def pulse_reach(time_pulse, fwhm, bin_width):
    """The smallest bin offset k such that the shares `pulse_in_bins` gives
    beyond k bins from the middle of the pulse, on both sides, add up to
    less than PULSE_LEFT_OUT of the pulse."""
    n_bin = 16
    while n_bin <= 1 << 24:
        shares = pulse_in_bins(time_pulse, fwhm, n_bin, bin_width)
        # within[k]: the shares at most k bins from the middle
        within_k = np.cumsum(np.bincount(np.abs(np.arange(-(n_bin - 1), n_bin)), weights=shares))
        beyond = shares.sum() - within_k
        enough = np.flatnonzero(beyond < PULSE_LEFT_OUT * shares.sum())
        if len(enough) and enough[0] < n_bin - 1:
            return int(enough[0])
        n_bin *= 2
    raise ValueError("the laser pulse has a share beyond {} bins of {} s".format(n_bin, bin_width))


def pulse_in_bins(time_pulse, fwhm, n_bin, bin_width):
    """Share of a laser pulse in a time bin, for each offset of the bin.

    `time_pulse(t)` [1/s] is the pulse shape, of integral 1, at the time t
    [s] from its middle, and `fwhm` [s] its full width at half maximum.
    Returns the integral of `time_pulse` over the bin of `bin_width` [s]
    centred k bins from the middle, for k from -(n_bin - 1) to n_bin - 1.
    The integral takes samples a twentieth of the width apart or closer, so
    a pulse much shorter than a bin gives a share of 1 to the bin it lies in.
    """
    samples = max(1, math.ceil(20 * bin_width / fwhm))
    offsets = np.arange(-(n_bin - 1), n_bin)
    shares = np.zeros(len(offsets))
    for sample in range(samples):
        shares += time_pulse((offsets + (sample + 0.5) / samples - 0.5) * bin_width)
    return shares * bin_width / samples


class CalCurrentLaser(CalCurrent):
    def window_padding(self):
        """The reach of the convolution kernel, k_max bins of t_bin, added
        before and after the window."""
        return pulse_reach(self.my_l.timePulse, self.my_l.temporal_FWHM, self.t_bin) * self.t_bin

    def __init__(
        self, my_d, my_f, my_l, keep_drift_paths=True, diffusion=True, *, build_histograms=True,
        gain_clusters_before=0, seed=None, spatial_seed=None,
    ):
        self.my_l = my_l
        self.gain_clusters_before = gain_clusters_before
        super().__init__(
            my_d,
            my_f,
            my_l.ionized_pairs,
            my_l.track_position,
            keep_drift_paths=keep_drift_paths,
            diffusion=diffusion,
            build_histograms=build_histograms,
            seed=seed,
            spatial_seed=spatial_seed,
        )

        # convolute the sparse rows with the laser pulse shape in time; the
        # dense arrays are expanded from them, and the net charge stays
        bin_width = (self.t_end - self.t_start) / self.n_bin
        shares = pulse_in_bins(my_l.timePulse, my_l.temporal_FWHM, self.n_bin, bin_width)
        bins = np.arange(self.n_bin)
        pulse = shares[bins[:, None] - bins[None, :] + self.n_bin - 1]
        rows = [self._hole_rows, self._electron_rows, self._sum_rows]
        gain = getattr(self, "gain_current", None)
        if gain is not None:
            rows += [*gain.hole_bins_sparse.values(), *gain.electron_bins_sparse.values()]
            for name in ("hole_bins", "electron_bins"):
                gain.__dict__.pop(name, None)
        for currents in rows:
            currents[..., 1:-1] = currents[..., 1:-1] @ pulse
        for name in ("current", "hole_current", "electron_current"):
            self.__dict__.pop(name, None)
        if self.build_histograms:
            self.fill_histograms()


def gaussian_pulse(fwhm):
    """A Gaussian time pulse [1/s] of integral 1 and full width at half
    maximum `fwhm` [s], at the time t [s] from its middle, as a laser has."""
    return lambda t: np.exp(-4 * np.log(2) * t ** 2 / fwhm ** 2) / (
        (2 * np.pi) ** (1 / 2) * fwhm / (2 * (2 * np.log(2)) ** (1 / 2))
    )


def deposits_in(record, detector):
    """The deposits of an event that lie in the detector of this name, every
    optional column of the kept steps kept with them."""
    kept = [k for k, name in enumerate(record.detector) if name == detector]
    names, x, y, z, t, e = (
        [column[k] for k in kept]
        for column in (record.detector, record.x, record.y, record.z, record.t, record.e)
    )
    optional = {
        name: None if column is None else [column[k] for k in kept]
        for name, column in (
            ("pairs", record.pairs),
            ("x_start", record.x_start),
            ("y_start", record.y_start),
            ("z_start", record.z_start),
            ("t_fwhm", record.t_fwhm),
            ("track_id", record.track_id),
            ("parent_id", record.parent_id),
            ("pdg", record.pdg),
        )
    }
    return EventDeposits(
        record.event,
        names, x, y, z, t, e,
        event_seed=record.event_seed,
        **optional,
    )


def step_starts_of(record):
    """The (x, y, z) start of every step of an event, or None if it has none.

    An event carries all three start columns or none: a partial position
    would move or drop a step without saying so, so it raises ValueError
    naming the missing columns.
    """
    starts = (record.x_start, record.y_start, record.z_start)
    names = ("x_start", "y_start", "z_start")
    missing = [name for name, column in zip(names, starts) if column is None]
    if len(missing) == len(names):
        return None
    if missing:
        raise ValueError(
            "event {} has some step starts but not {}: give x_start, y_start, and z_start, or none".format(
                record.event, ", ".join(missing)
            )
        )
    return list(zip(*starts))


def log_ends(ends, without_field):
    """Log why the clusters of a job stopped: `ends` as CalCurrent.ends,
    summed over the events, and `without_field` (event, (x, y, z)) of the
    first cluster that found no field, or None. Clusters that found no field
    are warned of: what they would have induced further on is missing."""
    logger.info(
        "clusters stopped: %s",
        ", ".join(
            "{} {} ({:.6g} carriers)".format(reason, clusters, carriers)
            for reason, (clusters, carriers) in sorted(ends.items())
        ),
    )
    if "no_field" in ends:
        clusters, carriers = ends["no_field"]
        event, (x, y, z) = without_field
        logger.warning(
            "%d clusters (%.6g carriers) stopped where the field has no value, the first in "
            "event %s at x, y, z = %.4f, %.4f, %.4f um: what they would have induced further on is missing",
            clusters, carriers, event, x, y, z,
        )


@contextmanager
def replacing(path):
    """A new path, in a folder of its own beside `path`, to write `path` to:
    it replaces `path` once the block ends without error. The folder goes
    either way, and a file that was at `path` stays when the block fails."""
    folder = tempfile.mkdtemp(dir=os.path.dirname(os.path.abspath(path)), prefix=f".{os.path.basename(path)}.")
    try:
        written = os.path.join(folder, os.path.basename(path))
        yield written
        os.replace(written, path)
    finally:
        shutil.rmtree(folder)


def write_induced_currents(
    deposits_path, currents_path, my_d, my_f, plots=0, plot_path=None, detector=None,
    *, seed=None, events=None,
):
    """Drift the pairs of every selected event in the field and write the
    currents they induce, event by event. Read the deposits file when the
    caller does not pass selected events.

    With `detector`, only the deposits that lie in the detector of that name
    are drifted, and an event without any of them writes no row.

    `seed` is the seed of the job: every event draws from
    event_seed(seed, event), and the file keeps the job seed and the event
    seeds as plain integers, so an event can be reproduced on its own.
    Without it the job seed that `current_seed` reports is used.

    A currents file an earlier start left there is replaced once every event
    is written and drawn, and stays as it was when one fails. The first
    `plots` events are also drawn into plot_path, named by the event: the
    drift paths with the deposits, and the currents.
    """
    slice_seed = (
        as_positive_seed(seed, max_value=MAX_INT64)
        if seed is not None
        else current_seed()
    )
    if slice_seed is not None:
        slice_seed = as_positive_seed(slice_seed, max_value=MAX_INT64)
    if events is None:
        events = read_deposits(deposits_path).events
    if not events:
        raise ValueError(f"{deposits_path} holds no event: there is no current to write")
    if detector is not None:
        events = [record for record in (deposits_in(record, detector) for record in events) if record.detector]
        if not events:
            raise ValueError(
                f"{deposits_path} holds no deposit in the detector {detector}: there is no current to write"
            )
    if plots > 0 and os.path.isdir(plot_path):
        # the pictures of this run only: those an earlier run left go
        for name in os.listdir(plot_path):
            if name.startswith(("current_", "drift_path_", "charge_per_electrode_")) and name.endswith(
                (".png", ".pdf", ".root")
            ):
                os.remove(os.path.join(plot_path, name))
    ends: dict[str, list[float]] = {}
    without_field = None
    dt = t_bin[1] if my_d.is_plugin() else t_bin[my_d.dimension]
    names = electrode_names(my_d.read_out_contact, my_d.read_ele_num)
    with replacing(currents_path) as written, CurrentsWriter(
        written, names, dt, seed=slice_seed
    ) as writer:
        for count, record in enumerate(events):
            drawn = count < plots
            ev_seed = None if slice_seed is None else event_seed(slice_seed, record.event)
            positions = [list(point) for point in zip(record.x, record.y, record.z, record.t)]
            step_starts = step_starts_of(record)
            my_current = CalCurrent(
                my_d, my_f, record.pairs, positions, keep_drift_paths=drawn, build_histograms=False,
                seed=ev_seed, spatial_seed=slice_seed, step_starts=step_starts,
            )
            for reason, (clusters, carriers) in my_current.ends.items():
                total = ends.setdefault(reason, [0, 0.0])
                total[0] += clusters
                total[1] += carriers
            if without_field is None and my_current.without_field is not None:
                without_field = (record.event, my_current.without_field)
            writer.append_sparse(sparse_event(record.event, my_current, ev_seed))
            if drawn:
                from .draw_drift_path import draw_drift_path

                os.makedirs(plot_path, exist_ok=True)
                draw_drift_path(my_d, list(zip(record.x, record.y, record.z)), my_f, my_current, plot_path, record.event)
                my_current.draw_currents(plot_path, record.event)
                if my_d.is_strip:
                    my_current.charge_collection_strip(plot_path, record.event)
                if my_d.is_pixel:
                    my_current.charge_collection_pixel(plot_path, record.event)
    log_ends(ends, without_field)


def sparse_event(event, my_current, ev_seed=None):
    """The sparse record of a CalCurrent as event `event`, drawn from `ev_seed`."""
    return SparseEventCurrents(
        event, my_current.t_start, my_current.n_bin, my_current.sparse_index, my_current.sparse_current,
        my_current.sparse_charge, my_current.pairs, my_current.sensitive_pairs, my_current.carriers_without_field,
        event_seed=ev_seed,
    )


def write_laser_currents(currents_path, my_d, my_f, my_l, plot_path=None, *, seed=None):
    """Drift the pairs of one laser pulse in the field, without diffusion, and
    write the currents they induce to the currents file as its event 0.

    `seed` is the seed of the job: the pulse draws from event_seed(seed, 0),
    and the file keeps the job seed and that event seed as plain integers.
    Without it the job seed that `current_seed` reports is used.

    A currents file an earlier start left there is replaced. With plot_path
    the currents are also drawn there.
    """
    slice_seed = (
        as_positive_seed(seed, max_value=MAX_INT64)
        if seed is not None
        else current_seed()
    )
    if slice_seed is not None:
        slice_seed = as_positive_seed(slice_seed, max_value=MAX_INT64)
    ev_seed = None if slice_seed is None else event_seed(slice_seed, 0)
    if os.path.exists(currents_path):
        os.remove(currents_path)
    my_current = CalCurrentLaser(
        my_d, my_f, my_l, diffusion=False, build_histograms=False,
        seed=ev_seed, spatial_seed=slice_seed,
    )
    log_ends(my_current.ends, None if my_current.without_field is None else (0, my_current.without_field))
    append_sparse_currents(
        currents_path, my_current.electrodes, my_current.t_bin,
        sparse_event(0, my_current, ev_seed), seed=slice_seed,
    )
    if plot_path is not None:
        os.makedirs(plot_path, exist_ok=True)
        my_current.draw_currents(plot_path, 0)


def laser_event(deposits_path):
    """The deposits of the one event, 0, of a laser deposit file, as lists,
    after checking the datasets as stored: `event` and `count` hold one
    integer each, 0 and n > 0; `detector` and the numbers x, y, z [um], t [s],
    e, pairs and t_fwhm [s] hold n values each, all finite, pairs not below 0
    and t_fwhm above 0. The file is then read as any deposit file
    (`read_deposits`), its attributes and detector names included."""
    numbers = ("x", "y", "z", "t", "e", "pairs", "t_fwhm")
    data = {}
    try:
        with h5py.File(deposits_path, "r") as file:
            for name in ("event", "count", "detector", *numbers):
                item = file.get(name)
                if item is not None and not isinstance(item, h5py.Dataset):
                    raise ValueError(f"{deposits_path}: {name} is not a dataset but {item}")
                data[name] = None if item is None else np.asarray(item[()])
    except (OSError, TypeError) as error:
        raise ValueError(f"{deposits_path}: not a readable deposit file: {error}") from error
    event, count = data["event"], data["count"]
    if event is None or event.dtype.kind not in "iu" or event.shape != (1,) or event[0] != 0:
        events = None if event is None else event.tolist()
        raise ValueError(f"{deposits_path}: a laser deposit file holds one event, 0, not the events {events}")
    if count is None or count.dtype.kind not in "iu" or count.shape != (1,) or count[0] <= 0:
        counts = None if count is None else count.tolist()
        raise ValueError(f"{deposits_path}: event 0 holds no deposit, or not one count of them, but {counts}")
    n = int(count[0])
    columns: dict[str, np.ndarray] = {}
    for name in ("detector", *numbers):
        values = data[name]
        if values is None or values.shape != (n,):
            shape = None if values is None else values.shape
            raise ValueError(f"{deposits_path}: event 0 has {n} deposits and values of {name} of shape {shape}")
        columns[name] = values
    for name in numbers:
        values = columns[name]
        if values.dtype.kind not in "iuf" or not np.isfinite(values).all():
            raise ValueError(f"{deposits_path}: {name} must be finite numbers, not {values.tolist()}")
    if (columns["pairs"] < 0).any():
        raise ValueError(f"{deposits_path}: pairs must not be negative, not {columns['pairs'].tolist()}")
    if (columns["t_fwhm"] <= 0).any():
        raise ValueError(f"{deposits_path}: t_fwhm must be positive and finite, not {columns['t_fwhm'].tolist()} s")
    try:
        read_deposits(deposits_path)
    except (KeyError, OSError, TypeError, ValueError) as error:
        raise ValueError(f"{deposits_path}: not a readable deposit file: {error}") from error
    return SimpleNamespace(**{name: columns[name].tolist() for name in numbers})


def write_laser_deposit_currents(deposits_path, currents_path, my_d, my_f, plot_path=None, *, seed=None):
    """Drift the groups of pairs of a laser deposit file (`laser_event`)
    in the field, without diffusion, and write the currents they induce to
    the currents file as its event 0.

    The groups of each width t_fwhm drift together and their currents are
    convolved with a Gaussian pulse of that width (`gaussian_pulse`); the
    currents of the widths are then added on one time axis, and together
    they make no more gain clusters than gain_max_carriers. The file is
    checked before anything is drifted. With plot_path the currents are also
    drawn there; the currents file replaces one an earlier start left only
    once it is written and drawn whole.
    """
    slice_seed = as_positive_seed(seed, max_value=MAX_INT64) if seed is not None else current_seed()
    if slice_seed is not None:
        slice_seed = as_positive_seed(slice_seed, max_value=MAX_INT64)
    ev_seed = None if slice_seed is None else event_seed(slice_seed, 0)
    record = laser_event(deposits_path)
    parts = []
    clusters = 0
    for group, width in enumerate(sorted(set(record.t_fwhm))):
        kept = [k for k, w in enumerate(record.t_fwhm) if w == width]
        pulse = SimpleNamespace(
            ionized_pairs=[record.pairs[k] for k in kept],
            track_position=[[record.x[k], record.y[k], record.z[k], record.t[k]] for k in kept],
            temporal_FWHM=width,
            timePulse=gaussian_pulse(width),
        )
        parts.append(CalCurrentLaser(
            my_d, my_f, pulse, keep_drift_paths=False, diffusion=False, build_histograms=False,
            gain_clusters_before=clusters,
            seed=ev_seed if group == 0 or ev_seed is None else subprocess_seed(ev_seed, "width", group),
            spatial_seed=slice_seed,
        ))
        if hasattr(parts[-1], "gain_current"):
            clusters += parts[-1].gain_current.clusters
    first = parts[0]
    t0 = min(part.t_start for part in parts)
    shifts = [(part.t_start - t0) / first.t_bin for part in parts]
    if any(abs(shift - round(shift)) > 1e-6 for shift in shifts):
        raise ValueError(
            f"{deposits_path}: the groups of different widths start {shifts} bins apart, not whole bins"
        )
    offsets = [round(shift) for shift in shifts]
    n_bin = max(offset + part.n_bin for offset, part in zip(offsets, parts))
    index = np.unique(np.concatenate([part.sparse_index for part in parts]))

    def on_one_axis(rows_of):
        rows = np.zeros((len(index), n_bin), dtype=np.float64)
        for offset, part in zip(offsets, parts):
            rows[np.searchsorted(index, part.sparse_index), offset:offset + part.n_bin] += rows_of(part)
        return rows

    charge = np.zeros(len(index), dtype=np.float64)
    ends: dict[str, list[int | float]] = {}
    for part in parts:
        charge[np.searchsorted(index, part.sparse_index)] += part.sparse_charge
        for reason, (clusters, carriers) in part.ends.items():
            total = ends.setdefault(reason, [0, 0.0])
            total[0] += clusters
            total[1] += carriers
    without = next((part.without_field for part in parts if part.without_field is not None), None)
    log_ends(ends, None if without is None else (0, without))
    current = on_one_axis(lambda part: part.sparse_current)
    event = SparseEventCurrents(
        0, t0, n_bin, index, current, charge,
        sum(part.pairs for part in parts),
        sensitive_pairs=sum(part.sensitive_pairs for part in parts),
        carriers_without_field=sum(part.carriers_without_field for part in parts),
        event_seed=ev_seed,
    )
    with replacing(currents_path) as written:
        append_sparse_currents(written, first.electrodes, first.t_bin, event, seed=slice_seed)
        if plot_path is not None:
            os.makedirs(plot_path, exist_ok=True)
            from . import draw

            parts_of = [lambda part: part._hole_rows[:, 1:-1], lambda part: part._electron_rows[:, 1:-1]]
            if hasattr(first, "gain_current"):
                parts_of += [
                    lambda part: part.gain_current.hole_bins[part.sparse_index, 1:-1],
                    lambda part: part.gain_current.electron_bins[part.sparse_index, 1:-1],
                ]
            dense = [
                _dense(dict(zip(index, rows)), first.read_ele_num, n_bin)
                for rows in [current, *(on_one_axis(rows_of) for rows_of in parts_of)]
            ]
            draw.draw_currents(plot_path, 0, t0, first.t_bin, *dense, *[None] * (5 - len(dense)))

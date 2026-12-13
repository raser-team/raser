import json
import math

import numpy as np
import pytest

from raser.core.analysis.eta_position import eta_correct_positions
from raser.core.analysis.eta_position import readout_strip_count
from raser.core.analysis.eta_position import strip_electrode_centers
from raser.core.analysis.eta_position import truth_covers_a_cell
from raser.core.analysis.eta_position import weighted_cluster_centers
from raser.core.analysis.waveform_stats import cell_offset
from raser.core.device.build_device import Detector
from raser.core.device.build_device import device_json
from raser.core.reconstruction.event_table import EventTable
from raser.core.reconstruction.event_table import cluster

THRESHOLD = 3.0e-3
AMPLITUDE_THRESHOLD = 5.0e-3


def _detector(name, **changes):
    definition = device_json(name)
    definition.update(changes)
    return Detector(name, definition)


# Deliberate change: the guard edge (l_x - N p_x)/2 dropped, so the first
# strip centre is p_x / 2 instead of x0 + p_x / 2; or the read pitch taken
# from p_x for a resistive layer, whose strips are five RC cells apart.
def test_strip_electrode_centers_lie_on_the_device_and_its_read_pitch_is_not_the_cell_pitch() -> None:
    # three independent strips of 20 um in a 100 um device: 20 um of guard on each side
    strips = _detector("SCIPP-DJ-LGAD-3-strip", l_x=100.0)
    centres, pitch = strip_electrode_centers(strips)
    assert readout_strip_count(strips) == 3
    assert centres == pytest.approx([30.0, 50.0, 70.0])
    assert pitch == pytest.approx(20.0)
    # a true hit on the centre of strip 0 is cell offset 0 about that centre,
    # where the old x / p_x put it at the halfway point of the cell
    assert cell_offset((30.0 - centres[0]) / pitch) == 0.0
    assert cell_offset(30.0 / strips.p_x) == -0.5

    # each resistive strip covers the RC cells [1, 3], [6, 8], [11, 13] of 15
    resistive = _detector("Virtual-HEPHY-SiC-AC-LGAD")
    centres, pitch = strip_electrode_centers(resistive)
    assert readout_strip_count(resistive) == 3
    assert centres == pytest.approx([50.0, 150.0, 250.0])
    assert pitch == pytest.approx(100.0)
    assert pitch != resistive.p_x
    assert cell_offset((50.0 - centres[0]) / pitch) == 0.0
    assert cell_offset(50.0 / resistive.p_x) == -0.5


# Deliberate change: the even spacing check dropped, so an uneven layer is
# divided by the first gap.
def test_strip_electrode_centers_of_uneven_strips_are_refused() -> None:
    definition = device_json("Virtual-HEPHY-SiC-AC-LGAD")
    definition["resistive_layer"]["strips"]["pad3"] = [11, 14]
    uneven = Detector("Virtual-HEPHY-SiC-AC-LGAD", definition)

    with pytest.raises(ValueError, match="not evenly spaced"):
        strip_electrode_centers(uneven)


def test_a_pad_or_a_single_strip_has_no_strip_axis() -> None:
    pad = _detector("HPK-Si-PiN")
    with pytest.raises(ValueError, match="not a strip device"):
        readout_strip_count(pad)
    single = _detector("SCIPP-DJ-LGAD-3-strip", read_ele_num=1)
    with pytest.raises(ValueError, match="at least 2"):
        strip_electrode_centers(single)


def _resistive_in_record_order():
    """The HEPHY layer with its spans named by their place, written as a node
    record writes a mapping: its keys sorted, aMiddle, bRight, zLeft."""
    definition = device_json("Virtual-HEPHY-SiC-AC-LGAD")
    definition["resistive_layer"]["strips"] = {"zLeft": [1, 3], "aMiddle": [6, 8], "bRight": [11, 13]}
    record = json.loads(json.dumps(definition, sort_keys=True))
    return Detector("Virtual-HEPHY-SiC-AC-LGAD", record), record


# Deliberate change: the centres taken in the order of resistive_layer.strips
# instead of the order of the table's electrodes: the sorted keys of a node
# record then walk 150, 250, 50 um and the layer is refused as uneven.
def test_strip_electrode_centers_pair_a_resistive_layer_by_electrode_name() -> None:
    device, record = _resistive_in_record_order()
    assert list(record["resistive_layer"]["strips"]) == ["aMiddle", "bRight", "zLeft"]

    centres, pitch = strip_electrode_centers(device, ["zLeft", "aMiddle", "bRight"])

    assert centres == pytest.approx([50.0, 150.0, 250.0])
    assert pitch == pytest.approx(100.0)


# Deliberate change: the positive-step check dropped, so a table whose columns
# are not in the order of the strips is divided by a negative pitch.
def test_a_read_out_order_that_does_not_follow_the_strips_is_refused() -> None:
    device, _ = _resistive_in_record_order()

    with pytest.raises(ValueError, match="not in the order of their strips"):
        strip_electrode_centers(device, ["aMiddle", "bRight", "zLeft"])
    with pytest.raises(ValueError, match="not one of resistive_layer.strips"):
        strip_electrode_centers(device, ["zLeft", "aMiddle", "pad9"])
    with pytest.raises(ValueError, match="2 read-out electrodes"):
        strip_electrode_centers(device, ["zLeft", "aMiddle"])


def _table(
    amplitude,
    area=None,
    tot=None,
    *,
    threshold=THRESHOLD,
    amplitude_threshold=AMPLITUDE_THRESHOLD,
    above=None,
) -> EventTable:
    """A table of the amplitudes given, with the cluster columns of
    `event_table.cluster` and `area` and `ToT` where their electrode is above
    the threshold."""
    amplitude = np.asarray(amplitude, dtype="float64")
    events, electrodes = amplitude.shape
    if above is None:
        above = (amplitude > 0) & (amplitude >= threshold)
    above = np.asarray(above, dtype=bool)
    found = [cluster(amplitude[k], threshold, amplitude_threshold) for k in range(events)]

    def members(values):
        if values is None:
            return np.where(above, amplitude, np.nan)
        return np.where(above, np.asarray(values, dtype="float64"), np.nan)

    return EventTable(
        [f"strip{k}" for k in range(electrodes)],
        threshold,
        amplitude_threshold,
        (),
        ["rising"] * electrodes,
        {
            "event": np.arange(events),
            "selected": np.array([size > 0 for size, _, _ in found]),
            "cluster_size": np.array([size for size, _, _ in found]),
            "cluster_center": np.array([centre for _, centre, _ in found]),
            "cluster_seed": np.array([seed for _, _, seed in found]),
            "traced": np.ones((events, electrodes), dtype=bool),
            "amplitude": amplitude,
            "above": above,
            "area": members(area),
            "ToT": members(tot),
        },
    )


# Deliberate change: the member set grown as the connected run of electrodes
# above the threshold about the seed (electrode 2, above the threshold but no
# seed's neighbour, then weights the centre to 1.2 instead of 1/3), or every
# electrode above the threshold taken as a member.
def test_the_members_of_an_area_or_tot_centre_are_the_cluster_of_the_reconstruction() -> None:
    # one seed at 8 mV, its neighbour at 4 mV above the 3 mV threshold, and a
    # third electrode above the threshold that no seed reaches
    table = _table([[8.0e-3, 4.0e-3, 4.0e-3, 4.0e-3]])

    assert table.columns["cluster_size"][0] == 2
    assert table.columns["cluster_center"][0] == pytest.approx(4.0 / 12.0)
    assert weighted_cluster_centers(table, "amplitude")[0] == pytest.approx(4.0 / 12.0)
    assert weighted_cluster_centers(table, "area")[0] == pytest.approx(4.0 / 12.0)
    assert weighted_cluster_centers(table, "ToT")[0] == pytest.approx(4.0 / 12.0)


# Deliberate change: the seed, neighbour and mask recomputed here instead of
# taken from `event_table.cluster_members`, so an electrode the table marks
# above the threshold joins the cluster although its amplitude is under it
# (centre 1.21428571 instead of 1.6).
def test_the_member_set_of_a_weight_is_the_one_the_reconstruction_takes() -> None:
    # 10 mV seeds on both sides of a 4 mV electrode the table marks above its
    # 5 mV threshold: the reconstruction leaves it out of the cluster
    table = _table(
        [[10.0e-3, 4.0e-3, 10.0e-3]],
        area=[[1.0, 9.0, 4.0]],
        threshold=5.0e-3,
        amplitude_threshold=9.0e-3,
        above=[[True, True, True]],
    )

    assert table.columns["cluster_size"][0] == 2
    assert weighted_cluster_centers(table, "area")[0] == pytest.approx(1.6)


# Deliberate change: `~np.isfinite(values)` in it dropped, so a member
# without a ToT is left out of the weighted sum and the centre is 0 instead
# of NaN; or the sum without a positive total not refused (0 / 0 is NaN).
def test_a_member_without_a_weight_or_a_cluster_leaves_the_centre_empty() -> None:
    table = _table(
        [[8.0e-3, 4.0e-3, 0.0, 0.0], [0.0, 0.0, 0.0, 0.0]],
        tot=[[9.0e-9, np.nan, np.nan, np.nan], [np.nan] * 4],
    )

    centres = weighted_cluster_centers(table, "ToT")

    assert math.isnan(centres[0])
    assert math.isnan(centres[1])
    assert math.isnan(weighted_cluster_centers(table, "area")[1])


def test_a_weight_that_is_not_known_is_refused() -> None:
    table = _table([[8.0e-3, 4.0e-3]])

    with pytest.raises(ValueError, match="one of amplitude, area, ToT"):
        weighted_cluster_centers(table, "charge")


def test_a_centre_that_is_not_finite_is_left_empty_by_the_eta_correction() -> None:
    corrected = eta_correct_positions(np.array([0.2, np.nan, 1.3]))

    assert corrected[0] == pytest.approx(-0.25)
    assert math.isnan(corrected[1])
    assert corrected[2] == pytest.approx(1.25)
    assert np.all(np.isnan(eta_correct_positions(np.array([np.nan, np.nan]))))


# Deliberate change: the offsets handed to np.interp with their repeats (a
# group of equal offsets then takes the last rank of its group: twenty centres
# of which ten are halfway would read 1.475 strips, not 0.75).
def test_eta_correction_gives_equal_offsets_the_middle_rank_of_their_group() -> None:
    # ten centres exactly halfway between two strips, ten at other offsets
    centres = np.concatenate([np.full(10, 0.5), 1.0 + 0.05 * np.arange(10)])

    corrected = eta_correct_positions(centres)

    # cell_offset(0.5) = -0.5 is the first group of ten of twenty: rank -0.25
    assert corrected[:10] == pytest.approx(0.75)
    # the first of the ten others takes 0.025, the last 0.475
    assert corrected[10] == pytest.approx(1.025)
    assert corrected[-1] == pytest.approx(1.475)


# Deliberate change: a repeated offset weighted by its own frequency in the
# rank of every event (the two zeros then read -0.5 and 0.0).
def test_eta_correction_ranks_a_repeated_offset_by_its_whole_group() -> None:
    corrected = eta_correct_positions(np.array([0.0, 0.0, 0.2, 0.4]))

    assert corrected == pytest.approx([-0.25, -0.25, 0.125, 0.375])


# Deliberate change: the degenerate sample not refused, so 20 centres at 0
# are mapped to -0.475 ... 0.475 and a width is reported from no information.
def test_eta_correction_is_empty_when_every_offset_is_the_same() -> None:
    assert np.all(np.isnan(eta_correct_positions(np.zeros(20))))
    # the same offset in two strips is no intra-cell position either
    assert np.all(np.isnan(eta_correct_positions(np.concatenate([np.full(10, 0.25), np.full(10, 1.25)]))))
    # equal-weight two-strip clusters round 0.5 and (w + 2w)/(2w) = 1.5 + eps
    # to -0.5 and -0.5 + 2e-16, or 1.5 - eps to +0.5 - 2e-16
    assert np.all(np.isnan(eta_correct_positions(np.array([0.5, 1.5000000000000002]))))
    assert np.all(np.isnan(eta_correct_positions(np.array([0.5, 1.4999999999999998]))))


def test_eta_correction_merges_a_periodic_boundary_tie_without_jumping_a_strip() -> None:
    # 1.4999999999999998 wraps onto -0.5 with 0.5, one strip above strip 1
    corrected = eta_correct_positions(np.array([0.5, 1.4999999999999998, 1.0, 1.2]))

    assert corrected[:2] == pytest.approx([0.75, 1.75])
    assert corrected[2:] == pytest.approx([1.125, 1.375])


# Deliberate change: each member of the +0.5 run wrapped on its own at
# `0.5 - tol`, so the same cluster one strip over, read 1.1e-16 lower, stays on
# strip 1 while its partner wraps to strip 1: 0.75 and 0.75, a strip lost.
def test_the_same_cluster_one_strip_over_wraps_with_its_whole_run() -> None:
    corrected = eta_correct_positions(np.array([0.499999999999, 1.499999999999, 1.0, 1.2]))

    assert corrected == pytest.approx([0.75, 1.75, 1.125, 1.375])


# Deliberate change: the same as above, two members of one run on one strip:
# the one at 0.5 - tol - 1e-16 keeps strip 0 and reads -0.25 instead of 0.75.
def test_two_members_of_one_run_on_one_strip_take_one_strip_and_one_rank() -> None:
    corrected = eta_correct_positions(np.array([0.4999999999990001, 0.49999999999899997, 0.0, 0.2]))

    assert corrected[:2] == pytest.approx([0.75, 0.75])


# Deliberate change: neighbours compared by their rounded difference alone; it
# rounds onto 1e-12 although the exact one is 1e-12 + 7.6e-29, and the two
# offsets read as one group, a sample without a calibration.
def test_neighbours_whose_difference_rounds_onto_the_tolerance_are_compared_exactly() -> None:
    corrected = eta_correct_positions(np.array([1.5625e-13, 1.15625e-12]))

    assert corrected == pytest.approx([-0.25, 0.25])


# Deliberate change: +0.5 - eps wrapped only when -0.5 also appears in the
# sample, so [1.4999999999999998, 1.0, 1.2] stays on strip 1 instead of 2
# and shifts every event by 1/3 pitch.
def test_eta_correction_wraps_a_rounded_halfway_point_without_a_minus_half_partner() -> None:
    expected = eta_correct_positions(np.array([1.5, 1.0, 1.2]))
    assert expected == pytest.approx([5.0 / 3.0, 1.0, 4.0 / 3.0])

    below = eta_correct_positions(np.array([1.4999999999999998, 1.0, 1.2]))
    above = eta_correct_positions(np.array([1.5000000000000002, 1.0, 1.2]))

    assert np.array_equal(below, expected)
    assert np.array_equal(above, expected)


def _two_strip_centres(first: float, second: float) -> list[float]:
    """The read-out centres of two clusters that share a pitch in the ratio
    [1 - g, g]: the reconstruction gives back each `g`."""
    return [cluster([1.0 - value, value], 0.1, 0.2)[1] for value in (first, second)]


# Deliberate change: the seam group split value by value at `0.5 - tol`
# before grouping by neighbour distance, so the same two-strip cluster shifted
# by one strip reads two offsets 2.2e-16 apart as two groups and the sample
# that must be refused a calibration gets finite corrections (0.75, 1.25).
def test_a_seam_tie_two_float64_steps_apart_is_one_group_for_both_uses() -> None:
    r = np.nextafter(0.5 - 1e-12, 1.0)
    weights = 0.020 * np.array([1.0 - r, r])
    centres = [
        cluster([weights[0], weights[1], 0.0], 0.004, 0.008)[1],
        cluster([0.0, weights[0], weights[1]], 0.004, 0.008)[1],
    ]

    corrected = eta_correct_positions(np.array(centres))

    assert np.all(np.isnan(corrected))
    assert not truth_covers_a_cell(np.array(centres))


# Deliberate change: compare the offsets only after wrapping the values just
# below +0.5, where the float64 spacing doubles; this pair is
# 9.999778782798785e-13 apart, inside the tolerance, and must stay one group.
def test_offsets_within_the_tolerance_are_one_group_for_both_uses() -> None:
    centres = _two_strip_centres(0.4999999999980001, 0.4999999999990001)
    assert centres == [0.4999999999980001, 0.4999999999990001]
    truth = np.array([*centres, -0.30, 0.0, 0.20])

    corrected = eta_correct_positions(np.array(centres))

    assert np.all(np.isnan(corrected))
    assert not truth_covers_a_cell(truth)  # four offset groups, not five


# Deliberate change: the two runs across the seam joined unconditionally, so
# two offsets 1.0000333894311098e-12 apart, beyond the tolerance, read as one
# group and lose their two ranks.
def test_offsets_beyond_the_tolerance_keep_their_two_ranks() -> None:
    centres = _two_strip_centres(0.49999999999800016, 0.4999999999990002)
    assert centres == [0.49999999999800016, 0.4999999999990002]
    truth = np.array([*centres, -0.30, 0.0, 0.20])

    corrected = eta_correct_positions(np.array(centres))

    assert corrected == pytest.approx([0.25, 0.75])
    assert truth_covers_a_cell(truth)  # five offset groups cover 0.7 pitch


# Deliberate change: the coverage requirement dropped, so a fixed focus and a
# beam that hits one place in the cell take the CDF inversion as uniform.
def test_truth_covers_a_cell_only_when_it_fills_the_pitch() -> None:
    assert truth_covers_a_cell(np.array([-0.45, -0.2, 0.0, 0.2, 0.45]))

    assert not truth_covers_a_cell(np.full(30, 1.5))  # a fixed focus
    assert not truth_covers_a_cell(np.array([0.0, 0.1, 0.2, 0.3, 0.4]))  # five values, 0.4 pitch
    assert not truth_covers_a_cell(np.array([0.0, 0.0, 0.1, 0.1, 0.4, 0.4]))  # three values
    assert not truth_covers_a_cell(np.array([]))
    # narrow beam of 0.4 um straddling a strip edge (10 + 20 * 0.5 = 20 um):
    # coverage is 0.02 pitch even though linear max - min is 0.995
    narrow_um = np.array([19.8, 19.9, 20.0, 20.1, 20.2])
    assert not truth_covers_a_cell((narrow_um - 10.0) / 20.0)
    # a 0.5-pitch beam straddling the same edge still covers half a cell
    half_um = np.array([15.0, 17.5, 20.0, 22.5, 25.0])
    assert truth_covers_a_cell((half_um - 10.0) / 20.0)


# Deliberate change: the cell offset taken without the correction's integer
# part (eta instead of round(g) + eta): a cluster reads back about its cell,
# not about zero, and the corrected width is a half-cell wide.
def test_eta_correction_straightens_a_uniform_beam_distorted_by_charge_sharing() -> None:
    generator = np.random.default_rng(7)
    events = 20000
    offset = generator.uniform(-0.5, 0.5, events)
    cell = generator.integers(0, 3, events).astype("float64")
    # the reconstructed offset is the true one plus an S-shaped distortion
    distorted = offset + 0.12 * np.sin(2.0 * np.pi * offset) + generator.normal(0.0, 0.01, events)
    centres = cell + distorted
    truth_axis = cell + offset

    corrected = eta_correct_positions(centres)

    assert np.all(np.isfinite(corrected))
    assert np.all(np.abs(corrected - np.round(corrected)) <= 0.5)
    raw_residual = centres - truth_axis
    corrected_residual = corrected - truth_axis
    assert np.std(raw_residual) > 0.05
    assert np.std(corrected_residual) < np.std(raw_residual) / 4.0
    assert np.std(corrected_residual) == pytest.approx(0.01, abs=1.0e-2)
    assert np.mean(corrected_residual) == pytest.approx(0.0, abs=5.0e-3)

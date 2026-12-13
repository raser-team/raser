"""The strip position of a point: cluster centres, their residuals and their
eta calibration, written into result.json and drawn.

Only a device whose read-out electrodes are strips, and more than one of
them, has a one-dimensional cluster centre to measure: a pad or a pixel
device, and a strip device read out on one strip, are left alone. The
quantities are computed and drawn by `WaveformStatistics`, the class the
waveform statistics were written with: its `gravity_center_fill` and
`gravity_center_error_fit` take the centre of each event and its residual,
and its `ita_calibration` the true and the reconstructed offset of the same
events. The class is used once the device is known to be a strip device read
out on more than one strip, so that a point of a pad, a pixel or a single
strip neither draws nor needs PyROOT.

The truth is not in the reconstruction table: it is read from the deposit
file of the same job, by event number, as the energy-weighted x of the steps
in the position. A laser deposits no energy on the pairs; its steps are
weighted by the pairs instead.

The device of a position is not named by the position. The workflow maps the
placed positions of a Geant4 setup to the slots of the device table, and one
slot may hold several positions. The deposit node of the job records the
device file of every slot, and the current node records the field node the
position reads, "field.<slot>", or "field" for the one device of the chain:
the two name the device a position was read out with.
"""

from __future__ import annotations

import numpy as np

from raser.core.analysis.eta_position import WEIGHTS
from raser.core.analysis.eta_position import eta_correct_positions
from raser.core.analysis.eta_position import readout_strip_count
from raser.core.analysis.eta_position import strip_electrode_centers
from raser.core.analysis.eta_position import truth_covers_a_cell
from raser.core.analysis.eta_position import weighted_cluster_centers
from raser.core.analysis.waveform_stats import SAVE_FORMATS
from raser.core.analysis.waveform_stats import WaveformStatistics
from raser.core.deposit.deposits import read_deposits

from .files import device_of
from .files import slice_file

# The formats of the strip figures: the result page of a point shows the png
# and the paper takes the pdf.
# The tag the stage hands the figures of WaveformStatistics, which take one
# even when the file name is given.
TAG = "strip"


def write_strip_position(result, tables, pictures, position=None):
    """Add "spatial_resolution" to `result` and draw the strip figures in
    `pictures`, for the device the deposits of this point name.

    result   : the result of one position, as point.py builds it
    tables   : what `point_tables` gives
    pictures : the folder of the plots of this position
    position : the position whose slot is read, None for a chain of one

    Nothing is added, and no figure is drawn, for a table whose hits are not
    the signal waveforms, for a device that is not a strip device with more
    than one read-out strip, or for a job whose deposit node carries no
    device (a table built outside the chain).
    """
    if not tables:
        return
    if any(table.hits != "signal" for _, _, _, table in tables):
        return
    device = _device_of(tables[0][1], tables[0][2], position)
    if device is None or not device.is_strip or readout_strip_count(device) < 2:
        return
    electrodes = _electrodes_of(tables)
    strip_x, pitch = strip_electrode_centers(device, electrodes)
    stats = WaveformStatistics(device, tables[0][3].threshold, tables[0][3].amplitude_threshold)
    stats.output_path = str(pictures)
    clusters, truth = _events_of(tables, position)
    result["spatial_resolution"] = {
        weight: _weight_result(stats, clusters[weight], truth, weight, pitch, float(strip_x[0]), len(strip_x))
        for weight in WEIGHTS
    }


def _electrodes_of(tables):
    """The read-out electrodes of the point, by name, from the first job: the
    jobs of one point read out the same ones, and the columns of a job's
    table are the order the device was built in, not the sorted order a node
    record writes its mapping in."""
    electrodes = list(tables[0][3].electrodes)
    for _, experiment, nodes, table in tables[1:]:
        if list(table.electrodes) != electrodes:
            raise ValueError(
                f"{experiment} {nodes}: the jobs of the point read out different electrodes: "
                f"{electrodes} and {list(table.electrodes)}"
            )
    return electrodes


def _device_of(experiment, nodes, position):
    """The Detector the job of `position` read out, from the device files its
    deposit node recorded; None for a job that kept no deposit node, as a
    table built outside the chain.

    A chain whose current node reads "field" (no slot suffix) takes its single
    device file; one whose current node reads "field.<slot>" takes that slot's
    device file, even if only one device remains in the deposit record. A
    deposit node that names no device for the slot is an error."""
    record = slice_file(experiment, nodes, "deposit").parent / "node.json"
    if not record.is_file():
        return None
    return device_of(experiment, nodes, position)


def _events_of(tables, position):
    """The cluster centre of the selected events of the point, by weight, and
    their true incident x [um]."""
    centres: dict[str, list[np.ndarray]] = {weight: [] for weight in WEIGHTS}
    truth: list[np.ndarray] = []
    for _, experiment, nodes, table in tables:
        deposits = read_deposits(str(slice_file(experiment, nodes, "deposit")))
        incident = _incident_x(deposits, position)
        numbers = np.asarray(table.columns["event"])
        chosen = np.asarray(table.columns["selected"], dtype=bool)
        truth.append(
            np.array([incident.get(int(number), np.nan) for number in numbers[chosen]], dtype="float64")
        )
        for weight in WEIGHTS:
            centres[weight].append(weighted_cluster_centers(table, weight)[chosen])
    return (
        {weight: np.concatenate(values) for weight, values in centres.items()},
        np.concatenate(truth),
    )


def _incident_x(deposits, position=None):
    """The incident x [um] of every event of `deposits` in the slot of
    `position`: the x of its steps weighted by their energy, or by their
    pairs where every step deposits no energy, as a laser's. NaN where the
    slot has no step or a non-positive total weight."""
    incident = {}
    for event in deposits.events:
        steps = [k for k, name in enumerate(event.detector) if position in (None, name)]
        if not steps:
            incident[event.event] = float("nan")
            continue
        places = np.array([event.x[k] for k in steps], dtype="float64")
        energy = np.array([event.e[k] for k in steps], dtype="float64")
        if np.any(energy != 0):
            weights = energy
        elif event.pairs is not None:
            weights = np.array([event.pairs[k] for k in steps], dtype="float64")
        else:
            incident[event.event] = float("nan")
            continue
        total = float(weights.sum())
        incident[event.event] = (
            float(np.dot(places, weights) / total) if total > 0 and np.all(np.isfinite(weights)) else float("nan")
        )
    return incident


def _weight_result(stats, centres, truth, weight, pitch_um, origin_x_um, strips):
    """What one weight gives: the figure and the fit of its clusters, the fit
    of its residual, and the correction of its residual by the eta map."""
    stats.gravity_center_fill(
        centres, f"gravity_center_{weight}", TAG, filename=f"gravity_center_{weight.lower()}",
        save_formats=SAVE_FORMATS, x_title="Cluster centre [strip]", electrodes_count=strips,
    )
    truth_axis = (truth - origin_x_um) / pitch_um
    entry = stats.gravity_center_error_fit(
        centres - truth_axis, f"gravity_center_error_{weight}", TAG,
        filename=f"gravity_center_error_{weight.lower()}", save_formats=SAVE_FORMATS,
        x_title="Centroid residual [pitch]", pitch_um=pitch_um,
    )
    entry["eta_corrected"] = _eta_corrected(stats, centres, truth_axis, weight, pitch_um)
    stats.ita_calibration(
        centres, truth, pitch_um, f"eta_calibration_{weight}", TAG, origin_x=origin_x_um,
        filename=f"eta_calibration_{weight.lower()}", save_formats=SAVE_FORMATS,
    )
    return entry


def _eta_corrected(stats, centres, truth_axis, weight, pitch_um):
    """The fit of the residual after Turchetta's eta correction, or why the
    correction does not apply to this sample.

    The correction takes a uniform true incidence in each cell. A fixed focus
    or a single illuminated spot does not fill a cell, and a sample whose
    reconstructed offsets all fall at one place in the cell cannot tell the
    intra-cell position from the observed spread: neither is corrected, the
    original residual and the calibration map are left beside the reason.

    The map and the width are of the same events, and the entry says so with
    "in_sample": it is no independent test of the correction.
    """
    finite = int(np.count_nonzero(np.isfinite(centres)))
    paired = np.isfinite(centres) & np.isfinite(truth_axis)
    paired_count = int(np.count_nonzero(paired))
    if finite and not paired_count:
        return {"events": finite, "error": "the events carry no true incidence to calibrate against"}
    paired_centres = centres[paired]
    paired_truth = truth_axis[paired]
    if paired_count and not truth_covers_a_cell(paired_truth):
        return {
            "events": paired_count,
            "error": "truth positions do not span the intra-cell pitch for uniform-illumination eta inversion",
        }
    corrected = eta_correct_positions(paired_centres)
    if paired_count and not np.any(np.isfinite(corrected)):
        return {
            "events": paired_count,
            "error": "the reconstructed centroids share one intra-cell offset: no eta calibration",
        }
    entry = stats.gravity_center_error_fit(
        corrected - paired_truth, f"eta_corrected_error_{weight}", TAG,
        filename=f"eta_corrected_error_{weight.lower()}", save_formats=SAVE_FORMATS,
        x_title="Centroid residual after eta [pitch]", pitch_um=pitch_um,
    )
    if "error" not in entry:
        entry["in_sample"] = True
    return entry

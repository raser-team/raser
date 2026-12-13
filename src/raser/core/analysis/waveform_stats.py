'''
Description:  wavefrom_stats.py
@Date       : 2025
@Author     : Chenxi Fu
@version    : 1.0
'''


import itertools
import math
import os
from array import array
from pathlib import Path
from typing import Any

import numpy as np

from raser.core.analysis.resolution import MINIMUM_EVENTS
from raser.supports import figures

# where the Landau density of ROOT peaks for location 0 and width 1 (TMath::Landau)
LANDAU_PEAK = -0.22278298
# the formats `supports.figures` saves a ROOT canvas in
SAVE_FORMATS = ("png", "pdf", "root")
# the room above the tallest bin or curve of a count axis: a factor of its
# height on a linear axis, a factor of its value on a log axis
LINEAR_HEADROOM = 1.1
LOG_HEADROOM = 2.0
_CANVAS_COUNTER = itertools.count()
# PyROOT, imported by the first fit or figure that needs it
_IMPORTED_ROOT = None


def __getattr__(name: str):
    """`ROOT` of this module, as a caller or a test reads it to patch it."""
    if name == "ROOT":
        return _root()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _root():
    """PyROOT, imported when a fit or a figure needs it.

    `bin_edges` and `cell_offset` are pure numpy: importing this module for
    them, as the analysis of a point whose device is no strip does, imports no
    ROOT at all; a test that patched the `ROOT` of this module gets its patch.
    """
    patched = globals().get("ROOT")
    if patched is not None:
        return patched
    global _IMPORTED_ROOT
    if _IMPORTED_ROOT is None:
        import ROOT as root_module

        _IMPORTED_ROOT = root_module
    return _IMPORTED_ROOT


def _finite_values(values, *, strict: bool = False) -> list[float]:
    """Return finite float values, filtering out None, NaN, and +/-Inf."""
    if isinstance(values, np.ndarray) and values.dtype.kind in "fiu":
        finite = values[np.isfinite(values)]
        return [float(value) for value in finite]
    cleaned: list[float] = []
    for value in values:
        if value is None or (not strict and isinstance(value, bool)):
            continue
        try:
            numeric = float(value)
        except (TypeError, ValueError):
            if strict:
                raise ValueError(f"value {value!r}: a number, or None where there is none") from None
            continue
        if math.isfinite(numeric):
            cleaned.append(numeric)
    return cleaned


def _frame(pad) -> None:
    """Room in `pad` for the axis titles of `supports.figures`."""
    pad.SetLeftMargin(0.12)
    pad.SetBottomMargin(0.13)


def _canvas():
    """The canvas of `supports.figures` for one figure, with room for its axis titles."""
    _root().gROOT.SetBatch(True)
    canvas = figures.canvas()
    _frame(canvas)
    return canvas


def _figure_stem(tag, model, filename):
    """The name of a figure without extension: `filename` when given, else
    the tag of the run and the model of the quantity drawn."""
    if filename is not None:
        return filename
    if tag is None:
        raise ValueError("a figure needs a filename, or the tag of the run to name it by")
    return f"{tag}_{model}"


def save_canvas(canvas, output_path: str | Path, stem: str, save_formats) -> None:
    """Write `canvas` into `output_path`: for `SAVE_FORMATS`, `<stem>.png`,
    `.pdf` and `.root` by `supports.figures`, whose file names are lowercase
    words; for any other `save_formats`, `<stem>.<format>` for each of them,
    in that order. The caller closes the canvas."""
    if tuple(save_formats) == SAVE_FORMATS:
        figures.save_canvas(canvas, output_path, stem)
        return
    destination = Path(output_path)
    destination.mkdir(parents=True, exist_ok=True)
    for ext in save_formats:
        canvas.SaveAs(str(destination / f"{stem}.{ext}"))


def _style_histogram(histo, x_title: str, y_title: str = "Events") -> None:
    """The axis titles of `histo` and the style of `supports.figures`, read
    from gStyle as the canvas of the figure set it: call it after the canvas
    is made."""
    histo.UseCurrentStyle()
    histo.GetXaxis().SetTitle(x_title)
    histo.GetYaxis().SetTitle(y_title)
    colour = figures.root_color(figures.HISTOGRAM)
    histo.SetLineColor(colour)
    histo.SetFillColor(colour)


def _style_fit(fit_func) -> None:
    fit_func.SetLineColor(figures.root_color(figures.TOTAL))
    fit_func.SetLineStyle(1)
    fit_func.SetLineWidth(2)


def _count_axis(pad, histo, *curves) -> None:
    """The count axis of `histo` in `pad` as `supports.figures` has it: log
    when the bins call for it (`figures.log_counts`), linear with integer
    ticks otherwise. The tallest bin and the top of every curve of `curves`
    lie inside the frame, with room above them."""
    counts = [histo.GetBinContent(index) for index in range(1, histo.GetNbinsX() + 1)]
    top = max([max(counts), *(curve.GetMaximum(curve.GetXmin(), curve.GetXmax()) for curve in curves)])
    if figures.log_counts(counts):
        pad.SetLogy(1)
        histo.SetMinimum(0.5 * min(count for count in counts if count > 0))
        histo.SetMaximum(LOG_HEADROOM * top)
        return
    axis = histo.GetYaxis()
    axis.SetLimits(0.0, LINEAR_HEADROOM * top)
    figures.integers(axis)
    histo.SetMinimum(axis.GetXmin())
    histo.SetMaximum(axis.GetXmax())


def _note():
    """A TLatex in pad coordinates in the label size of `supports.figures`."""
    tex = _root().TLatex()
    tex.SetNDC(1)
    tex.SetTextFont(43)
    tex.SetTextSize(figures.LABEL_PIXELS)
    return tex


def bin_edges(low, high, bins):
    """Float64 edges of `bins` equal bins that rise strictly, from `low` to
    the float64 next above `high`, so that a value equal to `high` lies in
    the last bin. Values that are all the same, or no values, get a range one
    unit wide. A range narrower than four float64 steps of its larger bound
    a bin, a step being the smallest normal float64 at least, is widened
    downwards to that: narrower bins do not all differ. A range that is not
    finite, or whose `high` is below `low`, is refused."""
    low, high = float(low), float(high)
    if low == high:
        low, high = low - 0.5, low + 0.5
    top = float(np.nextafter(high, np.inf))
    if not (low <= high and np.isfinite(top - low)):
        raise ValueError(f"histogram range {low} to {high}: a finite range, the lower bound first")
    least = 4 * bins * max(np.spacing(max(abs(low), abs(top))), np.finfo(float).tiny)
    return np.linspace(min(low, top - least), top, bins + 1)


def cell_offset(position):
    """`position` [pitch] from its nearest electrode, in [-0.5, 0.5): halfway
    between two electrodes it is -0.5, from the upper one."""
    offset = position - round(position)
    return -0.5 if offset == 0.5 else offset


def _fit_status(fit_result) -> int:
    if fit_result is None:
        return -1
    try:
        ptr = fit_result.Get()
    except (AttributeError, ReferenceError):
        return int(fit_result)
    if not ptr:
        return 1
    return int(ptr.Status())


def _fit_data_normal(histo, x_min, x_max):
    """Fit data distribution with Gaussian and return parameters plus fit status."""
    root = _root()
    fit_func_1 = root.TF1("fit_func_1", "gaus", x_min, x_max)
    # "S" hands the result back so its status can be checked; "N" keeps Fit
    # from opening a default c1 canvas of its own.
    fit_result = histo.Fit(fit_func_1, "ROQ+SN", "", x_min, x_max)
    status = _fit_status(fit_result)

    mean = fit_func_1.GetParameter(1)
    mean_error = fit_func_1.GetParError(1)
    sigma = fit_func_1.GetParameter(2)
    sigma_error = fit_func_1.GetParError(2)
    fit_func_1.SetLineWidth(2)
    return fit_func_1, mean, mean_error, sigma, sigma_error, status


def fit_data_normal(histo, x_min, x_max, *, status=None):
    """Fit data distribution with Gaussian.

    `status`, a list given by the caller, takes the status of the fit: 0 when
    it converged, and nonzero when the fit failed or left no result.
    """
    fit_func_1, mean, mean_error, sigma, sigma_error, status_code = _fit_data_normal(histo, x_min, x_max)
    if status is not None:
        status.append(status_code)
    return fit_func_1, mean, mean_error, sigma, sigma_error


def _fit_data_landau(histo, x_min, x_max):
    """Fit data distribution with Landau and return parameters plus fit status."""
    root = _root()
    fit_func_1 = root.TF1("fit_func_1", "landau", x_min, x_max)
    fit_result = histo.Fit(fit_func_1, "ROQ+SN", "", x_min, x_max)
    status = _fit_status(fit_result)

    sigma = fit_func_1.GetParameter(2)
    sigma_error = fit_func_1.GetParError(2)
    # parameter 1 of 'landau' is a location: the density peaks LANDAU_PEAK widths from it
    mean = fit_func_1.GetParameter(1) + LANDAU_PEAK * sigma
    mean_error = fit_func_1.GetParError(1)  # of the location
    fit_func_1.SetLineWidth(2)
    return fit_func_1, mean, mean_error, sigma, sigma_error, status


def fit_data_landau(histo, x_min, x_max):
    """Fit data distribution with Landau."""
    return _fit_data_landau(histo, x_min, x_max)[:5]


class WaveformStatistics:
    def __init__(
        self,
        my_d,
        threshold,
        amplitude_threshold,
    ):
        electrodes = getattr(my_d, "electrodes", None)
        read_ele_num: int
        if electrodes == "pad":
            read_ele_num = 1
            self.pitch_x = my_d.l_x
            self.pitch_y = my_d.l_y
        elif electrodes == "strip":
            read_ele_num = int(my_d.read_ele_num)
            self.pitch_x = my_d.p_x
            self.pitch_y = my_d.l_y
        elif electrodes == "pixel":
            pixel_count = getattr(my_d, "read_ele_num", None)
            read_ele_num = (
                int(pixel_count)
                if pixel_count is not None
                else int(my_d.x_ele_num * my_d.y_ele_num)
            )
            self.pitch_x = my_d.p_x
            self.pitch_y = my_d.p_y
        elif electrodes is not None:
            raise ValueError(f"Unsupported detector electrodes for waveform statistics: {electrodes!r}")
        else:
            det_model = my_d.det_model.lower()
            if det_model == "planar" or det_model == "lgad":
                read_ele_num = 1
                self.pitch_x = my_d.l_x
                self.pitch_y = my_d.l_y
            elif "strip" in det_model:
                read_ele_num = int(my_d.read_ele_num)
                self.pitch_x = my_d.p_x
                self.pitch_y = my_d.l_y
            elif "pixel" in det_model:
                pixel_count = getattr(my_d, "read_ele_num", None)
                read_ele_num = (
                    int(pixel_count)
                    if pixel_count is not None
                    else int(my_d.x_ele_num * my_d.y_ele_num)
                )
                self.pitch_x = my_d.p_x
                self.pitch_y = my_d.p_y
            else:
                raise ValueError(f"Unsupported detector model for waveform statistics: {my_d.det_model}")

        # TODO: establish a better method to get the coordinate of the electrode
        self.detector = my_d
        self.read_ele_num = int(read_ele_num)
        self.threshold = threshold
        self.amplitude_threshold = amplitude_threshold
        self.data: dict = {}
        self.waveforms: list[list] = [[] for _ in range(self.read_ele_num)]
        self._kept: list[object] = []

    def draw(self, output_path, tag, vis=False):
        if tag is None:
            raise ValueError("Waveform statistics output tag must be explicit")
        output_path = Path(output_path)
        output_path.mkdir(parents=True, exist_ok=True)
        self.output_path = str(output_path)

        if vis is True:
            root = _root()
            root.gROOT.SetBatch(True)
            for j in range(self.read_ele_num):
                canvas = root.TCanvas(f"waveform_stats_vis_{next(_CANVAS_COUNTER)}", "Canvas", 800, 600)
                multigraph = root.TMultiGraph("mg", "")
                count = 0
                for waveform in self.waveforms[j]:
                    if count > 100:
                        break
                    x = [float(i[0]) for i in waveform]
                    y = [float(i[1]) for i in waveform]
                    graph = root.TGraph(len(x), array("f", x), array("f", y))
                    multigraph.Add(graph)
                    count += 1
                multigraph.Draw("APL")
                canvas.SaveAs(os.path.join(self.output_path, f"waveform_electrode_{j}.pdf"))
                canvas.SaveAs(os.path.join(self.output_path, f"waveform_electrode_{j}.png"))
                canvas.Close()

        fit_calls = [
            ("ToA", self.time_resolution_fit(self.data["ToA"], "ToA", tag)),
            *(
                (name, self.time_resolution_fit(self.data[name], name, tag))
                for name in self.data
                if name.startswith("CFD")
            ),
            ("charge", self.amplitude_fit(self.data["charge"], "charge", tag)),
            ("amplitude", self.amplitude_fit(self.data["amplitude"], "amplitude", tag)),
            ("ToT", self.amplitude_fit(self.data["ToT"], "ToT", tag)),
        ]
        for key, res in fit_calls:
            if isinstance(res, dict) and "error" in res:
                print(f"{key}: {res['error']}")
        self.gravity_center_fill(self.data["gravity_center_ToT"], "gravity_center_ToT", tag)
        self.gravity_center_fill(self.data["gravity_center_amplitude"], "gravity_center_amplitude", tag)
        self.gravity_center_fill(self.data["gravity_center_charge"], "gravity_center_charge", tag)
        self.cluster_size_fill(self.data["cluster_size_ToT"], "cluster_size_ToT", tag)
        self.cluster_size_fill(self.data["cluster_size_amplitude"], "cluster_size_amplitude", tag)
        self.cluster_size_fill(self.data["cluster_charge"], "cluster_size_charge", tag)
        self.gravity_center_error_fit(self.data["gravity_center_ToT_error"], "gravity_center_ToT_error", tag)
        self.gravity_center_error_fit(
            self.data["gravity_center_amplitude_error"], "gravity_center_amplitude_error", tag
        )
        self.gravity_center_error_fit(self.data["gravity_center_charge_error"], "gravity_center_charge_error", tag)
        self.ita_calibration(
            self.data["gravity_center_ToT"], self.data["original_x"], self.pitch_x, "ita_calibration_ToT", tag
        )
        self.ita_calibration(
            self.data["gravity_center_amplitude"],
            self.data["original_x"],
            self.pitch_x,
            "ita_calibration_amplitude",
            tag,
        )
        self.ita_calibration(
            self.data["gravity_center_charge"], self.data["original_x"], self.pitch_x, "ita_calibration_charge", tag
        )

    def fill_data(self, data):
        for key in data:
            try:
                self.data[key].append(data[key])
            except KeyError:
                self.data[key] = []
                self.data[key].append(data[key])

    def draw_time_resolution_fit(self, drawing, pad, *, held=None):
        """Draw the binned-time fit `drawing` of `time_resolution_fit` into
        `pad`: its histogram, Gaussian curve, legend and width.

        `drawing` is an item of the `keep` list that `time_resolution_fit`
        fills; a figure of several channels therefore fits each channel once.
        `pad` is a canvas of `supports.figures` or a pad of one.
        `held` is the list the drawn objects are kept alive in, `_kept` of
        this instance when not given."""
        histo, fit_func_1, sigma_ps, sigma_error_ps, x_title = drawing
        root = _root()
        pad.cd()
        _frame(pad)
        _style_histogram(histo, x_title)
        _style_fit(fit_func_1)
        _count_axis(pad, histo, fit_func_1)
        leg = root.TLegend(0.70, 0.74, 0.88, 0.86)
        leg.AddEntry(fit_func_1, "Fit", "L")
        leg.AddEntry(histo, "Sim", "F")
        histo.Draw()
        fit_func_1.Draw("same")
        leg.Draw("same")
        tex = _note()
        tex.DrawLatexNDC(0.16, 0.82, f"#sigma = {sigma_ps:.2f} #pm {sigma_error_ps:.2f} ps")
        (self._kept if held is None else held).extend((histo, fit_func_1, leg, tex))

    def time_resolution_fit(
        self,
        input_data,
        model,
        tag,
        *,
        x_scale: float = 1.0,
        x_title: str | None = None,
        filename: str | None = None,
        save_formats: tuple[str, ...] = ("pdf", "C"),
        min_events: int = MINIMUM_EVENTS,
        pad=None,
        keep=None,
    ):
        if not (math.isfinite(x_scale) and x_scale > 0):
            raise ValueError(f"x_scale must be finite and positive, got {x_scale!r}")
        data = _finite_values(input_data)
        if len(data) < min_events:
            return {"events": len(data), "error": f"{len(data)} values, fewer than {min_events}"}

        scaled = [value * x_scale for value in data]
        x2_min = min(scaled)
        x2_max = max(scaled)
        n2_bin = 100
        if model.startswith("CFD") and len(scaled) >= 20:
            sorted_data = sorted(scaled)
            x2_min = sorted_data[int(0.02 * (len(sorted_data) - 1))]
            x2_max = sorted_data[int(0.98 * (len(sorted_data) - 1))]
            n2_bin = 30
        if not (x2_min < x2_max):
            return {"events": len(data), "error": "all values in fit range are equal (zero spread)"}

        root = _root()
        histo = root.TH1F("", "", n2_bin, bin_edges(x2_min, x2_max, n2_bin))
        histo.SetDirectory(0)
        for value in scaled:
            histo.Fill(value)
        fit_func_1, mean_scaled, mean_error_scaled, sigma_scaled, sigma_error_scaled, status = _fit_data_normal(
            histo, x2_min, x2_max
        )
        if status != 0:
            return {"events": len(data), "error": f"Gaussian fit failed with status {status}"}
        mean_s = float(mean_scaled) / x_scale  # in second
        mean_error_s = float(mean_error_scaled) / x_scale
        sigma_s = float(sigma_scaled) / x_scale  # in second
        sigma_error_s = float(sigma_error_scaled) / x_scale
        if not all(math.isfinite(val) for val in (mean_s, mean_error_s, sigma_s, sigma_error_s)):
            return {"events": len(data), "error": "Gaussian fit produced non-finite parameters"}
        if sigma_s <= 0:
            return {"events": len(data), "error": f"Gaussian fit produced non-positive sigma={sigma_s!r}"}

        sigma_ps = sigma_s * 1e12  # in picosecond
        sigma_error_ps = sigma_error_s * 1e12
        drawing = (histo, fit_func_1, sigma_ps, sigma_error_ps, x_title or f"{model} [s]")
        if keep is not None:
            keep.append(drawing)
        if pad is not None:
            self.draw_time_resolution_fit(drawing, pad)
        elif save_formats:
            # the legend and the text live as long as this list, past the save
            held: list[Any] = []
            canvas = _canvas()
            try:
                self.draw_time_resolution_fit(drawing, canvas, held=held)
                stem = _figure_stem(tag, model, filename)
                save_canvas(canvas, self.output_path, stem, save_formats)
            finally:
                canvas.Close()

        return {
            "events": len(data),
            "mean": mean_s,
            "mean_error": mean_error_s,
            "sigma": sigma_s,
            "sigma_error": sigma_error_s,
        }

    def amplitude_fit(
        self,
        input_data,
        model,
        tag,
        *,
        scale: float = 1.0,
        unit: str = "a.u.",
        x_title: str | None = None,
        filename: str | None = None,
        save_formats: tuple[str, ...] = ("pdf", "C"),
        min_events: int = MINIMUM_EVENTS,
    ):
        if not (math.isfinite(scale) and scale > 0):
            raise ValueError(f"scale must be finite and positive, got {scale!r}")
        data = _finite_values(input_data)
        if len(data) < min_events:
            return {"events": len(data), "error": f"{len(data)} values, fewer than {min_events}"}

        scaled = [value * scale for value in data]
        x2_min = min(scaled)
        x2_max = max(scaled)
        if not (x2_min < x2_max):
            return {"events": len(data), "error": "all values are equal (zero spread)"}

        n2_bin = 100
        root = _root()
        histo = root.TH1F("", "", n2_bin, bin_edges(x2_min, x2_max, n2_bin))
        histo.SetDirectory(0)
        for value in scaled:
            histo.Fill(value)
        fit_func_1, mpv_scaled, location_error_scaled, xi_scaled, xi_error_scaled, status = _fit_data_landau(
            histo, x2_min, x2_max
        )
        if status != 0:
            return {"events": len(data), "error": f"Landau fit failed with status {status}"}
        location_scaled = float(fit_func_1.GetParameter(1))
        mpv = float(mpv_scaled) / scale
        location = location_scaled / scale
        location_error = float(location_error_scaled) / scale
        xi = float(xi_scaled) / scale
        xi_error = float(xi_error_scaled) / scale
        if not all(math.isfinite(val) for val in (mpv, location, location_error, xi, xi_error)):
            return {"events": len(data), "error": "Landau fit produced non-finite parameters"}
        if xi <= 0:
            return {"events": len(data), "error": f"Landau fit produced non-positive width xi={xi!r}"}
        if not (x2_min <= float(mpv_scaled) <= x2_max):
            return {
                "events": len(data),
                "error": f"Landau fit MPV {mpv} outside data range [{x2_min / scale}, {x2_max / scale}]",
            }

        if save_formats:
            canvas = _canvas()
            try:
                _style_histogram(histo, x_title or f"{model} [{unit}]")
                _style_fit(fit_func_1)
                _count_axis(canvas, histo, fit_func_1)

                leg = root.TLegend(0.70, 0.74, 0.88, 0.86)
                leg.AddEntry(fit_func_1, "Fit", "L")
                leg.AddEntry(histo, "Sim", "F")

                histo.Draw()
                fit_func_1.Draw("same")
                leg.Draw("same")

                tex = _note()
                tex.DrawLatexNDC(0.54, 0.62, f"MPV = {float(mpv_scaled):.3g} {unit}")
                tex.DrawLatexNDC(0.54, 0.54, f"#xi = {float(xi_scaled):.3g} #pm {float(xi_error_scaled):.2g} {unit}")

                stem = _figure_stem(tag, model, filename)
                save_canvas(canvas, self.output_path, stem, save_formats)
            finally:
                canvas.Close()

        return {
            "events": len(data),
            "mpv": mpv,
            "location": location,
            "location_error": location_error,
            "xi": xi,
            "xi_error": xi_error,
        }

    def gravity_center_fill(
        self,
        input_data,
        model,
        tag,
        *,
        filename=None,
        save_formats=("pdf", "C"),
        x_title=None,
        electrodes_count=None,
    ):
        """The cluster centres [electrode] in a histogram of ten bins per
        read-out strip.

        input_data        : centre of each event [electrode], None or NaN
                            where the event has none
        model, tag        : the quantity, and the run the figure is named by
        filename          : the figure name without extension; `<tag>_<model>`
                            when not given
        save_formats      : the formats written into `output_path`, see `save_canvas`
        x_title           : the x axis title; `model` when not given
        electrodes_count  : read-out electrodes the bins are counted from;
                            the device's when not given

        Returns {"events", "mean", "std"} of the finite centres [electrode],
        and {"events": 0} for a sample without one, whose figure is not
        drawn.
        """
        data = _finite_values(input_data, strict=True)
        if not data:
            print("No valid data for " + model)
            return {"events": 0}
        strips = int(self.read_ele_num if electrodes_count is None else electrodes_count)
        if strips < 1:
            raise ValueError(f"electrodes_count {strips}: the read-out electrodes of the device, at least one")
        n2_bin = min(max(10 * strips, 20), 1000)
        root = _root()
        previous_batch = root.gROOT.IsBatch()
        root.gROOT.SetBatch(True)
        try:
            histo = root.TH1F("", "", n2_bin, bin_edges(min(data), max(data), n2_bin))
            histo.SetDirectory(0)
            for value in data:
                histo.Fill(value)

            canvas = _canvas()
            try:
                _style_histogram(histo, model if x_title is None else x_title)
                _count_axis(canvas, histo)

                leg = root.TLegend(0.70, 0.80, 0.88, 0.86)
                leg.AddEntry(histo, "Sim", "F")

                histo.Draw()
                leg.Draw("same")
                save_canvas(canvas, self.output_path, _figure_stem(tag, model, filename), save_formats)
            finally:
                canvas.Close()
        finally:
            root.gROOT.SetBatch(previous_batch)
        return {"events": len(data), "mean": float(np.mean(data)), "std": float(np.std(data))}

    def cluster_size_fill(
        self,
        input_data,
        model,
        tag,
        *,
        filename: str | None = None,
        save_formats: tuple[str, ...] = ("pdf", "C"),
        x_title: str | None = None,
    ):
        data = _finite_values(input_data)
        if not data:
            return {"events": 0}

        sizes = [int(round(value)) for value in data]
        upper = max(11, max(sizes) + 2)
        root = _root()
        histo = root.TH1I("", "", upper, 0, upper)
        histo.SetDirectory(0)
        for value in sizes:
            histo.Fill(value)

        if save_formats:
            canvas = _canvas()
            try:
                _style_histogram(histo, x_title or model)
                _count_axis(canvas, histo)

                leg = root.TLegend(0.70, 0.80, 0.88, 0.86)
                leg.AddEntry(histo, "Sim", "F")

                histo.Draw()
                leg.Draw("same")

                stem = _figure_stem(tag, model, filename)
                save_canvas(canvas, self.output_path, stem, save_formats)
            finally:
                canvas.Close()

        values = np.asarray(sizes, dtype="float64")
        summary: dict[str, int | float] = {"events": len(sizes), "mean": float(np.mean(values))}
        if len(sizes) >= 2:
            summary["std"] = float(np.std(values, ddof=1))
        return summary

    def gravity_center_error_fit(
        self,
        input_data,
        model,
        tag,
        *,
        filename=None,
        save_formats=("pdf", "C"),
        x_title=None,
        pitch_um=None,
        min_events=MINIMUM_EVENTS,
    ):
        """The centroid residual [pitch] in a histogram and the Gaussian fit
        of it around the median sample, in [mid - 1, mid + 1].

        input_data   : residual of each event [pitch], None or NaN where it
                       has none
        model, tag   : the quantity, and the run the figure is named by
        filename     : the figure name without extension; `<tag>_<model>`
                       when not given
        save_formats : the formats written into `output_path`, see `save_canvas`
        x_title      : the x axis title; `model` when not given
        pitch_um     : the read-out pitch [um]; its value puts the width in
                       um beside the width in pitches
        min_events   : the finite residuals a fit needs

        Returns {"events", "mean", "mean_error", "sigma", "sigma_error"} of
        the fit [pitch], and "sigma_um", "sigma_error_um" and "pitch_um"
        when the pitch is given; {"events", "error"} instead of a figure for
        fewer residuals than `min_events`, for fewer of them in the fit window
        [mid - 1, mid + 1], for a window whose values all fall in one bin, or
        for a fit that fails, has no positive width, or leaves an error that
        is not finite.
        """
        data = _finite_values(input_data, strict=True)
        if len(data) < min_events:
            print("No valid data for " + model)
            return {"events": len(data), "error": f"{len(data)} residuals, fewer than {min_events}"}
        mid = sorted(data)[int(len(data) / 2)]
        x2_min = mid - 1
        x2_max = mid + 1
        # the sample the fit sees is the one in the window, not every finite
        # residual: the count that is checked is the count that is fitted
        window = [value for value in data if x2_min <= value <= x2_max]
        if len(window) < min_events:
            print("No valid data for " + model)
            return {
                "events": len(data),
                "error": f"{len(window)} residuals in [{x2_min:g}, {x2_max:g}], fewer than {min_events}",
            }
        if len(set(window)) < 2:
            print("No valid data for " + model)
            return {
                "events": len(data),
                "error": f"the residuals in [{x2_min:g}, {x2_max:g}] take one value",
            }
        n2_bin = 100
        edges = bin_edges(x2_min, x2_max, n2_bin)
        if np.count_nonzero(np.histogram(window, bins=edges)[0]) < 2:
            print("No valid data for " + model)
            return {
                "events": len(data),
                "error": f"the residuals in [{x2_min:g}, {x2_max:g}] fall in one bin",
            }
        root = _root()
        previous_batch = root.gROOT.IsBatch()
        root.gROOT.SetBatch(True)
        try:
            histo = root.TH1F("", "", n2_bin, edges)
            histo.SetDirectory(0)
            for value in data:
                histo.Fill(value)
            status: list[int] = []
            fit_func_1, mean, mean_error, sigma, sigma_error = fit_data_normal(
                histo, x2_min, x2_max, status=status
            )
            if (
                status != [0]
                or not (np.isfinite(mean) and np.isfinite(sigma) and sigma > 0)
                or not (np.isfinite(mean_error) and np.isfinite(sigma_error))
            ):
                print("No converging fit for " + model)
                return {"events": len(data), "error": "the Gaussian fit of the residual did not converge"}
            pitch = None if pitch_um is None else float(pitch_um)
            if pitch is not None and not (np.isfinite(pitch) and pitch > 0):
                raise ValueError(f"pitch_um {pitch_um!r}: a positive length in um")

            canvas = _canvas()
            try:
                _style_histogram(histo, model if x_title is None else x_title)
                _style_fit(fit_func_1)
                _count_axis(canvas, histo, fit_func_1)

                leg = root.TLegend(0.70, 0.74, 0.88, 0.86)
                leg.AddEntry(fit_func_1, "Fit", "L")
                leg.AddEntry(histo, "Sim", "F")
                histo.Draw()
                fit_func_1.Draw("same")
                leg.Draw("same")
                tex = _note()
                tex.DrawLatexNDC(0.60, 0.66, f"#sigma = {sigma:.3f} #pm {sigma_error:.3f} pitch")
                result = {
                    "events": len(data),
                    "mean": float(mean),
                    "mean_error": float(mean_error),
                    "sigma": float(sigma),
                    "sigma_error": float(sigma_error),
                }
                if pitch is not None:
                    result.update(
                        {
                            "sigma_um": float(sigma * pitch),
                            "sigma_error_um": float(sigma_error * pitch),
                            "pitch_um": pitch,
                        }
                    )
                    tex.DrawLatexNDC(0.60, 0.59, f"#sigma = {sigma * pitch:.3f} #pm {sigma_error * pitch:.3f} #mum")
                save_canvas(canvas, self.output_path, _figure_stem(tag, model, filename), save_formats)
            finally:
                canvas.Close()
        finally:
            root.gROOT.SetBatch(previous_batch)
        return result

    def ita_calibration(
        self,
        data,
        original_x,
        pitch_x,
        model,
        tag,
        *,
        origin_x=0.0,
        filename=None,
        save_formats=("pdf", "C"),
    ):
        """The intra-cell map of the reconstructed offset [pitch] against the
        true one [pitch] in 20 x 20 cells of [-0.5, 0.5).

        data         : reconstructed offset of each event [electrode]; the
                       cell offset of it is taken
        original_x   : true incidence x of the same events [um]
        pitch_x      : pitch of the read-out strips [um]
        model, tag   : the quantity, and the run the figure is named by
        origin_x     : x of read-out strip 0 [um]: the true coordinate of an
                       event is (original_x - origin_x) / pitch_x. 0.0 for a
                       truth already measured from the first strip
        filename     : the figure name without extension; `<tag>_<model>`
                       when not given
        save_formats : the formats written into `output_path`, see `save_canvas`

        An event with a reconstructed or a true value that is `None` or not
        finite is left out. Returns {"events"} of the events drawn.
        """
        pitch = float(pitch_x)
        if not (np.isfinite(pitch) and pitch > 0):
            raise ValueError(f"pitch_x {pitch_x!r}: a positive length in um")
        origin = float(origin_x)
        if len(data) != len(original_x):
            raise ValueError(
                f"{len(data)} reconstructed and {len(original_x)} true positions: one of each per event"
            )
        pairs = []
        for reconstructed, truth in zip(data, original_x):
            if reconstructed is None or truth is None:
                continue
            if not (math.isfinite(float(reconstructed)) and math.isfinite(float(truth))):
                continue
            pairs.append((float(reconstructed), float(truth)))
        if not pairs:
            return {"events": 0}

        n_bin = 20
        edges = np.linspace(-0.5, 0.5, n_bin + 1)
        root = _root()
        previous_batch = root.gROOT.IsBatch()
        root.gROOT.SetBatch(True)
        try:
            histo = root.TH2F("", "", n_bin, edges, n_bin, edges)
            histo.SetDirectory(0)
            for reconstructed, truth in pairs:
                histo.Fill(cell_offset((truth - origin) / pitch), cell_offset(reconstructed))

            canvas = _canvas()
            try:
                canvas.SetRightMargin(0.15)
                _style_histogram(
                    histo,
                    "True intra-cell offset [pitch]",
                    "Reconstructed intra-cell offset [pitch]",
                )
                histo.Draw("COLZ")
                save_canvas(canvas, self.output_path, _figure_stem(tag, model, filename), save_formats)
            finally:
                canvas.Close()
        finally:
            root.gROOT.SetBatch(previous_batch)
        return {"events": len(pairs)}

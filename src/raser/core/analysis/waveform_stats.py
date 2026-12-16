'''
Description:  wavefrom_stats.py
@Date       : 2025
@Author     : Chenxi Fu
@version    : 1.0
'''


import math
from pathlib import Path
from typing import Any

import numpy as np

from raser.core.analysis.resolution import MINIMUM_EVENTS
from raser.core.device.geometry import physical_electrodes
from raser.supports import figures
from raser.supports.root import ROOT

# where the Landau density of ROOT peaks for location 0 and width 1 (TMath::Landau)
LANDAU_PEAK = -0.22278298
# the free parameters of the 'landau' of ROOT: height, location and width
LANDAU_PARAMETERS = 3
# the formats `supports.figures` saves a ROOT canvas in
SAVE_FORMATS = ("png", "pdf", "root")
# the height of a count axis over that of its tallest bin or curve, as the
# axis is drawn, linear or log: the band this leaves at the top of the frame
# holds the legend and the notes, which then cover no bin
HEADROOM = 1.35
# where the notes of a figure start in that band, in pad coordinates: the
# left of the frame, and the first line and the one below it
NOTE_X = 0.16
NOTE_Y = (0.82, 0.75)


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
    lie inside the frame, below the band HEADROOM leaves for the legend and
    the notes."""
    counts = [histo.GetBinContent(index) for index in range(1, histo.GetNbinsX() + 1)]
    top = max([max(counts), *(curve.GetMaximum(curve.GetXmin(), curve.GetXmax()) for curve in curves)])
    if figures.log_counts(counts):
        pad.SetLogy(1)
        bottom = 0.5 * min(count for count in counts if count > 0)
        histo.SetMinimum(bottom)
        histo.SetMaximum(bottom * (top / bottom) ** HEADROOM)
        return
    axis = histo.GetYaxis()
    axis.SetLimits(0.0, HEADROOM * top)
    figures.integers(axis)
    histo.SetMinimum(axis.GetXmin())
    histo.SetMaximum(axis.GetXmax())


def _note():
    """A TLatex in pad coordinates in the label size of `supports.figures`."""
    tex = ROOT.TLatex()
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


def _electrode_bounds(device, electrode) -> tuple[tuple[float, float], tuple[float, float]]:
    """The (x_span, y_span) [um] of `electrode`, taking its cell when present
    and its physical extent on a resistive layer."""
    x_span = electrode.cell_x if electrode.cell_x is not None else electrode.extent_x
    y_span = electrode.cell_y if electrode.cell_y is not None else electrode.extent_y
    if x_span is None or y_span is None:
        raise ValueError(f"{device.det_name}: electrode {electrode.name!r} has no spatial extent")
    return (float(x_span[0]), float(x_span[1])), (float(y_span[0]), float(y_span[1]))


def _axis_pitch(centers: list[float], spans: list[tuple[float, float]]) -> float:
    """Effective readout pitch [um] along one axis from electrode centers and
    spans: the uniform spacing of distinct centers, the electrode span when all
    electrodes share one coordinate on this axis, or NaN if unevenly spaced."""
    if not centers:
        return float("nan")
    ordered = sorted(centers)
    unique = [ordered[0]]
    for value in ordered[1:]:
        if value - unique[-1] > 1e-9:
            unique.append(value)
    if len(unique) == 1:
        return float(spans[0][1] - spans[0][0])
    steps = np.diff(unique)
    if np.allclose(steps, steps[0], rtol=1e-12, atol=1e-9):
        return float(steps[0])
    return float("nan")


def electrode_coordinates(device, electrodes=None) -> np.ndarray:
    """Physical (x, y) centers [um] of the read-out electrodes of `device`,
    returned as a float64 array of shape (N, 2) in device coordinates.

    Delegates to `raser.core.device.geometry.physical_electrodes`, covering
    pad, strip, pixel, and resistive-layer strip/pad devices uniformly. When
    `electrodes` is given, rows are matched and ordered by electrode name; a
    count mismatch, duplicate name, or unknown name raises ValueError.
    """
    physical = physical_electrodes(device)
    if electrodes is not None:
        requested = list(electrodes)
        if len(requested) != len(physical):
            raise ValueError(
                f"{device.det_name}: {len(requested)} read-out electrodes {requested} "
                f"and {len(physical)} physical electrodes"
            )
        if len(set(requested)) != len(requested):
            raise ValueError(f"{device.det_name}: the read-out electrodes {requested} repeat one")
        by_name = {item.name: item for item in physical}
        ordered = []
        for name in requested:
            if name not in by_name:
                raise ValueError(
                    f"{device.det_name}: the read-out electrode {name!r} is not one of "
                    f"{[item.name for item in physical]}"
                )
            ordered.append(by_name[name])
    else:
        ordered = list(physical)
    if not ordered:
        return np.empty((0, 2), dtype="float64")
    coords = []
    for item in ordered:
        x_span, y_span = _electrode_bounds(device, item)
        coords.append((0.5 * (x_span[0] + x_span[1]), 0.5 * (y_span[0] + y_span[1])))
    return np.asarray(coords, dtype="float64")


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
    fit_func_1 = ROOT.TF1("fit_func_1", "gaus", x_min, x_max)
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


def _fit_quality(fit_result) -> dict:
    """What the minimizer says of `fit_result`: `status` (0 when it converged),
    `valid`, `covariance_status` (0 not calculated, 1 approximated, 2 forced
    positive definite, 3 accurate), `chi2`, `ndf`, and `covariance`, of a
    Landau fit the elements of the covariance matrix of its location and its
    width (`location_location`, `xi_xi`, `location_xi`), or None when the
    minimizer calculated no covariance matrix."""
    ptr = fit_result.Get()
    if not ptr:
        return {"status": 1, "valid": False, "covariance_status": 0, "chi2": None, "ndf": 0, "covariance": None}
    covariance_status = int(ptr.CovMatrixStatus())
    return {
        "status": int(ptr.Status()),
        "valid": bool(ptr.IsValid()),
        "covariance_status": covariance_status,
        "chi2": float(ptr.Chi2()),
        "ndf": int(ptr.Ndf()),
        "covariance": {
            "location_location": float(ptr.CovMatrix(1, 1)),
            "xi_xi": float(ptr.CovMatrix(2, 2)),
            "location_xi": float(ptr.CovMatrix(1, 2)),
        }
        if covariance_status
        else None,
    }


def _fit_data_landau(histo, x_min, x_max, *, quality=None):
    """Fit data distribution with Landau and return parameters plus fit status.

    `quality`, a dict given by the caller, takes what `_fit_quality` gives of
    the fit.
    """
    fit_func_1 = ROOT.TF1("fit_func_1", "landau", x_min, x_max)
    fit_result = histo.Fit(fit_func_1, "ROQ+SN", "", x_min, x_max)
    status = _fit_status(fit_result)
    if quality is not None:
        quality.update(_fit_quality(fit_result))

    sigma = fit_func_1.GetParameter(2)
    sigma_error = fit_func_1.GetParError(2)
    # parameter 1 of 'landau' is a location: the density peaks LANDAU_PEAK widths from it
    mean = fit_func_1.GetParameter(1) + LANDAU_PEAK * sigma
    mean_error = fit_func_1.GetParError(1)  # of the location
    fit_func_1.SetLineWidth(2)
    return fit_func_1, mean, mean_error, sigma, sigma_error, status


def fit_data_landau(histo, x_min, x_max):
    """Fit data distribution with Landau.

    Returns ``(func, mpv, location_error, sigma, sigma_error)`` where
    ``location_error`` is ``func.GetParError(1)`` of the Landau location
    parameter rather than the propagated peak error; ``amplitude_fit``
    propagates ``mpv_error`` from the fit covariance matrix instead.
    """
    return _fit_data_landau(histo, x_min, x_max)[:5]


class WaveformStatistics:
    def __init__(
        self,
        my_d,
        threshold,
        amplitude_threshold,
    ):
        read_ele_num: int
        if getattr(my_d, "resistive_layer", None) is not None:
            physical = physical_electrodes(my_d)
            bounds = [_electrode_bounds(my_d, item) for item in physical]
            read_ele_num = len(physical)
            self.pitch_x = _axis_pitch([0.5 * (x[0] + x[1]) for x, _ in bounds], [x for x, _ in bounds])
            self.pitch_y = _axis_pitch([0.5 * (y[0] + y[1]) for _, y in bounds], [y for _, y in bounds])
        else:
            electrodes = getattr(my_d, "electrodes", None)
            if electrodes == "pad":
                read_ele_num = 1
                self.pitch_x = float(my_d.l_x)
                self.pitch_y = float(my_d.l_y)
            elif electrodes == "strip":
                read_ele_num = int(my_d.read_ele_num)
                self.pitch_x = float(my_d.p_x)
                self.pitch_y = float(my_d.l_y)
            elif electrodes == "pixel":
                pixel_count = getattr(my_d, "read_ele_num", None)
                read_ele_num = (
                    int(pixel_count)
                    if pixel_count is not None
                    else int(my_d.x_ele_num * my_d.y_ele_num)
                )
                self.pitch_x = float(my_d.p_x)
                self.pitch_y = float(my_d.p_y)
            elif electrodes is not None:
                raise ValueError(f"Unsupported detector electrodes for waveform statistics: {electrodes!r}")
            else:
                det_model = my_d.det_model.lower()
                if det_model == "planar" or det_model == "lgad":
                    read_ele_num = 1
                    self.pitch_x = float(my_d.l_x)
                    self.pitch_y = float(my_d.l_y)
                elif "strip" in det_model:
                    read_ele_num = int(my_d.read_ele_num)
                    self.pitch_x = float(my_d.p_x)
                    self.pitch_y = float(my_d.l_y)
                elif "pixel" in det_model:
                    pixel_count = getattr(my_d, "read_ele_num", None)
                    read_ele_num = (
                        int(pixel_count)
                        if pixel_count is not None
                        else int(my_d.x_ele_num * my_d.y_ele_num)
                    )
                    self.pitch_x = float(my_d.p_x)
                    self.pitch_y = float(my_d.p_y)
                else:
                    raise ValueError(f"Unsupported detector model for waveform statistics: {my_d.det_model}")

        self.detector = my_d
        self.read_ele_num = int(read_ele_num)
        self.threshold = threshold
        self.amplitude_threshold = amplitude_threshold
        self.output_path: str | Path = ""
        self.data: dict = {}
        self._kept: list[object] = []

    def electrode_coordinates(self, electrodes=None) -> np.ndarray:
        """Physical (x, y) centers [um] of this detector's read-out electrodes,
        shape (N, 2) in device coordinates."""
        return electrode_coordinates(self.detector, electrodes)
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
        pad.cd()
        _frame(pad)
        _style_histogram(histo, x_title)
        _style_fit(fit_func_1)
        _count_axis(pad, histo, fit_func_1)
        leg = ROOT.TLegend(0.70, 0.74, 0.88, 0.86)
        leg.AddEntry(fit_func_1, "Fit", "L")
        leg.AddEntry(histo, "Sim", "F")
        histo.Draw()
        fit_func_1.Draw("same")
        leg.Draw("same")
        tex = _note()
        tex.DrawLatexNDC(NOTE_X, NOTE_Y[0], f"#sigma = {sigma_ps:.2f} #pm {sigma_error_ps:.2f} ps")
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

        histo = ROOT.TH1F("", "", n2_bin, bin_edges(x2_min, x2_max, n2_bin))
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
    ):
        """Landau fit of the finite values of `input_data`, in 100 bins from
        their least to their greatest.

        attempted   the histogram can constrain the fit: the values are not
                    all equal and fill more bins than the fit has parameters
                    (a chi-square fit reads the filled bins only)
        converged   the minimizer ended with status 0 and a valid result, and
                    gave finite parameters with a positive width

        Returns `events`, `attempted`, `converged`; of a converged fit `mpv`,
        `mpv_error`, `location`, `location_error`, `xi`, `xi_error` in the
        unit of the values, as the minimizer gave them, whatever their size;
        otherwise `error`, why there is no fit. `location_error` and
        `xi_error` are the parameter errors of the fitted function;
        `mpv_error` is propagated from the covariance matrix of the fit
        alone, C(x0,x0) + p^2 C(xi,xi) + 2 p C(x0,xi) with p = LANDAU_PEAK;
        without a covariance matrix it is None and `mpv_error_missing` says
        so.
        `diagnostics`, there once the values have a spread, holds
        `bins_filled`, `bin_width`, `data_min`, `data_max`, and of an
        attempted fit `status`, `valid`, `covariance_status`, `chi2`, `ndf`
        and `covariance` (`location_location`, `xi_xi`, `location_xi`): they are for the reader to
        judge the fit by, and nothing is left out because of them.

        The figure shows the distribution whenever the values have a spread,
        and the fitted curve, MPV and xi of a converged fit.
        """
        if not (math.isfinite(scale) and scale > 0):
            raise ValueError(f"scale must be finite and positive, got {scale!r}")
        data = _finite_values(input_data)
        verdict: dict[str, Any] = {"events": len(data), "attempted": False, "converged": False}
        if not data:
            return {**verdict, "error": "no finite value"}

        scaled = [value * scale for value in data]
        x2_min = min(scaled)
        x2_max = max(scaled)
        if not (x2_min < x2_max):
            return {**verdict, "error": "all values are equal (zero spread)"}

        n2_bin = 100
        histo = ROOT.TH1F("", "", n2_bin, bin_edges(x2_min, x2_max, n2_bin))
        histo.SetDirectory(0)
        for value in scaled:
            histo.Fill(value)
        bins_filled = sum(1 for index in range(1, n2_bin + 1) if histo.GetBinContent(index) > 0)
        diagnostics: dict[str, Any] = {
            "bins_filled": bins_filled,
            "bin_width": (x2_max - x2_min) / n2_bin / scale,
            "data_min": x2_min / scale,
            "data_max": x2_max / scale,
        }
        verdict["diagnostics"] = diagnostics

        fit_func_1: Any = None
        fitted: dict[str, Any] = {}
        mpv_error_scaled = None
        if bins_filled <= LANDAU_PARAMETERS:
            error = (
                f"{len(data)} values fill {bins_filled} of {n2_bin} bins, "
                f"a Landau fit of {LANDAU_PARAMETERS} parameters needs more than {LANDAU_PARAMETERS}"
            )
        else:
            verdict["attempted"] = True
            quality: dict[str, Any] = {}
            fit_func_1, mpv_scaled, location_error_scaled, xi_scaled, xi_error_scaled, status = _fit_data_landau(
                histo, x2_min, x2_max, quality=quality
            )
            covariance_scaled = quality["covariance"]
            diagnostics.update(quality)
            if covariance_scaled is not None:
                diagnostics["covariance"] = {key: value / scale**2 for key, value in covariance_scaled.items()}
                # MPV = location + LANDAU_PEAK * xi, every term from the one matrix
                variance = (
                    covariance_scaled["location_location"]
                    + LANDAU_PEAK**2 * covariance_scaled["xi_xi"]
                    + 2 * LANDAU_PEAK * covariance_scaled["location_xi"]
                )
                if variance >= 0:
                    mpv_error_scaled = math.sqrt(variance)
            fitted = {
                "mpv": float(mpv_scaled) / scale,
                "mpv_error": None if mpv_error_scaled is None else mpv_error_scaled / scale,
                "location": float(fit_func_1.GetParameter(1)) / scale,
                "location_error": float(location_error_scaled) / scale,
                "xi": float(xi_scaled) / scale,
                "xi_error": float(xi_error_scaled) / scale,
            }
            if mpv_error_scaled is None:
                fitted["mpv_error_missing"] = (
                    "the minimizer calculated no covariance matrix"
                    if covariance_scaled is None
                    else "the covariance matrix gives a negative variance of the MPV"
                )
            numbers = [value for key, value in fitted.items() if key not in ("mpv_error", "mpv_error_missing")]
            if status != 0:
                error = f"Landau fit failed with status {status}"
            elif not quality["valid"]:
                error = "Landau fit gave no valid minimum"
            elif not all(math.isfinite(val) for val in numbers):
                error = "Landau fit produced non-finite parameters"
            elif fitted["xi"] <= 0:
                error = f"Landau fit produced non-positive width xi={fitted['xi']!r}"
            else:
                verdict["converged"] = True
                error = ""

        if save_formats:
            canvas = _canvas()
            try:
                _style_histogram(histo, x_title or f"{model} [{unit}]")
                curves = (fit_func_1,) if verdict["converged"] else ()
                for curve in curves:
                    _style_fit(curve)
                _count_axis(canvas, histo, *curves)
                histo.Draw()
                tex = _note()
                if verdict["converged"]:
                    leg = ROOT.TLegend(0.70, 0.74, 0.88, 0.86)
                    leg.AddEntry(fit_func_1, "Fit", "L")
                    leg.AddEntry(histo, "Sim", "F")
                    fit_func_1.Draw("same")
                    leg.Draw("same")
                    mpv_text = f"MPV = {float(mpv_scaled):.3g}"
                    if mpv_error_scaled is not None:
                        mpv_text += f" #pm {mpv_error_scaled:.2g}"
                    tex.DrawLatexNDC(NOTE_X, NOTE_Y[0], f"{mpv_text} {unit}")
                    tex.DrawLatexNDC(
                        NOTE_X, NOTE_Y[1], f"#xi = {float(xi_scaled):.3g} #pm {float(xi_error_scaled):.2g} {unit}"
                    )
                else:
                    tex.DrawLatexNDC(NOTE_X, NOTE_Y[0], "no Landau fit")

                stem = _figure_stem(tag, model, filename)
                save_canvas(canvas, self.output_path, stem, save_formats)
            finally:
                canvas.Close()

        if verdict["converged"]:
            return {**verdict, **fitted}
        return {**verdict, "error": error}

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
        previous_batch = ROOT.gROOT.IsBatch()
        ROOT.gROOT.SetBatch(True)
        try:
            histo = ROOT.TH1F("", "", n2_bin, bin_edges(min(data), max(data), n2_bin))
            histo.SetDirectory(0)
            for value in data:
                histo.Fill(value)

            canvas = _canvas()
            try:
                _style_histogram(histo, model if x_title is None else x_title)
                _count_axis(canvas, histo)

                leg = ROOT.TLegend(0.70, 0.80, 0.88, 0.86)
                leg.AddEntry(histo, "Sim", "F")

                histo.Draw()
                leg.Draw("same")
                save_canvas(canvas, self.output_path, _figure_stem(tag, model, filename), save_formats)
            finally:
                canvas.Close()
        finally:
            ROOT.gROOT.SetBatch(previous_batch)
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
        histo = ROOT.TH1I("", "", upper, 0, upper)
        histo.SetDirectory(0)
        for value in sizes:
            histo.Fill(value)

        if save_formats:
            canvas = _canvas()
            try:
                _style_histogram(histo, x_title or model)
                _count_axis(canvas, histo)

                leg = ROOT.TLegend(0.70, 0.80, 0.88, 0.86)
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
        previous_batch = ROOT.gROOT.IsBatch()
        ROOT.gROOT.SetBatch(True)
        try:
            histo = ROOT.TH1F("", "", n2_bin, edges)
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

                leg = ROOT.TLegend(0.70, 0.74, 0.88, 0.86)
                leg.AddEntry(fit_func_1, "Fit", "L")
                leg.AddEntry(histo, "Sim", "F")
                histo.Draw()
                fit_func_1.Draw("same")
                leg.Draw("same")
                tex = _note()
                tex.DrawLatexNDC(NOTE_X, NOTE_Y[0], f"#sigma = {sigma:.3f} #pm {sigma_error:.3f} pitch")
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
                    tex.DrawLatexNDC(
                        NOTE_X, NOTE_Y[1], f"#sigma = {sigma * pitch:.3f} #pm {sigma_error * pitch:.3f} #mum"
                    )
                save_canvas(canvas, self.output_path, _figure_stem(tag, model, filename), save_formats)
            finally:
                canvas.Close()
        finally:
            ROOT.gROOT.SetBatch(previous_batch)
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
        previous_batch = ROOT.gROOT.IsBatch()
        ROOT.gROOT.SetBatch(True)
        try:
            histo = ROOT.TH2F("", "", n_bin, edges, n_bin, edges)
            histo.SetDirectory(0)
            for reconstructed, truth in pairs:
                histo.Fill(cell_offset((truth - origin) / pitch), cell_offset(reconstructed))

            canvas = _canvas()
            try:
                canvas.SetRightMargin(0.18)
                _style_histogram(
                    histo,
                    "True intra-cell offset [pitch]",
                    "Reconstructed intra-cell offset [pitch]",
                )
                histo.GetZaxis().SetTitle("Events")
                histo.GetZaxis().SetTitleOffset(1.4)
                histo.Draw("COLZ")
                save_canvas(canvas, self.output_path, _figure_stem(tag, model, filename), save_formats)
            finally:
                canvas.Close()
        finally:
            ROOT.gROOT.SetBatch(previous_batch)
        return {"events": len(pairs)}

"""Width of the core of a distribution, as a resolution."""

import math

import numpy as np
from scipy.optimize import minimize

ROUNDS = 6
MINIMUM_EVENTS = 20


class TooFewValues(ValueError):
    """Fewer values than a width or a mean needs: a result of the sample,
    not a failure of the fit."""


class NoSpread(ValueError):
    """The median-based core window or the sample within a fit window has zero spread."""


FWHM_OVER_SIGMA = 2 * math.sqrt(2 * math.log(2))
MAD_TO_SIGMA = 1.4826
CORE_SIGMAS = 5


def truncated_gaussian(values, low, high):
    """Unbinned maximum likelihood of a Gaussian seen only inside [low, high]:
    the density is the Gaussian over the part of it inside the window, so the
    values inside the window alone give the width of the whole Gaussian.

    values : (events,), all inside the window

    Returns (mean, mean_error, sigma, sigma_error) in the unit of the values.
    """
    if not low < high:
        raise ValueError(f"the window [{low}, {high}] is empty")
    values = np.asarray(values, dtype="float64")
    scale = float(np.std(values))
    # Rounding in the mean can give equal values a nonzero computed std.
    if scale == 0 or (values.size and np.all(values == values.flat[0])):
        raise NoSpread("the values in the window have zero spread")
    # in units of their spread the values, the steps and the widths are near 1
    x = values / scale
    a, b = low / scale, high / scale
    n = len(x)

    def negative_log_likelihood(parameters):
        mean, sigma = parameters[0], math.exp(parameters[1])
        z = (x - mean) / sigma
        inside = 0.5 * (
            math.erf((b - mean) / (sigma * math.sqrt(2)))
            - math.erf((a - mean) / (sigma * math.sqrt(2)))
        )
        return float(0.5 * np.dot(z, z) + n * (parameters[1] + math.log(inside)))

    # the mean stays inside the window, or the fit runs off to a tail. The
    # likelihood per value is minimised: with many values in a wide window the
    # start is already the minimum, and the round-off of the whole sum there
    # leaves L-BFGS-B no step down, which it reports as a failure
    fit = minimize(
        lambda parameters: negative_log_likelihood(parameters) / n,
        [float(x.mean()), 0.0],
        method="L-BFGS-B",
        bounds=[(a, b), (None, None)],
    )
    if not fit.success:
        raise ArithmeticError(f"the fit in [{low}, {high}] did not converge: {fit.message}")
    # the errors are from the curvature of the likelihood at its minimum
    step = 1e-4
    curvature = np.empty((2, 2))
    for i, j in ((0, 0), (0, 1), (1, 1)):
        di, dj = step * np.eye(2)[i], step * np.eye(2)[j]
        curvature[i, j] = curvature[j, i] = (
            negative_log_likelihood(fit.x + di + dj)
            - negative_log_likelihood(fit.x + di - dj)
            - negative_log_likelihood(fit.x - di + dj)
            + negative_log_likelihood(fit.x - di - dj)
        ) / (4 * step**2)
    mean_error, ln_sigma_error = np.sqrt(np.diag(np.linalg.inv(curvature)))
    mean, sigma = fit.x[0], math.exp(fit.x[1])
    return (
        mean * scale,
        mean_error * scale,
        sigma * scale,
        sigma * ln_sigma_error * scale,
    )


def coincidence_width(values):
    """Find the time peak without truth labels. Keep failed rounds for diagnosis only."""
    values = np.asarray(values, dtype="float64")
    if values.ndim != 1:
        raise ValueError(f"values have shape {values.shape}, expected (events,)")
    ordered = np.sort(values[np.isfinite(values)])
    size = len(ordered)
    if size < MINIMUM_EVENTS:
        return {"events": size, "error": f"{size} values, fewer than {MINIMUM_EVENTS}", "iterations": []}
    history: list[dict] = []
    try:
        fit = core_width(ordered, peak_history=history)
    except (TooFewValues, NoSpread, ArithmeticError, np.linalg.LinAlgError) as error:
        fit = {"events": size, "rounds": len(history), "error": str(error)}
    return {**fit, "iterations": history}


def core_width(values, window=None, *, peak_history=None):
    """Width of the core of the values.

    The window starts at the median +- 8 median absolute deviations, or at
    the given one, and is narrowed to mean +- 2 sigma of a Gaussian fitted
    inside it, at most ROUNDS times; it stops when sigma changes by less
    than 0.5 % or the window no longer shrinks. For peak_history, allow
    recentering within the initial window and require width convergence
    within at most len(values) rounds.

    values : (events,)
    window : (low, high) of the first round, in the unit of the values
    peak_history : for coincidence timing, record each step and require a stable width

    Returns a dict in the unit of the values:
      events        number of values
      window        (low, high) of the last fit
      window_events number of values inside it
      rounds        number of fits
      mean, mean_error, sigma, sigma_error   of the last fit
      sigma68       half of the 16 % to 84 % interval of the values inside
                    the window; equal to sigma for a Gaussian
    """
    values = np.asarray(values, dtype="float64")
    if values.ndim != 1:
        raise ValueError(f"values have shape {values.shape}, expected (events,)")
    if len(values) < MINIMUM_EVENTS:
        raise TooFewValues(f"{len(values)} values, fewer than {MINIMUM_EVENTS}")
    if window is None:
        median = np.median(values)
        deviation = np.median(np.abs(values - median))
        # not cut to the smallest and largest value: a window that ends
        # at the values themselves looks flat to the fit of few values
        low, high = median - 8 * deviation, median + 8 * deviation
        if low == high and np.isfinite(low):
            raise NoSpread(f"the window [{low}, {high}] is empty")
    else:
        low, high = window
    if not low < high:
        raise ValueError(f"the window [{low}, {high}] is empty")

    fit = None
    limit = ROUNDS if peak_history is None else len(values)
    seen = set()
    initial = low, high
    for round_ in range(1, limit + 1):
        inside = values[(values >= low) & (values <= high)]
        if peak_history is not None:
            peak_history.append({"rounds": round_, "window": (float(low), float(high)), "window_events": len(inside)})
        if len(inside) < MINIMUM_EVENTS:
            if fit is None or peak_history is not None:
                raise TooFewValues(
                    f"{len(inside)} of {len(values)} values are inside "
                    f"[{low}, {high}], fewer than {MINIMUM_EVENTS}"
                )
            break
        previous = fit
        mean, mean_error, sigma, sigma_error = truncated_gaussian(inside, low, high)
        fit = {
            "events": len(values),
            "window": (float(low), float(high)),
            "window_events": len(inside),
            "rounds": round_,
            "mean": mean,
            "mean_error": mean_error,
            "sigma": sigma,
            "sigma_error": sigma_error,
            "sigma68": float(np.diff(np.quantile(inside, [0.16, 0.84]))[0] / 2),
        }
        if peak_history is not None:
            if not all(math.isfinite(x) for x in (mean, mean_error, sigma, sigma_error)) or sigma <= 0:
                raise ArithmeticError("invalid peak parameters or covariance")
            peak_history[-1] = fit
        if previous is not None and abs(sigma - previous["sigma"]) <= 5e-3 * previous["sigma"]:
            break
        new_low, new_high = mean - 2 * sigma, mean + 2 * sigma
        if peak_history is not None:
            if round_ == limit:
                raise ArithmeticError(f"width not stable after {limit} rounds")
            if not initial[0] <= new_low < new_high <= initial[1]:
                raise ArithmeticError("peak iteration left its initial window")
            seen.add((low, high))
            if (new_low, new_high) in seen:
                raise ArithmeticError("peak window cycle")
            low, high = new_low, new_high
            continue
        if new_low < low or new_high > high:
            break
        if (high - low) - (new_high - new_low) <= 1e-3 * (high - low):
            break
        low, high = new_low, new_high
    assert fit is not None
    return fit


def fwhm_over_mean(values):
    """Standard deviation of the values, and FWHM of a Gaussian of that
    sigma over the absolute mean: 2 sqrt(2 ln 2) sigma / |mean|.

    values : (events,), finite, of a quantity that is not 0 on average

    Returns a dict:
      events      number of values
      mean, sigma  mean and population standard deviation (ddof=0), in the
                  unit of the values
      resolution  FWHM / mean, no unit
    """
    values = np.asarray(values, dtype="float64")
    if values.ndim != 1:
        raise ValueError(f"values have shape {values.shape}, expected (events,)")
    if len(values) < 2:
        raise TooFewValues(f"{len(values)} values, a mean and a width need at least 2")
    if not np.all(np.isfinite(values)):
        raise ValueError(f"values {np.flatnonzero(~np.isfinite(values)).tolist()} are not finite")
    mean, sigma = float(np.mean(values)), float(np.std(values))
    if mean == 0.0 and sigma == 0.0:
        raise NoSpread(f"{len(values)} values, all of them 0")
    if mean == 0.0:
        raise ValueError("the mean of the values is 0, FWHM / mean is not defined")
    return {
        "events": len(values),
        "mean": mean,
        "sigma": sigma,
        "resolution": FWHM_OVER_SIGMA * sigma / abs(mean),
    }


def mad_core_resolution(values):
    """FWHM / mean of the core of the values: those within
    CORE_SIGMAS * sigma_MAD of the median, sigma_MAD = 1.4826 MAD, which
    equals sigma of a Gaussian. Together with `fwhm_over_mean` of all values.

    values : (events,), finite

    Returns the dict of `fwhm_over_mean` of all values, and
      median, mad_sigma    median and sigma_MAD of all values
      core_events          number of values in the core
      core_mean, core_sigma, core_resolution   `fwhm_over_mean` of the core
    """
    result = fwhm_over_mean(values)
    values = np.asarray(values, dtype="float64")
    median = float(np.median(values))
    mad_sigma = MAD_TO_SIGMA * float(np.median(np.abs(values - median)))
    if mad_sigma == 0.0:
        raise NoSpread(f"{len(values)} values, more than half of them equal {median}")
    core = fwhm_over_mean(values[np.abs(values - median) <= CORE_SIGMAS * mad_sigma])
    return {
        **result,
        "median": median,
        "mad_sigma": mad_sigma,
        "core_events": core["events"],
        "core_mean": core["mean"],
        "core_sigma": core["sigma"],
        "core_resolution": core["resolution"],
    }

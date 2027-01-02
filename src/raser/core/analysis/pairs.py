"""Time differences between the positions of a point, signal (S) and noise
(B), and the false hits the noise makes.

An event is S at a position it hit, even if no carrier drifted, B otherwise.
"""

from collections import Counter
from itertools import combinations
from math import prod
from typing import Any

import numpy as np
from scipy.special import log_ndtr
from scipy.special import ndtr
from scipy.special import owens_t

from raser.core.digitizer.quantize import to_volts
from raser.core.trigger.coincidence import And
from raser.core.trigger.coincidence import AtLeast
from raser.core.trigger.coincidence import Or
from raser.core.trigger.coincidence import Slot
from .resolution import NoSpread
from .resolution import TooFewValues
from .resolution import coincidence_width
from .resolution import core_width


_ROUNDING = 1e-9


def crossing_probability(level, sigma, correlation):
    """Of a sampled Gaussian noise of rms `sigma` [V] and correlation
    `correlation` between two neighbouring samples, the probability that one
    sample is below `level` [V] and the next at or above it,
    q = Phi(z) - Phi2(z, z; rho) = 2 T(z, sqrt((1 - rho) / (1 + rho))) with
    z = level / sigma and Owen's T (D. B. Owen, Ann. Math. Statist. 27 (1956)
    1075); q = Q(|z|) at rho = -1, where the next sample is minus the first.
    A noise of sigma 0 is a constant and never crosses. A correlation beyond
    +-1 by no more than the rounding 1e-9 (the baseline of two samples gives
    -1) is taken as +-1; further beyond is an error."""
    level, sigma, correlation = np.broadcast_arrays(*(np.asarray(x, dtype=float) for x in (level, sigma, correlation)))
    if np.any(np.abs(correlation) > 1 + _ROUNDING):
        raise ValueError(f"a correlation of neighbouring samples beyond -1 or 1: {correlation}")
    crossing = np.zeros(level.shape)
    noisy = sigma > 0
    rho = np.clip(correlation[noisy], -1.0, 1.0)
    z = level[noisy] / sigma[noisy]
    opposite = rho == -1
    slope = np.sqrt((1 - rho) / np.where(opposite, 1.0, 1 + rho))
    crossing[noisy] = np.where(opposite, ndtr(-np.abs(z)), 2 * owens_t(z, slope))
    return crossing


def code_level(level, slope, bits, lsb, offset):
    """The level u [V] an analog sample has to cross upwards for the
    voltage its code converts back to (`to_volts`, the midpoint of the code)
    to make the edge `slope` through `level` [V] that `first_crossing` finds,
    of a digitizer of `bits` bits, step `lsb` [V] and centre `offset` [V];
    the sign is turned for a falling edge, so that -X crosses -u upwards.
    The codes are searched on the midpoints `to_volts` gives, as the trigger
    compares them. None when no two codes lie on both sides of the level: it
    never triggers. An ideal digitizer (lsb None) has u = level."""
    if lsb is None:
        return level if slope == "rising" else -level
    middle, top = 1 << (bits - 1), (1 << bits) - 1

    def above(strictly):
        # the first code whose midpoint is above the level, or at it too
        low, high = 0, top + 1
        while low < high:
            code = (low + high) // 2
            midpoint = float(to_volts(code, bits, lsb, offset))
            if midpoint > level or (midpoint == level and not strictly):
                high = code
            else:
                low = code + 1
        return low

    if slope == "rising":
        code = above(strictly=False)
        if not 0 < code <= top:
            return None
        return offset + (code - middle) * lsb
    code = above(strictly=True) - 1
    if not 0 <= code < top:
        return None
    return -(offset + (code + 1 - middle) * lsb)


_NODES, _WEIGHTS = np.polynomial.hermite_e.hermegauss(32)
_WEIGHTS = _WEIGHTS / _WEIGHTS.sum()


def _unselected(sigma, rho, sigma_b, sigma_in, rho_in, sigma_out, rho_out, inside, outside, amplitude):
    """Per electrode, the logarithm of the probability that a window is not
    selected, and that probability taken from 1 without cancellation."""
    first = np.where(sigma_in > 0, ndtr(-amplitude / np.where(sigma_in > 0, sigma_in, 1.0)), float(amplitude <= 0))
    head = np.log1p(-first) - inside * crossing_probability(amplitude, sigma_in, rho_in)
    # white noise: the samples after the baseline are independent of its mean b
    white = (sigma > 0) & (np.abs(rho) <= _ROUNDING)
    tail = -outside * crossing_probability(amplitude, sigma_out, rho_out)
    below = outside * log_ndtr((amplitude + sigma_b[white, None] * _NODES) / sigma[white, None])
    tail[white] = np.log1p(np.sum(_WEIGHTS * np.expm1(below), axis=1))
    return head + tail


def false_hit_probability(noise, count, baseline, amplitude, trigger):
    """The probability that a window of pure noise of `count` samples is
    recorded by the trigger of its position and selected by the
    reconstruction (docs/cn/core/analysis.md, the false hits of B).

    noise     : (sigma, rho, sigma_b), each one value per electrode: the rms
                [V] of the noise, the correlation of neighbouring samples
                and the rms [V] of the mean of the baseline
    baseline  : the samples of the baseline, N_base < count
    amplitude : the amplitude threshold a [V] of the selection
    trigger   : None (no trigger), "all", ("edge", electrode, u), or
                ("coincidence", u) with u what `code_level` gives (None: it
                never triggers); a u below 0, the mean of the noise, is an
                error
    """
    sigma, rho, sigma_b = (np.asarray(x, dtype=float) for x in noise)
    if not 1 < baseline < count:
        raise ValueError(f"a window of {count} samples has no {baseline} samples of baseline before the rest")
    inside, outside = baseline - 1, count - baseline
    variance = sigma**2
    sigma_in = np.sqrt(np.maximum(variance - sigma_b**2, 0.0))
    sigma_out = np.sqrt(variance + sigma_b**2)
    rho_in = np.divide(rho * variance - sigma_b**2, sigma_in**2, out=np.ones_like(sigma), where=sigma_in > 0)
    rho_out = np.divide(rho * variance + sigma_b**2, sigma_out**2, out=np.ones_like(sigma), where=sigma_out > 0)
    unselected = _unselected(sigma, rho, sigma_b, sigma_in, rho_in, sigma_out, rho_out, inside, outside, amplitude)
    if trigger is None:
        return float(-np.expm1(np.sum(unselected)))
    if trigger == "all":
        return 0.0
    if trigger[0] == "coincidence":
        _, level = trigger
        if level is None:
            return 0.0
        if level < 0:
            raise ValueError(
                f"a trigger level {level} V below the mean of the noise, counted upwards: its false hits are not computed"
            )
        if len(sigma) == 1:
            b = sigma_b[0] * _NODES
            both = inside * crossing_probability(
                np.maximum(level - b, amplitude), sigma_in[0], rho_in[0]
            ) + outside * crossing_probability(np.maximum(level, amplitude + b), sigma[0], rho[0])
            return float(np.sum(_WEIGHTS * (-np.expm1(-both))))
        p0, p_t, p_s, p_ts = 1.0, 0.0, 0.0, 0.0
        for index in range(len(sigma)):
            b = sigma_b[index] * _NODES
            s, r, s_in, r_in = sigma[index], rho[index], sigma_in[index], rho_in[index]
            triggered = inside * crossing_probability(level - b, s_in, r_in) + outside * crossing_probability(
                level, s, r
            )
            both = inside * crossing_probability(
                np.maximum(level - b, amplitude), s_in, r_in
            ) + outside * crossing_probability(np.maximum(level, amplitude + b), s, r)
            a_e = float(np.sum(_WEIGHTS * (-np.expm1(-both))))
            b_e = max(0.0, float(np.sum(_WEIGHTS * (-np.exp(-both) * np.expm1(both - triggered)))))
            c_e = max(0.0, float(-np.expm1(unselected[index])) - a_e)
            d_e = max(0.0, 1.0 - a_e - b_e - c_e)
            p_ts = p_ts + p0 * a_e + p_t * (a_e + c_e) + p_s * (a_e + b_e)
            p_t = p_t * (d_e + b_e) + p0 * b_e
            p_s = p_s * (d_e + c_e) + p0 * c_e
            p0 = p0 * d_e
        return float(p_ts)
    _, source, level = trigger
    if level is None:
        return 0.0
    if level < 0:
        raise ValueError(
            f"a trigger level {level} V below the mean of the noise, counted upwards: its false hits are not computed"
        )
    rest = float(-np.expm1(np.sum(np.delete(unselected, source))))
    b = sigma_b[source] * _NODES
    s, r, s_in, r_in = sigma[source], rho[source], sigma_in[source], rho_in[source]
    triggered = inside * crossing_probability(level - b, s_in, r_in) + outside * crossing_probability(level, s, r)
    both = inside * crossing_probability(np.maximum(level - b, amplitude), s_in, r_in) + outside * crossing_probability(
        np.maximum(level, amplitude + b), s, r
    )
    return float(np.sum(_WEIGHTS * (-np.expm1(-both) - np.exp(-both) * np.expm1(both - triggered) * rest)))


def _parts(names):
    names = sorted(names)
    return [
        {name for bit, name in enumerate(names) if mask >> bit & 1}
        for mask in range(1, 1 << len(names))
    ]


def _span_within(require, hit, share):
    """The probability that the first crossings of the positions `hit`,
    each uniform over a window and independent, leave some set that makes
    `require` true within a span of `share` of the window (None: no time
    condition). The span of n uniform times over [0, 1] is at most x with the
    probability n x^(n-1) - (n-1) x^n: any of the n first, at t, and the
    others in [t, t + x], n (x^(n-1) (1 - x) + x^n / n). A window W >= L
    holds every crossing."""
    if share is None or share >= 1.0:
        return 1.0
    smallest = [
        part
        for part in _parts(hit)
        if require.value(part)
        and not any(require.value(less) for less in _parts(part) if less < part)
    ]
    if any(len(part) == 1 for part in smallest):
        return 1.0
    if len(smallest) > 1:
        raise ValueError(
            f"the chance coincidence of the noise of {sorted(hit)} has more than one "
            "smallest set of the trigger logic inside a coincidence window: not derived"
        )
    return _span(len(smallest[0]), share)


def _span(n, share):
    x = min(share, 1.0)
    return n * x ** (n - 1) - (n - 1) * x**n


def _at_least(require):
    """`require` as (k, slots), true when at least k of the distinct `slots`
    are hit: a slot, an AND or an OR of slots, AT_LEAST; None otherwise."""
    if isinstance(require, Slot):
        return 1, (require.name,)
    if isinstance(require, AtLeast):
        return require.k, require.slots
    if isinstance(require, (And, Or)) and all(isinstance(operand, Slot) for operand in require.operands):
        slots = tuple(dict.fromkeys(operand.name for operand in require.operands))
        return (len(slots) if isinstance(require, And) else 1), slots
    return None


def noise_coincidence_rate(require, opened, selected, length_s, window_s):
    """The rate [Hz] at which the noise alone, at no position hit, records a
    window and is selected at every position, in one job.

    require  : the logic expression of the trigger (`value(hits)`, `names()`)
    opened   : position of `require` -> the probability that its noise
               triggers and is selected in a window
    selected : position -> the probability that its noise is selected in a
               window; at least `opened`
    length_s : the length L [s] of a window
    window_s : the coincidence window W [s], None without one
    """
    names = sorted(require.names())
    outside = prod(chance for name, chance in selected.items() if name not in names)
    share = None if window_s is None else window_s / length_s
    counted = _at_least(require)
    if counted is not None:
        # The sets that hold at least k slots: the smallest are those of k
        # slots, the only one when k is every slot, one slot each when k = 1;
        # a window W >= L holds every crossing.
        k, slots = counted
        if share is not None and share < 1.0 and 1 < k < len(slots):
            raise ValueError(
                f"the chance coincidence of the noise of {sorted(slots)[: k + 1]} has more than one "
                "smallest set of the trigger logic inside a coincidence window: not derived"
            )
        # sums[j]: over the sets of j slots, the product of opened in the set
        # and selected - opened outside it
        sums = [1.0]
        for name in slots:
            missed = selected[name] - opened[name]
            sums = [
                (sums[j] * missed if j < len(sums) else 0.0) + (sums[j - 1] * opened[name] if j else 0.0)
                for j in range(len(sums) + 1)
            ]
        span = 1.0 if share is None or k == 1 else _span(k, share)
        return sum(sums[k:]) * span * outside / length_s
    total = 0.0
    for hit in _parts(names):
        if not require.value(hit):
            continue
        total += prod(
            opened[name] if name in hit else selected[name] - opened[name] for name in names
        ) * _span_within(require, hit, share)
    return total * outside / length_s


def event_rate(source, generated, fraction):
    """The rate [Hz] each generated event stands for: the decays per second
    of `source`, times the part `fraction` of what it emits that is
    generated, over the `generated` events; None for a source without an
    activity.

    A source of nuclides decays activity [Bq] times per second in each of
    them, in secular equilibrium; every generated event is one decay of one
    of them. The activity is a key of the source component (decay/Sr90.json
    gives the nominal 37 MBq of a Sr-90 beta source, arXiv:2112.07633,
    arXiv:2406.08144), with no default."""
    if "activity" not in source:
        return None
    return source["activity"] * len(source["nuclides"]) * fraction / generated


def event_rates(per_event, recorded, signal, paired, mixed, noise, noise_and_noise=0.0):
    """The rates [Hz] of the events, one selection after the other: recorded
    (no trigger), selected at one position, selected at every position.

    per_event : what `event_rate` gives [Hz], None without an activity
    recorded  : the events the deposits recorded
    signal    : position -> the events S and selected there
    paired    : the events selected at every position and S at all
    mixed     : the events selected at every position and B at one at least
    noise     : position -> the rate [Hz] its noise alone is selected at
    noise_and_noise : the rate [Hz] of accidental coincidences of noise alone

    Returns recorded_hz; "positions": position -> S_hz, B_hz (`noise`),
    noise_share (B / (S + B), None when both are 0); "coincidence": S_hz,
    B_hz (per_event times `mixed` plus `noise_and_noise`), noise_share, and
    noise_and_noise_hz. Without an activity, "error" in place of all.
    """
    if per_event is None:
        return {"error": "the source has no activity: the events have no rate in Hz"}

    def rates(s_hz, b_hz):
        return {"S_hz": s_hz, "B_hz": b_hz, "noise_share": b_hz / (s_hz + b_hz) if s_hz + b_hz else None}

    return {
        "recorded_hz": per_event * recorded,
        "positions": {position: rates(per_event * count, noise.get(position, 0.0)) for position, count in signal.items()},
        "coincidence": {
            **rates(per_event * paired, per_event * mixed + noise_and_noise),
            "noise_and_noise_hz": noise_and_noise,
        },
    }


def _mean_values(values) -> float:
    """Weighted arithmetic mean over repeated values without repeated-sum ULP drift."""
    tally = Counter(values)
    if len(tally) == 1:
        (only,) = tally
        return float(only)
    total = sum(tally.values())
    return sum(val * count for val, count in tally.items()) / total


def _mean_by_count(table, counts) -> float:
    """Mean of ``table[n]`` over sample-count sequence ``counts`` without repeated-sum ULP drift."""
    tally = Counter(counts)
    if len(tally) == 1:
        (only,) = tally
        return float(table[only])
    return sum(table[n] * count for n, count in tally.items()) / len(counts)


def _reconstructed_job_counts(
    position: str,
    place: int,
    by_job_written: dict[str, dict[int, list[int]]],
    noise: dict[str, dict],
    probabilities: dict[str, dict],
    pre_screened: dict[str, tuple[str, int]],
    deposit_hits: dict[str, set],
) -> list[int]:
    """Full per-event sample counts of ``position`` in job ``place``, restoring
    skipped windows for lazily pre-screened slots so analytical noise rates
    weight each window length identically to an unscreened run."""
    written = list(by_job_written[position].get(place, []))
    if position not in pre_screened or place not in probabilities.get(position, {}):
        return written
    by_pos, skipped_total = pre_screened[position]
    valid_counts = probabilities[position][place][0]
    period_pos = probabilities[position][place][2]
    hit_counts = [
        n
        for (job, _), (only, n) in noise[position].items()
        if job == place and not only
    ]
    own_count: int | None = (
        Counter(hit_counts).most_common(1)[0][0] if hit_counts else None
    )
    if own_count is None and by_pos in noise:
        period_by = (
            probabilities[by_pos][place][2]
            if by_pos in probabilities and place in probabilities[by_pos]
            else period_pos
        )
        hits_of_pos = deposit_hits.get(position, ())
        donor_counts = [
            n if period_by == period_pos else round(n * period_by / period_pos)
            for key, (only, n) in noise[by_pos].items()
            if key[0] == place and only and (not hits_of_pos or key in hits_of_pos)
        ]
        if donor_counts:
            own_count = Counter(donor_counts).most_common(1)[0][0]
    if own_count is None and written:
        own_count = Counter(written).most_common(1)[0][0]
    if by_pos in noise:
        period_by = (
            probabilities[by_pos][place][2]
            if by_pos in probabilities and place in probabilities[by_pos]
            else period_pos
        )
        hits_of_pos = deposit_hits.get(position, ())
        missing_keys = [
            key
            for key in noise[by_pos]
            if key[0] == place and key not in noise[position]
        ]
        for key in missing_keys:
            if not hits_of_pos or key in hits_of_pos:
                if own_count is not None and own_count in valid_counts:
                    written.append(own_count)
            else:
                other_n = noise[by_pos][key][1]
                scaled_n = (
                    other_n
                    if period_by == period_pos
                    else round(other_n * period_by / period_pos)
                )
                if scaled_n in valid_counts:
                    written.append(scaled_n)
                elif own_count is not None and own_count in valid_counts:
                    written.append(own_count)
    elif (
        len(probabilities[position]) == 1
        and skipped_total > 0
        and own_count is not None
        and own_count in valid_counts
    ):
        written.extend([own_count] * skipped_total)
    return written


def _widths(values):
    """What `core_width` gives of the finite values; for too few of them, or
    for values whose median absolute deviation is 0 (more than half of them
    equal, for one: a core of no width), their number and "error" in its place, so
    that the other sets of the pair keep their widths. A fit that fails
    with enough spread values is an error."""
    found = values[np.isfinite(values)]
    try:
        return core_width(found)
    except (TooFewValues, NoSpread) as no_width:
        return {"events": len(found), "error": str(no_width)}


def pair_timing(
    times,
    selected,
    noise,
    probabilities,
    levels,
    per_event,
    recorded,
    trigger=None,
    *,
    pre_screened=None,
    deposit_hits=None,
):
    """The timing of the events selected at every position, each position S or B.

    times    : position -> time name (ToA, CoG, CFD<k>) -> times [s] of its
               selected events
    selected : position -> event key -> row of that event in `times`
    noise    : position -> event key -> (miss, samples of the window)
               for every window the digitizer wrote there
    probabilities : position -> job index -> (window length [samples]
               -> what `false_hit_probability` gives of a pure-noise
               window of that job and length triggered and selected,
               window length -> selected by amplitude alone,
               its sampling period [s])
    levels   : position -> job index -> the trigger level [V] of that job
               there (the amplitude threshold without one or outside require)
    per_event, recorded : what `event_rates` takes of them
    trigger  : (require, window_s) of the trigger, what
               `noise_coincidence_rate` takes, the same for every job

    Returns (result, differences):
        result       <position>: signal, noise_only, the events of the pairs
                     S and B there; "differences": "<a>-<b>" (positions in
                     sorted order) -> "S" (the events S at every position),
                     "B" (at least one miss) and "S+B" (all) -> time name -> what `core_width` gives of
                     t_a - t_b, or `events` and "error" with too few events
                     or a core of no width; "false_hits":
                     <position> (where some job drew noise) -> level_V (job
                     index, as a string -> level, of each job that drew noise
                     there), rate_hz (the probability of a window
                     over its duration: how often its noise alone is recorded
                     and selected, 0 -> 1, of the job and the length of each
                     window, averaged over the windows of the jobs that drew
                     noise there), candidates (the events B there and S and
                     selected at all others), expected (of those, the sum of
                     the probabilities of the job and length of each) and observed (of
                     those, the number selected there); "event_rates": what
                     `event_rates` gives, its noise_and_noise the
                     `noise_coincidence_rate` of each job that wrote windows
                     at every position, at the levels, probabilities and
                     mean window length of that job, averaged over the
                     windows they wrote
        differences  "<a>-<b>" -> (time name -> t_a - t_b, the mask of the
                     events S at every position), to draw
    """
    found = sorted(times)
    paired = sorted(set.intersection(*(set(selected[position]) for position in found)))
    result: dict[str, Any] = {}
    flag = {}
    for position in found:
        flag[position] = np.array(
            [noise[position][key][0] for key in paired], dtype=bool
        )
        result[position] = {
            "signal": int(np.sum(~flag[position])),
            "noise_only": int(np.sum(flag[position])),
        }
    signal = ~np.any([flag[position] for position in found], axis=0)
    differences = {}
    result["differences"] = {}
    for a, b in combinations(found, 2):
        rows_a = [selected[a][key] for key in paired]
        rows_b = [selected[b][key] for key in paired]
        names = ["ToA", "CoG"] + [name for name in times[a] if name.startswith("CFD")]
        values = {
            name: times[a][name][rows_a] - times[b][name][rows_b] for name in names
        }
        differences[f"{a}-{b}"] = (values, signal)
        result["differences"][f"{a}-{b}"] = {
            "S": {name: _widths(values[name][signal]) for name in names},
            "B": {name: _widths(values[name][~signal]) for name in names},
            "S+B": {name: (coincidence_width if found == ["dut", "ref"] else _widths)(values[name])
                    for name in names},
        }

    pre_screened = dict(pre_screened or {})
    deposit_hits = dict(deposit_hits or {})
    by_job_written: dict[str, dict[int, list[int]]] = {
        position: {} for position in probabilities
    }
    for position in probabilities:
        for (job, _), (_, count) in noise[position].items():
            by_job_written[position].setdefault(job, []).append(count)

    false_hits = {}
    for position, jobs in probabilities.items():
        if not jobs:
            continue
        others = [other for other in found if other != position]
        drawn = [
            (place, count)
            for place in sorted(jobs)
            for count in _reconstructed_job_counts(
                position,
                place,
                by_job_written,
                noise,
                probabilities,
                pre_screened,
                deposit_hits,
            )
        ]
        if not drawn:
            continue
        screened_others = [other for other in others if other in pre_screened]
        if screened_others:
            observed = sum(
                1
                for key, (only, _) in noise[position].items()
                if only
                and key in selected[position]
                and all(
                    key in selected[other]
                    and key in noise[other]
                    and not noise[other][key][0]
                    for other in others
                )
            )
            upper_candidates = [
                key
                for key, (only, _) in noise[position].items()
                if only
                and all(
                    (key in deposit_hits.get(other, ()))
                    if other in pre_screened
                    else (key in selected[other] and not noise[other][key][0])
                    for other in others
                )
            ]
            expected_upper = sum(
                jobs[place][0][count]
                for place, count in (
                    (key[0], noise[position][key][1]) for key in upper_candidates
                )
                if place in jobs
            )
            screeners = sorted({pre_screened[other][0] for other in screened_others})
            false_hits[position] = {
                "level_V": {str(place): levels[position][place] for place in sorted(jobs)},
                "rate_hz": _mean_values(
                    jobs[place][0][count] / (count * jobs[place][2])
                    for place, count in drawn
                ),
                "candidates": None,
                "expected": None,
                "candidates_upper_bound": len(upper_candidates),
                "expected_upper_bound": expected_upper,
                "observed": observed,
                "pre_screened_by": screeners[0] if len(screeners) == 1 else screeners,
                "pre_screened_skipped": sum(pre_screened[other][1] for other in screened_others),
            }
            continue
        candidates = [
            key
            for key, (only, _) in noise[position].items()
            if only
            and all(
                key in selected[other] and not noise[other][key][0] for other in others
            )
        ]
        false_hits[position] = {
            "level_V": {str(place): levels[position][place] for place in sorted(jobs)},
            "rate_hz": _mean_values(
                jobs[place][0][count] / (count * jobs[place][2])
                for place, count in drawn
            ),
            "candidates": len(candidates),
            "expected": sum(
                jobs[place][0][count]
                for place, count in ((key[0], noise[position][key][1]) for key in candidates)
                if place in jobs
            ),
            "observed": sum(key in selected[position] for key in candidates),
        }
    result["false_hits"] = false_hits
    job_terms: list[tuple[int, float]] = []
    if trigger is not None and probabilities and all(probabilities.values()):
        require, window_s = trigger
        for place in sorted(set.intersection(*(set(jobs) for jobs in probabilities.values()))):
            counts = {
                position: _reconstructed_job_counts(
                    position,
                    place,
                    by_job_written,
                    noise,
                    probabilities,
                    pre_screened,
                    deposit_hits,
                )
                for position in probabilities
            }
            if not all(counts.values()):
                continue
            values = {position: jobs[place] for position, jobs in probabilities.items()}
            length = _mean_values(
                n * values[position][2] for position in counts for n in counts[position]
            )
            count = sum(len(found_counts) for found_counts in counts.values())
            job_terms.append(
                (
                    count,
                    noise_coincidence_rate(
                        require,
                        {
                            position: _mean_by_count(values[position][0], counts[position])
                            for position in require.names()
                        },
                        {
                            position: _mean_by_count(values[position][1], counts[position])
                            for position in values
                        },
                        length,
                        window_s,
                    ),
                )
            )
    if len(job_terms) == 1:
        noise_and_noise = job_terms[0][1]
    elif job_terms:
        noise_and_noise = sum(w * r for w, r in job_terms) / sum(w for w, _ in job_terms)
    else:
        noise_and_noise = 0.0
    rates = event_rates(
        per_event,
        recorded,
        {
            position: sum(not noise[position][key][0] for key in selected[position])
            for position in found
        },
        int(np.sum(signal)),
        len(paired) - int(np.sum(signal)),
        {position: hits["rate_hz"] for position, hits in false_hits.items()},
        noise_and_noise,
    )
    if "positions" in rates:
        for position, (by_pos, skipped) in pre_screened.items():
            if position in rates["positions"]:
                rates["positions"][position] = {
                    "S_hz": None,
                    "B_hz": rates["positions"][position]["B_hz"],
                    "noise_share": None,
                    "pre_screened_by": by_pos,
                    "pre_screened_skipped": skipped,
                }
    result["event_rates"] = rates
    return result, differences

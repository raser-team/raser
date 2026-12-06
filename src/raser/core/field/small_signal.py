"""The capacitance that a small-signal solve gives, from the current of its source."""

import cmath
import math


def frequency(frequency_hz):
    """The frequency [Hz] of a small-signal or noise solve, from a number or
    a numeric string: one that is not finite and positive raises ValueError."""
    frequency_hz = float(frequency_hz)
    if not (math.isfinite(frequency_hz) and frequency_hz > 0):
        raise ValueError(
            f"The small-signal frequency is {frequency_hz} Hz: it has to be finite "
            "and positive"
        )
    return frequency_hz


def settings(frequency_hz, real_v, imaginary_v):
    """The frequency [Hz] and the complex excitation [V] of a small-signal
    solve, from numbers or numeric strings. The capacitance is the current
    divided by both: a frequency that `frequency` refuses, or an excitation
    that is not finite or is zero, raises ValueError."""
    frequency_hz = frequency(frequency_hz)
    excitation_v = complex(float(real_v), float(imaginary_v))
    if not cmath.isfinite(excitation_v) or excitation_v == 0:
        raise ValueError(
            f"The small-signal excitation is {excitation_v} V: it has to be finite "
            "and not zero"
        )
    return frequency_hz, excitation_v


def capacitance(current_a, excitation_v, frequency_hz):
    """Capacitance [F] of what drew the complex current `current_a` [A] of
    the source that holds the complex excitation `excitation_v` [V] on it at
    `frequency_hz` [Hz]. A capacitance C draws I = -i 2 pi f C V of its
    source, so C = Im(-I / V) / (2 pi f): the amplitude and the phase of the
    excitation cancel. Per cm or cm^2 where the current is. A current that
    gives no finite capacitance raises RuntimeError."""
    farad = (-current_a / excitation_v).imag / (2 * math.pi * frequency_hz)
    if not math.isfinite(farad):
        raise RuntimeError(
            f"The small-signal solve gave the current {current_a} A: no finite "
            "capacitance follows from it"
        )
    return farad

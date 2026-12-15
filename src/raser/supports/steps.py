"""Decimal settings shared by oscilloscope stages."""

import math
from decimal import Decimal


def ceil_step(value, steps=(1.0, 2.0, 2.5, 4.0, 5.0, 8.0)):
    """Round a positive value up to the nearest step in its decade."""
    if not math.isfinite(value) or value <= 0:
        raise ValueError("a scope step needs a finite positive value")
    decade = Decimal(10) ** Decimal(str(value)).adjusted()
    for step in (*steps, 10 * steps[0]):
        result = float(Decimal(str(step)) * decade)
        if result >= value * (1 - 1e-12) and math.isfinite(result):
            return result
    raise ValueError(f"no finite scope step covers {value}")

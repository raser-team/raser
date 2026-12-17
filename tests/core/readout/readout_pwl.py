import sys
from contextlib import contextmanager
from unittest.mock import patch

import numpy as np

from raser.core.readout.spice import _run


@contextmanager
def pwl_sources(*, dense=False):
    """Observe the actual ngspice inputs, including probes that return only a sign."""
    sources = []

    def observe(frame, event, arg):
        if event == "call" and frame.f_code is _run.__code__:
            args = frame.f_locals
            for line in args["netlist_text"].splitlines():
                if line.startswith("I") and " PWL(" in line:
                    sources.append((args["bins"], args["dt"], line))

    previous = sys.getprofile()
    sys.setprofile(observe)
    try:
        # These tests specifically check the ngspice deck, including on RC probes.
        with patch("raser.core.readout.linear_mna.assemble", return_value=None):
            yield sources
    finally:
        sys.setprofile(previous)

    assert sources
    if dense:
        # A leading zero, followed by every original bin centre.
        for bins, dt, line in sources:
            body = line.split("PWL(")[1].rstrip(")")
            times = np.fromstring(body, sep=" ")[::2]
            assert len(times) == bins + 1, f"{len(times)} PWL points for {bins} bins"
            np.testing.assert_allclose(
                times, (np.arange(bins + 1) + 0.5) * dt, rtol=5e-9
            )

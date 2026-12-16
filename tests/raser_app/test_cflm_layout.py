import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from raser_app.cflm import WORKFLOW
from raser_app.cflm.layout import _through_pipe
from raser_app.cflm.layout import draw_layout

SOURCE = Path(__file__).parents[2] / "src/raser_app/cflm/components/source/cflm_p1.json"


def test_a_lost_electron_runs_on_inside_the_copper_until_it_leaves_the_pipe():
    source = json.loads(SOURCE.read_text())
    outer = source["pipe"]["Rmax"]
    z_end = source["pipe"]["position_z"] + source["pipe"]["Pipe_Z"] / 2
    for start, direction in zip(source["par_in"], source["par_direct"], strict=True):
        end = _through_pipe(start, direction, outer, z_end)
        radius = np.hypot(end[0], end[1])
        # at a grazing angle the electron starts in the copper wall
        # (R 28-31 mm) and leaves at the end of the pipe or its outer surface
        assert source["pipe"]["Rmin"] < np.hypot(start[0], start[1]) < outer
        assert radius == pytest.approx(outer) or end[2] == pytest.approx(z_end)
        assert end[2] > start[2]
        assert radius <= outer + 1e-9


def test_a_line_leaving_through_the_outer_surface_stops_there():
    end = _through_pipe([30.0, 0.0, 0.0], [1.0, 0.0, 1.0], 31.0, 1000.0)
    assert end == pytest.approx([31.0, 0.0, 1.0])


def test_the_layout_draws_the_pipe_pads_and_electrons(tmp_path):
    source = json.loads(SOURCE.read_text())
    device = SimpleNamespace(l_x=5000, l_y=5000, l_z=100, det_name="NJU-PiN")
    draw_layout({"Device": device}, source, str(tmp_path / "g4_geometry"))
    assert (tmp_path / "g4_geometry.png").stat().st_size > 0
    assert WORKFLOW.layout is draw_layout

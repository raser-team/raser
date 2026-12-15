"""The basic chain draws and samples without PyROOT."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

SCRIPT = """
import json
import sys
from pathlib import Path

sys.modules["ROOT"] = None
import numpy as np

from raser.supports import seeding
from raser.core.current import draw, draw_drift_path
from raser.core.current.cal_current import CalCurrent
from raser.core.deposit import laser, mip_track
from raser.core.device.build_device import Detector
from raser.core.device.geometry import Placement
from raser.core.field import devsim_draw
from raser.core.field.simple import AnalyticPlanarField
from raser.core.model.constants import ELEMENTARY_CHARGE_C
from raser.supports.paths import component_path

class PlanarField(AnalyticPlanarField):
    axes = ("z",)
    placement = Placement(axes)
    cells_either_side = 0

    def get_conductive(self, x, y, z):
        return False

out = Path(sys.argv[1])
seeding.seed_generators(3)
loss = seeding.stream("landau").Landau(0.1, 0.002)
assert np.isfinite(loss) and loss > 0.0 and loss != 0.1
device = Detector("HPK-Si-PiN")
deposits = mip_track.mip_deposits(
    {"Device": device}, None, {"landau_sampling": True, "packets": 10}, 1, 5.0,
    {"Device": (None, None)}, "all", None, None, generated_limit=10,
)
assert len(deposits.events[0].e) == 10

field = PlanarField(device.l_z, device.voltage, depletion_voltage=50.0)
centre = (device.l_x / 2, device.l_y / 2, device.l_z / 2)
starts = [(*centre, 0.0), (*centre[:2], 0.0, 0.0)]
current = CalCurrent(device, field, [50.0, 50.0], starts, diffusion=False)
bulk, surface = current.electron_system.paths
assert len(bulk) > len(surface) == 1
np.testing.assert_allclose(
    abs(current.current[0].sum() * current.t_bin), 100 * ELEMENTARY_CHARGE_C, atol=0,
)
draw.draw_currents(
    str(out), 0, current.t_start, current.t_bin,
    current.current, current.hole_current, current.electron_current,
)
draw.charge_collection_strip(str(out), 0, [1e-15, 2e-15], 100.0, 2, 50.0)
draw.charge_collection_pixel(
    str(out), 1, [1e-15, 0.0, 0.0, 2e-15], 100.0, 100.0, 2, 2, 50.0, 50.0,
)
draw_drift_path.draw_drift_path(device, starts, field, current, str(out), 0)
with open(component_path("laser", "TPA1550_edge_Si.json")) as file:
    beam = laser.LaserInjection(device, json.load(file), "TPA1550_edge_Si")
beam.draw_nocarrier2D(str(out))
beam.draw_nocarrier3D(str(out))
devsim_draw.draw_iv([0.0, 100.0], [0.0, 1e-9], str(out))
devsim_draw.draw_cv([0.0, 100.0], [4.0, 2.0], str(out))
"""


def test_the_basic_chain_runs_with_root_unimportable(tmp_path) -> None:
    source_root = Path(__file__).resolve().parents[2] / "src"
    env = dict(os.environ, MPLBACKEND="Agg")
    env["PYTHONPATH"] = os.pathsep.join(
        [str(source_root), *filter(None, [env.get("PYTHONPATH")])]
    )

    done = subprocess.run(
        [sys.executable, "-c", SCRIPT, str(tmp_path)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert done.returncode == 0, done.stdout + done.stderr
    out = tmp_path
    for name in (
        "current_0",
        "charge_per_electrode_0",
        "charge_per_electrode_1",
        "drift_path_0",
        "pair_density",
        "pair_density_3d",
        "plots/iv",
        "plots/cv",
    ):
        for suffix in (".png", ".pdf"):
            assert (out / (name + suffix)).stat().st_size > 0
    assert (out / "iv.csv").is_file()
    assert (out / "cv.csv").is_file()
    assert list(out.rglob("*.root")) == []

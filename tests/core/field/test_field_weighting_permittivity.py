"""Every region of a weighting field is solved with its own relative
permittivity, and the capacitances read off the solution are those of the
device."""

from __future__ import annotations

import json
import pickle
from pathlib import Path

import numpy as np
import pytest

from raser.core.device.build_device import device_file
from raser.core.field import solver_section
from raser.core.field.assets import field_pickle_path
from raser.core.model.constants import VACUUM_PERMITTIVITY_F_PER_CM

pytestmark = pytest.mark.devsim

BIAS = 200.0
SIC = "SiC_DC-RSD_strip"  # the file the AC-coupled device below is written over
OXIDE_CM = 0.3e-4
SIC_CM = 45e-4
AIR_CM = 2e-4
PAD_WIDTH_CM = 12e-4
PITCH_CM = 20e-4
PADS = ("pad0", "pad1", "pad2")


def _ac_coupled() -> dict:
    """45 um of 4H-SiC under 0.3 um of SiO2, three pads 12 um wide at a pitch
    of 20 um on the oxide, the back plane under the SiC."""
    content = json.loads(device_file(SIC).read_text(encoding="utf-8"))
    del content["resistive_layer"]
    depth = (
        (-(OXIDE_CM + AIR_CM), 1e-5), (-OXIDE_CM, 1.5e-5), (-0.5 * OXIDE_CM, 1.5e-5),
        (0.0, 1.5e-5), (1e-5, 1e-5), (3e-5, 2e-5), (1e-4, 1e-4), (3e-4, 2e-4),
        (1e-3, 7e-4), (3e-3, 2e-3), (SIC_CM, 3e-3), (SIC_CM + AIR_CM, 2e-3),
    )  # fmt: skip
    across = [(-PITCH_CM, 1e-4)]
    for k in range(len(PADS)):
        centre = k * PITCH_CM
        across += [(centre + offset, 5e-5) for offset in (-PAD_WIDTH_CM / 2, 0.0, PAD_WIDTH_CM / 2)]
    across.append((len(PADS) * PITCH_CM, 1e-4))
    contacts = [
        {
            "name": name, "material": "metal", "region": "SiO2", "xl": -OXIDE_CM, "xh": -OXIDE_CM,
            "yl": k * PITCH_CM - PAD_WIDTH_CM / 2, "yh": k * PITCH_CM + PAD_WIDTH_CM / 2, "bloat": 1e-10,
        }
        for k, name in enumerate(PADS)
    ]  # fmt: skip
    contacts.append(
        {"name": "bot", "material": "metal", "region": SIC, "xl": SIC_CM, "xh": SIC_CM, "bloat": 1e-10}
    )
    content.update(
        {
            "p_x": 20,
            "read_ele_num": len(PADS),
            "read_out_contact": [{"x_span": 0, "y_span": 0, "name": name} for name in PADS],
        }
    )
    content["mesh"] = {
        "2D_mesh": {
            "mesh_line": [{"dir": "x", "pos": pos, "ps": ps} for pos, ps in depth]
            + [{"dir": "y", "pos": pos, "ps": ps} for pos, ps in across],
            "region": [
                {"material": "air", "region": "air1", "xl": -(OXIDE_CM + AIR_CM), "xh": -OXIDE_CM},
                {"material": "SiO2", "region": "SiO2", "xl": -OXIDE_CM, "xh": 0.0},
                {"material": "SiliconCarbide", "region": SIC, "xl": 0.0, "xh": SIC_CM},
                {"material": "air", "region": "air2", "xl": SIC_CM, "xh": SIC_CM + AIR_CM},
            ],
            "contact": contacts,
            "interface": [{"name": "oxide_sic", "region0": "SiO2", "region1": SIC}],
        }
    }
    return content


def _solve_weighting(name: str, content: dict, folder: Path, axes: str) -> None:
    """The weighting field of a device with no conductive node; devsim holds
    the solve of the last read-out electrode afterwards."""
    import devsim

    kwargs = {
        "target": name, "cv": False, "wf": True, "noise": False, "irradiation_flux": None,
        "bias": BIAS, "_files": {"device": content}, "_field_directory": folder,
    }  # fmt: skip
    solver_section.build(kwargs, write=False)
    places = np.column_stack(
        [devsim.get_node_model_values(device=name, region=name, name=axis) for axis in axes]
    )
    for quantity, voltage in (("Conductive", BIAS), ("NetDoping", 0)):
        with open(field_pickle_path(folder, quantity, voltage), "wb") as stream:
            pickle.dump(
                {
                    "values": np.zeros(len(places)),
                    "points": places,
                    "metadata": {"voltage": voltage, "dimension": len(axes)},
                },
                stream,
            )
    solver_section._empty_devsim()
    solver_section.main(kwargs)


@pytest.fixture(scope="module")
def ac_coupled(tmp_path_factory: pytest.TempPathFactory) -> dict:
    """The AC-coupled device, solved: the permittivity of each region as devsim
    holds it, and (depth, potential) of each region under the centre of pad2,
    the last pad solved."""
    import devsim

    solver_section._empty_devsim()
    try:
        _solve_weighting(SIC, _ac_coupled(), tmp_path_factory.mktemp("ac_coupled"), "xy")
        solved: dict = {"permittivity": {}, "under_pad": {}, "global": list(devsim.get_parameter_list())}
        for region in ("SiO2", SIC):
            solved["permittivity"][region] = float(
                devsim.get_parameter(device=SIC, region=region, name="Permittivity")
            )
            x, y, potential = (
                np.array(devsim.get_node_model_values(device=SIC, region=region, name=name))
                for name in ("x", "y", "Potential")
            )
            line = np.abs(y - 2 * PITCH_CM) < 1e-9
            order = np.argsort(x[line])
            solved["under_pad"][region] = (x[line][order], potential[line][order])
    finally:
        solver_section._empty_devsim()
    return solved


# Deliberate change: CreateWeightingContact setting Permittivity without a
# region again, which every region without one of its own would then read.
def test_each_region_of_a_weighting_field_holds_its_own_permittivity(ac_coupled: dict) -> None:
    held = ac_coupled["permittivity"]

    assert held["SiO2"] == pytest.approx(3.9 * VACUUM_PERMITTIVITY_F_PER_CM, rel=1e-12, abs=0)
    assert held[SIC] == pytest.approx(9.76 * VACUUM_PERMITTIVITY_F_PER_CM, rel=1e-12, abs=0)
    assert "Permittivity" not in ac_coupled["global"]


def test_the_field_steps_up_in_the_oxide_by_the_ratio_of_the_permittivities(ac_coupled: dict) -> None:
    # Under the middle of a pad 40 times wider than the oxide is thick the
    # field is that of two plates in series: eps E is the same on both sides.
    depth_oxide, in_oxide = ac_coupled["under_pad"]["SiO2"]
    depth_sic, in_sic = ac_coupled["under_pad"][SIC]
    last = (in_oxide[-1] - in_oxide[-2]) / (depth_oxide[-1] - depth_oxide[-2])
    first = (in_sic[1] - in_sic[0]) / (depth_sic[1] - depth_sic[0])

    assert in_oxide[-1] == pytest.approx(in_sic[0], rel=1e-9, abs=0)
    assert last / first == pytest.approx(9.76 / 3.9, rel=5e-3, abs=0)


# Deliberate change: capacitances multiplying the charge by the relative
# permittivity once more, which makes it 11.9 times that of the plates.
def test_two_plates_in_one_semiconductor_hold_the_charge_of_their_capacitance(tmp_path: Path) -> None:
    import devsim

    name = "HPK-Si-PiN"
    content = json.loads(device_file(name).read_text(encoding="utf-8"))
    solver_section._empty_devsim()
    try:
        _solve_weighting(name, content, tmp_path, "x")
        x, potential = (
            np.array(devsim.get_node_model_values(device=name, region=name, name=quantity))
            for quantity in ("x", "Potential")
        )
        charge = abs(devsim.get_contact_charge(device=name, contact="bot", equation="PotentialEquation"))
    finally:
        solver_section._empty_devsim()
    thickness = x.max() - x.min()
    plates = 11.9 * VACUUM_PERMITTIVITY_F_PER_CM / thickness
    stored = json.loads((tmp_path / "weightingfield" / "top" / "Capacitance_200V.json").read_text())

    # one permittivity everywhere does not show in the potential
    assert np.abs(potential - (x.max() - x) / thickness).max() < 1e-9
    assert charge == pytest.approx(plates, rel=1e-6, abs=0)
    assert stored["to"]["bot"] == pytest.approx(plates, rel=1e-6, abs=0)

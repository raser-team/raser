"""Every region of a weighting field is solved with its own relative
permittivity, and the capacitances read off the solution are those of the
device."""

from __future__ import annotations

import json
import pickle
from collections.abc import Callable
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


def _solve_weighting(
    name: str,
    content: dict,
    folder: Path,
    axes: str,
    conductive: Callable[[np.ndarray], np.ndarray] | None = None,
) -> None:
    """The weighting field of the device; `conductive` marks the nodes of the
    semiconductor that conduct, none of them by default. devsim holds the
    solve of the last read-out electrode afterwards."""
    import devsim

    kwargs = {
        "target": name, "cv": False, "wf": True, "irradiation_flux": None,
        "bias": BIAS, "_files": {"device": content}, "_field_directory": folder,
    }  # fmt: skip
    folder.mkdir(parents=True, exist_ok=True)
    solver_section.build(kwargs, write=False)
    places = np.column_stack(
        [devsim.get_node_model_values(device=name, region=name, name=axis) for axis in axes]
    )
    values = np.zeros(len(places)) if conductive is None else conductive(places)
    for quantity, voltage, of_quantity in (
        ("Conductive", BIAS, values),
        ("NetDoping", 0, np.zeros(len(places))),
    ):
        with open(field_pickle_path(folder, quantity, voltage), "wb") as stream:
            pickle.dump(
                {
                    "values": of_quantity,
                    # Match the depth vector written by milestone_save_1D.
                    "points": places[:, 0] if len(axes) == 1 else places,
                    "metadata": {"voltage": voltage, "dimension": len(axes)},
                },
                stream,
            )
    solver_section._empty_devsim()
    solver_section.main(kwargs)


def _oxide_on_sic(pad_face: float, pad_y: tuple[float, float] | None = None) -> dict:
    """45 um of 4H-SiC under 0.3 um of SiO2, the back electrode under the SiC
    and a pad on the oxide whose lower face is at `pad_face` (cm): at 0 it is
    the SiC interface, at -OXIDE_CM the surface a finite oxide thickness
    above it. `pad_y` (cm) limits it across; without it, it spans the mesh."""
    content = json.loads(device_file(SIC).read_text(encoding="utf-8"))
    del content["resistive_layer"]
    content.pop("area_factor", None)
    content.update(
        {
            "p_x": 20,
            "read_ele_num": 1,
            "read_out_contact": [{"x_span": 0, "y_span": 0, "name": "pad"}],
        }
    )
    depth = [
        (-(OXIDE_CM + AIR_CM), 1.5e-5),
        (-OXIDE_CM, 1.5e-5),
        (0.0, 1.5e-5),
        (SIC_CM, 2e-3),
        (SIC_CM + AIR_CM, 2e-3),
    ]
    across = [(pos, 4e-4) for pos in (0.0, 4e-4, 8e-4, 12e-4, 16e-4, 20e-4)]
    pad = {
        "name": "pad",
        "material": "metal",
        "region": "SiO2",
        "xl": pad_face,
        "xh": pad_face,
        "bloat": 1e-10,
    }
    if pad_y is not None:
        pad.update({"yl": pad_y[0], "yh": pad_y[1]})
    content["mesh"] = {
        "2D_mesh": {
            "mesh_line": [{"dir": "x", "pos": pos, "ps": ps} for pos, ps in depth]
            + [{"dir": "y", "pos": pos, "ps": ps} for pos, ps in across],
            "region": [
                # an air region on each side of the electrodes: devsim finds a
                # contact on the boundary of two regions
                {
                    "material": "air",
                    "region": "air1",
                    "xl": -(OXIDE_CM + AIR_CM),
                    "xh": -OXIDE_CM,
                },
                {"material": "SiO2", "region": "SiO2", "xl": -OXIDE_CM, "xh": 0.0},
                {"material": "SiliconCarbide", "region": SIC, "xl": 0.0, "xh": SIC_CM},
                {"material": "air", "region": "air2", "xl": SIC_CM, "xh": SIC_CM + AIR_CM},
            ],
            "contact": [
                pad,
                {
                    "name": "bot",
                    "material": "metal",
                    "region": SIC,
                    "xl": SIC_CM,
                    "xh": SIC_CM,
                    "bloat": 1e-10,
                },
            ],
            "interface": [{"name": "oxide_sic", "region0": "SiO2", "region1": SIC}],
        }
    }
    return content


@pytest.fixture(scope="module")
def ac_coupled(tmp_path_factory: pytest.TempPathFactory) -> dict:
    """The AC-coupled device, solved: the permittivity of each region as devsim
    holds it, the charge on every electrode of the last pad solved, and
    (depth, potential) of each region under the centre of pad2, the last pad
    solved."""
    import devsim

    folder = tmp_path_factory.mktemp("ac_coupled")
    solver_section._empty_devsim()
    try:
        _solve_weighting(SIC, _ac_coupled(), folder, "xy")
        solved: dict = {
            "permittivity": {},
            "under_pad": {},
            "folder": str(folder),
            "global": list(devsim.get_parameter_list()),
            "charges": {
                contact: float(
                    devsim.get_contact_charge(
                        device=SIC, contact=contact, equation="PotentialEquation"
                    )
                )
                for contact in devsim.get_contact_list(device=SIC)
            },
        }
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
    path = field_pickle_path(tmp_path / "weightingfield" / "top", "Potential", BIAS)
    with path.open("rb") as stream:
        saved = pickle.load(stream)
    np.testing.assert_array_equal(saved["points"], x)
    np.testing.assert_allclose(
        saved["metadata"]["profile"]["field"], np.full(len(x) - 1, 1 / thickness), rtol=1e-6
    )

def test_the_pads_of_the_oxide_are_reciprocal_and_hold_no_net_charge(ac_coupled: dict) -> None:
    folder = Path(ac_coupled["folder"]) / "weightingfield"
    to = {
        name: json.loads((folder / name / "Capacitance_200V.json").read_text())["to"]
        for name in PADS
    }

    for one in PADS:
        for other in PADS:
            if one != other:
                assert to[one][other] == pytest.approx(to[other][one], rel=1e-9, abs=0)
    # the last solve puts pad2 at 1 V and reads the charge each electrode holds
    charges = ac_coupled["charges"]
    assert sum(charges.values()) == pytest.approx(0, abs=1e-9 * max(map(abs, charges.values())))


def test_two_layers_in_series_hold_the_charge_of_their_series_capacitance(tmp_path: Path) -> None:
    import devsim

    solver_section._empty_devsim()
    try:
        _solve_weighting(SIC, _oxide_on_sic(-OXIDE_CM), tmp_path, "xy")
        charge = {
            contact: float(
                devsim.get_contact_charge(device=SIC, contact=contact, equation="PotentialEquation")
            )
            for contact in devsim.get_contact_list(device=SIC)
        }
    finally:
        solver_section._empty_devsim()
    width = 20e-4
    series = VACUUM_PERMITTIVITY_F_PER_CM / (OXIDE_CM / 3.9 + SIC_CM / 9.76) * width
    stored = json.loads((tmp_path / "weightingfield" / "pad" / "Capacitance_200V.json").read_text())

    assert abs(charge["pad"]) == pytest.approx(series, rel=1e-6, abs=0)
    assert abs(charge["bot"]) == pytest.approx(series, rel=1e-6, abs=0)
    assert stored["to"]["bot"] == pytest.approx(series, rel=1e-6, abs=0)
    assert charge["pad"] + charge["bot"] == pytest.approx(0, abs=1e-9 * series)


def test_an_electrode_on_the_material_interface_is_refused(tmp_path: Path) -> None:
    """A pad registered on the oxide whose lower face is the SiC interface:
    its nodes are also nodes of the SiC, and the built-in path could read the
    charge of one side only. It is refused, with or without a conductive
    piece; a pad a finite oxide thickness above the interface is an
    outer-surface electrode and stays."""
    solver_section._empty_devsim()
    try:
        with pytest.raises(ValueError, match=r"pad lies on the interface between SiO2 and "):
            _solve_weighting(
                SIC, _oxide_on_sic(0.0, (4e-4, 16e-4)), tmp_path / "on_interface", "xy"
            )
    finally:
        solver_section._empty_devsim()

    # the same pad, a finite oxide thickness above the interface
    solver_section._empty_devsim()
    try:
        _solve_weighting(
            SIC, _oxide_on_sic(-OXIDE_CM, (4e-4, 16e-4)), tmp_path / "over_oxide", "xy"
        )
    finally:
        solver_section._empty_devsim()


def _thin_oxide_over_wide_sic() -> dict:
    """A 30 cm wide SiC under an oxide so thin that the old node matching by
    `1e-9 * span` (3e-8 cm here) put the pad's nodes on the SiC surface. The
    pad is on the oxide's outer surface and must not become an interface
    electrode or a short to a conductive SiC that reaches the back."""
    content = json.loads(device_file(SIC).read_text(encoding="utf-8"))
    del content["resistive_layer"]
    content.pop("area_factor", None)
    content.update(
        {
            "p_x": 20,
            "read_ele_num": 1,
            "read_out_contact": [{"x_span": 0, "y_span": 0, "name": "pad"}],
        }
    )
    gap = 2.5e-8  # cm, below 1e-9 * 30 cm
    span = 30.0  # cm
    air = 1e-3
    depth = [
        (-(gap + air), 1e-3),
        (-gap, gap),
        (0.0, gap),
        (SIC_CM, 4.5e-5),
        (SIC_CM + air, 1e-3),
    ]
    content["mesh"] = {
        "2D_mesh": {
            "mesh_line": [{"dir": "x", "pos": pos, "ps": ps} for pos, ps in depth]
            + [{"dir": "y", "pos": pos, "ps": ps} for pos, ps in ((0.0, span), (span, span))],
            "region": [
                {"material": "air", "region": "air1", "xl": -(gap + air), "xh": -gap},
                {"material": "SiO2", "region": "SiO2", "xl": -gap, "xh": 0.0},
                {"material": "SiliconCarbide", "region": SIC, "xl": 0.0, "xh": SIC_CM},
                {"material": "air", "region": "air2", "xl": SIC_CM, "xh": SIC_CM + air},
            ],
            "contact": [
                {
                    "name": "pad",
                    "material": "metal",
                    "region": "SiO2",
                    "xl": -gap,
                    "xh": -gap,
                    "bloat": 1e-10,
                },
                {
                    "name": "bot",
                    "material": "metal",
                    "region": SIC,
                    "xl": SIC_CM,
                    "xh": SIC_CM,
                    "bloat": 1e-10,
                },
            ],
            "interface": [{"name": "oxide_sic", "region0": "SiO2", "region1": SIC}],
        }
    }
    return content


def test_a_pad_on_a_thin_oxide_is_not_a_short_to_a_conductive_semiconductor(
    tmp_path: Path,
) -> None:
    import numpy as np

    def column(places: np.ndarray) -> np.ndarray:
        return np.ones(len(places))

    solver_section._empty_devsim()
    try:
        _solve_weighting(
            SIC,
            _thin_oxide_over_wide_sic(),
            tmp_path / "thin_oxide",
            "xy",
            conductive=column,
        )
    finally:
        solver_section._empty_devsim()


def test_missing_oxide_interface_is_refused_and_allows_retry(
    tmp_path: Path,
) -> None:
    """An oxide mesh that omits mesh.2D_mesh.interface is refused on the final
    mesh, which then deletes the DEVSIM mesh and device it built, so fixing the
    interface lets the same device name solve in the same process without
    resetting DEVSIM, and pre-existing output files cannot bypass the check."""
    broken = _oxide_on_sic(-OXIDE_CM)
    del broken["mesh"]["2D_mesh"]["interface"]
    fixed = _oxide_on_sic(-OXIDE_CM)
    folder = tmp_path / "missing_interface"

    solver_section._empty_devsim()
    try:
        with pytest.raises(ValueError, match=r"SiO2.*mesh\.2D_mesh\.interface"):
            _solve_weighting(SIC, broken, folder, "xy")

        _solve_weighting(SIC, fixed, folder, "xy")

        solver_section._empty_devsim()
        with pytest.raises(ValueError, match=r"SiO2.*mesh\.2D_mesh\.interface"):
            _solve_weighting(SIC, broken, folder, "xy")
    finally:
        solver_section._empty_devsim()

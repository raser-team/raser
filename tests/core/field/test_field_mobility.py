"""The mobility and the impact ionization the field solver takes are those of
core/model's Material, the ones the drift takes."""

from __future__ import annotations

import math
from types import SimpleNamespace

import devsim
import pytest

from raser.core.field import initial, solver_section
from raser.core.field.create_parameter import create_parameter
from raser.core.model.material import Material

pytestmark = pytest.mark.devsim

DEVICE, REGION = "mobility", "bulk"
LENGTH = 1e-4  # cm
STEP = 1e-5  # cm, ten edges
PARAS = {"Cylindrical_coordinate": False, "weightfield": False}
SOLVER_MATERIAL = {"Si": "Silicon", "SiC": "SiliconCarbide", "Diamond": "Diamond"}


@pytest.fixture
def device():
    """Build a one-dimensional device: make(material, doping, field, ...)
    gives it the net doping `doping` [cm^-3] (an expression in x [cm]), a
    potential of uniform field `field` [V/cm] and the drift-diffusion models
    of the solver; nothing is solved."""

    def make(material, doping, field, mobility_model=None, impact_model=None):
        devsim.create_1d_mesh(mesh=DEVICE)
        devsim.add_1d_mesh_line(mesh=DEVICE, pos=0.0, ps=STEP, tag="top")
        devsim.add_1d_mesh_line(mesh=DEVICE, pos=LENGTH, ps=STEP, tag="bot")
        devsim.add_1d_contact(mesh=DEVICE, name="top", tag="top", material="metal")
        devsim.add_1d_contact(mesh=DEVICE, name="bot", tag="bot", material="metal")
        devsim.add_1d_region(mesh=DEVICE, material=SOLVER_MATERIAL[material], region=REGION, tag1="top", tag2="bot")
        devsim.finalize_mesh(mesh=DEVICE)
        devsim.create_device(mesh=DEVICE, device=DEVICE)
        create_parameter(SimpleNamespace(device_dict={"temperature": 300.0}), DEVICE, REGION)
        devsim.node_model(device=DEVICE, region=REGION, name="NetDoping", equation=doping)
        devsim.edge_from_node_model(device=DEVICE, region=REGION, node_model="NetDoping")
        initial.PotentialOnlyInitialSolution(DEVICE, REGION, PARAS, circuit_contacts="top")
        initial.DriftDiffusionInitialSolution(
            DEVICE, REGION, PARAS, impact_model=impact_model, mobility_model=mobility_model, circuit_contacts="top"
        )
        # after the initial densities, which a potential of tens of volts would take to 0
        x = devsim.get_node_model_values(device=DEVICE, region=REGION, name="x")
        devsim.set_node_values(device=DEVICE, region=REGION, name="Potential", values=[-field * position for position in x])

    yield make
    solver_section._forget_devices()


def _edges(name):
    return list(devsim.get_edge_model_values(device=DEVICE, region=REGION, name=name))


def _nodes(name):
    return list(devsim.get_node_model_values(device=DEVICE, region=REGION, name=name))


@pytest.mark.parametrize(
    ("material", "mobility_model"),
    [("Si", "Selberherr"), ("Si", "Reggiani"), ("SiC", "Das"), ("Diamond", "Pernegger")],
)
@pytest.mark.parametrize("doping", [1e12, 1e17, -1e19])
@pytest.mark.parametrize("field", [1e3, 1e5, -1e5])
def test_the_solver_takes_the_mobility_of_the_drift(device, material, mobility_model, doping, field) -> None:
    device(material, repr(doping), field, mobility_model=mobility_model)
    drift = Material(material, mobility_model=mobility_model)

    for name, charge in (("Electron", -1), ("Hole", 1)):
        # the mobility depends on the magnitude of the field
        expected = drift.cal_mobility(300.0, doping, charge, abs(field))
        assert _edges(name + "Mobility") == pytest.approx(
            [expected] * 10, rel=1e-9, abs=0
        )
        low_field = drift.cal_mobility(300.0, doping, charge, 0.0)
        assert _nodes(name + "LowFieldMobility") == pytest.approx([low_field] * 11, rel=1e-9, abs=0)


def test_the_solver_takes_the_low_field_mobilities_of_undoped_diamond(device) -> None:
    # Pernegger et al., J. Appl. Phys. 97 (2005) 073704: electrons 1714, holes 2064 cm2/(V s).
    device("Diamond", "0", 1e3)

    assert _nodes("ElectronLowFieldMobility") == pytest.approx([1714.0] * 11, rel=1e-12, abs=0)
    assert _nodes("HoleLowFieldMobility") == pytest.approx([2064.0] * 11, rel=1e-12, abs=0)


@pytest.mark.parametrize(("material", "mobility_model"), [("Si", "Selberherr"), ("SiC", "Das"), ("Si", "Reggiani")])
def test_an_edge_across_a_junction_takes_the_mean_of_the_mobilities_of_its_ends(device, material, mobility_model) -> None:
    # The fifth edge, from x = 4e-5 to 5e-5 cm, has 1e17 cm^-3 donors at one
    # end and 1e15 cm^-3 acceptors at the other: its net doping averages to
    # about 5e16 cm^-3, which is neither end.
    field = 1e5
    device(material, "ifelse(x < 4.5e-5, 1e17, -1e15)", field, mobility_model=mobility_model)
    drift = Material(material, mobility_model=mobility_model)

    for name, charge in (("Electron", -1), ("Hole", 1)):
        ends = [drift.cal_mobility(300.0, doping, charge, field) for doping in (1e17, -1e15)]
        edge = _edges(name + "Mobility")[4]
        assert edge == pytest.approx(sum(ends) / 2, rel=1e-9, abs=0)


@pytest.mark.parametrize(
    ("material", "mobility_model", "doping"),
    [
        ("Si", "Selberherr", "ifelse(x < 4.5e-5, 1e17, -1e17)"),
        # donors only: the acceptor terms of Reggiani are at N_A = 0
        ("Si", "Reggiani", "1e15"),
        ("SiC", "Das", "ifelse(x < 4.5e-5, 1e17, -1e17)"),
        ("Diamond", "Pernegger", "0"),
    ],
)
@pytest.mark.parametrize("field", [5e4, 1.3e5, -1.3e5])
def test_the_derivative_of_an_edge_mobility_in_the_potential_is_its_slope_in_the_field(
    device, material, mobility_model, doping, field
) -> None:
    device(material, doping, field, mobility_model=mobility_model)
    drift = Material(material, mobility_model=mobility_model)
    net = _nodes("NetDoping")

    for name, charge in (("Electron", -1), ("Hole", 1)):
        derivative = _edges(name + "Mobility:Potential@n0")
        for k in (0, 4, 9):

            def mobility(e):
                return sum(drift.cal_mobility(300.0, net[end], charge, e) for end in (k, k + 1)) / 2

            magnitude = abs(field)
            h = 1e-6 * magnitude
            slope = (mobility(magnitude + h) - mobility(magnitude - h)) / (2 * h)
            # E = (Potential@n0 - Potential@n1) / STEP, so d|E|/dPotential@n0
            # is +1/STEP where the field is positive and -1/STEP where it is
            # negative.
            assert derivative[k] == pytest.approx(math.copysign(1.0, field) * slope / STEP, rel=1e-3, abs=0)
        assert _edges(name + "Mobility:Potential@n1") == pytest.approx([-d for d in derivative], rel=1e-12, abs=0)


@pytest.mark.parametrize(
    ("material", "avalanche_model"),
    [("Si", "Okuto"), ("Si", "vanOverstraeten"), ("SiC", "Hatakeyama"), ("SiC", "Thornber")],
)
def test_the_solver_takes_the_impact_ionization_the_device_names(device, material, avalanche_model) -> None:
    field = 3e5 if material == "Si" else 2e6 if avalanche_model == "Hatakeyama" else 3e6
    device(material, "1e14", field, impact_model=avalanche_model)
    drift = Material(material, avalanche_model=avalanche_model)

    for name, charge in (("Ion_coeff_n", -1), ("Ion_coeff_p", 1)):
        # the solver keeps its field 1 V/cm above zero
        expected = drift.cal_coefficient(field + 1.0, charge, 300.0)
        assert _edges(name) == pytest.approx([expected] * 10, rel=1e-12, abs=0)


def test_an_avalanche_model_the_material_does_not_have_is_an_error(device) -> None:
    with pytest.raises(ValueError, match="Avalanche model Okuto is not defined for SiC"):
        device("SiC", "1e14", 1e5, impact_model="Okuto")


@pytest.mark.parametrize(
    ("material", "avalanche_model"),
    [("Si", "Okuto"), ("Si", "vanOverstraeten"), ("SiC", "Hatakeyama"), ("SiC", "Thornber")],
)
def test_at_zero_field_the_avalanche_coefficients_and_their_slopes_vanish(
    device, material, avalanche_model
) -> None:
    # Below every threshold the coefficient is 0, and so is its slope; Thornber
    # reaches the same 0 by the underflow of its exponential.
    device(material, "1e14", 0.0, impact_model=avalanche_model)

    for name in ("Ion_coeff_n", "Ion_coeff_p"):
        assert _edges(name) == [0.0] * 10
        derivatives = (_edges(name + ":Potential@n0"), _edges(name + ":Potential@n1"))
        for derivative in derivatives:
            assert derivative == [0.0] * 10
            assert all(math.isfinite(value) for value in derivative)


@pytest.mark.parametrize("field", [0.0, 1e5, -1e5])
def test_the_solver_takes_the_reggiani_mobility_of_undoped_silicon(
    device, field
) -> None:
    # At net doping 0 both sides of the Reggiani low-field mobility meet at mu_L,
    # 1441 cm^2/(V s) for electrons and 470.5 for holes at 300 K.
    device("Si", "0", field, mobility_model="Reggiani")
    drift = Material("Si", mobility_model="Reggiani")
    low_field = {"Electron": 1441.0, "Hole": 470.5}

    for name, charge in (("Electron", -1), ("Hole", 1)):
        assert _nodes(name + "LowFieldMobility") == pytest.approx(
            [low_field[name]] * 11, rel=1e-12, abs=0
        )
        magnitude = abs(field)
        expected = drift.cal_mobility(300.0, 0.0, charge, magnitude)
        assert _edges(name + "Mobility") == pytest.approx(
            [expected] * 10, rel=1e-9, abs=0
        )
        derivative = _edges(name + "Mobility:Potential@n0")
        assert all(math.isfinite(value) for value in derivative)
        if magnitude:
            h = 1e-6 * magnitude
            slope = (
                drift.cal_mobility(300.0, 0.0, charge, magnitude + h)
                - drift.cal_mobility(300.0, 0.0, charge, magnitude - h)
            ) / (2 * h)
            for k in (0, 4, 9):
                assert derivative[k] == pytest.approx(
                    math.copysign(1.0, field) * slope / STEP, rel=1e-3, abs=0
                )

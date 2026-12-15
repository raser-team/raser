"""Region parameters, local lifetimes and carrier generation in the field solver."""

from __future__ import annotations

from types import SimpleNamespace

import devsim
import numpy as np
import pytest

from raser.core.device.build_device import Detector
from raser.core.device.draw import doping_at
from raser.core.field import physics_avalanche, physics_drift_diffusion, solver_section
from raser.core.field.create_parameter import create_parameter
from raser.core.model.constants import ELEMENTARY_CHARGE_C
from raser.core.model.material import Material

pytestmark = pytest.mark.devsim

DEVICE, REGION = "parameter", "bulk"
LENGTH = 1e-4  # cm
STEP = 1e-5  # cm, ten edges


def test_sicar_pin_junction_is_at_the_buffer() -> None:
    detector = Detector("SICAR-1.4-PiN")
    mesh = detector.device_dict["mesh"]["1D_mesh"]
    assert mesh["region"][0]["region"] == detector.det_name == "SICAR-1.4-PiN"
    depths = np.array([line["pos"] for line in mesh["mesh_line"]]) * 1e4
    assert np.diff(depths) == pytest.approx([0.3, 50.0, 2.0, 300.0])
    assert detector.l_z == pytest.approx(depths[2])
    # Probe both sides of the junction and the interior of the full epitaxy.
    z = np.array([0.15, 0.31, 12, 23, 45, 50.29, 50.31, 52.31, 352.29]) * 1e-4
    doping = detector.device_dict["doping"]
    net = doping_at(doping["Donors"], z) - doping_at(doping["Acceptors"], z)
    assert net == pytest.approx([-1e19] + [-4.24e13] * 5 + [1e18, 1e20, 1e20])


@pytest.fixture
def device():
    """Build a one-dimensional device of `material`: the mesh, the contacts,
    the region and the device; nothing is solved."""

    def make(material):
        devsim.create_1d_mesh(mesh=DEVICE)
        devsim.add_1d_mesh_line(mesh=DEVICE, pos=0.0, ps=STEP, tag="top")
        devsim.add_1d_mesh_line(mesh=DEVICE, pos=LENGTH, ps=STEP, tag="bot")
        devsim.add_1d_contact(mesh=DEVICE, name="top", tag="top", material="metal")
        devsim.add_1d_contact(mesh=DEVICE, name="bot", tag="bot", material="metal")
        devsim.add_1d_region(mesh=DEVICE, material=material, region=REGION, tag1="top", tag2="bot")
        devsim.finalize_mesh(mesh=DEVICE)
        devsim.create_device(mesh=DEVICE, device=DEVICE)

    yield make
    solver_section._forget_devices()


@pytest.mark.parametrize("temperature", [300.0, 450.0])
def test_carbide_lifetimes_follow_local_doping_and_temperature(
    device, temperature
) -> None:
    device("SiliconCarbide")
    region = {"device": DEVICE, "region": REGION}
    # The two ends are undoped and compensated, with equal net doping.
    for name in ("Donors", "Acceptors"):
        devsim.node_model(**region, name=name, equation=f"1.5e17*x/{LENGTH}")
    create_parameter(
        SimpleNamespace(device_dict={"temperature": temperature}), DEVICE, REGION
    )

    for name, tau0 in (("taun", 2.5e-6), ("taup", 5e-7)):
        devsim.node_model(**region, name="Lifetime", equation=name)
        values = devsim.get_node_model_values(**region, name="Lifetime")
        undoped = tau0 * (temperature / 300.0) ** 1.72
        assert values[0] == pytest.approx(undoped, rel=1e-12, abs=0)
        assert values[-1] == pytest.approx(undoped / 2, rel=1e-12, abs=0)
        assert values[5] == pytest.approx(undoped / (1 + 0.5**0.3), rel=1e-12, abs=0)


@pytest.mark.parametrize(
    "name",
    ["SICAR-1", "SICAR-1.4-PiN", "NJU-PiN", "Virtual-HEPHY-SiC-AC-LGAD", "LBNL-SiC-AC-LGAD"],
)
def test_carbide_bulk_generation_in_depletion(device, name) -> None:
    device("SiliconCarbide")
    region = {"device": DEVICE, "region": REGION}
    # At the reference doping the lifetimes are half their 300 K limits.
    for model, value in (
        ("Donors", "3e17"),
        ("Acceptors", "0"),
        ("Electrons", "0"),
        ("Holes", "0"),
    ):
        devsim.node_model(**region, name=model, equation=value)
    create_parameter(Detector(name), DEVICE, REGION)
    assert "F_sat" not in devsim.get_parameter_list(**region)
    physics_drift_diffusion.CreateSRH(DEVICE, REGION, None)
    thermal = devsim.get_parameter(**region, name="n_i") / ((2.5e-6 + 5e-7) / 2)
    bulk = 5e10
    assert list(devsim.get_node_model_values(**region, name="U_const")) == [-bulk] * 11
    assert list(devsim.get_node_model_values(**region, name="USRH")) == pytest.approx(
        [-thermal] * 11, rel=1e-12, abs=0
    )
    for model, sign in (("ElectronGeneration", 1), ("HoleGeneration", -1)):
        expected = sign * ELEMENTARY_CHARGE_C * (thermal + bulk)
        values = devsim.get_node_model_values(**region, name=model)
        assert list(values) == pytest.approx([expected] * 11, rel=1e-12, abs=0)


@pytest.mark.parametrize("field", [-3e4, 2.8e6])
def test_carbide_impact_uses_only_carrier_currents(device, field) -> None:
    device("SiliconCarbide")
    region = {"device": DEVICE, "region": REGION}
    create_parameter(
        SimpleNamespace(device_dict={"temperature": 300.0, "U_const": -5e10}),
        DEVICE,
        REGION,
    )
    devsim.edge_from_node_model(**region, node_model="U_const")
    for name, value in (
        ("ElectricField", field),
        ("ElectronCurrent", -1e-9),
        ("HoleCurrent", 2e-9),
    ):
        devsim.edge_model(**region, name=name, equation=str(value))
    material = Material("SiC")
    physics_avalanche.CreateImpactGeneration(DEVICE, REGION, material.impact_ionization)
    expected = sum(
        material.cal_coefficient(abs(field) + 1, charge, 300) * current
        for charge, current in ((-1, 1e-9), (1, 2e-9))
    )
    for model, sign in (("ImpactGen_n", 1), ("ImpactGen_p", -1)):
        values = devsim.get_edge_model_values(**region, name=model)
        assert list(values) == pytest.approx([sign * expected] * 10, rel=1e-12, abs=0)


@pytest.mark.parametrize(
    "name, other, expected", [("taun", "taup", 2.5e-7), ("taup", "taun", 1.25e-6)]
)
def test_carbide_lifetime_override_leaves_other_carrier_local(
    device, name, other, expected
) -> None:
    device("SiliconCarbide")
    region = {"device": DEVICE, "region": REGION}
    devsim.node_model(**region, name="Donors", equation="3e17")
    devsim.node_model(**region, name="Acceptors", equation="0")
    create_parameter(
        SimpleNamespace(
            device_dict={
                "temperature": 300.0,
                "parameter": {"name": name, "value": 5e-6},
            }
        ),
        DEVICE,
        REGION,
    )

    assert devsim.get_parameter(**region, name=name) == pytest.approx(
        5e-6, rel=1e-12, abs=0
    )
    for carrier, lifetime in ((name, 5e-6), (other, expected)):
        devsim.node_model(**region, name="Lifetime", equation=carrier)
        values = devsim.get_node_model_values(**region, name="Lifetime")
        assert list(values) == pytest.approx([lifetime] * 11, rel=1e-12, abs=0)


def test_a_device_file_names_a_parameter_its_region_lacks(device) -> None:
    # mu_n is no region parameter: the mobility is the material's model.
    device("Silicon")
    with pytest.raises(ValueError, match="does not have"):
        create_parameter(
            SimpleNamespace(device_dict={"temperature": 300.0, "parameter": {"name": "mu_n", "value": 1350}}),
            DEVICE,
            REGION,
        )


def test_removed_trap_assisted_tunneling_parameter_explains_removal(device) -> None:
    device("SiliconCarbide")
    detector = SimpleNamespace(
        device_dict={"temperature": 300.0, "parameter": {"name": "F_sat", "value": 1e5}}
    )
    with pytest.raises(
        ValueError,
        match="F_sat, the saturation field of the trap-assisted tunneling term, "
        "which was removed with that term",
    ):
        create_parameter(detector, DEVICE, REGION)


def test_the_gas_region_of_the_weighting_field_takes_no_parameter_of_the_device_file(device) -> None:
    device("gas")
    # The weighting field solves the device with gas in place of its material,
    # and gas has no taun: the device file's parameter is left out there.
    create_parameter(
        SimpleNamespace(material="SiC", device_dict={"temperature": 300.0, "parameter": {"name": "taun", "value": 5e-6}}),
        DEVICE,
        REGION,
    )

    assert "taun" not in devsim.get_parameter_list(device=DEVICE, region=REGION)

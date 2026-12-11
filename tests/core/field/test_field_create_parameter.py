"""A device file's `parameter` sets a parameter its region already has, and a
name the region lacks is refused. The gas region of the weighting field takes
none of it."""

from __future__ import annotations

from types import SimpleNamespace

import devsim
import pytest

from raser.core.field import solver_section
from raser.core.field.create_parameter import create_parameter

pytestmark = pytest.mark.devsim

DEVICE, REGION = "parameter", "bulk"
LENGTH = 1e-4  # cm
STEP = 1e-5  # cm, ten edges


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


def test_a_device_file_sets_a_parameter_its_region_has(device) -> None:
    # F_sat, the saturation field of the trap-assisted tunneling, is a
    # parameter of 4H-SiC.
    device("SiliconCarbide")
    create_parameter(
        SimpleNamespace(device_dict={"temperature": 300.0, "parameter": {"name": "F_sat", "value": 2e5}}),
        DEVICE,
        REGION,
    )

    assert devsim.get_parameter(device=DEVICE, region=REGION, name="F_sat") == pytest.approx(2e5, rel=1e-12, abs=0)


def test_a_device_file_names_a_parameter_its_region_lacks(device) -> None:
    # mu_n is no region parameter: the mobility is the material's model.
    device("Silicon")
    with pytest.raises(ValueError, match="does not have"):
        create_parameter(
            SimpleNamespace(device_dict={"temperature": 300.0, "parameter": {"name": "mu_n", "value": 1350}}),
            DEVICE,
            REGION,
        )


def test_the_gas_region_of_the_weighting_field_takes_no_parameter_of_the_device_file(device) -> None:
    device("gas")
    # The weighting field solves the device with gas in place of its material,
    # and gas has no F_sat: the device file's parameter is left out there.
    create_parameter(
        SimpleNamespace(material="SiC", device_dict={"temperature": 300.0, "parameter": {"name": "F_sat", "value": 2e5}}),
        DEVICE,
        REGION,
    )

    assert "F_sat" not in devsim.get_parameter_list(device=DEVICE, region=REGION)


def test_sic_f_sat_is_accepted_within_a2_bound_and_rejected_above_it(device) -> None:
    device("SiliconCarbide")
    create_parameter(
        SimpleNamespace(device_dict={"temperature": 300.0, "parameter": {"name": "F_sat", "value": 1e5}}),
        DEVICE,
        REGION,
    )
    assert devsim.get_parameter(device=DEVICE, region=REGION, name="F_sat") == pytest.approx(1e5, rel=1e-12, abs=0)

    with pytest.raises(ValueError, match=r"1e\+07.*2\.57555"):
        create_parameter(
            SimpleNamespace(device_dict={"temperature": 300.0, "parameter": {"name": "F_sat", "value": 1e7}}),
            DEVICE,
            REGION,
        )

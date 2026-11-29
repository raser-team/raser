from __future__ import annotations

import copy
import types
from typing import Any

import devsim
import pytest

from raser.core.field.create_mesh import DevsimMesh
from raser.core.field.hemt_material_params import _hemt_ambacher_values
from raser.core.field.hemt_material_params import _hemt_nc
from raser.core.field.hemt_material_params import initialize_hemt_materials

Q = 1.602176634e-19


def test_a_barrier_of_pure_gallium_nitride_has_no_polarization_charge() -> None:
    values = _hemt_ambacher_values(0.0, pseudomorphic=True, ga_face=True)

    assert values["SigmaPol_C_m2"] == pytest.approx(0.0, abs=1e-15)


def test_the_barrier_of_24_percent_aluminium_carries_the_ambacher_sheet_charge() -> None:
    values = _hemt_ambacher_values(0.24, pseudomorphic=True, ga_face=True)

    # Ambacher et al., J. Appl. Phys. 87, 334 (2000), interpolating in x:
    # a = 3.189 - 0.077x angstrom, e31 = -0.49 - 0.11x and e33 = 0.73 + 0.73x
    # C/m^2, C13 = 103 + 5x and C33 = 405 - 32x GPa, Psp = -0.029 - 0.052x
    # C/m^2.  Evaluating them directly gives 1.32740e13 cm^-2.
    assert values["SigmaPol_C_m2"] / Q / 1e4 == pytest.approx(1.32740e13, rel=1e-3, abs=0)
    assert values["SigmaPol_C_cm2"] == pytest.approx(
        values["SigmaPol_C_m2"] * 1e-4, rel=1e-12, abs=0
    )


def test_a_relaxed_barrier_keeps_only_its_spontaneous_polarization() -> None:
    values = _hemt_ambacher_values(0.24, pseudomorphic=False, ga_face=True)

    assert values["SigmaPol_C_m2"] == pytest.approx(0.052 * 0.24, rel=1e-12, abs=0)
    assert values["Ppz_AlGaN_C_m2"] == pytest.approx(0.0, abs=0)


def test_the_nitrogen_face_reverses_the_sign_of_the_sheet_charge() -> None:
    gallium_face = _hemt_ambacher_values(0.24, pseudomorphic=True, ga_face=True)
    nitrogen_face = _hemt_ambacher_values(0.24, pseudomorphic=True, ga_face=False)

    assert nitrogen_face["SigmaPol_C_m2"] == pytest.approx(
        -gallium_face["SigmaPol_C_m2"], rel=1e-12, abs=0
    )


def test_the_gallium_nitride_conduction_band_holds_the_free_mass_density_of_states_scaled_by_0_22() -> None:
    # 2.5e19 cm^-3 is the free electron mass value at 300 K; the GaN electron
    # mass is 0.22 m0, so Nc scales by 0.22**1.5.
    assert _hemt_nc(300.0) == pytest.approx(2.5e19 * 0.22**1.5, rel=1e-2, abs=0)


_HEMT_SETTINGS: dict[str, Any] = {
    "temperature": 300.0,
    "hemt_physics": {
        "transport_model": "drift_diffusion_v1",
        "al_mole_fraction": 0.24,
        "pseudomorphic_barrier": True,
        "ga_face": True,
        "polarization_parameter_set": "ambacher_1999",
        "band_parameter_set": "ambacher_1999",
    },
}


def _no_devsim_setup(*args, **kwargs):
    raise AssertionError("settings are checked before any devsim model is built")


def _initialize(settings: dict) -> None:
    detector = types.SimpleNamespace(device_dict=settings)
    initialize_hemt_materials(detector, "unused", _no_devsim_setup, _no_devsim_setup)


def test_hemt_initialization_refuses_settings_without_a_polarization_parameter_set() -> None:
    settings = copy.deepcopy(_HEMT_SETTINGS)
    del settings["hemt_physics"]["polarization_parameter_set"]

    with pytest.raises(KeyError, match="polarization_parameter_set"):
        _initialize(settings)


def test_hemt_initialization_refuses_a_ga_face_flag_that_is_not_a_boolean() -> None:
    settings = copy.deepcopy(_HEMT_SETTINGS)
    settings["hemt_physics"]["ga_face"] = "false"

    with pytest.raises(TypeError, match="ga_face"):
        _initialize(settings)


def test_hemt_initialization_refuses_the_ibbetson_option_at_another_aluminium_fraction() -> None:
    settings = copy.deepcopy(_HEMT_SETTINGS)
    settings["hemt_physics"]["band_parameter_set"] = "ibbetson_2000_x034"
    settings["hemt_physics"]["al_mole_fraction"] = 0.30

    with pytest.raises(ValueError, match="x=0.34"):
        _initialize(settings)


def _barrier_on_buffer(device: str) -> None:
    devsim.create_1d_mesh(mesh=device)
    devsim.add_1d_mesh_line(mesh=device, pos=0.0, ps=1e-7, tag="gate")
    devsim.add_1d_mesh_line(mesh=device, pos=1e-6, ps=1e-7, tag="junction")
    devsim.add_1d_mesh_line(mesh=device, pos=3e-6, ps=1e-7, tag="drain")
    devsim.add_1d_contact(mesh=device, name="gate", tag="gate", material="metal")
    devsim.add_1d_contact(mesh=device, name="drain", tag="drain", material="metal")
    devsim.add_1d_region(
        mesh=device, material="AlGaN", region="AlGaN_barrier", tag1="gate", tag2="junction"
    )
    devsim.add_1d_region(
        mesh=device, material="GaN", region="GaN_buffer", tag1="junction", tag2="drain"
    )
    devsim.add_1d_interface(mesh=device, tag="junction", name="heterojunction")
    devsim.finalize_mesh(mesh=device)
    devsim.create_device(mesh=device, device=device)


def _hemt_mesh(device: str, doping: dict) -> types.SimpleNamespace:
    return types.SimpleNamespace(
        device=device,
        device_dict={
            "hemt_physics": {"transport_model": "drift_diffusion_v1"},
            "doping": doping,
        },
        solve_paras={},
    )


@pytest.mark.devsim
def test_hemt_doping_refuses_a_region_doping_key_that_is_not_acceptors_or_donors() -> None:
    _barrier_on_buffer("stray_key")
    fake = _hemt_mesh(
        "stray_key",
        {"Acceptors": "0", "Donors": "0", "by_region": {"AlGaN_barrier": {"Donor": "0"}}},
    )

    with pytest.raises(ValueError, match="Donor"):
        DevsimMesh.setDoping(fake)

    devsim.delete_device(device="stray_key")
    devsim.delete_mesh(mesh="stray_key")


@pytest.mark.devsim
def test_each_hemt_region_reads_its_own_donors_over_the_device_wide_value() -> None:
    _barrier_on_buffer("region_donors")
    fake = _hemt_mesh(
        "region_donors",
        {
            "Acceptors": "0",
            "Donors": "1e16",
            "by_region": {"GaN_buffer": {"Donors": "1e15"}},
        },
    )

    DevsimMesh.setDoping(fake)

    buffer = devsim.get_node_model_values(
        device="region_donors", region="GaN_buffer", name="Donors"
    )
    barrier = devsim.get_node_model_values(
        device="region_donors", region="AlGaN_barrier", name="Donors"
    )
    assert buffer == pytest.approx([1e15] * len(buffer), rel=1e-12, abs=0)
    assert barrier == pytest.approx([1e16] * len(barrier), rel=1e-12, abs=0)

    devsim.delete_device(device="region_donors")
    devsim.delete_mesh(mesh="region_donors")

from __future__ import annotations

import types
from typing import Any

import pytest

from raser.core.model.hemt_material_params import _hemt_nc
from raser.core.model.hemt_material_params import resolve_hemt_material_values

Q = 1.602176634e-19
KB = 1.380649e-23
EPS0 = 8.8541878128e-14


def _validate_hemt_doping(doping: dict) -> None:
    # create_mesh imports devsim at module scope, so this is a devsim test.
    from raser.core.field.create_mesh import validate_hemt_doping

    validate_hemt_doping(doping)


@pytest.mark.devsim
def test_a_hemt_doping_key_other_than_the_five_is_refused() -> None:
    with pytest.raises(ValueError, match="donors_ir"):
        _validate_hemt_doping({"Acceptors": "0", "Donors": "1e15", "donors_ir": "0"})


@pytest.mark.devsim
def test_a_null_or_boolean_hemt_doping_value_is_refused() -> None:
    for value in (None, True, False):
        with pytest.raises(TypeError):
            _validate_hemt_doping({"Acceptors": "0", "Donors": value})
        with pytest.raises(TypeError):
            _validate_hemt_doping({"by_region": {"GaN_buffer": {"Donors": value}}})


@pytest.mark.devsim
def test_non_zero_irradiation_doping_is_refused_for_drift_diffusion() -> None:
    for key in ("Acceptors_ir", "Donors_ir"):
        with pytest.raises(NotImplementedError, match="irradiation doping"):
            _validate_hemt_doping({key: "1e14"})
        with pytest.raises(NotImplementedError, match="irradiation doping"):
            _validate_hemt_doping({"by_region": {"GaN_buffer": {key: 1e14}}})
        with pytest.raises(NotImplementedError, match="irradiation doping"):
            _validate_hemt_doping({key: "1e14 - 1e14"})


@pytest.mark.devsim
def test_zero_irradiation_doping_is_accepted() -> None:
    _validate_hemt_doping(
        {
            "Acceptors": "0",
            "Donors": "1e15",
            "Donors_ir": "0",
            "by_region": {"GaN_buffer": {"Acceptors_ir": 0.0}},
        }
    )


def _barrier_on_buffer(device: str) -> None:
    import devsim

    devsim.create_1d_mesh(mesh=device)
    devsim.add_1d_mesh_line(mesh=device, pos=0.0, ps=1e-7, tag="gate")
    devsim.add_1d_mesh_line(mesh=device, pos=1e-6, ps=1e-7, tag="junction")
    devsim.add_1d_mesh_line(mesh=device, pos=3e-6, ps=1e-7, tag="drain")
    devsim.add_1d_contact(mesh=device, name="gate", tag="gate", material="metal")
    devsim.add_1d_contact(mesh=device, name="drain", tag="drain", material="metal")
    devsim.add_1d_region(
        mesh=device,
        material="AlGaN",
        region="AlGaN_barrier",
        tag1="gate",
        tag2="junction",
    )
    devsim.add_1d_region(
        mesh=device, material="GaN", region="GaN_buffer", tag1="junction", tag2="drain"
    )
    devsim.add_1d_interface(mesh=device, tag="junction", name="heterojunction")
    devsim.finalize_mesh(mesh=device)
    devsim.create_device(mesh=device, device=device)


def _drop(device: str) -> None:
    import devsim

    if device in devsim.get_device_list():
        devsim.delete_device(device=device)
    if device in devsim.get_mesh_list():
        devsim.delete_mesh(mesh=device)


def _hemt_mesh(device: str, doping: dict) -> types.SimpleNamespace:
    from raser.core.field.create_mesh import DevsimMesh

    fake = types.SimpleNamespace(
        device=device,
        device_dict={
            "hemt_physics": {"transport_model": "drift_diffusion_v1"},
            "doping": doping,
        },
        solve_paras={},
    )
    fake.setDoping = types.MethodType(DevsimMesh.setDoping, fake)
    return fake


@pytest.mark.devsim
def test_hemt_doping_refuses_a_region_doping_key_that_is_not_acceptors_or_donors() -> (
    None
):
    _barrier_on_buffer("stray_key")
    try:
        fake = _hemt_mesh(
            "stray_key",
            {
                "Acceptors": "0",
                "Donors": "0",
                "by_region": {"AlGaN_barrier": {"Donor": "0"}},
            },
        )

        with pytest.raises(ValueError, match="Donor"):
            fake.setDoping()
    finally:
        _drop("stray_key")


@pytest.mark.devsim
def test_each_hemt_region_reads_its_own_donors_and_acceptors_over_the_device_wide_value() -> (
    None
):
    import devsim

    _barrier_on_buffer("region_donors")
    try:
        fake = _hemt_mesh(
            "region_donors",
            {
                "Acceptors": "0",
                "Donors": "1e16",
                "by_region": {"GaN_buffer": {"Donors": "1e15", "Acceptors": "2e14"}},
            },
        )

        fake.setDoping()

        buffer = devsim.get_node_model_values(
            device="region_donors", region="GaN_buffer", name="Donors"
        )
        barrier = devsim.get_node_model_values(
            device="region_donors", region="AlGaN_barrier", name="Donors"
        )
        buffer_acc = devsim.get_node_model_values(
            device="region_donors", region="GaN_buffer", name="Acceptors"
        )
        barrier_acc = devsim.get_node_model_values(
            device="region_donors", region="AlGaN_barrier", name="Acceptors"
        )
        assert buffer == pytest.approx([1e15] * len(buffer), rel=1e-12, abs=0)
        assert barrier == pytest.approx([1e16] * len(barrier), rel=1e-12, abs=0)
        assert buffer_acc == pytest.approx([2e14] * len(buffer_acc), rel=1e-12, abs=0)
        assert barrier_acc == pytest.approx([0.0] * len(barrier_acc), rel=0, abs=0)
    finally:
        _drop("region_donors")


def _material_settings(pol: str, band: str) -> dict:
    return {
        "temperature": 300.0,
        "hemt_physics": {
            "transport_model": "drift_diffusion_v1",
            "al_mole_fraction": 0.24,
            "pseudomorphic_barrier": True,
            "ga_face": True,
            "polarization_parameter_set": pol,
            "band_parameter_set": band,
        },
    }


@pytest.mark.devsim
@pytest.mark.parametrize(
    ("pol", "band"),
    [("ambacher_1999", "ambacher_1999"), ("lee_2002", "lee_2002")],
)
def test_hemt_materials_write_every_region_parameter_with_the_2018_si_constants(
    pol: str, band: str
) -> None:
    import devsim

    from raser.core.field.create_parameter import create_parameter

    device = f"hemt_materials_{pol}"
    _barrier_on_buffer(device)
    try:
        settings = _material_settings(pol, band)
        temperature, values = resolve_hemt_material_values(settings)
        detector = types.SimpleNamespace(
            device_dict={**settings, "U_const": 0},
            device=device,
        )
        create_parameter(detector, device, device)

        expected_material = {"AlGaN_barrier": "AlGaN", "GaN_buffer": "GaN"}
        for region, material in expected_material.items():

            def parameter(name: str) -> float:
                return float(
                    devsim.get_parameter(device=device, region=region, name=name)
                )

            is_algan = material == "AlGaN"
            eps = values["eps_AlGaN"] if is_algan else values["eps_GaN"]
            eg = values["Eg_AlGaN_eV"] if is_algan else values["Eg_GaN_eV"]
            nc = _hemt_nc(temperature)
            if is_algan and "ElectronMassAlGaN_m0" in values:
                nc *= (values["ElectronMassAlGaN_m0"] / 0.22) ** 1.5

            assert parameter("T") == pytest.approx(300.0, rel=0, abs=0)
            assert parameter("eps") == pytest.approx(eps, rel=1e-15, abs=0)
            assert parameter("Permittivity") == pytest.approx(
                eps * EPS0, rel=1e-15, abs=0
            )
            assert parameter("ElectronCharge") == pytest.approx(Q, rel=1e-15, abs=0)
            assert parameter("k") == pytest.approx(KB, rel=1e-15, abs=0)
            assert parameter("eps_0") == pytest.approx(EPS0, rel=1e-15, abs=0)
            assert parameter("Permittivity") / parameter("eps") == pytest.approx(
                parameter("eps_0"), rel=1e-15, abs=0
            )
            assert parameter("k_T") / parameter("T") == pytest.approx(
                parameter("k"), rel=1e-15, abs=0
            )
            assert parameter("Volt_thermal") == pytest.approx(
                parameter("k_T") / parameter("ElectronCharge"), rel=1e-15, abs=0
            )
            assert parameter("N_c") == pytest.approx(nc, rel=1e-12, abs=0)
            assert parameter("N_v") == pytest.approx(4.6e19, rel=0, abs=0)
            assert parameter("E_g_eV") == pytest.approx(eg, rel=1e-15, abs=0)
            assert parameter("E_g") == pytest.approx(eg * Q, rel=1e-15, abs=0)
            assert parameter("EcOffset_eV") == pytest.approx(
                values["DeltaEc_eV"] if is_algan else 0.0, rel=1e-15, abs=0
            )
            assert parameter("AlMoleFraction") == pytest.approx(
                values["x"] if is_algan else 0.0, rel=1e-15, abs=0
            )
            assert parameter("PolarizationSp_C_m2") == pytest.approx(
                values["Psp_AlGaN_C_m2"] if is_algan else values["Psp_GaN_C_m2"],
                rel=1e-15,
                abs=0,
            )
            assert parameter("PolarizationPz_C_m2") == pytest.approx(
                values["Ppz_AlGaN_C_m2"] if is_algan else 0.0, rel=1e-15, abs=0
            )
            assert parameter("SigmaPol_C_m2") == pytest.approx(
                values["SigmaPol_C_m2"], rel=1e-15, abs=0
            )
            assert parameter("SigmaPol_C_cm2") == pytest.approx(
                values["SigmaPol_C_cm2"], rel=1e-15, abs=0
            )
            assert parameter("SchottkyPhiBn_eV") == pytest.approx(
                0.84 + 1.3 * values["x"], rel=1e-15, abs=0
            )
    finally:
        _drop(device)


def _transport_device(**hemt_settings: Any) -> dict:
    hp = {
        "transport_model": "drift_diffusion_v1",
        "al_mole_fraction": 0.24,
        "pseudomorphic_barrier": True,
        "ga_face": True,
        "polarization_parameter_set": "ambacher_1999",
        "band_parameter_set": "ambacher_1999",
    }
    hp.update(hemt_settings)
    return {
        "temperature": 300.0,
        "hemt_physics": hp,
        "doping": {"Acceptors": "0", "Donors": "1e15"},
    }


def _run_transport(settings: dict, tmp_path, monkeypatch):
    from raser.core.field import hemt_solver_2d_transport_v1

    def forbidden_mesh(*args, **kwargs):
        raise AssertionError(
            "the mesh must not be built before the settings are checked"
        )

    monkeypatch.setattr(hemt_solver_2d_transport_v1, "DevsimMesh", forbidden_mesh)
    detector = types.SimpleNamespace(
        device_dict=settings,
        device="AlGaN_GaN_HEMT_TRANSPORT_V1",
        dimension=2,
        temperature=settings["temperature"],
    )
    return hemt_solver_2d_transport_v1.run_hemt_transport(
        detector,
        {
            "cv": None,
            "wf": False,
            "noise": False,
            "bias": None,
            "_field_directory": str(tmp_path),
        },
        {},
    )


@pytest.mark.devsim
def test_the_transport_entry_refuses_a_non_boolean_ga_face_before_building_the_mesh(
    tmp_path, monkeypatch
) -> None:
    for value in (0, "", None, "false"):
        with pytest.raises(TypeError, match="ga_face"):
            _run_transport(_transport_device(ga_face=value), tmp_path, monkeypatch)


@pytest.mark.devsim
def test_the_transport_entry_refuses_a_missing_ga_face_before_building_the_mesh(
    tmp_path, monkeypatch
) -> None:
    settings = _transport_device()
    del settings["hemt_physics"]["ga_face"]

    with pytest.raises(KeyError, match="ga_face"):
        _run_transport(settings, tmp_path, monkeypatch)


@pytest.mark.devsim
def test_the_transport_entry_refuses_a_non_gallium_face_or_relaxed_barrier(
    tmp_path, monkeypatch
) -> None:
    with pytest.raises(NotImplementedError, match="Ga-face pseudomorphic"):
        _run_transport(_transport_device(ga_face=False), tmp_path, monkeypatch)
    with pytest.raises(NotImplementedError, match="Ga-face pseudomorphic"):
        _run_transport(
            _transport_device(pseudomorphic_barrier=False), tmp_path, monkeypatch
        )

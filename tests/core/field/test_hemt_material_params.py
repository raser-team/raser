from __future__ import annotations

import copy
import types
from typing import Any

import pytest

from raser.core.field.hemt_material_params import _hemt_ambacher_values
from raser.core.field.hemt_material_params import _hemt_literature_values
from raser.core.field.hemt_material_params import _hemt_nc
from raser.core.field.hemt_material_params import initialize_hemt_materials
from raser.core.field.hemt_material_params import resolve_hemt_material_values

Q = 1.602176634e-19
KB = 1.380649e-23
EPS0 = 8.8541878128e-14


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


def _values(x: float, **settings: Any) -> dict:
    cfg = {
        "polarization_parameter_set": "ambacher_1999",
        "band_parameter_set": "ambacher_1999",
        "pseudomorphic_barrier": True,
        "ga_face": True,
    }
    cfg.update(settings)
    values = _hemt_ambacher_values(x, cfg["pseudomorphic_barrier"], cfg["ga_face"])
    return _hemt_literature_values(values, cfg)


def test_the_lee_2002_set_has_its_own_polarization_permittivity_and_band_parameters() -> None:
    x = 0.24
    values = _values(x, polarization_parameter_set="lee_2002", band_parameter_set="lee_2002")

    # Lee 2002, ETRI Journal 24(4), Table 1.
    a0 = 3.189
    a1 = 3.189 - 0.077 * x
    strain = (a0 - a1) / a1
    e31 = -0.22 - 0.36 * x
    e33 = 0.44 + 1.11 * x
    c13 = 114.0 + 6.0 * x
    c33 = 209.0 + 186.0 * x
    ppz = 2 * strain * (e31 - e33 * c13 / c33)
    sigma = -0.029 - (-0.029 - 0.052 * x) - ppz

    assert values["SigmaPol_C_m2"] == pytest.approx(sigma, rel=1e-12, abs=0)
    assert values["SigmaPol_C_cm2"] == pytest.approx(sigma / 1e4, rel=1e-12, abs=0)
    assert values["eps_GaN"] == pytest.approx(10.0, rel=0, abs=0)
    assert values["eps_AlGaN"] == pytest.approx(10.0 - 1.5 * x, rel=0, abs=0)
    assert values["DeltaEc_eV"] == pytest.approx(0.7 * (2.12 * x + 0.6 * x * x), rel=1e-12, abs=0)
    assert values["Eg_AlGaN_eV"] == pytest.approx(3.42 + 2.12 * x + 0.6 * x * x, rel=1e-12, abs=0)
    assert values["ElectronMassAlGaN_m0"] == pytest.approx(0.22 + 0.11 * x, rel=1e-12, abs=0)
    # AlGaN Nc scales by (m*/0.22)**1.5 while GaN keeps 0.22 m0.
    assert _hemt_nc(300.0) * (values["ElectronMassAlGaN_m0"] / 0.22) ** 1.5 > _hemt_nc(300.0)


def test_the_ibbetson_sample_option_holds_its_published_offsets_at_x_0_34() -> None:
    values = _values(0.34, band_parameter_set="ibbetson_2000_x034")

    assert values["DeltaEc_eV"] == pytest.approx(0.69, rel=0, abs=0)
    assert values["Eg_AlGaN_eV"] == pytest.approx(4.3, rel=0, abs=0)
    # The sample option changes the band offsets only, not the Ambacher strain set.
    assert values["eps_GaN"] == pytest.approx(9.5, rel=0, abs=0)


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


def test_hemt_material_values_refuse_a_boolean_or_text_al_mole_fraction() -> None:
    for value in (True, False, "0.24"):
        settings = copy.deepcopy(_HEMT_SETTINGS)
        settings["hemt_physics"]["al_mole_fraction"] = value
        with pytest.raises(TypeError, match="al_mole_fraction"):
            resolve_hemt_material_values(settings)


def test_hemt_material_values_refuse_a_boolean_or_text_temperature() -> None:
    for value in (True, False, "300.0"):
        settings = copy.deepcopy(_HEMT_SETTINGS)
        settings["temperature"] = value
        with pytest.raises(TypeError, match="temperature"):
            resolve_hemt_material_values(settings)


def test_hemt_material_values_refuse_a_device_level_parameter_override() -> None:
    settings = copy.deepcopy(_HEMT_SETTINGS)
    settings["parameter"] = {"name": "mu_n", "value": 1350}

    with pytest.raises(NotImplementedError, match="parameter"):
        resolve_hemt_material_values(settings)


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
            _validate_hemt_doping(
                {"by_region": {"GaN_buffer": {"Donors": value}}}
            )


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
        mesh=device, material="AlGaN", region="AlGaN_barrier", tag1="gate", tag2="junction"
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
def test_hemt_doping_refuses_a_region_doping_key_that_is_not_acceptors_or_donors() -> None:
    _barrier_on_buffer("stray_key")
    try:
        fake = _hemt_mesh(
            "stray_key",
            {"Acceptors": "0", "Donors": "0", "by_region": {"AlGaN_barrier": {"Donor": "0"}}},
        )

        with pytest.raises(ValueError, match="Donor"):
            fake.setDoping()
    finally:
        _drop("stray_key")


@pytest.mark.devsim
def test_each_hemt_region_reads_its_own_donors_and_acceptors_over_the_device_wide_value() -> None:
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

    from raser.core.field.create_parameter import CreateGlobalConstant
    from raser.core.field.model_create import CreateNodeModel

    device = f"hemt_materials_{pol}"
    _barrier_on_buffer(device)
    try:
        settings = _material_settings(pol, band)
        temperature, values = resolve_hemt_material_values(settings)
        detector = types.SimpleNamespace(
            device_dict={**settings, "U_const": 0},
            device=device,
        )
        initialize_hemt_materials(detector, device, CreateGlobalConstant, CreateNodeModel)

        expected_material = {"AlGaN_barrier": "AlGaN", "GaN_buffer": "GaN"}
        for region, material in expected_material.items():
            def parameter(name: str) -> float:
                return float(devsim.get_parameter(device=device, region=region, name=name))

            is_algan = material == "AlGaN"
            eps = values["eps_AlGaN"] if is_algan else values["eps_GaN"]
            eg = values["Eg_AlGaN_eV"] if is_algan else values["Eg_GaN_eV"]
            nc = _hemt_nc(temperature)
            if is_algan and "ElectronMassAlGaN_m0" in values:
                nc *= (values["ElectronMassAlGaN_m0"] / 0.22) ** 1.5

            assert parameter("T") == pytest.approx(300.0, rel=0, abs=0)
            assert parameter("eps") == pytest.approx(eps, rel=1e-15, abs=0)
            assert parameter("Permittivity") == pytest.approx(eps * EPS0, rel=1e-15, abs=0)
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
        raise AssertionError("the mesh must not be built before the settings are checked")

    monkeypatch.setattr(hemt_solver_2d_transport_v1, "DevsimMesh", forbidden_mesh)
    detector = types.SimpleNamespace(
        device_dict=settings,
        device="AlGaN_GaN_HEMT_TRANSPORT_V1",
        dimension=2,
        temperature=settings["temperature"],
    )
    return hemt_solver_2d_transport_v1.run_hemt_transport(
        detector,
        {"cv": None, "wf": False, "noise": False, "bias": None, "_field_directory": str(tmp_path)},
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
        _run_transport(_transport_device(pseudomorphic_barrier=False), tmp_path, monkeypatch)

from __future__ import annotations

import copy
from typing import Any

import pytest

from raser.core.model.hemt_material_params import _hemt_ambacher_values
from raser.core.model.hemt_material_params import _hemt_literature_values
from raser.core.model.hemt_material_params import _hemt_nc
from raser.core.model.hemt_material_params import resolve_hemt_material_values

Q = 1.602176634e-19
KB = 1.380649e-23
EPS0 = 8.8541878128e-14


def test_a_barrier_of_pure_gallium_nitride_has_no_polarization_charge() -> None:
    values = _hemt_ambacher_values(0.0, pseudomorphic=True, ga_face=True)

    assert values["SigmaPol_C_m2"] == pytest.approx(0.0, abs=1e-15)


def test_the_barrier_of_24_percent_aluminium_carries_the_ambacher_sheet_charge() -> (
    None
):
    values = _hemt_ambacher_values(0.24, pseudomorphic=True, ga_face=True)

    # Ambacher et al., J. Appl. Phys. 87, 334 (2000), interpolating in x:
    # a = 3.189 - 0.077x angstrom, e31 = -0.49 - 0.11x and e33 = 0.73 + 0.73x
    # C/m^2, C13 = 103 + 5x and C33 = 405 - 32x GPa, Psp = -0.029 - 0.052x
    # C/m^2.  Evaluating them directly gives 1.32740e13 cm^-2.
    assert values["SigmaPol_C_m2"] / Q / 1e4 == pytest.approx(
        1.32740e13, rel=1e-3, abs=0
    )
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


def test_the_gallium_nitride_conduction_band_holds_the_free_mass_density_of_states_scaled_by_0_22() -> (
    None
):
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


def test_the_lee_2002_set_has_its_own_polarization_permittivity_and_band_parameters() -> (
    None
):
    x = 0.24
    values = _values(
        x, polarization_parameter_set="lee_2002", band_parameter_set="lee_2002"
    )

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
    assert values["DeltaEc_eV"] == pytest.approx(
        0.7 * (2.12 * x + 0.6 * x * x), rel=1e-12, abs=0
    )
    assert values["Eg_AlGaN_eV"] == pytest.approx(
        3.42 + 2.12 * x + 0.6 * x * x, rel=1e-12, abs=0
    )
    assert values["ElectronMassAlGaN_m0"] == pytest.approx(
        0.22 + 0.11 * x, rel=1e-12, abs=0
    )
    # AlGaN Nc scales by (m*/0.22)**1.5 while GaN keeps 0.22 m0.
    assert _hemt_nc(300.0) * (values["ElectronMassAlGaN_m0"] / 0.22) ** 1.5 > _hemt_nc(
        300.0
    )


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


def test_hemt_initialization_refuses_settings_without_a_polarization_parameter_set() -> (
    None
):
    settings = copy.deepcopy(_HEMT_SETTINGS)
    del settings["hemt_physics"]["polarization_parameter_set"]

    with pytest.raises(KeyError, match="polarization_parameter_set"):
        resolve_hemt_material_values(settings)


def test_hemt_initialization_refuses_a_ga_face_flag_that_is_not_a_boolean() -> None:
    settings = copy.deepcopy(_HEMT_SETTINGS)
    settings["hemt_physics"]["ga_face"] = "false"

    with pytest.raises(TypeError, match="ga_face"):
        resolve_hemt_material_values(settings)


def test_hemt_initialization_refuses_the_ibbetson_option_at_another_aluminium_fraction() -> (
    None
):
    settings = copy.deepcopy(_HEMT_SETTINGS)
    settings["hemt_physics"]["band_parameter_set"] = "ibbetson_2000_x034"
    settings["hemt_physics"]["al_mole_fraction"] = 0.30

    with pytest.raises(ValueError, match="x=0.34"):
        resolve_hemt_material_values(settings)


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

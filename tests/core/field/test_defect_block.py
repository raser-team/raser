"""The device input, the zero-bias ramp and the resulting space charge."""

import json
from math import exp
from pathlib import Path

import devsim
import numpy as np
import pytest

from raser.cli.raser import build_parser
from raser.core.current.trapping import Trapping
from raser.core.device.build_device import Detector, device_json
from raser.core.field import physics_irradiation, save_milestone, solver_section
from raser.core.field.reading import changed
from raser.core.model.constants import ELEMENTARY_CHARGE_C
from raser.stages import field

DIAMOND = "Su2020-Diamond"


def _level(**changes) -> dict:
    return {
        "name": "NitrogenDonor",
        "kind": "donor",
        "band_edge": "Ec",
        "energy_from_band_ev": 1.7,
        "density_cm3": 1e11,
        "sigma_n_cm2": 1e-15,
        "sigma_p_cm2": 1e-15,
        "reference": "Two-level functionality test only",
        **changes,
    }


def _device(name=DIAMOND, **changes) -> dict:
    block = {"irradiation_model": "custom", "levels": [_level()], **changes}
    return {**device_json(name), "defect": block}


def test_retired_block_is_refused_on_disk_and_in_a_record(tmp_path: Path) -> None:
    device = device_json("ITk-md8")
    assert device["defect"]["irradiation_model"] == "Schwandt"
    assert field._raw_bgn_name(device) == "Slotboom"
    device["irradiation"] = device.pop("defect")
    path = tmp_path / "device.json"
    path.write_text(json.dumps(device))
    with pytest.raises(ValueError, match="irradiation.*defect"):
        device_json(path)
    with pytest.raises(ValueError, match="irradiation.*defect"):
        Detector("ITk-md8", device)


def test_only_explicit_defects_enable_trapping_by_default() -> None:
    plain = Detector(DIAMOND)
    assert "defect" not in plain.device_dict
    assert not Trapping.from_device(plain).trap
    configured = Detector(DIAMOND, _device())
    assert configured.irradiation_flux == 0
    assert Trapping.from_device(configured).trap
    assert not Trapping.from_device(
        Detector(DIAMOND, {**_device(), "enable_trapping": False})
    ).trap


@pytest.mark.parametrize("block", [{}, {"comment": "no defects yet"}])
def test_empty_block_means_no_defects(tmp_path: Path, block) -> None:
    data = {**device_json(DIAMOND), "defect": block}
    path = tmp_path / "device.json"
    path.write_text(json.dumps(data))
    loaded = device_json(path)
    detector = Detector(path, data)
    assert "defect" not in loaded and "defect" not in detector.device_dict
    assert (detector.irradiation_model, detector.irradiation_flux) == (None, 0)
    assert not Trapping.from_device(detector).trap


@pytest.mark.parametrize(
    "block,match",
    [
        (None, "object"),
        ({"irradiation_model": "custom"}, "levels"),
        ({"irradiation_model": "custom", "levels": []}, "levels"),
        ({"irradiation_model": "custom", "levels": [_level(), _level()]}, "duplicates"),
        (
            {"irradiation_model": "custom", "levels": [_level()], "density_scale": 0},
            "density_scale",
        ),
        (
            {
                "irradiation_model": "custom",
                "levels": [_level()],
                "density_scale": float("inf"),
            },
            "density_scale",
        ),
        ({"irradiation_model": "custom", "levels": [_level()], "scale": 1}, "scale"),
        (
            {
                "irradiation_model": "custom",
                "levels": [_level()],
                "irradiation_flux": -1,
            },
            "irradiation_flux",
        ),
        ({"irradiation_model": "custom", "levels": [{}]}, "density_cm3"),
        ({"irradiation_model": "custom", "levels": [None]}, "object"),
    ],
)
def test_bad_block_is_refused(block, match) -> None:
    with pytest.raises(ValueError, match=match):
        Detector(DIAMOND, {**device_json(DIAMOND), "defect": block})


@pytest.mark.parametrize(
    "key,value",
    [
        ("kind", "neutral"),
        ("band_edge", "Ei"),
        ("energy_from_band_ev", 0),
        ("energy_from_band_ev", 6.0),
        ("density_cm3", -1),
        ("density_cm3", True),
        ("density_cm3", float("nan")),
        ("sigma_n_cm2", -1e-15),
        ("sigma_p_cm2", -1e-15),
        ("g_int_cm1", -1),
        ("reference", 1),
        ("name", "a-b"),
        ("density_cm2", 1),
    ],
)
def test_bad_level_identifies_the_entry_and_key(key, value) -> None:
    with pytest.raises(ValueError, match=rf"defect\.levels\[0\].*{key}"):
        Detector(DIAMOND, _device(levels=[_level(**{key: value})]))


@pytest.mark.parametrize(
    "name,host",
    [("HPK-Si-PiN", "Silicon"), ("NJU-PiN", "SiliconCarbide"), (DIAMOND, "Diamond")],
)
@pytest.mark.parametrize("model", ["Perugia", "Schwandt", "CommonDefect"])
def test_material_is_checked_at_load_and_again_on_the_mesh(
    monkeypatch, name, host, model
) -> None:
    monkeypatch.setattr(devsim, "get_material", lambda **kw: host)
    device = _device(name, levels=[_level(energy_from_band_ev=0.9)])
    assert Detector(name, device).irradiation_model == "custom"
    device["defect"] = {"irradiation_model": model, "irradiation_flux": 1e12}
    if (host == "Silicon" and model in ("Perugia", "Schwandt")) or (
        host == "SiliconCarbide" and model == "CommonDefect"
    ):
        assert Detector(name, device).irradiation_model == model
        assert physics_irradiation.irradiation_defects(name, name, model)
        device["defect"]["levels"] = [_level()]
        with pytest.raises(ValueError, match="levels"):
            Detector(name, device)
    else:
        with pytest.raises(ValueError, match=model):
            Detector(name, device)
        with pytest.raises(ValueError, match=host):
            physics_irradiation.irradiation_defects(name, name, model)


@pytest.fixture
def clean_mesh():
    solver_section._forget_devices()
    yield
    solver_section._forget_devices()


def _options(device, folder, flux=None) -> dict:
    return dict(
        target=device["det_name"],
        bias=300.0,
        cv=False,
        wf=False,
        _files={"device": device},
        _field_directory=folder,
        irradiation_flux=flux,
    )


@pytest.mark.devsim
def test_narrowed_gap_excludes_an_otherwise_valid_level(clean_mesh, tmp_path) -> None:
    device = _device("ITk-md8", levels=[_level(energy_from_band_ev=1.12)])
    device["bandgap_narrowing"] = "Slotboom"
    assert Detector("ITk-md8", device).bandgap_narrowing == "Slotboom"
    with pytest.raises(ValueError, match="effective band gap"):
        solver_section.build(_options(device, tmp_path), write=False)


@pytest.mark.devsim
@pytest.mark.parametrize(
    "scale,flux,target", [(1, None, 3e11), (100, 0, 1e13), (100, 2e11, 5e13)]
)
def test_override_and_scale_set_the_actual_density(
    clean_mesh, tmp_path, scale, flux, target
) -> None:
    device = _device(
        levels=[_level(g_int_cm1=2)], density_scale=scale, irradiation_flux=1e11
    )
    options = _options(device, tmp_path, flux)
    if flux is not None:
        args = build_parser().parse_args(["field", DIAMOND, "-irr", str(flux)])
        assert field._direct_settings(vars(args))["field.irradiation_flux"] == flux
    selected = field._settings({**options, "mode": "full"}, device)
    built = solver_section.build(options, write=False)
    assert selected["irradiation_flux"] == built.irradiation_flux
    assert device["defect"]["irradiation_flux"] == 1e11
    physics_irradiation.set_fluence(
        DIAMOND, DIAMOND, built.custom_defect, built.irradiation_flux
    )
    assert (
        devsim.get_parameter(
            device=DIAMOND, region=DIAMOND, name="N_t_irr_NitrogenDonor"
        )
        == target
    )
    device["defect"]["density_scale"] *= 2
    assert "defect" in changed(built.MyDetector.read, Detector(DIAMOND, device))


@pytest.mark.devsim
@pytest.mark.parametrize("block", [{}, {"comment": "no defects yet"}])
def test_empty_block_solves_without_defects(clean_mesh, tmp_path, block) -> None:
    device = {**device_json(DIAMOND), "defect": block}
    built = solver_section.build(_options(device, tmp_path), write=False)
    assert built.custom_defect is None and built.irradiation_flux == 0
    assert not built.irradiation and built.irradiation_model is None
    assert not any(
        name.startswith("N_t_irr")
        for name in devsim.get_parameter_list(device=DIAMOND, region=DIAMOND)
    )


def _check_rates(mesh, n, p, values) -> None:
    def param(name):
        return devsim.get_parameter(**mesh, name=name)

    kt = param("k_T") / ELEMENTARY_CHARGE_C
    gap = param("E_g") / ELEMENTARY_CHARGE_C
    empty = []
    filled = []
    for ec, ev in ((1.7, gap - 1.7), (gap - 0.9, 0.9)):
        n1 = param("N_c") * exp(-ec / kt)
        p1 = param("N_v") * exp(-ev / kt)
        total = n + p + n1 + p1
        empty.append(1e11 * (p + n1) / total)
        filled.append(1e11 * (n + p1) / total)
    np.testing.assert_allclose(values("TrappedHoles"), empty[0], rtol=1e-10)
    np.testing.assert_allclose(values("TrappedElectrons"), filled[1], rtol=1e-10)
    np.testing.assert_allclose(
        -values("PotentialNodeCharge") / ELEMENTARY_CHARGE_C,
        p - n + empty[0] - filled[1],
        rtol=1e-10,
        atol=1e-3,
    )
    np.testing.assert_allclose(values("TrappingRate_n"), 1e-8 * sum(empty), rtol=1e-10)
    np.testing.assert_allclose(values("TrappingRate_p"), 1e-8 * sum(filled), rtol=1e-10)


@pytest.mark.devsim
def test_two_levels_ramp_at_zero_and_set_bulk_rates_at_300_v(
    clean_mesh, monkeypatch, tmp_path
) -> None:
    acceptor = _level(
        name="NVHAcceptor", kind="acceptor", band_edge="Ev", energy_from_band_ev=0.9
    )
    device = _device(levels=[_level(), acceptor])
    mesh = {"device": DIAMOND, "region": DIAMOND}
    history: list[float] = []
    checked: list[float] = []
    solve = devsim.solve
    save = save_milestone.save_milestone

    def observe(**kwargs):
        result = solve(**kwargs)
        if "TrappedHoles" in devsim.get_node_model_list(**mesh) and not checked:
            history.append(devsim.get_parameter(**mesh, name="N_t_irr_NitrogenDonor"))
        return result

    def values(name):
        return np.asarray(devsim.get_node_model_values(**mesh, name=name))

    def check(**kwargs):
        if kwargs["v"] in (0, 300):
            _check_rates(mesh, values("Electrons"), values("Holes"), values)
            checked.append(kwargs["v"])
        return save(**kwargs)

    monkeypatch.setattr(devsim, "solve", observe)
    monkeypatch.setattr(save_milestone, "save_milestone", check)
    solver_section.main(_options(device, tmp_path))
    assert checked == [0, 300]
    assert history[0] == 0 and history[-1] == 1e11
    assert any(0 < density < 1e11 for density in history)
    assert history == sorted(history)

    # At thermal equilibrium n*p = ni**2, so the net SRH rate vanishes.
    ni = devsim.get_parameter(**mesh, name="n_i")
    for carrier in ("Electrons", "Holes"):
        devsim.set_node_values(**mesh, name=carrier, values=[ni] * len(values("x")))
    _check_rates(mesh, values("Electrons"), values("Holes"), values)
    np.testing.assert_allclose(values("U_r"), 0, atol=1e-52)

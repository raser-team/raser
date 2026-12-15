import json
from pathlib import Path

import pytest

from raser.core.device.build_device import Detector, device_json
from raser.core.field import physics_drift_diffusion, solver_section
from raser.core.field.reading import changed
from raser.core.model.constants import ELEMENTARY_CHARGE_C


def test_old_recombination_key_is_rejected_on_load_and_replay(tmp_path: Path) -> None:
    content = device_json("SICAR-1.4-PiN")
    content["U_const"] = -content.pop("G_const")
    path = tmp_path / "device.json"
    path.write_text(json.dumps(content))
    message = 'Replace "U_const" with "G_const" using the opposite sign'
    with pytest.raises(ValueError, match=message):
        device_json(path)
    with pytest.raises(ValueError, match=message):
        Detector(path, content)


def test_generation_map_ignores_notes_but_keeps_the_material_rate() -> None:
    name = "SICAR-1.4-PiN"
    settings = device_json(name)
    rate = settings["G_const"]
    settings["G_const"] = {"SiC": rate, "comment": "bulk generation"}
    device = Detector(name, settings)
    assert device.device_dict["G_const"] == {"SiC": rate}
    assert "comment" in settings["G_const"]


@pytest.mark.parametrize(
    "rate",
    [
        None,
        True,
        [],
        " ",
        10**400,
        float("inf"),
        "nan",
        {"Si": False},
        {"Si": {}},
        {"air": 1},
    ],
)
def test_invalid_generation_is_rejected(rate: object) -> None:
    with pytest.raises(ValueError, match="G_const"):
        Detector("HPK-Si-PiN", {**device_json("HPK-Si-PiN"), "G_const": rate})


@pytest.mark.devsim
def test_omitted_and_explicit_zero_give_the_same_field_record() -> None:
    name = "HPK-Si-PiN"
    settings = dict(target=name, bias=None, cv=False, irradiation_flux=None)
    read = solver_section.read_of(settings)["read"]
    assert read["keys"]["G_const"] == {"Si": 0}
    for rate in (0, {"Si": 0}):
        device = {**device_json(name), "G_const": rate}
        assert (
            solver_section.read_of({**settings, "_files": {"device": device}})["read"]
            == read
        )
        assert changed(read, Detector(name, device)) == []


@pytest.mark.devsim
def test_sic_generation_enters_only_the_carrier_equations() -> None:
    import devsim

    name = "SICAR-1.4-PiN"
    settings = dict(target=name, bias=-50, cv=False, irradiation_flux=None)
    for weighting in (False, True):
        try:
            built = solver_section.build({**settings, "wf": weighting}, write=False)
            region = dict(device=built.device, region=built.region)
            if weighting:
                assert devsim.get_material(**region) == "gas"
                assert "U_const" not in devsim.get_node_model_list(**region)
                assert "G_const" not in built.MyDetector.read["keys"]
            else:
                assert set(devsim.get_node_model_values(**region, name="U_const")) == {
                    -5e10
                }
                assert built.MyDetector.read["keys"]["G_const"] == {"SiC": 5e10}
                # At n = p = n_i the SRH rate vanishes, isolating the bulk source.
                for carrier in ("Electrons", "Holes"):
                    devsim.node_model(**region, name=carrier, equation="n_i")
                physics_drift_diffusion.CreateSRH(**region, irradiation_model=None)
                source = ELEMENTARY_CHARGE_C * 5e10
                assert {
                    name: set(devsim.get_node_model_values(**region, name=name))
                    for name in ("USRH", "ElectronGeneration", "HoleGeneration")
                } == {
                    "USRH": {0.0},
                    "ElectronGeneration": {source},
                    "HoleGeneration": {-source},
                }
        finally:
            solver_section._forget_devices()

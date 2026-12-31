from __future__ import annotations

import json
import os

import pytest

from raser.core.device.build_device import Detector
from raser.core.device.build_device import device_json
from raser.core.field import solver_section
from raser.core.field.reading import changed, noted
from raser.core.model.recombination import SRH_LIFETIME

pytestmark = pytest.mark.devsim


def _kwargs(device: str, **more) -> dict:
    return {
        "target": device,
        "cv": None,
        "wf": False,
        "irradiation_flux": None,
        "bias": None,
        **more,
    }


def test_what_a_solve_reads_is_known_before_it_solves_and_nothing_is_written(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.chdir(tmp_path)

    found = solver_section.read_of(_kwargs("HPK-Si-PiN"))

    assert found["axes"] == ["z"]
    # the doping and the bias the file gives are what the field is solved from
    assert "doping" in found["read"]["keys"]
    assert found["read"]["keys"]["bias"]["voltage"] == 200.0
    # so are the lifetimes of silicon, which the file does not give
    assert found["read"]["attributes"]["srh_lifetime"] == noted(SRH_LIFETIME["Si"])
    assert json.loads(json.dumps(found)) == found
    assert os.listdir(tmp_path) == []


def test_the_solver_settings_of_the_device_file_are_among_what_a_solve_reads(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    plain = device_json("HPK-Si-PiN")
    coarse = {**plain, "field": {"solver": {"saved_voltage_interval": 50.0}}}
    finer = {**plain, "field": {"solver": {"saved_voltage_interval": 25.0}}}

    without = solver_section.read_of(_kwargs("HPK-Si-PiN", _files={"device": plain}))["read"]
    with_coarse = solver_section.read_of(_kwargs("HPK-Si-PiN", _files={"device": coarse}))["read"]

    assert changed(without, Detector("HPK-Si-PiN", plain)) == []
    assert changed(without, Detector("HPK-Si-PiN", coarse)) == ["field"]
    assert changed(with_coarse, Detector("HPK-Si-PiN", coarse)) == []
    assert changed(with_coarse, Detector("HPK-Si-PiN", finer)) == ["field.solver"]


@pytest.mark.parametrize("legacy, carrier", [("taun", "tau_n"), ("taup", "tau_p")])
def test_equivalent_silicon_lifetime_inputs_share_a_field(
    tmp_path, monkeypatch, legacy, carrier
) -> None:
    monkeypatch.chdir(tmp_path)
    device = device_json("HPK-Si-PiN")
    old = {**device, "parameter": {"name": legacy, "value": 0.002}}
    new = {**device, "srh_lifetime": {carrier: 0.002}}
    reads = [
        solver_section.read_of(_kwargs("HPK-Si-PiN", _files={"device": d}))["read"]
        for d in (old, new)
    ]
    assert reads[0] == reads[1]
    for d in (old, new):
        assert changed(reads[0], Detector("HPK-Si-PiN", d)) == []
    assert changed(reads[0], Detector("HPK-Si-PiN", device)) == ["srh_lifetime"]
    other = {**new, "parameter": {"name": "T", "value": 290}}
    assert "parameter" in changed(reads[0], Detector("HPK-Si-PiN", other))


def test_the_read_of_a_device_covers_its_weighting_field_too(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    for_the_field = solver_section.build(_kwargs("ITk-Si-strip"), write=False).MyDetector.read
    solver_section._forget_devices()

    found = solver_section.read_of(_kwargs("ITk-Si-strip"))["read"]

    # one electrode listed for a row of them: its weighting field is solved on
    # a row of cells, whose width and depth the electric field does not read
    assert "l_z" not in for_the_field["attributes"]
    assert found["attributes"]["l_z"] == 305
    assert found["attributes"]["p_x"] == 75.5
    # the permittivity of the weighting field is that of the material
    assert found["attributes"]["material"] == "Si"


def test_a_solve_that_reads_more_than_its_build_is_an_error_that_names_what(
    tmp_path, monkeypatch
) -> None:
    built = solver_section.build

    def build_and_forget(kwargs, write=True):
        result = built(kwargs, write)
        # as if the build had not read the temperature
        del result.MyDetector.read["keys"]["temperature"]
        return result

    monkeypatch.setattr(solver_section, "build", build_and_forget)
    monkeypatch.setattr(
        solver_section.loop_section.loop_section,
        "initial_solver",
        lambda self, **arguments: None,
    )
    monkeypatch.setattr(
        solver_section.loop_section.loop_section, "loop_solver", lambda self, **arguments: None
    )
    monkeypatch.setattr(solver_section.save_milestone, "save_milestone", lambda **arguments: None)
    monkeypatch.setattr(solver_section.saved_point, "save_point", lambda *arguments: None)
    monkeypatch.setattr(solver_section.devsim, "write_devices", lambda **arguments: None)
    original = solver_section.mesh_axes

    def axes_and_a_late_read(my_d):
        my_d.device_dict["temperature"]
        return original(my_d)

    monkeypatch.setattr(solver_section, "mesh_axes", axes_and_a_late_read)

    with pytest.raises(RuntimeError, match=r"HPK-Si-PiN.*keys\.temperature"):
        solver_section.main(
            _kwargs("HPK-Si-PiN", bias=1.0, _field_directory=str(tmp_path / "field"))
        )
    solver_section._forget_devices()

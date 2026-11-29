from __future__ import annotations

import json
from pathlib import Path

import pytest

from raser.core.device.build_device import Detector
from raser.core.device.build_device import device_json
from raser.core.field.reading import Reading
from raser.core.field.solved import solved_field
from raser.core.field.solved import solved_undepleted


def _device(change=lambda content: None) -> Detector:
    content = device_json("HPK-Si-PiN")
    change(content)
    return Detector("HPK-Si-PiN", content)


def _field(folder: Path, flux=None, solved=None, read=True, mode="full") -> None:
    """A field folder as a solve of HPK-Si-PiN leaves it."""
    reading = Reading(_device())
    reading.det_name  # a solve reads the name of the device it builds
    reading.device_dict["doping"]["Donors"]
    record = {"options": {"irradiation_flux": flux, "mode": mode}, "files": {"device": device_json("HPK-Si-PiN")}}
    if read:
        record["read"] = reading.read
    record["solved"] = {"potential": [0.0, 100.0], "weighting": [0.0, 100.0]} if solved is None else solved
    folder.mkdir(parents=True, exist_ok=True)
    # the lifecycle writes the options in run.json, the solve what it read and solved in node.json
    core = {key: record.pop(key) for key in ("axes", "read", "solved") if key in record}
    (folder / "run.json").write_text(json.dumps(record))
    (folder / "node.json").write_text(json.dumps(core))


@pytest.fixture
def fields(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path))
    return tmp_path / "field"


def test_a_run_takes_the_field_at_its_flux_that_holds_its_bias(fields: Path) -> None:
    _field(fields)
    _field(fields / "irradiation_flux_1e+15", flux=1e15)

    assert solved_field(_device(), 100.0, 0, "full") == fields
    assert solved_field(_device(), 100.0, 1e15, "full") == fields / "irradiation_flux_1e+15"
    unrelated = _device(lambda content: content.update(capacitance_pF=9.9))
    assert solved_field(unrelated, 0.0, 0, "full") == fields


def test_a_field_that_does_not_serve_the_run_is_refused_with_what_is_missing(
    fields: Path,
) -> None:
    with pytest.raises(FileNotFoundError, match="no full field of HPK-Si-PiN"):
        solved_field(_device(), 100.0, 0, "full")

    _field(fields)
    with pytest.raises(FileNotFoundError, match=r"flux 1e\+15.*those solved: \[\(0.0, 'full'\)\]"):
        solved_field(_device(), 100.0, 1e15, "full")
    with pytest.raises(FileNotFoundError, match=r"not solved at 150.0 V.*\[0.0, 100.0\]"):
        solved_field(_device(), 150.0, 0, "full")
    other = _device(lambda content: content["doping"].update(Donors="1e18"))
    with pytest.raises(ValueError, match="another device .doping.Donors."):
        solved_field(other, 100.0, 0, "full")

    _field(fields, solved={"potential": [0.0, 100.0], "weighting": [0.0]})
    with pytest.raises(FileNotFoundError, match=r"no weighting field at 100.0 V.*\[0.0\]"):
        solved_field(_device(), 100.0, 0, "full")
    _field(fields, read=False)
    with pytest.raises(ValueError, match="nothing solved yet"):
        solved_field(_device(), 100.0, 0, "full")


def test_the_capacitance_of_a_field_is_its_specific_capacitance_times_the_area_factor(fields: Path) -> None:
    from raser.core.field.solved import solved_capacitance

    _field(fields, solved={"potential": [0.0, 100.0], "weighting": [100.0], "capacitance": [100.0]})
    point = {"voltage_V": 100.0, "specific_capacitance_pF": 210.0, "per": "cm^2", "area_factor": 0.0169}
    (fields / "100.0V.cv.json").write_text(json.dumps(point))

    assert solved_capacitance(fields, 100) == pytest.approx(3.549e-12)
    with pytest.raises(FileNotFoundError, match=r"no capacitance at 0.0 V.*\[100.0\].*raser field HPK-Si-PiN -cv 0.0"):
        solved_capacitance(fields, 0.0)


def test_a_run_takes_the_field_of_the_mode_it_asks_for(fields: Path) -> None:
    _field(fields)
    _field(fields / "mode_fast", mode="fast")

    assert solved_field(_device(), 100.0, 0, "full") == fields
    assert solved_field(_device(), 100.0, 0, "fast") == fields / "mode_fast"
    with pytest.raises(FileNotFoundError, match=r"no semi_fast field.*\(0.0, 'fast'\), \(0.0, 'full'\).*--mode semi_fast"):
        solved_field(_device(), 100.0, 0, "semi_fast")


def test_the_undepleted_bulk_of_a_field_is_taken_for_the_area_it_is_given(fields: Path) -> None:
    # 0.25 cm^2, not the area factor of the device file: the caller gives the area
    _field(fields, solved={"potential": [0.0, 100.0, 200.0], "undepleted": [100.0, 200.0]})
    area = 0.25
    assert area != device_json("HPK-Si-PiN")["area_factor"]
    (fields / "100.0V.undepleted.json").write_text(
        json.dumps({"undepleted_width_um": 20.0, "specific_resistance_ohm_cm2": 26.0, "specific_capacitance_pF": 527.0})
    )
    (fields / "200.0V.undepleted.json").write_text(
        json.dumps({"undepleted_width_um": 0.0, "specific_resistance_ohm_cm2": 0.0, "specific_capacitance_pF": None})
    )

    resistance, capacitance = solved_undepleted(fields, 100.0, area)
    assert resistance == pytest.approx(26.0 / area, rel=1e-12)
    assert capacitance == pytest.approx(527.0e-12 * area, rel=1e-12, abs=0)
    assert solved_undepleted(fields, 200.0, area) is None
    with pytest.raises(FileNotFoundError, match=r"no undepleted bulk at 50.0 V.*: solve it with `raser field HPK-Si-PiN -bias 50.0"):
        solved_undepleted(fields, 50.0, area)

from __future__ import annotations

import json
from pathlib import Path

import pytest

from raser.core.device.build_device import device_json
from raser.core.field.solved import solved_capacitance
from raser.core.field.solved import solved_undepleted


def _field(folder: Path, solved: dict[str, list[float]]) -> None:
    """Write the minimal node.json record of a solved HPK-Si-PiN field."""
    folder.mkdir(parents=True, exist_ok=True)
    record = {"read": {"attributes": {"det_name": "HPK-Si-PiN"}}, "solved": solved}
    (folder / "node.json").write_text(json.dumps(record))


def test_the_capacitance_of_a_field_is_its_specific_capacitance_times_the_area_factor(tmp_path: Path) -> None:
    fields = tmp_path / "field"
    _field(fields, solved={"potential": [0.0, 100.0], "weighting": [100.0], "capacitance": [100.0]})
    point = {"voltage_V": 100.0, "specific_capacitance_pF": 210.0, "per": "cm^2", "area_factor": 0.0169}
    (fields / "100.0V.cv.json").write_text(json.dumps(point))

    assert solved_capacitance(fields, 100) == pytest.approx(3.549e-12)
    with pytest.raises(FileNotFoundError, match=r"no capacitance at 0.0 V.*\[100.0\].*raser field HPK-Si-PiN -cv 0.0"):
        solved_capacitance(fields, 0.0)


def test_the_undepleted_bulk_of_a_field_is_taken_for_the_area_it_is_given(tmp_path: Path) -> None:
    # 0.25 cm^2, not the area factor of the device file: the caller gives the area
    fields = tmp_path / "field"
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

from __future__ import annotations

import json
from pathlib import Path

import pytest

from raser.core.device.build_device import device_json
from raser.core.field.assets import bias_file_name
from raser.core.field.solved import TCAD_TRAPPING_MODES
from raser.core.field.solved import solved_capacitance
from raser.core.field.solved import solved_undepleted
from raser.core.field.solved import validate_tcad_trapping_mode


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


@pytest.mark.parametrize(("written", "read"), [(-0.0, 0.0), (0.0, -0.0)])
def test_the_capacitance_at_zero_bias_is_found_whatever_the_sign_of_zero(
    tmp_path: Path, written: float, read: float
) -> None:
    # the writer of <V>V.cv.json and solved_capacitance share bias_file_name
    fields = tmp_path / "field"
    _field(fields, solved={"potential": [written], "capacitance": [written]})
    assert bias_file_name(written, ".cv.json") == "0.0V.cv.json"
    point = {"voltage_V": written, "specific_capacitance_pF": 1118.0, "per": "cm^2", "area_factor": 0.0169}
    (fields / bias_file_name(written, ".cv.json")).write_text(json.dumps(point))

    assert solved_capacitance(fields, read) == pytest.approx(1118.0e-12 * 0.0169, rel=1e-12)


def test_a_bias_other_than_zero_keeps_its_float_name() -> None:
    assert [bias_file_name(v, ".devsim") for v in (-0.0, 0, -2, -2.5, 100.0)] == [
        "0.0V.devsim", "0.0V.devsim", "-2.0V.devsim", "-2.5V.devsim", "100.0V.devsim"
    ]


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
    remedy = (
        r"give HPK-Si-PiN both undepleted_resistance_ohm and undepleted_capacitance_pF, "
        r"or make the field again in a fresh node: while this node holds the potential at "
        r"this bias, the original command does not make its undepleted bulk again \(it prints "
        r"already solved once every requested subtask is done; a TCAD node takes its original "
        r"import arguments\), so first move this folder out of field/nodes/ to keep it \(renamed "
        r"in place, it can still be matched as the old node\), "
        r"then run `raser field HPK-Si-PiN -bias 50.0` for a DEVSIM field, or import the "
        r"original TDR file again for a TCAD field"
    )
    with pytest.raises(FileNotFoundError, match=r"no undepleted bulk at 50.0 V.*: " + remedy):
        solved_undepleted(fields, 50.0, area)
    # recorded, but its file is gone: the same two ways, not a bare missing file
    (fields / "100.0V.undepleted.json").unlink()
    with pytest.raises(
        FileNotFoundError, match=r"records an undepleted bulk at 100.0 V, but 100.0V.undepleted.json is missing: " + remedy.replace("50.0", "100.0")
    ):
        solved_undepleted(fields, 100.0, area)


@pytest.mark.parametrize(("written", "read"), [(-0.0, 0.0), (0.0, -0.0)])
def test_the_undepleted_bulk_at_zero_bias_is_found_whatever_the_sign_of_zero(
    tmp_path: Path, written: float, read: float
) -> None:
    # the writers and solved_undepleted share bias_file_name, which names
    # either zero 0.0V: a bulk written at -0.0 V is read at 0.0 V and back
    fields = tmp_path / "field"
    _field(fields, solved={"potential": [written], "undepleted": [written]})
    assert bias_file_name(written, ".undepleted.json") == "0.0V.undepleted.json"
    (fields / bias_file_name(written, ".undepleted.json")).write_text(
        json.dumps({"undepleted_width_um": 20.0, "specific_resistance_ohm_cm2": 26.0, "specific_capacitance_pF": 527.0})
    )

    resistance, capacitance = solved_undepleted(fields, read, 0.25)
    assert resistance == pytest.approx(26.0 / 0.25, rel=1e-12)
    assert capacitance == pytest.approx(527.0e-12 * 0.25, rel=1e-12, abs=0)


def test_validate_tcad_trapping_mode_accepts_known_modes_and_refuses_others() -> None:
    assert TCAD_TRAPPING_MODES == ("tdr", "lifetime")
    assert validate_tcad_trapping_mode("tdr") == "tdr"
    assert validate_tcad_trapping_mode("lifetime") == "lifetime"
    with pytest.raises(
        ValueError,
        match=r"unsupported --tcad-trapping mode 'bad': choose 'tdr' or 'lifetime'",
    ):
        validate_tcad_trapping_mode("bad", option="--tcad-trapping")
    with pytest.raises(
        ValueError,
        match=r"unsupported TCAD trapping mode None: choose 'tdr' or 'lifetime'",
    ):
        validate_tcad_trapping_mode(None)  # type: ignore[arg-type]

from __future__ import annotations

import json
from pathlib import Path

import pytest

from raser.core.device.build_device import Detector
from raser.core.device.build_device import device_json


@pytest.fixture
def calorimeter_file(tmp_path: Path) -> Path:
    path = tmp_path / "calorimeter.json"
    path.write_text(
        json.dumps(
            {
                "det_name": "calorimeter",
                "material": "Si",
                "l_x": 1000.0,
                "l_y": 1000.0,
                "l_z": 20000.0,
                "direct_edep": True,
            }
        )
    )
    return path


def test_direct_edep_loads_without_bias_or_dimension(calorimeter_file: Path) -> None:
    device = Detector(calorimeter_file)

    assert device.direct_edep is True
    assert device.voltage is None
    assert device.dimension is None
    assert device.electrodes == "pad"
    assert device.read_ele_num == 1


@pytest.mark.parametrize("value", [False, 1, "true", None])
def test_direct_edep_accepts_only_true(calorimeter_file: Path, value: object) -> None:
    with pytest.raises(
        ValueError, match="direct_edep.*must be written as true"
    ) as error:
        Detector(
            calorimeter_file, {**device_json(calorimeter_file), "direct_edep": value}
        )

    assert repr(value) in str(error.value)


@pytest.mark.parametrize("layout", ["strip", "pixel"])
def test_direct_edep_accepts_only_pad(calorimeter_file: Path, layout: str) -> None:
    with pytest.raises(
        ValueError, match=f"direct_edep requires electrodes='pad', got '{layout}'"
    ):
        Detector(
            calorimeter_file, {**device_json(calorimeter_file), "electrodes": layout}
        )


@pytest.mark.parametrize("name", ["HPK-Si-PiN", "TAICHU3"])
def test_an_ordinary_device_keeps_its_bias_and_dimension(name: str) -> None:
    content = device_json(name)
    device = Detector(name, content)

    assert device.direct_edep is False
    assert device.voltage == float(content["bias"]["voltage"])
    assert device.dimension == content.get(
        "field_dimension", content["default_dimension"]
    )


def test_an_ordinary_device_still_requires_bias(calorimeter_file: Path) -> None:
    content = device_json(calorimeter_file)
    del content["direct_edep"]

    with pytest.raises(KeyError, match="bias"):
        Detector(calorimeter_file, content)

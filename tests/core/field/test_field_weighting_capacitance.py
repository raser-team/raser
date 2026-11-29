from __future__ import annotations

import json
import pickle
from pathlib import Path

import numpy as np
import pytest

from raser.core.device.build_device import device_file
from raser.core.field.assets import field_pickle_path

pytestmark = pytest.mark.devsim

BIAS = 300.0


def _kwargs(folder: Path) -> dict:
    content = json.loads(device_file("MIM-Diamond").read_text(encoding="utf-8"))
    return {
        "target": "MIM-Diamond", "cv": False, "wf": True, "noise": False, "irradiation_flux": None,
        "bias": BIAS, "_files": {"device": content}, "_field_directory": folder,
    }  # fmt: skip


def _nothing_conductive(folder: Path) -> None:
    """Conductive_300V.pkl and NetDoping_0V.pkl of a diamond with no conductive
    node and no doping, on the nodes of the mesh devsim holds."""
    import devsim

    places = np.column_stack(
        [
            devsim.get_node_model_values(
                device="MIM-Diamond", region="MIM-Diamond", name=axis
            )
            for axis in "xy"
        ]
    )
    for name, voltage in (("Conductive", BIAS), ("NetDoping", 0)):
        with open(field_pickle_path(folder, name, voltage), "wb") as stream:
            pickle.dump(
                {
                    "values": np.zeros(len(places)),
                    "points": places,
                    "metadata": {"voltage": voltage, "dimension": 2},
                },
                stream,
            )


def test_weighting_field_of_a_diamond_between_two_plates_stores_the_capacitance_of_the_plates(
    tmp_path: Path,
) -> None:
    # 0.5 mm of diamond, relative permittivity 5.7, under a plate 0.45 cm wide:
    # eps0 x 5.7 x 0.45 cm / 0.05 cm = 4.5422 pF per cm of the device
    from raser.core.field import solver_section

    try:
        solver_section.build(_kwargs(tmp_path), write=False)
        _nothing_conductive(tmp_path)
        solver_section._empty_devsim()
        solver_section.main(_kwargs(tmp_path))
    finally:
        solver_section._empty_devsim()

    stored = json.loads(
        field_pickle_path(tmp_path / "weightingfield" / "top", "Capacitance", BIAS)
        .with_suffix(".json")
        .read_text()
    )
    assert stored["unit"] == "F/cm"
    assert stored["total"] == pytest.approx(
        8.8541878e-14 * 5.7 * 0.45 / 0.05, rel=1e-3, abs=0
    )

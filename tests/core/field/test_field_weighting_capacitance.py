from __future__ import annotations

import json
import pickle
from pathlib import Path

import numpy as np
import pytest

from raser.core.device.build_device import device_file
from raser.core.field.assets import field_pickle_path

pytestmark = pytest.mark.devsim

BIAS = 200.0


def _kwargs(folder: Path) -> dict:
    content = json.loads(device_file("Su2020-Diamond").read_text(encoding="utf-8"))
    return {
        "target": "Su2020-Diamond", "cv": False, "wf": True, "noise": False, "irradiation_flux": None,
        "bias": BIAS, "_files": {"device": content}, "_field_directory": folder,
    }  # fmt: skip


def _nothing_conductive(folder: Path) -> None:
    """Conductive_200V.pkl and NetDoping_0V.pkl of a diamond with no conductive
    node and no doping, on the nodes of the mesh devsim holds."""
    import devsim

    places = np.column_stack(
        [
            devsim.get_node_model_values(
                device="Su2020-Diamond", region="Su2020-Diamond", name=axis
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
    # The finite contacts leave fringing fields in the 0.03 cm margins.
    # Compare to the measured numerical baseline and the infinite-plate bound.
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
    assert stored["total"] > 8.8541878e-14 * 5.7 * 0.4 / 0.03
    assert stored["total"] == pytest.approx(6.961076e-12, rel=1e-3, abs=0)


# Deliberate change: main solving and storing every electrode whatever the
# node holds (`has_potential`, `has_capacitance` left out): the files of the
# earlier solve are written over.
def test_weighting_field_of_a_node_that_lacks_the_capacitances_of_one_electrode_writes_that_file_alone(
    tmp_path: Path,
) -> None:
    from raser.core.field import solver_section

    kwargs = _kwargs(tmp_path)
    kwargs["_files"]["device"]["read_out_contact"].append(
        {"x_span": 0, "y_span": 0, "name": "bot"}
    )
    # as a solve left the node before the capacitances of top were written
    earlier = {
        "top/Potential_200V.pkl": pickle.dumps("the potential of top, solved earlier"),
        "bot/Potential_200V.pkl": pickle.dumps("the potential of bot, solved earlier"),
        "bot/Capacitance_200V.json": b'{"of": "bot", "total": "solved earlier"}',
    }
    for name, content in earlier.items():
        path = tmp_path / "weightingfield" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)

    try:
        solver_section.build(kwargs, write=False)
        _nothing_conductive(tmp_path)
        solver_section._empty_devsim()
        solver_section.main(kwargs)
    finally:
        solver_section._empty_devsim()

    for name, content in earlier.items():
        assert (tmp_path / "weightingfield" / name).read_bytes() == content
    stored = json.loads(
        (tmp_path / "weightingfield" / "top" / "Capacitance_200V.json").read_text()
    )
    assert stored["of"] == "top"
    assert stored["to"]["bot"] == pytest.approx(6.961076e-12, rel=1e-3, abs=0)
    assert not list(tmp_path.rglob("*.part"))

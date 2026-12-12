from __future__ import annotations

import json
import pickle
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from raser.core.field.devsim_field import DevsimField
from raser.stages import current

VOLTAGE = 57.0
DEPTH_UM = 50.0
WIDTH_UM = 420.0


def _taken(
    monkeypatch: pytest.MonkeyPatch, device_dict: dict, read_out_contact: list[dict]
) -> list[tuple[list[dict], dict[str, float], dict[str, int]]]:
    """The electrodes and geometry the stage hands to the field loader."""
    given: list[tuple[list[dict], dict[str, float], dict[str, int]]] = []

    def field(name, voltage, electrodes, *, pitch, electrode_counts, **kwargs):
        given.append((electrodes, pitch, electrode_counts))
        return "field"

    monkeypatch.setattr("raser.stages.current.devfield.DevsimField", field)
    monkeypatch.setattr("raser.stages.current.folder_of", lambda kwargs: "folder")
    device = SimpleNamespace(
        device="d", voltage=200.0, read_out_contact=read_out_contact, irradiation_flux=0.0,
        bound={}, device_dict=device_dict, l_x=300.0, l_y=100.0,
        p_x=20.0, p_y=100.0, x_ele_num=15, y_ele_num=1,
    )  # fmt: skip

    assert current.solved(device, {}) == "field"
    return given


def test_the_field_of_a_device_with_a_resistive_layer_is_the_one_of_the_contact_of_the_layer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    given = _taken(
        monkeypatch,
        {"resistive_layer": {"contact": "top"}},
        [{"name": "node", "x_span": 0}],
    )

    assert given == [([{"name": "top"}], {"x": 300.0, "y": 100.0}, {"x": 1, "y": 1})]


def test_the_field_of_a_device_without_one_is_the_one_of_its_readout_contacts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    listed = [{"name": "a"}, {"name": "b"}]

    assert _taken(monkeypatch, {}, listed) == [
        (listed, {"x": 20.0, "y": 100.0}, {"x": 15, "y": 1})
    ]


def _cross_section(folder: Path) -> None:
    """A 2D field of depth and x over the whole device [um]: the potential is
    2 V/um along the depth and the weighting potential the fraction of the
    depth the place is at."""
    depth = np.linspace(0.0, DEPTH_UM, 5)
    across = np.linspace(0.0, WIDTH_UM, 5)
    points = [[z * 1e-4, x * 1e-4] for z in depth for x in across]
    along_z = [z for z in depth for _ in across]
    for name, values in (
        ("Potential_57V.pkl", [2.0 * z for z in along_z]),
        ("NetDoping_0V.pkl", [1.0e12 for _ in points]),
        ("TrappingRate_p_57V.pkl", [0.0 for _ in points]),
        ("TrappingRate_n_57V.pkl", [0.0 for _ in points]),
        ("Conductive_57V.pkl", [0.0 for _ in points]),
        ("weightingfield/top/Potential_57V.pkl", [z / DEPTH_UM for z in along_z]),
    ):
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        stored = {
            "points": points,
            "values": values,
            "metadata": {"dimension": 2},
        }
        (folder / name).write_bytes(pickle.dumps(stored))
    (folder / "node.json").write_text(json.dumps({"axes": ["z", "x"]}))


def test_the_2d_field_of_a_resistive_layer_is_loaded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # a resistive layer on a row of three electrodes 120 um apart, whose field
    # is solved in the cross-section of the whole 420 um wide device
    _cross_section(tmp_path)
    monkeypatch.setattr("raser.stages.current.folder_of", lambda kwargs: tmp_path)
    device = SimpleNamespace(
        device="d", voltage=VOLTAGE, read_out_contact=[{"name": "node", "x_span": 0, "y_span": 0}],
        irradiation_flux=0.0, bound={"x": (0.0, WIDTH_UM), "y": (0.0, WIDTH_UM), "z": (0.0, DEPTH_UM)},
        device_dict={"resistive_layer": {"contact": "top"}},
        l_x=WIDTH_UM, l_y=WIDTH_UM, p_x=120.0, p_y=120.0, x_ele_num=3, y_ele_num=1,
    )  # fmt: skip

    field = current.solved(device, {})

    assert field.get_potential(0.0, 0.0, 30.0) == pytest.approx(60.0)
    assert field.get_w_p(0.0, 0.0, 30.0, 0) == pytest.approx(0.6)


def test_a_2d_field_of_a_resistive_layer_is_not_read_as_one_cell(
    tmp_path: Path,
) -> None:
    # with the pitch of the row, the weighting potential of the whole contact
    # spans 420 um where a single electrode has 120 um
    _cross_section(tmp_path)

    with pytest.raises(ValueError, match=r"spans 420 um along x.*should span 120 um"):
        DevsimField(
            "d",
            VOLTAGE,
            [{"name": "top"}],
            bounds={"x": (0.0, WIDTH_UM), "y": (0.0, WIDTH_UM), "z": (0.0, DEPTH_UM)},
            field_directory=tmp_path,
            pitch={"x": 120.0, "y": 120.0},
        )


def test_solved_does_not_forward_removed_field_set_or_flux_kwargs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen_kwargs: list[dict] = []

    def field(name, voltage, electrodes, **kwargs):
        seen_kwargs.append(kwargs)
        return "field"

    monkeypatch.setattr("raser.stages.current.devfield.DevsimField", field)
    monkeypatch.setattr("raser.stages.current.folder_of", lambda kwargs: "folder")
    device = SimpleNamespace(
        device="d", voltage=200.0, read_out_contact=[{"name": "top"}],
        bound={}, device_dict={}, l_x=300.0, l_y=100.0,
        p_x=20.0, p_y=100.0, x_ele_num=1, y_ele_num=1,
    )  # fmt: skip

    assert current.solved(device, {"irradiation_flux": 1e15}) == "field"
    assert len(seen_kwargs) == 1
    assert seen_kwargs[0]["field_directory"] == "folder"
    assert "irradiation_flux" not in seen_kwargs[0]
    assert "field_set" not in seen_kwargs[0]

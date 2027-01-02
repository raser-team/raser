"""The cross-section of a strip device as it is written, and what follows
from it: doping, mesh lines, layers."""

from __future__ import annotations

import copy

import numpy as np
import pytest

from raser.core.device import cross_section
from raser.core.device.build_device import Detector, device_json, validate_device_keys

PITCH = 75.5


def device(**changes) -> dict:
    raw = device_json("ATLAS18SS")
    for key in ("layout", "mesh", "doping", "defect"):
        del raw[key]
    raw |= {
        "l_x": 9 * PITCH, "l_y": 10000.0, "l_z": 305.0, "read_ele_num": 9, "temperature": 293.0,
        "cross_section": {
            "bulk": {"type": "p", "concentration_cm3": 3.2e12},
            "implants": [
                {"name": "strip", "type": "n", "concentration_cm3": 1e19,
                 "width_um": 16, "depth_um": 1, "electrode": "top"},
                {"name": "p_stop", "type": "p", "concentration_cm3": 4e16,
                 "width_um": 6, "centre_um": PITCH / 2, "depth_um": 1},
                {"name": "back", "side": "back", "type": "p", "concentration_cm3": 1e15,
                 "depth_um": 1, "electrode": "bot"},
            ],
            "front_layers": [
                {"name": "oxide", "material": "SiO2", "thickness_um": 1},
                {"name": "metal", "material": "Al", "thickness_um": 2, "width_um": 22, "electrode": "top"},
                {"name": "passivation", "material": "SiO2", "thickness_um": 0.5},
            ],
        },
    }  # fmt: skip
    raw["cross_section"] |= changes
    return raw


def concentration(expression: str, depth_um: float, across_um: float) -> float:
    return eval(
        expression,
        {"step": lambda v: float(v >= 0), "x": depth_um * 1e-4, "y": across_um * 1e-4},
    )


def test_the_doping_is_that_of_the_implants_where_they_are_drawn() -> None:
    doping = Detector("ATLAS18SS", device()).device_dict["doping"]
    middle = PITCH / 2
    for depth, across, donors, acceptors in (
        (0.5, middle, 1e19, 3.2e12),
        (0.5, middle + 7.9, 1e19, 3.2e12),
        (0.5, middle + 8.1, 0, 3.2e12),
        (1.1, middle, 0, 3.2e12),
        (0.5, 2.9, 0, 4e16 + 3.2e12),
        (0.5, PITCH - 2.9, 0, 4e16 + 3.2e12),
        (0.5, 3.1, 0, 3.2e12),
        (304.5, 20.0, 0, 1e15 + 3.2e12),
    ):
        assert concentration(doping["Donors"], depth, across) == donors
        assert concentration(doping["Acceptors"], depth, across) == pytest.approx(
            acceptors
        )


def test_the_mesh_has_a_line_at_every_edge_and_is_the_same_on_both_sides() -> None:
    mesh = Detector("ATLAS18SS", device()).device_dict["mesh"]["2D_mesh"]
    across = (
        np.array([line["pos"] for line in mesh["mesh_line"] if line["dir"] == "y"])
        * 1e4
    )
    for edge in (0, 3, 26.75, 29.75, 37.75, 45.75, 48.75, 72.5, PITCH):
        assert np.abs(across - edge).min() < 1e-9
    np.testing.assert_allclose(across + across[::-1], PITCH, rtol=0, atol=1e-10)
    assert mesh["symmetric_triangles"] is True
    top = next(contact for contact in mesh["contact"] if contact["name"] == "top")
    assert (top["yl"] * 1e4, top["yh"] * 1e4) == pytest.approx((29.75, 45.75))


def test_a_layer_beside_a_strip_is_of_the_next_one_that_covers_the_face() -> None:
    oxide, metal, passivation = cross_section.front_layers(device())
    assert (oxide.bottom, oxide.top, metal.top, passivation.top) == (0, 1, 3, 3.5)
    assert metal.fill == "SiO2"
    assert list(metal.material_at(np.array([26.7, 26.8, 48.7, 48.8]))) == [
        "SiO2",
        "Al",
        "Al",
        "SiO2",
    ]
    bare = device()
    del bare["cross_section"]["front_layers"][2]
    assert cross_section.front_layers(bare)[1].fill == "air"


def test_metal_on_a_dielectric_reads_out_its_implant_and_metal_on_silicon_joins_it() -> (
    None
):
    raw = device()
    assert cross_section.coupled_electrodes(raw) == {"top"}
    oxide = raw["cross_section"]["front_layers"].pop(0)
    assert cross_section.coupled_electrodes(raw) == set()
    # a second metal over the first is joined with it
    second = {**raw["cross_section"]["front_layers"][0], "name": "second"}
    raw["cross_section"]["front_layers"] += [oxide, second]
    assert cross_section.coupled_electrodes(raw) == set()


def test_metal_on_a_dielectric_is_that_of_a_row() -> None:
    raw = device()
    raw["read_ele_num"] = 1
    with pytest.raises(ValueError, match="a row of strips repeats, not top"):
        validate_device_keys(raw, "a")


def test_cross_section_defaults_to_the_file_name() -> None:
    raw = device()
    del raw["det_name"]
    detector = Detector("ATLAS18SS", raw)
    region = detector.device_dict["mesh"]["2D_mesh"]["region"][0]["region"]
    assert region == detector.det_name == "ATLAS18SS"


def test_an_edge_at_zero_uses_one_span_even_after_roundoff() -> None:
    raw = device()
    for entry in (
        raw["cross_section"]["implants"][0],
        raw["cross_section"]["front_layers"][1],
    ):
        entry.update(width_um=10.1, centre_um=-32.7)
    layers = cross_section.front_layers(raw)
    assert layers[1].spans == ((0.0, 10.1),)
    contact = validate_device_keys(raw, "strip")["mesh"]["2D_mesh"]["contact"][0]
    assert (contact["yl"], contact["yh"]) == pytest.approx((0, 10.1e-4))


@pytest.mark.parametrize("section", [None, {"implants": []}])
def test_a_cross_section_needs_implants(section: dict | None) -> None:
    raw = device()
    if section is not None:
        section["bulk"] = raw["cross_section"]["bulk"]
    raw["cross_section"] = section
    with pytest.raises(ValueError, match="cross_section"):
        validate_device_keys(raw, "strip")


def test_a_front_metal_needs_a_named_front_implant() -> None:
    raw = device()
    layers = raw["cross_section"]["front_layers"]
    layers.pop(0)
    layers[0]["electrode"] = "bot"
    with pytest.raises(ValueError, match="bot"):
        validate_device_keys(raw, "strip")
    layers.clear()
    raw["cross_section"]["implants"][0]["electrode"] = " "
    with pytest.raises(ValueError, match="electrode"):
        validate_device_keys(raw, "strip")


def test_coupled_metals_need_one_repeated_contact_without_a_resistive_layer() -> None:
    raw = device()
    raw["read_out_contact"] *= 2
    with pytest.raises(ValueError, match="one electrode"):
        validate_device_keys(raw, "strip")
    raw = device()
    raw["resistive_layer"] = {"contact": "top"}
    with pytest.raises(ValueError, match="resistive_layer"):
        validate_device_keys(raw, "strip")


def test_a_recorded_device_is_read_again_as_it_is() -> None:
    once = validate_device_keys(device(), "a")
    assert validate_device_keys(copy.deepcopy(once), "a") == once
    once["doping"]["Donors"] = "0"
    with pytest.raises(ValueError, match="gives doping: leave doping out"):
        validate_device_keys(once, "a")


@pytest.mark.parametrize(
    ("key", "index", "change", "message"),
    [
        (
            "front_layers",
            0,
            {"material": "glass"},
            "'glass' is not one of SiO2, air, Al",
        ),
        (
            "front_layers",
            0,
            {"thickness_um": 0},
            "thickness_um must be a finite positive number",
        ),
        ("front_layers", 1, {"width_um": 80}, "below the pitch"),
        (
            "front_layers",
            1,
            {"electrode": "side"},
            "no implant is of the electrode side",
        ),
        ("front_layers", 0, {"electrode": "top"}, "a metal names the electrode"),
        ("implants", 0, {"type": "donor"}, "type is n or p"),
        ("implants", 0, {"depth_um": 400}, "below the 305 um"),
        ("implants", 1, {"name": "strip"}, "a name of its own"),
    ],
)
def test_what_cannot_be_drawn_is_refused(
    key: str, index: int, change: dict, message: str
) -> None:
    raw = device()
    raw["cross_section"][key][index] |= change
    with pytest.raises(ValueError, match=message):
        validate_device_keys(raw, "a")


def test_an_unknown_key_is_refused() -> None:
    with pytest.raises(ValueError, match="unknown key"):
        validate_device_keys(device(oxide_um=1), "a")

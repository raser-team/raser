from __future__ import annotations

import json

import pytest

from raser.core.device.build_device import Detector
from raser.core.device.build_device import device_file
from raser.supports.paths import DEFAULT_COMPONENT_ROOT
from raser.supports.paths import component_path


DEVICE_LIBRARY = DEFAULT_COMPONENT_ROOT / "device"


def _content() -> dict:
    return json.loads(device_file("HPK-Si-PiN").read_text(encoding="utf-8"))


def test_a_device_and_the_content_it_was_built_from_do_not_change_each_other() -> None:
    content = _content()
    device = Detector("HPK-Si-PiN", content)

    content["bias"]["voltage"] = 1.0
    content["doping"]["Donors"] = "0"
    assert device.device_dict["bias"]["voltage"] == _content()["bias"]["voltage"]
    assert device.doping["Donors"] == _content()["doping"]["Donors"]

    device.device_dict["mesh"]["1D_mesh"]["region"][0]["material"] = "gas"
    assert content["mesh"]["1D_mesh"]["region"][0]["material"] == "Silicon"


def test_the_electrodes_key_lays_out_the_readout_and_the_name_does_not() -> None:
    def device(**keys: object) -> Detector:
        return Detector("HPK-Si-PiN", {**_content(), **keys})

    strip = device(electrodes="strip", read_ele_num=3, p_x=10.0)
    pixel = device(electrodes="pixel", x_ele_num=2, y_ele_num=2, p_x=10.0, p_y=20.0)
    pad = device(det_model="strip")

    assert (strip.read_ele_num, strip.x_ele_num, strip.y_ele_num) == (3, 3, 1)
    assert (strip.p_x, strip.p_y) == (10.0, strip.l_y)
    assert strip._readout_area_um2() == 10.0 * strip.l_y
    assert (pixel.read_ele_num, pixel.p_x, pixel.p_y) == (4, 10.0, 20.0)
    assert pixel._readout_area_um2() == 200.0
    assert (pad.read_ele_num, pad.x_ele_num, pad.y_ele_num) == (1, 1, 1)
    assert (pad.p_x, pad.p_y) == (pad.l_x, pad.l_y)
    assert pad._readout_area_um2() == pad.l_x * pad.l_y


def test_a_layout_with_keys_missing_or_keys_of_another_layout_is_refused() -> None:
    def device(**keys: object) -> Detector:
        return Detector("HPK-Si-PiN", {**_content(), **keys})

    with pytest.raises(ValueError, match=r"missing \[\], keys of another layout \['read_ele_num', 'p_x'\]"):
        device(det_model="strip", read_ele_num=3, p_x=10.0)
    with pytest.raises(ValueError, match=r"missing \['p_x'\], keys of another layout \[\]"):
        device(electrodes="strip", read_ele_num=3)
    with pytest.raises(ValueError, match=r"missing \[\], keys of another layout \['x_ele_num', 'y_ele_num', 'p_y'\]"):
        device(electrodes="strip", read_ele_num=3, p_x=10.0, x_ele_num=2, y_ele_num=2, p_y=20.0)
    with pytest.raises(ValueError, match=r"missing \['y_ele_num'\], keys of another layout \['read_ele_num'\]"):
        device(electrodes="pixel", read_ele_num=3, x_ele_num=2, p_x=10.0, p_y=20.0)


def test_every_device_file_gives_mesh_boxes_from_low_to_high_and_doping_the_field_reads() -> None:
    for path in sorted(component_path("device").glob("*.json")):
        device = json.loads(path.read_text(encoding="utf-8"))
        for mesh in device.get("mesh", {}).values():
            if not isinstance(mesh, dict):
                continue  # the name of a mesh file
            for box in [*mesh.get("region", []), *mesh.get("contact", [])]:
                for axis in "xyz":
                    if axis + "l" in box:
                        assert box[axis + "l"] <= box[axis + "h"], f"{path.name}: {box}"
        assert set(device.get("doping", {})) <= {"Acceptors", "Donors", "Acceptors_ir", "Donors_ir", "by_region"}, path.name


def test_a_device_with_gain_takes_the_avalanche_model_of_its_material() -> None:
    # silicon defaults to van Overstraeten and de Man
    content = _content()
    content.pop("avalanche_model", None)
    device = Detector("HPK-Si-PiN", {**content, "enable_gain": True})

    assert device.avalanche_model == "vanOverstraeten"


def test_a_material_without_an_avalanche_model_cannot_amplify() -> None:
    content = json.loads(device_file("MIM-Diamond").read_text(encoding="utf-8"))
    with pytest.raises(ValueError, match="has no avalanche model"):
        Detector("MIM-Diamond", {**content, "enable_gain": True})


def test_an_avalanche_model_the_material_lacks_is_refused() -> None:
    # 4H-SiC has Hatakeyama and Thornber, not Okuto
    content = json.loads(device_file("SICAR-1").read_text(encoding="utf-8"))
    with pytest.raises(ValueError, match="Okuto"):
        Detector("SICAR-1", {**content, "enable_gain": True, "avalanche_model": "Okuto"})


@pytest.mark.parametrize(
    ("name", "default"),
    [("HPK-Si-PiN", "Selberherr"), ("SICAR-1", "Das"), ("MIM-Diamond", "Pernegger")],
)
def test_a_mobility_model_absent_or_none_normalizes_to_the_material_default(
    name: str, default: str
) -> None:
    path = device_file(name)
    content = {
        key: value
        for key, value in json.loads(path.read_text(encoding="utf-8")).items()
        if key != "mobility_model"
    }
    explicit = Detector(name, {**content, "mobility_model": default})

    assert Detector(name, content).mobility_model == default
    assert Detector(name, {**content, "mobility_model": None}).mobility_model == default
    assert explicit.mobility_model == default


def test_a_mobility_model_of_the_material_is_kept() -> None:
    device = Detector("HPK-Si-PiN", {**_content(), "mobility_model": "Reggiani"})

    assert device.mobility_model == "Reggiani"


def test_a_mobility_model_the_material_lacks_is_refused_at_construction() -> None:
    # Das is the 4H-SiC model: silicon cannot take it.
    with pytest.raises(ValueError, match="Das is not defined for Si"):
        Detector("HPK-Si-PiN", {**_content(), "mobility_model": "Das"})


def test_a_material_outside_the_permittivity_table_keeps_its_model() -> None:
    path = device_file("AlGaN_GaN_HEMT_TRANSPORT_V1")
    content = json.loads(path.read_text(encoding="utf-8"))
    device = Detector("AlGaN_GaN_HEMT_TRANSPORT_V1", content)

    assert device.material == "GaN"
    assert device.mobility_model is None


def test_every_device_file_in_the_library_parses_names_itself_and_builds() -> None:
    """Every component is a real detector: the file parses, `det_name` is the
    file stem so the name on the command line is the one in the file, no
    placeholder mesh is named, and `Detector(name)` reads that same file."""
    paths = sorted(DEVICE_LIBRARY.glob("*.json"))

    assert paths, f"no device files under {DEVICE_LIBRARY}"
    for path in paths:
        content = json.loads(path.read_text(encoding="utf-8"))

        assert content.get("det_name") == path.stem, path
        assert "foo.msh" not in json.dumps(content), path
        assert device_file(path.stem).resolve() == path.resolve(), path
        Detector(path.stem)

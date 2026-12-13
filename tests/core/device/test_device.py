from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from raser.core.device.build_device import Detector
from raser.core.device.build_device import device_file
from raser.core.device.build_device import device_json
from raser.supports.paths import DEFAULT_COMPONENT_ROOT
from raser.supports.paths import component_path


DEVICE_LIBRARY = DEFAULT_COMPONENT_ROOT / "device"
_DOCS = Path(__file__).resolve().parents[3] / "docs"
COMPONENT_PAGES = (
    (_DOCS / "cn" / "components" / "device.md", "23 个探测器组件"),
    (_DOCS / "en" / "components" / "device.md", "23 detector components"),
)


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


def test_field_dimension_is_read_without_default_dimension() -> None:
    content = {
        key: value
        for key, value in _content().items()
        if key not in ("default_dimension", "field_dimension")
    }

    assert Detector("HPK-Si-PiN", {**content, "field_dimension": 2}).dimension == 2
    with pytest.raises(KeyError, match="default_dimension"):
        Detector("HPK-Si-PiN", content)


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

    with pytest.raises(
        ValueError,
        match=r"missing \[\], keys of another layout \['read_ele_num', 'p_x'\]",
    ):
        device(det_model="strip", read_ele_num=3, p_x=10.0)
    with pytest.raises(
        ValueError, match=r"missing \['p_x'\], keys of another layout \[\]"
    ):
        device(electrodes="strip", read_ele_num=3)
    with pytest.raises(
        ValueError,
        match=r"missing \[\], keys of another layout \['x_ele_num', 'y_ele_num', 'p_y'\]",
    ):
        device(
            electrodes="strip",
            read_ele_num=3,
            p_x=10.0,
            x_ele_num=2,
            y_ele_num=2,
            p_y=20.0,
        )
    with pytest.raises(
        ValueError,
        match=r"missing \['y_ele_num'\], keys of another layout \['read_ele_num'\]",
    ):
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
    content = json.loads(device_file("Su2020-Diamond").read_text(encoding="utf-8"))
    with pytest.raises(ValueError, match="has no avalanche model"):
        Detector("Su2020-Diamond", {**content, "enable_gain": True})


def test_an_avalanche_model_the_material_lacks_is_refused() -> None:
    # 4H-SiC has Hatakeyama and Thornber, not Okuto
    content = json.loads(device_file("SICAR-1").read_text(encoding="utf-8"))
    with pytest.raises(ValueError, match="Okuto"):
        Detector("SICAR-1", {**content, "enable_gain": True, "avalanche_model": "Okuto"})


@pytest.mark.parametrize(
    ("name", "default"),
    [("HPK-Si-PiN", "Selberherr"), ("SICAR-1", "Das"), ("Su2020-Diamond", "Pernegger")],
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


def test_taichu3_reference_layer_defaults_to_no_irradiation() -> None:
    detector = Detector("TAICHU3")
    assert detector.irradiation_model is None
    assert detector.irradiation_flux == 0


def test_bandgap_narrowing_defaults_and_validation_order() -> None:
    # Default is None for unirradiated Si, SiC and Diamond; Schwandt auto-enables Slotboom.
    assert Detector("HPK-Si-PiN").bandgap_narrowing is None
    assert Detector("SICAR-1").bandgap_narrowing is None
    assert Detector("Su2020-Diamond").bandgap_narrowing is None
    assert Detector("ITk-md8").bandgap_narrowing == "Slotboom"
    assert Detector("ITk-Si-strip").bandgap_narrowing == "Slotboom"
    assert Detector("HPK-Si-PiN", {**_content(), "bandgap_narrowing": "Slotboom"}).bandgap_narrowing == "Slotboom"

    # (1) Unknown value fails first.
    with pytest.raises(ValueError, match="bandgap_narrowing must be null or one of"):
        Detector("HPK-Si-PiN", {**_content(), "bandgap_narrowing": "Klaassen"})
    with pytest.raises(ValueError, match="bandgap_narrowing must be null or one of"):
        Detector("HPK-Si-PiN", {**_content(), "bandgap_narrowing": ["Slotboom"]})

    # (2) Schwandt refuses explicit non-"Slotboom" (including explicit null) even when T < 250 K.
    itk = json.loads(device_file("ITk-md8").read_text(encoding="utf-8"))
    with pytest.raises(ValueError, match="Schwandt.*requires bandgap_narrowing='Slotboom'"):
        Detector("ITk-md8", {**itk, "bandgap_narrowing": None, "temperature": 240.0})

    # (3) Non-Si material refuses Slotboom.
    sic = json.loads(device_file("SICAR-1").read_text(encoding="utf-8"))
    with pytest.raises(ValueError, match="not supported for material 'SiC'"):
        Detector("SICAR-1", {**sic, "bandgap_narrowing": "Slotboom"})

    # (4) Effective Slotboom refuses T < 250 K and accepts T = 250 K.
    assert Detector("HPK-Si-PiN", {**_content(), "bandgap_narrowing": "Slotboom", "temperature": 250.0}).bandgap_narrowing == "Slotboom"
    with pytest.raises(ValueError, match="temperature >= 250.0 K"):
        Detector("HPK-Si-PiN", {**_content(), "bandgap_narrowing": "Slotboom", "temperature": 249.9})
    with pytest.raises(ValueError, match="temperature >= 250.0 K"):
        Detector("ITk-md8", {**itk, "temperature": 240.0})
    for bad_temp in ("nan", float("inf"), float("nan"), "300", True):
        with pytest.raises(ValueError, match="finite numeric temperature"):
            Detector("HPK-Si-PiN", {**_content(), "bandgap_narrowing": "Slotboom", "temperature": bad_temp})


def test_every_device_file_in_the_library_parses_names_itself_and_builds() -> None:
    """Each built-in device file parses, `det_name` is the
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


def test_virtual_lbnl_dc_rsd_changes_only_the_pad_connection() -> None:
    ac = device_json("LBNL-SiC-AC-LGAD")
    dc = device_json("Virtual-LBNL-SiC-DC-RSD")

    assert ac["resistive_layer"].pop("coupling") == {"thickness": 0.3, "permittivity": 3.9}
    for device in (ac, dc):
        device.pop("comment")
        name = device.pop("det_name")
        assert device["mesh"]["1D_mesh"]["region"][0].pop("region") == name
    assert dc == ac


def test_every_built_in_mesh_names_its_device_and_reaches_only_listed_regions() -> None:
    """A mesh region is the name the solver installs the doping on, and every
    contact sits in a region of the mesh. HEMT regions carry the materials."""
    checked = 0
    for path in sorted(DEVICE_LIBRARY.glob("*.json")):
        content = json.loads(path.read_text(encoding="utf-8"))
        if content.get("hemt_physics", {}).get("transport_model"):
            continue
        for block_name in ("1D_mesh", "2D_mesh", "3D_mesh", "gmsh_mesh"):
            block = content.get("mesh", {}).get(block_name)
            if block is None:
                continue
            regions = [region["region"] for region in block["region"]]
            assert content["det_name"] in regions, (path.name, block_name, regions)
            for contact in block.get("contact", []):
                if "region" in contact:
                    assert contact["region"] in regions, (
                        path.name,
                        block_name,
                        contact,
                    )
            checked += 1
    assert checked, "no built-in mesh was checked"


def test_x1_mesh_covers_all_strips_but_only_the_central_32_are_read_out() -> None:
    device = Detector("X1")
    contacts = device.device_dict["mesh"]["2D_mesh"]["contact"]
    strips = [contact for contact in contacts if contact["name"] != "bot"]
    centres_um = [(contact["yl"] + contact["yh"]) * 5000 for contact in strips]
    widths_um = [(contact["yh"] - contact["yl"]) * 10000 for contact in strips]
    front_ends = [f"C{index:02}" for index in range(5, 37)]

    assert centres_um == pytest.approx([(index + 0.5) * 76.2 for index in range(40)])
    assert widths_um == pytest.approx([18.0] * 40)
    assert device.read_ele_num == len(front_ends)
    assert [contact["name"] for contact in device.read_out_contact] == front_ends
    assert [contact["name"] for contact in strips[4:36]] == front_ends
    assert device.voltage == -200


def _component_names_in_page(page: Path, marker: str) -> list[str]:
    """The first column of the device table that follows `marker`."""
    lines = page.read_text(encoding="utf-8").splitlines()
    start = next(index for index, line in enumerate(lines) if marker in line)
    names = []
    for line in lines[start + 1 :]:
        if line.startswith("|"):
            match = re.match(r"\|\s*`([^`]+)`\s*\|", line)
            if match:
                names.append(match.group(1))
        elif names:
            break
    return names


def _model_names_in_the_source_column(page: Path, marker: str) -> list[str]:
    """The backticked model names in the source column of the same table."""
    lines = page.read_text(encoding="utf-8").splitlines()
    start = next(index for index, line in enumerate(lines) if marker in line)
    names = []
    for line in lines[start + 1 :]:
        if line.startswith("|"):
            cells = line.split("|")
            if len(cells) > 3:
                names.extend(re.findall(r"`([^`]+)`", cells[3]))
        elif names:
            break
    return names


def test_every_component_named_in_the_component_pages_builds_by_its_name() -> None:
    stems = sorted(path.stem for path in DEVICE_LIBRARY.glob("*.json"))
    for page, marker in COMPONENT_PAGES:
        names = _component_names_in_page(page, marker)
        assert sorted(names) == stems, page
        for name in names:
            Detector(name)


def test_every_model_name_in_the_component_pages_is_spelled_as_its_file() -> None:
    spelled = {
        path.stem.casefold(): path.stem for path in DEVICE_LIBRARY.glob("*.json")
    }
    for page, marker in COMPONENT_PAGES:
        for name in _model_names_in_the_source_column(page, marker):
            expected = spelled.get(name.casefold())
            if expected is not None:
                assert name == expected, (page, name, expected)


def test_the_pimg_calorimeter_records_deposits_in_polystyrene() -> None:
    calorimeter = Detector("pCT_calorimeter")

    assert calorimeter.direct_edep is True
    assert calorimeter.material == "G4_POLYSTYRENE"
    assert calorimeter.electrodes == "pad"
    assert calorimeter.read_ele_num == 1
    assert (calorimeter.voltage, calorimeter.dimension) == (None, None)


def test_a_missing_file_named_by_the_root_path_is_not_found_not_a_bad_suffix() -> None:
    with pytest.raises(FileNotFoundError, match=r"^Cannot find /, named by "):
        Detector("HPK-Si-LGAD").file("/")


def _column_series_in(folder: Path) -> Detector:
    """3d_column_series.json in `folder`, beside a script of its mesh that
    leaves a mark when it runs."""
    folder.mkdir(parents=True)
    (folder / "3d_column_series.json").write_text((DEVICE_LIBRARY / "3d_column_series.json").read_text())
    (folder / "3d_column_series.py").write_text("open(__file__ + '.ran', 'w').close()\n")
    return Detector(str(folder / "3d_column_series.json"))


def test_a_missing_gmsh_mesh_names_the_script_beside_it_quoted_and_does_not_run_it(tmp_path: Path) -> None:
    folder = tmp_path / "a folder"
    detector = _column_series_in(folder)
    script = (folder / "3d_column_series.py").resolve()
    with pytest.raises(FileNotFoundError) as error:
        detector.file(detector.device_dict["mesh"]["gmsh_mesh"]["file"])
    assert str(error.value).endswith(f"; it is made by {script}: run `python '{script}'` first")
    assert not (folder / "3d_column_series.py.ran").exists()
    assert not (folder / "3d_column_series.msh").exists()


def test_a_missing_library_mesh_without_a_script_keeps_the_plain_message() -> None:
    pixel = Detector("SCIPP-DJ-LGAD-3x3-pixel")
    with pytest.raises(FileNotFoundError) as error:
        pixel.file(pixel.device_dict["mesh"]["gmsh_mesh"]["file"])
    assert "it is made by" not in str(error.value)


@pytest.fixture
def here(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A folder to run in, an empty work/, and a project chosen by
    RASER_PROJECT_PATH whose components hold HPK-Si-PiN at 150 V."""
    here = tmp_path / "here"
    here.mkdir()
    monkeypatch.chdir(here)
    monkeypatch.setenv("RASER_WORK_PATH", str(tmp_path / "work"))
    monkeypatch.delenv("RASER_COMPONENT_PATH", raising=False)
    custom = tmp_path / "custom"
    (custom / "components" / "device").mkdir(parents=True)
    (custom / "components" / "device" / "HPK-Si-PiN.json").write_text(json.dumps({**_content(), "bias": {"electrode": "top", "voltage": 150.0}}))
    monkeypatch.setenv("RASER_PROJECT_PATH", str(custom))
    return here


@pytest.mark.parametrize("own", [True, False])
def test_a_folder_of_the_name_here_is_not_the_device_of_a_bare_name(here: Path, own: bool) -> None:
    # ./HPK-Si-PiN/ with a device of its own at 100 V, or with none: the
    # bare name is the device of the chosen project.
    (here / "HPK-Si-PiN").mkdir()
    if own:
        (here / "HPK-Si-PiN" / "device.json").write_text(json.dumps({**_content(), "bias": {"electrode": "top", "voltage": 100.0}}))

    # Red before the fix: 100.0, or FileNotFoundError for ./HPK-Si-PiN/device.json.
    assert device_json("HPK-Si-PiN")["bias"]["voltage"] == 150.0
    if own:
        assert device_json("./HPK-Si-PiN")["bias"]["voltage"] == 100.0  # written as a path, it is that folder


def test_a_file_written_as_a_path_without_a_suffix_is_that_file(here: Path) -> None:
    (here / "mine").write_text(json.dumps({**_content(), "bias": {"electrode": "top", "voltage": 42.0}}))

    assert device_file("./mine") == Path("mine")
    assert device_json("./mine")["bias"]["voltage"] == 42.0


def test_a_path_that_is_not_there_is_not_the_component_of_its_name(here: Path) -> None:
    # The components (the chosen project's and the library's) hold
    # HPK-Si-PiN: ./HPK-Si-PiN is a path, and it is not there.
    with pytest.raises(FileNotFoundError, match="HPK-Si-PiN"):
        device_json("./HPK-Si-PiN")

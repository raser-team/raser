from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest

from raser.core.device.build_device import Detector
from raser.core.device.build_device import device_file
from raser.core.device.build_device import device_json
from raser.core.device.build_device import validate_device_keys
from raser.core.device.draw import doping_at
from raser.supports.paths import DEFAULT_COMPONENT_ROOT
from raser.supports.paths import component_path


DEVICE_LIBRARY = DEFAULT_COMPONENT_ROOT / "device"
_DOCS = Path(__file__).resolve().parents[3] / "docs"
COMPONENT_PAGES = (
    (_DOCS / "cn" / "components" / "device.md", "25 个探测器组件"),
    (_DOCS / "en" / "components" / "device.md", "25 detector components"),
)


def _content() -> dict:
    return json.loads(device_file("HPK-Si-PiN").read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "value", [0, -1, True, "0.001", float("nan"), float("inf"), None]
)
def test_silicon_lifetime_requires_finite_positive_seconds(value) -> None:
    with pytest.raises(ValueError, match=r"srh_lifetime\.tau_p"):
        Detector("HPK-Si-PiN", {**_content(), "srh_lifetime": {"tau_p": value}})


@pytest.mark.parametrize(
    "parameter", [None, 42, {"name": "taup"}, {"name": "taun", "value": -1}]
)
def test_invalid_silicon_lifetime_parameter_names_the_input(parameter) -> None:
    with pytest.raises(ValueError, match="parameter"):
        validate_device_keys({**_content(), "parameter": parameter}, "input")


def test_silicon_lifetimes_keep_the_other_carrier_and_the_material_default() -> None:
    silicon = {**_content(), "srh_lifetime": {"tau_n": 0.003}}
    assert Detector("HPK-Si-PiN", silicon).srh_lifetime == {
        "tau_n": 0.003,
        "tau_p": 0.001,
    }
    silicon["parameter"] = {"name": "taup", "value": 0.002}
    assert Detector("HPK-Si-PiN", silicon).srh_lifetime == {
        "tau_n": 0.003,
        "tau_p": 0.002,
    }
    assert Detector("HPK-Si-PiN").srh_lifetime == {"tau_n": 0.001, "tau_p": 0.001}
    with pytest.raises(ValueError, match="same lifetime"):
        Detector("HPK-Si-PiN", {**silicon, "srh_lifetime": {"tau_p": 0.005}})
    with pytest.raises(ValueError, match="silicon"):
        Detector(
            "NJU-PiN", {**device_json("NJU-PiN"), "srh_lifetime": {"tau_n": 0.001}}
        )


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
        assert set(device.get("doping", {})) <= {
            "Acceptors", "Donors", "Acceptors_ir", "Donors_ir", "by_region", "define"
        }, path.name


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
        assert "comment" not in device
        name = device.pop("det_name")
        assert json.loads(device_file(name).read_text(encoding="utf-8"))["comment"]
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
    """3d_column_series.json in `folder`, beside a script that leaves a mark
    when it runs."""
    folder.mkdir(parents=True)
    (folder / "3d_column_series.json").write_text((DEVICE_LIBRARY / "3d_column_series.json").read_text())
    (folder / "3d_column_series.py").write_text("open(__file__ + '.ran', 'w').close()\n")
    return Detector(str(folder / "3d_column_series.json"))


def test_a_missing_gmsh_mesh_names_the_two_places_it_can_come_from_and_runs_nothing(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path / "project"))
    folder = tmp_path / "a folder"
    detector = _column_series_in(folder)
    with pytest.raises(FileNotFoundError) as error:
        detector.file(detector.device_dict["mesh"]["gmsh_mesh"]["file"])
    # Nothing more: no command that would run a generator.
    assert str(error.value) == (
        f"Cannot find {(folder / '3d_column_series.msh').resolve()}, named by {detector.definition_path}"
        f"; put 3d_column_series.msh in {(tmp_path / 'project' / 'components' / 'device').resolve()},"
        " or give its path in mesh.gmsh_mesh.file"
    )
    assert not (folder / "3d_column_series.py.ran").exists()
    assert not (folder / "3d_column_series.msh").exists()


def test_the_scipp_pixel_mesh_keys_are_read_from_the_device_file(tmp_path: Path) -> None:
    # Exercise the optional pixel geometry keys on a copy of the library device.
    keys = {
        "window_um": 18,
        "implant_depth_um": 1,
        "back_layer_depth_um": 1,
        "p_stop_width_um": 1,
        "gain_layer_depths_um": [4.0, 5.5],
        "gain_layer_sigma_um": 0.17,
    }
    content = json.loads(device_file("SCIPP-DJ-LGAD-3x3-pixel").read_text(encoding="utf-8"))
    path = tmp_path / "SCIPP-DJ-LGAD-3x3-pixel.json"
    path.write_text(json.dumps({**content, **keys}), encoding="utf-8")

    loaded = device_json(path)
    assert {key: loaded[key] for key in keys} == keys

    device = Detector(path)
    assert {key: getattr(device, key) for key in keys} == keys


@pytest.fixture
def here(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A folder to run in, and a project chosen by RASER_PROJECT_PATH whose
    components hold HPK-Si-PiN at 150 V."""
    here = tmp_path / "here"
    here.mkdir()
    monkeypatch.chdir(here)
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


def test_every_library_device_json_passes_unknown_key_validation() -> None:
    paths = sorted(DEVICE_LIBRARY.glob("*.json"))
    assert paths
    for path in paths:
        data = device_json(path)
        assert data["det_name"] == path.stem
        Detector(path)


@pytest.mark.parametrize(
    ("section_path", "bad_key", "extra"),
    [
        ("top", "voltag", {"voltag": 100.0}),
        ("top", "electron_release_time", {"electron_release_time": 1.0e-9}),
        ("top", "hole_release_time", {"hole_release_time": None}),
        ("top", "field_interpolation_bins", {"field_interpolation_bins": {"x": 10, "y": 10, "z": 10}}),
        ("bias", "voltag", {"bias": {"electrode": "top", "voltage": 100.0, "voltag": 1}}),
        ("doping", "Donor", {"doping": {"Donors": "1e12", "Acceptors": "0", "Donor": "0"}}),
        (
            "doping",
            "by_region",
            {"doping": {"Donors": "0", "Acceptors": "0", "by_region": {"GaN_bufer": {"Donors": "2e15"}}}},
        ),
        (
            "defect",
            "fluence",
            {"defect": {"irradiation_model": "Schwandt", "irradiation_flux": 1e15, "fluence": 1e15}},
        ),
        ("field", "solvr", {"field": {"solvr": {}}}),
        ("mesh", "3D_mesh", {"mesh": {"3D_mesh": {}}}),
        ("mesh.1D_mesh", "regions", {"mesh": {"1D_mesh": {"mesh_line": [], "region": [], "contact": [], "regions": []}}}),
        ("mesh.2D_mesh", "interfaces", {"mesh": {"2D_mesh": {"mesh_line": [], "region": [], "contact": [], "interfaces": []}}}),
        ("mesh.gmsh_mesh", "filename", {"mesh": {"gmsh_mesh": {"file": "a.msh", "region": [], "contact": [], "filename": "a"}}}),
        ("mesh.tcad_mesh", "flie", {"mesh": {"tcad_mesh": {"flie": "strip.tdr"}}}),
        ("parameter", "unit", {"parameter": {"name": "F_sat", "value": 1e5, "unit": "V/cm"}}),
        ("read_out_contact[0]", "x_spn", {"read_out_contact": [{"name": "top", "x_spn": 0}]}),
        ("resistive_layer", "sheet_res", {"resistive_layer": {"contact": "node", "sheet_res": 1000}}),
        (
            "resistive_layer.coupling",
            "eps",
            {"resistive_layer": {"contact": "node", "coupling": {"thickness": 0.3, "permittivity": 3.9, "eps": 1}}},
        ),
        (
            "hemt_physics",
            "model_provenance",
            {"hemt_physics": {"transport_model": "drift_diffusion_v1", "model_provenance": "x"}},
        ),
        (
            "hemt_physics.transport_v1",
            "mu_p",
            {"hemt_physics": {"transport_model": "drift_diffusion_v1", "transport_v1": {"mu_p": 10.0}}},
        ),
    ],
)
def test_unknown_device_keys_report_filename_and_key_name(
    tmp_path: Path, section_path: str, bad_key: str, extra: dict
) -> None:
    path = tmp_path / "typo_device.json"
    content = {**_content(), **extra}
    path.write_text(json.dumps(content), encoding="utf-8")

    with pytest.raises(ValueError) as exc_json:
        device_json(path)
    assert "typo_device.json" in str(exc_json.value)
    assert bad_key in str(exc_json.value)
    if section_path != "top":
        assert section_path in str(exc_json.value)

    with pytest.raises(ValueError) as exc_det:
        Detector(path, content)
    assert "typo_device.json" in str(exc_det.value)
    assert bad_key in str(exc_det.value)


def test_comment_key_is_allowed_in_top_level_and_nested_sections(tmp_path: Path) -> None:
    path = tmp_path / "commented_device.json"
    content = {
        **_content(),
        "comment": "top note",
        "bias": {"electrode": "top", "voltage": 100.0, "comment": "bias note"},
        "doping": {
            "Donors": "1e12",
            "Acceptors": "0",
            "Donors_ir": "0",
            "Acceptors_ir": "0",
            "comment": "doping note",
        },
        "mesh": {"tcad_mesh": {"file": "strip.tdr", "comment": "tcad note"}, "comment": "mesh note"},
        "parameter": {"name": "F_sat", "value": 1e5, "comment": "saturation electricfield of TAT [V/cm]"},
        "read_out_contact": [{"name": "top", "x_span": 0, "y_span": 0, "comment": "contact note"}],
    }
    path.write_text(json.dumps(content), encoding="utf-8")

    loaded = device_json(path)
    assert "comment" not in json.dumps(loaded)
    assert Detector(path, content).device_dict == loaded
    assert Detector(path).det_name == "HPK-Si-PiN"


def test_hemt_doping_by_region_rejects_unknown_region_and_inner_key_at_load_time(
    tmp_path: Path,
) -> None:
    base = json.loads(device_file("AlGaN_GaN_HEMT_TRANSPORT_V1").read_text(encoding="utf-8"))

    bad_region = json.loads(json.dumps(base))
    bad_region["doping"]["by_region"]["GaN_bufer"] = bad_region["doping"]["by_region"].pop(
        "GaN_buffer"
    )
    region_path = tmp_path / "hemt_bad_region.json"
    region_path.write_text(json.dumps(bad_region), encoding="utf-8")
    for call in (lambda: device_json(region_path), lambda: Detector(region_path, bad_region)):
        with pytest.raises(ValueError) as exc:
            call()
        message = str(exc.value)
        assert "hemt_bad_region.json" in message
        assert "doping.by_region" in message
        assert "GaN_bufer" in message

    bad_inner = json.loads(json.dumps(base))
    bad_inner["doping"]["by_region"]["GaN_buffer"]["Donor"] = "1e15"
    inner_path = tmp_path / "hemt_bad_inner.json"
    inner_path.write_text(json.dumps(bad_inner), encoding="utf-8")
    for call in (lambda: device_json(inner_path), lambda: Detector(inner_path, bad_inner)):
        with pytest.raises(ValueError) as exc:
            call()
        message = str(exc.value)
        assert "hemt_bad_inner.json" in message
        assert "doping.by_region.GaN_buffer" in message
        assert "Donor" in message

    commented = json.loads(json.dumps(base))
    commented["doping"]["comment"] = "doping note"
    commented["doping"]["by_region"]["comment"] = "region table note"
    commented["doping"]["by_region"]["GaN_buffer"]["comment"] = "buffer note"
    ok_path = tmp_path / "hemt_commented.json"
    ok_path.write_text(json.dumps(commented), encoding="utf-8")
    assert device_json(ok_path)["doping"] == device_json("AlGaN_GaN_HEMT_TRANSPORT_V1")["doping"]
    assert Detector(ok_path).det_name == "AlGaN_GaN_HEMT_TRANSPORT_V1"


def _doping_named(define: object, donors: str) -> Detector:
    content = _content()
    content["doping"] = {"define": define, "Donors": donors, "Acceptors": "l_z*1e10"}
    return Detector("HPK-Si-PiN", content)


@pytest.mark.parametrize("turned", [False, True])
def test_doping_names_stand_for_their_definitions_in_any_order(turned: bool) -> None:
    # The records of a run sort the keys of the json: the order they come in says nothing.
    define = {
        "depth_um": "1e4*x",
        "junction_um": "l_z/10 - margin_um",
        "margin_um": 0.5,
        "in_junction": "depth_um <= junction_um",
    }
    if turned:
        define = dict(reversed(define.items()))
    device = _doping_named(define, "1e13 + ifelse(in_junction, 1e19, 0)")

    # l_z is 50 um, so the junction is at 4.5 um
    assert doping_at(device.doping["Donors"], [4.4e-4, 4.6e-4]).tolist() == [1e13 + 1e19, 1e13]
    assert float(doping_at(device.doping["Acceptors"], 0.0)) == 50e10
    assert set(device.doping) == {"Donors", "Acceptors"}


@pytest.mark.parametrize(
    "define, message",
    [
        ({"x": "1e4*y"}, "define.x must be a name"),
        ({"l_z": 40}, "define.l_z must be a name"),
        ({"2nd": 1}, "define.2nd must be a name"),
        ({"\u03b1": 1}, "define.\u03b1 must be a name"),
        ({"a": "2*b", "b": "a + 1"}, "is defined by itself"),
        ({"a": 1, "b": "c", "c": "b"}, "is defined by itself"),  # reached by no expression
        ([1, 2], "doping.define must be an object of names"),
        ({"a": True}, "define.a must be an expression or a number"),
        ({"a": [1, 2]}, "define.a must be an expression or a number"),
    ],
)
def test_doping_names_without_one_meaning_are_refused(define: object, message: str) -> None:
    with pytest.raises(ValueError, match=re.escape(message)):
        _doping_named(define, "1e13*a")


def test_a_doping_name_is_not_taken_for_a_function_or_a_part_of_a_number() -> None:
    device = _doping_named({"min": 2, "e": 4, "aa": 1e25, "a": -1e-22}, "1e13 + min(x, 3) + min*e*a + aa")
    assert device.doping["Donors"] == "1e13 + min(x, 3) + (2)*(4)*(-1e-22) + (1e+25)"


def test_doping_by_region_takes_no_names() -> None:
    content = json.loads(device_file("AlGaN_GaN_HEMT_TRANSPORT_V1").read_text(encoding="utf-8"))
    content["doping"]["define"] = {"margin_um": 1}
    with pytest.raises(ValueError, match=r"doping: unknown key\(s\) define"):
        validate_device_keys(content, "hemt.json")


@pytest.mark.parametrize(
    "name, term, key, value, point_um, before, after",
    [
        # (depth, x, y) in 3D-LGAD, whose column is at (17.5, 17.5)
        ("3D-LGAD", "Donors", "column_depth_um", 20, (22, 17.5, 17.5), 2e20, 0),
        ("3D-LGAD", "Donors", "column_width_um", 0.6, (10, 17.78, 17.5), 5e17, 2e20),
        ("3D-LGAD", "Donors", "column_diffusion_um", 0.2, (10, 18.1, 17.5), 5e17, 0),
        ("3D-LGAD", "Acceptors", "trench_width_um", 1.0, (10, 34.6, 17.5), 2e13, 2e13 + 2e19),
        ("3D-LGAD", "Acceptors", "l_z", 29, (29.5, 10, 10), 2e13, 2e13 + 2e19),
        # (x, y) in the cross-section of the columns, read out at (25, 25)
        ("3d_column_series", "Acceptors", "column_radius_um", 5, (29.5, 25, 0), 0, 1e19),
        ("3d_column_series", "Donors", "column_radius_um", 5, (50, 45.5, 0), 1e13, 1e13 + 1e19),
        ("3d_column_series", "Donors", "column_diffusion_um", 0.1, (3.4, 0, 0), 1e13 + 1e19, 1e13),
    ],
)
def test_the_doping_follows_a_dimension_that_a_run_sets(
    name: str, term: str, key: str, value: float, point_um: tuple, before: float, after: float
) -> None:
    point = [coordinate * 1e-4 for coordinate in point_um]
    content = device_json(name)
    assert float(doping_at(Detector(name, content).doping[term], *point)) == before

    # A run writes the value over what device_json returned, as for a scan.
    content[key] = value
    assert float(doping_at(Detector(name, content).doping[term], *point)) == after
    assert "define" in content["doping"]


def test_field_solver_rejects_misspelled_nested_key_and_allows_comment(tmp_path: Path) -> None:
    base = json.loads(device_file("Su2020-Diamond").read_text(encoding="utf-8"))

    typo = json.loads(json.dumps(base))
    vs = typo["field"]["solver"]["voltage_step"]
    vs["maximum_iteratons"] = vs.pop("maximum_iterations")
    typo_path = tmp_path / "su2020_solver_typo.json"
    typo_path.write_text(json.dumps(typo), encoding="utf-8")

    for call in (lambda: device_json(typo_path), lambda: Detector(typo_path, typo)):
        with pytest.raises(ValueError) as exc:
            call()
        message = str(exc.value)
        assert "su2020_solver_typo.json" in message
        assert "field.solver.voltage_step" in message
        assert "maximum_iteratons" in message

    commented = json.loads(json.dumps(base))
    commented["field"]["solver"]["comment"] = "solver note"
    commented["field"]["solver"]["voltage_step"]["comment"] = "step note"
    ok_path = tmp_path / "su2020_solver_comment.json"
    ok_path.write_text(json.dumps(commented), encoding="utf-8")
    assert device_json(ok_path)["field"]["solver"]["voltage_step"]["maximum_iterations"] == 150
    assert Detector(ok_path).det_name == "Su2020-Diamond"


def test_metal_layers_rejects_misspelled_key_and_allows_comment_at_load_time(
    tmp_path: Path,
) -> None:
    base = json.loads(device_file("Su2020-Diamond").read_text(encoding="utf-8"))
    expected = Detector("Su2020-Diamond").metal_layers

    typo = json.loads(json.dumps(base))
    first = typo["metal_layers"]["front"][0]
    first["offest"] = first.pop("offset")
    typo_path = tmp_path / "su2020_metal_typo.json"
    typo_path.write_text(json.dumps(typo), encoding="utf-8")

    for call in (lambda: device_json(typo_path), lambda: Detector(typo_path, typo)):
        with pytest.raises(ValueError) as exc:
            call()
        message = str(exc.value)
        assert "su2020_metal_typo.json" in message
        assert "metal_layers.front[0]" in message
        assert "offest" in message

    commented = json.loads(json.dumps(base))
    commented["metal_layers"]["comment"] = "metal note"
    commented["metal_layers"]["front"][0]["comment"] = "front gold note"
    ok_path = tmp_path / "su2020_metal_comment.json"
    ok_path.write_text(json.dumps(commented), encoding="utf-8")
    assert device_json(ok_path)["metal_layers"] == base["metal_layers"]
    assert Detector(ok_path).metal_layers == expected


@pytest.mark.parametrize("index", [0, 1])
def test_empty_front_metal_layer_reports_its_original_index(tmp_path: Path, index: int) -> None:
    device = device_json("Su2020-Diamond")
    front = device["metal_layers"]["front"][:index]
    device["metal_layers"]["front"] = [*front, {"comment": "x"}]
    path = tmp_path / "Su2020-Diamond.json"
    path.write_text(json.dumps(device), encoding="utf-8")

    with pytest.raises(ValueError) as exc:
        Detector(path)
    assert str(exc.value) == f"{path}: metal_layers.front[{index}] entries require name, material, size and offset"
    assert device_json(path)["metal_layers"]["front"] == [*front, {}]


def test_trapping_model_rejects_misspelled_key_and_allows_comment_at_load_time(
    tmp_path: Path,
) -> None:
    base = _content()

    typo = {**base, "trapping_model": {"enabled": True, "coment": "note"}}
    typo_path = tmp_path / "hpk_trapping_typo.json"
    typo_path.write_text(json.dumps(typo), encoding="utf-8")
    for call in (lambda: device_json(typo_path), lambda: Detector(typo_path, typo)):
        with pytest.raises(ValueError) as exc:
            call()
        message = str(exc.value)
        assert "hpk_trapping_typo.json" in message
        assert "trapping_model" in message
        assert "coment" in message

    deep_typo = {
        **base,
        "trapping_model": {
            "spatial_variation": {
                "enabled": True,
                "seed": 1,
                "cell_size_um": 10.0,
                "lognormal_sigma": 0.1,
                "interface": {
                    "enabled": True,
                    "depth_um": 2.0,
                    "profile_um": 1.0,
                    "factor": {"elektron": 2.0, "hole": 2.0},
                },
            }
        },
    }
    deep_path = tmp_path / "hpk_trapping_deep_typo.json"
    deep_path.write_text(json.dumps(deep_typo), encoding="utf-8")
    for call in (lambda: device_json(deep_path), lambda: Detector(deep_path, deep_typo)):
        with pytest.raises(ValueError) as exc:
            call()
        message = str(exc.value)
        assert "hpk_trapping_deep_typo.json" in message
        assert "trapping_model.spatial_variation.interface.factor" in message
        assert "elektron" in message

    commented = {
        **base,
        "trapping_model": {
            "enabled": True,
            "comment": "trapping note",
            "trapping_rate_scale": {"electron": 1.0, "comment": "scale note"},
        },
    }
    ok_path = tmp_path / "hpk_trapping_comment.json"
    ok_path.write_text(json.dumps(commented), encoding="utf-8")
    assert device_json(ok_path)["trapping_model"] == {"enabled": True, "trapping_rate_scale": {"electron": 1.0}}
    assert Detector(ok_path).det_name == "HPK-Si-PiN"


@pytest.mark.parametrize(
    ("name", "table"),
    [
        ("Virtual-HEPHY-SiC-AC-LGAD", "strips"),
        ("Virtual-HEPHY-SiC-AC-LGAD", "grounded"),
        ("LBNL-SiC-AC-LGAD", "pads"),
    ],
)
def test_electrode_table_keeps_only_electrodes(name, table):
    plain = device_json(name)
    device = device_json(name)
    device["resistive_layer"][table]["comment"] = "electrode positions"
    assert Detector(name, device).device_dict == plain


@pytest.mark.parametrize("loader", ["device_json", "Detector"])
@pytest.mark.parametrize(
    ("name", "section", "key"),
    [
        ("AlGaN_GaN_HEMT_TRANSPORT_V1", "mesh.2D_mesh.mesh_line[0]", "coment"),
        ("HPK-Si-PiN", "trapping_model", "electron_release_time"),
    ],
)
def test_unknown_mesh_line_or_trapping_key_fails_at_load(
    tmp_path, loader, name, section, key
):
    device = device_json(name)
    if section == "trapping_model":
        device[section] = {key: 1e-9}
    else:
        device["mesh"]["2D_mesh"]["mesh_line"][0][key] = "mesh line note"
    path = tmp_path / f"{name}.json"
    path.write_text(json.dumps(device))

    with pytest.raises(ValueError) as exc:
        if loader == "device_json":
            device_json(path)
        else:
            Detector(path, device)
    assert str(exc.value) == f"{path}: {section}: unknown key(s) {key}"


def test_strip_layout_keys_preserve_pad_source_and_reject_nested_typos() -> None:
    # Only the relevant part of the long-strip layout is needed for the key check.
    layout: dict = {
        "outer_pad_provenance": "Unno 2023 Sec. 2.1 does not specify the outer pad offset.",
        "rows": [{"name": "row1", "field_shaping_strips": {"ac_pad": "GND"}}],
        "inter_row_regions": [{"name": "1B/2A", "kind": "unresolved"}],
    }
    data = {"layout": layout, "mesh": {"2D_mesh": {"symmetric_triangles": True}}}
    assert validate_device_keys(data, "ATLAS18LS") == data

    layout["outer_pad_provenence"] = layout.pop("outer_pad_provenance")
    with pytest.raises(
        ValueError, match=r"layout: unknown key\(s\) outer_pad_provenence"
    ):
        validate_device_keys(data, "ATLAS18LS")
    del layout["outer_pad_provenence"]
    layout["rows"][0]["field_shaping_strips"]["ac_padd"] = "GND"
    with pytest.raises(
        ValueError, match=r"layout\.rows\[0\]\.field_shaping_strips: .*ac_padd"
    ):
        validate_device_keys(data, "ATLAS18LS")


CNM_FIXTURE = Path(__file__).resolve().parents[1] / "field" / "cnm_marker_mesh.json"


def _load_with(loader: str, path: Path, device: dict) -> None:
    if loader == "device_json":
        device_json(path)
    else:
        Detector(path, device)


@pytest.mark.parametrize("loader", ["device_json", "Detector"])
@pytest.mark.parametrize(
    ("name", "section", "key"),
    [
        ("HPK-Si-PiN", "doping", "provenance"),
        ("HPK-Si-PiN", "doping", "profiles_cm3"),
        ("AlGaN_GaN_HEMT_TRANSPORT_V1", "doping.by_region.GaN_buffer", "provenance"),
        ("AlGaN_GaN_HEMT_TRANSPORT_V1", "doping.by_region.GaN_buffer", "profiles_cm3"),
    ],
)
def test_outer_edge_doping_keys_fail_outside_outer_edge_devices(
    tmp_path, loader, name, section, key
):
    device = device_json(name)
    target = device
    for part in section.split("."):
        target = target[part]
    target[key] = {"front": "0"} if key == "profiles_cm3" else "source note"
    path = tmp_path / f"{name}.json"
    path.write_text(json.dumps(device))

    with pytest.raises(ValueError) as exc:
        _load_with(loader, path, device)
    assert str(exc.value) == f"{path}: {section}: unknown key(s) {key}"


def test_an_empty_outer_edge_section_does_not_admit_outer_edge_doping() -> None:
    device = device_json("HPK-Si-PiN")
    device["outer_edge_section"] = {"comment": "only a note"}
    device["doping"]["provenance"] = "source note"
    with pytest.raises(ValueError, match=r"^HPK: doping: unknown key\(s\) provenance$"):
        validate_device_keys(device, "HPK")


def test_cnm_fixture_loads_with_its_outer_edge_doping(tmp_path) -> None:
    data = json.loads(CNM_FIXTURE.read_text(encoding="utf-8"))
    path = tmp_path / "cnm.json"
    path.write_text(json.dumps(data))

    assert device_json(path)["doping"] == data["doping"]
    device = Detector(path)
    assert device.doping["profiles_cm3"] == data["doping"]["profiles_cm3"]
    assert device.doping["Donors"].count(") + (") == 2
    assert device.doping["Acceptors"].count(") + (") == 4


@pytest.mark.parametrize("loader", ["device_json", "Detector"])
@pytest.mark.parametrize(
    ("section", "key", "value"),
    [
        ("outer_edge_section.mesh_lateral_spacing_um", "p_stop_width_um", 50),
        ("boundary_conditions.ports.bias_ring", "measurement_mode", "cv"),
        ("boundary_conditions.ports", "pad", {"dc": "ground", "signal": "readout", "provenance": "note"}),
        ("doping.profiles_cm3", "surface", "0"),
    ],
)
def test_cnm_fixed_sections_reject_extra_keys_at_load(tmp_path, loader, section, key, value):
    device = json.loads(CNM_FIXTURE.read_text(encoding="utf-8"))
    target = device
    for part in section.split("."):
        target = target[part]
    target[key] = value
    path = tmp_path / "cnm.json"
    path.write_text(json.dumps(device))

    with pytest.raises(ValueError) as exc:
        _load_with(loader, path, device)
    assert str(exc.value) == f"{path}: {section}: unknown key(s) {key}"


def test_a_file_made_ready_that_changed_since_is_not_handed_out(tmp_path: Path) -> None:
    mesh = tmp_path / "ready.msh"
    mesh.write_text("mesh A\n")
    ready = {"3d_column_series.msh": {"path": str(mesh), "sha256": hashlib.sha256(b"mesh A\n").hexdigest()}}
    detector = Detector("3d_column_series", files=ready)
    assert detector.file("3d_column_series.msh") == mesh

    mesh.write_text("mesh B\n")
    with pytest.raises(RuntimeError, match="is no longer the file it was made ready as"):
        detector.file("3d_column_series.msh")

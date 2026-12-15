import hashlib
import importlib.util
import io
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, Mock, call
from urllib.parse import unquote, urlsplit

import pytest

from raser.core.deposit import gdml
from raser.supports import paths


_PACKAGE = "raser.core.deposit.geant4"
_NAMESPACE = "http://service-spi.web.cern.ch/service-spi/app/releases/GDML/schema"
_XSI_NAMESPACE = "http://www.w3.org/2001/XMLSchema-instance"
_WRAPPER = "RASER_GDML_WRAPPER_WORLD"


def _capture_schema_read(importer: SimpleNamespace) -> list[tuple[bytes, bool]]:
    result: list[tuple[bytes, bool]] = []
    importer.parser.Read.side_effect = lambda name, validate: result.append(
        (Path(name).read_bytes(), validate)
    )
    return result


@pytest.mark.parametrize("directory", ["plain", "with space", "目录", "测试 目录", "a%#?"])
@pytest.mark.parametrize("prefix", ["xs", "xsi"])
@pytest.mark.parametrize("reference", ["gdml.xsd", "../gdml.xsd", "gdml.xsd?query#frag"])
def test_relative_schema_paths(tmp_path: Path, importer: SimpleNamespace, directory: str,
                               prefix: str, reference: str) -> None:
    folder = tmp_path / directory
    folder.mkdir()
    path = folder / "a.gdml"
    xml = (f'<gdml xmlns:{prefix}="{_XSI_NAMESPACE}" '
           f'{prefix}:noNamespaceSchemaLocation="{reference}">'
           '<structure><volume name="OrdinaryWorld"/></structure>'
           '<setup><world ref="OrdinaryWorld"/></setup></gdml>')
    raw = xml.encode()
    path.write_bytes(raw)
    captured = _capture_schema_read(importer)
    importer.construct(path, sha256=hashlib.sha256(raw).hexdigest(), validate=True)
    result, validate = captured[0]
    uri = ET.fromstring(result).get(f'{{{_XSI_NAMESPACE}}}noNamespaceSchemaLocation')
    assert uri is not None
    parts = urlsplit(uri)
    assert Path(unquote(parts.path)) == (folder / reference.split('?')[0]).resolve()
    assert parts.query == ('query' if '?' in reference else '')
    assert parts.fragment == ('frag' if '#' in reference else '')
    if directory in ('目录', '测试 目录') and not reference.startswith('../'):
        assert directory.replace(' ', '%20') in uri
    if directory == 'a%#?' and not reference.startswith('../'):
        assert 'a%25%23%3F' in uri
    assert validate is True
    assert path.read_bytes() == raw


@pytest.mark.parametrize('namespace', ['', f' xmlns="{_NAMESPACE}"'])
@pytest.mark.parametrize('reference', [None, 'https://example.com/a.xsd', 'file:///a.xsd', '/abs/gdml.xsd'])
def test_unchanged_schema_bytes(tmp_path: Path, importer: SimpleNamespace,
                                namespace: str, reference: str | None) -> None:
    attr = '' if reference is None else (
        f' xmlns:xsi="{_XSI_NAMESPACE}" xsi:noNamespaceSchemaLocation="{reference}"'
    )
    raw = (f'<gdml{namespace}{attr}>\n<!-- keep -->'
           '<structure><volume name="OrdinaryWorld"/></structure>'
           '<setup><world ref="OrdinaryWorld"/></setup></gdml>').encode()
    path = tmp_path / 'unchanged.gdml'
    path.write_bytes(raw)
    captured = _capture_schema_read(importer)
    importer.construct(path)
    assert captured == [(raw, False)]


@pytest.mark.parametrize('prefix', ['', 'g:'])
def test_multiple_schema_locations_and_namespace(tmp_path: Path, importer: SimpleNamespace,
                                                 prefix: str) -> None:
    folder = tmp_path / '测试 目录'
    folder.mkdir()
    path = folder / 'a.gdml'
    declaration = f'xmlns:{prefix[:-1]}' if prefix else 'xmlns'
    raw = (f'<{prefix}gdml {declaration}="{_NAMESPACE}" xmlns:xsi="{_XSI_NAMESPACE}" '
           'xsi:schemaLocation="urn:a gdml.xsd urn:b https://example.com/b.xsd">'
           f'<{prefix}structure><{prefix}volume name="OrdinaryWorld"/></{prefix}structure>'
           f'<{prefix}setup><{prefix}world ref="OrdinaryWorld"/></{prefix}setup></{prefix}gdml>').encode()
    path.write_bytes(raw)
    captured = _capture_schema_read(importer)
    importer.construct(path)
    result = captured[0][0]
    assert b'<ns0:gdml' not in result
    assert f'xmlns="{_NAMESPACE}"'.encode() in result
    tokens = ET.fromstring(result).attrib[f'{{{_XSI_NAMESPACE}}}schemaLocation'].split()
    assert len(tokens) == 4
    assert '测试%20目录' in tokens[1]
    assert tokens[3] == 'https://example.com/b.xsd'


@pytest.mark.parametrize('encoding', ['utf-8-sig', 'iso-8859-1', 'utf-16'])
def test_encoded_xml_with_doctype(tmp_path: Path, importer: SimpleNamespace, encoding: str) -> None:
    folder = tmp_path / '目录'
    folder.mkdir()
    path = folder / 'encoded.gdml'
    label = 'utf-8' if encoding == 'utf-8-sig' else encoding
    raw = (f'<?xml version="1.0" encoding="{label}"?>\n'
           '<!-- comment --><?example instruction?>'
           '<!DOCTYPE gdml [<!ENTITY world "OrdinaryWorld">]>'
           f'<gdml xmlns:xs="{_XSI_NAMESPACE}" xs:noNamespaceSchemaLocation="gdml.xsd">'
           '<structure><volume name="&world;"/></structure>'
           '<setup><world ref="&world;"/></setup></gdml>').encode(encoding)
    path.write_bytes(raw)
    captured = _capture_schema_read(importer)
    importer.construct(path)
    result = captured[0][0]
    assert b"encoding='utf-8'" in result
    assert '目录'.encode() in result
    volume = ET.fromstring(result).find('structure/volume')
    assert volume is not None and volume.get('name') == 'OrdinaryWorld'
    assert path.read_bytes() == raw


def test_schema_location_odd_tokens_and_prefix_shadowing(tmp_path: Path, importer: SimpleNamespace) -> None:
    path = tmp_path / 'shadow.gdml'
    raw = (f'<gdml xmlns:xs="{_XSI_NAMESPACE}" xs:schemaLocation="urn:a a.xsd odd" '
           'xs:noNamespaceSchemaLocation="gdml.xsd">'
           '<structure><volume name="OrdinaryWorld" xmlns:xs="http://example.com/other" '
           'xs:tag="keep"/></structure><setup><world ref="OrdinaryWorld"/></setup></gdml>').encode()
    path.write_bytes(raw)
    captured = _capture_schema_read(importer)
    importer.construct(path)
    root = ET.fromstring(captured[0][0])
    assert root.get(f'{{{_XSI_NAMESPACE}}}schemaLocation') == 'urn:a a.xsd odd'
    volume = root.find('structure/volume')
    assert volume is not None and volume.get('{http://example.com/other}tag') == 'keep'


def test_gdml_importer_has_no_stream_redirection() -> None:
    source = (Path(__file__).resolve().parents[3] / 'src/raser/core/deposit/geant4/g4_gdml_import.py').read_text()
    for forbidden in ('os.dup', 'dup2', 'redirect_stdout', 'redirect_stderr'):
        assert forbidden not in source


def test_gdml_search_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    roots = [tmp_path / "first", tmp_path / "second"]
    monkeypatch.setattr(paths, "component_roots", lambda: roots)
    with pytest.raises(ValueError, match=r"gdml\.file"):
        gdml.read_gdml({"file": ""})
    setting = {"file": "board.gdml"}
    legacy = roots[0] / "g4experiment/board.gdml"
    legacy.parent.mkdir(parents=True)
    legacy.write_text("<gdml/>")
    with pytest.raises(FileNotFoundError, match="g4setup"):
        gdml.read_gdml(setting)

    for folder in (roots[0] / "g4setup", roots[1], roots[0]):
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / "board.gdml"
        target.write_text("<gdml/>")
        assert gdml.read_gdml(setting)[0] == roots[0] / "g4setup/board.gdml"
    assert gdml.read_gdml({"file": str(legacy)})[0] == legacy


class Vector(tuple):
    def __new__(cls, x: float, y: float, z: float):
        return super().__new__(cls, (x, y, z))

    def __sub__(self, other):
        return Vector(self[0] - other[0], self[1] - other[1], self[2] - other[2])

    def x(self):
        return self[0]

    def y(self):
        return self[1]

    def z(self):
        return self[2]


class Volume(str):
    """A logical volume without daughters, named and compared as its name."""

    def GetName(self):
        return str(self)

    def GetNoDaughters(self):
        return 0


@pytest.fixture
def importer(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Exercise the real constructor with the Geant4 calls recorded in Python."""
    parser = Mock()
    parser.GetWorldVolume.return_value.GetLogicalVolume.return_value = Volume(
        "imported world"
    )
    parser.GetVolume.return_value = Volume("selected volume")
    rotation = MagicMock()
    inverse = rotation.inverse.return_value
    inverse.__mul__.return_value = Vector(2.0, 1.0, 0.5)
    placement = Mock()
    lengths = {"cm": 10.0, "um": 0.001, "micrometer": 0.001, "mm": 1.0, "km": 1e6}
    bindings = SimpleNamespace(
        include=Mock(),
        cppyy=SimpleNamespace(nullptr=object()),
        G4VUserDetectorConstruction=object,
        G4NistManager=SimpleNamespace(Instance=lambda: None),
        G4UserLimits=lambda step: step,
        G4VisAttributes=SimpleNamespace(GetInvisible=lambda: None),
        G4GDMLParser=lambda: parser,
        G4ThreeVector=Vector,
        G4RotationMatrix=lambda: rotation,
        G4PVPlacement=placement,
        G4UnitDefinition=SimpleNamespace(
            IsUnitDefined=lambda unit: unit in lengths or unit == "degree",
            GetCategory=lambda unit: "Angle" if unit == "degree" else "Length",
            GetValueOf=lengths.__getitem__,
        ),
        um=0.001,
        degree=1.0,
    )
    runtime = ModuleType(f"{_PACKAGE}.g4ppyy_runtime")
    setattr(runtime, "g4b", bindings)
    setattr(runtime, "volumes_to_geant4_on_error", lambda function: function)
    construction = ModuleType(f"{_PACKAGE}.detector_construction")

    class Detector:
        physical: dict[str, object]

        def create_world(self, material, half_side):
            self.physical["world"] = "RASER world"
            self.half_side = half_side

    setattr(construction, "GeneralDetectorConstruction", Detector)
    monkeypatch.setitem(sys.modules, runtime.__name__, runtime)
    monkeypatch.setitem(sys.modules, construction.__name__, construction)
    spec = importlib.util.find_spec(f"{_PACKAGE}.g4_gdml_import")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    content_center = Mock(return_value=[12000, 0, 5000])
    monkeypatch.setattr(module, "_content_center_um", content_center)
    monkeypatch.setattr(
        module.GDMLDetectorConstruction,
        "_build_raser_detector_and_objects",
        lambda *args: None,
    )

    def construct(
        path: Path, setup: dict[str, object] | None = None, **settings: object
    ):
        device = SimpleNamespace(l_x=100, l_y=100, l_z=50, direct_edep=False)
        configuration = {
            "world": "G4_Galactic",
            "geant4_model": "gdml_import",
            "gdml": {"file": str(path), **settings},
            **(setup or {}),
        }
        return module.GDMLDetectorConstruction(device, configuration, "Si")

    return SimpleNamespace(
        construct=construct,
        parser=parser,
        rotation=rotation,
        placement=placement,
        content_center=content_center,
        inverse=inverse,
        nullptr=bindings.cppyy.nullptr,
    )


def _sample(
    path: Path,
    *,
    namespace: str = "",
    world: str = "OrdinaryWorld",
    other_setup: str = "",
    position: str = '<position unit="cm" x="2" z="0.5"/>',
) -> Path:
    xml = f"""
    <gdml>
      <!-- {_WRAPPER} <volume name="CommentVolume"/> -->
      <define>
        {position}
        <position unit="micrometer" x="4000" y="2000"/>
        <position y="-2"/>
      </define>
      <structure>
        <volume name = 'Selected'><materialref ref="G4_AIR"/></volume>
        <volume name="OrdinaryWorld"/>
        <volume name="{_WRAPPER}"/>
      </structure>
      {other_setup}
      <setup name="Default"><world ref = '{world}' /></setup>
    </gdml>
    """
    if namespace == "default":
        xml = xml.replace("<gdml>", f'<gdml xmlns="{_NAMESPACE}">')
    elif namespace == "prefixed":
        xml = re.sub(r"<(/?)([a-z]+)(?=[\s/>])", r"<\1g:\2", xml)
        xml = xml.replace("<g:gdml>", f'<g:gdml xmlns:g="{_NAMESPACE}">')
    path.write_text(xml, encoding="utf-8")
    return path


@pytest.mark.parametrize("namespace", ["", "default", "prefixed"])
def test_places_selected_volume_with_pose_despite_wrapper_name_elsewhere(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    importer: SimpleNamespace,
    namespace: str,
) -> None:
    path = _sample(
        tmp_path / "assembly.gdml",
        namespace=namespace,
        other_setup=f'<setup name="Alternate"><world ref="{_WRAPPER}"/></setup>',
    )
    original = path.read_bytes()
    digest = hashlib.sha256(original).hexdigest()
    read_bytes = Path.read_bytes
    reads = []

    def replace_after_read(source):
        data = read_bytes(source)
        if source == path:
            reads.append(source)
            source.write_bytes(b"<changed/>")
        return data

    monkeypatch.setattr(Path, "read_bytes", replace_after_read)
    parse = Mock(wraps=ET.iterparse)
    monkeypatch.setattr(ET, "iterparse", parse)

    def inspect_native_input(filename: str, validate: bool) -> None:
        assert Path(filename) != path
        assert path.read_text() == "<changed/>"
        if namespace == "prefixed":
            text = Path(filename).read_text(encoding="utf-8")
            assert f'<gdml xmlns="{_NAMESPACE}">' in text
            assert '<position unit="cm"' in text
            assert "<g:" not in text
        else:
            assert Path(filename).read_bytes() == original

    importer.parser.Read.side_effect = inspect_native_input
    detector = importer.construct(
        path,
        sha256=digest,
        top_volume="Selected",
        position_um=[15000, 4000, 9000],
        rotation_xyz=[10, 20, 90],
    )

    assert reads == [path]
    stream = parse.call_args.args[0]
    assert isinstance(stream, io.BytesIO)
    assert stream.getvalue() == original
    parse.assert_called_once_with(stream, events=("start-ns", "end"))
    filename, validate = importer.parser.Read.call_args.args
    importer.parser.Read.assert_called_once()
    assert validate is False
    assert not Path(filename).exists()
    importer.parser.GetVolume.assert_called_once_with("Selected")
    importer.parser.GetWorldVolume.assert_not_called()
    importer.content_center.assert_called_once_with("selected volume")
    assert detector.physical["world"] == "RASER world"
    assert detector.rotation is importer.rotation
    assert importer.rotation.method_calls == [
        call.rotateX(10),
        call.rotateY(20),
        call.rotateZ(90),
        call.inverse(),
    ]
    importer.inverse.__mul__.assert_called_once_with((12.0, 0.0, 5.0))
    importer.placement.assert_called_once_with(
        importer.rotation,
        (13.0, 3.0, 8.5),
        "ImportedGDML",
        "selected volume",
        "RASER world",
        False,
        0,
        False,
    )


def test_changed_or_removed_gdml_fails_before_xml_or_native_read(
    tmp_path: Path, importer: SimpleNamespace
) -> None:
    path = _sample(tmp_path / "assembly.gdml")
    expected = hashlib.sha256(path.read_bytes()).hexdigest()
    path.write_bytes(b"not even XML")
    actual = hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match=f"{expected}.*{actual}"):
        importer.construct(path, sha256=expected)
    path.unlink()
    with pytest.raises(FileNotFoundError, match=path.name):
        importer.construct(path, sha256=expected)
    importer.parser.Read.assert_not_called()


def test_places_the_imported_world_when_top_volume_is_omitted(
    tmp_path: Path, importer: SimpleNamespace
) -> None:
    path = _sample(tmp_path / "assembly.gdml", position='<position x="expression"/>')
    path.write_text(path.read_text().replace('name="Default"', 'name="OnlySetup"'))
    detector = importer.construct(path, auto_center=False)

    assert detector.physical["world"] == "RASER world"
    assert detector.logical["ImportedGDML"] == "imported world"
    importer.parser.GetVolume.assert_not_called()
    importer.content_center.assert_not_called()
    importer.rotation.rotateX.assert_not_called()
    assert detector.rotation is None
    assert importer.placement.call_args.args[0] is importer.nullptr
    assert importer.placement.call_args.args[1] == (0.0, 0.0, 0.0)


def test_adopts_only_the_selected_wrapper_world(
    tmp_path: Path, importer: SimpleNamespace
) -> None:
    path = _sample(tmp_path / "assembly.gdml", world=_WRAPPER)
    world = Mock(**{"GetNoDaughters.return_value": 0})
    importer.parser.GetWorldVolume.return_value.GetLogicalVolume.return_value = world
    detector = importer.construct(path, top_volume="unused", position_um=[1, 2, 3])

    assert detector.logical["world"] is world
    assert detector.physical["world"] is importer.parser.GetWorldVolume.return_value
    importer.parser.GetVolume.assert_not_called()
    importer.placement.assert_not_called()


@pytest.mark.parametrize(
    ("settings", "message"),
    [
        ({"top_volume": "CommentVolume"}, r"gdml.top_volume 'CommentVolume'"),
        ({"top_volume": "G4_AIR"}, r"gdml.top_volume 'G4_AIR'"),
        (
            {"position_um": [1, float("inf"), 3]},
            r"gdml.position_um must have three finite",
        ),
        ({"position_um": [1, True, 3]}, r"gdml.position_um must have three finite"),
        ({"position_um": [1, 10**400, 3]}, r"gdml.position_um must have three finite"),
        (
            {"rotation_xyz": [0, float("nan"), 0]},
            r"gdml.rotation_xyz must have three finite",
        ),
        ({"rotation_xyz": [90]}, r"gdml.rotation_xyz must have three finite"),
        ({"rotation_xyz": "000"}, r"gdml.rotation_xyz must have three finite"),
    ],
)
def test_rejects_invalid_placement_before_native_read(
    tmp_path: Path, importer: SimpleNamespace, settings: dict[str, object], message: str
) -> None:
    path = _sample(tmp_path / "assembly.gdml")
    with pytest.raises(ValueError, match=message):
        importer.construct(path, **settings)
    importer.parser.Read.assert_not_called()


@pytest.mark.parametrize(
    ("position", "message"),
    [
        ('<position unit="degree" x="1"/>', "unknown position unit 'degree'"),
        ('<position unit="" x="1"/>', "unknown position unit ''"),
        ('<position unit="cm" x="nan"/>', "non-finite position"),
        ('<position unit="km" x="1e300"/>', "non-finite position"),
        ('<position x="expression"/>', "non-numeric position"),
    ],
)
def test_rejects_invalid_auto_center_coordinates(
    tmp_path: Path, importer: SimpleNamespace, position: str, message: str
) -> None:
    path = _sample(tmp_path / "assembly.gdml", position=position)
    with pytest.raises(ValueError, match=message):
        importer.construct(path)
    importer.parser.Read.assert_not_called()


@pytest.mark.parametrize(
    ("setup", "settings", "message"),
    [
        (
            {},
            {"auto_center": "flase"},
            "gdml.auto_center has invalid boolean value 'flase'",
        ),
        (
            {},
            {"auto_center": float("nan")},
            "gdml.auto_center has invalid boolean value nan",
        ),
        ({}, {"validate": "maybe"}, "gdml.validate has invalid boolean value 'maybe'"),
        (
            {"visualization": {"hide_device": "ture"}},
            {},
            "visualization.hide_device has invalid boolean value 'ture'",
        ),
    ],
)
def test_rejects_a_switch_that_is_not_a_boolean_word(
    tmp_path: Path,
    importer: SimpleNamespace,
    setup: dict[str, object],
    settings: dict[str, object],
    message: str,
) -> None:
    path = _sample(tmp_path / "assembly.gdml")
    with pytest.raises(ValueError, match=message):
        importer.construct(path, setup=setup, **settings)


def test_world_reference_must_name_a_structure_volume(
    tmp_path: Path, importer: SimpleNamespace
) -> None:
    path = _sample(tmp_path / "assembly.gdml", world="G4_AIR")
    with pytest.raises(ValueError, match="GDML setup/world 'G4_AIR' is not a volume"):
        importer.construct(path)
    importer.parser.Read.assert_not_called()


def test_parser_failure_to_find_an_explicit_top_volume_never_falls_back(
    tmp_path: Path, importer: SimpleNamespace
) -> None:
    path = _sample(tmp_path / "assembly.gdml")
    importer.parser.GetVolume.return_value = None
    with pytest.raises(
        ValueError, match="gdml.top_volume 'Selected' is not a logical volume"
    ):
        importer.construct(path, top_volume="Selected")
    importer.parser.GetWorldVolume.assert_not_called()
    importer.placement.assert_not_called()


def test_explicit_world_half_size_must_be_positive_and_finite(
    tmp_path: Path, importer: SimpleNamespace
) -> None:
    path = _sample(tmp_path / "assembly.gdml")
    for half_side in (0, -1, float("inf")):
        with pytest.raises(
            ValueError, match="world_half_size_um must be a positive finite number"
        ):
            importer.construct(path, setup={"world_half_size_um": half_side})
    importer.parser.Read.assert_not_called()
    detector = importer.construct(path, setup={"world_half_size_um": 50_000})
    assert detector.half_side == 50_000

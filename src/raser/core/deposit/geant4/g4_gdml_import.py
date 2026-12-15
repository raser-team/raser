"""
Description: Import external GDML geometry for RASER.
Version 1.4: adds an assembly-visualization mode on top of the stable world-as-world
implementation. It can separately style the imported PCB geometry and the RASER
Device volume so both can be inspected together in Geant4.
"""

import inspect
import io
import itertools
import math
import operator
import os
import re
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from urllib.parse import unquote, unquote_to_bytes, urlsplit, urlunsplit

from raser.core.deposit.geant4.g4ppyy_runtime import g4b, volumes_to_geant4_on_error

from ..along_beam import objects_of
from ..gdml import read_gdml
from ..simulate_deposits import WORLD_HALF_SIDE, world_half_side
from ..vis_focus import geant4_volumes
from .detector_construction import GeneralDetectorConstruction

g4b.include('G4UnitsTable.hh')

WRAPPER_WORLD_NAME = 'RASER_GDML_WRAPPER_WORLD'
WRAPPER_BOX_NAME = 'RASER_GDML_WRAPPER_BOX'
WRAPPER_IMPORTED_PV_NAME = 'RASER_GDML_IMPORTED_ASSEMBLY_PV'

XSI_NS = 'http://www.w3.org/2001/XMLSchema-instance'


def _path_to_file_uri(path: Path) -> str:
    def decode(match: re.Match[str]) -> str:
        encoded = match.group()
        try:
            value = unquote_to_bytes(encoded).decode('utf-8')
        except UnicodeDecodeError:
            return encoded
        return ''.join(
            ''.join(f'%{byte:02X}' for byte in ch.encode('utf-8'))
            if ch.isspace() or ord(ch) < 0xA0 else ch
            for ch in value
        )

    return re.sub(r'(?:%[89A-Fa-f][0-9A-Fa-f])+', decode, path.as_uri())


def _resolve_relative_schema_uri(token: str, base_dir: Path) -> str:
    parsed = urlsplit(token)
    decoded_path = unquote(parsed.path)
    if not token or not parsed.path or parsed.scheme or parsed.netloc or os.path.isabs(token) or os.path.isabs(decoded_path):
        return token
    uri = _path_to_file_uri((base_dir / decoded_path).resolve())
    return urlunsplit((*urlsplit(uri)[:3], parsed.query, parsed.fragment))


def _rewrite_no_namespace_value(value: str, base_dir: Path) -> tuple[str, bool]:
    token = value.strip(' \t\r\n')
    rewritten = _resolve_relative_schema_uri(token, base_dir)
    if rewritten == token:
        return value, False
    start = len(value) - len(value.lstrip(' \t\r\n'))
    return value[:start] + rewritten + value[start + len(token):], True


def _rewrite_schema_location_value(value: str, base_dir: Path) -> tuple[str, bool]:
    tokens = list(re.finditer(r'[^ \t\r\n]+', value))
    if not tokens or len(tokens) % 2:
        return value, False
    parts: list[str] = []
    end = 0
    changed = False
    for token in tokens[1::2]:
        original = token.group()
        rewritten = _resolve_relative_schema_uri(original, base_dir)
        changed |= rewritten != original
        parts.extend((value[end:token.start()], rewritten))
        end = token.end()
    return ''.join((*parts, value[end:])), changed


def _rewrite_root_attrib(attrib: dict[str, str], base_dir: Path) -> bool:
    changed = False
    for name, rewrite in (
        ('noNamespaceSchemaLocation', _rewrite_no_namespace_value),
        ('schemaLocation', _rewrite_schema_location_value),
    ):
        key = f'{{{XSI_NS}}}{name}'
        if key in attrib:
            value, rewritten = rewrite(attrib[key], base_dir)
            if rewritten:
                attrib[key] = value
                changed = True
    return changed


def gdml_world_half_side(my_d, configuration):
    """Half the side [um] of the cube of the Geant4 world, centred where
    the device's face z = 0 has its middle.

    It is WORLD_HALF_SIDE, unless the device or a point the source starts
    from (par_in, of every particle, widened by par_radius) reaches farther along x, y or z: then
    it is twice that reach, so that the world holds them with room around.
    """
    reach = max(my_d.l_x / 2, my_d.l_y / 2, my_d.l_z)
    radius = configuration.get("par_radius", 0)
    for one in (configuration, *configuration.get("particles", ())):
        if "par_in" in one:
            reach = max(reach, *(abs(c) + radius for c in one["par_in"]))
    return WORLD_HALF_SIDE if reach <= WORLD_HALF_SIDE else 2 * reach


def _as_bool(value, default=False, *, key):
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError(f"{key} has invalid boolean value {value!r}")
        return bool(value)
    text = str(value).strip().lower()
    if text in {'1', 'true', 'yes', 'y', 'on'}:
        return True
    if text in {'0', 'false', 'no', 'n', 'off'}:
        return False
    raise ValueError(f"{key} has invalid boolean value {value!r}")


def _gdml_world_and_volumes(
    root: ET.Element, namespace: str, path: str
) -> tuple[str, set[str]]:
    setups = root.findall(f'{namespace}setup')
    # Match G4GDMLParser.GetWorldVolume(): the sole setup or the named Default.
    if len(setups) != 1:
        setups = [setup for setup in setups if setup.get('name') == 'Default']
    if len(setups) != 1:
        raise ValueError(f"GDML file {path} must have one setup or one setup named 'Default'")
    worlds = setups[0].findall(f'{namespace}world')
    world = worlds[0].get('ref') if len(worlds) == 1 else None
    if not world:
        raise ValueError(f"GDML file {path} must have one setup/world with a ref")
    volumes = {
        name
        for volume in root.findall(f'{namespace}structure/{namespace}volume')
        if (name := volume.get('name')) is not None
    }
    if world not in volumes:
        raise ValueError(f"GDML setup/world {world!r} is not a volume of {path}")
    return world, volumes


def _content_center_um(logical):
    """The centre [um] of the box, in the coordinates of the logical volume,
    around its daughters as they are placed (Geant4's BoundingLimits of each,
    turned and moved), or around its own solid when it has none."""
    low, high = g4b.G4ThreeVector(), g4b.G4ThreeVector()
    daughters = [logical.GetDaughter(i) for i in range(logical.GetNoDaughters())]
    corners = []
    for volume in daughters or [None]:
        solid = (volume.GetLogicalVolume() if volume else logical).GetSolid()
        solid.BoundingLimits(low, high)
        for x, y, z in itertools.product(*zip((low.x(), low.y(), low.z()),
                                              (high.x(), high.y(), high.z()))):
            corner = g4b.G4ThreeVector(x, y, z)
            if volume:
                corner = volume.GetObjectRotationValue() * corner + volume.GetObjectTranslation()
            corners.append((corner.x(), corner.y(), corner.z()))
    return [(min(c) + max(c)) / 2.0 / g4b.um for c in zip(*corners)]


def _logical_names(logical) -> list[str]:
    """The names Geant4 gives `logical` and every logical volume below it,
    each volume once. G4GDMLParser.Read strips the 0x... suffix of a GDML
    name, so these, not the names in the XML, are the names the steps see.
    The volumes visited are held until the end: cppyy makes a new proxy for
    each daughter, and the id of a proxy freed would come back for another
    volume."""
    names: list[str] = []
    visited: dict[int, Any] = {}
    todo = [logical]
    while todo:
        one = todo.pop()
        if id(one) in visited:
            continue
        visited[id(one)] = one
        names.append(str(one.GetName()))
        count = one.GetNoDaughters()
        if isinstance(count, bool):
            raise TypeError(f"GetNoDaughters() of {names[-1]!r} gave the bool {count!r}")
        todo.extend(one.GetDaughter(i).GetLogicalVolume() for i in range(operator.index(count)))
    return names


def _validate_gdml_positions(root: ET.Element, namespace: str, path: str) -> None:
    units = g4b.G4UnitDefinition
    for position in root.iter(f'{namespace}position'):
        unit = position.get('unit', 'mm')
        if not units.IsUnitDefined(unit) or units.GetCategory(unit) != 'Length':
            raise ValueError(f"GDML file {path} has unknown position unit {unit!r}")
        scale = units.GetValueOf(unit) / g4b.um
        for axis in ('x', 'y', 'z'):
            value = position.get(axis)
            if value is None:
                continue
            try:
                coordinate = float(value) * scale
            except ValueError as error:
                raise ValueError(
                    f"GDML file {path} has non-numeric position {axis}={value!r}; "
                    "set gdml.auto_center to false and supply gdml.position_um"
                ) from error
            if not math.isfinite(coordinate):
                raise ValueError(f"GDML file {path} has non-finite position {axis}={value!r} in {unit}")


def _finite_number(value: object, error_message: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError(error_message)
    try:
        number = float(value)
    except (ValueError, OverflowError) as error:
        raise ValueError(error_message) from error
    if not math.isfinite(number):
        raise ValueError(error_message)
    return number


def _placement_vector(value: object, key: str) -> list[float]:
    message = f"gdml.{key} must have three finite numbers, got {value!r}"
    if not isinstance(value, (tuple, list)) or len(value) != 3:
        raise ValueError(message)
    return [_finite_number(component, message) for component in value]


def _slots_form(devices, layout, g4_dic, maxStep=0.5):
    pass


def _single_device_form(my_d, g4_dic, detector_material, maxStep=0.5):
    pass


_SLOTS_ONLY = frozenset(("devices", "layout"))
_SINGLE_ONLY = frozenset(("my_d", "detector_material"))


def _bind_construction(arguments: tuple, keywords: dict) -> tuple[bool, dict]:
    """Whether the arguments of GDMLDetectorConstruction are of the
    single-device form, and the arguments by name, with the defaults."""
    if keywords.keys() & _SLOTS_ONLY and keywords.keys() & _SINGLE_ONLY:
        raise TypeError(
            "GDMLDetectorConstruction takes (devices, layout, g4_dic, maxStep) or "
            "(my_d, g4_dic, detector_material, maxStep), not arguments of both, "
            f"got the keywords {sorted(keywords)}"
        )
    if keywords.keys() & _SINGLE_ONLY:
        single = True
    elif keywords.keys() & _SLOTS_ONLY:
        single = False
    else:
        single = bool(arguments) and not isinstance(arguments[0], Mapping)
    form = _single_device_form if single else _slots_form
    bound = inspect.signature(form).bind(*arguments, **keywords)
    bound.apply_defaults()
    first = bound.arguments["my_d" if single else "devices"]
    if isinstance(first, Mapping) == single:
        raise TypeError(
            "GDMLDetectorConstruction takes a mapping of devices with a layout, "
            f"or one device with its detector_material, got {type(first).__name__} "
            f"for {'my_d' if single else 'devices'}"
        )
    return single, dict(bound.arguments)


class GDMLDetectorConstruction(GeneralDetectorConstruction):
    """
    Stable external-GDML detector construction for RASER, with two modes:

    1) Production-stable mode (default)
       - For wrapper-patched GDML, use the imported GDML world directly as the
         Geant4 world. This removes the sibling-overlap warning that happens when
         a wrapper G4Box is placed next to Device:0.

    2) Assembly-visualization mode
       - Still uses the stable world-as-world behaviour, but additionally:
         * recursively forces imported GDML geometry to be visible
         * separately styles or hides the RASER Device volume
       - This is intended for joint Device+PCB geometry inspection in OpenGL,
         not for final physics production.
    """

    @volumes_to_geant4_on_error
    def __init__(self, *arguments, **keywords):
        """The GDML geometry with the slots of `layout`, each holding the
        active layer of its device of `devices`, and the objects of the
        g4setup `g4_dic`, as GeneralDetectorConstruction builds them; the
        GDML file gives the world (wrapper-world mode) or a volume placed in
        it (placement mode). No placement checks for overlaps: the items of
        along_beam do not overlap (`parse_along_beam`), and an imported CAD
        mesh would be reported as overlapping where it is not.

        Called as (devices, layout, g4_dic, maxStep=0.5), or in the
        single-device form (my_d, g4_dic, detector_material, maxStep=0.5),
        each by position or keyword; the single-device form builds one box
        named Device, its face z = 0 at the origin. Arguments of both forms
        together are a TypeError."""
        single, bound = _bind_construction(arguments, keywords)
        if single:
            self._init_single(**bound)
            return
        super().__init__(
            bound["devices"], bound["layout"], bound["g4_dic"], bound["maxStep"],
            check_overlaps=False,
        )
        self._configure_visualization(bound["layout"])

    def _build_world(self, layout, g4_dic):
        raser_volumes = set(geant4_volumes(layout, objects_of(g4_dic))) - {'world'}

        def half_side():
            return max(
                world_half_side(layout, g4_dic),
                *(gdml_world_half_side(slot, g4_dic) for slot in layout.slots),
            )

        self._import_gdml(g4_dic, half_side, raser_volumes)

    def _init_single(self, my_d, g4_dic, detector_material, maxStep):
        # Initialize the Geant4 base without building the along_beam geometry.
        super(GeneralDetectorConstruction, self).__init__()
        self.solid = {}
        self.logical = {}
        self.physical = {}
        # Geant4 keeps only a pointer to each G4VisAttributes; they live as
        # long as the geometry does.
        self.visuals = []
        self.materials = {}
        self.checkOverlaps = False
        self.nist = g4b.G4NistManager.Instance()
        self.geant4_model = g4_dic['geant4_model']
        self._import_gdml(g4_dic, lambda: gdml_world_half_side(my_d, g4_dic), {'Device'})

        self._build_raser_detector_and_objects(my_d, g4_dic, detector_material)
        self._configure_visualization()

        self.maxStep = maxStep * g4b.um
        self.fStepLimit = g4b.G4UserLimits(self.maxStep)
        if 'Device' in self.logical:
            self.logical['Device'].SetUserLimits(self.fStepLimit)

    def _import_gdml(self, g4_dic, half_side, raser_volumes):
        """Read the GDML file of g4_dic["gdml"] and build the world from it:
        its world in wrapper-world mode, else a cube of half_side() [um] (or
        world_half_size_um) with the imported volume placed in it. A GDML
        volume or the placement named as a volume RASER builds
        (`raser_volumes`) would take the steps of that slot or object: a
        ValueError before Geant4 reads the file, and, for the names Geant4
        gives the imported volumes once it has read it, a ValueError before
        they are placed or made the world."""
        self.diamond_built = False
        self.g4_dic = g4_dic
        self.gdml_cfg = g4_dic.get('gdml', {})
        self.visual_cfg = g4_dic.get('visualization', {})
        self.imported_parser = None
        self._placement_name = None
        self._raser_volumes = raser_volumes

        path, raw, _ = read_gdml(self.gdml_cfg)
        self.gdml_path = str(path)
        root: ET.Element | None = None
        prefixed_uris = set()
        for event, item in ET.iterparse(io.BytesIO(raw), events=('start-ns', 'end')):
            if event == 'start-ns':
                declared_prefix, uri = cast(tuple[str, str], item)
                if declared_prefix:
                    prefixed_uris.add(uri)
            else:
                root = item  # the final end event closes the root element
        assert root is not None
        prefix, separator, tag = root.tag.rpartition('}')
        if tag != 'gdml':
            raise ValueError(f"GDML file {self.gdml_path} must have a gdml root")
        namespace = prefix + separator
        parser_namespace = namespace if namespace[1:-1] in prefixed_uris else ''
        world, volumes = _gdml_world_and_volumes(root, namespace, self.gdml_path)
        if clash := sorted(volumes & raser_volumes):
            raise ValueError(
                f"GDML file {self.gdml_path} has the volumes {clash}, which are also "
                "slots or objects of the g4setup; rename them"
            )
        self._world_from_gdml = False

        if world == WRAPPER_WORLD_NAME:
            parser = self._read_gdml(root, namespace, parser_namespace, raw)
            self._use_imported_world_as_world(parser)
        else:
            top_volume = self.gdml_cfg.get('top_volume')
            if top_volume is not None and (not isinstance(top_volume, str) or top_volume not in volumes):
                raise ValueError(f"gdml.top_volume {top_volume!r} is not a volume of {self.gdml_path}")
            placement_name = self.gdml_cfg.get('placement_name', 'ImportedGDML')
            if not isinstance(placement_name, str) or not placement_name.strip():
                raise ValueError(f"gdml.placement_name must be a non-empty name, got {placement_name!r}")
            if placement_name == 'world':
                raise ValueError("gdml.placement_name 'world' is the name of the world RASER builds")
            if placement_name in raser_volumes:
                raise ValueError(
                    f"gdml.placement_name {placement_name!r} is also a slot or object of the g4setup"
                )
            zero = (0.0, 0.0, 0.0)
            position_um = _placement_vector(self.gdml_cfg.get('position_um', zero), 'position_um')
            rotation_xyz = _placement_vector(self.gdml_cfg.get('rotation_xyz', zero), 'rotation_xyz')
            auto_center = _as_bool(self.gdml_cfg.get('auto_center', True), True, key='gdml.auto_center')
            if auto_center:
                _validate_gdml_positions(root, namespace, self.gdml_path)
            if 'world_half_size_um' in g4_dic:
                raw_size = g4_dic['world_half_size_um']
                message = f"world_half_size_um must be a positive finite number, got {raw_size!r}"
                half_size_um = _finite_number(raw_size, message)
                if half_size_um <= 0:
                    raise ValueError(message)
            else:
                half_size_um = half_side()
            self.create_world(g4_dic['world'], half_size_um)
            parser = self._read_gdml(root, namespace, parser_namespace, raw)
            self._import_gdml_geometry_as_placement(parser, top_volume, position_um, rotation_xyz, auto_center)
            self._placement_name = placement_name

    def _build_raser_detector_and_objects(self, my_d, g4_dic, detector_material):
        # the device is the box l_x x l_y x l_z with its face z = 0 at the origin
        self.create_box(
            'Device',
            self.device_material(detector_material, direct_edep=my_d.direct_edep),
            (my_d.l_x, my_d.l_y, my_d.l_z),
            (0, 0, my_d.l_z / 2.0),
            [1, 0, 0],
        )
        if g4_dic.get('objects'):
            raise ValueError(
                "the objects of a g4setup of geant4_model 'gdml_import' have no place: "
                "the GDML file holds the surroundings"
            )

    def _make_vis_attr(self, rgba, wireframe=False, solid=False):
        if rgba is None or len(rgba) != 4:
            rgba = [0.20, 0.85, 0.25, 1.00]
        colour = g4b.G4Colour(float(rgba[0]), float(rgba[1]), float(rgba[2]), float(rgba[3]))
        attr = g4b.G4VisAttributes(colour)
        attr.SetVisibility(True)
        if wireframe:
            attr.SetForceWireframe(True)
        if solid:
            attr.SetForceSolid(True)
        self.visuals.append(attr)
        return attr

    def _apply_vis_recursive(self, logical_volume, vis_attr, visited=None, include_root=True):
        if logical_volume is None:
            return
        if visited is None:
            visited = set()
        key = ( int(logical_volume.__hash__()) if hasattr(logical_volume, '__hash__') else id(logical_volume))
        if key in visited:
            return
        visited.add(key)

        if include_root:
            try:
                logical_volume.SetVisAttributes(vis_attr)
            except Exception:
                pass

        try:
            n = logical_volume.GetNoDaughters()
        except Exception:
            n = 0
        for i in range(int(n)):
            try:
                daughter = logical_volume.GetDaughter(i)
                child_logical = daughter.GetLogicalVolume()
            except Exception:
                continue
            try:
                child_logical.SetVisAttributes(vis_attr)
            except Exception:
                pass
            self._apply_vis_recursive(child_logical, vis_attr, visited, include_root=False)

    def _configure_visualization(self, layout=None):
        """Style the imported geometry and the active layers. The imported_*
        settings reach the imported volumes only: the placed volume and what
        it holds, or, in wrapper-world mode, the daughters of the world that
        RASER did not build. The device_* settings reach every slot of
        `layout`, or the box Device of the single-device form."""
        if not self.visual_cfg:
            return

        imported_visible = _as_bool(self.visual_cfg.get('imported_visible', True), True, key='visualization.imported_visible')
        imported_wireframe = _as_bool(self.visual_cfg.get('imported_force_wireframe', True), True, key='visualization.imported_force_wireframe')
        imported_solid = _as_bool(self.visual_cfg.get('imported_force_solid', not imported_wireframe), not imported_wireframe, key='visualization.imported_force_solid')
        imported_rgba = self.visual_cfg.get('imported_colour_rgba', [0.20, 0.85, 0.85, 1.00])

        device_visible = _as_bool(self.visual_cfg.get('device_visible', True), True, key='visualization.device_visible')
        hide_device = _as_bool(self.visual_cfg.get('hide_device', False), False, key='visualization.hide_device')
        device_wireframe = _as_bool(self.visual_cfg.get('device_force_wireframe', False), False, key='visualization.device_force_wireframe')
        device_solid = _as_bool(self.visual_cfg.get('device_force_solid', not device_wireframe), not device_wireframe, key='visualization.device_force_solid')
        device_rgba = self.visual_cfg.get('device_colour_rgba', [1.00, 0.10, 0.10, 0.35])

        if imported_visible:
            imported_attr = self._make_vis_attr(imported_rgba, wireframe=imported_wireframe, solid=imported_solid)
            if layout is not None and self._placement_name is not None:
                self._apply_vis_recursive(self.logical[self._placement_name], imported_attr)
                print('[RASER][GDML][VIS] Forced imported GDML geometry to be visible for assembly inspection.')
            elif 'world' in self.logical and self.logical['world'] is not None:
                # Keep the wrapper world itself invisible, but force all imported daughters visible.
                try:
                    self.logical['world'].SetVisAttributes(g4b.G4VisAttributes.GetInvisible())
                except Exception:
                    pass
                if layout is None:
                    self._apply_vis_recursive(self.logical['world'], imported_attr, include_root=False)
                else:
                    world = self.logical['world']
                    for i in range(int(world.GetNoDaughters())):
                        child = world.GetDaughter(i).GetLogicalVolume()
                        if str(child.GetName()) not in self._raser_volumes:
                            self._apply_vis_recursive(child, imported_attr)
                print('[RASER][GDML][VIS] Forced imported GDML geometry to be visible for assembly inspection.')

        names = ['Device'] if layout is None else [slot.name for slot in layout.slots]
        for name in names:
            if name not in self.logical:
                continue
            if hide_device or not device_visible:
                try:
                    self.logical[name].SetVisAttributes(g4b.G4VisAttributes.GetInvisible())
                    print(f'[RASER][GDML][VIS] {name} volume hidden.')
                except Exception:
                    pass
            else:
                try:
                    device_attr = self._make_vis_attr(device_rgba, wireframe=device_wireframe, solid=device_solid)
                    self.logical[name].SetVisAttributes(device_attr)
                    print(f'[RASER][GDML][VIS] {name} volume styled for joint Device+PCB inspection.')
                except Exception:
                    pass

    def _read_gdml(self, root: ET.Element, namespace: str, parser_namespace: str, raw: bytes):
        validate = _as_bool(self.gdml_cfg.get('validate', False), False, key='gdml.validate')
        parser = g4b.G4GDMLParser()
        parser.SetOverlapCheck(False)
        schema_rewritten = _rewrite_root_attrib(root.attrib, Path(self.gdml_path).parent)
        if parser_namespace or schema_rewritten:
            # Geant4 matches element names literally. Keep the URI as a default
            # namespace so the GDML element names reach it without a prefix.
            if namespace:
                for element in root.iter():
                    element.tag = element.tag.removeprefix(namespace)
                root.set('xmlns', namespace[1:-1])
            raw = ET.tostring(root, encoding='utf-8', xml_declaration=True)
        with TemporaryDirectory(prefix='raser-gdml-') as directory:
            path = Path(directory) / Path(self.gdml_path).name
            path.write_bytes(raw)
            parser.Read(str(path), validate)
        self.imported_parser = parser
        return parser

    def _use_imported_world_as_world(self, parser):
        imported_world = parser.GetWorldVolume()
        if not imported_world:
            raise RuntimeError('GDML wrapper world mode selected, but parser.GetWorldVolume() returned None.')
        self._refuse_raser_names(imported_world.GetLogicalVolume(), self._raser_volumes)

        self.physical['world'] = imported_world
        self.logical['world'] = imported_world.GetLogicalVolume()

        try:
            self.solid['world'] = self.logical['world'].GetSolid()
        except Exception:
            self.solid['world'] = None
        self.logical['world'].SetVisAttributes(g4b.G4VisAttributes.GetInvisible())
        self._world_from_gdml = True
        print('[RASER][GDML] Using imported GDML wrapper world as the main Geant4 world. '
              'This avoids placing PCB_Readout as a sibling G4Box around Device:0.')

    def _refuse_raser_names(self, logical, forbidden):
        """A ValueError when Geant4 named a volume it read from the GDML file,
        `logical` or one below it, as a volume RASER builds (`forbidden`): its
        steps would be taken as those of that slot or object."""
        if clash := sorted(set(_logical_names(logical)) & forbidden):
            raise ValueError(
                f"GDML file {self.gdml_path} has, once Geant4 has read it, the volumes "
                f"{clash}, which are also volumes RASER builds; rename them "
                "(Geant4 drops a 0x... suffix)"
            )

    def _build_rotation(self, rotation_xyz: list[float]):
        if all(abs(value) < 1e-12 for value in rotation_xyz):
            return None
        rotation = g4b.G4RotationMatrix()
        rotation.rotateX(rotation_xyz[0] * g4b.degree)
        rotation.rotateY(rotation_xyz[1] * g4b.degree)
        rotation.rotateZ(rotation_xyz[2] * g4b.degree)
        return rotation

    def _import_gdml_geometry_as_placement(
        self, parser, top_volume: str | None, position_um: list[float], rotation_xyz: list[float],
        auto_center: bool,
    ):
        if top_volume is None:
            imported_world = parser.GetWorldVolume()
            if not imported_world:
                raise RuntimeError('GDML file was read, but parser.GetWorldVolume() returned None.')
            imported_logical = imported_world.GetLogicalVolume()
        else:
            imported_logical = parser.GetVolume(top_volume)
            if not imported_logical:
                raise ValueError(f"gdml.top_volume {top_volume!r} is not a logical volume of {self.gdml_path}")
        self._refuse_raser_names(imported_logical, self._raser_volumes | {'world'})

        translation = g4b.G4ThreeVector(*(value * g4b.um for value in position_um))
        # the placement keeps a pointer to its rotation
        self.rotation = rotation = self._build_rotation(rotation_xyz)
        if auto_center:
            # the centre of the content, turned as placed, lands at position_um
            center = g4b.G4ThreeVector(*(c * g4b.um for c in _content_center_um(imported_logical)))
            translation -= rotation.inverse() * center if rotation else center
            if not all(map(math.isfinite, (translation.x(), translation.y(), translation.z()))):
                raise ValueError('gdml.position_um must be finite after auto_center')
        placement_name = self.gdml_cfg.get('placement_name', 'ImportedGDML')

        self.logical[placement_name] = imported_logical
        self.physical[placement_name] = g4b.G4PVPlacement(
            g4b.cppyy.nullptr if rotation is None else rotation,
            translation,
            placement_name,
            imported_logical,
            self.physical['world'],
            False,
            0,
            self.checkOverlaps,
        )

    def Construct(self):
        if hasattr(self, 'fStepLimit'):
            self.fStepLimit.SetMaxAllowedStep(self.maxStep)
        return self.physical['world']

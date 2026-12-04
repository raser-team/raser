"""
Description: Import external GDML geometry for RASER.
Version 1.4: adds an assembly-visualization mode on top of the stable world-as-world
implementation. It can separately style the imported PCB geometry and the RASER
Device volume so both can be inspected together in Geant4.
"""

import ast
import math
import operator
import os
from typing import Callable
import xml.etree.ElementTree as ET

from raser.core.deposit.geant4.g4ppyy_runtime import g4b, volumes_to_geant4_on_error

from ..simulate_deposits import WORLD_HALF_SIDE
from .detector_construction import GeneralDetectorConstruction
from raser.supports.paths import component_candidates

WRAPPER_WORLD_NAME = 'RASER_GDML_WRAPPER_WORLD'
WRAPPER_BOX_NAME = 'RASER_GDML_WRAPPER_BOX'
WRAPPER_IMPORTED_PV_NAME = 'RASER_GDML_IMPORTED_ASSEMBLY_PV'

# GDML length units in um (Geant4 11.3.2 CLHEP/Units/SystemOfUnits.h and G4UnitsTable.cc).
GDML_LENGTH_UM = {
    'fm': 1.0e-9,
    'femtometer': 1.0e-9,
    'fermi': 1.0e-9,
    'ang': 1.0e-4,
    'angstrom': 1.0e-4,
    'pm': 1.0e-6,
    'picometer': 1.0e-6,
    'nm': 1.0e-3,
    'nanometer': 1.0e-3,
    'um': 1.0,
    'micrometer': 1.0,
    'mm': 1.0e3,
    'millimeter': 1.0e3,
    'cm': 1.0e4,
    'centimeter': 1.0e4,
    'dm': 1.0e5,
    'decimeter': 1.0e5,
    'm': 1.0e6,
    'meter': 1.0e6,
    'km': 1.0e9,
    'kilometer': 1.0e9,
    'au': 1.495978707e17,
    'astronomicalunit': 1.495978707e17,
    'ly': 9.4607304725808e21,
    'lightyear': 9.4607304725808e21,
    'pc': 3.0856775807e22,
    'parsec': 3.0856775807e22,
}

_GDML_ANGLE_RAD = {
    'rad': 1.0,
    'radian': 1.0,
    'mrad': 1.0e-3,
    'milliradian': 1.0e-3,
    'deg': math.pi / 180.0,
    'degree': math.pi / 180.0,
}

_BINARY: dict[type[ast.operator], Callable[[float, float], float]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Pow: operator.pow,
}
_UNARY: dict[type[ast.unaryop], Callable[[float], float]] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}
_MATH_CONSTANTS = {
    'pi': math.pi,
    'e': math.e,
    'twopi': 2.0 * math.pi,
    'halfpi': 0.5 * math.pi,
}
_MATH_FUNCTIONS: dict[str, Callable[..., float]] = {
    'sqrt': math.sqrt,
    'sin': math.sin,
    'cos': math.cos,
    'tan': math.tan,
    'asin': math.asin,
    'acos': math.acos,
    'atan': math.atan,
    'atan2': math.atan2,
    'sinh': math.sinh,
    'cosh': math.cosh,
    'tanh': math.tanh,
    'exp': math.exp,
    'log': math.log,
    'log10': math.log10,
    'pow': math.pow,
    'abs': abs,
    'fabs': math.fabs,
    'floor': math.floor,
    'ceil': math.ceil,
    'min': lambda a, b: min(a, b),
    'max': lambda a, b: max(a, b),
}


def _finite_real(value, text):
    """Ensure ``value`` is a finite real number (refusing bool, complex, NaN, inf)."""
    if isinstance(value, bool | complex) or not isinstance(value, int | float):
        raise ValueError(f"GDML value {text!r} is not a finite real number")
    try:
        result = float(value)
    except OverflowError:
        raise ValueError(f"GDML value {text!r} is not finite") from None
    if not math.isfinite(result):
        raise ValueError(f"GDML value {text!r} is not finite")
    return result


def _midpoint(lo: float, hi: float, label: str = "GDML center") -> float:
    """Compute ``(lo + hi) / 2`` without intermediate overflow."""
    return _finite_real(_finite_real(lo, label) / 2.0 + _finite_real(hi, label) / 2.0, label)


def _gdml_length_um(unit):
    """The factor of a GDML length unit name, or an error for an unknown one."""
    name = unit.strip().lower()
    try:
        return GDML_LENGTH_UM[name]
    except KeyError:
        raise ValueError(
            f"GDML length unit {name!r} is not known; "
            f"known: {sorted(GDML_LENGTH_UM)}"
        ) from None


def _gdml_angle_rad(unit):
    """The factor of a GDML angle unit name in radians."""
    name = unit.strip().lower()
    try:
        return _GDML_ANGLE_RAD[name]
    except KeyError:
        raise ValueError(
            f"GDML angle unit {name!r} is not known; "
            f"known: {sorted(_GDML_ANGLE_RAD)}"
        ) from None


def _gdml_number(text, names):
    """A finite real number or constant CLHEP-math expression of GDML."""
    try:
        tree = ast.parse(text.strip(), mode='eval')
    except SyntaxError:
        raise ValueError(
            f"GDML value {text!r} is not a number or an arithmetic expression"
        ) from None

    def walk(node):
        if isinstance(node, ast.Expression):
            return walk(node.body)
        if isinstance(node, ast.Constant):
            return _finite_real(node.value, text)
        if isinstance(node, ast.Name):
            if node.id in names:
                return _finite_real(names[node.id], text)
            if node.id in _MATH_CONSTANTS:
                return _MATH_CONSTANTS[node.id]
            raise ValueError(
                f"GDML value {text!r} uses the undefined name {node.id!r}"
            )
        if isinstance(node, ast.BinOp) and type(node.op) in _BINARY:
            return _finite_real(
                _BINARY[type(node.op)](walk(node.left), walk(node.right)), text
            )
        if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY:
            return _finite_real(_UNARY[type(node.op)](walk(node.operand)), text)
        if isinstance(node, ast.Call):
            if (
                not isinstance(node.func, ast.Name)
                or node.func.id not in _MATH_FUNCTIONS
                or node.keywords
                or any(isinstance(arg, ast.Starred) for arg in node.args)
            ):
                raise ValueError(f"GDML value {text!r} is not a supported expression")
            args = [walk(arg) for arg in node.args]
            try:
                return _finite_real(_MATH_FUNCTIONS[node.func.id](*args), text)
            except (TypeError, ValueError, OverflowError) as error:
                raise ValueError(
                    f"GDML value {text!r} failed to evaluate: {error}"
                ) from None
        raise ValueError(f"GDML value {text!r} is not a supported expression")

    try:
        return _finite_real(walk(tree), text)
    except ZeroDivisionError:
        raise ValueError(f"GDML value {text!r} divides by zero") from None
    except OverflowError:
        raise ValueError(f"GDML value {text!r} is not finite") from None


def _gdml_defines(root):
    """Parse ``<define>`` scalars (Geant4 internal mm base), positions [um], and rotations [rad]."""
    scalars: dict[str, float] = {}
    positions_um: dict[str, tuple[float, float, float]] = {}
    rotations_rad: dict[str, tuple[float, float, float]] = {}
    for item in root.findall('.//define/*'):
        if item.tag in ('constant', 'variable'):
            name = item.get('name')
            text = item.get('value')
            if not name or text is None:
                continue
            scalars[name] = _finite_real(_gdml_number(text, scalars), text)
        elif item.tag == 'quantity':
            qtype = (item.get('type') or '').strip().lower()
            if qtype and qtype != 'length':
                continue
            name = item.get('name')
            text = item.get('value')
            if not name or text is None:
                continue
            unit = (item.get('unit') or '').strip()
            # Geant4 G4GDMLReadDefine stores <quantity> evaluated in internal
            # units (mm = 1.0), without dividing by a consumer element's unit.
            scale_mm = (_gdml_length_um(unit) / 1000.0) if unit else 1.0
            scalars[name] = _finite_real(_gdml_number(text, scalars) * scale_mm, text)
        elif item.tag == 'position':
            name = item.get('name')
            if name:
                positions_um[name] = _eval_position_um(item, scalars)
        elif item.tag == 'rotation':
            name = item.get('name')
            if name:
                rotations_rad[name] = _eval_rotation_rad(item, scalars)
    return scalars, positions_um, rotations_rad


def _eval_position_um(elem, scalars) -> tuple[float, float, float]:
    unit = (elem.get('unit') or 'mm').strip()
    scale = _gdml_length_um(unit)
    coords = []
    for axis in ('x', 'y', 'z'):
        value = elem.get(axis)
        if value is None:
            coords.append(0.0)
        else:
            coords.append(_finite_real(_gdml_number(value, scalars) * scale, value))
    return (coords[0], coords[1], coords[2])


def _eval_rotation_rad(elem, scalars) -> tuple[float, float, float]:
    unit = (elem.get('unit') or elem.get('aunit') or 'rad').strip()
    scale = _gdml_angle_rad(unit)
    angles = []
    for axis in ('x', 'y', 'z'):
        value = elem.get(axis)
        if value is None:
            angles.append(0.0)
        else:
            angles.append(_finite_real(_gdml_number(value, scalars) * scale, value))
    return (angles[0], angles[1], angles[2])


def _rot_matrix(rx: float, ry: float, rz: float):
    """Rotation matrix matching Geant4 G4GDMLReadDefine ``Rx * Ry * Rz``."""
    cx, sx = math.cos(rx), math.sin(rx)
    cy, sy = math.cos(ry), math.sin(ry)
    cz, sz = math.cos(rz), math.sin(rz)
    # R = Rx(rx) @ Ry(ry) @ Rz(rz)
    return (
        (cy * cz, -cy * sz, sy),
        (sx * sy * cz + cx * sz, -sx * sy * sz + cx * cz, -sx * cy),
        (-cx * sy * cz + sx * sz, cx * sy * sz + sx * cz, cx * cy),
    )


def _transform_bounds(bounds, translation_um, rotation_rad=(0.0, 0.0, 0.0)):
    bmin, bmax = bounds
    tx, ty, tz = translation_um
    rx, ry, rz = rotation_rad
    if rx == 0.0 and ry == 0.0 and rz == 0.0:
        return (
            [
                _finite_real(bmin[0] + tx, 'transformed min x'),
                _finite_real(bmin[1] + ty, 'transformed min y'),
                _finite_real(bmin[2] + tz, 'transformed min z'),
            ],
            [
                _finite_real(bmax[0] + tx, 'transformed max x'),
                _finite_real(bmax[1] + ty, 'transformed max y'),
                _finite_real(bmax[2] + tz, 'transformed max z'),
            ],
        )
    m = _rot_matrix(rx, ry, rz)
    xs, ys, zs = [], [], []
    for cx in (bmin[0], bmax[0]):
        for cy in (bmin[1], bmax[1]):
            for cz in (bmin[2], bmax[2]):
                xs.append(_finite_real(m[0][0] * cx + m[0][1] * cy + m[0][2] * cz + tx, 'x'))
                ys.append(_finite_real(m[1][0] * cx + m[1][1] * cy + m[1][2] * cz + ty, 'y'))
                zs.append(_finite_real(m[2][0] * cx + m[2][1] * cy + m[2][2] * cz + tz, 'z'))
    return ([min(xs), min(ys), min(zs)], [max(xs), max(ys), max(zs)])


_AXIAL_UNIT_CIRCLE = (
    (1.0, 0.0),
    (0.0, 1.0),
    (-1.0, 0.0),
    (0.0, -1.0),
)


def _tube_bounds_um(elem, scalars):
    """Axis-aligned bounds [um] of a GDML ``<tube>`` matching Geant4 ``G4Tubs::BoundingLimits``."""
    scale = _gdml_length_um((elem.get('lunit') or 'mm').strip())
    angle_scale = _gdml_angle_rad((elem.get('aunit') or 'rad').strip())
    rmin = _finite_real(_gdml_number(elem.get('rmin') or '0', scalars) * scale, 'tube rmin')
    rmax = _finite_real(_gdml_number(elem.get('rmax') or '0', scalars) * scale, 'tube rmax')
    hz = _finite_real(_gdml_number(elem.get('z') or '0', scalars) * scale * 0.5, 'tube z')
    startphi_text = elem.get('startphi')
    startphi = (
        0.0
        if startphi_text is None
        else _finite_real(_gdml_number(startphi_text, scalars) * angle_scale, 'tube startphi')
    )
    deltaphi_text = elem.get('deltaphi')
    deltaphi = (
        2.0 * math.pi
        if deltaphi_text is None
        else _finite_real(_gdml_number(deltaphi_text, scalars) * angle_scale, 'tube deltaphi')
    )
    if rmin < 0.0 or rmax < rmin or hz < 0.0 or deltaphi < 0.0:
        raise ValueError(
            f"GDML tube {elem.get('name') or ''!r} has invalid dimensions"
        )
    if deltaphi >= 2.0 * math.pi:
        return ([-rmax, -rmax, -hz], [rmax, rmax, hz])

    # Match Geant4 G4Tubs::CheckSPhiAngle so large startphi keeps full precision before adding deltaphi.
    twopi = 2.0 * math.pi
    if startphi == 0.0:
        phi1 = 0.0
    elif startphi < 0.0:
        phi1 = twopi - math.fmod(abs(startphi), twopi)
    else:
        phi1 = math.fmod(startphi, twopi)
    if phi1 + deltaphi > twopi:
        phi1 -= twopi
    phi2 = _finite_real(phi1 + deltaphi, 'tube phi2')
    c1, s1 = math.cos(phi1), math.sin(phi1)
    c2, s2 = math.cos(phi2), math.sin(phi2)
    xs = [rmin * c1, rmax * c1, rmin * c2, rmax * c2]
    ys = [rmin * s1, rmax * s1, rmin * s2, rmax * s2]
    half_pi = 0.5 * math.pi
    k_start = math.floor(phi1 / half_pi) + 1
    k_end = math.ceil(phi2 / half_pi) - 1
    for k in range(k_start, k_end + 1):
        cx, sy = _AXIAL_UNIT_CIRCLE[k % 4]
        xs.append(rmax * cx)
        ys.append(rmax * sy)
    return ([min(xs), min(ys), -hz], [max(xs), max(ys), hz])


def _merge_bounds(a, b):
    return (
        [min(a[0][i], b[0][i]) for i in range(3)],
        [max(a[1][i], b[1][i]) for i in range(3)],
    )


def _child_transform(elem, pos_tag, posref_tag, rot_tag, rotref_tag, scalars, positions_um, rotations_rad):
    trans = (0.0, 0.0, 0.0)
    rot = (0.0, 0.0, 0.0)
    p_elem = elem.find(pos_tag)
    if p_elem is not None:
        trans = _eval_position_um(p_elem, scalars)
    else:
        pref = elem.find(posref_tag)
        if pref is not None and pref.get('ref') in positions_um:
            trans = positions_um[pref.get('ref')]
    r_elem = elem.find(rot_tag)
    if r_elem is not None:
        rot = _eval_rotation_rad(r_elem, scalars)
    else:
        rref = elem.find(rotref_tag)
        if rref is not None and rref.get('ref') in rotations_rad:
            rot = rotations_rad[rref.get('ref')]
    return trans, rot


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


def _as_bool(value, default=False):
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in {'1', 'true', 'yes', 'y', 'on'}:
        return True
    if text in {'0', 'false', 'no', 'n', 'off'}:
        return False
    return default


def _resolve_gdml_path(path_text: str) -> str:
    if not path_text:
        raise ValueError('g4experiment json is missing gdml.file')
    if os.path.isabs(path_text) and os.path.exists(path_text):
        return path_text
    candidates: list[str] = []
    candidates.extend(str(path) for path in component_candidates(path_text))
    candidates.extend(str(path) for path in component_candidates('g4experiment', path_text))
    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..'))
    candidates.append(os.path.join(repo_root, path_text))

    for candidate in candidates:
        if os.path.exists(candidate):
            return os.path.abspath(candidate)

    searched = '\n  - '.join(candidates)
    raise FileNotFoundError(
        f"Cannot find GDML file: {path_text}\nSearched:\n  - {searched}")

def _gdml_structure_has_volume_name(gdml_path: str, name: str) -> bool:
    if not name:
        return False
    try:
        # 分块读取，每次 1MB，彻底防止单行巨型文件撑爆内存
        with open(gdml_path, 'r', encoding='utf-8') as f:
            while True:
                chunk = f.read(1024 * 1024)
                if not chunk:
                    break
                if f'name="{name}"' in chunk or f"name='{name}'" in chunk:
                    return True
    except Exception:
        return False
    return False


def _gdml_setup_world_ref(gdml_path: str) -> str:
    try:
        with open(gdml_path, 'r', encoding='utf-8') as f:
            # 查找 setup world 的引用通常在文件尾部，但以防万一还是分块读
            while True:
                chunk = f.read(1024 * 1024)
                if not chunk:
                    break
                if '<world' in chunk and 'ref=' in chunk:
                    # 粗略提取 ref 名字
                    parts = chunk.split('ref="')
                    if len(parts) > 1:
                        return parts[1].split('"')[0]
    except Exception:
        return ''
    return ''


def _gdml_has_wrapper_world(gdml_path: str) -> bool:
    try:
        with open(gdml_path, 'r', encoding='utf-8') as f:
            while True:
                chunk = f.read(1024 * 1024)
                if not chunk:
                    break
                if WRAPPER_WORLD_NAME in chunk:
                    return True
    except Exception:
        return False
    return False

def _estimate_geometry_center_um(gdml_path: str):
    try:
        tree = ET.parse(gdml_path)
        root = tree.getroot()
    except Exception:
        return [0.0, 0.0, 0.0]

    scalars, positions_um, rotations_rad = _gdml_defines(root)
    raw_positions = [
        _eval_position_um(pos, scalars)
        for pos in root.iter()
        if pos.tag in ('position', 'firstposition')
    ]

    solids_xml: dict[str, ET.Element] = {}
    for elem in root.findall('.//solids/*'):
        elem_name = elem.get('name')
        if elem_name:
            solids_xml[elem_name] = elem
    solid_cache: dict[str, tuple[list[float], list[float]] | None] = {}
    boolean_children: set[str] = set()

    def solid_bounds(name: str):
        if name in solid_cache:
            return solid_cache[name]
        elem = solids_xml.get(name)
        if elem is None:
            solid_cache[name] = None
            return None
        tag = elem.tag
        result = None
        if tag == 'box':
            scale = _gdml_length_um((elem.get('lunit') or 'mm').strip())
            hx = _finite_real(_gdml_number(elem.get('x') or '0', scalars) * scale * 0.5, 'box x')
            hy = _finite_real(_gdml_number(elem.get('y') or '0', scalars) * scale * 0.5, 'box y')
            hz = _finite_real(_gdml_number(elem.get('z') or '0', scalars) * scale * 0.5, 'box z')
            result = ([-hx, -hy, -hz], [hx, hy, hz])
        elif tag == 'tube':
            result = _tube_bounds_um(elem, scalars)
        elif tag in ('union', 'subtraction', 'intersection'):
            first_elem = elem.find('first')
            second_elem = elem.find('second')
            if first_elem is not None and second_elem is not None:
                first_ref = first_elem.get('ref')
                second_ref = second_elem.get('ref')
                if first_ref:
                    boolean_children.add(first_ref)
                if second_ref:
                    boolean_children.add(second_ref)
                b1 = solid_bounds(first_ref) if first_ref else None
                b2 = solid_bounds(second_ref) if second_ref else None
                if b1 is not None:
                    t1, r1 = _child_transform(
                        elem, 'firstposition', 'firstpositionref', 'firstrotation', 'firstrotationref',
                        scalars, positions_um, rotations_rad,
                    )
                    tb1 = _transform_bounds(b1, t1, r1)
                    if tag == 'subtraction':
                        result = tb1
                    elif b2 is not None:
                        t2, r2 = _child_transform(
                            elem, 'position', 'positionref', 'rotation', 'rotationref',
                            scalars, positions_um, rotations_rad,
                        )
                        tb2 = _transform_bounds(b2, t2, r2)
                        if tag == 'union':
                            result = _merge_bounds(tb1, tb2)
                        else:
                            inter = (
                                [max(tb1[0][i], tb2[0][i]) for i in range(3)],
                                [min(tb1[1][i], tb2[1][i]) for i in range(3)],
                            )
                            result = inter if all(inter[0][i] <= inter[1][i] for i in range(3)) else tb1
        solid_cache[name] = result
        return result

    for solid_name in list(solids_xml):
        solid_bounds(solid_name)

    volumes_xml: dict[str, ET.Element] = {}
    for vol in root.findall('.//structure/volume'):
        vol_name = vol.get('name')
        if vol_name:
            volumes_xml[vol_name] = vol

    def volume_bounds(vol_name: str, exclude_self_if_daughters: bool = False):
        vol = volumes_xml.get(vol_name)
        if vol is None:
            return None
        daughters = vol.findall('physvol')
        bounds = None
        if not (exclude_self_if_daughters and daughters):
            sref = vol.find('solidref')
            sref_name = sref.get('ref') if sref is not None else None
            if sref_name:
                bounds = solid_bounds(sref_name)
        for pv in daughters:
            vref = pv.find('volumeref')
            vref_name = vref.get('ref') if vref is not None else None
            if not vref_name:
                continue
            cb = volume_bounds(vref_name, exclude_self_if_daughters=False)
            if cb is None:
                continue
            t, r = _child_transform(
                pv, 'position', 'positionref', 'rotation', 'rotationref',
                scalars, positions_um, rotations_rad,
            )
            tb = _transform_bounds(cb, t, r)
            bounds = tb if bounds is None else _merge_bounds(bounds, tb)
        return bounds

    overall_bounds = None
    world_elem = root.find('.//setup/world')
    world_ref = world_elem.get('ref') if world_elem is not None else None
    if world_ref and world_ref in volumes_xml:
        overall_bounds = volume_bounds(world_ref, exclude_self_if_daughters=True)

    if overall_bounds is None:
        for solid_name in solids_xml:
            if solid_name in boolean_children:
                continue
            sb = solid_bounds(solid_name)
            if sb is not None:
                overall_bounds = sb if overall_bounds is None else _merge_bounds(overall_bounds, sb)

    if overall_bounds is not None:
        return [
            _midpoint(overall_bounds[0][axis], overall_bounds[1][axis])
            for axis in range(3)
        ]

    if not raw_positions:
        return [0.0, 0.0, 0.0]
    return [
        _midpoint(
            min(pos[axis] for pos in raw_positions),
            max(pos[axis] for pos in raw_positions),
        )
        for axis in range(3)
    ]


def _ensure_gdml_parser():
    """Ensure Geant4's ``G4GDMLParser`` binding is loaded into ``g4b.cppyy``."""
    dep_prefix = os.environ.get('RASER_GEANT4_DEP_PREFIX')
    if dep_prefix:
        include_dir = os.path.join(dep_prefix, 'include')
        if os.path.isdir(include_dir):
            g4b.cppyy.add_include_path(include_dir)
        for lib_dir in (os.path.join(dep_prefix, 'lib'), os.path.join(dep_prefix, 'lib64')):
            if os.path.isdir(lib_dir):
                g4b.cppyy.add_library_path(lib_dir)
    try:
        g4b.cppyy.load_library('G4gdml')
    except Exception:
        pass
    g4b.cppyy.include('G4GDMLParser.hh')
    return g4b.cppyy.gbl.G4GDMLParser


def _geant4_logical_bounds_um(logical_volume, exclude_self_if_daughters: bool = False):
    """Compute the axis-aligned bounding box [um] of a Geant4 logical volume via ``BoundingLimits``."""
    n_daughters = int(logical_volume.GetNoDaughters())
    bounds = None
    if not (exclude_self_if_daughters and n_daughters > 0):
        solid = logical_volume.GetSolid()
        pmin = g4b.G4ThreeVector()
        pmax = g4b.G4ThreeVector()
        solid.BoundingLimits(pmin, pmax)
        bounds = (
            [
                _finite_real(pmin.x() / g4b.um, 'BoundingLimits min x'),
                _finite_real(pmin.y() / g4b.um, 'BoundingLimits min y'),
                _finite_real(pmin.z() / g4b.um, 'BoundingLimits min z'),
            ],
            [
                _finite_real(pmax.x() / g4b.um, 'BoundingLimits max x'),
                _finite_real(pmax.y() / g4b.um, 'BoundingLimits max y'),
                _finite_real(pmax.z() / g4b.um, 'BoundingLimits max z'),
            ],
        )
    for i in range(n_daughters):
        daughter = logical_volume.GetDaughter(i)
        child_bounds = _geant4_logical_bounds_um(
            daughter.GetLogicalVolume(), exclude_self_if_daughters=False
        )
        if child_bounds is None:
            continue
        cmin, cmax = child_bounds
        trans = daughter.GetObjectTranslation()
        rot = daughter.GetObjectRotationValue()
        xs, ys, zs = [], [], []
        for cx in (cmin[0], cmax[0]):
            for cy in (cmin[1], cmax[1]):
                for cz in (cmin[2], cmax[2]):
                    pt = rot * g4b.G4ThreeVector(cx * g4b.um, cy * g4b.um, cz * g4b.um) + trans
                    xs.append(_finite_real(pt.x() / g4b.um, 'placed min/max x'))
                    ys.append(_finite_real(pt.y() / g4b.um, 'placed min/max y'))
                    zs.append(_finite_real(pt.z() / g4b.um, 'placed min/max z'))
        transformed = ([min(xs), min(ys), min(zs)], [max(xs), max(ys), max(zs)])
        bounds = transformed if bounds is None else _merge_bounds(bounds, transformed)
    return bounds


def _geant4_logical_center_um(logical_volume, exclude_self_if_daughters: bool = False):
    bounds = _geant4_logical_bounds_um(logical_volume, exclude_self_if_daughters)
    if bounds is None:
        return [0.0, 0.0, 0.0]
    return [_midpoint(bounds[0][axis], bounds[1][axis]) for axis in range(3)]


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
    def __init__(self, my_d, g4_dic, detector_material, maxStep=0.5):
        super(GeneralDetectorConstruction, self).__init__()
        self.solid = {}
        self.logical = {}
        self.physical = {}
        # Geant4 keeps only a pointer to each G4VisAttributes; they live as
        # long as the geometry does.
        self.visuals = []
        self.rotations = []
        self.materials = {}
        self.diamond_built = False
        self.checkOverlaps = False
        self.g4_dic = g4_dic
        self.gdml_cfg = g4_dic.get('gdml', {})
        self.visual_cfg = g4_dic.get('visualization', {})
        self.imported_parser = None
        self.nist = g4b.G4NistManager.Instance()
        self.geant4_model = g4_dic['geant4_model']

        self.gdml_path = _resolve_gdml_path(self.gdml_cfg.get('file', ''))
        self._world_from_gdml = False

        if _gdml_has_wrapper_world(self.gdml_path):
            self._use_imported_world_as_world()
        else:
            self.create_world(g4_dic['world'], gdml_world_half_side(my_d, g4_dic))
            if 'world_half_size_um' in g4_dic:
                half_size = float(g4_dic['world_half_size_um']) * g4b.um
                self.solid['world'].SetXHalfLength(half_size)
                self.solid['world'].SetYHalfLength(half_size)
                self.solid['world'].SetZHalfLength(half_size)
            self._import_gdml_geometry_as_placement()

        self._build_raser_detector_and_objects(my_d, g4_dic, detector_material)
        self._configure_visualization()

        self.maxStep = maxStep * g4b.um
        self.fStepLimit = g4b.G4UserLimits(self.maxStep)
        if 'Device' in self.logical:
            self.logical['Device'].SetUserLimits(self.fStepLimit)

    def _build_raser_detector_and_objects(self, my_d, g4_dic, detector_material):
        # the device is the box l_x x l_y x l_z with its face z = 0 at the origin
        self.create_box(
            'Device',
            self.device_material(detector_material),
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

    def _configure_visualization(self):
        if not self.visual_cfg:
            return

        imported_visible = _as_bool(self.visual_cfg.get('imported_visible', True), True)
        imported_wireframe = _as_bool(self.visual_cfg.get('imported_force_wireframe', True), True)
        imported_solid = _as_bool(self.visual_cfg.get('imported_force_solid', not imported_wireframe), not imported_wireframe,)
        imported_rgba = self.visual_cfg.get('imported_colour_rgba', [0.20, 0.85, 0.85, 1.00])

        device_visible = _as_bool(self.visual_cfg.get('device_visible', True), True)
        hide_device = _as_bool(self.visual_cfg.get('hide_device', False), False)
        device_wireframe = _as_bool(self.visual_cfg.get('device_force_wireframe', False), False)
        device_solid = _as_bool(self.visual_cfg.get('device_force_solid', not device_wireframe), not device_wireframe,)
        device_rgba = self.visual_cfg.get('device_colour_rgba', [1.00, 0.10, 0.10, 0.35])

        if imported_visible:
            imported_attr = self._make_vis_attr(imported_rgba, wireframe=imported_wireframe, solid=imported_solid)
            if 'world' in self.logical and self.logical['world'] is not None:
                # Keep the wrapper world itself invisible, but force all imported daughters visible.
                try:
                    self.logical['world'].SetVisAttributes(g4b.G4VisAttributes.GetInvisible())
                except Exception:
                    pass
                self._apply_vis_recursive(self.logical['world'], imported_attr, include_root=False)
                print('[RASER][GDML][VIS] Forced imported GDML geometry to be visible for assembly inspection.')

        if 'Device' in self.logical:
            if hide_device or not device_visible:
                try:
                    self.logical['Device'].SetVisAttributes(g4b.G4VisAttributes.GetInvisible())
                    print('[RASER][GDML][VIS] Device volume hidden.')
                except Exception:
                    pass
            else:
                try:
                    device_attr = self._make_vis_attr(device_rgba, wireframe=device_wireframe, solid=device_solid)
                    self.logical['Device'].SetVisAttributes(device_attr)
                    print('[RASER][GDML][VIS] Device volume styled for joint Device+PCB inspection.')
                except Exception:
                    pass

    def _use_imported_world_as_world(self):
        validate = _as_bool(self.gdml_cfg.get('validate', False), False)
        parser = _ensure_gdml_parser()()
        parser.SetOverlapCheck(False)
        parser.Read(self.gdml_path, validate)
        self.imported_parser = parser

        imported_world = parser.GetWorldVolume()
        if imported_world is None:
            raise RuntimeError('GDML wrapper world mode selected, but parser.GetWorldVolume() returned None.')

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

    def _build_rotation(self):
        rotation_xyz = self.gdml_cfg.get('rotation_xyz', [0.0, 0.0, 0.0])
        if len(rotation_xyz) != 3:
            rotation_xyz = [0.0, 0.0, 0.0]
        if all(abs(float(v)) < 1e-12 for v in rotation_xyz):
            return None
        rotation = g4b.G4RotationMatrix()
        rotation.rotateX(float(rotation_xyz[0]) * g4b.degree)
        rotation.rotateY(float(rotation_xyz[1]) * g4b.degree)
        rotation.rotateZ(float(rotation_xyz[2]) * g4b.degree)
        return rotation

    def _import_gdml_geometry_as_placement(self):
        validate = _as_bool(self.gdml_cfg.get('validate', False), False)
        parser = _ensure_gdml_parser()()
        parser.SetOverlapCheck(False)
        parser.Read(self.gdml_path, validate)
        self.imported_parser = parser

        top_volume_name = self.gdml_cfg.get('top_volume')
        imported_world = None
        imported_logical = None
        matched_top_volume = False

        if top_volume_name and _gdml_structure_has_volume_name(self.gdml_path, top_volume_name):
            imported_logical = parser.GetVolume(top_volume_name)
            matched_top_volume = imported_logical is not None

        if imported_logical is None:
            imported_world = parser.GetWorldVolume()
            if imported_world is None:
                raise RuntimeError('GDML file was read, but parser.GetWorldVolume() returned None.')
            imported_logical = imported_world.GetLogicalVolume()

        position_um = list(self.gdml_cfg.get('position_um', [0.0, 0.0, 0.0]))
        if len(position_um) != 3:
            position_um = [0.0, 0.0, 0.0]
        position_um = [float(v) for v in position_um]

        if _as_bool(self.gdml_cfg.get('auto_center', True), True):
            center_um = _geant4_logical_center_um(
                imported_logical, exclude_self_if_daughters=not matched_top_volume
            )
            position_um[0] -= center_um[0]
            position_um[1] -= center_um[1]
            position_um[2] -= center_um[2]

        translation = g4b.G4ThreeVector(position_um[0] * g4b.um,
                                        position_um[1] * g4b.um,
                                        position_um[2] * g4b.um)
        # the placement keeps a pointer to its rotation
        rotation = self._build_rotation()
        if rotation is not None:
            self.rotations.append(rotation)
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

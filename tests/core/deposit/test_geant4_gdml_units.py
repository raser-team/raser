import math
from types import SimpleNamespace

import pytest

from raser.core.deposit.geant4.g4_gdml_import import (
    GDMLDetectorConstruction,
    _ensure_gdml_parser,
    _estimate_geometry_center_um,
    _geant4_logical_center_um,
)
from raser.core.deposit.geant4.g4ppyy_runtime import g4b

pytestmark = pytest.mark.geant4

TEMPLATE = """<gdml><positions>
  <position name="a" x="{}" y="0" z="0" unit="{}"/>
</positions></gdml>
"""


@pytest.mark.parametrize(
    ("unit", "value"),
    [
        ("m", 0.001),
        ("meter", 0.001),
        ("cm", 0.1),
        ("centimeter", 0.1),
        ("mm", 1.0),
        ("millimeter", 1.0),
        ("um", 1000.0),
        ("micrometer", 1000.0),
        ("nm", 1.0e6),
        ("nanometer", 1.0e6),
        ("pm", 1.0e9),
        ("picometer", 1.0e9),
        ("km", 1.0e-6),
        ("kilometer", 1.0e-6),
    ],
)
def test_a_gdml_position_is_read_in_its_own_length_unit(tmp_path, unit, value) -> None:
    path = tmp_path / "geometry.gdml"
    path.write_text(TEMPLATE.format(value, unit), encoding="utf-8")

    assert _estimate_geometry_center_um(str(path)) == pytest.approx([1000.0, 0.0, 0.0])


def test_a_gdml_position_reads_a_constant_expression(tmp_path) -> None:
    path = tmp_path / "geometry.gdml"
    path.write_text(
        """<gdml><define>
  <constant name="p" value="1.5"/>
</define><positions>
  <position name="a" x="2*p" y="p - 0.5" z="0" unit="micrometer"/>
</positions></gdml>""",
        encoding="utf-8",
    )

    assert _estimate_geometry_center_um(str(path)) == pytest.approx([3.0, 1.0, 0.0])


def test_a_constant_expression_with_an_unknown_name_is_an_error(tmp_path) -> None:
    path = tmp_path / "geometry.gdml"
    path.write_text(TEMPLATE.format("2*q", "mm"), encoding="utf-8")

    with pytest.raises(ValueError, match="q"):
        _estimate_geometry_center_um(str(path))


def test_an_unknown_gdml_length_unit_is_an_error(tmp_path) -> None:
    path = tmp_path / "geometry.gdml"
    path.write_text(TEMPLATE.format(1.0, "inch"), encoding="utf-8")

    with pytest.raises(ValueError, match="inch"):
        _estimate_geometry_center_um(str(path))


@pytest.mark.parametrize(
    ("unit", "value", "expected_um"),
    [
        ("fm", 1.0e9, 1.0),
        ("Ang", 1.0e4, 1.0),
        ("angstrom", 1.0e4, 1.0),
        ("AU", 1.0e-17, 1.495978707),
        ("ly", 1.0e-21, 9.4607304725808),
        ("pc", 1.0e-22, 3.0856775807),
    ],
)
def test_extended_geodesic_and_subatomic_length_units_are_supported(
    tmp_path, unit, value, expected_um
) -> None:
    path = tmp_path / "geometry.gdml"
    path.write_text(TEMPLATE.format(value, unit), encoding="utf-8")

    assert _estimate_geometry_center_um(str(path)) == pytest.approx(
        [expected_um, 0.0, 0.0], rel=1e-12
    )


def test_gdml_supports_clhep_math_and_define_quantities(tmp_path) -> None:
    path = tmp_path / "geometry.gdml"
    path.write_text(
        """<gdml><define>
  <quantity name="p" value="1.5" unit="mm"/>
</define><positions>
  <position name="a" x="2*p + sqrt(4)" y="sin(pi / 2)" z="max(2, 3)" unit="um"/>
</positions></gdml>""",
        encoding="utf-8",
    )

    assert _estimate_geometry_center_um(str(path)) == pytest.approx([5.0, 1.0, 3.0])


@pytest.mark.parametrize("expr", ["1e309", "(-1)**0.5", "sqrt(-1)", "10**1000", "open('x')"])
def test_non_finite_complex_or_unsafe_gdml_expressions_are_refused(tmp_path, expr) -> None:
    path = tmp_path / "geometry.gdml"
    path.write_text(TEMPLATE.format(expr, "um"), encoding="utf-8")

    with pytest.raises(ValueError):
        _estimate_geometry_center_um(str(path))


def test_extreme_finite_center_does_not_overflow_to_inf(tmp_path) -> None:
    path = tmp_path / "geometry.gdml"
    path.write_text(
        """<gdml><positions>
  <position name="a" x="1e308" y="0" z="0" unit="um"/>
  <position name="b" x="1e308" y="0" z="0" unit="um"/>
</positions></gdml>""",
        encoding="utf-8",
    )
    center = _estimate_geometry_center_um(str(path))
    assert math.isfinite(center[0])
    assert center == pytest.approx([1.0e308, 0.0, 0.0])

    overflow_path = tmp_path / "overflow.gdml"
    overflow_path.write_text(TEMPLATE.format("1e308", "mm"), encoding="utf-8")
    with pytest.raises(ValueError):
        _estimate_geometry_center_um(str(overflow_path))


def test_boolean_firstposition_is_included_in_center_estimate(tmp_path) -> None:
    path = tmp_path / "geometry.gdml"
    path.write_text(
        """<gdml><solids>
  <box name="b1" x="8" y="8" z="8" lunit="um"/>
  <box name="b2" x="40" y="40" z="40" lunit="um"/>
  <union name="u">
    <first ref="b1"/>
    <second ref="b2"/>
    <position name="p" x="1" y="0" z="0" unit="um"/>
    <firstposition name="fp" x="20" y="0" z="0" unit="um"/>
  </union>
</solids></gdml>""",
        encoding="utf-8",
    )

    assert _estimate_geometry_center_um(str(path)) == pytest.approx([2.5, 0.0, 0.0])


def test_gdml_detector_construction_uses_geant4_bounding_limits(tmp_path) -> None:
    path = tmp_path / "union_full.gdml"
    path.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<gdml>
  <define>
    <quantity name="p" value="1.5" unit="mm"/>
    <position name="pos_q" x="2*p" y="max(2, 3)" z="0" unit="um"/>
    <position name="pos_pc" x="1e-22" y="0" z="0" unit="pc"/>
    <position name="pos_ang" x="1e4" y="0" z="0" unit="Ang"/>
    <position name="p_first" x="20" y="0" z="0" unit="um"/>
    <position name="p_second" x="1" y="0" z="0" unit="um"/>
  </define>
  <materials>
    <material name="Air" Z="7"><D value="0.0012"/><atom value="14.0"/></material>
  </materials>
  <solids>
    <box name="world_box" lunit="mm" x="100" y="100" z="100"/>
    <box name="b1" lunit="um" x="8" y="8" z="8"/>
    <box name="b2" lunit="um" x="40" y="40" z="40"/>
    <union name="u">
      <first ref="b1"/>
      <second ref="b2"/>
      <positionref ref="p_second"/>
      <firstpositionref ref="p_first"/>
    </union>
  </solids>
  <structure>
    <volume name="u_log"><materialref ref="Air"/><solidref ref="u"/></volume>
    <volume name="gdml_world">
      <materialref ref="Air"/>
      <solidref ref="world_box"/>
      <physvol><volumeref ref="u_log"/><positionref ref="pos_q"/></physvol>
    </volume>
  </structure>
  <setup name="Default" version="1.0"><world ref="gdml_world"/></setup>
</gdml>""",
        encoding="utf-8",
    )
    assert _estimate_geometry_center_um(str(path)) == pytest.approx([5.5, 3.0, 0.0])

    my_d = SimpleNamespace(l_x=100.0, l_y=100.0, l_z=50.0)
    g4_dic = {
        "world": "G4_Galactic",
        "geant4_model": "gdml_import",
        "gdml": {
            "file": str(path),
            "top_volume": "u_log",
            "validate": False,
            "auto_center": True,
            "position_um": [0.0, 0.0, 0.0],
        },
    }
    construction = GDMLDetectorConstruction(my_d, g4_dic, "Si", maxStep=2.0)
    trans = construction.physical["ImportedGDML"].GetObjectTranslation()
    assert (trans.x() / g4b.um, trans.y() / g4b.um, trans.z() / g4b.um) == pytest.approx(
        (-2.5, 0.0, 0.0)
    )

    placed_world = GDMLDetectorConstruction(
        my_d,
        {
            **g4_dic,
            "gdml": {
                "file": str(path),
                "validate": False,
                "auto_center": True,
                "position_um": [0.0, 0.0, 0.0],
            },
        },
        "Si",
        maxStep=2.0,
    )
    world_trans = placed_world.physical["ImportedGDML"].GetObjectTranslation()
    assert (
        world_trans.x() / g4b.um,
        world_trans.y() / g4b.um,
        world_trans.z() / g4b.um,
    ) == pytest.approx((-5.5, -3.0, 0.0))


@pytest.mark.parametrize(
    ("case_id", "rmin", "rmax", "z", "startphi", "deltaphi", "aunit", "expected_center"),
    [
        ("quarter", 0.0, 10.0, 4.0, "0", "90", "deg", [5.0, 5.0, 0.0]),
        ("offset", 4.0, 10.0, 6.0, "30", "120", "deg", [0.0, 6.0, 0.0]),
        (
            "asymmetric",
            4.0,
            10.0,
            6.0,
            "15",
            "105",
            "deg",
            [
                0.5 * (-5.0 + 10.0 * math.cos(math.radians(15.0))),
                0.5 * (4.0 * math.sin(math.radians(15.0)) + 10.0),
                0.0,
            ],
        ),
        (
            "mrad",
            4.0,
            10.0,
            6.0,
            "-500",
            "2000",
            "mrad",
            [
                0.5 * (4.0 * math.cos(1.5) + 10.0),
                0.5 * (10.0 * math.sin(-0.5) + 10.0 * math.sin(1.5)),
                0.0,
            ],
        ),
        ("full", 2.0, 10.0, 6.0, "0", "360", "deg", [0.0, 0.0, 0.0]),
        (
            "large_pos_rad",
            0.0,
            10.0,
            4.0,
            "1e16",
            "0.5*pi",
            "rad",
            [-5.0, -1.9612499454558634, 0.0],
        ),
        (
            "large_neg_rad",
            0.0,
            10.0,
            4.0,
            "-1e16",
            "0.5*pi",
            "rad",
            [-1.9612499454558647, -5.0, 0.0],
        ),
        (
            "large_pos_deg",
            0.0,
            10.0,
            4.0,
            "1e16",
            "90",
            "deg",
            [5.0, -3.951699241820864, 0.0],
        ),
    ],
)
def test_tube_sector_center_matches_geant4_bounding_limits(
    tmp_path, case_id, rmin, rmax, z, startphi, deltaphi, aunit, expected_center
) -> None:
    path = tmp_path / f"tube_sector_{case_id}.gdml"
    solid_name = f"sector_{case_id}"
    vol_name = f"sector_log_{case_id}"
    mat_name = f"Air_{case_id}"
    path.write_text(
        f"""<?xml version="1.0" encoding="UTF-8"?>
<gdml>
  <materials>
    <material name="{mat_name}" Z="7"><D value="0.0012"/><atom value="14.0"/></material>
  </materials>
  <solids>
    <tube name="{solid_name}" rmin="{rmin}" rmax="{rmax}" z="{z}" startphi="{startphi}" deltaphi="{deltaphi}" lunit="um" aunit="{aunit}"/>
  </solids>
  <structure>
    <volume name="{vol_name}"><materialref ref="{mat_name}"/><solidref ref="{solid_name}"/></volume>
  </structure>
  <setup name="Default" version="1.0"><world ref="{vol_name}"/></setup>
</gdml>""",
        encoding="utf-8",
    )

    xml_center = _estimate_geometry_center_um(str(path))
    parser = _ensure_gdml_parser()()
    parser.SetOverlapCheck(False)
    parser.Read(str(path), False)
    g4_center = _geant4_logical_center_um(parser.GetVolume(vol_name))

    assert xml_center == pytest.approx(expected_center, rel=1e-12, abs=1e-12)
    assert xml_center == pytest.approx(g4_center, rel=1e-12, abs=1e-12)

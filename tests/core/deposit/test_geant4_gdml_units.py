import pytest

from raser.core.deposit.geant4.g4_gdml_import import _estimate_geometry_center_um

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

import pytest

from raser.core.deposit.geant4.g4_gdml_import import _estimate_geometry_center_um

pytestmark = pytest.mark.geant4

TEMPLATE = """<gdml><positions>
  <position name="a" x="{}" y="0" z="0" unit="{}"/>
</positions></gdml>
"""


@pytest.mark.parametrize(
    ("unit", "value"),
    [("m", 0.001), ("cm", 0.1), ("mm", 1.0), ("um", 1000.0), ("nm", 1.0e6)],
)
def test_a_gdml_position_is_read_in_its_own_length_unit(tmp_path, unit, value) -> None:
    path = tmp_path / "geometry.gdml"
    path.write_text(TEMPLATE.format(value, unit), encoding="utf-8")

    assert _estimate_geometry_center_um(str(path)) == pytest.approx(
        [1000.0, 0.0, 0.0]
    )


def test_an_unknown_gdml_length_unit_is_an_error(tmp_path) -> None:
    path = tmp_path / "geometry.gdml"
    path.write_text(TEMPLATE.format(1.0, "inch"), encoding="utf-8")

    with pytest.raises(ValueError, match="inch"):
        _estimate_geometry_center_um(str(path))

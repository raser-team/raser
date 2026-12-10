import os

import pytest

pytestmark = pytest.mark.geant4

_GDML = """<?xml version="1.0" encoding="UTF-8"?>
<gdml>
  <materials/>
  <solids>
    <box name="world_{tag}" x="{world}" y="{world}" z="{world}" lunit="{unit}"/>
    <box name="board_{tag}" x="{side}" y="{side}" z="{side}" lunit="{unit}"/>
  </solids>
  <structure>
    <volume name="Board_{tag}">
      <materialref ref="G4_Galactic"/>
      <solidref ref="board_{tag}"/>
    </volume>
    <volume name="World_{tag}">
      <materialref ref="G4_Galactic"/>
      <solidref ref="world_{tag}"/>
      <physvol>
        <volumeref ref="Board_{tag}"/>
        <position name="at_{tag}" x="{x}" y="{y}" z="{z}" unit="{unit}"/>
      </physvol>
    </volume>
  </structure>
  <setup name="Default" version="1.0">
    <world ref="World_{tag}"/>
  </setup>
</gdml>
"""


@pytest.mark.parametrize(
    ("unit", "scale"), [("m", 1e-6), ("cm", 1e-4), ("mm", 1e-3), ("micrometer", 1.0)]
)
def test_the_content_is_centred_at_the_same_point_in_every_unit(
    tmp_path, unit: str, scale: float
) -> None:
    from raser.core.deposit.geant4.g4_gdml_import import _content_center_um
    from raser.core.deposit.geant4.g4ppyy_runtime import g4b

    # a 400 um board placed at (1000, -2000, 500) um in a 10 mm world
    sizes = {"world": 1e4, "side": 400, "x": 1000, "y": -2000, "z": 500}
    path = tmp_path / f"{unit}.gdml"
    path.write_text(
        _GDML.format(tag=unit, unit=unit, **{k: v * scale for k, v in sizes.items()})
    )
    parser = g4b.G4GDMLParser()
    parser.Read(str(path), False)

    world = parser.GetWorldVolume().GetLogicalVolume()

    assert _content_center_um(world) == pytest.approx([1000.0, -2000.0, 500.0])
    # a volume with no daughters is centred on its own solid
    board = world.GetDaughter(0).GetLogicalVolume()
    assert _content_center_um(board) == pytest.approx([0.0, 0.0, 0.0], abs=1e-9)


def test_resolve_gdml_path_searches_g4setup_under_component_roots(
    tmp_path, monkeypatch
) -> None:
    from raser.core.deposit.geant4.g4_gdml_import import _resolve_gdml_path
    from raser.supports import paths as raser_paths

    monkeypatch.setattr(raser_paths, "component_roots", lambda: [tmp_path])

    with pytest.raises(ValueError, match=r"gdml\.file"):
        _resolve_gdml_path("")

    legacy_dir = tmp_path / "g4experiment"
    legacy_dir.mkdir()
    (legacy_dir / "board.gdml").write_text("<gdml/>", encoding="utf-8")
    with pytest.raises(FileNotFoundError, match=r"g4setup"):
        _resolve_gdml_path("board.gdml")

    setup_dir = tmp_path / "g4setup"
    setup_dir.mkdir()
    target = setup_dir / "board.gdml"
    target.write_text("<gdml/>", encoding="utf-8")
    assert _resolve_gdml_path("board.gdml") == os.path.abspath(str(target))

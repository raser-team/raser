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


@pytest.fixture
def elsewhere(tmp_path, monkeypatch):
    """A current folder outside the repository, with a project of its own."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("RASER_COMPONENT_PATH", raising=False)
    monkeypatch.delenv("RASER_CALL_PATH", raising=False)
    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path / "project"))
    return tmp_path


# Deliberate mistake that turns this red: the file name looked up in the
# component roots themselves, not in their g4setup/.
def test_a_gdml_file_name_is_found_in_components_g4setup_of_the_project(
    elsewhere,
) -> None:
    from raser.core.deposit.gdml import read_gdml

    def _resolve_gdml_path(path):
        return str(read_gdml({"file": path})[0])

    with pytest.raises(ValueError, match=r"gdml\.file"):
        _resolve_gdml_path("")

    beside = elsewhere / "project" / "components" / "board.gdml"
    beside.parent.mkdir(parents=True)
    beside.write_text("<gdml/>", encoding="utf-8")
    with pytest.raises(FileNotFoundError, match=r"g4setup/board\.gdml"):
        _resolve_gdml_path("board.gdml")

    target = elsewhere / "project" / "components" / "g4setup" / "board.gdml"
    target.parent.mkdir()
    target.write_text("<gdml/>", encoding="utf-8")
    assert _resolve_gdml_path("board.gdml") == str(target)


# Deliberate mistake that turns this red: a path with a / looked up under
# the component roots, or under src/raser/, instead of where it is written.
def test_a_gdml_path_with_a_slash_is_taken_where_the_experiment_is(elsewhere) -> None:
    from raser.core.deposit.gdml import read_gdml

    def _resolve_gdml_path(path):
        return str(read_gdml({"file": path})[0])

    from raser.supports.components import component_directory

    here = elsewhere / "geom" / "board.gdml"
    here.parent.mkdir()
    here.write_text("<gdml/>", encoding="utf-8")
    assert _resolve_gdml_path("geom/board.gdml") == str(here)

    experiment = elsewhere / "project" / "signal"
    inside = experiment / "geom" / "board.gdml"
    inside.parent.mkdir(parents=True)
    inside.write_text("<gdml/>", encoding="utf-8")
    with component_directory(experiment):
        assert _resolve_gdml_path("geom/board.gdml") == str(inside)

    with pytest.raises(FileNotFoundError, match=r"elsewhere\.gdml"):
        _resolve_gdml_path("geom/elsewhere.gdml")

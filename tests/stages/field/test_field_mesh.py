"""Where the field stage takes the Gmsh mesh of a device from, and how it
keeps the one it makes: field/mesh/<fingerprint>/ of the project, made once
for every bias; an external one is read once into a temporary folder of the
run's own. The generator is a stub here; it is run in
tests/core/field/test_gmsh_mesh.py."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any

import pytest

from raser.cli.raser import build_parser
from raser.core.device.build_device import Detector
from raser.core.device.build_device import device_file
from raser.core.device.build_device import device_json
from raser.core.field import gmsh_mesh
from raser.core.field.reading import Reading
from raser.lifecycle import nodes
from raser.stages import field

NAME = "3d_column_series.msh"
SOURCE = Path(__file__).resolve().parents[3] / "src"


@pytest.fixture
def made(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """The meshes the stub generator was asked for, in order; it writes the
    path it was given into the file."""
    calls: list[Path] = []

    def generate(filename, device_dict, output_path):
        calls.append(Path(output_path))
        Path(output_path).write_text(f"mesh of {filename} at {output_path}\n")
        return {
            "nodes": 3,
            "elements": 1,
            "physical_groups": {},
            "gmsh_version": "stub",
            "elapsed_s": 0.0,
        }

    def draw_stub(msh_path, plots_dir, my_d):
        out = Path(plots_dir) / "mesh.png"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"stub-mesh-png")
        out.with_suffix(".pdf").write_bytes(b"stub-mesh-pdf")
        return out

    monkeypatch.setattr(gmsh_mesh, "generate_mesh", generate)
    monkeypatch.setattr(field, "validate_msh", lambda *args: {})
    monkeypatch.setattr(field, "_draw_gmsh_mesh", draw_stub)
    return calls


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "project"
    folder.mkdir()
    monkeypatch.setenv("RASER_PROJECT_PATH", str(folder))
    monkeypatch.setattr("raser.lifecycle.workflow._commit", lambda: "abc")
    return folder


def _ensured(my_d: Detector) -> dict:
    """The mesh files a run of `my_d` is handed, once the run is done."""
    with field.ensure_gmsh_mesh(my_d) as files:
        return files


def _fingerprint(device: dict | None = None) -> str:
    return nodes.fingerprint(
        gmsh_mesh.mesh_fingerprint_inputs(
            NAME, device or device_json("3d_column_series")
        )
    )


def test_a_mesh_is_made_once_into_its_fingerprint_and_then_found(
    project: Path, made: list[Path]
) -> None:
    first = _ensured(Detector("3d_column_series"))
    again = _ensured(Detector("3d_column_series"))

    fingerprint = _fingerprint()
    folder = project / "field" / "mesh" / fingerprint[:12]
    assert made == [made[0]] and made[0].parent.name.endswith(".part")
    assert first == again
    entry = first[NAME]
    assert (entry["path"], entry["source"], entry["fingerprint"]) == (
        str(folder / NAME),
        "generated",
        fingerprint,
    )
    record = nodes.read(folder)
    assert (record["fingerprint"], record["state"]) == (fingerprint, "done")
    assert (
        record["notes"]["sha256"] == entry["sha256"] == nodes.file_digest(folder / NAME)
    )
    assert record["notes"]["plot"] == "plots/mesh.png"
    assert (folder / "plots" / "mesh.png").is_file()
    assert not (folder / "plots" / "mesh_doping.png").exists()
    assert [path.name for path in (project / "field" / "mesh").glob("[!.]*")] == [
        fingerprint[:12]
    ]


def test_the_file_of_the_project_is_the_mesh_and_none_is_made(
    project: Path, made: list[Path], capsys: pytest.CaptureFixture[str]
) -> None:
    own = project / "components" / "device" / NAME
    own.parent.mkdir(parents=True)
    own.write_text("a mesh of my own\n")

    with field.ensure_gmsh_mesh(Detector("3d_column_series")) as files:
        copy_of = Path(files[NAME]["path"])
        assert files == {
            NAME: {
                "path": str(copy_of),
                "sha256": nodes.file_digest(own),
                "source": "external",
            }
        }
        assert copy_of.name == NAME and copy_of.read_bytes() == own.read_bytes()
        assert project not in copy_of.parents

    assert made == []
    assert not copy_of.parent.exists()
    assert field._mesh_identity(files) == {"source": "external"}
    assert f"note: {own} is the mesh of 3d_column_series" in capsys.readouterr().out
    assert not (project / "field").exists()


def test_a_mesh_beside_the_json_of_a_registered_name_is_not_taken(
    tmp_path: Path, project: Path, made: list[Path]
) -> None:
    # As a mesh left in src/raser/components/device/ of a source tree.
    library = tmp_path / "library"
    library.mkdir()
    (library / "3d_column_series.json").write_text(
        device_file("3d_column_series").read_text()
    )
    (library / NAME).write_text("an old mesh\n")

    files = _ensured(Detector(str(library / "3d_column_series.json")))

    assert len(made) == 1
    assert Path(files[NAME]["path"]).parent.parent == project / "field" / "mesh"


def _with_mesh_file(tmp_path: Path, name: str) -> Detector:
    content = device_json("3d_column_series")
    content["mesh"]["gmsh_mesh"]["file"] = name
    (tmp_path / "device.json").write_text(json.dumps(content))
    return Detector(str(tmp_path / "device.json"))


def test_a_missing_mesh_given_by_its_path_is_not_made(
    tmp_path: Path, project: Path, made: list[Path]
) -> None:
    my_d = _with_mesh_file(tmp_path, f"meshes/{NAME}")
    with pytest.raises(FileNotFoundError) as error:
        _ensured(my_d)
    assert (
        str(error.value)
        == f"Cannot find {(tmp_path / 'meshes' / NAME).resolve()}, named by {my_d.definition_path}"
    )
    assert made == []


@pytest.mark.parametrize("device", ["SCIPP-DJ-LGAD-3x3-pixel", "unregistered"])
def test_a_missing_mesh_no_generator_makes_gives_two_ways_out(
    tmp_path: Path, project: Path, made: list[Path], device: str
) -> None:
    my_d = (
        _with_mesh_file(tmp_path, "unregistered.msh")
        if device == "unregistered"
        else Detector(device)
    )
    name = my_d.device_dict["mesh"]["gmsh_mesh"]["file"]
    with pytest.raises(FileNotFoundError) as error:
        _ensured(my_d)
    # Nothing more: no command that would run a generator.
    assert str(error.value) == (
        f"Cannot find {(my_d.definition_path.parent / name).resolve()}, named by {my_d.definition_path}"
        f"; put {name} in {project.resolve() / 'components' / 'device'}, or give its path in mesh.gmsh_mesh.file"
    )
    assert made == []


def test_looking_for_a_field_makes_no_mesh(project: Path, made: list[Path]) -> None:
    device = device_json("3d_column_series")

    assert field.ready({"mode": "full"}, {"device": device}) is None
    assert field.stamp({"mode": "full"}, {"device": device}) is None

    assert made == []
    assert not (project / "field").exists()
    assert not list(project.rglob("*.lock"))


def test_a_folder_of_the_short_name_holding_another_mesh_is_an_error(
    project: Path, made: list[Path]
) -> None:
    fingerprint = _fingerprint()
    folder = project / "field" / "mesh" / fingerprint[:12]
    folder.mkdir(parents=True)
    (folder / "node.json").write_text(
        json.dumps({"fingerprint": "0" * 64, "state": "done", "notes": {}})
    )

    with pytest.raises(RuntimeError, match="two fingerprints share the name"):
        _ensured(Detector("3d_column_series"))
    assert made == []


def test_a_published_mesh_whose_bytes_changed_is_an_error(
    project: Path, made: list[Path]
) -> None:
    files = _ensured(Detector("3d_column_series"))
    Path(files[NAME]["path"]).write_text("changed\n")

    with pytest.raises(RuntimeError, match="is not the mesh its node.json records"):
        _ensured(Detector("3d_column_series"))
    assert len(made) == 1


def _parsed(bias: float) -> dict[str, Any]:
    argv = ["field", "3d_column_series", "-bias", str(bias)]
    parsed = vars(build_parser().parse_args(argv))
    return {
        **parsed,
        "mode": "full",
        "_argv": argv,
        "_run_path": "/no such folder",
        "_files": {"device": device_json("3d_column_series")},
    }


def _read_of(kwargs):
    """What a solve reads: the mesh, through the files it is handed."""
    reading = Reading(
        Detector(kwargs["target"], kwargs["_files"]["device"], kwargs["_mesh_files"])
    )
    reading.device_dict.get("field")
    reading.mobility_model, reading.bandgap_narrowing, reading.srh_lifetime
    reading.file(reading.device_dict["mesh"]["gmsh_mesh"]["file"])
    return {"read": json.loads(json.dumps(reading.read))}


@pytest.fixture
def solves(
    project: Path, made: list[Path], monkeypatch: pytest.MonkeyPatch
) -> list[dict]:
    parts: list[dict] = []
    monkeypatch.setattr(field, "_read_of", _read_of)
    monkeypatch.setattr(field, "_parts", lambda kwargs: parts.append(kwargs))
    return parts


def test_every_bias_takes_the_one_mesh_and_records_it(
    project: Path, made: list[Path], solves: list[dict]
) -> None:
    for bias in (-10.0, -20.0, -50.0):
        field.solve(_parsed(bias))

    assert len(made) == 1
    fingerprint = _fingerprint()
    records = [
        nodes.read(path.parent)
        for path in (project / "field" / "nodes").glob("*/node.json")
    ]
    assert sorted(record["inputs"]["settings"]["voltage"] for record in records) == [
        -50.0,
        -20.0,
        -10.0,
    ]
    assert {json.dumps(record["inputs"]["mesh"]) for record in records} == {
        json.dumps({"fingerprint": fingerprint, "source": "generated"})
    }
    digest = nodes.file_digest(project / "field" / "mesh" / fingerprint[:12] / NAME)
    assert {record["inputs"]["read"]["files"][NAME] for record in records} == {
        "sha256:" + digest
    }
    assert all(kwargs["_mesh_files"][NAME]["sha256"] == digest for kwargs in solves)

    # Found again, at every bias, without making a mesh.
    device = device_json("3d_column_series")
    for bias in (-10.0, -20.0, -50.0):
        assert (
            field.find(field._settings({"mode": "full", "bias": bias}, device), device)
            is not None
        )
    assert len(made) == 1


def test_a_gmsh_field_that_did_not_record_its_mesh_is_not_reused(
    project: Path, made: list[Path], solves: list[dict]
) -> None:
    field.solve(_parsed(-50.0))
    (path,) = (project / "field" / "nodes").glob("*/node.json")
    device = device_json("3d_column_series")
    asked = field._settings({"mode": "full", "bias": -50.0}, device)
    assert field.find(asked, device) == path.parent

    record = json.loads(path.read_text())
    del record["inputs"]["mesh"]
    path.write_text(json.dumps(record))
    assert field.find(asked, device) is None


_RACE = textwrap.dedent(
    """
    import json, os, sys, time
    from pathlib import Path
    from raser.core.device.build_device import Detector
    from raser.core.field import gmsh_mesh
    from raser.lifecycle import nodes
    from raser.stages import field

    marks = Path(sys.argv[1])

    def generate(filename, device_dict, output_path):
        (marks / f"made.{os.getpid()}").touch()
        time.sleep(1.0)
        Path(output_path).write_text(f"made by {os.getpid()}")
        return {"nodes": 3, "elements": 1, "physical_groups": {}, "gmsh_version": "stub", "elapsed_s": 1.0}

    def draw_stub(msh_path, plots_dir, my_d):
        out = Path(plots_dir) / "mesh.png"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"stub-mesh-png")
        out.with_suffix(".pdf").write_bytes(b"stub-mesh-pdf")
        return out

    gmsh_mesh.generate_mesh = generate
    field._draw_gmsh_mesh = draw_stub
    if sys.argv[2] == "nolock":
        nodes.lock = lambda folder, wait=False: None
    (marks / f"ready.{os.getpid()}").touch()
    while len(list(marks.glob("ready.*"))) < 2:
        time.sleep(0.01)
    with field.ensure_gmsh_mesh(Detector("3d_column_series")) as files:
        print(json.dumps(files))
    """
)


@pytest.mark.parametrize("locking", ["lock", "nolock"])
def test_two_processes_that_start_cold_publish_one_mesh(
    project: Path, tmp_path: Path, locking: str
) -> None:
    marks = tmp_path / "marks"
    marks.mkdir()
    environment = {
        **os.environ,
        "PYTHONPATH": str(SOURCE),
        "RASER_PROJECT_PATH": str(project),
    }
    runs = [
        subprocess.Popen(
            [sys.executable, "-c", _RACE, str(marks), locking],
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(2)
    ]
    outputs = [run.communicate(timeout=120) for run in runs]
    assert [run.returncode for run in runs] == [0, 0], [error for _, error in outputs]

    files = [json.loads(out.strip().splitlines()[-1])[NAME] for out, _ in outputs]
    (folder,) = (project / "field" / "mesh").glob("[!.]*")  # the lock files are hidden
    assert files[0] == files[1]
    assert files[0]["path"] == str(folder / NAME)
    assert (
        files[0]["sha256"]
        == nodes.file_digest(folder / NAME)
        == nodes.read(folder)["notes"]["sha256"]
    )
    made = len(list(marks.glob("made.*")))
    assert made == 1 if locking == "lock" else made in (1, 2)


def _own(project: Path, text: str) -> Path:
    """The mesh of the project, components/device/<NAME>, holding `text`."""
    own = project / "components" / "device" / NAME
    own.parent.mkdir(parents=True, exist_ok=True)
    own.write_text(text)
    return own


def _node(project: Path) -> Path:
    (path,) = (project / "field" / "nodes").glob("*/node.json")
    return path.parent


def _bump(kwargs, asset: str) -> None:
    """What a solve lists in node.json once it has solved `asset` at its bias."""
    record = Path(kwargs["_run_path"]) / "node.json"
    written = json.loads(record.read_text())
    written.setdefault("solved", {}).setdefault(asset, []).append(float(kwargs["bias"]))
    record.write_text(json.dumps(written))


def _ramp(read: list[str], swap=None):
    """A stand-in for one solve of the field: DEVSIM builds the mesh from
    the file Detector.file gives, as createGmshMesh does, then the part is
    listed as solved. `swap` writes over that file first in the weighting
    step."""

    def ramp(kwargs, cv, wf):
        ((name, entry),) = kwargs["_mesh_files"].items()
        if wf and swap is not None:
            swap(Path(entry["path"]))
        my_d = field.signal_device(
            kwargs["_files"]["device"], kwargs["det_name"], kwargs["_mesh_files"]
        )
        read.append(my_d.file(name).read_text())
        _bump(kwargs, "weighting" if wf else "potential")

    return ramp


def _swapped(text: str, back: str | None = None):
    """Write `text` over the mesh, by a rename as another process would; and,
    with `back`, write that over it again once the mesh was built."""

    def swap(path: Path) -> None:
        new = path.with_suffix(".new")
        new.write_text(text)
        os.replace(new, path)

    return swap


@pytest.fixture
def ramps(
    project: Path, made: list[Path], monkeypatch: pytest.MonkeyPatch
) -> list[str]:
    """The meshes the solves read, through the real parts of a field."""
    read: list[str] = []
    monkeypatch.setattr(field, "_read_of", _read_of)
    monkeypatch.setattr(field, "_ramp_or_weighting", _ramp(read))
    return read


def _asked(*words: str) -> dict[str, Any]:
    kwargs = _parsed(-50.0)
    parsed = vars(
        build_parser().parse_args(["field", "3d_column_series", "-bias", "-50", *words])
    )
    return {**kwargs, **{key: parsed[key] for key in ("iv", "wf", "cv")}}


def test_a_mesh_written_over_while_it_is_solved_is_not_what_the_field_read(
    project: Path, ramps: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    own = _own(project, "mesh A\n")
    ramp = field._ramp_or_weighting

    def written_over(kwargs, cv, wf):
        # Another mesh, its read-out and ground swapped, for the length of the solve.
        own.write_text("mesh B\n")
        ramp(kwargs, cv, wf)
        own.write_text("mesh A\n")

    monkeypatch.setattr(field, "_ramp_or_weighting", written_over)
    field.solve(_asked("-iv"))

    node = _node(project)
    assert ramps == ["mesh A\n"]
    assert nodes.read(node)["inputs"]["read"]["files"][
        NAME
    ] == "sha256:" + nodes.file_digest(own)
    # Read as it is now, mesh B has no field.
    device = device_json("3d_column_series")
    options = {"mode": "full", "bias": -50.0}
    assert field.ready(options, {"device": device}, iv_only=True) == node
    own.write_text("mesh B\n")
    assert field.ready(options, {"device": device}, iv_only=True) is None


def test_the_copy_a_run_reads_is_its_own_and_is_gone_when_it_is_done(
    project: Path, ramps: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _own(project, "mesh A\n")
    copies: list[Path] = []
    ramp = field._ramp_or_weighting

    def solve(kwargs, cv, wf):
        copies.append(Path(kwargs["_mesh_files"][NAME]["path"]))
        assert copies[-1].is_file() and project not in copies[-1].parents
        ramp(kwargs, cv, wf)

    monkeypatch.setattr(field, "_ramp_or_weighting", solve)
    field.solve(_asked("-iv"))
    field.solve(_asked("-wf"))

    assert len(set(copies)) == 2
    assert not any(path.parent.exists() for path in copies)
    assert sorted(path.name for path in (project / "field").glob("[!.]*")) == [
        "nodes",
        "points",
        "points.json",
    ]


def test_a_copy_written_over_before_the_weighting_field_of_a_node_is_not_solved_on(
    project: Path, ramps: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _own(project, "mesh A\n")
    field.solve(_asked("-iv"))
    node = _node(project)
    monkeypatch.setattr(field, "_ramp_or_weighting", _ramp(ramps, _swapped("mesh B\n")))

    with pytest.raises(
        RuntimeError, match="is no longer the file it was made ready as"
    ):
        field.solve(_asked("-wf"))
    assert ramps == ["mesh A\n"]
    assert nodes.read(node)["solved"] == {"potential": [-50.0]}


def test_a_copy_written_over_for_the_weighting_field_alone_makes_no_field(
    project: Path, ramps: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _own(project, "mesh A\n")
    ramp = _ramp(ramps, _swapped("mesh B\n"))

    def ramp_then_back(kwargs, cv, wf):
        try:
            ramp(kwargs, cv, wf)
        finally:
            if wf:
                _swapped("mesh A\n")(Path(kwargs["_mesh_files"][NAME]["path"]))

    monkeypatch.setattr(field, "_ramp_or_weighting", ramp_then_back)
    monkeypatch.setattr(field, "_empty_devsim", lambda: None)
    monkeypatch.setattr(
        field, "_capacitance", lambda kwargs: _bump(kwargs, "capacitance")
    )
    with pytest.raises(
        RuntimeError, match="is no longer the file it was made ready as"
    ):
        field.solve(_asked())
    assert ramps == ["mesh A\n"]
    # The part it was solved into is left unnamed: no field is ready.
    assert [
        path.parent.name.endswith(".part")
        for path in (project / "field" / "nodes").glob("*/node.json")
    ] == [True]
    device = device_json("3d_column_series")
    assert field.ready({"mode": "full", "bias": -50.0}, {"device": device}) is None


def test_a_mesh_linked_from_elsewhere_and_written_over_is_read_as_it_was_found(
    tmp_path: Path, project: Path, ramps: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    elsewhere = tmp_path / "elsewhere.msh"
    elsewhere.write_text("mesh A\n")
    own = project / "components" / "device" / NAME
    own.parent.mkdir(parents=True)
    own.symlink_to(elsewhere)
    # As an earlier run left a link to it where a copy of its bytes was kept.
    digest = hashlib.sha256(b"mesh A\n").hexdigest()
    kept = project / "field" / "mesh" / "external" / digest[:12] / elsewhere.name
    kept.parent.mkdir(parents=True)
    kept.symlink_to(elsewhere)
    field.solve(_asked("-iv"))
    ramp = field._ramp_or_weighting

    def written_over(kwargs, cv, wf):
        _swapped("mesh B\n")(elsewhere)
        ramp(kwargs, cv, wf)

    monkeypatch.setattr(field, "_ramp_or_weighting", written_over)
    field.solve(_asked("-wf"))

    node = _node(project)
    assert ramps == ["mesh A\n", "mesh A\n"]
    assert nodes.read(node)["inputs"]["read"]["files"][NAME] == "sha256:" + digest
    device = device_json("3d_column_series")
    assert (
        field.ready({"mode": "full", "bias": -50.0}, {"device": device}, iv_only=True)
        is None
    )


def test_a_name_written_from_the_folder_of_the_json_is_the_file_there(
    tmp_path: Path, project: Path, made: list[Path]
) -> None:
    _own(project, "mesh of the project\n")
    my_d = _with_mesh_file(tmp_path, f"./{NAME}")
    beside = tmp_path / NAME
    beside.write_text("mesh beside the json\n")

    with field.ensure_gmsh_mesh(my_d) as files:
        assert Path(files[f"./{NAME}"]["path"]).read_text() == "mesh beside the json\n"

    beside.unlink()
    with pytest.raises(FileNotFoundError) as error:
        _ensured(my_d)
    assert (
        str(error.value)
        == f"Cannot find {beside.resolve()}, named by {my_d.definition_path}"
    )
    assert made == []


def test_a_device_given_by_its_path_reads_the_mesh_beside_its_json(
    tmp_path: Path, project: Path, ramps: list[str]
) -> None:
    folder = tmp_path / "P"
    (folder / "grids").mkdir(parents=True)
    content = device_json("3d_column_series")
    content["mesh"]["gmsh_mesh"]["file"] = f"grids/{NAME}"
    (folder / "copy.json").write_text(json.dumps(content))
    (folder / "grids" / NAME).write_text("mesh in grids\n")

    kwargs = {
        **_asked("-iv"),
        "det_name": str(folder / "copy.json"),
        "_files": {"device": content},
    }
    field.solve(kwargs)

    assert ramps == ["mesh in grids\n"]
    asked = field._settings({"mode": "full", "bias": -50.0}, content)
    assert field.find(asked, content, None, str(folder / "copy.json")) == _node(project)


def test_a_mesh_named_while_it_is_looked_for_is_not_taken_for_a_broken_one(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inputs = gmsh_mesh.mesh_fingerprint_inputs(NAME, device_json("3d_column_series"))
    folder = project / "field" / "mesh" / nodes.node_of(inputs)
    part = nodes.start(folder, "field", inputs, {"code": "abc"})
    (part / NAME).write_text("whole\n")
    notes = {"file": NAME, "sha256": nodes.file_digest(part / NAME)}
    exists, is_file = Path.exists, Path.is_file
    named: list[bool] = []

    def name_it() -> None:
        # Another process names its whole mesh between two looks of this one.
        if not named:
            named.append(True)
            nodes.finish(part, notes=notes)

    def looked_exists(self, *args, **kwargs):
        seen = exists(self, *args, **kwargs)
        if self == folder:
            name_it()
        return seen

    def looked_is_file(self, *args, **kwargs):
        seen = is_file(self, *args, **kwargs)
        if self == folder / "node.json":
            name_it()
        return seen

    with monkeypatch.context() as patched:
        patched.setattr(Path, "exists", looked_exists)
        patched.setattr(Path, "is_file", looked_is_file)
        assert field._published(folder, inputs, NAME) is None
    assert named == [True]
    assert field._published(folder, inputs, NAME) == notes["sha256"]


def test_a_field_that_does_not_record_the_sha256_of_its_mesh_is_not_reused(
    project: Path, made: list[Path], solves: list[dict]
) -> None:
    own = _own(project, "mesh A\n")
    field.solve(_parsed(-50.0))
    node = _node(project)
    record = nodes.read(node)
    record["solved"] = {"potential": [-50.0]}
    (node / "node.json").write_text(json.dumps(record))
    device = device_json("3d_column_series")
    options = {"mode": "full", "bias": -50.0}
    assert field.ready(options, {"device": device}, iv_only=True) == node

    del record["inputs"]["read"]["files"][NAME]
    (node / "node.json").write_text(json.dumps(record))
    own.write_text("mesh B\n")
    assert field.ready(options, {"device": device}, iv_only=True) is None
    own.write_text("mesh A\n")
    assert field.ready(options, {"device": device}, iv_only=True) is None


def test_a_node_of_the_name_that_lost_its_mesh_is_not_solved_into(
    project: Path, made: list[Path], solves: list[dict]
) -> None:
    field.solve(_parsed(-50.0))
    node = _node(project)
    record = nodes.read(node)
    del record["inputs"]["mesh"]
    (node / "node.json").write_text(json.dumps(record))

    with pytest.raises(RuntimeError, match=f"{node} does not record the mesh"):
        field.solve(_parsed(-50.0))
    assert len(solves) == 1


def test_a_node_whose_record_was_written_over_is_not_reused(
    project: Path, ramps: list[str]
) -> None:
    own = _own(project, "mesh A\n")
    field.solve(_asked("-iv"))
    node = _node(project)
    # The mesh changes and the record of the node is made to say it read it,
    # its fingerprint left that of what it read.
    own.write_text("mesh B\n")
    record = nodes.read(node)
    record["inputs"]["read"]["files"][NAME] = "sha256:" + nodes.file_digest(own)
    (node / "node.json").write_text(json.dumps(record))
    device = device_json("3d_column_series")
    options = {"mode": "full", "bias": -50.0}
    assert field.ready(options, {"device": device}, iv_only=True) is None

    field.solve(_asked("-iv"))
    assert ramps == ["mesh A\n", "mesh B\n"]
    assert len(list((project / "field" / "nodes").glob("*/node.json"))) == 2


@pytest.mark.parametrize(
    ("tamper", "message"),
    [
        (lambda record: record.update(state="running"), "is not done"),
        (
            lambda record: record["inputs"]["settings"].update(voltage=-60.0),
            "was not asked with the settings of this solve",
        ),
        (lambda record: record.pop("inputs"), "records no inputs"),
        (
            lambda record: record.update(stage="current"),
            "is not recorded as the field node of its folder",
        ),
        (
            lambda record: record.update(node="0" * 12),
            "is not recorded as the field node of its folder",
        ),
    ],
    ids=["running", "bias", "no inputs", "stage", "node"],
)
def test_a_node_of_the_name_that_is_not_the_node_asked_for_is_not_solved_into(
    project: Path, ramps: list[str], tamper, message: str
) -> None:
    _own(project, "mesh A\n")
    field.solve(_asked("-iv"))
    node = _node(project)
    record = nodes.read(node)
    tamper(record)
    (node / "node.json").write_text(json.dumps(record))
    options = {"mode": "full", "bias": -50.0}
    assert (
        field.ready(options, {"device": device_json("3d_column_series")}, iv_only=True)
        is None
    )

    with pytest.raises(
        RuntimeError, match=f"{node} {message}: remove it and run again"
    ):
        field.solve(_asked("-wf"))
    assert ramps == ["mesh A\n"]
    assert nodes.read(node)["solved"] == {"potential": [-50.0]}


@pytest.mark.parametrize("taken", ["copy.json", "alternative/copy.json"])
def test_two_jsons_alike_each_beside_its_own_mesh_take_each_their_own_field(
    project: Path,
    ramps: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    taken: str,
) -> None:
    from raser.cli.raser import main

    # One json three times, byte for byte: the device of the project, and two
    # that name the mesh beside them, of two meshes.
    content = device_json("3d_column_series")
    content["mesh"]["gmsh_mesh"]["file"] = f"grids/{NAME}"
    for folder, mesh in ((project, "mesh A\n"), (project / "alternative", "mesh B\n")):
        (folder / "grids").mkdir(parents=True, exist_ok=True)
        (folder / "grids" / NAME).write_text(mesh)
        (folder / "copy.json").write_text(json.dumps(content))
    (project / "device.json").write_text(json.dumps(content))
    monkeypatch.setattr(field, "_empty_devsim", lambda: None)
    monkeypatch.setattr(
        field, "_capacitance", lambda kwargs: _bump(kwargs, "capacitance")
    )
    monkeypatch.setattr(field, "_weighting_written", lambda folder, device, bias: True)
    field.solve({**_asked(), "det_name": str(project / "copy.json")})
    assert ramps == ["mesh A\n", "mesh A\n"]

    signal = project / "signal"
    signal.mkdir()
    config = json.loads(
        (
            SOURCE
            / "raser"
            / "templates"
            / "HPK-Si-PiN"
            / "signal"
            / "config.json"
        ).read_text()
    )
    config["device"] = str(project / taken)
    config["field"]["voltage"] = -50
    (signal / "config.json").write_text(json.dumps(config))
    capsys.readouterr()
    main(["field", str(signal), "--dry-run"])
    (line,) = [
        line for line in capsys.readouterr().out.splitlines() if ": field " in line
    ]
    state = "ready" if taken == "copy.json" else "to be made"
    assert line.startswith(f"{signal.resolve()}: field {state} for ")

    # The field the experiment starts is given the json, not its name, which
    # finds the json of the project.
    started: list[list[str]] = []
    monkeypatch.setattr(
        field,
        "execute",
        lambda workflow, kwargs, register: started.append(kwargs["_argv"]),
    )
    if taken == "copy.json":
        main(["field", str(signal)])
        assert started == []
    else:
        with pytest.raises(RuntimeError, match="is still not ready"):
            main(["field", str(signal)])
        assert [words[:2] for words in started] == [["field", str(project / taken)]]


def test_an_imported_field_does_not_look_at_the_mesh_folder(
    project: Path, made: list[Path]
) -> None:
    # A folder of the mesh left without its node.json, as by an interrupted copy.
    (project / "field" / "mesh" / _fingerprint()[:12]).mkdir(parents=True)
    device = device_json("3d_column_series")
    record = {
        "options": {"irradiation_flux": None},
        "files": {"device": device},
        "settings": {"imported": "sha256:" + "0" * 64},
    }
    assert field.outdated(record, record) is None
    with pytest.raises(RuntimeError, match="has no node.json"):
        field.outdated(record, {**record, "settings": {"imported": None}})


@pytest.mark.parametrize(
    "change",
    [
        lambda device: device.update(field_dimension=3),
        lambda device: device["mesh"].update(plugin=False),
    ],
    ids=["3D", "not plugin"],
)
def test_a_device_that_solves_on_another_mesh_than_its_generator_makes_is_refused(
    tmp_path: Path, project: Path, made: list[Path], change
) -> None:
    content = device_json("3d_column_series")
    change(content)
    (tmp_path / "device.json").write_text(json.dumps(content))
    my_d = Detector(str(tmp_path / "device.json"))

    with pytest.raises(
        ValueError, match=r"is made in 2 dimensions, axes \('x', 'y'\), plugin True"
    ):
        _ensured(my_d)
    assert made == []
    assert not (project / "field").exists()


def _drawn(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """What each drawing is handed, by a mesh_draw that draws nothing: the
    files of its device and, for a Gmsh mesh, what DEVSIM would read."""
    import types

    import raser.core.field

    drawn: list[dict] = []
    stub = types.ModuleType("raser.core.field.mesh_draw")

    def draw(my_d, folder) -> list[Path]:
        mesh = my_d.device_dict.get("mesh") or {}
        name = (mesh.get("gmsh_mesh") or {}).get("file")
        drawn.append(
            {
                "files": my_d.ready_files,
                **({"read": my_d.file(name).read_text(), "folder": folder} if name else {}),
            }
        )
        plots = Path(folder)
        plots.mkdir(parents=True, exist_ok=True)
        out = []
        for stem in ("mesh", "mesh_doping"):
            png = plots / f"{stem}.png"
            png.write_bytes(b"stub-png")
            png.with_suffix(".pdf").write_bytes(b"stub-pdf")
            out.append(png)
        return out

    stub.check_drawable = lambda my_d: None  # type: ignore[attr-defined]
    stub.draw = draw  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "raser.core.field.mesh_draw", stub)
    monkeypatch.setattr(raser.core.field, "mesh_draw", stub, raising=False)
    return drawn


def test_a_drawing_reads_the_copy_of_the_mesh_a_solve_reads(
    project: Path, made: list[Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    own = _own(project, "mesh A\n")
    drawn = _drawn(monkeypatch)

    field.run(vars(build_parser().parse_args(["field", "--draw", "3d_column_series"])))

    ((files, read),) = [(one["files"], one["read"]) for one in drawn]
    assert read == "mesh A\n"
    assert files[NAME]["sha256"] == nodes.file_digest(own)
    assert not Path(files[NAME]["path"]).parent.exists()


@pytest.mark.parametrize("replaced", ["device", "copy"])
def test_a_drawing_draws_the_mesh_it_checked(
    tmp_path: Path,
    project: Path,
    made: list[Path],
    monkeypatch: pytest.MonkeyPatch,
    replaced: str,
) -> None:
    folder = tmp_path / "P"
    folder.mkdir()
    content = device_json("3d_column_series")
    content["mesh"]["gmsh_mesh"]["file"] = "./fine.msh"
    (folder / "device.json").write_text(json.dumps(content))
    (folder / "fine.msh").write_text("fine\n")
    (folder / "coarse.msh").write_text("coarse\n")
    drawn = _drawn(monkeypatch)

    def checked(path, *args):
        # Once the mesh is checked: the json names another file, or the copy checked is written over.
        if replaced == "device":
            (folder / "device.json").write_text(
                json.dumps(content).replace("./fine.msh", "./coarse.msh")
            )
        else:
            Path(path).write_text("coarse\n")
        return {}

    monkeypatch.setattr(field, "validate_msh", checked)
    words = ["field", "--draw", str(folder / "device.json")]
    if replaced == "device":
        field.run(vars(build_parser().parse_args(words)))
        assert [one["read"] for one in drawn] == ["fine\n"]
    else:
        with pytest.raises(
            RuntimeError, match="is no longer the file it was made ready as"
        ):
            field.run(vars(build_parser().parse_args(words)))
        assert drawn == []


def test_a_sde_device_is_drawn_without_a_gmsh_mesh(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drawn = _drawn(monkeypatch)

    def prepared(my_d):
        raise AssertionError(f"a Gmsh mesh of {my_d.det_name} was prepared")

    monkeypatch.setattr(field, "ensure_gmsh_mesh", prepared)
    # Use the external mesh declaration from before 3D-LGAD moved to Gmsh.
    device = device_json("3D-LGAD")
    device["mesh"] = {"mesher": "sde"}
    path = project / "3D-LGAD.json"
    path.write_text(json.dumps(device))
    field.run(vars(build_parser().parse_args(["field", "--draw", str(path)])))
    assert drawn == [{"files": {}}]


@pytest.fixture
def broken_field_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A field folder whose config.json was cut short, the command run in it."""
    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)
    folder = tmp_path / "mine" / "field"
    folder.mkdir(parents=True)
    (folder / "config.json").write_text('{"workflow": "fi')
    monkeypatch.chdir(folder)
    return folder


@pytest.mark.parametrize("drawn", ["3d_column_series", "path"])
def test_the_project_of_a_drawing_is_that_of_the_device_drawn(
    tmp_path: Path,
    broken_field_folder: Path,
    drawn: str,
    made: list[Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from raser.cli.raser import _context
    from raser.supports import paths

    if drawn == "path":
        device = tmp_path / "P" / "device.json"
        device.parent.mkdir()
        device.write_text(json.dumps(device_json("3d_column_series")))
        drawn = str(device)
    drawings = _drawn(monkeypatch)
    parsed = vars(build_parser().parse_args(["field", "--draw", drawn]))
    with _context(parsed):
        project = paths.project_root().resolve()
        field.run(parsed)
    expected = paths.infer_project_root(drawn) if paths.is_path_input(drawn) else paths.project_of(drawn)
    assert project == expected.resolve()
    assert project != broken_field_folder.parent.resolve()
    assert len(drawings) == 1
    assert drawings[0]["folder"].name == "plots"
    assert drawings[0]["folder"].parent.parent == project / "field" / "mesh_check"
    (check_json,) = (project / "field" / "mesh_check").glob("*/node.json")
    assert check_json.parent.parent == project / "field" / "mesh_check"
    assert len(made) == 1
    assert made[0].parent.parent == project / "field" / "mesh"


@pytest.mark.parametrize(
    ("words", "message"),
    [
        (
            ["--draw", "3d_column_series", "-iv"],
            "raser field --draw: does not support -iv",
        ),
        (["HPK-Si-PiN", "--draw", "3d_column_series"], "not both"),
    ],
)
def test_a_drawing_given_what_it_does_not_take_is_refused_first(
    broken_field_folder: Path, words: list[str], message: str
) -> None:
    from raser.cli.raser import _context

    parsed = vars(build_parser().parse_args(["field", *words]))
    with pytest.raises(SystemExit, match=message):
        with _context(parsed):
            pass


def test_a_drawing_reads_no_experiment_of_the_project_it_draws_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import contextlib
    import types

    import raser.core.field
    from raser.cli.raser import main

    # A field project of a device in the components, made with its name and
    # holding an experiment whose config.json was cut short.
    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)
    folder = tmp_path / "3d_column_series" / "field"
    folder.mkdir(parents=True)
    (folder / "config.json").write_text('{"workflow": "fi')
    monkeypatch.chdir(tmp_path)
    drawn: list[tuple[str, Path]] = []
    stub = types.ModuleType("raser.core.field.mesh_draw")

    def draw(my_d, plots) -> list[Path]:
        plots_dir = Path(plots)
        drawn.append((my_d.det_name, plots_dir))
        plots_dir.mkdir(parents=True, exist_ok=True)
        out = []
        for stem in ("mesh", "mesh_doping"):
            png = plots_dir / f"{stem}.png"
            png.write_bytes(b"stub-png")
            png.with_suffix(".pdf").write_bytes(b"stub-pdf")
            out.append(png)
        return out

    stub.check_drawable = lambda my_d: None  # type: ignore[attr-defined]
    stub.draw = draw  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "raser.core.field.mesh_draw", stub)
    monkeypatch.setattr(raser.core.field, "mesh_draw", stub, raising=False)
    ready = {
        "3d_column_series.msh": {
            "path": str(tmp_path / "unread.msh"),
            "sha256": "0" * 64,
        }
    }
    monkeypatch.setattr(
        field, "ensure_gmsh_mesh", lambda my_d: contextlib.nullcontext(ready)
    )

    assert main(["field", "--draw", "3d_column_series"]) in (0, None)
    assert len(drawn) == 1
    assert drawn[0][0] == "3d_column_series"
    assert drawn[0][1].name == "plots"
    assert drawn[0][1].parent.parent == folder.resolve() / "mesh_check"
    assert not (folder.parent.resolve() / "plots").exists()


def _beside(json_path: Path, content: dict, mesh: str) -> Path:
    """`content` written to `json_path`, the mesh it names, grids/<NAME>, beside it holding `mesh`."""
    (json_path.parent / "grids").mkdir(parents=True, exist_ok=True)
    (json_path.parent / "grids" / NAME).write_text(mesh)
    json_path.write_text(json.dumps(content))
    return json_path


def _solved_on(
    monkeypatch: pytest.MonkeyPatch, project: Path, json_path: Path, content: dict
) -> None:
    """The field of `json_path` solved in the field project `project`."""
    monkeypatch.setenv("RASER_PROJECT_PATH", str(project))
    field.solve({**_asked(), "det_name": str(json_path), "_files": {"device": content}})
    monkeypatch.delenv("RASER_PROJECT_PATH")


def _field_line(capsys: pytest.CaptureFixture[str]) -> str:
    (line,) = [
        line for line in capsys.readouterr().out.splitlines() if ": field " in line
    ]
    return line


@pytest.fixture
def whole_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    """A solve lists the weighting field and the capacitances as solved too."""
    monkeypatch.setattr(field, "_empty_devsim", lambda: None)
    monkeypatch.setattr(
        field, "_capacitance", lambda kwargs: _bump(kwargs, "capacitance")
    )
    monkeypatch.setattr(field, "_weighting_written", lambda folder, device, bias: True)


# Deliberate change: device_file_of_run looking the bare name up again once
# the run is in the field project of that name, which holds a json of its own.
def test_an_application_takes_the_json_its_name_finds_in_the_application_not_in_the_field_project(
    tmp_path: Path,
    project: Path,
    ramps: list[str],
    whole_fields: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from raser.cli.raser import main

    work = tmp_path / "W"
    content = device_json("3d_column_series")
    content["mesh"]["gmsh_mesh"]["file"] = f"grids/{NAME}"
    # The field project of the name holds a json of its own beside a mesh of
    # 4525 nodes; the application holds the same json beside one of 1187.
    of_project = _beside(
        work / "3d_column_series" / "device.json", content, "mesh of 4525 nodes\n"
    )
    of_app = _beside(
        work / "bmos" / "components" / "device" / "3d_column_series.json",
        content,
        "mesh of 1187 nodes\n",
    )
    _solved_on(monkeypatch, work / "3d_column_series", of_project, content)
    assert ramps == ["mesh of 4525 nodes\n"] * 2
    monkeypatch.chdir(work)
    config = json.loads(
        (SOURCE / "raser" / "templates" / "bmos" / "config.json").read_text()
    )
    config["device"] = "3d_column_series"
    config["field"]["voltage"] = -50
    (work / "bmos" / "config.json").write_text(json.dumps(config))

    capsys.readouterr()
    main(["field", str(work / "bmos"), "--dry-run"])
    assert ": field to be made for " in _field_line(capsys)

    # Inside a run of the application, in the field project of the name too,
    # the device is the json of the application, found once.
    from raser.lifecycle.workflow import WORKFLOWS
    from raser.lifecycle.workflow import _device_of_run
    from raser.lifecycle.workflow import device_file_of_run
    from raser.supports.paths import project_root_context

    bmos = WORKFLOWS["bmos"]
    with (
        project_root_context(work / "bmos"),
        _device_of_run(
            bmos, {"det_name": "3d_column_series", "_application": True}, work / "bmos"
        ),
    ):
        with project_root_context(work / "3d_column_series"):
            assert device_file_of_run() == of_app.resolve()

    # The field it starts is given that json by its path, and once it is
    # solved on the mesh beside it, the field is ready.
    started: list[list[str]] = []
    monkeypatch.setattr(
        field,
        "execute",
        lambda workflow, kwargs, register: started.append(kwargs["_argv"]),
    )
    with pytest.raises(RuntimeError, match="is still not ready"):
        main(["field", str(work / "bmos")])
    assert [words[:2] for words in started] == [["field", str(of_app.resolve())]]
    _solved_on(monkeypatch, work / "3d_column_series", of_app.resolve(), content)
    assert ramps[2:] == ["mesh of 1187 nodes\n"] * 2
    capsys.readouterr()
    main(["field", str(work / "bmos"), "--dry-run"])
    assert ": field ready for " in _field_line(capsys)


# Deliberate change: a relative device of the config.json of a benchmark
# taken from the folder the command is given in.
def test_a_relative_device_of_a_benchmark_config_is_beside_the_experiment_wherever_the_command_is_given(
    tmp_path: Path,
    project: Path,
    ramps: list[str],
    whole_fields: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from raser.cli.raser import main

    content = device_json("3d_column_series")
    content["mesh"]["gmsh_mesh"]["file"] = f"grids/{NAME}"
    signal = project / "signal"
    beside = _beside(
        signal / "alternative" / "copy.json", content, "mesh of 1187 nodes\n"
    )
    elsewhere = tmp_path / "elsewhere"
    other = _beside(
        elsewhere / "alternative" / "copy.json", content, "mesh of 4525 nodes\n"
    )
    empty = tmp_path / "empty"
    empty.mkdir()
    # Only the field of the json of the same path from the other folder is solved.
    field.solve({**_asked(), "det_name": str(other), "_files": {"device": content}})
    config = json.loads(
        (
            SOURCE
            / "raser"
            / "templates"
            / "HPK-Si-PiN"
            / "signal"
            / "config.json"
        ).read_text()
    )
    config["device"] = "alternative/copy.json"
    config["field"]["voltage"] = -50
    (signal / "config.json").write_text(json.dumps(config))

    def asked_from(folder: Path) -> tuple[str, str]:
        monkeypatch.chdir(folder)
        capsys.readouterr()
        main(["field", str(signal), "--dry-run"])
        line = _field_line(capsys)
        assert main(["status", str(signal)]) == 0
        return line.split(": field ")[1].split(" for ")[0], capsys.readouterr().out

    for folder in (signal, elsewhere, empty):
        state, shown = asked_from(folder)
        assert state == "to be made", folder
        assert shown.startswith(
            f"{signal.resolve() / 'runs' / 'default'}: not started"
        ), shown

    field.solve({**_asked(), "det_name": str(beside), "_files": {"device": content}})
    for folder in (signal, elsewhere, empty):
        assert asked_from(folder)[0] == "ready", folder


# Deliberate change: the device drawn named again by str(Path(...)), which
# drops the ./ of a file without a suffix and makes it a bare name.
@pytest.mark.parametrize(
    "cut_short", [True, False], ids=["broken experiment", "blank project"]
)
def test_a_drawing_of_a_file_without_a_suffix_draws_the_mesh_beside_it_and_reads_the_device_once(
    tmp_path: Path, made: list[Path], monkeypatch: pytest.MonkeyPatch, cut_short: bool
) -> None:
    from raser.cli.raser import main

    content = device_json("3d_column_series")
    content["mesh"]["gmsh_mesh"]["file"] = f"grids/{NAME}"
    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)
    here = tmp_path / "here"
    if cut_short:
        broken = here / "field"
        broken.mkdir(parents=True)
        (broken / "config.json").write_text('{"workflow": "fi')
    _beside(here / "3d_column_series", content, "mesh of 1187 nodes\n")
    monkeypatch.chdir(here)
    drawn = _drawn(monkeypatch)
    built: list[tuple] = []
    init = Detector.__init__

    def counted(self, *args, **kwargs):
        built.append(args)
        init(self, *args, **kwargs)

    monkeypatch.setattr(Detector, "__init__", counted)

    assert main(["field", "--draw", "./3d_column_series"]) in (0, None)
    assert [one["read"] for one in drawn] == ["mesh of 1187 nodes\n"]
    assert built == [((here / "3d_column_series").resolve(),)]
    assert made == []


def test_a_drawing_handed_no_mesh_of_the_name_the_device_gives_draws_nothing(
    project: Path, made: list[Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    import contextlib

    own = _own(project, "mesh A\n")
    drawn = _drawn(monkeypatch)
    ensure = field.ensure_gmsh_mesh

    @contextlib.contextmanager
    def emptied(my_d):
        with ensure(my_d) as files:
            files.clear()
            own.write_text("mesh B\n")  # what is beside the json is not read instead
            yield files

    monkeypatch.setattr(field, "ensure_gmsh_mesh", emptied)
    with pytest.raises(
        RuntimeError,
        match=f"the Gmsh mesh {NAME} of .* was not made ready for this run",
    ):
        field.run(
            vars(build_parser().parse_args(["field", "--draw", "3d_column_series"]))
        )
    assert drawn == []


def test_a_device_a_run_does_not_find_is_told_once_the_run_asks_for_its_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raser.lifecycle.workflow import WORKFLOWS
    from raser.lifecycle.workflow import _device_of_run
    from raser.lifecycle.workflow import device_file_of_run

    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)
    monkeypatch.chdir(tmp_path)
    kwargs = {"det_name": "no-such-device"}
    build_parser()
    with _device_of_run(WORKFLOWS["signal"], kwargs, tmp_path):
        for _ in range(2):
            with pytest.raises(FileNotFoundError, match="device/no-such-device.json"):
                device_file_of_run()
    assert device_file_of_run() is None


# Deliberate change: a json the command names by its path, gone by the time
# the run begins, found as that path all the same, and the mesh looked for
# beside where it was.
@pytest.mark.parametrize("named", ["file", "folder"])
def test_a_device_path_gone_before_the_run_begins_is_told_and_takes_no_field_of_another_mesh(
    project: Path,
    ramps: list[str],
    whole_fields: None,
    named: str,
) -> None:
    from raser.lifecycle.workflow import WORKFLOWS
    from raser.lifecycle.workflow import _device_of_run
    from raser.lifecycle.workflow import device_file_of_run

    content = device_json("3d_column_series")
    content["mesh"]["gmsh_mesh"]["file"] = f"grids/{NAME}"
    alternative = project / "alternative"
    if named == "file":
        # The json taken away, its mesh left beside where it was.
        solved = _beside(alternative / "copy.json", content, "mesh of 1187 nodes\n")
        target = solved
    else:
        # The folder taken away; the folder above it has a mesh of the name.
        solved = _beside(project / "copy.json", content, "mesh of 4525 nodes\n")
        _beside(alternative / "device.json", content, "mesh of 1187 nodes\n")
        target = alternative
    field.solve({**_asked(), "det_name": str(solved), "_files": {"device": content}})
    options = {"voltage": -50.0, "irradiation_flux": None, "mode": "full"}
    with _device_of_run(WORKFLOWS["signal"], {"det_name": str(solved)}, project):
        assert field.ready(options, {"device": content}) == _node(project)
    if named == "file":
        solved.unlink()
    else:
        shutil.rmtree(alternative)

    with _device_of_run(WORKFLOWS["signal"], {"det_name": str(target)}, project):
        for asked in (
            device_file_of_run,
            lambda: field.ready(options, {"device": content}),
        ):
            with pytest.raises(FileNotFoundError) as told:
                asked()
            assert str(told.value).startswith(f"{target}: no such device file")

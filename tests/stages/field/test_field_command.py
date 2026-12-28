from __future__ import annotations

import contextlib
import json
import sys
import types
from pathlib import Path
from typing import Any

import h5py
import pytest

from raser.stages import field
from raser.cli.raser import build_parser
from raser.core.device.build_device import Detector
from raser.core.device.build_device import device_json
import raser.core.field as core_field
from raser.core.field import saved_point
from raser.core.field.assets import field_pickle_path
from raser.core.field.reading import Reading
from raser.lifecycle import nodes
from raser.lifecycle.workflow import Workflow


def _parsed(*words: str) -> dict[str, Any]:
    """The options a job of the field command receives."""
    argv = ["field", "HPK-Si-PiN", *words]
    run = {
        "_run_path": "/no such folder",
        "_files": {"device": device_json("HPK-Si-PiN")},
    }
    parsed = vars(build_parser().parse_args(argv))
    parsed["mode"] = parsed["mode"] or "full"
    return {**parsed, "_argv": argv, **run}


def _read() -> dict[str, Any]:
    """What a solve of HPK-Si-PiN reads from it: the dimension of its field."""
    reading = Reading(Detector("HPK-Si-PiN"))
    reading.dimension
    return reading.read


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The project the field is solved in, and what the solve reads from the device."""
    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path))
    monkeypatch.setattr("raser.lifecycle.workflow._commit", lambda: "abc")
    monkeypatch.setattr(field, "_read_of", lambda kwargs: {"read": _read()})
    return tmp_path


def _node(
    project: Path, parsed: dict[str, Any], solved: dict[str, list[float]]
) -> Path:
    """The whole node of the field under the settings of `parsed`, with `solved` in its node.json."""
    inputs = {
        "settings": field._settings(parsed, parsed["_files"]["device"]),
        "read": _read(),
    }
    folder = project / "field" / "nodes" / nodes.node_of(inputs)
    part = nodes.start(folder, "field", inputs, {"code": "abc"})
    record = nodes.read(part)
    (part / "node.json").write_text(json.dumps({**record, "solved": solved}))
    for bias in solved.get("weighting", []):  # of its one read-out electrode
        (part / "weightingfield" / "top").mkdir(parents=True, exist_ok=True)
        field_pickle_path(part / "weightingfield" / "top", "Potential", bias).touch()
        field_pickle_path(
            part / "weightingfield" / "top", "Capacitance", bias
        ).with_suffix(".json").touch()
    return nodes.finish(part)


@pytest.fixture
def solves(project: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """What a field command solves, and where it empties devsim, in order."""
    done: list[str] = []

    def ramp_or_weighting(kwargs: dict[str, Any], cv: bool, wf: bool) -> None:
        done.append("wf" if wf else "iv+cv" if cv else "iv")

    monkeypatch.setattr(field, "_ramp_or_weighting", ramp_or_weighting)
    monkeypatch.setattr(
        field, "_capacitance", lambda kwargs: done.append(f"cv at {kwargs['cv']}")
    )
    monkeypatch.setattr(field, "_empty_devsim", lambda: done.append("emptied"))
    return done


@pytest.mark.parametrize(
    ("options", "solved"),
    [
        ((), ["iv+cv", "emptied", "cv at None", "emptied", "wf"]),
        (("-iv",), ["iv"]),
        (("-cv",), ["cv at True"]),
        (("-cv", "0"), ["cv at 0.0"]),
        (("-wf",), ["wf"]),
        (("-w", "-c", "100"), ["cv at 100.0", "emptied", "wf"]),
        (("-wf", "-cv", "-iv"), ["iv", "emptied", "cv at True", "emptied", "wf"]),
    ],
)
def test_the_parts_named_are_solved_in_order_with_devsim_emptied_between_them(
    solves: list[str], options: tuple[str, ...], solved: list[str]
) -> None:
    field.solve(_parsed(*options))

    assert solves == solved


def test_a_capacitance_is_refused_at_a_bias_the_field_was_not_saved_at(
    tmp_path: Path,
) -> None:
    (tmp_path / "100.0V.devsim").touch()

    with pytest.raises(FileNotFoundError, match=r"150.*100\.0V\.devsim"):
        saved_point.capacitance(None, tmp_path, 150, {})


def _record(change=lambda device: None, flux=None) -> dict[str, Any]:
    device = device_json("HPK-Si-PiN")
    change(device)
    return {"options": {"irradiation_flux": flux}, "files": {"device": device}}


def test_a_field_is_out_of_date_for_what_its_solve_read_its_flux_and_its_settings() -> (
    None
):
    solved = Reading(Detector("HPK-Si-PiN"))
    solved.dimension
    solved.mobility_model
    solved.bandgap_narrowing
    solved.srh_lifetime
    solved.device_dict["doping"]["Donors"]
    old = {**_record(), "read": solved.read}

    assert field.outdated(old, _record()) is None
    assert (
        field.outdated(old, _record(lambda device: device.update(capacitance_pF=9.9)))
        is None
    )
    # The bias of the device is the bias of a record that gives none.
    assert (
        field.outdated(old, _record(lambda device: device["bias"].update(voltage=1.0)))
        == "another voltage"
    )
    assert "doping.Donors" in field.outdated(
        old, _record(lambda device: device["doping"].update(Donors="1e18"))
    )
    assert "flux" in field.outdated(old, _record(flux=1e15))
    assert '"field"' in field.outdated(
        old,
        _record(
            lambda device: device.update(field={"solver": {"ac": {"frequency": 1.0}}})
        ),
    )
    assert (
        field.outdated(_record(), _record(lambda device: device["doping"].clear()))
        is None
    )


@pytest.mark.parametrize(
    ("options", "solved"),
    [
        ((), ["cv at None"]),
        (("-bias", "100"), []),
        (("-bias", "300"), ["iv+cv", "emptied", "cv at None", "emptied", "wf"]),
        (("-cv",), ["cv at True"]),
        (("-cv", "100"), []),
        (("-iv", "-cv", "0", "-wf"), ["cv at 0.0"]),
    ],
)
def test_a_part_that_node_json_lists_as_solved_is_left_as_it_is(
    solves: list[str], project: Path, options: tuple[str, ...], solved: list[str]
) -> None:
    listed = {
        "potential": [0.0, 100.0, 200.0],
        "capacitance": [100.0],
        "weighting": [100.0, 200.0],
    }
    parsed = _parsed(*options)
    _node(project, parsed, listed)

    field.solve(parsed)

    assert solves == solved


# Deliberate change: _parts taking the weighting field for solved from
# node.json alone (`and _weighting_written(...)` left out), or
# _weighting_written asking for the potentials alone: a node solved before the
# capacitances were written has no Capacitance_200V.json.
@pytest.mark.parametrize("lacking", ["Potential_200V.pkl", "Capacitance_200V.json"])
def test_a_weighting_field_listed_without_a_file_of_an_electrode_is_solved_again(
    solves: list[str], project: Path, lacking: str
) -> None:
    parsed = _parsed("-wf")
    folder = _node(project, parsed, {"potential": [0.0, 200.0], "weighting": [200.0]})
    (folder / "weightingfield" / "top" / lacking).unlink()

    field.solve(parsed)

    assert solves == ["wf"]


@pytest.mark.parametrize(
    "chosen",
    [
        {"direct_solver": "mkl_pardiso"},  # devsim with MKL has no solver_callback
        {"direct_solver": "custom", "solver_callback": "the UMFPACK shim"},
    ],
)
def test_emptying_devsim_keeps_the_linear_solver_it_had(
    monkeypatch: pytest.MonkeyPatch, chosen: dict[str, str]
) -> None:
    parameters = {**chosen, "of the device that is emptied": 1.0}

    def get_parameter(name: str) -> object:
        if name not in parameters:
            raise RuntimeError(f'Cannot find parameter "{name}"')
        return parameters[name]

    devsim = types.SimpleNamespace(
        get_parameter=get_parameter,
        get_parameter_list=lambda: list(parameters),
        set_parameter=lambda name, value: parameters.update({name: value}),
        reset_devsim=parameters.clear,
    )
    monkeypatch.setitem(sys.modules, "devsim", devsim)

    field._empty_devsim()

    assert parameters == chosen


def test_a_mode_that_is_not_there_yet_is_refused() -> None:
    with pytest.raises(
        NotImplementedError,
        match=r"^the semi_fast mode of a field is not there yet: only field\.mode 'full' is$",
    ):
        field.solve(_parsed("--mode", "semi_fast"))


@pytest.mark.parametrize("mode", ["tdr", "lifetime"])
def test_tcad_trapping_option_without_ext_is_refused(mode: str) -> None:
    parsed = _parsed("--tcad-trapping", mode)
    with pytest.raises(ValueError, match="--tcad-trapping is only valid with -ext"):
        field.settings(parsed)
    with pytest.raises(ValueError, match="--tcad-trapping is only valid with -ext"):
        field.job_command(parsed)
    with pytest.raises(ValueError, match="--tcad-trapping is only valid with -ext"):
        field.solve(parsed)
    with pytest.raises(ValueError, match="--tcad-trapping is only valid with -ext"):
        field.run(parsed)


def test_tcad_trapping_rejects_unsupported_mode_with_ext() -> None:
    parsed = {**_parsed("-ext", "device.tdr"), "tcad_trapping": "bogus"}
    with pytest.raises(
        ValueError,
        match=r"unsupported --tcad-trapping mode 'bogus': choose 'tdr' or 'lifetime'",
    ):
        field.settings(parsed)


def test_tcad_trapping_mode_and_flip_change_the_node_fingerprint(
    tmp_path: Path,
) -> None:
    tdr = tmp_path / "device.tdr"
    with h5py.File(tdr, "w") as source:
        source.create_group("collection/geometry_0/state_0")
    import_args = ("-ext", str(tdr), "-bias", "100")
    device = device_json("HPK-Si-PiN")

    non_tcad = field.settings(_parsed("-bias", "100"))
    assert non_tcad == {"umf": False, "imported": None}
    assert "tcad_trapping" not in non_tcad
    assert "flip" not in non_tcad

    default_import = field.settings(_parsed(*import_args))
    explicit_tdr = field.settings(_parsed(*import_args, "--tcad-trapping", "tdr"))
    lifetime_import = field.settings(
        _parsed(*import_args, "--tcad-trapping", "lifetime")
    )
    flipped_import = field.settings(_parsed(*import_args, "-flip"))

    assert default_import == explicit_tdr
    # a TCAD import always records its mode and direction, so that a field
    # imported before them, or under the other mode, is not reused
    assert default_import["tcad_trapping"] == "tdr"
    assert default_import["flip"] is False
    assert lifetime_import["tcad_trapping"] == "lifetime"
    assert lifetime_import["imported"] == default_import["imported"]
    assert flipped_import["flip"] is True
    assert flipped_import != default_import

    for arguments in (
        import_args,
        (*import_args, "--tcad-trapping", "lifetime"),
        (*import_args, "-flip"),
    ):
        node = nodes.node_of(
            {"settings": field._settings(_parsed(*arguments), device), "read": _read()}
        )
        assert node not in {
            nodes.node_of(
                {"settings": field._settings(_parsed(*other), device), "read": _read()}
            )
            for other in (
                import_args,
                (*import_args, "--tcad-trapping", "lifetime"),
                (*import_args, "-flip"),
            )
            if other != arguments
        }

    cmd_default = field.job_command(_parsed(*import_args))
    assert all(not word.startswith("--tcad-trapping") for word in cmd_default)
    cmd_lifetime = field.job_command(
        _parsed(*import_args, "--tcad-trapping", "lifetime")
    )
    assert "--tcad-trapping=lifetime" in cmd_lifetime


def _experiment_parsed(folder: Path, *words: str) -> dict[str, Any]:
    """The options a job of the field command receives for an experiment folder."""
    argv = ["field", str(folder), *words]
    parsed = vars(build_parser().parse_args(argv))
    return {
        **parsed,
        "_files": {"device": device_json("HPK-Si-PiN")},
        "_components_of": {"chain": ()},
    }


@pytest.mark.parametrize(
    "options",
    [
        ("-ext", "device.tdr"),
        ("--tcad-trapping", "lifetime"),
        ("-flip",),
        ("-ext", "device.tdr", "--tcad-trapping", "lifetime", "-flip"),
    ],
)
@pytest.mark.parametrize("plain_field_there", [False, True])
def test_an_experiment_folder_refuses_tcad_import_options_at_once(
    project: Path,
    options: tuple[str, ...],
    plain_field_there: bool,
) -> None:
    experiment = project / "experiment"
    experiment.mkdir()
    (experiment / "config.json").write_text(json.dumps({"workflow": "chain toy"}))
    if plain_field_there:
        # a plain field of the device is already there; the refusal does not
        # depend on whether the shared field exists
        _node(project, _parsed(), {"potential": [0.0], "weighting": [0.0]})

    with pytest.raises(ValueError, match="experiment folder entry.*does not take"):
        field.run(_experiment_parsed(experiment, *options))


def test_an_experiment_folder_still_takes_a_plain_command(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    experiment = project / "experiment"
    experiment.mkdir()
    (experiment / "config.json").write_text(json.dumps({"workflow": "chain toy"}))
    made: list[Path] = []
    monkeypatch.setitem(field.WORKFLOWS, "chain toy", Workflow(name="chain toy"))
    monkeypatch.setattr(
        field, "project_root_context", lambda *arguments: contextlib.nullcontext()
    )
    monkeypatch.setattr(
        field, "make_shared", lambda workflow, kwargs, folder: made.append(folder)
    )

    field.run(_experiment_parsed(experiment))

    assert made == [experiment.resolve()]


def test_an_experiment_in_the_current_directory_needs_no_argument(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    experiment = project / "experiment"
    experiment.mkdir()
    (experiment / "config.json").write_text(json.dumps({"workflow": "chain toy"}))
    monkeypatch.chdir(experiment)
    made: list[Path] = []
    monkeypatch.setitem(field.WORKFLOWS, "chain toy", Workflow(name="chain toy"))
    monkeypatch.setattr(
        field, "project_root_context", lambda *args: contextlib.nullcontext()
    )
    monkeypatch.setattr(
        field, "make_shared", lambda workflow, kwargs, folder: made.append(folder)
    )
    kwargs = _experiment_parsed(experiment)
    kwargs["det_name"] = None

    field.run(kwargs)

    assert made == [experiment.resolve()]
    assert field.project_of(None) == field.paths.infer_project_root(None)


def test_import_forwards_tcad_trapping_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raser.core.field import tcad

    tdr = tmp_path / "device.tdr"
    tdr.write_bytes(b"synthetic-tdr-payload")
    seen: list[tuple[Any, ...]] = []

    def fake_import(path, my_d, folder, asked, flip, trapping="tdr", *, threads=None):
        seen.append((path, my_d.det_name, folder, asked, flip, trapping, threads))
        return -200.0

    monkeypatch.setattr(tcad, "import_field", fake_import)
    parsed = _parsed(
        "-ext", str(tdr), "--tcad-trapping", "lifetime", "-bias", "-200", "--threads", "8"
    )
    parsed["_run_path"] = str(tmp_path / "node")

    field._import(parsed)

    assert seen == [
        (str(tdr), "HPK-Si-PiN", str(tmp_path / "node"), -200.0, False, "lifetime", 8)
    ]


def test_solver_merge_rejects_unknown_key_and_strips_comment() -> None:
    diamond = device_json("Su2020-Diamond")
    typo = json.loads(json.dumps(diamond))
    vs = typo["field"]["solver"]["voltage_step"]
    vs["maximum_iteratons"] = vs.pop("maximum_iterations")
    with pytest.raises(ValueError) as exc:
        field._solver({"det_name": "Su2020-Diamond", "_files": {"device": typo}})
    message = str(exc.value)
    assert "Su2020-Diamond" in message
    assert "field.solver.voltage_step" in message
    assert "maximum_iteratons" in message

    commented = json.loads(json.dumps(diamond))
    commented["field"]["solver"]["comment"] = "solver note"
    commented["field"]["solver"]["voltage_step"]["comment"] = "step note"
    merged = field._solver({"det_name": "Su2020-Diamond", "_files": {"device": commented}})
    assert merged["voltage_step"]["maximum_iterations"] == 150
    assert "comment" not in merged
    assert "comment" not in merged["voltage_step"]


def test_voltage_step_comment_does_not_expire_a_diamond_field():
    diamond = device_json("Su2020-Diamond")
    noted = json.loads(json.dumps(diamond))
    noted["field"]["solver"]["voltage_step"]["comment"] = "step note"
    detector = Reading(Detector("Su2020-Diamond", diamond))
    detector.mobility_model
    detector.bandgap_narrowing
    detector.device_dict["field"]["solver"]
    old = {"options": {}, "files": {"device": diamond}, "read": detector.read}
    record = {"options": {}, "files": {"device": noted}}
    assert field.outdated(old, record) is None
    assert field.outdated({**record, "read": detector.read}, old) is None
    noted["field"]["solver"]["voltage_step"]["maximum_iterations"] += 1
    assert (
        field.outdated(old, record) == 'other settings under "field" in the device file'
    )


def test_threads_belongs_to_job_runtime_command_not_job_command() -> None:
    parsed = _parsed("-bias", "100", "--threads", "8")
    assert "--threads" not in field.job_command(parsed)
    assert field.job_runtime_command(parsed) == ["--threads", "8"]
    assert field.job_runtime_command(_parsed("-bias", "100")) == []


@pytest.mark.parametrize("fail", [False, True])
def test_ramp_or_weighting_and_capacitance_empty_devsim_on_exit(
    fail: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    emptied: list[str] = []
    monkeypatch.setattr(field, "_empty_devsim", lambda: emptied.append("emptied"))
    monkeypatch.setitem(sys.modules, "devsim", types.SimpleNamespace())

    fake_solver = types.ModuleType("raser.core.field.solver_section")

    def fake_main(_kwargs: dict[str, Any]) -> None:
        if fail:
            raise RuntimeError("boom-main")

    fake_solver.main = fake_main  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "raser.core.field.solver_section", fake_solver)
    monkeypatch.setattr(core_field, "solver_section", fake_solver, raising=False)

    kwargs = {**_parsed("-bias", "20", "-iv"), "_run_path": str(tmp_path)}
    if fail:
        with pytest.raises(RuntimeError, match="boom-main"):
            field._ramp_or_weighting(kwargs, cv=False, wf=False)
    else:
        field._ramp_or_weighting(kwargs, cv=False, wf=False)
    assert emptied == ["emptied"]

    def fake_cap(*_args: Any, **_kw: Any) -> tuple[float, float]:
        if fail:
            raise RuntimeError("boom-cv")
        return (123.0, 1e4)

    monkeypatch.setattr(saved_point, "capacitance", fake_cap)
    fake_ms = types.ModuleType("raser.core.field.save_milestone")
    fake_ms.save_solved = lambda *_args, **_kw: None  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "raser.core.field.save_milestone", fake_ms)
    monkeypatch.setattr(core_field, "save_milestone", fake_ms, raising=False)

    cv_kwargs = {**_parsed("-bias", "20", "-cv"), "_run_path": str(tmp_path)}
    if fail:
        with pytest.raises(RuntimeError, match="boom-cv"):
            field._capacitance(cv_kwargs)
    else:
        field._capacitance(cv_kwargs)
    assert emptied == ["emptied", "emptied"]


def test_ramp_or_weighting_and_capacitance_skip_empty_devsim_when_devsim_not_loaded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    emptied: list[str] = []
    monkeypatch.setattr(field, "_empty_devsim", lambda: emptied.append("emptied"))
    monkeypatch.delitem(sys.modules, "devsim", raising=False)

    fake_solver = types.ModuleType("raser.core.field.solver_section")
    fake_solver.main = lambda _kwargs: None  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "raser.core.field.solver_section", fake_solver)
    monkeypatch.setattr(core_field, "solver_section", fake_solver, raising=False)

    field._ramp_or_weighting(
        {**_parsed("-bias", "20", "-iv"), "_run_path": str(tmp_path)},
        cv=False,
        wf=False,
    )

    monkeypatch.setattr(saved_point, "capacitance", lambda *_args, **_kw: (123.0, 1e4))
    fake_ms = types.ModuleType("raser.core.field.save_milestone")
    fake_ms.save_solved = lambda *_args, **_kw: None  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "raser.core.field.save_milestone", fake_ms)
    monkeypatch.setattr(core_field, "save_milestone", fake_ms, raising=False)
    field._capacitance({**_parsed("-bias", "20", "-cv"), "_run_path": str(tmp_path)})

    assert emptied == []


@pytest.mark.devsim
def test_field_solve_leaves_devsim_empty_for_subsequent_mesh_draw(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import devsim

    from raser.core.field import mesh_draw

    monkeypatch.setenv("MPLBACKEND", "Agg")
    field._empty_devsim()
    try:
        field.solve(_parsed("-bias", "20", "-iv", "-wf"))
        assert list(devsim.get_device_list()) == []
        assert list(devsim.get_mesh_list()) == []

        data = mesh_draw.mesh_of(Detector("HPK-Si-PiN"))
        assert len(data["points"]) > 0
        assert list(devsim.get_device_list()) == []
        assert list(devsim.get_mesh_list()) == []
    finally:
        field._empty_devsim()

from __future__ import annotations

import json
from itertools import pairwise

import devsim
import pytest

from raser.core.device.build_device import device_json
from raser.core.field import solver_section
from raser.core.field.saved_point import load_point
from raser.core.field.saved_point import save_point
from raser.stages.field import _solver

pytestmark = pytest.mark.devsim


def test_the_bias_ramp_caps_successful_steps_and_reaches_the_target(tmp_path, capsys) -> None:
    name = "HPK-Si-PiN"
    definition = device_json(name)
    hephy = device_json("Virtual-HEPHY-SiC-AC-LGAD")
    definition.setdefault("field", {})["solver"] = hephy["field"]["solver"]
    kwargs = {
        "target": name, "bias": 6.0, "cv": False, "wf": False,
        "irradiation_flux": None, "_field_directory": str(tmp_path),
        "_files": {"device": definition},
    }
    solver_section._forget_devices()
    try:
        solver_section.main({**kwargs, "solver": _solver(kwargs)})
    finally:
        solver_section._forget_devices()
    voltages = [0.0] + [
        float(line.split("voltage = ")[1].split(",")[0])
        for line in capsys.readouterr().out.splitlines()
        if line.startswith("Convergence success")
    ]

    assert voltages[-1] == 6.0
    assert all(0.0 < end - start <= 2.0 for start, end in pairwise(voltages))


def _bar(device: str) -> None:
    devsim.create_1d_mesh(mesh=device)
    devsim.add_1d_mesh_line(mesh=device, pos=0.0, ps=0.1, tag="left")
    devsim.add_1d_mesh_line(mesh=device, pos=1.0, ps=0.1, tag="right")
    devsim.add_1d_contact(mesh=device, name="left", tag="left", material="metal")
    devsim.add_1d_contact(mesh=device, name="right", tag="right", material="metal")
    devsim.add_1d_region(mesh=device, material="Silicon", region="bar", tag1="left", tag2="right")
    devsim.finalize_mesh(mesh=device)
    devsim.create_device(mesh=device, device=device)


def test_a_saved_point_read_back_evaluates_a_model_on_the_parameters_it_was_saved_with(
    tmp_path,
) -> None:
    _bar("saved")
    # a model on a parameter of each kind, none of which create_parameter knows
    devsim.set_parameter(name="of_everything", value=2.0)
    devsim.set_parameter(device="saved", name="of_the_device", value=3.0)
    devsim.set_parameter(device="saved", region="bar", name="of_the_region", value=5.0)
    devsim.node_model(
        device="saved", region="bar", name="product", equation="of_everything*of_the_device*of_the_region"
    )
    save_point("saved", tmp_path / "1.0V.devsim")

    # devsim forgets the device and its parameters; the global one is left at another value
    devsim.delete_device(device="saved")
    devsim.delete_mesh(mesh="saved")
    devsim.set_parameter(name="of_everything", value=7.0)
    load_point("saved", tmp_path / "1.0V.devsim")

    values = devsim.get_node_model_values(device="saved", region="bar", name="product")
    assert values == pytest.approx([30.0] * len(values), rel=1e-12, abs=0)


def test_a_saved_point_holds_no_global_permittivity(tmp_path) -> None:
    _bar("saved_global")
    # the permittivity of a region, and one from a time it was global
    devsim.set_parameter(name="of_everything", value=2.0)
    devsim.set_parameter(name="Permittivity", value=2.2e-12)
    devsim.set_parameter(device="saved_global", region="bar", name="Permittivity", value=1.1e-12)
    save_point("saved_global", tmp_path / "1.0V.devsim")
    parameters_file = tmp_path / "1.0V.parameters.json"
    kept = json.loads(parameters_file.read_text())

    assert "Permittivity" not in kept["global"]
    assert kept["regions"]["bar"]["Permittivity"] == pytest.approx(1.1e-12, rel=1e-12, abs=0)

    # an old point, saved when every region without one read the global value
    kept["global"]["Permittivity"] = 2.2e-12
    parameters_file.write_text(json.dumps(kept))
    solver_section._forget_devices()
    assert "Permittivity" not in devsim.get_parameter_list()

    load_point("saved_global", tmp_path / "1.0V.devsim")
    try:
        assert "Permittivity" not in devsim.get_parameter_list()
        assert devsim.get_parameter(device="saved_global", region="bar", name="Permittivity") == (
            pytest.approx(1.1e-12, rel=1e-12, abs=0)
        )
        # the rest of the global parameters is read back
        assert devsim.get_parameter(name="of_everything") == pytest.approx(2.0)
    finally:
        devsim.delete_device(device="saved_global")
        devsim.delete_mesh(mesh="saved_global")


@pytest.mark.parametrize("threads", [None, 16])
def test_a_saved_point_sets_assembly_threads_for_the_current_solve(
    tmp_path, monkeypatch: pytest.MonkeyPatch, threads: int | None
) -> None:
    from raser.core.field import saved_point

    _bar("saved_threads")
    devsim.set_parameter(name="threads_available", value=4)
    devsim.set_parameter(name="threads_task_size", value=1024)
    save_point("saved_threads", tmp_path / "1.0V.devsim")
    parameters_file = tmp_path / "1.0V.parameters.json"
    kept = json.loads(parameters_file.read_text())

    assert "threads_available" not in kept["global"]
    assert "threads_task_size" not in kept["global"]

    # Simulate an older saved point created by a 4-CPU job loaded on a 1-CPU slot
    kept["global"]["threads_available"] = 4
    kept["global"]["threads_task_size"] = 2048
    parameters_file.write_text(json.dumps(kept))

    monkeypatch.setattr(
        saved_point.os,
        "sched_getaffinity",
        lambda _: {0},
        raising=False,
    )
    solver_section._forget_devices()
    assert devsim.get_parameter(name="threads_available") == 1
    assert devsim.get_parameter(name="threads_task_size") == saved_point.ASSEMBLY_TASK_SIZE

    if threads is None:
        load_point("saved_threads", tmp_path / "1.0V.devsim")
    else:
        load_point("saved_threads", tmp_path / "1.0V.devsim", threads=threads)
    try:
        assert devsim.get_parameter(name="threads_available") == (threads or 1)
        assert devsim.get_parameter(name="threads_task_size") == saved_point.ASSEMBLY_TASK_SIZE
    finally:
        devsim.delete_device(device="saved_threads")
        devsim.delete_mesh(mesh="saved_threads")


def test_a_point_saved_without_its_parameters_is_an_error_that_says_to_solve_again(tmp_path) -> None:
    _bar("bare")
    devsim.write_devices(file=str(tmp_path / "1.0V.devsim"), type="devsim")

    devsim.delete_device(device="bare")
    devsim.delete_mesh(mesh="bare")
    with pytest.raises(FileNotFoundError, match=r"1\.0V\.parameters\.json.*solved again"):
        load_point("bare", tmp_path / "1.0V.devsim")


def test_a_saved_point_whose_electrons_underflowed_gives_its_capacitance(tmp_path) -> None:
    from raser.core.device.build_device import Detector
    from raser.core.field import saved_point, solver_section

    solver_section._forget_devices()  # a saved point holds one device
    folder = tmp_path / "field"
    kwargs = {"target": "HPK-Si-PiN", "cv": None, "wf": False}
    solver_section.main({**kwargs, "irradiation_flux": None, "bias": 10.0, "_field_directory": str(folder)})
    # as a saved point of an undoped diamond reads back: some densities 0
    electrons = devsim.get_node_model_values(device="HPK-Si-PiN", region="HPK-Si-PiN", name="Electrons")
    zeros = [0.0] * 5 + list(electrons[5:])
    devsim.set_node_values(device="HPK-Si-PiN", region="HPK-Si-PiN", name="Electrons", values=zeros)
    save_point("HPK-Si-PiN", folder / "10.0V.devsim")
    solver_section._forget_devices()

    specific, _ = saved_point.capacitance(Detector("HPK-Si-PiN"), folder, 10.0, solver_section.SOLVER)

    assert specific > 0
    solver_section._forget_devices()


def test_a_saved_point_that_moves_in_the_uncut_step_gives_no_capacitance(tmp_path, monkeypatch) -> None:
    from raser.core.device.build_device import Detector
    from raser.core.field import saved_point, solver_section

    solver_section._forget_devices()  # a saved point holds one device
    folder = tmp_path / "field"
    kwargs = {"target": "HPK-Si-PiN", "cv": None, "wf": False}
    solver_section.main({**kwargs, "irradiation_flux": None, "bias": 0.0, "_field_directory": str(folder)})
    solver_section._forget_devices()
    kinds, solve = [], devsim.solve

    def recorded(**asked):
        kinds.append(asked["type"])
        return solve(**asked)

    def refused(*_, **__):
        raise devsim.error("Convergence failure!")

    monkeypatch.setattr(devsim, "solve", recorded)
    monkeypatch.setattr(saved_point, "solve_uncut", refused)
    try:
        with pytest.raises(devsim.error, match="Convergence failure"):
            saved_point.capacitance(Detector("HPK-Si-PiN"), folder, 0.0, solver_section.SOLVER)
    finally:
        solver_section._forget_devices()

    assert kinds == ["dc"]


def test_a_saved_point_has_one_capacitance_under_any_excitation(tmp_path) -> None:
    from raser.core.device.build_device import Detector
    from raser.core.field import saved_point, solver_section

    solver_section._forget_devices()  # a saved point holds one device
    folder = tmp_path / "field"
    kwargs = {"target": "HPK-Si-PiN", "cv": None, "wf": False}
    solver_section.main({**kwargs, "irradiation_flux": None, "bias": 10.0, "_field_directory": str(folder)})
    solver_section._forget_devices()

    # at 100 kHz, where the admittance is 1e4 times what the solve of devsim
    # is off by, about 1e-8 S/cm^2
    specific = []
    for real_v, imaginary_v in ((1.0, 0.0), (0.0, 2.0), (0.3, -0.4)):
        ac = {"real": real_v, "imaginary": imaginary_v, "frequency": 1e5}
        solved, _ = saved_point.capacitance(
            Detector("HPK-Si-PiN"), folder, 10.0, {**solver_section.SOLVER, "ac": ac}
        )
        specific.append(solved)
        solver_section._forget_devices()

    # 50 um of silicon, depleted: 11.9 x 8.854e-14 F/cm / 50 um = 211 pF/cm^2
    assert specific[0] == pytest.approx(211.0, rel=0.1, abs=0)
    # an excitation turned by a right angle and doubled is the same solve
    assert specific[1] == pytest.approx(specific[0], rel=1e-9, abs=0)
    assert specific[2] == pytest.approx(specific[0], rel=1e-3, abs=0)

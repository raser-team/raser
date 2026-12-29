"""UMFPACK as the linear solver of devsim, and the flags of the processor."""

from __future__ import annotations

import ctypes
import platform
from collections.abc import Iterator
from typing import Any

import devsim
import pytest

from raser.core.device.build_device import device_json
from raser.stages import field

umfshim = pytest.importorskip("devsim.umfpack.umfshim")

FE_DIVBYZERO = 4  # fenv.h of x86


@pytest.fixture(autouse=True)
def linear_solver_as_it_was() -> Iterator[None]:
    names = ("direct_solver", "solver_callback")
    before = {
        name: devsim.get_parameter(name=name)
        for name in names
        if name in devsim.get_parameter_list()
    }
    yield
    devsim.reset_devsim()
    for name, value in before.items():
        devsim.set_parameter(name=name, value=value)


def _flag_every_factorization(monkeypatch: pytest.MonkeyPatch, flag: int) -> None:
    factor = umfshim.dsobject.factor

    def flagged(self, **asked) -> None:
        factor(self, **asked)
        ctypes.CDLL(None).feraiseexcept(flag)

    monkeypatch.setattr(umfshim.dsobject, "factor", flagged)


def _solve_between_two_contacts() -> list[float]:
    """The potential on three nodes between 0 V and 1 V."""
    devsim.reset_devsim()
    field._load_umfpack()

    devsim.create_1d_mesh(mesh="m")
    for position, tag in ((0.0, "left"), (1.0, "right")):
        devsim.add_1d_mesh_line(mesh="m", pos=position, ps=0.5, tag=tag)
        devsim.add_1d_contact(mesh="m", name=tag, tag=tag, material="metal")
    devsim.add_1d_region(mesh="m", material="Si", region="r", tag1="left", tag2="right")
    devsim.finalize_mesh(mesh="m")
    devsim.create_device(mesh="m", device="d")
    where = {"device": "d", "region": "r"}
    devsim.node_solution(**where, name="V")
    devsim.edge_from_node_model(**where, node_model="V")
    for name, equation in (
        ("E", "(V@n0 - V@n1)*EdgeInverseLength"),
        ("E:V@n0", "EdgeInverseLength"),
        ("E:V@n1", "-EdgeInverseLength"),
    ):
        devsim.edge_model(**where, name=name, equation=equation)
    devsim.equation(**where, name="Poisson", variable_name="V", edge_model="E")
    for tag, bias in (("left", 0.0), ("right", 1.0)):
        contact = {"device": "d", "contact": tag}
        devsim.contact_node_model(**contact, name=f"{tag}_v", equation=f"V - {bias}")
        devsim.contact_node_model(**contact, name=f"{tag}_v:V", equation="1")
        devsim.contact_equation(**contact, name="Poisson", node_model=f"{tag}_v")
    devsim.solve(
        type="dc", absolute_error=1e-9, relative_error=1e-9, maximum_iterations=5
    )
    return list(devsim.get_node_model_values(**where, name="V"))


@pytest.mark.devsim
def test_an_invalid_flag_after_a_right_factorization_does_not_fail_the_solve(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _flag_every_factorization(monkeypatch, field.FE_INVALID)
    assert _solve_between_two_contacts() == pytest.approx([0.0, 0.5, 1.0])


@pytest.mark.devsim
@pytest.mark.parametrize("value", [float("nan"), float("inf")])
def test_a_solution_that_is_not_finite_fails_the_solve(
    value: float, monkeypatch: pytest.MonkeyPatch
) -> None:
    solve = umfshim.dsobject.solve

    def spoiled(self, **asked) -> None:
        solve(self, **asked)
        self.x[0] = value

    monkeypatch.setattr(umfshim.dsobject, "solve", spoiled)
    with pytest.raises(devsim.error, match="while solving matrix"):
        _solve_between_two_contacts()


def _loaded_for_iv(
    monkeypatch: pytest.MonkeyPatch,
    *,
    umf: bool = False,
    step: dict[str, Any] | None = None,
    own: str = "mkl_pardiso",
    solved: bool = False,
) -> list[str]:
    """What `raser field -iv` does with the linear solver, `own` being that of devsim."""
    calls: list[str] = []
    devsim.set_parameter(name="direct_solver", value=own)
    monkeypatch.setattr(field, "_load_umfpack", lambda: calls.append("umfpack"))
    monkeypatch.setattr(
        field, "_ramp_or_weighting", lambda *_, **__: calls.append("solve")
    )
    monkeypatch.setattr(field, "_solved", lambda *_: solved)
    device = {
        **device_json("HPK-Si-PiN"),
        "field": {"solver": {"voltage_step": step or {}}},
    }

    field._parts(
        {
            "input": None,
            "umf": umf,
            "iv": True,
            "cv": None,
            "wf": False,
            "bias": None,
            "det_name": "HPK-Si-PiN",
            "_files": {"device": device},
            "_run_path": "node",
        }
    )

    return calls


def test_umfpack_is_loaded_when_asked_for_and_where_devsim_has_no_mkl(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _loaded_for_iv(monkeypatch) == ["solve"]
    assert _loaded_for_iv(monkeypatch, umf=True) == ["umfpack", "solve"]
    assert _loaded_for_iv(monkeypatch, own="custom") == ["umfpack", "solve"]


def test_a_field_that_is_solved_leaves_the_linear_solver_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _loaded_for_iv(monkeypatch, umf=True, solved=True) == []


def test_a_ramp_in_time_is_solved_with_umfpack(monkeypatch: pytest.MonkeyPatch) -> None:
    step = {"ramp_time": 1.0, "hold_time": 1e5}
    assert _loaded_for_iv(monkeypatch, step=step) == ["umfpack", "solve"]


@pytest.mark.devsim
@pytest.mark.skipif(
    platform.machine() not in ("x86_64", "AMD64"),
    reason="devsim reads the flags of the processor on x86 alone",
)
def test_a_division_by_zero_in_a_factorization_still_fails_the_solve(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _flag_every_factorization(monkeypatch, FE_DIVBYZERO)
    with pytest.raises(devsim.error, match="Convergence failure"):
        _solve_between_two_contacts()

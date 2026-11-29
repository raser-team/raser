from __future__ import annotations

import devsim
import pytest

from raser.core.field import solver_section

pytestmark = pytest.mark.devsim

FAILURE = "Electrons Solution Variable has negative or zero value before update"


def _failing_at(monkeypatch, number: int) -> None:
    """devsim.solve, failing on its `number`-th call as DEVSIM does."""
    solve = devsim.solve
    calls = []

    def counted(**arguments):
        calls.append(arguments)
        if len(calls) == number:
            raise devsim.error(FAILURE)
        return solve(**arguments)

    monkeypatch.setattr(devsim, "solve", counted)


def _solve(folder) -> None:
    solver_section.main(
        {
            "target": "HPK-Si-PiN",
            "cv": None,
            "wf": False,
            "noise": False,
            "irradiation_flux": None,
            "bias": 10.0,
            "_field_directory": str(folder),
        }
    )


def test_an_initial_solve_that_fails_is_an_error_that_names_the_device_and_the_solve(
    tmp_path, monkeypatch
) -> None:
    # the first solve of a device without irradiation is of the Poisson equation alone
    _failing_at(monkeypatch, 1)

    with pytest.raises(
        RuntimeError, match=rf"HPK-Si-PiN: the initial solve of the Poisson equation alone failed and is not retried: .*{FAILURE}.*doping"
    ):
        _solve(tmp_path / "field")
    solver_section._forget_devices()


def test_the_solve_at_0_v_that_fails_writes_the_state_and_is_an_error_that_names_it(
    tmp_path, monkeypatch
) -> None:
    # the third is at 0 V, after the Poisson equation and the drift-diffusion equations
    _failing_at(monkeypatch, 3)

    with pytest.raises(RuntimeError, match=rf"HPK-Si-PiN: the solve at 0 V failed and is not retried: .*{FAILURE}"):
        _solve(tmp_path / "field")
    assert (tmp_path / "field" / "last_solvable.dd").is_file()
    solver_section._forget_devices()

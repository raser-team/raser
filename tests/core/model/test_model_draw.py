from __future__ import annotations

import numpy as np
import pytest

from raser.core.model.draw import draw
from raser.core.model.draw import drift_velocity
from raser.core.model.draw import ionization_coefficients
from raser.core.model.material import AVALANCHE_MODELS


def test_the_drift_velocity_is_linear_at_low_field_and_saturates() -> None:
    field = np.array([100.0, 200.0, 1e5, 1e6])

    velocity = drift_velocity("Si", 300, 1e12, field)["electron"]

    assert velocity[1] / velocity[0] == pytest.approx(2.0, abs=0.05)
    assert velocity[3] / velocity[2] < 1.3


def test_the_command_draws_what_each_material_has(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("RASER_WORK_PATH", str(tmp_path))
    monkeypatch.setenv("MPLBACKEND", "Agg")

    paths = draw("Diamond")

    folder = tmp_path / "model" / "Diamond" / "plots"
    assert {path.name for path in paths} == {"drift_velocity.png"}
    assert (folder / "drift_velocity.png").is_file()
    assert not (folder / "ionization_coefficient.png").is_file()

    field = np.logspace(np.log10(3e5), np.log10(1e6), 60)
    for material, models in AVALANCHE_MODELS.items():
        if not models:
            continue
        coefficients = ionization_coefficients(material, 300, field)
        assert set(coefficients) == set(models)
        for model in coefficients.values():
            for carrier in ("electron", "hole"):
                values = model[carrier]
                assert np.all(values > 0)
                assert np.all(np.diff(values) > 0)


def test_scalar_electric_field_matches_single_element_array() -> None:
    scalar_v = drift_velocity("Si", 300, 1e12, 1e4)
    array_v = drift_velocity("Si", 300, 1e12, np.array([1e4]))
    for carrier in ("electron", "hole"):
        assert scalar_v[carrier].shape == ()
        assert float(scalar_v[carrier]) == pytest.approx(float(array_v[carrier][0]), rel=1e-12)

    scalar_i = ionization_coefficients("Si", 300, 5e5)
    array_i = ionization_coefficients("Si", 300, np.array([5e5]))
    for name in AVALANCHE_MODELS["Si"]:
        for carrier in ("electron", "hole"):
            assert scalar_i[name][carrier].shape == ()
            assert float(scalar_i[name][carrier]) == pytest.approx(
                float(array_i[name][carrier][0]), rel=1e-12
            )

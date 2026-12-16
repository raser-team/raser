from __future__ import annotations

import json

import numpy as np
import pytest

from raser.cli.raser import main
from raser.core.model import draw as core_model_draw
from raser.core.model.draw import drift_velocity
from raser.core.model.draw import ionization_coefficients
from raser.core.model.material import AVALANCHE_MODELS
from raser.stages.model import draw


def test_the_drift_velocity_is_linear_at_low_field_and_saturates() -> None:
    field = np.array([100.0, 200.0, 1e5, 1e6])

    velocity = drift_velocity("Si", 300, 1e12, field)["electron"]

    assert velocity[1] / velocity[0] == pytest.approx(2.0, abs=0.05)
    assert velocity[3] / velocity[2] < 1.3


def test_the_command_draws_what_each_material_has(
    tmp_path, monkeypatch, capsys
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MPLBACKEND", "Agg")

    paths = draw("Diamond")

    (node_json,) = (tmp_path / "model" / "Diamond").glob("*/node.json")
    record = json.loads(node_json.read_text(encoding="utf-8"))
    assert record["stage"] == "model_draw"
    assert record["state"] == "done"
    assert node_json.parent.name == record["fingerprint"][:12]
    folder = node_json.parent / "plots"
    assert {path.name for path in paths} == {"drift_velocity.png"}
    assert (folder / "drift_velocity.png").is_file()
    assert not (folder / "ionization_coefficient.png").is_file()
    assert (tmp_path / "model" / "Diamond" / "plots").resolve(strict=True) == folder

    assert main(["model", "--draw", "Si"]) == 0
    (si_json,) = (tmp_path / "model" / "Si").glob("*/node.json")
    si_plots = si_json.parent / "plots"
    assert (si_plots / "drift_velocity.png").is_file()
    assert (si_plots / "ionization_coefficient.png").is_file()
    view = tmp_path / "model" / "Si" / "plots"
    assert view.is_symlink() and view.resolve(strict=True) == si_plots
    out = capsys.readouterr().out
    assert str(view / "drift_velocity.png") in out and si_json.parent.name not in out
    original = core_model_draw.DOPING["Si"]

    # Changing model drawing inputs creates a new node without overwriting the previous one.
    monkeypatch.setitem(core_model_draw.DOPING, "Si", 5e12)
    assert main(["model", "--draw", "Si"]) == 0
    si_nodes = sorted(p.parent for p in (tmp_path / "model" / "Si").glob("*/node.json"))
    assert len(si_nodes) == 2
    assert si_json.parent in si_nodes
    assert view.resolve(strict=True) != si_plots
    monkeypatch.setitem(core_model_draw.DOPING, "Si", original)
    assert main(["model", "--draw", "Si"]) == 0
    assert view.resolve(strict=True) == si_plots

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

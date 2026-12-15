"""`raser hemt` solves the field of its device once for a sweep, and a
sweep of other voltages is another field."""

import csv
import json
from pathlib import Path

import pytest

from raser.cli.raser import main

pytestmark = [pytest.mark.devsim, pytest.mark.slow]

DEVICE = "AlGaN_GaN_HEMT_TRANSPORT_V1"
EXAMPLE = Path(__file__).resolve().parents[3] / "src" / "raser" / "templates" / "hemt" / "config.json"


def _nodes(work: Path) -> set[str]:
    return {
        path.name
        for path in (work / DEVICE / "field" / "nodes").iterdir()
        if path.is_dir()
    }


@pytest.fixture(scope="module")
def example_location(tmp_path_factory) -> Path:
    """One project folder shared by the tests, so the example sweep is solved
    once and its field node is reused by the sweep-cache test."""
    return tmp_path_factory.mktemp("hemt")


def test_example_sweep_crosses_the_constant_current_threshold(example_location, monkeypatch):
    location = example_location
    monkeypatch.chdir(location)
    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)
    monkeypatch.delenv("RASER_CALL_PATH", raising=False)
    (location / "config.json").write_text(EXAMPLE.read_text())
    assert main(["hemt"]) == 0

    field = location / "points" / "latest" / "default" / "field"
    with (field / "HEMT_TRANSPORT_IdVg.csv").open() as table:
        rows = list(csv.DictReader(table))
    currents = {float(row["Vg_V"]): float(row["Id_mA_per_mm"]) for row in rows}
    assert 0 < currents[-7.0] < 1 < currents[-3.0] < currents[0.0]
    summary = json.loads((field / "HEMT_TRANSPORT_summary.json").read_text())
    assert -7.0 < summary["threshold_constant_current_1mA_per_mm_V"] < -3.0
    for row in rows:
        assert float(row["Id_signed_A_per_cm"]) == pytest.approx(
            -float(row["Is_signed_A_per_cm"]), abs=0, rel=1e-3
        )


def test_a_sweep_solved_is_done_and_another_sweep_is_another_field(
    example_location, monkeypatch, capsys
):
    location = example_location
    example_solved = (location / "points" / "latest" / "default" / "field").exists()
    config = json.loads(EXAMPLE.read_text())
    config["field"].update(gate_start=-0.5, gate_stop=0.5, gate_step=0.25)
    monkeypatch.chdir(location)
    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)
    monkeypatch.delenv("RASER_CALL_PATH", raising=False)

    def run(settings):
        (location / "config.json").write_text(json.dumps(settings))
        assert main(["hemt"]) == 0
        return (location / "points" / "latest" / "default" / "field").resolve().name

    first = run(config)
    capsys.readouterr()
    assert main(["status"]) == 0
    status = capsys.readouterr().out
    assert "1/1 done" in status and "not started" not in status
    if example_solved:
        with_more = run(json.loads(EXAMPLE.read_text()))
    else:
        config["field"]["gate_start"] = -0.75
        with_more = run(config)
    assert with_more != first
    assert _nodes(location) == {first, with_more}
    # The two sweeps have point views of their own in the device's field.
    views = json.loads((location / DEVICE / "field" / "points.json").read_text())
    assert {row["node"] for row in views.values()} >= {first, with_more}
    # The first sweep again takes its field as it is.
    config["field"]["gate_start"] = -0.5
    assert run(config) == first
    assert _nodes(location) == {first, with_more}

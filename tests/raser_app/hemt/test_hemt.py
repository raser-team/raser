"""`raser hemt` solves the field of its device once for a sweep, and a
sweep of other voltages is another field."""

import csv
import json
from pathlib import Path

import pytest

from raser.cli.raser import main

pytestmark = [pytest.mark.devsim, pytest.mark.slow]

DEVICE = "AlGaN_GaN_HEMT_TRANSPORT_V1"
EXAMPLE = Path(__file__).resolve().parents[3] / "examples" / "hemt" / "config.json"


def _nodes(work: Path) -> set[str]:
    return {
        path.name
        for path in (work / DEVICE / "field" / "nodes").iterdir()
        if path.is_dir()
    }


def test_example_sweep_crosses_the_constant_current_threshold(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RASER_WORK_PATH", str(tmp_path / "work"))
    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)
    (tmp_path / "config.json").write_text(EXAMPLE.read_text())
    assert main(["hemt"]) == 0

    field = tmp_path / "points" / "latest" / "default" / "field"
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
    tmp_path, monkeypatch, capsys
):
    work = tmp_path / "work"
    config = json.loads(EXAMPLE.read_text())
    config["field"].update(gate_start=-0.5, gate_stop=0.5, gate_step=0.25)
    location = tmp_path / "app"
    location.mkdir()
    monkeypatch.chdir(location)
    monkeypatch.setenv("RASER_WORK_PATH", str(work))
    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)

    def run(gate_start):
        config["field"]["gate_start"] = gate_start
        (location / "config.json").write_text(json.dumps(config))
        assert main(["hemt"]) == 0
        return (location / "points" / "latest" / "default" / "field").resolve().name

    first = run(-0.5)
    capsys.readouterr()
    assert main(["status"]) == 0
    status = capsys.readouterr().out
    assert "1/1 done" in status and "not started" not in status
    with_more = run(-0.75)
    assert with_more != first
    assert _nodes(work) == {first, with_more}
    # The two sweeps have point views of their own in the device's field.
    views = json.loads((work / DEVICE / "field" / "points.json").read_text())
    assert {row["node"] for row in views.values()} >= {first, with_more}
    # The first sweep again takes its field as it is.
    assert run(-0.5) == first
    assert _nodes(work) == {first, with_more}

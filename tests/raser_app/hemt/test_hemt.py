"""`raser hemt` solves the field of its device once for a sweep, and a
sweep of other voltages is another field."""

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

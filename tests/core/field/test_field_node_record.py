from __future__ import annotations

import json

import pytest

from raser.core.field.solved import record_of

pytestmark = pytest.mark.devsim


def test_a_solve_merges_its_record_into_node_json_beside_what_the_lifecycle_wrote(tmp_path) -> None:
    from raser.core.field.save_milestone import save_record, save_solved

    (tmp_path / "node.json").write_text(json.dumps({"state": "running", "fingerprint": "abc"}))
    (tmp_path / "run.json").write_text(json.dumps({"options": {"mode": "full"}}))

    save_record(str(tmp_path), axes=["z"])
    save_solved(str(tmp_path), "potential", 0.0)
    save_solved(str(tmp_path), "potential", 100.0)
    save_solved(str(tmp_path), "potential", 100.0)

    assert record_of(tmp_path) == {
        "state": "running",
        "fingerprint": "abc",
        "axes": ["z"],
        "solved": {"potential": [0.0, 100.0]},
    }
    assert json.loads((tmp_path / "run.json").read_text()) == {"options": {"mode": "full"}}


def test_a_node_without_node_json_has_nothing_recorded(tmp_path) -> None:
    assert record_of(tmp_path) == {}


def test_a_record_that_fails_to_be_written_leaves_the_one_there_is(tmp_path) -> None:
    from raser.core.field.save_milestone import save_record

    (tmp_path / "node.json").write_text(json.dumps({"state": "done", "solved": {"potential": [200.0]}}))

    with pytest.raises(TypeError):
        save_record(str(tmp_path), axes=object())  # not json: the writing stops halfway

    assert record_of(tmp_path) == {"state": "done", "solved": {"potential": [200.0]}}


# Deliberate change: solver_section.main listing the weighting field inside
# the loop over the electrodes; create_mesh writing the mesh of a weighting
# field beside the mesh of the field.
def test_the_weighting_field_is_listed_when_every_electrode_is_written_and_leaves_the_mesh_of_the_field(
    tmp_path, monkeypatch
) -> None:
    from raser.core.device.build_device import device_json
    from raser.core.field import save_milestone, solver_section

    device = device_json("HPK-Si-PiN")
    device["electrodes"] = "strip"
    device["read_ele_num"] = 2
    device["p_x"] = 650
    device["read_out_contact"] = [{**device["read_out_contact"][0], "name": name} for name in ("top", "bot")]
    kwargs = {
        "target": "HPK-Si-PiN", "cv": False, "wf": False, "irradiation_flux": None,
        "bias": 200.0, "_files": {"device": device}, "_field_directory": tmp_path,
    }  # fmt: skip
    write = save_milestone.save_milestone

    def fails_at_bot(**given) -> None:
        if given["is_wf"] and given["contact_name"] == "bot":
            raise OSError("the disk is full")
        write(**given)

    try:
        solver_section.main(kwargs)
        mesh = (tmp_path / "HPK-Si-PiN.dat").stat().st_mtime_ns
        solver_section._empty_devsim()
        monkeypatch.setattr(save_milestone, "save_milestone", fails_at_bot)
        with pytest.raises(OSError):
            solver_section.main({**kwargs, "wf": True})
        assert "weighting" not in record_of(tmp_path)["solved"]  # top is written, bot is not
        solver_section._empty_devsim()
        monkeypatch.setattr(save_milestone, "save_milestone", write)
        solver_section.main({**kwargs, "wf": True})
    finally:
        solver_section._empty_devsim()

    assert record_of(tmp_path)["solved"]["weighting"] == [200.0]
    assert all((tmp_path / "weightingfield" / name / "Potential_200V.pkl").is_file() for name in ("top", "bot"))
    assert (tmp_path / "HPK-Si-PiN.dat").stat().st_mtime_ns == mesh

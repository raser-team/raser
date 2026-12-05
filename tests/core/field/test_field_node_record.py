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

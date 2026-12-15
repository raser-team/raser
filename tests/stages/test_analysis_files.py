import pytest

from raser.stages.analysis import job_file
from raser.stages.analysis import slice_file
from raser.core.deposit.deposits import Deposits
from raser.core.deposit.deposits import EventDeposits
from raser.core.deposit.deposits import write_deposits

NODES = {
    "deposit": "0123456789ab",
    "current": "ba9876543210",
    "readout": "a1b2c3d4e5f6",
    "reconstruction": "f6e5d4c3b2a1",
}


def test_slice_file_is_in_the_node_of_its_slice_in_the_experiment_folder(tmp_path) -> None:
    for name, node in NODES.items():
        assert slice_file(tmp_path, NODES, name) == tmp_path / "nodes" / name / node / f"{name}.h5"


def test_job_without_events_is_known_from_its_deposits(tmp_path) -> None:
    deposits = slice_file(tmp_path, NODES, "deposit")
    deposits.parent.mkdir(parents=True)
    write_deposits(str(deposits), Deposits(50, {}, "any", None, []))

    assert job_file(tmp_path, NODES, "readout") is None


def test_job_with_events_but_without_a_file_is_an_error(tmp_path) -> None:
    deposits = slice_file(tmp_path, NODES, "deposit")
    deposits.parent.mkdir(parents=True)
    event = EventDeposits(4, ["Device"], [0.0], [0.0], [1.0], [0.0], [0.1], [1000.0])
    write_deposits(str(deposits), Deposits(50, {}, "any", None, [event]))

    with pytest.raises(FileNotFoundError, match="the job recorded 1 events but left no readout file"):
        job_file(tmp_path, NODES, "readout")


def test_job_file_is_the_file_of_the_slice_when_it_exists(tmp_path) -> None:
    path = slice_file(tmp_path, NODES, "readout")
    path.parent.mkdir(parents=True)
    path.touch()

    assert job_file(tmp_path, NODES, "readout") == path


def test_positioned_slice_without_deposits_at_that_position_returns_none(tmp_path) -> None:
    nodes = {
        "deposit": "0123456789ab",
        "current.I_0_0": "ba9876543210",
        "current.I_-3_0": "a1b2c3d4e5f6",
    }
    deposits = slice_file(tmp_path, nodes, "deposit")
    deposits.parent.mkdir(parents=True)
    event = EventDeposits(0, ["I_0_0"], [0.0], [0.0], [1.0], [0.0], [0.2], [1000.0])
    write_deposits(str(deposits), Deposits(10, {}, "any", None, [event]))

    assert job_file(tmp_path, nodes, "current.I_-3_0") is None
    with pytest.raises(
        FileNotFoundError,
        match=r"the job recorded 1 events for I_0_0 but left no current\.I_0_0 file",
    ):
        job_file(tmp_path, nodes, "current.I_0_0")


@pytest.mark.parametrize(
    ("energy", "windows", "zero_note", "required"),
    [
        (0.2, {}, True, True),
        (0.0, {}, False, True),
        (0.2, {"I_0_0": (0.2, 0.4)}, True, True),
        (0.1, {"I_0_0": (0.2, 0.4)}, True, False),
        (0.0, {"I_0_0": (0.0, None)}, False, False),
    ],
)
def test_missing_current_uses_the_drift_window(tmp_path, energy, windows, zero_note, required):
    nodes = {"deposit": NODES["deposit"], "current.I_0_0": NODES["current"]}
    path = slice_file(tmp_path, nodes, "deposit")
    path.parent.mkdir(parents=True)
    event = EventDeposits(0, ["I_0_0"], [0.0], [0.0], [1.0], [0.0], [energy], [1000.0])
    write_deposits(str(path), Deposits(1, windows, "any", None, [event]))
    if zero_note:
        folder = slice_file(tmp_path, nodes, "current.I_0_0").parent
        folder.mkdir(parents=True)
        (folder / "node.json").write_text('{"notes": {"events": 0}}')
    if required:
        with pytest.raises(FileNotFoundError, match=r"current\.I_0_0"):
            job_file(tmp_path, nodes, "current.I_0_0")
    else:
        assert job_file(tmp_path, nodes, "current.I_0_0") is None

import h5py
import pytest

from raser.core.deposit.deposits import Deposits
from raser.core.deposit.deposits import EventDeposits
from raser.core.deposit.deposits import read_deposits
from raser.core.deposit.deposits import write_deposits
from raser.core.device.build_device import device_json
from raser.stages import current


@pytest.mark.parametrize("nan_energy", [False, True])
@pytest.mark.parametrize(
    ("device", "position", "slot", "other"),
    [
        ("HPK-Si-PiN", None, "Device", []),
        ("pCT_tracker", "front1", "front1", ["front2"]),
    ],
)
def test_current_uses_the_inclusive_energy_window_of_its_slot(
    tmp_path,
    monkeypatch,
    device,
    position,
    slot,
    other,
    nan_energy,
):
    """A NaN energy in a deposits file is refused on reading: it is not
    passed to the drift as if it were inside the window."""
    output = "current" if position is None else f"current.{position}"
    kwargs = {
        "_files": {"device": device_json(device)},
        "det_name": device,
        "_node_paths": {"deposit": str(tmp_path), output: str(tmp_path)},
        "plots": 0,
    }
    records = []
    for number, energy in enumerate((0.125, 0.25, 0.5, 0.75)):
        energies = [energy / 2, energy / 2] + [0.625] * len(other)
        count = len(energies)
        records.append(
            EventDeposits(
                number,
                [slot, slot, *other],
                [1.0] * count,
                [1.0] * count,
                [25.0] * count,
                [0.0] * count,
                energies,
                pairs=[energy / 3.6e-6 for energy in energies],
            )
        )
    write_deposits(
        tmp_path / "deposit.h5",
        Deposits(len(records), {slot: (0.25, 0.5)}, "any", None, records),
    )
    if nan_energy:
        with h5py.File(tmp_path / "deposit.h5", "r+") as file:
            file["e"][0] = float("nan")
    selected: list[int] = []

    def write(path, *args, events=None, **options):
        selected.extend(
            record.event
            for record in (read_deposits(path).events if events is None else events)
        )

    monkeypatch.setattr(current, "solved", lambda *args: None)
    monkeypatch.setattr(current, "write_induced_currents", write)

    if nan_energy:
        with pytest.raises(ValueError, match=r"^e holds non-finite values$"):
            current.currents(kwargs, position)
        assert selected == []
        assert not (tmp_path / f"{output}.h5").exists()
        assert [p.name for p in tmp_path.iterdir()] == ["deposit.h5"]
        return
    current.currents(kwargs, position)

    assert selected == [1, 2]


def test_current_energy_window_skips_zero_energy_and_ends_empty_single_device(
    tmp_path,
    monkeypatch,
):
    device = "HPK-Si-PiN"
    kwargs = {
        "_files": {"device": device_json(device)},
        "det_name": device,
        "_node_paths": {"deposit": str(tmp_path), "current": str(tmp_path)},
        "plots": 0,
    }
    records = [
        EventDeposits(0, ["Device"], [1.0], [1.0], [25.0], [0.0], [0.0], pairs=[0.0]),
        EventDeposits(1, ["Device"], [1.0], [1.0], [25.0], [0.0], [0.1], pairs=[10.0]),
    ]
    write_deposits(
        tmp_path / "deposit.h5",
        Deposits(len(records), {"Device": (0.25, None)}, "any", None, records),
    )

    def fail_if_called(*args, **kwargs):
        raise AssertionError("field or current writer must not run when no event passes the window")

    monkeypatch.setattr(current, "solved", fail_if_called)
    monkeypatch.setattr(current, "write_induced_currents", fail_if_called)

    assert current.currents(kwargs) == {"events": 0, "ended": True}

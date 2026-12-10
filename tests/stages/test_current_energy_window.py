import pytest

from raser.core.deposit.deposits import Deposits
from raser.core.deposit.deposits import EventDeposits
from raser.core.deposit.deposits import read_deposits
from raser.core.deposit.deposits import write_deposits
from raser.core.device.build_device import device_json
from raser.stages import current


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
):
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
    selected: list[int] = []

    def write(path, *args, events=None, **options):
        selected.extend(
            record.event
            for record in (read_deposits(path).events if events is None else events)
        )

    monkeypatch.setattr(current, "solved", lambda *args: None)
    monkeypatch.setattr(current, "write_induced_currents", write)

    current.currents(kwargs, position)

    assert selected == [1, 2]

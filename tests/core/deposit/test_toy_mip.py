from types import SimpleNamespace

import pytest

from raser.core.deposit.ionization import pair_energy_ev
from raser.core.deposit.toy_mip import ToyMIPLineSource


def _sensor(material: str) -> SimpleNamespace:
    return SimpleNamespace(l_x=100.0, l_y=100.0, l_z=50.0, material=material)


@pytest.mark.parametrize(
    ("material", "pairs_per_um"),
    [("Si", 80.0), ("SiC", 55.0)],
)
def test_a_toy_mip_takes_the_pair_energy_of_ionization(
    material: str, pairs_per_um: float
) -> None:
    source = ToyMIPLineSource.through_sensor(_sensor(material), packets=1)

    # the toy MIP of 50 um loses pairs_per_um * 50 um at the pair energy
    assert source.energy_loss_ev == pytest.approx(pair_energy_ev(material))
    assert source.energy_deposition_mev == pytest.approx(
        [pairs_per_um * 50.0 * pair_energy_ev(material) * 1e-6]
    )
    assert source.ionized_pairs == pytest.approx([pairs_per_um * 50.0])


def test_a_toy_mip_refuses_a_material_it_has_no_pairs_per_um_for() -> None:
    with pytest.raises(ValueError, match="unsupported toyMIP material"):
        ToyMIPLineSource.through_sensor(_sensor("Diamond"))

from types import SimpleNamespace

import pytest

from raser.core.deposit.carrier_list import PixelCarrierListFromG4P
from raser.core.deposit.ionization import pair_energy_ev

pytestmark = pytest.mark.root


def _device(material: str) -> SimpleNamespace:
    return SimpleNamespace(material=material, p_x=10.0, p_y=10.0, l_z=10.0)


def _interaction(energy_mev: float) -> SimpleNamespace:
    return SimpleNamespace(
        localpositions=[[[0.0, 0.0, 0.0]]],
        ltz=[0.0],
        energy_steps=[[energy_mev]],
        devicenames=[["Layer_0_3_0_4"]],
    )


@pytest.mark.parametrize("material", ["Si", "SiC", "Diamond"])
def test_the_carrier_list_takes_the_pair_energy_of_ionization(material: str) -> None:
    carriers = PixelCarrierListFromG4P(
        _device(material), _interaction(pair_energy_ev(material) * 1e-3)
    )

    assert carriers.energy_loss == pytest.approx(pair_energy_ev(material))
    # 1000 pair energies deposited makes 1000 pairs in every material
    assert carriers.ionized_pairs[0][0] == pytest.approx([1000.0])


def test_an_unknown_material_is_refused() -> None:
    with pytest.raises(
        ValueError, match="no pair energy for the material 'Unmeasured'"
    ):
        PixelCarrierListFromG4P(_device("Unmeasured"), _interaction(0.01))

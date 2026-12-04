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
        devicenames=[["Layer_0_3_0_0"]],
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


def _layered_interaction(names, energies):
    return SimpleNamespace(
        ltz=[0.0] * 11,
        localpositions=[[[0.0, 0.0, 0.0] for _ in names]],
        devicenames=[names],
        energy_steps=[energies],
    )


def test_a_volume_is_counted_in_the_layer_its_number_names() -> None:
    device = SimpleNamespace(p_x=10.0, p_y=10.0, l_z=100.0, material="Si")
    # "Layer_10" also contains the string "Layer_1"
    interaction = _layered_interaction(
        ["Pixel_1_1_Layer_1", "Pixel_1_1_Layer_10"], [1.0, 2.0]
    )

    carrier = PixelCarrierListFromG4P(device, interaction)

    rows = carrier.ionized_pairs[0]
    assert [len(row) for row in rows] == [0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 1]
    # 1 MeV and 2 MeV at 3.6 eV: no deposition is counted twice
    assert rows[1][0] == pytest.approx(1.0e6 / 3.6)
    assert rows[10][0] == pytest.approx(2.0e6 / 3.6)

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
        devicenames=[["Taichu_3_0_Layer_0"]],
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


def test_a_step_counts_in_its_own_layer_only() -> None:
    # 11 layers: "Layer_1" is a part of the name "Layer_10" but not its layer
    interaction = SimpleNamespace(
        localpositions=[[[0.0, 0.0, 0.0], [0.0, 0.0, 0.0]]],
        ltz=[0.0] * 11,
        energy_steps=[[3.6e-3, 7.2e-3]],
        devicenames=[["Taichu_0_0_Layer_1", "Taichu_0_0_Layer_10"]],
    )

    pairs = PixelCarrierListFromG4P(_device("Si"), interaction).ionized_pairs[0]

    assert [len(layer) for layer in pairs] == [0, 1] + [0] * 8 + [1]
    assert pairs[1] == pytest.approx([1000.0])
    assert pairs[10] == pytest.approx([2000.0])

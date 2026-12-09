import numpy as np
import pytest

from raser.core.analysis.collection import collection_efficiency

E = 1.602176634e-19


def test_efficiency_is_the_charge_of_all_electrodes_per_pair_without_sign() -> None:
    # event 0: 1000 pairs, the electrons shared by two strips, a tenth lost;
    # event 1: 4000 pairs, holes with gain 10 on the first strip
    charge = np.array([[-600 * E, -300 * E], [40000 * E, 0.0]])
    pairs = np.array([1000.0, 4000.0])

    efficiency = collection_efficiency(charge, pairs)

    assert efficiency == pytest.approx(np.array([0.9, 10.0]))


def test_net_charge_matches_electrode_matrix_including_opposite_signs() -> None:
    charge = np.array([[-3, 2], [0, 16], [-4, 4]]) * E
    pairs = np.array([2.0, 8.0, 4.0])

    dense = collection_efficiency(charge, pairs)
    net = collection_efficiency(charge.sum(axis=1), pairs)

    assert dense == pytest.approx([0.5, 2.0, 0.0])
    np.testing.assert_array_equal(net, dense)


@pytest.mark.parametrize("bad_count", [0.0, -1.0])
def test_event_without_positive_pairs_is_an_error(bad_count: float) -> None:
    with pytest.raises(ValueError, match=r"events \[1\] have no pairs"):
        collection_efficiency(np.zeros((2, 1)), np.array([5.0, bad_count]))


@pytest.mark.parametrize(
    "charge_shape,pairs_shape",
    [((), (1,)), ((2, 1, 1), (2,)), ((2,), (3,)), ((2, 1), (2, 1))],
)
def test_incompatible_charge_and_pair_shapes_raise_value_error(
    charge_shape, pairs_shape
) -> None:
    with pytest.raises(ValueError, match="charge has shape"):
        collection_efficiency(np.zeros(charge_shape), np.ones(pairs_shape))


@pytest.mark.parametrize("bad_value", [np.nan, np.inf])
def test_nonfinite_charge_or_pair_count_raises_value_error(bad_value: float) -> None:
    with pytest.raises(ValueError, match="must be finite"):
        collection_efficiency([bad_value, 0.0], [5.0, 5.0])
    with pytest.raises(ValueError, match="must be finite"):
        collection_efficiency([[0.0], [0.0]], [bad_value, 5.0])

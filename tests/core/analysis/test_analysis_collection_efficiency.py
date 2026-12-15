import h5py
import numpy as np
import pytest

from raser.core.analysis import collection
from raser.core.analysis.collection import collection_efficiency
from raser.core.analysis.collection import event_collection
from raser.core.current import currents
from raser.core.current.currents import SparseEventCurrents
from raser.core.current.currents import append_sparse_currents
from raser.core.current.currents import read_currents
from raser.core.reconstruction.event_table import EventTable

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


# Deliberate changes, each red: the charges of an event summed without their
# sign; the waveforms of the currents decoded to sum the charges; the charges
# summed in another order than over the vector of all electrodes.
def test_collection_sums_the_signed_charges_without_decoding_the_waveforms(tmp_path, monkeypatch) -> None:
    path = tmp_path / "current.h5"
    electrodes = [f"strip{k}" for k in range(1282)]
    femto = 1.0e-15
    rng = np.random.default_rng(3)
    # event 0: +3 fC and -2 fC on two of 1282 strips; event 1: 20 strips of
    # charges of both signs; each 4000 bins wide
    records = [
        (np.array([10, 700]), np.array([3.0, -2.0]) * femto),
        (np.sort(rng.choice(len(electrodes), 20, replace=False)), rng.normal(0.0, 1.0, 20) * femto),
    ]
    for number, (index, charge) in enumerate(records):
        append_sparse_currents(
            path,
            electrodes,
            1.0e-12,
            SparseEventCurrents(number, 0.0, 4000, index, np.ones((len(index), 4000)), charge, 1.0e4, sensitive_pairs=1.0e4),
        )
    table = EventTable(["top"], 3.0e-3, 5.0e-3, (0.5,), ["falling"], {"event": np.arange(2)})
    dense = read_currents(path).events
    expected_charges = np.abs([np.sum(event.charge) for event in dense])
    expected_efficiencies = collection_efficiency([event.charge for event in dense], [1.0e4, 1.0e4])

    def decoded(*_):
        raise AssertionError("the waveforms were decoded")

    for module in (currents, collection):
        for reader in ("read_currents", "read_sparse_currents"):
            monkeypatch.setattr(module, reader, decoded, raising=False)
    efficiencies, charges = event_collection([(path, table)])

    assert charges[0] == pytest.approx(1.0 * femto, rel=1e-12)
    np.testing.assert_array_equal(charges, expected_charges)
    np.testing.assert_array_equal(efficiencies, expected_efficiencies)


@pytest.mark.parametrize(("seed", "event_seed"), [(123, None), (None, [5, 6])])
def test_collection_rejects_currents_with_only_half_of_the_seeds(tmp_path, seed, event_seed) -> None:
    path = tmp_path / "current.h5"
    for number in range(2):
        append_sparse_currents(
            path,
            ["top"],
            1.0e-12,
            SparseEventCurrents(number, 0.0, 2, np.array([0]), np.zeros((1, 2)), np.array([-1.0e-15]), 1.0e4, sensitive_pairs=1.0e4),
        )
    with h5py.File(path, "r+") as file:
        if seed is not None:
            file.attrs["seed"] = seed
        if event_seed is not None:
            file["event_seed"] = np.array(event_seed, dtype="int64")
    table = EventTable(["top"], 3.0e-3, 5.0e-3, (0.5,), ["falling"], {"event": np.arange(2)})

    with pytest.raises(ValueError, match="'seed' attribute and the 'event_seed' dataset must be present together"):
        event_collection([(path, table)])

from types import SimpleNamespace

import h5py
import matplotlib.colors
import numpy as np
import pytest

from raser.core.current.currents import Currents, EventCurrents
from raser.core.deposit.deposits import Deposits, EventDeposits, read_deposits, write_deposits
from raser.supports import figures
from raser.core.reconstruction.event_table import (
    EventTable,
    read_event_table,
    write_event_table,
)
from raser.core.reconstruction.pixel_clusters import (
    CLUSTER_COLUMNS,
    draw_hitmap,
    fired_from_table,
    pixel_cluster_columns,
    pixel_clusters,
    pixel_origin,
    table_from_charges,
    table_from_deposits,
)

DEVICE = SimpleNamespace(
    p_x=25.0,
    p_y=50.0,
    l_x=100.0,
    l_y=200.0,
    l_z=50.0,
    x_ele_num=4,
    y_ele_num=4,
    is_pixel=True,
    device_dict={},
)
GUARDED_DEVICE = SimpleNamespace(
    p_x=10.0,
    p_y=20.0,
    l_x=50.0,
    l_y=80.0,
    l_z=10.0,
    x_ele_num=4,
    y_ele_num=3,
    is_pixel=True,
    device_dict={},
)


def deposit_event(event, steps):
    """steps: (detector, x, y, z, pairs)"""
    names, x, y, z, pairs = zip(*steps)
    return EventDeposits(
        event,
        list(names),
        list(x),
        list(y),
        list(z),
        [0.0] * len(steps),
        [1.0] * len(steps),
        list(pairs),
    )


def test_two_pixels_touching_at_a_corner_are_one_cluster_at_the_mean_of_their_centres() -> (
    None
):
    fired, weight = np.zeros((4, 4), dtype=bool), np.zeros((4, 4))
    fired[0, 0] = fired[1, 1] = True
    weight[0, 0] = weight[1, 1] = 1.0

    ((x_c, y_c, n_c, seed),) = pixel_clusters(fired, weight, 1.0, 25.0, 50.0)

    # centres (12.5, 25) and (37.5, 75)
    assert x_c == pytest.approx(25.0, abs=1e-9)
    assert y_c == pytest.approx(50.0, abs=1e-9)
    assert n_c == 2
    assert seed == 0  # equal weights: the lower electrode index


def test_pixels_a_pixel_apart_are_two_clusters_in_ascending_seed_electrode() -> None:
    fired = np.zeros((2, 3), dtype=bool)
    weight = np.zeros((2, 3))
    # the cluster met first has its seed (1, 0), k = 3; the other one (0, 2), k = 2
    for (i_x, i_y), value in {(0, 0): 1.0, (1, 0): 5.0, (0, 2): 3.0}.items():
        fired[i_x, i_y] = True
        weight[i_x, i_y] = value

    found = pixel_clusters(fired, weight, 1.0, 25.0, 50.0)

    assert [(n_c, seed) for _, _, n_c, seed in found] == [(1, 2), (2, 3)]
    assert found[0][:2] == pytest.approx((12.5, 125.0), abs=1e-9)


def test_non_positive_weights_cannot_seed_join_or_bridge_clusters() -> None:
    fired = np.ones((1, 1, 5), dtype=bool)
    zero = np.zeros_like(fired, dtype="float64")
    zero_columns = pixel_cluster_columns(fired, zero, 0.0, 10.0, 10.0)
    assert zero_columns["clusters"].tolist() == [0]
    assert zero_columns["cluster_seed"].tolist() == [-1]

    split = np.array([[2.0, 0.0, -1.0, 2.0, 2.0]])
    assert pixel_clusters(fired[0], split, 0.0, 10.0, 10.0) == [
        (5.0, 5.0, 1, 0),
        (5.0, 40.0, 2, 3),
    ]


def test_fired_pixels_without_a_pixel_at_the_seed_threshold_are_no_cluster() -> None:
    fired = np.zeros((4, 4), dtype=bool)
    weight = np.zeros((4, 4))
    for (i_x, i_y), value in {
        (0, 0): 1.9,
        (0, 1): 1.5,
        (3, 3): 1.0,
        (3, 2): 2.0,
    }.items():
        fired[i_x, i_y] = True
        weight[i_x, i_y] = value

    found = pixel_clusters(fired, weight, 2.0, 25.0, 50.0)

    # the first group stays below 2; the second counts whole, its pixel below 2 included
    assert [(n_c, seed) for _, _, n_c, seed in found] == [(2, 14)]


def test_seed_is_the_pixel_of_the_largest_weight_numbered_by_n_y() -> None:
    fired = np.zeros((3, 2), dtype=bool)
    weight = np.zeros((3, 2))
    for (i_x, i_y), value in {(1, 1): 1.0, (2, 1): 9.0, (2, 0): 4.0}.items():
        fired[i_x, i_y] = True
        weight[i_x, i_y] = value

    ((_, _, n_c, seed),) = pixel_clusters(fired, weight, 1.0, 25.0, 50.0)

    assert (n_c, seed) == (3, 2 * 2 + 1)


def test_columns_of_an_event_with_two_clusters_have_no_position_and_no_seed() -> None:
    fired = np.zeros((3, 4, 4), dtype=bool)
    weight = np.zeros((3, 4, 4))
    fired[0, 2, 1] = True  # one cluster of one pixel
    weight[0, 2, 1] = 3.0
    fired[1, 0, 0] = fired[1, 3, 3] = True  # two
    weight[1, 0, 0] = weight[1, 3, 3] = 3.0  # and none in event 2

    columns = pixel_cluster_columns(fired, weight, 1.0, 25.0, 50.0)

    assert set(columns) == set(CLUSTER_COLUMNS)
    assert columns["clusters"].tolist() == [1, 2, 0]
    assert columns["cluster_x"][0] == pytest.approx(62.5, abs=1e-9)
    assert columns["cluster_y"][0] == pytest.approx(75.0, abs=1e-9)
    assert columns["cluster_pixels"].tolist() == [1, 0, 0]
    assert columns["cluster_seed"].tolist() == [2 * 4 + 1, -1, -1]
    assert np.isnan(columns["cluster_x"][1:]).all()
    assert np.isnan(columns["cluster_y"][1:]).all()
    assert (
        columns["clusters"].dtype
        == columns["cluster_pixels"].dtype
        == columns["cluster_seed"].dtype
        == np.int64
    )


def test_electrode_four_of_a_2_by_3_array_is_pixel_one_one() -> None:
    amplitude = np.array([[0.0, 0.0, 0.0, 0.0, 0.7, 0.0]])
    table = EventTable(
        [f"e{k}" for k in range(6)],
        0.01,
        0.02,
        (),
        ["rising"] * 6,
        {"event": np.array([0]), "above": amplitude > 0, "amplitude": amplitude},
    )

    fired, weight, seed_threshold = fired_from_table(table, 2, 3)

    assert fired.shape == weight.shape == (1, 2, 3)
    assert np.argwhere(fired[0]).tolist() == [[1, 1]]
    assert weight[0, 1, 1] == pytest.approx(0.7, abs=1e-12)
    assert seed_threshold == 0.02
    with pytest.raises(ValueError, match="6 electrodes.*2 x 2 array has 4"):
        fired_from_table(table, 2, 2)


def test_only_steps_of_the_slot_with_pairs_inside_the_array_make_clusters() -> None:
    deposits = Deposits(
        2,
        {},
        "any",
        None,
        [
            deposit_event(
                7,
                [
                    ("a", 30.0, 80.0, 10.0, 100.0),
                    ("a", 40.0, 99.0, 20.0, 50.0),  # same pixel: the pairs add
                    ("b", 80.0, 160.0, 10.0, 9.0),  # another slot
                    ("a", 80.0, 160.0, 10.0, 0.0),  # no pairs
                    ("a", -1.0, 80.0, 10.0, 7.0),  # outside the device
                    ("a", 100.0, 80.0, 10.0, 7.0),  # far edge of the last pixel
                ],
            ),
            deposit_event(9, [("b", 30.0, 80.0, 10.0, 5.0)]),
        ],
    )

    table = table_from_deposits(deposits, "a", DEVICE)

    assert table.columns["event"].tolist() == [7, 9]
    assert table.columns["event"].dtype == np.int64
    # Pixels (1, 1) and (3, 1): the other slot, the step without pairs and the
    # step outside the device would each add a cluster.
    assert table.columns["clusters"].tolist() == [2, 0]
    assert table.columns["selected"].tolist() == [True, False]


def test_deposit_table_clusters_only_events_inside_the_saved_slot_window(tmp_path) -> None:
    below = deposit_event(11, [("a", 30, 80, 10, 100)])
    inside = deposit_event(
        12, [("a", 30, 80, 10, 100), ("a", 60, 80, 10, 50), ("b", 5, 5, 10, 500)]
    )
    above = deposit_event(13, [("a", 30, 80, 10, 100)])
    below.e, inside.e, above.e = [0.1], [0.15, 0.15, 0.7], [0.6]
    events = [below, inside, above]
    reference = table_from_deposits(Deposits(3, {}, "any", None, events), "a", DEVICE)
    path = tmp_path / "deposit.h5"
    write_deposits(str(path), Deposits(3, {"a": (0.25, 0.5)}, "any", None, events))

    table = table_from_deposits(read_deposits(str(path)), "a", DEVICE)

    assert table.columns["event"].tolist() == [11, 12, 13]
    assert table.columns["clusters"].tolist() == [0, 1, 0]
    assert table.columns["selected"].tolist() == [False, True, False]
    assert table.columns["cluster_pixels"][1] == 2
    for column in CLUSTER_COLUMNS:
        np.testing.assert_equal(table.columns[column][1], reference.columns[column][1])


def windowed_deposits(tmp_path, window, energies):
    """One step in slot "a" per energy [MeV], written and read back."""
    events = []
    for number, energy in enumerate(energies, start=1):
        record = deposit_event(number, [("a", 30, 80, 10, 100)])
        record.e = [energy]
        events.append(record)
    path = tmp_path / "deposit.h5"
    write_deposits(str(path), Deposits(len(events), {"a": window}, "any", None, events))
    return read_deposits(str(path))


# Deliberate mistake that turns this red: either bound of the window left out of it.
def test_deposit_energy_equal_to_a_window_bound_makes_a_cluster(tmp_path) -> None:
    deposits = windowed_deposits(tmp_path, (0.25, 0.5), [0.2499, 0.25, 0.5, 0.5001])

    table = table_from_deposits(deposits, "a", DEVICE)

    assert table.columns["clusters"].tolist() == [0, 1, 1, 0]


# Deliberate mistake that turns this red: a row kept for each event of a slot
# that has deposits but no event inside its window.
def test_slot_with_every_event_outside_its_window_gives_no_rows(tmp_path) -> None:
    deposits = windowed_deposits(tmp_path, (0.7, None), [0.1, 0.6])

    table = table_from_deposits(deposits, "a", DEVICE)

    assert set(table.columns) == {"event", "selected", *CLUSTER_COLUMNS}
    assert {values.shape for values in table.columns.values()} == {(0,)}


def test_event_table_of_deposits_is_read_back_from_its_file_as_written(
    tmp_path,
) -> None:
    deposits = Deposits(
        3,
        {},
        "any",
        None,
        [
            deposit_event(1, [("a", 30.0, 80.0, 10.0, 100.0)]),
            deposit_event(
                2, [("a", 10.0, 10.0, 10.0, 5.0), ("a", 90.0, 190.0, 10.0, 5.0)]
            ),
            deposit_event(3, [("b", 30.0, 80.0, 10.0, 100.0)]),
        ],
    )
    table = table_from_deposits(deposits, "a", DEVICE)
    assert table.columns["selected"].tolist() == [True, True, False]
    assert table.columns["clusters"].tolist() == [1, 2, 0]

    write_event_table(tmp_path / "reconstruction.h5", table)
    back = read_event_table(tmp_path / "reconstruction.h5")

    assert (
        set(back.columns)
        == set(table.columns)
        == {"event", "selected", *CLUSTER_COLUMNS}
    )
    for name, values in table.columns.items():
        assert back.columns[name].dtype == values.dtype
        np.testing.assert_array_equal(back.columns[name], values)
    assert (back.electrodes, back.edges, back.fractions) == ([], [], ())
    assert back.hits == "deposit"

    with h5py.File(tmp_path / "reconstruction.h5", "r+") as file:
        del file.attrs["hits"]
    assert read_event_table(tmp_path / "reconstruction.h5").hits == "deposit"


@pytest.mark.filterwarnings("error::RuntimeWarning")
def test_centered_deposits_cluster_with_only_positive_pairs_and_include_far_edges() -> (
    None
):
    edge_x, edge_y = 45.0, 70.0
    deposits = Deposits(
        5,
        {},
        "any",
        None,
        [
            deposit_event(
                10,
                [
                    ("a", 25.0, 50.0, 10.0, 7.0),  # pixel (2, 2), seen first
                    ("a", 15.0, 30.0, 0.0, 2.0),
                    ("a", 19.0, 39.0, 5.0, 5.0),  # pixel (1, 1), also sums to 7
                    ("a", 19.0, 39.0, 5.0, -9.0),
                ],
            ),
            deposit_event(11, [("a", edge_x, edge_y, 10.0, 4.0)]),
            deposit_event(
                12,
                [
                    ("a", 2.0, 20.0, 5.0, 3.0),
                    ("a", 10.0, 4.0, 5.0, 2.0),
                    ("a", np.nextafter(edge_x, np.inf), 69.0, 5.0, 8.0),
                    ("a", 44.0, np.nextafter(edge_y, np.inf), 5.0, 16.0),
                    ("a", 15.0, 30.0, -1.0, 16.0),
                    ("a", 15.0, 30.0, 11.0, 16.0),
                ],
            ),
            deposit_event(
                13, [("a", 15.0, 30.0, 5.0, 0.0), ("a", 25.0, 50.0, 5.0, -20.0)]
            ),
            deposit_event(
                14, [("a", 15.0, 30.0, 5.0, 2.0), ("a", 25.0, 50.0, 5.0, 9.0)]
            ),
        ],
    )

    origin = pixel_origin(GUARDED_DEVICE)
    table = table_from_deposits(deposits, "a", GUARDED_DEVICE)

    assert origin == (5.0, 10.0)
    assert table.columns["event"].tolist() == [10, 11, 12, 13, 14]
    assert table.columns["selected"].tolist() == [True, True, False, False, True]
    assert table.columns["clusters"].tolist() == [1, 1, 0, 0, 1]
    assert table.columns["cluster_pixels"].tolist() == [2, 1, 0, 0, 2]
    assert table.columns["cluster_seed"].tolist() == [4, 11, -1, -1, 8]
    np.testing.assert_array_equal(
        table.columns["cluster_x"], [25, 40, np.nan, np.nan, 25]
    )
    np.testing.assert_array_equal(
        table.columns["cluster_y"], [50, 60, np.nan, np.nan, 50]
    )


@pytest.mark.parametrize("has_other_slot", [False, True])
def test_zero_row_deposit_hdf5_preserves_schema_and_hit_source(
    tmp_path, has_other_slot
) -> None:
    events = [deposit_event(1, [("b", 15, 30, 5, 9)])] if has_other_slot else []
    table = table_from_deposits(
        Deposits(len(events), {}, "any", None, events), "a", GUARDED_DEVICE
    )
    path = tmp_path / "empty.h5"
    write_event_table(path, table)

    with h5py.File(path) as file:
        assert file.attrs["hits"] == "deposit"
    back = read_event_table(path)
    assert len(back) == 0
    assert back.hits == "deposit"
    assert (back.electrodes, back.edges, back.fractions) == ([], [], ())
    assert (back.threshold, back.amplitude_threshold) == (0.0, 0.0)
    dtypes = {
        "event": np.int64,
        "selected": np.bool_,
        "clusters": np.int64,
        "cluster_x": np.float64,
        "cluster_y": np.float64,
        "cluster_pixels": np.int64,
        "cluster_seed": np.int64,
    }
    assert set(back.columns) == set(dtypes)
    for name, dtype in dtypes.items():
        assert back.columns[name].shape == (0,)
        assert back.columns[name].dtype == dtype


def test_legacy_waveform_table_with_clusters_keeps_signal_source(tmp_path) -> None:
    path = tmp_path / "signal.h5"
    table = EventTable(
        ["e0"],
        0.01,
        0.02,
        (0.5,),
        ["rising"],
        {
            "event": np.array([1]),
            "traced": np.array([[True]]),
            "amplitude": np.array([[0.3]]),
            "clusters": np.array([1]),
        },
    )
    write_event_table(path, table)
    with h5py.File(path, "r+") as file:
        assert file.attrs["hits"] == "signal"
        del file.attrs["hits"]
    assert read_event_table(path).hits == "signal"


@pytest.mark.parametrize(
    "is_pixel,device_dict", [(False, {}), (True, {"resistive_layer": {}})]
)
def test_deposit_clustering_requires_independent_pixels(is_pixel, device_dict) -> None:
    device = SimpleNamespace(is_pixel=is_pixel, device_dict=device_dict)
    deposits = Deposits(0, {}, "any", None, [])
    with pytest.raises(ValueError, match="requires independent readout pixels"):
        table_from_deposits(deposits, "a", device)


@pytest.mark.root
def test_hitmap_is_written_as_a_png(tmp_path) -> None:
    deposits = Deposits(
        1, {}, "any", None, [deposit_event(1, [("a", 30.0, 80.0, 10.0, 100.0)])]
    )
    table = table_from_deposits(deposits, "a", DEVICE)

    png = draw_hitmap(table, DEVICE, tmp_path, "a")

    assert png.name == "hitmap_a.png"
    assert png.stat().st_size > 0
    assert draw_hitmap(table, DEVICE, tmp_path).name == "hitmap.png"


FC = 1e-15  # C


def charge_events(*charges):
    """Currents of DEVICE, one event per {electrode: net charge [fC]}."""
    events = []
    for event, of in enumerate(charges, start=1):
        charge = np.zeros(16)
        for electrode, value in of.items():
            charge[electrode] = value * FC
        events.append(EventCurrents(event, 0.0, np.zeros((16, 1)), charge, 1.0))
    return Currents([f"e{k}" for k in range(16)], 1e-10, events)


# Deliberate mistake that turns this red: the weight taken as the charge
# itself, without the sign of the net charge of the event.
def test_pixels_fire_on_the_net_charge_of_the_sign_the_event_collected(tmp_path) -> None:
    currents = charge_events(
        {5: -3.0, 6: -1.0, 0: 0.2},  # electrons: 5 and 6 fire, the crosstalk of 0 does not
        {15: -1.0},  # fires, and no pixel of it reaches the seed
        {},  # nothing collected
        {0: 4.0},  # holes
    )
    table = table_from_charges(currents, DEVICE, 0.5 * FC, 2.0 * FC)

    assert table.columns["clusters"].tolist() == [1, 0, 0, 1]
    assert table.columns["selected"].tolist() == [True, False, False, True]
    assert table.columns["cluster_pixels"].tolist() == [2, 0, 0, 1]
    assert table.columns["cluster_seed"].tolist() == [5, -1, -1, 0]
    # pixels (1, 1) and (1, 2): centres (37.5, 75) and (37.5, 125)
    assert table.columns["cluster_x"][[0, 3]].tolist() == pytest.approx([37.5, 12.5], rel=1e-12, abs=0)
    assert table.columns["cluster_y"][[0, 3]].tolist() == pytest.approx([100.0, 25.0], rel=1e-12, abs=0)
    assert table.columns["charge"][0, 5] == pytest.approx(-3.0 * FC, rel=1e-12, abs=0)

    write_event_table(tmp_path / "reconstruction.h5", table)
    back = read_event_table(tmp_path / "reconstruction.h5")
    assert back.hits == "charge"
    assert back.charge_threshold == pytest.approx(0.5 * FC, rel=1e-12, abs=0)
    assert back.seed_charge_threshold == pytest.approx(2.0 * FC, rel=1e-12, abs=0)
    np.testing.assert_array_equal(back.columns["charge"], table.columns["charge"])


def test_tables_of_the_other_hits_hold_no_charge_threshold(tmp_path) -> None:
    deposits = Deposits(1, {}, "any", None, [deposit_event(1, [("a", 30.0, 80.0, 10.0, 100.0)])])
    write_event_table(tmp_path / "reconstruction.h5", table_from_deposits(deposits, "a", DEVICE))
    back = read_event_table(tmp_path / "reconstruction.h5")
    assert np.isnan(back.charge_threshold) and np.isnan(back.seed_charge_threshold)


@pytest.mark.parametrize(
    "threshold, seed, match",
    [
        (0.0, 1.0, "above 0"),
        (np.nan, 1.0, "above 0"),
        (1.0, 0.5, "not below"),
        (1.0, np.inf, "not below"),
    ],
)
def test_charge_thresholds_out_of_order_are_refused(threshold, seed, match) -> None:
    with pytest.raises(ValueError, match=match):
        table_from_charges(charge_events({0: 4.0}), DEVICE, threshold * FC, seed * FC)


def test_currents_of_another_array_are_refused() -> None:
    currents = charge_events({0: 4.0})
    currents.electrodes = currents.electrodes[:12]
    with pytest.raises(ValueError, match="12 electrodes, a 4 x 4 array has 16"):
        table_from_charges(currents, DEVICE, FC, FC)


# Deliberate mistake that turns this red: the sign taken from charge.sum,
# whose rounding drops 1e-18 fC in one order of the pixels and not the other.
def test_the_sign_of_a_net_charge_near_zero_does_not_hang_on_the_order_of_the_pixels() -> None:
    table = table_from_charges(
        charge_events({0: 1.0, 1: 1e-18, 2: -1.0}, {0: 1.0, 1: -1.0, 2: 1e-18}), DEVICE, 0.5 * FC, 0.5 * FC
    )
    assert table.columns["clusters"].tolist() == [1, 1]
    assert table.columns["cluster_seed"].tolist() == [0, 0]


@pytest.mark.parametrize("value", [np.nan, np.inf, -np.inf])
def test_a_net_charge_that_is_not_finite_is_refused_with_its_event_and_electrode(value) -> None:
    with pytest.raises(ValueError, match="event 2: electrode e7 has net charge"):
        table_from_charges(charge_events({0: 4.0}, {7: value, 0: 4.0}), DEVICE, FC, FC)


def test_draw_hitmap_uses_linear_axes_and_linear_color_scale(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    deposits = Deposits(
        3,
        {},
        "any",
        None,
        [
            deposit_event(1, [("a", 30.0, 80.0, 10.0, 100.0)]),
            deposit_event(2, [("a", 30.0, 80.0, 10.0, 50.0)]),
            # two separated clusters -> excluded from single-cluster hitmap
            deposit_event(
                3,
                [("a", 10.0, 10.0, 10.0, 20.0), ("a", 90.0, 190.0, 10.0, 20.0)],
            ),
        ],
    )
    table = table_from_deposits(deposits, "a", DEVICE)

    captured: list[tuple] = []
    real_save = figures.save

    def spy_save(figure, folder, name, *suffixes):
        axis = figure.axes[0]
        mesh = axis.collections[0]
        counts = np.asarray(mesh.get_array())
        cbar = figure.axes[1]
        captured.append(
            (
                axis.get_xscale(),
                axis.get_yscale(),
                type(mesh.norm),
                float(counts.sum()),
                axis.get_xlabel(),
                axis.get_ylabel(),
                cbar.get_ylabel(),
                axis.get_title(),
                axis.get_aspect(),
                int(np.ma.getmaskarray(mesh.get_array()).sum()),
                (mesh.norm.vmin, mesh.norm.vmax),
            )
        )
        return real_save(figure, folder, name, *suffixes)

    monkeypatch.setattr(figures, "save", spy_save)

    png = draw_hitmap(table, DEVICE, tmp_path)
    slot_png = draw_hitmap(table, DEVICE, tmp_path, "dut1")

    assert png.name == "hitmap.png"
    assert slot_png.name == "hitmap_dut1.png"
    for path in (png, png.with_suffix(".pdf"), slot_png, slot_png.with_suffix(".pdf")):
        assert path.is_file() and path.stat().st_size > 0
    assert len(captured) == 2
    for (
        xscale,
        yscale,
        norm_type,
        total,
        xlabel,
        ylabel,
        cbar_label,
        _,
        aspect,
        empty,
        limits,
    ) in captured:
        assert xscale == "linear"
        assert yscale == "linear"
        assert norm_type is matplotlib.colors.Normalize
        assert total == pytest.approx(2.0, abs=1e-9)
        assert xlabel == "x [μm]"
        assert ylabel == "y [μm]"
        assert cbar_label == "Clusters per pixel"
        # a 100 um x 200 um device keeps its proportions
        assert aspect == 1.0
        # both clusters are in one of the 16 pixels; the others stay white
        assert empty == 15
        assert limits == (1, 2)
    assert [row[7] for row in captured] == [
        "2 single-cluster events",
        "dut1: 2 single-cluster events",
    ]


def test_hitmap_of_pixels_too_small_to_see_marks_each_hit_pixel_at_its_centre(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 20 mm x 80 mm of 200 um pixels: 100 x 400 of them
    device = SimpleNamespace(l_x=20000.0, l_y=80000.0, x_ele_num=100, y_ele_num=400)
    table = SimpleNamespace(
        columns={
            # two events in the first pixel, one in the last, one with two clusters
            "clusters": np.array([1, 1, 1, 2]),
            "cluster_x": np.array([100.0, 100.0, 19900.0, 5000.0]),
            "cluster_y": np.array([100.0, 100.0, 79900.0, 5000.0]),
        }
    )
    captured = []
    monkeypatch.setattr(
        figures, "save", lambda figure, folder, name, *suffixes: captured.append(figure)
    )

    draw_hitmap(table, device, tmp_path, "front1")

    axis = captured[0].axes[0]
    dots = axis.collections[0]
    assert np.asarray(dots.get_offsets()) == pytest.approx(
        np.array([[0.1, 0.1], [19.9, 79.9]])
    )
    assert dots.get_array().tolist() == [2.0, 1.0]
    assert (axis.get_xlabel(), axis.get_ylabel()) == ("x [mm]", "y [mm]")
    assert axis.get_xlim() == (0.0, 20.0)
    assert axis.get_ylim() == (0.0, 80.0)
    assert axis.get_aspect() == 1.0
    assert axis.get_title() == "front1: 3 single-cluster events"

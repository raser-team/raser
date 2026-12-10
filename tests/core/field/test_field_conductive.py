import numpy as np
import pytest

from raser.core.field.conductive import ELEMENTARY_CHARGE
from raser.core.field.conductive import conductive
from raser.core.field.conductive import undepleted_bulk
from raser.core.field.conductive import undepleted_intervals
from raser.core.field.conductive import undepleted_layer_of_mesh

MU_N, MU_P = 1400.0, 450.0  # cm^2/(V s), silicon


def _is_conductive(electrons, holes, net_doping):
    return bool(conductive([electrons], [holes], [net_doping], MU_N, MU_P)[0])


def test_a_heavily_doped_substrate_is_conductive() -> None:
    # p-type 1e18 cm^-3 with all its holes: 0.014 Ohm cm
    assert _is_conductive(electrons=1e2, holes=1e18, net_doping=-1e18)


def test_a_depleted_bulk_is_dielectric() -> None:
    assert not _is_conductive(electrons=28.0, holes=77.0, net_doping=-5e12)


def test_a_high_resistivity_bulk_that_is_not_depleted_is_conductive() -> None:
    # p-type 5e12 cm^-3 with all its holes: 2.8 kOhm cm, far above 10 Ohm cm
    assert _is_conductive(electrons=1.7e7, holes=5e12, net_doping=-5e12)


def test_without_net_doping_only_the_resistivity_decides() -> None:
    assert not _is_conductive(
        electrons=1e10, holes=1e10, net_doping=0.0
    )  # intrinsic silicon
    assert not _is_conductive(
        electrons=1e-20, holes=1e-20, net_doping=0.0
    )  # an insulator
    assert _is_conductive(electrons=1e18, holes=1e2, net_doping=0.0)


def _planar(depleted_to_um):
    """A 100 um p-type bulk of 1e12 cm^-3 between an n+ and a p+ layer of
    1 um, depleted from the n+ layer down to `depleted_to_um`. Nodes are 1 um
    apart, and given out of order."""
    depth_um = np.arange(0.0, 101.0)
    net_doping = np.full(101, -1.0e12)
    net_doping[0], net_doping[100] = 1.0e19, -1.0e19
    electrons = np.where(depth_um < 1, 1.0e19, 1.0e2)
    holes = np.where(depth_um > 99, 1.0e19, np.where(depth_um >= depleted_to_um, 1.0e12, 1.0e2))
    order = np.random.default_rng(3).permutation(101)
    return depth_um[order] * 1e-4, electrons[order], holes[order], net_doping[order]


def test_the_undepleted_bulk_is_what_lies_between_the_depletion_and_the_contact_layer() -> None:
    width, resistance = undepleted_bulk(*_planar(depleted_to_um=60), MU_N, MU_P)
    # the nodes from 60 to 99 um carry the holes of the bulk: 39 um of 13.9 kOhm cm
    resistivity = 1.0 / (ELEMENTARY_CHARGE * (MU_P * 1.0e12 + MU_N * 1.0e2))
    assert width == pytest.approx(39.0e-4)
    assert resistance == pytest.approx(resistivity * 39.0e-4)


def test_a_fully_depleted_device_has_no_undepleted_bulk() -> None:
    assert undepleted_bulk(*_planar(depleted_to_um=100), MU_N, MU_P) == (0.0, 0.0)


def test_the_undepleted_bulk_lies_in_the_intervals_between_its_nodes() -> None:
    intervals = undepleted_intervals(*_planar(depleted_to_um=60), MU_N, MU_P)
    assert intervals[0][0] == pytest.approx(60e-4)
    assert intervals[-1][1] == pytest.approx(99e-4)
    assert all(end == pytest.approx(start) for (_, end), (start, _) in zip(intervals, intervals[1:]))
    assert undepleted_intervals(*_planar(depleted_to_um=100), MU_N, MU_P) == []


def test_the_undepleted_layer_of_a_mesh_is_that_of_its_columns_along_the_depth() -> None:
    # 5 columns 2 um wide, each 11 nodes 1 um apart along the depth with the
    # same profile: depleted down to 3 um, undepleted from 4 um to 10 um,
    # n-type 1e12 cm^-3 with all its electrons there: 4.6 kOhm cm.
    step_cm, column_cm, columns = 1e-4, 2e-4, 5
    depth = np.arange(11) * step_cm
    net_doping = np.full(11, 1.0e12)
    electrons = np.where(np.arange(11) >= 4, 1.0e12, 0.0)
    holes = np.zeros(11)
    mu_n, mu_p = 1350.0, 480.0
    # Volume of a node along the depth: its own cell, half a step on either
    # side, half a step at the two ends of the column. The sum along the
    # depth adds the intervals whose two nodes are both undepleted, 4 to 10
    # um; the sum over nodes adds the cells of the undepleted nodes, which
    # reach half a step beyond the first of them, 3.5 to 10 um. The first
    # undepleted node is given only the half of its cell towards the bulk,
    # as if it were an end: both sums then cover 4 to 10 um, with one
    # resistivity, and are the same.
    cell = np.full(11, step_cm)
    cell[[0, 10]] = step_cm / 2
    cell[4] = step_cm / 2
    volumes = np.tile(cell * column_cm, columns)

    width, resistance = undepleted_layer_of_mesh(
        volumes,
        columns * column_cm,
        np.tile(electrons, columns),
        np.tile(holes, columns),
        np.tile(net_doping, columns),
        mu_n,
        mu_p,
    )

    along_depth = undepleted_bulk(depth, electrons, holes, net_doping, mu_n, mu_p)
    assert along_depth[0] == pytest.approx(6e-4, rel=1e-12, abs=0)
    assert width == pytest.approx(along_depth[0], rel=1e-12, abs=0)
    assert resistance == pytest.approx(along_depth[1], rel=1e-12, abs=0)


def test_minority_carriers_flowing_into_an_n_type_gap_do_not_make_it_undepleted() -> None:
    # n-type 9.3e11 cm^-3 between strips: 19 electrons, 3e13 holes from the
    # neighbouring p+ implants, about 430 Ohm cm
    assert not _is_conductive(electrons=19.0, holes=3e13, net_doping=9.3e11)


def test_minority_carriers_flowing_into_a_p_type_gap_do_not_make_it_undepleted() -> None:
    assert not _is_conductive(electrons=1e13, holes=1e5, net_doping=-3.2e12)


def test_an_n_type_node_with_its_electrons_is_conductive() -> None:
    assert _is_conductive(electrons=9.3e11, holes=1e3, net_doping=9.3e11)


def test_the_undepleted_bulk_leaves_out_nodes_with_inflowing_minority_carriers() -> None:
    # n-type 9.3e11 cm^-3 at 0 to 4 um: nodes 3 and 4 carry their electrons,
    # nodes 0 to 2 are depleted and hold holes from elsewhere
    depth = np.arange(5) * 1e-4
    net_doping = np.full(5, 9.3e11)
    electrons = np.array([10.0, 10.0, 10.0, 9.3e11, 9.3e11])
    holes = np.array([3e13, 3e13, 3e13, 0.0, 0.0])
    width, _ = undepleted_bulk(depth, electrons, holes, net_doping, MU_N, MU_P)
    assert width == pytest.approx(1e-4, rel=1e-12, abs=0)


def test_the_undepleted_bulk_pairs_each_nodes_mobility_with_its_own_depth() -> None:
    # Four p-type nodes of 1e14 cm^-3 of holes, out of depth order. Only the
    # shallowest node (0 cm) has mu_p = 400, the others have 100; pairing a
    # mobility with the wrong depth would move that node and change the sum.
    depth = np.array([2e-4, 0.0, 3e-4, 1e-4])
    net_doping = np.full(4, -1.0e14)
    electrons = np.full(4, 1.0e2)
    holes = np.full(4, 1.0e14)
    mu_p = np.array([100.0, 400.0, 100.0, 100.0])  # same order as depth
    mu_n = np.full(4, 1400.0)

    # In depth order: 0 cm at mu_p = 400, 1e-4, 2e-4 and 3e-4 cm at 100.
    # The three intervals are 1e-4 cm wide, each at the mean of its two ends.
    rho_400 = 1.0 / (ELEMENTARY_CHARGE * (1400.0 * 1e2 + 400.0 * 1e14))
    rho_100 = 1.0 / (ELEMENTARY_CHARGE * (1400.0 * 1e2 + 100.0 * 1e14))
    width = 3e-4
    resistance = 1e-4 * (rho_400 + rho_100) / 2 + 1e-4 * rho_100 + 1e-4 * rho_100

    measured_width, measured_resistance = undepleted_bulk(depth, electrons, holes, net_doping, mu_n, mu_p)
    assert measured_width == pytest.approx(width, rel=1e-12, abs=0)
    assert measured_resistance == pytest.approx(resistance, rel=1e-12, abs=0)

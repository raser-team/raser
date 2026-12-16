import numpy as np
import pytest
from matplotlib.collections import QuadMesh
from matplotlib.colors import LogNorm
from matplotlib.figure import Figure

from raser.core.field.hemt_plots import _density_map


@pytest.fixture
def rows():
    return [
        {"region": region, "x_um": x, "y_nm": y, "electrons_cm3": n + x * 1e12}
        for region, layers in (
            ("AlGaN_barrier", [(0, 1e14), (20, 1e15)]),
            ("GaN_buffer", [(20, 1e19), (20.5, 1e18), (2000, 1e15)]),
        )
        for y, n in layers
        for x in (5, 0)
    ]


def test_density_mesh_keeps_both_sides_of_the_heterojunction(rows):
    axis = Figure().subplots()
    assert _density_map(axis, rows, 20)
    barrier, buffer = axis.collections
    assert isinstance(barrier, QuadMesh) and isinstance(buffer, QuadMesh)
    assert isinstance(barrier.norm, LogNorm) and barrier.norm is buffer.norm
    assert barrier.get_clim() == (1e14, 1e19 + 5e12)
    assert axis.get_ylim() == (2000, 0)
    np.testing.assert_array_equal(
        np.asarray(barrier.get_coordinates())[-1], [[0, 20], [5, 20]]
    )
    np.testing.assert_array_equal(
        np.asarray(buffer.get_coordinates())[0], [[0, 20], [5, 20]]
    )
    np.testing.assert_array_equal(
        np.asarray(barrier.get_array())[-1], [1e15, 1e15 + 5e12]
    )
    np.testing.assert_array_equal(
        np.asarray(buffer.get_array())[0], [1e19, 1e19 + 5e12]
    )


def test_negative_density_is_rejected(rows):
    rows[-1]["electrons_cm3"] = -1
    with pytest.raises(ValueError, match="GaN_buffer.*negative"):
        _density_map(Figure().subplots(), rows, 20)


def test_zero_underflow_shares_lowest_colour_without_changing_samples(rows):
    rows[0]["electrons_cm3"] = 0.0
    axis = Figure().subplots()
    _density_map(axis, rows, 20)
    barrier = axis.collections[0]
    assert np.asarray(barrier.get_array())[0, 1] == 0.0
    assert barrier.norm(0.0) == barrier.norm(1e14) == 0.0


def test_all_zero_profile_has_no_log_density_map(rows):
    for row in rows:
        row["electrons_cm3"] = 0.0
    axis = Figure().subplots()
    assert not _density_map(axis, rows, 20)
    assert not axis.collections

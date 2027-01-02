"""Electrical checks on independent grids and on the metal surrounding a window."""

import numpy as np
import pytest
from scipy.sparse.linalg import eigsh
from scipy.special import jn_zeros

from raser.core.field.device_circuit import side_by_side
from raser.core.field.resistive_layer import electrode_grid, outside_opening
from raser.core.readout.linear_mna import assemble


def test_two_pixels_have_separate_sheets_and_one_output_each():
    pixels = [
        electrode_grid(name, (5, 5), (100, 50), (0, 0, 0, 4), 1000, 2e-12, "0", 300)
        for name in ("left", "right")
    ]
    pair = side_by_side(pixels)
    assert len(pair.sources) == 50
    assert list(pair.outputs) == ["left", "right"]
    nodes = [{node for _, node in pixel.sources.values()} for pixel in pixels]
    assert not nodes[0].intersection(nodes[1])
    for name, pixel in zip(pair.outputs, pixels, strict=True):
        assert sum(b == pair.outputs[name] for a, b in pixel.sources.values()) == 5
        elements = [line.split() for line in pixel.lines]
        total = sum(float(v[3]) for v in elements if v[0].startswith("C"))
        assert total == pytest.approx(2e-12, abs=1e-25)
        # 20 by 10 um cells, half a cell to the metal, one between free centres.
        assert {float(v[3]) for v in elements if v[0].startswith("R")} == {
            500,
            1000,
            2000,
        }


def _disk_mode(n):
    # Unit square in mm, uniform capacitance density and a shorted contact.
    size = (1000, 1000)
    grid = (n, n)
    contact = outside_opening(grid, size, 450)
    sheet = electrode_grid("top", grid, size, contact, 1000, 1e-12, "0", 300)
    model = assemble(sheet.lines, list(sheet.outputs.values()), ports=True)
    interior = [
        index for name, index in model.nodes.items() if name.startswith("layer_")
    ]
    g = model.g[interior, :][:, interior]
    c = model.c[interior, :][:, interior]
    rate = eigsh(
        g, M=c, k=1, sigma=0, v0=np.ones(len(interior)), return_eigenvectors=False
    )[0]
    return 1 / rate


def test_disk_relaxation_approaches_the_first_dirichlet_mode():
    exact = 1000 * 1e-12 * 0.45**2 / jn_zeros(0, 1)[0] ** 2
    coarse, fine = _disk_mode(9), _disk_mode(41)
    assert abs(fine - exact) < abs(coarse - exact)


def test_opening_must_fit_and_have_a_contact():
    with pytest.raises(ValueError, match="radius"):
        outside_opening((9, 9), (200, 100), 51)
    with pytest.raises(ValueError, match="resolve"):
        outside_opening((2, 2), (100, 100), 50)

"""Sparse electrode mapping and plot outputs."""

import tracemalloc
from pathlib import Path

import numpy as np
import pytest
from matplotlib.colors import to_rgba
import matplotlib.pyplot as plt

from raser.supports import figures

from raser.core.current.draw import (
    charge_collection_pixel,
    charge_collection_strip,
    draw_currents,
    pixel_cells,
    pixel_map,
)


def _geometry(nx, ny):
    return (nx * 50, ny * 50, nx, ny, 50, 50)


@pytest.mark.parametrize(
    ("indices", "error"),
    [
        ([True, 1], "integer"),
        ([np.bool_(False), 1], "integer"),
        ([0.0, 1], "integer"),
        ([-1, 1], "out of range"),
        ([0, 6], "out of range"),
        ([1, 1], "duplicate"),
        ([1], "length"),
        (1, "sequence"),
    ],
)
def test_invalid_sparse_indices_fail_before_plotting(tmp_path, indices, error) -> None:
    # Zero rows and zero charges still have their indices validated.
    waveforms = np.zeros((2, 4))
    charge = [0.0, 0.0]
    with pytest.raises(ValueError, match=error):
        draw_currents(
            tmp_path,
            1,
            0.0,
            5e-12,
            waveforms,
            waveforms,
            waveforms,
            electrode_indices=indices,
            n_electrodes=6,
        )
    with pytest.raises(ValueError, match=error):
        pixel_cells(charge, 2, 3, electrode_indices=indices)
    with pytest.raises(ValueError, match=error):
        pixel_map(charge, *_geometry(2, 3), electrode_indices=indices)
    with pytest.raises(ValueError, match=error):
        charge_collection_pixel(
            tmp_path, 1, charge, *_geometry(2, 3), electrode_indices=indices
        )
    with pytest.raises(ValueError, match=error):
        charge_collection_strip(
            tmp_path, 1, charge, 300, 6, 50, electrode_indices=indices
        )
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("total", [None, 0, -1, True, np.bool_(True), 6.0])
def test_sparse_waveforms_require_a_positive_integer_electrode_count(
    tmp_path, total
) -> None:
    waveforms = np.zeros((1, 4))
    with pytest.raises(ValueError, match="n_electrodes must be a positive integer"):
        draw_currents(
            tmp_path,
            1,
            0.0,
            5e-12,
            waveforms,
            waveforms,
            waveforms,
            electrode_indices=[0],
            n_electrodes=total,
        )


@pytest.mark.parametrize(
    ("component", "shape"),
    [
        (0, (2,)),
        (1, (1, 4)),
        (2, (2, 3)),
        (2, (2, 4, 1)),
        (3, (1, 4)),
        (4, (2, 3)),
    ],
)
def test_sparse_waveform_components_must_share_row_and_bin_counts(
    tmp_path, component, shape
) -> None:
    parts = [np.zeros((2, 4)) for _ in range(5)]
    parts[component] = np.zeros(shape)
    with pytest.raises(ValueError, match="waveform arrays must have matching"):
        draw_currents(
            tmp_path, 1, 0.0, 5e-12, *parts, electrode_indices=[0, 1], n_electrodes=6
        )


def test_empty_sparse_input_and_invalid_dimensions(tmp_path) -> None:
    assert pixel_cells([], 2, 3, electrode_indices=[]) == []
    with pytest.raises(ValueError, match="charge must be one-dimensional"):
        pixel_cells([[1.0]], 2, 3, electrode_indices=[1])
    with pytest.raises(ValueError, match="y_ele_num must be a positive integer"):
        pixel_cells([], 2, 0, electrode_indices=[])
    waveforms = np.empty((0, 4))
    draw_currents(
        tmp_path,
        1,
        0.0,
        5e-12,
        waveforms,
        waveforms,
        waveforms,
        electrode_indices=[],
        n_electrodes=6,
    )
    assert not list(tmp_path.iterdir())


def test_pixel_cells_preserve_dense_cells_and_sparse_nonzero_input_order() -> None:
    charge = np.array([0, 2, 0, 0, -3, 0])
    dense = pixel_cells(charge, 2, 3)
    assert len(dense) == 6
    indices = np.array([4, 3, 1], dtype=np.int32)
    sparse = pixel_cells(charge[indices], 2, 3, electrode_indices=indices)
    assert sparse == [(1, 1, -3), (0, 1, 2)]
    assert sorted(sparse) == [cell for cell in dense if cell[2] != 0]
    with pytest.raises(ValueError, match="charge must be one-dimensional"):
        pixel_cells([[1.0]], 2, 3)
    with pytest.raises(IndexError, match="fewer entries"):
        pixel_cells([1.0], 2, 3)


def _check_files(folder: Path, stems) -> None:
    signatures = {".pdf": b"%PDF-", ".png": b"\x89PNG\r\n\x1a\n"}
    files = sorted(folder.iterdir())
    assert [file.name for file in files] == sorted(
        stem + suffix for stem in stems for suffix in signatures
    )
    for file in files:
        signature = signatures[file.suffix]
        with file.open("rb") as stream:
            assert stream.read(len(signature)) == signature
        assert file.stat().st_size > len(signature)


@pytest.fixture
def saved(monkeypatch):
    """The matplotlib figures saved, by file name, before they are closed."""
    figures_saved = {}
    save = figures.save

    def record(figure, folder, name, *suffixes):
        figures_saved[figures.file_name(name, *suffixes)] = figure
        return save(figure, folder, name, *suffixes)

    monkeypatch.setattr(figures, "save", record)
    return figures_saved


def test_dense_and_sparse_pixel_maps_and_current_filenames_agree(tmp_path) -> None:
    indices = np.array([71, 4, 0, 19])
    dense_charge = np.zeros(72)
    dense_charge[indices] = [-2e-15, 6e-15, 3e-15, 0]
    dense_map = pixel_map(dense_charge, *_geometry(8, 9))
    sparse_map = pixel_map(
        dense_charge[indices], *_geometry(8, 9), electrode_indices=indices
    )
    assert len(dense_map) == len(sparse_map) == 3
    assert sorted(map(tuple, sparse_map)) == sorted(map(tuple, dense_map))
    assert sparse_map[:, 4].sum() == pytest.approx(7)
    charge_collection_pixel(
        tmp_path / "charge",
        7,
        dense_charge[indices],
        *_geometry(8, 9),
        electrode_indices=indices,
    )
    _check_files(tmp_path / "charge", ["charge_per_electrode_7"])

    holes = np.zeros((72, 4))
    holes[indices[:3], 1:3] = 1e-6
    electrons = np.zeros_like(holes)
    electrons[71] = -holes[71]  # The total vanishes, but the components are drawable.
    parts = (holes + electrons, holes, electrons)
    draw_currents(tmp_path / "dense", 7, 0.0, 5e-12, *parts)
    draw_currents(
        tmp_path / "sparse",
        7,
        0.0,
        5e-12,
        *(part[indices] for part in parts),
        electrode_indices=indices,
        n_electrodes=72,
    )
    for folder in ("dense", "sparse"):
        _check_files(
            tmp_path / folder,
            [
                "current_7_electrode_1",
                "current_7_electrode_5",
                "current_7_electrode_72",
            ],
        )


@pytest.mark.parametrize(
    ("index", "total", "stem"),
    [(0, 1, "current_7"), (71, 72, "current_7_electrode_72")],
)
def test_current_filename_uses_total_device_size_even_for_gain_only(
    tmp_path, saved, index, total, stem
) -> None:
    zero = np.zeros((1, 4))
    gain = np.array([[0, 1e-6, 1e-6, 0]])
    draw_currents(
        tmp_path,
        7,
        0.0,
        5e-12,
        zero,
        zero,
        zero,
        gain_electron_current=gain,
        electrode_indices=[index],
        n_electrodes=np.int64(total),
    )
    _check_files(tmp_path, [stem])
    (axis,) = saved[stem].axes
    (waveform,) = [
        patch
        for patch in axis.patches
        if patch.get_edgecolor() == to_rgba(figures.GAIN_ELECTRON)
    ]
    values, edges, _ = waveform.get_data()
    assert values == pytest.approx([0.0, 1.0, 1.0, 0.0])
    assert edges == pytest.approx([0.0, 0.005, 0.010, 0.015, 0.020])


def test_sparse_strip_charge_uses_the_original_strip_centres(tmp_path, saved) -> None:
    charge_collection_strip(
        tmp_path, 7, [-3e-15, 0.0, 2e-15], 300, 6, 50, electrode_indices=[5, 3, 1]
    )
    _check_files(tmp_path, ["charge_per_electrode_7"])
    (axis,) = saved["charge_per_electrode_7"].axes
    (points,) = axis.lines
    assert list(points.get_xdata()) == [275, 75]
    assert list(points.get_ydata()) == pytest.approx([-3, 2])
    assert axis.get_xlim() == (0, 300)


def test_large_layout_draws_only_nine_active_electrodes(tmp_path, monkeypatch) -> None:
    nx, ny = 386, 1535
    total = nx * ny
    indices = np.linspace(0, total - 1, 9, dtype=int)
    charge = np.arange(1, 10) * 1e-15
    waveforms = charge[:, None] * np.array([0, 1e9, 2e9, 0])
    drawn = []

    def close(figure, folder, name, *suffixes):
        # the memory of rendering a picture does not grow with the device
        drawn.append(figures.file_name(name, *suffixes))
        plt.close(figure)

    monkeypatch.setattr(figures, "save", close)
    tracemalloc.start()
    try:
        cells = pixel_map(charge, *_geometry(nx, ny), electrode_indices=indices)
        _, pixel_peak = tracemalloc.get_traced_memory()
        tracemalloc.reset_peak()
        draw_currents(
            tmp_path,
            7,
            0.0,
            5e-12,
            waveforms,
            waveforms,
            np.zeros_like(waveforms),
            electrode_indices=indices,
            n_electrodes=total,
        )
        _, current_peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert pixel_peak < 2 * 1024**2
    # nine matplotlib figures take under 3 MB; one dense part of the whole
    # array, 592 510 rows of 4 bins, would take 19 MB
    assert current_peak < 8 * 1024**2
    for (x_low, _, y_low, _, value), index, given in zip(
        cells, indices, charge, strict=True
    ):
        ix, iy = divmod(int(index), ny)
        assert (x_low, y_low) == (ix * 50, iy * 50)
        assert value == pytest.approx(given / 1e-15)
    assert drawn == [f"current_7_electrode_{index + 1}" for index in indices]

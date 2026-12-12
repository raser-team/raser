"""Sparse electrode mapping and ROOT plot outputs."""

import tracemalloc
from pathlib import Path

import numpy as np
import pytest
import ROOT

from raser.core.current.draw import (
    charge_collection_pixel,
    charge_collection_strip,
    draw_currents,
    pixel_cells,
    pixel_histogram,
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
        pixel_histogram(charge, *_geometry(2, 3), electrode_indices=indices)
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
    signatures = {".pdf": b"%PDF-", ".png": b"\x89PNG\r\n\x1a\n", ".root": b"root"}
    files = sorted(folder.iterdir())
    assert [file.name for file in files] == sorted(
        stem + suffix for stem in stems for suffix in signatures
    )
    for file in files:
        signature = signatures[file.suffix]
        with file.open("rb") as stream:
            assert stream.read(len(signature)) == signature
        assert file.stat().st_size > len(signature)


@pytest.mark.root
def test_dense_and_sparse_root_histograms_and_current_filenames_agree(tmp_path) -> None:
    indices = np.array([71, 4, 0, 19])
    dense_charge = np.zeros(72)
    dense_charge[indices] = [-2e-15, 6e-15, 3e-15, 0]
    dense_histogram = pixel_histogram(dense_charge, *_geometry(8, 9))
    dense_histogram.SetDirectory(0)
    sparse_histogram = pixel_histogram(
        dense_charge[indices], *_geometry(8, 9), electrode_indices=indices
    )
    sparse_histogram.SetDirectory(0)
    assert dense_histogram.GetNcells() == sparse_histogram.GetNcells() == 110
    assert dense_histogram.GetEntries() == sparse_histogram.GetEntries() == 72
    assert [sparse_histogram.GetBinContent(i) for i in range(110)] == [
        dense_histogram.GetBinContent(i) for i in range(110)
    ]
    assert sparse_histogram.Integral() == pytest.approx(7)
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


@pytest.mark.root
@pytest.mark.parametrize(
    ("index", "total", "stem"),
    [(0, 1, "current_7"), (71, 72, "current_7_electrode_72")],
)
def test_current_filename_uses_total_device_size_even_for_gain_only(
    tmp_path, index, total, stem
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
    with ROOT.TFile.Open(str(tmp_path / f"{stem}.root")) as root_file:
        canvas = root_file.Get(root_file.GetListOfKeys().At(0).GetName())
        waveform = canvas.GetPrimitive(f"gain_charge-{index + 1}")
        assert waveform.GetBinContent(2) == pytest.approx(1.0)


@pytest.mark.root
def test_sparse_strip_charge_uses_the_original_strip_centres(tmp_path) -> None:
    charge_collection_strip(
        tmp_path, 7, [-3e-15, 0.0, 2e-15], 300, 6, 50, electrode_indices=[5, 3, 1]
    )
    _check_files(tmp_path, ["charge_per_electrode_7"])
    with ROOT.TFile.Open(str(tmp_path / "charge_per_electrode_7.root")) as root_file:
        canvas = root_file.Get(root_file.GetListOfKeys().At(0).GetName())
        graph = next(
            obj for obj in canvas.GetListOfPrimitives() if isinstance(obj, ROOT.TGraph)
        )
        assert graph.GetN() == 2
        assert [graph.GetPointX(i) for i in range(2)] == [275, 75]
        assert [graph.GetPointY(i) for i in range(2)] == pytest.approx([-3, 2])


@pytest.mark.root
def test_large_layout_draws_only_nine_active_electrodes(tmp_path) -> None:
    nx, ny = 386, 1535
    total = nx * ny
    indices = np.linspace(0, total - 1, 9, dtype=int)
    charge = np.arange(1, 10) * 1e-15
    waveforms = charge[:, None] * np.array([0, 1e9, 2e9, 0])
    tracemalloc.start()
    try:
        histogram = pixel_histogram(
            charge, *_geometry(nx, ny), electrode_indices=indices
        )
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
    assert max(pixel_peak, current_peak) < 2 * 1024**2
    for index, value in zip(indices, charge, strict=True):
        ix, iy = divmod(int(index), ny)
        assert histogram.GetBinContent(ix + 1, iy + 1) == pytest.approx(value / 1e-15)
    assert histogram.Integral() == pytest.approx(45)
    _check_files(tmp_path, [f"current_7_electrode_{index + 1}" for index in indices])

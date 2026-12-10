import pickle
from pathlib import Path

import numpy as np
import pytest

from raser.core.field.devsim_field import DevsimField


def _field(tmp_path: Path, points, values) -> DevsimField:
    field = object.__new__(DevsimField)
    field.axes = ("x", "z")
    field.read_out_contact = []
    path = tmp_path / "potential.pkl"
    path.write_bytes(
        pickle.dumps(
            dict(
                points=np.array(points) * 1e-4, values=values, metadata={"dimension": 2}
            )
        )
    )
    field.set_potential(path)
    return field


def test_triangles_clip_a_segment_and_use_the_field_of_each_piece(
    tmp_path: Path,
) -> None:
    # Both triangles share the vertical edge; potentials are affine within each.
    field = _field(tmp_path, [(0, 0), (0, 1), (-2, 0.5), (3, 0.5)], [0, 1, 2.5, 6.5])
    start, end = (-3, 0, 0.5), (4, 0, 0.5)
    segments = np.array([(a, b, *e) for a, b, e in field.field_segments(start, end)])
    assert segments == pytest.approx(
        np.array([[1 / 7, 3 / 7, 1e4, 0, -1e4], [3 / 7, 6 / 7, -2e4, 0, -1e4]])
    )
    reverse = np.array(
        [(1 - b, 1 - a, *e) for a, b, e in field.field_segments(end, start)]
    )
    assert reverse[::-1] == pytest.approx(segments)


def test_periodic_segment_keeps_each_side_of_a_pitch_boundary(tmp_path: Path) -> None:
    field = _field(
        tmp_path,
        [(x, z) for x in (0, 5, 10) for z in (0, 2)],
        [0, 0, 5, 5, 15, 15],
    )
    field.read_out_contact = [{"name": "strip"}]
    field.bounds = {"x": (0, 20)}
    field.pitch = {"x": 10}
    field.electrode_counts = {"x": 2}

    pieces = list(field.field_segments((9.9, 0, 1), (10.1, 0, 1)))
    assert np.array([(a, b, *e) for a, b, e in pieces]) == pytest.approx(
        np.array([[0, 0.5, -2e4, 0, 0], [0.5, 1, -1e4, 0, 0]])
    )

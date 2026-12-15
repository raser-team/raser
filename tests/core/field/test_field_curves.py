import csv
import struct

from raser.core.field.devsim_draw import draw_cv
from raser.core.field.devsim_draw import draw_iv


def _rows(file):
    with open(file, newline="", encoding="utf-8") as stream:
        return list(csv.reader(stream))


def _bits(value):
    return struct.pack("<d", value)


def test_iv_file_keeps_every_point_in_sweep_order_to_the_last_bit(tmp_path):
    # a forward sweep that turns back, a 0 V point far below the rest (left
    # out of the figure) and currents that print with 17 digits
    V = [0.0, -50.0, -100.0, -75.0]
    I = [-1e-30, -0.1 - 0.2, -2.0 / 3.0 * 1e-9, -1.2345678901234567e-10]  # noqa: E741

    draw_iv(V, I, str(tmp_path))

    header, *body = _rows(tmp_path / "iv.csv")
    assert header == ["voltage_V", "current_A"]
    assert [_bits(float(v)) for v, _ in body] == [_bits(v) for v in V]
    assert [_bits(float(i)) for _, i in body] == [_bits(i) for i in I]
    assert not (tmp_path / "cv.csv").exists()


def test_cv_column_names_the_unit_of_the_capacitance(tmp_path):
    V = [0.0, -10.0, -20.0]
    C = [3.0, 1.0 / 3.0, 0.1 + 0.2]
    for power, column in [(0, "capacitance_pF"), (1, "capacitance_pF_per_cm"), (2, "capacitance_pF_per_cm2")]:
        folder = tmp_path / str(power)
        folder.mkdir()

        draw_cv(V, C, str(folder), per_cm_power=power)

        header, *body = _rows(folder / "cv.csv")
        assert header == ["voltage_V", column]
        assert [(_bits(float(v)), _bits(float(c))) for v, c in body] == [(_bits(v), _bits(c)) for v, c in zip(V, C)]

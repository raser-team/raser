import numpy as np

from raser.core.digitizer import draw


def _figure(monkeypatch, tmp_path, codes, names, bits):
    """Return the name and the ``adc_code`` figure drawn from ``codes``."""
    captured = []
    monkeypatch.setattr(
        draw.figures,
        "save",
        lambda figure, folder, name, *suffixes: captured.append((name, figure)),
    )
    draw.draw_adc_code(tmp_path, codes, names, bits)
    return captured[0]


def test_skewed_code_counts_stay_on_a_linear_axis(monkeypatch, tmp_path):
    # code 1 is hit 60 times, code 2 once: the count axis is linear all the same
    codes = np.array([1] * 60 + [2])
    _, figure = _figure(monkeypatch, tmp_path, [codes], ["CH1"], 2)
    assert figure.axes[0].get_yscale() == "linear"


def test_flat_code_counts_give_linear_axis(monkeypatch, tmp_path):
    codes = np.array([0, 1, 2, 3, 1, 2])
    _, figure = _figure(monkeypatch, tmp_path, [codes], ["CH1"], 2)
    assert figure.axes[0].get_yscale() == "linear"


def test_every_channel_has_its_panel_named_after_it(monkeypatch, tmp_path):
    # channel 1 sits on code 1, channel 2 on code 3, channel 3 on code 0
    codes = [np.full(5, 1), np.full(7, 3), np.full(2, 0)]
    name, figure = _figure(monkeypatch, tmp_path, codes, ["CH1", "CH2", "CH3"], 2)
    assert name == "adc_code"
    assert [axis.get_title() for axis in figure.axes] == ["CH1", "CH2", "CH3"]
    for axis, code, count in zip(figure.axes, (1, 3, 0), (5, 7, 2)):
        assert axis.get_xlabel() == "ADC code"
        assert axis.get_ylabel() == "Samples"
        heights = [patch.get_height() for patch in axis.patches]
        # one bin per code of the 2 bits, the samples of the channel in its own
        assert len(heights) == 4
        assert heights[code] == count and sum(heights) == count


def test_more_channels_than_a_row_holds_wrap_and_leave_no_empty_frame(
    monkeypatch, tmp_path
):
    codes = [np.array([0, 1])] * 5
    _, figure = _figure(
        monkeypatch, tmp_path, codes, [f"CH{k}" for k in range(1, 6)], 2
    )
    shown = [axis for axis in figure.axes if axis.get_visible()]
    assert [axis.get_title() for axis in shown] == ["CH1", "CH2", "CH3", "CH4", "CH5"]
    assert len(figure.axes) == 2 * draw.ADC_CODE_COLUMNS

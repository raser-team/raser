import numpy as np

from raser.core.trigger import draw


def _scale(monkeypatch, tmp_path, recorded_V, discarded_V):
    """Return the y-axis scale of a one-panel ``trigger_amplitude`` figure."""
    captured = []
    monkeypatch.setattr(
        draw.figures,
        "save",
        lambda figure, folder, name, *suffixes: captured.append(figure),
    )
    draw.draw_trigger_amplitude(tmp_path, [("channel", recorded_V, discarded_V, 0.0)])
    return captured[0].axes[0].get_yscale()


def test_skewed_amplitude_counts_stay_on_a_linear_axis(monkeypatch, tmp_path):
    # 60 events in one bin and a single event in another: still a linear axis
    recorded = np.array([-1.0] * 60 + [-0.5])
    assert _scale(monkeypatch, tmp_path, recorded, np.array([])) == "linear"


def test_flat_amplitude_counts_give_linear_axis(monkeypatch, tmp_path):
    recorded = np.array([-1.0, -1.0, -0.5, -0.5])
    discarded = np.array([-0.2, -0.2])
    assert _scale(monkeypatch, tmp_path, recorded, discarded) == "linear"


def _legend(monkeypatch, tmp_path, level_V):
    """Return the legend labels of a one-panel ``trigger_amplitude`` figure."""
    captured = []
    monkeypatch.setattr(
        draw.figures,
        "save",
        lambda figure, folder, name, *suffixes: captured.append(figure),
    )
    recorded = np.array([0.020, 0.030])
    discarded = np.array([0.008, 0.009])
    draw.draw_trigger_amplitude(tmp_path, [("CH1", recorded, discarded, level_V)])
    return [text.get_text() for text in captured[0].axes[0].get_legend().get_texts()]


def test_the_legend_states_the_trigger_level(monkeypatch, tmp_path):
    # a level set from the noise is drawn with its value, never a bare line
    assert "level 13 mV" in _legend(monkeypatch, tmp_path, 0.013)


def test_the_levels_of_several_jobs_give_their_band(monkeypatch, tmp_path):
    labels = _legend(monkeypatch, tmp_path, [0.0129, 0.0133, 0.0131])
    assert "level 12.9 to 13.3 mV" in labels


def test_equal_levels_of_several_jobs_give_one_line(monkeypatch, tmp_path):
    assert "level 13 mV" in _legend(monkeypatch, tmp_path, [0.013, 0.013])

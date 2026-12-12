from pathlib import Path

from raser.core.field import devsim_draw


def test_draw_profile_fills_the_undepleted_intervals_only_when_given(
    tmp_path: Path, monkeypatch
) -> None:
    seen = []

    def save(figure, folder, name, *suffixes):
        seen.append([
            (patch.get_x(), patch.get_width(), patch.get_label())
            for patch in figure.axes[0].patches
        ])

    monkeypatch.setattr(devsim_draw.figures, "save", save)
    x = [0.0, 1.0]
    curves = [([1.0, 2.0], "black", None)]

    devsim_draw.draw_profile(
        x, curves, "E", str(tmp_path), "field", undepleted=((10.0, 20.0),)
    )
    devsim_draw.draw_profile(x, curves, "E", str(tmp_path), "field")

    assert seen == [[(10.0, 10.0, "Undepleted")], []]

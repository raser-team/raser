import numpy as np
import pytest

from raser.core.analysis.drift_losses import losses_by_depth
from raser.core.analysis.drift_losses import merged_losses
from raser.core.current.drift_steps import DriftSteps


def _record(clusters):
    """A record of (carriers, gain, z of the points, carriers at the end of each step)."""
    paths = [np.column_stack([np.zeros(len(z)), np.zeros(len(z)), z, np.arange(len(z)) * 1.0e-10]) for _, _, z, _ in clusters]
    return DriftSteps(
        "trapping",
        "deterministic",
        np.zeros(len(clusters), dtype="int64"),
        np.array([carriers for carriers, *_ in clusters], dtype="float64"),
        np.array([gain for _, gain, *_ in clusters], dtype=bool),
        ["electrode"] * len(clusters),
        np.array([len(z) for _, _, z, _ in clusters], dtype="int64"),
        np.concatenate(paths) if paths else np.empty((0, 4)),
        np.concatenate([np.asarray(end, dtype="float64") for *_, end in clusters]) if clusters else np.empty(0),
    )


# Deliberate change: the first step of a cluster started from the last step
# end of the cluster before it; the depth taken at the start of the step
# instead of its middle; electrons and holes, or gain and primary, summed in
# one group.
def test_each_step_loses_what_it_started_with_less_what_it_ended_with_at_its_middle() -> None:
    record = _record(
        [
            (-10.0, False, [45.0, 35.0, 25.0], [-8.0, -5.0]),  # loses 2 at z 40, 3 at z 30
            (-4.0, False, [5.0], []),  # stopped where it set off
            (10.0, False, [5.0, 15.0, 25.0, 35.0], [9.0, 9.0, 6.0]),  # loses 1 at 10, 0 at 20, 3 at 30
            (6.0, True, [45.0, 55.0], [2.0]),  # loses 4 at 50: beyond the last edge
            (-6.0, True, [45.0, 35.0], [-5.0]),  # loses 1 at 40
        ]
    )
    edges = np.array([0.0, 12.5, 25.0, 37.5, 48.0])

    found = losses_by_depth(record, edges)

    assert list(found) == ["electron", "hole", "gain_electron", "gain_hole"]
    assert {key: found["electron"][key] for key in ("clusters", "set_off", "lost", "lost_outside")} == {
        "clusters": 2, "set_off": 14.0, "lost": 5.0, "lost_outside": 0.0,
    }
    assert found["electron"]["profile"].tolist() == [0.0, 0.0, 3.0, 2.0]
    assert found["hole"]["profile"].tolist() == [1.0, 0.0, 3.0, 0.0]
    assert (found["hole"]["set_off"], found["hole"]["lost"]) == (10.0, 4.0)
    assert found["gain_electron"]["profile"].tolist() == [0.0, 0.0, 0.0, 1.0]
    assert (found["gain_hole"]["lost"], found["gain_hole"]["lost_outside"]) == (4.0, 4.0)
    assert found["gain_hole"]["profile"].tolist() == [0.0, 0.0, 0.0, 0.0]
    # what a group lost is what set off less what was left at the stops
    assert found["hole"]["lost"] == 10.0 - 6.0
    for group in found.values():
        assert group["profile"].sum() == pytest.approx(group["lost"] - group["lost_outside"], abs=1e-12)


def test_a_record_without_clusters_has_no_group_and_the_edges_must_rise() -> None:
    assert losses_by_depth(_record([]), [0.0, 50.0]) == {}
    with pytest.raises(ValueError, match="edges must be a rising array"):
        losses_by_depth(_record([]), [50.0, 0.0])


# Deliberate change: the second job replacing the first instead of adding to it.
def test_the_jobs_of_a_point_add_up_group_by_group() -> None:
    edges = np.array([0.0, 25.0, 50.0])
    first = losses_by_depth(_record([(-10.0, False, [45.0, 35.0], [-8.0])]), edges)
    second = losses_by_depth(
        _record([(-10.0, False, [15.0, 5.0], [-9.0]), (4.0, False, [5.0, 15.0], [3.0])]), edges
    )

    merged = merged_losses([first, second])

    assert list(merged) == ["electron", "hole"]
    assert merged["electron"]["profile"].tolist() == [1.0, 2.0]
    assert (merged["electron"]["clusters"], merged["electron"]["set_off"], merged["electron"]["lost"]) == (2, 20.0, 3.0)
    assert merged["hole"]["profile"].tolist() == [1.0, 0.0]
    # and the parts are left as they were
    assert first["electron"]["profile"].tolist() == [0.0, 2.0]

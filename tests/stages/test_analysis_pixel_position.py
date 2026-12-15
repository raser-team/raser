import hashlib
import json

import h5py
import numpy as np
import pytest

from raser.core.analysis.resolution import core_width
from raser.core.current.currents import EventCurrents
from raser.core.current.currents import append_currents
from raser.core.deposit.deposits import Deposits
from raser.core.deposit.deposits import EventDeposits
from raser.core.deposit.deposits import write_deposits
from raser.core.device.build_device import device_json
from raser.core.reconstruction.event_table import EventTable
from raser.core.reconstruction.event_table import cluster
from raser.core.reconstruction.event_table import write_event_table
from raser.core.reconstruction.pixel_clusters import pixel_cluster_columns
from raser.core.analysis import plots
from raser.stages.analysis import point_tables
from raser.stages.analysis import write_pixel_position
from raser.stages.analysis import write_point

E = 1.602176634e-19
THRESHOLD = 3.0e-3
AMPLITUDE_THRESHOLD = 5.0e-3
# SCIPP-DJ-LGAD-3x3-pixel: 3 x 3 pixels of 20 um in 58 um, the array from -1 um
N = 3
PITCH_UM = 20.0
FIRST_UM = -1.0
FIGURES = ("pixel_residual", "pixel_events", "pixel_response", "pixel_sharing")


def _nodes(folder):
    return {
        name: hashlib.sha1(f"{folder}/{name}".encode()).hexdigest()[:12]
        for name in ("deposit", "current", "reconstruction")
    }


def _slice(folder, nodes, name):
    path = folder / "nodes" / name / nodes[name] / f"{name}.h5"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _node(folder, nodes, name, inputs):
    path = folder / "nodes" / name / nodes[name] / "node.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"inputs": inputs}))


def _events(count, generator):
    """The events of a job, by hand: where each went in [um], the amplitudes
    (events, 9) [V] it left, and what the analysis must find of it.

    An event goes into the pixel (i_x, i_y) and leaves `scale` there; the
    events of the right half of a pixel of the columns 0 and 1 leave the part
    `part` of it on the pixel to the right. Three events are apart from the
    rest: the first leaves nothing above the threshold, the second fires two
    pixels that do not touch, the third went in beyond the array."""
    i_x = np.arange(count) % N
    i_y = (np.arange(count) // N) % N
    u = generator.uniform(0.05, 0.95, count)
    v = generator.uniform(0.05, 0.95, count)
    truth_x = FIRST_UM + (i_x + u) * PITCH_UM
    truth_y = FIRST_UM + (i_y + v) * PITCH_UM
    scale = 20.0e-3 * (1.0 + 0.05 * generator.normal(size=count))
    part = np.where((u > 0.5) & (i_x < N - 1), 0.2 + 0.2 * (u - 0.5), 0.0)
    amplitude = np.zeros((count, N * N))
    rows = np.arange(count)
    amplitude[rows, i_x * N + i_y] = scale * (1.0 - part)
    shared = part > 0
    amplitude[rows[shared], (i_x[shared] + 1) * N + i_y[shared]] = (scale * part)[shared]
    clusters = np.ones(count, dtype="int64")
    cluster_x = FIRST_UM + (i_x + 0.5 + 0.5 * shared) * PITCH_UM
    cluster_y = FIRST_UM + (i_y + 0.5) * PITCH_UM
    # nothing above the threshold
    amplitude[0] = 0.0
    amplitude[0, 4] = 1.0e-3
    clusters[0] = 0
    # the corners (0, 0) and (2, 2) do not touch: two clusters
    amplitude[1] = 0.0
    amplitude[1, 0] = amplitude[1, 8] = 12.0e-3
    clusters[1] = 2
    # beyond the last pixel in x; its pixel (2, i_y) still fired
    truth_x[2] = FIRST_UM + N * PITCH_UM + 0.5
    # deposit.h5 keeps the places in single precision
    truth_x = truth_x.astype("float32").astype("float64")
    truth_y = truth_y.astype("float32").astype("float64")
    one = clusters == 1
    return {
        "truth_x": truth_x,
        "truth_y": truth_y,
        "amplitude": amplitude,
        "clusters": clusters,
        "residual_x": (cluster_x - truth_x)[one],
        "residual_y": (cluster_y - truth_y)[one],
        "i_x": i_x,
        "i_y": i_y,
        "scale": scale,
        "part": part,
        "one": one,
    }


def _job(folder, definition, events, hits_declared=False, shift_um=0.0):
    """A job of the device `definition` with the events of `_events`: its
    deposits one step each, its currents, its node records and its table.

    hits_declared : the table carries the columns of the 2D clusters, as that
        of an experiment that declares its hits does; their cluster_x is
        `shift_um` off what the pixels give, to tell them from recomputed ones
    """
    folder.mkdir(parents=True, exist_ok=True)
    nodes = _nodes(folder)
    count = len(events["truth_x"])
    deposits = [
        EventDeposits(
            number, ["Device"], [events["truth_x"][number]], [events["truth_y"][number]], [0.0], [0.0], [0.1], pairs=[100.0]
        )
        for number in range(count)
    ]
    write_deposits(str(_slice(folder, nodes, "deposit")), Deposits(count, {}, "any", None, deposits))
    _node(folder, nodes, "deposit", {"components": {"device": definition}})
    _node(folder, nodes, "current", {"upstream": {"deposit": nodes["deposit"], "field": "0" * 12}})
    for number in range(count):
        append_currents(
            _slice(folder, nodes, "current"),
            ["top"],
            1.0e-11,
            EventCurrents(number, 0.0, np.zeros((1, 2)), np.array([-900 * E]), 1000.0, sensitive_pairs=1000.0),
        )
    amplitude = events["amplitude"]
    width = amplitude.shape[1]
    above = amplitude >= THRESHOLD
    arrival = 1.0e-9 + np.random.default_rng(count).normal(0.0, 20.0e-12, count)
    line = [cluster(amplitude[k], THRESHOLD, AMPLITUDE_THRESHOLD) for k in range(count)]
    columns = {
        "event": np.arange(count),
        "selected": np.array([size > 0 for size, _, _ in line]),
        "cluster_size": np.array([size for size, _, _ in line]),
        "cluster_center": np.array([centre for _, centre, _ in line]),
        "cluster_seed": np.array([seed for _, _, seed in line]),
        "traced": np.ones((count, width), dtype=bool),
        "baseline": np.zeros((count, width)),
        "noise": np.zeros((count, width)),
        "amplitude": amplitude,
        "above": above,
        "area": np.where(above, amplitude * 1.0e-9, np.nan),
        "ToT": np.where(above, 10.0e-9, np.nan),
        "ToA": np.repeat(arrival[:, None], width, axis=1),
        "CoG": np.repeat(arrival[:, None], width, axis=1),
        "CFD": np.repeat(arrival[:, None, None], width, axis=1),
    }
    if hits_declared:
        found = pixel_cluster_columns(
            above.reshape(count, N, N),
            amplitude.reshape(count, N, N),
            AMPLITUDE_THRESHOLD,
            PITCH_UM,
            PITCH_UM,
            FIRST_UM,
            FIRST_UM,
        )
        found["cluster_x"] = found["cluster_x"] + shift_um
        columns.update(found)
        columns["selected"] = found["clusters"] == 1
    table = EventTable(
        [f"top{k + 1}" for k in range(width)] if width > 1 else ["top"],
        THRESHOLD,
        AMPLITUDE_THRESHOLD,
        (0.5,),
        ["rising"] * width,
        columns,
    )
    write_event_table(_slice(folder, nodes, "reconstruction"), table)
    return folder, nodes


def _maps(monkeypatch):
    """Note what every pixel map is drawn of, and draw it."""
    drawn = {}
    original = plots.draw_pixel_map

    def noted(values, edges, quantity, name, folder):
        drawn[name] = (np.array(values), edges, quantity)
        return original(values, edges, quantity, name, folder)

    monkeypatch.setattr(plots, "draw_pixel_map", noted)
    return drawn


def _by_pixel(events, values, kept):
    total = np.zeros((N, N))
    count = np.zeros((N, N))
    for k in np.flatnonzero(kept):
        total[events["i_x"][k], events["i_y"][k]] += values[k]
        count[events["i_x"][k], events["i_y"][k]] += 1
    return count, total / count


# Deliberate change: the truth of y read from the x of the deposits; the
# residual taken as truth - cluster; the events with two clusters or with
# none let into the residuals; the maps filled by the seed pixel of the
# cluster instead of the pixel the particle went into.
@pytest.mark.root
def test_a_pixel_point_gives_its_residuals_and_its_maps_through_the_point_entry(tmp_path, monkeypatch) -> None:
    events = _events(90, np.random.default_rng(11))
    job = _job(tmp_path / "seed_1", device_json("SCIPP-DJ-LGAD-3x3-pixel"), events)
    drawn = _maps(monkeypatch)

    error = write_point([job], tmp_path / "out")

    assert error is None
    result = json.loads((tmp_path / "out" / "result.json").read_text())
    entry = result["spatial_resolution"]
    assert (entry["events"], entry["one_cluster"], entry["no_cluster"], entry["several_clusters"]) == (90, 88, 1, 1)
    # the table selected every event that fired, the one with two clusters too
    assert entry["selected"] == 89
    assert entry["outside_array"] == 1
    # (the fit of `core_width` stops at its own tolerance: residuals equal
    # to 1e-14 um give widths equal to 1e-7 um)
    # the residuals are the hand-made ones: the centre of the pixel, or the
    # border to the right neighbour of a shared event, less where it went in
    for axis in ("x", "y"):
        expected = core_width(events[f"residual_{axis}"])
        assert entry[axis]["events"] == 88
        assert entry[axis]["sigma"] == pytest.approx(expected["sigma"], rel=1e-6, abs=0)
        assert entry[axis]["mean"] == pytest.approx(expected["mean"], rel=0, abs=1e-5)
    # y is never shared: its residual is uniform over a pixel, 20 / sqrt(12) um;
    # x is pulled to the border in the right half, which narrows it
    assert np.std(events["residual_y"]) == pytest.approx(PITCH_UM * 0.9 / np.sqrt(12), rel=0.1)
    assert entry["x"]["sigma68"] < entry["y"]["sigma68"]
    # an event is shared by the part it left on the neighbour
    assert entry["sharing"]["events"] == 88
    assert entry["sharing"]["mean"] == pytest.approx(np.mean(events["part"][events["one"]]), rel=1e-12, abs=0)

    inside = np.ones(90, dtype=bool)
    inside[2] = False
    recorded, _ = _by_pixel(events, np.zeros(90), inside)
    assert np.array_equal(drawn["pixel_events"][0], recorded)
    kept = events["one"] & inside
    _, response = _by_pixel(events, events["scale"], kept)
    assert np.allclose(drawn["pixel_response"][0], response, rtol=1e-12, atol=0)
    assert drawn["pixel_response"][2] == ("Mean cluster amplitude", "mV")
    _, sharing = _by_pixel(events, events["part"], kept)
    assert np.allclose(drawn["pixel_sharing"][0], sharing, rtol=1e-12, atol=1e-15)
    # the last column has no neighbour to its right: nothing is shared there
    assert np.all(drawn["pixel_sharing"][0][N - 1] == 0.0)
    assert np.all(drawn["pixel_sharing"][0][: N - 1] > 0.0)
    assert np.allclose(drawn["pixel_events"][1][0], FIRST_UM + PITCH_UM * np.arange(N + 1))
    for name in FIGURES:
        for suffix in ("png", "pdf"):
            assert (tmp_path / "out" / "plots" / f"{name}.{suffix}").is_file()
    # the timing and the energy resolution of the same entry are still there
    # (20 ps of jitter was put on every time of the table)
    assert result["timing"]["times"]["CFD50"]["sigma"] == pytest.approx(20.0e-12, rel=0.3, abs=0)
    assert result["energy_resolution"]["amplitude"]["events"] == result["timing"]["selected"]


# Deliberate change: the clusters always recomputed from `above`, so the
# columns a hits-declaring reconstruction wrote are not the ones analysed.
def test_the_clusters_a_table_carries_are_the_ones_analysed(tmp_path) -> None:
    events = _events(90, np.random.default_rng(11))
    definition = device_json("SCIPP-DJ-LGAD-3x3-pixel")
    results: dict[str, dict] = {}
    for name, declared in (("made", False), ("carried", True)):
        job = _job(tmp_path / name, definition, events, hits_declared=declared, shift_um=3.0)
        tables = point_tables([job])
        results[name] = {}
        write_pixel_position(results[name], tables, tmp_path / name / "plots")

    made = results["made"]["spatial_resolution"]
    carried = results["carried"]["spatial_resolution"]
    assert made["x"]["mean"] == pytest.approx(core_width(events["residual_x"])["mean"], rel=0, abs=1e-5)
    assert carried["x"]["mean"] == pytest.approx(made["x"]["mean"] + 3.0, rel=0, abs=1e-5)
    assert carried["y"] == made["y"]
    assert carried["sharing"] == made["sharing"]


# Deliberate change: the check on the kind of device dropped, so a strip or
# a resistive layer is analysed as an array of pixels.
@pytest.mark.parametrize(
    ("name", "width"),
    [("SCIPP-DJ-LGAD-3-strip", 3), ("LBNL-SiC-AC-LGAD", 4), ("HPK-Si-PiN", 1)],
)
def test_a_device_not_read_out_pixel_by_pixel_gets_no_pixel_position(tmp_path, name, width) -> None:
    events = _events(30, np.random.default_rng(5))
    events["amplitude"] = events["amplitude"][:, :width]
    job = _job(tmp_path / "seed_1", device_json(name), events)
    tables = point_tables([job])
    result: dict[str, dict] = {}

    write_pixel_position(result, tables, tmp_path / "plots")

    assert result == {}
    assert not (tmp_path / "plots").exists()


# Deliberate change: the 20-event limit of the core width let through as an
# exception, so a short point loses its whole result.
def test_a_short_pixel_point_writes_its_counts_and_why_it_has_no_width(tmp_path) -> None:
    events = _events(12, np.random.default_rng(2))
    job = _job(tmp_path / "seed_1", device_json("SCIPP-DJ-LGAD-3x3-pixel"), events)
    tables = point_tables([job])
    result: dict[str, dict] = {}

    write_pixel_position(result, tables, tmp_path / "plots")

    entry = result["spatial_resolution"]
    assert (entry["events"], entry["one_cluster"]) == (12, 10)
    assert entry["x"] == {"events": 10, "error": "10 values, fewer than 20"}
    assert entry["sharing"]["events"] == 10
    assert (tmp_path / "plots" / "pixel_residual.png").is_file()


# Deliberate change: the events with one cluster measured whether the table
# selected them or not, so the residuals are of other events than the timing.
def test_only_the_events_the_table_selected_are_measured(tmp_path) -> None:
    events = _events(90, np.random.default_rng(11))
    job = _job(tmp_path / "seed_1", device_json("SCIPP-DJ-LGAD-3x3-pixel"), events)
    folder, nodes = job
    path = _slice(folder, nodes, "reconstruction")
    dropped = np.arange(10, 30)
    with h5py.File(path, "r+") as file:
        selected = file["selected"][()]
        assert np.all(selected[dropped])
        selected[dropped] = False
        file["selected"][...] = selected
    result: dict[str, dict] = {}

    write_pixel_position(result, point_tables([job]), tmp_path / "plots")

    entry = result["spatial_resolution"]
    assert (entry["events"], entry["selected"], entry["one_cluster"]) == (90, 69, 68)
    kept = events["one"].copy()
    kept[dropped] = False
    expected = (events["residual_x"])[kept[events["one"]]]
    assert entry["x"]["events"] == 68
    assert entry["x"]["sigma68"] == pytest.approx(core_width(expected)["sigma68"], rel=1e-9, abs=0)
    assert entry["sharing"]["events"] == 68


# Deliberate change: the device taken from the first job only, so a point
# whose jobs were read out with different devices is analysed as the first.
def test_jobs_of_different_devices_are_refused(tmp_path) -> None:
    events = _events(30, np.random.default_rng(5))
    first = _job(tmp_path / "seed_1", device_json("SCIPP-DJ-LGAD-3x3-pixel"), events)
    other = dict(device_json("SCIPP-DJ-LGAD-3x3-pixel"))
    other["p_x"] = 19.0
    second = _job(tmp_path / "seed_2", other, events)

    with pytest.raises(ValueError, match="different detector definitions"):
        write_pixel_position({}, point_tables([first, second]), tmp_path / "plots")


# Deliberate change: the maps drawn without an equal scale, or the residual
# panels on a logarithmic count axis.
def test_the_figures_are_to_scale_and_linear(tmp_path, monkeypatch) -> None:
    saved = {}
    original = plots.figures.save

    def noted(figure, folder, name, *rest):
        saved[name] = [(axis.get_aspect(), axis.get_yscale(), axis.get_xlabel(), axis.get_xlim()) for axis in figure.axes]
        return original(figure, folder, name, *rest)

    monkeypatch.setattr(plots.figures, "save", noted)
    events = _events(90, np.random.default_rng(11))
    job = _job(tmp_path / "seed_1", device_json("SCIPP-DJ-LGAD-3x3-pixel"), events)

    write_pixel_position({}, point_tables([job]), tmp_path / "plots")

    for name in ("pixel_events", "pixel_response", "pixel_sharing"):
        assert saved[name][0][0] in ("equal", 1.0)
        assert saved[name][0][2] == "True x [\u03bcm]"
    x_panel, y_panel = saved["pixel_residual"][:2]
    assert x_panel[1] == y_panel[1] == "linear"
    assert x_panel[3] == y_panel[3]
    assert x_panel[2] == "Cluster x - truth [\u03bcm]"

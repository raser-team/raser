from __future__ import annotations

import json
import math
import os
import sys
from pathlib import Path

import pytest

from raser.lifecycle import nodes


def test_a_whole_float_is_its_int_and_any_other_float_is_kept_to_the_last_bit() -> None:
    assert nodes.node_of({"voltage": 100.0}) == nodes.node_of({"voltage": 100})
    assert nodes.node_of({"x": 0.1 + 0.2}) != nodes.node_of({"x": 0.3})
    assert nodes.node_of({"fano": True}) != nodes.node_of({"fano": 1})
    assert nodes.node_of({"a": 1, "b": 2}) == nodes.node_of({"b": 2, "a": 1})
    assert nodes.node_of({"stages": ["A", "B"]}) != nodes.node_of(
        {"stages": ["B", "A"]}
    )
    with pytest.raises(ValueError, match="not finite"):
        nodes.node_of({"x": float("nan")})


def test_the_parameter_tree_seed_is_transparent_deterministic_and_branches_only_on_read_axes() -> None:
    root_job = nodes.job_seed(1, 0)
    at_100 = nodes.job_seed(1, 0, {"field.voltage": 100})
    at_100_float = nodes.job_seed(1, 0, {"field.voltage": 100.0})

    assert root_job == 1858617835
    assert root_job == nodes.job_seed(1, 0, {})
    assert at_100 == at_100_float
    # Upstream slice with empty axes shares its exact slice_seed regardless of downstream scans.
    assert nodes.slice_seed(1, 0, "deposit", {}) == 925903616
    assert nodes.slice_seed(1, 0, "deposit", {}) == nodes.slice_seed(1, 0, "deposit")
    # Branched downstream slices derive independent seeds.
    assert nodes.slice_seed(1, 0, "current", {"field.voltage": 100}) != nodes.slice_seed(
        1, 0, "current", {"field.voltage": 200}
    )
    # Explicit type tag + word length avoids collisions for large/negative ints and rejects bool.
    assert nodes._derive_seed(2**32 + 5, 3, "x") != nodes._derive_seed(5, -(3 * 2**32), "x")
    with pytest.raises(TypeError, match="int or str"):
        nodes._derive_seed(True)


def test_another_axis_job_or_run_seed_draws_an_independent_31bit_seed() -> None:
    seeds = {
        nodes.job_seed(1, 0, {}),
        nodes.job_seed(1, 0, {"field.voltage": 100}),
        nodes.job_seed(1, 0, {"field.voltage": 200}),
        nodes.job_seed(1, 0, {"field.voltage": 100, "deposit.g4setup.source": "bunch"}),
        nodes.job_seed(1, 0, {"field.voltage": 100, "current.plots": 0}),
        nodes.job_seed(1, 1, {"field.voltage": 100}),
        nodes.job_seed(2, 0, {"field.voltage": 100}),
    }

    assert len(seeds) == 7
    assert all(1 <= seed <= 2**31 - 1 for seed in seeds)


def test_the_stages_of_a_job_draw_from_seeds_of_their_own() -> None:
    seeds = {
        nodes.stage_seed(7, "readout"),
        nodes.stage_seed(7, "digitizer"),
        nodes.stage_seed(8, "readout"),
        nodes.slice_seed(7, 0, "readout", {"field.voltage": 100}),
        nodes.slice_seed(7, 0, "digitizer", {"field.voltage": 100}),
        nodes.slice_seed(7, 1, "readout", {"field.voltage": 100}),
        nodes.slice_seed(7, 0, "readout", {"field.voltage": 200}),
    }
    assert len(seeds) == 7
    assert all(1 <= seed <= 2**31 - 1 for seed in seeds)


def test_a_node_takes_its_name_when_it_is_whole_and_keeps_what_the_stage_noted(
    tmp_path: Path,
) -> None:
    inputs = {
        "settings": {"plots": 0},
        "upstream": {"deposit": "aaaaaaaaaaaa"},
        "seed": 3,
    }
    folder = nodes.node_dir(tmp_path, "current", nodes.node_of(inputs))

    assert nodes.found(folder, inputs) is None
    part = nodes.start(folder, "current", inputs, {"code": "abc", "job": {"index": 0}})
    (part / "current.h5").write_text("data")
    record = nodes.read(part)
    record["solved"] = [100.0]  # a key of the stage itself
    (part / "node.json").write_text(json.dumps(record))

    assert not folder.exists() and nodes.read(part)["state"] == "running"
    assert nodes.finish(part, notes={"events": 5}) == folder
    assert not part.exists() and (folder / "current.h5").read_text() == "data"
    record = nodes.found(folder, inputs)
    assert (record["state"], record["notes"], record["solved"]) == (
        "done",
        {"events": 5},
        [100.0],
    )
    assert (record["stage"], record["code"], record["job"]) == (
        "current",
        "abc",
        {"index": 0},
    )
    assert record["inputs"] == inputs and record["fingerprint"] == nodes.fingerprint(
        inputs
    )


def test_what_an_interrupted_writing_left_is_not_in_the_node_written_after_it(
    tmp_path: Path,
) -> None:
    inputs = {"seed": 1}
    folder = nodes.node_dir(tmp_path, "deposit", nodes.node_of(inputs))
    (nodes.start(folder, "deposit", inputs, {}) / "half.h5").write_text("half")

    assert nodes.found(folder, inputs) is None
    held = nodes.lock(folder)
    whole = nodes.finish(nodes.start(folder, "deposit", inputs, {}, held), "ended")
    held.close()

    assert sorted(path.name for path in whole.iterdir()) == ["node.json"]
    assert nodes.read(whole)["state"] == "ended"
    assert sorted(path.name for path in whole.parent.iterdir() if path.is_dir()) == [folder.name]


def test_two_writers_without_a_lock_each_write_a_whole_part_and_the_node_is_the_first_whole_one(
    tmp_path: Path,
) -> None:
    """On a file system that cannot lock, two writers of the same inputs
    interleave: neither removes the part of the other, the first to finish
    names the node, and the second takes it and leaves no part behind."""
    inputs = {"slice": "across", "points": [["a", {}, "0123456789ab"]]}
    folder = nodes.node_dir(tmp_path, "across", nodes.node_of(inputs))
    first = nodes.start(folder, "across", inputs, {})
    (first / "points.json").write_text("[]")
    second = nodes.start(folder, "across", inputs, {})
    assert first != second and (first / "points.json").is_file()
    (second / "points.json").write_text("[]")
    (second / "trend.png").write_bytes(b"second")
    assert nodes.finish(second) == folder
    (first / "trend.png").write_bytes(b"first")

    assert nodes.finish(first) == folder

    assert nodes.found(folder, inputs)["state"] == "done"
    assert sorted(path.name for path in folder.iterdir()) == ["node.json", "points.json", "trend.png"]
    assert (folder / "trend.png").read_bytes() == b"second"
    assert [path.name for path in folder.parent.iterdir()] == [folder.name]


def test_a_node_that_read_other_inputs_under_the_same_name_is_refused(
    tmp_path: Path,
) -> None:
    folder = nodes.node_dir(tmp_path, "deposit", "0123456789ab")
    nodes.finish(nodes.start(folder, "deposit", {"seed": 1}, {}))

    with pytest.raises(
        RuntimeError, match="two fingerprints share the name 0123456789ab"
    ):
        nodes.found(folder, {"seed": 2})


def test_the_commit_of_the_code_is_noted_and_does_not_name_a_node(
    tmp_path: Path,
) -> None:
    inputs = {"seed": 1}
    folder = nodes.node_dir(tmp_path, "deposit", nodes.node_of(inputs))
    nodes.finish(nodes.start(folder, "deposit", inputs, {"code": "old"}))
    record = nodes.found(folder, inputs)

    assert nodes.code_differs(record, "old") is None
    assert "written by old, the code is new now" in nodes.code_differs(record, "new")


def test_a_second_process_does_not_write_a_node_that_is_being_written(
    tmp_path: Path,
) -> None:
    folder = nodes.node_dir(tmp_path, "deposit", "0123456789ab")
    held = nodes.lock(folder)

    with pytest.raises(nodes.Running, match="written by another process"):
        nodes.lock(folder)
    held.close()
    nodes.lock(folder).close()


def test_the_view_of_a_point_links_each_job_to_its_node_and_follows_a_new_one(
    tmp_path: Path,
) -> None:
    experiment = tmp_path / "dev" / "signal"
    first = nodes.finish(nodes.start(nodes.node_dir(experiment, "deposit", "a" * 12), "deposit", {"seed": 1}, {}))
    other = nodes.finish(nodes.start(nodes.node_dir(experiment, "deposit", "b" * 12), "deposit", {"seed": 2}, {}))
    field = nodes.finish(nodes.start(tmp_path / "dev" / "field" / "nodes" / ("c" * 12), "field", {"voltage": 100}, {}))
    view = (
        experiment
        / ".views"
        / ".seed_1.20261210_120000_abcdef"
        / "points"
        / "voltage_100"
    )

    nodes.link(view / "deposit" / "0", first)
    nodes.link(view / "deposit" / "1", first)
    nodes.link(view / "deposit" / "1", other)  # a link that was there follows the new node
    nodes.link(view / "field", field)
    nodes.link(
        view.parent.parent / "points.json", first / "node.json"
    )  # a file in a node

    assert (
        os.readlink(view / "deposit" / "0")
        == "../../../../../nodes/deposit/" + "a" * 12
    )
    assert (
        os.readlink(view / "deposit" / "1")
        == "../../../../../nodes/deposit/" + "b" * 12
    )
    assert os.readlink(view / "field") == "../../../../../field/nodes/" + "c" * 12
    assert (view / "field").resolve() == field.resolve()
    assert (view.parent.parent / "points.json").resolve() == (
        first / "node.json"
    ).resolve()
    with pytest.raises(FileNotFoundError, match="no node to link"):
        nodes.link(view / "deposit" / "2", experiment / "nodes" / "deposit" / "missing")
    (view / "current").mkdir()
    with pytest.raises(FileExistsError, match="holds only links"):
        nodes.link(view / "current", first)


def test_link_refuses_to_write_through_a_stage_link(tmp_path: Path) -> None:
    node = tmp_path / "nodes" / "trigger" / "123456789abc"
    node.mkdir(parents=True)
    stage = tmp_path / "trigger"
    nodes.link(stage, node)
    with pytest.raises(FileExistsError, match="trigger.*symlink"):
        nodes.link(stage / "1", node)
    assert not list(node.iterdir())


def test_standalone_plots_conflict_names_the_drawing_directory(tmp_path: Path) -> None:
    node = tmp_path / "model" / "Si" / "123456789abc"
    (node / "plots").mkdir(parents=True)
    public = node.parent / "plots"
    public.mkdir()
    (public / "notes").write_text("keep")
    with pytest.raises(FileExistsError, match="plots.*drawing"):
        nodes.publish_plots(node, node.parent)
    assert (public / "notes").read_text() == "keep"


def test_file_links_retain_the_previous_directory_link_and_protect_other_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = tmp_path / "nodes" / "a123456789ab"
    second = tmp_path / "nodes" / "b123456789ab"
    for node, name in ((first, "schematic.png"), (second, "impulse_response.png")):
        (node / "plots").mkdir(parents=True)
        (node / "plots" / name).write_text(name)
    public = nodes.publish_plots(first, tmp_path)
    replace = os.replace

    def fail_switch(source, target):
        if target == public:
            raise OSError("interrupted switch")
        replace(source, target)

    with monkeypatch.context() as patched:
        patched.setattr(os, "replace", fail_switch)
        with pytest.raises(OSError, match="interrupted switch"):
            nodes.publish_plot_files(second, tmp_path, ["impulse_response.png"])
    assert public.is_symlink() and public.samefile(first / "plots")
    nodes.publish_plot_files(second, tmp_path, ["impulse_response.png"])
    assert not public.is_symlink()
    assert public.stat().st_mode == (second / "plots").stat().st_mode
    assert (public / "schematic.png").samefile(first / "plots/schematic.png")
    assert (public / "impulse_response.png").samefile(
        second / "plots/impulse_response.png"
    )
    assert not (first / "plots/impulse_response.png").exists()
    (public / "notes").write_text("keep")
    with pytest.raises(FileExistsError, match="plots.*drawing"):
        nodes.publish_plot_files(first, tmp_path, ["schematic.png"])
    assert (public / "notes").read_text() == "keep"


def test_the_table_of_points_holds_the_values_and_the_nodes_of_every_job(
    tmp_path: Path,
) -> None:
    rows = {
        "voltage_100": {
            "values": {"field.voltage": 100.0},
            "nodes": {"field": "c" * 12, "deposit": ["a" * 12, "b" * 12]},
        }
    }

    path = nodes.write_points(tmp_path, rows)

    assert json.loads(path.read_text()) == {
        "voltage_100": {
            "values": {"field.voltage": 100},
            "nodes": {"field": "c" * 12, "deposit": ["a" * 12, "b" * 12]},
        }
    }
    assert (
        '"field.voltage": 100\n' in path.read_text()
    )  # one spelling, as in the fingerprints
    assert [item.name for item in tmp_path.iterdir()] == ["points.json"]


def test_number_text_distinguishes_close_floats_and_keeps_common_spellings() -> None:
    assert nodes.number_text(200) == "200"
    assert nodes.number_text(200.0) == "200"
    assert nodes.number_text(0.05) == "0.05"
    assert nodes.number_text(1e15) == "1e+15"
    assert nodes.number_text(-200) == "-200"
    assert nodes.number_text(0) == "0"
    assert nodes.number_text(-0.0) == "0"
    assert nodes.number_text(1e-4) == "0.0001"
    assert nodes.number_text(1e-5) == "1e-05"
    assert nodes.number_text(1e6) == "1e+06"

    close_pairs = [
        (0.05, 0.05000001),
        (200, 200.0000001),
        (200.0, math.nextafter(200.0, math.inf)),
        (0.05, math.nextafter(0.05, math.inf)),
        (0.3, 0.1 + 0.2),
        (1e15, 1e15 + 1.0),
        (5e-324, 1e-323),
        (10**30, 10**30 + 1),
    ]
    for first, second in close_pairs:
        text_a = nodes.number_text(first)
        text_b = nodes.number_text(second)
        assert text_a != text_b
        if isinstance(first, float) and isinstance(second, float):
            assert float(text_a) == first
            assert float(text_b) == second

    with pytest.raises(ValueError, match="not finite"):
        nodes.number_text(float("nan"))
    with pytest.raises(ValueError, match="not finite"):
        nodes.number_text(float("inf"))
    with pytest.raises(TypeError, match="int or float"):
        nodes.number_text(True)


# Deliberate change: an int written with its own digits although a float equals
# it, or an int that no float equals written through float().
def test_number_text_gives_one_text_to_one_value_across_int_and_float() -> None:
    near = 1.0000000000000001e18  # the float whose value is 1000000000000000128
    assert nodes.number_text(near) == "1.0000000000000001e+18"
    assert nodes.number_text(1000000000000000128) == "1.0000000000000001e+18"
    assert nodes.number_text(1000000000000000100) == "1000000000000000100"
    assert nodes.number_text(-1000000000000000100) == "-1000000000000000100"

    top = sys.float_info.max
    assert nodes.number_text(top) == "1.7976931348623157e+308"
    assert nodes.number_text(nodes.canonical(top)) == "1.7976931348623157e+308"

    values = [0, -0.0, 200, 200.0, -200, 2**53, float(2**53), 2**53 + 1, 10**15, 1e15, 10**23, 1e23,
              1000000000000000100, 1000000000000000128, near, int(top), top, -int(top), -top]  # fmt: skip
    for first in values:
        for second in values:
            assert (nodes.number_text(first) == nodes.number_text(second)) == (first == second), (first, second)


def test_number_text_refuses_an_integer_too_long_for_a_name() -> None:
    assert nodes.number_text(10**199 + 1) == str(10**199 + 1)
    for value in (10**200 + 1, 10**4300, -(10**4300)):
        with pytest.raises(ValueError, match="more than 200 digits"):
            nodes.number_text(value)

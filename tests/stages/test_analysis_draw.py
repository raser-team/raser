"""Normal analysis runs the stage. Redraw reads only saved inputs."""

import csv
import json

import h5py
import matplotlib.pyplot as plt
import numpy as np
import pytest

from raser.cli.raser import main
from raser.core.analysis import plots, resolution
from raser.stages import analysis, stage_commands


def _rows(folder, name):
    with (folder / f"{name}.csv").open(newline="", encoding="utf-8") as file:
        return list(csv.DictReader(file))


def _node(path, level=0.004, deposit="sample"):
    path.mkdir()
    job = {"deposit": deposit, "digitizer.dut": "dut", "digitizer.ref": "ref"}
    record = {
        "node": path.name,
        "stage": "analysis",
        "state": "done",
        "inputs": {"jobs": [list(job.items())]},
    }
    (path / "node.json").write_text(json.dumps(record))
    positions = {}
    for slot in ("dut", "ref"):
        background = int(slot == "dut")
        positions[slot] = {
            "timing": {
                "events": 5,
                "selected": 3,
                "windows": {
                    "S": {
                        "windows": 5,
                        "triggered": 5 - 2 * background,
                        "selected": 3 - background,
                    },
                    "B": {
                        "windows": 5,
                        "triggered": 2 * background,
                        "selected": background,
                    },
                },
                "times": {"CFD70": {"sigma": 21e-12, "sigma_error": 2e-12}},
            },
            "reconstruction": {"amplitude_threshold": 10.0},
        }
    pair = {
        k: {"CFD70": {"events": n, "error": "too few"}}
        for k, n in (("S", 1), ("B", 1), ("S+B", 2))
    }
    result = {
        "positions": positions,
        "trigger_stages": {
            "single_trigger": {"dut": {"events": 7}, "ref": {"events": 6}},
            "trigger": {
                "mode": "coincidence",
                "require": "all",
                "coincidence_window_s": None,
                "level_V": {"dut": [level], "ref": [-0.01]},
            },
        },
        "timing": {
            "dut": {"signal": 1, "noise_only": 1},
            "ref": {"signal": 2, "noise_only": 0},
            "differences": {"dut-ref": pair},
            "event_rates": {
                "positions": {
                    "dut": {"S_hz": 40, "B_hz": 3},
                    "ref": {"S_hz": None, "B_hz": 0.0},
                },
                "coincidence": {"S_hz": 20, "B_hz": 20.25, "noise_and_noise_hz": 0.25},
            },
        },
    }
    (path / "result.json").write_text(json.dumps(result))
    return path


def _events(path):
    # Reversed rows. Same event number in two jobs. The last row is unpaired.
    for slot, jobs, events, truth, times in (
        ("dut", [0, 1, 1], [3, 3, 7], [0, np.nan, 0], [15, 30, 50]),
        ("ref", [1, 0, 0], [3, 3, 7], [0, 0, 0], [11, 18, 44]),
    ):
        with h5py.File(path / f"events.{slot}.h5", "w") as file:
            file["job"] = jobs
            file["event"] = events
            file["truth"] = truth
            file["CFD70"] = np.array(times) * 1e-12
            file["noise_only"] = [True, True, True]


def _triggers(folder):
    record = folder / "node.json"
    meta = json.loads(record.read_text())
    meta["inputs"]["coincidence_fit"] = 2
    record.write_text(json.dumps(meta))
    # Both jobs have an event numbered 3. Only two of the five coincidences
    # were selected on both channels. The fifth was selected on neither.
    recorded = [(0, 3), (0, 7), (1, 3), (1, 7), (1, 8)]
    path = folder / "result.json"
    result = json.loads(path.read_text())
    stages = result["trigger_stages"]
    with h5py.File(folder / "trigger_stages.h5", "w") as file:
        file.attrs.update(
            mode="coincidence", require="all", coincidence_window_s=np.nan
        )
        for key in ("triggered", "coincidence_trigger"):
            file[key] = recorded
            stages[key] = {"events": len(recorded)}
        file["single_trigger/dut"] = recorded + [(0, 1), (0, 2)]
        file["single_trigger/ref"] = recorded + [(1, 1)]
        file["before_trigger"] = recorded + [(0, 1), (0, 2), (1, 1), (1, 4), (1, 5)]
        stages["before_trigger"] = {"events": 10}
    path.write_text(json.dumps(result))


def test_analysis_node_is_not_an_experiment(tmp_path, monkeypatch):
    folder = _node(tmp_path / "node")
    _events(folder)
    _triggers(folder)
    link = tmp_path / "analysis"
    link.symlink_to(folder)
    monkeypatch.setattr(stage_commands, "execute", lambda *a: pytest.fail("upstream"))
    with pytest.raises(SystemExit, match="experiment folder"):
        main(["analysis", str(link)])
    with pytest.raises(SystemExit, match="requires --draw"):
        main(["ana", str(folder), "--plot-dir", str(tmp_path / "out")])
    monkeypatch.chdir(folder)
    with pytest.raises(SystemExit, match="experiment folder"):
        main(["ana"])
    assert not (folder / "fit").exists()


def test_redraw_audits_every_record_without_fitting(tmp_path, monkeypatch):
    folder = _node(tmp_path / "node")
    _events(folder)
    _triggers(folder)
    before = {f: f.read_bytes() for f in folder.iterdir()}
    monkeypatch.setattr(stage_commands, "execute", lambda *a: pytest.fail("upstream"))
    monkeypatch.setattr(plots.figures, "save", lambda fig, *a: plt.close(fig))
    monkeypatch.setattr(
        "raser.core.analysis.pairs.coincidence_width", lambda *a: pytest.fail("fit")
    )
    link = tmp_path / "analysis"
    link.symlink_to(folder)
    for _ in range(2):
        assert main(["analysis", "--draw", str(link)]) == 0
    rows = _rows(folder / "plots", "pair_events")
    assert len(rows) == 5
    assert [
        (r["job"], r["event"], r["class"]) for r in rows if r["both_selected"] == "1"
    ] == [("0", "3", "S"), ("1", "3", "B")]
    assert [r["coincidence"] for r in rows] == ["1"] * 5
    assert rows[-1]["class"] == rows[-1]["CFD70_ps"] == ""
    assert all(r["CFD70_in_fit"] == "" for r in rows)
    np.testing.assert_allclose(
        [float(r["CFD70_ps"]) for r in rows if r["both_selected"] == "1"], [-3, 19]
    )
    assert _rows(folder / "plots", "fit_counts")[0]["error"] == "too few"
    assert {f: f.read_bytes() for f in before} == before
    with h5py.File(folder / "trigger_stages.h5", "r+") as data:
        data["coincidence_trigger"][1] = (1, 5)
    with pytest.raises(ValueError, match="two-channel trigger IDs"):
        main(["analysis", "--draw", str(link)])
    assert _rows(folder / "plots", "pair_events") == rows


@pytest.mark.parametrize("mode", ["coincidence", "oscilloscope"])
def test_audit_checks_trigger_logic_and_individual_record_counts(
    tmp_path, monkeypatch, mode
):
    folder = _node(tmp_path / "node")
    _events(folder)
    _triggers(folder)
    monkeypatch.setattr(plots.figures, "save", lambda fig, *a: plt.close(fig))
    path = folder / "result.json"
    data = json.loads(path.read_text())
    stages = data["trigger_stages"]
    stages["trigger"].update(
        mode=mode, require="any" if mode == "coincidence" else None
    )
    with h5py.File(folder / "trigger_stages.h5", "r+") as file:
        file.attrs["mode"] = mode
        if mode == "coincidence":
            file.attrs["require"] = "any"
        else:
            del file.attrs["require"]
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="recorded"):
        analysis.redraw(folder)
    if mode == "coincidence":
        with h5py.File(folder / "trigger_stages.h5", "r+") as file:
            del file["triggered"]
            file["triggered"] = file["before_trigger"][:8]
        stages["triggered"]["events"] = 8
        path.write_text(json.dumps(data))
        with pytest.raises(ValueError, match="recorded"):
            analysis.redraw(folder)
    for slot, n in (("dut", 7), ("ref", 6)):
        timing = data["positions"][slot]["timing"]
        timing["events"] = 8 if mode == "coincidence" else n
        timing["windows"]["S"]["triggered"] = 5
        timing["windows"]["B"]["triggered"] = timing["events"] - 5
    path.write_text(json.dumps(data))
    out = analysis.redraw(folder)
    rows = _rows(out, "pair_events")
    assert len(rows) == 8
    assert sum(row["coincidence"] == "1" for row in rows) == 5
    assert sum(row["both_selected"] == "1" for row in rows) == 2


def test_failed_window_has_no_trial_width_in_its_csv_row(tmp_path, monkeypatch):
    monkeypatch.setattr(plots.figures, "save", lambda fig, *a: plt.close(fig))
    monkeypatch.setattr(
        "raser.core.analysis.resolution.truncated_gaussian",
        lambda *args: (0.0, 0.1, 0.01, 0.001),
    )
    values = np.linspace(-1, 1, 40)
    fit = resolution.coincidence_width(values)
    widths = {k: {"CFD70": {"events": 20}} for k in ("S", "B")}
    widths["S+B"] = {"CFD70": fit}
    analysis._draw_pair({"CFD70": values}, values < 0, widths, tmp_path)
    first, failed = _rows(tmp_path, "fit_rounds")
    assert first["status"] == "continue" and first["trial_sigma_ps"]
    assert [failed[k] for k in ("round", "S", "B", "trial_sigma_ps")] == [
        "2",
        "0",
        "0",
        "",
    ]
    assert "fewer than" in failed["status"]
    assert _rows(tmp_path, "fit_counts")[0]["sigma_ps"] == ""


def test_fit_mask_for_background_matches_plotted_window_and_rounds(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(plots.figures, "save", lambda fig, *a: plt.close(fig))
    times = np.random.default_rng(815).normal(-150e-12, 65e-12, 580)
    data = {"CFD70": np.r_[times, -150e-12, 1e-9, np.nan]}
    flags = np.arange(len(times) + 3) < len(times)
    fit = resolution.coincidence_width(data["CFD70"])
    assert "error" not in fit
    widths = {k: {"CFD70": {"events": n}} for k, n in (("S", 580), ("B", 2))}
    widths["S+B"] = {"CFD70": fit}
    masks = analysis._draw_pair(data, flags, widths, tmp_path)
    audit = {
        (0, i): ([int(flag), int(not flag), 1, 0], 1) for i, flag in enumerate(flags)
    }
    analysis._write_pair_events(tmp_path, audit, data, masks)
    rows = _rows(tmp_path, "pair_events")
    assert [row["CFD70_in_fit"] for row in rows[-3:]] == ["1", "0", ""]
    assert _rows(tmp_path, "fit_counts")[0]["final_B"] == "1"
    final = _rows(tmp_path, "fit_rounds")[-1]
    assert final["status"] == "converged" and final["B"] == "1"
    assert sum(r["CFD70_in_fit"] == "1" for r in rows) == fit["window_events"]


def test_draw_rejoins_selected_events_without_running_analysis(tmp_path, monkeypatch):
    folder = _node(tmp_path / "node")
    _events(folder)
    link = tmp_path / "analysis"
    link.symlink_to(folder)
    originals = {p: p.read_bytes() for p in folder.iterdir()}
    monkeypatch.setattr(
        stage_commands, "execute", lambda *args: pytest.fail("launched workflow")
    )
    monkeypatch.setattr(
        analysis, "write_point", lambda *args: pytest.fail("recomputed analysis")
    )
    captured = {}
    save = plots.figures.save

    def capture(figure, output, name):
        captured[name] = figure.axes
        return save(figure, output, name)

    monkeypatch.setattr(plots.figures, "save", capture)
    assert main(["analysis", "--draw", str(link)]) == 0
    assert {p: p.read_bytes() for p in originals} == originals
    assert set(captured) == {"pair_time_difference_dut_ref"}
    out = folder / "plots"
    for ext in ("png", "pdf"):
        assert (out / f"pair_time_difference_dut_ref.{ext}").stat().st_size > 0
    axis = captured["pair_time_difference_dut_ref"][0]
    assert axis.figure.get_suptitle() == ""
    assert axis.get_title() == "CFD 70%"
    assert "too few" in axis.texts[0].get_text()
    assert axis.get_ylabel() == "Events"
    assert axis.get_yscale() == "linear"
    assert axis.get_xlabel() == "DUT − reference [ps]"
    rows = _rows(out, "selection")
    assert rows[2]["trigger_mode"] == "coincidence" and rows[2]["require"] == "all"
    assert rows[2]["stage"] == "recorded"
    assert [r["total"] for r in rows] == [
        "10",
        "7",
        "5",
        "3",
        "2",
        "10",
        "6",
        "5",
        "3",
        "2",
    ]
    assert [r["S"] for r in rows] == ["5", "", "3", "2", "1", "5", "", "5", "3", "2"]
    assert [r["B"] for r in rows] == ["5", "", "2", "1", "1", "5", "", "0", "0", "0"]
    dut, ref, pair = _rows(out, "event_rates")
    assert dut["S_Hz"] == "40"
    assert ref["S_Hz"] == "" and float(ref["B_Hz"]) == 0.0
    assert pair["B_Hz"] == "20.25" and pair["noise_and_noise_Hz"] == "0.25"
    resolution = _rows(out, "timing_resolution")[0]
    assert float(resolution["sigma_ps"]) == pytest.approx(21)
    assert float(resolution["sigma_error_ps"]) == pytest.approx(2)
    assert resolution["method"] == "CFD70" and resolution["difference"] == "dut-truth"
    missing = _rows(out, "fit_counts")[0]
    assert missing["difference"] == "dut-ref" and missing["sample"] == "S+B"
    assert missing["error"] == "too few" and missing["final_B"] == ""
    data = json.loads((folder / "result.json").read_text())
    values, signal, widths = analysis._saved_pair(folder, data)
    np.testing.assert_allclose(values["CFD70"] * 1e12, [-3, 19])
    assert signal.tolist() == [True, False]
    assert widths["S+B"]["CFD70"]["events"] == 2


def test_redraw_checks_signal_and_background_in_saved_pair_fit(tmp_path, monkeypatch):
    folder = _node(tmp_path / "node")
    _events(folder)
    axes = []

    def capture(figure, output, name):
        axes.append(figure.axes[0])
        plt.close(figure)

    monkeypatch.setattr(plots.figures, "save", capture)
    path = folder / "result.json"
    result = json.loads(path.read_text())
    pair = result["timing"]["differences"]["dut-ref"]
    # The signal is at the lower edge and the background at the upper edge.
    low, high = 15 * 1e-12 - 18 * 1e-12, 30 * 1e-12 - 11 * 1e-12
    pair["S+B"]["CFD70"] = {
        "events": 2,
        "window": [low, high],
        "window_events": 2,
        "mean": 8e-12,
        "sigma": 4e-12,
        "sigma_error": 1e-12,
        "rounds": 6,
    }
    path.write_text(json.dumps(result))
    out = analysis.redraw(folder)
    row = _rows(out, "fit_counts")[0]
    assert [
        row[k] for k in ("input_S", "input_B", "final_S", "final_B", "final_total")
    ] == ["1", "1", "1", "1", "2"]
    axis = axes[0]
    np.testing.assert_allclose(axis.get_xlim(), [-3, 19])
    np.testing.assert_allclose(axis.lines[0].get_xdata(), [19])
    np.testing.assert_allclose(axis.lines[1].get_xdata()[[0, -1]], [-3, 19])
    assert [sum(p.get_height() for p in bars) for bars in axis.containers] == [1, 1]
    labels = axis.get_legend().get_texts()
    assert all(t.get_fontsize() == 10 for t in labels)
    assert any("S+B" in t.get_text() and "4.0 ± 1.0 ps" in t.get_text() for t in labels)
    pair["S+B"]["CFD70"]["window"] = [low, 0]
    path.write_text(json.dumps(result))
    with pytest.raises(ValueError, match="fit window.*CFD70"):
        analysis.redraw(folder)
    assert _rows(out, "fit_counts") == [row]
    pair["S+B"]["CFD70"]["window_events"] = 1
    path.write_text(json.dumps(result))
    analysis.redraw(folder)
    row = _rows(out, "fit_counts")[0]
    assert row["final_S"] == "1" and row["final_B"] == "0"
    assert len(axes[-1].lines[0].get_xdata()) == 0
    assert "B times" not in [t.get_text() for t in axes[-1].get_legend().get_texts()]


@pytest.mark.parametrize("counts", [{}, {"S": 4}, {"S": 4, "B": 2}, {"S": 6, "B": 1}])
def test_new_node_requires_consistent_single_trigger_counts(tmp_path, counts):
    node = _node(tmp_path / "node")
    record = json.loads((node / "node.json").read_text())
    record["inputs"]["single_trigger_counts"] = 1
    (node / "node.json").write_text(json.dumps(record))
    result = json.loads((node / "result.json").read_text())
    result["trigger_stages"]["single_trigger"]["dut"].update(counts)
    result["trigger_stages"]["single_trigger"]["ref"].update(S=5, B=1)
    (node / "result.json").write_text(json.dumps(result))
    with pytest.raises(ValueError, match="single-trigger.*dut"):
        analysis.redraw(node)


def test_scan_orders_actual_levels_and_uses_only_json(tmp_path):
    scan = tmp_path / "scan"
    scan.mkdir()
    low = _node(scan / "low")
    high = _node(scan / "high", 0.008)
    result = json.loads((low / "result.json").read_text())
    result["trigger_stages"]["single_trigger"]["dut"].update(S=4, B=3)
    result["timing"]["differences"]["dut-ref"]["S+B"]["CFD70"] = {
        "sigma": 50e-12,
        "sigma_error": 4e-12,
        "events": 2,
    }
    (low / "result.json").write_text(json.dumps(result))
    output = tmp_path / "elsewhere"
    args = ["ana", "--draw", str(scan), "--plot-dir", str(output)]
    assert main(args) == 0
    assert {p.name for p in output.iterdir()} == {
        "selection.csv",
        "event_rates.csv",
        "timing_resolution.csv",
    }
    rows = [r for r in _rows(output, "selection") if r["channel"] == "dut"]
    assert [float(r["dut_mV"]) for r in rows if r["stage"] == "recorded"] == [4.0, 8.0]
    assert [
        (r["total"], r["S"], r["B"]) for r in rows if r["stage"] == "single_trigger"
    ] == [
        ("7", "4", "3"),
        ("7", "", ""),
    ]
    assert [(r["total"], r["S"], r["B"]) for r in rows[2:4]] == [
        ("5", "3", "2"),
        ("3", "2", "1"),
    ]
    rates = [r for r in _rows(output, "event_rates") if r["channel"] == "coincidence"]
    assert [rates[0][k] for k in ("S_Hz", "B_Hz", "noise_and_noise_Hz")] == [
        "20",
        "20.25",
        "0.25",
    ]
    first, second = [
        r for r in _rows(output, "timing_resolution") if r["sample"] == "S+B"
    ]
    assert float(first["sigma_ps"]) == pytest.approx(50)
    assert float(first["sigma_error_ps"]) == pytest.approx(4)
    assert second["sigma_ps"] == "" and second["error"] == "too few"
    assert not (low / "plots").exists()
    assert output.is_dir() and not (scan / "plots").exists()
    assert main(args[:3]) == 0
    assert (scan / "plots").is_dir()
    assert main(args[:3]) == 0
    (scan / "duplicate").symlink_to(high)
    with pytest.raises(ValueError, match="distinct"):
        main(args)
    (scan / "duplicate").unlink()
    _node(scan / "other", 0.01, deposit="different")
    with pytest.raises(ValueError, match="different sample"):
        main(args)


def test_repeated_draw_through_a_link_excludes_the_output_not_a_point(tmp_path):
    folder = tmp_path / "scan"
    folder.mkdir()
    _node(folder / "plots")  # A point named like the default output is still a point.
    _node(folder / "high", 0.008)
    link = tmp_path / "link"
    link.symlink_to(folder)
    args = ["analysis", "--draw", str(link), "--plot-dir", str(link / "figures")]
    for _ in range(2):
        assert main(args) == 0
        rows = _rows(folder / "figures", "event_rates")
        assert [float(r["dut_mV"]) for r in rows if r["channel"] == "dut"] == [4.0, 8.0]


def test_scan_refuses_to_write_in_a_point_named_plots(tmp_path):
    point = _node(tmp_path / "plots")
    _node(tmp_path / "high", 0.008)
    with pytest.raises(ValueError, match="output directory"):
        analysis.redraw(tmp_path)
    assert not (point / "selection.csv").exists()


def test_empty_plot_dir_does_not_replace_default_outputs(tmp_path):
    _node(tmp_path / "low")
    _node(tmp_path / "high", 0.008)
    with pytest.raises(SystemExit, match="expected an output directory"):
        main(["analysis", "--draw", str(tmp_path), "--plot-dir", ""])
    assert not (tmp_path / "plots").exists()


def test_experiment_scan_uses_only_the_published_points(tmp_path):
    root = tmp_path / "experiment"
    points = root / "nodes" / "analysis"
    points.mkdir(parents=True)
    _node(points / "a")
    _node(points / "b", 0.008)
    _node(points / "unrelated", 0.010, "other")
    across = root / "nodes" / "across" / "comparison"
    across.mkdir(parents=True)
    manifest = {
        "stage": "across",
        "state": "done",
        "inputs": {"points": [["high", {}, "b"], ["low", {}, "a"]]},
    }
    (across / "node.json").write_text(json.dumps(manifest))
    (root / "analysis").symlink_to(across)
    assert main(["analysis", "--draw", str(root)]) == 0
    drawn = _rows(across / "plots", "event_rates")
    assert [float(r["dut_mV"]) for r in drawn if r["channel"] == "dut"] == [4.0, 8.0]
    (points / "a" / "result.json").unlink()
    with pytest.raises(FileNotFoundError):
        main(["analysis", "--draw", str(root / "analysis")])
    assert _rows(across / "plots", "event_rates") == drawn


def test_invalid_or_incomplete_events_preserve_existing_plots(tmp_path):
    folder = _node(tmp_path / "node")
    output = tmp_path / "figures"
    output.mkdir()
    old = output / "pair_time_difference_dut_ref.png"
    old.write_bytes(b"untouched")
    args = ["ana", "--draw", str(folder), "--plot-dir", str(output)]
    with pytest.raises(FileNotFoundError):
        main(args)
    _events(folder)
    with h5py.File(folder / "events.ref.h5", "r+") as data:
        data["job"][0] = 0
    with pytest.raises(ValueError, match="duplicate"):
        main(args)
    assert list(output.iterdir()) == [old]
    assert old.read_bytes() == b"untouched"


@pytest.mark.parametrize(
    "args", [["--seed", "0"], ["-s", "1"], ["-mem", "1"], ["--dry-run"], ["-b"]]
)
def test_draw_rejects_job_options_before_opening_a_node(args):
    with pytest.raises(SystemExit, match="does not support"):
        main(["analysis", "--draw", "missing", *args])


def test_plot_dir_is_only_for_redraw():
    with pytest.raises(SystemExit, match="requires --draw"):
        main(["analysis", "missing", "--plot-dir", "destination"])
    with pytest.raises(SystemExit, match="does not support high"):
        main(["analysis", "--draw", "low", "high"])


def test_draw_rejects_target_and_reports_only_explicit_batch_flags():
    with pytest.raises(SystemExit, match="expected a target directory"):
        main(["analysis", "--draw", ""])
    with pytest.raises(SystemExit, match="does not support experiment"):
        main(["analysis", "experiment", "--draw", "missing"])
    with pytest.raises(SystemExit, match="does not support -b/--batch, -t/--test$"):
        main(["-b", "-t", "ana", "--draw", "missing"])


def test_analysis_without_draw_runs_the_chain(tmp_path, monkeypatch, signal_config):
    folder = tmp_path / "HPK-Si-PiN" / "signal"
    signal_config(folder, "HPK-Si-PiN")
    runs = []
    monkeypatch.setattr(
        stage_commands, "execute", lambda flow, options: runs.append(options)
    )
    assert main(["analysis", str(folder), "--seed", "1"]) == 0
    (folder / "node.json").write_text("{}")
    assert main(["analysis", str(folder), "--seed", "1"]) == 0
    monkeypatch.chdir(folder)
    assert main(["ana", "--seed", "1"]) == 0
    assert [(run["until"], run["seed"], run["mem"]) for run in runs] == [
        ("analysis", 1, 1)
    ] * 3


def _point(folder):
    return (
        folder,
        json.loads((folder / "node.json").read_text()),
        json.loads((folder / "result.json").read_text()),
    )


@pytest.mark.parametrize(
    "change", ["direction", "digitizer.ref", "level", "window", "cut"]
)
def test_scan_rejects_incompatible_prescreened_points(tmp_path, change):
    first = _point(_node(tmp_path / "low"))
    second = _point(_node(tmp_path / "high", 0.008))
    for _, _, result in (first, second):
        result["pre_screened"] = {"ref": {"by": "dut", "skipped": 1}}
    _, record, result = second
    trigger = result["trigger_stages"]["trigger"]
    if change == "direction":
        result["pre_screened"] = {"dut": {"by": "ref", "skipped": 1}}
    elif change == "digitizer.ref":
        record["inputs"]["jobs"][0][-1] = ["digitizer.ref", "other"]
    elif change == "level":
        trigger["level_V"]["ref"] = [-0.02]
    elif change == "window":
        trigger["coincidence_window_s"] = 1e-9
    else:
        result["positions"]["ref"]["reconstruction"]["amplitude_threshold"] = 15
    with pytest.raises(ValueError, match="different sample"):
        analysis._threshold_scan([first, second])


def test_scan_without_digitizer_is_not_comparable(tmp_path):
    point = _point(_node(tmp_path / "low"))
    point[1]["inputs"]["jobs"][0].pop()
    with pytest.raises(analysis._NotThresholdScan, match="digitizer.ref"):
        analysis._threshold_scan([point])


def test_reference_levels_follow_deposit_order_not_node_json_order(tmp_path):
    points = [
        _point(_node(tmp_path / str(i), level))
        for i, level in enumerate((-0.004, -0.008))
    ]
    for _, record, result in points:
        jobs = record["inputs"]["jobs"]
        jobs.append(
            [["deposit", "second"], ["digitizer.dut", "d2"], ["digitizer.ref", "r2"]]
        )
        levels = result["trigger_stages"]["trigger"]["level_V"]
        levels["dut"] *= 2
        levels["ref"].append(-0.02)
    points[1][1]["inputs"]["jobs"].reverse()
    assert [level for level, _ in analysis._threshold_scan(points)] == [-0.008, -0.004]
    levels["ref"].reverse()
    with pytest.raises(ValueError, match="different sample"):
        analysis._threshold_scan(points)


def test_missing_rates_and_fits_show_reasons(tmp_path):
    _, _, result = _point(_node(tmp_path / "node"))
    for position in result["positions"].values():
        position["timing"].pop("times")
        position["timing"]["error"] = "no selected times"
    result["timing"]["event_rates"] = {"error": "no activity"}
    analysis._write_tables([result], tmp_path)
    assert all(
        r["error"] == "no activity" and not r["B_Hz"]
        for r in _rows(tmp_path, "event_rates")
    )
    times = _rows(tmp_path, "timing_resolution")
    assert times[0]["error"] == "no selected times"
    assert times[-1]["error"] == "too few"
    assert all(r["sigma_ps"] == "" for r in times)

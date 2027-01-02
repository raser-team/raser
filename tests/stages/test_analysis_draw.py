"""Normal analysis runs the stage. Redraw reads only saved inputs."""

import csv
import json
from pathlib import Path

import h5py
import matplotlib.pyplot as plt
import numpy as np
import pytest

from raser.cli.raser import main
from raser.core.analysis import plots, resolution
from raser.core.readout.waveforms import create_waveforms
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


def _setup_stubbed_signal(
    tmp_path,
    monkeypatch,
    signal_config,
    *,
    form_box,
    write_calls,
    setting_key=None,
    end_on=None,
    missing_fields=None,
    on_analyse=None,
):
    """Real workflow.execute + analysis.collect with fast in-process stubbed upstream slices."""
    from dataclasses import replace

    from raser.cli.raser import build_parser
    from raser.lifecycle import jobs as jobs_mod
    from raser.lifecycle import slices as slices_mod
    from raser.lifecycle import workflow as wf
    from raser.stages import field as field_stage
    from raser_bench.signal import Signal

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)
    monkeypatch.delenv("RASER_COMPONENT_PATH", raising=False)
    monkeypatch.delenv("RASER_CALL_PATH", raising=False)
    monkeypatch.setattr(wf, "_commit", lambda: "testcommit")
    monkeypatch.setattr("raser.supports.seeding.seed_generators", lambda seed: None)

    field_root = tmp_path / "HPK-Si-PiN" / "field" / "nodes"
    field_root.mkdir(parents=True)
    missing_set = set(missing_fields or ())

    def field_dir(options, files):
        voltage = options.get("field.voltage")
        if voltage is None:
            voltage = files["device"]["bias"]["voltage"]
        v_int = int(round(float(voltage)))
        if v_int in missing_set:
            return None
        node_name = f"fld{v_int:09d}"
        folder = field_root / node_name
        if not (folder / "node.json").is_file():
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "node.json").write_text(json.dumps({"stage": "field", "state": "done"}))
        return folder

    monkeypatch.setattr(field_stage.SHARED, "ready", field_dir)
    monkeypatch.setattr(field_stage.SHARED, "snapshot_of", None)
    monkeypatch.setattr(
        field_stage.SHARED,
        "stamp",
        lambda o, f: (d.name if (d := field_dir(o, f)) is not None else "missing"),
    )
    monkeypatch.setattr(field_stage.SHARED, "view_at_of", lambda o, f, folder: None)

    build_parser()
    base = wf.WORKFLOWS["signal"]
    slice_calls: list[str] = []

    def stub_slice(name):
        def _run(opts):
            slice_calls.append(name)
            if end_on is not None and end_on(name, opts):
                raise slices_mod.Ended()
            return {}

        return _run

    def stub_pieces(pieces):
        return tuple(
            piece if piece.shared is not None else replace(piece, run=stub_slice(piece.name))
            for piece in pieces
        )

    def fake_write(jobs, folder, *, captured_setting=None):
        write_calls.append(len(jobs))
        folder.mkdir(parents=True, exist_ok=True)
        if captured_setting is not None:
            setting_val = captured_setting
        elif setting_key:
            cfg = json.loads((Path(jobs[0][0]) / "config.json").read_text())
            setting_val = cfg.get("analysis", {}).get(setting_key)
        else:
            setting_val = None
        active_events = 0
        for job_root, chain in jobs:
            dep_meta = json.loads(
                (Path(job_root) / "nodes" / "deposit" / chain["deposit"] / "node.json").read_text()
            )
            if dep_meta.get("state") != "ended":
                active_events += int(dep_meta["inputs"]["settings"].get("deposit.events_per_job") or 10)
        result = {
            "collection": {"events": active_events, "mean": 0.9, "mean_error": 0.01},
            "timing": {"events": active_events, "selected": active_events // 2},
            "energy_resolution": {"charge": {"events": active_events}},
            "form_seen": form_box[0],
            "setting_seen": setting_val,
        }
        (folder / "result.json").write_text(json.dumps(result))
        return None

    def fake_analyse(root, generation):
        settings = None
        captured = None
        if setting_key is not None:
            cfg = json.loads((Path(root) / "config.json").read_text())
            captured = cfg.get("analysis", {}).get(setting_key)
            settings = {setting_key: captured}
        if on_analyse is not None:
            on_analyse(root, generation, captured)
        return analysis.collect(
            root,
            generation,
            write=lambda jobs, folder: fake_write(jobs, folder, captured_setting=captured),
            settings=settings,
            form=form_box[0],
            write_across=lambda done, results, part: (part / "points.json").write_text(
                json.dumps(
                    [{"point": n, "jobs": r["collection"]["events"]} for (n, _), r in zip(done, results)]
                )
            ),
        )

    orig_reslice = base.reslice

    def stubbed_reslice(options):
        pieces = orig_reslice(options) if orig_reslice else None
        return None if pieces is None else stub_pieces(pieces)

    extra_keys = (*base.keys, f"analysis.{setting_key}") if setting_key else base.keys
    stubbed = replace(
        base,
        keys=extra_keys,
        slices=stub_pieces(base.slices),
        reslice=stubbed_reslice,
        analysis=fake_analyse,
    )
    patched = {**wf.WORKFLOWS, "signal": stubbed}
    monkeypatch.setattr(wf, "WORKFLOWS", patched)
    monkeypatch.setattr(stage_commands, "WORKFLOWS", patched)
    monkeypatch.setattr(Signal, "workflow", classmethod(lambda cls: stubbed))

    def _job_arg(words, flag):
        return words[words.index(flag) + 1] if flag in words else None

    def in_process_own(workflow, kwargs, words):
        wf._run_job(
            workflow,
            {
                **kwargs,
                "job_dir": words[-1],
                "job_slices": _job_arg(words, "--job-slices"),
                "generation": _job_arg(words, "--generation"),
                "run_id": _job_arg(words, "--run-id"),
            },
        )

    def in_process_indexed(prefix, tail, count, *, indices, **options):
        job_dir = tail[tail.index("--job-dir") + 1]
        job_slices = _job_arg(tail, "--job-slices")
        generation = _job_arg(tail, "--generation")
        run_id = _job_arg(tail, "--run-id")
        for index in indices:
            wf._run_job(
                stubbed,
                {
                    "job_dir": job_dir,
                    "job_index": index,
                    "job_slices": job_slices,
                    "generation": generation,
                    "run_id": run_id,
                    "batch": False,
                    "mem": 1,
                    "dry_run": False,
                    "det_name": "HPK-Si-PiN",
                    "_entry_command_prefix": prefix,
                },
            )

    monkeypatch.setattr(wf, "_own_process", in_process_own)
    monkeypatch.setattr(jobs_mod, "run_indexed_jobs", in_process_indexed)

    exp = tmp_path / "HPK-Si-PiN" / "signal"
    signal_config(exp, "HPK-Si-PiN")
    return exp, slice_calls


def test_seedless_analysis_runs_stage_8_directly_across_all_seeds_and_refits_on_version_change(
    tmp_path, monkeypatch, capsys, signal_config
):
    form_box = [100]
    write_calls: list[int] = []
    exp, slice_calls = _setup_stubbed_signal(
        tmp_path, monkeypatch, signal_config, form_box=form_box, write_calls=write_calls
    )

    assert main(["signal", "HPK-Si-PiN", "--seed", "1"]) == 0
    assert main(["signal", "HPK-Si-PiN", "--seed", "2"]) == 0
    assert write_calls == [1, 2]
    first_node = (exp / "analysis").resolve()
    run_dirs_before = sorted(p.name for p in (exp / "runs" / "default").iterdir() if p.is_dir())
    assert run_dirs_before == ["seed_1", "seed_2"]

    # Dry-run without --seed previews stage 8 on both finished jobs without drawing a seed.
    slice_calls.clear()
    capsys.readouterr()
    assert main(["analysis", str(exp), "--dry-run"]) == 0
    preview = capsys.readouterr().out
    assert "analysis of 2 finished jobs (upstream reused, no new seed)" in preview
    assert slice_calls == []
    assert write_calls == [1, 2]
    assert sorted(p.name for p in (exp / "runs" / "default").iterdir() if p.is_dir()) == run_dirs_before

    # Running without --seed with identical inputs reuses the completed analysis node.
    assert main(["analysis", str(exp)]) == 0
    monkeypatch.chdir(exp)
    assert main(["ana"]) == 0
    assert slice_calls == []
    assert write_calls == [1, 2]
    assert (exp / "analysis").resolve() == first_node
    assert sorted(p.name for p in (exp / "runs" / "default").iterdir() if p.is_dir()) == run_dirs_before

    # Bumping analysis format/version automatically refits into a new node without --seed.
    form_box[0] = 101
    assert main(["analysis"]) == 0
    second_node = (exp / "analysis").resolve()
    assert second_node != first_node
    assert first_node.is_dir()
    assert slice_calls == []
    assert write_calls == [1, 2, 2]
    assert json.loads((second_node / "result.json").read_text())["form_seen"] == 101
    published = json.loads((exp / "points.json").read_text())
    assert published["default"]["nodes"]["analysis"] == second_node.name
    assert sorted(p.name for p in (exp / "runs" / "default").iterdir() if p.is_dir()) == run_dirs_before

    # Repeating with the new version reuses the new node.
    assert main(["analysis"]) == 0
    assert write_calls == [1, 2, 2]

    # Explicit -s or -mem still enters the full chain (drawing a new seed when --seed is omitted).
    capsys.readouterr()
    assert main(["analysis", "-s", "1", "--dry-run"]) == 0
    explicit_s_out = capsys.readouterr().out
    assert "deposit" in explicit_s_out and "no new seed" not in explicit_s_out
    capsys.readouterr()
    assert main(["analysis", "-mem", "1", "--dry-run"]) == 0
    explicit_mem_out = capsys.readouterr().out
    assert "deposit" in explicit_mem_out and "no new seed" not in explicit_mem_out


def test_seedless_analysis_publishes_after_reconstruction_without_seed(
    tmp_path, monkeypatch, signal_config
):
    import os
    import shutil

    form_box = [100]
    write_calls: list[int] = []
    exp, slice_calls = _setup_stubbed_signal(
        tmp_path, monkeypatch, signal_config, form_box=form_box, write_calls=write_calls
    )

    assert main(["reco", str(exp), "--seed", "1"]) == 0
    assert not (exp / "analysis").exists()
    assert not (exp / "points.json").exists()
    slice_calls.clear()

    assert main(["analysis", str(exp)]) == 0
    assert slice_calls == []
    assert write_calls == [1]
    assert (exp / "analysis" / "result.json").is_file()
    assert (exp / "points.json").is_file()
    assert sorted(p.name for p in (exp / "runs" / "default").iterdir() if p.is_dir()) == ["seed_1"]

    # A newer completed reco run under another seed is published and combined with seed_1.
    assert main(["reco", str(exp), "--seed", "2"]) == 0
    seed2_table = json.loads(((exp / ".views" / ".seed_2").resolve() / "points.json").read_text())
    slice_calls.clear()
    assert main(["analysis", str(exp)]) == 0
    assert slice_calls == []
    assert write_calls == [1, 2]
    assert os.readlink(exp / ".views" / "current").startswith(".analysis.")
    published = json.loads((exp / "points.json").read_text())
    assert published["default"]["nodes"]["deposit"] == seed2_table["default"]["nodes"]["deposit"]
    assert sorted(p.name for p in (exp / "runs" / "default").iterdir() if p.is_dir()) == ["seed_1", "seed_2"]

    # A newer incomplete reco run blocks seedless analysis rather than mixing partial seed_3 jobs.
    assert main(["reco", str(exp), "-s", "2", "--seed", "3"]) == 0
    gen3 = (exp / ".views" / ".seed_3").resolve()
    table3 = json.loads((gen3 / "points.json").read_text())
    shutil.rmtree(exp / "nodes" / "reconstruction" / table3["default"]["nodes"]["reconstruction"][1])
    slice_calls.clear()
    with pytest.raises(SystemExit, match="upstream jobs are not all done for default"):
        main(["analysis", str(exp)])
    assert slice_calls == []
    assert write_calls == [1, 2]


def test_seedless_analysis_assembles_narrowed_scan_from_finished_nodes(
    tmp_path, monkeypatch, capsys, signal_config
):
    form_box = [100]
    write_calls: list[int] = []
    # Make seed 2 end with zero events at deposit to verify Tier 3 accepts ended jobs too.
    ended_box = [False]
    exp, slice_calls = _setup_stubbed_signal(
        tmp_path,
        monkeypatch,
        signal_config,
        form_box=form_box,
        write_calls=write_calls,
        end_on=lambda name, opts: ended_box[0] and name == "deposit",
    )
    cfg = json.loads((exp / "config.json").read_text())
    cfg["field"]["voltage"] = [100, 200]
    (exp / "config.json").write_text(json.dumps(cfg))

    assert main(["signal", "HPK-Si-PiN", "--seed", "1"]) == 0
    ended_box[0] = True
    assert main(["signal", "HPK-Si-PiN", "--seed", "2"]) == 0
    ended_box[0] = False
    assert (exp / "points" / "voltage_100" / "analysis" / "result.json").is_file()
    assert (exp / "points" / "voltage_200" / "analysis" / "result.json").is_file()

    # Narrow config.json back to single point 100 V; finished nodes (including ended seed 2) exist.
    cfg["field"]["voltage"] = 100
    (exp / "config.json").write_text(json.dumps(cfg))
    slice_calls.clear()
    runs_before = sorted(p.relative_to(exp / "runs") for p in (exp / "runs").rglob("run.json"))

    capsys.readouterr()
    assert main(["analysis", str(exp), "--dry-run"]) == 0
    assert (
        "default: analysis of 2 finished jobs (upstream reused, no new seed)"
        in capsys.readouterr().out
    )
    assert slice_calls == []

    assert main(["analysis", str(exp)]) == 0
    assert slice_calls == []
    assert (exp / "analysis" / "result.json").is_file()
    assert list(json.loads((exp / "points.json").read_text())) == ["default"]
    # Seed 1 had 200 events (done); seed 2 ended with 0 events at deposit.
    assert json.loads((exp / "analysis" / "result.json").read_text())["collection"]["events"] == 200
    runs_after = sorted(p.relative_to(exp / "runs") for p in (exp / "runs").rglob("run.json"))
    assert runs_after == runs_before

    # Calling `raser analysis` again reuses the completed analysis node without refitting.
    write_before = list(write_calls)
    assert main(["analysis", str(exp)]) == 0
    assert write_calls == write_before


def test_seedless_analysis_refuses_incomplete_or_mismatched_existing_runs_without_random_seed(
    tmp_path, monkeypatch, signal_config
):
    import shutil

    form_box = [100]
    write_calls: list[int] = []
    exp, slice_calls = _setup_stubbed_signal(
        tmp_path, monkeypatch, signal_config, form_box=form_box, write_calls=write_calls
    )

    # Incomplete active run: 2 jobs planned, remove job 1's reconstruction node.
    assert main(["reco", str(exp), "-s", "2", "--seed", "1"]) == 0
    gen = (exp / ".views" / ".seed_1").resolve()
    table = json.loads((gen / "points.json").read_text())
    missing_reco = exp / "nodes" / "reconstruction" / table["default"]["nodes"]["reconstruction"][1]
    shutil.rmtree(missing_reco)
    slice_calls.clear()
    runs_before = sorted(p.name for p in (exp / "runs" / "default").iterdir())

    with pytest.raises(SystemExit, match="upstream jobs are not all done for default"):
        main(["analysis", str(exp)])
    assert slice_calls == []
    assert sorted(p.name for p in (exp / "runs" / "default").iterdir()) == runs_before

    # Mismatched config on existing experiment: change voltage to 300 V (no finished upstream).
    cfg = json.loads((exp / "config.json").read_text())
    cfg["field"]["voltage"] = 300
    (exp / "config.json").write_text(json.dumps(cfg))

    for argv in (["analysis", str(exp), "--dry-run"], ["analysis", str(exp)]):
        with pytest.raises(SystemExit, match="no finished upstream jobs matching config.json for default"):
            main(argv)
    assert slice_calls == []
    assert sorted(p.name for p in (exp / "runs" / "default").iterdir()) == runs_before

    # Passing --seed explicitly computes the missing upstream stages as usual.
    assert main(["analysis", str(exp), "--seed", "2"]) == 0
    assert slice_calls
    assert (exp / "analysis" / "result.json").is_file()


def test_seedless_analysis_on_fresh_experiment_still_runs_chain_even_after_deposit_draw(
    tmp_path, monkeypatch, capsys, signal_config
):
    form_box = [100]
    write_calls: list[int] = []
    exp, _ = _setup_stubbed_signal(
        tmp_path, monkeypatch, signal_config, form_box=form_box, write_calls=write_calls
    )
    vis = exp / "nodes" / "deposit_vis" / "deadbeef0000"
    vis.mkdir(parents=True)
    (vis / "node.json").write_text(json.dumps({"stage": "deposit_vis", "state": "done"}))

    capsys.readouterr()
    assert main(["analysis", str(exp), "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "deposit" in out and "reconstruction" in out


def test_seedless_analysis_updates_on_analysis_section_change_without_seed(
    tmp_path, monkeypatch, signal_config
):
    form_box = [100]
    write_calls: list[int] = []
    exp, slice_calls = _setup_stubbed_signal(
        tmp_path,
        monkeypatch,
        signal_config,
        form_box=form_box,
        write_calls=write_calls,
        setting_key="cut",
    )
    cfg = json.loads((exp / "config.json").read_text())
    cfg["analysis"] = {"cut": 1.0}
    (exp / "config.json").write_text(json.dumps(cfg))

    assert main(["signal", "HPK-Si-PiN", "--seed", "1"]) == 0
    first_node = (exp / "analysis").resolve()
    slice_calls.clear()

    # Changing only config.json's analysis section creates a new analysis node with zero upstream runs.
    cfg["analysis"] = {"cut": 2.5}
    (exp / "config.json").write_text(json.dumps(cfg))
    assert main(["analysis", str(exp)]) == 0
    second_node = (exp / "analysis").resolve()
    assert second_node != first_node
    assert slice_calls == []
    assert write_calls == [1, 1]
    assert json.loads((second_node / "result.json").read_text())["setting_seen"] == 2.5

    # Reverting config.json switches back to the original analysis node without recomputing.
    cfg["analysis"] = {"cut": 1.0}
    (exp / "config.json").write_text(json.dumps(cfg))
    assert main(["analysis", str(exp)]) == 0
    assert (exp / "analysis").resolve() == first_node
    assert write_calls == [1, 1]


def test_seedless_analysis_refits_old_timeres_point_without_seed_or_resimulation(
    tmp_path, monkeypatch
):
    """Upgrading from an older analysis node (pre-coincidence_fit=2 / single_trigger_counts=1)
    refits directly via `raser analysis <timeres>` without --seed or upstream re-simulation."""
    from dataclasses import replace

    from raser.cli.raser import build_parser
    from raser.core.current.currents import CurrentsWriter, EventCurrents
    from raser.core.deposit.deposits import Deposits, EventDeposits, write_deposits
    from raser.core.digitizer.digital_waveforms import (
        DigitizerFileSettings,
        EventDigitized,
        append_digitized,
    )
    from raser.core.reconstruction.event_table import EventTable, write_event_table
    from raser.lifecycle import nodes as nodes_mod
    from raser.lifecycle import workflow as wf
    from raser_bench.timeres import Timeres

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)
    monkeypatch.delenv("RASER_COMPONENT_PATH", raising=False)
    monkeypatch.delenv("RASER_CALL_PATH", raising=False)
    monkeypatch.setattr(wf, "_commit", lambda: "newcommit")
    monkeypatch.setattr("raser.supports.seeding.seed_generators", lambda seed: None)
    monkeypatch.setattr(plots.figures, "save", lambda fig, *a: plt.close(fig))

    def ready_field_for(slot_name):
        def _ready(options, files):
            det = files[slot_name]["device"]["det_name"]
            folder = tmp_path / det / "field" / "nodes" / f"fld_{slot_name}"
            if not (folder / "node.json").is_file():
                folder.mkdir(parents=True, exist_ok=True)
                (folder / "node.json").write_text(json.dumps({"stage": "field", "state": "done"}))
            return folder

        return _ready

    build_parser()
    base = wf.WORKFLOWS["timeres"]
    slice_calls: list[str] = []

    n_events = 30
    rng = np.random.default_rng(7)
    ref_times = 2.0e-9 + rng.normal(0.0, 20e-12, size=n_events)
    dut_times = ref_times + rng.normal(0.0, 50e-12, size=n_events)
    dut_times[-1] = ref_times[-1] + 5.0e-9  # Event 29: B on dut (no dut deposit), far from peak.
    dut_times[-2] = ref_times[-2] + 10e-12  # Event 28: B on dut, inside peak.

    def write_fake_upstream(piece_name):
        def _run(opts):
            slice_calls.append(piece_name)
            node_path = Path(opts["_node_paths"][piece_name])
            if piece_name == "deposit":
                events = []
                for ev in range(n_events):
                    dets = ["ref"] if ev >= n_events - 2 else ["ref", "dut"]
                    k = len(dets)
                    events.append(
                        EventDeposits(
                            ev, dets, [0.0] * k, [0.0] * k, [1.0] * k, [0.0] * k, [0.1] * k, [1000.0] * k
                        )
                    )
                write_deposits(
                    str(node_path / "deposit.h5"),
                    Deposits(100, {}, "any", None, events, generated_fraction=0.5),
                )
            elif piece_name.startswith("current."):
                pos = piece_name.split(".", 1)[1]
                ev_ids = range(n_events - 2) if pos == "dut" else range(n_events)
                with CurrentsWriter(node_path / f"{piece_name}.h5", ["top"], 1e-11) as writer:
                    for ev in ev_ids:
                        writer.append(
                            EventCurrents(
                                ev,
                                0.0,
                                np.zeros((1, 4), dtype=float),
                                np.array([1.0e-14], dtype=float),
                                pairs=1000.0,
                                sensitive_pairs=1000.0,
                            )
                        )
                if pos == "ref":
                    return {"pre_screened_by": "dut", "pre_screened_skipped": 0}
            elif piece_name.startswith("readout."):
                create_waveforms(
                    node_path / f"{piece_name}.h5",
                    ["top"],
                    1e-11,
                    0.0,
                    pulse_edge=["rising" if piece_name == "readout.dut" else "falling"],
                )
            elif piece_name.startswith("digitizer."):
                pos = piece_name.split(".", 1)[1]
                edge = "rising" if pos == "dut" else "falling"
                attrs = DigitizerFileSettings(
                    sampling_period=1e-10,
                    lsb_V=1e-4,
                    offset_V=0.0,
                    bits=10,
                    channels=1,
                    device="test_scope",
                    pre_window=4e-10,
                    range_from="config",
                )
                for ev in range(n_events):
                    append_digitized(
                        node_path / f"{piece_name}.h5",
                        ["top"],
                        attrs,
                        EventDigitized(
                            event=ev,
                            code=np.full((1, 20), 512, dtype=np.uint16),
                            clipped=np.zeros(1, dtype=np.int64),
                            t0=np.array([0.0], dtype=float),
                            electrodes=["top"],
                            noise_only=np.array([ev >= n_events - 2 and pos == "dut"], dtype=bool),
                        ),
                        [edge],
                    )
            elif piece_name == "trigger":
                ev_list = list(range(n_events))
                for pos, slope, level in (("dut", "rising", 0.00917), ("ref", "falling", -0.0113)):
                    with h5py.File(node_path / f"trigger.{pos}.h5", "w") as file:
                        file.attrs.update(
                            events_seen=n_events,
                            mode="coincidence",
                            require="all",
                            slope=slope,
                            level_V=level,
                            coincidence_window_s=np.nan,
                        )
                        file["event"] = ev_list
                        file["trigger_time"] = np.zeros(n_events)
                        file["seen_event"] = ev_list
                        file["slot_event"] = ev_list
                        file["coincidence_event"] = ev_list
            elif piece_name.startswith("reconstruction."):
                pos = piece_name.split(".", 1)[1]
                t_arr = dut_times if pos == "dut" else ref_times
                cols = {
                    "event": np.arange(n_events, dtype=np.int64),
                    "selected": np.ones(n_events, dtype=bool),
                    "cluster_size": np.ones(n_events, dtype=np.int64),
                    "cluster_center": np.zeros(n_events, dtype=float),
                    "cluster_seed": np.zeros(n_events, dtype=np.int64),
                    "traced": np.ones((n_events, 1), dtype=bool),
                    "above": np.ones((n_events, 1), dtype=bool),
                    "baseline": np.zeros((n_events, 1), dtype=float),
                    "noise": np.full((n_events, 1), 1e-4, dtype=float),
                    "amplitude": np.full((n_events, 1), 0.05, dtype=float),
                    "ToA": t_arr[:, None],
                    "ToT": np.full((n_events, 1), 1e-9, dtype=float),
                    "CoG": t_arr[:, None],
                    "area": np.full((n_events, 1), 1e-11, dtype=float),
                    "CFD": np.repeat(t_arr[:, None, None], 2, axis=2),
                }
                write_event_table(
                    str(node_path / f"{piece_name}.h5"),
                    EventTable(
                        electrodes=["top"],
                        threshold=0.01,
                        amplitude_threshold=0.01,
                        fractions=(0.4, 0.7),
                        edges=["rising" if pos == "dut" else "falling"],
                        columns=cols,
                    ),
                )
            return {}

        return _run

    def stub_pieces(pieces):
        out = []
        for piece in pieces:
            if piece.shared is not None:
                slot = piece.name.split(".", 1)[1]
                rf = ready_field_for(slot)
                sh = replace(
                    piece.shared,
                    ready=rf,
                    snapshot_of=None,
                    stamp=lambda o, f, _rf=rf: _rf(o, f).name,
                    view_at_of=lambda o, f, folder: None,
                    cache=None,
                )
                out.append(
                    replace(
                        piece,
                        shared=sh,
                        run=lambda opts, _rf=rf: {"field": str(_rf(opts, opts["_files"]))},
                    )
                )
            else:
                out.append(replace(piece, run=write_fake_upstream(piece.name)))
        return tuple(out)

    orig_reslice = base.reslice

    def stubbed_reslice(options):
        pieces = orig_reslice(options)
        return None if pieces is None else stub_pieces(pieces)

    stubbed = replace(base, slices=stub_pieces(base.slices), reslice=stubbed_reslice)
    patched = {**wf.WORKFLOWS, "timeres": stubbed}
    monkeypatch.setattr(wf, "WORKFLOWS", patched)
    monkeypatch.setattr(stage_commands, "WORKFLOWS", patched)
    monkeypatch.setattr(Timeres, "workflow", classmethod(lambda cls: stubbed))

    # Copy SICAR-1.4-PiN template by running timeres --seed 1 with an older analysis collector first.
    old_analysis_nodes: list[Path] = []
    real_collect = analysis.collect

    def old_collect(root, generation):
        # Write a legacy pre-PR223 analysis node (no coincidence_fit=2, no single_trigger_counts=1, no pair_events.csv).
        jobs = wf.jobs_of_points(root, generation)[0][2]
        old_inputs = {
            "slice": "analysis",
            "form": analysis.POSITIONS_FORM,
            "jobs": sorted(sorted(chain.items()) for _, chain in jobs),
        }
        place = nodes_mod.node_dir(root, "analysis", nodes_mod.node_of(old_inputs))
        part = nodes_mod.start(place, "analysis", old_inputs, {"code": "oldcommit"})
        analysis.write_point(jobs, part)
        # Strip PR #223 additions to simulate a pre-PR223 node.
        (part / "plots" / "pair_events.csv").unlink()
        res = json.loads((part / "result.json").read_text())
        for slot in ("dut", "ref"):
            res["trigger_stages"]["single_trigger"][slot].pop("S", None)
            res["trigger_stages"]["single_trigger"][slot].pop("B", None)
        (part / "result.json").write_text(json.dumps(res))
        nodes_mod.finish(part, notes={"error": None})
        old_analysis_nodes.append(place)
        assert wf.link_analyses(root, generation, [("default", place)])
        wf.publish_latest(root, generation, analysed=True)

    monkeypatch.setattr(analysis, "collect", old_collect)
    assert main(["timeres", "SICAR-1.4-PiN", "--seed", "1"]) == 0
    exp = tmp_path / "SICAR-1.4-PiN" / "timeres"
    old_node = (exp / "analysis").resolve()
    assert old_node == old_analysis_nodes[0].resolve()
    assert not (old_node / "plots" / "pair_events.csv").exists()

    # Now restore current PR #223 analysis.collect and run `raser analysis SICAR-1.4-PiN/timeres` WITHOUT --seed!
    monkeypatch.setattr(analysis, "collect", real_collect)
    slice_calls.clear()
    assert main(["analysis", str(exp)]) == 0
    new_node = (exp / "analysis").resolve()
    assert slice_calls == []
    assert sorted(p.name for p in (exp / "runs" / "default").iterdir() if p.is_dir()) == ["seed_1"]
    assert new_node != old_node
    assert old_node.is_dir() and not (old_node / "plots" / "pair_events.csv").exists()
    meta = json.loads((new_node / "node.json").read_text())
    assert meta["inputs"]["coincidence_fit"] == analysis.COINCIDENCE_FIT
    assert meta["inputs"]["single_trigger_counts"] == 1
    assert (new_node / "plots" / "pair_events.csv").is_file()
    sel = _rows(new_node / "plots", "selection")
    dut_single = next(r for r in sel if r["channel"] == "dut" and r["stage"] == "single_trigger")
    assert (dut_single["S"], dut_single["B"], dut_single["total"]) == ("28", "2", "30")
    pair_rows = _rows(new_node / "plots", "pair_events")
    assert sum(r["both_selected"] == "1" and r["class"] == "B" for r in pair_rows) == 2

    # Repeating `raser analysis SICAR-1.4-PiN/timeres` reuses the new node without refitting.
    monkeypatch.setattr(analysis, "pair_timing", lambda *a, **k: pytest.fail("refitted identical node"))
    assert main(["analysis", str(exp)]) == 0
    assert (exp / "analysis").resolve() == new_node


@pytest.mark.parametrize("voltages", ([50, 100], [200, 100]))
def test_seedless_analysis_refuses_incomplete_non_alphabetical_scan(
    tmp_path, monkeypatch, signal_config, voltages
):
    import shutil

    form_box = [100]
    write_calls: list[int] = []
    exp, slice_calls = _setup_stubbed_signal(
        tmp_path, monkeypatch, signal_config, form_box=form_box, write_calls=write_calls
    )
    cfg = json.loads((exp / "config.json").read_text())
    cfg["field"]["voltage"] = voltages
    (exp / "config.json").write_text(json.dumps(cfg))

    assert main(["reco", str(exp), "-s", "2", "--seed", "1"]) == 0
    gen = (exp / ".views" / ".seed_1").resolve()
    table = json.loads((gen / "points.json").read_text())
    for view in table:
        shutil.rmtree(exp / "nodes" / "reconstruction" / table[view]["nodes"]["reconstruction"][1])
    slice_calls.clear()

    for argv in (["analysis", str(exp), "--dry-run"], ["analysis", str(exp)]):
        with pytest.raises(SystemExit, match="upstream jobs are not all done"):
            main(argv)
    assert slice_calls == []
    assert write_calls == []


def test_seedless_analysis_pointer_mtime_not_masked_by_late_publish(
    tmp_path, monkeypatch, signal_config
):
    import os
    import shutil

    form_box = [100]
    write_calls: list[int] = []
    exp, slice_calls = _setup_stubbed_signal(
        tmp_path, monkeypatch, signal_config, form_box=form_box, write_calls=write_calls
    )

    assert main(["signal", "HPK-Si-PiN", "--seed", "1"]) == 0
    assert main(["reco", str(exp), "-s", "2", "--seed", "2"]) == 0
    gen2 = (exp / ".views" / ".seed_2").resolve()
    table2 = json.loads((gen2 / "points.json").read_text())
    shutil.rmtree(exp / "nodes" / "reconstruction" / table2["default"]["nodes"]["reconstruction"][1])

    # Simulate seed_1 (started at 100) finishing and publishing at 300 while seed_2 (started at 200) is incomplete.
    os.utime(exp / ".views" / ".seed_1", ns=(100_000_000_000, 100_000_000_000), follow_symlinks=False)
    os.utime(exp / ".views" / ".seed_2", ns=(200_000_000_000, 200_000_000_000), follow_symlinks=False)
    os.utime(exp / ".views" / "current", ns=(300_000_000_000, 300_000_000_000), follow_symlinks=False)
    slice_calls.clear()

    with pytest.raises(SystemExit, match="upstream jobs are not all done for default"):
        main(["analysis", str(exp), "--dry-run"])
    with pytest.raises(SystemExit, match="upstream jobs are not all done for default"):
        main(["analysis", str(exp)])
    assert slice_calls == []


def test_seedless_analysis_refuses_starting_generation_run_gen_json_and_missing_field(
    tmp_path, monkeypatch, signal_config
):
    from raser.lifecycle import workflow as wf

    form_box = [100]
    write_calls: list[int] = []
    missing_fields = {300}
    exp, slice_calls = _setup_stubbed_signal(
        tmp_path,
        monkeypatch,
        signal_config,
        form_box=form_box,
        write_calls=write_calls,
        missing_fields=missing_fields,
    )

    # (a) Active generation created before points.json and run.json are written must block random-seed fallback.
    with wf.views_lock(exp):
        wf._new_generation(exp, "seed_1")
    with pytest.raises(SystemExit, match="is still starting"):
        main(["analysis", str(exp)])
    assert slice_calls == []
    assert not any((exp / "runs").glob("*/run.json"))

    # Remove the empty starting generation and test (b) only run.<gen>.json present.
    import shutil

    shutil.rmtree(exp / ".views")
    run_dir = exp / "runs" / "default" / "seed_1"
    run_dir.mkdir(parents=True)
    (run_dir / "run.seed_1.20270102_000000_abcdef.json").write_text(json.dumps({"seed": 1}))
    with pytest.raises(SystemExit, match="no finished upstream jobs matching config.json for default"):
        main(["analysis", str(exp)])
    assert slice_calls == []

    # (c) Missing shared field for voltage 300 refuses even after voltage 100 has finished runs, without creating a field node.
    shutil.rmtree(exp / "runs")
    cfg = json.loads((exp / "config.json").read_text())
    cfg["field"]["voltage"] = 100
    (exp / "config.json").write_text(json.dumps(cfg))
    assert main(["signal", "HPK-Si-PiN", "--seed", "1"]) == 0
    cfg["field"]["voltage"] = 300
    (exp / "config.json").write_text(json.dumps(cfg))
    slice_calls.clear()
    with pytest.raises(SystemExit, match="no finished upstream jobs matching config.json for default"):
        main(["analysis", str(exp)])
    assert slice_calls == []
    assert not (tmp_path / "HPK-Si-PiN" / "field" / "nodes" / "fld000000300").exists()


def test_seedless_analysis_concurrent_fencing_blocks_stale_setting_overwrite(
    tmp_path, monkeypatch, signal_config
):
    form_box = [100]
    write_calls: list[int] = []
    phase = ["idle"]
    exp_box: list[Path] = []

    def on_analyse(root, generation, captured):
        # Phase 1: whole-chain `signal --seed 1` finishes stages 1-7 and enters stage 8 with cut=1.0;
        # while it is in stage 8, user edits config.json to cut=2.0 and runs `raser analysis`.
        if phase[0] == "chain_vs_analysis" and captured == 1.0:
            phase[0] = "nested_running"
            cfg = json.loads((Path(root) / "config.json").read_text())
            cfg["analysis"] = {"cut": 2.0}
            (Path(root) / "config.json").write_text(json.dumps(cfg))
            assert main(["analysis", str(exp_box[0])]) == 0
            assert json.loads((exp_box[0] / "analysis" / "result.json").read_text())["setting_seen"] == 2.0
        # Phase 2: concurrent `raser analysis` with cut=2.0 enters stage 8, while user switches to cut=3.0.
        elif phase[0] == "analysis_vs_analysis" and captured == 2.0:
            phase[0] = "nested_running"
            cfg = json.loads((Path(root) / "config.json").read_text())
            cfg["analysis"] = {"cut": 3.0}
            (Path(root) / "config.json").write_text(json.dumps(cfg))
            assert main(["analysis", str(exp_box[0])]) == 0
            assert json.loads((exp_box[0] / "analysis" / "result.json").read_text())["setting_seen"] == 3.0

    exp, slice_calls = _setup_stubbed_signal(
        tmp_path,
        monkeypatch,
        signal_config,
        form_box=form_box,
        write_calls=write_calls,
        setting_key="cut",
        on_analyse=on_analyse,
    )
    exp_box.append(exp)
    cfg = json.loads((exp / "config.json").read_text())
    cfg["analysis"] = {"cut": 1.0}
    (exp / "config.json").write_text(json.dumps(cfg))

    # (a) Whole-chain seed_1 (cut=1.0) finishing stage 8 late must NOT overwrite newer `raser analysis` (cut=2.0).
    phase[0] = "chain_vs_analysis"
    assert main(["signal", "HPK-Si-PiN", "--seed", "1"]) == 0
    assert json.loads((exp / "analysis" / "result.json").read_text())["setting_seen"] == 2.0

    # (b) Two concurrent `raser analysis` runs (cut=2.0 vs cut=3.0): stale cut=2.0 must NOT overwrite cut=3.0.
    slice_calls.clear()
    form_box[0] = 101
    phase[0] = "analysis_vs_analysis"
    assert main(["analysis", str(exp)]) == 0
    assert slice_calls == []
    assert json.loads((exp / "analysis" / "result.json").read_text())["setting_seen"] == 3.0


def test_seedless_analysis_tier3_matches_jobs_of_points_dedup_and_exclusive_conflict(
    tmp_path, monkeypatch, capsys, signal_config
):
    form_box = [100]
    write_calls: list[int] = []
    exp, slice_calls = _setup_stubbed_signal(
        tmp_path, monkeypatch, signal_config, form_box=form_box, write_calls=write_calls
    )
    cfg = json.loads((exp / "config.json").read_text())
    cfg["field"]["voltage"] = [100, 200]
    cfg["deposit"]["events_per_job"] = 20
    (exp / "config.json").write_text(json.dumps(cfg))
    assert main(["signal", "HPK-Si-PiN", "--seed", "1"]) == 0

    # Same seed with larger events_per_job=40: both 20-event and 40-event chains live in nodes/.
    cfg["deposit"]["events_per_job"] = 40
    (exp / "config.json").write_text(json.dumps(cfg))
    assert main(["signal", "HPK-Si-PiN", "--seed", "1"]) == 0

    # Narrow scan to single point 100 V (Tier 3): deduplicated to 1 finished job (40 events), matching jobs_of_points.
    cfg["field"]["voltage"] = 100
    (exp / "config.json").write_text(json.dumps(cfg))
    slice_calls.clear()
    capsys.readouterr()
    assert main(["analysis", str(exp), "--dry-run"]) == 0
    assert "default: analysis of 1 finished job (upstream reused, no new seed)" in capsys.readouterr().out
    assert main(["analysis", str(exp)]) == 0
    assert slice_calls == []
    assert json.loads((exp / "analysis" / "result.json").read_text())["collection"]["events"] == 40
    table = json.loads((exp / "points.json").read_text())
    assert len(table["default"]["nodes"]["deposit"]) == 1

    # Add a conflicting generated_per_job run under [100, 200], then narrow to 200 V (genuine Tier 3: no matching .analysis for 200 V).
    cfg["field"]["voltage"] = [100, 200]
    cfg["deposit"]["events_per_job"] = None
    cfg["deposit"]["generated_per_job"] = 50
    (exp / "config.json").write_text(json.dumps(cfg))
    assert main(["reco", str(exp), "--seed", "1"]) == 0
    cfg["field"]["voltage"] = 200
    (exp / "config.json").write_text(json.dumps(cfg))
    with pytest.raises(ValueError, match="they share events"):
        main(["analysis", str(exp), "--dry-run"])


def test_seedless_analysis_refuses_partial_superset_scan_and_same_timestamp_tie(
    tmp_path, monkeypatch, signal_config
):
    import os
    import shutil

    form_box = [100]
    write_calls: list[int] = []
    exp, slice_calls = _setup_stubbed_signal(
        tmp_path, monkeypatch, signal_config, form_box=form_box, write_calls=write_calls
    )
    cfg = json.loads((exp / "config.json").read_text())
    cfg["field"]["voltage"] = [100, 200]
    (exp / "config.json").write_text(json.dumps(cfg))
    assert main(["reco", str(exp), "-s", "2", "--seed", "1"]) == 0
    gen = (exp / ".views" / ".seed_1").resolve()
    table = json.loads((gen / "points.json").read_text())
    # Leave voltage_100 at 1/2 jobs while voltage_200 is 2/2 complete.
    shutil.rmtree(exp / "nodes" / "reconstruction" / table["voltage_100"]["nodes"]["reconstruction"][1])
    slice_calls.clear()

    # Narrowing to 100 V must refuse because voltage_100 in active [100, 200] is incomplete.
    cfg["field"]["voltage"] = 100
    (exp / "config.json").write_text(json.dumps(cfg))
    with pytest.raises(SystemExit, match="upstream jobs are not all done for default"):
        main(["analysis", str(exp), "--dry-run"])
    with pytest.raises(SystemExit, match="upstream jobs are not all done for default"):
        main(["analysis", str(exp)])
    assert slice_calls == []

    # Narrowing to 200 V succeeds because voltage_200 is complete.
    cfg["field"]["voltage"] = 200
    (exp / "config.json").write_text(json.dumps(cfg))
    assert main(["analysis", str(exp)]) == 0
    assert slice_calls == []

    # Timestamp-tied complete seed_9 and incomplete seed_1 must refuse (never pick seed_9 alphabetically).
    from raser.lifecycle import workflow as wf

    real_strftime = wf.time.strftime
    monkeypatch.setattr(wf.time, "strftime", lambda fmt, *a: "20270102_120000" if fmt == "%Y%m%d_%H%M%S" else real_strftime(fmt, *a))
    assert main(["signal", "HPK-Si-PiN", "--seed", "9"]) == 0
    assert main(["reco", str(exp), "-s", "2", "--seed", "1"]) == 0
    monkeypatch.setattr(wf.time, "strftime", real_strftime)
    gen1 = (exp / ".views" / ".seed_1").resolve()
    table1 = json.loads((gen1 / "points.json").read_text())
    shutil.rmtree(exp / "nodes" / "reconstruction" / table1["default"]["nodes"]["reconstruction"][1])
    for ptr in (exp / ".views" / ".seed_9", exp / ".views" / ".seed_1"):
        os.utime(ptr, ns=(200_000_000_000, 200_000_000_000), follow_symlinks=False)
    with pytest.raises(SystemExit, match="upstream jobs are not all done for default"):
        main(["analysis", str(exp)])


def test_seedless_analysis_table_node_failure_never_wedges_retry(
    tmp_path, monkeypatch, signal_config
):
    from raser.lifecycle import workflow as wf

    form_box = [100]
    write_calls: list[int] = []
    exp, slice_calls = _setup_stubbed_signal(
        tmp_path, monkeypatch, signal_config, form_box=form_box, write_calls=write_calls
    )
    assert main(["signal", "HPK-Si-PiN", "--seed", "1"]) == 0
    first_node = (exp / "analysis").resolve()

    real_table_node = wf._table_node
    fail_once = [True]

    def flaky_table_node(root, rows):
        if fail_once[0]:
            fail_once[0] = False
            raise OSError("simulated disk error")
        return real_table_node(root, rows)

    monkeypatch.setattr(wf, "_table_node", flaky_table_node)
    form_box[0] = 101
    slice_calls.clear()
    with pytest.raises(OSError, match="simulated disk error"):
        main(["analysis", str(exp)])
    # Published view is untouched and .views/.analysis is NOT wedged; retry succeeds cleanly.
    assert (exp / "analysis").resolve() == first_node
    assert main(["analysis", str(exp)]) == 0
    assert slice_calls == []
    assert (exp / "analysis").resolve() != first_node


def test_seedless_analysis_tier3_uses_registered_prototype_after_stage_commands_reslice(
    tmp_path, monkeypatch
):
    """stage_commands.run reslices workflow before calling execute; Tier 3 must pass the
    un-resliced registered prototype so old runs where reslice returns None match jobs_of_points."""
    from dataclasses import replace

    from raser.lifecycle import nodes as nodes_mod
    from raser.lifecycle import slices as slices_mod
    from raser.lifecycle import workflow as wf
    from raser.stages import chain

    devices = {"ref": ("HPK-Si-LGAD", ("ref",)), "dut": (None, ("dut",))}
    reslice_fn = chain._by_trigger(devices)
    def _non_shared(pieces):
        kept = [piece for piece in pieces if piece.shared is None]
        names = {piece.name for piece in kept}
        return tuple(
            replace(
                piece,
                needs=None if piece.needs is None else tuple(n for n in piece.needs if n in names),
                run=lambda opts: (_ for _ in ()).throw(slices_mod.Ended())
                if piece.name == "deposit"
                else {},
            )
            for piece in kept
        )

    stub_slices = _non_shared(chain.expand(devices, coincidence=False))

    def stub_reslice(options):
        pieces = reslice_fn(options)
        return None if pieces is None else _non_shared(pieces)

    proto = wf.Workflow(
        name="toy_dual",
        keys=("deposit.events_per_job", "trigger.device"),
        sections=("deposit", "current", "readout", "digitizer", "trigger", "reconstruction", "analysis"),
        scanned=("deposit",),
        nullable=("trigger.device",),
        slices=stub_slices,
        reslice=stub_reslice,
        analysis=lambda root, gen: None,
        device=False,
    )
    patched = {**wf.WORKFLOWS, "toy_dual": proto}
    monkeypatch.setattr(wf, "WORKFLOWS", patched)
    monkeypatch.setattr(stage_commands, "WORKFLOWS", patched)
    monkeypatch.setattr(wf, "_commit", lambda: "testcommit")
    monkeypatch.setattr("raser.supports.seeding.seed_generators", lambda seed: None)

    exp = tmp_path / "toy_dual"
    exp.mkdir()
    old_cfg = {
        "workflow": "toy_dual",
        "deposit": {"events_per_job": 10},
        "current": {},
        "readout": {},
        "digitizer": {},
        "trigger": {"device": None},
        "reconstruction": {},
        "analysis": {},
        "names": {},
    }
    (exp / "config.json").write_text(json.dumps(old_cfg))
    # Write a finished ended deposit node + run.json from the old independent-trigger config.
    old_record = {
        "seed": 7,
        "point": "default",
        "view": "default",
        "commit": "testcommit",
        "options": {"deposit.events_per_job": 10, "trigger.device": None},
        "files": {},
        "held_in": {p.name: "default" for p in proto.slices},
        "slices": {p.name: {"options": {"deposit.events_per_job": 10} if p.name == "deposit" else {}, "files": {}, "axes": {}} for p in proto.slices},
    }
    dep_inputs, dep_node = wf.job_nodes(proto, old_record, 0)["deposit"]
    run_folder = exp / "runs" / "default" / "seed_7"
    run_folder.mkdir(parents=True)
    (run_folder / "run.json").write_text(json.dumps(old_record))
    dep_place = nodes_mod.node_dir(exp, "deposit", dep_node)
    part = nodes_mod.start(dep_place, "deposit", dep_inputs, {"job": {"index": 0, "master_seed": 7, "run": "seed_7"}, "code": "testcommit"})
    nodes_mod.finish(part, "ended", {})

    # Switch config.json to coincidence trigger (trigger.device set) and invoke via stage_commands.run("analysis", ...)
    # which calls of_run() before execute(). Tier 3 must recognize the old run's independent-trigger signature
    # (0 matching jobs -> refuse) rather than misclassifying it as coincidence!
    new_cfg = {**old_cfg, "trigger": {"device": "coinc_box"}}
    (exp / "config.json").write_text(json.dumps(new_cfg))
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit, match="no finished upstream jobs matching config.json for default"):
        stage_commands.run(
            "analysis",
            {
                "target": str(exp),
                "jobs": None,
                "seed": None,
                "batch": False,
                "mem": None,
                "dry_run": True,
                "draw": None,
                "_components_of": {"toy_dual": ()},
            },
        )


def test_seedless_analysis_freezes_component_files_against_post_plan_mutation(
    tmp_path, monkeypatch
):
    """After `.analysis.<ts>` is created and config lock is released, mutating or deleting
    a trigger component file on disk must not change `complete_points` or `jobs_of_points`."""
    from dataclasses import replace

    from raser.cli.raser import build_parser
    from raser.lifecycle import workflow as wf
    from raser_bench.timeres import Timeres

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)
    monkeypatch.delenv("RASER_COMPONENT_PATH", raising=False)
    monkeypatch.delenv("RASER_CALL_PATH", raising=False)
    monkeypatch.setattr(wf, "_commit", lambda: "testcommit")
    monkeypatch.setattr("raser.supports.seeding.seed_generators", lambda seed: None)

    def ready_field_for(slot_name):
        def _ready(options, files):
            det = files[slot_name]["device"]["det_name"]
            folder = tmp_path / det / "field" / "nodes" / f"fld_{slot_name}"
            if not (folder / "node.json").is_file():
                folder.mkdir(parents=True, exist_ok=True)
                (folder / "node.json").write_text(json.dumps({"stage": "field", "state": "done"}))
            return folder

        return _ready

    build_parser()
    base = wf.WORKFLOWS["timeres"]
    observed: list[tuple[list[str], int]] = []
    mutate_on_next = [False]

    def custom_analyse(root, generation):
        if mutate_on_next[0]:
            # Delete the local trigger component override on disk mid-analysis.
            local_trig = Path(root) / "components" / "trigger" / "coincidence_box.json"
            assert local_trig.is_file()
            local_trig.unlink()
        done = wf.complete_points(root, generation)
        pts = wf.jobs_of_points(root, generation)
        observed.append((done, len(pts[0][2])))

    def stub_pieces(pieces):
        out = []
        for piece in pieces:
            if piece.shared is not None:
                slot = piece.name.split(".", 1)[1]
                rf = ready_field_for(slot)
                sh = replace(
                    piece.shared,
                    ready=rf,
                    snapshot_of=None,
                    stamp=lambda o, f, _rf=rf: _rf(o, f).name,
                    view_at_of=lambda o, f, folder: None,
                    cache=None,
                )
                out.append(replace(piece, shared=sh, run=lambda opts, _rf=rf: {"field": str(_rf(opts, opts["_files"]))}))
            else:
                out.append(replace(piece, run=lambda opts: {}))
        return tuple(out)

    orig_reslice = base.reslice

    def stubbed_reslice(options):
        pieces = orig_reslice(options)
        return None if pieces is None else stub_pieces(pieces)

    stubbed = replace(base, slices=stub_pieces(base.slices), reslice=stubbed_reslice, analysis=custom_analyse)
    patched = {**wf.WORKFLOWS, "timeres": stubbed}
    monkeypatch.setattr(wf, "WORKFLOWS", patched)
    monkeypatch.setattr(stage_commands, "WORKFLOWS", patched)
    monkeypatch.setattr(Timeres, "workflow", classmethod(lambda cls: stubbed))

    # First copy SICAR-1.4-PiN template via --dry-run, then add a local custom trigger component file.
    assert main(["timeres", "SICAR-1.4-PiN", "--seed", "1", "--dry-run"]) == 0
    exp = tmp_path / "SICAR-1.4-PiN" / "timeres"
    trig_dir = exp / "components" / "trigger"
    trig_dir.mkdir(parents=True)
    (trig_dir / "coincidence_box.json").write_text(
        json.dumps({"level_V": -0.002, "slope": "falling", "require": "all", "coincidence_window_ns": None})
    )
    cfg = json.loads((exp / "config.json").read_text())
    cfg["trigger"]["device"]["name"] = "coincidence_box"
    cfg["trigger"]["device"].pop("require", None)
    (exp / "config.json").write_text(json.dumps(cfg))

    assert main(["reco", str(exp), "--seed", "1"]) == 0
    mutate_on_next[0] = True
    assert main(["analysis", str(exp)]) == 0
    # Even though coincidence_box.json was deleted before complete_points/jobs_of_points ran,
    # frozen `.views/<new_gen>/files.json` preserved the planned snapshot cleanly.
    assert observed == [(["default"], 1)]


def test_seedless_analysis_skips_seeded_shared_only_workflow():
    from raser.lifecycle.slices import Shared, Slice
    from raser.lifecycle.workflow import Workflow, _seedless_analysis_eligible

    shared = Shared(
        ready=lambda o, f: None,
        start=lambda kw, o, f: None,
        stamp=lambda o, f: "x",
        view=lambda o, f: None,
    )
    flow = Workflow(
        name="toy_shared",
        slices=(Slice("field", lambda o: {}, shared=shared),),
        analysis=lambda root, gen: None,
        seeds=True,
    )
    assert not _seedless_analysis_eligible(flow, {"until": "analysis"}, register=True)


def test_seedless_analysis_views_lock_fences_older_finishing_run_and_survives_retired_source(
    tmp_path, monkeypatch, signal_config
):
    """Under views_lock, an older overlapping run (seed_1) that was 1/2 done when scanned
    outside the lock and finishes its remaining job right before lock acquisition must still
    be fenced so it cannot overwrite the newer analysis setting; and concurrent pointer/source
    retirement after selection must not raise FileNotFoundError or KeyError."""
    import os
    import shutil

    from raser.lifecycle import workflow as wf

    form_box = [100]
    write_calls: list[int] = []
    exp, slice_calls = _setup_stubbed_signal(
        tmp_path, monkeypatch, signal_config, form_box=form_box, write_calls=write_calls, setting_key="cut"
    )
    cfg = json.loads((exp / "config.json").read_text())
    cfg["analysis"] = {"cut": 1.0}
    (exp / "config.json").write_text(json.dumps(cfg))

    # (a) Older seed_1 (mtime 100) has 2 jobs, temporarily remove job 1 so it looks 1/2 done outside lock;
    # newer seed_9 (mtime 200) is complete.
    assert main(["reco", str(exp), "-s", "2", "--seed", "1"]) == 0
    gen1_name = os.readlink(exp / ".views" / ".seed_1")
    table1 = json.loads(((exp / ".views" / gen1_name) / "points.json").read_text())
    reco1_dir = exp / "nodes" / "reconstruction" / table1["default"]["nodes"]["reconstruction"][1]
    backup_reco1 = tmp_path / "reco1_backup"
    shutil.move(str(reco1_dir), str(backup_reco1))

    assert main(["signal", "HPK-Si-PiN", "--seed", "9"]) == 0
    os.utime(exp / ".views" / ".seed_1", ns=(100_000_000_000, 100_000_000_000), follow_symlinks=False)
    os.utime(exp / ".views" / ".seed_9", ns=(200_000_000_000, 200_000_000_000), follow_symlinks=False)

    # User switches to cut=2.0 and runs `raser analysis`; right before views_lock, seed_1 finishes job 1.
    cfg["analysis"] = {"cut": 2.0}
    (exp / "config.json").write_text(json.dumps(cfg))
    real_create = wf._create_analysis_generation
    restored = [False]

    def restore_before_create(*args, **kwargs):
        if not restored[0]:
            restored[0] = True
            shutil.move(str(backup_reco1), str(reco1_dir))
        return real_create(*args, **kwargs)

    monkeypatch.setattr(wf, "_create_analysis_generation", restore_before_create)
    assert main(["analysis", str(exp)]) == 0
    assert restored[0]
    assert json.loads((exp / "analysis" / "result.json").read_text())["setting_seen"] == 2.0
    # Because views_lock fenced overlapping .views/.seed_1, seed_1's late publish MUST be rejected!
    assert not wf.generation_active(exp, gen1_name)
    assert not wf.publish_latest(exp, gen1_name, analysed=False)
    assert json.loads((exp / "analysis" / "result.json").read_text())["setting_seen"] == 2.0

    # (b) Concurrent pointer disappearance inside generation_active and concurrent source dir retirement.
    monkeypatch.setattr(wf, "_create_analysis_generation", real_create)
    real_active = wf.generation_active
    raise_once = [True]

    def flaky_active(root, gen):
        if raise_once[0]:
            raise_once[0] = False
            raise FileNotFoundError("pointer unlinked concurrently")
        return real_active(root, gen)

    monkeypatch.setattr(wf, "generation_active", flaky_active)
    assert main(["analysis", str(exp), "--dry-run"]) == 0
    assert not raise_once[0]
    monkeypatch.setattr(wf, "generation_active", real_active)

    # Simulate retiring the selected `.analysis.*` directory right after _active_matching_generation returns.
    real_match = wf._active_matching_generation
    retired_once = [False]

    def match_then_retire(*args, **kwargs):
        res = real_match(*args, **kwargs)
        if not retired_once[0] and res[0] is not None:
            retired_once[0] = True
            shutil.rmtree(exp / ".views" / res[0])
        return res

    monkeypatch.setattr(wf, "_active_matching_generation", match_then_retire)
    assert main(["analysis", str(exp), "--dry-run"]) == 0
    assert retired_once[0]
    retired_once[0] = False
    # Recreate a valid active generation via Tier 3 first, then test live run surviving source dir retirement!
    monkeypatch.setattr(wf, "_active_matching_generation", real_match)
    assert main(["analysis", str(exp)]) == 0
    monkeypatch.setattr(wf, "_active_matching_generation", match_then_retire)
    assert main(["analysis", str(exp)]) == 0
    assert retired_once[0]

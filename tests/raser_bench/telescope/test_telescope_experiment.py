"""Behavior regression tests for the refactored Telescope Experiment/Chain and analysis."""

from __future__ import annotations

import importlib
import json
import math
import os
import shutil
import subprocess
import sys
from pathlib import Path

import h5py
import numpy as np
import pytest

from raser.cli.raser import APPLICATIONS, build_parser
from raser.supports.components import load_component, read_g4setup
from raser.core.deposit.deposits import Deposits, EventDeposits, write_deposits
from raser.core.deposit.simulate_deposits import layout_of
from raser.core.reconstruction.event_table import EventTable, write_event_table
from raser.core.reconstruction.pixel_clusters import table_from_deposits
from raser.lifecycle import nodes, workflow
from raser.lifecycle.experiment import REFERENCE, TESTED, Slot
from raser.supports.paths import project_root_context

# Imported by name: mypy, run on tests/ without src/ on its path, takes this
# test folder for the package raser_bench.telescope.
telescope_package = importlib.import_module("raser_bench.telescope")
telescope_analysis = importlib.import_module("raser_bench.telescope.analysis")
TELESCOPE_WORKFLOW = telescope_package.WORKFLOW
Telescope = telescope_package.Telescope

SOURCE_ROOT = Path(__file__).resolve().parents[3] / "src"
EXAMPLE_CONFIG = (
    SOURCE_ROOT
    / "raser"
    / "templates"
    / "telescope"
    / "TAICHU3"
    / "config.json"
)


def _load_taichu3_and_setup():
    with project_root_context(None, Telescope.components):
        taichu3 = load_component("device", "TAICHU3")[1]
        g4setup = read_g4setup("telescope")
    return taichu3, g4setup


def _make_deposit_node(
    experiment: Path, seed_tag: str, components: dict, job_index: int = 0
) -> str:
    inputs = {"slice": "deposit", "seed_tag": seed_tag, "components": components}
    node_id = nodes.node_of(inputs)
    place = nodes.node_dir(experiment, "deposit", node_id)
    part = nodes.start(
        place,
        "deposit",
        inputs,
        {"code": "test", "job": {"master_seed": 1, "index": job_index}},
    )
    nodes.finish(part)
    return node_id


def _make_reco_node(
    experiment: Path, slot: str, seed_tag: str, table, job_index: int = 0
) -> str:
    slice_name = f"reconstruction.{slot}"
    inputs = {"slice": slice_name, "seed_tag": seed_tag}
    node_id = nodes.node_of(inputs)
    place = nodes.node_dir(experiment, "reconstruction", node_id)
    part = nodes.start(
        place,
        slice_name,
        inputs,
        {"code": "test", "job": {"master_seed": 1, "index": job_index}},
    )
    write_event_table(part / f"{slice_name}.h5", table)
    nodes.finish(part)
    return node_id


def _synthetic_straight_tracks_job(
    experiment: Path,
    components: dict,
    devices: dict,
    layout,
    seed: int,
    n_events: int,
    seed_tag: str,
    *,
    drop_dut_event: int | None = None,
) -> dict[str, str]:
    """Generate straight particle tracks through all 8 layers, discretize via
    `table_from_deposits`, and write deposit + reconstruction.<slot> nodes."""
    rng = np.random.default_rng(seed)
    slots = [placed.name for placed in layout.slots]
    dep_node = _make_deposit_node(experiment, seed_tag, components)
    chain_map: dict[str, str] = {"deposit": dep_node}

    # Draw slopes ~ 1.0 mrad (matching toy/MIP_telescope) from a small source
    # spot so tracks cross ~1-2 pixels per 40 mm layer gap and decorrelate
    # sub-pixel phases across the 8 aligned TAICHU3 planes while staying inside
    # the 1500 x 1500 um active area.
    x0 = rng.uniform(-50.0, 50.0, size=n_events)
    y0 = rng.uniform(-50.0, 50.0, size=n_events)
    kx = rng.normal(0.0, 1.0e-3, size=n_events)
    ky = rng.normal(0.0, 1.0e-3, size=n_events)
    # Clip extreme tails so synthetic tracks stay comfortably inside the sensor.
    kx = np.clip(kx, -1.2e-3, 1.2e-3)
    ky = np.clip(ky, -1.2e-3, 1.2e-3)

    event_records: list[EventDeposits] = []
    for ev in range(n_events):
        det_list: list[str] = []
        xs: list[float] = []
        ys: list[float] = []
        zs: list[float] = []
        ts: list[float] = []
        es: list[float] = []
        pairs: list[float] = []
        for placed in layout.slots:
            if (
                drop_dut_event is not None
                and ev == drop_dut_event
                and placed.name == "dut1"
            ):
                continue
            z_mid = placed.front[2] + (
                placed.l_z / 2.0 if placed.facing == "upstream" else -placed.l_z / 2.0
            )
            wx = float(x0[ev] + kx[ev] * z_mid)
            wy = float(y0[ev] + ky[ev] * z_mid)
            lx, ly, lz = placed.to_device(wx, wy, z_mid)
            det_list.append(placed.name)
            xs.append(lx)
            ys.append(ly)
            zs.append(lz)
            ts.append(0.0)
            es.append(0.006)
            pairs.append(1600.0)
        event_records.append(
            EventDeposits(ev, det_list, xs, ys, zs, ts, es, pairs=pairs)
        )

    deposits = Deposits(
        n_events, {s: (None, None) for s in slots}, "any", None, event_records
    )
    for slot in slots:
        table = table_from_deposits(deposits, slot, devices[slot])
        chain_map[f"reconstruction.{slot}"] = _make_reco_node(
            experiment, slot, seed_tag, table
        )
    return chain_map


def test_telescope_command_runs_the_chain() -> None:
    assert APPLICATIONS["telescope"] == "raser_bench.telescope:Telescope"
    parser = build_parser()
    parsed = parser.parse_args(["telescope", "TAICHU3", "--dry-run"])
    assert parsed.det_name == "TAICHU3"


def test_importing_telescope_loads_no_heavy_scientific_runtimes() -> None:
    script = (
        "import sys\n"
        "import raser_bench.telescope\n"
        "loaded = [m for m in ('ROOT', 'g4ppyy', 'devsim') if m in sys.modules]\n"
        "assert not loaded, loaded\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", script],
        env={**os.environ, "PYTHONPATH": str(SOURCE_ROOT)},
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr


def test_example_config_runs_the_deposit_tier_and_the_signal_tier_runs_the_whole_chain() -> (
    None
):
    parsed = workflow.read_config(TELESCOPE_WORKFLOW, EXAMPLE_CONFIG.parent)
    assert parsed["scan"] == {}

    with project_root_context(None, Telescope.components):
        deposit_flow = workflow.of_run(TELESCOPE_WORKFLOW, parsed["set"])
        _, files = workflow._point(deposit_flow, {"det_name": "TAICHU3"}, parsed["set"])
    slots = list(Telescope.devices)
    # The deposit tier: the deposits, and a reconstruction of each slot reading them.
    assert [piece.name for piece in deposit_flow.slices] == [
        "deposit",
        *(f"reconstruction.{slot}" for slot in slots),
    ]
    assert set(deposit_flow.idle) == {
        "field",
        "current",
        "readout",
        "digitizer",
        "trigger",
        "reconstruction.threshold",
        "reconstruction.amplitude_threshold",
        *(f"reconstruction.{slot}.{key}" for slot in slots for key in ("threshold", "amplitude_threshold")),
        "reconstruction.fractions",
        "reconstruction.edge",
        "reconstruction.charge_threshold_fC",
        "reconstruction.seed_charge_threshold_fC",
    }
    assert files["source"]["name"] == "MIP_telescope"

    # The signal tier: every slot runs field, current, readout, digitizer and trigger.
    signal_flow = workflow.of_run(
        TELESCOPE_WORKFLOW, {**parsed["set"], "reconstruction.hits": "signal"}
    )
    names = {piece.name for piece in signal_flow.slices}
    for slot in slots:
        assert {
            f"field.{slot}",
            f"current.{slot}",
            f"readout.{slot}",
            f"digitizer.{slot}",
            f"trigger.{slot}",
            f"reconstruction.{slot}",
        } <= names


@pytest.mark.parametrize("bad_plots", [None, True, False, -1, 1.5, "10"])
def test_analysis_plots_validation_rejects_invalid_values(
    tmp_path: Path, bad_plots
) -> None:
    cfg = json.loads(EXAMPLE_CONFIG.read_text(encoding="utf-8"))
    cfg["analysis"]["plots"] = bad_plots
    (tmp_path / "config.json").write_text(json.dumps(cfg), encoding="utf-8")

    with pytest.raises(ValueError, match=r"analysis\.plots"):
        telescope_analysis.settings_of(tmp_path)


def test_role_mapping_maps_tested_to_dut_and_reference_to_reference() -> None:
    specs = {
        "ref1": Slot(REFERENCE, "TAICHU3"),
        "dut1": Slot(TESTED),
        "dut2": Slot(),
        "ref2": Slot(REFERENCE, "TAICHU3"),
    }
    mapped = telescope_analysis.roles_of(["ref1", "dut1", "dut2", "ref2"], specs)
    assert mapped == {
        "ref1": "reference",
        "dut1": "dut",
        "dut2": "dut",
        "ref2": "reference",
    }


def test_telescope_analysis_end_to_end_outputs_and_theoretical_residual_sigma(
    tmp_path: Path,
) -> None:
    taichu3, g4setup = _load_taichu3_and_setup()
    slots = list(Telescope.devices)
    components = {
        "g4setup": g4setup,
        **{slot: {"device": taichu3} for slot in slots},
    }
    devices = telescope_analysis.devices_of(components, slots)
    layout = layout_of(devices, g4setup)

    experiment = tmp_path / "telescope"
    experiment.mkdir()

    # Two jobs of 2000 events each (4000 total; 1 unselected event in job 0 to test selection_rate).
    chain0 = _synthetic_straight_tracks_job(
        experiment,
        components,
        devices,
        layout,
        seed=101,
        n_events=2000,
        seed_tag="job0",
        drop_dut_event=7,
    )
    chain1 = _synthetic_straight_tracks_job(
        experiment,
        components,
        devices,
        layout,
        seed=202,
        n_events=2000,
        seed_tag="job1",
    )
    jobs = [(experiment, chain0), (experiment, chain1)]

    out_dir = tmp_path / "analysis_node"
    error = telescope_analysis.write_point(jobs, components, drawn=3, folder=out_dir)

    assert error is None
    assert (out_dir / "events.h5").is_file()
    assert (out_dir / "result.json").is_file()

    # Check plots: 3 track plots and 2 DUT residual plots.
    plots_dir = out_dir / "plots"
    assert sorted(p.name for p in plots_dir.glob("track_*.png")) == [
        "track_job0_0.png",
        "track_job0_1.png",
        "track_job0_2.png",
    ]
    assert sorted(p.name for p in plots_dir.glob("residual_*.png")) == [
        "residual_dut1.png",
        "residual_dut2.png",
    ]

    result = json.loads((out_dir / "result.json").read_text(encoding="utf-8"))
    assert result["events"] == 4000
    assert result["selected"] == 3999
    assert result["selection_rate"] == pytest.approx(3999 / 4000, abs=1e-12)
    assert result["slots"] == slots
    assert result["roles"] == [
        "reference",
        "reference",
        "reference",
        "dut",
        "dut",
        "reference",
        "reference",
        "reference",
    ]
    assert set(result["residual"]) == {"dut1", "dut2"}

    # Theoretical residual RMS for pixel discretization p / sqrt(12) plus 6-layer
    # OLS reference-track extrapolation uncertainty:
    #   sigma_res(z_d) = sqrt(sigma_DUT^2 + sigma_track(z_d)^2)
    # where sigma_track(z_d)^2 = sigma_ref^2 * (1/N_ref + (z_d - z_bar)^2 / S_zz).
    p = float(taichu3["p_x"])
    sigma_pixel = p / math.sqrt(12.0)
    z_all = np.array([placed.front[2] + placed.l_z / 2.0 for placed in layout.slots])
    ref_mask = np.array([r == "reference" for r in result["roles"]])
    z_ref = z_all[ref_mask]
    z_mean = float(z_ref.mean())
    s_zz = float(np.sum((z_ref - z_mean) ** 2))

    with h5py.File(out_dir / "events.h5", "r") as h5:
        assert list(h5.attrs["slots"]) == slots
        assert list(h5.attrs["roles"]) == result["roles"]
        assert h5["job"].shape == (3999,)
        assert set(np.unique(h5["job"][:]).tolist()) == {0, 1}
        assert h5["event"].shape == (3999,)
        assert h5["residual_x"].shape == (3999, 8)
        assert h5["residual_y"].shape == (3999, 8)
        for dut_slot in ("dut1", "dut2"):
            s_idx = slots.index(dut_slot)
            z_d = float(z_all[s_idx])
            sigma_track_sq = (sigma_pixel**2) * (
                1.0 / len(z_ref) + (z_d - z_mean) ** 2 / s_zz
            )
            expected_sigma = math.sqrt(sigma_pixel**2 + sigma_track_sq)
            for axis in ("x", "y"):
                residuals = h5[f"residual_{axis}"][:, s_idx]
                sample_std = float(np.std(residuals))
                # Sample standard deviation matches sqrt(sigma_DUT^2 + sigma_track^2) within 3%.
                assert sample_std == pytest.approx(expected_sigma, rel=0.03)
                fit = result["residual"][dut_slot][axis]
                assert "error" not in fit
                assert fit["events"] == 3999
                # For a platykurtic uniform-pixel + track-extrapolation residual distribution,
                # the truncated-Gaussian core fit is positive, centered, and on the same scale.
                assert 0.9 * expected_sigma < fit["sigma68"] < 1.35 * expected_sigma
                assert fit["sigma"] > 0.0
                assert abs(fit["mean"]) < 0.5


def test_telescope_analysis_handles_zero_selected_events_gracefully(
    tmp_path: Path,
) -> None:
    taichu3, g4setup = _load_taichu3_and_setup()
    slots = list(Telescope.devices)
    components = {
        "g4setup": g4setup,
        **{slot: {"device": taichu3} for slot in slots},
    }
    devices = telescope_analysis.devices_of(components, slots)
    # A point whose events crossed no layer: empty events are a result, not an error.
    empty = Deposits(0, {slot: (None, None) for slot in slots}, "any", None, [])
    experiment = tmp_path / "telescope"
    experiment.mkdir()

    dep_node = _make_deposit_node(experiment, "empty", components)
    chain_map: dict[str, str] = {"deposit": dep_node}
    for slot in slots:
        chain_map[f"reconstruction.{slot}"] = _make_reco_node(
            experiment, slot, "empty", table_from_deposits(empty, slot, devices[slot])
        )

    out_dir = tmp_path / "empty_analysis"
    error = telescope_analysis.write_point(
        [(experiment, chain_map)], components, drawn=5, folder=out_dir
    )

    assert error is not None
    result = json.loads((out_dir / "result.json").read_text(encoding="utf-8"))
    assert result["events"] == 0
    assert result["selected"] == 0
    assert result["selection_rate"] is None
    assert "error" in result["residual"]["dut1"]["x"]
    assert "error" in result["residual"]["dut2"]["y"]
    with h5py.File(out_dir / "events.h5", "r") as h5:
        assert h5["event"].shape == (0,)
        assert h5["residual_x"].shape == (0, 8)
    assert not list((out_dir / "plots").glob("*.png"))


def _generation(root, view=False):
    """The generation of the views of a run of the experiment `root`, made
    the first time; with `view`, its folder."""
    pointer = root / ".views" / ".seed_1"
    if not pointer.is_symlink():
        with workflow.views_lock(root):
            workflow._new_generation(root, "seed_1")
    return root / ".views" / os.readlink(pointer) if view else os.readlink(pointer)


def test_telescope_collect_multi_point_scan_writes_views_and_trend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    taichu3, g4setup = _load_taichu3_and_setup()
    slots = list(Telescope.devices)
    components = {
        "g4setup": g4setup,
        **{slot: {"device": taichu3} for slot in slots},
    }
    devices = telescope_analysis.devices_of(components, slots)
    layout = layout_of(devices, g4setup)

    experiment = tmp_path / "TAICHU3" / "telescope"
    experiment.mkdir(parents=True)
    shutil.copyfile(EXAMPLE_CONFIG, experiment / "config.json")

    point_chains = {}
    for idx, voltage in enumerate((-50.0, -100.0)):
        point_name = f"dut1_voltage_{int(voltage)}"
        point_chains[point_name] = (
            {"field.dut1.voltage": voltage},
            [
                (
                    experiment,
                    _synthetic_straight_tracks_job(
                        experiment,
                        components,
                        devices,
                        layout,
                        seed=300 + idx,
                        n_events=300,
                        seed_tag=point_name,
                    ),
                )
            ],
        )

    monkeypatch.setattr(
        telescope_analysis,
        "jobs_of_points",
        lambda root, generation: [
            (name, values, jobs, []) for name, (values, jobs) in sorted(point_chains.items())  # in the order of the table
        ],
    )
    monkeypatch.setattr(workflow, "_commit", lambda: "testcommit")
    monkeypatch.setitem(workflow.WORKFLOWS, "telescope", Telescope.workflow())
    # the table of the run lists the finished nodes of the jobs of each point
    rows = {
        name: {
            "values": values,
            "nodes": {piece: [chain[piece] for _, chain in jobs] for piece in jobs[0][1]},
        }
        for name, (values, jobs) in point_chains.items()
    }
    generation = _generation(experiment)
    table = workflow._table_node(experiment, rows) / "points.json"
    assert workflow.show(experiment, generation, [(("points.json",), table)])
    assert sorted(workflow.complete_points(experiment, generation)) == sorted(point_chains)

    telescope_analysis.collect(experiment, generation)

    view = _generation(experiment, view=True)
    latest = experiment / ".views" / "current"
    assert os.readlink(latest) == generation
    # the table of the published generation names the analysis node of each point
    published = json.loads((experiment / "points.json").read_text(encoding="utf-8"))
    assert {name: row["nodes"]["analysis"] for name, row in published.items()} == {
        name: (view / "points" / name / "analysis").resolve().name
        for name in point_chains
    }
    assert (experiment / "points.json").resolve() != table.resolve()
    assert (experiment / "analysis").resolve() == (view / "analysis").resolve()
    for name in point_chains:
        assert (view / "points" / name / "analysis" / "result.json").is_file()
        assert (view / "points" / name / "analysis" / "events.h5").is_file()
    # the points side by side are a node of their own, which the generation links to
    assert (view / "analysis").resolve().parent == (
        experiment / "nodes" / "across"
    ).resolve()
    points_json = view / "analysis" / "points.json"
    assert points_json.is_file()
    rows = json.loads(points_json.read_text(encoding="utf-8"))
    assert len(rows) == 2
    assert {row["field.dut1.voltage"] for row in rows} == {-50.0, -100.0}
    assert (view / "analysis" / "plots" / "trend.png").is_file()


def test_telescope_gaussian_cluster_residuals_match_analytic_extrapolation_formula(
    tmp_path: Path,
) -> None:
    """With Gaussian per-layer hit resolutions (sigma_ref, sigma_dut), the fitted
    core sigma from result.json matches sqrt(sigma_dut^2 + sigma_track(z_d)^2)."""
    taichu3, g4setup = _load_taichu3_and_setup()
    slots = list(Telescope.devices)
    components = {
        "g4setup": g4setup,
        **{slot: {"device": taichu3} for slot in slots},
    }
    devices = telescope_analysis.devices_of(components, slots)
    layout = layout_of(devices, g4setup)
    roles = telescope_analysis.roles_of(slots)

    n_events = 3000
    sigma_ref = 4.0
    sigma_dut = 6.0
    rng = np.random.default_rng(777)
    x0 = rng.uniform(-100.0, 100.0, size=n_events)
    y0 = rng.uniform(-100.0, 100.0, size=n_events)
    kx = rng.normal(0.0, 1.0e-3, size=n_events)
    ky = rng.normal(0.0, 1.0e-3, size=n_events)

    experiment = tmp_path / "telescope_gauss"
    experiment.mkdir()
    dep_node = _make_deposit_node(experiment, "gauss", components)
    chain_map: dict[str, str] = {"deposit": dep_node}
    for placed in layout.slots:
        z_mid = placed.front[2] + placed.l_z / 2.0
        sig = sigma_ref if roles[placed.name] == "reference" else sigma_dut
        cx = x0 + kx * z_mid + rng.normal(0.0, sig, size=n_events) + placed.l_x / 2.0
        cy = y0 + ky * z_mid + rng.normal(0.0, sig, size=n_events) + placed.l_y / 2.0
        table = EventTable(
            electrodes=[],
            threshold=0.0,
            amplitude_threshold=0.0,
            fractions=(),
            edges=[],
            columns={
                "event": np.arange(n_events, dtype="int64"),
                "selected": np.ones(n_events, dtype=bool),
                "clusters": np.ones(n_events, dtype="int64"),
                "cluster_x": cx,
                "cluster_y": cy,
                "cluster_pixels": np.ones(n_events, dtype="int64"),
                "cluster_seed": np.zeros(n_events, dtype="int64"),
            },
            hits="deposit",
        )
        chain_map[f"reconstruction.{placed.name}"] = _make_reco_node(
            experiment, placed.name, "gauss", table
        )

    out_dir = tmp_path / "gauss_analysis"
    assert (
        telescope_analysis.write_point(
            [(experiment, chain_map)], components, drawn=0, folder=out_dir
        )
        is None
    )
    result = json.loads((out_dir / "result.json").read_text(encoding="utf-8"))

    z_all = np.array([placed.front[2] + placed.l_z / 2.0 for placed in layout.slots])
    z_ref = z_all[[roles[s] == "reference" for s in slots]]
    z_mean = float(z_ref.mean())
    s_zz = float(np.sum((z_ref - z_mean) ** 2))
    for dut_slot in ("dut1", "dut2"):
        z_d = float(z_all[slots.index(dut_slot)])
        sigma_track_sq = (sigma_ref**2) * (
            1.0 / len(z_ref) + (z_d - z_mean) ** 2 / s_zz
        )
        expected = math.sqrt(sigma_dut**2 + sigma_track_sq)
        for axis in ("x", "y"):
            fit = result["residual"][dut_slot][axis]
            assert fit["sigma"] == pytest.approx(expected, abs=4.0 * fit["sigma_error"])


@pytest.mark.geant4
@pytest.mark.root
def test_telescope_geant4_deposit_tier_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real Geant4 8-layer TAICHU3 telescope end-to-end run in the deposit tier."""
    from raser.cli.raser import main

    work_dir = tmp_path / "work"
    exp_dir = work_dir / "TAICHU3" / "telescope"
    exp_dir.mkdir(parents=True)
    cfg = json.loads(EXAMPLE_CONFIG.read_text(encoding="utf-8"))
    cfg["deposit"]["g4setup"] = "telescope"
    cfg["deposit"]["events_per_job"] = 40
    cfg["deposit"]["plots"] = 0
    cfg["analysis"]["plots"] = 2
    (exp_dir / "config.json").write_text(json.dumps(cfg), encoding="utf-8")

    work_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.chdir(work_dir)
    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)
    monkeypatch.delenv("RASER_COMPONENT_PATH", raising=False)

    assert main(["telescope", "TAICHU3", "-s", "1"]) == 0

    analysis_view = exp_dir / "analysis"
    assert (analysis_view / "events.h5").is_file()
    with h5py.File(analysis_view / "events.h5", "r") as events_file:
        for col in (
            "job",
            "event",
            "kx",
            "ky",
            "bx",
            "by",
            "chi2",
            "x",
            "y",
            "residual_x",
            "residual_y",
        ):
            assert col in events_file
    result = json.loads((analysis_view / "result.json").read_text(encoding="utf-8"))
    assert result["events"] == 40
    assert result["selected"] > 0
    assert set(result["residual"]) == {"dut1", "dut2"}
    assert result["slots"] == list(Telescope.devices)


def test_b06_zero_spread_residuals_produce_degenerate_stats_without_crashing(
    tmp_path: Path,
) -> None:
    """B06: Zero-spread telescope job (e.g. direction_sigma_mrad = 0, MAD == 0)
    records degenerate per-axis stats instead of raising ValueError in core_width,
    while preserving valid stats on the other axis when only one axis has zero spread."""
    from raser.core.analysis.tracking import residual_widths, track_events

    taichu3, g4setup = _load_taichu3_and_setup()
    slots = list(Telescope.devices)
    components = {
        "g4setup": g4setup,
        **{slot: {"device": taichu3} for slot in slots},
    }
    devices = telescope_analysis.devices_of(components, slots)
    layout = layout_of(devices, g4setup)
    roles = telescope_analysis.roles_of(slots)

    # 1) Both axes zero-spread (all 20 tracks straight through centre pixel, identical residuals == 0)
    experiment = tmp_path / "zero_spread"
    experiment.mkdir()
    chain: dict[str, str] = {"deposit": "dep_zero_0000"}
    dep_dir = experiment / "nodes" / "deposit" / "dep_zero_0000"
    dep_dir.mkdir(parents=True)
    n_events = 25
    events = np.arange(n_events, dtype="int64")
    for placed in layout.slots:
        slot = placed.name
        node_id = f"reco_zero_{slot}"
        node_dir = experiment / "nodes" / "reconstruction" / node_id
        node_dir.mkdir(parents=True)
        dev = devices[slot]
        cx = np.full(n_events, 0.5 * float(dev.l_x), dtype="float64")
        cy = np.full(n_events, 0.5 * float(dev.l_y), dtype="float64")
        table = EventTable(
            electrodes=[],
            threshold=0.0,
            amplitude_threshold=0.0,
            fractions=(),
            edges=[],
            columns={
                "event": events,
                "selected": np.ones(n_events, dtype=bool),
                "clusters": np.ones(n_events, dtype="int64"),
                "cluster_x": cx,
                "cluster_y": cy,
                "cluster_pixels": np.ones(n_events, dtype="int64"),
                "cluster_seed": np.zeros(n_events, dtype="int64"),
            },
            hits="deposit",
        )
        write_event_table(node_dir / f"reconstruction.{slot}.h5", table)
        chain[f"reconstruction.{slot}"] = node_id

    out_dir = tmp_path / "analysis_zero"
    error = telescope_analysis.write_point(
        [(experiment, chain)], components, drawn=2, folder=out_dir
    )
    assert error is not None
    assert (out_dir / "events.h5").is_file()
    result = json.loads((out_dir / "result.json").read_text(encoding="utf-8"))
    assert result["events"] == n_events
    assert result["selected"] == n_events
    for dut_slot in ("dut1", "dut2"):
        for axis in ("x", "y"):
            fit = result["residual"][dut_slot][axis]
            assert fit["events"] == n_events
            assert fit["degenerate"] is True
            assert fit["sigma"] == 0.0
            assert "sigma68" in fit and "std" in fit and "error" in fit
        assert (out_dir / "plots" / f"residual_{dut_slot}.png").is_file()

    # 2) Single-axis degenerate (x constant == 0, y Gaussian spread) -> y still fits normally
    rng = np.random.default_rng(7)
    placements = {}
    hits = {}
    for placed in layout.slots:
        slot = placed.name
        dev = devices[slot]
        placements[slot] = telescope_analysis.Placement(
            [placed.front[0], placed.front[1], placed.front[2]],
            placed.facing,
            placed.rotation_z,
            placed.l_x,
            placed.l_y,
            placed.l_z,
            float(dev.p_x),
            float(dev.p_y),
        )
        y_noise = (
            rng.normal(0.0, 5.0, size=100) if roles[slot] == "dut" else np.zeros(100)
        )
        hits[slot] = telescope_analysis.SlotHits(
            np.arange(100, dtype="int64"),
            np.ones(100, dtype="int64"),
            np.full(100, 0.5 * float(dev.l_x)),
            0.5 * float(dev.l_y) + y_noise,
        )
    mixed_tracks = track_events(hits, placements, roles)
    mixed_widths = residual_widths([mixed_tracks])
    assert mixed_widths["dut1"]["x"]["degenerate"] is True
    assert "error" not in mixed_widths["dut1"]["y"]
    assert mixed_widths["dut1"]["y"]["sigma"] == pytest.approx(5.0, abs=1.5)


def test_n03_telescope_collects_track_plots_across_multiple_jobs(
    tmp_path: Path,
) -> None:
    """N03: analysis.plots collects up to the requested number of track plots
    across multiple jobs in order, distinguishing job index in filenames."""
    taichu3, g4setup = _load_taichu3_and_setup()
    slots = list(Telescope.devices)
    components = {
        "g4setup": g4setup,
        **{slot: {"device": taichu3} for slot in slots},
    }
    devices = telescope_analysis.devices_of(components, slots)
    layout = layout_of(devices, g4setup)

    experiment = tmp_path / "multi_job_plots"
    experiment.mkdir()
    # Job 0 has 1 selected event (event 0); job 1 has 9 selected events (events 0..8).
    chain0 = _synthetic_straight_tracks_job(
        experiment, components, devices, layout, seed=11, n_events=1, seed_tag="j0"
    )
    chain1 = _synthetic_straight_tracks_job(
        experiment, components, devices, layout, seed=22, n_events=9, seed_tag="j1"
    )
    out_dir = tmp_path / "analysis_plots"
    telescope_analysis.write_point(
        [(experiment, chain0), (experiment, chain1)],
        components,
        drawn=5,
        folder=out_dir,
    )
    names = sorted(p.name for p in (out_dir / "plots").glob("track_*.png"))
    assert names == [
        "track_job0_0.png",
        "track_job1_0.png",
        "track_job1_1.png",
        "track_job1_2.png",
        "track_job1_3.png",
    ]


def _mark_slot_empty(
    experiment: Path, chain: dict[str, str], slot: str, tag: str, events: int = 0
) -> None:
    """Make `slot` a slot that saw nothing: its reconstruction node finished
    with zero events and left no table, as the stage does (or, with another
    `events`, a node that claims events and lost its table)."""
    name = f"reconstruction.{slot}"
    inputs = {"slice": name, "seed_tag": tag}
    node_id = nodes.node_of(inputs)
    part = nodes.start(
        nodes.node_dir(experiment, "reconstruction", node_id),
        name,
        inputs,
        {"code": "test", "job": {"master_seed": 1, "index": 0}},
    )
    nodes.finish(part, notes={"events": events})
    chain[name] = node_id


def _write_job_deposits(experiment: Path, chain: dict[str, str], n_events: int):
    """A deposit file of `n_events` events, each in ref1, in the deposit node."""
    events = [
        EventDeposits(ev, ["ref1"], [1.0], [1.0], [1.0], [0.0], [0.006], pairs=[1.0])
        for ev in range(n_events)
    ]
    deposits = Deposits(n_events, {"ref1": (None, None)}, "any", None, events)
    folder = nodes.node_dir(experiment, "deposit", chain["deposit"])
    write_deposits(str(folder / "deposit.h5"), deposits)


def test_a_slot_that_saw_nothing_keeps_the_events_of_the_others_unselected(
    tmp_path: Path,
) -> None:
    """A slot whose node finished with zero events and no table takes part
    empty: the events of the other slots stay in the denominator and none is
    selected; a file missing without that mark stops the analysis; a job
    where every slot saw nothing adds no event, whatever it deposited."""
    taichu3, g4setup = _load_taichu3_and_setup()
    slots = list(Telescope.devices)
    components = {"g4setup": g4setup, **{slot: {"device": taichu3} for slot in slots}}
    devices = telescope_analysis.devices_of(components, slots)
    layout = layout_of(devices, g4setup)
    experiment = tmp_path / "telescope"
    experiment.mkdir()
    full = _synthetic_straight_tracks_job(
        experiment, components, devices, layout, seed=11, n_events=40, seed_tag="a"
    )
    chain = dict(full)
    _mark_slot_empty(experiment, chain, "dut2", "one")

    out = tmp_path / "one_empty"
    error = telescope_analysis.write_point([(experiment, chain)], components, 0, out)
    result = json.loads((out / "result.json").read_text(encoding="utf-8"))
    assert result["events"] == 40
    assert result["selected"] == 0
    assert result["selection_rate"] == 0.0
    assert error is not None and "dut2.x" in error

    # with dut2 there, the same events are selected: the empty slot cost them
    whole = json.loads(
        (
            _written(telescope_analysis, [(experiment, full)], components, tmp_path)
            / "result.json"
        ).read_text(encoding="utf-8")
    )
    assert whole["events"] == 40 and whole["selected"] > 0

    lost = dict(full)
    lost["reconstruction.dut2"] = "no_such_node"
    _write_job_deposits(experiment, lost, 40)
    with pytest.raises(FileNotFoundError, match="recorded 40 events"):
        telescope_analysis.write_point(
            [(experiment, lost)], components, 0, tmp_path / "lost"
        )

    claimed = dict(full)
    _mark_slot_empty(experiment, claimed, "dut2", "claimed", events=40)
    with pytest.raises(FileNotFoundError, match="recorded 40 events"):
        telescope_analysis.write_point(
            [(experiment, claimed)], components, 0, tmp_path / "claimed"
        )

    silent = {"deposit": full["deposit"]}
    for slot in slots:
        _mark_slot_empty(experiment, silent, slot, "all")
    out = tmp_path / "silent"
    telescope_analysis.write_point([(experiment, silent)], components, 0, out)
    result = json.loads((out / "result.json").read_text(encoding="utf-8"))
    assert result["events"] == 0
    assert result["selection_rate"] is None


def _written(module, jobs, components, tmp_path: Path) -> Path:
    out = tmp_path / "whole"
    module.write_point(jobs, components, 0, out)
    return out


def test_points_json_keeps_unfitted_axes_and_the_trend_draws_only_fits(
    tmp_path: Path,
) -> None:
    """points.json keeps the events and the reason of an axis without a fit,
    degenerate ones included; the trend is drawn only from fits with an
    error bar, and not at all when no point has one."""
    fitted = {"events": 50, "sigma": 7.0, "sigma_error": 0.7, "sigma68": 7.1}
    flat = {"events": 25, "degenerate": True, "sigma": 0.0, "error": "no spread"}
    few = {"events": 1, "error": "too few"}

    def result(dut1_x):
        return {
            "events": 60,
            "selected": 50,
            "selection_rate": 50 / 60,
            "residual": {"dut1": {"x": dut1_x, "y": fitted}},
        }

    points = [
        ("v50", {"field.dut1.voltage": -50.0}),
        ("v100", {"field.dut1.voltage": -100.0}),
    ]
    out = tmp_path / "mixed"
    telescope_analysis.write_points(points, [result(fitted), result(flat)], out)
    rows = json.loads((out / "points.json").read_text(encoding="utf-8"))
    assert rows[0]["residual"]["dut1"]["x"] == fitted
    assert rows[1]["residual"]["dut1"]["x"] == flat
    assert (out / "plots" / "trend.png").is_file()

    none = {"events": 1, "error": "too few"}
    out = tmp_path / "unfitted"
    telescope_analysis.write_points(
        points,
        [
            {**result(few), "residual": {"dut1": {"x": few, "y": none}}},
            {**result(flat), "residual": {"dut1": {"x": flat, "y": none}}},
        ],
        out,
    )
    rows = json.loads((out / "points.json").read_text(encoding="utf-8"))
    assert rows[0]["residual"]["dut1"] == {"x": few, "y": none}
    assert not (out / "plots" / "trend.png").exists()

    bare = {"events": 30, "sigma": 5.0, "sigma68": 5.0}
    out = tmp_path / "no_error_bar"
    telescope_analysis.write_points(
        points,
        [{**result(bare), "residual": {"dut1": {"x": bare, "y": bare}}}] * 2,
        out,
    )
    assert not (out / "plots" / "trend.png").exists()


def test_telescope_second_collect_failing_midway_keeps_published_views_consistent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    taichu3, g4setup = _load_taichu3_and_setup()
    slots = list(Telescope.devices)
    components = {
        "g4setup": g4setup,
        **{slot: {"device": taichu3} for slot in slots},
    }
    devices = telescope_analysis.devices_of(components, slots)
    layout = layout_of(devices, g4setup)

    experiment = tmp_path / "TAICHU3" / "telescope"
    experiment.mkdir(parents=True)
    shutil.copyfile(EXAMPLE_CONFIG, experiment / "config.json")

    names = ("dut1_voltage_-100", "dut1_voltage_-50")
    point_chains: dict[str, tuple[dict[str, float], list[tuple[Path, dict[str, str]]]]] = {}
    for idx, (point_name, voltage) in enumerate(zip(names, (-100.0, -50.0))):
        jobs = [
            (
                experiment,
                _synthetic_straight_tracks_job(
                    experiment,
                    components,
                    devices,
                    layout,
                    seed=400 + idx * 10 + j,
                    n_events=300,
                    seed_tag=f"{point_name}_j{j}",
                ),
            )
            for j in range(2)
        ]
        point_chains[point_name] = ({"field.dut1.voltage": voltage}, jobs)

    def snapshot(count: int):
        return [(name, point_chains[name][0], point_chains[name][1][:count], []) for name in names]

    rows = {
        name: {
            "values": point_chains[name][0],
            "nodes": {piece: [chain[piece] for _, chain in point_chains[name][1][:1]] for piece in point_chains[name][1][0][1]},
        }
        for name in names
    }
    generation = _generation(experiment)
    table = workflow._table_node(experiment, rows) / "points.json"
    assert workflow.show(experiment, generation, [(("points.json",), table)])

    monkeypatch.setattr(workflow, "_commit", lambda: "testcommit")
    monkeypatch.setitem(workflow.WORKFLOWS, "telescope", Telescope.workflow())
    monkeypatch.setattr(telescope_analysis, "complete_points", lambda root, gen: list(names))
    monkeypatch.setattr(workflow, "complete_points", lambda root, gen, pieces=None: list(names))
    monkeypatch.setattr(telescope_analysis, "jobs_of_points", lambda root, gen: snapshot(1))

    telescope_analysis.collect(experiment, generation)

    view = _generation(experiment, view=True)
    assert os.readlink(experiment / ".views" / "current") == generation
    first_ids = [(view / "points" / name / "analysis").resolve().name for name in names]
    first_across = (view / "analysis").resolve().name
    assert [
        len(nodes.read(view / "points" / name / "analysis")["inputs"]["jobs"])
        for name in names
    ] == [1, 1]
    assert [row[2] for row in nodes.read(experiment / "analysis")["inputs"]["points"]] == first_ids

    monkeypatch.setattr(telescope_analysis, "jobs_of_points", lambda root, gen: snapshot(2))
    orig_write = telescope_analysis.write_point

    def fail_second(jobs, comps, drawn, folder):
        if jobs == point_chains[names[1]][1]:
            raise RuntimeError("injected telescope point failure")
        return orig_write(jobs, comps, drawn, folder)

    monkeypatch.setattr(telescope_analysis, "write_point", fail_second)
    with pytest.raises(RuntimeError, match="injected telescope point failure"):
        telescope_analysis.collect(experiment, generation)

    assert [
        (view / "points" / name / "analysis").resolve().name for name in names
    ] == first_ids
    assert (view / "analysis").resolve().name == first_across
    assert [
        len(nodes.read(experiment / "points" / name / "analysis")["inputs"]["jobs"])
        for name in names
    ] == [1, 1]
    assert [row[2] for row in nodes.read(experiment / "analysis")["inputs"]["points"]] == first_ids
    assert workflow.publish_latest(experiment, generation, analysed=True)

    monkeypatch.setattr(telescope_analysis, "write_point", orig_write)
    telescope_analysis.collect(experiment, generation)

    second_ids = [
        (view / "points" / name / "analysis").resolve().name for name in names
    ]
    assert second_ids != first_ids
    assert [
        len(nodes.read(experiment / "points" / name / "analysis")["inputs"]["jobs"])
        for name in names
    ] == [2, 2]
    assert [row[2] for row in nodes.read(experiment / "analysis")["inputs"]["points"]] == second_ids
    assert workflow.publish_latest(experiment, generation, analysed=True)

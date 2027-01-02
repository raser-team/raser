import json
import os
import shutil
from pathlib import Path

import h5py
from matplotlib.axes import Axes
import numpy as np
import pytest

from raser.core.trigger.conditions import TriggerCondition
from raser.core.trigger.job import read_trigger_stages
from raser.lifecycle import jobs as jobs_module
from raser.lifecycle import slices as slices_module
from raser.lifecycle import workflow as workflow_module
from raser.lifecycle.slices import Slice
from raser.lifecycle.workflow import Workflow, execute
from raser.stages import trigger as trigger_stage
from raser.core.trigger.job import read_triggered
from raser.stages.digitizer import digitized
from raser.stages.trigger import coincident
from raser.stages.trigger import triggered, triggered_point
from raser.core.readout.waveforms import EventWaveforms
from raser.core.readout.waveforms import append_waveforms
from raser.core.readout.waveforms import write_noise_spectra

SOURCE = Path(__file__).resolve().parents[2] / "src" / "raser"

DT_S = 50e-12
BINS = 200
# the pulse begins at the bin 50, in V
PULSE_V = -0.010
FLAT_V = 0.0


def write_readout(path: Path, amplitudes_V: dict[int, float]) -> None:
    """A readout file of the electrode "a", one event of the pulse of each amplitude [V]."""
    for number, amplitude_V in amplitudes_V.items():
        volts = np.zeros((1, BINS))
        volts[0, 50:] = amplitude_V
        append_waveforms(
            path,
            ["a"],
            DT_S,
            10 * DT_S,
            EventWaveforms(number, 0.0, volts),
            pulse_edge=["falling"],
        )
    write_noise_spectra(path, [0.0, 1e9], [[1e-15, 1e-15]])


def make_kwargs(tmp_path: Path, *names: str) -> dict:
    """The arguments of a slice whose nodes are the folders of tmp_path, one per name."""
    paths = {}
    for name in ("readout", "digitizer", "trigger", *names):
        folder = tmp_path / name
        folder.mkdir(exist_ok=True)
        paths[name] = str(folder)
    return {
        "_node_paths": paths,
        "_files": {
            "digitizer": json.loads(
                (SOURCE / "components/digitizer/toy.json").read_text(encoding="utf-8")
            )
        },
        "device": "toy",
        "sampling_rate_GSps": 20,
        "full_scale_V": 1.0,
        "offset_V": 0.0,
        # No test here asserts digitizer plots; trigger_amplitude is drawn
        # unconditionally by write_triggered.
        "plots": 0,
        "seed": 7,
        "job_index": 0,
        "mode": "edge",
        "source": "CH1",
        "slope": "falling",
        "level_V": -0.002,
        "channels": None,
    }


def _digitize(
    tmp_path: Path, kwargs: dict, amplitudes_V: dict[int, float], position: str | None
) -> None:
    suffix = "" if position is None else f".{position}"
    write_readout(tmp_path / f"readout{suffix}" / f"readout{suffix}.h5", amplitudes_V)
    digitized(kwargs, position)


# Deliberate changes: the level of the condition ignored so that every event is
# recorded, the event index recorded instead of the event number, the trigger
# of another channel read.
def test_the_events_whose_pulse_crosses_the_level_are_recorded(tmp_path: Path) -> None:
    kwargs = make_kwargs(tmp_path)
    _digitize(tmp_path, kwargs, {3: PULSE_V, 5: FLAT_V, 8: PULSE_V}, None)

    assert triggered(kwargs) == {"events": 2}

    record = read_triggered(tmp_path / "trigger" / "trigger.h5")
    # the level is -2 mV, falling; the pulse of 10 mV begins at bin 50
    assert record.event.tolist() == [3, 8]
    assert record.events_seen == 3
    assert record.trigger_time == pytest.approx([50 * DT_S, 50 * DT_S], abs=DT_S)
    assert (tmp_path / "trigger" / "plots" / "trigger_amplitude.png").exists()
    assert not (tmp_path / "digitizer" / "trigger.h5").exists()


def write_noisy_readout(path: Path, events: list[int], pre_window: float) -> None:
    """A readout file of the electrode "a": white noise then a falling pulse."""
    rng = np.random.default_rng(5)
    for number in events:
        volts = rng.normal(0.0, 0.5e-3, (1, BINS))
        volts[0, 100:] = PULSE_V
        append_waveforms(
            path,
            ["a"],
            DT_S,
            pre_window,
            EventWaveforms(number, 0.0, volts),
            pulse_edge=["falling"],
        )


def write_readout_rising(path: Path, events: list[int]) -> None:
    """A readout file of the electrode "a" whose pulse goes rising: the baseline
    is -10 mV and steps to 0 V at bin 50, though pulse_edge says falling."""
    for number in events:
        volts = np.full((1, BINS), -0.010)
        volts[0, 50:] = 0.0
        append_waveforms(
            path,
            ["a"],
            DT_S,
            10 * DT_S,
            EventWaveforms(number, 0.0, volts),
            pulse_edge=["falling"],
        )


# Deliberate change: removing the slope != pulse_edge check in
# stages/trigger.py fails this test.
def test_a_slope_against_the_pulse_edge_is_used_as_written_and_told(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    kwargs = make_kwargs(tmp_path)
    kwargs["slope"] = "rising"
    kwargs["level_V"] = -0.005
    write_readout_rising(tmp_path / "readout" / "readout.h5", [2, 4])
    digitized(kwargs)

    assert triggered(kwargs) == {"events": 2}
    assert read_triggered(tmp_path / "trigger" / "trigger.h5").event.tolist() == [2, 4]
    trigger_path = tmp_path / "trigger" / "trigger.h5"
    lines = capsys.readouterr().out.splitlines()
    notice = (
        f"{trigger_path}: trigger.slope rising is against the pulses of CH1, "
        "which go falling (pulse_edge)"
    )
    assert lines.count(notice) == 1


@pytest.mark.parametrize("slope", ["falling", None])
def test_no_notice_when_the_slope_agrees_with_the_pulse_edge(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], slope: str | None
) -> None:
    kwargs = make_kwargs(tmp_path)
    kwargs["slope"] = slope
    kwargs["level_V"] = -0.002
    # a falling pulse for a falling pulse_edge agrees with the pulses
    _digitize(tmp_path, kwargs, {3: PULSE_V}, None)

    triggered(kwargs)

    assert "against the pulses" not in capsys.readouterr().out


# Deliberate change: the conditions list read for the printed lines although
# the all trigger has no condition; the all mode evaluated as edge.
def test_the_all_mode_records_every_event_of_an_ideal_digitizer(tmp_path: Path) -> None:
    kwargs = make_kwargs(tmp_path)
    kwargs["device"] = "ideal"
    kwargs["_files"]["digitizer"] = json.loads(
        (SOURCE / "components/digitizer/ideal.json").read_text(encoding="utf-8")
    )
    kwargs["sampling_rate_GSps"] = None
    kwargs["full_scale_V"] = None
    kwargs["offset_V"] = None
    kwargs["mode"] = "all"
    kwargs["source"] = None
    kwargs["slope"] = None
    kwargs["level_V"] = None
    _digitize(tmp_path, kwargs, {3: PULSE_V, 5: FLAT_V}, None)

    assert triggered(kwargs) == {"events": 2}

    record = read_triggered(tmp_path / "trigger" / "trigger.h5")
    assert record.event.tolist() == [3, 5]
    assert np.isnan(record.trigger_time).all()
    with h5py.File(tmp_path / "trigger" / "trigger.h5", "r") as file:
        assert file.attrs["mode"] == "all"
    assert not (tmp_path / "trigger" / "plots").exists()


# Deliberate change: the level of each job set on its own, so the jobs of one
# scan point trigger at different levels.
def test_a_scan_point_triggers_every_job_with_one_level(tmp_path: Path, capsys, monkeypatch) -> None:
    jobs = []
    for index in range(2):
        root = tmp_path / f"job{index}"
        root.mkdir()
        kwargs = make_kwargs(root)
        kwargs["slope"] = "falling"
        kwargs["level_V"] = None
        write_noisy_readout(
            root / "readout" / "readout.h5",
            list(range(1 + index * 10, 11 + index * 10)),
            5.0e-9,
        )
        digitized(kwargs)
        jobs.append(kwargs)

    positions = []
    draw = Axes.axvline

    def capture(axis, x, **kwargs):
        if kwargs.get("linestyle") == "--":
            positions.append(x)
        return draw(axis, x, **kwargs)

    monkeypatch.setattr(Axes, "axvline", capture)
    resolved = triggered_point(jobs)

    levels = []
    for index in range(2):
        path = tmp_path / f"job{index}" / "trigger" / "trigger.h5"
        with h5py.File(path, "r") as file:
            levels.append(float(file.attrs["level_V"]))
        assert read_triggered(path).event.size == 10
    assert resolved[1]["level_V"] == levels[0] == levels[1]
    assert resolved[1]["level_from"] == "waveforms"
    assert positions == [level / 1e-3 for level in levels]
    assert levels[0] == float(f"{levels[0]:.3g}")
    assert capsys.readouterr().out.count(f"falling at {levels[0]:.3g} V") == 2


# Deliberate change: a missing trigger.mode answered with a default condition.
def test_a_trigger_section_without_a_mode_is_refused(tmp_path: Path) -> None:
    kwargs = make_kwargs(tmp_path)
    _digitize(tmp_path, kwargs, {1: PULSE_V}, None)
    kwargs["mode"] = None

    with pytest.raises(ValueError, match="no trigger.mode"):
        triggered(kwargs)
    assert not (tmp_path / "trigger" / "trigger.h5").exists()


# Deliberate change: the check of the position dropped.
def test_a_position_without_digitized_waveforms_returns_no_events_and_writes_nothing(
    tmp_path: Path,
) -> None:
    kwargs = make_kwargs(tmp_path, "digitizer.B", "trigger.B")

    assert triggered(kwargs, "B") == {"events": 0}
    assert list((tmp_path / "trigger.B").iterdir()) == []


# Deliberate change: the slice of the position reading digitizer.h5 or writing trigger.h5.
def test_a_position_reads_and_writes_the_files_named_with_it(tmp_path: Path) -> None:
    kwargs = make_kwargs(tmp_path, "readout.A", "digitizer.A", "trigger.A")
    _digitize(tmp_path, kwargs, {1: PULSE_V, 2: FLAT_V}, "A")

    assert triggered(kwargs, "A") == {"events": 1}

    assert read_triggered(tmp_path / "trigger.A" / "trigger.A.h5").event.tolist() == [1]


def _two_positions(
    tmp_path: Path, a: dict[int, float], b: dict[int, float] | None
) -> dict:
    kwargs = make_kwargs(
        tmp_path,
        "readout.A",
        "readout.B",
        "digitizer.A",
        "digitizer.B",
        "trigger.A",
        "trigger.B",
    )
    kwargs["_files"]["trigger"] = json.loads(
        (SOURCE / "components/trigger/coincidence.json").read_text(encoding="utf-8")
    )
    _digitize(tmp_path, kwargs, a, "A")
    if b is not None:
        _digitize(tmp_path, kwargs, b, "B")
    return kwargs


# Deliberate changes: "all" evaluated as "any", only one position read, the
# trigger file written for one position only.
def test_only_the_events_over_the_level_in_both_positions_are_recorded(
    tmp_path: Path,
) -> None:
    kwargs = _two_positions(
        tmp_path,
        {1: PULSE_V, 2: PULSE_V, 3: FLAT_V},
        {1: PULSE_V, 2: FLAT_V, 3: PULSE_V},
    )

    assert coincident(kwargs, ["A", "B"]) == {"events": 1}

    for position in ("A", "B"):
        record = read_triggered(
            tmp_path / f"trigger.{position}" / f"trigger.{position}.h5"
        )
        assert record.event.tolist() == [1]
        assert record.events_seen == 3
    assert (tmp_path / "trigger" / "plots" / "trigger_amplitude.png").exists()


# Deliberate change: the slot of a position without a file counted as hit, or
# the missing file opened.
def test_a_position_without_a_file_is_hit_in_no_event(tmp_path: Path) -> None:
    kwargs = _two_positions(tmp_path, {1: PULSE_V, 2: PULSE_V}, None)

    assert coincident(kwargs, ["A", "B"]) == {"events": 0}

    assert read_triggered(tmp_path / "trigger.A" / "trigger.A.h5").events_seen == 2

    # the same events with any of the slots enough
    kwargs["_files"]["trigger"]["require"] = "any"

    assert coincident(kwargs, ["A", "B"]) == {"events": 2}


# Deliberate change: the component of trigger.device read with .get() and a default.
def test_a_missing_trigger_key_is_named_in_the_error(tmp_path: Path) -> None:
    kwargs = _two_positions(tmp_path, {1: PULSE_V}, {1: PULSE_V})
    del kwargs["_files"]["trigger"]

    with pytest.raises(ValueError, match="trigger"):
        coincident(kwargs, ["A", "B"])


# Deliberate changes: the print removed, or the condition left out of it.
def test_pulses_the_trigger_condition_never_meets_are_told_with_the_condition(
    tmp_path: Path, capsys
) -> None:
    kwargs = make_kwargs(tmp_path)
    _digitize(tmp_path, kwargs, {1: 0.010, 2: 0.010}, None)

    assert triggered(kwargs) == {"events": 0}

    assert (
        f"{tmp_path / 'digitizer' / 'digitizer.h5'}: the trigger recorded 0 of 2 "
        "events: edge CH1 falling at -0.002 V"
    ) in capsys.readouterr().out


# Deliberate change: the path of the first position listed, which has no file.
def test_a_coincidence_that_records_nothing_names_the_first_position_with_a_file(
    tmp_path: Path, capsys
) -> None:
    kwargs = _two_positions(tmp_path, {1: FLAT_V, 2: FLAT_V}, None)

    assert coincident(kwargs, ["B", "A"]) == {"events": 0}

    assert (
        f"{tmp_path / 'digitizer.A' / 'digitizer.A.h5'}: the trigger recorded 0 of 2 "
        "events: the coincidence of trigger.device"
    ) in capsys.readouterr().out


# Deliberate change: triggered_point(..., position=None) skips missing
# digitizer files instead of raising before writing any job.
def test_triggered_point_refuses_missing_digitizer_when_position_is_none(
    tmp_path: Path,
) -> None:
    present = tmp_path / "job_present"
    absent = tmp_path / "job_absent"
    present.mkdir()
    absent.mkdir()
    kw_present = make_kwargs(present)
    kw_absent = make_kwargs(absent)
    _digitize(present, kw_present, {1: PULSE_V}, None)

    with pytest.raises(FileNotFoundError, match="digitizer.h5"):
        triggered_point([kw_present, kw_absent])
    assert not (present / "trigger" / "trigger.h5").exists()


# Deliberate changes: trigger_output ignores shared "trigger" node,
# reconstruction._position_option ignores reconstruction.<pos>.amplitude_threshold,
# or the events of dut cut to those it crossed its trigger level in.
def test_shared_trigger_node_feeds_reconstruction_with_per_slot_amplitude_cut(
    tmp_path: Path,
) -> None:
    from raser.core.reconstruction.event_table import read_event_table
    from raser.stages import reconstruction

    kwargs = make_kwargs(
        tmp_path,
        "readout.ref",
        "readout.dut",
        "digitizer.ref",
        "digitizer.dut",
        "reconstruction.ref",
        "reconstruction.dut",
    )
    kwargs["_files"]["trigger"] = {
        **json.loads(
            (SOURCE / "components/trigger/coincidence.json").read_text(encoding="utf-8")
        ),
        "require": "ref",
    }
    _digitize(tmp_path, kwargs, {1: -0.020, 2: -0.020, 3: FLAT_V}, "ref")
    _digitize(tmp_path, kwargs, {1: -0.020, 2: -0.001, 3: -0.020}, "dut")
    assert coincident(kwargs, ["ref", "dut"]) == {"events": 2}
    # event 2 stays below the -2 mV trigger level at dut
    dut_slot_event = read_trigger_stages(
        tmp_path / "trigger" / "trigger.dut.h5"
    ).slot_event
    assert dut_slot_event is not None and dut_slot_event.tolist() == [1, 3]
    base = {
        **kwargs,
        "det_name": "dev",
        "threshold": 5.0,
        "amplitude_threshold": 5.0,
        "fractions": [0.5],
        "edge": None,
    }
    reconstruction.run(base, "ref")
    reconstruction.run({**base, "reconstruction.dut.amplitude_threshold": 12.0}, "dut")
    ref_t = read_event_table(tmp_path / "reconstruction.ref" / "reconstruction.ref.h5")
    dut_t = read_event_table(tmp_path / "reconstruction.dut" / "reconstruction.dut.h5")
    assert ref_t.columns["event"].tolist() == dut_t.columns["event"].tolist() == [1, 2]
    assert ref_t.columns["selected"].tolist() == [True, True]
    assert dut_t.columns["selected"].tolist() == [True, False]


def test_together_shared_edge_via_real_workflow_job_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real workflow execution shares one edge resolution per job via _job_cache,
    never leaks across jobs or into run.json/node.json, survives in-place same-mtime
    rewrites between jobs, clears on mid-job exception and restarts cleanly, handles
    unhit positions, and leaves standalone triggered() calls uncached."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)
    monkeypatch.setattr(workflow_module, "_commit", lambda: "test-commit")
    monkeypatch.setattr("raser.supports.seeding.seed_generators", lambda seed: None)

    pads = ("A", "B", "C")
    digitizer_file = json.loads(
        (SOURCE / "components/digitizer/toy.json").read_text(encoding="utf-8")
    )
    calls = 0
    real_resolve = trigger_stage.edge_from_digitized_files

    def counting_resolve(paths, condition):
        nonlocal calls
        calls += 1
        return real_resolve(paths, condition)

    monkeypatch.setattr(trigger_stage, "edge_from_digitized_files", counting_resolve)

    state: dict[str, object] = {
        "fail_once_B": False,
        "skip_C": False,
        "captured_caches": [],
    }
    captured_caches: list[dict[object, object]] = []

    def _build_workflow(name: str) -> Workflow:
        def make_readout(pos: str):
            def run(opts: dict) -> dict:
                if state["skip_C"] and pos == "C":
                    return {"events": 0}
                path = Path(trigger_stage.output(opts, f"readout.{pos}"))
                rng = np.random.default_rng(int(opts["seed"]) % (2**31))
                scale = 1.0 + 0.5 * (int(opts["seed"]) % 5)
                for ev in (1, 2):
                    volts = rng.normal(0.0, 0.5e-3 * scale, (1, BINS))
                    if pos == "A":
                        volts[0, 100:] = PULSE_V
                    append_waveforms(
                        path,
                        ["a"],
                        DT_S,
                        40 * DT_S,
                        EventWaveforms(ev, 0.0, volts),
                        pulse_edge=["falling"],
                    )
                return {"events": 2}

            return run

        def make_digitizer(pos: str):
            def run(opts: dict) -> dict:
                if not os.path.exists(trigger_stage.output(opts, f"readout.{pos}")):
                    return {"events": 0}
                return digitized(opts, pos)

            return run

        def make_trigger(pos: str):
            def run(opts: dict) -> dict:
                cache = opts.get("_job_cache")
                if isinstance(cache, dict):
                    captured_caches.append(cache)
                if state["fail_once_B"] and pos == "B":
                    state["fail_once_B"] = False
                    raise RuntimeError("injected trigger failure")
                return triggered(opts, pos, together=pads)

            return run

        dig_keys = (
            "digitizer.device",
            "digitizer.sampling_rate_GSps",
            "digitizer.full_scale_V",
            "digitizer.offset_V",
            "digitizer.plots",
        )
        trig_keys = (
            "trigger.mode",
            "trigger.source",
            "trigger.slope",
            "trigger.level_V",
            "trigger.channels",
            "trigger.plots",
        )
        all_slices = (
            *(Slice(f"readout.{p}", make_readout(p), needs=()) for p in pads),
            *(
                Slice(
                    f"digitizer.{p}",
                    make_digitizer(p),
                    keys=dig_keys,
                    kinds=("digitizer",),
                    needs=(f"readout.{p}",),
                )
                for p in pads
            ),
            *(
                Slice(
                    f"trigger.{p}",
                    make_trigger(p),
                    keys=trig_keys,
                    needs=tuple(f"digitizer.{q}" for q in pads),
                )
                for p in pads
            ),
        )
        return Workflow(
            name=name,
            slices=all_slices,
            keys=dig_keys + trig_keys,
            sections=("digitizer", "trigger"),
            components={"digitizer": "digitizer.device"},
            nullable=("trigger.slope", "trigger.level_V", "trigger.channels"),
            device=False,
        )

    def _run_jobs_sync(workflow: Workflow):
        def run_indexed_jobs(prefix, tail, count, *, indices, **options):
            run_id = tail[tail.index("--run-id") + 1] if "--run-id" in tail else None
            generation = (
                tail[tail.index("--generation") + 1] if "--generation" in tail else None
            )
            job_dir = tail[-1]
            for idx in indices:
                workflow_module._run_job(
                    workflow,
                    {
                        "job_dir": job_dir,
                        "job_index": idx,
                        "run_id": run_id,
                        "generation": generation,
                    },
                )

        monkeypatch.setattr(jobs_module, "run_indexed_jobs", run_indexed_jobs)

    def _write_cfg(folder: Path, name: str) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        cfg = {
            "workflow": name,
            "digitizer": {
                "device": "toy",
                "sampling_rate_GSps": 20,
                "full_scale_V": 0.04,
                "offset_V": -0.01,
                "plots": 0,
            },
            "trigger": {
                "mode": "edge",
                "source": "CH1",
                "slope": None,
                "level_V": None,
                "channels": None,
                "plots": 0,
            },
        }
        (folder / "config.json").write_text(json.dumps(cfg), encoding="utf-8")

    # 1) Two consecutive jobs under identical conditions: 1 shared edge resolution per job.
    wf = _build_workflow("toytrig")
    _run_jobs_sync(wf)
    proj = tmp_path / "toytrig"
    _write_cfg(proj, "toytrig")
    execute(
        wf,
        {
            "jobs": 2,
            "batch": False,
            "mem": 1,
            "seed": 7,
            "dry_run": False,
            "until": None,
            "_entry_command_prefix": ("toytrig",),
        },
    )
    assert calls == 2
    assert len(captured_caches) == 6
    # Job 0 and job 1 got distinct private dicts, both cleared on exit.
    job0_cache, job1_cache = captured_caches[0], captured_caches[3]
    assert job0_cache is not job1_cache
    assert job0_cache == {} and job1_cache == {}

    run_dir = proj / "runs" / "default" / "seed_7"
    record = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    # _job_cache never leaks into run.json or any node.json.
    assert "_job_cache" not in (run_dir / "run.json").read_text(encoding="utf-8")
    for nf in (proj / "nodes").rglob("node.json"):
        assert "_job_cache" not in nf.read_text(encoding="utf-8")

    def _trig_levels(job_idx: int) -> list[float]:
        planned = workflow_module.job_nodes(wf, record, job_idx)
        lvls = []
        for p in pads:
            _, node = planned[f"trigger.{p}"]
            tf = proj / "nodes" / "trigger" / node / f"trigger.{p}.h5"
            with h5py.File(tf, "r") as f:
                lvls.append(float(f.attrs["level_V"]))
        return lvls

    lvls0 = _trig_levels(0)
    lvls1 = _trig_levels(1)
    assert len(set(lvls0)) == 1
    assert len(set(lvls1)) == 1
    assert lvls0[0] != lvls1[0]

    # 2) In-place same-size, same-(atime_ns, mtime_ns) rewrite between jobs:
    #    re-running job 0 recomputes without relying on mtime/ctime.
    planned0 = workflow_module.job_nodes(wf, record, 0)
    dig_b_node = planned0["digitizer.B"][1]
    dig_b_h5 = proj / "nodes" / "digitizer" / dig_b_node / "digitizer.B.h5"
    st_before = os.stat(dig_b_h5)
    with h5py.File(dig_b_h5, "r+") as f:
        f.attrs.modify("offset_V", float(f.attrs["offset_V"]) + 0.002)
    os.utime(dig_b_h5, ns=(st_before.st_atime_ns, st_before.st_mtime_ns))
    st_after = os.stat(dig_b_h5)
    assert st_after.st_size == st_before.st_size
    assert st_after.st_atime_ns == st_before.st_atime_ns
    assert st_after.st_mtime_ns == st_before.st_mtime_ns

    for p in pads:
        slices_module.mark(run_dir, 0, f"trigger.{p}").unlink()
        shutil.rmtree(proj / "nodes" / "trigger" / planned0[f"trigger.{p}"][1])
    (run_dir / "batch" / "job_0.done").unlink(missing_ok=True)
    workflow_module._run_job(
        wf,
        {
            "job_dir": str(run_dir),
            "job_index": 0,
            "run_id": record.get("run_id"),
            "generation": record.get("generation"),
        },
    )
    assert calls == 3
    lvls0_rewritten = _trig_levels(0)
    assert len(set(lvls0_rewritten)) == 1
    assert lvls0_rewritten[0] != lvls0[0]

    # 3) Mid-job exception clears the private container; restarting recomputes cleanly.
    for p in pads:
        slices_module.mark(run_dir, 0, f"trigger.{p}").unlink()
        shutil.rmtree(proj / "nodes" / "trigger" / planned0[f"trigger.{p}"][1])
    (run_dir / "batch" / "job_0.done").unlink(missing_ok=True)
    captured_caches.clear()
    state["fail_once_B"] = True
    with pytest.raises(RuntimeError, match="injected trigger failure"):
        workflow_module._run_job(
            wf,
            {
                "job_dir": str(run_dir),
                "job_index": 0,
                "run_id": record.get("run_id"),
                "generation": record.get("generation"),
            },
        )
    assert calls == 4  # trigger.A resolved once before trigger.B failed
    assert len(captured_caches) == 2
    failed_cache = captured_caches[0]
    assert failed_cache == {}  # cleared in finally despite exception

    # Restart job 0: trigger.A already marked done; B and C share one fresh resolution.
    workflow_module._run_job(
        wf,
        {
            "job_dir": str(run_dir),
            "job_index": 0,
            "run_id": record.get("run_id"),
            "generation": record.get("generation"),
        },
    )
    assert calls == 5
    restarted_cache = captured_caches[-1]
    assert restarted_cache is not failed_cache
    assert restarted_cache == {}
    lvls0_restarted = _trig_levels(0)
    assert len(set(lvls0_restarted)) == 1
    assert lvls0_restarted[0] == lvls0_rewritten[0]

    # 4) Unhit position (readout.C / digitizer.C absent): returns events=0, others share 1 resolve.
    wf_unhit = _build_workflow("toyunhit")
    _run_jobs_sync(wf_unhit)
    proj_u = tmp_path / "toyunhit"
    _write_cfg(proj_u, "toyunhit")
    state["skip_C"] = True
    execute(
        wf_unhit,
        {
            "jobs": 1,
            "batch": False,
            "mem": 1,
            "seed": 11,
            "dry_run": False,
            "until": None,
            "_entry_command_prefix": ("toyunhit",),
        },
    )
    state["skip_C"] = False
    assert calls == 6
    run_u = proj_u / "runs" / "default" / "seed_11"
    rec_u = json.loads((run_u / "run.json").read_text(encoding="utf-8"))
    pl_u = workflow_module.job_nodes(wf_unhit, rec_u, 0)
    assert slices_module.notes(run_u, 0, "trigger.C")["events"] == 0
    lvls_u = []
    for p in ("A", "B"):
        with h5py.File(
            proj_u / "nodes" / "trigger" / pl_u[f"trigger.{p}"][1] / f"trigger.{p}.h5",
            "r",
        ) as f:
            lvls_u.append(float(f.attrs["level_V"]))
    assert lvls_u[0] == lvls_u[1]

    # 5) Standalone triggered() without _job_cache recomputes every call; manual & pre-resolved skip it.
    sa_root = tmp_path / "standalone"
    sa_root.mkdir()
    sa_kw = make_kwargs(
        sa_root,
        *(f"readout.{p}" for p in pads),
        *(f"digitizer.{p}" for p in pads),
        *(f"trigger.{p}" for p in pads),
    )
    sa_kw.update(
        plots=0, slope=None, level_V=None, _files={"digitizer": digitizer_file}
    )
    rng_sa = np.random.default_rng(19)
    for p in pads:
        for ev in (1, 2):
            v = rng_sa.normal(0.0, 0.5e-3, (1, BINS))
            if p == "A":
                v[0, 100:] = PULSE_V
            append_waveforms(
                sa_root / f"readout.{p}" / f"readout.{p}.h5",
                ["a"],
                DT_S,
                40 * DT_S,
                EventWaveforms(ev, 0.0, v),
                pulse_edge=["falling"],
            )
        digitized(sa_kw, p)

    before_sa = calls
    for p in pads:
        triggered(sa_kw, p, together=pads)
    assert calls == before_sa + 3  # no _job_cache -> uncached, 1 resolve per call

    # Manual condition does not call edge_from_digitized_files.
    manual_kw = {**sa_kw, "slope": "falling", "level_V": -0.002}
    for p in pads:
        triggered(manual_kw, p, together=pads)
    assert calls == before_sa + 3

    # Explicit _resolved_edge bypasses _edge_together even if _job_cache is present
    # and writes the distinct preset level directly into the output files.
    auto_cond, auto_used = real_resolve(
        [str(sa_root / f"digitizer.{p}" / f"digitizer.{p}.h5") for p in pads],
        TriggerCondition("CH1", None, slope=None),
    )
    preset_level_V = -0.003
    assert auto_cond.level_V != pytest.approx(preset_level_V)
    pre = (
        TriggerCondition("CH1", preset_level_V, slope="falling"),
        {**auto_used, "level_V": preset_level_V},
    )
    for p in pads:
        triggered({**sa_kw, "_job_cache": {}, "_resolved_edge": pre}, p, together=pads)
    assert calls == before_sa + 3
    for p in pads:
        with h5py.File(sa_root / f"trigger.{p}" / f"trigger.{p}.h5", "r") as f:
            assert float(f.attrs["level_V"]) == pytest.approx(preset_level_V)


# Deliberate changes: applying trigger cable_delay_ns to digitized waveforms or
# reconstructed timestamps, or ignoring cable_delay_ns in coincident().
def test_coincident_cable_delay_ns_recovers_window_without_shifting_reconstruction(
    tmp_path: Path,
) -> None:
    from raser.core.reconstruction.event_table import read_event_table
    from raser.stages import reconstruction

    # ref pulse begins at 2.5 ns (bin 50); dut pulse is delayed by +5.0 ns to 7.5 ns (bin 150)
    # to represent an analog cable before digitization on dut.
    def _write_shifted_readout(path: Path, edge_bin: int) -> None:
        volts = np.zeros((1, BINS))
        volts[0, edge_bin:] = -0.020
        append_waveforms(
            path,
            ["a"],
            DT_S,
            10 * DT_S,
            EventWaveforms(1, 0.0, volts),
            pulse_edge=["falling"],
        )
        write_noise_spectra(path, [0.0, 1e9], [[1e-15, 1e-15]])

    def _run_case(case_dir: Path, **trigger_overrides: object):
        case_dir.mkdir()
        kwargs = make_kwargs(
            case_dir,
            "readout.ref",
            "readout.dut",
            "digitizer.ref",
            "digitizer.dut",
            "reconstruction.ref",
            "reconstruction.dut",
        )
        kwargs["_files"]["trigger"] = {
            **json.loads(
                (SOURCE / "components/trigger/coincidence.json").read_text(
                    encoding="utf-8"
                )
            ),
            **trigger_overrides,
        }
        _write_shifted_readout(case_dir / "readout.ref" / "readout.ref.h5", 50)
        _write_shifted_readout(case_dir / "readout.dut" / "readout.dut.h5", 150)
        digitized(kwargs, "ref")
        digitized(kwargs, "dut")
        result = coincident(kwargs, ["ref", "dut"])
        reco_kw = {
            **kwargs,
            "det_name": "dev",
            "threshold": 5.0,
            "amplitude_threshold": 5.0,
            "fractions": [0.5],
            "edge": None,
        }
        reconstruction.run(reco_kw, "ref")
        reconstruction.run(reco_kw, "dut")
        return result, case_dir

    # 1) Narrow 2 ns coincidence window without trigger cable delay misses the event.
    missed, missed_dir = _run_case(
        tmp_path / "missed", coincidence_window_ns=2.0
    )
    assert missed == {"events": 0}
    assert read_triggered(missed_dir / "trigger" / "trigger.dut.h5").event.size == 0

    # 2) Wide window without trigger cable delay records the event (baseline for reco times).
    wide, wide_dir = _run_case(
        tmp_path / "wide", coincidence_window_ns=None
    )
    assert wide == {"events": 1}

    # 3) Narrow 2 ns window WITH 5.0 ns trigger cable delay on ref recovers the event,
    #    shifts trigger_time to the arrival time (~7.5 ns), and leaves reconstructed times unchanged.
    recovered, rec_dir = _run_case(
        tmp_path / "recovered",
        coincidence_window_ns=2.0,
        cable_delay_ns={"ref": 5.0, "dut": 0.0},
    )
    assert recovered == {"events": 1}
    trig_rec = read_triggered(rec_dir / "trigger" / "trigger.dut.h5")
    assert trig_rec.event.tolist() == [1]
    assert trig_rec.trigger_time[0] == pytest.approx(150 * DT_S, abs=DT_S)

    for slot in ("ref", "dut"):
        wide_tbl = read_event_table(
            wide_dir / f"reconstruction.{slot}" / f"reconstruction.{slot}.h5"
        )
        rec_tbl = read_event_table(
            rec_dir / f"reconstruction.{slot}" / f"reconstruction.{slot}.h5"
        )
        assert rec_tbl.columns["event"].tolist() == [1]
        for col in ("ToA", "CFD", "amplitude"):
            assert col in wide_tbl.columns
            assert np.isfinite(wide_tbl.columns[col]).all()
            np.testing.assert_array_equal(rec_tbl.columns[col], wide_tbl.columns[col])

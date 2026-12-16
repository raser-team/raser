from __future__ import annotations

import importlib.util
import subprocess
import sys
import threading
from pathlib import Path

import pytest


def _load_module():
    script = Path(__file__).resolve().parents[2] / ".github/scripts/run_pytest_shard.py"
    spec = importlib.util.spec_from_file_location("run_pytest_shard", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_parse_collected_nodeids_stops_before_warnings_and_checks_summary() -> None:
    mod = _load_module()
    stdout = "\n".join(
        [
            "tests/core/a.py::test_one",
            "tests/core/b.py::test_two[1-2]",
            "",
            "=============================== warnings summary ===============================",
            "tests/core/a.py::test_one",
            "  some warning",
            "2/10 tests collected (8 deselected) in 0.12s",
        ]
    )
    assert mod.parse_collected_nodeids(stdout) == [
        "tests/core/a.py::test_one",
        "tests/core/b.py::test_two[1-2]",
    ]


def test_parse_collected_nodeids_ignores_leading_runtime_banner() -> None:
    mod = _load_module()
    stdout = "\n".join(
        [
            "[G4PPYY] : Loading G4 Modules.",
            "",
            "tests/core/deposit/test_geant4_close.py::test_a",
            "tests/core/deposit/test_geant4_close.py::test_b",
            "",
            "2/10 tests collected (8 deselected) in 0.50s",
        ]
    )
    assert mod.parse_collected_nodeids(stdout) == [
        "tests/core/deposit/test_geant4_close.py::test_a",
        "tests/core/deposit/test_geant4_close.py::test_b",
    ]


def test_parse_collected_nodeids_accepts_singular_and_unfiltered_summary() -> None:
    mod = _load_module()
    stdout = "tests/core/a.py::test_one\n\n1 test collected in 0.05s\n"
    assert mod.parse_collected_nodeids(stdout) == ["tests/core/a.py::test_one"]


def test_parse_collected_nodeids_accepts_minute_timedelta_suffix() -> None:
    mod = _load_module()
    stdout = (
        "tests/core/a.py::test_one\n"
        "tests/core/b.py::test_two\n\n"
        "2/10 tests collected (8 deselected) in 60.00s (0:01:00)\n"
    )
    assert mod.parse_collected_nodeids(stdout) == [
        "tests/core/a.py::test_one",
        "tests/core/b.py::test_two",
    ]


def test_parse_collected_nodeids_handles_blank_line_between_nodes_and_wrapped_summary() -> (
    None
):
    mod = _load_module()
    stdout = "tests/core/a.py::test_one\n\ntests/core/b.py::test_two\n\n2 tests\ncollected in 0.10s\n"
    assert mod.parse_collected_nodeids(stdout) == [
        "tests/core/a.py::test_one",
        "tests/core/b.py::test_two",
    ]


def test_parse_collected_nodeids_rejects_missing_summary() -> None:
    mod = _load_module()
    with pytest.raises(ValueError, match="missing pytest collection summary"):
        mod.parse_collected_nodeids("tests/core/a.py::test_one\n")


def test_parse_collected_nodeids_does_not_mistake_param_id_for_summary() -> None:
    mod = _load_module()
    with pytest.raises(ValueError, match="missing pytest collection summary"):
        mod.parse_collected_nodeids("tests/a.py::test_x[1 test collected]\n")


def test_parse_collected_nodeids_rejects_summary_count_mismatch() -> None:
    mod = _load_module()
    stdout = "tests/core/a.py::test_one\n\n3 tests collected in 0.10s\n"
    with pytest.raises(ValueError, match="parsed 1 nodeids but pytest reported 3"):
        mod.parse_collected_nodeids(stdout)


def test_parse_collected_nodeids_rejects_duplicates() -> None:
    mod = _load_module()
    stdout = "tests/core/a.py::test_one\ntests/core/a.py::test_one\n\n2 tests collected in 0.10s\n"
    with pytest.raises(ValueError, match="duplicate nodeids"):
        mod.parse_collected_nodeids(stdout)


def test_build_work_units_splits_whitelisted_files_and_keeps_others_by_file() -> None:
    mod = _load_module()
    nodeids = [
        "tests/raser_app/hemt/test_hemt.py::test_a",
        "tests/raser_app/hemt/test_hemt.py::test_b",
        "tests/core/field/test_itk_section_reuse.py::test_a",
        "tests/core/field/test_itk_section_reuse.py::test_b",
        "tests/stages/test_trigger_stage.py::test_a",
        "tests/stages/test_trigger_stage.py::test_b",
    ]
    units = mod.build_work_units(nodeids)
    targets = {unit.target: unit for unit in units}
    assert targets["tests/raser_app/hemt/test_hemt.py"].node_count == 2
    assert targets["tests/core/field/test_itk_section_reuse.py::test_a"].node_count == 1
    assert targets["tests/core/field/test_itk_section_reuse.py::test_b"].node_count == 1
    assert "tests/stages/test_trigger_stage.py::test_a" in targets
    assert "tests/stages/test_trigger_stage.py::test_b" in targets
    buckets = mod.assign_shards(units, shards=3)
    assigned = [u.target for bucket in buckets for u in bucket]
    assert sorted(assigned) == sorted(targets)
    assert len(set(assigned)) == len(units)


def test_assign_shards_partitions_all_units_mutually_exclusively_and_balances_hemt() -> (
    None
):
    mod = _load_module()
    units = [
        mod.WorkUnit("tests/raser_app/hemt/test_hemt.py", 608, 2),
        mod.WorkUnit("tests/core/field/test_itk_section_reuse.py::test_heavy", 656, 1),
        mod.WorkUnit("tests/other.py", 100, 1),
    ]
    buckets = mod.assign_shards(units, 3)
    assigned = [u.target for bucket in buckets for u in bucket]
    assert sorted(assigned) == sorted(u.target for u in units)
    assert len(set(assigned)) == len(units)
    assert (
        len(
            {
                index
                for index, bucket in enumerate(buckets)
                for u in bucket
                if u.weight > 600
            }
        )
        == 2
    )


def test_split_files_keep_each_heavy_node_standalone_with_positive_weights() -> None:
    mod = _load_module()
    nodes = [
        "tests/stages/test_trigger_stage.py::test_a",
        "tests/stages/test_trigger_stage.py::test_b",
    ]
    units = mod.build_work_units(nodes)
    assert {u.target for u in units} == set(nodes)
    assert all(u.node_count == 1 and u.weight > 0 for u in units)
    assert len([b for b in mod.assign_shards(units, 2) if b]) == 2


def test_parallel_runs_all_files_and_reports_failures(monkeypatch, capsys) -> None:
    mod = _load_module()
    barrier = threading.Barrier(2, timeout=5)
    seen = []
    lock = threading.Lock()

    def fake_run(cmd, *, stdout, stderr, env, check):
        with lock:
            seen.append((cmd, env["MPLCONFIGDIR"], env["RASER_LOCAL_WORKERS"]))
        barrier.wait()
        stdout.write("complete output " + cmd[-1])
        stdout.flush()
        stdout.buffer.write(b"\xff")
        return subprocess.CompletedProcess(cmd, 3 if cmd[-1].endswith("b.py") else 0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    units = [mod.WorkUnit("tests/a.py", 1, 1), mod.WorkUnit("tests/b.py", 1, 1)]
    assert mod.run_parallel(sys.executable, "slow", [], units) == 1
    assert len(seen) == 2
    assert len({env for _, env, _ in seen}) == 2
    assert len({cmd[cmd.index("--basetemp") + 1] for cmd, _, _ in seen}) == 2
    output = capsys.readouterr().out
    assert "complete output tests/a.py" in output
    assert "complete output tests/b.py" in output
    assert "exit=3" in output
    assert "\ufffd" in output
    assert {workers for _, _, workers in seen} == {"1"}


def test_parallel_runs_split_nodes_in_separate_processes(monkeypatch, capsys) -> None:
    mod = _load_module()
    barrier = threading.Barrier(2, timeout=5)
    seen = []
    lock = threading.Lock()

    def fake_run(cmd, *, stdout, stderr, env, check):
        with lock:
            seen.append(cmd[-1])
        barrier.wait()
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    targets = [
        "tests/stages/test_trigger_stage.py::test_a",
        "tests/stages/test_trigger_stage.py::test_b",
    ]
    assert (
        mod.run_parallel(
            sys.executable, "slow", [], [mod.WorkUnit(t, 1, 1) for t in targets]
        )
        == 0
    )
    assert sorted(seen) == targets
    assert capsys.readouterr().out.count("exit=0") == 2


def test_node_weight_hints_belong_only_to_split_files() -> None:
    mod = _load_module()
    for nodeid in mod.NODE_WEIGHT_HINTS:
        file_path, sep, _ = nodeid.partition("::")
        assert sep and file_path in mod.NODE_SPLIT_FILES


def test_empty_shard_exits_zero_without_running_pytest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_module()
    monkeypatch.setattr(
        mod,
        "collect_nodeids",
        lambda _py, _marker: (0, ["tests/core/test_only_one.py::test_one"]),
    )
    called: list[list[str]] = []

    def fake_run(cmd: list[str], **_kwargs) -> subprocess.CompletedProcess[str]:
        called.append(cmd)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(subprocess, "run", fake_run)

    rc = mod.main(["--suite", "tests", "--shard", "1", "--shards", "2"])
    assert rc == 0
    assert called == []


def test_main_forwards_marker_and_extra_pytest_args(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_module()
    monkeypatch.setattr(
        mod,
        "collect_nodeids",
        lambda _py, _marker: (0, ["tests/core/test_a.py::test_one"]),
    )
    recorded: list[list[str]] = []

    def fake_run(cmd: list[str], **_kwargs) -> subprocess.CompletedProcess[str]:
        recorded.append(cmd)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    rc = mod.main(
        ["--suite", "tests", "--shard", "0", "--shards", "1", "--", "-q", "-rs"]
    )
    assert rc == 0
    assert len(recorded) == 1
    assert recorded[0][:3] == [sys.executable, "-m", "pytest"]
    assert recorded[0][-5:] == [
        "-m",
        mod.SUITE_MARKERS["tests"],
        "-q",
        "-rs",
        "tests/core/test_a.py",
    ]


def test_main_propagates_collection_error(monkeypatch: pytest.MonkeyPatch) -> None:
    mod = _load_module()
    monkeypatch.setattr(mod, "collect_nodeids", lambda _py, _marker: (2, []))
    assert mod.main(["--suite", "tests", "--shard", "0", "--shards", "2"]) == 2


@pytest.mark.parametrize(
    "argv",
    [
        ["--suite", "tests", "--shard", "-1", "--shards", "4"],
        ["--suite", "tests", "--shard", "4", "--shards", "4"],
        ["--suite", "tests", "--shard", "0", "--shards", "0"],
        ["--suite", "tests", "--shard", "0", "--shards", "1", "--", "-m", "root"],
        ["--suite", "tests", "--shard", "0", "--shards", "1", "--", "-mroot"],
        ["--suite", "tests", "--shard", "0", "--shards", "1", "--", "--markexpr=root"],
        [
            "--suite",
            "tests",
            "--shard",
            "0",
            "--shards",
            "1",
            "--",
            "-k",
            "test_empty_shard",
        ],
        ["--suite", "tests", "--shard", "0", "--shards", "1", "--", "--collect-only"],
        ["--suite", "tests", "--shard", "0", "--shards", "1", "--", "tests/ci"],
        [
            "--suite",
            "tests",
            "--shard",
            "0",
            "--shards",
            "1",
            "--",
            "-qktest_empty_shard",
        ],
        ["--suite", "tests", "--shard", "0", "--shards", "1", "--", "--fixtures"],
        [
            "--suite",
            "tests",
            "--shard",
            "0",
            "--shards",
            "1",
            "--",
            "-o",
            "addopts=-k foo",
        ],
        ["--suite", "tests", "--shard", "0", "--shards", "1", "--", "--durations"],
        [
            "--suite",
            "tests",
            "--shard",
            "0",
            "--shards",
            "1",
            "--",
            "--tb",
            "-qktest_empty_shard",
        ],
        ["--suite", "tests", "--shard", "0", "--shards", "1", "--", "--tb=-short"],
    ],
)
def test_invalid_shard_arguments_exit_nonzero(argv: list[str]) -> None:
    mod = _load_module()
    with pytest.raises(SystemExit) as excinfo:
        mod.parse_args(argv)
    assert excinfo.value.code != 0

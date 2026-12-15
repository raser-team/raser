from __future__ import annotations

import importlib.util
import subprocess
import sys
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


def test_parse_collected_nodeids_handles_blank_line_between_nodes_and_wrapped_summary() -> None:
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
        "tests/raser_app/hemt/test_hemt.py::test_example_sweep_crosses_the_constant_current_threshold",
        "tests/raser_app/hemt/test_hemt.py::test_a_sweep_solved_is_done_and_another_sweep_is_another_field",
        "tests/core/field/test_field_hptm.py::test_a",
        "tests/core/field/test_field_hptm.py::test_b",
        "tests/brand_new/test_future.py::test_x",
    ]
    units = mod.build_work_units(nodeids)
    targets = {unit.target: unit for unit in units}
    assert set(targets) == {
        "tests/raser_app/hemt/test_hemt.py::test_example_sweep_crosses_the_constant_current_threshold",
        "tests/raser_app/hemt/test_hemt.py::test_a_sweep_solved_is_done_and_another_sweep_is_another_field",
        "tests/core/field/test_field_hptm.py",
        "tests/brand_new/test_future.py",
    }
    assert targets["tests/core/field/test_field_hptm.py"].node_count == 2
    assert targets["tests/brand_new/test_future.py"].weight >= mod.DEFAULT_NODE_WEIGHT


def test_assign_shards_partitions_all_units_mutually_exclusively_and_balances_hemt() -> None:
    mod = _load_module()
    nodeids = [
        "tests/raser_app/hemt/test_hemt.py::test_example_sweep_crosses_the_constant_current_threshold",
        "tests/raser_app/hemt/test_hemt.py::test_a_sweep_solved_is_done_and_another_sweep_is_another_field",
        "tests/core/field/test_field_hptm.py::test_a",
        "tests/core/deposit/test_geant4_slots.py::test_b",
        "tests/core/deposit/test_geant4_observers.py::test_c",
        "tests/brand_new/test_unlisted.py::test_d",
    ]
    units = mod.build_work_units(nodeids)
    buckets = mod.assign_shards(units, shards=3)

    assigned = [unit.target for bucket in buckets for unit in bucket]
    assert len(assigned) == len(units)
    assert set(assigned) == {unit.target for unit in units}
    for i in range(len(buckets)):
        for j in range(i + 1, len(buckets)):
            assert {u.target for u in buckets[i]}.isdisjoint({u.target for u in buckets[j]})

    hemt_shards = [
        idx
        for idx, bucket in enumerate(buckets)
        for unit in bucket
        if unit.target.startswith("tests/raser_app/hemt/test_hemt.py::")
    ]
    assert len(set(hemt_shards)) == 2


def test_empty_shard_exits_zero_without_running_pytest(monkeypatch: pytest.MonkeyPatch) -> None:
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


def test_main_forwards_marker_and_extra_pytest_args(monkeypatch: pytest.MonkeyPatch) -> None:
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
    rc = mod.main(["--suite", "tests", "--shard", "0", "--shards", "1", "--", "-q", "-rs"])
    assert rc == 0
    assert recorded == [
        [
            sys.executable,
            "-m",
            "pytest",
            "-m",
            mod.SUITE_MARKERS["tests"],
            "-q",
            "-rs",
            "tests/core/test_a.py",
        ]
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
        ["--suite", "tests", "--shard", "0", "--shards", "1", "--", "-k", "test_empty_shard"],
        ["--suite", "tests", "--shard", "0", "--shards", "1", "--", "--collect-only"],
        ["--suite", "tests", "--shard", "0", "--shards", "1", "--", "tests/ci"],
        ["--suite", "tests", "--shard", "0", "--shards", "1", "--", "-qktest_empty_shard"],
        ["--suite", "tests", "--shard", "0", "--shards", "1", "--", "--fixtures"],
        ["--suite", "tests", "--shard", "0", "--shards", "1", "--", "-o", "addopts=-k foo"],
        ["--suite", "tests", "--shard", "0", "--shards", "1", "--", "--durations"],
        ["--suite", "tests", "--shard", "0", "--shards", "1", "--", "--tb", "-qktest_empty_shard"],
        ["--suite", "tests", "--shard", "0", "--shards", "1", "--", "--tb=-short"],
    ],
)
def test_invalid_shard_arguments_exit_nonzero(argv: list[str]) -> None:
    mod = _load_module()
    with pytest.raises(SystemExit) as excinfo:
        mod.parse_args(argv)
    assert excinfo.value.code != 0

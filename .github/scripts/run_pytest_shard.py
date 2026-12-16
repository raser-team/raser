#!/usr/bin/env python3
"""Collect pytest tests deterministically and run one LPT-balanced shard."""

from __future__ import annotations

import argparse
import concurrent.futures
import os
import tempfile
import re
import subprocess
import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

SUITE_MARKERS: dict[str, str] = {
    "tests": "not root and not devsim and not geant4 and not ngspice and not hardware and not slow",
    "marked-tests": "(root or devsim or geant4 or ngspice or slow) and not hardware",
}

# Split only files without shared expensive module fixtures.
NODE_SPLIT_FILES: frozenset[str] = frozenset(
    {
        "tests/core/field/test_itk_section_reuse.py",
        "tests/core/field/test_field_hemt_read_of.py",
        "tests/stages/test_trigger_stage.py",
        "tests/stages/test_digitizer_stage.py",
    }
)

# Measured durations (seconds) from cluster JUnit runs (4638757 & bc3c4b815).
# Whole-file hints for shared fixtures conservatively sum their old node timings;
# the optimized timings must be refreshed from CI.
# used strictly as LPT scheduling hints. Any unlisted test is still scheduled
# with a positive default weight so coverage is always 100%.
NODE_WEIGHT_HINTS: dict[str, float] = {
    "tests/core/field/test_itk_section_reuse.py::test_real_devsim_central_section_reuse_bias_resolve_and_multirow_channels": 656.2,
    "tests/core/field/test_itk_section_reuse.py::test_real_devsim_single_row_pitch_and_weighting": 439.3,
    "tests/core/field/test_field_hemt_read_of.py::test_bulk_generation_in_both_regions_gives_a_rising_transfer_curve": 181.1,
    "tests/stages/test_trigger_stage.py::test_a_scan_point_triggers_every_job_with_one_level": 27.3,
    "tests/stages/test_trigger_stage.py::test_a_missing_trigger_key_is_named_in_the_error": 27.0,
    "tests/stages/test_trigger_stage.py::test_only_the_events_over_the_level_in_both_positions_are_recorded": 26.6,
    "tests/stages/test_trigger_stage.py::test_no_notice_when_the_slope_agrees_with_the_pulse_edge": 26.3,
    "tests/stages/test_trigger_stage.py::test_shared_trigger_node_feeds_reconstruction_with_per_slot_amplitude_cut": 26.2,
    "tests/stages/test_trigger_stage.py::test_a_position_without_a_file_is_hit_in_no_event": 14.0,
    "tests/stages/test_trigger_stage.py::test_a_position_reads_and_writes_the_files_named_with_it": 13.6,
    "tests/stages/test_trigger_stage.py::test_triggered_point_refuses_missing_digitizer_when_position_is_none": 13.6,
    "tests/stages/test_trigger_stage.py::test_a_slope_against_the_pulse_edge_is_used_as_written_and_told": 13.2,
    "tests/stages/test_trigger_stage.py::test_a_trigger_section_without_a_mode_is_refused": 13.0,
    "tests/stages/test_trigger_stage.py::test_the_events_whose_pulse_crosses_the_level_are_recorded": 12.8,
    "tests/stages/test_trigger_stage.py::test_pulses_the_trigger_condition_never_meets_are_told_with_the_condition": 12.8,
    "tests/stages/test_trigger_stage.py::test_a_coincidence_that_records_nothing_names_the_first_position_with_a_file": 12.6,
}

FILE_WEIGHT_HINTS: dict[str, float] = {
    "tests/raser_app/hemt/test_hemt.py": 608.5,
    "tests/core/field/test_field_hptm.py": 124.6,
    "tests/core/deposit/test_geant4_slots.py": 114.2,
    "tests/core/deposit/test_geant4_observers.py": 91.2,
    "tests/stages/test_analysis_point.py": 88.2,
    "tests/stages/analysis/test_analysis_point.py": 88.2,
    "tests/core/deposit/test_geant4_su2020.py": 53.6,
    "tests/raser_bench/telescope/test_telescope_experiment.py": 42.9,
    "tests/core/field/test_field_tcad.py": 41.8,
    "tests/core/deposit/test_geant4_one_run.py": 38.2,
    "tests/core/deposit/test_geant4_seed_tree.py": 30.6,
    "tests/stages/test_mixed_hits_slices.py": 29.0,
    "tests/stages/test_stage_commands.py": 24.0,
    "tests/stages/test_analysis_waveform_distributions.py": 23.9,
    "tests/stages/analysis/test_analysis_waveform_distributions.py": 23.9,
    "tests/lifecycle/test_workflow.py": 22.3,
    "tests/core/readout/test_readout_cable.py": 21.6,
    "tests/core/field/test_field_undepleted_capacitance.py": 20.0,
    "tests/core/device/test_device_draw.py": 18.3,
    "tests/core/readout/test_readout_job.py": 17.1,
    "tests/core/deposit/test_geant4_decay_stacking.py": 15.8,
    "tests/raser_app/test_pimg_analysis.py": 14.8,
    "tests/core/field/test_field_mobility.py": 14.3,
    "tests/stages/test_field_draw.py": 14.2,
    "tests/core/trigger/test_trigger.py": 13.3,
    "tests/stages/test_analysis_strip_position.py": 10.5,
    "tests/stages/analysis/test_analysis_strip_position.py": 10.5,
    "tests/core/deposit/test_geant4_generation.py": 10.5,
    "tests/core/deposit/test_geant4_view_geometry.py": 10.5,
}

DEFAULT_NODE_WEIGHT = 1.0
DEFAULT_PER_CASE_FILE_WEIGHT = 0.25
_COLLECTED_RE = re.compile(
    r"(?m)^\s*(\d+)(?:/\d+)?\s+tests?\s+collected"
    r"(?:\s+\(\d+\s+deselected\))?"
    r"(?:\s+in\s+[0-9.]+s(?:\s+\([^)\n]+\))?)?\s*$"
)

# Strict allowlist of output/reporting pytest flags guaranteed not to alter test selection.
_ALLOWED_BOOL_FLAGS: frozenset[str] = frozenset(
    {
        "-v",
        "-vv",
        "-q",
        "-s",
        "-rs",
        "-ra",
        "-rA",
        "-rf",
        "-rE",
        "-rx",
        "-rX",
        "--verbose",
        "--quiet",
        "--no-header",
        "--no-summary",
    }
)

_ALLOWED_VALUE_FLAGS: frozenset[str] = frozenset(
    {
        "-W",
        "--durations",
        "--durations-min",
        "--tb",
        "--color",
        "--show-capture",
    }
)


@dataclass(frozen=True)
class WorkUnit:
    target: str
    weight: float
    node_count: int


def parse_collected_nodeids(stdout: str) -> list[str]:
    """Extract collected pytest nodeids and verify count against pytest summary."""
    nodeids: list[str] = []
    for raw_line in stdout.splitlines():
        line = raw_line.strip()
        if line.startswith("="):
            break
        if not line:
            continue
        file_part, sep, _ = line.partition("::")
        if sep and file_part.endswith(".py"):
            nodeids.append(line)

    matches = list(_COLLECTED_RE.finditer(stdout))
    if not matches:
        raise ValueError("missing pytest collection summary line in stdout")
    expected = int(matches[-1].group(1))
    if len(nodeids) != expected:
        raise ValueError(
            f"parsed {len(nodeids)} nodeids but pytest reported {expected} collected"
        )

    if len(set(nodeids)) != len(nodeids):
        raise ValueError("duplicate nodeids found in pytest collection output")
    return nodeids


def validate_extra_pytest_args(pytest_args: Sequence[str]) -> None:
    """Allow only output/reporting pytest flags that cannot alter test selection."""
    idx = 0
    while idx < len(pytest_args):
        arg = pytest_args[idx]
        if arg in _ALLOWED_BOOL_FLAGS:
            idx += 1
            continue
        if arg in _ALLOWED_VALUE_FLAGS:
            if idx + 1 >= len(pytest_args) or pytest_args[idx + 1].startswith("-"):
                raise ValueError(
                    f"extra pytest flag {arg!r} requires a non-option value"
                )
            idx += 2
            continue
        flag_name, has_eq, flag_val = arg.partition("=")
        if (
            has_eq
            and flag_name in _ALLOWED_VALUE_FLAGS
            and flag_val
            and not flag_val.startswith("-")
        ):
            idx += 1
            continue
        raise ValueError(
            f"extra pytest argument {arg!r} is not in the selection-safe output allowlist"
        )


def _node_weight(nodeid: str) -> float:
    if nodeid in NODE_WEIGHT_HINTS:
        return NODE_WEIGHT_HINTS[nodeid]
    base = nodeid.split("[", 1)[0]
    if base in NODE_WEIGHT_HINTS:
        return NODE_WEIGHT_HINTS[base]
    file_path, _, tail = base.partition("::")
    func_name = tail.rsplit("::", 1)[-1]
    short_key = f"{file_path}::{func_name}"
    if short_key in NODE_WEIGHT_HINTS:
        return NODE_WEIGHT_HINTS[short_key]
    return DEFAULT_NODE_WEIGHT


def _file_weight(file_path: str, node_count: int) -> float:
    if file_path in FILE_WEIGHT_HINTS:
        return FILE_WEIGHT_HINTS[file_path]
    return max(DEFAULT_NODE_WEIGHT, node_count * DEFAULT_PER_CASE_FILE_WEIGHT)


def build_work_units(
    nodeids: Sequence[str],
    split_files: frozenset[str] = NODE_SPLIT_FILES,
) -> list[WorkUnit]:
    """Group nodeids by file except whitelisted heavy files split by nodeid."""
    grouped: dict[str, list[str]] = defaultdict(list)
    for nodeid in nodeids:
        file_path, sep, _ = nodeid.partition("::")
        if not sep or not file_path:
            raise ValueError(f"invalid pytest nodeid: {nodeid!r}")
        grouped[file_path].append(nodeid)

    units: list[WorkUnit] = []
    for file_path in sorted(grouped):
        items = sorted(grouped[file_path])
        if file_path in split_files:
            for item in items:
                units.append(
                    WorkUnit(target=item, weight=_node_weight(item), node_count=1)
                )
        else:
            units.append(
                WorkUnit(
                    target=file_path,
                    weight=_file_weight(file_path, len(items)),
                    node_count=len(items),
                )
            )
    return units


def assign_shards(units: Sequence[WorkUnit], shards: int) -> list[list[WorkUnit]]:
    """Deterministically pack work units into shards using LPT greedy scheduling."""
    if shards < 1:
        raise ValueError(f"shards must be >= 1, got {shards}")
    loads = [0.0] * shards
    buckets: list[list[WorkUnit]] = [[] for _ in range(shards)]
    ordered = sorted(units, key=lambda unit: (-unit.weight, unit.target))
    for unit in ordered:
        best = min(range(shards), key=lambda idx: (loads[idx], idx))
        loads[best] += unit.weight
        buckets[best].append(unit)
    for bucket in buckets:
        bucket.sort(key=lambda unit: unit.target)
    return buckets


def collect_nodeids(python_exe: str, marker: str) -> tuple[int, list[str]]:
    cmd = [
        python_exe,
        "-m",
        "pytest",
        "--collect-only",
        "-q",
        "--no-header",
        "-W",
        "ignore",
        "-m",
        marker,
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        if result.stdout:
            sys.stderr.write(result.stdout)
        if result.stderr:
            sys.stderr.write(result.stderr)
        return result.returncode, []
    return 0, parse_collected_nodeids(result.stdout)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run one LPT-balanced shard of a pytest marker suite."
    )
    selector = parser.add_mutually_exclusive_group(required=True)
    selector.add_argument("--suite", choices=sorted(SUITE_MARKERS))
    selector.add_argument("--marker", help="Custom pytest -m expression.")
    parser.add_argument(
        "--shard", type=int, required=True, help="Zero-based shard index."
    )
    parser.add_argument(
        "--shards", type=int, required=True, help="Total number of shards."
    )
    parser.add_argument(
        "--python",
        default=sys.executable,
        help="Python executable used to invoke pytest.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print shard plan and targets without executing pytest.",
    )
    parser.add_argument(
        "pytest_args",
        nargs=argparse.REMAINDER,
        help="Optional extra pytest arguments after '--'.",
    )
    args = parser.parse_args(argv)
    if args.shards < 1:
        parser.error(f"--shards must be >= 1, got {args.shards}")
    if not (0 <= args.shard < args.shards):
        parser.error(f"--shard must be in [0, {args.shards - 1}], got {args.shard}")
    if args.pytest_args and args.pytest_args[0] == "--":
        args.pytest_args = args.pytest_args[1:]
    try:
        validate_extra_pytest_args(args.pytest_args)
    except ValueError as exc:
        parser.error(str(exc))
    return args


def run_parallel(
    python_exe: str, marker: str, pytest_args: Sequence[str], units: Sequence[WorkUnit]
) -> int:
    """Run each file in one isolated process, collecting every result and log."""
    grouped: dict[str, list[WorkUnit]] = defaultdict(list)
    for unit in units:
        file_path = unit.target.partition("::")[0]
        key = unit.target if file_path in NODE_SPLIT_FILES else file_path
        grouped[key].append(unit)
    groups = sorted(
        grouped.items(), key=lambda item: (-sum(u.weight for u in item[1]), item[0])
    )
    with tempfile.TemporaryDirectory(prefix="raser-pytest-shard-") as temp:
        root = Path(temp)

        def run_one(
            entry: tuple[int, tuple[str, list[WorkUnit]]],
        ) -> tuple[str, int, str]:
            index, (file_path, work) = entry
            work_dir = root / str(index)
            work_dir.mkdir()
            environment = dict(os.environ)
            environment["MPLCONFIGDIR"] = str(work_dir / "mpl")
            environment["RASER_LOCAL_WORKERS"] = "1"
            cmd = [
                python_exe,
                "-m",
                "pytest",
                "-p",
                "no:cacheprovider",
                "--basetemp",
                str(work_dir / "tmp"),
                "-m",
                marker,
                *pytest_args,
                *(u.target for u in work),
            ]
            with (work_dir / "output.log").open(
                "w+", encoding="utf-8", errors="replace"
            ) as log:
                result = subprocess.run(
                    cmd,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    env=environment,
                    check=False,
                )
                log.seek(0)
                return file_path, result.returncode, log.read()

        failed = False
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
            futures = [executor.submit(run_one, entry) for entry in enumerate(groups)]
            for future in concurrent.futures.as_completed(futures):
                file_path, rc, output = future.result()
                print(f"\n[pytest {file_path} exit={rc}]\n{output}", flush=True)
                failed |= rc != 0
        return 1 if failed else 0


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    marker = SUITE_MARKERS[args.suite] if args.suite is not None else args.marker
    rc, nodeids = collect_nodeids(args.python, marker)
    if rc != 0:
        return rc
    if not nodeids:
        print(f"No tests collected for marker {marker!r}.", file=sys.stderr)
        return 5

    units = build_work_units(nodeids)
    buckets = assign_shards(units, args.shards)
    chosen = buckets[args.shard]
    est_weight = sum(unit.weight for unit in chosen)
    est_nodes = sum(unit.node_count for unit in chosen)
    print(
        f"[shard {args.shard}/{args.shards}] targets={len(chosen)} "
        f"collected_nodes={est_nodes}/{len(nodeids)} est_weight_s={est_weight:.1f}",
        flush=True,
    )
    if not chosen:
        print(
            f"[shard {args.shard}/{args.shards}] 0 targets assigned "
            f"(total units {len(units)} < shards {args.shards}); skipping pytest.",
            flush=True,
        )
        return 0

    targets = [unit.target for unit in chosen]
    if args.dry_run:
        for target in targets:
            print(target)
        return 0

    return run_parallel(args.python, marker, args.pytest_args, chosen)


if __name__ == "__main__":
    raise SystemExit(main())

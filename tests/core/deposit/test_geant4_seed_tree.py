"""Each Geant4 event replays bit-for-bit from its event_seed, skipping prior events."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from raser.supports.seeding import event_seed
from raser.supports.paths import component_path

pytestmark = [pytest.mark.geant4, pytest.mark.slow]

SOURCE_ROOT = Path(__file__).resolve().parents[3] / "src"

RUN = """
import json
import sys

import h5py

from raser.core.deposit.deposits import read_deposits
from raser.core.deposit.simulate_deposits import simulate_deposits, write_simulated_deposits
from raser.core.device.build_device import Detector
from raser.supports.seeding import seed_generators
from raser.supports import process

case = json.loads(sys.argv[1])
if case.get("residual_job_seed") is not None:
    seed_generators(case["residual_job_seed"])
try:
    args = (
        {"Device": Detector(case["device"])},
        case["source"],
        None,
        None,
        case["g4_seed"],
        {"Device": (None, None)},
        "all",
        None,
    )
    kwargs = dict(
        fano=True,
        generated=case["generated"],
        start_event=case.get("start_event", 0),
        event_seed=case.get("event_seed"),
    )
    output_path = case.get("output_path")
    file_meta = None
    if output_path is not None:
        written = write_simulated_deposits(output_path, *args, **kwargs, generated_limit=10_000_000)
        deposits = read_deposits(output_path)
        with h5py.File(output_path, "r") as file:
            file_meta = {
                "written": written,
                "has_seed_attr": "seed" in file.attrs,
                "event_seed_dtype": (
                    str(file["event_seed"].dtype) if "event_seed" in file else None
                ),
            }
    else:
        deposits = simulate_deposits(*args, **kwargs, generated_limit=10_000_000)
    fields = (
        "event", "event_seed", "detector",
        "x", "y", "z", "x_start", "y_start", "z_start", "t", "e", "pairs",
    )
    payload = {
        "seed": deposits.seed,
        "generated_events": deposits.generated_events,
        "events": [{field: getattr(ev, field) for field in fields} for ev in deposits.events],
        "file_meta": file_meta,
    }
    print("RESULT " + json.dumps(payload))
finally:
    process.close()
"""


def _simulate(case: dict[str, Any]) -> dict[str, Any]:
    environment = dict(os.environ)
    environment["PYTHONPATH"] = os.pathsep.join(
        [str(SOURCE_ROOT), *filter(None, [environment.get("PYTHONPATH")])]
    )
    done = subprocess.run(
        [sys.executable, "-c", RUN, json.dumps(case)],
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    lines = [line for line in done.stdout.splitlines() if line.startswith("RESULT ")]
    assert done.returncode == 0 and lines, done.stdout[-2000:] + done.stderr[-2000:]
    return json.loads(lines[-1][len("RESULT ") :])


def test_geant4_beam_event_replays_bit_for_bit_skipping_prior_events(tmp_path) -> None:
    source = json.loads(component_path("source", "beam", "pion.json").read_text())
    source = {**source, "par_randx": 100.0, "par_randy": 100.0}
    batch = _simulate(
        {
            "device": "HPK-Si-PiN",
            "source": source,
            "g4_seed": 17,
            "generated": 6,
            "output_path": str(tmp_path / "beam-batch.h5"),
        }
    )
    by_id = {ev["event"]: ev for ev in batch["events"]}
    target = by_id[4]
    assert target["event_seed"] == event_seed(17, 4)

    by_offset = _simulate(
        {
            "device": "HPK-Si-PiN",
            "source": source,
            "g4_seed": 17,
            "generated": 1,
            "start_event": 4,
        }
    )
    assert by_offset["generated_events"] == 1
    assert by_offset["seed"] == 17
    assert by_offset["events"] == [target]

    by_plain_seed = _simulate(
        {
            "device": "HPK-Si-PiN",
            "source": source,
            "g4_seed": 0,
            "generated": 1,
            "start_event": 4,
            "event_seed": target["event_seed"],
            "residual_job_seed": 999,
            "output_path": str(tmp_path / "beam-plain-replay.h5"),
        }
    )
    assert by_plain_seed["file_meta"] == {
        "written": 1,
        "has_seed_attr": False,
        "event_seed_dtype": "int64",
    }
    assert by_plain_seed["generated_events"] == 1
    assert by_plain_seed["seed"] is None
    assert by_plain_seed["events"] == [target]


def test_geant4_nuclide_decay_event_replays_bit_for_bit_skipping_prior_events(tmp_path) -> None:
    source = {
        "name": "Sr90",
        "kind": "decay_source",
        "nuclides": [[38, 90], [39, 90]],
        "par_radius": 2500,
        "par_cone": 15,
        "activity": 3.7e7,
    }
    batch = _simulate(
        {
            "device": "HPK-Si-PiN",
            "source": source,
            "g4_seed": 17,
            "generated": 120,
            "output_path": str(tmp_path / "nuclide-batch.h5"),
        }
    )
    late = [ev for ev in batch["events"] if ev["event"] >= 5]
    assert late, f"no hit event >= 5 in {batch['events']}"
    target = late[0]
    event_id = target["event"]
    assert target["event_seed"] == event_seed(17, event_id)

    by_offset = _simulate(
        {
            "device": "HPK-Si-PiN",
            "source": source,
            "g4_seed": 17,
            "generated": 1,
            "start_event": event_id,
        }
    )
    assert by_offset["generated_events"] == 1
    assert by_offset["seed"] == 17
    assert by_offset["events"] == [target]

    by_plain_seed = _simulate(
        {
            "device": "HPK-Si-PiN",
            "source": source,
            "g4_seed": 0,
            "generated": 1,
            "start_event": event_id,
            "event_seed": target["event_seed"],
            "residual_job_seed": 999,
            "output_path": str(tmp_path / "nuclide-plain-replay.h5"),
        }
    )
    assert by_plain_seed["file_meta"] == {
        "written": 1,
        "has_seed_attr": False,
        "event_seed_dtype": "int64",
    }
    assert by_plain_seed["generated_events"] == 1
    assert by_plain_seed["seed"] is None
    assert by_plain_seed["events"] == [target]

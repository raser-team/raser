from __future__ import annotations

import json
from pathlib import Path

import pytest

from raser.lifecycle import slices
from raser.lifecycle import workflow as workflow_module
from raser.lifecycle.slices import Shared
from raser.lifecycle.slices import Slice
from raser.lifecycle.workflow import Workflow
from raser.lifecycle.workflow import execute


def _noop(_options: dict) -> None:
    return None


class _CountingSlice:
    """Thin proxy counting how many times `.needs` is inspected during one upstream() call."""

    def __init__(self, piece: Slice, counts: dict[str, int]) -> None:
        self._piece = piece
        self._counts = counts

    @property
    def name(self) -> str:
        return self._piece.name

    @property
    def needs(self) -> tuple | None:
        self._counts[self._piece.name] = self._counts.get(self._piece.name, 0) + 1
        return self._piece.needs


def test_upstream_needs_none_empty_tuple_and_negative_index() -> None:
    chain = [
        Slice("s0", _noop, needs=None),
        Slice("s1", _noop, needs=None),
        Slice("s2", _noop, needs=()),
        Slice("s3", _noop, needs=None),
        Slice("s4", _noop, needs=("s1", "s3")),
    ]
    assert slices.upstream(chain, 0) == set()
    assert slices.upstream(chain, 1) == {0}
    assert slices.upstream(chain, 2) == set()
    assert slices.upstream(chain, 3) == {2}
    assert slices.upstream(chain, 4) == {0, 1, 2, 3}
    # Negative indexing matches Python sequence indexing while keeping `needs is None and k > 0`.
    assert slices.upstream(chain, -1) == {0, 1, 2, 3}
    assert slices.upstream([Slice("a", _noop, needs=None), Slice("b", _noop, needs=None)], -1) == set()


def test_upstream_converging_dag_visits_each_ancestor_once() -> None:
    # 30-layer diamond DAG has 2^30 paths from sink to root; naive recursion hangs.
    layers = 30
    pieces = [Slice("root", _noop, needs=())]
    prev: tuple[str, ...] = ("root",)
    for layer in range(layers):
        left = f"l{layer}_a"
        right = f"l{layer}_b"
        pieces.append(Slice(left, _noop, needs=prev))
        pieces.append(Slice(right, _noop, needs=prev))
        prev = (left, right)
    pieces.append(Slice("sink", _noop, needs=prev))

    counts: dict[str, int] = {}
    counted = [_CountingSlice(piece, counts) for piece in pieces]
    got = slices.upstream(counted, len(counted) - 1)

    assert got == set(range(len(pieces) - 1))
    assert counts == {piece.name: 1 for piece in pieces}


def test_upstream_together_style_multi_position_dag_and_no_cross_call_cache() -> None:
    pads = tuple(f"p{i}" for i in range(6))
    pieces = [
        Slice("field", _noop, needs=()),
        Slice("deposit", _noop, needs=()),
        *(Slice(f"current.{p}", _noop, needs=("field", "deposit")) for p in pads),
        *(Slice(f"readout.{p}", _noop, needs=("field", f"current.{p}")) for p in pads),
        *(
            Slice(f"digitizer.{p}", _noop, needs=tuple(f"readout.{q}" for q in pads))
            for p in pads
        ),
        *(
            Slice(f"trigger.{p}", _noop, needs=tuple(f"digitizer.{q}" for q in pads))
            for p in pads
        ),
        *(Slice(f"reconstruction.{p}", _noop, needs=(f"trigger.{p}",)) for p in pads),
    ]
    counts: dict[str, int] = {}
    counted = [_CountingSlice(piece, counts) for piece in pieces]
    last = len(counted) - 1
    got = slices.upstream(counted, last)

    # Last slice is reconstruction.p5: reads trigger.p5, all digitizers, all readouts, all currents, field, deposit.
    expected = {
        idx
        for idx, piece in enumerate(pieces)
        if not piece.name.startswith(("trigger.", "reconstruction.")) or piece.name == "trigger.p5"
    }
    assert got == expected
    assert all(times == 1 for times in counts.values())
    assert set(counts) == {pieces[idx].name for idx in expected | {last}}

    # Mutating the same list object must reflect immediately (no hidden cross-call cache).
    mutable = [Slice("a", _noop, needs=()), Slice("b", _noop, needs=("a",))]
    assert slices.upstream(mutable, 1) == {0}
    mutable[1] = Slice("b", _noop, needs=())
    assert slices.upstream(mutable, 1) == set()


def test_upstream_errors_unknown_name_out_of_bounds_and_duplicate_names() -> None:
    # Direct unknown dependency.
    with pytest.raises(KeyError, match="missing"):
        slices.upstream([Slice("a", _noop, needs=("missing",))], 0)

    # Indirect unknown dependency.
    with pytest.raises(KeyError, match="ghost"):
        slices.upstream(
            [
                Slice("a", _noop, needs=("ghost",)),
                Slice("b", _noop, needs=("a",)),
            ],
            1,
        )

    # Out-of-bounds k.
    single = [Slice("a", _noop, needs=())]
    with pytest.raises(IndexError):
        slices.upstream(single, 1)
    with pytest.raises(IndexError):
        slices.upstream(single, -2)

    # Duplicate slice names keep last-wins indexing when acyclic.
    dup_acyclic = [
        Slice("a", _noop, needs=()),
        Slice("a", _noop, needs=()),
        Slice("b", _noop, needs=("a",)),
    ]
    assert slices.upstream(dup_acyclic, 2) == {1}


def test_upstream_rejects_cycles_explicitly_without_false_positives() -> None:
    # Self-loop (positive and negative index).
    self_loop = [Slice("a", _noop, needs=("a",))]
    with pytest.raises(ValueError, match="cyclic"):
        slices.upstream(self_loop, 0)
    with pytest.raises(ValueError, match="cyclic"):
        slices.upstream(self_loop, -1)

    # Two-node cycle starting on the cycle.
    two_cycle = [
        Slice("a", _noop, needs=("b",)),
        Slice("b", _noop, needs=("a",)),
    ]
    with pytest.raises(ValueError, match="cyclic"):
        slices.upstream(two_cycle, 0)
    with pytest.raises(ValueError, match="cyclic"):
        slices.upstream(two_cycle, -1)

    # Cycle reachable from an acyclic entry node.
    tail_into_cycle = [
        Slice("a", _noop, needs=("b",)),
        Slice("b", _noop, needs=("a",)),
        Slice("c", _noop, needs=("b",)),
        Slice("d", _noop, needs=("c",)),
    ]
    with pytest.raises(ValueError, match="cyclic"):
        slices.upstream(tail_into_cycle, 3)

    # Implicit cycle through `needs=None` (index 1 implicitly depends on index 0).
    implicit_cycle = [
        Slice("a", _noop, needs=("b",)),
        Slice("b", _noop, needs=None),
    ]
    with pytest.raises(ValueError, match="cyclic"):
        slices.upstream(implicit_cycle, 0)

    # Cycle created via duplicate name last-wins resolution.
    dup_cycle = [
        Slice("a", _noop, needs=()),
        Slice("b", _noop, needs=("a",)),
        Slice("a", _noop, needs=("b",)),
    ]
    assert slices.upstream(dup_cycle, 0) == set()
    with pytest.raises(ValueError, match="cyclic"):
        slices.upstream(dup_cycle, 1)

    # Overlapping DAG paths (same ancestor queued twice before finishing) must NOT raise.
    overlapping_dag = [
        Slice("a", _noop, needs=()),
        Slice("b", _noop, needs=("a",)),
        Slice("c", _noop, needs=("a", "b")),
        Slice("d", _noop, needs=("b", "c")),
    ]
    assert slices.upstream(overlapping_dag, 3) == {0, 1, 2}


def test_workflow_restart_and_shared_field_with_converging_slices(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran: list[str] = []
    field_dir = tmp_path / "shared_field"
    field_ready = False
    field_stamp = "field-v1"
    field_starts = 0

    def start_field(_kwargs: dict, _options: dict, _files: dict) -> None:
        nonlocal field_ready, field_starts
        field_starts += 1
        field_dir.mkdir(exist_ok=True)
        field_ready = True

    shared = Shared(
        ready=lambda _options, _files: field_dir if field_ready else None,
        start=start_field,
        stamp=lambda _options, _files: field_stamp if field_ready else None,
    )

    def make_flow(*, current_a_version: int = 0) -> Workflow:
        return Workflow(
            name="toy_shared_dag",
            keys=("x",),
            slices=(
                Slice("field", _noop, shared=shared, needs=()),
                Slice("deposit", lambda _o: ran.append("deposit"), needs=()),
                Slice(
                    "current.a",
                    lambda _o: ran.append("current.a"),
                    needs=("field", "deposit"),
                    version=current_a_version,
                ),
                Slice(
                    "current.b",
                    lambda _o: ran.append("current.b"),
                    needs=("field", "deposit"),
                ),
                Slice(
                    "readout.a",
                    lambda _o: ran.append("readout.a"),
                    needs=("field", "current.a"),
                ),
                Slice(
                    "readout.b",
                    lambda _o: ran.append("readout.b"),
                    needs=("field", "current.b"),
                ),
                Slice(
                    "digitizer.a",
                    lambda _o: ran.append("digitizer.a"),
                    needs=("readout.a", "readout.b"),
                ),
                Slice(
                    "digitizer.b",
                    lambda _o: ran.append("digitizer.b"),
                    needs=("readout.a", "readout.b"),
                ),
            ),
            device=False,
        )

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(workflow_module, "_commit", lambda: "abc")
    monkeypatch.setattr("raser.supports.seeding.seed_generators", lambda _seed: None)
    monkeypatch.setattr(
        workflow_module,
        "_start",
        lambda wf, kw, folder, indices, alone=False: [
            workflow_module._run_job(
                wf,
                {
                    **kw,
                    "job_dir": str(folder),
                    "job_index": i,
                    "generation": kw.get("_generation"),
                    "run_id": kw.get("_run_id"),
                },
            )
            for i in indices
        ],
    )

    root = tmp_path / "toy_shared_dag"
    root.mkdir()
    (root / "config.json").write_text(json.dumps({"workflow": "toy_shared_dag", "set": {"x": 1}, "scan": {}}))

    flow_v0 = make_flow(current_a_version=0)
    monkeypatch.setitem(workflow_module.WORKFLOWS, "toy_shared_dag", flow_v0)
    kw = {"jobs": 1, "batch": False, "mem": 1, "seed": 1, "dry_run": False}

    # First run: shared field starts once and every non-shared slice runs once.
    execute(flow_v0, kw)
    assert field_starts == 1
    assert ran == ["deposit", "current.a", "current.b", "readout.a", "readout.b", "digitizer.a", "digitizer.b"]

    # Second identical run: everything is reused.
    ran.clear()
    execute(flow_v0, kw)
    assert field_starts == 1
    assert ran == []

    # Restart after bumping current.a version: only current.a and its transitive downstream rerun;
    # deposit, current.b, and readout.b stay reused.
    ran.clear()
    flow_v1 = make_flow(current_a_version=1)
    monkeypatch.setitem(workflow_module.WORKFLOWS, "toy_shared_dag", flow_v1)
    execute(flow_v1, kw)
    assert ran == ["current.a", "readout.a", "digitizer.a", "digitizer.b"]

    # Restart after shared field stamp changes: every slice depending on field reruns,
    # while deposit (independent of field) stays reused.
    ran.clear()
    field_stamp = "field-v2"
    execute(flow_v1, kw)
    assert ran == ["current.a", "current.b", "readout.a", "readout.b", "digitizer.a", "digitizer.b"]

"""The analysis, the last stage of the chain: the results of the points of an
experiment, from what its jobs left in their nodes."""

import json
from pathlib import Path
from typing import IO
from typing import cast

from raser.lifecycle import nodes
from raser.lifecycle import workflow
from raser.lifecycle.workflow import batches
from raser.lifecycle.workflow import complete_points
from raser.lifecycle.workflow import jobs_of_points
from raser.lifecycle.workflow import set_apart

from .point import write_point
from .across_points import write_points
from .across_points import write_signals

# The form of result.json, an input of the analysis node: a node of another
# form is not the node of the point, and the point is analysed anew.
# 2: a constant-fraction time is under the key of its fraction (event.cfd_label).
# 3: the efficiency is over the pairs that entered the drift; collection.left_out.
RESULT_FORM = 3


def _check_result(result, place):
    """Every part of `result` has the items collect and write_points read of
    it: collection.events; collection.mean and collection.mean_error, or
    collection.error in place of both; timing.selected; energy_resolution."""
    parts = (
        [("", result)] if "positions" not in result
        else [(f"positions.{position}.", part) for position, part in result["positions"].items()]
    )
    for prefix, part in parts:
        for name in ("collection.events", "timing.selected", "energy_resolution"):
            value = part
            for key in name.split("."):
                if not isinstance(value, dict) or key not in value:
                    raise ValueError(f"{place / 'result.json'}: no {prefix}{name}")
                value = value[key]
        collection = part.get("collection", {})
        if "error" not in collection:
            for name in ("mean", "mean_error"):
                if name not in collection:
                    raise ValueError(f"{place / 'result.json'}: no {prefix}collection.{name} (nor collection.error)")


def _efficiency_events(result):
    """The events of the efficiency of `result`, and those left out of it."""
    collection = result["collection"]
    return f"efficiency of {collection['events']} events, {collection.get('left_out', 0)} left out"


def collect(root, generation, write=write_point, settings=None):
    """The last stage of the chain: the result of every point of the run
    whose views are in the generation `generation` and whose jobs are all
    done, from the reconstruction tables of its jobs, in the analysis node
    of the point, nodes/analysis/<node>/, which the view of the point in the
    generation links to; and of several points side by side in
    nodes/across/<node>/, which points/<generation>/analysis links to. When
    every point of the run has its result, the generation is published:
    points/latest links to it.

    The node of a point is named by the jobs it takes together: other jobs
    are another node, and a result is not written over by that of other
    settings. One that is there is used as it is.

    `write(jobs, folder)` writes the result of one point into `folder` and
    returns what the point has no result of for too few events (a string,
    items separated by "; "), or None; a statistic it does not do yet raises
    NotImplementedError, and the point is skipped with the reason printed. By
    default, the `write_point` of point.py. `settings`, when given, are the
    settings of the analysis section that `write` uses; they are part of what
    names the node, so other settings are another node."""
    root = Path(root)
    whole = complete_points(root, generation)
    code = workflow._commit()
    done, results, done_jobs, analysed = [], [], [], []
    for name, values, jobs, others in jobs_of_points(root, generation):
        if name not in whole:
            print(f"{root}: {name}: no analysis yet, its jobs are not all done")
            continue
        if not jobs:
            # Its jobs are done, and a job that recorded no event is still a job:
            # a point that none of them measures is a fault, not a result of no events.
            why = f"{root}: {name}: its jobs are done, but no finished job in nodes/ measures it"
            raise ValueError("; ".join([why, *set_apart(others)]))
        for line in set_apart(others):
            print(f"{root}: {name}: {line}")
        inputs = {"slice": "analysis", "form": RESULT_FORM, "jobs": sorted(sorted(chain.items()) for _, chain in jobs)}
        if settings is not None:
            inputs["settings"] = settings
        place = nodes.node_dir(root, "analysis", nodes.node_of(inputs))
        written, held = nodes.found(place, inputs), None
        if written is None:
            # Another job that ended at the same time analyses the point: this
            # one waits for it and takes its node, so that the last one of
            # them finds every point analysed and publishes the run.
            held = cast("IO[str] | None", nodes.lock(place, wait=True))
            try:
                written = nodes.found(place, inputs)
            except BaseException:
                if held is not None:
                    held.close()
                raise
        if written is None:
            try:
                part = nodes.start(place, "analysis", inputs, {"code": code}, held)
                # too few events for a width or an efficiency is a result of the point;
                # a fit that fails with enough events raises
                try:
                    error = write(jobs, part)
                except NotImplementedError as limit:
                    # what the analysis does not do yet is told, and the point has no result
                    print(f"{root}: {name}: no analysis: {limit}")
                    continue
                result = json.loads((part / "result.json").read_text())
                _check_result(result, part)
                nodes.finish(part, notes={"error": error})
            finally:
                if held is not None:
                    held.close()
        else:
            if held is not None:
                held.close()
            note = nodes.code_differs(written, code)
            if note is not None:
                print(note)
            error = written["notes"].get("error")
            result = json.loads((place / "result.json").read_text())
            _check_result(result, place)
        if not workflow.link_analysis(root, generation, name, place):
            return
        if "positions" in result:
            for position, part in result["positions"].items():
                print(f"{root}: {name}.{position}: {batches(jobs)}: {_efficiency_events(part)}")
        else:
            print(f"{root}: {name}: {batches(jobs)}: {_efficiency_events(result)}")
        if error is not None:
            print(f"{place}: {error}")
        print(f"{place / 'result.json'}")
        done.append((name, values))
        done_jobs.append(jobs)
        results.append(result)
        analysed.append(place.name)
    if len(done) > 1:

        def side_by_side(part):
            found = sorted({position for result in results for position in result.get("positions", {})})
            if not found:
                write_points(done, results, part)
                write_signals(done, done_jobs, part)
            for position in found:
                write_points(done, [result["positions"][position] for result in results], part / position)
                write_signals(done, done_jobs, part / position, position=position)

        link_across(root, generation, done, analysed, side_by_side)
    workflow.publish_latest(root, generation, analysed=True)


def link_across(root, generation, done, analysed, write):
    """The results of the points `done`, (name, scanned values) in the order
    of the table, side by side in the node nodes/across/<node>/, named by
    the points, their scanned values and their analysis nodes `analysed`;
    `write(folder)` writes them into the node. points/<generation>/analysis
    links to it, under views_lock, while the generation is active and each
    of the points links the analysis node its row names. The same points
    analysed the same way are the node that is there; a link to one of more
    points, by a job that found more of them done, stays."""
    inputs = {
        "slice": "across",
        "points": [[name, values, node] for (name, values), node in zip(done, analysed, strict=True)],
    }
    place = nodes.node_dir(root, "across", nodes.node_of(inputs))
    if nodes.found(place, inputs) is None:
        held = cast("IO[str] | None", nodes.lock(place, wait=True))
        try:
            if nodes.found(place, inputs) is None:  # written while this one waited for the lock
                part = nodes.start(place, "across", inputs, {"code": workflow._commit()}, held)
                write(part)
                nodes.finish(part)
        finally:
            if held is not None:
                held.close()
    view = root / workflow.POINTS / generation / "analysis"
    with workflow.views_lock(root):
        if not workflow.generation_active(root, generation):
            print(f"{root}: {generation} is no longer the run of its seed label: its views are left as they are")
            return
        there = view.resolve() if view.is_symlink() else None
        if there is not None and len(workflow._inputs(there).get("points", [])) > len(done):
            return
        if workflow._analyses(root, generation, [name for name, _ in done]) != list(analysed):
            print(f"{root}: the points of {generation} link other analyses now: {place} is not linked")
            return
        nodes.link(view, place)
    print(f"{view} -> {place}")

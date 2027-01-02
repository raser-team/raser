"""A job in slices: a slice is run again alone when what it reads changed."""

from __future__ import annotations

import json
import os
import secrets
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Callable


@dataclass
class Shared:
    """What a slice reads that no experiment holds: several share it, such
    as the field of a device in ./<device>/field of the current folder. Whether it is done is
    asked of it, not of the marks of the experiment."""

    # (options, files) of a point -> the folder that holds it, or None when
    # it has to be made first
    ready: Callable
    # (kwargs of the command, options, files) of a point: make it, in this
    # process or as jobs on the cluster when the command has -b
    start: Callable
    # (options, files) of a point whose one is not ready -> why making it
    # (again) would not make it ready, or None when it may
    refused: Callable = lambda options, files: None
    # (options, files) of a point -> what tells one making of it from another,
    # as a digest of what it was made from; None when it is not ready. The
    # slices that read it run again when it changes.
    stamp: Callable = lambda options, files: None
    # (options, files) of a point whose one is ready: its owner brings the
    # views it keeps of it up to date, as making it would have
    view: Callable = lambda options, files: None
    # (options, files) of a point -> (folder, stamp) from one look at the
    # shared thing, so that the folder a point links and the stamp it records
    # are of the same one; None where `ready` and `stamp` are enough
    snapshot_of: Callable | None = None
    # (options, files, folder) of a point whose one is ready at `folder`: as
    # `view`, for that folder and not for another one found since
    view_at_of: Callable | None = None
    # optional context manager factory indexing shared lookups for one planning pass
    cache: Callable | None = None

    def snapshot(self, options, files):
        """The folder of a point and what stamps it, from one look."""
        if self.snapshot_of is not None:
            return self.snapshot_of(options, files)
        folder = self.ready(options, files)
        return folder, (None if folder is None else self.stamp(options, files))

    def view_at(self, options, files, folder) -> None:
        """Bring the views up to date for the shared thing at `folder`."""
        if self.view_at_of is not None:
            self.view_at_of(options, files, folder)
        else:
            self.view(options, files)


@dataclass(frozen=True)
class Slice:
    """One stretch of a job, between two of the files it leaves behind."""

    name: str
    # Runs the slice of one job; receives the options as a dict. It may return
    # a dict of what it used that the run could not know before, such as the
    # field it found: `notes` reads it back. It is kept, not judged.
    run: Callable
    keys: tuple = ()  # the options that change what it writes
    # Those of its keys that say how much is measured or drawn, not what:
    # jobs that differ in them alone measured the same thing, and an
    # analysis takes them together. The key that says the most comes first,
    # the number of events before that of the pictures: of the jobs that
    # hold the same events, the one with the largest counts is taken.
    counts: tuple = ()
    kinds: tuple = ()  # the kinds of json file that change what it writes
    # Kept on slice metadata; node sharing on the parameter tree follows which
    # scanned settings each slice and its upstream slices read.
    new_events: bool = True
    # Given: the slice reads something shared with other experiments; the
    # command makes it first where it is not ready, and its jobs wait for it.
    shared: Shared | None = None
    # The slices whose files it reads, by name; None: the one before it.
    needs: tuple | None = None
    # The format of what it writes, raised when the same inputs come to give
    # other files: a node of another format is not taken, and a run that
    # wrote one runs the slice again. 0 is in no node and no run.json.
    version: int = 0
    # Component-specific keys (e.g. emission_version) must leave version to the slice.
    # (files, master seed, job index, saved slice or None). Omit the job
    # index to obtain just the inputs shared by the whole run.
    extra_inputs: Callable | None = None
    # Optional (own_key, common_key) pairs: when options[own_key] is not None,
    # this slice reads own_key (and own_key.*) and ignores common_key
    # (and common_key.*); otherwise it reads common_key and ignores own_key.
    fallbacks: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        if (
            not isinstance(self.version, int)
            or isinstance(self.version, bool)
            or self.version < 0
        ):
            raise ValueError(
                f"slice {self.name}: version {self.version!r}; a whole number from 0"
            )


class Ended(Exception):
    """Raised by a slice that leaves nothing for the slices after it, such as
    a job that recorded no event: the job is done, the later slices are not run."""


def mark(folder, index, name="job") -> Path:
    """The file that says the slice `name` of a job, or the whole job, is done."""
    return Path(folder) / "batch" / f"{name}_{index}.done"


def notes(folder, index, name) -> dict:
    """What the slice `name` of a job left with its mark: what its function
    returned, and "ended" when it ended the job."""
    return json.loads(mark(folder, index, name).read_text() or "{}")


def upstream(slices, k) -> set[int]:
    """The slices the k-th reads the files of, directly or through others."""
    needs = slices[k].needs
    if (needs is None and k <= 0) or (needs is not None and not needs):
        return set()
    index = {piece.name: j for j, piece in enumerate(slices)}
    direct = {k - 1} if needs is None else {index[name] for name in needs}
    found: set[int] = set()
    active: set[int] = {k if k >= 0 else len(slices) + k}
    stack: list[tuple[int, bool]] = [(j, False) for j in direct]
    while stack:
        j, leaving = stack.pop()
        if leaving:
            active.remove(j)
            found.add(j)
            continue
        if j in found:
            continue
        if j in active:
            raise ValueError(f"cyclic slice dependency involving {slices[j].name!r}")
        active.add(j)
        stack.append((j, True))
        piece_needs = slices[j].needs
        parents = (
            {j - 1}
            if piece_needs is None and j > 0
            else {index[name] for name in piece_needs or ()}
        )
        stack.extend((parent, False) for parent in parents if parent not in found)
    return found


def _matches_slice(piece: Slice, key: str) -> bool:
    return key in piece.keys or any(
        key == kind or key.startswith(kind + ".") for kind in piece.kinds
    )


def _key_matches_target(key: str, target: str) -> bool:
    return key == target or key.startswith(target + ".")


def _bypassed_by_fallback(piece: Slice, key: str, options) -> bool:
    if options is None or not piece.fallbacks:
        return False
    for own, common in piece.fallbacks:
        if options.get(own) is not None:
            if _key_matches_target(key, common):
                return True
        else:
            if _key_matches_target(key, own):
                return True
    return False


def owners(slices, key, idle=(), named_only=False, options=None) -> set[int]:
    """The slices that read the option or the kind of file `key`. One that no
    slice names counts for those that read no other slice: changing it runs
    everything again, unless `named_only`. A key this run left idle, or whose
    section is one it left idle, is read by no slice at all: it is in no node."""
    claimed = {k for k, piece in enumerate(slices) if _matches_slice(piece, key)}
    if claimed:
        return {
            k for k in claimed if not _bypassed_by_fallback(slices[k], key, options)
        }
    if named_only:
        return set()
    if key in idle or ("." in key and key.split(".", 1)[0] in idle):
        return set()
    return {k for k in range(len(slices)) if not upstream(slices, k)}


def reads(slices, key, k, idle=(), options=None) -> bool:
    """Whether the k-th slice reads `key`, itself or through a slice it reads."""
    return bool(
        owners(slices, key, idle, options=options) & (upstream(slices, k) | {k})
    )


def to_run_again(slices, old, record) -> set[int]:
    """The slices that read something else in the run `old` than in `record`,
    or read the files of one that did (for example after an upstream format
    version bump)."""
    changed = {
        k
        for k, piece in enumerate(slices)
        if old.get("slices", {}).get(piece.name) != record["slices"][piece.name]
    }
    return {
        k
        for k in range(len(slices))
        if k in changed or bool(upstream(slices, k) & changed)
    }


def left(slices, folder, jobs, again) -> dict:
    """Per slice, the jobs it still has to run: every job of the slices in
    `again`, of the others the jobs without its mark."""
    return {
        piece.name: [
            i for i in jobs if k in again or not mark(folder, i, piece.name).exists()
        ]
        for k, piece in enumerate(slices)
    }


def forget(slices, folder) -> None:
    """Remove the marks of these slices, and those of the whole jobs."""
    for name in [piece.name for piece in slices] + ["job"] * bool(slices):
        for path in (Path(folder) / "batch").glob(f"{name}_*.done"):
            path.unlink()


def run(
    slices,
    folders,
    index,
    options,
    wanted,
    before,
    publish=lambda piece: nullcontext(True),
    call=lambda piece, options: piece.run(options),
    *,
    part_dir=None,
) -> bool:
    """Run the `wanted` slices of one job that have no mark, in order; True
    when every slice of the job is done.

    `folders` gives each slice the seed folder that holds its mark, which is
    another point's when the slice does not read what makes this point
    differ. A slice starts only when the ones it reads (Slice.needs) are done
    there, and is not run when one of them raised `Ended`, which the mark of
    that one says.
    `before` is called with a slice before it runs. The `publish` context
    guards the replacement of its mark, yielding False to stop a superseded
    job. `part_dir` stays in place when a run folder moves. `call` runs a
    slice with the options and returns what goes with its mark; it may say
    {"ended": True} where the slice would raise `Ended`."""
    for k, piece in enumerate(slices):
        if (
            piece.name not in wanted
            or mark(folders[piece.name], index, piece.name).exists()
        ):
            continue
        earlier_ones = [slices[j] for j in sorted(upstream(slices, k))]
        for earlier in earlier_ones:
            if not mark(folders[earlier.name], index, earlier.name).exists():
                raise RuntimeError(
                    f"{piece.name} of job {index} needs {earlier.name}, "
                    f"which is not done in {folders[earlier.name]}"
                )
        done = mark(folders[piece.name], index, piece.name)
        left: dict = {}
        if not any(
            notes(folders[earlier.name], index, earlier.name).get("ended")
            for earlier in earlier_ones
        ):
            before(piece)
            try:
                left = call(piece, options) or {}
            except Ended:
                left = {"ended": True}
        # Different submissions hold different job locks even when they reuse
        # one node. Only the file being published is shared.
        part = (part_dir or done.parent) / f"{done.name}.{secrets.token_hex(8)}.part"
        part.touch(exist_ok=False)
        try:
            part.write_text(json.dumps(left) if left else "")
            with publish(piece) as current:
                if not current:
                    return False
                os.replace(part, done)
        finally:
            part.unlink(missing_ok=True)
    return all(
        mark(folders[piece.name], index, piece.name).exists() for piece in slices
    )

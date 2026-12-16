"""Nodes: what a stage wrote for one set of inputs, known by those inputs.

A node is a folder <root>/nodes/<stage>/<node>/ (a field: <project>/field/<node>/)
with what the stage wrote and a node.json. Its name is the first DIGITS hex
digits of the fingerprint, the sha256 of the canonical json of its inputs: the
settings the stage reads, the part of the component files it uses, the nodes
it reads and its seed. The commit of the code and the state
are in node.json and not in the name.

A node is written as <node>.<process>_<random>.part/, one per writer, and
takes its name when it is whole. An experiment publishes the stage links and points.json of
one complete generation. Only scans add points/<point>/ and only stages
with multiple jobs add a job number.
"""

from __future__ import annotations

import errno
import fcntl
import hashlib
import json
import math
import os
import re
import secrets
import shutil
import sys
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import IO

import numpy as np

from raser.supports.paths import refuse_in_templates

DIGITS = 12  # hex digits of the fingerprint that name a node
STATES = ("running", "done", "ended")
# The longest name of a point, in bytes. A file system takes 255, and the
# lock and the part of a name add up to 14.
NAME_BYTES = 200


class Running(SystemExit):
    """Another process writes this node now."""


def canonical(value) -> object:
    """`value` with one spelling for one value: a float that is a whole number
    is that int (the text of a config gives 1 or 1.0 for the same
    number), any other float is kept to the last bit. A bool is not a number.
    Numbers that are not finite, keys that are not text and values that are
    not json are refused."""
    if isinstance(value, bool) or value is None or isinstance(value, (str, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(
                f"{value!r}: a node cannot read a number that is not finite"
            )
        return int(value) if value.is_integer() else value
    if isinstance(value, dict):
        if not all(isinstance(key, str) for key in value):
            raise TypeError(
                f"keys {sorted(map(repr, value))}: a node reads keys that are text"
            )
        return {key: canonical(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [canonical(item) for item in value]
    raise TypeError(f"{value!r}: a node reads json values, not {type(value).__name__}")


def number_text(value: int | float) -> str:
    """The text of a number in a point name, one text for one value: two
    finite numbers, int or float, have the same text exactly when they are
    equal.

    A float, and an int that a float holds exactly, is written with the
    shortest digits that give that float back: fixed-point when the base-10
    exponent is in [-4, 6), else <mantissa>e±XX. An int that no float holds is
    written with all its digits and no "e"; of more than NAME_BYTES digits it
    is refused.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{value!r}: expected int or float, not {type(value).__name__}")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError(f"{value!r}: a point name cannot hold a number that is not finite")
    if value == 0:
        return "0"
    # An int compares with a float exactly, and the first test keeps float()
    # from overflowing.
    if isinstance(value, int) and not (abs(value) <= sys.float_info.max and float(value) == value):
        if abs(value) >= 10**NAME_BYTES:
            # The value is not in the message: Python writes no int of more than 4300 digits.
            raise ValueError(f"an integer of more than {NAME_BYTES} digits cannot name a point")
        return str(value)
    sign = "-" if value < 0 else ""
    text_repr = repr(abs(float(value)))
    if "e" in text_repr:
        mant, exp_str = text_repr.split("e")
        exp10 = int(exp_str)
    else:
        mant, exp10 = text_repr, 0
    whole, frac = mant.split(".") if "." in mant else (mant, "")
    raw_digits = whole + frac
    stripped_leading = raw_digits.lstrip("0")
    sci_exp = exp10 + len(whole) - 1 - (len(raw_digits) - len(stripped_leading))
    digits = stripped_leading.rstrip("0")
    if -4 <= sci_exp < 6:
        if sci_exp >= len(digits) - 1:
            return sign + digits + "0" * (sci_exp - len(digits) + 1)
        if sci_exp >= 0:
            pos = sci_exp + 1
            return sign + digits[:pos] + "." + digits[pos:]
        return sign + "0." + "0" * (-sci_exp - 1) + digits
    mantissa = digits[0] if len(digits) == 1 else f"{digits[0]}.{digits[1:]}"
    return f"{sign}{mantissa}e{sci_exp:+03d}"


def check_name(name: str) -> str:
    """`name`, that of a point folder or link; ValueError when a nonempty name
    is not a single path component or is longer than NAME_BYTES."""
    if name and (
        "/" in name
        or "\\" in name
        or "\x00" in name
        or name in (".", "..")
        or Path(name).parts != (name,)
    ):
        raise ValueError(
            f"the point name {name!r} is not a single folder name: "
            "avoid path separators and '.' or '..' in scan names and values"
        )
    if (size := len(name.encode())) > NAME_BYTES:
        raise ValueError(
            f"the point name {name[:60]}... is {size} bytes long, more than {NAME_BYTES}: "
            "scan fewer settings at once or use shorter values and names"
        )
    return name


def text(inputs) -> str:
    """The canonical json of the inputs of a node: keys sorted, no spaces."""
    return json.dumps(
        canonical(inputs),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    )


def fingerprint(inputs) -> str:
    return hashlib.sha256(text(inputs).encode()).hexdigest()


def node_of(inputs) -> str:
    return fingerprint(inputs)[:DIGITS]


def file_digest(path) -> str:
    """The sha256 of a file a component names by its path, such as a mesh, a
    macro or a .cir: its content is an input, its path is not."""
    with open(path, "rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def _derive_seed(*parts: int | str) -> int:
    """Transparent deterministic positive 31-bit integer seed via numpy SeedSequence.

    Each part carries an explicit type tag and length/word count (ints as
    type=0, sign, uint32 word count, little-endian uint32 words; strings as
    type=1, UTF-8 byte length, bytes) so distinct tuples never collide, and
    mapped to [1, 2**31 - 1] (ROOT TRandom3 treats 0 as random).
    """
    entropy: list[int] = []
    for part in parts:
        if isinstance(part, bool) or not isinstance(part, (int, str)):
            raise TypeError(f"{part!r}: seed derivation takes int or str, not {type(part).__name__}")
        if isinstance(part, int):
            sign = 0 if part >= 0 else 1
            mag = abs(part)
            words: list[int] = []
            while True:
                words.append(mag & 0xFFFFFFFF)
                mag >>= 32
                if mag == 0:
                    break
            entropy.extend((0, sign, len(words), *words))
        else:
            raw = part.encode("utf-8")
            entropy.extend((1, len(raw), *raw))
    raw_seed = int(np.random.SeedSequence(entropy).generate_state(1, dtype=np.uint32)[0])
    return 1 + (raw_seed % (2**31 - 1))


def job_seed(seed, index, axes=None) -> int:
    """The deterministic positive 31-bit integer seed of job `index` under
    master `seed` at the parameter-tree branch `axes` (canonical address -> value).
    The display name of the point is not in it."""
    return _derive_seed(int(seed), int(index), text(axes or {}))


def stage_seed(seed, stage) -> int:
    """The deterministic positive 31-bit integer seed of `stage` derived from `seed`."""
    return _derive_seed(int(seed), str(stage))


def slice_seed(seed, index, stage, axes=None) -> int:
    """The deterministic positive 31-bit integer seed of slice `stage` of job
    `index` under master `seed`, branched solely on the scanned parameters `axes`
    read up to that slice."""
    return _derive_seed(int(seed), int(index), text(axes or {}), str(stage))


def node_dir(root, stage, node) -> Path:
    return Path(root) / "nodes" / stage / node


def lock(folder, wait=False) -> IO[str] | None:
    """Hold the lock of the node `folder` until the handle is closed or the
    process ends; Running when another process holds it, or with `wait`,
    once that process lets it go. A file system that cannot lock gets a
    warning, and the run goes on."""
    folder = Path(folder)
    refuse_in_templates(folder)
    path = folder.with_name(f".{folder.name}.lock")
    resolved = refuse_in_templates(path)
    resolved.parent.mkdir(parents=True, exist_ok=True)
    handle = open(resolved, "a")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        raise Running(
            f"{folder} is written by another process now; run the command again when it is done"
        ) from None
    except OSError as error:
        handle.close()
        if error.errno not in (
            errno.ENOLCK,
            errno.ENOTSUP,
            errno.EOPNOTSUPP,
            errno.EINVAL,
        ):
            raise
        print(
            f"warning: {path} cannot be locked here ({error.strerror}): nothing keeps another command off it"
        )
        return None
    return handle


def _write_json(path, content) -> None:
    part = path.with_name(path.name + ".part")
    part.write_text(
        json.dumps(content, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    os.replace(part, path)


def read(folder) -> dict:
    return json.loads((Path(folder) / "node.json").read_text(encoding="utf-8"))


def found(folder, inputs) -> dict | None:
    """The node.json of the whole node `folder`, None when there is none.
    One that read other inputs under the same name is refused: the name is
    DIGITS digits of the fingerprint, the whole of it is compared."""
    folder = Path(folder)
    if not (folder / "node.json").is_file():
        return None
    record = read(folder)
    if record["fingerprint"] != fingerprint(inputs):
        raise RuntimeError(
            f"{folder} read other inputs than this node: two fingerprints share the name {folder.name}"
        )
    return record


def start(folder, stage, inputs, noted, held=None) -> Path:
    """<folder>.<process>_<random>.part/, empty but for its node.json in the
    state "running": where this writer, and no other, writes. `held`, the
    handle of the lock of the node (lock()) the caller holds: no other writer
    writes the node then, and the parts interrupted ones left are removed.
    Without it, as on a file system that cannot lock, two writers of the
    same node each write a whole part of their own, and no part of another
    is touched. `noted` (job, code) is kept and not read into
    the name."""
    folder = Path(folder)
    if held is not None:
        for left in folder.parent.glob(f"{folder.name}.*.part"):
            shutil.rmtree(left)
    part = folder.with_name(f"{folder.name}.{os.getpid()}_{secrets.token_hex(4)}.part")
    part.parent.mkdir(parents=True, exist_ok=True)
    part.mkdir()
    record = {
        "stage": stage,
        "node": folder.name,
        "fingerprint": fingerprint(inputs),
        "inputs": canonical(inputs),
        **noted,
        "state": "running",
        "notes": {},
    }
    _write_json(part / "node.json", record)
    return part


def finish(part, state="done", notes=None) -> Path:
    """Give the node written in `part` its name, in the state "done", or
    "ended" for a stage that left nothing for the stages after it. The keys
    the stage itself wrote into node.json stay."""
    if state not in ("done", "ended"):
        raise ValueError(f"a node is finished done or ended, not {state}")
    part = Path(part)
    record = read(part)
    record["state"] = state
    record["notes"] = notes or {}
    _write_json(part / "node.json", record)
    folder = part.with_name(record["node"])
    try:
        os.rename(part, folder)
    except OSError as error:
        # Another writer of the same inputs named its whole node first: that
        # one is the node, and this part goes.
        if error.errno not in (errno.EEXIST, errno.ENOTEMPTY) or found(folder, record["inputs"]) is None:
            raise
        shutil.rmtree(part)
    return folder


def code_differs(record, code) -> str | None:
    """The note for a node written by another version of the code; it is used all the same."""
    if record.get("code") == code:
        return None
    return f"note: {record['stage']} node {record['node']} was written by {record.get('code')}, the code is {code} now"


def link(place, target) -> None:
    """`place` -> the node `target`, or a file in it, relative; a link that
    was there follows the new node."""
    link = Path(place)
    target = Path(target)
    if not target.exists():
        raise FileNotFoundError(f"{target}: no node to link {link} to")
    if link.parent.is_symlink():
        raise FileExistsError(
            f"{link.parent} is a symlink: cannot create {link.name} inside it"
        )
    if os.path.lexists(link) and not link.is_symlink():
        raise FileExistsError(f"{link} is not a link: a point view holds only links")
    link.parent.mkdir(parents=True, exist_ok=True)
    # Different drawing nodes have independent locks but share a public link.
    part = link.with_name(f".{link.name}.{secrets.token_hex(4)}.part")
    part.symlink_to(os.path.relpath(target, link.parent))
    try:
        os.replace(part, link)
    finally:
        part.unlink(missing_ok=True)


def publish_plots(node: Path, folder: Path) -> Path:
    """Expose the plots of a completed drawing without moving its files."""
    refuse_in_templates(folder)
    view = folder / "plots"
    if view.exists() and not view.is_symlink():
        raise FileExistsError(f"{view} is not a link: move it aside before drawing")
    link(view, node / "plots")
    return view


def _node_plots(path: Path, store: Path) -> bool:
    """Is this a plots directory directly under a fingerprinted node?"""
    return (
        path.name == "plots"
        and path.parent.parent == store
        and re.fullmatch(rf"[0-9a-f]{{{DIGITS}}}", path.parent.name) is not None
    )


def publish_plot_files(node: Path, folder: Path, names: list[str]) -> Path:
    """Publish each figure separately so different drawings can share a directory."""
    view = folder / "plots"
    targets = {name: node / "plots" / name for name in names}
    for target in targets.values():
        if not target.is_file():
            raise FileNotFoundError(f"{target}: missing drawing")

    # Different modes lock different nodes but share this directory.
    with lock(view, wait=True) or nullcontext():
        conflict = FileExistsError(f"{view} is occupied: move it aside before drawing")
        if view.is_symlink():
            # Retain the figures exposed by the previous whole-directory link.
            old_link = view.readlink()
            previous = folder / old_link
            if not _node_plots(previous, node.parent):
                raise conflict
            for path in previous.glob("*"):
                if path.suffix in (".png", ".pdf") and path.is_file():
                    targets.setdefault(path.name, path)
            # A directory cannot replace a symlink directly. Prepare the
            # links at the same depth before removing the old entry.
            with TemporaryDirectory(dir=folder, prefix=".plots.") as staging:
                for name, target in targets.items():
                    link(Path(staging) / name, target)
                shutil.copymode(node / "plots", staging)
                view.unlink()
                try:
                    os.replace(staging, view)
                except BaseException:
                    view.symlink_to(old_link)
                    raise
            return view
        if view.exists():
            if not view.is_dir():
                raise conflict
            store = Path("..") / node.parent.relative_to(folder)
            for path in view.iterdir():
                if not path.is_symlink() or path.suffix not in (".png", ".pdf"):
                    raise conflict
                dest = path.readlink()
                if dest.name != path.name or not _node_plots(dest.parent, store):
                    raise conflict
        for name, target in targets.items():
            link(view / name, target)
    return view


def write_points(root, rows) -> Path:
    """<root>/points.json, the table of the points: per point the value of
    each scanned setting and the nodes of each stage, a list over the jobs
    for the stages run job by job."""
    path = Path(root) / "points.json"
    _write_json(path, canonical(rows))
    return path

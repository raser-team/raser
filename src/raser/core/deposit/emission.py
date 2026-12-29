"""Source-local collimator geometry and exit records, independent of transport."""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

import h5py
import numpy as np

from raser.supports.seeding import MAX_INT64, as_positive_seed

DEFAULT_EMISSION_BLOCK_DECAYS = 1_000_000
EMISSION_BLOCK_DECAYS = DEFAULT_EMISSION_BLOCK_DECAYS
MAX_CONSECUTIVE_EMPTY_BLOCKS = 16
GEOMETRY_TOLERANCE_UM = 1e-5
_MAX_GENERATED = 2**31 - 1  # G4RunManager::BeamOn takes G4int
_UNIT_TOL = 1e-12
NEUTRINO_PDGS = frozenset((12, -12, 14, -14, 16, -16))


def _integer(value: int, name: str, minimum: int = 0, maximum: int = MAX_INT64) -> int:
    if type(value) not in (int, np.int64) or not minimum <= value <= maximum:
        raise ValueError(f"{name} must be an integer in [{minimum}, {maximum}]")
    return int(value)


def _length(value: float, name: str, *, positive: bool = False) -> float:
    if (
        type(value) not in (int, float, np.float64)
        or not math.isfinite(value)
        or value < 0
        or (positive and value == 0)
    ):
        raise ValueError(f"invalid {name}: {value!r}")
    return float(value)


@dataclass(frozen=True)
class Collimator:
    """Square prism with a cylindrical bore. All dimensions are in um."""

    material: str
    length: float
    radius: float
    outer_side: float

    def __post_init__(self) -> None:
        if not isinstance(self.material, str) or not self.material.strip():
            raise ValueError("collimator material must be a nonempty name")
        _length(self.length, "length", positive=True)
        _length(self.radius, "radius", positive=True)
        if _length(self.outer_side, "outer_side") <= 2 * self.radius:
            raise ValueError("outer_side must exceed the bore diameter")


def parse_collimator(source: dict) -> Collimator:
    if source.get("kind") != "decay_source" or not source.get("nuclides"):
        raise ValueError("a collimator needs a decay_source with nuclides")
    mixed = source.keys() & {"particles", "par_num"}
    if source.get("par_cone") is not None:
        mixed.add("par_cone")
    if mixed:
        raise ValueError(f"collimator cannot be combined with {sorted(mixed)}")
    nuclides = source["nuclides"]
    if (
        not isinstance(nuclides, list)
        or any(
            not isinstance(pair, list)
            or len(pair) != 2
            or any(type(i) is not int for i in pair)
            or not 0 < pair[0] <= pair[1]
            for pair in nuclides
        )
        or len(set(map(tuple, nuclides))) != len(nuclides)
    ):
        raise ValueError("expected distinct nuclides [Z, A] with 0 < Z <= A")
    _length(source.get("par_radius", 0), "par_radius")
    spec = source.get("collimator")
    if not isinstance(spec, dict) or spec.keys() != {
        "material",
        "length",
        "radius",
        "outer_side",
    }:
        raise ValueError(
            "collimator needs exactly material, length, radius, outer_side"
        )
    return Collimator(**spec)


def min_exit_distance(point_um: Sequence[float], collimator: Collimator) -> float:
    """Shortest distance in um to the bore, exit or square sides, from material only."""
    x, y, z = point_um
    half = collimator.outer_side / 2
    rho = math.hypot(x, y)
    tol = GEOMETRY_TOLERANCE_UM
    if (
        not all(map(math.isfinite, point_um))
        or rho < collimator.radius - tol
        or not -collimator.length - tol <= z <= tol
        or max(abs(x), abs(y)) > half + tol
    ):
        raise ValueError("electron must be in the collimator material")
    # Navigation may still assign a point just outside the solid to this volume.
    if z < -collimator.length:
        return 0.0
    return max(0.0, min(rho - collimator.radius, -z, half - abs(x), half - abs(y)))


def should_stop_electron(
    point_um: Sequence[float], csda_range_um: float, collimator: Collimator
) -> bool:
    """Equation (23), using the range at the electron's current energy."""
    return _length(csda_range_um, "csda_range") < min_exit_distance(
        point_um, collimator
    )


class ExitParticle(NamedTuple):
    """Signed PDG code, exit position (um), unit direction, MeV and seconds."""

    particle: int
    x: float
    y: float
    dx: float
    dy: float
    dz: float
    ekin: float
    t: float


_ATTRS = {
    "decays": np.float64,
    "generated_fraction": np.float64,
    "emitted": np.int64,
    "block": np.int64,
    "seed": np.int64,
}
_COLUMNS = {
    "event": np.int64,
    "count": np.int64,
    "particle": np.int64,
    **dict.fromkeys(ExitParticle._fields[1:], np.float64),
}


@dataclass(frozen=True)
class EmissionBlock:
    """One block. Event and count index decays, the other columns index particles."""

    decays: float
    generated_fraction: float
    emitted: int
    block: int
    seed: int
    event: np.ndarray
    count: np.ndarray
    particle: np.ndarray
    x: np.ndarray
    y: np.ndarray
    dx: np.ndarray
    dy: np.ndarray
    dz: np.ndarray
    ekin: np.ndarray
    t: np.ndarray

    @property
    def generated(self) -> int:
        if not self.decays.is_integer() or not 1 <= self.decays <= _MAX_GENERATED:
            raise ValueError("decays must be a positive G4int")
        return int(self.decays)

    def validate(self) -> None:
        for name, dtype in _ATTRS.items():
            value = getattr(self, name)
            if (
                type(value) not in (dtype, int if dtype is np.int64 else float)
                or np.asarray(value).dtype != dtype
                or not math.isfinite(value)
            ):
                raise ValueError(f"{name} must be a finite {dtype.__name__} scalar")
        if self.generated_fraction != 1.0 or self.block < 0 or self.seed <= 0:
            raise ValueError("invalid generated_fraction, block or seed")
        for name, dtype in _COLUMNS.items():
            column = getattr(self, name)
            if (
                not isinstance(column, np.ndarray)
                or column.dtype != dtype
                or column.ndim != 1
                or not np.isfinite(column).all()
            ):
                raise ValueError(f"{name} must be a finite 1D {dtype.__name__} array")
        if len(self.event) != self.emitted or len(self.count) != self.emitted:
            raise ValueError("event and count must each have emitted entries")
        if (
            np.any(self.event < 0)
            or np.any(self.event >= self.generated)
            or np.any(self.event[1:] <= self.event[:-1])
        ):
            raise ValueError("event must increase strictly within [0, generated)")
        if np.any(self.count <= 0) or sum(map(int, self.count)) != len(self.particle):
            raise ValueError("positive counts must sum to the number of particles")
        if any(
            len(getattr(self, name)) != len(self.particle)
            for name in ExitParticle._fields
        ):
            raise ValueError("inconsistent particle column sizes")
        if np.isin(self.particle, tuple(NEUTRINO_PDGS)).any():
            raise ValueError("neutrinos do not belong in emission.h5")
        norm = np.hypot(np.hypot(self.dx, self.dy), self.dz)
        if np.any(self.dz <= 0) or np.any(np.abs(norm - 1) > _UNIT_TOL):
            raise ValueError("exit directions must be forward unit vectors")
        if np.any(self.ekin < 0) or np.any(self.t < 0):
            raise ValueError("ekin and t must be nonnegative")


def build_emission_block(
    block: int,
    seed: int,
    generated_decays: int,
    decay_records: Iterable[tuple[int, Iterable[ExitParticle]]],
) -> EmissionBlock:
    """Reduce first exit crossings grouped by raw decay. Missing event IDs are allowed."""
    generated = _integer(generated_decays, "generated_decays", 1, _MAX_GENERATED)
    events: list[int] = []
    counts: list[int] = []
    particles: list[ExitParticle] = []
    previous = -1
    for event, crossings in decay_records:
        event = _integer(event, "event")
        if not previous < event < generated:
            raise ValueError(f"out-of-order or out-of-range event {event}")
        previous = event
        start = len(particles)
        for p in crossings:
            pdg = _integer(p.particle, "particle", -MAX_INT64 - 1)
            if pdg not in NEUTRINO_PDGS:
                particles.append(p)
        if len(particles) > start:
            events.append(event)
            counts.append(len(particles) - start)
    columns = {
        name: np.asarray([getattr(p, name) for p in particles], dtype=_COLUMNS[name])
        for name in ExitParticle._fields
    }
    result = EmissionBlock(
        float(generated),
        1.0,
        len(events),
        _integer(block, "block"),
        as_positive_seed(seed, max_value=MAX_INT64),
        np.asarray(events, dtype=np.int64),
        np.asarray(counts, dtype=np.int64),
        **columns,
    )
    result.validate()
    return result


def write_emission(path: Path, block: EmissionBlock) -> None:
    """Create one validated file. Never truncate an existing block."""
    block.validate()
    with h5py.File(path, "x") as file:
        for name, dtype in _ATTRS.items():
            file.attrs.create(name, getattr(block, name), dtype=dtype)
        for name in _COLUMNS:
            file.create_dataset(name, data=getattr(block, name))


def read_emission(path: Path) -> EmissionBlock:
    """Require the exact schema, including the zero-length columns of an empty block."""
    with h5py.File(path, "r") as file:
        if set(file.attrs) != _ATTRS.keys() or set(file) != _COLUMNS.keys():
            raise ValueError(f"{path}: unexpected or missing emission fields")
        attrs = {}
        for name, dtype in _ATTRS.items():
            attr = file.attrs.get_id(name)
            if attr.shape != () or attr.dtype != dtype:
                raise ValueError(f"{path}: invalid attribute {name}")
            attrs[name] = file.attrs[name].item()
        columns = {}
        for name, dtype in _COLUMNS.items():
            column = file[name]
            if (
                not isinstance(column, h5py.Dataset)
                or column.ndim != 1
                or column.dtype != dtype
            ):
                raise ValueError(f"{path}: invalid dataset {name}")
            columns[name] = column[:]
    block = EmissionBlock(**attrs, **columns)
    block.validate()
    return block


class DecayRow(NamedTuple):
    block: int
    event: int
    particles: tuple[ExitParticle, ...]


def _row(block: EmissionBlock, index: int, start: int) -> DecayRow:
    stop = start + int(block.count[index])
    values = (getattr(block, name)[start:stop] for name in ExitParticle._fields)
    return DecayRow(
        block.block, int(block.event[index]), tuple(map(ExitParticle, *values))
    )


def iter_decay_rows(block: EmissionBlock) -> Iterator[DecayRow]:
    """Yield all particles of one decay together, in raw event order."""
    start = 0
    for i, count in enumerate(block.count):
        yield _row(block, i, start)
        start += int(count)


def slice_replay_event(
    blocks: Iterable[EmissionBlock], global_event_index: int
) -> DecayRow:
    """Locate a zero-based downstream event in the consecutive source blocks."""
    i = _integer(global_event_index, "global_event_index")
    for number, block in enumerate(blocks):
        if block.block != number:
            raise ValueError(f"expected source block {number}")
        if i < block.emitted:
            return _row(block, i, int(block.count[:i].sum()))
        i -= block.emitted
    raise IndexError(global_event_index)


def aggregate_emission(
    used_blocks: Sequence[EmissionBlock],
    rows_consumed_per_block: Sequence[int | None],
    recorded_events: int,
    *,
    n_nuclides: int | None = None,
    activity_bq: float | None = None,
) -> dict:
    """Equation (24). Zero rows counts a completed empty block. None marks prefetch."""
    used = []
    generated = 0
    ended = False
    for number, (block, rows) in enumerate(
        zip(used_blocks, rows_consumed_per_block, strict=True)
    ):
        if block.block != number:
            raise ValueError(f"expected source block {number}")
        if rows is not None:
            rows = _integer(rows, "rows consumed")
        if rows is None or (rows == 0 and block.emitted):
            ended = True
            continue
        if ended or rows > block.emitted:
            raise ValueError("replay must consume a prefix of the available rows")
        used.append(block)
        generated += rows
        ended = rows < block.emitted
    recorded = _integer(recorded_events, "recorded_events")
    if not used or recorded > generated:
        raise ValueError("expected used blocks and recorded_events <= generated_events")
    emitted = sum(block.emitted for block in used)
    decays = math.fsum(block.decays for block in used)
    eps = emitted / decays
    result: dict = {
        "blocks_used": [block.block for block in used],
        "sum_emitted": emitted,
        "sum_decays": decays,
        "generated_events": generated,
        "recorded_events": recorded,
        "emission_probability": eps,
        "recorded_per_full_decay": recorded / generated * eps if generated else 0.0,
    }
    if n_nuclides is not None or activity_bq is not None:
        if n_nuclides is None or activity_bq is None:
            raise ValueError(
                "emission rate requires n_nuclides and activity_bq together"
            )
        result["emission_rate_hz"] = (
            _integer(n_nuclides, "n_nuclides", 1)
            * _length(activity_bq, "activity_bq")
            * eps
        )
    return result


class Replay:
    """A single-pass sequence. Request the next block only on the next event."""

    def __init__(self, load: Callable[[int], tuple[str, EmissionBlock]]):
        self.load = load
        self.blocks: list[dict] = []

    def rows(self, start_event: int) -> Iterator[DecayRow]:
        skip = _integer(start_event, "start_event")
        number = 0
        empty = 0
        while True:
            name, block = self.load(number)
            if block.block != number:
                raise ValueError(f"expected source block {number}")
            number += 1
            empty = 0 if block.emitted else empty + 1
            if empty >= MAX_CONSECUTIVE_EMPTY_BLOCKS:
                raise RuntimeError(
                    f"{empty} consecutive empty emission blocks ending at block {block.block}"
                )
            if skip and skip >= block.emitted:
                skip -= block.emitted
                continue
            usage = dict(
                node=name,
                block=block.block,
                seed=block.seed,
                first_row=skip,
                stop_row=skip,
                emitted=block.emitted,
                decays=block.decays,
            )
            self.blocks.append(usage)
            offset = int(block.count[:skip].sum())
            for i in range(skip, block.emitted):
                row = _row(block, i, offset)
                offset += len(row.particles)
                usage["stop_row"] = i + 1
                yield row
            skip = 0

    @property
    def probability(self) -> float:
        return sum(b["emitted"] for b in self.blocks) / math.fsum(
            b["decays"] for b in self.blocks
        )

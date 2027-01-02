"""The one place where the random generators of a job are seeded."""

from __future__ import annotations

import math
from typing import Any

import numpy as np
from scipy.stats import levy_stable

MAX_INT64 = 2**63 - 1
SEED_MODULUS = MAX_INT64
MAX_ROOT_SEED = 2**32 - 1
_job_seed: int | None = None
_reset_count = 0
_streams: dict[str, SeededGenerator] = {}


class SeededGenerator:
    """Per-subprocess random generator backed by a 64-bit NumPy Generator.

    Exposes the draw methods used across RASER; none of them uses ROOT.
    """

    def __init__(self, seed: int | None = None) -> None:
        self.seed = seed
        self._rng = np.random.default_rng(seed)

    @property
    def rng(self) -> np.random.Generator:
        return self._rng

    def Rndm(self) -> float:
        return float(self._rng.random())

    def Uniform(self, a: float = 1.0, b: float | None = None) -> float:
        if b is None:
            return float(self._rng.uniform(0.0, a))
        return float(self._rng.uniform(a, b))

    def Gaus(self, mean: float = 0.0, sigma: float = 1.0) -> float:
        return float(self._rng.normal(mean, sigma))

    def Binomial(self, ntot: int, prob: float) -> int:
        return int(self._rng.binomial(int(ntot), float(prob)))

    def Integer(self, imax: int) -> int:
        return int(self._rng.integers(0, int(imax)))

    def Landau(self, mpv: float = 0.0, sigma: float = 1.0, size: int | None = None) -> Any:
        """Landau draws with location `mpv` and scale `sigma`, the parameters
        of ROOT's TRandom::Landau: mpv + sigma * Z, with Z = a X + ln a,
        a = pi/2, and X the stable law of index 1 and skewness 1 (S1).
        One float without `size`, an array of `size` draws with it;
        zero for sigma <= 0."""
        if sigma <= 0:
            return 0.0 if size is None else np.zeros(size)
        a = math.pi / 2
        x = levy_stable.rvs(1.0, 1.0, size=1 if size is None else size, random_state=self._rng)
        draws = float(mpv) + float(sigma) * (a * x + math.log(a))
        return float(draws[0]) if size is None else draws


def as_positive_seed(value: object, *, max_value: int | None = None) -> int:
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, (int, np.integer)) or int(value) <= 0:
        raise ValueError(f"seed must be a positive integer, not {value!r}")
    number = int(value)
    if max_value is not None and number > max_value:
        raise ValueError(f"seed must be at most {max_value}, not {value!r}")
    return number


def reset_count() -> int:
    """Number of times `seed_generators` has reseeded the global generators."""
    return _reset_count


def _uint32_limbs(value: int) -> list[int]:
    limbs: list[int] = []
    while value:
        limbs.append(value & 0xFFFFFFFF)
        value >>= 32
    return limbs


def _parts(parts: tuple[object, ...]) -> list[int]:
    entropy: list[int] = [len(parts)]
    for part in parts:
        if isinstance(part, (bool, np.bool_)):
            raise ValueError(f"seed part must be an integer or string, not {part!r}")
        if isinstance(part, (int, np.integer)):
            value = int(part)
            tag = 1 if value >= 0 else 2
            limbs = _uint32_limbs(abs(value))
            entropy.extend([tag, len(limbs), *limbs])
        elif isinstance(part, str):
            encoded = part.encode("utf-8")
            entropy.extend([3, len(encoded), *encoded])
        else:
            raise ValueError(f"seed part must be an integer or string, not {part!r}")
    # non-zero terminator: numpy SeedSequence zero-pads/strips trailing zero words
    entropy.append(1)
    return entropy


def derive_seed(*parts: int | np.integer | str) -> int:
    if not parts:
        raise ValueError("at least one seed part is required")
    raw = int(np.random.SeedSequence(_parts(parts)).generate_state(1, dtype=np.uint64)[0])
    return 1 + raw % SEED_MODULUS


def current_seed() -> int | None:
    return _job_seed


def event_seed(slice_seed: int | np.integer, event_id: int | np.integer) -> int:
    base = as_positive_seed(slice_seed)
    if isinstance(event_id, (bool, np.bool_)) or not isinstance(event_id, (int, np.integer)):
        raise ValueError(f"event_id must be an integer, not {event_id!r}")
    return derive_seed(base, "event", int(event_id))


def subprocess_seed(ev_seed: int | np.integer, *tags: int | np.integer | str) -> int:
    base = as_positive_seed(ev_seed)
    if not tags:
        raise ValueError("at least one subprocess tag is required")
    return derive_seed(base, *tags)


def _seed_sequence(entropy: list[int | np.ndarray]) -> np.ndarray:
    """NumPy 2.0.2 random/bit_generator.pyx, one uint64 per independent column.

    Fixed words broadcast across columns. Both encodings below have at least
    four words, so SeedSequence never needs to pad the initial pool.
    """
    words = [np.asarray(word, dtype=np.uint32).reshape(-1) for word in entropy]
    constant = 0x43B0D7E5

    def hashmix(word: np.ndarray, multiplier: int = 0x931E8875) -> np.ndarray:
        nonlocal constant
        value = word ^ constant
        constant = (constant * multiplier) & 0xFFFFFFFF
        value *= constant
        return value ^ (value >> 16)

    def mix(left: np.ndarray, right: np.ndarray) -> np.ndarray:
        value = 0xCA01F9DD * left - 0x4973F715 * hashmix(right)
        return value ^ (value >> 16)

    pool = [hashmix(word) for word in words[:4]]
    for src in range(4):
        for dst in range(4):
            if src != dst:
                pool[dst] = mix(pool[dst], pool[src])
    for word in words[4:]:
        for dst in range(4):
            pool[dst] = mix(pool[dst], word)

    constant = 0x8B51F9DD
    low, high = (hashmix(word, 0x58F38DED).astype(np.uint64) for word in pool[:2])
    raw = low | (high << 32)
    return (1 + raw % SEED_MODULUS).astype(np.int64)


def _derive_seeds(
    before: tuple[object, ...], values: np.ndarray, after: tuple[object, ...]
) -> np.ndarray:
    """Vectorize one integer part, retaining the scalar encoding of all others."""
    prefix = [len(before) + 1 + len(after), *_parts(before)[1:-1]]
    suffix = _parts(after)[1:]  # includes the nonzero terminator
    negative = values < 0
    unsigned = values.astype(np.uint64, copy=False)
    magnitude = np.where(negative, -unsigned, unsigned)
    # Zero has no limbs. Group by length, not by position in the batch.
    lengths = (magnitude != 0).astype(np.uint8) + (magnitude > 0xFFFFFFFF)
    result = np.empty(values.size, dtype=np.int64)
    for length in range(3):
        mask = lengths == length
        if mask.any():
            group = magnitude[mask]
            tag = np.where(negative[mask], 2, 1)
            limbs = [(group >> (32 * i)).astype(np.uint32) for i in range(length)]
            result[mask] = _seed_sequence([*prefix, tag, length, *limbs, *suffix])
    return result


def _integer_array(values: np.ndarray) -> bool:
    return isinstance(values, np.ndarray) and values.ndim == 1 and values.dtype.kind in "iu"


def _event_seeds(slice_seed: int | np.integer, event_ids: np.ndarray) -> np.ndarray:
    base = as_positive_seed(slice_seed)
    if not _integer_array(event_ids):
        raise ValueError("event_ids must be a one-dimensional integer array")
    return _derive_seeds((base, "event"), event_ids, ())


def _subprocess_seeds(ev_seeds: np.ndarray, *tags: int | np.integer | str) -> np.ndarray:
    if not _integer_array(ev_seeds) or (ev_seeds <= 0).any():
        raise ValueError("event seeds must be a one-dimensional positive integer array")
    if not tags:
        raise ValueError("at least one subprocess tag is required")
    return _derive_seeds((), ev_seeds, tags)


def generator_for_seed(seed: int | np.integer | None) -> SeededGenerator:
    if seed is None:
        return SeededGenerator(None)
    return SeededGenerator(as_positive_seed(seed, max_value=MAX_INT64))


def seed_generators(seed: int) -> None:
    """Set the job seed and start every stream anew."""
    global _job_seed, _reset_count
    _job_seed = as_positive_seed(seed, max_value=MAX_ROOT_SEED)
    _reset_count += 1
    _streams.clear()


def stream(name: str) -> SeededGenerator:
    """The generator of `name`, derived transparently from the job seed."""
    if name not in _streams:
        seed: int | None = None
        if _job_seed is not None:
            raw = int(
                np.random.SeedSequence(_parts((_job_seed, name))).generate_state(
                    1, dtype=np.uint32
                )[0]
            )
            seed = 1 + raw % (2**31 - 1)
        _streams[name] = SeededGenerator(seed)
    return _streams[name]

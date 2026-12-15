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

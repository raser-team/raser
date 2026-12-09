"""The one place where the random generators of a job are seeded."""

from __future__ import annotations

import random
from typing import Any

import numpy as np

MAX_INT64 = 2**63 - 1
SEED_MODULUS = MAX_INT64
MAX_ROOT_SEED = 2**32 - 1
_job_seed: int | None = None
_reset_count = 0
_streams: dict[str, Any] = {}


class SeededGenerator:
    """Per-subprocess random generator backed by a 64-bit NumPy Generator.

    Exposes the draw methods used across RASER without importing PyROOT on
    construction; only `Landau` imports `ROOT.Math.landau_quantile` lazily.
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

    def Landau(self, mpv: float = 0.0, sigma: float = 1.0) -> float:
        if sigma <= 0:
            return 0.0
        import ROOT

        u = float(self._rng.random())
        while u == 0.0:
            u = float(self._rng.random())
        return float(mpv) + float(ROOT.Math.landau_quantile(u, float(sigma)))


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
    """Seed Python's and ROOT's generators and start every stream anew."""
    import ROOT

    global _job_seed, _reset_count
    _job_seed = as_positive_seed(seed, max_value=MAX_ROOT_SEED)
    _reset_count += 1
    random.seed(_job_seed)
    ROOT.gRandom.SetSeed(_job_seed)
    _streams.clear()


def stream(name: str) -> Any:
    """The generator of `name`, derived transparently from the job seed."""
    if name not in _streams:
        import ROOT

        seed = 0
        if _job_seed is not None:
            raw = int(
                np.random.SeedSequence(_parts((_job_seed, name))).generate_state(
                    1, dtype=np.uint32
                )[0]
            )
            seed = 1 + raw % (2**31 - 1)
        _streams[name] = ROOT.TRandom3(seed)
    return _streams[name]

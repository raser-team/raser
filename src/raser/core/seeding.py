"""The one place where the random generators of a job are seeded."""

from __future__ import annotations

import random

import numpy as np
import ROOT

SEED_MODULUS = 2**31 - 1
MAX_ROOT_SEED = 2**32 - 1
MAX_INT64 = 2**63 - 1
_job_seed: int | None = None
_reset_count = 0
_streams: dict[str, ROOT.TRandom3] = {}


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
    raw = int(np.random.SeedSequence(_parts(parts)).generate_state(1, dtype=np.uint32)[0])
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


def generator_for_seed(seed: int | np.integer | None) -> ROOT.TRandom3:
    if seed is None:
        return ROOT.TRandom3(0)
    return ROOT.TRandom3(as_positive_seed(seed, max_value=MAX_ROOT_SEED))


def seed_generators(seed: int) -> None:
    """Seed Python's and ROOT's generators and start every stream anew."""
    global _job_seed, _reset_count
    _job_seed = as_positive_seed(seed, max_value=MAX_ROOT_SEED)
    _reset_count += 1
    random.seed(_job_seed)
    ROOT.gRandom.SetSeed(_job_seed)
    _streams.clear()


def stream(name: str) -> ROOT.TRandom3:
    """The generator of `name`, derived transparently from the job seed."""
    if name not in _streams:
        seed = 0
        if _job_seed is not None:
            seed = derive_seed(_job_seed, name)
        _streams[name] = ROOT.TRandom3(seed)
    return _streams[name]

# Seeding (`supports/seeding`)

Every random number in a job is seeded and derived through `raser.supports.seeding`: lifecycle gives each stage of each job an integer seed, from which `core/deposit` and `core/current` derive event and subprocess seeds, and take independent random streams by name where they need them.

How the seeds follow from the master seed, job number, scan branch, and stage name is in [Experiments, Scan Points, and Seeds](../lifecycle/experiments.md#seeds); this module's derivation rules, seed ranges, and errors are in [Random Seed Initialization, Named Random Streams, and Automatic Cluster Resume](../lifecycle/experiments.md#random-seed-initialization-named-random-streams-and-automatic-cluster-resume) on the same page. This page lists only the names and what they do.

## Usage

```python
from raser.supports import seeding

seeding.seed_generators(slice_seed)                     # at job start: record the job seed and clear the streams
ev = seeding.event_seed(slice_seed, event_id)           # event seed
rng = seeding.generator_for_seed(seeding.subprocess_seed(ev, "drift", "electron"))
x = rng.Gaus(0.0, 1.0)
```

| Name | Purpose |
| --- | --- |
| `seed_generators(seed)` | Validates a seed in $[1, 2^{32}-1]$, records it as the current seed, increments the reset counter, and clears the cached streams (does not seed Python `random` or `ROOT.gRandom`, and does not import ROOT) |
| `current_seed()` | The seed of the latest `seed_generators` call, or `None` before any |
| `reset_count()` | How many times `seed_generators` has been called |
| `derive_seed(*parts)` | Derives a seed in $[1, 2^{63}-1]$ from integers and strings |
| `event_seed(slice_seed, event_id)` | Derives an event seed from a stage seed and an event number |
| `subprocess_seed(ev_seed, *tags)` | Derives a subprocess seed from an event seed and tags |
| `generator_for_seed(seed)` | Returns a `SeededGenerator` driven by this seed; unseeded for `None` |
| `SeededGenerator` | Wraps a 64-bit NumPy generator with `Rndm`, `Uniform`, `Gaus`, `Binomial`, `Integer`, `Landau` (`Landau` transforms `scipy.stats.levy_stable` draws without importing ROOT) |
| `stream(name)` | The independent `SeededGenerator` of `name` (seeded in $[1, 2^{31}-1]$ via `numpy.random.SeedSequence` from the current seed); the same name returns the same one within a job |
| `as_positive_seed(value, max_value=None)` | Checks that a seed is a positive integer within the limit and returns it as `int` |
| `MAX_INT64`, `SEED_MODULUS`, `MAX_ROOT_SEED` | $2^{63}-1$, the modulus of derived seeds, and the largest seed ROOT accepts, $2^{32}-1$ |

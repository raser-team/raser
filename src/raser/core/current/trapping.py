"""Trapping and finite lifetime of the carriers of a cluster."""

import math
from dataclasses import KW_ONLY, dataclass

import numpy as np

from raser.core.device.build_device import TRAPPING_MODEL_TREE
from raser.supports.seeding import MAX_INT64, as_positive_seed, current_seed, derive_seed, generator_for_seed, reset_count, stream

MODES = ("deterministic", "stochastic")
MODEL_KEYS = set(TRAPPING_MODEL_TREE)
SPATIAL_KEYS = set(TRAPPING_MODEL_TREE["spatial_variation"])
INTERFACE_KEYS = set(TRAPPING_MODEL_TREE["spatial_variation"]["interface"])
max_binomial = 2**31 - 1  # the most carriers ROOT draws a binomial of


def _check_keys(mapping, allowed, where, my_d):
    unknown = set(mapping) - allowed
    if unknown:
        source = getattr(my_d, "definition_path", None) or getattr(my_d, "det_name", None)
        prefix = f"{source}: " if source else ""
        raise ValueError("{}`{}` has no key {}".format(prefix, where, sorted(unknown)))


@dataclass(frozen=True)
class Interface:
    """Raised trapping within `depth_um` of the contacts at z = 0 and z = l_z."""

    depth_um: float
    profile_um: float
    factor: dict  # "electron", "hole": trapping rate at the contact over that in the bulk
    l_z: float  # um


@dataclass(frozen=True)
class Spatial:
    """Log-normal variation of the trapping rate from cell to cell."""

    seed: int
    cell_size_um: float
    lognormal_sigma: float
    interface: Interface | None


@dataclass(frozen=True)
class Trapping:
    """How the carriers of a cluster are lost on their way.

    `trap`: they are trapped at the rate the field gives; `lifetime`: the
    lifetime [s] of electrons and holes, None where they do not decay.
    Without arguments: trapped at the rate of the field, nothing else.
    """

    trap: bool = True
    lifetime: dict | None = None
    mode: str = "deterministic"
    _: KW_ONLY
    scale: dict | None = None  # of the trapping rate, of "electron" and "hole"
    spatial: Spatial | None = None

    @classmethod
    def from_device(cls, my_d):
        """The settings in the keys of `my_d`; see docs/cn/core/current.md."""
        model = getattr(my_d, "trapping_model", None) or {}
        _check_keys(model, MODEL_KEYS, "trapping_model", my_d)

        trap = _switch(my_d, "enable_trapping", my_d.irradiation_model is not None)
        if model.get("enabled", True) is False:
            trap = False
        decay = _switch(my_d, "enable_lifetime_decay", False)
        if model.get("lifetime_enabled", True) is False:
            decay = False
        lifetime = None
        if decay:
            lifetime = {}
            for carrier in ("electron", "hole"):
                key = carrier + "_lifetime"
                value = getattr(my_d, key, None)
                if value is None:
                    raise ValueError("`enable_lifetime_decay` is true but `{}` is missing".format(key))
                lifetime[carrier] = _positive(value, key)

        mode = model.get("mode", "deterministic")
        if mode not in MODES:
            raise ValueError("`trapping_model.mode` must be one of {}, not {!r}".format(MODES, mode))

        scale = {"electron": 1.0, "hole": 1.0}
        raw_scale = model.get("trapping_rate_scale") or {}
        _check_keys(raw_scale, set(scale), "trapping_model.trapping_rate_scale", my_d)
        for carrier, value in raw_scale.items():
            scale[carrier] = _non_negative(value, "trapping_model.trapping_rate_scale." + carrier)

        return cls(trap, lifetime, mode, scale=scale, spatial=_spatial(model, my_d))

    @property
    def active(self):
        """Whether any carrier is lost on the way."""
        return self.trap or self.lifetime is not None


def _switch(my_d, key, default):
    value = getattr(my_d, key, None)
    if value is None:
        return default
    if not isinstance(value, bool):
        raise ValueError("`{}` must be true or false, not {!r}".format(key, value))
    return value


def _number(value, key):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError("`{}` must be a finite number, not {!r}".format(key, value))
    return float(value)


def _positive(value, key):
    value = _number(value, key)
    if value <= 0:
        raise ValueError("`{}` must be above 0, not {!r}".format(key, value))
    return value


def _non_negative(value, key):
    value = _number(value, key)
    if value < 0:
        raise ValueError("`{}` must not be below 0, not {!r}".format(key, value))
    return value


def _required(block, key, where):
    if key not in block:
        raise ValueError("`{}` is enabled but `{}.{}` is missing".format(where, where, key))
    return block[key]


def _spatial(model, my_d):
    block = model.get("spatial_variation") or {}
    where = "trapping_model.spatial_variation"
    _check_keys(block, SPATIAL_KEYS, where, my_d)
    if not block.get("enabled", False):
        return None
    seed = _required(block, "seed", where)
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise ValueError("`{}.seed` must be an integer, not {!r}".format(where, seed))
    cell = _positive(_required(block, "cell_size_um", where), where + ".cell_size_um")
    sigma = _non_negative(_required(block, "lognormal_sigma", where), where + ".lognormal_sigma")

    interface = None
    block_i = block.get("interface") or {}
    where_i = where + ".interface"
    _check_keys(block_i, INTERFACE_KEYS, where_i, my_d)
    if block_i.get("enabled", False):
        depth = _non_negative(_required(block_i, "depth_um", where_i), where_i + ".depth_um")
        profile = _positive(_required(block_i, "profile_um", where_i), where_i + ".profile_um")
        factor = _required(block_i, "factor", where_i)
        if isinstance(factor, dict):
            _check_keys(factor, {"electron", "hole"}, where_i + ".factor", my_d)
        factor = {
            carrier: _non_negative(_required(factor, carrier, where_i + ".factor"), where_i + ".factor." + carrier)
            for carrier in ("electron", "hole")
        }
        interface = Interface(depth, profile, factor, float(my_d.l_z))
    return Spatial(seed, cell, sigma, interface)


def _carrier(carriers):
    return "hole" if carriers > 0 else "electron"


# Gaussian numbers of the cells, one for each cell of a seed, drawn once so
# that a cell has the same number whichever cluster reaches it first. They are
# cleared whenever `seed_generators` reseeds the global generators.
_cells: dict[tuple[object, ...], float] = {}
_seen_reset = -1


def _cell_number(seed, cell, spatial_seed=None):
    global _seen_reset
    current_reset = reset_count()
    if current_reset != _seen_reset:
        _cells.clear()
        _seen_reset = current_reset
    base_seed = current_seed() if spatial_seed is None else as_positive_seed(spatial_seed, max_value=MAX_INT64)
    key: tuple[object, ...] = (base_seed, seed, *cell)
    if key not in _cells:
        if base_seed is None:
            generator = stream("trap_cell/{}/{}/{}/{}".format(seed, *cell))
        else:
            generator = generator_for_seed(derive_seed(base_seed, "trap_cell", seed, *cell))
        _cells[key] = generator.Gaus(0.0, 1.0)
    return _cells[key]


def spatial_factor(spatial, carrier, x, y, z, spatial_seed=None):
    """Factor of the trapping rate at x, y, z [um] from the interface and the cell.

    The interface raises the rate within `depth_um` of a contact by
    1 + (factor - 1) exp(-d / profile_um), d the distance to the contact;
    the cell, a cube of `cell_size_um`, scales it by
    exp(sigma g - sigma^2 / 2), g a Gaussian number fixed by the job seed,
    `seed` and the cell, so that the mean of the factor is 1.
    """
    factor = 1.0
    interface = spatial.interface
    if interface is not None:
        zc = min(max(z, 0.0), interface.l_z)
        distance = min(zc, interface.l_z - zc)
        if distance <= interface.depth_um:
            factor *= 1.0 + (interface.factor[carrier] - 1.0) * math.exp(-distance / interface.profile_um)
    sigma = spatial.lognormal_sigma
    if sigma > 0:
        cell = tuple(math.floor(value / spatial.cell_size_um) for value in (x, y, z))
        factor *= math.exp(sigma * _cell_number(spatial.seed, cell, spatial_seed) - 0.5 * sigma * sigma)
    return factor


def trap_rates(path, carriers, my_f, trapping, spatial_seed=None, *, rate_lookup=None):
    """Rate [1/s] each step of a path traps its carriers at, read at its start."""
    if not trapping.trap:
        return np.zeros(len(path) - 1)
    carrier = _carrier(carriers)
    if getattr(my_f, "has_trapping", True) is False:
        raise ValueError(
            f"trapping is enabled, but the field of {getattr(my_f, 'name', 'device')} "
            f"has no {carrier} trapping rate; disable trapping or re-import the TCAD field "
            "with TrappingRate_n/TrappingRate_p in s^-1 or explicit `--tcad-trapping lifetime`"
        )
    if rate_lookup is not None:
        rates = np.array(rate_lookup(path[:-1], carrier), dtype=np.float64, copy=True)
        if not np.all(np.isfinite(rates) & (rates >= 0.0)):
            bad = int(np.flatnonzero(~(np.isfinite(rates) & (rates >= 0.0)))[0])
            _non_negative_rate(rates[bad], "trapping rates")
    else:
        rate = my_f.get_trap_h if carriers > 0 else my_f.get_trap_e
        rates = np.array([_non_negative_rate(rate(x, y, z), "trapping rates") for x, y, z, _ in path[:-1]])
    if trapping.scale is not None:
        rates *= _non_negative_rate(trapping.scale[carrier], "trapping rate scale")
    if trapping.spatial is not None:
        factors = np.array(
            [spatial_factor(trapping.spatial, carrier, x, y, z, spatial_seed) for x, y, z, _ in path[:-1]]
        )
        if not np.all(np.isfinite(factors) & (factors >= 0.0)):
            raise ValueError("spatial trapping factors must be finite and non-negative")
        rates *= factors
    return rates


def _non_negative_rate(value, name):
    number = np.asarray(value)
    if number.ndim != 0 or number.dtype.kind not in "iuf" or not np.isfinite(number) or number < 0.0:
        raise ValueError(f"{name} must be finite and non-negative, not {value!r}")
    return float(number)


def _step_losses(path, carriers, my_f, trapping, spatial_seed=None, *, rate_lookup=None):
    """Return the total loss rate times the duration for each step."""
    times = path[:, 3]
    with np.errstate(over="ignore"):
        dt = np.diff(times)
        if not np.all(np.isfinite(times)) or not np.all(np.isfinite(dt) & (dt >= 0.0)):
            raise ValueError("path timestamps must be finite and non-decreasing")
        rates = trap_rates(path, carriers, my_f, trapping, spatial_seed, rate_lookup=rate_lookup)
        if trapping.lifetime is not None:
            tau = _positive(trapping.lifetime[_carrier(carriers)], "carrier lifetime")
            rates += 1.0 / tau
        if not np.all(np.isfinite(rates)):
            raise ValueError("total loss rates must be finite and non-negative")
        return rates * dt


def survivors_and_ends(path, carriers, my_f, trapping, *, rng=None, spatial_seed=None, rate_lookup=None):
    """Return signed (step average, step end) arrays of shape (points - 1,)."""
    decay = _step_losses(path, carriers, my_f, trapping, spatial_seed, rate_lookup=rate_lookup)
    if trapping.mode == "stochastic":
        return _stochastic_survivors(decay, carriers, rng=rng)
    with np.errstate(over="ignore"):
        end = carriers * np.exp(-np.cumsum(decay))
    start = np.concatenate(([carriers], end))[:-1]
    factor = np.divide(-np.expm1(-decay), decay, out=np.ones_like(decay), where=decay != 0.0)
    return start * factor, end


def survivors(path, carriers, my_f, trapping, *, rng=None, spatial_seed=None):
    """Return the step-average counts used to weight induced current."""
    return survivors_and_ends(path, carriers, my_f, trapping, rng=rng, spatial_seed=spatial_seed)[0]


def survivors_at(path, carriers, my_f, trapping, step, fraction, *, spatial_seed=None, rate_lookup=None):
    """Carriers of a cluster not yet lost `fraction` of the way through step
    `step` of its path, as `survivors` does for `deterministic`."""
    if trapping.mode != "deterministic":
        raise ValueError("survivors_at supports only 'deterministic' trapping mode")
    if not 0 <= step < len(path) - 1:
        raise IndexError(f"step {step} is out of range for a path with {len(path) - 1} steps")
    if not 0.0 <= fraction <= 1.0:
        raise ValueError(f"fraction must be in [0, 1], not {fraction!r}")
    decay = _step_losses(path[: step + 2], carriers, my_f, trapping, spatial_seed, rate_lookup=rate_lookup)
    partial = 0.0 if fraction == 0.0 else fraction * decay[-1]
    with np.errstate(over="ignore"):
        return carriers * np.exp(-(decay[:-1].sum() + partial))


def stochastic_survivors(path, carriers, my_f, trapping, *, rng=None, spatial_seed=None):
    """Return step-average counts from one stochastic realisation."""
    return _stochastic_survivors(_step_losses(path, carriers, my_f, trapping, spatial_seed), carriers, rng=rng)[0]


def _stochastic_survivors(decay, carriers, *, rng=None):
    """Draw one-way carrier loss once per step and return its average and end."""
    if carriers == 0.0:
        return np.zeros_like(decay), np.zeros_like(decay)
    count = max(int(round(abs(carriers))), 1)
    if count > max_binomial:
        raise ValueError(
            "a cluster of {} carriers is too many to draw: at most {}".format(carriers, max_binomial)
        )
    charge = carriers / count

    generator = stream("trap_" + _carrier(carriers)) if rng is None else rng
    mobile = count
    average = np.empty_like(decay)
    end = np.empty_like(decay)
    for k, loss in enumerate(decay):
        before = mobile
        if mobile > 0 and loss > 0.0:
            mobile -= generator.Binomial(mobile, -math.expm1(-loss))
        average[k] = charge * (before + mobile) / 2
        end[k] = charge * mobile
    return average, end

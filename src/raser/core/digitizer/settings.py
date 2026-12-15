"""Validated settings and derived units for a digitizer."""

from dataclasses import dataclass, field
import math
from numbers import Integral


_COMMON_KEYS = {
    "channels",
    "bits",
    "max_sampling_rate_GSps",
    "response",
    "aperture_jitter_ps",
}
_PANEL_KEYS = ("sampling_rate_GSps", "full_scale_V", "offset_V")


def number(value, key):
    """Return ``value`` as a finite float; only int and float are accepted."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"key '{key}' must be a number")
    try:
        result = float(value)
    except OverflowError:  # an int beyond the float range
        result = math.inf
    if not math.isfinite(result):
        raise ValueError(f"key '{key}' must be finite")
    return result


@dataclass(frozen=True)
class DigitizerSettings:
    channels: int | None
    bits: int | None
    max_sampling_rate_GSps: float | None
    response: str
    bandwidth_GHz: float | None
    aperture_jitter_ps: float
    sampling_rate_GSps: float | None
    full_scale_V: float | None
    offset_V: float | None
    ideal: bool = False
    # the config.json keys that gave full_scale_V and offset_V, for the errors
    full_scale_key: str = field(default="digitizer.full_scale_V", compare=False)
    offset_key: str = field(default="digitizer.offset_V", compare=False)

    def __post_init__(self):
        if not self.ideal and (
            isinstance(self.bits, bool)
            or not isinstance(self.bits, Integral)
            or not 1 <= self.bits <= 15
        ):
            raise ValueError("key 'bits' must be an integer from 1 through 15")
        if (self.full_scale_V is None) != (self.offset_V is None):
            raise ValueError(
                f"config.json {self.full_scale_key} and {self.offset_key} must both "
                "be null or both be given"
            )
        if self.full_scale_V is None:
            return
        if number(self.full_scale_V, self.full_scale_key) <= 0 or self.lsb_V <= 0:
            raise ValueError(
                f"key '{self.full_scale_key}' must give a positive ADC bin width"
            )
        offset = number(self.offset_V, self.offset_key)
        lower, upper = self.rails_V
        if not (
            math.isfinite(lower) and math.isfinite(upper) and lower < offset < upper
        ):
            raise ValueError(
                f"keys '{self.full_scale_key}' and '{self.offset_key}' must give "
                "finite ADC rails bracketing the offset"
            )

    @classmethod
    def from_component(
        cls,
        name: str,
        values: dict,
        sampling_rate_GSps,
        full_scale_V,
        offset_V,
        full_scale_key="digitizer.full_scale_V",
        offset_key="digitizer.offset_V",
    ):
        """The settings of the component name with these experiment settings;
        full_scale_key and offset_key are the config.json keys that gave the
        range, named in its errors."""
        if "trigger" in values:
            raise ValueError(
                f"digitizer component {name} has key 'trigger': the trigger condition is a "
                "setting of the experiment now, config.json trigger.mode, .source, .slope, .level_V, .channels"
            )
        for key in _PANEL_KEYS:
            if key in values:
                raise ValueError(
                    f"digitizer component {name} has key {key!r}: it is a setting of "
                    f"the experiment now, config.json digitizer.{key}"
                )
        if "ideal" in values and not isinstance(values["ideal"], bool):
            raise ValueError("key 'ideal' must be a boolean")
        if values.get("ideal", False) is True:
            extra = sorted(values.keys() - {"ideal"})
            if extra:
                raise ValueError(
                    f"ideal digitizer component {name} has unknown key {extra[0]!r}"
                )
            given = [
                key
                for key, value in (
                    (full_scale_key, full_scale_V),
                    (offset_key, offset_V),
                )
                if value is not None
            ]
            if given:
                raise ValueError(
                    f"ideal digitizer has no finite range: leave {' and '.join(given)} null"
                )
            if sampling_rate_GSps is None:
                sampling_rate = None
            else:
                sampling_rate = number(
                    sampling_rate_GSps, "digitizer.sampling_rate_GSps"
                )
                if sampling_rate <= 0:
                    raise ValueError(
                        "key 'digitizer.sampling_rate_GSps' must be positive"
                    )
            return cls(
                None,
                None,
                None,
                "none",
                None,
                0.0,
                sampling_rate,
                None,
                None,
                ideal=True,
            )
        missing = sorted(_COMMON_KEYS - values.keys())
        if missing:
            raise ValueError(
                f"digitizer component {name} is missing key {missing[0]!r}"
            )
        extra = sorted(values.keys() - _COMMON_KEYS - {"bandwidth_GHz", "ideal"})
        if extra:
            raise ValueError(f"digitizer component {name} has unknown key {extra[0]!r}")

        response = values["response"]
        if response not in {"brickwall", "none"}:
            raise ValueError("key 'response' must be 'brickwall' or 'none'")
        has_bandwidth = "bandwidth_GHz" in values
        if response == "brickwall" and not has_bandwidth:
            raise ValueError("digitizer component is missing key 'bandwidth_GHz'")
        if response == "none" and has_bandwidth:
            raise ValueError("key 'bandwidth_GHz' is not allowed for response 'none'")

        try:
            channels = int(values["channels"])
        except (TypeError, ValueError, OverflowError) as error:
            raise ValueError("key 'channels' must be a positive integer") from error
        if (
            isinstance(values["channels"], bool)
            or channels <= 0
            or channels != values["channels"]
        ):
            raise ValueError("key 'channels' must be a positive integer")

        try:
            bits = int(values["bits"])
        except (TypeError, ValueError, OverflowError) as error:
            raise ValueError(
                "key 'bits' must be an integer from 1 through 15"
            ) from error
        if isinstance(values["bits"], bool) or bits != values["bits"]:
            raise ValueError("key 'bits' must be an integer from 1 through 15")

        numbers = {
            key: number(values[key], key)
            for key in ("max_sampling_rate_GSps", "aperture_jitter_ps")
        }
        bandwidth = (
            number(values["bandwidth_GHz"], "bandwidth_GHz") if has_bandwidth else None
        )

        if sampling_rate_GSps is None:
            raise ValueError(
                "config.json has no digitizer.sampling_rate_GSps: the experiment sets it"
            )
        sampling_rate = number(sampling_rate_GSps, "digitizer.sampling_rate_GSps")
        full_scale = (
            None if full_scale_V is None else number(full_scale_V, full_scale_key)
        )
        offset = None if offset_V is None else number(offset_V, offset_key)

        if numbers["max_sampling_rate_GSps"] <= 0:
            raise ValueError("key 'max_sampling_rate_GSps' must be positive")
        if sampling_rate <= 0:
            raise ValueError("key 'digitizer.sampling_rate_GSps' must be positive")
        if bandwidth is not None and bandwidth <= 0:
            raise ValueError("key 'bandwidth_GHz' must be positive")
        if sampling_rate > numbers["max_sampling_rate_GSps"]:
            raise ValueError(
                "key 'digitizer.sampling_rate_GSps' must not exceed 'max_sampling_rate_GSps'"
            )
        if numbers["aperture_jitter_ps"] < 0:
            raise ValueError("key 'aperture_jitter_ps' must be finite and not negative")

        return cls(
            channels,
            bits,
            numbers["max_sampling_rate_GSps"],
            response,
            bandwidth,
            numbers["aperture_jitter_ps"],
            sampling_rate,
            full_scale,
            offset,
            full_scale_key=full_scale_key,
            offset_key=offset_key,
        )

    @property
    def period_s(self) -> float:
        if self.sampling_rate_GSps is None:
            raise ValueError(
                "ideal digitizer without sampling_rate_GSps uses the readout dt"
            )
        return 1e-9 / self.sampling_rate_GSps

    @property
    def bandwidth_hz(self) -> float | None:
        return None if self.bandwidth_GHz is None else self.bandwidth_GHz * 1e9

    @property
    def aperture_jitter_s(self) -> float:
        """Aperture jitter (rms), in seconds."""
        return self.aperture_jitter_ps * 1e-12

    @property
    def lsb_V(self) -> float:
        if self.ideal:
            raise ValueError("ideal digitizer has no quantization step (lsb_V)")
        if self.full_scale_V is None:
            raise ValueError("the range of the digitizer is not set yet")
        if self.bits is None:
            raise ValueError("the digitizer has no bit depth")
        return self.full_scale_V / (1 << self.bits)

    @property
    def rails_V(self) -> tuple[float, float]:
        if self.full_scale_V is None or self.offset_V is None:
            raise ValueError("the range of the digitizer is not set yet")
        half_range = float(self.full_scale_V) / 2
        offset = float(self.offset_V)
        return offset - half_range, offset + half_range
